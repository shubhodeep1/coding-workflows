#!/usr/bin/env python3
"""The default branch is merged into the integration branch before validation.

Issue #11710: the per-tick main -> integration sync in
scripts/orchestrate_poll_process.sh skips validating, validation-fixing and
validation-failed, and neither /revalidate nor the automatic re-dispatches
synced, so a fix merged to the default branch never reached a project already
in validation (tele-funtoken-msg-scoring projects 6790, 6843 and 6719 failed
again on tests already corrected on main). dispatch_validation_if_needed now
calls _validation_dispatch_integration_sync right before every dispatch.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
POLLER = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
BRANCH = "orchestrator/project-6790"

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required")


def _poller_text() -> str:
	return POLLER.read_text(encoding="utf-8")


def _function_text(name: str) -> str:
	match = re.search(rf"^{re.escape(name)}\(\) \{{\n.*?^\}}\n", _poller_text(), re.S | re.M)
	assert match, name
	return match.group(0)


def _run_gate(
	state: dict,
	*,
	cycle: int = 2,
	active_checked: str = "false",
	active_rc: int = 1,
	sync_body: str = "INTEGRATION_SYNC_RESULT=merged; return 0",
	env_lines: tuple[str, ...] = (),
) -> tuple[subprocess.CompletedProcess, dict]:
	"""Run the real gate and boundary helper against stubbed sync / run probes."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		state_file = tmp / "state.json"
		state_file.write_text(json.dumps(state), encoding="utf-8")
		calls = tmp / "calls"
		script = "\n".join([
			"set -euo pipefail",
			f"STATE_FILE={str(state_file)!r}",
			"TRACKING_NUM=6790",
			"DEFAULT_BRANCH_TRACKING=main",
			*env_lines,
			f'post_state_comment() {{ echo "post" >> {str(calls)!r}; }}',
			'_orch_poll_default_branch_or_live() { echo main; }',
			f'has_active_validation_run() {{ echo "active $1" >> {str(calls)!r}; return {active_rc}; }}',
			f'sync_default_into_integration_branch() {{ echo "sync $1 $2 ${{3:-}}" >> {str(calls)!r}; INTEGRATION_SYNC_ATTEMPTED_TRACKING="${{TRACKING_NUM}}"; {sync_body}; }}',
			_function_text("_integration_sync_at_boundary"),
			_function_text("_validation_dispatch_integration_sync"),
			f'rc=0; _validation_dispatch_integration_sync {cycle} {BRANCH} {active_checked} || rc=$?',
			f'echo "rc=${{rc}}"; cat {str(calls)!r} 2>/dev/null || true',
		])
		result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
		final_state = json.loads(state_file.read_text(encoding="utf-8"))
	return result, final_state


def test_behind_and_clean_branch_syncs_once_at_the_validation_boundary() -> None:
	result, state = _run_gate({"validation_last_dispatch_cycle": 1, "sync": {"status": "active"}}, cycle=2)
	assert result.returncode == 0, result.stderr
	assert "rc=0" in result.stdout
	assert f"sync {BRANCH} main force" in result.stdout
	assert (
		f"INTEGRATION_SYNC_THROTTLE tracking_issue=6790 branch={BRANCH} outcome=synced reason=merged boundary=validation-2-1"
		in result.stdout
	)
	assert "active 6790" in result.stdout
	assert state["sync"]["boundary_forced"] == "validation-2-1"


def test_up_to_date_branch_skips_without_any_call() -> None:
	result, _ = _run_gate(
		{"sync": {"status": "active"}},
		env_lines=("INTEGRATION_BEHIND_BY_DEFAULT=0", f"INTEGRATION_BEHIND_BY_DEFAULT_FOR=6790:{BRANCH}:main"),
	)
	assert "rc=0" in result.stdout
	assert "outcome=skip reason=up_to_date boundary=validation-2-1" in result.stdout
	assert "sync " not in result.stdout
	assert "active " not in result.stdout


