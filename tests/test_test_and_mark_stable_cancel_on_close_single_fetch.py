#!/usr/bin/env python3
"""Regression checks for the closed-PR cancel-on-close wait loop."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import textwrap
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test-and-mark-stable.yml"

sys.path.insert(0, str(Path(__file__).resolve().parent))

from review_autofix_step_scripts import expanded_test_and_mark_stable_text  # noqa: E402


def _read_workflow() -> str:
	return expanded_test_and_mark_stable_text()


def _slice_between(text: str, start_marker: str, end_marker: str) -> str:
	start = text.find(start_marker)
	assert start != -1, f"Missing marker: {start_marker}"
	end = text.find(end_marker, start)
	assert end != -1, f"Missing marker after {start_marker}: {end_marker}"
	return text[start:end]


def _closed_pr_existing_run_branch(wf: str) -> str:
	return _slice_between(
		wf,
		'PR #${PR_NUMBER} is already closed (head_sha=${PR_HEAD_SHA}); looking up the cancel-on-close run that fired for that closure.',
		'# PR is still open — exercise the close path end to end.',
	)


def _existing_run_wait_loop(branch: str) -> str:
	return _slice_between(
		branch,
		'while [ "${EXISTING_STATUS}" != "completed" ] && [ "$(date +%s)" -lt "${WAIT_DEADLINE}" ]; do',
		'if [ "${EXISTING_STATUS}" != "completed" ]; then',
	)


def _open_pr_close_branch(wf: str) -> str:
	return _slice_between(
		wf,
		"# PR is still open — exercise the close path end to end.",
		"# Per-phase soft-error analysis: cancel-on-pr-close",
	)


def _new_run_wait_loop(branch: str) -> str:
	return _slice_between(
		branch,
		'while [ "$(date +%s)" -lt "${DEADLINE}" ]; do',
		'if [ -z "${NEW_RUN_ID}" ]; then',
	)


def test_closed_pr_wait_loop_fetches_existing_run_once_per_iteration() -> None:
	wf = _read_workflow()
	loop = _existing_run_wait_loop(_closed_pr_existing_run_branch(wf))
	# Issue #10225: the read goes through phase7_gh_api_read (gh_api_retry
	# with a bounded rate-limit wait), still once per iteration.
	fetch_fragment = 'phase7_gh_api_read "repos/${TEST_REPO}/actions/runs/${EXISTING_RUN_ID}"'

	assert loop.count(fetch_fragment) == 1
	assert 'EXISTING_RUN_JSON=$(phase7_gh_api_read "repos/${TEST_REPO}/actions/runs/${EXISTING_RUN_ID}" 2>/dev/null) || EXISTING_RUN_JSON=""' in loop
	assert 'gh api "' not in loop
	assert "--jq '.status // \"\"'" not in loop
	assert "--jq '.conclusion // \"\"'" not in loop


def test_closed_pr_wait_loop_derives_status_and_conclusion_from_shared_payload() -> None:
	wf = _read_workflow()
	loop = _existing_run_wait_loop(_closed_pr_existing_run_branch(wf))
	fetch_stmt = 'EXISTING_RUN_JSON=$(phase7_gh_api_read "repos/${TEST_REPO}/actions/runs/${EXISTING_RUN_ID}" 2>/dev/null) || EXISTING_RUN_JSON=""'
	status_stmt = "EXISTING_STATUS=$(printf '%s' \"${EXISTING_RUN_JSON}\" | jq -r '.status // \"\"' 2>/dev/null || echo \"\")"
	conclusion_stmt = "EXISTING_CONCLUSION=$(printf '%s' \"${EXISTING_RUN_JSON}\" | jq -r '.conclusion // \"\"' 2>/dev/null || echo \"\")"

	assert fetch_stmt in loop
	assert status_stmt in loop
	assert conclusion_stmt in loop
	assert loop.index(fetch_stmt) < loop.index(status_stmt) < loop.index(conclusion_stmt)


def test_phase7_records_pre_close_mergeability_diagnostics() -> None:
	wf = _read_workflow()
	assert "--jq '{state, head_sha: .head.sha, closed_at, mergeable, mergeable_state}'" in wf
	assert 'echo "Pre-close PR diagnostics: mergeable=${PR_MERGEABLE}, mergeable_state=${PR_MERGEABLE_STATE}"' in wf


def test_phase7_accepts_event_or_scheduled_cleanup_runs() -> None:
	wf = _read_workflow()
	closed_branch = _closed_pr_existing_run_branch(wf)
	open_branch = _open_pr_close_branch(wf)
	for branch in (closed_branch, open_branch):
		assert '.event == "pull_request"' in branch
		assert '.event == "schedule"' in branch
		assert '.created_at >= $closed_at' in branch


def test_open_pr_wait_loop_fetches_workflow_list_once_and_fails_on_api_error() -> None:
	wf = _read_workflow()
	loop = _new_run_wait_loop(_open_pr_close_branch(wf))
	# The listing goes through phase7_list_cancel_runs, which retries a
	# transient error up to 3 times (run 36389883126) and still fails the
	# loop with lookup_failed after that.
	# 50 runs (#11499): the head_branch pin needs this PR's run on the page.
	fetch_fragment = "phase7_list_cancel_runs 50"
	assert loop.count(fetch_fragment) == 1
	assert "if ! phase7_list_cancel_runs 50; then" in loop
	assert "|| echo" not in loop
	assert 'echo "status=lookup_failed" >> "$GITHUB_OUTPUT"' in loop



def _no_run_branch(branch: str) -> str:
	return _slice_between(
		branch,
		'if [ -z "${NEW_RUN_ID}" ]; then',
		"exit 1",
	)


def test_open_pr_wait_loop_backoff_caps_at_30s_and_clamps_to_deadline() -> None:
	wf = _read_workflow()
	loop = _new_run_wait_loop(_open_pr_close_branch(wf))
	assert "PHASE7_POLL_SLEEP=3" in loop
	for value in ("1) PHASE7_POLL_SLEEP=10 ;;", "2) PHASE7_POLL_SLEEP=20 ;;", "*) PHASE7_POLL_SLEEP=30 ;;"):
		assert value in loop
	sleeps = re.findall(r"PHASE7_POLL_SLEEP=(\d+)", loop)
	assert sleeps and max(int(s) for s in sleeps) == 30
	assert re.search(r"\bsleep [0-9]", loop) is None
	remaining = 'PHASE7_POLL_REMAINING=$(( DEADLINE - $(date +%s) ))'
	brk = 'if [ "${PHASE7_POLL_REMAINING}" -le 0 ]; then'
	clamp = 'if [ "${PHASE7_POLL_SLEEP}" -ge "${PHASE7_POLL_REMAINING}" ]; then'
	# The clamped sleep ends one second before DEADLINE so one last
	# listing still runs inside the budget.
	assert 'PHASE7_POLL_SLEEP=$(( PHASE7_POLL_REMAINING - 1 ))' in loop
	# A clamp to 0 (one second left) ends the loop: the listing just made
	# is the last one, so it neither sleeps past DEADLINE nor lists again.
	floor = 'if [ "${PHASE7_POLL_SLEEP}" -lt 1 ]; then'
	assert floor in loop
	floor_body = loop[loop.index(floor):loop.index("fi", loop.index(floor))]
	assert "break" in floor_body
	assert re.search(r"PHASE7_POLL_SLEEP=1\b", loop) is None
	sleep_stmt = 'sleep "${PHASE7_POLL_SLEEP}"'
	assert loop.index(remaining) < loop.index(brk) < loop.index(clamp) < loop.index(floor) < loop.index(sleep_stmt)
	assert loop.count(sleep_stmt) == 1


def test_open_pr_no_run_diagnostic_precedes_error() -> None:
	wf = _read_workflow()
	open_branch = _open_pr_close_branch(wf)
	start = open_branch.index('if [ -z "${NEW_RUN_ID}" ]; then')
	tail = open_branch[start:]
	group = tail.index('echo "::group::Phase 7 no-run diagnostic"')
	endgroup = tail.index('echo "::endgroup::"')
	error = tail.index('echo "::error::internal-cancel-on-pr-close did not register a new run within timeout"')
	status = tail.index('echo "status=no_run" >> "$GITHUB_OUTPUT"')
	assert group < endgroup < error < status
	diag = tail[group:endgroup]
	for field in ("closed_at=", "pre_run_id=", "polls=", "elapsed_secs=", "pr=${PR_NUMBER}"):
		assert field in diag
	for field in ("id=", "event=", "status=", "conclusion=", "head_sha=", "created_at="):
		assert field in diag
	assert "[neutralised]" in diag
	assert '[[:cntrl:]]' in diag


def test_no_run_diagnostic_makes_no_second_listing() -> None:
	wf = _read_workflow()
	diag = _no_run_branch(_open_pr_close_branch(wf))
	assert "phase7_list_cancel_runs" not in diag
	assert "/runs?" not in diag
	assert "${CANDIDATE_RUNS_JSON:-}" in diag
	assert diag.count("phase7_gh_api_read") == 1
	assert "gh api " not in diag
	state_read = 'phase7_gh_api_read "repos/${TEST_REPO}/actions/workflows/internal-cancel-on-pr-close.yml" --jq \'.state // ""\''
	assert state_read in diag
	assert diag.index("# \u00a715: the runs listing above carries no workflow state") < diag.index(state_read)
	assert 'PHASE7_CANCEL_WORKFLOW_STATE="unknown"' in diag
	assert "${{" not in diag



def _deadline_helpers(wf: str) -> str:
	"""The Phase 7 deadline helpers (#9794) both wait loops call."""
	return textwrap.dedent(
		"          "
		+ _slice_between(wf, "# ── Phase 7 wait deadline helpers", "# ── end Phase 7 wait deadline helpers ──")
	)


def _wait_loop_and_no_run_block(wf: str) -> str:
	"""The real wait loop plus the no-run diagnostic, dedented to plain bash."""
	branch = _open_pr_close_branch(wf)
	block = _slice_between(
		branch,
		"DEADLINE=$(( $(date +%s) + (PHASE7_WAIT_BUDGET_MINUTES * 60) ))",
		'if [ "${NEW_CONCLUSION}" != "success" ]; then',
	)
	return textwrap.dedent("          " + block)


def _run_phase7_wait(tmp: str, runs_json: str, state_reply: str | None) -> tuple[subprocess.CompletedProcess, list, str]:
	"""Run the extracted Phase 7 wait loop with a fake clock.

	date +%s reads a clock file, sleep advances it and records the
	duration, phase7_list_cancel_runs returns ``runs_json`` (never a new
	run), and gh answers the workflow-state read with ``state_reply`` or
	fails when it is None.
	"""
	clock = os.path.join(tmp, "clock")
	sleeps = os.path.join(tmp, "sleeps")
	output = os.path.join(tmp, "github_output")
	runs_file = os.path.join(tmp, "runs.json")
	with open(clock, "w", encoding="utf-8") as fh:
		fh.write("1000\n")
	for path in (sleeps, output):
		open(path, "w", encoding="utf-8").close()
	with open(runs_file, "w", encoding="utf-8") as fh:
		fh.write(runs_json)
	prelude = "\n".join(
		[
			"set -euo pipefail",
			'date() { if [ "${1:-}" = "+%s" ]; then cat "$CLOCK"; else command date "$@"; fi; }',
			'sleep() { echo "$1" >> "$SLEEPS"; echo $(( $(cat "$CLOCK") + $1 )) > "$CLOCK"; }',
			'phase7_list_cancel_runs() { PHASE7_CANCEL_RUNS_JSON="$(cat "$RUNS_FILE")"; return 0; }',
			'gh() { if [ -n "${STATE_REPLY+x}" ]; then printf \'%s\\n\' "$STATE_REPLY"; return 0; fi; return 1; }',
			'phase7_gh_api_read() { gh api "$@"; }',
			"PR_NUMBER=42",
			"PR_CLOSED_AT=2026-10-20T00:00:00Z",
			"PRE_RUN_ID=100",
			"TEST_REPO=o/r",
			'PHASE7_RUN_STARTED_AT=""',
			_deadline_helpers(_read_workflow()),
			"",
		]
	)
	env = dict(
		os.environ,
		CLOCK=clock,
		SLEEPS=sleeps,
		RUNS_FILE=runs_file,
		GITHUB_OUTPUT=output,
		PHASE7_WAIT_BUDGET_MINUTES="1",
	)
	env.pop("STATE_REPLY", None)
	if state_reply is not None:
		env["STATE_REPLY"] = state_reply
	proc = subprocess.run(
		["bash", "-c", prelude + _wait_loop_and_no_run_block(_read_workflow())],
		env=env,
		capture_output=True,
		text=True,
		check=False,
	)
	with open(sleeps, encoding="utf-8") as fh:
		sleep_values = [int(v) for v in fh.read().split()]
	with open(output, encoding="utf-8") as fh:
		github_output = fh.read()
	return proc, sleep_values, github_output


def test_open_pr_wait_loop_backoff_runs_as_specified() -> None:
	"""Executes the loop: 3 s polls for the first 30 s, then 10 s, then a
	20 s wait clamped to end one second before DEADLINE, then a final
	listing and a stop instead of a zero-second sleep."""
	runs = json.dumps({"workflow_runs": [{"id": 90, "event": "pull_request", "status": "completed"}]})
	with tempfile.TemporaryDirectory() as tmp:
		proc, sleeps, github_output = _run_phase7_wait(tmp, runs, "active")
	assert proc.returncode == 1, proc.stderr
	assert sleeps == [3] * 10 + [10, 19], sleeps
	assert sum(sleeps) < 60
	assert "polls=13 elapsed_secs=59" in proc.stdout
	assert "status=no_run" in github_output


def test_open_pr_no_run_diagnostic_runs_and_neutralises_run_fields() -> None:
	hostile = {
		"workflow_runs": [
			{
				"id": 99,
				"event": "::error::x\nfoo",
				"status": "completed",
				"conclusion": "success",
				"head_sha": "::set-output name=a::b",
				"created_at": "2026-10-19T23:59:00Z",
			}
		]
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, _sleeps, github_output = _run_phase7_wait(tmp, json.dumps(hostile), None)
	assert proc.returncode == 1, proc.stderr
	lines = proc.stdout.splitlines()
	assert lines[0] == "::group::Phase 7 no-run diagnostic"
	assert "  workflow_state=unknown" in lines
	assert lines[-2:] == [
		"::endgroup::",
		"::error::internal-cancel-on-pr-close did not register a new run within timeout",
	]
	run_lines = [line for line in lines if line.startswith("  run id=")]
	assert len(run_lines) == 1
	assert "event=[neutralised]::error::x foo" in run_lines[0]
	assert "head_sha=[neutralised]::set-output" in run_lines[0]
	# Only the group, endgroup and error lines may start a workflow command.
	commands = [line for line in lines if line.startswith(("::", "##["))]
	assert commands == [lines[0], lines[-2], lines[-1]]
	assert "status=no_run" in github_output


def test_open_pr_no_run_diagnostic_reports_an_empty_listing() -> None:
	# gh api only succeeds with valid JSON, so an empty listing is the
	# reachable "nothing to show" case for the loop above.
	with tempfile.TemporaryDirectory() as tmp:
		proc, _sleeps, _out = _run_phase7_wait(tmp, json.dumps({"workflow_runs": []}), "disabled_manually")
	assert proc.returncode == 1, proc.stderr
	lines = proc.stdout.splitlines()
	assert "  runs: none" in lines, (proc.stdout, proc.stderr)
	assert "  workflow_state=disabled_manually" in lines


# The cleanup dispatch-review cancel cases (#9418) live in
# tests/test_test_and_mark_stable_cleanup_cancels_dispatch_review.py and are
# collected here, since CI already runs this file and ci.yml was outside that
# issue's file grant. A name clash would hide a test, so it fails loudly.
def _collect_cleanup_dispatch_review_cancel_cases() -> None:
	import importlib.util

	spec = importlib.util.spec_from_file_location(
		"cleanup_dispatch_review_cancel_cases",
		Path(__file__).resolve().parent / "test_test_and_mark_stable_cleanup_cancels_dispatch_review.py",
	)
	assert spec is not None and spec.loader is not None
	cases = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(cases)
	collected = 0
	for case_name in dir(cases):
		if case_name.startswith("test_") and callable(getattr(cases, case_name)):
			assert case_name not in globals(), case_name
			globals()[case_name] = getattr(cases, case_name)
			collected += 1
	assert collected, "no cleanup dispatch-review cancel cases collected"


_collect_cleanup_dispatch_review_cancel_cases()


# The dispatch-watch timeout cancel cases (#9532) live in
# tests/test_test_and_mark_stable_dispatch_watch_timeout_cancel.py and are
# collected here for the same reason as the #9418 cases above.
def _collect_dispatch_watch_timeout_cancel_cases() -> None:
	import importlib.util

	spec = importlib.util.spec_from_file_location(
		"dispatch_watch_timeout_cancel_cases",
		Path(__file__).resolve().parent / "test_test_and_mark_stable_dispatch_watch_timeout_cancel.py",
	)
	assert spec is not None and spec.loader is not None
	cases = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(cases)
	collected = 0
	for case_name in dir(cases):
		if case_name.startswith("test_") and callable(getattr(cases, case_name)):
			assert case_name not in globals(), case_name
			globals()[case_name] = getattr(cases, case_name)
			collected += 1
	assert collected, "no dispatch-watch timeout cancel cases collected"


_collect_dispatch_watch_timeout_cancel_cases()


def main() -> int:
	tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
	for test in tests:
		test()
	print(f"{len(tests)} passed")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
