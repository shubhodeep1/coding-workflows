#!/usr/bin/env python3
"""Contract tests for the red-base plan auto-approval hold (Refs #9421, Phase 2).

scripts/plan_base_ci_gate.sh is sourced by plan.yml's "Auto-approve clear
plan" step right before the `/approved [auto-approved-by-plan]` post. While
the default branch's newest decisive push CI run failed and a trusted open
ai:workflow-heal issue tracks that workflow, the approval is held
(`auto_approve_hold_reason=base_ci_red`). Every read fails open.
"""

from __future__ import annotations

import datetime
import functools
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent
PLAN_WF = REPO_ROOT / ".github" / "workflows" / "plan.yml"
HELPER = REPO_ROOT / "scripts" / "plan_base_ci_gate.sh"
GUARD_SCRIPT = REPO_ROOT / "scripts" / "files_touched_scope_guard.py"
HEAL_SCRIPT = REPO_ROOT / "scripts" / "workflow_failure_heal.py"
PARTIAL_DELIVERY_SCRIPT = REPO_ROOT / "scripts" / "partial_delivery.py"
ORDINARY_PLAN = "Implementation Plan\n\n### 1. Files likely to change\n- `src/app.py`\n- `README.md`\n"
APPROVAL_POST = ("api repos/owner/repo/issues/123/comments -f body=/approved [auto-approved-by-plan]"
	"\n\nAuto approval was posted because AUTO_IMPLEMENT_ON_CLEAR_PLAN is enabled.")
HOLD_MARKER = "<!-- ai:red-base-approval-hold:v1 heal=777 -->"
ISSUE = {"state": "open", "number": 123, "user": {"type": "User", "login": "maintainer"},
	"author_association": "OWNER", "body": "Do the thing.", "labels": [{"name": "ai:awaiting-approval"}]}

GH_STUB = (
	'gh_retry() { "$@"; }\n'
	'_safe_gh_jq() { gh api "$@"; }\n'
	'gh() {\n'
	'  if [ "$2" = "graphql" ]; then printf "api graphql\\n" >> "${CALL_LOG}"; else printf "%s\\n" "$*" >> "${CALL_LOG}"; fi\n'
	'  case "$2" in\n'
	'    graphql)\n'
	'      [ "${GRAPHQL_FAIL:-false}" = "false" ] || return 1\n'
	'      printf "%s" "${GRAPHQL_RESPONSE:-}" ;;\n'
	'    repos/owner/repo/issues/123)\n'
	'      printf "%s" "${ISSUE_RESPONSE}" ;;\n'
	'    repos/owner/repo/actions/workflows/*)\n'
	'      [ "${RUNS_FAIL:-false}" = "false" ] || return 1\n'
	'      printf "%s" "${RUNS_RESPONSE}" ;;\n'
	'    repos/owner/repo/pulls*|repos/shubhodeep1/coding-workflows/pulls*)\n'
	'      [ "${PULLS_FAIL:-false}" = "false" ] || return 1\n'
	'      printf "%s" "${PULLS_RESPONSE:-}" ;;\n'
	'    user)\n'
	'      printf "pipeline-bot\\n" ;;\n'
	'    --paginate)\n'
	'      printf "%s" "${COMMENTS_RESPONSE:-[]}" ;;\n'
	'    -X)\n'
	'      if [ "$3" = "GET" ] && [[ "$*" == *"labels=ai:implementing"* ]]; then\n'
	'        [ "${IMPLEMENTING_FAIL:-false}" = "false" ] || return 1\n'
	'        printf "%s" "${IMPLEMENTING_RESPONSE:-[]}"\n'
	'      elif [ "$3" = "GET" ] && [ "$4" = "repos/owner/repo/issues" ]; then\n'
	'        [ "${HEAL_FAIL:-false}" = "false" ] || return 1\n'
	'        printf "%s" "${HEAL_RESPONSE:-[]}"\n'
	'      else\n'
	'        printf "%s\\n<<END>>\\n" "$*" >> "${POST_LOG}"\n'
	'      fi ;;\n'
	'    *)\n'
	'      printf "%s\\n<<END>>\\n" "$*" >> "${POST_LOG}" ;;\n'
	'  esac\n'
	'}\n'
	'sleep() { :; }\n'
)


def _workflow_text() -> str:
	return PLAN_WF.read_text(encoding="utf-8")


@functools.lru_cache(maxsize=1)
def _workflow_parsed() -> dict:
	# plan.yml is ~247 KB; parse it once per module (no caller mutates the steps).
	return yaml.safe_load(_workflow_text())


def _step(name: str) -> dict:
	workflow = _workflow_parsed()
	return next(step for step in workflow["jobs"]["plan"]["steps"] if step.get("name") == name)


def _heal_body(workflow: str = ".github/workflows/ci.yml", branch: str = "main", repo: str = "owner/repo") -> str:
	return "\n".join([
		"Workflow failure heal",
		"",
		"<!-- workflow-failure-heal:fp=abc -->",
		f"<!-- workflow-failure-heal:source={repo}#run -->",
		f"<!-- workflow-failure-heal:workflow={workflow} -->",
		"",
		"",
		f"- **Target branch:** `{branch}`",
		"",
	])


def _heal_issue(number: int = 777, *, association: str = "OWNER", **kwargs) -> dict:
	return {"number": number, "author_association": association, "body": _heal_body(**kwargs),
		"labels": [{"name": "ai:workflow-heal"}]}


def _runs(*runs: tuple[int, str, str]) -> dict:
	return {"workflow_runs": [{"id": run_id, "conclusion": conclusion, "created_at": created}
		for run_id, conclusion, created in runs]}


RED_RUNS = _runs((9001, "success", "2026-11-17T01:00:00Z"), (9002, "failure", "2026-11-18T01:00:00Z"))
GREEN_RUNS = _runs((9001, "failure", "2026-11-17T01:00:00Z"), (9002, "success", "2026-11-18T01:00:00Z"))


def _run_step(*, runs: dict | None = None, runs_fail: bool = False, heal: list | None = None,
	heal_fail: bool = False, comments: list | None = None, issue: dict | None = None,
	copy_helper: bool = True, symlink_helper: bool = False, staged: bool = True,
	extra_env: dict | None = None, support_dir_helper: str | None = None, verify: str = "exact") -> dict:
	"""Run the shipped auto_approve step against a fake gh.

	support_dir_helper (#11294): None leaves SUPPORT_SCRIPTS_DIR unset (legacy
	path); "copy", "symlink", "broken" or "none" builds a support bundle
	directory (the unified path) with the helper in that state and
	SUPPORT_SCRIPTS_VERIFY=<verify>.
	"""
	with tempfile.TemporaryDirectory() as workdir:
		tmp = Path(workdir)
		scripts = tmp / "scripts"
		scripts.mkdir()
		shutil.copy(GUARD_SCRIPT, scripts / "files_touched_scope_guard.py")
		shutil.copy(HEAL_SCRIPT, scripts / "workflow_failure_heal.py")
		shutil.copy(PARTIAL_DELIVERY_SCRIPT, scripts / "partial_delivery.py")
		if symlink_helper:
			(scripts / "plan_base_ci_gate.sh").symlink_to(HELPER)
		elif copy_helper:
			shutil.copy(HELPER, scripts / "plan_base_ci_gate.sh")
		(scripts / "gh_helpers.sh").write_text(GH_STUB, encoding="utf-8")
		support_env: dict = {}
		if support_dir_helper is not None:
			support = tmp / "support"
			support.mkdir()
			for name in ("files_touched_scope_guard.py", "workflow_failure_heal.py", "partial_delivery.py", "gh_helpers.sh"):
				shutil.copy(scripts / name, support / name)
			support_helper = support / "plan_base_ci_gate.sh"
			if support_dir_helper == "copy":
				shutil.copy(HELPER, support_helper)
			elif support_dir_helper == "symlink":
				support_helper.symlink_to(HELPER)
			elif support_dir_helper == "broken":
				support_helper.write_text("return 1\n", encoding="utf-8")
			support_env = {"SUPPORT_SCRIPTS_DIR": str(support), "SUPPORT_SCRIPTS_VERIFY": verify}
		plan_file = tmp / "codex_output.txt"
		plan_file.write_text(ORDINARY_PLAN, encoding="utf-8")
		output = tmp / "output"
		summary = tmp / "summary"
		post_log = tmp / "posts"
		call_log = tmp / "calls"
		env = os.environ.copy()
		for name in ("BASH_ENV", "ENV", "AUTOMATION_PATH_PLAN_AUTO_APPROVAL_ENABLED", "ALLOW_WORKFLOW_EDITS",
			"HEAL_PLAN_GRANT_BODY_EDIT_FIX_ENABLED", "HEAL_ROUTE", "PLAN_COMMENT_ID", "RED_BASE_APPROVAL_HOLD_ENABLED",
			"RED_BASE_HOLD_WORKFLOWS", "ENFORCE_FILES_TOUCHED", "ALLOW_OUT_OF_SCOPE_FILES",
			"PIPELINE_WIP_CAP", "PIPELINE_WIP_CAP_EXEMPT_LABELS",
			"PLAN_FILES_TOUCHED_GATE_ENABLED", "PLAN_BASE_CI_GATE_STAGED", "PLAN_RED_BASE_BRANCH",
			"SUPPORT_SCRIPTS_DIR", "SUPPORT_SCRIPTS_VERIFY", "GRAPHQL_RESPONSE", "GRAPHQL_FAIL"):
			env.pop(name, None)
		if staged:
			env["PLAN_BASE_CI_GATE_STAGED"] = "true"
		env.update(support_env)
		env.update({
			"GITHUB_OUTPUT": str(output),
			"GITHUB_STEP_SUMMARY": str(summary),
			"PLAN_STEP_REPO": "owner/repo",
			"PLAN_DEFAULT_BRANCH": "main",
			"ISSUE_NUMBER": "123",
			"ISSUE_RESPONSE": json.dumps(issue or ISSUE),
			"RUNS_RESPONSE": json.dumps(runs if runs is not None else GREEN_RUNS),
			"RUNS_FAIL": str(runs_fail).lower(),
			"HEAL_RESPONSE": json.dumps(heal if heal is not None else []),
			"HEAL_FAIL": str(heal_fail).lower(),
			"COMMENTS_RESPONSE": json.dumps(comments or []),
			"POST_LOG": str(post_log),
			"CALL_LOG": str(call_log),
			"AUTO_IMPLEMENT_ON_CLEAR_PLAN": "true",
			"CODEX_OUTPUT_FILE": str(plan_file),
			"RUNNER_TEMP": str(tmp),
			"HEAL_COUNTERFACTUAL_GATE_ENABLED": "false",
		})
		env.update(support_env)
		if extra_env:
			env.update(extra_env)
		result = subprocess.run(["bash", "-c", _step("Auto-approve clear plan")["run"]], cwd=tmp, env=env,
			text=True, capture_output=True, check=True)
		posts = [entry for entry in (post_log.read_text(encoding="utf-8") if post_log.exists() else "").split("\n<<END>>\n")
			if entry.strip()]
		return {
			"stdout": result.stdout,
			"stderr": result.stderr,
			"output": output.read_text(encoding="utf-8"),
			"summary": summary.read_text(encoding="utf-8") if summary.exists() else "",
			"posts": posts,
			"approvals": [entry for entry in posts if "/approved [auto-approved-by-plan]" in entry],
			"calls": call_log.read_text(encoding="utf-8").splitlines() if call_log.exists() else [],
		}


def _runs_calls(result: dict) -> list[str]:
	return [call for call in result["calls"] if "/actions/workflows/" in call]


def _heal_calls(result: dict) -> list[str]:
	return [call for call in result["calls"] if "labels=ai:workflow-heal" in call]


# --- step-level behaviour --------------------------------------------------


def test_red_base_holds_the_approval() -> None:
	result = _run_step(runs=RED_RUNS, heal=[_heal_issue()])
	assert result["approvals"] == [], result
	assert "auto_approved=true" not in result["output"]
	assert "auto_approved=false" in result["output"]
	assert "auto_approve_hold_reason=base_ci_red" in result["output"]
	assert ("AI_PHASE_GATE_V1 phase=plan gate=auto_approve reason=base_ci_red outcome=defer issue=123"
		in result["stdout"])
	assert ("RED_BASE_APPROVAL_HOLD outcome=held issue=123 heal=777 workflow=.github/workflows/ci.yml run=9002 "
		"status=red reason=base_ci_red") in result["stdout"]
	assert len(result["posts"]) == 1
	assert result["posts"][0].rstrip().endswith(HOLD_MARKER)
	assert "**Automatic approval held: CI on `main` is red.**" in result["posts"][0]
	assert "/approved" in result["posts"][0] and "[auto-approved-by-plan]" not in result["posts"][0]
	assert "without re-checking base CI" not in result["posts"][0]
	assert "### Automatic plan approval held (base CI red)" in result["summary"]
	runs_calls = _runs_calls(result)
	assert runs_calls == ["api repos/owner/repo/actions/workflows/ci.yml/runs?branch=main&event=push&status=completed&per_page=30"]
	assert len(_heal_calls(result)) == 1


def test_existing_hold_comment_newer_than_plan_is_not_reposted() -> None:
	comments = [
		{"id": 1, "created_at": "2026-11-18T01:00:00Z", "author_association": "OWNER", "user": {"login": "maintainer"},
			"body": "Implementation Plan\n\nstuff"},
		{"id": 2, "created_at": "2026-11-18T02:00:00Z", "author_association": "OWNER", "user": {"login": "maintainer"},
			"body": "held\n\n" + HOLD_MARKER},
	]
	result = _run_step(runs=RED_RUNS, heal=[_heal_issue()], comments=comments)
	assert result["posts"] == [], result
	assert "reason=base_ci_red outcome=defer issue=123" in result["stdout"]
	assert "auto_approve_hold_reason=base_ci_red" in result["output"]


def test_hold_comment_older_than_plan_or_untrusted_is_posted_again() -> None:
	older = [
		{"id": 1, "created_at": "2026-11-18T01:00:00Z", "author_association": "OWNER", "user": {"login": "maintainer"},
			"body": "held\n\n" + HOLD_MARKER},
		{"id": 2, "created_at": "2026-11-18T02:00:00Z", "author_association": "OWNER", "user": {"login": "maintainer"},
			"body": "Implementation Plan\n\nstuff"},
	]
	untrusted = [{"id": 3, "created_at": "2026-11-18T03:00:00Z", "author_association": "NONE",
		"user": {"login": "stranger"}, "body": HOLD_MARKER}]
	for comments in (older, untrusted):
		result = _run_step(runs=RED_RUNS, heal=[_heal_issue()], comments=comments)
		assert len(result["posts"]) == 1 and HOLD_MARKER in result["posts"][0], result
		assert result["approvals"] == []


def test_green_base_approves_unchanged_without_heal_read() -> None:
	result = _run_step(runs=GREEN_RUNS, heal=[_heal_issue()])
	assert result["approvals"] == [APPROVAL_POST]
	assert result["posts"] == [APPROVAL_POST]
	assert "auto_approved=true" in result["output"]
	assert "base_ci_red" not in result["output"]
	assert "RED_BASE_APPROVAL_HOLD outcome=pass issue=123 heal=none workflow=none run=none status=green reason=base_green" in result["stdout"]
	assert _heal_calls(result) == []


def test_newest_cancelled_run_does_not_hide_a_red_base() -> None:
	runs = _runs((9002, "failure", "2026-11-18T01:00:00Z"), (9003, "cancelled", "2026-11-18T02:00:00Z"))
	result = _run_step(runs=runs, heal=[_heal_issue()])
	assert result["approvals"] == []
	assert "run=9002 status=red reason=base_ci_red" in result["stdout"]


def test_failure_behind_ten_cancelled_runs_still_holds() -> None:
	cancelled = [(9100 + i, "cancelled", f"2026-11-18T{2 + i:02d}:00:00Z") for i in range(10)]
	runs = _runs((9002, "failure", "2026-11-18T01:00:00Z"), *cancelled)
	result = _run_step(runs=runs, heal=[_heal_issue()])
	assert result["approvals"] == []
	assert "run=9002 status=red reason=base_ci_red" in result["stdout"]
	# The stub ignores per_page, so pin the page size that keeps 11 rows visible.
	assert _runs_calls(result)[0].endswith("per_page=30")


def test_untracked_failure_approves() -> None:
	for heal in ([_heal_issue(association="NONE")], [_heal_issue(branch="develop")],
		[_heal_issue(workflow=".github/workflows/other.yml")], [_heal_issue(repo="evil/repo")], []):
		result = _run_step(runs=RED_RUNS, heal=heal)
		assert result["approvals"] == [APPROVAL_POST], (heal, result)
		assert "status=pending reason=failure_untracked" in result["stdout"]


def test_heal_pull_request_is_ignored() -> None:
	heal = _heal_issue()
	heal["pull_request"] = {"url": "x"}
	result = _run_step(runs=RED_RUNS, heal=[heal])
	assert result["approvals"] == [APPROVAL_POST]


def test_heal_issue_is_exempt() -> None:
	# Issue #11780: keep ai:awaiting-approval (the auto-approve step defers without it).
	issue = dict(ISSUE, labels=[{"name": "ai:workflow-heal"}, {"name": "ai:awaiting-approval"}])
	result = _run_step(runs=RED_RUNS, heal=[_heal_issue()], issue=issue,
		extra_env={"HEAL_PLAN_GRANT_BODY_EDIT_FIX_ENABLED": "false"})
	assert "RED_BASE_APPROVAL_HOLD outcome=skipped" in result["stdout"]
	assert "reason=heal_issue_exempt" in result["stdout"]
	assert "base_ci_red" not in result["output"]
	assert _runs_calls(result) == []


def test_kill_switch_off_or_invalid_restores_legacy_behaviour() -> None:
	legacy = _run_step(runs=RED_RUNS, heal=[_heal_issue()], copy_helper=False)
	assert legacy["approvals"] == [APPROVAL_POST]
	for value in ("false", "FALSE", " off ", "0", "no", "maybe"):
		result = _run_step(runs=RED_RUNS, heal=[_heal_issue()], extra_env={"RED_BASE_APPROVAL_HOLD_ENABLED": value})
		assert result["approvals"] == legacy["approvals"], (value, result)
		assert result["posts"] == legacy["posts"]
		assert "auto_approved=true" in result["output"]
		assert "RED_BASE_APPROVAL_HOLD outcome=skipped" in result["stdout"] and "reason=disabled" in result["stdout"]
		assert _runs_calls(result) == []
	invalid = _run_step(runs=RED_RUNS, heal=[_heal_issue()], extra_env={"RED_BASE_APPROVAL_HOLD_ENABLED": "maybe"})
	assert "::warning::RED_BASE_APPROVAL_HOLD_ENABLED has an invalid value" in invalid["stdout"]


def test_flag_on_values_hold() -> None:
	for value in ("true", "TRUE", "1", "yes", "on", ""):
		result = _run_step(runs=RED_RUNS, heal=[_heal_issue()], extra_env={"RED_BASE_APPROVAL_HOLD_ENABLED": value})
		assert result["approvals"] == [], value


def test_unreadable_status_fails_open() -> None:
	runs_failed = _run_step(runs_fail=True, heal=[_heal_issue()])
	assert runs_failed["approvals"] == [APPROVAL_POST]
	assert "status=unknown reason=runs_lookup_failed" in runs_failed["stdout"]
	assert _heal_calls(runs_failed) == []
	bad_json = _run_step(runs={"message": "Not Found"}, heal=[_heal_issue()])
	assert bad_json["approvals"] == [APPROVAL_POST]
	assert "status=unknown reason=runs_lookup_failed" in bad_json["stdout"]
	heal_failed = _run_step(runs=RED_RUNS, heal_fail=True)
	assert heal_failed["approvals"] == [APPROVAL_POST]
	assert "status=unknown reason=heal_lookup_failed" in heal_failed["stdout"]
	no_runs = _run_step(runs=_runs((1, "cancelled", "2026-11-18T01:00:00Z")))
	assert no_runs["approvals"] == [APPROVAL_POST]
	assert "status=pending reason=no_completed_run" in no_runs["stdout"]


def test_missing_or_symlinked_helper_skips_the_check() -> None:
	# staged=False: a regular checkout copy (e.g. restored by the merged-PR
	# reroute's forced checkout) that the staging step did not install.
	for kwargs in ({"copy_helper": False}, {"symlink_helper": True}, {"staged": False}):
		result = _run_step(runs=RED_RUNS, heal=[_heal_issue()], **kwargs)
		assert result["approvals"] == [APPROVAL_POST], kwargs
		assert "RED_BASE_APPROVAL_HOLD" not in result["stdout"]
		assert _runs_calls(result) == [] and _heal_calls(result) == []


# --- workflow text ----------------------------------------------------------


def test_auto_approve_step_wiring() -> None:
	step = _step("Auto-approve clear plan")
	env = step["env"]
	assert env["RED_BASE_APPROVAL_HOLD_ENABLED"] == "${{ vars.RED_BASE_APPROVAL_HOLD_ENABLED || 'true' }}"
	assert env["RED_BASE_HOLD_WORKFLOWS"] == "${{ vars.RED_BASE_HOLD_WORKFLOWS || '.github/workflows/ci.yml' }}"
	assert env["PLAN_DEFAULT_BRANCH"] == "${{ github.event.repository.default_branch }}"
	run = step["run"]
	assert "${{" not in run
	hold = run.index("red_base_approval_hold_check \"${PLAN_STEP_REPO}\"")
	assert run.index("if [ -n \"${heal_to_marker}\" ]; then") < hold < run.index("sleep 3")
	# Hold helper resolution (#11294): the verified bundle when SUPPORT_SCRIPTS_DIR
	# is set, the legacy staged scripts/ copy otherwise; never a symlink.
	assert 'plan_hold_helper_candidate="${SUPPORT_SCRIPTS_DIR}/plan_base_ci_gate.sh"' in run
	assert 'plan_hold_helper_candidate="scripts/plan_base_ci_gate.sh"' in run
	assert '[ -L "${plan_hold_helper_candidate}" ]' in run
	assert '[ ! -L "${plan_hold_helper_candidate}" ]' in run
	assert "exact|ref) plan_hold_helper_path=" in run
	assert 'if [ "${PLAN_BASE_CI_GATE_STAGED:-false}" = "true" ]' in run
	assert ("AI_PHASE_GATE_V1 phase=plan gate=auto_approve reason=hold_helper_unavailable outcome=skipped "
		"staged=${plan_hold_staged_flag} helper=${plan_hold_helper_state}") in run
	assert ('if [ "${plan_hold_helper_state}" = "present" ] \\\n'
		'      && type red_base_approval_hold_check >/dev/null 2>&1; then') in run
	assert 'if [ "${plan_hold_helper_state}" = "present" ] && type pipeline_wip_cap_hold_check >/dev/null 2>&1; then' in run
	assert "source scripts/plan_base_ci_gate.sh" not in run
	assert run.index("plan_hold_helper_state=\"absent\"") < hold
	assert 'echo "auto_approve_hold_reason=base_ci_red" >> "$GITHUB_OUTPUT"' in run
	# The hold tracks the refctx-resolved base, default branch otherwise (Refs #10445).
	assert env["PLAN_RED_BASE_BRANCH"] == "${{ steps.refctx.outputs.ref || github.event.repository.default_branch }}"
	assert 'red_base_hold_branch="${PLAN_RED_BASE_BRANCH:-${PLAN_DEFAULT_BRANCH:-}}"' in run
	assert 'red_base_approval_hold_check "${PLAN_STEP_REPO}" "${red_base_hold_branch}"' in run
	assert 'red_base_approval_hold_comment "${PLAN_STEP_REPO}" "${ISSUE_NUMBER}" "${red_base_hold_branch}"' in run
	assert 'red_base_approval_hold_check "${PLAN_STEP_REPO}" "${PLAN_DEFAULT_BRANCH:-}"' not in run
	assert 'red_base_approval_hold_comment "${PLAN_STEP_REPO}" "${ISSUE_NUMBER}" "${PLAN_DEFAULT_BRANCH:-}"' not in run
	assert run.index('red_base_hold_branch="') < hold
	# An invalid refctx ref (helper reason input_invalid) falls back to the default branch.
	assert 'elif [ "${RED_BASE_HOLD_REASON:-}" = "input_invalid" ] && [ -n "${PLAN_DEFAULT_BRANCH:-}" ]' in run
	assert 'red_base_hold_branch="${PLAN_DEFAULT_BRANCH}"' in run
	assert "without re-checking base CI" not in run
	assert "that check is not in this phase" not in run
	assert "_plan_red_base_gate" in run and "#9766" in run


