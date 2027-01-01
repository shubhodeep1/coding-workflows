#!/usr/bin/env python3
"""Issue #12200: ``gh_retry`` honours ``GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS``.

Run 51937223829 (``cancel / cancel-active-runs``, 5-minute job limit) slept
the full 600 s rate-limit cap inside ``gh_retry`` and was killed mid-sleep.
``gh_api_retry`` already gives up (exit 75) when the wait is longer than
``GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS``; ``gh_retry`` now does the same when the
variable is set to a number, and keeps its old wait when it is unset, empty or
not a number.

The harness mirrors tests/test_gh_retry_permanent_auth_failures.py: a fake
``gh`` fails the planned command with a rate-limit stderr, serves
``/rate_limit`` (and, for the #12194 header path, the core probe) with a reset
600 s away, and ``sleep`` is stubbed to record its argument.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
GH_HELPERS = REPO_ROOT / "scripts" / "gh_helpers.sh"

FAKE_GH = r"""#!/usr/bin/env bash
if [ "$1" = "api" ] && [ "$2" = "-i" ] && [ "$3" = "/rate_limit" ]; then
	printf 'HTTP/2 200\r\nx-ratelimit-reset: %s\r\n\r\n{"resources":{"core":{"reset":%s},"graphql":{"reset":%s}}}' \
		"${FAKE_RESET}" "${FAKE_RESET}" "${FAKE_RESET}"
	exit 0
fi
if [ "$1" = "api" ] && [ "$2" = "-i" ] && [ "$3" = "repos/${GITHUB_REPOSITORY:-}" ]; then
	echo probe >> "${FAKE_DIR}/probes"
	printf 'HTTP/2 403\r\nx-ratelimit-resource: core\r\nx-ratelimit-remaining: 0\r\nx-ratelimit-reset: %s\r\n\r\n{}' "${FAKE_RESET}"
	exit 1
