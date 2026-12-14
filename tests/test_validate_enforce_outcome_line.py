#!/usr/bin/env python3
"""Contract: validate.yml `Enforce validation outcome` prints VALIDATE_ENFORCE.

Issue #11194 (workflow-optimization 2026-12-11, finding R1): the failing step
only printed a human-readable line, so its log had no machine-readable
category. Before each failing exit the step now prints
`VALIDATE_ENFORCE outcome=fail status=<s> raw_status=<r>` with each value
defaulted to `missing` and sanitized to `[a-z_]{1,32}`. Exit codes (0 pass,
2 harness_error, 1 otherwise) and the step's name/if/env stay unchanged.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent
VALIDATE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "validate.yml"
STEP_NAME = "Enforce validation outcome"
EXPECTED_IF = "env.CLAUDE_CAPACITY_WAIT != 'true' && (always())"
EXPECTED_ENV = {
	"VALIDATION_STATUS": "${{ steps.collect_status.outputs.status }}",
	"VALIDATION_RAW_STATUS": "${{ steps.collect_status.outputs.raw_status }}",
}
WORKFLOW_SIZE_GUARD_BYTES = 480_000
LINE_RE = re.compile(
	r"^VALIDATE_ENFORCE outcome=fail status=(?P<status>[a-z_]{1,32}) raw_status=(?P<raw>[a-z_]{1,32})$"
)


def _step() -> dict[str, object]:
	doc = yaml.safe_load(VALIDATE_WORKFLOW.read_text(encoding="utf-8"))
	steps = doc["jobs"]["validate"]["steps"]
	matches = [step for step in steps if isinstance(step, dict) and step.get("name") == STEP_NAME]
	assert len(matches) == 1, f"expected exactly one {STEP_NAME!r} step"
	return matches[0]


def _run(tmp_path: Path, status: str, raw_status: str) -> subprocess.CompletedProcess[str]:
	run_text = _step().get("run")
	assert isinstance(run_text, str)
	return subprocess.run(
		["bash", "-c", run_text],
		cwd=str(tmp_path),
		env={
			"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
			"VALIDATION_STATUS": status,
			"VALIDATION_RAW_STATUS": raw_status,
		},
		capture_output=True,
		text=True,
		check=False,
	)


def _enforce_lines(result: subprocess.CompletedProcess[str]) -> list[str]:
	combined = result.stdout + result.stderr
	return [line for line in combined.splitlines() if "VALIDATE_ENFORCE" in line]


def test_pass_is_silent(tmp_path: Path) -> None:
	result = _run(tmp_path, "pass", "pass")
	assert result.returncode == 0, result.stderr
	assert "VALIDATE_ENFORCE" not in result.stdout
	assert "VALIDATE_ENFORCE" not in result.stderr


def test_fail_prints_line_and_exits_1(tmp_path: Path) -> None:
	result = _run(tmp_path, "fail", "fail")
	assert result.returncode == 1, result.stderr
	assert _enforce_lines(result) == ["VALIDATE_ENFORCE outcome=fail status=fail raw_status=fail"]
	assert "Validation did not pass." in result.stdout.splitlines()


def test_harness_error_prints_line_and_exits_2(tmp_path: Path) -> None:
	result = _run(tmp_path, "error", "harness_error")
	assert result.returncode == 2, result.stderr
	lines = _enforce_lines(result)
	assert len(lines) == 1
	assert lines[0] == "VALIDATE_ENFORCE outcome=fail status=error raw_status=harness_error"
	assert "Validation did not pass (harness error)." in result.stdout.splitlines()
	assert "Validation did not pass." not in result.stdout.splitlines()


def test_not_initialized_still_exits_1(tmp_path: Path) -> None:
	result = _run(tmp_path, "error", "not_initialized")
	assert result.returncode == 1, result.stderr
	assert _enforce_lines(result) == [
		"VALIDATE_ENFORCE outcome=fail status=error raw_status=not_initialized"
	]


def test_empty_values_report_missing(tmp_path: Path) -> None:
	result = _run(tmp_path, "", "")
	assert result.returncode == 1, result.stderr
	assert _enforce_lines(result) == ["VALIDATE_ENFORCE outcome=fail status=missing raw_status=missing"]


def test_injected_values_are_sanitized(tmp_path: Path) -> None:
	result = _run(tmp_path, "a b;rm", "$(id)\n::add-mask::x%0A")
	assert result.returncode == 1, result.stderr
	lines = _enforce_lines(result)
	assert len(lines) == 1, lines
	match = LINE_RE.match(lines[0])
	assert match is not None, lines[0]
	assert match.group("status") == "a_b_rm"
	assert "::" not in result.stdout
	assert "uid=" not in result.stdout


def test_long_values_are_cut_to_32_chars(tmp_path: Path) -> None:
	long_value = "x" * 40
	result = _run(tmp_path, long_value, "Y" * 40)
	assert result.returncode == 1, result.stderr
	lines = _enforce_lines(result)
	assert len(lines) == 1
	match = LINE_RE.match(lines[0])
	assert match is not None, lines[0]
	assert match.group("status") == "x" * 32
	assert match.group("raw") == "_" * 32


def test_step_identity_unchanged() -> None:
	step = _step()
	assert step.get("if") == EXPECTED_IF
	assert step.get("env") == EXPECTED_ENV
	assert "id" not in step


def test_validate_workflow_under_size_guard() -> None:
	assert VALIDATE_WORKFLOW.stat().st_size < WORKFLOW_SIZE_GUARD_BYTES