def test_red_base_hold_tracks_refctx_integration_branch() -> None:
	branch = "orchestrator/project-9421"
	result = _run_step(runs=RED_RUNS, heal=[_heal_issue(branch=branch)], extra_env={"PLAN_RED_BASE_BRANCH": branch})
	assert result["approvals"] == [], result
	assert "auto_approve_hold_reason=base_ci_red" in result["output"]
	encoded_branch = branch.replace("/", "%2F")
	assert encoded_branch == "orchestrator%2Fproject-9421"
	assert _runs_calls(result) == [f"api repos/owner/repo/actions/workflows/ci.yml/runs?branch={encoded_branch}&event=push&status=completed&per_page=30"]
	assert f"push run on `{branch}` failed" in result["summary"]
	assert "`_plan_red_base_gate` (#9766)" in result["summary"]
	assert len(result["posts"]) == 1 and HOLD_MARKER in result["posts"][0]
	# A heal issue that targets the default branch does not track the integration branch's failure.
	untracked = _run_step(runs=RED_RUNS, heal=[_heal_issue(branch="main")], extra_env={"PLAN_RED_BASE_BRANCH": branch})
	assert untracked["approvals"] == [APPROVAL_POST], untracked
	assert "status=pending reason=failure_untracked" in untracked["stdout"]


def test_red_base_hold_empty_refctx_falls_back_to_default_branch() -> None:
	result = _run_step(runs=RED_RUNS, heal=[_heal_issue()], extra_env={"PLAN_RED_BASE_BRANCH": ""})
	assert result["approvals"] == [], result
	assert "auto_approve_hold_reason=base_ci_red" in result["output"]
	assert _runs_calls(result) == ["api repos/owner/repo/actions/workflows/ci.yml/runs?branch=main&event=push&status=completed&per_page=30"]
	assert "push run on `main` failed" in result["summary"]
	assert len(result["posts"]) == 1 and result["posts"][0].rstrip().endswith(HOLD_MARKER)


def test_red_base_hold_invalid_refctx_falls_back_to_default_branch() -> None:
	# The helper rejects the ref (input_invalid); the step asks it again with the default branch.
	result = _run_step(runs=RED_RUNS, heal=[_heal_issue()], extra_env={"PLAN_RED_BASE_BRANCH": "bad..ref"})
	assert result["approvals"] == [], result
	assert "reason=input_invalid" in result["stdout"]
	assert "auto_approve_hold_reason=base_ci_red" in result["output"]
	assert _runs_calls(result) == ["api repos/owner/repo/actions/workflows/ci.yml/runs?branch=main&event=push&status=completed&per_page=30"]
	assert "push run on `main` failed" in result["summary"]
	assert len(result["posts"]) == 1 and HOLD_MARKER in result["posts"][0]
	# A green default branch still approves after the fallback.
	green = _run_step(runs=GREEN_RUNS, heal=[_heal_issue()], extra_env={"PLAN_RED_BASE_BRANCH": "bad..ref"})
	assert green["approvals"] == [APPROVAL_POST], green
	assert "reason=base_green" in green["stdout"]


def test_helper_is_staged_from_the_workflow_source() -> None:
	"""Consumer checkouts do not ship the helper, so the staging step must install
	the pipeline copy (and drop a checkout copy when none can be staged)."""
	run = _step("Stage workflow support files")["run"]
	loop_start = run.index("for f in plan_base_ci_gate.sh; do")
	loop = run[loop_start:run.index("\ndone", loop_start)]
	assert 'src=".codex-workflow-src/scripts/${f}"' in loop
	assert 'src=".codex-workflow-src-main/scripts/${f}"' in loop
	assert 'rm -f "scripts/${f}"' in loop
	assert 'install -m 0755 "${src}" "scripts/${f}"' in loop
	assert '_fetched_scripts+=("${f}")' in loop
	assert run.index("for f in plan_base_ci_gate.sh; do") < run.index('if [ "${GITHUB_REPOSITORY:-}" != "${wf_source}" ]; then')


HELPER_UNAVAILABLE = "AI_PHASE_GATE_V1 phase=plan gate=auto_approve reason=hold_helper_unavailable outcome=skipped"
UNIFIED_BLOCK_START = "# Red-base approval hold helper on the unified path (#11294)"


def test_stager_lists_plan_base_ci_gate_for_plan() -> None:
	stager = REPO_ROOT / "scripts" / "stage_support_for_phase.sh"
	result = subprocess.run(["bash", str(stager), "plan", "--list"], text=True, capture_output=True, check=True)
	assert "plan_base_ci_gate.sh" in result.stdout.splitlines()


def _unified_block() -> str:
	run = _step("Stage workflow support files")["run"]
	start = run.index(UNIFIED_BLOCK_START)
	end = run.index("\n  fi\n", start) + len("\n  fi\n")
	return run[start:end]


def test_unified_staging_sets_the_staged_flag_from_the_bundle() -> None:
	run = _step("Stage workflow support files")["run"]
	block_at = run.index(UNIFIED_BLOCK_START)
	assert run.index("bash .codex-workflow-src/scripts/stage_support_for_phase.sh plan") < block_at
	assert block_at < run.index("# support-scripts-legacy:begin")
	block = _unified_block()
	assert "scripts/plan_base_ci_gate.sh" not in block.replace("${support_bundle_dir}/plan_base_ci_gate.sh", "")
	assert "rm " not in block and "install " not in block
	for case in ("file", "symlink", "absent", "empty"):
		with tempfile.TemporaryDirectory() as workdir:
			tmp = Path(workdir)
			bundle = tmp / "bundle"
			bundle.mkdir()
			if case == "file":
				shutil.copy(HELPER, bundle / "plan_base_ci_gate.sh")
			elif case == "symlink":
				(bundle / "plan_base_ci_gate.sh").symlink_to(HELPER)
			github_env = tmp / "github_env"
			env = dict(os.environ, GITHUB_ENV=str(github_env), SCRIPT_REF="stable",
				BUNDLE_DIR="" if case == "empty" else str(bundle))
			env.pop("BASH_ENV", None)
			result = subprocess.run(["bash", "-c", 'set -euo pipefail\nsupport_bundle_dir="${BUNDLE_DIR}"\n' + block],
				cwd=tmp, env=env, text=True, capture_output=True, check=True)
			written = github_env.read_text(encoding="utf-8")
			if case == "file":
				assert written == "PLAN_BASE_CI_GATE_STAGED=true\n", case
				assert "::notice::" not in result.stdout
			else:
				assert written == "PLAN_BASE_CI_GATE_STAGED=false\n", case
				assert "::notice::Optional red-base approval hold helper plan_base_ci_gate.sh is not in the support bundle on stable" in result.stdout, case


def test_red_base_hold_active_on_unified_support_path() -> None:
	# SUPPORT_SCRIPTS_UNIFIED_ENABLED=true: no checkout copy, the bundle copy is sourced.
	for verify in ("exact", "ref"):
		result = _run_step(runs=RED_RUNS, heal=[_heal_issue()], staged=True, copy_helper=False,
			support_dir_helper="copy", verify=verify)
		assert result["approvals"] == [], (verify, result)
		assert "auto_approve_hold_reason=base_ci_red" in result["output"], verify
		assert len(result["posts"]) == 1 and result["posts"][0].rstrip().endswith(HOLD_MARKER), verify
		assert "hold_helper_unavailable" not in result["stdout"], verify
		assert "::warning::Red-base approval hold" not in result["stdout"]
	wip = _run_step(runs=GREEN_RUNS, heal=[_heal_issue()], staged=True, copy_helper=False, support_dir_helper="copy",
		extra_env={"PIPELINE_WIP_CAP": "2", "PULLS_RESPONSE": json.dumps(_pulls(1, 2))})
	assert wip["approvals"] == [], wip
	assert "auto_approve_hold_reason=pipeline_wip_cap" in wip["output"]


def test_unified_path_never_sources_a_checkout_copy() -> None:
	cases = (
		({"support_dir_helper": "none", "copy_helper": True}, "staged=true helper=absent"),
		({"support_dir_helper": "copy", "copy_helper": True, "verify": "head_only"}, "staged=true helper=unverified"),
		({"support_dir_helper": "symlink", "copy_helper": True}, "staged=true helper=symlink"),
		({"support_dir_helper": "broken", "copy_helper": True}, "staged=true helper=source_failed"),
		# Staged flag unset (#11006): only the bundle counts, so a checkout copy alone is never sourced.
		({"support_dir_helper": "none", "copy_helper": True, "staged": False}, "staged=unset helper=absent"),
	)
	for kwargs, state in cases:
		result = _run_step(runs=RED_RUNS, heal=[_heal_issue()], **kwargs)
		assert result["approvals"] == [APPROVAL_POST], (kwargs, result)
		assert f"{HELPER_UNAVAILABLE} {state}" in result["stdout"], (kwargs, result["stdout"])
		assert "::warning::Red-base approval hold and work-in-progress cap skipped" in result["stdout"], kwargs
		assert _runs_calls(result) == [], kwargs
	# The kill switch (every off value the helper accepts) keeps the diagnostic line but drops the warning.
	for off_value in ("false", " OFF ", "0", "no"):
		off = _run_step(runs=RED_RUNS, heal=[_heal_issue()], support_dir_helper="none",
			extra_env={"RED_BASE_APPROVAL_HOLD_ENABLED": off_value})
		assert f"{HELPER_UNAVAILABLE} staged=true helper=absent" in off["stdout"], off_value
		assert "::warning::Red-base approval hold and work-in-progress cap skipped" not in off["stdout"], off_value
		assert "::warning::Work-in-progress cap skipped" not in off["stdout"], off_value
	# With the red-base hold off, a skipped WIP cap that may still be on keeps a warning.
	wip_off = _run_step(runs=RED_RUNS, heal=[_heal_issue()], support_dir_helper="none",
		extra_env={"RED_BASE_APPROVAL_HOLD_ENABLED": "0", "PIPELINE_WIP_CAP": " 2 "})
	assert "::warning::Work-in-progress cap skipped: plan_base_ci_gate.sh unavailable" in wip_off["stdout"]
	assert "::warning::Red-base approval hold and work-in-progress cap skipped" not in wip_off["stdout"]
	# Unset PIPELINE_WIP_CAP means the helper's default cap (PIPELINE_WIP_CAP_SOURCE_REPO_DEFAULT) only in the source repo (pipeline_wip_cap_value).
	run = _step("Auto-approve clear plan")["run"]
	warn_start = run.index("# Off values match _red_base_hold_flag_on")
	warn_block = run[warn_start:run.index("esac", warn_start) + len("esac")]
	for repo, expected in (("shubhodeep1/coding-workflows", True), ("owner/repo", False)):
		env = {k: v for k, v in os.environ.items() if k not in ("BASH_ENV", "ENV", "PIPELINE_WIP_CAP")}
		env.update({"RED_BASE_APPROVAL_HOLD_ENABLED": "off", "PLAN_STEP_REPO": repo})
		block = subprocess.run(["bash", "-c", warn_block], env=env, text=True, capture_output=True, check=True)
		assert ("::warning::Work-in-progress cap skipped" in block.stdout) is expected, repo
	# The step literal must match the helper's PIPELINE_WIP_CAP_SOURCE_REPO.
	assert 'PIPELINE_WIP_CAP_SOURCE_REPO="shubhodeep1/coding-workflows"' in HELPER.read_text(encoding="utf-8")
	# Internal whitespace ("1 0") is invalid in the helper (cap off), so no warning.
	for wip_env in ({"PIPELINE_WIP_CAP": "0"}, {"PIPELINE_WIP_CAP": "many"}, {"PIPELINE_WIP_CAP": "1 0"}):
		wip_quiet = _run_step(runs=RED_RUNS, heal=[_heal_issue()], support_dir_helper="none",
			extra_env={"RED_BASE_APPROVAL_HOLD_ENABLED": "off", **wip_env})
		assert "::warning::Work-in-progress cap skipped" not in wip_quiet["stdout"], wip_env
	# An invalid staged flag is reported as such and never sources anything.
	invalid = _run_step(runs=RED_RUNS, heal=[_heal_issue()], staged=False, support_dir_helper="copy",
		extra_env={"PLAN_BASE_CI_GATE_STAGED": "yes"})
	assert f"{HELPER_UNAVAILABLE} staged=invalid helper=absent" in invalid["stdout"]
	assert invalid["approvals"] == [APPROVAL_POST]


def _run_staging_loop(*, src: str | None, main: str | None, checkout: str | None) -> dict:
	"""Execute the shipped staging loop in a temp workspace."""
	run = _step("Stage workflow support files")["run"]
	loop_start = run.index("for f in plan_base_ci_gate.sh; do")
	loop = run[loop_start:run.index("\ndone", loop_start) + len("\ndone")]
	with tempfile.TemporaryDirectory() as workdir:
		tmp = Path(workdir)
		(tmp / "scripts").mkdir()
		for root, content in ((".codex-workflow-src", src), (".codex-workflow-src-main", main), (None, checkout)):
			if content is None:
				continue
			target = (tmp / root / "scripts" if root else tmp / "scripts")
			target.mkdir(parents=True, exist_ok=True)
			(target / "plan_base_ci_gate.sh").write_text(content, encoding="utf-8")
		env = dict(os.environ, GITHUB_ENV=str(tmp / "github_env"), SCRIPT_REF="stable")
		env.pop("BASH_ENV", None)
		result = subprocess.run(["bash", "-c", "set -euo pipefail\n_fetched_scripts=()\n" + loop
			+ '\nprintf "fetched=%s\\n" "${_fetched_scripts[*]:-}"'], cwd=tmp, env=env, text=True,
			capture_output=True, check=True)
		helper = tmp / "scripts" / "plan_base_ci_gate.sh"
		github_env = tmp / "github_env"
		return {
			"stdout": result.stdout,
			"helper": helper.read_text(encoding="utf-8") if helper.exists() else None,
			"github_env": github_env.read_text(encoding="utf-8") if github_env.exists() else "",
		}


def test_staging_loop_installs_the_pipeline_copy_or_removes_the_checkout_copy() -> None:
	missing = _run_staging_loop(src=None, main=None, checkout="caller copy")
	assert missing["helper"] is None
	assert "PLAN_BASE_CI_GATE_STAGED=false" in missing["github_env"]
	assert "fetched=\n" in missing["stdout"]
	pinned = _run_staging_loop(src="pinned copy", main="main copy", checkout="caller copy")
	assert pinned["helper"] == "pinned copy"
	assert "PLAN_BASE_CI_GATE_STAGED=true" in pinned["github_env"]
	assert "fetched=plan_base_ci_gate.sh" in pinned["stdout"]
	fallback = _run_staging_loop(src=None, main="main copy", checkout=None)
	assert fallback["helper"] == "main copy"
	assert "PLAN_BASE_CI_GATE_STAGED=true" in fallback["github_env"]


def test_telegram_uses_debug_only_for_base_ci_red() -> None:
	step = _step("Telegram plan notification")
	assert step["env"]["PLAN_AUTO_APPROVE_HOLD_REASON"] == "${{ steps.auto_approve.outputs.auto_approve_hold_reason || '' }}"
	run = step["run"]
	branch = run.index('elif [ "${PLAN_AUTO_APPROVE_HOLD_REASON:-}" = "base_ci_red" ]; then')
	debug = run.index('tg_send_phase_tracked "${ISSUE_NUMBER}" "plan" "${MSG}" "DEBUG"')
	# #11770: the owner-approval branch sends CRITICAL before the base_ci_red
	# branch, so the final `else` send is the last CRITICAL one.
	critical = run.rindex('tg_send_phase_tracked "${ISSUE_NUMBER}" "plan" "${MSG}" "CRITICAL"')
	assert branch < debug < critical


# --- direct helper unit tests ----------------------------------------------


def _run_helper(snippet: str, *, env: dict | None = None, runs: dict | None = None, heal: list | None = None) -> subprocess.CompletedProcess:
	with tempfile.TemporaryDirectory() as workdir:
		tmp = Path(workdir)
		call_log = tmp / "calls"
		script = (
			GH_STUB
			+ f'source "{HELPER}"\n'
			+ snippet
			+ '\necho "CALLS_BEGIN"; cat "${CALL_LOG}" 2>/dev/null || true\n'
		)
		run_env = os.environ.copy()
		for name in ("BASH_ENV", "ENV", "RED_BASE_APPROVAL_HOLD_ENABLED", "RED_BASE_HOLD_WORKFLOWS", "PIPELINE_WIP_CAP",
			"PIPELINE_WIP_CAP_EXEMPT_LABELS", "WIP_HELD_PLAN_MAX_AGE_HOURS", "PIPELINE_WIP_IDLE_PR_HOURS",
			"PIPELINE_WIP_IDLE_PR_LABELS", "PIPELINE_WIP_MAX_HOLD_HOURS", "PIPELINE_WIP_AGED_OVERFLOW"):
			run_env.pop(name, None)
		run_env.update({
			"CALL_LOG": str(call_log),
			"POST_LOG": str(tmp / "posts"),
			"RUNS_RESPONSE": json.dumps(runs if runs is not None else RED_RUNS),
			"HEAL_RESPONSE": json.dumps(heal if heal is not None else [_heal_issue()]),
		})
		if env:
			run_env.update(env)
		return subprocess.run(["bash", "-c", script], env=run_env, text=True, capture_output=True, check=False)


CHECK_CALL = ('red_base_approval_hold_check owner/repo main 123 "[]" false; '
	'echo "rc=$? status=${RED_BASE_HOLD_STATUS} red=${RED_BASE_HOLD_RED} heal=${RED_BASE_HOLD_HEAL}"')


def test_helper_direct_execution_prints_usage() -> None:
	result = subprocess.run(["bash", str(HELPER)], text=True, capture_output=True, check=False)
	assert result.returncode == 2
	assert "usage:" in result.stderr


def test_helper_does_not_change_set_options() -> None:
	result = subprocess.run(["bash", "-c", f'before="$-"; source "{HELPER}"; [ "$-" = "${{before}}" ] && echo same'],
		text=True, capture_output=True, check=True)
	assert result.stdout.strip() == "same"


def test_helper_status_values() -> None:
	red = _run_helper(CHECK_CALL)
	assert "rc=0 status=red red=true heal=777" in red.stdout
	green = _run_helper(CHECK_CALL, runs=GREEN_RUNS)
	assert "rc=1 status=green red=false heal=none" in green.stdout
	pending = _run_helper(CHECK_CALL, runs=_runs())
	assert "rc=1 status=pending" in pending.stdout
	unknown = _run_helper(CHECK_CALL, env={"RUNS_FAIL": "true"})
	assert "rc=1 status=unknown" in unknown.stdout


def test_helper_branch_slash_is_encoded() -> None:
	result = _run_helper('red_base_approval_hold_check owner/repo release/v1 123 "[]" false; echo "rc=$?"',
		heal=[_heal_issue(branch="release/v1")])
	assert "rc=0" in result.stdout
	assert "repos/owner/repo/actions/workflows/ci.yml/runs?branch=release%2Fv1&event=push" in result.stdout


def test_helper_rejects_invalid_inputs() -> None:
	for args in ('"own er/repo" main 123', 'owner/repo "ma in" 123', "owner/repo ../main 123", "owner/repo main 0",
		"owner/repo main abc"):
		result = _run_helper(f'red_base_approval_hold_check {args} "[]" false; echo "rc=$?"')
		assert "rc=1" in result.stdout, args
		assert "reason=input_invalid" in result.stdout
		assert "actions/workflows" not in result.stdout.split("CALLS_BEGIN")[1]


def test_helper_workflow_list_validation() -> None:
	bad = _run_helper(CHECK_CALL, env={"RED_BASE_HOLD_WORKFLOWS": "ci.yml, .github/workflows/../x.yml, scripts/a.yml"})
	assert "reason=no_workflows" in bad.stdout and "rc=1" in bad.stdout
	assert "::warning::RED_BASE_HOLD_WORKFLOWS" in bad.stderr
	many = ",".join(f".github/workflows/w{i}.yml" for i in range(7)) + ",.github/workflows/w0.yml"
	capped = _run_helper(CHECK_CALL, env={"RED_BASE_HOLD_WORKFLOWS": many}, runs=GREEN_RUNS)
	calls = [line for line in capped.stdout.split("CALLS_BEGIN")[1].splitlines() if "actions/workflows" in line]
	assert len(calls) == 5
	assert [call.split("/actions/workflows/")[1].split("/")[0] for call in calls] == [f"w{i}.yml" for i in range(5)]
	assert "duplicate" in capped.stderr
	default = _run_helper(CHECK_CALL, env={"RED_BASE_HOLD_WORKFLOWS": " , "})
	assert "workflows/ci.yml/runs" in default.stdout


def test_helper_second_failing_workflow_can_hold() -> None:
	result = _run_helper(CHECK_CALL, env={"RED_BASE_HOLD_WORKFLOWS": ".github/workflows/ci.yml,.github/workflows/e2e.yml"},
		heal=[_heal_issue(number=800, workflow=".github/workflows/e2e.yml")])
	assert "rc=0 status=red red=true heal=800" in result.stdout
	assert "workflow=.github/workflows/e2e.yml" in result.stdout
	heal_reads = [line for line in result.stdout.split("CALLS_BEGIN")[1].splitlines() if "labels=ai:workflow-heal" in line]
	assert len(heal_reads) == 1


def test_helper_oldest_matching_heal_issue_wins() -> None:
	result = _run_helper(CHECK_CALL, heal=[_heal_issue(number=500), _heal_issue(number=900)])
	assert "heal=500" in result.stdout


def test_helper_heal_route_exempt() -> None:
	result = _run_helper('red_base_approval_hold_check owner/repo main 123 "[]" true; echo "rc=$?"')
	assert "rc=1" in result.stdout and "reason=heal_issue_exempt" in result.stdout
	assert "actions/workflows" not in result.stdout.split("CALLS_BEGIN")[1]


def test_helper_comment_rejects_invalid_state() -> None:
	result = _run_helper('RED_BASE_HOLD_HEAL=none; red_base_approval_hold_comment owner/repo 123 main; echo "rc=$?"')
	assert "rc=1" in result.stdout
	assert "invalid input" in result.stdout



# --- poller stall-recovery gate (Refs #9421, Phase 2 step 4; issue #9766) ---


