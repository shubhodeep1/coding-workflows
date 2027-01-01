#!/usr/bin/env python3
"""Contract tests for orchestrate_poll workflow env mapping."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agents_doc import agents_text as _agents_text_with_fragments  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parent.parent
ORCHESTRATE_POLL_WF = REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml"
ORCHESTRATE_WF = REPO_ROOT / ".github" / "workflows" / "orchestrate.yml"
ORCHESTRATE_POLL_PROCESS = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
AGENTS_MD = REPO_ROOT / "agents.md"


def _workflow(path: Path = ORCHESTRATE_POLL_WF) -> str:
	return path.read_text(encoding="utf-8")


def test_stall_control_env_defaults_are_declared() -> None:
	wf = _workflow(ORCHESTRATE_POLL_WF)
	assert "STALL_JUDGE_TRIGGER_COUNT: ${{ vars.STALL_JUDGE_TRIGGER_COUNT || '2' }}" in wf
	assert "ENABLE_STALL_JUDGE: ${{ vars.ENABLE_STALL_JUDGE || 'true' }}" in wf
	assert "ENABLE_STALL_HUMAN_TERMINALIZATION: ${{ vars.ENABLE_STALL_HUMAN_TERMINALIZATION || 'false' }}" in wf
	assert "JUDGE_REPEAT_FINGERPRINT_MAX: ${{ vars.JUDGE_REPEAT_FINGERPRINT_MAX || '2' }}" in wf
	assert "RECOVERY_COUNT_DISTINCT_FINDINGS: ${{ vars.RECOVERY_COUNT_DISTINCT_FINDINGS || 'false' }}" in wf


def test_stall_judge_live_review_runs_switch_is_forwarded_with_default_true() -> None:
	# Issue #10149: every poller step that can reach invoke_stall_judge forwards the switch.
	wf = _workflow(ORCHESTRATE_POLL_WF)
	line = "STALL_JUDGE_LIVE_REVIEW_RUNS_ENABLED: ${{ vars.STALL_JUDGE_LIVE_REVIEW_RUNS_ENABLED || 'true' }}"
	assert wf.count(line) >= 6
	poller = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")
	assert '"${STALL_JUDGE_LIVE_REVIEW_RUNS_ENABLED:-true}"' in poller


def test_judge_pr_diff_byte_budgets_are_declared_and_consumed() -> None:
	wf = _workflow(ORCHESTRATE_POLL_WF)
	poller = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")
	assert "JUDGE_PR_DIFF_MAX_BYTES: ${{ vars.JUDGE_PR_DIFF_MAX_BYTES || '65536' }}" in wf
	assert "JUDGE_PR_DIFFS_TOTAL_MAX_BYTES: ${{ vars.JUDGE_PR_DIFFS_TOTAL_MAX_BYTES || '524288' }}" in wf
	assert 'JUDGE_PR_DIFF_MAX_BYTES="${JUDGE_PR_DIFF_MAX_BYTES:-65536}"' in poller
	assert 'JUDGE_PR_DIFFS_TOTAL_MAX_BYTES="${JUDGE_PR_DIFFS_TOTAL_MAX_BYTES:-524288}"' in poller
	assert 'if _judge_truncate_pr_diff_file "${_pr_diff_capped_tmp}" "${_pr_diff_allowance}"; then' in poller
	assert 'JUDGE_PROMPT_CHARS="$(LC_ALL=C.UTF-8 wc -m' in poller
	assert "Judge prompt size: ${JUDGE_PROMPT_BYTES} bytes (${JUDGE_PROMPT_CHARS} characters; codex stdin cap: 1048576 characters" in poller
	assert 'if [ "${JUDGE_PROMPT_CHARS}" -gt 1048576 ]; then' in poller
	assert "after the 1000-line cap; truncated to a prefix within ${JUDGE_PR_DIFF_MAX_BYTES} bytes" in poller
	assert "Review-blocked judge prompt size: ${RB_JUDGE_PROMPT_BYTES} bytes (${RB_JUDGE_PROMPT_CHARS} characters" in poller
	assert 'if [ "${RB_JUDGE_PROMPT_CHARS}" -gt 1048576 ]; then' in poller


def test_stall_recovery_prompt_is_bootstrapped_with_main_fallback() -> None:
	wf = _workflow(ORCHESTRATE_POLL_WF)
	assert "for pf in mode-judge.txt mode-judge-review-blocked.txt mode-judge-stall-recovery.txt; do" in wf
	assert "src=\".codex-workflow-src/prompts/${pf}\"" in wf
	assert "if [ ! -f \"${src}\" ] && [ -f \".codex-workflow-src-main/prompts/${pf}\" ]; then" in wf
	assert "src=\".codex-workflow-src-main/prompts/${pf}\"" in wf
	assert "::error::Missing required support file prompts/${pf}" in wf
	assert "install -m 0644 \"${src}\" \"prompts/${pf}\"" in wf


def test_ai_memory_schema_bootstrap_includes_revalidate_lifecycle_assets() -> None:
	wf = _workflow()
	assert "validation_history.v1.json" in wf
	assert "operator_bypass_audit.v1.json" in wf
	assert "revalidate_events.v1.json" in wf


def test_orchestrate_workflow_ai_memory_schema_bootstrap_includes_revalidate_lifecycle_assets() -> None:
	wf = _workflow(ORCHESTRATE_WF)
	assert "validation_history.v1.json" in wf
	assert "operator_bypass_audit.v1.json" in wf
	assert "revalidate_events.v1.json" in wf


def test_nag_reminder_assets_and_judge_wiring_are_present() -> None:
	wf = _workflow(ORCHESTRATE_POLL_WF)
	poller = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")

	assert "nag_reminder.sh" in wf
	assert 'nag_prompt_src=".codex-workflow-src/prompts/_nag_reminders.txt"' in wf
	assert 'install -m 0644 "${nag_prompt_src}" "prompts/_nag_reminders.txt"' in wf
	assert 'Optional nag reminder prompt asset _nag_reminders.txt is unavailable on ${SCRIPT_REF}; nag reminders will fail open for this run.' in wf
	assert "UNATTENDED_NAG_REMINDER_ENABLED: ${{ vars.UNATTENDED_NAG_REMINDER_ENABLED || 'false' }}" in wf
	assert "UNATTENDED_NAG_SILENT_ROUNDS: ${{ vars.UNATTENDED_NAG_SILENT_ROUNDS || '3' }}" in wf
	assert 'source scripts/nag_reminder.sh 2>/dev/null || true' in poller
	assert 'nag_reminder_enabled() { return 1; }' in poller
	assert 'nag_silent_round_threshold() { printf \'3\\n\'; }' in poller
	assert 'if nag_reminder_enabled; then' in poller
	assert 'judge_nag_attempt_limit="$(nag_silent_round_threshold)"' in poller
	assert 'judge_nag_counter_for_attempt=$((judge_silent_rounds + 1))' in poller
	assert 'judge_nag_block="$(maybe_inject_nag "orchestrate-poll-judge" "${judge_nag_counter_for_attempt}")"' in poller
	assert 'if cp "${JUDGE_PROMPT_FILE}" "${judge_attempt_prompt_file}" 2>/dev/null; then' in poller
	assert 'Could not create per-attempt judge prompt file for attempt ${attempt}; continuing with the base prompt.' in poller
	assert 'judge_json_candidate="$(extract_judge_json_with_status "${JUDGE_OUTPUT_FILE}")"' in poller
	assert 'cleaned = re.sub(r"```(?:json)?\\s*", "", raw)' in poller
	assert 'cleaned = re.sub(r"```\\s*$", "", cleaned, flags=re.MULTILINE)' in poller
	assert 'cleaned = re.sub(r"```(?:json)?\\\\s*", "", raw)' not in poller
	assert 'cleaned = re.sub(r"```\\\\s*$", "", cleaned, flags=re.MULTILINE)' not in poller


def test_task_state_helper_and_flag_are_wired_into_poller_workflow() -> None:
	wf = _workflow(ORCHESTRATE_POLL_WF)
	assert "task_state.py" in wf
	assert "ORCH_TASK_FILES_ENABLED: ${{ vars.ORCH_TASK_FILES_ENABLED || 'false' }}" in wf


def test_security_pass_dark_launch_env_and_assets_are_wired() -> None:
	# The historical test name spans the rollout; the current contract is default-on.
	wf = _workflow(ORCHESTRATE_POLL_WF)
	assert "ENABLE_SECURITY_PASS: ${{ vars.ENABLE_SECURITY_PASS || 'true' }}" in wf
	assert "MAX_SECURITY_PASS_CYCLES: ${{ vars.MAX_SECURITY_PASS_CYCLES || '5' }}" in wf
	assert "MAX_SECURITY_PASS_FIX_REISSUES: ${{ vars.MAX_SECURITY_PASS_FIX_REISSUES || '2' }}" in wf
	assert "SECURITY_PASS_CONFIDENCE_GATE: ${{ vars.SECURITY_PASS_CONFIDENCE_GATE || '8' }}" in wf
	assert "SECURITY_PASS_EXHAUSTION_JUDGE_ENABLED: ${{ vars.SECURITY_PASS_EXHAUSTION_JUDGE_ENABLED || 'true' }}" in wf
	assert "MAX_SECURITY_PASS_JUDGE_ROUNDS: ${{ vars.MAX_SECURITY_PASS_JUDGE_ROUNDS || '0' }}" in wf
	assert "MAX_SECURITY_PASS_KEEP_FIXING_ROUNDS: ${{ vars.MAX_SECURITY_PASS_KEEP_FIXING_ROUNDS || '2' }}" in wf
	assert "SECURITY_PASS_ADVISORY_DEFER_UNTIL_MERGED: ${{ vars.SECURITY_PASS_ADVISORY_DEFER_UNTIL_MERGED || 'true' }}" in wf
	assert "SECURITY_PASS_AUTO_RESET_ON_ENGINE_CHANGE: ${{ vars.SECURITY_PASS_AUTO_RESET_ON_ENGINE_CHANGE || 'true' }}" in wf
	assert "VALIDATION_STALE_PIN_AUTO_RECOVER_ENABLED: ${{ vars.VALIDATION_STALE_PIN_AUTO_RECOVER_ENABLED || 'true' }}" in wf
	assert "STAGED_SUPPORT_LATCH_AUTO_RELEASE_ENABLED: ${{ vars.STAGED_SUPPORT_LATCH_AUTO_RELEASE_ENABLED || 'true' }}" in wf
	assert "for security_prompt in mode-security-audit.txt mode-judge-security-pass-exhaustion.txt; do" in wf
	assert "_templates/mode-judge-security-pass-exhaustion.txt" in wf
	assert "WORKFLOW_EDITOR_MODEL: ${{ vars.WORKFLOW_EDITOR_MODEL || 'openai/gpt-6-sol' }}" in wf
	for asset in (
		"codex_heartbeat.sh",
		"security_audit.sh",
		"security_audit_fp_exclusions.json",
		"mode-security-audit.txt",
		"_templates/mode-security-audit.txt",
		"references/security-money-lens.txt",
		"references/output-contract.txt",
		"contracts/mode-security-audit.yml",
	):
		assert asset in wf
	# Issue #7652: the audit renders from a worktree with no
	# .codex-workflow-src/, so the output-contract reference must be staged
	# and required before the audit runs.
	poller = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")
	loop_start = poller.index("  for required_security_asset in \\\n")
	loop_end = poller.index("; do", loop_start)
	assert "prompts/references/output-contract.txt" in poller[loop_start:loop_end]
	assert "prompts/contracts/mode-security-audit.yml" in poller[loop_start:loop_end]


def test_security_pass_recovery_log_prefixes_are_registered() -> None:
	agents_text = _agents_text_with_fragments()
	for prefix in (
		"REISSUE_FILES_TOUCHED_UNION",
		"REISSUE_FILES_TOUCHED_NEW_OUTPUTS",
		"REISSUE_ORCHESTRATOR_METADATA_CARRIED",
		"REISSUE_ORCHESTRATOR_METADATA_ABSENT",
		"SECURITY_PASS_AUTO_RESET",
		"SECURITY_PASS_AUTO_RESET_SKIPPED",
		"STAGED_SUPPORT_LATCH_RELEASED",
		"STAGED_SUPPORT_LATCH_SKIP",
		"STAGED_SUPPORT_LATCH_RELEASE_SKIPPED",
		"ORCHESTRATOR_ENGINE_SHA",
	):
		assert f"- `{prefix}`" in agents_text
		assert f"LOG_PREFIX.name={prefix}" in agents_text


def test_validation_run_attribution_log_prefix_is_registered() -> None:
	agents_text = _agents_text_with_fragments()
	assert "- `VALIDATION_RUN_ATTRIBUTION`" in agents_text
	assert "LOG_PREFIX.name=VALIDATION_RUN_ATTRIBUTION" in agents_text


def test_staged_support_latch_sweep_runs_without_tracking_issues() -> None:
	wf = _workflow(ORCHESTRATE_POLL_WF)
	poller = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")
	step_start = wf.index("- name: Release staged-support latches without active projects")
	step_end = wf.index("- name: Run worktree registry GC", step_start)
	step = wf[step_start:step_end]
	assert (
		"if: ${{ !cancelled() && steps.find_tracking.outcome == 'success' "
		"&& steps.find_tracking.outputs.has_work != 'true' "
		"&& github.repository == 'shubhodeep1/coding-workflows' }}"
	) in step
	assert "STAGED_SUPPORT_LATCH_ALERT_MSG_LEVEL: ${{ vars.ALERT_MSG_LEVEL || 'WARNING' }}" in step
	assert 'STAGED_SUPPORT_LATCH_SWEEP_ONLY: "true"' in step
	assert 'run: ALERT_MSG_LEVEL="${ALERT_MSG_LEVEL:-${STAGED_SUPPORT_LATCH_ALERT_MSG_LEVEL}}" bash scripts/orchestrate_poll_process.sh' in step
	assert 'if _is_truthy "${STAGED_SUPPORT_LATCH_SWEEP_ONLY:-false}"; then' in poller
	assert "release_staged_support_needs_human_latches\n  exit 0" in poller


def test_unblock_scan_runs_without_tracking_issues() -> None:
	wf = _workflow(ORCHESTRATE_POLL_WF)
	poller = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")
	latch_start = wf.index("- name: Release staged-support latches without active projects")
	step_start = wf.index("- name: Run unblock scan without active projects")
	step_end = wf.index("- name: Run worktree registry GC", step_start)
	step = wf[step_start:step_end]
	assert latch_start < step_start < step_end
	assert (
		"if: ${{ !cancelled() && steps.find_tracking.outcome == 'success' "
		"&& steps.find_tracking.outputs.has_work != 'true' }}"
	) in step
	assert "github.repository ==" not in step
	assert 'UNBLOCK_SCAN_SWEEP_ONLY: "true"' in step
	assert "GH_TOKEN: ${{ secrets.GH_PAT }}" in step
	assert "TG_BOT_SECRET: ${{ secrets.TG_BOT_SECRET }}" in step
	assert "TG_ADMIN_CHAT_ID: ${{ vars.TG_ADMIN_CHAT_ID || '' }}" in step
	assert "ALERT_MSG_LEVEL: ${{ env.ALERT_MSG_LEVEL || vars.ALERT_MSG_LEVEL || 'WARNING' }}" in step
	assert 'PYTHONDONTWRITEBYTECODE: "1"' in step
	assert "run: bash scripts/orchestrate_poll_process.sh" in step
	# Issue #10567: the poller gates only run_unblock_scan in this mode, so the
	# step itself (latch release, post-merge verify) is never skipped.
	assert "gh_poll_optional_step_gate" not in step[:step.index("run: bash scripts/orchestrate_poll_process.sh")]
	assert step.index("run: bash scripts/orchestrate_poll_process.sh") < step.index(
		"- name: Run standalone PR sweeps without active projects"
	)
	for name, default in (
		("UNBLOCK_JUDGE_ENABLED", "true"),
		("UNBLOCK_JUDGE_MAX_DISPATCH_PER_TICK", "5"),
		("UNBLOCK_JUDGE_MIN_BLOCKED_MINUTES", "30"),
		("UNBLOCK_JUDGE_RETRY_HOURS", "6"),
		("UNBLOCK_JUDGE_FIXUP_CLOSED_BYPASS_ENABLED", "true"),
		("UNBLOCK_JUDGE_HOLD_SATISFIED_BYPASS_ENABLED", "true"),
		("UNBLOCK_JUDGE_INFLIGHT_MINUTES", "60"),
		("UNBLOCK_JUDGE_ESCALATED_RECHECK_HOURS", "24"),
	):
		assert f"{name}: ${{{{ vars.{name} || '{default}' }}}}" in step
	# PR #9839: the head-bound needs-human latch release runs first, so a
	# released PR is not judged as still blocked by the scan.
	unblock_head = (
		'if _is_truthy "${UNBLOCK_SCAN_SWEEP_ONLY:-false}"; then\n'
		'  # Before the scan, so a released PR is not judged as still blocked.\n'
		'  release_head_bound_needs_human_latches || echo "NEEDS_HUMAN_HEAD_LATCH outcome=skip reason=error rc=$?"\n'
	)
	assert unblock_head in poller
	# Issue #10567: only the scan is optional work in this block. Issue #10796:
	# with standalone recovery off, the pipeline watchdog that feeds the scan's
	# handoff file runs inside the same gate, right before the scan.
	gated = poller[poller.index(unblock_head):]
	gated = gated[gated.index("    || gh_poll_optional_step_gate unblock_scan idle; then\n"):]
	gated = gated[:gated.index("\n  fi\n") + len("\n  fi\n")]
	assert gated.endswith(
		'    run_unblock_scan || echo "UNBLOCK_SCAN outcome=skip reason=error rc=$?"\n'
		"  fi\n"
	)
	assert (
		'    if [ "${ENABLE_STANDALONE_STALL_RECOVERY:-true}" != "true" ] && declare -F run_pipeline_watchdog >/dev/null 2>&1; then\n'
		'      run_pipeline_watchdog || echo "PIPELINE_WATCHDOG outcome=skip reason=error rc=$?"\n'
		"    fi\n"
	) in gated
	assert [line.strip() for line in gated.splitlines() if line.strip() and not line.strip().startswith("#")] == [
		"|| gh_poll_optional_step_gate unblock_scan idle; then",
		'if [ "${ENABLE_STANDALONE_STALL_RECOVERY:-true}" != "true" ] && declare -F run_pipeline_watchdog >/dev/null 2>&1; then',
		'run_pipeline_watchdog || echo "PIPELINE_WATCHDOG outcome=skip reason=error rc=$?"',
		"fi",
		'run_unblock_scan || echo "UNBLOCK_SCAN outcome=skip reason=error rc=$?"',
		"fi",
	]
	# The idle-tick check after merge (#8427 P5) follows the scan, then the block exits.
	unblock_block = poller[poller.index(unblock_head):]
	unblock_block = unblock_block[:unblock_block.index("\nfi\n")]
	assert unblock_block.endswith("  exit 0")
	assert 'run_persist_postmerge_verify || echo "PERSIST postmerge outcome=error reason=rc_$?"' in unblock_block
	yaml.safe_load(wf)


def test_persist_budget_env_defaults_are_declared() -> None:
	"""Refs #8427 P6: the governor switch and caps default in the workflow env."""
	wf = _workflow(ORCHESTRATE_POLL_WF)
	for line in (
		"PERSIST_BUDGET_ENABLED: ${{ vars.PERSIST_BUDGET_ENABLED || 'true' }}",
		"PERSIST_MAX_APPROACHES: ${{ vars.PERSIST_MAX_APPROACHES || '3' }}",
		"PERSIST_MAX_ROUNDS: ${{ vars.PERSIST_MAX_ROUNDS || '5' }}",
		"PERSIST_MAX_HOURS: ${{ vars.PERSIST_MAX_HOURS || '48' }}",
		"PERSIST_REPLAN_AFTER_FAILED_ROUNDS: ${{ vars.PERSIST_REPLAN_AFTER_FAILED_ROUNDS || '3' }}",
	):
		assert wf.count(line) == 1, line
	env = yaml.safe_load(wf)["env"]
	assert env["PERSIST_MAX_ROUNDS"] == "${{ vars.PERSIST_MAX_ROUNDS || '5' }}"
	assert " acceptance_check.py persist_budget.py " in wf
	helper = (REPO_ROOT / "scripts" / "persist_budget.py").read_text(encoding="utf-8")
	for name, default in (
		("PERSIST_MAX_APPROACHES", 3),
		("PERSIST_MAX_ROUNDS", 5),
		("PERSIST_MAX_HOURS", 48),
		("PERSIST_REPLAN_AFTER_FAILED_ROUNDS", 3),
	):
		assert f'("{name}", {default},' in helper, name
	assert '_flag("PERSIST_BUDGET_ENABLED", "true")' in helper


