#!/usr/bin/env python3
"""Step deadline, phase breadcrumbs and no-verdict alert for hung validation runs (issue #11536).

Consumer validation runs hung until GitHub cancelled the 180-minute job, so
every always() step after `Run validation process` was skipped and the run
left no log, artifact or verdict. These tests pin:

- the `# BEGIN/END validation deadline` block in scripts/validate_process.sh
  (breadcrumb file and log line per phase, the deadline report, the TERM trap);
- the Phase 3 total cap next to the idle watchdog;
- the validate.yml step deadline and the Collect validation status fallback;
- the poller's once-per-run no-verdict comment and harness_deadline routing.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PROCESS = REPO_ROOT / "scripts" / "validate_process.sh"
POLLER = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "validate.yml"

PHASES = ("bootstrap", "discover", "generate", "render", "preflight", "canary", "self_heal", "provision", "harness", "diagnose", "fix_issues", "report")

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq unavailable")


def _deadline_block() -> str:
	text = PROCESS.read_text(encoding="utf-8")
	match = re.search(r"^# BEGIN validation deadline \(issue #11536\)\n.*?^# END validation deadline\n", text, re.M | re.S)
	assert match is not None
	return match.group(0)


def _stubs(calls: Path, status_file: Path) -> str:
	return (
		f"post_tracking_comment() {{ printf 'comment %s\\n' \"$1\" >> '{calls}'; }}\n"
		f"set_tracking_phase_label() {{ echo \"label $1\" >> '{calls}'; }}\n"
		f"write_result_files() {{ echo \"result $1 $4\" >> '{calls}'; jq -n --arg s \"$1\" --arg r \"$4\" '{{status: $s, raw_status: $r}}' > '{status_file}'; }}\n"
		f"tg_notify() {{ echo \"tg $2\" >> '{calls}'; }}\n"
		f"validation_owner_fixed() {{ echo \"owner $1 $2\" >> '{calls}'; }}\n"
		"validation_owner_comment_marker() { :; }\n"
	)


def _run_block(tmp_path: Path, body: str, *, wrap: list[str] | None = None, env: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess, Path, Path]:
	runtime = tmp_path / "runtime"
	runtime.mkdir(exist_ok=True)
	calls = tmp_path / "calls"
	status_file = runtime / "validation_status.json"
	script = (
		"set -euo pipefail\n"
		f"RUNTIME_DIR='{runtime}'\n"
		f"STATUS_FILE='{status_file}'\n"
		f"DIAGNOSE_RESULT_FILE='{runtime}/validation_diagnosis.json'\n"
		f"VALIDATION_LOG_FILE='{runtime}/validation.log'\n"
		+ _stubs(calls, status_file)
		+ _deadline_block()
		+ body
	)
	script_file = tmp_path / "run.sh"
	script_file.write_text(script, encoding="utf-8")
	base_env = {
		"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path),
		"GITHUB_REPOSITORY": "test-owner/test-repo", "TRACKING_ISSUE_RAW": "42",
	}
	result = subprocess.run(
		[*(wrap or []), "bash", str(script_file)], capture_output=True, text=True, timeout=60,
		env={**base_env, **(env or {})},
	)
	return result, runtime, calls


@pytest.mark.parametrize("phase", PHASES)
def test_breadcrumb_writes_the_phase_file_and_log_line(tmp_path: Path, phase: str) -> None:
	result, runtime, _ = _run_block(tmp_path, f"validation_phase_breadcrumb {phase} 'step one'\n", env={"SELF_HEAL_ATTEMPT": "1"})
	assert result.returncode == 0, result.stderr
	data = json.loads((runtime / "validation_phase.json").read_text(encoding="utf-8"))
	assert data["phase"] == phase
	assert data["detail"] == "step one"
	assert data["self_heal_attempt"] == 1
	assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", data["ts"])
	assert re.search(rf"^VALIDATION_PHASE phase={phase} detail=step one ts=\S+ attempt=1$", result.stdout, re.M)
	# The block itself leaves a bootstrap breadcrumb first.
	assert result.stdout.index("VALIDATION_PHASE phase=bootstrap") <= result.stdout.index(f"VALIDATION_PHASE phase={phase}")


def test_unknown_phase_and_unsafe_detail_are_neutralised(tmp_path: Path) -> None:
	detail = "npm test; rm -rf / $(id) `x`\n::error::spoof" + "y" * 300
	result, runtime, _ = _run_block(tmp_path, f"validation_phase_breadcrumb editor {json.dumps(detail)}\n")
	assert result.returncode == 0, result.stderr
	data = json.loads((runtime / "validation_phase.json").read_text(encoding="utf-8"))
	assert data["phase"] == "unknown"
	assert len(data["detail"]) <= 160
	assert re.fullmatch(r"[A-Za-z0-9 ._:/=+_-]*", data["detail"])
	for line in result.stdout.splitlines():
		assert not line.startswith("::"), line


def test_breadcrumb_write_failure_never_fails_the_run(tmp_path: Path) -> None:
	result, _, _ = _run_block(tmp_path, "VALIDATION_PHASE_FILE=/nonexistent-dir/x.json\nvalidation_phase_breadcrumb harness\necho still-running\n")
	assert result.returncode == 0, result.stderr
	assert "still-running" in result.stdout


def test_deadline_report_writes_harness_deadline_and_names_the_repo_check(tmp_path: Path) -> None:
	runtime = tmp_path / "runtime"
	runtime.mkdir()
	(runtime / "validation.log").write_text(
		"# repo-check start: npm ci\nok\n# repo-check start: npm run lint && echo `x`\nstill going\n", encoding="utf-8",
	)
	result, runtime, calls = _run_block(tmp_path, "validation_phase_breadcrumb harness\nvalidation_deadline_report harness phase3_total_cap\necho unreachable\n")
	assert result.returncode == 0, result.stderr
	assert "unreachable" not in result.stdout
	recorded = calls.read_text(encoding="utf-8")
	assert "owner harness_deadline harness" in recorded
	assert "label ai:validation-failed" in recorded
	assert "result fail harness_deadline" in recorded
	assert "tg ERROR" in recorded
	assert "Runtime validation harness error: step deadline reached" in recorded
	assert "raw_status=harness_deadline" in recorded
	assert "repo_check 2: npm run lint" in recorded
	status = json.loads((runtime / "validation_status.json").read_text(encoding="utf-8"))
	assert status["raw_status"] == "harness_deadline"
	assert status["deadline_phase"] == "harness"
	assert status["deadline_cause"] == "phase3_total_cap"
	diagnosis = json.loads((runtime / "validation_diagnosis.json").read_text(encoding="utf-8"))
	assert diagnosis["status"] == "harness_error" and diagnosis["fix_issues"] == []
	assert "VALIDATION_DEADLINE outcome=report phase=harness cause=phase3_total_cap" in result.stdout


def test_deadline_report_runs_once(tmp_path: Path) -> None:
	result, _, calls = _run_block(tmp_path, "VALIDATION_DEADLINE_REPORTED=1\nvalidation_deadline_report provision step_deadline\necho returned\n")
	assert result.returncode == 0, result.stderr
	assert "returned" in result.stdout
	assert not calls.exists()


def test_term_at_the_deadline_reports_the_current_phase(tmp_path: Path) -> None:
	if shutil.which("timeout") is None:
		pytest.skip("timeout unavailable")
	result, runtime, calls = _run_block(
		tmp_path, "validation_phase_breadcrumb provision 'dockerd start'\nsleep 600\necho unreachable\n",
		wrap=["timeout", "--signal=TERM", "--kill-after=20", "2"],
	)
	# timeout reports the deadline itself; the trap reported before exiting.
	assert result.returncode == 124, result.stderr
	assert "unreachable" not in result.stdout
	recorded = calls.read_text(encoding="utf-8")
	assert "owner harness_deadline provision" in recorded
	assert "result fail harness_deadline" in recorded
	status = json.loads((runtime / "validation_status.json").read_text(encoding="utf-8"))
	assert (status["deadline_phase"], status["deadline_cause"]) == ("provision", "step_deadline")


def test_deadline_epoch_defaults_and_is_inherited(tmp_path: Path) -> None:
	body = 'echo "epoch=${VALIDATION_DEADLINE_EPOCH} reserve=${VALIDATION_DEADLINE_RESERVE_SECS}"\nbash -c \'echo "child=${VALIDATION_DEADLINE_EPOCH}"\'\n'
	result, _, _ = _run_block(tmp_path, body, env={"VALIDATION_DEADLINE_EPOCH": "1234567890"})
	assert "epoch=1234567890 reserve=120" in result.stdout
	assert "child=1234567890" in result.stdout
	result, _, _ = _run_block(tmp_path, body, env={"VALIDATION_STEP_DEADLINE_MINUTES": "9999", "VALIDATION_DEADLINE_RESERVE_SECS": "x"})
	epoch = int(re.search(r"epoch=(\d+)", result.stdout).group(1))
	assert "reserve=120" in result.stdout
	now = int(subprocess.run(["date", "+%s"], capture_output=True, text=True).stdout)
	# Issue #11628: the fallback is the derived deadline (270 - 35 = 235).
	assert abs(epoch - (now + 235 * 60)) < 60
	# The exported step start is inherited by a re-exec; without it the start
	# implied by the deadline is exported.
	start_body = 'echo "start=${VALIDATION_STEP_START_EPOCH} minutes=${VALIDATION_STEP_DEADLINE_MINUTES}"\nbash -c \'echo "child_start=${VALIDATION_STEP_START_EPOCH}"\'\n'
	result, _, _ = _run_block(tmp_path, start_body, env={"VALIDATION_DEADLINE_EPOCH": "1234567890", "VALIDATION_STEP_START_EPOCH": "1234500000", "VALIDATION_STEP_DEADLINE_MINUTES": "200"})
	assert "start=1234500000 minutes=200" in result.stdout
	assert "child_start=1234500000" in result.stdout
	result, _, _ = _run_block(tmp_path, start_body, env={"VALIDATION_DEADLINE_EPOCH": "1234567890"})
	assert f"start={1234567890 - 235 * 60} minutes=235" in result.stdout
	assert f"child_start={1234567890 - 235 * 60}" in result.stdout


def test_validate_process_wires_breadcrumbs_and_the_phase3_total_cap() -> None:
	text = PROCESS.read_text(encoding="utf-8")
	for phase in PHASES[1:]:
		assert f"validation_phase_breadcrumb {phase}" in text, phase
	assert "trap 'validation_deadline_report \"${VALIDATION_CURRENT_PHASE:-unknown}\" step_deadline' TERM" in text
	assert '    harness_deadline) stage="deadline"; raw_status="harness_deadline" ;;' in text
	phase3 = text.split("# Phase 3: Execute validation harness", 1)[1].split("# Phase 4: Diagnose failures", 1)[0]
	# Idle watchdog is kept; a total cap is added after it.
	assert 'if [ "${IDLE_ELAPSED}" -ge "${IDLE_TIMEOUT_SECS}" ]; then' in phase3
	assert "VALIDATION_IDLE_KILLED=1" in phase3
	assert "PHASE3_TOTAL_DEADLINE_EPOCH=$(( VALIDATION_DEADLINE_EPOCH - VALIDATION_DEADLINE_RESERVE_SECS ))" in phase3
	assert 'if [ "$(date +%s)" -ge "${PHASE3_TOTAL_DEADLINE_EPOCH}" ]; then' in phase3
	assert "VALIDATION_TOTAL_CAP_KILLED=1" in phase3
	assert phase3.count("validation_deadline_report harness phase3_total_cap") == 1
	assert phase3.index("VALIDATION_TOTAL_CAP_KILLED=1") < phase3.rindex("validation_deadline_report harness phase3_total_cap")
	# The pre-start check runs before the harness breadcrumb and names the
	# phase that used up the time.
	pre_start = 'validation_deadline_report "${VALIDATION_CURRENT_PHASE:-unknown}" phase3_total_cap'
	assert phase3.index(pre_start) < phase3.index("validation_phase_breadcrumb harness") < phase3.index('run "${GENERATED_VALIDATE_SCRIPT_PATH}"')
	# Live repo-check sub-step breadcrumb in the watch loop.
	loop = phase3.split('while kill -0 "${VALIDATION_PID}" 2>/dev/null; do', 1)[1]
	assert "grep -a '# repo-check start:'" in loop
	assert 'validation_phase_breadcrumb harness "repo_check ${PHASE3_REPO_CHECK_COUNT}: ' in loop
	# The Phase 3 PID is only signalled while Phase 3 is current.
	assert '  if [ "${phase}" = "harness" ] && [[ "${VALIDATION_PID:-}" =~ ^[0-9]+$ ]]' in text
	# The self_heal breadcrumb comes after the early-return guards.
	heal = text.split("attempt_self_heal_and_reexec()\n{", 1)[1]
	assert heal.index("scripts/render_prompt.sh not found") < heal.index("validation_phase_breadcrumb self_heal")


def _workflow_step_body(name: str) -> str:
	text = WORKFLOW.read_text(encoding="utf-8")
	start = text.index(f"      - name: {name}\n")
	end = text.index("\n      - name: ", start + 1)
	return text[start:end]


def _validate_job_timeout_minutes(text: str) -> int:
	job = text.split("\n  validate:\n", 1)[1]
	match = re.search(r"^    timeout-minutes: (\d+)$", job, re.M)
	assert match is not None
	return int(match.group(1))


def test_run_step_deadline_is_derived_from_the_job_limit() -> None:
	"""Issue #11628: the step deadline and the job limit cannot drift apart."""
	text = WORKFLOW.read_text(encoding="utf-8")
	job_limit = _validate_job_timeout_minutes(text)
	assert job_limit == 270
	assert job_limit <= 360
	step = _workflow_step_body("Run validation process")
	backstop = int(re.search(r"^        timeout-minutes: (\d+)$", step, re.M).group(1))
	env_job = int(re.search(r"^          VALIDATION_JOB_TIMEOUT_MINUTES: '(\d+)'$", step, re.M).group(1))
	reserve = int(re.search(r"^          VALIDATION_DEADLINE_JOB_RESERVE_MINUTES: '(\d+)'$", step, re.M).group(1))
	grace_secs = int(re.search(r'validation_deadline_grace_secs="\$\{VALIDATION_DEADLINE_GRACE_SECS:-(\d+)\}"', step).group(1))
	deadline_max = env_job - reserve
	assert env_job == job_limit
	assert deadline_max >= 30
	assert deadline_max + reserve <= job_limit
	assert backstop <= job_limit
	assert backstop >= deadline_max + -(-grace_secs // 60)
	# The helper's defaults are the same numbers (§8).
	process = PROCESS.read_text(encoding="utf-8")
	assert f'validation_job_timeout_minutes="${{VALIDATION_JOB_TIMEOUT_MINUTES:-{job_limit}}}"' in process
	assert f'validation_job_reserve_minutes="${{VALIDATION_DEADLINE_JOB_RESERVE_MINUTES:-{reserve}}}"' in process
	assert f'validation_job_timeout_minutes="${{VALIDATION_JOB_TIMEOUT_MINUTES:-{job_limit}}}"' in step
	assert f'validation_job_reserve_minutes="${{VALIDATION_DEADLINE_JOB_RESERVE_MINUTES:-{reserve}}}"' in step
	assert "VALIDATION_STEP_DEADLINE_MINUTES: ${{ vars.VALIDATION_STEP_DEADLINE_MINUTES || '' }}" in step
	assert "export VALIDATION_STEP_DEADLINE_MINUTES VALIDATION_DEADLINE_EPOCH VALIDATION_STEP_START_EPOCH" in step
	assert 'timeout --signal=TERM --kill-after="${validation_deadline_grace_secs}" "$((validation_step_deadline_minutes * 60))" bash scripts/validate_process.sh || validate_process_rc=$?' in step
	assert '> "${RUNTIME_DIR}/validation_deadline_epoch"' in step
	assert "VALIDATION_DEADLINE outcome=step_timeout rc=${validate_process_rc}" in step
	# The Claude capacity-wait exit (80) is unchanged.
	assert 'if [ "${validate_process_rc}" -eq 80 ]; then' in step
	assert 'echo "CLAUDE_CAPACITY_WAIT=true" >> "${GITHUB_ENV}"' in step


def _run_step_resolution(tmp_path: Path, value: str | None) -> subprocess.CompletedProcess:
	step = _workflow_step_body("Run validation process")
	body = step.split("        run: |\n", 1)[1]
	body = "\n".join(line[10:] if line.startswith("          ") else line.strip() for line in body.splitlines())
	work = tmp_path / "work"
	(work / "scripts").mkdir(parents=True)
	(work / "scripts" / "validate_process.sh").write_text(
		'echo "minutes=${VALIDATION_STEP_DEADLINE_MINUTES} start=${VALIDATION_STEP_START_EPOCH} epoch=${VALIDATION_DEADLINE_EPOCH}"\n',
		encoding="utf-8",
	)
	runtime = tmp_path / "runtime"
	runtime.mkdir()
	env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path), "RUNTIME_DIR": str(runtime),
		"GITHUB_ENV": str(tmp_path / "github_env"),
		"VALIDATION_JOB_TIMEOUT_MINUTES": "270", "VALIDATION_DEADLINE_JOB_RESERVE_MINUTES": "35"}
	if value is not None:
		env["VALIDATION_STEP_DEADLINE_MINUTES"] = value
	return subprocess.run(["bash", "-c", body], cwd=work, capture_output=True, text=True, timeout=60, env=env)


