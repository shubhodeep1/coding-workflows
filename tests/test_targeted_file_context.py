#!/usr/bin/env python3
"""Contract tests for scripts/targeted_file_context.py.

The helper inlines likely-to-be-edited files into the Codex prompt so the
editor's first turn is a write, not a read. Pin the input-mode contract
(plan / paths-file / paths union), the per-file size cap (big files get a
"too large to inline" marker, NOT a head-truncated copy), the total-budget
cap, and the path-traversal guard.

Layout follows the rest of tests/ in this repo: zero-arg test functions
plus a manual `main()` runner so CI can execute the file with
`python3 tests/test_targeted_file_context.py` (no pytest dependency).
"""
from __future__ import annotations

import io
import contextlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import targeted_file_context as targeted_file_context_module  # noqa: E402

from targeted_file_context import (  # noqa: E402
	SEMBLE_QUERY_TIMEOUT_SECS,
	emit_context,
	extract_paths_from_plan,
	main as targeted_file_context_main,
	parse_paths_arg,
	parse_paths_file,
)


os.environ["SEMBLE_LOG_CONTEXT"] = "contract-test"


def test_semble_log_context_normalization_matches_shell_contract() -> None:
	original = os.environ.get("SEMBLE_LOG_CONTEXT")
	try:
		os.environ["SEMBLE_LOG_CONTEXT"] = " --contract--\t test-- "
		assert targeted_file_context_module._normalized_semble_log_context() == "contract-test"

		os.environ["SEMBLE_LOG_CONTEXT"] = "--"
		assert targeted_file_context_module._normalized_semble_log_context() is None
	finally:
		if original is None:
			os.environ.pop("SEMBLE_LOG_CONTEXT", None)
		else:
			os.environ["SEMBLE_LOG_CONTEXT"] = original


def _make_fake_semble_script(path: Path, *, stdout: str = "", stderr: str = "", exit_code: int = 0) -> None:
	path.write_text(
		"#!/usr/bin/env python3\n"
		"import sys\n"
		f"sys.stdout.write({stdout!r})\n"
		f"sys.stderr.write({stderr!r})\n"
		f"raise SystemExit({exit_code})\n",
		encoding="utf-8",
	)
	path.chmod(0o755)


def test_extracts_files_likely_to_change_section_only() -> None:
	plan = """
Implementation Plan

1. Files likely to change
- `contracts/FunOFTAdapter.sol`
- `test/CrossChain.test.ts`

2. Functions or modules to implement
- In `docs/not-a-target.md`, explain nothing.
"""

	assert extract_paths_from_plan(plan) == [
		"contracts/FunOFTAdapter.sol",
		"test/CrossChain.test.ts",
	]


def test_extract_handles_alternate_section_headers() -> None:
	"""'Files to modify' / 'Files expected to change' should also work."""
	for header in (
		"Files to modify",
		"Files expected to change",
		"Files to change",
		"Files likely to modify",
	):
		plan = f"{header}\n- `src/foo.py`\n- `src/bar.py`\n\nNotes\n- something\n"
		assert extract_paths_from_plan(plan) == ["src/foo.py", "src/bar.py"], header


def test_extract_terminates_on_numbered_section_with_trailing_period() -> None:
	"""The plan template at prompts/mode-plan.txt produces section
	labels of the form `1. Files likely to change.` and
	`2. Functions/modules to implement.` (numbered, trailing period).
	The scan must terminate at the next numbered section header so
	inline-backticked paths from implementation prose don't leak."""
	plan = """
Implementation Plan

1. Files likely to change.
- `contracts/FunOFTAdapter.sol`
- `test/CrossChain.test.ts`

2. Functions or modules to implement.
- Edit `contracts/leaked.sol` to do X.
- See `docs/leaked-too.md` for context.
"""
	assert extract_paths_from_plan(plan) == [
		"contracts/FunOFTAdapter.sol",
		"test/CrossChain.test.ts",
	], (
		"numbered section header with trailing period must terminate the "
		"likely-files scan; otherwise contracts/leaked.sol and "
		"docs/leaked-too.md leak from the implementation-notes section"
	)


def test_plan_prompts_ask_for_a_files_heading_followed_by_a_heading() -> None:
	"""The planner prompts ask for the file list under its own `##` heading
	and the next item under another `##` heading, so every plan parser
	(this one, plan.yml's template-owned path guard and the auto-approval
	gate) ends the list at that heading."""
	for rel in ("prompts/mode-plan.txt", "prompts/_templates/mode-plan.txt", "scripts/run_plan_codex.sh"):
		text = (REPO_ROOT / rel).read_text(encoding="utf-8")
		assert "1. `## Files likely to change` — a markdown section with exactly this heading." in text, rel
		assert "Put the next item under its own `##`" in text, rel
	plan = """
## Files likely to change
- `scripts/a.sh`
- `tests/test_a.py`

## Functions/modules to implement
- Edit `scripts/leaked.sh`.
"""
	assert extract_paths_from_plan(plan) == ["scripts/a.sh", "tests/test_a.py"]


def test_extract_does_not_treat_path_bullets_as_section_headers() -> None:
	"""A bullet like `- contracts/Foo.sol` (leading hyphen) must be
	extracted as a path, not mistaken for a section header.
	`extract_paths_from_plan()` checks SECTION_HEADER_RE before
	BULLET_RE, but SECTION_HEADER_RE requires `[A-Za-z]` after the
	optional numeric prefix — a leading `-` (or `*` / `+`) cannot
	match, so bullet lines fall through to the BULLET_RE branch and
	are extracted correctly. This test pins that the bullet character
	classes don't accidentally collide with the section-label
	alphabet."""
	plan = """
Files likely to change
- contracts/Foo.sol
- `contracts/Bar.sol`
"""
	assert extract_paths_from_plan(plan) == [
		"contracts/Foo.sol",
		"contracts/Bar.sol",
	]


