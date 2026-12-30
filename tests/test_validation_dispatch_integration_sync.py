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
from datetime import datetime, timezone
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
			f'has_active_validation_run() {{ echo "active $*" >> {str(calls)!r}; return {active_rc}; }}',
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


def test_active_run_probe_gets_the_last_dispatch_time() -> None:
	result, _ = _run_gate({"validation_last_dispatch_ts": 1798280000, "sync": {"status": "active"}})
	assert "active 6790 1798280000" in result.stdout


def test_conflict_result_holds_even_when_the_heal_cleaned_the_state() -> None:
	result, _ = _run_gate({"sync": {"status": "active"}}, sync_body="INTEGRATION_SYNC_RESULT=conflict; return 0")
	assert "rc=1" in result.stdout
	assert "outcome=hold reason=conflict boundary=validation-2-1" in result.stdout
	assert "outcome=synced" not in result.stdout


def test_caller_checked_active_runs_skips_the_probe() -> None:
	result, _ = _run_gate({"sync": {"status": "active"}}, active_checked="true", active_rc=0)
	assert "active " not in result.stdout
	assert f"sync {BRANCH} main force" in result.stdout


def _revalidate_reset_filter() -> str:
	"""The real jq reset the /revalidate block applies before it dispatches."""
	match = re.search(
		r"/revalidate requested for project .*?Resetting validation state\.\"\n\s*jq \\\n\s*'(.*?)' \\\n",
		_poller_text(),
		re.S,
	)
	assert match, "/revalidate reset filter"
	return match.group(1)


def test_revalidate_block_dispatches_through_the_gate_after_its_reset() -> None:
	text = _poller_text()
	start = text.index("/revalidate requested for project")
	reset = text.index(".validation_last_dispatch_cycle = 0", start)
	dispatch = text.index("if ! dispatch_validation_if_needed 1; then", start)
	assert start < reset < dispatch
	assert "_validation_dispatch_integration_sync" in _function_text("dispatch_validation_if_needed")


def test_revalidate_from_validation_failed_syncs_with_key_validation_1_1() -> None:
	failed = {
		"status": "failed",
		"validation_cycle": 4,
		"validation_last_dispatch_cycle": 4,
		"validation_cycle_dispatch_count": 3,
		"validation_failure_reason": "tests failed",
		"sync": {"status": "active", "boundary_forced": ""},
	}
	reset = subprocess.run(
		["jq", "-c", _revalidate_reset_filter()],
		input=json.dumps(failed), capture_output=True, text=True, timeout=30,
	)
	assert reset.returncode == 0, reset.stderr
	state = json.loads(reset.stdout)
	assert state["status"] == "validating" and state["validation_cycle"] == 1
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
	hold = body.index('echo "VALIDATION_DISPATCH_CAP outcome=sync_conflict_hold')
	# The hold branch releases a validation-* key a conflicting forced sync stored.
	assert 'startswith("validation-")) then .sync.boundary_forced = "" else . end)' in body[hold:redispatch_echo]
	assert "outcome=sync_conflict_hold" in body
	# The stale re-dispatch branch's one-argument, fail-open
	# has_active_validation_run check must not stand in for the gate's
	# two-argument, fail-closed probe.
	assert 'validation_sync_active_checked="true"' not in body
	assert 'local validation_sync_active_checked="false"' in body
	release = 'startswith("validation-")) then .sync.boundary_forced = "" else . end)'
	after_dispatch = body[dispatch:]
	assert after_dispatch.count(release) == 2
	# The second release sits on the failed-dispatch path, before `return 1`.
	success_end = after_dispatch.index('tg_notify "🧪 Validation dispatched')
	failure_tail = after_dispatch[success_end:]
	assert release in failure_tail
	assert failure_tail.index(release) < failure_tail.rindex("return 1")


