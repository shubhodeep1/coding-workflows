#!/usr/bin/env python3
"""Core budget from a normal REST call's headers, not /rate_limit (issue #11866).

On 2026-12-23 ``GET /rate_limit`` reported 3,901 calls left on the same token
in the same minute that a normal REST call was refused with
``X-RateLimit-Remaining: 0``. ``gh_core_budget_from_headers``
(scripts/gh_helpers.sh) and its Python twin ``_core_budget_from_headers``
(scripts/gh_api_retry.py) read the ``core`` budget from the headers of one
``gh api -i repos/<repo>`` call, refused or not, and fall back to the old
``/rate_limit`` read when that read is unusable. These tests drive the real
helpers with a fake ``gh``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
GH_HELPERS = REPO_ROOT / "scripts" / "gh_helpers.sh"
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import gh_api_retry as gar  # noqa: E402

REPO = "o/r"
RL_PAIR = "2408 3901"

# The core-header read serves $FAKE_DIR/core_hdr with exit code
# $FAKE_DIR/core_rc; /rate_limit serves FAKE_RL_REMAINING (poll gate jq) or
# FAKE_RL_PAIR (reset lookup jq). Any other call is attempt N: the first one
# fails with FAKE_FIRST_STDERR, later ones print FAKE_OK_BODY.
FAKE_GH = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "${FAKE_DIR}/calls.log"
if [ "$1" = "api" ] && [ "$2" = "-i" ] && [ -n "${GITHUB_REPOSITORY:-}" ] && [ "$3" = "repos/${GITHUB_REPOSITORY}" ]; then
	cat "${FAKE_DIR}/core_hdr" 2>/dev/null || true
	exit "$(cat "${FAKE_DIR}/core_rc" 2>/dev/null || echo 0)"
fi
if [ "$1" = "api" ] && [ "$2" = "rate_limit" ]; then
	if [ "${4:-}" = ".resources.core.remaining" ]; then
		printf '%s\n' "${FAKE_RL_REMAINING:-}"
	else
		printf '%s\n' "${FAKE_RL_PAIR:-}"
	fi
	exit 0
fi
if [ "$1" = "api" ] && [ "$2" = "-i" ] && [ "$3" = "/rate_limit" ]; then
	printf 'HTTP/2.0 200 OK\r\n\r\n%s' "${FAKE_RL_JSON:-{\}}"
	exit 0
fi
n=$(( $(cat "${FAKE_DIR}/count" 2>/dev/null || echo 0) + 1 ))
echo "${n}" > "${FAKE_DIR}/count"
if [ "${n}" -eq 1 ]; then
	printf '%s' "${FAKE_FIRST_STDERR:-}" >&2
	exit 1
fi
printf '%s' "${FAKE_OK_BODY:-[]}"
exit 0
"""

LIMITED_STDERR = "gh: API rate limit exceeded for user ID 1. (HTTP 403)\n"


def _hdr(status: str, remaining: str = "0", reset: str = "", resource: str = "core", body: str = "{}") -> str:
	lines = [f"HTTP/2.0 {status}"]
	if resource is not None:
		lines.append(f"x-ratelimit-resource: {resource}")
	lines.append(f"x-ratelimit-remaining: {remaining}")
	lines.append(f"x-ratelimit-reset: {reset or int(time.time()) + 600}")
	return "\r\n".join(lines) + "\r\n\r\n" + body


