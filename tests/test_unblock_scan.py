#!/usr/bin/env python3
"""Unblock scan (plan Phase 7): scripts/unblock_scan.py and its poller wiring."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "unblock_scan.py"
POLLER = ROOT / "scripts" / "orchestrate_poll_process.sh"
POLL_WORKFLOW = ROOT / ".github" / "workflows" / "orchestrate_poll.yml"
if str(ROOT / "tests") not in sys.path:
	sys.path.insert(0, str(ROOT / "tests"))
from review_autofix_step_scripts import expanded_implement_text, expanded_review_autofix_text  # noqa: E402

SPEC = importlib.util.spec_from_file_location("unblock_scan", SCRIPT)
scan = importlib.util.module_from_spec(SPEC)
sys.modules["unblock_scan"] = scan
SPEC.loader.exec_module(scan)

BOT = "pipeline-bot"
NOW = dt.datetime(2026, 10, 4, 12, 0, tzinfo=dt.timezone.utc)


def _iso(hours_ago: float) -> str:
	return (NOW - dt.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _item(number: int, labels: list[str], updated_hours_ago: float = 5, pr: bool = False) -> dict:
	return {"number": number, "labels": labels, "pull_request": pr, "updated_at": _iso(updated_hours_ago)}


def _details(label: str, labeled_hours_ago: float, comments: list[dict] | None = None) -> dict:
	return {"labeled": [{"label": label, "created_at": _iso(labeled_hours_ago)}], "comments": comments or []}


def _select(search, details, runs=None, failed=None, limit=5, parked=None, **kwargs) -> dict:
	return scan.select(
		search,
		details,
		runs or [],
		failed or [],
		BOT,
		NOW,
		dt.timedelta(minutes=30),
		dt.timedelta(hours=6),
		dt.timedelta(minutes=60),
		limit,
		parked,
		**kwargs,
	)


def test_picks_items_blocked_long_enough_and_classifies_them() -> None:
	search = [
		_item(1, ["ai:blocked"]),
		_item(2, ["ai:needs-human"], pr=True),
		_item(3, ["ai:orchestrator-tracking", "ai:validation-failed"]),
	]
	details = {"1": _details("ai:blocked", 2), "2": _details("ai:needs-human", 3), "3": _details("ai:validation-failed", 1)}
	result = _select(search, details)
	assert result["dispatch"] == [{"item": 2, "kind": "pr"}]
	assert result["skipped"]["over_tick_cap"] == 2


def test_age_comes_from_the_label_event_not_the_last_update() -> None:
	result = _select([_item(1, ["ai:blocked"], updated_hours_ago=10)], {"1": _details("ai:blocked", 0.2)})
	assert result["dispatch"] == [] and result["skipped"] == {"blocked_too_recently": 1}


def test_recent_trusted_marker_holds_the_item_and_forged_ones_do_not() -> None:
	verdict = {"login": BOT, "body": "done\n<!-- ai:unblock:v1 item=1 stop=blocked fingerprint=0123456789ab verdict=retry_budget round=1 -->", "created_at": _iso(2)}
	wait = {"login": BOT, "body": "<!-- ai:unblock-wait:v1 item=1 fixup=9 -->", "created_at": _iso(1)}
	forged = dict(verdict, login="someone")
	quoted = dict(verdict, body=verdict["body"] + "\nquoted above")
	assert _select([_item(1, ["ai:blocked"])], {"1": _details("ai:blocked", 8, [verdict])})["skipped"] == {"recent_verdict": 1}
	assert _select([_item(1, ["ai:blocked"])], {"1": _details("ai:blocked", 8, [wait])})["skipped"] == {"recent_verdict": 1}
	assert _select([_item(1, ["ai:blocked"])], {"1": _details("ai:blocked", 8, [forged, quoted])})["dispatch"] == [{"item": 1, "kind": "issue"}]
	old = dict(verdict, created_at=_iso(7))
	assert _select([_item(1, ["ai:blocked"])], {"1": _details("ai:blocked", 8, [old])})["dispatch"] == [{"item": 1, "kind": "issue"}]


def test_incomplete_comment_window_cannot_prove_six_hour_cooldown() -> None:
	search = [_item(1, ["ai:blocked"])]
	info = _details("ai:blocked", 8, [{"login": BOT, "body": "newer comment", "created_at": _iso(2)}])
	info["history_incomplete"] = True
	assert _select(search, {"1": info})["skipped"] == {"unverified_marker_history": 1}
	info["comments"] = []
	assert _select(search, {"1": info})["skipped"] == {"unverified_marker_history": 1}
	info["comments"].append({"login": BOT, "body": "older comment", "created_at": _iso(7)})
	# An even older wait marker can have been refreshed after this comment
	# without moving into the creation-ordered last-30 window.
	assert _select(search, {"1": info})["skipped"] == {"unverified_marker_history": 1}
	assert _select(search, {"1": info})["verify_history"] == 1
	verified = dict(info, history_incomplete=False)
	assert _select(search, {"1": verified})["dispatch"] == [{"item": 1, "kind": "issue"}]
	# The full history exposes an older wait comment refreshed one hour ago.
	verified["comments"] = [{"login": BOT, "body": "<!-- ai:unblock-wait:v1 item=1 fixup=9 -->", "created_at": _iso(1)}]
	assert _select(search, {"1": verified})["skipped"] == {"recent_verdict": 1}


def test_incomplete_histories_rotate_one_verification_per_tick() -> None:
	search = [_item(1, ["ai:blocked"]), _item(2, ["ai:blocked"])]
	details = {str(n): dict(_details("ai:blocked", 8), history_incomplete=True) for n in (1, 2)}
	first = _select(search, details)
	second = scan.select(search, details, [], [], BOT, NOW + dt.timedelta(minutes=5),
		dt.timedelta(minutes=30), dt.timedelta(hours=6), dt.timedelta(minutes=60), 5)
	assert {first["verify_history"], second["verify_history"]} == {1, 2}
	assert first["dispatch"] == second["dispatch"] == []
	assert _select(search, details, limit=0)["verify_history"] is None


def test_running_or_recent_judge_runs_hold_the_item() -> None:
	search = [_item(1, ["ai:blocked"]), _item(2, ["ai:blocked"]), _item(3, ["ai:blocked"])]
	details = {str(n): _details("ai:blocked", 5) for n in (1, 2, 3)}
	runs = [
		{"display_title": "Unblock judge #1", "status": "in_progress", "created_at": _iso(3)},
		{"display_title": "Unblock judge #2", "status": "completed", "created_at": _iso(0.5)},
		{"display_title": "Unblock judge #3", "status": "completed", "created_at": _iso(2)},
		{"display_title": "Something else #3", "status": "queued", "created_at": _iso(0.1)},
	]
	result = _select(search, details, runs)
	assert result["dispatch"] == []
	assert result["skipped"] == {"judge_running": 3}
	# A cancelled pending run is not active; once the running job completes,
	# only its own item stays within the recent-run cooldown.
	runs[0]["status"] = "completed"
	runs[0]["created_at"] = _iso(2)
	runs[1]["status"] = "cancelled"
	assert _select(search, details, runs)["dispatch"] == [{"item": 1, "kind": "issue"}]
	assert _select([search[1]], {"2": details["2"]}, runs)["dispatch"] == [{"item": 2, "kind": "issue"}]


def test_failed_projects_without_a_label_are_judged_and_the_cap_holds() -> None:
	search = [_item(n, ["ai:blocked"]) for n in range(1, 8)]
	details = {str(n): _details("ai:blocked", 10 - n) for n in range(1, 8)}
	state = {"login": BOT, "body": "<!-- ORCHESTRATOR_STATE_V2 part=1/1 manifest=" + "0" * 64 + " -->", "created_at": _iso(12)}
	details["40"] = {"labeled": [], "comments": [state]}
	result = _select(search, details, failed=[40], limit=5)
	assert result["dispatch"][0] == {"item": 40, "kind": "project"}
	assert len(result["dispatch"]) == 1
	assert result["skipped"]["over_tick_cap"] == 7
	# With no label event and no trusted state comment the age is unknown:
	# the project is held, never guessed old.
	details["40"] = {"labeled": [], "comments": [dict(state, login="someone")]}
	result = _select(search, details, failed=[40], limit=5)
	assert {"item": 40, "kind": "project"} not in result["dispatch"]
	assert result["skipped"]["blocked_too_recently"] == 1


def test_closed_by_judge_missing_details_and_unlabelled_items_are_skipped() -> None:
	search = [_item(1, ["ai:blocked", "ai:unblock-closed"]), _item(2, ["ai:blocked"]), _item(3, ["ai:planning"])]
	result = _select(search, {"1": _details("ai:blocked", 5)})
	assert result["dispatch"] == []
	assert result["skipped"] == {"closed_by_judge": 1, "no_details": 1, "no_block_label": 1}


def test_spoofed_closed_label_does_not_hide_a_still_failed_project() -> None:
	search = [_item(40, ["ai:orchestrator-tracking", "ai:blocked", "ai:unblock-closed"])]
	details = {"40": _details("ai:blocked", 8)}
	assert _select(search, details, failed=[40])["dispatch"] == [{"item": 40, "kind": "project"}]
	assert _select(search, details)["skipped"] == {"closed_by_judge": 1}


def test_cli_accepts_the_raw_api_shapes(tmp_path: Path) -> None:
	(tmp_path / "search.json").write_text(json.dumps({"items": [_item(1, ["ai:blocked"])]}), encoding="utf-8")
	(tmp_path / "details.json").write_text(json.dumps({"1": _details("ai:blocked", 5)}), encoding="utf-8")
	(tmp_path / "runs.json").write_text(json.dumps({"workflow_runs": []}), encoding="utf-8")
	result = subprocess.run(
		[sys.executable, str(SCRIPT), "select", "--search-file", str(tmp_path / "search.json"), "--details-file", str(tmp_path / "details.json"),
		"--runs-file", str(tmp_path / "runs.json"), "--trusted-login", BOT, "--now", "2026-10-04T12:00:00Z"],
		capture_output=True, text=True, check=False,
	)
	assert result.returncode == 0, result.stdout
	assert json.loads(result.stdout)["dispatch"] == [{"item": 1, "kind": "issue"}]
	bad = subprocess.run([sys.executable, str(SCRIPT), "select", "--search-file", "x", "--details-file", "x", "--runs-file", "x", "--trusted-login", "bad login", "--now", "x"], capture_output=True, text=True, check=False)
	assert bad.returncode == 1


def test_poller_runs_the_scan_once_per_tick_after_the_project_loop() -> None:
	lines = POLLER.read_text(encoding="utf-8").splitlines()
	# Since #7177 the post-loop calls sit inside the STANDALONE_PR_SWEEP_ONLY
	# guard (indented); the earlier UNBLOCK_SCAN_SWEEP_ONLY block is excluded.
	guard_line = 'if [ "${STANDALONE_PR_SWEEP_ONLY_ACTIVE}" != "true" ]; then'
	guard = max(i for i, line in enumerate(lines) if line == guard_line)
	# Issue #10567: recovery is gated as optional work in the post-loop block.
	assert lines[guard + 1].strip() == "if _poll_optional_step_allowed standalone_stall_recovery; then"
	assert lines[guard + 2].strip() == "run_standalone_stall_recovery"
	post_loop = [i for i, line in enumerate(lines) if i > guard and line.strip().startswith("run_unblock_scan || echo ")]
	assert len(post_loop) == 1
	block_end = next(i for i in range(guard + 1, len(lines)) if lines[i] == "fi")
	release = next(i for i in range(guard, block_end) if lines[i].strip() == "release_staged_support_needs_human_latches")
	sweep = next(i for i in range(guard, block_end) if lines[i].strip() == "close_merged_issues_sweep")
	assert release < post_loop[0] < sweep < block_end


def test_scan_budget_is_one_search_one_graphql_one_runs_list() -> None:
	text = POLLER.read_text(encoding="utf-8")
	body = text[text.index("run_unblock_scan() {"):text.index("\n}\n", text.index("run_unblock_scan() {"))]
	assert body.count('gh api --method GET "search/issues"') == 1
	assert body.count("gh api graphql") == 1
	assert body.count("unblock_judge_dispatch.yml/runs") == 1
	# Issue #10984: the fix-up states come from the shared batched helper, outside this body.
	# A second call rebuilds the states after a verify_history full-history read.
	assert body.count('_unblock_scan_fetch_fixup_states "${work_dir}/details.json"') == 2
	assert body.count('${fixup_args[@]+"${fixup_args[@]}"}') == 2
	assert body.count('gh api --paginate --slurp "repos/${GITHUB_REPOSITORY}/issues/${verify_item}/comments?per_page=100"') == 1
	assert '([.[][]] | length >= $expected)' in body
	assert 'created_at: (.updated_at // .created_at)' in body
	assert "gh workflow run unblock_judge_dispatch.yml" in body
	assert 'UNBLOCK_JUDGE_ENABLED:-true}" = "false"' in body


def test_project_hooks_run_before_the_command_handlers() -> None:
	text = POLLER.read_text(encoding="utf-8")
	hook = text.index("handle_unblock_judge_project_hooks || unblock_hook_rc=$?")
	assert hook < text.index("# /security-pass-waive <finding_id>")
	assert hook < text.index("# /re-security-pass — manual reset from security-pass exhaustion")
	assert 'ai:unblock:v1 item=' in text
	assert 'action=abandoned outcome=refused reason=' in text
	assert 'echo "${TRACKING_NUM}" >> "${UNBLOCK_FAILED_PROJECTS_FILE}"' in text
	assert 'capture("^<!-- ai:unblock-fixup-request:v1 item=' in text
	assert 'id>unblock-[0-9]+-r[0-9]+) -->$")?' in text
	assert 'split("\\n") | map(rtrimstr("\\r"))' in text
	assert '($failed[0] | unique) as $all_projects' in text
	assert '((now / 300 | floor) % ($all_projects | length)) as $offset' in text


def _close_comment(comment_id: int, *, item: int = 40, stop: str = "project-failed",
	verdict: str = "close", login: str = BOT, suffix: str = "") -> dict:
	marker = (f"<!-- ai:unblock:v1 item={item} stop={stop} fingerprint=0123456789ab "
		f"verdict={verdict} round=1 -->")
	return {"id": comment_id, "user": {"login": login}, "created_at": _iso(1), "body": f"Judge verdict\n{marker}{suffix}"}


def _run_close_hook(tmp_path: Path, comments: list[dict], labels: list[str], status: str,
	login_ok: bool = True, comments_ok: bool = True) -> tuple[subprocess.CompletedProcess[str], dict, list[str], list[str]]:
	text = POLLER.read_text(encoding="utf-8")
	hook_start = text.index("handle_unblock_judge_project_hooks() {")
	has_label_start = text.index("has_label() {")
	hook = text[hook_start:text.index("\n}\n", hook_start) + 3]
	has_label = text[has_label_start:text.index("\n}\n", has_label_start) + 3]
	state_file = tmp_path / "project.json"
	state_file.write_text(json.dumps({"status": status}), encoding="utf-8")
	patch_calls = tmp_path / "patch_calls"
	state_posts = tmp_path / "state_posts"
	harness = '''
unblock_trusted_login() {
	if [ "$LOGIN_OK" = "true" ]; then UNBLOCK_TRUSTED_LOGIN=pipeline-bot; else UNBLOCK_TRUSTED_LOGIN=""; fi
}
gh_retry() { printf '%s\\n' "$*" >> "$PATCH_CALLS_FILE"; }
post_state_comment() { echo posted >> "$STATE_POSTS_FILE"; }
''' + has_label + hook + '\nhandle_unblock_judge_project_hooks\n'
	env = dict(os.environ, STATE_FILE=str(state_file), PATCH_CALLS_FILE=str(patch_calls),
		STATE_POSTS_FILE=str(state_posts), LOGIN_OK="true" if login_ok else "false",
		COMMENTS_FETCH_OK="true" if comments_ok else "false", COMMENTS=json.dumps(comments),
		TRACKING_NUM="40", TRACKING_LABELS=json.dumps(labels), PROJECT_STATUS=status,
		GITHUB_REPOSITORY="o/r", UNBLOCK_JUDGE_ENABLED="false")
	result = subprocess.run(["bash", "-c", harness], env=env, capture_output=True, text=True, check=False)
	return (result, json.loads(state_file.read_text(encoding="utf-8")),
		patch_calls.read_text().splitlines() if patch_calls.exists() else [],
		state_posts.read_text().splitlines() if state_posts.exists() else [])


@pytest.mark.parametrize(("comments", "status", "login_ok", "comments_ok", "reason"), [
	([], "failed", True, True, "no_trusted_marker"),
	([_close_comment(1, login="mallory")], "failed", True, True, "no_trusted_marker"),
	([_close_comment(1, suffix="\nQuoted text")], "failed", True, True, "no_trusted_marker"),
	([_close_comment(1, item=5)], "failed", True, True, "no_trusted_marker"),
	([_close_comment(1), _close_comment(2, verdict="retry_budget")], "failed", True, True, "stale_marker"),
	([_close_comment(1)], "in_progress", True, True, "state_mismatch"),
	([_close_comment(1)], "failed", False, True, "login_unavailable"),
	([_close_comment(1)], "failed", True, False, "comments_unavailable"),
])
def test_project_close_refuses_unverified_labels(tmp_path: Path, comments: list[dict], status: str,
	login_ok: bool, comments_ok: bool, reason: str) -> None:
	result, state, calls, posts = _run_close_hook(tmp_path, comments, ["ai:unblock-closed"], status, login_ok, comments_ok)
	assert result.returncode == 0, result.stderr
	assert f"action=abandoned outcome=refused reason={reason}" in result.stdout
	assert state["status"] == status and calls == [] and posts == []


@pytest.mark.parametrize(("status", "stop", "labels", "expected_posts"), [
	("failed", "project-failed", ["ai:unblock-closed"], ["posted"]),
	("failed", "security-pass-failed", ["ai:unblock-closed", "ai:security-pass-failed"], ["posted"]),
	("abandoned", "project-failed", ["ai:unblock-closed"], []),
])
def test_project_close_requires_current_trusted_verdict_and_retries_failed_close(tmp_path: Path,
	status: str, stop: str, labels: list[str], expected_posts: list[str]) -> None:
	result, state, calls, posts = _run_close_hook(tmp_path, [_close_comment(1, stop=stop)], labels, status)
	assert result.returncode == 10, result.stderr
	assert "action=abandoned outcome=closed" in result.stdout
	assert state["status"] == "abandoned" and posts == expected_posts
	assert calls == ["gh api -X PATCH repos/o/r/issues/40 -f state=closed -f state_reason=not_planned"]


def test_project_close_refuses_a_removed_stop_label(tmp_path: Path) -> None:
	result, state, calls, posts = _run_close_hook(tmp_path, [_close_comment(1, stop="security-pass-failed")],
		["ai:unblock-closed"], "failed")
	assert result.returncode == 0, result.stderr
	assert "outcome=refused reason=state_mismatch" in result.stdout
	assert state["status"] == "failed" and calls == [] and posts == []


@pytest.mark.parametrize("status", ["in_progress", "security-pass", "security-pass-fixing"])
def test_project_close_refuses_a_resumed_project_even_with_stale_block_label(tmp_path: Path, status: str) -> None:
	result, state, calls, posts = _run_close_hook(tmp_path, [_close_comment(1, stop="security-pass-failed")],
		["ai:unblock-closed", "ai:security-pass-failed"], status)
	assert result.returncode == 0, result.stderr
	assert "outcome=refused reason=state_mismatch" in result.stdout
	assert state["status"] == status and calls == [] and posts == []


def test_project_close_orders_same_timestamp_verdicts_by_comment_id(tmp_path: Path) -> None:
	result, state, calls, posts = _run_close_hook(tmp_path,
		[_close_comment(12), _close_comment(11, verdict="retry_budget")], ["ai:unblock-closed"], "failed")
	assert result.returncode == 10, result.stderr
	assert state["status"] == "abandoned" and len(calls) == 1 and posts == ["posted"]


@pytest.mark.parametrize("state_header", ["<!-- ORCHESTRATOR_STATE_V1",
	"<!-- ORCHESTRATOR_STATE_V2 part=1/1 manifest=" + "0" * 64 + " -->"])
def test_project_close_refuses_a_verdict_before_a_later_failure_state(tmp_path: Path, state_header: str) -> None:
	state_body = f"{state_header}\n{{}}"
	if state_header.endswith("_V1"):
		state_body += "\nORCHESTRATOR_STATE_V1 -->"
	state_comment = {"id": 2, "user": {"login": BOT}, "body": state_body}
	result, state, calls, posts = _run_close_hook(tmp_path,
		[_close_comment(1), state_comment], ["ai:unblock-closed"], "failed")
	assert result.returncode == 0, result.stderr
	assert "outcome=refused reason=stale_marker" in result.stdout
	assert state["status"] == "failed" and calls == [] and posts == []

	result, state, calls, posts = _run_close_hook(tmp_path,
		[state_comment, _close_comment(3)], ["ai:unblock-closed"], "failed")
	assert result.returncode == 10, result.stderr
	assert state["status"] == "abandoned" and len(calls) == 1 and posts == ["posted"]


def test_project_close_retry_allows_its_own_abandoned_state_write(tmp_path: Path) -> None:
	result, state, calls, posts = _run_close_hook(tmp_path,
		[_close_comment(1), {"id": 2, "user": {"login": BOT}, "body": "<!-- ORCHESTRATOR_STATE_V1\n{}\nORCHESTRATOR_STATE_V1 -->"}],
		["ai:unblock-closed"], "abandoned")
	assert result.returncode == 10, result.stderr
	assert state["status"] == "abandoned" and len(calls) == 1 and posts == []


def _run_fixup_hook(tmp_path: Path, item: int, members: list[int], pr: dict | None = None, state: dict | None = None,
	trusted_members: list[int] | None = None, include_trusted_state_comment: bool = True,
	trusted_integration_branch: str | None = None, request_body: str | None = None,
	tracking_labels: list[str] | None = None) -> tuple[subprocess.CompletedProcess[str], dict, list[str], list[str]]:
	text = POLLER.read_text(encoding="utf-8")
	start = text.index("handle_unblock_judge_project_hooks() {")
	hook = text[start:text.index("\n}\n", start) + 3]
	state_file = tmp_path / "project.json"
	current = state or {"integration_branch": "orchestrator/project-40", "current_wave": 1,
		"status": "failed", "issue_number_map": {f"issue-{n}": n for n in members}, "waves": [{"issues": []}]}
	state_file.write_text(json.dumps(current), encoding="utf-8")
	pr_calls = tmp_path / "pr_calls"
	creates = tmp_path / "creates"
	trusted_state = dict(current, issue_number_map={f"issue-{n}": n for n in (members if trusted_members is None else trusted_members)},
		integration_branch=trusted_integration_branch or current["integration_branch"])
	payload = json.dumps(trusted_state).encode("utf-8")
	manifest = hashlib.sha256(payload).hexdigest()
	comments = [{"id": 10, "user": {"login": BOT}, "body": request_body if request_body is not None else f"<!-- ai:unblock-fixup-request:v1 item={item} id=unblock-{item}-r1 -->\n### Narrow the fix\nOnly this part."}]
	if include_trusted_state_comment:
		comments.insert(0, {"user": {"login": BOT}, "body": f"<!-- ORCHESTRATOR_STATE_V2 part=1/1 manifest={manifest} -->\n{base64.b64encode(payload).decode('ascii')}\nORCHESTRATOR_STATE_V2 -->"})
	if trusted_members is not None:
		forged_payload = json.dumps(current).encode("utf-8")
		forged_manifest = hashlib.sha256(forged_payload).hexdigest()
		comments.insert(1, {"user": {"login": "mallory"},
			"body": f"<!-- ORCHESTRATOR_STATE_V2 part=1/1 manifest={forged_manifest} -->\n{base64.b64encode(forged_payload).decode('ascii')}\nORCHESTRATOR_STATE_V2 -->"})
	harness = '''
has_label() { printf '%s' "$1" | jq -e --arg l "$2" 'type == "array" and index($l) != null' >/dev/null 2>&1; }
unblock_trusted_login() { UNBLOCK_TRUSTED_LOGIN=pipeline-bot; }
_fetch_pr_json() { echo "$1" >> "$PR_CALLS_FILE"; printf '%s\\n' "$MOCK_PR_JSON"; }
ensure_label_exists() { :; }
engine_label_create_args() { :; }
gh_retry() {
	if [ "$1 $2 $3" = "gh issue create" ]; then
		echo create >> "$CREATES_FILE"
		printf '%s\n' "$@" >> "$CREATES_FILE.args"
		echo https://github.com/o/r/issues/901
	else
		printf '%s\n' "$*" >> "$CREATES_FILE.other"
	fi
}
post_state_comment() { :; }
post_tracking_comment() { :; }
''' + hook + '\nhandle_unblock_judge_project_hooks\n'
	env = dict(os.environ, STATE_FILE=str(state_file), PR_CALLS_FILE=str(pr_calls), CREATES_FILE=str(creates),
		MOCK_PR_JSON=json.dumps(pr) if pr is not None else "{}", TRACKING_NUM="40", TRACKING_LABELS=json.dumps(tracking_labels or []),
		GITHUB_REPOSITORY="o/r", PROJECT_STATUS="failed", COMMENTS=json.dumps(comments), UNBLOCK_JUDGE_ENABLED="true")
	result = subprocess.run(["bash", "-c", harness], env=env, capture_output=True, text=True, check=False)
	return result, json.loads(state_file.read_text(encoding="utf-8")), pr_calls.read_text().splitlines() if pr_calls.exists() else [], creates.read_text().splitlines() if creates.exists() else []


@pytest.mark.parametrize("item,members", [(5, [5]), (40, [])])
def test_fixup_hook_accepts_project_members_without_pr_read(tmp_path: Path, item: int, members: list[int]) -> None:
	result, state, calls, creates = _run_fixup_hook(tmp_path, item, members)
	assert result.returncode == 0, result.stderr
	assert calls == [] and creates == ["create"]
	assert state["issue_number_map"][f"unblock-{item}-r1"] == 901


def _reissue_state(entries: list[dict], extra_map: dict | None = None) -> dict:
	return {"integration_branch": "orchestrator/project-40", "current_wave": 1, "status": "failed",
		"issue_number_map": dict({"issue-5": 5}, **(extra_map or {})), "waves": [{"issues": entries}]}


REISSUE_BODY = "<!-- ai:unblock-fixup-request:v1 item=5 id=unblock-5-r1 -->\n### Re-issue of #5: Pin the action\n\nRe-issued by the unblock judge from #5."


def test_fixup_hook_reissue_takes_the_original_wave_entry(tmp_path: Path) -> None:
	# Incident #7355: the re-issue was appended next to the closed original,
	# so the project read as failed with "#7357: closed".
	state = _reissue_state([{"id": "issue-5", "github_issue": 5, "status": "in_progress"}])
	result, state, _calls, creates = _run_fixup_hook(tmp_path, 5, [5], state=state, request_body=REISSUE_BODY)
	assert result.returncode == 0, result.stderr
	assert creates == ["create"]
	issues = state["waves"][0]["issues"]
	assert len(issues) == 1
	assert issues[0]["id"] == "issue-5" and issues[0]["github_issue"] == 901 and issues[0]["status"] == "pending"
	assert issues[0]["unblock_request_id"] == "unblock-5-r1" and issues[0]["unblock_reissued_from"] == 5
	# The request id is recorded too, so a later re-issue of the entry cannot hide it.
	assert state["issue_number_map"] == {"issue-5": 901, "unblock-5-r1": 901}
	assert state["status"] == "in_progress"
	assert "retarget=true" in result.stdout
	# The closed original gets no "waiting for fix-up" marker.
	assert not (tmp_path / "creates.other").exists()


def test_fixup_hook_reissue_is_not_filed_twice(tmp_path: Path) -> None:
	state = _reissue_state([{"id": "issue-5", "github_issue": 901, "status": "pending", "unblock_request_id": "unblock-5-r1"}])
	state["issue_number_map"] = {"issue-5": 901}
	result, after, _calls, creates = _run_fixup_hook(tmp_path, 5, [901], state=state, request_body=REISSUE_BODY)
	assert result.returncode == 0, result.stderr
	assert creates == [] and after == state


def test_fixup_hook_marks_an_earlier_appended_reissue_original_skipped(tmp_path: Path) -> None:
	state = _reissue_state([
		{"id": "issue-5", "github_issue": 5, "status": "closed"},
		{"id": "unblock-5-r1", "github_issue": 901, "status": "done"},
	], {"unblock-5-r1": 901})
	result, after, _calls, creates = _run_fixup_hook(tmp_path, 5, [5], state=state, request_body=REISSUE_BODY)
	assert result.returncode == 0, result.stderr
	assert creates == []
	original, successor = after["waves"][0]["issues"]
	assert original["status"] == "skipped" and original["unblock_superseded_by"] == 901
	assert successor == {"id": "unblock-5-r1", "github_issue": 901, "status": "done"}
	# A failed project resumes, or the main loop skips it as terminal.
	assert after["status"] == "in_progress"
	assert "outcome=superseded" in result.stdout


@pytest.mark.parametrize("labels,integration_failed", [
	(["ai:validation-failed"], False),
	(["ai:security-pass-failed"], False),
	(["ai:blocked"], False),
	(["ai:needs-human"], False),
	([], True),
])
def test_fixup_hook_repair_keeps_an_unrelated_failure(tmp_path: Path, labels: list[str], integration_failed: bool) -> None:
	# The repair skips the original but must not clear a failure it did not cause.
	state = _reissue_state([
		{"id": "issue-5", "github_issue": 5, "status": "closed"},
		{"id": "unblock-5-r1", "github_issue": 901, "status": "done"},
	], {"unblock-5-r1": 901})
	if integration_failed:
		state["integration_sync_status"] = "failed"
	result, after, _calls, creates = _run_fixup_hook(tmp_path, 5, [5], state=state, request_body=REISSUE_BODY,
		tracking_labels=labels)
	assert result.returncode == 0, result.stderr
	assert creates == []
	assert after["waves"][0]["issues"][0]["status"] == "skipped"
	assert after["status"] == "failed"
	assert "outcome=superseded" in result.stdout


@pytest.mark.parametrize("entries", [
	[{"id": "issue-5", "github_issue": 5, "status": "merged"}],
	[{"id": "issue-5", "github_issue": 5, "status": "skipped"}],
])
def test_fixup_hook_leaves_a_finished_original_alone(tmp_path: Path, entries: list[dict]) -> None:
	state = _reissue_state(entries + [{"id": "unblock-5-r1", "github_issue": 901, "status": "pending"}], {"unblock-5-r1": 901})
	result, after, _calls, creates = _run_fixup_hook(tmp_path, 5, [5], state=state, request_body=REISSUE_BODY)
	assert result.returncode == 0, result.stderr
	assert creates == [] and after == state


def test_fixup_hook_reissue_never_revives_a_skipped_original(tmp_path: Path) -> None:
	# A later re-issue request must not set a superseded (skipped) entry back to pending.
	skipped = {"id": "issue-5", "github_issue": 5, "status": "skipped", "unblock_superseded_by": 900}
	state = _reissue_state([skipped])
	body = REISSUE_BODY.replace("unblock-5-r1", "unblock-5-r2")
	result, after, _calls, creates = _run_fixup_hook(tmp_path, 5, [5], state=state, request_body=body)
	assert result.returncode == 0, result.stderr
	assert creates == ["create"]
	assert after["waves"][0]["issues"] == [skipped, {"id": "unblock-5-r2", "github_issue": 901, "status": "pending"}]
	assert "retarget=false" in result.stdout


@pytest.mark.parametrize("body", [
	# A security original stays open, so its successor is appended.
	"<!-- ai:unblock-fixup-request:v1 item=5 id=unblock-5-r1 -->\n### Re-issue of #5: Pin the action\n\n<!-- ai:security-finding:abc-1 -->\nRe-issued.",
	# A fix-up or descope keeps the original, which resumes after it merges.
	"<!-- ai:unblock-fixup-request:v1 item=5 id=unblock-5-r1 -->\n### Unblock fix-up for #5: Re-issue of #5: old title\nOnly this part.",
])
def test_fixup_hook_appends_when_the_original_stays(tmp_path: Path, body: str) -> None:
	state = _reissue_state([{"id": "issue-5", "github_issue": 5, "status": "in_progress"}])
	result, after, _calls, creates = _run_fixup_hook(tmp_path, 5, [5], state=state, request_body=body)
	assert result.returncode == 0, result.stderr
	assert creates == ["create"]
	assert after["waves"][0]["issues"] == [
		{"id": "issue-5", "github_issue": 5, "status": "in_progress"},
		{"id": "unblock-5-r1", "github_issue": 901, "status": "pending"},
	]
	assert after["issue_number_map"]["unblock-5-r1"] == 901
	assert "retarget=false" in result.stdout
	assert "ai:unblock-wait:v1 item=5 fixup=901" in (tmp_path / "creates.other").read_text(encoding="utf-8")


@pytest.mark.parametrize("finding_line,labelled", [
	("<!-- ai:security-finding:abc-1 -->", True),
	("<!-- ai:security-finding:abc def -->", False),
	("", False),
])
def test_fixup_hook_labels_security_successor(tmp_path: Path, finding_line: str, labelled: bool) -> None:
	body = f"<!-- ai:unblock-fixup-request:v1 item=5 id=unblock-5-r1 -->\n### Re-issue\n\n{finding_line}\nRe-issued."
	result, state, _calls, creates = _run_fixup_hook(tmp_path, 5, [5], request_body=body)
	assert result.returncode == 0, result.stderr
	assert creates == ["create"] and state["issue_number_map"]["unblock-5-r1"] == 901
	args = (tmp_path / "creates.args").read_text(encoding="utf-8").splitlines()
	assert ("ai:security" in args) is labelled
	assert "ai:orchestrator-managed" in args


def test_fixup_hook_reports_malformed_trusted_request(tmp_path: Path) -> None:
	result, state, calls, creates = _run_fixup_hook(tmp_path, 5, [5],
		request_body="<!-- ai:unblock-fixup-request:v1 item=5 id=bad -->\n### Narrow the fix")
	assert result.returncode == 0, result.stderr
	assert "action=fixup comment=10 outcome=invalid_request" in result.stdout
	assert calls == creates == [] and "unblock-5-r1" not in state["issue_number_map"]


def test_fixup_hook_accepts_verified_same_repo_pr(tmp_path: Path) -> None:
	pr = {"number": 7, "base": {"ref": "orchestrator/project-40"},
		"head": {"ref": "ai/issue-5", "repo": {"full_name": "O/R"}}}
	result, state, calls, creates = _run_fixup_hook(tmp_path, 7, [5], pr)
	assert result.returncode == 0, result.stderr
	assert calls == ["7"] and creates == ["create"]
	assert state["issue_number_map"]["unblock-7-r1"] == 901


def test_fixup_hook_uses_trusted_membership_for_known_issue(tmp_path: Path) -> None:
	result, state, calls, creates = _run_fixup_hook(tmp_path, 5, [], trusted_members=[5])
	assert result.returncode == 0, result.stderr
	assert calls == [] and creates == ["create"]
	assert state["issue_number_map"]["unblock-5-r1"] == 901


def test_fixup_hook_rejects_preexisting_request_with_only_untrusted_membership(tmp_path: Path) -> None:
	pr = {"number": 7, "base": {"ref": "orchestrator/project-40"},
		"head": {"ref": "ai/issue-5", "repo": {"full_name": "o/r"}}}
	result, state, calls, creates = _run_fixup_hook(tmp_path, 7, [5], pr, trusted_members=[])
	assert result.returncode == 0, result.stderr
	assert "outcome=binding_unverified reason=not_member" in result.stdout
	assert state["unblock_fixup_rejected_ids"] == ["unblock-7-r1"]
	assert calls == ["7"] and creates == []


@pytest.mark.parametrize(("pr", "reason"), [
	({"number": 7, "base": {"ref": "orchestrator/project-40"},
		"head": {"ref": "ai/issue-5", "repo": {"full_name": "evil/r"}}}, "head_repo"),
	({"number": 7, "base": {"ref": "orchestrator/project-40"},
		"head": {"ref": "ai/issue-99", "repo": {"full_name": "o/r"}}}, "not_member"),
])
def test_fixup_hook_does_not_treat_forged_state_pr_as_project_issue(tmp_path: Path, pr: dict, reason: str) -> None:
	result, state, calls, creates = _run_fixup_hook(tmp_path, 7, [5, 7, 99], pr, trusted_members=[5])
	assert result.returncode == 0, result.stderr
	assert f"outcome=binding_unverified reason={reason}" in result.stdout
	assert state["unblock_fixup_rejected_ids"] == ["unblock-7-r1"]
	assert calls == ["7"] and creates == []


def test_fixup_hook_retries_when_trusted_state_is_unavailable(tmp_path: Path) -> None:
	pr = {"number": 7, "base": {"ref": "orchestrator/project-40"},
		"head": {"ref": "ai/issue-5", "repo": {"full_name": "o/r"}}}
	result, state, calls, creates = _run_fixup_hook(tmp_path, 7, [5], pr, include_trusted_state_comment=False)
	assert result.returncode == 0, result.stderr
	assert "outcome=binding_unavailable" in result.stdout
	assert "unblock_fixup_rejected_ids" not in state
	assert "reason=trusted_state" in result.stdout
	assert calls == [] and creates == []
	result, state, calls, creates = _run_fixup_hook(tmp_path, 7, [5], pr, state)
	assert result.returncode == 0, result.stderr
	assert calls == ["7"] and creates == ["create"]
	assert state["issue_number_map"]["unblock-7-r1"] == 901


def test_fixup_hook_forged_membership_defers_without_trusted_state(tmp_path: Path) -> None:
	pr = {"number": 7, "base": {"ref": "orchestrator/project-40"},
		"head": {"ref": "ai/issue-5", "repo": {"full_name": "evil/r"}}}
	result, state, calls, creates = _run_fixup_hook(tmp_path, 7, [5, 7], pr, trusted_members=[], include_trusted_state_comment=False)
	assert result.returncode == 0, result.stderr
	assert "outcome=binding_unavailable reason=trusted_state" in result.stdout
	assert "unblock_fixup_rejected_ids" not in state
	assert calls == [] and creates == []
	result, state, calls, creates = _run_fixup_hook(tmp_path, 7, [5, 7], pr, state, trusted_members=[5])
	assert result.returncode == 0, result.stderr
	assert "outcome=binding_unverified reason=head_repo" in result.stdout
	assert state["unblock_fixup_rejected_ids"] == ["unblock-7-r1"]
	assert calls == ["7"] and creates == []


@pytest.mark.parametrize(("pr", "reason"), [
	({"number": 7, "base": {"ref": "orchestrator/project-40"}, "head": {"ref": "ai/issue-5", "repo": {"full_name": "evil/r"}}}, "head_repo"),
	({"number": 7, "base": {"ref": "orchestrator/project-40"}, "head": {"ref": "ai/issue-5", "repo": None}}, "head_repo"),
	({"number": 7, "base": {"ref": "orchestrator/project-40"}, "head": {"ref": "feature/x", "repo": {"full_name": "o/r"}}}, "head_ref"),
	({"number": 7, "base": {"ref": "orchestrator/project-40"}, "head": {"ref": "ai/issue-99", "repo": {"full_name": "o/r"}}}, "not_member"),
	({"number": 7, "base": {"ref": "main"}, "head": {"ref": "ai/issue-5", "repo": {"full_name": "o/r"}}}, "base"),
])
def test_fixup_hook_remembers_definitive_pr_rejection(tmp_path: Path, pr: dict, reason: str) -> None:
	result, state, calls, creates = _run_fixup_hook(tmp_path, 7, [5], pr)
	assert result.returncode == 0, result.stderr
	assert f"outcome=binding_unverified reason={reason}" in result.stdout
	assert state["unblock_fixup_rejected_ids"] == ["unblock-7-r1"]
	assert calls == ["7"] and creates == []
	result, state, calls, creates = _run_fixup_hook(tmp_path, 7, [5], pr, state)
	assert result.returncode == 0, result.stderr
	assert calls == ["7"] and creates == []  # No new read on the next tick.


def test_fixup_hook_rejects_integration_branch_drift(tmp_path: Path) -> None:
	state = {"integration_branch": "orchestrator/project-99", "current_wave": 1, "status": "failed",
		"issue_number_map": {"issue-5": 5}, "waves": [{"issues": []}]}
	pr = {"number": 7, "base": {"ref": "orchestrator/project-40"},
		"head": {"ref": "ai/issue-5", "repo": {"full_name": "o/r"}}}
	result, state, calls, creates = _run_fixup_hook(tmp_path, 7, [5], pr, state)
	assert result.returncode == 0, result.stderr
	assert "outcome=binding_unverified reason=base" in result.stdout
	assert state["unblock_fixup_rejected_ids"] == ["unblock-7-r1"]
	assert calls == ["7"] and creates == []


def test_fixup_hook_defers_working_state_drift_without_permanent_rejection(tmp_path: Path) -> None:
	state = {"integration_branch": "orchestrator/project-99", "current_wave": 1, "status": "failed",
		"issue_number_map": {"issue-5": 5}, "waves": [{"issues": []}]}
	pr = {"number": 7, "base": {"ref": "orchestrator/project-40"},
		"head": {"ref": "ai/issue-5", "repo": {"full_name": "o/r"}}}
	result, state, calls, creates = _run_fixup_hook(tmp_path, 7, [5], pr, state,
		trusted_integration_branch="orchestrator/project-40")
	assert result.returncode == 0, result.stderr
	assert "outcome=binding_unavailable reason=state_drift" in result.stdout
	assert "unblock_fixup_rejected_ids" not in state
	assert calls == ["7"] and creates == []
	state["integration_branch"] = "orchestrator/project-40"
	result, state, calls, creates = _run_fixup_hook(tmp_path, 7, [5], pr, state)
	assert result.returncode == 0, result.stderr
	assert calls == ["7", "7"] and creates == ["create"]
	assert state["issue_number_map"]["unblock-7-r1"] == 901


TRIAGE_REQUEST = ("<!-- ai:unblock-fixup-request:v1 item=1022 id=unblock-1022-r1 owner_pr=1019 -->\n"
	"### Unblock operator step for #1022: CI failure\nPin the lockfile.")


def test_fixup_hook_binds_triage_request_through_owner_pr(tmp_path: Path) -> None:
	# #10877: check-triage issue #1022 is not a project member; its fix-up binds
	# through owning PR #1019, merged into this project's branch from a member head.
	pr = {"number": 1019, "base": {"ref": "orchestrator/project-40"},
		"head": {"ref": "ai/issue-5", "repo": {"full_name": "o/r"}}}
	result, state, calls, creates = _run_fixup_hook(tmp_path, 1022, [5], pr, request_body=TRIAGE_REQUEST)
	assert result.returncode == 0, result.stderr
	assert calls == ["1019"] and creates == ["create"]
	assert state["issue_number_map"]["unblock-1022-r1"] == 901
	assert "ai:unblock-wait:v1 item=1022 fixup=901" in (tmp_path / "creates.other").read_text(encoding="utf-8")
	body = (tmp_path / "creates.args").read_text(encoding="utf-8")
	assert "- Integration branch: orchestrator/project-40" in body


@pytest.mark.parametrize(("pr", "reason"), [
	({"number": 1019, "base": {"ref": "main"}, "head": {"ref": "ai/issue-5", "repo": {"full_name": "o/r"}}}, "base"),
	({"number": 1018, "base": {"ref": "orchestrator/project-40"}, "head": {"ref": "ai/issue-5", "repo": {"full_name": "o/r"}}}, "base"),
	({"number": 1019, "base": {"ref": "orchestrator/project-40"}, "head": {"ref": "ai/issue-99", "repo": {"full_name": "o/r"}}}, "not_member"),
	({"number": 1019, "base": {"ref": "orchestrator/project-40"}, "head": {"ref": "ai/issue-5", "repo": {"full_name": "evil/r"}}}, "head_repo"),
])
def test_fixup_hook_rejects_triage_request_with_unbound_owner_pr(tmp_path: Path, pr: dict, reason: str) -> None:
	result, state, calls, creates = _run_fixup_hook(tmp_path, 1022, [5], pr, request_body=TRIAGE_REQUEST)
	assert result.returncode == 0, result.stderr
	assert f"id=unblock-1022-r1 item=1022 outcome=binding_unverified reason={reason}" in result.stdout
	assert state["unblock_fixup_rejected_ids"] == ["unblock-1022-r1"]
	assert calls == ["1019"] and creates == []


@pytest.mark.parametrize("first_line", [
	"<!-- ai:unblock-fixup-request:v1 item=1022 id=unblock-1022-r1 owner_pr=0 -->",
	"<!-- ai:unblock-fixup-request:v1 item=1022 id=unblock-1022-r1 owner_pr=x -->",
	"<!-- ai:unblock-fixup-request:v1 item=1022 id=unblock-1022-r1 owner_pr=1019 owner_pr=1019 -->",
])
def test_fixup_hook_refuses_a_malformed_owner_pr(tmp_path: Path, first_line: str) -> None:
	result, state, calls, creates = _run_fixup_hook(tmp_path, 1022, [5], request_body=first_line + "\n### T\nBody")
	assert result.returncode == 0, result.stderr
	assert "action=fixup comment=10 outcome=invalid_request" in result.stdout
	assert calls == creates == []


def test_fixup_hook_ignores_owner_pr_outside_the_first_line(tmp_path: Path) -> None:
	# Only line 0 is written by unblock_actions.py; the body is model text.
	body = "<!-- ai:unblock-fixup-request:v1 item=1022 id=unblock-1022-r1 -->\n### T\nowner_pr=1019 -->"
	result, _state, calls, creates = _run_fixup_hook(tmp_path, 1022, [5], request_body=body)
	assert result.returncode == 0, result.stderr
	assert calls == ["1022"] and creates == []
	assert "outcome=binding_unavailable reason=pr_read" in result.stdout


def test_fixup_hook_retries_unavailable_pr_read(tmp_path: Path) -> None:
	result, state, calls, creates = _run_fixup_hook(tmp_path, 7, [5])
	assert result.returncode == 0, result.stderr
	assert "outcome=binding_unavailable" in result.stdout
	assert "reason=pr_read" in result.stdout
	assert "unblock_fixup_rejected_ids" not in state
	assert calls == ["7"] and creates == []
	result, _, calls, _ = _run_fixup_hook(tmp_path, 7, [5], state=state)
	assert result.returncode == 0 and calls == ["7", "7"]


def test_fixup_hook_checks_head_and_remembers_rejected_ids() -> None:
	text = POLLER.read_text(encoding="utf-8")
	start = text.index("handle_unblock_judge_project_hooks() {")
	hook = text[start:text.index("\n}\n", start)]
	assert "head.repo.full_name" in hook
	assert "unblock_fixup_rejected_ids" in hook


def test_hand_overs_add_a_scanned_label_or_failed_state() -> None:
	text = POLLER.read_text(encoding="utf-8")
	assert text.count('unblock_handover_judge_output "llm_failed"') == 1
	assert text.count('unblock_handover_judge_output "unparseable"') == 1
	assert text.count("unblock_handover_merge_deferral ") == 2
	review = expanded_review_autofix_text()
	assert "llm_failed*|json_parse_failed*|missing_followup_details|merged_pr_unsafe_action|auto_merge_disabled|fix_no_changes_exhausted)" in review
	heal = (ROOT / "scripts/workflow_failure_heal_intake.sh").read_text(encoding="utf-8")
	assert 'gh_retry gh issue edit "${ISSUE_NUMBER}" --repo "${SOURCE_REPO}" --add-label "${ESCALATED_LABEL}"' in heal


def test_poll_workflow_stages_the_scan_and_passes_its_knobs() -> None:
	text = POLL_WORKFLOW.read_text(encoding="utf-8")
	assert "for unblock_asset in scripts/unblock_scan.py scripts/unblock_ledger.py scripts/orphan_fixup_close.py scripts/pipeline_watchdog.py; do" in text
	for name, default in (
		("UNBLOCK_JUDGE_ENABLED", "true"),
		("UNBLOCK_JUDGE_MAX_DISPATCH_PER_TICK", "5"),
		("UNBLOCK_JUDGE_MIN_BLOCKED_MINUTES", "30"),
		("UNBLOCK_JUDGE_RETRY_HOURS", "6"),
		("UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED", "true"),
		("UNBLOCK_JUDGE_HOLD_SATISFIED_BYPASS_ENABLED", "true"),
		("UNBLOCK_JUDGE_INFLIGHT_MINUTES", "60"),
		("UNBLOCK_JUDGE_ESCALATED_RECHECK_HOURS", "24"),
		("JUDGE_OUTPUT_FAILURE_MAX", "3"),
	):
		assert f"{name}: ${{{{ vars.{name} || '{default}' }}}}" in text
	# Issue #11348: every env block that runs the unblock scan forwards the bypass switch.
	retry_line = "UNBLOCK_JUDGE_RETRY_HOURS: ${{ vars.UNBLOCK_JUDGE_RETRY_HOURS || '6' }}"
	bypass_line = "UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED: ${{ vars.UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED || 'true' }}"
	assert text.count(retry_line) >= 3
	assert text.count(bypass_line) == text.count(retry_line)
	# Issue #12120: the same blocks forward the met-hold bypass switch.
	hold_line = "UNBLOCK_JUDGE_HOLD_SATISFIED_BYPASS_ENABLED: ${{ vars.UNBLOCK_JUDGE_HOLD_SATISFIED_BYPASS_ENABLED || 'true' }}"
	assert text.count(hold_line) == text.count(retry_line)
	yaml.safe_load(text)


@pytest.mark.parametrize("path", [".github/workflows/implement.yml", "scripts/implement_commit_changes.sh"])
def test_bulk_override_never_covers_canonical_deletions(path: str) -> None:
	# implement.yml sources the preflight guard from scripts/ (#9678); inline it.
	text = expanded_implement_text() if path == ".github/workflows/implement.yml" else (ROOT / path).read_text(encoding="utf-8")
	assert 'if [ "${UNBLOCK_BULK_DELETE_OVERRIDE:-false}" = "true" ] && [ -z "${canonical_deletions}" ] &&' in text
	assert 'unblock_protected_deletions="$(printf \'%s\\n\' "${deleted_staged}" | grep -iE \'^(\\.github|\\.claude|workflow-templates)(/|$)\' || true)"' in text
	assert '[ -z "${unblock_protected_deletions}" ] &&' in text
	assert '--argjson paths "${UNBLOCK_BULK_DELETE_PATHS:-null}"' in text
	assert 'UNBLOCK_BULK_DELETE_OVERRIDE outcome=skip reason=protected_automation_paths' in text
	assert '[ "${unblock_bulk_override_applies}" != "true" ]; then' in text


def test_bulk_override_spend_and_judge_log_reference_extract_scalar_captures() -> None:
	implement = (ROOT / ".github/workflows/implement.yml").read_text(encoding="utf-8")
	assert 'scan("<!-- ai:unblock-override-used:v1 comment=([0-9]+) -->") | .[0]' in implement
	assert 'last // "" | rtrimstr("\\r")' in implement
	assert 'capture("(?m)^Approved deletions: (?<paths>\\\\[[^\\\\r\\\\n]*\\\\])\\\\r?$")' in implement
	judge = (ROOT / "scripts/unblock_judge.sh").read_text(encoding="utf-8")
	assert 'reason=rejection_run_unbound' in implement
	assert 'reason=rejection_snapshot_unverified' in implement
	assert 'actions/runs/${rejection_run_id}/artifacts?per_page=100' in implement
	assert 'reason=approved_paths_not_rejected' in implement
	assert '--approved-json "${approved_deletions}"' in implement
	assert '(.created_at | type == "string") and .created_at <= $approved_at' in implement
	assert implement.index('--approved-json "${approved_deletions}"') < implement.index('ai:unblock-override-used:v1 comment=${override_comment_id}')
	assert 'scan("/actions/runs/([0-9]+)") | .[0]' in judge


def _verdict_comment(verdict: str, hours_ago: float, login: str = BOT) -> dict:
	return {"login": login, "created_at": _iso(hours_ago),
		"body": f"## Unblock judge\n<!-- ai:unblock:v1 item=1 stop=blocked fingerprint=0123456789ab verdict={verdict} round=3 -->"}


def test_needs_human_parked_item_is_skipped_until_a_person_acts() -> None:
	search = [_item(1, ["ai:blocked", "ai:needs-human"])]
	parked = _select(search, {"1": _details("ai:needs-human", 10, [_verdict_comment("close", 8)])})
	assert parked["dispatch"] == [] and parked["skipped"] == {"parked": 1}
	project = _select([_item(40, ["ai:orchestrator-tracking", "ai:needs-human"])],
		{"40": _details("ai:needs-human", 10, [_verdict_comment("close", 8)])}, failed=[40])
	assert project["dispatch"] == [] and project["skipped"] == {"parked": 1}


def test_needs_human_without_a_trusted_close_marker_is_still_judged() -> None:
	search = [_item(1, ["ai:needs-human"])]
	for comments in ([], [_verdict_comment("retry_budget", 8)], [_verdict_comment("close", 8, login="mallory")]):
		result = _select(search, {"1": _details("ai:needs-human", 10, comments)})
		assert result["dispatch"] == [{"item": 1, "kind": "issue"}], comments
	no_label = _select([_item(1, ["ai:blocked"])], {"1": _details("ai:blocked", 10, [_verdict_comment("close", 8)])})
	assert no_label["dispatch"] == [{"item": 1, "kind": "issue"}]


def test_needs_human_kill_switch_lets_parked_items_reach_the_judge(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("NEEDS_HUMAN_DIGEST_ENABLED", "false")
	search = [_item(1, ["ai:blocked", "ai:needs-human"])]
	result = _select(search, {"1": _details("ai:needs-human", 10, [_verdict_comment("close", 8)])})
	assert result["dispatch"] == [{"item": 1, "kind": "issue"}]


def test_needs_human_item_missing_from_the_digest_is_judged_again() -> None:
	search = [_item(1, ["ai:blocked", "ai:needs-human"])]
	details = {"1": _details("ai:needs-human", 10, [_verdict_comment("close", 8)])}
	assert _select(search, details, parked=[1])["skipped"] == {"parked": 1}
	# Labelled with a close marker but no digest line (a failed digest write).
	assert _select(search, details, parked=[])["dispatch"] == [{"item": 1, "kind": "issue"}]


def test_poller_passes_the_digest_items_to_the_scan() -> None:
	text = POLLER.read_text(encoding="utf-8")
	body = text[text.index("run_unblock_scan() {"):text.index("\n}\n", text.index("run_unblock_scan() {"))]
	assert body.count('${parked_args[@]+"${parked_args[@]}"}') == 2
	prune = text[text.index("needs_human_digest_prune() {"):text.index("\n}\n", text.index("needs_human_digest_prune() {"))]
	assert prune.index('rm -f "${NEEDS_HUMAN_PARKED_ITEMS_FILE}"') < prune.index("needs-human prune")


# --- terminal items that nothing has changed for (issue: escalated fix-ups and
# parked `close` verdicts were re-dispatched every hour / every six hours) -----

def _escalated(item: int, hours_ago: float, login: str = BOT) -> dict:
	return {"login": login, "created_at": _iso(hours_ago),
		"body": f"This is the unblock judge's fix-up, and it is blocked.\n<!-- ai:unblock-fixup-escalated:v1 item={item} -->"}


def _judge_run(item: int, hours_ago: float) -> dict:
	return {"display_title": f"Unblock judge #{item}", "status": "completed", "created_at": _iso(hours_ago)}


def test_escalated_fixup_is_not_dispatched_every_hour() -> None:
	search = [_item(77, ["ai:blocked"])]
	details = {"77": _details("ai:blocked", 80, [_escalated(77, 70)])}
	# Judged an hour ago (the hourly in-flight cooldown has just ended): skipped.
	result = _select(search, details, [_judge_run(77, 1.5)])
	assert result["dispatch"] == [] and result["skipped"] == {"fixup_escalated": 1}
	# One recheck per day goes through, for the automation-path re-grant.
	assert _select(search, details, [_judge_run(77, 25)])["dispatch"] == [{"item": 77, "kind": "issue"}]
	# A run that fell out of the 50-run window is never a reason to skip.
	assert _select(search, details, [_judge_run(5, 1.5)])["dispatch"] == [{"item": 77, "kind": "issue"}]
	# A cancelled or startup-failed run never judged the item, so it starts no window.
	for conclusion in ("cancelled", "startup_failure"):
		run = dict(_judge_run(77, 1.5), conclusion=conclusion)
		assert _select(search, details, [run])["dispatch"] == [{"item": 77, "kind": "issue"}], conclusion
	# The recheck window is a knob; 0 restores the old behaviour.
	assert _select(search, details, [_judge_run(77, 1.5)], escalated_recheck=dt.timedelta(hours=1))["dispatch"] == [{"item": 77, "kind": "issue"}]
	assert _select(search, details, [_judge_run(77, 1.5)], escalated_recheck=dt.timedelta(0))["dispatch"] == [{"item": 77, "kind": "issue"}]


def test_escalated_marker_counts_only_from_the_pipeline_and_for_the_same_item() -> None:
	search = [_item(77, ["ai:blocked"])]
	runs = [_judge_run(77, 1.5)]
	for comment in (_escalated(77, 70, login="mallory"), _escalated(78, 70),
			dict(_escalated(77, 70), body="quoted\n<!-- ai:unblock-fixup-escalated:v1 item=77 -->\nand more")):
		result = _select(search, {"77": _details("ai:blocked", 80, [comment])}, runs)
		assert result["dispatch"] == [{"item": 77, "kind": "issue"}], comment


def test_parked_close_with_a_dropped_park_label_is_not_judged_again() -> None:
	# fun-token-multi-chain#639: round 3 `close` at T, ai:needs-human applied a
	# second later, then the poller's label repair dropped it (ai:blocked wins
	# the phase group). Round 4 followed six hours later with the same fingerprint.
	search = [_item(639, ["ai:orchestrator-managed", "ai:blocked"])]
	closed = _verdict_comment("close", 8)
	closed["body"] = closed["body"].replace("item=1", "item=639")
	details = {"639": {"labeled": [{"label": "ai:blocked", "created_at": _iso(15)}, {"label": "ai:needs-human", "created_at": _iso(7.99)}],
		"comments": [closed]}}
	result = _select(search, details)
	assert result["dispatch"] == [] and result["skipped"] == {"terminal_unchanged": 1}


def _dropped_park_case() -> tuple[list, dict]:
	closed = _verdict_comment("close", 8)
	closed["body"] = closed["body"].replace("item=1", "item=639")
	details = {"labeled": [{"label": "ai:blocked", "created_at": _iso(15)}, {"label": "ai:needs-human", "created_at": _iso(7.99)}],
		"comments": [closed]}
	return [_item(639, ["ai:blocked"])], {"639": details}


def test_parked_close_is_judged_again_once_something_material_changes() -> None:
	search, details = _dropped_park_case()
	assert _select(search, details)["skipped"] == {"terminal_unchanged": 1}
	issue = [{"item": 639, "kind": "issue"}]
	# The block was applied again after the verdict: a new block episode.
	details["639"]["labeled"].append({"label": "ai:blocked", "created_at": _iso(3)})
	assert _select(search, details)["dispatch"] == issue
	details["639"]["labeled"].pop()
	# So does another block label applied after the verdict and since removed.
	details["639"]["labeled"].append({"label": "ai:validation-failed", "created_at": _iso(3)})
	assert _select(search, details)["dispatch"] == issue
	details["639"]["labeled"].pop()
	# A new pipeline comment (new evidence) or a human comment re-arms it...
	for login in (BOT, "alice"):
		comments = details["639"]["comments"]
		comments.append({"login": login, "body": "Implementation blocked: human input required.", "created_at": _iso(2)})
		assert _select(search, details)["dispatch"] == issue, login
		comments.pop()
	# ...but the judge's own markers, orchestrator state and bots do not.
	for login, body in ((BOT, "<!-- ai:unblock-wait:v1 item=639 fixup=9 -->"), (BOT, "<!-- ORCHESTRATOR_STATE_V2 part=1/1 -->"),
			("github-actions[bot]", "CI finished")):
		comments = details["639"]["comments"]
		comments.append({"login": login, "body": body, "created_at": _iso(2)})
		assert _select(search, details)["dispatch"] == [], body
		comments.pop()
	# A different stop is a different fingerprint.
	assert _select([_item(639, ["ai:blocked", "ai:validation-failed"])], details)["skipped"] == {"terminal_unchanged": 1}
	assert _select([_item(639, ["ai:scope-blocked", "ai:blocked"])], details)["dispatch"] == issue


def test_park_alert_claim_comment_is_not_new_evidence() -> None:
	# Stuck-states P6b: the trusted alert claim posted on a parked item must not
	# re-arm it; a forged one from another login still counts as a human comment.
	search, details = _dropped_park_case()
	claim = "Needs-human alert attempt recorded for this parking.\n\n<!-- ai:unblock-park-alert:v1 item=639 parked=2026-10-04T10:00:00Z state=confirmed message=42 -->"
	details["639"]["comments"].append({"login": BOT, "body": claim, "created_at": _iso(2)})
	result = _select(search, details)
	assert result["dispatch"] == [] and result["skipped"] == {"terminal_unchanged": 1}
	details["639"]["comments"][-1]["login"] = "mallory"
	assert _select(search, details)["dispatch"] == [{"item": 639, "kind": "issue"}]


def test_parked_close_skip_needs_proof_the_park_ran_and_stays_off_for_other_cases(monkeypatch: pytest.MonkeyPatch) -> None:
	search, details = _dropped_park_case()
	issue = [{"item": 639, "kind": "issue"}]
	# No ai:needs-human event after the verdict: the park may have failed, so the judge retries it.
	no_park = {"639": dict(details["639"], labeled=[details["639"]["labeled"][0]])}
	assert _select(search, no_park)["dispatch"] == issue
	# A non-close verdict is not terminal.
	retry = {"639": dict(details["639"], comments=[dict(_verdict_comment("retry_budget", 8), body=_verdict_comment("retry_budget", 8)["body"].replace("item=1", "item=639"))])}
	assert _select(search, retry)["dispatch"] == issue
	# A marker for another item (on a tracking issue) does not count.
	other = {"639": dict(details["639"], comments=[_verdict_comment("close", 8)])}
	assert _select(search, other)["dispatch"] == issue
	# Pull requests keep being judged (their fingerprint holds failing checks the scan cannot see).
	assert _select([_item(639, ["ai:blocked"], pr=True)], details)["dispatch"] == [{"item": 639, "kind": "pr"}]
	# A failed project is handled by the park label as before.
	assert _select([_item(639, ["ai:orchestrator-tracking", "ai:blocked"])], details, failed=[639])["dispatch"] == [{"item": 639, "kind": "project"}]
	# With the digest off the judge's close really closes the item.
	monkeypatch.setenv("NEEDS_HUMAN_DIGEST_ENABLED", "false")
	assert _select(search, details)["dispatch"] == issue


def test_poller_passes_the_escalated_recheck_to_both_scan_calls() -> None:
	text = POLLER.read_text(encoding="utf-8")
	body = text[text.index("run_unblock_scan() {"):text.index("\n}\n", text.index("run_unblock_scan() {"))]
	assert body.count('--escalated-recheck-hours "${UNBLOCK_JUDGE_ESCALATED_RECHECK_HOURS:-24}"') == 2
	# _last_run_times reads `conclusion` to ignore cancelled and startup-failed runs.
	assert "{display_title, name, status, conclusion, created_at}" in body


def test_cli_escalated_recheck_flag(tmp_path: Path) -> None:
	(tmp_path / "search.json").write_text(json.dumps([_item(77, ["ai:blocked"])]), encoding="utf-8")
	(tmp_path / "details.json").write_text(json.dumps({"77": _details("ai:blocked", 80, [_escalated(77, 70)])}), encoding="utf-8")
	(tmp_path / "runs.json").write_text(json.dumps([_judge_run(77, 1.5)]), encoding="utf-8")
	base = [sys.executable, str(SCRIPT), "select", "--search-file", str(tmp_path / "search.json"), "--details-file", str(tmp_path / "details.json"),
		"--runs-file", str(tmp_path / "runs.json"), "--trusted-login", BOT, "--now", "2026-10-04T12:00:00Z"]
	held = subprocess.run(base, capture_output=True, text=True, check=False)
	assert json.loads(held.stdout)["skipped"] == {"fixup_escalated": 1}
	off = subprocess.run(base + ["--escalated-recheck-hours", "0"], capture_output=True, text=True, check=False)
	assert json.loads(off.stdout)["dispatch"] == [{"item": 77, "kind": "issue"}]
	assert subprocess.run(base + ["--escalated-recheck-hours", "-1"], capture_output=True, text=True, check=False).returncode == 1


def test_wedged_queued_judge_run_no_longer_holds_the_scan(capsys) -> None:
	"""Issue #9473: a queued judge run older than ZOMBIE_RUN_MAX_QUEUED_HOURS is ignored."""
	search = [_item(1, ["ai:blocked"]), _item(2, ["ai:blocked"])]
	details = {str(n): _details("ai:blocked", 30) for n in (1, 2)}
	wedged = {"id": 43095142301, "display_title": "Unblock judge #1", "status": "queued", "created_at": _iso(25),
		"path": ".github/workflows/unblock_judge.yml"}
	assert scan._busy_items([wedged], NOW, dt.timedelta(minutes=60)) == set()
	result = _select(search, details, [wedged])
	assert result["dispatch"] == [{"item": 1, "kind": "issue"}]
	assert "judge_running" not in result["skipped"]
	err = capsys.readouterr().err
	assert "ZOMBIE_RUN_IGNORED run=43095142301 workflow=.github/workflows/unblock_judge.yml age_h=25 guard=unblock_scan_busy" in err
	assert "guard=unblock_scan_active_judge" in err


