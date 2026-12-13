#!/usr/bin/env python3
"""Issue #10225 review: deep verify fails closed on an unreadable jobs listing.

scripts/stable_e2e_step_deep_verify.sh reads each phase run's jobs through
gh_api_retry. A run whose listing could not be read used to pass as a
"spurious re-trigger" (zero jobs); it must now set deep_passed=false. A
rate-limit give-up (rc 75) or a permanent answer (rc 2) stops the retries at
once, a transient failure (rc 1) still retries, and a readable empty listing
still passes as a spurious re-trigger. These cases run the real script with
a stubbed gh_api_retry (the script only sources scripts/gh_helpers.sh when
gh_api_retry is not defined) and a no-op sleep.

Issue #11078: the workflow step prints one
`::error::DEEP_VERIFY_FAILED phase=<p> step=<s> reason=<r>` line per failure
after the script returns, so a truncated heal log still names the culprit.
The _run_step cases run the real step body from the workflow.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = "scripts/stable_e2e_step_deep_verify.sh"
DEEP_VERIFY_STEP = "Deep verify: inspect all workflow run steps"
PHASE_NAMES = ("Clarify", "Plan", "Implement", "Review/Edit")
PHASES = 4  # Clarify, Plan, Implement, Review/Edit

_STUB = r"""
gh_api_retry() {
  echo call >> "$CALLS"
  local stub_rc="$STUB_RC"
  if [ -n "${STUB_RC_SEQ:-}" ]; then
    # Per-call rc: the Nth call takes the Nth word of STUB_RC_SEQ.
    local stub_n stub_seq
    stub_n=$(wc -l < "$CALLS")
    read -r -a stub_seq <<< "$STUB_RC_SEQ"
    stub_rc="${stub_seq[$(( (stub_n - 1) % ${#stub_seq[@]} ))]}"
  fi
  if [ "$stub_rc" -ne 0 ]; then
    return "$stub_rc"
  fi
  printf '%s' "$STUB_BODY"
}
sleep() { :; }
"""


def _run(rc: int, body: dict | str | None = None, rc_seq: str = "") -> tuple[subprocess.CompletedProcess, int, str]:
	if shutil.which("jq") is None:
		import pytest

		pytest.skip("jq is required")
	with tempfile.TemporaryDirectory() as tmp:
		tmp_path = Path(tmp)
		calls = tmp_path / "calls"
		out = tmp_path / "github_output"
		out.write_text("", encoding="utf-8")
		env = {
			key: value
			for key, value in os.environ.items()
			if not key.startswith(("GH_RETRY", "GH_API_RETRY", "E2E_"))
		}
		env.update(
			CALLS=str(calls),
			STUB_RC=str(rc),
			STUB_RC_SEQ=rc_seq,
			STUB_BODY=body if isinstance(body, str) else json.dumps(body if body is not None else {"jobs": []}),
			GITHUB_OUTPUT=str(out),
			TEST_REPO="o/r",
			CLARIFY_RUN_ID="11",
			PLAN_RUN_ID="12",
			IMPL_RUN_ID="13",
			REVIEW_RUN_ID="14",
		)
		proc = subprocess.run(
			["bash", "-c", _STUB + f"source {SCRIPT}\n"],
			cwd=REPO_ROOT,
			env=env,
			capture_output=True,
			text=True,
			check=False,
			timeout=60,
		)
		n = len(calls.read_text(encoding="utf-8").splitlines()) if calls.exists() else 0
		return proc, n, out.read_text(encoding="utf-8")


def test_rate_limit_give_up_fails_closed_without_more_reads() -> None:
	proc, calls, output = _run(75)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "deep_passed=false" in output
	assert calls == PHASES  # no outer retry, no indexing-delay recheck
	assert "Jobs listing unavailable (gh_api_retry rc=75)" in proc.stdout
	assert "spurious re-trigger" not in proc.stdout


def test_permanent_failure_fails_closed_without_more_reads() -> None:
	proc, calls, output = _run(2)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "deep_passed=false" in output
	assert calls == PHASES
	assert "Jobs listing unavailable (gh_api_retry rc=2)" in proc.stdout
	assert "spurious re-trigger" not in proc.stdout


def test_transient_failure_retries_then_fails_closed() -> None:
	proc, calls, output = _run(1)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "deep_passed=false" in output
	assert calls == PHASES * (3 + 3)  # 3 outer rounds + 3 rechecks per phase
	assert "Jobs listing unavailable (gh_api_retry rc=1)" in proc.stdout
	assert "spurious re-trigger" not in proc.stdout


def test_readable_empty_listing_still_passes_as_spurious() -> None:
	proc, calls, output = _run(0, {"jobs": []})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "deep_passed=true" in output
	assert calls == PHASES * (1 + 3)
	assert "Run has no jobs after retries (spurious re-trigger) — OK" in proc.stdout
	assert "Jobs listing unavailable" not in proc.stdout


def test_empty_listing_then_failed_recheck_stays_spurious() -> None:
	# A listing read once (rc 0, zero jobs) counts as read: a recheck that then
	# hits a rate limit (rc 75) must not turn it into "listing unavailable".
	proc, calls, output = _run(0, {"jobs": []}, rc_seq="0 75")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "deep_passed=true" in output
	assert calls == PHASES * 2
	assert "Jobs listing unavailable" not in proc.stdout
	assert "Run has no jobs after retries (spurious re-trigger) — OK" in proc.stdout


def test_malformed_listing_then_failed_recheck_fails_closed() -> None:
	# An rc-0 reply that is not a jobs object is not a listing read: a recheck
	# that then hits a rate limit (rc 75) must fail closed, not pass as spurious.
	proc, calls, output = _run(0, "<html>not json</html>", rc_seq="0 75")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "deep_passed=false" in output
	assert calls == PHASES * 2
	assert "Jobs listing unavailable (gh_api_retry rc=75)" in proc.stdout
	assert "spurious re-trigger" not in proc.stdout


def test_successful_steps_pass() -> None:
	body = {"jobs": [{"conclusion": "success", "steps": [{"name": "Run", "conclusion": "success", "status": "completed"}]}]}
	proc, calls, output = _run(0, body)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "deep_passed=true" in output
	assert calls == PHASES


def _step_body() -> str:
	sys.path.insert(0, str(Path(__file__).resolve().parent))
	from test_test_and_mark_stable_step_scripts_contract import _e2e_steps, _raw, _step

	return _step(_e2e_steps(_raw()), DEEP_VERIFY_STEP)["run"]


def _run_step(rc: int = 0, body: dict | None = None, run_ids: dict | None = None) -> tuple[subprocess.CompletedProcess, list[str], list[str]]:
	"""Run the workflow's deep-verify step body; return (proc, error lines, deep_passed lines)."""
	if shutil.which("jq") is None:
		import pytest

		pytest.skip("jq is required")
	with tempfile.TemporaryDirectory() as tmp:
		tmp_path = Path(tmp)
		scripts = tmp_path / "stable-e2e-step-scripts"
		scripts.mkdir()
		shutil.copyfile(REPO_ROOT / SCRIPT, scripts / "stable_e2e_step_deep_verify.sh")
		out = tmp_path / "github_output"
		out.write_text("", encoding="utf-8")
		env = {
			key: value
			for key, value in os.environ.items()
			if not key.startswith(("GH_RETRY", "GH_API_RETRY", "E2E_"))
		}
		env.update(
			CALLS=str(tmp_path / "calls"),
			STUB_RC=str(rc),
			STUB_RC_SEQ="",
			STUB_BODY=json.dumps(body if body is not None else {"jobs": []}),
			GITHUB_OUTPUT=str(out),
			RUNNER_TEMP=str(tmp_path),
			STABLE_E2E_STEP_SCRIPTS_VERIFIED="true",
			TEST_REPO="o/r",
			CLARIFY_RUN_ID="101",
			PLAN_RUN_ID="102",
			IMPL_RUN_ID="103",
			REVIEW_RUN_ID="104",
		)
		env.update(run_ids or {})
		proc = subprocess.run(
			["bash", "-c", _STUB + _step_body()],
			cwd=REPO_ROOT,
			env=env,
			capture_output=True,
			text=True,
			check=False,
			timeout=60,
		)
		errors = [line for line in proc.stdout.splitlines() if line.startswith("::")]
		passed = [line for line in out.read_text(encoding="utf-8").splitlines() if line.startswith("deep_passed=")]
		return proc, errors, passed


