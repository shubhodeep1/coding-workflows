#!/usr/bin/env python3
"""Contract tests for the every-head resolver no-progress stop (issue #11100).

The forward-merge PRs from stable into main (#11089, #11095) are not
integration-sync heads, so the fingerprint-based no-progress stop in
scripts/review_conflict_resolve.sh never fired and every run spent all its
attempts while the engine left the conflicted files untouched. The resolver
now compares a per-file (blob, kind, path) snapshot of the files that still
hold conflict markers between consecutive validation-failed attempts and stops
with exit_class=no_progress when nothing changed, on every head.

The helpers run against a real temporary git repository with an in-progress
conflicting merge, driven by a bash loop shaped like the production retry loop.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
RESOLVE_SCRIPT = REPO_ROOT / "scripts" / "review_conflict_resolve.sh"
PROMPT = REPO_ROOT / "prompts" / "conflict-resolver.txt"
BUDGET_MODULE = REPO_ROOT / "tests" / "prompt_size_budget.py"

_GIT_PINNING_ENV = (
	"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
	"GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "BASH_ENV", "ENV",
	"IS_INTEGRATION_SYNC", "RESOLVER_MARKER_VIOLATIONS_FILE", "RESOLVER_ALLOWLIST_FILE",
	"RESOLVER_MARKER_STATE_PREV_FILE", "GITHUB_ENV", "CONFLICT_RESOLVER_SUMMARY_FILE",
	"RESOLVER_TERMINAL_EXIT_CLASS",
)

HELPERS = (
	"_resolver_mdd_log_path",
	"_resolver_unmerged_left_state",
	"_resolver_marker_state_snapshot",
	"_resolver_marker_no_progress_check",
)

# Issue #11897: writes GITHUB_ENV, so it is kept out of HELPERS (whose
# no-env-write test loops over HELPERS[2:]).
RECORD_HELPER = "_resolver_no_progress_record_failure"
RECORD_CALL = "_resolver_no_progress_record_failure || true"
RECORD_REASON_LINE = "AUTOFIX_FAILURE_REASON=conflict_resolver_no_progress"
SUMMARY_LINE_RE = re.compile(r"^RESOLVER_NO_PROGRESS_SUMMARY (line=[0-9]+ text=[\x20-\x7e]{0,200}|unavailable=1)$")

CHECK_CALL = 'if _resolver_marker_no_progress_check "${attempt}" "${_rmnp_cur}"; then'
EXHAUST = 'if [ "${attempt}" -eq "${INTEGRATION_SYNC_RESOLVER_MAX_ATTEMPTS}" ]; then'
BLOCK_OPEN = '\n  if [ "${RESOLVER_TERMINAL_EXIT_CLASS:-}" != "no_progress" ]; then\n'


def _src() -> str:
	return RESOLVE_SCRIPT.read_text(encoding="utf-8")


def _function(name: str) -> str:
	match = re.search(rf"^{re.escape(name)}\(\)\n\{{\n.*?\n\}}\n", _src(), re.M | re.S)
	assert match, f"function {name} not found"
	return match.group(0)


def _oneline_function(name: str) -> str:
	src = _src()
	start = src.index(f"\n{name}() {{\n") + 1
	return src[start:src.index("\n}\n", start) + 3]


def _loop_slice() -> str:
	src = _src()
	start = src.index('resolver_commit_engine="codex"\nattempt=1\nwhile')
	end = src.index("\ndone\n", start)
	return src[start:end]


def _env(extra: dict[str, str] | None = None) -> dict[str, str]:
	env = {key: value for key, value in os.environ.items() if key not in _GIT_PINNING_ENV}
	env.update({
		"GIT_CONFIG_GLOBAL": os.devnull,
		"GIT_CONFIG_NOSYSTEM": "1",
		"GIT_AUTHOR_NAME": "t",
		"GIT_AUTHOR_EMAIL": "t@example.invalid",
		"GIT_COMMITTER_NAME": "t",
		"GIT_COMMITTER_EMAIL": "t@example.invalid",
		"PYTHONDONTWRITEBYTECODE": "1",
	})
	env.update(extra or {})
	return env


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
	return subprocess.run(
		["git", *args], cwd=repo, env=_env(), check=check, capture_output=True, text=True,
	)


def _conflicted_repo(tmp_path: Path, names: tuple[str, ...]) -> Path:
	repo = tmp_path / "repo"
	repo.mkdir()
	_git(repo, "init", "-q", "-b", "main")
	for name in names:
		(repo / name).write_text(f"head {name}\nvalue: base\nfooter\n", encoding="utf-8")
	_git(repo, "add", "-A")
	_git(repo, "commit", "-q", "-m", "base")
	_git(repo, "checkout", "-q", "-b", "other")
	for name in names:
		(repo / name).write_text(f"head {name}\nvalue: theirs\nfooter\n", encoding="utf-8")
	_git(repo, "commit", "-q", "-am", "theirs")
	_git(repo, "checkout", "-q", "main")
	for name in names:
		(repo / name).write_text(f"head {name}\nvalue: ours\nfooter\n", encoding="utf-8")
	_git(repo, "commit", "-q", "-am", "ours")
	merge = _git(repo, "merge", "--no-edit", "other", check=False)
	assert merge.returncode != 0
	unmerged = _git(repo, "diff", "--name-only", "--diff-filter=U").stdout.splitlines()
	assert sorted(unmerged) == sorted(names)
	return repo


_DRIVER = r"""
set -euo pipefail
{helpers}
RT="${{RUNTIME}}"
RESOLVER_MARKER_VIOLATIONS_FILE="${{RT}}/resolver_marker_violations.txt"
RESOLVER_ALLOWLIST_FILE="${{RT}}/allowlist.txt"
RESOLVER_MARKER_STATE_PREV_FILE="${{RT}}/resolver_marker_state_prev.tsv"
_resolver_marker_state_prev_attempt=""
MAX_ATTEMPTS=3
attempt=1
while [ "${{attempt}}" -le "${{MAX_ATTEMPTS}}" ]; do
  # Restore the post-merge tree, as _restore_attempt_base does on retries.
  cp -a "${{SAVE_DIR}}/." .
  eval "${{ENGINE_CMD}}"
  if [ "${{attempt}}" = "${{SKIP_ATTEMPT:-0}}" ]; then
    # A timeout / exec-error / provenance attempt: no snapshot is taken.
    attempt=$((attempt + 1))
    continue
  fi
  _scan_residual_markers
  _marker_count="$(wc -l < "${{RESOLVER_MARKER_VIOLATIONS_FILE}}" | tr -d '[:space:]')"
  _rmnp_cur="$(mktemp)"
  _resolver_marker_state_snapshot "${{_rmnp_cur}}" || true
  if _resolver_marker_no_progress_check "${{attempt}}" "${{_rmnp_cur}}"; then
    echo "stopped attempt=${{attempt}} class=no_progress"
{record_call}
    rm -f "${{_rmnp_cur}}"
    break
  elif mv -f "${{_rmnp_cur}}" "${{RESOLVER_MARKER_STATE_PREV_FILE}}"; then
    _resolver_marker_state_prev_attempt="${{attempt}}"
  fi
  attempt=$((attempt + 1))
