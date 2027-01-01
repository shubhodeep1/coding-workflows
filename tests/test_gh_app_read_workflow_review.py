"""Read-only GitHub App token fetch/cleanup steps in review_autofix.yml.

Issue #12553, Refs #12405 (docs/plans/github-app-read-allowance-plan.md,
Phase 3 steps 9-10). Every review job that sets GH_READ_TOKEN (job or step
env) fetches the token from its own verified support checkout and cleans it
up with always(). Structural tests pin the steps, their gates, the job
switches and the sparse lists; behavioural tests run each step body with a
stub helper.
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
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"
FETCH_STEP = "Fetch read-only GitHub App token"
CLEANUP_STEP = "Clean up read-only GitHub App token"
SIZE_GUARD = 480_000
SPARSE_PATHS = ("scripts/gh_app_read_token.sh", ".github/ai/claude_engine.json", "scripts/claude_engine.py")

# (job, anchor step the fetch follows, helper path, gate expression)
CASES = [
	(
		"gate",
		"Verify head-gate helper identity",
		".codex-head-gate-src/scripts/gh_app_read_token.sh",
		"env.HEAD_GATE_HELPER_VERIFIED == 'true'",
	),
	(
		"deterministic-skip-merge",
		"Checkout merge-base freshness helper",
		".codex-freshness-src/scripts/gh_app_read_token.sh",
		"steps.checkout_freshness_helper.outcome == 'success'",
	),
	(
		"codex-agent",
		"Stage workflow support files",
		".codex-workflow-src/scripts/gh_app_read_token.sh",
		"env.REVIEW_SUPPORT_SOURCE_VERIFIED_SHA != ''",
	),
]
JOBS = [c[0] for c in CASES]
SPARSE_CHECKOUT_STEPS = {
	"gate": "Checkout head-gate helper",
	"deterministic-skip-merge": "Checkout merge-base freshness helper",
}
CALLERS = {
	".github/workflows/internal-review.yml": "review",
	".github/workflows/review_rb_judge_dispatch.yml": "judge",
	"workflow-templates/ai-review.yml": "review",
}


def _load() -> dict:
	return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _job(job: str) -> dict:
	return _load()["jobs"][job]


def _step(job: str, name: str) -> dict:
	matches = [s for s in _job(job)["steps"] if s.get("name") == name]
	assert len(matches) == 1, (job, name, len(matches))
	return matches[0]


def _case(job: str) -> tuple[str, str, str, str]:
	return next(c for c in CASES if c[0] == job)


def test_jobs_with_gh_read_token_are_exactly_the_cases() -> None:
	found = set()
	for name, job in _load()["jobs"].items():
		if "GH_READ_TOKEN" in (job.get("env") or {}):
			found.add(name)
		for step in job.get("steps") or []:
			if "GH_READ_TOKEN" in (step.get("env") or {}):
				found.add(name)
	assert found == set(JOBS), "a job that sets GH_READ_TOKEN must fetch and clean up the App token"


@pytest.mark.parametrize(("job", "anchor", "helper", "gate"), CASES)
def test_steps_exist_in_order(job: str, anchor: str, helper: str, gate: str) -> None:
	names = [s.get("name") for s in _job(job)["steps"]]
	for name in (anchor, FETCH_STEP, CLEANUP_STEP):
		assert names.count(name) == 1, (job, name)
	a = names.index(anchor)
	fetch = names.index(FETCH_STEP)
	cleanup = names.index(CLEANUP_STEP)
	assert a < fetch < cleanup
	assert fetch == a + 1, "fetch must run right after the trusted support files are on disk"
	for later in names[cleanup + 1:]:
		assert re.fullmatch(r"Record GH_PAT budget at .+ end", later or ""), (job, later)


@pytest.mark.parametrize(("job", "anchor", "helper", "gate"), CASES)
def test_fetch_step_contract(job: str, anchor: str, helper: str, gate: str) -> None:
	step = _step(job, FETCH_STEP)
	assert step.get("continue-on-error") is True
	timeout = step.get("timeout-minutes")
	assert isinstance(timeout, int) and 0 < timeout <= 5
	assert gate in step["if"], (job, step["if"])
	run = step["run"]
	assert helper in run
	assert "fetch --scope own" in run
	assert "::notice::" in run
	assert "-L" in run, "a symlinked helper must be refused"
	# The helper prints ::add-mask:: on stdout; never capture it.
	assert "$(" not in run
	assert "env" not in step, "the fetch step must carry no secret or token"
	assert "secrets." not in yaml.safe_dump(step)


@pytest.mark.parametrize(("job", "anchor", "helper", "gate"), CASES)
def test_cleanup_step_contract(job: str, anchor: str, helper: str, gate: str) -> None:
	step = _step(job, CLEANUP_STEP)
	cond = step["if"].strip()
	assert cond.startswith("always()"), cond
	assert gate in cond, (job, cond)
	assert step.get("continue-on-error") is True
	timeout = step.get("timeout-minutes")
	assert isinstance(timeout, int) and 0 < timeout <= 5
	run = step["run"]
	assert helper in run
	assert " cleanup" in run
	assert "::notice::" in run
	assert "-L" in run
	assert "$(" not in run
	assert "env" not in step
	assert "secrets." not in yaml.safe_dump(step)


@pytest.mark.parametrize("job", JOBS)
def test_job_switches_default_false(job: str) -> None:
	env = _job(job)["env"]
	assert env["GH_APP_READ_ENABLED"] == "${{ vars.GH_APP_READ_ENABLED || 'false' }}"
	assert env["GH_RETRY_READ_ROUTING_ENABLED"] == "${{ vars.GH_RETRY_READ_ROUTING_ENABLED || 'false' }}"


@pytest.mark.parametrize(("job", "checkout_step"), sorted(SPARSE_CHECKOUT_STEPS.items()))
def test_sparse_checkout_carries_helper(job: str, checkout_step: str) -> None:
	sparse = _step(job, checkout_step)["with"]["sparse-checkout"].split()
	for path in SPARSE_PATHS:
		assert path in sparse, (job, path)


def test_no_new_permission_in_review_workflow() -> None:
	doc = _load()
	assert "permissions" not in doc, "reusable workflow inherits the caller's permissions"
	for job in JOBS:
		assert "permissions" not in doc["jobs"][job], job


@pytest.mark.parametrize(("caller", "job"), sorted(CALLERS.items()))
def test_callers_already_grant_id_token(caller: str, job: str) -> None:
	doc = yaml.safe_load((REPO_ROOT / caller).read_text(encoding="utf-8"))
	assert doc["permissions"].get("id-token") == "write", caller
	calling = doc["jobs"][job]
	assert "review_autofix.yml" in calling.get("uses", ""), (caller, job)
	assert "permissions" not in calling, (caller, job)


@pytest.mark.parametrize("job", JOBS)
def test_no_step_sets_token_dir_in_env(job: str) -> None:
	assert "GH_APP_READ_TOKEN_DIR" not in (_job(job).get("env") or {})
	for step in _job(job)["steps"]:
		assert "GH_APP_READ_TOKEN_DIR" not in (step.get("env") or {}), step.get("name")


def test_workflow_size_under_guard() -> None:
	assert WORKFLOW.stat().st_size < SIZE_GUARD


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


def _write_stub(workspace: Path, helper_rel: str, exit_code: int) -> Path:
	helper = workspace / helper_rel
	helper.parent.mkdir(parents=True, exist_ok=True)
	helper.write_text(
		"#!/usr/bin/env bash\n"
		f'printf "%s\\n" "$*" >> "{workspace}/calls"\n'
		f"exit {exit_code}\n",
		encoding="utf-8",
	)
	return helper


STEP_ARGS = [(c[0], c[2], FETCH_STEP, "fetch --scope own") for c in CASES] + [
	(c[0], c[2], CLEANUP_STEP, "cleanup") for c in CASES
]


@pytest.mark.parametrize(("job", "helper", "name", "expected_args"), STEP_ARGS)
def test_step_body_helper_absent(job: str, helper: str, name: str, expected_args: str, tmp_path: Path) -> None:
	result = _run_step(_step(job, name)["run"], tmp_path)
	assert result.returncode == 0, result.stderr
	assert "::notice::" in result.stdout
	assert not (tmp_path / "calls").exists()


@pytest.mark.parametrize(("job", "helper", "name", "expected_args"), STEP_ARGS)
@pytest.mark.parametrize("stub_exit", [0, 1])
def test_step_body_calls_helper(
	job: str, helper: str, name: str, expected_args: str, stub_exit: int, tmp_path: Path
) -> None:
	_write_stub(tmp_path, helper, stub_exit)
	result = _run_step(_step(job, name)["run"], tmp_path)
	assert result.returncode == 0, result.stderr
	assert (tmp_path / "calls").read_text(encoding="utf-8").splitlines() == [expected_args]


@pytest.mark.parametrize(("job", "helper", "name", "expected_args"), STEP_ARGS)
def test_step_body_refuses_symlinked_helper(
	job: str, helper: str, name: str, expected_args: str, tmp_path: Path
) -> None:
	real = _write_stub(tmp_path / "elsewhere", helper, 0)
	link = tmp_path / helper
	link.parent.mkdir(parents=True, exist_ok=True)
	link.symlink_to(real)
	result = _run_step(_step(job, name)["run"], tmp_path)
	assert result.returncode == 0, result.stderr
	assert "::notice::" in result.stdout
	assert not (tmp_path / "elsewhere" / "calls").exists()


@pytest.mark.parametrize("job", JOBS)
def test_real_helper_disabled_by_default_never_fails(job: str, tmp_path: Path) -> None:
	helper = tmp_path / _case(job)[2]
	helper.parent.mkdir(parents=True, exist_ok=True)
	shutil.copyfile(REPO_ROOT / "scripts" / "gh_app_read_token.sh", helper)
	for name in (FETCH_STEP, CLEANUP_STEP):
		result = _run_step(
			_step(job, name)["run"],
			tmp_path,
			{"GH_APP_READ_ENABLED": "false"},
		)
		assert result.returncode == 0, (name, result.stderr)
		assert "GH_APP_READ_TOKEN op=" in result.stdout + result.stderr
	assert not (tmp_path / "runner_temp" / "gh-app-read").exists()


@pytest.mark.parametrize("job", sorted(SPARSE_CHECKOUT_STEPS))
def test_enabled_fetch_resolves_route_from_sparse_files_only(job: str, tmp_path: Path) -> None:
	# The helper needs scripts/claude_engine.py to read the broker URL; with only
	# the sparse files staged, an enabled fetch must get past route resolution.
	root = tmp_path / _case(job)[2].split("/", 1)[0]
	for rel in SPARSE_PATHS:
		(root / rel).parent.mkdir(parents=True, exist_ok=True)
		shutil.copyfile(REPO_ROOT / rel, root / rel)
	# A failing curl stub keeps the run offline and past the curl_missing check.
	stub_bin = tmp_path / "stub_bin"
	stub_bin.mkdir()
	(stub_bin / "curl").write_text("#!/usr/bin/env bash\nexit 7\n", encoding="utf-8")
	(stub_bin / "curl").chmod(0o755)
	env = {"GH_APP_READ_ENABLED": "true", "ACTIONS_ID_TOKEN_REQUEST_URL": "http://127.0.0.1:9/oidc", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "dummy"}
	env["PATH"] = f"{stub_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}"
	result = _run_step(_step(job, FETCH_STEP)["run"], tmp_path, env)
	assert result.returncode == 0, result.stderr
	out = result.stdout + result.stderr
	assert "GH_APP_READ_TOKEN op=fetch" in out, out
	assert "reason=config_invalid" not in out and "reason=config_missing" not in out, out
	assert "reason=oidc_request_failed_000" in out, out