POLLER = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
POLL_WF = REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml"
POLLER_GATE_SIGNATURES = ("_red_base_gate_load_helper()\n{", "_red_base_gate_default_branch()\n{", "_plan_red_base_gate()\n{")
POLLER_DETAILS = {
	"501": {"labels": [{"name": "ai:orchestrator-managed"}, {"name": "ai:awaiting-approval"}]},
	"502": {"labels": ["ai:awaiting-approval"]},
	"503": {"labels": [{"name": "ai:workflow-heal"}]},
	"504": {"labels": [{"name": "ai:awaiting-approval"}]},
	"505": {"labels": []},
}
POLLER_GATE_FN = ('gate() { if _plan_red_base_gate "$1" "${DETAILS}" "${2:-}" ai:awaiting-approval; then '
	'echo "rc[$1]=0"; else echo "rc[$1]=1"; fi; }\n')


def _extract_bash_function(script: str, signature: str) -> str:
	start = script.index(signature)
	end = script.index("\n}\n", start) + len("\n}\n")
	return script[start:end]


def _run_poller_gate(snippet: str, *, runs: dict | None = None, heal: list | None = None, helper_mode: str = "copy",
	staged: bool = True, runs_fail: bool = False, heal_fail: bool = False, env: dict | None = None) -> dict:
	"""Run the poller's red-base gate functions against the fake gh."""
	poller = POLLER.read_text(encoding="utf-8")
	functions = "\n".join(_extract_bash_function(poller, signature) for signature in POLLER_GATE_SIGNATURES)
	with tempfile.TemporaryDirectory() as workdir:
		tmp = Path(workdir)
		scripts = tmp / "scripts"
		scripts.mkdir()
		(scripts / "poller_fns.sh").write_text('declare -gA RED_BASE_HEALTH_CACHE=()\n_RED_BASE_GATE_HELPER_STATE=""\n'
			+ functions, encoding="utf-8")
		helper = scripts / "plan_base_ci_gate.sh"
		if helper_mode == "copy":
			shutil.copy(HELPER, helper)
		elif helper_mode == "symlink":
			helper.symlink_to(HELPER)
		elif helper_mode == "nofunc":
			helper.write_text("_red_base_hold_flag_on() { return 0; }\n", encoding="utf-8")
		call_log = tmp / "calls"
		script = ("set -euo pipefail\n" + GH_STUB + f'source "{scripts / "poller_fns.sh"}"\n' + POLLER_GATE_FN + snippet
			+ '\necho "cache=${#RED_BASE_HEALTH_CACHE[@]}"\n')
		run_env = os.environ.copy()
		for name in ("BASH_ENV", "ENV", "RED_BASE_APPROVAL_HOLD_ENABLED", "RED_BASE_HOLD_WORKFLOWS", "PLAN_BASE_CI_GATE_STAGED",
			"PIPELINE_WIP_CAP", "PIPELINE_WIP_CAP_EXEMPT_LABELS"):
			run_env.pop(name, None)
		run_env.update({
			"CALL_LOG": str(call_log),
			"POST_LOG": str(tmp / "posts"),
			"RUNS_RESPONSE": json.dumps(runs if runs is not None else RED_RUNS),
			"RUNS_FAIL": str(runs_fail).lower(),
			"HEAL_RESPONSE": json.dumps(heal if heal is not None else [_heal_issue()]),
			"HEAL_FAIL": str(heal_fail).lower(),
			"DETAILS": json.dumps(POLLER_DETAILS),
			"GITHUB_REPOSITORY": "owner/repo",
			"CWS_DEFAULT_BRANCH": "main",
		})
		if staged:
			run_env["PLAN_BASE_CI_GATE_STAGED"] = "true"
		if env:
			run_env.update(env)
		result = subprocess.run(["bash", "-c", script], env=run_env, text=True, capture_output=True, check=True)
		calls = call_log.read_text(encoding="utf-8").splitlines() if call_log.exists() else []
		return {
			"stdout": result.stdout,
			"stderr": result.stderr,
			"calls": calls,
			"runs_calls": [call for call in calls if "/actions/workflows/" in call],
			"heal_calls": [call for call in calls if "labels=ai:workflow-heal" in call],
		}


def test_poller_red_base_gate_holds_on_red() -> None:
	managed = _run_poller_gate("gate 501 orchestrator/project-1", heal=[_heal_issue(branch="orchestrator/project-1")])
	assert "rc[501]=1" in managed["stdout"], managed
	assert ("RED_BASE_APPROVAL_HOLD outcome=held issue=501 heal=777 workflow=.github/workflows/ci.yml run=9002 "
		"status=red reason=base_ci_red") in managed["stdout"]
	assert ("AI_PHASE_GATE_V1 phase=stall_recovery gate=auto_approve reason=base_ci_red outcome=hold issue=501 "
		"heal=777 branch=orchestrator/project-1") in managed["stdout"]
	assert "STALL_SKIP issue=501 reason=base_ci_red_hold phase=ai:awaiting-approval action=none" in managed["stdout"]
	assert managed["runs_calls"] == ["api repos/owner/repo/actions/workflows/ci.yml/runs?branch=orchestrator%2Fproject-1"
		"&event=push&status=completed&per_page=30"]
	# An unmanaged issue tracks the default branch even when a branch is passed.
	unmanaged = _run_poller_gate("gate 502 orchestrator/project-1")
	assert "rc[502]=1" in unmanaged["stdout"], unmanaged
	assert "STALL_SKIP issue=502 reason=base_ci_red_hold" in unmanaged["stdout"]
	assert unmanaged["runs_calls"] == ["api repos/owner/repo/actions/workflows/ci.yml/runs?branch=main"
		"&event=push&status=completed&per_page=30"]
	# No comment read or post from the poller gate.
	assert all("/comments" not in call for call in managed["calls"] + unmanaged["calls"])


def test_poller_red_base_gate_passes_on_green() -> None:
	result = _run_poller_gate("gate 502", runs=GREEN_RUNS)
	assert "rc[502]=0" in result["stdout"], result
	assert ("RED_BASE_APPROVAL_HOLD outcome=pass issue=502 heal=none workflow=none run=none status=green "
		"reason=base_green") in result["stdout"]
	assert "STALL_SKIP" not in result["stdout"]
	assert "AI_PHASE_GATE_V1" not in result["stdout"]
	assert result["heal_calls"] == []


def test_poller_red_base_gate_kill_switch() -> None:
	for value in ("false", "0", "off"):
		result = _run_poller_gate("gate 502\ngate 504", env={"RED_BASE_APPROVAL_HOLD_ENABLED": value})
		assert "rc[502]=0" in result["stdout"] and "rc[504]=0" in result["stdout"], (value, result)
		assert "RED_BASE_APPROVAL_HOLD outcome=skipped issue=502" in result["stdout"]
		assert "reason=disabled" in result["stdout"]
		assert result["calls"] == []
		assert "cache=0" in result["stdout"]
	heal = _run_poller_gate("gate 503\ngate 503")
	assert heal["stdout"].count("rc[503]=0") == 2, heal
	assert "reason=heal_issue_exempt" in heal["stdout"]
	assert "STALL_SKIP" not in heal["stdout"]
	assert heal["runs_calls"] == [] and "cache=0" in heal["stdout"]


def test_poller_red_base_gate_read_failure_fails_open() -> None:
	runs_failed = _run_poller_gate("gate 502", runs_fail=True)
	assert "rc[502]=0" in runs_failed["stdout"], runs_failed
	assert "status=unknown reason=runs_lookup_failed" in runs_failed["stdout"]
	assert runs_failed["heal_calls"] == []
	heal_failed = _run_poller_gate("gate 502", heal_fail=True)
	assert "rc[502]=0" in heal_failed["stdout"], heal_failed
	assert "status=unknown reason=heal_lookup_failed" in heal_failed["stdout"]
	assert "STALL_SKIP" not in heal_failed["stdout"]
	for kwargs in ({"helper_mode": "missing"}, {"helper_mode": "symlink"}, {"staged": False}, {"helper_mode": "nofunc"}):
		result = _run_poller_gate("gate 502\ngate 504", **kwargs)
		assert "rc[502]=0" in result["stdout"] and "rc[504]=0" in result["stdout"], (kwargs, result)
		assert "RED_BASE_APPROVAL_HOLD" not in result["stdout"]
		assert result["stdout"].count("::notice::red-base approval hold helper unavailable") == 1
		assert result["calls"] == []


def test_poller_red_base_gate_cache_reused_within_tick() -> None:
	heal = [_heal_issue(), _heal_issue(number=778, branch="orchestrator/project-1")]
	result = _run_poller_gate("gate 502\ngate 504\ngate 505\ngate 501 orchestrator/project-1", heal=heal)
	for issue in ("502", "504", "505"):
		assert f"rc[{issue}]=1" in result["stdout"], result
		assert f"RED_BASE_APPROVAL_HOLD outcome=held issue={issue} heal=777" in result["stdout"]
		assert f"STALL_SKIP issue={issue} reason=base_ci_red_hold" in result["stdout"]
	assert "RED_BASE_APPROVAL_HOLD outcome=held issue=501 heal=778" in result["stdout"]
	assert [call.split("branch=")[1].split("&")[0] for call in result["runs_calls"]] == ["main", "orchestrator%2Fproject-1"]
	assert len(result["heal_calls"]) == 2
	assert "cache=2" in result["stdout"]
	failed = _run_poller_gate("gate 502\ngate 504", runs_fail=True)
	assert len(failed["runs_calls"]) == 1, failed
	assert failed["stdout"].count("reason=runs_lookup_failed") == 2
	assert "rc[502]=0" in failed["stdout"] and "rc[504]=0" in failed["stdout"]


def test_poller_red_base_gate_wiring() -> None:
	poller = POLLER.read_text(encoding="utf-8")
	assert "declare -gA RED_BASE_HEALTH_CACHE=()" in poller
	gate = _extract_bash_function(poller, "_plan_auto_approval_gate()\n{")
	assert 'local integration_branch="${5:-}"' in gate
	red_check = ('if ! _plan_red_base_gate "${issue_num}" "${details_map_json}" "${integration_branch}" "${phase}"; then\n'
		"    return 1\n  fi")
	assert red_check in gate
	assert gate.index(red_check) < gate.index("unblock_trusted_login")
	assert '"${_managed_staged_support_comments}" "${phase}" "${_managed_gate_integration_branch}"; then' in poller
	assert '"${_managed_rti_gate_comments}" "${phase}" "${_managed_rti_gate_integration_branch}"; then' in poller
	# Two stall-recovery arms plus the #11690 per-tick cap release (managed pass).
	assert poller.count("jq -r '.integration_branch // \"\"' \"${STATE_FILE:-}\"") == 3
	assert poller.count('_plan_auto_approval_gate "${issue_num}"') == 4
	for default in ('RED_BASE_APPROVAL_HOLD_ENABLED="${RED_BASE_APPROVAL_HOLD_ENABLED-true}"',
		'RED_BASE_HOLD_WORKFLOWS="${RED_BASE_HOLD_WORKFLOWS:-.github/workflows/ci.yml}"',
		'PLAN_BASE_CI_GATE_STAGED="${PLAN_BASE_CI_GATE_STAGED:-false}"'):
		assert default in poller, default
	helper_check = _extract_bash_function(poller, "_red_base_gate_load_helper()\n{")
	assert '[ "${PLAN_BASE_CI_GATE_STAGED:-false}" = "true" ]' in helper_check
	assert '[ ! -L "${helper_path}" ]' in helper_check
	workflow = POLL_WF.read_text(encoding="utf-8")
	loop_start = workflow.index("for f in plan_base_ci_gate.sh; do")
	loop = workflow[loop_start:workflow.index("\n          done", loop_start)]
	assert 'rm -f "scripts/${f}"' in loop
	assert 'echo "PLAN_BASE_CI_GATE_STAGED=false" >> "$GITHUB_ENV"' in loop
	assert 'echo "PLAN_BASE_CI_GATE_STAGED=true" >> "$GITHUB_ENV"' in loop
	assert 'install -m 0755 "${src}" "scripts/${f}"' in loop
	assert workflow.count("RED_BASE_APPROVAL_HOLD_ENABLED: ${{ vars.RED_BASE_APPROVAL_HOLD_ENABLED || 'true' }}") == 5
	assert workflow.count("RED_BASE_HOLD_WORKFLOWS: ${{ vars.RED_BASE_HOLD_WORKFLOWS || '.github/workflows/ci.yml' }}") == 5


# --- pipeline work-in-progress cap ------------------------------------------


WIP_MARKER = "<!-- ai:pipeline-wip-cap-hold:v1 -->"
RED_MAIN_HEAL_BODY = "\n".join([
	"<!-- workflow-failure-heal:fp=abc -->",
	"<!-- workflow-failure-heal:red-main-group=" + "a" * 64 + " -->",
	"",
	"Body text.",
])


def _pulls(*issues: int, repo: str = "owner/repo", extra: list | None = None, labels: dict | None = None,
	updated_at: dict | None = None) -> list:
	rows = [{"number": 9000 + n, "head": {"ref": f"ai/issue-{n}", "repo": {"full_name": repo}}} for n in issues]
	for row, n in zip(rows, issues):
		if labels and n in labels:
			row["labels"] = [{"name": name} for name in labels[n]]
		if updated_at and n in updated_at:
			row["updated_at"] = updated_at[n]
	return rows + (extra or [])


def _wip_helper(snippet: str, *, pulls: list | None = None, implementing: list | None = None,
	env: dict | None = None) -> subprocess.CompletedProcess:
	run_env = {"PULLS_RESPONSE": json.dumps(pulls if pulls is not None else []),
		"IMPLEMENTING_RESPONSE": json.dumps(implementing if implementing is not None else []), "PIPELINE_WIP_CAP": "2"}
	run_env.update(env or {})
	return _run_helper(snippet, env=run_env)


WIP_CHECK = ('pipeline_wip_cap_hold_check owner/repo 123 "${LABELS:-[]}" "${BODY:-}" "${ROUTE:-false}"; '
	'echo "rc=$? reason=${PIPELINE_WIP_HOLD_REASON} in_flight=${PIPELINE_WIP_HOLD_IN_FLIGHT} cap=${PIPELINE_WIP_HOLD_CAP}"')


def _wip_calls(result: subprocess.CompletedProcess) -> list[str]:
	return [line for line in result.stdout.split("CALLS_BEGIN")[1].splitlines() if line.strip()]


def test_wip_cap_default_is_ten_in_source_repo_and_off_elsewhere() -> None:
	result = _run_helper('pipeline_wip_cap_value shubhodeep1/coding-workflows; '
		'PIPELINE_WIP_CAP="" pipeline_wip_cap_value shubhodeep1/coding-workflows; '
		'PIPELINE_WIP_CAP="   " pipeline_wip_cap_value shubhodeep1/coding-workflows; '
		'pipeline_wip_cap_value owner/repo; '
		'PIPELINE_WIP_CAP=0 pipeline_wip_cap_value shubhodeep1/coding-workflows; '
		'PIPELINE_WIP_CAP=" 07 " pipeline_wip_cap_value owner/repo; '
		'PIPELINE_WIP_CAP=5 pipeline_wip_cap_value shubhodeep1/coding-workflows; '
		'PIPELINE_WIP_CAP=many pipeline_wip_cap_value shubhodeep1/coding-workflows')
	assert result.stdout.split("CALLS_BEGIN")[0].split() == ["10", "10", "10", "0", "0", "7", "5", "0"]
	assert "::warning::PIPELINE_WIP_CAP has an invalid value" in result.stderr


def test_wip_cap_off_reads_nothing() -> None:
	result = _wip_helper(WIP_CHECK, pulls=_pulls(1, 2, 3), env={"PIPELINE_WIP_CAP": "0"})
	assert "rc=1 reason=disabled" in result.stdout
	assert "PIPELINE_WIP_CAP outcome=skipped issue=123 in_flight=unknown cap=0 reason=disabled" in result.stdout
	assert _wip_calls(result) == []


def test_wip_cap_holds_at_the_cap_from_pulls_alone() -> None:
	result = _wip_helper(WIP_CHECK, pulls=_pulls(1, 2))
	assert "rc=0 reason=cap_reached in_flight=2 cap=2" in result.stdout
	assert "PIPELINE_WIP_CAP outcome=held issue=123 in_flight=2 cap=2 reason=cap_reached" in result.stdout
	calls = _wip_calls(result)
	# The held-queue GraphQL read (#11006) runs once the decision needs it; it fails open here.
	assert calls == ["api repos/owner/repo/pulls?state=open&per_page=100", "api graphql"], calls


def test_wip_cap_counts_implementing_issues_without_a_pull_request() -> None:
	implementing = [{"number": 7}, {"number": 1}, {"number": 9002, "pull_request": {}}]
	held = _wip_helper(WIP_CHECK, pulls=_pulls(1), implementing=implementing)
	assert "rc=0 reason=cap_reached in_flight=2 cap=2" in held.stdout
	assert len(_wip_calls(held)) == 3
	free = _wip_helper(WIP_CHECK, pulls=_pulls(1), implementing=[{"number": 1}])
	assert "rc=1 reason=slot_free in_flight=1 cap=2" in free.stdout


def test_wip_cap_ignores_other_heads_and_forks() -> None:
	extra = [{"number": 1, "head": {"ref": "claude/work", "repo": {"full_name": "owner/repo"}}},
		{"number": 2, "head": {"ref": "ai/issue-55", "repo": {"full_name": "fork/repo"}}},
		{"number": 3, "head": {"ref": "ai/issue-5x", "repo": {"full_name": "owner/repo"}}},
		{"number": 4, "head": {"ref": "sync/main-into-stable", "repo": None}}]
	result = _wip_helper(WIP_CHECK, pulls=_pulls(1, extra=extra))
	assert "rc=1 reason=slot_free in_flight=1 cap=2" in result.stdout


def test_wip_cap_never_holds_work_already_in_flight() -> None:
	by_pull = _wip_helper(WIP_CHECK, pulls=_pulls(1, 2, 123))
	assert "rc=1 reason=already_in_flight in_flight=3 cap=2" in by_pull.stdout
	by_label = _wip_helper(WIP_CHECK, pulls=_pulls(1), implementing=[{"number": 123}, {"number": 8}],
		env={"PIPELINE_WIP_CAP": "3"})
	assert "rc=1 reason=already_in_flight" in by_label.stdout


def test_wip_cap_priority_classes_are_never_held() -> None:
	full = _pulls(1, 2, 3)
	heal = _wip_helper(WIP_CHECK, pulls=full, env={"LABELS": '["ai:workflow-heal"]', "BODY": RED_MAIN_HEAL_BODY})
	assert "rc=1 reason=priority_exempt" in heal.stdout and _wip_calls(heal) == []
	release = _wip_helper(WIP_CHECK, pulls=full, env={"LABELS": '["ai:comprehensive-test-pending"]'})
	assert "rc=1 reason=priority_exempt" in release.stdout
	route = _wip_helper(WIP_CHECK, pulls=full, env={"ROUTE": "true"})
	assert "rc=1 reason=priority_exempt" in route.stdout
	custom = _wip_helper(WIP_CHECK, pulls=full, env={"LABELS": '["hotfix"]', "PIPELINE_WIP_CAP_EXEMPT_LABELS": "x, hotfix"})
	assert "rc=1 reason=priority_exempt" in custom.stdout
	# An ordinary heal issue, a quoted marker and an unlabelled marker are held.
	for labels, body in (('["ai:workflow-heal"]', "<!-- workflow-failure-heal:fp=abc -->\n\ntext"),
		('["ai:workflow-heal"]', "intro\n<!-- workflow-failure-heal:red-main-group=" + "a" * 64 + " -->"),
		('["ai:awaiting-approval"]', RED_MAIN_HEAL_BODY)):
		held = _wip_helper(WIP_CHECK, pulls=full, env={"LABELS": labels, "BODY": body})
		assert "rc=0 reason=cap_reached" in held.stdout, (labels, body)


def test_wip_cap_fails_open_on_every_read_error() -> None:
	for env, pulls, implementing in (({"PULLS_FAIL": "true"}, _pulls(1, 2), []),
		({"IMPLEMENTING_FAIL": "true"}, _pulls(1), []),
		({}, {"message": "bad"}, []),
		({}, _pulls(1), {"message": "bad"}),
		({}, _pulls(*range(1, 101)), [])):
		result = _wip_helper(WIP_CHECK, pulls=pulls, implementing=implementing, env=env)
		assert "rc=1 reason=in_flight_lookup_failed" in result.stdout, (env, result.stdout)
	invalid = _wip_helper('pipeline_wip_cap_hold_check "own er/repo" 123 "[]"; echo "rc=$? reason=${PIPELINE_WIP_HOLD_REASON}"',
		pulls=_pulls(1, 2))
	assert "rc=1 reason=input_invalid" in invalid.stdout and _wip_calls(invalid) == []


def test_wip_cap_one_read_per_process_and_one_slot_per_approval() -> None:
	snippet = ('for n in 201 202 203; do if pipeline_wip_cap_hold_check owner/repo "${n}" "[]"; then echo "held[${n}]"; '
		'else echo "pass[${n}]"; pipeline_wip_cap_note_start "${n}"; fi; done; pipeline_wip_cap_note_start 201; '
		'echo "set=${PIPELINE_WIP_IN_FLIGHT_CACHE}"')
	result = _wip_helper(snippet, pulls=_pulls(1), implementing=[], env={"PIPELINE_WIP_CAP": "3"})
	assert "pass[201]" in result.stdout and "pass[202]" in result.stdout and "held[203]" in result.stdout
	assert "set=[1,201,202]" in result.stdout
	# pulls + ai:implementing + one cached (failed) held-queue GraphQL read.
	assert len(_wip_calls(result)) == 3


def test_wip_cap_note_start_is_a_no_op_without_a_read() -> None:
	result = _run_helper('pipeline_wip_cap_note_start 5; pipeline_wip_cap_note_start x; echo "set=[${PIPELINE_WIP_IN_FLIGHT_CACHE}] rc=$?"')
	assert "set=[] rc=0" in result.stdout


def test_wip_cap_step_holds_the_approval_and_comments_once() -> None:
	env = {"PIPELINE_WIP_CAP": "2", "PULLS_RESPONSE": json.dumps(_pulls(1, 2))}
	result = _run_step(extra_env=env)
	assert result["approvals"] == [], result
	assert "auto_approve_hold_reason=pipeline_wip_cap" in result["output"]
	assert "AI_PHASE_GATE_V1 phase=plan gate=auto_approve reason=pipeline_wip_cap outcome=defer issue=123" in result["stdout"]
	assert "work-in-progress cap" in result["summary"]
	holds = [entry for entry in result["posts"] if WIP_MARKER in entry]
	assert len(holds) == 1 and "cap 2" in holds[0]
	repeat = _run_step(extra_env=env, comments=[{"id": 5, "created_at": "2026-12-02T00:00:00Z",
		"author_association": "OWNER", "user": {"login": "maintainer"}, "body": "held\n\n" + WIP_MARKER}])
	assert repeat["approvals"] == [] and [entry for entry in repeat["posts"] if WIP_MARKER in entry] == []


def test_wip_cap_step_approves_with_a_free_slot_when_off_and_without_the_staged_helper() -> None:
	free = _run_step(extra_env={"PIPELINE_WIP_CAP": "2", "PULLS_RESPONSE": json.dumps(_pulls(1))})
	assert len(free["approvals"]) == 1 and "reason=slot_free" in free["stdout"]
	off = _run_step(extra_env={"PULLS_RESPONSE": json.dumps(_pulls(1, 2, 3))})
	assert len(off["approvals"]) == 1 and "reason=disabled" in off["stdout"]
	unstaged = _run_step(staged=False, extra_env={"PIPELINE_WIP_CAP": "2", "PULLS_RESPONSE": json.dumps(_pulls(1, 2))})
	assert len(unstaged["approvals"]) == 1 and "PIPELINE_WIP_CAP outcome" not in unstaged["stdout"]


