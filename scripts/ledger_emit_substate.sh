#!/usr/bin/env bash
set -euo pipefail

ledger_substate_warn()
{
	printf '::warning::ledger_emit_substate %s\n' "$*" >&2
}

ledger_substates_enabled()
{
	local enabled
	enabled="$(printf '%s' "${LEDGER_SUBSTATES_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	case "${enabled}" in
		1|true|yes|on)
			return 0
			;;
		*)
			return 1
			;;
	esac
}

# Job-scoped circuit breaker switch (LEDGER_EMIT_CIRCUIT_BREAKER_ENABLED).
# Unlike LEDGER_SUBSTATES_ENABLED, only unset, empty or `true` (any case) mean
# on and only `false` means off; any other value (including `1`/`yes`/`on`)
# means off with a warning.  The raw value is never echoed.
ledger_emit_circuit_breaker_enabled()
{
	local circuit_switch
	circuit_switch="$(printf '%s' "${LEDGER_EMIT_CIRCUIT_BREAKER_ENABLED-}" | tr '[:upper:]' '[:lower:]')"
	case "${circuit_switch}" in
		''|true)
			return 0
			;;
		false)
			return 1
			;;
		*)
			ledger_substate_warn "invalid LEDGER_EMIT_CIRCUIT_BREAKER_ENABLED value; circuit breaker disabled"
			return 1
			;;
	esac
}

resolve_ai_memory_script()
{
	local script_dir repo_root candidate

	script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
	repo_root="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"

	for candidate in \
		"${LEDGER_AI_MEMORY_SCRIPT:-}" \
		"${script_dir}/ai_memory.py" \
		"${repo_root}/scripts/ai_memory.py"; do
		[ -n "${candidate}" ] || continue
		if [ -f "${candidate}" ]; then
			printf '%s\n' "${candidate}"
			return 0
		fi
	done

	return 1
}