def _jobs(*steps: tuple[str, str]) -> dict:
	return {"jobs": [{"conclusion": "success", "steps": [{"name": n, "conclusion": c, "status": "completed"} for n, c in steps]}]}


def test_step_names_failed_step_on_error_line() -> None:
	proc, errors, passed = _run_step(body=_jobs(("Checkout", "success"), ("Pre-push affected-test gate", "failure")))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert passed == ["deep_passed=false"]
	assert errors == [
		f"::error::DEEP_VERIFY_FAILED phase={phase} step=Pre-push affected-test gate reason=step_failed" for phase in PHASE_NAMES
	]


def test_step_names_missing_run_id() -> None:
	proc, errors, passed = _run_step(body=_jobs(("Checkout", "success")), run_ids={"CLARIFY_RUN_ID": ""})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert passed == ["deep_passed=false"]
	assert errors == ["::error::DEEP_VERIFY_FAILED phase=Clarify step=- reason=run_id_missing"]


def test_step_sanitizes_and_caps_step_name() -> None:
	name = "a::b%c\r" + "x" * 250
	proc, errors, passed = _run_step(body=_jobs((name, "failure")))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert passed == ["deep_passed=false"]
	expected = name.replace("\r", "").replace("%", "%25").replace("::", ":%3A")[:200]
	assert len(expected) == 200
	assert errors == [f"::error::DEEP_VERIFY_FAILED phase={phase} step={expected} reason=step_failed" for phase in PHASE_NAMES]