def test_wip_cap_step_red_base_hold_runs_first() -> None:
	result = _run_step(runs=RED_RUNS, heal=[_heal_issue()],
		extra_env={"PIPELINE_WIP_CAP": "2", "PULLS_RESPONSE": json.dumps(_pulls(1, 2))})
	assert "auto_approve_hold_reason=base_ci_red" in result["output"]
	assert "PIPELINE_WIP_CAP outcome" not in result["stdout"]


def _run_poller_wip_gate(snippet: str, *, pulls: list, details: dict, env: dict | None = None, helper_mode: str = "copy",
	extra_signatures: tuple = (), guard_output: str | None = None) -> dict:
	poller = POLLER.read_text(encoding="utf-8")
	functions = "\n".join(_extract_bash_function(poller, signature)
		for signature in (*POLLER_GATE_SIGNATURES, "_plan_wip_cap_gate()\n{", *extra_signatures))
	with tempfile.TemporaryDirectory() as workdir:
		tmp = Path(workdir)
		scripts = tmp / "scripts"
		scripts.mkdir()
		if guard_output is not None:
			# Fake automation-path guard next to the sourced poller functions.
			(scripts / "files_touched_scope_guard.py").write_text(f"print({guard_output!r})\n", encoding="utf-8")
		(scripts / "poller_fns.sh").write_text('declare -gA RED_BASE_HEALTH_CACHE=()\n_RED_BASE_GATE_HELPER_STATE=""\n'
			+ functions, encoding="utf-8")
		if helper_mode == "copy":
			shutil.copy(HELPER, scripts / "plan_base_ci_gate.sh")
		elif helper_mode == "old":
			(scripts / "plan_base_ci_gate.sh").write_text(
				"red_base_approval_hold_check() { return 1; }\n_red_base_hold_flag_on() { return 0; }\n_red_base_hold_log() { :; }\n",
				encoding="utf-8")
		call_log = tmp / "calls"
		script = ("set -euo pipefail\n" + GH_STUB + f'source "{scripts / "poller_fns.sh"}"\n'
			+ 'gate() { if _plan_wip_cap_gate "$1" "${DETAILS}" ai:awaiting-approval; then echo "rc[$1]=0"; '
			+ 'pipeline_wip_cap_note_start "$1" 2>/dev/null || true; else echo "rc[$1]=1"; fi; }\n' + snippet + "\n")
		run_env = os.environ.copy()
		for name in ("BASH_ENV", "ENV", "PIPELINE_WIP_CAP", "PIPELINE_WIP_CAP_EXEMPT_LABELS", "WIP_HELD_PLAN_MAX_AGE_HOURS"):
			run_env.pop(name, None)
		run_env.update({"CALL_LOG": str(call_log), "POST_LOG": str(tmp / "posts"), "PULLS_RESPONSE": json.dumps(pulls),
			"DETAILS": json.dumps(details), "GITHUB_REPOSITORY": "owner/repo", "PLAN_BASE_CI_GATE_STAGED": "true",
			"PIPELINE_WIP_CAP": "2"})
		run_env.update(env or {})
		result = subprocess.run(["bash", "-c", script], env=run_env, text=True, capture_output=True, check=True)
		return {"stdout": result.stdout, "calls": call_log.read_text(encoding="utf-8").splitlines() if call_log.exists() else []}


def test_poller_wip_gate_holds_releases_in_order_and_reads_once() -> None:
	details = {"601": {"labels": ["ai:awaiting-approval"], "body": "x"},
		"602": {"labels": [{"name": "ai:awaiting-approval"}], "body": "y"},
		"603": {"labels": ["ai:workflow-heal"], "body": RED_MAIN_HEAL_BODY},
		"604": {"labels": ["ai:awaiting-approval"]}}
	result = _run_poller_wip_gate("gate 601\ngate 602\ngate 603\ngate 604", pulls=_pulls(1), details=details)
	out = result["stdout"]
	assert "rc[601]=0" in out and "rc[602]=1" in out and "rc[603]=0" in out and "rc[604]=1" in out
	assert ("AI_PHASE_GATE_V1 phase=stall_recovery gate=auto_approve reason=pipeline_wip_cap outcome=hold issue=602 "
		"in_flight=2 cap=2") in out
	assert "STALL_SKIP issue=602 reason=pipeline_wip_cap_hold phase=ai:awaiting-approval action=none" in out
	assert len([call for call in result["calls"] if "/pulls?" in call]) == 1
	assert len([call for call in result["calls"] if "labels=ai:implementing" in call]) == 1
	# #11447: the effective exempt list is logged once per poller process.
	assert out.count("PIPELINE_WIP_CAP_EXEMPT ") == 1, out


def test_poller_wip_gate_fails_open_without_a_usable_helper() -> None:
	details = {"601": {"labels": ["ai:awaiting-approval"]}}
	for mode in ("missing", "old"):
		result = _run_poller_wip_gate("gate 601", pulls=_pulls(1, 2, 3), details=details, helper_mode=mode)
		assert "rc[601]=0" in result["stdout"], mode
		assert result["calls"] == []


def SECURITY_FOLLOWUP_BODY(pr: object, *, extra_lines: tuple = (), first: str | None = None) -> str:
	"""The consolidated security-audit follow-up header (scripts/security_audit.sh), #11356."""
	lines = [first] if first is not None else []
	lines += ["<!-- ai:security-finding:abc123 -->", "<!-- ai:security-finding:def456 -->", "Refs #1", "",
		"Generated by `.github/workflows/security-audit.yml`.", "", f"- Pull request: #{pr}",
		"- Audited head: `" + "a" * 40 + "`", "- Integration branch: `ai/issue-11135`", *extra_lines, "", "## Findings",
		"", "Finding text."]
	return "\n".join(lines)


# PR #11139 has head ai/issue-11135: the PR number and the issue number differ.
SECURITY_PR_ROW = {"number": 11139, "head": {"ref": "ai/issue-11135", "repo": {"full_name": "owner/repo"}}}
SECURITY_LABELS = '["ai:security","ai:awaiting-approval"]'


def test_wip_cap_security_followup_of_open_pr_is_not_held() -> None:
	"""#11356: a security follow-up of an open pull request finishes in-flight work and is never held."""
	result = _wip_helper(WIP_CHECK, pulls=_pulls(1, 2, extra=[SECURITY_PR_ROW]),
		env={"LABELS": SECURITY_LABELS, "BODY": SECURITY_FOLLOWUP_BODY(11139)})
	assert "rc=1 reason=security_followup_of_in_flight_pr in_flight=3 cap=2" in result.stdout, result.stdout
	assert ("PIPELINE_WIP_CAP outcome=pass issue=123 in_flight=3 cap=2 reason=security_followup_of_in_flight_pr"
		in result.stdout)
	# No GraphQL queue read and no ai:implementing read (the pulls alone reach the cap).
	assert _wip_calls(result) == ["api repos/owner/repo/pulls?state=open&per_page=100"]
	# CRLF bodies parse the same way.
	crlf = _wip_helper(WIP_CHECK, pulls=_pulls(1, 2, extra=[SECURITY_PR_ROW]),
		env={"LABELS": SECURITY_LABELS, "BODY": SECURITY_FOLLOWUP_BODY(11139).replace("\n", "\r\n")})
	assert "rc=1 reason=security_followup_of_in_flight_pr" in crlf.stdout, crlf.stdout
	# Finding prose after `## Findings` is not part of the header and is not scanned.
	prose = _wip_helper(WIP_CHECK, pulls=_pulls(1, 2, extra=[SECURITY_PR_ROW]),
		env={"LABELS": SECURITY_LABELS,
			"BODY": SECURITY_FOLLOWUP_BODY(11139) + "\n- Pull request: #11140 already fixes this\n- Pull request: see above"})
	assert "rc=1 reason=security_followup_of_in_flight_pr" in prose.stdout, prose.stdout


def test_wip_cap_security_followup_fails_closed() -> None:
	pulls = _pulls(1, 2, extra=[SECURITY_PR_ROW])
	fork_row = {"number": 11139, "head": {"ref": "ai/issue-11135", "repo": {"full_name": "fork/repo"}}}
	cases = (
		("pr_not_open", pulls, SECURITY_LABELS, SECURITY_FOLLOWUP_BODY(11140), ""),
		("no_label", pulls, '["ai:awaiting-approval"]', SECURITY_FOLLOWUP_BODY(11139), ""),
		("marker_not_first", pulls, SECURITY_LABELS, SECURITY_FOLLOWUP_BODY(11139, first="intro"), ""),
		("no_pr_line", pulls, SECURITY_LABELS, SECURITY_FOLLOWUP_BODY(11139).replace("- Pull request: #11139\n", ""), ""),
		("pr_not_a_number", pulls, SECURITY_LABELS, SECURITY_FOLLOWUP_BODY("abc"), ""),
		("two_pr_lines", pulls, SECURITY_LABELS, SECURITY_FOLLOWUP_BODY(11139, extra_lines=("- Pull request: #11140",)), ""),
		("fork_pr", _pulls(1, 2, extra=[fork_row]), SECURITY_LABELS, SECURITY_FOLLOWUP_BODY(11139), ""),
		("cache_preset", pulls, SECURITY_LABELS, SECURITY_FOLLOWUP_BODY(11139), "PIPELINE_WIP_IN_FLIGHT_CACHE='[1,2,3]'; "),
		("issue_number_not_pr", pulls, SECURITY_LABELS, SECURITY_FOLLOWUP_BODY(11135), ""),
		("empty_body", pulls, SECURITY_LABELS, "", ""),
		("pr_line_only_after_findings", pulls, SECURITY_LABELS,
			SECURITY_FOLLOWUP_BODY(11139).replace("- Pull request: #11139\n", "") + "\n- Pull request: #11139", ""),
	)
	for name, case_pulls, labels, body, prefix in cases:
		result = _wip_helper(prefix + WIP_CHECK, pulls=case_pulls, env={"LABELS": labels, "BODY": body})
		assert "rc=0 reason=cap_reached" in result.stdout, (name, result.stdout)
		assert "security_followup_of_in_flight_pr" not in result.stdout, name


def test_wip_cap_security_followup_needs_a_successful_listing() -> None:
	"""A failed or truncated pulls read keeps the existing fail-open reason; the exemption never fires."""
	env = {"LABELS": SECURITY_LABELS, "BODY": SECURITY_FOLLOWUP_BODY(11139)}
	for extra_env, pulls in (({"PULLS_FAIL": "true"}, _pulls(1, 2, extra=[SECURITY_PR_ROW])),
		({}, _pulls(*range(1, 100), extra=[SECURITY_PR_ROW]))):
		result = _wip_helper(WIP_CHECK, pulls=pulls, env={**env, **extra_env})
		assert "rc=1 reason=in_flight_lookup_failed" in result.stdout, (extra_env, result.stdout)
		assert "security_followup_of_in_flight_pr" not in result.stdout


def test_poller_wip_gate_passes_security_followup_of_open_pr() -> None:
	details = {"611": {"labels": [{"name": "ai:security"}, "ai:awaiting-approval"], "body": SECURITY_FOLLOWUP_BODY(11139)},
		"612": {"labels": ["ai:awaiting-approval"], "body": SECURITY_FOLLOWUP_BODY(11139)}}
	result = _run_poller_wip_gate("gate 611\ngate 612", pulls=_pulls(1, 2, extra=[SECURITY_PR_ROW]), details=details)
	out = result["stdout"]
	assert "rc[611]=0" in out, out
	assert "reason=security_followup_of_in_flight_pr" in out
	assert "STALL_SKIP issue=611" not in out
	# Without the ai:security label the same body is held.
	assert "rc[612]=1" in out and "STALL_SKIP issue=612" in out


# --- #12469: follow-ups that only finish an open pull request ----------------


def ROUTED_FOLLOWUP_BODY(pr: object, *, blocking: object = 1, followup_pr: object = None, head: str = "ai/issue-11135",
	target_line: bool = True, extra_route: bool = False, followup: bool = True, prepended: bool = False) -> str:
	"""A review-unreachable findings issue routed onto PR ``pr``'s head branch.

	The default layout mirrors the create branch of scripts/review_apply_fixes.sh;
	``prepended`` mirrors _routed_body in scripts/dependency_wait_resume.py.
	"""
	route = [f"- **Target branch:** `{head}`"] if target_line else []
	route.append(f"<!-- AI_REVIEW_UNREACHABLE_ROUTE pr={pr} route=pr_branch blocking={blocking} -->")
	excerpt = ["### Finding", "", "Reviewer excerpt."]
	if extra_route:
		excerpt.append(f"<!-- AI_REVIEW_UNREACHABLE_ROUTE pr={pr} route=pr_branch blocking={blocking} -->")
	tail = [f"<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr={followup_pr if followup_pr is not None else pr} -->"] if followup else []
	if prepended:
		lines = [f"This follow-up holds {blocking} finding(s) that keep PR #{pr} blocked.", "", *route, "",
			"Review findings the editor could not reach.", "", "Refs #1", f"PR: https://github.com/owner/repo/pull/{pr}",
			"", *excerpt, "", *tail]
	else:
		lines = ["Review findings the editor could not reach.", "", f"These keep PR #{pr} blocked, so fix them on its branch.",
			*route, "", "Refs #1", f"PR: https://github.com/owner/repo/pull/{pr}", "", *excerpt, "", *tail]
	return "\n".join(lines)


def TRIAGE_BODY(pr: object, *, first: str | None = None, extra_pr: object = None, base: str | None = None,
	fenced: bool = False) -> str:
	"""The check-failure triage header (scripts/check_failure_triage.sh)."""
	lines = [first if first is not None else "<!-- check-failure-triage:fp=" + "b" * 64 + " -->",
		"<!-- check-failure-triage:gen=1 -->", "<!-- check-failure-triage:root=" + "b" * 64 + " -->"]
	if not fenced:
		lines.append(f"<!-- check-failure-triage:pr={pr} -->")
	if extra_pr is not None:
		lines.append(f"<!-- check-failure-triage:pr={extra_pr} -->")
	if base is not None:
		lines.append(f"<!-- check-failure-triage:base={base} -->")
	lines += ["", "A required check failed on the pull request.", "", "Details."]
	if fenced:
		lines += ["", "```", f"<!-- check-failure-triage:pr={pr} -->", "```"]
	return "\n".join(lines)


INTEGRATION_PR_ROW = {"number": 11261, "head": {"ref": "orchestrator/project-9", "repo": {"full_name": "owner/repo"}}}
TRIAGE_LABELS = '["ai:check-triage","ai:awaiting-approval"]'


def test_wip_cap_routed_review_followup_of_open_pr_is_not_held() -> None:
	"""#12469: a blocking review follow-up routed onto an open PR's branch is never held by the cap."""
	pulls = _pulls(1, 2, extra=[SECURITY_PR_ROW])
	result = _wip_helper(WIP_CHECK, pulls=pulls, env={"LABELS": '["ai:clarification"]', "BODY": ROUTED_FOLLOWUP_BODY(11139)})
	assert "rc=1 reason=followup_of_in_flight_pr in_flight=3 cap=2" in result.stdout, result.stdout
	assert "PIPELINE_WIP_CAP outcome=pass issue=123 in_flight=3 cap=2 reason=followup_of_in_flight_pr" in result.stdout
	# Only the pulls read: no GraphQL queue read.
	assert _wip_calls(result) == ["api repos/owner/repo/pulls?state=open&per_page=100"]
	for name, body in (("crlf", ROUTED_FOLLOWUP_BODY(11139).replace("\n", "\r\n")),
		("prepended", ROUTED_FOLLOWUP_BODY(11139, prepended=True)),
		("blocking_2", ROUTED_FOLLOWUP_BODY(11139, blocking=2))):
		case = _wip_helper(WIP_CHECK, pulls=pulls, env={"LABELS": "[]", "BODY": body})
		assert "rc=1 reason=followup_of_in_flight_pr" in case.stdout, (name, case.stdout)


def test_wip_cap_check_triage_followup_of_open_pr_is_not_held() -> None:
	"""#12469: a check-failure triage issue of an open integration PR is never held by the cap."""
	pulls = _pulls(1, 2, extra=[INTEGRATION_PR_ROW])
	result = _wip_helper(WIP_CHECK, pulls=pulls, env={"LABELS": TRIAGE_LABELS, "BODY": TRIAGE_BODY(11261)})
	assert "rc=1 reason=followup_of_in_flight_pr in_flight=2 cap=2" in result.stdout, result.stdout
	assert _wip_calls(result) == ["api repos/owner/repo/pulls?state=open&per_page=100"]
	# The resolver turns CRLF into LF before its header fullmatch
	# (scripts/resolve_integration_ref.sh), so a CRLF triage body passes too.
	crlf = _wip_helper(WIP_CHECK, pulls=pulls,
		env={"LABELS": TRIAGE_LABELS, "BODY": TRIAGE_BODY(11261).replace("\n", "\r\n")})
	assert "rc=1 reason=followup_of_in_flight_pr" in crlf.stdout, crlf.stdout


def test_wip_cap_inflight_followup_fails_closed() -> None:
	pulls = _pulls(1, 2, extra=[SECURITY_PR_ROW, INTEGRATION_PR_ROW])
	fork_row = {"number": 11139, "head": {"ref": "ai/issue-11135", "repo": {"full_name": "fork/repo"}}}
	fork_pulls = _pulls(1, 2, extra=[fork_row])
	cases = (
		("blocking_zero", pulls, "[]", ROUTED_FOLLOWUP_BODY(11139, blocking=0), ""),
		("blocking_double_zero", pulls, "[]", ROUTED_FOLLOWUP_BODY(11139, blocking="00"), ""),
		("routed_pr_not_open", pulls, "[]", ROUTED_FOLLOWUP_BODY(11140), ""),
		("routed_fork_pr", fork_pulls, "[]", ROUTED_FOLLOWUP_BODY(11139), ""),
		("two_route_markers", pulls, "[]", ROUTED_FOLLOWUP_BODY(11139, extra_route=True), ""),
		("no_target_line", pulls, "[]", ROUTED_FOLLOWUP_BODY(11139, target_line=False), ""),
		("followup_other_pr", pulls, "[]", ROUTED_FOLLOWUP_BODY(11139, followup_pr=11140), ""),
		("followup_missing", pulls, "[]", ROUTED_FOLLOWUP_BODY(11139, followup=False), ""),
		("route_marker_mid_line", pulls, "[]", ROUTED_FOLLOWUP_BODY(11139).replace(
			"<!-- AI_REVIEW_UNREACHABLE_ROUTE", "quoted <!-- AI_REVIEW_UNREACHABLE_ROUTE"), ""),
		("routed_cache_preset", pulls, "[]", ROUTED_FOLLOWUP_BODY(11139), "PIPELINE_WIP_IN_FLIGHT_CACHE='[1,2,3]'; "),
		("triage_no_label", pulls, '["ai:awaiting-approval"]', TRIAGE_BODY(11261), ""),
		("triage_bad_first_line", pulls, TRIAGE_LABELS, TRIAGE_BODY(11261, first="intro"), ""),
		("triage_two_pr_markers", pulls, TRIAGE_LABELS, TRIAGE_BODY(11261, extra_pr=11139), ""),
		("triage_pr_not_open", pulls, TRIAGE_LABELS, TRIAGE_BODY(11262), ""),
		("triage_base_keyed", pulls, TRIAGE_LABELS, TRIAGE_BODY(11261, base="main"), ""),
		("triage_bad_gen_line", pulls, TRIAGE_LABELS, TRIAGE_BODY(11261).replace("gen=1 ", "gen=x "), ""),
		("triage_bad_root_line", pulls, TRIAGE_LABELS,
			TRIAGE_BODY(11261).replace("check-failure-triage:root=", "check-failure-triage:root=Z"), ""),
		("triage_padded_pr_line", pulls, TRIAGE_LABELS,
			TRIAGE_BODY(11261).replace("<!-- check-failure-triage:pr=", "  <!-- check-failure-triage:pr="), ""),
		("triage_pr_marker_only_fenced", pulls, TRIAGE_LABELS, TRIAGE_BODY(11261, fenced=True), ""),
		("triage_issue_number_not_pr", pulls, TRIAGE_LABELS, TRIAGE_BODY(11135), ""),
		("triage_cache_preset", pulls, TRIAGE_LABELS, TRIAGE_BODY(11261), "PIPELINE_WIP_IN_FLIGHT_CACHE='[1,2,3]'; "),
		("empty_body", pulls, TRIAGE_LABELS, "", ""),
	)
	for name, case_pulls, labels, body, prefix in cases:
		result = _wip_helper(prefix + WIP_CHECK, pulls=case_pulls, env={"LABELS": labels, "BODY": body})
		assert "rc=0 reason=cap_reached" in result.stdout, (name, result.stdout)
		assert "followup_of_in_flight_pr" not in result.stdout, name
	# A failed or truncated pulls read keeps the existing fail-open reason.
	for extra_env, case_pulls in (({"PULLS_FAIL": "true"}, pulls), ({}, _pulls(*range(1, 100), extra=[SECURITY_PR_ROW]))):
		result = _wip_helper(WIP_CHECK, pulls=case_pulls,
			env={"LABELS": "[]", "BODY": ROUTED_FOLLOWUP_BODY(11139), **extra_env})
		assert "rc=1 reason=in_flight_lookup_failed" in result.stdout, (extra_env, result.stdout)
		assert "followup_of_in_flight_pr" not in result.stdout


def test_poller_wip_gate_passes_inflight_followup_of_open_pr() -> None:
	details = {"621": {"labels": ["ai:clarification", "ai:awaiting-approval"], "body": ROUTED_FOLLOWUP_BODY(11139)},
		"622": {"labels": [{"name": "ai:check-triage"}, "ai:awaiting-approval"], "body": TRIAGE_BODY(11261)},
		"623": {"labels": ["ai:awaiting-approval"], "body": TRIAGE_BODY(11261)}}
	result = _run_poller_wip_gate("gate 621\ngate 622\ngate 623",
		pulls=_pulls(1, 2, extra=[SECURITY_PR_ROW, INTEGRATION_PR_ROW]), details=details)
	out = result["stdout"]
	assert "rc[621]=0" in out and "rc[622]=0" in out, out
	assert "reason=followup_of_in_flight_pr" in out
	assert "STALL_SKIP issue=621" not in out and "STALL_SKIP issue=622" not in out
	# Without the ai:check-triage label the same triage body is held.
	assert "rc[623]=1" in out and "STALL_SKIP issue=623" in out


def test_wip_cap_priority_label_is_exempt_by_default() -> None:
	# #11390: ai:priority (the merge-train priority label, #10048) is in the
	# default exempt list, so a pipeline-queue fix is never held by the cap.
	full = _pulls(1, 2, 3)
	exempt = _wip_helper(WIP_CHECK, pulls=full, env={"LABELS": '["ai:priority"]'})
	assert "rc=1 reason=priority_exempt" in exempt.stdout
	assert "PIPELINE_WIP_CAP outcome=skipped issue=123 in_flight=unknown cap=2 reason=priority_exempt" in exempt.stdout
	assert _wip_calls(exempt) == []
	# Whitespace or commas only still mean the default.
	blank = _wip_helper(WIP_CHECK, pulls=full, env={"LABELS": '["ai:priority"]', "PIPELINE_WIP_CAP_EXEMPT_LABELS": " , "})
	assert "rc=1 reason=priority_exempt" in blank.stdout
	assert "PIPELINE_WIP_CAP_EXEMPT effective=ai:comprehensive-test-pending,ai:priority source=default" in blank.stdout


