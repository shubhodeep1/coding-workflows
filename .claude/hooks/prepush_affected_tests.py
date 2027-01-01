#!/usr/bin/env python3
"""Pre-push affected-test gate (issue #7137, plan phase P1).

Finds the tests and registries a change affects, runs them, classifies
failures against the merge-base, and records the result. One stdlib-only file
serves the interactive session and, from plan phases P3-P5 on, every AI push
path (through scripts/prepush_test_gate_run.sh, which runs this module inside
a credential-free container from the trusted support checkout).

Subcommands
-----------
``select``          print the affected tests, companion files, registry checks
                    and static checks as JSON.
``run``             select, run every unit (sharded, time-boxed), re-run the
                    failures on ``--baseline-tree`` and write the result JSON
                    plus a Markdown summary. ``--tests-only FILE`` replaces the
                    selection with an explicit list of test files, one
                    ``path[::name]`` per line (``select_tests`` is not called;
                    the heal reproduction runner, issue #8461).
                    ``--tests-file`` adds explicit ``path[::name]`` targets to
                    the selection (a plan's done-check, issue #8427 P3) and
                    ``--expect-baseline-fail-file`` re-runs its targets on the
                    baseline tree; any of the three adds an ``acceptance`` map
                    to the result. Without them the result is unchanged.
                    ``--round-diff-file`` (the current round's diff, issue
                    #11935) orders the selected tests by relevance to the
                    round; the selected set never changes.
``assertion-diff``  list assertion lines removed from pre-existing test files.
``stamp``           interactive: run the gate on the committed HEAD against
                    its merge-base with origin and write a pass/fail stamp
                    under ``${TMPDIR:-/tmp}/claude-prepush-gate/``. The hook
                    also finds a stamp written inside the Claude Code Bash
                    sandbox (``/tmp/claude-<uid>``), see
                    ``stamp_candidate_paths``.
``hook``            PreToolUse hook: ask for confirmation when a Bash command
                    pushes and no stamp exists for HEAD. A stamp that records
                    failures does not hold the push: the hook passes the
                    failures to the session as context and shows them to the
                    user, in every permission mode. In Auto mode
                    (``permission_mode`` ``auto``) a push whose only problems are
                    a missing stamp or a pushed branch that does not exist yet
                    (made earlier in the same command) is denied instead, with a
                    reason that tells the session to commit, run ``stamp`` and
                    push again as its own command, so no human has to answer a
                    prompt. It never runs tests or repository
                    code, and fails open with a warning.

Environment (each has a default here, §8): ``PREPUSH_TEST_GATE_TIMEOUT_MINUTES``
(15), ``PREPUSH_TEST_GATE_SHARDS`` (4), ``PREPUSH_TEST_GATE_LARGE_FILE_TESTS``
(50), ``CLAUDE_PREPUSH_TEST_GATE`` (unset = on, ``off`` disables the hook),
``PREPUSH_TEST_GATE_WALL_END_EPOCH`` (unset = the hard end is derived from the
budget; the container wrapper sets its wall's epoch second, issue #11635),
``PREPUSH_HEAD_RERUN_ENABLED`` (``true``; ``false|0|no|off`` turns off the
one re-run on the change's tree of units blamed on the change, issue #12801).
The module makes no GitHub API call and never writes into the repository or
its ``.git``. Log prefix: ``PREPUSH_TEST_GATE``.
"""

from __future__ import annotations

import argparse
import ast
import concurrent.futures
import datetime
import difflib
import hashlib
import importlib.util
import json
import keyword
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath

LOG_PREFIX = "PREPUSH_TEST_GATE"
RESULT_SCHEMA = "prepush_test_gate.v1"
STOP_STEMS = frozenset({
	"index", "main", "utils", "util", "common", "config", "setup", "__init__", "conftest", "test", "tests",
})
MIN_STEM_LENGTH = 4
TAIL_BYTES = 4096
MAX_SCAN_BYTES = 16 * 1024 * 1024
MAX_HOOK_FAILURES_LISTED = 10
# Upper bound on a stamp file the hook reads (issue #10630). A real stamp is far
# smaller (each failure tail is cut to TAIL_BYTES); a larger file is skipped.
MAX_STAMP_BYTES = 16 * 1024 * 1024
# Upper bound on a `--diff-file` the module reads (issue #11785). A larger file
# is skipped with a warning and selection runs without changed function names.
MAX_DIFF_FILE_BYTES = 4 * 1024 * 1024
# Words a hunk header or a def-like diff line can yield that are language
# keywords, not function names (issue #11935): `import` matches every file.
# Used only to rank selected tests by `--round-diff-file`; rule 6's needles
# (and so the selection) do not use it.
RANK_STOP_WORDS = frozenset(keyword.kwlist) | frozenset(getattr(keyword, "softkwlist", ())) | frozenset((
	"function", "import", "export", "return", "const", "async", "await", "class", "extends", "static",
	"typeof", "switch", "default", "break", "continue", "while", "then", "done", "elif", "else", "esac",
	"local", "readonly", "declare", "source", "echo", "self", "this", "super", "true", "false", "null",
	"None", "True", "False",
))
# Suffixes of data and doc files whose round hunks give no function names
# (issue #11935): a YAML key or a prose word in a hunk header (`jobs`, `When`)
# is not a changed function. Used only by rank_selection.
RANK_NON_CODE_SUFFIXES = frozenset((
	".md", ".markdown", ".rst", ".txt", ".yml", ".yaml", ".json", ".toml", ".ini", ".cfg", ".csv", ".lock",
))
# Labels of the ranks `--round-diff-file` gives selected tests (issue #11935).
RANK_LABELS = {
	0: "changed in this round",
	1: "names a function changed in this round",
	2: "other selected tests",
}
# Direct tests of a change (issue #12368). Without `--round-diff-file` the
# gate used to run the selection in path order, so under the time budget the
# direct test of a committed change could time out behind unrelated tests.
# Unranked runs now start with group 0 (named done-check targets), then
# group 1 (a changed test file, or the test named after a changed file), then
# the rest. A timed-out unit of group 0 or 1 is also reported as
# `timeout_direct`, next to its plain `timeout` entry.
DIRECT_TEST_FIRST_REASONS = frozenset({"explicit", "tests_file"})
DIRECT_TEST_MATCH_REASONS = frozenset({"changed_test", "naming"})
DEFAULT_TIMEOUT_MINUTES = 15
DEFAULT_SHARDS = 4
DEFAULT_LARGE_FILE_TESTS = 50
BASELINE_MIN_SECS = 90
# Hard end (issue #11635): every deadline is capped so result.json is written
# before the container wrapper's `timeout` fires. The wrapper
# (scripts/prepush_test_gate_run.sh, which consumers do not receive) sets its
# wall to `timeout_minutes * 60 + 240` (issue #11785) and passes the wall's
# epoch second in WALL_END_ENV. WRAPPER_GRACE_SECS is the budget-derived grace
# for runs without it; the wrapper's wall adds 120 s of start-up headroom on
# top (the 90 s baseline floor plus container start-up), so the derived end
# stays inside the wrapper's wall.
WALL_END_ENV = "PREPUSH_TEST_GATE_WALL_END_EPOCH"
WRAPPER_GRACE_SECS = 120
# Kept back from the wall to finish classification, assertion_diff, the JSON
# and summary writes, interpreter exit and the `docker run --rm` teardown.
RESULT_WRITE_MARGIN_SECS = 30
# Bound on draining a killed unit's output: a descendant that left the
# process group (setsid) can hold the pipe open forever.
KILL_DRAIN_SECS = 5
_WALL_END_RE = re.compile(r"^[0-9]{1,12}$")
SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", ".tox", ".mypy_cache", ".pytest_cache"})
CI_WORKFLOW = ".github/workflows/ci.yml"
# Inverse of scripts/workflow_failure_heal.py HEAL_SCOPE_GUARD_TEST_SUBJECTS for
# ci.yml. Copied, not imported: consumers receive .claude/ but not scripts/.
# tests/test_prepush_affected_tests.py pins the copy against the original.
CI_GUARD_TESTS = (
	"tests/test_ci_job_split_contract.py",
	"tests/test_ci_inventory_parity_order_contract.py",
	"tests/test_ci_shared_shell_block_guard.py",
	"tests/test_ci_poll_test_sharding.py",
)
WIRING_GUARD = "tests/test_ci_wires_every_test_file.py"
INVENTORY_GUARD = "tests/inventory_parity.py"
LIVE_PARITY_GUARD = "tests/test_claude_template_live_parity.py"
SIZE_GUARD = "tests/test_workflow_file_size_limit.py"
AGENTS_ASSEMBLER = "scripts/assemble_agents.py"
STAMP_DIR_NAME = "claude-prepush-gate"
STAMP_COMMAND = "python3 .claude/hooks/prepush_affected_tests.py stamp"
PASSING_STAMP_STATUSES = frozenset({"pass", "unverified", "skipped"})
# Claude Code's `permission_mode` hook field for Auto mode (hooks reference,
# "Common input fields"). Any other or missing value keeps the ask.
AUTO_PERMISSION_MODE = "auto"
FINDING_MISSING_STAMP = "missing_stamp"
FINDING_NEEDS_HUMAN = "needs_human"
# The pushed branch does not resolve yet, usually because the same command
# creates it (`git checkout -b X && ... && git push -u origin X`). Splitting
# the command clears it, so Auto mode denies it like a missing stamp.
FINDING_UNRESOLVED_REF = "unresolved_ref"
# Findings the session can clear itself, so Auto mode denies rather than asks.
SESSION_FIXABLE_FINDINGS = frozenset({FINDING_MISSING_STAMP, FINDING_UNRESOLVED_REF})
# A stamp that records failures this change caused. It never holds the push:
# the session already saw the failures when it ran the stamp, and CI runs the
# full suite, so the hook passes them back as context instead of prompting.
FINDING_STAMP_FAILURES = "stamp_failures"
# hook_decision value: no permission decision, the reason goes to the session
# as additionalContext and to the user as a systemMessage.
DECISION_CONTEXT_ONLY = "context"
# The off switch is read from the hook's own environment, so a session command
# cannot use it; the Auto-mode deny reason leaves it out.
GATE_OFF_HINT = "Set CLAUDE_PREPUSH_TEST_GATE=off to disable this check."
GIT_SAFE = ("-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null")
# Static checks run on whole changed files. The baseline comparison runs the
# same arguments with JSON output on both trees and counts only the findings
# the change added, so a file that already had lint errors does not fail.
RUFF_CHECK_ARGS = ("check", "--select", "E,F", "--ignore", "E501")
SHELLCHECK_ARGS = ("--severity=error",)
MAX_NEW_STATIC_FINDINGS_LISTED = 20
# `run --tests-only` limits. The list may be built from untrusted CI log text,
# so every line is validated and the file size and entry count are capped.
# The entry cap counts rejected lines too, which bounds result.json.
MAX_TESTS_FILE_BYTES = 256 * 1024
MAX_TESTS_FILE_ENTRIES = 500
MAX_TESTS_FILE_LINE = 1024
_TESTS_FILE_NAME_RE = re.compile(r"[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*(?:\[[^\s\[\]]*\])?")
_TESTS_FILE_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_TESTS_FILE_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
# Lint messages that cite another line (ruff F811 "from line 12", F402) are
# normalised so a finding that only moved still matches the baseline.
_STATIC_MESSAGE_LINE_RE = re.compile(r"\bline \d+\b")
# Dropped from a failing-stamp reason when another finding holds the push.
STAMP_FAILURES_NOT_HELD = " The push was not held for this."
# Explicit done-check targets (issue #8427, P3). Same path and name rules as
# scripts/acceptance_check.py TEST_PATH_RE / TEST_NAME_RE; copied, not
# imported, because this module ships to consumers on its own.
MAX_EXPLICIT_TARGETS = 50
_TARGET_PATH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,300}$")
_TARGET_NAME_RE = re.compile(r"^[A-Za-z0-9_.\[\]:/-]{1,200}$")

_TEST_JS_RE = re.compile(r".+\.(?:test|spec)\.(?:js|jsx|ts|tsx|mjs|cjs)$")
_ASSERTION_RE = re.compile(r"\bassert\b|self\.assert\w*\(|\bexpect\(|pytest\.raises|\bxfail\b|\bskip\b")
_SKIP_ADDED_RE = re.compile(r"pytest\.mark\.(?:skip|xfail)|unittest\.skip|\bxit\(|\b(?:it|test|describe)\.skip\(|\.skip\(")
_HUNK_FUNC_RE = re.compile(r"^@@[^@]*@@\s*(?:async\s+)?(?:def|function|class)?\s*([A-Za-z_][\w]*)")
_DEF_LINE_RE = re.compile(r"^[+-](?![+-])\s*(?:async\s+)?def\s+([A-Za-z_]\w*)|^[+-](?![+-])\s*function\s+([A-Za-z_]\w*)|^[+-](?![+-])\s*([A-Za-z_]\w*)\s*\(\)\s*\{?\s*$")
_FAILED_RE = re.compile(r"\bFAILED\s+(\S+::\S+)")
_FAIL_RUNNER_RE = re.compile(r"^\s*FAIL\s{2,}([A-Za-z_]\w*)")
_UNITTEST_RE = re.compile(r"^(?:FAIL|ERROR):\s+([A-Za-z_]\w*)\s+\(")
# The same unittest header with its `(module.Class)` qualifier, used only by the
# baseline name comparison (issue #10249): failing_names() keeps the method
# alone, so two classes failing a method of the same name would compare equal.
_UNITTEST_QUALIFIED_RE = re.compile(r"^(?:FAIL|ERROR):\s+([A-Za-z_]\w*)\s+\(([^()\s]+)\)")
# pytest summary line for a setup/teardown error: `ERROR path::node - ...`.
_ERROR_NODE_RE = re.compile(r"^ERROR\s+(\S+::\S+)")
_EVENT_PREFIX = "TEST_CASE_EVENT:"
# `from <module> import` / `import <module>` at line start, the same shapes the
# rule-3 helper import check matches (issue #10249: test modules as helpers).
_TEST_MODULE_IMPORT_RE = re.compile(r"^\s*(?:from\s+([A-Za-z_]\w*)\s+import\b|import\s+([A-Za-z_]\w*)\b)", re.MULTILINE)
# Name-level baseline comparison (issue #10249). The parsers keep at most 50
# names, so 50 means "maybe more" and the names are not trusted as complete.
MAX_PARSED_NAMES = 50
# Inventory parity prints `FAIL: <message>` lines; at this many the output is
# not compared line by line (unverified), issue #12199.
MAX_FAIL_LINES = 200
_FAIL_LINE_NUMBER_RE = re.compile(r"^(FAIL: [^\s:]+):\d+:")
# A `node_modules/` path segment in a `FAIL:` line: scripts/prepush_test_gate_run.sh
# bind-mounts node_modules into the `.git`-less /baseline (and /source), so the
# guard's directory walk reports those packages; they are never tracked here.
_FAIL_LINE_NODE_MODULES_RE = re.compile(r"(?:^|[\s/`'\"])node_modules/")
# pytest exit codes that mean results are missing: 2 interrupted (for example
# a collection error), 3 internal error, 4 usage error, 5 nothing collected.
PYTEST_INCOMPLETE_RCS = (2, 3, 4, 5)
_PYTEST_COLLECTION_ERROR_MARKERS = ("ERROR collecting", "errors during collection", "error during collection")
_PYTEST_TOTALS_RE = re.compile(r"\bin \d+(?:\.\d+)?s\b")
_PYTEST_FAILED_COUNT_RE = re.compile(r"\b(\d+) failed\b")
_PYTEST_ERROR_COUNT_RE = re.compile(r"\b(\d+) errors?\b")
_UNITTEST_TOTALS_RE = re.compile(r"^FAILED \(([^)]*)\)")
_FIRST_FAILURE_E_RE = re.compile(r"^E\s+(.+)")
_FIRST_FAILURE_SUMMARY_RE = re.compile(r"^(?:FAILED|ERROR)\s+\S+ - (.+)")
_FIRST_FAILURE_EXCEPTION_RE = re.compile(r"^\s*(?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*(?:Error|Exception):")
_TIMESTAMP_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\S+\s+")
_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")


def log(**fields: object) -> None:
	parts = " ".join(f"{key}={str(value).replace(' ', '_')}" for key, value in fields.items())
	print(f"{LOG_PREFIX} {parts}", file=sys.stderr)


def _int_env(name: str, default: int, low: int, high: int) -> int:
	raw = os.environ.get(name, "").strip()
	if not raw:
		return default
	try:
		value = int(raw)
	except ValueError:
		value = low - 1
	if value < low or value > high:
		log(phase="config", outcome="config_invalid", name=name, fallback=default)
		return default
	return value


def gate_disabled() -> bool:
	return os.environ.get("CLAUDE_PREPUSH_TEST_GATE", "").strip().lower() == "off"


def head_rerun_enabled() -> bool:
	"""Whether units blamed on the change get one re-run on its tree (issue #12801).

	Default on: only `false`, `0`, `no` or `off` (any case) turns it off.
	"""
	return os.environ.get("PREPUSH_HEAD_RERUN_ENABLED", "").strip().lower() not in ("false", "0", "no", "off")


class HardEndReached(Exception):
	"""The run's hard end passed (issue #12219); `stage` names where it was seen.

	`stage` is a fixed token: git, selection, plan_units or assertion_diff.
	"""

	def __init__(self, stage: str):
		super().__init__(stage)
		self.stage = stage


# Monotonic hard end for `run` (issue #12219, carried over from #11821): only
# main() sets it, for the `run` command, and resets it afterwards. While it is
# None (hook, stamp, select, assertion-diff, direct callers) _git runs with no
# timeout and _check_hard_end does nothing, exactly as before.
_GIT_HARD_END: float | None = None


def _check_hard_end(stage: str) -> None:
	if _GIT_HARD_END is not None and time.monotonic() >= _GIT_HARD_END:
		raise HardEndReached(stage)


def _hard_end_result(stage: str, elapsed: float) -> dict:
	"""Minimal unverified result for a run that reached its hard end early.

	Same keys as cmd_stamp's no_merge_base result, plus `not_run` and `timeout_direct`.
	"""
	return {"schema": RESULT_SCHEMA, "status": "unverified", "ran": [], "failures": [], "inherited": [],
		"unverified": [{"item": stage, "reason": "hard_end_reached"}], "changed_assertions": [], "selected": 0,
		"elapsed_secs": round(elapsed, 2), "not_run": 0, "timeout_direct": []}


def _git(repo: Path, *args: str, check: bool = False, text: bool = True) -> subprocess.CompletedProcess:
	if _GIT_HARD_END is None:
		return subprocess.run(["git", *GIT_SAFE, *args], cwd=repo, capture_output=True, text=text, check=check)
	# Bounded by the time left to the hard end (issue #12219): one slow git
	# call must not carry the gate past the wrapper's wall without a result.
	# TimeoutExpired is not an OSError, so list_repo_files' fallback does not
	# swallow it; on POSIX subprocess.run kills git and only waits for it.
	remaining = _GIT_HARD_END - time.monotonic()
	if remaining <= 0:
		raise HardEndReached("git")
	try:
		return subprocess.run(["git", *GIT_SAFE, *args], cwd=repo, capture_output=True, text=text, check=check, timeout=remaining)
	except subprocess.TimeoutExpired as exc:
		raise HardEndReached("git") from exc


