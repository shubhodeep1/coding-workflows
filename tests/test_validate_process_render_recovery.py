#!/usr/bin/env python3
"""Integration-style tests for validate preflight render recovery."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path


def _run_script(script: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
	with tempfile.TemporaryDirectory(prefix="validate-render-recovery-") as td:
		tmp_path = Path(td)
		script_path = tmp_path / "render_recovery_harness.sh"
		script_path.write_text(script, encoding="utf-8")
		script_path.chmod(0o755)
		return subprocess.run(
			["bash", str(script_path)],
			cwd=str(tmp_path),
			env=env,
			text=True,
			capture_output=True,
			timeout=60,
		)


def test_render_recovery_success_continues_pipeline() -> None:
	script = """#!/usr/bin/env bash
set -euo pipefail

PRE_FLIGHT_LOG_FILE="${RUNTIME_DIR}/validation_preflight.log"
PRE_FLIGHT_STATUS="not_run"
PRE_FLIGHT_FAILURE_CLASS="lint"
PRE_FLIGHT_RENDER_RECOVERY_ATTEMPTED="false"
HARNESS_MODE="template_generate"
HARNESS_GENERATOR_MODE="templates"
SELF_HEAL_PHASE_LOG="${RUNTIME_DIR}/self_heal_phase.log"
RENDER_EXIT_SEQUENCE="0"
PRECHECK_SEQUENCE="fail,pass"

run_template_validation_harness_renderer() {
	local next="${RENDER_EXIT_SEQUENCE%%,*}"
	if [[ "${RENDER_EXIT_SEQUENCE}" == *,* ]]; then
		RENDER_EXIT_SEQUENCE="${RENDER_EXIT_SEQUENCE#*,}"
	fi
	[ -z "${next}" ] && next=0
	if [ "${next}" -eq 0 ]; then
		return 0
	fi
	return "${next}"
}

run_preflight_checks() {
	PRE_FLIGHT_STATUS="running"
	if [ "${PRE_FLIGHT_APPEND_LOG:-false}" != "true" ]; then
		: > "${PRE_FLIGHT_LOG_FILE}"
	fi
	local next="${PRECHECK_SEQUENCE%%,*}"
	if [[ "${PRECHECK_SEQUENCE}" == *,* ]]; then
		PRECHECK_SEQUENCE="${PRECHECK_SEQUENCE#*,}"
	fi
	case "${next}" in
		pass)
			PRE_FLIGHT_STATUS="pass"
			echo "preflight-pass" >> "${PRE_FLIGHT_LOG_FILE}"
			return 0
			;;
		*)
			PRE_FLIGHT_STATUS="fail"
			echo "preflight-fail" >> "${PRE_FLIGHT_LOG_FILE}"
			return 1
			;;
	esac
}

attempt_self_heal_and_reexec() {
	printf '%s\n' "$1" >> "${SELF_HEAL_PHASE_LOG}"
	return 0
}

classify_preflight_failure()
{
	PRE_FLIGHT_FAILURE_KIND="lint"
	PRE_FLIGHT_FAILURE_REASON="shell_syntax_lint"
	return 0
}

attempt_render_recovery_after_preflight_failure()
{
	local renderer_exit=0

	if [ "${HARNESS_MODE}" != "template_generate" ] || [ "${HARNESS_GENERATOR_MODE}" != "templates" ]; then
		return 1
	fi
	if [ "${PRE_FLIGHT_RENDER_RECOVERY_ATTEMPTED:-false}" = "true" ]; then
		return 1
	fi
	if [ "${PRE_FLIGHT_FAILURE_CLASS:-non_lint}" != "lint" ]; then
		echo "Render recovery: skipping deterministic rerender because pre-flight failure class=${PRE_FLIGHT_FAILURE_CLASS:-unknown}." >> "${PRE_FLIGHT_LOG_FILE}"
		return 1
	fi

	classify_preflight_failure
	if [ "${PRE_FLIGHT_FAILURE_KIND}" != "lint" ]; then
		echo "Render recovery: skipped because pre-flight failure was classified as kind=${PRE_FLIGHT_FAILURE_KIND} reason=${PRE_FLIGHT_FAILURE_REASON}." >> "${PRE_FLIGHT_LOG_FILE}"
		return 1
	fi

	PRE_FLIGHT_RENDER_RECOVERY_ATTEMPTED="true"
	{
		echo "Render recovery: deterministic template rerender triggered after pre-flight failure."
		echo "Render recovery: preserving initial pre-flight diagnostics and attempting rerender."
		echo "Render recovery: classification kind=${PRE_FLIGHT_FAILURE_KIND} reason=${PRE_FLIGHT_FAILURE_REASON}."
	} >> "${PRE_FLIGHT_LOG_FILE}"

	if run_template_validation_harness_renderer; then
		renderer_exit=0
	else
		renderer_exit=$?
	fi

	if [ "${renderer_exit}" -ne 0 ]; then
		PRE_FLIGHT_FAILURE_KIND="render"
		PRE_FLIGHT_FAILURE_REASON="render_retry_renderer_exit_${renderer_exit}"
		echo "Render recovery: template rerender failed with exit=${renderer_exit}; fail-open to render-phase self-heal." >> "${PRE_FLIGHT_LOG_FILE}"
		return 2
	fi

	echo "Render recovery: rerender completed; re-running pre-flight checks." >> "${PRE_FLIGHT_LOG_FILE}"
	local PRE_FLIGHT_APPEND_LOG="true"
	if run_preflight_checks; then
		PRE_FLIGHT_FAILURE_KIND="none"
		PRE_FLIGHT_FAILURE_REASON="none"
		echo "Render recovery: pre-flight checks passed after deterministic rerender." >> "${PRE_FLIGHT_LOG_FILE}"
		return 0
	fi

	local tmp_log="${RUNTIME_DIR}/preflight_latest.log"
	sed -n '/Render recovery: rerender completed; re-running pre-flight checks[.]/,$p' "${PRE_FLIGHT_LOG_FILE}" > "${tmp_log}"
	if [ -s "${tmp_log}" ]; then
		PRE_FLIGHT_LOG_FILE="${tmp_log}" classify_preflight_failure
	else
		classify_preflight_failure
	fi
	echo "Render recovery: pre-flight checks still failing after deterministic rerender (kind=${PRE_FLIGHT_FAILURE_KIND} reason=${PRE_FLIGHT_FAILURE_REASON})." >> "${PRE_FLIGHT_LOG_FILE}"
	PRE_FLIGHT_FAILURE_KIND="render"
	PRE_FLIGHT_FAILURE_REASON="render_retry_post_rerender_${PRE_FLIGHT_FAILURE_REASON}"
	return 2
}

