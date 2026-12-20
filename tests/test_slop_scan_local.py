#!/usr/bin/env python3
"""Tests for the local slop-scan helper."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "slop_scan"

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import slop_scan_local  # noqa: E402


def _result_for_fixture(path: Path) -> dict:
	relative_path = path.relative_to(REPO_ROOT).as_posix()
	return slop_scan_local.collect_scan_result([relative_path], REPO_ROOT, restrict_scope=False)


def _temporary_test_dir():
	import os
	import tempfile

	try:
		return tempfile.TemporaryDirectory(prefix="slop-scan-local-")
	except (FileNotFoundError, PermissionError) as first_error:
		last_error = first_error
		for fallback_dir, prefix in (
			(REPO_ROOT, ".slop-scan-local-"),
			(os.environ.get("RUNNER_TEMP"), "slop-scan-local-"),
		):
			if not fallback_dir:
				continue
			try:
				return tempfile.TemporaryDirectory(prefix=prefix, dir=fallback_dir)
			except (FileNotFoundError, PermissionError) as fallback_error:
				last_error = fallback_error
		raise last_error


def test_empty_catch_around_os_unlink_fixture_emits_expected_finding() -> None:
	result = _result_for_fixture(FIXTURES_DIR / "empty_catch_around_os_unlink.py")

	assert result["collection_status"] == "ok"
	assert result["suppressed_findings"] == []
	assert any(finding["rule_id"] == "empty_catch_file_op" for finding in result["findings"])


def test_safe_unlink_quiet_cleanup_fixture_is_suppressed() -> None:
	result = _result_for_fixture(FIXTURES_DIR / "safe_unlink_quiet_cleanup.py")

	assert result["collection_status"] == "ok"
	assert result["findings"] == []
	assert any(
		finding["rule_id"] == "empty_catch_file_op"
		and finding.get("not_to_fix_reason") == "best_effort_cleanup_helper"
		for finding in result["suppressed_findings"]
	)


def test_path_variable_unlink_is_treated_as_file_operation(tmp_path: Path) -> None:
	python_file = tmp_path / "scripts" / "example.py"
	python_file.parent.mkdir(parents=True, exist_ok=True)
	python_file.write_text(
		"from pathlib import Path\n\n\n"
		"def remove_temp_file(path):\n"
		"\ttarget = Path(path)\n"
		"\ttry:\n"
		"\t\ttarget.unlink()\n"
		"\texcept:\n"
		"\t\tpass\n",
		encoding="utf-8",
	)

	result = slop_scan_local.collect_scan_result(["scripts/example.py"], tmp_path)

	assert any(finding["rule_id"] == "empty_catch_file_op" for finding in result["findings"])


def test_return_await_inside_async_with_is_not_flagged(tmp_path: Path) -> None:
	python_file = tmp_path / "scripts" / "example.py"
	python_file.parent.mkdir(parents=True, exist_ok=True)
	python_file.write_text(
		"class Response:\n"
		"\tasync def __aenter__(self):\n"
		"\t\treturn self\n\n"
		"\tasync def __aexit__(self, exc_type, exc, tb):\n"
		"\t\treturn False\n\n"
		"\tasync def json(self):\n"
		"\t\treturn {}\n\n\n"
		"async def read_response():\n"
		"\tasync with Response() as response:\n"
		"\t\treturn await response.json()\n",
		encoding="utf-8",
	)

	result = slop_scan_local.collect_scan_result(["scripts/example.py"], tmp_path)

	assert all(finding["rule_id"] != "redundant_return_await" for finding in result["findings"])


def test_python3_heredoc_findings_map_back_to_shell_line_numbers(tmp_path: Path) -> None:
	shell_file = tmp_path / "scripts" / "example.sh"
	shell_file.parent.mkdir(parents=True, exist_ok=True)
	shell_file.write_text(
		"#!/usr/bin/env bash\n"
		"python3 - <<'PY'| cat\n"
		"def remove_temp(path):\n"
		"\ttry:\n"
		"\t\timport os\n"
		"\t\tos.unlink(path)\n"
		"\texcept:\n"
		"\t\tpass\n"
		"PY\n",
		encoding="utf-8",
	)

	result = slop_scan_local.collect_scan_result(["scripts/example.sh"], tmp_path)

	finding = next(finding for finding in result["findings"] if finding["rule_id"] == "empty_catch_file_op")
	assert finding["path"] == "scripts/example.sh"
	assert finding["line"] == 7
	assert finding["source_kind"] == "python_heredoc"


def test_non_constant_expression_statement_without_ast_str(tmp_path: Path) -> None:
	"""Python 3.14 removed ast.Str; a `print(1)` statement must not crash the scan (#9233)."""
	import ast as real_ast
	import json
	import types

	removed_names = {"Str", "Num", "Bytes", "NameConstant", "Ellipsis"}

	class _AstWithoutLegacyNodes(types.ModuleType):
		def __getattr__(self, name):
			if name in removed_names:
				raise AttributeError(f"module 'ast' has no attribute {name!r}")
			return getattr(real_ast, name)

	python_file = tmp_path / "scripts" / "example.py"
	python_file.parent.mkdir(parents=True, exist_ok=True)
	python_file.write_text(
		"import os\n\n"
		"print(1)\n\n\n"
		"def remove_temp_file(path):\n"
		"\tprint(path)\n"
		"\ttry:\n"
		"\t\tos.unlink(path)\n"
		"\texcept:\n"
		"\t\tpass\n",
		encoding="utf-8",
	)
	changed_files = tmp_path / "changed.txt"
	changed_files.write_text("scripts/example.py\n", encoding="utf-8")
	output_file = tmp_path / "out" / "result.json"

	original_ast = slop_scan_local.ast
	original_argv = sys.argv
	slop_scan_local.ast = _AstWithoutLegacyNodes("ast")
	try:
		result = slop_scan_local.collect_scan_result(["scripts/example.py"], tmp_path)
		assert result["collection_status"] == "ok"
		assert "errors" not in result
		assert any(finding["rule_id"] == "empty_catch_file_op" for finding in result["findings"])

		sys.argv = [
			"slop_scan_local.py",
			"--changed-files",
			str(changed_files),
			"--repo-root",
			str(tmp_path),
			"--output",
			str(output_file),
		]
		assert slop_scan_local.main() == 0
	finally:
		slop_scan_local.ast = original_ast
		sys.argv = original_argv

	written = json.loads(output_file.read_text(encoding="utf-8"))
	assert written["scanned_files"] == ["scripts/example.py"]
	assert any(finding["rule_id"] == "empty_catch_file_op" for finding in written["findings"])


def test_load_changed_paths_returns_empty_list_for_missing_file(tmp_path: Path) -> None:
	assert slop_scan_local._load_changed_paths(tmp_path / "missing.txt") == []

	result = slop_scan_local.collect_scan_result([], REPO_ROOT, restrict_scope=False)
	assert result["collection_status"] == "ok"
	assert result["scanned_files"] == []
	assert result["findings"] == []


def test_load_changed_paths_missing_file_returns_empty(tmp_path: Path) -> None:
	assert slop_scan_local._load_changed_paths(tmp_path / "pr_changed_files.txt") == []


def test_load_changed_paths_reads_existing_file(tmp_path: Path) -> None:
	changed = tmp_path / "pr_changed_files.txt"
	changed.write_text("./scripts/a.py\n\nscripts/b.sh\n", encoding="utf-8")
	assert slop_scan_local._load_changed_paths(changed) == ["scripts/a.py", "scripts/b.sh"]


def test_temporary_test_dir_falls_back_to_repo_root_when_system_temp_is_unusable() -> None:
	import tempfile

	original_temporary_directory = tempfile.TemporaryDirectory

	def fake_temporary_directory(*args, **kwargs):
		if "dir" not in kwargs:
			raise FileNotFoundError("No usable temporary directory")
		return original_temporary_directory(*args, **kwargs)

	tempfile.TemporaryDirectory = fake_temporary_directory
	try:
		with _temporary_test_dir() as td:
			assert Path(td).parent == REPO_ROOT
	finally:
		tempfile.TemporaryDirectory = original_temporary_directory


def test_temporary_test_dir_falls_back_to_runner_temp_when_repo_root_fails() -> None:
	import os
	import tempfile

	original_temporary_directory = tempfile.TemporaryDirectory
	original_runner_temp = os.environ.get("RUNNER_TEMP")

	with _temporary_test_dir() as runner_temp_root:
		attempted_dirs: list[Path] = []

		def fake_temporary_directory(*args, **kwargs):
			if "dir" not in kwargs:
				raise FileNotFoundError("No usable temporary directory")
			attempted_dirs.append(Path(kwargs["dir"]))
			if Path(kwargs["dir"]) == REPO_ROOT:
				raise PermissionError("repo root is not writable")
			return original_temporary_directory(*args, **kwargs)

		tempfile.TemporaryDirectory = fake_temporary_directory
		os.environ["RUNNER_TEMP"] = runner_temp_root
		try:
			with _temporary_test_dir() as td:
				assert Path(td).parent == Path(runner_temp_root)
			assert attempted_dirs == [REPO_ROOT, Path(runner_temp_root)]
		finally:
			tempfile.TemporaryDirectory = original_temporary_directory
			if original_runner_temp is None:
				os.environ.pop("RUNNER_TEMP", None)
			else:
				os.environ["RUNNER_TEMP"] = original_runner_temp


def main() -> int:
	import inspect

	test_funcs = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
	passed = 0
	failed = 0

	for func in test_funcs:
		name = func.__name__
		try:
			params = list(inspect.signature(func).parameters)
			if not params:
				func()
			elif params == ["tmp_path"]:
				with _temporary_test_dir() as td:
					func(Path(td))
			else:
				raise TypeError(f"unsupported test signature for {name}: {params}")
			print(f"  PASS  {name}")
			passed += 1
		except AssertionError as e:
			print(f"  FAIL  {name}: {e}")
			failed += 1
		except Exception as e:
			print(f"  ERROR {name}: {type(e).__name__}: {e}")
			failed += 1

	print(f"\n{passed} passed, {failed} failed, {passed + failed} total")
	return 1 if failed > 0 else 0


if __name__ == "__main__":
	raise SystemExit(main())