# ---------------------------------------------------------------------------
# Repository index and change parsing
# ---------------------------------------------------------------------------

def list_repo_files(repo: Path) -> list[str]:
	proc = None
	try:
		proc = _git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
	except OSError:
		proc = None
	if proc is not None and proc.returncode == 0:
		return sorted({p for p in proc.stdout.split("\0") if p and (repo / p).is_file()})
	files: list[str] = []
	for dirpath, dirnames, filenames in os.walk(repo):
		dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
		for filename in filenames:
			full = Path(dirpath) / filename
			if full.is_file() and not full.is_symlink():
				files.append(full.relative_to(repo).as_posix())
	return sorted(files)


def is_test_file(path: str) -> bool:
	p = PurePosixPath(path)
	if "node_modules" in p.parts:
		return False
	name = p.name
	if "__tests__" in p.parts[:-1]:
		return True
	if name.startswith("test_") and name.endswith(".py"):
		return True
	if name.endswith("_test.py"):
		return True
	if p.parts and p.parts[0] == "tests" and name.startswith("test_") and name.endswith(".sh"):
		return True
	return bool(_TEST_JS_RE.fullmatch(name))


def parse_changes(lines: list[str]) -> dict[str, str]:
	"""Parse ``git diff --name-status`` style lines or plain paths into {path: status}."""
	changes: dict[str, str] = {}
	for raw in lines:
		line = raw.rstrip("\n").rstrip("\r")
		if not line.strip():
			continue
		parts = line.split("\t")
		if len(parts) >= 2 and re.fullmatch(r"[ACDMRTU]\d*", parts[0]):
			status = parts[0][0]
			if status in ("R", "C") and len(parts) >= 3:
				if status == "R":
					changes.setdefault(parts[1], "D")
				changes[parts[2]] = "R" if status == "R" else "A"
				continue
			changes[parts[1]] = status
			continue
		changes[line.strip()] = ""
	return changes


def _resolve_statuses(repo: Path, changes: dict[str, str], planned: bool) -> dict[str, str]:
	resolved: dict[str, str] = {}
	for path, status in changes.items():
		if status:
			resolved[path] = status
		elif not (repo / path).exists():
			resolved[path] = "A" if planned else "D"
		else:
			resolved[path] = "M"
	return resolved


def changes_from_base(repo: Path, base: str, include_untracked: bool = True) -> tuple[dict[str, str], str]:
	diff = _git(repo, "diff", "--name-status", "-M", f"{base}...HEAD")
	if diff.returncode != 0:
		raise RuntimeError("git diff against base failed")
	changes = parse_changes(diff.stdout.splitlines())
	if include_untracked:
		others = _git(repo, "ls-files", "--others", "--exclude-standard", "-z")
		for path in others.stdout.split("\0"):
			if path:
				changes[path] = "A"
	hunks = _git(repo, "diff", "-U0", f"{base}...HEAD")
	return changes, hunks.stdout if hunks.returncode == 0 else ""


def changed_function_names(diff_text: str) -> set[str]:
	names: set[str] = set()
	for line in diff_text.splitlines():
		if line.startswith("@@"):
			match = _HUNK_FUNC_RE.match(line)
			if match and len(match.group(1)) >= MIN_STEM_LENGTH:
				names.add(match.group(1))
			continue
		match = _DEF_LINE_RE.match(line)
		if match:
			name = next(group for group in match.groups() if group)
			if len(name) >= MIN_STEM_LENGTH:
				names.add(name)
	return names


# ---------------------------------------------------------------------------
# Selection (rules 1-6)
# ---------------------------------------------------------------------------

def _read_text(path: Path) -> str:
	try:
		if path.stat().st_size > MAX_SCAN_BYTES:
			return ""
		return path.read_text(encoding="utf-8", errors="ignore")
	except OSError:
		return ""


def _naming_names(path: str) -> set[str]:
	stem = PurePosixPath(path).stem
	return {stem, stem.replace("-", "_")}


def _naming_matches(path: str, test_file: str) -> bool:
	p = PurePosixPath(path)
	t = PurePosixPath(test_file)
	parent = p.parent.as_posix()
	dirs = {parent, "tests", (p.parent / "tests").as_posix(), (p.parent / "__tests__").as_posix()}
	if t.parent.as_posix() not in dirs:
		return False
	for name in _naming_names(path):
		escaped = re.escape(name)
		if re.fullmatch(rf"test_{escaped}\.[^.]+|{escaped}_test\.[^.]+|{escaped}\.(?:test|spec)\.[^.]+", t.name):
			return True
	return False