def test_fresh_queued_and_in_progress_judge_runs_still_hold_the_scan() -> None:
	search = [_item(1, ["ai:blocked"]), _item(2, ["ai:blocked"]), _item(3, ["ai:blocked"])]
	details = {str(n): _details("ai:blocked", 30) for n in (1, 2, 3)}
	runs = [
		{"id": 1, "display_title": "Unblock judge #1", "status": "queued", "created_at": _iso(25)},
		{"id": 2, "display_title": "Unblock judge #2", "status": "queued", "created_at": _iso(23)},
		{"id": 3, "display_title": "Unblock judge #3", "status": "in_progress", "created_at": _iso(100)},
	]
	assert scan._busy_items(runs, NOW, dt.timedelta(minutes=60)) == {2, 3}
	result = _select(search, details, runs)
	assert result["dispatch"] == []
	assert "judge_running" in result["skipped"]


def test_wedged_queued_run_stays_ignored_under_a_long_inflight_window() -> None:
	"""Issue #9473: an inflight window above 24h must not re-add a wedged queued run."""
	window = dt.timedelta(minutes=2880)
	wedged = {"id": 11, "display_title": "Unblock judge #6", "status": "queued", "created_at": _iso(25)}
	assert scan._busy_items([wedged], NOW, window) == set()
	finished = {"id": 12, "display_title": "Unblock judge #7", "status": "completed", "conclusion": "success",
		"created_at": _iso(25)}
	assert scan._busy_items([finished], NOW, window) == {7}


