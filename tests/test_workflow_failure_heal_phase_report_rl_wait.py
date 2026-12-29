#!/usr/bin/env python3
"""Bounded rate-limit wait in scripts/workflow_failure_heal_phase_report.sh.

Issue #12395 (run 52219061532): the heal-report job hit its 10-minute timeout
because the reporter's issue, identity and comment reads went through
``gh_retry``, which waits out a primary rate limit (up to about 600 s) without
honouring ``GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS``. The reads now use
``gh_api_retry --idempotent`` with that cap set, for those calls only, to
``WORKFLOW_HEAL_REPORT_RL_MAX_WAIT_SECS`` (default 240), so a long wait gives
up and the reporter skips with exit 0 instead of outlasting the job.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
REPORTER = SCRIPTS_DIR / "workflow_failure_heal_phase_report.sh"
HEAL_PY = SCRIPTS_DIR / "workflow_failure_heal.py"
SOURCE_REPO = "octo-org/consumer-app"
CAPPED_READ = 'GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS="${HEAL_PHASE_REPORT_RL_MAX_WAIT}" gh_api_retry --idempotent --method GET'
DISPATCH_CALL = 'gh_retry gh api -X POST "repos/${UPSTREAM_REPO}/dispatches"'
ELAPSED_TAIL = re.compile(r"elapsed_s=\d+$")

ISSUE = {
	"number": 42,
	"title": "Add retries to the poller",
	"body": "body",
	"state": "open",
	"html_url": f"https://github.com/{SOURCE_REPO}/issues/42",
	"labels": [{"name": "ai:clarification"}],
}

# Each call is appended to $FAKE_GH_DIR/calls.log. The issue read is served
# from $FAKE_GH_DIR/issue.<attempt>.{stdout,stderr,rc}; the highest planned
# attempt repeats. Other endpoints are answered inline.
FAKE_GH = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "${FAKE_GH_DIR}/calls.log"
args=" $* "
case "${args}" in
	*" -X POST "*dispatches*)
		cat > /dev/null
		exit 0
		;;
	*"/issues/42/comments"*)
		exit 0
		;;
	*"/issues/42 "*)
		count_file="${FAKE_GH_DIR}/issue.count"
		n=$(( $(cat "${count_file}" 2>/dev/null || echo 0) + 1 ))
		echo "${n}" > "${count_file}"
		step="${n}"
		while [ "${step}" -gt 1 ] && [ ! -e "${FAKE_GH_DIR}/issue.${step}.rc" ]; do
			step=$(( step - 1 ))
		done
		cat "${FAKE_GH_DIR}/issue.${step}.stdout" 2>/dev/null || true
		cat "${FAKE_GH_DIR}/issue.${step}.stderr" >&2 2>/dev/null || true
		exit "$(cat "${FAKE_GH_DIR}/issue.${step}.rc")"
		;;
	*" user "*)
		if [ "$2" = "-i" ]; then
			printf 'HTTP/2.0 200 OK\r\n\r\n'
		fi
		printf '{"login": "workflow-bot"}'
		exit 0
		;;
esac
echo "fake gh: unhandled call" >&2
exit 1
"""

FAKE_SLEEP = r"""#!/usr/bin/env bash
printf '%s\n' "$1" >> "${FAKE_GH_DIR}/sleep.log"
exit 0
"""


def _headers(status: str, extra: dict[str, str] | None = None) -> str:
	lines = [f"HTTP/2.0 {status}"]
	for name, value in (extra or {}).items():
		lines.append(f"{name}: {value}")
	return "\r\n".join(lines) + "\r\n\r\n"


def _primary_limit(reset: int) -> tuple[str, str, int]:
	return (
		_headers("403 Forbidden", {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset), "x-ratelimit-resource": "core"})
		+ '{"message":"API rate limit exceeded"}',
		"gh: API rate limit exceeded for user ID 1. (HTTP 403)\n",
		1,
	)


def _issue_ok(with_headers: bool) -> tuple[str, str, int]:
	body = json.dumps(ISSUE)
	return ((_headers("200 OK") + body) if with_headers else body, "", 0)


