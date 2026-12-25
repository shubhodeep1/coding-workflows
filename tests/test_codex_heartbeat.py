#!/usr/bin/env python3
"""Focused contract test for scripts/codex_heartbeat.sh."""

from __future__ import annotations

import os
import re
import signal
import subprocess
import tempfile
import time
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
HEARTBEAT_SCRIPT = REPO_ROOT / "scripts" / "codex_heartbeat.sh"


def _heartbeat_test_env() -> dict[str, str]:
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


def test_codex_heartbeat_emits_idle_lines_without_polluting_child_streams() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-heartbeat-") as td:
		tmp = Path(td)
		stdout_file = tmp / "child.stdout"
		stderr_file = tmp / "child.stderr"
		activity_file = tmp / "activity.txt"
		stdin_payload = "prompt-from-stdin\nsecond-line\n"

		env = _heartbeat_test_env()
		env["CODEX_HEARTBEAT_ENABLED"] = "1"
		env["CODEX_HEARTBEAT_INTERVAL_SECS"] = "1"

		started_at = time.time()
		result = subprocess.run(
			[
				"bash",
				str(HEARTBEAT_SCRIPT),
				"--phase",
				"unit_test",
				"--stdout-file",
				str(stdout_file),
				"--stderr-file",
				str(stderr_file),
				"--activity-file",
				str(activity_file),
				"--",
				"python3",
				"-c",
				(
					"import sys, time; "
					"payload = sys.stdin.read(); "
					"print(payload.replace('\\n', '|')); sys.stdout.flush(); "
					"print('stderr-start', file=sys.stderr); sys.stderr.flush(); "
					"time.sleep(3.6); "
					"raise SystemExit(17)"
				),
			],
			env=env,
			input=stdin_payload,
			capture_output=True,
			text=True,
			timeout=30,
		)
		finished_at = time.time()

		assert result.returncode == 17, result.stderr
		assert result.stdout == ""

		heartbeat_lines = [
			line
			for line in result.stderr.splitlines()
			if line.startswith("CODEX_HEARTBEAT: phase=unit_test elapsed_secs=")
		]
		assert len(heartbeat_lines) >= 2, result.stderr
		elapsed = [
			int(match.group(1))
			for line in heartbeat_lines
			for match in [re.fullmatch(r"CODEX_HEARTBEAT: phase=unit_test elapsed_secs=(\d+)", line)]
			if match is not None
		]
		assert len(elapsed) == len(heartbeat_lines), heartbeat_lines
		assert elapsed == sorted(elapsed), heartbeat_lines
		assert elapsed[0] >= 1, heartbeat_lines
		assert elapsed[-1] >= 2, heartbeat_lines

		assert stdout_file.read_text(encoding="utf-8") == "prompt-from-stdin|second-line|\n"
		child_stderr = stderr_file.read_text(encoding="utf-8")
		assert child_stderr == "stderr-start\n"
		assert "CODEX_HEARTBEAT:" not in child_stderr
		activity_seen_at = int(activity_file.read_text(encoding="utf-8").strip())
		assert activity_seen_at >= int(started_at) + 2
		assert activity_seen_at <= int(finished_at)