def test_persist_orch_failure_grouping_env_defaults_are_declared() -> None:
	"""Refs #8427 P8: the grouping switch and windows default in the workflow env."""
	wf = _workflow(ORCHESTRATE_POLL_WF)
	for line in (
		"PERSIST_ORCH_FAILURE_GROUPING_ENABLED: ${{ vars.PERSIST_ORCH_FAILURE_GROUPING_ENABLED || 'true' }}",
		"PERSIST_ORCH_GROUP_WINDOW_HOURS: ${{ vars.PERSIST_ORCH_GROUP_WINDOW_HOURS || '24' }}",
		"PERSIST_ORCH_GROUP_MAX_HOURS: ${{ vars.PERSIST_ORCH_GROUP_MAX_HOURS || '12' }}",
	):
		assert wf.count(line) == 1, line
	env = yaml.safe_load(wf)["env"]
	assert env["PERSIST_ORCH_FAILURE_GROUPING_ENABLED"] == "${{ vars.PERSIST_ORCH_FAILURE_GROUPING_ENABLED || 'true' }}"
	helper = (REPO_ROOT / "scripts" / "persist_orchestrator.py").read_text(encoding="utf-8")
	assert '(os.environ.get("PERSIST_ORCH_FAILURE_GROUPING_ENABLED") or "true") == "true"' in helper
	assert "GROUP_WINDOW_HOURS_DEFAULT = 24" in helper and "GROUP_MAX_HOURS_DEFAULT = 12" in helper


