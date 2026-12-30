#!/usr/bin/env python3
"""SOFT_ERROR_ANALYZER on the Claude pool (Phase 3, Refs #10483).

Covers the release-gate soft-error analyser's Claude path through a fake
``claude_run`` (no docker, no network), the Claude-only character budget,
the report header, the composite action inputs and the
test-and-mark-stable.yml pool wiring (text-parsed; PyYAML is optional).
"""

from __future__ import annotations

import json
import re
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from scripts import analyze_soft_errors as ase


REPO_ROOT = Path(__file__).resolve().parent.parent
WF_PATH = REPO_ROOT / ".github" / "workflows" / "test-and-mark-stable.yml"
ACTION_PATH = REPO_ROOT / ".github" / "actions" / "run-soft-error-analyzer" / "action.yml"
CONFIG_PATH = REPO_ROOT / ".github" / "ai" / "claude_engine.json"
ANALYZER_USES = "        uses: ./.github/actions/run-soft-error-analyzer"
ENGINE_LINE = "          engine: ${{ steps.soft_error_claude_pool.outputs.available == 'true' && 'claude' || 'codex' }}"
SUPPORT_LINE = "          support_dir: scripts"
EXPECTED_JOB_CALLS = {
	"e2e-smoke-test": 6,
	"workflow-log-analysis-test": 1,
	"orphan-workflows-test": 3,
	"orchestrate-decompose-test": 1,
	"validate-standalone-test": 1,
	"clarify-rejects-unsolvable-test": 1,
	"e2e-alt-model-test": 4,
}
HEADER_RE = re.compile(r"^## Soft-error analyzer \(status: `(?P<status>[^`]+)`, model: `(?P<model>[^`]+)`, reasoning: `(?P<reasoning>[^`]+)`\)$")

FAKE_ENGINE = textwrap.dedent(
	"""\
	ai_engine_for_role()
	{
		printf '%s\\n' "${FAKE_ROLE_ENGINE:-claude}"
	}
	claude_run()
	{
		printf '%s\\n' "$1" > "${FAKE_RECORD_DIR}/role"
		cp "$2" "${FAKE_RECORD_DIR}/prompt.md"
		env > "${FAKE_RECORD_DIR}/env.txt"
		if [ -d "$4" ] && [ -z "$(ls -A "$4")" ]; then
			echo yes > "${FAKE_RECORD_DIR}/workdir_empty"
		fi
		if [ "${FAKE_SLEEP:-0}" != "0" ]; then
			sleep "${FAKE_SLEEP}"
		fi
		printf '%s' "${FAKE_REPLY-## Soft errors (per phase)
	- clarify: retry fired}" > "$3"
		return "${FAKE_EXIT:-0}"
	}
	"""
)


