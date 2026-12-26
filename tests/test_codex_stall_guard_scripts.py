#!/usr/bin/env python3
"""Focused contract tests for scripts/codex_stall_guard.sh and its wiring."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import tempfile
import time
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
STALL_GUARD_SCRIPT = REPO_ROOT / "scripts" / "codex_stall_guard.sh"
CALLER_CONTRACTS = [
	{
		"name": "review_run_reviewers",
		"phase": "review_run_reviewers",
		"stderr_file": True,
		"activity_file": True,
	},
	{
		"name": "review_apply_fixes",
		"phase": "review_apply_fixes",
		"stderr_file": False,
		"activity_file": True,
	},
	{
		"name": "review_conflict_resolve",
		"phase": "review_conflict_resolve",
		"stderr_file": False,
		"activity_file": False,
	},
	{
		"name": "review_rb_judge",
		"phase": "review_rb_judge",
		"stderr_file": True,
		"activity_file": False,
	},
	{
		"name": "review_rb_fix",
		"phase": "review_rb_fix",
		"stderr_file": True,
		"activity_file": False,
	},
	{
		"name": "validate_self_heal",
		"phase": "validate_self_heal",
		"stderr_file": False,
		"activity_file": False,
	},
	{
		"name": "validate_discover",
		"phase": "validate_discover",
		"stderr_file": False,
		"activity_file": False,
	},
	{
		"name": "validate_diagnose",
		"phase": "validate_diagnose",
		"stderr_file": False,
		"activity_file": False,
	},
]

# Observe-only children wait for the guard's verdict instead of sleeping a
# fixed time. The guard measures idle time from when it reads the child's last
# output, so a fixed sleep races a loaded runner (issue #5119). The child reads
# the status file path from argv[2] and exits once the guard has written
# state=observed. The deadline stays under the 20 s subprocess timeout, so a
# guard that never observes still fails the assertions instead of hanging.
# Only a missing file is retried: the guard writes the status file atomically,
# so any other read error is a setup bug and fails the child at once.
OBSERVED_STATUS_WAIT_SECS = 15
WAIT_FOR_OBSERVED_STATUS_SNIPPET = (
	"guard_status_path = pathlib.Path(sys.argv[2])\n"
	f"observed_deadline = time.monotonic() + {OBSERVED_STATUS_WAIT_SECS}\n"
	"while time.monotonic() < observed_deadline:\n"
	"\ttry:\n"
	"\t\tif 'state=observed' in guard_status_path.read_text(encoding='utf-8').splitlines():\n"
	"\t\t\tbreak\n"
	"\texcept FileNotFoundError:\n"
	"\t\tpass\n"
	"\ttime.sleep(0.05)\n"
)


def _stall_guard_test_env() -> dict[str, str]:
	env = os.environ.copy()
	for key in (
		"JOB_START_EPOCH",
		"REVIEW_SOFT_DEADLINE_MINUTES",
		"CODEX_RUN_BUDGET_START_EPOCH",
		"CODEX_RUN_BUDGET_SOFT_DEADLINE_EPOCH",
		"CODEX_RUN_BUDGET_TOTAL_SECS",
	):
		env.pop(key, None)
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	return env


def _pid_is_running(pid: int) -> bool:
	try:
		os.kill(pid, 0)
	except ProcessLookupError:
		return False
	except PermissionError:
		return True
	return True


def _kill_pid_if_running(pid: int | None) -> None:
	if pid is None:
		return
	for signum in (signal.SIGTERM, signal.SIGKILL):
		if not _pid_is_running(pid):
			return
		try:
			os.kill(pid, signum)
		except ProcessLookupError:
			return
		time.sleep(0.1)


def _read_status_file(path: Path) -> dict[str, str]:
	rows: dict[str, str] = {}
	for line in path.read_text(encoding="utf-8").splitlines():
		if "=" not in line:
			continue
		key, value = line.split("=", 1)
		rows[key] = value
	return rows


def _find_single_heartbeat_file(directory: Path) -> Path:
	files = sorted(directory.glob("codex-*.json"))
	assert len(files) == 1, files
	return files[0]


def _run_guard_for_contract(
	contract: dict[str, object],
	*,
	stall_guard_enabled: bool,
	child_body: str,
) -> tuple[subprocess.CompletedProcess[str], Path, Path | None, Path | None, Path, Path, Path]:
	tmp = Path(tempfile.mkdtemp(prefix=f"codex-stall-contract-{contract['name']}-"))
	stdout_file = tmp / "child.stdout"
	stderr_file = tmp / "child.stderr" if contract["stderr_file"] else None
	activity_file = tmp / "activity.txt" if contract["activity_file"] else None
	status_file = tmp / "guard.status"
	heartbeat_dir = tmp / "heartbeats"
	child_pid_file = tmp / "child.pid"

	env = _stall_guard_test_env()
	env["CODEX_HEARTBEAT_ENABLED"] = "1"
	env["CODEX_HEARTBEAT_INTERVAL_SECS"] = "1"
	env["CODEX_STALL_GUARD_ENABLED"] = "true" if stall_guard_enabled else "false"
	env["CODEX_STALL_TIMEOUT_SECONDS"] = "1"
	env["CODEX_STALL_KILL_GRACE_SECONDS"] = "1"
	env["CODEX_STALL_HEARTBEAT_DIR"] = str(heartbeat_dir)
	env["GITHUB_RUN_ID"] = "123456"
	env.pop("ISSUE_NUMBER", None)
	env.pop("TRACKING_ISSUE", None)
	env.pop("TRACKING_ISSUE_NUM", None)
	env["PR_NUMBER"] = "3044"

	cmd = [
		"bash",
		str(STALL_GUARD_SCRIPT),
		"--phase",
		str(contract["phase"]),
		"--stdout-file",
		str(stdout_file),
		"--status-file",
		str(status_file),
	]
	if stderr_file is not None:
		cmd.extend(["--stderr-file", str(stderr_file)])
	if activity_file is not None:
		cmd.extend(["--activity-file", str(activity_file)])
	cmd.extend(["--", "python3", "-c", child_body, str(child_pid_file), str(status_file)])

	result = subprocess.run(
		cmd,
		env=env,
		capture_output=True,
		text=True,
		timeout=20,
	)

	return (
		result,
		stdout_file,
		stderr_file,
		activity_file,
		status_file,
		_find_single_heartbeat_file(heartbeat_dir),
		child_pid_file,
	)


def test_stall_guard_caller_contracts_cover_observe_only_mode() -> None:
	child_body = (
		"import os, pathlib, sys, time\n"
		"open(sys.argv[1], 'w', encoding='ascii').write(str(os.getpid()))\n"
		"print('stdout-start'); sys.stdout.flush()\n"
		"print('stderr-start', file=sys.stderr); sys.stderr.flush()\n"
		+ WAIT_FOR_OBSERVED_STATUS_SNIPPET
		+ "print('stdout-done'); sys.stdout.flush()\n"
	)

	for contract in CALLER_CONTRACTS:
		result, stdout_path, stderr_path, activity_path, status_path, heartbeat_path, pid_path = _run_guard_for_contract(
			contract,
			stall_guard_enabled=False,
			child_body=child_body,
		)

		assert result.returncode == 0, (contract["name"], result.stderr)
		assert "codex_stall_observed" in result.stderr, (contract["name"], result.stderr)
		assert "codex_stall_killed" not in result.stderr, (contract["name"], result.stderr)
		assert stdout_path.read_text(encoding="utf-8") == "stdout-start\nstdout-done\n"

		status = _read_status_file(status_path)
		assert status["state"] == "observed"
		assert status["mode"] == contract["phase"]

		heartbeat = json.loads(heartbeat_path.read_text(encoding="utf-8"))
		assert heartbeat["mode"] == contract["phase"]
		assert heartbeat["pid"] == int(pid_path.read_text(encoding="ascii"))

		if stderr_path is not None:
			assert stderr_path.read_text(encoding="utf-8") == "stderr-start\n"
			assert "stderr-start" not in result.stderr
		else:
			assert "stderr-start" in result.stderr

		if activity_path is not None:
			assert activity_path.read_text(encoding="utf-8").strip().isdigit()


def test_stall_guard_caller_contracts_cover_kill_mode() -> None:
	child_body = (
		"import os, signal, sys, time; "
		"signal.signal(signal.SIGTERM, signal.SIG_IGN); "
		"open(sys.argv[1], 'w', encoding='ascii').write(str(os.getpid())); "
		"print('stdout-start'); sys.stdout.flush(); "
		"print('stderr-start', file=sys.stderr); sys.stderr.flush(); "
		"time.sleep(1000)"
	)

	for contract in CALLER_CONTRACTS:
		child_pid: int | None = None
		try:
			result, stdout_path, stderr_path, activity_path, status_path, heartbeat_path, pid_path = _run_guard_for_contract(
				contract,
				stall_guard_enabled=True,
				child_body=child_body,
			)

			child_pid = int(pid_path.read_text(encoding="ascii"))
			assert result.returncode == 137, (contract["name"], result.stderr)
			assert "codex_stall_killed" in result.stderr, (contract["name"], result.stderr)
			assert stdout_path.read_text(encoding="utf-8") == "stdout-start\n"

			status = _read_status_file(status_path)
			assert status["state"] == "killed"
			assert status["mode"] == contract["phase"]
			assert status["signal"] == "SIGKILL"

			heartbeat = json.loads(heartbeat_path.read_text(encoding="utf-8"))
			assert heartbeat["mode"] == contract["phase"]
			assert heartbeat["pid"] == child_pid

			if stderr_path is not None:
				assert stderr_path.read_text(encoding="utf-8") == "stderr-start\n"
				assert "stderr-start" not in result.stderr
			else:
				assert "stderr-start" in result.stderr

			if activity_path is not None:
				assert activity_path.read_text(encoding="utf-8").strip().isdigit()

			deadline = time.time() + 5
			while time.time() < deadline and _pid_is_running(child_pid):
				time.sleep(0.1)
			assert not _pid_is_running(child_pid), f"stall guard child still running: contract={contract['name']} pid={child_pid}"
		finally:
			_kill_pid_if_running(child_pid)


def test_codex_stall_guard_observe_only_records_event_idle_without_killing_child() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-stall-guard-observe-") as td:
		tmp = Path(td)
		stdout_file = tmp / "child.stdout"
		status_file = tmp / "guard.status"
		heartbeat_dir = tmp / "heartbeats"
		child_pid_file = tmp / "child.pid"

		env = _stall_guard_test_env()
		env["CODEX_HEARTBEAT_ENABLED"] = "1"
		env["CODEX_HEARTBEAT_INTERVAL_SECS"] = "1"
		env["CODEX_STALL_GUARD_ENABLED"] = "false"
		env["CODEX_STALL_TIMEOUT_SECONDS"] = "1"
		env["CODEX_STALL_KILL_GRACE_SECONDS"] = "1"
		env["CODEX_STALL_HEARTBEAT_DIR"] = str(heartbeat_dir)
		env["GITHUB_RUN_ID"] = "123456"
		env.pop("ISSUE_NUMBER", None)
		env.pop("TRACKING_ISSUE", None)
		env.pop("TRACKING_ISSUE_NUM", None)
		env["PR_NUMBER"] = "3044"

		result = subprocess.run(
			[
				"bash",
				str(STALL_GUARD_SCRIPT),
				"--phase",
				"stall_guard_observe_test",
				"--stdout-file",
				str(stdout_file),
				"--status-file",
				str(status_file),
				"--",
				"python3",
				"-c",
				(
					"import os, pathlib, sys, time\n"
					"open(sys.argv[1], 'w', encoding='ascii').write(str(os.getpid()))\n"
					"print('start'); sys.stdout.flush()\n"
					+ WAIT_FOR_OBSERVED_STATUS_SNIPPET
					+ "print('done'); sys.stdout.flush()\n"
				),
				str(child_pid_file),
				str(status_file),
			],
			env=env,
			capture_output=True,
			text=True,
			timeout=20,
		)

		assert result.returncode == 0, result.stderr
		assert result.stdout == ""
		assert "codex_stall_observed" in result.stderr
		assert "codex_stall_killed" not in result.stderr
		assert stdout_file.read_text(encoding="utf-8") == "start\ndone\n"

		status = _read_status_file(status_file)
		assert status["state"] == "observed"
		assert status["mode"] == "stall_guard_observe_test"
		assert status["last_event_kind"] == "stdout"

		heartbeat = json.loads(_find_single_heartbeat_file(heartbeat_dir).read_text(encoding="utf-8"))
		assert heartbeat["run_id"] == "123456"
		assert heartbeat["issue"] == "3044"
		assert heartbeat["mode"] == "stall_guard_observe_test"
		assert heartbeat["last_event_kind"] == "stdout"
		assert heartbeat["pid"] == int(child_pid_file.read_text(encoding="ascii"))
		assert isinstance(heartbeat["last_event_at"], int)


def test_codex_stall_guard_kill_mode_terminates_idle_child_and_returns_nonzero() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-stall-guard-kill-") as td:
		tmp = Path(td)
		stdout_file = tmp / "child.stdout"
		status_file = tmp / "guard.status"
		heartbeat_dir = tmp / "heartbeats"
		child_pid_file = tmp / "child.pid"
		child_pid: int | None = None

		env = _stall_guard_test_env()
		env["CODEX_HEARTBEAT_ENABLED"] = "1"
		env["CODEX_HEARTBEAT_INTERVAL_SECS"] = "1"
		env["CODEX_STALL_GUARD_ENABLED"] = "true"
		env["CODEX_STALL_TIMEOUT_SECONDS"] = "1"
		env["CODEX_STALL_KILL_GRACE_SECONDS"] = "1"
		env["CODEX_STALL_HEARTBEAT_DIR"] = str(heartbeat_dir)

		try:
			result = subprocess.run(
				[
					"bash",
					str(STALL_GUARD_SCRIPT),
					"--phase",
					"stall_guard_kill_test",
					"--stdout-file",
					str(stdout_file),
					"--status-file",
					str(status_file),
					"--",
					"python3",
					"-c",
					(
						"import os, signal, sys, time; "
						"signal.signal(signal.SIGTERM, signal.SIG_IGN); "
						"open(sys.argv[1], 'w', encoding='ascii').write(str(os.getpid())); "
						"print('start'); sys.stdout.flush(); "
						"time.sleep(1000)"
					),
					str(child_pid_file),
				],
				env=env,
				capture_output=True,
				text=True,
				timeout=20,
			)

			child_pid = int(child_pid_file.read_text(encoding="ascii"))
			assert result.returncode == 137, result.stderr
			assert result.stdout == ""
			assert "codex_stall_killed" in result.stderr
			assert stdout_file.read_text(encoding="utf-8") == "start\n"

			status = _read_status_file(status_file)
			assert status["state"] == "killed"
			assert status["mode"] == "stall_guard_kill_test"
			assert status["signal"] == "SIGKILL"

			deadline = time.time() + 5
			while time.time() < deadline and _pid_is_running(child_pid):
				time.sleep(0.1)
			assert not _pid_is_running(child_pid), f"stall guard child still running: pid={child_pid}"
		finally:
			_kill_pid_if_running(child_pid)


def test_codex_stall_guard_heartbeat_appends_budget_fields_when_run_budget_env_present() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-stall-guard-budget-") as td:
		tmp = Path(td)
		stdout_file = tmp / "child.stdout"
		status_file = tmp / "guard.status"
		heartbeat_dir = tmp / "heartbeats"

		env = _stall_guard_test_env()
		env["CODEX_HEARTBEAT_ENABLED"] = "1"
		env["CODEX_HEARTBEAT_INTERVAL_SECS"] = "1"
		env["CODEX_STALL_GUARD_ENABLED"] = "false"
		env["CODEX_STALL_TIMEOUT_SECONDS"] = "10"
		env["CODEX_STALL_KILL_GRACE_SECONDS"] = "1"
		env["CODEX_STALL_HEARTBEAT_DIR"] = str(heartbeat_dir)
		env["GITHUB_RUN_ID"] = "123456"
		env["PR_NUMBER"] = "3044"
		now_epoch = int(time.time())
		env["CODEX_RUN_BUDGET_START_EPOCH"] = str(now_epoch - 5)
		env["CODEX_RUN_BUDGET_SOFT_DEADLINE_EPOCH"] = str(now_epoch + 90)
		env["CODEX_RUN_BUDGET_TOTAL_SECS"] = "95"

		result = subprocess.run(
			[
				"bash",
				str(STALL_GUARD_SCRIPT),
				"--phase",
				"stall_guard_budget_test",
				"--stdout-file",
				str(stdout_file),
				"--status-file",
				str(status_file),
				"--",
				"python3",
				"-c",
				(
					"import sys, time; "
					"print('start'); sys.stdout.flush(); "
					"time.sleep(3.5)"
				),
			],
			env=env,
			capture_output=True,
			text=True,
			timeout=20,
		)

		assert result.returncode == 0, result.stderr
		heartbeat_lines = [
			line
			for line in result.stderr.splitlines()
			if line.startswith("CODEX_HEARTBEAT: phase=stall_guard_budget_test elapsed_secs=")
		]
		assert heartbeat_lines, result.stderr

		budget_samples: list[tuple[int, int, int]] = []
		for line in heartbeat_lines:
			match = re.fullmatch(
				r"CODEX_HEARTBEAT: phase=stall_guard_budget_test elapsed_secs=(\d+) budget_elapsed_secs=(\d+) budget_remaining_secs=(\d+)",
				line,
			)
			assert match is not None, heartbeat_lines
			budget_samples.append(tuple(int(match.group(i)) for i in (1, 2, 3)))

		assert budget_samples[0][1] >= 5, heartbeat_lines
		assert budget_samples[-1][1] >= budget_samples[0][1], heartbeat_lines
		assert budget_samples[-1][2] <= budget_samples[0][2], heartbeat_lines
		assert stdout_file.read_text(encoding="utf-8") == "start\n"


def test_stall_guard_script_and_callers_keep_the_expected_contract() -> None:
	expectations = {
		"scripts/codex_stall_guard.sh": [
			"codex_stall_observed",
			"codex_stall_killed",
			"codex_stall_guard failed to write status file",
			"last_event_kind",
			"CODEX_STALL_TIMEOUT_SECONDS",
			"budget_elapsed_secs",
			"budget_remaining_secs",
		],
		"scripts/review_run_reviewers.sh": [
			"CODEX_STALL_GUARD_HELPER",
			"--phase review_run_reviewers",
			"codex_stall_killed",
			"REVIEWER_ADVANCE:",
		],
		"scripts/review_apply_fixes.sh": [
			"CODEX_STALL_GUARD_HELPER",
			"--phase review_apply_fixes",
			"resolve_editor_network_probe_pid",
			"codex_stall_killed",
		],
		"scripts/review_conflict_resolve.sh": [
			"CODEX_STALL_GUARD_HELPER",
			"--phase review_conflict_resolve",
			"codex_stall_killed",
		],
		"scripts/self_heal_validation.sh": [
			"CODEX_STALL_GUARD_HELPER",
			"--phase validate_self_heal",
			"codex_stall_killed",
		],
		"scripts/review_rb_judge.sh": [
			"CODEX_STALL_GUARD_HELPER",
			"codex_stall_guard_kill_detected",
			"not attempting stderr JSON recovery",
			"--phase review_rb_judge",
			"--phase review_rb_fix",
			"codex_stall_killed",
		],
		"scripts/validate_process.sh": [
			"CODEX_STALL_GUARD_HELPER",
			"run_validate_codex_attempt",
			'"validate_discover"',
			'"validate_diagnose"',
			"codex_stall_killed",
		],
		"scripts/run_validation_repo_checks.sh": [
			"tests/test_codex_stall_guard_scripts.py",
		],
	}

	for relative_path, snippets in expectations.items():
		text = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
		for snippet in snippets:
			assert snippet in text, f"missing {snippet!r} in {relative_path}"

	forbidden_snippets = {
		"scripts/review_run_reviewers.sh": ['2>> "${tmp_stderr}"'],
		"scripts/review_rb_judge.sh": ['2>>"${JUDGE_STDERR_FILE}"', '2>>"${RB_FIX_STDERR}"'],
	}
	for relative_path, snippets in forbidden_snippets.items():
		text = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
		for snippet in snippets:
			assert snippet not in text, f"unexpected {snippet!r} in {relative_path}"


# Issue #10495: the RUNNER_RESOURCE_SNAPSHOT line printed after each heartbeat.
HEARTBEAT_SCRIPT = REPO_ROOT / "scripts" / "codex_heartbeat.sh"
RESOURCE_SNAPSHOT_RE = re.compile(
	r"RUNNER_RESOURCE_SNAPSHOT: phase=(?P<phase>[A-Za-z0-9_.:-]{1,64}) mem_total_mb=(?P<mem_total_mb>\d+) mem_avail_mb=(?P<mem_avail_mb>\d+)"
	r" swap_used_mb=(?P<swap_used_mb>\d+) mem_psi_some10=(?P<mem_psi_some10>\d+\.\d+|na) load1=(?P<load1>\d+(?:\.\d+)?) nproc=(?P<nproc>\d+)"
	r" disk_free_mb=(?P<disk_free_mb>\d+) top_rss=(?P<top_rss>none|[A-Za-z0-9_.+-]{1,15}(?:@[A-Za-z0-9_.-]{1,24})?:\d+(?:,[A-Za-z0-9_.+-]{1,15}(?:@[A-Za-z0-9_.-]{1,24})?:\d+){0,4})"
	r"(?P<signal> reason=signal signum=\d{1,2})?"
)
RESOURCE_SNAPSHOT_HELPER_BEGIN = "# --- RUNNER_RESOURCE_SNAPSHOT helper begin (issue #10495) ---"
RESOURCE_SNAPSHOT_HELPER_END = "# --- RUNNER_RESOURCE_SNAPSHOT helper end ---"


def _snapshot_guard_env(tmp: Path) -> dict[str, str]:
	env = _stall_guard_test_env()
	env["CODEX_HEARTBEAT_ENABLED"] = "1"
	env["CODEX_HEARTBEAT_INTERVAL_SECS"] = "1"
	env["CODEX_STALL_GUARD_ENABLED"] = "false"
	env["CODEX_STALL_TIMEOUT_SECONDS"] = "60"
	env["CODEX_STALL_KILL_GRACE_SECONDS"] = "1"
	env["CODEX_STALL_HEARTBEAT_DIR"] = str(tmp / "heartbeats")
	return env


def _run_snapshot_guard(script: Path, tmp: Path, label: str, child_body: str) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
	stdout_file = tmp / f"{label}.stdout"
	stderr_file = tmp / f"{label}.stderr"
	result = subprocess.run(
		[
			"bash",
			str(script),
			"--phase",
			"guard_snapshot_test",
			"--stdout-file",
			str(stdout_file),
			"--stderr-file",
			str(stderr_file),
			"--status-file",
			str(tmp / f"{label}.status"),
			"--",
			"python3",
			"-c",
			child_body,
		],
		env=_snapshot_guard_env(tmp),
		capture_output=True,
		text=True,
		timeout=20,
	)
	return result, stdout_file, stderr_file


def test_codex_stall_guard_emits_resource_snapshot_after_each_heartbeat() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-stall-guard-snapshot-") as td:
		tmp = Path(td)
		result, stdout_file, stderr_file = _run_snapshot_guard(
			STALL_GUARD_SCRIPT,
			tmp,
			"snapshot",
			"import sys, time; print('out'); sys.stdout.flush(); print('err', file=sys.stderr); sys.stderr.flush(); time.sleep(2.5)",
		)

		assert result.returncode == 0, result.stderr
		lines = result.stderr.splitlines()
		heartbeat_indexes = [index for index, line in enumerate(lines) if line.startswith("CODEX_HEARTBEAT: phase=guard_snapshot_test ")]
		assert len(heartbeat_indexes) >= 2, result.stderr
		for index in heartbeat_indexes:
			assert re.fullmatch(r"CODEX_HEARTBEAT: phase=guard_snapshot_test elapsed_secs=\d+", lines[index]), lines[index]
			assert index + 1 < len(lines), result.stderr
			match = RESOURCE_SNAPSHOT_RE.fullmatch(lines[index + 1])
			assert match is not None, lines[index + 1]
			assert match.group("phase") == "guard_snapshot_test"
			assert match.group("signal") is None
			assert int(match.group("mem_total_mb")) > 0
			assert 0 <= int(match.group("mem_avail_mb")) <= int(match.group("mem_total_mb"))
			assert int(match.group("nproc")) >= 1
			assert float(match.group("load1")) >= 0
			assert int(match.group("disk_free_mb")) >= 0
		assert len([line for line in lines if line.startswith("RUNNER_RESOURCE_SNAPSHOT:")]) == len(heartbeat_indexes), result.stderr
		assert stdout_file.read_text(encoding="utf-8") == "out\n"
		child_stderr = stderr_file.read_text(encoding="utf-8")
		assert child_stderr == "err\n"
		assert "RUNNER_RESOURCE_SNAPSHOT:" not in child_stderr and "CODEX_HEARTBEAT:" not in child_stderr


def test_codex_stall_guard_sigterm_emits_one_signal_snapshot() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-stall-guard-sigterm-") as td:
		tmp = Path(td)
		# The wrapper's stderr goes to a file, not a pipe: mixing a buffered
		# readline() with communicate() drops what readline() already buffered
		# (communicate() reads the raw fd), which lost lines on CI.
		wrapper_stderr_path = tmp / "wrapper.stderr"
		with open(wrapper_stderr_path, "wb") as wrapper_stderr:
			proc = subprocess.Popen(
				[
					"bash",
					str(STALL_GUARD_SCRIPT),
					"--phase",
					"guard_sigterm_test",
					"--stdout-file",
					str(tmp / "child.stdout"),
					"--stderr-file",
					str(tmp / "child.stderr"),
					"--status-file",
					str(tmp / "guard.status"),
					"--",
					"python3",
					"-c",
					"import time; time.sleep(20)",
				],
				env=_snapshot_guard_env(tmp),
				stdout=subprocess.DEVNULL,
				stderr=wrapper_stderr,
			)
		try:
			heartbeat_prefix = b"CODEX_HEARTBEAT: phase=guard_sigterm_test "
			deadline = time.monotonic() + 15
			while time.monotonic() < deadline and proc.poll() is None:
				if heartbeat_prefix in wrapper_stderr_path.read_bytes():
					break
				time.sleep(0.05)
			assert heartbeat_prefix in wrapper_stderr_path.read_bytes(), wrapper_stderr_path.read_text(encoding="utf-8", errors="replace")
			proc.send_signal(signal.SIGTERM)
			# wait() is bounded, so a hung wrapper fails the test.
			returncode = proc.wait(timeout=15)
			stderr = wrapper_stderr_path.read_text(encoding="utf-8", errors="replace")
		finally:
			if proc.poll() is None:
				proc.kill()
				proc.wait()

		assert returncode == 143, stderr
		signal_lines = [line for line in stderr.splitlines() if line.startswith("RUNNER_RESOURCE_SNAPSHOT:") and " reason=signal" in line]
		assert len(signal_lines) == 1, stderr
		match = RESOURCE_SNAPSHOT_RE.fullmatch(signal_lines[0])
		assert match is not None, signal_lines[0]
		assert match.group("signal") == " reason=signal signum=15"
		assert "RUNNER_RESOURCE_SNAPSHOT:" not in (tmp / "child.stderr").read_text(encoding="utf-8")


# Issue #11886: a SIGTERM that lands while the first periodic snapshot imports
# encodings.ascii gives _forward_signal "LookupError: unknown encoding: ascii",
# and the reason=signal line is lost (CI run 51463405004). The guard must load
# the codec before it installs its signal handlers. #11940 did that with
# codecs.lookup("ascii") in the shared helper block; either that or a
# top-level `import encodings.ascii` satisfies the ordering check.
STALL_GUARD_INLINE_PY_START = "exec env PYTHONSAFEPATH=1 python3 -c \"$(cat <<'PY'\n"
STALL_GUARD_INLINE_PY_END = "\nPY\n"
STALL_GUARD_ASCII_PRELOAD_LINES = ('codecs.lookup("ascii")', "import encodings.ascii")


def _stall_guard_inline_python(text: str) -> str:
	assert text.count(STALL_GUARD_INLINE_PY_START) == 1
	start = text.index(STALL_GUARD_INLINE_PY_START) + len(STALL_GUARD_INLINE_PY_START)
	assert text.count(STALL_GUARD_INLINE_PY_END, start) == 1
	end = text.index(STALL_GUARD_INLINE_PY_END, start)
	return text[start:end + 1]


def test_codex_stall_guard_preloads_ascii_codec_before_signal_handlers() -> None:
	inline = _stall_guard_inline_python(STALL_GUARD_SCRIPT.read_text(encoding="utf-8"))
	lines = inline.splitlines()
	preload_indexes = [index for index, line in enumerate(lines) if line in STALL_GUARD_ASCII_PRELOAD_LINES]
	assert preload_indexes, "codex_stall_guard.sh does not preload the ascii codec at module level"
	handler_indexes = [index for index, line in enumerate(lines) if "signal.signal(" in line and not line.lstrip().startswith("#")]
	assert handler_indexes, "codex_stall_guard.sh installs no signal handler"
	assert min(preload_indexes) < min(handler_indexes), (min(preload_indexes), min(handler_indexes))


# Inserted right after `from __future__ import annotations` in a temp copy of
# the guard. It signals the guard from inside any import of encodings.ascii
# that happens after the guard's SIGTERM handler is installed. No line is `PY`.
ENCODING_RACE_HOOK = """import importlib.machinery as _encoding_race_machinery
import os as _encoding_race_os
import signal as _encoding_race_signal
import sys as _encoding_race_sys


