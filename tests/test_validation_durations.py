#!/usr/bin/env python3
"""Phase and repo-check durations and the 80% deadline warning (issue #11628).

Validation of a large consumer suite grew from 145 to 180 minutes before
anyone noticed. These tests pin:

- validation_durations.json, written by the `# BEGIN/END validation deadline`
  block in scripts/validate_process.sh (phase records from the breadcrumbs,
  repo-check records from `# repo-check start:` / `# repo-check duration:`);
- the `durations` object merged into validation_status.json;
- the once-per-job `::warning::` / VALIDATION_DEADLINE_WARN line at 80%;
- the `# repo-check duration:` line of scripts/run_validation_repo_checks.sh;
- the run summary rows and table, and the Collect validation status fallback.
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
REPO_CHECKS = REPO_ROOT / "scripts" / "run_validation_repo_checks.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "validate.yml"

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq unavailable")


def _deadline_block() -> str:
	text = PROCESS.read_text(encoding="utf-8")
	match = re.search(r"^# BEGIN validation deadline \(issue #11536\)\n.*?^# END validation deadline\n", text, re.M | re.S)
	assert match is not None
	return match.group(0)


def _fake_date(tmp_path: Path) -> tuple[Path, Path]:
	"""A `date` that answers `+%s` from a file, so durations are exact."""
	real_date = shutil.which("date")
	assert real_date is not None
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	now_file = tmp_path / "now"
	fake = bin_dir / "date"
	fake.write_text(
		"#!/usr/bin/env bash\n"
		f"if [ \"${{1:-}}\" = '+%s' ] && [ -f '{now_file}' ]; then cat '{now_file}'; exit 0; fi\n"
		f"exec '{real_date}' \"$@\"\n",
		encoding="utf-8",
	)
	fake.chmod(0o755)
	return bin_dir, now_file


def _run_block(tmp_path: Path, body: str, *, now: int = 1000, env: dict[str, str] | None = None, stubs: str = "") -> tuple[subprocess.CompletedProcess, Path]:
	runtime = tmp_path / "runtime"
	runtime.mkdir(exist_ok=True)
	bin_dir, now_file = _fake_date(tmp_path)
	now_file.write_text(f"{now}\n", encoding="utf-8")
	status_file = runtime / "validation_status.json"
	script = (
		"set -euo pipefail\n"
		f"RUNTIME_DIR='{runtime}'\n"
		f"STATUS_FILE='{status_file}'\n"
		f"DIAGNOSE_RESULT_FILE='{runtime}/validation_diagnosis.json'\n"
		f"VALIDATION_LOG_FILE='{runtime}/validation.log'\n"
		f"NOW_FILE='{now_file}'\n"
		"post_tracking_comment() { :; }\n"
		"set_tracking_phase_label() { :; }\n"
		"write_result_files() { jq -n --arg s \"$1\" --arg r \"$4\" '{status: $s, raw_status: $r}' > \"${STATUS_FILE}\"; }\n"
		"tg_notify() { :; }\n"
		"validation_owner_fixed() { :; }\n"
		"validation_owner_comment_marker() { :; }\n"
		+ stubs
		+ _deadline_block()
		+ body
	)
	script_file = tmp_path / "run.sh"
	script_file.write_text(script, encoding="utf-8")
	base_env = {
		"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}", "HOME": str(tmp_path),
		"GITHUB_REPOSITORY": "test-owner/test-repo", "TRACKING_ISSUE_RAW": "42",
		"VALIDATION_STEP_START_EPOCH": "1000", "VALIDATION_DEADLINE_EPOCH": "2000",
	}
	result = subprocess.run(["bash", str(script_file)], capture_output=True, text=True, timeout=60, env={**base_env, **(env or {})})
	return result, runtime


def _durations(runtime: Path) -> dict:
	return json.loads((runtime / "validation_durations.json").read_text(encoding="utf-8"))


# Phases ---------------------------------------------------------------------

def test_phase_transitions_record_closed_phases_with_seconds(tmp_path: Path) -> None:
	body = (
		'echo 1010 > "${NOW_FILE}"\nvalidation_phase_breadcrumb discover\n'
		'echo 1012 > "${NOW_FILE}"\nvalidation_phase_breadcrumb discover "sub step"\n'
		'echo 1030 > "${NOW_FILE}"\nvalidation_phase_breadcrumb render\n'
	)
	result, runtime = _run_block(tmp_path, body)
	assert result.returncode == 0, result.stderr
	data = _durations(runtime)
	assert data["schema"] == "validation_durations.v1"
	assert (data["step_start_epoch"], data["deadline_epoch"], data["threshold_pct"]) == (1000, 2000, 80)
	assert data["phases"] == [
		{"phase": "bootstrap", "secs": 10, "attempt": 0},
		{"phase": "discover", "secs": 20, "attempt": 0},
	]
	assert data["open_phase"] == {"phase": "render", "started_epoch": 1030, "attempt": 0}
	assert "VALIDATION_DURATION kind=phase name=bootstrap secs=10 attempt=0" in result.stdout
	assert "VALIDATION_DURATION kind=phase name=discover secs=20 attempt=0" in result.stdout
	assert result.stdout.count("kind=phase name=discover") == 1


def test_a_reexec_closes_the_phase_it_left(tmp_path: Path) -> None:
	result, runtime = _run_block(tmp_path, 'echo 1050 > "${NOW_FILE}"\nvalidation_phase_breadcrumb self_heal\n', env={"SELF_HEAL_ATTEMPT": "1"})
	assert result.returncode == 0, result.stderr
	# The re-exec starts at `bootstrap` again with the same runtime dir.
	result, runtime = _run_block(tmp_path, "", now=1100, env={"SELF_HEAL_ATTEMPT": "2"})
	assert result.returncode == 0, result.stderr
	data = _durations(runtime)
	assert data["phases"][-1] == {"phase": "self_heal", "secs": 50, "attempt": 1}
	assert data["open_phase"] == {"phase": "bootstrap", "started_epoch": 1100, "attempt": 2}
	assert "VALIDATION_DURATION kind=phase name=self_heal secs=50 attempt=1" in result.stdout


def test_phase_records_are_capped(tmp_path: Path) -> None:
	body = 'for i in $(seq 1 120); do validation_phase_breadcrumb discover; validation_phase_breadcrumb render; done\n'
	result, runtime = _run_block(tmp_path, body)
	assert result.returncode == 0, result.stderr
	assert len(_durations(runtime)["phases"]) == 100


def test_durations_write_failure_never_fails_the_run(tmp_path: Path) -> None:
	body = "VALIDATION_DURATIONS_FILE=/nonexistent-dir/d.json\nvalidation_phase_breadcrumb harness\nvalidation_durations_repo_check_event start 'npm ci'\necho still-running\n"
	result, _ = _run_block(tmp_path, body)
	assert result.returncode == 0, result.stderr
	assert "still-running" in result.stdout


# Repo checks ----------------------------------------------------------------

def test_repo_check_lines_record_observed_and_reported_durations(tmp_path: Path) -> None:
	long_command = "pytest " + "x" * 300
	body = (
		'validation_phase_breadcrumb harness\n'
		'echo 2000 > "${NOW_FILE}"\n'
		"validation_durations_repo_check_lines $'x # repo-check start: TOKEN=abc123 OTHER=\"s p\" npm ci\\n'\n"
		'echo 2007 > "${NOW_FILE}"\n'
		"validation_durations_repo_check_lines $'# repo-check start: npm run lint\\n# repo-check duration: 12s rc=1\\n# repo-check duration: 99999999s rc=0\\n'\n"
		f"validation_durations_repo_check_lines '# repo-check start: {long_command}'\n"
		"validation_durations_repo_check_lines $'# repo-check duration: abcs rc=0\\n# repo-check duration: 5s rc=x\\n'\n"
	)
	result, runtime = _run_block(tmp_path, body)
	assert result.returncode == 0, result.stderr
	data = _durations(runtime)
	assert data["repo_checks"] == [
		{"index": 1, "command": "TOKEN=_ OTHER=_ npm ci", "secs": 7, "source": "observed", "rc": None},
		{"index": 2, "command": "npm run lint", "secs": 12, "source": "reported", "rc": 1},
	]
	# The invalid duration lines left check 3 open.
	open_check = data["open_repo_check"]
	assert open_check["index"] == 3 and open_check["started_epoch"] == 2007
	assert len(open_check["command"]) <= 160
	assert re.fullmatch(r"[A-Za-z0-9 ._:/=+_-]*", open_check["command"])
	assert "abc123" not in (runtime / "validation_durations.json").read_text(encoding="utf-8")
	assert "VALIDATION_DURATION kind=repo_check index=1 secs=7 source=observed" in result.stdout
	assert "VALIDATION_DURATION kind=repo_check index=2 secs=12 source=reported" in result.stdout
	assert "99999999" not in result.stdout
	# Log lines carry no command text.
	for line in result.stdout.splitlines():
		if line.startswith("VALIDATION_DURATION "):
			assert "npm" not in line and "abc123" not in line
	# Closing after the harness ends records the open check as observed.
	result, runtime = _run_block(tmp_path, 'echo 2030 > "${NOW_FILE}"\nvalidation_durations_close_repo_check observed\n', now=2030)
	data = _durations(runtime)
	assert data["open_repo_check"] is None
	assert data["repo_checks"][-1]["index"] == 3 and data["repo_checks"][-1]["secs"] == 23


# Status file ----------------------------------------------------------------

def test_merge_fields_add_durations_to_the_status_file(tmp_path: Path) -> None:
	body = (
		'echo 1100 > "${NOW_FILE}"\nvalidation_phase_breadcrumb harness\n'
		"validation_durations_repo_check_lines '# repo-check start: npm test'\n"
		'echo 1500 > "${NOW_FILE}"\n'
		"jq -n '{status: \"pass\", raw_status: \"pass\"}' > \"${STATUS_FILE}\"\n"
		"validation_durations_merge_fields\n"
	)
	result, runtime = _run_block(tmp_path, body)
	assert result.returncode == 0, result.stderr
	status = json.loads((runtime / "validation_status.json").read_text(encoding="utf-8"))
	assert status["status"] == "pass" and status["raw_status"] == "pass"
	durations = status["durations"]
	assert durations["phases"] == [{"phase": "bootstrap", "secs": 100, "attempt": 0}]
	assert durations["open_phase"]["phase"] == "harness" and durations["open_phase"]["secs"] == 400
	assert durations["open_repo_check"]["command"] == "npm test" and durations["open_repo_check"]["secs"] == 400
	assert (durations["elapsed_secs"], durations["deadline_secs"], durations["deadline_used_pct"]) == (500, 1000, 50)
	assert durations["threshold_pct"] == 80 and durations["deadline_warned"] is False
	assert "VALIDATION_DURATION kind=total elapsed_secs=500 deadline_secs=1000 used_pct=50" in result.stdout


def test_merge_fields_warn_when_the_run_ends_past_the_threshold(tmp_path: Path) -> None:
	"""A run that crosses the threshold after its last breadcrumb still warns."""
	body = (
		"validation_phase_breadcrumb report\n"
		'echo 1850 > "${NOW_FILE}"\n'
		"jq -n '{status: \"pass\"}' > \"${STATUS_FILE}\"\n"
		"validation_durations_merge_fields\n"
	)
	result, runtime = _run_block(tmp_path, body)
	assert result.returncode == 0, result.stderr
	assert result.stdout.count("VALIDATION_DEADLINE_WARN pct=85 ") == 1
	durations = json.loads((runtime / "validation_status.json").read_text(encoding="utf-8"))["durations"]
	assert durations["deadline_used_pct"] == 85 and durations["deadline_warned"] is True


def test_merge_fields_skip_an_invalid_durations_file(tmp_path: Path) -> None:
	body = (
		"echo '{\"schema\": \"other\"}' > \"${VALIDATION_DURATIONS_FILE}\"\n"
		"jq -n '{status: \"fail\"}' > \"${STATUS_FILE}\"\n"
		"validation_durations_merge_fields\n"
	)
	result, runtime = _run_block(tmp_path, body)
	assert result.returncode == 0, result.stderr
	assert json.loads((runtime / "validation_status.json").read_text(encoding="utf-8")) == {"status": "fail"}


def test_write_result_files_merges_durations_and_the_deadline_report_carries_them(tmp_path: Path) -> None:
	text = PROCESS.read_text(encoding="utf-8")
	write_result = text.split("write_result_files()\n{", 1)[1].split("\n}\n", 1)[0]
	assert "  validation_owner_merge_fields\n  validation_durations_merge_fields || true\n" in write_result
	body = (
		"write_result_files() { jq -n --arg s \"$1\" --arg r \"$4\" '{status: $s, raw_status: $r}' > \"${STATUS_FILE}\"; validation_durations_merge_fields; }\n"
		'echo 1300 > "${NOW_FILE}"\nvalidation_phase_breadcrumb provision\n'
		'echo 1400 > "${NOW_FILE}"\nvalidation_deadline_report provision step_deadline\n'
	)
	result, runtime = _run_block(tmp_path, body)
	assert result.returncode == 0, result.stderr
	status = json.loads((runtime / "validation_status.json").read_text(encoding="utf-8"))
	assert status["raw_status"] == "harness_deadline"
	assert status["deadline_phase"] == "provision"
	assert status["durations"]["phases"] == [{"phase": "bootstrap", "secs": 300, "attempt": 0}]
	assert status["durations"]["open_phase"]["phase"] == "provision"


# 80% warning ----------------------------------------------------------------

def test_warning_fires_once_at_the_threshold(tmp_path: Path) -> None:
	body = (
		'echo 1790 > "${NOW_FILE}"\nvalidation_deadline_usage_check\necho mark-79\n'
		'echo 1800 > "${NOW_FILE}"\nvalidation_deadline_usage_check\nvalidation_deadline_usage_check\n'
		"validation_phase_breadcrumb harness\n"
		"bash -c 'echo \"child_warned=${VALIDATION_DEADLINE_WARNED}\"'\n"
	)
	result, runtime = _run_block(tmp_path, body)
	assert result.returncode == 0, result.stderr
	before, after = result.stdout.split("mark-79\n", 1)
	assert "VALIDATION_DEADLINE_WARN" not in before and "::warning::" not in before
	assert after.count("::warning::Validation has used 80% of its 16-minute step deadline (phase bootstrap).") == 1
	assert after.count("VALIDATION_DEADLINE_WARN pct=80 threshold_pct=80 elapsed_secs=800 deadline_secs=1000 phase=bootstrap") == 1
	assert "child_warned=1" in after
	assert _durations(runtime)["deadline_warned"] is True
	# The poller's no-verdict regex reads only `VALIDATION_DEADLINE outcome=`.
	assert "VALIDATION_DEADLINE outcome=" not in result.stdout


def test_an_inherited_warning_is_not_repeated(tmp_path: Path) -> None:
	result, _ = _run_block(tmp_path, 'echo 1950 > "${NOW_FILE}"\nvalidation_deadline_usage_check\n', env={"VALIDATION_DEADLINE_WARNED": "1"})
	assert result.returncode == 0, result.stderr
	assert "VALIDATION_DEADLINE_WARN" not in result.stdout


@pytest.mark.parametrize(("pct", "now", "warned"), [("90", 1850, False), ("90", 1900, True), ("10", 1800, True), ("10", 1790, False), ("abc", 1800, True)])
def test_the_threshold_override_is_range_checked(tmp_path: Path, pct: str, now: int, warned: bool) -> None:
	result, _ = _run_block(tmp_path, f'echo {now} > "${{NOW_FILE}}"\nvalidation_deadline_usage_check\n', env={"VALIDATION_DEADLINE_WARN_PCT": pct})
	assert result.returncode == 0, result.stderr
	assert ("VALIDATION_DEADLINE_WARN pct=" in result.stdout) is warned


def test_phase3_wiring() -> None:
	text = PROCESS.read_text(encoding="utf-8")
	phase3 = text.split("# Phase 3: Execute validation harness", 1)[1].split("# Phase 4: Diagnose failures", 1)[0]
	loop = phase3.split('while kill -0 "${VALIDATION_PID}" 2>/dev/null; do', 1)[1].split("\ndone\n", 1)[0]
	assert "grep -a -E '# repo-check (start:|duration: )'" in loop
	assert 'validation_durations_repo_check_lines "${phase3_new_lines}" || true' in loop
	assert "  validation_deadline_usage_check || true\n" in loop
	# A cut window starts at a `start:` line at both sites.
	assert phase3.count("tail -n 200 | sed -n '/# repo-check start:/,$p'") == 2
	after_wait = phase3.split('wait "${VALIDATION_PID}" 2>/dev/null', 1)[1]
	assert after_wait.index('validation_durations_repo_check_lines "${phase3_final_lines}"') < after_wait.index("validation_durations_close_repo_check observed || true")


# scripts/run_validation_repo_checks.sh -------------------------------------

def test_repo_checks_script_prints_a_duration_line_after_ok() -> None:
	result = subprocess.run(["bash", str(REPO_CHECKS), "true"], capture_output=True, text=True, timeout=60)
	assert result.returncode == 0, result.stderr
	lines = result.stdout.splitlines()
	assert lines[0] == "# repo-check start: true"
	ok = lines.index("# repo-check ok: true")
	assert re.fullmatch(r"# repo-check duration: \d+s rc=0", lines[ok + 1])


def test_repo_checks_script_prints_a_duration_line_after_failed() -> None:
	result = subprocess.run(["bash", str(REPO_CHECKS), "false"], capture_output=True, text=True, timeout=60)
	assert result.returncode == 1
	lines = result.stderr.splitlines()
	failed = lines.index("# repo-check failed: false rc=1 timeout_secs=600")
	assert re.fullmatch(r"# repo-check duration: \d+s rc=1", lines[failed + 1])


# Workflow steps -------------------------------------------------------------

def _workflow_step_run(name: str) -> str:
	text = WORKFLOW.read_text(encoding="utf-8")
	start = text.index(f"      - name: {name}\n")
	end = text.index("\n      - name: ", start + 1)
	body = text[start:end].split("        run: |\n", 1)[1]
	return "\n".join(line[10:] if line.startswith("          ") else line.strip() for line in body.splitlines())


def _durations_doc(now: int) -> dict:
	return {
		"schema": "validation_durations.v1", "step_start_epoch": now - 1000, "deadline_epoch": now + 200,
		"deadline_minutes": 20, "threshold_pct": 80, "deadline_warned": True,
		"open_phase": {"phase": "harness", "started_epoch": now - 100, "attempt": 0},
		"phases": [{"phase": "render", "secs": 42, "attempt": 0}],
		"open_repo_check": None,
		"repo_checks": [{"index": 1, "command": "npm run a|b `x`", "secs": 7, "source": "reported", "rc": 0}],
	}


def _run_summary(tmp_path: Path, setup) -> str:
	runtime = tmp_path / "runtime"
	runtime.mkdir()
	setup(runtime)
	summary = tmp_path / "summary.md"
	env = {
		"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path), "GITHUB_STEP_SUMMARY": str(summary),
		"MODEL_EDITOR": "m", "MODEL_REASONING_EFFORT": "e", "SUMMARY_TRACKING_ISSUE": "42",
		"SUMMARY_COMPOSE_FILE": "", "SUMMARY_TIMEOUT": "30", "SUMMARY_STATUS": "pass",
		"SUMMARY_TEXT": "ok", "SUMMARY_FAILURE_TEXT": "", "SUMMARY_RUNTIME_DIR": str(runtime),
	}
	result = subprocess.run(["bash", "-c", _workflow_step_run("Write run summary")], capture_output=True, text=True, timeout=60, env=env)
	assert result.returncode == 0, result.stderr
	return summary.read_text(encoding="utf-8")


def test_run_summary_renders_deadline_rows_and_the_durations_table(tmp_path: Path) -> None:
	now = int(subprocess.run(["date", "+%s"], capture_output=True, text=True).stdout)
	text = _run_summary(tmp_path, lambda runtime: (runtime / "validation_durations.json").write_text(json.dumps(_durations_doc(now)), encoding="utf-8"))
	assert "| Step deadline (minutes) | `20` |" in text
	assert re.search(r"^\| Elapsed \(minutes\) \| `1[67]` \|$", text, re.M)
	assert re.search(r"^\| Deadline used \| ⚠️ `8\d%` \(warn at 80%\) \|$", text, re.M)
	assert "### Validation durations" in text
	assert "| phase | `render` | 42 | attempt 0 |" in text
	assert re.search(r"^\| phase \(open\) \| `harness` \| 1\d\d \| attempt 0 \|$", text, re.M)
	assert "| repo check 1 | `npm run a\\|b x` | 7 | reported rc=0 |" in text
	assert "durations unavailable" not in text


def test_run_summary_uses_the_recorded_elapsed_time(tmp_path: Path) -> None:
	now = int(subprocess.run(["date", "+%s"], capture_output=True, text=True).stdout)
	doc = dict(_durations_doc(now), deadline_warned=False)

	def setup(runtime: Path) -> None:
		(runtime / "validation_durations.json").write_text(json.dumps(doc), encoding="utf-8")
		(runtime / "validation_status.json").write_text(json.dumps({"status": "pass", "durations": {"elapsed_secs": 600}}), encoding="utf-8")

	text = _run_summary(tmp_path, setup)
	assert "| Elapsed (minutes) | `10` |" in text
	assert "| Deadline used | `50%` (warn at 80%) |" in text


@pytest.mark.parametrize("kind", ["missing", "symlink", "oversized", "schema"])
def test_run_summary_reports_unavailable_durations(tmp_path: Path, kind: str) -> None:
	now = int(subprocess.run(["date", "+%s"], capture_output=True, text=True).stdout)

	def setup(runtime: Path) -> None:
		target = runtime / "validation_durations.json"
		if kind == "symlink":
			real = runtime.parent / "real.json"
			real.write_text(json.dumps(_durations_doc(now)), encoding="utf-8")
			target.symlink_to(real)
		elif kind == "oversized":
			doc = _durations_doc(now)
			doc["pad"] = "x" * 300000
			target.write_text(json.dumps(doc), encoding="utf-8")
		elif kind == "schema":
			target.write_text(json.dumps(dict(_durations_doc(now), schema="other")), encoding="utf-8")

	text = _run_summary(tmp_path, setup)
	assert "| Validation durations | durations unavailable |" in text
	assert "### Validation durations" not in text
	assert "| Status | `pass` |" in text


def _run_collect(tmp_path: Path, durations: dict | None) -> dict:
	runtime = tmp_path / "runtime"
	runtime.mkdir()
	(runtime / "validation_deadline_epoch").write_text("1\n", encoding="utf-8")
	(runtime / "validation_phase.json").write_text(json.dumps({"phase": "harness"}), encoding="utf-8")
	if durations is not None:
		(runtime / "validation_durations.json").write_text(json.dumps(durations), encoding="utf-8")
	result = subprocess.run(
		["bash", "-c", _workflow_step_run("Collect validation status")], capture_output=True, text=True, timeout=60,
		env={"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path), "RUNTIME_DIR": str(runtime),
			"GITHUB_OUTPUT": str(tmp_path / "out"), "SUPPORT_STAGING_OUTCOME": "success"},
	)
	assert result.returncode == 0, result.stderr
	return json.loads((runtime / "validation_status.json").read_text(encoding="utf-8"))


def test_collect_fallback_merges_durations(tmp_path: Path) -> None:
	doc = _durations_doc(5000)
	status = _run_collect(tmp_path, doc)
	assert status["raw_status"] == "harness_deadline"
	assert status["durations"]["phases"] == doc["phases"]
	assert status["durations"]["repo_checks"] == doc["repo_checks"]
	assert status["durations"]["open_phase"]["phase"] == "harness"
	assert status["durations"]["open_phase"]["secs"] >= 0
	assert status["durations"]["open_repo_check"] is None
	assert status["durations"]["deadline_secs"] == 1200
	assert status["durations"]["elapsed_secs"] >= 1000
	assert status["durations"]["deadline_used_pct"] == status["durations"]["elapsed_secs"] * 100 // 1200
	assert status["durations"]["deadline_warned"] is True


@pytest.mark.parametrize("doc", [None, {"schema": "other", "phases": []}])
def test_collect_fallback_ignores_missing_or_invalid_durations(tmp_path: Path, doc: dict | None) -> None:
	status = _run_collect(tmp_path, doc)
	assert status["raw_status"] == "harness_deadline"
	assert "durations" not in status
