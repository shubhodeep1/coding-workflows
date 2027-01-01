#!/usr/bin/env python3
"""Contract tests for plan auto-approve issue-state fetch hardening."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent
PLAN_WF = REPO_ROOT / ".github" / "workflows" / "plan.yml"
GUARD_SCRIPT = REPO_ROOT / "scripts" / "files_touched_scope_guard.py"
HEAL_SCRIPT = REPO_ROOT / "scripts" / "workflow_failure_heal.py"
PARTIAL_DELIVERY_SCRIPT = REPO_ROOT / "scripts" / "partial_delivery.py"
HEAL_CF_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "heal_counterfactual" / "issue_8241_plan.md"
ORDINARY_PLAN = "Implementation Plan\n\n### 1. Files likely to change\n- `src/app.py`\n- `README.md`\n"
SECURITY_FINDING_PLAN = "Implementation Plan\n\n### 1. Files likely to change\n- `scripts/security_audit.sh`\n"
GRANTED_PLAN = (
	"Implementation Plan\n\n### 1. Files likely to change\n"
	"- `scripts/security_audit.sh`\n- `.github/workflows/security-audit.yml`\n- `README.md`\n"
)


def _workflow_text() -> str:
	return PLAN_WF.read_text(encoding="utf-8")


def _step_block(text: str, step_name: str) -> str:
	marker = f"- name: {step_name}"
	start = text.find(marker)
	assert start != -1, f"Missing workflow step: {step_name}"
	next_step = text.find("\n      - name:", start + len(marker))
	if next_step == -1:
		return text[start:]
	return text[start:next_step]


def test_auto_approve_step_uses_safe_issue_state_fetch() -> None:
	block = _step_block(_workflow_text(), "Auto-approve clear plan")

	# plan.yml calls the support bundle copy (stuck-states plan P2a); the
	# kill switch keeps the bare scripts/ path through the `:-scripts` default.
	assert (
		'source scripts/gh_helpers.sh 2>/dev/null || true' in block
		or 'source "${SUPPORT_SCRIPTS_DIR:-scripts}/gh_helpers.sh" 2>/dev/null || true' in block
	)
	assert 'type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }' in block
	assert 'type _safe_gh_jq >/dev/null 2>&1 || _safe_gh_jq() {' in block
	assert 'if ! _tmpf=$(mktemp "${TMPDIR:-/tmp}/_safe_gh_jq.XXXXXX" 2>/dev/null); then' in block
	assert 'echo "::error::_safe_gh_jq: failed to create temp file (mktemp failed); aborting without running: $*" >&2' in block
	assert 'if gh api "$@" > "${_tmpf}"; then' in block
	assert '_tmpf="$(mktemp "${TMPDIR:-/tmp}/_safe_gh_jq.XXXXXX" 2>/dev/null)" || return 1' not in block
	assert 'if gh api "$@" > "${_tmpf}" 2>/dev/null; then' not in block
	assert 'CURRENT_ISSUE_JSON="$(gh_retry _safe_gh_jq "repos/${PLAN_STEP_REPO}/issues/${ISSUE_NUMBER}" 2>/dev/null)"' in block
	assert 'CURRENT_STATE="$(printf \'%s\' "${CURRENT_ISSUE_JSON}" | jq -er' in block
	assert '.user.type == "User"' in block
	assert '.author_association | IN("OWNER", "MEMBER", "COLLABORATOR")' in block
	assert '.user.type == "Bot" and .user.login == "github-actions[bot]"' in block
	assert '|| echo "open"' not in block
	assert (
		'CURRENT_STATE="$(gh_retry gh api "repos/${PLAN_STEP_REPO}/issues/${ISSUE_NUMBER}" '
		'--jq \'.state // "open"\' 2>/dev/null || echo "open")"'
	) not in block


def test_auto_approve_step_preserves_outputs_and_comment_payload() -> None:
	block = _step_block(_workflow_text(), "Auto-approve clear plan")

	assert 'echo "auto_approved=false" >> "$GITHUB_OUTPUT"' in block
	assert 'if [ "${CURRENT_STATE}" = "closed" ]; then' in block
	assert 'echo "auto_approved=true" >> "$GITHUB_OUTPUT"' in block
	assert 'gh_retry gh api "repos/${PLAN_STEP_REPO}/issues/${ISSUE_NUMBER}/comments" \\' in block
	# Issue #8512: the first line gains " [repro-required]" only on the REPRODUCIBLE path;
	# with the tag empty the body is unchanged.
	assert ("-f body=\"/approved [auto-approved-by-plan]${heal_cf_approval_tag}\""
		"$'\\n\\nAuto approval was posted because AUTO_IMPLEMENT_ON_CLEAR_PLAN is enabled.'") in block
	assert 'heal_cf_approval_tag=""' in block
	assert 'echo "AUTO_IMPLEMENT_ON_CLEAR_PLAN disabled; skipping auto-approval comment."' in block


def _auto_approve_script() -> str:
	workflow = yaml.safe_load(_workflow_text())
	step = next(step for step in workflow["jobs"]["plan"]["steps"] if step.get("name") == "Auto-approve clear plan")
	# The repository reaches the body through the step's PLAN_STEP_REPO env
	# (no expression in the run: body); _run_auto_approve sets it.
	assert "${{" not in step["run"]
	return step["run"]


def _run_auto_approve(issue, *, plan_text: str = ORDINARY_PLAN, fetch_fails: bool = False,
	gate_flag: str | None = None, login: str = "pipeline-bot", comments: list | None = None,
	posts_out: list | None = None, patches_out: list | None = None, patch_fails: bool = False,
	graphql: dict | None = None, graphql_fails: bool = False, heal_fix_flag: str | None = None,
	graphql_calls_out: list | None = None, split_stub_rc: int | None = None,
	split_env_out: dict | None = None, extra_env: dict | None = None,
	heal_cf_flag: str = "false", inventory: bool = False, label_calls_out: list | None = None,
	label_response: list | None = None, label_fails: bool = False) -> tuple[bool, str, str]:
	"""Run the shipped step against a fake gh; returns (posted, stdout, output file).

	Every other API write (the hold comment) is appended to ``posts_out``;
	issue-body PATCH calls (the Q108 pipeline plan grant) to ``patches_out``.
	With ``split_stub_rc``, a stub scripts/plan_split_dispatch.sh exits with
	that code and its environment lands in ``split_env_out``. With
	``inventory``, the checkout holds docs/INVENTORY.md (#10064). Issue-label
	POST / DELETE calls (#11780) land in ``label_calls_out``; the POST answers
	``label_response`` (default: the label was added) or fails.
	"""
	with tempfile.TemporaryDirectory() as workdir:
		tmp_path = Path(workdir)
		(tmp_path / "scripts").mkdir()
		shutil.copy(GUARD_SCRIPT, tmp_path / "scripts" / "files_touched_scope_guard.py")
		shutil.copy(HEAL_SCRIPT, tmp_path / "scripts" / "workflow_failure_heal.py")
		shutil.copy(PARTIAL_DELIVERY_SCRIPT, tmp_path / "scripts" / "partial_delivery.py")
		if inventory:
			(tmp_path / "docs").mkdir()
			(tmp_path / "docs" / "INVENTORY.md").write_text("# Inventory\n", encoding="utf-8")
		(tmp_path / "scripts" / "gh_helpers.sh").write_text(
			'gh_retry() { "$@"; }\n'
			'_safe_gh_jq() { gh api "$@"; }\n'
			'gh() {\n'
			'  if [ "$2" = "repos/owner/repo/issues/123" ]; then\n'
			'    [ "${FETCH_FAIL}" = "false" ] || return 1\n'
			'    printf "%s" "${ISSUE_RESPONSE}"\n'
			'  elif [ "$2" = "user" ]; then\n'
			'    printf "%s\\n" "${PIPELINE_LOGIN}"\n'
			'  elif [ "$2" = "graphql" ]; then\n'
			'    [ "${GRAPHQL_FAIL}" = "false" ] || return 1\n'
			'    printf "%s\\n" "$*" >> "${GRAPHQL_LOG}"\n'
			'    printf "%s" "${GRAPHQL_RESPONSE}"\n'
			'  elif [ "$2" = "-X" ] && [ "$3" = "PATCH" ]; then\n'
			'    [ "${PATCH_FAIL}" = "false" ] || return 1\n'
			'    printf "%s\\n<<END>>\\n" "$*" >> "${PATCH_LOG}"\n'
			'  elif [ "$2" = "-X" ] && { [ "$3" = "POST" ] || [ "$3" = "DELETE" ]; }; then\n'
			'    printf "%s\\n" "$*" >> "${LABEL_LOG}"\n'
			'    [ "$3" = "DELETE" ] && return 0\n'
			'    [ "${LABEL_FAIL}" = "false" ] || return 1\n'
			'    printf "%s" "${LABEL_RESPONSE}"\n'
			'  elif [ "$2" = "--paginate" ]; then\n'
			'    printf "%s" "${COMMENTS_RESPONSE}"\n'
			'  else\n'
			'    printf "%s\\n<<END>>\\n" "$*" >> "${POST_LOG}"\n'
			'  fi\n'
			'}\n'
			'sleep() { :; }\n',
			encoding="utf-8",
		)
		split_env_file = tmp_path / "split_env.json"
		if split_stub_rc is not None:
			(tmp_path / "scripts" / "plan_split_dispatch.sh").write_text(
				"python3 -c 'import json, os, sys; json.dump({k: os.environ.get(k, \"\") for k in "
				"(\"REPO\", \"ISSUE_NUMBER\", \"PLAN_PATH_COUNT\", \"PLAN_SPLIT_TO_PROJECT_ENABLED\")} "
				"| {\"plan\": open(os.environ[\"PLAN_FILE\"]).read(), \"issue\": json.load(open(os.environ[\"ISSUE_JSON_FILE\"]))}, "
				f"open(sys.argv[1], \"w\"))' {split_env_file}\nexit {split_stub_rc}\n",
				encoding="utf-8",
			)
		plan_file = tmp_path / "codex_output.txt"
		plan_file.write_text(plan_text, encoding="utf-8")
		output_path = tmp_path / "output"
		post_log = tmp_path / "posts"
		patch_log = tmp_path / "patches"
		graphql_log = tmp_path / "graphql"
		label_log = tmp_path / "labels"
		env = os.environ.copy()
		for name in ("BASH_ENV", "ENV", "WORKSPACE_PATH", "AUTOMATION_PATH_PLAN_AUTO_APPROVAL_ENABLED",
			"ALLOW_WORKFLOW_EDITS", "PLAN_FILE", "GITHUB_STEP_SUMMARY", "HEAL_PLAN_GRANT_BODY_EDIT_FIX_ENABLED",
			"ENFORCE_FILES_TOUCHED", "ALLOW_OUT_OF_SCOPE_FILES", "PLAN_FILES_TOUCHED_GATE_ENABLED",
			"HEAL_COUNTERFACTUAL_GATE_ENABLED", "HEAL_ROUTE", "PLAN_COMMENT_ID"):
			env.pop(name, None)
		env.update({
			"GITHUB_OUTPUT": str(output_path),
			"PLAN_STEP_REPO": "owner/repo",
			"ISSUE_NUMBER": "123",
			"ISSUE_RESPONSE": issue if isinstance(issue, str) else json.dumps(issue),
			"FETCH_FAIL": str(fetch_fails).lower(),
			"POST_LOG": str(post_log),
			"PATCH_LOG": str(patch_log),
			"PATCH_FAIL": str(patch_fails).lower(),
			"GRAPHQL_LOG": str(graphql_log),
			"LABEL_LOG": str(label_log),
			"LABEL_FAIL": str(label_fails).lower(),
			"LABEL_RESPONSE": json.dumps([{"name": "ai:awaiting-approval"}] if label_response is None else label_response),
			"GRAPHQL_FAIL": str(graphql_fails).lower(),
			"GRAPHQL_RESPONSE": json.dumps(graphql or {}),
			"COMMENTS_RESPONSE": json.dumps(comments or []),
			"PIPELINE_LOGIN": login,
			"AUTO_IMPLEMENT_ON_CLEAR_PLAN": "true",
			"CODEX_OUTPUT_FILE": str(plan_file),
			"RUNNER_TEMP": str(tmp_path),
			# The heal-scope cases below predate the #8249 counterfactual gate,
			# so it is off unless a test turns it on.
			"HEAL_COUNTERFACTUAL_GATE_ENABLED": heal_cf_flag,
		})
		if gate_flag is not None:
			env["AUTOMATION_PATH_PLAN_AUTO_APPROVAL_ENABLED"] = gate_flag
		if heal_fix_flag is not None:
			env["HEAL_PLAN_GRANT_BODY_EDIT_FIX_ENABLED"] = heal_fix_flag
		if extra_env:
			env.update(extra_env)
		result = subprocess.run(["bash", "-c", _auto_approve_script()], cwd=tmp_path, env=env, text=True,
			capture_output=True, check=True)
		posts = [entry for entry in (post_log.read_text(encoding="utf-8") if post_log.exists() else "").split("\n<<END>>\n")
			if entry.strip()]
		approvals = [entry for entry in posts if "/approved [auto-approved-by-plan]" in entry]
		posted = bool(approvals)
		others = [entry for entry in posts if entry not in approvals]
		# The only other write the step may make is the hold comment, and
		# never alongside an approval.
		assert all("<!-- ai:automation-path-plan-hold:v1 " in entry or "<!-- ai:heal-counterfactual-hold:v1 " in entry
			for entry in others), others
		assert not (posted and others), posts
		patches = [entry for entry in (patch_log.read_text(encoding="utf-8") if patch_log.exists() else "").split("\n<<END>>\n")
			if entry.strip()]
		# A body write only ever precedes an approval (or a failed one, which holds).
		assert not patches or posted or patch_fails, (patches, posts)
		if posts_out is not None:
			posts_out.extend(others)
		if patches_out is not None:
			patches_out.extend(patches)
		if label_calls_out is not None and label_log.exists():
			label_calls_out.extend(label_log.read_text(encoding="utf-8").splitlines())
		if graphql_calls_out is not None and graphql_log.exists():
			graphql_calls_out.extend(graphql_log.read_text(encoding="utf-8").splitlines())
		if split_env_out is not None and split_env_file.exists():
			split_env_out.update(json.loads(split_env_file.read_text(encoding="utf-8")))
		return posted, result.stdout, output_path.read_text(encoding="utf-8")


def test_auto_approve_checks_live_author_before_posting() -> None:
	cases = [
		({"state": "open", "user": {"type": "User", "login": "maintainer"}, "author_association": "OWNER"}, False, None, True),
		({"state": "open", "user": {"type": "User"}, "author_association": "MEMBER"}, False, None, True),
		({"state": "open", "user": {"type": "User"}, "author_association": "COLLABORATOR"}, False, None, True),
		({"state": "open", "user": {"type": "Bot", "login": "github-actions[bot]"}, "author_association": "NONE"}, False, None, True),
		({"state": "closed", "user": {"type": "User"}, "author_association": "OWNER"}, False, "issue_closed", False),
		({"state": "open", "user": {"type": "User"}, "author_association": "NONE"}, False, "untrusted_issue_author", False),
		({"state": "open", "user": {"type": "Bot", "login": "other[bot]"}}, False, "untrusted_issue_author", False),
		({"state": "open", "user": {"type": "User", "login": "github-actions[bot]"}}, False, "untrusted_issue_author", False),
		({"state": "open", "user": {"type": "Bot", "login": "github-actions[bot]"}}, False, None, True),
		({"state": "open", "user": {}}, False, "untrusted_issue_author", False),
		({"user": {"type": "User"}, "author_association": "OWNER"}, False, "issue_state_unknown", False),
		("invalid-json", False, "issue_state_unknown", False),
		(None, True, "issue_lookup_failed", False),
	]
	for issue, fetch_fails, expected_reason, approved in cases:
		posted, stdout, output = _run_auto_approve(issue, fetch_fails=fetch_fails)
		assert f"auto_approved={str(approved).lower()}" in output, (issue, stdout)
		assert posted == approved
		if not approved:
			assert f"reason={expected_reason} outcome=defer" in stdout


# --- #11780: an automatic /approved needs a confirmed ai:awaiting-approval ---

def test_auto_approve_requires_confirmed_awaiting_label() -> None:
	labelled = {"state": "open", "user": {"type": "User", "login": "maintainer"}, "author_association": "OWNER",
		"labels": [{"name": "ai:awaiting-approval"}]}
	unlabelled = {"state": "open", "user": {"type": "User", "login": "maintainer"}, "author_association": "OWNER",
		"labels": [{"name": "ai:planning"}]}
	# The label is already on the issue: no label write, approval posted.
	calls: list[str] = []
	posted, stdout, output = _run_auto_approve(labelled, label_calls_out=calls)
	assert posted and "auto_approved=true" in output, stdout
	assert calls == []
	# Missing: one repair (add confirmed from the response, then drop ai:planning), then approve.
	calls = []
	posted, stdout, output = _run_auto_approve(unlabelled, label_calls_out=calls)
	assert posted, stdout
	assert len(calls) == 2
	assert calls[0].startswith("api -X POST repos/owner/repo/issues/123/labels -f labels[]=ai:awaiting-approval")
	assert calls[1].startswith("api -X DELETE repos/owner/repo/issues/123/labels/ai%3Aplanning")
	assert "gate=awaiting_label reason=repaired outcome=continue issue=123" in stdout
	# The repair fails or the response does not show the label: never an /approved.
	for kwargs in ({"label_fails": True}, {"label_response": [{"name": "ai:planning"}]}, {"label_response": {"message": "x"}}):
		calls = []
		posted, stdout, output = _run_auto_approve(unlabelled, label_calls_out=calls, **kwargs)
		assert not posted, (kwargs, stdout)
		assert "auto_approved=true" not in output
		assert "AI_PHASE_GATE_V1 phase=plan gate=auto_approve reason=awaiting_label_missing outcome=defer issue=123" in stdout
		assert not any("DELETE" in call for call in calls)


def test_post_plan_adds_awaiting_label_before_removing_planning() -> None:
	block = _step_block(_workflow_text(), "Post implementation plan")
	add = block.index("-f 'labels[]=ai:awaiting-approval'")
	confirm = block.index('any(.[]?; (.name // "") == "ai:awaiting-approval")', add)
	remove = block.index("labels/ai%3Aplanning", confirm)
	assert add < confirm < remove
	assert "--add-label 'ai:awaiting-approval' --remove-label 'ai:planning'" not in block
	# A label add is idempotent: gh_retry may repeat both label POSTs.
	assert 'plan_awaiting_resp="$(GH_RETRY_IDEMPOTENT=true gh_retry gh api -X POST' in block
	assert "gate=awaiting_label reason=added outcome=continue" in block
	assert "gate=awaiting_label reason=add_unconfirmed outcome=defer" in block
	# The auto-approve gate reads the label before any /approved post.
	approve = _step_block(_workflow_text(), "Auto-approve clear plan")
	assert approve.index("reason=awaiting_label_missing") < approve.index("/approved [auto-approved-by-plan]")
	assert 'awaiting_repair_resp="$(GH_RETRY_IDEMPOTENT=true gh_retry gh api -X POST' in approve


_PIPELINE_ISSUE = {"state": "open", "number": 123, "user": {"type": "User", "login": "pipeline-bot"},
	"author_association": "OWNER", "body": "Security finding. No files_touched block."}
_GRANTED_ISSUE = {"state": "open", "number": 123, "user": {"type": "User", "login": "maintainer"},
	"author_association": "OWNER",
	"body": ("Fix it.\n\nfiles_touched:\n  - scripts/security_audit.sh\n  - .github/workflows/security-audit.yml\n"
		"  - README.md\n")}


def test_ungranted_security_finding_plan_is_held_with_flag_off() -> None:
	# Issue #6769: with the flag off, a pipeline-authored security finding
	# without files_touched is never auto-approved and nothing is written.
	patches: list[str] = []
	posted, stdout, output = _run_auto_approve(_PIPELINE_ISSUE, plan_text=SECURITY_FINDING_PLAN, gate_flag="false",
		patches_out=patches)
	assert not posted, stdout
	assert patches == []
	assert "auto_approve_hold_reason=automation_path_plan_auto_approval_disabled" in output
	assert ("AI_PHASE_GATE_V1 phase=plan gate=auto_approve reason=automation_path_plan_auto_approval_disabled "
		"outcome=defer issue=123 paths=scripts/security_audit.sh") in stdout


def test_pipeline_plan_grant_is_written_before_approval() -> None:
	# Q108: the open pipeline-author grant never approves on its own. With the
	# flag on (unset and empty included) the step writes an exact
	# files_touched block from the plan into the issue body, then approves.
	for flag in (None, "", "true"):
		patches: list[str] = []
		posted, stdout, output = _run_auto_approve(_PIPELINE_ISSUE, plan_text=SECURITY_FINDING_PLAN, gate_flag=flag,
			patches_out=patches)
		assert posted, (flag, stdout)
		assert "auto_approved=true" in output
		assert "PIPELINE_PLAN_GRANT issue=123 source=plan outcome=written" in stdout
		assert len(patches) == 1
		assert patches[0].startswith("api -X PATCH repos/owner/repo/issues/123 -f body=Security finding. No files_touched block.\n\n---\n")
		assert patches[0].endswith("<!-- ai:pipeline-plan-grant:v1 -->\nfiles_touched:\n  - scripts/security_audit.sh\n"
			"  - tests/**\n  - changelog.d/*\n  - agents.d/*")
		assert "PIPELINE_PLAN_GRANT_INVENTORY" not in stdout


def test_pipeline_plan_grant_adds_inventory_and_logs() -> None:
	# #10064: a plan that adds an inventoried path gets docs/INVENTORY.md in
	# the grant when the checkout has an inventory, and one log line.
	plan = "Implementation Plan\n\n### 1. Files likely to change\n- `scripts/new_helper.sh` (new)\n"
	patches: list[str] = []
	posted, stdout, output = _run_auto_approve(_PIPELINE_ISSUE, plan_text=plan, gate_flag="true",
		patches_out=patches, inventory=True)
	assert posted, stdout
	assert "auto_approved=true" in output
	assert len(patches) == 1
	assert patches[0].endswith("files_touched:\n  - scripts/new_helper.sh\n  - docs/INVENTORY.md\n"
		"  - tests/**\n  - changelog.d/*\n  - agents.d/*")
	assert "PIPELINE_PLAN_GRANT issue=123 source=plan outcome=written" in stdout
	assert ("PIPELINE_PLAN_GRANT_INVENTORY issue=123 source=plan outcome=added path=docs/INVENTORY.md "
		"trigger_paths=scripts/new_helper.sh") in stdout
	# Without the inventory in the checkout nothing changes.
	patches = []
	posted, stdout, _ = _run_auto_approve(_PIPELINE_ISSUE, plan_text=plan, gate_flag="true", patches_out=patches)
	assert posted and "docs/INVENTORY.md" not in patches[0]
	assert "PIPELINE_PLAN_GRANT_INVENTORY" not in stdout


def test_pipeline_plan_grant_write_failure_holds() -> None:
	posts: list[str] = []
	posted, stdout, output = _run_auto_approve(_PIPELINE_ISSUE, plan_text=SECURITY_FINDING_PLAN, gate_flag="true",
		patch_fails=True, posts_out=posts)
	assert not posted, stdout
	assert "PIPELINE_PLAN_GRANT issue=123 source=plan outcome=failed reason=issue_body_write_failed" in stdout
	assert "auto_approve_hold_reason=pipeline_plan_grant_write_failed" in output
	assert len(posts) == 1 and "could not run" in posts[0]


def test_pipeline_plan_grant_never_written_for_a_member_issue() -> None:
	# A maintainer-written issue without files_touched has no grant at all;
	# the pipeline never writes one for it.
	issue = dict(_GRANTED_ISSUE, body="Fix it. No allowlist.")
	patches: list[str] = []
	posted, stdout, _ = _run_auto_approve(issue, plan_text=SECURITY_FINDING_PLAN, gate_flag="true", patches_out=patches)
	assert not posted
	assert patches == []
	assert "reason=no_allowlist outcome=defer" in stdout


def test_fully_granted_plan_is_approved_only_with_flag_on() -> None:
	posted, stdout, output = _run_auto_approve(_GRANTED_ISSUE, plan_text=GRANTED_PLAN, gate_flag="true")
	assert posted, stdout
	assert "auto_approved=true" in output
	posted, stdout, output = _run_auto_approve(_GRANTED_ISSUE, plan_text=GRANTED_PLAN, gate_flag="false")
	assert not posted
	assert "reason=automation_path_plan_auto_approval_disabled outcome=defer" in stdout


def test_partial_grant_reports_missing_paths() -> None:
	issue = dict(_GRANTED_ISSUE, body="files_touched:\n  - scripts/security_audit.sh\n")
	posted, stdout, _ = _run_auto_approve(issue, plan_text=GRANTED_PLAN, gate_flag="true")
	assert not posted
	assert "reason=path_not_granted outcome=defer issue=123 paths=.github/workflows/security-audit.yml" in stdout


def test_ordinary_plan_unchanged_and_missing_plan_holds() -> None:
	posted, _, _ = _run_auto_approve(_PIPELINE_ISSUE, plan_text=ORDINARY_PLAN)
	assert posted
	posted, stdout, _ = _run_auto_approve(_PIPELINE_ISSUE, plan_text="")
	assert not posted
	assert "reason=plan_gate_error outcome=defer" in stdout


# --- Plan files outside files_touched (consumer #4795) ----------------------
# A plan that names a file outside the issue's files_touched list is held,
# because the implement-time files_touched guard would refuse the commit.

_SCOPED_ISSUE = {"state": "open", "number": 123, "user": {"type": "User", "login": "maintainer"},
	"author_association": "OWNER",
	"body": "Fix the poller.\n\nfiles_touched:\n  - backend/poll_telegram_mongo.py\n  - tests/test_poll_telegram_mongo.py\n"}
WIDENED_PLAN = (
	"Implementation Plan\n\n## Files likely to change\n- `backend/withdrawal_flow.py`\n"
	"- `backend/poll_telegram_mongo.py`\n- `tests/test_poll_telegram_mongo.py`\n- `package-lock.json`\n"
)


def test_plan_outside_files_touched_is_held_with_a_comment() -> None:
	posts: list[str] = []
	patches: list[str] = []
	posted, stdout, output = _run_auto_approve(_SCOPED_ISSUE, plan_text=WIDENED_PLAN, posts_out=posts,
		patches_out=patches)
	assert not posted, stdout
	assert patches == []
	assert "auto_approve_hold_reason=plan_files_outside_files_touched" in output
	# Only the out-of-scope file is named; the lockfile is allowed as at implement.
	assert ("AI_PHASE_GATE_V1 phase=plan gate=auto_approve reason=plan_files_outside_files_touched "
		"outcome=defer issue=123 paths=backend/withdrawal_flow.py") in stdout
	assert len(posts) == 1
	hold = posts[0]
	assert "the plan changes files outside the `files_touched` list of this issue" in hold
	assert "- `backend/withdrawal_flow.py`" in hold
	assert "`/approved` alone does not help" in hold
	assert "reason=plan_files_outside_files_touched source=plan paths=" in hold


def test_plan_inside_files_touched_is_approved() -> None:
	issue = dict(_SCOPED_ISSUE, body=_SCOPED_ISSUE["body"] + "  - backend/withdrawal_flow.py\n")
	posted, stdout, _ = _run_auto_approve(issue, plan_text=WIDENED_PLAN)
	assert posted, stdout


def test_plan_files_touched_check_follows_the_implement_switches() -> None:
	# Off whenever implement would not block: enforcement off, out-of-scope
	# files allowed, or the plan-time check switched off on its own.
	for extra in ({"ENFORCE_FILES_TOUCHED": "false"}, {"ALLOW_OUT_OF_SCOPE_FILES": "true"},
		{"PLAN_FILES_TOUCHED_GATE_ENABLED": "false"}):
		posted, stdout, _ = _run_auto_approve(_SCOPED_ISSUE, plan_text=WIDENED_PLAN, extra_env=extra)
		assert posted, (extra, stdout)
	posted, _, _ = _run_auto_approve(_SCOPED_ISSUE, plan_text=WIDENED_PLAN,
		extra_env={"ENFORCE_FILES_TOUCHED": "true", "ALLOW_OUT_OF_SCOPE_FILES": "false"})
	assert not posted


def test_plan_files_touched_switches_are_wired() -> None:
	text = _workflow_text()
	assert "ENFORCE_FILES_TOUCHED: ${{ vars.ENFORCE_FILES_TOUCHED || 'true' }}" in text
	assert "ALLOW_OUT_OF_SCOPE_FILES: ${{ vars.ALLOW_OUT_OF_SCOPE_FILES || 'false' }}" in text
	assert "PLAN_FILES_TOUCHED_GATE_ENABLED: ${{ vars.PLAN_FILES_TOUCHED_GATE_ENABLED || 'true' }}" in text
	poll = (REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml").read_text(encoding="utf-8")
	gate_steps = poll.count("AUTOMATION_PATH_PLAN_AUTO_APPROVAL_ENABLED: ${{ vars.AUTOMATION_PATH_PLAN_AUTO_APPROVAL_ENABLED || 'true' }}")
	assert gate_steps >= 1
	for line in ("ENFORCE_FILES_TOUCHED: ${{ vars.ENFORCE_FILES_TOUCHED || 'true' }}",
		"ALLOW_OUT_OF_SCOPE_FILES: ${{ vars.ALLOW_OUT_OF_SCOPE_FILES || 'false' }}",
		"PLAN_FILES_TOUCHED_GATE_ENABLED: ${{ vars.PLAN_FILES_TOUCHED_GATE_ENABLED || 'true' }}"):
		assert poll.count(line) == gate_steps, line


def test_plan_gate_wiring_defaults_on() -> None:
	text = _workflow_text()
	assert "AUTOMATION_PATH_PLAN_AUTO_APPROVAL_ENABLED: ${{ vars.AUTOMATION_PATH_PLAN_AUTO_APPROVAL_ENABLED || 'true' }}" in text
	assert "clarify_isolated_run.sh files_touched_scope_guard.py plan_split_dispatch.sh; do" in text
	block = _step_block(text, "Auto-approve clear plan")
	assert "--plan-auto-approval-gate" in block
	assert 'plan_gate_reason="plan_gate_helper_unavailable"' in block
	assert "ALLOW_WORKFLOW_EDITS: ${{ vars.ALLOW_WORKFLOW_EDITS || 'true' }}" in block


def test_hold_posts_one_deduplicated_comment_naming_missing_paths() -> None:
	posts: list[str] = []
	posted, _, output = _run_auto_approve(_PIPELINE_ISSUE, plan_text=SECURITY_FINDING_PLAN, gate_flag="false", posts_out=posts)
	assert not posted
	assert "automation_path_hold=true" in output
	assert len(posts) == 1
	hold = posts[0]
	assert "automatic approval of such plans is off" in hold
	assert "- `scripts/security_audit.sh`" in hold
	assert ("<!-- ai:automation-path-plan-hold:v1 issue=123 "
		"reason=automation_path_plan_auto_approval_disabled source=plan paths=") in hold
	marker = hold.split("-f body=", 1)[1]
	comments = [
		{"id": 1, "created_at": "2026-10-09T00:00:00Z", "body": "Implementation Plan\n...",
			"author_association": "OWNER", "user": {"login": "maintainer"}},
		{"id": 2, "created_at": "2026-10-09T00:01:00Z", "body": marker,
			"author_association": "OWNER", "user": {"login": "maintainer"}},
	]
	again: list[str] = []
	posted, _, _ = _run_auto_approve(_PIPELINE_ISSUE, plan_text=SECURITY_FINDING_PLAN, comments=comments, gate_flag="false", posts_out=again)
	assert not posted and again == []
	untrusted = [comments[0], {**comments[1], "author_association": "NONE", "user": {"login": "stranger"}}]
	third: list[str] = []
	_run_auto_approve(_PIPELINE_ISSUE, plan_text=SECURITY_FINDING_PLAN, comments=untrusted, gate_flag="false", posts_out=third)
	assert len(third) == 1


def test_hold_comment_for_partial_grant_and_unavailable_check() -> None:
	issue = dict(_GRANTED_ISSUE, body="files_touched:\n  - scripts/security_audit.sh\n")
	posts: list[str] = []
	_run_auto_approve(issue, plan_text=GRANTED_PLAN, gate_flag="true", posts_out=posts)
	assert len(posts) == 1
	assert "without a trusted exact grant" in posts[0]
	assert "- `.github/workflows/security-audit.yml`" in posts[0]
	assert "- `scripts/security_audit.sh`" not in posts[0]
	posts = []
	_run_auto_approve(_PIPELINE_ISSUE, plan_text="", posts_out=posts)
	assert len(posts) == 1
	assert "could not run" in posts[0]
	assert "reason=plan_gate_error source=plan" in posts[0]


def test_old_gate_helpers_are_gone() -> None:
	# Issue #6769 replaced the #6838 gate; its extractor must not linger.
	text = _workflow_text()
	assert "automation_path_plan_gate()" not in text
	assert "automation-path-plan-extractor" not in text
	poller = (REPO_ROOT / "scripts" / "orchestrate_poll_process.sh").read_text(encoding="utf-8")
	assert "_automation_path_plan_auto_approval_gate" not in poller
	assert "automation-path-plan-extractor" not in poller

_LARGE_PLAN = "Implementation Plan\n\n### 1. Files likely to change\n" + "".join(f"- `scripts/f{i}.sh`\n" for i in range(51))


def test_too_large_plan_is_handed_to_the_split_script() -> None:
	# Q151: a plan over the 50-file grant starts an orchestrator project
	# instead of waiting for /approved; nothing is approved or held.
	seen: dict = {}
	posts: list[str] = []
	posted, stdout, output = _run_auto_approve(_PIPELINE_ISSUE, plan_text=_LARGE_PLAN, split_stub_rc=0,
		split_env_out=seen, posts_out=posts)
	assert not posted and posts == []
	assert "plan_split=true" in output and "auto_approve_hold_reason" not in output
	assert "reason=plan_too_large_for_grant outcome=split issue=123" in stdout
	assert seen["REPO"] == "owner/repo" and seen["ISSUE_NUMBER"] == "123" and seen["PLAN_PATH_COUNT"] == "51"
	assert seen["plan"] == _LARGE_PLAN and seen["issue"]["number"] == 123


def test_too_large_plan_holds_when_the_split_does_not_start() -> None:
	# The script exits 3 whenever it cannot start the project (wrapper off,
	# old wrapper, dispatch error, ...): the plan is held exactly as before.
	posts: list[str] = []
	posted, stdout, output = _run_auto_approve(_PIPELINE_ISSUE, plan_text=_LARGE_PLAN, split_stub_rc=3, posts_out=posts)
	assert not posted and "plan_split=true" not in output
	assert "auto_approve_hold_reason=plan_too_large_for_grant" in output
	assert "reason=plan_too_large_for_grant outcome=defer" in stdout
	assert len(posts) == 1 and "reason=plan_too_large_for_grant source=plan" in posts[0]
	# Without the script (a support checkout that predates it) it holds too.
	posted, _, output = _run_auto_approve(_PIPELINE_ISSUE, plan_text=_LARGE_PLAN)
	assert not posted and "auto_approve_hold_reason=plan_too_large_for_grant" in output


def test_other_holds_never_reach_the_split_script() -> None:
	seen: dict = {}
	posted, _, output = _run_auto_approve(_PIPELINE_ISSUE, plan_text=SECURITY_FINDING_PLAN, gate_flag="false",
		split_stub_rc=0, split_env_out=seen)
	assert not posted and seen == {} and "plan_split=true" not in output


def test_split_plan_sends_no_awaiting_approval_alert() -> None:
	text = _workflow_text()
	block = _step_block(text, "Telegram plan notification")
	assert "steps.auto_approve.outputs.plan_split != 'true'" in block
	assert "PLAN_SPLIT_TO_PROJECT_ENABLED: ${{ vars.PLAN_SPLIT_TO_PROJECT_ENABLED || 'true' }}" in _step_block(text, "Auto-approve clear plan")


# --- #7444: workflow-heal issues are never body-patched by the plan gate ---

HEAL_MARKER = ("<!-- ai:workflow-heal-scope:v1 paths=scripts/security_audit.sh,.github/workflows/security-audit.yml,"
	"tests/**,changelog.d/*.md runs=owner/repo:500 -->")
HEAL_BODY = "Heal this failure.\n" + HEAL_MARKER + "\n"
HEAL_PLAN = ("Implementation Plan\n\n### 1. Files likely to change\n"
	"- `scripts/security_audit.sh`\n- `.github/workflows/security-audit.yml`\n- `tests/test_security_audit.py`\n")
_HEAL_ISSUE = {"state": "open", "number": 123, "user": {"type": "User", "login": "pipeline-bot"},
	"author_association": "OWNER", "body": HEAL_BODY, "labels": [{"name": "ai:workflow-heal"}]}


def _heal_graphql(*, edited: bool = False) -> dict:
	return {"data": {"repository": {"issue": {"body": HEAL_BODY, "lastEditedAt": "2026-10-15T00:00:00Z" if edited else None,
		"author": {"login": "pipeline-bot"}, "labels": {"nodes": [{"name": "ai:workflow-heal"}]}}}}}


def test_heal_issue_in_scope_plan_is_approved_without_a_body_write() -> None:
	patches: list[str] = []
	calls: list[str] = []
	posted, stdout, output = _run_auto_approve(_HEAL_ISSUE, plan_text=HEAL_PLAN, gate_flag="true",
		graphql=_heal_graphql(), patches_out=patches, graphql_calls_out=calls)
	assert posted, stdout
	assert "auto_approved=true" in output
	assert patches == []
	assert "PIPELINE_PLAN_GRANT issue=123 source=plan outcome=skipped reason=heal_issue" in stdout
	assert "outcome=written" not in stdout
	assert len(calls) == 1 and "lastEditedAt" in calls[0]


def test_heal_issue_out_of_scope_plan_holds_without_a_body_write() -> None:
	plan = HEAL_PLAN + "- `scripts/other.sh`\n"
	patches: list[str] = []
	posts: list[str] = []
	posted, stdout, output = _run_auto_approve(_HEAL_ISSUE, plan_text=plan, gate_flag="true",
		graphql=_heal_graphql(), patches_out=patches, posts_out=posts)
	assert not posted, stdout
	assert patches == []
	assert "auto_approve_hold_reason=heal_scope_plan_out_of_scope" in output
	assert "outcome=defer issue=123 paths=scripts/other.sh" in stdout
	assert len(posts) == 1 and "verified workflow-heal scope" in posts[0]
	# Implement enforces the frozen marker whatever the approval, so the hold
	# must not offer `/approved` as the way forward (#8064).
	assert "`/approved` alone does not help" in posts[0]
	assert "`/reclarify`" in posts[0]
	assert "To proceed, a maintainer reviews the plan and replies `/approved`" not in posts[0]


def test_heal_issue_plan_with_its_own_agents_fragment_is_approved() -> None:
	# CLAUDE.md §30 fragments are always in the heal scope for the issue's own number (#8064).
	plan = HEAL_PLAN + "- `agents.d/123-fix.md`\n"
	posted, stdout, output = _run_auto_approve(_HEAL_ISSUE, plan_text=plan, gate_flag="true", graphql=_heal_graphql())
	assert posted, stdout
	plan = HEAL_PLAN + "- `agents.d/124-fix.md`\n"
	posts: list[str] = []
	posted, stdout, output = _run_auto_approve(_HEAL_ISSUE, plan_text=plan, gate_flag="true", graphql=_heal_graphql(), posts_out=posts)
	assert not posted
	assert "auto_approve_hold_reason=heal_scope_plan_out_of_scope" in output


def test_edited_heal_issue_holds_as_unverified() -> None:
	patches: list[str] = []
	posted, stdout, output = _run_auto_approve(_HEAL_ISSUE, plan_text=HEAL_PLAN, gate_flag="true",
		graphql=_heal_graphql(edited=True), patches_out=patches)
	assert not posted, stdout
	assert patches == []
	assert "auto_approve_hold_reason=heal_scope_unverified" in output


def test_heal_issue_read_failure_holds_as_check_unavailable() -> None:
	posts: list[str] = []
	posted, stdout, output = _run_auto_approve(_HEAL_ISSUE, plan_text=HEAL_PLAN, gate_flag="true",
		graphql_fails=True, posts_out=posts)
	assert not posted, stdout
	assert "auto_approve_hold_reason=heal_scope_check_unavailable" in output
	assert len(posts) == 1 and "could not run" in posts[0]


def test_heal_fix_flag_off_keeps_the_q108_write() -> None:
	issue = dict(_HEAL_ISSUE, body="Heal this failure. No files_touched block.")
	patches: list[str] = []
	calls: list[str] = []
	posted, stdout, _ = _run_auto_approve(issue, plan_text=SECURITY_FINDING_PLAN, gate_flag="true",
		heal_fix_flag="false", patches_out=patches, graphql_calls_out=calls)
	assert posted, stdout
	assert "PIPELINE_PLAN_GRANT issue=123 source=plan outcome=written" in stdout
	assert len(patches) == 1
	assert calls == []


def test_heal_counterfactual_gate_holds_the_8241_plan() -> None:
	# #8249: a heal plan whose counterfactual line is FAIL is never auto-approved
	# and never gets a body write; the hold comment names the line.
	plan = HEAL_PLAN + "\n## Counterfactual check\n\n" + HEAL_CF_FIXTURE.read_text(encoding="utf-8").split("## Counterfactual check\n", 1)[1]
	posts: list[str] = []
	patches: list[str] = []
	posted, stdout, output = _run_auto_approve(_HEAL_ISSUE, plan_text=plan, gate_flag="true", graphql=_heal_graphql(),
		heal_cf_flag="true", posts_out=posts, patches_out=patches)
	assert not posted, stdout
	assert patches == []
	assert "auto_approve_hold_reason=heal_counterfactual_hold" in output
	assert "gate=heal_counterfactual outcome=hold result=FAIL reason=fail issue=123" in stdout
	assert len(posts) == 1 and "<!-- ai:heal-counterfactual-hold:v1 issue=123 plan_comment=unknown result=FAIL source=plan -->" in posts[0]


def test_heal_counterfactual_gate_pass_reaches_the_heal_scope_gate() -> None:
	plan = HEAL_PLAN + "\n## Counterfactual check\n\nHEAL_COUNTERFACTUAL: PASS\n"
	posted, stdout, _ = _run_auto_approve(_HEAL_ISSUE, plan_text=plan, gate_flag="true", graphql=_heal_graphql(),
		heal_cf_flag="true")
	assert posted, stdout
	assert "gate=heal_counterfactual outcome=approve result=PASS reason=pass issue=123" in stdout


def test_heal_counterfactual_gate_leaves_ordinary_plans_alone() -> None:
	posted, stdout, _ = _run_auto_approve(_PIPELINE_ISSUE, plan_text=ORDINARY_PLAN, heal_cf_flag="true")
	assert posted, stdout
	assert "gate=heal_counterfactual" not in stdout


def test_heal_counterfactual_gate_wiring() -> None:
	block = _step_block(_workflow_text(), "Auto-approve clear plan")
	assert "HEAL_COUNTERFACTUAL_GATE_ENABLED: ${{ vars.HEAL_COUNTERFACTUAL_GATE_ENABLED || 'true' }}" in block


def test_heal_fix_flag_wiring() -> None:
	block = _step_block(_workflow_text(), "Auto-approve clear plan")
	assert "HEAL_PLAN_GRANT_BODY_EDIT_FIX_ENABLED: ${{ vars.HEAL_PLAN_GRANT_BODY_EDIT_FIX_ENABLED || '' }}" in block
	assert "--heal-scope-file" in block
	implement = (REPO_ROOT / ".github" / "workflows" / "implement.yml").read_text(encoding="utf-8")
	preflight = _step_block(implement, "Heal route preflight")
	assert "HEAL_PLAN_GRANT_BODY_EDIT_FIX_ENABLED: ${{ vars.HEAL_PLAN_GRANT_BODY_EDIT_FIX_ENABLED || '' }}" in preflight


# --- Decision scope grant (#10735) ------------------------------------------

_DSG_ISSUE = dict(_SCOPED_ISSUE, created_at="2026-11-30T10:00:00Z")


def _dsg_comment(paths: list[str], *, login: str = "pipeline-bot", association: str = "NONE",
	decision: str = "AD-1", issue: int = 123) -> dict:
	spec = importlib.util.spec_from_file_location("files_touched_scope_guard_dsg", GUARD_SCRIPT)
	guard_module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(guard_module)
	return {"user": {"login": login}, "author_association": association, "created_at": "2026-11-30T14:37:00Z",
		"body": "<!-- ai:auto-decisions:v1 -->\n## Auto-decisions\n\n"
		+ guard_module.build_decision_scope_grant_marker(issue, decision, paths) + "\n"}


def test_decision_scope_grant_rechecks_with_fresh_comments_and_approves() -> None:
	posts: list[str] = []
	patches: list[str] = []
	posted, stdout, output = _run_auto_approve(_DSG_ISSUE, plan_text=WIDENED_PLAN, posts_out=posts, patches_out=patches,
		comments=[_dsg_comment(["backend/withdrawal_flow.py"])])
	assert posted, stdout
	assert posts == []
	assert len(patches) == 1 and "repos/owner/repo/issues/123" in patches[0]
	assert "<!-- ai:pipeline-plan-grant:v1 -->" in patches[0] and "  - backend/withdrawal_flow.py" in patches[0]
	assert "**Decision scope grant.**" in patches[0] and "  - tests/**" not in patches[0]
	assert "PIPELINE_PLAN_GRANT issue=123 source=plan outcome=written" in stdout
	assert "PLAN_DECISION_SCOPE_GRANT outcome=granted issue=123 decision=AD-1 paths=1 source=plan" in stdout
	# A failed body write holds as the pipeline plan grant does.
	posted, stdout, output = _run_auto_approve(_DSG_ISSUE, plan_text=WIDENED_PLAN, patch_fails=True,
		comments=[_dsg_comment(["backend/withdrawal_flow.py"])])
	assert not posted and "auto_approve_hold_reason=pipeline_plan_grant_write_failed" in output
	assert "PLAN_DECISION_SCOPE_GRANT outcome=failed issue=123 reason=issue_body_write_failed source=plan" in stdout


def test_decision_scope_grant_untrusted_or_disabled_holds() -> None:
	for comments, extra, reason in (
		([_dsg_comment(["backend/withdrawal_flow.py"], login="outsider")], None, "no_grants"),
		([_dsg_comment(["backend/withdrawal_flow.py"], issue=124)], None, "no_grants"),
		([_dsg_comment(["backend/other.py"])], None, "not_covered"),
		([_dsg_comment(["backend/withdrawal_flow.py"])], {"PLAN_DECISION_SCOPE_GRANT_ENABLED": "false"}, None),
	):
		posts: list[str] = []
		patches: list[str] = []
		posted, stdout, output = _run_auto_approve(_DSG_ISSUE, plan_text=WIDENED_PLAN, posts_out=posts,
			patches_out=patches, comments=comments, extra_env=extra)
		assert not posted and patches == [], stdout
		assert "auto_approve_hold_reason=plan_files_outside_files_touched" in output
		assert len(posts) == 1 and "- `backend/withdrawal_flow.py`" in posts[0]
		if reason:
			assert f"PLAN_DECISION_SCOPE_GRANT outcome=held issue=123 reason={reason} source=plan" in stdout, stdout
		else:
			# Switch off: no fresh comments read and no re-check.
			assert "PLAN_DECISION_SCOPE_GRANT" not in stdout, stdout
		assert "outcome=granted" not in stdout


def test_decision_scope_grant_wiring() -> None:
	text = _workflow_text()
	assert "PLAN_DECISION_SCOPE_GRANT_ENABLED: ${{ vars.PLAN_DECISION_SCOPE_GRANT_ENABLED || 'true' }}" in text
	block = _step_block(text, "Auto-approve clear plan")
	assert '${plan_gate_dsg_file:+--decision-grant-comments-file "${plan_gate_dsg_file}"}' in block
	# The grant write re-reads the live body first and holds when it changed.
	assert 'plan_gate_reason="pipeline_plan_grant_body_changed"' in block
	assert "^(false|0|no|off)$" in block
	poll = (REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml").read_text(encoding="utf-8")
	assert poll.count("PLAN_DECISION_SCOPE_GRANT_ENABLED: ${{ vars.PLAN_DECISION_SCOPE_GRANT_ENABLED || 'true' }}") \
		== poll.count("PLAN_FILES_TOUCHED_GATE_ENABLED: ${{ vars.PLAN_FILES_TOUCHED_GATE_ENABLED || 'true' }}")
	answer = _step_block(text, "Record decision scope grant (human /answer)")
	assert "github.event.comment.user.type == 'User'" in answer
	assert "contains(fromJson('[\"OWNER\",\"MEMBER\",\"COLLABORATOR\"]'), github.event.comment.author_association)" in answer
	assert "!contains(github.event.comment.body, '[auto-answered-by-clarify]')" in answer
	assert "!contains(github.event.comment.body, '[auto-answered-by-orchestrator]')" in answer
	assert "--decision-scope-grant-markers" in answer and "--render-file" not in answer
	assert text.index("- name: Extract clarification answers and questions") \
		< text.index("- name: Record decision scope grant (human /answer)") < text.index("- name: Capture planning ref context")


def test_human_answer_step_posts_one_qid_grant_comment() -> None:
	workflow = yaml.safe_load(_workflow_text())
	step = next(step for step in workflow["jobs"]["plan"]["steps"]
		if step.get("name") == "Record decision scope grant (human /answer)")
	script = step["run"]
	assert "${{" not in script
	with tempfile.TemporaryDirectory() as workdir:
		tmp_path = Path(workdir)
		(tmp_path / "scripts").mkdir()
		shutil.copy(GUARD_SCRIPT, tmp_path / "scripts" / "files_touched_scope_guard.py")
		shutil.copy(REPO_ROOT / "scripts" / "auto_decisions.py", tmp_path / "scripts" / "auto_decisions.py")
		post_log = tmp_path / "posts"
		(tmp_path / "scripts" / "gh_helpers.sh").write_text(
			'gh_retry() { "$@"; }\n'
			f'gh() {{ printf "%s\\n<<END>>\\n" "$*" >> "{post_log}"; }}\n', encoding="utf-8")
		meta = tmp_path / "meta.json"
		meta.write_text(json.dumps(_DSG_ISSUE), encoding="utf-8")
		comments = tmp_path / "comments.json"
		env = os.environ.copy()
		for name in ("BASH_ENV", "ENV", "SUPPORT_SCRIPTS_DIR"):
			env.pop(name, None)
		env.update({"ISSUE_NUMBER": "123", "ISSUE_META_FILE": str(meta), "ISSUE_COMMENTS_FILE": str(comments),
			"RUNNER_TEMP": str(tmp_path), "DSG_REPO": "owner/repo", "DSG_COMMENT_ASSOCIATION": "OWNER",
			# The planner's CLARIFICATION_QUESTIONS can come from any
			# commenter; the step must read the trusted questions comment.
			"CLARIFICATION_QUESTIONS": "**Q1: Where?**\n- **A** — Only the poller\n- **B** — Also `backend/spoofed.py`\n",
			"USER_ANSWERS": "Q1: B\n"})
		env.pop("PLAN_DECISION_SCOPE_GRANT_ENABLED", None)
		questions = {"author_association": "OWNER", "user": {"login": "maintainer"},
			"body": "<!-- ai:clarification-questions -->\n**Q1: Where?**\n- **A** — Only the poller\n"
			"- **B** — Also `backend/withdrawal_flow.py`\n"}
		answer = {"author_association": "OWNER", "user": {"login": "maintainer"}, "body": "/answer Q1: B\n"}

		def run(existing: list, *, questions_comment: dict | None = None, raw: str | None = None) -> tuple[list[str], str]:
			comments.write_text(raw if raw is not None else json.dumps([questions_comment or questions] + existing + [answer]),
				encoding="utf-8")
			if post_log.exists():
				post_log.unlink()
			result = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, text=True, capture_output=True,
				check=True)
			posts = [entry for entry in (post_log.read_text(encoding="utf-8") if post_log.exists() else "")
				.split("\n<<END>>\n") if entry.strip()]
			return posts, result.stdout

		posts, stdout = run([])
		assert len(posts) == 1 and "api repos/owner/repo/issues/123/comments -f body=" in posts[0]
		assert "<!-- ai:decision-scope-grant-note:v1 -->" in posts[0]
		assert "<!-- ai:decision-scope-grant:v1 issue=123 decision=Q1 paths=" in posts[0]
		assert "PLAN_DECISION_SCOPE_GRANT outcome=recorded issue=123 decision=Q1 paths=1 source=answer" in stdout
		# The note avoids the literal `/answer` so the signer can sign it.
		assert "/answer" not in posts[0].split("-f body=", 1)[1]
		marker = next(line for line in posts[0].splitlines() if line.startswith("<!-- ai:decision-scope-grant:v1 "))
		import base64
		assert json.loads(base64.b64decode(marker.split("paths=", 1)[1].split(" ", 1)[0])) == ["backend/withdrawal_flow.py"]
		# A paginated listing (one array per page): the questions on page 1
		# and the /answer on page 2 still give the grant.
		posts, stdout = run([], raw=json.dumps([questions]) + json.dumps([answer]))
		assert len(posts) == 1 and "decision=Q1 paths=1 source=answer" in stdout, (posts, stdout)
		# An older round on page 1 reusing Q1 never adds its option's path,
		# and its /answer never supplies the pick.
		old_questions = dict(questions, body=questions["body"].replace("backend/withdrawal_flow.py", "backend/stale.py"))
		old_answer = dict(answer, body="/answer Q1: A\n")
		posts, stdout = run([], raw=json.dumps([old_questions, old_answer]) + json.dumps([questions, answer]))
		assert len(posts) == 1, (posts, stdout)
		paged = next(line for line in posts[0].splitlines() if line.startswith("<!-- ai:decision-scope-grant:v1 "))
		assert json.loads(base64.b64decode(paged.split("paths=", 1)[1].split(" ", 1)[0])) == ["backend/withdrawal_flow.py"]
		# Questions only from an untrusted commenter: no grant comment.
		posts, stdout = run([], questions_comment=dict(questions, author_association="NONE",
			user={"login": "outsider"}))
		assert not any("/comments" in entry for entry in posts) and "reason=untrusted_questions" in stdout, posts
		# The switch off writes nothing.
		env["PLAN_DECISION_SCOPE_GRANT_ENABLED"] = "off"
		posts, stdout = run([])
		assert posts == [] and "reason=disabled source=answer" in stdout
		env.pop("PLAN_DECISION_SCOPE_GRANT_ENABLED")
		# Already recorded by a trusted comment: no second post.
		posts, stdout = run([{"author_association": "OWNER", "body": "x\n" + marker}])
		assert posts == [] and "reason=already_recorded" in stdout
		# An untrusted association never posts.
		env["DSG_COMMENT_ASSOCIATION"] = "NONE"
		posts, stdout = run([])
		assert posts == [] and "reason=untrusted_answer" in stdout


def test_paginated_comments_reach_the_stale_answer_gate_as_one_thread() -> None:
	# #10735: "Fetch issue comments" joins the --paginate pages into one
	# array, so on a thread over 100 comments the stale-/answer gate still
	# sees one latest id (it never skips the genuine latest /answer, which
	# would also skip the human grant step) and the extract step reads the
	# questions and the /answer across pages.
	steps = {step.get("name"): step for step in yaml.safe_load(_workflow_text())["jobs"]["plan"]["steps"]}
	fetch = steps["Fetch issue comments"]["run"].replace("${{ github.repository }}", "owner/repo")
	assert "${{" not in fetch
	assert "| jq -s 'add // []' > \"${ISSUE_COMMENTS_FILE}\"" in fetch
	page_one = [{"id": 1, "created_at": "2026-11-30T10:00:00Z", "user": {"type": "Bot"},
		"body": "<!-- ai:clarification-questions -->\n**Q1: Where?**\n- **A** — here\n"},
		{"id": 2, "created_at": "2026-11-30T10:01:00Z", "user": {"type": "User"}, "body": "/answer go ahead\n"}]
	page_two = [{"id": 3, "created_at": "2026-11-30T11:00:00Z", "user": {"type": "User"}, "body": "chatter"},
		{"id": 4, "created_at": "2026-11-30T12:00:00Z", "user": {"type": "User"}, "body": "/answer Q1: B\n"}]
	with tempfile.TemporaryDirectory() as workdir:
		tmp_path = Path(workdir)
		(tmp_path / "scripts").mkdir()
		(tmp_path / "scripts" / "gh_helpers.sh").write_text(
			'gh_retry() { "$@"; }\n'
			'gh() { printf "%s" "${PAGES}"; }\n', encoding="utf-8")
		comments_file = tmp_path / "issue_comments.json"
		env = os.environ.copy()
		for name in ("BASH_ENV", "ENV", "SUPPORT_SCRIPTS_DIR"):
			env.pop(name, None)
		env.update({"ISSUE_NUMBER": "123", "ISSUE_COMMENTS_FILE": str(comments_file),
			"PAGES": json.dumps(page_one) + "\n" + json.dumps(page_two) + "\n"})
		subprocess.run(["bash", "-c", fetch], cwd=tmp_path, env=env, text=True, capture_output=True, check=True)
		assert [c["id"] for c in json.loads(comments_file.read_text(encoding="utf-8"))] == [1, 2, 3, 4]

		def run_step(name: str, **extra: str) -> tuple[str, str]:
			github_env = tmp_path / f"env_{name.split()[0]}"
			github_env.write_text("", encoding="utf-8")
			result = subprocess.run(["bash", "-c", steps[name]["run"]], cwd=tmp_path,
				env=dict(env, GITHUB_ENV=str(github_env), **extra), text=True, capture_output=True, check=True)
			return result.stdout, github_env.read_text(encoding="utf-8")

		stdout, github_env = run_step("Skip stale /answer comments", TRIGGER_COMMENT_ID="4")
		assert "SKIP_PLAN=true" not in github_env, stdout
		assert "Latest /answer comment ID: 4\n" in stdout
		stdout, github_env = run_step("Skip stale /answer comments", TRIGGER_COMMENT_ID="2")
		assert "SKIP_PLAN=true" in github_env and "reason=stale_answer_comment" in stdout
		_, github_env = run_step("Extract clarification answers and questions", TRIGGER_COMMENT_BODY="/answer Q1: B\n")
		assert "\nQ1: B\n" in github_env and "go ahead" not in github_env
		assert "<!-- ai:clarification-questions -->" in github_env


def test_owner_approval_required_label_holds_before_every_other_check() -> None:
	"""#11770: the label holds with no /approved, no comment and no body write."""
	base = {"state": "open", "number": 123, "user": {"type": "User", "login": "maintainer"}, "author_association": "OWNER"}
	for labels in ([{"name": "ai:owner-approval-required"}], [{"name": "ai:awaiting-approval"}, "ai:owner-approval-required"]):
		posts: list = []
		patches: list = []
		graphql_calls: list = []
		posted, stdout, output = _run_auto_approve(dict(base, labels=labels), posts_out=posts, patches_out=patches,
			graphql_calls_out=graphql_calls)
		assert posted is False, stdout
		assert "auto_approved=false" in output
		assert "auto_approve_hold_reason=owner_approval_required" in output
		assert ("AI_PHASE_GATE_V1 phase=plan gate=auto_approve reason=owner_approval_required outcome=defer "
			"issue=123") in stdout
		assert posts == [] and patches == [] and graphql_calls == []
	posted, stdout, output = _run_auto_approve(dict(base, labels=[{"name": "ai:awaiting-approval"}]))
	assert posted is True, stdout
	assert "owner_approval" not in stdout and "owner_approval" not in output


def main() -> int:
	tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
	for test in tests:
		test()
	print(f"{len(tests)} passed")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
