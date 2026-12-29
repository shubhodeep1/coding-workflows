#!/usr/bin/env python3
"""GitHub App, DigitalOcean, Telegram and HTTP plumbing of the runner scaler, plus a process smoke test."""

from __future__ import annotations

import http.client
import io
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

from runner_scaler_fakes import SCALER_ROOT, Clock
from runner_scaler import alerts as scaler_alerts
from runner_scaler.alerts import Alerter, relay_post
from runner_scaler.api import ApiError, RateLimited, request_json
from runner_scaler.do_client import DigitalOcean
from runner_scaler.github_app import GitHubApp


class Recorder:
	def __init__(self, responses: dict[tuple[str, str], object]):
		self.responses = responses
		self.calls: list[tuple[str, str, dict, object]] = []

	def __call__(self, method: str, url: str, *, headers: dict, body: object = None) -> object:
		self.calls.append((method, url, headers, body))
		for (want_method, fragment), response in self.responses.items():
			if method == want_method and fragment in url:
				if isinstance(response, Exception):
					raise response
				return response
		raise AssertionError(f"unexpected call {method} {url}")


def _app(recorder: Recorder, clock: Clock) -> GitHubApp:
	return GitHubApp(app_id="123", private_key="key", clock=clock, request=recorder, jwt_encode=lambda payload, key: f"jwt-{payload['iss']}-{payload['exp'] - payload['iat']}")


def test_installation_token_is_minted_once_and_reused_until_near_expiry() -> None:
	clock = Clock()
	recorder = Recorder({
		("GET", "/repos/o/r/installation"): {"id": 77},
		("POST", "/app/installations/77/access_tokens"): {"token": "inst-token"},
		("GET", "/repos/o/r/actions/runners"): {"runners": [{"name": "do-runner-r-1", "status": "online"}]},
	})
	app = _app(recorder, clock)
	assert app.list_runners("o/r")[0]["name"] == "do-runner-r-1"
	app.list_runners("o/r")
	assert [call[0] + " " + call[1].split("?")[0] for call in recorder.calls] == [
		"GET https://api.github.com/repos/o/r/installation",
		"POST https://api.github.com/app/installations/77/access_tokens",
		"GET https://api.github.com/repos/o/r/actions/runners",
		"GET https://api.github.com/repos/o/r/actions/runners",
	]
	assert recorder.calls[0][2]["Authorization"] == "Bearer jwt-123-600"
	assert recorder.calls[2][2]["Authorization"] == "Bearer inst-token"
	clock.advance(3600)
	app.list_runners("o/r")
	assert sum(1 for call in recorder.calls if "access_tokens" in call[1]) == 2


def test_jit_config_rerun_annotations_and_jobs_requests() -> None:
	clock = Clock()
	recorder = Recorder({
		("GET", "/installation"): {"id": 1},
		("POST", "/access_tokens"): {"token": "t"},
		("POST", "/actions/runners/generate-jitconfig"): {"runner": {"id": 9}, "encoded_jit_config": "abc"},
		("POST", "/actions/jobs/5/rerun"): None,
		("GET", "/check-runs/5/annotations"): [{"message": "m"}],
		("GET", "/actions/runs/4/jobs"): {"jobs": [{"id": 5}]},
		("GET", "/actions/runs?"): {"workflow_runs": [{"id": 4}]},
	})
	app = _app(recorder, clock)
	assert app.generate_jit_config("o/r", name="do-runner-r-1", label="do-runner") == (9, "abc")
	jit_call = next(call for call in recorder.calls if "generate-jitconfig" in call[1])
	assert jit_call[3] == {"name": "do-runner-r-1", "runner_group_id": 1, "labels": ["do-runner"], "work_folder": "_work"}
	app.rerun_job("o/r", 5)
	assert app.job_annotations("o/r", 5) == [{"message": "m"}]
	assert app.list_run_jobs("o/r", 4) == [{"id": 5}]
	assert app.list_runs("o/r", status="queued", per_page=20) == [{"id": 4}]
	runs_call = next(call for call in recorder.calls if "/actions/runs?" in call[1])
	assert "status=queued" in runs_call[1] and "per_page=20" in runs_call[1]