if ! run_preflight_checks; then
	render_recovery_exit=1
	if attempt_render_recovery_after_preflight_failure; then
		render_recovery_exit=0
	else
		render_recovery_exit=$?
	fi

	if [ "${render_recovery_exit}" -ne 0 ]; then
		if [ "${render_recovery_exit}" -eq 2 ]; then
			attempt_self_heal_and_reexec "render"
		else
			attempt_self_heal_and_reexec "preflight"
		fi
		echo "terminal-failure" > "${RUNTIME_DIR}/terminal.txt"
		exit 0
	fi
fi

echo "continued" > "${RUNTIME_DIR}/pipeline.txt"
"""

	with tempfile.TemporaryDirectory(prefix="validate-render-recovery-success-") as td:
		tmp_path = Path(td)
		runtime_dir = tmp_path / "runtime"
		runtime_dir.mkdir(parents=True, exist_ok=True)
		env = os.environ.copy()
		env["RUNTIME_DIR"] = str(runtime_dir)
		proc = _run_script(script, env)
		assert proc.returncode == 0, f"stdout:\n{proc.stdout}\n\nstderr:\n{proc.stderr}"
		assert (runtime_dir / "pipeline.txt").read_text(encoding="utf-8").strip() == "continued"
		assert not (runtime_dir / "terminal.txt").exists()
		assert not (runtime_dir / "self_heal_phase.log").exists()
		log = (runtime_dir / "validation_preflight.log").read_text(encoding="utf-8")
		assert "preflight-fail" in log
		assert "Render recovery: deterministic template rerender triggered after pre-flight failure." in log
		assert "Render recovery: pre-flight checks passed after deterministic rerender." in log


def test_render_recovery_fail_open_uses_render_phase_self_heal() -> None:
	script = """#!/usr/bin/env bash
set -euo pipefail

PRE_FLIGHT_LOG_FILE="${RUNTIME_DIR}/validation_preflight.log"
PRE_FLIGHT_STATUS="not_run"
PRE_FLIGHT_FAILURE_CLASS="lint"
PRE_FLIGHT_RENDER_RECOVERY_ATTEMPTED="false"
HARNESS_MODE="template_generate"
HARNESS_GENERATOR_MODE="templates"
SELF_HEAL_PHASE_LOG="${RUNTIME_DIR}/self_heal_phase.log"
RENDER_EXIT_SEQUENCE="14"
PRECHECK_SEQUENCE="fail"

run_template_validation_harness_renderer() {
	local next="${RENDER_EXIT_SEQUENCE%%,*}"
	if [[ "${RENDER_EXIT_SEQUENCE}" == *,* ]]; then
		RENDER_EXIT_SEQUENCE="${RENDER_EXIT_SEQUENCE#*,}"
	fi
	[ -z "${next}" ] && next=0
	if [ "${next}" -eq 0 ]; then
		return 0
	fi
	return "${next}"
}

run_preflight_checks() {
	PRE_FLIGHT_STATUS="running"
	if [ "${PRE_FLIGHT_APPEND_LOG:-false}" != "true" ]; then
		: > "${PRE_FLIGHT_LOG_FILE}"
	fi
	local next="${PRECHECK_SEQUENCE%%,*}"
	if [[ "${PRECHECK_SEQUENCE}" == *,* ]]; then
		PRECHECK_SEQUENCE="${PRECHECK_SEQUENCE#*,}"
	fi
	case "${next}" in
		pass)
			PRE_FLIGHT_STATUS="pass"
			echo "preflight-pass" >> "${PRE_FLIGHT_LOG_FILE}"
			return 0
			;;
		*)
			PRE_FLIGHT_STATUS="fail"
			echo "preflight-fail" >> "${PRE_FLIGHT_LOG_FILE}"
			return 1
			;;
	esac
}

attempt_self_heal_and_reexec() {
	printf '%s\n' "$1" >> "${SELF_HEAL_PHASE_LOG}"
	return 0
}

classify_preflight_failure()
{
	PRE_FLIGHT_FAILURE_KIND="lint"
	PRE_FLIGHT_FAILURE_REASON="shell_syntax_lint"
	return 0
}