@pytest.mark.parametrize(("value", "expected", "warned"), [
	(None, 235, False), ("", 235, False), ("200", 200, False), ("30", 30, False), ("235", 235, False),
	("236", 235, True), ("abc", 235, True), ("29", 235, True), ("150", 150, False),
])
def test_run_step_resolves_the_derived_deadline(tmp_path: Path, value: str | None, expected: int, warned: bool) -> None:
	if shutil.which("timeout") is None:
		pytest.skip("timeout unavailable")
	result = _run_step_resolution(tmp_path, value)
	assert result.returncode == 0, result.stderr
	match = re.search(r"^minutes=(\d+) start=(\d+) epoch=(\d+)$", result.stdout, re.M)
	assert match is not None, result.stdout
	minutes, start, epoch = (int(group) for group in match.groups())
	assert minutes == expected
	assert epoch - start == expected * 60
	assert (tmp_path / "runtime" / "validation_deadline_epoch").read_text(encoding="utf-8").strip() == str(epoch)
	warning = "::warning::VALIDATION_STEP_DEADLINE_MINUTES must be an integer from 30 to 235; using 235."
	assert (warning in result.stdout) is warned


def test_enforce_gives_harness_deadline_the_harness_exit_code(tmp_path: Path) -> None:
	step = _workflow_step_body("Enforce validation outcome")
	body = step.split("        run: |\n", 1)[1]
	body = "\n".join(line[10:] if line.startswith("          ") else line.strip() for line in body.splitlines())
	result = subprocess.run(
		["bash", "-c", body], capture_output=True, text=True, timeout=30,
		env={"PATH": os.environ.get("PATH", ""), "VALIDATION_STATUS": "fail", "VALIDATION_RAW_STATUS": "harness_deadline"},
	)
	assert result.returncode == 2, result.stderr
	assert "VALIDATE_ENFORCE outcome=fail status=fail raw_status=harness_deadline" in result.stdout