def test_persist_orch_wave_check_env_defaults_are_declared() -> None:
	"""Refs #8427 P9: the between-waves check switch and wait default in the workflow env."""
	wf = _workflow(ORCHESTRATE_POLL_WF)
	for line in (
		"PERSIST_ORCH_WAVE_CHECK_ENABLED: ${{ vars.PERSIST_ORCH_WAVE_CHECK_ENABLED || 'true' }}",
		"PERSIST_ORCH_WAVE_CHECK_MAX_WAIT_MINUTES: ${{ vars.PERSIST_ORCH_WAVE_CHECK_MAX_WAIT_MINUTES || '90' }}",
	):
		assert wf.count(line) == 1, line
	env = yaml.safe_load(wf)["env"]
	assert env["PERSIST_ORCH_WAVE_CHECK_ENABLED"] == "${{ vars.PERSIST_ORCH_WAVE_CHECK_ENABLED || 'true' }}"
	assert env["PERSIST_ORCH_WAVE_CHECK_MAX_WAIT_MINUTES"] == "${{ vars.PERSIST_ORCH_WAVE_CHECK_MAX_WAIT_MINUTES || '90' }}"
	helper = (REPO_ROOT / "scripts" / "persist_orchestrator.py").read_text(encoding="utf-8")
	assert '(os.environ.get("PERSIST_ORCH_WAVE_CHECK_ENABLED") or "true") == "true"' in helper
	assert "WAVE_CHECK_MAX_WAIT_MINUTES_DEFAULT = 90" in helper
	poller = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")
	assert 'if [ "${PERSIST_ORCH_WAVE_CHECK_ENABLED:-true}" != "true" ]; then' in poller


def test_persist_orch_redecompose_env_defaults_and_optional_prompts_are_declared() -> None:
	"""Refs #8427 P10: the re-decompose switch and cap default in the workflow
	env, the helper and the poller; its prompts are staged optionally."""
	wf = _workflow(ORCHESTRATE_POLL_WF)
	for line in (
		"PERSIST_ORCH_REDECOMPOSE_ENABLED: ${{ vars.PERSIST_ORCH_REDECOMPOSE_ENABLED || 'true' }}",
		"PERSIST_ORCH_MAX_REDECOMPOSE: ${{ vars.PERSIST_ORCH_MAX_REDECOMPOSE || '2' }}",
	):
		assert wf.count(line) == 1, line
	env = yaml.safe_load(wf)["env"]
	assert env["PERSIST_ORCH_REDECOMPOSE_ENABLED"] == "${{ vars.PERSIST_ORCH_REDECOMPOSE_ENABLED || 'true' }}"
	assert env["PERSIST_ORCH_MAX_REDECOMPOSE"] == "${{ vars.PERSIST_ORCH_MAX_REDECOMPOSE || '2' }}"
	helper = (REPO_ROOT / "scripts" / "persist_orchestrator.py").read_text(encoding="utf-8")
	assert '(os.environ.get("PERSIST_ORCH_REDECOMPOSE_ENABLED") or "true") == "true"' in helper
	assert "REDECOMPOSE_MAX_DEFAULT = 2" in helper
	poller = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")
	assert '[ "${PERSIST_ORCH_REDECOMPOSE_ENABLED:-true}" = "true" ] || return 0' in poller
	assert 'porb_max="${PERSIST_ORCH_MAX_REDECOMPOSE:-2}"' in poller
	start = wf.index("for revise_asset in ")
	loop = wf[start:wf.index("          done\n", start)]
	for asset in ("prompts/mode-judge-revise-option.txt", "prompts/_templates/mode-judge-revise-option.txt",
			"prompts/mode-orchestrate-revise.txt", "prompts/_templates/mode-orchestrate-revise.txt"):
		assert asset in loop.split("\n", 1)[0], asset
		assert (REPO_ROOT / asset).is_file(), asset
	assert '.codex-workflow-src-main/${revise_asset}' in loop
	assert '[ -f "${asset_src}" ] || continue' in loop and "::error::" not in loop and "exit 1" not in loop
	# persist_orchestrator.py and orchestrate_lib.py are already staged.
	staged = wf[wf.index("for f in gh_helpers.sh "):]
	staged = staged[: staged.index("; do")]
	assert " persist_orchestrator.py " in staged and " orchestrate_lib.py " in staged
	assert (REPO_ROOT / "prompts" / "mode-judge-revise-option.txt").read_bytes() == (REPO_ROOT / "prompts" / "_templates" / "mode-judge-revise-option.txt").read_bytes()
	assert (REPO_ROOT / "prompts" / "mode-orchestrate-revise.txt").read_bytes() == (REPO_ROOT / "prompts" / "_templates" / "mode-orchestrate-revise.txt").read_bytes()


WIDENED_GATE = (
	"(steps.find_tracking.outputs.has_work == 'true' || "
	"steps.find_tracking.outputs.standalone_recovery == 'true')"
)


def _step_block(wf: str, name: str) -> str:
	start = wf.index(f"      - name: {name}\n")
	end = wf.find("\n      - name: ", start + 1)
	return wf[start:] if end == -1 else wf[start:end]


def test_standalone_stall_recovery_runs_without_tracking_issues() -> None:
	"""Issue #7183: no-project ticks still install the poller toolchain."""
	wf = _workflow(ORCHESTRATE_POLL_WF)

	find = _step_block(wf, "Find active tracking issues")
	assert "ENABLE_STANDALONE_STALL_RECOVERY: ${{ vars.ENABLE_STANDALONE_STALL_RECOVERY || 'true' }}" in find
	assert "1|true|yes|on) standalone_recovery=true ;;" in find
	assert 'echo "standalone_recovery=${standalone_recovery}" >> "$GITHUB_OUTPUT"' in find
	assert 'echo "standalone_recovery=false" >> "$GITHUB_OUTPUT"' in find
	assert "Standalone stall recovery without active projects: standalone_recovery=" in find

	for name in (
		"Setup Node.js",
		"Setup Python",
		"Install Codex CLI",
		"Install OS-level core tools",
	):
		assert f"if: {WIDENED_GATE}\n" in _step_block(wf, name), name

	validate = _step_block(wf, "Validate required environment variables")
	assert "id: validate_env\n" in validate
	assert f"if: {WIDENED_GATE}\n" in validate
	assert "continue-on-error: ${{ steps.find_tracking.outputs.has_work != 'true' }}" in validate
	assert "id: stage_support\n" in _step_block(wf, "Stage workflow support files")

	# The recovery step runs only after both idle-tick prerequisites succeeded.
	recovery = _step_block(wf, STANDALONE_SWEEP_STEP)
	assert (
		"if: steps.find_tracking.outputs.has_work != 'true' "
		"&& steps.validate_env.outcome == 'success' "
		"&& steps.stage_support.outcome == 'success'\n"
	) in recovery
	assert 'STANDALONE_RECOVERY_SWEEP_ONLY: "true"' in recovery
	assert "bash scripts/orchestrate_poll_process.sh" in recovery
	yaml.safe_load(wf)


def test_standalone_pr_sweeps_run_without_tracking_issues() -> None:
	wf = _workflow(ORCHESTRATE_POLL_WF)
	poller = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")
	unblock_start = wf.index("- name: Run unblock scan without active projects")
	step_start = wf.index("- name: Run standalone PR sweeps without active projects")
	step_end = wf.index("- name: Run worktree registry GC", step_start)
	step = wf[step_start:step_end]
	assert unblock_start < step_start < step_end
	assert "if: steps.find_tracking.outputs.has_work != 'true'" in step
	assert "github.repository ==" not in step
	assert 'STANDALONE_PR_SWEEP_ONLY: "true"' in step
	assert "GH_TOKEN: ${{ secrets.GH_PAT }}" in step
	assert "TG_BOT_SECRET: ${{ secrets.TG_BOT_SECRET }}" in step
	assert "TG_ADMIN_CHAT_ID: ${{ vars.TG_ADMIN_CHAT_ID || '' }}" in step
	assert "ALERT_MSG_LEVEL: ${{ env.ALERT_MSG_LEVEL || vars.ALERT_MSG_LEVEL || 'WARNING' }}" in step
	assert "STANDALONE_SWEEP_ALERT_MSG_LEVEL: ${{ vars.ALERT_MSG_LEVEL || 'WARNING' }}" in step
	assert 'PYTHONDONTWRITEBYTECODE: "1"' in step
	assert "ALLOW_WORKFLOW_EDITS: ${{ vars.ALLOW_WORKFLOW_EDITS || 'true' }}" in step
	assert "continue-on-error: true" in step
	assert "for f in validate_editor_audit.sh; do" in wf
	main_start = wf.index("- name: Process each tracking issue")
	main_end = wf.index("- name: Release staged-support latches without active projects", main_start)
	main_step = wf[main_start:main_end]
	for name, default in (
		("STANDALONE_CONFLICT_STUCK_ALERT_ATTEMPTS", "3"),
		("STALL_THRESHOLD_MINUTES", "120"),
		("REVIEW_RUN_MAX_RUNTIME_MINUTES", "250"),
		("MERGE_BASE_FRESHNESS_ENABLED", "true"),
		("MERGE_BASE_FRESHNESS_MAX_SYNCS", "2"),
		("ORCH_PR_AUTOFIX_FLOW_ENABLED", "true"),
	):
		line = f"{name}: ${{{{ vars.{name} || '{default}' }}}}"
		assert line in step, line
		assert line in main_step, line
	# The main poller passes the sweep level from vars, never from env (which
	# carries find_tracking's all-smoke SILENT override).
	assert "STANDALONE_SWEEP_ALERT_MSG_LEVEL: ${{ vars.ALERT_MSG_LEVEL || 'WARNING' }}" in main_step
	assert "STANDALONE_SWEEP_ALERT_MSG_LEVEL: ${{ env." not in wf
	# An older staged poller without the mode must not run its full post-loop path.
	assert "grep -q 'STANDALONE_PR_SWEEP_ONLY' scripts/orchestrate_poll_process.sh" in step
	assert "::warning::Standalone PR sweep-only support is not yet staged." in step
	assert "bash scripts/orchestrate_poll_process.sh" in step
	assert 'if _is_truthy "${STANDALONE_PR_SWEEP_ONLY:-false}"; then' in poller
	# Issue #10567: full-poller recovery is gated as optional work.
	assert (
		'if [ "${STANDALONE_PR_SWEEP_ONLY_ACTIVE}" != "true" ]; then\n'
		"  if _poll_optional_step_allowed standalone_stall_recovery; then\n"
		"    run_standalone_stall_recovery"
	) in poller
	assert poller.rstrip().endswith("_standalone_sweep_alert_level_restore")
	yaml.safe_load(wf)