def test_wip_cap_priority_label_is_always_exempt() -> None:
	# #11447: a set PIPELINE_WIP_CAP_EXEMPT_LABELS replaces only the default
	# list; ai:priority is always exempt and PIPELINE_WIP_CAP=0 is the only
	# off switch.
	full = _pulls(1, 2, 3)
	override = _wip_helper(WIP_CHECK, pulls=full,
		env={"LABELS": '["ai:priority"]', "PIPELINE_WIP_CAP_EXEMPT_LABELS": "ai:comprehensive-test-pending"})
	assert "rc=1 reason=priority_exempt" in override.stdout, override.stdout
	assert _wip_calls(override) == []
	assert "PIPELINE_WIP_CAP_EXEMPT effective=ai:comprehensive-test-pending,ai:priority source=var" in override.stdout
	# The variable still lists its own labels.
	release = _wip_helper(WIP_CHECK, pulls=full,
		env={"LABELS": '["ai:comprehensive-test-pending"]', "PIPELINE_WIP_CAP_EXEMPT_LABELS": "ai:comprehensive-test-pending"})
	assert "rc=1 reason=priority_exempt" in release.stdout
	# Empty variable: the default applies, without a duplicate ai:priority.
	empty = _wip_helper(WIP_CHECK, pulls=full,
		env={"LABELS": '["ai:comprehensive-test-pending"]', "PIPELINE_WIP_CAP_EXEMPT_LABELS": ""})
	assert "rc=1 reason=priority_exempt" in empty.stdout
	assert "PIPELINE_WIP_CAP_EXEMPT effective=ai:comprehensive-test-pending,ai:priority source=default\n" in empty.stdout
	# The variable set to the default text (the workflows pass it when unset).
	same = _wip_helper(WIP_CHECK, pulls=full, env={"LABELS": '["ai:priority"]',
		"PIPELINE_WIP_CAP_EXEMPT_LABELS": " ai:priority , ai:comprehensive-test-pending "})
	assert "rc=1 reason=priority_exempt" in same.stdout
	assert "PIPELINE_WIP_CAP_EXEMPT effective=ai:priority,ai:comprehensive-test-pending source=default" in same.stdout
	# An unrelated label is still held.
	unrelated = _wip_helper(WIP_CHECK, pulls=full,
		env={"LABELS": '["hotfix"]', "PIPELINE_WIP_CAP_EXEMPT_LABELS": "ai:comprehensive-test-pending"})
	assert "rc=0 reason=cap_reached" in unrelated.stdout
	# PIPELINE_WIP_CAP=0 still disables the cap, before any exempt-list log.
	off = _wip_helper(WIP_CHECK, pulls=full, env={"LABELS": '["ai:priority"]', "PIPELINE_WIP_CAP": "0",
		"PIPELINE_WIP_CAP_EXEMPT_LABELS": "ai:comprehensive-test-pending"})
	assert "rc=1 reason=disabled" in off.stdout and _wip_calls(off) == []
	assert "PIPELINE_WIP_CAP_EXEMPT" not in off.stdout
	# Control characters in the variable never reach the log line.
	forged = _wip_helper(WIP_CHECK, pulls=full,
		env={"LABELS": '["ai:priority"]', "PIPELINE_WIP_CAP_EXEMPT_LABELS": "x\n::error::forged"})
	assert "\n::error::forged" not in forged.stdout
	assert "PIPELINE_WIP_CAP_EXEMPT effective=x::error::forged,ai:priority source=var" in forged.stdout
	# The list is logged once per process.
	twice = _wip_helper(WIP_CHECK + "; " + WIP_CHECK, pulls=full,
		env={"LABELS": '["ai:priority"]', "PIPELINE_WIP_CAP_EXEMPT_LABELS": "ai:comprehensive-test-pending"})
	assert twice.stdout.count("PIPELINE_WIP_CAP_EXEMPT ") == 1
	assert twice.stdout.count("reason=priority_exempt in_flight") == 2


def test_wip_cap_wiring() -> None:
	poller = POLLER.read_text(encoding="utf-8")
	gate = _extract_bash_function(poller, "_plan_auto_approval_gate()\n{")
	wip_check = ('if ! _plan_wip_cap_gate "${issue_num}" "${details_map_json}" "${phase}" "${comments_json}" defer; then\n'
		'    gate_wip_hold="true"\n')
	assert wip_check in gate
	# #11006 review: an already-marked plan skips the later gates; only ai:awaiting-approval is marked.
	assert gate.index(wip_check) < gate.index('pipeline_wip_cap_hold_marked "${comments_json}"') < gate.index("unblock_trusted_login")
	assert '[ "${gate_decision}" = "approve" ] && [ "${phase}" = "ai:awaiting-approval" ]' in gate
	assert gate.index("_plan_red_base_gate \"${issue_num}\"") < gate.index(wip_check) < gate.index("unblock_trusted_login")
	# #11006 review: a cap hold skips the grant write and posts the marker only after the later gates approve.
	assert '[ "${gate_wip_hold}" != "true" ] && [ "${gate_decision}" = "approve" ]' in gate
	deferred = gate.index('if [ "${gate_wip_hold}" = "true" ]; then')
	assert gate.index('rm -f "${gate_plan_file}"') < deferred < gate.index("HEAL_TEST_ONLY_GATE_MARKER:-}")
	assert gate.count('pipeline_wip_cap_hold_comment "${GITHUB_REPOSITORY:-}"') == 1
	assert deferred < gate.index('pipeline_wip_cap_hold_comment "${GITHUB_REPOSITORY:-}"')
	note = ('pipeline_wip_cap_note_start "${issue_num}"\n  fi\n  if [ "${gate_decision}" = "approve" ]; then\n    return 0')
	assert gate.count(note) == 1 and gate.count("\n    return 0\n") == 1
	assert 'PIPELINE_WIP_CAP="${PIPELINE_WIP_CAP-}"' in poller
	assert 'PIPELINE_WIP_CAP_EXEMPT_LABELS="${PIPELINE_WIP_CAP_EXEMPT_LABELS:-ai:comprehensive-test-pending,ai:priority}"' in poller
	cap_env = "PIPELINE_WIP_CAP: ${{ vars.PIPELINE_WIP_CAP || '' }}"
	labels_env = "PIPELINE_WIP_CAP_EXEMPT_LABELS: ${{ vars.PIPELINE_WIP_CAP_EXEMPT_LABELS || 'ai:comprehensive-test-pending,ai:priority' }}"
	poll_workflow = POLL_WF.read_text(encoding="utf-8")
	assert poll_workflow.count(cap_env) == 5 and poll_workflow.count(labels_env) == 5
	env = _step("Auto-approve clear plan")["env"]
	assert env["PIPELINE_WIP_CAP"] == "${{ vars.PIPELINE_WIP_CAP || '' }}"
	assert env["PIPELINE_WIP_CAP_EXEMPT_LABELS"] == "${{ vars.PIPELINE_WIP_CAP_EXEMPT_LABELS || 'ai:comprehensive-test-pending,ai:priority' }}"
	run = _step("Auto-approve clear plan")["run"]
	# The resolution block (#11006) names the function earlier; pin the call itself.
	assert (run.index("red_base_approval_hold_comment") < run.index('pipeline_wip_cap_hold_check "${PLAN_STEP_REPO}"')
		< run.index("sleep 3"))
	notify = _step("Telegram plan notification")["run"]
	assert 'elif [ "${PLAN_AUTO_APPROVE_HOLD_REASON:-}" = "pipeline_wip_cap" ]; then' in notify


# --- #11006: helper resolution, FIFO queue, release-blocker exemption --------


HELPER_UNAVAILABLE = "AI_PHASE_GATE_V1 phase=plan gate=auto_approve reason=hold_helper_unavailable outcome=skipped"


def _gql_comment(body: str, created: str, *, cid: int = 1, assoc: str = "OWNER", login: str = "maintainer") -> dict:
	return {"databaseId": cid, "createdAt": created, "body": body, "authorAssociation": assoc, "author": {"login": login}}


def _held_node(number: int, marker_at: str, *, plan_at: str = "2026-12-09T00:00:00Z", marker_assoc: str = "OWNER",
	extra: tuple = (), labels: tuple | None = None) -> dict:
	comments = [_gql_comment(ORDINARY_PLAN, plan_at, cid=number * 10 + 1),
		_gql_comment("held\n\n" + WIP_MARKER, marker_at, cid=number * 10 + 2, assoc=marker_assoc), *extra]
	node = {"number": number, "comments": {"nodes": comments}}
	if labels is not None:
		node["labels"] = {"nodes": [{"name": name} for name in labels]}
	return node


def _rb_wait_node(waiting: int, dependency: int, *, repo: str = "owner/repo", labels: tuple = ("ai:workflow-heal",
	"ai:waiting-on-dependency"), author_assoc: str = "OWNER", marker_assoc: str = "OWNER",
	blocker_line: bool = True, since: object = "2026-01-01T06:00:00Z") -> dict:
	body = "Release blocker heal\n\n" + ("- **Blocker reason:** `release_gate_red`\n" if blocker_line else "")
	payload = json.dumps({"kind": "issue", "repo": repo, "number": dependency, "since": since, "source": "seed"})
	marker = f"Waiting on dependency: issue={repo}#{dependency}\n\n<!-- AI_DEPENDENCY_WAIT_V1 {payload} -->"
	return {"number": waiting, "body": body, "authorAssociation": author_assoc, "author": {"login": "maintainer"},
		"labels": {"nodes": [{"name": name} for name in labels]},
		"comments": {"nodes": [_gql_comment(marker, "2026-12-09T06:00:00Z", cid=waiting * 10 + 1, assoc=marker_assoc)]}}


def _gql(held: tuple = (), waiting: tuple = (), *, held_next: bool = False, waiting_next: bool = False) -> dict:
	return {"data": {"repository": {
		"held": {"pageInfo": {"hasNextPage": held_next}, "nodes": list(held)},
		"waiting": {"pageInfo": {"hasNextPage": waiting_next}, "nodes": list(waiting)}}}}


def _queue_helper(snippet: str, *, graphql: dict | str | None, pulls: list, cap: int = 2, env: dict | None = None,
	implementing: list | None = None) -> subprocess.CompletedProcess:
	run_env = {"PIPELINE_WIP_CAP": str(cap)}
	if graphql is not None:
		run_env["GRAPHQL_RESPONSE"] = graphql if isinstance(graphql, str) else json.dumps(graphql)
	run_env.update(env or {})
	return _wip_helper(snippet, pulls=pulls, implementing=implementing if implementing is not None else [], env=run_env)


def _wip_check_issue(issue: int) -> str:
	return (f'pipeline_wip_cap_hold_check owner/repo {issue} "[]"; echo "rc[{issue}]=$? reason=${{PIPELINE_WIP_HOLD_REASON}} '
		'queued=${PIPELINE_WIP_HOLD_QUEUED}"\n')


def test_auto_approve_sources_support_dir_helper_when_not_staged() -> None:
	env = {"PIPELINE_WIP_CAP": "2", "PULLS_RESPONSE": json.dumps(_pulls(1, 2))}
	result = _run_step(staged=False, copy_helper=False, support_dir_helper="copy", extra_env=env)
	assert result["approvals"] == [], result
	assert "PIPELINE_WIP_CAP outcome=held issue=123 in_flight=2 cap=2 reason=cap_reached" in result["stdout"]
	assert "RED_BASE_APPROVAL_HOLD outcome=pass issue=123" in result["stdout"]
	assert "auto_approve_hold_reason=pipeline_wip_cap" in result["output"]
	assert "hold_helper_unavailable" not in result["stdout"]
	assert len([entry for entry in result["posts"] if WIP_MARKER in entry]) == 1
	# SUPPORT_SCRIPTS_VERIFY=ref (a verified branch or tag) is accepted too.
	ref = _run_step(staged=False, copy_helper=False, support_dir_helper="copy", verify="ref", extra_env=env)
	assert ref["approvals"] == [] and "reason=cap_reached" in ref["stdout"]
	# A checkout copy is never sourced on the support-dir branch.
	checkout_only = _run_step(staged=False, copy_helper=True, support_dir_helper="none", extra_env=env)
	assert len(checkout_only["approvals"]) == 1 and "PIPELINE_WIP_CAP outcome" not in checkout_only["stdout"]
	assert f"{HELPER_UNAVAILABLE} staged=unset helper=absent" in checkout_only["stdout"]


def test_auto_approve_logs_hold_helper_unavailable() -> None:
	env = {"PIPELINE_WIP_CAP": "2", "PULLS_RESPONSE": json.dumps(_pulls(1, 2))}
	absent = _run_step(staged=False, copy_helper=False, extra_env=env)
	assert absent["approvals"] == [APPROVAL_POST], absent
	assert absent["stdout"].count(HELPER_UNAVAILABLE) == 1
	assert f"{HELPER_UNAVAILABLE} staged=unset helper=absent" in absent["stdout"]
	staged_false = _run_step(staged=False, copy_helper=False, extra_env=dict(env, PLAN_BASE_CI_GATE_STAGED="false"))
	assert f"{HELPER_UNAVAILABLE} staged=false helper=absent" in staged_false["stdout"]
	for mode, verify, state in (("symlink", "exact", "symlink"), ("broken", "exact", "source_failed"),
		("copy", "head_only", "unverified"), ("copy", "", "unverified"), ("none", "exact", "absent")):
		result = _run_step(staged=False, copy_helper=False, support_dir_helper=mode, verify=verify, extra_env=env)
		assert result["approvals"] == [APPROVAL_POST], (mode, verify, result)
		assert f"{HELPER_UNAVAILABLE} staged=unset helper={state}" in result["stdout"], (mode, verify)
		assert "PIPELINE_WIP_CAP outcome" not in result["stdout"]
	symlinked = _run_step(symlink_helper=True, extra_env=env)
	assert f"{HELPER_UNAVAILABLE} staged=true helper=symlink" in symlinked["stdout"]
	# A usable staged helper logs no diagnostic.
	staged = _run_step(extra_env=env)
	assert "hold_helper_unavailable" not in staged["stdout"] and staged["approvals"] == []


def test_wip_queue_free_slot_goes_to_oldest_held_issue() -> None:
	queue = _gql(held=(_held_node(302, "2026-12-09T02:00:00Z"), _held_node(301, "2026-12-09T01:00:00Z")))
	one_slot = _queue_helper(_wip_check_issue(302) + _wip_check_issue(301) + _wip_check_issue(303)
		+ 'pipeline_wip_cap_held_queue owner/repo\n', graphql=queue, pulls=_pulls(1))
	out = one_slot.stdout
	assert "rc[302]=0 reason=queue_waiting queued=1" in out, out
	assert "rc[301]=1 reason=slot_free" in out
	assert "rc[303]=0 reason=queue_waiting queued=2" in out
	assert "PIPELINE_WIP_CAP outcome=held issue=302 in_flight=1 cap=2 reason=queue_waiting" in out
	assert "301 2026-12-09T01:00:00Z\n302 2026-12-09T02:00:00Z\n" in out
	assert _wip_calls(one_slot).count("api graphql") == 1
	# In one poller process: the older hold takes the slot, then the cap is reached.
	loop = ('for n in 302 301 303; do if pipeline_wip_cap_hold_check owner/repo "${n}" "[]"; then '
		'echo "held[${n}]=${PIPELINE_WIP_HOLD_REASON}"; else echo "pass[${n}]"; pipeline_wip_cap_note_start "${n}"; fi; done')
	ordered = _queue_helper(loop, graphql=queue, pulls=_pulls(1))
	assert "held[302]=queue_waiting" in ordered.stdout and "pass[301]" in ordered.stdout
	assert "held[303]=cap_reached" in ordered.stdout
	two_slots = _queue_helper(loop, graphql=queue, pulls=_pulls(1), cap=3)
	assert "pass[302]" in two_slots.stdout and "pass[301]" in two_slots.stdout, two_slots.stdout
	assert "held[303]=cap_reached" in two_slots.stdout
	two_fresh = _queue_helper(_wip_check_issue(303), graphql=queue, pulls=_pulls(1), cap=3)
	assert "rc[303]=0 reason=queue_waiting queued=2" in two_fresh.stdout
	# Queue entries already in flight do not count as ahead.
	in_flight = _queue_helper(_wip_check_issue(303), graphql=queue, pulls=_pulls(301), cap=3)
	assert "rc[303]=1 reason=slot_free" in in_flight.stdout, in_flight.stdout
	# An untrusted marker, a marker followed by /approved, or a marker older than the plan is not queued.
	approved = _gql_comment("/approved", "2026-12-09T03:00:00Z", cid=9)
	quoted = _gql_comment("Plan text\n/approved", "2026-12-09T03:00:00Z", cid=8)
	not_queued = _gql(held=(_held_node(301, "2026-12-09T01:00:00Z", marker_assoc="NONE"),
		_held_node(302, "2026-12-09T02:00:00Z", extra=(approved,)),
		_held_node(304, "2026-12-08T02:00:00Z"),
		_held_node(305, "2026-12-09T02:00:00Z", extra=(quoted,))))
	listing = _queue_helper('pipeline_wip_cap_held_queue owner/repo; echo "rc=$?"', graphql=not_queued, pulls=_pulls(1))
	assert listing.stdout.split("CALLS_BEGIN")[0] == "305 2026-12-09T02:00:00Z\nrc=0\n", listing.stdout
	# GraphQL failure, errors or malformed JSON fail open (truncation: see the truncated-page test below).
	for kwargs in ({"graphql": queue, "env": {"GRAPHQL_FAIL": "true"}}, {"graphql": {"errors": [{"message": "x"}]}},
		{"graphql": "not json"}):
		failed = _queue_helper(_wip_check_issue(303) + 'pipeline_wip_cap_held_queue owner/repo; echo "queue_rc=$?"',
			pulls=_pulls(1), **kwargs)
		assert "rc[303]=1 reason=slot_free" in failed.stdout, (kwargs, failed.stdout)
		assert "queue_rc=1" in failed.stdout
		assert _wip_calls(failed).count("api graphql") == 1
		# The fallback is logged once (stderr notice), never as a PIPELINE_WIP_CAP line.
		assert failed.stderr.count("::notice::Work-in-progress cap queue read incomplete") == 1, (kwargs, failed.stderr)
	# A truncated waiting listing drops only the release-blocker exemption; the held queue still orders slots.
	waiting_cut = _queue_helper(_wip_check_issue(303), pulls=_pulls(1),
		graphql=_gql(held=(_held_node(301, "2026-12-09T01:00:00Z"),), waiting=(_rb_wait_node(900, 303),), waiting_next=True))
	assert "rc[303]=0 reason=queue_waiting queued=1" in waiting_cut.stdout, waiting_cut.stdout
	assert "unavailable=waiting" in waiting_cut.stderr


def test_wip_queue_truncated_held_page_is_a_lower_bound() -> None:
	"""#11006 review: past 100 held issues, the first page still holds a fresh plan behind the older holds it lists."""
	cut = _gql(held=(_held_node(301, "2026-12-09T01:00:00Z"), _held_node(302, "2026-12-09T02:00:00Z")), held_next=True)
	fresh_303 = ('pipeline_wip_cap_hold_check owner/repo 303 "[]" "" false true; '
		'echo "fresh[303]=$? reason=${PIPELINE_WIP_HOLD_REASON} queued=${PIPELINE_WIP_HOLD_QUEUED}"\n')
	snippet = (fresh_303 + _wip_check_issue(303) + _wip_check_issue(301) + _wip_check_issue(302)
		+ 'pipeline_wip_cap_held_queue owner/repo; echo "queue_rc=$?"')
	result = _queue_helper(snippet, graphql=cut, pulls=_pulls(1), cap=2)
	out = result.stdout
	assert "fresh[303]=0 reason=queue_waiting queued=2" in out, out
	# An issue missing from the page without the fresh flag may be an older hold past
	# the page (the poller's call), so it keeps the legacy decision, never held behind newer holds.
	assert "rc[303]=1 reason=slot_free" in out, out
	assert "rc[301]=1 reason=slot_free" in out and "rc[302]=0 reason=queue_waiting queued=1" in out, out
	# The plan step passes the fresh flag, so a fresh plan is held behind the visible holds.
	step = _run_step(extra_env={"PIPELINE_WIP_CAP": "3", "PULLS_RESPONSE": json.dumps(_pulls(1)),
		"GRAPHQL_RESPONSE": json.dumps(cut)})
	assert step["approvals"] == [] and "reason=queue_waiting" in step["stdout"], step
	# The listing itself stays unavailable, and the fallback is logged once.
	assert "queue_rc=1" in out
	assert result.stderr.count("::notice::Work-in-progress cap queue read incomplete") == 1
	assert "unavailable=held" in result.stderr
	assert _wip_calls(result).count("api graphql") == 1
	# Visible holds already in flight do not count, so a free slot still passes.
	free = _queue_helper(_wip_check_issue(303), graphql=cut, pulls=_pulls(301, 302), cap=3)
	assert "rc[303]=1 reason=slot_free" in free.stdout, free.stdout
	# A malformed held page (no nodes array) is not a partial queue: legacy decision.
	broken = {"data": {"repository": {"held": {"pageInfo": {"hasNextPage": True}, "nodes": None},
		"waiting": {"pageInfo": {"hasNextPage": False}, "nodes": []}}}}
	legacy = _queue_helper(_wip_check_issue(303), graphql=broken, pulls=_pulls(1), cap=2)
	assert "rc[303]=1 reason=slot_free" in legacy.stdout, legacy.stdout


def test_wip_cap_release_blocker_dependency_is_exempt() -> None:
	full = _pulls(1, 2)
	exempt = _queue_helper(WIP_CHECK, graphql=_gql(waiting=(_rb_wait_node(900, 123),)), pulls=full)
	assert "rc=1 reason=release_blocker_dependency" in exempt.stdout, exempt.stdout
	assert "PIPELINE_WIP_CAP outcome=skipped issue=123 in_flight=2 cap=2 reason=release_blocker_dependency" in exempt.stdout
	direct = _queue_helper('_pipeline_wip_cap_exempt "[]" "" false owner/repo 123; echo "exempt=$?"',
		graphql=_gql(waiting=(_rb_wait_node(900, 123),)), pulls=full)
	assert "exempt=0" in direct.stdout
	for node in (_rb_wait_node(900, 123, repo="other/repo"), _rb_wait_node(900, 123, marker_assoc="NONE"),
		_rb_wait_node(900, 123, blocker_line=False), _rb_wait_node(900, 123, labels=("ai:waiting-on-dependency",)),
		_rb_wait_node(900, 123, labels=("ai:workflow-heal",)), _rb_wait_node(900, 123, author_assoc="NONE"),
		_rb_wait_node(900, 124), _rb_wait_node(900, 123, since=None), _rb_wait_node(900, 123, since="2999-01-01T00:00:00Z"),
		_rb_wait_node(900, 123, since="not-a-time")):
		held = _queue_helper(WIP_CHECK, graphql=_gql(waiting=(node,)), pulls=full)
		assert "rc=0 reason=cap_reached" in held.stdout, (node, held.stdout)
	# Fractional seconds and a +00:00 offset are accepted, as in dependency_wait_resume.py.
	fractional = _queue_helper(WIP_CHECK, graphql=_gql(waiting=(_rb_wait_node(900, 123, since="2026-01-01T06:00:00.5+00:00"),)),
		pulls=full)
	assert "rc=1 reason=release_blocker_dependency" in fractional.stdout, fractional.stdout
	# A truncated held listing keeps the exemption.
	held_cut = _queue_helper(WIP_CHECK, graphql=_gql(waiting=(_rb_wait_node(900, 123),), held_next=True), pulls=full)
	assert "rc=1 reason=release_blocker_dependency" in held_cut.stdout and "unavailable=held" in held_cut.stderr
	# A newer invalid trusted marker hides an older valid one.
	node = _rb_wait_node(900, 123)
	node["comments"]["nodes"].append(_gql_comment("<!-- AI_DEPENDENCY_WAIT_V1 {bad} -->", "2026-12-09T07:00:00Z", cid=5))
	shadowed = _queue_helper(WIP_CHECK, graphql=_gql(waiting=(node,)), pulls=full)
	assert "rc=0 reason=cap_reached" in shadowed.stdout


