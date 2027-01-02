"""Fail-open telemetry for memory_record_run_event / memory_record_candidate.

The two shell wrappers in scripts/memory_helpers.sh used to emit only
``{"op":...,"ok":false,"fail_open":true,"source":"shell"}`` on failure. They
now append ``exit_code``, ``duration_ms`` and a fixed ``stderr_category``
token, never raw stderr text, and still return 0.
"""

from __future__ import annotations

import collections
import json
import os
import pathlib
import re
import shlex
import subprocess
import textwrap

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
HELPERS = REPO_ROOT / "scripts" / "memory_helpers.sh"
TELEMETRY_PREFIX = "AI_MEMORY_TELEMETRY: "

FUNCTIONS = {
	"memory_record_run_event": "record-run-event",
	"memory_record_candidate": "record-candidate",
}

STUB = textwrap.dedent(
	"""\
	import os
	import sys

	sys.stderr.write(os.environ.get("STUB_STDERR", ""))
	sys.stdout.write(os.environ.get("STUB_STDOUT", ""))
	sys.exit(int(os.environ.get("STUB_EXIT", "0")))
	"""
)


@pytest.fixture
def stub_dir(tmp_path):
	directory = tmp_path / "stub"
	directory.mkdir()
	(directory / "ai_memory.py").write_text(STUB, encoding="utf-8")
	return directory


def _run(tmp_path, stub_dir, fn, *, stderr="", stdout="", exit_code=0, enabled="true", path_prefix=None, prelude=""):
	tmpdir = tmp_path / "tmp"
	tmpdir.mkdir(exist_ok=True)
	env = dict(os.environ)
	env.update(
		{
			"AI_MEMORY_ENABLED": enabled,
			"PYTHONDONTWRITEBYTECODE": "1",
			"TMPDIR": str(tmpdir),
			"STUB_STDERR": stderr,
			"STUB_STDOUT": stdout,
			"STUB_EXIT": str(exit_code),
		}
	)
	if path_prefix is not None:
		env["PATH"] = f"{path_prefix}{os.pathsep}{env.get('PATH', '')}"
	script = (
		"set -euo pipefail\n"
		f"{prelude}"
		f'source "{HELPERS}"\n'
		f'MEMORY_SCRIPTS_DIR="{stub_dir}"\n'
		f"{fn} --x y\n"
		'echo "RC=$?"\n'
	)
	proc = subprocess.run(
		["bash", "-c", script],
		capture_output=True,
		text=True,
		env=env,
		cwd=str(tmp_path),
		check=False,
	)
	telemetry = [
		line[len(TELEMETRY_PREFIX):]
		for line in (proc.stdout + "\n" + proc.stderr).splitlines()
		if line.startswith(TELEMETRY_PREFIX)
	]
	return proc, telemetry, tmpdir


def _failure_lines(telemetry):
	return [raw for raw in telemetry if '"ok":false' in raw]


