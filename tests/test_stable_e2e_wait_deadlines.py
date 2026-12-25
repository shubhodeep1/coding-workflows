#!/usr/bin/env python3
"""Release-gate wait deadlines (issue #11080).

"Validate prerequisites" of the e2e-smoke-test job gives the Phase 1, 2 and
3b waits a latest end time that leaves the serial budget of every later phase
plus the finalization reserve. These tests run the real deadline lines of that
step with the workflow's default budgets, and the real Phase 3b script with a
deadline already past.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from review_autofix_step_scripts import expanded_test_and_mark_stable_text  # noqa: E402
from test_test_and_mark_stable_plan_polling_guard import _run, _run_phase_step  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test-and-mark-stable.yml"
START_EPOCH = 1_000_000
BEGIN_MARK = "# BEGIN e2e wait deadlines (#11080)"
END_MARK = "# END e2e wait deadlines (#11080)"

# Defaults of the inputs-driven budgets (the ${{ inputs.x || N }} fallbacks).
INPUT_DEFAULTS = {
	"PHASE_TIMEOUT": "30",
	"PLAN_PHASE_TIMEOUT": "60",
	"REVIEW_TIMEOUT": "60",
	"REVIEW_STEP_TIMEOUT": "75",
}
NUMERIC_BUDGETS = (
	"E2E_JOB_TIMEOUT_MINUTES",
	"REVIEW_PHASE_HANDOFF_BUDGET_MINUTES",
	"EDITOR_RETRY_BUDGET_MINUTES",
	"PHASE7_WAIT_BUDGET_MINUTES",
	"E2E_FINALIZATION_RESERVE_MINUTES",
	"PREPUSH_GATE_STEP_STALL_MINUTES",
)


def _e2e_job() -> dict:
	# Expanded: Validate prerequisites lives in scripts/stable_e2e_step_validate_prerequisites.sh (#11167).
	return yaml.safe_load(expanded_test_and_mark_stable_text())["jobs"]["e2e-smoke-test"]


def _validate_body() -> str:
	for step in _e2e_job()["steps"]:
		if step.get("name") == "Validate prerequisites":
			return step["run"]
	raise AssertionError("e2e-smoke-test Validate prerequisites step not found")


def _default_env() -> dict[str, str]:
	job_env = _e2e_job()["env"]
	env = dict(INPUT_DEFAULTS)
	for name in NUMERIC_BUDGETS:
		env[name] = str(job_env[name])
	for name in INPUT_DEFAULTS:
		# The inputs-driven values end in the documented default.
		assert re.search(r"\|\|\s*" + INPUT_DEFAULTS[name] + r"\s*\}\}$", str(job_env[name])), (name, job_env[name])
	return env


def _run_deadline_lines(env_extra: dict[str, str] | None = None) -> tuple[dict[str, str], str]:
	body = _validate_body()
	assert "E2E_JOB_STARTED_LOCAL_EPOCH=$(date +%s)" in body
	assert 'echo "E2E_JOB_STARTED_EPOCH=${E2E_JOB_STARTED_LOCAL_EPOCH}" >> "$GITHUB_ENV"' in body
	# From the serial-budget inputs through the deadline block: the GH_TOKEN,
	# repo and workflow-file checks around it need the real job.
	start = body.index("PREPUSH_GATE_EXTRA_BUDGET_MINUTES=$((")
	end = body.index(END_MARK)
	assert start < body.index("E2E_SERIAL_BUDGET_MINUTES=$((") < body.index(BEGIN_MARK) < end
	snippet = f"set -euo pipefail\nE2E_JOB_STARTED_LOCAL_EPOCH={START_EPOCH}\n" + body[start:end]
	with tempfile.TemporaryDirectory() as tmp:
		github_env = Path(tmp) / "github_env"
		github_env.touch()
		env = dict(os.environ)
		env.update(_default_env())
		env.update(env_extra or {})
		env["GITHUB_ENV"] = str(github_env)
		proc = subprocess.run(["bash", "-c", snippet], env=env, capture_output=True, text=True, timeout=60)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		written = {}
		for line in github_env.read_text(encoding="utf-8").splitlines():
			key, _, value = line.partition("=")
			written[key] = value
		return written, proc.stdout


def _minutes_after_start(written: dict[str, str], key: str) -> int:
	value = int(written[key])
	assert (value - START_EPOCH) % 60 == 0, (key, value)
	return (value - START_EPOCH) // 60


def test_default_deadlines_leave_every_later_phase_budget() -> None:
	written, log = _run_deadline_lines()
	clarify = _minutes_after_start(written, "E2E_CLARIFY_DEADLINE_EPOCH")
	plan = _minutes_after_start(written, "E2E_PLAN_DEADLINE_EPOCH")
	implement = _minutes_after_start(written, "E2E_IMPLEMENT_DEADLINE_EPOCH")
	assert (clarify, plan, implement) == (90, 150, 185), written
	assert "E2E phase deadlines (minutes after start): clarify=90 plan=150 implement=185" in log, log
	# Phase 4's ceiling (scripts/stable_e2e_step_wait_review.sh) lies after
	# the implement deadline, so the review wait keeps its own budget.
	env = _default_env()
	review_ceiling = int(env["E2E_JOB_TIMEOUT_MINUTES"]) - int(env["EDITOR_RETRY_BUDGET_MINUTES"]) - int(env["PHASE_TIMEOUT"]) - int(env["PHASE7_WAIT_BUDGET_MINUTES"]) - int(env["E2E_FINALIZATION_RESERVE_MINUTES"])
	assert 0 < clarify < plan < implement < review_ceiling < int(env["E2E_JOB_TIMEOUT_MINUTES"])


def test_review_ceiling_formula_is_the_one_the_test_mirrors() -> None:
	review = (REPO_ROOT / "scripts" / "stable_e2e_step_wait_review.sh").read_text(encoding="utf-8")
	assert "REVIEW_PHASE_DEADLINE_CEILING=$(( E2E_JOB_STARTED_EPOCH + (E2E_JOB_TIMEOUT_MINUTES - EDITOR_RETRY_BUDGET_MINUTES - PHASE_TIMEOUT - PHASE7_WAIT_BUDGET_MINUTES - E2E_FINALIZATION_RESERVE_MINUTES) * 60 ))" in review


def test_tightest_passing_budget_keeps_every_deadline_positive() -> None:
	# The serial-budget check passes at exactly the job timeout; each wait
	# then still gets its own serial share.
	written, _log = _run_deadline_lines({"E2E_JOB_TIMEOUT_MINUTES": "300"})
	clarify = _minutes_after_start(written, "E2E_CLARIFY_DEADLINE_EPOCH")
	plan = _minutes_after_start(written, "E2E_PLAN_DEADLINE_EPOCH")
	implement = _minutes_after_start(written, "E2E_IMPLEMENT_DEADLINE_EPOCH")
	assert (clarify, plan - clarify, implement - plan) == (30, 60, 35), written


def test_wait_steps_read_their_deadline_from_github_env() -> None:
	clarify = (REPO_ROOT / "scripts" / "stable_e2e_step_wait_clarify.sh").read_text(encoding="utf-8")
	assert 'if [[ "${E2E_CLARIFY_DEADLINE_EPOCH:-}" =~ ^[1-9][0-9]*$ ]]; then' in clarify
	plan = (REPO_ROOT / "scripts" / "stable_e2e_step_wait_plan.sh").read_text(encoding="utf-8")
	assert 'if [[ "${E2E_PLAN_DEADLINE_EPOCH:-}" =~ ^[1-9][0-9]*$ ]]; then' in plan
	implement = (REPO_ROOT / "scripts" / "stable_e2e_step_wait_implement.sh").read_text(encoding="utf-8")
	assert 'if [[ "${E2E_IMPLEMENT_DEADLINE_EPOCH:-}" =~ ^[1-9][0-9]*$ ]]; then' in implement


def test_implement_wait_stops_at_job_deadline() -> None:
	pages = [[_run(777, name="Internal: AI Implement", conclusion=None, status="in_progress")]]
	rc, outputs, _calls, log = _run_phase_step("wait-implement", pages, labels="ai:implementing", extra_env={"E2E_IMPLEMENT_DEADLINE_EPOCH": "1000"})
	assert rc == 1, log
	assert outputs.get("status") == "timeout", outputs
	assert outputs.get("deadline_reached") == "true", outputs
	assert "E2E_PHASE_DEADLINE phase=implement outcome=armed deadline=1000" in log, log
	assert re.search(r"E2E_PHASE_DEADLINE phase=implement outcome=reached waited_seconds=\d+ deadline=1000 run=", log), log
	assert "::error::Implement wait reached its job-deadline ceiling after 0 minutes" in log, log
	assert "Implement stall diagnostics" in log, log
	assert "Implement phase stalled" not in log, log


def test_implement_success_exit_wins_over_past_deadline() -> None:
	pages = [[_run(777, name="Internal: AI Implement")]]
	rc, outputs, _calls, log = _run_phase_step("wait-implement", pages, pr_number=42, extra_env={"E2E_IMPLEMENT_DEADLINE_EPOCH": "1000"})
	assert rc == 0, log
	assert outputs.get("status") == "success", outputs
	assert "deadline_reached" not in outputs, outputs
	assert "outcome=reached" not in log, log