def test_codex_heartbeat_appends_budget_fields_when_run_budget_env_present() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-heartbeat-budget-") as td:
		tmp = Path(td)
		stdout_file = tmp / "child.stdout"
		stderr_file = tmp / "child.stderr"

		env = _heartbeat_test_env()
		env["CODEX_HEARTBEAT_ENABLED"] = "1"
		env["CODEX_HEARTBEAT_INTERVAL_SECS"] = "1"
		now_epoch = int(time.time())
		env["CODEX_RUN_BUDGET_START_EPOCH"] = str(now_epoch - 5)
		env["CODEX_RUN_BUDGET_SOFT_DEADLINE_EPOCH"] = str(now_epoch + 90)
		env["CODEX_RUN_BUDGET_TOTAL_SECS"] = "95"

		result = subprocess.run(
			[
				"bash",
				str(HEARTBEAT_SCRIPT),
				"--phase",
				"budget_test",
				"--stdout-file",
				str(stdout_file),
				"--stderr-file",
				str(stderr_file),
				"--",
				"python3",
				"-c",
				(
					"import sys, time; "
					"print('stdout-budget'); sys.stdout.flush(); "
					"time.sleep(2.4)"
				),
			],
			env=env,
			capture_output=True,
			text=True,
			timeout=15,
		)

		assert result.returncode == 0, result.stderr
		heartbeat_lines = [
			line
			for line in result.stderr.splitlines()
			if line.startswith("CODEX_HEARTBEAT: phase=budget_test elapsed_secs=")
		]
		assert heartbeat_lines, result.stderr

		budget_samples: list[tuple[int, int, int]] = []
		for line in heartbeat_lines:
			match = re.fullmatch(
				r"CODEX_HEARTBEAT: phase=budget_test elapsed_secs=(\d+) budget_elapsed_secs=(\d+) budget_remaining_secs=(\d+)",
				line,
			)
			assert match is not None, heartbeat_lines
			budget_samples.append(tuple(int(match.group(i)) for i in (1, 2, 3)))

		assert budget_samples[0][1] >= 5, heartbeat_lines
		assert budget_samples[-1][1] >= budget_samples[0][1], heartbeat_lines
		assert budget_samples[-1][2] <= budget_samples[0][2], heartbeat_lines
		assert stdout_file.read_text(encoding="utf-8") == "stdout-budget\n"
		assert stderr_file.read_text(encoding="utf-8") == ""


def test_codex_heartbeat_disabled_still_tracks_child_activity() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-heartbeat-disabled-") as td:
		tmp = Path(td)
		stdout_file = tmp / "child.stdout"
		stderr_file = tmp / "child.stderr"
		activity_file = tmp / "activity.txt"

		env = _heartbeat_test_env()
		env["CODEX_HEARTBEAT_ENABLED"] = "0"
		env["CODEX_HEARTBEAT_INTERVAL_SECS"] = "1"

		result = subprocess.run(
			[
				"bash",
				str(HEARTBEAT_SCRIPT),
				"--phase",
				"disabled_test",
				"--stdout-file",
				str(stdout_file),
				"--stderr-file",
				str(stderr_file),
				"--activity-file",
				str(activity_file),
				"--",
				"python3",
				"-c",
				(
					"import sys, time; "
					"print('stdout-only'); sys.stdout.flush(); "
					"print('stderr-only', file=sys.stderr); sys.stderr.flush(); "
					"time.sleep(0.2)"
				),
			],
			env=env,
			capture_output=True,
			text=True,
			timeout=10,
		)

		assert result.returncode == 0, result.stderr
		assert result.stdout == ""
		assert result.stderr == ""
		assert stdout_file.read_text(encoding="utf-8") == "stdout-only\n"
		assert stderr_file.read_text(encoding="utf-8") == "stderr-only\n"
		assert re.fullmatch(r"\d+", activity_file.read_text(encoding="utf-8").strip())


def test_codex_heartbeat_keeps_emitting_while_descendant_holds_pipes_open() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-heartbeat-descendant-") as td:
		tmp = Path(td)
		env = _heartbeat_test_env()
		env["CODEX_HEARTBEAT_ENABLED"] = "1"
		env["CODEX_HEARTBEAT_INTERVAL_SECS"] = "1"

		result = subprocess.run(
			[
				"bash",
				str(HEARTBEAT_SCRIPT),
				"--phase",
				"post_exit_stream_test",
				"--stdout-file",
				str(tmp / "child.stdout"),
				"--stderr-file",
				str(tmp / "child.stderr"),
				"--",
				"python3",
				"-c",
				(
					"import subprocess, sys, time; "
					"subprocess.Popen(['python3', '-c', 'import time; time.sleep(3.2)'], "
					"stdout=sys.stdout, stderr=sys.stderr); "
					"time.sleep(0.2)"
				),
			],
			env=env,
			capture_output=True,
			text=True,
			timeout=15,
		)

		assert result.returncode == 0, result.stdout + result.stderr
		heartbeat_lines = [
			line
			for line in result.stderr.splitlines()
			if line.startswith("CODEX_HEARTBEAT: phase=post_exit_stream_test elapsed_secs=")
		]
		assert len(heartbeat_lines) >= 2, result.stderr


