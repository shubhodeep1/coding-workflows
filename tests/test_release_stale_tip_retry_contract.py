#!/usr/bin/env python3
"""Stale-tip retry and release-mode run-name markers (issue #10344, Refs #10303).

On 2026-11-29 the stable release gate (run 46234788999) passed every test job
and then refused to publish with RELEASE_STALE_TIP, because PR #10311 merged
into `stable` 93 minutes into the gate. The next attempt waited for the next
6-hourly Auto release stable tick.

These contract checks lock the pieces in .github/workflows/test-and-mark-stable.yml
that the fix relies on:
- both RELEASE_STALE_TIP exits write the marker file the retry step reads;
- the release job's last step (`if: failure()`, GH_PAT) dispatches
  auto-release-stable.yml once with stale_tip_run_id, and the release job's
  permissions are unchanged (no new permission);
- run-name marks gate_only and dry_run runs, keeps the cycle form, and the
  merge hold in scripts/pr_checks_lib.sh leaves those runs out;
- scripts/review_enable_auto_merge.sh reports the new defer reason.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
GATE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test-and-mark-stable.yml"
AUTO_RELEASE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "auto-release-stable.yml"
ENABLE_AUTO_MERGE = REPO_ROOT / "scripts" / "review_enable_auto_merge.sh"
PR_CHECKS_LIB = REPO_ROOT / "scripts" / "pr_checks_lib.sh"

MARKER_WRITE = ': > "${RUNNER_TEMP}/release_stale_tip"'
RETRY_STEP_NAME = "Retry the release check after a stale tip"


def _gate_text() -> str:
	return GATE_WORKFLOW.read_text(encoding="utf-8")


def test_every_stale_tip_exit_writes_the_retry_marker() -> None:
	lines = _gate_text().splitlines()
	stale_lines = [i for i, line in enumerate(lines) if "::error::RELEASE_STALE_TIP " in line]
	assert len(stale_lines) == 2, stale_lines
	for index in stale_lines:
		# The marker is written after the error line and before that branch's exit 1.
		window = [line.strip() for line in lines[index + 1:index + 4]]
		assert MARKER_WRITE in window, (index, window)
		marker_at = window.index(MARKER_WRITE)
		assert "exit 1" in window[marker_at + 1:], (index, window)


def test_run_name_marks_gate_only_and_dry_run_and_keeps_the_cycle_form() -> None:
	run_name = next(line for line in _gate_text().splitlines() if line.startswith("run-name:"))
	assert "format('Test & Mark Stable Release [cycle:{0}]', inputs.gate_cycle_id)" in run_name
	assert "inputs.gate_only && 'Test & Mark Stable Release [gate_only]'" in run_name
	assert "inputs.dry_run && 'Test & Mark Stable Release [dry_run]'" in run_name
	# The cycle form is checked first, so cycle titles stay byte-identical;
	# the plain release title stays the final fallback.
	assert run_name.index("[cycle:{0}]") < run_name.index("[gate_only]") < run_name.index("[dry_run]")
	assert run_name.rstrip().endswith("|| 'Test & Mark Stable Release' }}")


def test_merge_hold_leaves_out_the_marked_runs() -> None:
	lib = PR_CHECKS_LIB.read_text(encoding="utf-8")
	assert '_pr_release_gate_merge_hold()' in lib
	assert 'contains("[cycle:")' in lib
	assert 'endswith(" [gate_only]")' in lib
	assert 'endswith(" [dry_run]")' in lib


def test_retry_step_text_dispatches_the_tick_once_with_the_run_id() -> None:
	text = _gate_text()
	start = text.index(f"      - name: {RETRY_STEP_NAME}")
	end = text.index("\n  # ", start)
	step = text[start:end]
	assert "if: failure()" in step
	assert "GH_TOKEN: ${{ secrets.GH_PAT || github.token }}" in step
	assert '[ ! -f "${RUNNER_TEMP}/release_stale_tip" ]' in step
	dispatch = re.findall(r"gh workflow run (\S+) --repo \"\$\{GITHUB_REPOSITORY\}\" -f stale_tip_run_id=\"\$\{GITHUB_RUN_ID\}\"", step)
	assert dispatch == ["auto-release-stable.yml"], dispatch
	assert "RELEASE_STALE_TIP_RETRY outcome=dispatched run=${GITHUB_RUN_ID}" in step
	assert "::warning::RELEASE_STALE_TIP_RETRY outcome=dispatch_failed run=${GITHUB_RUN_ID}" in step
	# A dispatch failure never turns into a second step failure.
	assert step.rstrip().endswith("exit 0")
	assert "${{" not in step.split("run: |", 1)[1], "bind expressions through env:, never inside run:"


def test_retry_step_is_the_last_step_of_the_release_job_and_permissions_are_unchanged() -> None:
	yaml = pytest.importorskip("yaml")
	wf = yaml.safe_load(_gate_text())
	release = wf["jobs"]["release"]
	assert "name" not in release, "the tick matches the release job by its id-derived name `release`"
	step = release["steps"][-1]
	assert step["name"] == RETRY_STEP_NAME
	assert step["if"] == "failure()"
	assert step["env"] == {"GH_TOKEN": "${{ secrets.GH_PAT || github.token }}"}
	assert release["permissions"] == {
		"contents": "write",
		"id-token": "write",
		"attestations": "write",
		"checks": "read",
		"actions": "read",
	}


def test_auto_release_workflow_accepts_the_stale_tip_input() -> None:
	text = AUTO_RELEASE_WORKFLOW.read_text(encoding="utf-8")
	assert re.search(r"^  workflow_dispatch:\n    inputs:\n      stale_tip_run_id:\n", text, re.M)
	assert "AUTO_RELEASE_STALE_TIP_RUN_ID: ${{ inputs.stale_tip_run_id || '' }}" in text


def test_enable_auto_merge_reports_the_release_gate_hold() -> None:
	text = ENABLE_AUTO_MERGE.read_text(encoding="utf-8")
	assert 'elif [ "${PR_BASE_FRESHNESS_OUTCOME:-}" = "release_gate_hold" ]; then\n\t\t# Issue #10344: a release-mode gate for the base is in flight.\n\t\techo "release_gate_hold"' in text
	# Both deferral blocks (before and after the checks wait) explain the hold.
	assert text.count("a release-mode test-and-mark-stable.yml run for ${_orch_pr_base_ref:-the base} is in flight") == 2