attempt_render_recovery_after_preflight_failure()
{
	local renderer_exit=0

	if [ "${HARNESS_MODE}" != "template_generate" ] || [ "${HARNESS_GENERATOR_MODE}" != "templates" ]; then
		return 1
	fi
	if [ "${PRE_FLIGHT_RENDER_RECOVERY_ATTEMPTED:-false}" = "true" ]; then
		return 1
	fi
	if [ "${PRE_FLIGHT_FAILURE_CLASS:-non_lint}" != "lint" ]; then
		echo "Render recovery: skipping deterministic rerender because pre-flight failure class=${PRE_FLIGHT_FAILURE_CLASS:-unknown}." >> "${PRE_FLIGHT_LOG_FILE}"
		return 1
	fi

	classify_preflight_failure
	if [ "${PRE_FLIGHT_FAILURE_KIND}" != "lint" ]; then
		echo "Render recovery: skipped because pre-flight failure was classified as kind=${PRE_FLIGHT_FAILURE_KIND} reason=${PRE_FLIGHT_FAILURE_REASON}." >> "${PRE_FLIGHT_LOG_FILE}"
		return 1
	fi

	PRE_FLIGHT_RENDER_RECOVERY_ATTEMPTED="true"
	{
		echo "Render recovery: deterministic template rerender triggered after pre-flight failure."
		echo "Render recovery: preserving initial pre-flight diagnostics and attempting rerender."
		echo "Render recovery: classification kind=${PRE_FLIGHT_FAILURE_KIND} reason=${PRE_FLIGHT_FAILURE_REASON}."
	} >> "${PRE_FLIGHT_LOG_FILE}"

	if run_template_validation_harness_renderer; then
		renderer_exit=0
	else
		renderer_exit=$?
	fi

	if [ "${renderer_exit}" -ne 0 ]; then
		PRE_FLIGHT_FAILURE_KIND="render"
		PRE_FLIGHT_FAILURE_REASON="render_retry_renderer_exit_${renderer_exit}"
		echo "Render recovery: template rerender failed with exit=${renderer_exit}; fail-open to render-phase self-heal." >> "${PRE_FLIGHT_LOG_FILE}"
		return 2
	fi

	echo "Render recovery: rerender completed; re-running pre-flight checks." >> "${PRE_FLIGHT_LOG_FILE}"
	local PRE_FLIGHT_APPEND_LOG="true"
	if run_preflight_checks; then
		PRE_FLIGHT_FAILURE_KIND="none"
		PRE_FLIGHT_FAILURE_REASON="none"
		echo "Render recovery: pre-flight checks passed after deterministic rerender." >> "${PRE_FLIGHT_LOG_FILE}"
		return 0
	fi

	local tmp_log="${RUNTIME_DIR}/preflight_latest.log"
	sed -n '/Render recovery: rerender completed; re-running pre-flight checks[.]/,$p' "${PRE_FLIGHT_LOG_FILE}" > "${tmp_log}"
	if [ -s "${tmp_log}" ]; then
		PRE_FLIGHT_LOG_FILE="${tmp_log}" classify_preflight_failure
	else
		classify_preflight_failure
	fi
	echo "Render recovery: pre-flight checks still failing after deterministic rerender (kind=${PRE_FLIGHT_FAILURE_KIND} reason=${PRE_FLIGHT_FAILURE_REASON})." >> "${PRE_FLIGHT_LOG_FILE}"
	PRE_FLIGHT_FAILURE_KIND="render"
	PRE_FLIGHT_FAILURE_REASON="render_retry_post_rerender_${PRE_FLIGHT_FAILURE_REASON}"
	return 2
}

if ! run_preflight_checks; then
	render_recovery_exit=1
	if attempt_render_recovery_after_preflight_failure; then
		render_recovery_exit=0
	else
		render_recovery_exit=$?
	fi

	if [ "${render_recovery_exit}" -ne 0 ]; then
		if [ "${render_recovery_exit}" -eq 2 ]; then
			attempt_self_heal_and_reexec "render"
		else
			attempt_self_heal_and_reexec "preflight"
		fi
		echo "terminal-failure" > "${RUNTIME_DIR}/terminal.txt"
		exit 0
	fi
fi

echo "continued" > "${RUNTIME_DIR}/pipeline.txt"
"""

	with tempfile.TemporaryDirectory(prefix="validate-render-recovery-fail-open-") as td:
		tmp_path = Path(td)
		runtime_dir = tmp_path / "runtime"
		runtime_dir.mkdir(parents=True, exist_ok=True)
		env = os.environ.copy()
		env["RUNTIME_DIR"] = str(runtime_dir)
		proc = _run_script(script, env)
		assert proc.returncode == 0, f"stdout:\n{proc.stdout}\n\nstderr:\n{proc.stderr}"
		assert (runtime_dir / "terminal.txt").read_text(encoding="utf-8").strip() == "terminal-failure"
		assert not (runtime_dir / "pipeline.txt").exists()
		phase_log = (runtime_dir / "self_heal_phase.log").read_text(encoding="utf-8").strip().splitlines()
		assert phase_log == ["render"]
		log = (runtime_dir / "validation_preflight.log").read_text(encoding="utf-8")
		assert "Render recovery: template rerender failed with exit=14" in log


def test_render_recovery_relint_failure_uses_render_phase_self_heal() -> None:
	script = """#!/usr/bin/env bash
set -euo pipefail

PRE_FLIGHT_LOG_FILE="${RUNTIME_DIR}/validation_preflight.log"
PRE_FLIGHT_STATUS="not_run"
PRE_FLIGHT_FAILURE_CLASS="lint"
PRE_FLIGHT_RENDER_RECOVERY_ATTEMPTED="false"
HARNESS_MODE="template_generate"
HARNESS_GENERATOR_MODE="templates"
SELF_HEAL_PHASE_LOG="${RUNTIME_DIR}/self_heal_phase.log"
RENDER_CALLS_FILE="${RUNTIME_DIR}/render_calls.txt"
PRECHECK_CALLS=0

run_template_validation_harness_renderer() {
	echo "called" >> "${RENDER_CALLS_FILE}"
	return 0
}

run_preflight_checks() {
	PRE_FLIGHT_STATUS="running"
	PRECHECK_CALLS=$((PRECHECK_CALLS + 1))
	if [ "${PRE_FLIGHT_APPEND_LOG:-false}" != "true" ]; then
		: > "${PRE_FLIGHT_LOG_FILE}"
	fi
	echo "preflight-fail-${PRECHECK_CALLS}" >> "${PRE_FLIGHT_LOG_FILE}"
	PRE_FLIGHT_STATUS="fail"
	return 1
}

