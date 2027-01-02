#!/usr/bin/env python3
"""Tests that ``curl_gh_api`` stops at once on HTTP 400/401/404/422.

BUG-002 (status classification half) of the 2027-01-02 workflow log
analysis (Refs #12932): ``curl_gh_api`` in scripts/gh_helpers.sh retried
every non-2xx status that was not a rate limit. HTTP 400, 401, 404 and 422
now return 1 after one attempt with one warning naming the status; 403,
429, 5xx and ``000`` (curl transport failure) keep today's handling.

A fake ``curl`` on PATH writes the body and header files, records each call
and prints ``FAKE_HTTP_CODE``; ``sleep`` is stubbed and recorded.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
GH_HELPERS = REPO_ROOT / "scripts" / "gh_helpers.sh"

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
if [ -n "${FAKE_CURL_EXIT:-}" ]; then
	exit "${FAKE_CURL_EXIT}"
fi
if [ -n "${hdr}" ]; then
	if [ "${FAKE_HTTP_CODE}" = "429" ]; then
		printf 'HTTP/2 429\r\nx-ratelimit-resource: core\r\nx-ratelimit-remaining: 0\r\nx-ratelimit-reset: %s\r\n\r\n' "${FAKE_RESET}" > "${hdr}"
	else
		printf 'HTTP/2 %s\r\n\r\n' "${FAKE_HTTP_CODE}" > "${hdr}"
	fi
fi
[ -z "${body}" ] || printf '%s' "${FAKE_BODY:-{\"message\":\"error\"}}" > "${body}"
printf '%s' "${FAKE_HTTP_CODE}"
exit 0
"""

NON_RETRYABLE = "non-retryable status"
CURL_BODY = 'curl_gh_api -s "https://api.github.com/repos/o/r/issues/1/comments"; echo "rc=$?"'


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	fake = bin_dir / "curl"
	fake.write_text(FAKE_CURL, encoding="utf-8")
	fake.chmod(0o755)
	tmpdir = tmp_path / "tmpdir"
	tmpdir.mkdir()
	env = {
		key: value
		for key, value in os.environ.items()
		if not key.startswith("TG_")
		and key not in {"GITHUB_REPOSITORY", "GH_RETRY_MAX_ATTEMPTS", "GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS", "GH_RETRY_IDEMPOTENT"}
	}
	env.update(
		{
			"PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
			"FAKE_DIR": str(tmp_path),
			"FAKE_RESET": str(int(time.time()) + 1200),
			"TMPDIR": str(tmpdir),
			"GH_RATE_LIMIT_BREAKER_FILE": str(tmp_path / "breaker"),
			"PYTHONDONTWRITEBYTECODE": "1",
		}
	)
	env.update(extra)
	return env


def _run(tmp_path: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
	script = (
		"set -uo pipefail\n"
		f"source '{GH_HELPERS}'\n"
		f"sleep() {{ echo \"$1\" >> '{tmp_path / 'sleeps'}'; }}\n"
		f"{CURL_BODY}\n"
	)
	return subprocess.run(
		["bash", "-c", script], env=env, capture_output=True, text=True, cwd=tmp_path, timeout=60,
	)


def _lines(tmp_path: Path, name: str) -> list[str]:
	path = tmp_path / name
	return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


@pytest.mark.parametrize("code", ["400", "401", "404", "422"])
def test_permanent_status_stops_after_one_attempt(tmp_path: Path, code: str) -> None:
	env = _env(tmp_path, FAKE_HTTP_CODE=code, GH_RETRY_MAX_ATTEMPTS="5")
	res = _run(tmp_path, env)
	assert "rc=1" in res.stdout, res.stdout + res.stderr
	assert len(_lines(tmp_path, "curl_calls")) == 1, res.stderr
	assert _lines(tmp_path, "sleeps") == []
	warnings = [line for line in res.stderr.splitlines() if NON_RETRYABLE in line]
	assert len(warnings) == 1, res.stderr
	assert f"HTTP {code}" in warnings[0]
	assert "failed after" not in res.stderr
	# Never print the response body.
	assert '"message"' not in res.stderr and '"message"' not in res.stdout


@pytest.mark.parametrize(
	"extra",
	[
		{"FAKE_HTTP_CODE": "500"},
		{"FAKE_HTTP_CODE": "403", "FAKE_BODY": '{"message":"Must have admin rights to Repository."}'},
		{"FAKE_HTTP_CODE": "000", "FAKE_CURL_EXIT": "7"},
	],
)
def test_retryable_status_is_retried(tmp_path: Path, extra: dict[str, str]) -> None:
	env = _env(tmp_path, GH_RETRY_MAX_ATTEMPTS="3", **extra)
	res = _run(tmp_path, env)
	assert "rc=1" in res.stdout, res.stdout + res.stderr
	assert len(_lines(tmp_path, "curl_calls")) == 3, res.stderr
	assert len(_lines(tmp_path, "sleeps")) == 2
	assert NON_RETRYABLE not in res.stderr
	assert "failed after 3 attempts" in res.stderr


def test_http_429_rate_limit_path_unchanged(tmp_path: Path) -> None:
	env = _env(tmp_path, FAKE_HTTP_CODE="429", GH_RETRY_MAX_ATTEMPTS="1")
	res = _run(tmp_path, env)
	assert "rc=1" in res.stdout, res.stdout + res.stderr
	assert len(_lines(tmp_path, "curl_calls")) == 1
	assert "GitHub API rate limit (HTTP 429" in res.stderr
	assert NON_RETRYABLE not in res.stderr
	assert _lines(tmp_path, "sleeps") == []