def _run_collect(tmp_path: Path, *, deadline: str | None, phase: str | None, extra_env: dict[str, str] | None = None) -> dict:
	step = _workflow_step_body("Collect validation status")
	body = step.split("        run: |\n", 1)[1]
	body = "\n".join(line[10:] if line.startswith("          ") else line.strip() for line in body.splitlines())
	runtime = tmp_path / "runtime"
	runtime.mkdir()
	if deadline is not None:
		(runtime / "validation_deadline_epoch").write_text(deadline + "\n", encoding="utf-8")
	if phase is not None:
		(runtime / "validation_phase.json").write_text(json.dumps({"phase": phase}), encoding="utf-8")
	output = tmp_path / "out"
	result = subprocess.run(
		["bash", "-c", body], capture_output=True, text=True, timeout=60,
		env={"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path), "RUNTIME_DIR": str(runtime),
			"GITHUB_OUTPUT": str(output), "SUPPORT_STAGING_OUTCOME": "success", **(extra_env or {})},
	)
	assert result.returncode == 0, result.stderr
	status = json.loads((runtime / "validation_status.json").read_text(encoding="utf-8"))
	status["_outputs"] = output.read_text(encoding="utf-8")
	return status


def test_collect_fallback_reports_harness_deadline_after_the_deadline(tmp_path: Path) -> None:
	status = _run_collect(tmp_path, deadline="1", phase="provision")
	assert status["raw_status"] == "harness_deadline"
	assert status["status"] == "error"
	assert status["deadline_phase"] == "provision"
	assert "provision" in status["summary"]