fi
echo "$*" >> "${FAKE_DIR}/calls"
printf '%s\n' "${FAKE_STDERR}" >&2
exit 1
"""

PRIMARY_STDERR = "gh: API rate limit exceeded for user ID 1. (HTTP 403)"
SECONDARY_STDERR = "gh: You have exceeded a secondary rate limit. (HTTP 403)"
GIVE_UP_PREFIX = "::warning::gh_retry: rate-limit wait "
LAST_ATTEMPT_PREFIX = "::warning::gh_retry: still rate limited after "


def _env(tmp_path: Path, *, stderr: str = PRIMARY_STDERR, header_path: bool = False, **extra: str) -> dict[str, str]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	fake = bin_dir / "gh"
	fake.write_text(FAKE_GH, encoding="utf-8")
	fake.chmod(0o755)
	fake_dir = tmp_path / "fake"
	fake_dir.mkdir(exist_ok=True)
	tmpdir = tmp_path / "tmpdir"
	tmpdir.mkdir(exist_ok=True)
	drop = {
		"TG_BOT_SECRET", "TG_ADMIN_CHAT_ID", "TG_CHAT_ID", "GH_RETRY_MAX_ATTEMPTS", "GITHUB_REPOSITORY",
		"GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS", "GH_CORE_BUDGET_HEADER_READ_ENABLED", "GH_RETRY_IDEMPOTENT",
	}
	env = {key: value for key, value in os.environ.items() if key not in drop and not key.startswith("GIT_")}
	env.update({
		"PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
		"FAKE_DIR": str(fake_dir),
		"FAKE_RESET": str(int(time.time()) + 600),
		"FAKE_STDERR": stderr,
		"TMPDIR": str(tmpdir),
		"GH_RATE_LIMIT_BREAKER_FILE": str(tmp_path / "breaker"),
		"GH_RETRY_MAX_ATTEMPTS": "2",
		"PYTHONDONTWRITEBYTECODE": "1",
	})
	if header_path:
		env["GITHUB_REPOSITORY"] = "o/r"
	else:
		env["GH_CORE_BUDGET_HEADER_READ_ENABLED"] = "false"
	env.update(extra)
	return env


def _run(tmp_path: Path, env: dict[str, str], body: str) -> subprocess.CompletedProcess[str]:
	script = (
		"set -uo pipefail\n"
		f"source '{GH_HELPERS}'\n"
		f"sleep() {{ echo \"$1\" >> '{tmp_path}/fake/sleeps'; }}\n"
		f"{body}\n"
	)
	return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, cwd=tmp_path, timeout=60)


def _lines(tmp_path: Path, name: str) -> list[str]:
	path = tmp_path / "fake" / name
	return path.read_text(encoding="utf-8").split() if path.exists() else []


def _give_up_lines(res: subprocess.CompletedProcess[str]) -> list[str]:
	return [line for line in res.stderr.splitlines() if line.startswith(GIVE_UP_PREFIX)]


def test_limit_120_with_reset_600s_away_returns_75_without_sleeping(tmp_path: Path) -> None:
	env = _env(tmp_path, GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS="120")
	res = _run(tmp_path, env, 'gh_retry gh api repos/o/r/issues; echo "rc=$?"')
	assert "rc=75" in res.stdout, res.stdout + res.stderr
	assert _lines(tmp_path, "sleeps") == []
	assert _lines(tmp_path, "calls").count("repos/o/r/issues") == 1  # one attempt, no retry
	lines = _give_up_lines(res)
	assert len(lines) == 1, res.stderr
	assert "600s" in lines[0] and "GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS=120s" in lines[0]
	assert "exit 75" in lines[0]
	assert "failed after" not in res.stderr


@pytest.mark.parametrize("value", [None, "", "abc", "600"])
def test_unset_invalid_or_600_keeps_the_old_wait(tmp_path: Path, value: str | None) -> None:
	extra = {} if value is None else {"GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS": value}
	env = _env(tmp_path, **extra)
	res = _run(tmp_path, env, 'gh_retry gh api repos/o/r/issues; echo "rc=$?"')
	# A set limit (600) turns a rate-limited last attempt into a give-up (75).
	assert ("rc=75" if value == "600" else "rc=1") in res.stdout, res.stdout + res.stderr
	sleeps = [int(s) for s in _lines(tmp_path, "sleeps")]
	assert len(sleeps) == 1 and 590 <= sleeps[0] <= 600, sleeps
	# Both attempts ran: retries continue after the wait.
	assert _lines(tmp_path, "calls").count("repos/o/r/issues") == 2
	assert _give_up_lines(res) == []
	assert ("failed after 2 attempts" in res.stderr) == (value != "600")


def test_secondary_limit_longer_than_limit_gives_up(tmp_path: Path) -> None:
	env = _env(tmp_path, stderr=SECONDARY_STDERR, GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS="30")
	res = _run(tmp_path, env, 'gh_retry gh api repos/o/r/issues; echo "rc=$?"')
	assert "rc=75" in res.stdout, res.stdout + res.stderr
	assert _lines(tmp_path, "sleeps") == []
	lines = _give_up_lines(res)
	assert len(lines) == 1 and "60s" in lines[0] and "=30s" in lines[0]


def test_secondary_limit_within_limit_still_waits_60(tmp_path: Path) -> None:
	env = _env(tmp_path, stderr=SECONDARY_STDERR, GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS="120")
	res = _run(tmp_path, env, 'gh_retry gh api repos/o/r/issues; echo "rc=$?"')
	# Still limited on the last of 2 attempts: a give-up (75), not a failure (1).
	assert "rc=75" in res.stdout, res.stdout + res.stderr
	assert _lines(tmp_path, "sleeps") == ["60"]
	assert _give_up_lines(res) == []
	assert sum(line.startswith(LAST_ATTEMPT_PREFIX) for line in res.stderr.splitlines()) == 1
	assert "failed after" not in res.stderr


def test_header_path_gives_up_and_breaker_holds_exact_reset(tmp_path: Path) -> None:
	env = _env(tmp_path, header_path=True, GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS="120")
	res = _run(tmp_path, env, 'gh_retry gh api repos/o/r/issues; echo "rc=$?"')
	assert "rc=75" in res.stdout, res.stdout + res.stderr
	assert _lines(tmp_path, "probes") == ["probe"]
	assert _lines(tmp_path, "sleeps") == []
	breaker = (tmp_path / "breaker").read_text(encoding="utf-8").splitlines()
	assert f"core {env['FAKE_RESET']}" in breaker
	assert len(_give_up_lines(res)) == 1


def test_reset_within_limit_waits_and_retries(tmp_path: Path) -> None:
	env = _env(tmp_path, GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS="120")
	env["FAKE_RESET"] = str(int(time.time()) + 60)
	res = _run(tmp_path, env, 'gh_retry gh api repos/o/r/issues; echo "rc=$?"')
	assert "rc=75" in res.stdout, res.stdout + res.stderr
	sleeps = [int(s) for s in _lines(tmp_path, "sleeps")]
	assert len(sleeps) == 1 and sleeps[0] <= 120, sleeps
	assert _give_up_lines(res) == []


def test_gh_retry_to_file_is_unchanged_with_the_limit_set(tmp_path: Path) -> None:
	env = _env(tmp_path, GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS="120")
	res = _run(tmp_path, env, f'gh_retry_to_file "{tmp_path}/out" gh api repos/o/r/issues; echo "rc=$?"')
	assert "rc=1" in res.stdout, res.stdout + res.stderr
	sleeps = [int(s) for s in _lines(tmp_path, "sleeps")]
	assert len(sleeps) == 1 and sleeps[0] >= 590, sleeps
	assert _give_up_lines(res) == []


def test_wait_helpers_without_limit_keep_their_old_signature(tmp_path: Path) -> None:
	env = _env(tmp_path)
	res = _run(
		tmp_path, env,
		'_gh_rate_limit_wait core; echo "a=$?"; _gh_rate_limit_wait_for "API rate limit exceeded" gh api x; echo "b=$?"',
	)
	assert "a=0" in res.stdout and "b=0" in res.stdout, res.stdout + res.stderr
	assert len(_lines(tmp_path, "sleeps")) == 2


# --- Issue #12835: curl_gh_api honours GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS ---

FAKE_CURL = r"""#!/usr/bin/env bash
body=""; hdr=""
while [ $# -gt 0 ]; do
	case "$1" in
		-o) body="$2"; shift 2 ;;
		-D) hdr="$2"; shift 2 ;;
		-w|-H|--max-time) shift 2 ;;
		-*) shift ;;
		*) echo "$1" >> "${FAKE_DIR}/curl_calls"; shift ;;
	esac
