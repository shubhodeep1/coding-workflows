"""Release gate reuse of the cycle smoke gate (promote-cycle plan P3, issue #11518).

Covers scripts/release_gate_reuse_check.sh with a stubbed `gh`, the
test-and-mark-stable.yml job conditions that act on its output, and the
promote-main-to-stable.yml flag that asks for reuse.
"""

import json
import os
import re
import stat
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "release_gate_reuse_check.sh"
GATE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test-and-mark-stable.yml"
PROMOTE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "promote-main-to-stable.yml"

SHA = "a" * 40
OTHER_SHA = "b" * 40
REPO = "owner/repo"
RUN_ID = 4242
REQUIRED_JOBS = [
	"e2e-smoke-test",
	"validate-scripts",
	"workflow-log-analysis-test",
	"orphan-workflows-test",
	"orchestrate-decompose-test",
	"validate-standalone-test",
	"clarify-rejects-unsolvable-test",
	"e2e-alt-model-test",
	"validate",
]
TEST_JOBS = [
	"e2e-smoke-test",
	"validate-scripts",
	"workflow-log-analysis-test",
	"orphan-workflows-test",
	"orchestrate-decompose-test",
	"validate-standalone-test",
	"clarify-rejects-unsolvable-test",
	"e2e-alt-model-test",
]
REUSE_CONDITION = "needs.resolve-version.outputs.gate_reused != 'true'"

FAKE_GH = """#!/usr/bin/env bash
# Fake gh: records the endpoint, answers from fixture files or fails.
endpoint=""
for arg in "$@"; do
	case "$arg" in
		repos/*) endpoint="$arg" ;;
	esac
done
printf '%s\\n' "$endpoint" >> "${FAKE_GH_DIR}/calls.log"
case "$endpoint" in
	*/actions/workflows/*/runs\\?*) kind=runs ;;
	*/jobs\\?*) kind=jobs ;;
	*) kind=other ;;
esac
if [ -f "${FAKE_GH_DIR}/${kind}.fail" ]; then
	echo "HTTP 502" >&2
	exit 1
fi
if [ -f "${FAKE_GH_DIR}/${kind}.json" ]; then
	cat "${FAKE_GH_DIR}/${kind}.json"
	exit 0
fi
echo "unexpected endpoint ${endpoint}" >&2
exit 1
"""


def _iso(hours_ago: float) -> str:
	moment = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
	return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _run(run_id=RUN_ID, *, sha=SHA, repo=REPO, title="Test & Mark Stable Release [cycle:123]", hours_ago=2.0, updated_at=None):
	return {
		"id": run_id,
		"head_sha": sha,
		"display_title": title,
		"status": "completed",
		"conclusion": "success",
		"updated_at": updated_at if updated_at is not None else _iso(hours_ago),
		"html_url": f"https://github.com/{repo}/actions/runs/{run_id}",
		"repository": {"full_name": repo},
	}


# validate-scripts is a matrix job; the jobs API reports one job per leg
# (8 orchestrate-poll + 6 unit-tests legs since #12880; 5 + 6 from #11674).
MATRIX_LEGS = {"validate-scripts": tuple(f"orchestrate-poll, {i}" for i in range(8)) + tuple(f"unit-tests, {i}" for i in range(6))}


def _jobs(overrides=None, drop=()):
	overrides = overrides or {}
	jobs = []
	for name in REQUIRED_JOBS:
		if name in drop:
			continue
		legs = MATRIX_LEGS.get(name)
		names = [f"{name} ({leg})" for leg in legs] if legs else [name]
		for job_name in names:
			jobs.append({"name": job_name, "conclusion": overrides.get(job_name, overrides.get(name, "success"))})
	jobs.append({"name": "release", "conclusion": "skipped"})
	return {"total_count": len(jobs), "jobs": jobs}