def test_extract_terminates_on_markdown_heading() -> None:
	"""Plans using `## Foo` ATX headings to introduce later sections must
	terminate the likely-files scan; otherwise inline-backticked paths
	from later sections (e.g. `docs/note.md` in implementation prose)
	leak into the inlining set. Pinned by Copilot review on PR #2241."""
	plan = """
Implementation Plan

## Files likely to change
- `contracts/FunOFTAdapter.sol`
- `test/CrossChain.test.ts`

## Functions or modules to implement
- Edit the `_send` function in `contracts/leaked.sol`.
- See `docs/leaked-too.md` for context.

## Risks
- `tests/leaked-three.ts` may need updates.
"""
	assert extract_paths_from_plan(plan) == [
		"contracts/FunOFTAdapter.sol",
		"test/CrossChain.test.ts",
	], (
		"markdown ATX heading must terminate the section scan; otherwise "
		"contracts/leaked.sol / docs/leaked-too.md / tests/leaked-three.ts "
		"would smuggle into the inlining set"
	)


def test_paths_file_strips_git_porcelain_prefixes() -> None:
	"""parse_paths_file should accept `git status --porcelain` and
	`git diff --name-only` output verbatim."""
	with tempfile.TemporaryDirectory() as tmp:
		paths_file = Path(tmp) / "paths.txt"
		paths_file.write_text(
			"M  scripts/foo.sh\n"
			"?? new/file.py\n"
			"A  added.json\n"
			"# comment line\n"
			"\n"
			"plain/path/already.md\n",
			encoding="utf-8",
		)
		assert parse_paths_file(str(paths_file)) == [
			"scripts/foo.sh",
			"new/file.py",
			"added.json",
			"plain/path/already.md",
		]


def test_paths_arg_dedups_and_orders() -> None:
	assert parse_paths_arg("a/x.py , b/y.py , a/x.py") == ["a/x.py", "b/y.py"]


def test_emits_unnumbered_bounded_context() -> None:
	"""Fully-inlined files emit verbatim content (no line-number prefixes).

	Line-numbering was an apply_patch context-format echo and biased the
	OpenRouter Responses + OpenAI-slug failure path identified in the
	2026-05-07 ablation suite. Unnumbered content reads fine for the
	model and removes the bias.
	"""
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "contracts").mkdir()
		target = root / "contracts" / "FunOFT.sol"
		target.write_text("line one\nline two\n", encoding="utf-8")

		context = emit_context(
			["contracts/FunOFT.sol"],
			root,
			max_bytes=1024,
		)

		assert "=== TARGETED FILE CONTEXT ===" in context
		assert "--- FILE: contracts/FunOFT.sol" in context
		# Unnumbered content: the file lines appear verbatim, NOT with
		# `1\t` / `2\t` prefixes.
		assert "\nline one\n" in context
		assert "\nline two\n" in context
		assert "1\tline one" not in context
		assert "2\tline two" not in context
		assert "Included 1 entry" in context
		assert "1 inlined" in context


def test_header_does_not_prescribe_first_tool_call() -> None:
	"""Header MUST NOT tell the model "your first tool call should be a
	write" or use the "unless the request is already satisfied" hedge.

	Both phrasings biased the OpenRouter Responses + OpenAI-slug
	apply_patch path into reasoning-without-emit on the 2026-05-07 12:41
	smoke runs. The replacement wording presents inlined files as
	reference material and lets the model choose its own tool flow.
	"""
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "tests").mkdir()
		(root / "tests" / "smoke.txt").write_text("status: ok\n", encoding="utf-8")
		context = emit_context(["tests/smoke.txt"], root, max_bytes=1024)
		assert "=== TARGETED FILE CONTEXT ===" in context
		assert "first tool call" not in context.lower()
		assert "unless the request is already satisfied" not in context.lower()
		assert "for reference" in context.lower()


def test_plain_text_hint_on_per_file_marker() -> None:
	"""Plain-text small files (.txt / .csv / .md) get a per-file FILE
	marker hint that a shell `printf` / heredoc write is acceptable.

	The 2026-05-07 ablation showed the f06 unnumbered + shell-nudge
	combo flips OpenRouter from fail to pass on the smoke canary. The
	per-file marker keeps the hint adjacent to the file content, so it
	survives even when the header scrolls past attention on long
	prompts. Code files (.py / .ts / .sol / etc.) stay on the bare
	marker so the model's normal edit-tool choice is not perturbed.
	"""
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "tests").mkdir()
		(root / "tests" / "smoke.txt").write_text("status: ok\n", encoding="utf-8")
		(root / "tests" / "fixtures.csv").write_text("a,b\n1,2\n", encoding="utf-8")
		(root / "docs").mkdir()
		(root / "docs" / "note.md").write_text("# heading\n", encoding="utf-8")
		(root / "src").mkdir()
		(root / "src" / "lib.py").write_text("x = 1\n", encoding="utf-8")

		context = emit_context(
			["tests/smoke.txt", "tests/fixtures.csv", "docs/note.md", "src/lib.py"],
			root,
			max_bytes=4096,
		)

		# Plain-text extensions: marker carries the printf hint.
		assert "printf ... > tests/smoke.txt" in context
		assert "printf ... > tests/fixtures.csv" in context
		assert "printf ... > docs/note.md" in context
		# Code file: marker is bare, no hint.
		assert "--- FILE: src/lib.py (6 bytes) ---" in context
		assert "printf ... > src/lib.py" not in context


def test_total_budget_overflow_skips_with_marker_not_truncation() -> None:
	"""A file that would push the cumulative byte count over MAX_BYTES
	must NOT be head-truncated — that would mislead the editor when
	the edit point lives at the bottom of the file. It gets a clear
	"would overflow total budget" marker so the model uses its
	native read tool instead.

	Every path the caller passes is reported (inlined or marker) —
	there is no separate file-count cap, so a long path list never
	"silently drops" entries past some N."""
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "src").mkdir()
		# 30KB each, 4 files
		for name in ("a.py", "b.py", "c.py", "d.py"):
			(root / "src" / name).write_text("y = 1\n" * 6000, encoding="utf-8")

		context = emit_context(
			["src/a.py", "src/b.py", "src/c.py", "src/d.py"],
			root,
			max_bytes=50_000,  # only ~1.5 files fit
		)

		# First file fully inlined, the rest get markers rather than
		# mid-file truncation.
		assert "would overflow total budget" in context
		# Inlined-content sanity: the first file's `y = 1` content is
		# present verbatim (unnumbered). The other files' content is not.
		assert "\ny = 1\n" in context
		# Line-numbered prefix MUST NOT appear — fully-inlined files
		# emit verbatim content (see test_emits_unnumbered_bounded_context).
		assert "1\ty = 1" not in context
		# The marker line carries the budget context for the operator /
		# model.
		assert "max_bytes=50000" in context
		# Every path appears (inlined or marker) — no silent drops.
		for name in ("src/a.py", "src/b.py", "src/c.py", "src/d.py"):
			assert name in context, f"path {name} missing from output"