def _bash(tmp_path: Path, command: str, core_hdr: str = "", core_rc: int = 0, env_extra: dict[str, str] | None = None,
		repo: str | None = REPO) -> subprocess.CompletedProcess:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	fake = bin_dir / "gh"
	fake.write_text(FAKE_GH, encoding="utf-8")
	fake.chmod(0o755)
	(tmp_path / "core_hdr").write_bytes(core_hdr.encode("utf-8"))
	(tmp_path / "core_rc").write_text(str(core_rc), encoding="utf-8")
	env = {
		"PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
		"HOME": str(tmp_path),
		"TMPDIR": str(tmp_path),
		"FAKE_DIR": str(tmp_path),
		"GH_RATE_LIMIT_BREAKER_FILE": str(tmp_path / "breaker"),
		"GITHUB_OUTPUT": str(tmp_path / "github_output"),
		"GH_CALL_COUNTER_ENABLED": "false",
		"POLL_RELEASE_GATE_PAT_RESERVE": "0",
		"PYTHONDONTWRITEBYTECODE": "1",
	}
	if repo is not None:
		env["GITHUB_REPOSITORY"] = repo
	env.update(env_extra or {})
	script = textwrap.dedent(f"""\
		set -uo pipefail
		source '{GH_HELPERS}'
		sleep() {{ printf '%s\\n' "$1" >> '{tmp_path}/sleeps'; }}
		""") + command
	return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=120, cwd=tmp_path)


def _calls(tmp_path: Path) -> list[str]:
	path = tmp_path / "calls.log"
	return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _sleeps(tmp_path: Path) -> list[int]:
	path = tmp_path / "sleeps"
	return [int(x) for x in path.read_text(encoding="utf-8").split()] if path.exists() else []


class _PyRunner:
	"""Fake subprocess runner for the Python twin."""

	def __init__(self, core_raw: bytes, core_rc: int = 0, rl_probe: bytes = (RL_PAIR + "\n").encode()) -> None:
		self.core_raw = core_raw
		self.core_rc = core_rc
		self.rl_probe = rl_probe
		self.calls: list[list[str]] = []
		self.attempts = 0

	def __call__(self, cmd, **_kwargs):
		self.calls.append(list(cmd))
		if cmd[:3] == ["gh", "api", "-i"] and len(cmd) == 4 and cmd[3].startswith("repos/"):
			return subprocess.CompletedProcess(cmd, self.core_rc, self.core_raw, b"")
		if cmd[:3] == ["gh", "api", "rate_limit"]:
			return subprocess.CompletedProcess(cmd, 0, self.rl_probe, b"")
		self.attempts += 1
		if self.attempts == 1:
			return subprocess.CompletedProcess(cmd, 1, b"", LIMITED_STDERR.encode())
		return subprocess.CompletedProcess(cmd, 0, b"[]", b"")


@pytest.fixture
def py_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
	for name in list(os.environ):
		if name.startswith(("GH_RETRY", "GH_API_RETRY", "GH_CORE_BUDGET")):
			monkeypatch.delenv(name, raising=False)
	monkeypatch.setenv("GH_RATE_LIMIT_BREAKER_FILE", str(tmp_path / "py_breaker"))
	monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
	return monkeypatch


# ---------------------------------------------------------------------------
# Poll budget floor
# ---------------------------------------------------------------------------

def test_poll_floor_defers_when_headers_say_zero_but_rate_limit_says_3901(tmp_path: Path) -> None:
	result = _bash(tmp_path, "rc=0; gh_poll_optional_step_gate unblock_scan || rc=$?; echo \"rc=${rc}\"\n",
		core_hdr=_hdr("403 Forbidden", "0"), core_rc=1, env_extra={"FAKE_RL_REMAINING": "3901"})
	assert "rc=1" in result.stdout, (result.stdout, result.stderr)
	assert "POLL_BUDGET_DEFER step=unblock_scan remaining=0 floor=1500 outcome=deferred reason=floor" in result.stdout
	assert "GH_CORE_BUDGET_READ outcome=ok reason=none status=403 remaining=0" in result.stderr
	assert not any(c.startswith("api rate_limit") for c in _calls(tmp_path))


def test_poll_floor_runs_when_headers_say_1000_but_rate_limit_says_0(tmp_path: Path) -> None:
	result = _bash(tmp_path, "rc=0; gh_poll_optional_step_gate unblock_scan || rc=$?; echo \"rc=${rc}\"\n",
		core_hdr=_hdr("200 OK", "1000"), env_extra={"FAKE_RL_REMAINING": "0", "POLL_OPTIONAL_PAT_FLOOR": "500"})
	assert "rc=0" in result.stdout, (result.stdout, result.stderr)
	assert "POLL_BUDGET_DEFER step=unblock_scan remaining=1000 floor=500 outcome=run" in result.stdout