def test_codex_heartbeat_timeout_kill_after_does_not_leave_child_running() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-heartbeat-timeout-") as td:
		tmp = Path(td)
		child_pid_file = tmp / "child.pid"
		env = _heartbeat_test_env()
		env["CODEX_HEARTBEAT_ENABLED"] = "0"
		child_pid: int | None = None

		try:
			result = subprocess.run(
				[
					"timeout",
					"--signal=TERM",
					"--kill-after=1s",
					"1s",
					"bash",
					str(HEARTBEAT_SCRIPT),
					"--phase",
					"kill_after_test",
					"--",
					"python3",
					"-c",
					(
						"import os, signal, sys, time; "
						"signal.signal(signal.SIGTERM, signal.SIG_IGN); "
						"open(sys.argv[1], 'w', encoding='ascii').write(str(os.getpid())); "
						"time.sleep(1000)"
					),
					str(child_pid_file),
				],
				env=env,
				capture_output=True,
				text=True,
				timeout=10,
			)

			assert result.returncode != 0, result.stdout + result.stderr
			child_pid = int(child_pid_file.read_text(encoding="ascii").strip())
			deadline = time.time() + 5
			while time.time() < deadline and _pid_is_running(child_pid):
				time.sleep(0.1)
			assert not _pid_is_running(child_pid), f"heartbeat child still running after timeout kill-after: pid={child_pid}"
		finally:
			_kill_pid_if_running(child_pid)


# Issue #10495: the RUNNER_RESOURCE_SNAPSHOT line printed after each heartbeat.
RESOURCE_SNAPSHOT_RE = re.compile(
	r"RUNNER_RESOURCE_SNAPSHOT: phase=(?P<phase>[A-Za-z0-9_.:-]{1,64}) mem_total_mb=(?P<mem_total_mb>\d+) mem_avail_mb=(?P<mem_avail_mb>\d+)"
	r" swap_used_mb=(?P<swap_used_mb>\d+) mem_psi_some10=(?P<mem_psi_some10>\d+\.\d+|na) load1=(?P<load1>\d+(?:\.\d+)?) nproc=(?P<nproc>\d+)"
	r" disk_free_mb=(?P<disk_free_mb>\d+) top_rss=(?P<top_rss>none|[A-Za-z0-9_.+-]{1,15}(?:@[A-Za-z0-9_.-]{1,24})?:\d+(?:,[A-Za-z0-9_.+-]{1,15}(?:@[A-Za-z0-9_.-]{1,24})?:\d+){0,4})"
	r"(?P<signal> reason=signal signum=\d{1,2})?"
)


def _assert_snapshot_follows_each_heartbeat(stderr: str, phase: str) -> list[re.Match[str]]:
	lines = stderr.splitlines()
	heartbeat_indexes = [index for index, line in enumerate(lines) if line.startswith(f"CODEX_HEARTBEAT: phase={phase} ")]
	assert heartbeat_indexes, stderr
	snapshots: list[re.Match[str]] = []
	for index in heartbeat_indexes:
		assert index + 1 < len(lines), stderr
		match = RESOURCE_SNAPSHOT_RE.fullmatch(lines[index + 1])
		assert match is not None, lines[index + 1]
		assert match.group("phase") == phase
		assert match.group("signal") is None
		assert int(match.group("mem_total_mb")) > 0
		assert 0 <= int(match.group("mem_avail_mb")) <= int(match.group("mem_total_mb"))
		assert int(match.group("swap_used_mb")) >= 0
		assert float(match.group("load1")) >= 0
		assert int(match.group("nproc")) >= 1
		assert int(match.group("disk_free_mb")) >= 0
		if match.group("mem_psi_some10") != "na":
			assert float(match.group("mem_psi_some10")) >= 0
		snapshots.append(match)
	assert len([line for line in lines if line.startswith("RUNNER_RESOURCE_SNAPSHOT:")]) == len(heartbeat_indexes), stderr
	return snapshots


