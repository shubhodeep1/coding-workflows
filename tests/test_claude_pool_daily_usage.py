"""scripts/claude_pool_daily_usage.sh — the once-a-day Claude pool usage report.

Runs the shipped script against a fake ``curl`` that records the Telegram
request, checks ``claude_engine.py pool-usage``, and pins the
orchestrate_poll.yml wiring: the slot check and marker lookup in the poll job,
the separate report job that probes, sends and saves the day's marker, and the
ci.yml step that runs this file.
"""

from __future__ import annotations

import calendar
import time
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "claude_pool_daily_usage.sh"
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import claude_engine  # noqa: E402

FAKE_CURL = """#!/usr/bin/env bash
printf '%s\\0' "$@" > "${FAKE_CURL_LOG}"
printf '{"ok":true,"result":{"message_id":77}}'
"""


def _probe(account: str, five: float | None, seven: float | None, *, status: str = "allowed", error: str | None = None) -> dict:
	return {
		"account": account, "five_hour": five, "seven_day": seven, "five_hour_resets_at": 1000, "seven_day_resets_at": 2000,
		"resets_at": None, "status": status, "error": error,
	}


def _epoch(text: str) -> str:
	return str(calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M")))


@pytest.fixture()
def env(tmp_path: Path) -> dict:
	fake_bin = tmp_path / "bin"
	fake_bin.mkdir()
	curl = fake_bin / "curl"
	curl.write_text(FAKE_CURL, encoding="utf-8")
	curl.chmod(curl.stat().st_mode | stat.S_IXUSR)
	values = {key: value for key, value in os.environ.items() if not key.startswith(("CLAUDE_", "CHATGPT_", "TG_", "GITHUB_", "ALERT_"))}
	values.update({
		"PATH": f"{fake_bin}:{os.environ['PATH']}",
		"FAKE_CURL_LOG": str(tmp_path / "curl.log"),
		"GITHUB_OUTPUT": str(tmp_path / "output"),
		"TG_BOT_SECRET": "bot-secret-value",
		"TG_ADMIN_CHAT_ID": "4242",
		"CLAUDE_POOL_DAILY_USAGE_GATE": "0.9",
		"GITHUB_SERVER_URL": "https://github.com",
		"GITHUB_REPOSITORY": "shubhodeep1/coding-workflows",
		"GITHUB_RUN_ID": "123456",
		"PYTHONDONTWRITEBYTECODE": "1",
	})
	return {"env": values, "log": tmp_path / "curl.log", "output": tmp_path / "output"}


def _run(env: dict, mode: str, probes: list | None = None, **extra: str) -> subprocess.CompletedProcess:
	values = dict(env["env"], **extra)
	if probes is not None:
		values["CLAUDE_POOL_PROBES"] = json.dumps(probes)
	return subprocess.run(["bash", str(SCRIPT), mode], capture_output=True, text=True, env=values, timeout=60, check=False)


def _outputs(env: dict) -> dict:
	if not env["output"].exists():
		return {}
	return dict(line.split("=", 1) for line in env["output"].read_text(encoding="utf-8").splitlines() if "=" in line)


def _sent_text(env: dict) -> str:
	args = env["log"].read_text(encoding="utf-8").split("\0")
	assert any(arg.startswith("https://api.telegram.org/bot") and arg.endswith("/sendMessage") for arg in args)
	return next(arg for arg in args if arg.startswith("text=")).removeprefix("text=")


# --- claude_engine.py pool-usage ------------------------------------------------


def test_report_lists_every_account_in_one_message() -> None:
	probes = [
		_probe("GAMMA", None, None, status="rejected"),
		_probe("ALPHA", 0.12, 0.48),
		_probe("BETA", 0.97, 0.6),
		_probe("DELTA", None, None, status=None, error="auth_failed"),
		_probe("EPSILON", None, None, status=None, error="probe_failed"),
		_probe("ZETA", None, 0.3),
	]
	report = claude_engine.pool_usage_report(probes, 0.95, now=0)
	assert report == {
		"accounts": 6, "usable": 2, "gated": 2, "auth_failed": 1, "probe_failed": 1,
		"chatgpt_accounts": 0, "chatgpt_alerts": 0,
		"text": "\n".join([
			"Claude pool daily usage: 6 account(s), 2 usable, 2 at or above the 95% gate, 1 with a rejected token, 1 not probed.",
			"ALPHA: 5h 12% (resets in 0.3h), 7d 48% (resets in 0.6h)",
			"BETA: 5h 97% (resets in 0.3h, 1970-01-01 00:16 UTC), 7d 60% (resets in 0.6h)",
			"DELTA: token rejected (auth_failed); rotate CLAUDE_POOL_TOKEN_DELTA",
			"EPSILON: probe failed (probe_failed)",
			"GAMMA: 5h ?, 7d ?, usage limit reached (resets unknown)",
			"ZETA: 5h ?, 7d 30% (resets in 0.6h)",
		]),
	}


def test_report_with_no_probes_still_has_text() -> None:
	report = claude_engine.pool_usage_report([], 0.95)
	assert report["accounts"] == 0
	assert report["text"] == "Claude pool daily usage: no probe results."


def test_pool_usage_cli_reads_the_gate_from_the_config(tmp_path: Path) -> None:
	config = tmp_path / "claude_engine.json"
	config.write_text(json.dumps({"gate_utilization": 0.5}), encoding="utf-8")
	result = subprocess.run(
		[sys.executable, str(REPO_ROOT / "scripts" / "claude_engine.py"), "pool-usage", "--config", str(config)],
		input=json.dumps([_probe("ALPHA", 0.6, 0.1)]), capture_output=True, text=True, timeout=60, check=False,
		env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
	)
	assert result.returncode == 0, result.stderr
	assert "at or above the 50% gate" in json.loads(result.stdout)["text"]


# --- slot ---------------------------------------------------------------------


@pytest.mark.parametrize(
	("now", "extra", "in_slot", "reason"),
	[
		("2026-10-17T00:00", {}, "true", "due"),
		("2026-10-17T23:59", {}, "true", "due"),
		("2026-10-17T03:59", {"CLAUDE_POOL_DAILY_USAGE_HOUR_UTC": "4"}, "false", "before_hour"),
		("2026-10-17T04:00", {"CLAUDE_POOL_DAILY_USAGE_HOUR_UTC": "4"}, "true", "due"),
		("2026-10-17T04:30", {"CLAUDE_POOL_DAILY_USAGE_ENABLED": "false"}, "false", "disabled"),
		("2026-10-17T04:30", {"ALERT_MSG_LEVEL": "silent"}, "false", "silent"),
		("2026-10-17T04:30", {"TG_BOT_SECRET": ""}, "false", "telegram_not_configured"),
		("2026-10-17T09:30", {"CLAUDE_POOL_DAILY_USAGE_HOUR_UTC": "10"}, "false", "before_hour"),
		("2026-10-17T00:30", {"CLAUDE_POOL_DAILY_USAGE_HOUR_UTC": "nonsense"}, "true", "due"),
		("2026-10-17T00:30", {"CLAUDE_POOL_DAILY_USAGE_HOUR_UTC": "24"}, "true", "due"),
		# An oversized value would wrap to hour 4 in 64-bit arithmetic; it falls back to 0.
		("2026-10-17T00:30", {"CLAUDE_POOL_DAILY_USAGE_HOUR_UTC": "18446744073709551620"}, "true", "due"),
		# Leading zeros keep their meaning: 023 is hour 23, not the fallback 0.
		("2026-10-17T22:30", {"CLAUDE_POOL_DAILY_USAGE_HOUR_UTC": "023"}, "false", "before_hour"),
		("2026-10-17T23:00", {"CLAUDE_POOL_DAILY_USAGE_HOUR_UTC": "023"}, "true", "due"),
	],
)
def test_slot(env: dict, now: str, extra: dict, in_slot: str, reason: str) -> None:
	result = _run(env, "slot", CLAUDE_POOL_DAILY_USAGE_NOW=_epoch(now), **extra)
	assert result.returncode == 0, result.stderr
	assert _outputs(env) == {"in_slot": in_slot, "date": "2026-10-17"}
	assert f"CLAUDE_POOL_DAILY_USAGE op=slot in_slot={in_slot} reason={reason} date=2026-10-17" in result.stdout
	assert not env["log"].exists()


# --- send ---------------------------------------------------------------------


def test_send_reaches_telegram_at_the_default_warning_threshold(env: dict) -> None:
	probes = [_probe("BETA", 0.2, 0.1), _probe("ALPHA", 0.95, 0.4)]
	result = _run(env, "send", probes)
	assert result.returncode == 0, result.stderr
	assert "CLAUDE_POOL_DAILY_USAGE op=send accounts=2 usable=1 gated=1 auth_failed=0 probe_failed=0 outcome=sent" in result.stdout
	assert _outputs(env) == {"sent": "true", "deferred": "false"}
	text = _sent_text(env)
	assert text.startswith("📊 Claude pool daily usage: 2 account(s), 1 usable, 1 at or above the 90% gate.\n")
	# The 1970 reset times are in the past, so each note reads "resets now".
	assert "ALPHA: 5h 95% (resets now, 1970-01-01 00:16 UTC), 7d 40% (resets now)\nBETA: 5h 20% (resets now), 7d 10% (resets now)\n" in text
	assert "DEBUG" not in text and "WARNING" not in text
	assert text.endswith("Probed by https://github.com/shubhodeep1/coding-workflows/actions/runs/123456")
	assert "bot-secret-value" not in result.stdout + result.stderr


def test_send_honours_silent(env: dict) -> None:
	result = _run(env, "send", [_probe("ALPHA", 0.1, 0.1)], ALERT_MSG_LEVEL="SILENT")
	assert "outcome=not_delivered" in result.stdout
	assert _outputs(env) == {"sent": "false", "deferred": "false"}
	assert not env["log"].exists()


def test_send_without_probes_names_the_pool_reason(env: dict) -> None:
	result = _run(env, "send", None, CLAUDE_POOL_REASON="broker_refused_workflow_not_allowed")
	assert "accounts=0" in result.stdout and "outcome=sent" in result.stdout
	assert _sent_text(env).startswith(
		"📊 Claude pool daily usage: no probe results (pool: broker_refused_workflow_not_allowed).\n"
	)


def test_send_with_unreadable_probes_still_reports(env: dict) -> None:
	result = _run(env, "send", None, CLAUDE_POOL_PROBES="not json")
	assert result.returncode == 0 and "outcome=sent" in result.stdout
	assert _sent_text(env).startswith("📊 Claude pool daily usage: probe results unreadable.")


# --- send: ChatGPT accounts section (trial plan Phase 4, Refs #8969) ----------


def _chatgpt_status(*accounts: dict) -> str:
	return json.dumps({"accounts": list(accounts), "gate": 0.9})


def _chatgpt_account(name: str, *, outcome: str | None = "ok", weekly: float | None = 0.2, **extra: object) -> dict:
	entry = {
		"account": name, "generation": 1, "last_refresh": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600)),
		"last_outcome": outcome, "usage": {"five_hour": 0.1, "weekly": weekly, "resets": {}}, "usable": True, "reason": None,
	}
	entry.update(extra)
	return entry


