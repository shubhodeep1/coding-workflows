#!/usr/bin/env python3
"""Contract for the consumer plan activation gates lint (issue #12840, Refs #12770).

`.github/workflows/lint_plan_activation_gates.yml` is a consumer-only reusable
workflow: it checks out the coding-workflows support source at the wrapper's
pinned commit into `.codex-workflow-src`, checks out the caller at full depth
and runs `scripts/lint_plan_activation_gates.py --base-ref origin/<base ref>`.
`workflow-templates/ai-lint-plan-activation-gates.yml` calls it only on pull
requests that touch docs/plans/**.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "lint_plan_activation_gates.yml"
TEMPLATE = ROOT / "workflow-templates" / "ai-lint-plan-activation-gates.yml"
PROFILES_DIR = ROOT / "workflow-templates" / "profiles"
SUPPORT_REPO = "shubhodeep1/coding-workflows"
SUPPORT_PATH = ".codex-workflow-src"
JOB_ID = "lint-plan-activation-gates"
LINT_COMMAND = 'python3 .codex-workflow-src/scripts/lint_plan_activation_gates.py --base-ref "origin/${LINT_PAG_BASE_REF}"'


def _load(path: Path) -> dict:
	return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _triggers(doc: dict) -> dict:
	# PyYAML reads an unquoted `on:` key as True.
	on = doc.get("on", doc.get(True))
	return on if isinstance(on, dict) else {}


def _job() -> dict:
	return _load(WORKFLOW)["jobs"][JOB_ID]


def _steps() -> list[dict]:
	return _job()["steps"]


def _step(name: str) -> dict:
	matches = [step for step in _steps() if step.get("name") == name]
	assert len(matches) == 1, (name, [step.get("name") for step in _steps()])
	return matches[0]


def test_reusable_workflow_is_workflow_call_only_with_optional_gh_pat() -> None:
	doc = _load(WORKFLOW)
	triggers = _triggers(doc)
	assert set(triggers) == {"workflow_call"}, triggers
	call = triggers["workflow_call"] or {}
	assert call.get("secrets") == {"GH_PAT": {"required": False}}, call
	assert "inputs" not in call, call
	assert list(doc["jobs"]) == [JOB_ID], list(doc["jobs"])


def test_reusable_workflow_is_read_only_short_and_coalesced() -> None:
	doc = _load(WORKFLOW)
	assert doc.get("permissions") == {"contents": "read"}, doc.get("permissions")
	job = _job()
	assert "permissions" not in job
	assert isinstance(job.get("timeout-minutes"), int) and job["timeout-minutes"] <= 10, job.get("timeout-minutes")
	concurrency = job.get("concurrency") or {}
	assert concurrency.get("cancel-in-progress") is True, concurrency
	assert str(concurrency.get("group", "")).startswith("lint-plan-activation-gates-"), concurrency
	assert "ubuntu-26.04" in str(job.get("runs-on")), job.get("runs-on")
	assert "PIPELINE_RUNS_ON" not in WORKFLOW.read_text(encoding="utf-8")


def test_support_checkout_follows_the_pin_and_is_verified() -> None:
	steps = _steps()
	names = [step.get("name") for step in steps]
	resolve = _step("Resolve workflow support ref")
	assert resolve["env"]["SUPPORT_REF_WORKFLOW_JOB_JSON"] == "${{ toJSON(job) }}"
	assert r"^shubhodeep1/coding-workflows/\.github/workflows/lint_plan_activation_gates\.yml@[0-9a-f]{40}$" in resolve["run"]
	primary = _step("Checkout workflow support source")
	fallback = _step("Checkout workflow support source fallback")
	for step in (primary, fallback):
		assert str(step["uses"]).startswith("actions/checkout@"), step
		with_ = step["with"]
		assert with_["repository"] == SUPPORT_REPO, with_
		assert with_["path"] == SUPPORT_PATH, with_
		assert with_["persist-credentials"] is False, with_
	assert primary["id"] == "checkout_support_source"
	assert primary["continue-on-error"] is True
	assert primary["with"]["ref"] == "${{ env.SCRIPT_REF }}"
	assert fallback["with"]["ref"] == "main"
	assert "env.SCRIPT_REF == 'stable'" in fallback["if"], fallback["if"]
	# The first later step that reads the support checkout verifies the pinned HEAD.
	after = steps[names.index("Checkout workflow support source fallback") + 1:]
	reader = next(step for step in after if SUPPORT_PATH in str(step.get("run", "")))
	assert reader["name"] == "Ensure workflow support source checkout", reader["name"]
	assert "=~ ^[0-9a-f]{40}$ ]]" in reader["run"]
	assert "git -C .codex-workflow-src rev-parse HEAD" in reader["run"]
	assert "scripts/lint_plan_activation_gates.py" in reader["run"]


def test_caller_checkout_is_full_depth_in_the_default_path() -> None:
	caller = _step("Checkout caller repository")
	with_ = caller["with"]
	assert str(caller["uses"]).startswith("actions/checkout@")
	assert with_.get("fetch-depth") == 0, with_
	assert with_.get("persist-credentials") is False, with_
	assert "path" not in with_ and "repository" not in with_, with_
	names = [step.get("name") for step in _steps()]
	# The root checkout runs first: run later, it would clean the workspace and
	# delete the .codex-workflow-src support clone before the lint step.
	assert (
		names.index("Checkout caller repository")
		< names.index("Checkout workflow support source")
		< names.index("Checkout workflow support source fallback")
		< names.index("Ensure workflow support source checkout")
		< names.index("Lint plan activation gates")
	), names


def test_lint_step_passes_the_base_ref_through_env_only() -> None:
	lint = _step("Lint plan activation gates")
	assert lint["env"]["LINT_PAG_BASE_REF"] == "${{ github.base_ref }}"
	assert LINT_COMMAND in lint["run"]
	for step in _steps():
		assert "${{" not in str(step.get("run", "")), step.get("name")


def _run_lint_body(base_ref: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	fake = bin_dir / "python3"
	fake.write_text('#!/usr/bin/env bash\necho "FAKE_LINT $*"\nexit "${FAKE_LINT_RC:-0}"\n', encoding="utf-8")
	fake.chmod(0o755)
	env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}", "LINT_PAG_BASE_REF": base_ref}
	return subprocess.run(["bash", "-c", _step("Lint plan activation gates")["run"]], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=30)


def test_lint_step_skips_without_a_base_ref_and_fails_closed_on_a_bad_one(tmp_path: Path) -> None:
	res = _run_lint_body("", tmp_path)
	assert res.returncode == 0 and "::notice::" in res.stdout and "FAKE_LINT" not in res.stdout, res.stdout + res.stderr
	# A leading "-" is harmless: the origin/ prefix keeps it from reading as an option.
	for bad in ("main..evil", "a b", "main;rm", "$(id)"):
		res = _run_lint_body(bad, tmp_path)
		assert res.returncode == 1, (bad, res.stdout + res.stderr)
		assert "::error::" in res.stdout and "FAKE_LINT" not in res.stdout, (bad, res.stdout)
	res = _run_lint_body("release/1.2", tmp_path)
	assert res.returncode == 0, res.stdout + res.stderr
	assert "FAKE_LINT .codex-workflow-src/scripts/lint_plan_activation_gates.py --base-ref origin/release/1.2" in res.stdout, res.stdout


def test_consumer_wrapper_runs_only_on_plan_pull_requests() -> None:
	text = TEMPLATE.read_text(encoding="utf-8")
	assert text.startswith(
		"# IMPORTANT: This file is managed by coding-workflows and will be overwritten\n"
		"# by the update process. Do not add custom logic here.\n"
	), text[:200]
	doc = _load(TEMPLATE)
	triggers = _triggers(doc)
	assert set(triggers) == {"pull_request"}, triggers
	assert triggers["pull_request"] == {"paths": ["docs/plans/**"]}, triggers
	assert doc.get("permissions") == {"contents": "read"}, doc.get("permissions")
	assert "concurrency" not in doc
	jobs = doc["jobs"]
	assert len(jobs) == 1, jobs
	(job,) = jobs.values()
	assert job["uses"] == f"{SUPPORT_REPO}/.github/workflows/lint_plan_activation_gates.yml@stable", job["uses"]
	assert job.get("secrets") == {"GH_PAT": "${{ secrets.GH_PAT }}"}, job.get("secrets")
	assert "secrets: inherit" not in text
	assert "runs-on" not in job


def test_wrapper_is_in_the_full_profile_only_and_has_no_internal_caller() -> None:
	def manifest(name: str) -> set[str]:
		return {line.strip() for line in (PROFILES_DIR / name).read_text(encoding="utf-8").splitlines() if line.strip()}

	assert TEMPLATE.name in manifest("full.txt")
	assert TEMPLATE.name not in manifest("core.txt")
	assert TEMPLATE.name not in manifest("standard.txt")
	assert not (ROOT / ".github" / "workflows" / "internal-lint-plan-activation-gates.yml").exists()