def _run_wrapper_with_sigterm(script: Path, phase: str, tmp: Path, extra_env: dict[str, str] | None = None) -> tuple[int, str]:
	env = _heartbeat_test_env()
	env["CODEX_HEARTBEAT_ENABLED"] = "1"
	env["CODEX_HEARTBEAT_INTERVAL_SECS"] = "1"
	env.update(extra_env or {})
	# The wrapper's stderr goes to a file, not a pipe: mixing a buffered
	# readline() with communicate() drops what readline() already buffered
	# (communicate() reads the raw fd), which lost lines on CI.
	wrapper_stderr_path = tmp / "wrapper.stderr"
	with open(wrapper_stderr_path, "wb") as wrapper_stderr:
		proc = subprocess.Popen(
			[
				"bash",
				str(script),
				"--phase",
				phase,
				"--stdout-file",
				str(tmp / "child.stdout"),
				"--stderr-file",
				str(tmp / "child.stderr"),
				"--",
				"python3",
				"-c",
				"import time; time.sleep(20)",
			],
			env=env,
			stdout=subprocess.DEVNULL,
			stderr=wrapper_stderr,
		)
	try:
		heartbeat_prefix = f"CODEX_HEARTBEAT: phase={phase} ".encode()
		deadline = time.monotonic() + 15
		while time.monotonic() < deadline and proc.poll() is None:
			if heartbeat_prefix in wrapper_stderr_path.read_bytes():
				break
			time.sleep(0.05)
		assert heartbeat_prefix in wrapper_stderr_path.read_bytes(), wrapper_stderr_path.read_text(encoding="utf-8", errors="replace")
		proc.send_signal(signal.SIGTERM)
		# wait() is bounded, so a hung wrapper fails the test.
		returncode = proc.wait(timeout=15)
		return returncode, wrapper_stderr_path.read_text(encoding="utf-8", errors="replace")
	finally:
		if proc.poll() is None:
			proc.kill()
			proc.wait()


def test_codex_heartbeat_emits_resource_snapshot_after_each_heartbeat() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-heartbeat-snapshot-") as td:
		tmp = Path(td)
		stdout_file = tmp / "child.stdout"
		stderr_file = tmp / "child.stderr"
		env = _heartbeat_test_env()
		env["CODEX_HEARTBEAT_ENABLED"] = "1"
		env["CODEX_HEARTBEAT_INTERVAL_SECS"] = "1"

		result = subprocess.run(
			[
				"bash",
				str(HEARTBEAT_SCRIPT),
				"--phase",
				"snapshot_test",
				"--stdout-file",
				str(stdout_file),
				"--stderr-file",
				str(stderr_file),
				"--",
				"python3",
				"-c",
				(
					"import sys, time; "
					"print('stdout-line'); sys.stdout.flush(); "
					"print('stderr-line', file=sys.stderr); sys.stderr.flush(); "
					"time.sleep(2.5)"
				),
			],
			env=env,
			capture_output=True,
			text=True,
			timeout=15,
		)

		assert result.returncode == 0, result.stderr
		snapshots = _assert_snapshot_follows_each_heartbeat(result.stderr, "snapshot_test")
		assert len(snapshots) >= 2, result.stderr
		# The CODEX_HEARTBEAT line itself is unchanged.
		for line in result.stderr.splitlines():
			if line.startswith("CODEX_HEARTBEAT:"):
				assert re.fullmatch(r"CODEX_HEARTBEAT: phase=snapshot_test elapsed_secs=\d+", line), line
		assert stdout_file.read_text(encoding="utf-8") == "stdout-line\n"
		child_stderr = stderr_file.read_text(encoding="utf-8")
		assert child_stderr == "stderr-line\n"
		assert "CODEX_HEARTBEAT:" not in child_stderr
		assert "RUNNER_RESOURCE_SNAPSHOT:" not in child_stderr


