"""scripts/runner_scaler_health_probe.sh: state transitions and alert gating.

A fake `curl` on PATH returns the HTTP code from FAKE_HTTP_CODE, and a fake
tg_helpers.sh (copied next to the script) records sends instead of calling
Telegram.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "runner_scaler_health_probe.sh"
URL = "https://runner-scaler.example.test/healthz"


@pytest.fixture()
def env_dir(tmp_path: Path) -> Path:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	curl = bin_dir / "curl"
	curl.write_text("#!/usr/bin/env bash\necho call >> \"$FAKE_CURL_LOG\"\nprintf '%s' \"${FAKE_HTTP_CODE:-200}\"\n")
	curl.chmod(0o755)
	scripts = tmp_path / "scripts"
	scripts.mkdir()
	shutil.copy(SCRIPT, scripts / SCRIPT.name)
	(scripts / "tg_helpers.sh").write_text(
		"tg_alert_configured() { [ -z \"${FAKE_TG_SUPPRESS:-}\" ]; }\n"
		"tg_send_msg_direct() { printf '%s|%s\\n' \"$2\" \"$1\" >> \"$FAKE_TG_LOG\"; "
		"[ -n \"${FAKE_TG_FAIL:-}\" ] || printf '42'; }\n"
	)
	return tmp_path


def run(d: Path, prev: str | None, code: str, tg: bool = True, **extra: str) -> tuple[subprocess.CompletedProcess, str, list[str], int]:
	state = d / "state"
	if prev is None:
		state.unlink(missing_ok=True)
	else:
		state.write_text(prev + "\n")
	for name in ("tg.log", "curl.log"):
		(d / name).unlink(missing_ok=True)
	env = {
		"PATH": f"{d / 'bin'}:{os.environ['PATH']}",
		"RUNNER_SCALER_HEALTH_URL": URL,
		"PROBE_STATE_FILE": str(state),
		"PROBE_RETRY_DELAY": "0",
		"FAKE_HTTP_CODE": code,
		"FAKE_TG_LOG": str(d / "tg.log"),
		"FAKE_CURL_LOG": str(d / "curl.log"),
	}
	if tg:
		env.update(TG_BOT_SECRET="x", TG_ADMIN_CHAT_ID="1")
	env.update(extra)
	proc = subprocess.run(["bash", str(d / "scripts" / SCRIPT.name)], env=env, capture_output=True, text=True)
	sends = (d / "tg.log").read_text().splitlines() if (d / "tg.log").exists() else []
	calls = len((d / "curl.log").read_text().splitlines()) if (d / "curl.log").exists() else 0
	return proc, state.read_text().strip() if state.exists() else "", sends, calls


def test_up_stays_up_sends_nothing(env_dir: Path) -> None:
	proc, state, sends, calls = run(env_dir, "up", "200")
	assert proc.returncode == 0
	assert state == "up" and sends == [] and calls == 1
	assert "outcome=up prev=up change=none http=200 attempts=1 alert=none" in proc.stdout


def test_missing_state_counts_as_up(env_dir: Path) -> None:
	proc, state, sends, _ = run(env_dir, None, "200")
	assert state == "up" and sends == []
	assert "prev=up" in proc.stdout


def test_up_to_down_alerts_once_critical(env_dir: Path) -> None:
	proc, state, sends, calls = run(env_dir, "up", "503")
	assert proc.returncode == 0
	assert state == "down" and calls == 3
	assert len(sends) == 1 and sends[0].startswith("CRITICAL|runner-scaler is DOWN")
	assert "HTTP 503" in sends[0]
	assert "outcome=down prev=up change=down http=503 attempts=3 alert=sent" in proc.stdout


def test_down_stays_down_does_not_repeat(env_dir: Path) -> None:
	proc, state, sends, _ = run(env_dir, "down", "000")
	assert state == "down" and sends == []
	assert "change=none" in proc.stdout and proc.returncode == 0


def test_down_to_up_sends_recovery(env_dir: Path) -> None:
	proc, state, sends, _ = run(env_dir, "down", "200")
	assert state == "up"
	assert len(sends) == 1 and sends[0].startswith("WARNING|runner-scaler recovered")
	assert "change=recovered" in proc.stdout and "alert=sent" in proc.stdout


def test_without_telegram_only_logs(env_dir: Path) -> None:
	proc, state, sends, _ = run(env_dir, "up", "502", tg=False)
	assert state == "down" and sends == []
	assert "alert=unconfigured" in proc.stdout


def test_failed_send_is_reported(env_dir: Path) -> None:
	proc, _, sends, _ = run(env_dir, "up", "500", FAKE_TG_FAIL="1")
	assert len(sends) == 1 and "alert=failed" in proc.stdout and proc.returncode == 0


def test_failed_down_alert_keeps_prev_state_for_retry(env_dir: Path) -> None:
	proc, state, _, _ = run(env_dir, "up", "503", FAKE_TG_FAIL="1")
	assert "outcome=down prev=up change=down" in proc.stdout and "alert=failed" in proc.stdout
	assert state == "up"


def test_failed_recovery_alert_keeps_prev_state_for_retry(env_dir: Path) -> None:
	proc, state, _, _ = run(env_dir, "down", "200", FAKE_TG_FAIL="1")
	assert "change=recovered" in proc.stdout and "alert=failed" in proc.stdout
	assert state == "down"


def test_suppressed_alert_saves_new_state(env_dir: Path) -> None:
	proc, state, sends, _ = run(env_dir, "up", "503", FAKE_TG_SUPPRESS="1")
	assert sends == [] and "alert=suppressed" in proc.stdout
	assert state == "down"


def test_garbage_state_counts_as_up(env_dir: Path) -> None:
	proc, _, sends, _ = run(env_dir, "weird", "503")
	assert "prev=up change=down" in proc.stdout and len(sends) == 1


@pytest.mark.parametrize(
	"extra",
	[
		{"RUNNER_SCALER_HEALTH_URL": "http://insecure.example/healthz"},
		{"PROBE_STATE_FILE": ""},
		{"PROBE_ATTEMPTS": "x"},
	],
)
def test_config_invalid_exits_2(env_dir: Path, extra: dict[str, str]) -> None:
	proc, _, sends, _ = run(env_dir, "up", "503", **extra)
	assert proc.returncode == 2 and "outcome=config_invalid" in proc.stdout and sends == []