class _EncodingRaceFinder:
	def find_spec(self, fullname, path=None, target=None):
		if fullname != "encodings.ascii":
			return None
		_encoding_race_sys.meta_path.remove(self)
		spec = _encoding_race_machinery.PathFinder.find_spec(fullname, path)
		if spec is None or spec.loader is None:
			return None
		real_exec_module = spec.loader.exec_module

		def exec_module(module):
			if callable(_encoding_race_signal.getsignal(_encoding_race_signal.SIGTERM)):
				_encoding_race_os.write(2, b"ENCODING_RACE_HOOK: fired\\n")
				_encoding_race_os.kill(_encoding_race_os.getpid(), _encoding_race_signal.SIGTERM)
			else:
				_encoding_race_os.write(2, b"ENCODING_RACE_HOOK: before_handlers\\n")
			real_exec_module(module)

		spec.loader.exec_module = exec_module
		return spec


if "encodings.ascii" in _encoding_race_sys.modules:
	_encoding_race_os.write(2, b"ENCODING_RACE_HOOK: preloaded\\n")
else:
	_encoding_race_sys.meta_path.insert(0, _EncodingRaceFinder())
"""


def test_codex_stall_guard_sigterm_during_ascii_codec_load_emits_signal_snapshot() -> None:
	seam = "from __future__ import annotations\n"
	with tempfile.TemporaryDirectory(prefix="codex-stall-guard-codec-") as td:
		tmp = Path(td)
		source = STALL_GUARD_SCRIPT.read_text(encoding="utf-8")
		inline = _stall_guard_inline_python(source)
		assert inline.count(seam) == 1 and source.count(seam) == 1
		assert all(line != "PY" for line in ENCODING_RACE_HOOK.splitlines())
		hooked_script = tmp / "codex_stall_guard.sh"
		hooked_script.write_text(source.replace(seam, seam + ENCODING_RACE_HOOK), encoding="utf-8")
		wrapper_stderr_path = tmp / "wrapper.stderr"
		with open(wrapper_stderr_path, "wb") as wrapper_stderr:
			proc = subprocess.Popen(
				[
					"bash",
					str(hooked_script),
					"--phase",
					"guard_codec_test",
					"--stdout-file",
					str(tmp / "child.stdout"),
					"--stderr-file",
					str(tmp / "child.stderr"),
					"--status-file",
					str(tmp / "guard.status"),
					"--",
					"python3",
					"-c",
					"import time; time.sleep(20)",
				],
				env=_snapshot_guard_env(tmp),
				stdout=subprocess.DEVNULL,
				stderr=wrapper_stderr,
			)
		try:
			heartbeat_prefix = b"CODEX_HEARTBEAT: phase=guard_codec_test "
			deadline = time.monotonic() + 15
			while time.monotonic() < deadline and proc.poll() is None:
				if heartbeat_prefix in wrapper_stderr_path.read_bytes():
					break
				time.sleep(0.05)
			if proc.poll() is None:
				proc.send_signal(signal.SIGTERM)
			# wait() is bounded, so a hung wrapper fails the test.
			returncode = proc.wait(timeout=15)
			stderr = wrapper_stderr_path.read_text(encoding="utf-8", errors="replace")
		finally:
			if proc.poll() is None:
				proc.kill()
				proc.wait()

		# The hook must have intercepted the guard's own codec preload; without
		# this, a preloaded codec or a None spec would let the test pass vacuously.
		assert "ENCODING_RACE_HOOK: before_handlers" in stderr, stderr
		assert "ENCODING_RACE_HOOK: fired" not in stderr, stderr
		assert returncode == 143, stderr
		signal_lines = [line for line in stderr.splitlines() if line.startswith("RUNNER_RESOURCE_SNAPSHOT:") and " reason=signal" in line]
		assert len(signal_lines) == 1, stderr
		match = RESOURCE_SNAPSHOT_RE.fullmatch(signal_lines[0])
		assert match is not None, signal_lines[0]
		assert match.group("signal") == " reason=signal signum=15"


def test_codex_stall_guard_unreadable_proc_emits_no_snapshot() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-stall-guard-noproc-") as td:
		tmp = Path(td)
		source = STALL_GUARD_SCRIPT.read_text(encoding="utf-8")
		seam = 'RESOURCE_SNAPSHOT_PROC_ROOT = "/proc"'
		assert source.count(seam) == 1
		patched_script = tmp / "codex_stall_guard.sh"
		patched_script.write_text(source.replace(seam, f'RESOURCE_SNAPSHOT_PROC_ROOT = "{tmp / "missing-proc"}"'), encoding="utf-8")
		child_body = "import sys, time; print('out'); sys.stdout.flush(); print('err', file=sys.stderr); sys.stderr.flush(); time.sleep(1.6); raise SystemExit(5)"

		original, original_out, original_err = _run_snapshot_guard(STALL_GUARD_SCRIPT, tmp, "original", child_body)
		unreadable, unreadable_out, unreadable_err = _run_snapshot_guard(patched_script, tmp, "unreadable", child_body)

		assert original.returncode == unreadable.returncode == 5
		assert original_out.read_text(encoding="utf-8") == unreadable_out.read_text(encoding="utf-8") == "out\n"
		assert original_err.read_text(encoding="utf-8") == unreadable_err.read_text(encoding="utf-8") == "err\n"
		assert "CODEX_HEARTBEAT: phase=guard_snapshot_test " in unreadable.stderr
		assert "RUNNER_RESOURCE_SNAPSHOT:" not in unreadable.stderr
		assert "RUNNER_RESOURCE_SNAPSHOT:" in original.stderr


def test_runner_resource_snapshot_helper_is_identical_in_both_wrappers() -> None:
	blocks = []
	for script in (HEARTBEAT_SCRIPT, STALL_GUARD_SCRIPT):
		text = script.read_text(encoding="utf-8")
		assert text.count(RESOURCE_SNAPSHOT_HELPER_BEGIN) == 1, script
		assert text.count(RESOURCE_SNAPSHOT_HELPER_END) == 1, script
		start = text.index(RESOURCE_SNAPSHOT_HELPER_BEGIN)
		end = text.index(RESOURCE_SNAPSHOT_HELPER_END) + len(RESOURCE_SNAPSHOT_HELPER_END)
		block = text[start:end]
		# No subprocess and no per-process cmdline / environ reads (code lines only).
		code = "\n".join(line for line in block.splitlines() if not line.lstrip().startswith("#"))
		assert "subprocess" not in code and "cmdline" not in code and "environ" not in code
		blocks.append(block)
	assert blocks[0] == blocks[1]


def test_both_wrappers_set_snapshot_root_pid_and_slot_label_after_popen() -> None:
	# Issue #10660: the slot tag is wired outside the shared helper block, right
	# after the child is spawned, in both wrappers; the block itself never
	# reads the environment.
	for script in (HEARTBEAT_SCRIPT, STALL_GUARD_SCRIPT):
		text = script.read_text(encoding="utf-8")
		helper_end = text.index(RESOURCE_SNAPSHOT_HELPER_END)
		popen = text.index("child = subprocess.Popen(")
		root = text.index("RESOURCE_SNAPSHOT_ROOT_PID = child.pid")
		label = text.index('RESOURCE_SNAPSHOT_SLOT_LABEL = os.environ.get("CODEX_HEARTBEAT_SLOT_LABEL", "")')
		assert helper_end < popen < root < label, script
		block = text[text.index(RESOURCE_SNAPSHOT_HELPER_BEGIN):helper_end]
		assert 'RESOURCE_SNAPSHOT_SLOT_LABEL = ""' in block and "RESOURCE_SNAPSHOT_ROOT_PID = 0" in block, script


def test_review_run_reviewers_passes_slot_label_to_both_wrappers() -> None:
	text = (REPO_ROOT / "scripts" / "review_run_reviewers.sh").read_text(encoding="utf-8")
	assert 'CODEX_HEARTBEAT_SLOT_LABEL="${safe_name:-}" "${CODEX_STALL_GUARD_HELPER}"' in text
	assert 'CODEX_HEARTBEAT_SLOT_LABEL="${safe_name:-}" "${CODEX_HEARTBEAT_HELPER}"' in text


# Issue #11726: a forwarded SIGTERM waits CODEX_STALL_KILL_GRACE_SECONDS for
# the child (codex_isolated_exec.sh's workspace write-back) before the SIGKILL
# fallback, instead of 0.5 s. The timer fires 5 s before the grace ends
# (at least 1 s), so the write-back tests use a grace of 10 s.
THREAD_REUSE_SCRIPT = REPO_ROOT / "scripts" / "codex_thread_reuse.sh"
TRAPPED_CLAUDE_WRAPPER = """bash -c 'trap ":" INT TERM; source "$1"; shift; claude_run "$@"'"""
# The child waits for TERM, then needs 2 s to "write back" before it exits.
WRITE_BACK_CHILD_BODY = (
	"import pathlib, signal, sys, time\n"
	"got_term = []\n"
	"signal.signal(signal.SIGTERM, lambda signum, frame: got_term.append(signum))\n"
	"term_deadline = time.monotonic() + 20\n"
	"while not got_term and time.monotonic() < term_deadline:\n"
	"\ttime.sleep(0.05)\n"
	"time.sleep(2)\n"
	"pathlib.Path(sys.argv[1]).write_text('written\\n', encoding='utf-8')\n"
	"raise SystemExit(143)\n"
)


def _forward_grace_env(tmp: Path, grace_secs: str) -> dict[str, str]:
	env = _stall_guard_test_env()
	env["CODEX_HEARTBEAT_ENABLED"] = "1"
	env["CODEX_HEARTBEAT_INTERVAL_SECS"] = "30"
	env["CODEX_STALL_GUARD_ENABLED"] = "false"
	env["CODEX_STALL_TIMEOUT_SECONDS"] = "60"
	env["CODEX_STALL_KILL_GRACE_SECONDS"] = grace_secs
	env["CODEX_STALL_HEARTBEAT_DIR"] = str(tmp / "heartbeats")
	return env


def _forward_grace_guard_cmd(tmp: Path, phase: str, child_body: str, child_arg: Path) -> list[str]:
	return [
		"bash",
		str(STALL_GUARD_SCRIPT),
		"--phase",
		phase,
		"--stdout-file",
		str(tmp / "child.stdout"),
		"--status-file",
		str(tmp / "guard.status"),
		"--",
		"python3",
		"-c",
		child_body,
		str(child_arg),
	]


def test_codex_stall_guard_forwarded_term_lets_trapping_child_finish_write_back() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-stall-guard-forward-grace-") as td:
		tmp = Path(td)
		marker = tmp / "write-back.marker"
		result = subprocess.run(
			["timeout", "--signal=TERM", "--kill-after=20s", "2s"]
			+ _forward_grace_guard_cmd(tmp, "guard_forward_grace_test", WRITE_BACK_CHILD_BODY, marker),
			env=_forward_grace_env(tmp, "10"),
			capture_output=True,
			text=True,
			timeout=30,
		)

		assert result.returncode == 124, result.stderr
		assert marker.is_file(), result.stderr
		assert marker.read_text(encoding="utf-8") == "written\n"


def test_codex_stall_guard_forwarded_term_still_kills_term_ignoring_child() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-stall-guard-forward-kill-") as td:
		tmp = Path(td)
		pid_file = tmp / "child.pid"
		child_body = (
			"import os, signal, sys, time\n"
			"signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
			"open(sys.argv[1], 'w', encoding='ascii').write(str(os.getpid()))\n"
			"time.sleep(30)\n"
		)
		child_pid: int | None = None
		proc = subprocess.Popen(
			_forward_grace_guard_cmd(tmp, "guard_forward_kill_test", child_body, pid_file),
			env=_forward_grace_env(tmp, "1"),
			stdout=subprocess.DEVNULL,
			stderr=subprocess.DEVNULL,
		)
		try:
			deadline = time.monotonic() + 15
			while time.monotonic() < deadline and proc.poll() is None:
				if pid_file.is_file() and pid_file.read_text(encoding="ascii").strip().isdigit():
					break
				time.sleep(0.05)
			child_pid = int(pid_file.read_text(encoding="ascii"))
			proc.send_signal(signal.SIGTERM)
			returncode = proc.wait(timeout=15)

			assert returncode != 0, returncode
			deadline = time.monotonic() + 5
			while time.monotonic() < deadline and _pid_is_running(child_pid):
				time.sleep(0.1)
			assert not _pid_is_running(child_pid), f"TERM-ignoring child still running: pid={child_pid}"
		finally:
			if proc.poll() is None:
				proc.kill()
				proc.wait()
			_kill_pid_if_running(child_pid)


def _start_forward_grace_guard(tmp: Path, phase: str, child_body: str, grace_secs: str, stderr_handle) -> tuple[subprocess.Popen, int]:
	pid_file = tmp / "child.pid"
	proc = subprocess.Popen(
		_forward_grace_guard_cmd(tmp, phase, child_body, pid_file),
		env=_forward_grace_env(tmp, grace_secs),
		stdout=subprocess.DEVNULL,
		stderr=stderr_handle,
	)
	child_pid: int | None = None
	try:
		# The guard writes codex-<child_pid>.json only after installing its
		# signal handlers; a SIGTERM sent before that would kill the guard
		# with the default action and orphan the child in its own session.
		deadline = time.monotonic() + 15
		while time.monotonic() < deadline and proc.poll() is None:
			if child_pid is None and pid_file.is_file() and pid_file.read_text(encoding="ascii").strip().isdigit():
				child_pid = int(pid_file.read_text(encoding="ascii"))
			if child_pid is not None and (tmp / "heartbeats" / f"codex-{child_pid}.json").is_file():
				return proc, child_pid
			time.sleep(0.05)
		raise AssertionError(f"stall guard not ready: child_pid={child_pid} returncode={proc.poll()}")
	except BaseException:
		proc.kill()
		proc.wait()
		_kill_pid_if_running(child_pid)
		raise


def test_codex_stall_guard_forwarded_term_kill_waits_configured_grace() -> None:
	# Grace 8 gives a 3 s timer: the TERM-ignoring child is still alive 1.5 s
	# after the forward (not the old 0.5 s), then SIGKILLed.
	child_body = (
		"import os, signal, sys, time\n"
		"signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
		"open(sys.argv[1], 'w', encoding='ascii').write(str(os.getpid()))\n"
		"time.sleep(30)\n"
	)
	with tempfile.TemporaryDirectory(prefix="codex-stall-guard-forward-configured-") as td:
		tmp = Path(td)
		child_pid: int | None = None
		proc, child_pid = _start_forward_grace_guard(tmp, "guard_forward_configured_test", child_body, "8", subprocess.DEVNULL)
		try:
			proc.send_signal(signal.SIGTERM)
			time.sleep(1.5)
			assert _pid_is_running(child_pid), "child SIGKILLed before the configured grace"
			returncode = proc.wait(timeout=15)
			assert returncode != 0, returncode
			deadline = time.monotonic() + 5
			while time.monotonic() < deadline and _pid_is_running(child_pid):
				time.sleep(0.1)
			assert not _pid_is_running(child_pid), f"TERM-ignoring child still running: pid={child_pid}"
		finally:
			if proc.poll() is None:
				proc.kill()
				proc.wait()
			_kill_pid_if_running(child_pid)


def test_codex_stall_guard_notices_grace_above_fixed_kill_after_bound() -> None:
	child_body = (
		"import os, sys, time\n"
		"open(sys.argv[1], 'w', encoding='ascii').write(str(os.getpid()))\n"
		"time.sleep(30)\n"
	)
	with tempfile.TemporaryDirectory(prefix="codex-stall-guard-forward-notice-") as td:
		tmp = Path(td)
		stderr_path = tmp / "wrapper.stderr"
		child_pid: int | None = None
		with open(stderr_path, "wb") as stderr_handle:
			proc, child_pid = _start_forward_grace_guard(tmp, "guard_forward_notice_test", child_body, "40", stderr_handle)
			try:
				proc.send_signal(signal.SIGTERM)
				proc.wait(timeout=15)
			finally:
				if proc.poll() is None:
					proc.kill()
					proc.wait()
				_kill_pid_if_running(child_pid)
		stderr = stderr_path.read_text(encoding="utf-8", errors="replace")
		assert "::notice::codex_stall_guard forwarded-signal SIGKILL fallback waits 35s;" in stderr, stderr


def test_thread_reuse_claude_wrapper_waits_for_write_back_before_timeout_returns() -> None:
	assert TRAPPED_CLAUDE_WRAPPER in THREAD_REUSE_SCRIPT.read_text(encoding="utf-8")
	with tempfile.TemporaryDirectory(prefix="codex-thread-reuse-claude-wrapper-") as td:
		tmp = Path(td)
		marker = tmp / "write-back.marker"
		result = subprocess.run(
			["timeout", "--signal=TERM", "--kill-after=20s", "2s", "bash", "-c", 'trap ":" INT TERM; "$@"', "_"]
			+ _forward_grace_guard_cmd(tmp, "guard_wrapper_grace_test", WRITE_BACK_CHILD_BODY, marker),
			env=_forward_grace_env(tmp, "10"),
			capture_output=True,
			text=True,
			timeout=30,
		)

		assert result.returncode == 124, result.stderr
		# The write-back has landed by the time timeout returns.
		assert marker.is_file(), result.stderr


def test_thread_reuse_kill_after_secs_tracks_stall_kill_grace() -> None:
	cases = [(None, "45"), ("10", "25"), ("abc", "45"), ("1.5", "45"), ("0", "45"), ("123456", "45"), ("99999999999999999999", "45")]
	for grace, expected in cases:
		env = os.environ.copy()
		env["PYTHONDONTWRITEBYTECODE"] = "1"
		env.pop("CODEX_STALL_KILL_GRACE_SECONDS", None)
		if grace is not None:
			env["CODEX_STALL_KILL_GRACE_SECONDS"] = grace
		result = subprocess.run(
			["bash", "-c", 'source "$1"; codex_thread_reuse_kill_after_secs', "_", str(THREAD_REUSE_SCRIPT)],
			cwd=REPO_ROOT,
			env=env,
			capture_output=True,
			text=True,
			timeout=20,
		)
		assert result.returncode == 0, (grace, result.stderr)
		assert result.stdout == f"{expected}\n", (grace, result.stdout, result.stderr)


def main() -> int:
	test_codex_stall_guard_observe_only_records_event_idle_without_killing_child()
	test_codex_stall_guard_kill_mode_terminates_idle_child_and_returns_nonzero()
	test_codex_stall_guard_heartbeat_appends_budget_fields_when_run_budget_env_present()
	test_stall_guard_caller_contracts_cover_observe_only_mode()
	test_stall_guard_caller_contracts_cover_kill_mode()
	test_stall_guard_script_and_callers_keep_the_expected_contract()
	test_codex_stall_guard_emits_resource_snapshot_after_each_heartbeat()
	test_codex_stall_guard_sigterm_emits_one_signal_snapshot()
	test_codex_stall_guard_preloads_ascii_codec_before_signal_handlers()
	test_codex_stall_guard_sigterm_during_ascii_codec_load_emits_signal_snapshot()
	test_codex_stall_guard_unreadable_proc_emits_no_snapshot()
	test_runner_resource_snapshot_helper_is_identical_in_both_wrappers()
	test_both_wrappers_set_snapshot_root_pid_and_slot_label_after_popen()
	test_review_run_reviewers_passes_slot_label_to_both_wrappers()
	test_codex_stall_guard_forwarded_term_lets_trapping_child_finish_write_back()
	test_codex_stall_guard_forwarded_term_still_kills_term_ignoring_child()
	test_codex_stall_guard_forwarded_term_kill_waits_configured_grace()
	test_codex_stall_guard_notices_grace_above_fixed_kill_after_bound()
	test_thread_reuse_claude_wrapper_waits_for_write_back_before_timeout_returns()
	test_thread_reuse_kill_after_secs_tracks_stall_kill_grace()
	print("OK: codex stall guard helper contract holds")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
