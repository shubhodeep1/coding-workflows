#!/usr/bin/env python3
"""Interim judge (JUDGE_INTERIM) on the Claude pool (Phase 4, Refs #10483).

Covers the Claude branch of scripts/review_run_judge_interim.sh with a fake
review sandbox, the role resolution in
scripts/review_autofix_step_resolve_ai_engine.sh, and the review_autofix.yml
hand-off of AI_ENGINE_RESOLVED_JUDGE_INTERIM.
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
	_base_env,
	_install_mock_codex,
	_seed_repo_with_autofix_commit,
)


REPO_ROOT = Path(__file__).resolve().parent.parent
JUDGE_INTERIM_SCRIPT = REPO_ROOT / "scripts" / "review_run_judge_interim.sh"
RESOLVE_SCRIPT = REPO_ROOT / "scripts" / "review_autofix_step_resolve_ai_engine.sh"
REVIEW_AUTOFIX_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
PR_TEXT_MARKER = "PR-DERIVED-SECRET-TEXT"

# Records every call and replays per-engine output and exit codes.
FAKE_SANDBOX = r'''#!/usr/bin/env bash
set -euo pipefail
calls="${MOCK_JUDGE_INTERIM_SANDBOX_CALLS:-/dev/null}"
case "$1" in
  prepare-ephemeral)
    [ "$#" -eq 2 ] || exit 2
    case "$2" in claude|codex) ;; *) exit 2 ;; esac
    printf 'prepare-ephemeral|%s\n' "$2" >> "${calls}"
    [ "${MOCK_PREPARE_FAIL_ENGINE:-}" != "$2" ] || exit 1
    printf '/tmp/judge-interim-isolated-%s\n' "$2"
    ;;
  run)
    [ "$#" -eq 9 ] || exit 2
    printf 'run|%s|%s|%s|model=%s|effort=%s|wait=%s\n' "$7" "$8" "$9" "$4" "$5" "${CLAUDE_POOL_CAPACITY_WAIT_ENABLED:-unset}" >> "${calls}"
    if [ "$7" = claude ]; then
      cat "${MOCK_CLAUDE_STDOUT_FILE}" > "$3"
      printf 'CLAUDE_POOL run role=JUDGE_INTERIM account=A outcome=fake\n' >&2
      printf '%s\n' "PR-DERIVED-SECRET-TEXT" >&2
      exit "${MOCK_CLAUDE_EXIT_CODE:-0}"
    fi
    cat "${MOCK_CODEX_STDOUT_FILE}" > "$3"
    cat "${MOCK_CODEX_STDERR_FILE}" >&2
    exit "${MOCK_CODEX_EXIT_CODE:-0}"
    ;;
  cleanup)
    printf 'cleanup\n' >> "${calls}"
    ;;
  *) exit 2 ;;
esac
'''


def _payload(head_sha: str, issue_id: str) -> str:
	return json.dumps(
		{
			"round": 1,
			"head_sha": head_sha,
			"remaining_issues": [
				{
					"id": issue_id,
					"file": "src/module.py",
					"line_start": 1,
					"line_end": 2,
					"symptom": "still broken",
					"evidence_quote": "return 'seed'",
					"severity": "must-fix",
				}
			],
		}
	)


def _setup(tmp_path: Path, *, engine: str | None, claude_rc: int = 0, claude_stdout: str | None = None, codex_stdout: str | None = None):
	workspace = tmp_path / "ws"
	runtime_dir = workspace / "runtime"
	runtime_dir.mkdir(parents=True)
	mock_bin_dir = workspace / "mock_bin"
	_seed_repo_with_autofix_commit(workspace)
	head_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=workspace, check=True, capture_output=True, text=True).stdout.strip()
	_install_mock_codex(mock_bin_dir, stdout_text=(codex_stdout if codex_stdout is not None else _payload(head_sha, "codex-issue")) + "\n")
	env = _base_env(workspace, runtime_dir, mock_bin_dir)
	stub = Path(env["SUPPORT_SCRIPTS_DIR"]) / "review_untrusted_sandbox.sh"
	stub.write_text(FAKE_SANDBOX, encoding="utf-8")
	stub.chmod(0o755)
	claude_out = mock_bin_dir / "claude_stdout.txt"
	claude_out.write_text((claude_stdout if claude_stdout is not None else _payload(head_sha, "claude-issue")) + "\n", encoding="utf-8")
	env["MOCK_CLAUDE_STDOUT_FILE"] = str(claude_out)
	env["MOCK_CLAUDE_EXIT_CODE"] = str(claude_rc)
	env["JUDGE_INTERIM_REASONING"] = "medium"
	env.pop("CLAUDE_POOL_CAPACITY_WAIT_ENABLED", None)
	env.pop("CLAUDE_POOL_REASON", None)
	# A utility-tier pool account, so the Claude branch is not skipped.
	pool_dir = workspace / "claude-pool"
	(pool_dir / "tokens").mkdir(parents=True)
	(pool_dir / "order.utility").write_text("A\n", encoding="utf-8")
	(pool_dir / "tokens" / "A").write_text("token\n", encoding="utf-8")
	env["CLAUDE_ENGINE_POOL_DIR"] = str(pool_dir)
	env["CLAUDE_POOL_REASON_FILE"] = str(workspace / "claude-pool-reason")
	# The judge refuses a symlinked ai_engine.sh; the shared harness links it.
	engine_sh = Path(env["SUPPORT_SCRIPTS_DIR"]) / "ai_engine.sh"
	engine_sh.unlink()
	engine_sh.write_text((REPO_ROOT / "scripts" / "ai_engine.sh").read_text(encoding="utf-8"), encoding="utf-8")
	env.pop("AI_ENGINE_FALLBACK_POLICY", None)
	env["RUNNER_TEMP"] = str(workspace / "runner-temp")
	(workspace / "runner-temp").mkdir()
	env["AI_ENGINE_FALLBACK_RECORDS_FILE"] = str(workspace / "fallback-records.tsv")
	if engine is None:
		env.pop("AI_ENGINE_RESOLVED_JUDGE_INTERIM", None)
	else:
		env["AI_ENGINE_RESOLVED_JUDGE_INTERIM"] = engine
	return workspace, env, head_sha


def _run(workspace: Path, env: dict[str, str]):
	result = subprocess.run(["bash", str(JUDGE_INTERIM_SCRIPT)], cwd=workspace, env=env, capture_output=True, text=True)
	calls_file = Path(env["MOCK_JUDGE_INTERIM_SANDBOX_CALLS"])
	calls = calls_file.read_text(encoding="utf-8").splitlines() if calls_file.exists() else []
	artifact = workspace / ".ai" / "review_runtime" / "pr-4242" / "round-1" / "judge_interim.json"
	return result, result.stdout + result.stderr, calls, artifact


CLAUDE_RUN_CALL = "run|claude|JUDGE_INTERIM|read|model=claude-sonnet-5-5|effort=medium|wait=false"


def test_claude_success_writes_validated_artifact(tmp_path: Path) -> None:
	workspace, env, head_sha = _setup(tmp_path, engine="claude")
	result, output, calls, artifact = _run(workspace, env)
	assert result.returncode == 0, output
	assert calls == ["prepare-ephemeral|claude", CLAUDE_RUN_CALL, "cleanup"], calls
	assert f"JUDGE_INTERIM_PASS_OK round=1 head_sha={head_sha} remaining=1" in output
	payload = json.loads(artifact.read_text(encoding="utf-8"))
	assert payload["remaining_issues"][0]["id"] == "claude-issue"
	# Only fixed-prefix stderr lines reach the job log.
	assert "CLAUDE_POOL run role=JUDGE_INTERIM" in result.stderr
	assert PR_TEXT_MARKER not in output


def test_claude_invalid_json_is_claude_failed(tmp_path: Path) -> None:
	workspace, env, _ = _setup(tmp_path, engine="claude", claude_stdout="not json")
	result, output, calls, artifact = _run(workspace, env)
	assert result.returncode == 0, output
	assert "JUDGE_INTERIM_PASS_FAIL reason=claude_failed" in output
	assert not artifact.exists()
	assert not any(call.startswith("run|codex") for call in calls), calls


def test_claude_exit_75_runs_opencode_in_fresh_codex_sandbox(tmp_path: Path) -> None:
	workspace, env, _ = _setup(tmp_path, engine="claude", claude_rc=75)
	result, output, calls, artifact = _run(workspace, env)
	assert result.returncode == 0, output
	assert calls == [
		"prepare-ephemeral|claude",
		CLAUDE_RUN_CALL,
		"cleanup",
		"prepare-ephemeral|codex",
		"run|codex|JUDGE_INTERIM|read|model=openai/gpt-5.4|effort=medium|wait=unset",
		"cleanup",
	], calls
	assert "JUDGE_INTERIM_PASS_OK" in output
	payload = json.loads(artifact.read_text(encoding="utf-8"))
	assert payload["remaining_issues"][0]["id"] == "codex-issue"


def test_claude_exit_76_is_claude_refused(tmp_path: Path) -> None:
	workspace, env, _ = _setup(tmp_path, engine="claude", claude_rc=76)
	result, output, calls, artifact = _run(workspace, env)
	assert result.returncode == 0, output
	assert "JUDGE_INTERIM_PASS_FAIL reason=claude_refused round=1" in output
	assert not artifact.exists()
	assert not any("codex" in call for call in calls), calls


@pytest.mark.parametrize("rc", [1, 80, 124])
def test_claude_other_failures_are_claude_failed(tmp_path: Path, rc: int) -> None:
	workspace, env, _ = _setup(tmp_path, engine="claude", claude_rc=rc)
	result, output, calls, artifact = _run(workspace, env)
	assert result.returncode == 0, output
	assert "JUDGE_INTERIM_PASS_FAIL reason=claude_failed" in output
	assert not artifact.exists()
	assert not any("codex" in call for call in calls), calls


def test_claude_exit_2_is_isolation_refusal(tmp_path: Path) -> None:
	workspace, env, _ = _setup(tmp_path, engine="claude", claude_rc=2)
	result, output, _, _ = _run(workspace, env)
	assert result.returncode == 0, output
	assert "REVIEW_UTILITY_ISOLATION role=JUDGE_INTERIM engine=claude outcome=refused reason=sandbox_helper_outdated" in output
	assert "JUDGE_INTERIM_PASS_FAIL reason=isolation_unavailable" in output


def test_claude_prepare_failure_is_isolation_refusal(tmp_path: Path) -> None:
	workspace, env, _ = _setup(tmp_path, engine="claude")
	env["MOCK_PREPARE_FAIL_ENGINE"] = "claude"
	result, output, calls, artifact = _run(workspace, env)
	assert result.returncode == 0, output
	assert calls == ["prepare-ephemeral|claude"], calls
	assert "REVIEW_UTILITY_ISOLATION role=JUDGE_INTERIM engine=claude outcome=refused reason=sandbox_unavailable" in output
	assert "JUDGE_INTERIM_PASS_FAIL reason=isolation_unavailable" in output
	assert not artifact.exists()


CODEX_ONLY_CALLS = [
	"prepare-ephemeral|codex",
	"run|codex|JUDGE_INTERIM|read|model=openai/gpt-5.4|effort=medium|wait=unset",
	"cleanup",
]


@pytest.mark.parametrize(
	"reason_token, policy, expected_reason, starts_opencode",
	[
		(None, None, "no_credential", False),
		("broker_not_configured", None, "no_credential", False),
		(None, "always", "no_credential", True),
		("all_gated", None, "all_gated", True),
	],
)
def test_no_pool_account_applies_the_fallback_policy(tmp_path: Path, reason_token: str | None, policy: str | None, expected_reason: str, starts_opencode: bool) -> None:
	workspace, env, _ = _setup(tmp_path, engine="claude")
	(Path(env["CLAUDE_ENGINE_POOL_DIR"]) / "tokens" / "A").unlink()
	if reason_token is not None:
		Path(env["CLAUDE_POOL_REASON_FILE"]).write_text(reason_token + "\n", encoding="utf-8")
	if policy is not None:
		env["AI_ENGINE_FALLBACK_POLICY"] = policy
	result, output, calls, artifact = _run(workspace, env)
	assert result.returncode == 0, output
	assert f"AI_ENGINE_FALLBACK role=JUDGE_INTERIM reason={expected_reason}" in result.stderr
	# The fallback is recorded for the job's report step, as in the sandbox.
	records = Path(env["AI_ENGINE_FALLBACK_RECORDS_FILE"]).read_text(encoding="utf-8")
	assert f"\tJUDGE_INTERIM\t{expected_reason}\t" in records
	# No Claude sandbox is prepared without an account, and no capacity wait.
	assert "AI_ENGINE_CAPACITY_WAIT" not in output
	if starts_opencode:
		assert calls == CODEX_ONLY_CALLS, calls
		assert "claude_refused" not in output
		assert json.loads(artifact.read_text(encoding="utf-8"))["remaining_issues"][0]["id"] == "codex-issue"
	else:
		# Fail closed under the default capacity policy (exit 76).
		assert calls == [], calls
		assert "AI_ENGINE_FALLBACK_REFUSED role=JUDGE_INTERIM reason=no_credential" in result.stderr
		assert "JUDGE_INTERIM_PASS_FAIL reason=claude_refused round=1" in output
		assert not artifact.exists()


def test_no_pool_account_reads_the_roles_tier(tmp_path: Path) -> None:
	"""The pre-check reads the pool of the role's tier (ai_engine_role_tier), not a fixed one."""
	text = JUDGE_INTERIM_SCRIPT.read_text(encoding="utf-8")
	assert "ai_engine_role_tier JUDGE_INTERIM" in text
	assert "ai_engine_accounts utility" not in text
	assert "ai_engine_no_account_reason utility" not in text


