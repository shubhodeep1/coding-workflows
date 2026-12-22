#!/usr/bin/env python3
"""Review sandbox prepare-failure evidence reaches the job log (#11688).

When ``scripts/review_untrusted_sandbox.sh prepare-ephemeral`` fails, the
pool reviewer and the summariser send its stderr only to side logs
(``${PREVIOUS_REVIEWS_DIR}/*.log`` and ``${RUNTIME_DIR}/summariser_*.log``).
The ``Run reviewer models`` step then fails with ``reviewers_failed`` and the
job log never shows why the sandbox could not be prepared.

The failure-only step ``Show review sandbox prepare-failure evidence (failure
only)`` prints a filtered, command-neutralised tail of those side logs. These
tests run the step's real ``run:`` body against seeded logs, and pin that the
summariser's host refusal and the existing log tokens stay unchanged, so the
diagnostics never turn into an isolation bypass.

The step text is read without PyYAML so the checks run wherever bash exists.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"
SUMMARISER_SCRIPT = REPO_ROOT / "scripts" / "summarize_reviewer_consensus.sh"
REVIEWERS_SCRIPT = REPO_ROOT / "scripts" / "review_run_reviewers.sh"

STEP_NAME = "Show review sandbox prepare-failure evidence (failure only)"
PREV_STEP_NAME = "Run reviewer models"
NEXT_STEP_NAME = "Upload per-reviewer logs (always)"
FALLBACK_TEXT = "No review sandbox prepare-failure cause was found in the reviewer or summariser logs"
CAUSE_TEXT = "Review isolation requires Docker and Python"

_WORKFLOW_TEXT = WORKFLOW_PATH.read_text(encoding="utf-8")
_CODEX_AGENT_TEXT = _WORKFLOW_TEXT.split("\n  codex-agent:\n", 1)[1]


def _step_block(step_name: str) -> str:
	match = re.search(
		r"^      - name: [\"']?" + re.escape(step_name) + r"[\"']?\n(?P<body>(?:(?!      - ).*\n)*)",
		_CODEX_AGENT_TEXT,
		re.MULTILINE,
	)
	assert match, f"codex-agent step not found: {step_name}"
	return match.group("body")


def _step_run(step_name: str) -> str:
	lines = _step_block(step_name).split("\n")
	start = lines.index("        run: |") + 1
	body: list[str] = []
	for line in lines[start:]:
		if line and not line.startswith(" " * 10):
			break
		body.append(line[10:])
	return "\n".join(body).rstrip("\n") + "\n"


def _codex_agent_step_names() -> list[str]:
	return re.findall(r"^      - name: [\"']?(.+?)[\"']?\s*$", _CODEX_AGENT_TEXT, re.MULTILINE)


def _run_step(tmp_path: Path, extra_env: dict[str, str]) -> subprocess.CompletedProcess[str]:
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"HOME": str(tmp_path),
		"LC_ALL": "C",
		"PYTHONDONTWRITEBYTECODE": "1",
		"GIT_CONFIG_GLOBAL": os.devnull,
		"GIT_CONFIG_NOSYSTEM": "1",
		"GIT_CEILING_DIRECTORIES": str(tmp_path),
		**extra_env,
	}
	return subprocess.run(
		["bash", "-c", _step_run(STEP_NAME)],
		cwd=tmp_path,
		env=env,
		capture_output=True,
		text=True,
		timeout=60,
		check=False,
	)


def _seed_dirs(tmp_path: Path) -> tuple[Path, Path]:
	runtime_dir = tmp_path / "runtime"
	reviews_dir = runtime_dir / "previous_reviews"
	reviews_dir.mkdir(parents=True)
	return runtime_dir, reviews_dir


def _evidence_window(stdout: str) -> tuple[list[str], int, int, list[str]]:
	lines = stdout.splitlines()
	stop_idx = next(i for i, line in enumerate(lines) if line.startswith("::stop-commands::"))
	token = lines[stop_idx][len("::stop-commands::"):]
	assert re.fullmatch(r"[0-9a-f]{32}", token), token
	resume_idx = lines.index(f"::{token}::")
	assert resume_idx > stop_idx
	return lines, stop_idx, resume_idx, lines[stop_idx + 1:resume_idx]


def test_step_position_and_guards():
	names = _codex_agent_step_names()
	assert STEP_NAME in names
	idx = names.index(STEP_NAME)
	assert names[idx - 1] == PREV_STEP_NAME
	assert names[idx + 1] == NEXT_STEP_NAME
	assert "        id: reviewers\n" in _step_block(PREV_STEP_NAME)

	block = _step_block(STEP_NAME)
	if_line = next(line for line in block.splitlines() if line.startswith("        if: "))
	assert "failure()" in if_line
	assert "steps.reviewers.outcome == 'failure'" in if_line
	assert "        continue-on-error: true\n" in block
	assert "secrets." not in block
	assert "GH_TOKEN" not in block
	assert "GH_PAT" not in block
	assert not re.search(r"^        env:", block, re.MULTILINE)
	# Diagnostics only: the step must never write step outputs, env, or the
	# reviewers stage stderr file that feeds the heal fingerprint (#9533).
	run_body = _step_run(STEP_NAME)
	for forbidden in ("GITHUB_ENV", "GITHUB_OUTPUT", "reviewers_stage_stderr", "set -e\n", "set -euo"):
		assert forbidden not in run_body, forbidden


def test_surfaces_cause_and_neutralises_commands(tmp_path: Path):
	runtime_dir, reviews_dir = _seed_dirs(tmp_path)
	(runtime_dir / "summariser_pass1.log").write_text(
		f"  | ::error::{CAUSE_TEXT}\n"
		"::error::REVIEW_UTILITY_ISOLATION role=SUMMARISER engine=claude outcome=refused reason=sandbox_unavailable\n"
		"unrelated noise line about tokens and latency\n",
		encoding="utf-8",
	)
	(reviews_dir / "pass1_anthropic_claude-opus-5_5.log").write_text(
		f"::error::{CAUSE_TEXT}\n"
		"AI_ENGINE_FALLBACK role=PANEL_REVIEWER reason=sandbox_prepare_failed action=skip\n"
		"##[error]legacy command spoof Review sandbox\n",
		encoding="utf-8",
	)
	result = _run_step(
		tmp_path,
		{"RUNTIME_DIR": str(runtime_dir), "PREVIOUS_REVIEWS_DIR": str(reviews_dir)},
	)
	assert result.returncode == 0, result.stderr
	stdout = result.stdout
	assert CAUSE_TEXT in stdout
	assert "reason=sandbox_prepare_failed" in stdout
	assert "REVIEW_UTILITY_ISOLATION" in stdout
	assert "unrelated noise line" not in stdout
	assert FALLBACK_TEXT not in stdout

	lines, stop_idx, resume_idx, evidence = _evidence_window(stdout)
	assert evidence
	for line in evidence:
		assert not line.lstrip().startswith("::"), line
		assert "##[" not in line, line
		assert re.match(r"^[A-Za-z0-9._-]+\.log: ", line), line
	assert any(line.startswith("summariser_pass1.log: ") for line in evidence)
	assert any(line.startswith("pass1_anthropic_claude-opus-5_5.log: ") for line in evidence)
	group_idx = lines.index("::group::Review sandbox prepare-failure evidence")
	endgroup_idx = lines.index("::endgroup::")
	assert group_idx < stop_idx < resume_idx < endgroup_idx


def test_no_match_prints_fallback(tmp_path: Path):
	runtime_dir, reviews_dir = _seed_dirs(tmp_path)
	(reviews_dir / "empty.log").write_text("", encoding="utf-8")
	(reviews_dir / "noise.log").write_text("nothing relevant here\n", encoding="utf-8")
	for extra_env in (
		{"RUNTIME_DIR": str(runtime_dir), "PREVIOUS_REVIEWS_DIR": str(reviews_dir)},
		{"RUNTIME_DIR": str(tmp_path / "missing"), "PREVIOUS_REVIEWS_DIR": str(tmp_path / "missing2")},
		{},
	):
		result = _run_step(tmp_path, extra_env)
		assert result.returncode == 0, result.stderr
		assert FALLBACK_TEXT in result.stdout
		assert "::stop-commands::" not in result.stdout
		assert "::group::" not in result.stdout


def test_line_truncation_and_control_chars(tmp_path: Path):
	runtime_dir, reviews_dir = _seed_dirs(tmp_path)
	long_line = "::error::Review sandbox \r\x1b[2K" + ("x" * 2000) + "\n"
	(reviews_dir / "pass1_slot.log").write_text(long_line, encoding="utf-8")
	result = _run_step(
		tmp_path,
		{"RUNTIME_DIR": str(runtime_dir), "PREVIOUS_REVIEWS_DIR": str(reviews_dir)},
	)
	assert result.returncode == 0, result.stderr
	_, _, _, evidence = _evidence_window(result.stdout)
	assert len(evidence) == 1
	prefix = "pass1_slot.log: "
	assert evidence[0].startswith(prefix)
	assert len(evidence[0]) - len(prefix) <= 500
	assert not re.search(r"[\x00-\x08\x0b-\x1f\x7f]", evidence[0])


def test_per_file_line_cap(tmp_path: Path):
	runtime_dir, reviews_dir = _seed_dirs(tmp_path)
	(reviews_dir / "pass1_flood.log").write_text(
		"".join(f"::warning::Review sandbox flood {i}\n" for i in range(100)),
		encoding="utf-8",
	)
	result = _run_step(
		tmp_path,
		{"RUNTIME_DIR": str(runtime_dir), "PREVIOUS_REVIEWS_DIR": str(reviews_dir)},
	)
	assert result.returncode == 0, result.stderr
	_, _, _, evidence = _evidence_window(result.stdout)
	assert len(evidence) == 20
	assert evidence[-1].endswith("flood 99")


def test_isolation_guards_unchanged():
	summariser = SUMMARISER_SCRIPT.read_text(encoding="utf-8")
	assert 'SUMMARISER_ISOLATION_MAX_ATTEMPTS="${SUMMARISER_ISOLATION_MAX_ATTEMPTS:-3}"' in summariser
	assert "SUMMARISER_ISOLATION_REFUSED_RC=77" in summariser
	assert "REVIEW_UTILITY_ISOLATION role=SUMMARISER" in summariser
	refusal = summariser.split("refusing to run on the host", 1)
	assert len(refusal) == 2
	# The hard-fail must still exit 1 inside the same block (before its `fi`).
	refusal_block = refusal[1].split("\n\t\tfi", 1)[0]
	assert re.search(r"\n\s*exit 1\s*$", refusal_block), refusal_block

	reviewers = REVIEWERS_SCRIPT.read_text(encoding="utf-8")
	assert "AI_ENGINE_FALLBACK role=PANEL_REVIEWER reason=${pool_skip_reason}" in reviewers
	assert 'pool_skip_reason="sandbox_prepare_failed"' in reviewers
	assert "REVIEWER_POOL" in reviewers
