#!/usr/bin/env bash
set -euo pipefail
# Release gate `validate-scripts` "Unit tests" leg runner (#11674).
#
# The "Unit tests" step of `.github/workflows/test-and-mark-stable.yml` used to
# run the hand-picked command list below serially in one matrix leg (78 minutes
# in run 50933949825). It now runs as RELEASE_GATE_UNIT_TESTS_LEG_COUNT legs;
# leg RELEASE_GATE_UNIT_TESTS_LEG_INDEX runs the `NR % total == index` slice of
# the list, the same split CI's `tests-system-python` legs use (AD-1).
#
# One entry is one whole command line, run unchanged: a multi-file pytest line
# stays a single entry, so the tests covered and how each one runs are the
# same as in the serial step. tests/test_release_validate_scripts_legs.py
# checks that every entry lands in exactly one leg.
#
# #11819: the old five-file promote-cycle pytest line (40m41s of leg 1 in run
# 51341789738) is now five one-file entries, so its time spreads over five
# legs. Each file still runs once, the same way (`python3 -m pytest -q <file>`).
# They are the last five entries, so entries before them keep their legs, and
# their order sets their legs (1-5): test_orchestrate_poll_promote_cycle.py on
# leg 2 and test_promote_main_cycle.py on leg 3, the two legs with the most
# headroom. tests/test_release_validate_scripts_legs.py pins that order. Add
# new entries below them (after the last one): legs take `NR % total == n`, so
# an entry inserted above them moves all five to other legs; re-check the leg
# timings before doing that.
#
# Usage:
#   release_gate_validate_scripts_leg.sh list              print every entry
#   release_gate_validate_scripts_leg.sh select <i> <n>    print leg i of n
#   release_gate_validate_scripts_leg.sh [run]             run leg INDEX of COUNT
#
# Defaults (index 0 of 1) run the whole list, as the serial step did (§8).
#
# Per-test time limit (issue #11980): RELEASE_GATE_PYTEST_TIMEOUT_SECS (default
# 600; 0 turns it off; other whole numbers are clamped to 60..2400 (anything
# that is not a whole number warns and uses 600), below the job's
# 45-minute limit). When the pytest-timeout plugin imports, `run` exports
# PYTEST_ADDOPTS with --timeout=<n> --timeout-method=signal, so a hung pytest
# test fails and is named instead of the leg being cancelled. Lines that run
# `python3 tests/x.py` directly do not read PYTEST_ADDOPTS. Logs one line:
#   RELEASE_GATE_PYTEST_TIMEOUT outcome=on|disabled|plugin_missing secs=<n>
# plugin_missing also warns and runs the leg as before.
# An invalid index or count, or a leg with no commands, fails the leg so a
# misconfigured split can never pass with tests silently dropped.

release_gate_unit_tests_commands()
{
	cat <<'COMMANDS'
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_orchestrate_lib.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_orchestrate_integration_ahead_by_gate.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_orchestrate_poll_noop_suspicious_recovery.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_state_snapshot.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_run_substate_ledger.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_lint_pr_body_auto_close.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_lint_plan_archival_completeness.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_lint_plan_decisions.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_check_integration_pr_readiness.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_mark_stable_release_tag_refspec_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_test_and_mark_stable_review_blocked_budget.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_test_and_mark_stable_clarify_negative_outputs.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_test_and_mark_stable_alt_model_phase_diagnostics.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_targeted_file_context.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_phase_prompt_untrusted_context_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_security_audit_workflow_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_detect_editor_changes_lost.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_autofix_review_pipeline_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_autofix_editor_noop_cascade_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_autofix_force_tick_repository_env.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_rb_judge_self_run_exclusion.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_rereview_and_approval_rubric.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_surface_prompt_hardening.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_validate_editor_audit.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_apply_fixes_reviewer_manifest_validation.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_reject_verify.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_stall_recovery_pr_lookup.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_editor_fifo_drain.py
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests/test_editor_watchdog_kill_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_subissue_closing_pr.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_fingerprint_state_selfheal.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_stall_loop_and_churn_fixes.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_stall_freshness_branch_fallback.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_retrigger_inflight_direct_fallback.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_linked_pr_implementation_guard.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_actions_runs_fetch_unconfirmed_warning.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_conflict_resolve_smoke_deterministic.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_conflict_resolve_retry_prelude_render.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_conflict_manifest_union_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests/test_review_conflict_resolve_sandbox_only.py
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests/test_conflict_guard_hook_template_merge.py
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests/test_conflict_ai_asset_take_base.py
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests/test_integration_conflict_park.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_cost_audit_semble_metrics.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_workflow_log_analysis_failure_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_phase_skip_gate_telemetry_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_workflow_gh_retry_fallback_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_semble_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_judge_semble_prefetch_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_judge_interim_round_trip.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_codex_stall_guard_scripts.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_memory_record_schema.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_render_prompt_foundation.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_assemble_prompt.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_render_prompt_core_modes.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_render_prompt_review_judge_modes.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_render_prompt_validate_analytics_modes.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_synthesise_smoke.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_implement_semble_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_record_id_format_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_clarify_informal_detect.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_repo_root_helper.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_generate_resource_id.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_update_repo_tree.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_validate_semble_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_validate_driver_synthesised_filter.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_validation_refresh_runner.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_validation_discovery_bootstrap.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_validate_workflow_validate_bootstrap.py
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider tests/test_render_validation_templates_shell_quoting.py tests/test_validation_harness_sandbox.py tests/test_validate_driver_credential_scrub.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_codex_thread_reuse_core.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_codex_skip_git_repo_check_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_workspace_init.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_workspace_safety_check.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_workspace_hooks.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_workspace_cache_maintenance.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_family_node_runtime.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_orchestrate_poll_workflow_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_task_state.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_task_state_unblock.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_workflow_overlay_orchestrator.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_mcp_handshake_probe.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_setup_serena_toml.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_serena_stats_emit.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_validate_process_template_mode.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_semble_workflow_parity_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_drift_audit_job.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_audit_consumer_drift.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_update_workflows_guardrails.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_fingerprint_quarantine.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_conflict_resolve_retry_state.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_consumer_artifact_cleanup_preserves_tracked.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_verify_integration_fingerprints_tiers.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_verify_integration_fingerprints_post_capture_evolution.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_review_conflict_resolve_reasoning_step_down.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_smoke_alert_silencing_contract.py
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests/test_auto_release_stable.py
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests/test_orchestrate_poll_promote_cycle.py
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests/test_promote_main_cycle.py
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests/test_implement_blocked_verdict_terminalizes.py
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests/test_apply_analysis_on_main.py
COMMANDS
}