@pytest.mark.parametrize("policy", [None, "always"])
def test_symlinked_engine_helper_is_not_sourced(tmp_path: Path, policy: str | None) -> None:
	workspace, env, _ = _setup(tmp_path, engine="claude")
	engine_sh = Path(env["SUPPORT_SCRIPTS_DIR"]) / "ai_engine.sh"
	engine_sh.unlink()
	engine_sh.symlink_to(REPO_ROOT / "scripts" / "ai_engine.sh")
	if policy is not None:
		env["AI_ENGINE_FALLBACK_POLICY"] = policy
	result, output, calls, artifact = _run(workspace, env)
	assert result.returncode == 0, output
	assert "AI_ENGINE_FALLBACK role=JUDGE_INTERIM reason=support_missing" in result.stderr
	# Same record as the sandbox's sandbox_refuse_unsourced.
	records = Path(env["AI_ENGINE_FALLBACK_RECORDS_FILE"]).read_text(encoding="utf-8")
	if policy == "always":
		assert "\tJUDGE_INTERIM\tsupport_missing\tnon_capacity\tcodex\talways\n" in records
		assert calls == CODEX_ONLY_CALLS, calls
		assert "AI_ENGINE_FALLBACK_REFUSED" not in output
		assert json.loads(artifact.read_text(encoding="utf-8"))["remaining_issues"][0]["id"] == "codex-issue"
	else:
		assert "\tJUDGE_INTERIM\tsupport_missing\tnon_capacity\trefused\tcapacity\n" in records
		assert calls == [], calls
		assert "::error::AI_ENGINE_FALLBACK_REFUSED role=JUDGE_INTERIM reason=support_missing" in result.stderr
		assert "JUDGE_INTERIM_PASS_FAIL reason=claude_refused" in output
		assert not artifact.exists()