def test_step_keeps_backslash_n_inside_step_name() -> None:
	# jq @tsv writes a backslash as \\; decoding only the `\n` separator would split this name in two.
	name = "grep '\\n' a\\b"
	proc, errors, passed = _run_step(body=_jobs(("Checkout", "success"), (name, "failure")))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert passed == ["deep_passed=false"]
	assert errors == [f"::error::DEEP_VERIFY_FAILED phase={phase} step={name} reason=step_failed" for phase in PHASE_NAMES]


def test_step_keeps_embedded_newline_and_literal_separator_in_one_line() -> None:
	# A line feed inside a name (jq @tsv `\n`) and a literal `\n  - ` (jq @tsv `\\n  - `)
	# must not split the entry; the line feed is stripped from the error line.
	for name, shown in (("first\nsecond", "firstsecond"), ("a\\n  - b", "a\\n  - b")):
		proc, errors, passed = _run_step(body=_jobs(("Checkout", "success"), (name, "failure")))
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert passed == ["deep_passed=false"]
		assert errors == [f"::error::DEEP_VERIFY_FAILED phase={phase} step={shown} reason=step_failed" for phase in PHASE_NAMES]


def test_step_prints_no_error_line_when_all_steps_pass() -> None:
	proc, errors, passed = _run_step(body=_jobs(("Checkout", "success"), ("Run", "success")))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert passed == ["deep_passed=true"]
	assert errors == []
	assert "DEEP_VERIFY_FAILED" not in proc.stdout


def test_step_names_unavailable_listing() -> None:
	proc, errors, passed = _run_step(rc=75)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert passed == ["deep_passed=false"]
	assert errors == [f"::error::DEEP_VERIFY_FAILED phase={phase} step=- reason=listing_unavailable" for phase in PHASE_NAMES]


def test_step_names_runs_without_steps() -> None:
	proc, errors, passed = _run_step(body={"jobs": [{"conclusion": "success", "steps": []}]})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert passed == ["deep_passed=false"]
	assert errors == [f"::error::DEEP_VERIFY_FAILED phase={phase} step=- reason=no_steps" for phase in PHASE_NAMES]


def main() -> int:
	tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
	for test in tests:
		test()
	print(f"{len(tests)} passed")
	return 0


if __name__ == "__main__":
	sys.exit(main())
