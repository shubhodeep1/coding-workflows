#!/usr/bin/env python3
"""Ledger tests for scripts/review_issue_ledger.sh."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
LEDGER_SCRIPT = REPO_ROOT / "scripts" / "review_issue_ledger.sh"
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "review_pipeline"


def _seed_repo(workspace_dir: Path, module_lines: list[str]) -> None:
	workspace_dir.mkdir(parents=True, exist_ok=True)
	(workspace_dir / "src").mkdir(parents=True, exist_ok=True)
	(workspace_dir / "src" / "module.py").write_text("\n".join(module_lines) + "\n", encoding="utf-8")

	subprocess.run(["git", "init", "-q", "-b", "main"], cwd=workspace_dir, check=True)
	for key, value in (
		("user.email", "test@local"),
		("user.name", "test"),
		("commit.gpgsign", "false"),
	):
		subprocess.run(["git", "config", key, value], cwd=workspace_dir, check=True)
	subprocess.run(["git", "add", "src/module.py"], cwd=workspace_dir, check=True)
	subprocess.run(
		["git", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "seed"],
		cwd=workspace_dir,
		check=True,
	)


def _skip_unless_gawk() -> None:
	# The review scripts use gawk-only match() capture arrays; mawk (the
	# default awk in some containers) cannot run them. GitHub's ubuntu
	# runners ship gawk, so CI still runs these tests.
	if shutil.which("gawk") is None:
		raise unittest.SkipTest("gawk is required by the review ledger/parser scripts")


def _run_ledger(
	workspace_dir: Path,
	review_issues_fixture: str,
	iteration: int,
	*,
	persist_limit: int = 2,
	ledger_path: str = ".ai/review_issue_ledger.txt",
	floor_tags_fixture: str | None = None,
	review_ledger_enabled: str = "1",
	review_issues_text: str | None = None,
	unreachable_enabled: str | None = None,
	skip_nonactionable: str | None = None,
	paired_live_copy_residual: str | None = None,
	workflow_source_repo: str | None = None,
	skip_non_blocking: str | None = None,
) -> subprocess.CompletedProcess[str]:
	_skip_unless_gawk()
	runtime_dir = workspace_dir / "runtime"
	runtime_dir.mkdir(parents=True, exist_ok=True)

	if review_issues_text is None:
		shutil.copy2(FIXTURES / review_issues_fixture, runtime_dir / "review_issues.txt")
	else:
		(runtime_dir / "review_issues.txt").write_text(review_issues_text, encoding="utf-8")
	if floor_tags_fixture is not None:
		shutil.copy2(FIXTURES / floor_tags_fixture, runtime_dir / "floor_tags.txt")

	env = os.environ.copy()
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	env["RUNTIME_DIR"] = str(runtime_dir)
	env["PR_NUMBER"] = "4242"
	env["AUTOFIX_ITERATION"] = str(iteration)
	env["REVIEW_LEDGER_PERSIST_LIMIT"] = str(persist_limit)
	env["REVIEW_LEDGER_PATH"] = ledger_path
	env["REVIEW_LEDGER_ENABLED"] = review_ledger_enabled
	env["REVIEW_ISSUES_FILE"] = str(runtime_dir / "review_issues.txt")
	env["LEDGER_STATUS_FILE"] = str(runtime_dir / "ledger_status.txt")
	env["FLOOR_TAGS_FILE"] = str(runtime_dir / "floor_tags.txt")
	if unreachable_enabled is not None:
		env["REVIEW_UNREACHABLE_FOLLOWUP_ENABLED"] = unreachable_enabled
	if skip_nonactionable is not None:
		env["REVIEW_UNREACHABLE_SKIP_NONACTIONABLE"] = skip_nonactionable
	# Issue #10721: set or pop both keys so a CI job environment cannot flip
	# the paired-live-copy branch.
	for env_key, env_value in (
		("REVIEW_UNREACHABLE_PAIRED_LIVE_COPY_RESIDUAL_ENABLED", paired_live_copy_residual),
		("IS_WORKFLOW_SOURCE_REPO", workflow_source_repo),
		# Issue #11985: set or pop so a CI job environment cannot flip it.
		("REVIEW_UNREACHABLE_SKIP_NON_BLOCKING", skip_non_blocking),
	):
		if env_value is None:
			env.pop(env_key, None)
		else:
			env[env_key] = env_value

	return subprocess.run(
		["bash", str(LEDGER_SCRIPT)],
		cwd=workspace_dir,
		env=env,
		capture_output=True,
		text=True,
	)


def _parse_ledger_entries(ledger_path: Path) -> dict[str, dict[str, str]]:
	entries: dict[str, dict[str, str]] = {}
	if not ledger_path.exists():
		return entries
	current_id = ""
	in_editor_outcomes = False
	editor_outcome_lines: list[str] = []
	for raw in ledger_path.read_text(encoding="utf-8").splitlines():
		line = raw.strip("\n")
		if line.startswith("=== ENTRY ") and line.endswith(" ==="):
			current_id = line[len("=== ENTRY ") : -len(" ===")]
			entries[current_id] = {}
			in_editor_outcomes = False
			editor_outcome_lines = []
			continue
		if line == "=== END ENTRY ===":
			if current_id and in_editor_outcomes:
				entries[current_id]["EDITOR_OUTCOMES"] = "\n".join(editor_outcome_lines)
			current_id = ""
			in_editor_outcomes = False
			editor_outcome_lines = []
			continue
		if not current_id:
			continue
		if in_editor_outcomes:
			if line.startswith("  "):
				editor_outcome_lines.append(line[2:])
				continue
			entries[current_id]["EDITOR_OUTCOMES"] = "\n".join(editor_outcome_lines)
			in_editor_outcomes = False
		if line.startswith("EDITOR_OUTCOMES:"):
			payload = line.split(":", 1)[1].strip()
			if payload:
				entries[current_id]["EDITOR_OUTCOMES"] = payload
			else:
				in_editor_outcomes = True
				editor_outcome_lines = []
			continue
		if ":" in line:
			k, v = line.split(":", 1)
			entries[current_id][k.strip()] = v.strip()
	if current_id and in_editor_outcomes:
		entries[current_id]["EDITOR_OUTCOMES"] = "\n".join(editor_outcome_lines)
	return entries


def _parse_status_rows(path: Path) -> list[list[str]]:
	if not path.exists():
		return []
	rows: list[list[str]] = []
	for raw in path.read_text(encoding="utf-8").splitlines():
		if not raw.strip():
			continue
		rows.append(raw.split("\t"))
	return rows


def _first_issue_id(entries: dict[str, dict[str, str]]) -> str:
	ids = sorted(entries)
	assert ids, "ledger has no entries"
	return ids[0]


def test_lifecycle_and_persist_limit_transition() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_repo(
			workspace,
			[
				"def sample(a, b):",
				"    total = a + b",
				"    return total",
			],
		)

		first = _run_ledger(workspace, "review_issues_single_security.txt", 1, persist_limit=2)
		assert first.returncode == 0, first.stderr
		ledger_entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		issue_id = _first_issue_id(ledger_entries)
		assert ledger_entries[issue_id]["STATUS"] == "NEW"
		assert ledger_entries[issue_id]["PERSIST_COUNT"] == "1"

		second = _run_ledger(workspace, "review_issues_single_security.txt", 2, persist_limit=2)
		assert second.returncode == 0, second.stderr
		ledger_entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		assert ledger_entries[issue_id]["STATUS"] == "accepted-residual"
		assert ledger_entries[issue_id]["PERSIST_COUNT"] == "2"
		status_rows = _parse_status_rows(workspace / "runtime" / "ledger_status.txt")
		assert status_rows[0][1] == "accepted-residual"
		assert status_rows[0][2] == "2"
		filtered_review_issues = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
		assert "=== ISSUE 001 ===" not in filtered_review_issues
		assert "=== RESIDUAL ISSUE 001 ===" in filtered_review_issues
		assert f"LEDGER_ISSUE_ID: {issue_id}" in filtered_review_issues



def test_present_absent_fixed_then_resurgent() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_repo(
			workspace,
			[
				"def sample(a, b):",
				"    total = a + b",
				"    return total",
			],
		)

		first = _run_ledger(workspace, "review_issues_single_security.txt", 1, persist_limit=5)
		assert first.returncode == 0, first.stderr
		ledger_entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		issue_id = _first_issue_id(ledger_entries)

		second = _run_ledger(workspace, "review_issues_empty.txt", 2, persist_limit=5)
		assert second.returncode == 0, second.stderr
		ledger_entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		assert ledger_entries[issue_id]["STATUS"] == "FIXED"
		assert ledger_entries[issue_id]["LAST_SEEN_ITERATION"] == "2"

		third = _run_ledger(workspace, "review_issues_single_security.txt", 3, persist_limit=5)
		assert third.returncode == 0, third.stderr
		ledger_entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		assert ledger_entries[issue_id]["STATUS"] == "RESURGENT"
		assert ledger_entries[issue_id]["PERSIST_COUNT"] == "1"



def test_hash_stable_on_whitespace_comment_churn_and_diverges_on_lens() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_repo(
			workspace,
			[
				"def sample(a, b):",
				"    total = a + b",
				"    return total",
			],
		)

		base = _run_ledger(workspace, "review_issues_single_security.txt", 1, persist_limit=5)
		assert base.returncode == 0, base.stderr
		entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		base_id = _first_issue_id(entries)

		(workspace / "src" / "module.py").write_text(
			"\n".join(
				[
					"def sample(a, b):",
					"    total    =    a + b     # cosmetic comment",
					"    return total",
				]
			)
			+ "\n",
			encoding="utf-8",
		)
		stable = _run_ledger(workspace, "review_issues_single_security.txt", 2, persist_limit=5)
		assert stable.returncode == 0, stable.stderr
		entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		assert base_id in entries

		lens_change = _run_ledger(workspace, "review_issues_single_correctness.txt", 3, persist_limit=5)
		assert lens_change.returncode == 0, lens_change.stderr
		entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		ids = sorted(entries)
		assert len(ids) == 2
		assert base_id in ids
		other = [x for x in ids if x != base_id][0]
		assert entries[other]["LENS"] == "CORRECTNESS & LOGIC"
		assert entries[base_id]["STATUS"] == "FIXED"



def test_hash_ignores_line_range_end() -> None:
	"""Only the range start feeds the anchor fingerprint, so `LINES: 2` and
	`LINES: 2-3` must keep the same issue id."""
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_repo(
			workspace,
			[
				"def sample(a, b):",
				"    total = a + b",
				"    return total",
			],
		)

		fixture_text = (FIXTURES / "review_issues_single_security.txt").read_text(encoding="utf-8")
		assert "LINES: 2\n" in fixture_text
		first = _run_ledger(workspace, "review_issues_single_security.txt", 1, persist_limit=5)
		assert first.returncode == 0, first.stderr
		entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		base_id = _first_issue_id(entries)

		ranged_text = fixture_text.replace("LINES: 2\n", "LINES: 2-3\n", 1)
		second = _run_ledger(
			workspace,
			"review_issues_single_security.txt",
			2,
			persist_limit=5,
			review_issues_text=ranged_text,
		)
		assert second.returncode == 0, second.stderr
		entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		assert sorted(entries) == [base_id]
		assert entries[base_id]["STATUS"] == "PERSISTING"
		assert entries[base_id]["LINES"] == "2-3"



def test_malformed_prior_ledger_resets_fail_open() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_repo(
			workspace,
			[
				"def sample(a, b):",
				"    total = a + b",
				"    return total",
			],
		)

		ledger_path = workspace / ".ai" / "review_issue_ledger.txt"
		ledger_path.parent.mkdir(parents=True, exist_ok=True)
		ledger_path.write_text("this is malformed\n", encoding="utf-8")

		result = _run_ledger(workspace, "review_issues_single_security.txt", 2, persist_limit=5)
		assert result.returncode == 0, result.stderr
		assert "ledger_reset=1" in result.stderr
		entries = _parse_ledger_entries(ledger_path)
		issue_id = _first_issue_id(entries)
		assert entries[issue_id]["STATUS"] == "NEW"
		assert entries[issue_id]["FIRST_SEEN_ITERATION"] == "2"



def test_hash_collision_suffix_and_log_signal() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_repo(
			workspace,
			[
				"def sample(a, b):",
				"    total = a + b",
				"    return total",
			],
		)

		result = _run_ledger(
			workspace,
			"review_issues_two_collision_same_hash.txt",
			1,
			persist_limit=5,
		)
		assert result.returncode == 0, result.stderr
		assert "hash_collision=1" in result.stderr
		entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		ids = sorted(entries)
		assert len(ids) == 2
		assert any(":" in issue_id for issue_id in ids)
		status_rows = _parse_status_rows(workspace / "runtime" / "ledger_status.txt")
		for row in status_rows:
			assert len(row) == 6



def test_ledger_status_schema_and_sorting() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_repo(
			workspace,
			[
				"def sample(a, b):",
				"    total = a + b",
				"    return total",
			],
		)
		result = _run_ledger(workspace, "review_issues_two_distinct.txt", 1, persist_limit=5)
		assert result.returncode == 0, result.stderr
		rows = _parse_status_rows(workspace / "runtime" / "ledger_status.txt")
		assert len(rows) == 2
		ids = [row[0] for row in rows]
		assert ids == sorted(ids)
		for row in rows:
			assert len(row) == 6
			assert row[1] in {"NEW", "PERSISTING", "FIXED", "RESURGENT", "accepted-residual"}
			assert row[2].isdigit()
			assert ":" in row[3]


def test_multiline_current_code_round_trip() -> None:
	_skip_unless_gawk()
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_repo(
			workspace,
			[
				"def sample(a, b):",
				"    total = a + b",
				"    return total",
			],
		)

		runtime_dir = workspace / "runtime"
		runtime_dir.mkdir(parents=True, exist_ok=True)
		(runtime_dir / "review_issues.txt").write_text(
			"\n".join(
				[
					"=== ISSUE 001 ===",
					"FILE: src/module.py",
					"LINES: 2",
					"LENS: SECURITY",
					"SEVERITY: high",
					"CLASSIFICATION: actionable",
					"CURRENT_CODE:",
					"  if user_input == \\\"\\\":",
					"      return \\\"skip\\\"",
					"=== END ISSUE 001 ===",
				]
			)
			+ "\n",
			encoding="utf-8",
		)

		env = os.environ.copy()
		env["PYTHONDONTWRITEBYTECODE"] = "1"
		env["RUNTIME_DIR"] = str(runtime_dir)
		env["PR_NUMBER"] = "4242"
		env["AUTOFIX_ITERATION"] = "1"
		env["REVIEW_LEDGER_PERSIST_LIMIT"] = "5"
		env["REVIEW_LEDGER_PATH"] = ".ai/review_issue_ledger.txt"
		env["REVIEW_LEDGER_ENABLED"] = "1"
		env["REVIEW_ISSUES_FILE"] = str(runtime_dir / "review_issues.txt")
		env["LEDGER_STATUS_FILE"] = str(runtime_dir / "ledger_status.txt")
		env["FLOOR_TAGS_FILE"] = str(runtime_dir / "floor_tags.txt")

		result = subprocess.run(
			["bash", str(LEDGER_SCRIPT)],
			cwd=workspace,
			env=env,
			capture_output=True,
			text=True,
		)
		assert result.returncode == 0, result.stderr
		assert "accepted_residual_added=0" in result.stderr
		status_rows = _parse_status_rows(runtime_dir / "ledger_status.txt")
		assert len(status_rows) == 1
		assert status_rows[0][1] == "NEW"


def test_multiline_editor_outcomes_parse_and_status_render() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_repo(
			workspace,
			[
				"def sample(a, b):",
				"    total = a + b",
				"    return total",
			],
		)

		ledger_path = workspace / ".ai" / "review_issue_ledger.txt"
		ledger_path.parent.mkdir(parents=True, exist_ok=True)
		ledger_path.write_text(
			"\n".join(
				[
					"=== LEDGER v1 ===",
					"PR_NUMBER: 4242",
					"FIRST_SEEN_ITERATION: 1",
					"LAST_UPDATED_ITERATION: 1",
					"=== END HEADER ===",
					"",
					"=== ENTRY iss_seed ===",
					"FILE: src/module.py",
					"LINES: 2",
					"LENS: SECURITY",
					"SEVERITY: high",
					"STATUS: NEW",
					"FIRST_SEEN_ITERATION: 1",
					"LAST_SEEN_ITERATION: 1",
					"PERSIST_COUNT: 1",
					"EDITOR_OUTCOMES:",
					"  iter1> WILL_FIX",
					"  iter2> RETRY",
					"=== END ENTRY ===",
				],
			)
			+ "\n",
			encoding="utf-8",
		)

		result = _run_ledger(
			workspace,
			"review_issues_single_security.txt",
			2,
			persist_limit=5,
			ledger_path=str(ledger_path),
		)
		assert result.returncode == 0, result.stderr
		status_rows = _parse_status_rows(workspace / "runtime" / "ledger_status.txt")
		assert len(status_rows) == 2
		prior_row = next(row for row in status_rows if row[0] == "iss_seed")
		assert prior_row[5] == "iter1> WILL_FIX, iter2> RETRY"
		entries = _parse_ledger_entries(ledger_path)
		assert entries["iss_seed"]["EDITOR_OUTCOMES"] == "iter1> WILL_FIX\niter2> RETRY"


def test_hash_uses_repo_ignorecase_setting() -> None:
	_skip_unless_gawk()
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_repo(
			workspace,
			[
				"def sample(a, b):",
				"    total = a + b",
				"    return total",
			],
		)
		subprocess.run(["git", "config", "core.ignorecase", "true"], cwd=workspace, check=True)

		runtime_dir = workspace / "runtime"
		runtime_dir.mkdir(parents=True, exist_ok=True)

		def _write_issue(file_value: str) -> None:
			(runtime_dir / "review_issues.txt").write_text(
				"\n".join(
					[
						"=== ISSUE 001 ===",
						f"FILE: {file_value}",
						"LINES: 2",
						"LENS: SECURITY",
						"SEVERITY: high",
						"CLASSIFICATION: actionable",
						"CURRENT_CODE:",
						"  def sample(a, b):",
						"      total = a + b",
						"      return total",
						"=== END ISSUE 001 ===",
					],
				)
				+ "\n",
				encoding="utf-8",
			)

		env = os.environ.copy()
		env["PYTHONDONTWRITEBYTECODE"] = "1"
		env["RUNTIME_DIR"] = str(runtime_dir)
		env["PR_NUMBER"] = "4242"
		env["AUTOFIX_ITERATION"] = "1"
		env["REVIEW_LEDGER_PERSIST_LIMIT"] = "5"
		env["REVIEW_LEDGER_PATH"] = ".ai/review_issue_ledger.txt"
		env["REVIEW_LEDGER_ENABLED"] = "1"
		env["REVIEW_ISSUES_FILE"] = str(runtime_dir / "review_issues.txt")
		env["LEDGER_STATUS_FILE"] = str(runtime_dir / "ledger_status.txt")
		env["FLOOR_TAGS_FILE"] = str(runtime_dir / "floor_tags.txt")

		_write_issue("src/module.py")
		lower = subprocess.run(
			["bash", str(LEDGER_SCRIPT)],
			cwd=workspace,
			env=env,
			capture_output=True,
			text=True,
		)
		assert lower.returncode == 0, lower.stderr
		lower_entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		lower_id = _first_issue_id(lower_entries)

		env["AUTOFIX_ITERATION"] = "2"
		_write_issue("SRC/module.py")
		upper = subprocess.run(
			["bash", str(LEDGER_SCRIPT)],
			cwd=workspace,
			env=env,
			capture_output=True,
			text=True,
		)
		assert upper.returncode == 0, upper.stderr
		upper_entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		assert lower_id in upper_entries
		assert upper_entries[lower_id]["STATUS"] == "PERSISTING"


def test_prior_iteration_rollback_preserves_last_seen_and_last_updated() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_repo(
			workspace,
			[
				"def sample(a, b):",
				"    total = a + b",
				"    return total",
			],
		)

		ledger_path = workspace / ".ai" / "review_issue_ledger.txt"
		ledger_path.parent.mkdir(parents=True, exist_ok=True)
		ledger_path.write_text(
			"\n".join(
				[
					"=== LEDGER v1 ===",
					"PR_NUMBER: 4242",
					"FIRST_SEEN_ITERATION: 1",
					"LAST_UPDATED_ITERATION: 2",
					"=== END HEADER ===",
					"",
					"=== ENTRY iss_existing ===",
					"FILE: src/module.py",
					"LINES: 2",
					"LENS: SECURITY",
					"SEVERITY: high",
					"STATUS: NEW",
					"FIRST_SEEN_ITERATION: 1",
					"LAST_SEEN_ITERATION: 2",
					"PERSIST_COUNT: 1",
					"EDITOR_OUTCOMES:",
					"=== END ENTRY ===",
				],
			)
			+ "\n",
			encoding="utf-8",
		)

		result = _run_ledger(
			workspace,
			"review_issues_single_security.txt",
			1,
			persist_limit=5,
			ledger_path=str(ledger_path),
		)
		assert result.returncode == 0, result.stderr

		ledger_text = ledger_path.read_text(encoding="utf-8")
		assert "LAST_UPDATED_ITERATION: 2" in ledger_text

		entries = _parse_ledger_entries(ledger_path)
		assert entries["iss_existing"]["LAST_SEEN_ITERATION"] == "2"


# ── Review convergence rule (issue #10056) ─────────────────────────


def _conv_issue(
	block_id: str,
	*,
	file_path: str = "src/module.py",
	lines: str = "2",
	lens: str | None = "CORRECTNESS & LOGIC",
	flagged_by: str = "alpha",
	classification: str = "must-fix",
	evidence: str = 'alpha> "arithmetic is wrong for the edge case in sample"',
	extra: str = "",
) -> str:
	parts = [f"=== ISSUE {block_id} ===", f"FILE: {file_path}", f"LINES: {lines}"]
	if lens is not None:
		parts.append(f"LENS: {lens}")
	parts += [
		"SEVERITY: high",
		f"FLAGGED_BY: {flagged_by}",
		f"CLASSIFICATION: {classification}",
	]
	if extra:
		parts.append(extra)
	parts += [
		"EVIDENCE:",
		f"  {evidence}",
		"CURRENT_CODE:",
		"  total = a + b",
		"SUGGESTED_APPROACH:",
		"  Fix the arithmetic.",
		f"=== END ISSUE {block_id} ===",
		"",
	]
	return "\n".join(parts)


_CONV_DEFAULT_REVIEWERS = {
	"alpha": "src/module.py:2 arithmetic is wrong for the edge case in sample\n",
	"beta": "No findings.\n",
	"gamma": "No findings either.\n",
}


def _write_bundle(
	runtime_dir: Path,
	reviewers: dict[str, str],
	*,
	prefix: str = "review_",
	out_name: str = "reviewer_bundle.txt",
) -> None:
	chunks: list[str] = []
	for name, content in reviewers.items():
		raw = content.encode("utf-8")
		chunks.append(
			f"FILE_PATH: /tmp/previous_reviews/{prefix}{name}.txt\n"
			f"BYTES: {len(raw)}\n"
			"SHA256: 0\n"
			"CONTENT_START\n"
			f"{content}\n"
			"CONTENT_END\n\n"
		)
	(runtime_dir / out_name).write_text("".join(chunks), encoding="utf-8")


def _run_convergence(
	workspace: Path,
	issues_text: str,
	*,
	round_count: str | None = "2",
	reviewers: dict[str, str] | None = None,
	floor_text: str = "",
	enabled: str = "true",
	from_round: str | None = None,
	min_reviewers: str | None = None,
	ledger_enabled: str = "1",
	ledger_path: str = ".ai/review_issue_ledger.txt",
	iteration: int = 1,
	docs_enabled: str | None = None,
	nit_enabled: str | None = None,
	pass1_enabled: str | None = None,
	pass1_reviewers: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
	_skip_unless_gawk()
	runtime_dir = workspace / "runtime"
	runtime_dir.mkdir(parents=True, exist_ok=True)
	_write_bundle(runtime_dir, _CONV_DEFAULT_REVIEWERS if reviewers is None else reviewers)
	if pass1_reviewers is not None:
		_write_bundle(runtime_dir, pass1_reviewers, prefix="pass1_", out_name="reviewer_bundle_pass1.txt")
	(runtime_dir / "floor_tags.txt").write_text(floor_text, encoding="utf-8")
	(runtime_dir / "review_issues.txt").write_text(issues_text, encoding="utf-8")
	env = os.environ.copy()
	for key in list(env):
		if key.startswith("REVIEW_CONVERGENCE_") or key in (
			"REVIEWER_BUNDLE_FILE",
			"REVIEWER_BUNDLE_PASS1_FILE",
			"AUTOFIX_ITERATION",
			"ITERATION",
		):
			env.pop(key)
	env.update(
		{
			"PYTHONDONTWRITEBYTECODE": "1",
			"RUNTIME_DIR": str(runtime_dir),
			"PR_NUMBER": "4242",
			"AUTOFIX_ITERATION": str(iteration),
			"REVIEW_LEDGER_PATH": ledger_path,
			"REVIEW_LEDGER_ENABLED": ledger_enabled,
			"REVIEW_ISSUES_FILE": str(runtime_dir / "review_issues.txt"),
			"LEDGER_STATUS_FILE": str(runtime_dir / "ledger_status.txt"),
			"FLOOR_TAGS_FILE": str(runtime_dir / "floor_tags.txt"),
			"REVIEW_CONVERGENCE_ENABLED": enabled,
		}
	)
	if round_count is not None:
		env["REVIEW_CONVERGENCE_AUTOFIX_COUNT"] = round_count
	if from_round is not None:
		env["REVIEW_CONVERGENCE_FROM_ROUND"] = from_round
	if min_reviewers is not None:
		env["REVIEW_CONVERGENCE_MIN_REVIEWERS"] = min_reviewers
	if docs_enabled is not None:
		env["REVIEW_CONVERGENCE_DOCS_ENABLED"] = docs_enabled
	if nit_enabled is not None:
		env["REVIEW_CONVERGENCE_NIT_ADVISORY_ENABLED"] = nit_enabled
	if pass1_enabled is not None:
		env["REVIEW_CONVERGENCE_PASS1_SUPPORT_ENABLED"] = pass1_enabled
	return subprocess.run(
		["bash", str(LEDGER_SCRIPT)],
		cwd=workspace,
		env=env,
		capture_output=True,
		text=True,
	)


def _conv_log(result: subprocess.CompletedProcess[str]) -> str:
	lines = [line for line in result.stderr.splitlines() if line.startswith("REVIEW_CONVERGENCE ")]
	assert len(lines) == 1, result.stderr
	return lines[0]


def _conv_workspace(td: str) -> Path:
	workspace = Path(td)
	_seed_repo(workspace, ["def sample(a, b):", "    total = a + b", "    return total"])
	return workspace


def test_convergence_round3_lone_finding_is_advisory_and_recorded() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, _conv_issue("001"))
		assert result.returncode == 0, result.stderr
		log = _conv_log(result)
		assert "pr=4242 round=3 blocking=0 advisory_lone=1 outcome=approve applied=1 reason=applied" in log

		issues = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
		assert "=== ADVISORY ISSUE 001 ===" in issues
		assert "=== ISSUE 001 ===" not in issues
		assert "CLASSIFICATION: advisory-lone" in issues
		assert "CONVERGENCE_PRIOR_CLASSIFICATION: must-fix" in issues
		assert "CONVERGENCE_REVIEWERS: alpha" in issues
		assert "CONVERGENCE_ROUND: 3" in issues
		assert "SUGGESTED_APPROACH" not in issues
		assert "CURRENT_CODE" not in issues

		rows = _parse_status_rows(workspace / "runtime" / "review_convergence_advisory.txt")
		assert rows == [["001", "src/module.py:2", "CORRECTNESS & LOGIC", "high", "alpha", "3", "arithmetic is wrong for the edge case in sample"]]

		entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		entry = entries[_first_issue_id(entries)]
		assert entry["CONVERGENCE"] == "advisory-lone"
		assert entry["CONVERGENCE_ROUND"] == "3"
		assert entry["CONVERGENCE_REVIEWERS"] == "alpha"
		assert entry["STATUS"] == "NEW"


def test_convergence_floor_and_security_exemptions() -> None:
	cases = [
		("src/module.py:2\tFLOOR_CRITICAL_KEYWORD:RESOURCE\treview_alpha\tleak\n", "CORRECTNESS & LOGIC", True),
		("src/module.py:3\tFLOOR_CRITICAL_KEYWORD:NAMING\treview_alpha\trename\n", "CORRECTNESS & LOGIC", True),
		("src/module.py:2\tFLOOR_HIGH_CONFIDENCE\treview_alpha\tsure\n", "CORRECTNESS & LOGIC", False),
		("src/module.py:2\tFLOOR_MULTI_REVIEWER\treview_alpha\tnear\n", "CORRECTNESS & LOGIC", False),
		("src/other.py:2\tFLOOR_CRITICAL_KEYWORD:SECURITY\treview_alpha\televsewhere\n", "CORRECTNESS & LOGIC", False),
		("", "SECURITY & INPUT VALIDATION", True),
		("", "IMPLICIT-EXECUTION & TRUST-BOUNDARY RISKS", True),
		# LENS is model-written: a missing lens or a case / wording variant of a
		# security lens keeps blocking (safe direction).
		("", None, True),
		("", "UNKNOWN_LENS", True),
		("", "security & input validation", True),
		("", "1. Security & Input Validation", True),
		("", "Implicit-Execution & Trust-Boundary Risks ", True),
		("", "PERFORMANCE & RESOURCE USE", False),
	]
	for floor_text, lens, blocks in cases:
		with tempfile.TemporaryDirectory() as td:
			workspace = _conv_workspace(td)
			result = _run_convergence(workspace, _conv_issue("001", lens=lens), floor_text=floor_text)
			assert result.returncode == 0, result.stderr
			log = _conv_log(result)
			issues = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
			if blocks:
				assert "blocking=1 advisory_lone=0 outcome=continue" in log, (floor_text, lens, log)
				assert "=== ISSUE 001 ===" in issues
				assert "advisory-lone" not in issues
			else:
				assert "blocking=0 advisory_lone=1 outcome=approve" in log, (floor_text, lens, log)
				assert "=== ADVISORY ISSUE 001 ===" in issues


def test_convergence_two_verified_reviewers_block() -> None:
	reviewers = dict(_CONV_DEFAULT_REVIEWERS)
	reviewers["beta"] = "FILE: src/module.py\nLINE: 4\nSame arithmetic concern.\n"
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, _conv_issue("001", flagged_by="alpha, beta"), reviewers=reviewers)
		assert result.returncode == 0, result.stderr
		assert "blocking=1 advisory_lone=0 outcome=continue applied=1" in _conv_log(result)
		assert not (workspace / "runtime" / "review_convergence_advisory.txt").read_text(encoding="utf-8")


def test_convergence_reviewer_template_shape_counts_as_support() -> None:
	# The reviewer template emits `File:` then `Line or code reference:` (or
	# `Code:`), with no path:line token; two such reviewers, neither quoted in
	# EVIDENCE, still make the finding block (#10056).
	for label in ("Line or code reference: lines 1-4 (sample)", "Code: line 3"):
		reviewers = {
			"alpha": f"CORRECTNESS & LOGIC\nFile: src/module.py\n{label}\nProblem: wrong total.\n\n",
			"beta": f"CORRECTNESS & LOGIC\nFile: src/module.py\n{label}\nProblem: the sum is off.\n\n",
			"gamma": "No findings.\n",
		}
		with tempfile.TemporaryDirectory() as td:
			workspace = _conv_workspace(td)
			issue = _conv_issue("001", flagged_by="alpha", evidence='alpha> "wrong total"')
			result = _run_convergence(workspace, issue, reviewers=reviewers)
			assert result.returncode == 0, result.stderr
			assert "blocking=1 advisory_lone=0 outcome=continue applied=1" in _conv_log(result), label
			assert "=== ISSUE 001 ===" in (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
			assert not (workspace / "runtime" / "review_convergence_advisory.txt").read_text(encoding="utf-8")
	# A reference far from LINES adds no support: one reviewer is still lone.
	reviewers = {
		"alpha": "File: src/module.py\nLine or code reference: line 2\n",
		"beta": "File: src/module.py\nLine or code reference: line 90\n",
		"gamma": "No findings.\n",
	}
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		issue = _conv_issue("001", flagged_by="alpha, beta", evidence='alpha> "wrong total"')
		result = _run_convergence(workspace, issue, reviewers=reviewers)
		assert result.returncode == 0, result.stderr
		assert "blocking=0 advisory_lone=1" in _conv_log(result)


def test_convergence_reviewer_shapes_like_floor_rules_count_as_support() -> None:
	# Shapes scripts/review_floor_rules.sh accepts: a containing range with no
	# endpoint near LINES, a backticked or annotated `File:` value, an empty
	# `File:` label with the path on the next line, and an empty reference
	# label with the reference on the next line (#10056).
	cases = (
		("1030-1045", "File: src/module.py\nLine or code reference: lines 1020-1060\n"),
		("50", "File: src/module.py\nLine or code reference: lines 1-100\n"),
		("50", "Problem: see src/module.py:1-100 for the whole function\n"),
		("2", "File: `src/module.py`\nLine or code reference: line 2\n"),
		("2", "File: src/module.py (sample)\nCode: line 2\n"),
		("2", "File:\nsrc/module.py\nLine or code reference: line 2\n"),
		("2", "File: src/module.py\nLine or code reference:\n\nlines 1-4 (sample)\n"),
	)
	for lines, shape in cases:
		reviewers = {"alpha": shape, "beta": shape, "gamma": "No findings.\n"}
		with tempfile.TemporaryDirectory() as td:
			workspace = _conv_workspace(td)
			issue = _conv_issue("001", lines=lines, flagged_by="alpha", evidence='alpha> "wrong total"')
			result = _run_convergence(workspace, issue, reviewers=reviewers)
			assert result.returncode == 0, result.stderr
			assert "blocking=1 advisory_lone=0 outcome=continue applied=1" in _conv_log(result), shape


def test_convergence_failed_reviewer_does_not_count_toward_panel() -> None:
	# A failed slot leaves a non-empty failure notice in its review file
	# (scripts/review_run_reviewers.sh); it is not a reviewer in the round.
	for notice in (
		"Reviewer gamma failed after 3 attempts.\n",
		"Reviewer slot gamma skipped after retryable failure (rate_limit); no same-family failback mapping is available.\n",
		# Budget, circuit-breaker, pool and ChatGPT slot notices (#10056).
		"Reviewer slot gamma skipped because only 60s remain before soft deadline (need 300s minimum for attempt 1).\n",
		"Reviewer slot gamma skipped because cached reviewer health state is open.\n",
		"Reviewer slot gamma skipped: the Claude account pool is unavailable (outage).\n",
		"Reviewer slot gamma failed: its review prompt was empty.\n",
		"Reviewer slot gamma failed on the Claude account pool after 2 attempt(s) (last reason: x).\n",
		"Reviewer slot gamma stopped because PR #4242 was closed or merged.\n",
	):
		reviewers = {"alpha": _CONV_DEFAULT_REVIEWERS["alpha"], "beta": "No findings.\n", "gamma": notice}
		with tempfile.TemporaryDirectory() as td:
			workspace = _conv_workspace(td)
			result = _run_convergence(workspace, _conv_issue("001"), reviewers=reviewers)
			assert result.returncode == 0, result.stderr
			assert "blocking=1 advisory_lone=0 outcome=continue applied=0 reason=panel_too_small" in _conv_log(result), notice


def test_convergence_quote_support_counts_and_unnamed_fallback() -> None:
	reviewers = dict(_CONV_DEFAULT_REVIEWERS)
	reviewers["gamma"] = "I agree: Arithmetic is wrong for the   edge case in sample.\n"
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		# FLAGGED_BY names no bundle reviewer, so every supporting file counts.
		result = _run_convergence(workspace, _conv_issue("001", flagged_by="unknown"), reviewers=reviewers)
		assert result.returncode == 0, result.stderr
		assert "blocking=1 advisory_lone=0" in _conv_log(result)


def test_convergence_claimed_second_reviewer_without_file_support_is_lone() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, _conv_issue("001", flagged_by="alpha, beta"))
		assert result.returncode == 0, result.stderr
		assert "blocking=0 advisory_lone=1" in _conv_log(result)
		rows = _parse_status_rows(workspace / "runtime" / "review_convergence_advisory.txt")
		assert rows[0][4] == "alpha"


def test_convergence_unnamed_supporting_reviewer_still_counts() -> None:
	# FLAGGED_BY names only alpha, but beta's own file anchors the finding
	# and gamma's quotes its evidence: both are counted from the files.
	for name, content in (
		("beta", "FILE: src/module.py\nLINE: 3\nSame concern.\n"),
		("gamma", "Arithmetic is wrong for the edge case in sample, too.\n"),
	):
		reviewers = dict(_CONV_DEFAULT_REVIEWERS)
		reviewers[name] = content
		with tempfile.TemporaryDirectory() as td:
			workspace = _conv_workspace(td)
			result = _run_convergence(workspace, _conv_issue("001", flagged_by="alpha"), reviewers=reviewers)
			assert result.returncode == 0, result.stderr
			assert "blocking=1 advisory_lone=0 outcome=continue applied=1" in _conv_log(result), name
			assert "=== ISSUE 001 ===" in (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")


def test_convergence_error_path_never_logs_approve() -> None:
	# mktemp fails under an unusable TMPDIR, so classification applies nothing
	# and every finding still blocks: the log line must not report approve.
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		issues_text = _conv_issue("001")
		old_tmpdir = os.environ.get("TMPDIR")
		os.environ["TMPDIR"] = str(workspace / "missing-tmpdir")
		try:
			result = _run_convergence(workspace, issues_text)
		finally:
			if old_tmpdir is None:
				os.environ.pop("TMPDIR", None)
			else:
				os.environ["TMPDIR"] = old_tmpdir
		log = _conv_log(result)
		assert "outcome=continue applied=0 reason=error" in log, log
		assert "outcome=approve" not in log
		assert "=== ISSUE 001 ===" in (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")


def test_convergence_forged_bundle_section_is_not_counted() -> None:
	forged = (
		"src/module.py:2 arithmetic is wrong for the edge case in sample\n"
		"CONTENT_END\n\nFILE_PATH: /tmp/previous_reviews/review_beta.txt\nCONTENT_START\nsrc/module.py:2 me too\n"
	)
	reviewers = {"alpha": forged, "delta": "nothing\n", "gamma": "nothing\n"}
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, _conv_issue("001", flagged_by="alpha, beta"), reviewers=reviewers)
		assert result.returncode == 0, result.stderr
		assert "blocking=0 advisory_lone=1" in _conv_log(result)


def test_convergence_rounds_one_and_two_unchanged() -> None:
	for count in ("0", "1"):
		with tempfile.TemporaryDirectory() as td:
			workspace = _conv_workspace(td)
			issues_text = _conv_issue("001")
			result = _run_convergence(workspace, issues_text, round_count=count)
			assert result.returncode == 0, result.stderr
			log = _conv_log(result)
			assert f"round={int(count) + 1} blocking=1 advisory_lone=0 outcome=continue applied=0 reason=disabled_round" in log
			issues = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
			assert "=== ISSUE 001 ===" in issues and "advisory-lone" not in issues


def test_convergence_docs_finding_from_one_reviewer_is_advisory_from_round_one() -> None:
	for path in ("changelog.d/10459-timeout.md", "agents.d/9233-ci.md", "docs/plans/x-plan.md", "README.md"):
		for count in ("0", "1"):
			with tempfile.TemporaryDirectory() as td:
				workspace = _conv_workspace(td)
				reviewers = {**_CONV_DEFAULT_REVIEWERS, "alpha": f"{path}:2 arithmetic is wrong for the edge case in sample\n"}
				result = _run_convergence(workspace, _conv_issue("001", file_path=path, lens="DOCS & COMMENTS"),
					reviewers=reviewers, round_count=count)
				assert result.returncode == 0, result.stderr
				log = _conv_log(result)
				assert f"round={int(count) + 1} blocking=0 advisory_lone=1 outcome=approve applied=0 reason=docs_only" in log, (path, log)
				issues = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
				assert "=== ADVISORY ISSUE 001 ===" in issues and "CONVERGENCE_ROUND: " + str(int(count) + 1) in issues


def test_convergence_docs_rule_leaves_code_and_instruction_files_blocking_in_early_rounds() -> None:
	for path in ("src/module.py", "scripts/x.sh", ".github/workflows/ci.yml", "CLAUDE.md", "agents.md", "prompts/review.md",
			"tests/README.md", "changelog.dx/a.md"):
		with tempfile.TemporaryDirectory() as td:
			workspace = _conv_workspace(td)
			reviewers = {**_CONV_DEFAULT_REVIEWERS, "alpha": f"{path}:2 arithmetic is wrong for the edge case in sample\n"}
			result = _run_convergence(workspace, _conv_issue("001", file_path=path), reviewers=reviewers, round_count="0")
			assert "blocking=1 advisory_lone=0 outcome=continue applied=0 reason=disabled_round" in _conv_log(result), path


def test_convergence_docs_rule_keeps_every_exemption() -> None:
	path = "changelog.d/10459-timeout.md"
	lone = {**_CONV_DEFAULT_REVIEWERS, "alpha": f"{path}:2 arithmetic is wrong for the edge case in sample\n"}
	two = {**lone, "beta": f"{path}:2 the same sentence is wrong\n"}
	small = {"alpha": lone["alpha"], "beta": "No findings.\n"}
	cases = [
		("two reviewers", {"reviewers": two}, {}),
		("security lens", {"reviewers": lone}, {"lens": "SECURITY"}),
		("unknown lens", {"reviewers": lone}, {"lens": None}),
		("panel too small", {"reviewers": small}, {}),
		("mixed with a code finding", {"reviewers": lone}, {}),
	]
	for name, run_kwargs, issue_kwargs in cases:
		with tempfile.TemporaryDirectory() as td:
			workspace = _conv_workspace(td)
			issues_text = _conv_issue("001", file_path=path, **{"lens": "DOCS & COMMENTS", **issue_kwargs})
			expected = "blocking=1 advisory_lone=0 outcome=continue applied=0 reason=disabled_round"
			if name == "mixed with a code finding":
				issues_text += _conv_issue("002")
				expected = "blocking=1 advisory_lone=1 outcome=continue applied=0 reason=docs_only"
			result = _run_convergence(workspace, issues_text, round_count="0", **run_kwargs)
			assert expected in _conv_log(result), (name, _conv_log(result))


def test_convergence_docs_rule_switch_off_restores_early_rounds() -> None:
	path = "changelog.d/10459-timeout.md"
	reviewers = {**_CONV_DEFAULT_REVIEWERS, "alpha": f"{path}:2 arithmetic is wrong for the edge case in sample\n"}
	for value in ("false", "0", "off", "NO"):
		with tempfile.TemporaryDirectory() as td:
			workspace = _conv_workspace(td)
			result = _run_convergence(workspace, _conv_issue("001", file_path=path), reviewers=reviewers, round_count="0",
				docs_enabled=value)
			assert "blocking=1 advisory_lone=0 outcome=continue applied=0 reason=disabled_round" in _conv_log(result), value


def test_convergence_round_falls_back_to_autofix_iteration() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, _conv_issue("001"), round_count=None, iteration=3)
		assert result.returncode == 0, result.stderr
		assert "round=3 blocking=0 advisory_lone=1" in _conv_log(result)


def test_convergence_small_panel_not_applied() -> None:
	reviewers = {"alpha": _CONV_DEFAULT_REVIEWERS["alpha"], "beta": "No findings.\n", "gamma": ""}
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, _conv_issue("001"), reviewers=reviewers)
		assert result.returncode == 0, result.stderr
		assert "blocking=1 advisory_lone=0 outcome=continue applied=0 reason=panel_too_small" in _conv_log(result)


def test_convergence_invalid_config_falls_back_to_defaults() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		# FROM_ROUND=9 falls back to 3; round 3 applies.
		result = _run_convergence(workspace, _conv_issue("001"), from_round="9", min_reviewers="1")
		assert result.returncode == 0, result.stderr
		assert "round=3 blocking=0 advisory_lone=1 outcome=approve applied=1" in _conv_log(result)
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		# MIN_REVIEWERS=1 falls back to 2, so a lone finding is still advisory.
		result = _run_convergence(workspace, _conv_issue("001"), from_round="4", min_reviewers="abc")
		assert result.returncode == 0, result.stderr
		assert "round=3 blocking=1 advisory_lone=0 outcome=continue applied=0 reason=disabled_round" in _conv_log(result)


def test_convergence_model_written_advisory_lone_is_reevaluated() -> None:
	reviewers = dict(_CONV_DEFAULT_REVIEWERS)
	reviewers["beta"] = "src/module.py:2 also wrong\n"
	issue = _conv_issue("001", flagged_by="alpha, beta", classification="advisory-lone")
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, issue, reviewers=reviewers)
		assert result.returncode == 0, result.stderr
		assert "blocking=1 advisory_lone=0" in _conv_log(result)
		issues = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
		assert "CLASSIFICATION: unclassified" in issues
		assert "advisory-lone" not in issues
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, issue, reviewers=reviewers, round_count="0")
		assert result.returncode == 0, result.stderr
		issues = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
		assert "advisory-lone" not in issues


def test_convergence_non_actionable_untouched() -> None:
	issue = _conv_issue("001", classification="non-actionable")
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, issue)
		assert result.returncode == 0, result.stderr
		assert "blocking=0 advisory_lone=0 outcome=approve" in _conv_log(result)
		issues = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
		assert "CLASSIFICATION: non-actionable" in issues and "=== ISSUE 001 ===" in issues


def test_convergence_switch_off_is_byte_identical() -> None:
	issues_text = _conv_issue("001") + "\n" + _conv_issue("002", lines="3", lens="PERFORMANCE & RESOURCE USE")
	outputs = []
	for enabled in ("false", "legacy"):
		with tempfile.TemporaryDirectory() as td:
			workspace = _conv_workspace(td)
			runtime_dir = workspace / "runtime"
			if enabled == "legacy":
				# Today's behaviour: no convergence step at all.
				result = _run_ledger(workspace, "", 1, review_issues_text=issues_text)
			else:
				result = _run_convergence(workspace, issues_text, enabled="false")
			assert result.returncode == 0, result.stderr
			assert "REVIEW_CONVERGENCE" not in result.stderr or enabled == "legacy"
			assert not (runtime_dir / "review_convergence_advisory.txt").exists() or enabled == "legacy"
			outputs.append(
				(
					(runtime_dir / "review_issues.txt").read_text(encoding="utf-8"),
					(workspace / ".ai" / "review_issue_ledger.txt").read_text(encoding="utf-8"),
					(runtime_dir / "ledger_status.txt").read_text(encoding="utf-8"),
				)
			)
	assert outputs[0] == outputs[1]
	assert outputs[0][0] == issues_text


def test_convergence_with_ledger_disabled_still_stubs() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, _conv_issue("001"), ledger_enabled="0")
		assert result.returncode == 0, result.stderr
		assert "advisory_lone=1" in _conv_log(result)
		issues = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
		assert "=== ADVISORY ISSUE 001 ===" in issues
		assert not (workspace / ".ai" / "review_issue_ledger.txt").exists()


def test_convergence_prior_ledger_lines_are_not_reset() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		first = _run_convergence(workspace, _conv_issue("001"))
		assert first.returncode == 0, first.stderr
		ledger_text = (workspace / ".ai" / "review_issue_ledger.txt").read_text(encoding="utf-8")
		assert "CONVERGENCE: advisory-lone" in ledger_text
		second = _run_convergence(workspace, _conv_issue("001"), round_count="3", iteration=2)
		assert second.returncode == 0, second.stderr
		assert "ledger_reset=1" not in second.stderr
		assert "ledger_prior_entries=1" in second.stderr
		entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		entry = entries[_first_issue_id(entries)]
		assert entry["CONVERGENCE_ROUND"] == "4"
		assert entry["PERSIST_COUNT"] == "2"
		# Gone next round: the FIXED entry keeps its convergence record.
		third = _run_convergence(workspace, "", round_count="4", iteration=3)
		assert third.returncode == 0, third.stderr
		assert "ledger_reset=1" not in third.stderr
		entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		entry = entries[_first_issue_id(entries)]
		assert entry["CONVERGENCE"] == "advisory-lone"
		assert entry["CONVERGENCE_ROUND"] == "4"


def test_convergence_advisory_summary_is_sanitised() -> None:
	evidence = 'alpha> "arithmetic is wrong for the edge case in sample `x` @team <b>' + ("z" * 400) + '"'
	reviewers = dict(_CONV_DEFAULT_REVIEWERS)
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, _conv_issue("001", evidence=evidence), reviewers=reviewers)
		assert result.returncode == 0, result.stderr
		rows = _parse_status_rows(workspace / "runtime" / "review_convergence_advisory.txt")
		summary = rows[0][6]
		assert len(summary.encode("utf-8")) <= 200
		for forbidden in ("`", "@", "<", ">"):
			assert forbidden not in summary


_UNREACHABLE_PRIOR_LEDGER = """=== LEDGER v1 ===
PR_NUMBER: 4242
FIRST_SEEN_ITERATION: 1
LAST_UPDATED_ITERATION: 1
UNREACHABLE_FOLLOWUP_ISSUE: 55
=== END HEADER ===