attempt_self_heal_and_reexec() {
	printf '%s\n' "$1" >> "${SELF_HEAL_PHASE_LOG}"
	return 0
}

classify_preflight_failure()
{
	PRE_FLIGHT_FAILURE_KIND="lint"
	PRE_FLIGHT_FAILURE_REASON="shell_syntax_lint"
	return 0
}

attempt_render_recovery_after_preflight_failure()
{
	local renderer_exit=0

	if [ "${HARNESS_MODE}" != "template_generate" ] || [ "${HARNESS_GENERATOR_MODE}" != "templates" ]; then
		return 1
	fi
	if [ "${PRE_FLIGHT_RENDER_RECOVERY_ATTEMPTED:-false}" = "true" ]; then
		return 1
	fi
	if [ "${PRE_FLIGHT_FAILURE_CLASS:-non_lint}" != "lint" ]; then
		echo "Render recovery: skipping deterministic rerender because pre-flight failure class=${PRE_FLIGHT_FAILURE_CLASS:-unknown}." >> "${PRE_FLIGHT_LOG_FILE}"
		return 1
	fi

	classify_preflight_failure
	if [ "${PRE_FLIGHT_FAILURE_KIND}" != "lint" ]; then
		echo "Render recovery: skipped because pre-flight failure was classified as kind=${PRE_FLIGHT_FAILURE_KIND} reason=${PRE_FLIGHT_FAILURE_REASON}." >> "${PRE_FLIGHT_LOG_FILE}"
		return 1
	fi

	PRE_FLIGHT_RENDER_RECOVERY_ATTEMPTED="true"
	{
		echo "Render recovery: deterministic template rerender triggered after pre-flight failure."
		echo "Render recovery: preserving initial pre-flight diagnostics and attempting rerender."
		echo "Render recovery: classification kind=${PRE_FLIGHT_FAILURE_KIND} reason=${PRE_FLIGHT_FAILURE_REASON}."
	} >> "${PRE_FLIGHT_LOG_FILE}"

	if run_template_validation_harness_renderer; then
		renderer_exit=0
	else
		renderer_exit=$?
	fi

	if [ "${renderer_exit}" -ne 0 ]; then
		PRE_FLIGHT_FAILURE_KIND="render"
		PRE_FLIGHT_FAILURE_REASON="render_retry_renderer_exit_${renderer_exit}"
		echo "Render recovery: template rerender failed with exit=${renderer_exit}; fail-open to render-phase self-heal." >> "${PRE_FLIGHT_LOG_FILE}"
		return 2
	fi

	echo "Render recovery: rerender completed; re-running pre-flight checks." >> "${PRE_FLIGHT_LOG_FILE}"
	local PRE_FLIGHT_APPEND_LOG="true"
	if run_preflight_checks; then
		PRE_FLIGHT_FAILURE_KIND="none"
		PRE_FLIGHT_FAILURE_REASON="none"
		echo "Render recovery: pre-flight checks passed after deterministic rerender." >> "${PRE_FLIGHT_LOG_FILE}"
		return 0
	fi

	local tmp_log="${RUNTIME_DIR}/preflight_latest.log"
	sed -n '/Render recovery: rerender completed; re-running pre-flight checks[.]/,$p' "${PRE_FLIGHT_LOG_FILE}" > "${tmp_log}"
	if [ -s "${tmp_log}" ]; then
		PRE_FLIGHT_LOG_FILE="${tmp_log}" classify_preflight_failure
	else
		classify_preflight_failure
	fi
	echo "Render recovery: pre-flight checks still failing after deterministic rerender (kind=${PRE_FLIGHT_FAILURE_KIND} reason=${PRE_FLIGHT_FAILURE_REASON})." >> "${PRE_FLIGHT_LOG_FILE}"
	PRE_FLIGHT_FAILURE_KIND="render"
	PRE_FLIGHT_FAILURE_REASON="render_retry_post_rerender_${PRE_FLIGHT_FAILURE_REASON}"
	return 2
}

if ! run_preflight_checks; then
	render_recovery_exit=1
	if attempt_render_recovery_after_preflight_failure; then
		render_recovery_exit=0
	else
		render_recovery_exit=$?
	fi

	if [ "${render_recovery_exit}" -ne 0 ]; then
		if [ "${render_recovery_exit}" -eq 2 ]; then
			attempt_self_heal_and_reexec "render"
		else
			attempt_self_heal_and_reexec "preflight"
		fi
		echo "terminal-failure" > "${RUNTIME_DIR}/terminal.txt"
		exit 0
	fi
fi

echo "continued" > "${RUNTIME_DIR}/pipeline.txt"
"""

	with tempfile.TemporaryDirectory(prefix="validate-render-recovery-relint-fail-") as td:
		tmp_path = Path(td)
		runtime_dir = tmp_path / "runtime"
		runtime_dir.mkdir(parents=True, exist_ok=True)
		env = os.environ.copy()
		env["RUNTIME_DIR"] = str(runtime_dir)
		proc = _run_script(script, env)
		assert proc.returncode == 0, f"stdout:\n{proc.stdout}\n\nstderr:\n{proc.stderr}"
		assert (runtime_dir / "terminal.txt").read_text(encoding="utf-8").strip() == "terminal-failure"
		assert not (runtime_dir / "pipeline.txt").exists()
		phase_log = (runtime_dir / "self_heal_phase.log").read_text(encoding="utf-8").strip().splitlines()
		assert phase_log == ["render"]
		render_calls = (runtime_dir / "render_calls.txt").read_text(encoding="utf-8").strip().splitlines()
		assert render_calls == ["called"]
		log = (runtime_dir / "validation_preflight.log").read_text(encoding="utf-8")
		assert "preflight-fail-1" in log
		assert "preflight-fail-2" in log
		assert "Render recovery: rerender completed; re-running pre-flight checks." in log
		assert "Render recovery: pre-flight checks still failing after deterministic rerender (kind=lint reason=shell_syntax_lint)." in log


def test_non_lint_preflight_failure_preserves_preflight_self_heal_path() -> None:
	# Non-lint preflight failures should bypass template rerender and route to
	# the preflight self-heal lane.
	script = """#!/usr/bin/env bash