def test_collect_fallback_without_helper_keeps_the_heal_report_off(tmp_path: Path) -> None:
	status = _run_collect(tmp_path, deadline="1", phase="provision")
	assert status["failure_owner"] == "none"
	assert status["harness_report"] is False
	assert "harness_report=false" in status["_outputs"]


def test_collect_fallback_reports_harness_ownership_for_the_heal_intake(tmp_path: Path) -> None:
	env = {"VALIDATE_HELPER_STAGE_DIR": str(REPO_ROOT), "TRACKING_ISSUE": "42", "GITHUB_REPOSITORY": "owner/consumer"}
	status = _run_collect(tmp_path, deadline="1", phase="provision", extra_env=env)
	assert (status["failure_owner"], status["harness_stage"], status["harness_reason"]) == ("harness", "deadline", "harness_deadline")
	assert re.fullmatch(r"[0-9a-f]{64}", status["harness_fp"])
	assert status["harness_report"] is True
	outputs = status["_outputs"]
	assert "harness_report=true" in outputs and "harness_stage=deadline" in outputs
	assert re.search(r"^harness_signature_b64=[A-Za-z0-9+/=]{4,}$", outputs, re.M)
	(tmp_path / "off").mkdir()
	off = _run_collect(tmp_path / "off",deadline="1", phase="provision", extra_env={**env, "VALIDATION_HARNESS_HEAL_ENABLED": "false"})
	assert off["failure_owner"] == "none" and off["harness_report"] is False


