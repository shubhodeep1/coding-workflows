#!/usr/bin/env python3
"""Standalone issues answered by the clarify-respond worker (issue #6262 follow-up).

clarify.yml delegates a standalone issue's questions to
orchestrate_clarify_respond.yml, which answers them with the Claude
clarify-respond worker, falls back to the RECOMMENDED options when the worker
fails, and records every decision (and any placeholder setup item) in the
issue's auto-decisions comment.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
RESPOND = ROOT / ".github" / "workflows" / "orchestrate_clarify_respond.yml"
RELEASE_GATE = ROOT / ".github" / "workflows" / "test-and-mark-stable.yml"
AUTO_DECISIONS = ROOT / "scripts" / "auto_decisions.py"
RESPOND_PROMPTS = (ROOT / "prompts" / "mode-clarify-respond.txt", ROOT / "prompts" / "_templates" / "mode-clarify-respond.txt")
CLARIFY_PROMPTS = (ROOT / "prompts" / "mode-clarify.txt", ROOT / "prompts" / "_templates" / "mode-clarify.txt")
SPEC = importlib.util.spec_from_file_location("auto_decisions_standalone", AUTO_DECISIONS)
auto = importlib.util.module_from_spec(SPEC)
sys.modules["auto_decisions_standalone"] = auto
SPEC.loader.exec_module(auto)

QUESTIONS = """<!-- ai:clarification-questions -->
Clarification required

**Q1: Which callers should the fix cover?**

Choices:
- **A** — Only the SUMMARISER call
- **B** — Every read-profile role (RECOMMENDED)
- **C** — B plus write-profile roles

**Q2: Which identity attests a verdict?**

Choices:
- **A** — A dedicated bot identity; provision its credentials privately (RECOMMENDED)
- **B** — Disable verdict-triggered auto-merge

Reply with:
/answer
"""

WORKER_ANSWER = """DECISIONS:
Q1: C
Q2: A

RATIONALE:
Q1: Write-profile roles read the same files,
  so the engine fix covers them too.
Q2: The fixer identity ships as a placeholder.