def _reference_patterns(path: str) -> list[tuple[str, re.Pattern]]:
	p = PurePosixPath(path)
	patterns = [("path_text", re.compile(re.escape(path)))]
	if p.name and p.name != path:
		patterns.append(("basename_text", re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(p.name)}(?![A-Za-z0-9_])")))
	stem = p.stem
	if len(stem) >= MIN_STEM_LENGTH and stem.lower() not in STOP_STEMS and stem != p.name:
		patterns.append(("stem_text", re.compile(rf"(?<![A-Za-z0-9_]){re.escape(stem)}(?![A-Za-z0-9_])")))
	return patterns


def _python_test_functions(path: Path) -> list[tuple[str, str]]:
	"""(qualified name, source) for each test function, or [] when unparsable."""
	text = _read_text(path)
	try:
		tree = ast.parse(text)
	except (SyntaxError, ValueError):
		return []
	# Slice the source by line numbers once; ast.get_source_segment re-splits
	# the whole file per call, which is quadratic on large test modules.
	lines = text.splitlines()

	def source(node: ast.AST) -> str:
		start = getattr(node, "lineno", 1) - 1
		end = getattr(node, "end_lineno", None) or start + 1
		return "\n".join(lines[start:end])

	found: list[tuple[str, str]] = []
	for node in tree.body:
		if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
			found.append((node.name, source(node)))
		elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
			for item in node.body:
				if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test"):
					found.append((f"{node.name}::{item.name}", source(item)))
	return found


def _word_union_re(names: set[str] | list[str]) -> re.Pattern[str] | None:
	"""One whole-word regex for every name (rule 6's word boundaries), or None."""
	words = sorted({n for n in names if n})
	if not words:
		return None
	return re.compile(r"(?<![A-Za-z0-9_])(?:" + "|".join(re.escape(n) for n in words) + r")(?![A-Za-z0-9_])")


def _python_change_units(text: str) -> dict | None:
	"""Parsed model of a test module for the changed-large-file rule (issue #12238).

	None when the text does not parse. Otherwise:
	``tests``: [(qualified name, source)] in file order, named like
	_python_test_functions, the source starting at the first decorator line;
	``helpers``: name -> source (decorators included) of top-level functions
	not named ``test*`` and top-level classes not named ``Test*``;
	``helper_decorators``: name -> decorator text of those helpers;
	``class_frames``: Test class -> its header (decorators, bases, keywords)
	plus every member that is not a ``test*`` method;
	``classes``: [Test class names] in file order (duplicates kept);
	``module_level``: ast.dump of every other top-level statement, in order;
	``aliases``: helper name -> string ``name=`` keywords of its decorator
	calls (``@pytest.fixture(name="client")``), the names tests request it by;
	``unsupported``: helper classes that define ``test*`` methods (a
	``unittest.TestCase`` subclass not named ``Test*``) and Test classes with
	a nested class; their tests are not modelled one by one;
	``class_bases``: every plain name used as a base by a top-level class.
	pytest collects a base Test class's methods again under each subclass,
	so a subset cannot list those inherited nodes (issue #12238);
	``class_parents``: top-level class name -> the plain names it lists as
	bases, so a changed subclass of an in-file test class is found.
	The text is parsed only, never imported or run.
	"""
	try:
		tree = ast.parse(text)
	except (SyntaxError, ValueError, RecursionError, MemoryError):
		return None
	lines = text.splitlines()

	def source(node: ast.AST) -> str:
		start = getattr(node, "lineno", 1)
		for decorator in getattr(node, "decorator_list", None) or []:
			start = min(start, getattr(decorator, "lineno", start))
		end = getattr(node, "end_lineno", None) or start
		return "\n".join(lines[start - 1:end])

	def decorators(node: ast.AST) -> str:
		return "\n".join(ast.unparse(d) for d in getattr(node, "decorator_list", None) or [])

	tests: list[tuple[str, str]] = []
	helpers: dict[str, str] = {}
	helper_decorators: dict[str, str] = {}
	class_frames: dict[str, str] = {}
	classes: list[str] = []
	module_level: list[str] = []
	aliases: dict[str, set[str]] = {}
	unsupported: set[str] = set()
	class_bases: set[str] = set()
	class_parents: dict[str, set[str]] = {}
	functions = (ast.FunctionDef, ast.AsyncFunctionDef)
	for node in tree.body:
		if isinstance(node, ast.ClassDef):
			parents = {base.id for base in node.bases if isinstance(base, ast.Name)}
			class_bases |= parents
			class_parents.setdefault(node.name, set()).update(parents)
		if isinstance(node, functions) and node.name.startswith("test"):
			tests.append((node.name, source(node)))
		elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
			classes.append(node.name)
			header = [ast.unparse(part) for part in (*node.decorator_list, *node.bases, *node.keywords)]
			members: list[str] = []
			for item in node.body:
				if isinstance(item, functions) and item.name.startswith("test"):
					tests.append((f"{node.name}::{item.name}", source(item)))
				else:
					if isinstance(item, ast.ClassDef):
						unsupported.add(node.name)
					members.append(source(item))
			# A repeated class name keeps both frames, so neither copy is lost.
			frame = "\n".join(header) + "\n--\n" + "\n".join(members)
			class_frames[node.name] = class_frames[node.name] + "\n==\n" + frame if node.name in class_frames else frame
		elif isinstance(node, (*functions, ast.ClassDef)):
			# A redefined helper keeps both sources: an edit to either counts.
			helpers[node.name] = helpers[node.name] + "\n==\n" + source(node) if node.name in helpers else source(node)
			helper_decorators[node.name] = helper_decorators.get(node.name, "") + "\n" + decorators(node)
			for decorator in getattr(node, "decorator_list", None) or []:
				for decorator_keyword in getattr(decorator, "keywords", None) or []:
					if decorator_keyword.arg == "name" and isinstance(decorator_keyword.value, ast.Constant) and isinstance(decorator_keyword.value.value, str):
						aliases.setdefault(node.name, set()).add(decorator_keyword.value.value)
			if isinstance(node, ast.ClassDef) and any(isinstance(item, functions) and item.name.startswith("test") for item in node.body):
				unsupported.add(node.name)
		else:
			module_level.append(ast.dump(node))
	return {
		"tests": tests,
		"helpers": helpers,
		"helper_decorators": helper_decorators,
		"class_frames": class_frames,
		"classes": classes,
		"module_level": module_level,
		"aliases": aliases,
		"unsupported": unsupported,
		"class_bases": class_bases,
		"class_parents": class_parents,
	}


def _changed_large_test_functions(head_text: str, base_text: str | None, needles: set[str]) -> tuple[list[str] | None, str, list[str]]:
	"""(kept test names, reason, added names) for a large test file the change edits (issue #12238).

	A None list means "run the whole file" (today's behaviour). Kept: tests
	added or edited against the merge-base copy, tests that name a changed
	helper or its fixture ``name=`` alias (followed through other helpers to a
	fixed point), every test of a Test class whose frame changed or that
	names such a class, and tests that name a needle (rule 6).
	Module-level edits, an autouse fixture edit, a changed test class that is
	not modelled, a kept or changed Test class another class inherits from,
	a changed Test class that inherits from an in-file Test class or a class
	with test methods, an unmodelled class naming a needle (``unsupported_class``), duplicate
	test names, an unreadable or unparsable copy and an empty union keep the
	whole file. ``added``
	lists the kept names absent from the merge-base copy: the baseline re-run
	must not name them (they do not exist there).
	"""
	if base_text is None:
		return None, "base_unreadable", []
	head = _python_change_units(head_text)
	base = _python_change_units(base_text)
	if head is None or base is None:
		return None, "base_unparsable", []
	for model in (head, base):
		names = [name for name, _src in model["tests"]]
		if len(names) != len(set(names)) or len(model["classes"]) != len(set(model["classes"])):
			return None, "duplicate_names", []
	if head["module_level"] != base["module_level"]:
		return None, "module_level", []
	base_tests = dict(base["tests"])
	keep: set[str] = {name for name, src in head["tests"] if base_tests.get(name) != src}
	head_helpers, base_helpers = head["helpers"], base["helpers"]
	changed_helpers = {
		name for name in set(head_helpers) | set(base_helpers)
		if head_helpers.get(name) != base_helpers.get(name)
	}
	def helper_words(changed: set[str]) -> set[str]:
		# A fixture declared with `name="client"` is requested as `client`.
		return changed | {alias for name in changed for model in (head, base) for alias in model["aliases"].get(name, ())}

	# Fixed point: a helper that names a changed helper is changed too.
	# Bounded: each pass adds at least one of the finitely many helpers.
	while True:
		helper_re = _word_union_re(helper_words(changed_helpers))
		if helper_re is None:
			break
		grown = {name for name, src in head_helpers.items() if name not in changed_helpers and helper_re.search(src)}
		if not grown:
			break
		changed_helpers |= grown
	for name in changed_helpers:
		if "autouse" in head["helper_decorators"].get(name, "") or "autouse" in base["helper_decorators"].get(name, ""):
			return None, "autouse_fixture", []
	helper_re = _word_union_re(helper_words(changed_helpers))
	changed_classes = {
		name for name, frame in head["class_frames"].items()
		if base["class_frames"].get(name) != frame or (helper_re is not None and helper_re.search(frame))
	}
	# A Test class whose frame names a changed Test class (as a base, for
	# example) inherits the change; bounded like the helper fixed point.
	while changed_classes:
		class_re = _word_union_re(changed_classes)
		grown = {name for name, frame in head["class_frames"].items() if name not in changed_classes and class_re.search(frame)}
		if not grown:
			break
		changed_classes |= grown
	# A changed helper class with test methods, or a changed Test class with a
	# nested class, has tests this model does not list: run the whole file.
	if (changed_helpers | changed_classes) & (head["unsupported"] | base["unsupported"]):
		return None, "unsupported_class", []
	needle_re = _word_union_re(needles)
	for name, src in head["tests"]:
		if name in keep:
			continue
		if "::" in name and name.split("::", 1)[0] in changed_classes:
			keep.add(name)
		elif helper_re is not None and helper_re.search(src):
			keep.add(name)
		elif needle_re is not None and needle_re.search(src):
			keep.add(name)
	# Tests this model does not list one by one: a kept or changed Test class
	# that another class in the file inherits from (pytest also runs its
	# methods as `Child::test_x` with the child's attributes), and an
	# unmodelled class whose source names a needle. Run the whole file.
	owners = changed_classes | {name.split("::", 1)[0] for name in keep if "::" in name}
	if owners & ((head["class_bases"] | base["class_bases"]) & set(head["classes"] + base["classes"])):
		return None, "unsupported_class", []
	# The other direction: a Test class whose frame changed and that inherits
	# tests from an in-file Test class or a class with test methods. pytest
	# runs the inherited `Child::test_x` with the child's edited frame, and
	# this model lists only the methods a class defines itself.
	test_parents = set(head["classes"] + base["classes"]) | head["unsupported"] | base["unsupported"]
	for name in changed_classes:
		# Follow the parents transitively, so a test class reached through a
		# helper class (`TestChild(Middle)`, `Middle(TestBase)`) is found too.
		# Bounded: each pass adds at least one of the finitely many names.
		ancestors = head["class_parents"].get(name, set()) | base["class_parents"].get(name, set())
		while True:
			added_parents = set().union(*(head["class_parents"].get(parent, set()) | base["class_parents"].get(parent, set()) for parent in ancestors)) - ancestors
			if not added_parents:
				break
			ancestors |= added_parents
		if ancestors & test_parents:
			return None, "unsupported_class", []
	if needle_re is not None and any(
		needle_re.search(head_helpers.get(name) or head["class_frames"].get(name) or "") for name in head["unsupported"]
	):
		return None, "unsupported_class", []
	ordered = [name for name, _src in head["tests"] if name in keep]
	if not ordered:
		return None, "empty", []
	return ordered, "subset", [name for name in ordered if name not in base_tests]


def _tree_base_reader(baseline: Path) -> Callable[[str], str | None]:
	"""Reader of the merge-base copy from an exported tree (`run --baseline-tree`).

	Returns the text of a repo-relative regular file inside ``baseline``, or
	None (absolute path, ``..``, symlink, not a regular file, outside the
	tree, larger than MAX_SCAN_BYTES, or any OS error). Never raises.
	"""
	def read(path: str) -> str | None:
		try:
			if not isinstance(path, str) or not path or path.startswith("/") or "\\" in path or "\x00" in path:
				return None
			if ".." in PurePosixPath(path).parts:
				return None
			candidate = baseline / path
			if not _inside(candidate, baseline):
				return None
			info = candidate.lstat()
			if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SCAN_BYTES:
				return None
			return candidate.read_text(encoding="utf-8", errors="ignore")
		except (OSError, ValueError, RuntimeError):
			return None
	return read


def _git_base_reader(repo: Path, commit: str) -> Callable[[str], str | None]:
	"""Reader of the merge-base copy from git (`--base` and `stamp`).

	``commit`` must be SHA-shaped; the blob is size-checked against
	MAX_SCAN_BYTES with ``git cat-file -s`` and read with ``git cat-file
	blob`` (no textconv, no shell; the path is one argv element). Returns
	None on any failure. Never raises.
	"""
	def read(path: str) -> str | None:
		if not isinstance(commit, str) or not _SHA_RE.match(commit):
			return None
		if not isinstance(path, str) or not path or path.startswith("/") or "\x00" in path or ".." in PurePosixPath(path).parts:
			return None
		spec = f"{commit}:{path}"
		try:
			size = _git(repo, "cat-file", "-s", spec)
			value = size.stdout.strip()
			if size.returncode != 0 or not value.isdigit() or int(value) > MAX_SCAN_BYTES:
				return None
			blob = _git(repo, "cat-file", "blob", spec, text=False)
			if blob.returncode != 0:
				return None
			return blob.stdout.decode("utf-8", errors="ignore")
		except (OSError, ValueError):
			return None
	return read


def _has_make_target(repo: Path, target: str) -> bool:
	makefile = repo / "Makefile"
	if not makefile.is_file():
		return False
	return re.search(rf"^{re.escape(target)}\s*:", _read_text(makefile), re.MULTILINE) is not None


def select_tests(
	repo: Path,
	changes: dict[str, str],
	planned: bool = False,
	function_names: set[str] | None = None,
	large_file_tests: int | None = None,
	*,
	base_reader: Callable[[str], str | None] | None = None,
) -> dict:
	"""Select the affected tests (rules 1-6).

	``base_reader`` (issue #12238) returns a path's merge-base text or None;
	with it, rule 6 also narrows a large test file the change modifies.
	Without it (the default) a changed test file runs whole, as before.
	"""
	repo = repo.resolve()
	changes = _resolve_statuses(repo, changes, planned)
	large_limit = large_file_tests if large_file_tests is not None else _int_env(
		"PREPUSH_TEST_GATE_LARGE_FILE_TESTS", DEFAULT_LARGE_FILE_TESTS, 1, 100000)
	files = list_repo_files(repo)
	_check_hard_end("selection")
	file_set = set(files)
	test_files = [f for f in files if is_test_file(f)]
	selected: dict[str, list[str]] = {}

	def add(path: str, reason: str) -> None:
		reasons = selected.setdefault(path, [])
		if reason not in reasons:
			reasons.append(reason)

	present_changes = [p for p, s in changes.items() if s != "D" and (repo / p).is_file()]
	# Rule 1: changed test files themselves.
	for path in present_changes:
		if is_test_file(path):
			add(path, "changed_test")
	non_test_changes = [p for p in changes if not is_test_file(p)]
	# Rule 2: naming convention (the reverse of heal_scope_test_subjects).
	for path in non_test_changes:
		for test_file in test_files:
			if _naming_matches(path, test_file):
				add(test_file, "naming")
	# Rule 3: text references, with one level of test-helper indirection.
	patterns = {path: _reference_patterns(path) for path in changes}
	texts: dict[str, str] = {}

	def text_of(path: str) -> str:
		if path not in texts:
			texts[path] = _read_text(repo / path)
		return texts[path]

	for test_file in test_files:
		_check_hard_end("selection")
		text = text_of(test_file)
		if not text:
			continue
		for path, plist in patterns.items():
			if path == test_file:
				continue
			for reason, pattern in plist:
				if pattern.search(text):
					add(test_file, reason)
					break
	test_dirs = {PurePosixPath(t).parent.as_posix() for t in test_files}
	# A test module imported by another test module acts as a helper too
	# (issue #10249: tests/test_orchestrate_stall_active_runs_cache.py reads
	# scripts/orchestrate_poll_process.sh only through
	# `import test_orchestrator_concurrency_caps`). It counts as matched only
	# when it was selected directly above, which keeps this at one level.
	direct = set(selected)
	importers: dict[tuple[str, str], list[str]] | None = None
	for helper in files:
		hp = PurePosixPath(helper)
		if hp.suffix != ".py" or hp.name in ("__init__.py", "conftest.py"):
			continue
		if hp.parent.as_posix() not in test_dirs:
			continue
		if is_test_file(helper):
			if helper not in direct:
				continue
			if importers is None:
				# One pass over the test files, built only when a test module is a helper.
				importers = {}
				for test_file in test_files:
					parent = PurePosixPath(test_file).parent.as_posix()
					for match in _TEST_MODULE_IMPORT_RE.finditer(text_of(test_file)):
						module_name = match.group(1) or match.group(2)
						importers.setdefault((parent, module_name), []).append(test_file)
			for test_file in importers.get((hp.parent.as_posix(), hp.stem), []):
				if test_file != helper:
					add(test_file, f"helper:{hp.stem}")
			continue
		matched = helper in changes
		if not matched:
			helper_text = text_of(helper)
			matched = any(
				pattern.search(helper_text)
				for path, plist in patterns.items() if path != helper
				for _reason, pattern in plist
			)
		if not matched:
			continue
		module = re.escape(hp.stem)
		import_re = re.compile(rf"^\s*(?:from\s+{module}\s+import\b|import\s+{module}\b)", re.MULTILINE)
		for test_file in test_files:
			if PurePosixPath(test_file).parent == hp.parent and import_re.search(text_of(test_file)):
				add(test_file, f"helper:{hp.stem}")
	# Rule 4: registry guards, only when the guard exists in this repository.
	registry_checks: list[dict] = []
	structural = {p for p, s in changes.items() if s in ("A", "D", "R")}
	workflow_changed = any(PurePosixPath(p).parent.as_posix() == ".github/workflows" and PurePosixPath(p).suffix in (".yml", ".yaml") for p in changes)
	if WIRING_GUARD in file_set and (workflow_changed or any(
		PurePosixPath(p).parts[:1] == ("tests",) and PurePosixPath(p).name.startswith("test_") for p in structural if changes[p] != "D"
	)):
		add(WIRING_GUARD, "registry:ci_test_wiring")
	if INVENTORY_GUARD in file_set and ("docs/INVENTORY.md" in changes or any(
		p.startswith("scripts/") or p.startswith(".github/workflows/") for p in structural
	)):
		add(INVENTORY_GUARD, "registry:inventory_parity")
	if LIVE_PARITY_GUARD in file_set and any(p.startswith(".claude/") or p.startswith("workflow-templates/.claude/") for p in changes):
		add(LIVE_PARITY_GUARD, "registry:claude_live_parity")
	if SIZE_GUARD in file_set and workflow_changed:
		add(SIZE_GUARD, "registry:workflow_file_size")
	if structural and _has_make_target(repo, "generate-check"):
		registry_checks.append({"check": "generate-check", "argv": ["make", "generate-check"]})
	if AGENTS_ASSEMBLER in file_set and any(p == "agents.md" or p.startswith("agents.d/") for p in changes):
		registry_checks.append({"check": "assemble_agents", "argv": ["python3", AGENTS_ASSEMBLER, "check", "--repo-root", "."]})
	if CI_WORKFLOW in changes:
		for guard in CI_GUARD_TESTS:
			if guard in file_set:
				add(guard, "guard_inverse")
	# Rule 5: static checks on changed files only.
	static_checks: list[dict] = []
	py_changed = sorted(p for p in present_changes if p.endswith(".py"))
	sh_changed = sorted(p for p in present_changes if p.endswith(".sh"))
	if py_changed:
		static_checks.append({"tool": "ruff", "files": py_changed, "argv": ["ruff", *RUFF_CHECK_ARGS, *py_changed]})
	if sh_changed:
		static_checks.append({"tool": "shellcheck", "files": sh_changed, "argv": ["shellcheck", *SHELLCHECK_ARGS, *sh_changed]})
	# Rule 6: large Python test files keep only the functions that mention a change.
	needles = set(function_names or ()) | {PurePosixPath(p).name for p in changes}
	affected: list[dict] = []
	for path in sorted(selected):
		entry: dict = {"path": path, "reasons": selected[path]}
		if path.endswith(".py") and "changed_test" not in selected[path]:
			functions = _python_test_functions(repo / path)
			if len(functions) > large_limit:
				word_res = [re.compile(rf"(?<![A-Za-z0-9_]){re.escape(n)}(?![A-Za-z0-9_])") for n in sorted(needles) if n]
				keep = [name for name, source in functions if any(w.search(source) for w in word_res)]
				if keep:
					entry["functions"] = keep
					entry["subset"] = {"total": len(functions), "reason": "mentions_change"}
		elif path.endswith(".py") and changes.get(path) == "M":
			# Issue #12238: a large test file the change modifies keeps the tests
			# it adds or edits, the users of a changed helper and the tests that
			# mention a change. Added, renamed, copied and type-changed files,
			# and every doubtful case, still run whole.
			functions = _python_test_functions(repo / path)
			if len(functions) > large_limit:
				base_text = base_reader(path) if base_reader is not None else None
				kept, why, added = _changed_large_test_functions(_read_text(repo / path), base_text, needles)
				if kept:
					entry["functions"] = kept
					entry["subset"] = {"total": len(functions), "reason": "changed_test"}
					if added:
						# Not on the merge-base copy: left out of the baseline re-run.
						entry["added_functions"] = added
				# Counts and reason tokens only: no path, no file content.
				log(phase="large_changed_test", outcome="subset" if kept else "whole_file", reason=why,
					kept=len(kept or []), total=len(functions))
		affected.append(entry)
	companions: list[str] = []
	if planned:
		for path, status in changes.items():
			if status != "A":
				continue
			if path.startswith("scripts/") and INVENTORY_GUARD in file_set and "docs/INVENTORY.md" not in companions:
				companions.append("docs/INVENTORY.md")
			name = PurePosixPath(path).name
			if PurePosixPath(path).parts[:1] == ("tests",) and name.startswith("test_") and WIRING_GUARD in file_set and CI_WORKFLOW not in companions:
				companions.append(CI_WORKFLOW)
		companions = [c for c in companions if c not in changes]
	return {
		"changed_files": sorted(changes),
		"affected_tests": affected,
		"companion_files": companions,
		"registry_checks": registry_checks,
		"static_checks": static_checks,
	}


# ---------------------------------------------------------------------------
# Test command resolution (Q20)
# ---------------------------------------------------------------------------

def _validate_override(repo: Path) -> str | None:
	path = repo / ".ai" / "validate.yml"
	if not path.is_file():
		return None
	text = _read_text(path)
	try:
		import yaml  # type: ignore[import-not-found]
	except ImportError:
		yaml = None
	if yaml is not None:
		try:
			data = yaml.safe_load(text)
		except Exception:  # noqa: BLE001 - malformed consumer config falls back
			data = None
		if isinstance(data, dict):
			value = data.get("prepush_test_command")
			return value.strip() if isinstance(value, str) and value.strip() else None
	match = re.search(r"^prepush_test_command:\s*(.+?)\s*$", text, re.MULTILINE)
	if not match:
		return None
	value = match.group(1)
	if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
		value = value[1:-1]
	return value.strip() or None


def _workflow_text(repo: Path) -> str:
	directory = repo / ".github" / "workflows"
	if not directory.is_dir():
		return ""
	chunks = []
	for path in sorted(directory.glob("*.y*ml")):
		chunks.append(_read_text(path).replace("\\\n", " "))
	return "\n".join(chunks)


def _workflow_style(workflows: str, test_file: str) -> str | None:
	file_re = re.compile(rf"(?<![\w./-]){re.escape(test_file)}(?![\w.-])")
	script_re = re.compile(rf"\bpython3?\s+(?:-[A-Za-z]+\s+)*{re.escape(test_file)}(?![\w.-])")
	style = None
	for line in workflows.splitlines():
		if not file_re.search(line):
			continue
		if "pytest" in line:
			return "pytest"
		if script_re.search(line):
			style = "script"
	return style


def _pytest_configured(repo: Path) -> bool:
	if any((repo / name).is_file() for name in ("pytest.ini", "conftest.py", "tests/conftest.py")):
		return True
	pyproject = repo / "pyproject.toml"
	return pyproject.is_file() and "[tool.pytest.ini_options]" in _read_text(pyproject)


def _node_runner(repo: Path) -> str | None:
	package = repo / "package.json"
	if not package.is_file():
		return None
	try:
		data = json.loads(_read_text(package))
	except ValueError:
		return None
	script = data.get("scripts", {}).get("test") if isinstance(data, dict) and isinstance(data.get("scripts"), dict) else None
	if not isinstance(script, str):
		return None
	for runner in ("jest", "vitest", "mocha"):
		if re.search(rf"\b{runner}\b", script):
			return runner
	return "npm"


def _is_indirect_entry(entry: dict) -> bool:
	"""True when every reason is `helper:<test module>` (a test file found through a test module it imports).

	The helper sits in the importer's directory (select_tests rule 3), so
	is_test_file() on that path covers `test_*.py`, `*_test.py` and `__tests__/`.
	"""
	reasons = entry.get("reasons") or []
	parent = PurePosixPath(str(entry.get("path") or "")).parent.as_posix()
	return bool(reasons) and all(
		isinstance(reason, str) and reason.startswith("helper:") and len(reason) > len("helper:")
		and is_test_file(f"{parent}/{reason[len('helper:'):]}.py")
		for reason in reasons
	)


def _direct_test_group(entry: dict) -> int:
	"""0 for a named done-check target, 1 for a direct test match, else 2 (issue #12368)."""
	reasons = set(entry.get("reasons") or [])
	if DIRECT_TEST_FIRST_REASONS & reasons:
		return 0
	if DIRECT_TEST_MATCH_REASONS & reasons:
		return 1
	return 2


def plan_units(repo: Path, selection: dict) -> tuple[list[dict], list[dict]]:
	"""Turn a selection into runnable units; unresolvable items become unverified."""
	units: list[dict] = []
	unverified: list[dict] = []
	affected = selection.get("affected_tests", [])
	if selection.get("ranked"):
		# `--round-diff-file` ranks (issue #11935): named done-check targets
		# first, then rank 0, 1, 2; the sort is stable, so each rank keeps
		# today's order. An entry without a rank counts as 2.
		affected = sorted(affected, key=lambda entry: (
			0 if {"explicit", "tests_file"} & set(entry.get("reasons") or []) else 1,
			entry.get("rank") if entry.get("rank") in (0, 1, 2) else 2,
		))
	else:
		# Unranked (issue #12368): direct tests first; the sort is stable,
		# so each group keeps today's order.
		affected = sorted(affected, key=_direct_test_group)
	override = _validate_override(repo)
	workflows = _workflow_text(repo)
	pytest_ok = _pytest_configured(repo)
	node = _node_runner(repo)
	whole_added: set[str] = set()
	# Static checks first, then registry checks, then tests (issue #12199):
	# run_units starts units in list order, so a large selection used to
	# spend the budget before ruff and shellcheck began. The set of units
	# does not change, only their order.
	for check in selection.get("static_checks", []):
		if shutil.which(check["argv"][0]) is None:
			unverified.append({"item": check["tool"], "reason": "tool_unavailable"})
			continue
		units.append({"id": check["tool"], "file": None, "argv": list(check["argv"]), "kind": "static", "files": list(check.get("files") or [])})
	override_unit: dict | None = None
	if override is not None:
		if affected or "{files}" not in override:
			files = " ".join(shlex.quote(entry["path"]) for entry in affected)
			command = override.replace("{files}", files)
			# Appended in the tests slot, after the registry checks (issue #12199).
			override_unit = {"id": "prepush_test_command", "file": None, "argv": ["bash", "-c", command], "kind": "test"}
		for entry in affected:
			if entry.get("functions") and "tests_file" in (entry.get("reasons") or []):
				# `{files}` gets paths only: the listed `::name` filters do not apply.
				unverified.append({"item": entry["path"], "reason": "tests_file_names_ignored"})
		affected = []

	def plan_entry(entry: dict) -> None:
		_check_hard_end("plan_units")
		first_unit = len(units)
		_plan_entry_units(entry)
		direct_test = _direct_test_group(entry) < 2
		for unit in units[first_unit:]:
			if entry.get("rank") in (0, 1, 2):
				unit.setdefault("rank", entry["rank"])
			if direct_test:
				# Its timeout is also reported as `timeout_direct` (issue #12368).
				unit["direct_test"] = True
			if unit.get("file") == INVENTORY_GUARD:
				# Inventory parity prints `FAIL: <message>` lines, not test
				# names: classify_baseline compares those lines (issue #12199).
				unit["fail_line_compare"] = True

	def _mark_subset(unit: dict, entry: dict, names: list[str]) -> dict:
		# Issue #12238: a unit that runs only some functions of a file says so,
		# so a pass is not read as "the whole file passed".
		subset = entry.get("subset")
		if names and isinstance(subset, dict):
			unit["subset"] = {"run": len(names), "total": subset.get("total"), "reason": subset.get("reason")}
		return unit

	def _baseline_names(unit: dict, entry: dict, names: list[str], build) -> dict:
		# Issue #12238: names the change added do not exist on the merge-base
		# copy. Naming them there makes a script runner print `FAIL <name>:
		# unknown test name` (read as an inherited failure) and pytest exit 4,
		# so the baseline re-run names only the tests that exist there. A unit
		# of added tests only is not re-run: its failures are the change's.
		added = set(entry.get("added_functions") or [])
		if names and added & set(names):
			existing = [name for name in names if name not in added]
			if existing:
				unit["baseline_argv"] = build(existing)
			else:
				unit["baseline_skip"] = True
		return unit

	def _plan_entry_units(entry: dict) -> None:
		path = entry["path"]
		names = entry.get("functions") or []
		if path.endswith(".py"):
			style = _workflow_style(workflows, path)
			if style == "script":
				subset = entry.get("subset")
				if any("::" in name for name in names) and isinstance(subset, dict) and subset.get("reason") == "changed_test":
					# A script runner knows only top-level `test_*` functions: a
					# class method would be an unknown name on both trees and
					# nothing would run. Run the whole file (issue #12238).
					names = []
				short = [name.split("::")[-1] for name in names]
				unit = _mark_subset({"id": path, "file": path, "argv": ["python3", path, *short], "kind": "test"}, entry, names)
				units.append(_baseline_names(unit, entry, names, lambda kept: ["python3", path, *(name.split("::")[-1] for name in kept)]))
			elif style == "pytest" or pytest_ok or (_python_test_functions(repo / path) and "__main__" not in _read_text(repo / path)):
				# pytest is configured, or the file has test functions and no
				# __main__ runner (`python3 <file>` would exit 0 without running
				# them). A missing pytest fails on the baseline too and would be
				# classified as inherited, so report it as unverified instead.
				if importlib.util.find_spec("pytest") is None:
					unverified.append({"item": path, "reason": "pytest_unavailable"})
				else:
					targets = [f"{path}::{name}" for name in names] or [path]
					unit = {"id": path, "file": path, "argv": ["python3", "-m", "pytest", "-q", "-p", "no:cacheprovider", *targets], "kind": "test"}
					if names and "tests_file" in (entry.get("reasons") or []):
						# Named `--tests-only` targets: a node missing on the
						# baseline is not evidence the failure is inherited.
						unit["tests_file_nodes"] = True
					prefix = unit["argv"][:-len(targets)]
					units.append(_baseline_names(_mark_subset(unit, entry, names), entry, names, lambda kept: [*prefix, *(f"{path}::{name}" for name in kept)]))
			else:
				units.append({"id": path, "file": path, "argv": ["python3", path], "kind": "test"})
				if names and "tests_file" in (entry.get("reasons") or []):
					# `python3 <file>` takes no test names: the whole file runs.
					unverified.append({"item": path, "reason": "tests_file_names_ignored"})
		elif path.endswith(".sh"):
			units.append({"id": path, "file": path, "argv": ["bash", path], "kind": "test"})
		elif re.search(r"\.(?:js|jsx|ts|tsx|mjs|cjs)$", path) and node:
			if node == "jest":
				units.append({"id": path, "file": path, "argv": ["npx", "--no-install", "jest", path], "kind": "test"})
			elif node == "vitest":
				units.append({"id": path, "file": path, "argv": ["npx", "--no-install", "vitest", "run", path], "kind": "test"})
			elif node == "mocha":
				units.append({"id": path, "file": path, "argv": ["npx", "--no-install", "mocha", path], "kind": "test"})
			elif "npm test" not in whole_added:
				whole_added.add("npm test")
				units.append({"id": "npm test", "file": None, "argv": ["npm", "test"], "kind": "test"})
		elif _has_make_target(repo, "test"):
			if "make test" not in whole_added:
				whole_added.add("make test")
				units.append({"id": "make test", "file": None, "argv": ["make", "test"], "kind": "test"})
		else:
			unverified.append({"item": path, "reason": "no_test_command"})

	# Order (issue #12199): static checks (planned above), registry guard
	# entries (a `registry:` reason, for example inventory parity), registry
	# checks, the other direct tests in their ranked order (issue #11935), and
	# last the entries selected only because they import a selected test module
	# (`helper:test_*`, issue #10249): run_units starts units in list order, so
	# these are the ones a spent budget leaves unverified.
	indirect = [entry for entry in affected if _is_indirect_entry(entry)]
	direct = [entry for entry in affected if not _is_indirect_entry(entry)]
	registry_entries = [entry for entry in direct if any(
		isinstance(reason, str) and reason.startswith("registry:") for reason in entry.get("reasons") or []
	)]
	for entry in registry_entries:
		plan_entry(entry)
	for check in selection.get("registry_checks", []):
		units.append({"id": check["check"], "file": None, "argv": list(check["argv"]), "kind": "registry"})
	if override_unit is not None:
		units.append(override_unit)
	registry_entry_ids = {id(entry) for entry in registry_entries}
	for entry in direct:
		if id(entry) not in registry_entry_ids:
			plan_entry(entry)
	for entry in indirect:
		plan_entry(entry)
	return units, unverified


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------

def _child_env(tmpdir: str | None = None) -> dict[str, str]:
	env = dict(os.environ)
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	if tmpdir is not None:
		# A per-unit temp directory (issue #12460): the gate container has one
		# 512 MiB /tmp tmpfs for every unit and baseline re-run, so leftovers
		# from earlier units must not starve later ones.
		env["TMPDIR"] = tmpdir
		env["TMP"] = tmpdir
		env["TEMP"] = tmpdir
	# PYTHONSAFEPATH is deliberately not set: script-style test files import
	# their sibling helpers through the script directory, which safe-path would
	# drop from sys.path (CI runs them without it as well).
	return env


def _run_one(argv: list[str], cwd: Path, deadline: float) -> dict:
	remaining = deadline - time.monotonic()
	if remaining <= 0:
		# `not_started`: the budget was spent before this unit began (issue #11935).
		return {"status": "timeout", "rc": None, "tail": "", "full_names": None, "full_unittest_names": None, "full_first_failure": None,
			"full_fail_lines": None, "not_started": True}
	# Each unit gets its own temp directory under the gate's TMPDIR, removed when
	# the unit ends, timeouts included (issue #12460). A full tmpfs is reported
	# as `tmp_unavailable`, not as unreadable failing names.
	try:
		unit_tmp = tempfile.mkdtemp(prefix="prepush-unit-", dir=os.environ.get("TMPDIR") or None)
	except OSError:
		return {"status": "error", "rc": None, "tail": "", "reason": "tmp_unavailable",
			"full_names": None, "full_unittest_names": None, "full_first_failure": None, "full_fail_lines": None}
	try:
		start = time.monotonic()
		try:
			proc = subprocess.Popen(
				argv, cwd=cwd, env=_child_env(unit_tmp), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
				stdin=subprocess.DEVNULL, start_new_session=True,
			)
		except OSError:
			return {"status": "error", "rc": None, "tail": "", "reason": "command_unavailable",
				"full_names": None, "full_unittest_names": None, "full_first_failure": None, "full_fail_lines": None}
		try:
			output, _ = proc.communicate(timeout=remaining)
		except subprocess.TimeoutExpired:
			try:
				os.killpg(proc.pid, signal.SIGKILL)
			except OSError:
				pass
			try:
				output, _ = proc.communicate(timeout=KILL_DRAIN_SECS)
			except subprocess.TimeoutExpired as drain_exc:
				# A descendant outside the killed group still holds the pipe; stop
				# draining so the gate can still write result.json (issue #11635).
				# Keep what was read so far for the tail.
				output = drain_exc.output or b""
				try:
					if proc.stdout is not None:
						proc.stdout.close()
				except OSError:
					pass
				try:
					proc.wait(timeout=KILL_DRAIN_SECS)
				except subprocess.TimeoutExpired:
					pass
			return {"status": "timeout", "rc": None, "tail": output[-TAIL_BYTES:].decode("utf-8", "replace"),
				"truncated": len(output) > TAIL_BYTES, "elapsed": round(time.monotonic() - start, 2),
				"full_names": None, "full_unittest_names": None, "full_first_failure": None, "full_fail_lines": None}
		tail = output[-TAIL_BYTES:].decode("utf-8", "replace")
		# `truncated`: the output was longer than the kept tail (issue #10249).
		# `full_names` / `full_unittest_names`: the failing names of the whole output
		# when it was cut, so long tracebacks do not push earlier failure headers out
		# of the tail. Always set (None when not cut): run_units merges a baseline
		# result over the change's unit, which must not keep the change's lists.
		# `full_first_failure`: baseline_first_failure() of the whole output, so the
		# merge-base diagnostic is the first failure line, not one left in the tail.
		# `full_fail_lines`: _fail_lines() of the whole output (issue #12199).
		# `full_fail_line_seen`: _fail_line_seen() of the whole output, so a run
		# whose `FAIL:` lines were all skipped still counts as readable.
		full_text = output.decode("utf-8", "replace") if len(output) > TAIL_BYTES else None
		return {"status": "pass" if proc.returncode == 0 else "fail", "rc": proc.returncode, "tail": tail,
			"truncated": len(output) > TAIL_BYTES, "elapsed": round(time.monotonic() - start, 2),
			"full_names": _output_failing_set(full_text) if full_text is not None else None,
			"full_unittest_names": _unittest_qualified_names(full_text) if full_text is not None else None,
			"full_first_failure": baseline_first_failure(full_text) if full_text is not None else None,
			"full_fail_lines": _fail_lines(full_text) if full_text is not None else None,
			"full_fail_line_seen": _fail_line_seen(full_text) if full_text is not None else None}
	finally:
		shutil.rmtree(unit_tmp, ignore_errors=True)


def run_units(units: list[dict], cwd: Path, deadline: float, shards: int) -> list[dict]:
	results: list[dict] = [{} for _ in units]
	with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, shards)) as pool:
		futures = {pool.submit(_run_one, unit["argv"], cwd, deadline): index for index, unit in enumerate(units)}
		for future in concurrent.futures.as_completed(futures):
			index = futures[future]
			results[index] = {**units[index], **future.result()}
	# One line per call, not per thread (issue #12460).
	tmp_exhausted = sum(1 for r in results if r.get("status") == "error" and r.get("reason") == "tmp_unavailable")
	if tmp_exhausted:
		log(phase="tmp", outcome="exhausted", units=tmp_exhausted)
	return results


