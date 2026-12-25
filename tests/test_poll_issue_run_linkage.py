#!/usr/bin/env python3
"""Stuck-backlog Phase 3: [issue:N] run linkage and Actions queue backpressure.

Clarify, plan and implement wrapper runs run on the default branch, so the
poller could not link a queued run to its issue through ``head_branch`` and
stall recovery re-dispatched the issue into an already jammed queue. These
tests pin (clarify-respond wrapper runs, #9765, behave the same way):

- the wrapper ``run-name: "<name> [issue:${{ github.event.issue.number }}]"``;
- ``build_active_issue_set`` linking runs through that exact title;
- the ``QUEUE_BACKPRESSURE`` hold at the top of ``phase_cap_can_dispatch``;
- the loader keeping ``total_count`` from the existing queued read;
- the heal readers still matching these runs after the title change.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
POLLER_SCRIPT = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
HEAL_SCRIPT = REPO_ROOT / "scripts" / "workflow_failure_heal.py"

ACTIVE_SET_FUNCTIONS = (
	"workflow_run_cache_load",
	"workflow_run_is_implement",
	"workflow_run_is_review_family",
	"workflow_run_stall_threshold_seconds",
	"workflow_run_is_fresh",
	"build_active_issue_set",
)
DISPATCH_FUNCTIONS = (
	"phase_cap_running_for_state",
	"queue_backpressure_holds_dispatch",
	"queue_backpressure_holds_uncapped_stall_action",
	"phase_cap_can_dispatch",
)

WRAPPERS = {
	".github/workflows/internal-clarify.yml": "Internal: AI Clarify",
	".github/workflows/internal-plan.yml": "Internal: AI Plan",
	".github/workflows/internal-implement.yml": "Internal: AI Implement",
	"workflow-templates/ai-clarify.yml": "AI Clarify",
	"workflow-templates/ai-plan.yml": "AI Plan",
	"workflow-templates/ai-implement.yml": "AI Implement",
	".github/workflows/internal-orchestrate-clarify-respond.yml": "Internal: AI Orchestrate Clarify Respond",
	"workflow-templates/ai-orchestrate-clarify-respond.yml": "AI Orchestrate Clarify Respond",
}


def _extract(names: tuple[str, ...]) -> str:
	lines = POLLER_SCRIPT.read_text(encoding="utf-8").splitlines()
	chunks = []
	for name in names:
		start = next(i for i, line in enumerate(lines) if line.startswith(f"{name}()"))
		end = next(i for i in range(start, len(lines)) if lines[i] == "}")
		chunks.append("\n".join(lines[start:end + 1]))
	return "\n\n".join(chunks) + "\n"


def _run_bash(script: str, cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
	full_env = os.environ.copy()
	full_env["PYTHONDONTWRITEBYTECODE"] = "1"
	for key in ("ACTIONS_QUEUE_BACKPRESSURE_HIGH", "QUEUED_RUN_ZOMBIE_MINUTES", "ACTIONS_QUEUED_TOTAL"):
		full_env.pop(key, None)
	if env:
		full_env.update(env)
	return subprocess.run(["bash", "-c", script], cwd=cwd, env=full_env, capture_output=True, text=True)


def _iso_minutes_ago(minutes: int) -> str:
	ts = datetime.now(timezone.utc) - timedelta(minutes=minutes)
	return ts.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _run(*, run_id: int, name: str, title: str, status: str = "queued", event: str = "issue_comment",
		branch: str = "main", age_minutes: int = 5) -> dict:
	ts = _iso_minutes_ago(age_minutes)
	return {
		"id": run_id,
		"name": name,
		"display_title": title,
		"status": status,
		"event": event,
		"head_branch": branch,
		"path": ".github/workflows/internal-plan.yml",
		"created_at": ts,
		"run_started_at": ts,
	}


def _active_set(tmp_path: Path, runs: list[dict], env: dict[str, str] | None = None) -> set[str]:
	(tmp_path / "fns.sh").write_text(_extract(ACTIVE_SET_FUNCTIONS), encoding="utf-8")
	(tmp_path / "blob.json").write_text(json.dumps({"workflow_runs": runs}), encoding="utf-8")
	script = r'''
set -euo pipefail
source ./fns.sh
_load_actions_runs_cached() { cat ./blob.json; }
STALL_THRESHOLD_MINUTES=120
REVIEW_RUN_MAX_RUNTIME_MINUTES=240
build_active_issue_set
'''
	result = _run_bash(script, tmp_path, env)
	assert result.returncode == 0, result.stderr
	return {line for line in result.stdout.splitlines() if line.strip()}


# --- [issue:N] title linkage --------------------------------------------------


def test_tagged_queued_plan_run_is_active(tmp_path: Path) -> None:
	runs = [_run(run_id=1, name="Internal: AI Plan", title="Internal: AI Plan [issue:42]")]
	assert _active_set(tmp_path, runs) == {"42"}


def test_tagged_queued_clarify_respond_run_is_active(tmp_path: Path) -> None:
	# Clarify-respond wrappers (#9765) also run on the default branch from an
	# issue comment, so only the [issue:N] title links their queued runs.
	path = ".github/workflows/internal-orchestrate-clarify-respond.yml"
	runs = [
		dict(_run(run_id=1, name="Internal: AI Orchestrate Clarify Respond",
			title="Internal: AI Orchestrate Clarify Respond [issue:42]"), path=path),
		dict(_run(run_id=2, name="AI Orchestrate Clarify Respond",
			title="AI Orchestrate Clarify Respond [issue:43]"),
			path=".github/workflows/ai-orchestrate-clarify-respond.yml"),
	]
	active = _active_set(tmp_path, runs)
	assert "42" in active
	assert "43" in active


def test_tagged_in_progress_consumer_run_is_active(tmp_path: Path) -> None:
	runs = [_run(run_id=1, name="AI Implement", title="AI Implement [issue:7]", status="in_progress", event="issues")]
	assert _active_set(tmp_path, runs) == {"7"}


def test_tagged_branch_and_untagged_runs_union(tmp_path: Path) -> None:
	untagged = [
		_run(run_id=1, name="Review", title="Some PR", status="in_progress", event="pull_request", branch="ai/issue-7"),
		_run(run_id=2, name="Internal: AI Plan", title="Fix the widget"),
	]
	tagged = [_run(run_id=3, name="Internal: AI Implement", title="Internal: AI Implement [issue:42]")]
	# Untagged-only output is exactly what head_branch matching gives.
	assert _active_set(tmp_path, untagged) == {"7"}
	assert _active_set(tmp_path, untagged + tagged) == {"7", "42"}


def test_pull_request_run_with_forged_tag_is_ignored(tmp_path: Path) -> None:
	runs = [_run(run_id=1, name="x", title="x [issue:5]", event="pull_request", branch="feature")]
	assert _active_set(tmp_path, runs) == set()


@pytest.mark.parametrize(
	"title",
	[
		"Other [issue:5]",
		"Internal: AI Plan [issue:05]",
		"Internal: AI Plan [issue:5] extra",
		"Internal: AI Plan  [issue:5]",
		"Internal: AI Plan [issue:12345678901]",
	],
)
def test_title_not_exactly_name_plus_tag_is_ignored(tmp_path: Path, title: str) -> None:
	runs = [_run(run_id=1, name="Internal: AI Plan", title=title)]
	assert _active_set(tmp_path, runs) == set()


def test_tagged_queued_run_past_stall_cutoff_stays_active(tmp_path: Path) -> None:
	runs = [_run(run_id=1, name="Internal: AI Plan", title="Internal: AI Plan [issue:42]", age_minutes=300)]
	assert _active_set(tmp_path, runs) == {"42"}


def test_tagged_queued_run_past_zombie_window_is_inactive(tmp_path: Path) -> None:
	runs = [_run(run_id=1, name="Internal: AI Plan", title="Internal: AI Plan [issue:42]", age_minutes=1500)]
	assert _active_set(tmp_path, runs) == set()


def test_tagged_queued_zombie_window_override_and_invalid_fallback(tmp_path: Path) -> None:
	runs = [_run(run_id=1, name="Internal: AI Plan", title="Internal: AI Plan [issue:42]", age_minutes=300)]
	assert _active_set(tmp_path, runs, {"QUEUED_RUN_ZOMBIE_MINUTES": "200"}) == set()
	# Not a positive integer: falls back to STALL_THRESHOLD_MINUTES (120).
	assert _active_set(tmp_path, runs, {"QUEUED_RUN_ZOMBIE_MINUTES": "abc"}) == set()


def test_untagged_queued_run_past_stall_cutoff_still_excluded(tmp_path: Path) -> None:
	runs = [_run(run_id=1, name="Internal: AI Implement", title="Fix", branch="ai/issue-9", age_minutes=300)]
	assert _active_set(tmp_path, runs) == set()


def test_tagged_in_progress_run_past_stall_cutoff_is_inactive(tmp_path: Path) -> None:
	runs = [_run(run_id=1, name="Internal: AI Plan", title="Internal: AI Plan [issue:42]", status="in_progress",
		age_minutes=300)]
	assert _active_set(tmp_path, runs) == set()


# --- live run-name shape (#11995) --------------------------------------------
# GitHub copies a custom run-name into the REST `name`: run 51721739645 returned
# name == display_title == "AI Implement [issue:7033]", event issue_comment,
# head_branch main.


def _live_implement(**kwargs) -> dict:
	title = kwargs.pop("title", "AI Implement [issue:42]")
	return dict(_run(run_id=kwargs.pop("run_id", 1), name=title, title=title, **kwargs),
		path=".github/workflows/ai-implement.yml")


def test_live_shape_in_progress_implement_run_is_active(tmp_path: Path) -> None:
	# 143 minutes in: past the 120-minute general cutoff, inside the implement window.
	runs = [_live_implement(status="in_progress", age_minutes=143)]
	assert _active_set(tmp_path, runs) == {"42"}


def test_live_shape_queued_run_is_active(tmp_path: Path) -> None:
	runs = [_live_implement(title="Internal: AI Plan [issue:43]")]
	assert _active_set(tmp_path, runs) == {"43"}


def test_live_shape_on_pull_request_event_is_not_active(tmp_path: Path) -> None:
	runs = [_live_implement(status="in_progress", event="pull_request", branch="feature")]
	assert _active_set(tmp_path, runs) == set()


def test_issue_title_ending_in_a_tag_on_an_untagged_workflow_is_not_active(tmp_path: Path) -> None:
	runs = [_run(run_id=1, name="AI Clarify", title="Fix [issue:6]", status="in_progress")]
	assert _active_set(tmp_path, runs) == set()


# --- queue backpressure ------------------------------------------------------


def _dispatch(tmp_path: Path, action: str, *, total: str | None, high: str | None = None,
		caps_enabled: bool = False) -> subprocess.CompletedProcess[str]:
	(tmp_path / "dispatch.sh").write_text(_extract(DISPATCH_FUNCTIONS), encoding="utf-8")
	lines = ["set -euo pipefail", "source ./dispatch.sh"]
	if total is not None:
		lines.append(f"ACTIONS_QUEUED_TOTAL='{total}'")
	if high is not None:
		lines.append(f"ACTIONS_QUEUE_BACKPRESSURE_HIGH='{high}'")
	if caps_enabled:
		lines.append("PHASE_CAPS_ENABLED='true'")
		lines.append("PHASE_CAPS_STATUS='ok'")
		lines.append("""PHASE_CAPS_MAX_BY_STATE='{"ai:planning":0}'""")
		lines.append("""PHASE_CAPS_RUNNING_BY_STATE='{"ai:planning":0}'""")
	lines.append("rc=0")
	lines.append(f"phase_cap_can_dispatch 'ai:planning' '{action}' '42' || rc=$?")
	lines.append('echo "rc=${rc}"')
	return _run_bash("\n".join(lines) + "\n", tmp_path)


def test_queue_at_threshold_holds_dispatch(tmp_path: Path) -> None:
	result = _dispatch(tmp_path, "retrigger_plan", total="150")
	assert result.returncode == 0, result.stderr
	assert "rc=1" in result.stdout
	assert ("QUEUE_BACKPRESSURE outcome=held state=ai:planning action=retrigger_plan issue=42 queued=150"
		in result.stdout)
	assert "QUEUE_BACKPRESSURE outcome=on queued=150 high=150" in result.stderr


def test_queue_below_threshold_keeps_legacy_result(tmp_path: Path) -> None:
	result = _dispatch(tmp_path, "retrigger_plan", total="149")
	assert result.returncode == 0, result.stderr
	assert "rc=0" in result.stdout
	assert "outcome=held" not in result.stdout
	assert "QUEUE_BACKPRESSURE outcome=off queued=149 high=150" in result.stderr
	# Legacy phase caps still apply below the threshold.
	capped = _dispatch(tmp_path, "retrigger_plan", total="149", caps_enabled=True)
	assert "rc=1" in capped.stdout
	assert "phase_capped state=ai:planning action=retrigger_plan issue=42" in capped.stdout


@pytest.mark.parametrize("action", ["attempt_merge", "escalate_human", "skip"])
def test_exempt_actions_are_never_held(tmp_path: Path, action: str) -> None:
	result = _dispatch(tmp_path, action, total="500")
	assert result.returncode == 0, result.stderr
	assert "rc=0" in result.stdout
	assert "QUEUE_BACKPRESSURE" not in result.stdout + result.stderr


@pytest.mark.parametrize(
	("total", "high", "marker"),
	[
		("500", "-1", None),
		("500", "0", None),
		("500", "abc", "::warning::QUEUE_BACKPRESSURE outcome=off reason=invalid_threshold"),
		("", None, "QUEUE_BACKPRESSURE outcome=unknown queued=unknown high=150"),
		(None, None, "QUEUE_BACKPRESSURE outcome=unknown queued=unknown high=150"),
	],
)
def test_disabled_or_unknown_keeps_legacy_result(tmp_path: Path, total: str | None, high: str | None,
		marker: str | None) -> None:
	result = _dispatch(tmp_path, "retrigger_plan", total=total, high=high)
	assert result.returncode == 0, result.stderr
	assert "rc=0" in result.stdout
	assert "outcome=held" not in result.stdout
	if marker:
		assert marker in result.stderr


def test_custom_threshold(tmp_path: Path) -> None:
	result = _dispatch(tmp_path, "create_issue", total="20", high="20")
	assert "rc=1" in result.stdout
	assert "QUEUE_BACKPRESSURE outcome=held" in result.stdout


def _uncapped(tmp_path: Path, action: str, *, total: str) -> subprocess.CompletedProcess[str]:
	(tmp_path / "dispatch.sh").write_text(_extract(DISPATCH_FUNCTIONS), encoding="utf-8")
	script = (
		"set -euo pipefail\nsource ./dispatch.sh\n"
		f"ACTIONS_QUEUED_TOTAL='{total}'\nrc=0\n"
		f"queue_backpressure_holds_uncapped_stall_action '{action}' '42' || rc=$?\n"
		'echo "rc=${rc}"\n'
	)
	return _run_bash(script, tmp_path)


@pytest.mark.parametrize("action", ["retrigger_review", "resolve_merge_conflict", "close_and_reissue"])
def test_uncapped_stall_dispatch_is_held_at_threshold(tmp_path: Path, action: str) -> None:
	held = _uncapped(tmp_path, action, total="150")
	assert held.returncode == 0, held.stderr
	assert "rc=0" in held.stdout
	assert f"QUEUE_BACKPRESSURE outcome=held state=none action={action} issue=42 queued=150" in held.stdout
	below = _uncapped(tmp_path, action, total="149")
	assert "rc=1" in below.stdout
	assert "outcome=held" not in below.stdout


@pytest.mark.parametrize("action", ["run_stall_judge", "attempt_merge", "escalate_human", "skip"])
def test_uncapped_hold_ignores_non_dispatching_actions(tmp_path: Path, action: str) -> None:
	result = _uncapped(tmp_path, action, total="500")
	assert result.returncode == 0, result.stderr
	assert "rc=1" in result.stdout
	assert "QUEUE_BACKPRESSURE" not in result.stdout + result.stderr


def test_stall_guards_hold_uncapped_actions() -> None:
	text = POLLER_SCRIPT.read_text(encoding="utf-8")
	for var in ("phase_cap_state", "_std_phase_cap_state", "_recover_phase_cap_state"):
		guard = (f'if [ -z "${{{var}}}" ] && queue_backpressure_holds_uncapped_stall_action "${{action}}" "${{issue_num}}"; then\n'
			)
		assert text.count(guard) == 1, var
	assert text.count("reason=queue_backpressure phase=${phase} action=${action}") == 3


def test_early_conflict_and_autofix_stall_dispatches_are_held() -> None:
	# The open-linked-PR conflict resolver / changes-requested autofix
	# dispatches return or continue before the stall guards above, so each
	# carries its own hold right before the dispatch call.
	text = POLLER_SCRIPT.read_text(encoding="utf-8")
	sites = (
		("dispatch_conflict_resolver", "${STALL_CONFLICT_PR_NUM}",
			'_dispatch_review_for_conflicts "${STALL_CONFLICT_PR_NUM}" "${STALL_CONFLICT_HEAD_REF}" || _std_conflict_rc=$?'),
		("dispatch_conflict_resolver", "${_lpr_num}",
			'_dispatch_review_for_conflicts "${_lpr_num}" "${_opr_head_ref}" || _opr_dispatch_rc=$?'),
		("dispatch_autofix", "${_lpr_num}",
			'_dispatch_review_for_conflicts "${_lpr_num}" "${_opr_head_ref}" || _opr_autofix_rc=$?'),
	)
	for token, pr_var, dispatch in sites:
		assert text.count(dispatch) == 1, dispatch
		at = text.index(dispatch)
		guard = f'if queue_backpressure_holds_dispatch "none" "{token}" "${{issue_num}}"; then'
		guard_at = text.rfind(guard, 0, at)
		assert guard_at != -1, dispatch
		between = text[guard_at:at]
		assert (f"STALL_SKIP issue=${{issue_num}} reason=queue_backpressure pr={pr_var} "
			"phase=${phase} action=${action}") in between, dispatch
		assert "continue" in between or "return 1" in between, dispatch
		# No other dispatch sits between the guard and its call site.
		assert "_dispatch_review_for_conflicts" not in between, dispatch


# --- loader keeps total_count --------------------------------------------------


def _loader_script(queued_payload: str) -> str:
	return (
		"set -euo pipefail\n"
		"source ./loader.sh\n"
		"ACTIONS_RUNS_CACHE_TTL_SECONDS=60\n"
		"GITHUB_REPOSITORY=octo/example\n"
		"gh_retry() { \"$@\"; }\n"
		"gh() { printf 'HTTP/2.0 200 OK\\r\\n\\r\\n{\"total_count\":1,\"workflow_runs\":[{\"id\":1,\"status\":\"in_progress\"}]}\\n'; }\n"
		"_safe_gh_jq() {\n"
		"  case \"$1\" in\n"
		f"    *status=queued*) printf '%s' '{queued_payload}' ;;\n"
		"    *) printf '%s' '[]' ;;\n"
		"  esac\n"
		"}\n"
		"_load_actions_runs_cached >blob.out\n"
		"echo \"total=${ACTIONS_QUEUED_TOTAL}\"\n"
		"jq -c '[.workflow_runs[].id]' blob.out\n"
	)


def test_loader_records_queued_total_from_existing_read(tmp_path: Path) -> None:
	text = _extract(("_load_actions_runs_cached",))
	assert "status=queued&per_page=50" in text
	assert "--jq '{total_count: .total_count, workflow_runs: .workflow_runs}'" in text
	assert "declare -g ACTIONS_QUEUED_TOTAL=''" in POLLER_SCRIPT.read_text(encoding="utf-8")
	(tmp_path / "loader.sh").write_text("declare -g _ACTIONS_RUNS_BLOB_READY='false'\ndeclare -g ACTIONS_QUEUED_TOTAL=''\n" + text,
		encoding="utf-8")
	result = _run_bash(_loader_script('{"total_count":321,"workflow_runs":[{"id":2,"status":"queued"}]}'), tmp_path)
	assert result.returncode == 0, result.stderr
	assert "total=321" in result.stdout
	assert "[1,2]" in result.stdout
	# A bare array (old shape or a stub) keeps the runs and leaves the depth unknown.
	legacy = _run_bash(_loader_script('[{"id":3,"status":"queued"}]'), tmp_path)
	assert legacy.returncode == 0, legacy.stderr
	assert "total=\n" in legacy.stdout
	assert "[1,3]" in legacy.stdout


def test_loader_keeps_depth_stamps_on_full_size_queued_rows(tmp_path: Path) -> None:
	# Issue #11947: rows are reduced to the fields readers use; the depth stamps
	# survive on a full-size queued row and the padding fields are dropped.
	text = _extract(("_load_actions_runs_cached",))
	(tmp_path / "loader.sh").write_text("declare -g _ACTIONS_RUNS_BLOB_READY='false'\ndeclare -g ACTIONS_QUEUED_TOTAL=''\n" + text,
		encoding="utf-8")
	row = {"id": 2, "status": "queued", "created_at": _iso_minutes_ago(5),
		"repository": {"description": "r" * 6000}, "head_commit": {"message": "m" * 6000}}
	result = _run_bash(_loader_script(json.dumps({"total_count": 321, "workflow_runs": [row]}))
		+ "jq -c '[.workflow_runs[] | select(.id == 2) | [._poller_queued_total, (._poller_queued_total_at | type), "
		"has(\"repository\"), has(\"head_commit\"), .created_at != null]]' blob.out\n", tmp_path)
	assert result.returncode == 0, result.stderr
	assert "total=321" in result.stdout
	assert '[[321,"number",false,false,true]]' in result.stdout, result.stdout


def _cached_loader(tmp_path: Path, *, cached_runs: list[dict], fetched_age_seconds: int, status_line: str,
		env: dict[str, str] | None = None) -> str:
	"""Run the loader with a stub ai_memory cache hit; return the restored depth."""
	(tmp_path / "loader.sh").write_text(
		"declare -g _ACTIONS_RUNS_BLOB_READY='false'\ndeclare -g ACTIONS_QUEUED_TOTAL=''\n"
		+ _extract(("_actions_queued_total_from_cached_runs", "_load_actions_runs_cached")), encoding="utf-8")
	fetched_at = (datetime.now(timezone.utc) - timedelta(seconds=fetched_age_seconds)).replace(microsecond=0)
	cache = {"ok": True, "hit": True, "cache": {"runs": cached_runs, "etag": "W/\"abc\"",
		"fetched_at": fetched_at.isoformat().replace("+00:00", "Z")}}
	(tmp_path / "scripts").mkdir(exist_ok=True)
	(tmp_path / "scripts" / "ai_memory.py").write_text(
		"import sys\nif sys.argv[2] == 'get':\n\tprint(" + repr(json.dumps(cache)) + ")\n", encoding="utf-8")
	script = (
		"set -euo pipefail\n"
		"source ./loader.sh\n"
		"ACTIONS_RUNS_CACHE_TTL_SECONDS=60\n"
		"GITHUB_REPOSITORY=octo/example\n"
		"_memory_enabled() { return 0; }\n"
		"gh_retry() { \"$@\"; }\n"
		f"gh() {{ printf '{status_line}\\r\\n\\r\\n'; }}\n"
		"_safe_gh_jq() { echo 'unexpected queued read' >&2; return 1; }\n"
		"_load_actions_runs_cached >blob.out\n"
		"echo \"total=${ACTIONS_QUEUED_TOTAL}\"\n"
	)
	result = _run_bash(script, tmp_path, env)
	assert result.returncode == 0, result.stderr
	assert "unexpected queued read" not in result.stderr
	match = re.search(r"(?m)^total=(.*)$", result.stdout)
	assert match, result.stdout
	return match.group(1)


def test_loader_stamps_queued_rows_with_depth(tmp_path: Path) -> None:
	text = _extract(("_load_actions_runs_cached",))
	(tmp_path / "loader.sh").write_text("declare -g _ACTIONS_RUNS_BLOB_READY='false'\ndeclare -g ACTIONS_QUEUED_TOTAL=''\n" + text,
		encoding="utf-8")
	result = _run_bash(_loader_script('{"total_count":321,"workflow_runs":[{"id":2,"status":"queued"}]}')
		+ "jq -c '[.workflow_runs[] | select(.id == 2) | ._poller_queued_total]' blob.out\n", tmp_path)
	assert result.returncode == 0, result.stderr
	assert "[321]" in result.stdout


def _stamped(total: int, age_seconds: int) -> list[dict]:
	at = int(datetime.now(timezone.utc).timestamp()) - age_seconds
	return [{"id": 9, "status": "queued", "_poller_queued_total": total, "_poller_queued_total_at": at}]


@pytest.mark.parametrize("status_line", ["HTTP/2.0 304 Not Modified", "HTTP/2.0 200 OK"])
def test_cached_paths_restore_recent_queued_depth(tmp_path: Path, status_line: str) -> None:
	# 304 reuse (cache past its TTL) and an in-TTL cache hit both skip the
	# queued read, so the depth comes from the stamp on the cached rows.
	age = 300 if "304" in status_line else 5
	assert _cached_loader(tmp_path, cached_runs=_stamped(400, 60), fetched_age_seconds=age,
		status_line=status_line) == "400"


def test_unconfirmed_fetch_fallback_restores_recent_queued_depth(tmp_path: Path) -> None:
	# A failed in-progress read (no parseable body) falls back to the cached
	# rows, so the depth stamp on them is restored as on the 304 path.
	assert _cached_loader(tmp_path, cached_runs=_stamped(400, 60), fetched_age_seconds=300,
		status_line="HTTP/2.0 500 Internal Server Error") == "400"
	assert _cached_loader(tmp_path, cached_runs=_stamped(400, 4000), fetched_age_seconds=300,
		status_line="HTTP/2.0 500 Internal Server Error") == ""


def test_304_reuse_trusts_depth_stamp_up_to_an_hour(tmp_path: Path) -> None:
	# A 304 means the in-progress list is unchanged, so consecutive 304 ticks
	# keep the hold past 1800s; the 3600s cap still bounds a cancelled queue.
	assert _cached_loader(tmp_path, cached_runs=_stamped(400, 2700), fetched_age_seconds=300,
		status_line="HTTP/2.0 304 Not Modified") == "400"
	assert _cached_loader(tmp_path, cached_runs=_stamped(400, 3700), fetched_age_seconds=300,
		status_line="HTTP/2.0 304 Not Modified") == ""
	# The unconfirmed-fetch fallback has no such evidence and keeps 1800s.
	assert _cached_loader(tmp_path, cached_runs=_stamped(400, 2700), fetched_age_seconds=300,
		status_line="HTTP/2.0 500 Internal Server Error") == ""


def test_mktemp_failure_fallback_restores_recent_queued_depth(tmp_path: Path) -> None:
	# A TMPDIR that does not exist makes every mktemp fail, so the loader takes
	# the reason=mktemp_failed branch and reuses the cached rows.
	# The gh stub would answer 304; a 2700s stamp coming back unknown proves the
	# 304 path (3600s bound) never ran and the fallback kept its 1800s bound.
	env = {"TMPDIR": str(tmp_path / "missing-tmpdir")}
	assert _cached_loader(tmp_path, cached_runs=_stamped(400, 60), fetched_age_seconds=300,
		status_line="HTTP/2.0 304 Not Modified", env=env) == "400"
	assert _cached_loader(tmp_path, cached_runs=_stamped(400, 2700), fetched_age_seconds=300,
		status_line="HTTP/2.0 304 Not Modified", env=env) == ""


def test_cached_paths_leave_stale_or_missing_depth_unknown(tmp_path: Path) -> None:
	assert _cached_loader(tmp_path, cached_runs=_stamped(400, 4000), fetched_age_seconds=300,
		status_line="HTTP/2.0 304 Not Modified") == ""
	assert _cached_loader(tmp_path, cached_runs=[{"id": 9, "status": "queued"}], fetched_age_seconds=300,
		status_line="HTTP/2.0 304 Not Modified") == ""


# --- wrapper run-names -------------------------------------------------------------


@pytest.mark.parametrize(("rel_path", "name"), sorted(WRAPPERS.items()))
def test_wrapper_run_name_carries_issue_tag(rel_path: str, name: str) -> None:
	text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
	names = re.findall(r"(?m)^name: (.+)$", text)
	assert len(names) == 1
	assert names[0].strip().strip('"') == name
	run_names = re.findall(r"(?m)^run-name: (.+)$", text)
	assert run_names == [
		"\"${{ !startsWith(github.event.issue.title, '[E2E ') && "
		f"format('{name} [issue:{{0}}]', github.event.issue.number) || '' }}}}\""
	]


# The release gate looks up its smoke runs by BOTH the run's REST `name`
# (`select(.name | test("Clarif"|"Plan"|"Implement"; "i"))`) and
# `display_title == <issue title>`. A custom run-name becomes `name` too, so an
# "[E2E " issue must get an empty run-name: GitHub then keeps `name` = the
# workflow `name:` and `display_title` = the issue title (Test & Mark Stable
# run 46828234419 failed when the run-name was the issue title).
GATE_NAME_FILTERS = {
	"clarify": "Clarif",
	"orchestrate-clarify-respond": "Clarif",
	"plan": "Plan",
	"implement": "Implement",
}


@pytest.mark.parametrize(("rel_path", "name"), sorted(WRAPPERS.items()))
def test_release_gate_smoke_runs_keep_the_default_run_name(rel_path: str, name: str) -> None:
	text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
	run_name = re.findall(r"(?m)^run-name: (.+)$", text)[0]
	# The E2E branch is the empty string, and the issue title never becomes the run-name.
	assert run_name.endswith(" || '' }}\"")
	assert "&& github.event.issue.title" not in run_name
	assert run_name.startswith("\"${{ !startsWith(github.event.issue.title, '[E2E ') && format(")
	# With the default name, the gate's name filter for that phase matches.
	stem = Path(rel_path).stem.removeprefix("internal-").removeprefix("ai-")
	assert re.search(GATE_NAME_FILTERS[stem], name, re.IGNORECASE), (rel_path, name)


def _expanded_release_gate_text() -> str:
	"""test-and-mark-stable.yml with its moved step bodies inlined again."""
	sys.path.insert(0, str(Path(__file__).resolve().parent))
	from review_autofix_step_scripts import expanded_test_and_mark_stable_text

	return expanded_test_and_mark_stable_text()


def test_release_gate_name_filters_are_the_ones_pinned_here() -> None:
	helper = (REPO_ROOT / "scripts" / "comprehensive_test_and_release_gh_api.sh").read_text(encoding="utf-8")
	assert 'select(.name | test($name_re; "i"))' in helper
	assert 'select($title == "" or .display_title == $title)' in helper
	# Expanded: the Phase 1 body lives in scripts/stable_e2e_step_wait_clarify.sh (#11167).
	gate = _expanded_release_gate_text()
	assert 'capture_run_id "Clarif"' in gate
	plan_wait = (REPO_ROOT / "scripts" / "stable_e2e_step_wait_plan.sh").read_text(encoding="utf-8")
	assert 'capture_run_id "Plan"' in plan_wait
	assert 'select(.name | test("Plan"; "i")) | select(.display_title == $title)' in plan_wait
	implement_wait = (REPO_ROOT / "scripts" / "stable_e2e_step_wait_implement.sh").read_text(encoding="utf-8")
	assert 'capture_run_id "Implement"' in implement_wait
	assert '(.name | test("Implement"; "i"))) | select(.display_title' in implement_wait


def test_release_gate_smoke_titles_keep_legacy_run_title() -> None:
	# The stable gate finds smoke clarify/plan/implement runs by workflow
	# name and display_title == issue title, so the wrappers give "[E2E "
	# issues an empty run-name. Every smoke issue title the gate creates must
	# carry that prefix. Expanded: the create-issue body lives in
	# scripts/stable_e2e_step_create_issue.sh (#11167).
	gate = _expanded_release_gate_text()
	titles = re.findall(r'(?m)^\s*TITLE="([^"]*)"', gate)
	assert titles
	assert all(title.startswith("[E2E ") for title in titles), titles


# --- heal readers keep matching wrapper runs -----------------------------------------


@pytest.fixture(scope="module")
def heal():
	spec = importlib.util.spec_from_file_location("heal_issue_run_linkage", HEAL_SCRIPT)
	module = importlib.util.module_from_spec(spec)
	sys.modules[spec.name] = module
	spec.loader.exec_module(module)
	return module


def _heal_run(title: str, *, name: str = "Internal: AI Plan", event: str = "issue_comment") -> dict:
	return {
		"id": 11,
		"name": name,
		"display_title": title,
		"event": event,
		"repository": {"full_name": "octo/example"},
		"conclusion": "failure",
		"created_at": "2026-11-18T10:00:00Z",
		"html_url": "https://github.com/octo/example/actions/runs/11",
	}


def test_heal_issue_linked_run_matches(heal) -> None:
	match = heal._issue_linked_run_matches
	kwargs = {"title": "Fix the widget", "wanted": "octo/example"}
	assert match(_heal_run("Fix the widget"), **kwargs)
	assert match(_heal_run("Fix the widget"), number=42, **kwargs)
	assert match(_heal_run("Internal: AI Plan [issue:42]"), number=42, **kwargs)
	assert not match(_heal_run("Internal: AI Plan [issue:42]"), **kwargs)
	assert not match(_heal_run("Internal: AI Plan [issue:43]"), number=42, **kwargs)
	assert not match(_heal_run("x [issue:42]", name="x", event="pull_request"), number=42, **kwargs)
	# Live shape (#11995): GitHub copies the run-name into `name`.
	assert match(_heal_run("Internal: AI Plan [issue:42]", name="Internal: AI Plan [issue:42]"), number=42, **kwargs)
	assert not match(_heal_run("Internal: AI Plan [issue:42]", name="Internal: AI Plan [issue:42]"), number=43, **kwargs)


def test_heal_select_failed_runs_accepts_tagged_title(heal) -> None:
	runs = [
		_heal_run("Internal: AI Implement [issue:42]", name="Internal: AI Implement"),
		_heal_run("Internal: AI Implement [issue:43]", name="Internal: AI Implement"),
		_heal_run("x [issue:42]", name="x", event="pull_request"),
	]
	picked = heal.select_failed_runs(runs, title="Fix the widget", tracking_issue=42)
	assert [item["workflow_name"] for item in picked] == ["Internal: AI Implement"]
	assert heal.select_failed_runs(runs, title="Fix the widget") == []
	assert len(heal.select_failed_runs([_heal_run("Fix the widget")], title="Fix the widget")) == 1


def test_heal_trend_issue_linked_runs_accepts_tagged_title(heal) -> None:
	issues = [(42, {"number": 42, "title": "Fix the widget"})]
	pages = [{"workflow_runs": [
		_heal_run("Fix the widget"),
		_heal_run("Internal: AI Plan [issue:42]"),
		_heal_run("Internal: AI Plan [issue:43]"),
		_heal_run("x [issue:42]", name="x", event="pull_request"),
	]}]
	out = heal._trend_issue_linked_runs(issues, pages, repo="octo/example")
	assert [run["display_title"] for run in out] == ["Fix the widget", "Internal: AI Plan [issue:42]"]


# --- truncated queued page (Refs #9421) ----------------------------------------


def _linkage_truncated(tmp_path: Path, *, total: str, rows: list[dict], action: str = "retrigger_plan",
		high: str | None = None, ready: str = "true") -> subprocess.CompletedProcess[str]:
	(tmp_path / "qlt.sh").write_text(_extract(("queue_linkage_truncated_holds_stall_action",)), encoding="utf-8")
	(tmp_path / "blob.json").write_text(json.dumps({"workflow_runs": rows}), encoding="utf-8")
	lines = ["set -euo pipefail", "source ./qlt.sh", f"ACTIONS_QUEUED_TOTAL='{total}'",
		f"_ACTIONS_RUNS_BLOB_READY='{ready}'", '_ACTIONS_RUNS_BLOB_CACHE="$(cat ./blob.json)"']
	if high is not None:
		lines.append(f"ACTIONS_QUEUE_BACKPRESSURE_HIGH='{high}'")
	lines.append(f"rc=0\nqueue_linkage_truncated_holds_stall_action '{action}' '42' || rc=$?\necho \"rc=${{rc}}\"")
	result = _run_bash("\n".join(lines) + "\n", tmp_path)
	assert result.returncode == 0, result.stderr
	return result


def _page(count: int = 50, age_minutes: int = 10) -> list[dict]:
	return [_run(run_id=i, name="Other", title="x", age_minutes=age_minutes + i) for i in range(count)]


def test_truncated_queued_page_holds_stall_redispatch(tmp_path: Path) -> None:
	# 80 queued, only 50 visible: a tagged run may sit outside the page.
	result = _linkage_truncated(tmp_path, total="80", rows=_page())
	assert "rc=0" in result.stdout
	assert ("QUEUE_BACKPRESSURE outcome=held state=none action=retrigger_plan issue=42 queued=80 visible=50 "
		"reason=linkage_truncated") in result.stdout


@pytest.mark.parametrize(
	("kwargs", "label"),
	[
		({"total": "50"}, "fully_visible"),
		({"total": ""}, "unknown_depth"),
		({"total": "80", "high": "-1"}, "hold_switched_off"),
		({"total": "80", "action": "escalate_human"}, "exempt_action"),
		({"total": "80", "action": "run_stall_judge"}, "judge_exempt"),
		({"total": "80", "ready": "false"}, "blob_not_primed"),
	],
)
def test_truncated_queued_page_fails_open_otherwise(tmp_path: Path, kwargs: dict, label: str) -> None:
	result = _linkage_truncated(tmp_path, rows=_page(), **kwargs)
	assert "rc=1" in result.stdout, label
	assert "outcome=held" not in result.stdout, label


def test_truncated_page_past_zombie_window_does_not_hold(tmp_path: Path) -> None:
	# Every unseen row is older than the oldest visible one, which is already
	# past QUEUED_RUN_ZOMBIE_MINUTES (1440), so none of them could link.
	result = _linkage_truncated(tmp_path, total="80", rows=_page(age_minutes=1500))
	assert "rc=1" in result.stdout


def test_truncated_page_without_a_visible_queued_anchor_fails_open(tmp_path: Path) -> None:
	# A positive depth with no visible queued row (none at all, only in-progress
	# rows, or no parseable created_at) has no anchor for the zombie-window
	# test, so the hold must fail open (the shape the orchestrate-poll mocks use).
	in_progress = [_run(run_id=i, name="Other", title="x", status="in_progress") for i in range(3)]
	unparseable = [dict(_run(run_id=i, name="Other", title="x"), created_at="not-a-date") for i in range(3)]
	for label, rows in (("no_rows", []), ("only_in_progress_rows", in_progress), ("no_parseable_created_at", unparseable)):
		result = _linkage_truncated(tmp_path, total="80", rows=rows)
		assert "rc=1" in result.stdout, label
		assert "outcome=held" not in result.stdout, label


def _function_body(text: str, name: str) -> tuple[int, int]:
	start = text.index(f"\n{name}() {{\n")
	return start, text.index("\n}\n", start)


def test_stall_guards_call_the_truncated_page_hold() -> None:
	text = POLLER_SCRIPT.read_text(encoding="utf-8")
	call = 'queue_linkage_truncated_holds_stall_action "${action}" "${issue_num}"; then'
	assert text.count("&& " + call) == 2
	assert text.count("reason=queue_linkage_truncated phase=${phase} action=${action}") == 2
	# Each hold runs after its path's merged-PR reconcile (which queues no run,
	# so a merged PR is still reconciled while the queue is deep) and before
	# the first dispatch-capable guard of that path.
	sites = (
		("recover_stalled_issue",
			'_reconcile_merged_pr_issue "${issue_num}" "${phase}" "${action}" "${STALL_MERGED_PR_NUM}"',
			"# ---- Guard: owner hold on the linked PR",
			'_dispatch_review_for_conflicts "${_lpr_num}"'),
		("run_standalone_stall_recovery",
			'_reconcile_standalone_merged_pr_issue "${issue_num}"',
			"# ---- Merge-conflict pre-dispatch guard",
			'_dispatch_review_for_conflicts "${STALL_CONFLICT_PR_NUM}"'),
	)
	for name, reconcile, next_guard, dispatch in sites:
		start, end = _function_body(text, name)
		hold = text.index(call, start)
		assert hold < end, name
		assert start < text.index(reconcile, start) < hold, name
		assert hold < text.index(next_guard, start) < end, name
		assert hold < text.index(dispatch, start) < end, name
		assert text.index("reason=active_workflow", start) < hold or "has a recent active workflow run" in text[start:hold], name