@pytest.mark.parametrize("policy", [None, "always"])
def test_unsourceable_engine_helper_is_support_missing(tmp_path: Path, policy: str | None) -> None:
	"""A regular ai_engine.sh that fails to source is reported like a missing one."""
	workspace, env, _ = _setup(tmp_path, engine="claude")
	(Path(env["SUPPORT_SCRIPTS_DIR"]) / "ai_engine.sh").write_text("false\n", encoding="utf-8")
	if policy is not None:
		env["AI_ENGINE_FALLBACK_POLICY"] = policy
	result, output, calls, artifact = _run(workspace, env)
	assert result.returncode == 0, output
	assert "AI_ENGINE_FALLBACK role=JUDGE_INTERIM reason=support_missing" in result.stderr
	records = Path(env["AI_ENGINE_FALLBACK_RECORDS_FILE"]).read_text(encoding="utf-8")
	if policy == "always":
		assert "\tJUDGE_INTERIM\tsupport_missing\tnon_capacity\tcodex\talways\n" in records
		assert calls == CODEX_ONLY_CALLS, calls
		assert json.loads(artifact.read_text(encoding="utf-8"))["remaining_issues"][0]["id"] == "codex-issue"
	else:
		assert "\tJUDGE_INTERIM\tsupport_missing\tnon_capacity\trefused\tcapacity\n" in records
		assert calls == [], calls
		assert "::error::AI_ENGINE_FALLBACK_REFUSED role=JUDGE_INTERIM reason=support_missing" in result.stderr
		assert "JUDGE_INTERIM_PASS_FAIL reason=claude_refused" in output
		assert not artifact.exists()


