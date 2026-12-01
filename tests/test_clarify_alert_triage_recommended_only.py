#!/usr/bin/env python3
"""Clarify questions on `ai:alert-triage` issues take the RECOMMENDED-only path.

Phase 4 of docs/plans/alert-triage-auto-heal-plan.md (decision Q10, issue
#10285): an issue labelled `ai:alert-triage` is answered by clarify.yml's
"Standalone auto-decide" step with each question's RECOMMENDED option, is not
handed to the clarify-respond worker, and never pages the operator (neither
the "Clarification required" alert nor the poster's loop-guard WARNING). Every
other issue keeps today's behaviour; a human /reclarify still pages.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

try:
	import yaml
except ImportError:  # pragma: no cover - CI installs PyYAML; offline fallback below
	yaml = None

ROOT = Path(__file__).resolve().parent.parent
CLARIFY = ROOT / ".github" / "workflows" / "clarify.yml"
RESPOND = ROOT / ".github" / "workflows" / "orchestrate_clarify_respond.yml"
AUTO_DECISIONS = ROOT / "scripts" / "auto_decisions.py"
WORKFLOW_SIZE_GUARD = 480_000
LABEL_CHECK = 'index("ai:alert-triage") != null'
ISSUE = "10285"

QUESTIONS = """<!-- ai:clarification-questions -->
Clarification required

**Q1: Which callers should the fix cover?**

Choices:
- **A** — Only the SUMMARISER call
- **B** — Every read-profile role (RECOMMENDED)

**Q2: Which identity attests a verdict?**

Choices:
- **A** — A dedicated bot identity (RECOMMENDED)
- **B** — Disable verdict-triggered auto-merge

Reply with:
/answer
"""

UNDECIDED_QUESTIONS = """<!-- ai:clarification-questions -->
Clarification required

**Q1: Which callers should the fix cover?**

Choices:
- **A** — Only the SUMMARISER call
- **B** — Every read-profile role