done
echo "finished attempt=${{attempt}}"
"""


def _run_loop(
	tmp_path: Path,
	names: tuple[str, ...],
	engine_cmd: str,
	extra_env: dict[str, str] | None = None,
	record: bool = False,
) -> subprocess.CompletedProcess:
	repo = _conflicted_repo(tmp_path, names)
	runtime = tmp_path / "runtime"
	runtime.mkdir()
	save_dir = tmp_path / "save"
	save_dir.mkdir()
	for name in names:
		shutil.copy2(repo / name, save_dir / name)
	(runtime / "allowlist.txt").write_text("".join(f"{n}\n" for n in names), encoding="utf-8")
	helpers = "\n".join(_function(name) for name in HELPERS) + "\n" + _oneline_function("_scan_residual_markers")
	record_call = ""
	if record:
		helpers += "\n" + _function(RECORD_HELPER)
		record_call = '    RESOLVER_TERMINAL_EXIT_CLASS="no_progress"\n    _resolver_no_progress_record_failure || true'
	driver = tmp_path / "driver.sh"
	driver.write_text(_DRIVER.format(helpers=helpers, record_call=record_call), encoding="utf-8")
	env = _env({
		"RUNTIME": str(runtime),
		"SAVE_DIR": str(save_dir),
		"ENGINE_CMD": engine_cmd,
		**(extra_env or {}),
	})
	return subprocess.run(
		["bash", str(driver)], cwd=repo, env=env, capture_output=True, text=True, check=False,
	)


NAMES = ("a.txt", "b.txt", "c.txt")


def _file_lines(stdout: str) -> list[str]:
	return [line for line in stdout.splitlines() if line.startswith("RESOLVER_NO_PROGRESS_FILE ")]


def test_noop_engine_stops_after_attempt_two_on_non_integration_head(tmp_path: Path):
	proc = _run_loop(tmp_path, NAMES, "true", {"IS_INTEGRATION_SYNC": "false"})
	assert proc.returncode == 0, proc.stderr
	assert "stopped attempt=2 class=no_progress" in proc.stdout
	lines = _file_lines(proc.stdout)
	assert len(lines) == 3
	logged = set()
	for line in lines:
		match = re.fullmatch(
			r"RESOLVER_NO_PROGRESS_FILE attempt=2 prev_attempt=1 path=(\S+) blob=[0-9a-f]{40} kind=regular",
			line,
		)
		assert match, line
		logged.add(match.group(1))
	assert logged == set(NAMES)
	assert (
		"::warning::Conflict resolver no-progress detected: attempt 2 left the same 3 conflicted "
		"file(s) with identical content as attempt 1. Stopping the retry loop."
	) in proc.stdout


def test_changing_engine_never_stops_early(tmp_path: Path):
	proc = _run_loop(tmp_path, NAMES, 'printf "edit %s\\n" "${attempt}" >> a.txt')
	assert proc.returncode == 0, proc.stderr
	assert "stopped" not in proc.stdout
	assert "finished attempt=4" in proc.stdout
	assert _file_lines(proc.stdout) == []


def test_integration_sync_head_also_stops(tmp_path: Path):
	proc = _run_loop(tmp_path, NAMES, "true", {"IS_INTEGRATION_SYNC": "true"})
	assert proc.returncode == 0, proc.stderr
	assert "stopped attempt=2 class=no_progress" in proc.stdout


def test_intervening_non_validation_attempt_disables_comparison(tmp_path: Path):
	proc = _run_loop(tmp_path, NAMES, "true", {"SKIP_ATTEMPT": "2"})
	assert proc.returncode == 0, proc.stderr
	assert "stopped" not in proc.stdout
	assert "finished attempt=4" in proc.stdout


def test_unsafe_path_logs_redacted(tmp_path: Path):
	names = ("a.txt", "bad name;x.txt")
	proc = _run_loop(tmp_path, names, "true")
	assert proc.returncode == 0, proc.stderr
	assert "stopped attempt=2 class=no_progress" in proc.stdout
	lines = _file_lines(proc.stdout)
	assert any(" path=redacted " in line for line in lines), lines
	assert not any("bad name" in line for line in lines)


def _direct(tmp_path: Path, body: str) -> subprocess.CompletedProcess:
	script = "set -euo pipefail\n" + "\n".join(_function(name) for name in HELPERS) + "\n" + body
	return subprocess.run(
		["bash", "-c", script], cwd=tmp_path, env=_env(), capture_output=True, text=True, check=False,
	)


def test_zero_markers_or_empty_snapshot_never_detects(tmp_path: Path):
	(tmp_path / "cur.tsv").write_text(f"{'a' * 40}\tregular\ta.txt\n", encoding="utf-8")
	(tmp_path / "prev.tsv").write_text(f"{'a' * 40}\tregular\ta.txt\n", encoding="utf-8")
	(tmp_path / "empty.tsv").write_text("", encoding="utf-8")
	(tmp_path / "empty_prev.tsv").write_text("", encoding="utf-8")
	proc = _direct(tmp_path, (
		'RESOLVER_MARKER_STATE_PREV_FILE="$PWD/prev.tsv"\n'
		'_resolver_marker_state_prev_attempt=1\n'
		'_marker_count=0\n'
		'if _resolver_marker_no_progress_check 2 "$PWD/cur.tsv"; then echo zero=detected; else echo zero=none; fi\n'
		'_marker_count=1\n'
		'if _resolver_marker_no_progress_check 2 "$PWD/empty.tsv"; then echo empty=detected; else echo empty=none; fi\n'
		'RESOLVER_MARKER_STATE_PREV_FILE="$PWD/empty_prev.tsv"\n'
		'if _resolver_marker_no_progress_check 2 "$PWD/empty.tsv"; then echo both=detected; else echo both=none; fi\n'
		'RESOLVER_MARKER_STATE_PREV_FILE="$PWD/prev.tsv"\n'
		'if _resolver_marker_no_progress_check 1 "$PWD/cur.tsv"; then echo first=detected; else echo first=none; fi\n'
		'if _resolver_marker_no_progress_check 2 "$PWD/cur.tsv"; then echo same=detected; else echo same=none; fi\n'
	))
	assert proc.returncode == 0, proc.stderr
	out = proc.stdout
	assert "zero=none" in out
	assert "empty=none" in out
	assert "both=none" in out
	assert "first=none" in out
	# Control: with markers and identical non-empty snapshots it does detect.
	assert "same=detected" in out


def test_unhashable_blob_never_detects(tmp_path: Path):
	rows = f"{'a' * 40}\tregular\ta.txt\nunknown\tregular\tb.txt\n"
	(tmp_path / "cur.tsv").write_text(rows, encoding="utf-8")
	(tmp_path / "prev.tsv").write_text(rows, encoding="utf-8")
	proc = _direct(tmp_path, (
		'RESOLVER_MARKER_STATE_PREV_FILE="$PWD/prev.tsv"\n'
		'_resolver_marker_state_prev_attempt=1\n'
		'_marker_count=2\n'
		'if _resolver_marker_no_progress_check 2 "$PWD/cur.tsv"; then echo unknown=detected; else echo unknown=none; fi\n'
	))
	assert proc.returncode == 0, proc.stderr
	assert "unknown=none" in proc.stdout
	assert _file_lines(proc.stdout) == []


def test_snapshot_never_fails_without_marker_file(tmp_path: Path):
	proc = _direct(tmp_path, (
		'RESOLVER_MARKER_VIOLATIONS_FILE="$PWD/missing.txt"\n'
		'echo stale > "$PWD/out.tsv"\n'
		'_resolver_marker_state_snapshot "$PWD/out.tsv"\n'
		'echo "rc=$? size=$(wc -c < "$PWD/out.tsv" | tr -d "[:space:]")"\n'
	))
	assert proc.returncode == 0, proc.stderr
	assert "rc=0 size=0" in proc.stdout


def test_log_output_capped_at_fifty_files(tmp_path: Path):
	rows = "".join(f"absent\tnone\tf{i:03d}.txt\n" for i in range(55))
	(tmp_path / "cur.tsv").write_text(rows, encoding="utf-8")
	(tmp_path / "prev.tsv").write_text(rows, encoding="utf-8")
	proc = _direct(tmp_path, (
		'RESOLVER_MARKER_STATE_PREV_FILE="$PWD/prev.tsv"\n'
		'_resolver_marker_state_prev_attempt=1\n'
		'_marker_count=55\n'
		'_resolver_marker_no_progress_check 2 "$PWD/cur.tsv"\n'
	))
	assert proc.returncode == 0, proc.stderr
	lines = _file_lines(proc.stdout)
	assert len([line for line in lines if " path=" in line]) == 50
	assert lines[-1] == "RESOLVER_NO_PROGRESS_FILE truncated=5"


def test_prev_state_file_is_under_runtime_dir():
	assert 'RESOLVER_MARKER_STATE_PREV_FILE="${RUNTIME_DIR}/resolver_marker_state_prev.tsv"' in _src()
	src = _src()
	init_idx = src.index('_resolver_marker_state_prev_attempt=""\n')
	assert init_idx < src.index('resolver_commit_engine="codex"\nattempt=1\nwhile')


def test_loop_wires_check_after_fingerprint_block_and_before_exhaustion():
	loop = _loop_slice()
	scan_idx = loop.index("\n  _scan_residual_markers\n")
	fp_block_idx = loop.index('     && [ "${IS_INTEGRATION_SYNC:-false}" = "true" ] \\\n     && [ "${_fp_count}" -gt 0 ]', scan_idx)
	fp_block_end = loop.index('rm -f "${_np_cur}" "${_np_prev}" 2>/dev/null || true\n  fi\n', fp_block_idx)
	block_idx = loop.index(BLOCK_OPEN, scan_idx)
	check_idx = loop.index(CHECK_CALL)
	assert loop.count(CHECK_CALL) == 1
	exhaust_idx = loop.index(EXHAUST, scan_idx)
	assert scan_idx < fp_block_idx < fp_block_end < block_idx < check_idx < exhaust_idx
	block = loop[block_idx:exhaust_idx]
	assert "IS_INTEGRATION_SYNC" not in block
	after_check = loop[check_idx:exhaust_idx]
	assert after_check.index('RESOLVER_TERMINAL_EXIT_CLASS="no_progress"') < after_check.index("elif ")
	assert after_check.index('attempt="${INTEGRATION_SYNC_RESOLVER_MAX_ATTEMPTS}"') < after_check.index("elif ")
	assert '_resolver_marker_state_prev_attempt="${attempt}"' in after_check
	assert '_resolver_marker_state_snapshot "${_rmnp_cur}" || true' in block
	# The real exhaustion block must keep the early stop's no_progress class
	# on the markers exit (the driver loop breaks before reaching it).
	exhaust = loop[exhaust_idx:]
	markers_idx = exhaust.index('if [ "${_marker_count}" -gt 0 ]; then')
	markers_exit = exhaust[markers_idx:]
	markers_exit = markers_exit[:markers_exit.index("exit 1")]
	assert '[ "${RESOLVER_TERMINAL_EXIT_CLASS}" = "no_progress" ] || RESOLVER_TERMINAL_EXIT_CLASS="markers"' in markers_exit
	for line in exhaust[:markers_idx + len(markers_exit)].splitlines():
		if re.search(r"(^|[\s;|&])RESOLVER_TERMINAL_EXIT_CLASS=", line):
			assert '[ "${RESOLVER_TERMINAL_EXIT_CLASS}" = "no_progress" ] ||' in line, line


def test_helpers_make_no_api_or_env_writes():
	for name in HELPERS[2:]:
		body = _function(name)
		assert "gh " not in body and "curl" not in body and "GITHUB_ENV" not in body, name


def _budget_limit() -> int:
	spec = importlib.util.spec_from_file_location("prompt_size_budget_11100", BUDGET_MODULE)
	assert spec and spec.loader
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module.OPERATIONAL_PROMPT_LIMITS["conflict-resolver.txt"]


def test_prompt_has_large_file_hunk_by_hunk_rule():
	text = PROMPT.read_text(encoding="utf-8")
	flat = " ".join(text.split())
	assert "Large conflicted files:" in flat
	assert "larger than about 100 KB" in flat
	assert "one conflict hunk at a time" in flat
	assert "offset/limit reads" in flat
	assert "Never rewrite, re-emit or regenerate the whole file in one write" in flat
	assert re.search(r"(<{7}|={7}|>{7})", text) is None
	assert len(text.splitlines()) <= _budget_limit()


# --- Issue #11897: the no-progress stop records a non-retryable reason. ---


def _record_env(tmp_path: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
	github_env = tmp_path / "github_env"
	github_env.write_text("", encoding="utf-8")
	summary = tmp_path / "summary.txt"
	if not summary.exists():
		summary.write_text("Resolved nothing.\nStill conflicted: a.txt\n", encoding="utf-8")
	env = {"GITHUB_ENV": str(github_env), "CONFLICT_RESOLVER_SUMMARY_FILE": str(summary)}
	env.update(extra or {})
	return env


def _run_record(tmp_path: Path, extra: dict[str, str]) -> subprocess.CompletedProcess:
	script = "set -euo pipefail\n" + _function(RECORD_HELPER) + "\n_resolver_no_progress_record_failure\necho rc=$?\n"
	return subprocess.run(
		["bash", "-c", script], cwd=tmp_path, env=_env(extra), capture_output=True, text=True, check=False,
	)


def test_no_progress_records_non_retryable_reason_on_normal_head(tmp_path: Path):
	extra = _record_env(tmp_path, {"IS_INTEGRATION_SYNC": "false"})
	proc = _run_loop(tmp_path, NAMES, "true", extra, record=True)
	assert proc.returncode == 0, proc.stderr
	assert "stopped attempt=2 class=no_progress" in proc.stdout
	assert Path(extra["GITHUB_ENV"]).read_text(encoding="utf-8") == RECORD_REASON_LINE + "\n"
	assert "RESOLVER_NO_PROGRESS_SUMMARY line=1 text=Resolved nothing." in proc.stdout
	assert "RESOLVER_NO_PROGRESS_SUMMARY line=2 text=Still conflicted: a.txt" in proc.stdout


def test_no_progress_on_integration_head_records_no_reason(tmp_path: Path):
	extra = _record_env(tmp_path, {"IS_INTEGRATION_SYNC": "true"})
	proc = _run_loop(tmp_path, NAMES, "true", extra, record=True)
	assert proc.returncode == 0, proc.stderr
	assert "stopped attempt=2 class=no_progress" in proc.stdout
	assert "RESOLVER_NO_PROGRESS_SUMMARY line=1 text=Resolved nothing." in proc.stdout
	assert Path(extra["GITHUB_ENV"]).read_text(encoding="utf-8") == ""


def test_changing_engine_records_no_reason(tmp_path: Path):
	extra = _record_env(tmp_path)
	proc = _run_loop(tmp_path, NAMES, 'printf "edit %s\\n" "${attempt}" >> a.txt', extra, record=True)
	assert proc.returncode == 0, proc.stderr
	assert "stopped" not in proc.stdout
	assert "RESOLVER_NO_PROGRESS_SUMMARY" not in proc.stdout
	assert Path(extra["GITHUB_ENV"]).read_text(encoding="utf-8") == ""


@pytest.mark.parametrize("exit_class", ["markers", "fingerprint", "other", "blocked", ""])
def test_record_failure_is_noop_for_other_classes(tmp_path: Path, exit_class: str):
	extra = _record_env(tmp_path, {"RESOLVER_TERMINAL_EXIT_CLASS": exit_class})
	proc = _run_record(tmp_path, extra)
	assert proc.returncode == 0, proc.stderr
	assert proc.stdout == "rc=0\n"
	assert Path(extra["GITHUB_ENV"]).read_text(encoding="utf-8") == ""


def test_record_failure_missing_or_symlinked_summary(tmp_path: Path):
	secret = tmp_path / "secret.txt"
	secret.write_text("TOPSECRET-credential-value\n", encoding="utf-8")
	link = tmp_path / "link.txt"
	link.symlink_to(secret)
	for summary in (str(tmp_path / "missing.txt"), str(link), "", str(tmp_path)):
		extra = _record_env(tmp_path, {"RESOLVER_TERMINAL_EXIT_CLASS": "no_progress", "CONFLICT_RESOLVER_SUMMARY_FILE": summary})
		proc = _run_record(tmp_path, extra)
		assert proc.returncode == 0, proc.stderr
		assert "RESOLVER_NO_PROGRESS_SUMMARY unavailable=1" in proc.stdout
		assert "TOPSECRET" not in proc.stdout and "TOPSECRET" not in proc.stderr
		assert Path(extra["GITHUB_ENV"]).read_text(encoding="utf-8") == RECORD_REASON_LINE + "\n"


def test_record_failure_warns_when_github_env_unwritable(tmp_path: Path):
	unwritable = tmp_path / "envdir"
	unwritable.mkdir()
	extra = _record_env(tmp_path, {"RESOLVER_TERMINAL_EXIT_CLASS": "no_progress", "GITHUB_ENV": str(unwritable)})
	proc = _run_record(tmp_path, extra)
	assert proc.returncode == 0, proc.stderr
	assert "::warning::could not record AUTOFIX_FAILURE_REASON=conflict_resolver_no_progress in GITHUB_ENV." in proc.stdout
	assert proc.stdout.endswith("rc=0\n")
	unset = {key: value for key, value in _record_env(tmp_path, {"RESOLVER_TERMINAL_EXIT_CLASS": "no_progress"}).items() if key != "GITHUB_ENV"}
	proc = _run_record(tmp_path, unset)
	assert proc.returncode == 0, proc.stderr
	assert "::warning::could not record AUTOFIX_FAILURE_REASON=conflict_resolver_no_progress: GITHUB_ENV is unset." in proc.stdout


def test_no_progress_summary_lines_cannot_start_workflow_command(tmp_path: Path):
	summary = tmp_path / "summary.txt"
	payload = (
		b"::error::x\n"
		b"\r::add-mask::y\n"
		b"text\r::error::embedded\n"
		b"::stop-commands::t\n"
		b"\x1b[31mred\x1b[0m \x1b]0;title\x07\n"
		+ "caf\u00e9 \u2603 \u202e::warning::rtl\n".encode("utf-8")
		+ b"tab\there\n"
		+ b"A" * 5000 + b"\n"
	)
	summary.write_bytes(b"".join(f"filler {i}\n".encode() for i in range(30)) + payload)
	extra = _record_env(tmp_path, {"RESOLVER_TERMINAL_EXIT_CLASS": "no_progress"})
	proc = _run_record(tmp_path, extra)
	assert proc.returncode == 0, proc.stderr
	lines = proc.stdout.splitlines()
	assert lines[-1] == "rc=0"
	summary_lines = lines[:-1]
	assert 0 < len(summary_lines) <= 20
	for line in summary_lines:
		assert SUMMARY_LINE_RE.fullmatch(line), repr(line)
		assert not line.startswith("::")
	assert "\r" not in proc.stdout and "\x1b" not in proc.stdout
	assert summary_lines[-1] == "RESOLVER_NO_PROGRESS_SUMMARY line=20 text=" + "A" * 200
	assert Path(extra["GITHUB_ENV"]).read_text(encoding="utf-8") == RECORD_REASON_LINE + "\n"


def test_record_failure_wired_once_in_marker_exhaustion_branch():
	src = _src()
	assert src.count(RECORD_CALL) == 1
	assert src.count("\n_resolver_no_progress_record_failure()\n") == 1
	assert re.findall(r"^\s*_resolver_no_progress_record_failure\b(?!\(\)).*$", src, re.M) == ["      " + RECORD_CALL]
	loop = _loop_slice()
	exhaust_idx = loop.index(EXHAUST, loop.index("\n  _scan_residual_markers\n"))
	exhaust = loop[exhaust_idx:]
	markers_idx = exhaust.index('if [ "${_marker_count}" -gt 0 ]; then')
	branch = exhaust[markers_idx:]
	branch = branch[:branch.index("exit 1") + len("exit 1")]
	class_line = '[ "${RESOLVER_TERMINAL_EXIT_CLASS}" = "no_progress" ] || RESOLVER_TERMINAL_EXIT_CLASS="markers"'
	assert branch.index(class_line) < branch.index(RECORD_CALL) < branch.index("exit 1")
	# Not in the integration fingerprint exit before it or the generic fall-through after it.
	assert RECORD_CALL not in exhaust[:markers_idx]
	assert RECORD_CALL not in exhaust[markers_idx + len(branch):]
	body = _function(RECORD_HELPER)
	assert "RESOLVER_TERMINAL_EXIT_CLASS=" not in body
	assert "gh " not in body and "curl" not in body
	assert src.index("\n_resolver_marker_no_progress_check()\n") < src.index("\n_resolver_no_progress_record_failure()\n")


if __name__ == "__main__":
	raise SystemExit(pytest.main([__file__, "-q"]))
