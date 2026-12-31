#!/usr/bin/env python3
"""Strict-contract tests for core prompt modes."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
RENDER_PROMPT_SH = REPO_ROOT / "scripts" / "render_prompt.sh"
RENDER_PROMPT_PY = REPO_ROOT / "scripts" / "render_prompt.py"
CLARIFY_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "clarify.yml"
OUTPUT_CONTRACT_SENTINEL = "Terminal output contract:"

OUTPUT_CONTRACT_PROMPTS = (
	("mode-clarify", REPO_ROOT / "prompts" / "mode-clarify.txt"),
	("mode-clarify-respond", REPO_ROOT / "prompts" / "mode-clarify-respond.txt"),
	("mode-orchestrate", REPO_ROOT / "prompts" / "mode-orchestrate.txt"),
)

SERENA_PROMPTS = (
	("mode-implement-repair", REPO_ROOT / "prompts" / "mode-implement-repair.txt"),
	("mode-implement-repair-syntax", REPO_ROOT / "prompts" / "mode-implement-repair-syntax.txt"),
	("mode-implement-diagnose", REPO_ROOT / "prompts" / "mode-implement-diagnose.txt"),
)


def _base_env() -> dict[str, str]:
	env = os.environ.copy()
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	return env


def _normalize_prompt_text(content: str) -> str:
	normalized = content.replace("\r\n", "\n").replace("\r", "\n")
	if not normalized.endswith("\n"):
		normalized += "\n"
	return normalized


def _run_render_prompt(
	prompt_file: Path,
	*,
	legacy_mode_name: str | None = None,
	variables: dict[str, str] | None = None,
	cwd: Path = REPO_ROOT,
) -> subprocess.CompletedProcess[str]:
	args = [sys.executable, str(RENDER_PROMPT_PY), str(prompt_file)]
	if legacy_mode_name is not None:
		args.extend(["--legacy-mode-name", legacy_mode_name])
	for name, value in (variables or {}).items():
		args.extend(["--var", f"{name}={value}"])
	return subprocess.run(
		args,
		cwd=str(cwd),
		env=_base_env(),
		text=True,
		capture_output=True,
		timeout=60,
	)


def _run_render_prompt_sh(
	prompt_file: Path,
	*,
	env_overrides: dict[str, str] | None = None,
	cwd: Path = REPO_ROOT,
) -> subprocess.CompletedProcess[str]:
	env = _base_env()
	env.update(env_overrides or {})
	return subprocess.run(
		["bash", str(RENDER_PROMPT_SH), str(prompt_file)],
		cwd=str(cwd),
		env=env,
		text=True,
		capture_output=True,
		timeout=60,
	)


def _assert_output_contract_rendered(rendered_text: str) -> None:
	assert OUTPUT_CONTRACT_SENTINEL in rendered_text
	assert "{{REFERENCE_OUTPUT_CONTRACT}}" not in rendered_text


def test_core_modes_render_shared_output_contract_under_strict_contracts() -> None:
	for mode_name, prompt_file in OUTPUT_CONTRACT_PROMPTS:
		proc = _run_render_prompt(prompt_file)

		assert proc.returncode == 0, f"{mode_name}: {proc.stderr}"
		assert proc.stderr == ""
		_assert_output_contract_rendered(proc.stdout)


def test_serena_core_modes_render_with_default_and_explicit_optional_hints() -> None:
	hint_value = "Serena hints:\n- inspect symbol"
	test_cases = (
		("default", {}, "\n"),
		("explicit", {"SERENA_TOOL_HINTS": hint_value}, "Serena hints:\n- inspect symbol\n"),
	)

	for mode_name, prompt_file in SERENA_PROMPTS:
		prompt_text = _normalize_prompt_text(prompt_file.read_text(encoding="utf-8"))
		assert prompt_text.count("{{SERENA_TOOL_HINTS}}") == 1

		for case_name, variables, replacement in test_cases:
			proc = _run_render_prompt(prompt_file, variables=variables)

			assert proc.returncode == 0, f"{mode_name}/{case_name}: {proc.stderr}"
			assert proc.stderr == ""
			_assert_output_contract_rendered(proc.stdout)
			assert "{{SERENA_TOOL_HINTS}}" not in proc.stdout
			if case_name == "default":
				assert "Serena hints:" not in proc.stdout
			else:
				assert replacement in proc.stdout


def test_zero_placeholder_core_mode_contract_rejects_forbidden_placeholder() -> None:
	with tempfile.TemporaryDirectory(prefix="render_prompt_core_modes_") as td:
		prompt_file = Path(td) / "prompt.txt"
		prompt_file.write_text("Before\n{{SERENA_TOOL_HINTS}}\nAfter\n", encoding="utf-8")

		proc = _run_render_prompt(prompt_file, legacy_mode_name="mode-clarify")

	assert proc.returncode == 1
	assert proc.stdout == ""
	assert "forbidden_present" in proc.stderr
	assert "SERENA_TOOL_HINTS" in proc.stderr
	assert "mode-clarify.yml" in proc.stderr


def test_render_prompt_sh_enforces_core_mode_contracts_in_production_path() -> None:
	with tempfile.TemporaryDirectory(prefix="render_prompt_core_modes_sh_") as td:
		prompt_file = Path(td) / "prompts" / "mode-clarify.txt"
		prompt_file.parent.mkdir(parents=True, exist_ok=True)
		prompt_file.write_text("Before\n{{SERENA_TOOL_HINTS}}\nAfter\n", encoding="utf-8")

		proc = _run_render_prompt_sh(prompt_file)

	assert proc.returncode == 1
	assert proc.stdout == ""
	assert "forbidden_present" in proc.stderr
	assert "SERENA_TOOL_HINTS" in proc.stderr
	assert "mode-clarify.yml" in proc.stderr


NO_WORK_OPTION_SENTENCE = "Build nothing; close this issue as not planned."


def test_clarify_prompts_state_the_no_work_option_sentence() -> None:
	# Issue #11930: plan.yml closes a "build nothing" answer as not planned
	# only when the option text matches scripts/plan_superseded_merged_pr.py's
	# NO_WORK_RE, so the clarify prompt states the exact sentence to use.
	for prompt_file in (
		REPO_ROOT / "prompts" / "_templates" / "mode-clarify.txt",
		REPO_ROOT / "prompts" / "mode-clarify.txt",
	):
		assert NO_WORK_OPTION_SENTENCE in prompt_file.read_text(encoding="utf-8"), prompt_file

	proc = _run_render_prompt(REPO_ROOT / "prompts" / "mode-clarify.txt")
	assert proc.returncode == 0, proc.stderr
	assert NO_WORK_OPTION_SENTENCE in proc.stdout

	# Issue #12201: activation of PR #12153 found that clarify.yml writes its
	# own inline prompt (mode-clarify-inline.txt) and never sends
	# prompts/mode-clarify.txt to the model, so the inline heredoc must carry
	# the sentence too, inside its "Clarification format requirements" list.
	inline_body = _clarify_inline_prompt_body()
	assert NO_WORK_OPTION_SENTENCE in inline_body
	list_start = inline_body.index("Clarification format requirements (MANDATORY):")
	list_end = inline_body.index("Output format (exact):", list_start)
	sentence_at = inline_body.index(NO_WORK_OPTION_SENTENCE)
	assert list_start < sentence_at < list_end

	with tempfile.TemporaryDirectory(prefix="render_prompt_clarify_inline_") as td:
		inline_file = Path(td) / "mode-clarify-inline.txt"
		inline_file.write_text(inline_body, encoding="utf-8")
		inline_proc = _run_render_prompt(inline_file)
	assert inline_proc.returncode == 0, inline_proc.stderr
	assert NO_WORK_OPTION_SENTENCE in inline_proc.stdout


DB_CONTRACT_SCOPE_RULE = "db/contracts/<collection>.yml"


def test_orchestrate_files_touched_rule_names_db_contracts() -> None:
	# Issue #12721: a decomposed issue that newly reads or writes a collection
	# must list that collection's contract in files_touched, because
	# scripts/files_touched_scope_guard.py never adds db/contracts/ paths to an
	# orchestrator sub-issue's scope by itself and planning stops for a human.
	rule_start_marker = "For every issue, populate `files_touched`"
	rule_end_marker = "Two sibling issues in the SAME wave"

	def _assert_rule_placed(text: str, label: str) -> None:
		assert DB_CONTRACT_SCOPE_RULE in text, label
		start = text.index(rule_start_marker)
		end = text.index(rule_end_marker, start)
		rule_at = text.index(DB_CONTRACT_SCOPE_RULE, start)
		assert start < rule_at < end, label

	for prompt_file in (
		REPO_ROOT / "prompts" / "_templates" / "mode-orchestrate.txt",
		REPO_ROOT / "prompts" / "mode-orchestrate.txt",
	):
		_assert_rule_placed(prompt_file.read_text(encoding="utf-8"), str(prompt_file))

	proc = _run_render_prompt(REPO_ROOT / "prompts" / "mode-orchestrate.txt")
	assert proc.returncode == 0, proc.stderr
	_assert_rule_placed(proc.stdout, "rendered mode-orchestrate")
	# The prompt wraps prose at ~72 columns, so compare with whitespace collapsed.
	assert "not only against the plan's file table" in " ".join(proc.stdout.split())


def _clarify_inline_prompt_body() -> str:
	lines = CLARIFY_WORKFLOW.read_text(encoding="utf-8").splitlines(keepends=True)
	opener = 'cat > "${PROMPT_TEMPLATE_FILE}" <<\'PROMPT\''
	start = next((i for i, line in enumerate(lines) if line.strip() == opener), -1)
	assert start >= 0, f"clarify.yml inline prompt heredoc opener not found: {opener}"
	end = next((i for i in range(start + 1, len(lines)) if lines[i].strip() == "PROMPT"), -1)
	assert end >= 0, "clarify.yml inline prompt heredoc closing 'PROMPT' line not found"
	return textwrap.dedent("".join(lines[start + 1:end]))


def main() -> int:
	test_core_modes_render_shared_output_contract_under_strict_contracts()
	test_serena_core_modes_render_with_default_and_explicit_optional_hints()
	test_zero_placeholder_core_mode_contract_rejects_forbidden_placeholder()
	test_render_prompt_sh_enforces_core_mode_contracts_in_production_path()
	test_clarify_prompts_state_the_no_work_option_sentence()
	test_orchestrate_files_touched_rule_names_db_contracts()
	print("OK: core mode prompt contracts render as expected")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