STANDALONE_SWEEP_STEP = "Run standalone stall recovery without active projects"
STANDALONE_SWEEP_POLLER_GUARD = 'if _is_truthy "${STANDALONE_RECOVERY_SWEEP_ONLY:-false}"; then'


def test_standalone_recovery_sweep_runs_without_tracking_issues() -> None:
	wf = _workflow(ORCHESTRATE_POLL_WF)
	poller = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")
	steps = yaml.safe_load(wf)["jobs"]["poll"]["steps"]
	names = [step.get("name") for step in steps]
	sweep = steps[names.index(STANDALONE_SWEEP_STEP)]
	full = steps[names.index("Process each tracking issue")]
	# Exactly one of the two runs per tick, in every repository.
	assert full["if"] == "steps.find_tracking.outputs.has_work == 'true'"
	assert sweep["if"] == (
		"steps.find_tracking.outputs.has_work != 'true' "
		"&& steps.validate_env.outcome == 'success' "
		"&& steps.stage_support.outcome == 'success'"
	)
	assert "github.repository" not in sweep["if"]
	# A recovery failure must not skip the later idle-tick sweeps.
	assert sweep.get("continue-on-error") is True
	# Same order as the full poller: recovery, latch release, unblock scan.
	assert (
		names.index("Process each tracking issue")
		< names.index(STANDALONE_SWEEP_STEP)
		< names.index("Release staged-support latches without active projects")
		< names.index("Run unblock scan without active projects")
	)
	# Env parity: the full poller's env plus the sweep flag, nothing else.
	sweep_env = dict(sweep["env"])
	assert sweep_env.pop("STANDALONE_RECOVERY_SWEEP_ONLY") == "true"
	assert sweep_env == full["env"]
	for name in ("AUTOMATION_PATH_PLAN_AUTO_APPROVAL_ENABLED", "ENABLE_STANDALONE_STALL_RECOVERY", "ENABLE_STALL_JUDGE", "CLAUDE_POOL_REASON"):
		assert name in sweep_env
	# Older support copies without the mode never launch the full poller.
	run = sweep["run"]
	assert f"grep -qF '{STANDALONE_SWEEP_POLLER_GUARD}' scripts/orchestrate_poll_process.sh" in run
	assert run.index("exit 0") < run.index("bash scripts/orchestrate_poll_process.sh")
	# The poller mode runs recovery only and sits after the other sweep modes.
	# Caps are primed first so idle-tick dispatches honour concurrency_caps.yml.
	# The persistence-budget queue-pause interval is recorded right after the
	# caps prime (stuck-backlog Phase 3c; see tests/test_queue_backpressure.py).
	block = (
		STANDALONE_SWEEP_POLLER_GUARD
		+ '\n  prime_phase_concurrency_snapshot ".github/ai/concurrency_caps.yml"'
		+ "\n  # Queue-pause interval for the persistence budget (stuck-backlog Phase 3c)."
		+ "\n  queue_backpressure_record_pause_interval || true"
		+ "\n  run_standalone_stall_recovery"
		# Issue #10458: the review runner-lost re-run pass runs right after recovery.
		+ "\n  # Issue #10458: after recovery, re-run review runs that lost their runner."
		+ "\n  run_review_runner_lost_rerun || true"
		# Issue #9481: the triage-only close sweep gates stuck ai:check-triage issues.
		+ "\n  # Issue #9481: gate stuck ai:check-triage issues (any phase) on idle ticks"
		+ "\n  # too; this step forwards the full poller's env, so the kill switches apply."
		+ '\n  close_merged_issues_sweep triage_only || echo "CLOSE_MERGED_SWEEP outcome=skip reason=error mode=triage_only rc=$?"'
		+ "\n  exit 0\nfi"
	)
	assert poller.count(block) == 1
	assert poller.index('if _is_truthy "${UNBLOCK_SCAN_SWEEP_ONLY:-false}"; then') < poller.index(block)
	assert poller.index(block) < poller.index("# Process each tracking issue")


def test_engine_and_claude_steps_run_on_idle_ticks_when_needed() -> None:
	steps = yaml.safe_load(_workflow(ORCHESTRATE_POLL_WF))["jobs"]["poll"]["steps"]
	by_name = {step.get("name"): step for step in steps}
	assert "if" not in by_name["Resolve AI engine"]
	pool_if = "(steps.ai_engine.outputs.any_claude == 'true' && steps.find_tracking.outputs.capacity_wait != 'true') || (steps.find_tracking.outputs.capacity_wait == 'true' && steps.pool_window.outputs.in_window == 'true')"
	for name in ("Install Claude Code CLI", "Resolve Claude credential", "Alert on Claude pool accounts at the usage gate"):
		# Issue #7370: with a capacity tracker open the pool is probed only in
		# the hourly window. Issue-dedup-gate Phase 3: a held check-failure
		# triage candidate also installs Claude for the gate (not the alert).
		expected_if = pool_if if name.startswith("Alert") else pool_if + " || steps.dedup_gate_pending.outputs.has_pending == 'true'"
		assert by_name[name]["if"] == expected_if, name


VALIDATION_HARNESS_ENV_LINES = (
	"VALIDATION_HARNESS_HEAL_ENABLED: ${{ vars.VALIDATION_HARNESS_HEAL_ENABLED || 'true' }}",
	"VALIDATION_HARNESS_HOLD_MAX_DAYS: ${{ vars.VALIDATION_HARNESS_HOLD_MAX_DAYS || '14' }}",
	"VALIDATION_HARNESS_MAX_RESUMES_PER_FP: ${{ vars.VALIDATION_HARNESS_MAX_RESUMES_PER_FP || '2' }}",
	"VALIDATION_HARNESS_MAX_RESUMES: ${{ vars.VALIDATION_HARNESS_MAX_RESUMES || '4' }}",
	"VALIDATION_HARNESS_ROUTE_LOGIN: ${{ vars.VALIDATION_HARNESS_ROUTE_LOGIN || '' }}",
)


def test_validation_harness_hold_env_is_wired_into_both_poller_steps() -> None:
	"""Refs #7913: the harness hold switches reach every step that runs the full poller."""
	wf = _workflow(ORCHESTRATE_POLL_WF)
	for step_name in ("Process each tracking issue", STANDALONE_SWEEP_STEP):
		block = _step_block(wf, step_name)
		for line in VALIDATION_HARNESS_ENV_LINES:
			assert line in block, (step_name, line)
	poller = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")
	assert '_validation_harness_int_config VALIDATION_HARNESS_HOLD_MAX_DAYS 14 1 365' in poller
	assert '_validation_harness_int_config VALIDATION_HARNESS_MAX_RESUMES_PER_FP 2 0 100' in poller
	assert '_validation_harness_int_config VALIDATION_HARNESS_MAX_RESUMES 4 0 100' in poller
	yaml.safe_load(wf)


DEPENDENCY_WAIT_ENV_LINES = (
	"DEPENDENCY_WAIT_RESUME_ENABLED: ${{ vars.DEPENDENCY_WAIT_RESUME_ENABLED || 'true' }}",
	"DEPENDENCY_WAIT_ESCALATE_DAYS: ${{ vars.DEPENDENCY_WAIT_ESCALATE_DAYS || '7' }}",
)


def test_dependency_wait_env_is_wired_into_both_poller_steps() -> None:
	"""Refs #8291 (P8c): the security-dependency hold switches reach every full-poller step."""
	wf = _workflow(ORCHESTRATE_POLL_WF)
	for step_name in ("Process each tracking issue", STANDALONE_SWEEP_STEP):
		block = _step_block(wf, step_name)
		for line in DEPENDENCY_WAIT_ENV_LINES:
			assert block.count(line) == 1, (step_name, line)
	poller = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")
	assert 'case "$(printf \'%s\' "${DEPENDENCY_WAIT_RESUME_ENABLED:-true}" | tr \'[:upper:]\' \'[:lower:]\')" in' in poller
	assert '[[ "${DEPENDENCY_WAIT_ESCALATE_DAYS:-7}" =~ ^[0-9]{1,4}$ ]]' in poller
	security_dependency = (REPO_ROOT / "scripts" / "security_dependency.py").read_text(encoding="utf-8")
	assert 'os.environ.get("DEPENDENCY_WAIT_RESUME_ENABLED", "true")' in security_dependency
	yaml.safe_load(wf)


REVIEW_DEAD_PR_RETRY_ENV_LINES = (
	"REVIEW_DEAD_PR_RETRY_ENABLED: ${{ vars.REVIEW_DEAD_PR_RETRY_ENABLED || 'true' }}",
	"REVIEW_DEAD_PR_RETRY_AFTER_MINUTES: ${{ vars.REVIEW_DEAD_PR_RETRY_AFTER_MINUTES || '60' }}",
	"REVIEW_DEAD_PR_MAX_RETRIES: ${{ vars.REVIEW_DEAD_PR_MAX_RETRIES || '3' }}",
)


def test_review_dead_pr_retry_env_is_wired_into_both_poller_steps() -> None:
	"""Refs #10739 / issue #10931: the dead-review retry switches reach every full-poller step."""
	wf = _workflow(ORCHESTRATE_POLL_WF)
	# The idle-tick PR-sweep step is the process that runs run_review_dead_pr_retry_pass;
	# the recovery-only step exits before it but still parses the settings.
	pr_sweep_step = "Run standalone PR sweeps without active projects"
	assert 'STANDALONE_PR_SWEEP_ONLY: "true"' in _step_block(wf, pr_sweep_step)
	for step_name in ("Process each tracking issue", STANDALONE_SWEEP_STEP, pr_sweep_step):
		block = _step_block(wf, step_name)
		for line in REVIEW_DEAD_PR_RETRY_ENV_LINES:
			assert block.count(line) == 1, (step_name, line)
	poller = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")
	assert 'REVIEW_DEAD_PR_RETRY_AFTER_MINUTES="${REVIEW_DEAD_PR_RETRY_AFTER_MINUTES:-60}"' in poller
	assert 'REVIEW_DEAD_PR_MAX_RETRIES="${REVIEW_DEAD_PR_MAX_RETRIES:-3}"' in poller
	assert '"${REVIEW_DEAD_PR_RETRY_ENABLED:-true}"' in poller
	yaml.safe_load(wf)


DEPENDENCY_WAIT_RESUME_STEP = "Resume dependency waits"