def test_zombie_filter_can_be_disabled(monkeypatch) -> None:
	# Load first so the lazy load cannot overwrite the patched hours, and so
	# teardown restores the real loaded value for later tests.
	scan._zombie_lib()
	monkeypatch.setitem(scan._ZOMBIE_LIB_STATE, "hours", 0)
	wedged = {"id": 9, "display_title": "Unblock judge #4", "status": "queued", "created_at": _iso(200)}
	assert scan._busy_items([wedged], NOW, dt.timedelta(minutes=60)) == {4}


def test_missing_orchestrate_lib_sibling_keeps_queued_runs_active(tmp_path: Path) -> None:
	scripts = Path(SCRIPT).parent
	for name in ("unblock_scan.py", "unblock_ledger.py"):
		(tmp_path / name).write_text((scripts / name).read_text(encoding="utf-8"), encoding="utf-8")
	spec = importlib.util.spec_from_file_location("unblock_scan_no_lib", tmp_path / "unblock_scan.py")
	isolated = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(isolated)
	wedged = {"id": 9, "display_title": "Unblock judge #5", "status": "queued", "created_at": _iso(200)}
	assert isolated._busy_items([wedged], NOW, dt.timedelta(minutes=60)) == {5}
	assert isolated._zombie_lib() is None


