#!/usr/bin/env python3
"""Contract tests: implement repair/diagnose Semble callers check semble_should_query first (issue #11163)."""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
HELPERS = REPO_ROOT / "scripts" / "semble_helpers.sh"
REPAIR_SCRIPT = REPO_ROOT / "scripts" / "implement_step_post_codex_syntax_repair.sh"
DIAGNOSE_SCRIPT = REPO_ROOT / "scripts" / "implement_diagnose_post_codex_failure.sh"

GATE_SUFFIX = ' && declare -F semble_query_block >/dev/null 2>&1 && { ! declare -F semble_should_query >/dev/null 2>&1 || semble_should_query; }; then'
UNGATED_SUFFIX = ' && declare -F semble_query_block >/dev/null 2>&1; then'


def _gate_line(var: str, indent: str) -> str:
	return f'{indent}if [ -s "${{{var}}}" ]{GATE_SUFFIX}'


def _ungated_line(var: str, indent: str) -> str:
	return f'{indent}if [ -s "${{{var}}}" ]{UNGATED_SUFFIX}'


def _assert_gated(path: Path, var: str, indent: str, label: str) -> None:
	lines = path.read_text(encoding="utf-8").splitlines()
	gate = _gate_line(var, indent)
	assert gate in lines, f"missing semble_should_query gate in {path.name}"
	assert _ungated_line(var, indent) not in lines, f"ungated Semble call left in {path.name}"
	next_line = lines[lines.index(gate) + 1]
	assert f'semble_query_block "$(cat "${{{var}}}")" 6 "{label}" || true' in next_line, next_line


def test_repair_script_gates_semble_query_on_should_query() -> None:
	_assert_gated(REPAIR_SCRIPT, "REPAIR_SEMBLE_QUERY_FILE", "    ", "Implement Repair Context")


def test_diagnose_script_gates_semble_query_on_should_query() -> None:
	_assert_gated(DIAGNOSE_SCRIPT, "DIAGNOSE_SEMBLE_QUERY_FILE", "  ", "Implement Diagnose Context")


def _extract_condition(path: Path, var: str) -> str:
	text = path.read_text(encoding="utf-8")
	match = re.search(r'^\s*if (\[ -s "\$\{' + var + r'\}" \].*); then$', text, re.MULTILINE)
	assert match, f"no Semble query condition in {path.name}"
	return match.group(1)


def _run_gate(path: Path, var: str, env_extra: dict[str, str]) -> subprocess.CompletedProcess:
	condition = _extract_condition(path, var)
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		query_file = root / "query.txt"
		query_file.write_text("Implement query\n", encoding="utf-8")
		env = os.environ.copy()
		for key in ("BASH_ENV", "ENV", "SEMBLE_AVAILABLE", "SEMBLE_BIN", "SEMBLE_ENABLED", "SEMBLE_INDEX_AVAILABLE", "SEMBLE_INDEX_PATH", "SEMBLE_BOOTSTRAP_MODE"):
			env.pop(key, None)
		env.update({
			"HOME": str(root),
			"RUNTIME_DIR": str(root),
			"SEMBLE_BOOTSTRAP_STATE_FILE": str(root / "bootstrap.state"),
			"PYTHONDONTWRITEBYTECODE": "1",
			var: str(query_file),
		})
		env.update(env_extra)
		script = (
			f"source '{HELPERS}'\n"
			f"if {condition}; then\n"
			f"  semble_query_block \"$(cat \"${{{var}}}\")\" 6 \"Gate Test\" || true\n"
			"  echo QUERIED\n"
			"else\n"
			"  echo SKIPPED\n"
			"fi\n"
		)
		return subprocess.run(["bash", "-c", script], cwd=root, env=env, capture_output=True, text=True)


def test_gate_skips_fallback_when_semble_disabled() -> None:
	for path, var in ((REPAIR_SCRIPT, "REPAIR_SEMBLE_QUERY_FILE"), (DIAGNOSE_SCRIPT, "DIAGNOSE_SEMBLE_QUERY_FILE")):
		result = _run_gate(path, var, {})
		assert result.returncode == 0, result.stderr
		assert result.stdout.strip() == "SKIPPED", (path.name, result.stdout, result.stderr)
		assert "SEMBLE_FALLBACK" not in result.stderr, (path.name, result.stderr)


def test_gate_skips_fallback_after_prior_failed_lazy_bootstrap() -> None:
	for path, var in ((REPAIR_SCRIPT, "REPAIR_SEMBLE_QUERY_FILE"), (DIAGNOSE_SCRIPT, "DIAGNOSE_SEMBLE_QUERY_FILE")):
		with tempfile.TemporaryDirectory() as tmp:
			state_file = Path(tmp) / "failed.state"
			state_file.write_text("state=failed\nsemble_bin=\nindex_path=x\n", encoding="utf-8")
			result = _run_gate(path, var, {
				"SEMBLE_ENABLED": "true",
				"SEMBLE_BOOTSTRAP_MODE": "lazy",
				"SEMBLE_BOOTSTRAP_STATE_FILE": str(state_file),
			})
		assert result.returncode == 0, result.stderr
		assert result.stdout.strip() == "SKIPPED", (path.name, result.stdout, result.stderr)
		assert "SEMBLE_FALLBACK" not in result.stderr, (path.name, result.stderr)


def main() -> int:
	test_funcs = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
	passed = 0
	failed = 0
	for func in test_funcs:
		name = func.__name__
		try:
			func()
			print(f"  PASS  {name}")
			passed += 1
		except Exception as e:
			print(f"  FAIL  {name}: {e}")
			failed += 1
	print(f"\n{passed} passed, {failed} failed, {passed + failed} total")
	return 1 if failed > 0 else 0


if __name__ == "__main__":
	raise SystemExit(main())
