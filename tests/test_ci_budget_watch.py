"""scripts/ci_budget_watch.py: early CI budget warnings that open one issue per finding."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "ci_budget_watch.py"
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import ci_budget_watch as cbw  # noqa: E402


def _tree(tmp_path: Path, sizes: dict[str, int], ci: dict, gate: dict | None = None) -> Path:
	wf = tmp_path / ".github" / "workflows"
	wf.mkdir(parents=True)
	for name, size in sizes.items():
		(wf / name).write_text("x" * size, encoding="utf-8")
	(wf / "ci.yml").write_text(yaml.safe_dump(ci), encoding="utf-8")
	if gate is not None:
		(wf / "test-and-mark-stable.yml").write_text(yaml.safe_dump(gate), encoding="utf-8")
	return tmp_path


CI = {"jobs": {"tests-a": {"timeout-minutes": 20}, "orchestrate-poll": {"timeout-minutes": 20}, "static": {"timeout-minutes": 15}}}


def _job(name: str, seconds: int, conclusion: str = "success") -> dict:
	return {"name": name, "started_at": "2026-10-09T10:00:00Z",
		"completed_at": f"2026-10-09T10:{seconds // 60:02d}:{seconds % 60:02d}Z", "conclusion": conclusion}


def test_workflow_size_findings_use_the_warn_threshold(tmp_path: Path) -> None:
	root = _tree(tmp_path, {"big.yml": 450_000, "small.yml": 10}, CI)
	findings = cbw.workflow_size_findings(root / ".github" / "workflows", 440_000)
	assert [(f["subject"], f["value"]) for f in findings] == [(".github/workflows/big.yml", 450_000)]


def test_job_duration_findings_match_matrix_jobs_and_skip_skipped(tmp_path: Path) -> None:
	root = _tree(tmp_path, {}, CI)
	timeouts = cbw.job_timeouts(root / ".github" / "workflows" / "ci.yml")
	jobs = [_job("tests-a", 19 * 60 + 36), _job("orchestrate-poll (2)", 16 * 60), _job("static", 5 * 60),
		_job("tests-a", 19 * 60, conclusion="skipped"), {"name": "unknown", "started_at": None, "completed_at": None}]
	findings = cbw.job_duration_findings(jobs, timeouts, 0.75)
	assert [(f["subject"], f["value"]) for f in findings] == [("tests-a", 1176), ("orchestrate-poll", 960)]
	assert findings[1]["job"] == "orchestrate-poll (2)"


def test_job_duration_findings_ignore_jobs_that_ran_no_step(tmp_path: Path, capsys) -> None:
	# #9559: a job cancelled while queued has started_at/completed_at 33m49s
	# apart but no step ran; that is wait time, not a near-timeout job.
	root = _tree(tmp_path, {}, CI)
	timeouts = cbw.job_timeouts(root / ".github" / "workflows" / "ci.yml")
	queued = {**_job("tests-a", 33 * 60 + 49, conclusion="cancelled"), "steps": []}
	assert cbw.job_duration_findings([queued], timeouts, 0.75) == []
	unstarted = {**queued, "steps": [{"name": "Set up job", "started_at": None}, {"name": "Run tests", "started_at": None}]}
	assert cbw.job_duration_findings([unstarted], timeouts, 0.75) == []
	assert "::notice::ci_budget_watch: job tests-a ran no step (conclusion=cancelled); duration not checked." in capsys.readouterr().out


def test_job_duration_findings_measure_from_first_started_step(tmp_path: Path) -> None:
	root = _tree(tmp_path, {}, CI)
	timeouts = cbw.job_timeouts(root / ".github" / "workflows" / "ci.yml")
	# Queued 15 minutes, then ran 5: no finding at a 20-minute timeout.
	job = {**_job("tests-a", 20 * 60), "steps": [
		{"name": "Run tests", "started_at": "2026-10-09T10:16:00Z"},
		{"name": "Set up job", "started_at": "2026-10-09T10:15:00Z"},
		{"name": "Post", "started_at": None},
	]}
	assert cbw.job_duration_findings([job], timeouts, 0.75) == []
	# A job that hit its timeout ran its steps; it is still reported.
	timed_out = {**_job("tests-a", 20 * 60, conclusion="cancelled"), "steps": [{"name": "Set up job", "started_at": "2026-10-09T10:00:00Z"}]}
	findings = cbw.job_duration_findings([timed_out], timeouts, 0.75)
	assert [(f["subject"], f["value"]) for f in findings] == [("tests-a", 1200)]


def test_job_duration_findings_drop_unparsable_step_starts(tmp_path: Path, capsys) -> None:
	# A malformed step time is dropped instead of moving the start later.
	root = _tree(tmp_path, {}, CI)
	timeouts = cbw.job_timeouts(root / ".github" / "workflows" / "ci.yml")
	job = {**_job("tests-a", 19 * 60), "steps": [
		{"name": "Run tests", "started_at": "2026-10-09T10:16:00Z"},
		{"name": "Broken", "started_at": "not-a-time"},
		{"name": "Set up job", "started_at": "2026-10-09T10:00:00"},
	]}
	findings = cbw.job_duration_findings([job], timeouts, 0.75)
	assert [(f["subject"], f["value"]) for f in findings] == [("tests-a", 1140)]
	# The no-step notice escapes the job name so it cannot end the command.
	queued = {**_job("tests-a\n::error::x", 60, conclusion="cancelled"), "steps": []}
	assert cbw.job_duration_findings([queued], {"tests-a\n::error::x": 20}, 0.75) == []
	assert "job tests-a%0A::error::x ran no step" in capsys.readouterr().out
	# A job still queued (no completed_at) has not run yet and is not logged.
	pending = {"name": "tests-a", "started_at": None, "completed_at": None, "conclusion": None, "steps": []}
	assert cbw.job_duration_findings([pending], timeouts, 0.75) == []
	assert "ci_budget_watch" not in capsys.readouterr().out


def test_job_duration_findings_log_jobs_with_no_usable_start(tmp_path: Path, capsys) -> None:
	# Every step time is malformed: the job is not measured, and that is logged.
	root = _tree(tmp_path, {}, CI)
	timeouts = cbw.job_timeouts(root / ".github" / "workflows" / "ci.yml")
	job = {**_job("tests-a", 19 * 60), "steps": [{"name": "Broken", "started_at": "not-a-time"}]}
	assert cbw.job_duration_findings([job], timeouts, 0.75) == []
	assert "::notice::ci_budget_watch: job tests-a has no usable start or completion time (conclusion=success); duration not checked." in capsys.readouterr().out
	# A malformed completed_at, or a null started_at with no steps list, is logged the same way.
	bad_end = {**_job("tests-a", 60), "completed_at": "not-a-time"}
	no_start = {**_job("tests-a", 60), "started_at": None}
	assert cbw.job_duration_findings([bad_end, no_start], timeouts, 0.75) == []
	assert capsys.readouterr().out.count("has no usable start or completion time") == 2
	# A non-string step start is ignored rather than crashing `_seconds`.
	numeric = {**_job("tests-a", 60), "steps": [{"name": "Odd", "started_at": 12345}]}
	assert cbw.job_duration_findings([numeric], timeouts, 0.75) == []
	assert "ran no step (conclusion=success)" in capsys.readouterr().out
	# A job still running has no completed_at and is skipped without a notice.
	running = {"name": "tests-a", "started_at": "2026-10-09T10:00:00Z", "completed_at": None, "conclusion": None}
	assert cbw.job_duration_findings([running], timeouts, 0.75) == []
	assert "ci_budget_watch" not in capsys.readouterr().out


def test_job_duration_findings_survive_non_string_job_times(tmp_path: Path, capsys) -> None:
	# A non-string job-level time is not measured and does not crash the check.
	root = _tree(tmp_path, {}, CI)
	timeouts = cbw.job_timeouts(root / ".github" / "workflows" / "ci.yml")
	odd_start = {**_job("tests-a", 60), "started_at": 12345}
	odd_end = {**_job("tests-a", 60), "completed_at": 12345}
	assert cbw.job_duration_findings([odd_start, odd_end, _job("tests-a", 19 * 60)], timeouts, 0.75)[0]["value"] == 1140
	assert capsys.readouterr().out.count("has no usable start or completion time") == 2


def test_issue_text_names_the_fix_and_carries_the_marker() -> None:
	size = {"kind": "workflow_size", "subject": ".github/workflows/review_autofix.yml", "value": 481_287, "limit": 480_000}
	assert cbw.issue_title(size) == "CI budget: .github/workflows/review_autofix.yml is 481,287 bytes (guard 480,000)"
	body = cbw.issue_body(size, "https://github.com/o/r/actions/runs/1")
	assert body.startswith("<!-- ai:ci-budget:v1 kind=workflow_size subject=.github/workflows/review_autofix.yml -->")
	assert "Never raise the guard." in body and "expanded_review_autofix_text()" in body
	# The 430,000-byte contract-test ceiling is the first limit the file hits (#10166).
	assert "430,000" in body and "480,000" in body and "512,000" in body
	assert body.index("430,000") < body.index("480,000")
	dur = {"kind": "job_duration", "subject": "tests-a", "value": 1176, "limit": 1200, "job": "tests-a"}
	assert cbw.issue_title(dur) == "CI budget: CI job tests-a took 19m36s of its 20-minute timeout"
	assert "Do not raise `timeout-minutes`" in cbw.issue_body(dur, "u")


def _fake_gh(tmp_path: Path, issues: list[dict], jobs: list[dict] | None, closed: list[dict] | None = None,
		gate_runs: list | None = None, gate_jobs: list[dict] | None = None,
		prev_runs: list | None = None, prev_jobs_by_run: dict[int, list[dict]] | None = None) -> dict[str, str]:
	# gate_runs None: the release-gate runs listing fails (exit 1), like any
	# unknown path. The gate jobs read answers for the first listed run id.
	# jobs None: this run's jobs read fails (exit 1).
	# prev_runs None: the earlier ci.yml runs listing fails (exit 1, #12256);
	# prev_jobs_by_run answers the jobs read of those earlier runs.
	gate_id = gate_runs[0].get("id") if gate_runs and isinstance(gate_runs[0], dict) else None
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	log = tmp_path / "gh.log"
	gh = bin_dir / "gh"
	gh.write_text(f"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
stdin = sys.stdin.read() if "--input" in args else ""
with open({str(log)!r}, "a") as fh:
    fh.write(json.dumps({{"args": args, "stdin": stdin, "token": os.environ.get("GH_TOKEN", "")}}) + "\\n")
path = args[1]
prev_jobs = json.loads({json.dumps({str(k): v for k, v in (prev_jobs_by_run or {}).items()})!r})
prev_id = path.split("/runs/", 1)[1].split("/", 1)[0] if "/actions/runs/" in path else ""
if {prev_runs is not None!r} and "actions/workflows/ci.yml/runs" in path:
    print(json.dumps({{"workflow_runs": {json.dumps(prev_runs)}}}))
elif prev_id in prev_jobs and path.endswith("/jobs?per_page=100"):
    print(json.dumps({{"jobs": prev_jobs[prev_id]}}))
elif {gate_runs is not None!r} and "actions/workflows/test-and-mark-stable.yml/runs" in path:
    print(json.dumps({{"workflow_runs": {json.dumps(gate_runs)}}}))
elif {gate_id is not None!r} and path.endswith("/runs/{gate_id}/jobs?per_page=100"):
    print(json.dumps({{"jobs": {json.dumps(gate_jobs or [])}}}))
elif {jobs is not None!r} and path.endswith("/jobs?per_page=100"):
    print(json.dumps({{"jobs": {json.dumps(jobs or [])}}}))
elif "issues?state=open" in path:
    print(json.dumps({json.dumps(issues)}))
elif "issues?state=closed" in path and {closed is not None!r}:
    print(json.dumps({json.dumps(closed or [])}))
elif path.endswith("/issues"):
    print(json.dumps({{"number": 77}}))
elif path.endswith("/labels"):
    print(json.dumps({{"name": "ai:ci-budget"}}))
else:
    sys.exit(1)
""", encoding="utf-8")
	gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
	return {"PATH": f"{bin_dir}:{os.environ['PATH']}", "LOG": str(log)}


