#!/usr/bin/env python3
"""Resolver stop record (issue #11754).

scripts/review_conflict_resolve.sh writes RESOLVER_STOP_KIND=no_progress |
exhausted to GITHUB_ENV from its EXIT trap on a failed normal-PR run, and
scripts/review_autofix_step_failure_comment.sh turns it into the head-bound
`ai:resolver-stop:v1` marker the review-blocked judge reads. Integration-sync
and --test-repair runs write nothing, and the failure marker stays last.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
RESOLVE_SCRIPT = REPO_ROOT / "scripts" / "review_conflict_resolve.sh"
FAILURE_COMMENT = REPO_ROOT / "scripts" / "review_autofix_step_failure_comment.sh"
HEAD = "ab" * 20
FAILURE_MARKER = "<!-- review-autofix-failure:v1 pr=12 head=" + HEAD + " reason=resolver -->"


def _src() -> str:
	return RESOLVE_SCRIPT.read_text(encoding="utf-8")


def _function(name: str) -> str:
	match = re.search(rf"^{re.escape(name)}\(\) \{{\n.*?^\}}\n", _src(), re.M | re.S)
	assert match, f"function {name} not found"
	return match.group(0)


def _state_block() -> str:
	src = _src()
	start = src.index('RESOLVER_TERMINAL_EXIT_CLASS="other"\n')
	end = src.index('_resolver_terminal_attempt_open_ms=""\n', start) + len('_resolver_terminal_attempt_open_ms=""\n')
	return src[start:end]


def _run_trap(tmp_path: Path, body: str, env: dict | None = None) -> tuple[subprocess.CompletedProcess, str]:
	if shutil.which("bash") is None:
		pytest.skip("bash not available")
	program = "set -euo pipefail\n" + _state_block()
	program += "_resolver_terminal_emit_record() { :; }\n"
	program += _function("_resolver_stop_kind_persist") + _function("_resolver_exit_trap")
	program += "_dispatch_integration_judge_now() { echo DISPATCH; }\n"
	program += "trap _resolver_exit_trap EXIT\n" + body
	script = tmp_path / "run.sh"
	script.write_text(program, encoding="utf-8")
	github_env = tmp_path / "github_env"
	github_env.write_text("", encoding="utf-8")
	run_env = {k: v for k, v in os.environ.items() if k not in ("IS_INTEGRATION_SYNC", "RESOLVER_TEST_REPAIR_RESULT_FILE", "RESOLVER_STOP_KIND")}
	run_env["GITHUB_ENV"] = str(github_env)
	run_env.update(env or {})
	result = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=run_env)
	return result, github_env.read_text(encoding="utf-8")


@pytest.mark.parametrize(
	"body,expected",
	[
		('RESOLVER_TERMINAL_EXIT_CLASS="no_progress"\nRESOLVER_STOP_KIND="no_progress"\nexit 1\n', "no_progress"),
		# The every-head no-progress stop sets only the exit class: still no_progress.
		('RESOLVER_TERMINAL_EXIT_CLASS="no_progress"\nexit 1\n', "no_progress"),
		('RESOLVER_TERMINAL_EXIT_CLASS="markers"\nRESOLVER_STOP_KIND="exhausted"\nexit 1\n', "exhausted"),
	],
	ids=["no_progress", "no_progress_class_only", "exhausted"],
)
def test_exit_trap_writes_stop_kind(tmp_path: Path, body: str, expected: str) -> None:
	result, written = _run_trap(tmp_path, body)
	assert result.returncode == 1, result.stderr
	assert written == f"RESOLVER_STOP_KIND={expected}\n"
	# The trap still dispatches the judge and keeps the rc.
	assert "DISPATCH" in result.stdout


@pytest.mark.parametrize(
	"body,env",
	[
		('RESOLVER_STOP_KIND="no_progress"\nexit 1\n', {"IS_INTEGRATION_SYNC": "true"}),
		('RESOLVER_STOP_KIND="exhausted"\nexit 1\n', {"RESOLVER_TEST_REPAIR_RESULT_FILE": "/tmp/x"}),
		('RESOLVER_STOP_KIND="no_progress"\nexit 0\n', {}),
		('RESOLVER_TERMINAL_EXIT_CLASS="scope"\nexit 1\n', {}),
		('RESOLVER_STOP_KIND="bogus"\nexit 1\n', {}),
	],
	ids=["integration_sync", "test_repair", "success", "other_stop", "unknown_kind"],
)
def test_exit_trap_writes_nothing_otherwise(tmp_path: Path, body: str, env: dict) -> None:
	result, written = _run_trap(tmp_path, body, env)
	assert written == ""
	assert result.returncode == (0 if "exit 0" in body else 1)


def test_exit_trap_keeps_rc_when_github_env_is_unwritable(tmp_path: Path) -> None:
	result, _ = _run_trap(tmp_path, 'RESOLVER_STOP_KIND="no_progress"\nexit 3\n', {"GITHUB_ENV": str(tmp_path / "missing" / "env")})
	assert result.returncode == 3 and "DISPATCH" in result.stdout


def test_stop_kind_is_set_at_every_no_progress_and_exhaustion_site() -> None:
	src = _src()
	assert 'RESOLVER_STOP_KIND=""\n' in _state_block()
	no_progress = src.count('RESOLVER_TERMINAL_EXIT_CLASS="no_progress"\n')
	paired = len(re.findall(r'RESOLVER_TERMINAL_EXIT_CLASS="no_progress"\n\s+RESOLVER_STOP_KIND="no_progress"\n', src))
	assert no_progress == paired == 3
	exhausted = re.findall(r'echo "::error::Conflict resolver exhausted \$\{INTEGRATION_SYNC_RESOLVER_MAX_ATTEMPTS\} attempts[^\n]*\n\s+\[ "\$\{RESOLVER_STOP_KIND\}" = "no_progress" \] \|\| RESOLVER_STOP_KIND="exhausted"\n', src)
	assert len(exhausted) == src.count('echo "::error::Conflict resolver exhausted ${INTEGRATION_SYNC_RESOLVER_MAX_ATTEMPTS} attempts') == 4
	trap = _function("_resolver_exit_trap")
	assert trap.index("_resolver_terminal_emit_record") < trap.index("( _resolver_stop_kind_persist \"${_rc}\" ) 2>/dev/null || true") < trap.index("_dispatch_integration_judge_now")


# --- Failure comment marker --------------------------------------------------

def _failure_comment(tmp_path: Path, **env: str) -> str:
	if shutil.which("bash") is None:
		pytest.skip("bash not available")
	support = tmp_path / "support"
	support.mkdir()
	out = tmp_path / "post_args"
	(support / "gh_helpers.sh").write_text(
		f'gh_retry() {{ printf "%s\\n" "$@" > "{out}"; }}\n', encoding="utf-8")
	run_env = {k: v for k, v in os.environ.items() if not k.startswith(("AUTOFIX_", "RESOLVER_", "EDITOR_SUMMARY"))}
	run_env.update(SUPPORT_SCRIPTS_DIR=str(support), REVIEW_FAILURE_RUN_URL="https://example.invalid/run", REPOSITORY="o/r",
		PR_NUMBER="12", AUTOFIX_FAILURE_HEAD_SHA=HEAD, AUTOFIX_FAILURE_MARKER=FAILURE_MARKER, RUNTIME_DIR=str(tmp_path))
	run_env.update(env)
	result = subprocess.run(["bash", str(FAILURE_COMMENT)], capture_output=True, text=True, env=run_env)
	assert result.returncode == 0, result.stderr
	text = out.read_text(encoding="utf-8")
	return text[text.index("body=") + len("body="):]


@pytest.mark.parametrize("kind", ["no_progress", "exhausted"])
def test_failure_comment_adds_stop_marker_before_failure_marker(tmp_path: Path, kind: str) -> None:
	body = _failure_comment(tmp_path, RESOLVER_STOP_KIND=kind).rstrip("\n")
	marker = f"<!-- ai:resolver-stop:v1 pr=12 head={HEAD} kind={kind} -->"
	assert body.count(marker) == 1
	assert body.endswith(FAILURE_MARKER)
	assert body.index(marker) < body.index(FAILURE_MARKER)


@pytest.mark.parametrize(
	"env",
	[
		{"RESOLVER_STOP_KIND": ""},
		{"RESOLVER_STOP_KIND": "scope"},
		{"RESOLVER_STOP_KIND": "no_progress", "AUTOFIX_FAILURE_HEAD_SHA": "abc"},
		{"RESOLVER_STOP_KIND": "no_progress", "AUTOFIX_FAILURE_HEAD_SHA": HEAD.upper()},
		{"RESOLVER_STOP_KIND": "no_progress", "PR_NUMBER": "12x"},
		{"RESOLVER_STOP_KIND": "no_progress", "AUTOFIX_FAILURE_REASON": "semantic_conflict"},
		{"RESOLVER_STOP_KIND": "exhausted", "AUTOFIX_FAILURE_REASON": "provider_unavailable"},
		{"RESOLVER_STOP_KIND": "exhausted", "AUTOFIX_FAILURE_REASON": "claude_capacity"},
	],
	ids=["unset", "other_kind", "short_head", "upper_head", "bad_pr", "semantic_conflict", "provider", "capacity"],
)
def test_failure_comment_omits_stop_marker(tmp_path: Path, env: dict) -> None:
	body = _failure_comment(tmp_path, **env)
	assert "ai:resolver-stop:v1" not in body
	assert body.rstrip("\n").endswith(FAILURE_MARKER)


# --- Same-head stop after a hand-over -----------------------------------------

def _handed_over_gate() -> str:
	src = _src()
	start = src.index("# Issue #11754: same-head stop after a merge-conflict hand-over.")
	end = src.index('    exit 1\n  fi\nfi\n', start) + len('    exit 1\n  fi\nfi\n')
	return src[start:end]


def _run_gate(tmp_path: Path, comments: list, env: dict | None = None) -> tuple[subprocess.CompletedProcess, str, str]:
	if shutil.which("bash") is None or shutil.which("git") is None:
		pytest.skip("bash and git are required")
	repo = tmp_path / "repo"
	repo.mkdir()
	git_env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
	subprocess.run(["git", "init", "-q", str(repo)], check=True, env=git_env)
	subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", "head"], check=True, env=git_env)
	head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
	comments_file = tmp_path / "pr_issue_comments.json"
	comments_file.write_text(json.dumps([dict(c, body=c["body"].replace("{head}", head)) for c in comments]), encoding="utf-8")
	program = "set -euo pipefail\n" + _state_block()
	program += "_resolver_terminal_emit_record() { :; }\n"
	program += _function("_resolver_stop_kind_persist") + _function("_resolver_exit_trap")
	program += "_dispatch_integration_judge_now() { :; }\n"
	program += "trap _resolver_exit_trap EXIT\n" + _handed_over_gate() + "echo RESOLVER_MODEL_PATH\n"
	script = tmp_path / "gate.sh"
	script.write_text(program, encoding="utf-8")
	github_env = tmp_path / "github_env"
	github_env.write_text("", encoding="utf-8")
	run_env = {k: v for k, v in os.environ.items() if k not in ("IS_INTEGRATION_SYNC", "RESOLVER_TEST_REPAIR_RESULT_FILE", "RESOLVER_STOP_KIND", "RESOLVER_HANDED_OVER_HEAD_SKIP_ENABLED")}
	run_env.update(GITHUB_ENV=str(github_env), PR_NUMBER="12", PR_ISSUE_COMMENTS_FILE=str(comments_file), PYTHONDONTWRITEBYTECODE="1")
	run_env.update(env or {})
	result = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=run_env, cwd=str(repo))
	return result, github_env.read_text(encoding="utf-8"), head


def _handover_comment(pr: int = 12, head: str = "{head}", login: str = "github-actions[bot]", association: str = "NONE") -> dict:
	return {"user": {"login": login}, "author_association": association,
		"body": f"Handed over.\n\n<!-- ai:merge-conflict-handover:v1 pr={pr} head={head} base=main kind=no_progress -->"}


@pytest.mark.parametrize("comment", [_handover_comment(), _handover_comment(login="pipeline-bot", association="COLLABORATOR")], ids=["bot", "collaborator"])
def test_handed_over_head_skips_the_resolver_model(tmp_path: Path, comment: dict) -> None:
	result, written, head = _run_gate(tmp_path, [comment])
	assert result.returncode == 1, result.stdout + result.stderr
	assert "RESOLVER_MODEL_PATH" not in result.stdout
	assert f"CONFLICT_RESOLVER_HANDED_OVER_HEAD pr=12 head={head} outcome=skip reason=handed_over" in result.stdout
	# No new resolver-stop record: the hand-over is already posted for this head.
	assert written == "CONFLICT_RESOLVED=false\n"


@pytest.mark.parametrize(
	"comments,env",
	[
		([], {}),
		([_handover_comment(head="ab" * 20)], {}),
		([_handover_comment(pr=13)], {}),
		([_handover_comment(login="mallory", association="NONE")], {}),
		([_handover_comment()], {"IS_INTEGRATION_SYNC": "true"}),
		([_handover_comment()], {"RESOLVER_HANDED_OVER_HEAD_SKIP_ENABLED": " FALSE "}),
		([_handover_comment()], {"PR_ISSUE_COMMENTS_FILE": "/nonexistent/comments.json"}),
	],
	ids=["no_marker", "new_head", "other_pr", "untrusted", "integration_sync", "disabled", "no_comments_file"],
)
def test_other_heads_or_untrusted_markers_keep_the_resolver_path(tmp_path: Path, comments: list, env: dict) -> None:
	result, written, _ = _run_gate(tmp_path, comments, env)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "RESOLVER_MODEL_PATH" in result.stdout
	assert "CONFLICT_RESOLVER_HANDED_OVER_HEAD" not in result.stdout
	assert written == ""


def test_handed_over_gate_runs_after_test_repair_and_before_the_model() -> None:
	src = _src()
	gate = src.index("# Issue #11754: same-head stop after a merge-conflict hand-over.")
	assert src.index("  _resolver_test_repair_main\n  exit 0\nfi\n") < gate
	assert gate < src.index("  _resolver_terminal_attempt_begin || true\n", gate)


def test_resolver_step_forwards_handed_over_head_skip_switch() -> None:
	# #12253: the #11754 same-head stop switch must reach the resolver from a repository variable.
	import yaml

	workflow = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "review_autofix.yml").read_text(encoding="utf-8"))
	steps = {step["name"]: step for step in workflow["jobs"]["codex-agent"]["steps"] if "name" in step}
	env = steps["Run Codex resolver, validate, stage, commit"]["env"]
	assert env["RESOLVER_HANDED_OVER_HEAD_SKIP_ENABLED"] == "${{ vars.RESOLVER_HANDED_OVER_HEAD_SKIP_ENABLED || 'true' }}"
