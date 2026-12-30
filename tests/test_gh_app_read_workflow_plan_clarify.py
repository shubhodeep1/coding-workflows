"""Read-only GitHub App token fetch/cleanup steps in plan.yml and clarify.yml.

Issue #12530, Refs #12405 (docs/plans/github-app-read-allowance-plan.md,
Phase 3 steps 9-10). Structural tests pin the two steps, their gates and the
job switches; behavioural tests run each step body with a stub helper.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
FETCH_STEP = "Fetch read-only GitHub App token"
CLEANUP_STEP = "Clean up read-only GitHub App token"
STAGE_STEP = "Stage workflow support files"
HELPER_REL = ".codex-workflow-src/scripts/gh_app_read_token.sh"
HOLD_GATE = "steps.refctx.outputs.label_missing_hold != 'true'"
DEFER_GATE = "steps.refctx.outputs.rate_limited_defer != 'true'"
SIZE_GUARD = 480_000

CASES = [("plan.yml", "plan"), ("clarify.yml", "clarify")]


def _load(workflow: str) -> dict:
	return yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))


def _job(workflow: str, job: str) -> dict:
	return _load(workflow)["jobs"][job]


def _step(workflow: str, job: str, name: str) -> dict:
	matches = [s for s in _job(workflow, job)["steps"] if s.get("name") == name]
	assert len(matches) == 1, (workflow, name, len(matches))
	return matches[0]


def _gates(job: str) -> list[str]:
	return [HOLD_GATE, DEFER_GATE] if job == "plan" else [HOLD_GATE]


@pytest.mark.parametrize(("workflow", "job"), CASES)
def test_steps_exist_in_order(workflow: str, job: str) -> None:
	names = [s.get("name") for s in _job(workflow, job)["steps"]]
	for name in (STAGE_STEP, FETCH_STEP, CLEANUP_STEP):
		assert names.count(name) == 1, (workflow, name)
	stage = names.index(STAGE_STEP)
	fetch = names.index(FETCH_STEP)
	cleanup = names.index(CLEANUP_STEP)
	assert stage < fetch < cleanup
	assert fetch == stage + 1, "fetch must run right after the support files are staged"
	# Cleanup is the last step; only the agent-free GH_PAT budget end line may
	# follow it (clarify keeps that line last, see GH_PAT_BUDGET_END_LAST_JOBS).
	for later in names[cleanup + 1:]:
		assert re.fullmatch(r"Record GH_PAT budget at .+ end", later or ""), (workflow, later)


@pytest.mark.parametrize(("workflow", "job"), CASES)
def test_fetch_step_contract(workflow: str, job: str) -> None:
	step = _step(workflow, job, FETCH_STEP)
	assert step.get("continue-on-error") is True
	timeout = step.get("timeout-minutes")
	assert isinstance(timeout, int) and 0 < timeout <= 5
	for gate in _gates(job):
		assert gate in step["if"], (workflow, step["if"])
	run = step["run"]
	assert HELPER_REL in run
	assert "fetch --scope own" in run
	assert "::notice::" in run
	assert "-L" in run, "a symlinked helper must be refused"
	# The helper prints ::add-mask:: on stdout; capturing it would hide the
	# mask from the runner, so no command substitution may wrap the helper.
	assert "$(" not in run
	assert "env" not in step, "the fetch step must carry no secret or token"
	assert "secrets." not in yaml.safe_dump(step)


@pytest.mark.parametrize(("workflow", "job"), CASES)
def test_cleanup_step_contract(workflow: str, job: str) -> None:
	step = _step(workflow, job, CLEANUP_STEP)
	cond = step["if"].strip()
	assert cond.startswith("always()"), cond
	for gate in _gates(job):
		assert gate in cond, (workflow, cond)
	assert step.get("continue-on-error") is True
	timeout = step.get("timeout-minutes")
	assert isinstance(timeout, int) and 0 < timeout <= 5
	assert HELPER_REL in step["run"]
	assert " cleanup" in step["run"]
	assert "$(" not in step["run"]
	assert "env" not in step
	assert "secrets." not in yaml.safe_dump(step)


@pytest.mark.parametrize(("workflow", "job"), CASES)
def test_job_switches_default_false(workflow: str, job: str) -> None:
	env = _job(workflow, job)["env"]
	assert env["GH_APP_READ_ENABLED"] == "${{ vars.GH_APP_READ_ENABLED || 'false' }}"
	assert env["GH_RETRY_READ_ROUTING_ENABLED"] == "${{ vars.GH_RETRY_READ_ROUTING_ENABLED || 'false' }}"


@pytest.mark.parametrize(("workflow", "job"), CASES)
def test_no_new_permission(workflow: str, job: str) -> None:
	doc = _load(workflow)
	assert "permissions" not in doc, "reusable workflow inherits the caller's permissions"
	assert "permissions" not in doc["jobs"][job]
	assert doc["jobs"]["heal-report"]["permissions"] == {"id-token": "write"}


@pytest.mark.parametrize(
	"caller",
	[
		"workflow-templates/ai-plan.yml",
		"workflow-templates/ai-clarify.yml",
		".github/workflows/internal-plan.yml",
		".github/workflows/internal-clarify.yml",
	],
)
def test_callers_already_grant_id_token(caller: str) -> None:
	doc = yaml.safe_load((REPO_ROOT / caller).read_text(encoding="utf-8"))
	assert doc["permissions"].get("id-token") == "write", caller


@pytest.mark.parametrize(("workflow", "job"), CASES)
def test_no_step_sets_token_dir_in_env(workflow: str, job: str) -> None:
	for step in _job(workflow, job)["steps"]:
		assert "GH_APP_READ_TOKEN_DIR" not in (step.get("env") or {}), step.get("name")


@pytest.mark.parametrize("workflow", [w for w, _ in CASES])
def test_workflow_size_under_guard(workflow: str) -> None:
	assert (WORKFLOWS / workflow).stat().st_size < SIZE_GUARD


def _run_step(body: str, workspace: Path, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"HOME": str(workspace),
		"GITHUB_WORKSPACE": str(workspace),
		"RUNNER_TEMP": str(workspace / "runner_temp"),
		"GITHUB_ENV": str(workspace / "github_env"),
	}
	(workspace / "runner_temp").mkdir(exist_ok=True)
	env.update(extra_env or {})
	return subprocess.run(
		["bash", "-e", "-c", body],
		cwd=workspace,
		env=env,
		capture_output=True,
		text=True,
		timeout=60,
		check=False,
	)


def _write_stub(workspace: Path, exit_code: int) -> Path:
	helper = workspace / HELPER_REL
	helper.parent.mkdir(parents=True, exist_ok=True)
	helper.write_text(
		"#!/usr/bin/env bash\n"
		f'printf "%s\\n" "$*" >> "{workspace}/calls"\n'
		f"exit {exit_code}\n",
		encoding="utf-8",
	)
	return helper


STEP_ARGS = [(w, j, FETCH_STEP, "fetch --scope own") for w, j in CASES] + [
	(w, j, CLEANUP_STEP, "cleanup") for w, j in CASES
]


@pytest.mark.parametrize(("workflow", "job", "name", "expected_args"), STEP_ARGS)
def test_step_body_helper_absent(workflow: str, job: str, name: str, expected_args: str, tmp_path: Path) -> None:
	result = _run_step(_step(workflow, job, name)["run"], tmp_path)
	assert result.returncode == 0, result.stderr
	assert "::notice::" in result.stdout
	assert not (tmp_path / "calls").exists()


@pytest.mark.parametrize(("workflow", "job", "name", "expected_args"), STEP_ARGS)
@pytest.mark.parametrize("stub_exit", [0, 1])
def test_step_body_calls_helper(
	workflow: str, job: str, name: str, expected_args: str, stub_exit: int, tmp_path: Path
) -> None:
	_write_stub(tmp_path, stub_exit)
	result = _run_step(_step(workflow, job, name)["run"], tmp_path)
	assert result.returncode == 0, result.stderr
	assert (tmp_path / "calls").read_text(encoding="utf-8").splitlines() == [expected_args]


@pytest.mark.parametrize(("workflow", "job", "name", "expected_args"), STEP_ARGS)
def test_step_body_refuses_symlinked_helper(
	workflow: str, job: str, name: str, expected_args: str, tmp_path: Path
) -> None:
	real = _write_stub(tmp_path / "elsewhere", 0)
	link = tmp_path / HELPER_REL
	link.parent.mkdir(parents=True, exist_ok=True)
	link.symlink_to(real)
	result = _run_step(_step(workflow, job, name)["run"], tmp_path)
	assert result.returncode == 0, result.stderr
	assert "::notice::" in result.stdout
	assert not (tmp_path / "elsewhere" / "calls").exists()


@pytest.mark.parametrize(("workflow", "job"), CASES)
def test_real_helper_disabled_by_default_never_fails(workflow: str, job: str, tmp_path: Path) -> None:
	helper = tmp_path / HELPER_REL
	helper.parent.mkdir(parents=True, exist_ok=True)
	shutil.copyfile(REPO_ROOT / "scripts" / "gh_app_read_token.sh", helper)
	for name in (FETCH_STEP, CLEANUP_STEP):
		result = _run_step(
			_step(workflow, job, name)["run"],
			tmp_path,
			{"GH_APP_READ_ENABLED": "false"},
		)
		assert result.returncode == 0, (name, result.stderr)
		assert "GH_APP_READ_TOKEN op=" in result.stdout + result.stderr
	assert not (tmp_path / "runner_temp" / "gh-app-read").exists()