build_metadata_payload()
{
	LEDGER_METADATA_JSON="${metadata_json}" \
	LEDGER_PHASE="${phase}" \
	LEDGER_MODE="${mode}" \
	LEDGER_SUBSTATE="${substate}" \
	LEDGER_ATTEMPT="${attempt}" \
	LEDGER_LANE="${lane}" \
	LEDGER_MODEL="${model}" \
	LEDGER_TOKENS_INPUT="${tokens_input}" \
	LEDGER_TOKENS_OUTPUT="${tokens_output}" \
	LEDGER_TOKENS_TOTAL="${tokens_total}" \
	LEDGER_TOKENS_LOG_FILE="${tokens_log_file}" \
	LEDGER_TOKENS_LOG_MAX_BYTES="${LEDGER_TOKENS_LOG_MAX_BYTES:-}" \
	PYTHONDONTWRITEBYTECODE=1 python3 - <<'PY'
import json
import os
import re
from pathlib import Path


def parse_int(value):
	if value is None:
		return None
	text = str(value).strip()
	if not text or text.lower() in {"na", "null", "none", "-"}:
		return None
	text = text.replace(",", "")
	if re.fullmatch(r"[0-9]+", text):
		return int(text)
	return None


def find_usage_dict(payload):
	if isinstance(payload, dict):
		usage = payload.get("usage")
		if isinstance(usage, dict):
			return usage
		for value in payload.values():
			found = find_usage_dict(value)
			if isinstance(found, dict):
				return found
	elif isinstance(payload, list):
		for value in payload:
			found = find_usage_dict(value)
			if isinstance(found, dict):
				return found
	return None


def parse_usage_from_text(text):
	decoder = json.JSONDecoder()
	usage = None
	index = 0
	text_length = len(text)
	while index < text_length:
		next_object_start = text.find("{", index)
		if next_object_start == -1:
			break
		try:
			payload, end = decoder.raw_decode(text, next_object_start)
		except json.JSONDecodeError:
			index = next_object_start + 1
			continue
		found = find_usage_dict(payload)
		if isinstance(found, dict):
			usage = found
		index = max(end, next_object_start + 1)
	if isinstance(usage, dict):
		return {
			"input": parse_int(usage.get("prompt_tokens") or usage.get("input_tokens")),
			"output": parse_int(usage.get("completion_tokens") or usage.get("output_tokens")),
			"total": parse_int(usage.get("total_tokens")),
		}
	return {}


def parse_openrouter_usage_line(text):
	matched_line = ""
	for line in text.splitlines():
		if "openrouter usage" in line.lower():
			matched_line = line
	if not matched_line:
		return {}
	result = {}
	for key, target in (("prompt_tokens", "input"), ("completion_tokens", "output"), ("total_tokens", "total")):
		match = re.search(rf"{key}=([0-9][0-9,]*|na|null|none|-)", matched_line, flags=re.IGNORECASE)
		if match:
			result[target] = parse_int(match.group(1))
	return result


def parse_tokens_used(text):
	matches = re.findall(r"tokens used[^0-9]*([0-9][0-9,]*)", text, flags=re.IGNORECASE)
	if not matches:
		return None
	return parse_int(matches[-1])


metadata = json.loads(os.environ.get("LEDGER_METADATA_JSON", "{}") or "{}")
if not isinstance(metadata, dict):
	raise SystemExit("metadata JSON must be an object")

metadata["phase"] = os.environ["LEDGER_PHASE"]
metadata["mode"] = os.environ["LEDGER_MODE"]

substate = os.environ.get("LEDGER_SUBSTATE", "").strip()
if substate:
	metadata["run_substate"] = substate

attempt = parse_int(os.environ.get("LEDGER_ATTEMPT"))
if attempt is not None:
	metadata["attempt"] = attempt

lane = os.environ.get("LEDGER_LANE", "").strip()
if lane:
	metadata["lane"] = lane

model = os.environ.get("LEDGER_MODEL", "").strip()
if model:
	metadata["model"] = model

token_values = {
	"input": parse_int(os.environ.get("LEDGER_TOKENS_INPUT")),
	"output": parse_int(os.environ.get("LEDGER_TOKENS_OUTPUT")),
	"total": parse_int(os.environ.get("LEDGER_TOKENS_TOTAL")),
}


def read_tokens_log_tail(tokens_log_path, tail_max_bytes):
	"""Return the trailing `tail_max_bytes` of the log, snapped to a line start.

	Every parser above keeps the LAST match it finds, and editor CLIs write
	their usage summary at the end of the log, so the tail carries the same
	answer the whole file would.  Reading the whole file does not: the
	`{`-candidate scan in parse_usage_from_text() is O(n^2) in the document
	length, because json.JSONDecodeError's constructor counts newlines from
	byte 0 of the document on every failed candidate.  A 30 MB codex log
	therefore burns over an hour of pure CPU per call and silently consumes
	the caller's whole job budget (run 34074649678 on issue #4017 lost a
	3-hour implement job to two such calls; the log carried no `usage`
	object at all and its only `tokens used` line sat 20 bytes from EOF).

	A `tail_max_bytes` of exactly 0 disables the bound and reads the whole
	file.  That is the only disabling value that can reach here: the caller
	derives it from LEDGER_TOKENS_LOG_MAX_BYTES through parse_int(), which
	yields a non-negative integer or None, and None becomes the default.
	The `<= 0` guard below is defensive for direct callers, not a contract.
	"""
	if tail_max_bytes <= 0:
		return tokens_log_path.read_text(encoding="utf-8", errors="replace")
	tokens_log_size = tokens_log_path.stat().st_size
	if tokens_log_size <= tail_max_bytes:
		return tokens_log_path.read_text(encoding="utf-8", errors="replace")
	# Read one byte ahead of the window so a seek that lands exactly after a
	# newline is recognised as already line-aligned.  Without it the first
	# line of the window, complete though it is, would be dropped below.
	# tokens_log_size > tail_max_bytes here, so the offset is never negative.
	with tokens_log_path.open("rb") as tokens_log_handle:
		tokens_log_handle.seek(tokens_log_size - tail_max_bytes - 1)
		byte_before_window = tokens_log_handle.read(1)
		tail_chunk = tokens_log_handle.read()
	if byte_before_window != b"\n":
		# Drop the partial first line, and with it any split UTF-8 sequence
		# at the seek point.  When the window holds no newline at all, keep
		# it whole rather than discarding every candidate match in it.
		first_newline_at = tail_chunk.find(b"\n")
		if first_newline_at != -1:
			tail_chunk = tail_chunk[first_newline_at + 1:]
	return tail_chunk.decode("utf-8", errors="replace")


tokens_log_max_bytes = parse_int(os.environ.get("LEDGER_TOKENS_LOG_MAX_BYTES"))
if tokens_log_max_bytes is None:
	tokens_log_max_bytes = 1048576

log_path_raw = os.environ.get("LEDGER_TOKENS_LOG_FILE", "").strip()
if log_path_raw:
	log_path = Path(log_path_raw)
	if log_path.exists():
		text = read_tokens_log_tail(log_path, tokens_log_max_bytes)
		for parsed in (parse_usage_from_text(text), parse_openrouter_usage_line(text)):
			for key, value in parsed.items():
				if token_values.get(key) is None and value is not None:
					token_values[key] = value
		tokens_used_total = parse_tokens_used(text)
		if token_values.get("total") is None and tokens_used_total is not None:
			token_values["total"] = tokens_used_total

if token_values.get("total") is None and token_values.get("input") is not None and token_values.get("output") is not None:
	token_values["total"] = token_values["input"] + token_values["output"]

token_payload = {key: value for key, value in token_values.items() if value is not None}
if token_payload:
	metadata["tokens"] = token_payload

print(json.dumps(metadata, ensure_ascii=True, sort_keys=True))
PY
}

