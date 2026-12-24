"""Contract tests for alert inbox capture and routing in scripts/tg_helpers.sh.

Alert triage plan, Phase 1 (docs/plans/alert-triage-auto-heal-plan.md):
`tg_send_msg` captures alerts through scripts/alert_inbox_capture.sh when the
switches in the trusted `.github/ai/alert_inbox.json` say so. The shipped
config is capture-only (capture on, routing off; project #9394 activation).
With both switches off (the off-switch tests pin an explicit off config)
`tg_send_msg` must behave exactly as before (one Telegram call with the same
argv, the same stdout and stderr).

The harness puts a fake `curl` on PATH that logs each call (argv, the
--data-binary body file, whether the -H @file held the bearer token) and
answers Telegram, the dispatch endpoint and the Contents API from a script.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BOT_TOKEN = "bot-sentinel-token-a1b2c3"
GH_TOKEN_VALUE = "gh-sentinel-token-d4e5f6"
SELF_REPO = "shubhodeep1/coding-workflows"
RECORD_KEYS = sorted([
	"id", "captured_at", "level", "source_repo", "workflow", "run_id", "run_url",
	"job", "message", "release_sha", "sent_to_telegram",
])
# Issue #11335: a record captured after a relay fallback carries relay_fallback.
RECORD_KEYS_FALLBACK = sorted(RECORD_KEYS + ["relay_fallback"])
SELF_FALLBACK_LINE = "ALERT_RELAY_FALLBACK reason={reason} level={level} repo=" + SELF_REPO + "\n"

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq binary not available")

FAKE_CURL = r'''#!__PYTHON__
import json
import os
import sys

state = os.environ["FAKE_CURL_STATE"]
args = sys.argv[1:]
method = None
out_file = None
write_out = None
dump_header = None
headers = []
data = []
body_ref = None
url = ""
i = 0
while i < len(args):
	arg = args[i]
	if arg in ("-X", "--request"):
		method = args[i + 1]; i += 2
	elif arg == "-o":
		out_file = args[i + 1]; i += 2
	elif arg == "-w":
		write_out = args[i + 1]; i += 2
	elif arg == "-D":
		dump_header = args[i + 1]; i += 2
	elif arg == "-H":
		headers.append(args[i + 1]); i += 2
	elif arg in ("-d", "--data", "--data-urlencode"):
		data.append(args[i + 1]); i += 2
	elif arg == "--data-binary":
		body_ref = args[i + 1]; i += 2
	elif arg == "--max-time":
		i += 2
	elif arg.startswith("-"):
		i += 1
	else:
		url = arg; i += 1
if method is None:
	method = "POST" if (data or body_ref) else "GET"
body = None
if body_ref and body_ref.startswith("@"):
	with open(body_ref[1:], encoding="utf-8") as fh:
		body = fh.read()
header_text = ""
for item in headers:
	if item.startswith("@"):
		with open(item[1:], encoding="utf-8") as fh:
			header_text += fh.read()
	else:
		header_text += item + "\n"

if "api.telegram.org" in url:
	kind = "telegram"
elif "relay.test/" in url or url.startswith("https://alert-relay.shubhodeep.workers.dev/"):
	kind = "relay"
elif url.endswith("/dispatches"):
	kind = "dispatch"
elif "/contents/" in url and "?ref=" in url:
	kind = "contents_get"
elif "/contents/" in url:
	kind = "contents"
elif "/git/ref/heads/" in url:
	kind = "ref_get"
elif url.endswith("/git/commits"):
	kind = "commits"
elif url.endswith("/git/trees"):
	kind = "trees"
elif url.endswith("/git/refs"):
	kind = "refs"
else:
	kind = "other"

with open(os.path.join(state, "calls.jsonl"), "a", encoding="utf-8") as fh:
	fh.write(json.dumps({
		"method": method, "kind": kind, "url": url, "argv": args, "body": body, "headers": headers,
		"auth_ok": ("Authorization: Bearer " + os.environ.get("EXPECT_TOKEN", "?")) in header_text,
	}) + "\n")

defaults = {
	"telegram": [200, '{"ok":true,"result":{"message_id":77}}'],
	"relay": [200, '{"ok":true,"result":{"message_id":88}}', {"X-Alert-Relay": "1"}],
	"dispatch": [204, ""],
	"contents": [201, '{"content":{}}'],
	"contents_get": [404, '{"message":"Not Found"}'],
	"ref_get": [200, '{"ref":"refs/heads/ai/alert-inbox"}'],
	"commits": [201, '{"sha":"' + "c" * 40 + '"}'],
	"trees": [201, '{"sha":"' + "d" * 40 + '"}'],
	"refs": [201, '{"ref":"refs/heads/ai/alert-inbox"}'],
	"other": [599, ""],
}
queues_path = os.path.join(state, "queues.json")
with open(queues_path, encoding="utf-8") as fh:
	queues = json.load(fh)
queue = queues.get(kind, [])
entry = queue.pop(0) if queue else defaults[kind]
with open(queues_path, "w", encoding="utf-8") as fh:
	json.dump(queues, fh)
if isinstance(entry, str) and entry.startswith("exit:"):
	sys.exit(int(entry.split(":", 1)[1]))
status, resp = entry[0], entry[1]
if dump_header:
	with open(dump_header, "w", encoding="utf-8") as fh:
		fh.write("HTTP/1.1 %d\r\n" % status)
		for key, value in (entry[2] if len(entry) > 2 else {}).items():
			fh.write("%s: %s\r\n" % (key, value))
		fh.write("\r\n")
if out_file:
	with open(out_file, "w", encoding="utf-8") as fh:
		fh.write(resp)
else:
	sys.stdout.write(resp)
if write_out is not None:
	sys.stdout.write(write_out.replace("%{http_code}", str(status)))
# Optional 4th element: curl exit code after the headers were dumped
# (a transfer cut off after the headers, e.g. exit 18 / 56).
sys.exit(int(entry[3]) if len(entry) > 3 else 0)
'''


def _write_config(root: Path, capture, route, raw: str | None = None) -> Path:
	cfg = root / ".github" / "ai" / "alert_inbox.json"
	cfg.parent.mkdir(parents=True, exist_ok=True)
	if raw is None:
		raw = json.dumps({"capture_enabled": capture, "route_warning_error_to_inbox": route})
	cfg.write_text(raw, encoding="utf-8")
	return cfg


def _env(tmp_path: Path, mode: str | None, **overrides: str) -> tuple[dict, Path]:
	state = tmp_path / "state"
	bindir = tmp_path / "bin"
	state.mkdir(exist_ok=True)
	bindir.mkdir(exist_ok=True)
	fake = bindir / "curl"
	fake.write_text(FAKE_CURL.replace("__PYTHON__", sys.executable), encoding="utf-8")
	fake.chmod(0o755)
	sleep = bindir / "sleep"
	sleep.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
	sleep.chmod(0o755)
	if not (state / "queues.json").exists():
		(state / "queues.json").write_text("{}", encoding="utf-8")
	support = tmp_path / "support"
	support.mkdir(exist_ok=True)
	if mode is not None:
		_write_config(support, mode in ("capture", "route"), mode == "route")
	workspace = tmp_path / "ws"
	workspace.mkdir(exist_ok=True)
	env = {k: v for k, v in os.environ.items() if not k.startswith(
		("TG_", "ALERT_MSG_LEVEL", "ALERT_INBOX_", "_TG_", "_ALERT_", "GH_", "GITHUB_", "SUPPORT_ROOT_DIR", "RUNNER_"))}
	env.update({
		"PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}",
		"FAKE_CURL_STATE": str(state),
		"EXPECT_TOKEN": GH_TOKEN_VALUE,
		"GH_TOKEN": GH_TOKEN_VALUE,
		"GITHUB_REPOSITORY": SELF_REPO,
		"GITHUB_RUN_ID": "12345",
		"GITHUB_WORKFLOW": "CI",
		"GITHUB_JOB": "build",
		"GITHUB_SERVER_URL": "https://github.com",
		"GITHUB_API_URL": "https://api.github.com",
		"GITHUB_WORKSPACE": str(workspace),
		"SUPPORT_ROOT_DIR": str(support),
		"TG_BOT_SECRET": BOT_TOKEN,
		"TG_ADMIN_CHAT_ID": "-1001",
		"ALERT_MSG_LEVEL": "DEBUG",
		# Alert relay (Phase 2) off by default so the direct-send argv
		# assertions below stay exact; the relay tests opt in.
		"ALERT_RELAY_URL": "off",
		"GH_RETRY_MAX_ATTEMPTS": "1",
		"TMPDIR": str(tmp_path),
		"PYTHONDONTWRITEBYTECODE": "1",
	})
	for key, value in overrides.items():
		if value is None:
			env.pop(key, None)
		else:
			env[key] = value
	return env, state


def _run(env: dict, script: str, helpers: str = "scripts/tg_helpers.sh") -> subprocess.CompletedProcess:
	harness = f'set -euo pipefail\nsource "{helpers}"\n{script}\necho HARNESS_OK\n'
	result = subprocess.run(["bash", "-c", harness], cwd=REPO_ROOT, env=env, capture_output=True, text=True,
		check=False, timeout=120)
	assert result.returncode == 0, result.stderr
	assert "HARNESS_OK" in result.stdout, result.stderr
	for secret in (BOT_TOKEN, GH_TOKEN_VALUE):
		assert secret not in result.stdout
		assert secret not in result.stderr
	return result


def _send(env: dict, level: str | None, msg: str = "deploy broke", fn: str = "tg_send_msg",
		helpers: str = "scripts/tg_helpers.sh") -> subprocess.CompletedProcess:
	env = dict(env)
	env["T_MSG"] = msg
	if level is None:
		call = f'out="$({fn} "$T_MSG")"'
	else:
		env["T_LEVEL"] = level
		call = f'out="$({fn} "$T_MSG" "$T_LEVEL")"'
	return _run(env, f"{call}\nprintf 'OUT=[%s]\\n' \"$out\"", helpers)


def _calls(state: Path) -> list[dict]:
	log = state / "calls.jsonl"
	if not log.exists():
		return []
	return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _kinds(calls: list[dict], kind: str) -> list[dict]:
	return [c for c in calls if c["kind"] == kind]


def _out(result: subprocess.CompletedProcess) -> str:
	match = re.search(r"^OUT=\[(.*)\]$", result.stdout, re.M)
	assert match, result.stdout
	return match.group(1)


def _record(call: dict) -> dict:
	payload = json.loads(call["body"])
	assert payload["event_type"] == "alert-inbox"
	assert payload["client_payload"]["schema"] == "alert_inbox.v1"
	assert sorted(payload["client_payload"]) == ["record", "schema"]
	return payload["client_payload"]["record"]


# ---------------------------------------------------------------------------
# Routing table
# ---------------------------------------------------------------------------

# (mode, level) -> (telegram calls, dispatch calls, stdout id, sent_to_telegram)
ROUTING = {
	("off", "WARNING"): (1, 0, "77", None),
	("off", "ERROR"): (1, 0, "77", None),
	("off", "CRITICAL"): (1, 0, "77", None),
	("off", "DEBUG"): (1, 0, "77", None),
	("capture", "WARNING"): (1, 1, "77", True),
	("capture", "ERROR"): (1, 1, "77", True),
	("capture", "CRITICAL"): (1, 1, "77", True),
	("capture", "DEBUG"): (1, 0, "77", None),
	("route", "WARNING"): (0, 1, "", False),
	("route", "ERROR"): (0, 1, "", False),
	("route", "CRITICAL"): (1, 1, "77", True),
	("route", "DEBUG"): (1, 0, "77", None),
}


@pytest.mark.parametrize("mode,level", sorted(ROUTING))
def test_routing_table(tmp_path: Path, mode: str, level: str) -> None:
	env, state = _env(tmp_path, mode)
	result = _send(env, level)
	tg_calls, dispatch_calls, out, sent = ROUTING[(mode, level)]
	calls = _calls(state)
	assert len(_kinds(calls, "telegram")) == tg_calls
	assert len(_kinds(calls, "dispatch")) == dispatch_calls
	assert _out(result) == out
	if dispatch_calls:
		dispatch = _kinds(calls, "dispatch")[0]
		assert dispatch["url"] == f"https://api.github.com/repos/{SELF_REPO}/dispatches"
		assert dispatch["method"] == "POST"
		assert dispatch["auth_ok"] is True
		record = _record(dispatch)
		if sent:
			# The harness turns the relay off (ALERT_RELAY_URL=off), so a send
			# that reached Telegram fell back past it (issue #11335).
			assert sorted(record) == RECORD_KEYS_FALLBACK
			assert record["relay_fallback"] == "invalid_url"
		else:
			assert sorted(record) == RECORD_KEYS
		assert record["sent_to_telegram"] is sent
		assert record["level"] == level
		assert record["message"] == "deploy broke"
		assert "ALERT_INBOX capture outcome=sent reason=ok" in result.stderr
	else:
		assert "ALERT_INBOX" not in result.stderr


def test_lowercase_level_is_captured_upper_cased(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "capture")
	_send(env, "error")
	record = _record(_kinds(_calls(state), "dispatch")[0])
	assert record["level"] == "ERROR"


def test_default_level_is_critical_and_captured(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "route")
	result = _send(env, None)
	calls = _calls(state)
	assert len(_kinds(calls, "telegram")) == 1
	assert _record(_kinds(calls, "dispatch")[0])["level"] == "CRITICAL"
	assert _out(result) == "77"


def test_filtered_level_is_neither_sent_nor_captured(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "route", ALERT_MSG_LEVEL="ERROR")
	result = _send(env, "WARNING")
	assert _calls(state) == []
	assert _out(result) == ""


def test_capture_mode_without_telegram_credentials_records_not_sent(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "capture", TG_BOT_SECRET=None)
	result = _send(env, "ERROR")
	calls = _calls(state)
	assert _kinds(calls, "telegram") == []
	assert _record(_kinds(calls, "dispatch")[0])["sent_to_telegram"] is False
	assert _out(result) == ""


# ---------------------------------------------------------------------------
# Fail open
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("dispatch_entry,reason", [
	([500, '{"message":"boom"}'], "http_500"),
	([403, '{"message":"forbidden"}'], "http_403"),
	("exit:28", "curl_error"),
])
def test_route_mode_falls_back_to_telegram_when_capture_fails(tmp_path: Path, dispatch_entry, reason: str) -> None:
	env, state = _env(tmp_path, "route")
	(state / "queues.json").write_text(json.dumps({"dispatch": [dispatch_entry]}), encoding="utf-8")
	result = _send(env, "WARNING")
	calls = _calls(state)
	assert len(_kinds(calls, "dispatch")) == 1
	assert len(_kinds(calls, "telegram")) == 1
	assert _out(result) == "77"
	assert f"ALERT_INBOX capture outcome=failed reason={reason}" in result.stderr


@pytest.mark.parametrize("override,reason", [
	({"GH_TOKEN": None}, "no_token"),
	({"GITHUB_RUN_ID": None}, "no_run_context"),
	({"GITHUB_REPOSITORY": "bad repo"}, "no_run_context"),
	({"GITHUB_SERVER_URL": "https://ghe.example"}, "payload_build"),
])
def test_route_mode_without_context_sends_to_telegram(tmp_path: Path, override: dict, reason: str) -> None:
	env, state = _env(tmp_path, "route", **override)
	result = _send(env, "ERROR")
	calls = _calls(state)
	assert _kinds(calls, "dispatch") == []
	assert len(_kinds(calls, "telegram")) == 1
	assert _out(result) == "77"
	assert f"ALERT_INBOX capture outcome=failed reason={reason}" in result.stderr


def _event_file(tmp_path: Path, payload: object) -> str:
	event = tmp_path / "runner_event.json"
	event.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
	return str(event)


@pytest.mark.parametrize("mode,level,telegram_calls", [
	("capture", "WARNING", 1),
	("capture", "CRITICAL", 1),
	("route", "ERROR", 1),
	("route", "CRITICAL", 1),
])
def test_repo_not_matching_the_runner_event_is_not_dispatched(tmp_path: Path, mode: str, level: str,
		telegram_calls: int) -> None:
	# Intake run 47249477799: a test harness set GITHUB_REPOSITORY to
	# test-owner/test-repo but inherited the real run's token, run id and event
	# file, so every CRITICAL it raised became a real dispatch the intake
	# rejected (source_repo_not_allowed) and paged about.
	event = _event_file(tmp_path, {"repository": {"full_name": SELF_REPO}})
	env, state = _env(tmp_path, mode, GITHUB_REPOSITORY="test-owner/test-repo", GITHUB_EVENT_PATH=event)
	result = _send(env, level)
	calls = _calls(state)
	assert _kinds(calls, "dispatch") == []
	assert len(_kinds(calls, "telegram")) == telegram_calls
	assert _out(result) == "77"
	assert "ALERT_INBOX capture outcome=failed reason=repo_mismatch" in result.stderr


@pytest.mark.parametrize("mode,level", [
	("capture", "WARNING"),
	("capture", "CRITICAL"),
	("route", "ERROR"),
	("route", "CRITICAL"),
])
def test_consumer_repo_is_not_dispatched_and_reaches_telegram(tmp_path: Path, mode: str, level: str) -> None:
	# The intake drops every record from a repository other than the public
	# dispatch repository (store outcome=skipped reason=source_not_self), so a
	# consumer never dispatches: no wasted intake runner, and in route mode the
	# alert falls back to Telegram instead of reaching neither destination.
	consumer = "some-owner/private-consumer"
	event = _event_file(tmp_path, {"repository": {"full_name": consumer}})
	env, state = _env(tmp_path, mode, GITHUB_REPOSITORY=consumer, GITHUB_EVENT_PATH=event)
	result = _send(env, level)
	calls = _calls(state)
	assert _kinds(calls, "dispatch") == []
	assert len(_kinds(calls, "telegram")) == 1
	assert _out(result) == "77"
	assert "ALERT_INBOX capture outcome=failed reason=not_self" in result.stderr


@pytest.mark.parametrize("mode", ["capture", "route"])
@pytest.mark.parametrize("level", ["WARNING", "ERROR", "CRITICAL"])
def test_capture_opt_out_keeps_alerts_on_telegram_only(tmp_path: Path, mode: str, level: str) -> None:
	# A job in the public repository whose alerts carry consumer data (the heal
	# intake) opts out: the alert reaches Telegram as with capture off and is
	# never dispatched to the public inbox.
	env, state = _env(tmp_path, mode, ALERT_INBOX_CAPTURE_OPT_OUT="true")
	assert _mode(env) == "off"
	result = _send(env, level)
	calls = _calls(state)
	assert _kinds(calls, "dispatch") == []
	assert len(_kinds(calls, "telegram")) == 1
	assert _out(result) == "77"
	assert "ALERT_INBOX" not in result.stderr


@pytest.mark.parametrize("value", ["", "false", "1", "TRUE"])
def test_capture_opt_out_other_values_do_not_change_the_mode(tmp_path: Path, value: str) -> None:
	env, _ = _env(tmp_path, "route", ALERT_INBOX_CAPTURE_OPT_OUT=value)
	assert _mode(env) == "route"


def test_heal_intake_opts_out_before_sourcing_tg_helpers() -> None:
	text = (REPO_ROOT / "scripts" / "workflow_failure_heal_intake.sh").read_text(encoding="utf-8")
	opt_out = text.index('export ALERT_INBOX_CAPTURE_OPT_OUT="true"')
	assert opt_out < text.index("source scripts/tg_helpers.sh")


def test_heal_intake_clears_opt_out_for_self_sourced_reports() -> None:
	# Reports about this repository carry no consumer data, so their alerts are
	# captured as before; the clear runs only once the source is known.
	text = (REPO_ROOT / "scripts" / "workflow_failure_heal_intake.sh").read_text(encoding="utf-8")
	source_set = text.index("SOURCE_REPO=\"$(_pf '.source_repo')\"")
	clear = text.index('if [ "${SOURCE_REPO,,}" = "${SELF_REPO,,}" ]; then\n')
	assert text.index("invalid_payload") < source_set < clear
	assert text.count("unset ALERT_INBOX_CAPTURE_OPT_OUT") == 1
	# An alert_triage report names this repository as its source but carries
	# the alerting repository separately: the clear also requires that to be
	# this repository, so a consumer-origin triage report stays opted out.
	gate = text.index('[ "$(_pf \'.source_kind\')" != "alert_triage" ] || [ "${_heal_alert_source_repo,,}" = "${SELF_REPO,,}" ]')
	assert clear < gate < text.index("unset ALERT_INBOX_CAPTURE_OPT_OUT")


@pytest.mark.parametrize("payload", [
	{"repository": {"full_name": SELF_REPO}},
	{"repository": {"full_name": SELF_REPO.upper()}},
	{"schedule": "17 * * * *"},
	{"repository": {"full_name": 42}},
	{"repository": {"full_name": "not a repo"}},
	"not json",
])
def test_matching_or_unknown_event_repo_still_dispatches(tmp_path: Path, payload: object) -> None:
	event = _event_file(tmp_path, payload)
	env, state = _env(tmp_path, "capture", GITHUB_EVENT_PATH=event)
	result = _send(env, "ERROR")
	dispatches = _kinds(_calls(state), "dispatch")
	assert len(dispatches) == 1
	assert _record(dispatches[0])["source_repo"] == SELF_REPO
	assert "ALERT_INBOX capture outcome=sent reason=ok" in result.stderr


def test_missing_event_file_still_dispatches(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "capture", GITHUB_EVENT_PATH=str(tmp_path / "absent.json"))
	_send(env, "ERROR")
	assert len(_kinds(_calls(state), "dispatch")) == 1


def test_capture_failure_never_fails_a_set_e_caller(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "capture")
	(state / "queues.json").write_text(json.dumps({"dispatch": ["exit:7"]}), encoding="utf-8")
	result = _send(env, "CRITICAL")
	assert _out(result) == "77"
	assert "reason=curl_error" in result.stderr


def test_missing_capture_script_keeps_alerts_on_telegram(tmp_path: Path) -> None:
	staged = tmp_path / "staged" / "scripts"
	staged.mkdir(parents=True)
	shutil.copy2(REPO_ROOT / "scripts" / "tg_helpers.sh", staged / "tg_helpers.sh")
	env, state = _env(tmp_path, "route")
	result = _send(env, "WARNING", helpers=str(staged / "tg_helpers.sh"))
	calls = _calls(state)
	assert len(_kinds(calls, "telegram")) == 1
	assert _kinds(calls, "dispatch") == []
	assert _out(result) == "77"
	assert result.stderr == SELF_FALLBACK_LINE.format(reason="invalid_url", level="WARNING")


def test_missing_truncate_script_fails_capture_and_sends(tmp_path: Path) -> None:
	staged = tmp_path / "staged" / "scripts"
	staged.mkdir(parents=True)
	for name in ("tg_helpers.sh", "alert_inbox_capture.sh"):
		shutil.copy2(REPO_ROOT / "scripts" / name, staged / name)
	env, state = _env(tmp_path, "route")
	result = _send(env, "WARNING", helpers=str(staged / "tg_helpers.sh"))
	assert _kinds(_calls(state), "dispatch") == []
	assert _out(result) == "77"
	assert "ALERT_INBOX capture outcome=failed reason=truncate_unavailable" in result.stderr


# ---------------------------------------------------------------------------
# Config resolution
# ---------------------------------------------------------------------------

def _mode(env: dict, helpers: str = "scripts/tg_helpers.sh") -> str:
	result = _run(env, 'printf "MODE=[%s]\\n" "$(alert_inbox_mode)"', helpers)
	match = re.search(r"MODE=\[(.*)\]", result.stdout)
	assert match
	assert result.stderr == ""
	return match.group(1)


def test_shipped_config_is_off() -> None:
	cfg = json.loads((REPO_ROOT / ".github" / "ai" / "alert_inbox.json").read_text(encoding="utf-8"))
	# Capture was turned on when project #9394 was activated. Rerouting
	# WARNING/ERROR away from Telegram stays off until triage has proven itself.
	assert cfg["capture_enabled"] is True
	assert cfg["route_warning_error_to_inbox"] is False
	# Alert relay Phase 3 (issue #11335, replacing PR #11318): relayed alerts
	# are stored by the Worker; a send that falls back past the relay is still
	# captured here with relay_fallback.
	assert cfg["relay_capture"] is True
	for key in ("pipeline_self_files", "break_glass_allowed_paths", "break_glass_denied_paths"):
		assert isinstance(cfg[key], list) and cfg[key]
		assert all(isinstance(item, str) and item for item in cfg[key])


def test_shipped_config_resolves_off(tmp_path: Path) -> None:
	# relay_capture: true ships (issue #11335), so the mode is off again;
	# relay fallbacks are still captured (alert_inbox_fallback_allowed).
	env, _ = _env(tmp_path, None, SUPPORT_ROOT_DIR=None)
	assert _mode(env) == "off"
	assert _run(env, "alert_inbox_fallback_allowed").returncode == 0


@pytest.mark.parametrize("raw", [
	"not json",
	"[]",
	'{"capture_enabled": "true", "route_warning_error_to_inbox": false}',
	'{"capture_enabled": 1, "route_warning_error_to_inbox": true}',
	'{"capture_enabled": true}',
	'{"capture_enabled": true, "route_warning_error_to_inbox": "yes"}',
	'{"capture_enabled": false, "route_warning_error_to_inbox": true}',
])
def test_invalid_or_off_config_is_off(tmp_path: Path, raw: str) -> None:
	env, state = _env(tmp_path, None)
	_write_config(tmp_path / "support", None, None, raw=raw)
	assert _mode(env) == "off"
	_send(env, "WARNING")
	calls = _calls(state)
	assert _kinds(calls, "dispatch") == []
	assert len(_kinds(calls, "telegram")) == 1


_RELAY_CAPTURE_MISSING = object()


def _relay_capture_config(tmp_path: Path, *, base: str = "capture", capture: bool = True) -> None:
	_write_config(tmp_path / "support", None, None, raw=json.dumps({
		"capture_enabled": capture, "route_warning_error_to_inbox": base == "route", "relay_capture": True}))


@pytest.mark.parametrize("base", ["capture", "route"])
def test_relay_capture_true_turns_capture_off(tmp_path: Path, base: str) -> None:
	# Alert relay Phase 3: the relay Worker already stores relayed alerts in
	# the private inbox, so JSON true stops the public repository_dispatch for
	# relayed sends. A send that fell back past the relay (here the harness's
	# ALERT_RELAY_URL=off) is still captured with relay_fallback (issue #11335).
	env, state = _env(tmp_path, None)
	_relay_capture_config(tmp_path, base=base)
	assert _mode(env) == "off"
	result = _send(env, "WARNING")
	calls = _calls(state)
	assert len(_kinds(calls, "telegram")) == 1
	assert _out(result) == "77"
	dispatches = _kinds(calls, "dispatch")
	assert len(dispatches) == 1
	record = _record(dispatches[0])
	assert sorted(record) == RECORD_KEYS_FALLBACK
	assert record["relay_fallback"] == "invalid_url"
	# Relayed: nothing is captured.
	(tmp_path / "relayed").mkdir()
	env2, state2 = _env(tmp_path / "relayed", None, ALERT_RELAY_URL=RELAY)
	_relay_capture_config(tmp_path / "relayed", base=base)
	result2 = _send(env2, "WARNING")
	assert [c["kind"] for c in _calls(state2)] == ["relay"]
	assert "ALERT_INBOX" not in result2.stderr


@pytest.mark.parametrize("base", ["capture", "route"])
@pytest.mark.parametrize("relay_value", [False, _RELAY_CAPTURE_MISSING, "true", 1, None, "yes"])
def test_relay_capture_false_missing_or_non_boolean_keeps_mode(tmp_path: Path, base: str, relay_value) -> None:
	env, state = _env(tmp_path, None)
	cfg = {"capture_enabled": True, "route_warning_error_to_inbox": base == "route"}
	if relay_value is not _RELAY_CAPTURE_MISSING:
		cfg["relay_capture"] = relay_value
	_write_config(tmp_path / "support", None, None, raw=json.dumps(cfg))
	assert _mode(env) == base
	result = _send(env, "WARNING")
	tg_calls, dispatch_calls, out, _ = ROUTING[(base, "WARNING")]
	calls = _calls(state)
	assert len(_kinds(calls, "telegram")) == tg_calls
	assert len(_kinds(calls, "dispatch")) == dispatch_calls
	assert _out(result) == out


def test_missing_config_everywhere_is_off(tmp_path: Path) -> None:
	staged = tmp_path / "staged" / "scripts"
	staged.mkdir(parents=True)
	for name in ("tg_helpers.sh", "alert_inbox_capture.sh", "truncate_to_utf8_byte_cap.py"):
		shutil.copy2(REPO_ROOT / "scripts" / name, staged / name)
	env, _ = _env(tmp_path, None, SUPPORT_ROOT_DIR=None)
	assert _mode(env, helpers=str(staged / "tg_helpers.sh")) == "off"


def test_symlinked_config_is_ignored(tmp_path: Path) -> None:
	env, _ = _env(tmp_path, None)
	real = _write_config(tmp_path / "elsewhere", True, True)
	link = tmp_path / "support" / ".github" / "ai" / "alert_inbox.json"
	link.parent.mkdir(parents=True, exist_ok=True)
	link.symlink_to(real)
	# Falls through to the repository's shipped config (capture on,
	# relay_capture on: mode off).
	assert _mode(env) == "off"


def test_support_root_order(tmp_path: Path) -> None:
	env, _ = _env(tmp_path, "capture")
	_write_config(tmp_path / "ws" / ".codex-workflow-src", True, True)
	assert _mode(env) == "capture"
	env.pop("SUPPORT_ROOT_DIR")
	assert _mode(env) == "route"


def test_callers_checkout_config_is_never_read(tmp_path: Path) -> None:
	env, _ = _env(tmp_path, None, SUPPORT_ROOT_DIR=None)
	caller = tmp_path / "caller"
	_write_config(caller, True, True)
	result = subprocess.run(
		["bash", "-c", f'set -euo pipefail\nsource "{REPO_ROOT}/scripts/tg_helpers.sh"\nprintf "MODE=[%s]\\n" "$(alert_inbox_mode)"\n'],
		cwd=caller, env=env, capture_output=True, text=True, check=False, timeout=60)
	assert result.returncode == 0, result.stderr
	# The caller's capture+route config would give "route"; the shipped
	# config (relay_capture on: mode off) is read instead.
	assert "MODE=[off]" in result.stdout


# ---------------------------------------------------------------------------
# Off-switch byte identity and the uncaptured senders
# ---------------------------------------------------------------------------

def _expected_telegram_argv(text: str) -> list[str]:
	return [
		"-s", "--max-time", "30", "-X", "POST", f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
		"-d", "chat_id=-1001",
		"-d", "disable_web_page_preview=true",
		"--data-urlencode", f"text={text}",
	]


@pytest.mark.parametrize("level,prefix", [("WARNING", "⚠️ WARNING: "), ("ERROR", "❌ ERROR: "), ("CRITICAL", "🚨 CRITICAL: ")])
def test_off_switch_is_byte_identical(tmp_path: Path, level: str, prefix: str) -> None:
	env, state = _env(tmp_path, "off", ALERT_MSG_LEVEL=None)
	result = _send(env, level, msg="line one\nline two")
	calls = _calls(state)
	assert len(calls) == 1
	assert calls[0]["argv"] == _expected_telegram_argv(prefix + "line one\nline two")
	assert result.stdout == "OUT=[77]\nHARNESS_OK\n"
	# The harness's ALERT_RELAY_URL=off is a relay fallback (issue #11335).
	assert result.stderr == SELF_FALLBACK_LINE.format(reason="invalid_url", level=level)


def test_off_switch_curl_failure_warning_unchanged(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "off")
	(state / "queues.json").write_text(json.dumps({"telegram": ["exit:6"]}), encoding="utf-8")
	result = _send(env, "ERROR")
	assert _out(result) == ""
	assert result.stderr == SELF_FALLBACK_LINE.format(reason="invalid_url", level="ERROR") + "::warning::Telegram send failed\n"


def test_off_switch_without_credentials_is_silent(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "off", TG_BOT_SECRET=None)
	result = _send(env, "ERROR")
	assert _calls(state) == []
	assert result.stdout == "OUT=[]\nHARNESS_OK\n"
	assert result.stderr == ""


@pytest.mark.parametrize("fn,level", [("tg_send_msg_direct", "WARNING"), ("tg_send_msg_direct", None)])
def test_uncaptured_senders_never_dispatch(tmp_path: Path, fn: str, level: str | None) -> None:
	env, state = _env(tmp_path, "route")
	result = _send(env, level, fn=fn)
	calls = _calls(state)
	assert _kinds(calls, "dispatch") == []
	assert len(_kinds(calls, "telegram")) == 1
	assert _out(result) == "77"
	assert "ALERT_INBOX" not in result.stderr


def test_direct_sender_matches_send_argv_and_filter(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "route")
	_send(env, "ERROR", fn="tg_send_msg_direct")
	assert _calls(state)[0]["argv"] == _expected_telegram_argv("❌ ERROR: deploy broke")
	(tmp_path / "second").mkdir(exist_ok=True)
	env2, state2 = _env(tmp_path / "second", "route", ALERT_MSG_LEVEL="CRITICAL")
	result = _send(env2, "ERROR", fn="tg_send_msg_direct")
	assert _calls(state2) == []
	assert _out(result) == ""


# ---------------------------------------------------------------------------
# Payload safety
# ---------------------------------------------------------------------------

def test_hostile_message_is_literal_capped_and_token_free(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "capture")
	marker = tmp_path / "pwned"
	hostile = f'$(touch {marker}) `touch {marker}` "dq" \'sq\' \\ ;|&' + "é" * 3000 + "tail"
	_send(env, "ERROR", msg=hostile)
	assert not marker.exists()
	calls = _calls(state)
	record = _record(_kinds(calls, "dispatch")[0])
	encoded = record["message"].encode("utf-8")
	assert len(encoded) <= 4000
	assert len(encoded) >= 3998
	assert hostile.startswith(record["message"])
	for call in calls:
		assert all(GH_TOKEN_VALUE not in arg for arg in call["argv"])
		assert all(hostile[:40] not in arg for arg in call["argv"] if call["kind"] == "dispatch")


def test_record_fields(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "capture", GITHUB_WORKFLOW="W" * 300, GITHUB_JOB="j" * 150)
	_send(env, "WARNING")
	record = _record(_kinds(_calls(state), "dispatch")[0])
	assert re.fullmatch(r"[0-9a-f]{32}", record["id"])
	assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", record["captured_at"])
	assert record["source_repo"] == SELF_REPO
	assert record["run_id"] == "12345"
	assert record["run_url"] == f"https://github.com/{SELF_REPO}/actions/runs/12345"
	assert record["workflow"] == "W" * 200
	assert record["job"] == "j" * 100
	# The support root in this test is not a git checkout.
	assert record["release_sha"] == ""


# ---------------------------------------------------------------------------
# End to end: one captured alert lands as one record on the inbox branch
# ---------------------------------------------------------------------------

def test_captured_alert_is_stored_as_one_record(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "capture")
	_send(env, "ERROR", msg="build exploded")
	record_call = _kinds(_calls(state), "dispatch")[0]
	payload = json.loads(record_call["body"])
	event = tmp_path / "event.json"
	event.write_text(json.dumps({"action": "alert-inbox", "client_payload": payload["client_payload"]}), encoding="utf-8")
	(state / "calls.jsonl").unlink()
	store_env = dict(env)
	store_env.pop("GH_TOKEN")
	store_env.update({"GITHUB_TOKEN": GH_TOKEN_VALUE, "GITHUB_EVENT_PATH": str(event)})
	result = subprocess.run(["bash", "scripts/alert_inbox_store.sh"], cwd=REPO_ROOT, env=store_env,
		capture_output=True, text=True, check=False, timeout=120)
	assert result.returncode == 0, result.stderr
	assert "ALERT_INBOX store outcome=stored reason=ok" in result.stderr
	calls = _calls(state)
	puts = [c for c in calls if c["method"] == "PUT"]
	assert len(puts) == 1
	assert len(calls) == 1
	record = payload["client_payload"]["record"]
	ts = record["captured_at"]
	expected_prefix = f"https://api.github.com/repos/{SELF_REPO}/contents/inbox/{ts[0:4]}/{ts[5:7]}/{ts[8:10]}/{ts[11:13]}/"
	assert puts[0]["url"].startswith(expected_prefix)
	assert puts[0]["url"].endswith(f"-shubhodeep1-coding-workflows-12345-{record['id'][:8]}.json")
	body = json.loads(puts[0]["body"])
	assert body["branch"] == "ai/alert-inbox"
	assert json.loads(base64.b64decode(body["content"])) == record


def test_captured_at_ignores_a_short_date_reading(tmp_path: Path) -> None:
	# ubuntu-26.04 (uutils) `date +%3N` sometimes prints one digit short (#9240):
	# captured_at must come from EPOCHREALTIME, and without it fall back to
	# whole seconds rather than dropping the capture.
	real_date = shutil.which("date")
	assert real_date
	env, state = _env(tmp_path, "capture")
	shim = tmp_path / "bin" / "date"
	shim.write_text(
		"#!/bin/sh\n"
		'case "$*" in *%3N*) echo "2026-11-18T01:02:03.12Z"; exit 0 ;; esac\n'
		# The whole-seconds fallback (no -d) gets a fixed old reading, so a
		# capture that skipped EPOCHREALTIME is not close to now.
		'case "$*" in *"-d @"*) ;; *%Y-%m-%dT%H:%M:%S*) echo "2001-01-01T00:00:00"; exit 0 ;; esac\n'
		f'exec "{real_date}" "$@"\n', encoding="utf-8")
	shim.chmod(0o755)
	before = datetime.now(timezone.utc)
	_send(env, "ERROR")
	record = _record(_kinds(_calls(state), "dispatch")[0])
	assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", record["captured_at"])
	captured = datetime.strptime(record["captured_at"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
	assert abs((captured - before).total_seconds()) < 5, record["captured_at"]
	(state / "calls.jsonl").unlink()
	env2 = dict(env)
	env2["T_MSG"] = "deploy broke"
	_run(env2, 'unset EPOCHREALTIME\nalert_inbox_capture ERROR "$T_MSG" true || true')
	record = _record(_kinds(_calls(state), "dispatch")[0])
	assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.000Z", record["captured_at"])
	assert record["captured_at"] == "2001-01-01T00:00:00.000Z"


# ---------------------------------------------------------------------------
# Alert relay (Phase 2): _tg_relay_post
# ---------------------------------------------------------------------------

RELAY = "https://relay.test/"


def _queue(state: Path, **queues: list) -> None:
	(state / "queues.json").write_text(json.dumps(queues), encoding="utf-8")


def _header_values(call: dict) -> dict:
	values = {}
	for item in call["headers"]:
		key, _, value = item.partition(": ")
		values[key] = value
	return values


def _form(call: dict) -> list[str]:
	argv = call["argv"]
	return [argv[i + 1] for i, arg in enumerate(argv) if arg in ("-d", "--data-urlencode")]


def test_relay_request_shape_and_headers(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "off", ALERT_RELAY_URL=RELAY)
	result = _send(env, "ERROR", "line one\nline two")
	assert _out(result) == "88"
	calls = _calls(state)
	assert [c["kind"] for c in calls] == ["relay"]
	relay = calls[0]
	assert relay["url"] == f"https://relay.test/bot{BOT_TOKEN}/sendMessage"
	assert relay["method"] == "POST"
	argv = relay["argv"]
	assert argv[argv.index("--max-time") + 1] == "5"
	assert "-D" in argv and "-L" not in argv
	assert _header_values(relay) == {
		"X-Alert-Level": "ERROR",
		"X-Alert-Source": SELF_REPO,
		"X-Alert-Run-Url": f"https://github.com/{SELF_REPO}/actions/runs/12345",
	}
	expected = _expected_telegram_argv("❌ ERROR: line one\nline two")
	assert _form(relay) == [expected[i + 1] for i, arg in enumerate(expected) if arg in ("-d", "--data-urlencode")]
	assert "Telegram" not in result.stderr


def test_relay_omits_run_url_without_run_id(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "off", ALERT_RELAY_URL=RELAY, GITHUB_RUN_ID=None)
	_send(env, "WARNING")
	headers = _header_values(_calls(state)[0])
	assert "X-Alert-Run-Url" not in headers and headers["X-Alert-Level"] == "WARNING"


@pytest.mark.parametrize("relay_entry,reason", [
	("exit:7", "error"),
	("exit:28", "timeout"),
	([200, '{"ok":true,"result":{"message_id":88}}'], "not_relay"),
	([404, "nope", {"X-Alert-Relay": "0"}], "not_relay"),
])
def test_relay_failure_falls_back_to_telegram(tmp_path: Path, relay_entry, reason: str) -> None:
	env, state = _env(tmp_path, "off", ALERT_RELAY_URL=RELAY)
	_queue(state, relay=[relay_entry])
	result = _send(env, "ERROR")
	assert _out(result) == "77"
	calls = _calls(state)
	assert [c["kind"] for c in calls] == ["relay", "telegram"]
	assert calls[1]["argv"] == _expected_telegram_argv("❌ ERROR: deploy broke")
	assert result.stderr == SELF_FALLBACK_LINE.format(reason=reason, level="ERROR")


def test_relayed_telegram_error_is_final(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "off", ALERT_RELAY_URL=RELAY)
	_queue(state, relay=[[400, '{"ok":false,"description":"Bad Request: chat not found"}', {"x-alert-relay": "1"}]])
	result = _send(env, "ERROR")
	assert _out(result) == ""
	assert [c["kind"] for c in _calls(state)] == ["relay"]
	assert "Telegram returned no message id: Bad Request: chat not found" in result.stderr


@pytest.mark.parametrize("value", ["off", "http://relay.test/"])
def test_relay_off_or_plain_http_sends_direct(tmp_path: Path, value: str) -> None:
	env, state = _env(tmp_path, "off", ALERT_RELAY_URL=value)
	result = _send(env, "ERROR")
	assert _out(result) == "77"
	assert [c["kind"] for c in _calls(state)] == ["telegram"]


@pytest.mark.parametrize("value", [None, ""])
def test_relay_default_url_when_unset(tmp_path: Path, value) -> None:
	env, state = _env(tmp_path, "off", ALERT_RELAY_URL=value)
	result = _send(env, "ERROR")
	assert _out(result) == "88"
	calls = _calls(state)
	assert [c["kind"] for c in calls] == ["relay"]
	assert calls[0]["url"] == f"https://alert-relay.shubhodeep.workers.dev/bot{BOT_TOKEN}/sendMessage"


def test_report_msg_uses_report_level(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "off", ALERT_RELAY_URL=RELAY)
	result = _send(env, None, "📊 Daily report", fn="tg_send_report_msg")
	assert _out(result) == "88"
	relay = _calls(state)[0]
	assert _header_values(relay)["X-Alert-Level"] == "REPORT"
	assert "text=📊 Daily report" in relay["argv"]


def test_direct_sender_uses_relay_and_falls_back(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "off", ALERT_RELAY_URL=RELAY)
	_queue(state, relay=["exit:6"])
	result = _send(env, "CRITICAL", fn="tg_send_msg_direct")
	assert _out(result) == "77"
	calls = _calls(state)
	assert [c["kind"] for c in calls] == ["relay", "telegram"]
	assert _header_values(calls[0])["X-Alert-Level"] == "CRITICAL"


@pytest.mark.parametrize("exit_code", [18, 28, 56])
def test_relay_marker_is_final_even_when_curl_fails_after_headers(tmp_path: Path, exit_code: int) -> None:
	env, state = _env(tmp_path, "off", ALERT_RELAY_URL=RELAY)
	_queue(state, relay=[[200, "", {"X-Alert-Relay": "1"}, exit_code]])
	result = _send(env, "ERROR")
	assert _out(result) == ""
	assert [c["kind"] for c in _calls(state)] == ["relay"]


# ---------------------------------------------------------------------------
# Relay fallback capture (issue #11335)
# ---------------------------------------------------------------------------

FALLBACK_CASES = [
	(RELAY, "exit:28", "timeout"),
	(RELAY, "exit:7", "error"),
	(RELAY, [200, '{"ok":true,"result":{"message_id":88}}'], "not_relay"),
	("http://relay.test/", None, "no_https"),
	("off", None, "invalid_url"),
	("https://relay.test/a b", None, "invalid_url"),
]


def _assert_fallback_line(stderr: str, reason: str, level: str, msg: str = "deploy broke") -> None:
	lines = [line for line in stderr.splitlines() if line.startswith("ALERT_RELAY_FALLBACK")]
	assert lines == [f"ALERT_RELAY_FALLBACK reason={reason} level={level} repo={SELF_REPO}"]
	for secret in (BOT_TOKEN, "/bot", "-1001", msg, "relay.test"):
		assert secret not in lines[0]


@pytest.mark.parametrize("base", ["capture", "route"])
@pytest.mark.parametrize("url,entry,reason", FALLBACK_CASES)
def test_relay_fallback_is_captured_with_relay_capture_on(tmp_path: Path, base: str, url: str, entry, reason: str) -> None:
	env, state = _env(tmp_path, None, ALERT_RELAY_URL=url)
	_relay_capture_config(tmp_path, base=base)
	if entry is not None:
		_queue(state, relay=[entry])
	result = _send(env, "WARNING")
	assert _out(result) == "77"
	calls = _calls(state)
	assert len(_kinds(calls, "telegram")) == 1
	assert _kinds(calls, "telegram")[0]["argv"] == _expected_telegram_argv("⚠️ WARNING: deploy broke")
	dispatches = _kinds(calls, "dispatch")
	assert len(dispatches) == 1
	record = _record(dispatches[0])
	assert sorted(record) == RECORD_KEYS_FALLBACK
	assert record["relay_fallback"] == reason
	assert record["level"] == "WARNING"
	assert record["message"] == "deploy broke"
	assert record["sent_to_telegram"] is True
	_assert_fallback_line(result.stderr, reason, "WARNING")
	assert result.stderr.count("ALERT_INBOX capture outcome=sent reason=ok") == 1


@pytest.mark.parametrize("fn,level", [("tg_send_msg", "WARNING"), ("tg_send_msg", "CRITICAL"), ("tg_send_report_msg", None)])
def test_relayed_send_writes_no_record_and_no_fallback_line(tmp_path: Path, fn: str, level: str | None) -> None:
	env, state = _env(tmp_path, None, ALERT_RELAY_URL=RELAY)
	_relay_capture_config(tmp_path)
	result = _send(env, level, fn=fn)
	assert _out(result) == "88"
	assert [c["kind"] for c in _calls(state)] == ["relay"]
	assert "ALERT_RELAY_FALLBACK" not in result.stderr
	assert "ALERT_INBOX" not in result.stderr


@pytest.mark.parametrize("url,entry,reason", FALLBACK_CASES[:3])
def test_report_fallback_is_captured_at_report_level(tmp_path: Path, url: str, entry, reason: str) -> None:
	env, state = _env(tmp_path, None, ALERT_RELAY_URL=url)
	_relay_capture_config(tmp_path)
	_queue(state, relay=[entry])
	result = _send(env, None, "📊 Daily report", fn="tg_send_report_msg")
	assert _out(result) == "77"
	calls = _calls(state)
	assert [c["kind"] for c in calls] == ["relay", "telegram", "dispatch"]
	record = _record(_kinds(calls, "dispatch")[0])
	assert sorted(record) == RECORD_KEYS_FALLBACK
	assert record["level"] == "REPORT"
	assert record["message"] == "📊 Daily report"
	assert record["relay_fallback"] == reason
	assert record["sent_to_telegram"] is True
	_assert_fallback_line(result.stderr, reason, "REPORT", msg="Daily report")


def test_report_fallback_without_telegram_answer_records_not_sent(tmp_path: Path) -> None:
	env, state = _env(tmp_path, None, ALERT_RELAY_URL=RELAY)
	_relay_capture_config(tmp_path)
	_queue(state, relay=["exit:28"], telegram=["exit:6"])
	result = _send(env, None, "📊 Daily report", fn="tg_send_report_msg")
	assert _out(result) == ""
	assert "::warning::Telegram send failed" in result.stderr
	record = _record(_kinds(_calls(state), "dispatch")[0])
	assert record["sent_to_telegram"] is False and record["relay_fallback"] == "timeout"


@pytest.mark.parametrize("level", ["WARNING", None])
def test_direct_sender_fallback_logs_without_capture(tmp_path: Path, level: str | None) -> None:
	env, state = _env(tmp_path, None, ALERT_RELAY_URL=RELAY)
	_relay_capture_config(tmp_path)
	_queue(state, relay=["exit:28"])
	result = _send(env, level, fn="tg_send_msg_direct")
	assert _out(result) == "77"
	assert [c["kind"] for c in _calls(state)] == ["relay", "telegram"]
	_assert_fallback_line(result.stderr, "timeout", level or "CRITICAL")
	assert "ALERT_INBOX" not in result.stderr


@pytest.mark.parametrize("fn,level", [("tg_send_msg", "ERROR"), ("tg_send_report_msg", None)])
@pytest.mark.parametrize("case", ["opt_out", "capture_disabled"])
def test_fallback_capture_respects_opt_out_and_capture_switch(tmp_path: Path, fn: str, level: str | None, case: str) -> None:
	overrides = {"ALERT_RELAY_URL": RELAY}
	if case == "opt_out":
		overrides["ALERT_INBOX_CAPTURE_OPT_OUT"] = "true"
	env, state = _env(tmp_path, None, **overrides)
	_relay_capture_config(tmp_path, capture=case != "capture_disabled")
	_queue(state, relay=["exit:28"])
	result = _send(env, level, fn=fn)
	assert _out(result) == "77"
	assert [c["kind"] for c in _calls(state)] == ["relay", "telegram"]
	assert "ALERT_RELAY_FALLBACK reason=timeout" in result.stderr
	assert "ALERT_INBOX" not in result.stderr


def test_debug_fallback_is_logged_not_captured(tmp_path: Path) -> None:
	env, state = _env(tmp_path, None)
	_relay_capture_config(tmp_path)
	result = _send(env, "DEBUG")
	assert [c["kind"] for c in _calls(state)] == ["telegram"]
	_assert_fallback_line(result.stderr, "invalid_url", "DEBUG")


def test_fallback_line_without_repository_says_unknown(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "off", GITHUB_REPOSITORY=None)
	result = _send(env, "ERROR")
	assert result.stderr == "ALERT_RELAY_FALLBACK reason=invalid_url level=ERROR repo=unknown\n"


@pytest.mark.parametrize("args,reason", [
	('ERROR "$T_MSG" true relay_fallback=bogus', "payload_build"),
	('ERROR "$T_MSG" true extra', "payload_build"),
	('REPORT "$T_MSG" true', "bad_level"),
])
def test_capture_rejects_bad_fallback_argument_and_bare_report(tmp_path: Path, args: str, reason: str) -> None:
	env, state = _env(tmp_path, "capture")
	env["T_MSG"] = "deploy broke"
	result = _run(env, f"alert_inbox_capture {args} || true")
	assert _kinds(_calls(state), "dispatch") == []
	assert f"ALERT_INBOX capture outcome=failed reason={reason}" in result.stderr


def test_capture_with_fallback_argument_and_disabled_capture_is_silent(tmp_path: Path) -> None:
	env, state = _env(tmp_path, "off")
	env["T_MSG"] = "deploy broke"
	result = _run(env, 'if alert_inbox_capture ERROR "$T_MSG" true relay_fallback=timeout; then echo CAPTURED; fi')
	assert "CAPTURED" not in result.stdout
	assert _calls(state) == []
	assert result.stderr == ""


def test_planted_outcome_value_is_ignored(tmp_path: Path) -> None:
	env, _ = _env(tmp_path, "off")
	planted = tmp_path / "planted"
	planted.write_text("fallback:timeout; rm -rf /", encoding="utf-8")
	env["T_FILE"] = str(planted)
	result = _run(env, 'printf "R=[%s]\\n" "$(_tg_relay_fallback_reason "$T_FILE")"')
	assert "R=[]" in result.stdout
	planted.write_text("fallback:not_relay", encoding="utf-8")
	result = _run(env, 'printf "R=[%s]\\n" "$(_tg_relay_fallback_reason "$T_FILE")"')
	assert "R=[not_relay]" in result.stdout


def test_fallback_record_is_stored_by_the_intake(tmp_path: Path) -> None:
	env, state = _env(tmp_path, None, ALERT_RELAY_URL=RELAY)
	_relay_capture_config(tmp_path)
	_queue(state, relay=["exit:28"])
	_send(env, None, "📊 Daily report", fn="tg_send_report_msg")
	payload = json.loads(_kinds(_calls(state), "dispatch")[0]["body"])
	event = tmp_path / "event.json"
	event.write_text(json.dumps({"action": "alert-inbox", "client_payload": payload["client_payload"]}), encoding="utf-8")
	(state / "calls.jsonl").unlink()
	store_env = dict(env)
	store_env.pop("GH_TOKEN")
	store_env.update({"GITHUB_TOKEN": GH_TOKEN_VALUE, "GITHUB_EVENT_PATH": str(event)})
	result = subprocess.run(["bash", "scripts/alert_inbox_store.sh"], cwd=REPO_ROOT, env=store_env,
		capture_output=True, text=True, check=False, timeout=120)
	assert result.returncode == 0, result.stderr
	assert "ALERT_INBOX store outcome=stored reason=ok" in result.stderr
	body = json.loads([c for c in _calls(state) if c["method"] == "PUT"][0]["body"])
	assert json.loads(base64.b64decode(body["content"]))["relay_fallback"] == "timeout"
