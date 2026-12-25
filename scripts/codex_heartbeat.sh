#!/usr/bin/env bash
set -euo pipefail

usage()
{
	cat >&2 <<'EOF'
Usage: codex_heartbeat.sh --phase <phase> [--engine <codex|claude>] [--stdout-file <path>] [--stderr-file <path>] [--activity-file <path>] -- <command> [args...]
EOF
}

run_without_heartbeat()
{
	if [ -n "${stdout_file}" ] && [ -n "${stderr_file}" ]; then
		exec "$@" > "${stdout_file}" 2> "${stderr_file}"
	elif [ -n "${stdout_file}" ]; then
		exec "$@" > "${stdout_file}"
	elif [ -n "${stderr_file}" ]; then
		exec "$@" 2> "${stderr_file}"
	else
		exec "$@"
	fi
}

phase="unknown"
engine=""
stdout_file=""
stderr_file=""
activity_file=""

while [ "$#" -gt 0 ]; do
	case "$1" in
		--phase)
			phase="${2:-}"
			shift 2
			;;
		--engine)
			engine="${2:-}"
			shift 2
			;;
		--stdout-file)
			stdout_file="${2:-}"
			shift 2
			;;
		--stderr-file)
			stderr_file="${2:-}"
			shift 2
			;;
		--activity-file)
			activity_file="${2:-}"
			shift 2
			;;
		--help|-h)
			usage
			exit 0
			;;
		--)
			shift
			break
			;;
		*)
			echo "codex_heartbeat.sh: unknown option: $1" >&2
			usage
			exit 2
			;;
	esac
done

if [ "$#" -eq 0 ]; then
	echo "codex_heartbeat.sh: missing command" >&2
	usage
	exit 2
fi

heartbeat_enabled_raw="${CODEX_HEARTBEAT_ENABLED:-1}"
heartbeat_interval_raw="${CODEX_HEARTBEAT_INTERVAL_SECS:-30}"
heartbeat_enabled="true"
normalized_enabled="$(printf '%s' "${heartbeat_enabled_raw}" | tr '[:upper:]' '[:lower:]')"
case "${normalized_enabled}" in
	""|1|true|yes|on)
		heartbeat_enabled="true"
		;;
	0|false|no|off)
		heartbeat_enabled="false"
		;;
	*)
		echo "::warning::Invalid CODEX_HEARTBEAT_ENABLED='${heartbeat_enabled_raw}'; defaulting to enabled." >&2
		heartbeat_enabled="true"
		;;
esac

if ! [[ "${heartbeat_interval_raw}" =~ ^[0-9]+$ ]] || [ "${heartbeat_interval_raw}" -le 0 ]; then
	echo "::warning::Invalid CODEX_HEARTBEAT_INTERVAL_SECS='${heartbeat_interval_raw}'; running without heartbeat." >&2
	heartbeat_enabled="false"
	heartbeat_interval_raw="30"
fi

if ! command -v python3 >/dev/null 2>&1; then
	echo "::warning::python3 unavailable; running ${phase} without heartbeat wrapper support." >&2
	run_without_heartbeat "$@"
fi

case "${engine}" in
	""|codex|claude)
		;;
	*)
		echo "::warning::Invalid --engine '${engine}'; omitting the engine log field." >&2
		engine=""
		;;
esac
export CODEX_HEARTBEAT_PHASE="${phase}"
export CODEX_HEARTBEAT_ENGINE="${engine}"
export CODEX_HEARTBEAT_ENABLED_EFFECTIVE="${heartbeat_enabled}"
export CODEX_HEARTBEAT_STDOUT_FILE="${stdout_file}"
export CODEX_HEARTBEAT_STDERR_FILE="${stderr_file}"
export CODEX_HEARTBEAT_ACTIVITY_FILE="${activity_file}"
export CODEX_HEARTBEAT_INTERVAL_SECS_EFFECTIVE="${heartbeat_interval_raw}"

exec env PYTHONSAFEPATH=1 python3 -c "$(cat <<'PY'
from __future__ import annotations

import os
import errno
import re
import selectors
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path


