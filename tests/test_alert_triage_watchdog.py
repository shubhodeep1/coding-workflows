"""Tests for scripts/alert_triage_watchdog.sh and its step in
.github/workflows/workflow-log-analysis.yml (alert triage plan Phase 5,
decision Q11, Refs #9394).

Each test runs the real script with fake `gh` and `curl` on PATH and a local
bare repository as the `ai/alert-inbox` origin: a stale run, no success in the
last 5 runs, a stale inbox, both stale, a healthy state, the skip cases
(switch off, workflow missing), fail-open reads and the workflow step contract.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "alert_triage_watchdog.sh"
WLA_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "workflow-log-analysis.yml"
SELF = "shubhodeep1/coding-workflows"
FAKE_TOKEN = "ghs_watchdogtesttoken0123456789"

FAKE_GH = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "${FAKE_LOG_DIR}/gh.log"
[ "${FAKE_GH_FAIL:-false}" = "true" ] && { echo "boom" >&2; exit 1; }
cat "${FAKE_LOG_DIR}/runs.json"
"""

FAKE_CURL = r"""#!/usr/bin/env bash
printf '%s\n---END---\n' "$*" >> "${FAKE_LOG_DIR}/curl.log"
echo '{"ok":true,"result":{"message_id":42}}'
"""


def _now() -> datetime.datetime:
	return datetime.datetime.now(datetime.timezone.utc)


def _iso(moment: datetime.datetime) -> str:
	return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _git(cwd: Path, *args: str) -> None:
	env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"}
	subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env)


def _record(record_id: str, captured: datetime.datetime) -> dict:
	return {
		"captured_at": captured.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "id": record_id, "job": "review", "level": "ERROR",
		"message": "secret alert text", "release_sha": "", "run_id": "501",
		"run_url": "https://github.com/shubhodeep1/consumer/actions/runs/501", "sent_to_telegram": True,
		"source_repo": "shubhodeep1/consumer", "workflow": "AI Review",
	}


class Harness:
	def __init__(self, tmp: Path, *, workflow: bool = True) -> None:
		self.tmp = tmp
		self.logs = tmp / "logs"
		self.logs.mkdir()
		self.bin = tmp / "bin"
		self.bin.mkdir()
		for name, body in (("gh", FAKE_GH), ("curl", FAKE_CURL)):
			path = self.bin / name
			path.write_text(body, encoding="utf-8")
			path.chmod(0o755)
		self.workflow = tmp / "alert-triage.yml"
		if workflow:
			self.workflow.write_text("name: Alert Triage\n", encoding="utf-8")
		self.remote = tmp / "remote.git"
		self.scratch = tmp / "scratch"
		self.runs([])

	def runs(self, runs: list[dict]) -> None:
		(self.logs / "runs.json").write_text(json.dumps({"total_count": len(runs), "workflow_runs": runs}), encoding="utf-8")

	def success_runs(self, hours_ago: float) -> None:
		self.runs([
			{"id": 2, "conclusion": "failure", "updated_at": _iso(_now() - datetime.timedelta(hours=0.5))},
			{"id": 1, "conclusion": "success", "updated_at": _iso(_now() - datetime.timedelta(hours=hours_ago))},
		])

	def inbox(self, records: list[tuple[str, float]], done: list[str]) -> None:
		work = self.tmp / "inbox-work"
		_git(self.tmp, "init", "-q", "--bare", str(self.remote))
		_git(self.tmp, "init", "-q", str(work))
		(work / "README").write_text("inbox\n", encoding="utf-8")
		for record_id, hours_ago in records:
			captured = _now() - datetime.timedelta(hours=hours_ago)
			path = work / "inbox" / captured.strftime("%Y/%m/%d/%H") / f"{record_id}.json"
			path.parent.mkdir(parents=True, exist_ok=True)
			path.write_text(json.dumps(_record(record_id, captured)), encoding="utf-8")
		for key in done:
			marker = work / "done" / key
			marker.parent.mkdir(parents=True, exist_ok=True)
			marker.write_text("{}\n", encoding="utf-8")
		_git(work, "add", "-A")
		_git(work, "commit", "-q", "-m", "inbox")
		_git(work, "push", "-q", str(self.remote), "HEAD:refs/heads/ai/alert-inbox")

	def run(self, **extra: str) -> subprocess.CompletedProcess:
		env = {
			"PATH": f"{self.bin}:{os.environ['PATH']}",
			"HOME": str(self.tmp),
			"FAKE_LOG_DIR": str(self.logs),
			"ALERT_TRIAGE_ENABLED": "true",
			"ALERT_TRIAGE_WATCHDOG_WORKFLOW_FILE": str(self.workflow),
			"ALERT_TRIAGE_WATCHDOG_REMOTE_URL": str(self.remote),
			"ALERT_TRIAGE_WATCHDOG_DIR": str(self.scratch),
			"GITHUB_REPOSITORY": SELF,
			"GITHUB_RUN_ID": "777",
			"GH_TOKEN": FAKE_TOKEN,
			"GH_RETRY_MAX_ATTEMPTS": "1",
			"TG_BOT_SECRET": "dummy-bot",
			"TG_ADMIN_CHAT_ID": "123",
			# Alert relay (Phase 2) off: these cases count direct sends;
			# tests/test_alert_relay_senders.py covers the relay path.
			"ALERT_RELAY_URL": "off",
			"GIT_CONFIG_NOSYSTEM": "1",
		}
		for key, value in extra.items():
			if value is None:
				env.pop(key, None)
			else:
				env[key] = value
		return subprocess.run(["bash", str(SCRIPT)], cwd=self.tmp, env=env, capture_output=True, text=True, timeout=120)

	def log(self, name: str) -> str:
		path = self.logs / name
		return path.read_text(encoding="utf-8") if path.exists() else ""

	def send_calls(self) -> list[str]:
		return [call for call in self.log("curl.log").split("\n---END---\n") if "sendMessage" in call]


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
	return Harness(tmp_path)


