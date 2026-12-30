#!/usr/bin/env python3
"""Issue #12440: the poller's rb-judge merge_with_followup path must not stop
on an unset ENABLE_AUTO_MERGE, and the poller steps must forward the variable.

Runs 52385119358, 52386192091 and 52388565939 stopped with
"ENABLE_AUTO_MERGE: unbound variable" because the bare read ran under
`set -u` in a step whose env did not carry the variable.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml"
POLLER = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"

EXPECTED_EXPR = "${{ vars.ENABLE_AUTO_MERGE || 'true' }}"
POLLER_STEPS = (
	"Process each tracking issue",
	"Run standalone stall recovery without active projects",
)
CHAIN_START = 'if ! _pr_checks_completed "${RB_PR}" "${_rb_mwf_sha}" "${_rb_mwf_base}"; then'
MANUAL_MERGE_WARNING = "ENABLE_AUTO_MERGE=false \u2014 manual merge required"


def _steps_by_name() -> dict[str, dict]:
	doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	steps: dict[str, dict] = {}
	for job in (doc.get("jobs") or {}).values():
		for step in job.get("steps") or []:
			name = step.get("name")
			if isinstance(name, str):
				steps.setdefault(name, step)
	return steps


@pytest.mark.parametrize("step_name", POLLER_STEPS)
def test_poller_step_env_forwards_enable_auto_merge(step_name: str) -> None:
	steps = _steps_by_name()
	assert step_name in steps, f"step {step_name!r} not found in {WORKFLOW}"
	env = steps[step_name].get("env") or {}
	assert env.get("ENABLE_AUTO_MERGE") == EXPECTED_EXPR


def test_poller_has_no_bare_enable_auto_merge_read() -> None:
	bare = re.compile(r"\$\{ENABLE_AUTO_MERGE\}|\$ENABLE_AUTO_MERGE\b")
	warning_payload = re.compile(r'echo\s+"::warning::(?:[^"\\]|\\.)*"')
	hits = []
	for lineno, line in enumerate(POLLER.read_text(encoding="utf-8").splitlines(), 1):
		if line.strip().startswith("#"):
			continue
		code = warning_payload.sub('echo ""', line)
		if bare.search(code):
			hits.append(f"{lineno}: {line.strip()}")
	assert not hits, "bare ENABLE_AUTO_MERGE reads stop the poller under set -u:\n" + "\n".join(hits)


def _merge_with_followup_chain() -> str:
	lines = POLLER.read_text(encoding="utf-8").splitlines()
	starts = [i for i, line in enumerate(lines) if line.strip() == CHAIN_START]
	assert len(starts) == 1, "merge_with_followup chain start anchor not found exactly once"
	start = starts[0]
	warnings = [i for i in range(start, len(lines)) if MANUAL_MERGE_WARNING in lines[i]]
	assert warnings, "manual-merge warning anchor not found after the chain start"
	end = next(
		(i for i in range(warnings[0] + 1, len(lines)) if lines[i].strip() == "fi"),
		None,
	)
	assert end is not None, "closing fi of the merge_with_followup chain not found"
	return "\n".join(lines[start:end + 1])


@pytest.mark.parametrize("auto_merge", [None, "true", "false"])
def test_merge_with_followup_chain_under_nounset(tmp_path: Path, auto_merge: str | None) -> None:
	gh_log = tmp_path / "gh_calls.log"
	stubs = "\n".join(
		[
			"_pr_checks_completed() { return 0; }",
			"_pr_base_fresh_for_merge() { return 0; }",
			"_pr_sync_merge_blocked_guard() { return 0; }",
			"_invalidate_pr_json_cache() { :; }",
			'gh() { printf "%s\\n" "$*" >> "${GH_LOG}"; return 0; }',
		]
	)
	script = "\n".join(
		[
			"set -euo pipefail",
			stubs,
			"RB_PR=7 _rb_mwf_sha=abc _rb_mwf_base=main _rb_mwf_json={} MERGE_CONFIRMED=false GITHUB_REPOSITORY=o/r",
			_merge_with_followup_chain(),
			'echo "MERGE_CONFIRMED=${MERGE_CONFIRMED}"',
		]
	)
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"HOME": str(tmp_path),
		"LC_ALL": "C.UTF-8",
		"PYTHONDONTWRITEBYTECODE": "1",
		"GH_LOG": str(gh_log),
	}
	if auto_merge is not None:
		env["ENABLE_AUTO_MERGE"] = auto_merge
	result = subprocess.run(
		["bash", "-c", script],
		env=env,
		capture_output=True,
		text=True,
		timeout=30,
	)
	assert result.returncode == 0, result.stderr
	assert "unbound variable" not in result.stderr
	calls = gh_log.read_text(encoding="utf-8") if gh_log.exists() else ""
	if auto_merge == "false":
		assert calls == ""
		assert MANUAL_MERGE_WARNING in result.stdout
		assert "MERGE_CONFIRMED=false" in result.stdout
	else:
		assert "pr merge 7 --repo o/r --squash --match-head-commit abc" in calls
		assert "MERGE_CONFIRMED=true" in result.stdout
