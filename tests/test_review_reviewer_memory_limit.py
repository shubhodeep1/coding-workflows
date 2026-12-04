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
			r"failure_class=memory_limit output_bytes=\d+",
			attempt_lines[0],
		), attempt_lines[0]
		assert "failure classified as retryable" not in log
		# A memory-cap kill is a plain slot failure, not Stalled / TimedOut.
		substates = str(result["substates"]).splitlines()
		assert substates[-1] == "SUBSTATE Failed", substates
		assert "SUBSTATE Stalled" not in substates and "SUBSTATE TimedOut" not in substates

		# The wrapper's signal snapshot is a valid heal-grammar line. It tags this
		# slot's processes, unless five other processes on the host are larger
		# than the fake reviewer.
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