def test_wip_cap_replay_issue_11006() -> None:
	in_flight = [n for n in range(10700, 10737)]
	graphql = _gql(held=(_held_node(10924, "2026-12-09T07:00:00Z"), _held_node(10802, "2026-12-09T05:00:00Z")),
		waiting=(_rb_wait_node(10987, 10924),))
	snippet = _wip_check_issue(10924) + _wip_check_issue(11003) + _wip_check_issue(10802)
	result = _queue_helper(snippet, graphql=graphql, pulls=_pulls(*in_flight), cap=5)
	out = result.stdout
	assert "rc[10924]=1 reason=release_blocker_dependency" in out, out
	assert "PIPELINE_WIP_CAP outcome=skipped issue=10924 in_flight=37 cap=5 reason=release_blocker_dependency" in out
	assert "rc[11003]=0 reason=cap_reached" in out
	assert "PIPELINE_WIP_CAP outcome=held issue=11003 in_flight=37 cap=5 reason=cap_reached" in out
	assert "rc[10802]=0 reason=cap_reached" in out
	assert _wip_calls(result).count("api graphql") == 1
	# The plan step holds a fresh plan the same way (the stub serves issue #123 as the fresh plan).
	step = _run_step(staged=False, copy_helper=False, support_dir_helper="copy", extra_env={"PIPELINE_WIP_CAP": "5",
		"PULLS_RESPONSE": json.dumps(_pulls(*in_flight)), "GRAPHQL_RESPONSE": json.dumps(graphql)})
	assert step["approvals"] == [], step
	assert "AI_PHASE_GATE_V1 phase=plan gate=auto_approve reason=pipeline_wip_cap outcome=defer issue=123" in step["stdout"]
	assert "PIPELINE_WIP_CAP outcome=held issue=123 in_flight=37 cap=5 reason=cap_reached" in step["stdout"]


def test_wip_queue_waiting_step_hold_comment_names_the_queue() -> None:
	graphql = _gql(held=(_held_node(301, "2026-12-09T01:00:00Z"), _held_node(302, "2026-12-09T02:00:00Z")))
	result = _run_step(extra_env={"PIPELINE_WIP_CAP": "3", "PULLS_RESPONSE": json.dumps(_pulls(1)),
		"GRAPHQL_RESPONSE": json.dumps(graphql)})
	assert result["approvals"] == [], result
	assert "reason=queue_waiting" in result["stdout"]
	holds = [entry for entry in result["posts"] if WIP_MARKER in entry]
	assert len(holds) == 1 and "2 held issues are ahead of this one" in holds[0]
	assert "2 held issues are ahead of this one in the approval queue." in result["summary"]


def test_poller_wip_gate_posts_the_hold_marker_once_from_supplied_comments() -> None:
	details = {"602": {"labels": ["ai:awaiting-approval"]}}
	plan = {"id": 1, "created_at": "2026-12-09T01:00:00Z", "author_association": "OWNER", "user": {"login": "maintainer"},
		"body": "Implementation Plan\n\nstuff"}
	marker = {"id": 2, "created_at": "2026-12-09T02:00:00Z", "author_association": "OWNER", "user": {"login": "maintainer"},
		"body": "held\n\n" + WIP_MARKER}
	snippet = '_plan_wip_cap_gate 602 "${DETAILS}" ai:awaiting-approval "${SUPPLIED}" || echo "held"'
	first = _run_poller_wip_gate(snippet, pulls=_pulls(1, 2), details=details, env={"SUPPLIED": json.dumps([plan])})
	assert "held" in first["stdout"], first
	assert [call for call in first["calls"] if "--paginate" in call] == []
	assert len([call for call in first["calls"] if "issues/602/comments -f body=" in call]) == 1
	again = _run_poller_wip_gate(snippet, pulls=_pulls(1, 2), details=details, env={"SUPPLIED": json.dumps([plan, marker])})
	assert "held" in again["stdout"] and "already reported" in again["stdout"]
	assert [call for call in again["calls"] if "/comments" in call] == []
	# No comments supplied: the helper reads them itself (fail-safe dedup).
	unsupplied = _run_poller_wip_gate(snippet, pulls=_pulls(1, 2), details=details, env={"SUPPLIED": ""})
	assert len([call for call in unsupplied["calls"] if "--paginate" in call]) == 1


def test_plan_phase_stages_the_hold_helper() -> None:
	result = subprocess.run(["bash", str(REPO_ROOT / "scripts" / "stage_support_for_phase.sh"), "plan", "--list"],
		text=True, capture_output=True, check=True)
	assert "plan_base_ci_gate.sh" in result.stdout.splitlines()



_POLLER_PLAN_COMMENT = {"id": 1, "created_at": "2026-12-09T01:00:00Z", "author_association": "OWNER",
	"user": {"login": "pipeline-bot"}, "body": "Implementation Plan\n\n<!-- ai:plan-proposal:v1 -->\n\nstuff"}
_POLLER_FULL_GATE = ('unblock_trusted_login() { UNBLOCK_TRUSTED_LOGIN=pipeline-bot; }\n'
	'_plan_heal_counterfactual_check() { return 0; }\n_plan_red_base_gate() { return 0; }\n'
	'if _plan_auto_approval_gate 602 "${DETAILS}" "${COMMENTS}" ai:awaiting-approval; then echo "gate=approve"; '
	'else echo "gate=hold"; fi')


def test_poller_wip_gate_defer_posts_nothing() -> None:
	details = {"602": {"labels": ["ai:awaiting-approval"]}}
	snippet = '_plan_wip_cap_gate 602 "${DETAILS}" ai:awaiting-approval "${SUPPLIED}" defer || echo "held"'
	result = _run_poller_wip_gate(snippet, pulls=_pulls(1, 2), details=details,
		env={"SUPPLIED": json.dumps([_POLLER_PLAN_COMMENT])})
	assert "held" in result["stdout"] and "reason=pipeline_wip_cap outcome=hold issue=602" in result["stdout"]
	assert [call for call in result["calls"] if "/comments" in call] == []


def test_poller_cap_hold_marks_only_plans_the_later_gates_approve() -> None:
	"""#11006 review: a plan a human gate holds never joins the FIFO queue."""
	details = {"602": {"labels": ["ai:awaiting-approval"], "body": "x", "author_login": "maintainer"}}
	env = {"COMMENTS": json.dumps([_POLLER_PLAN_COMMENT])}
	signatures = ("_plan_auto_approval_gate()\n{",)
	approve = _run_poller_wip_gate(_POLLER_FULL_GATE, pulls=_pulls(1, 2), details=details, env=env,
		extra_signatures=signatures, guard_output='{"decision": "approve", "reason": "no_protected_paths"}')
	assert "gate=hold" in approve["stdout"], approve
	assert len([call for call in approve["calls"] if "issues/602/comments -f body=" in call]) == 1
	human = _run_poller_wip_gate(_POLLER_FULL_GATE, pulls=_pulls(1, 2), details=details, env=env,
		extra_signatures=signatures, guard_output='{"decision": "hold", "reason": "path_not_granted"}')
	assert "gate=hold" in human["stdout"], human
	assert [call for call in human["calls"] if "/comments" in call] == []
	# A plan that needs a pipeline grant written is marked, but the issue body is neither read nor written.
	grant = _run_poller_wip_gate(_POLLER_FULL_GATE, pulls=_pulls(1, 2), details=details, env=env,
		extra_signatures=signatures, guard_output='{"decision": "approve", "reason": "ok", "pipeline_grant_body": true}')
	assert "gate=hold" in grant["stdout"] and "PIPELINE_PLAN_GRANT" not in grant["stdout"]
	assert [call for call in grant["calls"] if "PATCH" in call or call.endswith("issues/602")] == []
	assert len([call for call in grant["calls"] if "issues/602/comments -f body=" in call]) == 1
	# A free slot approves as before.
	free = _run_poller_wip_gate(_POLLER_FULL_GATE, pulls=_pulls(1), details=details, env=env,
		extra_signatures=signatures, guard_output='{"decision": "approve", "reason": "no_protected_paths"}')
	assert "gate=approve" in free["stdout"], free


def test_wip_queue_skips_issues_stall_recovery_never_releases() -> None:
	"""#11006 review: an escalated or latched held issue takes no queue place."""
	waiting = ("ai:awaiting-approval",)
	for latch in ("ai:needs-human", "ai:destructive-blocked", "ai:scope-blocked", "ai:workflow-heal-escalated"):
		queue = _gql(held=(_held_node(301, "2026-12-09T01:00:00Z", labels=(*waiting, latch)),
			_held_node(302, "2026-12-09T02:00:00Z", labels=waiting)))
		result = _queue_helper(_wip_check_issue(302) + _wip_check_issue(303) + "pipeline_wip_cap_held_queue owner/repo\n",
			graphql=queue, pulls=_pulls(1), cap=2)
		out = result.stdout
		assert "rc[302]=1 reason=slot_free" in out, (latch, out)
		assert "rc[303]=1 reason=slot_free" not in out and "rc[303]=0 reason=queue_waiting queued=1" in out, (latch, out)
		assert "301 2026-12-09T01:00:00Z" not in out and "302 2026-12-09T02:00:00Z" in out


def test_wip_queue_waiting_hold_comment_headline_names_the_queue() -> None:
	snippet = ('PIPELINE_WIP_HOLD_REASON=queue_waiting PIPELINE_WIP_HOLD_IN_FLIGHT=1 PIPELINE_WIP_HOLD_CAP=3 '
		'PIPELINE_WIP_HOLD_QUEUED=2 pipeline_wip_cap_hold_comment owner/repo 123')
	result = _queue_helper(snippet, graphql=None, pulls=_pulls(1), cap=3, env={"COMMENTS_RESPONSE": "[]"})
	assert "plus 2 older held issues fill the cap (3)" in result.stdout + "\n".join(_wip_calls(result)), result.stdout


def test_poller_cap_hold_returns_early_once_marked_and_marks_only_awaiting_approval() -> None:
	details = {"602": {"labels": ["ai:awaiting-approval"], "body": "x", "author_login": "maintainer"}}
	marker = {"id": 2, "created_at": "2026-12-09T02:00:00Z", "author_association": "OWNER", "user": {"login": "pipeline-bot"},
		"body": "held\n\n" + WIP_MARKER}
	gate = ('unblock_trusted_login() { UNBLOCK_TRUSTED_LOGIN=pipeline-bot; LATER_GATES_RAN=1; }\n'
		'_plan_heal_counterfactual_check() { return 0; }\n_plan_red_base_gate() { return 0; }\n'
		'if _plan_auto_approval_gate 602 "${DETAILS}" "${COMMENTS}" "${PHASE}"; then echo "gate=approve"; '
		'else echo "gate=hold"; fi; echo "later=${LATER_GATES_RAN:-0}"')
	signatures = ("_plan_auto_approval_gate()\n{",)
	approve = '{"decision": "approve", "reason": "no_protected_paths"}'
	marked = _run_poller_wip_gate(gate, pulls=_pulls(1, 2), details=details, extra_signatures=signatures, guard_output=approve,
		env={"COMMENTS": json.dumps([_POLLER_PLAN_COMMENT, marker]), "PHASE": "ai:awaiting-approval"})
	assert "gate=hold" in marked["stdout"] and "later=0" in marked["stdout"], marked
	assert [call for call in marked["calls"] if "/comments" in call] == []
	other = _run_poller_wip_gate(gate, pulls=_pulls(1, 2), details=details, extra_signatures=signatures, guard_output=approve,
		env={"COMMENTS": json.dumps([_POLLER_PLAN_COMMENT]), "PHASE": "ai:planning"})
	assert "gate=hold" in other["stdout"] and "later=1" in other["stdout"], other
	assert [call for call in other["calls"] if "/comments" in call] == []


def test_wip_hold_marker_followed_by_approved_is_not_current() -> None:
	"""#11006 review: a marker with a later trusted /approved no longer counts, so the issue is marked again."""
	plan = {"id": 1, "created_at": "2026-12-09T01:00:00Z", "author_association": "OWNER", "user": {"login": "maintainer"},
		"body": "Implementation Plan\n\nstuff"}
	marker = {"id": 2, "created_at": "2026-12-09T02:00:00Z", "author_association": "OWNER", "user": {"login": "maintainer"},
		"body": "held\n\n" + WIP_MARKER}
	approved = {"id": 3, "created_at": "2026-12-09T03:00:00Z", "author_association": "OWNER", "user": {"login": "maintainer"},
		"body": "/approved [auto-approved-by-plan]"}
	untrusted = dict(approved, author_association="NONE", user={"login": "someone"})
	snippet = ('pipeline_wip_cap_hold_marked "${C1}"; echo "m1=$?"; pipeline_wip_cap_hold_marked "${C2}"; echo "m2=$?"; '
		'pipeline_wip_cap_hold_marked "${C3}"; echo "m3=$?"; '
		'PIPELINE_WIP_HOLD_REASON=cap_reached PIPELINE_WIP_HOLD_IN_FLIGHT=2 PIPELINE_WIP_HOLD_CAP=2 '
		'pipeline_wip_cap_hold_comment owner/repo 123 "${C2}"')
	result = _queue_helper(snippet, graphql=None, pulls=_pulls(1), env={"C1": json.dumps([plan, marker]),
		"C2": json.dumps([plan, marker, approved]), "C3": json.dumps([plan, marker, untrusted])})
	out = result.stdout
	assert "m1=0" in out and "m2=1" in out and "m3=0" in out, out
	assert "already reported" not in out
	assert len([call for call in _wip_calls(result) if "issues/123/comments -f body=" in call]) == 1


def test_wip_queue_paused_labels_match_stall_recovery_latch_labels() -> None:
	"""#11006 review: the shell copy must not drift from orchestrate_lib.STALL_RECOVERY_LATCH_LABELS."""
	import ast
	import re

	shell = HELPER.read_text(encoding="utf-8")
	match = re.search(r"^PIPELINE_WIP_QUEUE_PAUSED_LABELS_JSON='(\[[^']*\])'$", shell, re.M)
	assert match, "PIPELINE_WIP_QUEUE_PAUSED_LABELS_JSON not found"
	lib = ast.parse((REPO_ROOT / "scripts" / "orchestrate_lib.py").read_text(encoding="utf-8"))
	latch = None
	for node in lib.body:
		if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "STALL_RECOVERY_LATCH_LABELS":
			latch = ast.literal_eval(node.value)
		elif isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "STALL_RECOVERY_LATCH_LABELS" for t in node.targets):
			latch = ast.literal_eval(node.value)
	assert latch, "STALL_RECOVERY_LATCH_LABELS not found"
	# #11770: ai:owner-approval-required is phase-scoped (not a stall latch)
	# but never released automatically, so it takes no queue place either.
	assert set(json.loads(match.group(1))) == {"ai:needs-human", "ai:owner-approval-required", *latch}


def test_wip_queue_skips_held_issue_with_truncated_labels_page() -> None:
	"""#11006 review: a paused label past the first 30 cannot be seen, so a truncated labels page takes no queue place."""
	cut = _held_node(301, "2026-12-09T01:00:00Z", labels=("ai:awaiting-approval",))
	cut["labels"]["pageInfo"] = {"hasNextPage": True}
	queue = _gql(held=(cut, _held_node(302, "2026-12-09T02:00:00Z", labels=("ai:awaiting-approval",))))
	result = _queue_helper("pipeline_wip_cap_held_queue owner/repo\n", graphql=queue, pulls=_pulls(1))
	assert result.stdout.split("CALLS_BEGIN")[0] == "302 2026-12-09T02:00:00Z\n", result.stdout


if __name__ == "__main__":
	import pytest

	raise SystemExit(pytest.main([__file__, "-q"]))


# Issue #11690: a cap-held issue that later gains an exempt label is released
# on the next poll tick.
_RELEASE_PLAN = {"id": 1, "created_at": "2026-12-09T01:00:00Z", "author_association": "OWNER",
	"user": {"login": "pipeline-bot"}, "body": "Implementation Plan\n\n<!-- ai:plan-proposal:v1 -->\n\nstuff"}
_RELEASE_MARKER = {"id": 2, "created_at": "2026-12-09T02:00:00Z", "author_association": "OWNER",
	"user": {"login": "pipeline-bot"}, "body": "held\n\n" + WIP_MARKER}
_RELEASE_APPROVED = {"id": 3, "created_at": "2026-12-09T03:00:00Z", "author_association": "OWNER",
	"user": {"login": "maintainer"}, "body": "/approved"}
_RELEASE_CHECK = ('pipeline_wip_cap_exempt_release_check "${ISSUE:-123}" "${LABELS:-[]}" "${BODY:-}" "${COMMENTS:-[]}"; '
	'echo "rc=$?"')


def _release_check(labels: list, comments: list, *, body: str = "", issue: str = "123", env: dict | None = None):
	run_env = {"LABELS": json.dumps(labels), "COMMENTS": json.dumps(comments), "BODY": body, "ISSUE": issue}
	run_env.update(env or {})
	return _wip_helper(_RELEASE_CHECK, env=run_env)


def test_wip_cap_exempt_release_check_releases_marked_exempt_issue() -> None:
	marked = [_RELEASE_PLAN, _RELEASE_MARKER]
	for labels, body, env in (
		(["ai:awaiting-approval", "ai:priority"], "", None),
		(["ai:awaiting-approval", "team:release"], "", {"PIPELINE_WIP_CAP_EXEMPT_LABELS": "team:release"}),
		(["ai:awaiting-approval", "ai:comprehensive-test-pending"], "", None),
		(["ai:awaiting-approval", "ai:workflow-heal"], RED_MAIN_HEAL_BODY, None),
	):
		result = _release_check(labels, marked, body=body, env=env)
		out = result.stdout
		assert "rc=0" in out, (labels, out, result.stderr)
		assert "PIPELINE_WIP_CAP_EXEMPT_RELEASE outcome=release issue=123 reason=exempt" in out, out
		assert out.count("PIPELINE_WIP_CAP_EXEMPT ") == 1, out
		assert _wip_calls(result) == [], labels


def test_wip_cap_exempt_release_check_keeps_non_exempt_hold() -> None:
	marked = [_RELEASE_PLAN, _RELEASE_MARKER]
	result = _release_check(["ai:awaiting-approval"], marked)
	assert "rc=1" in result.stdout
	assert "PIPELINE_WIP_CAP_EXEMPT_RELEASE outcome=stay issue=123 reason=not_exempt" in result.stdout
	assert _wip_calls(result) == []
	paused = _release_check(["ai:awaiting-approval", "ai:priority", "ai:needs-human"], marked)
	assert "rc=1" in paused.stdout
	assert "PIPELINE_WIP_CAP_EXEMPT_RELEASE outcome=stay issue=123 reason=paused" in paused.stdout
	untrusted_marker = dict(_RELEASE_MARKER, author_association="NONE", user={"login": "someone"})
	for comments in ([_RELEASE_PLAN], [_RELEASE_PLAN, _RELEASE_MARKER, _RELEASE_APPROVED],
			[_RELEASE_PLAN, untrusted_marker], "not json"):
		silent = _release_check(["ai:awaiting-approval", "ai:priority"], comments if isinstance(comments, list) else [],
			env={"COMMENTS": comments} if isinstance(comments, str) else None)
		assert "rc=1" in silent.stdout, comments
		assert "PIPELINE_WIP_CAP_EXEMPT_RELEASE" not in silent.stdout, comments
	invalid = _release_check(["ai:priority"], marked, issue="0")
	assert "rc=1" in invalid.stdout and "PIPELINE_WIP_CAP_EXEMPT_RELEASE" not in invalid.stdout


_RELEASE_SIGNATURES = ("_plan_auto_approval_gate()\n{", "_staged_support_latch_release_incomplete()\n{",
	"_staged_support_comments_for_guard()\n{",
	"_wip_cap_exempt_release_try()\n{", "_wip_cap_exempt_release_managed_pass()\n{")
_RELEASE_STUBS = ('unblock_trusted_login() { UNBLOCK_TRUSTED_LOGIN=pipeline-bot; }\n'
	'_existing_pr_routing_enabled() { [ "${ROUTING:-true}" = "true" ]; }\n'
	'_resolve_issue_implementation_pr() { STALL_IMPL_PR_NUM="${IMPL_PR:-}"; STALL_IMPL_PR_JSON="${IMPL_PR_JSON:-}"; '
	'[ -n "${IMPL_PR:-}" ]; }\n'
	'_stall_route_open_impl_pr() { echo "route_called"; return 0; }\n'
	'_dispatch_review_for_conflicts() { echo "dispatch_called"; return 0; }\n'
	'_plan_heal_counterfactual_check() { return 0; }\n')
_RELEASE_TRY = ('if _wip_cap_exempt_release_try 602 "${DETAILS}" "${COMMENTS}" ai:awaiting-approval; then echo "try=0"; '
	'else echo "try=1"; fi')
_RELEASE_APPROVE = '{"decision": "approve", "reason": "no_protected_paths"}'


def _release_details(*labels: str) -> dict:
	return {"602": {"labels": ["ai:awaiting-approval", *labels], "body": "x", "author_login": "maintainer",
		"labels_complete": True, "comments_available": True, "comments": [_RELEASE_PLAN, _RELEASE_MARKER]}}


def _release_posts(result: dict) -> list[str]:
	return [call for call in result["calls"] if "issues/602/comments -f body=/approved" in call]