class Harness:
	def __init__(self, tmp_path: Path):
		self.dir = tmp_path
		self.bin = tmp_path / "bin"
		self.bin.mkdir()
		gh = self.bin / "gh"
		gh.write_text(FAKE_GH, encoding="utf-8")
		gh.chmod(gh.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
		self.output = tmp_path / "github_output"
		self.summary = tmp_path / "step_summary"
		self.output.write_text("", encoding="utf-8")
		self.summary.write_text("", encoding="utf-8")

	def runs(self, runs):
		(self.dir / "runs.json").write_text(json.dumps({"total_count": len(runs), "workflow_runs": runs}), encoding="utf-8")

	def jobs(self, payload):
		(self.dir / "jobs.json").write_text(json.dumps(payload), encoding="utf-8")

	def fail(self, kind):
		(self.dir / f"{kind}.fail").write_text("", encoding="utf-8")

	def calls(self):
		log = self.dir / "calls.log"
		return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

	def outputs(self):
		result = {}
		for line in self.output.read_text(encoding="utf-8").splitlines():
			key, _, value = line.partition("=")
			result[key] = value
		return result

	def run(self, **env_overrides):
		env = {
			"PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}",
			"HOME": str(self.dir),
			"TMPDIR": str(self.dir),
			"PYTHONDONTWRITEBYTECODE": "1",
			"FAKE_GH_DIR": str(self.dir),
			"GITHUB_OUTPUT": str(self.output),
			"GITHUB_STEP_SUMMARY": str(self.summary),
			"GITHUB_REPOSITORY": REPO,
			"GITHUB_RUN_ID": "9999",
			"GITHUB_SHA": SHA,
			"GITHUB_SERVER_URL": "https://github.com",
			"GH_RETRY_MAX_ATTEMPTS": "1",
			"REUSE_CYCLE_GATE": "true",
			"GATE_ONLY": "false",
			"RELEASE_GATE_REUSE_SMOKE_ENABLED": "true",
		}
		for key, value in env_overrides.items():
			if value is None:
				env.pop(key, None)
			else:
				env[key] = value
		proc = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env=env, timeout=60, cwd=str(REPO_ROOT))
		lines = [line for line in proc.stdout.splitlines() if line.startswith("RELEASE_GATE_REUSE outcome=")]
		return proc, lines


@pytest.fixture
def harness(tmp_path):
	return Harness(tmp_path)


def _assert_outcome(proc, lines, harness, outcome, run="none"):
	assert proc.returncode == 0, proc.stderr
	assert len(lines) == 1, proc.stdout
	assert lines[0] == f"RELEASE_GATE_REUSE outcome={outcome} sha={SHA} run={run}" or (
		lines[0].startswith(f"RELEASE_GATE_REUSE outcome={outcome} ") and lines[0].endswith(f" run={run}")
	)
	outputs = harness.outputs()
	if outcome == "reused":
		assert outputs["gate_reused"] == "true"
		assert outputs["reused_run"] == str(run)
	else:
		assert outputs == {"gate_reused": "false"}
		assert f"outcome={outcome}" in harness.summary.read_text(encoding="utf-8")


# ── script outcomes ─────────────────────────────────────────────────────────


def test_script_is_executable_and_strict():
	text = SCRIPT.read_text(encoding="utf-8")
	assert text.splitlines()[1] == "set -euo pipefail"
	assert 'source "$(dirname "${BASH_SOURCE[0]}")/gh_helpers.sh"' in text
	assert os.access(SCRIPT, os.X_OK)


def test_reused_when_every_check_holds(harness):
	harness.runs([_run()])
	harness.jobs(_jobs())
	proc, lines = harness.run()
	_assert_outcome(proc, lines, harness, "reused", run=RUN_ID)
	assert lines[0] == f"RELEASE_GATE_REUSE outcome=reused sha={SHA} run={RUN_ID}"
	summary = harness.summary.read_text(encoding="utf-8")
	assert f"reused cycle smoke gate run {RUN_ID}" in summary
	assert f"https://github.com/{REPO}/actions/runs/{RUN_ID}" in summary
	calls = harness.calls()
	assert calls[0] == f"repos/{REPO}/actions/workflows/test-and-mark-stable.yml/runs?head_sha={SHA}&status=success&event=workflow_dispatch&per_page=20"
	assert calls[1] == f"repos/{REPO}/actions/runs/{RUN_ID}/jobs?filter=latest&per_page=100"
	assert len(calls) == 2


def test_reused_picks_newest_candidate_and_skips_own_run(harness):
	harness.runs([_run(1, hours_ago=10), _run(2, hours_ago=1), _run(9999, hours_ago=0.1)])
	harness.jobs(_jobs())
	proc, lines = harness.run()
	_assert_outcome(proc, lines, harness, "reused", run=2)


@pytest.mark.parametrize("value", ["false", "FALSE", "maybe"])
def test_disabled(harness, value):
	proc, lines = harness.run(RELEASE_GATE_REUSE_SMOKE_ENABLED=value)
	_assert_outcome(proc, lines, harness, "disabled")
	assert harness.calls() == []


@pytest.mark.parametrize("value", ["True", "TRUE"])
def test_switch_is_case_insensitive(harness, value):
	harness.runs([_run()])
	harness.jobs(_jobs())
	proc, lines = harness.run(RELEASE_GATE_REUSE_SMOKE_ENABLED=value)
	_assert_outcome(proc, lines, harness, "reused", run=RUN_ID)