def test_ci_run_read_pull_read_cancel_and_failed_jobs_rerun_requests() -> None:
	"""Issue #11421: one request each."""
	clock = Clock()
	recorder = Recorder({
		("GET", "/installation"): {"id": 1},
		("POST", "/access_tokens"): {"token": "t"},
		("GET", "/actions/runs/77"): {"id": 77},
		("GET", "/pulls/12"): {"number": 12},
		("POST", "/actions/runs/77/cancel"): None,
		("POST", "/actions/runs/77/force-cancel"): None,
		("POST", "/actions/workflows/ci.yml/dispatches"): None,
		("POST", "/actions/runs/77/rerun-failed-jobs"): None,
		("GET", "/actions/workflows/ci.yml/runs?"): {"workflow_runs": [{"id": 77}]},
	})
	app = _app(recorder, clock)
	before = len(recorder.calls)
	assert app.get_run("o/r", 77) == {"id": 77}
	assert app.get_pull("o/r", 12) == {"number": 12}
	app.cancel_run("o/r", 77)
	app.rerun_failed_jobs("o/r", 77)
	app.force_cancel_run("o/r", 77)
	app.dispatch_workflow("o/r", "ci.yml", ref="b", inputs={"pr_number": "1"})
	assert app.list_runs("o/r", status="queued", per_page=20, workflow="ci.yml") == [{"id": 77}]
	calls = [(call[0], call[1].split("?", 1)[0].rsplit("/repos/o/r/", 1)[-1]) for call in recorder.calls[before:] if "/repos/o/r/" in call[1] and not call[1].endswith("/installation")]
	assert calls == [
		("GET", "actions/runs/77"), ("GET", "pulls/12"), ("POST", "actions/runs/77/cancel"),
		("POST", "actions/runs/77/rerun-failed-jobs"), ("POST", "actions/runs/77/force-cancel"),
		("POST", "actions/workflows/ci.yml/dispatches"), ("GET", "actions/workflows/ci.yml/runs"),
	]
	assert app.latest_push_run_id("o/r", "ci.yml", "orchestrator/project-7") == 77
	query = recorder.calls[-1][1].split("?", 1)[1]
	assert "event=push" in query and "per_page=1" in query and "branch=orchestrator%2Fproject-7" in query
	with pytest.raises(ValueError):
		app.latest_push_run_id("o/r", "../x", "b")
	with pytest.raises(ValueError):
		app.list_runs("o/r", status="queued", per_page=20, workflow="../x")
	with pytest.raises(ValueError):
		app.dispatch_workflow("o/r", "../x", ref="b", inputs={})


def test_unauthorized_response_drops_the_cached_token() -> None:
	clock = Clock()
	recorder = Recorder({("GET", "/installation"): {"id": 1}, ("POST", "/access_tokens"): {"token": "t"}, ("GET", "/actions/runners"): ApiError(401, "bad credentials")})
	app = _app(recorder, clock)
	with pytest.raises(ApiError):
		app.list_runners("o/r")
	assert not app._tokens


def test_installation_tokens_are_kept_per_owner() -> None:
	clock = Clock()
	recorder = Recorder({
		("GET", "/repos/a/r/installation"): {"id": 1},
		("GET", "/repos/b/r/installation"): {"id": 2},
		("POST", "/app/installations/1/access_tokens"): {"token": "token-a"},
		("POST", "/app/installations/2/access_tokens"): {"token": "token-b"},
		("GET", "/actions/runners"): {"runners": []},
	})
	app = _app(recorder, clock)
	app.list_runners("a/r")
	app.list_runners("b/r")
	app.list_runners("a/r")
	auth = [call[2]["Authorization"] for call in recorder.calls if "/actions/runners" in call[1]]
	assert auth == ["Bearer token-a", "Bearer token-b", "Bearer token-a"]
	assert sum(1 for call in recorder.calls if "access_tokens" in call[1]) == 2


def test_digitalocean_requests() -> None:
	recorder = Recorder({("POST", "/v2/droplets"): {"droplet": {"id": 3}}, ("GET", "/v2/droplets?tag_name=gh-runner"): {"droplets": [{"id": 3}]}, ("DELETE", "/v2/droplets/3"): None})
	do = DigitalOcean(token="do-token", request=recorder)
	assert do.create_droplet(name="n", region="nyc3", size="s", image="i", tags=["gh-runner"], user_data="#!", vpc_uuid="v-1")["id"] == 3
	body = recorder.calls[0][3]
	assert body["user_data"] == "#!" and body["tags"] == ["gh-runner"] and body["monitoring"] is False and body["vpc_uuid"] == "v-1"
	assert "ssh_keys" not in body
	assert body["image"] == "i"
	do.create_droplet(name="n", region="nyc3", size="s", image="187654321", tags=["gh-runner"], user_data="#!", vpc_uuid="v-1")
	assert recorder.calls[-1][3]["image"] == 187654321  # a snapshot id goes as a number
	recorder.calls.pop()
	do.create_droplet(name="n", region="nyc3", size="s", image="i", tags=["gh-runner"], user_data="#!", vpc_uuid="v-1", ssh_keys=("123", "3b:16:bf:e4:8b:00:8b:b8:59:8c:a9:d3:f0:19:45:fa"))
	assert recorder.calls[-1][3]["ssh_keys"] == [123, "3b:16:bf:e4:8b:00:8b:b8:59:8c:a9:d3:f0:19:45:fa"]
	recorder.calls.pop()
	with pytest.raises(ValueError):
		do.create_droplet(name="n", region="nyc3", size="s", image="i", tags=["gh-runner"], user_data="#!", vpc_uuid="")
	assert recorder.calls[0][2] == {"Authorization": "Bearer do-token"}
	assert do.list_droplets(tag="gh-runner") == [{"id": 3}]
	do.delete_droplet(3)