@pytest.fixture
def fake_support(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
	support = tmp_path / "support"
	support.mkdir()
	(support / "ai_engine.sh").write_text(FAKE_ENGINE, encoding="utf-8")
	record = tmp_path / "record"
	record.mkdir()
	monkeypatch.setenv("FAKE_RECORD_DIR", str(record))
	monkeypatch.setenv("SOFT_ERROR_ANALYZER_SUPPORT_DIR", str(support))
	monkeypatch.setenv("AI_ENGINE_RESOLVED_SOFT_ERROR_ANALYZER", "claude")
	monkeypatch.setenv("OPENROUTER_API_KEY", "or-key-for-test")
	monkeypatch.setenv("GH_TOKEN", "gh-token-for-test")
	monkeypatch.delenv("SOFT_ERROR_CLAUDE_CHAR_BUDGET", raising=False)
	monkeypatch.delenv("FAKE_EXIT", raising=False)
	monkeypatch.delenv("FAKE_SLEEP", raising=False)
	monkeypatch.delenv("FAKE_REPLY", raising=False)
	monkeypatch.delenv("FAKE_ROLE_ENGINE", raising=False)
	return {"support": support, "record": record, "tmp": tmp_path}


def _log_text(lines: int = 40) -> str:
	return "\n".join(f"2026-12-02T00:00:{i:02d}Z ERROR step {i} failed with a long message {'x' * 40}" for i in range(lines))


def _run_main(
	monkeypatch: pytest.MonkeyPatch,
	tmp_path: Path,
	*,
	runs: tuple[str, ...] = ("clarify=111",),
	log: str | None = None,
	openrouter_reply: str = "## Soft errors (per phase)\n- openrouter finding",
) -> tuple[str, list[dict[str, Any]]]:
	calls: list[dict[str, Any]] = []
	monkeypatch.setattr(ase, "fetch_run_logs", lambda repo, run_id: _log_text() if log is None else log)

	def fake_openrouter(messages, *, model, reasoning, api_key):
		calls.append({"messages": messages, "model": model, "reasoning": reasoning})
		return openrouter_reply

	monkeypatch.setattr(ase, "call_openrouter", fake_openrouter)
	out = tmp_path / "report.md"
	argv = ["analyze_soft_errors.py", "--repo", "o/r", "--output", str(out), "--model", "openai/gpt-6-luna", "--reasoning", "medium"]
	for spec in runs:
		argv += ["--run", spec]
	monkeypatch.setattr(sys, "argv", argv)
	assert ase.main() == 0
	return out.read_text(encoding="utf-8"), calls


def _header(report: str) -> re.Match[str]:
	match = HEADER_RE.match(report.splitlines()[0])
	assert match, report.splitlines()[0]
	return match


# --- exit codes ----------------------------------------------------------------


def test_exit_0_writes_ok_report_with_claude_pool_header(fake_support, monkeypatch, tmp_path):
	report, calls = _run_main(monkeypatch, tmp_path)
	header = _header(report)
	assert header.group("status") == "ok"
	assert header.group("model") == "claude-sonnet-5-5 (claude pool)"
	assert header.group("reasoning") == "medium"
	assert "retry fired" in report
	assert calls == []
	assert (fake_support["record"] / "role").read_text().strip() == "SOFT_ERROR_ANALYZER"
	assert (fake_support["record"] / "workdir_empty").is_file()


def test_exit_0_empty_reply_is_analyser_empty(fake_support, monkeypatch, tmp_path):
	monkeypatch.setenv("FAKE_REPLY", "")
	report, calls = _run_main(monkeypatch, tmp_path)
	header = _header(report)
	assert header.group("status") == "analyser_empty"
	assert header.group("model") == "claude-sonnet-5-5 (claude pool)"
	assert calls == []


@pytest.mark.parametrize("role_engine", ["codex", "unknown"])
def test_role_resolved_to_codex_keeps_openrouter(fake_support, monkeypatch, tmp_path, role_engine):
	"""The documented rollback (role engine codex) wins over an available pool."""
	monkeypatch.setenv("FAKE_ROLE_ENGINE", role_engine)
	report, calls = _run_main(monkeypatch, tmp_path)
	header = _header(report)
	assert header.group("status") == "ok"
	assert header.group("model") == "openai/gpt-6-luna"
	assert len(calls) == 1
	assert not (fake_support["record"] / "role").exists()


def test_exit_75_runs_openrouter_unchanged(fake_support, monkeypatch, tmp_path):
	monkeypatch.setenv("FAKE_EXIT", "75")
	report, calls = _run_main(monkeypatch, tmp_path)
	header = _header(report)
	assert header.group("status") == "ok"
	assert header.group("model") == "openai/gpt-6-luna"
	assert header.group("reasoning") == "medium"
	assert "openrouter finding" in report
	assert len(calls) == 1 and calls[0]["model"] == "openai/gpt-6-luna"


def test_exit_75_openrouter_payload_is_not_claude_truncated(fake_support, monkeypatch, tmp_path):
	monkeypatch.setenv("FAKE_EXIT", "75")
	monkeypatch.setenv("SOFT_ERROR_CLAUDE_CHAR_BUDGET", "400")
	_, calls = _run_main(monkeypatch, tmp_path)
	claude_prompt = (fake_support["record"] / "prompt.md").read_text(encoding="utf-8")
	assert "[truncated for context window]" in claude_prompt
	assert len(calls) == 1
	user_text = calls[0]["messages"][1]["content"]
	assert "[truncated for context window]" not in user_text
	assert "step 39 failed" in user_text and "step 0 failed" in user_text and "step 20 failed" in user_text


def test_exit_75_without_key_is_api_skipped(fake_support, monkeypatch, tmp_path):
	monkeypatch.setenv("FAKE_EXIT", "75")
	monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
	report, calls = _run_main(monkeypatch, tmp_path)
	assert _header(report).group("status") == "api_skipped"
	assert calls == []


def test_missing_openrouter_key_does_not_skip_claude(fake_support, monkeypatch, tmp_path):
	monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
	report, _ = _run_main(monkeypatch, tmp_path)
	assert _header(report).group("status") == "ok"


def test_exit_76_writes_claude_refused_without_openrouter(fake_support, monkeypatch, tmp_path):
	monkeypatch.setenv("FAKE_EXIT", "76")
	report, calls = _run_main(monkeypatch, tmp_path)
	header = _header(report)
	assert header.group("status") == "claude_refused"
	assert header.group("model") == "claude-sonnet-5-5 (claude pool)"
	assert "exit 76" in report
	assert calls == []


def test_other_exit_writes_call_failed(fake_support, monkeypatch, tmp_path):
	monkeypatch.setenv("FAKE_EXIT", "3")
	report, calls = _run_main(monkeypatch, tmp_path)
	header = _header(report)
	assert header.group("status") == "call_failed"
	assert header.group("model") == "claude-sonnet-5-5 (claude pool)"
	assert calls == []


def test_timeout_writes_call_failed(fake_support, monkeypatch, tmp_path):
	monkeypatch.setenv("FAKE_SLEEP", "10")
	monkeypatch.setattr(ase, "CLAUDE_RUN_TIMEOUT_SECONDS", 1)
	report, calls = _run_main(monkeypatch, tmp_path)
	assert _header(report).group("status") == "call_failed"
	assert calls == []


def test_call_claude_timeout_returns_call_failed(fake_support, monkeypatch):
	monkeypatch.setenv("FAKE_SLEEP", "10")
	outcome, detail = ase.call_claude([{"role": "user", "content": "x"}], str(fake_support["support"]), timeout=1)
	assert outcome == "call_failed"
	assert detail in ("124", "137", "timeout")


def test_child_env_drops_secrets_and_disables_capacity_wait(fake_support, monkeypatch, tmp_path):
	monkeypatch.setenv("TG_BOT_SECRET", "tg-secret")
	monkeypatch.setenv("CODEX_ISOLATED_ROOT", "/tmp/isolated")
	_run_main(monkeypatch, tmp_path)
	env_text = (fake_support["record"] / "env.txt").read_text(encoding="utf-8")
	env = dict(line.split("=", 1) for line in env_text.splitlines() if "=" in line)
	for name in ("OPENROUTER_API_KEY", "GH_TOKEN", "GITHUB_TOKEN", "TG_BOT_SECRET", "CODEX_ISOLATED_ROOT", "CODEX_ISOLATED_MODE"):
		assert name not in env, name
	assert env.get("CLAUDE_POOL_CAPACITY_WAIT_ENABLED") == "false"
	assert env.get("AI_ENGINE_EFFORT_HINT") == "medium"


def test_prompt_file_has_system_and_task_headings(fake_support, monkeypatch, tmp_path):
	_run_main(monkeypatch, tmp_path)
	prompt = (fake_support["record"] / "prompt.md").read_text(encoding="utf-8")
	assert prompt.startswith("## System\n\n")
	assert "\n\n## Task\n\n" in prompt
	assert "release-gate observability assistant" in prompt
	assert "### clarify (run #111)" in prompt


@pytest.mark.parametrize("support", ["", "relative/support"])
def test_missing_or_relative_support_dir_fails_closed(fake_support, monkeypatch, tmp_path, support):
	monkeypatch.setenv("SOFT_ERROR_ANALYZER_SUPPORT_DIR", support)
	report, calls = _run_main(monkeypatch, tmp_path)
	assert _header(report).group("status") == "call_failed"
	assert "support_missing" in report
	assert not (fake_support["record"] / "role").exists()
	assert calls == []


def test_symlinked_engine_script_fails_closed(fake_support, monkeypatch, tmp_path):
	linked = tmp_path / "linked"
	linked.mkdir()
	(linked / "ai_engine.sh").symlink_to(fake_support["support"] / "ai_engine.sh")
	monkeypatch.setenv("SOFT_ERROR_ANALYZER_SUPPORT_DIR", str(linked))
	report, _ = _run_main(monkeypatch, tmp_path)
	assert _header(report).group("status") == "call_failed"
	assert not (fake_support["record"] / "role").exists()


def test_symlinked_support_dir_fails_closed(fake_support, monkeypatch, tmp_path):
	linked = tmp_path / "support-link"
	linked.symlink_to(fake_support["support"], target_is_directory=True)
	monkeypatch.setenv("SOFT_ERROR_ANALYZER_SUPPORT_DIR", str(linked))
	report, calls = _run_main(monkeypatch, tmp_path)
	assert _header(report).group("status") == "call_failed"
	assert "support_missing" in report
	assert not (fake_support["record"] / "role").exists()
	assert calls == []


@pytest.mark.parametrize("value", ["", "CODEX", "openrouter", " codex "])
def test_non_claude_engine_keeps_openrouter(fake_support, monkeypatch, tmp_path, value):
	monkeypatch.setenv("AI_ENGINE_RESOLVED_SOFT_ERROR_ANALYZER", value)
	report, calls = _run_main(monkeypatch, tmp_path)
	assert _header(report).group("model") == "openai/gpt-6-luna"
	assert len(calls) == 1
	assert not (fake_support["record"] / "role").exists()


# --- character budget ---------------------------------------------------------


def test_claude_path_truncates_at_small_budget_openrouter_does_not(fake_support, monkeypatch, tmp_path):
	monkeypatch.setenv("SOFT_ERROR_CLAUDE_CHAR_BUDGET", "400")
	_run_main(monkeypatch, tmp_path)
	prompt = (fake_support["record"] / "prompt.md").read_text(encoding="utf-8")
	assert "[truncated for context window]" in prompt

	monkeypatch.setenv("AI_ENGINE_RESOLVED_SOFT_ERROR_ANALYZER", "codex")
	_, calls = _run_main(monkeypatch, tmp_path)
	user_text = calls[0]["messages"][1]["content"]
	assert "[truncated for context window]" not in user_text
	assert "step 39 failed" in user_text and "step 0 failed" in user_text


def test_budget_is_split_across_runs(monkeypatch):
	monkeypatch.setenv("SOFT_ERROR_CLAUDE_CHAR_BUDGET", "1000")
	assert ase._claude_char_budget(1) == 1000
	assert ase._claude_char_budget(2) == 500
	assert ase._claude_char_budget(0) == 1000
	assert ase._claude_char_budget(100) == ase.SOFT_ERROR_CLAUDE_CHAR_BUDGET_MIN


def test_budget_default_and_invalid_values(monkeypatch, capsys):
	monkeypatch.delenv("SOFT_ERROR_CLAUDE_CHAR_BUDGET", raising=False)
	assert ase._claude_char_budget(1) == 3_000_000
	assert capsys.readouterr().err == ""
	for bad in ("abc", "10", "-5", "1.5"):
		monkeypatch.setenv("SOFT_ERROR_CLAUDE_CHAR_BUDGET", bad)
		assert ase._claude_char_budget(1) == 3_000_000
		assert "::warning::" in capsys.readouterr().err


def test_openrouter_per_run_budget_stays_unlimited():
	assert ase.PER_RUN_CHAR_BUDGET is None


# --- config -------------------------------------------------------------------


def test_config_model_matches_analyser_constant():
	raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
	entry = raw["role_defaults"]["SOFT_ERROR_ANALYZER"]
	assert entry == {"engine": "claude", "claude_model": ase.SOFT_ERROR_CLAUDE_MODEL, "profile": "read"}
	assert ase.SOFT_ERROR_CLAUDE_MODEL_LABEL == f"{ase.SOFT_ERROR_CLAUDE_MODEL} (claude pool)"


# --- composite action -----------------------------------------------------------


def test_action_engine_and_support_dir_inputs():
	text = ACTION_PATH.read_text(encoding="utf-8")
	engine = re.search(r"^  engine:\n(?:    .*\n|      .*\n)*?    default: (?P<d>.*)$", text, re.MULTILINE)
	assert engine and engine.group("d").strip() == "codex"
	support = re.search(r"^  support_dir:\n(?:    .*\n|      .*\n)*?    default: (?P<d>.*)$", text, re.MULTILINE)
	assert support and support.group("d").strip() == '""'
	assert "AI_ENGINE_RESOLVED_SOFT_ERROR_ANALYZER: ${{ inputs.engine }}" in text
	assert "SOFT_ERROR_SUPPORT_DIR_INPUT: ${{ inputs.support_dir }}" in text
	assert "export AI_ENGINE_RESOLVED_SOFT_ERROR_ANALYZER SOFT_ERROR_ANALYZER_SUPPORT_DIR" in text
	assert "claude_refused" in text


# --- release-gate wiring ---------------------------------------------------------


def _jobs(text: str) -> dict[str, list[str]]:
	lines = text.split("\n")
	start = lines.index("jobs:")
	jobs: dict[str, list[str]] = {}
	current = None
	for line in lines[start + 1:]:
		match = re.match(r"^  ([A-Za-z0-9_-]+):$", line)
		if match:
			current = match.group(1)
			jobs[current] = []
		elif current is not None:
			jobs[current].append(line)
	return jobs


def test_release_gate_jobs_wire_the_pool_before_every_analyser_call():
	jobs = _jobs(WF_PATH.read_text(encoding="utf-8"))
	using = {name: body for name, body in jobs.items() if ANALYZER_USES in body}
	assert {name: body.count(ANALYZER_USES) for name, body in using.items()} == EXPECTED_JOB_CALLS
	for name, body in using.items():
		header_end = next(i for i, line in enumerate(body) if line.startswith("    steps:"))
		header = body[:header_end]
		perm = header.index("    permissions:")
		scopes = []
		for line in header[perm + 1:]:
			if not line.startswith("      "):
				break
			scopes.append(line.strip())
		assert sorted(scopes) == sorted(["contents: write", "actions: read", "pull-requests: read", "issues: read", "id-token: write"]), name
		first_call = body.index(ANALYZER_USES)
		install = body.index("        uses: ./.github/actions/install-claude")
		pool_id = body.index("        id: soft_error_claude_pool")
		pool = body.index("        uses: ./.github/actions/claude-pool-token")
		assert install < pool_id < pool < first_call, name
		assert body.count("        id: soft_error_claude_pool") == 1, name
		for i, line in enumerate(body):
			if line != ANALYZER_USES:
				continue
			assert body[i + 1] == "        with:", (name, i)
			block = []
			for entry in body[i + 2:]:
				if not entry.startswith("          "):
					break
				block.append(entry)
			assert ENGINE_LINE in block, (name, i)
			assert SUPPORT_LINE in block, (name, i)


def test_release_gate_pool_steps_fail_open():
	text = WF_PATH.read_text(encoding="utf-8")
	for step in ("Install Claude Code CLI (soft-error analyser)", "Resolve Claude pool (soft-error analyser)"):
		blocks = text.split(f"      - name: {step}\n")[1:]
		assert len(blocks) == len(EXPECTED_JOB_CALLS), step
		for block in blocks:
			head = block.split("\n\n", 1)[0]
			assert "        if: always()" in head
			assert "        continue-on-error: true" in head
			assert "          config_path: .github/ai/claude_engine.json" in head
