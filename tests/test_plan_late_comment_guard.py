#!/usr/bin/env python3
"""Contract tests for the plan late-comment guard (issue #11016).

A plan run reads the issue comments once ("Fetch issue comments"). A trusted
human comment posted after that read must stop "Auto-approve clear plan" and
restart planning, and implement.yml must show such comments ahead of the plan.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent
PLAN_WF = REPO_ROOT / ".github" / "workflows" / "plan.yml"
IMPLEMENT_WF = REPO_ROOT / ".github" / "workflows" / "implement.yml"
ORCHESTRATE_LIB = REPO_ROOT / "scripts" / "orchestrate_lib.py"
STAGE_HELPER = REPO_ROOT / "scripts" / "stage_support_for_phase.sh"
SUPPORT_FOR_AUTO_APPROVE = ("files_touched_scope_guard.py", "workflow_failure_heal.py", "partial_delivery.py", "orchestrate_lib.py")
ORDINARY_PLAN = "Implementation Plan\n\n### 1. Files likely to change\n- `src/app.py`\n- `README.md`\n"
ISSUE = {"state": "open", "number": 123, "user": {"type": "User", "login": "maintainer"},
	"author_association": "OWNER", "body": "Do the thing.",
	# Issue #11780: "Post implementation plan" has confirmed ai:awaiting-approval by
	# the auto-approve step, which defers without it.
	"labels": [{"name": "ai:awaiting-approval"}]}
LATE_SECTION = "OWNER COMMENTS POSTED AFTER THE PLAN WAS WRITTEN (these override the plan where they conflict)"

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import orchestrate_lib  # noqa: E402


def _comment(comment_id: int, body: str, created_at: str, *, login: str = "owner", user_type: str = "User",
	association: str = "OWNER") -> dict:
	return {"id": comment_id, "body": body, "created_at": created_at, "author_association": association,
		"user": {"login": login, "type": user_type}}


SNAPSHOT = [
	_comment(1, "Original request details.", "2026-12-09T22:50:00Z"),
	_comment(2, "/answer [auto-answered-by-clarify]\n\nAuto answer.", "2026-12-09T22:51:00Z"),
]
PLAN_COMMENT = _comment(10, "Implementation Plan\n\nstuff\n<!-- ai:plan-proposal:v1 -->", "2026-12-09T22:57:31Z")
OWNER_LATE = _comment(11, "Design change: store scores per message, not per user.", "2026-12-09T22:56:32Z")


def _workflow(path: Path) -> dict:
	return yaml.safe_load(path.read_text(encoding="utf-8"))


def _step(path: Path, job: str, name: str) -> dict:
	return next(step for step in _workflow(path)["jobs"][job]["steps"] if step.get("name") == name)


def _run_helper(args: list[str], stdin: str) -> subprocess.CompletedProcess:
	env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
	return subprocess.run([sys.executable, "-I", "-B", str(ORCHESTRATE_LIB), "plan-late-comments", *args],
		input=stdin, capture_output=True, text=True, env=env)


# --- helper ---------------------------------------------------------------------


def test_helper_flags_late_owner_comment_and_ignores_pipeline_and_bots() -> None:
	comments = SNAPSHOT + [
		PLAN_COMMENT,
		OWNER_LATE,
		_comment(12, "/approved [auto-approved-by-plan]\n\nAuto approval.", "2026-12-09T22:59:02Z"),
		_comment(13, "/reclarify", "2026-12-09T22:59:03Z"),
		_comment(14, "  /answer use option B", "2026-12-09T22:59:04Z"),
		_comment(15, "<!-- AI_STANDALONE_STALL_STATE_V1\n{}\nAI_STANDALONE_STALL_STATE_V1 -->", "2026-12-09T22:59:05Z"),
		_comment(16, "<!-- tg_cleanup:5 -->", "2026-12-09T22:59:06Z"),
		_comment(17, "Bot note after the plan", "2026-12-09T22:59:07Z", login="ci[bot]", user_type="Bot", association="NONE"),
		_comment(18, "Outside contributor idea", "2026-12-09T22:59:08Z", association="NONE"),
		_comment(19, "The task appears clear.\n\nNo questions.", "2026-12-09T22:59:09Z"),
		_comment(20, "Also keep the old API.\n\n_Generated with [Claude Code](https://claude.com/claude-code)_",
			"2026-12-09T22:59:10Z", association="MEMBER"),
		# A note that opens with a path is a design note, not a command.
		_comment(21, "/api/v2/scores must return per-message rows.", "2026-12-09T22:59:11Z"),
		# A later-line /reclarify restarts clarification, never a replan.
		_comment(22, "Scope changed, please re-ask.\n/reclarify", "2026-12-09T22:59:12Z"),
		_comment(23, "/Approved", "2026-12-09T22:59:13Z"),
		_comment(24, "/answerable is not a command", "2026-12-09T22:59:14Z"),
	]
	late = orchestrate_lib.plan_late_human_comments(comments, snapshot_ids={1, 2})
	assert [comment["id"] for comment in late] == [11, 20, 21, 24]


def test_footer_default_behaviour_is_unchanged() -> None:
	body = "Fixed in #8309.\n\n_Generated with [Claude Code](https://claude.com/claude-code)_"
	assert orchestrate_lib._is_unrouted_non_human_body(body) is True
	assert orchestrate_lib._is_unrouted_non_human_body(body, footer_is_status=False) is False


def test_helper_cli_snapshot_and_after_modes() -> None:
	comments = SNAPSHOT + [PLAN_COMMENT, OWNER_LATE]
	with tempfile.TemporaryDirectory() as workdir:
		snapshot = Path(workdir) / "snapshot.json"
		snapshot.write_text(json.dumps(SNAPSHOT), encoding="utf-8")
		result = _run_helper(["--snapshot-comments", str(snapshot)], json.dumps(comments))
	assert result.returncode == 0, result.stderr
	data = json.loads(result.stdout)
	assert data["schema"] == "plan_late_comments.v1"
	assert data["late_count"] == 1 and data["prior_replans"] == 0
	assert data["late"] == [{"id": 11, "login": "owner", "created_at": OWNER_LATE["created_at"], "body": OWNER_LATE["body"]}]
	# --after uses the snapshot's newest created_at (GitHub clock).
	result = _run_helper(["--after", "2026-12-09T22:51:00Z"], json.dumps(comments))
	assert result.returncode == 0, result.stderr
	assert json.loads(result.stdout)["late_count"] == 1
	result = _run_helper(["--after", "2026-12-09T22:56:32Z"], json.dumps(comments))
	assert json.loads(result.stdout)["late_count"] == 0


def test_helper_rejects_invalid_input() -> None:
	assert _run_helper(["--after", "2026-12-09T22:51:00Z"], "{}").returncode == 2
	assert _run_helper(["--after", "2026-12-09T22:51:00Z"], "not json").returncode == 2
	assert _run_helper(["--after", "yesterday"], "[]").returncode == 2
	assert _run_helper(["--snapshot-comments", "/nonexistent/snapshot.json"], "[]").returncode == 2
	assert _run_helper([], "[]").returncode == 2


def test_prior_replans_count_only_trusted_markers() -> None:
	marker = "/answer [auto-replan-late-comment]\n\n<!-- ai:plan-late-comment-replan:v1 issue=1 plan_comment=2 late=1 -->"
	comments = [
		_comment(1, marker, "2026-12-09T22:50:00Z"),
		_comment(2, marker, "2026-12-09T22:51:00Z", association="NONE"),
		_comment(3, marker, "2026-12-09T22:52:00Z", user_type="Bot", login="x[bot]"),
	]
	assert orchestrate_lib.count_late_comment_replans(comments) == 1


# --- plan.yml step text ------------------------------------------------------------


def test_fetch_step_records_snapshot_times() -> None:
	run = _step(PLAN_WF, "plan", "Fetch issue comments")["run"]
	assert run.index('plan_context_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"') < run.index("gh api --paginate")
	assert 'echo "PLAN_CONTEXT_AT=${plan_context_at}" >> "${GITHUB_ENV:-/dev/null}"' in run
	assert 'echo "PLAN_CONTEXT_NEWEST_AT=${plan_context_newest_at}" >> "${GITHUB_ENV:-/dev/null}"' in run


def test_post_step_strips_forged_marker_and_emits_it_above_the_trailers() -> None:
	run = _step(PLAN_WF, "plan", "Post implementation plan")["run"]
	assert "sed -i -E '/^[[:space:]]*<!--[[:space:]]*ai:plan-context-at[^>]*-->[[:space:]]*$/d' \"${CODEX_OUTPUT_FILE}\"" in run
	assert 'plan_context_marker="<!-- ai:plan-context-at:v1 at=${PLAN_CONTEXT_AT} newest=${plan_context_newest} -->"' in run
	emit = run.index('echo "${plan_context_marker}"')
	assert run.index('cat "${CODEX_OUTPUT_FILE}"') < emit < run.index("acceptance_marker.txt") < run.index('echo "<!-- ai:plan-proposal:v1 -->"')


def test_post_step_renders_marker() -> None:
	run = _step(PLAN_WF, "plan", "Post implementation plan")["run"]
	start = run.index("# Issue #11016: only this step")
	# End at the next block's fixed comment (the #10944 plan-drift stamp),
	# not the first "{\n": code inserted after the marker block would
	# otherwise run in this snippet and print extra lines.
	snippet = run[start:run.index("# Plan drift re-plan stamp", start)]
	with tempfile.TemporaryDirectory() as workdir:
		out = Path(workdir) / "codex.txt"
		mention = "- Write the `<!-- ai:plan-context-at:v1 ... -->` marker in plan.yml."
		out.write_text("plan body\n  <!-- ai:plan-context-at:v1 at=2099-01-01T00:00:00Z newest=none -->\n" + mention + "\n",
			encoding="utf-8")
		script = snippet + '\nprintf "%s" "${plan_context_marker}"\n'
		env = {k: v for k, v in os.environ.items() if k not in ("BASH_ENV", "ENV")}
		env.update(CODEX_OUTPUT_FILE=str(out), PLAN_CONTEXT_AT="2026-12-09T22:55:00Z",
			PLAN_CONTEXT_NEWEST_AT="2026-12-09T22:51:00Z")
		result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=True)
		assert result.stdout == "<!-- ai:plan-context-at:v1 at=2026-12-09T22:55:00Z newest=2026-12-09T22:51:00Z -->"
		# Only the whole-line forged marker goes; a line that mentions it stays.
		assert out.read_text(encoding="utf-8") == "plan body\n" + mention + "\n"
		env["PLAN_CONTEXT_AT"] = ""
		result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=True)
		assert result.stdout == ""


def test_auto_approve_gate_wiring() -> None:
	step = _step(PLAN_WF, "plan", "Auto-approve clear plan")
	assert step["env"]["PLAN_LATE_COMMENT_GUARD_ENABLED"] == "${{ vars.PLAN_LATE_COMMENT_GUARD_ENABLED || 'true' }}"
	assert str(step["env"]["PLAN_LATE_COMMENT_MAX_REPLANS"]) == "3"
	run = step["run"]
	gate = run.index('if [ "${plan_late_guard_switch}" = "true" ]; then')
	assert "tr '[:upper:]' '[:lower:]'" in run[run.index('plan_late_guard_switch="'):gate]
	# The gate runs before the heal, automation-path (grant write), red-base and
	# WIP gates, so a plan about to be redone writes no grant and is never parked.
	heal_gate = run.index("# Heal counterfactual gate (issue #8249)")
	assert gate < heal_gate < run.index("--pipeline-grant-body-out") < run.index("red_base_approval_hold_check \"")
	assert run.index("red_base_approval_hold_check \"") < run.index("pipeline_wip_cap_hold_check \"") < run.index("sleep 3")
	assert run.index("sleep 3") < run.index("/approved [auto-approved-by-plan]")
	gate_text = run[gate:heal_gate]
	assert gate_text.count("gh api --paginate") == 1
	assert "plan-late-comments --snapshot-comments" in gate_text
	# The decision-scope-grant check reuses the kept read instead of reading again.
	dsg = run[run.index("plan_gate_dsg_switch="):run.index('rm -f "${plan_gate_meta_file}"')]
	assert dsg.index('plan_gate_dsg_file="${plan_late_comments_kept}"') < dsg.index("gh api --paginate")
	notify = _step(PLAN_WF, "plan", "Telegram plan notification")
	assert "steps.auto_approve.outputs.late_comment_replan != 'true'" in notify["if"]


# --- plan.yml gate simulation ------------------------------------------------------


def _run_auto_approve(comments: list | None, *, comments_fail: bool = False, edit_fail: bool = False,
	guard: str = "true", helper: bool = True) -> dict:
	with tempfile.TemporaryDirectory() as workdir:
		tmp = Path(workdir)
		scripts = tmp / "scripts"
		scripts.mkdir()
		for name in SUPPORT_FOR_AUTO_APPROVE:
			if name == "orchestrate_lib.py" and not helper:
				continue
			shutil.copy(REPO_ROOT / "scripts" / name, scripts / name)
		(scripts / "label_helpers.sh").write_text('ensure_label_exists() { :; }\n', encoding="utf-8")
		(scripts / "gh_helpers.sh").write_text(
			'gh_retry() { "$@"; }\n'
			'_safe_gh_jq() { gh api "$@"; }\n'
			'gh() {\n'
			'  if [ "$1" = "issue" ] && [ "$2" = "edit" ]; then\n'
			'    printf "%s\\n" "$*" >> "${EDIT_LOG}"\n'
			'    [ "${EDIT_FAIL}" = "false" ] || return 1\n'
			'  elif [ "$2" = "repos/owner/repo/issues/123" ]; then\n'
			'    printf "%s" "${ISSUE_RESPONSE}"\n'
			'  elif [ "$2" = "user" ]; then\n'
			'    printf "pipeline-bot\\n"\n'
			'  elif [ "$2" = "--paginate" ]; then\n'
			'    printf "x\\n" >> "${PAGINATE_LOG}"\n'
			'    [ "${COMMENTS_FAIL}" = "false" ] || return 1\n'
			'    printf "%s" "${COMMENTS_RESPONSE}"\n'
			'  else\n'
			'    printf "%s\\n<<END>>\\n" "$*" >> "${POST_LOG}"\n'
			'  fi\n'
			'}\n'
			'sleep() { :; }\n',
			encoding="utf-8",
		)
		plan_file = tmp / "codex_output.txt"
		plan_file.write_text(ORDINARY_PLAN, encoding="utf-8")
		snapshot = tmp / "issue_comments.json"
		snapshot.write_text(json.dumps(SNAPSHOT), encoding="utf-8")
		logs = {name: tmp / name for name in ("output", "posts", "edits", "paginate", "summary")}
		env = os.environ.copy()
		for name in ("BASH_ENV", "ENV", "WORKSPACE_PATH", "AUTOMATION_PATH_PLAN_AUTO_APPROVAL_ENABLED",
			"ALLOW_WORKFLOW_EDITS", "PLAN_FILE", "HEAL_PLAN_GRANT_BODY_EDIT_FIX_ENABLED",
			"ENFORCE_FILES_TOUCHED", "ALLOW_OUT_OF_SCOPE_FILES", "PLAN_FILES_TOUCHED_GATE_ENABLED",
			"HEAL_ROUTE", "SUPPORT_SCRIPTS_DIR", "PLAN_BASE_CI_GATE_STAGED"):
			env.pop(name, None)
		env.update({
			"GITHUB_OUTPUT": str(logs["output"]),
			"GITHUB_STEP_SUMMARY": str(logs["summary"]),
			"GITHUB_SERVER_URL": "https://github.com",
			"PLAN_STEP_REPO": "owner/repo",
			"ISSUE_NUMBER": "123",
			"ISSUE_RESPONSE": json.dumps(ISSUE),
			"ISSUE_COMMENTS_FILE": str(snapshot),
			"PLAN_COMMENT_ID": "10",
			"POST_LOG": str(logs["posts"]),
			"EDIT_LOG": str(logs["edits"]),
			"EDIT_FAIL": str(edit_fail).lower(),
			"PAGINATE_LOG": str(logs["paginate"]),
			"COMMENTS_FAIL": str(comments_fail).lower(),
			"COMMENTS_RESPONSE": json.dumps(comments if comments is not None else []),
			"AUTO_IMPLEMENT_ON_CLEAR_PLAN": "true",
			"CODEX_OUTPUT_FILE": str(plan_file),
			"RUNNER_TEMP": str(tmp),
			"HEAL_COUNTERFACTUAL_GATE_ENABLED": "false",
			"PLAN_LATE_COMMENT_GUARD_ENABLED": guard,
			"PLAN_LATE_COMMENT_MAX_REPLANS": "3",
			"PYTHONDONTWRITEBYTECODE": "1",
		})
		run = _step(PLAN_WF, "plan", "Auto-approve clear plan")["run"]
		result = subprocess.run(["bash", "-c", run], cwd=tmp, env=env, text=True, capture_output=True, check=True)

		def _read(path: Path) -> str:
			return path.read_text(encoding="utf-8") if path.exists() else ""

		posts = [entry for entry in _read(logs["posts"]).split("\n<<END>>\n") if entry.strip()]
		return {
			"stdout": result.stdout,
			"output": _read(logs["output"]),
			"approved": any("/approved [auto-approved-by-plan]" in entry for entry in posts),
			"others": [entry for entry in posts if "/approved [auto-approved-by-plan]" not in entry],
			"edits": _read(logs["edits"]).splitlines(),
			"paginate": len(_read(logs["paginate"]).splitlines()),
		}


def test_late_owner_comment_replans_instead_of_approving() -> None:
	result = _run_auto_approve(SNAPSHOT + [PLAN_COMMENT, OWNER_LATE])
	assert not result["approved"]
	assert result["paginate"] == 1
	assert result["edits"] == ["issue edit 123 --repo owner/repo --add-label ai:planning --remove-label ai:awaiting-approval"]
	assert len(result["others"]) == 1
	body = result["others"][0]
	assert "body=/answer [auto-replan-late-comment]\n\n" in body
	assert "- [2026-12-09T22:56:32Z] @owner: https://github.com/owner/repo/issues/123#issuecomment-11" in body
	assert "<!-- ai:plan-late-comment-replan:v1 issue=123 plan_comment=10 late=1 -->" in body
	assert OWNER_LATE["body"] not in body
	assert "late_comment_replan=true" in result["output"]
	assert "auto_approve_hold_reason=late_comment_replan" in result["output"]
	assert "auto_approved=true" not in result["output"]
	assert "AI_PLAN_LATE_COMMENT_V1 phase=plan outcome=replanned issue=123 late_comments=1" in result["stdout"]
	assert "AI_PHASE_GATE_V1 phase=plan gate=auto_approve reason=late_comment outcome=defer issue=123" in result["stdout"]


def test_command_only_and_bot_late_comments_still_approve() -> None:
	late = [
		PLAN_COMMENT,
		_comment(12, "/reclarify", "2026-12-09T22:58:00Z"),
		_comment(13, "/approved", "2026-12-09T22:58:01Z"),
		_comment(14, "A bot said something", "2026-12-09T22:58:02Z", login="ci[bot]", user_type="Bot", association="NONE"),
	]
	result = _run_auto_approve(SNAPSHOT + late)
	assert result["approved"]
	assert result["others"] == [] and result["edits"] == []
	assert "auto_approved=true" in result["output"]
	assert "AI_PLAN_LATE_COMMENT_V1 phase=plan outcome=none issue=123 late_comments=0" in result["stdout"]


def test_failed_read_or_missing_helper_holds() -> None:
	result = _run_auto_approve(SNAPSHOT, comments_fail=True)
	assert not result["approved"] and result["edits"] == [] and result["others"] == []
	assert "auto_approve_hold_reason=late_comment_read_failed" in result["output"]
	assert "outcome=read_failed" in result["stdout"]
	result = _run_auto_approve(SNAPSHOT, helper=False)
	assert not result["approved"] and result["edits"] == []
	assert "auto_approve_hold_reason=late_comment_check_failed" in result["output"]


def test_replan_cap_holds_with_a_notice() -> None:
	marker = "/answer [auto-replan-late-comment]\n\n<!-- ai:plan-late-comment-replan:v1 issue=123 plan_comment=9 late=1 -->"
	prior = [_comment(100 + n, marker, f"2026-12-09T22:4{n}:00Z") for n in range(3)]
	result = _run_auto_approve(prior + SNAPSHOT + [PLAN_COMMENT, OWNER_LATE])
	assert not result["approved"] and result["edits"] == []
	assert len(result["others"]) == 1
	assert "body=/answer" not in result["others"][0]
	assert "<!-- ai:plan-late-comment-hold:v1 issue=123 plan_comment=10 late=1 -->" in result["others"][0]
	assert "outcome=replan_cap" in result["stdout"]


def test_label_edit_failure_holds_without_answer() -> None:
	result = _run_auto_approve(SNAPSHOT + [OWNER_LATE], edit_fail=True)
	assert not result["approved"]
	assert all("body=/answer" not in entry for entry in result["others"])
	assert "outcome=replan_failed" in result["stdout"]


def test_guard_off_keeps_legacy_path() -> None:
	result = _run_auto_approve(SNAPSHOT + [OWNER_LATE], guard="false")
	assert result["approved"] and result["paginate"] == 0


def test_guard_switch_is_case_insensitive() -> None:
	result = _run_auto_approve(SNAPSHOT + [PLAN_COMMENT, OWNER_LATE], guard="TRUE")
	assert not result["approved"] and result["paginate"] == 1
	assert "late_comment_replan=true" in result["output"]


# --- implement.yml ------------------------------------------------------------------


def _build_context(plan_text: str, comments: list, *, helper: bool = True) -> tuple[str, str]:
	run = _step(IMPLEMENT_WF, "implement", "Build implementation context")["run"]
	with tempfile.TemporaryDirectory() as workdir:
		tmp = Path(workdir)
		(tmp / "scripts").mkdir()
		if helper:
			shutil.copy(ORCHESTRATE_LIB, tmp / "scripts" / "orchestrate_lib.py")
		files = {
			"ISSUE_BODY_FILE": ("issue.txt", "Issue body\n"),
			"CLARIFICATION_ANSWERS_FILE": ("answers.txt", "None\n"),
			"PLAN_FILE": ("plan.txt", plan_text),
			"ISSUE_COMMENTS_FILE": ("comments.json", json.dumps(comments)),
		}
		env = {k: v for k, v in os.environ.items() if k not in ("SUPPORT_SCRIPTS_DIR", "IMPLEMENT_STAGED_SUPPORT_RUN_DIR", "BASH_ENV", "ENV")}
		for key, (name, text) in files.items():
			(tmp / name).write_text(text, encoding="utf-8")
			env[key] = str(tmp / name)
		env.update({"IMPLEMENTATION_CONTEXT_FILE": str(tmp / "context.txt"), "ISSUE_NUMBER": "123",
			"RUNNER_TEMP": str(tmp), "PYTHONDONTWRITEBYTECODE": "1"})
		result = subprocess.run(["bash", "-c", run], cwd=tmp, env=env, text=True, capture_output=True, check=True)
		return (tmp / "context.txt").read_text(encoding="utf-8"), result.stdout


MARKED_PLAN = ("Implementation Plan\n\nDo A.\n"
	"<!-- ai:plan-context-at:v1 at=2026-12-09T22:55:00Z newest=2026-12-09T22:51:00Z -->\n<!-- ai:plan-proposal:v1 -->\n")


def test_implement_context_puts_late_comments_before_the_plan() -> None:
	context, stdout = _build_context(MARKED_PLAN, SNAPSHOT + [PLAN_COMMENT, OWNER_LATE])
	assert context.index("CLARIFICATION ANSWERS") < context.index(LATE_SECTION) < context.index("APPROVED IMPLEMENTATION PLAN")
	section = context[context.index(LATE_SECTION):context.index("APPROVED IMPLEMENTATION PLAN")]
	assert f"[{OWNER_LATE['created_at']}] @owner:\n{OWNER_LATE['body']}" in section
	assert "Implementation Plan" not in section and "Original request" not in section
	assert "AI_PLAN_LATE_COMMENT_V1 phase=implement outcome=flagged issue=123 late_comments=1" in stdout


def test_implement_context_without_marker_or_helper_is_unchanged() -> None:
	comments = SNAPSHOT + [PLAN_COMMENT, OWNER_LATE]
	unmarked_plan = "Implementation Plan\n\nDo A.\n<!-- ai:plan-proposal:v1 -->\n"
	legacy, stdout = _build_context(unmarked_plan, comments)
	assert LATE_SECTION not in legacy and "AI_PLAN_LATE_COMMENT_V1" not in stdout
	assert "CLARIFICATION ANSWERS\nNone\n\nAPPROVED IMPLEMENTATION PLAN\n" in legacy
	no_helper, stdout = _build_context(MARKED_PLAN, comments, helper=False)
	assert LATE_SECTION not in no_helper
	assert "outcome=check_failed" in stdout
	assert no_helper == legacy.replace(unmarked_plan, MARKED_PLAN)
	# A marker with no late comments adds nothing either.
	quiet, stdout = _build_context(MARKED_PLAN, SNAPSHOT + [PLAN_COMMENT])
	assert LATE_SECTION not in quiet and "outcome=none" in stdout


def test_implement_step_adds_no_api_call() -> None:
	run = _step(IMPLEMENT_WF, "implement", "Build implementation context")["run"]
	assert "gh " not in run and "gh_retry" not in run and "curl" not in run


def test_plan_run_marker_comments_with_text_are_not_late() -> None:
	# The plan run's own `<!-- ai:... -->` comments posted after "Fetch issue
	# comments" (decision-scope-grant note; plan-progress when its DELETE
	# fails) go out as the owner account and carry visible text, so only the
	# `<!-- ai:` automation marker tells them apart. They must never replan.
	grant_note = ("<!-- ai:decision-scope-grant-note:v1 -->\nThe trusted answer above allows these files outside "
		"`files_touched`; the plan gate may add them.\n\n- `src/app.py`")
	progress = "<!-- ai:plan-progress -->⏳ Planning in progress — assembling context and invoking model…"
	comments = SNAPSHOT + [_comment(30, grant_note, "2026-12-09T22:53:00Z"), _comment(31, progress, "2026-12-09T22:53:01Z")]
	assert orchestrate_lib.plan_late_human_comments(comments, snapshot_ids={1, 2}) == []
	result = _run_auto_approve(comments)
	assert result["approved"] and result["edits"] == []
	assert "AI_PLAN_LATE_COMMENT_V1 phase=plan outcome=none issue=123 late_comments=0" in result["stdout"]


def test_extract_plan_keeps_marker_for_the_backstop() -> None:
	# Mirrors the "Extract implementation plan" jq selection tests
	# (tests/test_implement_extract_plan_diagnostics.py) with a marked plan
	# comment: the selected PLAN_FILE keeps the plan-context marker, so the
	# backstop in "Build implementation context" lists the late comment.
	run = _step(IMPLEMENT_WF, "implement", "Extract implementation plan")["run"]
	marked_comment = _comment(10, MARKED_PLAN.rstrip("\n"), PLAN_COMMENT["created_at"])
	approval = _comment(12, "/approved", "2026-12-09T22:59:02Z")
	comments = SNAPSHOT + [OWNER_LATE, marked_comment, approval]
	with tempfile.TemporaryDirectory() as workdir:
		tmp = Path(workdir)
		comments_file = tmp / "comments.json"
		comments_file.write_text(json.dumps(comments), encoding="utf-8")
		plan_file = tmp / "plan.txt"
		env = {k: v for k, v in os.environ.items() if k not in ("BASH_ENV", "ENV")}
		env.update(APPROVAL_COMMENT_ID="12", ISSUE_COMMENTS_FILE=str(comments_file), PLAN_FILE=str(plan_file))
		subprocess.run(["bash", "-c", run], env=env, capture_output=True, text=True, check=True, timeout=60)
		plan_text = plan_file.read_text(encoding="utf-8")
	assert "<!-- ai:plan-context-at:v1 at=2026-12-09T22:55:00Z newest=2026-12-09T22:51:00Z -->" in plan_text
	context, stdout = _build_context(plan_text, comments)
	section = context[context.index(LATE_SECTION):context.index("APPROVED IMPLEMENTATION PLAN")]
	assert f"[{OWNER_LATE['created_at']}] @owner:\n{OWNER_LATE['body']}" in section
	assert "AI_PLAN_LATE_COMMENT_V1 phase=implement outcome=flagged issue=123 late_comments=1" in stdout


# --- staging -----------------------------------------------------------------------


def test_orchestrate_lib_is_staged_for_plan_and_implement() -> None:
	for phase in ("plan", "implement"):
		result = subprocess.run(["bash", str(STAGE_HELPER), phase, "--list"], capture_output=True, text=True, check=True)
		assert "orchestrate_lib.py" in result.stdout.splitlines()
