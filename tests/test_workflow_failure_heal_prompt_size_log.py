"""Heal diagnosis prompt-size log line (workflow-optimization-2026-12-22 C1).

`scripts/workflow_failure_heal_intake.sh` prints one log-only line through
its `log()` helper after the diagnosis prompt is written and before the model
call: `WORKFLOW_HEAL prompt_bytes=<n|unknown> logs_bytes=<n|unknown>
runs=<n|unknown> kind=<[a-z_]|unknown>`. Every sub-command is fail-open so a
failed `wc` or `jq` never aborts the script under `set -e`.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "workflow_failure_heal_intake.sh"
MARKER = "workflow-optimization-2026-12-22 C1"
LOG_LINE_START = 'log "prompt_bytes='
PROMPT_BLOCK_END = '} > "${PROMPT_FILE}"'


def _text() -> str:
	return SCRIPT.read_text(encoding="utf-8")


def _log_line(text: str) -> str:
	start = text.index(LOG_LINE_START)
	end = text.index("\n", start)
	return text[start:end]


def _snippet(text: str) -> str:
	marker_at = text.index(MARKER)
	start = text.rindex("\n", 0, marker_at) + 1
	line_at = text.index(LOG_LINE_START, marker_at)
	end = text.index("\n", line_at)
	return text[start:end] + "\n"


def test_line_sits_after_prompt_block_and_before_engine_calls():
	text = _text()
	line_at = text.find(LOG_LINE_START)
	assert line_at != -1, "prompt-size log line missing"
	assert line_at > text.index(PROMPT_BLOCK_END)
	assert line_at < text.index('claude_run_selected "$@"')
	assert line_at < text.index('< "${PROMPT_FILE}" \\\n')
	assert text.index(MARKER) > text.index(PROMPT_BLOCK_END)
	assert text.index(MARKER) < line_at


def test_line_uses_log_helper_only():
	text = _text()
	line = _log_line(text)
	assert line.startswith("log ")
	snippet = _snippet(text)
	assert "gh " not in snippet
	assert "curl" not in snippet
	assert 'echo "WORKFLOW_HEAL' not in snippet
	for raw in snippet.splitlines():
		stripped = raw.strip()
		assert not stripped.startswith("echo "), raw
		assert not stripped.startswith("printf "), raw


def test_line_carries_four_keys_in_order():
	line = _log_line(_text())
	keys = ["prompt_bytes=", "logs_bytes=", "runs=", "kind="]
	offsets = [line.index(key) for key in keys]
	assert offsets == sorted(offsets)


def test_snippet_is_fail_open():
	snippet = _snippet(_text())
	assert MARKER in snippet
	assert "|| true" in snippet
	assert "heal_prompt_bytes=unknown" in snippet
	assert "heal_logs_bytes=unknown" in snippet
	assert "heal_kind_token=unknown" in snippet
	assert "heal_runs_token=unknown" in snippet
	assert "tr -cd 'a-z_'" in snippet


def _run(tmp_path: Path, env_lines: str) -> subprocess.CompletedProcess:
	runner = tmp_path / "run.sh"
	runner.write_text(
		"set -euo pipefail\n"
		'log()\n{\n\techo "WORKFLOW_HEAL $*"\n}\n'
		+ env_lines
		+ _snippet(_text())
		+ 'echo "AFTER_OK"\n',
		encoding="utf-8",
	)
	return subprocess.run(["bash", str(runner)], capture_output=True, text=True, timeout=30)


def _q(value: str) -> str:
	return "'" + value.replace("'", "'\\''") + "'"


@pytest.mark.skipif(not shutil.which("jq"), reason="jq is required")
def test_snippet_counts_existing_logs_and_sanitizes_kind(tmp_path: Path):
	prompt = tmp_path / "prompt.txt"
	prompt.write_bytes(b"x" * 123)
	log_a = tmp_path / "a.log"
	log_a.write_bytes(b"a" * 10)
	log_b = tmp_path / "b.log"
	log_b.write_bytes(b"b" * 25)
	summaries = tmp_path / "summaries.json"
	summaries.write_text(
		json.dumps(
			[
				{"log_file": str(log_a)},
				{"log_file": str(tmp_path / "missing.log")},
				{"log_file": str(log_b)},
			]
		),
		encoding="utf-8",
	)
	env_lines = (
		f"PROMPT_FILE={_q(str(prompt))}\n"
		f"SUMMARIES_FILE={_q(str(summaries))}\n"
		"SUMMARY_COUNT=3\n"
		f"SOURCE_KIND={_q('Release-Blocker$(x)')}\n"
	)
	result = _run(tmp_path, env_lines)
	assert result.returncode == 0, result.stderr
	assert "WORKFLOW_HEAL prompt_bytes=123 logs_bytes=35 runs=3 kind=eleaselockerx\n" in result.stdout
	assert "AFTER_OK" in result.stdout


def test_snippet_missing_prompt_and_no_runs(tmp_path: Path):
	env_lines = (
		f"PROMPT_FILE={_q(str(tmp_path / 'nope.txt'))}\n"
		f"SUMMARIES_FILE={_q(str(tmp_path / 'nope.json'))}\n"
		"SUMMARY_COUNT=0\n"
		"SOURCE_KIND=\n"
	)
	result = _run(tmp_path, env_lines)
	assert result.returncode == 0, result.stderr
	assert "WORKFLOW_HEAL prompt_bytes=unknown logs_bytes=0 runs=0 kind=unknown\n" in result.stdout
	assert "AFTER_OK" in result.stdout


@pytest.mark.skipif(not shutil.which("jq"), reason="jq is required")
def test_snippet_malformed_summaries_yields_unknown(tmp_path: Path):
	prompt = tmp_path / "prompt.txt"
	prompt.write_bytes(b"p" * 7)
	summaries = tmp_path / "summaries.json"
	summaries.write_text("{not json", encoding="utf-8")
	env_lines = (
		f"PROMPT_FILE={_q(str(prompt))}\n"
		f"SUMMARIES_FILE={_q(str(summaries))}\n"
		"SUMMARY_COUNT=1\n"
		"SOURCE_KIND=release_blocker\n"
	)
	result = _run(tmp_path, env_lines)
	assert result.returncode == 0, result.stderr
	assert "WORKFLOW_HEAL prompt_bytes=7 logs_bytes=unknown runs=1 kind=release_blocker\n" in result.stdout
	assert "AFTER_OK" in result.stdout