def test_alerts_are_deduplicated_and_never_log_the_bot_token() -> None:
	clock = Clock()
	lines: list[tuple[str, dict]] = []
	sent: list[tuple[str, object]] = []
	alerter = Alerter(bot_token="SECRET-BOT", chat_id="42", cooldown_seconds=3600, clock=clock, request=lambda method, url, *, headers, body: sent.append((url, body)), log=lambda outcome, **fields: lines.append((outcome, fields)), relay_url="off")
	assert alerter.alert("breaker_open", "x")
	assert not alerter.alert("breaker_open", "x")
	clock.advance(3601)
	assert alerter.alert("breaker_open", "x")
	assert len(sent) == 2 and sent[0][1]["chat_id"] == "42"
	assert "SECRET-BOT" not in json.dumps(lines)
	failing = Alerter(bot_token="SECRET-BOT", chat_id="42", cooldown_seconds=1, clock=clock, request=lambda *a, **k: (_ for _ in ()).throw(ApiError(500, "x")), log=lambda outcome, **fields: lines.append((outcome, fields)), relay_url="off")
	failing.alert("k", "x")
	assert lines[-1] == ("alert_not_sent", {"key": "k", "reason": "telegram_error", "status": 500})


def _relay_alerter(clock: Clock, relay_result, *, relay_url: str | None = "https://relay.test/"):
	lines: list[tuple[str, dict]] = []
	sent: list[tuple[str, object]] = []
	relayed: list[tuple[str, object, dict]] = []

	def relay(url, body, headers):
		relayed.append((url, body, headers))
		return relay_result

	alerter = Alerter(bot_token="SECRET-BOT", chat_id="42", cooldown_seconds=1, clock=clock, request=lambda method, url, *, headers, body: sent.append((url, body)), log=lambda outcome, **fields: lines.append((outcome, fields)), relay_url=relay_url, relay=relay)
	return alerter, lines, sent, relayed


def test_alert_relay_final_success_skips_the_direct_send(monkeypatch: pytest.MonkeyPatch) -> None:
	for name in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"):
		monkeypatch.delenv(name, raising=False)
	alerter, lines, sent, relayed = _relay_alerter(Clock(), 200)
	assert alerter.alert("k", "x")
	assert sent == []
	url, body, headers = relayed[0]
	assert url == "https://relay.test/botSECRET-BOT/sendMessage"
	assert body == {"chat_id": "42", "text": "Runner scaler: x", "disable_web_page_preview": True}
	assert headers == {"X-Alert-Source": "shubhodeep1/coding-workflows/runner-scaler", "X-Alert-Level": "CRITICAL"}
	assert "SECRET-BOT" not in json.dumps(lines)


@pytest.mark.parametrize("missing", [None, "GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"])
def test_alert_relay_run_url_header_only_when_all_three_are_set(monkeypatch: pytest.MonkeyPatch, missing: str | None) -> None:
	monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
	monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
	monkeypatch.setenv("GITHUB_RUN_ID", "9")
	if missing:
		monkeypatch.setenv(missing, "")
	alerter, lines, sent, relayed = _relay_alerter(Clock(), 200)
	assert alerter.alert("k", "x")
	headers = relayed[0][2]
	if missing:
		assert "X-Alert-Run-Url" not in headers
	else:
		assert headers["X-Alert-Run-Url"] == "https://github.com/o/r/actions/runs/9"
	assert headers["X-Alert-Source"] == "shubhodeep1/coding-workflows/runner-scaler"


def test_relay_post_closes_http_error_response() -> None:
	for headers, want in (({"X-Alert-Relay": "1"}, 400), ({}, None)):
		err = _http_error(400, b"{}", headers)
		assert relay_post("https://r", {}, {}, opener=_raise(err)) == want
		assert err.fp is None or err.fp.closed


