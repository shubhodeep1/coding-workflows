#!/usr/bin/env python3
"""Contract tests for the RESOLVER_TERMINAL record (wfopt-2026-10-07-2).

scripts/review_conflict_resolve.sh emits exactly one
`RESOLVER_TERMINAL ...` line from its EXIT trap so a failed resolver run
records why it exited. The record is fail-open: it must never change the
trap's rc, never skip `_dispatch_integration_judge_now`, and never print
paths, branches, URLs, model output or credentials.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
RESOLVE_SCRIPT = REPO_ROOT / "scripts" / "review_conflict_resolve.sh"

RECORD_KEYS = [
	"run_id",
	"run_attempt",
	"pr",
	"attempts",
	"attempt_ms",
	"exit_class",
	"rc",
	"fp_violations",
	"markers",
	"fp_tier",
	"integration_sync",
	"head",
	"base",
	"prov_reason",
]
FP_TIERS = ["strict", "ratio", "count_only", "warn_only"]
CLASS_TOKENS = ["timeout", "no_progress", "markers", "fingerprint", "scope", "commit", "provenance", "blocked", "other"]
HELPERS = [
	"_resolver_terminal_now_ms",
	"_resolver_terminal_attempt_end",
	"_resolver_terminal_attempt_begin",
	"_resolver_terminal_capture_refs",
	"_resolver_terminal_combined_prov_reason",
	"_resolver_terminal_emit_record",
]
PROV_REASONS = [
	"prepush_retry",
	"prepush_fail",
	"prepush_skipped",
	"prepush_unverified",
	"reverify_failed",
	"commit_msg_failed",
	"combined_other",
	"foreign_hunks",
]


def _src() -> str:
	return RESOLVE_SCRIPT.read_text(encoding="utf-8")


def _function(name: str) -> str:
	src = _src()
	match = re.search(rf"^{re.escape(name)}\(\) \{{\n.*?^\}}\n", src, re.M | re.S)
	assert match, f"function {name} not found"
	return match.group(0)


def _state_block() -> str:
	src = _src()
	start = src.index('RESOLVER_TERMINAL_EXIT_CLASS="other"\n')
	end = src.index('_resolver_terminal_attempt_open_ms=""\n', start) + len('_resolver_terminal_attempt_open_ms=""\n')
	return src[start:end]


def _loop_slice() -> str:
	src = _src()
	start = src.index('resolver_commit_engine="codex"\nattempt=1\nwhile')
	end = src.index("\ndone\n", start)
	return src[start:end]


def test_trap_emits_record_between_rc_capture_and_return():
	body = _function("_resolver_exit_trap")
	rc_idx = body.index("local _rc=$?")
	emit_idx = body.index('( _resolver_terminal_emit_record "${_rc}" ) 2>/dev/null || true')
	dispatch_idx = body.index("_dispatch_integration_judge_now || true")
	return_idx = body.index('return "${_rc}"')
	assert rc_idx < emit_idx < dispatch_idx < return_idx
	assert body.lstrip().startswith("_resolver_exit_trap() {\n  local _rc=$?")


def test_dispatch_still_called_on_nonzero_rc():
	body = _function("_resolver_exit_trap")
	assert re.search(
		r'if \[ "\$\{_rc\}" -ne 0 \]; then\n\s+_dispatch_integration_judge_now \|\| true\n\s+fi',
		body,
	)


def test_trap_install_still_gated_on_test_repair():
	src = _src()
	assert re.search(
		r'if \[ -z "\$\{RESOLVER_TEST_REPAIR_RESULT_FILE\}" \]; then\n\s+trap _resolver_exit_trap EXIT\n\s*fi',
		src,
	)
	# Helpers are defined before the trap is installed.
	install_idx = src.index("trap _resolver_exit_trap EXIT")
	for name in HELPERS:
		assert src.index(f"{name}() {{") < install_idx


def test_record_format_has_keys_in_order_and_no_path_fields():
	body = _function("_resolver_terminal_emit_record")
	fmt = re.search(r"printf 'RESOLVER_TERMINAL ([^']*)\\n'", body)
	assert fmt, "RESOLVER_TERMINAL printf format not found"
	keys = [pair.split("=", 1)[0] for pair in fmt.group(1).split(" ")]
	assert keys == RECORD_KEYS
	for forbidden in ("branch", "path", "url", "ref", "sha", "model", "token"):
		assert forbidden not in keys


def test_each_class_token_is_set_in_script():
	src = _src()
	for token in CLASS_TOKENS:
		assert f'RESOLVER_TERMINAL_EXIT_CLASS="{token}"' in src, token


def test_attempt_begin_inside_loop_and_prelude_adjacency_preserved():
	src = _src()
	assert 'resolver_commit_engine="codex"\nattempt=1\nwhile [ "${attempt}"' in src
	loop = _loop_slice()
	first_body_line = loop.split("; do\n", 1)[1].split("\n", 1)[0]
	assert first_body_line == "  _resolver_terminal_attempt_begin || true"
	assert loop.count("_resolver_terminal_attempt_end || true\n") >= 4
	tail = src[src.index("\ndone\n", src.index('resolver_commit_engine="codex"\nattempt=1\nwhile')):]
	assert tail.startswith("\ndone\n_resolver_terminal_attempt_end || true\n")


def test_helpers_make_no_api_or_env_writes():
	for name in HELPERS:
		body = _function(name)
		assert "gh " not in body and "curl" not in body and "GITHUB_ENV" not in body, name


def test_test_repair_branch_left_unchanged():
	src = _src()
	branch = src[src.index('if [ -n "${RESOLVER_TEST_REPAIR_RESULT_FILE}" ]; then'):]
	branch = branch[: branch.index("\nfi\n")]
	assert "trap - EXIT" in branch and "_resolver_test_repair_main" in branch and "exit 0" in branch
	assert "_resolver_terminal_emit_record" not in branch


def _run(tmp_path: Path, body: str, env: dict | None = None, cwd: Path | None = None) -> subprocess.CompletedProcess:
	if shutil.which("bash") is None:
		pytest.skip("bash not available")
	program = "set -euo pipefail\n" + _state_block() + "".join(_function(n) for n in HELPERS)
	program += _function("_resolver_exit_trap")
	program += "_dispatch_integration_judge_now() { echo DISPATCH; }\n"
	program += "trap _resolver_exit_trap EXIT\n" + body
	script = tmp_path / "run.sh"
	script.write_text(program, encoding="utf-8")
	run_env = {k: v for k, v in os.environ.items() if k not in (
		"GITHUB_RUN_ID",
		"GITHUB_RUN_ATTEMPT",
		"PR_NUMBER",
		"IS_INTEGRATION_SYNC",
		"RESOLVER_FP_VERIFICATION_TIER",
		"BASE_BRANCH",
	) and not k.startswith("GIT_")}
	run_env.update(env or {})
	return subprocess.run(["bash", str(script)], capture_output=True, text=True, env=run_env, cwd=cwd)


def _records(stdout: str) -> list[str]:
	return [line for line in stdout.splitlines() if line.startswith("RESOLVER_TERMINAL ")]


def _fields(line: str) -> dict:
	return dict(pair.split("=", 1) for pair in line.split(" ")[1:])


def test_nonzero_exit_with_unset_state_is_fail_open(tmp_path):
	proc = _run(tmp_path, "unset RESOLVER_TERMINAL_ATTEMPT_MS\nexit 3\n")
	assert proc.returncode == 3
	recs = _records(proc.stdout)
	assert len(recs) == 1
	fields = _fields(recs[0])
	assert list(fields) == RECORD_KEYS
	assert fields["attempts"] == "0"
	assert fields["attempt_ms"] == "none"
	assert fields["markers"] == "unknown"
	assert fields["fp_violations"] == "0"
	assert fields["exit_class"] == "other"
	assert fields["rc"] == "3"
	assert "DISPATCH" in proc.stdout


def test_zero_exit_records_ok_without_dispatch(tmp_path):
	proc = _run(tmp_path, 'RESOLVER_TERMINAL_EXIT_CLASS="commit"\nexit 0\n')
	assert proc.returncode == 0
	recs = _records(proc.stdout)
	assert len(recs) == 1
	assert _fields(recs[0])["exit_class"] == "ok"
	assert "DISPATCH" not in proc.stdout


def test_hostile_identifiers_are_sanitised(tmp_path):
	proc = _run(
		tmp_path,
		"_fp_count=4\n_marker_count=2\nexit 1\n",
		env={
			"PR_NUMBER": "1 exit_class=ok",
			"GITHUB_RUN_ID": "../etc/passwd",
			"GITHUB_RUN_ATTEMPT": "2",
		},
	)
	assert proc.returncode == 1
	recs = _records(proc.stdout)
	assert len(recs) == 1
	fields = _fields(recs[0])
	assert list(fields) == RECORD_KEYS
	assert fields["pr"] == "none"
	assert fields["run_id"] == "none"
	assert fields["run_attempt"] == "2"
	assert fields["exit_class"] == "other"
	assert fields["fp_violations"] == "4"
	assert fields["markers"] == "2"
	assert "/" not in recs[0]


def test_invalid_class_falls_back_to_other(tmp_path):
	proc = _run(tmp_path, 'RESOLVER_TERMINAL_EXIT_CLASS="bogus value"\nexit 2\n')
	assert proc.returncode == 2
	assert _fields(_records(proc.stdout)[0])["exit_class"] == "other"


def test_valid_class_is_reported(tmp_path):
	proc = _run(tmp_path, 'RESOLVER_TERMINAL_EXIT_CLASS="no_progress"\nexit 1\n')
	assert _fields(_records(proc.stdout)[0])["exit_class"] == "no_progress"


def test_provenance_class_is_reported(tmp_path):
	# Issue #9842: a resolution whose regions match neither side escalates
	# with exit_class=provenance.
	proc = _run(tmp_path, 'RESOLVER_TERMINAL_EXIT_CLASS="provenance"\nexit 1\n')
	assert proc.returncode == 1
	assert _fields(_records(proc.stdout)[0])["exit_class"] == "provenance"
	assert "DISPATCH" in proc.stdout


def test_two_attempts_are_timed(tmp_path):
	body = (
		"_resolver_terminal_attempt_begin\n_resolver_terminal_attempt_end\n_resolver_terminal_attempt_end\n"
		"_resolver_terminal_attempt_begin\n"
		'RESOLVER_TERMINAL_EXIT_CLASS="markers"\nexit 1\n'
	)
	proc = _run(tmp_path, body)
	assert proc.returncode == 1
	fields = _fields(_records(proc.stdout)[0])
	assert fields["attempts"] == "2"
	assert re.fullmatch(r"\d+,\d+", fields["attempt_ms"]), fields["attempt_ms"]
	assert fields["exit_class"] == "markers"


def test_failing_date_still_emits_and_preserves_rc(tmp_path):
	# No usable clock at all: EPOCHREALTIME is read before `date` (issue
	# #9252), so it is unset too, as on bash < 5.
	body = "unset EPOCHREALTIME\ndate() { return 1; }\n_resolver_terminal_attempt_begin\nexit 5\n"
	proc = _run(tmp_path, body)
	assert proc.returncode == 5
	recs = _records(proc.stdout)
	assert len(recs) == 1
	fields = _fields(recs[0])
	assert fields["attempts"] == "1"
	assert fields["attempt_ms"] == "0"
	assert fields["rc"] == "5"
	assert "DISPATCH" in proc.stdout


def test_emitter_failure_does_not_change_rc_or_skip_dispatch(tmp_path):
	body = "_resolver_terminal_emit_record() { exit 9; }\nexit 4\n"
	proc = _run(tmp_path, body)
	assert proc.returncode == 4
	assert "DISPATCH" in proc.stdout


def test_path_guard_and_capture_exits_record_scope():
	src = _src()
	assert 'RESOLVER_TERMINAL_EXIT_CLASS="scope"\n  _resolver_fail_closed_for_conflict_paths "${resolver_conflict_path_report}"' in src
	assert 'RESOLVER_TERMINAL_EXIT_CLASS="scope"\n        _resolver_fail_closed_for_conflict_paths "${RUNTIME_DIR}/resolver_conflict_path_report.txt"' in src
	assert '_resolver_attempt_state capture || { RESOLVER_TERMINAL_EXIT_CLASS="scope"; exit 1; }' in src


def test_consumer_staging_branch_records_commit():
	src = _src()
	else_idx = src.index("    # Build per-file exclusions from scripts/.gitignore when present.")
	staged_idx = src.index('echo "Staged files before commit:"')
	branch = src[src.rindex("  else\n", 0, else_idx):staged_idx]
	assert 'RESOLVER_TERMINAL_EXIT_CLASS="commit"' in branch
	assert branch.index('RESOLVER_TERMINAL_EXIT_CLASS="commit"') < branch.index("git add -u")


def test_attempt_begin_clears_stale_counts(tmp_path):
	body = "_fp_count=3\n_marker_count=2\n_resolver_terminal_attempt_begin\nexit 1\n"
	proc = _run(tmp_path, body)
	assert proc.returncode == 1
	fields = _fields(_records(proc.stdout)[0])
	assert fields["fp_violations"] == "0"
	assert fields["markers"] == "unknown"


# wfopt-2026-11-28-2: fp_tier and integration_sync are appended at the end.


def test_new_fields_appended_at_end_in_order():
	body = _function("_resolver_terminal_emit_record")
	fmt = re.search(r"printf 'RESOLVER_TERMINAL ([^']*)\\n'", body)
	assert fmt
	assert fmt.group(1).endswith(" markers=%s fp_tier=%s integration_sync=%s head=%s base=%s prov_reason=%s")
	assert '"${_rt_markers}" "${_rt_fp_tier}" "${_rt_integration_sync}" "${_rt_head}" "${_rt_base}" "${_rt_prov_reason}"' in body
	assert "${RESOLVER_FP_VERIFICATION_TIER:-strict}" in body
	assert "${IS_INTEGRATION_SYNC:-false}" in body


def test_unset_tier_and_integration_sync_default(tmp_path):
	proc = _run(tmp_path, "exit 1\n")
	assert proc.returncode == 1
	fields = _fields(_records(proc.stdout)[0])
	assert list(fields)[-5:-3] == ["fp_tier", "integration_sync"]
	assert fields["fp_tier"] == "strict"
	assert fields["integration_sync"] == "false"
	assert fields["head"] == "unknown"
	assert fields["base"] == "unknown"


def test_empty_tier_defaults_to_strict(tmp_path):
	proc = _run(tmp_path, "exit 1\n", env={"RESOLVER_FP_VERIFICATION_TIER": ""})
	assert _fields(_records(proc.stdout)[0])["fp_tier"] == "strict"


@pytest.mark.parametrize("tier", ["bogus value", "strict exit_class=ok", "../ratio", "STRICT"])
def test_garbage_tier_is_unknown_without_token_injection(tmp_path, tier):
	proc = _run(tmp_path, f"RESOLVER_FP_VERIFICATION_TIER='{tier}'\nexit 1\n")
	assert proc.returncode == 1
	recs = _records(proc.stdout)
	assert len(recs) == 1
	fields = _fields(recs[0])
	assert list(fields) == RECORD_KEYS
	assert fields["fp_tier"] == "unknown"
	assert fields["exit_class"] == "other"
	assert "/" not in recs[0]


@pytest.mark.parametrize("tier", FP_TIERS)
def test_valid_tier_is_reported(tmp_path, tier):
	proc = _run(tmp_path, f'RESOLVER_FP_VERIFICATION_TIER="{tier}"\nexit 1\n')
	assert _fields(_records(proc.stdout)[0])["fp_tier"] == tier


@pytest.mark.parametrize(("value", "expected"), [("true", "true"), ("yes", "false"), ("false", "false"), ("TRUE", "false"), ("", "false")])
def test_integration_sync_normalised(tmp_path, value, expected):
	proc = _run(tmp_path, "exit 1\n", env={"IS_INTEGRATION_SYNC": value})
	assert _fields(_records(proc.stdout)[0])["integration_sync"] == expected


def test_custom_tier_preserves_rc_and_dispatch(tmp_path):
	proc = _run(
		tmp_path,
		'RESOLVER_FP_VERIFICATION_TIER="count_only"\nexit 6\n',
		env={"IS_INTEGRATION_SYNC": "true"},
	)
	assert proc.returncode == 6
	fields = _fields(_records(proc.stdout)[0])
	assert fields["rc"] == "6"
	assert fields["fp_tier"] == "count_only"
	assert fields["integration_sync"] == "true"
	assert "DISPATCH" in proc.stdout


# Refs #11680: head and base commit prefixes are appended at the end.


def test_head_base_appended_at_end_in_order():
	body = _function("_resolver_terminal_emit_record")
	fmt = re.search(r"printf 'RESOLVER_TERMINAL ([^']*)\\n'", body)
	assert fmt
	assert fmt.group(1).endswith(" fp_tier=%s integration_sync=%s head=%s base=%s prov_reason=%s")
	keys = [pair.split("=", 1)[0] for pair in fmt.group(1).split(" ")]
	assert keys == RECORD_KEYS
	assert body.rstrip().endswith('"${_rt_fp_tier}" "${_rt_integration_sync}" "${_rt_head}" "${_rt_base}" "${_rt_prov_reason}"\n}')
	assert "${RESOLVER_TERMINAL_HEAD_SHA:-}" in body
	assert "${RESOLVER_TERMINAL_BASE_SHA:-}" in body
	# The globals are initialised in the in-process state block, and capture
	# runs once after the trap install, outside the pinned if-block.
	state = _state_block()
	assert 'RESOLVER_TERMINAL_HEAD_SHA="unknown"\n' in state
	assert 'RESOLVER_TERMINAL_BASE_SHA="unknown"\n' in state
	src = _src()
	install = src.index("trap _resolver_exit_trap EXIT\nfi\n")
	capture = src.index('[ -n "${RESOLVER_TEST_REPAIR_RESULT_FILE}" ] || _resolver_terminal_capture_refs || true\n')
	assert install < capture
	assert src.count("_resolver_terminal_capture_refs || true") == 1


def test_head_base_valid_values_printed(tmp_path):
	body = 'RESOLVER_TERMINAL_HEAD_SHA="0123456789ab"\nRESOLVER_TERMINAL_BASE_SHA="fedcba987654"\nexit 1\n'
	proc = _run(tmp_path, body)
	assert proc.returncode == 1
	recs = _records(proc.stdout)
	assert len(recs) == 1
	fields = _fields(recs[0])
	assert list(fields) == RECORD_KEYS
	assert fields["head"] == "0123456789ab"
	assert fields["base"] == "fedcba987654"
	assert fields["rc"] == "1"
	assert "DISPATCH" in proc.stdout


@pytest.mark.parametrize("value", ["zzzz", "a" * 40, "0123456789AB", "abc def x=1", ""])
def test_head_base_non_sha_values_print_unknown(tmp_path, value):
	body = f"RESOLVER_TERMINAL_HEAD_SHA='{value}'\nRESOLVER_TERMINAL_BASE_SHA='{value}'\nexit 2\n"
	proc = _run(tmp_path, body)
	assert proc.returncode == 2
	recs = _records(proc.stdout)
	assert len(recs) == 1
	fields = _fields(recs[0])
	assert list(fields) == RECORD_KEYS
	assert fields["head"] == "unknown"
	assert fields["base"] == "unknown"
	assert fields["exit_class"] == "other"


def _git(repo: Path, *args: str) -> str:
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
	env.update({
		"GIT_CONFIG_GLOBAL": os.devnull,
		"GIT_CONFIG_NOSYSTEM": "1",
		"GIT_AUTHOR_NAME": "t",
		"GIT_AUTHOR_EMAIL": "t@example.invalid",
		"GIT_COMMITTER_NAME": "t",
		"GIT_COMMITTER_EMAIL": "t@example.invalid",
	})
	return subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True).stdout.strip()


def test_capture_refs_reads_head_and_merge_head(tmp_path):
	if shutil.which("git") is None:
		pytest.skip("git not available")
	repo = tmp_path / "repo"
	repo.mkdir()
	_git(repo, "init", "-q")
	(repo / "f.txt").write_text("one\n", encoding="utf-8")
	_git(repo, "add", "f.txt")
	_git(repo, "commit", "-q", "-m", "one")
	first = _git(repo, "rev-parse", "HEAD")
	(repo / "f.txt").write_text("two\n", encoding="utf-8")
	_git(repo, "commit", "-q", "-am", "two")
	second = _git(repo, "rev-parse", "HEAD")
	run_dir = tmp_path / "run"
	run_dir.mkdir()
	git_env = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

	# No MERGE_HEAD and no BASE_BRANCH: base is unknown.
	proc = _run(run_dir, "_resolver_terminal_capture_refs\nexit 1\n", env=git_env, cwd=repo)
	assert proc.returncode == 1
	fields = _fields(_records(proc.stdout)[0])
	assert fields["head"] == second[:12]
	assert fields["base"] == "unknown"

	# MERGE_HEAD present: base is its 12-character prefix.
	(repo / ".git" / "MERGE_HEAD").write_text(first + "\n", encoding="utf-8")
	proc = _run(run_dir, "_resolver_terminal_capture_refs\nexit 1\n", env=git_env, cwd=repo)
	fields = _fields(_records(proc.stdout)[0])
	assert fields["head"] == second[:12]
	assert fields["base"] == first[:12]
	assert "DISPATCH" in proc.stdout

	# Without MERGE_HEAD, falls back to refs/remotes/origin/<BASE_BRANCH>.
	(repo / ".git" / "MERGE_HEAD").unlink()
	_git(repo, "update-ref", "refs/remotes/origin/main", first)
	proc = _run(run_dir, "_resolver_terminal_capture_refs\nexit 1\n", env=dict(git_env, BASE_BRANCH="main"), cwd=repo)
	assert _fields(_records(proc.stdout)[0])["base"] == first[:12]
	# A hostile BASE_BRANCH fails the character-class guard.
	proc = _run(run_dir, "_resolver_terminal_capture_refs\nexit 1\n", env=dict(git_env, BASE_BRANCH="main x"), cwd=repo)
	assert _fields(_records(proc.stdout)[0])["base"] == "unknown"

	# Outside any repository both values are unknown and rc is preserved.
	outside = tmp_path / "outside"
	outside.mkdir()
	proc = _run(run_dir, "_resolver_terminal_capture_refs\nexit 3\n", env=dict(git_env, GIT_CEILING_DIRECTORIES=str(tmp_path)), cwd=outside)
	assert proc.returncode == 3
	fields = _fields(_records(proc.stdout)[0])
	assert fields["head"] == "unknown"
	assert fields["base"] == "unknown"


# Refs #12061: prov_reason tells the three provenance exits apart.


def test_prov_reason_appended_at_end_in_order():
	body = _function("_resolver_terminal_emit_record")
	fmt = re.search(r"printf 'RESOLVER_TERMINAL ([^']*)\\n'", body)
	assert fmt
	assert fmt.group(1).endswith(" head=%s base=%s prov_reason=%s")
	keys = [pair.split("=", 1)[0] for pair in fmt.group(1).split(" ")]
	assert keys == RECORD_KEYS and keys[-1] == "prov_reason"
	assert body.rstrip().endswith('"${_rt_base}" "${_rt_prov_reason}"\n}')
	assert "${RESOLVER_TERMINAL_PROV_REASON:-none}" in body


def test_prov_reason_default_none(tmp_path):
	assert 'RESOLVER_TERMINAL_PROV_REASON="none"\n' in _state_block()
	proc = _run(tmp_path, "exit 1\n")
	assert proc.returncode == 1
	recs = _records(proc.stdout)
	assert len(recs) == 1
	assert recs[0].endswith(" prov_reason=none")
	assert _fields(recs[0])["prov_reason"] == "none"


@pytest.mark.parametrize(
	("cg_reason", "expected"),
	[
		("prepush_fail", "prepush_fail"),
		("prepush_skipped", "prepush_skipped"),
		("prepush_unverified", "prepush_unverified"),
		("reverify_failed", "reverify_failed"),
		("commit_message_failed", "commit_msg_failed"),
		("bogus", "combined_other"),
		("", "combined_other"),
		("x y=1", "combined_other"),
	],
)
def test_combined_prov_reason_mapping(tmp_path, cg_reason, expected):
	body = (
		'RESOLVER_TERMINAL_EXIT_CLASS="provenance"\n'
		f"_resolver_terminal_combined_prov_reason '{cg_reason}'\n"
		"exit 1\n"
	)
	proc = _run(tmp_path, body)
	assert proc.returncode == 1
	recs = _records(proc.stdout)
	assert len(recs) == 1
	fields = _fields(recs[0])
	assert list(fields) == RECORD_KEYS
	assert fields["prov_reason"] == expected
	assert fields["exit_class"] == "provenance"
	assert "DISPATCH" in proc.stdout


def test_prov_reason_set_at_each_provenance_site():
	src = _src()
	gate_start = src.index("_resolver_combined_resolution_gate()\n{\n")
	gate = src[gate_start:src.index("\n}\n", gate_start)]
	# Site 1: the retryable prepush_unverified branch.
	retry_start = gate.index('if [ "${_cg_reason}" = "prepush_unverified" ]')
	retry = gate[retry_start:gate.index("exit 1", retry_start)]
	assert retry.index('RESOLVER_TERMINAL_EXIT_CLASS="provenance"') < retry.index('RESOLVER_TERMINAL_PROV_REASON="prepush_retry"')
	# Site 2: the park branch maps _cg_reason before parking; the park
	# argument itself is unchanged.
	park = gate.index('_resolver_provenance_park "combined_${_cg_reason}" "${_cg_rows}"')
	mapping = gate.index('_resolver_terminal_combined_prov_reason "${_cg_reason}"')
	assert gate.rindex('RESOLVER_TERMINAL_EXIT_CLASS="provenance"', 0, park) < mapping < park
	# Site 3: foreign hunks after the provenance retry budget runs out.
	block = src[src.index("if ! _verify_resolution_provenance; then"):]
	first_exit = block.index("exit 1")
	exit_class = block.index('RESOLVER_TERMINAL_EXIT_CLASS="provenance"')
	foreign = block.index('RESOLVER_TERMINAL_PROV_REASON="foreign_hunks"')
	park3 = block.index('_resolver_provenance_park "foreign_hunks"')
	assert exit_class < foreign < park3 < first_exit
	for token in PROV_REASONS:
		assert re.fullmatch(r"[a-z0-9_]{1,20}", token), token


@pytest.mark.parametrize("token", PROV_REASONS)
def test_prov_reason_tokens_printed_on_provenance(tmp_path, token):
	assert re.fullmatch(r"[a-z0-9_]{1,20}", token)
	proc = _run(tmp_path, f'RESOLVER_TERMINAL_EXIT_CLASS="provenance"\nRESOLVER_TERMINAL_PROV_REASON="{token}"\nexit 1\n')
	assert proc.returncode == 1
	fields = _fields(_records(proc.stdout)[0])
	assert list(fields) == RECORD_KEYS
	assert fields["prov_reason"] == token


@pytest.mark.parametrize("value", ["bogus", "combined_prepush_unverified", "x y=1", "FOREIGN_HUNKS", "../a"])
def test_prov_reason_garbage_prints_none(tmp_path, value):
	proc = _run(tmp_path, f"RESOLVER_TERMINAL_EXIT_CLASS=provenance\nRESOLVER_TERMINAL_PROV_REASON='{value}'\nexit 1\n")
	assert proc.returncode == 1
	recs = _records(proc.stdout)
	assert len(recs) == 1
	fields = _fields(recs[0])
	assert list(fields) == RECORD_KEYS
	assert fields["prov_reason"] == "none"
	assert "/" not in recs[0]


def test_prov_reason_none_unless_provenance(tmp_path):
	proc = _run(tmp_path, 'RESOLVER_TERMINAL_EXIT_CLASS="scope"\nRESOLVER_TERMINAL_PROV_REASON="foreign_hunks"\nexit 1\n')
	fields = _fields(_records(proc.stdout)[0])
	assert fields["exit_class"] == "scope"
	assert fields["prov_reason"] == "none"
	proc = _run(tmp_path, 'RESOLVER_TERMINAL_EXIT_CLASS="provenance"\nRESOLVER_TERMINAL_PROV_REASON="foreign_hunks"\nexit 0\n')
	assert proc.returncode == 0
	fields = _fields(_records(proc.stdout)[0])
	assert fields["exit_class"] == "ok"
	assert fields["prov_reason"] == "none"
	assert "DISPATCH" not in proc.stdout