def test_dependency_wait_resume_step_runs_before_tracking_gate() -> None:
	"""Refs #8291 (P8b): the resume scan runs every tick, fail-open, before the tracking-issue early exit."""
	wf = _workflow(ORCHESTRATE_POLL_WF)
	steps = yaml.safe_load(wf)["jobs"]["poll"]["steps"]
	names = [step.get("name") for step in steps]
	step = steps[names.index(DEPENDENCY_WAIT_RESUME_STEP)]
	assert (
		names.index("Stage gh retry helper")
		< names.index("Release merge-queued PRs (merge train backstop)")
		< names.index(DEPENDENCY_WAIT_RESUME_STEP)
		< names.index("Find active tracking issues")
	)
	assert "if" not in step
	assert step.get("continue-on-error") is True
	assert step["env"] == {
		"GH_TOKEN": "${{ secrets.GH_PAT }}",
		"GITHUB_REPOSITORY": "${{ github.repository }}",
		"DEPENDENCY_WAIT_RESUME_ENABLED": "${{ vars.DEPENDENCY_WAIT_RESUME_ENABLED || 'true' }}",
		"DEPENDENCY_WAIT_ESCALATE_DAYS": "${{ vars.DEPENDENCY_WAIT_ESCALATE_DAYS || '7' }}",
	}
	run = step["run"]
	assert 'helper=".codex-workflow-src/scripts/dependency_wait_resume.py"' in run
	assert 'if [ ! -f "${helper}" ] || [ -L "${helper}" ]; then' in run
	assert "::notice::DEPENDENCY_WAIT_RESUME op=scan outcome=skip reason=helper_missing" in run
	assert run.index("exit 0") < run.index("python3 -I -B")
	assert 'PYTHONDONTWRITEBYTECODE=1 python3 -I -B "${helper}" scan --repo "${GITHUB_REPOSITORY}"' in run
	assert (REPO_ROOT / "scripts" / "dependency_wait_resume.py").is_file()


def test_dependency_wait_resume_log_prefix_is_registered() -> None:
	agents_text = _agents_text_with_fragments()
	assert "- `DEPENDENCY_WAIT_RESUME`" in agents_text
	assert "LOG_PREFIX.name=DEPENDENCY_WAIT_RESUME" in agents_text


HARNESS_HEAL_AUTO_REVALIDATE_ENV_LINES = (
	"HARNESS_HEAL_AUTO_REVALIDATE_ENABLED: ${{ vars.HARNESS_HEAL_AUTO_REVALIDATE_ENABLED || 'true' }}",
)


def test_harness_heal_auto_revalidate_env_is_wired_into_both_poller_steps() -> None:
	"""Refs #8291 (P7b): the auto-revalidate switch reaches every step that runs the full poller."""
	wf = _workflow(ORCHESTRATE_POLL_WF)
	for step_name in ("Process each tracking issue", STANDALONE_SWEEP_STEP):
		block = _step_block(wf, step_name)
		for line in HARNESS_HEAL_AUTO_REVALIDATE_ENV_LINES:
			assert line in block, (step_name, line)
	poller = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")
	assert 'case "$(printf \'%s\' "${HARNESS_HEAL_AUTO_REVALIDATE_ENABLED:-}" | tr \'[:upper:]\' \'[:lower:]\')" in' in poller
	assert "harness_heal_auto_revalidate() {" in poller
	yaml.safe_load(wf)


def test_harness_heal_auto_revalidate_log_prefix_is_registered() -> None:
	agents_text = _agents_text_with_fragments()
	assert "- `HARNESS_HEAL_AUTO_REVALIDATE`" in agents_text
	assert "LOG_PREFIX.name=HARNESS_HEAL_AUTO_REVALIDATE" in agents_text


RELEASE_BLOCKER_POLLER_ENV_LINES = (
	"RELEASE_BLOCKER_HEAL_ENABLED: ${{ vars.RELEASE_BLOCKER_HEAL_ENABLED || 'true' }}",
	"RELEASE_BLOCKER_HEAL_PY: scripts/workflow_failure_heal.py",
)


def test_release_blocker_reporter_env_is_wired_into_both_poller_steps() -> None:
	"""Refs #8291: the poller's release-blocker reporter switches reach every full-poller step."""
	wf = _workflow(ORCHESTRATE_POLL_WF)
	for step_name in ("Process each tracking issue", STANDALONE_SWEEP_STEP):
		block = _step_block(wf, step_name)
		for line in RELEASE_BLOCKER_POLLER_ENV_LINES:
			assert line in block, (step_name, line)
	assert "workflow_failure_heal.py" in wf
	poller = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")
	assert 'RELEASE_BLOCKER_HEAL_ENABLED="${RELEASE_BLOCKER_HEAL_ENABLED:-true}"' in poller
	assert 'RELEASE_BLOCKER_HEAL_PY="${RELEASE_BLOCKER_HEAL_PY:-${ORCH_SCRIPTS_ROOT}/workflow_failure_heal.py}"' in poller
	assert 'RELEASE_BLOCKER_POLLER_PRODUCER_FILE="internal-orchestrate-poll.yml"' in poller
	heal = (REPO_ROOT / "scripts" / "workflow_failure_heal.py").read_text(encoding="utf-8")
	assert '"internal-orchestrate-poll.yml"' in heal


def test_final_merge_auto_resume_switch_is_wired_into_both_poller_steps() -> None:
	"""Issue #8984: the auto-resume switch defaults on in every full-poller step."""
	wf = _workflow(ORCHESTRATE_POLL_WF)
	line = "FINAL_MERGE_AUTO_RESUME_ENABLED: ${{ vars.FINAL_MERGE_AUTO_RESUME_ENABLED || 'true' }}"
	assert wf.count(line) == 2
	for step_name in ("Process each tracking issue", STANDALONE_SWEEP_STEP):
		assert line in _step_block(wf, step_name), step_name
	poller = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")
	assert 'if is_truthy "${FINAL_MERGE_AUTO_RESUME_ENABLED:-true}"; then' in poller
	assert '.final_merge_failure_kind = "final_merge_exhausted"' in poller
	agents_text = _agents_text_with_fragments()
	assert "- `FINAL_MERGE_AUTO_RESUME`" in agents_text
	assert "LOG_PREFIX.name=FINAL_MERGE_AUTO_RESUME" in agents_text
	yaml.safe_load(wf)


def test_worktree_registry_helpers_and_gc_are_wired_into_poller_workflow() -> None:
	wf = _workflow(ORCHESTRATE_POLL_WF)
	assert "worktree_registry.sh" in wf
	assert "worktree_gc.sh" in wf
	assert "ORCH_WORKTREE_REGISTRY_ENABLED: ${{ vars.ORCH_WORKTREE_REGISTRY_ENABLED || 'false' }}" in wf
	assert "ORCH_WORKTREE_TTL_SECS: ${{ vars.ORCH_WORKTREE_TTL_SECS || '3600' }}" in wf
	assert "- name: Run worktree registry GC" in wf
	assert "if: steps.find_tracking.outputs.has_work == 'true'\n        run: bash scripts/worktree_gc.sh" not in wf
	assert "run: bash scripts/worktree_gc.sh" in wf


STANDALONE_PROBE_LABELS = (
	"ai:clarification",
	"ai:planning",
	"ai:awaiting-approval",
	"ai:implementing",
	"ai:done",
	"ai:ready-to-merge",
	"ai:review-blocked",
)


def _find_tracking_step() -> dict:
	data = yaml.safe_load(_workflow(ORCHESTRATE_POLL_WF))
	return next(step for step in data["jobs"]["poll"]["steps"] if step.get("id") == "find_tracking")


def _probe_response(labeled: int = 0, state: int = 0, clarify: int = 0) -> dict:
	repository = {f"l{i}": {"totalCount": 0} for i in range(7)}
	repository["l3"]["totalCount"] = labeled
	return {"data": {"repository": repository, "state": {"issueCount": state}, "clarify": {"issueCount": clarify}}}


def _run_find_tracking(
	tmp_path: Path,
	*,
	tracking: list[dict] | None = None,
	graphql: object | None = None,
	graphql_rc: int = 0,
	enabled: str = "true",
) -> tuple[subprocess.CompletedProcess[str], dict[str, str], list[list[str]]]:
	"""Run the find_tracking step's shell body against a fake gh (issue #7284)."""
	script = _find_tracking_step()["run"].replace("${{ github.repository }}", "owner/repo")
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	runtime_dir = tmp_path / "runtime"
	runtime_dir.mkdir()
	calls_file = tmp_path / "gh_calls.jsonl"
	tracking_payload = json.dumps(tracking or [])
	graphql_payload = graphql if isinstance(graphql, str) else json.dumps(graphql if graphql is not None else _probe_response())
	gh = bin_dir / "gh"
	gh.write_text(
		"#!/usr/bin/env python3\n"
		"import json, os, sys\n"
		"args = sys.argv[1:]\n"
		"with open(os.environ['FAKE_GH_CALLS'], 'a', encoding='utf-8') as fh:\n"
		"    fh.write(json.dumps(args) + '\\n')\n"
		"if args[:2] == ['issue', 'list']:\n"
		"    sys.stdout.write(os.environ['FAKE_GH_TRACKING'])\n"
		"    sys.exit(0)\n"
		"if args[:2] == ['api', 'graphql']:\n"
		"    rc = int(os.environ['FAKE_GH_GRAPHQL_RC'])\n"
		"    if rc:\n"
		"        sys.exit(rc)\n"
		"    sys.stdout.write(os.environ['FAKE_GH_GRAPHQL'])\n"
		"    sys.exit(0)\n"
		"sys.exit(9)\n",
		encoding="utf-8",
	)
	gh.chmod(0o755)
	output_file = tmp_path / "github_output"
	output_file.write_text("", encoding="utf-8")
	env = {
		**os.environ,
		"PATH": f"{bin_dir}:{os.environ['PATH']}",
		"RUNTIME_DIR": str(runtime_dir),
		"GITHUB_OUTPUT": str(output_file),
		"GITHUB_ENV": str(tmp_path / "github_env"),
		"GITHUB_REPOSITORY": "owner/repo",
		"ENABLE_STANDALONE_STALL_RECOVERY": enabled,
		"FAKE_GH_CALLS": str(calls_file),
		"FAKE_GH_TRACKING": tracking_payload,
		"FAKE_GH_GRAPHQL": graphql_payload,
		"FAKE_GH_GRAPHQL_RC": str(graphql_rc),
	}
	for inherited in ("GH_TOKEN", "GITHUB_TOKEN", "GH_PAT", "BASH_ENV", "ENV", "WORKSPACE_PATH"):
		env.pop(inherited, None)
	# No scripts/gh_helpers.sh in tmp_path, so the step's gh_retry fallback runs.
	result = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60, check=False)
	outputs = dict(
		line.split("=", 1) for line in output_file.read_text(encoding="utf-8").splitlines() if "=" in line
	)
	calls = [json.loads(line) for line in calls_file.read_text(encoding="utf-8").splitlines()] if calls_file.exists() else []
	return result, outputs, calls


def _graphql_calls(calls: list[list[str]]) -> list[list[str]]:
	return [call for call in calls if call[:2] == ["api", "graphql"]]


