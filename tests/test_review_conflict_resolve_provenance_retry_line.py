#!/usr/bin/env python3
"""Contract tests for the RESOLVER_PROVENANCE_RETRY log line (issue #11906).

scripts/review_conflict_resolve.sh prints one
``RESOLVER_PROVENANCE_RETRY attempt=<n> outcome=recovered|repeat regions=<n>
integration_sync=true|false`` line when an attempt-loop provenance check runs
after an earlier provenance failure in the same run, so the provenance retry
budget (RESOLVER_PROVENANCE_RETRY_MAX) can be tuned from data. The line is
log-only: no API call, no exit-status change, printed before the park.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
RESOLVE_SCRIPT = REPO_ROOT / "scripts" / "review_conflict_resolve.sh"
HELPER = "_resolver_provenance_retry_line"
LINE_RE = re.compile(
	r"^RESOLVER_PROVENANCE_RETRY attempt=\d+ outcome=(recovered|repeat) regions=\d+ integration_sync=(true|false)$"
)
SUCCEEDED = 'echo "Conflict resolver succeeded on attempt ${attempt} (soft validation passed)."'
LOOP_START = "    if ! _verify_resolution_provenance; then\n"
INCREMENT = "      _resolver_provenance_failures=$((_resolver_provenance_failures + 1))\n"
TERMINAL_IF = 'if [ "${_resolver_provenance_failures}" -gt "${RESOLVER_PROVENANCE_RETRY_MAX}" ]'

# The clamp block must stay byte-identical: this change is log-only.
CLAMP_BLOCK = """RESOLVER_PROVENANCE_RETRY_MAX="${RESOLVER_PROVENANCE_RETRY_MAX:-1}"
# Clamp to 0..1: the plan allows at most one provenance retry per run, so a
# second provenance failure always escalates.
if [[ "${RESOLVER_PROVENANCE_RETRY_MAX}" =~ ^0*[01]$ ]]; then
  RESOLVER_PROVENANCE_RETRY_MAX="$((10#${RESOLVER_PROVENANCE_RETRY_MAX}))"
elif [[ "${RESOLVER_PROVENANCE_RETRY_MAX}" =~ ^[0-9]+$ ]]; then
  RESOLVER_PROVENANCE_RETRY_MAX=1
else
  echo "::warning::RESOLVER_PROVENANCE_RETRY_MAX is not a non-negative integer; falling back to 1."
  RESOLVER_PROVENANCE_RETRY_MAX=1
fi
"""

FAKE_GH = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "${FAKE_GH_LOG}"
exit 0
"""


def _src() -> str:
	return RESOLVE_SCRIPT.read_text(encoding="utf-8")


def _function(name: str) -> str:
	match = re.search(rf"^{re.escape(name)}\(\)\n\{{\n.*?\n\}}\n", _src(), re.M | re.S)
	assert match, f"function {name} not found"
	return match.group(0)


def _loop_slice() -> str:
	src = _src()
	start = src.index(LOOP_START)
	end = src.index(SUCCEEDED, start) + len(SUCCEEDED)
	return src[start:end] + "\n"


