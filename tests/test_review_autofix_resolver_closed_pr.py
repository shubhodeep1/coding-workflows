#!/usr/bin/env python3
"""Contract tests for the closed-PR clean exit of the conflict resolver step.

scripts/review_autofix_step_conflict_resolver_commit.sh (the body of the
"Run Codex resolver, validate, stage, commit" step in review_autofix.yml)
captures the resolver's exit code (#12589). Only when the resolver failed does
it read the PR state once through gh_retry; an exact CLOSED or MERGED prints
`REVIEW_CONFLICT_RESOLVE outcome=skipped_closed pr=<n> rc=<rc>`, writes
PR_CLOSED=true to GITHUB_ENV and exits 0. Every other result keeps the
resolver's exit code.

The fakes are shell functions defined ahead of the step body (FAKE_FUNCTIONS),
not executables on PATH: the pre-push gate container mounts the temp dir
noexec. The stub resolver is run with `bash <file>`, so it needs no exec bit.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from review_autofix_step_scripts import review_autofix_step_script_body  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "review_autofix_step_conflict_resolver_commit.sh"
EXPECTED_CALL = "gh pr view 42 --repo owner/repo --json state --jq .state"

FAKE_GH_RETRY = r"""gh_retry() {
  printf '%s\n' "$*" >> "${FAKE_GH_RETRY_LOG}"
  printf 'max_wait=%s\n' "${GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS:-}" >> "${FAKE_GH_RETRY_WAIT_LOG}"
  if [ "${FAKE_GH_RETRY_FAIL:-0}" = "1" ]; then
    return 1
  fi
  printf '%s\n' "${FAKE_PR_STATE:-}"
  return 0
}
"""

STUB_RESOLVER = 'echo resolver-stderr >&2\nexit "${STUB_RESOLVER_RC:-0}"\n'

RUN_MODES = ("body", "sourced")


class Harness:
	def __init__(self, root: Path) -> None:
		self.root = root
		self.support = root / "support"
		self.support.mkdir()
		self.runtime = root / "runtime"
		self.runtime.mkdir()
		self.workspace = root / "workspace"
		self.workspace.mkdir()
		self.github_env = root / "github_env"
		self.github_env.write_text("")
		self.call_log = root / "gh_retry.log"
		self.wait_log = root / "gh_retry_wait.log"
		(self.support / "review_conflict_resolve.sh").write_text(STUB_RESOLVER)

	def env(self, **overrides: str) -> dict[str, str]:
		env = {key: value for key, value in os.environ.items() if not key.startswith("BASH_FUNC_")}
		for key in ("FAKE_PR_STATE", "FAKE_GH_RETRY_FAIL", "STUB_RESOLVER_RC", "GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS"):
			env.pop(key, None)
		env.update(
			{
				"SUPPORT_SCRIPTS_DIR": str(self.support),
				"RUNTIME_DIR": str(self.runtime),
				"GITHUB_ENV": str(self.github_env),
				"GITHUB_WORKSPACE": str(self.workspace),
				"GITHUB_REPOSITORY": "owner/repo",
				"PR_NUMBER": "42",
				"GH_TOKEN": "x",
				"SCRIPT_REF": "test-ref",
				"FAKE_GH_RETRY_LOG": str(self.call_log),
				"FAKE_GH_RETRY_WAIT_LOG": str(self.wait_log),
			}
		)
		env.update(overrides)
		return env

	def run(self, mode: str, *, predefine_gh_retry: bool = True, **overrides: str) -> subprocess.CompletedProcess[str]:
		prelude = FAKE_GH_RETRY if predefine_gh_retry else ""
		if mode == "body":
			cmd = ["bash", "-c", prelude + review_autofix_step_script_body(SCRIPT_PATH.name)]
		else:
			# Same shape as the workflow step: GitHub runs bash -eo pipefail and
			# the step sources the script in its own shell.
			cmd = ["bash", "-c", prelude + 'set -eo pipefail; source "$1"', "bash", str(SCRIPT_PATH)]
		return subprocess.run(cmd, env=self.env(**overrides), capture_output=True, text=True, timeout=60)

	def calls(self) -> list[str]:
		if not self.call_log.exists():
			return []
		return [line for line in self.call_log.read_text().splitlines() if line]

	def env_lines(self) -> list[str]:
		return self.github_env.read_text().splitlines()

	def resolver_stderr(self) -> str:
		# The tee runs in a process substitution that bash does not wait for.
		path = self.runtime / "resolver_stage_stderr.txt"
		deadline = time.monotonic() + 5
		while time.monotonic() < deadline:
			if path.exists() and "resolver-stderr" in path.read_text():
				break
			time.sleep(0.05)
		return path.read_text() if path.exists() else ""


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
	return Harness(tmp_path)


@pytest.mark.parametrize("mode", RUN_MODES)
def test_resolver_success_makes_no_state_read(harness: Harness, mode: str) -> None:
	result = harness.run(mode, STUB_RESOLVER_RC="0", FAKE_PR_STATE="CLOSED")
	assert result.returncode == 0, result.stderr
	assert harness.calls() == []
	assert "PR_CLOSED=true" not in harness.env_lines()
	assert "RESOLVER_ACTUATION_REQUIRED=true" in harness.env_lines()
	assert "REVIEW_CONFLICT_RESOLVE" not in result.stdout
	assert "resolver-stderr" in harness.resolver_stderr()


@pytest.mark.parametrize("mode", RUN_MODES)
def test_resolver_failure_on_open_pr_keeps_rc(harness: Harness, mode: str) -> None:
	result = harness.run(mode, STUB_RESOLVER_RC="1", FAKE_PR_STATE="OPEN")
	assert result.returncode == 1
	assert "REVIEW_CONFLICT_RESOLVE" not in result.stdout
	assert "::warning::" not in result.stdout
	assert "PR_CLOSED=true" not in harness.env_lines()
	assert harness.calls() == [EXPECTED_CALL]
	assert "resolver-stderr" in harness.resolver_stderr()


@pytest.mark.parametrize("mode", RUN_MODES)
@pytest.mark.parametrize("state", ["CLOSED", "MERGED"])
def test_resolver_failure_on_closed_or_merged_pr_exits_zero(harness: Harness, mode: str, state: str) -> None:
	result = harness.run(mode, STUB_RESOLVER_RC="1", FAKE_PR_STATE=state)
	assert result.returncode == 0, result.stderr
	stdout_lines = result.stdout.splitlines()
	assert "REVIEW_CONFLICT_RESOLVE outcome=skipped_closed pr=42 rc=1" in stdout_lines
	assert any(line.startswith("::warning::") and state in line for line in stdout_lines)
	assert "PR_CLOSED=true" in harness.env_lines()
	assert "RESOLVER_ACTUATION_REQUIRED=true" in harness.env_lines()
	assert harness.calls() == [EXPECTED_CALL]
	assert harness.wait_log.read_text().splitlines() == ["max_wait=60"]
	assert "resolver-stderr" in harness.resolver_stderr()


@pytest.mark.parametrize("mode", RUN_MODES)
@pytest.mark.parametrize("overrides", [{"FAKE_GH_RETRY_FAIL": "1"}, {"FAKE_PR_STATE": "garbage"}, {"FAKE_PR_STATE": ""}])
def test_resolver_failure_with_unusable_state_read_keeps_rc(harness: Harness, mode: str, overrides: dict[str, str]) -> None:
	result = harness.run(mode, STUB_RESOLVER_RC="1", **overrides)
	assert result.returncode == 1
	assert "REVIEW_CONFLICT_RESOLVE" not in result.stdout
	assert "PR_CLOSED=true" not in harness.env_lines()
	assert harness.calls() == [EXPECTED_CALL]
	assert "resolver-stderr" in harness.resolver_stderr()


@pytest.mark.parametrize("mode", RUN_MODES)
def test_original_rc_is_kept_not_flattened(harness: Harness, mode: str) -> None:
	closed = harness.run(mode, STUB_RESOLVER_RC="3", FAKE_PR_STATE="CLOSED")
	assert closed.returncode == 0, closed.stderr
	assert "REVIEW_CONFLICT_RESOLVE outcome=skipped_closed pr=42 rc=3" in closed.stdout.splitlines()
	harness.github_env.write_text("")
	opened = harness.run(mode, STUB_RESOLVER_RC="3", FAKE_PR_STATE="OPEN")
	assert opened.returncode == 3
	assert "PR_CLOSED=true" not in harness.env_lines()


@pytest.mark.parametrize("mode", RUN_MODES)
@pytest.mark.parametrize(
	"overrides",
	[
		{"PR_NUMBER": "42abc"},
		{"PR_NUMBER": ""},
		{"GITHUB_REPOSITORY": "owner/repo extra"},
		{"GH_TOKEN": ""},
	],
)
def test_invalid_inputs_skip_the_read_and_keep_rc(harness: Harness, mode: str, overrides: dict[str, str]) -> None:
	result = harness.run(mode, STUB_RESOLVER_RC="1", FAKE_PR_STATE="CLOSED", **overrides)
	assert result.returncode == 1
	assert harness.calls() == []
	assert "PR_CLOSED=true" not in harness.env_lines()
	assert "REVIEW_CONFLICT_RESOLVE" not in result.stdout


@pytest.mark.parametrize("mode", RUN_MODES)
def test_gh_helpers_is_sourced_when_gh_retry_is_undefined(harness: Harness, mode: str) -> None:
	(harness.support / "gh_helpers.sh").write_text(FAKE_GH_RETRY)
	result = harness.run(mode, predefine_gh_retry=False, STUB_RESOLVER_RC="1", FAKE_PR_STATE="MERGED")
	assert result.returncode == 0, result.stderr
	assert "REVIEW_CONFLICT_RESOLVE outcome=skipped_closed pr=42 rc=1" in result.stdout.splitlines()
	assert "PR_CLOSED=true" in harness.env_lines()
	assert harness.calls() == [EXPECTED_CALL]


@pytest.mark.parametrize("mode", RUN_MODES)
def test_missing_gh_retry_keeps_rc(harness: Harness, mode: str) -> None:
	result = harness.run(mode, predefine_gh_retry=False, STUB_RESOLVER_RC="1", FAKE_PR_STATE="CLOSED")
	assert result.returncode == 1
	assert harness.calls() == []
	assert "PR_CLOSED=true" not in harness.env_lines()


@pytest.mark.parametrize("mode", RUN_MODES)
def test_parse_guard_still_exits_two_without_state_read(harness: Harness, mode: str) -> None:
	(harness.support / "review_conflict_resolve.sh").write_text("if then fi (\n")
	result = harness.run(mode, STUB_RESOLVER_RC="1", FAKE_PR_STATE="CLOSED")
	assert result.returncode == 2
	assert "No clean trusted resolver entry-point available" in result.stdout
	assert harness.calls() == []
	assert "PR_CLOSED=true" not in harness.env_lines()
	assert "REVIEW_CONFLICT_RESOLVE" not in result.stdout