emit_deduped_run_event()
{
	LEDGER_MARKER_DIR="${marker_dir}" \
	LEDGER_DEDUPE_KEY="${dedupe_key}" \
	LEDGER_AI_MEMORY_SCRIPT="${ai_memory_script}" \
	LEDGER_REPO_ROOT="${repo_root}" \
	LEDGER_RUN_ID="${run_id}" \
	LEDGER_WORKFLOW="${workflow}" \
	LEDGER_EVENT_TYPE="${event_type}" \
	LEDGER_STATUS="${status}" \
	LEDGER_MESSAGE="${message}" \
	LEDGER_ISSUE_NUMBER="${issue_number}" \
	LEDGER_PR_NUMBER="${pr_number}" \
	LEDGER_ACTOR="${actor}" \
	LEDGER_METADATA_PAYLOAD="${metadata_payload}" \
	LEDGER_EMIT_TIMEOUT_SECONDS="${LEDGER_EMIT_TIMEOUT_SECONDS:-}" \
	PYTHONDONTWRITEBYTECODE=1 python3 - <<'PY'
import fcntl
import hashlib
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path


marker_dir = Path(os.environ["LEDGER_MARKER_DIR"])
dedupe_key = os.environ["LEDGER_DEDUPE_KEY"]
ai_memory_script = os.environ["LEDGER_AI_MEMORY_SCRIPT"]
marker_dir.mkdir(parents=True, exist_ok=True)
key_hash = hashlib.sha256(dedupe_key.encode("utf-8")).hexdigest()
lock_path = marker_dir / f"{key_hash}.lock"
state_path = marker_dir / f"{key_hash}.json"

with lock_path.open("a+", encoding="utf-8") as handle:
	fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
	if state_path.is_file():
		try:
			state = json.loads(state_path.read_text(encoding="utf-8"))
		except json.JSONDecodeError:
			state = {}
		if state.get("dedupe_key") == dedupe_key and state.get("status") == "emitted":
			print("duplicate")
			raise SystemExit(0)

	cmd = [
		sys.executable,
		ai_memory_script,
		"record-run-event",
		"--repo-root",
		os.environ["LEDGER_REPO_ROOT"],
		"--run-id",
		os.environ["LEDGER_RUN_ID"],
		"--workflow",
		os.environ["LEDGER_WORKFLOW"],
		"--event-type",
		os.environ["LEDGER_EVENT_TYPE"],
		"--status",
		os.environ["LEDGER_STATUS"],
		"--message",
		os.environ["LEDGER_MESSAGE"],
		"--issue-number",
		os.environ.get("LEDGER_ISSUE_NUMBER", ""),
		"--pr-number",
		os.environ.get("LEDGER_PR_NUMBER", ""),
		"--actor",
		os.environ["LEDGER_ACTOR"],
		"--metadata-json",
		os.environ["LEDGER_METADATA_PAYLOAD"],
	]
	# Telemetry must never outlive the work it describes.  record-run-event
	# touches the ai-memory store, so an unbounded call here would hold the
	# exclusive flock above and stall the caller's job with no log line until
	# the runner's own timeout cancelled it.  Bound it and fail open.
	# Contract (README / agents.md): a positive finite number of seconds
	# bounds the call, exactly `0` disables the bound, and anything else --
	# empty, negative, `nan`, `inf`, or non-numeric -- falls back to the
	# default.  Only `0` may remove the safety bound; a typo never should.
	emit_timeout_raw = (os.environ.get("LEDGER_EMIT_TIMEOUT_SECONDS") or "").strip()
	emit_timeout = 120.0
	if emit_timeout_raw:
		try:
			emit_timeout_parsed = float(emit_timeout_raw)
		except ValueError:
			emit_timeout_parsed = None
		if emit_timeout_parsed is not None and math.isfinite(emit_timeout_parsed):
			if emit_timeout_parsed == 0:
				emit_timeout = None
			elif emit_timeout_parsed > 0:
				emit_timeout = emit_timeout_parsed

	# The call runs in its own session so a timeout can stop the whole
	# process group: killing only ai_memory.py left its git clone or push
	# running past the limit (issue #10497).  Its write clone goes under a
	# per-call parent directory (AI_MEMORY_WRITE_CLONE_PARENT_DIR), removed on
	# every path, so a killed call's clone is cleaned up without touching
	# concurrent calls' clones.  TMPDIR is left alone on purpose: the
	# ai-memory write lock lives in tempfile.gettempdir() and must stay
	# shared by every writer on the runner.
	emit_clone_parent_dir = tempfile.mkdtemp(prefix="ledger-emit-clone-")
	emit_child_env = dict(os.environ)
	emit_child_env["AI_MEMORY_WRITE_CLONE_PARENT_DIR"] = emit_clone_parent_dir
	emit_proc = None
	emit_timed_out = False
	emit_stdout = ""
	emit_stderr = ""
	emit_previous_handlers = {}

	def kill_emit_group(sig):
		if emit_proc is None:
			return
		try:
			os.killpg(emit_proc.pid, sig)
		except (ProcessLookupError, PermissionError):
			pass

	def forward_signal_and_exit(signum, _frame):
		# A new session would otherwise stop a job cancellation from
		# reaching the call: stop the group, clean up, then die by the same
		# signal as before.
		kill_emit_group(signal.SIGTERM)
		kill_emit_group(signal.SIGKILL)
		shutil.rmtree(emit_clone_parent_dir, ignore_errors=True)
		signal.signal(signum, signal.SIG_DFL)
		os.kill(os.getpid(), signum)

	try:
		for forwarded_signal in (signal.SIGTERM, signal.SIGINT):
			emit_previous_handlers[forwarded_signal] = signal.signal(forwarded_signal, forward_signal_and_exit)
		emit_proc = subprocess.Popen(
			cmd,
			stdout=subprocess.PIPE,
			stderr=subprocess.PIPE,
			text=True,
			start_new_session=True,
			env=emit_child_env,
		)
		try:
			emit_stdout, emit_stderr = emit_proc.communicate(timeout=emit_timeout)
		except subprocess.TimeoutExpired:
			emit_timed_out = True
			kill_emit_group(signal.SIGTERM)
			try:
				emit_proc.communicate(timeout=5)
			except subprocess.TimeoutExpired:
				pass
			# Always, even when the leader has exited: git children that
			# outlived it still hold the group.
			kill_emit_group(signal.SIGKILL)
			try:
				emit_proc.communicate(timeout=5)
			except subprocess.TimeoutExpired:
				pass
	finally:
		for forwarded_signal, previous_handler in emit_previous_handlers.items():
			signal.signal(forwarded_signal, previous_handler if previous_handler is not None else signal.SIG_DFL)
		shutil.rmtree(emit_clone_parent_dir, ignore_errors=True)
	if emit_timed_out:
		print(f"emit_failed:timeout:record-run-event exceeded {emit_timeout}s")
		raise SystemExit(0)
	completed = subprocess.CompletedProcess(cmd, emit_proc.returncode, emit_stdout, emit_stderr)
	if completed.returncode != 0:
		detail = (completed.stderr or completed.stdout or "").strip().replace("\n", " | ")
		if detail:
			print(f"emit_failed:{completed.returncode}:{detail[:500]}")
		else:
			print(f"emit_failed:{completed.returncode}")
		raise SystemExit(0)

	state_path.write_text(
		json.dumps({"dedupe_key": dedupe_key, "status": "emitted"}, ensure_ascii=True, sort_keys=True) + "\n",
		encoding="utf-8",
	)
	print("emitted")
PY
}