def _env(tmp: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
	env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_") and key not in ("BASH_ENV", "ENV", "IS_INTEGRATION_SYNC")}
	bin_dir = tmp / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text(FAKE_GH, encoding="utf-8")
	gh.chmod(0o755)
	(tmp / "github_env").write_text("", encoding="utf-8")
	env.update({
		"PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
		"FAKE_GH_LOG": str(tmp / "gh.log"),
		"PYTHONDONTWRITEBYTECODE": "1",
		"GITHUB_ENV": str(tmp / "github_env"),
	})
	env.update(extra or {})
	return env


def _run_loop(
	tmp: Path,
	*,
	failures: int,
	attempt: int,
	verify_rc: int,
	hunks: str = "0",
	integration: str | None = "false",
) -> subprocess.CompletedProcess[str]:
	extra = {"STUB_VERIFY_RC": str(verify_rc), "STUB_HUNKS": hunks}
	if integration is not None:
		extra["IS_INTEGRATION_SYNC"] = integration
	program = (
		"set -euo pipefail\n"
		+ _function(HELPER)
		+ "RESOLVER_PROVENANCE_RETRY_MAX=1\nINTEGRATION_SYNC_RESOLVER_MAX_ATTEMPTS=3\n"
		+ f"_resolver_provenance_failures={failures}\nattempt={attempt}\n_provenance_hunk_count=0\n"
		+ f"RESOLVER_FP_VIOLATIONS_FILE='{tmp / 'fp'}'\nRESOLVER_FP_VIOLATIONS_PREV_FILE='{tmp / 'fp_prev'}'\n"
		+ f"RESOLVER_FP_VERIFIER_OUTPUT_FILE='{tmp / 'missing_verifier_output'}'\n"
		+ f"RESOLVER_PROVENANCE_REJECTED_FILE='{tmp / 'rejected.tsv'}'\n"
		+ "_verify_resolution_provenance() { _provenance_hunk_count=\"${STUB_HUNKS}\"; return \"${STUB_VERIFY_RC}\"; }\n"
		+ "emit_conflict_resolver_substate() { :; }\n"
		# Issue #12912: the in-loop stacked-line check passes in these fixtures.
		+ "_verify_no_stacked_lines() { return 0; }\n"
		+ "_resolver_terminal_attempt_end() { :; }\n"
		+ "_persist_resolver_retry_state_from_current_failure() { :; }\n"
		+ "_resolver_provenance_record_failure_reason() { :; }\n"
		+ "sleep() { :; }\n"
		+ "_resolver_provenance_park() { echo PARK_CALLED; }\n"
		+ "for _once in 1; do\n" + _loop_slice() + "  break\ndone\n"
		+ 'echo "FAILURES=${_resolver_provenance_failures}"\necho REACHED_END\n'
	)
	return subprocess.run(["bash", "-c", program], env=_env(tmp, extra), capture_output=True, text=True, check=False)


def _retry_lines(stdout: str) -> list[str]:
	return [line for line in stdout.splitlines() if line.startswith("RESOLVER_PROVENANCE_RETRY")]


def _assert_safe(lines: list[str]) -> None:
	for line in lines:
		assert LINE_RE.match(line), line
		assert "/" not in line
		assert not re.search(r"[0-9a-f]{40}", line)


# ---------------------------------------------------------------------------
# Behaviour
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
	"integration,expected",
	[("true", "true"), ("false", "false"), ("TRUE", "false"), ("yes", "false"), (None, "false")],
)
def test_recovered_retry_prints_one_line_before_success(tmp_path, integration, expected):
	proc = _run_loop(tmp_path, failures=1, attempt=2, verify_rc=0, hunks="7", integration=integration)
	assert proc.returncode == 0, proc.stderr
	lines = _retry_lines(proc.stdout)
	assert lines == [f"RESOLVER_PROVENANCE_RETRY attempt=2 outcome=recovered regions=0 integration_sync={expected}"]
	_assert_safe(lines)
	out = proc.stdout.splitlines()
	succeeded = "Conflict resolver succeeded on attempt 2 (soft validation passed)."
	assert out.index(lines[0]) < out.index(succeeded)
	assert "REACHED_END" in proc.stdout
	assert not (tmp_path / "gh.log").exists()


@pytest.mark.parametrize("integration,expected", [("true", "true"), ("false", "false"), (None, "false")])
def test_repeat_failure_prints_line_before_park_on_terminal_path(tmp_path, integration, expected):
	proc = _run_loop(tmp_path, failures=1, attempt=2, verify_rc=1, hunks="4", integration=integration)
	assert proc.returncode == 1
	assert "REACHED_END" not in proc.stdout
	lines = _retry_lines(proc.stdout)
	assert lines == [f"RESOLVER_PROVENANCE_RETRY attempt=2 outcome=repeat regions=4 integration_sync={expected}"]
	_assert_safe(lines)
	out = proc.stdout.splitlines()
	error_idx = next(i for i, line in enumerate(out) if line.startswith("::error::Conflict resolver output contains"))
	assert out.index(lines[0]) < error_idx < out.index("PARK_CALLED")
	assert not (tmp_path / "gh.log").exists()


@pytest.mark.parametrize("hunks", ["", "abc", "-3", "1234567890", "3;rm"])
def test_repeat_with_unusable_region_count_prints_zero(tmp_path, hunks):
	proc = _run_loop(tmp_path, failures=1, attempt=2, verify_rc=1, hunks=hunks)
	assert proc.returncode == 1
	lines = _retry_lines(proc.stdout)
	assert lines == ["RESOLVER_PROVENANCE_RETRY attempt=2 outcome=repeat regions=0 integration_sync=false"]
	assert "PARK_CALLED" in proc.stdout


