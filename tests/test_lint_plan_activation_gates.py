#!/usr/bin/env python3
"""Tests for scripts/lint_plan_activation_gates.py."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "lint_plan_activation_gates.py"

GIT_REPO_PINNING_ENV_VARS = (
	"GIT_DIR",
	"GIT_WORK_TREE",
	"GIT_INDEX_FILE",
	"GIT_COMMON_DIR",
	"GIT_OBJECT_DIRECTORY",
	"GIT_ALTERNATE_OBJECT_DIRECTORIES",
)

HEADER = (
	"| Action | Kind | Name | Read site | Default when unset | Behaviour when unset | Verified by |\n"
	"|---|---|---|---|---|---|---|\n"
)
VALID_ROW = (
	"| Set Tatum API key | secret | `TATUM_API_KEY` | `backend/tatum.py:new` | unset "
	"| sweeper logs `tatum_disabled` and skips | `/verify-activation`: sweeper run logs a 200 |\n"
)
NONE_ROW = "| None | | | | | | |\n"
VALID_SECTION = "## Activation Gates (human)\n\n" + HEADER + VALID_ROW
NONE_SECTION = "## Activation Gates (human)\n\n" + HEADER + NONE_ROW
INVALID_PLAN = "# Plan\n\n## Risks\n\n- None.\n"


def _import_lint_module():
	spec = importlib.util.spec_from_file_location("lint_plan_activation_gates", SCRIPT_PATH)
	assert spec is not None and spec.loader is not None
	module = importlib.util.module_from_spec(spec)
	sys.modules["lint_plan_activation_gates"] = module
	spec.loader.exec_module(module)
	return module


def _write_plan(temp_root: Path, relative_name: str, markdown_text: str) -> Path:
	plan_path = temp_root / "docs" / "plans" / relative_name
	plan_path.parent.mkdir(parents=True, exist_ok=True)
	plan_path.write_text(markdown_text, encoding="utf-8")
	return plan_path


def _run_main(argv: list[str]) -> tuple[int, str]:
	mod = _import_lint_module()
	stdout_buffer = io.StringIO()
	with contextlib.redirect_stdout(stdout_buffer):
		exit_code = mod.main(argv)
	return exit_code, stdout_buffer.getvalue()


def _lint_text(markdown_text: str) -> tuple[int, str, Path]:
	with tempfile.TemporaryDirectory() as temp_dir_name:
		plan_path = _write_plan(Path(temp_dir_name), "plan.md", markdown_text)
		exit_code, output = _run_main(["--files", str(plan_path)])
		return exit_code, output, plan_path


def _error_lines(output: str) -> list[str]:
	return [line for line in output.splitlines() if line.startswith("::error")]


def _warning_lines(output: str) -> list[str]:
	return [line for line in output.splitlines() if line.startswith("::warning")]


def _git_env(home: Path) -> dict[str, str]:
	env = os.environ.copy()
	for name in GIT_REPO_PINNING_ENV_VARS:
		env.pop(name, None)
	env["HOME"] = str(home)
	env["GIT_CONFIG_NOSYSTEM"] = "1"
	env["GIT_AUTHOR_NAME"] = env["GIT_COMMITTER_NAME"] = "test"
	env["GIT_AUTHOR_EMAIL"] = env["GIT_COMMITTER_EMAIL"] = "test@example.invalid"
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	return env


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
	completed = subprocess.run(
		["git", *args],
		cwd=str(root),
		capture_output=True,
		text=True,
		env=_git_env(root),
		check=False,
	)
	assert completed.returncode == 0, f"git {args} failed: {completed.stderr}"
	return completed


def _run_script(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
	return subprocess.run(
		[sys.executable, str(SCRIPT_PATH), *args],
		cwd=str(root),
		capture_output=True,
		text=True,
		env=_git_env(root),
		check=False,
		timeout=120,
	)


def test_valid_table_passes() -> None:
	exit_code, output, _plan_path = _lint_text("# Plan\n\n" + VALID_SECTION + "\n## Risks\n\n- None.\n")
	assert exit_code == 0, output
	assert _error_lines(output) == []
	assert "PLAN_ACTIVATION_GATES_LINT outcome=ok files=1 errors=0 warnings=0" in output


def test_valid_none_row_passes() -> None:
	exit_code, output, _plan_path = _lint_text("# Plan\n\n" + NONE_SECTION)
	assert exit_code == 0, output
	assert _error_lines(output) == []


def test_missing_section_errors() -> None:
	exit_code, output, plan_path = _lint_text(INVALID_PLAN)
	assert exit_code == 1
	errors = _error_lines(output)
	assert len(errors) == 1, output
	assert errors[0].startswith(f"::error file={plan_path.as_posix()},line=1::PLAN_ACTIVATION_GATES_LINT")
	assert "`None`" in errors[0]
	assert "outcome=errors" in output


def test_missing_table_errors() -> None:
	exit_code, output, _plan_path = _lint_text(
		"# Plan\n\n## Activation Gates (human)\n\nNo table here.\n\n## Risks\n"
	)
	assert exit_code == 1
	errors = _error_lines(output)
	assert len(errors) == 1 and ",line=3::" in errors[0], output
	assert "no table" in errors[0]


def test_header_only_table_errors() -> None:
	exit_code, output, _plan_path = _lint_text("# Plan\n\n## Activation Gates (human)\n\n" + HEADER)
	assert exit_code == 1
	assert "no rows" in output


def test_bad_header_errors() -> None:
	bad_header = HEADER.replace("| Verified by |", "| Checked by |")
	exit_code, output, _plan_path = _lint_text(
		"# Plan\n\n## Activation Gates (human)\n\n" + bad_header + VALID_ROW
	)
	assert exit_code == 1
	errors = _error_lines(output)
	assert len(errors) == 1, output
	assert ",line=5::" in errors[0]
	assert "header must be exactly" in errors[0]


def test_delimiter_cell_count_mismatch_errors() -> None:
	exit_code, output, _plan_path = _lint_text(
		"# Plan\n\n## Activation Gates (human)\n\n" + HEADER.replace("|---|---|---|---|---|---|---|", "|---|") + VALID_ROW
	)
	assert exit_code == 1, output
	errors = _error_lines(output)
	assert len(errors) == 1 and "delimiter row" in errors[0], output


def test_second_table_in_section_errors() -> None:
	bad_second_table = "| Set X | password | `` | a | b | c | d |\n"
	exit_code, output, _plan_path = _lint_text(
		"# Plan\n\n" + NONE_SECTION + "\n" + HEADER + bad_second_table + "\n## Risks\n"
	)
	assert exit_code == 1, output
	errors = _error_lines(output)
	assert len(errors) == 1 and ",line=9::" in errors[0] and "exactly one table" in errors[0], output


def test_empty_table_followed_by_second_table_reports_both() -> None:
	exit_code, output, _plan_path = _lint_text(
		"# Plan\n\n## Activation Gates (human)\n\n" + HEADER + "\n" + HEADER + VALID_ROW + "\n## Risks\n"
	)
	assert exit_code == 1, output
	errors = _error_lines(output)
	assert len(errors) == 2, output
	assert any("no rows" in line for line in errors), output
	assert any(",line=8::" in line and "exactly one table" in line for line in errors), output


def test_short_header_with_matching_delimiter_reports_header() -> None:
	short_header = "| Action | Kind | Name |\n|---|---|---|\n"
	exit_code, output, _plan_path = _lint_text(
		"# Plan\n\n## Activation Gates (human)\n\n" + short_header + "| Set X | secret | `X` |\n"
	)
	assert exit_code == 1, output
	assert "header must be exactly" in output and "delimiter row" not in output, output


def test_bad_kind_errors() -> None:
	exit_code, output, _plan_path = _lint_text(
		"# Plan\n\n" + VALID_SECTION.replace("| secret |", "| password |")
	)
	assert exit_code == 1
	errors = _error_lines(output)
	assert len(errors) == 1, output
	assert ",line=7::" in errors[0]
	assert "`password`" in errors[0] and "repo-var" in errors[0]


def test_empty_name_errors() -> None:
	exit_code, output, _plan_path = _lint_text(
		"# Plan\n\n" + VALID_SECTION.replace("| `TATUM_API_KEY` |", "| `` |")
	)
	assert exit_code == 1
	errors = _error_lines(output)
	assert len(errors) == 1 and "`Name` is empty" in errors[0], output


def test_mixed_none_errors() -> None:
	exit_code, output, _plan_path = _lint_text(
		"# Plan\n\n## Activation Gates (human)\n\n" + HEADER + NONE_ROW + VALID_ROW
	)
	assert exit_code == 1
	errors = _error_lines(output)
	assert len(errors) == 1, output
	assert ",line=7::" in errors[0] and "only row" in errors[0]


def test_warning_only_hit_exits_zero() -> None:
	exit_code, output, plan_path = _lint_text(
		"# Plan\n\n" + VALID_SECTION + "\n## Implementation Steps\n\n1. The operator must set X.\n"
	)
	assert exit_code == 0, output
	assert _error_lines(output) == []
	warnings = _warning_lines(output)
	assert len(warnings) == 1, output
	assert warnings[0].startswith(f"::warning file={plan_path.as_posix()},line=11::PLAN_ACTIVATION_GATES_LINT")
	assert "operator must" in warnings[0]
	assert "outcome=warnings" in output


def test_each_wording_pattern_warns_in_phase_section() -> None:
	phrases = (
		"operator runs the job",
		"manual QA pass",
		"human sign-off",
		"gh secret set FOO",
		"provide the token",
	)
	body = "".join(f"- {phrase}\n" for phrase in phrases)
	exit_code, output, _plan_path = _lint_text(
		"# Plan\n\n" + VALID_SECTION + "\n## Phases & Merge Strategy\n\n### Phase 1\n\n" + body
	)
	assert exit_code == 0, output
	assert len(_warning_lines(output)) == len(phrases), output


def test_wording_outside_phase_sections_is_ignored() -> None:
	exit_code, output, _plan_path = _lint_text(
		"# Plan\n\n" + VALID_SECTION + "\n## Risks\n\n- The operator must set X.\n"
	)
	assert exit_code == 0
	assert _warning_lines(output) == []


def test_fenced_code_false_positives() -> None:
	fenced_sample = "# Plan\n\n```md\n" + VALID_SECTION + "```\n"
	exit_code, output, _plan_path = _lint_text(fenced_sample)
	assert exit_code == 1
	assert "missing `## Activation Gates (human)` section" in output

	fenced_wording = (
		"# Plan\n\n" + VALID_SECTION
		+ "\n## Implementation Steps\n\n```bash\ngh secret set FOO\n```\n"
	)
	exit_code, output, _plan_path = _lint_text(fenced_wording)
	assert exit_code == 0, output
	assert _warning_lines(output) == []


def test_nested_fence_example_does_not_satisfy_lint() -> None:
	nested_example = (
		"# Plan\n\n````md\n```bash\necho hi\n```\n" + VALID_SECTION + "````\n"
	)
	exit_code, output, _plan_path = _lint_text(nested_example)
	assert exit_code == 1, output
	assert "missing `## Activation Gates (human)` section" in output

	tilde_inside_backticks = (
		"# Plan\n\n```\n~~~\n" + VALID_SECTION + "```\n\n" + VALID_SECTION
	)
	exit_code, output, _plan_path = _lint_text(tilde_inside_backticks)
	assert exit_code == 0, output
	assert _error_lines(output) == []


def test_annotation_message_escapes_newlines() -> None:
	mod = _import_lint_module()
	buffer = io.StringIO()
	mod._emit("error", Path("docs/plans/a,b.md"), 3, "bad\n::add-mask::x 100%", stream=buffer)
	rendered = buffer.getvalue()
	assert rendered.count("\n") == 1
	assert "%0A::add-mask::x 100%25" in rendered
	assert rendered.startswith("::error file=docs/plans/a%2Cb.md,line=3::PLAN_ACTIVATION_GATES_LINT")


def test_unreadable_file_errors() -> None:
	exit_code, output = _run_main(["--files", "/nonexistent/docs/plans/missing.md"])
	assert exit_code == 1
	assert "could not read plan file (FileNotFoundError)" in output


def test_no_files_prints_no_plans() -> None:
	exit_code, output = _run_main(["--files"])
	assert exit_code == 0
	assert output == "PLAN_ACTIVATION_GATES_LINT outcome=no_plans\n"


def _init_repo(root: Path) -> None:
	_git(root, "init", "-q", "-b", "main")
	_write_plan(root, "old.md", "# Old\n\n" + VALID_SECTION)
	_write_plan(root, "gone.md", INVALID_PLAN)
	_write_plan(root, "untouched.md", INVALID_PLAN)
	_git(root, "add", "-A")
	_git(root, "commit", "-q", "-m", "base")
	_git(root, "checkout", "-q", "-b", "feature")


def test_base_ref_selects_added_and_modified_plans() -> None:
	with tempfile.TemporaryDirectory() as temp_dir_name:
		root = Path(temp_dir_name)
		_init_repo(root)
		_write_plan(root, "old.md", INVALID_PLAN)
		_write_plan(root, "new.md", "# New\n\n" + NONE_SECTION)
		(root / "docs" / "plans" / "gone.md").unlink()
		_write_plan(root, "sub/nested.md", INVALID_PLAN)
		(root / "docs" / "other.md").write_text(INVALID_PLAN, encoding="utf-8")
		_git(root, "add", "-A")
		_git(root, "commit", "-q", "-m", "change")

		completed = _run_script(root, "--base-ref", "main")
		output = completed.stdout
		assert completed.returncode == 1, output + completed.stderr
		errors = _error_lines(output)
		assert errors and all("file=docs/plans/old.md," in line for line in errors), output
		for excluded in ("untouched.md", "gone.md", "nested.md", "other.md", "new.md,"):
			assert excluded not in output, output
		assert "files=2" in output


def test_base_ref_selects_renamed_and_non_ascii_plans() -> None:
	with tempfile.TemporaryDirectory() as temp_dir_name:
		root = Path(temp_dir_name)
		_init_repo(root)
		_git(root, "mv", "docs/plans/untouched.md", "docs/plans/renamed.md")
		_write_plan(root, "renamed.md", INVALID_PLAN + "\n- edited\n")
		_write_plan(root, "caf\u00e9.md", INVALID_PLAN)
		_git(root, "add", "-A")
		_git(root, "commit", "-q", "-m", "rename")

		completed = _run_script(root, "--base-ref", "main")
		output = completed.stdout
		assert completed.returncode == 1, output + completed.stderr
		assert "file=docs/plans/renamed.md," in output, output
		assert "file=docs/plans/caf\u00e9.md," in output, output
		assert "files=2" in output, output


def test_base_ref_selects_plan_names_git_would_quote() -> None:
	with tempfile.TemporaryDirectory() as temp_dir_name:
		root = Path(temp_dir_name)
		_init_repo(root)
		_write_plan(root, 'quo"te.md', INVALID_PLAN)
		_git(root, "add", "-A")
		_git(root, "commit", "-q", "-m", "quoted")

		completed = _run_script(root, "--base-ref", "main")
		output = completed.stdout
		assert completed.returncode == 1, output + completed.stderr
		assert 'file=docs/plans/quo"te.md,' in output, output
		assert "files=1" in output, output


def test_base_ref_with_no_plan_changes_prints_no_plans() -> None:
	with tempfile.TemporaryDirectory() as temp_dir_name:
		root = Path(temp_dir_name)
		_init_repo(root)
		(root / "README.md").write_text("hi\n", encoding="utf-8")
		_git(root, "add", "-A")
		_git(root, "commit", "-q", "-m", "readme")

		completed = _run_script(root, "--base-ref", "main")
		assert completed.returncode == 0, completed.stdout + completed.stderr
		assert completed.stdout.strip() == "PLAN_ACTIVATION_GATES_LINT outcome=no_plans"


def test_base_ref_git_failure_fails_closed() -> None:
	with tempfile.TemporaryDirectory() as temp_dir_name:
		root = Path(temp_dir_name)
		_init_repo(root)

		completed = _run_script(root, "--base-ref", "does-not-exist")
		assert completed.returncode == 1
		assert "::error::PLAN_ACTIVATION_GATES_LINT outcome=git_diff_failed base_ref=does-not-exist" in completed.stdout


def test_base_ref_rejects_option_like_ref() -> None:
	mod = _import_lint_module()
	stdout_buffer = io.StringIO()
	with mock.patch.object(mod.subprocess, "run") as run_mock, contextlib.redirect_stdout(stdout_buffer):
		exit_code = mod.main(["--base-ref=--output=x"])
	assert exit_code == 1
	run_mock.assert_not_called()
	assert "outcome=git_diff_failed" in stdout_buffer.getvalue()


def main() -> int:
	try:
		sys.stdout.reconfigure(line_buffering=True)
	except Exception:
		pass
	test_functions = [value for key, value in sorted(globals().items()) if key.startswith("test_")]
	passed = 0
	failed = 0
	for test_function in test_functions:
		test_name = test_function.__name__
		try:
			test_function()
			print(f"  PASS  {test_name}", flush=True)
			passed += 1
		except Exception as exc:
			print(f"  FAIL  {test_name}: {exc}", flush=True)
			failed += 1
	print(f"\n{passed} passed, {failed} failed, {passed + failed} total", flush=True)
	return 1 if failed > 0 else 0


if __name__ == "__main__":
	raise SystemExit(main())
