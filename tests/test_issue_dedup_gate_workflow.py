""".github/workflows/issue_dedup_gate.yml: the reusable duplicate-issue gate (docs/plans/issue-dedup-gate-plan.md, Phase 1).

Text checks run everywhere; the structural checks parse the YAML when PyYAML
is installed.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "issue_dedup_gate.yml"
BROKER = REPO_ROOT / "tools" / "claude-pool-broker" / "src" / "index.ts"
SMOKE = REPO_ROOT / ".github" / "workflows" / "claude-engine-smoke.yml"
TEXT = WORKFLOW.read_text(encoding="utf-8")
# coding-workflows' own overflow branch (CW_DO_OVERFLOW); tests/test_cw_do_overflow_contract.py pins it byte-for-byte on every job.
CW_OVERFLOW_BRANCH = "(vars.CW_DO_OVERFLOW == 'true' && github.repository == 'shubhodeep1/coding-workflows' && github.run_attempt == '1' && (!github.event.pull_request || github.event.pull_request.head.repo.full_name == github.repository) && format('do-runner-ci-{0}', github.run_id))"


def _yaml():
	yaml = pytest.importorskip("yaml")
	return yaml.safe_load(TEXT)


def _on(data: dict) -> dict:
	# PyYAML reads a bare `on:` key as True; the file quotes it.
	return data.get("on", data.get(True))


def test_workflow_call_only() -> None:
	data = _yaml()
	assert list(_on(data)) == ["workflow_call"]
	inputs = _on(data)["workflow_call"]["inputs"]
	assert set(inputs) == {"candidates_json", "target_repository", "mode", "support_ref", "enrichment_schema"}
	assert inputs["mode"]["default"] == "dedup"
	assert inputs["enrichment_schema"]["required"] is False
	assert inputs["enrichment_schema"]["type"] == "string"
	assert inputs["enrichment_schema"]["default"] == ""
	assert _on(data)["workflow_call"]["outputs"]["verdicts_json"]["value"] == "${{ jobs.gate.outputs.verdicts_json }}"


def test_trigger_text_is_workflow_call_only() -> None:
	block = TEXT.split('"on":', 1)[1].split("\npermissions:", 1)[0]
	triggers = re.findall(r"^  ([a-z_]+):", block, flags=re.MULTILINE)
	assert triggers == ["workflow_call"]


def test_permissions_are_exact() -> None:
	data = _yaml()
	assert data["permissions"] == {"contents": "read", "issues": "read", "pull-requests": "read", "id-token": "write"}
	assert "permissions" not in data["jobs"]["gate"]


def test_no_secrets() -> None:
	assert not re.search(r"^\s*secrets:", TEXT, flags=re.MULTILINE)
	assert "secrets." not in TEXT
	assert "inherit" not in TEXT


def test_single_gate_job_with_30_minute_timeout() -> None:
	data = _yaml()
	assert list(data["jobs"]) == ["gate"]
	job = data["jobs"]["gate"]
	assert job["timeout-minutes"] == 30
	assert job["runs-on"] == "${{ vars.PIPELINE_RUNS_ON == 'do-runner' && 'do-runner' || " + CW_OVERFLOW_BRANCH + " || 'ubuntu-latest' }}"
	assert job["outputs"]["verdicts_json"] == "${{ steps.gate.outputs.verdicts_json }}"


def test_support_checkout_does_not_persist_credentials() -> None:
	steps = _yaml()["jobs"]["gate"]["steps"]
	checkouts = [step for step in steps if str(step.get("uses", "")).startswith("actions/checkout@")]
	assert len(checkouts) == 1
	with_ = checkouts[0]["with"]
	assert with_["repository"] == "shubhodeep1/coding-workflows"
	assert with_["path"] == ".codex-workflow-src"
	assert with_["persist-credentials"] is False
	assert with_["ref"] == "${{ steps.resolve_support.outputs.support_sha }}"


def test_engine_policy_is_fixed_and_never_codex() -> None:
	env = _yaml()["env"]
	assert env["AI_ENGINE_FALLBACK_POLICY"] == "capacity"
	assert env["CLAUDE_POOL_CAPACITY_WAIT_ENABLED"] == "false"
	assert env["ISSUE_DEDUP_GATE_ENABLED"] == "${{ vars.ISSUE_DEDUP_GATE_ENABLED || 'true' }}"
	assert env["ISSUE_DEDUP_GATE_MAX_HOLD_HOURS"] == "${{ vars.ISSUE_DEDUP_GATE_MAX_HOLD_HOURS || '6' }}"
	assert env["ISSUE_DEDUP_GATE_MAX_READ_ROUNDS"] == "${{ vars.ISSUE_DEDUP_GATE_MAX_READ_ROUNDS || '3' }}"
	assert env["ISSUE_DEDUP_GATE_TIMEOUT_SECONDS"] == "${{ vars.ISSUE_DEDUP_GATE_TIMEOUT_SECONDS || '600' }}"
	assert "install-codex" not in TEXT
	assert "claude_run_selected" not in TEXT
	assert "ai_engine_fallback_report" not in TEXT


def test_pool_steps_do_not_fail_the_job() -> None:
	steps = _yaml()["jobs"]["gate"]["steps"]
	by_name = {step.get("name"): step for step in steps}
	for name, action in (("Install Claude Code CLI", "install-claude"), ("Resolve Claude credential", "claude-pool-token")):
		assert by_name[name]["continue-on-error"] is True
		assert by_name[name]["uses"] == f"./.codex-workflow-src/.github/actions/{action}"


def test_inputs_are_validated_and_both_modes_are_accepted() -> None:
	# dedup_and_enrich is implemented (issue #11532); any other mode still fails the job.
	assert "            dedup|dedup_and_enrich) ;;\n" in TEXT
	assert 'echo "::error::issue_dedup_gate: mode must be dedup or dedup_and_enrich."; exit 1' in TEXT
	assert "is reserved" not in TEXT
	assert '"${TARGET_REPOSITORY,,}" != "${CALLER_REPOSITORY,,}"' in TEXT
	assert '[[ ! "${SUPPORT_REF}" =~ ^[0-9a-f]{40}$ ]] || [ "${SUPPORT_REF}" != "${support_sha}" ]' in TEXT


def test_untrusted_inputs_reach_the_shell_only_through_env() -> None:
	for name in ("candidates_json", "target_repository", "mode", "support_ref", "enrichment_schema"):
		for line in TEXT.splitlines():
			if f"inputs.{name}" in line:
				assert re.match(r"^\s+[A-Z_]+: \$\{\{ inputs\." + name + r" \}\}$", line), line


def test_gate_step_runs_the_check() -> None:
	run = next(step for step in _yaml()["jobs"]["gate"]["steps"] if step.get("id") == "gate")
	assert run["env"]["GH_TOKEN"] == "${{ github.token }}"
	assert 'python3 -I -B "${GITHUB_WORKSPACE}/.codex-workflow-src/scripts/issue_dedup_gate.py" check' in run["run"]
	assert "--creator auto_heal" in run["run"]
	assert '--target-repository "${TARGET_REPOSITORY}"' in run["run"]


def test_enrichment_schema_file_is_passed_only_in_enrich_mode() -> None:
	run = next(step for step in _yaml()["jobs"]["gate"]["steps"] if step.get("id") == "gate")
	assert run["env"]["ENRICHMENT_SCHEMA"] == "${{ inputs.enrichment_schema }}"
	body = run["run"]
	assert "enrichment_args=()" in body
	block = body.split('if [ "${GATE_MODE}" = "dedup_and_enrich" ]; then', 1)[1].split("fi\n", 1)[0]
	assert "printf '%s' \"${ENRICHMENT_SCHEMA}\" > \"${gate_dir}/enrichment_schema.json\"" in block
	assert 'enrichment_args=(--enrichment-schema-file "${gate_dir}/enrichment_schema.json")' in block
	assert body.count("--enrichment-schema-file") == 1
	assert body.count('"${enrichment_args[@]}"') == 1
	assert "${{" not in body


def test_present_in_the_broker_allowlist() -> None:
	text = BROKER.read_text(encoding="utf-8")
	block = text.split("export const ALLOWED_WORKFLOW_FILES", 1)[1].split("]);", 1)[0]
	assert '"issue_dedup_gate.yml"' in block


def test_not_propagated_to_consumers() -> None:
	templates = REPO_ROOT / "workflow-templates"
	for path in templates.rglob("*"):
		if path.is_file() and path.suffix in (".yml", ".yaml", ".json"):
			assert "issue_dedup_gate" not in path.read_text(encoding="utf-8", errors="replace"), path


def test_smoke_probe_is_read_leg_only_and_uses_the_fixture() -> None:
	text = SMOKE.read_text(encoding="utf-8")
	assert "      issue_dedup_gate:\n" in text
	assert "if: steps.credential.outputs.available == 'true' && matrix.profile == 'read' && inputs.issue_dedup_gate" in text
	assert "--api-fixture tests/fixtures/issue_dedup_gate/api_responses.json" in text
	assert "SMOKE issue_dedup_gate ok decisions=" in text