# ---------------------------------------------------------------------------
# Retry waits
# ---------------------------------------------------------------------------

def test_gh_api_retry_paginate_waits_for_header_reset_when_headers_say_zero(tmp_path: Path) -> None:
	now = int(time.time())
	result = _bash(tmp_path, "gh_api_retry --paginate repos/o/r/issues >/dev/null; echo rc=$?\n",
		core_hdr=_hdr("403 Forbidden", "0", str(now + 30)), core_rc=1,
		env_extra={"FAKE_RL_PAIR": f"{now + 1408} 3901", "FAKE_FIRST_STDERR": LIMITED_STDERR})
	assert "rc=0" in result.stdout, result.stderr
	assert "outcome=retry kind=primary bucket=core status=403" in result.stderr
	sleeps = _sleeps(tmp_path)
	assert len(sleeps) == 1 and 27 <= sleeps[0] <= 33, sleeps


def test_gh_retry_wait_uses_header_reset_not_rate_limit(tmp_path: Path) -> None:
	"""_gh_rate_limit_wait (legacy gh_retry): the core reset comes from the headers."""
	now = int(time.time())
	rl_json = json.dumps({"resources": {"core": {"reset": now + 5, "remaining": 3901}}})
	result = _bash(tmp_path, "gh_retry gh api repos/o/r/issues >/dev/null; echo rc=$?\n",
		core_hdr=_hdr("403 Forbidden", "0", str(now + 300)), core_rc=1,
		env_extra={"FAKE_RL_JSON": rl_json, "FAKE_FIRST_STDERR": LIMITED_STDERR})
	assert "rc=0" in result.stdout, (result.stdout, result.stderr)
	assert "GH_CORE_BUDGET_READ outcome=ok reason=none status=403 remaining=0" in result.stderr
	sleeps = _sleeps(tmp_path)
	assert any(295 <= s <= 305 for s in sleeps), sleeps
	assert not any(c.startswith("api -i /rate_limit") for c in _calls(tmp_path))
	assert f"core {now + 300}" in (tmp_path / "breaker").read_text(encoding="utf-8")


def test_gh_retry_wait_falls_back_to_rate_limit_when_header_read_fails(tmp_path: Path) -> None:
	now = int(time.time())
	rl_json = json.dumps({"resources": {"core": {"reset": now + 120, "remaining": 0}}})
	result = _bash(tmp_path, "gh_retry gh api repos/o/r/issues >/dev/null; echo rc=$?\n",
		core_hdr=_hdr("404 Not Found", "5"),
		env_extra={"FAKE_RL_JSON": rl_json, "FAKE_FIRST_STDERR": LIMITED_STDERR})
	assert "rc=0" in result.stdout, (result.stdout, result.stderr)
	assert "GH_CORE_BUDGET_READ outcome=fallback reason=status_404" in result.stderr
	assert any(c.startswith("api -i /rate_limit") for c in _calls(tmp_path))
	sleeps = _sleeps(tmp_path)
	assert any(115 <= s <= 125 for s in sleeps), sleeps


def test_python_twin_waits_for_header_reset_when_headers_say_zero(py_env, capsys) -> None:
	runner = _PyRunner(_hdr("403 Forbidden", "0", "1030").encode(), core_rc=1)
	sleeps: list[float] = []
	result = gar.call(["--paginate", "repos/o/r/issues"], runner=runner, sleep=sleeps.append, clock=lambda: 1000.0)
	assert (result.rc, result.kind) == (gar.RC_OK, "ok")
	assert sleeps == [31]
	err = capsys.readouterr().err
	assert "outcome=retry kind=primary bucket=core status=403" in err
	assert "GH_CORE_BUDGET_READ outcome=ok reason=none status=403 remaining=0" in err
	assert not any(c[:3] == ["gh", "api", "rate_limit"] for c in runner.calls)


