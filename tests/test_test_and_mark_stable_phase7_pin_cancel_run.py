#!/usr/bin/env python3
"""Phase 7 waits on the cancel run of its own PR's close.

Test & Mark Stable run 50297419672 closed PR #11494 and then followed the
newest pull_request run of internal-cancel-on-pr-close, which belonged to
other PRs closing at the same time. It switched candidates four times and
kept the budget clock that an earlier candidate had started, so it timed
out 19 s after the run it was watching left the queue. The open-PR wait
now only accepts pull_request runs whose head_branch is the PR branch, and
a change of candidate resets the budget clock.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_test_and_mark_stable_phase7_queue_wait import (  # noqa: E402
	HELPERS_END,
	HELPERS_START,
	OPEN_CONCLUSION_CHECK,
	OPEN_WAIT_START,
	START,
	_dedented,
	_phase7_script,
	_slice_between,
)

BRANCH = "ai/issue-7"


def _run(runs_by_time: list[tuple[int, list[dict]]], budget_minutes: str = "1") -> tuple[subprocess.CompletedProcess, str]:
	script = _phase7_script()
	helpers = _dedented(_slice_between(script, HELPERS_START, HELPERS_END))
	branch_part = script[script.index("# PR is still open — exercise the close path end to end."):]
	body = _dedented(_slice_between(branch_part, OPEN_WAIT_START, OPEN_CONCLUSION_CHECK))
	with tempfile.TemporaryDirectory() as tmp:
		clock = os.path.join(tmp, "clock")
		output = os.path.join(tmp, "github_output")
		plan_dir = os.path.join(tmp, "plan")
		os.mkdir(plan_dir)
		with open(clock, "w", encoding="utf-8") as fh:
			fh.write(f"{START}\n")
		open(output, "w", encoding="utf-8").close()
		for t, runs in runs_by_time:
			with open(os.path.join(plan_dir, str(t)), "w", encoding="utf-8") as fh:
				json.dump({"workflow_runs": runs}, fh)
		prelude = "\n".join(
			[
				"set -euo pipefail",
				'date() { if [ "${1:-}" = "+%s" ]; then cat "$CLOCK"; else command date "$@"; fi; }',
				'sleep() { echo $(( $(cat "$CLOCK") + $1 )) > "$CLOCK"; }',
				# The listing in force is the latest plan file at or before now,
				# cut to the requested page size (newest first, as the API lists).
				'phase7_list_cancel_runs() { local now f best=""; now=$(cat "$CLOCK"); for f in $(ls "$PLAN_DIR" | sort -n); do [ "$now" -ge "$f" ] && best="$f"; done; PHASE7_CANCEL_RUNS_JSON=$(jq -c --argjson n "$1" \'.workflow_runs |= .[:$n]\' "$PLAN_DIR/$best"); return 0; }',
				"PR_NUMBER=42",
				f"BRANCH={BRANCH}",
				"PR_CLOSED_AT=2026-10-20T00:00:00Z",
				"PRE_RUN_ID=100",
				"TEST_REPO=o/r",
				'PHASE7_RUN_STARTED_AT=""',
				helpers,
				"",
			]
		)
		env = dict(os.environ, CLOCK=clock, PLAN_DIR=plan_dir, GITHUB_OUTPUT=output, PHASE7_WAIT_BUDGET_MINUTES=budget_minutes)
		for name in ("PHASE7_QUEUE_WAIT_CAP_MINUTES", "E2E_JOB_STARTED_EPOCH", "E2E_JOB_TIMEOUT_MINUTES", "E2E_FINALIZATION_RESERVE_MINUTES"):
			env.pop(name, None)
		proc = subprocess.run(
			["bash", "-c", prelude + body + '\necho "REACHED_CONCLUSION_CHECK run=${NEW_RUN_ID} conclusion=${NEW_CONCLUSION}"\n'],
			env=env,
			capture_output=True,
			text=True,
			check=False,
			timeout=120,
		)
		with open(output, encoding="utf-8") as fh:
			github_output = fh.read()
	return proc, github_output


def _run_json(run_id: int, head_branch: str, status: str, conclusion: str | None = None, event: str = "pull_request") -> dict:
	return {
		"id": run_id,
		"event": event,
		"head_branch": head_branch,
		"status": status,
		"conclusion": conclusion,
		"created_at": f"2026-10-20T00:{run_id % 60:02d}:00Z",
	}


def test_other_prs_runs_are_ignored() -> None:
	# Our run (201) sits queued while a newer run for another PR (205)
	# finishes. The wait must not report run 205; it waits for 201.
	ours_q = _run_json(201, BRANCH, "queued")
	other_done = _run_json(205, "ai/issue-99", "completed", "success")
	ours_done = _run_json(201, BRANCH, "completed", "success")
	proc, out = _run([
		(START, [ours_q]),
		(START + 60, [other_done, ours_q]),
		(START + 400, [other_done, ours_done]),
	])
	assert proc.returncode == 0, (proc.stdout, proc.stderr)
	assert "REACHED_CONCLUSION_CHECK run=201 conclusion=success" in proc.stdout, proc.stdout
	assert "#205" not in proc.stdout, proc.stdout


def test_candidate_change_resets_budget_clock() -> None:
	# A schedule run (202) starts first and is in progress past the budget
	# start; a newer schedule run (210) then becomes the candidate, leaves
	# the queue at +200 and completes at +240. With the clock of run 202
	# (started at +0) the 1-minute budget would have ended at +60.
	sched_running = _run_json(202, "main", "in_progress", event="schedule")
	newer_q = _run_json(210, "main", "queued", event="schedule")
	newer_running = _run_json(210, "main", "in_progress", event="schedule")
	newer_done = _run_json(210, "main", "completed", "success", event="schedule")
	proc, out = _run([
		(START, [sched_running]),
		(START + 30, [newer_q, sched_running]),
		(START + 200, [newer_running, sched_running]),
		(START + 240, [newer_done, sched_running]),
	])
	assert proc.returncode == 0, (proc.stdout, proc.stderr)
	assert "candidate changed: #202 -> #210; budget clock reset" in proc.stdout, proc.stdout
	assert "REACHED_CONCLUSION_CHECK run=210 conclusion=success" in proc.stdout, proc.stdout
	assert "status=" not in out, out


def test_own_run_stays_on_the_page_behind_other_prs_runs() -> None:
	# Twelve newer runs of other PRs are listed ahead of ours (201). A
	# 10-run page dropped it and the wait timed out on a stale status.
	others = [_run_json(300 + i, f"ai/issue-{500 + i}", "completed", "success") for i in range(12)]
	ours_running = _run_json(201, BRANCH, "in_progress")
	ours_done = _run_json(201, BRANCH, "completed", "success")
	proc, out = _run([
		(START, [ours_running]),
		(START + 20, others + [ours_running]),
		(START + 40, others + [ours_done]),
	])
	assert proc.returncode == 0, (proc.stdout, proc.stderr)
	assert "not in the latest listing" not in proc.stdout, proc.stdout
	assert "REACHED_CONCLUSION_CHECK run=201 conclusion=success" in proc.stdout, proc.stdout


def test_run_missing_from_listing_is_logged() -> None:
	# Our run (201) was seen in progress and then is absent from the
	# listing: each such poll says so instead of looking like a slow run.
	ours_running = _run_json(201, BRANCH, "in_progress")
	proc, out = _run([
		(START, [ours_running]),
		(START + 20, []),
	])
	assert "cancel-on-close run #201 not in the latest listing; keeping last status=in_progress" in proc.stdout, proc.stdout