def _result(stdout: str) -> str:
	lines = [line for line in stdout.splitlines() if line.startswith("ALERT_TRIAGE_WATCHDOG result ")]
	assert len(lines) == 1, stdout
	return lines[0]


def test_stale_run_sends_one_direct_error(harness: Harness) -> None:
	harness.success_runs(5)
	harness.inbox([("a" * 32, 1)], ["a" * 32])
	proc = harness.run()
	assert proc.returncode == 0, proc.stderr
	assert "outcome=stale stale_run=true stale_inbox=false alert=sent" in _result(proc.stdout)
	assert "ALERT_TRIAGE_WATCHDOG runs outcome=ok last_success=" in proc.stdout
	sends = harness.send_calls()
	assert len(sends) == 1
	assert "ERROR" in sends[0] and "STALE runs" in sends[0] and "threshold 3 h" in sends[0]
	# The only record is done: the inbox line says so instead of "0 ... oldest none h".
	assert "Inbox: no unprocessed records." in sends[0] and "oldest none h" not in sends[0]
	assert "actions/runs/777" in sends[0]
	assert "secret alert text" not in harness.log("curl.log")
	# Direct send: no alert inbox capture dispatch.
	assert "dispatches" not in harness.log("curl.log") + harness.log("gh.log")
	# The scratch clone is removed.
	assert list(harness.scratch.iterdir()) == []


def test_no_success_in_last_five_runs_is_stale(harness: Harness) -> None:
	harness.runs([{"id": n, "conclusion": "failure", "updated_at": _iso(_now() - datetime.timedelta(hours=n))} for n in range(5)])
	harness.inbox([], [])
	proc = harness.run()
	assert proc.returncode == 0
	assert "runs outcome=ok last_success=none age_hours=none" in proc.stdout
	assert "stale_run=true" in _result(proc.stdout)
	sends = harness.send_calls()
	assert len(sends) == 1
	assert "no success in the last 5" in sends[0]