@pytest.mark.parametrize("fn", sorted(FUNCTIONS))
@pytest.mark.parametrize(
	("stderr", "category"),
	[
		(" ! [rejected]        ai-memory -> ai-memory (non-fast-forward)\n", "push_rejected"),
		("remote: Permission denied. The requested URL returned error: 403\n", "auth"),
		("fatal: Authentication failed for repo\n", "auth"),
		("fatal: Could not resolve host: github.com\n", "network"),
		("MemoryValidationError: bad\n", "validation"),
		# Real CLI output: ai_memory.py main() prints only the message.
		("AI_MEMORY_ERROR: run_id is required\n", "validation"),
		("AI_MEMORY_ERROR: metadata JSON must be an object\n", "validation"),
		("AI_MEMORY_ERROR: Unsupported memory category: x\n", "validation"),
		("AI_MEMORY_ERROR: Schema validation failed for candidate.v1.json:\n- bad\n", "validation"),
		("AI_MEMORY_ERROR: memory_root_relative escapes repository root: '../outside'\n", "validation"),
		("AI_MEMORY_ERROR: Retrieval profiles not found: /x/profiles.json\n", "validation"),
		("AI_MEMORY_ERROR: month_yyyy_mm must match YYYY-MM\n", "validation"),
		("AI_MEMORY_ERROR: Unable to read memory branch ai-memory: fatal: oops\n", "other"),
		("boom\n", "other"),
		("value 14030 unrelated\n", "other"),
		("HTTP 403: Resource not accessible by integration\n", "auth"),
		("403 Forbidden\n", "auth"),
		("http 403 forbidden\n", "auth"),
		("urllib.error.HTTPError: HTTP Error 403: Forbidden\n", "auth"),
		('Traceback (most recent call last):\n  File "ai_memory.py", line 403, in main\nKeyError: x\n', "other"),
		("", "none"),
		("error: failed to push some refs\nreturned error: 403\n", "push_rejected"),
	],
)
def test_failure_telemetry_fields(tmp_path, stub_dir, fn, stderr, category):
	op = FUNCTIONS[fn]
	proc, telemetry, tmpdir = _run(tmp_path, stub_dir, fn, stderr=stderr, exit_code=3)

	assert proc.returncode == 0, proc.stderr
	assert "RC=0" in proc.stdout
	failures = _failure_lines(telemetry)
	assert len(failures) == 1, telemetry
	raw = failures[0]
	assert raw.startswith(f'{{"op":"{op}","ok":false,"fail_open":true,"source":"shell",')
	data = json.loads(raw)
	assert data["op"] == op
	assert data["ok"] is False
	assert data["fail_open"] is True
	assert data["source"] == "shell"
	assert data["exit_code"] == 3
	assert isinstance(data["duration_ms"], int) and data["duration_ms"] >= 0
	assert data["stderr_category"] == category
	if stderr:
		assert stderr.strip().splitlines()[0] in proc.stderr
	assert f"::warning::memory {op} failed (fail-open) exit_code=3" in proc.stderr
	assert list(tmpdir.iterdir()) == []


@pytest.mark.parametrize("fn", sorted(FUNCTIONS))
def test_secrets_never_reach_telemetry(tmp_path, stub_dir, fn):
	stderr = "fatal: unable to access 'https://x:tok@github.com/o/r.git': ghp_FAKEtoken1234567890\n"
	proc, telemetry, _ = _run(tmp_path, stub_dir, fn, stderr=stderr, exit_code=1)

	assert proc.returncode == 0
	assert "ghp_FAKEtoken1234567890" in proc.stderr
	assert "https://x:tok@github.com" in proc.stderr
	assert telemetry
	for raw in telemetry:
		assert "ghp_FAKEtoken1234567890" not in raw
		assert "x:tok@" not in raw
	assert json.loads(_failure_lines(telemetry)[0])["stderr_category"] == "other"


@pytest.mark.parametrize("fn", sorted(FUNCTIONS))
def test_success_path_forwards_output_without_failure_telemetry(tmp_path, stub_dir, fn):
	proc, telemetry, tmpdir = _run(
		tmp_path,
		stub_dir,
		fn,
		stderr="AI_MEMORY_TELEMETRY: {\"op\":\"x\",\"ok\":true}\nsome log\n",
		stdout='{"ok": true}\n',
		exit_code=0,
	)

	assert proc.returncode == 0
	assert proc.stdout.startswith('{"ok": true}\n')
	assert "RC=0" in proc.stdout
	assert "some log" in proc.stderr
	assert _failure_lines(telemetry) == []
	assert "::warning::" not in proc.stderr
	assert list(tmpdir.iterdir()) == []


@pytest.mark.parametrize("fn", sorted(FUNCTIONS))
def test_mktemp_failure_reports_unavailable(tmp_path, stub_dir, fn):
	# A shell function shadows mktemp. A stub executable on PATH would be
	# skipped when the temp directory is mounted noexec.
	proc, telemetry, _ = _run(
		tmp_path, stub_dir, fn, stderr="fatal: Could not resolve host\n", exit_code=2, prelude="mktemp() { return 1; }\n"
	)

	assert proc.returncode == 0
	assert "RC=0" in proc.stdout
	assert "Could not resolve host" in proc.stderr
	data = json.loads(_failure_lines(telemetry)[0])
	assert data["stderr_category"] == "unavailable"
	assert data["exit_code"] == 2