run_id=""
workflow=""
phase=""
mode=""
substate=""
attempt=""
lane=""
model=""
issue_number=""
pr_number=""
actor=""
event_type="run_substate"
status=""
message=""
metadata_json='{}'
tokens_input=""
tokens_output=""
tokens_total=""
tokens_log_file=""
repo_root=""

while [ "$#" -gt 0 ]; do
	case "$1" in
		--run-id)
			run_id="${2:-}"
			shift 2
			;;
		--workflow)
			workflow="${2:-}"
			shift 2
			;;
		--phase)
			phase="${2:-}"
			shift 2
			;;
		--mode)
			mode="${2:-}"
			shift 2
			;;
		--substate)
			substate="${2:-}"
			shift 2
			;;
		--attempt)
			attempt="${2:-}"
			shift 2
			;;
		--lane)
			lane="${2:-}"
			shift 2
			;;
		--model)
			model="${2:-}"
			shift 2
			;;
		--issue-number)
			issue_number="${2:-}"
			shift 2
			;;
		--pr-number)
			pr_number="${2:-}"
			shift 2
			;;
		--actor)
			actor="${2:-}"
			shift 2
			;;
		--event-type)
			event_type="${2:-}"
			shift 2
			;;
		--status)
			status="${2:-}"
			shift 2
			;;
		--message)
			message="${2:-}"
			shift 2
			;;
		--metadata-json)
			metadata_json="${2:-{}}"
			shift 2
			;;
		--tokens-input)
			tokens_input="${2:-}"
			shift 2
			;;
		--tokens-output)
			tokens_output="${2:-}"
			shift 2
			;;
		--tokens-total)
			tokens_total="${2:-}"
			shift 2
			;;
		--tokens-log-file)
			tokens_log_file="${2:-}"
			shift 2
			;;
		--repo-root)
			repo_root="${2:-}"
			shift 2
			;;
		--)
			shift
			break
			;;
		*)
			ledger_substate_warn "unknown argument: $1"
			exit 0
			;;
	esac
