#!/usr/bin/env python3
"""Tests for "Surface Claude isolation stderr on implement failure" (#11014).

claude_run keeps the isolation helper's stderr in
``${RUNNER_TEMP}/claude-run-*/stderr-<account>.txt`` and logs none of it when
a run crashes. This failure-only step in implement.yml prints the
CODEX_ISOLATION lines from those files, sanitised and capped, so a rejected
workspace transfer names its cause in the job log.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
IMPLEMENT_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "implement.yml"
STEP_NAME = "Surface Claude isolation stderr on implement failure"
REJECTION = "::error::CODEX_ISOLATION transfer rejected: symlink result is not transferred: frontend/x"


def _workflow_text() -> str:
	return IMPLEMENT_WORKFLOW.read_text(encoding="utf-8")


def _workflow_step(workflow_text: str, step_name: str) -> str:
	marker = f"      - name: {step_name}\n"
	start = workflow_text.find(marker)
	assert start != -1, f"missing workflow step: {step_name}"
	end = workflow_text.find("\n      - name:", start + len(marker))
	block = workflow_text[start:] if end == -1 else workflow_text[start:end]
	# Drop the comment block that introduces the following step.
	lines = block.splitlines(keepends=True)
	while lines and lines[-1].lstrip().startswith("#"):
		lines.pop()
	return "".join(lines)


def _step_run_body(step: str) -> str:
	body = step.split("        run: |\n", 1)[1]
	return "".join(
		line[10:] if line.startswith("          ") else line.lstrip(" ")
		for line in body.splitlines(keepends=True)
	)


def _clean_env(**extra: str) -> dict[str, str]:
	environment = {
		key: value
		for key, value in os.environ.items()
		if not key.startswith("GIT_") and key not in ("BASH_ENV", "ENV", "RUNNER_TEMP")
	}
	environment.update(extra)
	return environment


def _run(runner_temp: Path) -> subprocess.CompletedProcess[str]:
	body_file = runner_temp.parent / "body.sh"
	body_file.write_text(
		_step_run_body(_workflow_step(_workflow_text(), STEP_NAME)), encoding="utf-8"
	)
	return subprocess.run(
		["bash", "--noprofile", "--norc", "-eo", "pipefail", str(body_file)],
		cwd=runner_temp.parent,
		env=_clean_env(RUNNER_TEMP=str(runner_temp)),
		capture_output=True,
		text=True,
		check=False,
		timeout=60,
	)


def _runner_temp(tmp_path: Path) -> Path:
	# pytest's tmp_path is cleaned up by pytest, so no scratch dir leaks.
	runner_temp = tmp_path / "runner-temp"
	runner_temp.mkdir()
	return runner_temp


def _payloads(stdout: str) -> list[str]:
	return [
		line.split(" line=", 1)[1]
		for line in stdout.splitlines()
		if line.startswith("CLAUDE_POOL isolation_stderr run_dir=")
	]


def test_step_is_failure_only_and_follows_implement_run() -> None:
	text = _workflow_text()
	run_idx = text.index("      - name: Run Codex implementation\n")
	step_idx = text.index(f"      - name: {STEP_NAME}\n")
	hook_idx = text.index("      - name: Run workspace after_run hook\n")
	assert run_idx < step_idx < hook_idx
	between = text[run_idx + 1:step_idx]
	assert between.count("\n      - name:") == 0, "step must directly follow implement_run"
	step = _workflow_step(text, STEP_NAME)
	assert "        if: failure() && steps.implement_run.outcome == 'failure'\n" in step
	assert "        continue-on-error: true\n" in step
	assert "${{" not in step
	assert "        env:" not in step
	assert "        id:" not in step


def test_prints_sanitised_isolation_lines_and_crash_detail(tmp_path: Path) -> None:
	runner_temp = _runner_temp(tmp_path)
	run_dir = runner_temp / "claude-run-test"
	run_dir.mkdir()
	long_line = "CODEX_ISOLATION " + "x" * 400
	(run_dir / "stderr-PERSONAL3.txt").write_text(
		"\n".join([
			"heartbeat: still running",
			REJECTION,
			"::error::CODEX_ISOLATION workspace transfer rejected; no host file was changed.",
			long_line,
			"\x1b[31m\tCODEX_ISOLATION with\tescape\x07 chars",
		]) + "\n",
		encoding="utf-8",
	)
	result = _run(runner_temp)
	assert result.returncode == 0, result.stderr
	out = result.stdout
	assert "transfer rejected: symlink result is not transferred: frontend/x" in out
	for line in out.splitlines():
		assert not line.startswith("::"), line
		assert "\x1b" not in line and "\x07" not in line and "\t" not in line
	assert "heartbeat" not in out
	payloads = _payloads(out)
	assert len(payloads) == 4
	assert all(len(payload) <= 300 for payload in payloads)
	assert all(not payload.startswith("::") for payload in payloads)
	assert (
		"CLAUDE_POOL crash_detail role=IMPLEMENT account=PERSONAL3 exit_code=unknown "
		"source=implement_workflow_step run_dir=claude-run-test isolation_lines=4"
	) in out
	assert "isolation_stderr none" not in out


def test_symlinked_files_and_dirs_are_skipped(tmp_path: Path) -> None:
	runner_temp = _runner_temp(tmp_path)
	outside = runner_temp.parent / "outside"
	outside.mkdir()
	secret = outside / "secret.txt"
	secret.write_text("CODEX_ISOLATION SECRET_MARKER\n", encoding="utf-8")
	run_dir = runner_temp / "claude-run-real"
	run_dir.mkdir()
	(run_dir / "stderr-EVIL.txt").symlink_to(secret)
	(runner_temp / "claude-run-linked").symlink_to(outside, target_is_directory=True)
	(outside / "stderr-LINKED.txt").write_text("CODEX_ISOLATION SECRET_MARKER\n", encoding="utf-8")
	result = _run(runner_temp)
	assert result.returncode == 0, result.stderr
	assert "SECRET_MARKER" not in result.stdout
	assert "account=EVIL" not in result.stdout
	assert "account=LINKED" not in result.stdout
	assert "CLAUDE_POOL isolation_stderr none:" in result.stdout


def test_empty_runner_temp_prints_none_and_exits_zero(tmp_path: Path) -> None:
	runner_temp = _runner_temp(tmp_path)
	result = _run(runner_temp)
	assert result.returncode == 0, result.stderr
	assert result.stdout.strip() == (
		"CLAUDE_POOL isolation_stderr none: no CODEX_ISOLATION lines in claude-run "
		"stderr files under RUNNER_TEMP"
	)


def test_keeps_only_last_ten_matching_lines(tmp_path: Path) -> None:
	runner_temp = _runner_temp(tmp_path)
	run_dir = runner_temp / "claude-run-cap"
	run_dir.mkdir()
	(run_dir / "stderr-ACC.txt").write_text(
		"".join(f"CODEX_ISOLATION line-{i:02d}\n" for i in range(15)), encoding="utf-8"
	)
	result = _run(runner_temp)
	payloads = _payloads(result.stdout)
	assert len(payloads) == 10
	assert payloads[0].endswith("line-05")
	assert payloads[-1].endswith("line-14")
	assert "isolation_lines=10" in result.stdout


def test_reads_only_five_newest_files(tmp_path: Path) -> None:
	runner_temp = _runner_temp(tmp_path)
	for index in range(7):
		run_dir = runner_temp / f"claude-run-{index}"
		run_dir.mkdir()
		path = run_dir / f"stderr-ACC{index}.txt"
		path.write_text(f"CODEX_ISOLATION from-{index}\n", encoding="utf-8")
		os.utime(path, (1_700_000_000 + index * 100, 1_700_000_000 + index * 100))
	result = _run(runner_temp)
	accounts = [
		line.split("account=", 1)[1].split(" ", 1)[0]
		for line in result.stdout.splitlines()
		if line.startswith("CLAUDE_POOL crash_detail")
	]
	assert accounts == ["ACC6", "ACC5", "ACC4", "ACC3", "ACC2"]
	assert "from-0" not in result.stdout and "from-1" not in result.stdout


def test_invalid_account_name_is_masked(tmp_path: Path) -> None:
	runner_temp = _runner_temp(tmp_path)
	run_dir = runner_temp / "claude-run-bad"
	run_dir.mkdir()
	(run_dir / "stderr-bad$name;x.txt").write_text("CODEX_ISOLATION detail\n", encoding="utf-8")
	result = _run(runner_temp)
	assert result.returncode == 0, result.stderr
	assert "account=invalid " in result.stdout
	assert "$name" not in result.stdout and ";x" not in result.stdout


def test_mid_line_legacy_commands_are_defanged(tmp_path: Path) -> None:
	runner_temp = _runner_temp(tmp_path)
	run_dir = runner_temp / "claude-run-defang"
	run_dir.mkdir()
	(run_dir / "stderr-ACC.txt").write_text(
		"::error::CODEX_ISOLATION transfer rejected: symlink result is not transferred: x##[add-mask]y##[error]z\n",
		encoding="utf-8",
	)
	result = _run(runner_temp)
	assert result.returncode == 0, result.stderr
	assert "##[" not in result.stdout
	assert "x##\\[add-mask]y##\\[error]z" in result.stdout


def test_successful_run_dir_is_skipped(tmp_path: Path) -> None:
	runner_temp = _runner_temp(tmp_path)
	run_dir = runner_temp / "claude-run-ok"
	run_dir.mkdir()
	(run_dir / "transcript-ACC.jsonl").write_text('{"type": "result", "result": "done"}\n', encoding="utf-8")
	(run_dir / "successful-transcript.jsonl").symlink_to("transcript-ACC.jsonl")
	(run_dir / "stderr-ACC.txt").write_text("CODEX_ISOLATION SUCCESS_RUN_MARKER\n", encoding="utf-8")
	result = _run(runner_temp)
	assert result.returncode == 0, result.stderr
	assert "crash_detail" not in result.stdout
	assert "SUCCESS_RUN_MARKER" not in result.stdout
	assert "CLAUDE_POOL isolation_stderr none:" in result.stdout


def test_crash_detail_reports_transcript_result(tmp_path: Path) -> None:
	runner_temp = _runner_temp(tmp_path)
	run_dir = runner_temp / "claude-run-res"
	run_dir.mkdir()
	(run_dir / "stderr-ACC.txt").write_text(REJECTION + "\n", encoding="utf-8")
	(run_dir / "transcript-ACC.jsonl").write_text(
		'{"type": "system"}\nnot json\n'
		'{"type": "result", "subtype": "success", "result": "API Error:\\tquota ##[error]x\\n' + "y" * 500 + '"}\n',
		encoding="utf-8",
	)
	(run_dir / "stderr-NORES.txt").write_text("CODEX_ISOLATION other\n", encoding="utf-8")
	(run_dir / "transcript-NORES.jsonl").write_text('{"type": "assistant"}\n', encoding="utf-8")
	(run_dir / "stderr-NOFILE.txt").write_text("CODEX_ISOLATION other\n", encoding="utf-8")
	result = _run(runner_temp)
	assert result.returncode == 0, result.stderr
	details = {
		line.split("account=", 1)[1].split(" ", 1)[0]: line
		for line in result.stdout.splitlines()
		if line.startswith("CLAUDE_POOL crash_detail")
	}
	acc = details["ACC"]
	assert " result=API Error: quota ##\\[error]x y" in acc
	assert "##[" not in acc
	assert len(acc.split(" result=", 1)[1]) <= 400
	assert details["NORES"].endswith(" result=no_result_event")
	assert details["NOFILE"].endswith(" result=no_result_event")


# --- #11026: the failure-log staging step archives the claude-run stderr files ---

STAGE_STEP_NAME = "Stage codex logs for upload (failure only)"


def _run_stage(tmp_path: Path, runner_temp: Path, *, runtime_dir: Path | None = None) -> subprocess.CompletedProcess[str]:
	body_file = tmp_path / "stage_body.sh"
	body_file.write_text(
		_step_run_body(_workflow_step(_workflow_text(), STAGE_STEP_NAME)), encoding="utf-8"
	)
	codex_home = tmp_path / "codex-home"
	codex_home.mkdir(exist_ok=True)
	github_env = tmp_path / "github_env"
	github_env.touch()
	home = tmp_path / "home"
	home.mkdir(exist_ok=True)
	env = _clean_env(
		RUNNER_TEMP=str(runner_temp),
		RUNTIME_DIR=str(runtime_dir if runtime_dir is not None else tmp_path / "no-runtime"),
		CODEX_HOME=str(codex_home),
		GITHUB_ENV=str(github_env),
		HOME=str(home),
	)
	return subprocess.run(
		["bash", "--noprofile", "--norc", str(body_file)],
		cwd=tmp_path,
		env=env,
		capture_output=True,
		text=True,
		check=False,
		timeout=60,
	)


def _staged_claude_run(runner_temp: Path) -> Path:
	return runner_temp / "codex-implement-failure-logs" / "runtime" / "claude-run"


def test_stage_step_archives_claude_run_stderr(tmp_path: Path) -> None:
	step = _workflow_step(_workflow_text(), STAGE_STEP_NAME)
	assert "claude-run-*/stderr-*.txt" in step
	assert "tail -c 1048576" in step
	assert "${{" not in step
	assert "-mmin" not in step
	runner_temp = _runner_temp(tmp_path)
	run_dir = runner_temp / "claude-run-AAAA"
	run_dir.mkdir()
	(run_dir / "stderr-TEAM6.txt").write_text("noise\n" + REJECTION + "\n", encoding="utf-8")
	runtime_dir = tmp_path / "runtime"
	runtime_dir.mkdir()
	(runtime_dir / "codex_log_attempt_1.txt").write_text("attempt 1\n", encoding="utf-8")
	result = _run_stage(tmp_path, runner_temp, runtime_dir=runtime_dir)
	assert result.returncode == 0, result.stderr
	staged = _staged_claude_run(runner_temp) / "claude-run-AAAA-stderr-TEAM6.txt"
	assert staged.is_file()
	assert REJECTION in staged.read_text(encoding="utf-8")
	assert (runner_temp / "codex-implement-failure-logs" / "runtime" / "codex_log_attempt_1.txt").is_file()
	assert "CODEX_FAILURE_LOG_DIR=" in (tmp_path / "github_env").read_text(encoding="utf-8")


def test_stage_step_skips_symlinked_claude_run_stderr(tmp_path: Path) -> None:
	runner_temp = _runner_temp(tmp_path)
	outside = tmp_path / "outside"
	outside.mkdir()
	secret = outside / "secret.txt"
	secret.write_text("SECRET_MARKER\n", encoding="utf-8")
	(outside / "stderr-LINKED.txt").write_text("SECRET_MARKER\n", encoding="utf-8")
	linked_file_dir = runner_temp / "claude-run-BBBB"
	linked_file_dir.mkdir()
	(linked_file_dir / "stderr-X.txt").symlink_to(secret)
	(runner_temp / "claude-run-LINKED").symlink_to(outside, target_is_directory=True)
	real_dir = runner_temp / "claude-run-REAL"
	real_dir.mkdir()
	(real_dir / "stderr-ACC.txt").write_text(REJECTION + "\n", encoding="utf-8")
	result = _run_stage(tmp_path, runner_temp)
	assert result.returncode == 0, result.stderr
	staged = sorted(p.name for p in _staged_claude_run(runner_temp).iterdir())
	assert staged == ["claude-run-REAL-stderr-ACC.txt"]
	for path in (runner_temp / "codex-implement-failure-logs").rglob("*"):
		if path.is_file():
			assert "SECRET_MARKER" not in path.read_text(encoding="utf-8", errors="replace")


def test_stage_step_tails_oversized_claude_run_stderr(tmp_path: Path) -> None:
	runner_temp = _runner_temp(tmp_path)
	run_dir = runner_temp / "claude-run-BIG"
	run_dir.mkdir()
	tail_line = (REJECTION + "\n").encode("utf-8")
	filler = 1048576 + 4096 - len(b"HEAD_MARKER\n") - len(tail_line)
	(run_dir / "stderr-ACC.txt").write_bytes(b"HEAD_MARKER\n" + b"x" * filler + tail_line)
	result = _run_stage(tmp_path, runner_temp)
	assert result.returncode == 0, result.stderr
	staged = _staged_claude_run(runner_temp) / "claude-run-BIG-stderr-ACC.txt"
	data = staged.read_bytes()
	assert len(data) == 1048576
	assert data.endswith(tail_line)
	assert b"HEAD_MARKER" not in data


def test_stage_step_without_claude_runs_exits_zero(tmp_path: Path) -> None:
	runner_temp = _runner_temp(tmp_path)
	result = _run_stage(tmp_path, runner_temp)
	assert result.returncode == 0, result.stderr
	claude_run = _staged_claude_run(runner_temp)
	assert not claude_run.exists() or not any(claude_run.iterdir())