def test_runs_read_failed_with_stale_inbox_says_read_failed(harness: Harness) -> None:
	harness.inbox([("b" * 32, 4)], [])
	proc = harness.run(FAKE_GH_FAIL="true")
	assert proc.returncode == 0
	assert "stale_run=false stale_inbox=true alert=sent" in _result(proc.stdout)
	sends = harness.send_calls()
	assert len(sends) == 1
	assert "Runs: read failed" in sends[0] and "unknown h ago" not in sends[0]


def test_inbox_read_failed_with_stale_run_says_read_failed(harness: Harness) -> None:
	# No bare repository at the remote URL: the inbox fetch fails.
	harness.success_runs(5)
	proc = harness.run()
	assert proc.returncode == 0
	assert "stale_run=true stale_inbox=false alert=sent" in _result(proc.stdout)
	sends = harness.send_calls()
	assert len(sends) == 1
	assert "Inbox: read unavailable" in sends[0] and "0 unprocessed" not in sends[0]


def test_stale_inbox_sends_one_message(harness: Harness) -> None:
	harness.success_runs(1)
	harness.inbox([("b" * 32, 4), ("c" * 32, 0.2)], [])
	proc = harness.run()
	assert proc.returncode == 0
	assert "inbox outcome=ok unprocessed=2 oldest_age_hours=4." in proc.stdout
	assert "outcome=stale stale_run=false stale_inbox=true alert=sent" in _result(proc.stdout)
	sends = harness.send_calls()
	assert len(sends) == 1
	assert "STALE inbox" in sends[0]


def test_both_stale_sends_exactly_one_message(harness: Harness) -> None:
	harness.success_runs(6)
	harness.inbox([("d" * 32, 5)], [])
	proc = harness.run()
	assert proc.returncode == 0
	assert "stale_run=true stale_inbox=true alert=sent" in _result(proc.stdout)
	sends = harness.send_calls()
	assert len(sends) == 1
	assert "STALE runs" in sends[0] and "STALE inbox" in sends[0]


def test_healthy_sends_nothing(harness: Harness) -> None:
	harness.success_runs(1)
	harness.inbox([("e" * 32, 5), ("f" * 32, 0.5)], ["e" * 32])
	proc = harness.run()
	assert proc.returncode == 0
	assert "inbox outcome=ok unprocessed=1 oldest_age_hours=0.5" in proc.stdout
	assert "outcome=healthy stale_run=false stale_inbox=false alert=none" in _result(proc.stdout)
	assert harness.log("curl.log") == ""


@pytest.mark.parametrize("value", [None, "false", "FALSE", ""])
def test_skip_when_switch_off(harness: Harness, value: str | None) -> None:
	harness.success_runs(10)
	proc = harness.run(ALERT_TRIAGE_ENABLED=value)
	assert proc.returncode == 0
	assert proc.stdout.strip() == "ALERT_TRIAGE_WATCHDOG skip reason=disabled"
	assert harness.log("gh.log") == ""
	assert harness.log("curl.log") == ""
	assert not harness.scratch.exists()


def test_skip_when_workflow_missing(tmp_path: Path) -> None:
	harness = Harness(tmp_path, workflow=False)
	harness.success_runs(10)
	proc = harness.run()
	assert proc.returncode == 0
	assert proc.stdout.strip() == "ALERT_TRIAGE_WATCHDOG skip reason=no_workflow"
	assert harness.log("gh.log") == ""
	assert not harness.scratch.exists()


def test_read_failures_fail_open_without_paging(harness: Harness) -> None:
	# No bare repository exists at the remote URL and gh fails.
	proc = harness.run(FAKE_GH_FAIL="true")
	assert proc.returncode == 0
	assert "runs outcome=failed last_success=none age_hours=unknown" in proc.stdout
	assert "inbox outcome=unavailable unprocessed=0 oldest_age_hours=none" in proc.stdout
	assert "outcome=healthy stale_run=false stale_inbox=false alert=none" in _result(proc.stdout)
	assert harness.log("curl.log") == ""