@pytest.mark.parametrize("fn", sorted(FUNCTIONS))
def test_disabled_path_unchanged(tmp_path, stub_dir, fn):
	op = FUNCTIONS[fn]
	proc, telemetry, _ = _run(tmp_path, stub_dir, fn, stderr="boom\n", exit_code=5, enabled="false")

	assert proc.returncode == 0
	assert telemetry == [f'{{"op":"{op}","ok":true,"enabled":false,"source":"shell"}}']
	assert "boom" not in proc.stderr


# Force-tick fail-open payloads name the failed stage in a fixed
# stderr_category token (never a path, branch, SHA or stderr text).
FORCE_TICK_FUNCTIONS = {
	"memory_force_tick_get": "force-tick-get",
	"memory_force_tick_put": "force-tick-put",
}

FORCE_TICK_EXPECTED_CATEGORIES = {
	"force-tick-get": collections.Counter(["unknown_arg", "remote_url", "clone_failed", "decode_failed"]),
	"force-tick-put": collections.Counter(
		[
			"unknown_arg",
			"remote_url",
			"ensure_branch",
			"clone_failed",
			"stage_failed",
			"push_failed",
			"decode_failed",
		]
	),
}

# Same shape as scripts/collect_workflow_logs.py AI_MEMORY_TELEMETRY_TOKEN_RE.
FORCE_TICK_TOKEN_RE = re.compile(r"[a-z0-9_-]{1,64}")

FORCE_TICK_GIT_STUB = (
	"git() { case \"$1\" in "
	"ls-remote) printf 'deadbeef\\trefs/heads/ai-memory\\n';; "
	"clone) return 128;; "
	"*) command git \"$@\";; "
	"esac; }\n"
)


def _run_force_tick_helper(tmp_path, fn, args, *, prelude="", drop_env=()):
	tmpdir = tmp_path / "tmp"
	tmpdir.mkdir(exist_ok=True)
	env = dict(os.environ)
	for name in ("AI_MEMORY_BRANCH", "AI_MEMORY_ROOT", *drop_env):
		env.pop(name, None)
	env.update(
		{
			"AI_MEMORY_ENABLED": "true",
			"PYTHONDONTWRITEBYTECODE": "1",
			"TMPDIR": str(tmpdir),
		}
	)
	script = (
		"set -euo pipefail\n"
		f"{prelude}"
		f'source "{HELPERS}"\n'
		f"{fn} {args}\n"
		'echo "RC=$?"\n'
	)
	proc = subprocess.run(
		["bash", "-c", script],
		capture_output=True,
		text=True,
		env=env,
		cwd=str(tmp_path),
		check=False,
	)
	telemetry = [
		line[len(TELEMETRY_PREFIX):]
		for line in (proc.stdout + "\n" + proc.stderr).splitlines()
		if line.startswith(TELEMETRY_PREFIX)
	]
	return proc, telemetry


def _force_tick_args(tmp_path, fn, extra=""):
	args = "--tracking-issue 7"
	if fn == "memory_force_tick_put":
		record = tmp_path / "rec.json"
		record.write_text('{"last_dispatch_timestamp": "2026-12-24T00:00:00Z"}', encoding="utf-8")
		args += f' --record-file "{record}"'
	if extra:
		args = f"{extra} {args}"
	return args


def _single_force_tick_failure(telemetry, op):
	failures = _failure_lines(telemetry)
	assert len(failures) == 1, telemetry
	data = json.loads(failures[0])
	assert data["op"] == op
	assert data["ok"] is False
	assert data["fail_open"] is True
	assert data["source"] == "shell"
	return failures[0], data