def test_behind_by_cached_for_another_project_is_ignored() -> None:
	result, _ = _run_gate(
		{"sync": {"status": "active"}},
		env_lines=("INTEGRATION_BEHIND_BY_DEFAULT=0", f"INTEGRATION_BEHIND_BY_DEFAULT_FOR=6772:{BRANCH}:main"),
	)
	assert "reason=up_to_date" not in result.stdout
	assert f"sync {BRANCH} main force" in result.stdout


def test_conflict_holds_the_dispatch() -> None:
	body = (
		"jq '.sync.status = \"conflict\" | .sync.last_conflict_fingerprint = \"fp1\"' \"${STATE_FILE}\" > \"${STATE_FILE}.tmp\""
		" && mv \"${STATE_FILE}.tmp\" \"${STATE_FILE}\"; INTEGRATION_SYNC_RESULT=conflict; return 0"
	)
	result, _ = _run_gate({"sync": {"status": "active"}}, sync_body=body)
	assert "rc=1" in result.stdout
	assert "outcome=hold reason=conflict boundary=validation-2-1" in result.stdout


def test_unclean_state_retries_the_unforced_sync_and_dispatches_once_healed() -> None:
	body = (
		"jq '.sync.status = \"active\" | .sync.last_conflict_fingerprint = \"\"' \"${STATE_FILE}\" > \"${STATE_FILE}.tmp\""
		" && mv \"${STATE_FILE}.tmp\" \"${STATE_FILE}\"; INTEGRATION_SYNC_RESULT=merged; return 0"
	)
	result, _ = _run_gate({"sync": {"status": "conflict", "last_conflict_fingerprint": "fp1"}}, sync_body=body)
	assert "rc=0" in result.stdout
	assert f"sync {BRANCH} main \n" in result.stdout + "\n"
	assert "main force" not in result.stdout
	assert "outcome=synced reason=merged" in result.stdout


def test_unclean_state_still_conflicting_keeps_holding() -> None:
	result, _ = _run_gate(
		{"sync": {"status": "conflict", "last_conflict_fingerprint": "fp1"}},
		sync_body="INTEGRATION_SYNC_RESULT=conflict; return 0",
	)
	assert "rc=1" in result.stdout
	assert "main force" not in result.stdout
	assert "outcome=hold reason=conflict" in result.stdout


def test_transient_failure_dispatches_and_logs_only_the_http_code() -> None:
	body = (
		"jq '.integration_sync_last_error = \"gh: Bad Gateway (HTTP 502) raw-secretish-text\"' \"${STATE_FILE}\" > \"${STATE_FILE}.tmp\""
		" && mv \"${STATE_FILE}.tmp\" \"${STATE_FILE}\"; INTEGRATION_SYNC_RESULT=transient; return 0"
	)
	result, _ = _run_gate({"sync": {"status": "active"}}, sync_body=body)
	assert "rc=0" in result.stdout
	assert "outcome=dispatch reason=transient_error http=502 boundary=validation-2-1" in result.stdout
	assert "raw-secretish-text" not in result.stdout + result.stderr


def test_active_run_skips_the_sync() -> None:
	result, state = _run_gate({"sync": {"status": "active"}}, active_rc=0)
	assert "rc=0" in result.stdout
	assert "outcome=skip reason=validation_run_active" in result.stdout
	assert "sync " not in result.stdout
	assert "boundary_forced" not in state.get("sync", {})


def test_caller_checked_active_runs_skips_the_probe() -> None:
	result, _ = _run_gate({"sync": {"status": "active"}}, active_checked="true", active_rc=0)
	assert "active " not in result.stdout
	assert f"sync {BRANCH} main force" in result.stdout


def test_revalidate_from_validation_failed_syncs_with_key_validation_1_1() -> None:
	state = {
		"status": "validating",
		"validation_cycle": 1,
		"validation_last_dispatch_cycle": 0,
		"validation_cycle_dispatch_count": 3,
		"sync": {"status": "active", "boundary_forced": ""},
	}
	result, final_state = _run_gate(state, cycle=1)
	assert "rc=0" in result.stdout
	assert f"sync {BRANCH} main force" in result.stdout
	assert "boundary=validation-1-1" in result.stdout
	assert final_state["sync"]["boundary_forced"] == "validation-1-1"