def test_codex_heartbeat_disabled_emits_no_snapshot_on_signal() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-heartbeat-snapshot-off-") as td:
		tmp = Path(td)
		env = _heartbeat_test_env()
		env["CODEX_HEARTBEAT_ENABLED"] = "0"
		proc = subprocess.Popen(
			["bash", str(HEARTBEAT_SCRIPT), "--phase", "snapshot_off", "--", "python3", "-c", "import time; time.sleep(20)"],
			env=env,
			cwd=str(tmp),
			stdout=subprocess.DEVNULL,
			stderr=subprocess.PIPE,
			text=True,
		)
		try:
			time.sleep(1.0)
			proc.send_signal(signal.SIGTERM)
			_out, err = proc.communicate(timeout=15)
		finally:
			if proc.poll() is None:
				proc.kill()
				proc.wait()
		assert proc.returncode == 143, err
		assert "RUNNER_RESOURCE_SNAPSHOT:" not in err
		assert "CODEX_HEARTBEAT:" not in err


def test_codex_heartbeat_sigterm_emits_one_signal_snapshot() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-heartbeat-sigterm-") as td:
		tmp = Path(td)
		returncode, stderr = _run_wrapper_with_sigterm(HEARTBEAT_SCRIPT, "sigterm_test", tmp)

		# The signal is still forwarded: the child dies of SIGTERM -> 128+15.
		assert returncode == 143, stderr
		signal_lines = [line for line in stderr.splitlines() if line.startswith("RUNNER_RESOURCE_SNAPSHOT:") and " reason=signal" in line]
		assert len(signal_lines) == 1, stderr
		match = RESOURCE_SNAPSHOT_RE.fullmatch(signal_lines[0])
		assert match is not None, signal_lines[0]
		assert match.group("signal") == " reason=signal signum=15"
		child_stderr = (tmp / "child.stderr").read_text(encoding="utf-8")
		assert "RUNNER_RESOURCE_SNAPSHOT:" not in child_stderr


def test_codex_heartbeat_signal_snapshot_never_meets_a_half_loaded_codec() -> None:
	# A SIGTERM that landed while the first periodic snapshot was importing
	# encodings.ascii gave the handler "unknown encoding: ascii", and the
	# reason=signal line was lost (CI run 51570292223). The probe reports, and
	# signals the wrapper during, any import of that codec after the handlers
	# are installed.
	seam = "last_output_at = time.monotonic()\nnext_heartbeat_at = last_output_at + INTERVAL_SECS\n"
	probe = """import importlib.machinery


class _AsciiImportProbe:
	def find_spec(self, name, path=None, target=None):
		if name != "encodings.ascii":
			return None
		sys.meta_path.remove(self)
		spec = importlib.machinery.PathFinder.find_spec(name, path)
		real_exec_module = spec.loader.exec_module

		def exec_module(module):
			os.write(2, b"LATE_ASCII_IMPORT\\n")
			os.kill(os.getpid(), signal.SIGTERM)
			real_exec_module(module)

		spec.loader.exec_module = exec_module
		return spec


sys.meta_path.insert(0, _AsciiImportProbe())
"""
	with tempfile.TemporaryDirectory(prefix="codex-heartbeat-codec-") as td:
		tmp = Path(td)
		source = HEARTBEAT_SCRIPT.read_text(encoding="utf-8")
		assert source.count(seam) == 1
		probed_script = tmp / "codex_heartbeat.sh"
		probed_script.write_text(source.replace(seam, probe + seam), encoding="utf-8")
		returncode, stderr = _run_wrapper_with_sigterm(probed_script, "codec_test", tmp)
		assert returncode == 143, stderr
		assert "LATE_ASCII_IMPORT" not in stderr, stderr
		assert stderr.count(" reason=signal signum=15") == 1, stderr