done

if ! ledger_substates_enabled; then
	exit 0
fi

if ! command -v python3 >/dev/null 2>&1; then
	ledger_substate_warn "python3 unavailable; skipping substate emission"
	exit 0
fi

if [ -z "${run_id}" ] || [ -z "${workflow}" ] || [ -z "${phase}" ]; then
	ledger_substate_warn "run_id, workflow, and phase are required"
	exit 0
fi

if [ "${event_type}" = "run_substate" ] && [ -z "${substate}" ]; then
	ledger_substate_warn "substate is required when event_type=run_substate"
	exit 0
fi

if [ -z "${mode}" ]; then
	mode="default"
fi
if [ -z "${actor}" ]; then
	actor="${GITHUB_ACTOR:-codex-bot}"
fi
if [ -z "${repo_root}" ]; then
	repo_root="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
fi

ai_memory_script="$(resolve_ai_memory_script || true)"
if [ -z "${ai_memory_script}" ]; then
	ledger_substate_warn "ai_memory.py unavailable; skipping substate emission"
	exit 0
fi

dedupe_state="${substate:-${event_type}}"
seen_scope="$(printf '%s' "${run_id}_${GITHUB_RUN_ATTEMPT:-1}_${GITHUB_JOB:-default}" | tr '/[:space:]:' '_')"
seen_file_default="${RUNNER_TEMP:-/tmp}/ledger-substates/${seen_scope}.seen"
seen_file="${LEDGER_SUBSTATES_SEEN_FILE:-${seen_file_default}}"
marker_dir="${seen_file}.d"
# Circuit breaker sentinel: once a record-run-event call in this job times
# out or fails authentication, later substates in the same job are skipped
# silently instead of each paying the full emit timeout again.  marker_dir
# is scoped by run id, run attempt and job (or LEDGER_SUBSTATES_SEEN_FILE).
ledger_circuit_sentinel="${marker_dir}/circuit_open"
ledger_circuit_breaker_on="false"
if ledger_emit_circuit_breaker_enabled; then
	ledger_circuit_breaker_on="true"
