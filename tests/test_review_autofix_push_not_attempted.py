#!/usr/bin/env python3
"""Contract tests for the push_not_attempted finalize reason (issue #12378).

The review summary used to report ``push_failed`` whenever a commit was
pending but nothing was pushed, even when the "Push all pending commits" step
never ran because an earlier step (for example "Detect merge conflicts")
failed. The push step now writes ``AUTOFIX_PUSH_ATTEMPTED=true`` first, and the
summary reports ``push_not_attempted`` when that sentinel is unset. The
detect step also prints a ``MERGE_DETECT_RESULT`` line from a print-only ERR
trap so the failing line is visible.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from review_autofix_step_scripts import review_autofix_step_script_body

_SUMMARY_PREFIX = "REVIEW_AUTOFIX_RUN_SUMMARY_V1 "

_SCRUBBED_ENV_KEYS = (
	"AUTOFIX_PUSH_ATTEMPTED",
	"AUTOFIX_EDITS_PUSHED",
	"PR_CLOSED",
	"AUTOFIX_STALE_BASE_SKIP",
	"DID_COMMIT",
	"CONFLICT_RESOLVED",
	"CAN_PUSH",
	"MAX_ITERATIONS_REACHED",
	"SKIP_JUDGE",
	"RESOLVER_ACTUATION_REQUIRED",
	"AUTOFIX_REVIEWERS_FAILED",
	"AUTOFIX_SANDBOX_PREPARE_FAILED",
	"AUTOFIX_EDITOR_EMPTY_NOOP",
	"EDITOR_CHANGES_LOST",
	"EDITOR_NOOP_SUSPICIOUS",
	"LEDGER_ONLY_COMMIT",
	"LEDGER_ONLY_COMMIT_STRICT",
)


def _run_summary(extra_env: dict[str, str]) -> dict[str, object]:
	body = review_autofix_step_script_body("review_autofix_step_iteration_summary.sh")
	with tempfile.TemporaryDirectory(prefix="push-not-attempted-") as td:
		tmp = Path(td)
		runtime = tmp / "runtime"
		reviews = tmp / "reviews"
		runtime.mkdir()
		reviews.mkdir()
		(runtime / "committed_files.txt").write_text("", encoding="utf-8")
		env = {
			key: value
			for key, value in os.environ.items()
			if key not in _SCRUBBED_ENV_KEYS
			and not key.startswith("AUTOFIX_PARTIAL_FINALIZE_")
			and not key.startswith("AUTOFIX_RESUME_")
		}
		env.update({
			"RUNTIME_DIR": str(runtime),
			"PREVIOUS_REVIEWS_DIR": str(reviews),
			"EDITOR_SUMMARY_FILE": str(runtime / "editor_summary.txt"),
			"COMMITTED_FILES_FILE": str(runtime / "committed_files.txt"),
			"GITHUB_STEP_SUMMARY": str(tmp / "step_summary.md"),
			"AUTOFIX_ITERATION_METRIC": "1",
			"REVIEWERS_SUCCESSFUL": "0",
			"PYTHONDONTWRITEBYTECODE": "1",
		})
		env.update(extra_env)
		result = subprocess.run(
			["bash", "-c", f"set -euo pipefail\n{body}"],
			cwd=str(tmp),
			env=env,
			check=True,
			capture_output=True,
			text=True,
		)
	lines = [line for line in result.stdout.splitlines() if line.startswith(_SUMMARY_PREFIX)]
	assert lines, f"summary line missing; stdout={result.stdout!r} stderr={result.stderr!r}"
	return json.loads(lines[-1][len(_SUMMARY_PREFIX):])


def test_pending_commit_without_push_step_reports_push_not_attempted() -> None:
	summary = _run_summary({"DID_COMMIT": "true", "CAN_PUSH": "true"})
	assert summary["finalize_reason"] == "push_not_attempted"
	assert summary["slot_results"]["push"] == {
		"attempt_count": 0,
		"status": "skipped",
		"failure_class": "push_not_attempted",
	}
	assert "push" in summary["skipped_phases"]
	assert summary["edits_pushed"] is False


def test_pending_conflict_resolution_without_push_step_reports_push_not_attempted() -> None:
	summary = _run_summary({"DID_COMMIT": "false", "CONFLICT_RESOLVED": "true", "CAN_PUSH": "true"})
	assert summary["finalize_reason"] == "push_not_attempted"
	assert summary["slot_results"]["push"]["failure_class"] == "push_not_attempted"
	assert summary["slot_results"]["push"]["status"] == "skipped"


def test_push_step_that_ran_and_pushed_nothing_still_reports_push_failed() -> None:
	summary = _run_summary({"DID_COMMIT": "true", "CAN_PUSH": "true", "AUTOFIX_PUSH_ATTEMPTED": "true"})
	assert summary["finalize_reason"] == "push_failed"
	assert summary["slot_results"]["push"] == {
		"attempt_count": 1,
		"status": "failed",
		"failure_class": "push_failed",
	}
	assert "push" in summary["completed_phases"]


def test_successful_push_still_reports_autofix_pushed() -> None:
	summary = _run_summary({
		"DID_COMMIT": "true",
		"CAN_PUSH": "true",
		"AUTOFIX_PUSH_ATTEMPTED": "true",
		"AUTOFIX_EDITS_PUSHED": "true",
	})
	assert summary["finalize_reason"] == "autofix_pushed"
	assert summary["slot_results"]["push"]["status"] == "success"


def test_push_not_allowed_keeps_precedence_over_push_not_attempted() -> None:
	summary = _run_summary({"DID_COMMIT": "true", "CAN_PUSH": "false"})
	assert summary["finalize_reason"] == "push_not_allowed"
	assert summary["slot_results"]["push"]["failure_class"] == "push_not_allowed"


def test_push_script_writes_attempted_sentinel_before_guards() -> None:
	body = review_autofix_step_script_body("review_autofix_step_push_pending_commits.sh")
	sentinel = 'echo "AUTOFIX_PUSH_ATTEMPTED=true" >> "$GITHUB_ENV"'
	assert sentinel in body
	assert body.index(sentinel) < body.index("AUTOFIX_PUSH_SKIPPED")
	assert body.index(sentinel) < body.index("stable_direct_push_guard")


def _detect_trap_line() -> str:
	body = review_autofix_step_script_body("review_autofix_step_detect_merge_conflicts.sh")
	trap_lines = [
		line for line in body.splitlines()
		if line.startswith("trap ") and "MERGE_DETECT_RESULT outcome=error" in line and line.rstrip().endswith(" ERR")
	]
	assert len(trap_lines) == 1, trap_lines
	assert body.index(trap_lines[0]) < body.index('echo "Checking for merge conflicts"')
	return trap_lines[0]


def test_detect_script_err_trap_prints_and_keeps_exit_status() -> None:
	trap_line = _detect_trap_line()
	result = subprocess.run(
		["bash", "-c", f"set -euo pipefail\n{trap_line}\nfalse\necho unreachable"],
		capture_output=True,
		text=True,
	)
	assert result.returncode == 1
	assert re.search(r"^MERGE_DETECT_RESULT outcome=error rc=1 line=\d+$", result.stdout, re.M), result.stdout
	assert "unreachable" not in result.stdout


def test_detect_script_err_trap_silent_on_success() -> None:
	trap_line = _detect_trap_line()
	result = subprocess.run(
		["bash", "-c", f"set -euo pipefail\n{trap_line}\ntrue\nfalse || true\necho done"],
		capture_output=True,
		text=True,
	)
	assert result.returncode == 0
	assert "MERGE_DETECT_RESULT" not in result.stdout
	assert "done" in result.stdout