def test_python_twin_headers_with_calls_left_wait_a_minute(py_env) -> None:
	runner = _PyRunner(_hdr("200 OK", "700", "4000").encode(), rl_probe=b"4000 0\n")
	sleeps: list[float] = []
	result = gar.call(["--paginate", "repos/o/r/issues"], runner=runner, sleep=sleeps.append, clock=lambda: 1000.0)
	assert result.rc == gar.RC_OK and sleeps == [60]


# ---------------------------------------------------------------------------
# Fallback and buckets
# ---------------------------------------------------------------------------

FALLBACK_CASES = [
	("empty", "", {}, REPO, "no_status"),
	("not_http", "garbage\r\n\r\n{}", {}, REPO, "no_status"),
	("no_blank_line", "HTTP/2.0 200 OK\r\nx-ratelimit-resource: core\r\nx-ratelimit-remaining: 5\r\nx-ratelimit-reset: 9", {}, REPO, "no_status"),
	("status_404", _hdr("404 Not Found", "5"), {}, REPO, "status_404"),
	("status_502", _hdr("502 Bad Gateway", "5"), {}, REPO, "status_502"),
	("graphql", _hdr("200 OK", "5", resource="graphql"), {}, REPO, "not_core"),
	("no_resource", _hdr("200 OK", "5", resource=""), {}, REPO, "not_core"),
	("non_numeric", _hdr("200 OK", "lots"), {}, REPO, "no_numbers"),
	("reset_zero", _hdr("200 OK", "5", "0"), {}, REPO, "no_numbers"),
	("remaining_too_long", _hdr("200 OK", "1234567890"), {}, REPO, "no_numbers"),
	("no_repo", _hdr("200 OK", "5"), {}, None, "no_repo"),
	("bad_repo", _hdr("200 OK", "5"), {}, "../x", "no_repo"),
	("bad_repo_slash", _hdr("200 OK", "5"), {}, "o/r/../x", "no_repo"),
	("disabled", _hdr("200 OK", "5"), {"GH_CORE_BUDGET_HEADER_READ_ENABLED": "false"}, REPO, "disabled"),
	("disabled_upper", _hdr("200 OK", "5"), {"GH_CORE_BUDGET_HEADER_READ_ENABLED": "FALSE"}, REPO, "disabled"),
]


@pytest.mark.parametrize("name,raw,env,repo,reason", FALLBACK_CASES, ids=[c[0] for c in FALLBACK_CASES])
def test_header_read_failure_falls_back_to_rate_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys,
		name: str, raw: str, env: dict[str, str], repo: str | None, reason: str) -> None:
	result = _bash(tmp_path, "_gh_rate_limit_reset_for_bucket core\n", core_hdr=raw, env_extra={"FAKE_RL_PAIR": RL_PAIR, **env}, repo=repo)
	assert result.stdout.strip() == RL_PAIR, (name, result.stdout, result.stderr)
	assert f"GH_CORE_BUDGET_READ outcome=fallback reason={reason} " in result.stderr, (name, result.stderr)
	if reason in ("disabled", "no_repo"):
		assert not any(c.startswith("api -i repos/") for c in _calls(tmp_path))
	for key in list(os.environ):
		if key.startswith("GH_CORE_BUDGET"):
			monkeypatch.delenv(key, raising=False)
	if repo is None:
		monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
	else:
		monkeypatch.setenv("GITHUB_REPOSITORY", repo)
	for key, value in env.items():
		monkeypatch.setenv(key, value)
	runner = _PyRunner(raw.encode())
	assert gar._rate_limit_reset("core", runner) == (2408, 3901)
	assert f"GH_CORE_BUDGET_READ outcome=fallback reason={reason} " in capsys.readouterr().err