def test_find_tracking_step_maps_standalone_recovery_switch() -> None:
	wf = _workflow(ORCHESTRATE_POLL_WF)
	step = _find_tracking_step()
	assert step["env"]["ENABLE_STANDALONE_STALL_RECOVERY"] == "${{ vars.ENABLE_STANDALONE_STALL_RECOVERY || 'true' }}"
	start = wf.index("- name: Find active tracking issues")
	end = wf.index("- name: Checkout repository", start)
	assert "ENABLE_STANDALONE_STALL_RECOVERY: ${{ vars.ENABLE_STANDALONE_STALL_RECOVERY || 'true' }}" in wf[start:end]


def test_find_tracking_with_tracking_issues_skips_standalone_probe(tmp_path: Path) -> None:
	result, outputs, calls = _run_find_tracking(tmp_path, tracking=[{"number": 5, "title": "Project", "labels": []}])
	assert result.returncode == 0, result.stderr
	assert outputs["has_tracking"] == "true"
	assert outputs["has_work"] == "true"
	assert not _graphql_calls(calls)
	assert "STANDALONE_STALL_PROBE" not in result.stdout


@pytest.mark.parametrize("enabled", ("false", "FALSE", "0", "off"))
def test_find_tracking_standalone_probe_disabled(tmp_path: Path, enabled: str) -> None:
	result, outputs, calls = _run_find_tracking(tmp_path, enabled=enabled)
	assert result.returncode == 0, result.stderr
	assert outputs == {"capacity_wait": "false", "pool_capacity_wait": "false", "broker_outage_open": "false", "has_tracking": "false", "standalone_recovery": "false", "has_work": "false"}
	assert "STANDALONE_STALL_PROBE outcome=skip reason=disabled" in result.stdout
	assert not _graphql_calls(calls)


@pytest.mark.parametrize(
	("counts", "has_work", "outcome"),
	(
		({}, "false", "outcome=none labeled=0 state_marker=0 clarify_marker=0"),
		({"labeled": 2}, "true", "outcome=candidates labeled=2 state_marker=0 clarify_marker=0"),
		({"state": 1}, "true", "outcome=candidates labeled=0 state_marker=1 clarify_marker=0"),
		({"clarify": 3}, "true", "outcome=candidates labeled=0 state_marker=0 clarify_marker=3"),
	),
)
def test_find_tracking_standalone_probe_counts(tmp_path: Path, counts: dict, has_work: str, outcome: str) -> None:
	result, outputs, calls = _run_find_tracking(tmp_path, graphql=_probe_response(**counts), enabled="On")
	assert result.returncode == 0, result.stderr
	assert outputs == {"capacity_wait": "false", "pool_capacity_wait": "false", "broker_outage_open": "false", "has_tracking": "false", "standalone_recovery": "true", "has_work": has_work}
	assert f"STANDALONE_STALL_PROBE {outcome}" in result.stdout
	graphql = _graphql_calls(calls)
	assert len(graphql) == 1
	call = graphql[0]
	assert "owner=owner" in call
	assert "name=repo" in call
	assert 'q_state=repo:owner/repo is:issue is:open "AI_STANDALONE_STALL_STATE_V1" in:comments' in call
	assert 'q_clarify=repo:owner/repo is:issue is:open "ai:clarification-questions" in:comments' in call
	query = next(arg for arg in call if arg.startswith("query="))
	for label in STANDALONE_PROBE_LABELS:
		assert f'labels: ["{label}"]' in query
	assert query.count("totalCount") == len(STANDALONE_PROBE_LABELS)
	assert query.count("issueCount") == 2


@pytest.mark.parametrize(
	("kwargs", "reason"),
	(
		({"graphql_rc": 1}, "graphql_failed"),
		({"graphql": "not json"}, "malformed"),
		({"graphql": {"data": {"repository": None}}}, "malformed"),
		({"graphql": {"data": {"repository": {f"l{i}": {"totalCount": 0} for i in range(6)}, "state": {"issueCount": 0}, "clarify": {"issueCount": 0}}}}, "malformed"),
		({"graphql": {"data": {"repository": {f"l{i}": {"totalCount": "1"} for i in range(7)}, "state": {"issueCount": 0}, "clarify": {"issueCount": 0}}}}, "malformed"),
	),
)
def test_find_tracking_standalone_probe_fails_open(tmp_path: Path, kwargs: dict, reason: str) -> None:
	result, outputs, _calls = _run_find_tracking(tmp_path, **kwargs)
	assert result.returncode == 0, result.stderr
	assert outputs == {"capacity_wait": "false", "pool_capacity_wait": "false", "broker_outage_open": "false", "has_tracking": "false", "standalone_recovery": "true", "has_work": "true"}
	assert f"STANDALONE_STALL_PROBE outcome=probe_failed reason={reason}" in result.stdout
	assert "::warning::Standalone stall recovery probe" in result.stdout


def test_standalone_stall_probe_log_prefix_is_registered() -> None:
	agents_text = _agents_text_with_fragments()
	assert "- `STANDALONE_STALL_PROBE`" in agents_text
	assert "LOG_PREFIX.name=STANDALONE_STALL_PROBE" in agents_text


def test_promote_cycle_runner_wait_retry_step_is_wired() -> None:
	"""Issue #10037 (G2): the poller retries a runner_wait_long promote skip."""
	wf = _workflow()
	step = _step_block(wf, "Retry a promote cycle skipped for a long runner wait")
	assert wf.index("      - name: Run worktree registry GC\n") < wf.index("      - name: Retry a promote cycle skipped for a long runner wait\n")
	# !cancelled(): an earlier failed step in the poll job must not drop the retry.
	assert "        if: ${{ !cancelled() && github.repository == 'shubhodeep1/coding-workflows' }}\n" in step
	assert "        continue-on-error: true\n" in step
	assert "          GH_TOKEN: ${{ secrets.GH_PAT }}\n" in step
	assert '          PROMOTE_CYCLE_RETRY_CHECK_ONLY: "true"\n' in step
	assert "          PROMOTE_CYCLE_ENABLED: ${{ vars.PROMOTE_CYCLE_ENABLED || 'true' }}\n" in step
	assert "          RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES: ${{ vars.RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES || '30' }}\n" in step
	assert "          ZOMBIE_RUN_MAX_QUEUED_HOURS: ${{ vars.ZOMBIE_RUN_MAX_QUEUED_HOURS || '24' }}\n" in step
	# Issue #10266: the same step retries a gate runner-wait self-cancel, capped at that many [cycle-retry] runs in 24 h on any tip.
	assert "          PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX: ${{ vars.PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX || '3' }}\n" in step
	# Issue #10886: the same step retries a cycle once the forward-merge PR lands.
	assert "          PROMOTE_CYCLE_FORWARD_MERGE_RETRY_ENABLED: ${{ vars.PROMOTE_CYCLE_FORWARD_MERGE_RETRY_ENABLED || 'true' }}\n" in step
	assert 'src=".codex-workflow-src/scripts/promote_main_cycle.sh"' in step
	assert "grep -q 'PROMOTE_CYCLE_RETRY_CHECK_ONLY' \"${src}\"" in step
	assert 'install -m 0755 "${src}" scripts/promote_main_cycle.sh' in step
	assert step.index("install -m 0755") < step.index("          bash scripts/promote_main_cycle.sh\n")
	script = (REPO_ROOT / "scripts" / "promote_main_cycle.sh").read_text(encoding="utf-8")
	assert 'PROMOTE_CYCLE_RETRY_CHECK_ONLY="${PROMOTE_CYCLE_RETRY_CHECK_ONLY:-false}"' in script


def test_promote_cycle_finish_step_is_wired() -> None:
	"""Issue #11043: the poller finishes a cycle whose smoke gate it started asynchronously."""
	wf = _workflow()
	name = "Finish a promote cycle whose smoke gate completed"
	step = _step_block(wf, name)
	# Right after the retry step, in the same poll job (no new job or trigger).
	retry_at = wf.index("      - name: Retry a promote cycle skipped for a long runner wait\n")
	finish_at = wf.index(f"      - name: {name}\n")
	assert retry_at < finish_at
	assert "      - name: " not in wf[retry_at + 10:finish_at]
	assert wf.count(f"      - name: {name}\n") == 1
	assert "        if: ${{ !cancelled() && github.repository == 'shubhodeep1/coding-workflows' }}\n" in step
	assert "        continue-on-error: true\n" in step
	assert "          GH_TOKEN: ${{ secrets.GH_PAT }}\n" in step
	assert '          PROMOTE_CYCLE_FINISH_CHECK_ONLY: "true"\n' in step
	assert "          PROMOTE_CYCLE_ENABLED: ${{ vars.PROMOTE_CYCLE_ENABLED || 'true' }}\n" in step
	assert "          PROMOTE_CYCLE_GATE_MAX_HOURS: ${{ vars.PROMOTE_CYCLE_GATE_MAX_HOURS || '24' }}\n" in step
	assert "          ZOMBIE_RUN_MAX_QUEUED_HOURS: ${{ vars.ZOMBIE_RUN_MAX_QUEUED_HOURS || '24' }}\n" in step
	assert 'src=".codex-workflow-src/scripts/promote_main_cycle.sh"' in step
	assert "grep -q 'PROMOTE_CYCLE_FINISH_CHECK_ONLY' \"${src}\"" in step
	assert step.index("grep -q 'PROMOTE_CYCLE_FINISH_CHECK_ONLY'") < step.index("exit 0") < step.index('install -m 0755 "${src}" scripts/promote_main_cycle.sh')
	assert step.index("install -m 0755") < step.index("          bash scripts/promote_main_cycle.sh\n")
	script = (REPO_ROOT / "scripts" / "promote_main_cycle.sh").read_text(encoding="utf-8")
	assert 'PROMOTE_CYCLE_FINISH_CHECK_ONLY="${PROMOTE_CYCLE_FINISH_CHECK_ONLY:-false}"' in script


def test_promote_cycle_async_log_prefixes_are_registered() -> None:
	agents_text = _agents_text_with_fragments()
	for prefix in ("PROMOTE_CYCLE_GATE_STARTED", "PROMOTE_CYCLE_FINISH"):
		assert f"- `{prefix}`" in agents_text, prefix
		assert f"LOG_PREFIX.name={prefix}" in agents_text, prefix