def test_claude_raw_stderr_is_removed_after_filtering(tmp_path: Path) -> None:
	workspace, env, _ = _setup(tmp_path, engine="claude")
	result, output, _, _ = _run(workspace, env)
	assert result.returncode == 0, output
	assert not (Path(env["RUNTIME_DIR"]) / "judge_interim_claude_stderr.txt").exists()


@pytest.mark.parametrize("engine", [None, "", "codex", "Claude", "garbage"])
def test_non_claude_values_keep_the_opencode_path(tmp_path: Path, engine: str | None) -> None:
	workspace, env, _ = _setup(tmp_path, engine=engine)
	result, output, calls, artifact = _run(workspace, env)
	assert result.returncode == 0, output
	assert calls == [
		"prepare-ephemeral|codex",
		"run|codex|JUDGE_INTERIM|read|model=openai/gpt-5.4|effort=medium|wait=unset",
		"cleanup",
	], calls
	assert json.loads(artifact.read_text(encoding="utf-8"))["remaining_issues"][0]["id"] == "codex-issue"


# --- engine resolution -------------------------------------------------------


def _resolve(tmp_path: Path, *, enabled: str, judge_engine: str, core_engine: str = "codex") -> tuple[dict[str, str], dict[str, str], str]:
	support = tmp_path / "support"
	support.mkdir()
	calls = tmp_path / "roles.txt"
	(support / "ai_engine.sh").write_text(
		"ai_engine_for_role()\n{\n"
		f"\tprintf '%s\\n' \"$1\" >> '{calls}'\n"
		f"\tif [ \"$1\" = JUDGE_INTERIM ]; then printf '{judge_engine}\\n'; else printf '{core_engine}\\n'; fi\n"
		"}\n",
		encoding="utf-8",
	)
	github_env = tmp_path / "github_env"
	github_output = tmp_path / "github_output"
	github_env.write_text("", encoding="utf-8")
	github_output.write_text("", encoding="utf-8")
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"SUPPORT_SCRIPTS_DIR": str(support),
		"GITHUB_ENV": str(github_env),
		"GITHUB_OUTPUT": str(github_output),
		"GITHUB_WORKSPACE": str(tmp_path),
		"REVIEWER_MODELS": "",
		"JUDGE_INTERIM_ENABLED": enabled,
	}
	subprocess.run(["bash", str(RESOLVE_SCRIPT)], cwd=tmp_path, env=env, check=True, capture_output=True, text=True)

	def kv(path: Path) -> dict[str, str]:
		return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if "=" in line)

	roles = calls.read_text(encoding="utf-8") if calls.exists() else ""
	return kv(github_env), kv(github_output), roles