def test_poll_floor_header_failure_keeps_rate_limit_result(tmp_path: Path) -> None:
	result = _bash(tmp_path, "rc=0; gh_poll_optional_step_gate unblock_scan || rc=$?; echo \"rc=${rc}\"\n",
		core_hdr=_hdr("404 Not Found", "5"), env_extra={"FAKE_RL_REMAINING": "1499"})
	assert "rc=1" in result.stdout
	assert "POLL_BUDGET_DEFER step=unblock_scan remaining=1499 floor=1500 outcome=deferred reason=floor" in result.stdout
	assert "api rate_limit --jq .resources.core.remaining" in _calls(tmp_path)


@pytest.mark.parametrize("bucket", ["graphql", "search"])
def test_graphql_and_search_buckets_still_read_rate_limit(tmp_path: Path, py_env, bucket: str) -> None:
	result = _bash(tmp_path, f"_gh_rate_limit_reset_for_bucket {bucket}\n", core_hdr=_hdr("200 OK", "5"),
		env_extra={"FAKE_RL_PAIR": RL_PAIR})
	assert result.stdout.strip() == RL_PAIR
	assert not any(c.startswith("api -i repos/") for c in _calls(tmp_path))
	assert any(f".resources.{bucket}.reset" in c for c in _calls(tmp_path))
	assert "GH_CORE_BUDGET_READ" not in result.stderr
	runner = _PyRunner(_hdr("200 OK", "5").encode())
	assert gar._rate_limit_reset(bucket, runner) == (2408, 3901)
	assert not any(c[:3] == ["gh", "api", "-i"] for c in runner.calls)


# ---------------------------------------------------------------------------
# Bash / Python parity
# ---------------------------------------------------------------------------

PARITY_CASES = [
	("ok_200", "HTTP/2.0 200 OK\r\nX-RateLimit-Resource: core\r\nX-RateLimit-Remaining: 4321\r\nX-RateLimit-Reset: 1798300000\r\n\r\n{\"id\":1}"),
	("refused_403", "HTTP/2.0 403 Forbidden\r\nx-ratelimit-resource: core\r\nx-ratelimit-remaining: 0\r\nx-ratelimit-reset: 1798300000\r\n\r\n{}"),
	("refused_429", "HTTP/1.1 429 Too Many Requests\r\nx-ratelimit-resource: core\r\nx-ratelimit-remaining: 0\r\nx-ratelimit-reset: 1798300000\r\n\r\n"),
	("upper_resource", "HTTP/2.0 200 OK\r\nx-ratelimit-resource: CORE\r\nx-ratelimit-remaining: 5\r\nx-ratelimit-reset: 9\r\n\r\n"),
	("leading_zeros", "HTTP/2.0 200 OK\r\nx-ratelimit-resource: core\r\nx-ratelimit-remaining: 0005\r\nx-ratelimit-reset: 0009\r\n\r\n{}"),
	("first_header_wins", "HTTP/2.0 200 OK\r\nx-ratelimit-resource: core\r\nx-ratelimit-remaining: 7\r\nx-ratelimit-remaining: 9\r\nx-ratelimit-reset: 9\r\n\r\n"),
	("empty_first_value", "HTTP/2.0 200 OK\r\nx-ratelimit-resource: core\r\nx-ratelimit-remaining:\r\nx-ratelimit-remaining: 9\r\nx-ratelimit-reset: 9\r\n\r\n"),
	("spaces", "HTTP/2.0 200 OK\r\nx-ratelimit-resource :  core  \r\nx-ratelimit-remaining:   12  \r\nx-ratelimit-reset:\t99\r\n\r\n"),
	("lf_only", "HTTP/2.0 200 OK\nx-ratelimit-resource: core\nx-ratelimit-remaining: 3\nx-ratelimit-reset: 9\n\n{}"),
	("headers_in_body_ignored", "HTTP/2.0 200 OK\r\nx-ratelimit-resource: core\r\n\r\nx-ratelimit-remaining: 9\r\nx-ratelimit-reset: 9\r\n"),
	("no_colon_line", "HTTP/2.0 200 OK\r\nweird line\r\nx-ratelimit-resource: core\r\nx-ratelimit-remaining: 3\r\nx-ratelimit-reset: 9\r\n\r\n"),
	("status_301", "HTTP/2.0 301 Moved\r\nx-ratelimit-resource: core\r\nx-ratelimit-remaining: 3\r\nx-ratelimit-reset: 9\r\n\r\n"),
	("reset_13_digits", "HTTP/2.0 200 OK\r\nx-ratelimit-resource: core\r\nx-ratelimit-remaining: 3\r\nx-ratelimit-reset: 1234567890123\r\n\r\n"),
	("negative", "HTTP/2.0 200 OK\r\nx-ratelimit-resource: core\r\nx-ratelimit-remaining: -3\r\nx-ratelimit-reset: 9\r\n\r\n"),
	("leading_blank", "\r\nHTTP/2.0 200 OK\r\nx-ratelimit-resource: core\r\nx-ratelimit-remaining: 3\r\nx-ratelimit-reset: 9\r\n\r\n"),
	("no_blank_line", "HTTP/2.0 200 OK\r\nx-ratelimit-resource: core\r\nx-ratelimit-remaining: 3\r\nx-ratelimit-reset: 9"),
	("empty", ""),
]