def test_non_overflow_output_stays_legacy_shape_even_with_semble_flags_present() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "src").mkdir()
		(root / "src" / "ok.py").write_text("print('ok')\n", encoding="utf-8")
		query_file = root / "query.txt"
		query_file.write_text("find relevant chunks\n", encoding="utf-8")

		legacy = emit_context(["src/ok.py"], root, max_bytes=1024)
		stderr = io.StringIO()
		with contextlib.redirect_stderr(stderr):
			with_semble_args = emit_context(
				["src/ok.py"],
				root,
				max_bytes=1024,
				semble_bin="/does/not/matter",
				semble_index=str(root / ".semble-index"),
				semble_query_text=query_file.read_text(encoding="utf-8"),
				semble_max_chunks=3,
				semble_fallback="read",
			)

		assert with_semble_args == legacy
		assert stderr.getvalue() == ""


def test_overflow_uses_semble_chunks_when_query_succeeds() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "src").mkdir()
		(root / "src" / "big.py").write_text("x = 1\n" * 2000, encoding="utf-8")
		semble = root / "fake_semble.py"
		_make_fake_semble_script(
			semble,
			stdout="chunk 1\n# lines 10-20\nchunk 2\n",
		)

		stderr = io.StringIO()
		with contextlib.redirect_stderr(stderr):
			context = emit_context(
				["src/big.py"],
				root,
				max_bytes=100,
				semble_bin=str(semble),
				semble_index=str(root / ".semble-index"),
				semble_query_text="task summary",
				semble_max_chunks=999,
			)

		assert "chunk-retrieved via semble" in context
		assert "--- FILE: src/big.py (12000 bytes; would overflow total budget" not in context
		assert "src/big.py" in context
		assert "SEMBLE_QUERY" not in context
		telemetry = stderr.getvalue()
		assert "SEMBLE_QUERY target=overflow file=src/big.py chunks=20 bytes=" in telemetry
		assert " ms=" in telemetry


def test_overflow_marker_remains_default_fallback_when_semble_unavailable() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "src").mkdir()
		(root / "src" / "big.py").write_text("x = 1\n" * 2000, encoding="utf-8")

		stderr = io.StringIO()
		with contextlib.redirect_stderr(stderr):
			context = emit_context(
				["src/big.py"],
				root,
				max_bytes=100,
				semble_bin=str(root / "missing_semble"),
				semble_index=str(root / ".semble-index"),
				semble_query_text="task summary",
			)

		assert "would overflow total budget" in context
		assert "chunk-retrieved via semble" not in context
		assert "SEMBLE_FALLBACK" not in context
		telemetry = stderr.getvalue()
		assert "SEMBLE_FALLBACK target=overflow file=src/big.py" in telemetry
		assert "context=contract-test" in telemetry
		assert " ms=" in telemetry


def test_overflow_read_fallback_emits_bounded_head_body() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "src").mkdir()
		body = "line\n" * 3000
		(root / "src" / "big.py").write_text(body, encoding="utf-8")

		context = emit_context(
			["src/big.py"],
			root,
			max_bytes=128,
			semble_bin=str(root / "missing_semble"),
			semble_index=str(root / ".semble-index"),
			semble_query_text="task summary",
			semble_fallback="read",
		)

		assert "overflow fallback read head" in context
		assert "truncated to 128 byte(s)" in context
		assert "line\nline\nline\n" in context
		assert "SEMBLE_FALLBACK" not in context
		assert "--- FILE: src/big.py (15000 bytes; would overflow total budget" not in context


def test_overflow_marker_fallback_does_not_read_file_bytes() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "src").mkdir()
		target = root / "src" / "big.py"
		target.write_text("x = 1\n" * 2000, encoding="utf-8")
		original_read_bytes = Path.read_bytes
		calls: list[Path] = []

		def _tracking_read_bytes(self: Path) -> bytes:
			calls.append(self)
			return original_read_bytes(self)

		Path.read_bytes = _tracking_read_bytes
		try:
			context = emit_context(
				["src/big.py"],
				root,
				max_bytes=100,
				semble_bin=str(root / "missing_semble"),
				semble_index=str(root / ".semble-index"),
				semble_query_text="task summary",
			)
		finally:
			Path.read_bytes = original_read_bytes

		assert "would overflow total budget" in context
		assert calls == []


def test_default_overflow_arguments_leave_a_read_tool_marker() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "big.py").write_text("value = 123\n" * 100, encoding="utf-8")
		context = emit_context(["big.py"], root, max_bytes=60)
		assert "would overflow total budget" in context
		assert "chunk-retrieved via semble" not in context


def test_overflow_read_fallback_counts_rendered_bytes_in_budget() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "src").mkdir()
		(root / "src" / "big.py").write_text("a" * 5000, encoding="utf-8")
		(root / "src" / "small.py").write_text("b" * 20, encoding="utf-8")

		context = emit_context(
			["src/big.py", "src/small.py"],
			root,
			max_bytes=128,
			semble_bin=str(root / "missing_semble"),
			semble_index=str(root / ".semble-index"),
			semble_query_text="task summary",
			semble_fallback="read",
		)

		assert "overflow fallback read head" in context
		assert "--- FILE: src/small.py (20 bytes; would overflow total budget" in context
		assert "Included 2 entries (0 inlined, 1 marker-only, 0 semble, 1 read), 128 byte(s) of source content." in context