SETUP REQUIRED:
- FIXER_APP_TOKEN (secret): a GitHub App token used only by the fixer; until set: verdict-triggered auto-merge is skipped.
"""


def _steps() -> dict[str, dict]:
	workflow = yaml.safe_load(RESPOND.read_text(encoding="utf-8"))
	return {step.get("name", ""): step for step in workflow["jobs"]["respond"]["steps"]}


def _substitute(script: str) -> str:
	for expression, value in {
		"${{ github.repository }}": "owner/repo",
		"${{ github.server_url }}": "https://github.com",
		"${{ github.run_id }}": "1",
	}.items():
		script = script.replace(expression, value)
	assert "${{" not in script, script
	return script


def _stub_gh(bin_dir: Path, log: Path, responses: dict[str, str]) -> None:
	"""A `gh` that logs its arguments and answers `gh api <path>` from `responses`."""
	bin_dir.mkdir(parents=True, exist_ok=True)
	table = bin_dir / "responses.json"
	table.write_text(json.dumps(responses), encoding="utf-8")
	gh = bin_dir / "gh"
	gh.write_text(
		"#!/usr/bin/env python3\n"
		"import json, sys\n"
		f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
		f"table = json.load(open({str(table)!r}))\n"
		"path = next((a for a in sys.argv[2:] if not a.startswith('-') and '=' not in a), '')\n"
		"if path in table:\n"
		"    print(table[path])\n"
		"else:\n"
		"    print('{}')\n",
		encoding="utf-8",
	)
	gh.chmod(gh.stat().st_mode | stat.S_IXUSR)


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
	env = {
		"PATH": f"{tmp_path / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
		"PYTHONDONTWRITEBYTECODE": "1",
		"GITHUB_OUTPUT": str(tmp_path / "output"),
		"GITHUB_ENV": str(tmp_path / "env"),
		"RUNNER_TEMP": str(tmp_path),
		"GITHUB_RUN_ID": "1",
		"GITHUB_RUN_ATTEMPT": "1",
		"ISSUE_NUMBER": "6262",
		"ISSUE_URL": "https://github.com/owner/repo/issues/6262",
		"ISSUE_TITLE": "[security-audit] finding",
		"RUNTIME_DIR": str(tmp_path / "runtime"),
		"CODEX_OUTPUT_FILE": str(tmp_path / "runtime" / "codex_output.txt"),
	}
	for name in ("GITHUB_OUTPUT", "GITHUB_ENV"):
		Path(env[name]).touch()
	(tmp_path / "runtime").mkdir(exist_ok=True)
	env.update(extra)
	return env


def _outputs(path: Path) -> dict[str, str]:
	return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if "=" in line)


# --- Gate -----------------------------------------------------------------


def _run_gate(tmp_path: Path, comment: str, body: str = "Fix it.", state: str = "open", labels: list[str] | None = None, title: str = "[security-audit] finding", **flags: str) -> tuple[dict[str, str], str, str]:
	payload = {"number": 6262, "title": title, "body": body, "state": state, "labels": [{"name": name} for name in (labels or [])]}
	_stub_gh(tmp_path / "bin", tmp_path / "gh.log", {"repos/owner/repo/issues/6262": json.dumps(payload)})
	env = _env(
		tmp_path,
		CLARIFY_RESPOND_COMMENT_BODY=comment,
		STANDALONE_AUTO_DECIDE_ENABLED=flags.get("auto", "true"),
		STANDALONE_CLARIFY_RESPOND_ENABLED=flags.get("respond", "true"),
	)
	script = _substitute(_steps()["Check orchestrator metadata"]["run"])
	result = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	return _outputs(tmp_path / "output"), (tmp_path / "env").read_text(encoding="utf-8"), result.stdout


@pytest.mark.parametrize(
	"case, kwargs, mode, reason",
	[
		("orchestrator", {"comment": QUESTIONS, "body": "Managed by: AI Orchestrator"}, "orchestrator", None),
		("orchestrator capacity replay", {"comment": QUESTIONS.rstrip() + "\n\n<!-- ai:claude-capacity-wait-replay:v1 source=1 run=2 -->", "body": "Managed by: AI Orchestrator"}, "orchestrator", None),
		("standalone", {"comment": QUESTIONS}, "standalone", "clarify_questions"),
		("auto-decide off", {"comment": QUESTIONS, "auto": "false"}, "skip", "disabled"),
		("worker off", {"comment": QUESTIONS, "respond": "false"}, "skip", "disabled"),
		("plan or human comment", {"comment": "Clarification required\n\nQ1: ..."}, "skip", "not_clarify_questions"),
		("after /reclarify", {"comment": QUESTIONS + "\n<!-- ai:clarification-human-answer -->\n"}, "skip", "human_answer_requested"),
		("closed", {"comment": QUESTIONS, "state": "closed"}, "skip", "issue_closed"),
		("label only", {"comment": QUESTIONS, "labels": ["ai:orchestrator-managed"]}, "skip", "orchestrator_label_without_metadata"),
	],
)
def test_gate_picks_the_mode(tmp_path: Path, case: str, kwargs: dict, mode: str, reason: str | None) -> None:
	outputs, _, stdout = _run_gate(tmp_path, **kwargs)
	assert outputs["mode"] == mode, case
	assert outputs["respond"] == ("true" if mode != "skip" else "false"), case
	assert outputs["is_orchestrator"] == ("true" if mode == "orchestrator" else "false"), case
	if reason:
		outcome = "run" if mode == "standalone" else "skip"
		assert f"AI_PHASE_GATE_V1 phase=orchestrate_clarify_respond gate=standalone reason={reason} outcome={outcome} issue=6262" in stdout, case


# Issue #8650: the job filter's `contains(..., 'Clarification required')` is
# case-insensitive, so on an orchestrator-managed issue the plan comment and
# every auto-answer that quoted the ai:clarification label description ("AI
# clarification required before planning") re-ran the worker until the loop
# breaker escalated. Only clarify.yml's questions comment may be answered.
@pytest.mark.parametrize(
	"case, comment",
	[
		("plan quoting the label", "Implementation Plan\n\n- `ai:clarification)` with `--description \"AI clarification required before planning\"`\n\n<!-- ai:plan-proposal:v1 -->"),
		("auto-answer quoting the label", "/answer [auto-answered-by-orchestrator]\n\nDECISIONS:\nQ1: REFRAME\n\nRATIONALE:\nQ1: ai:clarification f9d0c4 / \"AI clarification required before planning\""),
		("legacy text without marker", "Clarification required\n\nQ1: ..."),
		("marker not on first line", "Clarification required\n<!-- ai:clarification-questions -->\n\nQ1: ..."),
	],
)
def test_gate_skips_orchestrator_comments_that_are_not_questions(tmp_path: Path, case: str, comment: str) -> None:
	outputs, _, stdout = _run_gate(tmp_path, comment, body="Managed by: AI Orchestrator")
	assert outputs["is_orchestrator"] == "true", case
	assert outputs["mode"] == "skip", case
	assert outputs["respond"] == "false", case
	assert "AI_PHASE_GATE_V1 phase=orchestrate_clarify_respond gate=orchestrator_questions reason=not_clarify_questions outcome=skip issue=6262" in stdout, case


def test_gate_logs_orchestrator_questions_run(tmp_path: Path) -> None:
	_, _, stdout = _run_gate(tmp_path, QUESTIONS, body="Managed by: AI Orchestrator")
	assert "AI_PHASE_GATE_V1 phase=orchestrate_clarify_respond gate=orchestrator_questions reason=clarify_questions outcome=run issue=6262" in stdout


def test_gate_silences_release_gate_fixtures(tmp_path: Path) -> None:
	_, env, _ = _run_gate(tmp_path, QUESTIONS, title="[E2E Clarify Negative Test] under-specified task (run 1)", body="Make it better.")
	assert "ALERT_MSG_LEVEL=SILENT" in env


def test_every_later_step_waits_for_the_gate() -> None:
	text = RESPOND.read_text(encoding="utf-8")
	assert "outputs.is_orchestrator ==" not in text
	for name, step in _steps().items():
		# The retry-helper bootstrap (issue #6634) precedes the gate step,
		# which itself calls gh_api_retry, so it cannot wait for the gate.
		if name in ("Check orchestrator metadata", "Bootstrap GitHub API retry helper"):
			continue
		condition = str(step.get("if", ""))
		assert "steps.check_orchestrator.outputs.respond == 'true'" in condition or "steps.check_orchestrator.outputs.mode == 'standalone'" in condition or "steps.ai_engine.outputs.engine == 'claude'" in condition, name


# --- Worker, facts and fallback wiring --------------------------------------


def test_facts_are_fetched_on_the_host_and_given_to_the_model() -> None:
	steps = _steps()
	names = list(steps)
	facts = steps["Fetch GitHub facts for the questions"]
	assert facts["continue-on-error"] is True
	assert "steps.semantic_cache_lookup.outputs.cache_hit != 'true'" in facts["if"]
	# A standalone question about live GitHub state must not replay a
	# semantic-cache answer produced before that state changed.
	for name in ("Semantic cache lookup", "Semantic cache store", "Restore semantic cache SQLite", "Save semantic cache SQLite"):
		assert "steps.check_orchestrator.outputs.mode != 'standalone'" in steps[name]["if"]
	assert names.index("Semantic cache lookup") < names.index("Fetch GitHub facts for the questions") < names.index("Remove git auth before Codex execution")
	assert 'python3 "${SUPPORT_SCRIPTS_DIR:-scripts}/clarify_github_facts.py"' in facts["run"]
	run = steps["Build prompt and run Codex"]["run"]
	assert run.index('echo "=== CLARIFICATION QUESTIONS ==="') < run.index('echo "=== GITHUB FACTS ==="')
	stage = steps["Stage workflow support files"]["run"]
	# The legacy copy loop (kill-switch region); the bundle helper stages the same list.
	legacy_loop = re.search(r"for f in (gh_helpers\.sh[^;]*); do", stage)
	assert legacy_loop
	for script in ("auto_decisions.py", "clarify_github_facts.py", "clarify_data_provision_guard.py"):
		assert script in legacy_loop.group(1).split()


def test_standalone_worker_failure_does_not_end_the_job() -> None:
	steps = _steps()
	assert steps["Build prompt and run Codex"]["continue-on-error"] == "${{ steps.check_orchestrator.outputs.mode == 'standalone' }}"
	assert "steps.run_codex.outcome == 'failure'" in steps["Standalone RECOMMENDED fallback"]["if"]
	assert "steps.standalone_fallback.outputs.ready == 'true'" in steps["Data-provision guard"]["if"]
	parse = steps["Parse and post answer"]["if"]
	assert "(steps.run_codex.outcome != 'failure' || steps.standalone_fallback.outputs.ready == 'true')" in parse
	names = list(steps)
	assert names.index("Standalone RECOMMENDED fallback") < names.index("Data-provision guard") < names.index("Parse and post answer") < names.index("Record standalone auto-decisions")


def _install_scripts(tmp_path: Path, sent: Path) -> None:
	scripts = tmp_path / "scripts"
	scripts.mkdir(exist_ok=True)
	shutil.copy(AUTO_DECISIONS, scripts / "auto_decisions.py")
	(scripts / "tg_helpers.sh").write_text(
		f'tg_send_phase_tracked() {{ printf "%s|%s\\n" "$4" "$3" >> "{sent}"; }}\n', encoding="utf-8"
	)


def _run_fallback(tmp_path: Path, questions: str) -> tuple[dict[str, str], str, str]:
	sent = tmp_path / "sent.txt"
	_install_scripts(tmp_path, sent)
	env = _env(tmp_path)
	(tmp_path / "runtime" / "clarification_comment.txt").write_text(questions, encoding="utf-8")
	Path(env["CODEX_OUTPUT_FILE"]).write_text("partial output from a failed attempt", encoding="utf-8")
	script = _substitute(_steps()["Standalone RECOMMENDED fallback"]["run"])
	result = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	return _outputs(tmp_path / "output"), Path(env["CODEX_OUTPUT_FILE"]).read_text(encoding="utf-8"), (sent.read_text(encoding="utf-8") if sent.exists() else "") + result.stdout


def test_fallback_posts_recommended_options_without_paging(tmp_path: Path) -> None:
	outputs, answers, log = _run_fallback(tmp_path, QUESTIONS)
	assert outputs["ready"] == "true"
	# `jq -r` adds one newline, as in clarify.yml's own RECOMMENDED path.
	assert answers.rstrip("\n") == "Q1: B\nQ2: A"
	assert "STANDALONE_AUTO_DECIDE issue=6262 outcome=fallback reason=worker_failed decisions=2" in log
	assert "CRITICAL" not in log


def test_fallback_pages_when_a_question_has_no_recommendation(tmp_path: Path) -> None:
	outputs, _, log = _run_fallback(tmp_path, QUESTIONS.replace(" (RECOMMENDED)", "", 1))
	assert outputs["ready"] == "false"
	assert "reason=worker_failed_undecided" in log
	assert "CRITICAL|Clarification required for #6262: [security-audit] finding" in log


def test_fallback_guard_checks_later_recommended_answer(tmp_path: Path) -> None:
	questions = QUESTIONS.replace("A dedicated bot identity; provision its credentials privately", "Provide the PR URL for verification")
	questions = questions.replace("Disable verdict-triggered auto-merge", "Skip this verification")
	outputs, answers, _ = _run_fallback(tmp_path, questions)
	assert outputs["ready"] == "true"
	clarification_path = tmp_path / "runtime" / "clarification_comment.txt"
	answer_path = tmp_path / "runtime" / "codex_output.txt"
	assert answers.rstrip("\n") == "Q1: B\nQ2: A"
	result = subprocess.run(
		[sys.executable, str(ROOT / "scripts" / "clarify_data_provision_guard.py"),
		"--clarification-file", str(clarification_path), "--answers-file", str(answer_path)],
		capture_output=True, text=True, check=True,
	)
	assert "Q1: B\nQ2: B" in result.stdout
	assert "Q2: overrode A -> B" in result.stdout


def _run_record(tmp_path: Path, comments: list[dict], answer: str = WORKER_ANSWER, **extra: str) -> tuple[list[list[str]], str]:
	_install_scripts(tmp_path, tmp_path / "sent.txt")
	_stub_gh(tmp_path / "bin", tmp_path / "gh.log", {})
	settings = {"CLARIFICATION_COMMENT_ID": "5986601001", "CLARIFY_RESPOND_FALLBACK_READY": "false", "CLARIFY_RESPOND_CACHE_HIT": "false", "CLARIFY_RESPOND_ENGINE": "claude"}
	settings.update(extra)
	env = _env(tmp_path, **settings)
	(tmp_path / "runtime" / "clarification_comment.txt").write_text(QUESTIONS, encoding="utf-8")
	(tmp_path / "runtime" / "issue_all_comments.json").write_text(json.dumps(comments), encoding="utf-8")
	Path(env["CODEX_OUTPUT_FILE"]).write_text(answer, encoding="utf-8")
	script = _substitute(_steps()["Record standalone auto-decisions"]["run"])
	result = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	log = tmp_path / "gh.log"
	calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
	return calls, result.stdout


def _body(call: list[str]) -> str:
	return next(arg.split("=", 1)[1] for arg in call if arg.startswith("body="))


def test_worker_decisions_and_setup_items_are_recorded(tmp_path: Path) -> None:
	calls, stdout = _run_record(tmp_path, [])
	assert len(calls) == 1 and calls[0][:2] == ["api", "repos/owner/repo/issues/6262/comments"]
	body = _body(calls[0])
	assert body.startswith(auto.MARKER + "\n")
	assert "- **AD-1** (clarify comment 5986601001, clarify-respond on claude, Q1) Which callers should the fix cover? → **C**: Write-profile roles read the same files, so the engine fix covers them too." in body
	assert "→ **A**: The fixer identity ships as a placeholder." in body
	assert "### Setup required" in body
	assert "- **SETUP-1** FIXER_APP_TOKEN (secret): a GitHub App token used only by the fixer; until set: verdict-triggered auto-merge is skipped." in body
	assert "STANDALONE_AUTO_DECIDE issue=6262 outcome=answered decider=clarify-respond_on_claude decisions=2 ad_total=2 setup_total=1" in stdout


def test_a_later_cycle_updates_the_comment_in_place(tmp_path: Path) -> None:
	first = auto.render([], auto.from_answers(QUESTIONS, WORKER_ANSWER), "clarify comment 1, clarify-respond on claude")
	existing = {"id": 77, "body": first["body"], "author_association": "OWNER", "user": {"login": "owner"}, "created_at": "2026-10-05T00:00:00Z"}
	calls, stdout = _run_record(tmp_path, [existing], "Q1: B\nQ2: B\n", CLARIFY_RESPOND_FALLBACK_READY="true")
	assert calls[0][:4] == ["api", "-X", "PATCH", "repos/owner/repo/issues/comments/77"]
	body = _body(calls[0])
	assert "**AD-3** (clarify comment 5986601001, RECOMMENDED fallback, Q1)" in body
	# The setup item from the first cycle is kept, not duplicated.
	assert body.count("FIXER_APP_TOKEN") == 1
	assert "decider=RECOMMENDED_fallback" in stdout


# --- Decision scope grant (#10735) ------------------------------------------

GRANT_QUESTIONS = """<!-- ai:clarification-questions -->
**Q1: Where may the fix change code?**