def test_unclean_state_synced_this_tick_holds_without_a_second_merge() -> None:
	result, _ = _run_gate(
		{"sync": {"status": "conflict", "last_conflict_fingerprint": "fp1"}},
		env_lines=("INTEGRATION_SYNC_ATTEMPTED_TRACKING=6790",),
	)
	assert "rc=1" in result.stdout
	assert "outcome=hold reason=conflict boundary=validation-2-1" in result.stdout
	assert "sync " not in result.stdout
	assert "active " not in result.stdout


def test_harness_resume_does_not_announce_after_a_terminal_sync_failure() -> None:
	body = _function_text("_validation_harness_hold_resume")
	guard = body.index("""if jq -e '.status == "failed"' "${STATE_FILE}" """)
	assert body.index('rm -f "${STATE_FILE}.vhh_bak"') < guard < body.index("validation-harness-resume:v1")


def test_terminal_sync_failure_returns_2() -> None:
	result, _ = _run_gate({"sync": {"status": "active"}}, sync_body="return 1")
	assert "rc=2" in result.stdout
	assert "outcome=failed reason=sync_failed" in result.stdout


def test_redispatch_number_comes_from_the_cycle_dispatch_count() -> None:
	result, _ = _run_gate(
		{"validation_last_dispatch_cycle": 3, "validation_cycle_dispatch_count": 2, "sync": {"status": "active"}},
		cycle=3,
	)
	assert "boundary=validation-3-3" in result.stdout


def test_dispatch_path_gates_on_the_sync_and_releases_the_key() -> None:
	body = _function_text("dispatch_validation_if_needed")
	phase_cap = body.index('if ! phase_cap_can_dispatch "ai:validating"')
	gate = body.index('_validation_dispatch_integration_sync "${validation_cycle}" "${integration_branch}" "${validation_sync_active_checked}"')
	redispatch_echo = body.index('echo "VALIDATION_DISPATCH_CAP outcome=${validation_cap_redispatch_outcome}')
	dispatch = body.index('if dispatch_validation_workflow "${validation_cycle}" ""; then')
	assert phase_cap < gate < redispatch_echo < dispatch
	assert "outcome=sync_conflict_hold" in body
	assert 'validation_sync_active_checked="true"' in body
	release = 'startswith("validation-")) then .sync.boundary_forced = "" else . end)'
	after_dispatch = body[dispatch:]
	assert after_dispatch.count(release) == 2
	# The second release sits on the failed-dispatch path, before `return 1`.
	success_end = after_dispatch.index('tg_notify "🧪 Validation dispatched')
	failure_tail = after_dispatch[success_end:]
	assert release in failure_tail
	assert failure_tail.index(release) < failure_tail.rindex("return 1")


def test_sync_reports_its_outcome_for_the_gate() -> None:
	body = _function_text("sync_default_into_integration_branch")
	for token in ("merged", "merged_deterministic", "transient", "conflict"):
		assert f'INTEGRATION_SYNC_RESULT="{token}"' in body
	assert 'INTEGRATION_SYNC_RESULT=""' in body


def test_per_project_reset_clears_the_cached_globals() -> None:
	line = next(
		ln for ln in _poller_text().splitlines()
		if ln.strip().startswith("unset PROJECT_COMPLETE WAVE_COMPLETE ANY_FAILED")
	)
	for name in ("INTEGRATION_BEHIND_BY_DEFAULT", "INTEGRATION_BEHIND_BY_DEFAULT_FOR", "INTEGRATION_SYNC_RESULT"):
		assert f" {name}" in line


