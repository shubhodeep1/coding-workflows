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
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from review_autofix_step_scripts import expanded_review_autofix_text  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"
SUMMARISER_SCRIPT = REPO_ROOT / "scripts" / "summarize_reviewer_consensus.sh"
REVIEWERS_SCRIPT = REPO_ROOT / "scripts" / "review_run_reviewers.sh"

STEP_NAME = "Show review sandbox prepare-failure evidence (failure only)"
PREV_STEP_NAME = "Run reviewer models"
NEXT_STEP_NAME = "Upload per-reviewer logs (always)"
SANDBOX_SCRIPT = REPO_ROOT / "scripts" / "review_untrusted_sandbox.sh"

FALLBACK_TEXT = "No review sandbox prepare-failure cause was found in the reviewer or summariser logs"
HINT_TEXT = "The logs record a review sandbox prepare failure but no line names its cause"
NO_TOKEN_TEXT = "evidence lines were found but are not printed"
CAUSE_TEXT = "Review isolation requires Docker and Python"
POOL_SKIP_LINE = "AI_ENGINE_FALLBACK role=PANEL_REVIEWER reason=sandbox_prepare_failed action=skip\n"

# The step body lives in scripts/ (#12447); read the workflow with it inlined.
_WORKFLOW_TEXT = expanded_review_autofix_text()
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
	# #12447: the body is a step script, whose contract requires a leading
	# `set -euo pipefail`; the step shell is `bash -e` already, so the options
	# match the inline step. Check the moved body after that line.
	step_script_prefix = "set -euo pipefail\nset -uo pipefail\n"
	assert run_body.startswith(step_script_prefix), run_body[:80]
	run_body = run_body[len("set -euo pipefail\n"):]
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
	# A real cause line was shown, so no silent-cause hint.
	assert HINT_TEXT not in stdout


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
		# No sandbox failure is recorded, so no sandbox cause is suggested.
		assert HINT_TEXT not in result.stdout
		assert "likely silent causes" not in result.stdout


def test_build_failure_marker_is_a_cause(tmp_path: Path):
	runtime_dir, reviews_dir = _seed_dirs(tmp_path)
	(reviews_dir / "pass1_anthropic_claude-opus-5_5.log").write_text(
		"ERROR: failed to solve: error getting credentials\n"
		"REVIEW_SANDBOX_BUILD attempt=1 outcome=fail rc=1\n"
		"Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?\n"
		+ POOL_SKIP_LINE,
		encoding="utf-8",
	)
	result = _run_step(
		tmp_path,
		{"RUNTIME_DIR": str(runtime_dir), "PREVIOUS_REVIEWS_DIR": str(reviews_dir)},
	)
	assert result.returncode == 0, result.stderr
	_, _, _, evidence = _evidence_window(result.stdout)
	assert any("REVIEW_SANDBOX_BUILD attempt=1 outcome=fail rc=1" in line for line in evidence)
	assert any("Cannot connect to the Docker daemon" in line for line in evidence)
	assert HINT_TEXT not in result.stdout
	assert FALLBACK_TEXT not in result.stdout


def test_non_sandbox_failure_gets_neutral_group_title(tmp_path: Path):
	runtime_dir, reviews_dir = _seed_dirs(tmp_path)
	(reviews_dir / "pass1_openai_gpt-6-luna.log").write_text(
		"::warning::reviewer model returned an empty response\n"
		"AI_ENGINE_FALLBACK role=PANEL_REVIEWER reason=capacity action=fallback\n",
		encoding="utf-8",
	)
	result = _run_step(
		tmp_path,
		{"RUNTIME_DIR": str(runtime_dir), "PREVIOUS_REVIEWS_DIR": str(reviews_dir)},
	)
	assert result.returncode == 0, result.stderr
	lines, stop_idx, _, evidence = _evidence_window(result.stdout)
	assert len(evidence) == 2
	group_lines = [line for line in lines if line.startswith("::group::")]
	assert len(group_lines) == 1 and lines.index(group_lines[0]) < stop_idx
	assert "Review sandbox prepare-failure evidence" not in result.stdout
	assert "no review sandbox prepare failure recorded" in group_lines[0]
	assert HINT_TEXT not in result.stdout


def test_capitalised_disk_full_is_a_cause(tmp_path: Path):
	runtime_dir, reviews_dir = _seed_dirs(tmp_path)
	(reviews_dir / "pass1_anthropic_claude-opus-5_5.log").write_text(
		"OSError: [Errno 28] No space left on device\n" + POOL_SKIP_LINE,
		encoding="utf-8",
	)
	result = _run_step(
		tmp_path,
		{"RUNTIME_DIR": str(runtime_dir), "PREVIOUS_REVIEWS_DIR": str(reviews_dir)},
	)
	assert result.returncode == 0, result.stderr
	lines, _, _, evidence = _evidence_window(result.stdout)
	assert any("No space left on device" in line for line in evidence)
	assert "::group::Review sandbox prepare-failure evidence" in lines
	assert HINT_TEXT not in result.stdout