# --- E2E fixture issues (#9782: the clarify negative test is blocked by design) ---

def _titled(number: int, title: str) -> dict:
	return dict(_item(number, ["ai:blocked"]), title=title)


def test_e2e_titled_items_are_skipped_and_the_flag_restores_dispatch(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv("UNBLOCK_SKIP_E2E_TEST_ITEMS_ENABLED", raising=False)
	e2e = [_titled(9782, "[E2E Clarify Negative Test] Make it better")]
	details = {"9782": _details("ai:blocked", 8), "5": _details("ai:blocked", 8)}
	result = _select(e2e, details)
	assert result["dispatch"] == [] and result["skipped"] == {"e2e_test_item": 1}
	# A normal blocked issue is still dispatched.
	assert _select([_titled(5, "Add a retry to the merge probe")], details)["dispatch"] == [{"item": 5, "kind": "issue"}]
	# The title is read from the details entry when the search item has none.
	from_details = {"9782": dict(_details("ai:blocked", 8), title="[e2e smoke test] fixture")}
	assert _select([_item(9782, ["ai:blocked"])], from_details)["skipped"] == {"e2e_test_item": 1}
	# A missing title never skips.
	assert _select([_item(9782, ["ai:blocked"])], details)["dispatch"] == [{"item": 9782, "kind": "issue"}]
	# `TRUE` and empty keep the skip on.
	for value in ("TRUE", ""):
		monkeypatch.setenv("UNBLOCK_SKIP_E2E_TEST_ITEMS_ENABLED", value)
		assert _select(e2e, details)["skipped"] == {"e2e_test_item": 1}, value
	# `false` turns it off: the E2E issue is dispatched again.
	monkeypatch.setenv("UNBLOCK_SKIP_E2E_TEST_ITEMS_ENABLED", "false")
	assert _select(e2e, details)["dispatch"] == [{"item": 9782, "kind": "issue"}]
	assert "warning=invalid_flag" not in capsys.readouterr().err
	# Any other value also turns it off and warns once on stderr.
	monkeypatch.setenv("UNBLOCK_SKIP_E2E_TEST_ITEMS_ENABLED", "bogus")
	assert _select(e2e + [_titled(5, "[E2E Smoke Test] x")], details)["dispatch"] == [{"item": 5, "kind": "issue"}]
	err = capsys.readouterr().err
	assert err.count("UNBLOCK_SCAN warning=invalid_flag name=UNBLOCK_SKIP_E2E_TEST_ITEMS_ENABLED") == 1
	assert "e2e_skip=off" in err


def test_e2e_title_pattern_matches_the_heal_smoke_pattern() -> None:
	heal = (ROOT / "scripts" / "workflow_failure_heal.py").read_text(encoding="utf-8")
	found = re.search(r'^_SMOKE_TITLE_RE = re\.compile\(r"(?P<pattern>[^"]+)", re\.IGNORECASE\)$', heal, re.MULTILINE)
	assert found, "_SMOKE_TITLE_RE not found in scripts/workflow_failure_heal.py"
	assert scan.E2E_TEST_TITLE_RE.pattern == found.group("pattern")
	assert scan.E2E_TEST_TITLE_RE.flags & re.IGNORECASE
	for title in ("[E2E Smoke Test] a", "[E2E Orchestrate Smoke] b", "[e2e clarify negative test] c"):
		assert scan.E2E_TEST_TITLE_RE.search(title), title
	assert not scan.E2E_TEST_TITLE_RE.search("[E2E Smoke Tests] a")
	assert not scan.E2E_TEST_TITLE_RE.search("Fix the E2E smoke test")


def test_poller_search_projection_carries_the_title() -> None:
	text = POLLER.read_text(encoding="utf-8")
	body = text[text.index("run_unblock_scan() {"):text.index("\n}\n", text.index("run_unblock_scan() {"))]
	assert "--jq '[.items[]? | {number, title, labels: [.labels[]?.name]," in body
	# The details fallback (`_item_title`) needs `title` in the batched GraphQL query and its jq step.
	assert re.search(r"\.\.\. on Issue \{\s*title\s", body), "Issue fragment lacks title"
	assert re.search(r"\.\.\. on PullRequest \{\s*title\s", body), "PullRequest fragment lacks title"
	assert "title: (.value.title // null)," in body


# --- issue #3576: the security-audit tracker is not a work item ---------------

def test_security_audit_tracker_is_skipped_unless_failed() -> None:
	search = [_item(3576, ["ai:blocked", "ai:security-audit"]), _item(5, ["ai:blocked"])]
	details = {"3576": _details("ai:blocked", 10), "5": _details("ai:blocked", 5)}
	result = _select(search, details)
	assert result["dispatch"] == [{"item": 5, "kind": "issue"}]
	assert result["skipped"]["security_audit_tracker"] == 1
	# Issue #9730: a failed project that also carries the label is skipped too,
	# because the judge's project path can give it a close verdict.
	failed = _select([_item(3576, ["ai:blocked", "ai:security-audit"])], {"3576": _details("ai:blocked", 10)}, failed=[3576])
	assert failed["dispatch"] == []
	assert failed["skipped"]["security_audit_tracker"] == 1


def test_security_audit_tracker_skip_honours_kill_switch(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("SECURITY_AUDIT_TRACKER_PIPELINE_EXCLUDE_ENABLED", "false")
	result = _select([_item(3576, ["ai:blocked", "ai:security-audit"])], {"3576": _details("ai:blocked", 10)})
	assert result["dispatch"] == [{"item": 3576, "kind": "issue"}]
	assert "security_audit_tracker" not in result["skipped"]
	for off_value in ("0", "no", "OFF"):
		monkeypatch.setenv("SECURITY_AUDIT_TRACKER_PIPELINE_EXCLUDE_ENABLED", off_value)
		off = _select([_item(3576, ["ai:blocked", "ai:security-audit"])], {"3576": _details("ai:blocked", 10)})
		assert off["dispatch"] == [{"item": 3576, "kind": "issue"}], off_value
	monkeypatch.setenv("SECURITY_AUDIT_TRACKER_PIPELINE_EXCLUDE_ENABLED", "")
	on = _select([_item(3576, ["ai:blocked", "ai:security-audit"])], {"3576": _details("ai:blocked", 10)})
	assert on["skipped"]["security_audit_tracker"] == 1


# --- Issue #10613: daily issue/PR audit holds ---------------------------------


def _audit_hold(item: int, hours_ago: float, state: str = "", login: str = BOT, cycle: int = 1) -> dict:
	suffix = f" state={state}" if state else ""
	return {"login": login, "created_at": _iso(hours_ago),
		"body": f"Audit text\n<!-- ai:audit-hold:v1 item={item} fix=owner/host#55 cycle={cycle}{suffix} -->"}


def test_open_audit_hold_is_skipped_as_audit_hold() -> None:
	search = [_item(1, ["ai:blocked"])]
	result = _select(search, {"1": _details("ai:blocked", 10, [_audit_hold(1, 9)])})
	assert result["dispatch"] == [] and result["skipped"] == {"audit_hold": 1}
	# An ended hold, a hold for another item and a forged one do not hold the item.
	for comment in (_audit_hold(1, 9, "expired"), _audit_hold(2, 9), _audit_hold(1, 9, login="mallory")):
		assert _select(search, {"1": _details("ai:blocked", 10, [comment])})["dispatch"] == [{"item": 1, "kind": "issue"}], comment
	# The newest trusted marker decides: a later done marker ends the hold.
	done = _select(search, {"1": _details("ai:blocked", 10, [_audit_hold(1, 9), _audit_hold(1, 8, "done")])})
	assert done["dispatch"] == [{"item": 1, "kind": "issue"}]


def test_parked_item_reopened_by_the_audit_is_selected() -> None:
	search = [_item(1, ["ai:blocked", "ai:needs-human"])]
	reopened = _select(search, {"1": _details("ai:needs-human", 10, [_verdict_comment("close", 8), _audit_hold(1, 7, "done")])})
	assert reopened["dispatch"] == [{"item": 1, "kind": "issue"}]
	# Without a marker, with only an expired one, or with a forged one it stays parked.
	for extra in ([], [_audit_hold(1, 7, "expired")], [_audit_hold(1, 7, "done", login="mallory")]):
		result = _select(search, {"1": _details("ai:needs-human", 10, [_verdict_comment("close", 8)] + extra)})
		assert result["skipped"] == {"parked": 1}, extra
	# A close verdict newer than the done marker parks it again.
	again = _select(search, {"1": _details("ai:needs-human", 10, [_audit_hold(1, 9, "done"), _verdict_comment("close", 8)])})
	assert again["skipped"] == {"parked": 1}


def test_audit_reopen_counts_only_the_first_reopens() -> None:
	search = [_item(1, ["ai:blocked", "ai:needs-human"])]
	comments = [
		_audit_hold(1, 30, "done", cycle=1), _verdict_comment("close", 29),
		_audit_hold(1, 20, "done", cycle=2), _verdict_comment("close", 19),
		_audit_hold(1, 10, "done", cycle=3),
	]
	assert scan.unblock_ledger.MAX_AUDIT_REOPENS == 2
	assert _select(search, {"1": _details("ai:needs-human", 40, comments)})["skipped"] == {"parked": 1}


def test_reopened_item_skips_the_terminal_unchanged_check() -> None:
	search, details = _dropped_park_case()
	assert _select(search, details)["skipped"] == {"terminal_unchanged": 1}
	details["639"]["comments"].append(_audit_hold(639, 5, "done"))
	assert _select(search, details)["dispatch"] == [{"item": 639, "kind": "issue"}]


# --- Issue #10654: an audit hold older than the poller's 30-comment window ----


def _overflowing_window(hold: dict | None = None) -> dict:
	"""Item 1 blocked 48h; 30 non-pipeline comments newer than the hold fill the window."""
	chatter = [{"login": "alice", "body": f"chatter {n}", "created_at": _iso(39 - n)} for n in range(30)]
	info = _details("ai:blocked", 48, chatter)
	info["comment_count"] = len(chatter) + (1 if hold else 0)
	info["history_incomplete"] = True
	return info


def test_out_of_window_audit_hold_is_verified_before_dispatch() -> None:
	hold = _audit_hold(1, 40)
	search = [_item(1, ["ai:blocked"])]
	window = _overflowing_window(hold)
	assert hold not in window["comments"]
	# The window alone never dispatches the item: the poller must read its full history first.
	result = _select(search, {"1": window})
	assert result["dispatch"] == []
	assert result["skipped"] == {"unverified_marker_history": 1}
	assert result["verify_history"] == 1
	# After the poller's single full read the open hold is visible and holds the item.
	full = dict(window, comments=[hold] + window["comments"], history_incomplete=False)
	held = _select(search, {"1": full})
	assert held["dispatch"] == [] and held["skipped"] == {"audit_hold": 1}
	# A verified competitor, blocked longer or more recently, never lets the held item through.
	for competitor_hours in (60, 10):
		both = _select(search + [_item(2, ["ai:blocked"])], {"1": window, "2": _details("ai:blocked", competitor_hours)})
		assert {"item": 1, "kind": "issue"} not in both["dispatch"], competitor_hours
		assert both["skipped"].get("unverified_marker_history") == 1, competitor_hours


def test_window_overflow_without_hold_dispatches_after_verification() -> None:
	search = [_item(1, ["ai:blocked"])]
	window = _overflowing_window()
	result = _select(search, {"1": window})
	assert result["dispatch"] == [] and result["verify_history"] == 1
	# A full history without any hold marker is dispatched as before.
	full = dict(window, history_incomplete=False)
	verified = _select(search, {"1": full})
	assert verified["dispatch"] == [{"item": 1, "kind": "issue"}]
	assert verified["skipped"] == {}


def test_poller_flags_incomplete_comment_windows_from_total_count() -> None:
	text = POLLER.read_text(encoding="utf-8")
	body = text[text.index("run_unblock_scan() {"):text.index("\n}\n", text.index("run_unblock_scan() {"))]
	assert body.count("comments(last: 30) { totalCount nodes") == 2
	assert "comment_count: .value.comments.totalCount," in body
	assert ".value.comments.totalCount > (.value.comments.nodes | length)" in body
	assert "verify_item=\"$(printf '%s' \"${selection}\" | jq -r '.verify_history // empty')\"" in body
	# The cap of one full-history read per tick is asserted by
	# test_scan_budget_is_one_search_one_graphql_one_runs_list; a failed read
	# leaves the item undispatched.
	assert "outcome=skip reason=full_history_unavailable" in body


# --- issue #10984: a fix-up that closed after the wait marker lifts the retry gate ---

def _wait_comment(item: int, fixup: int, hours_ago: float, done: bool = False, login: str = BOT) -> dict:
	suffix = " done" if done else ""
	return {"login": login, "created_at": _iso(hours_ago),
		"body": f"Waiting for the fix-up.\n<!-- ai:unblock-wait:v1 item={item} fixup={fixup}{suffix} -->"}


def _fixup_state(state: str, closed_hours_ago: float | None) -> dict:
	return {"state": state, "closed_at": _iso(closed_hours_ago) if closed_hours_ago is not None else None,
		"merged_label": state == "closed"}


def test_fixup_closed_after_wait_marker_bypasses_retry_hours(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv("UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED", raising=False)
	# fun-token-multi-chain#1059: parked on fix-up #1060, which merged later.
	search = [_item(1059, ["ai:blocked"])]
	details = {"1059": _details("ai:blocked", 10, [_wait_comment(1059, 1060, 1)])}
	states = {"1060": _fixup_state("closed", 0.5)}
	result = _select(search, details, fixup_states=states)
	assert result["dispatch"] == [{"item": 1059, "kind": "issue", "fixup_closed": 1060}]
	assert result["skipped"] == {}
	# The raw GraphQL enum casing counts as closed too.
	raw = {"1060": dict(states["1060"], state="CLOSED")}
	assert _select(search, details, fixup_states=raw)["dispatch"] == result["dispatch"]
	# Without the states the six-hour gate holds it, as before.
	assert _select(search, details)["skipped"] == {"recent_verdict": 1}


def test_open_done_or_earlier_closed_fixup_keeps_retry_hours(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv("UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED", raising=False)
	search = [_item(1059, ["ai:blocked"])]
	closed = {"1060": _fixup_state("closed", 0.5)}
	cases = [
		# The fix-up is still open.
		([_wait_comment(1059, 1060, 1)], {"1060": _fixup_state("open", None)}),
		# It closed before the marker was refreshed, or at the same instant.
		([_wait_comment(1059, 1060, 1)], {"1060": _fixup_state("closed", 2)}),
		([_wait_comment(1059, 1060, 1)], {"1060": _fixup_state("closed", 1)}),
		# The judge already saw it closed.
		([_wait_comment(1059, 1060, 1, done=True)], closed),
		# The newest marker is a verdict, not a wait.
		([_wait_comment(1059, 1060, 2), _verdict_comment("retry_budget", 1)], closed),
		# A forged marker from another login names the closed fix-up.
		([_wait_comment(1059, 1060, 1, login="mallory"), _wait_comment(1059, 1061, 2)], closed),
		# A marker for another item.
		([_wait_comment(1058, 1060, 1)], closed),
		# A malformed state entry.
		([_wait_comment(1059, 1060, 1)], {"1060": "closed"}),
	]
	for comments, states in cases:
		result = _select(search, {"1059": _details("ai:blocked", 10, comments)}, fixup_states=states)
		assert result["dispatch"] == [] and result["skipped"] == {"recent_verdict": 1}, (comments, states)


def test_fixup_bypass_off_without_states_file_or_with_switch_off(monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str]) -> None:
	search = [_item(1059, ["ai:blocked"])]
	details = {"1059": _details("ai:blocked", 10, [_wait_comment(1059, 1060, 1)])}
	states = {"1060": _fixup_state("closed", 0.5)}
	delivered = [{"item": 1059, "kind": "issue", "fixup_closed": 1060}]
	monkeypatch.delenv("UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED", raising=False)
	assert _select(search, details, fixup_states=None)["skipped"] == {"recent_verdict": 1}
	assert _select(search, details, fixup_states={})["skipped"] == {"recent_verdict": 1}
	for value in ("", "TRUE", " true "):
		monkeypatch.setenv("UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED", value)
		assert _select(search, details, fixup_states=states)["dispatch"] == delivered, value
	monkeypatch.setenv("UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED", "false")
	assert _select(search, details, fixup_states=states)["skipped"] == {"recent_verdict": 1}
	assert "warning=invalid_flag" not in capsys.readouterr().err
	monkeypatch.setenv("UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED", "bogus")
	assert _select(search, details, fixup_states=states)["skipped"] == {"recent_verdict": 1}
	err = capsys.readouterr().err
	assert err.count("UNBLOCK_SCAN warning=invalid_flag name=UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED") == 1
	assert "fixup_bypass=off" in err


def test_fixup_delivered_items_sort_ahead_of_oldest_first(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv("UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED", raising=False)
	search = [_item(5, ["ai:blocked"]), _item(1059, ["ai:blocked"])]
	details = {"5": _details("ai:blocked", 30), "1059": _details("ai:blocked", 10, [_wait_comment(1059, 1060, 1)])}
	states = {"1060": _fixup_state("closed", 0.5)}
	delivered = [{"item": 1059, "kind": "issue", "fixup_closed": 1060}]
	result = _select(search, details, fixup_states=states)
	assert result["dispatch"] == delivered
	assert result["skipped"] == {"over_tick_cap": 1}
	# A delivered fix-up wait older than the retry window still goes first.
	old = {"5": details["5"], "1059": _details("ai:blocked", 10, [_wait_comment(1059, 1060, 8)])}
	assert _select(search, old, fixup_states={"1060": _fixup_state("closed", 7)})["dispatch"] == delivered
	# An older item with an incomplete history does not pre-empt a delivered item.
	unverified = dict(details, **{"5": dict(details["5"], history_incomplete=True)})
	held = _select(search, unverified, fixup_states=states)
	assert held["dispatch"] == delivered and held["verify_history"] is None
	# The in-flight, active-judge and min-blocked gates still hold a delivered item.
	recent_run = [{"display_title": "Unblock judge #1059", "status": "completed", "created_at": _iso(0.5)}]
	assert _select([search[1]], details, recent_run, fixup_states=states)["skipped"] == {"judge_running": 1}
	active = [{"display_title": "Unblock judge #77", "status": "in_progress", "created_at": _iso(0.2)}]
	assert _select([search[1]], details, active, fixup_states=states)["skipped"] == {"judge_running": 1}
	fresh = {"1059": _details("ai:blocked", 0.2, [_wait_comment(1059, 1060, 1)])}
	assert _select([search[1]], fresh, fixup_states=states)["skipped"] == {"blocked_too_recently": 1}


def test_unreadable_fixup_states_file_fails_open(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	(tmp_path / "search.json").write_text(json.dumps([_item(1, ["ai:blocked"])]), encoding="utf-8")
	(tmp_path / "details.json").write_text(json.dumps({"1": _details("ai:blocked", 5)}), encoding="utf-8")
	(tmp_path / "runs.json").write_text("[]", encoding="utf-8")
	(tmp_path / "garbage.json").write_text("{not json", encoding="utf-8")
	(tmp_path / "list.json").write_text("[1, 2]", encoding="utf-8")
	base = ["select", "--search-file", str(tmp_path / "search.json"), "--details-file", str(tmp_path / "details.json"),
		"--runs-file", str(tmp_path / "runs.json"), "--trusted-login", BOT, "--now", "2026-10-04T12:00:00Z"]
	for states in ("garbage.json", "list.json", "missing.json"):
		assert scan.main(base + ["--fixup-states-file", str(tmp_path / states)]) == 0, states
		captured = capsys.readouterr()
		assert json.loads(captured.out)["dispatch"] == [{"item": 1, "kind": "issue"}], states
		assert "UNBLOCK_SCAN warning=fixup_states_" in captured.err


def test_delivered_item_with_incomplete_history_is_verified_first(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv("UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED", raising=False)
	# Item 5 is older, complete and not delivered; 1059's fix-up closed but its
	# history has more comments than the batched window, so it is verified first.
	search = [_item(5, ["ai:blocked"]), _item(1059, ["ai:blocked"])]
	delivered_details = dict(_details("ai:blocked", 10, [_wait_comment(1059, 1060, 1)]), history_incomplete=True)
	details = {"5": _details("ai:blocked", 30), "1059": delivered_details}
	states = {"1060": _fixup_state("closed", 0.5)}
	result = _select(search, details, fixup_states=states)
	assert result["dispatch"] == [] and result["verify_history"] == 1059
	# Older non-delivered unverified items do not take the rotation from it.
	search3 = search + [_item(7, ["ai:blocked"])]
	details3 = dict(details, **{"7": dict(_details("ai:blocked", 40), history_incomplete=True)})
	assert _select(search3, details3, fixup_states=states)["verify_history"] == 1059
	# Without the states it is an ordinary item and the older candidate dispatches.
	plain = _select(search, details)
	assert plain["dispatch"] == [{"item": 5, "kind": "issue"}] and plain["verify_history"] is None


def test_fixup_bypass_allows_one_judge_run_per_closed_fixup(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv("UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED", raising=False)
	# The fix-up closed 3h ago; the wait marker is 4h old and still open.
	search = [_item(1059, ["ai:blocked"])]
	details = {"1059": _details("ai:blocked", 10, [_wait_comment(1059, 1060, 4)])}
	states = {"1060": _fixup_state("closed", 3)}
	delivered = [{"item": 1059, "kind": "issue", "fixup_closed": 1060}]
	# A judge run before the fix-up closed does not use up the bypass.
	before = [{"display_title": "Unblock judge #1059", "status": "completed", "conclusion": "success", "created_at": _iso(3.5)}]
	assert _select(search, details, before, fixup_states=states)["dispatch"] == delivered
	# A judge run after it closed that left the wait open falls back to the retry gate.
	after = [{"display_title": "Unblock judge #1059", "status": "completed", "conclusion": "success", "created_at": _iso(2)}]
	assert _select(search, details, after, fixup_states=states)["skipped"] == {"recent_verdict": 1}
	# A cancelled run after it closed never judged the item, so the bypass stays.
	cancelled = [dict(after[0], conclusion="cancelled")]
	assert _select(search, details, cancelled, fixup_states=states)["dispatch"] == delivered


# --- issue #10796: items the pipeline watchdog routed without a block label ----

def _watchdog(number: int, kind: str = "issue", since_hours_ago: float = 5) -> dict:
	return {"number": number, "kind": kind, "since": _iso(since_hours_ago)}


def test_watchdog_items_pass_the_label_gate_as_issue_or_pr() -> None:
	details = {"7": {"labeled": [], "comments": []}, "8": {"labeled": [], "comments": []}}
	result = _select([], details, watchdog_items=[_watchdog(7, "pr", 6)])
	assert result["dispatch"] == [{"item": 7, "kind": "pr"}]
	assert _select([], details, watchdog_items=[_watchdog(8)])["dispatch"] == [{"item": 8, "kind": "issue"}]
	# A watchdog item is never a project, even in the failed-project set path's absence.
	assert _select([], details, watchdog_items=[{"number": 8, "kind": "project", "since": _iso(5)}])["dispatch"] == []
	# Malformed entries are dropped.
	assert _select([], details, watchdog_items=[{"number": "x", "kind": "issue", "since": _iso(5)}, {"number": 8, "kind": "issue"}])["dispatch"] == []
	# Without the file, a label-less item is still skipped as before.
	assert _select([_item(8, [])], details)["skipped"] == {"no_block_label": 1}


def test_watchdog_items_keep_every_other_gate() -> None:
	details = {"7": {"labeled": [], "comments": []}}
	running = [{"display_title": "Unblock judge #7", "status": "in_progress", "created_at": _iso(0.2)}]
	assert _select([], details, running, watchdog_items=[_watchdog(7)])["skipped"] == {"judge_running": 1}
	verdict = {"login": BOT, "created_at": _iso(1), "body": "<!-- ai:unblock:v1 item=7 stop=watchdog-stall fingerprint=0123456789ab verdict=retry_budget round=1 -->"}
	assert _select([], {"7": {"labeled": [], "comments": [verdict]}}, watchdog_items=[_watchdog(7)])["skipped"] == {"recent_verdict": 1}
	assert _select([], details, watchdog_items=[_watchdog(7, since_hours_ago=0.1)])["skipped"] == {"blocked_too_recently": 1}
	assert _select([], {}, watchdog_items=[_watchdog(7)])["skipped"] == {"no_details": 1}


def test_cli_watchdog_items_flag(tmp_path: Path) -> None:
	(tmp_path / "search.json").write_text("[]", encoding="utf-8")
	(tmp_path / "details.json").write_text(json.dumps({"7": {"labeled": [], "comments": []}}), encoding="utf-8")
	(tmp_path / "runs.json").write_text("[]", encoding="utf-8")
	(tmp_path / "watchdog.json").write_text(json.dumps([_watchdog(7, "pr")]), encoding="utf-8")
	base = [sys.executable, str(SCRIPT), "select", "--search-file", str(tmp_path / "search.json"), "--details-file", str(tmp_path / "details.json"),
		"--runs-file", str(tmp_path / "runs.json"), "--trusted-login", BOT, "--now", "2026-10-04T12:00:00Z"]
	assert json.loads(subprocess.run(base, capture_output=True, text=True, check=False).stdout)["dispatch"] == []
	routed = subprocess.run(base + ["--watchdog-items-file", str(tmp_path / "watchdog.json")], capture_output=True, text=True, check=False)
	assert json.loads(routed.stdout)["dispatch"] == [{"item": 7, "kind": "pr"}]


# --- issue #11007: a pending heal release wait is held, not re-dispatched ------

def _heal_wait_comment(since_hours_ago: float, login: str = BOT, phase: str = "implement") -> dict:
	payload = {"kind": "release", "repo": "shubhodeep1/coding-workflows", "fix_sha": "f" * 40, "phase": phase,
		"pin": "a" * 40, "since": _iso(since_hours_ago), "source": "heal_already_fixed"}
	body = f"Waiting on release: fix `{'f' * 12}` is on `stable`.\n<!-- AI_DEPENDENCY_WAIT_V1 {json.dumps(payload)} -->"
	return {"login": login, "body": body, "created_at": _iso(since_hours_ago)}


def test_pending_heal_release_wait_is_skipped() -> None:
	search = [_item(994, ["ai:needs-human", "ai:waiting-on-dependency"])]
	details = {"994": _details("ai:needs-human", 30, [_heal_wait_comment(24)])}
	result = _select(search, details)
	assert result["dispatch"] == [] and result["skipped"] == {"heal_release_wait": 1}


def test_heal_release_wait_skip_ends_on_handoff_age_label_or_other_phase() -> None:
	issue = [{"item": 994, "kind": "issue"}]
	labels = ["ai:needs-human", "ai:waiting-on-dependency"]
	# A later /approved from any other login counts (the window has no association).
	handoff = {"login": "someone", "body": "/approved", "created_at": _iso(2)}
	assert _select([_item(994, labels)], {"994": _details("ai:needs-human", 30, [_heal_wait_comment(24), handoff])})["dispatch"] == issue
	# A wait past DEPENDENCY_WAIT_ESCALATE_DAYS (default 7) keeps today's behaviour.
	assert _select([_item(994, labels)], {"994": _details("ai:needs-human", 200, [_heal_wait_comment(24 * 8)])})["dispatch"] == issue
	# Without the wait label the scan dispatches; the judge reads the events.
	assert _select([_item(994, ["ai:needs-human"])], {"994": _details("ai:needs-human", 30, [_heal_wait_comment(24)])})["dispatch"] == issue
	# A forged marker from another login never holds the item.
	assert _select([_item(994, labels)], {"994": _details("ai:needs-human", 30, [_heal_wait_comment(24, login="mallory")])})["dispatch"] == issue
	# The item moved to another phase (an implement wait, now in clarification).
	moved = labels + ["ai:clarification"]
	assert _select([_item(994, moved)], {"994": _details("ai:needs-human", 30, [_heal_wait_comment(24)])})["dispatch"] == issue
	# Pull requests are never checked.
	assert _select([_item(994, labels, pr=True)], {"994": _details("ai:needs-human", 30, [_heal_wait_comment(24)])})["dispatch"] == [{"item": 994, "kind": "pr"}]


def test_heal_release_wait_skip_is_off_without_orchestrate_lib(tmp_path: Path) -> None:
	scripts = Path(SCRIPT).parent
	for name in ("unblock_scan.py", "unblock_ledger.py"):
		(tmp_path / name).write_text((scripts / name).read_text(encoding="utf-8"), encoding="utf-8")
	spec = importlib.util.spec_from_file_location("unblock_scan_no_heal_lib", tmp_path / "unblock_scan.py")
	isolated = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(isolated)
	result = isolated.select([_item(994, ["ai:needs-human", "ai:waiting-on-dependency"])],
		{"994": _details("ai:needs-human", 30, [_heal_wait_comment(24)])}, [], [], BOT, NOW,
		dt.timedelta(minutes=30), dt.timedelta(hours=6), dt.timedelta(minutes=60), 5)
	assert result["dispatch"] == [{"item": 994, "kind": "issue"}]


# --- issue #11531: a met workflow_run / pr_on_branch hold lifts the retry gate ---

HOLD_FLAG = "UNBLOCK_JUDGE_HOLD_SATISFIED_BYPASS_ENABLED"
CI_REF = "ci.yml@main"


def _hold_comment(item: int, kind: str, ref: str, hours_ago: float, posted_hours_ago: float | None = None,
	state: str = "", login: str = BOT) -> dict:
	"""A hold marker comment last edited `hours_ago`, first posted `posted_hours_ago`."""
	suffix = f" {state}" if state else ""
	posted = posted_hours_ago if posted_hours_ago is not None else hours_ago
	return {"login": login, "created_at": _iso(hours_ago), "posted_at": _iso(posted),
		"body": f"Waiting. Last checked {_iso(hours_ago)}.\n<!-- ai:unblock-wait:v1 item={item} hold={kind} ref={ref}{suffix} -->"}


def _hold_run(started_hours_ago: float, completed_hours_ago: float, conclusion: str = "success") -> dict:
	return {"started_at": _iso(started_hours_ago), "completed_at": _iso(completed_hours_ago), "conclusion": conclusion}


def _merged_pr(merged_hours_ago: float | None, base: str = "main") -> dict:
	return {"state": "merged" if merged_hours_ago is not None else "open", "merged": merged_hours_ago is not None,
		"merged_at": _iso(merged_hours_ago) if merged_hours_ago is not None else None, "base_ref": base}


def _ci_hold_details(item: int = 11447, labeled_hours_ago: float = 20) -> dict:
	# Posted 7.5h ago, refreshed in place ("Last checked ...") 1h ago.
	return _details("ai:blocked", labeled_hours_ago, [_hold_comment(item, "workflow_run", CI_REF, 1, posted_hours_ago=7.5)])


# A ci.yml run on main that started after the hold was posted (before its last
# refresh) and completed after the refresh: the judge has not seen it yet.
CI_MET = {"workflow_run": {CI_REF: [_hold_run(1.5, 0.75)]}, "pr_on_branch": {}}


def test_satisfied_workflow_run_hold_bypasses_retry_hours(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(HOLD_FLAG, raising=False)
	# #11447 holds on `workflow_run ref=ci.yml@main`; the run completed after the last check.
	search = [_item(11447, ["ai:blocked"])]
	details = {"11447": _ci_hold_details()}
	result = _select(search, details, hold_states=CI_MET)
	assert result["dispatch"] == [{"item": 11447, "kind": "issue", "hold_satisfied": "workflow_run"}]
	assert result["skipped"] == {} and result["hold_satisfied"] == 1
	# A failed run did work and still counts; the earliest qualifying completion is used.
	failed = {"workflow_run": {CI_REF: [_hold_run(0.9, 0.2, "failure"), _hold_run(1.5, 0.75, "cancelled")]}}
	assert _select(search, details, hold_states=failed)["dispatch"] == result["dispatch"]
	# Without the states the six-hour gate holds it, as before, and the output is unchanged.
	plain = _select(search, details)
	assert plain["skipped"] == {"recent_verdict": 1} and "hold_satisfied" not in plain
	# Without posted_at the edit time is the start bound (stricter): the run started before it.
	no_posted = {"11447": _details("ai:blocked", 20, [dict(details["11447"]["comments"][0])])}
	del no_posted["11447"]["comments"][0]["posted_at"]
	assert _select(search, no_posted, hold_states=CI_MET)["skipped"] == {"recent_verdict": 1}


def test_satisfied_pr_on_branch_hold_bypasses_retry_hours(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(HOLD_FLAG, raising=False)
	search = [_item(11417, ["ai:blocked"], pr=True)]
	details = {"11417": _details("ai:blocked", 20, [_hold_comment(11417, "pr_on_branch", "11400@main", 2, posted_hours_ago=9)])}
	states = {"pr_on_branch": {"11400": _merged_pr(1)}}
	result = _select(search, details, hold_states=states)
	assert result["dispatch"] == [{"item": 11417, "kind": "pr", "hold_satisfied": "pr_on_branch"}]
	assert result["skipped"] == {} and result["hold_satisfied"] == 1
	assert _select(search, details)["skipped"] == {"recent_verdict": 1}


def test_unsatisfied_or_foreign_hold_keeps_retry_hours(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(HOLD_FLAG, raising=False)
	search = [_item(11447, ["ai:blocked"])]
	ci = _hold_comment(11447, "workflow_run", CI_REF, 1, posted_hours_ago=7.5)
	pr = _hold_comment(11447, "pr_on_branch", "400@main", 2, posted_hours_ago=9)
	pr_met = {"pr_on_branch": {"400": _merged_pr(1)}}
	verdict = {"login": BOT, "created_at": _iso(0.5),
		"body": "<!-- ai:unblock:v1 item=11447 stop=blocked fingerprint=0123456789ab verdict=retry_budget round=1 -->"}
	cases = [
		# The run started before the hold was posted.
		([ci], {"workflow_run": {CI_REF: [_hold_run(8, 0.5)]}}),
		# It completed before the last check, so the judge already saw it.
		([ci], {"workflow_run": {CI_REF: [_hold_run(5, 1.5)]}}),
		# A run that did no work, or one with no conclusion.
		([ci], {"workflow_run": {CI_REF: [_hold_run(1.5, 0.5, "cancelled"), _hold_run(1.5, 0.5, "startup_failure")]}}),
		([ci], {"workflow_run": {CI_REF: [_hold_run(1.5, 0.5, "")]}}),
		# A run of another workflow ref.
		([ci], {"workflow_run": {"ci.yml@develop": [_hold_run(1.5, 0.5)]}}),
		# Malformed run lists.
		([ci], {"workflow_run": {CI_REF: "success"}}),
		([ci], {"workflow_run": [_hold_run(1.5, 0.5)]}),
		# An unmerged PR, one merged into another base, one merged before the last check.
		([pr], {"pr_on_branch": {"400": _merged_pr(None)}}),
		([pr], {"pr_on_branch": {"400": _merged_pr(1, base="release")}}),
		([pr], {"pr_on_branch": {"400": _merged_pr(3)}}),
		([pr], {"pr_on_branch": {"400": dict(_merged_pr(1), merged="true")}}),
		# A finished or expired hold.
		([_hold_comment(11447, "workflow_run", CI_REF, 1, 7.5, state="done")], CI_MET),
		([_hold_comment(11447, "workflow_run", CI_REF, 1, 7.5, state="expired")], CI_MET),
		# A forged marker from another login names a met hold.
		([_hold_comment(11447, "workflow_run", CI_REF, 1, 7.5, login="mallory"), pr], CI_MET),
		# A hold of a kind the scan does not read, a hold for another item, a non-canonical ref.
		([_hold_comment(11447, "item_closed", "400", 1)], dict(CI_MET, pr_on_branch={"400": _merged_pr(0.5)})),
		([_hold_comment(11446, "workflow_run", CI_REF, 1, 7.5)], CI_MET),
		([_hold_comment(11447, "workflow_run", "ci.yml@main/", 1, 7.5)], {"workflow_run": {"ci.yml@main/": [_hold_run(1.5, 0.5)]}}),
		# The newest marker is a verdict, not the hold.
		([ci, verdict], CI_MET),
	]
	for comments, states in cases:
		result = _select(search, {"11447": _details("ai:blocked", 20, comments)}, hold_states=states)
		assert result["dispatch"] == [] and result["skipped"] == {"recent_verdict": 1}, (comments, states)
	# A met PR hold does not help a workflow_run hold, and the reverse.
	assert _select(search, {"11447": _details("ai:blocked", 20, [ci])}, hold_states=pr_met)["skipped"] == {"recent_verdict": 1}
	assert _select(search, {"11447": _details("ai:blocked", 20, [pr])}, hold_states=CI_MET)["skipped"] == {"recent_verdict": 1}


def test_hold_satisfied_off_switch_and_unreadable_file_keep_retry_hours(monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
	search = [_item(11447, ["ai:blocked"])]
	details = {"11447": _ci_hold_details()}
	met = [{"item": 11447, "kind": "issue", "hold_satisfied": "workflow_run"}]
	monkeypatch.delenv(HOLD_FLAG, raising=False)
	assert _select(search, details, hold_states=None)["skipped"] == {"recent_verdict": 1}
	assert _select(search, details, hold_states={})["skipped"] == {"recent_verdict": 1}
	for value in ("", "TRUE", " true "):
		monkeypatch.setenv(HOLD_FLAG, value)
		assert _select(search, details, hold_states=CI_MET)["dispatch"] == met, value
	monkeypatch.setenv(HOLD_FLAG, "false")
	off = _select(search, details, hold_states=CI_MET)
	assert off["skipped"] == {"recent_verdict": 1} and "hold_satisfied" not in off
	assert "warning=invalid_flag" not in capsys.readouterr().err
	monkeypatch.setenv(HOLD_FLAG, "bogus")
	assert _select(search, details, hold_states=CI_MET)["skipped"] == {"recent_verdict": 1}
	err = capsys.readouterr().err
	assert err.count(f"UNBLOCK_SCAN warning=invalid_flag name={HOLD_FLAG}") == 1
	assert "hold_bypass=off" in err
	# The CLI fails open on an unreadable or non-object states file.
	monkeypatch.delenv(HOLD_FLAG, raising=False)
	(tmp_path / "search.json").write_text(json.dumps(search), encoding="utf-8")
	(tmp_path / "details.json").write_text(json.dumps(details), encoding="utf-8")
	(tmp_path / "runs.json").write_text("[]", encoding="utf-8")
	(tmp_path / "garbage.json").write_text("{not json", encoding="utf-8")
	(tmp_path / "list.json").write_text("[1, 2]", encoding="utf-8")
	(tmp_path / "met.json").write_text(json.dumps(CI_MET), encoding="utf-8")
	base = ["select", "--search-file", str(tmp_path / "search.json"), "--details-file", str(tmp_path / "details.json"),
		"--runs-file", str(tmp_path / "runs.json"), "--trusted-login", BOT, "--now", "2026-10-04T12:00:00Z"]
	for states in ("garbage.json", "list.json", "missing.json"):
		assert scan.main(base + ["--hold-states-file", str(tmp_path / states)]) == 0, states
		captured = capsys.readouterr()
		assert json.loads(captured.out)["skipped"] == {"recent_verdict": 1}, states
		assert "UNBLOCK_SCAN warning=hold_states_" in captured.err
	assert scan.main(base + ["--hold-states-file", str(tmp_path / "met.json")]) == 0
	assert json.loads(capsys.readouterr().out)["dispatch"] == met


def test_hold_bypass_allows_one_judge_run_per_satisfied_hold(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(HOLD_FLAG, raising=False)
	# The hold was refreshed 4h ago; the run completed 3h ago.
	search = [_item(11447, ["ai:blocked"])]
	details = {"11447": _details("ai:blocked", 20, [_hold_comment(11447, "workflow_run", CI_REF, 4, posted_hours_ago=9)])}
	states = {"workflow_run": {CI_REF: [_hold_run(3.8, 3)]}}
	met = [{"item": 11447, "kind": "issue", "hold_satisfied": "workflow_run"}]
	before = [{"display_title": "Unblock judge #11447", "status": "completed", "conclusion": "success", "created_at": _iso(3.5)}]
	assert _select(search, details, before, hold_states=states)["dispatch"] == met
	after = [dict(before[0], created_at=_iso(2))]
	assert _select(search, details, after, hold_states=states)["skipped"] == {"recent_verdict": 1}
	cancelled = [dict(after[0], conclusion="cancelled")]
	assert _select(search, details, cancelled, hold_states=states)["dispatch"] == met


def test_hold_satisfied_sorts_with_fixup_closed(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(HOLD_FLAG, raising=False)
	monkeypatch.delenv("UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED", raising=False)
	search = [_item(5, ["ai:blocked"]), _item(1059, ["ai:blocked"]), _item(11447, ["ai:blocked"])]
	details = {"5": _details("ai:blocked", 30), "1059": _details("ai:blocked", 10, [_wait_comment(1059, 1060, 1)]),
		"11447": _ci_hold_details(labeled_hours_ago=20)}
	fixups = {"1060": _fixup_state("closed", 0.5)}
	# Both bypasses share priority 0; among them the oldest block goes first.
	result = _select(search, details, fixup_states=fixups, hold_states=CI_MET)
	assert result["dispatch"] == [{"item": 11447, "kind": "issue", "hold_satisfied": "workflow_run"}]
	assert result["skipped"] == {"over_tick_cap": 2} and result["hold_satisfied"] == 1
	younger = dict(details, **{"11447": _ci_hold_details(labeled_hours_ago=5)})
	assert _select(search, younger, fixup_states=fixups, hold_states=CI_MET)["dispatch"] == [
		{"item": 1059, "kind": "issue", "fixup_closed": 1060}]
	# A met hold still goes ahead of an older plain item.
	assert _select([search[0], search[2]], details, hold_states=CI_MET)["dispatch"][0]["item"] == 11447
	# The in-flight, active-judge and min-blocked gates still hold it.
	recent_run = [{"display_title": "Unblock judge #11447", "status": "completed", "created_at": _iso(0.5)}]
	assert _select([search[2]], details, recent_run, hold_states=CI_MET)["skipped"] == {"judge_running": 1}
	active = [{"display_title": "Unblock judge #77", "status": "in_progress", "created_at": _iso(0.2)}]
	assert _select([search[2]], details, active, hold_states=CI_MET)["skipped"] == {"judge_running": 1}
	fresh = {"11447": _ci_hold_details(labeled_hours_ago=0.2)}
	assert _select([search[2]], fresh, hold_states=CI_MET)["skipped"] == {"blocked_too_recently": 1}
	# A met hold whose history is incomplete is verified ahead of older plain items.
	unverified = dict(details, **{"5": dict(details["5"], history_incomplete=True),
		"11447": dict(details["11447"], history_incomplete=True)})
	assert _select([search[0], search[2]], unverified, hold_states=CI_MET)["verify_history"] == 11447


def test_hold_refs_lists_open_newest_holds_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	verdict = {"login": BOT, "created_at": _iso(0.5),
		"body": "<!-- ai:unblock:v1 item=10 stop=blocked fingerprint=0123456789ab verdict=retry_budget round=1 -->"}
	details = {
		"1": _details("ai:blocked", 20, [_hold_comment(1, "workflow_run", CI_REF, 1, posted_hours_ago=7)]),
		# Same ref, posted earlier: deduped, the earliest posted time wins.
		"2": _details("ai:blocked", 20, [_hold_comment(2, "workflow_run", CI_REF, 2, posted_hours_ago=9)]),
		"3": _details("ai:blocked", 20, [_hold_comment(3, "workflow_run", "deploy.yaml@release/v1", 3)]),
		"4": _details("ai:blocked", 20, [_hold_comment(4, "pr_on_branch", "400@main", 1)]),
		"5": _details("ai:blocked", 20, [_hold_comment(5, "pr_on_branch", "400@release", 1)]),
		# Left out: done, non-canonical ref, untrusted, other kind, superseded, other item, bad key.
		"6": _details("ai:blocked", 20, [_hold_comment(6, "pr_on_branch", "401@main", 1, state="done")]),
		"7": _details("ai:blocked", 20, [_hold_comment(7, "workflow_run", "ci.yml@-main", 1)]),
		"8": _details("ai:blocked", 20, [_hold_comment(8, "pr_on_branch", "402@main", 1, login="mallory")]),
		"9": _details("ai:blocked", 20, [_hold_comment(9, "item_closed", "403", 1)]),
		"10": _details("ai:blocked", 20, [_hold_comment(10, "pr_on_branch", "404@main", 1), verdict]),
		"11": _details("ai:blocked", 20, [_hold_comment(99, "pr_on_branch", "405@main", 1)]),
		"x": _details("ai:blocked", 20, [_hold_comment(1, "pr_on_branch", "406@main", 1)]),
	}
	expected = {
		"workflow_run": [
			{"ref": CI_REF, "file": "ci.yml", "branch": "main", "since": _iso(9)},
			{"ref": "deploy.yaml@release/v1", "file": "deploy.yaml", "branch": "release/v1", "since": _iso(3)},
		],
		"pr_on_branch": [400],
	}
	assert scan.hold_refs(details, BOT) == expected
	assert scan.hold_refs({}, BOT) == {"workflow_run": [], "pr_on_branch": []}
	(tmp_path / "details.json").write_text(json.dumps(details), encoding="utf-8")
	assert scan.main(["hold-refs", "--details-file", str(tmp_path / "details.json"), "--trusted-login", BOT]) == 0
	assert json.loads(capsys.readouterr().out) == expected
	assert scan.main(["hold-refs", "--details-file", str(tmp_path / "missing.json"), "--trusted-login", BOT]) == 2
	assert scan.main(["hold-refs", "--details-file", str(tmp_path / "details.json"), "--trusted-login", "bad login"]) == 1


def test_hold_refs_leaves_out_holds_past_the_retry_gate(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	details = {
		# Edited 1h ago: inside the 6h gate, so its state is worth reading.
		"1": _details("ai:blocked", 20, [_hold_comment(1, "workflow_run", CI_REF, 1, posted_hours_ago=7)]),
		# Edited 7h ago: the gate is already open, so no read is needed.
		"2": _details("ai:blocked", 20, [_hold_comment(2, "workflow_run", "deploy.yml@main", 7, posted_hours_ago=9)]),
		"3": _details("ai:blocked", 20, [_hold_comment(3, "pr_on_branch", "400@main", 2)]),
		"4": _details("ai:blocked", 20, [_hold_comment(4, "pr_on_branch", "401@main", 6)]),
	}
	gate = NOW - dt.timedelta(hours=6)
	assert scan.hold_refs(details, BOT, gate) == {
		"workflow_run": [{"ref": CI_REF, "file": "ci.yml", "branch": "main", "since": _iso(7)}],
		"pr_on_branch": [400],
	}
	# Without the gate every open hold is listed, as before.
	assert len(scan.hold_refs(details, BOT)["workflow_run"]) == 2
	(tmp_path / "details.json").write_text(json.dumps(details), encoding="utf-8")
	base = ["hold-refs", "--details-file", str(tmp_path / "details.json"), "--trusted-login", BOT]
	now_iso = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
	assert scan.main(base + ["--now", now_iso, "--marker-hours", "6"]) == 0
	assert json.loads(capsys.readouterr().out)["pr_on_branch"] == [400]
	# --now and --marker-hours go together.
	assert scan.main(base + ["--now", now_iso]) != 0
	assert scan.main(base + ["--marker-hours", "6"]) != 0