def test_semble_query_timeout_falls_back_cleanly() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "src").mkdir()
		(root / "src" / "big.py").write_text("x = 1\n" * 2000, encoding="utf-8")
		timeout_semble = root / "sleepy_semble.py"
		timeout_semble.write_text(
			"#!/usr/bin/env python3\n"
			"import time\n"
			f"time.sleep({SEMBLE_QUERY_TIMEOUT_SECS + 1})\n",
			encoding="utf-8",
		)
		timeout_semble.chmod(0o755)

		stderr = io.StringIO()
		with contextlib.redirect_stderr(stderr):
			context = emit_context(
				["src/big.py"],
				root,
				max_bytes=100,
				semble_bin=str(timeout_semble),
				semble_index=str(root / ".semble-index"),
				semble_query_text="task summary",
			)

		assert "would overflow total budget" in context
		assert "timed out" in stderr.getvalue().lower()


def test_semble_query_oserror_falls_back_cleanly() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "src").mkdir()
		(root / "src" / "big.py").write_text("x = 1\n" * 2000, encoding="utf-8")
		original_run = targeted_file_context_module.subprocess.run

		def _raise_oserror(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
			raise OSError("simulated-oserror")

		targeted_file_context_module.subprocess.run = _raise_oserror
		stderr = io.StringIO()
		try:
			with contextlib.redirect_stderr(stderr):
				context = emit_context(
					["src/big.py"],
					root,
					max_bytes=100,
					semble_bin=str(root / "fake_semble"),
					semble_index=str(root / ".semble-index"),
					semble_query_text="task summary",
				)
		finally:
			targeted_file_context_module.subprocess.run = original_run

		assert "would overflow total budget" in context
		telemetry = stderr.getvalue()
		assert "SEMBLE_FALLBACK target=overflow file=src/big.py reason=simulated-oserror" in telemetry
		assert "context=contract-test" in telemetry
		assert " ms=" in telemetry


def test_semble_query_exception_timeout_falls_back_cleanly() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "src").mkdir()
		(root / "src" / "big.py").write_text("x = 1\n" * 2000, encoding="utf-8")
		original_run = targeted_file_context_module.subprocess.run

		def _raise_timeout(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
			raise subprocess.TimeoutExpired(cmd=["semble", "query"], timeout=SEMBLE_QUERY_TIMEOUT_SECS)

		targeted_file_context_module.subprocess.run = _raise_timeout
		stderr = io.StringIO()
		try:
			with contextlib.redirect_stderr(stderr):
				context = emit_context(
					["src/big.py"],
					root,
					max_bytes=100,
					semble_bin=str(root / "fake_semble"),
					semble_index=str(root / ".semble-index"),
					semble_query_text="task summary",
				)
		finally:
			targeted_file_context_module.subprocess.run = original_run

		assert "would overflow total budget" in context
		telemetry = stderr.getvalue()
		assert "SEMBLE_FALLBACK target=overflow file=src/big.py" in telemetry
		assert "timed out" in telemetry.lower()
		assert " ms=" in telemetry


def test_overflow_off_fallback_emits_no_representation_and_no_marker_count() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "src").mkdir()
		(root / "src" / "big.py").write_text("x = 1\n" * 2000, encoding="utf-8")

		context = emit_context(
			["src/big.py"],
			root,
			max_bytes=100,
			semble_bin=str(root / "missing_semble"),
			semble_index=str(root / ".semble-index"),
			semble_query_text="task summary",
			semble_fallback="off",
		)

		assert "--- FILE: src/big.py (12000 bytes; would overflow total budget" not in context
		assert "chunk-retrieved via semble" not in context
		assert "Suppressed overflow entries: 1." in context
		assert "(0 inlined, 0 marker-only, 0 semble, 0 read)" in context


def test_path_traversal_outside_repo_root_is_silently_dropped() -> None:
	"""A `--paths-file` source could be adversarial; resolve and refuse
	anything that escapes the repo root."""
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		context = emit_context(
			["../secret.txt", "/etc/passwd", "good/file.py"],
			root,
			max_bytes=1024,
		)
		# good/file.py doesn't exist either, but it's a valid intra-repo
		# path. No file content from outside the repo should appear.
		assert "passwd" not in context


def test_symlinks_and_git_metadata_are_not_inlined() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / ".git").mkdir()
		(root / ".git" / "config").write_text("x-access-token:SENTINEL\n", encoding="utf-8")
		(root / "docs").mkdir()
		(root / "docs" / "linked.md").symlink_to(root / ".git" / "config")
		(root / "linked-dir").symlink_to(root / "docs", target_is_directory=True)
		(root / "docs" / "regular.md").write_text("ordinary text\n", encoding="utf-8")

		context = emit_context(
			["docs/linked.md", "linked-dir/regular.md", ".git/config", ".GIT/config", "docs/regular.md"],
			root,
			max_bytes=4096,
		)
		assert "SENTINEL" not in context
		assert "--- FILE: docs/linked.md (symbolic link; not inlined) ---" in context
		assert "--- FILE: linked-dir/regular.md (symbolic link; not inlined) ---" in context
		assert "--- FILE: .git/config (.git path; not inlined) ---" in context
		assert "--- FILE: .GIT/config (.git path; not inlined) ---" in context
		assert "--- FILE: docs/regular.md (14 bytes" in context
		assert "ordinary text" in context


def test_missing_input_emits_safe_empty_block() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		context = emit_context(
			[],
			Path(tmp),
			max_bytes=1024,
		)
		assert "=== TARGETED FILE CONTEXT ===" in context
		assert "(no existing target files could be inlined)" in context


def test_disabled_by_zero_max_bytes() -> None:
	"""Set max_bytes=0 to disable inlining entirely — block becomes a
	single-line "(disabled)" marker."""
	with tempfile.TemporaryDirectory() as tmp:
		context = emit_context(
			["whatever"],
			Path(tmp),
			max_bytes=0,
		)
		assert "targeted context disabled" in context
		assert "max_bytes=0" in context