def test_status_lines_only_print_silent_cause_hint(tmp_path: Path):
	runtime_dir, reviews_dir = _seed_dirs(tmp_path)
	(runtime_dir / "summariser_pass1.log").write_text(
		"::error::REVIEW_UTILITY_ISOLATION role=SUMMARISER engine=claude outcome=refused reason=sandbox_unavailable\n",
		encoding="utf-8",
	)
	(reviews_dir / "pass1_anthropic_claude-opus-5_5.log").write_text(POOL_SKIP_LINE, encoding="utf-8")
	result = _run_step(
		tmp_path,
		{"RUNTIME_DIR": str(runtime_dir), "PREVIOUS_REVIEWS_DIR": str(reviews_dir)},
	)
	assert result.returncode == 0, result.stderr
	lines, _, resume_idx, evidence = _evidence_window(result.stdout)
	assert len(evidence) == 2
	hint_lines = [i for i, line in enumerate(lines) if line.startswith(HINT_TEXT)]
	assert len(hint_lines) == 1 and hint_lines[0] > resume_idx, result.stdout
	assert "likely silent causes" in lines[hint_lines[0]]
	assert "::" not in lines[hint_lines[0]].split("likely silent causes", 1)[1]
	assert FALLBACK_TEXT not in result.stdout


def test_token_failure_is_reported_not_as_no_cause(tmp_path: Path):
	runtime_dir, reviews_dir = _seed_dirs(tmp_path)
	(reviews_dir / "pass1_slot.log").write_text(f"::error::{CAUSE_TEXT}\n" + POOL_SKIP_LINE, encoding="utf-8")
	# An exported bash function stands in for a failing `od` (works even
	# when the temp directory is mounted noexec).
	result = _run_step(
		tmp_path,
		{
			"RUNTIME_DIR": str(runtime_dir),
			"PREVIOUS_REVIEWS_DIR": str(reviews_dir),
			"BASH_FUNC_od%%": "() { return 1; }",
		},
	)
	assert result.returncode == 0, result.stderr
	assert NO_TOKEN_TEXT in result.stdout
	assert FALLBACK_TEXT not in result.stdout
	assert CAUSE_TEXT not in result.stdout
	assert "::stop-commands::" not in result.stdout


def test_real_prepare_failure_reaches_job_log(tmp_path: Path):
	"""Drive the real prepare-ephemeral with no docker on PATH, route its
	stderr the way both producers do, and check the step shows the cause."""
	bash = shutil.which("bash")
	assert bash
	empty_bin = tmp_path / "emptybin"
	empty_bin.mkdir()
	prepare = subprocess.run(
		[bash, str(SANDBOX_SCRIPT), "prepare-ephemeral", "claude"],
		cwd=tmp_path,
		env={"PATH": str(empty_bin), "HOME": str(tmp_path), "GITHUB_WORKSPACE": str(tmp_path)},
		capture_output=True,
		text=True,
		timeout=60,
		check=False,
	)
	assert prepare.returncode == 1, prepare.stderr
	assert f"::error::{CAUSE_TEXT}" in prepare.stderr

	runtime_dir, reviews_dir = _seed_dirs(tmp_path)
	# Pool reviewer: `prepare-ephemeral claude 2>>"${log_file}"`, then pool_log.
	(reviews_dir / "pass1_anthropic_claude-opus-5_5.log").write_text(prepare.stderr + POOL_SKIP_LINE, encoding="utf-8")
	# Summariser: prepare stderr into the attempt stderr, whose tail lands in
	# summariser_<prefix>.log with a "  | " prefix, then the refusal line.
	(runtime_dir / "summariser_pass1.log").write_text(
		"----- attempt 1 stderr tail -n 40 -----\n"
		+ "".join(f"  | {line}\n" for line in prepare.stderr.splitlines())
		+ "::error::REVIEW_UTILITY_ISOLATION role=SUMMARISER engine=claude outcome=refused reason=sandbox_unavailable\n",
		encoding="utf-8",
	)
	result = _run_step(
		tmp_path,
		{"RUNTIME_DIR": str(runtime_dir), "PREVIOUS_REVIEWS_DIR": str(reviews_dir)},
	)
	assert result.returncode == 0, result.stderr
	_, _, _, evidence = _evidence_window(result.stdout)
	assert any(line.startswith("summariser_pass1.log: ") and CAUSE_TEXT in line for line in evidence)
	assert any(line.startswith("pass1_anthropic_claude-opus-5_5.log: ") and CAUSE_TEXT in line for line in evidence)
	assert HINT_TEXT not in result.stdout


def test_producers_still_route_prepare_stderr_to_scanned_logs():
	"""The step reads ${PREVIOUS_REVIEWS_DIR}/*.log and ${RUNTIME_DIR}/summariser_*.log;
	pin that the prepare stderr still lands there."""
	reviewers = REVIEWERS_SCRIPT.read_text(encoding="utf-8")
	assert 'local log_file="${PREVIOUS_REVIEWS_DIR}/${output_prefix}_${safe_name}.log"' in reviewers
	assert 'bash "${pool_sandbox_sh}" prepare-ephemeral claude 2>>"${log_file}")"' in reviewers
	assert "printf '%s\\n' \"$*\" | tee -a \"${log_file}\" >&2" in reviewers

	summariser = SUMMARISER_SCRIPT.read_text(encoding="utf-8")
	assert 'log_file="${RUNTIME_DIR}/summariser_${PREFIX}.log"' in summariser
	assert 'prepare-ephemeral "${sandbox_engine}" 2>>"${attempt_err}")"' in summariser
	assert 'summariser_run_attempt "${tmp_stdout}" "${tmp_stderr}"' in summariser
	assert "tail -n 40 \"${tmp_stderr}\" 2>/dev/null | sed 's/^/  | /'" in summariser

	sandbox = SANDBOX_SCRIPT.read_text(encoding="utf-8")
	assert f"echo '::error::{CAUSE_TEXT}' >&2" in sandbox
	assert 'echo "REVIEW_SANDBOX_BUILD attempt=${attempt} outcome=fail rc=${rc}" >&2' in sandbox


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