def _sanitize_name(text: str) -> str:
	cleaned = re.sub(r"[\x00-\x1f`<>]", "", text).strip()
	return cleaned[:200]


def failing_names(tail: str) -> list[str]:
	names: list[str] = []
	for line in tail.splitlines():
		line = re.sub(r"^\d{4}-\d{2}-\d{2}T\S+\s+", "", line)
		match = _FAILED_RE.search(line)
		if match:
			names.append(match.group(1))
			continue
		if line.startswith(_EVENT_PREFIX):
			try:
				event = json.loads(line[len(_EVENT_PREFIX):].strip())
			except ValueError:
				event = None
			if isinstance(event, dict) and event.get("status") == "fail" and isinstance(event.get("test_name"), str):
				names.append(event["test_name"])
			continue
		for regex in (_FAIL_RUNNER_RE, _UNITTEST_RE):
			match = regex.match(line)
			if match:
				names.append(match.group(1))
				break
	unique: list[str] = []
	for name in names:
		name = _sanitize_name(name)
		if name and name not in unique:
			unique.append(name)
	return unique[:50]


def error_node_names(tail: str) -> list[str]:
	"""Node IDs from pytest `ERROR path::node` summary lines (setup/teardown errors).

	failing_names() parses FAILED lines only. Inherited entries carry no tail, so
	these names are the only record of which listed nodes errored. They come
	from the tested tree's output only and prove nothing about the baseline.
	Only lines after the last "short test summary info" banner count (captured
	output printed earlier is ignored); without the banner nothing is returned.
	"""
	unique: list[str] = []
	lines = tail.splitlines()
	banner = [index for index, line in enumerate(lines) if "short test summary info" in line]
	for line in lines[banner[-1] + 1:] if banner else []:
		match = _ERROR_NODE_RE.match(re.sub(r"^\d{4}-\d{2}-\d{2}T\S+\s+", "", line))
		if match:
			name = _sanitize_name(match.group(1))
			if name and name not in unique:
				unique.append(name)
	return unique[:50]


def _output_failing_set(text: str) -> list[str]:
	"""Failing and erroring test names of one run's output, in output order."""
	names = failing_names(text)
	for name in error_node_names(text):
		if name not in names:
			names.append(name)
	return names


def _unit_failing_set(unit: dict) -> list[str]:
	"""Failing and erroring test names of one unit result, in output order.

	Uses the names _run_one parsed from the whole output when the tail was cut.
	"""
	full = unit.get("full_names")
	if isinstance(full, list):
		return [name for name in full if isinstance(name, str)]
	return _output_failing_set(str(unit.get("tail") or ""))


def _unittest_qualified_names(text: str) -> list[str]:
	"""`method (module.Class)` per unittest FAIL/ERROR header, for comparison only."""
	unique: list[str] = []
	for line in str(text or "").splitlines():
		match = _UNITTEST_QUALIFIED_RE.match(_TIMESTAMP_PREFIX_RE.sub("", line))
		if match:
			name = _sanitize_name(f"{match.group(1)} ({match.group(2)})")
			if name and name not in unique:
				unique.append(name)
	return unique[:MAX_PARSED_NAMES]


def _unit_unittest_names(unit: dict) -> list[str]:
	"""_unittest_qualified_names() of one unit result (whole output when the tail was cut)."""
	full = unit.get("full_unittest_names")
	if isinstance(full, list):
		return [name for name in full if isinstance(name, str)]
	return _unittest_qualified_names(str(unit.get("tail") or ""))


def _fail_lines(text: str) -> list[str]:
	"""`FAIL: ...` lines of one run's output (inventory parity, issue #12199).

	A `FAIL: <path>:<digits>:` line number becomes `<path>:N:`, so a finding
	that only moved still matches. Lines naming a `node_modules/` path are
	skipped (_FAIL_LINE_NODE_MODULES_RE). Stops at MAX_FAIL_LINES + 1 lines, so
	a caller can tell the cap was hit.
	"""
	lines: list[str] = []
	for line in str(text or "").splitlines():
		line = _TIMESTAMP_PREFIX_RE.sub("", line).rstrip()
		if not line.startswith("FAIL: "):
			continue
		if _FAIL_LINE_NODE_MODULES_RE.search(line[len("FAIL: "):]):
			# Mounted packages, not a documented path: never compared or counted.
			continue
		lines.append(_FAIL_LINE_NUMBER_RE.sub(r"\1:N:", line, count=1))
		if len(lines) > MAX_FAIL_LINES:
			break
	return lines


def _fail_line_seen(text: str) -> bool:
	"""True when the output has any `FAIL: ` line, skipped `node_modules` ones included.

	Tells "no `FAIL:` line at all" (unreadable) apart from "every `FAIL:`
	line was a skipped mounted-package line" (a readable empty set), #12199.
	"""
	return any(_TIMESTAMP_PREFIX_RE.sub("", line).startswith("FAIL: ") for line in str(text or "").splitlines())


def _unit_fail_line_seen(unit: dict) -> bool:
	"""_fail_line_seen() of one unit result (whole output when the tail was cut)."""
	seen = unit.get("full_fail_line_seen")
	if isinstance(seen, bool):
		return seen
	full = unit.get("full_fail_lines")
	if isinstance(full, list) and full:
		return True
	return _fail_line_seen(str(unit.get("tail") or ""))


def _unit_fail_lines(unit: dict) -> list[str]:
	"""_fail_lines() of one unit result (whole output when the tail was cut)."""
	full = unit.get("full_fail_lines")
	if isinstance(full, list):
		return [line for line in full if isinstance(line, str)]
	return _fail_lines(str(unit.get("tail") or ""))


def _fail_lines_without_root(lines: list[str], root: Path | None) -> list[str]:
	"""`FAIL: <root>/<path>` becomes `FAIL: <path>` for one tree's lines.

	The guard prints absolute paths in its parse-error exits (for example
	`FAIL: /source/docs/INVENTORY.md:N:`), so the same failure differs
	between the change's tree and the merge-base copy without this.
	"""
	if root is None:
		return lines
	prefixes = {"FAIL: " + str(root).rstrip("/") + "/"}
	try:
		prefixes.add("FAIL: " + str(root.resolve()).rstrip("/") + "/")
	except OSError:
		pass
	stripped: list[str] = []
	for line in lines:
		for prefix in prefixes:
			if line.startswith(prefix):
				line = "FAIL: " + line[len(prefix):]
				break
		stripped.append(line)
	return stripped


def _fail_line_names(lines: list[str]) -> list[str]:
	"""`FAIL: ` lines without the prefix, sanitised, for result.json `names`."""
	names: list[str] = []
	for line in lines:
		name = _sanitize_name(line[len("FAIL: "):] if line.startswith("FAIL: ") else line)
		if name:
			names.append(name)
	return names


def _failing_names_readable(unit: dict, names: list[str]) -> bool:
	"""True when `names` can be trusted as the complete list of failing tests.

	Not readable: no names; MAX_PARSED_NAMES or more (the parsers stop there);
	a pytest unit that exited 2-5 or hit a collection error; output cut at
	TAIL_BYTES whose totals line does not account for every name.
	"""
	if not names or len(names) >= MAX_PARSED_NAMES:
		return False
	# The class-qualified unittest list stops at MAX_PARSED_NAMES as well; at the
	# cap a class past the 50th header would never be compared.
	if len(_unit_unittest_names(unit)) >= MAX_PARSED_NAMES:
		return False
	tail = str(unit.get("tail") or "")
	is_pytest = any(isinstance(arg, str) and "pytest" in arg for arg in unit.get("argv") or [])
	if is_pytest and (unit.get("rc") in PYTEST_INCOMPLETE_RCS or any(marker in tail for marker in _PYTEST_COLLECTION_ERROR_MARKERS)):
		return False
	if not unit.get("truncated") or isinstance(unit.get("full_names"), list):
		# Not cut, or the names came from the whole output (_run_one).
		return True
	lines = [_TIMESTAMP_PREFIX_RE.sub("", line).strip() for line in tail.splitlines()]
	for line in reversed(lines):
		match = _UNITTEST_TOTALS_RE.match(line)
		if match:
			counts = dict(re.findall(r"(\w+)=(\d+)", match.group(1)))
			return int(counts.get("failures", 0)) + int(counts.get("errors", 0)) == len(names)
		if _PYTEST_TOTALS_RE.search(line) and ("failed" in line or "error" in line):
			failed = _PYTEST_FAILED_COUNT_RE.search(line)
			errors = _PYTEST_ERROR_COUNT_RE.search(line)
			return (int(failed.group(1)) if failed else 0) + (int(errors.group(1)) if errors else 0) == len(names)
	return False


def baseline_first_failure(tail: str) -> str:
	"""The first failing assertion or error line of a run's output, sanitised.

	Order: a pytest `E   ...` line, the reason of a `FAILED|ERROR node - ...`
	summary line, an `...Error:` / `...Exception:` line, an AssertionError
	line, else the last non-empty line. "" for empty output.
	"""
	lines = [_TIMESTAMP_PREFIX_RE.sub("", line) for line in str(tail or "").splitlines()]
	for regex in (_FIRST_FAILURE_E_RE, _FIRST_FAILURE_SUMMARY_RE):
		for line in lines:
			match = regex.match(line)
			if match and match.group(1).strip():
				return _sanitize_name(match.group(1))
	for line in lines:
		if _FIRST_FAILURE_EXCEPTION_RE.match(line) or line.startswith("AssertionError"):
			return _sanitize_name(line)
	for line in reversed(lines):
		if line.strip():
			return _sanitize_name(line)
	return ""


# Returned by _static_findings / _new_static_findings when the deadline (capped
# at the hard end, issue #11635) cut the comparison; classify_baseline then
# reports the unit as baseline_timeout. None keeps meaning "could not compare".
_STATIC_DEADLINE_CUT = object()


def _static_findings(tool: str, files: list[str], cwd: Path, deadline: float) -> list[tuple[str, str, str]] | object | None:
	"""(file, code, message) per finding of one static tool on `files` in `cwd`.

	None when the tool could not be run or its JSON output could not be read;
	the caller then keeps the failure as caused by the change.
	_STATIC_DEADLINE_CUT when the deadline passed before or during the run.
	"""
	if not files:
		return []
	if tool == "ruff":
		argv = ["ruff", *RUFF_CHECK_ARGS, "--output-format", "json", *files]
	elif tool == "shellcheck":
		argv = ["shellcheck", *SHELLCHECK_ARGS, "--format", "json1", *files]
	else:
		return None
	remaining = deadline - time.monotonic()
	if remaining <= 0:
		return _STATIC_DEADLINE_CUT
	try:
		proc = subprocess.run(argv, cwd=cwd, env=_child_env(), capture_output=True, stdin=subprocess.DEVNULL, timeout=remaining)
	except subprocess.TimeoutExpired:
		return _STATIC_DEADLINE_CUT
	except OSError:
		return None
	if proc.returncode not in (0, 1) or len(proc.stdout) > MAX_SCAN_BYTES:
		return None
	try:
		data = json.loads(proc.stdout.decode("utf-8", "replace") or "[]")
	except ValueError:
		return None
	entries = data.get("comments") if tool == "shellcheck" and isinstance(data, dict) else data
	if not isinstance(entries, list):
		return None
	root = os.path.realpath(cwd)
	findings: list[tuple[str, str, str]] = []
	for entry in entries:
		if not isinstance(entry, dict):
			return None
		name = str((entry.get("filename") if tool == "ruff" else entry.get("file")) or "")
		if not name:
			return None
		if os.path.isabs(name):
			name = os.path.relpath(os.path.realpath(name), root)
		code = "" if entry.get("code") is None else str(entry.get("code"))
		message = _STATIC_MESSAGE_LINE_RE.sub("line N", str(entry.get("message")))
		findings.append((PurePosixPath(name).as_posix(), code, message))
	return findings


def _new_static_findings(unit: dict, repo: Path, baseline: Path, deadline: float) -> list[tuple[str, str, str]] | object | None:
	"""Findings in `repo` that the merge-base copies of the same files did not have.

	Line numbers are left out of the comparison, so findings that only moved
	still match. A file that is new in this change counts in full.
	"""
	files = [f for f in unit.get("files") or [] if isinstance(f, str)]
	head = _static_findings(str(unit.get("id")), files, repo, deadline)
	if head is None or head is _STATIC_DEADLINE_CUT:
		return head
	old = _static_findings(str(unit.get("id")), [f for f in files if (baseline / f).is_file()], baseline, deadline)
	if old is None or old is _STATIC_DEADLINE_CUT:
		return old
	remaining: dict[tuple[str, str, str], int] = {}
	for key in old:
		remaining[key] = remaining.get(key, 0) + 1
	added: list[tuple[str, str, str]] = []
	for key in head:
		if remaining.get(key, 0) > 0:
			remaining[key] -= 1
		else:
			added.append(key)
	return added