def test_alert_relay_final_telegram_error_is_not_resent() -> None:
	alerter, lines, sent, relayed = _relay_alerter(Clock(), 400)
	assert alerter.alert("k", "x")
	assert sent == [] and len(relayed) == 1
	assert lines[-1] == ("alert_not_sent", {"key": "k", "reason": "telegram_error", "status": 400})


def test_alert_relay_absent_falls_back_to_telegram() -> None:
	alerter, lines, sent, relayed = _relay_alerter(Clock(), None)
	assert alerter.alert("k", "x")
	assert len(relayed) == 1 and len(sent) == 1
	assert sent[0][0] == "https://api.telegram.org/botSECRET-BOT/sendMessage"


@pytest.mark.parametrize("relay_url", ["off", "http://relay.test", ""])
def test_alert_relay_off_or_non_https_sends_direct(relay_url: str) -> None:
	alerter, lines, sent, relayed = _relay_alerter(Clock(), 200, relay_url=relay_url)
	assert alerter.alert("k", "x")
	assert relayed == [] and len(sent) == 1


def test_alert_relay_url_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv("ALERT_RELAY_URL", raising=False)
	assert Alerter(bot_token="t", chat_id="1", cooldown_seconds=1, clock=Clock()).relay_url == scaler_alerts.DEFAULT_RELAY_URL
	assert scaler_alerts.DEFAULT_RELAY_URL == "https://alert-relay.shubhodeep.workers.dev"
	monkeypatch.setenv("ALERT_RELAY_URL", "https://other.test/")
	assert Alerter(bot_token="t", chat_id="1", cooldown_seconds=1, clock=Clock()).relay_url == "https://other.test"
	monkeypatch.setenv("ALERT_RELAY_URL", "off")
	assert Alerter(bot_token="t", chat_id="1", cooldown_seconds=1, clock=Clock()).relay_url == "off"


class _RelayResponse(io.BytesIO):
	def __init__(self, status: int, headers: dict):
		super().__init__(b'{"ok": true}')
		self.status = status
		self.headers = headers

	def __enter__(self):
		return self

	def __exit__(self, *exc):
		return False


def _raise(exc: BaseException):
	def opener(request, timeout):
		raise exc
	return opener


def test_relay_post_outcomes() -> None:
	seen: list = []

	def ok_opener(request, timeout):
		seen.append((request, timeout))
		return _RelayResponse(200, {"X-Alert-Relay": "1"})

	assert relay_post("https://relay.test/botT/sendMessage", {"a": 1}, {"X-Alert-Level": "CRITICAL"}, opener=ok_opener) == 200
	request, timeout = seen[0]
	assert timeout == 5 and request.get_method() == "POST"
	assert json.loads(request.data) == {"a": 1}
	assert request.get_header("Content-type") == "application/json"
	assert request.get_header("X-alert-level") == "CRITICAL"
	assert relay_post("https://r", {}, {}, opener=lambda request, timeout: _RelayResponse(200, {})) is None
	assert relay_post("https://r", {}, {}, opener=_raise(_http_error(400, b"{}", {"X-Alert-Relay": "1"}))) == 400
	assert relay_post("https://r", {}, {}, opener=_raise(_http_error(404, b"{}"))) is None
	assert relay_post("https://r", {}, {}, opener=_raise(urllib.error.URLError("dns"))) is None
	assert relay_post("https://r", {}, {}, opener=_raise(socket.timeout("t"))) is None
	assert relay_post("https://r", {}, {}, opener=_raise(http.client.IncompleteRead(b""))) is None


class _CutOffRelayResponse(_RelayResponse):
	def __init__(self, status: int, headers: dict, exc: BaseException):
		super().__init__(status, headers)
		self.exc = exc

	def read(self, *args):
		raise self.exc


@pytest.mark.parametrize("exc", [http.client.IncompleteRead(b""), socket.timeout("t"), ConnectionResetError()])
def test_relay_post_marked_reply_stays_final_when_body_read_fails(exc: BaseException) -> None:
	opener = lambda request, timeout: _CutOffRelayResponse(200, {"X-Alert-Relay": "1"}, exc)
	assert relay_post("https://r", {}, {}, opener=opener) == 200
	unmarked = lambda request, timeout: _CutOffRelayResponse(200, {}, exc)
	assert relay_post("https://r", {}, {}, opener=unmarked) is None
	sent: list = []
	alerter = Alerter(bot_token="SECRET-BOT", chat_id="42", cooldown_seconds=1, clock=Clock(), request=lambda method, url, *, headers, body: sent.append(url), log=lambda outcome, **fields: None, relay_url="https://relay.test", relay=lambda url, body, headers: relay_post(url, body, headers, opener=opener))
	assert alerter.alert("k", "x")
	assert sent == []