def test_send_appends_the_chatgpt_section_after_the_claude_lines(env: dict) -> None:
	status = _chatgpt_status(
		_chatgpt_account("TWO", outcome="auth_failed", auth_json={"tokens": {"refresh_token": "sentinel-refresh"}}),
		_chatgpt_account("ONE"),
	)
	result = _run(env, "send", [_probe("ALPHA", 0.2, 0.1)], CHATGPT_POOL_STATUS=status, CHATGPT_POOL_STATUS_REASON="status")
	assert result.returncode == 0, result.stderr
	assert result.stdout.rstrip().endswith("outcome=sent truncated=false chatgpt_accounts=2 chatgpt_alerts=1")
	text = _sent_text(env)
	claude_line = text.index("ALPHA: 5h 20%")
	section = text.index("\n\nChatGPT accounts: 2 account(s), 2 usable, 1 needing attention.\nONE: 5h 10%, weekly 20%, refreshed 1.0h ago, last outcome ok\n")
	assert claude_line < section
	assert "TWO: 5h 10%, weekly 20%, refreshed 1.0h ago, last outcome auth_failed; login rejected (auth_failed); save a new CHATGPT_POOL_AUTH_TWO" in text
	assert "sentinel-refresh" not in text + result.stdout + result.stderr


def test_send_with_no_chatgpt_accounts_is_unchanged(env: dict) -> None:
	probes = [_probe("ALPHA", 0.2, 0.1)]
	_run(env, "send", probes)
	plain = _sent_text(env)
	result = _run(env, "send", probes, CHATGPT_POOL_STATUS=_chatgpt_status(), CHATGPT_POOL_STATUS_REASON="status")
	assert result.stdout.rstrip().endswith("chatgpt_accounts=0 chatgpt_alerts=0")
	assert _sent_text(env) == plain