def classify_baseline(
	failed: list[dict],
	baseline: Path | None,
	deadline: float,
	shards: int,
	repo: Path | None = None,
) -> tuple[list[dict], list[dict]]:
	"""Split failed unit results into (pr_caused, inherited).

	Test and registry units are re-run on the baseline tree. Static units
	(`ruff`, `shellcheck`) are compared finding by finding when `repo` is
	given: a static unit whose findings all exist on the baseline too is
	inherited, otherwise it stays caused by the change and its tail lists the
	added findings.

	Each re-run unit gets `baseline_status` (the re-run's status). A unit
	whose re-run timed out or could not start stays in pr_caused here;
	run_gate reports it as unverified, because nothing showed the change
	caused it. A re-run that could not create its temp directory gets
	`baseline_status` "tmp_unavailable" (issue #12460) and is never inherited.

	A test unit that fails on both trees is inherited only when every test
	name failing (or erroring) on the change's tree also fails on the baseline
	(issue #10249). Names failing on the change's tree only keep the unit in
	pr_caused with `new_names` and `baseline_names`. When either side's names
	cannot be read (_failing_names_readable) the unit gets `baseline_status`
	"names_unreadable" and stays out of inherited. The inventory parity unit
	(`fail_line_compare`, issue #12199) compares its `FAIL:` lines instead:
	lines only the change prints become `new_names`; no line, or
	MAX_FAIL_LINES or more, on either side is "names_unreadable" (a side whose
	lines were all skipped `node_modules` lines is an empty set). Registry
	units (`generate-check`, `assemble_agents`) keep the whole-unit
	comparison, and a single named `--tests-only` node missing on
	both trees (exit 4/5 on both) stays inherited. Units that fail on both
	trees carry `baseline_first_failure`, the baseline's first failure line.
	"""
	if baseline is None or not baseline.is_dir():
		return failed, []
	inherited_ids: set[str] = set()
	# A unit of tests the change added only (`baseline_skip`, issue #12238) is
	# not re-run: it stays caused by the change.
	rerun = [unit for unit in failed if unit.get("kind") != "static" and not unit.get("baseline_skip")
		and (unit.get("file") is None or (baseline / unit["file"]).is_file())]
	if rerun:
		pr_rcs = {unit["id"]: unit.get("rc") for unit in rerun}
		# `baseline_argv` (issue #12238): the unit without the names the change added.
		reran = run_units([{**unit, "argv": unit["baseline_argv"]} if isinstance(unit.get("baseline_argv"), list) else unit for unit in rerun],
			baseline, deadline, shards)
		baseline_statuses = {unit["id"]: unit.get("status") for unit in reran}
		baseline_rcs = {unit["id"]: unit.get("rc") for unit in reran}
		baseline_reasons = {unit["id"]: unit.get("reason") for unit in reran}
		ambiguous_ids: set[str] = set()
		for unit in rerun:
			unit["baseline_status"] = baseline_statuses.get(unit["id"])
			if unit["baseline_status"] == "error" and baseline_reasons.get(unit["id"]) == "tmp_unavailable":
				# The re-run could not get a temp directory (issue #12460).
				unit["baseline_status"] = "tmp_unavailable"
			# Named `--tests-only` nodes cannot be compared when a 4/5 exit hides
			# results: in a merged multi-name unit a 4/5 on either tree means its
			# other nodes never ran there, and a node missing on this change's tree
			# only never ran here. Report it unverified (baseline_error), not caused
			# or inherited. A single node missing on the baseline only stays caused,
			# and a single node missing on both trees stays inherited.
			pr_missing = pr_rcs.get(unit["id"]) in (4, 5)
			base_missing = baseline_rcs.get(unit["id"]) in (4, 5)
			multi_node = sum(1 for arg in unit.get("argv", []) if "::" in arg) > 1
			# A re-run that never started (tmp_unavailable) has nothing to
			# disambiguate; keep the specific reason (issue #12460).
			if unit.get("tests_file_nodes") and unit["baseline_status"] != "tmp_unavailable" and (
				(multi_node and (pr_missing or base_missing)) or (pr_missing and not base_missing)
			):
				unit["baseline_status"] = "error"
				ambiguous_ids.add(unit["id"])
		# pytest exits 4 (node not found) or 5 (nothing collected) when a named
		# `--tests-only` test does not exist on the baseline, for example a test
		# the change added. That is not an inherited failure. A node missing on
		# both trees (4/5 on the PR tree too) is still inherited for single-name units.
		inherited_ids = {
			unit["id"] for unit in reran
			if unit.get("status") == "fail" and not (
				unit.get("tests_file_nodes") and unit.get("rc") in (4, 5) and pr_rcs.get(unit["id"]) not in (4, 5)
			) and unit["id"] not in ambiguous_ids
		}
		# Compare failing test names, not whole files (issue #10249): a file red
		# on the merge-base no longer hides new failures the change adds to it.
		reran_by_id = {unit["id"]: unit for unit in reran}
		for unit in rerun:
			unit_id = unit["id"]
			if unit_id not in inherited_ids:
				continue
			base_unit = reran_by_id.get(unit_id) or {}
			full_first = base_unit.get("full_first_failure")
			unit["baseline_first_failure"] = full_first if isinstance(full_first, str) else baseline_first_failure(str(base_unit.get("tail") or ""))
			if unit.get("fail_line_compare"):
				# Inventory parity (issue #12199): a `FAIL:` line the baseline
				# does not print is caused by the change; a line both print is
				# inherited. Compared as a multiset, like static findings.
				# Tree roots are removed first: the guard's parse-error lines
				# carry the absolute path of the tree they ran in.
				pr_lines = _fail_lines_without_root(_unit_fail_lines(unit), repo)
				base_lines = _fail_lines_without_root(_unit_fail_lines(base_unit), baseline)
				# A side whose `FAIL:` lines were all skipped `node_modules`
				# lines is a readable empty set (the #12185 merge-base copy),
				# not "no `FAIL:` line": only the latter, or the cap, is unreadable.
				pr_seen = bool(pr_lines) or _unit_fail_line_seen(unit)
				base_seen = bool(base_lines) or _unit_fail_line_seen(base_unit)
				if not pr_seen or not base_seen or len(pr_lines) >= MAX_FAIL_LINES or len(base_lines) >= MAX_FAIL_LINES:
					unit["baseline_status"] = "names_unreadable"
					inherited_ids.discard(unit_id)
					continue
				remaining_lines: dict[str, int] = {}
				for line in base_lines:
					remaining_lines[line] = remaining_lines.get(line, 0) + 1
				added_lines: list[str] = []
				for line in pr_lines:
					if remaining_lines.get(line, 0) > 0:
						remaining_lines[line] -= 1
					else:
						added_lines.append(line)
				if added_lines:
					unit["new_names"] = _fail_line_names(added_lines)[:MAX_PARSED_NAMES]
					unit["baseline_names"] = _fail_line_names(base_lines)[:MAX_PARSED_NAMES]
					inherited_ids.discard(unit_id)
				continue
			if unit.get("kind") != "test":
				continue
			if unit.get("tests_file_nodes") and pr_rcs.get(unit_id) in (4, 5) and baseline_rcs.get(unit_id) in (4, 5):
				# The same named node is missing on both trees: nothing ran on
				# either side, so the two trees agree (kept from before #10249).
				continue
			pr_names = _unit_failing_set(unit)
			base_names = _unit_failing_set(base_unit)
			if not _failing_names_readable(unit, pr_names) or not _failing_names_readable(base_unit, base_names):
				unit["baseline_status"] = "names_unreadable"
				inherited_ids.discard(unit_id)
				continue
			new_names = [name for name in pr_names if name not in base_names]
			# failing_names() keeps only the method of a unittest header, so a
			# method failing in another class on the change's tree only would
			# match the baseline's; compare `method (module.Class)` as well.
			base_qualified = set(_unit_unittest_names(base_unit))
			for qualified in _unit_unittest_names(unit):
				if qualified not in base_qualified and qualified not in new_names and qualified.split(" ", 1)[0] not in new_names:
					new_names.append(qualified)
			if new_names:
				unit["new_names"] = new_names
				unit["baseline_names"] = base_names[:MAX_PARSED_NAMES]
				inherited_ids.discard(unit_id)
	if repo is not None:
		for unit in failed:
			if unit.get("kind") != "static":
				continue
			added = _new_static_findings(unit, repo, baseline, deadline)
			if added is _STATIC_DEADLINE_CUT:
				# The comparison was cut by the deadline (capped at the hard
				# end, issue #11635): unverified, not caused by the change.
				unit["baseline_status"] = "timeout"
				continue
			if added is None:
				continue
			if not added:
				inherited_ids.add(unit["id"])
				continue
			listed = [f"{name}: {code} {message}" for name, code, message in added[:MAX_NEW_STATIC_FINDINGS_LISTED]]
			unit["tail"] = f"{len(added)} finding(s) added by this change:\n" + "\n".join(listed)
	pr_caused = [unit for unit in failed if unit["id"] not in inherited_ids]
	inherited = [unit for unit in failed if unit["id"] in inherited_ids]
	return pr_caused, inherited


def _head_rerun_candidates(pr_caused: list[dict]) -> list[dict]:
	"""Caused units that qualify for the head re-run (issue #12801).

	Only test and registry units whose merge-base re-run finished: static
	findings are deterministic, and a unit of tests the change added
	(`baseline_skip`) or a file missing on the merge-base has no merge-base
	evidence (no `baseline_status`).
	"""
	return [unit for unit in pr_caused if unit.get("kind") != "static" and not unit.get("baseline_skip")
		and unit.get("baseline_status") in ("pass", "fail")]


def rerun_caused_on_head(pr_caused: list[dict], repo: Path, deadline: float, shards: int) -> tuple[list[dict], list[dict]]:
	"""Re-run qualifying caused units once on the change's tree (issue #12801).

	A unit that failed in the full parallel run (load, shared disk, timing)
	and then passed on the merge-base in isolation used to be blamed on the
	change. It now runs once more on the change's tree, with its own argv
	(never `baseline_argv`), the same shard count and the same deadline as
	the merge-base re-run. Only a `pass` moves it out of pr_caused, to an
	unverified `head_rerun_pass` entry that keeps the first run's failing
	names; any other status (fail, timeout, error, not started) keeps it
	caused, which is the result without the re-run. Each re-run unit gets
	`head_rerun_status`. Returns (still_caused, head_rerun_entries) in input
	order; logs one `phase=head_rerun` line when any unit qualifies.
	"""
	candidates = _head_rerun_candidates(pr_caused)
	if not candidates:
		return pr_caused, []
	reran = run_units(candidates, repo, deadline, shards)
	statuses = {unit["id"]: unit.get("status") for unit in reran}
	passed = failed_count = unfinished = 0
	for unit in candidates:
		status = statuses.get(unit["id"])
		unit["head_rerun_status"] = status
		if status == "pass":
			passed += 1
		elif status == "fail":
			failed_count += 1
		else:
			unfinished += 1
	still_caused: list[dict] = []
	entries: list[dict] = []
	for unit in pr_caused:
		if unit.get("head_rerun_status") == "pass":
			# `tail` is still the first run's output on the change's tree.
			entries.append({"item": unit["id"], "reason": "head_rerun_pass",
				"names": unit.get("new_names") or failing_names(unit.get("tail", ""))})
		else:
			still_caused.append(unit)
	log(phase="head_rerun", outcome="done", units=len(candidates), passed=passed, failed=failed_count, unfinished=unfinished)
	return still_caused, entries


def assertion_diff(repo: Path, baseline: Path, changed: list[str]) -> list[dict]:
	findings: list[dict] = []
	for path in sorted(changed):
		_check_hard_end("assertion_diff")
		if not is_test_file(path):
			continue
		old_path = baseline / path
		if not old_path.is_file():
			continue
		new_lines = _read_text(repo / path).splitlines() if (repo / path).is_file() else []
		old_lines = _read_text(old_path).splitlines()
		for line in difflib.unified_diff(old_lines, new_lines, lineterm="", n=0):
			if line.startswith("---") or line.startswith("+++"):
				continue
			if line.startswith("-") and _ASSERTION_RE.search(line[1:]):
				findings.append({"file": path, "kind": "removed_or_modified", "line": _sanitize_name(line[1:])})
			elif line.startswith("+") and _SKIP_ADDED_RE.search(line[1:]):
				findings.append({"file": path, "kind": "skip_added", "line": _sanitize_name(line[1:])})
	return findings


def _read_target_file(path: str | Path) -> list[str] | None:
	"""Raw lines of a target file (at most 64 KiB), or None when unreadable."""
	try:
		target = Path(path)
		if target.is_symlink() or not target.is_file() or target.stat().st_size > 65536:
			return None
		return target.read_text(encoding="utf-8", errors="replace").splitlines()
	except OSError:
		return None


def _parse_targets(lines: list[str], repo: Path, label: str) -> tuple[list[tuple[str, str, str]], list[dict]]:
	"""((target, path, name) per valid target, unverified items).

	A target is ``path[::name]``: a safe relative path of a regular,
	non-symlink file inside ``repo``. Blank and ``#`` lines are skipped; after
	MAX_EXPLICIT_TARGETS targets the rest are dropped.
	"""
	root = repo.resolve()
	targets: list[tuple[str, str, str]] = []
	unverified: list[dict] = []
	seen: set[str] = set()
	count = 0
	for raw in lines:
		line = raw.strip()
		if not line or line.startswith("#") or line in seen:
			continue
		if count >= MAX_EXPLICIT_TARGETS:
			unverified.append({"item": label, "reason": "too_many_targets"})
			break
		count += 1
		seen.add(line)
		rel, sep, name = line.partition("::")
		item = _sanitize_name(line)
		if (not _TARGET_PATH_RE.match(rel) or rel.startswith("/") or any(part in ("", ".", "..") for part in rel.split("/"))
				or (sep and not _TARGET_NAME_RE.match(name))):
			unverified.append({"item": item, "reason": "tests_file_invalid"})
			continue
		full = repo / rel
		if not full.exists() and not full.is_symlink():
			unverified.append({"item": item, "reason": "tests_file_missing"})
			continue
		if full.is_symlink() or not full.is_file() or not _inside(full, root) or full.resolve() != root / rel:
			unverified.append({"item": item, "reason": "tests_file_invalid"})
			continue
		targets.append((line, rel, name))
	return targets, unverified


def _merge_explicit_tests(selection: dict, targets: list[tuple[str, str, str]]) -> dict:
	"""Add explicit targets to selection["affected_tests"] (no select_tests).

	Names of one path are unioned; a whole-file target, or a path already
	selected as a whole file, runs the whole file.
	"""
	affected = selection.setdefault("affected_tests", [])
	by_path = {entry.get("path"): entry for entry in affected if isinstance(entry, dict)}
	wanted: dict[str, list[str] | None] = {}
	for _target, path, name in targets:
		if not name:
			wanted[path] = None
		elif path not in wanted:
			wanted[path] = [name]
		elif wanted[path] is not None and name not in wanted[path]:
			wanted[path].append(name)
	for path, names in wanted.items():
		entry = by_path.get(path)
		if entry is None:
			entry = {"path": path, "reasons": ["explicit"]}
			if names:
				entry["functions"] = list(names)
			affected.append(entry)
			by_path[path] = entry
			continue
		reasons = entry.setdefault("reasons", [])
		if "explicit" not in reasons:
			reasons.append("explicit")
		existing = entry.get("functions")
		if not existing or names is None:
			entry.pop("functions", None)
		else:
			entry["functions"] = list(existing) + [n for n in names if n not in existing]
	return selection


def _name_failed(name: str, path: str, failing: list[str]) -> bool:
	for failed in failing:
		bare = re.sub(r"\[.*\]$", "", failed)
		for candidate in (failed, bare):
			if candidate == name or candidate == f"{path}::{name}" or candidate.endswith("::" + name):
				return True
	return False


def _target_status(unit_results: list[dict], path: str, name: str) -> str:
	"""pass | fail | unverified for one explicit target on one tree."""
	by_id = {r.get("id"): r for r in unit_results if r.get("kind") == "test"}
	unit = by_id.get(path) or by_id.get("prepush_test_command")
	if unit is None:
		return "unverified"
	status = unit.get("status")
	if status == "pass":
		return "pass"
	if status != "fail":
		return "unverified"
	failing = failing_names(unit.get("tail", ""))
	if name and failing and not _name_failed(name, path, failing):
		return "pass"
	return "fail"


def _baseline_target_statuses(
	repo: Path,
	baseline: Path | None,
	targets: list[tuple[str, str, str]],
	deadline: float,
	shards: int,
) -> dict[str, dict]:
	"""{target: {"base": ..., "base_reason"?: ...}} for red-on-base targets."""
	out: dict[str, dict] = {}
	if baseline is None or not baseline.is_dir():
		return {target: {"base": "unverified"} for target, _path, _name in targets}
	present: list[tuple[str, str, str]] = []
	for target, path, name in targets:
		base_file = baseline / path
		if base_file.is_symlink() or not base_file.is_file():
			out[target] = {"base": "not_run", "base_reason": "absent_on_base"}
		else:
			present.append((target, path, name))
	if present:
		base_selection = _merge_explicit_tests({"affected_tests": []}, present)
		units, _unverified = plan_units(repo, base_selection)
		units = [unit for unit in units if unit.get("kind") == "test"]
		# The caller passes the floored deadline it gave classify_baseline (one
		# BASELINE_MIN_SECS window); past it these targets are "unverified".
		reran = run_units(units, baseline, deadline, shards) if units else []
		for target, path, name in present:
			out[target] = {"base": _target_status(reran, path, name)}
	return out


def _resolve_hard_end(timeout_minutes: int, budget_start: float) -> tuple[float, str]:
	"""(monotonic hard end, source) every gate deadline is capped at (issue #11635).

	The derived end is ``budget_start + timeout_minutes * 60 +
	WRAPPER_GRACE_SECS - RESULT_WRITE_MARGIN_SECS``. When WALL_END_ENV holds an
	epoch second (digits only, at most 12), the wall it names minus
	RESULT_WRITE_MARGIN_SECS is used too and the earlier end wins (source
	``wall_end``). Any other non-empty value is ignored with a warning; an
	unset or empty value keeps the derived end (source ``budget``). A wall
	that already passed is honoured: every unit then times out (unverified).
	"""
	derived = budget_start + timeout_minutes * 60 + WRAPPER_GRACE_SECS - RESULT_WRITE_MARGIN_SECS
	raw = os.environ.get(WALL_END_ENV, "").strip()
	if not raw:
		return derived, "budget"
	if not _WALL_END_RE.match(raw):
		log(phase="deadline", outcome="warning", reason="wall_end_invalid")
		return derived, "budget"
	explicit = time.monotonic() + (int(raw) - time.time()) - RESULT_WRITE_MARGIN_SECS
	if explicit < derived:
		return explicit, "wall_end"
	return derived, "budget"


