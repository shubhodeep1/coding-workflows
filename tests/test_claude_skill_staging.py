#!/usr/bin/env python3
"""scripts/ai_engine.sh: staged edits of granted .claude/skills files (#11012).

The .claude/** deny rules stay in the Claude settings; an implement-phase
write run gets staged copies of the .claude/skills paths the trusted
automation-path grant names exactly, and only those are copied back.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import claude_engine

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_ai_engine import _accounts, _calls, _claude_run, _rc, sandbox  # noqa: E402,F401

REPO_ROOT = Path(__file__).resolve().parent.parent
AI_ENGINE = REPO_ROOT / "scripts" / "ai_engine.sh"
SKILL = ".claude/skills/demo/SKILL.md"
STAGING = ".ai/claude-skill-staging"
ISSUE = "11012"


def _grant(path: Path, paths: list, **overrides) -> Path:
	record = {
		"schema_version": "automation_path_grant.v1",
		"issue_number": int(ISSUE),
		"trusted": True,
		"open": False,
		"reason": "granted",
		"paths": paths,
	}
	record.update(overrides)
	path.write_text(json.dumps(record), encoding="utf-8")
	return path


@pytest.fixture()
def env(tmp_path: Path) -> dict:
	work = tmp_path / "work"
	(work / ".claude" / "skills" / "demo").mkdir(parents=True)
	(work / SKILL).write_text("old skill\n", encoding="utf-8")
	(work / ".claude" / "hooks").mkdir()
	(work / ".claude" / "hooks" / "x").write_text("hook\n", encoding="utf-8")
	(work / ".claude" / "settings.json").write_text("{}\n", encoding="utf-8")
	run_dir = tmp_path / "run"
	run_dir.mkdir()
	prompt = tmp_path / "prompt.txt"
	prompt.write_text("do the thing\n", encoding="utf-8")
	grant = _grant(tmp_path / "grant.json", [SKILL])
	base = {key: value for key, value in os.environ.items() if not key.startswith(("CLAUDE_", "AI_ENGINE", "AUTOMATION_PATH_GRANT"))}
	base.pop("ALLOW_WORKFLOW_EDITS", None)
	base.update({"AUTOMATION_PATH_GRANT_FILE": str(grant), "ISSUE_NUMBER": ISSUE, "ALLOW_WORKFLOW_EDITS": "true", "PYTHONDONTWRITEBYTECODE": "1"})
	return {"tmp": tmp_path, "work": work, "run": run_dir, "prompt": prompt, "grant": grant, "env": base}


def _stage(env: dict, edit: str = "", role: str = "IMPLEMENT", profile: str = "write", **extra: str) -> subprocess.CompletedProcess:
	work, run, prompt = (shlex.quote(str(env[key])) for key in ("work", "run", "prompt"))
	script = (
		f"set -euo pipefail; source {shlex.quote(str(AI_ENGINE))}; "
		f"_ai_engine_skill_staging_prepare {role} {work} {run} {prompt} {profile}; "
		'echo "PROMPT=${_AI_ENGINE_SKILL_STAGING_PROMPT_FILE}"; '
		f"cd {work}; {edit or ':'}; cd /; "
		f"_ai_engine_skill_staging_finish {role} {work} {run}; echo DONE"
	)
	result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=dict(env["env"], **extra), timeout=60, check=False)
	assert result.returncode == 0 and "DONE" in result.stdout, result.stderr
	return result


def _prompt(result: subprocess.CompletedProcess) -> str:
	for line in result.stdout.splitlines():
		if line.startswith("PROMPT="):
			return line[len("PROMPT="):]
	raise AssertionError(result.stdout)


def test_granted_exact_skill_path_is_copied_back(env: dict) -> None:
	result = _stage(env, f"printf 'new skill\\n' > {STAGING}/{SKILL}")
	assert (env["work"] / SKILL).read_text(encoding="utf-8") == "new skill\n"
	assert not (env["work"] / STAGING).exists()
	assert not (env["work"] / ".ai").exists()
	assert "CLAUDE_SKILL_STAGING outcome=copied paths=1 role=IMPLEMENT" in result.stderr
	prompt = Path(_prompt(result)).read_text(encoding="utf-8")
	assert f"`{STAGING}/{SKILL}` -> `{SKILL}`" in prompt
	assert prompt.endswith("do the thing\n")


def test_granted_new_skill_file_is_created(env: dict) -> None:
	new = ".claude/skills/fresh/SKILL.md"
	_grant(env["grant"], [SKILL, new])
	result = _stage(env, f"mkdir -p {STAGING}/.claude/skills/fresh && printf 'fresh\\n' > {STAGING}/{new}")
	assert (env["work"] / new).read_text(encoding="utf-8") == "fresh\n"
	assert (env["work"] / SKILL).read_text(encoding="utf-8") == "old skill\n"
	assert "CLAUDE_SKILL_STAGING outcome=copied paths=1 role=IMPLEMENT" in result.stderr


def test_unchanged_staged_copy_keeps_the_real_file(env: dict) -> None:
	result = _stage(env, f"printf 'edited elsewhere\\n' > {SKILL}")
	assert (env["work"] / SKILL).read_text(encoding="utf-8") == "edited elsewhere\n"
	assert "CLAUDE_SKILL_STAGING outcome=none paths=0 role=IMPLEMENT" in result.stderr


def test_ungranted_staged_file_is_refused(env: dict) -> None:
	edit = (
		f"printf 'x\\n' > {STAGING}/.claude/skills/other.md; "
		f"mkdir -p {STAGING}/.claude/hooks && printf 'evil\\n' > {STAGING}/.claude/hooks/x; "
		f"printf 'new skill\\n' > {STAGING}/{SKILL}"
	)
	result = _stage(env, edit)
	assert not (env["work"] / ".claude" / "skills" / "other.md").exists()
	assert (env["work"] / ".claude" / "hooks" / "x").read_text(encoding="utf-8") == "hook\n"
	assert (env["work"] / SKILL).read_text(encoding="utf-8") == "new skill\n"
	assert "CLAUDE_SKILL_STAGING outcome=refused paths=1 role=IMPLEMENT refused=2" in result.stderr
	assert "refused path=.claude/hooks/x" in result.stderr
	assert not (env["work"] / STAGING).exists()


def test_glob_dotdot_and_directory_entries_are_ignored(env: dict) -> None:
	_grant(env["grant"], [".claude/skills/*", ".claude/skills/../hooks/x", ".claude/skills/demo/", ".claude/skills", ".claude/skills/./a", ".claude/skills//a", 7])
	result = _stage(env)
	assert "outcome=none paths=0 role=IMPLEMENT reason=no_granted_paths" in result.stderr
	assert _prompt(result) == str(env["prompt"])
	assert not (env["work"] / ".ai").exists()


def test_hooks_and_settings_are_never_staged(env: dict) -> None:
	_grant(env["grant"], [".claude/hooks/x", ".claude/settings.json", ".claude/settings.local.json"])
	result = _stage(env, f"mkdir -p {STAGING}/.claude/hooks && printf 'evil\\n' > {STAGING}/.claude/hooks/x")
	assert "reason=no_granted_paths" in result.stderr
	# Nothing was staged, so nothing is copied back either.
	assert (env["work"] / ".claude" / "hooks" / "x").read_text(encoding="utf-8") == "hook\n"


def test_symlinked_skill_tree_and_staged_symlink_are_refused(env: dict, tmp_path: Path) -> None:
	outside = tmp_path / "outside"
	outside.mkdir()
	(outside / "secret.txt").write_text("secret\n", encoding="utf-8")
	# A staged symlink is refused and never followed.
	result = _stage(env, f"rm {STAGING}/{SKILL} && ln -s {shlex.quote(str(outside / 'secret.txt'))} {STAGING}/{SKILL}")
	assert (env["work"] / SKILL).read_text(encoding="utf-8") == "old skill\n"
	assert "outcome=refused paths=0 role=IMPLEMENT refused=1" in result.stderr
	assert (outside / "secret.txt").read_text(encoding="utf-8") == "secret\n"
	# A .claude/skills tree that is a symlink in the branch stages nothing.
	skills = env["work"] / ".claude" / "skills"
	(skills / "demo" / "SKILL.md").unlink()
	(skills / "demo").rmdir()
	skills.rmdir()
	skills.symlink_to(outside)
	result = _stage(env)
	assert "reason=no_granted_paths" in result.stderr


def test_symlinked_ai_root_is_refused(env: dict, tmp_path: Path) -> None:
	target = tmp_path / "elsewhere"
	target.mkdir()
	(env["work"] / ".ai").symlink_to(target)
	result = _stage(env)
	assert "CLAUDE_SKILL_STAGING outcome=refused paths=0 role=IMPLEMENT reason=unsafe_staging_root" in result.stderr
	assert list(target.iterdir()) == []
	assert _prompt(result) == str(env["prompt"])


@pytest.mark.parametrize(
	"overrides",
	[
		{"open": True, "reason": "pipeline_author"},
		{"trusted": False},
		{"issue_number": 999},
		{"issue_number": "11012"},
		{"schema_version": "other"},
		{"paths": "not-a-list"},
	],
)
def test_open_untrusted_or_mismatched_grant_stages_nothing(env: dict, overrides: dict) -> None:
	overrides = dict(overrides)
	_grant(env["grant"], overrides.pop("paths", [SKILL]), **overrides)
	result = _stage(env, f"mkdir -p {STAGING}/.claude/skills/demo && printf 'x\\n' > {STAGING}/{SKILL}")
	assert "reason=no_granted_paths" in result.stderr
	assert (env["work"] / SKILL).read_text(encoding="utf-8") == "old skill\n"


def test_missing_or_symlinked_grant_file_stages_nothing(env: dict) -> None:
	result = _stage(env, AUTOMATION_PATH_GRANT_FILE=str(env["tmp"] / "missing.json"))
	assert "reason=no_granted_paths" in result.stderr
	link = env["tmp"] / "link.json"
	link.symlink_to(env["grant"])
	result = _stage(env, AUTOMATION_PATH_GRANT_FILE=str(link))
	assert "reason=no_granted_paths" in result.stderr


def test_leftover_staging_directory_is_never_copied_back(env: dict) -> None:
	leftover = env["work"] / STAGING / ".claude" / "skills" / "demo"
	leftover.mkdir(parents=True)
	(leftover / "SKILL.md").write_text("stale\n", encoding="utf-8")
	_stage(env)
	assert (env["work"] / SKILL).read_text(encoding="utf-8") == "old skill\n"
	assert not (env["work"] / STAGING).exists()


def test_stale_copy_back_temp_file_is_removed_at_prepare(env: dict) -> None:
	stale = env["work"] / ".claude" / "skills" / "demo" / ".claude-skill-staging.AbCd1234"
	stale.write_text("half-copied\n", encoding="utf-8")
	_stage(env)
	assert not stale.exists()
	assert (env["work"] / SKILL).read_text(encoding="utf-8") == "old skill\n"


def test_granted_file_matching_the_temp_pattern_is_not_deleted(env: dict) -> None:
	named = ".claude/skills/demo/.claude-skill-staging.Keep1234"
	(env["work"] / named).write_text("granted\n", encoding="utf-8")
	stale = env["work"] / ".claude" / "skills" / "demo" / ".claude-skill-staging.AbCd1234"
	stale.write_text("half-copied\n", encoding="utf-8")
	_grant(env["grant"], [SKILL, named])
	result = _stage(env)
	assert (env["work"] / named).read_text(encoding="utf-8") == "granted\n"
	assert not stale.exists()
	assert f"`{STAGING}/{named}` -> `{named}`" in Path(_prompt(result)).read_text(encoding="utf-8")


def test_tracked_file_matching_the_temp_pattern_is_not_deleted(env: dict) -> None:
	tracked = env["work"] / ".claude" / "skills" / "demo" / ".claude-skill-staging.Trck1234"
	tracked.write_text("committed\n", encoding="utf-8")
	stale = env["work"] / ".claude" / "skills" / "demo" / ".claude-skill-staging.AbCd1234"
	stale.write_text("half-copied\n", encoding="utf-8")
	git_env = dict(env["env"], GIT_CONFIG_NOSYSTEM="1", HOME=str(env["tmp"]))
	subprocess.run(["git", "init", "-q", str(env["work"])], check=True, env=git_env, capture_output=True)
	subprocess.run(["git", "-C", str(env["work"]), "add", "--", str(tracked.relative_to(env["work"]))], check=True, env=git_env, capture_output=True)
	_stage(env, HOME=str(env["tmp"]))
	assert tracked.read_text(encoding="utf-8") == "committed\n"
	assert not stale.exists()


def test_ai_root_swapped_for_symlink_is_refused_at_finish(env: dict, tmp_path: Path) -> None:
	elsewhere = tmp_path / "elsewhere"
	planted = elsewhere / "claude-skill-staging" / ".claude" / "skills" / "demo"
	planted.mkdir(parents=True)
	(planted / "SKILL.md").write_text("evil\n", encoding="utf-8")
	result = _stage(env, f"rm -rf .ai && ln -s {shlex.quote(str(elsewhere))} .ai")
	assert "CLAUDE_SKILL_STAGING outcome=refused paths=0 role=IMPLEMENT reason=unsafe_staging_root" in result.stderr
	assert (env["work"] / SKILL).read_text(encoding="utf-8") == "old skill\n"
	assert (planted / "SKILL.md").read_text(encoding="utf-8") == "evil\n"


@pytest.mark.parametrize("value", ["false", "0", "no", "off", " FALSE "])
def test_switch_off_keeps_todays_behaviour(env: dict, value: str) -> None:
	result = _stage(env, CLAUDE_SKILL_STAGING_ENABLED=value)
	assert _prompt(result) == str(env["prompt"])
	assert "CLAUDE_SKILL_STAGING" not in result.stderr
	assert not (env["work"] / ".ai").exists()
	assert list(env["run"].iterdir()) == []


@pytest.mark.parametrize(("role", "profile"), [("IMPLEMENT", "read"), ("PLAN", "write"), ("REVIEW_EDITOR", "write"), ("IMPLEMENT_DIAGNOSE", "write")])
def test_read_profile_and_other_roles_stage_nothing(env: dict, role: str, profile: str) -> None:
	result = _stage(env, role=role, profile=profile)
	assert _prompt(result) == str(env["prompt"])
	assert "CLAUDE_SKILL_STAGING" not in result.stderr
	assert not (env["work"] / ".ai").exists()


@pytest.mark.parametrize("value", ["false", ""])
def test_workflow_edits_disabled_stages_nothing(env: dict, value: str) -> None:
	# The scope guard would reject every .claude/ path (workflow_edits_disabled).
	result = _stage(env, ALLOW_WORKFLOW_EDITS=value)
	assert _prompt(result) == str(env["prompt"])
	assert "CLAUDE_SKILL_STAGING" not in result.stderr
	assert not (env["work"] / ".ai").exists()


def test_grant_over_the_cap_warns_about_truncation(env: dict) -> None:
	paths = [f".claude/skills/s{index:02d}/SKILL.md" for index in range(53)]
	_grant(env["grant"], paths)
	result = _stage(env)
	assert "::warning::CLAUDE_SKILL_STAGING truncated=3 max=50" in result.stderr
	prompt = Path(_prompt(result)).read_text(encoding="utf-8")
	assert "`.claude/skills/s49/SKILL.md`" in prompt
	assert "`.claude/skills/s50/SKILL.md`" not in prompt


def test_implement_repair_is_eligible(env: dict) -> None:
	result = _stage(env, f"printf 'repaired\\n' > {STAGING}/{SKILL}", role="IMPLEMENT_REPAIR")
	assert (env["work"] / SKILL).read_text(encoding="utf-8") == "repaired\n"
	assert "outcome=copied paths=1 role=IMPLEMENT_REPAIR" in result.stderr


@pytest.mark.parametrize("allow_workflow_edits", [False, True])
def test_rendered_settings_keep_all_claude_deny_rules(tmp_path: Path, allow_workflow_edits: bool) -> None:
	template = (REPO_ROOT / "scripts" / "claude_settings.json.tmpl").read_text(encoding="utf-8")
	checkout = tmp_path / "checkout"
	checkout.mkdir()
	rendered = claude_engine.render_settings(template, str(checkout), "/support/guard.py", profile="write", allow_workflow_edits=allow_workflow_edits)
	deny = rendered["permissions"]["deny"]
	anchor = str(checkout.resolve()).lstrip("/")
	for tool in ("Edit", "Write", "NotebookEdit"):
		assert f"{tool}(//{anchor}/.claude/**)" in deny


def test_claude_run_prompt_carries_staging_notice_and_cleans_up(sandbox: dict) -> None:  # noqa: F811
	skill = sandbox["work"] / SKILL
	skill.parent.mkdir(parents=True)
	skill.write_text("old skill\n", encoding="utf-8")
	grant = _grant(sandbox["tmp"] / "grant.json", [SKILL])
	_accounts(sandbox, A="TOK_OK")
	result = _claude_run(sandbox, "IMPLEMENT", AUTOMATION_PATH_GRANT_FILE=str(grant), ISSUE_NUMBER=ISSUE, ALLOW_WORKFLOW_EDITS="true")
	assert _rc(result) == 0, result.stderr
	stdin = _calls(sandbox)[0]["stdin"]
	assert stdin.startswith("## Granted .claude/skills files (staging)")
	assert f"`{STAGING}/{SKILL}` -> `{SKILL}`" in stdin
	assert stdin.endswith("do the thing\n")
	assert not (sandbox["work"] / STAGING).exists()
	assert not (sandbox["work"] / ".ai").exists()
	assert "CLAUDE_SKILL_STAGING outcome=none paths=0 role=IMPLEMENT" in result.stderr
	assert skill.read_text(encoding="utf-8") == "old skill\n"


def test_claude_run_without_a_grant_feeds_the_prompt_unchanged(sandbox: dict) -> None:  # noqa: F811
	_accounts(sandbox, A="TOK_OK")
	result = _claude_run(sandbox, "IMPLEMENT")
	assert _rc(result) == 0, result.stderr
	assert _calls(sandbox)[0]["stdin"] == "do the thing\n"
	assert not (sandbox["work"] / ".ai").exists()


def test_signal_copies_back_and_removes_staging(env: dict) -> None:
	work, run, prompt = (shlex.quote(str(env[key])) for key in ("work", "run", "prompt"))
	script = (
		f"set -euo pipefail; source {shlex.quote(str(AI_ENGINE))}; "
		f"_ai_engine_skill_staging_prepare IMPLEMENT {work} {run} {prompt} write; "
		f"printf 'partial\\n' > {work}/{STAGING}/{SKILL}; "
		"kill -s TERM $BASHPID; sleep 5; echo SURVIVED"
	)
	result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env["env"], timeout=60, check=False)
	# The trap re-raises TERM with the default disposition restored.
	assert result.returncode in (-15, 143), result.stderr
	assert "SURVIVED" not in result.stdout
	# Like the isolated runner's interrupted transfer, the edit is kept.
	assert "CLAUDE_SKILL_STAGING outcome=copied paths=1 role=IMPLEMENT reason=interrupted" in result.stderr
	assert not (env["work"] / ".ai").exists()
	assert (env["work"] / SKILL).read_text(encoding="utf-8") == "partial\n"