@pytest.mark.parametrize(
	("extra", "line"),
	[
		({"CHATGPT_POOL_STATUS": "", "CHATGPT_POOL_STATUS_REASON": "broker_refused_not_found"}, "ChatGPT accounts: unavailable (broker_refused_not_found)."),
		({"CHATGPT_POOL_STATUS": "not json", "CHATGPT_POOL_STATUS_REASON": "status"}, "ChatGPT accounts: unavailable (status_invalid)."),
	],
)
def test_send_shows_an_unavailable_chatgpt_line(env: dict, extra: dict, line: str) -> None:
	result = _run(env, "send", [_probe("ALPHA", 0.2, 0.1)], **extra)
	assert result.returncode == 0 and "outcome=sent" in result.stdout
	text = _sent_text(env)
	assert text.startswith("📊 Claude pool daily usage: 1 account(s), 1 usable.\n")
	assert f"\n\n{line}\nProbed by " in text


def test_send_without_probes_keeps_the_pool_reason_on_the_claude_headline(env: dict) -> None:
	result = _run(env, "send", [], CLAUDE_POOL_REASON="not_probed", CHATGPT_POOL_STATUS="", CHATGPT_POOL_STATUS_REASON="broker_unavailable_503")
	assert result.returncode == 0 and "outcome=sent" in result.stdout
	text = _sent_text(env)
	assert text.startswith("📊 Claude pool daily usage: no probe results (pool: not_probed).\n\nChatGPT accounts: unavailable (broker_unavailable_503).\n")
	assert "(broker_unavailable_503) (pool:" not in text


