"""Issue #10754: a review skipped for the identical-failure cap is not reported as passing.

The gate job posts a separate `ai-review/fingerprint-cap` check run with
conclusion `neutral` (AD-1 option A) through
scripts/review_autofix_step_fingerprint_cap_check_run.sh; `review /
codex-agent` is left as it is. The step fails open.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "review_autofix_step_fingerprint_cap_check_run.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "review_autofix.yml"
STEP_NAME = "Report fingerprint-cap skip as neutral check"
HEAD = "c9219a3da23e" + "0" * 28
CALLERS = (
	"workflow-templates/ai-review.yml",
	"workflow-templates/review_rb_judge_dispatch.yml",
	".github/workflows/internal-review.yml",
	".github/workflows/review_rb_judge_dispatch.yml",
)

FAKE_GH = """#!/usr/bin/env bash
printf '%s\\n' "$@" >> "${FAKE_GH_LOG}"
printf '%s\\n' '--END--' >> "${FAKE_GH_LOG}"
case "${FAKE_GH_MODE:-ok}" in
  ok) echo '{"id": 1}' ;;
  forbidden) echo 'gh: Resource not accessible by integration (HTTP 403)' >&2; exit 1 ;;
  *) echo 'gh: Server Error (HTTP 502)' >&2; exit 1 ;;
esac
"""


def _run(tmp_path: Path, **env_extra: str) -> tuple[subprocess.CompletedProcess, list[str]]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text(FAKE_GH, encoding="utf-8")
	gh.chmod(0o755)
	log = tmp_path / "gh.log"
	env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_GH_LOG=str(log))
	env.pop("REVIEW_FINGERPRINT_CAP_CHECK_RUN_ENABLED", None)
	env.update(
		REPOSITORY="o/r", PR_NUMBER="99", PR_HEAD_SHA=HEAD,
		FINGERPRINT_CAP_REASON="review_editor_sandbox_path_excluded", FINGERPRINT_CAP_FP="885381e1e9e3abcd",
		FINGERPRINT_CAP_NON_RETRYABLE="true", RUN_URL="https://github.com/o/r/actions/runs/47618782048",
	)
	env.update(env_extra)
	# The step sources the script; `bash -c 'source ...'` runs it the same way.
	result = subprocess.run(["bash", "-c", f'source "{SCRIPT}"; echo AFTER_SOURCE'], capture_output=True, text=True, env=env, check=False)
	args = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
	return result, args


def test_posts_neutral_check_run_on_pr_head(tmp_path: Path) -> None:
	result, args = _run(tmp_path)
	assert result.returncode == 0, result.stderr
	assert args[:3] == ["api", "-X", "POST"] and "repos/o/r/check-runs" in args
	for field in (
		"name=ai-review/fingerprint-cap", f"head_sha={HEAD}", "status=completed", "conclusion=neutral",
		"output[title]=Review skipped: identical-failure cap", "details_url=https://github.com/o/r/actions/runs/47618782048",
	):
		assert field in args, field
	summary = next(arg for arg in args if arg.startswith("output[summary]="))
	assert "review_editor_sandbox_path_excluded" in summary and "non_retryable: true" in summary
	assert "885381e1e9e3" in summary and "885381e1e9e3abcd" not in summary
	assert "A push (new head) resets the cap" in summary
	assert args.count("--END--") == 1
	assert "REVIEW_FINGERPRINT_CAP_CHECK outcome=posted pr=99 head=c9219a3da23e reason=review_editor_sandbox_path_excluded" in result.stdout
	# The sourced script ends the step itself (exit 0).
	assert "AFTER_SOURCE" not in result.stdout


def test_missing_permission_fails_open(tmp_path: Path) -> None:
	result, args = _run(tmp_path, FAKE_GH_MODE="forbidden")
	assert result.returncode == 0, result.stderr
	assert "::warning::REVIEW_FINGERPRINT_CAP_CHECK outcome=permission_missing pr=99 head=c9219a3da23e" in result.stdout
	assert args.count("--END--") == 1


def test_other_failure_fails_open(tmp_path: Path) -> None:
	result, _ = _run(tmp_path, FAKE_GH_MODE="error")
	assert result.returncode == 0, result.stderr
	assert "outcome=failed pr=99" in result.stdout


def test_switch_off_and_invalid_input_make_no_call(tmp_path: Path) -> None:
	result, args = _run(tmp_path, REVIEW_FINGERPRINT_CAP_CHECK_RUN_ENABLED="false")
	assert result.returncode == 0 and args == []
	assert "REVIEW_FINGERPRINT_CAP_CHECK outcome=disabled pr=99" in result.stdout
	for bad in ({"PR_HEAD_SHA": "abc"}, {"REPOSITORY": "o/r;rm"}):
		result, args = _run(tmp_path, **bad)
		assert result.returncode == 0 and args == []
		assert "outcome=skip reason=invalid_input" in result.stdout


def test_gate_job_step_contract() -> None:
	yaml = pytest.importorskip("yaml")
	raw = WORKFLOW.read_text(encoding="utf-8")
	workflow = yaml.safe_load(raw)
	gate_steps = workflow["jobs"]["gate"]["steps"]
	names = [step.get("name") for step in gate_steps]
	assert STEP_NAME in names
	assert names.index("Evaluate review gate") + 1 == names.index(STEP_NAME)
	step = gate_steps[names.index(STEP_NAME)]
	assert step["if"] == "${{ steps.evaluate.outputs.skip_reason == 'fingerprint_cap' }}"
	assert step["continue-on-error"] is True
	assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
	assert step["env"]["PR_HEAD_SHA"] == "${{ steps.evaluate.outputs.head_sha }}"
	assert step["env"]["REVIEW_FINGERPRINT_CAP_CHECK_RUN_ENABLED"] == "${{ vars.REVIEW_FINGERPRINT_CAP_CHECK_RUN_ENABLED || 'true' }}"
	run = step["run"]
	assert ".codex-head-gate-src/scripts/review_autofix_step_fingerprint_cap_check_run.sh" in run
	assert '[ "${HEAD_GATE_HELPER_VERIFIED:-false}" != "true" ]' in run
	assert "SUPPORT_SCRIPTS_DIR" not in run and ".codex-workflow-src" not in run and "${{" not in run
	sparse = gate_steps[names.index("Checkout head-gate helper")]["with"]["sparse-checkout"].split()
	assert "scripts/review_autofix_step_fingerprint_cap_check_run.sh" in sparse
	# A missing script must not fail the gate: the verify step does not require it.
	verify = gate_steps[names.index("Verify head-gate helper identity")]["run"]
	assert "review_autofix_step_fingerprint_cap_check_run.sh" not in verify
	# No new job and no job-level permissions on the review jobs (AD-1).
	for job_id in ("gate", "codex-agent"):
		assert "permissions" not in workflow["jobs"][job_id], job_id
	assert "permissions" not in workflow
	# The repository guard (tests/test_workflow_file_size_limit.py).
	assert len(raw.encode("utf-8")) < 480_000


def test_every_caller_grants_checks_write() -> None:
	yaml = pytest.importorskip("yaml")
	for path in CALLERS:
		workflow = yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))
		assert workflow["permissions"].get("checks") == "write", path