def test_paths_file_extracts_destination_from_rename_porcelain() -> None:
	"""`git status --porcelain` rename / copy entries have the form
	`R  old/path.py -> new/path.py`. The destination path is what's
	on disk and what the editor will edit, so the parser must split
	on ` -> ` and emit the post-rename name. Pinned by Copilot review
	on PR #2241."""
	with tempfile.TemporaryDirectory() as tmp:
		paths_file = Path(tmp) / "paths.txt"
		paths_file.write_text(
			"R  scripts/old.sh -> scripts/new.sh\n"
			"C  contracts/orig.sol -> contracts/copy.sol\n"
			"M  no/rename.py\n",
			encoding="utf-8",
		)
		assert parse_paths_file(str(paths_file)) == [
			"scripts/new.sh",
			"contracts/copy.sol",
			"no/rename.py",
		]


def test_paths_file_strips_diff_a_b_prefixes() -> None:
	"""parse_paths_file should accept `git diff` output that uses
	`a/` and `b/` prefixes (raw or with `+++ ` / `--- `). Pinned by
	Copilot review on PR #2241."""
	with tempfile.TemporaryDirectory() as tmp:
		paths_file = Path(tmp) / "paths.txt"
		paths_file.write_text(
			"+++ b/scripts/foo.sh\n"
			"--- a/scripts/foo.sh\n"
			"a/scripts/bar.py\n"
			"b/scripts/baz.py\n"
			"plain/path/already.md\n",
			encoding="utf-8",
		)
		# Both `a/` and `b/` prefixes stripped so the same file isn't
		# double-counted, and no spurious `b/scripts/foo.sh` entries
		# leak through.
		assert parse_paths_file(str(paths_file)) == [
			"scripts/foo.sh",
			"scripts/bar.py",
			"scripts/baz.py",
			"plain/path/already.md",
		]


def test_cli_accepts_read_fallback_mode() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		paths_file = root / "paths.txt"
		paths_file.write_text("src/file.py\n", encoding="utf-8")
		output = root / "out.txt"
		argv = sys.argv[:]
		try:
			sys.argv = [
				"targeted_file_context.py",
				"--paths-file",
				str(paths_file),
				"--repo-root",
				str(root),
				"--semble-fallback",
				"read",
				"--output",
				str(output),
			]
			assert targeted_file_context_main() == 0
		finally:
			sys.argv = argv


def test_cli_rejects_unknown_fallback_mode() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		output = root / "out.txt"
		argv = sys.argv[:]
		stderr = io.StringIO()
		try:
			sys.argv = [
				"targeted_file_context.py",
				"--repo-root",
				str(root),
				"--semble-fallback",
				"bogus",
				"--output",
				str(output),
			]
			with contextlib.redirect_stderr(stderr):
				try:
					targeted_file_context_main()
				except SystemExit as exc:
					assert exc.code != 0
				else:
					raise AssertionError("expected argparse to reject unknown fallback mode")
		finally:
			sys.argv = argv
		assert "invalid choice" in stderr.getvalue()


def _write_plan_overflow_fixture(root: Path) -> Path:
	(root / "src").mkdir()
	(root / "src" / "big.py").write_text("x = 1\n" * 2000, encoding="utf-8")
	plan_file = root / "plan.md"
	plan_file.write_text(
		"## Files likely to change\n"
		"- `src/big.py`\n"
		"\n"
		"## Functions/modules to implement\n"
		"- Edit the helper.\n",
		encoding="utf-8",
	)
	return plan_file


def test_cli_plan_file_without_semble_index_logs_no_semble_fallback() -> None:
	"""Regression (wfopt 2026-12-26 R2): implement always passes
	`--plan-file` but passes Semble arguments only when opted in. Without an
	index the plan text must not become a Semble query, so no false
	`SEMBLE_FALLBACK reason=binary-unavailable target=overflow` line is
	logged and the rendered overflow marker is unchanged."""
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		plan_file = _write_plan_overflow_fixture(root)
		output = root / "out.txt"
		argv = sys.argv[:]
		stderr = io.StringIO()
		try:
			sys.argv = [
				"targeted_file_context.py",
				"--plan-file",
				str(plan_file),
				"--repo-root",
				str(root),
				"--max-bytes",
				"100",
				"--output",
				str(output),
			]
			with contextlib.redirect_stderr(stderr):
				assert targeted_file_context_main() == 0
		finally:
			sys.argv = argv
		telemetry = stderr.getvalue()
		assert "SEMBLE_FALLBACK" not in telemetry, telemetry
		assert "SEMBLE_QUERY" not in telemetry, telemetry
		rendered = output.read_text(encoding="utf-8")
		assert "would overflow total budget" in rendered
		assert rendered == emit_context(["src/big.py"], root, 100)


def test_cli_plan_file_with_semble_index_still_queries_plan_text() -> None:
	"""With `--semble-index` passed, the plan text is still used as the
	Semble query when no `--semble-query-from` is given."""
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		plan_file = _write_plan_overflow_fixture(root)
		semble = root / "fake_semble.py"
		_make_fake_semble_script(semble, stdout="chunk 1\n# lines 10-20\nchunk 2\n")
		output = root / "out.txt"
		argv = sys.argv[:]
		stderr = io.StringIO()
		try:
			sys.argv = [
				"targeted_file_context.py",
				"--plan-file",
				str(plan_file),
				"--repo-root",
				str(root),
				"--max-bytes",
				"100",
				"--semble-bin",
				str(semble),
				"--semble-index",
				str(root / ".semble-index"),
				"--output",
				str(output),
			]
			with contextlib.redirect_stderr(stderr):
				assert targeted_file_context_main() == 0
		finally:
			sys.argv = argv
		rendered = output.read_text(encoding="utf-8")
		assert "chunk-retrieved via semble" in rendered
		assert "SEMBLE_QUERY target=overflow file=src/big.py" in stderr.getvalue()