def run_gate(
	repo: Path,
	selection: dict,
	baseline: Path | None = None,
	timeout_minutes: int | None = None,
	shards: int | None = None,
	explicit_tests: list[str] | None = None,
	expect_baseline_fail: list[str] | None = None,
	*,
	budget_start: float | None = None,
	hard_end_resolved: tuple[float, str] | None = None,
) -> dict:
	repo = repo.resolve()
	timeout_minutes = timeout_minutes or _int_env("PREPUSH_TEST_GATE_TIMEOUT_MINUTES", DEFAULT_TIMEOUT_MINUTES, 1, 360)
	shards = shards or _int_env("PREPUSH_TEST_GATE_SHARDS", DEFAULT_SHARDS, 1, 64)
	start = time.monotonic()
	# `budget_start` (main(): before selection) makes selection time count
	# against the derived hard end; callers without it start the clock here.
	# `hard_end_resolved` (issue #12219): main() resolves the hard end once,
	# before selection, and passes it here so both use the same end.
	if hard_end_resolved is not None:
		hard_end, hard_end_source = hard_end_resolved
	else:
		hard_end, hard_end_source = _resolve_hard_end(timeout_minutes, budget_start if budget_start is not None else start)
	deadline = min(start + timeout_minutes * 60, hard_end)
	# Validated `run --tests-only` lines (tests_file_selection; absent otherwise).
	listed_tests = selection.get("tests_file_targets")
	acceptance_requested = explicit_tests is not None or expect_baseline_fail is not None or listed_tests is not None
	selected_count = len(selection.get("affected_tests", []))
	target_unverified: list[dict] = []
	head_targets: list[tuple[str, str, str]] = []
	base_targets: list[tuple[str, str, str]] = []
	if acceptance_requested:
		head_targets, target_unverified = _parse_targets(list(explicit_tests or []), repo, "tests_file")
		base_targets, base_unverified = _parse_targets(list(expect_baseline_fail or []), repo, "expect_baseline_fail_file")
		known = {target for target, _path, _name in head_targets}
		head_targets += [t for t in base_targets if t[0] not in known]
		target_unverified += [u for u in base_unverified if u not in target_unverified]
		selection = _merge_explicit_tests(selection, head_targets)
		# `run --tests-only` lines are the selection already and were validated
		# by parse_tests_file: they are only scored here, never re-parsed, so a
		# rejected line is reported once, by line number, without its text.
		known = {target for target, _path, _name in head_targets}
		for line in (listed_tests or [])[:MAX_EXPLICIT_TARGETS]:
			if line not in known:
				path, _sep, name = line.partition("::")
				head_targets.append((line, path, name))
				known.add(line)
	units, unverified = plan_units(repo, selection)
	# Lines of a `run --tests-only` list that were not run (absent otherwise).
	unverified = [*selection.get("tests_file_rejected", []), *target_unverified, *unverified]
	results = run_units(units, repo, deadline, shards)
	ran = [r for r in results if r.get("status") in ("pass", "fail")]
	timeout_direct: list[str] = []
	for r in results:
		if r.get("status") == "timeout":
			unverified.append({"item": r["id"], "reason": "timeout"})
			if r.get("direct_test") is True:
				# A separate entry (issue #12368): the host summary steps keep
				# only `item`, `reason` and `names` of each unverified entry.
				unverified.append({"item": r["id"], "reason": "timeout_direct"})
				timeout_direct.append(r["id"])
		elif r.get("status") == "error":
			unverified.append({"item": r["id"], "reason": r.get("reason", "command_unavailable")})
	failed = [r for r in results if r.get("status") == "fail"]
	# The baseline re-run gets at least BASELINE_MIN_SECS even when the main
	# run used the whole budget, so a late failure can still be confirmed as
	# inherited (the container wrapper allows 240 s past the budget, #11785).
	# One floored deadline shared with the done-check re-run and the head
	# re-run below (issue #12801), so all three re-runs stay inside one
	# BASELINE_MIN_SECS window. The floor is
	# capped at the hard end (the wrapper's wall minus the result-write
	# margin, issue #11635): a re-run cut there is baseline_timeout
	# (unverified), and result.json is still written before the wall.
	floored = max(deadline, time.monotonic() + BASELINE_MIN_SECS)
	baseline_deadline = min(floored, hard_end)
	log(phase="deadline", source=hard_end_source, budget_secs=timeout_minutes * 60,
		hard_end_secs=round(hard_end - start, 1), baseline_capped="true" if floored > hard_end else "false")
	pr_caused, inherited = classify_baseline(failed, baseline, baseline_deadline, shards, repo)
	# A failure whose baseline re-run did not finish is unverified, not caused
	# by the change: a slow test that fails on both trees would otherwise
	# trigger a repair turn and a second full gate run (release v1.40.3).
	# A unit whose failing names could not be compared (issue #10249) is
	# unverified too, never inherited and never blamed on the change.
	baseline_unfinished = [r for r in pr_caused if r.get("baseline_status") in ("timeout", "error", "names_unreadable", "tmp_unavailable")]
	if baseline_unfinished:
		pr_caused = [r for r in pr_caused if r not in baseline_unfinished]
		for r in baseline_unfinished:
			# Keep the PR-side failing test names (not the tail) for diagnosis.
			entry = {"item": r["id"], "reason": f"baseline_{r['baseline_status']}", "names": failing_names(r.get("tail", ""))}
			if r.get("baseline_status") == "names_unreadable":
				entry["names"] = _unit_failing_set(r)[:MAX_PARSED_NAMES]
				if not entry["names"] and r.get("fail_line_compare"):
					# Inventory parity: the change's `FAIL:` lines, for diagnosis.
					entry["names"] = _fail_line_names(_fail_lines_without_root(_unit_fail_lines(r), repo))[:10]
				entry["first_failure"] = r.get("baseline_first_failure", "")
			unverified.append(entry)
	# A hard end inside assertion_diff (issue #12219) keeps the test results
	# already collected: failures the change caused stay reported, and a run
	# without any is unverified.
	try:
		changed_assertions = assertion_diff(repo, baseline, selection.get("changed_files", [])) if baseline is not None and baseline.is_dir() else []
	except HardEndReached:
		changed_assertions = []
		unverified.append({"item": "assertion_diff", "reason": "hard_end_reached"})
	acceptance: dict[str, dict] = {}
	if acceptance_requested:
		# A base result is scored only when the head run passed, so skip the
		# baseline re-run for red-on-base targets that already fail on head.
		base_targets = [t for t in base_targets if _target_status(results, t[1], t[2]) == "pass"]
		# A hard end while planning this re-run (issue #12219) keeps the
		# results already collected, like assertion_diff above; the base side
		# of these targets is unverified.
		try:
			base_statuses = _baseline_target_statuses(repo, baseline, base_targets, baseline_deadline, shards) if base_targets else {}
		except HardEndReached:
			# Only plan_units on a baseline directory raises here, so targets
			# absent on base keep the detail _baseline_target_statuses gives them.
			base_statuses = {target: {"base": "not_run", "base_reason": "absent_on_base"}
				if (baseline / path).is_symlink() or not (baseline / path).is_file() else {"base": "unverified"}
				for target, path, _name in base_targets}
			unverified.append({"item": "plan_units", "reason": "hard_end_reached"})
		for target, path, name in head_targets:
			entry = {"head": _target_status(results, path, name), "base": "not_run"}
			entry.update(base_statuses.get(target, {}))
			acceptance[target] = entry
	# One re-run on the change's tree of the units still blamed on it (issue
	# #12801), inside the same baseline_deadline: a unit that passes is
	# unverified (head_rerun_pass), anything else keeps today's result. It
	# runs after the done-check re-run above, so that re-run keeps first use
	# of the shared BASELINE_MIN_SECS window.
	if head_rerun_enabled():
		pr_caused, head_rerun_entries = rerun_caused_on_head(pr_caused, repo, baseline_deadline, shards)
		unverified.extend(head_rerun_entries)
	else:
		head_rerun_skipped = _head_rerun_candidates(pr_caused)
		if head_rerun_skipped:
			log(phase="head_rerun", outcome="disabled", units=len(head_rerun_skipped))
	if pr_caused:
		status = "fail"
	elif not units and not unverified:
		status = "skipped"
	elif unverified:
		status = "unverified"
	else:
		status = "pass"
	result = {
		"schema": RESULT_SCHEMA,
		"status": status,
		"ran": [r["id"] for r in ran],
		# `names` of a unit red on both trees holds only the names this change
		# made red (issue #10249); `tail` stays the change's output for repair.
		"failures": [{"test": r["id"], "file": r.get("file"), "names": r.get("new_names") or failing_names(r.get("tail", "")), "tail": r.get("tail", ""),
			**({"baseline_names": r["baseline_names"]} if "baseline_names" in r else {})} for r in pr_caused],
		"inherited": [{"test": r["id"], "file": r.get("file"), "names": failing_names(r.get("tail", "")),
			"error_names": error_node_names(r.get("tail", "")),
			**({"first_failure": r["baseline_first_failure"]} if "baseline_first_failure" in r else {})} for r in inherited],
		"unverified": unverified,
		"changed_assertions": changed_assertions,
		"selected": selected_count,
		"elapsed_secs": round(time.monotonic() - start, 2),
	}
	if acceptance_requested:
		result["acceptance"] = acceptance
	# Units the spent budget never started, and the ranks left unfinished
	# (issue #11935); additive fields.
	result["not_run"] = sum(1 for r in results if r.get("not_started") is True)
	# Direct tests that timed out (issue #12368); additive field.
	result["timeout_direct"] = sorted(timeout_direct)
	if selection.get("ranked"):
		result["unfinished_ranks"] = sorted({r["rank"] for r in results if r.get("status") in ("timeout", "error") and r.get("rank") in (0, 1, 2)})
	# Files run as a subset of their test functions (issue #12238); the key is
	# added only when there is one, so other results stay byte-identical.
	# Only units that ran to a result count: a unit that timed out, errored,
	# never started or whose baseline re-run did not finish is listed as
	# unverified instead, and so is a unit that passed its head re-run
	# (head_rerun_pass, issue #12801).
	subsets = [
		{"path": unit.get("file"), "run": unit["subset"].get("run"), "total": unit["subset"].get("total"), "reason": unit["subset"].get("reason")}
		for unit in ran if isinstance(unit.get("subset"), dict)
		and unit.get("baseline_status") not in ("timeout", "error", "names_unreadable")
		and unit.get("head_rerun_status") != "pass"
	]
	if subsets:
		result["subsets"] = subsets
	# The `timeout_direct` markers are counted on their own, not in `unverified=`.
	log(phase="run", outcome=status, selected=result["selected"], ran=len(ran), failures=len(pr_caused), inherited=len(inherited),
		unverified=len(unverified) - len(timeout_direct), not_run=result["not_run"], timeout_direct=len(timeout_direct))
	return result


def _neutralise(text: str) -> str:
	return "\n".join((" " + line) if line.lstrip().startswith("::") else line for line in text.splitlines())


# Static and registry checks listed one by one in the summary (issue #12199),
# static first, then registry.
SUMMARY_CHECK_IDS = ("ruff", "shellcheck", INVENTORY_GUARD, WIRING_GUARD, LIVE_PARITY_GUARD, SIZE_GUARD, "generate-check", "assemble_agents")


def _summary_check_lines(result: dict) -> list[str]:
	"""One line per static or registry check in the result, with its outcome.

	Reads only `failures`, `unverified`, `inherited` and `ran`, the fields the
	host summary steps keep. A planned check the spent budget never started is
	in `unverified` with reason `timeout`, so it is listed too.
	"""
	def ids(key: str, field: str) -> list[str]:
		values = result.get(key) or []
		if not isinstance(values, list):
			return []
		if field:
			return [str(v.get(field)) for v in values if isinstance(v, dict)]
		return [str(v) for v in values if isinstance(v, str)]

	failed = set(ids("failures", "test"))
	inherited = set(ids("inherited", "test"))
	ran = set(ids("ran", ""))
	unverified: dict[str, str] = {}
	for u in result.get("unverified") or []:
		if isinstance(u, dict) and str(u.get("item")) not in unverified:
			unverified[str(u.get("item"))] = str(u.get("reason"))
	lines: list[str] = []
	for check in SUMMARY_CHECK_IDS:
		if check in failed:
			outcome = "failed (caused by this change)"
		elif check in unverified:
			reason = unverified[check]
			outcome = "not finished (timed out or not started; budget spent)" if reason == "timeout" else f"unverified ({_sanitize_name(reason)})"
		elif check in inherited:
			outcome = "failed on the merge-base too (inherited)"
		elif check in ran:
			outcome = "passed"
		else:
			continue
		lines.append(f"- `{_sanitize_name(check)}`: {outcome}")
	return lines


def write_summary(result: dict) -> str:
	# `timeout_direct` entries mark a timed-out entry already counted as
	# `timeout`, so the count leaves them out (issue #12368).
	unverified_entries = result.get("unverified") or []
	direct_timeouts = sum(1 for u in unverified_entries if isinstance(u, dict) and u.get("reason") == "timeout_direct")
	lines = [
		"## Pre-push test gate",
		"",
		f"- Status: **{result.get('status', 'unverified')}**",
		f"- Tests and checks run: {len(result.get('ran', []))} (selected test files: {result.get('selected', 0)})",
		f"- Failures caused by this change: {len(result.get('failures', []))}",
		f"- Inherited failures (also failing on the merge-base): {len(result.get('inherited', []))}",
		f"- Unverified: {len(unverified_entries) - direct_timeouts}",
	]
	# Issue #12238: files that ran as a subset of their test functions.
	subsets = [
		s for s in (result.get("subsets") if isinstance(result.get("subsets"), list) else [])
		if isinstance(s, dict) and isinstance(s.get("path"), str)
		and all(isinstance(s.get(k), int) and not isinstance(s.get(k), bool) for k in ("run", "total"))
	]
	if subsets:
		lines.append(f"- Ran as a subset: {len(subsets)} test file(s) (the full files run in final CI)")
	if direct_timeouts:
		lines.append(f"- Direct tests timed out (this change is unverified): {direct_timeouts}")
	not_run = result.get("not_run")
	if isinstance(not_run, int) and not isinstance(not_run, bool) and not_run > 0:
		lines.append(f"- Not started (budget spent): {not_run}")
	unfinished = result.get("unfinished_ranks")
	if isinstance(unfinished, list):
		ranks = sorted({r for r in unfinished if isinstance(r, int) and not isinstance(r, bool) and r in RANK_LABELS})
		if ranks:
			lines.append("- Ranks not finished: " + ", ".join(f"{r} ({RANK_LABELS[r]})" for r in ranks))
	check_lines = _summary_check_lines(result)
	if check_lines:
		lines += ["", "### Static and registry checks", "", *check_lines]
	for title, key in (("Failures caused by this change", "failures"), ("Inherited failures", "inherited")):
		entries = result.get(key) or []
		if entries:
			lines += ["", f"### {title}", ""]
			for entry in entries:
				names = ", ".join(f"`{_sanitize_name(n)}`" for n in entry.get("names", [])[:10])
				first = entry.get("first_failure") if key == "inherited" else None
				merge_base = f" (merge-base: `{_sanitize_name(first)}`)" if isinstance(first, str) and first.strip() else ""
				lines.append(f"- `{_sanitize_name(str(entry.get('test')))}`" + (f": {names}" if names else "") + merge_base)
	if result.get("unverified"):
		lines += ["", "### Unverified", ""]
		for u in result["unverified"]:
			names = ", ".join(f"`{_sanitize_name(n)}`" for n in [n for n in (u.get("names") or []) if isinstance(n, str)][:10])
			first = u.get("first_failure")
			merge_base = f" (merge-base: `{_sanitize_name(first)}`)" if isinstance(first, str) and first.strip() else ""
			lines.append(f"- `{_sanitize_name(str(u.get('item')))}`: {_sanitize_name(str(u.get('reason')))}" + (f" (failed on this change: {names})" if names else "") + merge_base)
	if subsets:
		lines += ["", "### Ran as a subset", ""]
		labels = {"changed_test": "changed test file", "mentions_change": "mentions a change"}
		for s in subsets:
			label = labels.get(s.get("reason"), "subset") if isinstance(s.get("reason"), str) else "subset"
			lines.append(f"- `{_sanitize_name(s['path'])}`: {s['run']} of {s['total']} test functions ({label})")
	if result.get("changed_assertions"):
		lines += ["", "### Changed pre-existing assertions", ""]
		lines += [f"- `{_sanitize_name(str(a.get('file')))}` ({a.get('kind')}): `{_sanitize_name(str(a.get('line')))}`" for a in result["changed_assertions"]]
	return _neutralise("\n".join(lines)) + "\n"


# ---------------------------------------------------------------------------
# Interactive stamp and hook
# ---------------------------------------------------------------------------

def _toplevel(cwd: Path) -> Path | None:
	proc = _git(cwd, "rev-parse", "--show-toplevel")
	return Path(proc.stdout.strip()).resolve() if proc.returncode == 0 and proc.stdout.strip() else None


def _head(repo: Path) -> str | None:
	proc = _git(repo, "rev-parse", "HEAD")
	value = proc.stdout.strip() if proc.returncode == 0 else ""
	return value if _SHA_RE.match(value) else None


def stamp_path(toplevel: Path, head: str) -> Path:
	digest = hashlib.sha256(str(toplevel).encode("utf-8")).hexdigest()[:16]
	base = Path(os.environ.get("TMPDIR") or "/tmp")
	return base / STAMP_DIR_NAME / digest / f"{head}.json"


def stamp_candidate_paths(toplevel: Path, head: str) -> list[Path]:
	"""Where the hook looks for the stamp of ``head``: ``stamp_path`` first.

	With the Claude Code Bash sandbox on, ``stamp`` runs inside the sandbox,
	where ``TMPDIR`` is the session temp dir (``/tmp/claude-<uid>``, also
	exported as ``CLAUDE_CODE_TMPDIR``), while the PreToolUse hook runs outside
	it with the user temp dir. The same commit's stamp can therefore sit under
	either root, so the hook checks the sandbox roots and ``/tmp`` (``stamp``
	with ``TMPDIR`` unset) after ``stamp_path``. Same digest and file name in
	every root; duplicates are dropped.
	"""
	primary = stamp_path(toplevel, head)
	tail = primary.relative_to(primary.parent.parent.parent)
	roots = [os.environ.get("CLAUDE_CODE_TMPDIR"), os.environ.get("CLAUDE_TMPDIR")]
	if hasattr(os, "getuid"):
		roots.append(f"/tmp/claude-{os.getuid()}")
	roots.append("/tmp")
	paths = [primary]
	seen = {os.path.realpath(primary)}
	for root in roots:
		if not root:
			continue
		candidate = Path(root) / tail
		key = os.path.realpath(candidate)
		if key not in seen:
			seen.add(key)
			paths.append(candidate)
	return paths


def _load_stamp(toplevel: Path, head: str) -> dict | None:
	"""The newest stamp for ``head`` among ``stamp_candidate_paths``, or None.

	A stamp counts only when its ``head`` field equals ``head``. Every
	candidate, ``stamp_path`` included (it sits under the shared ``/tmp`` when
	``TMPDIR`` is unset), must also be a regular file (checked with ``lstat``,
	so a symlink does not count) owned by the current user, so another account
	cannot plant or swap one. The stamp is then read from a handle opened
	with ``O_NOFOLLOW`` and ``O_NONBLOCK`` where available, and only when
	``fstat`` on that handle shows a regular file whose device and inode match
	the ``lstat`` result, so a file swapped in after the ``lstat`` is skipped
	instead of followed or blocked on (issue #10543). A stamp larger than
	``MAX_STAMP_BYTES`` is skipped, and at most that many bytes plus one are
	read, so an oversized file cannot exhaust memory (issue #10630). When several roots hold
	a stamp, the most recently written one wins, so a re-run replaces an older
	result in another root.
	"""
	best: tuple[float, dict] | None = None
	open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
	for index, path in enumerate(stamp_candidate_paths(toplevel, head)):
		try:
			info = os.lstat(path)
		except OSError:
			continue
		if not stat.S_ISREG(info.st_mode):
			continue
		if hasattr(os, "getuid") and info.st_uid != os.getuid():
			continue
		try:
			fd = os.open(path, open_flags)
		except OSError:
			continue
		try:
			opened = os.fstat(fd)
			if (not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)
					or (index and hasattr(os, "getuid") and opened.st_uid != os.getuid())):
				continue
			if opened.st_size > MAX_STAMP_BYTES:
				continue
			with os.fdopen(fd, "rb") as handle:
				fd = -1  # the file object owns the handle and closes it
				data = handle.read(MAX_STAMP_BYTES + 1)
			# Re-checked after the read: the file may have grown since fstat.
			if len(data) > MAX_STAMP_BYTES:
				continue
			stamp = json.loads(data.decode("utf-8"))
		except (OSError, ValueError):
			continue
		finally:
			if fd >= 0:
				os.close(fd)
		if not isinstance(stamp, dict) or stamp.get("head") != head:
			continue
		if best is None or opened.st_mtime > best[0]:
			best = (opened.st_mtime, stamp)
	return best[1] if best else None