def test_poller_wip_cap_exempt_release_posts_approved_once() -> None:
	env = {"COMMENTS": json.dumps([_RELEASE_PLAN, _RELEASE_MARKER])}
	exempt = _run_poller_wip_gate(_RELEASE_STUBS + '_plan_red_base_gate() { return 0; }\n' + _RELEASE_TRY,
		pulls=_pulls(1, 2), details=_release_details("ai:priority"), env=env,
		extra_signatures=_RELEASE_SIGNATURES, guard_output=_RELEASE_APPROVE)
	out = exempt["stdout"]
	assert "try=0" in out, out
	assert "PIPELINE_WIP_CAP_EXEMPT_RELEASE outcome=approved issue=602" in out
	assert len(_release_posts(exempt)) == 1, exempt["calls"]
	# The cap is exempt, so no in-flight read is needed.
	assert [call for call in exempt["calls"] if "/pulls?" in call] == []
	held = _run_poller_wip_gate(_RELEASE_STUBS + '_plan_red_base_gate() { return 0; }\n' + _RELEASE_TRY,
		pulls=_pulls(1, 2), details=_release_details(), env=env,
		extra_signatures=_RELEASE_SIGNATURES, guard_output=_RELEASE_APPROVE)
	assert "try=1" in held["stdout"] and _release_posts(held) == [], held
	assert "outcome=stay issue=602 reason=not_exempt" in held["stdout"]
	red = _run_poller_wip_gate(_RELEASE_STUBS + '_plan_red_base_gate() { return 1; }\n' + _RELEASE_TRY,
		pulls=_pulls(1, 2), details=_release_details("ai:priority"), env=env,
		extra_signatures=_RELEASE_SIGNATURES, guard_output=_RELEASE_APPROVE)
	assert "try=1" in red["stdout"] and _release_posts(red) == [], red
	human = _run_poller_wip_gate(_RELEASE_STUBS + '_plan_red_base_gate() { return 0; }\n' + _RELEASE_TRY,
		pulls=_pulls(1, 2), details=_release_details("ai:priority"), env=env,
		extra_signatures=_RELEASE_SIGNATURES, guard_output='{"decision": "hold", "reason": "path_not_granted"}')
	assert "try=1" in human["stdout"] and _release_posts(human) == [], human
	planning = _run_poller_wip_gate(_RELEASE_STUBS + '_plan_red_base_gate() { return 0; }\n'
		+ _RELEASE_TRY.replace("ai:awaiting-approval;", "ai:planning;"),
		pulls=_pulls(1, 2), details=_release_details("ai:priority"), env=env,
		extra_signatures=_RELEASE_SIGNATURES, guard_output=_RELEASE_APPROVE)
	assert "try=1" in planning["stdout"] and _release_posts(planning) == [], planning
	# #9809: an open implementation PR is held with no /approved and no review
	# dispatch (this path runs every tick); a closed PR or routing off posts.
	for impl_env, posts in (({"IMPL_PR": "77", "IMPL_PR_JSON": '{"state":"open"}'}, 0),
			({"IMPL_PR": "77", "IMPL_PR_JSON": '{"state":"closed"}'}, 1),
			({"IMPL_PR": "77", "IMPL_PR_JSON": '{"state":"open"}', "ROUTING": "false"}, 1)):
		routed = _run_poller_wip_gate(_RELEASE_STUBS + '_plan_red_base_gate() { return 0; }\n' + _RELEASE_TRY,
			pulls=_pulls(1, 2), details=_release_details("ai:priority"), env=dict(env, **impl_env),
			extra_signatures=_RELEASE_SIGNATURES, guard_output=_RELEASE_APPROVE)
		assert len(_release_posts(routed)) == posts, (impl_env, routed)
		assert ("try=0" if posts else "try=1") in routed["stdout"], (impl_env, routed)
		assert "route_called" not in routed["stdout"] and "dispatch_called" not in routed["stdout"], routed
		if not posts:
			assert ("STALL_SKIP issue=602 reason=open_impl_pr pr=77 phase=ai:awaiting-approval "
				"action=wip_cap_exempt_release") in routed["stdout"], routed
	# A truncated label page could hide a pause label: no release.
	truncated = _release_details("ai:priority")
	truncated["602"]["labels_complete"] = False
	partial = _run_poller_wip_gate(_RELEASE_STUBS + '_plan_red_base_gate() { return 0; }\n' + _RELEASE_TRY,
		pulls=_pulls(1, 2), details=truncated, env=env,
		extra_signatures=_RELEASE_SIGNATURES, guard_output=_RELEASE_APPROVE)
	assert "try=1" in partial["stdout"] and _release_posts(partial) == [], partial


def test_poller_wip_cap_exempt_release_managed_pass_skips_stalled_issues() -> None:
	snippet = (_RELEASE_STUBS + '_plan_red_base_gate() { return 0; }\n'
		'_current_wave_details_json="${DETAILS}"\n_wip_cap_exempt_release_managed_pass\necho "pass=done"')
	released = _run_poller_wip_gate(snippet, pulls=_pulls(1, 2), details=_release_details("ai:priority"),
		env={"STALLS_JSON": json.dumps({"stalls": []})}, extra_signatures=_RELEASE_SIGNATURES, guard_output=_RELEASE_APPROVE)
	assert "pass=done" in released["stdout"] and len(_release_posts(released)) == 1, released
	stalled = _run_poller_wip_gate(snippet, pulls=_pulls(1, 2), details=_release_details("ai:priority"),
		env={"STALLS_JSON": json.dumps({"stalls": [{"github_issue": 602}]})}, extra_signatures=_RELEASE_SIGNATURES,
		guard_output=_RELEASE_APPROVE)
	assert "pass=done" in stalled["stdout"] and _release_posts(stalled) == [], stalled
	no_comments = _release_details("ai:priority")
	no_comments["602"]["comments_available"] = False
	unread = _run_poller_wip_gate(snippet, pulls=_pulls(1, 2), details=no_comments,
		env={"STALLS_JSON": json.dumps({"stalls": []})}, extra_signatures=_RELEASE_SIGNATURES, guard_output=_RELEASE_APPROVE)
	assert "pass=done" in unread["stdout"] and _release_posts(unread) == [], unread
	# §14: a full 100-comment window is re-read only for a cap-exempt issue.
	full_window = [_RELEASE_PLAN, *[dict(_RELEASE_PLAN, id=10 + i, body="chatter") for i in range(98)], _RELEASE_MARKER]
	for extra_labels, reads in (((), 0), (("ai:priority",), 1)):
		window_details = _release_details(*extra_labels)
		window_details["602"]["comments"] = full_window
		windowed = _run_poller_wip_gate(snippet, pulls=_pulls(1, 2), details=window_details,
			env={"STALLS_JSON": json.dumps({"stalls": []}), "COMMENTS_RESPONSE": json.dumps(full_window)},
			extra_signatures=_RELEASE_SIGNATURES, guard_output=_RELEASE_APPROVE)
		assert "pass=done" in windowed["stdout"], windowed
		assert len([call for call in windowed["calls"] if "--paginate" in call and "issues/602/comments" in call]) == reads, (
			extra_labels, windowed["calls"])
	for field, value in (("labels_complete", False), ("state", "closed")):
		skipped_details = _release_details("ai:priority")
		skipped_details["602"][field] = value
		skipped = _run_poller_wip_gate(snippet, pulls=_pulls(1, 2), details=skipped_details,
			env={"STALLS_JSON": json.dumps({"stalls": []})}, extra_signatures=_RELEASE_SIGNATURES, guard_output=_RELEASE_APPROVE)
		assert "pass=done" in skipped["stdout"] and _release_posts(skipped) == [], (field, skipped)


def test_wip_cap_exempt_release_wiring() -> None:
	poller = POLLER.read_text(encoding="utf-8")
	stall_end = poller.index('        echo "No stalled issues detected (threshold: ${STALL_THRESHOLD_MINUTES}m)."\n      fi\n    fi\n')
	managed = poller.index("    _wip_cap_exempt_release_managed_pass || true\n")
	persist = poller.index('    if [ "${STALL_STATE_CHANGED}" = "true" ] || [ "${PERSIST_BUDGET_STATE_CHANGED:-false}" = "true" ]')
	assert stall_end < managed < persist
	below = poller.index('    if [ "${status_since}" -le 0 ] || [ "${elapsed_minutes}" -lt "${threshold_minutes}" ]; then\n')
	branch = poller[below:poller.index("      continue\n    fi\n", below)]
	# #10337: the standalone release never runs for an untrusted issue author.
	assert 'if [ "${phase}" = "ai:awaiting-approval" ] && [ "${_std_issue_author_trusted}" = "true" ]; then' in branch
	assert ('_wip_cap_exempt_release_try "${issue_num}" "${_candidate_details_json:-}" "${comments_json:-[]}" "${phase}" || true'
		in branch)
	helper = HELPER.read_text(encoding="utf-8")
	assert "pipeline_wip_cap_exempt_release_check <issue_number> <labels_json> <issue_body> <comments_json>\" >&2" in helper


def test_owner_approval_required_label_takes_no_queue_place_and_is_never_released() -> None:
	"""#11770: a plan waiting for the owner's own /approved is paused for the WIP queue."""
	marked = [_RELEASE_PLAN, _RELEASE_MARKER]
	held = _release_check(["ai:awaiting-approval", "ai:priority", "ai:owner-approval-required"], marked)
	assert "rc=1" in held.stdout
	assert "PIPELINE_WIP_CAP_EXEMPT_RELEASE outcome=stay issue=123 reason=paused" in held.stdout
	queue = _gql(held=(_held_node(301, "2026-12-09T01:00:00Z", labels=("ai:awaiting-approval", "ai:owner-approval-required")),
		_held_node(302, "2026-12-09T02:00:00Z", labels=("ai:awaiting-approval",))))
	result = _queue_helper("pipeline_wip_cap_held_queue owner/repo\n", graphql=queue, pulls=_pulls(1))
	assert result.stdout.split("CALLS_BEGIN")[0] == "302 2026-12-09T02:00:00Z\n", result.stdout


# ---------------------------------------------------------------------------
# Issue #12365: a plan that waited behind the WIP cap for at least
# WIP_HELD_PLAN_MAX_AGE_HOURS is re-planned once instead of approved.
def _epoch(iso: str) -> str:
	from datetime import datetime, timezone
	return str(int(datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()))


_STALE_NOW = _epoch("2026-12-14T00:00:00Z")
_STALE_AGE = ('pipeline_wip_cap_held_plan_age "${COMMENTS}" ${NOW:-}; '
	'echo "rc=$? age=${PIPELINE_WIP_STALE_PLAN_AGE_HOURS} max=${PIPELINE_WIP_STALE_PLAN_MAX_AGE}"')
_STALE_MARKER_TEXT = "<!-- ai:wip-held-stale-replan:v1 issue=602 held_at=2026-12-09T02:00:00Z -->"


def _iso_hours_ago(hours: float) -> str:
	from datetime import datetime, timedelta, timezone
	return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _stale_age(comments: list | str, *, now: str | None = _STALE_NOW, env: dict | None = None):
	run_env = {"COMMENTS": comments if isinstance(comments, str) else json.dumps(comments), "NOW": now or ""}
	run_env.update(env or {})
	return _wip_helper(_STALE_AGE + "\n" + _STALE_AGE, env=run_env)


def test_wip_held_plan_age_helper_stale_fresh_and_switch() -> None:
	marked = [_RELEASE_PLAN, _RELEASE_MARKER]
	# Plan 2026-12-09T01:00Z, now 2026-12-14T00:00Z: 119 hours, default limit 48.
	stale = _stale_age(marked)
	assert "rc=0 age=119 max=48" in stale.stdout, (stale.stdout, stale.stderr)
	assert _wip_calls(stale) == []
	fresh = _stale_age(marked, now=_epoch("2026-12-13T09:00:00Z"))  # 104 hours
	assert "rc=0 age=104 max=48" in fresh.stdout
	limit = _stale_age(marked, now=_epoch("2026-12-13T09:00:00Z"), env={"WIP_HELD_PLAN_MAX_AGE_HOURS": "200"})
	assert "rc=1 age=104 max=200" in limit.stdout, limit.stdout
	# Without now_epoch the current time is used.
	recent = [dict(_RELEASE_PLAN, created_at=_iso_hours_ago(3)), dict(_RELEASE_MARKER, created_at=_iso_hours_ago(2))]
	current = _stale_age(recent, now=None)
	assert "rc=1 age=3 max=48" in current.stdout or "rc=1 age=2 max=48" in current.stdout, current.stdout
	old = _stale_age(marked, now=None)
	assert "rc=0 age=" in old.stdout and " max=48" in old.stdout
	# Not held by the cap (no marker, untrusted marker, marker followed by /approved): never stale.
	untrusted = dict(_RELEASE_MARKER, author_association="NONE", user={"login": "mallory"})
	for comments in ([_RELEASE_PLAN], [_RELEASE_PLAN, untrusted], [_RELEASE_PLAN, _RELEASE_MARKER, _RELEASE_APPROVED]):
		result = _stale_age(comments)
		assert "rc=1 age=unknown max=48" in result.stdout, (comments, result.stdout)
	# 0 turns the check off.
	off = _stale_age(marked, env={"WIP_HELD_PLAN_MAX_AGE_HOURS": "0"})
	assert "rc=1 age=unknown max=0" in off.stdout
	# Any other value uses 48 with one warning per process.
	invalid = _stale_age(marked, env={"WIP_HELD_PLAN_MAX_AGE_HOURS": "two days"})
	assert invalid.stdout.count("rc=0 age=119 max=48") == 2, invalid.stdout
	assert invalid.stderr.count("::warning::WIP_HELD_PLAN_MAX_AGE_HOURS has an invalid value") == 1, invalid.stderr
	# Parse errors and a plan in the future keep today's behaviour.
	for comments in ("not json", json.dumps([dict(_RELEASE_PLAN, created_at="garbage"), _RELEASE_MARKER])):
		assert "rc=1 age=unknown" in _stale_age(comments).stdout, comments
	future = _stale_age(marked, now=_epoch("2026-12-08T00:00:00Z"))
	assert "rc=1 age=unknown" in future.stdout
	# The switch default lives in the helper (§8) and the workflow passes the variable.
	helper = HELPER.read_text(encoding="utf-8")
	assert "PIPELINE_WIP_STALE_PLAN_DEFAULT_MAX_AGE=48\n" in helper
	assert 'wpa_raw="${WIP_HELD_PLAN_MAX_AGE_HOURS-}"' in helper
	workflow = POLL_WF.read_text(encoding="utf-8")
	wired = workflow.count("WIP_HELD_PLAN_MAX_AGE_HOURS: ${{ vars.WIP_HELD_PLAN_MAX_AGE_HOURS || '' }}")
	assert wired >= 1 and wired == workflow.count("PIPELINE_WIP_CAP: ${{"), wired


_STALE_SIGNATURES = ("_plan_auto_approval_gate()\n{", "_plan_wip_held_stale_replan()\n{")
_STALE_STUBS = ('phase_cap_can_dispatch() { [ "${PHASE_CAPPED:-false}" != "true" ]; }\n'
	'phase_cap_note_dispatch() { echo "noted=$1"; }\ntg_notify_issue() { :; }\n')
_STALE_DETAILS = {"602": {"labels": ["ai:awaiting-approval"], "body": "x", "author_login": "maintainer"}}


def _stale_gate(comments: list, *, pulls: list | None = None, env: dict | None = None) -> dict:
	run_env = {"COMMENTS": json.dumps(comments)}
	run_env.update(env or {})
	return _run_poller_wip_gate(_STALE_STUBS + _POLLER_FULL_GATE, pulls=pulls if pulls is not None else _pulls(1),
		details=_STALE_DETAILS, env=run_env, extra_signatures=_STALE_SIGNATURES, guard_output=_RELEASE_APPROVE)


def _stale_edits(result: dict) -> list[str]:
	return [call for call in result["calls"] if call.startswith("issue edit 602")]


def test_poller_wip_held_stale_plan_replans_instead_of_approving() -> None:
	marked = [_RELEASE_PLAN, _RELEASE_MARKER]
	stale = _stale_gate(marked)
	out = stale["stdout"]
	assert "gate=hold" in out and "gate=approve" not in out, stale
	assert "PIPELINE_WIP_CAP_STALE_PLAN outcome=replan issue=602 age_hours=" in out and "max_age_hours=48" in out
	assert "noted=ai:planning" in out
	assert "STALL_SKIP issue=602 reason=wip_held_stale_plan phase=ai:awaiting-approval action=none" in out
	assert _stale_edits(stale) == ["issue edit 602 --repo owner/repo --add-label ai:planning --remove-label ai:awaiting-approval"]
	calls = "\n".join(stale["calls"])
	assert "api repos/owner/repo/issues/602/comments -f body=/answer" in calls
	assert _STALE_MARKER_TEXT in calls
	assert "/approved" not in calls
	# No grant write and no approval counted against the cap.
	assert [call for call in stale["calls"] if "PATCH" in call] == []
	# A fresh held plan is approved as today.
	recent = [dict(_RELEASE_PLAN, created_at=_iso_hours_ago(5)), dict(_RELEASE_MARKER, created_at=_iso_hours_ago(4))]
	fresh = _stale_gate(recent)
	assert "gate=approve" in fresh["stdout"], fresh
	assert "PIPELINE_WIP_CAP_STALE_PLAN outcome=fresh issue=602 age_hours=5 max_age_hours=48" in fresh["stdout"]
	assert _stale_edits(fresh) == [] and [c for c in fresh["calls"] if "/comments" in c] == []
	# One re-plan per issue: a trusted marker means approve; an untrusted one does not count.
	done = {"id": 3, "created_at": "2026-12-09T01:30:00Z", "author_association": "OWNER", "user": {"login": "pipeline-bot"},
		"body": "/answer\n\n" + _STALE_MARKER_TEXT}
	again = _stale_gate([done, *marked])
	assert "gate=approve" in again["stdout"] and _stale_edits(again) == [], again
	assert "PIPELINE_WIP_CAP_STALE_PLAN outcome=already_replanned issue=602" in again["stdout"]
	forged = _stale_gate([dict(done, author_association="NONE", user={"login": "mallory"}), *marked])
	assert "gate=hold" in forged["stdout"] and len(_stale_edits(forged)) == 1, forged
	# Off switch, never-held plans and a full planning cap.
	off = _stale_gate(marked, env={"WIP_HELD_PLAN_MAX_AGE_HOURS": "0"})
	assert "gate=approve" in off["stdout"] and "PIPELINE_WIP_CAP_STALE_PLAN outcome=disabled issue=602" in off["stdout"]
	assert _stale_edits(off) == []
	unheld = _stale_gate([_RELEASE_PLAN])
	assert "gate=approve" in unheld["stdout"] and "PIPELINE_WIP_CAP_STALE_PLAN" not in unheld["stdout"]
	capped = _stale_gate(marked, env={"PHASE_CAPPED": "true"})
	assert "gate=hold" in capped["stdout"] and _stale_edits(capped) == [], capped
	assert "PIPELINE_WIP_CAP_STALE_PLAN outcome=phase_capped issue=602" in capped["stdout"]
	# While the cap still holds, the plan keeps its queue place and is not re-planned.
	full = _stale_gate(marked, pulls=_pulls(1, 2))
	assert "gate=hold" in full["stdout"] and _stale_edits(full) == [] and "PIPELINE_WIP_CAP_STALE_PLAN" not in full["stdout"]
	# Without the helper function the gate approves as today.
	missing = _run_poller_wip_gate(_STALE_STUBS + _POLLER_FULL_GATE, pulls=_pulls(1), details=_STALE_DETAILS,
		env={"COMMENTS": json.dumps(marked)}, extra_signatures=("_plan_auto_approval_gate()\n{",), guard_output=_RELEASE_APPROVE)
	assert "gate=approve" in missing["stdout"] and _stale_edits(missing) == []


def _stale_replan_comment(issue: int, held_at: str, created: str, *, cid: int, assoc: str = "OWNER") -> dict:
	body = f"/answer\n\n<!-- ai:wip-held-stale-replan:v1 issue={issue} held_at={held_at} -->"
	return _gql_comment(body, created, cid=cid, assoc=assoc, login="pipeline-bot")


def test_wip_queue_keeps_place_after_stale_replan() -> None:
	def queue_for(replan: dict | None) -> str:
		node = _held_node(301, "2026-12-09T05:00:00Z", plan_at="2026-12-09T04:00:00Z",
			extra=(replan,) if replan else ())
		queue = _gql(held=(node, _held_node(302, "2026-12-09T03:00:00Z")))
		result = _queue_helper(_wip_check_issue(302) + "pipeline_wip_cap_held_queue owner/repo\n", graphql=queue,
			pulls=_pulls(1))
		return result.stdout.split("CALLS_BEGIN")[0]

	kept = queue_for(_stale_replan_comment(301, "2026-12-09T01:00:00Z", "2026-12-09T02:00:00Z", cid=3019))
	assert "301 2026-12-09T01:00:00Z\n302 2026-12-09T03:00:00Z\n" in kept, kept
	assert "rc[302]=0 reason=queue_waiting queued=1" in kept
	fraction = queue_for(_stale_replan_comment(301, "2026-12-09T01:00:00.250Z", "2026-12-09T02:00:00Z", cid=3019))
	assert "301 2026-12-09T01:00:00Z\n302 2026-12-09T03:00:00Z\n" in fraction, fraction
	# Untrusted, invalid, later than the hold, for another issue, or newer than the hold marker: no change.
	for replan in (
		_stale_replan_comment(301, "2026-12-09T01:00:00Z", "2026-12-09T02:00:00Z", cid=3019, assoc="NONE"),
		_stale_replan_comment(301, "none", "2026-12-09T02:00:00Z", cid=3019),
		_stale_replan_comment(301, "2026-13-45T99:00:00Z", "2026-12-09T02:00:00Z", cid=3019),
		_stale_replan_comment(301, "2026-12-09T06:00:00Z", "2026-12-09T02:00:00Z", cid=3019),
		_stale_replan_comment(999, "2026-12-09T01:00:00Z", "2026-12-09T02:00:00Z", cid=3019),
		_stale_replan_comment(301, "2026-12-09T01:00:00Z", "2026-12-09T06:00:00Z", cid=3019),
		None,
	):
		unchanged = queue_for(replan)
		assert "302 2026-12-09T03:00:00Z\n301 2026-12-09T05:00:00Z\n" in unchanged, (replan, unchanged)
		assert "rc[302]=1 reason=slot_free" in unchanged, (replan, unchanged)


# --------------------------------------------------------------------------
# Heal-scope plan hold guard (#12372)
# --------------------------------------------------------------------------

def _heal_scope_hold_body(issue: int, reason: str = "heal_scope_plan_out_of_scope") -> str:
	return ("**Automatic approval held**\n\n"
		f"<!-- ai:automation-path-plan-hold:v1 issue={issue} reason={reason} source=plan paths=WyJzcmMvYXBwLnB5Il0= -->")


def test_wip_queue_skips_heal_issue_held_outside_heal_scope() -> None:
	# 301: heal-scope hold newer than its plan -> no queue place.
	# 302: the hold is older than the (re-)plan -> keeps its place.
	held_301 = _held_node(301, "2026-12-09T01:00:00Z",
		extra=(_gql_comment(_heal_scope_hold_body(301), "2026-12-09T00:30:00Z", cid=3019),))
	held_302 = _held_node(302, "2026-12-09T02:00:00Z", plan_at="2026-12-09T00:40:00Z",
		extra=(_gql_comment(_heal_scope_hold_body(302), "2026-12-09T00:10:00Z", cid=3029),))
	queue = _gql(held=(held_301, held_302))
	result = _queue_helper("pipeline_wip_cap_held_queue owner/repo\n", graphql=queue, pulls=_pulls(1))
	assert result.stdout.split("CALLS_BEGIN")[0] == "302 2026-12-09T02:00:00Z\n", result.stdout
	# The excluded issue takes no slot ahead of a fresh plan.
	fresh = _queue_helper(_wip_check_issue(303), graphql=queue, pulls=_pulls(1), cap=3)
	assert "rc[303]=1 reason=slot_free" in fresh.stdout, fresh.stdout
	# Switch off: today's queue.
	for off in ("false", " OFF ", "0", "no"):
		legacy = _queue_helper("pipeline_wip_cap_held_queue owner/repo\n", graphql=queue, pulls=_pulls(1),
			env={"STALL_APPROVE_HEAL_SCOPE_HOLD_GUARD_ENABLED": off})
		assert legacy.stdout.split("CALLS_BEGIN")[0] == "301 2026-12-09T01:00:00Z\n302 2026-12-09T02:00:00Z\n", (off, legacy.stdout)
	# An untrusted hold marker or another issue's marker does not drop the node.
	untrusted = _held_node(301, "2026-12-09T01:00:00Z",
		extra=(_gql_comment(_heal_scope_hold_body(301), "2026-12-09T00:30:00Z", cid=3019, assoc="NONE", login="outsider"),))
	other = _held_node(304, "2026-12-09T03:00:00Z",
		extra=(_gql_comment(_heal_scope_hold_body(999), "2026-12-09T00:30:00Z", cid=3049),))
	kept = _queue_helper("pipeline_wip_cap_held_queue owner/repo\n", graphql=_gql(held=(untrusted, other)), pulls=_pulls(1))
	assert kept.stdout.split("CALLS_BEGIN")[0] == "301 2026-12-09T01:00:00Z\n304 2026-12-09T03:00:00Z\n", kept.stdout