def _env(tmp: Path, bin_dir: Path, fake_dir: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
	env = {k: v for k, v in os.environ.items() if not k.startswith(("TG_", "GH_RETRY", "GH_API_RETRY", "GH_CORE_BUDGET", "WORKFLOW_HEAL_", "ACTIONS_ID_TOKEN"))}
	env.update({
		"PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
		"HOME": str(tmp),
		"TMPDIR": str(tmp),
		"RUNTIME_DIR": str(tmp / "runtime"),
		"FAKE_GH_DIR": str(fake_dir),
		"GH_RATE_LIMIT_BREAKER_FILE": str(tmp / "breaker"),
		"GH_TOKEN": "x",
		"GITHUB_REPOSITORY": SOURCE_REPO,
		"GITHUB_RUN_ID": "500",
		"GITHUB_SERVER_URL": "https://github.com",
		"WORKFLOW_HEAL_PHASE": "plan",
		"WORKFLOW_HEAL_ISSUE_NUMBER": "42",
		"REPORT_WORKFLOW_NAME": "AI Plan",
		"PYTHONDONTWRITEBYTECODE": "1",
	})
	env.update(extra or {})
	return env


def _setup_fakes(tmp: Path, issue_plan: list[tuple[str, str, int]]) -> tuple[Path, Path]:
	fake_dir = tmp / "fake"
	fake_dir.mkdir()
	for index, (out, err, rc) in enumerate(issue_plan, start=1):
		(fake_dir / f"issue.{index}.stdout").write_text(out, encoding="utf-8")
		(fake_dir / f"issue.{index}.stderr").write_text(err, encoding="utf-8")
		(fake_dir / f"issue.{index}.rc").write_text(str(rc), encoding="utf-8")
	bin_dir = tmp / "bin"
	bin_dir.mkdir()
	for name, text in (("gh", FAKE_GH), ("sleep", FAKE_SLEEP)):
		(bin_dir / name).write_text(text, encoding="utf-8")
		(bin_dir / name).chmod(0o755)
	return bin_dir, fake_dir


def _run(script: Path, env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
	return subprocess.run(["bash", str(script)], cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, timeout=60)


def _lines(stdout: str, prefix: str) -> list[str]:
	return [line for line in stdout.splitlines() if line.startswith(prefix)]


def _sleeps(fake_dir: Path) -> list[int]:
	log = fake_dir / "sleep.log"
	if not log.exists():
		return []
	return [int(value) for value in log.read_text(encoding="utf-8").split() if value.isdigit()]


def _calls(fake_dir: Path) -> list[str]:
	log = fake_dir / "calls.log"
	return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


# --- Static contract ---------------------------------------------------------


def test_reads_use_capped_gh_api_retry_and_dispatches_stay_on_gh_retry() -> None:
	text = REPORTER.read_text(encoding="utf-8")
	capped = [line for line in text.splitlines() if CAPPED_READ in line]
	assert len(capped) == 3, capped
	assert all("GH_RETRY_MAX_ATTEMPTS=2 " + CAPPED_READ in line for line in capped), capped
	assert '[[ "${HEAL_PHASE_REPORT_RL_MAX_WAIT}" =~ ^[0-9]{1,6}$ ]] || HEAL_PHASE_REPORT_RL_MAX_WAIT=240' in text
	assert any('"repos/${REPO}/issues/${ISSUE_NUMBER}" >' in line for line in capped)
	assert any(" user " in line for line in capped)
	assert any("--paginate" in line and "/comments" in line for line in capped)
	assert "gh_retry gh api --method GET" not in text
	assert text.count(DISPATCH_CALL) == 2
	assert 'HEAL_PHASE_REPORT_RL_MAX_WAIT="${WORKFLOW_HEAL_REPORT_RL_MAX_WAIT_SECS:-240}"' in text
	assert "type gh_api_retry >/dev/null 2>&1 || gh_api_retry()" in text
	header = text.split("set -uo pipefail", 1)[0]
	assert "WORKFLOW_HEAL_REPORT_RL_MAX_WAIT_SECS" in header and "default 240" in header


# --- Behaviour with the real gh_helpers.sh -----------------------------------


@pytest.mark.parametrize("cap", [None, "", "abc", "-5", "1234567"])
def test_primary_limit_beyond_default_cap_skips_without_waiting(tmp_path: Path, cap: str | None) -> None:
	bin_dir, fake_dir = _setup_fakes(tmp_path, [_primary_limit(int(time.time()) + 300)])
	extra = {} if cap is None else {"WORKFLOW_HEAL_REPORT_RL_MAX_WAIT_SECS": cap}
	result = _run(REPORTER, _env(tmp_path, bin_dir, fake_dir, extra), tmp_path)
	assert result.returncode == 0, result.stderr + result.stdout
	skip = _lines(result.stdout, "WORKFLOW_HEAL_PHASE_REPORT skip reason=issue_fetch_failed issue=42")
	assert len(skip) == 1, result.stdout
	assert ELAPSED_TAIL.search(skip[0]), skip[0]
	assert "GH_API_RETRY outcome=gave_up kind=primary" in skip[0]
	assert _sleeps(fake_dir) == []
	assert not any("dispatches" in call for call in _calls(fake_dir))


@pytest.mark.parametrize("cap", [None, "", "abc", "-5", "1234567"])
def test_default_and_invalid_cap_is_exactly_240_and_waits_inside_it(tmp_path: Path, cap: str | None) -> None:
	# A reset about 200 s away is inside 240 but beyond any smaller fallback,
	# so a single wait here pins the default / fallback to 240 (issue #12395).
	bin_dir, fake_dir = _setup_fakes(tmp_path, [_primary_limit(int(time.time()) + 200), _issue_ok(with_headers=True)])
	extra = {} if cap is None else {"WORKFLOW_HEAL_REPORT_RL_MAX_WAIT_SECS": cap}
	result = _run(REPORTER, _env(tmp_path, bin_dir, fake_dir, extra), tmp_path)
	assert result.returncode == 0, result.stderr + result.stdout
	assert "skip reason=issue_fetch_failed" not in result.stdout
	waits = _sleeps(fake_dir)
	assert [value for value in waits if value >= 150] and all(value <= 240 for value in waits), waits


def test_repeated_in_cap_limits_wait_at_most_once_per_read(tmp_path: Path) -> None:
	bin_dir, fake_dir = _setup_fakes(tmp_path, [_primary_limit(int(time.time()) + 200)])
	result = _run(REPORTER, _env(tmp_path, bin_dir, fake_dir), tmp_path)
	assert result.returncode == 0, result.stderr + result.stdout
	skip = _lines(result.stdout, "WORKFLOW_HEAL_PHASE_REPORT skip reason=issue_fetch_failed issue=42")
	assert len(skip) == 1 and ELAPSED_TAIL.search(skip[0]), result.stdout
	assert len([value for value in _sleeps(fake_dir) if value >= 150]) == 1, _sleeps(fake_dir)


def test_cap_600_restores_the_earlier_wait(tmp_path: Path) -> None:
	bin_dir, fake_dir = _setup_fakes(tmp_path, [_primary_limit(int(time.time()) + 300), _issue_ok(with_headers=True)])
	result = _run(REPORTER, _env(tmp_path, bin_dir, fake_dir, {"WORKFLOW_HEAL_REPORT_RL_MAX_WAIT_SECS": "600"}), tmp_path)
	assert result.returncode == 0, result.stderr + result.stdout
	assert "skip reason=issue_fetch_failed" not in result.stdout
	waits = _sleeps(fake_dir)
	assert any(280 <= value <= 320 for value in waits), waits


# --- Fallback when gh_helpers.sh is absent -----------------------------------


def _stage_without_helpers(tmp: Path) -> Path:
	scripts = tmp / "work" / "scripts"
	scripts.mkdir(parents=True)
	shutil.copy(REPORTER, scripts / REPORTER.name)
	shutil.copy(HEAL_PY, scripts / HEAL_PY.name)
	return scripts / REPORTER.name


def test_fallback_issue_read_failure_skips_with_elapsed(tmp_path: Path) -> None:
	script = _stage_without_helpers(tmp_path)
	bin_dir, fake_dir = _setup_fakes(tmp_path, [("", "gh: Not Found (HTTP 404)\n", 1)])
	result = _run(script, _env(tmp_path, bin_dir, fake_dir), tmp_path / "work")
	assert result.returncode == 0, result.stderr + result.stdout
	skip = _lines(result.stdout, "WORKFLOW_HEAL_PHASE_REPORT skip reason=issue_fetch_failed issue=42")
	assert len(skip) == 1 and ELAPSED_TAIL.search(skip[0]), result.stdout
	calls = _calls(fake_dir)
	assert calls and not any("--idempotent" in call or "--optional" in call for call in calls), calls


def test_fallback_dispatched_line_ends_with_elapsed(tmp_path: Path) -> None:
	script = _stage_without_helpers(tmp_path)
	bin_dir, fake_dir = _setup_fakes(tmp_path, [_issue_ok(with_headers=False)])
	result = _run(script, _env(tmp_path, bin_dir, fake_dir), tmp_path / "work")
	assert result.returncode == 0, result.stderr + result.stdout
	dispatched = _lines(result.stdout, "WORKFLOW_HEAL_PHASE_REPORT dispatched issue=42 phase=plan")
	assert len(dispatched) == 1, result.stdout
	assert "upstream=shubhodeep1/coding-workflows elapsed_s=" in dispatched[0]
	assert ELAPSED_TAIL.search(dispatched[0]), dispatched[0]
	reads = [call for call in _calls(fake_dir) if "--method GET" in call]
	assert len(reads) == 3, reads