def test_semble_overflow_blocks_stay_within_total_budget() -> None:
	"""Regression: the semble overflow path must respect `max_bytes`.

	Chunk size is set by the semble index, not by the file that triggered
	the query, so an unclamped overflow block could render far more than
	the caller's whole budget — and every subsequent overflowing path
	added another one on top. On run 33796624872 (issue #3990) that
	emitted ~129KB per overflowing file against a 102400-byte budget and
	pushed the implement prompt past codex-cli's 1,048,576-character
	`turn/start` stdin cap, failing every attempt before the editor ran."""
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "src").mkdir()
		names = ["src/a.py", "src/b.py", "src/c.py", "src/d.py", "src/e.py"]
		for rel in names:
			(root / rel).write_text("x = 1\n" * 4000, encoding="utf-8")
		semble = root / "fake_semble.py"
		# One chunk set far larger than the whole budget, as the real
		# index returns for a broad repo-wide query.
		_make_fake_semble_script(semble, stdout="chunk line\n" * 5000)

		max_bytes = 10_000
		stderr = io.StringIO()
		with contextlib.redirect_stderr(stderr):
			context = emit_context(
				names,
				root,
				max_bytes=max_bytes,
				semble_bin=str(semble),
				semble_index=str(root / ".semble-index"),
				semble_query_text="task summary",
				semble_max_chunks=6,
			)

		# Chunk content across ALL overflow blocks must fit the budget.
		chunk_bytes = sum(
			len(line.encode("utf-8")) + 1
			for line in context.splitlines()
			if line.startswith("chunk line")
		)
		assert chunk_bytes <= max_bytes, f"chunk content {chunk_bytes} exceeds budget {max_bytes}"
		# Pre-fix this produced ~275KB for these inputs.
		assert len(context.encode("utf-8")) < 4 * max_bytes, (
			f"total context {len(context.encode('utf-8'))} bytes is not bounded by the budget"
		)
		# The first overflow block is clamped and says so; the rest have
		# no budget left and fall back to the marker.
		assert "truncated to" in context
		assert "read with read tool for the rest" in context
		assert "would overflow total budget" in context
		# Every path is still reported — no silent drops.
		for rel in names:
			assert rel in context, f"path {rel} missing from output"


def test_semble_overflow_query_skipped_once_budget_is_exhausted() -> None:
	"""With no budget left there is nothing to render, so the subprocess
	query is not worth issuing — the path gets the standard marker and no
	SEMBLE_QUERY telemetry."""
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "src").mkdir()
		(root / "src" / "small.py").write_text("x = 1\n" * 100, encoding="utf-8")
		(root / "src" / "big.py").write_text("y = 1\n" * 4000, encoding="utf-8")
		semble = root / "fake_semble.py"
		_make_fake_semble_script(semble, stdout="chunk 1\nchunk 2\n")

		stderr = io.StringIO()
		with contextlib.redirect_stderr(stderr):
			context = emit_context(
				["src/small.py", "src/big.py"],
				root,
				# Exactly the small file, nothing left over.
				max_bytes=600,
				semble_bin=str(semble),
				semble_index=str(root / ".semble-index"),
				semble_query_text="task summary",
				semble_max_chunks=6,
			)

		assert "--- FILE: src/small.py (600 bytes) ---" in context
		assert "would overflow total budget" in context
		assert "chunk-retrieved via semble" not in context
		assert "SEMBLE_QUERY target=overflow file=src/big.py" not in stderr.getvalue()


def test_semble_overflow_empty_clamp_marks_budget_exhausted() -> None:
	"""Regression (PR #3995 review): when the remaining budget is smaller
	than the first UTF-8 code point of the chunk text, the clamp yields an
	empty string. Rendering that would append a header/footer pair without
	advancing `used_bytes`, so every later overflowing path would re-run the
	Semble subprocess and stack more empty blocks. Instead: no block, a
	`budget-exhausted` fallback (never the chunk text itself), and no
	further queries for the remaining paths."""
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "src").mkdir()
		for name in ("a.py", "b.py", "c.py"):
			(root / "src" / name).write_text("x = 1\n" * 400, encoding="utf-8")
		semble = root / "fake_semble.py"
		# Multi-byte first character: 2 bytes, so a 1-byte budget clamps
		# to nothing.
		_make_fake_semble_script(semble, stdout="\u00e9 secret chunk text\n" * 50)

		stderr = io.StringIO()
		with contextlib.redirect_stderr(stderr):
			context = emit_context(
				["src/a.py", "src/b.py", "src/c.py"],
				root,
				max_bytes=1,
				semble_bin=str(semble),
				semble_index=str(root / ".semble-index"),
				semble_query_text="task summary",
				semble_max_chunks=6,
			)

		assert "chunk-retrieved via semble" not in context
		assert "secret chunk text" not in context
		for name in ("src/a.py", "src/b.py", "src/c.py"):
			assert f"--- FILE: {name} (2400 bytes; would overflow total budget" in context
		telemetry = stderr.getvalue()
		assert "SEMBLE_QUERY" not in telemetry
		# One query ran (for the first path) and reported exhaustion; the
		# other two paths never invoked the subprocess.
		assert telemetry.count("SEMBLE_FALLBACK") == 1
		assert "SEMBLE_FALLBACK target=overflow file=src/a.py reason=budget-exhausted" in telemetry
		assert "secret chunk text" not in telemetry


def test_clamp_text_to_byte_budget_prefers_whole_lines() -> None:
	clamp = targeted_file_context_module._clamp_text_to_byte_budget

	assert clamp("abc\ndef", 100) == ("abc\ndef", False)
	assert clamp("abc\ndef", 7) == ("abc\ndef", False)
	# 4 bytes fits "abc" but not "abc\ndef" (7 bytes).
	clamped, was_clamped = clamp("abc\ndef", 4)
	assert (clamped, was_clamped) == ("abc", True)
	# First line alone overshoots: fall back to a byte prefix rather than
	# rendering an empty block.
	clamped, was_clamped = clamp("abcdefgh", 3)
	assert (clamped, was_clamped) == ("abc", True)
	assert clamp("abc", 0) == ("", True)
	# Never splits a multi-byte character.
	clamped, _ = clamp("\u00e9\u00e9\u00e9", 3)
	assert clamped == "\u00e9"