set -euo pipefail

PRE_FLIGHT_LOG_FILE="${RUNTIME_DIR}/validation_preflight.log"
PRE_FLIGHT_STATUS="not_run"
PRE_FLIGHT_FAILURE_CLASS="non_lint"
PRE_FLIGHT_RENDER_RECOVERY_ATTEMPTED="false"
HARNESS_MODE="template_generate"
HARNESS_GENERATOR_MODE="templates"
SELF_HEAL_PHASE_LOG="${RUNTIME_DIR}/self_heal_phase.log"
RENDER_CALLS_FILE="${RUNTIME_DIR}/render_calls.txt"
PRECHECK_SEQUENCE="fail"

run_template_validation_harness_renderer() {
	echo "called" >> "${RENDER_CALLS_FILE}"
	return 0
}

run_preflight_checks() {
	PRE_FLIGHT_STATUS="running"
	if [ "${PRE_FLIGHT_APPEND_LOG:-false}" != "true" ]; then
		: > "${PRE_FLIGHT_LOG_FILE}"
	fi
	local next="${PRECHECK_SEQUENCE%%,*}"
	if [[ "${PRECHECK_SEQUENCE}" == *,* ]]; then
		PRECHECK_SEQUENCE="${PRECHECK_SEQUENCE#*,}"
	fi
	case "${next}" in
		pass)
			PRE_FLIGHT_STATUS="pass"
			echo "preflight-pass" >> "${PRE_FLIGHT_LOG_FILE}"
			return 0
			;;
		*)
			PRE_FLIGHT_STATUS="fail"
			echo "preflight-fail" >> "${PRE_FLIGHT_LOG_FILE}"
			return 1
			;;
	esac
}

attempt_self_heal_and_reexec() {
	printf '%s\n' "$1" >> "${SELF_HEAL_PHASE_LOG}"
	return 0
}

classify_preflight_failure()
{
	PRE_FLIGHT_FAILURE_KIND="lint"
	PRE_FLIGHT_FAILURE_REASON="shell_syntax_lint"
	return 0
}

attempt_render_recovery_after_preflight_failure()
{
	local renderer_exit=0

	if [ "${HARNESS_MODE}" != "template_generate" ] || [ "${HARNESS_GENERATOR_MODE}" != "templates" ]; then
		return 1
	fi
	if [ "${PRE_FLIGHT_RENDER_RECOVERY_ATTEMPTED:-false}" = "true" ]; then
		return 1
	fi
	if [ "${PRE_FLIGHT_FAILURE_CLASS:-non_lint}" != "lint" ]; then
		echo "Render recovery: skipping deterministic rerender because pre-flight failure class=${PRE_FLIGHT_FAILURE_CLASS:-unknown}." >> "${PRE_FLIGHT_LOG_FILE}"
		return 1
	fi

	classify_preflight_failure
	if [ "${PRE_FLIGHT_FAILURE_KIND}" != "lint" ]; then
		echo "Render recovery: skipped because pre-flight failure was classified as kind=${PRE_FLIGHT_FAILURE_KIND} reason=${PRE_FLIGHT_FAILURE_REASON}." >> "${PRE_FLIGHT_LOG_FILE}"
		return 1
	fi

	PRE_FLIGHT_RENDER_RECOVERY_ATTEMPTED="true"
	{
		echo "Render recovery: deterministic template rerender triggered after pre-flight failure."
		echo "Render recovery: preserving initial pre-flight diagnostics and attempting rerender."
		echo "Render recovery: classification kind=${PRE_FLIGHT_FAILURE_KIND} reason=${PRE_FLIGHT_FAILURE_REASON}."
	} >> "${PRE_FLIGHT_LOG_FILE}"

	if run_template_validation_harness_renderer; then
		renderer_exit=0
	else
		renderer_exit=$?
	fi

	if [ "${renderer_exit}" -ne 0 ]; then
		PRE_FLIGHT_FAILURE_KIND="render"
		PRE_FLIGHT_FAILURE_REASON="render_retry_renderer_exit_${renderer_exit}"
		echo "Render recovery: template rerender failed with exit=${renderer_exit}; fail-open to render-phase self-heal." >> "${PRE_FLIGHT_LOG_FILE}"
		return 2
	fi

	echo "Render recovery: rerender completed; re-running pre-flight checks." >> "${PRE_FLIGHT_LOG_FILE}"
	local PRE_FLIGHT_APPEND_LOG="true"
	if run_preflight_checks; then
		PRE_FLIGHT_FAILURE_KIND="none"
		PRE_FLIGHT_FAILURE_REASON="none"
		echo "Render recovery: pre-flight checks passed after deterministic rerender." >> "${PRE_FLIGHT_LOG_FILE}"
		return 0
	fi

	local tmp_log="${RUNTIME_DIR}/preflight_latest.log"
	sed -n '/Render recovery: rerender completed; re-running pre-flight checks[.]/,$p' "${PRE_FLIGHT_LOG_FILE}" > "${tmp_log}"
	if [ -s "${tmp_log}" ]; then
		PRE_FLIGHT_LOG_FILE="${tmp_log}" classify_preflight_failure
	else
		classify_preflight_failure
	fi
	echo "Render recovery: pre-flight checks still failing after deterministic rerender (kind=${PRE_FLIGHT_FAILURE_KIND} reason=${PRE_FLIGHT_FAILURE_REASON})." >> "${PRE_FLIGHT_LOG_FILE}"
	PRE_FLIGHT_FAILURE_KIND="render"
	PRE_FLIGHT_FAILURE_REASON="render_retry_post_rerender_${PRE_FLIGHT_FAILURE_REASON}"
	return 2
}

