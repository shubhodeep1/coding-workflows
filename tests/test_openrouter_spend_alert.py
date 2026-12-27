"""Contract tests for scripts/openrouter_spend_alert.py and its poll-job wiring (issue #10829).

No network: the HTTP and Telegram seams are replaced by stubs, and the
subprocess cases only reach paths that make no OpenRouter call.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import urllib.error
from decimal import Decimal
from pathlib import Path

import pytest

try:
	import yaml
except ImportError:  # credential-free gate containers ship without PyYAML
	yaml = None

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "openrouter_spend_alert.py"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml"
TEMPLATE = REPO_ROOT / "workflow-templates" / "ai-orchestrate-poll.yml"
INTERNAL_POLL = REPO_ROOT / ".github" / "workflows" / "internal-orchestrate-poll.yml"
GATE = "github.repository == 'shubhodeep1/coding-workflows'"
SECRET = "sk-or-mgmt-TESTSECRET-0123456789"
LABEL = "sk-or-v1-abc...LABELXYZ"

_spec = importlib.util.spec_from_file_location("openrouter_spend_alert", SCRIPT)
osa = importlib.util.module_from_spec(_spec)
sys.modules["openrouter_spend_alert"] = osa
_spec.loader.exec_module(osa)

ENV_NAMES = (
	"OPENROUTER_MGMT_KEY",
	"OR_MGMT_KEY",
	"OPENROUTER_SPEND_ALERT_ENABLED",
	"OPENROUTER_SPEND_ALERT_MIN_USD",
	"OPENROUTER_SPEND_ALERT_RATIO",
	"OPENROUTER_SPEND_ALERT_BASELINE_DAYS",
	"OPENROUTER_SPEND_ALERT_MIN_HOUR_UTC",
	"OPENROUTER_SPEND_ALERT_MODEL_HOUR_UTC",
	"OPENROUTER_SPEND_ALERT_NOW",
	"OPENROUTER_SPEND_ALERT_DATE",
	"OPENROUTER_SPEND_ALERT_TODAY_DUE",
	"OPENROUTER_SPEND_ALERT_MODELS_DUE",
	"OPENROUTER_SPEND_ALERT_MARKER_DIR",
	"ALERT_MSG_LEVEL",
	"TG_BOT_SECRET",
	"TG_ADMIN_CHAT_ID",
	"TG_CHAT_ID",
	"GITHUB_OUTPUT",
)

TODAY = dt.date(2026, 12, 6)


def _d(value: str) -> Decimal:
	return Decimal(value)


def _activity_rows(today: dt.date = TODAY, days: int = 7, per_day: str = "80", extra: list[dict] | None = None) -> list[dict]:
	"""`days` completed days before `today`, one model at `per_day` USD each."""
	rows = []
	for offset in range(1, days + 1):
		rows.append(
			{
				"date": (today - dt.timedelta(days=offset)).isoformat(),
				"model": "openai/gpt-6-luna",
				"usage": _d(per_day),
				"requests": 100,
				"prompt_tokens": 1000,
				"cached_tokens": 500,
			}
		)
	return rows + (extra or [])


@pytest.fixture()
def env(monkeypatch, tmp_path):
	for name in ENV_NAMES:
		monkeypatch.delenv(name, raising=False)
	output = tmp_path / "github_output"
	output.write_text("", encoding="utf-8")
	monkeypatch.setenv("GITHUB_OUTPUT", str(output))
	monkeypatch.setenv("OPENROUTER_SPEND_ALERT_MARKER_DIR", str(tmp_path / "markers"))
	monkeypatch.setenv("TG_BOT_SECRET", "bot-token")
	monkeypatch.setenv("TG_ADMIN_CHAT_ID", "12345")
	return tmp_path


def _outputs(tmp_path: Path) -> dict[str, str]:
	result = {}
	for line in (tmp_path / "github_output").read_text(encoding="utf-8").splitlines():
		name, _, value = line.partition("=")
		result[name] = value
	return result


class FakeHTTP:
	def __init__(self, keys=None, activity=None, keys_error=None, activity_error=None):
		self.calls: list[str] = []
		self.keys = keys
		self.activity = activity
		self.keys_error = keys_error
		self.activity_error = activity_error
		self.keys_seen: list[str] = []

	def __call__(self, url, key, deadline):
		self.calls.append(url)
		self.keys_seen.append(key)
		if url == osa.KEYS_URL:
			if self.keys_error:
				raise osa.FetchError(self.keys_error)
			return self.keys
		if url == osa.ACTIVITY_URL:
			if self.activity_error:
				raise osa.FetchError(self.activity_error)
			return self.activity
		raise AssertionError(url)


class FakeSender:
	def __init__(self, msg_id: str = "777"):
		self.msg_id = msg_id
		self.texts: list[str] = []
		self.timeouts: list = []

	def __call__(self, text, timeout=None):
		self.texts.append(text)
		self.timeouts.append(timeout)
		return self.msg_id


def _keys_payload(spends: dict[str, str]) -> dict:
	return {"data": [{"name": name, "label": LABEL, "hash": "h" + name, "usage_daily": _d(usd)} for name, usd in spends.items()]}


def _activity_payload(rows: list[dict]) -> dict:
	return {"data": [dict(row, usage=row["usage"]) for row in rows]}


def _run(monkeypatch, tmp_path, *, http, sender, today_due=True, models_due=True, date=TODAY, secret=SECRET):
	monkeypatch.setattr(osa, "_http_get_json", http)
	monkeypatch.setattr(osa, "send_report", sender)
	monkeypatch.setenv("OPENROUTER_SPEND_ALERT_TODAY_DUE", "true" if today_due else "false")
	monkeypatch.setenv("OPENROUTER_SPEND_ALERT_MODELS_DUE", "true" if models_due else "false")
	monkeypatch.setenv("OPENROUTER_SPEND_ALERT_DATE", date.isoformat())
	if secret:
		monkeypatch.setenv("OPENROUTER_MGMT_KEY", secret)
	assert osa.main(["run"]) == 0
	return _outputs(tmp_path)


# ---------------------------------------------------------------- pure logic


def test_account_baseline_from_rows():
	baseline, days = osa.account_baseline(_activity_rows(), TODAY, 7)
	assert baseline == _d("80") and days == 7


def test_account_baseline_divides_by_days_with_data():
	rows = _activity_rows(days=7)[1:]  # yesterday missing (lag)
	baseline, days = osa.account_baseline(rows, TODAY, 7)
	assert baseline == _d("80") and days == 6


def test_account_baseline_unavailable_with_fewer_than_three_days():
	assert osa.account_baseline(_activity_rows(days=2), TODAY, 7) == (None, 2)


def test_account_baseline_ignores_rows_outside_window():
	rows = _activity_rows(days=3) + [{"date": (TODAY - dt.timedelta(days=20)).isoformat(), "model": "m", "usage": _d("9999"), "requests": 1, "prompt_tokens": 1, "cached_tokens": 0}]
	assert osa.account_baseline(rows, TODAY, 7) == (_d("80"), 3)


def test_evaluate_floor_fails_alone():
	fire, reason, _ = osa.evaluate_today(_d("40"), _d("5"), _d("50"), _d("2"))
	assert (fire, reason) == (False, "below_floor")


def test_evaluate_ratio_fails_alone():
	fire, reason, threshold = osa.evaluate_today(_d("150"), _d("80"), _d("50"), _d("2"))
	assert (fire, reason, threshold) == (False, "below_ratio", _d("160"))


def test_evaluate_ratio_exceeded():
	fire, reason, _ = osa.evaluate_today(_d("224"), _d("80"), _d("50"), _d("2"))
	assert (fire, reason) == (True, "ratio_exceeded")


def test_evaluate_fallback_without_baseline():
	assert osa.evaluate_today(_d("99.99"), None, _d("50"), _d("2"))[:2] == (False, "below_fallback")
	assert osa.evaluate_today(_d("100"), None, _d("50"), _d("2"))[:2] == (True, "fallback_baseline")


def test_flag_models_jump_against_baseline():
	extra = [{"date": (TODAY - dt.timedelta(days=1)).isoformat(), "model": "openai/gpt-6-luna", "usage": _d("200"), "requests": 5, "prompt_tokens": 10, "cached_tokens": 2}]
	rows = _activity_rows(today=TODAY - dt.timedelta(days=1), extra=extra)
	flagged = osa.flag_models(rows, TODAY - dt.timedelta(days=1), 7, _d("50"), _d("2"))
	assert [item["model"] for item in flagged] == ["openai/gpt-6-luna"]
	assert flagged[0]["new"] is False and flagged[0]["baseline"] == _d("80")


def test_flag_models_new_model_above_and_below_floor():
	yesterday = (TODAY - dt.timedelta(days=1)).isoformat()
	rows = [
		{"date": yesterday, "model": "new/big", "usage": _d("60"), "requests": 1, "prompt_tokens": 1, "cached_tokens": 0},
		{"date": yesterday, "model": "new/small", "usage": _d("49.99"), "requests": 1, "prompt_tokens": 1, "cached_tokens": 0},
	]
	flagged = osa.flag_models(rows, TODAY - dt.timedelta(days=1), 7, _d("50"), _d("2"))
	assert [(item["model"], item["new"]) for item in flagged] == [("new/big", True)]


def test_flag_models_missing_days_count_as_zero():
	yesterday = TODAY - dt.timedelta(days=1)
	rows = [
		{"date": (yesterday - dt.timedelta(days=1)).isoformat(), "model": "m", "usage": _d("70"), "requests": 1, "prompt_tokens": 1, "cached_tokens": 0},
		{"date": yesterday.isoformat(), "model": "m", "usage": _d("60"), "requests": 1, "prompt_tokens": 1, "cached_tokens": 0},
	]
	# Baseline 70 / 7 = 10, so 60 >= 2 x 10 flags it even though one day was 70.
	flagged = osa.flag_models(rows, yesterday, 7, _d("50"), _d("2"))
	assert flagged[0]["baseline"] == _d("10") and flagged[0]["new"] is False


def test_flag_models_returns_none_when_yesterday_missing():
	assert osa.flag_models(_activity_rows(days=3)[1:], TODAY - dt.timedelta(days=1), 7, _d("50"), _d("2")) is None


def test_parse_keys_never_reads_label_and_sanitises_name():
	payload = {"data": [{"name": "repo\x1b[31m-x\n" + "y" * 100, "label": LABEL, "usage_daily": 1.5}, {"name": "bad", "usage_daily": "abc"}, "junk"]}
	parsed = osa.parse_keys(json.loads(json.dumps(payload), parse_float=Decimal))
	assert len(parsed) == 1
	name, usd = parsed[0]
	assert usd == _d("1.5") and len(name) <= 64 and "\x1b" not in name and "\n" not in name
	assert LABEL not in repr(parsed)


def test_parse_rejects_unexpected_shape():
	with pytest.raises(ValueError):
		osa.parse_keys({"error": "x"})
	with pytest.raises(ValueError):
		osa.parse_activity("nope")


def test_parse_activity_trims_date_time_part():
	rows = osa.parse_activity({"data": [{"date": "2026-12-05 00:00:00", "model": "m", "usage": Decimal("1.25"), "requests": 3}]})
	assert rows == [{"date": "2026-12-05", "model": "m", "usage": _d("1.25"), "requests": 3, "prompt_tokens": 0, "cached_tokens": 0}]


def test_money_is_never_float():
	source = SCRIPT.read_text(encoding="utf-8")
	assert "parse_float=Decimal" in source
	assert "float(" not in source


# ---------------------------------------------------------------- run: regression and thresholds


def test_regression_2026_12_06_both_checks_fire(env, monkeypatch, capsys):
	# Tick 1, 2026-12-06: $224 today against about $80/day for 12-01..05.
	luna_history = _activity_rows(today=TODAY, days=5)
	http = FakeHTTP(keys=_keys_payload({"coding-workflows": "180", "consumer-a": "30", "consumer-b": "14"}), activity=_activity_payload(luna_history))
	sender = FakeSender("901")
	out = _run(monkeypatch, env, http=http, sender=sender, models_due=False)
	assert out["today_sent"] == "true"
	assert http.calls == [osa.KEYS_URL, osa.ACTIVITY_URL]
	(today_msg,) = sender.texts
	assert today_msg.startswith("⚠️ WARNING — OpenRouter spend")
	assert "$224.00" in today_msg and "coding-workflows: $180.00" in today_msg
	assert "Baseline: $80.00/day (mean of 5 completed days)" in today_msg and "Ratio: 2.80x" in today_msg
	assert today_msg.rstrip().endswith("per-model attribution follows tomorrow after 01:00 UTC")
	stdout = capsys.readouterr().out
	assert "OPENROUTER_SPEND_ALERT check=today outcome=sent reason=ratio_exceeded today_usd=224.00 baseline_usd=80.00 ratio=2.80" in stdout
	assert (env / "markers" / "today-sent").is_file()

	# Tick 2, 2026-12-07 morning: Astra's $141.29 on 12-06 is attributed as new.
	(env / "github_output").write_text("", encoding="utf-8")
	incident = TODAY.isoformat()
	astra = {"date": incident, "model": "openai/gpt-6.2-astra", "usage": _d("141.29"), "requests": 352, "prompt_tokens": 900000, "cached_tokens": 100000}
	luna = {"date": incident, "model": "openai/gpt-6-luna", "usage": _d("82.71"), "requests": 100, "prompt_tokens": 1000, "cached_tokens": 500}
	http = FakeHTTP(activity=_activity_payload(luna_history + [astra, luna]))
	sender = FakeSender("902")
	out = _run(monkeypatch, env, http=http, sender=sender, today_due=False, date=TODAY + dt.timedelta(days=1))
	assert out == {"today_sent": "false", "models_sent": "true", "models_done": "true"}
	assert http.calls == [osa.ACTIVITY_URL]
	(models_msg,) = sender.texts
	assert models_msg.startswith("⚠️ WARNING — OpenRouter spend by model (2026-12-06)")
	assert "openai/gpt-6.2-astra: $141.29 (new)" in models_msg
	assert "openai/gpt-6-luna" not in models_msg
	assert "OPENROUTER_SPEND_ALERT check=models outcome=sent reason=model_flagged" in capsys.readouterr().out
	assert (env / "markers" / "models-sent").is_file()


def test_below_floor_skips_activity_call(env, monkeypatch, capsys):
	http = FakeHTTP(keys=_keys_payload({"a": "10"}), activity=_activity_payload(_activity_rows()))
	sender = FakeSender()
	out = _run(monkeypatch, env, http=http, sender=sender, models_due=False)
	assert http.calls == [osa.KEYS_URL]
	assert sender.texts == [] and out["today_sent"] == "false"
	assert "check=today outcome=below_threshold reason=below_floor today_usd=10.00" in capsys.readouterr().out


def test_parse_rejects_pages_without_usable_rows():
	with pytest.raises(ValueError):
		osa.parse_keys({"data": [{"name": "a", "usage_daily": "abc"}]})
	with pytest.raises(ValueError):
		osa.parse_activity({"data": [{"date": "bad", "usage": Decimal("1")}]})
	assert osa.parse_keys({"data": []}) == [] and osa.parse_activity({"data": []}) == []


def test_enabled_switch_matches_stage_switch_watch(monkeypatch):
	monkeypatch.delenv("OPENROUTER_SPEND_ALERT_ENABLED", raising=False)
	assert osa._config()["enabled"] is True
	for value, enabled in (("true", True), (" TRUE ", True), ("", False), ("   ", False), ("false", False), ("yes", False), ("1", False), ("on", False)):
		monkeypatch.setenv("OPENROUTER_SPEND_ALERT_ENABLED", value)
		assert osa._config()["enabled"] is enabled, value


def test_keys_truncation_is_logged_below_threshold(env, monkeypatch, capsys):
	spends = {f"k{index}": "0.10" for index in range(osa.KEYS_PAGE_SIZE)}
	_run(monkeypatch, env, http=FakeHTTP(keys=_keys_payload(spends)), sender=FakeSender(), models_due=False)
	stdout = capsys.readouterr().out
	assert "OPENROUTER_SPEND_ALERT check=today keys_truncated=true" in stdout
	assert "check=today outcome=below_threshold reason=below_floor" in stdout


def test_models_message_lists_whole_rows_only():
	flagged = [
		{"model": f"vendor/model-{index:03d}-" + "x" * 100, "usd": Decimal("60"), "baseline": Decimal(0), "new": True, "requests": 1, "prompt_tokens": 1, "cached_tokens": 0}
		for index in range(60)
	]
	text = osa.format_models_message("2026-12-06", flagged, {"min_usd": Decimal("50"), "ratio": Decimal("2"), "days": 7})
	assert len(text) <= osa.MESSAGE_MAX_CHARS
	lines = text.splitlines()
	assert lines[-1].startswith("Flagged at >= $50.00")
	listed = [line for line in lines if line.startswith("• ")]
	assert all(line.endswith("cached 0 tokens") for line in listed)
	assert lines[-2] == f"… and {60 - len(listed)} more flagged models not listed"


def test_incomplete_read_is_network(monkeypatch):
	import http.client

	def incomplete(*args, **kwargs):
		raise http.client.IncompleteRead(b"partial")

	monkeypatch.setattr(osa.urllib.request, "urlopen", incomplete)
	with pytest.raises(osa.FetchError) as caught:
		osa._http_get_json(osa.ACTIVITY_URL, SECRET, osa.time.monotonic() + 10)
	assert caught.value.reason == "network"


def test_sends_get_the_remaining_budget(env, monkeypatch):
	sender = FakeSender()
	_run(monkeypatch, env, http=FakeHTTP(keys=_keys_payload({"a": "500"}), activity=_activity_payload(_activity_rows())), sender=sender, models_due=False)
	(timeout,) = sender.timeouts
	assert osa.SEND_MIN_TIMEOUT_SECS <= timeout <= osa.SEND_TIMEOUT_SECS


def test_send_timeout_outlives_helper_curl(env, monkeypatch):
	# tg_send_report_msg runs `curl --max-time 30`; a shorter subprocess timeout
	# would kill only bash and leave a curl that can still deliver (duplicate).
	assert osa.SEND_MIN_TIMEOUT_SECS > 30
	assert osa._Run(osa._config(), SECRET, TODAY, {})._send_budget() > 30
	seen = {}

	def fake_run(*args, **kwargs):
		seen["timeout"] = kwargs["timeout"]
		seen["stderr"] = kwargs.get("stderr")
		return subprocess.CompletedProcess(args, 0, stdout="55")

	script_dir = _stub_script_dir(env, "tg_send_report_msg() { :; }\n")
	monkeypatch.setattr(osa, "__file__", str(script_dir / SCRIPT.name))
	monkeypatch.setattr(osa.subprocess, "run", fake_run)
	assert osa.send_report("x", timeout=1) == "55"
	assert seen == {"timeout": osa.SEND_MIN_TIMEOUT_SECS, "stderr": None}


def test_only_the_first_send_starts_after_the_overall_deadline(env, monkeypatch, capsys):
	# Each send runs at least 31 s. The first send of a tick always goes, even
	# past the deadline; a second one would stretch the tick, so it is skipped
	# (no marker) and retried next tick.
	monkeypatch.setattr(osa, "OVERALL_DEADLINE_SECS", 0)
	yesterday = TODAY - dt.timedelta(days=1)
	rows = _activity_rows() + [{"date": yesterday.isoformat(), "model": "new/m", "usage": _d("90"), "requests": 1, "prompt_tokens": 1, "cached_tokens": 0}]
	sender = FakeSender()
	out = _run(monkeypatch, env, http=FakeHTTP(keys=_keys_payload({"a": "500"}), activity=_activity_payload(rows)), sender=sender)
	assert len(sender.texts) == 1 and sender.texts[0].startswith("⚠️ WARNING — OpenRouter spend jump (today)")
	assert out == {"today_sent": "true", "models_sent": "false", "models_done": "false"}
	assert (env / "markers" / "today-sent").is_file() and not (env / "markers" / "models-sent").exists()
	stdout = capsys.readouterr().out
	assert "check=today outcome=sent reason=ratio_exceeded" in stdout
	assert "check=models outcome=error reason=deadline" in stdout


def test_fallback_alert_sends_after_activity_used_the_deadline(env, monkeypatch, capsys):
	# /activity timed out at the deadline: the fallback alert still goes out.
	monkeypatch.setattr(osa, "OVERALL_DEADLINE_SECS", 0)
	sender = FakeSender()
	out = _run(monkeypatch, env, http=FakeHTTP(keys=_keys_payload({"a": "120"}), activity_error="deadline"), sender=sender, models_due=False)
	assert out["today_sent"] == "true" and len(sender.texts) == 1
	assert "check=today outcome=sent reason=fallback_baseline" in capsys.readouterr().out


def test_slow_drip_body_stops_at_the_deadline(monkeypatch):
	now = [100.0]

	class _Drip:
		def __enter__(self):
			return self

		def __exit__(self, *exc):
			return False

		def read(self, size):
			# A buffered read(n) waits for all n bytes; a trickling body would
			# hold it far past the deadline, so the script must not call it.
			raise AssertionError("buffered read() used instead of read1()")

		def read1(self, size):
			now[0] += 10
			return b" "

	monkeypatch.setattr(osa, "time", type("_Clock", (), {"monotonic": staticmethod(lambda: now[0])}))
	monkeypatch.setattr(osa.urllib.request, "urlopen", lambda *a, **k: _Drip())
	with pytest.raises(osa.FetchError) as caught:
		osa._http_get_json(osa.ACTIVITY_URL, SECRET, 130.0)
	assert caught.value.reason == "deadline"


def test_socket_timeout_at_the_deadline_is_deadline_not_network(monkeypatch):
	now = [100.0]

	def timed_out(*args, **kwargs):
		now[0] += 30
		raise TimeoutError("timed out")

	monkeypatch.setattr(osa, "time", type("_Clock", (), {"monotonic": staticmethod(lambda: now[0])}))
	monkeypatch.setattr(osa.urllib.request, "urlopen", timed_out)
	with pytest.raises(osa.FetchError) as caught:
		osa._http_get_json(osa.ACTIVITY_URL, SECRET, 120.0)
	assert caught.value.reason == "deadline"


def test_marker_write_failure_is_logged(env, monkeypatch, capsys):
	blocker = env / "not-a-dir"
	blocker.write_text("x", encoding="utf-8")
	monkeypatch.setenv("OPENROUTER_SPEND_ALERT_MARKER_DIR", str(blocker / "markers"))
	osa._write_marker("today")
	assert "OPENROUTER_SPEND_ALERT check=today marker_write_failed=true" in capsys.readouterr().out


def test_activity_error_uses_fallback_threshold(env, monkeypatch, capsys):
	http = FakeHTTP(keys=_keys_payload({"a": "120"}), activity_error="http_5xx")
	sender = FakeSender()
	out = _run(monkeypatch, env, http=http, sender=sender)
	assert out["today_sent"] == "true"
	assert "Baseline: unavailable — fallback threshold $100.00" in sender.texts[0]
	stdout = capsys.readouterr().out
	assert "check=today outcome=sent reason=fallback_baseline" in stdout
	assert "OPENROUTER_SPEND_ALERT check=today baseline_error=http_5xx" in stdout
	# The failed /activity fetch is not retried for the models check.
	assert http.calls.count(osa.ACTIVITY_URL) == 1
	assert "check=models outcome=error reason=http_5xx" in stdout
	assert out["models_done"] == "false"


def test_at_most_two_calls_when_both_due(env, monkeypatch):
	http = FakeHTTP(keys=_keys_payload({"a": "500"}), activity=_activity_payload(_activity_rows()))
	_run(monkeypatch, env, http=http, sender=FakeSender())
	assert len(http.calls) <= 2 and http.calls.count(osa.ACTIVITY_URL) == 1


def test_models_activity_lag_is_skip_not_error(env, monkeypatch, capsys):
	rows = _activity_rows(days=7)[1:]  # no row for yesterday
	http = FakeHTTP(activity=_activity_payload(rows))
	out = _run(monkeypatch, env, http=http, sender=FakeSender(), today_due=False)
	assert out == {"today_sent": "false", "models_sent": "false", "models_done": "false"}
	assert "check=models outcome=skipped reason=activity_lag" in capsys.readouterr().out


def test_models_nothing_flagged_marks_done_without_send(env, monkeypatch, capsys):
	sender = FakeSender()
	out = _run(monkeypatch, env, http=FakeHTTP(activity=_activity_payload(_activity_rows())), sender=sender, today_due=False)
	assert out == {"today_sent": "false", "models_sent": "false", "models_done": "true"}
	assert sender.texts == []
	# The save step gated on models_done needs the file, or every tick refetches /activity.
	assert (env / "markers" / "models-sent").is_file()
	assert "check=models outcome=below_threshold reason=no_model_flagged" in capsys.readouterr().out


# ---------------------------------------------------------------- Telegram (Q1 = A)


def test_silent_sends_nothing_and_writes_no_marker(env, monkeypatch, capsys):
	monkeypatch.setenv("ALERT_MSG_LEVEL", "SILENT")
	http = FakeHTTP(keys=_keys_payload({"a": "500"}), activity=_activity_payload(_activity_rows()))
	sender = FakeSender()
	out = _run(monkeypatch, env, http=http, sender=sender)
	assert http.calls == [] and sender.texts == []
	assert out == {"today_sent": "false", "models_sent": "false", "models_done": "false"}
	assert not (env / "markers").exists()
	stdout = capsys.readouterr().out
	assert "check=today outcome=skipped reason=alert_silent" in stdout
	assert "check=models outcome=skipped reason=alert_silent" in stdout


def test_critical_level_still_sends(env, monkeypatch):
	monkeypatch.setenv("ALERT_MSG_LEVEL", "CRITICAL")
	sender = FakeSender()
	out = _run(monkeypatch, env, http=FakeHTTP(keys=_keys_payload({"a": "500"}), activity=_activity_payload(_activity_rows())), sender=sender, models_due=False)
	assert out["today_sent"] == "true" and len(sender.texts) == 1


def test_empty_message_id_leaves_not_sent(env, monkeypatch, capsys):
	yesterday = TODAY - dt.timedelta(days=1)
	rows = _activity_rows() + [{"date": yesterday.isoformat(), "model": "new/m", "usage": _d("90"), "requests": 1, "prompt_tokens": 1, "cached_tokens": 0}]
	out = _run(monkeypatch, env, http=FakeHTTP(keys=_keys_payload({"a": "500"}), activity=_activity_payload(rows)), sender=FakeSender(""))
	assert out == {"today_sent": "false", "models_sent": "false", "models_done": "false"}
	assert not (env / "markers").exists()
	stdout = capsys.readouterr().out
	assert "check=today outcome=error reason=telegram_failed" in stdout
	assert "check=models outcome=error reason=telegram_failed" in stdout


def _stub_script_dir(tmp_path: Path, helper_body: str) -> Path:
	script_dir = tmp_path / "scripts"
	script_dir.mkdir()
	shutil.copy(SCRIPT, script_dir / SCRIPT.name)
	(script_dir / "tg_helpers.sh").write_text(helper_body, encoding="utf-8")
	return script_dir


def test_send_report_strips_management_keys_from_child_env(env, monkeypatch):
	script_dir = _stub_script_dir(
		env,
		# Records only whether the two names are set; never dumps the environment.
		'tg_send_report_msg() { printf "%s" "$1" > "$STUB_TEXT_FILE"; printf "%s|%s" "${OPENROUTER_MGMT_KEY+set}" "${OR_MGMT_KEY+set}" > "$STUB_ENV_FILE"; printf "4242"; }\n',
	)
	monkeypatch.setattr(osa, "__file__", str(script_dir / SCRIPT.name))
	monkeypatch.setenv("OPENROUTER_MGMT_KEY", SECRET)
	monkeypatch.setenv("OR_MGMT_KEY", "session-key-value")
	monkeypatch.setenv("STUB_TEXT_FILE", str(env / "text"))
	monkeypatch.setenv("STUB_ENV_FILE", str(env / "child_env"))
	assert osa.send_report("hello $(id) `x`") == "4242"
	assert (env / "text").read_text(encoding="utf-8") == "hello $(id) `x`"
	assert (env / "child_env").read_text(encoding="utf-8") == "|"


def test_send_report_no_op_fallbacks(env, monkeypatch):
	script_dir = _stub_script_dir(env, "tg_send_report_msg() { return 3; }\n")
	monkeypatch.setattr(osa, "__file__", str(script_dir / SCRIPT.name))
	assert osa.send_report("x") == ""
	(script_dir / "tg_helpers.sh").unlink()
	assert osa.send_report("x") == ""


def test_send_report_real_helper_silent_and_unconfigured(env, monkeypatch):
	monkeypatch.setenv("ALERT_MSG_LEVEL", "SILENT")
	assert osa.send_report("x") == ""
	monkeypatch.delenv("ALERT_MSG_LEVEL")
	monkeypatch.delenv("TG_BOT_SECRET")
	assert osa.send_report("x") == ""


# ---------------------------------------------------------------- failure handling


def test_missing_secret_skips(env, monkeypatch, capsys):
	http = FakeHTTP()
	out = _run(monkeypatch, env, http=http, sender=FakeSender(), secret="")
	assert http.calls == []
	assert out == {"today_sent": "false", "models_sent": "false", "models_done": "false"}
	stdout = capsys.readouterr().out
	assert "check=today outcome=skipped reason=secret_missing" in stdout
	assert "check=models outcome=skipped reason=secret_missing" in stdout


@pytest.mark.parametrize("reason", ["http_401", "http_403", "http_5xx", "network", "bad_json"])
def test_keys_errors_exit_zero_with_reason(env, monkeypatch, capsys, reason):
	out = _run(monkeypatch, env, http=FakeHTTP(keys_error=reason), sender=FakeSender(), models_due=False)
	assert out["today_sent"] == "false"
	assert f"check=today outcome=error reason={reason} " in capsys.readouterr().out


def test_internal_exception_is_contained(env, monkeypatch, capsys):
	def boom(url, key, deadline):
		raise RuntimeError(SECRET)

	out = _run(monkeypatch, env, http=boom, sender=FakeSender())
	assert out == {"today_sent": "false", "models_sent": "false", "models_done": "false"}
	stdout = capsys.readouterr().out
	assert "check=today outcome=error reason=internal" in stdout
	assert SECRET not in stdout


def test_disabled_and_not_due(env, monkeypatch, capsys):
	monkeypatch.setenv("OPENROUTER_SPEND_ALERT_ENABLED", "false")
	http = FakeHTTP()
	_run(monkeypatch, env, http=http, sender=FakeSender())
	assert http.calls == []
	assert "check=today outcome=skipped reason=disabled" in capsys.readouterr().out
	monkeypatch.delenv("OPENROUTER_SPEND_ALERT_ENABLED")
	_run(monkeypatch, env, http=http, sender=FakeSender(), today_due=False, models_due=False)
	assert http.calls == []
	assert "check=models outcome=skipped reason=already_sent_or_not_due" in capsys.readouterr().out


def test_unknown_subcommand_exits_zero_silently(capsys):
	assert osa.main(["bogus"]) == 0
	assert osa.main([]) == 0
	assert capsys.readouterr().out == ""


class _FakeHTTPError(urllib.error.HTTPError):
	def __init__(self, code):
		super().__init__("https://openrouter.ai/x", code, "err", {}, io.BytesIO(b"secret body"))


@pytest.mark.parametrize("code,reason", [(401, "http_401"), (403, "http_403"), (429, "http_429"), (500, "http_5xx"), (503, "http_5xx"), (404, "http_404")])
def test_http_error_mapping(monkeypatch, code, reason):
	def fake_urlopen(*args, **kwargs):
		raise _FakeHTTPError(code)

	monkeypatch.setattr(osa.urllib.request, "urlopen", fake_urlopen)
	with pytest.raises(osa.FetchError) as caught:
		osa._http_get_json(osa.KEYS_URL, SECRET, osa.time.monotonic() + 10)
	assert caught.value.reason == reason


def test_http_network_bad_json_and_deadline(monkeypatch):
	def url_error(*args, **kwargs):
		raise urllib.error.URLError("down")

	monkeypatch.setattr(osa.urllib.request, "urlopen", url_error)
	with pytest.raises(osa.FetchError) as caught:
		osa._http_get_json(osa.KEYS_URL, SECRET, osa.time.monotonic() + 10)
	assert caught.value.reason == "network"

	class _Resp(io.BytesIO):
		def __enter__(self):
			return self

		def __exit__(self, *exc):
			return False

	monkeypatch.setattr(osa.urllib.request, "urlopen", lambda *a, **k: _Resp(b"{not json"))
	with pytest.raises(osa.FetchError) as caught:
		osa._http_get_json(osa.KEYS_URL, SECRET, osa.time.monotonic() + 10)
	assert caught.value.reason == "bad_json"

	monkeypatch.setattr(osa.urllib.request, "urlopen", lambda *a, **k: _Resp(b'{"data": [{"usage_daily": 1.10}]}'))
	payload = osa._http_get_json(osa.KEYS_URL, SECRET, osa.time.monotonic() + 10)
	assert payload["data"][0]["usage_daily"] == Decimal("1.10")

	with pytest.raises(osa.FetchError) as caught:
		osa._http_get_json(osa.KEYS_URL, SECRET, osa.time.monotonic() - 1)
	assert caught.value.reason == "deadline"


def test_request_carries_bearer_and_user_agent(monkeypatch):
	seen = {}

	def fake_urlopen(request, timeout, context):
		seen["auth"] = request.get_header("Authorization")
		seen["ua"] = request.get_header("User-agent")
		seen["timeout"] = timeout
		raise urllib.error.URLError("stop")

	monkeypatch.setattr(osa.urllib.request, "urlopen", fake_urlopen)
	with pytest.raises(osa.FetchError):
		osa._http_get_json(osa.ACTIVITY_URL, SECRET, osa.time.monotonic() + 100)
	assert seen == {"auth": f"Bearer {SECRET}", "ua": osa.USER_AGENT, "timeout": osa.HTTP_TIMEOUT_SECS}


# ---------------------------------------------------------------- no leaks


def test_no_secret_or_label_in_any_output(env, monkeypatch, capsys):
	yesterday = TODAY - dt.timedelta(days=1)
	rows = _activity_rows() + [{"date": yesterday.isoformat(), "model": "new/m", "usage": _d("90"), "requests": 1, "prompt_tokens": 1, "cached_tokens": 0}]
	sender = FakeSender()
	_run(monkeypatch, env, http=FakeHTTP(keys=_keys_payload({"a": "500"}), activity=_activity_payload(rows)), sender=sender)
	captured = capsys.readouterr()
	blob = captured.out + captured.err + (env / "github_output").read_text(encoding="utf-8") + "".join(sender.texts)
	assert SECRET not in blob and LABEL not in blob


def test_source_never_reads_session_key():
	import re

	source = SCRIPT.read_text(encoding="utf-8")
	# The session key's name appears once: in the child-environment removal list.
	assert len(re.findall(r"\bOR_MGMT_KEY\b", source)) == 1
	assert 'SECRET_ENV_NAMES = ("OPENROUTER_MGMT_KEY", "OR_MGMT_KEY")' in source
	assert '"label"' not in source and "'label'" not in source
	assert '"hash"' not in source


# ---------------------------------------------------------------- slot (subprocess)


def _slot(env_overrides: dict, tmp_path: Path) -> tuple[dict, str]:
	child = {k: v for k, v in os.environ.items() if k not in ENV_NAMES}
	output = tmp_path / "slot_output"
	output.write_text("", encoding="utf-8")
	child.update({"GITHUB_OUTPUT": str(output), "PYTHONDONTWRITEBYTECODE": "1", "TG_BOT_SECRET": "t", "TG_ADMIN_CHAT_ID": "1"})
	child.update(env_overrides)
	child = {k: v for k, v in child.items() if v is not None}
	proc = subprocess.run([sys.executable, str(SCRIPT), "slot"], env=child, capture_output=True, text=True, timeout=30, check=False)
	assert proc.returncode == 0
	values = dict(line.partition("=")[::2] for line in output.read_text(encoding="utf-8").splitlines())
	return values, proc.stdout


def _epoch(hour: int) -> str:
	return str(int(dt.datetime(2026, 12, 6, hour, 5, tzinfo=dt.timezone.utc).timestamp()))


def test_slot_hour_gates(tmp_path):
	values, stdout = _slot({"OPENROUTER_SPEND_ALERT_NOW": _epoch(0)}, tmp_path)
	assert values == {"today_due": "false", "models_due": "false", "date": "2026-12-06"}
	assert "check=today outcome=skipped reason=before_hour" in stdout
	values, _ = _slot({"OPENROUTER_SPEND_ALERT_NOW": _epoch(1)}, tmp_path)
	assert values["models_due"] == "true" and values["today_due"] == "false"
	values, _ = _slot({"OPENROUTER_SPEND_ALERT_NOW": _epoch(3)}, tmp_path)
	assert values["models_due"] == "true" and values["today_due"] == "true"
	values, _ = _slot({"OPENROUTER_SPEND_ALERT_NOW": _epoch(3), "OPENROUTER_SPEND_ALERT_MIN_HOUR_UTC": "nope"}, tmp_path)
	assert values["today_due"] == "true"


@pytest.mark.parametrize(
	"overrides,reason",
	[
		({"OPENROUTER_SPEND_ALERT_ENABLED": "false"}, "disabled"),
		({"ALERT_MSG_LEVEL": "silent"}, "alert_silent"),
		({"TG_BOT_SECRET": ""}, "telegram_not_configured"),
	],
)
def test_slot_not_due(tmp_path, overrides, reason):
	values, stdout = _slot({"OPENROUTER_SPEND_ALERT_NOW": _epoch(12), **overrides}, tmp_path)
	assert values["today_due"] == values["models_due"] == "false"
	assert f"check=today outcome=skipped reason={reason}" in stdout


def test_slot_never_reads_secret(tmp_path):
	_, stdout = _slot({"OPENROUTER_SPEND_ALERT_NOW": _epoch(12), "OPENROUTER_MGMT_KEY": SECRET}, tmp_path)
	assert SECRET not in stdout


# ---------------------------------------------------------------- wiring contract


def _poll_steps() -> list[dict]:
	workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	return workflow, workflow["jobs"]["poll"]["steps"]


@pytest.mark.skipif(yaml is None, reason="PyYAML unavailable")
def test_orchestrate_poll_wiring():
	workflow, steps = _poll_steps()
	on_block = workflow.get(True) or workflow.get("on")
	assert on_block["workflow_call"]["secrets"]["OPENROUTER_MGMT_KEY"]["required"] is False
	assert set(workflow["jobs"]) == {"poll", "claude_pool_daily_usage", "plan_autopilot"}

	names = [step.get("name") for step in steps]
	ours = [
		"Check OpenRouter spend alert slot",
		"Look up today's OpenRouter spend alert marker",
		"Look up today's OpenRouter per-model spend alert marker",
		"Run OpenRouter spend alert",
		"Save today's OpenRouter spend alert marker",
		"Save today's OpenRouter per-model spend alert marker",
	]
	start = names.index(ours[0])
	assert names[start:start + len(ours)] == ours
	ids = [step.get("id") for step in steps]
	assert ids.index("pool_daily_seen") == start - 1
	block = steps[start:start + len(ours)]
	for step in block:
		assert step["continue-on-error"] is True, step["name"]
	slot, today_seen, models_seen, run, today_save, models_save = block
	assert slot["id"] == "openrouter_spend_slot" and slot["if"] == GATE
	assert run["id"] == "openrouter_spend_run" and run["if"].startswith(GATE + " && (")
	assert slot["run"] == "python3 .codex-workflow-src/scripts/openrouter_spend_alert.py slot"
	assert run["run"] == "python3 .codex-workflow-src/scripts/openrouter_spend_alert.py run"
	assert run["timeout-minutes"] == 2

	# The secret reaches the run step only.
	for step in steps:
		text = json.dumps(step)
		if step is run:
			assert run["env"]["OPENROUTER_MGMT_KEY"] == "${{ secrets.OPENROUTER_MGMT_KEY }}"
		else:
			assert "OPENROUTER_MGMT_KEY" not in text, step.get("name")

	defaults = {"ENABLED": "true", "MIN_USD": "50", "RATIO": "2", "BASELINE_DAYS": "7", "MIN_HOUR_UTC": "3", "MODEL_HOUR_UTC": "1"}
	for suffix, default in defaults.items():
		name = f"OPENROUTER_SPEND_ALERT_{suffix}"
		assert run["env"][name] == f"${{{{ vars.{name} || '{default}' }}}}"
		if suffix in ("ENABLED", "MIN_HOUR_UTC", "MODEL_HOUR_UTC"):
			assert slot["env"][name] == run["env"][name]
	for step in (slot, run):
		assert step["env"]["TG_BOT_SECRET"] == "${{ secrets.TG_BOT_SECRET }}"
		assert step["env"]["ALERT_MSG_LEVEL"] == "${{ env.ALERT_MSG_LEVEL || vars.ALERT_MSG_LEVEL || 'WARNING' }}"

	date = "${{ steps.openrouter_spend_slot.outputs.date }}"
	assert run["env"]["OPENROUTER_SPEND_ALERT_DATE"] == date
	for seen, save, check, gate in ((today_seen, today_save, "today", "today_sent"), (models_seen, models_save, "models", "models_done")):
		assert seen["uses"].startswith("actions/cache/restore@") and seen["with"]["lookup-only"] is True
		assert save["uses"].startswith("actions/cache/save@")
		assert seen["with"]["key"] == save["with"]["key"] == f"openrouter-spend-alert-{check}-v1-{date}"
		assert seen["with"]["path"] == save["with"]["path"] == "${{ runner.temp }}/openrouter-spend-alert/" + f"{check}-sent"
		assert seen["if"] == f"steps.openrouter_spend_slot.outputs.{check}_due == 'true'"
		assert save["if"] == f"steps.openrouter_spend_run.outputs.{gate} == 'true'"
		due = run["env"][f"OPENROUTER_SPEND_ALERT_{check.upper()}_DUE"]
		assert f"steps.{seen['id']}.outcome == 'success'" in due
		assert f"steps.{seen['id']}.outputs.cache-hit != 'true'" in due
	assert run["env"]["OPENROUTER_SPEND_ALERT_MARKER_DIR"] == "${{ runner.temp }}/openrouter-spend-alert"
	# The report names keys with their spend: never captured onto the public
	# ai/alert-inbox branch (#11951), so no step holds GH_TOKEN and the run opts out.
	assert run["env"]["ALERT_INBOX_CAPTURE_OPT_OUT"] == "true"
	for step in (slot, run):
		assert "GH_TOKEN" not in step["env"] and "GH_PAT" not in json.dumps(step["env"]), step["id"]


@pytest.mark.skipif(yaml is None, reason="PyYAML unavailable")
def test_template_does_not_forward_mgmt_key():
	# The key is used only in coding-workflows (#10829), which gets it via `secrets: inherit`;
	# forwarding it from the consumer template broke consumer secret allow-list guards (Refs #11265).
	template = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
	secrets = template["jobs"]["poll"]["secrets"]
	assert "OPENROUTER_MGMT_KEY" not in secrets
	assert secrets == {
		"GH_PAT": "${{ secrets.GH_PAT }}",
		"OPENROUTER_API_KEY": "${{ secrets.OPENROUTER_API_KEY }}",
		"TG_BOT_SECRET": "${{ secrets.TG_BOT_SECRET }}",
		"AI_COMMENT_SIGNING_SECRET": "${{ secrets.AI_COMMENT_SIGNING_SECRET }}",
	}
	internal = yaml.safe_load(INTERNAL_POLL.read_text(encoding="utf-8"))
	assert internal["jobs"]["poll"]["secrets"] == "inherit"


def test_slot_date_matches_cache_key_format(env, monkeypatch):
	monkeypatch.setenv("OPENROUTER_SPEND_ALERT_NOW", _epoch(5))
	assert osa.main(["slot"]) == 0
	assert _outputs(env)["date"] == "2026-12-06"