release_gate_unit_tests_validate_leg()
{
	local leg_index="$1"
	local leg_count="$2"
	if ! [[ "${leg_count}" =~ ^[0-9]+$ ]] || ! [[ "${leg_index}" =~ ^[0-9]+$ ]] \
		|| [ "${leg_count}" -lt 1 ] || [ "${leg_index}" -ge "${leg_count}" ]; then
		echo "::error::Invalid release gate unit-tests leg '${leg_index}' of '${leg_count}'."
		return 1
	fi
}

release_gate_unit_tests_select()
{
	local leg_index="$1"
	local leg_count="$2"
	release_gate_unit_tests_validate_leg "${leg_index}" "${leg_count}" || return 1
	release_gate_unit_tests_commands | awk -v n="${leg_index}" -v total="${leg_count}" 'NR % total == n'
}

# Issue #11980: set the per-test limit for the leg's pytest lines (see the header).
release_gate_unit_tests_pytest_timeout()
{
	local timeout_secs="${RELEASE_GATE_PYTEST_TIMEOUT_SECS:-600}"
	if ! [[ "${timeout_secs}" =~ ^[0-9]+$ ]]; then
		echo "::warning::RELEASE_GATE_PYTEST_TIMEOUT_SECS must be a non-negative integer; using 600."
		timeout_secs=600
	else
		# Strip leading zeros first, so a zero-padded value keeps its number.
		timeout_secs="${timeout_secs#"${timeout_secs%%[!0]*}"}"
		timeout_secs="${timeout_secs:-0}"
		if [ "${#timeout_secs}" -gt 4 ]; then
			# More than 4 significant digits: above the clamp ceiling.
			timeout_secs=9999
		fi
	fi
	timeout_secs=$((10#${timeout_secs}))
	if [ "${timeout_secs}" -eq 0 ]; then
		echo "RELEASE_GATE_PYTEST_TIMEOUT outcome=disabled secs=0"
		return 0
	fi
	if [ "${timeout_secs}" -lt 60 ]; then
		timeout_secs=60
	elif [ "${timeout_secs}" -gt 2400 ]; then
		timeout_secs=2400
	fi
	if ! PYTHONDONTWRITEBYTECODE=1 python3 -c 'import pytest_timeout' >/dev/null 2>&1; then
		echo "::warning::pytest-timeout is not installed; the unit-tests leg runs without a per-test limit."
		echo "RELEASE_GATE_PYTEST_TIMEOUT outcome=plugin_missing secs=${timeout_secs}"
		return 0
	fi
	export PYTEST_ADDOPTS="${PYTEST_ADDOPTS:+${PYTEST_ADDOPTS} }--timeout=${timeout_secs} --timeout-method=signal"
	echo "RELEASE_GATE_PYTEST_TIMEOUT outcome=on secs=${timeout_secs}"
}

release_gate_unit_tests_run()
{
	local leg_index="${RELEASE_GATE_UNIT_TESTS_LEG_INDEX:-0}"
	local leg_count="${RELEASE_GATE_UNIT_TESTS_LEG_COUNT:-1}"
	local leg_commands=()
	local total_commands
	local leg_command
	local leg_rc
	release_gate_unit_tests_validate_leg "${leg_index}" "${leg_count}" || return 1
	total_commands="$(release_gate_unit_tests_commands | wc -l | tr -d '[:space:]')"
	mapfile -t leg_commands < <(release_gate_unit_tests_select "${leg_index}" "${leg_count}")
	if [ "${#leg_commands[@]}" -eq 0 ]; then
		echo "::error::Release gate unit-tests leg ${leg_index} of ${leg_count} has no tests (${total_commands} commands in total)."
		return 1
	fi
	echo "release gate unit-tests leg ${leg_index}/${leg_count}: ${#leg_commands[@]} of ${total_commands} commands"
	release_gate_unit_tests_pytest_timeout
	for leg_command in "${leg_commands[@]}"; do
		echo "+ ${leg_command}"
		# Stop at the first failure, as the serial step's `set -e` did.
		leg_rc=0
		bash -c "set -euo pipefail; ${leg_command}" || leg_rc=$?
		if [ "${leg_rc}" -ne 0 ]; then
			echo "::error::release gate unit-tests leg ${leg_index}/${leg_count} failed (exit ${leg_rc}): ${leg_command}"
			return "${leg_rc}"
		fi
	done
}

case "${1:-run}" in
	list)
		release_gate_unit_tests_commands
		;;
	select)
		if [ "$#" -ne 3 ]; then
			echo "usage: $0 select <index> <count>" >&2
			exit 2
		fi
		release_gate_unit_tests_select "$2" "$3"
		;;
	run)
		release_gate_unit_tests_run
		;;
	*)
		echo "usage: $0 [list|select <index> <count>|run]" >&2
		exit 2
		;;
esac