def test_promote_cycle_infra_retry_and_stable_merge_switches_are_wired() -> None:
	"""Issue #11980: the infra retry cap and the stable-merge switch reach the poller."""
	wf = _workflow()
	step = _step_block(wf, "Retry a promote cycle skipped for a long runner wait")
	assert "          PROMOTE_CYCLE_INFRA_RETRY_MAX: ${{ vars.PROMOTE_CYCLE_INFRA_RETRY_MAX || '3' }}\n" in step
	comment = wf[wf.index("      # Same-day retry of a promote cycle skipped with runner_wait_long"):wf.index("      - name: Retry a promote cycle skipped for a long runner wait\n")]
	assert "gate_timeout_infra" in comment and "gate_failed_infra" in comment
	pin_line = "PROMOTE_CYCLE_PIN_ENABLED: ${{ vars.PROMOTE_CYCLE_PIN_ENABLED || 'true' }}"
	merge_line = "COMPREHENSIVE_PROMOTION_STABLE_MERGE_ENABLED: ${{ vars.COMPREHENSIVE_PROMOTION_STABLE_MERGE_ENABLED || 'true' }}"
	lines = wf.splitlines()
	pin_at = [i for i, line in enumerate(lines) if line.strip() == pin_line]
	assert len(pin_at) == 2, pin_at
	for i in pin_at:
		assert lines[i + 1].strip() == merge_line, lines[i + 1]
		assert len(lines[i + 1]) - len(lines[i + 1].lstrip()) == len(lines[i]) - len(lines[i].lstrip())
	script = (REPO_ROOT / "scripts" / "promote_main_cycle.sh").read_text(encoding="utf-8")
	assert 'PROMOTE_CYCLE_INFRA_RETRY_MAX="${PROMOTE_CYCLE_INFRA_RETRY_MAX:-3}"' in script
	poller = (REPO_ROOT / "scripts" / "orchestrate_poll_process.sh").read_text(encoding="utf-8")
	assert '"${COMPREHENSIVE_PROMOTION_STABLE_MERGE_ENABLED:-true}"' in poller


def _poll_steps() -> list[dict]:
	return yaml.safe_load(_workflow())["jobs"]["poll"]["steps"]


def _history_step_index() -> int:
	return next(i for i, step in enumerate(_poll_steps()) if step.get("name") == "Fetch branch history without the memory branch")


# A direct run (main()) bypasses the tests/conftest.py strip of the repo-pinning
# git variables, so scratch-repo git calls drop them here too.
_SCRATCH_GIT_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")


def _scratch_git_env() -> dict[str, str]:
	return {k: v for k, v in os.environ.items() if k not in _SCRATCH_GIT_DROP}


def _git(cwd: Path, *args: str) -> str:
	identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
	return subprocess.run(["git", *identity, *args], cwd=cwd, env=_scratch_git_env(), check=True, capture_output=True, text=True).stdout.strip()


def _shallow_poll_checkout(tmp_path: Path) -> tuple[Path, Path]:
	"""An origin with main, a feature branch, a tag and ai-memory, cloned as the checkout step leaves it."""
	origin = tmp_path / "origin"
	origin.mkdir()
	_git(origin, "init", "-q", "-b", "main")
	for n in range(3):
		_git(origin, "commit", "-q", "--allow-empty", "-m", f"main {n}")
	_git(origin, "tag", "v1", "HEAD~1")
	_git(origin, "checkout", "-q", "-b", "ai/issue-1", "HEAD~1")
	_git(origin, "commit", "-q", "--allow-empty", "-m", "feature")
	_git(origin, "checkout", "-q", "--orphan", "ai-memory")
	for n in range(5):
		_git(origin, "commit", "-q", "--allow-empty", "-m", f"memory {n}")
	_git(origin, "checkout", "-q", "main")
	work = tmp_path / "work"
	work.mkdir()
	_git(work, "init", "-q", "-b", "main")
	_git(work, "remote", "add", "origin", origin.as_uri())
	_git(work, "fetch", "-q", "--no-tags", "--depth=1", "origin", "+refs/heads/main:refs/remotes/origin/main")
	_git(work, "checkout", "-q", "-B", "main", "refs/remotes/origin/main")
	return origin, work