if ! run_preflight_checks; then
	render_recovery_exit=1
	if attempt_render_recovery_after_preflight_failure; then
		render_recovery_exit=0
	else
		render_recovery_exit=$?
	fi

	if [ "${render_recovery_exit}" -ne 0 ]; then
		if [ "${render_recovery_exit}" -eq 2 ]; then
			attempt_self_heal_and_reexec "render"
		else
			attempt_self_heal_and_reexec "preflight"
		fi
		echo "terminal-failure" > "${RUNTIME_DIR}/terminal.txt"
		exit 0
	fi
fi

echo "continued" > "${RUNTIME_DIR}/pipeline.txt"
"""

	with tempfile.TemporaryDirectory(prefix="validate-render-recovery-non-lint-") as td:
		tmp_path = Path(td)
		runtime_dir = tmp_path / "runtime"
		runtime_dir.mkdir(parents=True, exist_ok=True)
		env = os.environ.copy()
		env["RUNTIME_DIR"] = str(runtime_dir)
		proc = _run_script(script, env)
		assert proc.returncode == 0, f"stdout:\n{proc.stdout}\n\nstderr:\n{proc.stderr}"
		phase_log = (runtime_dir / "self_heal_phase.log").read_text(encoding="utf-8").strip().splitlines()
		assert phase_log == ["preflight"]
		assert not (runtime_dir / "render_calls.txt").exists()
		assert (runtime_dir / "terminal.txt").read_text(encoding="utf-8").strip() == "terminal-failure"


def test_render_recovery_relint_fail_open_uses_render_phase_self_heal() -> None:
	script = """#!/usr/bin/env bash
set -euo pipefail

PRE_FLIGHT_LOG_FILE="${RUNTIME_DIR}/validation_preflight.log"
PRE_FLIGHT_STATUS="not_run"
PRE_FLIGHT_FAILURE_CLASS="lint"
PRE_FLIGHT_RENDER_RECOVERY_ATTEMPTED="false"
HARNESS_MODE="template_generate"
HARNESS_GENERATOR_MODE="templates"
SELF_HEAL_PHASE_LOG="${RUNTIME_DIR}/self_heal_phase.log"
RENDER_CALLS_FILE="${RUNTIME_DIR}/render_calls.txt"
RENDER_EXIT_SEQUENCE="0"
PRECHECK_SEQUENCE="fail,fail"

run_template_validation_harness_renderer() {
	echo "called" >> "${RENDER_CALLS_FILE}"
	local next="${RENDER_EXIT_SEQUENCE%%,*}"
	if [[ "${RENDER_EXIT_SEQUENCE}" == *,* ]]; then
		RENDER_EXIT_SEQUENCE="${RENDER_EXIT_SEQUENCE#*,}"
	fi
	[ -z "${next}" ] && next=0
	if [ "${next}" -eq 0 ]; then
		return 0
	fi
	return "${next}"
}

run_preflight_checks() {
	PRE_FLIGHT_STATUS="running"
	if [ "${PRE_FLIGHT_APPEND_LOG:-false}" != "true" ]; then
		: > "${PRE_FLIGHT_LOG_FILE}"
	fi
	local next="${PRECHECK_SEQUENCE%%,*}"
	if [[ "${PRECHECK_SEQUENCE}" == *,* ]]; then
		PRECHECK_SEQUENCE="${PRECHECK_SEQUENCE#*,}"
	fi
	case "${next}" in
		pass)
			PRE_FLIGHT_STATUS="pass"
			echo "preflight-pass" >> "${PRE_FLIGHT_LOG_FILE}"
			return 0
			;;
		*)
			PRE_FLIGHT_STATUS="fail"
			echo "preflight-fail" >> "${PRE_FLIGHT_LOG_FILE}"
			return 1
			;;
	esac
}

attempt_self_heal_and_reexec() {
	printf '%s\n' "$1" >> "${SELF_HEAL_PHASE_LOG}"
	return 0
}

classify_preflight_failure()
{
	PRE_FLIGHT_FAILURE_KIND="lint"
	PRE_FLIGHT_FAILURE_REASON="shell_syntax_lint"
	return 0
}