Choices:
- **A** — Also change `ft.games/streaks_quests.py`, where `get_hub_state` is slow (RECOMMENDED)
- **B** — Only the route handler; `ft.games/rejected.py` stays untouched
- **C** — Also change `ft.games/profile.py` and `scripts/helper.sh`

**Q2: Which cache?**

Choices:
- **A** — None (RECOMMENDED)
- **B** — `ft.games/cache.py`
"""


def test_auto_decisions_step_appends_decision_scope_grant_markers(tmp_path: Path) -> None:
	_install_scripts(tmp_path, tmp_path / "sent.txt")
	shutil.copy(ROOT / "scripts" / "files_touched_scope_guard.py", tmp_path / "scripts" / "files_touched_scope_guard.py")
	_stub_gh(tmp_path / "bin", tmp_path / "gh.log", {})
	env = _env(tmp_path, CLARIFICATION_COMMENT_ID="7451475092", CLARIFY_RESPOND_FALLBACK_READY="false",
		CLARIFY_RESPOND_CACHE_HIT="false", CLARIFY_RESPOND_ENGINE="claude")
	runtime = tmp_path / "runtime"
	(runtime / "clarification_comment.txt").write_text(GRANT_QUESTIONS, encoding="utf-8")
	(runtime / "issue_all_comments.json").write_text("[]", encoding="utf-8")
	(runtime / "issue_meta.json").write_text(json.dumps({"number": 6262, "created_at": "2026-11-30T10:00:00Z",
		"body": "Fix it.\n\nfiles_touched:\n  - api/routes.py\n"}), encoding="utf-8")
	Path(env["CODEX_OUTPUT_FILE"]).write_text(
		"DECISIONS:\nQ1: A+C\nQ2: A\n\nRATIONALE:\nQ1: The slow code is in `ft.games/rationale_only.py` too.\nQ2: No cache.\n",
		encoding="utf-8")
	script = _substitute(_steps()["Record standalone auto-decisions"]["run"])
	result = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	calls = [json.loads(line) for line in (tmp_path / "gh.log").read_text(encoding="utf-8").splitlines()]
	assert len(calls) == 1 and calls[0][:2] == ["api", "repos/owner/repo/issues/6262/comments"]
	body = _body(calls[0])
	assert body.startswith(auto.MARKER + "\n")
	grant_lines = [line for line in body.splitlines() if line.startswith("<!-- ai:decision-scope-grant:v1 ")]
	# One grant, for AD-1 (Q1), listing only the chosen options' exact,
	# unprotected files outside files_touched: not the rejected option, the
	# rationale or the protected script; Q2's pick names no file.
	assert len(grant_lines) == 1, body
	match = re.fullmatch(r"<!-- ai:decision-scope-grant:v1 issue=6262 decision=AD-1 paths=([A-Za-z0-9+/=]+) -->", grant_lines[0])
	assert match, grant_lines
	import base64
	assert json.loads(base64.b64decode(match.group(1))) == ["ft.games/streaks_quests.py", "ft.games/profile.py"]
	assert "PLAN_DECISION_SCOPE_GRANT outcome=recorded issue=6262 decision=AD-1 paths=2 source=clarify_respond" in result.stdout
	# #12463: option C also names the protected `scripts/helper.sh`; no
	# operator-step helper is staged here, so only the log line records it.
	assert ("PLAN_DECISION_SCOPE_GRANT outcome=unsatisfiable issue=6262 paths=1 operator_step=helper_unavailable "
		"source=clarify_respond") in result.stdout
	# The next cycle keeps the grant line in place.
	again = auto.render([{"id": 9, "body": body, "author_association": "OWNER", "user": {"login": "o"},
		"created_at": "2026-11-30T11:00:00Z"}], auto.from_answers(GRANT_QUESTIONS, "Q2: B\n"), "next")
	assert again["body"].count(grant_lines[0]) == 1


def _run_protected_record(tmp_path: Path, helper_exit: int) -> tuple[list[list[str]], str, Path]:
	_install_scripts(tmp_path, tmp_path / "sent.txt")
	shutil.copy(ROOT / "scripts" / "files_touched_scope_guard.py", tmp_path / "scripts" / "files_touched_scope_guard.py")
	helper_log = tmp_path / "operator_step.json"
	(tmp_path / "scripts" / "operator_step_issue.py").write_text(
		"import json, os, sys\n"
		"args = sys.argv[1:]\n"
		"steps = open(args[args.index('--steps-file') + 1], encoding='utf-8').read()\n"
		f"json.dump({{'argv': args, 'env': sorted(os.environ), 'steps': steps}}, open({str(helper_log)!r}, 'w'))\n"
		f"sys.exit({helper_exit})\n",
		encoding="utf-8")
	_stub_gh(tmp_path / "bin", tmp_path / "gh.log", {})
	env = _env(tmp_path, CLARIFICATION_COMMENT_ID="7451475092", CLARIFY_RESPOND_FALLBACK_READY="false",
		CLARIFY_RESPOND_CACHE_HIT="false", CLARIFY_RESPOND_ENGINE="claude",
		AI_COMMENT_SIGNING_SECRET="do-not-pass", AI_COMMENT_JOB_TOKEN="do-not-pass")
	runtime = tmp_path / "runtime"
	(runtime / "clarification_comment.txt").write_text(GRANT_QUESTIONS, encoding="utf-8")
	(runtime / "issue_all_comments.json").write_text("[]", encoding="utf-8")
	(runtime / "issue_meta.json").write_text(json.dumps({"number": 6262, "created_at": "2026-11-30T10:00:00Z",
		"body": "Fix it.\n\nfiles_touched:\n  - api/routes.py\n"}), encoding="utf-8")
	Path(env["CODEX_OUTPUT_FILE"]).write_text("DECISIONS:\nQ1: A+C\nQ2: A\n", encoding="utf-8")
	script = _substitute(_steps()["Record standalone auto-decisions"]["run"])
	result = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	calls = [json.loads(line) for line in (tmp_path / "gh.log").read_text(encoding="utf-8").splitlines()]
	return calls, result.stdout, helper_log


def test_auto_decisions_step_records_unsatisfiable_protected_decision(tmp_path: Path) -> None:
	# #12463: a chosen option needing a protected file outside files_touched
	# can never be granted, so the step logs it and upserts one operator step.
	calls, stdout, helper_log = _run_protected_record(tmp_path, 0)
	assert ("PLAN_DECISION_SCOPE_GRANT outcome=unsatisfiable issue=6262 paths=1 operator_step=written "
		"source=clarify_respond") in stdout
	record = json.loads(helper_log.read_text(encoding="utf-8"))
	argv = record["argv"]
	assert argv[0] == "upsert"
	assert argv[argv.index("--key") + 1] == "decision-scope-6262"
	assert argv[argv.index("--repo") + 1] == "owner/repo"
	assert argv[argv.index("--source") + 1] == "Decision scope for #6262"
	assert "AI_COMMENT_SIGNING_SECRET" not in record["env"] and "AI_COMMENT_JOB_TOKEN" not in record["env"]
	steps = json.loads(record["steps"])
	assert len(steps) == 1
	assert steps[0]["title"] == "Issue #6262: a clarify decision needs protected files outside files_touched"
	assert steps[0]["instructions"].startswith("`scripts/helper.sh`. A decision scope grant cannot add these files.")
	# The auto-decisions comment, with the grant for the unprotected paths, is still posted.
	assert len(calls) == 1 and calls[0][:2] == ["api", "repos/owner/repo/issues/6262/comments"]
	body = _body(calls[0])
	assert body.startswith(auto.MARKER + "\n")
	assert "<!-- ai:decision-scope-grant:v1 issue=6262 decision=AD-1 paths=" in body
	assert "scripts/helper.sh" not in body.split("<!-- ai:decision-scope-grant:v1", 1)[1]


def test_auto_decisions_step_logs_failed_operator_step(tmp_path: Path) -> None:
	calls, stdout, _ = _run_protected_record(tmp_path, 3)
	assert ("PLAN_DECISION_SCOPE_GRANT outcome=unsatisfiable issue=6262 paths=1 operator_step=failed "
		"source=clarify_respond") in stdout
	assert len(calls) == 1


PROTECTED_ANSWER = (
	"DECISIONS:\nQ1: A+C\nQ2: A\n\nRATIONALE:\nQ1: C\nQ2: A\n\n"
	"SETUP REQUIRED:\n- FIXER_APP_TOKEN (secret): a token; until set: skipped\n"
)


def _run_protected_guard(tmp_path: Path, answer: str, helper_exit: int = 0, **extra: str) -> tuple[str, str, Path]:
	_install_scripts(tmp_path, tmp_path / "sent.txt")
	shutil.copy(ROOT / "scripts" / "files_touched_scope_guard.py", tmp_path / "scripts" / "files_touched_scope_guard.py")
	helper_log = tmp_path / "operator_step.json"
	(tmp_path / "scripts" / "operator_step_issue.py").write_text(
		"import json, os, sys\n"
		"args = sys.argv[1:]\n"
		"steps = open(args[args.index('--steps-file') + 1], encoding='utf-8').read()\n"
		f"json.dump({{'argv': args, 'env': sorted(os.environ), 'steps': steps}}, open({str(helper_log)!r}, 'w'))\n"
		f"sys.exit({helper_exit})\n",
		encoding="utf-8")
	_stub_gh(tmp_path / "bin", tmp_path / "gh.log", {})
	env = _env(tmp_path, AI_COMMENT_SIGNING_SECRET="do-not-pass", AI_COMMENT_JOB_TOKEN="do-not-pass", **extra)
	runtime = tmp_path / "runtime"
	(runtime / "clarification_comment.txt").write_text(GRANT_QUESTIONS, encoding="utf-8")
	(runtime / "issue_meta.json").write_text(json.dumps({"number": 6262, "created_at": "2026-11-30T10:00:00Z",
		"body": "Fix it.\n\nfiles_touched:\n  - api/routes.py\n"}), encoding="utf-8")
	Path(env["CODEX_OUTPUT_FILE"]).write_text(answer, encoding="utf-8")
	script = _substitute(_steps()["Protected-scope decision guard"]["run"])
	result = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	return Path(env["CODEX_OUTPUT_FILE"]).read_text(encoding="utf-8"), result.stdout, helper_log


def test_protected_scope_guard_runs_before_the_poster() -> None:
	# #12463: the operator step replaces the /answer, so the guard must run
	# before the poster and only in standalone mode.
	steps = _steps()
	names = list(steps)
	assert names.index("Data-provision guard") < names.index("Protected-scope decision guard") < names.index("Parse and post answer")
	step = steps["Protected-scope decision guard"]
	assert "steps.check_orchestrator.outputs.mode == 'standalone'" in step["if"]
	assert step.get("continue-on-error") is True
	assert "AI_COMMENT_SIGNING_SECRET" not in step["env"] and "AI_COMMENT_JOB_TOKEN" not in step["env"]


def test_protected_scope_guard_escalates_instead_of_answering(tmp_path: Path) -> None:
	# #12463: Q1's option C names the protected `scripts/helper.sh`, which no
	# grant can cover: Q1 becomes ESCALATE (so the poster escalates and posts
	# no /answer) and one operator step is upserted. Q2 is untouched.
	answer, stdout, helper_log = _run_protected_guard(tmp_path, PROTECTED_ANSWER)
	assert ("PLAN_DECISION_SCOPE_GRANT outcome=unsatisfiable issue=6262 paths=1 questions=1 operator_step=written "
		"answer=escalated source=clarify_respond_guard") in stdout
	lines = answer.splitlines()
	assert lines[:3] == ["DECISIONS:", "Q1: ESCALATE", "Q2: A"]
	# The rationale and setup sections are kept as written.
	assert "RATIONALE:\nQ1: C\nQ2: A\n" in answer and "- FIXER_APP_TOKEN (secret)" in answer
	# The poster's ESCALATE detection and its ESCALATION quote see the block.
	assert re.search(r"^Q[0-9]+:\s*ESCALATE", answer, re.MULTILINE)
	escalation = answer[answer.index("\nESCALATION:\n") + 1:]
	assert escalation.startswith("ESCALATION:\nQ1:\n  missing: a files_touched list that covers `scripts/helper.sh`\n")
	assert "  suggested_scope_change: add `scripts/helper.sh` to files_touched" in escalation
	# The auto-decisions parser now records Q1 as ESCALATE, not A+C.
	decisions = auto.from_answers(GRANT_QUESTIONS, answer)["decisions"]
	assert [(d["qid"], d["pick"]) for d in decisions] == [("Q1", "ESCALATE"), ("Q2", "A")]
	record = json.loads(helper_log.read_text(encoding="utf-8"))
	argv = record["argv"]
	assert argv[0] == "upsert" and argv[argv.index("--key") + 1] == "decision-scope-6262"
	assert argv[argv.index("--repo") + 1] == "owner/repo"
	assert "AI_COMMENT_SIGNING_SECRET" not in record["env"] and "AI_COMMENT_JOB_TOKEN" not in record["env"]
	steps = json.loads(record["steps"])
	assert len(steps) == 1 and steps[0]["instructions"].startswith("`scripts/helper.sh`. A decision scope grant")
	# The guard itself never posts a comment.
	assert not (tmp_path / "gh.log").exists()


def test_protected_scope_guard_logs_failed_operator_step_but_still_escalates(tmp_path: Path) -> None:
	answer, stdout, _ = _run_protected_guard(tmp_path, PROTECTED_ANSWER, helper_exit=3)
	assert "operator_step=failed answer=escalated source=clarify_respond_guard" in stdout
	assert answer.splitlines()[1] == "Q1: ESCALATE"


def test_protected_scope_guard_still_checks_an_answer_that_already_escalates(tmp_path: Path) -> None:
	# Q2 already escalates; Q1's protected pick still gets its ESCALATE line,
	# its ESCALATION entry (after the worker's own block, which the poster
	# quotes to the end) and the operator step.
	answer = "DECISIONS:\nQ1: A+C\nQ2: ESCALATE\n\nESCALATION:\nQ2:\n  missing: x\n"
	after, stdout, helper_log = _run_protected_guard(tmp_path, answer)
	assert ("PLAN_DECISION_SCOPE_GRANT outcome=unsatisfiable issue=6262 paths=1 questions=1 operator_step=written "
		"answer=escalated source=clarify_respond_guard") in stdout
	assert after.splitlines()[:3] == ["DECISIONS:", "Q1: ESCALATE", "Q2: ESCALATE"]
	escalation = after[after.index("\nESCALATION:\n") + 1:]
	assert escalation.startswith("ESCALATION:\nQ2:\n  missing: x\n")
	assert "Q1:\n  missing: a files_touched list that covers `scripts/helper.sh`\n" in escalation
	assert helper_log.exists()


@pytest.mark.parametrize("answer", [
	"DECISIONS:\nQ1: A\nQ2: B\n\nRATIONALE:\nQ1: A\nQ2: B\n",
	"DECISIONS:\nQ1: A\nQ2: ESCALATE\n\nESCALATION:\nQ2:\n  missing: x\n",
])
def test_protected_scope_guard_leaves_other_answers_alone(tmp_path: Path, answer: str) -> None:
	# No protected path chosen (also when another question already
	# escalates): nothing changes and no operator step is written.
	after, stdout, helper_log = _run_protected_guard(tmp_path, answer)
	assert after == answer
	assert "outcome=unsatisfiable" not in stdout
	assert not helper_log.exists()


def test_protected_scope_guard_switch_off_changes_nothing(tmp_path: Path) -> None:
	after, stdout, helper_log = _run_protected_guard(tmp_path, PROTECTED_ANSWER, PLAN_DECISION_SCOPE_GRANT_ENABLED="off")
	assert after == PROTECTED_ANSWER and stdout == "" and not helper_log.exists()


def test_auto_decisions_step_with_the_switch_off_posts_no_grant(tmp_path: Path) -> None:
	_install_scripts(tmp_path, tmp_path / "sent.txt")
	shutil.copy(ROOT / "scripts" / "files_touched_scope_guard.py", tmp_path / "scripts" / "files_touched_scope_guard.py")
	_stub_gh(tmp_path / "bin", tmp_path / "gh.log", {})
	env = _env(tmp_path, CLARIFICATION_COMMENT_ID="7451475092", CLARIFY_RESPOND_FALLBACK_READY="false",
		CLARIFY_RESPOND_CACHE_HIT="false", CLARIFY_RESPOND_ENGINE="claude", PLAN_DECISION_SCOPE_GRANT_ENABLED="Off")
	runtime = tmp_path / "runtime"
	(runtime / "clarification_comment.txt").write_text(GRANT_QUESTIONS, encoding="utf-8")
	(runtime / "issue_all_comments.json").write_text("[]", encoding="utf-8")
	(runtime / "issue_meta.json").write_text(json.dumps({"number": 6262, "created_at": "2026-11-30T10:00:00Z",
		"body": "Fix it.\n\nfiles_touched:\n  - api/routes.py\n"}), encoding="utf-8")
	Path(env["CODEX_OUTPUT_FILE"]).write_text("DECISIONS:\nQ1: A+C\nQ2: A\n", encoding="utf-8")
	step = _steps()["Record standalone auto-decisions"]
	assert step["env"]["PLAN_DECISION_SCOPE_GRANT_ENABLED"] == "${{ vars.PLAN_DECISION_SCOPE_GRANT_ENABLED || 'true' }}"
	result = subprocess.run(["bash", "-c", _substitute(step["run"])], cwd=tmp_path, env=env, capture_output=True,
		text=True, check=False)
	assert result.returncode == 0, result.stderr
	calls = [json.loads(line) for line in (tmp_path / "gh.log").read_text(encoding="utf-8").splitlines()]
	assert len(calls) == 1 and "ai:decision-scope-grant:v1" not in _body(calls[0])
	assert "PLAN_DECISION_SCOPE_GRANT outcome=skipped issue=6262 reason=disabled source=clarify_respond" in result.stdout


def test_auto_decisions_step_without_the_guard_posts_no_grant(tmp_path: Path) -> None:
	calls, stdout = _run_record(tmp_path, [])
	assert len(calls) == 1 and "ai:decision-scope-grant:v1" not in _body(calls[0])
	assert "PLAN_DECISION_SCOPE_GRANT outcome=skipped issue=6262 reason=helper_unavailable source=clarify_respond" in stdout


def test_clarify_respond_stages_the_scope_guard() -> None:
	text = RESPOND.read_text(encoding="utf-8")
	assert "clarify_data_provision_guard.py files_touched_scope_guard.py; do" in text
	stage = (ROOT / "scripts" / "stage_support_for_phase.sh").read_text(encoding="utf-8")
	assert "clarify_data_provision_guard.py files_touched_scope_guard.py\n\t\t)" in stage


# --- auto_decisions.py from-answers ----------------------------------------


def test_from_answers_reads_picks_rationale_and_setup() -> None:
	result = auto.from_answers(QUESTIONS, WORKER_ANSWER)
	assert result["answers"] == "Q1: C\nQ2: A\n" and result["undecided"] == []
	first = result["decisions"][0]
	assert first["pick"] == "C"
	assert first["why"] == "Write-profile roles read the same files, so the engine fix covers them too."
	assert [alt["letter"] for alt in first["alternatives"]] == ["A", "B"]
	assert result["setup"] == ["FIXER_APP_TOKEN (secret): a GitHub App token used only by the fixer; until set: verdict-triggered auto-merge is skipped."]
	assert auto.from_answers(QUESTIONS, WORKER_ANSWER.replace("Q1: Write-profile", "**Q1**: Write-profile"))["decisions"][0]["why"] == first["why"]


@pytest.mark.parametrize("setup_heading", ["**SETUP REQUIRED:**", "### SETUP REQUIRED:"])
def test_from_answers_reads_emphasized_section_headings(setup_heading: str) -> None:
	answer = WORKER_ANSWER.replace("RATIONALE:", "**RATIONALE:**").replace("SETUP REQUIRED:", setup_heading)
	result = auto.from_answers(QUESTIONS, answer)
	assert result["decisions"][0]["why"] == "Write-profile roles read the same files, so the engine fix covers them too."
	assert result["setup"] == ["FIXER_APP_TOKEN (secret): a GitHub App token used only by the fixer; until set: verdict-triggered auto-merge is skipped."]


def test_from_answers_handles_strategies_guard_overrides_and_missing_decisions() -> None:
	answer = (
		"DECISIONS:\nQ1: DERIVE_FROM_REPO\n\nRATIONALE:\nQ1: B\n\n"
		"EXECUTION PLAN (required for any non-letter decision):\nQ1:\n  strategy: derive_from_repo\n\n"
		"DATA-PROVISION GUARD OVERRIDES:\n  Q2: overrode A -> B (option requires external data)\n"
	)
	result = auto.from_answers(QUESTIONS, answer)
	assert result["answers"] == "Q1: DERIVE_FROM_REPO\n"
	assert result["decisions"][0]["why"] == "B"
	assert [alt["letter"] for alt in result["decisions"][0]["alternatives"]] == ["A", "B", "C"]
	assert result["undecided"] == ["Q2"] and result["setup"] == []
	# The RECOMMENDED fallback writes bare answer lines with no headings.
	bare = auto.from_answers(QUESTIONS, "Q1: B\nQ2: A\n")
	assert bare["answers"] == "Q1: B\nQ2: A\n"
	assert bare["decisions"][0]["why"] == "Every read-profile role"


@pytest.mark.parametrize("section_header", [
	"**RATIONALE:**", "## RATIONALE:", "EXECUTION PLAN (required for any non-letter decision):",
	"ESCALATION (required for any ESCALATE decision):", "SETUP REQUIRED (only when a decision relies on a placeholder):",
	"**DATA-PROVISION GUARD OVERRIDES:**",
])
def test_data_guard_ignores_lettered_lines_outside_decisions(section_header: str) -> None:
	guard_spec = importlib.util.spec_from_file_location("clarify_data_provision_guard", ROOT / "scripts" / "clarify_data_provision_guard.py")
	guard_module = importlib.util.module_from_spec(guard_spec)
	guard_spec.loader.exec_module(guard_module)
	assert guard_module._parse_answers(f"DECISIONS:\nQ1: A\n{section_header}\nQ1: B\n") == {"Q1": ["A"]}


def test_data_guard_rewrites_emphasized_decisions_before_posting(tmp_path: Path) -> None:
	questions = QUESTIONS.replace("A dedicated bot identity; provision its credentials privately", "Provide the PR URL for verification")
	questions = questions.replace("Disable verdict-triggered auto-merge", "Skip this verification")
	clarification = tmp_path / "questions.txt"
	clarification.write_text(questions, encoding="utf-8")
	answers = tmp_path / "answer.txt"
	answers.write_text("**DECISIONS:**\n**Q1**: **B**\n**Q2**: **A**\n\n**RATIONALE:**\nQ2: This needs a URL.\n", encoding="utf-8")
	result = subprocess.run(
		[sys.executable, str(ROOT / "scripts" / "clarify_data_provision_guard.py"),
		"--clarification-file", str(clarification), "--answers-file", str(answers)],
		capture_output=True, text=True, check=True,
	)
	assert "Q2: B\n" in result.stdout and "Q2: overrode A -> B" in result.stdout
	assert auto.from_answers(questions, result.stdout)["answers"] == "Q1: B\nQ2: B\n"


def test_setup_items_cannot_inject_a_comment_delimiter_or_reference_an_issue() -> None:
	answer = "DECISIONS:\nQ1: B\n\nSETUP REQUIRED:\n- TOKEN --> <!-- x --> fixes #12\n"
	body = auto.render([], auto.from_answers(QUESTIONS, answer), "c")["body"]
	assert body.count("<!--") == 1 and body.count("-->") == 1
	section = auto.pr_section([{"id": 1, "body": body, "author_association": "OWNER", "user": {"login": "o"}}])
	assert "### Setup required" in section and "SETUP-1" in section
	assert not re.search(r"#\d", section)


def test_from_answers_cli(tmp_path: Path) -> None:
	questions = tmp_path / "q.txt"
	questions.write_text(QUESTIONS, encoding="utf-8")
	answers = tmp_path / "a.txt"
	answers.write_text(WORKER_ANSWER, encoding="utf-8")
	result = subprocess.run([sys.executable, str(AUTO_DECISIONS), "from-answers", "--questions-file", str(questions), "--answers-file", str(answers)], capture_output=True, text=True, check=False)
	assert result.returncode == 0 and json.loads(result.stdout)["answers"] == "Q1: C\nQ2: A\n"
	missing = subprocess.run([sys.executable, str(AUTO_DECISIONS), "from-answers", "--questions-file", str(questions), "--answers-file", str(tmp_path / "none")], capture_output=True, text=True, check=False)
	assert missing.returncode == 2


# --- Prompt contracts --------------------------------------------------------


@pytest.mark.parametrize("prompt", RESPOND_PROMPTS, ids=lambda path: str(path.relative_to(ROOT)))
def test_worker_prompt_carries_placeholder_and_no_intent_rules(prompt: Path) -> None:
	text = prompt.read_text(encoding="utf-8")
	assert "Placeholder rule (credentials and setup):" in text
	assert "UPPER_SNAKE_CASE secret or repository variable" in text
	assert "A missing credential\n  or setup step is never a reason to ESCALATE" in text
	assert "SETUP REQUIRED (only when a decision relies on a placeholder):" in text
	assert "GITHUB FACTS" in text
	# The release gate's negative clarify fixture must be escalated, never
	# answered: its body is exactly the example the no-intent rule names.
	assert "No-intent rule:" in text and '"Make it better."' in text
	assert "ESCALATE every question that asks what the work should be" in text


@pytest.mark.parametrize("prompt", RESPOND_PROMPTS, ids=lambda path: str(path.relative_to(ROOT)))
def test_worker_prompt_carries_protected_scope_rule(prompt: Path) -> None:
	# #12092 / #12463: the worker auto-picked an option that moved the fix into
	# scripts/, which no decision scope grant can cover, and the plan gate
	# held the issue on scope.
	text = prompt.read_text(encoding="utf-8")
	assert "Protected-scope rule:" in text
	assert ("- A decision cannot add files under `.github/`, `.claude/`, `scripts/`,\n"
		"  `prompts/`, `workflow-templates/` or `db/contracts/` to the issue's\n"
		"  files_touched list.") in text
	assert "- Prefer a lettered option whose files stay inside files_touched." in text
	assert "and ESCALATE that question." in text
	assert "or when the no-intent rule or the protected-scope rule applies." in text
	assert text.index("Pipeline-capability rule:") < text.index("Protected-scope rule:") < text.index("ESCALATE rule:")


@pytest.mark.parametrize("prompt", RESPOND_PROMPTS, ids=lambda path: str(path.relative_to(ROOT)))
def test_worker_prompt_limits_steps_to_file_changes(prompt: Path) -> None:
	# tele-funtoken-msg-scoring#4992: a decision whose steps were "post a
	# tracking comment and wait for open PR #4991" reached implement, which
	# can only change files, and ended in a BLOCKED run.
	text = prompt.read_text(encoding="utf-8")
	assert "Pipeline-capability rule:" in text
	assert "Never write execution steps that post comments, close\n  issues, or check or wait for another pull request." in text
	assert "The planner then holds the issue on the blocked path until that\n  pull request merges" in text


def test_release_gate_fixture_still_matches_the_no_intent_example() -> None:
	gate = RELEASE_GATE.read_text(encoding="utf-8")
	assert 'TITLE="[E2E Clarify Negative Test] under-specified task (run ${GITHUB_RUN_ID})"' in gate
	assert 'BODY="Make it better."' in gate


@pytest.mark.parametrize("prompt", CLARIFY_PROMPTS, ids=lambda path: str(path.relative_to(ROOT)))
def test_clarify_prompt_never_blocks_on_credentials(prompt: Path) -> None:
	text = prompt.read_text(encoding="utf-8")
	assert "- Credentials and setup never block." in text
	assert "a private credential, a not-yet-existing commit SHA" not in text
	blocked = text[text.index("- If a required input is the content of an auth-walled"):]
	assert "emit exactly `BLOCKED: <short reason>`" in blocked.split("\n- ", 1)[0]


HEAL_SCOPE_PROMPT_RULE = (
	"- For a workflow heal (`ai:workflow-heal`), the editable paths are fixed by the pipeline "
	"(see HEAL SCOPE when present). Never ask a question, offer an option or choose an answer "
	"that widens that scope or re-issues the heal. Decide within the scope; if the fix needs a "
	"path outside it, say so plainly and let the plan gate hold the plan.\n"
)


def test_prompts_carry_the_heal_scope_rule_in_both_pairs() -> None:
	# Heal #8287: clarify-respond auto-answered "re-issue with the correct
	# scope", which no code does, and the heal stalled.
	for pair, start, end in ((RESPOND_PROMPTS, "Decision rules:", "Derivation ladder:"),
			(CLARIFY_PROMPTS, "Rules:", "Advisory signal:")):
		sections = []
		for prompt in pair:
			text = prompt.read_text(encoding="utf-8")
			assert text.count(HEAL_SCOPE_PROMPT_RULE) == 1, prompt
			section = text[text.index(start):text.index(end)]
			assert HEAL_SCOPE_PROMPT_RULE in section, prompt
			sections.append(section)
		assert sections[0] == sections[1]


def test_runtime_clarify_prompt_keeps_placeholder_rule() -> None:
	text = (ROOT / ".github" / "workflows" / "clarify.yml").read_text(encoding="utf-8")
	inline = text.split("<<'PROMPT'", 1)[1].split("\n          PROMPT", 1)[0]
	assert "Credentials and setup never block" in inline
	assert "Missing critical information (credentials," not in inline
	assert "private credential, a not-yet-existing commit SHA" not in inline
	assert "Only when the task depends on the content of an auth-walled or" in inline


# The SEC-002 issue-title GITHUB_ENV cases live in
# tests/test_github_env_issue_title_newline.py and are collected here, since
# CI already runs this file and ci.yml was outside that issue's file grant.
# A name clash would hide a test, so it fails loudly.
def _collect_github_env_issue_title_newline_cases() -> None:
	spec = importlib.util.spec_from_file_location(
		"github_env_issue_title_newline_cases",
		Path(__file__).resolve().parent / "test_github_env_issue_title_newline.py",
	)
	cases = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(cases)
	collected = 0
	for case_name in dir(cases):
		if case_name.startswith("test_") and callable(getattr(cases, case_name)):
			assert case_name not in globals(), case_name
			globals()[case_name] = getattr(cases, case_name)
			collected += 1
	# A renamed or emptied cases module must fail loudly, not collect nothing.
	assert collected >= 4, f"only {collected} issue-title GITHUB_ENV cases collected"


_collect_github_env_issue_title_newline_cases()