_SEMBLE_CAUSE_ENV_KEYS = (
	"BASH_ENV",
	"ENV",
	"GITHUB_RUN_ATTEMPT",
	"GITHUB_RUN_ID",
	"RUNNER_TEMP",
	"RUNTIME_DIR",
	"SEMBLE_AVAILABLE",
	"SEMBLE_BIN",
	"SEMBLE_ENABLED",
	"SEMBLE_INDEX_AVAILABLE",
	"SEMBLE_INDEX_PATH",
	"SEMBLE_LOG_CONTEXT",
	"SEMBLE_BOOTSTRAP_MODE",
	"SEMBLE_BOOTSTRAP_STATE_FILE",
)


def _shell_semble_fallback_cause(case_env: dict[str, str], cwd: Path) -> str:
	shell_env = os.environ.copy()
	for key in _SEMBLE_CAUSE_ENV_KEYS:
		shell_env.pop(key, None)
	shell_env["HOME"] = str(cwd)
	# Point the default state path of semble_helpers.sh line 13 into the temp root.
	shell_env["RUNTIME_DIR"] = str(cwd)
	shell_env["PYTHONDONTWRITEBYTECODE"] = "1"
	shell_env.update(case_env)
	helpers = REPO_ROOT / "scripts" / "semble_helpers.sh"
	result = subprocess.run(
		["bash", "-c", f'source "{helpers}"; _semble_fallback_cause'],
		cwd=cwd,
		env=shell_env,
		capture_output=True,
		text=True,
		check=False,
	)
	assert result.returncode == 0, result.stderr
	return result.stdout.strip()


def test_semble_fallback_cause_token_matches_shell_helper() -> None:
	"""The Python token must equal `_semble_fallback_cause` in
	scripts/semble_helpers.sh for every env / state-file combination, so
	`semble_fallback_causes` in scripts/cost_audit.py counts both emitters
	the same way."""
	token = targeted_file_context_module._semble_fallback_cause_token
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		state_files = {
			"failed": b"state=failed\n",
			"failed_no_newline": b"state=failed",
			"failed_crlf": b"state=failed\r\n",
			"failedx": b"state=failedx\n",
			"ok_then_failed": b"state=ok\nstate=failed\n",
			"other_then_failed": b"index=/tmp/x\nstate=failed\n",
			"empty": b"",
		}
		paths: dict[str, str] = {}
		for name, content in state_files.items():
			state_path = root / f"{name}.state"
			state_path.write_bytes(content)
			paths[name] = str(state_path)
		(root / "state-dir").mkdir()
		(root / "semble_bootstrap-4242-3.state").write_bytes(b"state=failed\n")
		lazy = {"SEMBLE_ENABLED": "true", "SEMBLE_BOOTSTRAP_MODE": "lazy"}
		cases: list[tuple[dict[str, str], str]] = [
			({}, "disabled"),
			({"SEMBLE_ENABLED": ""}, "disabled"),
			({"SEMBLE_ENABLED": "TRUE"}, "disabled"),
			({"SEMBLE_ENABLED": "false", "SEMBLE_BOOTSTRAP_MODE": "lazy"}, "disabled"),
			({"SEMBLE_ENABLED": "true"}, "eager_not_ready"),
			({"SEMBLE_ENABLED": "true", "SEMBLE_BOOTSTRAP_MODE": ""}, "eager_not_ready"),
			({"SEMBLE_ENABLED": "true", "SEMBLE_BOOTSTRAP_MODE": "eager"}, "eager_not_ready"),
			({"SEMBLE_ENABLED": "true", "SEMBLE_BOOTSTRAP_MODE": " lazy"}, "eager_not_ready"),
			({"SEMBLE_ENABLED": "true", "SEMBLE_BOOTSTRAP_MODE": "bogus"}, "eager_not_ready"),
			(dict(lazy), "unknown"),
			({"SEMBLE_ENABLED": "true", "SEMBLE_BOOTSTRAP_MODE": "LAZY"}, "unknown"),
			({"SEMBLE_ENABLED": "true", "SEMBLE_BOOTSTRAP_MODE": "Lazy", "SEMBLE_BOOTSTRAP_STATE_FILE": paths["failed"]}, "prior_bootstrap_failed"),
			({**lazy, "SEMBLE_BOOTSTRAP_STATE_FILE": paths["failed"]}, "prior_bootstrap_failed"),
			({**lazy, "SEMBLE_BOOTSTRAP_STATE_FILE": paths["failed_no_newline"]}, "prior_bootstrap_failed"),
			({**lazy, "SEMBLE_BOOTSTRAP_STATE_FILE": paths["other_then_failed"]}, "prior_bootstrap_failed"),
			({**lazy, "SEMBLE_BOOTSTRAP_STATE_FILE": paths["failed_crlf"]}, "unknown"),
			({**lazy, "SEMBLE_BOOTSTRAP_STATE_FILE": paths["failedx"]}, "unknown"),
			({**lazy, "SEMBLE_BOOTSTRAP_STATE_FILE": paths["ok_then_failed"]}, "unknown"),
			({**lazy, "SEMBLE_BOOTSTRAP_STATE_FILE": paths["empty"]}, "unknown"),
			({**lazy, "SEMBLE_BOOTSTRAP_STATE_FILE": str(root / "missing.state")}, "unknown"),
			({**lazy, "SEMBLE_BOOTSTRAP_STATE_FILE": str(root / "state-dir")}, "unknown"),
			({**lazy, "SEMBLE_BOOTSTRAP_STATE_FILE": ""}, "unknown"),
			# Default state path derived from RUNTIME_DIR + GITHUB_RUN_ID + GITHUB_RUN_ATTEMPT.
			({**lazy, "RUNTIME_DIR": str(root), "GITHUB_RUN_ID": "4242", "GITHUB_RUN_ATTEMPT": "3"}, "prior_bootstrap_failed"),
			({**lazy, "RUNTIME_DIR": str(root), "GITHUB_RUN_ID": "4242", "GITHUB_RUN_ATTEMPT": "1"}, "unknown"),
		]
		seen_tokens: set[str] = set()
		for case_env, expected in cases:
			python_token = token(dict(case_env))
			assert python_token == expected, (case_env, python_token, expected)
			shell_token = _shell_semble_fallback_cause(case_env, root)
			assert shell_token == python_token, (case_env, shell_token, python_token)
			seen_tokens.add(python_token)
		assert seen_tokens == {"disabled", "eager_not_ready", "prior_bootstrap_failed", "unknown"}


