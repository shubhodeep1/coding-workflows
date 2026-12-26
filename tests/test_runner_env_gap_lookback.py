#!/usr/bin/env python3
"""Look-back of the hourly runner env gap check (#11865).

A scheduled run scans from the newest successful scheduled run plus 10
minutes, between 70 and 360 minutes; a failed read keeps 70 and a manual run
keeps its since_minutes input. The step's run: body is executed under bash
with gh and python3 stubbed.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import subprocess
from pathlib import Path

import pytest

try:
	import yaml
except ImportError:  # pragma: no cover - the offline pre-push gate container may lack PyYAML
	yaml = None

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "runner-env-gap-check.yml"
STEP_NAME = "Scan do-runner job logs"
RUNS_PATH = "repos/shubhodeep1/coding-workflows/actions/workflows/runner-env-gap-check.yml/runs?status=success&event=schedule&per_page=1"


def _step_body_text_fallback(text: str) -> str:
	lines = text.splitlines()
	start = next(i for i, line in enumerate(lines) if line.strip() == f"- name: {STEP_NAME}")
	run_idx = next(i for i in range(start, len(lines)) if lines[i].strip() == "run: |")
	body: list[str] = []
	indent = None
	for line in lines[run_idx + 1:]:
		if not line.strip():
			body.append("")
			continue
		cur = len(line) - len(line.lstrip(" "))
		if indent is None:
			indent = cur
		if cur < indent:
			break
		body.append(line[indent:])
	return "\n".join(body).rstrip("\n") + "\n"


def _step_body() -> str:
	text = WORKFLOW.read_text(encoding="utf-8")
	if yaml is None:
		return _step_body_text_fallback(text)
	data = yaml.safe_load(text)
	for step in data["jobs"]["env-gap-check"]["steps"]:
		if step.get("name") == STEP_NAME:
			return step["run"]
	raise AssertionError(f"step {STEP_NAME!r} not found")


def _iso(seconds_ago: int) -> str:
	when = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=seconds_ago)
	return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _run(
	tmp_path: Path, event: str, since: str, gh_out: str = "", gh_rc: int = 0, py_rc: int = 0, py_json: str = ""
) -> tuple[subprocess.CompletedProcess, Path, Path]:
	fake_bin = tmp_path / "bin"
	fake_bin.mkdir()
	gh_log = tmp_path / "gh.args"
	py_log = tmp_path / "python3.args"
	(fake_bin / "gh").write_text(
		"#!/usr/bin/env bash\n"
		'printf "%s\\n" "$@" >> "$FAKE_GH_LOG"\n'
		'if [ "${FAKE_GH_RC:-0}" != "0" ]; then exit "$FAKE_GH_RC"; fi\n'
		'printf "%s" "${FAKE_GH_OUT:-}"\n',
		encoding="utf-8",
	)
	(fake_bin / "python3").write_text(
		"#!/usr/bin/env bash\n"
		'printf "%s\\n" "$@" >> "$FAKE_PY_LOG"\n'
		'if [ -n "${FAKE_PY_JSON:-}" ]; then printf "%s" "$FAKE_PY_JSON" > "$RUNNER_TEMP/env-gap.json"; fi\n'
		'exit "${FAKE_PY_RC:-0}"\n',
		encoding="utf-8",
	)
	for stub in ("gh", "python3"):
		(fake_bin / stub).chmod(0o755)
	runner_temp = tmp_path / "runner_temp"
	runner_temp.mkdir()
	env = {
		"PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}",
		"HOME": str(tmp_path),
		"GH_TOKEN": "x",
		"GITHUB_REPOSITORY": "shubhodeep1/coding-workflows",
		"RUNNER_TEMP": str(runner_temp),
		"GITHUB_OUTPUT": str(tmp_path / "github_output"),
		"EVENT_NAME": event,
		"SINCE_MINUTES": since,
		"RUNNER_SCALER_REPOS": "o/a",
		"FAKE_GH_LOG": str(gh_log),
		"FAKE_PY_LOG": str(py_log),
		"FAKE_GH_OUT": gh_out,
		"FAKE_GH_RC": str(gh_rc),
		"FAKE_PY_RC": str(py_rc),
		"FAKE_PY_JSON": py_json,
	}
	proc = subprocess.run(
		["bash", "-c", _step_body()],
		cwd=tmp_path,
		env=env,
		capture_output=True,
		text=True,
		timeout=60,
	)
	return proc, gh_log, py_log


def _since_passed(py_log: Path) -> str:
	args = py_log.read_text(encoding="utf-8").splitlines()
	return args[args.index("--since-minutes") + 1]


def _assert_scan(proc: subprocess.CompletedProcess, py_log: Path, minutes: int, reason: str) -> None:
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert _since_passed(py_log) == str(minutes)
	assert f"ENV_GAP_CHECK lookback_minutes={minutes} reason={reason}" in proc.stdout


def test_step_body_parses_under_bash_n() -> None:
	subprocess.run(["bash", "-n"], input=_step_body(), text=True, check=True)


def test_schedule_one_hour_since_last_success_scans_default_70_minutes(tmp_path: Path) -> None:
	proc, gh_log, py_log = _run(tmp_path, "schedule", "70", gh_out=_iso(60 * 60))
	_assert_scan(proc, py_log, 70, "default")
	gh_args = gh_log.read_text(encoding="utf-8").splitlines()
	assert gh_args[0] == "api" and RUNS_PATH in gh_args


def test_schedule_two_hours_since_last_success_scans_130_minutes(tmp_path: Path) -> None:
	proc, _gh_log, py_log = _run(tmp_path, "schedule", "70", gh_out=_iso(120 * 60))
	_assert_scan(proc, py_log, 130, "catch_up")


def test_schedule_ten_hours_since_last_success_is_capped_at_360(tmp_path: Path) -> None:
	proc, _gh_log, py_log = _run(tmp_path, "schedule", "70", gh_out=_iso(600 * 60))
	_assert_scan(proc, py_log, 360, "capped")


@pytest.mark.parametrize(
	("gh_out", "gh_rc"),
	[
		("", 1),
		("", 0),
		("null", 0),
		("2026-13-99", 0),
		("2026-13-99T00:00:00Z", 0),
		("x; rm -rf /", 0),
	],
)
def test_schedule_failed_or_malformed_read_keeps_70(tmp_path: Path, gh_out: str, gh_rc: int) -> None:
	proc, _gh_log, py_log = _run(tmp_path, "schedule", "70", gh_out=gh_out, gh_rc=gh_rc)
	_assert_scan(proc, py_log, 70, "read_failed")
	assert "::warning::Env gap look-back kept at 70 minutes" in proc.stdout
	assert "rm -rf" not in proc.stdout


def test_schedule_future_last_success_keeps_70(tmp_path: Path) -> None:
	proc, _gh_log, py_log = _run(tmp_path, "schedule", "70", gh_out=_iso(-3600))
	_assert_scan(proc, py_log, 70, "read_failed")
	assert "in the future" in proc.stdout


def test_dispatch_keeps_its_input_and_skips_the_api_read(tmp_path: Path) -> None:
	proc, gh_log, py_log = _run(tmp_path, "workflow_dispatch", "180", gh_out=_iso(600 * 60))
	_assert_scan(proc, py_log, 180, "input")
	assert not gh_log.exists()


@pytest.mark.parametrize("bad", ["0", "000", "abc"])
def test_dispatch_invalid_input_still_rejected(tmp_path: Path, bad: str) -> None:
	proc, _gh_log, py_log = _run(tmp_path, "workflow_dispatch", bad)
	assert proc.returncode == 1
	assert "::error::since_minutes must be a positive integer" in proc.stdout
	assert not py_log.exists()


@pytest.mark.parametrize(
	("py_json", "expected_rc"),
	[
		('{"repos_failed": 1, "gaps": [{}]}', 1),
		('{"repos_failed": 0, "gaps": [{}]}', 0),
		("", 0),
		("not json", 0),
	],
)
def test_gap_run_with_failed_repo_listing_is_not_a_success(tmp_path: Path, py_json: str, expected_rc: int) -> None:
	# A gap run that also failed to list a repository must end failed, so the
	# next scheduled run does not treat its window as covered (#11865).
	proc, _gh_log, _py_log = _run(tmp_path, "schedule", "70", gh_out=_iso(60 * 60), py_rc=2, py_json=py_json)
	assert proc.returncode == expected_rc, proc.stdout + proc.stderr
	assert "rc=2" in (tmp_path / "github_output").read_text(encoding="utf-8")
	assert ("marking this run failed" in proc.stdout) == (expected_rc == 1)
	# A missing or unparseable summary fails open but says so in the log.
	assert ("Env gap summary unreadable" in proc.stdout) == (py_json in ("", "not json"))


def test_max_jobs_per_repo_limit_unchanged() -> None:
	assert "--max-jobs-per-repo" not in _step_body()
	assert re.search(r"EVENT_NAME: \$\{\{ github\.event_name \}\}", WORKFLOW.read_text(encoding="utf-8"))
