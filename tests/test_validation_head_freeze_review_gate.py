#!/usr/bin/env python3
"""The review gate leaves a validating project's final PR alone (issue #12620).

A review or conflict-resolve push to `orchestrator/project-<n>` while runtime
validation of that branch runs makes the poller discard the pass
(`VALIDATION_HEAD_BINDING ... outcome=moved`) and validate again, about 75
minutes each time (tele-funtoken-msg-scoring project 7234). The gate now ends
such a review run cleanly while tracking issue `<n>` carries `ai:validating`
and a validate run marked `[tracking:<n>]` is queued or running. Every
unreadable answer reviews as before. The cases run the whole gate step against
a fake `gh`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GATE_SCRIPT = ROOT / "scripts" / "review_autofix_step_evaluate_gate.sh"
REVIEW_WF = ROOT / ".github" / "workflows" / "review_autofix.yml"
POLL_WF = ROOT / ".github" / "workflows" / "orchestrate_poll.yml"
HEAD = "a" * 40
BASE = "b" * 40
TRACKING = 7234
INTEGRATION_REF = f"orchestrator/project-{TRACKING}"

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required")

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
fixture = json.load(open(os.environ["FAKE_GH_FIXTURE"]))
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as log:
	log.write(json.dumps(args) + "\n")
endpoint = next((arg for arg in args[1:] if arg.startswith("repos/") or arg == "user"), "")
jq = args[args.index("--jq") + 1] if "--jq" in args else None
def emit(value):
	if jq:
		print(subprocess.run(["jq", "-r", "-c", jq], input=json.dumps(value), text=True, capture_output=True, check=True).stdout, end="")
		sys.exit(0)
	print(json.dumps(value))
	sys.exit(0)
if endpoint == "user":
	emit({"login": "workflow-pat-user"})
if endpoint.endswith("/pulls/42"):
	emit(fixture["pr"])
if endpoint.endswith("/pulls/42/files"):
	emit([{"filename": "scripts/tool.sh", "status": "modified"}])
if endpoint.endswith("/issues/42/comments"):
	emit([])
if endpoint.endswith("/pulls/42/reviews"):
	emit([])
issue = "/issues/%s" % os.environ.get("FAKE_TRACKING", "")
if endpoint.endswith(issue):
	if fixture.get("issue_fail"):
		sys.exit(1)
	emit({"labels": [{"name": name} for name in fixture.get("labels", [])]})
for wf, runs in fixture.get("runs", {}).items():
	if endpoint.startswith("repos/o/r/actions/workflows/%s/runs" % wf):
		if runs is None:
			sys.exit(1)
		emit({"workflow_runs": runs})
sys.exit(2)
'''


def _ago(seconds: int) -> str:
	return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run(status: str = "in_progress", tracking: int = TRACKING, age: int = 600) -> dict:
	return {"id": 1, "status": status, "display_title": f"AI Validate [tracking:{tracking}]", "created_at": _ago(age)}


def _fixture(head_ref: str = INTEGRATION_REF, *, labels: list[str] | None = None, runs: dict | None = None,
		pr: dict | None = None, **extra: object) -> dict:
	pull = {
		"state": "open", "merged": False,
		"head": {"ref": head_ref, "sha": HEAD, "repo": {"full_name": "o/r"}},
		"base": {"ref": "main", "sha": BASE},
		"updated_at": "2026-12-30T07:25:00Z", "labels": [],
		"additions": 300, "deletions": 20, "changed_files": 1,
		"mergeable": True, "mergeable_state": "clean",
		"title": "Final merge for project 7234", "body": "",
		"user": {"login": "workflow-pat-user"},
	}
	pull.update(pr or {})
	fixture: dict = {
		"pr": pull,
		"labels": ["ai:orchestrator-tracking", "ai:validating"] if labels is None else labels,
		"runs": {"ai-validate.yml": [_run()], "internal-validate.yml": None} if runs is None else runs,
	}
	fixture.update(extra)
	return fixture


def _run_gate(tmp_path: Path, fixture: dict, **env_overrides: str) -> tuple[subprocess.CompletedProcess, dict[str, str], list[list[str]]]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text(FAKE_GH, encoding="utf-8")
	gh.chmod(0o755)
	fixture_file = tmp_path / "fixture.json"
	fixture_file.write_text(json.dumps(fixture), encoding="utf-8")
	log = tmp_path / "calls.log"
	log.write_text("", encoding="utf-8")
	output_file = tmp_path / "output.txt"
	output_file.write_text("", encoding="utf-8")
	work = tmp_path / "work"
	work.mkdir(exist_ok=True)
	env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_GH_FIXTURE=str(fixture_file), FAKE_GH_LOG=str(log),
		FAKE_TRACKING=str(TRACKING),
		GITHUB_OUTPUT=str(output_file), GITHUB_ENV=str(tmp_path / "github_env"), RUNNER_TEMP=str(tmp_path), REPOSITORY="o/r",
		PR_NUMBER="42", PR_IS_DRAFT="false", PR_SKIP_AI="false", PR_TITLE=str(fixture["pr"]["title"]), PR_BODY="",
		EVENT_NAME="workflow_dispatch", EVENT_ACTION="", FINGERPRINT_CAP_SUPPORT_VERIFIED="false", DEFAULT_BRANCH="main",
		PYTHONDONTWRITEBYTECODE="1")
	for key in ("VALIDATION_HEAD_FREEZE_ENABLED", "VALIDATE_WORKFLOW_NAME", "ORCH_INTEGRATION_BRANCH_PATTERN",
			"FORCE_RB_JUDGE", "POST_SYNC_TEST_REPAIR", "GH_API_RETRY_HELPERS", "HEAD_GATE_HELPER_VERIFIED",
			"RETARGET_HELPER_VERIFIED", "AUTOFIX_SKIP_DOC_ONLY", "AUTOFIX_SKIP_CLEAN_SAME_HEAD"):
		env.pop(key, None)
	env.update(env_overrides)
	result = subprocess.run(["bash", str(GATE_SCRIPT)], env=env, cwd=work, capture_output=True, text=True, check=False)
	outputs = dict(line.split("=", 1) for line in output_file.read_text(encoding="utf-8").splitlines() if "=" in line)
	calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
	return result, outputs, calls


def _freeze_lines(result: subprocess.CompletedProcess) -> list[str]:
	return [ln for ln in result.stdout.splitlines() if ln.startswith("VALIDATION_HEAD_FREEZE ")]


def _reviewed(result: subprocess.CompletedProcess, outputs: dict[str, str], reason: str | None) -> None:
	assert result.returncode == 0, result.stderr
	assert outputs.get("skip_reason", "") != "validation_head_freeze", result.stdout
	if reason is None:
		assert _freeze_lines(result) == [], result.stdout
	else:
		assert _freeze_lines(result) == [
			f"VALIDATION_HEAD_FREEZE side=review tracking={TRACKING} outcome=proceed reason={reason}"
		], result.stdout


def _write_calls(calls: list[list[str]]) -> list[list[str]]:
	return [call for call in calls if any(arg in ("POST", "PATCH", "PUT", "DELETE") for arg in call)]


def test_live_validate_run_skips_the_review_cleanly(tmp_path: Path) -> None:
	result, outputs, calls = _run_gate(tmp_path, _fixture())
	assert result.returncode == 0, result.stderr
	assert outputs["should_run"] == "false"
	assert outputs["skip_reason"] == "validation_head_freeze"
	assert outputs["deterministic_skip"] == "false"
	assert _freeze_lines(result) == [
		f"VALIDATION_HEAD_FREEZE side=review tracking={TRACKING} outcome=hold reason=validation_running"
	]
	assert f"AUTOFIX_GATE_SKIP reason=validation_head_freeze pr=42 head_sha={HEAD}" in result.stdout
	# No comment, label or status: the PR keeps the review state it had.
	assert _write_calls(calls) == []
	# The primary listing answered, so the fallback listing is not read.
	assert not any("internal-validate.yml" in arg for call in calls for arg in call)


def test_queued_run_on_the_internal_workflow_also_holds(tmp_path: Path) -> None:
	runs = {"ai-validate.yml": None, "internal-validate.yml": [_run(status="queued")]}
	result, outputs, _ = _run_gate(tmp_path, _fixture(runs=runs))
	assert outputs["skip_reason"] == "validation_head_freeze", result.stdout


def test_label_present_but_no_live_run_reviews(tmp_path: Path) -> None:
	runs = {
		"ai-validate.yml": [_run(status="completed"), _run(tracking=72345), _run(tracking=723), _run(age=30000)],
		"internal-validate.yml": None,
	}
	result, outputs, _ = _run_gate(tmp_path, _fixture(runs=runs))
	_reviewed(result, outputs, "no_live_run")


def test_label_absent_reviews(tmp_path: Path) -> None:
	result, outputs, calls = _run_gate(tmp_path, _fixture(labels=["ai:orchestrator-tracking"]))
	_reviewed(result, outputs, "not_validating")
	assert not any("/actions/workflows/" in arg for call in calls for arg in call)


def test_other_heads_review_without_extra_calls(tmp_path: Path) -> None:
	for label, ref, pr in (
		("feature", "ai/issue-7235", None),
		("no_number", "orchestrator/project-", None),
		("fork", INTEGRATION_REF, {"head": {"ref": INTEGRATION_REF, "sha": HEAD, "repo": {"full_name": "mallory/r"}}}),
	):
		case = tmp_path / label
		case.mkdir()
		result, outputs, calls = _run_gate(case, _fixture(ref, pr=pr))
		assert result.returncode == 0, result.stderr
		assert _freeze_lines(result) == [], (label, result.stdout)
		assert outputs.get("skip_reason", "") != "validation_head_freeze"
		assert not any(arg.endswith(f"/issues/{TRACKING}") for call in calls for arg in call), label


def test_label_read_failure_reviews(tmp_path: Path) -> None:
	result, outputs, _ = _run_gate(tmp_path, _fixture(issue_fail=True))
	_reviewed(result, outputs, "labels_unreadable")


def test_run_listing_failures_review(tmp_path: Path) -> None:
	runs = {"ai-validate.yml": None, "internal-validate.yml": None}
	result, outputs, _ = _run_gate(tmp_path, _fixture(runs=runs))
	_reviewed(result, outputs, "runs_unreadable")


def test_switch_false_reviews(tmp_path: Path) -> None:
	result, outputs, calls = _run_gate(tmp_path, _fixture(), VALIDATION_HEAD_FREEZE_ENABLED="false")
	_reviewed(result, outputs, "disabled")
	assert not any(arg.endswith(f"/issues/{TRACKING}") for call in calls for arg in call)


def test_repair_and_rb_judge_runs_are_never_frozen(tmp_path: Path) -> None:
	# The poller dispatches these once per head, often in the tick that starts
	# validation, so skipping them would lose them.
	for env_key, reason in (("POST_SYNC_TEST_REPAIR", "post_sync_test_repair"), ("FORCE_RB_JUDGE", "force_rb_judge")):
		case = tmp_path / reason
		case.mkdir()
		result, outputs, calls = _run_gate(case, _fixture(), **{env_key: "true"})
		assert outputs.get("skip_reason", "") != "validation_head_freeze", result.stdout
		assert _freeze_lines(result) == [
			f"VALIDATION_HEAD_FREEZE side=review tracking={TRACKING} outcome=proceed reason={reason}"
		], result.stdout
		assert not any(arg.endswith(f"/issues/{TRACKING}") for call in calls for arg in call)


def test_custom_validate_workflow_name_is_read(tmp_path: Path) -> None:
	runs = {"validate.yml": [_run()], "internal-validate.yml": None}
	result, outputs, _ = _run_gate(tmp_path, _fixture(runs=runs), VALIDATE_WORKFLOW_NAME="validate.yml")
	assert outputs["skip_reason"] == "validation_head_freeze", result.stdout
	# An unsafe name falls back to the default workflow.
	case = tmp_path / "unsafe"
	case.mkdir()
	result, outputs, calls = _run_gate(case, _fixture(), VALIDATE_WORKFLOW_NAME="../x.yml")
	assert outputs["skip_reason"] == "validation_head_freeze", result.stdout
	assert not any("../x.yml" in arg for call in calls for arg in call)


def test_workflows_pass_the_switch() -> None:
	review = REVIEW_WF.read_text(encoding="utf-8")
	step = review[review.index("      - name: Evaluate review gate\n"):]
	step = step[:step.index("\n      - name:", 1)]
	assert "VALIDATION_HEAD_FREEZE_ENABLED: ${{ vars.VALIDATION_HEAD_FREEZE_ENABLED || 'true' }}" in step
	assert "VALIDATE_WORKFLOW_NAME: ${{ vars.VALIDATE_WORKFLOW_NAME || 'ai-validate.yml' }}" in step
	poll = POLL_WF.read_text(encoding="utf-8")
	step = poll[poll.index("      - name: Process each tracking issue\n"):]
	step = step[:step.index("\n      - name:", 1)]
	assert "VALIDATION_HEAD_FREEZE_ENABLED: ${{ vars.VALIDATION_HEAD_FREEZE_ENABLED || 'true' }}" in step
	# Both scripts default the switch themselves (the gate runs from the pinned support SHA).
	gate = GATE_SCRIPT.read_text(encoding="utf-8")
	assert re.search(r'"\$\{VALIDATION_HEAD_FREEZE_ENABLED:-true\}" = "false"', gate)