PHASE = os.environ.get("CODEX_HEARTBEAT_PHASE", "unknown")
# `--engine` only adds a log field; without it every line is unchanged.
ENGINE_SUFFIX = f" engine={os.environ['CODEX_HEARTBEAT_ENGINE']}" if os.environ.get("CODEX_HEARTBEAT_ENGINE") else ""
HEARTBEAT_ENABLED = os.environ.get("CODEX_HEARTBEAT_ENABLED_EFFECTIVE", "true") == "true"
STDOUT_FILE = os.environ.get("CODEX_HEARTBEAT_STDOUT_FILE", "")
STDERR_FILE = os.environ.get("CODEX_HEARTBEAT_STDERR_FILE", "")
ACTIVITY_FILE = os.environ.get("CODEX_HEARTBEAT_ACTIVITY_FILE", "")
INTERVAL_SECS = int(os.environ.get("CODEX_HEARTBEAT_INTERVAL_SECS_EFFECTIVE", "30"))
COMMAND = sys.argv[1:]

if not COMMAND:
	raise SystemExit(2)


def _open_output(path: str, fallback):
	if not path:
		return fallback, False
	return open(path, "wb"), True


def _write_activity_marker() -> None:
	if not ACTIVITY_FILE:
		return
	path = Path(ACTIVITY_FILE)
	tmp_path = path.with_name(f"{path.name}.tmp")
	tmp_path.write_text(str(int(time.time())), encoding="ascii")
	os.replace(tmp_path, path)


def _shell_rc(returncode: int) -> int:
	if returncode >= 0:
		return returncode
	return 128 + abs(returncode)


def _budget_suffix_for_now() -> str:
	start_epoch_raw = os.environ.get("CODEX_RUN_BUDGET_START_EPOCH", "")
	soft_deadline_epoch_raw = os.environ.get("CODEX_RUN_BUDGET_SOFT_DEADLINE_EPOCH", "")
	if not start_epoch_raw.isdigit() or not soft_deadline_epoch_raw.isdigit():
		return ""
	now_epoch = int(time.time())
	start_epoch = int(start_epoch_raw)
	soft_deadline_epoch = int(soft_deadline_epoch_raw)
	budget_elapsed = max(0, now_epoch - start_epoch)
	budget_remaining = max(0, soft_deadline_epoch - now_epoch)
	return f" budget_elapsed_secs={budget_elapsed} budget_remaining_secs={budget_remaining}"


# --- RUNNER_RESOURCE_SNAPSHOT helper begin (issue #10495) ---
# Kept byte-identical in scripts/codex_heartbeat.sh and
# scripts/codex_stall_guard.sh (tests/test_codex_stall_guard_scripts.py checks
# parity). One line of runner memory / CPU / disk state, read from /proc and
# statvfs only (no subprocess), printed to the wrapper's own stderr right after
# each CODEX_HEARTBEAT line and once when the wrapper is signalled. Any error
# prints nothing (fail open). RESOURCE_SNAPSHOT_PROC_ROOT is a test seam, not
# an env var. Only /proc/<pid>/status is read per process (never cmdline or
# environ), so no argument or secret reaches the log.
# Issue #10660: when RESOURCE_SNAPSHOT_SLOT_LABEL and RESOURCE_SNAPSHOT_ROOT_PID
# are both set (each wrapper sets them outside this block, from
# CODEX_HEARTBEAT_SLOT_LABEL and its child's PID), each top_rss entry for the
# root PID or one of its descendants (from the PPid links in the same status
# files) renders as <comm>@<label>:<mb>, so a growing process can be tied to its
# reviewer slot. With no label or no root PID the line is unchanged.
RESOURCE_SNAPSHOT_PROC_ROOT = "/proc"
RESOURCE_SNAPSHOT_TOP_N = 5
RESOURCE_SNAPSHOT_SLOT_LABEL = ""
RESOURCE_SNAPSHOT_ROOT_PID = 0
_resource_snapshot_signal_emitted = False
# Load the ascii codec now. The first snapshot would otherwise import it, and a
# signal during that import gives the handler "LookupError: unknown encoding:
# ascii", so the reason=signal line was lost (CI run 51570292223).
import codecs

codecs.lookup("ascii")