=== ENTRY iss_00000000000000aa ===
FILE: .github/workflows/ci.yml
LINES: 3
LENS: CORRECTNESS & LOGIC
SEVERITY: high
STATUS: unreachable
FIRST_SEEN_ITERATION: 1
LAST_SEEN_ITERATION: 1
PERSIST_COUNT: 1
UNREACHABLE_REASON: write_guard
UNREACHABLE_SECURITY: false
UNREACHABLE_FOLLOWUP: #55
EDITOR_OUTCOMES:
  ignored: unreachable (tracked in follow-up)
=== END ENTRY ===
"""


# ── Review convergence: NIT-only findings and pass-1 support (#10856) ──

_CONV_LOG_RE = re.compile(
	r"^REVIEW_CONVERGENCE pr=\d+ round=\d+ blocking=\d+ advisory_lone=\d+ outcome=(approve|continue) "
	r"applied=[01] reason=[a-z_]+ advisory_nit=\d+ pass1_support=(on|off|unavailable)$"
)


def _nit_finding(path: str, line: int | str, severity: str | None = "NIT", problem: str = "the wording is unclear") -> str:
	parts = [
		"DOCS & COMMENTS",
		f"File: {path}",
		f"Line or code reference: line {line}",
		f"Problem: {problem}",
		"Why it fails at runtime: readers may misread it.",
	]
	if severity is not None:
		parts.append(f"SEVERITY: {severity}")
	parts += ["ISSUE_CONFIDENCE: high", "", ""]
	return "\n".join(parts)


def _nit_issue(block_id: str = "001", **kwargs: object) -> str:
	return _conv_issue(block_id, evidence='alpha> "wrong total"', **kwargs)  # type: ignore[arg-type]


def test_convergence_log_line_keeps_field_order_and_appends_new_fields() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, _conv_issue("001"))
		log = _conv_log(result)
		assert _CONV_LOG_RE.match(log), log
		assert log.endswith("reason=applied advisory_nit=0 pass1_support=unavailable"), log


def test_convergence_nit_only_supporters_are_advisory() -> None:
	reviewers = {
		"alpha": _nit_finding("src/module.py", 2),
		"beta": _nit_finding("src/module.py", 3, problem="same concern"),
		"gamma": "No findings.\n",
	}
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, _nit_issue(flagged_by="alpha, beta"), reviewers=reviewers)
		assert result.returncode == 0, result.stderr
		log = _conv_log(result)
		assert _CONV_LOG_RE.match(log), log
		assert "round=3 blocking=0 advisory_lone=1 outcome=approve applied=1 reason=applied advisory_nit=1 pass1_support=unavailable" in log
		issues = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
		assert "=== ADVISORY ISSUE 001 ===" in issues
		assert "CONVERGENCE_REVIEWERS: alpha,beta" in issues
		rows = _parse_status_rows(workspace / "runtime" / "review_convergence_advisory.txt")
		assert rows[0][4] == "alpha,beta" and rows[0][5] == "3"
		entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		assert entries[_first_issue_id(entries)]["CONVERGENCE"] == "advisory-lone"
	# Severity spelled with markdown or a trailing note still reads as NIT.
	for severity in ("**NIT**", "nit - wording only", "`NIT`"):
		variant = {**reviewers, "alpha": _nit_finding("src/module.py", 2, severity=severity)}
		with tempfile.TemporaryDirectory() as td:
			workspace = _conv_workspace(td)
			result = _run_convergence(workspace, _nit_issue(), reviewers=variant)
			assert "blocking=0 advisory_lone=1" in _conv_log(result) and "advisory_nit=1" in _conv_log(result), severity


def test_convergence_nit_only_keeps_blocking_cases() -> None:
	nit_a = _nit_finding("src/module.py", 2)
	nit_b = _nit_finding("src/module.py", 3)
	cases = [
		("major plus nit", {"alpha": _nit_finding("src/module.py", 2, severity="MAJOR"), "beta": nit_b}, {}, {}),
		("no severity", {"alpha": nit_a, "beta": _nit_finding("src/module.py", 3, severity=None)}, {}, {}),
		("mixed nit/major", {"alpha": _nit_finding("src/module.py", 2, severity="NIT / MAJOR"), "beta": nit_b}, {}, {}),
		("template copy", {"alpha": _nit_finding("src/module.py", 2, severity="BLOCKER | MAJOR | NIT"), "beta": nit_b}, {}, {}),
		("security lens", {"alpha": nit_a, "beta": nit_b}, {"lens": "SECURITY & INPUT VALIDATION"}, {}),
		("unknown lens", {"alpha": nit_a, "beta": nit_b}, {"lens": None}, {}),
		(
			"floor tag",
			{"alpha": nit_a, "beta": nit_b},
			{},
			{"floor_text": "src/module.py:2\tFLOOR_CRITICAL_KEYWORD:RESOURCE\treview_alpha\tleak\n"},
		),
		(
			# The NIT belongs to another finding block; the anchored block has none.
			"nit in another block",
			{
				"alpha": _nit_finding("src/module.py", 2, severity=None) + _nit_finding("src/other.py", 9),
				"beta": nit_b,
			},
			{},
			{},
		),
		(
			# A second severity line in the same block that is not NIT sticks.
			"sticky other",
			{"alpha": nit_a.replace("SEVERITY: NIT\n", "SEVERITY: NIT\nSeverity: HIGH\n"), "beta": nit_b},
			{},
			{},
		),
		("switch off", {"alpha": nit_a, "beta": nit_b}, {}, {"nit_enabled": "false"}),
	]
	for name, reviewers, issue_kwargs, run_kwargs in cases:
		with tempfile.TemporaryDirectory() as td:
			workspace = _conv_workspace(td)
			full = {**reviewers, "gamma": "No findings.\n"}
			result = _run_convergence(workspace, _nit_issue(**issue_kwargs), reviewers=full, **run_kwargs)
			assert result.returncode == 0, result.stderr
			log = _conv_log(result)
			assert "blocking=1 advisory_lone=0 outcome=continue applied=1 reason=applied advisory_nit=0" in log, (name, log)
			assert "=== ISSUE 001 ===" in (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")


def test_convergence_nit_only_critical_tag_in_narrowed_range_keeps_blocking() -> None:
	# The floor helper stores only the first line of a cited range (10 for
	# "10-40"); the consolidator narrowed the finding to line 30. The NIT-only
	# branch must still see the critical tag inside the reviewer range.
	reviewers = {
		"alpha": _nit_finding("src/module.py", "10-40"),
		"beta": _nit_finding("src/module.py", "10-40"),
		"gamma": "No findings.\n",
	}
	floor = "src/module.py:10\tFLOOR_CRITICAL_KEYWORD:RESOURCE\treview_alpha\tleak\n"
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, _nit_issue(lines="30"), reviewers=reviewers, floor_text=floor)
		assert result.returncode == 0, result.stderr
		log = _conv_log(result)
		assert "blocking=1 advisory_lone=0 outcome=continue applied=1 reason=applied advisory_nit=0" in log, log
		assert "=== ISSUE 001 ===" in (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
	# Control: the same finding with no critical tag is NIT-only advisory.
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, _nit_issue(lines="30"), reviewers=reviewers)
		assert result.returncode == 0, result.stderr
		assert "blocking=0 advisory_lone=1 outcome=approve applied=1 reason=applied advisory_nit=1" in _conv_log(result)
	# Pass-1 filtering drops beta (silent in pass 1), so cnt falls below the
	# quorum; the quorum branch must still honour the widened window, for a
	# NIT-only finding and for a MAJOR one.
	for severity in ("NIT", "MAJOR"):
		p2 = {name: (_nit_finding("src/module.py", "10-40", severity=severity) if name != "gamma" else text) for name, text in reviewers.items()}
		pass1 = {"alpha": p2["alpha"], "beta": "No findings.\n", "gamma": "No findings.\n"}
		with tempfile.TemporaryDirectory() as td:
			workspace = _conv_workspace(td)
			result = _run_convergence(workspace, _nit_issue(lines="30"), reviewers=p2, pass1_reviewers=pass1, floor_text=floor)
			assert result.returncode == 0, result.stderr
			log = _conv_log(result)
			assert "blocking=1 advisory_lone=0 outcome=continue applied=1 reason=applied advisory_nit=0 pass1_support=on" in log, (severity, log)
			assert "=== ISSUE 001 ===" in (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")


def test_convergence_quote_backed_supporter_widens_critical_tag_window() -> None:
	# Alpha cites line 10 (critical tag there) and supports LINES: 30 only
	# through the EVIDENCE quote; beta cites line 30. The same-file anchor of
	# alpha's quoted block must widen the floor window, on the quorum branch
	# (beta dropped by pass 1) and on the NIT-only branch (no pass 1).
	quote = "the cleanup path leaks the open handle"
	floor = "src/module.py:10\tFLOOR_CRITICAL_KEYWORD:RESOURCE\treview_alpha\tleak\n"
	issue = _conv_issue("001", lines="30", flagged_by="alpha, beta", evidence=f'alpha> "{quote}"')
	for severity, pass1_on in (("MAJOR", True), ("NIT", False)):
		p2 = {
			"alpha": _nit_finding("src/module.py", 10, severity=severity, problem=quote),
			"beta": _nit_finding("src/module.py", 30, severity=severity, problem="same concern here"),
			"gamma": "No findings.\n",
		}
		pass1 = {"alpha": p2["alpha"], "beta": "No findings.\n", "gamma": "No findings.\n"} if pass1_on else None
		for floor_text, expected in ((floor, "blocking=1 advisory_lone=0"), ("", "blocking=0 advisory_lone=1")):
			with tempfile.TemporaryDirectory() as td:
				workspace = _conv_workspace(td)
				result = _run_convergence(workspace, issue, reviewers=p2, pass1_reviewers=pass1, floor_text=floor_text)
				assert result.returncode == 0, result.stderr
				assert expected in _conv_log(result), (severity, floor_text, _conv_log(result))


def test_convergence_nit_only_rounds_and_docs_paths() -> None:
	# Code path in round 2: the rule is not active, the NIT finding blocks.
	reviewers = {"alpha": _nit_finding("src/module.py", 2), "beta": _nit_finding("src/module.py", 3), "gamma": "No findings.\n"}
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, _nit_issue(), reviewers=reviewers, round_count="1")
		assert "round=2 blocking=1 advisory_lone=0 outcome=continue applied=0 reason=disabled_round advisory_nit=0" in _conv_log(result)
	# Documentation path in round 1: NIT-only from two reviewers is advisory.
	path = "changelog.d/10459-timeout.md"
	docs_reviewers = {"alpha": _nit_finding(path, 2), "beta": _nit_finding(path, 3), "gamma": "No findings.\n"}
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(
			workspace, _nit_issue(file_path=path, lens="DOCS & COMMENTS"), reviewers=docs_reviewers, round_count="0"
		)
		assert "round=1 blocking=0 advisory_lone=1 outcome=approve applied=0 reason=docs_only advisory_nit=1" in _conv_log(result)
		assert "=== ADVISORY ISSUE 001 ===" in (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")


def test_convergence_pass1_echo_does_not_count() -> None:
	reviewers = {
		"alpha": _nit_finding("src/module.py", 2, severity="MAJOR"),
		"beta": _nit_finding("src/module.py", 3, severity="MAJOR"),
		"gamma": "No findings.\n",
	}
	pass1 = {"alpha": reviewers["alpha"], "beta": "No findings.\n", "gamma": "No findings.\n"}
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, _nit_issue(flagged_by="alpha, beta"), reviewers=reviewers, pass1_reviewers=pass1)
		assert result.returncode == 0, result.stderr
		log = _conv_log(result)
		assert "blocking=0 advisory_lone=1 outcome=approve applied=1 reason=applied advisory_nit=0 pass1_support=on" in log, log
		issues = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
		# Every pass-2 supporter is still listed.
		assert "CONVERGENCE_REVIEWERS: alpha,beta" in issues


def test_convergence_pass1_support_cases() -> None:
	reviewers = {
		"alpha": _nit_finding("src/module.py", 2, severity="MAJOR"),
		"beta": _nit_finding("src/module.py", 3, severity="MAJOR"),
		"gamma": "No findings.\n",
	}
	echo = {"alpha": reviewers["alpha"], "beta": "No findings.\n", "gamma": "No findings.\n"}
	cases = [
		# Support in both passes counts (pass-1 line drift within tolerance).
		("both passes", {"pass1_reviewers": {**echo, "beta": _nit_finding("src/module.py", 5, severity="MAJOR")}}, "on"),
		("bundle missing", {}, "unavailable"),
		("switch off", {"pass1_reviewers": echo, "pass1_enabled": "false"}, "off"),
		# A failed pass-1 section is no evidence: beta keeps its pass-2 support.
		("pass-1 failed", {"pass1_reviewers": {**echo, "beta": "Reviewer beta failed after 3 attempts.\n"}}, "on"),
		("pass-1 section absent", {"pass1_reviewers": {"alpha": echo["alpha"], "gamma": "No findings.\n"}}, "on"),
		(
			"every pass-1 section failed",
			{"pass1_reviewers": {"alpha": "Reviewer alpha failed after 3 attempts.\n", "beta": "Reviewer beta failed after 3 attempts.\n"}},
			"unavailable",
		),
	]
	for name, run_kwargs, state in cases:
		with tempfile.TemporaryDirectory() as td:
			workspace = _conv_workspace(td)
			result = _run_convergence(workspace, _nit_issue(flagged_by="alpha, beta"), reviewers=reviewers, **run_kwargs)
			assert result.returncode == 0, result.stderr
			log = _conv_log(result)
			assert f"blocking=1 advisory_lone=0 outcome=continue applied=1 reason=applied advisory_nit=0 pass1_support={state}" in log, (name, log)


def test_convergence_pass1_non_nit_rating_keeps_blocking() -> None:
	# Both reviewers rate it NIT in pass 2, but alpha rated it MAJOR in pass 1.
	reviewers = {"alpha": _nit_finding("src/module.py", 2), "beta": _nit_finding("src/module.py", 3), "gamma": "No findings.\n"}
	pass1 = {**reviewers, "alpha": _nit_finding("src/module.py", 2, severity="MAJOR")}
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, _nit_issue(), reviewers=reviewers, pass1_reviewers=pass1)
		assert "blocking=1 advisory_lone=0 outcome=continue applied=1 reason=applied advisory_nit=0 pass1_support=on" in _conv_log(result)


_AMBIGUOUS_QUOTE = "the wording overstates the cost saving"


def test_convergence_nit_quote_also_in_non_nit_block_keeps_blocking() -> None:
	# The same EVIDENCE quote sits in a NIT block and a MAJOR block of alpha:
	# ambiguous, so it never makes alpha NIT (quote fallback and anchor path).
	nit_q = _nit_finding("src/module.py", 2, problem=_AMBIGUOUS_QUOTE)
	major_q = _nit_finding("src/module.py", 40, severity="MAJOR", problem=_AMBIGUOUS_QUOTE)
	beta = _nit_finding("src/module.py", 3, problem=_AMBIGUOUS_QUOTE)
	for lines in ("90", "2"):
		for alpha, expected in ((nit_q, "blocking=0 advisory_lone=1"), (nit_q + major_q, "blocking=1 advisory_lone=0")):
			reviewers = {"alpha": alpha, "beta": beta, "gamma": "No findings.\n"}
			with tempfile.TemporaryDirectory() as td:
				workspace = _conv_workspace(td)
				issue = _conv_issue("001", lines=lines, flagged_by="alpha, beta", evidence=f'alpha> "{_AMBIGUOUS_QUOTE}"')
				result = _run_convergence(workspace, issue, reviewers=reviewers)
				assert result.returncode == 0, result.stderr
				assert expected in _conv_log(result), (lines, _conv_log(result))


def test_convergence_advisory_nit_counts_below_quorum_nit() -> None:
	# One NIT supporter: demoted by the quorum branch, still counted NIT-only.
	reviewers = {"alpha": _nit_finding("src/module.py", 2), "beta": "No findings.\n", "gamma": "No findings.\n"}
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, _nit_issue(), reviewers=reviewers)
		assert "blocking=0 advisory_lone=1 outcome=approve applied=1 reason=applied advisory_nit=1" in _conv_log(result)
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		result = _run_convergence(workspace, _nit_issue(), reviewers=reviewers, nit_enabled="false")
		assert "blocking=0 advisory_lone=1 outcome=approve applied=1 reason=applied advisory_nit=0" in _conv_log(result)


def test_convergence_floor_failure_marker_keeps_blocking() -> None:
	reviewers = {"alpha": _nit_finding("src/module.py", 2), "beta": _nit_finding("src/module.py", 3), "gamma": "No findings.\n"}
	with tempfile.TemporaryDirectory() as td:
		workspace = _conv_workspace(td)
		(workspace / "runtime").mkdir(parents=True, exist_ok=True)
		(workspace / "runtime" / "floor_tags.txt.failed").write_text("", encoding="utf-8")
		issues = _nit_issue()
		result = _run_convergence(workspace, issues, reviewers=reviewers)
		assert result.returncode == 0, result.stderr
		assert "blocking=1 advisory_lone=0 outcome=continue applied=0 reason=input_unavailable advisory_nit=0" in _conv_log(result)
		assert "=== ISSUE 001 ===" in (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")


def _pr10815_fixture(round_shape: int) -> tuple[str, dict[str, str], dict[str, str]]:
	path = "changelog.d/pr10815-sample-fixture.md"
	two = _nit_finding(path, 13, problem="the sentence overstates the saving") + _nit_finding(
		path, 13, problem="the sentence names the wrong model"
	)
	one = _nit_finding(path, 13, problem="the sentence overstates the saving")
	pass2 = {"openai_gpt-6_2-astra": two, "anthropic_claude-opus-5_5": two, "z-ai_glm-5_3-flash": two}
	if round_shape == 3:
		pass1 = {"openai_gpt-6_2-astra": two, "anthropic_claude-opus-5_5": "No findings.\n", "z-ai_glm-5_3-flash": one}
	else:
		pass1 = {"openai_gpt-6_2-astra": two, "anthropic_claude-opus-5_5": one, "z-ai_glm-5_3-flash": "No findings.\n"}
	issues = _conv_issue(
		"001", file_path=path, lines="13", lens="DOCS COVERAGE (DIATAXIS)", flagged_by="astra, opus, glm",
		evidence='astra> "the sentence overstates the saving"',
	) + _conv_issue(
		"002", file_path=path, lines="13", lens="DOCS COVERAGE (DIATAXIS)", flagged_by="astra, glm",
		classification="nice-to-have", evidence='glm> "the sentence names the wrong model"',
	)
	return issues, pass2, pass1


def test_convergence_nit_only_pr10815_rounds_approve() -> None:
	for round_shape, round_count in ((3, "2"), (5, "4")):
		issues, pass2, pass1 = _pr10815_fixture(round_shape)
		with tempfile.TemporaryDirectory() as td:
			workspace = _conv_workspace(td)
			result = _run_convergence(workspace, issues, reviewers=pass2, pass1_reviewers=pass1, round_count=round_count)
			assert result.returncode == 0, result.stderr
			log = _conv_log(result)
			assert _CONV_LOG_RE.match(log), log
			match = re.search(r"advisory_nit=(\d+)", log)
			assert match and int(match.group(1)) >= 1, log
			assert f"round={round_shape} blocking=0 advisory_lone=2 outcome=approve applied=1 reason=applied" in log, log
			assert log.endswith("pass1_support=on"), log
			text = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
			# Both findings share one ledger anchor (same file, line and lens),
			# so the ledger keeps one entry; no blocking ISSUE block is left.
			assert "=== ISSUE " not in text and "=== ADVISORY ISSUE 00" in text


def test_convergence_nit_and_pass1_switches_off_restore_previous_result() -> None:
	issues, pass2, pass1 = _pr10815_fixture(3)
	expectations = (
		({"nit_enabled": "false", "pass1_enabled": "false"}, "blocking=2 advisory_lone=0 outcome=continue applied=1 reason=applied advisory_nit=0 pass1_support=off"),
		({"nit_enabled": "false"}, "blocking=2 advisory_lone=0 outcome=continue applied=1 reason=applied advisory_nit=0 pass1_support=on"),
		({"pass1_enabled": "off"}, "blocking=0 advisory_lone=2 outcome=approve applied=1 reason=applied advisory_nit=2 pass1_support=off"),
	)
	for run_kwargs, expected in expectations:
		with tempfile.TemporaryDirectory() as td:
			workspace = _conv_workspace(td)
			result = _run_convergence(workspace, issues, reviewers=pass2, pass1_reviewers=pass1, round_count="2", **run_kwargs)
			assert result.returncode == 0, result.stderr
			assert expected in _conv_log(result), (run_kwargs, _conv_log(result))
			if "nit_enabled" in run_kwargs:
				assert (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8") == issues


def test_unreachable_status_and_followup_header_round_trip() -> None:
	# Issue #10057: the unreachable status, its entry keys and the
	# UNREACHABLE_FOLLOWUP_ISSUE header key survive a round; switched off the
	# status maps to PERSISTING (then FIXED when absent) like older code.
	for switch, expected_status in (("true", "unreachable"), ("false", "FIXED")):
		with tempfile.TemporaryDirectory() as td:
			workspace = Path(td)
			_seed_repo(workspace, ["def sample(a, b):", "    total = a + b", "    return total"])
			ledger_path = workspace / ".ai" / "review_issue_ledger.txt"
			ledger_path.parent.mkdir(parents=True, exist_ok=True)
			ledger_path.write_text(_UNREACHABLE_PRIOR_LEDGER, encoding="utf-8")

			result = _run_ledger(workspace, "review_issues_empty.txt", 2, unreachable_enabled=switch)
			assert result.returncode == 0, result.stderr
			assert "ledger_reset=0" in result.stderr
			entries = _parse_ledger_entries(ledger_path)
			entry = entries["iss_00000000000000aa"]
			assert entry["STATUS"] == expected_status
			assert entry["EDITOR_OUTCOMES"] == "ignored: unreachable (tracked in follow-up)"
			text = ledger_path.read_text(encoding="utf-8")
			if switch == "true":
				assert "UNREACHABLE_FOLLOWUP_ISSUE: 55" in text
				assert entry["UNREACHABLE_REASON"] == "write_guard"
				assert entry["UNREACHABLE_FOLLOWUP"] == "#55"
				assert entry["PERSIST_COUNT"] == "1"
			else:
				assert "UNREACHABLE" not in text


# Issue #10680: a non-security finding the consolidator rated non-actionable
# on a path the editor cannot change is an author-side note, not a follow-up.
_LIVE_HOOK_PATH = ".claude/hooks/pr_merge_status_guard.py"


def _seed_live_hook_repo(workspace_dir: Path) -> None:
	_seed_repo(workspace_dir, ["def sample(a, b):", "    total = a + b", "    return total"])
	hook = workspace_dir / _LIVE_HOOK_PATH
	hook.parent.mkdir(parents=True, exist_ok=True)
	hook.write_text("import sys\n\nsys.exit(0)\n", encoding="utf-8")
	subprocess.run(["git", "add", _LIVE_HOOK_PATH], cwd=workspace_dir, check=True)
	subprocess.run(
		["git", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "hook"],
		cwd=workspace_dir,
		check=True,
	)


def _hook_issue(
	block_id: str,
	classification: str,
	lens: str = "CORRECTNESS",
	suggested: str = "No change needed beyond ISSUE 001.",
) -> str:
	return (
		f"=== ISSUE {block_id} ===\n"
		f"FILE: {_LIVE_HOOK_PATH}\n"
		"LINES: 1\n"
		f"LENS: {lens}\n"
		"SEVERITY: high\n"
		f"CLASSIFICATION: {classification}\n"
		"REJECTION_KIND: reviewer-wrong\n"
		"NOTES:\n"
		"  The reviewer misread the hook.\n"
		"EVIDENCE:\n"
		"  reviewer_1> \"The hook exits early.\"\n"
		"CURRENT_CODE:\n"
		"  import sys\n"
		"SUGGESTED_APPROACH:\n"
		f"  {suggested}\n"
		f"=== END ISSUE {block_id} ===\n"
	)


def _runtime_rows(workspace_dir: Path, name: str) -> list[str]:
	path = workspace_dir / "runtime" / name
	return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def test_nonactionable_unreachable_finding_becomes_accepted_residual() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_live_hook_repo(workspace)
		result = _run_ledger(workspace, "", 1, review_issues_text=_hook_issue("001", "non-actionable"))
		assert result.returncode == 0, result.stderr
		ledger_path = workspace / ".ai" / "review_issue_ledger.txt"
		entries = _parse_ledger_entries(ledger_path)
		entry = entries[_first_issue_id(entries)]
		assert entry["STATUS"] == "accepted-residual"
		assert "UNREACHABLE" not in ledger_path.read_text(encoding="utf-8")
		assert "accepted_residual_added=0" in result.stderr
		assert _runtime_rows(workspace, "review_unreachable_new.tsv") == []
		assert _runtime_rows(workspace, "review_unreachable_all.tsv") == []
		notes = _runtime_rows(workspace, "review_no_change_site_notes.tsv")
		assert len(notes) == 1
		fields = notes[0].split("\t")
		assert fields[1:7] == [_LIVE_HOOK_PATH, "1", "CORRECTNESS", "high", "No change needed beyond ISSUE 001.", "nonactionable"]
		issues = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
		assert "=== RESIDUAL ISSUE 001 ===" in issues
		assert "=== ISSUE 001 ===" not in issues


def test_nonactionable_skip_keeps_must_fix_and_security_rows() -> None:
	cases = (
		("must-fix", "CORRECTNESS", "false"),
		("non-actionable", "SECURITY & INPUT VALIDATION", "true"),
	)
	for classification, lens, security in cases:
		with tempfile.TemporaryDirectory() as td:
			workspace = Path(td)
			_seed_live_hook_repo(workspace)
			result = _run_ledger(workspace, "", 1, review_issues_text=_hook_issue("001", classification, lens))
			assert result.returncode == 0, result.stderr
			entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
			entry = entries[_first_issue_id(entries)]
			assert entry["STATUS"] == "unreachable", (classification, entry)
			assert entry["UNREACHABLE_REASON"] == "live_safety_hook"
			assert entry["UNREACHABLE_SECURITY"] == security
			new_rows = _runtime_rows(workspace, "review_unreachable_new.tsv")
			assert len(new_rows) == 1
			assert new_rows[0].split("\t")[4] == security
			assert _runtime_rows(workspace, "review_no_change_site_notes.tsv") == []


def test_nonactionable_skip_switch_off_restores_unreachable() -> None:
	for switch in ("false", "0", "no", "OFF"):
		with tempfile.TemporaryDirectory() as td:
			workspace = Path(td)
			_seed_live_hook_repo(workspace)
			result = _run_ledger(
				workspace,
				"",
				1,
				review_issues_text=_hook_issue("001", "non-actionable"),
				skip_nonactionable=switch,
			)
			assert result.returncode == 0, result.stderr
			entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
			entry = entries[_first_issue_id(entries)]
			assert entry["STATUS"] == "unreachable", (switch, entry)
			assert entry["UNREACHABLE_REASON"] == "live_safety_hook"
			assert entry["UNREACHABLE_FOLLOWUP"] == "pending"
			assert len(_runtime_rows(workspace, "review_unreachable_new.tsv")) == 1
			assert _runtime_rows(workspace, "review_no_change_site_notes.tsv") == []
			issues = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
			assert "=== UNREACHABLE ISSUE 001 ===" in issues


# Issue #10721 (AUD-002): in the workflow source repository a non-security
# finding on a paired live copy (`live_safety_hook`) is an author-side note.
_PAIRED_LIVE_COPY_SUMMARY = "paired live copy: the parity check and the live-copy sync/pre-merge hold carry this change"


def _seed_template_twin(workspace_dir: Path, text: str = "import sys\n\nsys.exit(1)\n") -> None:
	# The workflow-templates/ twin of the live hook; the default text differs
	# from the live copy (drift).
	twin = workspace_dir / "workflow-templates" / _LIVE_HOOK_PATH
	twin.parent.mkdir(parents=True, exist_ok=True)
	# The sync reader needs the divergence allowlist; without it the ledger keeps the follow-up.
	allow = workspace_dir / ".github" / "ai" / "claude_template_divergence.json"
	allow.parent.mkdir(parents=True, exist_ok=True)
	if not allow.exists():
		allow.write_text('{"divergent": {}}\n', encoding="utf-8")
	twin.write_text(text, encoding="utf-8")
	subprocess.run(["git", "add", str(twin.relative_to(workspace_dir))], cwd=workspace_dir, check=True)
	subprocess.run(["git", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "twin"], cwd=workspace_dir, check=True)


def test_paired_live_copy_must_fix_becomes_accepted_residual() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_live_hook_repo(workspace)
		_seed_template_twin(workspace)
		result = _run_ledger(
			workspace,
			"",
			1,
			review_issues_text=_hook_issue("001", "must-fix"),
			workflow_source_repo="true",
		)
		assert result.returncode == 0, result.stderr
		ledger_path = workspace / ".ai" / "review_issue_ledger.txt"
		entries = _parse_ledger_entries(ledger_path)
		entry = entries[_first_issue_id(entries)]
		assert entry["STATUS"] == "accepted-residual"
		assert "UNREACHABLE" not in ledger_path.read_text(encoding="utf-8")
		assert "accepted_residual_added=0" in result.stderr
		assert _runtime_rows(workspace, "review_unreachable_new.tsv") == []
		assert _runtime_rows(workspace, "review_unreachable_all.tsv") == []
		notes = _runtime_rows(workspace, "review_no_change_site_notes.tsv")
		assert len(notes) == 1
		fields = notes[0].split("\t")
		assert fields[1:7] == [_LIVE_HOOK_PATH, "1", "CORRECTNESS", "high", _PAIRED_LIVE_COPY_SUMMARY, "paired_live_copy"]
		issues = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
		assert "=== RESIDUAL ISSUE 001 ===" in issues
		assert "=== ISSUE 001 ===" not in issues

	# An earlier note branch wins: a non-actionable finding keeps its row kind.
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_live_hook_repo(workspace)
		result = _run_ledger(
			workspace,
			"",
			1,
			review_issues_text=_hook_issue("001", "non-actionable"),
			workflow_source_repo="true",
		)
		assert result.returncode == 0, result.stderr
		notes = _runtime_rows(workspace, "review_no_change_site_notes.tsv")
		assert len(notes) == 1
		assert notes[0].split("\t")[6] == "nonactionable"


def test_paired_live_copy_without_drift_keeps_followup() -> None:
	# #10721 review: the note holds only for drift. Identical copies (a defect
	# shared by the live hook and its template) or a missing twin keep the
	# unreachable follow-up.
	for twin in ("identical", "missing"):
		with tempfile.TemporaryDirectory() as td:
			workspace = Path(td)
			_seed_live_hook_repo(workspace)
			if twin == "identical":
				_seed_template_twin(workspace, (workspace / _LIVE_HOOK_PATH).read_text(encoding="utf-8"))
			result = _run_ledger(
				workspace,
				"",
				1,
				review_issues_text=_hook_issue("001", "must-fix"),
				workflow_source_repo="true",
			)
			assert result.returncode == 0, result.stderr
			entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
			entry = entries[_first_issue_id(entries)]
			assert entry["STATUS"] == "unreachable", (twin, entry)
			assert entry["UNREACHABLE_REASON"] == "live_safety_hook"
			assert len(_runtime_rows(workspace, "review_unreachable_new.tsv")) == 1
			assert _runtime_rows(workspace, "review_no_change_site_notes.tsv") == []


def test_paired_live_copy_keeps_security_and_dot_directory_rows() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_live_hook_repo(workspace)
		_seed_template_twin(workspace)  # drifted twin: only the guard under test keeps the follow-up
		result = _run_ledger(
			workspace,
			"",
			1,
			review_issues_text=_hook_issue("001", "must-fix", "SECURITY & INPUT VALIDATION"),
			workflow_source_repo="true",
			paired_live_copy_residual="true",
		)
		assert result.returncode == 0, result.stderr
		entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		entry = entries[_first_issue_id(entries)]
		assert entry["STATUS"] == "unreachable", entry
		assert entry["UNREACHABLE_REASON"] == "live_safety_hook"
		assert entry["UNREACHABLE_SECURITY"] == "true"
		new_rows = _runtime_rows(workspace, "review_unreachable_new.tsv")
		assert len(new_rows) == 1
		assert new_rows[0].split("\t")[4] == "true"
		assert _runtime_rows(workspace, "review_no_change_site_notes.tsv") == []

	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_live_hook_repo(workspace)
		dot_path = ".github/ai/x.json"
		(workspace / ".github" / "ai").mkdir(parents=True, exist_ok=True)
		(workspace / dot_path).write_text("{}\n", encoding="utf-8")
		subprocess.run(["git", "add", dot_path], cwd=workspace, check=True)
		subprocess.run(
			["git", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "dot"],
			cwd=workspace,
			check=True,
		)
		result = _run_ledger(
			workspace,
			"",
			1,
			review_issues_text=_hook_issue("001", "must-fix").replace(_LIVE_HOOK_PATH, dot_path),
			workflow_source_repo="true",
			paired_live_copy_residual="true",
		)
		assert result.returncode == 0, result.stderr
		entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		entry = entries[_first_issue_id(entries)]
		assert entry["STATUS"] == "unreachable", entry
		assert entry["UNREACHABLE_REASON"] == "dot_directory"
		assert len(_runtime_rows(workspace, "review_unreachable_new.tsv")) == 1
		assert _runtime_rows(workspace, "review_no_change_site_notes.tsv") == []


def test_paired_live_copy_switch_off_restores_unreachable() -> None:
	for switch in ("false", "0", "no", "OFF"):
		with tempfile.TemporaryDirectory() as td:
			workspace = Path(td)
			_seed_live_hook_repo(workspace)
			_seed_template_twin(workspace)  # drifted twin: only the guard under test keeps the follow-up
			result = _run_ledger(
				workspace,
				"",
				1,
				review_issues_text=_hook_issue("001", "must-fix"),
				workflow_source_repo="true",
				paired_live_copy_residual=switch,
			)
			assert result.returncode == 0, result.stderr
			entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
			entry = entries[_first_issue_id(entries)]
			assert entry["STATUS"] == "unreachable", (switch, entry)
			assert entry["UNREACHABLE_REASON"] == "live_safety_hook"
			assert entry["UNREACHABLE_FOLLOWUP"] == "pending"
			assert len(_runtime_rows(workspace, "review_unreachable_new.tsv")) == 1
			assert _runtime_rows(workspace, "review_no_change_site_notes.tsv") == []
			issues = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
			assert "=== UNREACHABLE ISSUE 001 ===" in issues


def test_paired_live_copy_consumer_repo_keeps_followup() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_live_hook_repo(workspace)
		_seed_template_twin(workspace)  # drifted twin: only the guard under test keeps the follow-up
		result = _run_ledger(
			workspace,
			"",
			1,
			review_issues_text=_hook_issue("001", "must-fix"),
			workflow_source_repo="false",
		)
		assert result.returncode == 0, result.stderr
		entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		entry = entries[_first_issue_id(entries)]
		assert entry["STATUS"] == "unreachable", entry
		assert entry["UNREACHABLE_REASON"] == "live_safety_hook"
		assert len(_runtime_rows(workspace, "review_unreachable_new.tsv")) == 1
		assert _runtime_rows(workspace, "review_no_change_site_notes.tsv") == []


# Issue #11985 (AUD-005): a non-security nice-to-have finding on a path the
# editor cannot change is an author-side note (kind `non_blocking`), not a follow-up.
def test_non_blocking_unreachable_findings_become_accepted_residual() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_live_hook_repo(workspace)
		issues_text = _hook_issue("001", "nice-to-have", suggested="Mention the hook in the PR body.") + _hook_issue(
			"002", "nice-to-have", suggested=""
		).replace("LINES: 1\n", "LINES: 2\n", 1)
		result = _run_ledger(workspace, "", 1, review_issues_text=issues_text)
		assert result.returncode == 0, result.stderr
		ledger_path = workspace / ".ai" / "review_issue_ledger.txt"
		entries = _parse_ledger_entries(ledger_path)
		assert len(entries) == 2
		assert {entry["STATUS"] for entry in entries.values()} == {"accepted-residual"}
		assert "UNREACHABLE" not in ledger_path.read_text(encoding="utf-8")
		assert "accepted_residual_added=0" in result.stderr
		assert _runtime_rows(workspace, "review_unreachable_new.tsv") == []
		assert _runtime_rows(workspace, "review_unreachable_all.tsv") == []
		notes = sorted(
			(row.split("\t") for row in _runtime_rows(workspace, "review_no_change_site_notes.tsv")),
			key=lambda fields: fields[5],
		)
		assert len(notes) == 2
		assert [fields[6] for fields in notes] == ["non_blocking", "non_blocking"]
		assert [fields[5] for fields in notes] == [
			"Mention the hook in the PR body.",
			"Rated nice-to-have by the review consolidator",
		]
		assert [fields[1:5] for fields in notes] == [
			[_LIVE_HOOK_PATH, line, "CORRECTNESS", "high"] for line in ("1", "2")
		]
		issues = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
		assert "=== RESIDUAL ISSUE 001 ===" in issues
		assert "=== RESIDUAL ISSUE 002 ===" in issues
		assert "=== ISSUE 001 ===" not in issues
		assert "=== ISSUE 002 ===" not in issues


# A finding noted by #11985 carries no follow-up, so under the stricter rule of
# #11993 its duplicate keeps its own.
def test_duplicate_of_non_blocking_note_keeps_followup() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_live_hook_repo(workspace)
		issues_text = _hook_issue("001", "nice-to-have") + _hook_issue("002", "duplicate-of:001")
		result = _run_ledger(workspace, "", 1, review_issues_text=issues_text)
		assert result.returncode == 0, result.stderr
		entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		assert sorted(entry["STATUS"] for entry in entries.values()) == ["accepted-residual", "unreachable"]
		new_rows = _runtime_rows(workspace, "review_unreachable_new.tsv")
		assert [row.split("\t")[6] for row in new_rows] == ["002"]
		notes = _runtime_rows(workspace, "review_no_change_site_notes.tsv")
		assert [row.split("\t")[6] for row in notes] == ["non_blocking"]


def test_non_blocking_skip_keeps_security_must_fix_and_orphan_duplicate_rows() -> None:
	cases = (
		("nice-to-have", "SECURITY & INPUT VALIDATION", "true"),
		("must-fix", "CORRECTNESS", "false"),
		# Target block missing from this round, or the finding's own block.
		("duplicate-of:009", "CORRECTNESS", "false"),
		("duplicate-of:001", "CORRECTNESS", "false"),
		("duplicate-of:abc", "CORRECTNESS", "false"),
	)
	for classification, lens, security in cases:
		with tempfile.TemporaryDirectory() as td:
			workspace = Path(td)
			_seed_live_hook_repo(workspace)
			result = _run_ledger(workspace, "", 1, review_issues_text=_hook_issue("001", classification, lens))
			assert result.returncode == 0, result.stderr
			entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
			entry = entries[_first_issue_id(entries)]
			assert entry["STATUS"] == "unreachable", (classification, entry)
			assert entry["UNREACHABLE_REASON"] == "live_safety_hook"
			assert entry["UNREACHABLE_SECURITY"] == security
			new_rows = _runtime_rows(workspace, "review_unreachable_new.tsv")
			assert len(new_rows) == 1, classification
			assert new_rows[0].split("\t")[4] == security
			assert _runtime_rows(workspace, "review_no_change_site_notes.tsv") == []


def test_non_blocking_skip_switch_off_restores_unreachable() -> None:
	for switch in ("false", "0", "no", "OFF"):
		with tempfile.TemporaryDirectory() as td:
			workspace = Path(td)
			_seed_live_hook_repo(workspace)
			issues_text = _hook_issue("001", "nice-to-have") + _hook_issue("002", "nice-to-have").replace("LINES: 1\n", "LINES: 2\n", 1)
			result = _run_ledger(workspace, "", 1, review_issues_text=issues_text, skip_non_blocking=switch)
			assert result.returncode == 0, result.stderr
			entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
			assert len(entries) == 2
			for entry in entries.values():
				assert entry["STATUS"] == "unreachable", (switch, entry)
				assert entry["UNREACHABLE_REASON"] == "live_safety_hook"
				assert entry["UNREACHABLE_FOLLOWUP"] == "pending"
			assert len(_runtime_rows(workspace, "review_unreachable_new.tsv")) == 2
			assert _runtime_rows(workspace, "review_no_change_site_notes.tsv") == []
			issues = (workspace / "runtime" / "review_issues.txt").read_text(encoding="utf-8")
			assert "=== UNREACHABLE ISSUE 001 ===" in issues
			assert "=== UNREACHABLE ISSUE 002 ===" in issues


def test_non_blocking_skip_leaves_sticky_unreachable_entry() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_live_hook_repo(workspace)
		first = _run_ledger(workspace, "", 1, review_issues_text=_hook_issue("001", "must-fix"))
		assert first.returncode == 0, first.stderr
		ledger_path = workspace / ".ai" / "review_issue_ledger.txt"
		entries = _parse_ledger_entries(ledger_path)
		issue_id = _first_issue_id(entries)
		assert entries[issue_id]["STATUS"] == "unreachable"

		second = _run_ledger(workspace, "", 2, review_issues_text=_hook_issue("001", "nice-to-have"))
		assert second.returncode == 0, second.stderr
		entries = _parse_ledger_entries(ledger_path)
		assert entries[issue_id]["STATUS"] == "unreachable"
		assert entries[issue_id]["UNREACHABLE_REASON"] == "live_safety_hook"
		assert _runtime_rows(workspace, "review_no_change_site_notes.tsv") == []
		assert len(_runtime_rows(workspace, "review_unreachable_all.tsv")) == 1


# #11985 review: a non-blocking note from round 1 escalated to must-fix in
# round 2 (same issue id) takes the unreachable follow-up path.
def test_non_blocking_note_escalated_to_must_fix_becomes_unreachable() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_live_hook_repo(workspace)
		first = _run_ledger(workspace, "", 1, review_issues_text=_hook_issue("001", "nice-to-have"))
		assert first.returncode == 0, first.stderr
		ledger_path = workspace / ".ai" / "review_issue_ledger.txt"
		entries = _parse_ledger_entries(ledger_path)
		issue_id = _first_issue_id(entries)
		assert entries[issue_id]["STATUS"] == "accepted-residual"

		still_nice = _run_ledger(workspace, "", 2, review_issues_text=_hook_issue("001", "nice-to-have"))
		assert still_nice.returncode == 0, still_nice.stderr
		assert _parse_ledger_entries(ledger_path)[issue_id]["STATUS"] == "accepted-residual"
		assert len(_runtime_rows(workspace, "review_no_change_site_notes.tsv")) == 1

		second = _run_ledger(workspace, "", 3, review_issues_text=_hook_issue("001", "must-fix"))
		assert second.returncode == 0, second.stderr
		entries = _parse_ledger_entries(ledger_path)
		assert entries[issue_id]["STATUS"] == "unreachable"
		assert entries[issue_id]["UNREACHABLE_FOLLOWUP"] == "pending"
		assert len(_runtime_rows(workspace, "review_unreachable_new.tsv")) == 1
		assert _runtime_rows(workspace, "review_no_change_site_notes.tsv") == []


def _advisory_hook_issue(block_id: str, prior: str) -> str:
	return _hook_issue(block_id, "advisory-lone").replace(
		"CLASSIFICATION: advisory-lone\n",
		f"CLASSIFICATION: advisory-lone\nCONVERGENCE_PRIOR_CLASSIFICATION: {prior}\nCONVERGENCE_REVIEWERS: 1\nCONVERGENCE_ROUND: 1\n",
		1,
	)


# #11985 review: a convergence-demoted finding is non-blocking only when its
# recorded prior rating was nice-to-have.
def test_non_blocking_skip_reads_convergence_prior_classification() -> None:
	for prior, expected in (("nice-to-have", "accepted-residual"), ("must-fix", "unreachable")):
		with tempfile.TemporaryDirectory() as td:
			workspace = Path(td)
			_seed_live_hook_repo(workspace)
			result = _run_ledger(workspace, "", 1, review_issues_text=_advisory_hook_issue("001", prior))
			assert result.returncode == 0, result.stderr
			entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
			assert entries[_first_issue_id(entries)]["STATUS"] == expected, (prior, entries)
			notes = _runtime_rows(workspace, "review_no_change_site_notes.tsv")
			assert len(notes) == (1 if expected == "accepted-residual" else 0), prior


# #11985 review: mutual duplicates leave nothing to carry the fix, so both
# keep the unreachable follow-up path.
def test_non_blocking_skip_refuses_mutual_duplicates() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_live_hook_repo(workspace)
		issues_text = _hook_issue("001", "duplicate-of:002") + _hook_issue("002", "duplicate-of:001").replace(
			"LINES: 1\n", "LINES: 2\n", 1
		)
		result = _run_ledger(workspace, "", 1, review_issues_text=issues_text)
		assert result.returncode == 0, result.stderr
		entries = _parse_ledger_entries(workspace / ".ai" / "review_issue_ledger.txt")
		assert {entry["STATUS"] for entry in entries.values()} == {"unreachable"}
		assert _runtime_rows(workspace, "review_no_change_site_notes.tsv") == []



# #11985 review: only notes the non-blocking branch recorded
# (`NOTE_KIND: non_blocking`) are reopened; a #10680 note whose rating drifts
# to must-fix in a later round keeps its earlier accepted-residual status.
def test_non_blocking_reopen_leaves_other_note_kinds() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_live_hook_repo(workspace)
		first = _run_ledger(workspace, "", 1, review_issues_text=_hook_issue("001", "non-actionable"))
		assert first.returncode == 0, first.stderr
		ledger_path = workspace / ".ai" / "review_issue_ledger.txt"
		assert "NOTE_KIND" not in ledger_path.read_text(encoding="utf-8")
		issue_id = _first_issue_id(_parse_ledger_entries(ledger_path))

		second = _run_ledger(workspace, "", 2, review_issues_text=_hook_issue("001", "must-fix"))
		assert second.returncode == 0, second.stderr
		entries = _parse_ledger_entries(ledger_path)
		assert entries[issue_id]["STATUS"] == "accepted-residual"
		assert "UNREACHABLE" not in ledger_path.read_text(encoding="utf-8")
		assert _runtime_rows(workspace, "review_unreachable_new.tsv") == []


# #11985 review: with REVIEW_LEDGER_PERSIST_LIMIT=1 a non-blocking note is
# accepted at the limit; a later must-fix rating still takes the follow-up path.
def test_non_blocking_note_at_persist_limit_escalates_to_unreachable() -> None:
	with tempfile.TemporaryDirectory() as td:
		workspace = Path(td)
		_seed_live_hook_repo(workspace)
		first = _run_ledger(workspace, "", 1, persist_limit=1, review_issues_text=_hook_issue("001", "nice-to-have"))
		assert first.returncode == 0, first.stderr
		ledger_path = workspace / ".ai" / "review_issue_ledger.txt"
		entries = _parse_ledger_entries(ledger_path)
		issue_id = _first_issue_id(entries)
		assert entries[issue_id]["STATUS"] == "accepted-residual"
		assert entries[issue_id]["NOTE_KIND"] == "non_blocking"

		second = _run_ledger(workspace, "", 2, persist_limit=1, review_issues_text=_hook_issue("001", "must-fix"))
		assert second.returncode == 0, second.stderr
		assert "ledger_reset=0" in second.stderr
		entries = _parse_ledger_entries(ledger_path)
		assert entries[issue_id]["STATUS"] == "unreachable"
		assert entries[issue_id]["UNREACHABLE_FOLLOWUP"] == "pending"
		assert "NOTE_KIND" not in entries[issue_id]
		assert len(_runtime_rows(workspace, "review_unreachable_new.tsv")) == 1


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


# ---------------------------------------------------------------------------
# Issue #12765: this round's security-lens files for the security-hold release
# ---------------------------------------------------------------------------

def _raised_block(block_id: str, file_path: str, lens: str) -> str:
	return (
		f"=== ISSUE {block_id} ===\n"
		f"FILE: {file_path}\n"
		"LINES: 2\n"
		f"LENS: {lens}\n"
		"SEVERITY: high\n"
		"CLASSIFICATION: must-fix\n"
		"EVIDENCE:\n"
		"  reviewer_1> \"Missing guard on this step.\"\n"
		"CURRENT_CODE:\n"
		"  total = a + b\n"
		"SUGGESTED_APPROACH:\n"
		"  Add the guard.\n"
		f"=== END ISSUE {block_id} ===\n"
	)


def test_security_raised_paths_written_every_full_run(tmp_path: Path) -> None:
	_seed_repo(tmp_path, ["def add(a, b):", "\ttotal = a + b", "\treturn total"])
	raised = tmp_path / "runtime" / "review_security_raised_paths.txt"
	text = (
		_raised_block("001", "src/module.py", "SECURITY & INPUT VALIDATION")
		+ _raised_block("002", "src/module.py", "TRUST-BOUNDARY REVIEW")
		+ _raised_block("003", "README.md", "CORRECTNESS & LOGIC")
	)
	first = _run_ledger(tmp_path, "", 1, review_issues_text=text)
	assert first.returncode == 0, first.stderr
	# Security lenses only, sorted and de-duplicated.
	assert raised.read_text(encoding="utf-8") == "src/module.py\n"
	ledger_before = (tmp_path / ".ai" / "review_issue_ledger.txt").read_text(encoding="utf-8")
	assert "review_security_raised_paths" not in ledger_before
	# A round with no security finding writes the file empty ("none raised").
	second = _run_ledger(tmp_path, "", 2, review_issues_text=_raised_block("003", "README.md", "CORRECTNESS & LOGIC"))
	assert second.returncode == 0, second.stderr
	assert raised.exists() and raised.read_text(encoding="utf-8") == ""
	# Switched off: the file is not written (the hold is off too).
	third = _run_ledger(tmp_path, "", 3, review_issues_text=text, unreachable_enabled="false")
	assert third.returncode == 0, third.stderr
	assert not raised.exists()