def test_force_tick_fail_open_payloads_all_carry_stderr_category():
	found = {op: collections.Counter() for op in FORCE_TICK_EXPECTED_CATEGORIES}
	for line in HELPERS.read_text(encoding="utf-8").splitlines():
		if "_memory_telemetry '{\"op\":\"force-tick-" in line:
			payload = line.split("'", 2)[1]
		elif "_memory_telemetry \"$(printf '{\"op\":\"force-tick-" in line:
			# printf payloads carry one allowlisted %s token (clone_detail).
			payload = line.split("'", 2)[1].replace("%s", "none")
		else:
			continue
		data = json.loads(payload)
		if data.get("stderr_category") == "clone_failed":
			assert list(data)[-1] == "clone_detail", line
		if data["ok"] is True:
			assert "stderr_category" not in data, line
			continue
		assert data["fail_open"] is True, line
		category = data.get("stderr_category")
		assert isinstance(category, str) and FORCE_TICK_TOKEN_RE.fullmatch(category), line
		found[data["op"]][category] += 1
	assert found == FORCE_TICK_EXPECTED_CATEGORIES


@pytest.mark.parametrize("fn", sorted(FORCE_TICK_FUNCTIONS))
def test_force_tick_unknown_arg_category(tmp_path, fn):
	op = FORCE_TICK_FUNCTIONS[fn]
	proc, telemetry = _run_force_tick_helper(tmp_path, fn, "--bogus x")

	assert proc.returncode == 0, proc.stderr
	assert "RC=0" in proc.stdout
	assert '"ok": false' in proc.stdout
	_, data = _single_force_tick_failure(telemetry, op)
	assert data["stderr_category"] == "unknown_arg"


@pytest.mark.parametrize("fn", sorted(FORCE_TICK_FUNCTIONS))
def test_force_tick_remote_url_failure_category(tmp_path, fn):
	op = FORCE_TICK_FUNCTIONS[fn]
	proc, telemetry = _run_force_tick_helper(
		tmp_path, fn, _force_tick_args(tmp_path, fn), drop_env=("GH_PAT", "GH_TOKEN")
	)

	assert proc.returncode == 0, proc.stderr
	assert "RC=0" in proc.stdout
	assert '"ok": false' in proc.stdout
	raw, data = _single_force_tick_failure(telemetry, op)
	assert data["stderr_category"] == "remote_url"
	assert str(tmp_path) not in raw