def test_unreadable_claude_probes_still_send_with_a_chatgpt_status(env: dict) -> None:
	result = _run(env, "send", None, CLAUDE_POOL_PROBES="not json", CHATGPT_POOL_STATUS=_chatgpt_status(_chatgpt_account("ONE")))
	assert result.returncode == 0 and "outcome=sent" in result.stdout
	assert result.stdout.rstrip().endswith("chatgpt_accounts=0 chatgpt_alerts=0")
	assert _sent_text(env).startswith("📊 Claude pool daily usage: probe results unreadable.")


def test_send_with_an_oversized_chatgpt_status_reports_it_unavailable(env: dict) -> None:
	status = json.dumps({"accounts": [], "pad": "x" * 100_001})
	result = _run(env, "send", [_probe("ALPHA", 0.2, 0.1)], CHATGPT_POOL_STATUS=status, CHATGPT_POOL_STATUS_REASON="status")
	assert result.returncode == 0 and "outcome=sent" in result.stdout
	text = _sent_text(env)
	assert text.startswith("📊 Claude pool daily usage: 1 account(s), 1 usable.\n")
	assert "\n\nChatGPT accounts: unavailable (status_too_large).\n" in text


def test_send_with_a_skipped_chatgpt_read_has_no_chatgpt_section(env: dict) -> None:
	# Refs #11323: with the slot off (or the variable false) the workflow passes
	# an empty status and an empty reason.
	probes = [_probe("ALPHA", 0.2, 0.1)]
	_run(env, "send", probes)
	plain = _sent_text(env)
	result = _run(env, "send", probes, CHATGPT_POOL_STATUS="", CHATGPT_POOL_STATUS_REASON="")
	assert result.returncode == 0 and "outcome=sent" in result.stdout
	assert result.stdout.rstrip().endswith("chatgpt_accounts=0 chatgpt_alerts=0")
	text = _sent_text(env)
	assert "ChatGPT" not in text and text == plain


# --- send: deferral on a temporary broker refusal (Refs #9990) -----------------


@pytest.mark.parametrize("reason", ["broker_refused_workflow_sha_unverifiable", "broker_unavailable_503"])
def test_send_defers_a_temporary_broker_refusal_inside_the_window(env: dict, reason: str) -> None:
	result = _run(
		env, "send", [], CLAUDE_POOL_REASON=reason,
		CLAUDE_POOL_DAILY_USAGE_HOUR_UTC="0", CLAUDE_POOL_DAILY_USAGE_NOW=_epoch("2026-11-23T00:15"),
	)
	assert result.returncode == 0, result.stderr
	assert _outputs(env) == {"sent": "false", "deferred": "true"}
	assert f"CLAUDE_POOL_DAILY_USAGE op=send accounts=0 usable=0 gated=0 auth_failed=0 probe_failed=0 outcome=deferred reason={reason} truncated=false" in result.stdout
	assert not env["log"].exists()