def test_switch_defaults_on_when_unset(harness):
	harness.runs([_run()])
	harness.jobs(_jobs())
	proc, lines = harness.run(RELEASE_GATE_REUSE_SMOKE_ENABLED=None)
	_assert_outcome(proc, lines, harness, "reused", run=RUN_ID)


@pytest.mark.parametrize("env", [{"REUSE_CYCLE_GATE": "false"}, {"REUSE_CYCLE_GATE": None}, {"GATE_ONLY": "true"}])
def test_not_requested(harness, env):
	proc, lines = harness.run(**env)
	_assert_outcome(proc, lines, harness, "not_requested")
	assert harness.calls() == []


@pytest.mark.parametrize(
	"runs",
	[
		[],
		[_run(title="Test & Mark Stable Release [gate_only]")],
		[_run(title="Test & Mark Stable Release")],
		[_run(sha=OTHER_SHA)],
		[_run(repo="fork/repo")],
	],
	ids=["empty", "gate_only_title", "release_title", "other_sha", "other_repo"],
)
def test_no_match(harness, runs):
	harness.runs(runs)
	proc, lines = harness.run()
	_assert_outcome(proc, lines, harness, "no_match")
	assert len(harness.calls()) == 1


def test_no_match_for_invalid_sha_without_any_read(harness):
	proc, lines = harness.run(GITHUB_SHA="not-a-sha")
	assert proc.returncode == 0
	assert lines == ["RELEASE_GATE_REUSE outcome=no_match sha=invalid run=none"]
	assert harness.outputs() == {"gate_reused": "false"}
	assert harness.calls() == []


def test_too_old_with_default_limit(harness):
	harness.runs([_run(hours_ago=73)])
	proc, lines = harness.run(RELEASE_GATE_REUSE_MAX_AGE_HOURS=None)
	_assert_outcome(proc, lines, harness, "too_old", run=RUN_ID)
	assert len(harness.calls()) == 1


def test_custom_age_limit_is_honoured(harness):
	harness.runs([_run(hours_ago=5)])
	harness.jobs(_jobs())
	proc, lines = harness.run(RELEASE_GATE_REUSE_MAX_AGE_HOURS="4")
	_assert_outcome(proc, lines, harness, "too_old", run=RUN_ID)
	harness.output.write_text("", encoding="utf-8")
	proc, lines = harness.run(RELEASE_GATE_REUSE_MAX_AGE_HOURS="6")
	_assert_outcome(proc, lines, harness, "reused", run=RUN_ID)


def test_invalid_age_limit_falls_back_to_72(harness):
	harness.runs([_run(hours_ago=70)])
	harness.jobs(_jobs())
	proc, lines = harness.run(RELEASE_GATE_REUSE_MAX_AGE_HOURS="0")
	_assert_outcome(proc, lines, harness, "reused", run=RUN_ID)


@pytest.mark.parametrize(
	"payload",
	[
		_jobs({"validate": "failure"}),
		_jobs(drop=("e2e-alt-model-test",)),
		_jobs({"e2e-alt-model-test": "skipped"}),
		_jobs({"workflow-log-analysis-test": "failure"}),
		_jobs({"validate-scripts (unit-tests, 3)": "failure"}),
		_jobs(drop=("validate-scripts",)),
	],
	ids=["failure", "missing", "skipped", "continue_on_error_failure", "matrix_leg_failure", "matrix_missing"],
)
def test_jobs_not_green(harness, payload):
	harness.runs([_run()])
	harness.jobs(payload)
	proc, lines = harness.run()
	_assert_outcome(proc, lines, harness, "jobs_not_green", run=RUN_ID)


def test_read_failed_on_runs_read(harness):
	harness.fail("runs")
	proc, lines = harness.run()
	_assert_outcome(proc, lines, harness, "read_failed")


def test_read_failed_on_runs_payload_without_array(harness):
	(harness.dir / "runs.json").write_text(json.dumps({"message": "x"}), encoding="utf-8")
	proc, lines = harness.run()
	_assert_outcome(proc, lines, harness, "read_failed")


def test_read_failed_on_jobs_read(harness):
	harness.runs([_run()])
	harness.fail("jobs")
	proc, lines = harness.run()
	_assert_outcome(proc, lines, harness, "read_failed", run=RUN_ID)


