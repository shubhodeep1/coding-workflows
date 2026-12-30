"""Read-only GitHub App token fetch/cleanup steps in orchestrate_poll.yml (job poll).

Issue #12554, Refs #12405 (docs/plans/github-app-read-allowance-plan.md,
Phase 3 steps 9-10). Structural tests pin the two steps, their placement and
the job switches; behavioural tests run each step body with a stub helper.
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
WORKFLOW = "orchestrate_poll.yml"
JOB = "poll"
FETCH_STEP = "Fetch read-only GitHub App token"
CLEANUP_STEP = "Clean up read-only GitHub App token"
STAGE_STEP = "Stage gh retry helper"
BUDGET_END_STEP = "Record GH_PAT budget at poll end"
HELPER_REL = ".codex-workflow-src/scripts/gh_app_read_token.sh"
FLEET_REPO = "shubhodeep1/coding-workflows"
SIZE_GUARD = 480_000


def _load() -> dict:
	return yaml.safe_load((WORKFLOWS / WORKFLOW).read_text(encoding="utf-8"))


def _job() -> dict:
	return _load()["jobs"][JOB]


def _step(name: str) -> dict:
	matches = [s for s in _job()["steps"] if s.get("name") == name]
	assert len(matches) == 1, (name, len(matches))
	return matches[0]


def test_steps_exist_in_order() -> None:
	names = [s.get("name") for s in _job()["steps"]]
	for name in (STAGE_STEP, FETCH_STEP, CLEANUP_STEP, BUDGET_END_STEP):
		assert names.count(name) == 1, name
	stage = names.index(STAGE_STEP)
	fetch = names.index(FETCH_STEP)
	cleanup = names.index(CLEANUP_STEP)
	assert fetch == stage + 1, "fetch must run right after the trusted scripts are staged"
	assert fetch < cleanup
	# Only the agent-free GH_PAT budget end line may follow cleanup; it stays
	# last (GH_PAT_BUDGET_END_LAST_JOBS).
	assert names[cleanup + 1:] == [BUDGET_END_STEP]


def test_fetch_step_contract() -> None:
	step = _step(FETCH_STEP)
	assert step.get("continue-on-error") is True
	timeout = step.get("timeout-minutes")
	assert isinstance(timeout, int) and 0 < timeout <= 5
	assert "if" not in step, "the helper is itself a no-op while the switch is off"
	run = step["run"]
	assert HELPER_REL in run
	assert "fetch --scope fleet" in run
	assert FLEET_REPO in run
	assert "::notice::" in run
	assert "-L" in run, "a symlinked helper must be refused"
	# The helper prints ::add-mask:: on stdout; capturing it would hide the
	# mask from the runner, so no command substitution may wrap the helper.
	assert "$(" not in run
	assert "env" not in step, "the fetch step must carry no secret or token"
	assert "secrets." not in yaml.safe_dump(step)


def test_cleanup_step_contract() -> None:
	step = _step(CLEANUP_STEP)
	assert step["if"].strip() == "always()"
	assert step.get("continue-on-error") is True
	timeout = step.get("timeout-minutes")
	assert isinstance(timeout, int) and 0 < timeout <= 5
	assert HELPER_REL in step["run"]
	assert " cleanup" in step["run"]
	assert "$(" not in step["run"]
	assert "env" not in step
	assert "secrets." not in yaml.safe_dump(step)


def test_job_switches_default_false() -> None:
	env = _job()["env"]
	assert env["GH_APP_READ_ENABLED"] == "${{ vars.GH_APP_READ_ENABLED || 'false' }}"
	assert env["GH_RETRY_READ_ROUTING_ENABLED"] == "${{ vars.GH_RETRY_READ_ROUTING_ENABLED || 'false' }}"


def test_no_new_permission() -> None:
	doc = _load()
	assert "permissions" not in doc, "reusable workflow inherits the caller's permissions"
	assert "permissions" not in doc["jobs"][JOB]
	for job_name, job in doc["jobs"].items():
		perms = job.get("permissions")
		if perms is None:
			continue
		assert isinstance(perms, dict), job_name
		assert set(perms) <= {"id-token"}, (job_name, perms)


@pytest.mark.parametrize(
	"caller",
	[
		".github/workflows/internal-orchestrate-poll.yml",
		"workflow-templates/ai-orchestrate-poll.yml",
	],
)
def test_callers_already_grant_id_token(caller: str) -> None:
	doc = yaml.safe_load((REPO_ROOT / caller).read_text(encoding="utf-8"))
	assert doc["permissions"].get("id-token") == "write", caller


def test_no_step_sets_token_dir_in_env() -> None:
	job = _job()
	assert "GH_APP_READ_TOKEN_DIR" not in (job.get("env") or {})
	for step in job["steps"]:
		assert "GH_APP_READ_TOKEN_DIR" not in (step.get("env") or {}), step.get("name")


def test_workflow_size_under_guard() -> None:
	assert (WORKFLOWS / WORKFLOW).stat().st_size < SIZE_GUARD


def _run_step(body: str, workspace: Path, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"HOME": str(workspace),
		"GITHUB_WORKSPACE": str(workspace),
		"GITHUB_REPOSITORY": FLEET_REPO,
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


@pytest.mark.parametrize("name", [FETCH_STEP, CLEANUP_STEP])
def test_step_body_helper_absent(name: str, tmp_path: Path) -> None:
	result = _run_step(_step(name)["run"], tmp_path)
	assert result.returncode == 0, result.stderr
	assert "::notice::" in result.stdout
	assert not (tmp_path / "calls").exists()


def test_cleanup_without_helper_removes_token_folder(tmp_path: Path) -> None:
	# The support copy is gone when a step failed between "Checkout repository"
	# and "Checkout workflow support source"; cleanup still removes the folder.
	folder = tmp_path / "runner_temp" / "gh-app-read"
	folder.mkdir(parents=True)
	(folder / "token").write_text("t", encoding="utf-8")
	result = _run_step(_step(CLEANUP_STEP)["run"], tmp_path)
	assert result.returncode == 0, result.stderr
	assert "removed the read-only token folder" in result.stdout
	assert not folder.exists()


def test_cleanup_without_helper_unlinks_symlink_and_keeps_outside_paths(tmp_path: Path) -> None:
	target = tmp_path / "outside"
	target.mkdir()
	(target / "keep").write_text("k", encoding="utf-8")
	link = tmp_path / "runner_temp" / "gh-app-read"
	link.parent.mkdir(parents=True)
	link.symlink_to(target)
	result = _run_step(_step(CLEANUP_STEP)["run"], tmp_path)
	assert result.returncode == 0, result.stderr
	assert not link.is_symlink() and not link.exists()
	assert (target / "keep").exists()
	# A token dir outside RUNNER_TEMP is never removed.
	result = _run_step(
		_step(CLEANUP_STEP)["run"], tmp_path, {"GH_APP_READ_TOKEN_DIR": str(target)}
	)
	assert result.returncode == 0, result.stderr
	assert "nothing to clean up" in result.stdout
	assert (target / "keep").exists()


def test_cleanup_without_helper_refuses_control_character_dir(tmp_path: Path) -> None:
	# Same control-character rejection as the helper's dir_path_ok.
	folder = tmp_path / "runner_temp" / "gh-app\tread"
	folder.mkdir(parents=True)
	result = _run_step(
		_step(CLEANUP_STEP)["run"], tmp_path, {"GH_APP_READ_TOKEN_DIR": str(folder)}
	)
	assert result.returncode == 0, result.stderr
	assert "nothing to clean up" in result.stdout
	assert folder.exists()


@pytest.mark.parametrize("name", [FETCH_STEP, CLEANUP_STEP])
def test_step_body_refuses_symlinked_helper(name: str, tmp_path: Path) -> None:
	real = _write_stub(tmp_path / "elsewhere", 0)
	link = tmp_path / HELPER_REL
	link.parent.mkdir(parents=True, exist_ok=True)
	link.symlink_to(real)
	result = _run_step(_step(name)["run"], tmp_path)
	assert result.returncode == 0, result.stderr
	assert "::notice::" in result.stdout
	assert not (tmp_path / "elsewhere" / "calls").exists()


@pytest.mark.parametrize(
	("name", "repository", "expected_args"),
	[
		(FETCH_STEP, FLEET_REPO, "fetch --scope fleet"),
		(FETCH_STEP, "shubhodeep1/consumer", "fetch --scope own"),
		(CLEANUP_STEP, FLEET_REPO, "cleanup"),
		(CLEANUP_STEP, "shubhodeep1/consumer", "cleanup"),
	],
)
@pytest.mark.parametrize("stub_exit", [0, 1])
def test_step_body_calls_helper(
	name: str, repository: str, expected_args: str, stub_exit: int, tmp_path: Path
) -> None:
	_write_stub(tmp_path, stub_exit)
	result = _run_step(_step(name)["run"], tmp_path, {"GITHUB_REPOSITORY": repository})
	assert result.returncode == 0, result.stderr
	assert (tmp_path / "calls").read_text(encoding="utf-8").splitlines() == [expected_args]


def test_real_helper_disabled_by_default_never_fails(tmp_path: Path) -> None:
	helper = tmp_path / HELPER_REL
	helper.parent.mkdir(parents=True, exist_ok=True)
	shutil.copyfile(REPO_ROOT / "scripts" / "gh_app_read_token.sh", helper)
	for name in (FETCH_STEP, CLEANUP_STEP):
		result = _run_step(_step(name)["run"], tmp_path, {"GH_APP_READ_ENABLED": "false"})
		assert result.returncode == 0, (name, result.stderr)
		assert "GH_APP_READ_TOKEN op=" in result.stdout + result.stderr
	assert not (tmp_path / "runner_temp" / "gh-app-read").exists()
