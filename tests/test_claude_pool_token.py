#!/usr/bin/env python3
"""scripts/claude_pool_token.sh and .github/actions/claude-pool-token (plan Phase 4).

A stub HTTP server plays the Actions OIDC endpoint and the claude-pool-broker
Worker on loopback; a fake `claude` answers the Haiku probe from a
per-token usage table. Checks the pool layout scripts/ai_engine.sh reads,
the least-used ordering, every available=false reason, masking, and the
post-step cleanup. Also asserts that no coding-workflows workflow or
template references the CLAUDE_POOL_TOKEN_* secrets, which live only in
shubhodeep1/claude-workers. The action also runs as CommonJS under a
consumer whose root package.json sets "type": "module".
"""

from __future__ import annotations

import http.server
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import threading
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "claude_pool_token.sh"
ACTION_DIR = REPO_ROOT / ".github" / "actions" / "claude-pool-token"
REQUEST_TOKEN = "runner-request-token-123"
JWT = "eyJhbGciOiJSUzI1NiJ9.eyJyZXBvc2l0b3J5IjoieCJ9.c2lnbmF0dXJlc2lnbmF0dXJl"

FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys
assert "ACTIONS_ID_TOKEN_REQUEST_TOKEN" not in os.environ
assert "ACTIONS_ID_TOKEN_REQUEST_URL" not in os.environ
assert "GH_TOKEN" not in os.environ
assert "GITHUB_TOKEN" not in os.environ
import time
table = json.loads(os.environ["FAKE_PROBE_TABLE"])
oauth_token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "")
entry = table.get(oauth_token, {"auth": True})
started = time.time()
def record_run():
	log = os.environ.get("FAKE_PROBE_LOG")
	if not log:
		return
	home = os.environ.get("HOME")
	config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
	def mode(path):
		return oct(os.stat(path).st_mode & 0o777) if path and os.path.isdir(path) else None
	line = json.dumps({
		"name": entry.get("name"), "start": started, "end": time.time(),
		"home": home, "config_dir": config_dir, "home_mode": mode(home), "config_dir_mode": mode(config_dir),
		"argv_has_token": bool(oauth_token) and any(oauth_token in arg for arg in sys.argv),
	}) + "\n"
	fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
	try:
		os.write(fd, line.encode())
	finally:
		os.close(fd)
if entry.get("sleep"):
	time.sleep(float(entry["sleep"]))
record_run()
if "exit" in entry:
	sys.exit(int(entry["exit"]))
def emit(event):
	print(json.dumps(event))
if entry.get("auth"):
	emit({"type": "result", "subtype": "success", "is_error": True, "result": "Failed to authenticate. API Error: 401 OAuth access token is invalid."})
	sys.exit(1)
emit({"type": "rate_limit_event", "rate_limit_info": {"status": entry.get("status", "allowed"), "unifiedWindows": {
	"five_hour": {"utilization": entry["five"], "resetsAt": 1000},
	"seven_day": {"utilization": entry["seven"], "resetsAt": 2000}}}})
emit({"type": "result", "subtype": "success", "is_error": False, "result": "OK"})
'''

# Stand-in for curl, installed only when the test host has none (the pre-push
# test gate image has no curl, so every stub-server case ended curl_missing).
# It handles just the flags scripts/claude_pool_token.sh passes:
# -sS -o FILE -w '%{http_code}' --max-time N -X METHOD -H VALUE|@FILE URL.
# Like curl without -f: any HTTP status exits 0; no response prints 000, exit 7.
FAKE_CURL = r'''#!/usr/bin/env python3
import sys, urllib.error, urllib.request
args, out, fmt, method, timeout, headers, url = sys.argv[1:], None, "", "GET", 30.0, [], None
i = 0
while i < len(args):
	arg = args[i]
	if arg in ("-o", "-w", "--max-time", "-X", "-H"):
		i += 1
		value = args[i]
		if arg == "-o":
			out = value
		elif arg == "-w":
			fmt = value
		elif arg == "--max-time":
			timeout = float(value)
		elif arg == "-X":
			method = value
		elif value.startswith("@"):
			headers.extend(line for line in open(value[1:], encoding="utf-8").read().splitlines() if line.strip())
		else:
			headers.append(value)
	elif not arg.startswith("-"):
		url = arg
	i += 1
request = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None)
for header in headers:
	key, _, value = header.partition(":")
	request.add_header(key.strip(), value.strip())
code, body, rc = 0, None, 7
try:
	with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout) as response:
		code, body, rc = response.status, response.read(), 0
except urllib.error.HTTPError as error:
	code, body, rc = error.code, error.read(), 0
except OSError:
	pass
if body is not None and out:
	with open(out, "wb") as handle:
		handle.write(body)
