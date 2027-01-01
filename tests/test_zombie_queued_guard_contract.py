#!/usr/bin/env python3
"""Issue #9473: every active-run guard ignores wedged queued runs.

A queued run older than ZOMBIE_RUN_MAX_QUEUED_HOURS (default 24) has zero
jobs and GitHub refuses to cancel or delete it (run 43095142301: cancel 409,
force-cancel 409, DELETE 403). This contract locks the guard sites that use
the shared filter, the kill-switch wiring, the documented exclusions and the
log-prefix registration.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agents_doc import documents_section, fragment_or_agents_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
GH_HELPERS = REPO_ROOT / "scripts" / "gh_helpers.sh"

# file -> guard labels its ZOMBIE_RUN_IGNORED lines carry.
GUARD_SITES = {
	"scripts/gh_helpers.sh": ["autofix_inflight_peer"],
	"scripts/orchestrate_poll_process.sh": [
		"poll_validate_active",
		"stall_inflight_direct_check",
		"build_active_issue_set",
		"retrigger_review_inflight",
		"std_retrigger_review_inflight",
		"conflict_dispatch_active_autofix",
		# Reissue close hold on an in-flight clarify run (issue #11947).
		"check_triage_clarify_active",
		# Idle PR head-desync pass active review set (issue #11947).
		"head_desync_review_active",
	],
	"extracted/poller_stall.sh": ["build_active_issue_set"],
	"scripts/review_merge_train.sh": ["merge_train_release"],
	"scripts/auto_release_stable.sh": ["auto_release_gate", "auto_release_promote", "auto_release_legacy"],
	"scripts/promote_main_cycle.sh": ["promote_cycle_self", "promote_cycle_gate_idle"],
	"scripts/apply_analysis_on_main.sh": ["apply_analysis_orchestrate_in_flight"],
	"scripts/worktree_registry.sh": ["worktree_registry_active_runs"],
	# Drain of in-flight release runs before a stable rollback (#9342).
	"scripts/rollback_stable.sh": ["rollback_stable_drain"],
	# Body of test-and-mark-stable.yml "Phase 2: Wait for plan to complete".
	"scripts/stable_e2e_step_wait_plan.sh": ["stable_gate_plan_runs"],
}
PY_GUARD_SITES = {
	"scripts/unblock_scan.py": ["unblock_scan_busy", "unblock_scan_active_judge"],
	# ci_self_hosted_backstop: the backstop's live-sibling check (PR #12815).
	"scripts/ci_cancelled_rerun.py": ["ci_cancelled_rerun", "ci_self_hosted_backstop"],
}
WIRED_WORKFLOWS = [
	"orchestrate_poll.yml",
	"review_autofix.yml",
	"test-and-mark-stable.yml",
	"workflow-log-analysis.yml",
	"auto-release-stable.yml",
	"promote-main-to-stable.yml",
	"review_autofix_sweep.yml",
	# The merge-train release step only; the cancel step stays unfiltered.
	"cancel_on_pr_close.yml",
	# Drain of in-flight release runs before a stable rollback (#9342).
	"rollback-stable.yml",
]
WIRING = "ZOMBIE_RUN_MAX_QUEUED_HOURS: ${{ vars.ZOMBIE_RUN_MAX_QUEUED_HOURS || '24' }}"


def _text(rel: str) -> str:
	return (REPO_ROOT / rel).read_text(encoding="utf-8")


@pytest.mark.parametrize("rel,guards", sorted(GUARD_SITES.items()))
def test_shell_guard_sites_use_the_shared_filter(rel: str, guards: list[str]) -> None:
	text = _text(rel)
	assert "select(is_wedged_queued($zq_cutoff) | not)" in text or "is_wedged_queued($zq_cutoff)" in text, rel
	for guard in guards:
		assert re.search(rf"zombie_queued_log_ignored {re.escape(guard)}\b", text), (rel, guard)


@pytest.mark.parametrize("rel,guards", sorted(PY_GUARD_SITES.items()))
def test_python_guard_sites_use_the_shared_predicate(rel: str, guards: list[str]) -> None:
	text = _text(rel)
	assert 'Path(__file__).with_name("orchestrate_lib.py")' in text, rel
	assert "is_wedged_queued_run" in text and "log_zombie_run_ignored" in text, rel
	for guard in guards:
		assert f'"{guard}"' in text, (rel, guard)


def test_sweep_keeps_is_stale_queued_and_adds_the_floor() -> None:
	text = _text(".github/workflows/review_autofix_sweep.yml")
	assert "def is_stale_queued:" in text
	assert "SWEEP_STALE_QUEUED_MINUTES: ${{ vars.SWEEP_STALE_QUEUED_MINUTES || '120' }}" in text
	assert 'sweep_zq_cutoff="$(zombie_queued_cutoff_epoch 2>/dev/null || echo 0)"' in text
	assert "guard=review_autofix_sweep" in text


@pytest.mark.parametrize("workflow", WIRED_WORKFLOWS)
def test_kill_switch_is_wired(workflow: str) -> None:
	assert WIRING in _text(f".github/workflows/{workflow}")


@pytest.mark.parametrize("rel", ["scripts/workflow_failure_heal.py", ".github/workflows/cancel_on_pr_close.yml"])
def test_documented_exclusions_stay_unchanged(rel: str) -> None:
	text = _text(rel)
	assert "is_wedged_queued" not in text
	if rel.endswith("cancel_on_pr_close.yml"):
		# Only the merge-train release step reads the variable (through
		# review_merge_train.sh); the cancel step itself stays unfiltered.
		assert text.count("ZOMBIE_RUN_MAX_QUEUED_HOURS:") == 1
		release = text.index("- name: Release merge-queued PRs (merge train)")
		assert text.index("ZOMBIE_RUN_MAX_QUEUED_HOURS:") > release
	else:
		assert "ZOMBIE_RUN_MAX_QUEUED_HOURS" not in text


def test_log_prefix_is_registered_in_the_agents_fragment() -> None:
	text = fragment_or_agents_text(REPO_ROOT / "agents.d" / "9473-ignore-wedged-queued-runs.md")
	assert documents_section(text, "Stable log prefixes (contractual)")
	assert "- `ZOMBIE_RUN_IGNORED`" in text
	assert "LOG_PREFIX.name=ZOMBIE_RUN_IGNORED" in text
	assert documents_section(text, "Workflow architecture")


def test_extracted_mirror_matches_the_poller() -> None:
	poller = _text("scripts/orchestrate_poll_process.sh")
	mirror = _text("extracted/poller_stall.sh")
	start = poller.index("build_active_issue_set() {\n")
	body = poller[start:poller.index("\n}\n", start) + 3]
	assert body in mirror, "extracted/poller_stall.sh build_active_issue_set is out of sync with scripts/orchestrate_poll_process.sh; copy the poller body into the mirror"
	assert "zombie_queued_jq_def()" in mirror


# Single-line jq programs that use the filter. Each must compile against the
# shared definitions (a compile error would read as "no active run").
_PROGRAM_RE = re.compile(r"'(\[[^'\n]*is_wedged_queued\(\$zq_cutoff\)[^'\n]*)'")


def _programs() -> list[tuple[str, str]]:
	found = []
	for rel in sorted(GUARD_SITES):
		for match in _PROGRAM_RE.finditer(_text(rel)):
			found.append((rel, match.group(1)))
	return found


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required")
def test_guard_jq_programs_compile_with_the_shared_definitions() -> None:
	programs = _programs()
	assert len(programs) >= 12, programs
	defs = subprocess.run(["bash", "-c", f'source "{GH_HELPERS}"; zombie_queued_jq_def'],
		capture_output=True, text=True, check=True).stdout
	for rel, program in programs:
		result = subprocess.run(
			["jq", "-n", "--argjson", "zq_cutoff", "1", "--arg", "me", "1", "--arg", "title", "t",
				f"{defs}\nif false then ({program}) else empty end"],
			capture_output=True, text=True,
		)
		assert result.returncode == 0, (rel, program, result.stderr)


def _poll_validate_active_rc(tmp_path: Path, primary_runs: list[dict], env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
	"""Run the poller's has_active_validation_run against a mocked listing."""
	import json
	import os

	poller = _text("scripts/orchestrate_poll_process.sh")
	# Issue #11711: has_active_validation_run reads the tick-memoized listing
	# filled by validation_runs_listing_cached; each call below is a fresh
	# bash process, so the memo starts empty every time.
	body = ""
	for name in ("validation_runs_listing_cached", "has_active_validation_run"):
		start = poller.index(f"{name}() {{\n")
		body += poller[start:poller.index("\n}\n", start) + 3]
	(tmp_path / "primary.json").write_text(json.dumps({"workflow_runs": primary_runs}), encoding="utf-8")
	(tmp_path / "fallback.json").write_text(json.dumps({"workflow_runs": []}), encoding="utf-8")
	script = (
		f'set -euo pipefail\nsource "{GH_HELPERS}"\n'
		'_safe_gh_jq() { case "$1" in *internal-validate.yml*) cat "$FALLBACK";; *) cat "$PRIMARY";; esac; }\n'
		f"{body}\n"
		'rc=0; has_active_validation_run || rc=$?; echo "rc=${rc}"\n'
	)
	env = {k: v for k, v in os.environ.items() if k not in ("ZOMBIE_RUN_MAX_QUEUED_HOURS", "BASH_ENV", "ENV")}
	env.update({"PRIMARY": str(tmp_path / "primary.json"), "FALLBACK": str(tmp_path / "fallback.json"),
		"GITHUB_REPOSITORY": "octo/example", "VALIDATE_WORKFLOW_NAME": "ai-validate.yml"})
	env.update(env_extra or {})
	return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60)


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required")
def test_poll_validate_active_counter_ignores_only_the_wedged_queued_run(tmp_path: Path) -> None:
	"""Issue #9473: call-site test for the poller's validation active-run counter."""
	from datetime import datetime, timedelta, timezone

	def iso(hours: int) -> str:
		return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")

	wedged = {"id": 43095142301, "status": "queued", "created_at": iso(25), "path": ".github/workflows/ai-validate.yml"}
	fresh = {"id": 7, "status": "queued", "created_at": iso(1), "path": ".github/workflows/ai-validate.yml"}
	running = {"id": 8, "status": "in_progress", "created_at": iso(100), "path": ".github/workflows/ai-validate.yml"}
	result = _poll_validate_active_rc(tmp_path, [wedged])
	assert "rc=1" in result.stdout, result.stdout + result.stderr
	assert ("ZOMBIE_RUN_IGNORED run=43095142301 workflow=.github/workflows/ai-validate.yml age_h=25 guard=poll_validate_active"
		in result.stderr)
	for blocker in (fresh, running):
		result = _poll_validate_active_rc(tmp_path, [wedged, blocker])
		assert "rc=0" in result.stdout, (blocker, result.stdout + result.stderr)
	result = _poll_validate_active_rc(tmp_path, [wedged], {"ZOMBIE_RUN_MAX_QUEUED_HOURS": "0"})
	assert "rc=0" in result.stdout, result.stdout + result.stderr
	assert "ZOMBIE_RUN_IGNORED" not in result.stderr


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required")
def test_worktree_registry_filters_wedged_runs_in_its_own_process(tmp_path: Path) -> None:
	"""Issue #9473: worktree_registry.sh runs as its own `bash` process, so it
	must load gh_helpers.sh itself; a source-text check cannot catch that."""
	import json
	import os
	from datetime import datetime, timedelta, timezone

	def iso(hours: int) -> str:
		return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")

	runs = {"workflow_runs": [
		{"id": 43095142301, "status": "queued", "created_at": iso(25), "path": ".github/workflows/implement.yml"},
		{"id": 7, "status": "queued", "created_at": iso(1), "path": ".github/workflows/implement.yml"},
		{"id": 8, "status": "in_progress", "created_at": iso(100), "path": ".github/workflows/implement.yml"},
	]}
	runs_file = tmp_path / "runs.json"
	runs_file.write_text(json.dumps(runs), encoding="utf-8")
	script = f'source "{REPO_ROOT / "scripts" / "worktree_registry.sh"}" >/dev/null\n_worktree_registry_load_active_run_ids\n'
	env = {k: v for k, v in os.environ.items()
		if k not in ("ZOMBIE_RUN_MAX_QUEUED_HOURS", "BASH_ENV", "ENV", "_GH_HELPERS_LOADED")}
	env["WORKTREE_ACTIVE_RUNS_FILE"] = str(runs_file)
	result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60, cwd=tmp_path)
	assert result.returncode == 0, result.stderr
	assert json.loads(result.stdout) == ["7", "8"], result.stdout + result.stderr
	assert ("ZOMBIE_RUN_IGNORED run=43095142301 workflow=.github/workflows/implement.yml age_h=25 "
		"guard=worktree_registry_active_runs") in result.stderr
	env["ZOMBIE_RUN_MAX_QUEUED_HOURS"] = "0"
	result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60, cwd=tmp_path)
	assert json.loads(result.stdout) == ["43095142301", "7", "8"], result.stdout + result.stderr


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required")
def test_check_triage_clarify_hold_ignores_only_the_wedged_queued_run(tmp_path: Path) -> None:
	"""Issue #11947: the reissue close hold on an in-flight clarify run had no
	cutoff, so a wedged queued clarify run would hold the close for good."""
	import json
	import os
	from datetime import datetime, timedelta, timezone

	def iso(hours: int) -> str:
		return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")

	poller = _text("scripts/orchestrate_poll_process.sh")
	start = poller.index('  local _ctg_zq_cutoff="0"')
	block = poller[start:poller.index('  ensure_label_exists "ai:closed"', start)]
	title = "CI failure: tests on PR #85"

	def run(runs: list[dict], env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
		(tmp_path / "blob.json").write_text(json.dumps({"workflow_runs": runs}), encoding="utf-8")
		script = (
			f'set -euo pipefail\nsource "{GH_HELPERS}"\n'
			"_load_actions_runs_cached() { cat blob.json; }\n"
			"run_hold() {\n"
			f"  local issue_num=10 _CT_GATE_PR=85 _ctg_title='{title}' _ctg_runs_file=runs.json\n"
			+ block
			+ "  echo NOHOLD\n}\n"
			"rc=0; run_hold || rc=$?; echo \"rc=${rc}\"\n"
		)
		env = {k: v for k, v in os.environ.items() if k not in ("ZOMBIE_RUN_MAX_QUEUED_HOURS", "BASH_ENV", "ENV")}
		env.update(env_extra or {})
		return subprocess.run(["bash", "-c", script], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60)

	def clarify(run_id: int, status: str, hours: int) -> dict:
		return {"id": run_id, "name": "AI Clarify", "path": ".github/workflows/ai-clarify.yml", "event": "issue_comment",
			"status": status, "display_title": title, "created_at": iso(hours)}

	wedged = clarify(43095142301, "queued", 25)
	result = run([wedged])
	assert "NOHOLD" in result.stdout and "rc=0" in result.stdout, result.stdout + result.stderr
	assert ("ZOMBIE_RUN_IGNORED run=43095142301 workflow=.github/workflows/ai-clarify.yml age_h=25 "
		"guard=check_triage_clarify_active") in result.stderr
	for blocker in (clarify(7, "queued", 1), clarify(8, "in_progress", 100)):
		result = run([wedged, blocker])
		assert "rc=1" in result.stdout, (blocker, result.stdout + result.stderr)
		assert "reason=source_pr_closed_unmerged_clarify_active pr=85" in result.stdout
	# The kill switch restores the legacy hold.
	result = run([wedged], {"ZOMBIE_RUN_MAX_QUEUED_HOURS": "0"})
	assert "rc=1" in result.stdout, result.stdout + result.stderr
	assert "ZOMBIE_RUN_IGNORED" not in result.stderr
	# A completed run or another issue's run never holds.
	result = run([clarify(9, "completed", 1), dict(clarify(10, "in_progress", 1), display_title="other")])
	assert "rc=0" in result.stdout, result.stdout + result.stderr


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required")
def test_check_triage_close_holds_while_the_run_list_is_unverifiable(tmp_path: Path) -> None:
	"""Issue #11947: the check-triage close holds (reason=..._run_unverifiable)
	on an unverifiable or fallback run list, and primes the per-tick self-check
	first so a zero-row live list (reason=live_empty) also holds."""
	import json
	import os

	poller = _text("scripts/orchestrate_poll_process.sh")
	start = poller.index('  local _ctg_zq_cutoff="0"')
	block = poller[start:poller.index('  ensure_label_exists "ai:closed"', start)]
	(tmp_path / "blob.json").write_text(json.dumps({"workflow_runs": []}), encoding="utf-8")

	def run(prelude: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
		script = (
			f'set -euo pipefail\nsource "{GH_HELPERS}"\n'
			"_load_actions_runs_cached() { cat blob.json; }\n"
			+ prelude
			+ "run_hold() {\n"
			"  local issue_num=10 _CT_GATE_PR=85 _ctg_title='t' _ctg_runs_file=runs.json\n"
			+ block
			+ "  echo NOHOLD\n}\n"
			"rc=0; run_hold || rc=$?; echo \"rc=${rc}\"\n"
		)
		drop = ("STALL_ACTIVE_SET_UNVERIFIABLE", "_ACTIONS_RUNS_BLOB_SOURCE", "_ACTIONS_RUNS_SELF_CHECK_DONE", "BASH_ENV", "ENV")
		env = {k: v for k, v in os.environ.items() if k not in drop}
		env.update(env_extra or {})
		return subprocess.run(["bash", "-c", script], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60)

	hold = "reason=source_pr_closed_unmerged_run_unverifiable pr=85"
	for env_extra in ({"STALL_ACTIVE_SET_UNVERIFIABLE": "true"}, {"_ACTIONS_RUNS_BLOB_SOURCE": "fallback"}):
		result = run("", env_extra)
		assert "rc=1" in result.stdout and hold in result.stdout, (env_extra, result.stdout + result.stderr)
		assert "NOHOLD" not in result.stdout
	result = run("", {"_ACTIONS_RUNS_BLOB_SOURCE": "live"})
	assert "NOHOLD" in result.stdout and "rc=0" in result.stdout, result.stdout + result.stderr
	# The self-check (stubbed: a live_empty verdict) runs first when not done yet.
	self_check = ("_ensure_actions_runs_blob_has_self_run() { echo SELF_CHECK; "
		"_ACTIONS_RUNS_SELF_CHECK_DONE=true; STALL_ACTIVE_SET_UNVERIFIABLE=true; }\n")
	result = run(self_check, {"_ACTIONS_RUNS_BLOB_SOURCE": "live"})
	assert result.stdout.count("SELF_CHECK") == 1 and "rc=1" in result.stdout and hold in result.stdout, result.stdout
	# Already done this tick: not run again.
	result = run(self_check, {"_ACTIONS_RUNS_BLOB_SOURCE": "live", "_ACTIONS_RUNS_SELF_CHECK_DONE": "true"})
	assert "SELF_CHECK" not in result.stdout and "NOHOLD" in result.stdout, result.stdout