def test_collect_fallback_keeps_a_bounced_fingerprint_unreported(tmp_path: Path) -> None:
	env = {"VALIDATE_HELPER_STAGE_DIR": str(REPO_ROOT), "TRACKING_ISSUE": "42", "GITHUB_REPOSITORY": "owner/consumer"}
	(tmp_path / "first").mkdir()
	first = _run_collect(tmp_path / "first", deadline="1", phase="provision", extra_env=env)
	fp = first["harness_fp"]
	assert re.fullmatch(r"[0-9a-f]{64}", fp)
	step = _workflow_step_body("Collect validation status")
	assert 'grep -qxF -- "${validation_deadline_fp}" "${validation_deadline_bounced}"' in step
	runtime = tmp_path / "bounced" / "runtime"
	runtime.mkdir(parents=True)
	(runtime / "validation_harness_bounced_fps.txt").write_text(fp + "\n", encoding="utf-8")
	# _run_collect creates the runtime dir itself, so seed it through a copy.
	body = step.split("        run: |\n", 1)[1]
	body = "\n".join(line[10:] if line.startswith("          ") else line.strip() for line in body.splitlines())
	(runtime / "validation_deadline_epoch").write_text("1\n", encoding="utf-8")
	(runtime / "validation_phase.json").write_text(json.dumps({"phase": "provision"}), encoding="utf-8")
	output = tmp_path / "bounced" / "out"
	result = subprocess.run(
		["bash", "-c", body], capture_output=True, text=True, timeout=60,
		env={"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path), "RUNTIME_DIR": str(runtime),
			"GITHUB_OUTPUT": str(output), "SUPPORT_STAGING_OUTCOME": "success", **env},
	)
	assert result.returncode == 0, result.stderr
	status = json.loads((runtime / "validation_status.json").read_text(encoding="utf-8"))
	assert status["raw_status"] == "harness_deadline"
	assert (status["failure_owner"], status["harness_report"], status["harness_fp"]) == ("none", False, "")