def test_resolve_enabled_claude_sets_env_and_any_claude(tmp_path: Path) -> None:
	env_out, outputs, roles = _resolve(tmp_path, enabled="true", judge_engine="claude")
	assert env_out["AI_ENGINE_RESOLVED_JUDGE_INTERIM"] == "claude"
	assert outputs["any_claude"] == "true"
	# The judge alone never makes the review defer on Claude capacity.
	assert outputs["any_claude_core"] == "false"
	assert "JUDGE_INTERIM" in roles.split()


def test_resolve_enabled_garbage_becomes_codex(tmp_path: Path) -> None:
	env_out, outputs, _ = _resolve(tmp_path, enabled="true", judge_engine="weird")
	assert env_out["AI_ENGINE_RESOLVED_JUDGE_INTERIM"] == "codex"
	assert outputs["any_claude"] == "false"


def test_resolve_core_claude_role_sets_any_claude_core(tmp_path: Path) -> None:
	_, outputs, _ = _resolve(tmp_path, enabled="true", judge_engine="claude", core_engine="claude")
	assert outputs["any_claude"] == "true"
	assert outputs["any_claude_core"] == "true"


@pytest.mark.parametrize("enabled", ["false", ""])
def test_resolve_disabled_is_codex_and_not_any_claude(tmp_path: Path, enabled: str) -> None:
	env_out, outputs, roles = _resolve(tmp_path, enabled=enabled, judge_engine="claude")
	assert env_out["AI_ENGINE_RESOLVED_JUDGE_INTERIM"] == "codex"
	assert outputs["any_claude"] == "false"
	assert outputs["any_claude_core"] == "false"
	assert "JUDGE_INTERIM" not in roles.split()