def _runner_resource_snapshot_line(extra: str = "") -> str:
	try:
		root = RESOURCE_SNAPSHOT_PROC_ROOT
		meminfo: dict[str, int] = {}
		with open(os.path.join(root, "meminfo"), encoding="ascii", errors="replace") as handle:
			for raw in handle:
				key, _sep, rest = raw.partition(":")
				parts = rest.split()
				if parts and parts[0].isdigit():
					meminfo[key.strip()] = int(parts[0])
		mem_total_mb = meminfo["MemTotal"] // 1024
		mem_avail_mb = meminfo["MemAvailable"] // 1024
		swap_used_mb = max(0, meminfo.get("SwapTotal", 0) - meminfo.get("SwapFree", 0)) // 1024
		psi_some10 = "na"
		try:
			with open(os.path.join(root, "pressure", "memory"), encoding="ascii", errors="replace") as handle:
				for raw in handle:
					fields = raw.split()
					if fields and fields[0] == "some":
						for field in fields[1:]:
							if field.startswith("avg10=") and re.fullmatch(r"\d{1,4}\.\d{1,3}", field[6:]):
								psi_some10 = field[6:]
						break
		except OSError:
			psi_some10 = "na"
		with open(os.path.join(root, "loadavg"), encoding="ascii", errors="replace") as handle:
			load1 = handle.read().split()[0]
		if not re.fullmatch(r"\d{1,5}(?:\.\d{1,3})?", load1):
			return ""
		nproc = os.cpu_count() or 0
		vfs = os.statvfs(os.getcwd())
		disk_free_mb = (vfs.f_bavail * vfs.f_frsize) // 1048576
		rss_rows: list[tuple[int, int, str]] = []
		parent_of: dict[int, int] = {}
		for entry in os.listdir(root):
			if not entry.isdigit():
				continue
			name = ""
			rss_kb = -1
			try:
				with open(os.path.join(root, entry, "status"), encoding="utf-8", errors="replace") as handle:
					for raw in handle:
						if raw.startswith("Name:"):
							name = raw[5:].strip()
						elif raw.startswith("PPid:"):
							parts = raw[5:].split()
							if parts and parts[0].isdigit():
								parent_of[int(entry)] = int(parts[0])
						elif raw.startswith("VmRSS:"):
							parts = raw[6:].split()
							if parts and parts[0].isdigit():
								rss_kb = int(parts[0])
							break
			except OSError:
				continue
			if rss_kb < 0:
				continue
			comm = re.sub(r"[^A-Za-z0-9_.+-]", "_", name)[:15] or "unknown"
			rss_rows.append((rss_kb, int(entry), comm))
		rss_rows.sort(key=lambda row: (-row[0], row[1]))
		slot_label = re.sub(r"[^A-Za-z0-9_.-]", "_", str(RESOURCE_SNAPSHOT_SLOT_LABEL or ""))[:24]
		slot_pids: set[int] = set()
		if slot_label and isinstance(RESOURCE_SNAPSHOT_ROOT_PID, int) and RESOURCE_SNAPSHOT_ROOT_PID > 0:
			kids_of: dict[int, list[int]] = {}
			for kid_pid, parent_pid in parent_of.items():
				kids_of.setdefault(parent_pid, []).append(kid_pid)
			pending = [RESOURCE_SNAPSHOT_ROOT_PID]
			while pending:
				current = pending.pop()
				if current in slot_pids:
					continue
				slot_pids.add(current)
				pending.extend(kids_of.get(current, []))
		top_rss = ",".join(
			f"{comm}{'@' + slot_label if pid in slot_pids else ''}:{rss_kb // 1024}" for rss_kb, pid, comm in rss_rows[:RESOURCE_SNAPSHOT_TOP_N]
		) or "none"
		phase = re.sub(r"[^A-Za-z0-9_.:-]", "_", PHASE)[:64] or "unknown"
		return (
			f"RUNNER_RESOURCE_SNAPSHOT: phase={phase} mem_total_mb={mem_total_mb} mem_avail_mb={mem_avail_mb}"
			f" swap_used_mb={swap_used_mb} mem_psi_some10={psi_some10} load1={load1} nproc={nproc}"
			f" disk_free_mb={disk_free_mb} top_rss={top_rss}{extra}\n"
		)
	except Exception:
		return ""


def _emit_runner_resource_snapshot(extra: str = "") -> bool:
	# True only when a line was written, so the signal latch is set only once
	# a reason=signal line is really in the log.
	try:
		line = _runner_resource_snapshot_line(extra)
		# Once the reason=signal line is out, a periodic line (including one
		# whose /proc scan the signal interrupted) is dropped so the signal
		# reading stays the last snapshot in the log.
		if line and not (extra == "" and _resource_snapshot_signal_emitted):
			os.write(2, line.encode("ascii", errors="replace"))
			return True
	except Exception:
		return False
	return False
# --- RUNNER_RESOURCE_SNAPSHOT helper end ---


stdout_handle, close_stdout = _open_output(STDOUT_FILE, sys.stdout.buffer)
stderr_handle, close_stderr = _open_output(STDERR_FILE, sys.stderr.buffer)
KILL_GRACE_SECS = 0.5
kill_timer: threading.Timer | None = None

