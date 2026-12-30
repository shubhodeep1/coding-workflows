"""Read-only GitHub App token fetch/cleanup steps in three GitHub-reading jobs.

Issue #12555, Refs #12405 (docs/plans/github-app-read-allowance-plan.md,
Phase 3 steps 9-10): security-audit (own scope), workflow-failure-heal-intake
`intake` and workflow-log-analysis `collect-logs` (fleet scope). Structural
tests pin the two steps, their gates and the job switches; behavioural tests
run each step body with a stub helper.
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
FETCH_ID = "gh_app_read_fetch"
CLEANUP_GATE = "steps.gh_app_read_fetch.outcome != 'skipped'"
HELPER_REL = "scripts/gh_app_read_token.sh"
SIZE_GUARD = 480_000
FLEET_WORKFLOWS = {"workflow-failure-heal-intake.yml", "workflow-log-analysis.yml"}

# (workflow, job, scope, step the fetch must directly follow)
CASES = [
	("security-audit.yml", "security-audit", "own", "Verify trusted audit support"),
	("workflow-failure-heal-intake.yml", "intake", "fleet", "Install gh call counter"),
	("workflow-log-analysis.yml", "collect-logs", "fleet", "Resolve AI engine"),
]


def _load(workflow: str) -> dict:
	return yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))


def _job(workflow: str, job: str) -> dict:
	return _load(workflow)["jobs"][job]


def _step(workflow: str, job: str, name: str) -> dict:
	matches = [s for s in _job(workflow, job)["steps"] if s.get("name") == name]
	assert len(matches) == 1, (workflow, name, len(matches))
	return matches[0]


@pytest.mark.parametrize(("workflow", "job", "scope", "anchor"), CASES)
def test_steps_exist_in_order(workflow: str, job: str, scope: str, anchor: str) -> None:
	names = [s.get("name") for s in _job(workflow, job)["steps"]]
	for name in (anchor, FETCH_STEP, CLEANUP_STEP):
		assert names.count(name) == 1, (workflow, name)
	fetch = names.index(FETCH_STEP)
	cleanup = names.index(CLEANUP_STEP)
	assert names.index(anchor) + 1 == fetch, (workflow, "fetch must directly follow", anchor)
	assert fetch < cleanup
	# Cleanup is the last step; only the agent-free GH_PAT budget end line may follow it.
	for later in names[cleanup + 1:]:
		assert re.fullmatch(r"Record GH_PAT budget at .+ end", later or ""), (workflow, later)


def test_security_audit_fetch_runs_before_audit_data_checkout() -> None:
	names = [s.get("name") for s in _job("security-audit.yml", "security-audit")["steps"]]
	assert names.index(FETCH_STEP) < names.index("Resolve audit target") < names.index("Checkout audit data")


@pytest.mark.parametrize(("workflow", "job", "scope", "anchor"), CASES)
def test_fetch_step_contract(workflow: str, job: str, scope: str, anchor: str) -> None:
	step = _step(workflow, job, FETCH_STEP)
	assert step.get("id") == FETCH_ID
	assert step.get("continue-on-error") is True
	timeout = step.get("timeout-minutes")
	assert isinstance(timeout, int) and 0 < timeout <= 5
	run = step["run"]
	assert f"${{GITHUB_WORKSPACE}}/{HELPER_REL}" in run
	assert f"fetch --scope {scope}" in run
	assert "::notice::" in run
	assert "-L" in run, "a symlinked helper must be refused"
	# The helper prints ::add-mask:: on stdout; capturing it would hide the
	# mask from the runner, so no command substitution may wrap the helper.
	assert "$(" not in run
	# Step-level only: job env still reaches this step (the heal-intake `intake`
	# job env carries GH_PAT and other secrets to every step, this one included).
	assert "env" not in step, "the fetch step must carry no step-level env"
	assert "secrets." not in yaml.safe_dump(step), "the fetch step must reference no secret"


@pytest.mark.parametrize(("workflow", "job", "scope", "anchor"), CASES)
def test_fleet_scope_only_where_allowed(workflow: str, job: str, scope: str, anchor: str) -> None:
	run = _step(workflow, job, FETCH_STEP)["run"]
	if workflow in FLEET_WORKFLOWS:
		assert "--scope fleet" in run
		assert "--scope own" not in run
	else:
		assert "--scope own" in run
		assert "fleet" not in run


def test_fleet_scope_absent_from_other_workflows() -> None:
	for path in sorted(WORKFLOWS.glob("*.yml")):
		if path.name in FLEET_WORKFLOWS:
			continue
		assert "gh_app_read_token.sh\" fetch --scope fleet" not in path.read_text(encoding="utf-8"), path.name


@pytest.mark.parametrize(("workflow", "job", "scope", "anchor"), CASES)
def test_cleanup_step_contract(workflow: str, job: str, scope: str, anchor: str) -> None:
	step = _step(workflow, job, CLEANUP_STEP)
	cond = step["if"].strip()
	assert cond.startswith("always()"), cond
	assert CLEANUP_GATE in cond, cond
	assert step.get("continue-on-error") is True
	timeout = step.get("timeout-minutes")
	assert isinstance(timeout, int) and 0 < timeout <= 5
	assert f"${{GITHUB_WORKSPACE}}/{HELPER_REL}" in step["run"]
	assert " cleanup" in step["run"]
	assert "$(" not in step["run"]
	assert "env" not in step, "the cleanup step must carry no step-level env (job env still applies)"
	assert "secrets." not in yaml.safe_dump(step), "the cleanup step must reference no secret"


@pytest.mark.parametrize(("workflow", "job", "scope", "anchor"), CASES)
def test_job_switches_default_false(workflow: str, job: str, scope: str, anchor: str) -> None:
	env = _job(workflow, job)["env"]
	assert env["GH_APP_READ_ENABLED"] == "${{ vars.GH_APP_READ_ENABLED || 'false' }}"
	assert env["GH_RETRY_READ_ROUTING_ENABLED"] == "${{ vars.GH_RETRY_READ_ROUTING_ENABLED || 'false' }}"


@pytest.mark.parametrize(("workflow", "job", "scope", "anchor"), CASES)
def test_no_new_permission(workflow: str, job: str, scope: str, anchor: str) -> None:
	doc = _load(workflow)
	assert doc["permissions"].get("id-token") == "write", workflow
	if job == "collect-logs":
		assert doc["jobs"][job]["permissions"] == {"contents": "read", "actions": "read", "id-token": "write"}
	else:
		assert "permissions" not in doc["jobs"][job], (workflow, job)


def test_security_audit_wrapper_grants_id_token() -> None:
	doc = yaml.safe_load((REPO_ROOT / "workflow-templates" / "ai-security-audit.yml").read_text(encoding="utf-8"))
	perms = dict(doc.get("permissions") or {})
	for job in (doc.get("jobs") or {}).values():
		perms.update(job.get("permissions") or {})
	assert perms.get("id-token") == "write"


@pytest.mark.parametrize(("workflow", "job", "scope", "anchor"), CASES)
def test_no_step_sets_token_dir_in_env(workflow: str, job: str, scope: str, anchor: str) -> None:
	assert "GH_APP_READ_TOKEN_DIR" not in (_job(workflow, job).get("env") or {})
	for step in _job(workflow, job)["steps"]:
		assert "GH_APP_READ_TOKEN_DIR" not in (step.get("env") or {}), step.get("name")


@pytest.mark.parametrize("workflow", sorted({w for w, *_ in CASES}))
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


STEP_ARGS = [(w, j, FETCH_STEP, f"fetch --scope {s}") for w, j, s, _ in CASES] + [
	(w, j, CLEANUP_STEP, "cleanup") for w, j, _, _ in CASES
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


@pytest.mark.parametrize(("workflow", "job", "scope", "anchor"), CASES)
def test_real_helper_disabled_by_default_never_fails(
	workflow: str, job: str, scope: str, anchor: str, tmp_path: Path
) -> None:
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