# --- workflow contract -------------------------------------------------------


def _step_block(workflow: str, name: str) -> str:
	start = workflow.index(f"      - name: {name}\n")
	end = workflow.index("\n      - name: ", start + 1)
	return workflow[start:end]


def test_review_autofix_passes_the_resolved_engine() -> None:
	workflow = REVIEW_AUTOFIX_WORKFLOW.read_text(encoding="utf-8")
	resolve = _step_block(workflow, "Resolve AI engine")
	assert "        id: ai_engine\n" in resolve
	assert "AI_ENGINE_JUDGE_INTERIM: ${{ vars.AI_ENGINE_JUDGE_INTERIM || '' }}" in resolve
	defer = _step_block(workflow, "Defer review on Claude capacity")
	assert "(steps.ai_engine.outputs.any_claude_core || steps.ai_engine.outputs.any_claude) == 'true'" in defer
	judge = _step_block(workflow, "Run interim judge")
	assert "        if: env.JUDGE_INTERIM_ENABLED == 'true' && " in judge
	assert "AI_ENGINE_RESOLVED_JUDGE_INTERIM: ${{ env.AI_ENGINE_RESOLVED_JUDGE_INTERIM || '' }}" in judge
	assert 'bash "${SUPPORT_SCRIPTS_DIR}/review_run_judge_interim.sh"' in judge
	assert "JUDGE_INTERIM_ENABLED: ${{ vars.JUDGE_INTERIM_ENABLED || 'false' }}" in workflow
	assert len(REVIEW_AUTOFIX_WORKFLOW.read_bytes()) < 480_000


def test_ci_runs_this_test() -> None:
	assert "tests/test_review_judge_interim_claude_engine.py" in CI_WORKFLOW.read_text(encoding="utf-8")