def test_read_failed_on_bad_timestamp(harness):
	harness.runs([_run(updated_at="yesterday")])
	proc, lines = harness.run()
	_assert_outcome(proc, lines, harness, "read_failed", run=RUN_ID)


# ── test-and-mark-stable.yml structure ──────────────────────────────────────


def _gate():
	return yaml.safe_load(GATE_WORKFLOW.read_text(encoding="utf-8"))


def _on(doc):
	return doc.get("on", doc.get(True))


def test_reuse_input_declared():
	inputs = _on(_gate())["workflow_dispatch"]["inputs"]
	spec = inputs["reuse_cycle_gate"]
	assert spec["type"] == "boolean"
	assert spec["default"] is False
	assert spec["required"] is False
	# promote-main-to-stable.yml detects the input by this exact line shape.
	assert re.search(r"^      reuse_cycle_gate:[ \t]*$", GATE_WORKFLOW.read_text(encoding="utf-8"), re.M)


def test_resolve_version_job_runs_the_reuse_check():
	jobs = _gate()["jobs"]
	resolve = jobs["resolve-version"]
	assert resolve["needs"] == ["source"]
	assert resolve["outputs"]["gate_reused"] == "${{ steps.release_gate_reuse.outputs.gate_reused }}"
	assert resolve["outputs"]["reused_run"] == "${{ steps.release_gate_reuse.outputs.reused_run }}"
	steps = resolve["steps"]
	names = [step.get("name") for step in steps]
	check = next(step for step in steps if step.get("name") == "Check for a reusable cycle gate")
	assert check["id"] == "release_gate_reuse"
	assert check["continue-on-error"] is True
	assert check["if"] == "${{ !inputs.gate_only && inputs.reuse_cycle_gate }}"
	assert check["run"].strip() == "bash scripts/release_gate_reuse_check.sh"
	env = check["env"]
	assert env["REUSE_CYCLE_GATE"] == "${{ inputs.reuse_cycle_gate }}"
	assert env["RELEASE_GATE_REUSE_SMOKE_ENABLED"] == "${{ vars.RELEASE_GATE_REUSE_SMOKE_ENABLED || 'true' }}"
	assert env["RELEASE_GATE_REUSE_MAX_AGE_HOURS"] == "${{ vars.RELEASE_GATE_REUSE_MAX_AGE_HOURS || '72' }}"
	assert env["GATE_ONLY"] == "${{ inputs.gate_only }}"
	assert env["GITHUB_SHA"] == "${{ github.sha }}"
	assert env["GH_TOKEN"] == "${{ github.token }}"
	# The script runs from this job's checkout of the verified dispatched commit.
	checkout = steps[names.index("Checkout repository")]
	assert checkout["with"]["ref"] == "${{ github.sha }}"
	assert names.index("Checkout repository") < steps.index(check)
	# The source job (dispatch verification) must not check out code.
	source_steps = jobs["source"]["steps"]
	assert all("uses" not in step for step in source_steps)
	assert "gate_reused" not in jobs["source"]["outputs"]
	# The job timeout must leave room for the step timeout (fail closed, not failed).
	assert resolve["timeout-minutes"] > check["timeout-minutes"]


@pytest.mark.parametrize("job_id", TEST_JOBS)
def test_test_jobs_carry_the_reuse_condition(job_id):
	job = _gate()["jobs"][job_id]
	assert "resolve-version" in job["needs"]
	assert REUSE_CONDITION in " ".join(str(job["if"]).split())


def test_validate_accepts_skipped_scripts_only_under_reuse():
	condition = " ".join(_gate()["jobs"]["validate"]["if"].split())
	assert (
		"(needs.validate-scripts.result == 'success' || (needs.validate-scripts.result == 'skipped' && needs.resolve-version.outputs.gate_reused == 'true'))"
		in condition
	)
	assert condition.count("needs.validate-scripts.result == 'skipped'") == 1
	for job_id in ("e2e-smoke-test", "orphan-workflows-test", "orchestrate-decompose-test", "validate-standalone-test", "clarify-rejects-unsolvable-test", "e2e-alt-model-test"):
		assert f"(needs.{job_id}.result == 'success' || needs.{job_id}.result == 'skipped')" in condition


def test_release_job_condition_unchanged():
	release_if = " ".join(_gate()["jobs"]["release"]["if"].split())
	assert release_if == (
		"!cancelled() && !inputs.gate_only && needs.source.result == 'success' && "
		"needs.resolve-version.result == 'success' && needs.validate.result == 'success'"
	)