done
[ -z "${hdr}" ] || printf 'HTTP/2 403\r\nx-ratelimit-resource: core\r\nx-ratelimit-remaining: 0\r\nx-ratelimit-reset: %s\r\n\r\n' "${FAKE_RESET}" > "${hdr}"
[ -z "${body}" ] || printf '{"message":"API rate limit exceeded for user ID 1."}' > "${body}"
printf '403'
exit 0
"""


def _curl_env(tmp_path: Path, reset_in: int, **extra: str) -> dict[str, str]:
	env = _env(tmp_path, **extra)
	fake = tmp_path / "bin" / "curl"
	fake.write_text(FAKE_CURL, encoding="utf-8")
	fake.chmod(0o755)
	env["FAKE_RESET"] = str(int(time.time()) + reset_in)
	return env


CURL_LAST_ATTEMPT_PREFIX = "::warning::curl_gh_api: still rate limited after "
CURL_BODY = 'curl_gh_api -s "https://api.github.com/repos/o/r/issues/1/comments"; echo "rc=$?"'


def test_curl_gh_api_gives_up_when_reset_is_beyond_limit(tmp_path: Path) -> None:
	env = _curl_env(tmp_path, 1200, GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS="30", GH_RETRY_MAX_ATTEMPTS="3")
	res = _run(tmp_path, env, CURL_BODY)
	assert "rc=75" in res.stdout, res.stdout + res.stderr
	assert _lines(tmp_path, "sleeps") == []
	assert len(_lines(tmp_path, "curl_calls")) == 1
	lines = _give_up_lines(res)
	assert len(lines) == 1, res.stderr
	assert "600s" in lines[0] and "GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS=30s" in lines[0]
	assert "failed after" not in res.stderr


def test_curl_gh_api_waits_when_reset_is_within_limit(tmp_path: Path) -> None:
	env = _curl_env(tmp_path, 10, GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS="30", GH_RETRY_MAX_ATTEMPTS="2")
	res = _run(tmp_path, env, CURL_BODY)
	# With a limit set, the last attempt still rate limited gives up with 75
	# (gh_retry parity, #12200) instead of the hard-failure exit 1.
	assert "rc=75" in res.stdout, res.stdout + res.stderr
	sleeps = [int(s) for s in _lines(tmp_path, "sleeps")]
	assert len(sleeps) == 1 and 1 <= sleeps[0] <= 30, sleeps
	assert len(_lines(tmp_path, "curl_calls")) == 2
	assert _give_up_lines(res) == []
	last = [line for line in res.stderr.splitlines() if line.startswith(CURL_LAST_ATTEMPT_PREFIX)]
	assert len(last) == 1 and "GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS=30s" in last[0], res.stderr
	assert "failed after" not in res.stderr


def test_curl_gh_api_single_attempt_rate_limited_gives_up(tmp_path: Path) -> None:
	env = _curl_env(tmp_path, 1200, GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS="30", GH_RETRY_MAX_ATTEMPTS="1")
	res = _run(tmp_path, env, CURL_BODY)
	assert "rc=75" in res.stdout, res.stdout + res.stderr
	assert _lines(tmp_path, "sleeps") == []
	assert len(_lines(tmp_path, "curl_calls")) == 1
	assert "failed after" not in res.stderr


@pytest.mark.parametrize("value", [None, "", "abc"])
def test_curl_gh_api_unset_limit_keeps_old_wait(tmp_path: Path, value: str | None) -> None:
	extra = {} if value is None else {"GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS": value}
	env = _curl_env(tmp_path, 1200, **extra)
	res = _run(tmp_path, env, CURL_BODY)
	assert "rc=1" in res.stdout, res.stdout + res.stderr
	assert [int(s) for s in _lines(tmp_path, "sleeps")] == [600]
	assert len(_lines(tmp_path, "curl_calls")) == 2
	assert _give_up_lines(res) == []
	assert "failed after 2 attempts" in res.stderr
