#!/usr/bin/env python3
"""Parser tests for scripts/review_parse_consolidator.sh."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
PARSER_SCRIPT = REPO_ROOT / "scripts" / "review_parse_consolidator.sh"
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "review_pipeline"


def _skip_unless_gawk() -> None:
	# The review scripts use gawk-only match() capture arrays; mawk (the
	# default awk in some containers) cannot run them. GitHub's ubuntu
	# runners ship gawk, so CI still runs these tests.
	if shutil.which("gawk") is None:
		raise unittest.SkipTest("gawk is required by the review ledger/parser scripts")


def _run_parser(
	workspace_dir: Path,
	consolidator_fixture: str,
	failopen: str = "1",
) -> tuple[subprocess.CompletedProcess[str], Path]:
	_skip_unless_gawk()
	env = os.environ.copy()
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	for git_var in (
		"GIT_DIR",
		"GIT_WORK_TREE",
		"GIT_INDEX_FILE",
		"GIT_OBJECT_DIRECTORY",
		"GIT_ALTERNATE_OBJECT_DIRECTORIES",
		"BASH_ENV",
		"ENV",
	):
		env.pop(git_var, None)

	workspace_dir.mkdir(parents=True, exist_ok=True)
	runtime_dir = workspace_dir / "runtime"
	runtime_dir.mkdir(parents=True, exist_ok=True)
	(workspace_dir / "src").mkdir(parents=True, exist_ok=True)
	(workspace_dir / "src" / "module.py").write_text(
		"line1\nline2\nline3\nline4\nline5\nline6\nline7\nline8\nline9\nline10\n",
		encoding="utf-8",
	)

	subprocess.run(["git", "init", "-q", "-b", "main"], cwd=workspace_dir, check=True, env=env)
	for key, value in (
		("user.email", "test@local"),
		("user.name", "test"),
		("commit.gpgsign", "false"),
	):
		subprocess.run(["git", "config", key, value], cwd=workspace_dir, check=True, env=env)
	subprocess.run(["git", "add", "src/module.py"], cwd=workspace_dir, check=True, env=env)
	subprocess.run(
		["git", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "seed"],
		cwd=workspace_dir,
		check=True,
		env=env,
	)

	shutil.copy2(FIXTURES / consolidator_fixture, runtime_dir / "consolidator_raw.txt")
	shutil.copy2(FIXTURES / "reviewer_bundle.txt", runtime_dir / "reviewer_bundle.txt")

	env["RUNTIME_DIR"] = str(runtime_dir)
	env["REVIEW_PARSER_FAILOPEN"] = failopen

	result = subprocess.run(
		["bash", str(PARSER_SCRIPT)],
		cwd=workspace_dir,
		env=env,
		capture_output=True,
		text=True,
	)
	return result, runtime_dir


def _load_kv_file(path: Path) -> dict[str, str]:
	pairs: dict[str, str] = {}
	for raw in path.read_text(encoding="utf-8").splitlines():
		if "=" not in raw:
			continue
		k, v = raw.split("=", 1)
		pairs[k] = v
	return pairs


def test_well_formed_block_parses_and_deterministic() -> None:
	with tempfile.TemporaryDirectory() as td:
		tmp_root = Path(td)
		first, runtime = _run_parser(tmp_root / "first", "consolidator_well_formed.txt")
		assert first.returncode == 0, first.stderr
		issues_first = (runtime / "review_issues.txt").read_text(encoding="utf-8")
		stats_first = (runtime / "parser_stats.txt").read_text(encoding="utf-8")
		stats_map = _load_kv_file(runtime / "parser_stats.txt")
		assert "=== ISSUE 001 ===" in issues_first
		assert "=== ISSUE PASSTHROUGH 001 ===" in issues_first
		assert stats_map["parsed_blocks"] == "1"
		assert stats_map["passthrough_blocks"] == "2"
		assert stats_map["anchors_total"] == "4"
		assert stats_map["anchors_covered"] == "2"
		assert stats_map["line_unverified"] == "0"
		assert stats_map["parse_failed"] == "0"

		second, runtime_second = _run_parser(tmp_root / "second", "consolidator_well_formed.txt")
		assert second.returncode == 0, second.stderr
		assert issues_first == (runtime_second / "review_issues.txt").read_text(encoding="utf-8")
		assert stats_first == (runtime_second / "parser_stats.txt").read_text(encoding="utf-8")


def test_malformed_missing_file_degrades_to_passthrough() -> None:
	with tempfile.TemporaryDirectory() as td:
		result, runtime = _run_parser(Path(td), "consolidator_malformed_missing_file.txt")
		assert result.returncode == 0
		stats = _load_kv_file(runtime / "parser_stats.txt")
		issues = (runtime / "review_issues.txt").read_text(encoding="utf-8")
		assert stats["parsed_blocks"] == "0"
		assert stats["dropped_invalid_file"] == "1"
		assert stats["passthrough_blocks"] == "4"
		assert "=== ISSUE PASSTHROUGH 004 ===" in issues


def test_path_traversal_block_is_dropped() -> None:
	with tempfile.TemporaryDirectory() as td:
		result, runtime = _run_parser(Path(td), "consolidator_path_traversal.txt")
		assert result.returncode == 0
		stats = _load_kv_file(runtime / "parser_stats.txt")
		issues = (runtime / "review_issues.txt").read_text(encoding="utf-8")
		assert stats["parsed_blocks"] == "0"
		assert stats["dropped_invalid_file"] == "1"
		assert "../secrets.txt" not in issues


def test_anchor_mismatch_tags_line_unverified_and_preserves_passthrough() -> None:
	with tempfile.TemporaryDirectory() as td:
		result, runtime = _run_parser(Path(td), "consolidator_anchor_mismatch.txt")
		assert result.returncode == 0
		stats = _load_kv_file(runtime / "parser_stats.txt")
		issues = (runtime / "review_issues.txt").read_text(encoding="utf-8")
		assert stats["parsed_blocks"] == "1"
		assert stats["line_unverified"] == "1"
		assert stats["anchors_covered"] == "0"
		assert stats["passthrough_blocks"] == "4"
		assert "PARSER_TAGS: LINE_UNVERIFIED" in issues
		assert "=== ISSUE PASSTHROUGH 004 ===" in issues


def test_unterminated_block_is_recovered_at_eof() -> None:
	with tempfile.TemporaryDirectory() as td:
		result, runtime = _run_parser(Path(td), "consolidator_unterminated_block.txt")
		assert result.returncode == 0, result.stderr
		stats = _load_kv_file(runtime / "parser_stats.txt")
		issues = (runtime / "review_issues.txt").read_text(encoding="utf-8")
		assert stats["parsed_blocks"] == "1"
		assert stats["dropped_unknown_reason"] == "0"
		assert "=== ISSUE 001 ===" in issues
		assert "CLASSIFICATION: must-fix" in issues
		assert "=== END ISSUE 001 ===" in issues


def test_missing_severity_defaults_high_fail_open() -> None:
	with tempfile.TemporaryDirectory() as td:
		result, runtime = _run_parser(Path(td), "consolidator_missing_severity.txt")
		assert result.returncode == 0, result.stderr
		issues = (runtime / "review_issues.txt").read_text(encoding="utf-8")
		assert "SEVERITY: high" in issues
		assert "REVIEWER_SEVERITY_DEFAULT issue=007 default=high reason=missing_severity" in result.stderr


def test_fail_open_when_no_markers_emits_passthrough_anchors() -> None:
	with tempfile.TemporaryDirectory() as td:
		result, runtime = _run_parser(Path(td), "consolidator_garbled.txt", failopen="1")
		assert result.returncode == 0
		stats = _load_kv_file(runtime / "parser_stats.txt")
		issues = (runtime / "review_issues.txt").read_text(encoding="utf-8")
		assert stats["parse_failed"] == "1"
		assert stats["parse_error"] == "no_issue_markers"
		assert stats["parsed_blocks"] == "0"
		assert stats["passthrough_blocks"] == "4"
		assert stats["anchors_total"] == "4"
		assert stats["anchors_covered"] == "0"
		assert "=== ISSUE PASSTHROUGH 004 ===" in issues


def test_fail_closed_when_no_markers_exits_nonzero() -> None:
	with tempfile.TemporaryDirectory() as td:
		result, runtime = _run_parser(Path(td), "consolidator_garbled.txt", failopen="0")
		assert result.returncode == 3
		stats = _load_kv_file(runtime / "parser_stats.txt")
		issues = (runtime / "review_issues.txt").read_text(encoding="utf-8")
		assert issues == ""
		assert stats["parse_failed"] == "1"
		assert stats["parse_error"] == "no_issue_markers"


def test_change_site_none_passes_through() -> None:
	# Issue #10438: `CHANGE_SITE: none` is kept right after MERGED_FROM; any
	# other value (wrong case, unknown word) is dropped so the output is
	# byte-identical to a block without the field.
	with tempfile.TemporaryDirectory() as td:
		tmp_root = Path(td)
		result, runtime = _run_parser(tmp_root / "marked", "consolidator_change_site.txt")
		assert result.returncode == 0, result.stderr
		issues = (runtime / "review_issues.txt").read_text(encoding="utf-8")
		assert "MERGED_FROM: 004\nCHANGE_SITE: none\nEVIDENCE:\n" in issues
		assert "UNRECOGNISED" not in issues

		baseline, runtime_base = _run_parser(tmp_root / "base", "consolidator_well_formed.txt")
		assert baseline.returncode == 0, baseline.stderr
		expected = (runtime_base / "review_issues.txt").read_text(encoding="utf-8")
		assert "CHANGE_SITE" not in expected
		for name, fixture in (("case", "consolidator_change_site_wrong_case.txt"), ("word", "consolidator_change_site_unknown_value.txt")):
			other, runtime_other = _run_parser(tmp_root / name, fixture)
			assert other.returncode == 0, other.stderr
			assert (runtime_other / "review_issues.txt").read_text(encoding="utf-8") == expected


def main() -> int:
	test_funcs = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
	passed = 0
	failed = 0
	skipped = 0
	for func in test_funcs:
		name = func.__name__
		try:
			func()
			print(f"  PASS  {name}")
			passed += 1
		except unittest.SkipTest as exc:
			print(f"  SKIP  {name}: {exc}")
			skipped += 1
		except Exception as exc:
			print(f"  FAIL  {name}: {exc}")
			failed += 1

	print(f"\n{passed} passed, {failed} failed, {skipped} skipped, {passed + failed + skipped} total")
	return 1 if failed > 0 else 0


if __name__ == "__main__":
	raise SystemExit(main())