def _inside(path: Path, root: Path) -> bool:
	try:
		path.resolve().relative_to(root.resolve())
		return True
	except ValueError:
		return False


def _merge_base(repo: Path) -> str | None:
	for ref in ("origin/HEAD", "origin/main", "origin/master"):
		if _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode != 0:
			continue
		proc = _git(repo, "merge-base", "HEAD", ref)
		value = proc.stdout.strip()
		if proc.returncode == 0 and _SHA_RE.match(value):
			return value
	return None


def export_tree(repo: Path, commit: str, dest: Path) -> None:
	# Stream the archive (a large repository would not fit comfortably in
	# memory) and extract only plain files and directories inside dest.
	extract_kwargs = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
	proc = subprocess.Popen(["git", *GIT_SAFE, "archive", "--format=tar", commit], cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
	try:
		with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
			for member in archive:
				name = PurePosixPath(member.name)
				if name.is_absolute() or ".." in name.parts or not (member.isfile() or member.isdir()):
					continue
				archive.extract(member, dest, **extract_kwargs)
	finally:
		if proc.stdout is not None:
			proc.stdout.close()
		returncode = proc.wait()
	if returncode != 0:
		raise subprocess.CalledProcessError(returncode, "git archive")


def write_stamp(path: Path, payload: dict, toplevel: Path) -> None:
	git_dir_proc = _git(toplevel, "rev-parse", "--absolute-git-dir")
	git_dir = Path(git_dir_proc.stdout.strip()) if git_dir_proc.returncode == 0 and git_dir_proc.stdout.strip() else toplevel / ".git"
	if _inside(path, toplevel) or _inside(path, git_dir):
		raise ValueError("stamp path resolves inside the repository")
	path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
	os.chmod(path.parent, 0o700)
	fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".stamp-", suffix=".json")
	try:
		with os.fdopen(fd, "w", encoding="utf-8") as handle:
			json.dump(payload, handle, indent=2, sort_keys=True)
		os.chmod(tmp, 0o600)
		os.replace(tmp, path)
	except BaseException:
		try:
			os.unlink(tmp)
		except OSError:
			pass
		raise


def cmd_stamp(cwd: Path) -> int:
	toplevel = _toplevel(cwd)
	if toplevel is None:
		print("prepush gate: not inside a git repository", file=sys.stderr)
		return 1
	dirty = _git(toplevel, "status", "--porcelain", "--untracked-files=no")
	if dirty.returncode != 0 or dirty.stdout.strip():
		print("prepush gate: commit or stash tracked changes first; the stamp is keyed to the committed HEAD.", file=sys.stderr)
		return 2
	head = _head(toplevel)
	if head is None:
		print("prepush gate: HEAD does not resolve", file=sys.stderr)
		return 1
	merge_base = _merge_base(toplevel)
	created = datetime.datetime.now(datetime.timezone.utc).isoformat()
	toplevel_hash = hashlib.sha256(str(toplevel).encode("utf-8")).hexdigest()[:16]
	if merge_base is None:
		result = {"schema": RESULT_SCHEMA, "status": "unverified", "ran": [], "failures": [], "inherited": [],
			"unverified": [{"item": "merge_base", "reason": "no_merge_base"}], "changed_assertions": [], "selected": 0, "elapsed_secs": 0}
	else:
		changes, diff_text = changes_from_base(toplevel, merge_base, include_untracked=False)
		selection = select_tests(toplevel, changes, function_names=changed_function_names(diff_text),
			base_reader=_git_base_reader(toplevel, merge_base))
		with tempfile.TemporaryDirectory(prefix="prepush-baseline-") as baseline_dir:
			baseline = Path(baseline_dir)
			try:
				export_tree(toplevel, merge_base, baseline)
			except (OSError, subprocess.CalledProcessError, tarfile.TarError):
				baseline = None  # type: ignore[assignment]
			result = run_gate(toplevel, selection, baseline)
	payload = {**result, "head": head, "merge_base": merge_base, "toplevel_hash": toplevel_hash, "created_at": created}
	path = stamp_path(toplevel, head)
	try:
		write_stamp(path, payload, toplevel)
	except (OSError, ValueError) as exc:
		print(f"prepush gate: could not write the stamp: {exc}", file=sys.stderr)
		return 1
	sys.stdout.write(write_summary(result))
	print(f"Stamp: {path}")
	return 1 if result["status"] == "fail" else 0


def _load_guard_module():
	guard = Path(__file__).resolve().parent / "pr_merge_status_guard.py"
	spec = importlib.util.spec_from_file_location("prepush_pr_merge_status_guard", guard)
	if spec is None or spec.loader is None:
		raise ImportError("guard module unavailable")
	module = importlib.util.module_from_spec(spec)
	sys.modules[spec.name] = module
	try:
		spec.loader.exec_module(module)
	except BaseException:
		sys.modules.pop(spec.name, None)
		raise
	return module


_FALLBACK_PUSH_RE = re.compile(r"(?<![\w-])git\b[^;&|\n]*\bpush\b")
# Stricter shape for a push the guard parser did not recognise (for example
# `command git push`): only global options may sit between `git` and `push`,
# so `git commit -m "push later"` does not match.
_UNPARSED_PUSH_RE = re.compile(r"(?<![\w-])git(?:\s+-[cC]\s+\S+|\s+-\S+)*\s+push\b")
# Quoted shell words (commit messages, PR bodies) are removed before the
# unparsed-push check, so `git commit -m "explain git push"` does not match.
# Heredoc bodies Bash passes on as data (`git commit -F - <<'EOF'`, `cat <<EOF`)
# are removed first with the guard's _strip_data_heredoc_bodies, so a commit
# message that mentions a push does not match either; bodies a shell reads
# (`bash <<'EOF'`) stay in the text. The guard keeps a body only for readers
# it names, so a body run by `$SHELL <<'EOF'`, `"$BASH" <<'EOF'` or
# `python3 - <<'EOF'` would be dropped too: the stripped text is used only
# when every heredoc feeds a reader on _DATA_HEREDOC_READERS, otherwise the
# raw command is checked (over-match rather than miss a push).
_DATA_HEREDOC_READERS = frozenset({"cat", "tee"})
# Git subcommands that read a heredoc as a message, never as shell text.
_DATA_HEREDOC_GIT_SUBCOMMANDS = frozenset({"commit", "tag", "notes"})
_HEREDOC_LINE_OPERATOR_RE = re.compile(r"(?<!<)<<(?!<)")
_HEREDOC_SEGMENT_SPLIT_RE = re.compile(r"&&|\|\||[;|(]")
_ENV_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_QUOTED_WORD_RE = re.compile("'[^']*'|\"(?:\\\\.|[^\"\\\\])*\"")


def _heredocs_feed_only_data_readers(command: str) -> bool:
	"""Whether every `<<` operator in command feeds a known data reader.

	The reader is the first word of the simple command before `<<` on its
	line (after `&&`, `||`, `;`, `|` or `(` and any `NAME=value` words). It
	must be `cat`, `tee`, or `git` with a commit, tag or notes subcommand
	(global options such as `-C dir` allowed). Anything else, including a
	reader named by a variable (`$SHELL`, `"$BASH"`), returns False.
	"""
	for line in command.split("\n"):
		match = _HEREDOC_LINE_OPERATOR_RE.search(line)
		if match is None:
			continue
		segment = _HEREDOC_SEGMENT_SPLIT_RE.split(line[:match.start()])[-1]
		words = [w for w in segment.split() if not _ENV_ASSIGNMENT_RE.match(w)]
		if not words:
			return False
		if words[0] in _DATA_HEREDOC_READERS:
			continue
		if words[0] != "git":
			return False
		rest = words[1:]
		while rest and rest[0].startswith("-"):
			rest = rest[2:] if rest[0] in ("-C", "-c") else rest[1:]
		if not rest or rest[0] not in _DATA_HEREDOC_GIT_SUBCOMMANDS:
			return False
	return True


def detect_pushes(command: str, cwd: str) -> tuple[list[tuple[str, str, str]], str]:
	"""Return ((directory, pushed source ref, note) per push, warning).

	``note`` is empty for a single commit tip, ``bulk:<option>`` for a push
	that publishes several branch tips, and ``non_branch`` for a push that
	publishes tags or other non-branch refs (alone, or next to a branch via
	``--tags``, ``--follow-tags`` or a ``refs/tags/`` refspec), and
	``unresolved`` when the guard could not resolve the push options or
	destination; every note asks.
	"""
	try:
		guard = _load_guard_module()
		invocations = guard._guarded_git_invocations(command, cwd)
	except Exception:  # noqa: BLE001 - fall back to a conservative check
		if _FALLBACK_PUSH_RE.search(command):
			return [(cwd, "HEAD", "")], "prepush gate: could not load pr_merge_status_guard.py; used a conservative push check."
		return [], ""
	pushes: list[tuple[str, str, str]] = []
	for invocation in invocations:
		if getattr(invocation, "subcommand", "") != "push":
			continue
		directory = getattr(invocation, "cwd", None)
		directory = directory if isinstance(directory, str) and os.path.isdir(directory) else cwd
		try:
			# The guard's own refspec parser names each pushed source tip. A
			# bulk target (`--all`, `--mirror`, `--branches`, a pattern) stands
			# for several tips; a push with no tip that deletes nothing
			# publishes tags or other non-branch refs.
			targets = guard._push_targets(invocation, directory)
			# A target warning means the guard could not resolve the push
			# options or destination (an abbreviated or unknown option such
			# as `--follow-tag`) and fell back to HEAD; the published refs
			# are unknown, so ask instead of checking HEAD's stamp.
			unresolved = any(isinstance(getattr(t, "warning", ""), str) and t.warning for t in targets)
			bulk = sorted({t.bulk for t in targets if isinstance(getattr(t, "bulk", ""), str) and t.bulk})
			tips = [t.tip for t in targets if isinstance(getattr(t, "tip", None), str) and t.tip and not getattr(t, "bulk", "")]
			deletes = any(getattr(t, "deletes", "") for t in targets)
		except Exception:  # noqa: BLE001 - unparsable refspecs: pushed refs unknown
			unresolved, bulk, tips, deletes = True, [], [], False
		if unresolved:
			pushes.append((directory, "", "unresolved"))
			continue
		pushes.extend((directory, tip, "") for tip in tips)
		pushes.extend((directory, "HEAD", f"bulk:{option}") for option in bulk)
		# _push_targets drops tag and other non-branch refspecs (and `--tags`),
		# so a push that mixes them with a branch must still ask: the tag can
		# point at a commit the branch stamp does not cover.
		arguments = [a for a in getattr(invocation, "arguments", []) if isinstance(a, str)]
		mixed_non_branch = any(a in ("--tags", "--tag", "--ta", "--follow-tags") for a in arguments) or any(
			not a.startswith("-") and (d := a.removeprefix("+").split(":", 1)[-1]).startswith("refs/") and not d.startswith("refs/heads/")
			for a in arguments
		)
		if (not tips and not bulk and not deletes) or (tips and mixed_non_branch):
			pushes.append((directory, "", "non_branch"))
	if not pushes and not any(getattr(i, "subcommand", "") == "push" for i in invocations):
		try:
			unparsed_push_text = guard._strip_data_heredoc_bodies(command)
		except Exception:  # noqa: BLE001 - keep the raw text: over-match rather than miss a push
			unparsed_push_text = command
		if not isinstance(unparsed_push_text, str) or not _heredocs_feed_only_data_readers(command):
			unparsed_push_text = command
		if _UNPARSED_PUSH_RE.search(_QUOTED_WORD_RE.sub("''", unparsed_push_text)):
			return [(cwd, "HEAD", "")], ""
	return pushes, ""


def _resolve_commit(repo: Path, ref: str) -> str | None:
	if not ref or ref.startswith("-"):
		return None
	proc = _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
	value = proc.stdout.strip() if proc.returncode == 0 else ""
	return value if _SHA_RE.match(value) else None


def _emit(ask_reason: str = "", system_message: str = "", decision: str = "ask") -> None:
	response: dict = {}
	if decision == DECISION_CONTEXT_ONLY:
		# No permission decision: the push goes through the normal permission
		# flow, the session gets the reason as context and the user sees it.
		if ask_reason:
			response["hookSpecificOutput"] = {"hookEventName": "PreToolUse", "additionalContext": ask_reason}
			system_message = "\n\n".join(part for part in (f"prepush gate: {ask_reason}", system_message) if part)
		if system_message:
			response["systemMessage"] = system_message
		if response:
			print(json.dumps(response))
		return
	if system_message:
		response["systemMessage"] = system_message
	if ask_reason:
		response["hookSpecificOutput"] = {
			"hookEventName": "PreToolUse",
			"permissionDecision": decision,
			"permissionDecisionReason": ask_reason,
		}
	if response:
		print(json.dumps(response))


def _hook_findings(payload: object) -> tuple[list[tuple[str, str]], str]:
	"""([(finding kind, reason)], system message); no findings means no decision.

	The kind is FINDING_MISSING_STAMP when the session can clear the finding
	itself by running the stamp, FINDING_UNRESOLVED_REF when the pushed branch
	does not resolve yet (the session clears it by splitting the command),
	FINDING_STAMP_FAILURES when the stamp records failures (never holds the
	push), and FINDING_NEEDS_HUMAN otherwise.
	"""
	if not isinstance(payload, dict):
		return [], "prepush gate: hook payload is not a JSON object; push not checked."
	if payload.get("tool_name") != "Bash" or gate_disabled():
		return [], ""
	tool_input = payload.get("tool_input")
	command = tool_input.get("command") if isinstance(tool_input, dict) else None
	if not isinstance(command, str) or not command.strip():
		return [], ""
	cwd = payload.get("cwd")
	if not isinstance(cwd, str) or not os.path.isdir(cwd):
		cwd = os.getcwd()
	pushes, warning = detect_pushes(command, cwd)
	if not pushes:
		return [], warning
	reasons: list[tuple[str, str]] = []
	for directory, ref, note in dict.fromkeys(pushes):
		toplevel = _toplevel(Path(directory))
		if toplevel is None:
			continue
		if note.startswith("bulk:"):
			reasons.append((
				FINDING_NEEDS_HUMAN,
				(
					f"This push ({_sanitize_name(note[5:])}) publishes several branch tips in {toplevel}; a pre-push test "
					f"stamp covers one commit. Push each branch by name after running `{STAMP_COMMAND}` on it, or confirm to push anyway."
				),
			))
			continue
		if note == "unresolved":
			reasons.append((
				FINDING_NEEDS_HUMAN,
				(
					f"Could not resolve which refs this push publishes in {toplevel} (unrecognised push options or "
					f"destination), so its pre-push test stamp cannot be checked. Run `{STAMP_COMMAND}` on the pushed "
					"commit and push with full option names, or confirm to push anyway."
				),
			))
			continue
		if note == "non_branch":
			reasons.append((
				FINDING_NEEDS_HUMAN,
				(
					f"This push publishes tags or other non-branch refs in {toplevel}, whose commits the pre-push test "
					f"stamp check cannot map. Check out the tagged commit and run `{STAMP_COMMAND}`, or confirm to push anyway."
				),
			))
			continue
		head = _resolve_commit(toplevel, ref)
		if head is None:
			reasons.append((
				FINDING_UNRESOLVED_REF,
				(
					f"Could not resolve the pushed ref `{_sanitize_name(ref)}` in {toplevel} to a commit, so its pre-push "
					f"test stamp cannot be checked. Check out that commit, run `{STAMP_COMMAND}`, or confirm to push anyway."
				),
			))
			continue
		stamp = _load_stamp(toplevel, head)
		if stamp is None:
			reasons.append((
				FINDING_MISSING_STAMP,
				(
					f"No pre-push test stamp for {head[:12]} (pushed ref `{_sanitize_name(ref)}`) in {toplevel}. Check out that commit "
					f"and run `{STAMP_COMMAND}` after committing, fix failures this change caused, then push. "
					+ GATE_OFF_HINT
				),
			))
			continue
		status = stamp.get("status")
		# A non-string status (list, object) is unhashable; treat it as missing.
		if not isinstance(status, str):
			status = None
		if status in PASSING_STAMP_STATUSES:
			continue
		if status != "fail":
			# A stamp with a missing or unknown status records no gate result,
			# so it holds the push like before instead of passing as failures.
			reasons.append((
				FINDING_NEEDS_HUMAN,
				(
					f"The pre-push test stamp for {head[:12]} has no valid status, so it records no gate result. "
					f"Run `{STAMP_COMMAND}` again, or confirm to push anyway."
				),
			))
			continue
		failures = stamp.get("failures") if isinstance(stamp.get("failures"), list) else []
		listed = ", ".join(_sanitize_name(str(f.get("test"))) for f in failures[:MAX_HOOK_FAILURES_LISTED] if isinstance(f, dict))
		reasons.append((
			FINDING_STAMP_FAILURES,
			(
				f"The pre-push test stamp for {head[:12]} records {len(failures)} failure(s) this change caused"
				+ (f": {listed}" if listed else "") + "." + STAMP_FAILURES_NOT_HELD + " Fix them and push again, "
				"or tell the user why they are not this change's to fix."
			),
		))
	return reasons, warning


def evaluate_hook(payload: object) -> tuple[str, str]:
	"""(ask reason, system message); both empty means no decision."""
	findings, warning = _hook_findings(payload)
	return "\n\n".join(reason for _kind, reason in findings), warning


def is_auto_permission_mode(payload: object) -> bool:
	return isinstance(payload, dict) and payload.get("permission_mode") == AUTO_PERMISSION_MODE


def hook_decision(payload: object) -> tuple[str, str, str]:
	"""(decision, reason, system message); an empty reason means no decision.

	A stamp that records failures never holds the push: alone it returns
	DECISION_CONTEXT_ONLY, which tells the session and the user about the
	failures without a permission decision.

	Outside Auto mode every other finding asks, as before. In Auto mode a push whose
	only findings are missing stamps or not-yet-created pushed branches is
	denied: a hook "ask" still forces a
	human prompt in Auto mode, while a deny runs nothing and hands the reason
	back to the session, which can run the stamp itself and push again. A push
	whose commits the hook cannot map (bulk, tag or unparsed pushes) still
	asks, because only a person can decide to push anyway.
	"""
	all_findings, warning = _hook_findings(payload)
	if not all_findings:
		return "", "", warning
	# A failing stamp never holds a push on its own (DECISION_CONTEXT_ONLY);
	# next to another finding its text rides along in that finding's reason.
	findings = [(kind, text) for kind, text in all_findings if kind != FINDING_STAMP_FAILURES]
	reason = "\n\n".join(text for _kind, text in all_findings)
	if not findings:
		return DECISION_CONTEXT_ONLY, reason, warning
	# Another finding holds (or stops) the push, so do not say it was not held.
	reason = reason.replace(STAMP_FAILURES_NOT_HELD, "")
	if is_auto_permission_mode(payload) and all(kind in SESSION_FIXABLE_FINDINGS for kind, _text in findings):
		return "deny", (
			reason.replace(" " + GATE_OFF_HINT, "") + "\n\nAuto mode: nothing ran (any branch or commit in this command was not "
			"created either). Create the branch and commit first in their own command, run "
			f"`{STAMP_COMMAND}`, fix failures it reports that this change caused, then run the push again as its "
			"own plain command (`git push -u origin <branch>`). If the stamp cannot be written, stop and tell the user."
		), warning
	return "ask", reason, warning


