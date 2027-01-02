#!/usr/bin/env python3
"""Issue #12440: the poller's rb-judge merge_with_followup path must not stop
on an unset ENABLE_AUTO_MERGE, and the poller steps must forward the variable.

Runs 52385119358, 52386192091 and 52388565939 stopped with
"ENABLE_AUTO_MERGE: unbound variable" because the bare read ran under
`set -u` in a step whose env did not carry the variable.
"""

from __future__ import annotations

import json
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


# ---------------------------------------------------------------------------
# Issue #12886: a sync-merge deferral on `ci/final (missing)` starts final CI
# once for the head and leaves the final-CI wait mark; no wait in the tick.
# ---------------------------------------------------------------------------

HEAD = "a" * 40
KICK_CALL = '{ declare -F _rb_mwf_final_ci_kick >/dev/null 2>&1 && _rb_mwf_final_ci_kick "${RB_PR}" "${_rb_mwf_sha}" "${_rb_mwf_base}" "${_rb_mwf_json}"; } || true'


def _kick_function() -> str:
	text = POLLER.read_text(encoding="utf-8")
	start = text.index("_rb_mwf_final_ci_kick()\n{")
	return text[start:text.index("\n}\n", start) + 3]


def _kick(tmp_path: Path, *, blockers: str = "ci/final (missing)", state: str = "blocked", workflow: str = "ci.yml",
		head_repo: str = "o/r", outcome: str = "dispatched:", ticks: int = 1) -> dict:
	log = tmp_path / f"kick{len(list(tmp_path.glob('kick*')))}.log"
	log.write_text("", encoding="utf-8")
	stubs = "\n".join([
		"_pr_ensure_final_ci()",
		"{",
		'  echo "ENSURE wf=${REVIEW_FINAL_CI_WORKFLOW:-} base=${PR_FINAL_CI_BASE_REF:-} repo=${PR_CHECKS_REPOSITORY:-} args=$*" >> "${KICK_LOG}"',
		'  if [ -s "${KICK_LOG}.dispatched" ]; then PR_FINAL_CI_OUTCOME=exists; PR_FINAL_CI_REASON=in_flight; return 0; fi',
		'  PR_FINAL_CI_OUTCOME="${FAKE_OUTCOME%%:*}"; PR_FINAL_CI_REASON="${FAKE_OUTCOME#*:}"',
		'  [ "${PR_FINAL_CI_OUTCOME}" != "dispatched" ] || echo 1 > "${KICK_LOG}.dispatched"',
		"}",
		'_pr_judge_merge_pending_mark() { echo "MARK repo=${PR_CHECKS_REPOSITORY:-} args=$*" >> "${KICK_LOG}"; PR_JUDGE_MERGE_PENDING_OUTCOME=marked; }',
	])
	pr_json = json.dumps({"head": {"ref": "ai/issue-1", "sha": HEAD, "repo": {"full_name": head_repo}}})
	tick = '_rb_mwf_final_ci_kick 7 "${HEAD_SHA}" main "${PR_JSON}"\n'
	script = "set -euo pipefail\n" + stubs + "\n" + _kick_function() + "\n" + tick * ticks
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path), "LC_ALL": "C.UTF-8",
		"PYTHONDONTWRITEBYTECODE": "1", "KICK_LOG": str(log), "GITHUB_REPOSITORY": "o/r", "HEAD_SHA": HEAD,
		"PR_JSON": pr_json, "SYNC_MERGE_BLOCKED_GUARD_STATE": state, "SYNC_MERGE_BLOCKED_GUARD_BLOCKERS": blockers,
		"_OPP_STALL_MERGE_FINAL_CI_WORKFLOW": workflow, "FAKE_OUTCOME": outcome,
	}
	result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30)
	assert result.returncode == 0, result.stderr
	lines = log.read_text(encoding="utf-8").splitlines()
	return {
		"stdout": result.stdout,
		"ensure": [line for line in lines if line.startswith("ENSURE ")],
		"marks": [line for line in lines if line.startswith("MARK ")],
	}


def test_kick_dispatches_once_and_marks_once_across_two_ticks(tmp_path: Path) -> None:
	run = _kick(tmp_path, blockers="lint (missing), ci/final (missing)", ticks=2)
	assert run["ensure"] == [f"ENSURE wf=ci.yml base=main repo=o/r args=o/r 7 {HEAD} ai/issue-1"] * 2
	assert run["marks"] == [f"MARK repo=o/r args=7 {HEAD} merge_with_followup  final_ci"]
	assert f"RB_JUDGE_MERGE_WAIT pr=7 head={HEAD} reason=final_ci_dispatched source=poller outcome=marked" in run["stdout"]
	assert run["stdout"].count("RB_JUDGE_MERGE_WAIT") == 1


@pytest.mark.parametrize("outcome,reason", [
	("deferred:ci_wiring_behind", "final_ci_wiring_behind"),
	("deferred:release_gate_active", "final_ci_release_gate"),
])
def test_kick_marks_a_deferred_dispatch(tmp_path: Path, outcome: str, reason: str) -> None:
	run = _kick(tmp_path, outcome=outcome)
	assert len(run["marks"]) == 1
	assert f"reason={reason} source=poller outcome=marked" in run["stdout"]


@pytest.mark.parametrize("outcome", ["exists:in_flight", "dispatch_failed:dispatch_refused", "disabled:", "invalid_input:"])
def test_kick_leaves_no_mark_without_a_dispatch(tmp_path: Path, outcome: str) -> None:
	run = _kick(tmp_path, outcome=outcome)
	assert len(run["ensure"]) == 1
	assert run["marks"] == []
	assert "RB_JUDGE_MERGE_WAIT" not in run["stdout"]


def test_kick_skips_fork_heads_and_final_ci_off(tmp_path: Path) -> None:
	run = _kick(tmp_path, head_repo="fork/r")
	assert run["ensure"] == [] and run["marks"] == []
	assert "reason=fork_head source=poller outcome=skipped" in run["stdout"]
	run = _kick(tmp_path, workflow="")
	assert run["ensure"] == [] and run["marks"] == []
	assert "reason=final_ci_off source=poller outcome=skipped" in run["stdout"]


@pytest.mark.parametrize("state,blockers", [
	("blocked", "lint (missing)"),
	("blocked", "ci/final (failure)"),
	("blocked", "xci/final (missing)"),
	("unknown", "ci/final (missing)"),
	("blocked", "unknown"),
])
def test_kick_does_nothing_for_other_blockers(tmp_path: Path, state: str, blockers: str) -> None:
	run = _kick(tmp_path, state=state, blockers=blockers)
	assert run["ensure"] == [] and run["marks"] == []
	assert run["stdout"] == ""


def test_deferral_arm_calls_the_kick_and_chain_start_is_unchanged() -> None:
	chain = _merge_with_followup_chain()
	deferral = chain.index("sync merge deferred: GitHub reports mergeable_state=")
	merge = chain.index('elif gh pr merge "${RB_PR}"')
	assert chain.index(KICK_CALL, deferral) < merge
	assert chain.splitlines()[0].strip() == CHAIN_START