fi
if [ "${ledger_circuit_breaker_on}" = "true" ] && [ -e "${ledger_circuit_sentinel}" ]; then
	exit 0
fi
dedupe_key="${workflow}|${phase}|${mode}|${attempt:-0}|${lane:-}|${event_type}|${dedupe_state}"

if [ -z "${status}" ]; then
	case "${event_type}" in
		run_substate)
			case "${substate}" in
				Succeeded)
					status="ok"
					;;
				Failed)
					status="error"
					;;
				TimedOut)
					status="timeout"
					;;
				Stalled)
					status="stalled"
					;;
				*)
					status="info"
					;;
			esac
			;;
		codex_stall_killed)
			status="stalled"
			;;
		*)
			status="info"
			;;
	esac
fi

if [ -z "${message}" ]; then
	if [ "${event_type}" = "run_substate" ]; then
		message="Run substate ${substate}"
	else
		message="Run ledger event ${event_type}"
	fi
fi

metadata_error_file="$(mktemp)"
if ! metadata_payload="$(build_metadata_payload 2>"${metadata_error_file}")"; then
	if [ -s "${metadata_error_file}" ]; then
		while IFS= read -r line; do
			ledger_substate_warn "metadata build failed: ${line}"
		done < "${metadata_error_file}"
	else
		ledger_substate_warn "could not build metadata payload; skipping substate emission"
	fi
	rm -f "${metadata_error_file}"
	exit 0
fi
rm -f "${metadata_error_file}"

if [ -z "${metadata_payload}" ]; then
	ledger_substate_warn "could not build metadata payload; skipping substate emission"
	exit 0
fi

emit_error_file="$(mktemp)"
if ! emit_result="$(emit_deduped_run_event 2>"${emit_error_file}")"; then
	if [ -s "${emit_error_file}" ]; then
		while IFS= read -r line; do
			ledger_substate_warn "emit failed: ${line}"
		done < "${emit_error_file}"
	else
		ledger_substate_warn "could not emit substate; skipping substate emission"
	fi
	rm -f "${emit_error_file}"
	exit 0
fi
rm -f "${emit_error_file}"

case "${emit_result}" in
	duplicate|emitted)
		exit 0
		;;
	emit_failed:*)
		ledger_substate_warn "record-run-event failed (${emit_result#emit_failed:}); skipping substate emission"
		if [ "${ledger_circuit_breaker_on}" = "true" ]; then
			ledger_circuit_reason=""
			case "${emit_result}" in
				emit_failed:timeout:*)
					ledger_circuit_reason="timeout"
					;;
				*)
					# A 403 that is a (secondary) rate limit or abuse response is
					# transient, not an authentication failure; leave it closed.
					if grep -Eiq 'authentication failed|could not read username|bad credentials|http 401|http 403|returned error: 403|permission to .* denied' <<<"${emit_result#emit_failed:}" \
						&& ! grep -Eiq 'rate limit|abuse' <<<"${emit_result#emit_failed:}"; then
						ledger_circuit_reason="auth"
					fi
					;;
			esac
			if [ -n "${ledger_circuit_reason}" ]; then
				mkdir -p "${marker_dir}" 2>/dev/null || true
				# noclobber gives O_EXCL create-once semantics: only the caller
				# that creates the sentinel prints the circuit-opened warning.
				if ( set -C; : > "${ledger_circuit_sentinel}" ) 2>/dev/null; then
					ledger_substate_warn "circuit opened (reason=${ledger_circuit_reason}); later substates in this job are skipped"
				fi
			fi
		fi
		exit 0
		;;
	*)
		ledger_substate_warn "could not emit substate; skipping substate emission"
		exit 0
		;;
esac