def test_notify_reports_a_reused_gate():
	notify = _gate()["jobs"]["notify"]
	assert "resolve-version" in notify["needs"]
	step = next(step for step in notify["steps"] if step.get("name") == "Send Telegram notification")
	assert step["env"]["GATE_REUSED"] == "${{ needs.resolve-version.outputs.gate_reused }}"
	assert step["env"]["GATE_REUSED_RUN"] == "${{ needs.resolve-version.outputs.reused_run }}"
	assert '[ "$SCRIPTS" = "skipped" ] && [ "${GATE_REUSED:-}" = "true" ]' in step["run"]
	assert '[ "$E2E" = "skipped" ] && [ "${GATE_REUSED:-}" = "true" ]' in step["run"]


# ── promote-main-to-stable.yml flag ─────────────────────────────────────────


def _dispatch_step():
	doc = yaml.safe_load(PROMOTE_WORKFLOW.read_text(encoding="utf-8"))
	return next(step for step in doc["jobs"]["promote"]["steps"] if step.get("name") == "Dispatch test-and-mark-stable on stable")


def test_promote_passes_flag_only_inside_target_sha_branch():
	step = _dispatch_step()
	assert step["env"]["TARGET_SHA_INPUT"] == "${{ inputs.target_sha }}"
	assert step["env"]["PROMOTED_SHA"] == "${{ steps.ff.outputs.sha }}"
	body = step["run"]
	assert body.count("-f reuse_cycle_gate=true") == 1
	branch_start = body.index('if [ -n "${TARGET_SHA_INPUT:-}" ]; then')
	assert branch_start < body.index("-f reuse_cycle_gate=true") < body.index("gh workflow run test-and-mark-stable.yml")
	assert '"${release_gate_reuse_args[@]}"' in body
	# The cycle job never dispatches the release gate.
	doc = yaml.safe_load(PROMOTE_WORKFLOW.read_text(encoding="utf-8"))
	assert "reuse_cycle_gate" not in json.dumps(doc["jobs"]["cycle"])


FAKE_PROMOTE_GH = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "${FAKE_DIR}/gh_args.log"
exit 0
"""

FAKE_GIT = """#!/usr/bin/env bash
if [ "$1" = "show" ] && [ -f "${FAKE_DIR}/stable_workflow.yml" ]; then
	# exec: pass on cat's exit status (SIGPIPE included), as real git show does.
	exec cat "${FAKE_DIR}/stable_workflow.yml"
fi
exit 128
"""


@pytest.mark.parametrize(
	("target_sha", "declared", "expect_flag"),
	[("", True, False), (SHA, True, True), (SHA, False, False)],
	ids=["manual", "poller_declared", "poller_pre_p3_stable"],
)
def test_promote_dispatch_behaviour(tmp_path, target_sha, declared, expect_flag):
	bindir = tmp_path / "bin"
	bindir.mkdir()
	for name, body in (("gh", FAKE_PROMOTE_GH), ("git", FAKE_GIT)):
		path = bindir / name
		path.write_text(body, encoding="utf-8")
		path.chmod(0o755)
	if declared:
		(tmp_path / "stable_workflow.yml").write_text(GATE_WORKFLOW.read_text(encoding="utf-8"), encoding="utf-8")
	else:
		(tmp_path / "stable_workflow.yml").write_text("on:\n  workflow_dispatch:\n    inputs:\n      dry_run:\n        type: boolean\n", encoding="utf-8")
	env = {
		"PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}",
		"FAKE_DIR": str(tmp_path),
		# The step greps a ~390 KB here-string; bash writes one that large to
		# a temp file, so give it a writable TMPDIR (as Harness.run does) in
		# containers whose /tmp is read-only.
		"TMPDIR": str(tmp_path),
		"HOME": str(tmp_path),
		"GITHUB_REPOSITORY": REPO,
		"RESOLVED_VERSION": "v1.2.0",
		"TEST_REPO_INPUT": "",
		"SKIP_E2E_INPUT": "false",
		"DRY_RUN_INPUT": "false",
		"PHASE_TIMEOUT_INPUT": "30",
		"REVIEW_TIMEOUT_INPUT": "60",
		"TARGET_SHA_INPUT": target_sha,
		"PROMOTED_SHA": SHA,
	}
	proc = subprocess.run(["bash", "-c", _dispatch_step()["run"]], capture_output=True, text=True, env=env, timeout=60)
	assert proc.returncode == 0, proc.stderr
	args = (tmp_path / "gh_args.log").read_text(encoding="utf-8")
	assert "workflow run test-and-mark-stable.yml" in args
	assert ("reuse_cycle_gate=true" in args) is expect_flag
