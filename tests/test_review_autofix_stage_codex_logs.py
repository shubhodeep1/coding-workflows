#!/usr/bin/env python3
"""Tests for scripts/review_autofix_step_stage_codex_logs.sh staging of
resolver_provenance_report.txt behind
REVIEW_AUTOFIX_STAGE_PROVENANCE_REPORT_ENABLED (Refs #10412)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "review_autofix_step_stage_codex_logs.sh"
REPORT = "resolver_provenance_report.txt"
FLAG = "REVIEW_AUTOFIX_STAGE_PROVENANCE_REPORT_ENABLED"
REPORT_BYTES = b"provenance: attempt=1 reason=unexpected_path\n\xe2\x9c\x93 line two\n"


def _run(tmp_path: Path, flag: str | None = None, write_report: bool = True) -> tuple[subprocess.CompletedProcess, Path, Path]:
	runtime = tmp_path / "runtime"
	runtime.mkdir()
	(runtime / "editor_summary.txt").write_text("editor summary\n", encoding="utf-8")
	if write_report:
		(runtime / REPORT).write_bytes(REPORT_BYTES)
	runner_temp = tmp_path / "rt"
	runner_temp.mkdir()
	home = tmp_path / "home"
	home.mkdir()
	codex_home = tmp_path / "codex_home"
	codex_home.mkdir()
	github_env = tmp_path / "github_env"
	github_env.write_text("", encoding="utf-8")
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"RUNNER_TEMP": str(runner_temp),
		"RUNTIME_DIR": str(runtime),
		"GITHUB_ENV": str(github_env),
		"HOME": str(home),
		"CODEX_HOME": str(codex_home),
	}
	if flag is not None:
		env[FLAG] = flag
	result = subprocess.run(
		["bash", str(SCRIPT)],
		env=env,
		capture_output=True,
		text=True,
		check=False,
	)
	stage_runtime = runner_temp / "codex-review-autofix-failure-logs" / "runtime"
	return result, stage_runtime, github_env


def test_provenance_report_is_staged_when_flag_unset(tmp_path: Path) -> None:
	result, stage_runtime, _ = _run(tmp_path)
	assert result.returncode == 0, result.stderr
	assert (stage_runtime / REPORT).read_bytes() == REPORT_BYTES
	assert (stage_runtime / "editor_summary.txt").is_file()
	assert "::warning::" not in result.stdout


@pytest.mark.parametrize("flag", ["", "true", "TRUE", "True"])
def test_provenance_report_is_staged_when_flag_true_any_case(tmp_path: Path, flag: str) -> None:
	result, stage_runtime, _ = _run(tmp_path, flag=flag)
	assert result.returncode == 0, result.stderr
	assert (stage_runtime / REPORT).read_bytes() == REPORT_BYTES
	assert "::warning::" not in result.stdout


@pytest.mark.parametrize("flag", ["false", "FALSE"])
def test_provenance_report_not_staged_when_flag_false(tmp_path: Path, flag: str) -> None:
	result, stage_runtime, _ = _run(tmp_path, flag=flag)
	assert result.returncode == 0, result.stderr
	assert not (stage_runtime / REPORT).exists()
	assert (stage_runtime / "editor_summary.txt").is_file()
	assert "::warning::" not in result.stdout


def test_invalid_flag_value_disables_and_warns(tmp_path: Path) -> None:
	result, stage_runtime, _ = _run(tmp_path, flag="yes")
	assert result.returncode == 0, result.stderr
	assert not (stage_runtime / REPORT).exists()
	assert (stage_runtime / "editor_summary.txt").is_file()
	assert f"::warning::{FLAG}=yes is not true/false" in result.stdout


def test_invalid_flag_value_warning_is_sanitised(tmp_path: Path) -> None:
	result, stage_runtime, _ = _run(tmp_path, flag="x" * 100 + "\n::error::injected")
	assert result.returncode == 0, result.stderr
	assert not (stage_runtime / REPORT).exists()
	warning_lines = [line for line in result.stdout.splitlines() if line.startswith(f"::warning::{FLAG}=")]
	assert len(warning_lines) == 1
	assert f"::warning::{FLAG}={'x' * 64} is not true/false" in warning_lines[0]
	assert "::error::" not in result.stdout


def test_missing_provenance_report_is_skipped(tmp_path: Path) -> None:
	result, stage_runtime, github_env = _run(tmp_path, write_report=False)
	assert result.returncode == 0, result.stderr
	assert not (stage_runtime / REPORT).exists()
	assert (stage_runtime / "editor_summary.txt").is_file()
	assert "CODEX_REVIEW_AUTOFIX_FAILURE_LOG_DIR=" in github_env.read_text(encoding="utf-8")


def test_symlinked_provenance_report_is_not_staged(tmp_path: Path) -> None:
	outside = tmp_path / "outside_secret.txt"
	outside.write_text("runner-only content\n", encoding="utf-8")
	runtime = tmp_path / "runtime"
	runtime.mkdir()
	(runtime / REPORT).symlink_to(outside)
	# _run creates RUNTIME_DIR itself; pre-create and reuse it here instead.
	runner_temp = tmp_path / "rt"
	runner_temp.mkdir()
	for name in ("home", "codex_home"):
		(tmp_path / name).mkdir()
	github_env = tmp_path / "github_env"
	github_env.write_text("", encoding="utf-8")
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"RUNNER_TEMP": str(runner_temp),
		"RUNTIME_DIR": str(runtime),
		"GITHUB_ENV": str(github_env),
		"HOME": str(tmp_path / "home"),
		"CODEX_HOME": str(tmp_path / "codex_home"),
	}
	result = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	stage_runtime = runner_temp / "codex-review-autofix-failure-logs" / "runtime"
	assert not (stage_runtime / REPORT).exists()
	assert "CODEX_REVIEW_AUTOFIX_FAILURE_LOG_DIR=" in github_env.read_text(encoding="utf-8")


def test_stages_resolver_provenance_report(tmp_path: Path) -> None:
	"""Plan acceptance (#10412): the report reaches the failure-log artifact."""
	result, stage_runtime, github_env = _run(tmp_path)
	assert result.returncode == 0, result.stderr
	assert (stage_runtime / REPORT).read_bytes() == REPORT_BYTES
	stage_dir = tmp_path / "rt" / "codex-review-autofix-failure-logs"
	assert f"CODEX_REVIEW_AUTOFIX_FAILURE_LOG_DIR={stage_dir}" in github_env.read_text(encoding="utf-8")


def test_missing_resolver_provenance_report_still_exits_zero(tmp_path: Path) -> None:
	"""Plan acceptance (#10412): no report means nothing staged and exit 0."""
	result, stage_runtime, _ = _run(tmp_path, write_report=False)
	assert result.returncode == 0, result.stderr
	assert not (stage_runtime / REPORT).exists()
	assert (stage_runtime / "editor_summary.txt").is_file()


def test_allowlist_matches_resolver_report_default_basename() -> None:
	"""The resolver's default report name and the staged name must not drift,
	and the resolver must still echo its per-file provenance lines (which run
	before the terminal ::error:: line)."""
	resolver = (REPO_ROOT / "scripts" / "review_conflict_resolve.sh").read_text(encoding="utf-8")
	stager = SCRIPT.read_text(encoding="utf-8")
	assert "RESOLVER_PROVENANCE_REPORT_FILE:-${RUNTIME_DIR}/" + REPORT in resolver
	assert '"Resolver provenance: "*) printf' in resolver
	terminal_error = "region(s) matching neither side of the conflict; aborting [ai-merge-resolve] commit."
	assert terminal_error in resolver
	assert resolver.index('"Resolver provenance: "*) printf') < resolver.index(terminal_error)
	assert '"${RUNTIME_DIR}/' + REPORT + '"' in stager