@pytest.mark.parametrize("name,raw", PARITY_CASES, ids=[c[0] for c in PARITY_CASES])
def test_bash_and_python_parse_header_fixtures_identically(tmp_path: Path, py_env, capsys, name: str, raw: str) -> None:
	result = _bash(tmp_path, "gh_core_budget_from_headers\n", core_hdr=raw)
	bash_out = result.stdout.strip()
	bash_pair = tuple(int(x) for x in bash_out.split()) if bash_out else (None, None)
	py_pair = gar._core_budget_from_headers(_PyRunner(raw.encode()))
	assert bash_pair == py_pair, (name, bash_out, py_pair, result.stderr)
	bash_log = [line for line in result.stderr.splitlines() if line.startswith("GH_CORE_BUDGET_READ ")]
	py_log = [line for line in capsys.readouterr().err.splitlines() if line.startswith("GH_CORE_BUDGET_READ ")]
	assert len(bash_log) == 1 and bash_log == py_log, (name, bash_log, py_log)


def test_parity_known_values(tmp_path: Path, py_env) -> None:
	raw = dict(PARITY_CASES)
	assert gar._core_budget_from_headers(_PyRunner(raw["ok_200"].encode())) == (1798300000, 4321)
	assert gar._core_budget_from_headers(_PyRunner(raw["refused_403"].encode())) == (1798300000, 0)
	assert gar._core_budget_from_headers(_PyRunner(raw["leading_zeros"].encode())) == (9, 5)
	assert gar._core_budget_from_headers(_PyRunner(raw["first_header_wins"].encode())) == (9, 7)
	assert gar._core_budget_from_headers(_PyRunner(raw["status_301"].encode())) == (None, None)


def test_log_line_never_contains_token_or_body(tmp_path: Path, py_env, capsys) -> None:
	raw = ("HTTP/2.0 200 OK\r\nx-secret: TOKEN-XYZ-123\r\nx-ratelimit-resource: core\r\nx-ratelimit-remaining: 3\r\n"
		"x-ratelimit-reset: 9\r\n\r\n{\"body\":\"SECRET-BODY-MARKER\"}")
	py_env.setenv("GH_TOKEN", "ghp_secret_token_value")
	result = _bash(tmp_path, "gh_core_budget_from_headers >/dev/null\n", core_hdr=raw, env_extra={"GH_TOKEN": "ghp_secret_token_value"})
	gar._core_budget_from_headers(_PyRunner(raw.encode()))
	for text in (result.stderr, result.stdout, capsys.readouterr().err):
		for secret in ("TOKEN-XYZ-123", "SECRET-BODY-MARKER", "ghp_secret_token_value"):
			assert secret not in text