def _run_ahead_helper(compare: dict, outvar: bool = True) -> subprocess.CompletedProcess:
	with tempfile.TemporaryDirectory() as td:
		fixture = Path(td) / "compare.json"
		fixture.write_text(json.dumps(compare), encoding="utf-8")
		call = (
			f'_integration_branch_ahead_of_default {BRANCH} main probe_ahead; echo "ahead=${{probe_ahead}}"'
			if outvar else f'v="$(_integration_branch_ahead_of_default {BRANCH} main)"; echo "ahead=${{v}}"'
		)
		script = "\n".join([
			"set -euo pipefail",
			"TRACKING_NUM=6790",
			"GITHUB_REPOSITORY=octo/example",
			"integration_branch_exists() { return 0; }",
			'gh_retry() { "$@"; }',
			f'_safe_gh_jq() {{ jq -r "$3" {str(fixture)!r}; }}',
			_function_text("_integration_branch_ahead_of_default"),
			_function_text("_integration_branch_ahead_of_default_emit"),
			"probe_ahead=''",
			call,
			'echo "behind=${INTEGRATION_BEHIND_BY_DEFAULT:-} for=${INTEGRATION_BEHIND_BY_DEFAULT_FOR:-}"',
		])
		return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)


def test_compare_behind_by_is_kept_from_the_same_call() -> None:
	result = _run_ahead_helper({"ahead_by": 4, "behind_by": 0, "commits": []})
	assert result.returncode == 0, result.stderr
	assert "ahead=4" in result.stdout
	assert f"behind=0 for=6790:{BRANCH}:main" in result.stdout
	result = _run_ahead_helper({"ahead_by": 4, "behind_by": 12, "commits": []})
	assert "behind=12" in result.stdout
	result = _run_ahead_helper({"ahead_by": 4, "commits": []})
	assert "behind= for=" in result.stdout


def test_legacy_echo_callers_still_get_ahead_by() -> None:
	result = _run_ahead_helper({"ahead_by": 7, "behind_by": 1, "commits": []}, outvar=False)
	assert result.returncode == 0, result.stderr
	assert "ahead=7" in result.stdout


def test_wave_gate_refresh_keeps_the_side_outputs() -> None:
	body = _function_text("refresh_validation_dispatch_wave_gate")
	assert '_integration_branch_ahead_of_default "${integration_branch}" "${default_branch}" rvdwg_ahead_by' in body
	assert 'ahead_by="$(_integration_branch_ahead_of_default' not in body


def _active_rc(runs: list[dict], tracking: str) -> str:
	with tempfile.TemporaryDirectory() as td:
		fixture = Path(td) / "runs.json"
		fixture.write_text(json.dumps({"workflow_runs": runs}), encoding="utf-8")
		empty = Path(td) / "empty.json"
		empty.write_text(json.dumps({"workflow_runs": []}), encoding="utf-8")
		script = "\n".join([
			"set -euo pipefail",
			"GITHUB_REPOSITORY=octo/example",
			"VALIDATE_WORKFLOW_NAME=validate.yml",
			f'_safe_gh_jq() {{ case "$1" in *internal-validate.yml*) cat {str(empty)!r};; *) cat {str(fixture)!r};; esac; }}',
			_function_text("has_active_validation_run"),
			f'rc=0; has_active_validation_run {tracking} || rc=$?; echo "rc=${{rc}}"',
		])
		result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
		assert result.returncode == 0, result.stderr
		return result.stdout.strip().splitlines()[-1]


def test_active_run_probe_filters_by_tracking_issue() -> None:
	foreign = {"id": 1, "status": "in_progress", "display_title": "AI Validate [tracking:9]"}
	ours = {"id": 2, "status": "queued", "display_title": "AI Validate [tracking:6790]"}
	unmarked = {"id": 3, "status": "in_progress", "display_title": "AI Validate"}
	longer = {"id": 4, "status": "in_progress", "display_title": "AI Validate [tracking:67901]"}
	assert _active_rc([foreign], "6790") == "rc=1"
	assert _active_rc([longer], "6790") == "rc=1"
	assert _active_rc([ours], "6790") == "rc=0"
	assert _active_rc([unmarked], "6790") == "rc=0"
	# No argument: repo-wide, as before.
	assert _active_rc([foreign], "") == "rc=0"
	# A full 5-run page of other projects' active runs cannot rule out an older
	# run of ours beyond the page: fail closed.
	full_page = [dict(foreign, id=10 + i) for i in range(5)]
	assert _active_rc(full_page, "6790") == "rc=0"
	full_inactive = [dict(foreign, id=20 + i, status="completed") for i in range(5)]
	assert _active_rc(full_inactive, "6790") == "rc=1"