@pytest.mark.parametrize(
	("hour_utc", "now", "probes", "reason", "extra"),
	[
		# The window (default 2 hours) has passed.
		("0", "2026-11-23T02:10", [], "broker_refused_workflow_sha_unverifiable", {}),
		# The window is capped at hour 23, so the day's report still goes out.
		("22", "2026-11-23T23:05", [], "broker_refused_workflow_sha_unverifiable", {}),
		# Before the slot hour (a late job for yesterday's slot) never defers.
		("6", "2026-11-23T00:03", [], "broker_unavailable_503", {}),
		# Deferral disabled.
		("0", "2026-11-23T00:15", [], "broker_refused_workflow_sha_unverifiable", {"CLAUDE_POOL_DAILY_USAGE_RETRY_HOURS": "0"}),
		# A reason that is not a temporary broker answer.
		("0", "2026-11-23T00:15", [], "no_accounts", {}),
		# Probes present.
		("0", "2026-11-23T00:15", [_probe("ALPHA", 0.2, 0.1)], "broker_refused_workflow_sha_unverifiable", {}),
	],
)
def test_send_does_not_defer(env: dict, hour_utc: str, now: str, probes: list, reason: str, extra: dict) -> None:
	result = _run(
		env, "send", probes, CLAUDE_POOL_REASON=reason,
		CLAUDE_POOL_DAILY_USAGE_HOUR_UTC=hour_utc, CLAUDE_POOL_DAILY_USAGE_NOW=_epoch(now), **extra,
	)
	assert result.returncode == 0, result.stderr
	assert "outcome=sent" in result.stdout and "outcome=deferred" not in result.stdout
	assert _outputs(env) == {"sent": "true", "deferred": "false"}
	assert env["log"].exists()


@pytest.mark.parametrize("retry_hours", ["abc", "24", "9223372036854775808"])
def test_send_invalid_retry_hours_falls_back_to_two(env: dict, retry_hours: str) -> None:
	common = {"CLAUDE_POOL_REASON": "broker_refused_workflow_sha_unverifiable", "CLAUDE_POOL_DAILY_USAGE_HOUR_UTC": "0", "CLAUDE_POOL_DAILY_USAGE_RETRY_HOURS": retry_hours}
	inside = _run(env, "send", [], CLAUDE_POOL_DAILY_USAGE_NOW=_epoch("2026-11-23T01:30"), **common)
	assert "::warning::CLAUDE_POOL_DAILY_USAGE op=send reason=retry_hours_invalid; using 2" in inside.stdout
	assert "outcome=deferred" in inside.stdout
	assert not env["log"].exists()
	env["output"].unlink()
	after = _run(env, "send", [], CLAUDE_POOL_DAILY_USAGE_NOW=_epoch("2026-11-23T02:00"), **common)
	assert "outcome=sent" in after.stdout
	assert _outputs(env) == {"sent": "true", "deferred": "false"}


def test_send_zero_padded_retry_hours_keeps_its_value(env: dict) -> None:
	# 003 means 3 hours, like a zero-padded CLAUDE_POOL_DAILY_USAGE_HOUR_UTC, not the fallback 2.
	result = _run(
		env, "send", [], CLAUDE_POOL_REASON="broker_refused_workflow_sha_unverifiable",
		CLAUDE_POOL_DAILY_USAGE_HOUR_UTC="0", CLAUDE_POOL_DAILY_USAGE_RETRY_HOURS="003",
		CLAUDE_POOL_DAILY_USAGE_NOW=_epoch("2026-11-23T02:30"),
	)
	assert "retry_hours_invalid" not in result.stdout
	assert "outcome=deferred" in result.stdout
	assert _outputs(env) == {"sent": "false", "deferred": "true"}


def test_unknown_mode_never_fails(env: dict) -> None:
	result = _run(env, "bogus")
	assert result.returncode == 0
	assert not env["log"].exists()


# --- wiring -------------------------------------------------------------------