def test_editor_attempts_leave_a_breadcrumb_in_the_current_phase() -> None:
	text = PROCESS.read_text(encoding="utf-8")
	engine = text.split("run_validate_engine_attempt() {", 1)[1].split("\n}\n", 1)[0]
	assert 'validation_phase_breadcrumb "${VALIDATION_CURRENT_PHASE:-unknown}" "editor ${phase_name}"' in engine
	assert engine.index("validation_phase_breadcrumb") < engine.index("run_validate_codex_attempt")


def test_phase3_clears_the_reaped_pid_and_scans_to_the_last_newline() -> None:
	text = PROCESS.read_text(encoding="utf-8")
	assert 'VALIDATION_EXIT=$?\n# Reaped (issue #11536): a TERM from here on must not signal a reused PID.\nVALIDATION_PID=""\n' in text
	assert "PHASE3_REPO_CHECK_SCAN_OFFSET=$((PHASE3_REPO_CHECK_SCAN_OFFSET + phase3_scan_len))" in text


def test_collect_fallback_rejects_an_unsafe_phase(tmp_path: Path) -> None:
	status = _run_collect(tmp_path, deadline="1", phase="pro vision; rm")
	assert status["raw_status"] == "harness_deadline"
	assert status["deadline_phase"] == "unknown"


@pytest.mark.parametrize("deadline", [None, "99999999999", "12abc"])
def test_collect_fallback_keeps_codex_failure_otherwise(tmp_path: Path, deadline: str | None) -> None:
	status = _run_collect(tmp_path, deadline=deadline, phase="harness")
	assert status["raw_status"] == "codex_failure"


# Poller ---------------------------------------------------------------------

def _poller_function(name: str) -> str:
	text = POLLER.read_text(encoding="utf-8")
	match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.M | re.S)
	assert match is not None, name
	return match.group(0)


def _run_no_verdict(tmp_path: Path, *, run_info: dict, log_text: str | None, state: dict | None = None, calls_twice: bool = False, post_ok: bool = True) -> tuple[subprocess.CompletedProcess, list[str], dict]:
	text = POLLER.read_text(encoding="utf-8")
	allowlist = re.search(r'^VALIDATION_NO_VERDICT_PHASE_ALLOWLIST="[^"]*"\n', text, re.M)
	assert allowlist is not None
	state_file = tmp_path / "state.json"
	state_file.write_text(json.dumps(state or {"status": "validating"}), encoding="utf-8")
	calls = tmp_path / "calls"
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	if log_text is None:
		gh.write_text(f"#!/usr/bin/env bash\necho \"gh $*\" >> '{calls}'\nexit 1\n", encoding="utf-8")
	else:
		log_file = tmp_path / "job.log"
		log_file.write_text(log_text, encoding="utf-8")
		# Like the real gh, refuse a job log (ANSI codes) without --allow-escape-sequences.
		gh.write_text(
			f"#!/usr/bin/env bash\necho \"gh $*\" >> '{calls}'\n"
			"case \" $* \" in *' --allow-escape-sequences '*) ;; *) echo 'escape sequences refused' >&2; exit 1 ;; esac\n"
			f"cat '{log_file}'\n",
			encoding="utf-8",
		)
	gh.chmod(0o755)
	script = (
		"set -euo pipefail\n"
		f"STATE_FILE='{state_file}'\n"
		f"post_tracking_comment() {{ printf 'comment %s\\n' \"$1\" | tr '\\n' ' ' >> '{calls}'; echo >> '{calls}'; POST_TRACKING_COMMENT_LAST_OK={'true' if post_ok else 'false'}; }}\n"
		f"post_state_comment() {{ echo state >> '{calls}'; }}\n"
		+ allowlist.group(0)
		+ _poller_function("report_validation_no_verdict_run")
		+ "report_validation_no_verdict_run\n"
		+ ("report_validation_no_verdict_run\n" if calls_twice else "")
	)
	result = subprocess.run(
		["bash", "-c", script], capture_output=True, text=True, timeout=60,
		env={"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}", "HOME": str(tmp_path),
			"GITHUB_REPOSITORY": "owner/consumer",
			"LAST_VAL_RUN_INFO": json.dumps(run_info),
			"LAST_VAL_CONCLUSION": run_info.get("conclusion", ""),
			"LAST_VAL_RAW_STATUS": run_info.get("raw_status", "")},
	)
	recorded = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
	return result, recorded, json.loads(state_file.read_text(encoding="utf-8"))