def test_codex_heartbeat_unreadable_proc_emits_no_snapshot() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-heartbeat-noproc-") as td:
		tmp = Path(td)
		source = HEARTBEAT_SCRIPT.read_text(encoding="utf-8")
		seam = 'RESOURCE_SNAPSHOT_PROC_ROOT = "/proc"'
		assert source.count(seam) == 1
		patched_script = tmp / "codex_heartbeat.sh"
		patched_script.write_text(source.replace(seam, f'RESOURCE_SNAPSHOT_PROC_ROOT = "{tmp / "missing-proc"}"'), encoding="utf-8")

		outputs: dict[str, tuple[int, str, str, list[str]]] = {}
		for label, script in (("original", HEARTBEAT_SCRIPT), ("unreadable", patched_script)):
			stdout_file = tmp / f"{label}.stdout"
			stderr_file = tmp / f"{label}.stderr"
			env = _heartbeat_test_env()
			env["CODEX_HEARTBEAT_ENABLED"] = "1"
			env["CODEX_HEARTBEAT_INTERVAL_SECS"] = "1"
			result = subprocess.run(
				[
					"bash",
					str(script),
					"--phase",
					"noproc_test",
					"--stdout-file",
					str(stdout_file),
					"--stderr-file",
					str(stderr_file),
					"--",
					"python3",
					"-c",
					(
						"import sys, time; "
						"print('out'); sys.stdout.flush(); "
						"print('err', file=sys.stderr); sys.stderr.flush(); "
						"time.sleep(1.6); "
						"raise SystemExit(5)"
					),
				],
				env=env,
				capture_output=True,
				text=True,
				timeout=15,
			)
			outputs[label] = (
				result.returncode,
				stdout_file.read_text(encoding="utf-8"),
				stderr_file.read_text(encoding="utf-8"),
				result.stderr.splitlines(),
			)

		original, unreadable = outputs["original"], outputs["unreadable"]
		assert unreadable[:3] == original[:3] == (5, "out\n", "err\n")
		assert any(line.startswith("CODEX_HEARTBEAT: phase=noproc_test ") for line in unreadable[3]), unreadable[3]
		assert not any(line.startswith("RUNNER_RESOURCE_SNAPSHOT:") for line in unreadable[3]), unreadable[3]
		assert any(line.startswith("RUNNER_RESOURCE_SNAPSHOT:") for line in original[3]), original[3]


# Issue #10660: top_rss entries of the wrapper's child tree carry the slot tag.
RESOURCE_SNAPSHOT_HELPER_BEGIN = "# --- RUNNER_RESOURCE_SNAPSHOT helper begin (issue #10495) ---"
RESOURCE_SNAPSHOT_HELPER_END = "# --- RUNNER_RESOURCE_SNAPSHOT helper end ---"
_FAKE_PROCS = {
	# pid: (name, ppid, rss_kb or None for a kernel thread)
	1: ("systemd", 0, 10240),
	2: ("kthreadd", 0, None),
	100: ("python3", 1, 20480),
	101: ("bash", 100, 4096),
	102: ("opencode", 101, 12000000),
	200: ("node", 1, 500000),
	300: ("kworker/0:1", 2, None),
}


def _load_snapshot_helper(script: Path) -> dict[str, object]:
	import re as _re

	text = script.read_text(encoding="utf-8")
	start = text.index(RESOURCE_SNAPSHOT_HELPER_BEGIN)
	end = text.index(RESOURCE_SNAPSHOT_HELPER_END) + len(RESOURCE_SNAPSHOT_HELPER_END)
	namespace: dict[str, object] = {"os": os, "re": _re, "PHASE": "review_run_reviewers"}
	exec(compile(text[start:end], str(script), "exec"), namespace)  # noqa: S102 - trusted repo source
	return namespace


def _write_fake_proc(root: Path) -> None:
	root.mkdir()
	(root / "meminfo").write_text(
		"MemTotal:       16000000 kB\nMemAvailable:    8000000 kB\nSwapTotal:             0 kB\nSwapFree:              0 kB\n",
		encoding="ascii",
	)
	(root / "loadavg").write_text("0.50 0.40 0.30 1/100 123\n", encoding="ascii")
	for pid, (name, ppid, rss_kb) in _FAKE_PROCS.items():
		(root / str(pid)).mkdir()
		rows = [f"Name:\t{name}", "Umask:\t0022", "State:\tS (sleeping)", f"Tgid:\t{pid}", f"Pid:\t{pid}", f"PPid:\t{ppid}", "TracerPid:\t0"]
		if rss_kb is not None:
			rows.append(f"VmRSS:\t{rss_kb} kB")
		rows.append("Threads:\t1")
		(root / str(pid) / "status").write_text("\n".join(rows) + "\n", encoding="utf-8")