attempt_render_recovery_after_preflight_failure()
{
	local renderer_exit=0

	if [ "${HARNESS_MODE}" != "template_generate" ] || [ "${HARNESS_GENERATOR_MODE}" != "templates" ]; then
		return 1
	fi
	if [ "${PRE_FLIGHT_RENDER_RECOVERY_ATTEMPTED:-false}" = "true" ]; then
		return 1
	fi
	if [ "${PRE_FLIGHT_FAILURE_CLASS:-non_lint}" != "lint" ]; then
		echo "Render recovery: skipping deterministic rerender because pre-flight failure class=${PRE_FLIGHT_FAILURE_CLASS:-unknown}." >> "${PRE_FLIGHT_LOG_FILE}"
		return 1
	fi

	classify_preflight_failure
	if [ "${PRE_FLIGHT_FAILURE_KIND}" != "lint" ]; then
		echo "Render recovery: skipped because pre-flight failure was classified as kind=${PRE_FLIGHT_FAILURE_KIND} reason=${PRE_FLIGHT_FAILURE_REASON}." >> "${PRE_FLIGHT_LOG_FILE}"
		return 1
	fi

	PRE_FLIGHT_RENDER_RECOVERY_ATTEMPTED="true"
	{
		echo "Render recovery: deterministic template rerender triggered after pre-flight failure."
		echo "Render recovery: preserving initial pre-flight diagnostics and attempting rerender."
		echo "Render recovery: classification kind=${PRE_FLIGHT_FAILURE_KIND} reason=${PRE_FLIGHT_FAILURE_REASON}."
	} >> "${PRE_FLIGHT_LOG_FILE}"

	if run_template_validation_harness_renderer; then
		renderer_exit=0
	else
		renderer_exit=$?
	fi

	if [ "${renderer_exit}" -ne 0 ]; then
		PRE_FLIGHT_FAILURE_KIND="render"
		PRE_FLIGHT_FAILURE_REASON="render_retry_renderer_exit_${renderer_exit}"
		echo "Render recovery: template rerender failed with exit=${renderer_exit}; fail-open to render-phase self-heal." >> "${PRE_FLIGHT_LOG_FILE}"
		return 2
	fi

	echo "Render recovery: rerender completed; re-running pre-flight checks." >> "${PRE_FLIGHT_LOG_FILE}"
	local PRE_FLIGHT_APPEND_LOG="true"
	if run_preflight_checks; then
		PRE_FLIGHT_FAILURE_KIND="none"
		PRE_FLIGHT_FAILURE_REASON="none"
		echo "Render recovery: pre-flight checks passed after deterministic rerender." >> "${PRE_FLIGHT_LOG_FILE}"
		return 0
	fi

	local tmp_log="${RUNTIME_DIR}/preflight_latest.log"
	sed -n '/Render recovery: rerender completed; re-running pre-flight checks[.]/,$p' "${PRE_FLIGHT_LOG_FILE}" > "${tmp_log}"
	if [ -s "${tmp_log}" ]; then
		PRE_FLIGHT_LOG_FILE="${tmp_log}" classify_preflight_failure
	else
		classify_preflight_failure
	fi
	echo "Render recovery: pre-flight checks still failing after deterministic rerender (kind=${PRE_FLIGHT_FAILURE_KIND} reason=${PRE_FLIGHT_FAILURE_REASON})." >> "${PRE_FLIGHT_LOG_FILE}"
	PRE_FLIGHT_FAILURE_KIND="render"
	PRE_FLIGHT_FAILURE_REASON="render_retry_post_rerender_${PRE_FLIGHT_FAILURE_REASON}"
	return 2
}

if ! run_preflight_checks; then
	render_recovery_exit=1
	if attempt_render_recovery_after_preflight_failure; then
		render_recovery_exit=0
	else
		render_recovery_exit=$?
	fi

	if [ "${render_recovery_exit}" -ne 0 ]; then
		if [ "${render_recovery_exit}" -eq 2 ]; then
			attempt_self_heal_and_reexec "render"
		else
			attempt_self_heal_and_reexec "preflight"
		fi
		echo "terminal-failure" > "${RUNTIME_DIR}/terminal.txt"
		exit 0
	fi
fi

