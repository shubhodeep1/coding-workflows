#!/usr/bin/env python3
# ci-delta-weight: 30
"""scripts/gh_app_read_token.sh (issue #12455, Refs #12405).

A threaded stub HTTP server on loopback plays the Actions OIDC endpoint and
the claude-pool-broker route POST /v1/github-read-token. Checks the off
switch, the quiet skips, that every broker failure exits 0 with one log line,
the 0700/0600 folder contract, masking (also under `bash -x`), the refresh
throttle and lock (one request for parallel callers), the two-request cap,
the broker URL allow-check and cleanup.
"""

from __future__ import annotations

import http.server
import json
import os
import shutil
import stat
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "gh_app_read_token.sh"
REQUEST_TOKEN = "runner-request-token-gh-app-read-456"
JWT = "eyJhbGciOiJSUzI1NiJ9.eyJyZXBvc2l0b3J5IjoiZ2hyZWFkIn0.c2lnbmF0dXJlZ2hyZWFk"
AUDIENCE = "coding-workflows-github-read"
PROD_URL = "https://claude-pool-broker.shubhodeep.workers.dev/v1/pool"

# Stand-in for curl, installed only when the test host has none (the pre-push
# gate image has no curl). It handles just the flags the helper passes:
# -sS -o FILE -w '%{http_code}' --max-time N --connect-timeout N -X METHOD
# -H VALUE|@FILE --data BODY URL. Any HTTP status exits 0; no response
# (timeout included) prints 000 and exits 28.
FAKE_CURL = r'''#!/usr/bin/env python3
import sys, urllib.error, urllib.request
args, out, fmt, method, timeout, headers, url, data = sys.argv[1:], None, "", "GET", 30.0, [], None, None
i = 0
while i < len(args):
	arg = args[i]
	if arg in ("-o", "-w", "--max-time", "--connect-timeout", "-X", "-H", "--data"):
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
		elif arg == "--data":
			data = value.encode()
		elif arg == "--connect-timeout":
			pass
		elif value.startswith("@"):
			headers.extend(line for line in open(value[1:], encoding="utf-8").read().splitlines() if line.strip())
		else:
			headers.append(value)
	elif not arg.startswith("-"):
		url = arg
	i += 1
request = urllib.request.Request(url, method=method, data=data if data is not None else (b"" if method == "POST" else None))
for header in headers:
	key, _, value = header.partition(":")
	request.add_header(key.strip(), value.strip())
code, body, rc = 0, None, 28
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


def _iso(seconds_from_now: int) -> str:
	return (datetime.now(timezone.utc) + timedelta(seconds=seconds_from_now)).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Stub(http.server.BaseHTTPRequestHandler):
	protocol_version = "HTTP/1.0"
	lock = threading.Lock()
	seen: list[dict] = []
	broker_status = 200
	broker_raw: bytes | None = None
	broker_delay = 0.0
	expires_in = 3600
	grants = 0

	def log_message(self, *_args):
		pass

	def _send(self, status: int, payload: bytes) -> None:
		try:
			self.send_response(status)
			self.send_header("Content-Type", "application/json")
			self.send_header("Content-Length", str(len(payload)))
			self.end_headers()
			self.wfile.write(payload)
		except OSError:
			pass

	def do_GET(self):
		with _Stub.lock:
			_Stub.seen.append({"method": "GET", "path": self.path, "auth": self.headers.get("Authorization")})
		if self.path.startswith("/oidc?") and f"audience={AUDIENCE}" in self.path and self.headers.get("Authorization") == f"bearer {REQUEST_TOKEN}":
			self._send(200, json.dumps({"value": JWT}).encode())
		else:
			self._send(401, b"{}")

	def do_POST(self):
		length = int(self.headers.get("Content-Length") or 0)
		body = self.rfile.read(length).decode() if length else ""
		with _Stub.lock:
			_Stub.seen.append({"method": "POST", "path": self.path, "auth": self.headers.get("Authorization"), "body": body})
		if _Stub.broker_delay:
			time.sleep(_Stub.broker_delay)
		if self.path != "/v1/github-read-token" or self.headers.get("Authorization") != f"Bearer {JWT}":
			self._send(403, b'{"error":"missing_token"}')
			return
		if _Stub.broker_raw is not None:
			self._send(_Stub.broker_status, _Stub.broker_raw)
			return
		with _Stub.lock:
			_Stub.grants += 1
			number = _Stub.grants
		payload = {"token": f"ghs_appReadToken{number}x", "expires_at": _iso(_Stub.expires_in), "repositories": ["coding-workflows"]}
		self._send(200, json.dumps(payload).encode())


def broker_posts() -> list[dict]:
	return [entry for entry in _Stub.seen if entry["method"] == "POST"]


def oidc_gets() -> list[dict]:
	return [entry for entry in _Stub.seen if entry["method"] == "GET"]


@pytest.fixture()
def env(tmp_path: Path):
	server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
	server.daemon_threads = True
	thread = threading.Thread(target=server.serve_forever, daemon=True)
	thread.start()
	port = server.server_address[1]
	_Stub.seen = []
	_Stub.broker_status = 200
	_Stub.broker_raw = None
	_Stub.broker_delay = 0.0
	_Stub.expires_in = 3600
	_Stub.grants = 0
	config = tmp_path / "claude_engine.json"
	config.write_text(json.dumps({"broker_url": f"http://127.0.0.1:{port}/v1/pool"}), encoding="utf-8")
	curl_bin = tmp_path / "curl-bin"
	curl_bin.mkdir()
	if shutil.which("curl") is None:
		fake_curl = curl_bin / "curl"
		fake_curl.write_text(FAKE_CURL, encoding="utf-8")
		fake_curl.chmod(fake_curl.stat().st_mode | stat.S_IXUSR)
	runner_temp = tmp_path / "rt"
	runner_temp.mkdir()
	github_env = tmp_path / "github_env"
	github_env.write_text("", encoding="utf-8")
	values = {
		key: value
		for key, value in os.environ.items()
		if not key.startswith(("CLAUDE_", "ACTIONS_ID_TOKEN", "GH_APP_READ", "GITHUB_ENV"))
		and key not in ("GITHUB_ACTIONS", "BASH_ENV", "ENV", "SHELLOPTS")
		and key.lower() not in ("http_proxy", "https_proxy", "all_proxy")
	}
	values.update(
		{
			"PATH": f"{os.environ['PATH']}:{curl_bin}",
			"GITHUB_ACTIONS": "false",
			"GH_APP_READ_ENABLED": "true",
			"RUNNER_TEMP": str(runner_temp),
			"GITHUB_ENV": str(github_env),
			"CLAUDE_ENGINE_CONFIG": str(config),
			"ACTIONS_ID_TOKEN_REQUEST_URL": f"http://127.0.0.1:{port}/oidc?api-version=2.0",
			"ACTIONS_ID_TOKEN_REQUEST_TOKEN": REQUEST_TOKEN,
			"NO_PROXY": "127.0.0.1,localhost",
			"no_proxy": "127.0.0.1,localhost",
			"PYTHONDONTWRITEBYTECODE": "1",
		}
	)
	yield {"env": values, "tmp": tmp_path, "dir": runner_temp / "gh-app-read", "config": config, "github_env": github_env, "port": port}
	server.shutdown()
	server.server_close()


def _env(env: dict, extra: dict) -> dict:
	values = dict(env["env"], **extra)
	for key in [k for k, v in values.items() if v is None]:
		values.pop(key)
	return values


def run(env: dict, *args: str, xtrace: bool = False, **extra) -> subprocess.CompletedProcess:
	command = ["bash", "-x", str(SCRIPT), *args] if xtrace else ["bash", str(SCRIPT), *args]
	result = subprocess.run(command, capture_output=True, text=True, env=_env(env, extra), timeout=60, check=False)
	assert result.returncode == 0, result
	return result


def log_lines(result: subprocess.CompletedProcess) -> list[str]:
	return [line for line in result.stdout.splitlines() if line.startswith("GH_APP_READ_TOKEN ")]


def only_line(result: subprocess.CompletedProcess) -> str:
	lines = log_lines(result)
	assert len(lines) == 1, result.stdout
	return lines[0]


def mode(path: Path) -> int:
	return stat.S_IMODE(os.lstat(path).st_mode)


@pytest.mark.parametrize("switch", [None, "false", "no"])
def test_switch_off_is_a_noop(env, switch):
	result = run(env, "fetch", GH_APP_READ_ENABLED=switch)
	assert only_line(result) == "GH_APP_READ_TOKEN op=fetch outcome=skipped reason=disabled"
	assert _Stub.seen == []
	assert not env["dir"].exists()
	assert env["github_env"].read_text(encoding="utf-8") == ""


def test_switch_off_refresh_is_silent(env):
	result = run(env, "refresh", GH_APP_READ_ENABLED="false")
	assert result.stdout == ""
	assert _Stub.seen == []


def test_missing_oidc_env_skips_quietly(env):
	result = run(env, "fetch", ACTIONS_ID_TOKEN_REQUEST_URL=None, ACTIONS_ID_TOKEN_REQUEST_TOKEN=None)
	assert only_line(result) == "GH_APP_READ_TOKEN op=fetch outcome=skipped reason=oidc_unavailable"
	assert _Stub.seen == []
	assert not env["dir"].exists()


@pytest.mark.parametrize(
	("status", "raw", "delay", "outcome", "reason"),
	[
		(503, b'{"error":"github_read_not_configured"}', 0.0, "error", "github_read_not_configured"),
		(403, b'{"error":"fleet_not_allowed"}', 0.0, "refused", "fleet_not_allowed"),
		(502, b"<html>bad gateway</html>", 0.0, "error", "broker_unavailable_502"),
		(404, b"not json", 0.0, "refused", "http_404"),
		(200, b"this is { not json", 0.0, "error", "broker_response_invalid"),
		(200, b'{"token":"ghs_noExpiry"}', 0.0, "error", "broker_response_invalid"),
		(200, b'{"token":"ghs_x","expires_at":"tomorrow"}', 0.0, "error", "broker_response_invalid"),
		(200, b'{"token":"ghs a b","expires_at":"2099-01-01T00:00:00Z"}', 0.0, "error", "broker_response_invalid"),
		(200, b'{"token":"","expires_at":"2099-01-01T00:00:00Z"}', 0.0, "error", "broker_response_invalid"),
		(200, b'["token"]', 0.0, "error", "broker_response_invalid"),
		(200, b'{"token":"ghs_slow","expires_at":"2099-01-01T00:00:00Z"}', 3.0, "error", "broker_unreachable"),
	],
)
def test_broker_failures_exit_zero_without_token(env, status, raw, delay, outcome, reason):
	_Stub.broker_status = status
	_Stub.broker_raw = raw
	_Stub.broker_delay = delay
	started = time.monotonic()
	result = run(env, "fetch", GH_APP_READ_BROKER_TIMEOUT_SECS="1")
	assert only_line(result) == f"GH_APP_READ_TOKEN op=fetch outcome={outcome} reason={reason}"
	assert len(broker_posts()) == 1
	assert len(oidc_gets()) == 1
	assert not (env["dir"] / "token").exists()
	assert not (env["dir"] / "work").exists()
	if delay:
		assert time.monotonic() - started < 2.9
	assert "ghs_" not in "\n".join(log_lines(result)) + result.stderr


def test_unreachable_broker(env):
	env["config"].write_text(json.dumps({"broker_url": "http://127.0.0.1:1/v1/pool"}), encoding="utf-8")
	result = run(env, "fetch")
	assert only_line(result) == "GH_APP_READ_TOKEN op=fetch outcome=error reason=broker_unreachable"


def test_grant_writes_folder_contract(env):
	result = run(env, "fetch")
	assert only_line(result) == "GH_APP_READ_TOKEN op=fetch outcome=granted reason=ok"
	folder = env["dir"]
	assert mode(folder) == 0o700
	for name in ("token", "expires_at", "expires_epoch", "scope", "last_attempt", "broker_requests"):
		assert mode(folder / name) == 0o600, name
	assert not (folder / "work").exists()
	assert (folder / "token").read_text(encoding="utf-8") == "ghs_appReadToken1x"
	assert (folder / "scope").read_text(encoding="utf-8") == "own"
	assert (folder / "broker_requests").read_text(encoding="utf-8") == "1"
	# The refresh in gh_read falls back to this path when no helper sits next
	# to the sourced gh_helpers.sh.
	assert mode(folder / "helper_path") == 0o600
	assert (folder / "helper_path").read_text(encoding="utf-8") == str(SCRIPT)
	expires_at = (folder / "expires_at").read_text(encoding="utf-8")
	epoch = int((folder / "expires_epoch").read_text(encoding="utf-8"))
	assert epoch == int(datetime.strptime(expires_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
	assert env["github_env"].read_text(encoding="utf-8") == f"GH_APP_READ_TOKEN_DIR={folder}\n"
	posts = broker_posts()
	assert len(posts) == 1
	assert json.loads(posts[0]["body"]) == {"scope": "own"}
	assert posts[0]["auth"] == f"Bearer {JWT}"


def test_fleet_scope_is_sent(env):
	result = run(env, "fetch", "--scope", "fleet")
	assert only_line(result).endswith("outcome=granted reason=ok")
	assert json.loads(broker_posts()[0]["body"]) == {"scope": "fleet"}
	assert (env["dir"] / "scope").read_text(encoding="utf-8") == "fleet"


@pytest.mark.parametrize("scope", ["all", "", "own;rm"])
def test_invalid_scope_makes_no_request(env, scope):
	result = run(env, "fetch", "--scope", scope)
	assert only_line(result) == "GH_APP_READ_TOKEN op=fetch outcome=error reason=scope_invalid"
	assert _Stub.seen == []


@pytest.mark.parametrize("xtrace", [False, True])
def test_token_masked_and_never_logged(env, xtrace):
	result = run(env, "fetch", xtrace=xtrace)
	token = "ghs_appReadToken1x"
	lines = result.stdout.splitlines()
	mentions = [index for index, line in enumerate(lines) if token in line]
	assert mentions and lines[mentions[0]] == f"::add-mask::{token}"
	assert f"::add-mask::{JWT}" in lines
	rest = "\n".join(line for line in lines if not line.startswith("::add-mask::")) + result.stderr
	for secret in (token, JWT, REQUEST_TOKEN):
		assert secret not in rest
	if xtrace:
		assert "+ " not in result.stderr


def test_request_token_and_jwt_never_in_argv(env):
	text = SCRIPT.read_text(encoding="utf-8")
	assert "-H @\"${gh_app_read_work}/oidc-request-headers\"" in text
	assert "-H @\"${gh_app_read_work}/broker-request-headers\"" in text
	assert text.splitlines()[1] == "{ set +x; } 2>/dev/null"


def test_symlinked_folder_is_refused(env):
	target = env["tmp"] / "elsewhere"
	target.mkdir()
	env["dir"].symlink_to(target)
	result = run(env, "fetch")
	assert only_line(result) == "GH_APP_READ_TOKEN op=fetch outcome=error reason=dir_invalid"
	assert _Stub.seen == []
	assert list(target.iterdir()) == []


@pytest.mark.parametrize("name", ["outside", "dotdot"])
def test_folder_outside_runner_temp_is_refused(env, name):
	path = str(env["tmp"] / "outside") if name == "outside" else f"{env['env']['RUNNER_TEMP']}/../escape"
	result = run(env, "fetch", GH_APP_READ_TOKEN_DIR=path)
	assert only_line(result) == "GH_APP_READ_TOKEN op=fetch outcome=error reason=dir_invalid"
	assert not Path(path).exists()


def test_broker_url_allow_check(env):
	# scripts/claude_engine.py already drops a broker_url outside its URL_RE
	# (as tests/test_claude_pool_token.py shows), so a hostile URL reads as
	# "not configured"; the helper's own regex is the second layer. Either
	# way no OIDC or broker request is made.
	env["config"].write_text(json.dumps({"broker_url": "https://evil.example.com/v1/pool"}), encoding="utf-8")
	result = run(env, "fetch")
	assert only_line(result) in (
		"GH_APP_READ_TOKEN op=fetch outcome=error reason=broker_url_invalid",
		"GH_APP_READ_TOKEN op=fetch outcome=skipped reason=broker_not_configured",
	)
	assert _Stub.seen == []
	assert not (env["dir"] / "token").exists()


def test_localhost_broker_refused_in_actions(env):
	result = run(env, "fetch", GITHUB_ACTIONS="true")
	assert only_line(result) == "GH_APP_READ_TOKEN op=fetch outcome=error reason=broker_url_invalid"
	assert _Stub.seen == []


def test_config_errors(env):
	result = run(env, "fetch", CLAUDE_ENGINE_CONFIG=str(env["tmp"] / "missing.json"))
	assert only_line(result) == "GH_APP_READ_TOKEN op=fetch outcome=error reason=config_missing"
	env["config"].write_text(json.dumps({"broker_url": ""}), encoding="utf-8")
	result = run(env, "fetch")
	assert only_line(result) == "GH_APP_READ_TOKEN op=fetch outcome=skipped reason=broker_not_configured"
	assert _Stub.seen == []


def test_unknown_subcommand_exits_zero(env):
	result = run(env, "bogus")
	assert only_line(result) == "GH_APP_READ_TOKEN op=unknown outcome=error reason=usage"


def _age_throttle(env: dict) -> None:
	(env["dir"] / "last_attempt").write_text(str(int(time.time()) - 600), encoding="utf-8")


def test_refresh_skips_fresh_token(env):
	run(env, "fetch")
	_age_throttle(env)
	result = run(env, "refresh")
	assert result.stdout == ""
	assert len(broker_posts()) == 1


def test_refresh_without_folder_is_silent(env):
	result = run(env, "refresh")
	assert result.stdout == ""
	assert _Stub.seen == []


def test_refresh_near_expiry_fetches_once_then_caps(env):
	_Stub.expires_in = 120
	run(env, "fetch")
	assert (env["dir"] / "token").read_text(encoding="utf-8") == "ghs_appReadToken1x"
	# Throttled: the fetch just stamped last_attempt.
	result = run(env, "refresh")
	assert result.stdout == ""
	assert len(broker_posts()) == 1
	_age_throttle(env)
	result = run(env, "refresh")
	assert only_line(result) == "GH_APP_READ_TOKEN op=refresh outcome=granted reason=ok"
	assert len(broker_posts()) == 2
	assert (env["dir"] / "token").read_text(encoding="utf-8") == "ghs_appReadToken2x"
	assert (env["dir"] / "broker_requests").read_text(encoding="utf-8") == "2"
	# At the cap refresh is a silent no-op, on every later call too, so a
	# per-read caller does not repeat the lock, route lookup and log line.
	for _ in range(2):
		_age_throttle(env)
		result = run(env, "refresh")
		assert result.stdout == ""
	assert len(broker_posts()) == 2
	# A still-valid token survives at the cap.
	assert (env["dir"] / "token").exists()


def test_failed_refresh_drops_expired_token(env):
	_Stub.expires_in = 120
	run(env, "fetch")
	(env["dir"] / "expires_epoch").write_text(str(int(time.time()) - 5), encoding="utf-8")
	_age_throttle(env)
	_Stub.broker_status = 503
	_Stub.broker_raw = b'{"error":"github_read_unavailable"}'
	result = run(env, "refresh")
	assert only_line(result) == "GH_APP_READ_TOKEN op=refresh outcome=error reason=github_read_unavailable"
	assert not (env["dir"] / "token").exists()


def test_cap_refusal_drops_expired_token(env):
	_Stub.expires_in = 120
	run(env, "fetch")
	(env["dir"] / "broker_requests").write_text("2", encoding="utf-8")
	(env["dir"] / "expires_epoch").write_text(str(int(time.time()) - 5), encoding="utf-8")
	_age_throttle(env)
	result = run(env, "refresh")
	assert result.stdout == ""
	assert len(broker_posts()) == 1
	assert not (env["dir"] / "token").exists()
	# A second call at the cap stays silent too.
	result = run(env, "refresh")
	assert result.stdout == ""
	assert len(broker_posts()) == 1


def test_oidc_failure_does_not_count_as_broker_request(env):
	result = run(env, "fetch", ACTIONS_ID_TOKEN_REQUEST_TOKEN="wrong-request-token")
	assert only_line(result) == "GH_APP_READ_TOKEN op=fetch outcome=error reason=oidc_request_failed_401"
	assert broker_posts() == []
	assert not (env["dir"] / "broker_requests").exists()


def test_parallel_refresh_fetches_once(env):
	_Stub.expires_in = 120
	run(env, "fetch")
	_age_throttle(env)
	_Stub.broker_delay = 1.0
	values = _env(env, {})
	procs = [
		subprocess.Popen(["bash", str(SCRIPT), "refresh"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=values)
		for _ in range(5)
	]
	outputs = [proc.communicate(timeout=60) for proc in procs]
	assert all(proc.returncode == 0 for proc in procs)
	assert len(broker_posts()) == 2
	granted = [out for out, _err in outputs if "outcome=granted" in out]
	assert len(granted) == 1


def test_cleanup_removes_everything_and_is_idempotent(env):
	run(env, "fetch")
	assert env["dir"].is_dir()
	result = run(env, "cleanup")
	assert only_line(result) == "GH_APP_READ_TOKEN op=cleanup outcome=removed reason=ok"
	assert not env["dir"].exists()
	result = run(env, "cleanup")
	assert only_line(result) == "GH_APP_READ_TOKEN op=cleanup outcome=skipped reason=absent"


def test_cleanup_symlink_removes_only_the_link(env):
	target = env["tmp"] / "keep"
	target.mkdir()
	(target / "file").write_text("x", encoding="utf-8")
	env["dir"].symlink_to(target)
	result = run(env, "cleanup")
	assert only_line(result) == "GH_APP_READ_TOKEN op=cleanup outcome=removed reason=ok"
	assert not os.path.lexists(env["dir"])
	assert (target / "file").exists()


def test_cleanup_refuses_path_outside_runner_temp(env):
	outside = env["tmp"] / "outside"
	outside.mkdir()
	result = run(env, "cleanup", GH_APP_READ_TOKEN_DIR=str(outside))
	assert only_line(result) == "GH_APP_READ_TOKEN op=cleanup outcome=skipped reason=dir_invalid"
	assert outside.exists()


def test_script_is_executable():
	assert os.access(SCRIPT, os.X_OK)