def test_orchestrate_poll_wiring() -> None:
	workflow = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml").read_text(encoding="utf-8"))
	poll = workflow["jobs"]["poll"]
	steps = {step.get("id"): step for step in poll["steps"] if step.get("id")}
	slot, seen = steps["pool_daily_slot"], steps["pool_daily_seen"]
	assert slot["if"] == "github.repository == 'shubhodeep1/coding-workflows'"
	assert slot["run"] == "bash .codex-workflow-src/scripts/claude_pool_daily_usage.sh slot"
	assert slot["env"]["CLAUDE_POOL_DAILY_USAGE_HOUR_UTC"] == "${{ vars.CLAUDE_POOL_DAILY_USAGE_HOUR_UTC || '0' }}"
	assert slot["env"]["CLAUDE_POOL_DAILY_USAGE_ENABLED"] == "${{ vars.CLAUDE_POOL_DAILY_USAGE_ENABLED || 'true' }}"
	assert seen["uses"].startswith("actions/cache/restore@") and seen["with"]["lookup-only"] is True
	order = [step.get("id") for step in poll["steps"]]
	assert order.index("claude_pool") < order.index("pool_daily_slot") < order.index("pool_daily_seen")
	assert "steps.pool_daily_seen.outputs.cache-hit != 'true'" in poll["outputs"]["claude_pool_daily_due"]
	assert "steps.pool_daily_seen.outcome == 'success'" in poll["outputs"]["claude_pool_daily_due"]

	job = workflow["jobs"]["claude_pool_daily_usage"]
	assert job["needs"] == "poll"
	assert "needs.poll.outputs.claude_pool_daily_due == 'true'" in job["if"]
	job_steps = {step.get("id"): step for step in job["steps"] if step.get("id")}
	recheck, send = job_steps["pool_daily_recheck"], job_steps["pool_daily_send"]
	save = next(step for step in job["steps"] if str(step.get("uses", "")).startswith("actions/cache/save@"))
	key = "claude-pool-daily-usage-v1-${{ needs.poll.outputs.claude_pool_daily_date }}"
	assert recheck["with"]["key"] == save["with"]["key"] == key
	assert seen["with"]["key"] == "claude-pool-daily-usage-v1-${{ steps.pool_daily_slot.outputs.date }}"
	assert seen["with"]["path"] == recheck["with"]["path"] == save["with"]["path"]
	assert job_steps["claude_pool"]["uses"] == "./.github/actions/claude-pool-token"
	assert send["run"] == "bash scripts/claude_pool_daily_usage.sh send"
	assert send["env"]["CLAUDE_POOL_PROBES"] == "${{ steps.claude_pool.outputs.probes || '[]' }}"
	assert save["if"] == "steps.pool_daily_send.outputs.sent == 'true'"
	# GH_TOKEN lets a relay-fallback report be captured (#11951).
	assert send["env"]["GH_TOKEN"] == "${{ secrets.GH_PAT }}"
	assert "ALERT_INBOX_CAPTURE_OPT_OUT" not in send["env"]
	others = [step for step in job["steps"] if step is not send and "uses" not in step]
	for step in others:
		assert "GH_TOKEN" not in (step.get("env") or {}), step.get("name")
	# Deferral window (issue #9990): the send step reads the slot hour and retry hours.
	assert send["env"]["CLAUDE_POOL_DAILY_USAGE_HOUR_UTC"] == "${{ vars.CLAUDE_POOL_DAILY_USAGE_HOUR_UTC || '0' }}"
	assert send["env"]["CLAUDE_POOL_DAILY_USAGE_RETRY_HOURS"] == "${{ vars.CLAUDE_POOL_DAILY_USAGE_RETRY_HOURS || '2' }}"
	# ChatGPT reviewer slot gate (Refs #11323): resolved from this checkout's
	# trusted config right before the status read.
	order = [step.get("id") for step in job["steps"]]
	assert order.index("claude_pool") < order.index("chatgpt_report_slot") < order.index("chatgpt_pool_status") < order.index("pool_daily_send")
	slot_run = job_steps["chatgpt_report_slot"]["run"]
	assert "python3 scripts/claude_engine.py chatgpt-slot" in slot_run
	assert "--config .github/ai/chatgpt_pool.json" in slot_run
	assert "steps.chatgpt_report_slot.outputs.chatgpt_slot == 'true'" in job_steps["chatgpt_pool_status"]["if"]


def test_ci_runs_this_file() -> None:
	ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
	assert "tests/test_claude_pool_daily_usage.py" in ci
