#!/usr/bin/env python3
"""Tests that ``gh_api_json_to_file`` stops on permanent gh failures.

BUG-001 of the 2027-01-02 workflow log analysis (Refs #12932): the
non-zero-exit branch of ``gh_api_json_to_file`` in scripts/gh_helpers.sh
checked only ``_is_gh_rate_limit`` and otherwise retried, so a 404, 422 or
GraphQL schema error burned every attempt. It now runs the same
``_is_gh_permanent_failure`` stop ``gh_retry_to_file`` has, before the
rate-limit check, and leaves the outfile empty.

The harness mirrors tests/test_gh_retry_permanent_auth_failures.py: a fake
``gh`` serves per-attempt stdout, stderr and exit code from files, and
``sleep`` is stubbed so retry waits cost nothing and are recorded.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
GH_HELPERS = REPO_ROOT / "scripts" / "gh_helpers.sh"

FAKE_GH = r"""#!/usr/bin/env bash
if [ "$1" = "api" ] && [ "$2" = "-i" ] && [ "$3" = "/rate_limit" ]; then
	printf 'HTTP/2 200\r\nx-ratelimit-reset: 0\r\n\r\n{}'
	exit 0
fi
count_file="${FAKE_GH_PLAN}/calls"
n=$(( $(cat "${count_file}" 2>/dev/null || echo 0) + 1 ))
echo "${n}" > "${count_file}"
cat "${FAKE_GH_PLAN}/stdout"
cat "${FAKE_GH_PLAN}/stderr" >&2
exit "$(cat "${FAKE_GH_PLAN}/rc")"
"""

DROPPED_ENV = {
	"GITHUB_REPOSITORY",
	"TG_BOT_SECRET",
	"TG_ADMIN_CHAT_ID",
	"TG_CHAT_ID",
	"GH_RETRY_IDEMPOTENT",
	"GH_RETRY_MAX_ATTEMPTS",
	"GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS",
}

NON_RETRYABLE = "non-retryable error"
INVALID_JSON_ERROR = "failed to return valid JSON"


def _run(tmp_path: Path, stdout: str, stderr: str, rc: int, max_attempts: int) -> tuple[subprocess.CompletedProcess[str], Path]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	fake = bin_dir / "gh"
	fake.write_text(FAKE_GH, encoding="utf-8")
	fake.chmod(0o755)
	plan = tmp_path / "plan"
	plan.mkdir()
	(plan / "stdout").write_text(stdout, encoding="utf-8")
	(plan / "stderr").write_text(stderr, encoding="utf-8")
	(plan / "rc").write_text(f"{rc}\n", encoding="utf-8")
	tmpdir = tmp_path / "tmpdir"
	tmpdir.mkdir()
	env = {key: value for key, value in os.environ.items() if key not in DROPPED_ENV and not key.startswith("TG_")}
	env.update(
		{
			"PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
			"FAKE_GH_PLAN": str(plan),
			"TMPDIR": str(tmpdir),
			"GH_RATE_LIMIT_BREAKER_FILE": str(tmp_path / "breaker"),
			"GH_RETRY_MAX_ATTEMPTS": str(max_attempts),
			"PYTHONDONTWRITEBYTECODE": "1",
		}
	)
	outfile = tmp_path / "out.json"
	script = (
		"set -uo pipefail\n"
		f"source '{GH_HELPERS}'\n"
		f"sleep() {{ echo \"$1\" >> '{tmp_path / 'sleeps'}'; }}\n"
		f"gh_api_json_to_file '{outfile}' gh api repos/o/r/issues/1; echo \"rc=$?\"\n"
	)
	res = subprocess.run(
		["bash", "-c", script], env=env, capture_output=True, text=True, cwd=tmp_path, timeout=60,
	)
	return res, outfile


def _calls(tmp_path: Path) -> int:
	calls = tmp_path / "plan" / "calls"
	return int(calls.read_text(encoding="utf-8").strip()) if calls.exists() else 0


def _sleeps(tmp_path: Path) -> list[str]:
	sleeps = tmp_path / "sleeps"
	return sleeps.read_text(encoding="utf-8").split() if sleeps.exists() else []


def test_http_404_stops_after_one_call(tmp_path: Path) -> None:
	res, outfile = _run(tmp_path, '{"message":"Not Found"}', "gh: Not Found (HTTP 404)\n", 1, 5)
	assert "rc=1" in res.stdout, res.stdout + res.stderr
	assert _calls(tmp_path) == 1, res.stderr
	assert outfile.read_text(encoding="utf-8") == ""
	assert _sleeps(tmp_path) == []
	assert NON_RETRYABLE in res.stderr
	assert INVALID_JSON_ERROR not in res.stderr


@pytest.mark.parametrize(
	"stderr",
	[
		"GraphQL: Field 'x' doesn't exist on type 'Y' (repository.x)\n",
		"HTTP 422: Validation Failed\n",
		"gh: Bad credentials (HTTP 401)\n",
	],
)
def test_other_permanent_failures_stop_after_one_call(tmp_path: Path, stderr: str) -> None:
	res, outfile = _run(tmp_path, '{"message":"error"}', stderr, 1, 5)
	assert "rc=1" in res.stdout, res.stdout + res.stderr
	assert _calls(tmp_path) == 1, res.stderr
	assert outfile.read_text(encoding="utf-8") == ""
	assert _sleeps(tmp_path) == []
	assert NON_RETRYABLE in res.stderr


def test_bad_gateway_still_retries(tmp_path: Path) -> None:
	res, outfile = _run(tmp_path, "", "gh: HTTP 502: Bad Gateway\n", 1, 2)
	assert "rc=1" in res.stdout, res.stdout + res.stderr
	assert _calls(tmp_path) == 2, res.stderr
	assert outfile.read_text(encoding="utf-8") == ""
	assert NON_RETRYABLE not in res.stderr
	assert INVALID_JSON_ERROR in res.stderr


def test_primary_rate_limit_403_still_reaches_rate_limit_branch(tmp_path: Path) -> None:
	res, _outfile = _run(
		tmp_path,
		'{"message":"API rate limit exceeded"}',
		"gh: API rate limit exceeded for user ID 1. (HTTP 403)\n",
		1,
		2,
	)
	assert "rc=1" in res.stdout, res.stdout + res.stderr
	assert _calls(tmp_path) == 2, res.stderr
	assert "GitHub API rate limit hit" in res.stderr
	assert NON_RETRYABLE not in res.stderr
