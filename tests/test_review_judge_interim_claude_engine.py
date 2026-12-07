#!/usr/bin/env python3
"""Interim judge (JUDGE_INTERIM) on the Claude pool (Phase 4 of #10483, #10699).

The judge runs on Claude only inside the read-only review sandbox; exit 75
falls back to the unchanged OpenCode sandbox path, exit 76 fails open as
``claude_refused``, and the resolve step only resolves the role while
``JUDGE_INTERIM_ENABLED=true``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_judge_interim_round_trip import (  # noqa: E402
	JUDGE_INTERIM_SCRIPT,
	REPO_ROOT,
	_base_env,
	_install_mock_codex,
	_seed_repo_with_autofix_commit,
)

SANDBOX = REPO_ROOT / "scripts" / "review_untrusted_sandbox.sh"
RESOLVE_STEP = REPO_ROOT / "scripts" / "review_autofix_step_resolve_ai_engine.sh"
REVIEW_AUTOFIX = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"

# Sandbox stub that accepts both engines, records each call and exits with a
# code chosen per engine. Claude output comes from MOCK_CLAUDE_STDOUT_FILE,
# OpenCode (codex) output from MOCK_CODEX_STDOUT_FILE.
FAKE_SANDBOX = r'''#!/usr/bin/env bash
set -euo pipefail
calls="${MOCK_JUDGE_INTERIM_SANDBOX_CALLS:-/dev/null}"
case "$1" in
  prepare-ephemeral)
    [ "$#" -eq 2 ] || exit 2
    case "$2" in claude|codex) ;; *) exit 2 ;; esac
    printf 'prepare-ephemeral|%s\n' "$2" >> "${calls}"
    if [ "$2" = claude ] && [ "${MOCK_CLAUDE_PREPARE_FAIL:-}" = 1 ]; then exit 1; fi
    printf '%s\n' "/tmp/judge-interim-isolated-$2"
    ;;
  run)
    [ "$#" -eq 9 ] || exit 2
    printf 'run|%s|%s|%s|model=%s|effort=%s|wait=%s\n' "$7" "$8" "$9" "$4" "$5" "${CLAUDE_POOL_CAPACITY_WAIT_ENABLED:-unset}" >> "${calls}"
    if [ "$7" = claude ]; then
      cat "${MOCK_CLAUDE_STDOUT_FILE}" > "$3"
      exit "${MOCK_CLAUDE_EXIT_CODE:-0}"
    fi
    cat "${MOCK_CODEX_STDOUT_FILE}" > "$3"
    exit "${MOCK_CODEX_EXIT_CODE:-0}"
    ;;
  cleanup)
    printf 'cleanup\n' >> "${calls}"
    ;;
  *) exit 2 ;;
esac
'''


def _verdict(head: str) -> str:
	return json.dumps({"round": 1, "head_sha": head, "remaining_issues": []}) + "\n"


def _run_judge(tmp_path: Path, *, engine: str | None, claude_exit: int = 0, claude_valid: bool = True,
		codex_valid: bool = True, extra_env: dict[str, str] | None = None):
	workspace = tmp_path / "ws"
	runtime_dir = workspace / "runtime"
	runtime_dir.mkdir(parents=True)
	mock_bin_dir = workspace / "mock_bin"
	head = _seed_repo_with_autofix_commit(workspace)
	_install_mock_codex(mock_bin_dir, stdout_text=_verdict(head) if codex_valid else "not json\n")
	env = _base_env(workspace, runtime_dir, mock_bin_dir)
	stub = Path(env["SUPPORT_SCRIPTS_DIR"]) / "review_untrusted_sandbox.sh"
	stub.write_text(FAKE_SANDBOX, encoding="utf-8")
	stub.chmod(0o755)
	claude_out = mock_bin_dir / "claude_stdout.txt"
	claude_out.write_text(_verdict(head) if claude_valid else "not json\n", encoding="utf-8")
	env["MOCK_CLAUDE_STDOUT_FILE"] = str(claude_out)
	env["MOCK_CLAUDE_EXIT_CODE"] = str(claude_exit)
	env.pop("AI_ENGINE_RESOLVED_JUDGE_INTERIM", None)
	env.pop("CLAUDE_POOL_CAPACITY_WAIT_ENABLED", None)
	if engine is not None:
		env["AI_ENGINE_RESOLVED_JUDGE_INTERIM"] = engine
	env.update(extra_env or {})
	result = subprocess.run(["bash", str(JUDGE_INTERIM_SCRIPT)], cwd=workspace, env=env, capture_output=True, text=True)
	calls_file = Path(env["MOCK_JUDGE_INTERIM_SANDBOX_CALLS"])
	calls = calls_file.read_text(encoding="utf-8").splitlines() if calls_file.exists() else []
	artifact = workspace / ".ai" / "review_runtime" / "pr-4242" / "round-1" / "judge_interim.json"
	return result, calls, artifact


def test_claude_engine_runs_read_only_sandbox_on_sonnet(tmp_path: Path) -> None:
	result, calls, artifact = _run_judge(tmp_path, engine="claude")
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert artifact.exists(), out
	assert "JUDGE_INTERIM_PASS_OK round=1" in out
	assert calls == [
		"prepare-ephemeral|claude",
		"run|claude|JUDGE_INTERIM|read|model=claude-sonnet-5-5|effort=low|wait=false",
		"cleanup",
	], calls


def test_claude_exit_75_runs_the_opencode_path(tmp_path: Path) -> None:
	result, calls, artifact = _run_judge(tmp_path, engine="claude", claude_exit=75, claude_valid=False)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert "Claude unavailable (exit 75); running the OpenCode path." in out
	assert artifact.exists(), out
	assert "JUDGE_INTERIM_PASS_OK round=1" in out
	assert calls[:3] == [
		"prepare-ephemeral|claude",
		"run|claude|JUDGE_INTERIM|read|model=claude-sonnet-5-5|effort=low|wait=false",
		"cleanup",
	], calls
	assert calls[3] == "prepare-ephemeral|codex", calls
	assert calls[4].startswith("run|codex|JUDGE_INTERIM|read|"), calls


def test_claude_exit_75_with_bad_opencode_output_is_json_parse_failed(tmp_path: Path) -> None:
	result, _calls, artifact = _run_judge(tmp_path, engine="claude", claude_exit=75, codex_valid=False)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert not artifact.exists()
	assert "JUDGE_INTERIM_PASS_FAIL reason=json_parse_failed" in out


def test_claude_exit_76_fails_open_as_claude_refused(tmp_path: Path) -> None:
	result, calls, artifact = _run_judge(tmp_path, engine="claude", claude_exit=76)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert "JUDGE_INTERIM_PASS_FAIL reason=claude_refused round=1" in out
	assert not artifact.exists()
	assert not any("codex" in call for call in calls), calls


def test_claude_exit_2_refuses_as_outdated_helper(tmp_path: Path) -> None:
	result, calls, _artifact = _run_judge(tmp_path, engine="claude", claude_exit=2)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert "REVIEW_UTILITY_ISOLATION role=JUDGE_INTERIM engine=claude outcome=refused reason=sandbox_helper_outdated" in out
	assert "JUDGE_INTERIM_PASS_FAIL reason=isolation_unavailable" in out
	assert not any("codex" in call for call in calls), calls


def test_claude_other_failure_is_claude_failed(tmp_path: Path) -> None:
	result, calls, _artifact = _run_judge(tmp_path, engine="claude", claude_exit=1, claude_valid=False)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert "JUDGE_INTERIM_PASS_FAIL reason=claude_failed" in out
	assert not any("codex" in call for call in calls), calls


def test_claude_prepare_failure_runs_the_opencode_path(tmp_path: Path) -> None:
	result, calls, artifact = _run_judge(tmp_path, engine="claude", extra_env={"MOCK_CLAUDE_PREPARE_FAIL": "1"})
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert "Claude sandbox unavailable; running the OpenCode path." in out
	assert artifact.exists(), out
	assert calls[0] == "prepare-ephemeral|claude", calls
	assert calls[1] == "prepare-ephemeral|codex", calls
	assert calls[2].startswith("run|codex|JUDGE_INTERIM|read|"), calls


def test_reasoning_none_maps_to_low_on_claude(tmp_path: Path) -> None:
	result, calls, _artifact = _run_judge(tmp_path, engine="claude", extra_env={"JUDGE_INTERIM_REASONING": "none"})
	assert result.returncode == 0, result.stdout + result.stderr
	assert "run|claude|JUDGE_INTERIM|read|model=claude-sonnet-5-5|effort=low|wait=false" in calls, calls


@pytest.mark.parametrize("engine", (None, "codex", "bogus"))
def test_non_claude_engine_keeps_the_opencode_path(tmp_path: Path, engine: str | None) -> None:
	result, calls, artifact = _run_judge(tmp_path, engine=engine)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert artifact.exists(), out
	assert not any("claude" in call for call in calls), calls
	assert calls[0] == "prepare-ephemeral|codex", calls
	assert calls[1].startswith("run|codex|JUDGE_INTERIM|read|"), calls


def _sandbox_env(tmp_path: Path) -> dict[str, str]:
	root = tmp_path / "review-isolated-test"
	root.mkdir()
	(root / "image").write_text("image\n")
	(root / "baseline.json").write_text("{}")
	(root / "workspace").write_text(str(tmp_path))
	# The argument checks run before any container starts; a stub docker that
	# always fails keeps the test independent of the host having Docker.
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	(bin_dir / "docker").write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
	(bin_dir / "docker").chmod(0o755)
	return dict(os.environ, RUNNER_TEMP=str(tmp_path), REVIEW_SANDBOX_ROOT=str(root),
		SUPPORT_SCRIPTS_DIR=str(REPO_ROOT / "scripts"), PATH=f"{bin_dir}:{os.environ.get('PATH', '')}")


@pytest.mark.parametrize("engine", ("claude", "codex", "chatgpt"))
def test_real_sandbox_refuses_judge_interim_write(tmp_path: Path, engine: str) -> None:
	env = _sandbox_env(tmp_path)
	proc = subprocess.run(["bash", str(SANDBOX), "run", "prompt", "out", "model", "high", "/dev/null", engine, "JUDGE_INTERIM", "write"],
		env=env, capture_output=True, text=True)
	assert proc.returncode == 2, proc.stderr


def test_real_sandbox_refuses_judge_interim_on_chatgpt(tmp_path: Path) -> None:
	env = _sandbox_env(tmp_path)
	proc = subprocess.run(["bash", str(SANDBOX), "run", "prompt", "out", "model", "high", "/dev/null", "chatgpt", "JUDGE_INTERIM", "read"],
		env=env, capture_output=True, text=True)
	assert proc.returncode == 2, proc.stderr


def test_sandbox_allows_judge_interim_on_claude_read_only() -> None:
	text = SANDBOX.read_text(encoding="utf-8")
	assert 'if [ "${claude_role}" = JUDGE_INTERIM ] && [ "${engine}" != codex ]; then' not in text
	assert "The interim judge has no Claude engine role" not in text
	assert 'if [ "${claude_role}" = JUDGE_INTERIM ] && [ "${engine}" = chatgpt ]; then' in text
	read_only_arm = "\tWAVE_JUDGE|STALL_JUDGE|INTEGRATION_JUDGE|SECURITY_JUDGE|SUMMARISER|BEHAVIOURAL_SMOKE|JUDGE_INTERIM|PANEL_REVIEWER)\n\t\t[ \"${claude_access}\" = read ] || exit 2 ;;"
	assert read_only_arm in text


def _step_env_block(workflow: str, step_name: str) -> str:
	start = workflow.index(f"      - name: {step_name}\n")
	end = workflow.index("\n      - name: ", start + 1)
	return workflow[start:end]


def test_workflow_wires_the_judge_interim_engine() -> None:
	workflow = REVIEW_AUTOFIX.read_text(encoding="utf-8")
	resolve = _step_env_block(workflow, "Resolve AI engine")
	assert "AI_ENGINE_JUDGE_INTERIM: ${{ vars.AI_ENGINE_JUDGE_INTERIM || '' }}" in resolve
	judge = _step_env_block(workflow, "Run interim judge")
	assert "AI_ENGINE_RESOLVED_JUDGE_INTERIM: ${{ env.AI_ENGINE_RESOLVED_JUDGE_INTERIM || 'codex' }}" in judge
	assert "env.JUDGE_INTERIM_ENABLED == 'true'" in judge


def test_ci_runs_this_suite() -> None:
	ci = CI_WORKFLOW.read_text(encoding="utf-8")
	assert "      - name: Interim judge Claude engine tests\n" in ci
	assert "tests/test_review_judge_interim_claude_engine.py" in ci


def _run_resolve_step(tmp_path: Path, *, enabled: str | None, judge_engine: str) -> tuple[dict[str, str], dict[str, str]]:
	support = tmp_path / "support"
	support.mkdir()
	(support / "ai_engine.sh").write_text(
		"ai_engine_for_role()\n{\n"
		"\tif [ \"$1\" = JUDGE_INTERIM ]; then printf '%s\\n' \"${MOCK_JUDGE_INTERIM_ENGINE}\"; else printf 'codex\\n'; fi\n"
		"}\n",
		encoding="utf-8",
	)
	github_env = tmp_path / "github_env"
	github_output = tmp_path / "github_output"
	github_env.write_text("")
	github_output.write_text("")
	env = dict(os.environ, SUPPORT_SCRIPTS_DIR=str(support), GITHUB_ENV=str(github_env), GITHUB_OUTPUT=str(github_output),
		GITHUB_WORKSPACE=str(tmp_path), REVIEWER_MODELS="", MOCK_JUDGE_INTERIM_ENGINE=judge_engine)
	env.pop("JUDGE_INTERIM_ENABLED", None)
	env.pop("REVIEWER_CHATGPT_SLOT_ENABLED", None)
	if enabled is not None:
		env["JUDGE_INTERIM_ENABLED"] = enabled
	proc = subprocess.run(["bash", str(RESOLVE_STEP)], env=env, capture_output=True, text=True)
	assert proc.returncode == 0, proc.stderr

	def parse(path: Path) -> dict[str, str]:
		values: dict[str, str] = {}
		for line in path.read_text(encoding="utf-8").splitlines():
			key, _, value = line.partition("=")
			values[key] = value
		return values

	return parse(github_env), parse(github_output)


def test_resolve_step_enabled_claude_sets_any_claude(tmp_path: Path) -> None:
	genv, gout = _run_resolve_step(tmp_path, enabled="true", judge_engine="claude")
	assert genv["AI_ENGINE_RESOLVED_JUDGE_INTERIM"] == "claude"
	assert gout["any_claude"] == "true"


@pytest.mark.parametrize("enabled", (None, "false"))
def test_resolve_step_disabled_stays_codex(tmp_path: Path, enabled: str | None) -> None:
	genv, gout = _run_resolve_step(tmp_path, enabled=enabled, judge_engine="claude")
	assert genv["AI_ENGINE_RESOLVED_JUDGE_INTERIM"] == "codex"
	assert gout["any_claude"] == "false"


def test_resolve_step_enabled_invalid_engine_is_codex(tmp_path: Path) -> None:
	genv, gout = _run_resolve_step(tmp_path, enabled="true", judge_engine="weird")
	assert genv["AI_ENGINE_RESOLVED_JUDGE_INTERIM"] == "codex"
	assert gout["any_claude"] == "false"