def _run_history_step(
	work: Path,
	path_prefix: Path | None = None,
	replacements: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
	env = {k: v for k, v in _scratch_git_env().items() if k != "AI_MEMORY_BRANCH"}
	if path_prefix is not None:
		env["PATH"] = f"{path_prefix}{os.pathsep}{env['PATH']}"
	script = _poll_steps()[_history_step_index()]["run"]
	for old, new in (replacements or {}).items():
		# A missed swap would silently run the real (long) limits.
		assert old in script, old
		script = script.replace(old, new)
	return subprocess.run(["bash", "-c", script], cwd=work, env=env, capture_output=True, text=True, timeout=60)


def _real_tool(name: str) -> str:
	return subprocess.run(["bash", "-c", f"command -v {name}"], check=True, capture_output=True, text=True).stdout.strip()


def _write_shims(shim: Path, git_body: str, stub_sleep: bool = True) -> None:
	shim.mkdir()
	(shim / "git").write_text(git_body)
	if stub_sleep:
		(shim / "sleep").write_text("#!/bin/bash\n")
	for tool in shim.iterdir():
		tool.chmod(0o755)


def test_poll_checkout_is_shallow_and_history_step_follows_it() -> None:
	steps = _poll_steps()
	index = _history_step_index()
	assert steps[index - 1]["name"] == "Checkout repository"
	assert steps[index - 1]["with"]["fetch-depth"] == 1
	assert "if" not in steps[index] and "continue-on-error" not in steps[index]
	# Issue #12514: every fetch runs under its own limit inside the 15-minute step.
	assert steps[index]["timeout-minutes"] == 15
	run = steps[index]["run"]
	for text in (
		'timeout --kill-after="${kill_after}" "${limit}" git fetch --quiet --no-tags --prune --no-recurse-submodules',
		"attempt_limit=240 ",
		"kill_after=15 ",
		"step_limit=900 ",
		"'+refs/heads/*:refs/remotes/origin/*' '+refs/tags/*:refs/tags/*'",
		'"^refs/heads/${MEMORY_BRANCH}"',
		"fallback_limit=$(( step_limit - SECONDS - 2 * kill_after ))",
	):
		assert text in run, text


def test_history_step_fetches_all_history_except_the_memory_branch(tmp_path: Path) -> None:
	origin, work = _shallow_poll_checkout(tmp_path)
	memory_tip = _git(origin, "rev-parse", "ai-memory")
	# Twice: the second run starts from a complete clone, where --unshallow is an error.
	for _ in range(2):
		result = _run_history_step(work)
		assert result.returncode == 0, result.stderr
		assert _git(work, "rev-parse", "--is-shallow-repository") == "false"
		assert _git(work, "rev-list", "--count", "origin/main") == "3"
		assert _git(work, "merge-base", "origin/main", "origin/ai/issue-1") == _git(origin, "rev-parse", "v1")
		assert _git(work, "tag") == "v1"
		assert "origin/ai-memory" not in _git(work, "for-each-ref", "--format=%(refname:short)")
		assert subprocess.run(["git", "cat-file", "-e", memory_tip], cwd=work, env=_scratch_git_env(), capture_output=True).returncode != 0


def test_history_step_falls_back_to_every_branch(tmp_path: Path) -> None:
	_origin, work = _shallow_poll_checkout(tmp_path)
	real_git = subprocess.run(["bash", "-c", "command -v git"], check=True, capture_output=True, text=True).stdout.strip()
	shim = tmp_path / "bin"
	shim.mkdir()
	(shim / "git").write_text(f'#!/bin/bash\nfor a in "$@"; do [[ "$a" == ^* ]] && exit 128; done\nexec "{real_git}" "$@"\n')
	(shim / "sleep").write_text("#!/bin/bash\n")
	for tool in shim.iterdir():
		tool.chmod(0o755)
	result = _run_history_step(work, shim)
	assert result.returncode == 0, result.stderr
	assert "::warning::" in result.stdout
	assert _git(work, "rev-list", "--count", "origin/ai-memory") == "5"
	assert _git(work, "rev-list", "--count", "origin/main") == "3"
	for attempt in (1, 2, 3):
		assert f"POLL_HISTORY_FETCH attempt={attempt} outcome=failed exit=128 limit=240" in result.stdout
	match = re.search(r"POLL_HISTORY_FETCH attempt=fallback outcome=started limit=(\d+)", result.stdout)
	assert match, result.stdout
	assert 0 < int(match.group(1)) <= 900


def test_history_step_kills_a_hung_fetch_and_retries(tmp_path: Path) -> None:
	"""Issue #12514: a hung first fetch is killed, its lock removed, and attempt 2 succeeds."""
	_origin, work = _shallow_poll_checkout(tmp_path)
	real_git = _real_tool("git")
	real_sleep = _real_tool("sleep")
	marker = tmp_path / "hung_once"
	shim = tmp_path / "bin"
	_write_shims(
		shim,
		"#!/bin/bash\n"
		f'if [ "${{1:-}}" = "fetch" ] && [ ! -e "{marker}" ]; then\n'
		f'  touch "{marker}"\n'
		f'  touch "$("{real_git}" rev-parse --git-path shallow.lock)"\n'
		f'  exec "{real_sleep}" 600\n'
		"fi\n"
		f'exec "{real_git}" "$@"\n',
	)
	result = _run_history_step(work, shim, {"attempt_limit=240 ": "attempt_limit=2 "})
	assert result.returncode == 0, result.stdout + result.stderr
	assert marker.exists()
	assert "POLL_HISTORY_FETCH attempt=1 outcome=timeout exit=124 limit=2" in result.stdout
	assert "POLL_HISTORY_FETCH attempt=1 outcome=lock_removed" in result.stdout
	assert "(attempt 2)." in result.stdout
	assert "::warning::" not in result.stdout
	assert not (work / ".git" / "shallow.lock").exists()
	assert _git(work, "rev-parse", "--is-shallow-repository") == "false"
	assert _git(work, "rev-list", "--count", "origin/main") == "3"
	assert "origin/ai-memory" not in _git(work, "for-each-ref", "--format=%(refname:short)")


def test_history_step_first_attempt_success_fetches_once(tmp_path: Path) -> None:
	_origin, work = _shallow_poll_checkout(tmp_path)
	real_git = _real_tool("git")
	count = tmp_path / "fetch_count"
	shim = tmp_path / "bin"
	_write_shims(
		shim,
		"#!/bin/bash\n"
		f'[ "${{1:-}}" = "fetch" ] && echo x >> "{count}"\n'
		f'exec "{real_git}" "$@"\n',
	)
	result = _run_history_step(work, shim)
	assert result.returncode == 0, result.stderr
	assert count.read_text(encoding="utf-8").count("x") == 1
	assert "POLL_HISTORY_FETCH" not in result.stdout
	assert "(attempt 1)." in result.stdout


def test_history_step_fallback_never_outlives_the_step_limit(tmp_path: Path) -> None:
	"""Issue #12514: with no step time left, the fallback fetch is never started."""
	_origin, work = _shallow_poll_checkout(tmp_path)
	real_git = _real_tool("git")
	real_sleep = _real_tool("sleep")
	count = tmp_path / "fetch_count"
	shim = tmp_path / "bin"
	_write_shims(
		shim,
		"#!/bin/bash\n"
		'if [ "${1:-}" = "fetch" ]; then\n'
		f'  echo x >> "{count}"\n'
		f'  exec "{real_sleep}" 600\n'
		"fi\n"
		f'exec "{real_git}" "$@"\n',
	)
	result = _run_history_step(
		work,
		shim,
		{"attempt_limit=240 ": "attempt_limit=1 ", "kill_after=15 ": "kill_after=1 ", "step_limit=900 ": "step_limit=3 "},
	)
	assert result.returncode != 0
	for attempt in (1, 2, 3):
		assert f"POLL_HISTORY_FETCH attempt={attempt} outcome=timeout" in result.stdout
	assert "POLL_HISTORY_FETCH attempt=fallback outcome=no_time limit=0" in result.stdout
	assert "outcome=started" not in result.stdout
	assert count.read_text(encoding="utf-8").count("x") == 3


def test_orchestrate_poll_passes_security_pass_shared_fix_immediate_switch() -> None:
	"""Refs #11872 (plan D1): the shared-fix switch rides with the advisory deferral switch."""
	wf = _workflow(ORCHESTRATE_POLL_WF)
	row = "SECURITY_PASS_SHARED_FIX_IMMEDIATE: ${{ vars.SECURITY_PASS_SHARED_FIX_IMMEDIATE || 'true' }}"
	assert wf.count(row) == 2
	steps = yaml.safe_load(wf)["jobs"]["poll"]["steps"]
	with_defer = [step for step in steps if "SECURITY_PASS_ADVISORY_DEFER_UNTIL_MERGED" in (step.get("env") or {})]
	assert len(with_defer) == 2
	for step in with_defer:
		assert step["env"]["SECURITY_PASS_SHARED_FIX_IMMEDIATE"] == "${{ vars.SECURITY_PASS_SHARED_FIX_IMMEDIATE || 'true' }}", step.get("name")
	poller = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")
	assert 'if is_truthy "${SECURITY_PASS_SHARED_FIX_IMMEDIATE:-true}"; then' in poller
	assert len(wf.encode("utf-8")) < 480_000


# Issue #12165: a repository module imported by the poller's inline Python
# must be staged by "Stage workflow support files"; a consumer checkout does
# not carry it (orchestrate_plan_reference.py was missing, so the plan drift
# watch failed with reason=query_build).
_POLLER_FROM_IMPORT_RE = re.compile(r"^\s*from\s+(\w+)\s+import\b")
_POLLER_PLAIN_IMPORT_RE = re.compile(r"^\s*import\s+(\w+(?:\s*,\s*\w+)*)")
_POLLER_STAGING_LOOP_RE = re.compile(r"^\s*for\s+\w+\s+in\s+(.+?);\s*do\s*$")


def _poller_repo_imports() -> set[str]:
	names: set[str] = set()
	for source in (ORCHESTRATE_POLL_PROCESS, ORCHESTRATE_POLL_WF):
		for line in source.read_text(encoding="utf-8").splitlines():
			match = _POLLER_FROM_IMPORT_RE.match(line)
			if match:
				names.add(match.group(1))
			match = _POLLER_PLAIN_IMPORT_RE.match(line)
			if match:
				names.update(part.strip().split()[0] for part in match.group(1).split(","))
	return {name for name in names if (REPO_ROOT / "scripts" / f"{name}.py").is_file()}


def _poller_repo_imports_unstaged(step_text: str) -> set[str]:
	staged: set[str] = set()
	for line in step_text.splitlines():
		match = _POLLER_STAGING_LOOP_RE.match(line)
		if match:
			staged.update(token.removeprefix("scripts/") for token in match.group(1).split())
	return {name for name in _poller_repo_imports() if f"{name}.py" not in staged}


def test_poller_imported_repo_modules_are_staged() -> None:
	imported = _poller_repo_imports()
	# The scan must find real imports, or the check below proves nothing.
	assert {"orchestrate_lib", "orchestrate_plan_reference"} <= imported, imported
	assert _poller_repo_imports_unstaged(_step_block(_workflow(), "Stage workflow support files")) == set()


def test_poller_module_staging_check_catches_a_removed_helper() -> None:
	step = _step_block(_workflow(), "Stage workflow support files")
	loop = "for f in orchestrate_plan_reference.py; do"
	assert step.count(loop) == 1
	assert _poller_repo_imports_unstaged(step.replace(loop, "for f in ; do")) == {"orchestrate_plan_reference"}


def test_project_judge_receives_workflow_pin_facts() -> None:
	# Issue #12191: the project judge sees host-checked facts about
	# cross-repository reusable-workflow pins, built from the diffs it already fetched.
	wf = _workflow(ORCHESTRATE_POLL_WF)
	assert "for pin_facts_asset in scripts/review_workflow_pin_facts.py scripts/activation_cross_repo.py; do" in wf
	assert wf.count("REVIEW_WORKFLOW_PIN_FACTS_ENABLED: ${{ vars.REVIEW_WORKFLOW_PIN_FACTS_ENABLED || 'true' }}") == 2
	process = ORCHESTRATE_POLL_PROCESS.read_text(encoding="utf-8")
	assert '_judge_pin_diff="${RUNTIME_DIR}/judge_pin_facts_diff_${TRACKING_NUM:-0}.patch"' in process
	assert '_judge_pin_facts="${RUNTIME_DIR}/judge_workflow_pin_facts_${TRACKING_NUM:-0}.json"' in process
	assert 'cat "${_pr_diff_tmp}" >> "${_judge_pin_diff}"' in process
	assert 'is_truthy "${REVIEW_WORKFLOW_PIN_FACTS_ENABLED:-true}" && [ -f scripts/review_workflow_pin_facts.py ] && [ -s "${_judge_pin_diff}" ]' in process
	assert 'review_workflow_pin_facts.py collect --repo "${GITHUB_REPOSITORY}"' in process
	render = process.index('render --facts "${_judge_pin_facts}" --role judge')
	assert process.rindex('echo "=== OPEN PR DIFFS (truncated; in-flight) ==="', 0, render) < render
	assert render < process.index('echo "=== CI STATUS ON ${DEFAULT_BRANCH} ==="', render)
	# The reset precedes the diff loop so one project's facts never reach another.
	assert process.index('rm -f "${_judge_pin_facts}"') < process.index('cat "${_pr_diff_tmp}" >> "${_judge_pin_diff}"')


def main() -> int:
	test_stall_control_env_defaults_are_declared()
	test_persist_budget_env_defaults_are_declared()
	test_persist_orch_failure_grouping_env_defaults_are_declared()
	test_persist_orch_wave_check_env_defaults_are_declared()
	test_persist_orch_redecompose_env_defaults_and_optional_prompts_are_declared()
	test_stall_recovery_prompt_is_bootstrapped_with_main_fallback()
	test_ai_memory_schema_bootstrap_includes_revalidate_lifecycle_assets()
	test_orchestrate_workflow_ai_memory_schema_bootstrap_includes_revalidate_lifecycle_assets()
	test_nag_reminder_assets_and_judge_wiring_are_present()
	test_task_state_helper_and_flag_are_wired_into_poller_workflow()
	test_security_pass_dark_launch_env_and_assets_are_wired()
	test_security_pass_recovery_log_prefixes_are_registered()
	test_staged_support_latch_sweep_runs_without_tracking_issues()
	test_unblock_scan_runs_without_tracking_issues()
	test_standalone_stall_recovery_runs_without_tracking_issues()
	test_standalone_pr_sweeps_run_without_tracking_issues()
	test_standalone_recovery_sweep_runs_without_tracking_issues()
	test_engine_and_claude_steps_run_on_idle_ticks_when_needed()
	test_validation_harness_hold_env_is_wired_into_both_poller_steps()
	test_dependency_wait_env_is_wired_into_both_poller_steps()
	test_review_dead_pr_retry_env_is_wired_into_both_poller_steps()
	test_dependency_wait_resume_step_runs_before_tracking_gate()
	test_dependency_wait_resume_log_prefix_is_registered()
	test_harness_heal_auto_revalidate_env_is_wired_into_both_poller_steps()
	test_harness_heal_auto_revalidate_log_prefix_is_registered()
	test_release_blocker_reporter_env_is_wired_into_both_poller_steps()
	test_final_merge_auto_resume_switch_is_wired_into_both_poller_steps()
	test_worktree_registry_helpers_and_gc_are_wired_into_poller_workflow()
	test_find_tracking_step_maps_standalone_recovery_switch()
	test_standalone_stall_probe_log_prefix_is_registered()
	test_promote_cycle_runner_wait_retry_step_is_wired()
	test_promote_cycle_finish_step_is_wired()
	test_promote_cycle_async_log_prefixes_are_registered()
	test_poller_imported_repo_modules_are_staged()
	test_poller_module_staging_check_catches_a_removed_helper()
	# CI runs this file directly, so run the probe cases here too (#7284).
	import tempfile

	def _with_tmp(fn, *args) -> None:
		with tempfile.TemporaryDirectory() as tmp:
			fn(Path(tmp), *args)

	_with_tmp(test_find_tracking_with_tracking_issues_skips_standalone_probe)
	for enabled in ("false", "FALSE", "0", "off"):
		_with_tmp(test_find_tracking_standalone_probe_disabled, enabled)
	for counts, has_work, outcome in (
		({}, "false", "outcome=none labeled=0 state_marker=0 clarify_marker=0"),
		({"labeled": 2}, "true", "outcome=candidates labeled=2 state_marker=0 clarify_marker=0"),
		({"state": 1}, "true", "outcome=candidates labeled=0 state_marker=1 clarify_marker=0"),
		({"clarify": 3}, "true", "outcome=candidates labeled=0 state_marker=0 clarify_marker=3"),
	):
		_with_tmp(test_find_tracking_standalone_probe_counts, counts, has_work, outcome)
	for kwargs, reason in (
		({"graphql_rc": 1}, "graphql_failed"),
		({"graphql": "not json"}, "malformed"),
		({"graphql": {"data": {"repository": None}}}, "malformed"),
		({"graphql": {"data": {"repository": {f"l{i}": {"totalCount": 0} for i in range(6)}, "state": {"issueCount": 0}, "clarify": {"issueCount": 0}}}}, "malformed"),
		({"graphql": {"data": {"repository": {f"l{i}": {"totalCount": "1"} for i in range(7)}, "state": {"issueCount": 0}, "clarify": {"issueCount": 0}}}}, "malformed"),
	):
		_with_tmp(test_find_tracking_standalone_probe_fails_open, kwargs, reason)
	test_promote_cycle_infra_retry_and_stable_merge_switches_are_wired()
	test_poll_checkout_is_shallow_and_history_step_follows_it()
	_with_tmp(test_history_step_fetches_all_history_except_the_memory_branch)
	_with_tmp(test_history_step_falls_back_to_every_branch)
	_with_tmp(test_history_step_kills_a_hung_fetch_and_retries)
	_with_tmp(test_history_step_first_attempt_success_fetches_once)
	_with_tmp(test_history_step_fallback_never_outlives_the_step_limit)
	test_orchestrate_poll_passes_security_pass_shared_fix_immediate_switch()
	test_project_judge_receives_workflow_pin_facts()
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
