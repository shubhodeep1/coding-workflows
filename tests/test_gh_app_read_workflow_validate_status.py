"""Read-only GitHub App token fetch/cleanup steps in validate.yml and issue_pr_status.yml.

Issue #12556, Refs #12405 (docs/plans/github-app-read-allowance-plan.md,
Phase 3 steps 9-10). Structural tests pin the two steps, the job switches and
the caller permissions; behavioural tests run each step body with a stub
helper planted in the job's trusted support clone.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
FETCH_STEP = "Fetch read-only GitHub App token"
CLEANUP_STEP = "Clean up read-only GitHub App token"
HELPER_NAME = "gh_app_read_token.sh"
SELF_REPO = "shubhodeep1/coding-workflows"
SIZE_GUARD = 480_000

CASES = [
	("validate.yml", "validate", "Fetch workflow support files"),
	("issue_pr_status.yml", "sync-issue-status", "Fetch memory helper scripts"),
]
JOBS = [(w, j) for w, j, _ in CASES]


def _load(path: Path) -> dict:
	return yaml.safe_load(path.read_text(encoding="utf-8"))


def _job(workflow: str, job: str) -> dict:
	return _load(WORKFLOWS / workflow)["jobs"][job]


def _step(workflow: str, job: str, name: str) -> dict:
	matches = [s for s in _job(workflow, job)["steps"] if s.get("name") == name]
	assert len(matches) == 1, (workflow, name, len(matches))
	return matches[0]


@pytest.mark.parametrize(("workflow", "job", "stage_step"), CASES)
def test_steps_exist_in_order(workflow: str, job: str, stage_step: str) -> None:
	names = [s.get("name") for s in _job(workflow, job)["steps"]]
	for name in (stage_step, FETCH_STEP, CLEANUP_STEP):
		assert names.count(name) == 1, (workflow, name)
	stage = names.index(stage_step)
	fetch = names.index(FETCH_STEP)
	cleanup = names.index(CLEANUP_STEP)
	assert fetch == stage + 1, "fetch must run right after the support files are staged"
	assert fetch < cleanup
	assert cleanup == len(names) - 1, "cleanup must be the last step of the job"


@pytest.mark.parametrize(("workflow", "job"), JOBS)
def test_fetch_step_contract(workflow: str, job: str) -> None:
	step = _step(workflow, job, FETCH_STEP)
	assert step.get("continue-on-error") is True
	timeout = step.get("timeout-minutes")
	assert isinstance(timeout, int) and 0 < timeout <= 5
	assert "if" not in step
	run = step["run"]
	assert HELPER_NAME in run
	assert "fetch --scope own" in run
	assert "::notice::" in run
	assert "-L" in run, "a symlinked helper must be refused"
	# The helper prints ::add-mask:: on stdout; capturing it would hide the
	# mask from the runner, so no command substitution may appear.
	assert "$(" not in run
	assert "${{" not in run
	assert "env" not in step, "the fetch step must carry no secret or token"
	assert "secrets." not in yaml.safe_dump(step)


@pytest.mark.parametrize(("workflow", "job"), JOBS)
def test_cleanup_step_contract(workflow: str, job: str) -> None:
	step = _step(workflow, job, CLEANUP_STEP)
	assert step["if"].strip() == "always()"
	assert step.get("continue-on-error") is True
	timeout = step.get("timeout-minutes")
	assert isinstance(timeout, int) and 0 < timeout <= 5
	run = step["run"]
	assert HELPER_NAME in run
	assert " cleanup" in run
	assert "-L" in run
	assert "$(" not in run
	assert "${{" not in run
	assert "env" not in step
	assert "secrets." not in yaml.safe_dump(step)


@pytest.mark.parametrize(("workflow", "job"), JOBS)
def test_job_switches_default_false(workflow: str, job: str) -> None:
	env = _job(workflow, job)["env"]
	assert env["GH_APP_READ_ENABLED"] == "${{ vars.GH_APP_READ_ENABLED || 'false' }}"
	assert env["GH_RETRY_READ_ROUTING_ENABLED"] == "${{ vars.GH_RETRY_READ_ROUTING_ENABLED || 'false' }}"


@pytest.mark.parametrize(("workflow", "job"), JOBS)
def test_no_new_permission_in_reusable_workflow(workflow: str, job: str) -> None:
	doc = _load(WORKFLOWS / workflow)
	assert "permissions" not in doc, "reusable workflow inherits the caller's permissions"
	assert "permissions" not in doc["jobs"][job]


def test_validate_heal_report_permissions_unchanged() -> None:
	assert _job("validate.yml", "heal-report")["permissions"] == {"id-token": "write"}


def test_issue_pr_status_template_grants_id_token_on_caller_job_only() -> None:
	doc = _load(REPO_ROOT / "workflow-templates" / "ai-issue-pr-status.yml")
	assert doc["permissions"] == {"issues": "write"}
	assert doc["jobs"]["status"]["permissions"] == {"issues": "write", "id-token": "write"}


def test_internal_issue_pr_status_caller_grants_id_token() -> None:
	doc = _load(WORKFLOWS / "internal-issue-pr-status.yml")
	assert doc["jobs"]["sync-status"]["permissions"] == {
		"contents": "read",
		"issues": "write",
		"id-token": "write",
	}


@pytest.mark.parametrize(
	"caller",
	["workflow-templates/ai-validate.yml", ".github/workflows/internal-validate.yml"],
)
def test_validate_callers_already_grant_id_token(caller: str) -> None:
	doc = _load(REPO_ROOT / caller)
	assert doc["permissions"] == {
		"contents": "write",
		"issues": "write",
		"pull-requests": "write",
		"id-token": "write",
	}
	assert "permissions" not in doc["jobs"]["validate"]


@pytest.mark.parametrize(("workflow", "job"), JOBS)
def test_no_step_sets_token_dir_in_env(workflow: str, job: str) -> None:
	for step in _job(workflow, job)["steps"]:
		assert "GH_APP_READ_TOKEN_DIR" not in (step.get("env") or {}), step.get("name")


@pytest.mark.parametrize("workflow", [w for w, _ in JOBS])
def test_workflow_size_under_guard(workflow: str) -> None:
	assert (WORKFLOWS / workflow).stat().st_size < SIZE_GUARD


def _support_dir(workflow: str, workspace: Path, repository: str) -> Path:
	if workflow == "validate.yml":
		return workspace / "validate-support" / "src"
	stage_root = workspace / "runner_temp" / "codex-issue-pr-status-support-7-1"
	return stage_root / ("main" if repository == SELF_REPO else "primary")


def _run_step(
	workflow: str,
	body: str,
	workspace: Path,
	repository: str = "octo/repo",
	extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"HOME": str(workspace),
		"GITHUB_WORKSPACE": str(workspace),
		"RUNNER_TEMP": str(workspace / "runner_temp"),
		"GITHUB_ENV": str(workspace / "github_env"),
		"GITHUB_RUN_ID": "7",
		"GITHUB_RUN_ATTEMPT": "1",
		"GITHUB_REPOSITORY": repository,
	}
	if workflow == "validate.yml":
		env["VALIDATE_HELPER_STAGE_DIR"] = str(_support_dir(workflow, workspace, repository))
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


def _write_stub(helper: Path, calls: Path, exit_code: int) -> Path:
	helper.parent.mkdir(parents=True, exist_ok=True)
	helper.write_text(
		"#!/usr/bin/env bash\n"
		f'printf "%s\\n" "$*" >> "{calls}"\n'
		f"exit {exit_code}\n",
		encoding="utf-8",
	)
	return helper


STEP_ARGS = [(w, j, FETCH_STEP, "fetch --scope own") for w, j in JOBS] + [
	(w, j, CLEANUP_STEP, "cleanup") for w, j in JOBS
]


@pytest.mark.parametrize(("workflow", "job", "name", "expected_args"), STEP_ARGS)
def test_step_body_helper_absent(workflow: str, job: str, name: str, expected_args: str, tmp_path: Path) -> None:
	result = _run_step(workflow, _step(workflow, job, name)["run"], tmp_path)
	assert result.returncode == 0, result.stderr
	assert "::notice::" in result.stdout
	assert not (tmp_path / "calls").exists()


@pytest.mark.parametrize(("workflow", "job", "name", "expected_args"), STEP_ARGS)
@pytest.mark.parametrize("stub_exit", [0, 1])
def test_step_body_calls_helper(
	workflow: str, job: str, name: str, expected_args: str, stub_exit: int, tmp_path: Path
) -> None:
	calls = tmp_path / "calls"
	_write_stub(_support_dir(workflow, tmp_path, "octo/repo") / "scripts" / HELPER_NAME, calls, stub_exit)
	result = _run_step(workflow, _step(workflow, job, name)["run"], tmp_path)
	assert result.returncode == 0, result.stderr
	assert calls.read_text(encoding="utf-8").splitlines() == [expected_args]


@pytest.mark.parametrize(("workflow", "job", "name", "expected_args"), STEP_ARGS)
def test_step_body_refuses_symlinked_helper(
	workflow: str, job: str, name: str, expected_args: str, tmp_path: Path
) -> None:
	elsewhere_calls = tmp_path / "elsewhere_calls"
	real = _write_stub(tmp_path / "elsewhere" / HELPER_NAME, elsewhere_calls, 0)
	link = _support_dir(workflow, tmp_path, "octo/repo") / "scripts" / HELPER_NAME
	link.parent.mkdir(parents=True, exist_ok=True)
	link.symlink_to(real)
	result = _run_step(workflow, _step(workflow, job, name)["run"], tmp_path)
	assert result.returncode == 0, result.stderr
	assert "::notice::" in result.stdout
	assert not elsewhere_calls.exists()


@pytest.mark.parametrize("name", [FETCH_STEP, CLEANUP_STEP])
def test_validate_empty_stage_dir_gives_notice(name: str, tmp_path: Path) -> None:
	# A stub at the workspace root must not be picked up when the support
	# clone path is empty ("/scripts/..." resolves outside the workspace).
	calls = tmp_path / "calls"
	_write_stub(tmp_path / "scripts" / HELPER_NAME, calls, 0)
	result = _run_step(
		"validate.yml",
		_step("validate.yml", "validate", name)["run"],
		tmp_path,
		extra_env={"VALIDATE_HELPER_STAGE_DIR": ""},
	)
	assert result.returncode == 0, result.stderr
	assert "::notice::" in result.stdout
	assert not calls.exists()


@pytest.mark.parametrize(("name", "expected_args"), [(FETCH_STEP, "fetch --scope own"), (CLEANUP_STEP, "cleanup")])
@pytest.mark.parametrize(("repository", "used", "unused"), [("octo/repo", "primary", "main"), (SELF_REPO, "main", "primary")])
def test_issue_pr_status_resolves_trusted_clone(
	name: str, expected_args: str, repository: str, used: str, unused: str, tmp_path: Path
) -> None:
	stage_root = tmp_path / "runner_temp" / "codex-issue-pr-status-support-7-1"
	used_calls = tmp_path / "used_calls"
	unused_calls = tmp_path / "unused_calls"
	workspace_calls = tmp_path / "workspace_calls"
	_write_stub(stage_root / used / "scripts" / HELPER_NAME, used_calls, 0)
	_write_stub(stage_root / unused / "scripts" / HELPER_NAME, unused_calls, 0)
	_write_stub(tmp_path / "scripts" / HELPER_NAME, workspace_calls, 0)
	result = _run_step(
		"issue_pr_status.yml",
		_step("issue_pr_status.yml", "sync-issue-status", name)["run"],
		tmp_path,
		repository=repository,
	)
	assert result.returncode == 0, result.stderr
	assert used_calls.read_text(encoding="utf-8").splitlines() == [expected_args]
	assert not unused_calls.exists()
	assert not workspace_calls.exists(), "the workspace checkout must never run the helper"


@pytest.mark.parametrize(("workflow", "job"), JOBS)
def test_real_helper_disabled_by_default_never_fails(workflow: str, job: str, tmp_path: Path) -> None:
	helper = _support_dir(workflow, tmp_path, "octo/repo") / "scripts" / HELPER_NAME
	helper.parent.mkdir(parents=True, exist_ok=True)
	shutil.copyfile(REPO_ROOT / "scripts" / HELPER_NAME, helper)
	for name in (FETCH_STEP, CLEANUP_STEP):
		result = _run_step(
			workflow,
			_step(workflow, job, name)["run"],
			tmp_path,
			extra_env={"GH_APP_READ_ENABLED": "false"},
		)
		assert result.returncode == 0, (name, result.stderr)
		assert "GH_APP_READ_TOKEN op=" in result.stdout + result.stderr
	assert not (tmp_path / "runner_temp" / "gh-app-read").exists()