def test_relay_post_refuses_redirects() -> None:
	handler = scaler_alerts._RefuseRedirect()
	assert handler.redirect_request(None, None, 302, "Found", {}, "https://elsewhere") is None


class _Response(io.BytesIO):
	def __enter__(self):
		return self

	def __exit__(self, *exc):
		return False


def _http_error(code: int, body: bytes, headers: dict | None = None) -> urllib.error.HTTPError:
	return urllib.error.HTTPError("https://api.example/secret-path", code, "x", headers or {}, io.BytesIO(body))


def test_request_json_maps_errors_without_leaking_the_url() -> None:
	assert request_json("GET", "https://x", headers={}, opener=lambda request, timeout: _Response(b'{"a": 1}')) == {"a": 1}
	assert request_json("DELETE", "https://x", headers={}, opener=lambda request, timeout: _Response(b"")) is None
	with pytest.raises(RateLimited):
		request_json("GET", "https://x", headers={}, opener=lambda request, timeout: (_ for _ in ()).throw(_http_error(429, b"{}")))
	with pytest.raises(RateLimited):
		request_json("GET", "https://x", headers={}, opener=lambda request, timeout: (_ for _ in ()).throw(_http_error(403, b"{}", {"x-ratelimit-remaining": "0"})))
	with pytest.raises(ApiError) as excinfo:
		request_json("GET", "https://x", headers={}, opener=lambda request, timeout: (_ for _ in ()).throw(_http_error(404, b'{"message": "Not Found"}')))
	assert excinfo.value.status == 404 and "secret-path" not in str(excinfo.value)
	with pytest.raises(ApiError) as excinfo:
		request_json("GET", "https://x", headers={}, opener=lambda request, timeout: (_ for _ in ()).throw(urllib.error.URLError("dns")))
	assert excinfo.value.status == 0


def _free_port() -> int:
	with socket.socket() as sock:
		sock.bind(("127.0.0.1", 0))
		return sock.getsockname()[1]


def test_process_serves_healthz_and_stops_cleanly_on_sigterm() -> None:
	port = _free_port()
	env = {"PATH": os.environ.get("PATH", ""), "PORT": str(port), "PYTHONDONTWRITEBYTECODE": "1"}
	proc = subprocess.Popen([sys.executable, "-m", "runner_scaler"], cwd=SCALER_ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
	try:
		deadline = time.time() + 15
		status = None
		while time.time() < deadline:
			try:
				with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2) as response:
					status = response.status
					break
			except (urllib.error.URLError, ConnectionError):
				time.sleep(0.2)
		assert status == 200
		proc.send_signal(signal.SIGTERM)
		output, _ = proc.communicate(timeout=20)
	finally:
		if proc.poll() is None:
			proc.kill()
	assert proc.returncode == 0, output
	assert "RUNNER_SCALER outcome=started repos=0" in output
	assert "RUNNER_SCALER outcome=stopped" in output


def test_process_refuses_to_start_with_repos_but_no_credentials() -> None:
	env = {"PATH": os.environ.get("PATH", ""), "RUNNER_SCALER_REPOS": "o/r", "PYTHONDONTWRITEBYTECODE": "1"}
	result = subprocess.run([sys.executable, "-m", "runner_scaler"], cwd=SCALER_ROOT, env=env, capture_output=True, text=True, timeout=20)
	assert result.returncode == 2
	assert "outcome=config_error reason=missing_required" in result.stdout
	assert "RUNNER_SCALER_VPC_UUID" in result.stdout


def test_process_refuses_to_start_without_a_vpc_even_with_credentials() -> None:
	env = {
		"PATH": os.environ.get("PATH", ""),
		"RUNNER_SCALER_REPOS": "o/r",
		"RUNNER_SCALER_DO_TOKEN": "t",
		"RUNNER_SCALER_GH_APP_ID": "1",
		"RUNNER_SCALER_GH_APP_PRIVATE_KEY": "k",
		"RUNNER_SCALER_WEBHOOK_SECRET": "s",
		"PYTHONDONTWRITEBYTECODE": "1",
	}
	result = subprocess.run([sys.executable, "-m", "runner_scaler"], cwd=SCALER_ROOT, env=env, capture_output=True, text=True, timeout=20)
	assert result.returncode == 2
	assert "names=RUNNER_SCALER_VPC_UUID" in result.stdout