def test_exactly_one_runs_call_and_no_token_on_argv(harness: Harness) -> None:
	harness.success_runs(1)
	harness.inbox([], [])
	proc = harness.run()
	assert proc.returncode == 0
	calls = harness.log("gh.log").splitlines()
	assert calls == [f"api repos/{SELF}/actions/workflows/alert-triage.yml/runs?per_page=5"]
	assert FAKE_TOKEN not in proc.stdout + proc.stderr + harness.log("gh.log")


def test_telegram_unconfigured_is_logged(harness: Harness) -> None:
	harness.success_runs(5)
	harness.inbox([], [])
	proc = harness.run(TG_BOT_SECRET=None)
	assert proc.returncode == 0
	assert "alert=telegram_unconfigured" in _result(proc.stdout)
	assert harness.log("curl.log") == ""


def test_bad_stale_hours_falls_back_to_three(harness: Harness) -> None:
	harness.success_runs(2)
	harness.inbox([], [])
	proc = harness.run(ALERT_TRIAGE_WATCHDOG_STALE_HOURS="0")
	assert "ALERT_TRIAGE_WATCHDOG config reason=bad_stale_hours" in proc.stdout
	assert "outcome=healthy" in _result(proc.stdout)
	proc = harness.run(ALERT_TRIAGE_WATCHDOG_STALE_HOURS="1")
	assert "config reason" not in proc.stdout
	assert "stale_run=true" in _result(proc.stdout)


def test_bad_repository_fails_open(harness: Harness) -> None:
	proc = harness.run(GITHUB_REPOSITORY="bad repo;rm")
	assert proc.returncode == 0
	assert "ALERT_TRIAGE_WATCHDOG error reason=bad_run_context" in proc.stdout
	assert harness.log("gh.log") == ""


def _collect_logs_steps() -> str:
	text = WLA_WORKFLOW.read_text(encoding="utf-8")
	start = text.index("\n  collect-logs:\n")
	end = text.index("\n  weekly-retro:\n")
	return text[start:end]


def _step(job: str, name: str) -> str:
	start = job.index(f"      - name: {name}\n")
	nxt = job.find("\n      - name: ", start + 1)
	# A blank line also ends the step, so the comment block of the next
	# (issue/PR audit) step is not counted as part of this one.
	blank = job.find("\n\n", start + 1)
	ends = [pos for pos in (nxt, blank) if pos != -1]
	return job[start:min(ends)] if ends else job[start:]


def test_workflow_step_contract() -> None:
	job = _collect_logs_steps()
	step = _step(job, "Alert triage watchdog")
	assert "        id: alert_triage_watchdog\n" in step
	assert "        continue-on-error: true\n" in step
	assert "        timeout-minutes: 5\n" in step
	assert "          ALERT_TRIAGE_ENABLED: ${{ vars.ALERT_TRIAGE_ENABLED || 'false' }}\n" in step
	assert "          ALERT_TRIAGE_WATCHDOG_STALE_HOURS: ${{ vars.ALERT_TRIAGE_WATCHDOG_STALE_HOURS || '3' }}\n" in step
	assert "          GH_TOKEN: ${{ github.token }}\n" in step
	assert "TG_BOT_SECRET: ${{ secrets.TG_BOT_SECRET }}" in step
	assert "GH_PAT" not in step
	run_line = next(line for line in step.splitlines() if line.strip().startswith("run:"))
	assert run_line.strip() == "run: bash scripts/alert_triage_watchdog.sh"
	assert "${{" not in run_line
	if_line = next(line for line in step.splitlines() if line.strip().startswith("if:"))
	assert "!cancelled()" in if_line
	assert "github.event.schedule == '0 6 * * *'" in if_line
	# After the stage switch steps and before the issue/PR audit steps (#10153),
	# which follow it in the same job.
	assert job.index("      - name: Record today's stage switch alert\n") < job.index("      - name: Alert triage watchdog\n")
	assert job.index("      - name: Alert triage watchdog\n") < job.index("      - name: Install Claude Code CLI\n")
	assert re.search(r"^\t", step, re.MULTILINE) is None
