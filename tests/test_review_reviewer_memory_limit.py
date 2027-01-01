#!/usr/bin/env python3
"""Contract: the reviewer watchdog caps one attempt's memory (issue #10660).

One `opencode` reviewer grew to 12-14 GB RSS on the 16 GB hosted runner (runs
47312782034, 47316201755, 47316319199) and the runner was shut down, taking the
whole review panel with it. ``execute_reviewer_attempt`` now sums the RSS of
the attempt's process tree on every watchdog tick and kills an attempt that
reaches ``REVIEWER_MAX_RSS_MB_EFFECTIVE`` as a non-retryable ``memory_limit``
failure, so the slot fails and the panel goes on with the other slots.

These tests run the real ``execute_reviewer_attempt`` (and the real watchdog,
classifiers, result line and ``scripts/codex_stall_guard.sh`` wrapper) against
a fake reviewer that allocates real, touched memory.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "review_run_reviewers.sh"
STALL_GUARD = REPO_ROOT / "scripts" / "codex_stall_guard.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import workflow_failure_heal as heal  # noqa: E402

SLOT_MODEL = "openai/gpt-6-luna"
SAFE_NAME = "openai_gpt-6-luna"
FAKE_ALLOC_MB = 300

REAL_FUNCTIONS = (
	"reviewer_tree_rss_mb",
	"read_codex_stall_guard_state",
	"reviewer_turn_count",
	"reviewer_tool_repeat_detected",
	"reviewer_classify_retryable_failure",
	"reviewer_attempt_result_failure_class",
	"reviewer_attempt_result_line",
	"reviewer_attempt_result_emit_prelaunch",
	"reviewer_redact_error_text",
	"reviewer_non_retryable_detail_line",
	"reviewer_strip_opencode_output_file",
	"execute_reviewer_attempt",
)

STUBS = """
emit_run_budget_gate_note() { :; }
emit_reviewer_substate() { printf 'SUBSTATE %s\\n' "$1" >> "${SUBSTATE_LOG}"; }
reviewer_prepare_reasoning_configs() { :; }
opencode_require_bootstrap() { return 0; }
maybe_inject_nag() { :; }
reviewer_log_cache_attempt() { :; }
gh_review_pr_state() { printf 'open\\n'; }
reviewer_materialize_opencode_json_text() { cp "$1" "$2"; return 0; }
reviewer_output_has_findings() { return 1; }
reviewer_output_has_explicit_none() { grep -q 'NONE' "$1"; }
normalize_openrouter_usage() { :; }
nag_reminder_enabled() { return 1; }
"""

FAKE_REVIEWER = (
	"import os, sys, time\n"
	"sys.stdin.read()\n"
	"chunks = [b'x' * (25 * 2**20) for _ in range(int(os.environ['FAKE_ALLOC_MB']) // 25)]\n"
	"print('NONE', flush=True)\n"
	"time.sleep(float(os.environ['FAKE_SLEEP_SECS']))\n"
)


def _script_text() -> str:
	return SCRIPT.read_text(encoding="utf-8")


def _extract_shell_function(text: str, name: str) -> str:
	start = text.find(f"{name}() {{\n")
	assert start != -1, f"function {name} not found"
	end = text.find("\n}\n", start)
	assert end != -1, f"function {name} has no closing brace"
	return text[start : end + 3]


def _rss_limit_block(text: str) -> str:
	start = text.find("REVIEWER_MAX_RSS_MB_DEFAULT=6000\n")
	assert start != -1, "expected the REVIEWER_MAX_RSS_MB setting block"
	end = text.find("\nfi\n", start)
	assert end != -1
	return text[start : end + 4]


def _require_proc() -> None:
	if not Path("/proc/self/status").is_file():
		pytest.skip("needs /proc to measure process RSS")
	if not os.access(STALL_GUARD, os.X_OK):
		pytest.skip("scripts/codex_stall_guard.sh is not executable in this checkout")


def _run_attempt(tmp: Path, *, limit_mb: int, alloc_mb: int, sleep_secs: float) -> dict[str, object]:
	text = _script_text()
	functions = "\n".join(_extract_shell_function(text, name) for name in REAL_FUNCTIONS)
	helpers = tmp / "opencode_helpers.sh"
	helpers.write_text(
		"opencode_run_cmd() {\n\texec python3 -c \"${FAKE_REVIEWER_PY}\"\n}\n",
		encoding="utf-8",
	)
	writer = tmp / "write_opencode_config.sh"
	writer.write_text("exit 0\n", encoding="utf-8")
	prompt = tmp / "prompt.txt"
	prompt.write_text("Review this diff.\n", encoding="utf-8")
	log_file = tmp / "slot.log"
	substate_log = tmp / "substates.log"
	state_file = tmp / "state.txt"
	sentinel_pr = str(900000 + (os.getpid() % 99999))

	script = (
		"set -euo pipefail\n"
		f"{STUBS}\n{functions}\n"
		f"REVIEWER_MAX_RSS_MB_EFFECTIVE={int(limit_mb)}\n"
		"REVIEWER_MAX_STEPS_EFFECTIVE=120\n"
		"REVIEWER_TOOL_REPEAT_LIMIT_EFFECTIVE=10\n"
		'CODEX_STALL_GUARD_HELPER="${STALL_GUARD_PATH}"\n'
		'CODEX_HEARTBEAT_HELPER="/nonexistent/codex_heartbeat.sh"\n'
		'prompt_file="${PROMPT_PATH}"\n'
		f'safe_name="{SAFE_NAME}"\n'
		f'slot_model="{SLOT_MODEL}"\n'
		f'effective_model="{SLOT_MODEL}"\n'
		'log_file="${SLOT_LOG}"\n'
		'output_file="${SLOT_LOG}.out"\n'
		"output_prefix=pass1\n"
		"reviewer_watchdog_sleep=1\n"
		"reviewer_idle_timeout=120\n"
		"reviewer_max_wall=120\n"
		"reviewer_silent_rounds=0\n"
		'reviewer_opencode_config_path="${WORK_DIR}/opencode.json"\n'
		'reviewer_opencode_workspace="${WORK_DIR}"\n'
		'execute_reviewer_attempt "attempt 1" 1 ""\n'
		"{\n"
		'\tprintf "OUTCOME=%s\\n" "${REVIEWER_ATTEMPT_OUTCOME}"\n'
		'\tprintf "RETRYABLE=%s\\n" "${REVIEWER_ATTEMPT_RETRYABLE_CLASS}"\n'
		'\tprintf "WD_REASON=%s\\n" "${REVIEWER_ATTEMPT_WD_REASON}"\n'
		'\tprintf "CMD_RC=%s\\n" "${REVIEWER_ATTEMPT_CMD_RC}"\n'
		'\tprintf "PEAK=%s\\n" "${REVIEWER_ATTEMPT_PEAK_RSS_MB}"\n'
		'\tprintf "CLASS=%s\\n" "${REVIEWER_ATTEMPT_RESULT_CLASS}"\n'
		'\tprintf "DETAIL=%s" "$(reviewer_non_retryable_detail_line "${slot_model}" "${effective_model}" 1 '
		'"${REVIEWER_ATTEMPT_CMD_RC}" "${REVIEWER_ATTEMPT_RESULT_CLASS}" "${REVIEWER_ATTEMPT_PEAK_RSS_MB}" "${SLOT_LOG}")"\n'
		'} > "${STATE_PATH}"\n'
	)
	env = os.environ.copy()
	for key in ("CODEX_RUN_BUDGET_START_EPOCH", "CODEX_RUN_BUDGET_SOFT_DEADLINE_EPOCH", "CODEX_HEARTBEAT_SLOT_LABEL"):
		env.pop(key, None)
	env.update(
		{
			"PYTHONDONTWRITEBYTECODE": "1",
			"FAKE_REVIEWER_PY": FAKE_REVIEWER,
			"FAKE_ALLOC_MB": str(alloc_mb),
			"FAKE_SLEEP_SECS": str(sleep_secs),
			"OPENCODE_HELPERS_PATH": str(helpers),
			"OPENCODE_CONFIG_WRITER_PATH": str(writer),
			"STALL_GUARD_PATH": str(STALL_GUARD),
			"PROMPT_PATH": str(prompt),
			"SLOT_LOG": str(log_file),
			"SUBSTATE_LOG": str(substate_log),
			"STATE_PATH": str(state_file),
			"WORK_DIR": str(tmp),
			"PR_NUMBER": sentinel_pr,
			"REPOSITORY": "example/repo",
			"GITHUB_ENV": str(tmp / "github_env"),
			"CODEX_HEARTBEAT_ENABLED": "1",
			"CODEX_HEARTBEAT_INTERVAL_SECS": "1",
			"CODEX_STALL_GUARD_ENABLED": "false",
			"CODEX_STALL_HEARTBEAT_DIR": str(tmp / "heartbeats"),
		}
	)
	started = time.monotonic()
	proc = subprocess.run(
		["bash", "-c", script],
		cwd=str(tmp),
		env=env,
		capture_output=True,
		text=True,
		timeout=90,
		check=False,
	)
	state: dict[str, str] = {}
	if state_file.is_file():
		for line in state_file.read_text(encoding="utf-8").splitlines():
			key, _sep, value = line.partition("=")
			state[key] = value
	return {
		"returncode": proc.returncode,
		"stdout": proc.stdout,
		"stderr": proc.stderr,
		"elapsed": time.monotonic() - started,
		"state": state,
		"log": log_file.read_text(encoding="utf-8") if log_file.is_file() else "",
		"substates": substate_log.read_text(encoding="utf-8") if substate_log.is_file() else "",
	}


def test_runaway_reviewer_is_killed_as_memory_limit_and_attempt_returns() -> None:
	_require_proc()
	with tempfile.TemporaryDirectory(prefix="reviewer-memory-limit-") as td:
		result = _run_attempt(Path(td), limit_mb=100, alloc_mb=FAKE_ALLOC_MB, sleep_secs=60)

		assert result["returncode"] == 0, result["stderr"]
		assert result["elapsed"] < 45, result["elapsed"]
		state = result["state"]
		assert state["OUTCOME"] == "failed", result
		assert state["RETRYABLE"] == "", result
		assert state["WD_REASON"] == "memory_limit", result
		assert state["CMD_RC"] != "0", result

		log = str(result["log"])
		assert re.search(
			rf"Reviewer {re.escape(SLOT_MODEL)} killed — process tree RSS \d+MB reached the memory limit of 100MB\.",
			log,
		), log
		assert "(memory limit 100MB, exit=" in log and "); not retried." in log, log
		attempt_lines = [line for line in log.splitlines() if line.startswith("REVIEWER_ATTEMPT_RESULT ")]
		assert len(attempt_lines) == 1, log
		assert re.fullmatch(
			rf"REVIEWER_ATTEMPT_RESULT pass=pass1 slot={re.escape(SAFE_NAME)} attempt=1 model={re.escape(SLOT_MODEL)} "
			r"exit_code=\d+ duration_secs=\d+ wd_reason=memory_limit stall_state=none "
			r"failure_class=memory_limit output_bytes=\d+ peak_rss_mb=\d+",
			attempt_lines[0],
		), attempt_lines[0]
		assert "failure classified as retryable" not in log
		# A memory-cap kill is a plain slot failure, not Stalled / TimedOut.
		substates = str(result["substates"]).splitlines()
		assert substates[-1] == "SUBSTATE Failed", substates
		assert "SUBSTATE Stalled" not in substates and "SUBSTATE TimedOut" not in substates

		# The wrapper's signal snapshot is a valid heal-grammar line. It tags this
		# slot's processes, unless five other processes on the host are larger
		# than the fake reviewer. _reviewer_kill_pid TERMs the wrapper before
		# the reviewer, so this snapshot is taken while the fake reviewer is
		# alive (CI runs 47455663514 and 47473451652 failed here when the
		# reviewer was TERMed first and the snapshot saw only host processes).
		snapshots = [line for line in str(result["stderr"]).splitlines() if line.startswith("RUNNER_RESOURCE_SNAPSHOT: ")]
		assert snapshots, result["stderr"]
		for line in snapshots:
			assert heal.valid_runner_resource_snapshot(line) == line, line
			for tag in re.findall(r"@([A-Za-z0-9_.-]+):", line):
				assert tag == SAFE_NAME, line
		signal_lines = [line for line in snapshots if " reason=signal signum=15" in line]
		assert len(signal_lines) == 1, snapshots
		top_rss = re.search(r" top_rss=(\S+)", signal_lines[0]).group(1)
		entries = top_rss.split(",")
		if f"@{SAFE_NAME}:" not in top_rss:
			assert len(entries) == 5 and all(int(entry.rsplit(":", 1)[1]) >= FAKE_ALLOC_MB for entry in entries), signal_lines[0]


@pytest.mark.parametrize("limit_mb", [0, 4000])
def test_reviewer_under_cap_or_cap_off_is_not_killed(limit_mb: int) -> None:
	_require_proc()
	with tempfile.TemporaryDirectory(prefix="reviewer-memory-ok-") as td:
		result = _run_attempt(Path(td), limit_mb=limit_mb, alloc_mb=150, sleep_secs=2.5)

		assert result["returncode"] == 0, result["stderr"]
		state = result["state"]
		assert state["OUTCOME"] == "success", result
		assert state["WD_REASON"] == "", result
		log = str(result["log"])
		assert "memory limit" not in log
		assert "failure_class=ok" in log, log


def _extract_kill_helper(text: str) -> str:
	start = text.find("  _reviewer_kill_pid()\n")
	assert start != -1, "_reviewer_kill_pid not found"
	end = text.find("\n  }\n", start)
	assert end != -1
	return text[start : end + 5]


def test_watchdog_kill_reaches_non_exec_grandchild_and_wrapper_snapshots_first() -> None:
	# Issue #10660: production runs opencode as a non-exec grandchild of the
	# wrapper (the `bash -c` shim, scripts/opencode_helpers.sh). The kill must
	# reach it even when it ignores TERM, and the wrapper's signal snapshot must
	# be printed while the shim is still alive.
	_require_proc()
	kill_helper = _extract_kill_helper(_script_text())
	with tempfile.TemporaryDirectory(prefix="reviewer-kill-grandchild-") as td:
		tmp = Path(td)
		grandchild_pid_file = tmp / "grandchild.pid"
		grandchild = (
			"import os, signal, sys, time\n"
			"signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
			"open(sys.argv[1], 'w').write(str(os.getpid()))\n"
			"time.sleep(60)\n"
		)
		script = (
			"set -euo pipefail\n"
			f"{kill_helper}\n"
			'"${STALL_GUARD_PATH}" --phase review_run_reviewers --stdout-file "${WORK_DIR}/out" --stderr-file "${WORK_DIR}/err" '
			'--activity-file "${WORK_DIR}/hb" --status-file "${WORK_DIR}/status" '
			'-- bash -c \'python3 -c "$1" "$2"; echo shim-done\' shim "${GRANDCHILD_PY}" "${GRANDCHILD_PID_FILE}" < /dev/null &\n'
			"wrapper=$!\n"
			'for _ in $(seq 1 100); do [ -s "${GRANDCHILD_PID_FILE}" ] && break; sleep 0.1; done\n'
			'_reviewer_kill_pid "${wrapper}"\n'
			'wait "${wrapper}" 2>/dev/null || true\n'
		)
		env = os.environ.copy()
		env.pop("CODEX_RUN_BUDGET_START_EPOCH", None)
		env.pop("CODEX_RUN_BUDGET_SOFT_DEADLINE_EPOCH", None)
		env.update(
			{
				"PYTHONDONTWRITEBYTECODE": "1",
				"STALL_GUARD_PATH": str(STALL_GUARD),
				"WORK_DIR": str(tmp),
				"GRANDCHILD_PY": grandchild,
				"GRANDCHILD_PID_FILE": str(grandchild_pid_file),
				"CODEX_HEARTBEAT_ENABLED": "1",
				"CODEX_HEARTBEAT_INTERVAL_SECS": "30",
				"CODEX_HEARTBEAT_SLOT_LABEL": SAFE_NAME,
				"CODEX_STALL_GUARD_ENABLED": "false",
				"CODEX_STALL_HEARTBEAT_DIR": str(tmp / "heartbeats"),
			}
		)
		proc = subprocess.run(["bash", "-c", script], cwd=str(tmp), env=env, capture_output=True, text=True, timeout=60, check=False)
		assert proc.returncode == 0, proc.stderr
		assert grandchild_pid_file.is_file(), proc.stderr
		grandchild_pid = int(grandchild_pid_file.read_text(encoding="utf-8"))
		alive = True
		for _ in range(50):
			try:
				status = Path(f"/proc/{grandchild_pid}/status").read_text(encoding="utf-8")
			except OSError:
				alive = False
				break
			if re.search(r"^State:\s+Z", status, re.MULTILINE):
				alive = False
				break
			time.sleep(0.1)
		if alive:
			try:
				os.kill(grandchild_pid, 9)
			except OSError:
				pass
		assert not alive, "the TERM-ignoring grandchild survived _reviewer_kill_pid"
		signal_lines = [line for line in proc.stderr.splitlines() if line.startswith("RUNNER_RESOURCE_SNAPSHOT: ") and " reason=signal signum=15" in line]
		assert len(signal_lines) == 1, proc.stderr
		assert heal.valid_runner_resource_snapshot(signal_lines[0]) == signal_lines[0], signal_lines[0]


def test_watchdog_kill_reaches_child_of_shim_without_wrapper() -> None:
	# Issue #10660: on the no-wrapper fallback (execute_reviewer_attempt's
	# `( exec ... ) &` branch, or a wrapper without python3) the kill target is
	# the `bash -c` shim itself, in the job's own process group. The shim dies on
	# the first TERM and orphans its non-exec child, so the child must be reached
	# through the PIDs read before any signal.
	if not Path("/proc/self/status").is_file():
		pytest.skip("needs /proc")
	kill_helper = _extract_kill_helper(_script_text())
	with tempfile.TemporaryDirectory(prefix="reviewer-kill-no-wrapper-") as td:
		tmp = Path(td)
		child_pid_file = tmp / "child.pid"
		child = (
			"import os, signal, sys, time\n"
			"signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
			"open(sys.argv[1], 'w').write(str(os.getpid()))\n"
			"time.sleep(60)\n"
		)
		script = (
			"set -euo pipefail\n"
			f"{kill_helper}\n"
			'( exec bash -c \'python3 -c "$1" "$2"; echo shim-done\' shim "${CHILD_PY}" "${CHILD_PID_FILE}" < /dev/null ) > /dev/null 2>&1 &\n'
			"shim=$!\n"
			'for _ in $(seq 1 100); do [ -s "${CHILD_PID_FILE}" ] && break; sleep 0.1; done\n'
			'_reviewer_kill_pid "${shim}"\n'
			'wait "${shim}" 2>/dev/null || true\n'
		)
		env = os.environ.copy()
		env.update({"PYTHONDONTWRITEBYTECODE": "1", "CHILD_PY": child, "CHILD_PID_FILE": str(child_pid_file)})
		proc = subprocess.run(["bash", "-c", script], cwd=str(tmp), env=env, capture_output=True, text=True, timeout=60, check=False)
		assert proc.returncode == 0, proc.stderr
		assert child_pid_file.is_file(), proc.stderr
		child_pid = int(child_pid_file.read_text(encoding="utf-8"))
		alive = True
		for _ in range(50):
			try:
				status = Path(f"/proc/{child_pid}/status").read_text(encoding="utf-8")
			except OSError:
				alive = False
				break
			if re.search(r"^State:\s+Z", status, re.MULTILINE):
				alive = False
				break
			time.sleep(0.1)
		if alive:
			try:
				os.kill(child_pid, 9)
			except OSError:
				pass
		assert not alive, "the TERM-ignoring child of the shim survived _reviewer_kill_pid"


def test_tree_rss_fails_open_on_bad_or_gone_pid() -> None:
	fn = _extract_shell_function(_script_text(), "reviewer_tree_rss_mb")
	script = (
		f"set -euo pipefail\n{fn}\n"
		'for pid in "" abc "1;id" 999999999; do\n'
		'\tout="$(reviewer_tree_rss_mb "${pid}")"\n'
		'\tprintf "[%s]\\n" "${out}"\n'
		"done\n"
	)
	proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False, timeout=30)
	assert proc.returncode == 0, proc.stderr
	assert proc.stdout.splitlines() == ["[]", "[]", "[]", "[]"]


def test_tree_rss_sums_descendants() -> None:
	if not Path("/proc/self/status").is_file():
		pytest.skip("needs /proc")
	fn = _extract_shell_function(_script_text(), "reviewer_tree_rss_mb")
	script = (
		f"set -euo pipefail\n{fn}\n"
		"( python3 -c \"import time; b = b'x' * (120 * 2**20); time.sleep(3)\" ) &\n"
		"child=$!\n"
		"sleep 1.5\n"
		'reviewer_tree_rss_mb "$$"\n'
		'wait "${child}" || true\n'
	)
	proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False, timeout=30)
	assert proc.returncode == 0, proc.stderr
	assert proc.stdout.strip().isdigit(), proc.stdout
	assert int(proc.stdout.strip()) >= 120, proc.stdout


@pytest.mark.parametrize(
	("raw", "expected", "warns"),
	[
		(None, "6000", False),
		("", "6000", False),
		("0", "0", False),
		("2500", "2500", False),
		("0600", "600", False),
		("512", "512", False),
		("511", "6000", True),
		("6", "6000", True),
		("0100", "6000", True),
		("abc", "6000", True),
		("-1", "6000", True),
		("1234567", "6000", True),
		("1;id", "6000", True),
	],
)
def test_rss_limit_setting_parse(raw: str | None, expected: str, warns: bool) -> None:
	block = _rss_limit_block(_script_text())
	env = os.environ.copy()
	env.pop("REVIEWER_MAX_RSS_MB", None)
	if raw is not None:
		env["REVIEWER_MAX_RSS_MB"] = raw
	proc = subprocess.run(
		["bash", "-c", f"set -euo pipefail\n{block}\nprintf '%s\\n' \"${{REVIEWER_MAX_RSS_MB_EFFECTIVE}}\"\n"],
		env=env,
		capture_output=True,
		text=True,
		check=False,
		timeout=30,
	)
	assert proc.returncode == 0, proc.stderr
	assert proc.stdout.strip() == expected
	assert ("::warning::REVIEWER_MAX_RSS_MB=" in proc.stderr) is warns


def test_watchdog_memory_branch_and_wrapper_label_wiring() -> None:
	text = _script_text()
	attempt = _extract_shell_function(text, "execute_reviewer_attempt")
	assert "printf 'memory_limit' > \"${wd_reason_file}\"" in attempt
	assert "exit 147" in attempt
	assert "max_steps|tool_repeat|memory_limit)" in attempt
	assert attempt.count('CODEX_HEARTBEAT_SLOT_LABEL="${safe_name:-}" "${CODEX_') == 2
	# The substate arm runs before the rc-based Stalled / TimedOut arms.
	assert attempt.find("*:memory_limit:*)") < attempt.find("killed:*:*|*:idle_timeout:*")


def test_review_autofix_workflow_wires_reviewer_max_rss_mb() -> None:
	text = WORKFLOW.read_text(encoding="utf-8")
	assert "  REVIEWER_MAX_RSS_MB: ${{ vars.REVIEWER_MAX_RSS_MB || '6000' }}\n" in text


# Issue #10660 fix item 3, end to end in one run: the real run_reviewer_pass
# fans out two slots through the real run_reviewer and the real
# execute_reviewer_attempt (watchdog, classifiers, stall-guard wrapper). One
# slot's fake reviewer allocates past the cap and the other succeeds; the real
# zero-success guard then ends the reviewer step. Only leaf helpers (network,
# config writer, prompt overlays) are stubbed.
PANEL_LIMITED_MODEL = "x-ai/grok-4.20"
PANEL_LIMITED_SAFE = "x-ai_grok-4_20"
PANEL_OK_MODEL = "moonshotai/kimi-k2.5"
PANEL_OK_SAFE = "moonshotai_kimi-k2_5"

# Issue #11862: scripts/reviewer_failback_chains.json maps the sole luna seat
# to this model, which scripts/codex_model_catalog.json declares.
SOLE_LUNA_MODEL = "openai/gpt-6-luna"
SOLE_ALT_MODEL = "openai/gpt-5.6-luna"

PANEL_FAKE_REVIEWER = (
	"import os, sys, time\n"
	"sys.stdin.read()\n"
	"if os.environ['FAKE_SLOT_MODEL'] == os.environ['FAKE_LIMITED_MODEL']:\n"
	"\tchunks = [b'x' * (25 * 2**20) for _ in range(int(os.environ['FAKE_ALLOC_MB']) // 25)]\n"
	"\tprint('NONE', flush=True)\n"
	"\ttime.sleep(60)\n"
	"else:\n"
	"\tprint('NONE', flush=True)\n"
)

PANEL_STUBS = STUBS + """
get_active_reviewer_models_text() { printf '%s\\n' "${FAKE_PANEL_MODELS}"; }
reviewer_is_chatgpt_slot() { return 1; }
prepare_reviewer_prompt_for_model() { printf '%s\\n' "${2:-}"; }
"""


def _script_block(text: str, start_marker: str, end_marker: str | None = None) -> str:
	start = text.index(start_marker)
	if end_marker is None:
		return text[start:]
	return text[start : text.index(end_marker, start)]


def _safe_slot_name(model: str) -> str:
	return model.replace("/", "_").replace(".", "_").replace(":", "_")


def _run_panel_with_allocating_slot(
	tmp: Path,
	*,
	limit_mb: int,
	alloc_mb: int,
	models: tuple[str, ...] = (PANEL_LIMITED_MODEL, PANEL_OK_MODEL),
	limited_model: str = PANEL_LIMITED_MODEL,
) -> dict[str, object]:
	text = _script_text()
	partial_finalize_block = _script_block(
		text,
		'REVIEWER_PARTIAL_FINALIZE_REQUEST_FILE="${RUNTIME_DIR:-.}/reviewers_partial_finalize_request.txt"',
		"resolve_ledger_substate_helper() {",
	)
	failback_block = _script_block(text, "# ── Reviewer failback / health helpers", "# ── End reviewer failback / health helpers")
	run_reviewer_block = _script_block(text, "run_reviewer() {", "# ── Two-pass reviewer architecture")
	run_reviewer_pass_block = _script_block(text, "run_reviewer_pass() {", "# Wrap a consolidated pass-1 ledger")
	guard_block = _script_block(text, 'if [ "${reviewers_successful}" -eq 0 ]; then')
	functions = "\n".join(
		_extract_shell_function(text, name)
		for name in (
			*REAL_FUNCTIONS,
			# Issue #11862: the sole gpt-6-luna rescue in run_reviewer_pass.
			"normalize_reviewer_model_list",
			"reviewer_write_model_list_file",
			"reviewer_pick_seeded_models",
			"reviewer_is_account_slot",
			"reviewer_log_non_retryable_detail",
			"reviewer_run_sole_luna_alternate",
		)
	)

	reviews = tmp / "reviews"
	runtime = tmp / "runtime"
	home = tmp / "home"
	runner_temp = tmp / "runner_temp"
	bin_dir = tmp / "bin"
	codex_home = tmp / "codex_home"
	for directory in (reviews, runtime, home, runner_temp, bin_dir, codex_home):
		directory.mkdir()
	codex_stub = bin_dir / "codex"
	codex_stub.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
	codex_stub.chmod(0o755)
	helpers = tmp / "opencode_helpers.sh"
	helpers.write_text(
		'opencode_run_cmd() {\n\tFAKE_SLOT_MODEL="${2:-}" exec python3 -c "${FAKE_REVIEWER_PY}"\n}\n',
		encoding="utf-8",
	)
	writer = tmp / "write_opencode_config.sh"
	writer.write_text("exit 0\n", encoding="utf-8")
	prompt = runtime / "reviewer_prompt.txt"
	prompt.write_text("Review this diff.\n", encoding="utf-8")
	health_file = tmp / ".ai" / "review_runtime" / "pr-123" / "reviewer_health_state.json"
	health_file.parent.mkdir(parents=True)
	github_env_file = tmp / "github_env.txt"
	substate_log = tmp / "substates.log"
	sentinel_pr = str(800000 + (os.getpid() % 99999))

	script = (
		"set -euo pipefail\n"
		f"{partial_finalize_block}\n{failback_block}\n{functions}\n"
		f"{run_reviewer_block}\n{run_reviewer_pass_block}\n{PANEL_STUBS}\n"
		f"REVIEWER_MAX_RSS_MB_EFFECTIVE={int(limit_mb)}\n"
		"REVIEWER_MAX_STEPS_EFFECTIVE=120\n"
		"REVIEWER_TOOL_REPEAT_LIMIT_EFFECTIVE=10\n"
		'CODEX_STALL_GUARD_HELPER="${STALL_GUARD_PATH}"\n'
		'CODEX_HEARTBEAT_HELPER="/nonexistent/codex_heartbeat.sh"\n'
		'reviewers_successful="$(run_reviewer_pass "review" "${PROMPT_PATH}" "xhigh")"\n'
		f"{guard_block}\n"
	)
	env = os.environ.copy()
	env.pop("CODEX_HEARTBEAT_SLOT_LABEL", None)
	budget_start = int(time.time())
	env.update(
		{
			"PATH": f"{bin_dir}:{env.get('PATH', '')}",
			"PYTHONDONTWRITEBYTECODE": "1",
			"FAKE_REVIEWER_PY": PANEL_FAKE_REVIEWER,
			"FAKE_LIMITED_MODEL": limited_model,
			"FAKE_OK_MODEL": PANEL_OK_MODEL,
			"FAKE_PANEL_MODELS": "\n".join(models),
			"REVIEWER_MODELS": ",".join(models),
			"REVIEWER_ACTIVE_MODELS_FILE": str(runtime / "reviewer_active_models.txt"),
			"FAKE_ALLOC_MB": str(alloc_mb),
			"OPENCODE_HELPERS_PATH": str(helpers),
			"OPENCODE_CONFIG_WRITER_PATH": str(writer),
			"STALL_GUARD_PATH": str(STALL_GUARD),
			"PROMPT_PATH": str(prompt),
			"SUBSTATE_LOG": str(substate_log),
			"PREVIOUS_REVIEWS_DIR": str(reviews),
			"RUNTIME_DIR": str(runtime),
			"PR_NUMBER": sentinel_pr,
			"REPOSITORY": "example/repo",
			"RUNNER_TEMP": str(runner_temp),
			"HOME": str(home),
			"CODEX_HOME": str(codex_home),
			"GITHUB_ENV": str(github_env_file),
			"GITHUB_WORKSPACE": str(tmp),
			"REVIEWER_CIRCUIT_BREAKER_ENABLED": "1",
			"REVIEWER_FAILBACK_MAX_RETRIES": "1",
			"REVIEWER_FAILBACK_CHAINS_FILE": str(REPO_ROOT / "scripts" / "reviewer_failback_chains.json"),
			"REVIEWER_MODEL_CATALOG_FILE": str(REPO_ROOT / "scripts" / "codex_model_catalog.json"),
			"REVIEWER_HEALTH_STATE_FILE": str(health_file),
			"REVIEWER_REASONING_EFFORT": "xhigh",
			"REVIEW_TIER": "standard",
			"HEARTBEAT_IDLE_TIMEOUT": "60",
			"HEARTBEAT_MAX_WALL": "60",
			"REVIEW_PR_STATE_POLL_INTERVAL_SECS": "10",
			"JOB_START_EPOCH": str(budget_start),
			"CODEX_RUN_BUDGET_START_EPOCH": str(budget_start),
			"CODEX_RUN_BUDGET_SOFT_DEADLINE_EPOCH": str(budget_start + 600),
			"CODEX_RUN_BUDGET_TOTAL_SECS": "600",
			"REVIEW_SOFT_DEADLINE_MINUTES": "10",
			"CODEX_HEARTBEAT_ENABLED": "1",
			"CODEX_HEARTBEAT_INTERVAL_SECS": "1",
			"CODEX_STALL_GUARD_ENABLED": "false",
			"CODEX_STALL_HEARTBEAT_DIR": str(tmp / "heartbeats"),
		}
	)
	# The combined blocks exceed the single-argument limit of `bash -c`.
	script_file = tmp / "panel_harness.sh"
	script_file.write_text(script, encoding="utf-8")
	started = time.monotonic()
	proc = subprocess.run(
		["bash", str(script_file)],
		cwd=str(tmp),
		env=env,
		capture_output=True,
		text=True,
		timeout=150,
		check=False,
	)

	def _read(path: Path) -> str:
		return path.read_text(encoding="utf-8") if path.is_file() else ""

	return {
		"returncode": proc.returncode,
		"stdout": proc.stdout,
		"stderr": proc.stderr,
		"elapsed": time.monotonic() - started,
		"github_env": _read(github_env_file),
		"limited_status": _read(reviews / f"status_review_{PANEL_LIMITED_SAFE}.txt").strip(),
		"limited_log": _read(reviews / f"review_{PANEL_LIMITED_SAFE}.log"),
		"ok_status": _read(reviews / f"status_review_{PANEL_OK_SAFE}.txt").strip(),
		"ok_log": _read(reviews / f"review_{PANEL_OK_SAFE}.log"),
		"statuses": {model: _read(reviews / f"status_review_{_safe_slot_name(model)}.txt").strip() for model in (*models, SOLE_ALT_MODEL)},
		"logs": {model: _read(reviews / f"review_{_safe_slot_name(model)}.log") for model in (*models, SOLE_ALT_MODEL)},
		"active_models": _read(runtime / "reviewer_active_models.txt"),
	}


def test_allocating_slot_in_real_panel_ends_memory_limit_and_reviewer_step_exits_zero() -> None:
	_require_proc()
	with tempfile.TemporaryDirectory(prefix="reviewer-panel-memory-limit-") as td:
		result = _run_panel_with_allocating_slot(Path(td), limit_mb=100, alloc_mb=FAKE_ALLOC_MB)

		# The job (reviewer step) exits 0 with one successful slot counted.
		assert result["returncode"] == 0, (result["stdout"], result["stderr"])
		assert result["elapsed"] < 120, result["elapsed"]
		assert "REVIEWERS_SUCCESSFUL=1" in str(result["github_env"]), result
		assert "All reviewers failed." not in str(result["stdout"])

		# The allocating slot was killed by the real watchdog as memory_limit,
		# ran once (no retry, no failback) and ended failed.
		limited_log = str(result["limited_log"])
		assert result["limited_status"] == "failed", result
		assert re.search(
			rf"Reviewer {re.escape(PANEL_LIMITED_MODEL)} killed — process tree RSS \d+MB reached the memory limit of 100MB\.",
			limited_log,
		), limited_log
		attempt_lines = [line for line in limited_log.splitlines() if line.startswith("REVIEWER_ATTEMPT_RESULT ")]
		assert len(attempt_lines) == 1, limited_log
		assert " wd_reason=memory_limit " in attempt_lines[0] and " failure_class=memory_limit " in attempt_lines[0], attempt_lines[0]
		assert "REVIEWER_FAILBACK:" not in limited_log
		assert "failure classified as retryable" not in limited_log

		# The other slot finished normally.
		assert result["ok_status"] == "success", result
		assert "failure_class=ok" in str(result["ok_log"]), result["ok_log"]


def test_sole_luna_memory_limit_runs_one_alternate_and_reviewer_step_passes() -> None:
	# Issue #11862 (run 51382915419): a panel of only openai/gpt-6-luna lost the
	# whole review when the memory cap killed it. The real watchdog kills luna,
	# the real failback chain picks openai/gpt-5.6-luna, which runs once and
	# succeeds, and the reviewer step exits 0.
	_require_proc()
	with tempfile.TemporaryDirectory(prefix="reviewer-sole-luna-memory-limit-") as td:
		result = _run_panel_with_allocating_slot(
			Path(td),
			limit_mb=100,
			alloc_mb=FAKE_ALLOC_MB,
			models=(SOLE_LUNA_MODEL,),
			limited_model=SOLE_LUNA_MODEL,
		)

		assert result["returncode"] == 0, (result["stdout"], result["stderr"])
		assert "REVIEWERS_SUCCESSFUL=1" in str(result["github_env"]), result
		assert "All reviewers failed." not in str(result["stdout"])

		statuses = result["statuses"]
		logs = result["logs"]
		assert statuses[SOLE_LUNA_MODEL] == "failed", result
		luna_log = logs[SOLE_LUNA_MODEL]
		attempt_lines = [line for line in luna_log.splitlines() if line.startswith("REVIEWER_ATTEMPT_RESULT ")]
		assert len(attempt_lines) == 1 and " failure_class=memory_limit " in attempt_lines[0], luna_log
		assert re.search(
			r"^Reviewer slot openai/gpt-6-luna \(openai/gpt-6-luna\) execution failed on attempt 1 \(exit=\d+\) "
			r"after non-retryable error: non_retryable_failure_class=memory_limit peak_rss_mb=\d+ last_error=",
			luna_log,
			re.MULTILINE,
		), luna_log

		stderr = str(result["stderr"])
		assert stderr.count("REVIEWER_SOLE_ALTERNATE: ") == 1, stderr
		assert f"REVIEWER_SOLE_ALTERNATE: model={SOLE_ALT_MODEL} source=failback" in stderr, stderr
		assert "failed after a non-retryable error (memory_limit); running alternate reviewer" in stderr, stderr
		assert statuses[SOLE_ALT_MODEL] == "success", result
		assert str(result["active_models"]).strip() == SOLE_ALT_MODEL


def test_memory_limit_attempt_result_line_carries_peak_rss_mb() -> None:
	# Issue #11862: every REVIEWER_ATTEMPT_RESULT line ends with the attempt's
	# peak process-tree RSS, and the non-retryable detail line carries the same
	# value with the real class.
	_require_proc()
	with tempfile.TemporaryDirectory(prefix="reviewer-memory-peak-") as td:
		result = _run_attempt(Path(td), limit_mb=100, alloc_mb=FAKE_ALLOC_MB, sleep_secs=60)

		assert result["returncode"] == 0, result["stderr"]
		state = result["state"]
		attempt_lines = [line for line in str(result["log"]).splitlines() if line.startswith("REVIEWER_ATTEMPT_RESULT ")]
		assert len(attempt_lines) == 1, result["log"]
		match = re.search(r" output_bytes=\d+ peak_rss_mb=(\d+)$", attempt_lines[0])
		assert match, attempt_lines[0]
		peak = int(match.group(1))
		assert peak >= 100, attempt_lines[0]
		assert state["PEAK"] == str(peak), state
		assert state["CLASS"] == "memory_limit", state
		detail = state["DETAIL"]
		assert re.fullmatch(
			rf"Reviewer slot {re.escape(SLOT_MODEL)} \({re.escape(SLOT_MODEL)}\) execution failed on attempt 1 "
			rf"\(exit={re.escape(state['CMD_RC'])}\) after non-retryable error: non_retryable_failure_class=memory_limit "
			rf"peak_rss_mb={peak} last_error=.+",
			detail,
		), detail


def test_reviewer_under_cap_reports_a_numeric_or_unknown_peak() -> None:
	_require_proc()
	with tempfile.TemporaryDirectory(prefix="reviewer-memory-peak-ok-") as td:
		result = _run_attempt(Path(td), limit_mb=0, alloc_mb=50, sleep_secs=1.5)
		assert result["returncode"] == 0, result["stderr"]
		attempt_lines = [line for line in str(result["log"]).splitlines() if line.startswith("REVIEWER_ATTEMPT_RESULT ")]
		assert len(attempt_lines) == 1, result["log"]
		# The cap is off, so the watchdog measures nothing.
		assert attempt_lines[0].endswith(" peak_rss_mb=unknown"), attempt_lines[0]
		assert result["state"]["PEAK"] == "unknown"


# Issue #12623 (run 52715950551): the kernel OOM-killed a reviewer (exit 137,
# no watchdog reason, 182s, far under its max wall time) and the attempt was
# logged as failure_class=timeout. The log-only classifier now names it
# external_kill; the retry classifier still returns timeout.
def _result_class(tmp: Path, *args: str) -> str:
	fn = _extract_shell_function(_script_text(), "reviewer_attempt_result_failure_class")
	stderr_file = tmp / "stderr.txt"
	stderr_file.write_text("", encoding="utf-8")
	padded = list(args)
	if len(padded) >= 3 and padded[2] == "<stderr>":
		padded[2] = str(stderr_file)
	proc = subprocess.run(
		["bash", "-c", f'set -euo pipefail\n{fn}\nreviewer_attempt_result_failure_class "$@"\n', "classify", *padded],
		capture_output=True,
		text=True,
		check=False,
		timeout=30,
	)
	assert proc.returncode == 0, proc.stderr
	return proc.stdout.strip()


@pytest.mark.parametrize("wd_reason", ["", "none"])
def test_exit_137_below_time_limit_without_watchdog_is_external_kill(tmp_path: Path, wd_reason: str) -> None:
	assert _result_class(tmp_path, "137", wd_reason, "<stderr>", "", "182", "1500") == "external_kill"
	assert _result_class(tmp_path, "137", wd_reason, "<stderr>", "none", "182", "1500") == "external_kill"


@pytest.mark.parametrize(
	("args", "expected"),
	[
		(("137", "", "<stderr>", "", "1500", "1500"), "timeout"),
		(("137", "", "<stderr>", "", "1600", "1500"), "timeout"),
		(("124", "", "<stderr>", "", "182", "1500"), "timeout"),
		(("143", "", "<stderr>", "", "182", "1500"), "timeout"),
		(("137", "memory_limit", "<stderr>", "", "182", "1500"), "memory_limit"),
		(("137", "", "<stderr>", "killed", "182", "1500"), "stall_guard"),
		(("137", "idle_timeout", "<stderr>", "", "182", "1500"), "timeout"),
		(("137", "", "<stderr>", "", "", "1500"), "timeout"),
		(("137", "", "<stderr>", "", "abc", "1500"), "timeout"),
		(("137", "", "<stderr>", "", "1;id", "1500"), "timeout"),
		(("137", "", "<stderr>", "", "182", ""), "timeout"),
		(("137", "", "<stderr>", "", "182", "0"), "timeout"),
		(("137", "", "<stderr>", ""), "timeout"),
	],
)
def test_external_kill_attempt_stays_retryable_and_other_classes_keep_meaning(
	tmp_path: Path, args: tuple[str, ...], expected: str
) -> None:
	assert _result_class(tmp_path, *args) == expected
	fn = _extract_shell_function(_script_text(), "reviewer_classify_retryable_failure")
	stderr_file = tmp_path / "retry_stderr.txt"
	stderr_file.write_text("", encoding="utf-8")
	proc = subprocess.run(
		["bash", "-c", f'set -euo pipefail\n{fn}\nreviewer_classify_retryable_failure 137 "" "$1" ""\n', "retry", str(stderr_file)],
		capture_output=True,
		text=True,
		check=False,
		timeout=30,
	)
	assert proc.returncode == 0, proc.stderr
	assert proc.stdout.strip() == "timeout"


def test_failure_path_passes_duration_and_max_wall_to_result_classifier() -> None:
	attempt = _extract_shell_function(_script_text(), "execute_reviewer_attempt")
	retry = attempt.find('REVIEWER_ATTEMPT_RETRYABLE_CLASS="$(reviewer_classify_retryable_failure')
	assert retry != -1
	kill_duration = attempt.find('reviewer_attempt_kill_duration="${reviewer_attempt_result_duration}"', retry)
	call = attempt.find('reviewer_attempt_result_class="$(reviewer_attempt_result_failure_class ', retry)
	assert retry < kill_duration < call, (retry, kill_duration, call)
	call_line = attempt[call : attempt.find("\n", call)]
	assert '"${stall_state}" "${reviewer_attempt_kill_duration}" "${reviewer_max_wall:-}"' in call_line, call_line
	assert 'local reviewer_attempt_kill_duration=""' in attempt