echo "continued" > "${RUNTIME_DIR}/pipeline.txt"
"""

	with tempfile.TemporaryDirectory(prefix="validate-render-recovery-relint-fail-") as td:
		tmp_path = Path(td)
		runtime_dir = tmp_path / "runtime"
		runtime_dir.mkdir(parents=True, exist_ok=True)
		env = os.environ.copy()
		env["RUNTIME_DIR"] = str(runtime_dir)
		proc = _run_script(script, env)
		assert proc.returncode == 0, f"stdout:\n{proc.stdout}\n\nstderr:\n{proc.stderr}"
		assert (runtime_dir / "terminal.txt").read_text(encoding="utf-8").strip() == "terminal-failure"
		assert not (runtime_dir / "pipeline.txt").exists()
		phase_log = (runtime_dir / "self_heal_phase.log").read_text(encoding="utf-8").strip().splitlines()
		assert phase_log == ["render"]
		render_calls = (runtime_dir / "render_calls.txt").read_text(encoding="utf-8").strip().splitlines()
		assert render_calls == ["called"]
		log = (runtime_dir / "validation_preflight.log").read_text(encoding="utf-8")
		assert log.count("preflight-fail") == 2
		assert "Render recovery: rerender completed; re-running pre-flight checks." in log
		assert "Render recovery: pre-flight checks still failing after deterministic rerender (kind=lint reason=shell_syntax_lint)." in log


# --- #11464: real-function tests for the docker compose plugin probe ---------
# The tests above copy function bodies inline. The two tests below extract the
# real run_preflight_checks() and attempt_render_recovery_after_preflight_failure()
# from scripts/validate_process.sh so they fail when the production code drifts.

_VALIDATE_PROCESS_PATH = Path(__file__).resolve().parents[1] / "scripts" / "validate_process.sh"


def _extract_validate_process_function(name: str) -> str:
	text = _VALIDATE_PROCESS_PATH.read_text(encoding="utf-8")
	match = re.search(
		rf"^{re.escape(name)}\(\)\n\{{\n.*?^\}}\n",
		text,
		flags=re.MULTILINE | re.DOTALL,
	)
	assert match is not None, f"could not extract {name}() from {_VALIDATE_PROCESS_PATH}"
	return match.group(0)


def _run_real_preflight_harness(docker_stub_body: str, harness_tail: str) -> tuple[subprocess.CompletedProcess[str], str]:
	run_preflight_fn = _extract_validate_process_function("run_preflight_checks")
	render_recovery_fn = _extract_validate_process_function("attempt_render_recovery_after_preflight_failure")
	with tempfile.TemporaryDirectory(prefix="validate-compose-plugin-probe-") as td:
		tmp_path = Path(td)
		work_dir = tmp_path / "work"
		runtime_dir = tmp_path / "runtime"
		bin_dir = tmp_path / "bin"
		for d in (work_dir / "validation" / "tests", runtime_dir, bin_dir):
			d.mkdir(parents=True, exist_ok=True)
		(work_dir / "validation" / "docker-compose.test.yml").write_text(
			"services:\n  app:\n    image: busybox\n", encoding="utf-8"
		)
		canary = work_dir / "validation" / "tests" / "00_canary.sh"
		canary.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
		canary.chmod(0o755)
		docker_stub = bin_dir / "docker"
		docker_stub.write_text("#!/usr/bin/env bash\n" + docker_stub_body, encoding="utf-8")
		docker_stub.chmod(0o755)
		log_file = runtime_dir / "validation_preflight.log"
		script = (
			"#!/usr/bin/env bash\n"
			"set -euo pipefail\n"
			f'RUNTIME_DIR="{runtime_dir}"\n'
			f'PRE_FLIGHT_LOG_FILE="{log_file}"\n'
			'PRE_FLIGHT_STATUS="not_run"\n'
			'PRE_FLIGHT_FAILURE_CLASS="none"\n'
			'PRE_FLIGHT_RENDER_RECOVERY_ATTEMPTED="false"\n'
			'HARNESS_MODE="template_generate"\n'
			'HARNESS_GENERATOR_MODE="templates"\n'
			'RUNNER_NAME="do-runner-test"\n'
			"classify_preflight_failure()\n{\n"
			'\tPRE_FLIGHT_FAILURE_KIND="lint"\n'
			'\tPRE_FLIGHT_FAILURE_REASON="shell_syntax_lint"\n'
			"\treturn 0\n}\n"
			"run_template_validation_harness_renderer()\n{\n\treturn 1\n}\n"
			+ render_recovery_fn
			+ run_preflight_fn
			+ harness_tail
		)
		script_path = tmp_path / "compose_plugin_probe_harness.sh"
		script_path.write_text(script, encoding="utf-8")
		env = os.environ.copy()
		env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
		proc = subprocess.run(
			["bash", str(script_path)],
			cwd=str(work_dir),
			env=env,
			text=True,
			capture_output=True,
			timeout=60,
		)
		log = log_file.read_text(encoding="utf-8") if log_file.exists() else ""
		return proc, log


def test_preflight_missing_compose_plugin_is_non_lint_and_skips_rerender() -> None:
	# Simulates a runner without the compose plugin: every `docker compose ...`
	# call fails with docker's unknown-flag usage error (#11464).
	docker_stub_body = (
		'if [ "${1:-}" = "compose" ]; then\n'
		"\techo \"unknown shorthand flag: 'f' in -f\" >&2\n"
		'\techo "See \'docker --help\'." >&2\n'
		"\texit 1\n"
		"fi\n"
		"exit 0\n"
	)
	harness_tail = (
		"run_preflight_checks || true\n"
		"attempt_render_recovery_after_preflight_failure || true\n"
		'echo "CLASS=${PRE_FLIGHT_FAILURE_CLASS}"\n'
		'echo "STATUS=${PRE_FLIGHT_STATUS}"\n'
	)
	proc, log = _run_real_preflight_harness(docker_stub_body, harness_tail)
	assert proc.returncode == 0, f"stdout:\n{proc.stdout}\n\nstderr:\n{proc.stderr}"
	assert "Pre-flight: docker compose plugin not available on this runner" in log
	assert "CLASS=non_lint" in proc.stdout
	assert "STATUS=fail" in proc.stdout
	assert "docker compose plugin not available on runner do-runner-test" in proc.stderr
	assert "YAML must use space indentation" not in proc.stderr
	assert "skipping deterministic rerender" in log
	assert "deterministic template rerender triggered" not in log


def test_preflight_compose_config_failure_keeps_yaml_message_and_lint_class() -> None:
	# Plugin present (`docker compose version` succeeds) but `config` fails:
	# the existing YAML/schema message and class lint must be unchanged.
	docker_stub_body = (
		'if [ "${1:-}" = "compose" ] && [ "${2:-}" = "version" ]; then\n'
		'\techo "Docker Compose version v2.29.0"\n'
		"\texit 0\n"
		"fi\n"
		'for arg in "$@"; do\n'
		'\tif [ "${arg}" = "config" ]; then\n'
		'\t\techo "yaml: line 3: found character that cannot start any token" >&2\n'
		"\t\texit 1\n"
		"\tfi\n"
		"done\n"
		"exit 0\n"
	)
	harness_tail = (
		"run_preflight_checks || true\n"
		'echo "CLASS=${PRE_FLIGHT_FAILURE_CLASS}"\n'
	)
	proc, log = _run_real_preflight_harness(docker_stub_body, harness_tail)
	assert proc.returncode == 0, f"stdout:\n{proc.stdout}\n\nstderr:\n{proc.stderr}"
	assert "CLASS=lint" in proc.stdout
	assert "Compose syntax/validation check failed." in log
	assert (
		"docker compose config failed (YAML/schema invalid). Common cause: YAML must use space indentation, not tabs."
		in proc.stderr
	)
	assert "docker compose plugin not available" not in log


def main() -> int:
	test_render_recovery_success_continues_pipeline()
	test_render_recovery_fail_open_uses_render_phase_self_heal()
	test_render_recovery_relint_failure_uses_render_phase_self_heal()
	test_non_lint_preflight_failure_preserves_preflight_self_heal_path()
	test_render_recovery_relint_fail_open_uses_render_phase_self_heal()
	test_preflight_missing_compose_plugin_is_non_lint_and_skips_rerender()
	test_preflight_compose_config_failure_keeps_yaml_message_and_lint_class()
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