def test_semble_fallback_cause_token_swallows_oserror() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		state_path = Path(tmp) / "state"
		state_path.write_bytes(b"state=failed\n")
		original_open = targeted_file_context_module.open if hasattr(targeted_file_context_module, "open") else None

		def _raise_oserror(*args: object, **kwargs: object) -> object:
			raise OSError("simulated-state-read-error")

		targeted_file_context_module.open = _raise_oserror  # type: ignore[attr-defined]
		try:
			cause = targeted_file_context_module._semble_fallback_cause_token({
				"SEMBLE_ENABLED": "true",
				"SEMBLE_BOOTSTRAP_MODE": "lazy",
				"SEMBLE_BOOTSTRAP_STATE_FILE": str(state_path),
			})
		finally:
			if original_open is None:
				del targeted_file_context_module.open  # type: ignore[attr-defined]
			else:
				targeted_file_context_module.open = original_open  # type: ignore[attr-defined]
		assert cause == "unknown"


def _run_overflow_with_semble_env(root: Path, semble_env: dict[str, str], **emit_kwargs: object) -> str:
	saved = {key: os.environ.get(key) for key in ("SEMBLE_ENABLED", "SEMBLE_BOOTSTRAP_MODE", "SEMBLE_BOOTSTRAP_STATE_FILE")}
	stderr = io.StringIO()
	try:
		for key in saved:
			os.environ.pop(key, None)
		os.environ.update(semble_env)
		with contextlib.redirect_stderr(stderr):
			context = emit_context(
				["src/big.py"],
				root,
				max_bytes=100,
				semble_query_text="q",
				**emit_kwargs,  # type: ignore[arg-type]
			)
	finally:
		for key, value in saved.items():
			if value is None:
				os.environ.pop(key, None)
			else:
				os.environ[key] = value
	assert "would overflow total budget" in context
	return stderr.getvalue()


def test_overflow_binary_unavailable_fallback_logs_cause() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "src").mkdir()
		(root / "src" / "big.py").write_text("x = 1\n" * 2000, encoding="utf-8")
		state_path = root / "bootstrap.state"
		state_path.write_text("state=failed\n", encoding="utf-8")
		original_which = targeted_file_context_module.shutil.which
		targeted_file_context_module.shutil.which = lambda *args, **kwargs: None
		try:
			telemetry = _run_overflow_with_semble_env(
				root,
				{},
				semble_bin=None,
				semble_index=str(root / ".semble-index"),
			)
			assert (
				"SEMBLE_FALLBACK target=overflow file=src/big.py reason=binary-unavailable cause=disabled ms="
				in telemetry
			), telemetry
			telemetry = _run_overflow_with_semble_env(
				root,
				{
					"SEMBLE_ENABLED": "true",
					"SEMBLE_BOOTSTRAP_MODE": "lazy",
					"SEMBLE_BOOTSTRAP_STATE_FILE": str(state_path),
				},
				semble_bin=None,
				semble_index=str(root / ".semble-index"),
			)
			assert (
				"SEMBLE_FALLBACK target=overflow file=src/big.py reason=binary-unavailable cause=prior_bootstrap_failed ms="
				in telemetry
			), telemetry
			assert "state=failed" not in telemetry
		finally:
			targeted_file_context_module.shutil.which = original_which


def test_overflow_non_binary_fallback_has_no_cause() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / "src").mkdir()
		(root / "src" / "big.py").write_text("x = 1\n" * 2000, encoding="utf-8")
		semble = root / "fake_semble.py"
		_make_fake_semble_script(semble, stdout="chunk 1\n")
		# index-unavailable: a resolvable binary but no index.
		telemetry = _run_overflow_with_semble_env(
			root,
			{},
			semble_bin=str(semble),
			semble_index=None,
		)
		assert "SEMBLE_FALLBACK target=overflow file=src/big.py reason=index-unavailable" in telemetry, telemetry
		assert "cause=" not in telemetry, telemetry
		# Missing explicit binary path: OSError text reason, not binary-unavailable.
		telemetry = _run_overflow_with_semble_env(
			root,
			{},
			semble_bin=str(root / "missing_semble"),
			semble_index=str(root / ".semble-index"),
		)
		assert "SEMBLE_FALLBACK target=overflow file=src/big.py" in telemetry, telemetry
		assert "reason=binary-unavailable" not in telemetry, telemetry
		assert "cause=" not in telemetry, telemetry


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
	# CI workflows run this script directly via an explicit file list.
	# Delegate the companion Semble helper suite here so its contract
	# tests are enforced without workflow-YAML edits.
	companion = subprocess.run(
		[sys.executable, str(REPO_ROOT / "tests" / "test_semble_helpers.py")],
		cwd=REPO_ROOT,
		check=False,
	)
	if companion.returncode == 0:
		print("  PASS  delegated tests/test_semble_helpers.py")
		passed += 1
	else:
		print(f"  FAIL  delegated tests/test_semble_helpers.py: exit {companion.returncode}")
		failed += 1
	static_context_guard = subprocess.run(
		[sys.executable, str(REPO_ROOT / "tests" / "test_static_context_symlink_guard.py")],
		cwd=REPO_ROOT,
		check=False,
	)
	if static_context_guard.returncode == 0:
		print("  PASS  delegated tests/test_static_context_symlink_guard.py")
		passed += 1
	else:
		print(f"  FAIL  delegated tests/test_static_context_symlink_guard.py: exit {static_context_guard.returncode}")
		failed += 1
	print(f"\n{passed} passed, {failed} failed, {passed + failed} total")
	return 1 if failed > 0 else 0


if __name__ == "__main__":
	raise SystemExit(main())