def _run(root: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
	full = {k: v for k, v in os.environ.items() if not k.startswith(("CI_BUDGET_", "GITHUB_", "CI_RUNNER_LOAD_"))}
	full.update(env)
	return subprocess.run([sys.executable, str(SCRIPT), "--root", str(root), "--repo", "o/r", "--run-id", "9"],
		capture_output=True, text=True, env=full, timeout=60, check=False)


def test_opens_one_issue_per_new_finding_and_skips_existing(tmp_path: Path) -> None:
	root = _tree(tmp_path, {"big.yml": 450_000}, CI)
	existing = [{"number": 5, "body": cbw.marker("workflow_size", ".github/workflows/big.yml")}]
	env = _fake_gh(tmp_path, existing, [_job("tests-a", 19 * 60)])
	env.update({"GH_TOKEN": "job-token", "CI_BUDGET_ISSUE_TOKEN": "issue-pat"})
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	calls = [json.loads(line) for line in Path(env["LOG"]).read_text().splitlines()]
	created = [c for c in calls if c["args"][1].endswith("/issues")]
	assert len(created) == 1
	assert created[0]["token"] == "issue-pat"
	assert all(c["token"] == "job-token" for c in calls if c not in created)
	payload = json.loads(created[0]["stdin"])
	assert payload["labels"] == ["ai:ci-budget"]
	labels = [c for c in calls if c["args"][1].endswith("/labels")]
	assert len(labels) == 1 and calls.index(labels[0]) < calls.index(created[0])
	assert json.loads(labels[0]["stdin"])["name"] == "ai:ci-budget"
	assert payload["title"].startswith("CI budget: CI job tests-a took 19m00s")
	assert "::warning::CI_BUDGET kind=workflow_size" in result.stdout
	assert "action=opened number=77" in result.stdout


def test_matrix_jobs_sharing_a_subject_open_one_issue(tmp_path: Path) -> None:
	root = _tree(tmp_path, {}, CI)
	env = _fake_gh(tmp_path, [], [_job("orchestrate-poll (0)", 16 * 60), _job("orchestrate-poll (1)", 17 * 60)])
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	calls = [json.loads(line) for line in Path(env["LOG"]).read_text().splitlines()]
	assert len([c for c in calls if c["args"][1].endswith("/issues")]) == 1
	assert "subject=orchestrate-poll action=exists" in result.stdout


def _closed_issue(number: int, subject: str, hours_ago: float) -> dict:
	closed_at = (cbw.datetime.now(cbw.timezone.utc) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
	return {"number": number, "state": "closed", "closed_at": closed_at, "body": cbw.marker("job_duration", subject) + "\nbody"}


def _created(env: dict[str, str]) -> list[dict]:
	calls = [json.loads(line) for line in Path(env["LOG"]).read_text().splitlines()]
	return [c for c in calls if c["args"][1].endswith("/issues")]


def test_recently_closed_issue_holds_back_a_marginal_refile(tmp_path: Path) -> None:
	# orchestrate-poll was re-filed a few hours after each fix closed, for a
	# job just over the 75% warning ratio. Closed two days ago: not re-filed.
	root = _tree(tmp_path, {}, CI)
	env = _fake_gh(tmp_path, [], [_job("tests-a", 16 * 60)], closed=[_closed_issue(9447, "tests-a", 48), _closed_issue(9214, "tests-a", 300), _closed_issue(9000, "other-job", 1)])
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert _created(env) == []
	assert "CI_BUDGET_ISSUE kind=job_duration subject=tests-a action=cooldown closed_issue=9447 cooldown_days=7 urgent_ratio=0.9" in result.stdout
	assert "::warning::CI_BUDGET kind=job_duration subject=tests-a" in result.stdout
	calls = [json.loads(line) for line in Path(env["LOG"]).read_text().splitlines()]
	closed_reads = [c for c in calls if "issues?state=closed" in c["args"][1]]
	assert len(closed_reads) == 1 and "labels=ai:ci-budget" in closed_reads[0]["args"][1] and "per_page=50" in closed_reads[0]["args"][1]


@pytest.mark.parametrize("case", ["urgent", "cooldown_over", "cooldown_off", "closed_list_fails", "other_subject"])
def test_refile_cooldown_does_not_hide_an_urgent_or_old_finding(tmp_path: Path, case: str) -> None:
	root = _tree(tmp_path, {}, CI)
	seconds = 19 * 60 if case == "urgent" else 16 * 60
	closed: list[dict] | None = [_closed_issue(9447, "other-job" if case == "other_subject" else "tests-a", 24 * 9 if case == "cooldown_over" else 48)]
	if case == "closed_list_fails":
		closed = None
	env = _fake_gh(tmp_path, [], [_job("tests-a", seconds)], closed=closed)
	if case == "cooldown_off":
		env["CI_BUDGET_REFILE_COOLDOWN_DAYS"] = "0"
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert len(_created(env)) == 1, result.stdout
	assert "action=opened number=77" in result.stdout and "action=cooldown" not in result.stdout
	calls = [json.loads(line) for line in Path(env["LOG"]).read_text().splitlines()]
	# One closed-issue read, also for an urgent finding (#11870); none when the cooldown is off.
	assert len([c for c in calls if "issues?state=closed" in c["args"][1]]) == (0 if case == "cooldown_off" else 1)
	assert ("re-file cooldown not applied" in result.stdout) == (case == "closed_list_fails")


def test_default_warn_threshold_is_under_the_test_ceiling() -> None:
	# #10166: the old 440,000 default warned only after the 430,000-byte
	# contract tests had already failed on an unrelated PR's final CI.
	assert cbw.WORKFLOW_TEST_CEILING_BYTES == 430_000
	assert cbw.WORKFLOW_TEST_CEILING_BYTES - cbw.DEFAULT_WORKFLOW_WARN_BYTES >= 20_000
	assert cbw.WORKFLOW_TEST_CEILING_BYTES < cbw.HARD_WORKFLOW_GUARD_BYTES


def test_ci_workflow_is_under_the_test_ceiling() -> None:
	# #11186: the budget-watch issue tells the fixer that contract tests fail
	# at WORKFLOW_TEST_CEILING_BYTES; this makes that true for ci.yml too.
	# It lives here rather than in tests/test_workflow_file_size_limit.py,
	# which must stay self-contained: workflow-failure-heal's scope tests copy
	# that file into a fixture repo without ci.yml or ci_budget_watch.py and
	# expect its size-guard test to be the failure it reports.
	ci_workflow = REPO_ROOT / ".github" / "workflows" / "ci.yml"
	size = ci_workflow.stat().st_size
	assert size < cbw.WORKFLOW_TEST_CEILING_BYTES, (
		f".github/workflows/ci.yml is {size:,} bytes, at or above the "
		f"{cbw.WORKFLOW_TEST_CEILING_BYTES:,}-byte contract-test ceiling. Move the largest inline run: "
		"bodies into scripts/ (agents.md, 'Workflow file size limit'); do not raise the ceiling."
	)


def test_refile_cooldown_never_holds_back_a_workflow_size_finding(tmp_path: Path) -> None:
	# 0.9 of the 480,000-byte guard is above the 430,000-byte test ceiling, so
	# a size finding held back by the cooldown would let CI fail first (#10166).
	root = _tree(tmp_path, {"big.yml": 410_000}, CI)
	closed_at = (cbw.datetime.now(cbw.timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
	closed = [{"number": 9447, "state": "closed", "closed_at": closed_at, "body": cbw.marker("workflow_size", ".github/workflows/big.yml") + "\nbody"}]
	# tmp_path is not a git repository, so the HEAD commit time is unknown and
	# the stale-measurement check (#12097) does not apply either.
	env = _fake_gh(tmp_path, [], [], closed=closed)
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert len(_created(env)) == 1, result.stdout
	assert "CI_BUDGET_ISSUE kind=workflow_size subject=.github/workflows/big.yml action=opened number=77" in result.stdout
	assert "action=cooldown" not in result.stdout
	assert "action=stale_measurement" not in result.stdout


def test_recently_closed_issue_ignores_malformed_entries() -> None:
	now = cbw.datetime(2026, 11, 18, tzinfo=cbw.timezone.utc)
	finding = {"kind": "job_duration", "subject": "tests-a", "value": 960, "limit": 1200}
	body = cbw.marker("job_duration", "tests-a")
	issues = [None, "x", {"number": 1, "body": body}, {"number": 2, "body": body, "closed_at": "not a time"},
		{"number": 3, "body": body, "closed_at": "2026-11-17T00:00:00Z", "pull_request": {}},
		{"number": "4", "body": body, "closed_at": "2026-11-17T00:00:00Z"},
		{"number": 5, "body": body, "closed_at": "2026-11-16T00:00:00Z"}, {"number": 6, "body": body, "closed_at": "2026-11-17T00:00:00Z"}]
	assert cbw.recently_closed_issue(issues, finding, cooldown_days=7, now=now) == 6
	assert cbw.recently_closed_issue(issues, finding, cooldown_days=1, now=now) == 6
	assert cbw.recently_closed_issue(issues[:-1], finding, cooldown_days=1, now=now) is None
	assert cbw.recently_closed_issue(issues, finding, cooldown_days=0, now=now) is None


def test_api_failures_never_fail_the_job(tmp_path: Path) -> None:
	root = _tree(tmp_path, {"big.yml": 450_000}, CI)
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	(bin_dir / "gh").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
	(bin_dir / "gh").chmod(0o755)
	result = _run(root, {"PATH": f"{bin_dir}:{os.environ['PATH']}"})
	assert result.returncode == 0
	assert "could not read this run's jobs" in result.stdout
	assert "could not list open ai:ci-budget issues" in result.stdout


def test_ci_wiring() -> None:
	ci = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
	job = ci["jobs"]["budget-watch"]
	# Pushes to main and the scheduled full runs on main (issue #10156).
	assert job["if"] == "always() && (github.event_name == 'push' || github.event_name == 'schedule') && github.ref == 'refs/heads/main'"
	assert "tests-main-delta" in job["needs"]
	# Issue #10316: the delta shard legs are measured like any matrix job.
	assert "tests-main-delta-shards" in job["needs"]
	assert job["permissions"] == {"contents": "read", "actions": "read", "issues": "write"}
	assert "budget-watch" not in ci["jobs"]["lint"]["needs"]
	assert set(ci["jobs"]["lint"]["needs"]) <= set(job["needs"])
	assert "tests/test_ci_budget_watch.py" in (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
	env = next(step["env"] for step in job["steps"] if "CI_BUDGET_JOB_WARN_RATIO" in (step.get("env") or {}))
	assert env["CI_BUDGET_REFILE_COOLDOWN_DAYS"] == "${{ vars.CI_BUDGET_REFILE_COOLDOWN_DAYS || '7' }}"
	assert env["CI_BUDGET_REFILE_URGENT_RATIO"] == "${{ vars.CI_BUDGET_REFILE_URGENT_RATIO || '0.9' }}"
	# The workflow fallback is what CI uses; it must match the Python default (#10166).
	assert env["CI_BUDGET_WORKFLOW_WARN_BYTES"] == f"${{{{ vars.CI_BUDGET_WORKFLOW_WARN_BYTES || '{cbw.DEFAULT_WORKFLOW_WARN_BYTES}' }}}}"
	# Issue #10927: the daily runner-load line; workflow defaults match the script's.
	assert env["CI_RUNNER_LOAD_ENABLED"] == "${{ vars.CI_RUNNER_LOAD_ENABLED || 'true' }}"
	assert env["CI_RUNNER_LOAD_REPORT_HOUR_UTC"] == f"${{{{ vars.CI_RUNNER_LOAD_REPORT_HOUR_UTC || '{cbw.DEFAULT_RUNNER_LOAD_REPORT_HOUR_UTC}' }}}}"
	assert env["CI_RUNNER_LOAD_WARN_WAIT_MINUTES"] == f"${{{{ vars.CI_RUNNER_LOAD_WARN_WAIT_MINUTES || '{cbw.DEFAULT_RUNNER_LOAD_WARN_WAIT_MINUTES}' }}}}"
	# Issue #11704: the schedule-only consumer step comes after the existing
	# step (the `next` above finds the first), and only it holds GH_PAT.
	names = [step.get("name") for step in job["steps"]]
	consumer = next(step for step in job["steps"] if step.get("name") == "Check consumer review snapshot size and AI Validate time")
	assert names.index(consumer["name"]) > names.index("Check workflow sizes and CI job durations against their budgets")
	assert consumer["if"] == "github.event_name == 'schedule'"
	assert consumer["continue-on-error"] is True
	assert consumer["timeout-minutes"] == 3
	assert job["timeout-minutes"] == 8
	assert "--consumer-limits" in consumer["run"] and "pip install" not in consumer["run"]
	consumer_env = consumer["env"]
	assert consumer_env["CI_BUDGET_CONSUMER_READ_TOKEN"] == "${{ secrets.GH_PAT }}"
	assert consumer_env["GH_TOKEN"] == "${{ github.token }}"
	assert consumer_env["CI_BUDGET_REVIEW_SNAPSHOT_WARN_RATIO"] == f"${{{{ vars.CI_BUDGET_REVIEW_SNAPSHOT_WARN_RATIO || '{cbw.DEFAULT_REVIEW_SNAPSHOT_WARN_RATIO}' }}}}"
	for key in ("CI_BUDGET_JOB_WARN_RATIO", "CI_BUDGET_REFILE_COOLDOWN_DAYS", "CI_BUDGET_REFILE_URGENT_RATIO", "CI_RUNNER_LOAD_REPORT_HOUR_UTC", "CI_BUDGET_ISSUE_TOKEN"):
		assert consumer_env[key] == env[key], key
	assert all("secrets.GH_PAT" not in json.dumps(step) for step in job["steps"] if step is not consumer)


# ── Release gate (test-and-mark-stable.yml) job durations (#10220) ──

GATE_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "test-and-mark-stable.yml"
GATE = {"jobs": {"validate-scripts": {"timeout-minutes": 135}, "e2e-smoke-test": {"timeout-minutes": 360}}}
GATE_RUN_ID = 45927857867
# #11674: the post-split layout, 5 orchestrate-poll + 6 unit-tests legs under a
# 45-minute limit. GATE above stays the historical serial 135-minute job.
GATE_11674_TIMEOUT = 45
GATE_11674_INCLUDE = [{"leg": "orchestrate-poll", "index": i} for i in range(5)] + [{"leg": "unit-tests", "index": i} for i in range(6)]
GATE_11674 = {"jobs": {"validate-scripts": {"timeout-minutes": GATE_11674_TIMEOUT, "strategy": {"matrix": {"include": GATE_11674_INCLUDE}}},
	"e2e-smoke-test": {"timeout-minutes": 360}}}


def _job_at(name: str, minutes: float, *, start: str = "2026-11-27T02:34:00Z", step_offsets: tuple[float, ...] = (0,), conclusion: str = "success") -> dict:
	"""A finished job of `minutes` whose steps start at the given minute offsets (works above 59 minutes)."""
	begin = datetime.fromisoformat(start.replace("Z", "+00:00"))

	def at(offset: float) -> str:
		return (begin + timedelta(minutes=offset)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

	return {"name": name, "started_at": at(0), "completed_at": at(minutes), "conclusion": conclusion,
		"steps": [{"name": f"step {i}", "started_at": at(offset)} for i, offset in enumerate(step_offsets)]}


def _gate_run_45927857867_jobs() -> list[dict]:
	# validate-scripts ran 125 minutes in one serial job: setup, the
	# orchestrate-poll step (70.5 min) and the unit tests (51.1 min).
	return [
		_job_at("validate-scripts", 125, step_offsets=(0, 1, 2.4, 72.9, 124)),
		_job_at("e2e-smoke-test", 150, step_offsets=(0, 1)),
	]


def test_gate_run_45927857867_reports_validate_scripts(tmp_path: Path) -> None:
	# The serial 135-minute layout that run had (GATE); #11674 lowered the live limit to 45.
	root = _tree(tmp_path, {}, CI, gate=GATE)
	timeouts = cbw.job_timeouts(root / ".github" / "workflows" / "test-and-mark-stable.yml")
	findings = cbw.job_duration_findings(_gate_run_45927857867_jobs(), timeouts, 0.75, workflow="test-and-mark-stable.yml")
	assert len(findings) == 1, findings
	finding = findings[0]
	assert (finding["subject"], finding["value"], finding["limit"]) == ("test-and-mark-stable.yml/validate-scripts", 7500, 8100)
	assert finding["workflow"] == "test-and-mark-stable.yml" and finding["job"] == "validate-scripts"
	# ci.yml findings keep the bare subject and carry no workflow key.
	ci_finding = cbw.job_duration_findings([_job_at("validate-scripts", 125)], {"validate-scripts": 135}, 0.75)[0]
	assert ci_finding["subject"] == "validate-scripts" and "workflow" not in ci_finding


def test_gate_matrix_legs_under_the_ratio_report_nothing() -> None:
	# The live workflow's legs (#11674): `validate-scripts (<leg>, <index>)` under 45 minutes.
	timeouts = cbw.job_timeouts(GATE_WORKFLOW_PATH)
	assert timeouts["validate-scripts"] == GATE_11674_TIMEOUT
	legs = [_job_at("validate-scripts (orchestrate-poll, 0)", 19), _job_at("validate-scripts (unit-tests, 5)", 25)]
	assert cbw.job_duration_findings(legs, timeouts, 0.75, workflow="test-and-mark-stable.yml") == []
	# A leg at the ratio is reported under the base job's subject.
	slow = cbw.job_duration_findings([_job_at("validate-scripts (orchestrate-poll, 4)", 34)], timeouts, 0.75, workflow="test-and-mark-stable.yml")
	assert [(f["subject"], f["job"]) for f in slow] == [("test-and-mark-stable.yml/validate-scripts", "validate-scripts (orchestrate-poll, 4)")]


def test_gate_11674_legs_are_measured_against_the_45_minute_base(tmp_path: Path) -> None:
	root = _tree(tmp_path, {}, CI, gate=GATE_11674)
	timeouts = cbw.job_timeouts(root / ".github" / "workflows" / "test-and-mark-stable.yml")
	assert timeouts["validate-scripts"] == GATE_11674_TIMEOUT
	legs = [_job_at(f"validate-scripts (orchestrate-poll, {i})", 20) for i in range(5)]
	legs += [_job_at(f"validate-scripts (unit-tests, {i})", 25) for i in range(6)]
	assert cbw.job_duration_findings(legs, timeouts, 0.75, workflow="test-and-mark-stable.yml") == []
	# 34 of 45 minutes is past the 75% ratio: reported under the base job's subject.
	slow = cbw.job_duration_findings([_job_at("validate-scripts (unit-tests, 3)", 34)], timeouts, 0.75, workflow="test-and-mark-stable.yml")
	assert [(f["subject"], f["job"], f["value"], f["limit"]) for f in slow] == [
		("test-and-mark-stable.yml/validate-scripts", "validate-scripts (unit-tests, 3)", 2040, 2700)]


def test_gate_issue_text_names_the_gate_workflow() -> None:
	finding = {"kind": "job_duration", "subject": "test-and-mark-stable.yml/validate-scripts", "value": 7500, "limit": 8100,
		"job": "validate-scripts", "workflow": "test-and-mark-stable.yml"}
	assert cbw.issue_title(finding) == "CI budget: release gate job validate-scripts (test-and-mark-stable.yml) took 125m00s of its 135-minute timeout"
	body = cbw.issue_body(finding, "u")
	assert body.startswith("<!-- ai:ci-budget:v1 kind=job_duration subject=test-and-mark-stable.yml/validate-scripts -->\n")
	assert "`.github/workflows/test-and-mark-stable.yml`" in body and "Do not raise `timeout-minutes`." in body
	assert "Opened automatically by the `budget-watch` job" in body


def test_gate_findings_go_through_the_issue_path(tmp_path: Path) -> None:
	root = _tree(tmp_path, {}, CI, gate=GATE)
	env = _fake_gh(tmp_path, [], [], gate_runs=[{"id": GATE_RUN_ID}], gate_jobs=_gate_run_45927857867_jobs())
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert "::warning::CI_BUDGET kind=job_duration subject=test-and-mark-stable.yml/validate-scripts value=7500 limit=8100" in result.stdout
	assert f"CI_BUDGET_GATE outcome=read run_id={GATE_RUN_ID} jobs=2 findings=1" in result.stdout
	created = _created(env)
	assert len(created) == 1
	payload = json.loads(created[0]["stdin"])
	assert payload["title"].startswith("CI budget: release gate job validate-scripts (test-and-mark-stable.yml) took 125m00s")
	assert payload["labels"] == ["ai:ci-budget"]
	assert f"Measured run: https://github.com/o/r/actions/runs/{GATE_RUN_ID}" in payload["body"]
	calls = [json.loads(line) for line in Path(env["LOG"]).read_text().splitlines()]
	runs_reads = [c for c in calls if "actions/workflows/test-and-mark-stable.yml/runs" in c["args"][1]]
	assert len(runs_reads) == 1 and "status=completed" in runs_reads[0]["args"][1] and "per_page=1" in runs_reads[0]["args"][1]
	assert len([c for c in calls if c["args"][1].endswith(f"/runs/{GATE_RUN_ID}/jobs?per_page=100")]) == 1


def test_gate_finding_with_an_open_issue_is_not_refiled(tmp_path: Path) -> None:
	root = _tree(tmp_path, {}, CI, gate=GATE)
	existing = [{"number": 5, "body": cbw.marker("job_duration", "test-and-mark-stable.yml/validate-scripts")}]
	env = _fake_gh(tmp_path, existing, [], gate_runs=[{"id": GATE_RUN_ID}], gate_jobs=_gate_run_45927857867_jobs())
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert _created(env) == []
	assert "subject=test-and-mark-stable.yml/validate-scripts action=exists" in result.stdout


def test_gate_findings_skipped_when_gate_workflow_missing(tmp_path: Path) -> None:
	root = _tree(tmp_path, {}, CI)
	env = _fake_gh(tmp_path, [], [], gate_runs=[{"id": GATE_RUN_ID}], gate_jobs=_gate_run_45927857867_jobs())
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert "CI_BUDGET_GATE outcome=no_workflow" in result.stdout
	calls = [json.loads(line) for line in Path(env["LOG"]).read_text().splitlines()]
	assert not [c for c in calls if "actions/workflows/" in c["args"][1]]
	assert not [c for c in calls if f"/runs/{GATE_RUN_ID}/" in c["args"][1]]


@pytest.mark.parametrize("case", ["read_fails", "no_run", "bad_run_id"])
def test_gate_read_problems_fail_open(tmp_path: Path, case: str) -> None:
	root = _tree(tmp_path, {}, CI, gate=GATE)
	gate_runs = {"read_fails": None, "no_run": [], "bad_run_id": [{"id": "1; rm -rf /"}]}[case]
	env = _fake_gh(tmp_path, [], [], gate_runs=gate_runs, gate_jobs=_gate_run_45927857867_jobs())
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert _created(env) == []
	if case == "no_run":
		assert "CI_BUDGET_GATE outcome=no_run" in result.stdout
	else:
		assert "CI_BUDGET_GATE outcome=read_failed" in result.stdout
		assert "could not read the latest test-and-mark-stable.yml run" in result.stdout
		assert "gate job durations not checked." in result.stdout
	calls = [json.loads(line) for line in Path(env["LOG"]).read_text().splitlines()]
	# A non-integer run id never reaches an API path.
	assert not [c for c in calls if "rm -rf" in c["args"][1]]


def test_gate_serial_run_against_a_matrix_checkout_is_stale(tmp_path: Path) -> None:
	# The push that merges the split still sees the serial pre-split run as
	# the latest completed gate run; it must not file an issue for it.
	gate = {"jobs": {"validate-scripts": {"timeout-minutes": GATE_11674_TIMEOUT, "strategy": {"matrix": {"include": GATE_11674_INCLUDE}}},
		"e2e-smoke-test": {"timeout-minutes": 360}}}
	root = _tree(tmp_path, {}, CI, gate=gate)
	env = _fake_gh(tmp_path, [], [], gate_runs=[{"id": GATE_RUN_ID}], gate_jobs=_gate_run_45927857867_jobs())
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert f"CI_BUDGET_GATE outcome=read run_id={GATE_RUN_ID} jobs=2 findings=0 stale_jobs=1" in result.stdout
	assert "subject=test-and-mark-stable.yml/validate-scripts" not in result.stdout
	assert _created(env) == []
	# A leg of the split layout is still measured against the base timeout.
	legs = [_job_at("validate-scripts (orchestrate-poll, 2)", 40, step_offsets=(0, 1))]
	env2_dir = tmp_path / "second"
	env2_dir.mkdir()
	root2 = _tree(env2_dir, {}, CI, gate=gate)
	env2 = _fake_gh(env2_dir, [], [], gate_runs=[{"id": GATE_RUN_ID}], gate_jobs=legs)
	result2 = _run(root2, env2)
	assert "findings=1 stale_jobs=0" in result2.stdout
	assert len(_created(env2)) == 1


@pytest.mark.parametrize("conclusion, findings", [("success", 0), ("cancelled", 1), ("failure", 1)])
def test_gate_success_over_its_limit_ran_under_an_older_gate_file(tmp_path: Path, conclusion: str, findings: int) -> None:
	# #11781 / #11788: run 51100997092 used stable's gate file; its
	# orchestrate-poll leg passed after 67m54s while main's limit is 45.
	gate = {"jobs": {"validate-scripts": {"timeout-minutes": 45, "strategy": {"matrix": {"include": [{"leg": "orchestrate-poll"}]}}}}}
	root = _tree(tmp_path, {}, CI, gate=gate)
	leg = {**_job_at("validate-scripts (orchestrate-poll)", 67, step_offsets=(0, 1)), "conclusion": conclusion}
	env = _fake_gh(tmp_path, [], [], gate_runs=[{"id": GATE_RUN_ID}], gate_jobs=[leg])
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert f"jobs=1 findings={findings} stale_jobs={1 - findings}" in result.stdout
	assert ("::notice::ci_budget_watch: job validate-scripts (orchestrate-poll) succeeded after more than its timeout-minutes here" in result.stdout) is (findings == 0)
	assert len(_created(env)) == findings


def test_gate_skipped_post_split_job_is_not_counted_as_stale(tmp_path: Path) -> None:
	# A post-split validate-scripts skipped at job level (failed `needs:`) is
	# listed under its bare name with conclusion `skipped`: not measured and
	# not a pre-split job.
	gate = {"jobs": {"validate-scripts": {"timeout-minutes": GATE_11674_TIMEOUT, "strategy": {"matrix": {"include": GATE_11674_INCLUDE}}},
		"e2e-smoke-test": {"timeout-minutes": 360}}}
	root = _tree(tmp_path, {}, CI, gate=gate)
	# No null fields: the fake gh pastes this JSON into Python source.
	skipped = {"name": "validate-scripts", "conclusion": "skipped", "steps": []}
	env = _fake_gh(tmp_path, [], [], gate_runs=[{"id": GATE_RUN_ID}], gate_jobs=[skipped])
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert f"CI_BUDGET_GATE outcome=read run_id={GATE_RUN_ID} jobs=1 findings=0 stale_jobs=0" in result.stdout
	assert _created(env) == []


# ── Planning figures in job-duration issues (#10433) ──

def _job_with_steps(name: str, steps: list[tuple[str, float, float]], *, start: str = "2026-11-30T14:00:00Z", conclusion: str = "success",
		total: float | None = None) -> dict:
	"""A finished job whose steps are (name, start offset, duration) in minutes; every time is set."""
	begin = datetime.fromisoformat(start.replace("Z", "+00:00"))

	def at(offset: float) -> str:
		return (begin + timedelta(minutes=offset)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

	end = total if total is not None else max((offset + dur for _n, offset, dur in steps), default=0)
	return {"name": name, "started_at": at(0), "completed_at": at(end), "conclusion": conclusion,
		"steps": [{"name": step_name, "started_at": at(offset), "completed_at": at(offset + dur)} for step_name, offset, dur in steps]}


def _serial_steps(durations: list[tuple[str, float]]) -> list[tuple[str, float, float]]:
	out, offset = [], 0.0
	for step_name, dur in durations:
		out.append((step_name, offset, dur))
		offset += dur
	return out


LEGACY_TESTS_A_BODY = (
	"<!-- ai:ci-budget:v1 kind=job_duration subject=tests-a -->\n"
	"Opened automatically by the `budget-watch` job in `.github/workflows/ci.yml` (`scripts/ci_budget_watch.py`) on u.\n\n"
	"CI job `tests-a` in `.github/workflows/ci.yml` took 19m36s of its 20-minute `timeout-minutes`. "
	"A job that reaches its timeout is cancelled and turns CI red with no code fault.\n\n"
	"Move its slowest steps (see the run's step timings) into the CI job with the most headroom, unchanged, keeping job and "
	"step names. Do not raise `timeout-minutes` and do not split tests into new required job names.\n"
)


def _table_lines(body: str, header: str) -> list[str]:
	lines = body.splitlines()
	start = lines.index(header)
	out = []
	for line in lines[start + 2:]:
		if not line.startswith("|"):
			break
		out.append(line)
	return out


def test_job_duration_body_lists_slowest_steps_in_order() -> None:
	job = _job_with_steps("tests-a", _serial_steps([("Set up job", 0.5), ("Unit A", 3), ("Unit B", 7.5), ("Unit C", 1), ("Unit D", 4.25), ("Unit E", 2), ("Unit F", 0.75)]))
	job["steps"].append({"name": "Post", "started_at": job["completed_at"]})
	findings = cbw.job_duration_findings([job], {"tests-a": 20}, 0.75)
	assert len(findings) == 1
	cbw._attach_planning_figures(findings, [job], {"tests-a": 20})
	body = cbw.issue_body(findings[0], "u")
	rows = _table_lines(body, "| Step | Duration |")
	assert rows == ["| Unit B | 7m30s |", "| Unit D | 4m15s |", "| Unit A | 3m00s |", "| Unit E | 2m00s |", "| Unit C | 1m00s |"]
	assert "Set up job" not in body and "Unit F" not in body and "| Post |" not in body
	assert "Slowest steps of tests-a in this run:" in body


def test_job_duration_body_headroom_table_sorted_and_filtered() -> None:
	timeouts = {"tests-a": 20, "orchestrate-poll": 30, "static": 15}
	reported = _job_with_steps("tests-a", _serial_steps([("Run tests", 18)]))
	jobs = [reported,
		_job_with_steps("orchestrate-poll (0)", _serial_steps([("Run", 16)])),
		_job_with_steps("orchestrate-poll (1)", _serial_steps([("Run", 28)])),
		_job_with_steps("static", _serial_steps([("Lint", 5)])),
		{**_job_with_steps("orchestrate-poll (2)", _serial_steps([("Run", 1)])), "conclusion": "skipped"},
		{**_job_with_steps("orchestrate-poll (3)", _serial_steps([("Run", 1)])), "steps": []},
		{**_job_with_steps("orchestrate-poll (4)", _serial_steps([("Run", 1)])), "completed_at": "not-a-time"},
		_job_with_steps("no-timeout-job", _serial_steps([("Run", 1)])),
		_job_with_steps("orchestrate-poll (5)", _serial_steps([("Run", 3)]), conclusion="failure"),
		_job_with_steps("orchestrate-poll (6)", _serial_steps([("Run", 2)]), conclusion="cancelled"),
		"not a job"]
	findings = cbw.job_duration_findings([reported], timeouts, 0.75)
	cbw._attach_planning_figures(findings, jobs, timeouts)
	body = cbw.issue_body(findings[0], "https://github.com/o/r/actions/runs/9")
	rows = _table_lines(body, "| Job | Duration | Limit | Headroom |")
	assert rows == [
		"| orchestrate-poll (0) | 16m00s | 30 min | 14m00s |",
		"| static | 5m00s | 15 min | 10m00s |",
		"| orchestrate-poll (1) | 28m00s | 30 min | 2m00s |",
		# Failed or cancelled legs may have stopped early: labelled, after every green row.
		"| orchestrate-poll (6) (conclusion: cancelled) | 2m00s | 30 min | 28m00s |",
		"| orchestrate-poll (5) (conclusion: failure) | 3m00s | 30 min | 27m00s |",
	]
	for absent in ("orchestrate-poll (2)", "orchestrate-poll (3)", "orchestrate-poll (4)", "no-timeout-job"):
		assert absent not in body
	assert "A job that did not finish with `success` may have stopped early, so its headroom is not reliable; it is listed after the jobs that finished green." in body
	# A leg cancelled at its timeout stays visible with no headroom.
	at_limit = _job_with_steps("orchestrate-poll (7)", _serial_steps([("Run", 30)]), conclusion="cancelled")
	assert cbw._headroom_rows([at_limit], timeouts, "tests-a") == [{"job": "orchestrate-poll (7)", "seconds": 1800, "limit": 1800, "headroom": 0, "conclusion": "cancelled"}]
	assert "The steps you move must fit inside the target job's headroom with a margin; these figures come from one run (https://github.com/o/r/actions/runs/9) and vary from run to run." in body
	# Capped at HEADROOM_ROWS rows; a job over its limit shows 0 headroom.
	many = [_job_with_steps(f"orchestrate-poll ({i})", _serial_steps([("Run", i + 1)])) for i in range(20)]
	many.append(_job_with_steps("static", _serial_steps([("Lint", 16)])))
	rows = cbw._headroom_rows(many, timeouts, "tests-a")
	assert len(rows) == cbw.HEADROOM_ROWS == 12
	assert [r["headroom"] for r in rows] == sorted((r["headroom"] for r in rows), reverse=True)
	assert cbw._headroom_rows([many[-1]], timeouts, "tests-a")[0]["headroom"] == 0


def test_headroom_cap_keeps_non_green_rows_when_many_jobs_are_green() -> None:
	# A real ci.yml run has more than HEADROOM_ROWS green jobs; the leg cancelled
	# at its timeout (the #10420 case) must still be listed, after the green rows.
	timeouts = {"tests-a": 20, "orchestrate-poll": 30}
	green = [_job_with_steps(f"orchestrate-poll ({i})", _serial_steps([("Run", i + 1)])) for i in range(15)]
	timed_out = _job_with_steps("orchestrate-poll (99)", _serial_steps([("Run", 30)]), conclusion="cancelled")
	early = [_job_with_steps(f"orchestrate-poll ({50 + i})", _serial_steps([("Run", 1)]), conclusion="failure") for i in range(6)]
	rows = cbw._headroom_rows([*green, timed_out, *early], timeouts, "tests-a")
	assert len(rows) == cbw.HEADROOM_ROWS
	assert ["conclusion" in r for r in rows] == [False] * (cbw.HEADROOM_ROWS - cbw.NON_GREEN_HEADROOM_ROWS) + [True] * cbw.NON_GREEN_HEADROOM_ROWS
	assert {"job": "orchestrate-poll (99)", "seconds": 1800, "limit": 1800, "headroom": 0, "conclusion": "cancelled"} in rows
	# One non-green row takes one slot; the rest stay green, most headroom first.
	rows = cbw._headroom_rows([*green, timed_out], timeouts, "tests-a")
	assert len(rows) == cbw.HEADROOM_ROWS and rows[-1]["job"] == "orchestrate-poll (99)"
	assert [r["headroom"] for r in rows[:-1]] == sorted((r["headroom"] for r in rows[:-1]), reverse=True)
	# Only non-green rows listed: the note does not mention green jobs.
	finding = {"kind": "job_duration", "subject": "tests-a", "value": 1176, "limit": 1200, "job": "tests-a", "headroom": cbw._headroom_rows([timed_out], timeouts, "tests-a")}
	body = cbw.issue_body(finding, "u")
	assert "no listed job finished with `success`." in body and "listed after the jobs that finished green" not in body


def test_job_duration_body_marker_and_title_unchanged() -> None:
	reported = _job_with_steps("tests-a", _serial_steps([("Run tests", 19.6)]))
	other = _job_with_steps("static", _serial_steps([("Lint", 5)]))
	finding = {"kind": "job_duration", "subject": "tests-a", "value": 1176, "limit": 1200, "job": "tests-a"}
	cbw._attach_planning_figures([finding], [reported, other], {"tests-a": 20, "static": 15})
	assert "slowest_steps" in finding and "headroom" in finding
	body = cbw.issue_body(finding, "u")
	assert body.startswith(LEGACY_TESTS_A_BODY.rstrip("\n") + "\n\n")
	assert body.endswith("\n")
	assert cbw.issue_title(finding) == "CI budget: CI job tests-a took 19m36s of its 20-minute timeout"


def test_job_duration_body_table_cells_are_escaped() -> None:
	nasty_step = "a|b\nc <!-- ai:ci-budget:v1 kind=job_duration subject=x --> @someone [x](http://e)"
	nasty_job = "evil|job\r\n@someone"
	reported = _job_with_steps("tests-a", _serial_steps([(nasty_step, 18)]))
	other = _job_with_steps(nasty_job, _serial_steps([("Run", 1)]))
	finding = {"kind": "job_duration", "subject": "tests-a", "value": 1080, "limit": 1200, "job": "tests-a"}
	cbw._attach_planning_figures([finding], [reported, other], {"tests-a": 20, nasty_job: 20})
	body = cbw.issue_body(finding, "u")
	assert body.count("<!-- ai:ci-budget") == 1
	assert "@someone" not in body and "&#64;someone" in body
	assert "](http://e)" not in body.replace("\\]", "")
	assert "[x](" not in body
	import re
	step_rows = _table_lines(body, "| Step | Duration |")
	job_rows = _table_lines(body, "| Job | Duration | Limit | Headroom |")
	assert len(step_rows) == 1 and len(job_rows) == 1
	unescaped = re.compile(r"(?<!\\)\|")
	assert len(unescaped.findall(step_rows[0])) == 3
	assert len(unescaped.findall(job_rows[0])) == 5
	# Long names are cut to 120 characters.
	assert len(cbw._md_table_cell("x" * 500)) == 120


def test_job_duration_body_without_figures_matches_legacy_text() -> None:
	finding = {"kind": "job_duration", "subject": "tests-a", "value": 1176, "limit": 1200, "job": "tests-a"}
	assert cbw.issue_body(finding, "u") == LEGACY_TESTS_A_BODY
	# No other job with usable data: no headroom table and no fit sentence.
	reported = _job_with_steps("tests-a", _serial_steps([("Run tests", 19.6)]))
	queued = {**_job_with_steps("static", _serial_steps([("Lint", 1)])), "steps": []}
	cbw._attach_planning_figures([finding], [reported, queued], {"tests-a": 20, "static": 15})
	assert "headroom" not in finding
	body = cbw.issue_body(finding, "u")
	assert body.startswith(LEGACY_TESTS_A_BODY.rstrip("\n"))
	assert "| Step | Duration |" in body
	assert "Headroom in this run" not in body and "must fit inside" not in body
	# Neither table has data: byte-identical to today's body.
	bare = {"kind": "job_duration", "subject": "tests-a", "value": 1176, "limit": 1200, "job": "tests-a"}
	cbw._attach_planning_figures([bare], [{"name": "tests-a", "steps": []}], {"tests-a": 20})
	assert cbw.issue_body(bare, "u") == LEGACY_TESTS_A_BODY


def _run_46418093416_jobs() -> list[dict]:
	# Synthetic, from the figures in issue #10433 (run behind #10413).
	return [
		_job_with_steps("tests-system-python (0)", _serial_steps([("Set up job", 0.25), ("Install", 1.0),
			("Validation self-test unit tests", 7.5), ("System tests part 1", 6.0), ("System tests part 2", 3.5)])),
		_job_with_steps("orchestrate-poll (0)", _serial_steps([("Run", 16.1)])),
		_job_with_steps("orchestrate-poll (1)", _serial_steps([("Run", 27.7)])),
		_job_with_steps("tests-sandbox-python (review)", _serial_steps([("Run", 3.6)])),
		_job_with_steps("tests-system-python (7)", _serial_steps([("Run", 8.7)])),
	]


def test_run_46418093416_figures_point_away_from_orchestrate_poll_1() -> None:
	timeouts = {"tests-system-python": 20, "orchestrate-poll": 30, "tests-sandbox-python": 20}
	jobs = _run_46418093416_jobs()
	findings = cbw.job_duration_findings(jobs, timeouts, 0.75)
	# orchestrate-poll (1) is itself over the ratio; the issue under test is #10413's.
	assert (findings[0]["job"], findings[0]["value"]) == ("tests-system-python (0)", 1095)
	cbw._attach_planning_figures(findings, jobs, timeouts)
	body = cbw.issue_body(findings[0], "https://github.com/o/r/actions/runs/46418093416")
	step_rows = _table_lines(body, "| Step | Duration |")
	assert step_rows[0] == "| Validation self-test unit tests | 7m30s |"
	job_rows = _table_lines(body, "| Job | Duration | Limit | Headroom |")
	names = [row.split(" | ")[0][2:] for row in job_rows]
	assert names.index("orchestrate-poll (0)") < names.index("orchestrate-poll (1)")
	assert names[-1] == "orchestrate-poll (1)"
	assert "| orchestrate-poll (1) | 27m42s | 30 min | 2m18s |" in job_rows
	assert "| orchestrate-poll (0) | 16m06s | 30 min | 13m54s |" in job_rows
	assert "tests-system-python (0)" not in names and "tests-system-python (7)" in names


def test_opened_issue_carries_figures_without_extra_api_calls(tmp_path: Path) -> None:
	root = _tree(tmp_path, {}, CI)
	jobs = [_job_with_steps("tests-a", _serial_steps([("Set up job", 0.5), ("Run tests", 18)])),
		_job_with_steps("static", _serial_steps([("Lint", 5)]))]
	env = _fake_gh(tmp_path, [], jobs)
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	created = _created(env)
	assert len(created) == 1
	body = json.loads(created[0]["stdin"])["body"]
	assert "| Run tests | 18m00s |" in body
	assert "| static | 5m00s | 15 min | 10m00s |" in body
	calls = [json.loads(line) for line in Path(env["LOG"]).read_text().splitlines()]
	paths = [c["args"][1] for c in calls]
	assert len([p for p in paths if p.endswith("/runs/9/jobs?per_page=100")]) == 1
	# The finding is urgent: one closed-issue listing for the stale check (#11870).
	assert len([p for p in paths if "issues?state=closed" in p]) == 1
	assert len(paths) == 5, paths
	assert sorted(p.split("?")[0].rsplit("/", 1)[-1] for p in paths) == ["issues", "issues", "issues", "jobs", "labels"]


def test_gate_issue_text_includes_figures_when_steps_have_times(tmp_path: Path) -> None:
	gate_jobs = [_job_with_steps("validate-scripts", _serial_steps([("Set up job", 1), ("Orchestrate poll", 70.5), ("Unit tests", 51.1)])),
		_job_with_steps("e2e-smoke-test", _serial_steps([("Smoke", 150)]))]
	root = _tree(tmp_path, {}, CI, gate=GATE)
	env = _fake_gh(tmp_path, [], [], gate_runs=[{"id": GATE_RUN_ID}], gate_jobs=gate_jobs)
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	created = _created(env)
	assert len(created) == 1
	body = json.loads(created[0]["stdin"])["body"]
	assert f"Measured run: https://github.com/o/r/actions/runs/{GATE_RUN_ID} (see its step timings).\n\nSlowest steps of validate-scripts" in body
	assert "| Orchestrate poll | 70m30s |" in body
	assert "| e2e-smoke-test | 150m00s | 360 min | 210m00s |" in body
	assert f"these figures come from one run (https://github.com/o/r/actions/runs/{GATE_RUN_ID})" in body


def test_attach_planning_figures_fails_open(monkeypatch, capsys) -> None:
	finding = {"kind": "job_duration", "subject": "tests-a", "value": 1176, "limit": 1200, "job": "tests-a"}
	before = dict(finding)
	jobs = [_job_with_steps("tests-a", _serial_steps([("Run tests", 19.6)])), _job_with_steps("static", _serial_steps([("Lint", 5)]))]

	def boom(*_a, **_k):
		raise RuntimeError("boom\n::error::x")

	monkeypatch.setattr(cbw, "_headroom_rows", boom)
	cbw._attach_planning_figures([finding], jobs, {"tests-a": 20, "static": 15})
	assert finding == before
	out = capsys.readouterr().out
	assert "::notice::ci_budget_watch: could not attach step timings or headroom (boom%0A::error::x); issue text unchanged." in out
	assert cbw.issue_body(finding, "u") == LEGACY_TESTS_A_BODY
	# An unexpected steps type yields no table rather than an error.
	monkeypatch.undo()
	odd = dict(before)
	cbw._attach_planning_figures([odd], [{**jobs[0], "steps": "nope"}], {"tests-a": 20})
	assert "slowest_steps" not in odd


def test_gate_issue_text_unchanged_when_gate_jobs_have_no_steps(tmp_path: Path) -> None:
	gate_jobs = [_job("validate-scripts", 0), _job("e2e-smoke-test", 0)]
	gate_jobs[0]["completed_at"] = "2026-10-09T12:05:00Z"
	gate_jobs[1]["completed_at"] = "2026-10-09T12:30:00Z"
	root = _tree(tmp_path, {}, CI, gate=GATE)
	env = _fake_gh(tmp_path, [], [], gate_runs=[{"id": GATE_RUN_ID}], gate_jobs=gate_jobs)
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	created = _created(env)
	assert len(created) == 1
	body = json.loads(created[0]["stdin"])["body"]
	# No `steps` in the gate data: the body ends where it did before #10433.
	assert body.endswith(f"Measured run: https://github.com/o/r/actions/runs/{GATE_RUN_ID} (see its step timings).\n")
	assert "Headroom in this run" not in body and "Slowest steps" not in body and "must fit inside" not in body


# ── Daily runner-load line (#10927) ──

RL_NOW = datetime(2026, 12, 8, 4, 40, tzinfo=timezone.utc)
RL_LEASE_SHA = "a" * 40
RL_OTHER_LEASE_SHA = "b" * 40
RL_HOLDER_RUN_ID = 47970165166
RL_RUNS_KEY = "repos/o/r/actions/workflows/ci.yml/runs?created=%3E%3D2026-12-07T04:40:00Z&per_page=100"


# Lease expiry after RL_NOW (2026-12-08T04:40Z is epoch 1796704800).
RL_LIVE_EXPIRES = 1796705800


def _rl_held_record(pr: int, head: str = "c" * 40, expires: int = RL_LIVE_EXPIRES) -> str:
	return f"merge-lease v1\nstate=held\nbase=main\npr={pr}\nhead={head}\nexpires={expires}\nupdated=1\npaths:\n*\n"


def _rl_responses(*, fail: tuple[str, ...] = ()) -> dict[str, object]:
	responses: dict[str, object] = {
		"repos/o/r/actions/runs?status=queued&per_page=1": {"total_count": 44, "workflow_runs": []},
		"repos/o/r/actions/runs?status=in_progress&per_page=1": {"total_count": 9, "workflow_runs": []},
		"repos/o/r/git/matching-refs/merge-lease/": [
			{"ref": "refs/merge-lease/main", "object": {"sha": RL_LEASE_SHA}},
			{"ref": "refs/merge-lease/orchestrator/project-1", "object": {"sha": RL_OTHER_LEASE_SHA}},
		],
		# The integration branch of the project-1 lease still exists.
		"repos/o/r/git/matching-refs/heads/orchestrator/project-": [
			{"ref": "refs/heads/orchestrator/project-1", "object": {"sha": "f" * 40}},
		],
		f"repos/o/r/git/commits/{RL_LEASE_SHA}": {"message": _rl_held_record(10833)},
		f"repos/o/r/git/commits/{RL_OTHER_LEASE_SHA}": {"message": _rl_held_record(10900).replace("state=held", "state=released")},
		RL_RUNS_KEY: {"total_count": 4, "workflow_runs": [
			{"id": RL_HOLDER_RUN_ID, "event": "workflow_dispatch", "display_title": "CI [pr:10833] [delta]", "created_at": "2026-12-08T02:21:00Z"},
			# Not a holder (released lease), not a final-CI title, a push on main: ignored.
			{"id": 2, "event": "workflow_dispatch", "display_title": "CI [pr:10900]", "created_at": "2026-12-08T02:00:00Z"},
			{"id": 3, "event": "workflow_dispatch", "display_title": "CI", "created_at": "2026-12-08T02:00:00Z"},
			{"id": 4, "event": "push", "display_title": "x", "head_branch": "main", "head_sha": "c" * 40, "created_at": "2026-12-08T02:00:00Z"},
		]},
		f"repos/o/r/actions/runs/{RL_HOLDER_RUN_ID}/jobs?per_page=100": {"jobs": [
			{"name": "static-checks", "status": "completed", "conclusion": "success", "created_at": "2026-12-08T02:21:05Z", "started_at": "2026-12-08T02:41:05Z"},
			{"name": "tests-system-python (7)", "status": "completed", "conclusion": "success", "created_at": "2026-12-08T02:21:05Z", "started_at": "2026-12-08T04:28:05Z"},
			{"name": "tests-sync-quick", "status": "completed", "conclusion": "skipped", "created_at": "2026-12-08T02:21:05Z", "started_at": "2026-12-08T04:39:00Z"},
		]},
	}
	for key in fail:
		responses.pop(key)
	return responses


def _rl_fake_gh(monkeypatch, responses: dict[str, object]) -> list[str]:
	calls: list[str] = []

	def fake(args, *, data=None, token=""):
		calls.append(args[0])
		if args[0] not in responses:
			raise RuntimeError("HTTP 404")
		return responses[args[0]]

	monkeypatch.setattr(cbw, "_gh", fake)
	return calls


def _rl_env(monkeypatch, **overrides: str) -> None:
	for key in ("CI_RUNNER_LOAD_ENABLED", "CI_RUNNER_LOAD_REPORT_HOUR_UTC", "CI_RUNNER_LOAD_WARN_WAIT_MINUTES"):
		monkeypatch.delenv(key, raising=False)
	monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
	for key, value in overrides.items():
		monkeypatch.setenv(key, value)


def _rl_this_run_jobs(created: str = "2026-12-08T04:30:20Z") -> list[dict]:
	# budget-watch is created later in the same run; the earliest job counts.
	later = created[:14] + "38:00Z"
	return [{"name": "budget-watch", "created_at": later}, {"name": "static-checks", "created_at": created}]


def test_runner_load_reports_lease_holder_queue_wait(monkeypatch, capsys) -> None:
	_rl_env(monkeypatch)
	calls = _rl_fake_gh(monkeypatch, _rl_responses())
	result = cbw.runner_load_report("o/r", _rl_this_run_jobs(), RL_NOW)
	out = capsys.readouterr().out
	# 04:28:05 - 02:21:05 = 7620 s for the slowest non-skipped holder job.
	line = ("CI_RUNNER_LOAD window_hours=24 queued=44 in_progress=9 holders=1 holder_runs=1 "
		"max_queue_wait_s=7620 max_queue_wait_pr=10833 outcome=ok")
	assert line in out.splitlines()
	assert f"::warning::{line} (a merge-lease holder's final CI waited over 60 minutes for a runner)" in out.splitlines()
	assert result is not None and result["holders"] == [10833] and result["max_queue_wait_s"] == 7620
	# Read-only and bounded: no POST, one branch listing, one jobs read for the one holder run.
	assert len(calls) == 8
	assert all("-X" not in call for call in calls)


def test_runner_load_counts_a_still_queued_job_until_now(monkeypatch, capsys) -> None:
	_rl_env(monkeypatch, CI_RUNNER_LOAD_WARN_WAIT_MINUTES="600")
	responses = _rl_responses()
	responses[f"repos/o/r/actions/runs/{RL_HOLDER_RUN_ID}/jobs?per_page=100"] = {"jobs": [
		{"name": "lint", "status": "queued", "conclusion": None, "created_at": "2026-12-08T04:00:00Z", "started_at": None},
	]}
	_rl_fake_gh(monkeypatch, responses)
	cbw.runner_load_report("o/r", _rl_this_run_jobs(), RL_NOW)
	out = capsys.readouterr().out
	assert "max_queue_wait_s=2400 max_queue_wait_pr=10833 outcome=ok" in out
	assert "::warning::" not in out


@pytest.mark.parametrize(
	("env", "jobs", "reason"),
	[
		({"CI_RUNNER_LOAD_ENABLED": "false"}, None, "disabled"),
		({"GITHUB_EVENT_NAME": "push"}, None, "not_schedule"),
		({}, "2026-12-08T10:30:20Z", "not_daily_slot"),
		({"CI_RUNNER_LOAD_REPORT_HOUR_UTC": "10"}, "2026-12-08T04:30:20Z", "not_daily_slot"),
	],
)
def test_runner_load_skips_outside_its_daily_slot(monkeypatch, capsys, env: dict, jobs: str | None, reason: str) -> None:
	_rl_env(monkeypatch, **env)
	calls = _rl_fake_gh(monkeypatch, _rl_responses())
	assert cbw.runner_load_report("o/r", _rl_this_run_jobs(jobs) if jobs else _rl_this_run_jobs(), RL_NOW) is None
	assert capsys.readouterr().out.strip() == f"CI_RUNNER_LOAD outcome=skipped reason={reason}"
	assert calls == []


def test_runner_load_invalid_report_hour_falls_back_to_4(monkeypatch, capsys) -> None:
	_rl_env(monkeypatch, CI_RUNNER_LOAD_REPORT_HOUR_UTC="24")
	_rl_fake_gh(monkeypatch, _rl_responses())
	assert cbw.runner_load_report("o/r", _rl_this_run_jobs(), RL_NOW) is not None
	assert "outcome=ok" in capsys.readouterr().out


def test_runner_load_read_failures_are_partial_or_read_failed(monkeypatch, capsys) -> None:
	_rl_env(monkeypatch)
	_rl_fake_gh(monkeypatch, _rl_responses(fail=("repos/o/r/actions/runs?status=queued&per_page=1",)))
	cbw.runner_load_report("o/r", _rl_this_run_jobs(), RL_NOW)
	assert "queued=unknown in_progress=9 holders=1 holder_runs=1 max_queue_wait_s=7620 max_queue_wait_pr=10833 outcome=partial" in capsys.readouterr().out
	_rl_fake_gh(monkeypatch, {})
	cbw.runner_load_report("o/r", _rl_this_run_jobs(), RL_NOW)
	assert ("CI_RUNNER_LOAD window_hours=24 queued=unknown in_progress=unknown holders=0 holder_runs=0 "
		"max_queue_wait_s=none max_queue_wait_pr=none outcome=read_failed") in capsys.readouterr().out


def test_lease_holder_prs_reads_only_held_records() -> None:
	assert cbw._lease_holder_prs(_rl_held_record(10833)) == {10833}
	multi = _rl_held_record(10833).replace("paths:", "holder=10834 head=x expires=1 acquired=1 updated=1\npaths:")
	assert cbw._lease_holder_prs(multi) == {10833, 10834}
	assert cbw._lease_holder_prs(_rl_held_record(5).replace("state=held", "state=released")) == set()
	assert cbw._lease_holder_prs("state=held\npr=1; rm -rf /\npr=abc") == set()
	assert cbw._lease_holder_prs(None) == set()
	# Expiry (review of #10927): a lapsed record or holder line is not a current holder.
	now_epoch = RL_LIVE_EXPIRES - 10
	assert cbw._lease_holder_prs(_rl_held_record(7, expires=now_epoch - 1), now_epoch) == set()
	assert cbw._lease_holder_prs(_rl_held_record(7), now_epoch) == {7}
	# Expiring exactly now is lapsed, as in pr_checks_lib.sh (strict `>`).
	assert cbw._lease_holder_prs(_rl_held_record(7, expires=now_epoch), now_epoch) == set()
	two = _rl_held_record(7).replace("paths:", f"holder=7 head={'c' * 40} expires={now_epoch - 1} acquired=1 updated=1\n"
		f"holder=8 head={'d' * 40} expires={RL_LIVE_EXPIRES} acquired=1 updated=1\npaths:")
	assert cbw._lease_holders(two, now_epoch) == {8: "d" * 40}
	assert cbw._lease_holders(two) == {7: "c" * 40, 8: "d" * 40}


def test_runner_load_measures_an_integration_pr_push_run(monkeypatch, capsys) -> None:
	"""An integration PR's final CI is the push run on its lease head (review of #10927)."""
	_rl_env(monkeypatch)
	responses = _rl_responses()
	integration_head = "e" * 40
	responses[f"repos/o/r/git/commits/{RL_OTHER_LEASE_SHA}"] = {"message": _rl_held_record(10950, head=integration_head)}
	responses[RL_RUNS_KEY]["workflow_runs"].append(
		{"id": 77, "event": "push", "display_title": "chore", "head_branch": "orchestrator/project-9",
			"head_sha": integration_head, "created_at": "2026-12-08T01:00:00Z"})
	responses[RL_RUNS_KEY]["total_count"] = len(responses[RL_RUNS_KEY]["workflow_runs"])
	responses["repos/o/r/actions/runs/77/jobs?per_page=100"] = {"jobs": [
		{"name": "lint", "status": "completed", "conclusion": "success", "created_at": "2026-12-08T01:00:00Z", "started_at": "2026-12-08T04:00:00Z"},
	]}
	_rl_fake_gh(monkeypatch, responses)
	result = cbw.runner_load_report("o/r", _rl_this_run_jobs(), RL_NOW)
	assert result is not None and result["holders"] == [10833, 10950] and result["holder_runs"] == 2
	assert "max_queue_wait_s=10800 max_queue_wait_pr=10950 outcome=ok" in capsys.readouterr().out


def test_runner_load_shared_head_names_the_lowest_holder_pr(monkeypatch, capsys) -> None:
	"""Two holders on one head sha: the push run is named for the lowest PR, whatever the read order (review of #10927)."""
	_rl_env(monkeypatch)
	responses = _rl_responses()
	shared_head = "e" * 40
	# The main lease (10833) is read before the project-1 lease (10950), so insertion order would name 10950.
	responses[f"repos/o/r/git/commits/{RL_LEASE_SHA}"] = {"message": _rl_held_record(10833, head=shared_head)}
	responses[f"repos/o/r/git/commits/{RL_OTHER_LEASE_SHA}"] = {"message": _rl_held_record(10950, head=shared_head)}
	responses[RL_RUNS_KEY]["workflow_runs"].append(
		{"id": 77, "event": "push", "display_title": "chore", "head_branch": "orchestrator/project-1",
			"head_sha": shared_head, "created_at": "2026-12-08T01:00:00Z"})
	# Keep the listing a shape the API returns: total_count matches the runs listed.
	responses[RL_RUNS_KEY]["total_count"] = len(responses[RL_RUNS_KEY]["workflow_runs"])
	responses["repos/o/r/actions/runs/77/jobs?per_page=100"] = {"jobs": [
		{"name": "lint", "status": "completed", "conclusion": "success", "created_at": "2026-12-08T01:00:00Z", "started_at": "2026-12-08T04:00:00Z"},
	]}
	_rl_fake_gh(monkeypatch, responses)
	cbw.runner_load_report("o/r", _rl_this_run_jobs(), RL_NOW)
	assert "max_queue_wait_s=10800 max_queue_wait_pr=10833 outcome=ok" in capsys.readouterr().out


def test_runner_load_job_cancelled_while_queued_waits_until_completed(monkeypatch, capsys) -> None:
	_rl_env(monkeypatch)
	responses = _rl_responses()
	responses[f"repos/o/r/actions/runs/{RL_HOLDER_RUN_ID}/jobs?per_page=100"] = {"jobs": [
		{"name": "lint", "status": "completed", "conclusion": "cancelled", "created_at": "2026-12-08T02:00:00Z",
			"started_at": None, "completed_at": "2026-12-08T02:05:00Z"},
	]}
	_rl_fake_gh(monkeypatch, responses)
	cbw.runner_load_report("o/r", _rl_this_run_jobs(), RL_NOW)
	out = capsys.readouterr().out
	assert "max_queue_wait_s=300 max_queue_wait_pr=10833 outcome=ok" in out
	assert "::warning::" not in out


def test_runner_load_cut_at_a_cap_is_partial(monkeypatch, capsys) -> None:
	_rl_env(monkeypatch)
	responses = _rl_responses()
	responses[RL_RUNS_KEY]["total_count"] = 250
	_rl_fake_gh(monkeypatch, responses)
	cbw.runner_load_report("o/r", _rl_this_run_jobs(), RL_NOW)
	assert "max_queue_wait_s=7620 max_queue_wait_pr=10833 outcome=partial" in capsys.readouterr().out
	responses = _rl_responses()
	responses["repos/o/r/git/matching-refs/merge-lease/"] = [
		{"ref": f"refs/merge-lease/b{i}", "object": {"sha": RL_LEASE_SHA}} for i in range(cbw.RUNNER_LOAD_MAX_LEASE_REFS + 1)]
	calls = _rl_fake_gh(monkeypatch, responses)
	cbw.runner_load_report("o/r", _rl_this_run_jobs(), RL_NOW)
	assert "outcome=partial" in capsys.readouterr().out
	assert calls.count(f"repos/o/r/git/commits/{RL_LEASE_SHA}") == cbw.RUNNER_LOAD_MAX_LEASE_REFS


def test_runner_load_skips_lease_refs_of_deleted_integration_branches(monkeypatch, capsys) -> None:
	"""Released lease refs are never deleted; only live integration bases count against the cap (review of #10927)."""
	_rl_env(monkeypatch)
	responses = _rl_responses()
	refs = [{"ref": "refs/merge-lease/main", "object": {"sha": RL_LEASE_SHA}}]
	for project in range(1, 16):
		sha = f"{project:040x}"
		refs.append({"ref": f"refs/merge-lease/orchestrator/project-{project}", "object": {"sha": sha}})
		responses[f"repos/o/r/git/commits/{sha}"] = {"message": _rl_held_record(20000 + project).replace("state=held", "state=released")}
	# project-9 sorts after the cut by name and still holds a lease.
	responses[f"repos/o/r/git/commits/{9:040x}"] = {"message": _rl_held_record(10960)}
	responses["repos/o/r/git/matching-refs/merge-lease/"] = refs
	responses["repos/o/r/git/matching-refs/heads/orchestrator/project-"] = [
		{"ref": "refs/heads/orchestrator/project-9", "object": {"sha": "f" * 40}},
		{"ref": "refs/heads/orchestrator/project-15", "object": {"sha": "f" * 40}},
	]
	calls = _rl_fake_gh(monkeypatch, responses)
	result = cbw.runner_load_report("o/r", _rl_this_run_jobs(), RL_NOW)
	assert result is not None and result["holders"] == [10833, 10960] and result["outcome"] == "ok"
	commit_reads = [call for call in calls if "/git/commits/" in call]
	assert commit_reads == [f"repos/o/r/git/commits/{sha}" for sha in (RL_LEASE_SHA, f"{15:040x}", f"{9:040x}")]
	assert "outcome=ok" in capsys.readouterr().out
	# Branch listing unreadable: nothing dropped, main then newest projects first, cut is partial.
	responses.pop("repos/o/r/git/matching-refs/heads/orchestrator/project-")
	calls = _rl_fake_gh(monkeypatch, responses)
	cbw.runner_load_report("o/r", _rl_this_run_jobs(), RL_NOW)
	assert "outcome=partial" in capsys.readouterr().out
	commit_reads = [call for call in calls if "/git/commits/" in call]
	assert commit_reads == [f"repos/o/r/git/commits/{RL_LEASE_SHA}"] + [f"repos/o/r/git/commits/{p:040x}" for p in range(15, 6, -1)]


def test_runner_load_reads_stop_at_the_deadline(monkeypatch, capsys) -> None:
	_rl_env(monkeypatch)
	calls = _rl_fake_gh(monkeypatch, _rl_responses())
	monkeypatch.setattr(cbw, "RUNNER_LOAD_DEADLINE_SECONDS", -1)
	cbw.runner_load_report("o/r", _rl_this_run_jobs(), RL_NOW)
	assert "outcome=read_failed" in capsys.readouterr().out
	assert calls == []


def test_runner_load_runs_from_main_without_changing_issue_handling(tmp_path: Path) -> None:
	root = _tree(tmp_path, {}, CI)
	env = _fake_gh(tmp_path, [], [_job("tests-a", 60)])
	env["GITHUB_EVENT_NAME"] = "schedule"
	result = _run(root, env)
	assert result.returncode == 0
	# The fake gh answers none of the runner-load reads (they fail open).
	assert "outcome=read_failed" in result.stdout or "outcome=partial" in result.stdout or "reason=not_daily_slot" in result.stdout
	assert [line for line in result.stdout.splitlines() if line.startswith("CI_RUNNER_LOAD")]


# #11121: matrix legs share one dedup marker, so the cooldown of a closed
# issue for one leg must not hold back a different leg of the same job.
SYSTEM_PYTHON_CI = {"jobs": {"tests-system-python": {"timeout-minutes": 30, "strategy": {"matrix": {"system-python-shard": list(range(32))}}}}}


def _closed_leg_issue(number: int, job: str, hours_ago: float, *, legacy: bool = False) -> dict:
	issue = _closed_issue(number, "tests-system-python", hours_ago)
	if legacy:
		# The body text every job-duration issue carried before the job marker.
		issue["body"] = cbw.marker("job_duration", "tests-system-python") + f"\nOpened automatically.\n\nCI job `{job}` in `.github/workflows/ci.yml` took 28m44s"
	else:
		issue["body"] = cbw.marker("job_duration", "tests-system-python") + "\n" + str(cbw.budget_job_marker(job)) + "\nbody"
	return issue


def _run_leg_cooldown(tmp_path: Path, closed: list[dict], job: str = "tests-system-python (25)") -> tuple[subprocess.CompletedProcess, dict[str, str]]:
	root = _tree(tmp_path, {}, SYSTEM_PYTHON_CI)
	env = _fake_gh(tmp_path, [], [_job(job, 23 * 60)], closed=closed)
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	return result, env


def test_refile_cooldown_files_when_another_matrix_leg_crosses(tmp_path: Path) -> None:
	result, env = _run_leg_cooldown(tmp_path, [_closed_leg_issue(11088, "tests-system-python (24)", 48)])
	created = _created(env)
	assert len(created) == 1, result.stdout
	assert 'CI_BUDGET_ISSUE kind=job_duration subject=tests-system-python action=cooldown_bypass reason=other_leg closed_issue=11088 job="tests-system-python (25)"' in result.stdout
	assert "action=opened number=77" in result.stdout
	assert "action=cooldown " not in result.stdout
	body = json.loads(created[0]["stdin"])["body"]
	assert body.startswith(cbw.marker("job_duration", "tests-system-python") + "\n<!-- ai:ci-budget:job:v1 job=tests-system-python (25) -->\n")
	# The one closed-issue listing is reused; no extra API call.
	calls = [json.loads(line) for line in Path(env["LOG"]).read_text().splitlines()]
	assert len([c for c in calls if "issues?state=closed" in c["args"][1]]) == 1


def test_escape_log_quoted_value_unit() -> None:
	# #11144: a `"` cannot end the `job="..."` field of the cooldown_bypass line.
	assert cbw._escape_log_quoted_value('a"b') == "a%22b"
	assert cbw._escape_log_quoted_value("%22") == "%2522"
	assert cbw._escape_log_quoted_value("a\rb\nc") == "a%0Db%0Ac"
	assert cbw._escape_log_quoted_value("tests-system-python (25)") == "tests-system-python (25)"


def test_refile_cooldown_bypass_log_escapes_a_quote_in_the_job(tmp_path: Path) -> None:
	result, env = _run_leg_cooldown(tmp_path, [_closed_leg_issue(11088, "tests-system-python (24)", 48)], job='tests-system-python (2"5) x="y')
	assert 'action=cooldown_bypass reason=other_leg closed_issue=11088 job="tests-system-python (2%225) x=%22y"' in result.stdout
	assert not [line for line in result.stdout.splitlines() if 'x="y' in line], result.stdout
	assert len(_created(env)) == 1, result.stdout


def test_refile_cooldown_reads_the_leg_from_a_legacy_issue_body(tmp_path: Path) -> None:
	result, env = _run_leg_cooldown(tmp_path, [_closed_leg_issue(11088, "tests-system-python (24)", 48, legacy=True)])
	assert len(_created(env)) == 1, result.stdout
	assert "action=cooldown_bypass reason=other_leg closed_issue=11088" in result.stdout


@pytest.mark.parametrize("legacy", [False, True])
def test_refile_cooldown_holds_back_the_same_leg(tmp_path: Path, legacy: bool) -> None:
	result, env = _run_leg_cooldown(tmp_path, [_closed_leg_issue(11088, "tests-system-python (25)", 48, legacy=legacy)])
	assert _created(env) == []
	assert "CI_BUDGET_ISSUE kind=job_duration subject=tests-system-python action=cooldown closed_issue=11088 cooldown_days=7 urgent_ratio=0.9" in result.stdout
	assert "cooldown_bypass" not in result.stdout


@pytest.mark.parametrize("case", ["unreadable", "any_same_leg"])
def test_refile_cooldown_holds_when_a_closed_issue_has_no_job_or_names_the_leg(tmp_path: Path, case: str) -> None:
	closed = [_closed_leg_issue(11088, "tests-system-python (24)", 48)]
	if case == "unreadable":
		closed.append(_closed_issue(11000, "tests-system-python", 100))
	else:
		closed.append(_closed_leg_issue(11000, "tests-system-python (25)", 100, legacy=True))
	result, env = _run_leg_cooldown(tmp_path, closed)
	assert _created(env) == []
	assert "action=cooldown closed_issue=11088" in result.stdout and "cooldown_bypass" not in result.stdout


def test_cooldown_other_leg_unit() -> None:
	now = cbw.datetime(2026, 12, 11, 12, tzinfo=cbw.timezone.utc)
	finding = {"kind": "job_duration", "subject": "tests-system-python", "value": 1380, "limit": 1800, "job": "tests-system-python (25)"}
	v1 = cbw.marker("job_duration", "tests-system-python")
	leg24 = {"number": 11088, "closed_at": "2026-12-11T01:53:00Z", "body": v1 + "\n" + str(cbw.budget_job_marker("tests-system-python (24)"))}
	old_leg25 = {"number": 10000, "closed_at": "2026-11-01T00:00:00Z", "body": v1 + "\n" + str(cbw.budget_job_marker("tests-system-python (25)"))}
	other_marker = {"number": 9, "closed_at": "2026-12-11T00:00:00Z", "body": cbw.marker("job_duration", "x") + "\nCI job `tests-system-python (25)` in `.github/workflows/ci.yml`"}
	assert cbw.cooldown_other_leg([leg24, old_leg25, other_marker, None, "x"], finding, cooldown_days=7, now=now) == 11088
	assert cbw.cooldown_other_leg([leg24], finding, cooldown_days=0, now=now) is None
	assert cbw.cooldown_other_leg([leg24], {**finding, "job": ""}, cooldown_days=7, now=now) is None
	assert cbw.cooldown_other_leg([leg24], {k: v for k, v in finding.items() if k != "job"}, cooldown_days=7, now=now) is None
	assert cbw.cooldown_other_leg([], finding, cooldown_days=7, now=now) is None
	# A non-matrix job always equals the job its closed issue names.
	plain = {"kind": "job_duration", "subject": "tests-a", "value": 960, "limit": 1200, "job": "tests-a"}
	legacy_plain = {"number": 5, "closed_at": "2026-12-10T00:00:00Z", "body": cbw.issue_body(plain, "u")}
	assert cbw.cooldown_other_leg([legacy_plain], plain, cooldown_days=7, now=now) is None


def test_budget_job_marker_rejects_unsafe_names() -> None:
	assert cbw.budget_job_marker("tests-system-python (25)") == "<!-- ai:ci-budget:job:v1 job=tests-system-python (25) -->"
	for bad in ("", "a<b", "a>b", "a`b", "a\nb", "a\rb", "x" * 201, None, 5):
		assert cbw.budget_job_marker(bad) is None, bad
	assert cbw.budget_job_marker("x" * 200) is not None


def test_closed_issue_job_prefers_the_marker_then_the_legacy_text() -> None:
	v1 = cbw.marker("job_duration", "tests-system-python")
	both = v1 + "\n" + str(cbw.budget_job_marker("tests-system-python (24)")) + "\nCI job `other (1)` in `.github/workflows/ci.yml`"
	assert cbw._closed_issue_job(both) == "tests-system-python (24)"
	# A job marker not directly after a v1 marker (quoted in an edited body) is not read.
	detached = v1 + "\nCI job `other (1)` in `.github/workflows/ci.yml`\n" + str(cbw.budget_job_marker("tests-system-python (24)"))
	assert cbw._closed_issue_job(detached) == "other (1)"
	assert cbw._closed_issue_job(str(cbw.budget_job_marker("tests-system-python (24)"))) is None
	assert cbw._closed_issue_job("CI job `tests-system-python (24)` in `.github/workflows/ci.yml` took") == "tests-system-python (24)"
	assert cbw._closed_issue_job("Release gate job `validate-scripts (orchestrate-poll)` in `.github/workflows/test-and-mark-stable.yml`") == "validate-scripts (orchestrate-poll)"
	for none in ("", "no job here", "CI job `a\nb` in `.github/workflows/ci.yml`", None, 3):
		assert cbw._closed_issue_job(none) is None


def test_issue_body_adds_the_job_marker_only_for_a_matrix_leg() -> None:
	leg = {"kind": "job_duration", "subject": "tests-system-python", "value": 1380, "limit": 1800, "job": "tests-system-python (25)"}
	body = cbw.issue_body(leg, "u")
	lines = body.splitlines()
	assert lines[0] == cbw.marker("job_duration", "tests-system-python")
	assert lines[1] == "<!-- ai:ci-budget:job:v1 job=tests-system-python (25) -->"
	assert cbw._closed_issue_job(body) == "tests-system-python (25)"
	# A matrix leg name the marker cannot carry safely: no marker line.
	unsafe = {**leg, "job": "tests-system-python (<25>)"}
	assert "ai:ci-budget:job:v1" not in cbw.issue_body(unsafe, "u")
	# Non-matrix and workflow-size bodies are unchanged.
	plain = {"kind": "job_duration", "subject": "tests-a", "value": 1176, "limit": 1200, "job": "tests-a"}
	assert cbw.issue_body(plain, "u") == LEGACY_TESTS_A_BODY
	size = {"kind": "workflow_size", "subject": ".github/workflows/x.yml", "value": 410_000, "limit": 480_000}
	assert "ai:ci-budget:job:v1" not in cbw.issue_body(size, "u")


def test_cooldown_other_leg_reads_the_job_after_the_findings_own_marker() -> None:
	now = cbw.datetime(2026, 12, 11, 12, tzinfo=cbw.timezone.utc)
	finding = {"kind": "job_duration", "subject": "tests-system-python", "value": 1380, "limit": 1800, "job": "tests-system-python (25)"}
	# An edited body quoting another finding's marker pair before its own pair.
	quoted = cbw.marker("job_duration", "tests-other") + "\n" + str(cbw.budget_job_marker("tests-other (3)"))
	own = cbw.marker("job_duration", "tests-system-python") + "\n" + str(cbw.budget_job_marker("tests-system-python (25)"))
	same_leg = {"number": 11088, "closed_at": "2026-12-11T01:53:00Z", "body": quoted + "\n\n" + own}
	assert cbw.cooldown_other_leg([same_leg], finding, cooldown_days=7, now=now) is None
	other = cbw.marker("job_duration", "tests-system-python") + "\n" + str(cbw.budget_job_marker("tests-system-python (24)"))
	quoted_same = cbw.marker("job_duration", "tests-other") + "\n" + str(cbw.budget_job_marker("tests-system-python (25)"))
	other_leg = {"number": 11089, "closed_at": "2026-12-11T01:53:00Z", "body": quoted_same + "\n\n" + other}
	# The finding's own marker is not the first line, so the edited body keeps the cooldown.
	assert cbw.cooldown_other_leg([other_leg], finding, cooldown_days=7, now=now) is None
	# The same pair as the body's first line, with another finding's pair quoted after it, is bypassed.
	other_first = {"number": 11089, "closed_at": "2026-12-11T01:53:00Z", "body": other + "\n\n" + quoted_same}
	assert cbw.cooldown_other_leg([other_first], finding, cooldown_days=7, now=now) == 11089
	# A legacy same-leg body with another finding's pair quoted after its text keeps the cooldown.
	legacy_own = cbw.marker("job_duration", "tests-system-python") + "\nCI job `tests-system-python (25)` in `.github/workflows/ci.yml` took 23m00s"
	legacy_same = {"number": 11090, "closed_at": "2026-12-11T01:53:00Z", "body": legacy_own + "\n\n" + quoted}
	assert cbw.cooldown_other_leg([legacy_same], finding, cooldown_days=7, now=now) is None


def test_cooldown_other_leg_fails_closed_on_an_ambiguous_edited_body() -> None:
	now = cbw.datetime(2026, 12, 11, 12, tzinfo=cbw.timezone.utc)
	finding = {"kind": "job_duration", "subject": "tests-system-python", "value": 1380, "limit": 1800, "job": "tests-system-python (25)"}
	v1 = cbw.marker("job_duration", "tests-system-python")
	# A quoted legacy line for another leg before the issue's own legacy text.
	quoted_legacy = v1 + "\nOpened.\n\n> CI job `tests-system-python (24)` in `.github/workflows/ci.yml` quoted\n\nCI job `tests-system-python (25)` in `.github/workflows/ci.yml` took 23m00s"
	# A quoted copy of the finding's own marker pair (another leg) before the issue's own pair.
	quoted_marker = v1 + "\n" + str(cbw.budget_job_marker("tests-system-python (24)")) + "\n\n" + v1 + "\n" + str(cbw.budget_job_marker("tests-system-python (25)"))
	# The finding's marker quoted once mid-body (not the first line), then another leg's job marker.
	quoted_once = "Edited note.\n" + v1 + "\n" + str(cbw.budget_job_marker("tests-system-python (24)")) + "\nCI job `tests-system-python (25)` in `.github/workflows/ci.yml` took 23m00s"
	for body in (quoted_legacy, quoted_marker, quoted_once):
		issue = {"number": 11091, "closed_at": "2026-12-11T01:53:00Z", "body": body}
		assert cbw.cooldown_other_leg([issue], finding, cooldown_days=7, now=now) is None, body


# #11870: an urgent finding measured before the last issue's change merged.
STALE_NOW = datetime(2026, 12, 23, 22, 58, tzinfo=timezone.utc)
STALE_SUBJECT = "test-and-mark-stable.yml/validate-scripts"


def _stale_finding(**overrides: object) -> dict:
	return {"kind": "job_duration", "subject": STALE_SUBJECT, "value": 2714, "limit": 2700, "job": "validate-scripts (unit-tests, 1)", "measured_at": "2026-12-23T19:14:15Z", **overrides}


def _stale_closed(**overrides: object) -> dict:
	body = cbw.marker("job_duration", STALE_SUBJECT) + "\n" + str(cbw.budget_job_marker("validate-scripts (unit-tests, 1)")) + "\nbody"
	return {"number": 11819, "closed_at": "2026-12-23T22:45:37Z", "state_reason": "completed", "body": body, **overrides}


def test_closed_after_measurement_names_the_issue_the_run_predates() -> None:
	assert cbw.closed_after_measurement([_stale_closed()], _stale_finding(), cooldown_days=7, now=STALE_NOW) == 11819
	merged = _stale_closed(labels=[{"name": "ai:ci-budget"}, {"name": "ai:merged"}])
	assert cbw.closed_after_measurement([merged], _stale_finding(), cooldown_days=7, now=STALE_NOW) == 11819
	# ai:closed also marks delivered or already-done closes (unblock_judge.sh,
	# plan_nothing_to_implement_verify.sh), so it still holds the finding back.
	delivered = _stale_closed(labels=[{"name": "ai:ci-budget"}, {"name": "ai:closed"}])
	assert cbw.closed_after_measurement([delivered], _stale_finding(), cooldown_days=7, now=STALE_NOW) == 11819


@pytest.mark.parametrize("finding, closed, days", [
	({"measured_at": "2026-12-23T22:50:00Z"}, {}, 7),
	# A run created after the merge but before issue_pr_status.yml closed the issue.
	({"measured_at": "2026-12-23T22:35:00Z"}, {}, 7),
	({"measured_at": None}, {}, 7),
	({"measured_at": "not a time"}, {}, 7),
	({"job": "validate-scripts (unit-tests, 2)"}, {}, 7),
	({"subject": "test-and-mark-stable.yml/other"}, {}, 7),
	({}, {"state_reason": "not_planned"}, 7),
	({}, {"closed_at": None}, 7),
	({}, {"body": "edited"}, 7),
	({"measured_at": "2026-12-01T00:00:00Z"}, {"closed_at": "2026-12-02T00:00:00Z"}, 7),
	({}, {}, 0),
])
def test_closed_after_measurement_files_when_unclear(finding: dict, closed: dict, days: int) -> None:
	assert cbw.closed_after_measurement([_stale_closed(**closed), None, "x"], _stale_finding(**finding), cooldown_days=days, now=STALE_NOW) is None


@pytest.mark.parametrize("run_before_close", [True, False])
def test_urgent_finding_waits_for_a_run_newer_than_the_last_fix(tmp_path: Path, run_before_close: bool) -> None:
	job_name = "tests-system-python (25)"
	closed = {**_closed_leg_issue(11088, job_name, 48), "state_reason": "completed"}
	closed_at = datetime.fromisoformat(closed["closed_at"].replace("Z", "+00:00"))
	created_at = (closed_at + timedelta(hours=-3 if run_before_close else 3)).isoformat()
	root = _tree(tmp_path, {}, SYSTEM_PYTHON_CI)
	env = _fake_gh(tmp_path, [], [{**_job(job_name, 29 * 60), "created_at": created_at}], closed=[closed])
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert len(_created(env)) == (0 if run_before_close else 1), result.stdout
	assert ("action=stale_measurement closed_issue=11088" in result.stdout) is run_before_close


def test_gate_finding_is_dated_by_its_run(tmp_path: Path, monkeypatch) -> None:
	root = _tree(tmp_path, {}, CI, gate={"jobs": {"tests-a": {"timeout-minutes": 20}}})

	def fake(args: list[str], **_kwargs: object) -> dict:
		if "/workflows/" in args[0]:
			return {"workflow_runs": [{"id": 5, "created_at": "2026-10-09T09:00:00Z"}]}
		return {"jobs": [{**_job("tests-a", 19 * 60), "created_at": "2026-10-09T09:59:00Z"}]}

	monkeypatch.setattr(cbw, "_gh", fake)
	assert [f["measured_at"] for f in cbw.gate_job_findings("o/r", root, 0.75)] == ["2026-10-09T09:00:00Z"]


def test_ci_finding_is_dated_by_the_earliest_job_of_its_run() -> None:
	# A job behind `needs:` is created late; the run's code was picked earlier.
	jobs = [{**_job("early", 60), "created_at": "2026-10-09T09:00:00Z"}, {**_job("late", 19 * 60), "created_at": "2026-10-09T09:59:00Z"}]
	findings = cbw.job_duration_findings(jobs, {"late": 20, "early": 20}, 0.75)
	assert [(f["subject"], f["measured_at"]) for f in findings] == [("late", "2026-10-09T09:00:00Z")]


# ── Consumer limits: review snapshot size and AI Validate time (#11704) ──

CL_CONSUMER = "shubhodeep1/tele-funtoken-msg-scoring"
CL_OTHER = "shubhodeep1/fun-token-multi-chain"
CL_MIB = 1024 * 1024
CL_ARGS = ["--repo", "o/r", "--run-id", "9", "--consumer-limits"]


def _cl_root(tmp_path: Path, consumers: tuple[str, ...] = (CL_CONSUMER,), validate_minutes: int = 270) -> Path:
	ai = tmp_path / ".github" / "ai"
	ai.mkdir(parents=True)
	(ai / "consumer_repos.json").write_text(json.dumps(list(consumers)), encoding="utf-8")
	wf = tmp_path / ".github" / "workflows"
	wf.mkdir(parents=True)
	(wf / "validate.yml").write_text(yaml.safe_dump({"jobs": {"validate": {"timeout-minutes": validate_minutes}}}), encoding="utf-8")
	(wf / "ci.yml").write_text(yaml.safe_dump(CI), encoding="utf-8")
	return tmp_path


def _cl_tree(total_bytes: int, *, truncated: bool = False, extra: tuple[dict, ...] = ()) -> dict:
	entries = []
	left = total_bytes
	while left > 0:
		size = min(left, 8 * CL_MIB)
		entries.append({"path": f"src/f{len(entries)}.py", "type": "blob", "mode": "100644", "size": size})
		left -= size
	return {"tree": entries + list(extra), "truncated": truncated}


def _cl_env(monkeypatch, token: str = "read-pat", event: str = "schedule") -> None:
	for key in list(os.environ):
		if key.startswith(("CI_BUDGET_", "CI_RUNNER_LOAD_", "GITHUB_")):
			monkeypatch.delenv(key, raising=False)
	monkeypatch.setenv("GITHUB_EVENT_NAME", event)
	# The daily slot runs 6 hours from the report hour; start it now.
	monkeypatch.setenv("CI_RUNNER_LOAD_REPORT_HOUR_UTC", str(datetime.now(timezone.utc).hour))
	if token:
		monkeypatch.setenv("CI_BUDGET_CONSUMER_READ_TOKEN", token)


def _cl_fake_gh(monkeypatch, responses: dict[str, object], open_issues: list[dict] | None = None) -> list[dict]:
	calls: list[dict] = []

	def fake(args, *, data=None, token=""):
		path = args[0]
		calls.append({"path": path, "data": data, "token": token, "write": "-X" in args})
		if "issues?state=open" in path:
			return list(open_issues or [])
		if "issues?state=closed" in path:
			return []
		if path.endswith("/labels"):
			return {"name": "ai:ci-budget"}
		if path.endswith("/issues") and "-X" in args:
			return {"number": 88}
		value = responses.get(path)
		if value is None:
			raise RuntimeError("gh: Not Found (HTTP 404)")
		if isinstance(value, Exception):
			raise value
		return value

	monkeypatch.setattr(cbw, "_gh", fake)
	return calls


def _cl_tree_key(repo: str, ref: str = "HEAD") -> str:
	return f"repos/{repo}/git/trees/{ref}?recursive=1"


def _cl_runs_key(repo: str) -> str:
	return f"repos/{repo}/actions/workflows/ai-validate.yml/runs?status=completed&per_page={cbw.CONSUMER_VALIDATE_LISTED_RUNS}"


def _cl_validate_job(minutes: float, conclusion: str = "success", name: str = "validate / validate") -> dict:
	start = datetime(2026, 12, 20, tzinfo=timezone.utc)
	end = (start + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
	return {"name": name, "conclusion": conclusion, "started_at": "2026-12-20T00:00:00Z", "completed_at": end,
		"steps": [{"name": "Run validation", "started_at": "2026-12-20T00:00:00Z", "completed_at": end}]}


@pytest.fixture
def cl_ruw(monkeypatch):
	ruw = cbw._load_sibling_module("review_untrusted_workspace")
	# The limit tele-funtoken-msg-scoring hit on 2026-12-22 (PR #11700 later raised it).
	monkeypatch.setattr(ruw, "MAX_TOTAL", 64 * CL_MIB)
	return ruw


def test_consumer_snapshot_near_limit_opens_one_issue(tmp_path: Path, monkeypatch, capsys, cl_ruw) -> None:
	_cl_env(monkeypatch)
	root = _cl_root(tmp_path)
	calls = _cl_fake_gh(monkeypatch, {_cl_tree_key("o/r"): _cl_tree(1024), _cl_tree_key(CL_CONSUMER): _cl_tree(int(63.94 * CL_MIB))})
	assert cbw.main(["--root", str(root), *CL_ARGS]) == 0
	out = capsys.readouterr().out
	created = [c for c in calls if c["write"] and c["path"].endswith("/issues")]
	assert len(created) == 1, out
	payload = created[0]["data"]
	assert payload["labels"] == ["ai:ci-budget"]
	assert payload["title"] == f"CI budget: review snapshot of {CL_CONSUMER} is 63.94 MiB of its 64 MiB limit"
	assert payload["body"].startswith(cbw.marker("review_snapshot_bytes", CL_CONSUMER) + "\n")
	assert CL_CONSUMER in payload["body"] and "MAX_TOTAL" in payload["body"] and "64 MiB limit" in payload["body"]
	assert "reviewers_failed" in payload["body"] and "src/f0.py" not in payload["body"]
	assert f"CI_BUDGET_CONSUMER repo={CL_CONSUMER} limit=review_snapshot outcome=finding" in out
	assert f"CI_BUDGET_CONSUMER repo={CL_CONSUMER} limit=validate_time outcome=no_workflow" in out
	assert "CI_BUDGET_CONSUMER outcome=done repos=2 read=2 unreadable=0 unknown=0 findings=1" in out
	# Consumer reads use the read token; this repository's read and the writes do not.
	assert all(c["token"] == "read-pat" for c in calls if CL_CONSUMER in c["path"])
	assert all(c["token"] == "" for c in calls if CL_CONSUMER not in c["path"])


def test_consumer_snapshot_second_run_opens_no_duplicate(tmp_path: Path, monkeypatch, capsys, cl_ruw) -> None:
	_cl_env(monkeypatch)
	root = _cl_root(tmp_path)
	existing = [{"number": 88, "body": cbw.marker("review_snapshot_bytes", CL_CONSUMER) + "\nbody"}]
	calls = _cl_fake_gh(monkeypatch, {_cl_tree_key("o/r"): _cl_tree(1024), _cl_tree_key(CL_CONSUMER): _cl_tree(int(63.94 * CL_MIB))}, existing)
	assert cbw.main(["--root", str(root), *CL_ARGS]) == 0
	out = capsys.readouterr().out
	assert not [c for c in calls if c["write"]], out
	assert f"CI_BUDGET_ISSUE kind=review_snapshot_bytes subject={CL_CONSUMER} action=exists" in out


def test_consumer_validate_cancelled_run_counts(tmp_path: Path, monkeypatch, capsys) -> None:
	_cl_env(monkeypatch)
	root = _cl_root(tmp_path)
	responses = {
		_cl_tree_key("o/r"): _cl_tree(1024), _cl_tree_key(CL_CONSUMER): _cl_tree(1024),
		_cl_runs_key(CL_CONSUMER): {"workflow_runs": [{"id": 501}, {"id": 502}]},
		f"repos/{CL_CONSUMER}/actions/runs/501/jobs?per_page=100": {"jobs": [_cl_validate_job(0.9 * 270, "cancelled"), _cl_validate_job(200, name="prepare")]},
		f"repos/{CL_CONSUMER}/actions/runs/502/jobs?per_page=100": {"jobs": [_cl_validate_job(120)]},
	}
	calls = _cl_fake_gh(monkeypatch, responses)
	findings = cbw.consumer_limit_findings("o/r", root, 0.75, 0.75)
	out = capsys.readouterr().out
	assert [(f["kind"], f["subject"], f["value"], f["limit"]) for f in findings] == [("validate_job_time", CL_CONSUMER, int(0.9 * 270 * 60), 270 * 60)]
	assert findings[0]["runs"] == [{"id": 501, "conclusion": "cancelled", "seconds": int(0.9 * 270 * 60)}, {"id": 502, "conclusion": "success", "seconds": 7200}]
	assert f"CI_BUDGET_CONSUMER repo={CL_CONSUMER} limit=validate_time outcome=finding value=14580 limit_value=16200" in out
	assert all(c["token"] == "read-pat" for c in calls if CL_CONSUMER in c["path"])
	title, body = cbw.issue_title(findings[0]), cbw.issue_body(findings[0], "https://github.com/o/r/actions/runs/9")
	assert title == f"CI budget: AI Validate in {CL_CONSUMER} took 243m00s of its 270-minute timeout"
	assert body.startswith(cbw.marker("validate_job_time", CL_CONSUMER))
	assert f"https://github.com/{CL_CONSUMER}/actions/runs/501 (cancelled, 243m00s)" in body
	assert "jobs.validate.timeout-minutes" in body and "prepare" not in body


def test_consumer_truncated_tree_is_unknown(monkeypatch, capsys, cl_ruw) -> None:
	outcome, found = cbw.review_snapshot_findings(CL_CONSUMER, _cl_tree(1024, truncated=True), 0.75)
	out = capsys.readouterr().out
	assert (outcome, found) == ("unknown", [])
	assert "::warning::" in out and f"repo={CL_CONSUMER} limit=review_snapshot outcome=unknown reason=truncated" in out
	assert "outcome=ok" not in out
	# A lower bound already over the ratio is a finding, worded as a lower bound.
	outcome, found = cbw.review_snapshot_findings(CL_CONSUMER, _cl_tree(int(60 * CL_MIB), truncated=True), 0.75)
	capsys.readouterr()
	assert outcome == "finding" and [f["kind"] for f in found] == ["review_snapshot_bytes"]
	assert found[0]["lower_bound"] is True
	assert "lower bound" in cbw.issue_body(found[0], "https://github.com/o/r/actions/runs/9")


def test_consumer_unreadable_repo_warns_and_continues(tmp_path: Path, monkeypatch, capsys, cl_ruw) -> None:
	_cl_env(monkeypatch)
	root = _cl_root(tmp_path, consumers=(CL_CONSUMER, CL_OTHER))
	responses = {
		_cl_tree_key("o/r"): _cl_tree(1024),
		_cl_tree_key(CL_CONSUMER): RuntimeError("gh: Server Error (HTTP 500)"),
		_cl_runs_key(CL_CONSUMER): RuntimeError("gh: Server Error (HTTP 500)"),
		_cl_tree_key(CL_OTHER): _cl_tree(1024),
	}
	calls = _cl_fake_gh(monkeypatch, responses)
	assert cbw.main(["--root", str(root), *CL_ARGS]) == 0
	out = capsys.readouterr().out
	assert f"::warning::ci_budget_watch: could not read {CL_CONSUMER} (gh: Server Error (HTTP 500))." in out
	assert f"CI_BUDGET_CONSUMER repo={CL_CONSUMER} limit=review_snapshot outcome=unreadable" in out
	assert f"CI_BUDGET_CONSUMER repo={CL_CONSUMER} limit=validate_time outcome=unreadable" in out
	assert f"CI_BUDGET_CONSUMER repo={CL_OTHER} limit=review_snapshot outcome=ok" in out
	assert "CI_BUDGET_CONSUMER outcome=done repos=3 read=2 unreadable=1 unknown=0 findings=0" in out
	assert _cl_tree_key(CL_OTHER) in [c["path"] for c in calls]


@pytest.mark.parametrize(("value", "expected"), [(47 * CL_MIB, 0), (48 * CL_MIB, 1), (49 * CL_MIB, 1)])
def test_consumer_snapshot_bytes_ratio_boundaries(capsys, cl_ruw, value: int, expected: int) -> None:
	outcome, found = cbw.review_snapshot_findings(CL_CONSUMER, _cl_tree(value), 0.75)
	assert len(found) == expected and outcome == ("finding" if expected else "ok")


@pytest.mark.parametrize(("files", "expected"), [(3749, 0), (3750, 1), (3751, 1)])
def test_consumer_snapshot_files_ratio_boundaries(capsys, monkeypatch, files: int, expected: int) -> None:
	ruw = cbw._load_sibling_module("review_untrusted_workspace")
	monkeypatch.setattr(ruw, "MAX_FILES", 5000)
	tree = {"tree": [{"path": f"a/f{i}.py", "type": "blob", "mode": "100644", "size": 1} for i in range(files)]}
	_outcome, found = cbw.review_snapshot_findings(CL_CONSUMER, tree, 0.75)
	assert [f["kind"] for f in found] == ["review_snapshot_files"] * expected
	if expected:
		assert cbw.issue_title(found[0]) == f"CI budget: review snapshot of {CL_CONSUMER} has {files:,} of its 5,000 files"


@pytest.mark.parametrize(("minutes", "expected"), [(202, "ok"), (202.5, "finding"), (203, "finding")])
def test_consumer_validate_time_ratio_boundaries(capsys, minutes: float, expected: str) -> None:
	outcome, found = cbw.validate_time_findings(CL_CONSUMER, [{"id": 7}], {7: [_cl_validate_job(minutes)]}, 270 * 60, 0.75)
	assert outcome == expected and len(found) == (expected == "finding")


def test_consumer_validate_time_allowlists_conclusions_and_checks_run_ids(capsys) -> None:
	runs = [{"id": True}, {"id": "8"}, {"id": 9}, {"id": 10}, {"id": 11}]
	jobs = {9: [_cl_validate_job(250, "weird\nvalue")], 10: [_cl_validate_job(1, "skipped")], 11: [_cl_validate_job(260)]}
	outcome, found = cbw.validate_time_findings(CL_CONSUMER, runs, jobs, 270 * 60, 0.75)
	# Only the first CONSUMER_VALIDATE_RUNS runs are read, and only integer ids count.
	assert outcome == "finding" and found[0]["runs"] == [{"id": 9, "conclusion": "other", "seconds": 15000}]
	outcome, found = cbw.validate_time_findings(CL_CONSUMER, [], {}, 270 * 60, 0.75)
	assert (outcome, found) == ("unknown", [])
	assert "reason=no_measured_run" in capsys.readouterr().out


def test_review_snapshot_measure_uses_the_real_snapshot_rules(cl_ruw) -> None:
	entries = [
		{"path": "src/app.py", "type": "blob", "mode": "100644", "size": 10},
		{"path": "README.md", "type": "blob", "mode": "100644", "size": 5},
		{"path": "node_modules/x/index.js", "type": "blob", "mode": "100644", "size": 1000},
		{"path": ".env", "type": "blob", "mode": "100644", "size": 1000},
		{"path": "link.py", "type": "blob", "mode": "120000", "size": 1000},
		{"path": "big.py", "type": "blob", "mode": "100644", "size": cl_ruw.MAX_FILE + 1},
		{"path": "src", "type": "tree", "mode": "040000"},
		{"path": "image.png", "type": "blob", "mode": "100644", "size": 1000},
		{"path": "odd.py", "type": "blob", "mode": "100644", "size": True},
		{"path": 5, "type": "blob", "mode": "100644", "size": 1000},
		"junk",
	]
	assert cbw.review_snapshot_measure(entries) == {"bytes": 15, "files": 2}


@pytest.mark.parametrize(("event", "hour_offset", "reason"), [("push", 0, "not_schedule"), ("schedule", 6, "not_daily_slot")])
def test_consumer_limits_skip_outside_the_daily_slot(tmp_path: Path, monkeypatch, capsys, event: str, hour_offset: int, reason: str) -> None:
	_cl_env(monkeypatch, event=event)
	monkeypatch.setenv("CI_RUNNER_LOAD_REPORT_HOUR_UTC", str((datetime.now(timezone.utc).hour - hour_offset) % 24))
	calls = _cl_fake_gh(monkeypatch, {})
	assert cbw.consumer_limit_findings("o/r", _cl_root(tmp_path), 0.75, 0.75) == []
	assert capsys.readouterr().out.strip() == f"CI_BUDGET_CONSUMER outcome=skipped reason={reason}"
	assert calls == []


def test_consumer_limits_without_a_read_token_check_this_repo_only(tmp_path: Path, monkeypatch, capsys, cl_ruw) -> None:
	_cl_env(monkeypatch, token="")
	calls = _cl_fake_gh(monkeypatch, {_cl_tree_key("o/r"): _cl_tree(1024)})
	assert cbw.consumer_limit_findings("o/r", _cl_root(tmp_path), 0.75, 0.75) == []
	out = capsys.readouterr().out
	assert f"CI_BUDGET_CONSUMER repo={CL_CONSUMER} outcome=skipped reason=no_token" in out
	assert "CI_BUDGET_CONSUMER repo=o/r limit=review_snapshot outcome=ok" in out
	assert [c["path"] for c in calls] == [_cl_tree_key("o/r")]


def test_consumer_tree_falls_back_to_the_default_branch(tmp_path: Path, monkeypatch, capsys, cl_ruw) -> None:
	_cl_env(monkeypatch)
	responses = {_cl_tree_key("o/r"): _cl_tree(1024), f"repos/{CL_CONSUMER}": {"default_branch": "trunk"}, _cl_tree_key(CL_CONSUMER, "trunk"): _cl_tree(2048)}
	_cl_fake_gh(monkeypatch, responses)
	cbw.consumer_limit_findings("o/r", _cl_root(tmp_path), 0.75, 0.75)
	assert f"CI_BUDGET_CONSUMER repo={CL_CONSUMER} limit=review_snapshot outcome=ok value=2048" in capsys.readouterr().out
	# An unsafe default branch never reaches an API path.
	responses[f"repos/{CL_CONSUMER}"] = {"default_branch": "../x"}
	calls = _cl_fake_gh(monkeypatch, responses)
	cbw.consumer_limit_findings("o/r", _cl_root(tmp_path / "again"), 0.75, 0.75)
	assert f"CI_BUDGET_CONSUMER repo={CL_CONSUMER} limit=review_snapshot outcome=unreadable" in capsys.readouterr().out
	assert not any("../x" in c["path"] for c in calls)


def test_consumer_limits_reads_stop_at_the_deadline(tmp_path: Path, monkeypatch, capsys) -> None:
	_cl_env(monkeypatch)
	monkeypatch.setattr(cbw, "CONSUMER_LIMITS_DEADLINE_SECONDS", -1)
	calls = _cl_fake_gh(monkeypatch, {})
	assert cbw.consumer_limit_findings("o/r", _cl_root(tmp_path), 0.75, 0.75) == []
	out = capsys.readouterr().out
	assert calls == []
	assert f"CI_BUDGET_CONSUMER repo={CL_CONSUMER} limit=validate_time outcome=unreadable reason=deadline" in out
	assert "outcome=done repos=2 read=0 unreadable=2" in out


def test_consumer_limits_flag_skips_the_other_checks(tmp_path: Path, monkeypatch, capsys, cl_ruw) -> None:
	_cl_env(monkeypatch)
	root = _cl_root(tmp_path)
	(root / ".github" / "workflows" / "big.yml").write_text("x" * 450_000, encoding="utf-8")
	calls = _cl_fake_gh(monkeypatch, {_cl_tree_key("o/r"): _cl_tree(1024), _cl_tree_key(CL_CONSUMER): _cl_tree(1024)})
	assert cbw.main(["--root", str(root), *CL_ARGS]) == 0
	out = capsys.readouterr().out
	assert "kind=workflow_size" not in out and "CI_BUDGET_GATE" not in out and "CI_RUNNER_LOAD" not in out
	assert not any("/runs/9/jobs" in c["path"] for c in calls)
	assert "CI_BUDGET findings=0" in out


def test_consumer_limits_slot_follows_the_run_creation_time(tmp_path: Path, monkeypatch, capsys) -> None:
	_cl_env(monkeypatch)
	monkeypatch.setenv("GITHUB_RUN_ID", "77")
	# The step runs inside the slot, but the run was created 7 hours earlier.
	created = (datetime.now(timezone.utc) - timedelta(hours=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
	calls = _cl_fake_gh(monkeypatch, {"repos/o/r/actions/runs/77": {"created_at": created}})
	assert cbw.consumer_limit_findings("o/r", _cl_root(tmp_path), 0.75, 0.75) == []
	assert capsys.readouterr().out.strip() == "CI_BUDGET_CONSUMER outcome=skipped reason=not_daily_slot"
	assert [c["path"] for c in calls] == ["repos/o/r/actions/runs/77"]


def test_consumer_limits_slot_falls_back_to_now_when_the_run_is_unreadable(tmp_path: Path, monkeypatch, capsys, cl_ruw) -> None:
	_cl_env(monkeypatch, token="")
	monkeypatch.setenv("GITHUB_RUN_ID", "77")
	_cl_fake_gh(monkeypatch, {_cl_tree_key("o/r"): _cl_tree(1024)})
	cbw.consumer_limit_findings("o/r", _cl_root(tmp_path), 0.75, 0.75)
	out = capsys.readouterr().out
	assert "::warning::ci_budget_watch: could not read this run's creation time" in out
	assert "CI_BUDGET_CONSUMER repo=o/r limit=review_snapshot outcome=ok" in out


def test_consumer_validate_timed_out_run_is_a_finding_below_the_ratio(capsys) -> None:
	# A consumer pinned to a 180-minute timeout, measured against 270 minutes.
	runs = [{"id": 7, "created_at": "2026-12-20T00:00:00Z"}, {"id": 8, "created_at": "2026-12-21T00:00:00Z"}]
	jobs = {7: [_cl_validate_job(180, "timed_out")], 8: [_cl_validate_job(60)]}
	outcome, found = cbw.validate_time_findings(CL_CONSUMER, runs, jobs, 270 * 60, 0.75)
	assert outcome == "finding" and found[0]["value"] == 180 * 60
	# measured_at is the newest qualifying run, not the newest run.
	assert found[0]["measured_at"] == "2026-12-20T00:00:00Z"


def _cl_cut_off_responses(annotation_message: str) -> dict:
	job = {**_cl_validate_job(180, "cancelled"), "check_run_url": f"https://api.github.com/repos/{CL_CONSUMER}/check-runs/601"}
	return {
		_cl_tree_key("o/r"): _cl_tree(1024), _cl_tree_key(CL_CONSUMER): _cl_tree(1024),
		_cl_runs_key(CL_CONSUMER): {"workflow_runs": [{"id": 7, "conclusion": "cancelled", "created_at": "2026-12-20T00:00:00Z"}]},
		f"repos/{CL_CONSUMER}/actions/runs/7/jobs?per_page=100": {"jobs": [job]},
		f"repos/{CL_CONSUMER}/check-runs/601/annotations?per_page=100": [{"annotation_level": "failure", "message": annotation_message}],
	}


def test_consumer_validate_cancelled_at_its_time_limit_is_a_finding_below_the_ratio(tmp_path: Path, monkeypatch, capsys) -> None:
	# GitHub reports a job stopped at `timeout-minutes` as `cancelled` with the
	# runner's timeout annotation; 180 of 270 minutes is under the ratio.
	_cl_env(monkeypatch)
	calls = _cl_fake_gh(monkeypatch, _cl_cut_off_responses("The job running on runner r1 has exceeded the maximum execution time of 180 minutes."))
	findings = cbw.consumer_limit_findings("o/r", _cl_root(tmp_path), 0.75, 0.75)
	assert [(f["kind"], f["value"]) for f in findings] == [("validate_job_time", 180 * 60)]
	assert findings[0]["runs"] == [{"id": 7, "conclusion": "cancelled", "seconds": 180 * 60, "cut_off": True}]
	assert findings[0]["measured_at"] == "2026-12-20T00:00:00Z"
	assert all(c["token"] == "read-pat" for c in calls if CL_CONSUMER in c["path"])
	assert cbw.issue_title(findings[0]).endswith("of its 270-minute timeout (a run was stopped at its time limit)")
	body = cbw.issue_body(findings[0], "https://github.com/o/r/actions/runs/9")
	assert "stopped at its time limit" in body and body.startswith(cbw.marker("validate_job_time", CL_CONSUMER))


def test_consumer_validate_cancelled_without_the_timeout_annotation_stays_under_the_ratio(tmp_path: Path, monkeypatch, capsys) -> None:
	_cl_env(monkeypatch)
	_cl_fake_gh(monkeypatch, _cl_cut_off_responses("The operation was canceled."))
	assert cbw.consumer_limit_findings("o/r", _cl_root(tmp_path), 0.75, 0.75) == []
	assert f"CI_BUDGET_CONSUMER repo={CL_CONSUMER} limit=validate_time outcome=ok" in capsys.readouterr().out


def test_consumer_validate_unreadable_annotations_fail_open(tmp_path: Path, monkeypatch, capsys) -> None:
	_cl_env(monkeypatch)
	responses = _cl_cut_off_responses("unused")
	responses[f"repos/{CL_CONSUMER}/check-runs/601/annotations?per_page=100"] = RuntimeError("gh: Server Error (HTTP 500)")
	_cl_fake_gh(monkeypatch, responses)
	assert cbw.consumer_limit_findings("o/r", _cl_root(tmp_path), 0.75, 0.75) == []
	out = capsys.readouterr().out
	assert "could not read the annotations of a cancelled AI Validate run" in out
	assert f"CI_BUDGET_CONSUMER repo={CL_CONSUMER} limit=validate_time outcome=ok" in out
	assert "unreadable=0" in out


@pytest.mark.parametrize("payload", [{"not": "a list"}, [{"annotation_level": "notice", "message": "x"}] * 100, [{"annotation_level": 1, "message": "x"}]])
def test_consumer_validate_incomplete_annotations_warn(tmp_path: Path, monkeypatch, capsys, payload) -> None:
	# A non-list, a full page or a malformed item is unreadable, never an empty set.
	_cl_env(monkeypatch)
	responses = _cl_cut_off_responses("unused")
	responses[f"repos/{CL_CONSUMER}/check-runs/601/annotations?per_page=100"] = payload
	_cl_fake_gh(monkeypatch, responses)
	assert cbw.consumer_limit_findings("o/r", _cl_root(tmp_path), 0.75, 0.75) == []
	out = capsys.readouterr().out
	assert "could not read the annotations of a cancelled AI Validate run" in out
	assert "run=7 check_run=601: annotations_unreadable" in out


@pytest.mark.parametrize(("closed_at", "action"), [("2026-12-19T00:00:00Z", "opened"), ("2026-12-22T00:00:00Z", "stale_measurement")])
def test_consumer_validate_cut_off_skips_the_cooldown_but_not_the_stale_guard(tmp_path: Path, monkeypatch, capsys, closed_at: str, action: str) -> None:
	# A cut-off finding is below the urgent ratio by construction; it must not
	# sit in the cooldown, and a run older than the close must not re-file.
	_cl_env(monkeypatch)
	# The fixed clock below is 00:00 UTC; keep it inside the daily slot.
	monkeypatch.setenv("CI_RUNNER_LOAD_REPORT_HOUR_UTC", "0")
	monkeypatch.setenv("CI_BUDGET_REFILE_COOLDOWN_DAYS", "90")
	_cl_fake_gh(monkeypatch, _cl_cut_off_responses("The job running on runner r1 has exceeded the maximum execution time of 180 minutes."))
	inner = cbw._gh
	closed = [{"number": 41, "state_reason": "completed", "closed_at": closed_at, "body": cbw.marker("validate_job_time", CL_CONSUMER) + "\nbody"}]
	monkeypatch.setattr(cbw, "_gh", lambda args, *, data=None, token="": closed if "issues?state=closed" in args[0] else inner(args, data=data, token=token))
	monkeypatch.setattr(cbw, "datetime", type("FixedDatetime", (datetime,), {"now": classmethod(lambda cls, tz=None: datetime(2026, 12, 23, tzinfo=timezone.utc) if tz else datetime(2026, 12, 23))}))
	assert cbw.main(["--root", str(_cl_root(tmp_path)), *CL_ARGS]) == 0
	out = capsys.readouterr().out
	assert f"CI_BUDGET_ISSUE kind=validate_job_time subject={CL_CONSUMER} action={action}" in out, out
	assert "action=cooldown " not in out


@pytest.mark.parametrize(("state_reason", "closed_at"), [("not_planned", "2026-12-22T00:00:00Z"), ("completed", "2026-12-20T00:05:00Z")])
def test_consumer_validate_cut_off_keeps_the_cooldown_after_a_close_newer_than_the_run(tmp_path: Path, monkeypatch, capsys, state_reason: str, closed_at: str) -> None:
	# A not-planned close, or a close inside the stale-measurement grace, comes
	# after the cut-off run: the same run must not re-file the issue every day.
	_cl_env(monkeypatch)
	# The fixed clock below is 00:00 UTC; keep it inside the daily slot.
	monkeypatch.setenv("CI_RUNNER_LOAD_REPORT_HOUR_UTC", "0")
	monkeypatch.setenv("CI_BUDGET_REFILE_COOLDOWN_DAYS", "90")
	calls = _cl_fake_gh(monkeypatch, _cl_cut_off_responses("The job running on runner r1 has exceeded the maximum execution time of 180 minutes."))
	inner = cbw._gh
	closed = [{"number": 41, "state_reason": state_reason, "closed_at": closed_at, "body": cbw.marker("validate_job_time", CL_CONSUMER) + "\nbody"}]
	monkeypatch.setattr(cbw, "_gh", lambda args, *, data=None, token="": closed if "issues?state=closed" in args[0] else inner(args, data=data, token=token))
	monkeypatch.setattr(cbw, "datetime", type("FixedDatetime", (datetime,), {"now": classmethod(lambda cls, tz=None: datetime(2026, 12, 23, tzinfo=timezone.utc) if tz else datetime(2026, 12, 23))}))
	assert cbw.main(["--root", str(_cl_root(tmp_path)), *CL_ARGS]) == 0
	out = capsys.readouterr().out
	assert f"CI_BUDGET_ISSUE kind=validate_job_time subject={CL_CONSUMER} action=cooldown closed_issue=41" in out, out
	assert "action=opened" not in out
	assert not [c for c in calls if c["write"] and c["path"].endswith("/issues")]


def test_consumer_validate_old_cut_off_run_with_a_newer_ratio_run_keeps_the_cooldown(tmp_path: Path, monkeypatch, capsys) -> None:
	# The cut-off run predates the close; a newer run in the 0.75-0.9 band must
	# not make it look newer than the close and re-file inside the cooldown.
	_cl_env(monkeypatch)
	monkeypatch.setenv("CI_RUNNER_LOAD_REPORT_HOUR_UTC", "0")
	monkeypatch.setenv("CI_BUDGET_REFILE_COOLDOWN_DAYS", "90")
	responses = _cl_cut_off_responses("The job running on runner r1 has exceeded the maximum execution time of 180 minutes.")
	responses[_cl_runs_key(CL_CONSUMER)] = {"workflow_runs": [
		{"id": 8, "conclusion": "success", "created_at": "2026-12-22T00:00:00Z"},
		{"id": 7, "conclusion": "cancelled", "created_at": "2026-12-20T00:00:00Z"},
	]}
	responses[f"repos/{CL_CONSUMER}/actions/runs/8/jobs?per_page=100"] = {"jobs": [_cl_validate_job(0.8 * 270)]}
	calls = _cl_fake_gh(monkeypatch, responses)
	inner = cbw._gh
	closed = [{"number": 41, "state_reason": "completed", "closed_at": "2026-12-21T00:00:00Z", "body": cbw.marker("validate_job_time", CL_CONSUMER) + "\nbody"}]
	monkeypatch.setattr(cbw, "_gh", lambda args, *, data=None, token="": closed if "issues?state=closed" in args[0] else inner(args, data=data, token=token))
	monkeypatch.setattr(cbw, "datetime", type("FixedDatetime", (datetime,), {"now": classmethod(lambda cls, tz=None: datetime(2026, 12, 23, tzinfo=timezone.utc) if tz else datetime(2026, 12, 23))}))
	assert cbw.main(["--root", str(_cl_root(tmp_path)), *CL_ARGS]) == 0
	out = capsys.readouterr().out
	assert f"CI_BUDGET_ISSUE kind=validate_job_time subject={CL_CONSUMER} action=stale_measurement closed_issue=41 measured_at=2026-12-20T00:00:00Z" in out, out
	assert "cut_off_after_close" not in out and "action=opened" not in out
	assert not [c for c in calls if c["write"] and c["path"].endswith("/issues")]


def test_consumer_validate_finding_older_than_the_fix_is_stale() -> None:
	finding = {"kind": "validate_job_time", "subject": CL_CONSUMER, "value": 16200, "limit": 16200, "measured_at": "2026-12-20T00:00:00Z"}
	closed = [{"number": 41, "state_reason": "completed", "closed_at": "2026-12-22T00:00:00Z", "body": cbw.marker("validate_job_time", CL_CONSUMER) + "\nbody"}]
	now = datetime(2026, 12, 23, tzinfo=timezone.utc)
	assert cbw.closed_after_measurement(closed, finding, cooldown_days=7, now=now) == 41
	assert cbw.closed_after_measurement(closed, {**finding, "measured_at": "2026-12-22T06:00:00Z"}, cooldown_days=7, now=now) is None


def test_consumer_validate_skipped_runs_do_not_take_a_slot(tmp_path: Path, monkeypatch, capsys) -> None:
	_cl_env(monkeypatch)
	responses = {
		_cl_tree_key("o/r"): _cl_tree(1024), _cl_tree_key(CL_CONSUMER): _cl_tree(1024),
		_cl_runs_key(CL_CONSUMER): {"workflow_runs": [{"id": 1, "conclusion": "skipped"}, {"id": 2, "conclusion": "skipped"}, {"id": 3, "conclusion": "skipped"}, {"id": 4, "conclusion": "success"}]},
		f"repos/{CL_CONSUMER}/actions/runs/4/jobs?per_page=100": {"jobs": [_cl_validate_job(250)]},
	}
	calls = _cl_fake_gh(monkeypatch, responses)
	findings = cbw.consumer_limit_findings("o/r", _cl_root(tmp_path), 0.75, 0.75)
	assert [f["kind"] for f in findings] == ["validate_job_time"]
	assert not any("/runs/1/jobs" in c["path"] for c in calls)


def test_review_snapshot_measure_counts_claude_inventory_paths(cl_ruw) -> None:
	entries = [
		{"path": ".claude/commands/plan.md", "type": "blob", "mode": "100644", "size": 7},
		{"path": ".claude/docs/ref.md", "type": "blob", "mode": "100644", "size": 3},
		{"path": ".claude/commands/nested/x.md", "type": "blob", "mode": "100644", "size": 100},
	]
	assert cbw.review_snapshot_measure(entries) == {"bytes": 10, "files": 2}


@pytest.mark.parametrize(("raw", "expected"), [(None, 0.75), ("0.5", 0.5), ("1", 0.75), ("x", 0.75)])
def test_review_snapshot_warn_ratio_setting(tmp_path: Path, monkeypatch, capsys, raw: str | None, expected: float) -> None:
	_cl_env(monkeypatch)
	if raw is not None:
		monkeypatch.setenv("CI_BUDGET_REVIEW_SNAPSHOT_WARN_RATIO", raw)
	seen: list[float] = []
	monkeypatch.setattr(cbw, "consumer_limit_findings", lambda repo, root, snapshot_ratio, job_ratio: seen.append(snapshot_ratio) or [])
	assert cbw.main(["--root", str(_cl_root(tmp_path)), *CL_ARGS]) == 0
	assert seen == [expected]


# #11709: an open issue for one matrix leg must not hide another leg.
SYSTEM_PYTHON_MARKER = cbw.marker("job_duration", "tests-system-python")


def _open_leg_issue(number: int, job: str, *, legacy: bool = False) -> dict:
	if legacy:
		body = SYSTEM_PYTHON_MARKER + f"\nOpened automatically.\n\nCI job `{job}` in `.github/workflows/ci.yml` took 28m44s"
	else:
		body = SYSTEM_PYTHON_MARKER + "\n" + str(cbw.budget_job_marker(job)) + "\nbody"
	return {"number": number, "body": body}


def _cancelled_leg(name: str, seconds: int = 30 * 60) -> dict:
	# Cancelled at its limit after its steps ran.
	return {**_job(name, seconds, conclusion="cancelled"),
		"steps": [{"name": "Run tests", "started_at": "2026-10-09T10:00:00Z", "completed_at": "2026-10-09T10:30:00Z"}]}


def test_open_issue_for_another_leg_files_the_over_budget_leg(tmp_path: Path) -> None:
	open_issues = [_open_leg_issue(11501, "tests-system-python (16)")]
	root = _tree(tmp_path / "a", {}, SYSTEM_PYTHON_CI)
	env = _fake_gh(tmp_path / "a", open_issues, [_cancelled_leg("tests-system-python (5)")], closed=[])
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	created = _created(env)
	assert len(created) == 1, result.stdout
	assert "::warning::CI_BUDGET kind=job_duration subject=tests-system-python value=1800 limit=1800" in result.stdout
	assert 'CI_BUDGET_ISSUE kind=job_duration subject=tests-system-python action=exists_bypass reason=other_leg open_issue=11501 job="tests-system-python (5)"' in result.stdout
	assert "action=opened number=77" in result.stdout
	body = json.loads(created[0]["stdin"])["body"]
	assert body.startswith(SYSTEM_PYTHON_MARKER + "\n<!-- ai:ci-budget:job:v1 job=tests-system-python (5) -->\n")
	# No extra API call: one open listing; the closed listing (read for urgent
	# findings since #11870) once.
	calls = [json.loads(line) for line in Path(env["LOG"]).read_text().splitlines()]
	assert len([c for c in calls if "issues?state=open" in c["args"][1]]) == 1
	assert len([c for c in calls if "issues?state=closed" in c["args"][1]]) == 1
	# A second run sees the new issue open and files nothing.
	root_b = _tree(tmp_path / "b", {}, SYSTEM_PYTHON_CI)
	env_b = _fake_gh(tmp_path / "b", [*open_issues, {"number": 77, "body": body}], [_cancelled_leg("tests-system-python (5)")], closed=[])
	result_b = _run(root_b, env_b)
	assert result_b.returncode == 0, result_b.stderr
	assert _created(env_b) == [], result_b.stdout
	assert "CI_BUDGET_ISSUE kind=job_duration subject=tests-system-python action=exists\n" in result_b.stdout


@pytest.mark.parametrize("case", ["same_leg", "same_leg_legacy", "marker_only", "not_first", "repeated", "no_matrix"])
def test_open_issue_for_the_same_leg_or_unreadable_leg_keeps_exists(tmp_path: Path, case: str) -> None:
	ci, job, subject = SYSTEM_PYTHON_CI, _cancelled_leg("tests-system-python (5)"), "tests-system-python"
	leg16 = str(cbw.budget_job_marker("tests-system-python (16)"))
	bodies = {
		"same_leg": _open_leg_issue(11501, "tests-system-python (5)")["body"],
		"same_leg_legacy": _open_leg_issue(11501, "tests-system-python (5)", legacy=True)["body"],
		"marker_only": SYSTEM_PYTHON_MARKER + "\nbody",
		"not_first": "edited\n" + SYSTEM_PYTHON_MARKER + "\n" + leg16,
		"repeated": SYSTEM_PYTHON_MARKER + "\n" + leg16 + "\n" + SYSTEM_PYTHON_MARKER,
	}
	if case == "no_matrix":
		ci, job, subject = CI, _job("tests-a", 19 * 60), "tests-a"
		body = cbw.issue_body({"kind": "job_duration", "subject": "tests-a", "value": 960, "limit": 1200, "job": "tests-a"}, "u")
	else:
		body = bodies[case]
	root = _tree(tmp_path, {}, ci)
	env = _fake_gh(tmp_path, [{"number": 11501, "body": body}], [job], closed=[])
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert _created(env) == [], result.stdout
	assert f"CI_BUDGET_ISSUE kind=job_duration subject={subject} action=exists\n" in result.stdout
	assert "exists_bypass" not in result.stdout


def test_open_issue_for_another_leg_legacy_body(tmp_path: Path) -> None:
	root = _tree(tmp_path, {}, SYSTEM_PYTHON_CI)
	env = _fake_gh(tmp_path, [_open_leg_issue(11501, "tests-system-python (16)", legacy=True)], [_cancelled_leg("tests-system-python (5)")], closed=[])
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert len(_created(env)) == 1, result.stdout
	assert "action=exists_bypass reason=other_leg open_issue=11501" in result.stdout


def test_open_issue_other_leg_opens_one_issue_per_run(tmp_path: Path) -> None:
	root = _tree(tmp_path, {}, SYSTEM_PYTHON_CI)
	jobs = [_cancelled_leg("tests-system-python (5)"), _cancelled_leg("tests-system-python (7)")]
	env = _fake_gh(tmp_path, [_open_leg_issue(11501, "tests-system-python (16)")], jobs, closed=[])
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert len(_created(env)) == 1, result.stdout
	assert "CI_BUDGET_ISSUE kind=job_duration subject=tests-system-python action=exists reason=opened_this_run" in result.stdout


def test_open_issue_other_leg_unit() -> None:
	finding = {"kind": "job_duration", "subject": "tests-system-python", "value": 1800, "limit": 1800, "job": "tests-system-python (5)"}
	leg16 = _open_leg_issue(11501, "tests-system-python (16)")
	leg7 = _open_leg_issue(11600, "tests-system-python (7)", legacy=True)
	leg5 = _open_leg_issue(11400, "tests-system-python (5)")
	unrelated = {"number": 1, "body": cbw.marker("job_duration", "tests-a") + "\nbody"}
	assert cbw.open_issue_other_leg(None, finding) is None
	assert cbw.open_issue_other_leg({"x": leg16}, finding) is None
	assert cbw.open_issue_other_leg([leg16, SYSTEM_PYTHON_MARKER], finding) is None
	assert cbw.open_issue_other_leg([leg16, {**leg7, "number": "11600"}], finding) is None
	assert cbw.open_issue_other_leg([leg16, {**leg7, "number": True}], finding) is None
	assert cbw.open_issue_other_leg([leg16], {**finding, "job": ""}) is None
	assert cbw.open_issue_other_leg([leg16], {k: v for k, v in finding.items() if k != "job"}) is None
	assert cbw.open_issue_other_leg([leg16, leg5], finding) is None
	assert cbw.open_issue_other_leg([leg16, {"number": 3, "body": SYSTEM_PYTHON_MARKER + "\nbody"}], finding) is None
	assert cbw.open_issue_other_leg([leg16, leg7, unrelated, "x"], finding) == 11600
	assert cbw.open_issue_other_leg([unrelated], finding) is None
	# A labelled pull request with the marker never decides the leg.
	assert cbw.open_issue_other_leg([leg16, {**leg5, "pull_request": {}}], finding) == 11501
	assert cbw.open_issue_other_leg([{**leg16, "pull_request": {}}], finding) is None


# #12097: a workflow-size finding measured on a commit older than the last fix.
SIZE_SUBJECT = ".github/workflows/big.yml"


def _git_commit_at(root: Path, when: datetime) -> None:
	"""Make `root` a git repository whose HEAD has committer time `when`, isolated from the caller's git setup."""
	git_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
	stamp = when.strftime("%Y-%m-%dT%H:%M:%S+00:00")
	git_env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})
	base = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
	subprocess.run([*base, "init", "-q"], check=True, env=git_env, capture_output=True)
	subprocess.run([*base, "commit", "-q", "--allow-empty", "-m", "c"], check=True, env=git_env, capture_output=True)


def _size_closed(number: int, closed_at: datetime, **overrides: object) -> dict:
	return {"number": number, "state": "closed", "state_reason": "completed", "closed_at": closed_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
		"body": cbw.marker("workflow_size", SIZE_SUBJECT) + "\nbody", **overrides}


def _closed_listing_calls(env: dict[str, str]) -> list[dict]:
	calls = [json.loads(line) for line in Path(env["LOG"]).read_text().splitlines()]
	return [c for c in calls if "issues?state=closed" in c["args"][1]]


@pytest.mark.parametrize("commit_offset_minutes, cooldown_days, held_back", [
	(-60, None, True),
	(60, None, False),
	# Within the 15-minute grace: the commit may already contain the fix.
	(-5, None, False),
	(-60, "0", False),
])
def test_size_finding_waits_for_a_commit_newer_than_the_last_fix(tmp_path: Path, commit_offset_minutes: int, cooldown_days: str | None, held_back: bool) -> None:
	root = _tree(tmp_path, {"big.yml": 410_000}, CI)
	closed_at = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=1)
	_git_commit_at(root, closed_at + timedelta(minutes=commit_offset_minutes))
	env = _fake_gh(tmp_path, [], [], closed=[_size_closed(10409, closed_at)])
	if cooldown_days is not None:
		env["CI_BUDGET_REFILE_COOLDOWN_DAYS"] = cooldown_days
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert len(_created(env)) == (0 if held_back else 1), result.stdout
	assert (f"CI_BUDGET_ISSUE kind=workflow_size subject={SIZE_SUBJECT} action=stale_measurement closed_issue=10409" in result.stdout) is held_back
	if held_back:
		assert "run_id=9" in result.stdout
	if cooldown_days == "0":
		assert _closed_listing_calls(env) == []


def test_size_finding_with_unreadable_commit_time_opens_as_before(tmp_path: Path) -> None:
	root = _tree(tmp_path, {"big.yml": 410_000}, CI)
	closed_at = datetime.now(timezone.utc) - timedelta(days=1)
	env = _fake_gh(tmp_path, [], [], closed=[_size_closed(10409, closed_at)])
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert len(_created(env)) == 1, result.stdout
	assert "action=stale_measurement" not in result.stdout
	assert _closed_listing_calls(env) == []
	assert cbw._head_commit_time(tmp_path) is None


def test_closed_listing_is_read_once_for_size_and_duration_findings(tmp_path: Path) -> None:
	root = _tree(tmp_path, {"big.yml": 410_000}, CI)
	_git_commit_at(root, datetime.now(timezone.utc) - timedelta(hours=1))
	env = _fake_gh(tmp_path, [], [_job("tests-a", 16 * 60)], closed=[])
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert len(_closed_listing_calls(env)) == 1, result.stdout
	assert len(_created(env)) == 2, result.stdout


def test_closed_after_measurement_handles_workflow_size_findings() -> None:
	now = datetime(2026, 12, 2, 21, 0, tzinfo=timezone.utc)
	closed_at = datetime(2026, 12, 2, 19, 38, tzinfo=timezone.utc)
	finding = {"kind": "workflow_size", "subject": SIZE_SUBJECT, "value": 404_795, "limit": 480_000, "measured_at": "2026-12-02T18:00:00+00:00"}
	assert cbw.closed_after_measurement([_size_closed(10409, closed_at), None, "x"], finding, cooldown_days=7, now=now) == 10409
	assert cbw.closed_after_measurement([_size_closed(10409, closed_at)], {**finding, "subject": ".github/workflows/other.yml"}, cooldown_days=7, now=now) is None
	assert cbw.closed_after_measurement([_size_closed(10409, closed_at, state_reason="not_planned")], finding, cooldown_days=7, now=now) is None
	assert cbw.closed_after_measurement([_size_closed(10409, closed_at)], {**finding, "measured_at": "2026-12-02T19:30:00+00:00"}, cooldown_days=7, now=now) is None
	assert cbw.closed_after_measurement([_size_closed(10409, closed_at)], finding, cooldown_days=0, now=now) is None
	assert cbw.closed_after_measurement([_size_closed(10409, closed_at)], {**finding, "measured_at": None}, cooldown_days=7, now=now) is None
	# A job-duration finding still needs its job.
	duration = {**finding, "kind": "job_duration", "subject": "tests-a"}
	assert cbw.closed_after_measurement([_size_closed(10409, closed_at, body=cbw.marker("job_duration", "tests-a") + "\nbody")], duration, cooldown_days=7, now=now) is None


# #12036: when the HEAD commit time cannot be read (tmp_path is no git
# repository), a size finding is dated by this run's earliest job created_at.
def _run_job_created(created_at: datetime) -> dict:
	return {**_job("tests-a", 60), "created_at": created_at.strftime("%Y-%m-%dT%H:%M:%SZ")}


@pytest.mark.parametrize("run_offset_minutes, closed_overrides, held_back", [
	(-60, {}, True),
	(60, {}, False),
	# Within the 15-minute grace: the run may already carry the fix.
	(-5, {}, False),
	(-60, {"state_reason": "not_planned"}, False),
	(-60, {"body": cbw.marker("workflow_size", ".github/workflows/other.yml") + "\nbody"}, False),
])
def test_size_finding_waits_for_a_run_newer_than_the_last_fix(tmp_path: Path, run_offset_minutes: int, closed_overrides: dict, held_back: bool) -> None:
	root = _tree(tmp_path, {"big.yml": 410_000}, CI)
	closed_at = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=1)
	run_created = closed_at + timedelta(minutes=run_offset_minutes)
	# A job behind `needs:` is created later; the earliest job dates the run.
	jobs = [_run_job_created(run_created + timedelta(minutes=30)), _run_job_created(run_created)]
	env = _fake_gh(tmp_path, [], jobs, closed=[_size_closed(10409, closed_at, **closed_overrides)])
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert cbw._head_commit_time(tmp_path) is None
	assert len(_created(env)) == (0 if held_back else 1), result.stdout
	assert (f"CI_BUDGET_ISSUE kind=workflow_size subject={SIZE_SUBJECT} action=stale_measurement closed_issue=10409" in result.stdout) is held_back
	if held_back:
		assert f"measured_at={run_created.strftime('%Y-%m-%dT%H:%M:%SZ')} run_id=9" in result.stdout
	assert len(_closed_listing_calls(env)) == 1, result.stdout


def test_size_finding_is_filed_when_the_check_cannot_apply(tmp_path: Path) -> None:
	# Neither the commit time nor this run's jobs can be read: filed as before,
	# without reading the closed listing.
	root = _tree(tmp_path, {"big.yml": 410_000}, CI)
	closed_at = datetime.now(timezone.utc) - timedelta(days=1)
	env = _fake_gh(tmp_path, [], None, closed=[_size_closed(10409, closed_at)])
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert "could not read this run's jobs" in result.stdout
	assert len(_created(env)) == 1, result.stdout
	assert "action=stale_measurement" not in result.stdout
	assert _closed_listing_calls(env) == []


def test_closed_after_measurement_matches_a_size_finding_on_its_marker() -> None:
	now = datetime(2026, 12, 25, 21, 0, tzinfo=timezone.utc)
	closed_at = datetime(2026, 12, 25, 20, 9, 31, tzinfo=timezone.utc)
	jobs = [{"created_at": "2026-12-25T19:40:00Z"}, {"created_at": "2026-12-25T19:27:16Z"}, {"created_at": "bad"}, "x"]
	measured_at = cbw._earliest_job_created_at(jobs)
	assert measured_at == "2026-12-25T19:27:16Z"
	assert cbw._earliest_job_created_at(None) is None and cbw._earliest_job_created_at([]) is None
	finding = {"kind": "workflow_size", "subject": SIZE_SUBJECT, "value": 409_459, "limit": 480_000, "measured_at": measured_at}
	assert cbw.closed_after_measurement([_size_closed(11460, closed_at)], finding, cooldown_days=7, now=now) == 11460
	assert cbw.closed_after_measurement([_size_closed(11460, closed_at, body="x\n" + cbw.marker("workflow_size", SIZE_SUBJECT))], finding, cooldown_days=7, now=now) is None


# #12256: tests-system-python legs are rebalanced through the leg-load table,
# and a warning-level leg files only when it was over the line twice in a row.
SHARD_STEP = cbw.SYSTEM_PYTHON_SHARD_STEP


def _sp_leg(leg: int, shard_minutes: float, pinned_minutes: float, *, conclusion: str = "success", shard_skipped: bool = False) -> dict:
	job = _job_with_steps(f"tests-system-python ({leg})", _serial_steps([("Set up job", 0.5), (SHARD_STEP, shard_minutes), ("Pinned step", pinned_minutes)]), conclusion=conclusion)
	if shard_skipped:
		job["steps"][1]["conclusion"] = "skipped"
	return job


def _sp_tree(tmp_path: Path, *, with_table: bool = True) -> Path:
	root = _tree(tmp_path, {}, SYSTEM_PYTHON_CI)
	if with_table:
		(root / "tests").mkdir()
		(root / "tests" / "ci_system_python_leg_load.json").write_text((REPO_ROOT / "tests" / "ci_system_python_leg_load.json").read_text(encoding="utf-8"), encoding="utf-8")
	return root


def _paths(env: dict[str, str]) -> list[str]:
	return [json.loads(line)["args"][1] for line in Path(env["LOG"]).read_text().splitlines()]


def _ci_runs_reads(env: dict[str, str]) -> list[str]:
	return [path for path in _paths(env) if "actions/workflows/ci.yml/runs" in path]


def _earlier_jobs_reads(env: dict[str, str]) -> list[str]:
	return [path for path in _paths(env) if path.endswith("/jobs?per_page=100") and "/runs/" in path and "/runs/9/" not in path]


def test_one_slow_system_python_run_opens_nothing(tmp_path: Path) -> None:
	root = _sp_tree(tmp_path)
	env = _fake_gh(tmp_path, [], [_sp_leg(25, 15, 7.5)], closed=[],
		prev_runs=[{"id": 5, "event": "schedule"}], prev_jobs_by_run={5: [_sp_leg(25, 10, 4)]})
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert _created(env) == [], result.stdout
	assert "::warning::CI_BUDGET kind=job_duration subject=tests-system-python value=1380 limit=1800" in result.stdout
	assert 'CI_BUDGET_LEG_REPEAT job="tests-system-python (25)" action=held reason=single_run previous_run=5 previous_seconds=870' in result.stdout
	# Only scheduled runs are listed: they always run every leg (#12256).
	assert _ci_runs_reads(env) == ["repos/o/r/actions/workflows/ci.yml/runs?branch=main&event=schedule&status=completed&per_page=10"]
	assert len(_earlier_jobs_reads(env)) == 1


def test_same_leg_over_the_line_twice_opens_one_issue_with_the_table_row(tmp_path: Path) -> None:
	root = _sp_tree(tmp_path)
	env = _fake_gh(tmp_path, [], [_sp_leg(25, 15, 7.5)], closed=[],
		prev_runs=[{"id": 6, "event": "workflow_dispatch"}, {"id": 5, "event": "schedule"}],
		prev_jobs_by_run={5: [_sp_leg(25, 16, 7)], 6: [_sp_leg(25, 1, 1)]})
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	created = _created(env)
	assert len(created) == 1, result.stdout
	assert 'CI_BUDGET_LEG_REPEAT job="tests-system-python (25)" action=file reason=repeated previous_run=5 previous_seconds=1410' in result.stdout
	# A dispatch run on main (final CI) is never a candidate, so it is never read.
	assert _earlier_jobs_reads(env) == ["repos/o/r/actions/runs/5/jobs?per_page=100"]
	payload = json.loads(created[0]["stdin"])
	body = payload["body"]
	assert payload["title"] == "CI budget: CI job tests-system-python took 23m00s of its 30-minute timeout"
	assert body.startswith(SYSTEM_PYTHON_MARKER + "\n<!-- ai:ci-budget:job:v1 job=tests-system-python (25) -->\nOpened automatically by the `budget-watch` job")
	# The fixture tree copies the committed leg-load table, so read leg 25's
	# table value from it: a table-only refresh (#12432) must not break this test.
	committed_table = json.loads((REPO_ROOT / "tests" / "ci_system_python_leg_load.json").read_text(encoding="utf-8"))
	leg25_table_value = committed_table["pinned_seconds"][25]
	assert f"Measured row: leg 25: pinned 480s, shard 900s, job 1380s, table value {leg25_table_value}s." in body
	assert "`tests/ci_system_python_leg_load.json`" in body
	assert "Do not move steps between legs, do not edit `.github/workflows/ci.yml`" in body
	assert "The same leg took 23m30s in the previous full CI run on main (run 5)." in body
	assert "Move its slowest steps" not in body
	assert "Headroom in this run" not in body
	assert f"| {SHARD_STEP} | 15m00s |" in body
	# One leg of 32 measured: no whole table in the issue.
	assert "```json" not in body


def test_cut_off_system_python_leg_files_at_once(tmp_path: Path) -> None:
	root = _sp_tree(tmp_path)
	env = _fake_gh(tmp_path, [], [_sp_leg(25, 22, 7.5, conclusion="cancelled")], closed=[],
		prev_runs=[{"id": 5, "event": "schedule"}], prev_jobs_by_run={5: [_sp_leg(25, 10, 4)]})
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert len(_created(env)) == 1, result.stdout
	assert 'CI_BUDGET_LEG_REPEAT job="tests-system-python (25)" action=file reason=cut_off' in result.stdout
	assert _ci_runs_reads(env) == [] and _earlier_jobs_reads(env) == []


def test_failed_system_python_leg_near_its_limit_is_not_a_cut_off(tmp_path: Path) -> None:
	# A test failure near the limit is not a timeout: it goes through the two-run rule.
	root = _sp_tree(tmp_path)
	env = _fake_gh(tmp_path, [], [_sp_leg(25, 22, 7.5, conclusion="failure")], closed=[],
		prev_runs=[{"id": 5, "event": "schedule"}], prev_jobs_by_run={5: [_sp_leg(25, 10, 4)]})
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert _created(env) == [], result.stdout
	assert 'CI_BUDGET_LEG_REPEAT job="tests-system-python (25)" action=held reason=single_run previous_run=5' in result.stdout


@pytest.mark.parametrize("case, detail", [("list_failed", "list_failed"), ("jobs_failed", "jobs_failed"), ("empty", "no_full_run_in_window")])
def test_unreadable_previous_run_files_as_before(tmp_path: Path, case: str, detail: str) -> None:
	root = _sp_tree(tmp_path, with_table=False)
	prev_runs = {"list_failed": None, "jobs_failed": [{"id": 5, "event": "schedule"}], "empty": []}[case]
	env = _fake_gh(tmp_path, [], [_sp_leg(25, 15, 7.5)], closed=[], prev_runs=prev_runs)
	if case == "jobs_failed":
		# Run 5's jobs read must fail, not fall through to this run's jobs.
		gh = Path(env["PATH"].split(":", 1)[0]) / "gh"
		gh.write_text(gh.read_text().replace('path = args[1]\n', 'path = args[1]\nif "/runs/5/" in path:\n    sys.exit(1)\n', 1))
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert len(_created(env)) == 1, result.stdout
	assert f'CI_BUDGET_LEG_REPEAT job="tests-system-python (25)" action=file reason=previous_unreadable detail={detail}' in result.stdout
	assert "table value unavailable" in json.loads(_created(env)[0]["stdin"])["body"]


def test_delta_runs_are_passed_over_and_reads_stay_bounded(tmp_path: Path) -> None:
	delta = [_sp_leg(25, 0, 3, shard_skipped=True)]
	root = _sp_tree(tmp_path / "a")
	env = _fake_gh(tmp_path / "a", [], [_sp_leg(25, 15, 7.5)], closed=[],
		prev_runs=[{"id": 8, "event": "push"}, {"id": 7, "event": "push"}, {"id": 6, "event": "schedule"}, {"id": 12, "event": "schedule"}],
		prev_jobs_by_run={8: delta, 7: delta, 6: [_sp_leg(25, 16, 7)], 12: [_sp_leg(25, 16, 7)]})
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert "action=file reason=repeated previous_run=6 previous_seconds=1410" in result.stdout
	# Push runs (mostly delta runs on main) are never candidates, and run 12 is
	# not older than this run (9): one jobs read lands on the full run.
	assert _earlier_jobs_reads(env) == ["repos/o/r/actions/runs/6/jobs?per_page=100"]
	# Scheduled runs whose leg skipped its shard: files as before, never a fourth read.
	root_b = _sp_tree(tmp_path / "b")
	env_b = _fake_gh(tmp_path / "b", [], [_sp_leg(25, 15, 7.5)], closed=[],
		prev_runs=[{"id": run, "event": "schedule"} for run in (8, 7, 6, 5)], prev_jobs_by_run={8: delta, 7: delta, 6: delta, 5: [_sp_leg(25, 16, 7)]})
	result_b = _run(root_b, env_b)
	assert result_b.returncode == 0, result_b.stderr
	assert "action=file reason=previous_unreadable detail=no_full_run_in_window" in result_b.stdout
	assert len(_earlier_jobs_reads(env_b)) == cbw.SYSTEM_PYTHON_PREVIOUS_RUN_READS == 3


def test_two_system_python_legs_share_the_earlier_run_reads(tmp_path: Path) -> None:
	root = _sp_tree(tmp_path)
	env = _fake_gh(tmp_path, [], [_sp_leg(24, 15, 7.5), _sp_leg(25, 15, 7.5)], closed=[],
		prev_runs=[{"id": 5, "event": "schedule"}], prev_jobs_by_run={5: [_sp_leg(24, 10, 4), _sp_leg(25, 10, 4)]})
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert _created(env) == []
	assert result.stdout.count("action=held reason=single_run previous_run=5") == 2
	assert len(_ci_runs_reads(env)) == 1 and len(_earlier_jobs_reads(env)) == 1


def test_other_jobs_never_read_earlier_runs(tmp_path: Path) -> None:
	root = _tree(tmp_path, {}, CI)
	env = _fake_gh(tmp_path, [], [_job("orchestrate-poll (1)", 17 * 60)], closed=[], prev_runs=[{"id": 5, "event": "push"}], prev_jobs_by_run={5: []})
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert len(_created(env)) == 1
	assert "CI_BUDGET_LEG_REPEAT" not in result.stdout
	assert _ci_runs_reads(env) == [] and _earlier_jobs_reads(env) == []
	assert "Move its slowest steps" in json.loads(_created(env)[0]["stdin"])["body"]


def test_leg_load_report_prints_every_row_and_the_complete_table(tmp_path: Path, monkeypatch, capsys) -> None:
	root = _sp_tree(tmp_path)
	jobs = [_sp_leg(leg, 10, leg / 10) for leg in range(32)] + [_job("tests-a", 60)]
	summary = tmp_path / "summary.md"
	monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
	report = cbw.report_system_python_leg_load(jobs, root, "4242")
	out = capsys.readouterr().out.splitlines()
	rows = [line for line in out if line.startswith("CI_SYSTEM_PYTHON_LEG_LOAD leg=")]
	assert len(rows) == 32
	assert rows[3] == "CI_SYSTEM_PYTHON_LEG_LOAD leg=3 pinned_seconds=48 shard_seconds=600 job_seconds=648 conclusion=success"
	summary_line = "CI_SYSTEM_PYTHON_LEG_LOAD_TABLE outcome=complete missing=none not_green=none"
	table = json.loads(out[out.index(summary_line) + 1])
	assert table["schema"] == "ci_system_python_leg_load.v1"
	assert table["pinned_seconds"][3] == 48 and len(table["pinned_seconds"]) == 32
	assert table["shard_seconds_total"] == 32 * 600
	assert "4242" in table["source"]
	assert report is not None and report["table_json"] == json.dumps(table)
	# The printed table is one the shard script accepts.
	table_path = tmp_path / "copied.json"
	table_path.write_text(report["table_json"], encoding="utf-8")
	assert cbw._load_sibling_module("ci_system_python_shard").load_table(table_path, 32)[1] == "ok"
	text = summary.read_text(encoding="utf-8")
	assert "| 3 | 48s | 600s | 648s | success |" in text and "```json" in text


def test_leg_load_report_names_missing_and_not_green_legs(tmp_path: Path, capsys) -> None:
	root = _sp_tree(tmp_path)
	jobs = [_sp_leg(leg, 10, 1) for leg in range(32) if leg not in (4, 9)]
	jobs[0] = _sp_leg(0, 10, 1, conclusion="failure")
	jobs.append(_sp_leg(9, 0, 3, shard_skipped=True))
	report = cbw.report_system_python_leg_load(jobs, root, "1")
	out = capsys.readouterr().out
	assert "CI_SYSTEM_PYTHON_LEG_LOAD_TABLE outcome=incomplete missing=4,9 not_green=0" in out
	assert '"schema"' not in out
	assert report is not None and report["table_json"] is None
	assert cbw.report_system_python_leg_load([_job("tests-a", 60)], root)["rows"] == {}
	assert "CI_SYSTEM_PYTHON_LEG_LOAD_TABLE outcome=no_legs missing=0," in capsys.readouterr().out


def test_leg_load_report_comes_from_the_jobs_read_alone(tmp_path: Path) -> None:
	root = _sp_tree(tmp_path)
	env = _fake_gh(tmp_path, [], [_sp_leg(leg, 10, 1) for leg in range(32)], closed=[])
	result = _run(root, env)
	assert result.returncode == 0, result.stderr
	assert result.stdout.count("CI_SYSTEM_PYTHON_LEG_LOAD leg=") == 32
	assert "CI_SYSTEM_PYTHON_LEG_LOAD_TABLE outcome=complete" in result.stdout
	assert len([path for path in _paths(env) if "/jobs?per_page=100" in path]) == 1
	assert _ci_runs_reads(env) == []


def test_leg_load_report_fails_open(tmp_path: Path, monkeypatch, capsys) -> None:
	def boom(_jobs: object) -> dict:
		raise RuntimeError("bad")
	monkeypatch.setattr(cbw, "system_python_leg_loads", boom)
	assert cbw.report_system_python_leg_load([], tmp_path) is None
	assert "::notice::ci_budget_watch: could not report the tests-system-python leg load (bad)." in capsys.readouterr().out