child = subprocess.Popen(
	COMMAND,
	stdout=subprocess.PIPE,
	stderr=subprocess.PIPE,
	bufsize=0,
	start_new_session=True,
)
# Issue #10660: tag this wrapper's child tree in RUNNER_RESOURCE_SNAPSHOT.
RESOURCE_SNAPSHOT_ROOT_PID = child.pid
RESOURCE_SNAPSHOT_SLOT_LABEL = os.environ.get("CODEX_HEARTBEAT_SLOT_LABEL", "")

assert child.stdout is not None
assert child.stderr is not None

selector = selectors.DefaultSelector()
for stream, output_handle in ((child.stdout, stdout_handle), (child.stderr, stderr_handle)):
	os.set_blocking(stream.fileno(), False)
	selector.register(stream, selectors.EVENT_READ, output_handle)


def _kill_child_group_if_running() -> None:
	if child.poll() is not None:
		return
	try:
		child_pgid = os.getpgid(child.pid)
	except ProcessLookupError:
		return
	try:
		if child_pgid != os.getpgrp():
			os.killpg(child_pgid, signal.SIGKILL)
		else:
			child.kill()
	except ProcessLookupError:
		return


def _forward_signal(signum: int, _frame) -> None:
	global kill_timer, _resource_snapshot_signal_emitted
	# Issue #10495: record the machine state once, before the signal is
	# forwarded, so a runner shutdown leaves its last snapshot in the log.
	# The latch is set only after the line is written: a failed build leaves
	# periodic snapshots running instead of silencing them for good.
	if HEARTBEAT_ENABLED and not _resource_snapshot_signal_emitted:
		_resource_snapshot_signal_emitted = _emit_runner_resource_snapshot(f" reason=signal signum={int(signum)}")
	if child.poll() is not None:
		return
	try:
		child_pgid = os.getpgid(child.pid)
	except ProcessLookupError:
		return
	try:
		if child_pgid != os.getpgrp():
			os.killpg(child_pgid, signum)
		else:
			child.send_signal(signum)
	except ProcessLookupError:
		return
	if kill_timer is None or not kill_timer.is_alive():
		# Keep the grace short so an upstream `timeout --kill-after` cannot
		# orphan a TERM-ignoring child process once the wrapper places the
		# child tree in its own session.
		kill_timer = threading.Timer(KILL_GRACE_SECS, _kill_child_group_if_running)
		kill_timer.daemon = True
		kill_timer.start()


for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGQUIT):
	try:
		signal.signal(signum, _forward_signal)
	except OSError:
		pass

last_output_at = time.monotonic()
next_heartbeat_at = last_output_at + INTERVAL_SECS

try:
	open_streams = 2
	while open_streams > 0:
		if HEARTBEAT_ENABLED:
			now = time.monotonic()
			timeout = max(0.0, next_heartbeat_at - now)
		else:
			timeout = 1.0
		try:
			events = selector.select(timeout)
		except InterruptedError:
			continue
		except OSError as exc:
			if exc.errno == errno.EINTR:
				continue
			raise
		if events:
			for key, _mask in events:
				stream = key.fileobj
				output_handle = key.data
				chunk = os.read(stream.fileno(), 65536)
				if not chunk:
					selector.unregister(stream)
					stream.close()
					open_streams -= 1
					continue
				last_output_at = time.monotonic()
				next_heartbeat_at = last_output_at + INTERVAL_SECS
				_write_activity_marker()
				output_handle.write(chunk)
				output_handle.flush()
			continue

		if HEARTBEAT_ENABLED:
			# Keep ticking while any inherited stdout/stderr pipe stays open.
			# Descendants can outlive the direct child briefly; gating on
			# child.poll() would let next_heartbeat_at go stale and busy-spin.
			elapsed = int(time.monotonic() - last_output_at)
			os.write(2, f"CODEX_HEARTBEAT: phase={PHASE} elapsed_secs={elapsed}{_budget_suffix_for_now()}{ENGINE_SUFFIX}\n".encode("utf-8"))
			_emit_runner_resource_snapshot()
			_write_activity_marker()
			next_heartbeat_at += INTERVAL_SECS
			while next_heartbeat_at <= time.monotonic():
				next_heartbeat_at += INTERVAL_SECS

	returncode = child.wait()
finally:
	selector.close()
	if kill_timer is not None:
		kill_timer.cancel()
	if close_stdout:
		stdout_handle.close()
	if close_stderr:
		stderr_handle.close()

raise SystemExit(_shell_rc(returncode))
PY
)" "$@"
