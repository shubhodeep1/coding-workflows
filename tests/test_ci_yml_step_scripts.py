"""`ci.yml` step bodies moved into `scripts/ci_*.sh` (#11334).

`ci.yml` kept growing towards the 430,000-byte contract-test ceiling
(`scripts/ci_budget_watch.py`), so seven self-contained step bodies moved out
verbatim, following #11186: each step keeps its `name:`, `if:` and `env:` and
runs its script from the job's own checkout with a one-line `run:`. These
tests stop a later change from inlining a body again or dropping a condition.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
CI = ROOT / ".github" / "workflows" / "ci.yml"

AGENTS_IF = (
	"(github.event_name == 'pull_request' && !(github.event.pull_request.head.repo.full_name == github.repository"
	" && github.base_ref == github.event.repository.default_branch"
	" && (startsWith(github.head_ref, 'orchestrator/project-') || startsWith(github.head_ref, 'auto/forward-merge-stable-'))))"
	" || (github.event_name == 'workflow_dispatch' && !inputs.runner_image)"
)
PREPARE_IF = (
	"(github.event_name == 'pull_request' && github.base_ref != 'stable')"
	" || (github.event_name == 'push' && startsWith(github.ref, 'refs/heads/orchestrator/project-'))"
	" || (github.event_name == 'workflow_dispatch' && env.CI_FINAL_PR_BASE_REF != 'stable')"
)
PREPARE_ENV = {
	"PR_BASE_SHA": "${{ github.event.pull_request.base.sha || env.CI_FINAL_PR_BASE_SHA }}",
	"PUSH_BEFORE_SHA": "${{ github.event.before }}",
	"PYTHONDONTWRITEBYTECODE": "1",
}

# (job id, step name, script, expected if, expected env, fragments the script keeps)
MOVED_STEPS = [
	(
		"static-checks", "agents.md direct-edit check (CLAUDE.md §30)", "ci_agents_md_direct_edit_check.sh",
		AGENTS_IF,
		{"FINAL_CI_PR_NUMBER": "${{ github.event_name == 'workflow_dispatch' && inputs.pr_number || '' }}", "GH_TOKEN": "${{ github.token }}"},
		["^[1-9][0-9]*$", "CI_FINAL_MERGE_REF_LOCAL_MERGE", "scripts/check_agents_md_direct_edits.py"],
	),
	(
		"static-checks", "Actionlint — reusable workflows and consumer templates", "ci_actionlint_workflows.sh",
		None, None,
		["actionlint -shellcheck=", "files=(.github/workflows/*.yml workflow-templates/*.yml)"],
	),
	(
		"static-checks", "Python syntax check", "ci_python_syntax_check.sh",
		None, None,
		["python3 -m py_compile scripts/workflow_failure_heal.py", "py_compile tests/test_e2e_editor_smoke_canary.py"],
	),
	(
		"static-checks", "ShellCheck static analysis", "ci_shellcheck_scripts.sh",
		None, None,
		["Issue #6680", "shellcheck-py==0.10.0.1", "--severity=error", "scripts/*.sh .claude/hooks/*.sh workflow-templates/.claude/hooks/*.sh"],
	),
	(
		"tests-hooks-and-orchestrator", "Prepare template-only PR live copies for parity tests", "ci_prepare_template_live_copies.sh",
		PREPARE_IF, PREPARE_ENV,
		["since #7283", "git merge-base HEAD origin/main", "--keep-committed-security-paths"],
	),
	(
		"tests-system-python", "Prepare template-only PR live copies for system-Python tests", "ci_prepare_template_live_copies.sh",
		PREPARE_IF, PREPARE_ENV,
		["since #7283", "git merge-base HEAD origin/main", "--keep-committed-security-paths"],
	),
	(
		"tests-release-and-log-analysis", "AI label sync dry-run smoke", "ci_ai_label_sync_smoke.sh",
		None, {"GH_TOKEN": "${{ github.token }}"},
		["python3 - <<'PY'", "\nPY\n", "100-character limit", "sys.exit(1)", "\" \".join(str(error.get(\"label\""],
	),
]


def _step(job: str, name: str) -> dict:
	jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
	matches = [step for step in jobs[job]["steps"] if step.get("name") == name]
	assert len(matches) == 1, f"{job}: expected one step named {name!r}"
	return matches[0]


@pytest.mark.parametrize(("job", "name", "script", "expected_if", "expected_env", "fragments"), MOVED_STEPS, ids=[entry[1] for entry in MOVED_STEPS])
def test_moved_step_runs_its_script_and_keeps_its_conditions(job, name, script, expected_if, expected_env, fragments) -> None:
	step = _step(job, name)
	assert step["run"].strip() == f"bash scripts/{script}"
	assert step.get("if") == expected_if
	assert step.get("env") == expected_env
	assert set(step) <= {"name", "if", "env", "run"}


@pytest.mark.parametrize("script,fragments", sorted({(entry[2], tuple(entry[5])) for entry in MOVED_STEPS}))
def test_moved_script_is_executable_strict_and_complete(script, fragments) -> None:
	path = ROOT / "scripts" / script
	text = path.read_text(encoding="utf-8")
	assert os.access(path, os.X_OK), f"{script} is not executable"
	assert text.startswith("#!/usr/bin/env bash\n")
	# `bash <file>` does not inherit the step shell's -e.
	assert "\nset -euo pipefail\n" in text
	assert "#11334" in text.split("set -euo pipefail", 1)[0]
	# GitHub does not substitute expressions inside a script file.
	assert "${{" not in text
	for fragment in fragments:
		assert fragment in text, f"{script} lost {fragment!r}"


def test_both_prepare_steps_share_one_script() -> None:
	runs = {
		_step(job, name)["run"].strip()
		for job, name in (
			("tests-hooks-and-orchestrator", "Prepare template-only PR live copies for parity tests"),
			("tests-system-python", "Prepare template-only PR live copies for system-Python tests"),
		)
	}
	assert runs == {"bash scripts/ci_prepare_template_live_copies.sh"}


def test_label_smoke_contract_comment_stays_in_the_workflow() -> None:
	text = CI.read_text(encoding="utf-8")
	block = text.split("- name: AI label sync dry-run smoke\n", 1)[1].split("\n      - name:", 1)[0]
	assert "# Only label-contract defects fail this step" in block
	assert "run: bash scripts/ci_ai_label_sync_smoke.sh" in block