sys.stdout.write(fmt.replace("%{http_code}", f"{code:03d}"))
sys.exit(rc)
'''


class _Stub(http.server.BaseHTTPRequestHandler):
	protocol_version = "HTTP/1.0"
	broker_status = 200
	broker_body: dict = {}
	seen: list[dict] = []
	# Queued OIDC statuses (#8481 retry tests); empty keeps the plain 200.
	oidc_statuses: list[int] = []
	# Queued broker responses (#10527 retry tests); empty keeps broker_status/body.
	broker_responses: list[tuple[int, dict]] = []

	def log_message(self, *_args):
		pass

	def _send(self, status: int, body: dict) -> None:
		payload = json.dumps(body).encode()
		self.send_response(status)
		self.send_header("Content-Type", "application/json")
		self.send_header("Content-Length", str(len(payload)))
		self.end_headers()
		self.wfile.write(payload)

	def do_GET(self):
		_Stub.seen.append({"method": "GET", "path": self.path, "auth": self.headers.get("Authorization")})
		if self.path.startswith("/oidc?") and self.headers.get("Authorization") == f"bearer {REQUEST_TOKEN}":
			if _Stub.oidc_statuses:
				status = _Stub.oidc_statuses.pop(0)
				self._send(status, {"value": JWT} if status == 200 else {})
			else:
				self._send(200, {"value": JWT})
		else:
			self._send(401, {})

	def do_POST(self):
		_Stub.seen.append({"method": "POST", "path": self.path, "auth": self.headers.get("Authorization")})
		if self.path == "/v1/pool" and self.headers.get("Authorization") == f"Bearer {JWT}":
			if _Stub.broker_responses:
				status, body = _Stub.broker_responses.pop(0)
				self._send(status, body)
			else:
				self._send(_Stub.broker_status, _Stub.broker_body)
		else:
			self._send(403, {"error": "missing_token"})


@pytest.fixture()
def env(tmp_path: Path):
	server = http.server.HTTPServer(("127.0.0.1", 0), _Stub)
	thread = threading.Thread(target=server.serve_forever, daemon=True)
	thread.start()
	port = server.server_address[1]
	_Stub.seen = []
	_Stub.oidc_statuses = []
	_Stub.broker_responses = []
	_Stub.broker_status = 200
	_Stub.broker_body = {
		"accounts": [{"name": "ALPHA", "token": "tok-alpha\n"}, {"name": "BETA", "token": " tok-beta "}],
		"probe_model": "claude-haiku-4-5-20251001",
		"gate": 0.9,
	}
	config = tmp_path / "claude_engine.json"
	config.write_text(json.dumps({"broker_url": f"http://127.0.0.1:{port}/v1/pool", "gate_utilization": 0.9}), encoding="utf-8")
	fake_bin = tmp_path / "bin"
	fake_bin.mkdir()
	fake = fake_bin / "claude"
	fake.write_text(FAKE_CLAUDE, encoding="utf-8")
	fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
	# A separate directory, so test_cli_missing (which drops the `claude` one) keeps curl.
	curl_bin = tmp_path / "curl-bin"
	curl_bin.mkdir()
	if shutil.which("curl") is None:
		fake_curl = curl_bin / "curl"
		fake_curl.write_text(FAKE_CURL, encoding="utf-8")
		fake_curl.chmod(fake_curl.stat().st_mode | stat.S_IXUSR)
	runner_temp = tmp_path / "rt"
	runner_temp.mkdir()
	values = {
		key: value
		for key, value in os.environ.items()
		if not key.startswith(("CLAUDE_", "ACTIONS_ID_TOKEN", "GITHUB_OUTPUT")) and key != "GITHUB_ACTIONS" and key.lower() not in ("http_proxy", "https_proxy", "all_proxy")
	}
	values.update(
		{
			"PATH": f"{fake_bin}:{os.environ['PATH']}:{curl_bin}",
			# Most cases exercise the loopback broker outside Actions; the Actions-only rejection test overrides this.
			"GITHUB_ACTIONS": "false",
			"RUNNER_TEMP": str(runner_temp),
			"GITHUB_OUTPUT": str(tmp_path / "output.txt"),
			"CLAUDE_ENGINE_CONFIG": str(config),
			"ACTIONS_ID_TOKEN_REQUEST_URL": f"http://127.0.0.1:{port}/oidc?api-version=2.0",
			"ACTIONS_ID_TOKEN_REQUEST_TOKEN": REQUEST_TOKEN,
			"FAKE_PROBE_TABLE": json.dumps({"tok-alpha": {"five": 0.5, "seven": 0.3}, "tok-beta": {"five": 0.2, "seven": 0.1}}),
			"NO_PROXY": "127.0.0.1,localhost",
			"no_proxy": "127.0.0.1,localhost",
			"PYTHONDONTWRITEBYTECODE": "1",
		}
	)
	yield {"env": values, "tmp": tmp_path, "pool": runner_temp / "claude-pool", "config": config}
	server.shutdown()
	server.server_close()


def outputs_text(env: dict) -> str:
	return Path(env["env"]["GITHUB_OUTPUT"]).read_text(encoding="utf-8")


def _run(env: dict, **extra: str) -> tuple[subprocess.CompletedProcess, dict[str, str]]:
	values = dict(env["env"], **extra)
	for key in [k for k, v in values.items() if v is None]:
		values.pop(key)
	result = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env=values, timeout=120, check=False)
	outputs: dict[str, str] = {}
	output_path = Path(values["GITHUB_OUTPUT"])
	if output_path.exists():
		for line in output_path.read_text(encoding="utf-8").splitlines():
			key, _, value = line.partition("=")
			outputs[key] = value
	return result, outputs


def _without_masks(text: str) -> str:
	return "\n".join(line for line in text.splitlines() if not line.startswith("::add-mask::"))


def test_selected_pool_is_ordered_least_used_first(env: dict) -> None:
	result, outputs = _run(env, GH_TOKEN="probe-must-not-see", GITHUB_TOKEN="probe-must-not-see")
	assert result.returncode == 0, result.stderr
	probes = json.loads(outputs.pop("probes"))
	assert outputs == {"available": "true", "reason": "selected", "accounts": "2", "pool_dir": str(env["pool"])}
	# The `probes` output carries the readings (for the hourly near-cap alert) and never a token.
	assert [(p["account"], p["five_hour"], p["seven_day"], p["status"], p["error"]) for p in probes] == [
		("ALPHA", 0.5, 0.3, "allowed", None), ("BETA", 0.2, 0.1, "allowed", None),
	]
	assert "tok-alpha" not in outputs_text(env) and "tok-beta" not in outputs_text(env)
	pool = env["pool"]
	assert (pool / "order").read_text(encoding="utf-8") == "BETA\nALPHA\n"
	assert (pool / "tokens" / "ALPHA").read_text(encoding="utf-8") == "tok-alpha"
	assert (pool / "tokens" / "BETA").read_text(encoding="utf-8") == "tok-beta"
	assert (pool / "token").read_text(encoding="utf-8") == "tok-beta"
	for path in (pool, pool / "tokens"):
		assert stat.S_IMODE(path.stat().st_mode) == 0o700
	for path in (pool / "tokens" / "ALPHA", pool / "tokens" / "BETA", pool / "token", pool / "order"):
		assert stat.S_IMODE(path.stat().st_mode) == 0o600
	# Every secret is masked, and nothing else prints it.
	assert f"::add-mask::{JWT}" in result.stdout
	assert "::add-mask::tok-alpha" in result.stdout and "::add-mask::tok-beta" in result.stdout
	rest = _without_masks(result.stdout + result.stderr)
	for secret in (JWT, "tok-alpha", "tok-beta", REQUEST_TOKEN):
		assert secret not in rest
	assert "CLAUDE_POOL probe account=BETA five_hour=0.2 seven_day=0.1 status=allowed error=None" in result.stdout
	assert "CLAUDE_POOL available=true reason=selected accounts=2" in result.stdout
	assert not list((pool / "work").glob("*.json"))
	assert [entry["method"] for entry in _Stub.seen] == ["GET", "POST"]
	assert "audience=coding-workflows-claude-pool" in _Stub.seen[0]["path"]


def test_the_pool_layout_is_what_ai_engine_reads(env: dict) -> None:
	_run(env)
	listed = subprocess.run(
		["bash", "-c", f"source {REPO_ROOT / 'scripts' / 'ai_engine.sh'}; ai_engine_accounts"],
		capture_output=True, text=True, env=dict(env["env"], CLAUDE_ENGINE_POOL_DIR=str(env["pool"])), check=False,
	)
	assert listed.stdout.split() == ["BETA", "ALPHA"]


def test_gated_and_rejected_accounts_are_left_out(env: dict) -> None:
	table = {"tok-alpha": {"five": 0.95, "seven": 0.1}, "tok-beta": {"auth": True}}
	_Stub.broker_body["accounts"].append({"name": "GAMMA", "token": "tok-gamma"})
	table["tok-gamma"] = {"five": 0.1, "seven": 0.2}
	result, outputs = _run(env, FAKE_PROBE_TABLE=json.dumps(table))
	assert outputs["available"] == "true" and outputs["accounts"] == "1"
	assert (env["pool"] / "order").read_text(encoding="utf-8") == "GAMMA\n"
	assert sorted(p.name for p in (env["pool"] / "tokens").iterdir()) == ["GAMMA"]


def test_all_gated_is_unavailable_and_removes_the_pool(env: dict) -> None:
	table = {"tok-alpha": {"five": 0.95, "seven": 0.1}, "tok-beta": {"five": 0.2, "seven": 0.99}}
	result, outputs = _run(env, FAKE_PROBE_TABLE=json.dumps(table))
	assert (outputs["available"], outputs["reason"]) == ("false", "all_gated")
	assert not env["pool"].exists()
	# The readings survive the pool removal, so the near-cap alert can still name the accounts.
	assert [(p["account"], p["five_hour"], p["seven_day"]) for p in json.loads(outputs["probes"])] == [("ALPHA", 0.95, 0.1), ("BETA", 0.2, 0.99)]


def test_probe_false_keeps_the_broker_order(env: dict) -> None:
	result, outputs = _run(env, CLAUDE_POOL_PROBE="false")
	assert (outputs["available"], outputs["reason"]) == ("true", "probe_skipped")
	assert (env["pool"] / "order").read_text(encoding="utf-8") == "ALPHA\nBETA\n"


# Parallel probes (CLAUDE_POOL_PROBE_PARALLEL, wfopt-2026-12-02-2 Speed 1).
SIX = [f"A{i}" for i in range(1, 7)]


def _six_accounts(env: dict, sleeps: list[float], extra: dict[str, dict] | None = None) -> dict[str, str]:
	"""Six broker accounts A1..A6; returns the env overrides with a probe log."""
	_Stub.broker_body["accounts"] = [{"name": name, "token": f"tok-{name.lower()}"} for name in SIX]
	table = {}
	for index, name in enumerate(SIX):
		entry = {"five": round(0.1 + 0.05 * index, 2), "seven": round(0.6 - 0.05 * index, 2), "name": name, "sleep": sleeps[index]}
		entry.update((extra or {}).get(name, {}))
		table[f"tok-{name.lower()}"] = entry
	return {"FAKE_PROBE_TABLE": json.dumps(table), "FAKE_PROBE_LOG": str(env["tmp"] / "probe-log.jsonl")}


def _probe_log(env: dict) -> list[dict]:
	path = env["tmp"] / "probe-log.jsonl"
	if not path.exists():
		return []
	return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _max_overlap(runs: list[dict]) -> int:
	events = sorted([(run["start"], 1) for run in runs] + [(run["end"], -1) for run in runs], key=lambda item: (item[0], item[1]))
	current = peak = 0
	for _, delta in events:
		current += delta
		peak = max(peak, current)
	return peak


def _probe_line_accounts(stdout: str) -> list[str]:
	return [m.group(1) for m in re.finditer(r"^CLAUDE_POOL probe account=(\S+) ", stdout, re.M)]


def _assert_no_token_leak(result: subprocess.CompletedProcess, runs: list[dict]) -> None:
	assert runs and not any(run["argv_has_token"] for run in runs)
	rest = _without_masks(result.stdout + result.stderr)
	assert "tok-" not in rest


def _expected_choice(probes: list[dict]) -> list[str]:
	chosen = subprocess.run(
		["python3", str(REPO_ROOT / "scripts" / "claude_engine.py"), "choose", "--gate", "0.9"],
		input=json.dumps(probes), capture_output=True, text=True, check=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
	)
	return json.loads(chosen.stdout)["order"]


def test_parallel_probes_keep_broker_order_when_finishing_in_reverse(env: dict) -> None:
	# The first wave sleeps 1.6/1.2/0.8/0.4 s. Only A1 (1.6 s) and A4 (0.4 s),
	# 1.2 s apart, are compared, so start-up jitter on a loaded runner cannot
	# flip the check.
	extra = _six_accounts(env, [1.6, 1.2, 0.8, 0.4, 0.2, 0.1])
	result, outputs = _run(env, **extra)
	assert result.returncode == 0, result.stderr
	assert (outputs["available"], outputs["reason"]) == ("true", "selected")
	probes = json.loads(outputs["probes"])
	assert [p["account"] for p in probes] == SIX
	assert all(p["error"] is None for p in probes)
	assert _probe_line_accounts(result.stdout) == SIX
	runs = _probe_log(env)
	# A4 finishes before A1, yet the output keeps broker order.
	ends = {run["name"]: run["end"] for run in runs}
	assert ends["A4"] < ends["A1"]
	order = _expected_choice(probes)
	assert (env["pool"] / "order").read_text(encoding="utf-8") == "".join(f"{name}\n" for name in order)
	assert (env["pool"] / "token").read_text(encoding="utf-8") == f"tok-{order[0].lower()}"
	_assert_no_token_leak(result, runs)


def test_probe_parallel_one_is_serial(env: dict) -> None:
	extra = _six_accounts(env, [0.05] * 6)
	result, outputs = _run(env, CLAUDE_POOL_PROBE_PARALLEL="1", **extra)
	assert (outputs["available"], outputs["reason"]) == ("true", "selected")
	assert [p["account"] for p in json.loads(outputs["probes"])] == SIX
	assert _probe_line_accounts(result.stdout) == SIX
	assert "probe_parallel_invalid" not in result.stdout
	runs = sorted(_probe_log(env), key=lambda run: run["start"])
	assert [run["name"] for run in runs] == SIX
	for before, after in zip(runs, runs[1:]):
		assert after["start"] >= before["end"]
	# The serial rollback keeps today's environment: the inherited HOME and no CLAUDE_CONFIG_DIR.
	assert {run["home"] for run in runs} == {env["env"].get("HOME")}
	assert {run["config_dir"] for run in runs} == {None}
	assert not list((env["pool"] / "work").glob("probe-home-*"))


@pytest.mark.parametrize("value", ["0", "17", "abc", "-1", "04", "2;echo INJECTED_MARKER", " 4"])
def test_probe_parallel_invalid_falls_back_to_four(env: dict, value: str) -> None:
	extra = _six_accounts(env, [0.3] * 6)
	result, outputs = _run(env, CLAUDE_POOL_PROBE_PARALLEL=value, **extra)
	assert (outputs["available"], outputs["reason"]) == ("true", "selected")
	output = result.stdout + result.stderr
	# The fallback line is fixed text: the raw value is never echoed.
	assert [line for line in output.splitlines() if "probe_parallel" in line] == ["CLAUDE_POOL probe_parallel_invalid fallback=4"]
	assert "INJECTED_MARKER" not in output
	assert 2 <= _max_overlap(_probe_log(env)) <= 4


@pytest.mark.parametrize("value, cap", [("2", 2), (None, 4)])
def test_probe_concurrency_never_exceeds_cap(env: dict, value: str | None, cap: int) -> None:
	extra = _six_accounts(env, [0.3] * 6)
	result, outputs = _run(env, CLAUDE_POOL_PROBE_PARALLEL=value, **extra)
	assert (outputs["available"], outputs["reason"]) == ("true", "selected")
	assert "probe_parallel_invalid" not in result.stdout
	runs = _probe_log(env)
	assert len(runs) == 6
	assert 1 < _max_overlap(runs) <= cap
	_assert_no_token_leak(result, runs)


def test_parallel_probes_get_distinct_home_and_config_dir(env: dict) -> None:
	extra = _six_accounts(env, [0.1] * 6)
	result, outputs = _run(env, **extra)
	assert (outputs["available"], outputs["reason"]) == ("true", "selected")
	runs = _probe_log(env)
	assert len(runs) == 6
	work = env["pool"] / "work"
	homes = [run["home"] for run in runs]
	config_dirs = [run["config_dir"] for run in runs]
	assert len(set(homes)) == 6 and len(set(config_dirs)) == 6
	for run in runs:
		assert run["home"] == str(work / f"probe-home-{run['name']}")
		assert run["config_dir"] == str(work / f"probe-home-{run['name']}" / ".claude")
		assert run["home_mode"] == oct(0o700) and run["config_dir_mode"] == oct(0o700)
	for pattern in ("probe-home-*", "probe-rc-*", "probe-*.jsonl"):
		assert not list(work.glob(pattern)), pattern


def test_failed_or_timed_out_probe_is_probe_failed_and_order_kept(env: dict) -> None:
	extra = _six_accounts(env, [0.05] * 6, {"A2": {"exit": 3}, "A4": {"sleep": 5}})
	result, outputs = _run(env, CLAUDE_POOL_PROBE_TIMEOUT_SECS="1", **extra)
	assert (outputs["available"], outputs["reason"]) == ("true", "selected")
	probes = json.loads(outputs["probes"])
	assert [p["account"] for p in probes] == SIX
	assert _probe_line_accounts(result.stdout) == SIX
	by_name = {p["account"]: p for p in probes}
	assert by_name["A2"]["error"] == "probe_failed" and by_name["A4"]["error"] == "probe_failed"
	for name in ("A1", "A3", "A5", "A6"):
		assert by_name[name]["error"] is None and by_name[name]["five_hour"] is not None
	order = (env["pool"] / "order").read_text(encoding="utf-8").split()
	assert "A2" not in order and "A4" not in order
	assert not list((env["pool"] / "work").glob("probe-*.jsonl"))


@pytest.mark.parametrize(
	"status, body, reason",
	[
		(403, {"error": "repo_not_allowed"}, "broker_refused_repo_not_allowed"),
		(403, {"error": "Weird Reason!"}, "broker_refused_unknown"),
		(403, {"error": "workflow_ref_not_allowed"}, "broker_refused_workflow_ref_not_allowed"),
		(403, {"error": "workflow_sha_unverifiable"}, "broker_refused_workflow_sha_unverifiable"),
		(503, {"error": "pool_empty"}, "broker_unavailable_503"),
		(502, {"error": "Weird!"}, "broker_unavailable_502"),
		(200, {"accounts": "nope"}, "broker_response_invalid"),
		(200, {"accounts": [{"name": "bad name", "token": "x"}]}, "no_accounts"),
	],
)
def test_broker_failures(env: dict, status: int, body: dict, reason: str) -> None:
	_Stub.broker_status = status
	_Stub.broker_body = body
	result, outputs = _run(env, CLAUDE_POOL_OIDC_RETRY_SLEEPS="0 0")
	assert result.returncode == 0
	assert (outputs["available"], outputs["reason"]) == ("false", reason)
	assert not env["pool"].exists()
	if status >= 500:
		# Retried to the 3-attempt cap; the broker's token is logged when it
		# passes the [a-z_]{1,40} guard, else `unknown` (#10527).
		token = body["error"] if re.fullmatch(r"[a-z_]{1,40}", body["error"]) else "unknown"
		assert len(_posts()) == 3
		assert f"CLAUDE_POOL broker_retry attempt=3 code={status} error={token}" in result.stdout
		assert f"CLAUDE_POOL broker_unavailable code={status} error={token}" in result.stdout
	else:
		# A 403, or a 200 with a bad body, is never retried (#10527).
		assert len(_posts()) == 1
		assert "broker_retry" not in result.stdout


# One function for both cases (it was two before #10527): see the comment
# above test_broker_retry_recovers_after_503 on the CI shard split.
@pytest.mark.parametrize("github_actions", ["false", "true"])
def test_unconfigured_broker(env: dict, github_actions: str) -> None:
	env["config"].write_text(json.dumps({"broker_url": ""}), encoding="utf-8")
	_, outputs = _run(env, GITHUB_ACTIONS=github_actions)
	assert (outputs["available"], outputs["reason"]) == ("false", "broker_not_configured")
	assert _Stub.seen == []


def test_no_oidc_permission(env: dict) -> None:
	_, outputs = _run(env, ACTIONS_ID_TOKEN_REQUEST_URL=None, ACTIONS_ID_TOKEN_REQUEST_TOKEN=None)
	assert (outputs["available"], outputs["reason"]) == ("false", "oidc_unavailable")


def test_untrusted_broker_url_is_refused_before_requesting_oidc(env: dict) -> None:
	env["config"].write_text(json.dumps({"broker_url": "https://attacker.example/v1/pool"}), encoding="utf-8")
	_, outputs = _run(env)
	assert (outputs["available"], outputs["reason"], outputs["accounts"]) == ("false", "broker_not_configured", "0")
	assert _Stub.seen == []


def test_actions_job_cannot_use_loopback_broker(env: dict) -> None:
	_, outputs = _run(env, GITHUB_ACTIONS="true")
	assert (outputs["available"], outputs["reason"]) == ("false", "broker_url_invalid")
	assert _Stub.seen == []


def test_oidc_request_url_without_query_string(env: dict) -> None:
	url = env["env"]["ACTIONS_ID_TOKEN_REQUEST_URL"].split("?", 1)[0]
	_, outputs = _run(env, ACTIONS_ID_TOKEN_REQUEST_URL=url)
	assert outputs["available"] == "true"
	assert "?audience=coding-workflows-claude-pool" in _Stub.seen[0]["path"]


def test_oidc_request_rejected(env: dict) -> None:
	# A 401 is also never retried (#8481); this was test_oidc_401_is_not_retried
	# before #10527 (see the shard-split comment above
	# test_broker_retry_recovers_after_503).
	result, outputs = _run(env, ACTIONS_ID_TOKEN_REQUEST_TOKEN="wrong", CLAUDE_POOL_OIDC_RETRY_SLEEPS="0 0")
	assert (outputs["available"], outputs["reason"]) == ("false", "oidc_request_failed_401")
	assert len(_gets()) == 1
	assert "oidc_retry" not in result.stdout


def _gets() -> list[dict]:
	return [entry for entry in _Stub.seen if entry["method"] == "GET"]


def test_oidc_retry_recovers_after_503(env: dict) -> None:
	_Stub.oidc_statuses = [503, 200]
	result, outputs = _run(env, CLAUDE_POOL_OIDC_RETRY_SLEEPS="0 0")
	assert (outputs["available"], outputs["reason"]) == ("true", "selected")
	assert len(_gets()) == 2
	assert "CLAUDE_POOL oidc_retry attempt=2 code=503" in result.stdout
	rest = _without_masks(result.stdout + result.stderr)
	for secret in (REQUEST_TOKEN, JWT, "audience="):
		assert secret not in rest


def test_oidc_retry_gives_up_after_three_503(env: dict) -> None:
	_Stub.oidc_statuses = [503, 503, 503, 200]
	result, outputs = _run(env, CLAUDE_POOL_OIDC_RETRY_SLEEPS="0 0")
	assert (outputs["available"], outputs["reason"]) == ("false", "oidc_request_failed_503")
	assert len(_gets()) == 3
	assert not [entry for entry in _Stub.seen if entry["method"] == "POST"]
	assert "CLAUDE_POOL oidc_retry attempt=2 code=503" in result.stdout
	assert "CLAUDE_POOL oidc_retry attempt=3 code=503" in result.stdout
	assert "attempt=4" not in result.stdout
	assert not env["pool"].exists()


def test_oidc_retry_flag_false_makes_one_attempt(env: dict) -> None:
	_Stub.oidc_statuses = [503, 200]
	result, outputs = _run(env, CLAUDE_POOL_OIDC_RETRY_ENABLED="FALSE", CLAUDE_POOL_OIDC_RETRY_SLEEPS="0 0")
	assert (outputs["available"], outputs["reason"]) == ("false", "oidc_request_failed_503")
	assert len(_gets()) == 1
	assert "oidc_retry" not in result.stdout
	assert "::warning::" not in result.stderr


def test_oidc_retry_flag_invalid_is_off_with_warning(env: dict) -> None:
	_Stub.oidc_statuses = [503, 200]
	result, outputs = _run(env, CLAUDE_POOL_OIDC_RETRY_ENABLED="maybe", CLAUDE_POOL_OIDC_RETRY_SLEEPS="0 0")
	assert (outputs["available"], outputs["reason"]) == ("false", "oidc_request_failed_503")
	assert len(_gets()) == 1
	assert "::warning::" in result.stderr and "CLAUDE_POOL_OIDC_RETRY_ENABLED" in result.stderr
	assert "maybe" not in result.stdout + result.stderr


@pytest.mark.parametrize("sleeps", ["0", "0 0 0", "x y", "61 0", "-1 0"])
def test_oidc_retry_invalid_sleeps_fall_back(env: dict, sleeps: str) -> None:
	result, outputs = _run(env, CLAUDE_POOL_OIDC_RETRY_SLEEPS=sleeps)
	assert outputs["available"] == "true"
	# The fallback line is fixed text: the raw value is never echoed.
	assert [line for line in result.stdout.splitlines() if "oidc_retry_sleeps_invalid" in line] == ["CLAUDE_POOL oidc_retry_sleeps_invalid fallback=2,5"]


def _posts() -> list[dict]:
	return [entry for entry in _Stub.seen if entry["method"] == "POST"]


# CI's tests-system-python job splits the collected test functions across its
# 32 legs by position (NR % 32, parametrized cases grouped under their
# function), so each function added here moves every later file to another
# leg. Seven new functions moved base leg 0's load onto leg 7, which also runs
# the ~7.5-minute validation self-test. Leg 7 still passed on head 5c2f8fd, but
# from head ee9fd358 on it was cancelled on every final CI run (20-minute
# timeout most likely; no log), so the extra load is a suspected cause, not a
# proven one. The #10527 cases are therefore
# parametrized cases of a few functions, and two near-duplicate pairs above
# were merged, so this file has as many test functions as before #10527.
# The two names below are the PR's red-on-base acceptance targets.
@pytest.mark.parametrize("retry_flag", [None, "FALSE", "maybe"])
def test_broker_retry_recovers_after_503(env: dict, retry_flag: str | None) -> None:
	# The issue's stub: one 503, then a 200 with one account (#10527). With the
	# switch off (FALSE) or invalid (maybe: off with a warning) the same stub
	# fails after one attempt.
	one_account = dict(_Stub.broker_body, accounts=[{"name": "ALPHA", "token": "tok-alpha\n"}])
	_Stub.broker_responses = [(503, {"error": "registry_unavailable"}), (200, one_account)]
	result, outputs = _run(env, CLAUDE_POOL_BROKER_RETRY_ENABLED=retry_flag, CLAUDE_POOL_OIDC_RETRY_SLEEPS="0 0")
	if retry_flag is None:
		assert (outputs["available"], outputs["reason"], outputs["accounts"]) == ("true", "selected", "1")
		assert len(_posts()) == 2
		assert "CLAUDE_POOL broker_retry attempt=2 code=503 error=registry_unavailable" in result.stdout
		assert (env["pool"] / "tokens" / "ALPHA").read_text(encoding="utf-8") == "tok-alpha"
		assert not (env["pool"] / "tokens" / "BETA").exists()
		rest = _without_masks(result.stdout + result.stderr)
		for secret in (REQUEST_TOKEN, JWT, "tok-alpha", "tok-beta"):
			assert secret not in rest
		return
	assert (outputs["available"], outputs["reason"]) == ("false", "broker_unavailable_503")
	assert len(_posts()) == 1
	assert "broker_retry" not in result.stdout
	assert "CLAUDE_POOL broker_unavailable code=503 error=registry_unavailable" in result.stdout
	if retry_flag == "maybe":
		assert "::warning::" in result.stderr and "CLAUDE_POOL_BROKER_RETRY_ENABLED" in result.stderr
		assert "maybe" not in result.stdout + result.stderr
	else:
		assert "::warning::" not in result.stderr


@pytest.mark.parametrize("transport", ["http_503", "refused_000"])
def test_broker_retry_gives_up_after_three_503(env: dict, transport: str) -> None:
	if transport == "http_503":
		_Stub.broker_status = 503
		_Stub.broker_body = {"error": "pool_empty"}
		result, outputs = _run(env, CLAUDE_POOL_OIDC_RETRY_SLEEPS="0 0")
		code, token = "503", "pool_empty"
		assert len(_posts()) == 3
	else:
		import socket

		# Keep the probe bound but not listening for the whole run: a connect is
		# refused (curl code 000) and no other process can take the port meanwhile.
		probe = socket.socket()
		probe.bind(("127.0.0.1", 0))
		try:
			port = probe.getsockname()[1]
			env["config"].write_text(json.dumps({"broker_url": f"http://127.0.0.1:{port}/v1/pool", "gate_utilization": 0.9}), encoding="utf-8")
			result, outputs = _run(env, CLAUDE_POOL_OIDC_RETRY_SLEEPS="0 0")
		finally:
			probe.close()
		code, token = "000", "unknown"
	assert (outputs["available"], outputs["reason"]) == ("false", f"broker_unavailable_{code}")
	assert f"CLAUDE_POOL broker_retry attempt=2 code={code} error={token}" in result.stdout
	assert f"CLAUDE_POOL broker_retry attempt=3 code={code} error={token}" in result.stdout
	assert "attempt=4" not in result.stdout
	assert f"CLAUDE_POOL broker_unavailable code={code} error={token}" in result.stdout
	assert not env["pool"].exists()


def test_pool_token_script_is_in_engine_fallback_heal_scope() -> None:
	spec = importlib.util.spec_from_file_location("workflow_failure_heal_scope_probe", REPO_ROOT / "scripts" / "workflow_failure_heal.py")
	module = importlib.util.module_from_spec(spec)
	assert spec.loader is not None
	spec.loader.exec_module(module)
	assert "scripts/claude_pool_token.sh" in module.ENGINE_FALLBACK_SCOPE_PATHS


def test_cli_missing(env: dict) -> None:
	path = ":".join(part for part in env["env"]["PATH"].split(":") if not (Path(part) / "claude").exists())
	_, outputs = _run(env, PATH=path)
	assert (outputs["available"], outputs["reason"]) == ("false", "cli_missing")
	assert not env["pool"].exists()


@pytest.mark.parametrize("bad", ["/", "/tmp", "relative/claude-pool", "/tmp/claude-pool/../x", "/home/user"])
def test_pool_dir_must_be_a_dedicated_directory(env: dict, bad: str) -> None:
	result, outputs = _run(env, CLAUDE_ENGINE_POOL_DIR=bad)
	assert (outputs["available"], outputs["reason"]) == ("false", "pool_dir_invalid")
	assert outputs["accounts"] == "0" and outputs["pool_dir"] == bad
	assert _Stub.seen == []


def test_pool_dir_cannot_escape_runner_temp_or_follow_symlink(env: dict) -> None:
	outside = env["tmp"] / "elsewhere" / "claude-pool"
	outside.mkdir(parents=True)
	(outside / "keep").write_text("kept", encoding="utf-8")
	_, outputs = _run(env, CLAUDE_ENGINE_POOL_DIR=str(outside))
	assert outputs["reason"] == "pool_dir_invalid"
	assert (outside / "keep").exists()
	env["pool"].symlink_to(outside, target_is_directory=True)
	_, outputs = _run(env)
	assert outputs["reason"] == "pool_dir_invalid"
	assert env["pool"].is_symlink() and (outside / "keep").exists()
	post = subprocess.run(["node", str(ACTION_DIR / "post.js")], capture_output=True, text=True, env=env["env"], check=False)
	assert "cleanup skipped reason=pool_dir_invalid" in post.stdout
	assert env["pool"].is_symlink() and (outside / "keep").exists()


def test_action_main_and_post(env: dict) -> None:
	values = dict(env["env"], INPUT_CONFIG_PATH=str(env["config"]), INPUT_PROBE="true")
	main = subprocess.run(["node", str(ACTION_DIR / "main.js")], capture_output=True, text=True, env=values, timeout=120, check=False)
	assert main.returncode == 0, main.stderr
	assert "CLAUDE_POOL available=true reason=selected accounts=2" in main.stdout
	assert (env["pool"] / "order").exists()
	post = subprocess.run(["node", str(ACTION_DIR / "post.js")], capture_output=True, text=True, env=values, timeout=60, check=False)
	assert post.returncode == 0
	assert "CLAUDE_POOL cleanup removed=true" in post.stdout
	assert not env["pool"].exists()


def test_action_post_cleans_pool_with_trailing_runner_temp_slash(env: dict) -> None:
	env["pool"].mkdir()
	(env["pool"] / "order").write_text("A\n", encoding="utf-8")
	post = subprocess.run(
		["node", str(ACTION_DIR / "post.js")],
		capture_output=True, text=True,
		env=dict(env["env"], RUNNER_TEMP=str(env["pool"].parent) + "/"), check=False,
	)
	assert post.returncode == 0
	assert "CLAUDE_POOL cleanup removed=true" in post.stdout
	assert not env["pool"].exists()


def test_action_post_refuses_a_dangerous_directory(env: dict, tmp_path: Path) -> None:
	keep = tmp_path / "keep"
	keep.mkdir()
	post = subprocess.run(
		["node", str(ACTION_DIR / "post.js")],
		capture_output=True, text=True, env=dict(env["env"], CLAUDE_ENGINE_POOL_DIR=str(keep)), timeout=60, check=False,
	)
	assert "cleanup skipped reason=pool_dir_invalid" in post.stdout
	assert keep.exists()


def test_action_package_json_pins_commonjs() -> None:
	assert json.loads((ACTION_DIR / "package.json").read_text(encoding="utf-8")) == {"type": "commonjs"}


def test_action_runs_as_commonjs_under_a_module_type_consumer(tmp_path: Path) -> None:
	"""A consumer root package.json with "type": "module" must not turn main.js / post.js into ES modules."""
	consumer = tmp_path / "consumer"
	action = consumer / ".codex-workflow-src" / ".github" / "actions" / "claude-pool-token"
	action.mkdir(parents=True)
	(consumer / "package.json").write_text(json.dumps({"type": "module"}), encoding="utf-8")
	for name in ("main.js", "post.js", "package.json"):
		shutil.copy2(ACTION_DIR / name, action / name)
	runner_temp = tmp_path / "runner-temp"
	runner_temp.mkdir()
	values = {
		"PATH": os.environ["PATH"],
		"HOME": str(tmp_path),
		"RUNNER_TEMP": str(runner_temp),
		"GITHUB_OUTPUT": str(tmp_path / "out"),
	}
	# scripts/claude_pool_token.sh is absent here, so main.js's own fallback must run.
	main = subprocess.run(["node", str(action / "main.js")], capture_output=True, text=True, env=values, timeout=60, check=False)
	assert main.returncode == 0, main.stderr
	assert "require is not defined" not in main.stderr
	assert "CLAUDE_POOL available=false reason=script_failed" in main.stdout
	pool = runner_temp / "claude-pool"
	pool.mkdir()
	(pool / "order").write_text("A\n", encoding="utf-8")
	post = subprocess.run(["node", str(action / "post.js")], capture_output=True, text=True, env=values, timeout=60, check=False)
	assert post.returncode == 0, post.stderr
	assert "require is not defined" not in post.stderr
	assert "CLAUDE_POOL cleanup removed=true" in post.stdout
	assert not pool.exists()
	# Negative control: without the marker the consumer's "type": "module" applies and the
	# CommonJS code fails (the ReferenceError text is Node's; match on ReferenceError if it changes).
	(action / "package.json").unlink()
	broken = subprocess.run(["node", str(action / "main.js")], capture_output=True, text=True, env=values, timeout=60, check=False)
	assert broken.returncode != 0
	assert "require is not defined" in broken.stderr


def test_action_metadata() -> None:
	text = (ACTION_DIR / "action.yml").read_text(encoding="utf-8")
	assert "using: node24" in text
	assert "post: post.js" in text and "post-if: always()" in text


def test_no_workflow_or_template_references_pool_secrets() -> None:
	pattern = re.compile(r"CLAUDE_POOL_TOKEN")
	offenders = []
	for base in (REPO_ROOT / ".github", REPO_ROOT / "workflow-templates"):
		for path in base.rglob("*"):
			if path.is_file() and path.suffix in (".yml", ".yaml", ".js", ".sh", ".py", ".json"):
				if pattern.search(path.read_text(encoding="utf-8", errors="replace")):
					offenders.append(str(path.relative_to(REPO_ROOT)))
	assert offenders == []


def test_broker_workflow_allowlist_matches_pool_action_users() -> None:
	"""The broker's exact workflow allowlist equals the workflows that fetch the pool (#6636)."""
	source = (REPO_ROOT / "tools" / "claude-pool-broker" / "src" / "index.ts").read_text(encoding="utf-8")
	match = re.search(r"ALLOWED_WORKFLOW_FILES[^=]*=\s*Object\.freeze\(\[(.*?)\]\)", source, re.S)
	assert match, "ALLOWED_WORKFLOW_FILES not found in the broker source"
	allowed = set(re.findall(r'"([^"]+)"', match.group(1)))
	users = {
		path.name
		for path in (REPO_ROOT / ".github" / "workflows").glob("*.yml")
		if ".github/actions/claude-pool-token" in path.read_text(encoding="utf-8", errors="replace")
	}
	assert allowed == users