def cmd_hook(raw: str) -> int:
	try:
		payload = json.loads(raw) if raw.strip() else {}
	except ValueError:
		_emit(system_message="prepush gate: hook payload is not valid JSON; push not checked.")
		return 0
	try:
		decision, reason, message = hook_decision(payload)
	except Exception as exc:  # noqa: BLE001 - the hook fails open
		_emit(system_message=f"prepush gate: internal error ({type(exc).__name__}); push not checked.")
		return 0
	_emit(reason, message, decision or "ask")
	return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _read_diff_file(path: str | Path, label: str = "diff_file") -> str | None:
	"""Text of a `--diff-file` (at most MAX_DIFF_FILE_BYTES), or None (issue #11785).

	A missing path, a symlink or a non-regular file, a file over the cap and a
	read error each log a warning and return None, so the caller keeps the
	selection it made without the file. Neither the path nor the content is
	logged. `label` names the log phase and the reason prefix
	(`round_diff_file` for `--round-diff-file`, issue #11935).
	"""
	try:
		target = Path(path)
		if target.is_symlink() or not target.is_file():
			log(phase=label, outcome="warning", reason=f"{label}_missing")
			return None
		if target.stat().st_size > MAX_DIFF_FILE_BYTES:
			log(phase=label, outcome="warning", reason=f"{label}_too_large")
			return None
		with open(target, "rb") as handle:
			data = handle.read(MAX_DIFF_FILE_BYTES + 1)
	except OSError:
		log(phase=label, outcome="warning", reason=f"{label}_unreadable")
		return None
	# Re-checked after the read: the file may have grown since stat.
	if len(data) > MAX_DIFF_FILE_BYTES:
		log(phase=label, outcome="warning", reason=f"{label}_too_large")
		return None
	return data.decode("utf-8", errors="replace")


def _round_changed_paths(diff_text: str) -> set[str]:
	"""Paths named by the `--- a/<p>` / `+++ b/<p>` headers of a unified diff (issue #11935).

	`/dev/null` and quoted paths (git quotes unusual characters) are skipped.
	The paths are compared as strings only, never opened.
	"""
	paths: set[str] = set()
	for line in diff_text.splitlines():
		if line.startswith("--- a/") or line.startswith("+++ b/"):
			path = line[6:].rstrip("\t\r")
			if path and not path.startswith('"'):
				paths.add(path)
	return paths


def _round_code_hunks(diff_text: str) -> str:
	"""The round diff without the hunks of data and doc files (issue #11935).

	A file section starts at `diff --git`; its path comes from the `+++ b/<p>`
	header (or `--- a/<p>` for a deletion) right after the `--- ` line. Lines of
	a file whose suffix is in RANK_NON_CODE_SUFFIXES are dropped, so their hunk
	headers never become rank-1 names; every other line is kept as it is.
	"""
	kept: list[str] = []
	path = ""
	previous = ""
	for line in diff_text.splitlines():
		if line.startswith("diff --git "):
			path = ""
		elif line.startswith("+++ ") and previous.startswith("--- "):
			# Git quotes unusual paths (`+++ "b/docs/my note.md"`): drop one
			# pair of quotes so the suffix still filters; escapes stay as is.
			new, old = (h.rstrip("\t\r") for h in (line[4:], previous[4:]))
			new, old = (h[1:-1] if len(h) >= 2 and h[0] == h[-1] == '"' else h for h in (new, old))
			path = new[2:] if new.startswith("b/") else old[2:] if old.startswith("a/") else ""
		previous = line
		if PurePosixPath(path.rstrip("\t\r")).suffix.lower() in RANK_NON_CODE_SUFFIXES:
			continue
		kept.append(line)
	return "\n".join(kept)


def _text_names_any(text: str, word_res: list[re.Pattern[str]]) -> bool:
	return any(w.search(text) for w in word_res)


def rank_selection(repo: Path, selection: dict, round_diff_text: str) -> dict:
	"""Give each selected test a run-order rank from the current round's diff (issue #11935).

	0: a test file changed in this round, or one matched by name to a file
	changed in this round; 1: its text names a function changed in this round
	(language keywords excluded); 2: everything else. Only `rank` keys and
	`ranked` are set: no entry is added or dropped and `functions` / `reasons`
	are left as they are, so the selected set never changes. plan_units sorts
	by the rank and keeps the order inside each rank.
	"""
	names = sorted(n for n in changed_function_names(_round_code_hunks(round_diff_text)) - RANK_STOP_WORDS if n)
	round_paths = _round_changed_paths(round_diff_text)
	round_sources = [p for p in round_paths if not is_test_file(p)]
	word_res = [re.compile(rf"(?<![A-Za-z0-9_]){re.escape(n)}(?![A-Za-z0-9_])") for n in names]
	counts = {0: 0, 1: 0, 2: 0}
	for entry in selection.get("affected_tests", []):
		if not isinstance(entry, dict):
			continue
		path = str(entry.get("path") or "")
		if (path in round_paths and is_test_file(path)) or any(_naming_matches(source, path) for source in round_sources):
			rank = 0
		elif word_res and _text_names_any(_read_text(repo / path), word_res):
			# The file is read once per entry, not once per name.
			rank = 1
		else:
			rank = 2
		entry["rank"] = rank
		counts[rank] += 1
	selection["ranked"] = True
	log(phase="rank", outcome="loaded", function_names=len(names), rank0=counts[0], rank1=counts[1], rank2=counts[2])
	return selection


def _selection_from_args(args: argparse.Namespace) -> dict:
	repo = Path(args.repo_root).resolve()
	if args.base:
		changes, diff_text = changes_from_base(repo, args.base)
		# Issue #12238: the merge-base copy of a changed large test file comes
		# from git; an unresolved merge base keeps the whole file.
		git_reader = None
		if not str(args.base).startswith("-"):
			merge_base_proc = _git(repo, "merge-base", args.base, "HEAD")
			merge_base_sha = merge_base_proc.stdout.strip()
			if merge_base_proc.returncode == 0 and _SHA_RE.match(merge_base_sha):
				git_reader = _git_base_reader(repo, merge_base_sha)
		return select_tests(repo, changes, function_names=changed_function_names(diff_text), base_reader=git_reader)
	source = args.paths_file or args.changed_files_file
	lines = Path(source).read_text(encoding="utf-8").splitlines()
	# Issue #12238: `run --baseline-tree` (the exported merge-base tree the
	# wrapper mounts) gives rule 6 the merge-base copy of a changed large test
	# file. `select` has no such option and `--paths-file` (planned changes)
	# has no merge base, so both keep the whole file.
	tree_reader = None
	baseline_tree = getattr(args, "baseline_tree", None)
	if baseline_tree and args.changed_files_file and not args.paths_file and Path(baseline_tree).is_dir():
		tree_reader = _tree_base_reader(Path(baseline_tree))
	# `--diff-file` (issue #11785) gives rule 6 the changed function names when
	# the change comes as a file list; `--paths-file` (planned changes) and
	# `--base` (names from git) ignore it. An unusable file keeps today's call.
	selection: dict | None = None
	diff_file = getattr(args, "diff_file", None)
	if diff_file and args.changed_files_file and not args.paths_file:
		diff_text = _read_diff_file(diff_file)
		if diff_text is not None:
			names = changed_function_names(diff_text)
			log(phase="diff_file", outcome="loaded", function_names=len(names))
			selection = select_tests(repo, parse_changes(lines), function_names=names, base_reader=tree_reader)
	if selection is None:
		selection = select_tests(repo, parse_changes(lines), planned=bool(args.paths_file), base_reader=tree_reader)
	# `--round-diff-file` (issue #11935): the worktree's diff against HEAD,
	# i.e. what this round changed, orders the selected tests (rank_selection).
	# Same scope as `--diff-file`; an unusable or empty file keeps today's order.
	round_diff_file = getattr(args, "round_diff_file", None)
	if round_diff_file and args.changed_files_file and not args.paths_file:
		round_text = _read_diff_file(round_diff_file, label="round_diff_file")
		if round_text:
			return rank_selection(repo, selection, round_text)
	return selection


def _tests_file_path_reason(repo: Path, path: str) -> str:
	"""Reason a `--tests-only` path is rejected, or "" when it is a test file in `repo`."""
	if path.startswith("/") or "\\" in path or _TESTS_FILE_DRIVE_RE.match(path):
		return "tests_file_absolute_path"
	segments = path.split("/")
	if ".." in segments:
		return "tests_file_parent_traversal"
	# A segment starting with `-` could be read as a pytest or python option.
	if any(segment in ("", ".") or segment.startswith("-") for segment in segments):
		return "tests_file_invalid_path"
	try:
		resolved = (repo / path).resolve()
	except (OSError, RuntimeError):
		return "tests_file_outside_repo"
	if not _inside(resolved, repo):
		return "tests_file_outside_repo"
	if not resolved.is_file():
		return "tests_file_missing"
	if not is_test_file(path):
		return "tests_file_not_test_file"
	return ""


def parse_tests_file(repo: Path, text: str, accepted: list[str] | None = None) -> tuple[list[dict], list[dict]]:
	"""(affected_tests, rejected) from a `run --tests-only` list.

	One ``path[::name]`` per line; blank lines and ``#`` comments are skipped.
	The entries have the shape select_tests returns (``functions`` empty runs
	the whole file). Rejected lines are reported by line number only, never
	with their text. ``accepted``, when given, receives each valid line once,
	in file order (the done-check ``acceptance`` keys, issue #8427 P3).
	"""
	repo = repo.resolve()
	merged: dict[str, dict] = {}
	rejected: list[dict] = []
	count = 0
	for number, raw in enumerate(text.split("\n"), start=1):
		line = raw.strip()
		if not line or line.startswith("#"):
			continue
		# strip() drops edge control and Unicode whitespace (\t, \f, \x85, \u2028, ...)
		# that the regex may not cover; anything but spaces and a trailing CR rejects.
		edge_control = raw.rstrip("\r").strip(" ") != line
		if count >= MAX_TESTS_FILE_ENTRIES:
			rejected.append({"item": "tests_file", "reason": "tests_file_too_many_entries"})
			break
		count += 1
		path, separator, name = line.partition("::")
		if len(line) > MAX_TESTS_FILE_LINE:
			reason = "tests_file_line_too_long"
		elif edge_control or _TESTS_FILE_CONTROL_RE.search(line):
			reason = "tests_file_control_character"
		else:
			reason = _tests_file_path_reason(repo, path)
			if not reason and separator and not _TESTS_FILE_NAME_RE.fullmatch(name):
				reason = "tests_file_invalid_name"
			elif not reason and separator and not path.endswith(".py"):
				# Only Python units take test names; other runners get the path.
				reason = "tests_file_name_unsupported"
		if reason:
			rejected.append({"item": f"tests_file:line{number}", "reason": reason})
			continue
		if accepted is not None and line not in accepted:
			accepted.append(line)
		entry = merged.setdefault(path, {"whole": False, "names": []})
		if not separator:
			entry["whole"] = True
		elif name not in entry["names"]:
			entry["names"].append(name)
	affected = [
		{"path": path, "reasons": ["tests_file"], "functions": [] if entry["whole"] else list(entry["names"])}
		for path, entry in sorted(merged.items())
	]
	return affected, rejected


def tests_file_selection(repo: Path, tests_file: str, changed_files: list[str]) -> dict:
	"""Selection for `run --tests-only`: the listed tests only, select_tests is not called."""
	repo = repo.resolve()
	affected: list[dict] = []
	rejected: list[dict] = []
	accepted: list[str] = []
	try:
		with open(tests_file, "rb") as handle:
			data = handle.read(MAX_TESTS_FILE_BYTES + 1)
	except OSError:
		data = None
		rejected = [{"item": "tests_file", "reason": "tests_file_unreadable"}]
	if data is not None:
		if len(data) > MAX_TESTS_FILE_BYTES:
			rejected = [{"item": "tests_file", "reason": "tests_file_too_large"}]
		else:
			try:
				text = data.decode("utf-8")
			except UnicodeDecodeError:
				rejected = [{"item": "tests_file", "reason": "tests_file_unreadable"}]
			else:
				affected, rejected = parse_tests_file(repo, text, accepted)
	log(phase="tests_file", outcome="rejected" if rejected else "loaded", entries=len(affected), rejected=len(rejected))
	return {
		"changed_files": sorted(changed_files),
		"affected_tests": affected,
		"companion_files": [],
		"registry_checks": [],
		"static_checks": [],
		"tests_file_rejected": rejected,
		"tests_file_targets": accepted,
	}


def _changes_from_args(args: argparse.Namespace) -> dict[str, str]:
	"""Changed files for `run --tests-only` (they feed only changed_files)."""
	repo = Path(args.repo_root).resolve()
	if args.base:
		return changes_from_base(repo, args.base)[0]
	source = args.paths_file or args.changed_files_file
	return parse_changes(Path(source).read_text(encoding="utf-8").splitlines())


def _add_inputs(parser: argparse.ArgumentParser) -> None:
	parser.add_argument("--repo-root", default=".")
	group = parser.add_mutually_exclusive_group(required=True)
	group.add_argument("--changed-files-file")
	group.add_argument("--paths-file")
	group.add_argument("--base")
	# Optional unified diff of the change (issue #11785); used only with
	# --changed-files-file, see _selection_from_args.
	parser.add_argument("--diff-file")
	# Optional unified diff of the current round (worktree against HEAD,
	# issue #11935); orders the selected tests, never changes the set. Used
	# only with --changed-files-file, see _selection_from_args.
	parser.add_argument("--round-diff-file")


def main(argv: list[str] | None = None) -> int:
	# Start of the run's budget (issue #11635): selection time counts against
	# the hard end run_gate derives when the wrapper passes no wall end.
	main_start = time.monotonic()
	parser = argparse.ArgumentParser(prog="prepush_affected_tests.py", description=__doc__.splitlines()[0])
	sub = parser.add_subparsers(dest="command", required=True)
	select_parser = sub.add_parser("select")
	_add_inputs(select_parser)
	select_parser.add_argument("--out")
	run_parser = sub.add_parser("run")
	_add_inputs(run_parser)
	run_parser.add_argument("--baseline-tree")
	run_parser.add_argument("--timeout-minutes", type=int)
	run_parser.add_argument("--shards", type=int)
	run_parser.add_argument("--out")
	run_parser.add_argument("--summary")
	run_parser.add_argument("--tests-file")
	run_parser.add_argument("--tests-only")
	run_parser.add_argument("--expect-baseline-fail-file")
	diff_parser = sub.add_parser("assertion-diff")
	diff_parser.add_argument("--repo-root", default=".")
	diff_parser.add_argument("--baseline-tree", required=True)
	diff_parser.add_argument("--changed-files-file", required=True)
	sub.add_parser("stamp")
	sub.add_parser("hook")
	args = parser.parse_args(argv)
	if args.command == "hook":
		try:
			raw = sys.stdin.read()
		except (OSError, ValueError):
			raw = ""
		return cmd_hook(raw)
	if args.command == "stamp":
		return cmd_stamp(Path.cwd())
	if args.command == "assertion-diff":
		changed = list(parse_changes(Path(args.changed_files_file).read_text(encoding="utf-8").splitlines()))
		print(json.dumps(assertion_diff(Path(args.repo_root).resolve(), Path(args.baseline_tree), changed), indent=2))
		return 0
	if args.command == "select":
		selection = _selection_from_args(args)
		text = json.dumps(selection, indent=2)
		if args.out:
			Path(args.out).write_text(text + "\n", encoding="utf-8")
		else:
			print(text)
		return 0
	return _cmd_run(args, main_start)


def _cmd_run(args: argparse.Namespace, main_start: float) -> int:
	"""The `run` command: selection, gate and result files.

	The hard end is resolved here, before selection (issue #12219), and bounds
	every git call (_GIT_HARD_END) and the checks between selection,
	plan_units and assertion_diff. A HardEndReached outside run_gate's own
	assertion_diff handling ends the run as unverified (hard_end_reached);
	the --out and --summary files are written either way.
	"""
	global _GIT_HARD_END
	timeout = args.timeout_minutes if args.timeout_minutes and 0 < args.timeout_minutes <= 360 else None
	shards = args.shards if args.shards and 0 < args.shards <= 64 else None
	# Same expression run_gate uses; passed on so the env is read once.
	effective_timeout = timeout or _int_env("PREPUSH_TEST_GATE_TIMEOUT_MINUTES", DEFAULT_TIMEOUT_MINUTES, 1, 360)
	hard = _resolve_hard_end(effective_timeout, main_start)
	target_lists: dict[str, list[str]] = {}
	unreadable: list[str] = []
	_GIT_HARD_END = hard[0]
	try:
		if args.tests_only is not None:
			selection = tests_file_selection(Path(args.repo_root), args.tests_only, list(_changes_from_args(args)))
		else:
			selection = _selection_from_args(args)
		_check_hard_end("selection")
		baseline = Path(args.baseline_tree) if args.baseline_tree else None
		# Explicit done-check targets (issue #8427, P3): absent options keep the
		# run and its result exactly as before. `--tests-file` adds its targets to
		# the selection. The `--tests-only` list was read and validated by
		# tests_file_selection above (issue #8461); run_gate scores its accepted
		# lines, so it is not read a second time here.
		for key, option in (("tests_file", args.tests_file), ("expect_baseline_fail_file", args.expect_baseline_fail_file)):
			if option:
				lines = _read_target_file(option)
				if lines is None:
					unreadable.append(key)
				target_lists[key] = lines or []
		if target_lists:
			result = run_gate(Path(args.repo_root), selection, baseline, effective_timeout, shards,
				explicit_tests=target_lists.get("tests_file", []), expect_baseline_fail=target_lists.get("expect_baseline_fail_file", []),
				budget_start=main_start, hard_end_resolved=hard)
			result["unverified"] += [{"item": key, "reason": "tests_file_unreadable"} for key in unreadable]
			if unreadable and result["status"] in ("pass", "skipped"):
				result["status"] = "unverified"
		else:
			result = run_gate(Path(args.repo_root), selection, baseline, effective_timeout, shards, budget_start=main_start, hard_end_resolved=hard)
	except HardEndReached as exc:
		result = _hard_end_result(exc.stage, time.monotonic() - main_start)
		result["unverified"] += [{"item": key, "reason": "tests_file_unreadable"} for key in unreadable]
		log(phase="run", outcome="unverified", reason="hard_end_reached", stage=exc.stage, selected=0, ran=0, failures=0, inherited=0,
			unverified=len(result["unverified"]), not_run=0)
	finally:
		# Tests import this module: never leave a deadline for a later caller.
		_GIT_HARD_END = None
	text = json.dumps(result, indent=2)
	if args.out:
		Path(args.out).write_text(text + "\n", encoding="utf-8")
	else:
		print(text)
	if args.summary:
		Path(args.summary).write_text(write_summary(result), encoding="utf-8")
	return 0


if __name__ == "__main__":
	sys.exit(main())