Reply with:
/answer
"""


def _fallback_steps(text: str) -> list[dict]:
	"""Minimal reader for the first job's steps when PyYAML is absent.

	Mirrors tests/test_clarify_sandbox_base_image_preseed.py: understands only
	the shapes this test reads (each step's `name:` and its `run: |` literal
	block) at the workflows' standard indentation.
	"""
	lines = text.splitlines()
	i = lines.index("jobs:") + 1
	while i < len(lines) and not re.match(r"^  [A-Za-z0-9_-]+:\s*$", lines[i]):
		i += 1
	i += 1
	steps: list[dict] = []
	step: dict | None = None
	while i < len(lines):
		line = lines[i]
		if re.match(r"^  [A-Za-z0-9_-]+:\s*$", line):
			break
		m = re.match(r"^      - ([A-Za-z][A-Za-z0-9_-]*):\s?(.*)$", line)
		if m:
			step = {}
			steps.append(step)
		else:
			m = re.match(r"^        ([A-Za-z][A-Za-z0-9_-]*):\s?(.*)$", line)
		if step is not None and m:
			key, value = m.group(1), m.group(2)
			if value == "|":
				block = []
				i += 1
				while i < len(lines) and (lines[i].startswith(" " * 10) or not lines[i].strip()):
					block.append(lines[i][10:])
					i += 1
				while block and not block[-1].strip():
					block.pop()
				step[key] = "\n".join(block) + "\n"
				continue
			step[key] = value
		i += 1
	return steps


def _steps(path: Path) -> dict[str, dict]:
	text = path.read_text(encoding="utf-8")
	if yaml is None:
		steps = _fallback_steps(text)
	else:
		workflow = yaml.safe_load(text)
		steps = next(iter(workflow["jobs"].values()))["steps"]
	return {step.get("name", ""): step for step in steps}


def _substitute(script: str, extra: dict[str, str] | None = None) -> str:
	table = {
		"${{ github.repository }}": "owner/repo",
		"${{ github.server_url }}": "https://github.com",
		"${{ github.run_id }}": "1",
	}
	table.update(extra or {})
	for expression, value in table.items():
		script = script.replace(expression, value)
	assert "${{" not in script, script
	return script


def _stub_gh(bin_dir: Path, log: Path, responses: dict[str, str] | None = None) -> None:
	"""A `gh` that logs its arguments and answers `gh api <path>` from `responses`."""
	bin_dir.mkdir(parents=True, exist_ok=True)
	table = bin_dir / "responses.json"
	table.write_text(json.dumps(responses or {}), encoding="utf-8")
	gh = bin_dir / "gh"
	gh.write_text(
		"#!/usr/bin/env python3\n"
		"import json, sys\n"
		f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
		f"table = json.load(open({str(table)!r}))\n"
		"path = next((a for a in sys.argv[2:] if not a.startswith('-') and '=' not in a), '')\n"
		"print(table.get(path, '{}'))\n",
		encoding="utf-8",
	)
	gh.chmod(gh.stat().st_mode | stat.S_IXUSR)


def _outputs(path: Path) -> dict[str, str]:
	if not path.exists():
		return {}
	return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if "=" in line)


def _meta_file(tmp_path: Path, labels: list[str] | None) -> str:
	"""Write the issue payload clarify.yml keeps in ISSUE_META_FILE; '' when absent."""
	if labels is None:
		return ""
	meta = tmp_path / "issue_meta.json"
	meta.write_text(json.dumps({"number": int(ISSUE), "title": "t", "labels": [{"name": name} for name in labels]}), encoding="utf-8")
	return str(meta)


# --- clarify.yml: Standalone auto-decide -----------------------------------


def _run_auto_decide(tmp_path: Path, labels: list[str] | None, questions: str = QUESTIONS, auto: str = "true", respond: str = "true") -> tuple[dict[str, str], str, list[str]]:
	support = tmp_path / "support"
	support.mkdir()
	shutil.copy(AUTO_DECISIONS, support / "auto_decisions.py")
	poster_log = tmp_path / "poster.log"
	poster = support / "orchestrate_parse_and_post_answer.sh"
	poster.write_text(
		"#!/usr/bin/env bash\n"
		f'printf "%s\\n" "${{ALERT_MSG_LEVEL:-unset}}" >> "{poster_log}"\n'
		'echo "Posted auto-answer on issue #${ISSUE_NUMBER}"\n',
		encoding="utf-8",
	)
	runtime = tmp_path / "runtime"
	runtime.mkdir()
	questions_file = tmp_path / "questions.txt"
	questions_file.write_text(questions, encoding="utf-8")
	comments_file = tmp_path / "comments.json"
	comments_file.write_text("[]", encoding="utf-8")
	_stub_gh(tmp_path / "bin", tmp_path / "gh.log")
	output = tmp_path / "output"
	output.touch()
	env = {
		"PATH": f"{tmp_path / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
		"PYTHONDONTWRITEBYTECODE": "1",
		"GITHUB_OUTPUT": str(output),
		"GITHUB_WORKSPACE": str(tmp_path),
		"ISSUE_NUMBER": ISSUE,
		"ISSUE_TITLE": "[alert-triage] finding",
		"RUNTIME_DIR": str(runtime),
		"QUESTIONS_FILE": str(questions_file),
		"ISSUE_ALL_COMMENTS_FILE": str(comments_file),
		"SUPPORT_SCRIPTS_DIR": str(support),
		"ISSUE_META_FILE": _meta_file(tmp_path, labels),
		"STANDALONE_AUTO_DECIDE_ENABLED": auto,
		"STANDALONE_CLARIFY_RESPOND_ENABLED": respond,
		"ALERT_MSG_LEVEL": "WARNING",
		"AUTO_DECIDE_CLARIFICATION_COMMENT_ID": "123",
	}
	script = _substitute(_steps(CLARIFY)["Standalone auto-decide"]["run"])
	result = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	poster_calls = poster_log.read_text(encoding="utf-8").splitlines() if poster_log.exists() else []
	return _outputs(output), result.stdout, poster_calls


def test_labelled_issue_takes_the_recommended_path_with_telegram_silenced(tmp_path: Path) -> None:
	outputs, stdout, poster_calls = _run_auto_decide(tmp_path, ["ai:alert-triage", "bug"])
	assert f"STANDALONE_AUTO_DECIDE issue={ISSUE} outcome=recommended_only reason=alert_triage_recommended_only" in stdout
	assert "reason=delegated_to_clarify_respond" not in stdout
	assert outputs.get("answered") == "true"
	assert "delegated" not in outputs
	# The poster ran once, with every Telegram send (loop-guard WARNING) blocked.
	assert poster_calls == ["SILENT"]
	assert f"STANDALONE_AUTO_DECIDE issue={ISSUE} outcome=answered decisions=2" in stdout


def test_labelled_issue_without_a_recommended_option_posts_and_sends_nothing(tmp_path: Path) -> None:
	outputs, stdout, poster_calls = _run_auto_decide(tmp_path, ["ai:alert-triage"], questions=UNDECIDED_QUESTIONS)
	assert "reason=alert_triage_recommended_only" in stdout
	assert "reason=undecided_questions" in stdout
	assert "answered" not in outputs and "delegated" not in outputs
	assert poster_calls == []
	sent = _run_tg(tmp_path / "tg", ["ai:alert-triage"], answered="false", delegated="false")
	assert "CRITICAL" not in sent
	assert f"AI_PHASE_GATE_V1 phase=clarify gate=tg_alert reason=alert_triage_recommended_only outcome=skip issue={ISSUE}" in sent


@pytest.mark.parametrize(
	"case, labels",
	[
		("unlabelled", ["bug"]),
		("look-alike label", ["ai:alert-triage-x"]),
		("no labels", []),
		("issue metadata missing", None),
	],
)
def test_unlabelled_issue_still_delegates_and_pages(tmp_path: Path, case: str, labels: list[str] | None) -> None:
	outputs, stdout, poster_calls = _run_auto_decide(tmp_path, labels)
	assert f"STANDALONE_AUTO_DECIDE issue={ISSUE} outcome=skip reason=delegated_to_clarify_respond" in stdout, case
	assert "alert_triage_recommended_only" not in stdout, case
	assert outputs.get("delegated") == "true", case
	assert poster_calls == [], case
	sent = _run_tg(tmp_path / "tg", labels, answered="false", delegated="false")
	assert f"CRITICAL|Clarification required for #{ISSUE}: title" in sent, case


def test_unlabelled_issue_keeps_the_poster_alert_level_when_delegation_is_off(tmp_path: Path) -> None:
	outputs, stdout, poster_calls = _run_auto_decide(tmp_path, ["bug"], respond="false")
	assert "alert_triage_recommended_only" not in stdout
	assert outputs.get("answered") == "true"
	assert poster_calls == ["WARNING"]


def test_kill_switch_still_wins_for_labelled_issues(tmp_path: Path) -> None:
	outputs, stdout, poster_calls = _run_auto_decide(tmp_path, ["ai:alert-triage"], auto="false")
	assert f"STANDALONE_AUTO_DECIDE issue={ISSUE} outcome=skip reason=disabled" in stdout
	assert "alert_triage_recommended_only" not in stdout
	assert outputs == {}
	assert poster_calls == []
	sent = _run_tg(tmp_path / "tg", ["ai:alert-triage"], answered="false", delegated="false")
	assert "CRITICAL" not in sent
	assert "reason=alert_triage_recommended_only outcome=skip" in sent


# --- clarify.yml: Telegram clarification notification ----------------------


def _run_tg(tmp_path: Path, labels: list[str] | None, answered: str, delegated: str, forced: str = "false") -> str:
	"""Run the Telegram clarification step with a stub sender; return what it sent plus stdout."""
	tmp_path.mkdir(parents=True, exist_ok=True)
	script = _substitute(
		_steps(CLARIFY)["Telegram clarification notification"]["run"],
		{
			"${{ steps.clarify_route.outputs.is_orchestrator_managed }}": "false",
			"${{ steps.clarify_route.outputs.is_forced_reclarify }}": forced,
		},
	)
	sent = tmp_path / "sent.txt"
	(tmp_path / "scripts").mkdir(exist_ok=True)
	(tmp_path / "scripts" / "tg_helpers.sh").write_text(
		f'tg_send_phase_tracked() {{ printf "%s|%s\\n" "$4" "$3" >> "{sent}"; }}\n', encoding="utf-8"
	)
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"ISSUE_NUMBER": ISSUE,
		"ISSUE_TITLE": "title",
		"ISSUE_URL": f"https://github.com/owner/repo/issues/{ISSUE}",
		"CLARIFY_AUTO_DECIDE_ANSWERED": answered,
		"CLARIFY_AUTO_DECIDE_DELEGATED": delegated,
	}
	meta = _meta_file(tmp_path, labels)
	if meta:
		env["ISSUE_META_FILE"] = meta
	result = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	return (sent.read_text(encoding="utf-8") if sent.exists() else "") + result.stdout


def test_forced_reclarify_on_a_labelled_issue_still_pages(tmp_path: Path) -> None:
	sent = _run_tg(tmp_path, ["ai:alert-triage"], answered="false", delegated="false", forced="true")
	assert f"CRITICAL|Clarification required for #{ISSUE}: title" in sent
	assert "alert_triage_recommended_only" not in sent


def test_existing_skips_come_before_the_label_skip(tmp_path: Path) -> None:
	answered = _run_tg(tmp_path / "a", ["ai:alert-triage"], answered="true", delegated="false")
	assert "reason=auto_answered outcome=skip" in answered and "CRITICAL" not in answered
	delegated = _run_tg(tmp_path / "d", ["ai:alert-triage"], answered="false", delegated="true")
	assert "reason=delegated_to_clarify_respond outcome=skip" in delegated and "CRITICAL" not in delegated


# --- orchestrate_clarify_respond.yml: standalone gate ----------------------


def _run_gate(tmp_path: Path, labels: list[str], body: str = "Fix it.") -> tuple[dict[str, str], str, list[list[str]]]:
	payload = {"number": int(ISSUE), "title": "[alert-triage] finding", "body": body, "state": "open", "labels": [{"name": name} for name in labels]}
	gh_log = tmp_path / "gh.log"
	_stub_gh(tmp_path / "bin", gh_log, {f"repos/owner/repo/issues/{ISSUE}": json.dumps(payload)})
	for name in ("output", "env"):
		(tmp_path / name).touch()
	env = {
		"PATH": f"{tmp_path / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
		"PYTHONDONTWRITEBYTECODE": "1",
		"GITHUB_OUTPUT": str(tmp_path / "output"),
		"GITHUB_ENV": str(tmp_path / "env"),
		"RUNNER_TEMP": str(tmp_path),
		"GITHUB_RUN_ID": "1",
		"GITHUB_RUN_ATTEMPT": "1",
		"ISSUE_NUMBER": ISSUE,
		"CLARIFY_RESPOND_COMMENT_BODY": QUESTIONS,
		"STANDALONE_AUTO_DECIDE_ENABLED": "true",
		"STANDALONE_CLARIFY_RESPOND_ENABLED": "true",
	}
	script = _substitute(_steps(RESPOND)["Check orchestrator metadata"]["run"])
	result = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	calls = [json.loads(line) for line in gh_log.read_text(encoding="utf-8").splitlines()]
	return _outputs(tmp_path / "output"), result.stdout, calls


def test_gate_skips_labelled_standalone_issues_without_extra_api_calls(tmp_path: Path) -> None:
	outputs, stdout, calls = _run_gate(tmp_path, ["ai:alert-triage"])
	assert outputs["mode"] == "skip"
	assert outputs["respond"] == "false"
	assert outputs["is_orchestrator"] == "false"
	assert f"AI_PHASE_GATE_V1 phase=orchestrate_clarify_respond gate=standalone reason=alert_triage_recommended_only outcome=skip issue={ISSUE}" in stdout
	# Only the issue read the gate already made; the label check adds none.
	assert calls == [["api", f"repos/owner/repo/issues/{ISSUE}"]]


@pytest.mark.parametrize("labels", [["bug"], ["ai:alert-triage-x"], []])
def test_gate_still_runs_unlabelled_standalone_issues(tmp_path: Path, labels: list[str]) -> None:
	outputs, stdout, _ = _run_gate(tmp_path, labels)
	assert outputs["mode"] == "standalone"
	assert outputs["respond"] == "true"
	assert "alert_triage_recommended_only" not in stdout


def test_gate_keeps_orchestrator_mode_for_labelled_managed_issues(tmp_path: Path) -> None:
	outputs, stdout, _ = _run_gate(tmp_path, ["ai:alert-triage"], body="Managed by: AI Orchestrator")
	assert outputs["mode"] == "orchestrator"
	assert outputs["respond"] == "true"
	assert "alert_triage_recommended_only" not in stdout


# --- Static contract --------------------------------------------------------


def test_label_checks_match_the_exact_name_and_reuse_fetched_data() -> None:
	clarify = _steps(CLARIFY)
	auto_run = clarify["Standalone auto-decide"]["run"]
	tg_run = clarify["Telegram clarification notification"]["run"]
	for run in (auto_run, tg_run):
		assert f"jq -e '[(.labels // [])[]?.name] | {LABEL_CHECK}' \"${{ISSUE_META_FILE}}\"" in run
		assert '[ -n "${ISSUE_META_FILE:-}" ]' in run
	# The label branch sits between the comment-id check and the delegation.
	assert auto_run.index("reason=no_question_comment_id") < auto_run.index("reason=alert_triage_recommended_only")
	assert auto_run.index("reason=alert_triage_recommended_only") < auto_run.index('elif [ "${STANDALONE_CLARIFY_RESPOND_ENABLED}" != "false" ]; then')
	assert 'ALERT_MSG_LEVEL="${AUTO_DECIDE_POSTER_ALERT_LEVEL}"' in auto_run
	assert tg_run.index("reason=delegated_to_clarify_respond") < tg_run.index("reason=alert_triage_recommended_only") < tg_run.index('MSG="Clarification required')
	gate_run = _steps(RESPOND)["Check orchestrator metadata"]["run"]
	assert f"printf '%s' \"${{ISSUE_PAYLOAD}}\" | jq -e '[(.labels // [])[]?.name] | {LABEL_CHECK}'" in gate_run
	assert 'STANDALONE_SKIP_REASON="alert_triage_recommended_only"' in gate_run


@pytest.mark.parametrize("path", [CLARIFY, RESPOND])
def test_workflow_stays_below_the_size_guard(path: Path) -> None:
	assert path.stat().st_size < WORKFLOW_SIZE_GUARD