def _snapshot_top_rss(tmp: Path, label: str, root_pid: int) -> str:
	namespace = _load_snapshot_helper(HEARTBEAT_SCRIPT)
	namespace["RESOURCE_SNAPSHOT_PROC_ROOT"] = str(tmp / "proc")
	namespace["RESOURCE_SNAPSHOT_SLOT_LABEL"] = label
	namespace["RESOURCE_SNAPSHOT_ROOT_PID"] = root_pid
	line = namespace["_runner_resource_snapshot_line"]()
	assert isinstance(line, str) and line.endswith("\n"), line
	assert line.startswith("RUNNER_RESOURCE_SNAPSHOT: phase=review_run_reviewers mem_total_mb=15625 mem_avail_mb=7812 "), line
	return line.rstrip("\n").split(" top_rss=", 1)[1]


def test_resource_snapshot_tags_only_the_wrapper_child_tree() -> None:
	with tempfile.TemporaryDirectory(prefix="codex-heartbeat-slot-tag-") as td:
		tmp = Path(td)
		_write_fake_proc(tmp / "proc")
		untagged = "opencode:11718,node:488,python3:20,systemd:10,bash:4"
		# No label or no root PID: the line is unchanged.
		assert _snapshot_top_rss(tmp, "", 0) == untagged
		assert _snapshot_top_rss(tmp, "", 100) == untagged
		assert _snapshot_top_rss(tmp, "openai_gpt-6-luna", 0) == untagged
		# Root 100 and its descendants (101, 102) are tagged; the others are not.
		assert _snapshot_top_rss(tmp, "openai_gpt-6-luna", 100) == (
			"opencode@openai_gpt-6-luna:11718,node:488,python3@openai_gpt-6-luna:20,systemd:10,bash@openai_gpt-6-luna:4"
		)
		assert _snapshot_top_rss(tmp, "slot", 101) == "opencode@slot:11718,node:488,python3:20,systemd:10,bash@slot:4"
		# A root PID that is not in the table tags only itself (nothing here).
		assert _snapshot_top_rss(tmp, "slot", 999) == untagged
		# The label is sanitized to [A-Za-z0-9_.-] and cut to 24 characters.
		assert _snapshot_top_rss(tmp, "a b=c,d@e", 102).startswith("opencode@a_b_c_d_e:11718,")
		assert _snapshot_top_rss(tmp, "x" * 40, 102).startswith(f"opencode@{'x' * 24}:11718,")


def test_wrapper_sets_snapshot_root_pid_and_label_after_spawning_child() -> None:
	text = HEARTBEAT_SCRIPT.read_text(encoding="utf-8")
	popen = text.index("child = subprocess.Popen(")
	root = text.index("RESOURCE_SNAPSHOT_ROOT_PID = child.pid")
	label = text.index('RESOURCE_SNAPSHOT_SLOT_LABEL = os.environ.get("CODEX_HEARTBEAT_SLOT_LABEL", "")')
	assert text.index(RESOURCE_SNAPSHOT_HELPER_END) < popen < root < label


def main() -> int:
	test_codex_heartbeat_emits_idle_lines_without_polluting_child_streams()
	test_codex_heartbeat_appends_budget_fields_when_run_budget_env_present()
	test_codex_heartbeat_disabled_still_tracks_child_activity()
	test_codex_heartbeat_keeps_emitting_while_descendant_holds_pipes_open()
	test_codex_heartbeat_timeout_kill_after_does_not_leave_child_running()
	test_codex_heartbeat_emits_resource_snapshot_after_each_heartbeat()
	test_codex_heartbeat_disabled_emits_no_snapshot_on_signal()
	test_codex_heartbeat_sigterm_emits_one_signal_snapshot()
	test_codex_heartbeat_signal_snapshot_never_meets_a_half_loaded_codec()
	test_codex_heartbeat_unreadable_proc_emits_no_snapshot()
	test_resource_snapshot_tags_only_the_wrapper_child_tree()
	test_wrapper_sets_snapshot_root_pid_and_label_after_spawning_child()
	print("OK: codex heartbeat helper contract holds")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
