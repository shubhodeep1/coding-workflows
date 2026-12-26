"""Contract tests for the security-pass shared-fix scope (plan D1).

`create_security_pass_fix_issue` in scripts/orchestrate_poll_process.sh must
tell the implementer to fix only the lines the project wrote and to list
instances in pre-existing code under `Pre-existing instances` in the PR body,
instead of sweeping sibling code paths (which edited shared code and caused
cross-project conflicts). Pre-existing-line findings stay advisory through
line ownership (`security_pass_record_line_ownership_advisories`).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
POLLER_PATH = ROOT / "scripts" / "orchestrate_poll_process.sh"
FIXUP_FUNCTION_NAME = "create_security_pass_fix_issue"
FIXUP_TABLE_ROW = "| F-1 | high | scripts/x.sh:10 | Unquoted variable expansion. |"


def _poller_function_text(name: str) -> str:
	text = POLLER_PATH.read_text(encoding="utf-8")
	match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.MULTILINE | re.DOTALL)
	assert match, f"{name} not found in {POLLER_PATH}"
	return match.group(0)


def _fixup_function_text() -> str:
	return _poller_function_text(FIXUP_FUNCTION_NAME)


def _render_fixup_body(tmp_path: Path) -> str:
	function_text = _fixup_function_text()
	heredoc_match = re.search(r"<<'PY'\n(.*?)\nPY\n", function_text, re.DOTALL)
	assert heredoc_match, "fix-up body heredoc not found"
	table_path = tmp_path / "findings_table.md"
	table_path.write_text(
		"| ID | Severity | Location | Finding |\n|---|---|---|---|\n" + FIXUP_TABLE_ROW + "\n",
		encoding="utf-8",
	)
	out_path = tmp_path / "body.md"
	env = dict(os.environ)
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	subprocess.run(
		[
			sys.executable,
			"-",
			str(table_path),
			str(out_path),
			"11872",
			"orchestrator/project-11872",
			"security-pass-fix-cycle-1",
		],
		input=heredoc_match.group(1) + "\n",
		text=True,
		check=True,
		env=env,
	)
	return out_path.read_text(encoding="utf-8")


def test_fixup_body_scopes_fix_to_project_lines(tmp_path: Path) -> None:
	body = _render_fixup_body(tmp_path)
	assert "Fix the defect on the lines this project wrote." in body
	assert (
		"If the same defect class exists in code the project did not write and no row in the table cites it, do not edit it"
		in body
	)


def test_fixup_body_keeps_table_rows_on_pre_existing_lines_fixable(tmp_path: Path) -> None:
	# scripts/security_audit.sh deletion_block_reason keeps a pre-existing-line
	# finding blocking when the project added lines in the cited file, so the
	# body must not forbid fixing a row the table cites.
	body = _render_fixup_body(tmp_path)
	assert "Fix every row in the table below, also a row whose cited line predates the project" in body


def test_fixup_body_lists_pre_existing_instances_in_pr_body(tmp_path: Path) -> None:
	body = _render_fixup_body(tmp_path)
	assert "list it under `Pre-existing instances` in the PR body" in body


def test_fixup_body_drops_sibling_sweep_sentence(tmp_path: Path) -> None:
	body = _render_fixup_body(tmp_path)
	function_text = _fixup_function_text()
	for phrase in (
		"sibling code paths",
		"re-opens the loop",
		"Fix every instance of each finding's defect class",
	):
		assert phrase not in body
		assert phrase not in function_text
	for stale_test in ("test_security_audit_prompt_policy.py", "test_orchestrate_poll_process.py"):
		stale_text = (ROOT / "tests" / stale_test).read_text(encoding="utf-8")
		assert "Fix every instance of each finding's defect class" not in stale_text


def test_fixup_body_keeps_markers_and_policy(tmp_path: Path) -> None:
	body = _render_fixup_body(tmp_path)
	lines = body.rstrip("\n").split("\n")
	assert lines[0] == "Refs #11872"
	assert "### Mitigation policy" in body
	assert "HUMAN GATE REQUIRED:" in body
	assert FIXUP_TABLE_ROW in lines
	assert "- Tracking issue: #11872" in lines
	assert "- Integration branch: `orchestrator/project-11872`" in lines
	assert "- Local ID: `security-pass-fix-cycle-1`" in lines
	assert "- Priority: 1" in lines
	assert lines[-1] == "- Managed by: AI Orchestrator"


def test_line_ownership_advisories_stay_non_blocking() -> None:
	text = POLLER_PATH.read_text(encoding="utf-8")
	assert re.search(r"^security_pass_record_line_ownership_advisories\(\) \{$", text, re.MULTILINE)
	header_match = re.search(
		r"^# security_pass_record_line_ownership_advisories .*?^security_pass_record_line_ownership_advisories\(\) \{$",
		text,
		re.MULTILINE | re.DOTALL,
	)
	assert header_match, "line-ownership advisory header comment not found"
	assert "never gate the pass" in header_match.group(0)