RUN_INFO = {
	"run_id": "50210133109", "conclusion": "cancelled", "raw_status": "",
	"run_url": "https://github.com/owner/consumer/actions/runs/50210133109",
	"validate_job_id": "777", "stopped_step": "Run validation process",
}


def test_cancelled_run_posts_one_comment_naming_the_logged_phase(tmp_path: Path) -> None:
	log = "x VALIDATION_PHASE phase=generate detail=none\ny VALIDATION_PHASE phase=provision detail=none ts=t attempt=0\n"
	result, recorded, state = _run_no_verdict(tmp_path, run_info=RUN_INFO, log_text=log, calls_twice=True)
	assert result.returncode == 0, result.stderr
	assert [line for line in recorded if line.startswith("gh ")] == ["gh api --allow-escape-sequences repos/owner/consumer/actions/jobs/777/logs"]
	comments = [line for line in recorded if line.startswith("comment ")]
	assert len(comments) == 1
	assert "Runtime validation run ended without a verdict" in comments[0]
	assert "phase `provision`" in comments[0]
	assert RUN_INFO["run_url"] in comments[0]
	assert state["validation_no_verdict_reported_run_id"] == "50210133109"
	assert state["validation_no_verdict_phase"] == "provision"
	assert "VALIDATION_NO_VERDICT run_id=50210133109 conclusion=cancelled phase=provision source=log outcome=commented" in result.stdout


def test_log_read_failure_falls_back_to_the_stopped_step(tmp_path: Path) -> None:
	result, recorded, state = _run_no_verdict(tmp_path, run_info=RUN_INFO, log_text=None)
	assert result.returncode == 0, result.stderr
	assert any("step `Run validation process`" in line for line in recorded)
	assert state["validation_no_verdict_phase"] == "Run validation process"
	assert "source=steps" in result.stdout


def test_a_phase_outside_the_allowlist_is_rejected(tmp_path: Path) -> None:
	info = dict(RUN_INFO, stopped_step="")
	result, recorded, state = _run_no_verdict(tmp_path, run_info=info, log_text="VALIDATION_PHASE phase=evil_phase\n")
	assert result.returncode == 0, result.stderr
	assert state["validation_no_verdict_phase"] == "unknown"
	assert "evil_phase" not in "\n".join(recorded)
	assert "source=none" in result.stdout


def test_a_failed_post_is_not_marked_reported_and_is_retried(tmp_path: Path) -> None:
	log = "VALIDATION_PHASE phase=harness detail=none ts=t attempt=0\n"
	result, recorded, state = _run_no_verdict(tmp_path, run_info=RUN_INFO, log_text=log, calls_twice=True, post_ok=False)
	assert result.returncode == 0, result.stderr
	assert len([line for line in recorded if line.startswith("comment ")]) == 2
	assert "validation_no_verdict_reported_run_id" not in state
	assert state["validation_no_verdict_run_id"] == "50210133109"
	assert state["validation_no_verdict_phase"] == "harness"
	assert "outcome=comment_failed" in result.stdout


