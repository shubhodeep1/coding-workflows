#!/usr/bin/env python3
"""Contract for the IMPLEMENT_PREFLIGHT_GUARD reason line (#12503).

scripts/implement_step_preflight_destructive_guard.sh is the body of the
implement "Preflight destructive-commit guard" step. Runs 52055742939 and
52055542720 failed in that step without a machine-readable reason. Every
non-zero exit now prints exactly one stdout line

	IMPLEMENT_PREFLIGHT_GUARD outcome=rejected reason=<token>

immediately before it exits, with a literal token from a fixed set. A sibling
collector parses that exact format, so these checks pin it: the keys, their
order, single spaces, no expansions, and one line per exit.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "implement_step_preflight_destructive_guard.sh"
PREFIX = "IMPLEMENT_PREFLIGHT_GUARD"

ALLOWED_REASONS = frozenset(
	{
		"canonical_delete",
		"bulk_delete",
		"ledger_missing",
		"base_missing",
		"ledger_invalid",
		"automation_path",
		"heal_scope_empty",
		"out_of_scope",
		"heal_scope_error",
	}
)

EXPECTED_REASON_ORDER = [
	"canonical_delete",
	"bulk_delete",
	"ledger_missing",
	"base_missing",
	"ledger_invalid",
	"base_missing",
	"automation_path",
	"heal_scope_empty",
	"out_of_scope",
	"heal_scope_error",
]

LINE_RE = re.compile(r'^(\s*)echo "IMPLEMENT_PREFLIGHT_GUARD outcome=rejected reason=([a-z][a-z0-9_]*)"$')
NONZERO_EXIT_RE = re.compile(r"^(\s*)exit\s+(?!0\b)\S+")
SCRUBBED_ENV_KEYS = (
	"GIT_DIR",
	"GIT_WORK_TREE",
	"GIT_INDEX_FILE",
	"GIT_COMMON_DIR",
	"GIT_OBJECT_DIRECTORY",
	"GIT_ALTERNATE_OBJECT_DIRECTORIES",
	"BASH_ENV",
	"ENV",
	"WORKSPACE_PATH",
	"STAGED_SUPPORT_LEDGER",
	"STAGED_SUPPORT_BASE_DIR",
	"STAGED_SUPPORT_EDITOR_HEAD_LEDGER",
	"IMPLEMENT_STAGED_SUPPORT_RUN_DIR",
	"FETCHED_MANIFEST",
	"ALLOW_WORKFLOW_EDITS",
	"ALLOW_BULK_DELETE",
	"UNBLOCK_BULK_DELETE_OVERRIDE",
	"UNBLOCK_BULK_DELETE_PATHS",
	"HEAL_ROUTE",
	"SERENA_PROJECT_PREEXISTED",
	"SERENA_PROJECT_BOOTSTRAP_HASH",
)


def _script_lines() -> list[str]:
	return SCRIPT_PATH.read_text(encoding="utf-8").splitlines()


def _nonzero_exit_indexes(lines: list[str]) -> list[int]:
	indexes = []
	for index, line in enumerate(lines):
		if line.lstrip().startswith("#"):
			continue
		if NONZERO_EXIT_RE.match(line):
			indexes.append(index)
	return indexes


def _previous_code_line(lines: list[str], index: int) -> str:
	for candidate in range(index - 1, -1, -1):
		if lines[candidate].strip():
			return lines[candidate]
	return ""


def _reason_tokens(lines: list[str]) -> list[str]:
	tokens = []
	for line in lines:
		match = LINE_RE.match(line)
		if match:
			tokens.append(match.group(2))
	return tokens


def test_every_nonzero_exit_is_preceded_by_reason_line() -> None:
	lines = _script_lines()
	exits = _nonzero_exit_indexes(lines)
	assert exits, "expected the preflight guard to have non-zero exits"
	for index in exits:
		previous = _previous_code_line(lines, index)
		match = LINE_RE.match(previous)
		assert match, f"line {index + 1}: non-zero exit without a preceding {PREFIX} reason line (got {previous!r})"
		exit_indent = NONZERO_EXIT_RE.match(lines[index]).group(1)
		assert match.group(1) == exit_indent, f"line {index + 1}: reason line is not in the same branch as the exit"


def test_reason_tokens_are_in_allowed_set_and_order() -> None:
	lines = _script_lines()
	tokens = _reason_tokens(lines)
	assert tokens == EXPECTED_REASON_ORDER
	assert set(tokens) <= ALLOWED_REASONS
	code_lines = [line for line in lines if not line.lstrip().startswith("#")]
	prefixed = [line for line in code_lines if f"{PREFIX} " in line]
	assert len(prefixed) == len(_nonzero_exit_indexes(lines)) == len(EXPECTED_REASON_ORDER)


def test_reason_line_has_no_expansion_or_extra_fields() -> None:
	for line in _script_lines():
		if line.lstrip().startswith("#") or f"{PREFIX} " not in line:
			continue
		assert "$" not in line, line
		assert "`" not in line, line
		assert ">&2" not in line, line
		match = LINE_RE.match(line)
		assert match, line
		payload = line.strip()[len('echo "'):-1]
		assert payload.split(" ") == [PREFIX, "outcome=rejected", f"reason={match.group(2)}"]


def test_existing_lines_are_unchanged() -> None:
	text = SCRIPT_PATH.read_text(encoding="utf-8")
	for expected in (
		'echo "IMPLEMENT_AUTOMATION_PATH_GUARD mode=check outcome=rejected reason=${automation_reason} issue=${ISSUE_NUMBER} count=${automation_count}"',
		'echo "IMPLEMENT_AUTOMATION_PATH_GUARD mode=check outcome=granted issue=${ISSUE_NUMBER} count=0"',
		'echo "::error::IMPLEMENT_STAGED_SUPPORT_LEDGER_MISSING path=${STAGED_SUPPORT_LEDGER:-<unset>}; refusing preflight without the staged-support inventory."',
		"echo '::error::Verified heal scope is empty; refusing scope check.' >&2",
	):
		assert text.count(expected) == 1, expected
	assert text.endswith("\n") and not text.endswith("\n\n")


def _scratch_env(home: Path, extra: dict[str, str]) -> dict[str, str]:
	env = os.environ.copy()
	for key in SCRUBBED_ENV_KEYS:
		env.pop(key, None)
	env.update(
		{
			"HOME": str(home),
			"GIT_CONFIG_NOSYSTEM": "1",
			"GIT_AUTHOR_NAME": "tests",
			"GIT_AUTHOR_EMAIL": "tests@example.com",
			"GIT_COMMITTER_NAME": "tests",
			"GIT_COMMITTER_EMAIL": "tests@example.com",
		}
	)
	env.update(extra)
	return env


def _git(args: list[str], *, cwd: Path, env: dict[str, str]) -> None:
	subprocess.run(["git", *args], cwd=str(cwd), env=env, check=True, capture_output=True, text=True)


def _bootstrap_repo(repo_dir: Path, env: dict[str, str]) -> None:
	repo_dir.mkdir(parents=True, exist_ok=True)
	_git(["init", "-q"], cwd=repo_dir, env=env)
	(repo_dir / "README.md").write_text("test\n", encoding="utf-8")
	_git(["add", "README.md"], cwd=repo_dir, env=env)
	_git(["commit", "-q", "-m", "init"], cwd=repo_dir, env=env)


def _run_guard(repo_dir: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
	run_env = dict(env)
	run_env["PWD"] = str(repo_dir)
	return subprocess.run(
		["bash", str(SCRIPT_PATH)],
		cwd=str(repo_dir),
		env=run_env,
		text=True,
		capture_output=True,
		timeout=60,
		check=False,
	)


def _prefixed_stdout(proc: subprocess.CompletedProcess[str]) -> list[str]:
	return [line for line in proc.stdout.splitlines() if line.startswith(f"{PREFIX} ")]


def test_ledger_missing_branch_prints_exact_reason_line() -> None:
	with tempfile.TemporaryDirectory(prefix="test_preflight_reason_ledger_") as td:
		root = Path(td)
		home = root / "home"
		home.mkdir()
		github_output = root / "github_output.txt"
		env = _scratch_env(
			home,
			{
				"GITHUB_OUTPUT": str(github_output),
				"GITHUB_REPOSITORY": "shubhodeep1/coding-workflows",
			},
		)
		repo_dir = root / "repo"
		_bootstrap_repo(repo_dir, env)
		proc = _run_guard(repo_dir, env)
		assert proc.returncode == 1, proc.stdout + proc.stderr
		assert _prefixed_stdout(proc) == [f"{PREFIX} outcome=rejected reason=ledger_missing"]
		assert "staged_support_rebase_conflict=true" in github_output.read_text(encoding="utf-8")


def test_canonical_delete_branch_prints_exact_reason_line() -> None:
	with tempfile.TemporaryDirectory(prefix="test_preflight_reason_canonical_") as td:
		root = Path(td)
		home = root / "home"
		home.mkdir()
		github_output = root / "github_output.txt"
		fetched_manifest = root / "fetched_manifest.txt"
		fetched_manifest.write_text("", encoding="utf-8")
		env = _scratch_env(
			home,
			{
				"GITHUB_OUTPUT": str(github_output),
				"GITHUB_REPOSITORY": "owner/repo",
				"FETCHED_MANIFEST": str(fetched_manifest),
				"ALLOW_WORKFLOW_EDITS": "false",
				"ALLOW_BULK_DELETE": "false",
			},
		)
		repo_dir = root / "repo"
		_bootstrap_repo(repo_dir, env)
		(repo_dir / "agents.md").write_text("canonical\n", encoding="utf-8")
		_git(["add", "agents.md"], cwd=repo_dir, env=env)
		_git(["commit", "-q", "-m", "add canonical source"], cwd=repo_dir, env=env)
		(repo_dir / "agents.md").unlink()
		proc = _run_guard(repo_dir, env)
		assert proc.returncode != 0, proc.stdout + proc.stderr
		assert _prefixed_stdout(proc) == [f"{PREFIX} outcome=rejected reason=canonical_delete"]
		assert "destructive_commit_blocked=canonical-source" in github_output.read_text(encoding="utf-8")


if __name__ == "__main__":
	import pytest

	sys.exit(pytest.main([__file__, "-q"]))