@pytest.mark.parametrize("fn", sorted(FORCE_TICK_FUNCTIONS))
def test_force_tick_clone_failure_category(tmp_path, fn):
	op = FORCE_TICK_FUNCTIONS[fn]
	work = tmp_path / "work"
	work.mkdir()
	missing_remote = tmp_path / "missing.git"
	git_env = dict(os.environ)
	for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
		git_env.pop(name, None)
	subprocess.run(["git", "init", "--quiet", str(work)], check=True, env=git_env)
	subprocess.run(
		["git", "-C", str(work), "remote", "add", "origin", str(missing_remote)], check=True, env=git_env
	)

	proc, telemetry = _run_force_tick_helper(
		tmp_path,
		fn,
		_force_tick_args(tmp_path, fn, extra=f'--repo-root "{work}"'),
		prelude=FORCE_TICK_GIT_STUB,
		drop_env=("GH_PAT", "GH_TOKEN", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"),
	)

	assert proc.returncode == 0, proc.stderr
	assert "RC=0" in proc.stdout
	assert '"ok": false' in proc.stdout
	raw, data = _single_force_tick_failure(telemetry, op)
	assert data["stderr_category"] == "clone_failed"
	assert str(tmp_path) not in raw
	assert "ai-memory" not in raw
	assert "deadbeef" not in raw
	assert f"{op} failed to clone" in proc.stderr


FORCE_TICK_CLONE_STDERR_GIT_STUB = (
	"git() { case \"$1\" in "
	"ls-remote) printf 'deadbeef\\trefs/heads/ai-memory\\n';; "
	"clone) printf '%s' \"${FAKE_CLONE_STDERR:-}\" >&2; return 128;; "
	"*) command git \"$@\";; "
	"esac; }\n"
)

FORCE_TICK_CLONE_DETAIL_KEYS = ["op", "ok", "fail_open", "source", "stderr_category", "clone_detail"]


def _run_force_tick_clone_with_stderr(tmp_path, fn, clone_stderr, *, extra_prelude=""):
	work = tmp_path / "work"
	work.mkdir()
	git_env = dict(os.environ)
	for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
		git_env.pop(name, None)
	subprocess.run(["git", "init", "--quiet", str(work)], check=True, env=git_env)
	subprocess.run(
		["git", "-C", str(work), "remote", "add", "origin", str(tmp_path / "missing.git")],
		check=True,
		env=git_env,
	)
	prelude = f"export FAKE_CLONE_STDERR={shlex.quote(clone_stderr)}\n" + FORCE_TICK_CLONE_STDERR_GIT_STUB + extra_prelude
	return _run_force_tick_helper(
		tmp_path,
		fn,
		_force_tick_args(tmp_path, fn, extra=f'--repo-root "{work}"'),
		prelude=prelude,
		drop_env=("GH_PAT", "GH_TOKEN", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"),
	)


@pytest.mark.parametrize("fn", sorted(FORCE_TICK_FUNCTIONS))
@pytest.mark.parametrize(
	("clone_stderr", "token"),
	[
		("", "none"),
		("fatal: Authentication failed for 'https://x-access-token:SECRET@host/r'\n", "auth"),
		("fatal: unable to access 'https://host/r/': The requested URL returned error: 403\n", "auth"),
		("fatal: unable to access 'https://host/r/': The requested URL returned error: 401\n", "auth"),
		("fatal: could not read Username for 'https://github.com': terminal prompts disabled\n", "auth"),
		("warning: Could not find remote branch ai-memory to clone.\nfatal: Remote branch ai-memory not found in upstream origin\n", "not_found"),
		("remote: Repository not found.\n", "not_found"),
		("fatal: '/x/y' does not appear to be a git repository\n", "not_found"),
		("fatal: early EOF\n", "network"),
		("fatal: Could not resolve host: github.com\n", "network"),
		("error: RPC failed; curl 56 Recv failure: Connection reset by peer\n", "network"),
		("fatal: write error: No space left on device\n", "disk"),
		("fatal: error processing shallow info: 4\n", "shallow"),
		("weird failure\n", "other"),
		# Issue #12853: phrases that used to fall through to "other".
		("fatal: could not read Password for 'https://x-access-token@github.com': terminal prompts disabled\n", "auth"),
		("fatal: terminal prompts disabled\n", "auth"),
		("fatal: could not read Password for 'https://github.com': No such device or address\n", "auth"),
		("git@github.com: Permission denied (publickey).\n", "auth"),
		("fatal: remote error: upload-pack: not our ref deadbeef\n", "ref"),
		("fatal: couldn't find remote ref refs/heads/ai-memory\n", "ref"),
		("fatal: invalid refspec 'x'\n", "ref"),
		("fatal: could not create work tree dir '/x': Permission denied\n", "local_fs"),
		("error: unable to write file: Permission denied\n", "local_fs"),
		("fatal: could not create work tree dir '/x': No such file or directory\n", "local_fs"),
		("fatal: destination path '/x' already exists and is not an empty directory.\n", "local_fs"),
	],
)
def test_force_tick_clone_detail_token(tmp_path, fn, clone_stderr, token):
	op = FORCE_TICK_FUNCTIONS[fn]
	proc, telemetry = _run_force_tick_clone_with_stderr(tmp_path, fn, clone_stderr)

	assert proc.returncode == 0, proc.stderr
	assert "RC=0" in proc.stdout
	assert '"ok": false' in proc.stdout
	raw, data = _single_force_tick_failure(telemetry, op)
	assert list(data) == FORCE_TICK_CLONE_DETAIL_KEYS
	assert raw.startswith(f'{{"op":"{op}","ok":false,"fail_open":true,"source":"shell","stderr_category":"clone_failed",')
	assert data["stderr_category"] == "clone_failed"
	assert data["clone_detail"] == token
	assert f"{op} failed to clone" in proc.stderr
	# Both the clone tmp_dir and the stderr capture file are removed.
	assert list((tmp_path / "tmp").iterdir()) == []


# First match wins: none, auth, not_found, ref, network, disk, local_fs,
# shallow, other.
@pytest.mark.parametrize("fn", sorted(FORCE_TICK_FUNCTIONS))
@pytest.mark.parametrize(
	("clone_stderr", "token"),
	[
		("fatal: early EOF\nerror: unable to write file: Permission denied\n", "network"),
		("fatal: invalid refspec 'x'\nfatal: terminal prompts disabled\n", "auth"),
		("fatal: couldn't find remote ref refs/heads/x\nfatal: early EOF\n", "ref"),
		("fatal: error processing shallow info\nfatal: could not create work tree dir '/x'\n", "local_fs"),
	],
)
def test_force_tick_clone_detail_order(tmp_path, fn, clone_stderr, token):
	op = FORCE_TICK_FUNCTIONS[fn]
	proc, telemetry = _run_force_tick_clone_with_stderr(tmp_path, fn, clone_stderr)

	assert proc.returncode == 0, proc.stderr
	assert "RC=0" in proc.stdout
	_, data = _single_force_tick_failure(telemetry, op)
	assert data["clone_detail"] == token
	assert list((tmp_path / "tmp").iterdir()) == []


def test_force_tick_clone_detail_allowlists_pass_new_tokens():
	# The inner clone helper and the get/put failure paths each re-check the
	# token against an allowlist `case`; a block missing a new token would
	# rewrite it to "other".
	case_line_re = re.compile(r"^\s*none\|auth\|not_found\|[a-z_|]*\|unavailable\)\s*$")
	lines = [line for line in HELPERS.read_text(encoding="utf-8").splitlines() if case_line_re.match(line)]
	assert len(lines) == 3, lines
	for line in lines:
		tokens = line.strip().rstrip(")").split("|")
		assert "ref" in tokens, line
		assert "local_fs" in tokens, line


@pytest.mark.parametrize("fn", sorted(FORCE_TICK_FUNCTIONS))
def test_force_tick_clone_detail_never_leaks_stderr(tmp_path, fn):
	op = FORCE_TICK_FUNCTIONS[fn]
	clone_stderr = (
		"fatal: unable to access 'https://x-access-token:SECRET-SENTINEL-123@sentinel.example/o/r.git/': "
		"The requested URL returned error: 403\n"
	)
	proc, telemetry = _run_force_tick_clone_with_stderr(tmp_path, fn, clone_stderr)

	assert proc.returncode == 0, proc.stderr
	assert "RC=0" in proc.stdout
	for stream in (proc.stdout, proc.stderr):
		assert "SECRET-SENTINEL-123" not in stream
		assert "sentinel.example" not in stream
		assert "requested URL returned error" not in stream
	_, data = _single_force_tick_failure(telemetry, op)
	assert data["clone_detail"] == "auth"
	assert list((tmp_path / "tmp").iterdir()) == []


@pytest.mark.parametrize("fn", sorted(FORCE_TICK_FUNCTIONS))
def test_force_tick_clone_detail_mktemp_unavailable(tmp_path, fn):
	op = FORCE_TICK_FUNCTIONS[fn]
	mktemp_prelude = 'mktemp() { if [ "${1:-}" = "-d" ]; then command mktemp "$@"; else return 1; fi; }\n'
	proc, telemetry = _run_force_tick_clone_with_stderr(
		tmp_path, fn, "fatal: SECRET-SENTINEL-123 early EOF\n", extra_prelude=mktemp_prelude
	)

	assert proc.returncode == 0, proc.stderr
	assert "RC=0" in proc.stdout
	assert '"ok": false' in proc.stdout
	assert "SECRET-SENTINEL-123" not in proc.stdout
	assert "SECRET-SENTINEL-123" not in proc.stderr
	_, data = _single_force_tick_failure(telemetry, op)
	assert data["stderr_category"] == "clone_failed"
	assert data["clone_detail"] == "unavailable"
	assert list((tmp_path / "tmp").iterdir()) == []