def _rest_comment(body: str, created: str, *, cid: int, assoc: str = "OWNER", login: str = "maintainer") -> dict:
	return {"id": cid, "created_at": created, "body": body, "author_association": assoc, "user": {"login": login}}


def test_pipeline_heal_scope_hold_active_direct() -> None:
	plan = _rest_comment(ORDINARY_PLAN, "2026-12-09T00:00:00Z", cid=1)
	hold = _rest_comment(_heal_scope_hold_body(123), "2026-12-09T00:00:01Z", cid=2)
	check = ('if pipeline_heal_scope_hold_active 123 "${COMMENTS}"; then echo "rc=0 id=${PIPELINE_HEAL_SCOPE_HOLD_ID} '
		'reason=${PIPELINE_HEAL_SCOPE_HOLD_REASON} source=${PIPELINE_HEAL_SCOPE_HOLD_SOURCE}"; else echo "rc=1"; fi')
	cases = (
		([plan, hold], {}, "rc=0 id=2 reason=heal_scope_plan_out_of_scope source=plan"),
		([plan, _rest_comment(_heal_scope_hold_body(123), "2026-12-09T00:00:01Z", cid=2, assoc="NONE", login="x")], {}, "rc=1"),
		([plan, _rest_comment(_heal_scope_hold_body(124), "2026-12-09T00:00:01Z", cid=2)], {}, "rc=1"),
		([plan, _rest_comment(_heal_scope_hold_body(123, "path_not_granted"), "2026-12-09T00:00:01Z", cid=2)], {}, "rc=1"),
		([plan, _rest_comment(_heal_scope_hold_body(123, "heal_scope_check_unavailable"), "2026-12-09T00:00:01Z", cid=2)], {}, "rc=1"),
		([plan, _rest_comment(_heal_scope_hold_body(123, "heal_scope_unverified"), "2026-12-09T00:00:01Z", cid=2)], {}, "rc=1"),
		([plan, _rest_comment(_heal_scope_hold_body(123, "heal_scope_plan_paths_missing"), "2026-12-09T00:00:01Z", cid=2)], {}, "rc=1"),
		([hold, _rest_comment(ORDINARY_PLAN, "2026-12-09T00:00:05Z", cid=3)], {}, "rc=1"),
		([hold], {}, "rc=0 id=2 reason=heal_scope_plan_out_of_scope source=plan"),
		([plan, hold], {"STALL_APPROVE_HEAL_SCOPE_HOLD_GUARD_ENABLED": "False"}, "rc=1"),
		([plan, hold], {"STALL_APPROVE_HEAL_SCOPE_HOLD_GUARD_ENABLED": "maybe"}, "rc=0 id=2"),
	)
	for comments, env, expected in cases:
		result = _run_helper(check, env=dict(env, COMMENTS=json.dumps(comments)))
		assert expected in result.stdout, (comments, env, result.stdout, result.stderr)
	for bad in ("{not json", '{"a": 1}', ""):
		result = _run_helper(check, env={"COMMENTS": bad})
		assert "rc=1" in result.stdout, (bad, result.stdout)
	invalid_issue = _run_helper(check.replace(" 123 ", " 0x1 "), env={"COMMENTS": json.dumps([plan, hold])})
	assert "rc=1" in invalid_issue.stdout


# --- #12602: idle-PR exclusion and aged-hold release -------------------------


def _hours_ago(hours: float) -> str:
	moment = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours)
	return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _wip_cap_lines(result: subprocess.CompletedProcess) -> list[str]:
	return [line for line in result.stdout.split("CALLS_BEGIN")[0].splitlines() if line.startswith("PIPELINE_WIP_CAP ")]


def _aged_node(number: int, hours: float) -> dict:
	return _held_node(number, _hours_ago(hours), plan_at=_hours_ago(hours + 1))


def test_wip_cap_idle_labelled_pr_is_not_in_flight() -> None:
	idle = _pulls(1, 2, labels={2: ("ai:review-blocked",)}, updated_at={2: _hours_ago(48)})
	result = _wip_helper(WIP_CHECK, pulls=idle)
	assert "rc=1 reason=slot_free in_flight=1 cap=2" in result.stdout, result.stdout
	assert "PIPELINE_WIP_CAP outcome=pass issue=123 in_flight=1 cap=2 reason=slot_free idle_excluded=1" in result.stdout
	# The ai:implementing label of the issue behind an idle PR does not add it back.
	implementing = _wip_helper(WIP_CHECK, pulls=idle, implementing=[{"number": 2}])
	assert "rc=1 reason=slot_free in_flight=1 cap=2" in implementing.stdout, implementing.stdout
	# A recent labelled PR, an old unlabelled PR, a bad or future updated_at keep counting.
	for name, pulls in (
		("recent", _pulls(1, 2, labels={2: ("ai:review-blocked",)}, updated_at={2: _hours_ago(1)})),
		("unlabelled", _pulls(1, 2, labels={2: ("ai:priority",)}, updated_at={2: _hours_ago(48)})),
		("no_labels_key", _pulls(1, 2, updated_at={2: _hours_ago(48)})),
		("bad_time", _pulls(1, 2, labels={2: ("ai:blocked",)}, updated_at={2: "not-a-date"})),
		("future", _pulls(1, 2, labels={2: ("ai:needs-human",)}, updated_at={2: _hours_ago(-48)})),
		("missing_time", _pulls(1, 2, labels={2: ("ai:blocked",)}))):
		held = _wip_helper(WIP_CHECK, pulls=pulls)
		assert "rc=0 reason=cap_reached in_flight=2 cap=2" in held.stdout, (name, held.stdout)
		assert "reason=cap_reached idle_excluded=0" in held.stdout, (name, held.stdout)
	# An idle PR stays an open PR, so a #12469 triage follow-up of it still passes.
	triage_pulls = _pulls(1, 2, 3, labels={3: ("ai:review-blocked",)}, updated_at={3: _hours_ago(30)})
	triage = _wip_helper(WIP_CHECK, pulls=triage_pulls, env={"LABELS": TRIAGE_LABELS, "BODY": TRIAGE_BODY(9003)})
	assert "rc=1 reason=followup_of_in_flight_pr in_flight=2 cap=2" in triage.stdout, triage.stdout
	# An issue whose own PR is idle is still work already in flight.
	own = _wip_helper(WIP_CHECK, pulls=_pulls(1, 2, 123, labels={123: ("ai:blocked",)}, updated_at={123: _hours_ago(48)}))
	assert "rc=1 reason=already_in_flight" in own.stdout, own.stdout
	# A custom label list replaces the default one.
	custom_pulls = _pulls(1, 2, labels={2: ("stuck",)}, updated_at={2: _hours_ago(48)})
	custom = _wip_helper(WIP_CHECK, pulls=custom_pulls, env={"PIPELINE_WIP_IDLE_PR_LABELS": " stuck , other"})
	assert "rc=1 reason=slot_free in_flight=1" in custom.stdout, custom.stdout
	default_only = _wip_helper(WIP_CHECK, pulls=idle, env={"PIPELINE_WIP_IDLE_PR_LABELS": "stuck"})
	assert "rc=0 reason=cap_reached in_flight=2" in default_only.stdout, default_only.stdout
	# The hours threshold is honoured, and an invalid value warns once and uses 24.
	short = _wip_helper(WIP_CHECK, pulls=idle, env={"PIPELINE_WIP_IDLE_PR_HOURS": "72"})
	assert "rc=0 reason=cap_reached in_flight=2" in short.stdout, short.stdout
	bad = _wip_helper(WIP_CHECK + "\n" + WIP_CHECK, pulls=idle, env={"PIPELINE_WIP_IDLE_PR_HOURS": "soon"})
	assert bad.stdout.count("rc=1 reason=slot_free in_flight=1") == 2, bad.stdout
	assert bad.stderr.count("::warning::PIPELINE_WIP_IDLE_PR_HOURS has an invalid value; using 24.") == 1, bad.stderr
	# No new GitHub call: the pulls read, the ai:implementing read (under the cap) and the queue read, as before.
	assert _wip_calls(result) == ["api repos/owner/repo/pulls?state=open&per_page=100",
		"api -X GET repos/owner/repo/issues -f state=open -f labels=ai:implementing -F per_page=100", "api graphql"], _wip_calls(result)


def test_wip_cap_aged_head_of_queue_released_within_overflow() -> None:
	snippet = _wip_check_issue(123) + 'echo "set=${PIPELINE_WIP_IN_FLIGHT_CACHE}"\n'
	queue = _gql(held=(_aged_node(123, 100), _aged_node(301, 50)))
	released = _queue_helper(snippet, graphql=queue, pulls=_pulls(1, 2))
	assert "rc[123]=1 reason=aged_release" in released.stdout, (released.stdout, released.stderr)
	assert "PIPELINE_WIP_CAP outcome=pass issue=123 in_flight=2 cap=2 reason=aged_release idle_excluded=0" in released.stdout
	assert "set=[1,2,123]" in released.stdout
	assert _wip_calls(released).count("api graphql") == 1
	three = _queue_helper(snippet, graphql=queue, pulls=_pulls(1, 2, 3))
	assert "rc[123]=1 reason=aged_release" in three.stdout, three.stdout
	# At cap + overflow (2 + 2) the hold stays.
	full = _queue_helper(snippet, graphql=queue, pulls=_pulls(1, 2, 3, 4))
	assert "rc[123]=0 reason=cap_reached" in full.stdout, full.stdout
	assert "set=[1,2,3,4]" in full.stdout
	# Not the head of the queue, or a hold younger than the maximum: held.
	behind = _queue_helper(snippet, graphql=_gql(held=(_aged_node(301, 200), _aged_node(123, 100))), pulls=_pulls(1, 2))
	assert "rc[123]=0 reason=cap_reached" in behind.stdout, behind.stdout
	young = _queue_helper(snippet, graphql=_gql(held=(_aged_node(123, 10),)), pulls=_pulls(1, 2))
	assert "rc[123]=0 reason=cap_reached" in young.stdout, young.stdout
	# A head entry already in flight does not block the next one.
	head_in_flight = _queue_helper(snippet, graphql=_gql(held=(_aged_node(301, 200), _aged_node(123, 100))),
		pulls=_pulls(1, 301))
	assert "rc[123]=1 reason=aged_release" in head_in_flight.stdout, head_in_flight.stdout
	# A head entry whose own PR is idle (already in flight for itself) does not block the next one either.
	head_idle = _queue_helper(snippet, graphql=_gql(held=(_aged_node(301, 200), _aged_node(123, 100))),
		pulls=_pulls(1, 2, 301, labels={301: ("ai:blocked",)}, updated_at={301: _hours_ago(48)}))
	assert "rc[123]=1 reason=aged_release" in head_idle.stdout, head_idle.stdout
	# A truncated held page or a failed queue read never releases.
	truncated = _queue_helper(snippet, graphql=_gql(held=(_aged_node(123, 100),), held_next=True), pulls=_pulls(1, 2))
	assert "rc[123]=0 reason=cap_reached" in truncated.stdout, truncated.stdout
	failed = _queue_helper(snippet, graphql=queue, pulls=_pulls(1, 2), env={"GRAPHQL_FAIL": "true"})
	assert "rc[123]=0 reason=cap_reached" in failed.stdout, failed.stdout
	# PIPELINE_WIP_AGED_OVERFLOW=0: free slots only, so never above the cap.
	no_overflow = _queue_helper(snippet, graphql=queue, pulls=_pulls(1, 2), env={"PIPELINE_WIP_AGED_OVERFLOW": "0"})
	assert "rc[123]=0 reason=cap_reached" in no_overflow.stdout, no_overflow.stdout
	# The maximum hold age is honoured, and invalid values warn once and use the defaults.
	longer = _queue_helper(snippet, graphql=queue, pulls=_pulls(1, 2), env={"PIPELINE_WIP_MAX_HOLD_HOURS": "120"})
	assert "rc[123]=0 reason=cap_reached" in longer.stdout, longer.stdout
	bad = _queue_helper(snippet, graphql=queue, pulls=_pulls(1, 2),
		env={"PIPELINE_WIP_MAX_HOLD_HOURS": "x", "PIPELINE_WIP_AGED_OVERFLOW": "-1"})
	assert "rc[123]=1 reason=aged_release" in bad.stdout, bad.stdout
	assert bad.stderr.count("::warning::PIPELINE_WIP_MAX_HOLD_HOURS has an invalid value; using 72.") == 1
	assert bad.stderr.count("::warning::PIPELINE_WIP_AGED_OVERFLOW has an invalid value; using 2.") == 1


def test_wip_cap_one_aged_release_per_process() -> None:
	queue = _gql(held=(_aged_node(301, 200), _aged_node(302, 150)))
	snippet = _wip_check_issue(301) + _wip_check_issue(302) + _wip_check_issue(301) + 'echo "set=${PIPELINE_WIP_IN_FLIGHT_CACHE}"\n'
	result = _queue_helper(snippet, graphql=queue, pulls=_pulls(1, 2))
	lines = [line for line in result.stdout.split("CALLS_BEGIN")[0].splitlines() if line.startswith("rc[")]
	assert lines[0].startswith("rc[301]=1 reason=aged_release"), lines
	assert lines[1].startswith("rc[302]=0 reason=cap_reached"), lines
	# Re-checking the released issue is still not held.
	assert lines[2].startswith("rc[301]=1 reason=already_in_flight"), lines
	assert "set=[1,2,301]" in result.stdout
	assert _wip_calls(result).count("api graphql") == 1


def test_wip_cap_starvation_switches_off_keep_legacy_output() -> None:
	pulls = _pulls(1, 2, 3, labels={3: ("ai:review-blocked",)}, updated_at={3: _hours_ago(48)})
	queue = _gql(held=(_aged_node(123, 100),))
	off = {"PIPELINE_WIP_IDLE_PR_HOURS": "0", "PIPELINE_WIP_MAX_HOLD_HOURS": "0"}
	result = _queue_helper(WIP_CHECK, graphql=queue, pulls=pulls, env=off)
	assert "rc=0 reason=cap_reached in_flight=3 cap=2" in result.stdout, result.stdout
	assert _wip_cap_lines(result) == ["PIPELINE_WIP_CAP outcome=held issue=123 in_flight=3 cap=2 reason=cap_reached"]
	assert "idle_excluded=" not in result.stdout
	assert _wip_calls(result) == ["api repos/owner/repo/pulls?state=open&per_page=100", "api graphql"]
	assert result.stderr == ""
	# Below the cap the legacy line is unchanged too.
	free = _queue_helper(WIP_CHECK, graphql=_gql(), pulls=_pulls(1), env=off)
	assert _wip_cap_lines(free) == ["PIPELINE_WIP_CAP outcome=pass issue=123 in_flight=1 cap=2 reason=slot_free"]
	# Lines for checks that never read the in-flight set carry no idle field.
	exempt = _wip_helper(WIP_CHECK, pulls=_pulls(1, 2), env={"ROUTE": "true"})
	assert _wip_cap_lines(exempt) == ["PIPELINE_WIP_CAP outcome=skipped issue=123 in_flight=unknown cap=2 reason=priority_exempt"]


def test_wip_cap_idle_default_covers_lease_waiters_and_hold_labels() -> None:
	"""#12676: lease waiters and PRs parked on a hold label are idle by default, after the same wait."""
	parked = {n: (("ai:merge-lease-wait",) if n % 2 else ("ai:needs-human",)) for n in range(4, 24)}
	old = _pulls(*range(1, 24), labels=parked, updated_at={n: _hours_ago(48) for n in parked})
	result = _wip_helper(WIP_CHECK, pulls=old, env={"PIPELINE_WIP_CAP": "5"})
	assert "rc=1 reason=slot_free in_flight=3 cap=5" in result.stdout, result.stdout
	assert "PIPELINE_WIP_CAP outcome=pass issue=123 in_flight=3 cap=5 reason=slot_free idle_excluded=20" in result.stdout
	# The same PRs updated within the idle-hours window still count.
	recent = _pulls(*range(1, 24), labels=parked, updated_at={n: _hours_ago(1) for n in parked})
	held = _wip_helper(WIP_CHECK, pulls=recent, env={"PIPELINE_WIP_CAP": "5"})
	assert "rc=0 reason=cap_reached in_flight=23 cap=5" in held.stdout, held.stdout
	assert "reason=cap_reached idle_excluded=0" in held.stdout, held.stdout
	# An explicit label list without the lease label keeps lease waiters counted.
	custom = _wip_helper(WIP_CHECK, pulls=old, env={"PIPELINE_WIP_CAP": "5", "PIPELINE_WIP_IDLE_PR_LABELS": "ai:review-blocked"})
	assert "rc=0 reason=cap_reached in_flight=23 cap=5" in custom.stdout, custom.stdout
	# PIPELINE_WIP_IDLE_PR_HOURS=0 keeps the legacy count and line.
	off = _wip_helper(WIP_CHECK, pulls=old, env={"PIPELINE_WIP_CAP": "5", "PIPELINE_WIP_IDLE_PR_HOURS": "0"})
	assert "rc=0 reason=cap_reached in_flight=23 cap=5" in off.stdout, off.stdout
	assert "idle_excluded=" not in off.stdout
	# The two hold labels are idle by default too.
	hold_labels = _pulls(1, 2, 3, labels={2: ("ai:destructive-blocked",), 3: ("ai:scope-blocked",)},
		updated_at={2: _hours_ago(48), 3: _hours_ago(48)})
	holds = _wip_helper(WIP_CHECK, pulls=hold_labels)
	assert "rc=1 reason=slot_free in_flight=1 cap=2" in holds.stdout, holds.stdout
	assert "reason=slot_free idle_excluded=2" in holds.stdout, holds.stdout
	# A listing of 100 or more PRs still fails open, labelled or not.
	many = {n: ("ai:merge-lease-wait",) for n in range(4, 101)}
	truncated = _wip_helper(WIP_CHECK, pulls=_pulls(*range(1, 101), labels=many,
		updated_at={n: _hours_ago(48) for n in many}), env={"PIPELINE_WIP_CAP": "5"})
	assert "rc=1 reason=in_flight_lookup_failed" in truncated.stdout, truncated.stdout


def test_wip_cap_hold_comment_names_idle_labels() -> None:
	"""#12676: the hold comment names the idle labels and window the in-flight count leaves out."""
	def body(reason: str, env: dict | None = None) -> str:
		snippet = (f'PIPELINE_WIP_HOLD_REASON={reason} PIPELINE_WIP_HOLD_IN_FLIGHT=2 PIPELINE_WIP_HOLD_CAP=2 '
			'PIPELINE_WIP_HOLD_QUEUED=1 pipeline_wip_cap_hold_comment owner/repo 123')
		result = _queue_helper(snippet, graphql=None, pulls=_pulls(1), env={"COMMENTS_RESPONSE": "[]", **(env or {})})
		return result.stdout + "\n".join(_wip_calls(result))

	for reason, headline in (("cap_reached", "pipeline pull requests are already in review or CI (cap 2)"),
		("queue_waiting", "plus 1 older held issues fill the cap (2)")):
		text = body(reason)
		assert headline in text, (reason, text)
		assert "`ai:merge-lease-wait`" in text and "`ai:needs-human`" in text and "`ai:scope-blocked`" in text, (reason, text)
		assert "not updated for 24 hours are not counted." in text, (reason, text)
		off = body(reason, {"PIPELINE_WIP_IDLE_PR_HOURS": "0"})
		assert headline in off, (reason, off)
		assert "ai:merge-lease-wait" not in off and "not updated for" not in off, (reason, off)
		custom = body(reason, {"PIPELINE_WIP_IDLE_PR_LABELS": "stuck", "PIPELINE_WIP_IDLE_PR_HOURS": "6"})
		assert "labelled `stuck` and not updated for 6 hours are not counted." in custom, (reason, custom)
		assert "ai:merge-lease-wait" not in custom, (reason, custom)
	# Backticks in a configured label cannot leave the code span.
	quoted = body("cap_reached", {"PIPELINE_WIP_IDLE_PR_LABELS": "a`b"})
	assert "labelled `ab` and not updated" in quoted, quoted


def test_wip_cap_starvation_vars_wired_in_workflows() -> None:
	names = ("PIPELINE_WIP_IDLE_PR_HOURS", "PIPELINE_WIP_IDLE_PR_LABELS", "PIPELINE_WIP_MAX_HOLD_HOURS",
		"PIPELINE_WIP_AGED_OVERFLOW")

	def env_blocks(node: object) -> list[dict]:
		found: list[dict] = []
		if isinstance(node, dict):
			if "PIPELINE_WIP_CAP" in node:
				found.append(node)
			for value in node.values():
				found.extend(env_blocks(value))
		elif isinstance(node, list):
			for value in node:
				found.extend(env_blocks(value))
		return found

	for path, minimum in ((PLAN_WF, 1), (POLL_WF, 5)):
		blocks = env_blocks(yaml.safe_load(path.read_text(encoding="utf-8")))
		assert len(blocks) >= minimum, (path, len(blocks))
		for block in blocks:
			for name in names:
				assert block.get(name) == "${{ vars." + name + " || '' }}", (path, name)


def test_wip_cap_aged_release_counts_implementing_issues_above_the_cap() -> None:
	"""#12602 review: at the cap the in-flight read skips ai:implementing, so an aged release reads it first."""
	snippet = _wip_check_issue(123) + 'echo "set=${PIPELINE_WIP_IN_FLIGHT_CACHE}"\n'
	queue = _gql(held=(_aged_node(123, 100),))
	implementing_call = "api -X GET repos/owner/repo/issues -f state=open -f labels=ai:implementing -F per_page=100"
	# Issues earlier aged releases approved (labelled ai:implementing, no PR yet) fill cap + overflow.
	full = _queue_helper(snippet, graphql=queue, pulls=_pulls(1, 2, 3), implementing=[{"number": 5}])
	assert "rc[123]=0 reason=cap_reached" in full.stdout, full.stdout
	assert "PIPELINE_WIP_CAP outcome=held issue=123 in_flight=4 cap=2 reason=cap_reached" in full.stdout, full.stdout
	assert _wip_calls(full).count(implementing_call) == 1
	# One below cap + overflow: released, and the merged set is kept.
	one = _queue_helper(snippet, graphql=queue, pulls=_pulls(1, 2), implementing=[{"number": 5}])
	assert "rc[123]=1 reason=aged_release" in one.stdout, one.stdout
	assert "in_flight=3 cap=2 reason=aged_release" in one.stdout, one.stdout
	assert "set=[1,2,5,123]" in one.stdout
	# A failed ai:implementing read keeps the legacy hold.
	failed = _queue_helper(snippet, graphql=queue, pulls=_pulls(1, 2), env={"IMPLEMENTING_FAIL": "true"})
	assert "rc[123]=0 reason=cap_reached" in failed.stdout, failed.stdout
	# No aged candidate: no extra read at the cap.
	young = _queue_helper(snippet, graphql=_gql(held=(_aged_node(123, 10),)), pulls=_pulls(1, 2))
	assert implementing_call not in _wip_calls(young)