def test_first_attempt_passing_provenance_prints_no_line(tmp_path):
	proc = _run_loop(tmp_path, failures=0, attempt=1, verify_rc=0)
	assert proc.returncode == 0, proc.stderr
	assert "RESOLVER_PROVENANCE_RETRY" not in proc.stdout
	assert "Conflict resolver succeeded on attempt 1 (soft validation passed)." in proc.stdout


def test_first_attempt_failing_provenance_prints_no_line_and_retries(tmp_path):
	proc = _run_loop(tmp_path, failures=0, attempt=1, verify_rc=1, hunks="3")
	assert proc.returncode == 0, proc.stderr
	assert "RESOLVER_PROVENANCE_RETRY" not in proc.stdout
	assert "PARK_CALLED" not in proc.stdout
	assert "::warning::Conflict resolver attempt 1/3 failed provenance validation: foreign_hunks=3." in proc.stdout
	assert "FAILURES=1" in proc.stdout


# ---------------------------------------------------------------------------
# Helper unit checks (fail-open, normalisation)
# ---------------------------------------------------------------------------


def _run_helper(tmp: Path, call: str, extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
	program = "set -euo pipefail\n" + _function(HELPER) + call + '\necho "RC=$?" >&2\n'
	return subprocess.run(["bash", "-c", program], env=_env(tmp, extra), capture_output=True, text=True, check=False)


def test_helper_unset_hunk_count_prints_zero_regions(tmp_path):
	proc = _run_helper(tmp_path, "unset _provenance_hunk_count\n" + HELPER + " 2 repeat")
	assert proc.returncode == 0, proc.stderr
	assert _retry_lines(proc.stdout) == ["RESOLVER_PROVENANCE_RETRY attempt=2 outcome=repeat regions=0 integration_sync=false"]


def test_helper_non_numeric_attempt_prints_zero(tmp_path):
	proc = _run_helper(tmp_path, HELPER + " 'x/y' recovered")
	assert proc.returncode == 0, proc.stderr
	assert _retry_lines(proc.stdout) == ["RESOLVER_PROVENANCE_RETRY attempt=0 outcome=recovered regions=0 integration_sync=false"]


def test_helper_bad_outcome_prints_nothing_and_returns_zero(tmp_path):
	proc = _run_helper(tmp_path, HELPER + " 2 'model text here'")
	assert proc.returncode == 0, proc.stderr
	assert proc.stdout == ""
	assert "RC=0" in proc.stderr


def test_helper_closed_stdout_returns_zero(tmp_path):
	proc = _run_helper(tmp_path, HELPER + " 2 repeat >&-", {"_provenance_hunk_count": "5"})
	assert proc.returncode == 0, proc.stderr
	assert "RC=0" in proc.stderr
	assert not (tmp_path / "gh.log").exists()


# ---------------------------------------------------------------------------
# Source contracts
# ---------------------------------------------------------------------------


def test_repeat_call_sits_after_increment_before_terminal_branch():
	src = _src()
	start = src.index(LOOP_START)
	increment = src.index(INCREMENT, start)
	repeat_call = src.index(HELPER + ' "${attempt}" repeat || true', start)
	terminal = src.index(TERMINAL_IF, start)
	assert start < increment < repeat_call < terminal


def test_recovered_call_sits_between_block_close_and_success_echo():
	src = _src()
	start = src.index(LOOP_START)
	succeeded = src.index(SUCCEEDED, start)
	# Issue #12912: the in-loop stacked-line check sits between the recovered
	# line and the success echo; the provenance block closes before both.
	stacked = src.index("! _verify_no_stacked_lines; then", start)
	block_close = src.rindex("\n      continue\n    fi\n", start, stacked)
	recovered = src.index(HELPER + ' "${attempt}" recovered || true', start)
	assert block_close < recovered < stacked < succeeded


def test_helper_called_exactly_twice_and_never_in_combined_gate():
	src = _src()
	definition = _function(HELPER)
	rest = src.replace(definition, "")
	assert len(re.findall(rf"{HELPER} \"\$\{{attempt\}}\"", rest)) == 2
	assert HELPER not in _function("_resolver_combined_resolution_gate")


def test_helper_body_makes_no_api_call_or_env_write():
	body = _function(HELPER)
	assert "gh " not in body
	assert "GITHUB_ENV" not in body and "GITHUB_OUTPUT" not in body
	assert "curl" not in body


def test_retry_max_clamp_block_unchanged():
	assert _src().count(CLAMP_BLOCK) == 1