def test_a_failure_killed_after_the_grace_is_reported_as_harness_deadline(tmp_path: Path) -> None:
	info = dict(RUN_INFO, conclusion="failure", raw_status="", stopped_step="Enforce validation outcome")
	log = (
		'echo "VALIDATION_DEADLINE outcome=collect_fallback phase=${validation_deadline_phase}"\n'
		"x VALIDATION_PHASE phase=provision detail=none ts=t attempt=0\n"
		"y VALIDATION_DEADLINE outcome=collect_fallback phase=provision\n"
	)
	result, recorded, state = _run_no_verdict(tmp_path, run_info=info, log_text=log)
	assert result.returncode == 0, result.stderr
	comments = [line for line in recorded if line.startswith("comment ")]
	assert len(comments) == 1
	assert "conclusion `failure` (raw_status `harness_deadline`)" in comments[0]
	assert "phase `provision`" in comments[0]
	assert state["validation_no_verdict_raw_status"] == "harness_deadline"
	assert state["validation_no_verdict_reported_run_id"] == "50210133109"


def test_a_failure_without_a_deadline_line_is_read_once_and_not_reported(tmp_path: Path) -> None:
	info = dict(RUN_INFO, conclusion="failure", raw_status="")
	# The echoed step script alone (unexpanded values) is not a deadline stop.
	log = 'echo "VALIDATION_DEADLINE outcome=step_timeout rc=${validate_process_rc} minutes=${m}"\nVALIDATION_PHASE phase=harness\n'
	result, recorded, state = _run_no_verdict(tmp_path, run_info=info, log_text=log, calls_twice=True)
	assert result.returncode == 0, result.stderr
	assert [line for line in recorded if line.startswith("comment ")] == []
	assert len([line for line in recorded if line.startswith("gh ")]) == 1
	assert state["validation_no_verdict_run_id"] == "50210133109"
	assert state["validation_no_verdict_raw_status"] == ""
	assert "validation_no_verdict_reported_run_id" not in state
	assert "outcome=not_deadline" in result.stdout


def test_a_failed_run_with_a_verdict_is_not_reported(tmp_path: Path) -> None:
	info = dict(RUN_INFO, conclusion="failure", raw_status="needs_fixes")
	result, recorded, state = _run_no_verdict(tmp_path, run_info=info, log_text="VALIDATION_PHASE phase=harness\n")
	assert result.returncode == 0, result.stderr
	assert recorded == []
	assert "validation_no_verdict_reported_run_id" not in state


def test_harness_deadline_routes_like_harness_error_in_the_poller() -> None:
	text = POLLER.read_text(encoding="utf-8")
	mark = _poller_function("mark_validation_failed")
	assert 'if [ "${validation_raw_status}" = "harness_error" ] || [ "${validation_raw_status}" = "harness_deadline" ]; then' in mark
	assert "reported \\`raw_status=${validation_raw_status}\\`" in mark
	hold = _poller_function("validation_harness_hold_active")
	assert '(.validation_last_raw_status == "harness_deadline")' in hold
	dispatch = _poller_function("dispatch_validation_if_needed")
	assert dispatch.index("report_validation_no_verdict_run || true") < dispatch.index('if [ "${validation_cap_counted}" -ge "${MAX_VALIDATION_DISPATCHES_PER_CYCLE}" ]; then')
	assert 'validation_cap_raw_status="harness_deadline"' in dispatch
	# The cap uses the stored phase and raw_status only for the current run.
	assert '= "${validation_cap_run_id}" ]; then' in dispatch
	assert '[ "${validation_cap_state_raw_status}" = "harness_deadline" ]' in dispatch
	run_info = _poller_function("get_last_validation_run_info")
	assert '"validate_job_id":"","stopped_step":""' in run_info
	# `gh run view` has no `outputs` JSON field; requesting it failed the view.
	assert '--json jobs,conclusion 2>/dev/null)"' in run_info
	assert "jobs,conclusion,outputs" not in run_info
	# Every other harness-class gate also accepts harness_deadline.
	assert '$r == "harness_error" or $r == "harness_deadline"' in text
	assert '[ "${LAST_VALIDATION_RAW_STATUS_FOR_JUDGE}" = "harness_deadline" ]' in text
	assert text.count('(raw_status_text != "harness_deadline")') == 2
	post = _poller_function("post_tracking_comment")
	assert 'POST_TRACKING_COMMENT_LAST_OK="true"' in post
	assert "§14 audit" in text


def test_infer_validation_raw_status_reads_harness_deadline(tmp_path: Path) -> None:
	script = _poller_function("infer_validation_raw_status") + (
		'LAST_VAL_RAW_STATUS=""\n'
		'infer_validation_raw_status "Runtime validation harness error: ended without a verdict. raw_status=harness_deadline phase=provision."\n'
		'infer_validation_raw_status "Runtime validation harness error: ended without a verdict. raw_status=harness_error"\n'
	)
	result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
	assert result.returncode == 0, result.stderr
	assert result.stdout.splitlines() == ["harness_deadline", "harness_error"]