def _run_post_gate_head(sync_result: str, *, stale_result: str = "", caller_hint: str = "", echo_var: str = "vdh_current_sha") -> str:
	"""Run the real gate-to-dispatch fragment of dispatch_validation_if_needed."""
	body = _function_text("dispatch_validation_if_needed")
	start = body.index("  validation_sync_rc=0\n")
	end = body.index("  # Dispatch the default branch's validation wrapper")
	old, new = "a" * 40, "b" * 40
	with tempfile.TemporaryDirectory() as td:
		state_file = Path(td) / "state.json"
		state_file.write_text(json.dumps({"sync": {"status": "active"}}), encoding="utf-8")
		script = "\n".join([
			"set -euo pipefail",
			f"STATE_FILE={str(state_file)!r}",
			"TRACKING_NUM=6790",
			f"INTEGRATION_SYNC_RESULT={stale_result!r}",
			f"VALIDATION_HEAD_BINDING_DISPATCH_HINT={caller_hint!r}",
			f'_VALIDATION_DISPATCH_HEAD_MEMO_KEY="6790|{BRANCH}"; _VALIDATION_DISPATCH_HEAD_MEMO_SHA={old!r}',
			f"_branch_head_sha() {{ echo {new!r}; }}",
			f"_validation_dispatch_integration_sync() {{ INTEGRATION_SYNC_RESULT={sync_result!r}; return 0; }}",
			_function_text("validation_dispatch_integration_head"),
			"frag() {",
			"local validation_cycle=2 validation_sync_active_checked=false validation_cap_redispatch_fields=''",
			f"local integration_branch={BRANCH!r} vdh_read_done=true vdh_current_sha={old!r}",
			body[start:end],
			f'echo "head=${{{echo_var}}}"',
			"}",
			"frag",
		])
		result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
	assert result.returncode == 0, result.stderr
	return result.stdout.strip().splitlines()[-1]


def test_merging_gate_stores_the_post_merge_head() -> None:
	# The head read before the gate (or the /revalidate memo seed) is the
	# pre-merge head; after the gate's own merge the stored head must be the
	# head validate.yml tests, or the next tick spends a spurious head reset.
	assert _run_post_gate_head("merged") == "head=" + "b" * 40
	assert _run_post_gate_head("merged_deterministic") == "head=" + "b" * 40
	# No merge by the gate: the earlier read stands, even when this tick's
	# per-tick sync left a merged result behind.
	assert _run_post_gate_head("") == "head=" + "a" * 40
	assert _run_post_gate_head("", stale_result="merged") == "head=" + "a" * 40


def test_merging_gate_drops_the_callers_pre_merge_head_hint() -> None:
	# The moved-head re-dispatch passes the head it read before the gate's own
	# merge. The run tests the merged head, so its pass must be bound to that
	# one, or every pass is discarded as "head moved" while main keeps moving.
	hint = "VALIDATION_HEAD_BINDING_DISPATCH_HINT"
	for merged in ("merged", "merged_deterministic"):
		assert _run_post_gate_head(merged, caller_hint="a" * 40, echo_var=hint) == "head=" + "b" * 40
	# No merge by the gate: the caller's fresher read is kept.
	assert _run_post_gate_head("", caller_hint="c" * 40, echo_var=hint) == "head=" + "c" * 40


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
	for name in (
		"INTEGRATION_BEHIND_BY_DEFAULT",
		"INTEGRATION_BEHIND_BY_DEFAULT_FOR",
		"INTEGRATION_SYNC_RESULT",
		"VALIDATION_DISPATCH_SYNC_FAILED_FOR",
	):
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


def _active_rc(
	runs: list[dict] | None,
	tracking: str,
	last_ts: str = "",
	fallback_readable: bool = True,
	zq_cutoff: int | None = None,
) -> str:
	"""runs=None makes the primary listing unreadable (as a 404 or 403 does)."""
	with tempfile.TemporaryDirectory() as td:
		fixture = Path(td) / "runs.json"
		fixture.write_text("" if runs is None else json.dumps({"workflow_runs": runs}), encoding="utf-8")
		empty = Path(td) / "empty.json"
		empty.write_text(json.dumps({"workflow_runs": []}) if fallback_readable else "", encoding="utf-8")
		script = "\n".join([
			"set -euo pipefail",
			"GITHUB_REPOSITORY=octo/example",
			"VALIDATE_WORKFLOW_NAME=validate.yml",
			f'_safe_gh_jq() {{ case "$1" in *internal-validate.yml*) cat {str(empty)!r};; *) cat {str(fixture)!r};; esac; }}',
			*((f"zombie_queued_cutoff_epoch() {{ printf '%s' {zq_cutoff}; }}",) if zq_cutoff is not None else ()),
			# Issue #11711: the probe reads the tick-memoized listing helper.
			_function_text("validation_runs_listing_cached"),
			_function_text("has_active_validation_run"),
			f'rc=0; has_active_validation_run "{tracking}" "{last_ts}" || rc=$?; echo "rc=${{rc}}"',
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



def _iso(epoch: int) -> str:
	return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# Issue #11711: the shared listing reads 100 runs per page (and the active runs
# of a full page), so a full page is 100 runs.
FULL_PAGE = 100


def test_active_run_probe_full_page_fails_closed_only_when_our_run_may_be_past_it() -> None:
	last_ts = 1798280000
	foreign = {"status": "in_progress", "display_title": "AI Validate [tracking:9]"}
	done = {"status": "completed", "display_title": "AI Validate [tracking:9]"}
	# One foreign active run among completed runs older than our dispatch: our
	# run is on the page and not active, so the merge may go on.
	older = [dict(done, id=10 + i, created_at=_iso(last_ts - 3600 - i)) for i in range(FULL_PAGE - 1)]
	mixed = [dict(foreign, id=1, created_at=_iso(last_ts + 60))] + older
	assert _active_rc(mixed, "6790", str(last_ts)) == "rc=1"
	# A full page of runs all newer than our dispatch: ours may be past the
	# page and still running, completed or not, so fail closed.
	newer = [dict(done, id=500 + i, created_at=_iso(last_ts + 60 + i)) for i in range(FULL_PAGE)]
	assert _active_rc(newer, "6790", str(last_ts)) == "rc=0"
	# No recorded dispatch: no run of ours can be past the page.
	assert _active_rc(newer, "6790", "") == "rc=1"
	# A short page holds every run, ours included.
	assert _active_rc(newer[:5], "6790", str(last_ts)) == "rc=1"


def test_active_run_probe_full_page_ignores_a_dispatch_too_old_to_be_running() -> None:
	# /revalidate keeps the old validation_last_dispatch_ts. A run from a
	# dispatch older than the wedged-queued cutoff less the 6 h job limit
	# cannot be active, so a full page of newer runs of other projects does not hold the merge.
	last_ts = 1798280000
	done = {"status": "completed", "display_title": "AI Validate [tracking:9]"}
	newer = [dict(done, id=500 + i, created_at=_iso(last_ts + 86400 + i)) for i in range(FULL_PAGE)]
	old_cutoff = last_ts + 600 + 21600 + 1
	assert _active_rc(newer, "6790", str(last_ts), zq_cutoff=old_cutoff) == "rc=1"
	# A dispatch recent enough to still be running keeps failing closed.
	assert _active_rc(newer, "6790", str(last_ts), zq_cutoff=last_ts + 3600) == "rc=0"
	# Wedged-queued filter disabled: a queued run never ages out, stay closed.
	assert _active_rc(newer, "6790", str(last_ts), zq_cutoff=0) == "rc=0"


def test_active_run_probe_fails_closed_on_unreadable_listings() -> None:
	# Both listings unreadable: fail closed for the merge gate only.
	assert _active_rc(None, "6790", fallback_readable=False) == "rc=0"
	assert _active_rc(None, "", fallback_readable=False) == "rc=1"
	# The primary 404s but the fallback reads: no run, as before.
	assert _active_rc(None, "6790") == "rc=1"


# Issue #12620: hold the validation dispatch while the final PR still changes.
FINAL_PR = 7300


def _final_pr(**over: object) -> dict:
	pr = {"state": "open", "head": {"ref": BRANCH}, "mergeable": True, "mergeable_state": "clean"}
	pr.update(over)
	return pr


def _review_run(**over: object) -> dict:
	run = {
		"id": 9, "status": "in_progress", "path": ".github/workflows/review_autofix.yml",
		"head_branch": BRANCH, "created_at": _iso(int(datetime.now(timezone.utc).timestamp()) - 60),
	}
	run.update(over)
	return run


def _run_freeze(
	state: dict,
	*,
	pr: dict | None = None,
	runs: list[dict] | None = None,
	cycle: int = 2,
	env_lines: tuple[str, ...] = (),
	zq_cutoff: int = 0,
) -> tuple[subprocess.CompletedProcess, dict, str]:
	"""Run the real validation_head_freeze_poller_hold against stubbed reads."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		state_file = tmp / "state.json"
		state_file.write_text(json.dumps(state), encoding="utf-8")
		pr_file = tmp / "pr.json"
		pr_file.write_text(json.dumps(_final_pr() if pr is None else pr), encoding="utf-8")
		runs_file = tmp / "runs.json"
		runs_file.write_text(json.dumps({"workflow_runs": runs or []}), encoding="utf-8")
		calls = tmp / "calls"
		script = "\n".join([
			"set -euo pipefail",
			f"STATE_FILE={str(state_file)!r}",
			*env_lines,
			f'_fetch_pr_json() {{ echo "pr $1" >> {str(calls)!r}; cat {str(pr_file)!r}; }}',
			f'_load_actions_runs_cached() {{ echo "runs" >> {str(calls)!r}; cat {str(runs_file)!r}; }}',
			f'post_state_comment() {{ echo "post" >> {str(calls)!r}; }}',
			f"zombie_queued_cutoff_epoch() {{ printf '%s' {zq_cutoff}; }}",
			"zombie_queued_jq_def() { printf '%s' 'def is_wedged_queued($cutoff): ($cutoff > 0 and .status == \"queued\" and ((.created_at | fromdateiso8601) < $cutoff));'; }",
			_function_text("validation_head_freeze_poller_hold"),
			f'rc=0; validation_head_freeze_poller_hold 6790 {BRANCH} {cycle} || rc=$?',
			'echo "rc=${rc}"',
		])
		result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
		final_state = json.loads(state_file.read_text(encoding="utf-8"))
		call_log = calls.read_text(encoding="utf-8") if calls.exists() else ""
	assert result.returncode == 0, result.stderr
	return result, final_state, call_log


def _freeze_line(result: subprocess.CompletedProcess) -> str:
	lines = [ln for ln in result.stdout.splitlines() if ln.startswith("VALIDATION_HEAD_FREEZE ")]
	assert len(lines) == 1, result.stdout
	return lines[0]


def test_head_freeze_hands_a_conflicting_final_pr_to_the_sync_gate() -> None:
	# The sync gate after the hold finds the conflict, holds the dispatch and
	# heals it in the same tick; holding here would delay the heal 90 minutes.
	result, state, calls = _run_freeze({"final_merge_pr": FINAL_PR}, pr=_final_pr(mergeable=False, mergeable_state="dirty"))
	assert "rc=1" in result.stdout
	assert _freeze_line(result) == "VALIDATION_HEAD_FREEZE side=poller tracking=6790 outcome=proceed reason=pr_conflict_sync"
	assert "validation_head_freeze_since_ts" not in state
	assert f"pr {FINAL_PR}" in calls and "runs" in calls and "post" not in calls
	# A live review (whose resolver works on the conflict) still holds.
	result, state, calls = _run_freeze({"final_merge_pr": FINAL_PR}, pr=_final_pr(mergeable_state="dirty"), runs=[_review_run()])
	assert "rc=0" in result.stdout
	assert _freeze_line(result) == "VALIDATION_HEAD_FREEZE side=poller tracking=6790 outcome=hold reason=review_running"
	assert isinstance(state["validation_head_freeze_since_ts"], int)
	assert state["validation_head_freeze_cycle"] == 2
	assert "post" in calls


def test_head_freeze_holds_while_a_review_run_is_live() -> None:
	for run in (
		_review_run(),
		_review_run(head_branch="main", pull_requests=[{"number": FINAL_PR}], status="queued"),
		_review_run(head_branch="main", display_title=f"AI Review [pr:{FINAL_PR}]", path="internal-review.yml"),
	):
		result, _, _ = _run_freeze({"final_merge_pr": FINAL_PR}, runs=[run])
		assert "rc=0" in result.stdout, run
		assert _freeze_line(result).endswith("outcome=hold reason=review_running")


def test_head_freeze_ignores_other_runs_and_wedged_queued_reviews() -> None:
	now = int(datetime.now(timezone.utc).timestamp())
	others = [
		_review_run(status="completed"),
		_review_run(path=".github/workflows/ai-validate.yml"),
		_review_run(head_branch="orchestrator/project-1"),
		_review_run(head_branch="main", pull_requests=[{"number": FINAL_PR + 1}]),
	]
	result, state, _ = _run_freeze({"final_merge_pr": FINAL_PR}, runs=others)
	assert "rc=1" in result.stdout
	assert _freeze_line(result).endswith("outcome=proceed reason=quiet")
	assert "validation_head_freeze_since_ts" not in state
	wedged = _review_run(status="queued", created_at=_iso(now - 90000))
	result, _, _ = _run_freeze({"final_merge_pr": FINAL_PR}, runs=[wedged], zq_cutoff=now - 86400)
	assert _freeze_line(result).endswith("outcome=proceed reason=quiet")


def test_head_freeze_proceeds_after_90_minutes_of_holding() -> None:
	now = int(datetime.now(timezone.utc).timestamp())
	state = {"final_merge_pr": FINAL_PR, "validation_head_freeze_since_ts": now - 5401, "validation_head_freeze_cycle": 2}
	result, final_state, calls = _run_freeze(state, runs=[_review_run()])
	assert "rc=1" in result.stdout
	assert _freeze_line(result).endswith("outcome=proceed reason=hold_expired")
	# The record is kept (cleared only by a successful dispatch), no re-post.
	assert final_state["validation_head_freeze_since_ts"] == now - 5401
	assert "post" not in calls
	# Still inside the bound: keep holding without rewriting the record.
	state["validation_head_freeze_since_ts"] = now - 600
	result, final_state, calls = _run_freeze(state, runs=[_review_run()])
	assert "rc=0" in result.stdout
	assert final_state["validation_head_freeze_since_ts"] == now - 600
	assert "post" not in calls


def test_head_freeze_new_cycle_restarts_the_clock() -> None:
	now = int(datetime.now(timezone.utc).timestamp())
	state = {"final_merge_pr": FINAL_PR, "validation_head_freeze_since_ts": now - 9000, "validation_head_freeze_cycle": 1}
	result, final_state, _ = _run_freeze(state, runs=[_review_run()], cycle=2)
	assert "rc=0" in result.stdout
	assert final_state["validation_head_freeze_cycle"] == 2
	assert final_state["validation_head_freeze_since_ts"] >= now


def test_head_freeze_switch_false_proceeds_without_reads() -> None:
	result, _, calls = _run_freeze(
		{"final_merge_pr": FINAL_PR}, pr=_final_pr(mergeable=False), env_lines=("VALIDATION_HEAD_FREEZE_ENABLED=false",),
	)
	assert "rc=1" in result.stdout
	assert _freeze_line(result).endswith("outcome=proceed reason=disabled")
	assert calls == ""


def test_head_freeze_fails_open_on_unreadable_or_unrelated_prs() -> None:
	result, _, calls = _run_freeze({})
	assert _freeze_line(result).endswith("outcome=proceed reason=no_final_pr") and calls == ""
	result, _, _ = _run_freeze({"final_merge_pr": FINAL_PR}, pr={})
	assert "rc=1" in result.stdout and _freeze_line(result).endswith("reason=pr_unreadable")
	result, _, _ = _run_freeze({"final_merge_pr": FINAL_PR}, pr=_final_pr(state="closed", mergeable=False))
	assert _freeze_line(result).endswith("reason=final_pr_not_open")
	result, _, _ = _run_freeze({"final_merge_pr": FINAL_PR}, pr=_final_pr(head={"ref": "feature"}, mergeable=False))
	assert _freeze_line(result).endswith("reason=final_pr_mismatch")
	# An unknown mergeable value is not a conflict.
	result, _, _ = _run_freeze({"final_merge_pr": FINAL_PR}, pr=_final_pr(mergeable=None, mergeable_state="unknown"))
	assert _freeze_line(result).endswith("reason=quiet")


def test_head_freeze_hold_leaves_the_dispatch_counts_unchanged() -> None:
	state = {
		"final_merge_pr": FINAL_PR, "validation_cycle_dispatch_count": 2,
		"validation_cycle_head_reset_count": 1, "validation_runner_lost_count": 1,
	}
	result, final_state, _ = _run_freeze(state, runs=[_review_run()])
	assert "rc=0" in result.stdout
	for key in ("validation_cycle_dispatch_count", "validation_cycle_head_reset_count", "validation_runner_lost_count"):
		assert final_state[key] == state[key]


def test_dispatch_path_holds_on_the_head_freeze_before_the_sync() -> None:
	body = _function_text("dispatch_validation_if_needed")
	phase_cap = body.index('if ! phase_cap_can_dispatch "ai:validating"')
	freeze = body.index('validation_head_freeze_poller_hold "${TRACKING_NUM:-}" "${integration_branch}" "${validation_cycle}"')
	sync = body.index('_validation_dispatch_integration_sync "${validation_cycle}"')
	dispatch = body.index('if dispatch_validation_workflow "${validation_cycle}" ""; then')
	assert phase_cap < freeze < sync < dispatch
	assert "declare -F validation_head_freeze_poller_hold" in body[phase_cap:freeze]
	hold = body[freeze:sync]
	assert 'echo "VALIDATION_DISPATCH_CAP outcome=head_freeze_hold ${validation_cap_redispatch_fields}"' in hold
	assert "validation_cycle_dispatch_count" not in hold
	# The successful dispatch write clears the hold record.
	success = body[dispatch:body.index("post_state_comment || true", dispatch)]
	assert "del(.validation_head_freeze_since_ts, .validation_head_freeze_cycle)" in success
