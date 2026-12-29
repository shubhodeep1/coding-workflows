"""Contract tests for the per-job gh call counter (issue #9887, GH_PAT budget part A).

Covers the canonical shim and summary under scripts/gh_call_counter/, their
embedded copies in scripts/gh_helpers.sh, gh_call_counter_install, and the
ordering invariant with the comment-signing shim (_ai_comment_sig_activate).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
SHIM = SCRIPTS / "gh_call_counter" / "gh"
SUMMARY = SCRIPTS / "gh_call_counter" / "gh-call-counter-summary"
HELPERS = SCRIPTS / "gh_helpers.sh"
UNKNOWN = "calls_in_job=unknown paginated_in_job=unknown calls_by_token=unknown paginated_pages=unknown"
LOG_LINE = re.compile(r"^v1 cmd=[a-z-]+ paginate=[01] token=(pat|github_token|other|app)( step=[A-Za-z0-9_-]{1,64})?$")
STEP_LINE = re.compile(
	r"^GH_PAT_STEP_CALLS job=[A-Za-z0-9_-]+ top=(none|unknown|[A-Za-z0-9_-]+:[0-9]+(,[A-Za-z0-9_-]+:[0-9]+){0,4})$"
)


def _embedded(marker: str) -> str:
	helpers = HELPERS.read_text()
	start = helpers.index(f"<<'{marker}'\n") + len(f"<<'{marker}'\n")
	end = helpers.index(f"\n{marker}\n", start) + 1
	return helpers[start:end]


def _base_env(tmp_path: Path, bin_dir: Path, **extra: str) -> dict[str, str]:
	env = {
		"PATH": f"{bin_dir}:/usr/bin:/bin",
		"HOME": str(tmp_path),
		"RUNNER_TEMP": str(tmp_path / "runner"),
		"GH_CALL_COUNTER_LOG": str(tmp_path / "counter.log"),
	}
	(tmp_path / "runner").mkdir(exist_ok=True)
	env.update(extra)
	return env


def _fake_gh(bin_dir: Path, body: str = "") -> Path:
	bin_dir.mkdir(parents=True, exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text(
		"#!/usr/bin/env bash\n"
		'printf "%s\\n" "real:$*" >> "${REAL_CALLS:-/dev/null}"\n'
		+ (body or 'cat >/dev/null\necho "out:$1"\necho "err:$2" >&2\nexit 7\n')
	)
	gh.chmod(0o755)
	return gh


def _counter_dir(tmp_path: Path) -> Path:
	"""Stage the canonical shim like the installer does (a gh_call_counter.* dir)."""
	directory = tmp_path / "runner" / "gh_call_counter.test"
	directory.mkdir(parents=True, exist_ok=True)
	for source in (SHIM, SUMMARY):
		target = directory / source.name
		shutil.copyfile(source, target)
		target.chmod(0o755)
	return directory


def _run(cmd: list[str] | str, env: dict[str, str], stdin: str = "") -> subprocess.CompletedProcess[str]:
	if isinstance(cmd, str):
		cmd = ["bash", "-c", cmd]
	return subprocess.run(cmd, env=env, input=stdin, capture_output=True, text=True, timeout=60)


def _log_lines(tmp_path: Path) -> list[str]:
	log = tmp_path / "counter.log"
	return log.read_text().splitlines() if log.exists() else []


# ---------------------------------------------------------------------------
# Parity
# ---------------------------------------------------------------------------

def test_embedded_shim_and_summary_match_canonical_files() -> None:
	assert _embedded("GH_CALL_COUNTER_SHIM") == SHIM.read_text(), "re-embed scripts/gh_call_counter/gh"
	assert _embedded("GH_CALL_COUNTER_SUMMARY") == SUMMARY.read_text(), (
		"re-embed scripts/gh_call_counter/gh-call-counter-summary"
	)


def test_canonical_files_are_executable() -> None:
	assert os.access(SHIM, os.X_OK) and os.access(SUMMARY, os.X_OK)


def test_counter_functions_are_defined_before_activate_only_return() -> None:
	helpers = HELPERS.read_text()
	early_return = helpers.index('if [ "${AI_COMMENT_SIG_ACTIVATE_ONLY:-}" = "1" ]; then')
	for name in (
		"gh_call_counter_install()", "_gh_call_counter_refront()", "gh_call_counter_summary()",
		"gh_call_counter_step_summary()",
	):
		assert helpers.index(f"\n{name}\n") < early_return, name


# ---------------------------------------------------------------------------
# Shim behaviour
# ---------------------------------------------------------------------------

def test_shim_counts_and_passes_everything_through(tmp_path: Path) -> None:
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir)
	counter = _counter_dir(tmp_path)
	env = _base_env(tmp_path, bin_dir, GH_TOKEN="ghp_SECRETVALUE", REAL_CALLS=str(tmp_path / "real"))
	env["PATH"] = f"{counter}:{env['PATH']}"
	result = _run(["gh", "api", "repos/o/r", "--paginate"], env, stdin="payload")
	assert result.returncode == 7
	assert result.stdout == "out:api\n" and result.stderr == "err:repos/o/r\n"
	second = _run(["gh", "pr", "list"], env)
	assert second.returncode == 7
	# Issue #11106: the paginated api call also logs its page count (the fake
	# target prints no debug request lines, so 0 pages).
	assert _log_lines(tmp_path) == [
		"v1 cmd=api paginate=1 token=pat step=unknown",
		"v1pages pages=0 step=unknown",
		"v1 cmd=pr paginate=0 token=pat step=unknown",
	]
	assert (tmp_path / "real").read_text().splitlines() == ["real:api repos/o/r --paginate", "real:pr list"]


def test_shim_passes_stdin_through(tmp_path: Path) -> None:
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir, body='cat\nexit 0\n')
	counter = _counter_dir(tmp_path)
	env = _base_env(tmp_path, bin_dir)
	env["PATH"] = f"{counter}:{env['PATH']}"
	result = _run(["gh", "issue", "comment", "--body-file", "-"], env, stdin="line1\nline2\n")
	assert result.returncode == 0 and result.stdout == "line1\nline2\n"


@pytest.mark.parametrize(
	("extra", "expected"),
	[
		({"GH_TOKEN": "x"}, "pat"),
		({"GITHUB_TOKEN": "y"}, "github_token"),
		({"GH_TOKEN": "", "GITHUB_TOKEN": "y"}, "github_token"),
		({}, "other"),
		({"GH_TOKEN": "x", "GH_CALL_COUNTER_TOKEN_KIND": "github_token"}, "github_token"),
		({"GITHUB_TOKEN": "y", "GH_CALL_COUNTER_TOKEN_KIND": "pat"}, "pat"),
		({"GH_TOKEN": "x", "GH_CALL_COUNTER_TOKEN_KIND": "bogus\nv1"}, "pat"),
	],
)
def test_shim_classifies_token_by_variable_name(tmp_path: Path, extra: dict[str, str], expected: str) -> None:
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir)
	counter = _counter_dir(tmp_path)
	env = _base_env(tmp_path, bin_dir, **extra)
	env["PATH"] = f"{counter}:{env['PATH']}"
	_run(["gh", "run", "list"], env)
	assert _log_lines(tmp_path) == [f"v1 cmd=run paginate=0 token={expected} step=unknown"]


@pytest.mark.parametrize(
	("action", "expected"),
	[
		("process_tracking", "process_tracking"),
		("__run_2", "__run_2"),
		("", "unknown"),
		("evil step\nv1 cmd=api", "evil_step_v1_cmd_api"),
		("x" * 100, "x" * 64),
		("::warning::hi", "__warning__hi"),
	],
)
def test_shim_records_sanitized_step(tmp_path: Path, action: str, expected: str) -> None:
	"""Issue #10567: the step id (GITHUB_ACTION) is a trailing, sanitized field."""
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir)
	counter = _counter_dir(tmp_path)
	env = _base_env(tmp_path, bin_dir, GH_TOKEN="x", GITHUB_ACTION=action)
	env["PATH"] = f"{counter}:{env['PATH']}"
	_run(["gh", "api", "x"], env)
	lines = _log_lines(tmp_path)
	assert lines == [f"v1 cmd=api paginate=0 token=pat step={expected}"]
	assert all(LOG_LINE.match(line) for line in lines)


def test_shim_never_logs_arguments_or_values(tmp_path: Path) -> None:
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir)
	counter = _counter_dir(tmp_path)
	secret = "ghp_TOPSECRET123"
	env = _base_env(tmp_path, bin_dir, GH_TOKEN=secret, GITHUB_TOKEN="ghs_OTHERSECRET")
	env["PATH"] = f"{counter}:{env['PATH']}"
	_run(["gh", "api", "-H", f"Authorization: token {secret}", "repos/o/r"], env)
	_run(["gh", "pr", "comment", "5", "--body", f"leak {secret}"], env)
	_run(["gh", "evil\nv1 cmd=api paginate=1 token=pat", "x"], env)
	_run(["gh", "cmd=api"], env)
	text = (tmp_path / "counter.log").read_text()
	assert "SECRET" not in text and "Authorization" not in text and "leak" not in text
	lines = text.splitlines()
	assert lines == [
		"v1 cmd=api paginate=0 token=pat step=unknown",
		"v1 cmd=pr paginate=0 token=pat step=unknown",
		"v1 cmd=other paginate=0 token=pat step=unknown",
		"v1 cmd=other paginate=0 token=pat step=unknown",
	]
	assert all(LOG_LINE.match(line) for line in lines)


APP_TOKEN = "ghs_APPSECRETVALUE123"


def _app_token_dir(tmp_path: Path, token: str = APP_TOKEN) -> Path:
	"""Write the App token file the way scripts/gh_app_read_token.sh does."""
	directory = tmp_path / "runner" / "gh-app-read"
	directory.mkdir(parents=True, exist_ok=True)
	(directory / "token").write_text(token)
	return directory


@pytest.mark.parametrize(
	("case", "expected"),
	[
		("gh_token_match", "app"),
		("github_token_only_match", "app"),
		("tag_other_match", "app"),
		("tag_github_token_match", "github_token"),
		("tag_app_alone", "app"),
		("mismatch", "pat"),
		("switch_unset", "pat"),
		("switch_false", "pat"),
		("switch_upper", "app"),
		("token_symlink", "pat"),
		("dir_relative", "pat"),
		("gh_token_differs_github_token_matches", "pat"),
		("default_dir_match", "app"),
		("token_with_trailing_newline_match", "app"),
	],
)
def test_shim_counts_app_token_by_token_file(tmp_path: Path, case: str, expected: str) -> None:
	"""Issue #12529: a call made with the App token counts as `app`."""
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir)
	counter = _counter_dir(tmp_path)
	app_dir = _app_token_dir(tmp_path)
	extra: dict[str, str] = {"GH_APP_READ_ENABLED": "true", "GH_APP_READ_TOKEN_DIR": str(app_dir), "GH_TOKEN": APP_TOKEN}
	if case == "github_token_only_match":
		extra.pop("GH_TOKEN")
		extra["GITHUB_TOKEN"] = APP_TOKEN
	elif case == "tag_other_match":
		extra["GH_CALL_COUNTER_TOKEN_KIND"] = "other"
	elif case == "tag_github_token_match":
		extra["GH_CALL_COUNTER_TOKEN_KIND"] = "github_token"
	elif case == "tag_app_alone":
		extra = {"GH_CALL_COUNTER_TOKEN_KIND": "app", "GH_TOKEN": "ghp_pat"}
	elif case == "mismatch":
		extra["GH_TOKEN"] = "ghp_pat"
	elif case == "switch_unset":
		extra.pop("GH_APP_READ_ENABLED")
	elif case == "switch_false":
		extra["GH_APP_READ_ENABLED"] = "false"
	elif case == "switch_upper":
		extra["GH_APP_READ_ENABLED"] = "TRUE"
	elif case == "token_symlink":
		real = tmp_path / "real_token"
		real.write_text(APP_TOKEN)
		(app_dir / "token").unlink()
		(app_dir / "token").symlink_to(real)
	elif case == "dir_relative":
		extra["GH_APP_READ_TOKEN_DIR"] = "runner/gh-app-read"
	elif case == "gh_token_differs_github_token_matches":
		extra["GH_TOKEN"] = "ghp_pat"
		extra["GITHUB_TOKEN"] = APP_TOKEN
	elif case == "default_dir_match":
		extra.pop("GH_APP_READ_TOKEN_DIR")
	elif case == "token_with_trailing_newline_match":
		(app_dir / "token").write_text(APP_TOKEN + "\n")
		extra["GH_TOKEN"] = APP_TOKEN + "\n"
	env = _base_env(tmp_path, bin_dir, **extra)
	env["PATH"] = f"{counter}:{env['PATH']}"
	result = subprocess.run(["gh", "api", "x"], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60)
	assert result.returncode == 7 and result.stdout == "out:api\n"
	lines = _log_lines(tmp_path)
	assert lines == [f"v1 cmd=api paginate=0 token={expected} step=unknown"]
	assert all(LOG_LINE.match(line) for line in lines)


def test_shim_app_token_file_over_cap_does_not_match(tmp_path: Path) -> None:
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir)
	counter = _counter_dir(tmp_path)
	long_token = "a" * 5000
	app_dir = _app_token_dir(tmp_path, long_token)
	env = _base_env(tmp_path, bin_dir, GH_APP_READ_ENABLED="true", GH_APP_READ_TOKEN_DIR=str(app_dir),
		GH_TOKEN=long_token[:4097])
	env["PATH"] = f"{counter}:{env['PATH']}"
	_run(["gh", "api", "x"], env)
	assert _log_lines(tmp_path) == ["v1 cmd=api paginate=0 token=pat step=unknown"]


def test_shim_never_writes_app_token(tmp_path: Path) -> None:
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir, body="cat >/dev/null\nexit 0\n")
	counter = _counter_dir(tmp_path)
	app_dir = _app_token_dir(tmp_path)
	env = _base_env(tmp_path, bin_dir, GH_APP_READ_ENABLED="true", GH_APP_READ_TOKEN_DIR=str(app_dir),
		GH_TOKEN=APP_TOKEN, SHELLOPTS="xtrace")
	env["PATH"] = f"{counter}:{env['PATH']}"
	outputs = []
	for argv in (["gh", "api", "x"], ["gh", "api", "--paginate", "x"], ["gh", "pr", "list"]):
		result = _run(argv, env)
		assert result.returncode == 0
		outputs.append(result.stdout + result.stderr)
	text = (tmp_path / "counter.log").read_text()
	assert "APPSECRET" not in text
	assert all("APPSECRET" not in output for output in outputs)
	lines = text.splitlines()
	assert lines == [
		"v1 cmd=api paginate=0 token=app step=unknown",
		"v1 cmd=api paginate=1 token=app step=unknown",
		"v1pages pages=0 step=unknown",
		"v1 cmd=pr paginate=0 token=app step=unknown",
	]


def test_kill_switch_execs_target_without_logging(tmp_path: Path) -> None:
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir)
	counter = _counter_dir(tmp_path)
	env = _base_env(tmp_path, bin_dir, GH_CALL_COUNTER_ENABLED="false")
	env["PATH"] = f"{counter}:{env['PATH']}"
	result = _run(["gh", "api", "x"], env)
	assert result.returncode == 7 and result.stdout == "out:api\n"
	assert _log_lines(tmp_path) == []


def test_shim_exits_127_without_another_gh(tmp_path: Path) -> None:
	counter = _counter_dir(tmp_path)
	empty = tmp_path / "empty"
	empty.mkdir()
	env = _base_env(tmp_path, empty)
	env["PATH"] = f"{counter}:{empty}"
	result = subprocess.run(["/bin/bash", str(counter / "gh"), "api"], env=env, capture_output=True, text=True, timeout=30)
	assert result.returncode == 127
	assert "GH_CALL_COUNTER shim" in result.stderr


def test_shim_survives_unwritable_log(tmp_path: Path) -> None:
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir)
	counter = _counter_dir(tmp_path)
	env = _base_env(tmp_path, bin_dir, GH_CALL_COUNTER_LOG=str(tmp_path / "missing-dir" / "log"))
	env["PATH"] = f"{counter}:{env['PATH']}"
	result = _run(["gh", "api", "x"], env)
	assert result.returncode == 7 and result.stdout == "out:api\n" and result.stderr == "err:x\n"


# ---------------------------------------------------------------------------
# Page counting (issue #11106)
# ---------------------------------------------------------------------------

_DEBUG_GH_BODY = (
	'printf "%s" "debug=${GH_DEBUG:-}" >> "${DEBUG_SEEN:-/dev/null}"\n'
	'printf "stdin:%s\\n" "$(cat)"\n'
	'printf "{\\"a\\":1}\\n"\n'
	'if [ -n "${GH_DEBUG:-}" ]; then\n'
	'  for n in 1 2 3; do\n'
	'    echo "* Request at 2026-12-11 03:00:0${n}" >&2\n'
	'    echo "* Request to https://api.github.com/repos/o/r/issues?page=${n}" >&2\n'
	'    echo "* Request took 12ms" >&2\n'
	'  done\n'
	'fi\n'
	'echo "real error line" >&2\n'
	'exit 3\n'
)


def test_shim_counts_pages_of_paginated_api_calls(tmp_path: Path) -> None:
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir, body=_DEBUG_GH_BODY)
	counter = _counter_dir(tmp_path)
	env = _base_env(tmp_path, bin_dir, GH_TOKEN="x", GITHUB_ACTION="process_tracking",
		DEBUG_SEEN=str(tmp_path / "debug_seen"))
	env["PATH"] = f"{counter}:{env['PATH']}"
	result = _run(["gh", "api", "--paginate", "repos/o/r/issues"], env, stdin="payload")
	assert result.returncode == 3
	assert result.stdout == 'stdin:payload\n{"a":1}\n'
	assert result.stderr == "real error line\n"
	assert (tmp_path / "debug_seen").read_text() == "debug=1"
	assert _log_lines(tmp_path) == [
		"v1 cmd=api paginate=1 token=pat step=process_tracking",
		"v1pages pages=3 step=process_tracking",
	]
	# The request URLs are counted, never logged.
	assert "api.github.com" not in (tmp_path / "counter.log").read_text()


@pytest.mark.parametrize(
	("argv", "extra"),
	[
		(["gh", "api", "repos/o/r"], {}),
		(["gh", "pr", "list", "--paginate"], {}),
		(["gh", "api", "--paginate", "repos/o/r"], {"GH_DEBUG": "api"}),
		(["gh", "api", "--paginate", "repos/o/r"], {"GH_CALL_COUNTER_PAGES_ENABLED": "false"}),
	],
)
def test_shim_does_not_wrap_other_calls(tmp_path: Path, argv: list[str], extra: dict[str, str]) -> None:
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir, body=_DEBUG_GH_BODY)
	counter = _counter_dir(tmp_path)
	env = _base_env(tmp_path, bin_dir, GH_TOKEN="x", DEBUG_SEEN=str(tmp_path / "debug_seen"), **extra)
	env["PATH"] = f"{counter}:{env['PATH']}"
	result = _run(argv, env)
	assert result.returncode == 3
	lines = _log_lines(tmp_path)
	assert len(lines) == 1 and lines[0].startswith("v1 cmd=")
	# The caller's own GH_DEBUG (or none) reaches gh unchanged.
	assert (tmp_path / "debug_seen").read_text() == f"debug={extra.get('GH_DEBUG', '')}"
	if extra.get("GH_DEBUG"):
		assert "* Request to " in result.stderr


def test_shim_page_wrap_survives_unwritable_log(tmp_path: Path) -> None:
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir, body=_DEBUG_GH_BODY)
	counter = _counter_dir(tmp_path)
	env = _base_env(tmp_path, bin_dir, GH_CALL_COUNTER_LOG=str(tmp_path / "missing-dir" / "log"))
	env["PATH"] = f"{counter}:{env['PATH']}"
	result = _run(["gh", "api", "--paginate", "x"], env)
	assert result.returncode == 3 and result.stderr == "real error line\n"


def test_summary_paginated_pages_sum_and_lower_bound(tmp_path: Path) -> None:
	log = tmp_path / "counter.log"
	log.write_text(
		"v1 cmd=api paginate=1 token=pat step=a\n"
		"v1pages pages=4 step=a\n"
		"v1 cmd=api paginate=1 token=pat step=a\n"
		"v1pages pages=2 step=a\n"
		# A paginated call without a page line (older shim) counts one page.
		"v1 cmd=api paginate=1 token=pat\n"
		"v1 cmd=pr paginate=0 token=github_token step=b\n"
		"v1pages pages=x step=a\n"
		"v1pages pages=9 step=bad!\n"
	)
	env = {"PATH": "/usr/bin:/bin", "GH_CALL_COUNTER_LOG": str(log)}
	result = _run([str(SUMMARY)], env)
	assert result.returncode == 0
	assert result.stdout == (
		"calls_in_job=4 paginated_in_job=3 calls_by_token=pat:3,github_token:1,other:0,app:0 paginated_pages=7\n"
	)
	# v1pages lines never count as calls in --steps mode either.
	steps = _run([str(SUMMARY), "--steps", "poll"], env)
	assert steps.stdout == "GH_PAT_STEP_CALLS job=poll top=a:2,b:1,unknown:1\n"


def test_summary_counts_app_kind_last(tmp_path: Path) -> None:
	"""Issue #12529: app is counted and printed after the first three kinds."""
	log = tmp_path / "counter.log"
	log.write_text(
		"v1 cmd=api paginate=0 token=app step=poll\n"
		"v1 cmd=api paginate=1 token=app step=poll\n"
		"v1pages pages=3 step=poll\n"
		"v1 cmd=api paginate=0 token=app\n"
		# Old-format lines (no app, no step) still count.
		"v1 cmd=pr paginate=0 token=pat\n"
		"v1 cmd=pr paginate=0 token=github_token step=scan\n"
		"v1 cmd=pr paginate=0 token=other step=scan\n"
		"v1 cmd=api paginate=0 token=App step=poll\n"
		"v1 cmd=api paginate=0 token=apps step=poll\n"
	)
	env = {"PATH": "/usr/bin:/bin", "GH_CALL_COUNTER_LOG": str(log)}
	result = _run([str(SUMMARY)], env)
	assert result.returncode == 0
	assert result.stdout == (
		"calls_in_job=6 paginated_in_job=1 calls_by_token=pat:1,github_token:1,other:1,app:3 paginated_pages=3\n"
	)
	steps = _run([str(SUMMARY), "--steps", "poll"], env)
	assert steps.stdout == "GH_PAT_STEP_CALLS job=poll top=poll:2,scan:2,unknown:2\n"
	# The shell helper accepts the four-kind value unchanged.
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	shutil.copyfile(SUMMARY, bin_dir / "gh-call-counter-summary")
	(bin_dir / "gh-call-counter-summary").chmod(0o755)
	helper = _run(f'source "{HELPERS}"\ngh_call_counter_summary\n', _base_env(tmp_path, bin_dir))
	assert helper.stdout == result.stdout


def test_summary_helper_accepts_three_and_four_key_forms(tmp_path: Path) -> None:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	for output in (
		"calls_in_job=1 paginated_in_job=0 calls_by_token=pat:1,github_token:0,other:0",
		"calls_in_job=1 paginated_in_job=0 calls_by_token=pat:1,github_token:0,other:0 paginated_pages=0",
	):
		summary = bin_dir / "gh-call-counter-summary"
		summary.write_text(f"#!/usr/bin/env bash\necho '{output}'\n")
		summary.chmod(0o755)
		result = _run(f'source "{HELPERS}"\ngh_call_counter_summary\n', _base_env(tmp_path, bin_dir))
		assert result.stdout.strip() == output
	summary.write_text("#!/usr/bin/env bash\necho 'calls_in_job=1 junk'\n")
	result = _run(f'source "{HELPERS}"\ngh_call_counter_summary\n', _base_env(tmp_path, bin_dir))
	assert result.stdout.strip() == UNKNOWN


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

def test_summary_counts_and_skips_malformed_lines(tmp_path: Path) -> None:
	log = tmp_path / "counter.log"
	log.write_text(
		"v1 cmd=api paginate=1 token=pat\n"
		"v1 cmd=pr paginate=0 token=github_token\n"
		"v1 cmd=issue paginate=0 token=other\n"
		"v1 cmd=api paginate=0 token=pat\n"
		"garbage line\n"
		"v1 cmd=api paginate=2 token=pat\n"
		"v1 cmd=api paginate=1 token=secret\n"
	)
	result = _run([str(SUMMARY)], {"PATH": "/usr/bin:/bin", "GH_CALL_COUNTER_LOG": str(log)})
	assert result.returncode == 0
	assert result.stdout == "calls_in_job=4 paginated_in_job=1 calls_by_token=pat:2,github_token:1,other:1,app:0 paginated_pages=1\n"


def test_summary_default_output_counts_old_and_new_lines(tmp_path: Path) -> None:
	"""Issue #10567: lines with the step field count; the default output is unchanged."""
	log = tmp_path / "counter.log"
	log.write_text(
		"v1 cmd=api paginate=1 token=pat\n"
		"v1 cmd=api paginate=0 token=pat step=process_tracking\n"
		"v1 cmd=pr paginate=1 token=github_token step=unblock_scan\n"
		"v1 cmd=pr paginate=0 token=other step=bad!step\n"
		"v1 cmd=pr paginate=0 token=other step=\n"
	)
	result = _run([str(SUMMARY)], {"PATH": "/usr/bin:/bin", "GH_CALL_COUNTER_LOG": str(log)})
	assert result.returncode == 0
	assert result.stdout == "calls_in_job=3 paginated_in_job=2 calls_by_token=pat:2,github_token:1,other:0,app:0 paginated_pages=2\n"


def test_summary_steps_mode_top_five(tmp_path: Path) -> None:
	log = tmp_path / "counter.log"
	lines = (
		["v1 cmd=api paginate=0 token=pat step=process_tracking"] * 4
		+ ["v1 cmd=api paginate=0 token=pat step=unblock_scan"] * 3
		+ ["v1 cmd=api paginate=0 token=pat"] * 2
		+ ["v1 cmd=api paginate=0 token=pat step=b"]
		+ ["v1 cmd=api paginate=0 token=pat step=a"]
		+ ["v1 cmd=api paginate=0 token=pat step=c"]
		+ ["garbage", "v1 cmd=api paginate=0 token=pat step=bad!x"]
	)
	log.write_text("\n".join(lines) + "\n")
	env = {"PATH": "/usr/bin:/bin", "GH_CALL_COUNTER_LOG": str(log)}
	result = _run([str(SUMMARY), "--steps", "poll"], env)
	assert result.returncode == 0
	assert result.stdout == "GH_PAT_STEP_CALLS job=poll top=process_tracking:4,unblock_scan:3,unknown:2,a:1,b:1\n"
	assert STEP_LINE.match(result.stdout.strip())
	# The job is sanitized like the step; empty becomes unknown.
	result = _run([str(SUMMARY), "--steps", "po ll\nx"], env)
	assert result.stdout.startswith("GH_PAT_STEP_CALLS job=po_ll_x top=")
	result = _run([str(SUMMARY), "--steps", ""], env)
	assert result.stdout.startswith("GH_PAT_STEP_CALLS job=unknown top=")


def test_summary_steps_mode_empty_and_missing_log(tmp_path: Path) -> None:
	empty = tmp_path / "empty.log"
	empty.write_text("garbage\n")
	result = _run([str(SUMMARY), "--steps", "poll"], {"PATH": "/usr/bin:/bin", "GH_CALL_COUNTER_LOG": str(empty)})
	assert result.returncode == 0 and result.stdout == "GH_PAT_STEP_CALLS job=poll top=none\n"
	result = _run([str(SUMMARY), "--steps", "poll"], {"PATH": "/usr/bin:/bin", "GH_CALL_COUNTER_LOG": str(tmp_path / "none")})
	assert result.returncode == 0 and result.stdout == "GH_PAT_STEP_CALLS job=poll top=unknown\n"


def test_step_summary_helper_and_budget_end_line(tmp_path: Path) -> None:
	"""gh_pat_budget end keeps its GH_PAT_BUDGET line and adds GH_PAT_STEP_CALLS after it."""
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir, body=(
		'if [ "${1:-}" = "api" ]; then echo \'{"resources":{"core":{"remaining":900,"reset":1000}}}\'; fi\nexit 0\n'
	))
	env = _base_env(tmp_path, bin_dir, GH_TOKEN="x")
	script = f'''source "{HELPERS}"
gh_call_counter_step_summary poll
gh_call_counter_install 2>/dev/null
GITHUB_ACTION=process_tracking gh pr list
GITHUB_ACTION=process_tracking gh pr view 1
gh issue list
gh_pat_budget end orchestrate_poll poll "{tmp_path / 'snap'}"
'''
	result = _run(script, env)
	assert result.returncode == 0, result.stderr
	out = result.stdout.splitlines()
	assert out[0] == "GH_PAT_STEP_CALLS job=poll top=unknown"
	assert out[-2] == (
		"GH_PAT_BUDGET phase=end workflow=orchestrate_poll job=poll remaining=900 reset=1000 used_in_job=unknown "
		"calls_in_job=3 paginated_in_job=0 calls_by_token=pat:3,github_token:0,other:0,app:0 paginated_pages=0"
	)
	assert out[-1] == "GH_PAT_STEP_CALLS job=poll top=process_tracking:2,unknown:1"


_CORE_HEADER_GH_BODY = (
	'if [ "${1:-} ${2:-} ${3:-}" = "api -i repos/o/r" ]; then\n'
	'  printf "HTTP/2.0 %s OK\\r\\nx-ratelimit-resource: core\\r\\nx-ratelimit-remaining: 120\\r\\n'
	'x-ratelimit-reset: 2000\\r\\n\\r\\n{}\\n" "${HDR_STATUS:-200}"\n'
	'  exit 0\n'
	'fi\n'
	'if [ "${1:-} ${2:-} ${3:-}" = "api -i rate_limit" ]; then\n'
	'  printf "HTTP/2.0 200 OK\\r\\n\\r\\n{\\"resources\\":{\\"core\\":{\\"remaining\\":900,\\"reset\\":1000}}}\\n"\n'
	'  exit 0\n'
	'fi\n'
	'exit 1\n'
)


def test_gh_pat_budget_end_prefers_core_headers(tmp_path: Path) -> None:
	"""Issue #12355: the end line shows the core headers' count, not /rate_limit's."""
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir, body=_CORE_HEADER_GH_BODY)
	snap = tmp_path / "snap"
	# Same reset as the header value: used_in_job still stays unknown, since the
	# start snapshot came from /rate_limit.
	snap.write_text("130 2000\n")
	env = _base_env(tmp_path, bin_dir, GH_TOKEN="x", GITHUB_REPOSITORY="o/r", REAL_CALLS=str(tmp_path / "real"))
	result = _run(f'source "{HELPERS}"\ngh_pat_budget end orchestrate_poll poll "{snap}"\n', env)
	assert result.returncode == 0, result.stderr
	out = result.stdout.splitlines()
	assert out[0] == (
		f"GH_PAT_BUDGET phase=end workflow=orchestrate_poll job=poll remaining=120 reset=2000 used_in_job=unknown {UNKNOWN}"
	)
	assert out[1] == "GH_PAT_STEP_CALLS job=poll top=unknown"
	assert "GH_CORE_BUDGET_READ outcome=ok" in result.stderr
	# The /rate_limit read is skipped when the headers answer.
	assert (tmp_path / "real").read_text().splitlines() == ["real:api -i repos/o/r"]


def test_gh_pat_budget_end_header_failure_keeps_rate_limit_line(tmp_path: Path) -> None:
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir, body=_CORE_HEADER_GH_BODY)
	snap = tmp_path / "snap"
	snap.write_text("950 1000\n")
	env = _base_env(tmp_path, bin_dir, GH_TOKEN="x", GITHUB_REPOSITORY="o/r", HDR_STATUS="500")
	result = _run(f'source "{HELPERS}"\ngh_pat_budget end orchestrate_poll poll "{snap}"\n', env)
	assert result.returncode == 0, result.stderr
	assert result.stdout.splitlines()[0] == (
		f"GH_PAT_BUDGET phase=end workflow=orchestrate_poll job=poll remaining=900 reset=1000 used_in_job=50 {UNKNOWN}"
	)
	assert "GH_CORE_BUDGET_READ outcome=fallback reason=status_500" in result.stderr
	# The start phase never uses the header read.
	start = _run(f'source "{HELPERS}"\ngh_pat_budget start orchestrate_poll poll "{snap}"\n',
		{**env, "HDR_STATUS": "200"})
	assert start.stdout.strip() == (
		"GH_PAT_BUDGET phase=start workflow=orchestrate_poll job=poll remaining=900 reset=1000 used_in_job=unknown"
	)
	assert snap.read_text() == "900 1000\n"


def test_summary_reports_unknown_without_log(tmp_path: Path) -> None:
	result = _run([str(SUMMARY)], {"PATH": "/usr/bin:/bin", "GH_CALL_COUNTER_LOG": str(tmp_path / "none")})
	assert result.returncode == 0 and result.stdout == f"{UNKNOWN}\n"
	empty = tmp_path / "empty.log"
	empty.write_text("")
	result = _run([str(SUMMARY)], {"PATH": "/usr/bin:/bin", "GH_CALL_COUNTER_LOG": str(empty)})
	assert result.stdout == "calls_in_job=0 paginated_in_job=0 calls_by_token=pat:0,github_token:0,other:0,app:0 paginated_pages=0\n"


# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------

def test_install_is_idempotent_and_persists_only_the_dir(tmp_path: Path) -> None:
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir)
	github_path = tmp_path / "github_path"
	github_path.write_text("")
	env = _base_env(tmp_path, bin_dir, GITHUB_PATH=str(github_path), GH_TOKEN="x")
	(tmp_path / "counter.log").write_text("v1 cmd=api paginate=0 token=pat\n")
	script = f'''source "{HELPERS}"
gh_call_counter_install
gh_call_counter_install
printf '%s\\n' "${{PATH}}"
gh run list >/dev/null 2>&1 || true
gh_call_counter_summary
'''
	result = _run(script, env)
	assert result.returncode == 0, result.stderr
	assert result.stderr.count("GH_CALL_COUNTER outcome=active dir=") == 2
	persisted = github_path.read_text().splitlines()
	assert len(persisted) == 1 and "/gh_call_counter." in persisted[0]
	out = result.stdout.splitlines()
	assert out[0].split(":")[0] == persisted[0]
	assert out[0].count("/gh_call_counter.") == 1
	# The first install truncated the stale log; one call was counted after it.
	assert out[-1] == "calls_in_job=1 paginated_in_job=0 calls_by_token=pat:1,github_token:0,other:0,app:0 paginated_pages=0"
	# A later step: PATH already carries the dir, so nothing new is written.
	later_env = {**env, "PATH": f"{persisted[0]}:{env['PATH']}"}
	later = _run(f'source "{HELPERS}"\ngh_call_counter_install\ngh_call_counter_summary\n', later_env)
	assert later.returncode == 0
	assert github_path.read_text().splitlines() == persisted
	assert later.stdout.strip().startswith("calls_in_job=1 ")


def test_install_disabled_is_a_noop(tmp_path: Path) -> None:
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir)
	github_path = tmp_path / "github_path"
	github_path.write_text("")
	env = _base_env(tmp_path, bin_dir, GITHUB_PATH=str(github_path), GH_CALL_COUNTER_ENABLED="false")
	result = _run(f'source "{HELPERS}"\ngh_call_counter_install\ngh_call_counter_summary\n', env)
	assert result.returncode == 0
	assert "GH_CALL_COUNTER outcome=disabled" in result.stderr
	assert github_path.read_text() == ""
	assert result.stdout.strip() == UNKNOWN


def test_install_tolerates_mktemp_failure(tmp_path: Path) -> None:
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir)
	env = _base_env(tmp_path, bin_dir)
	result = _run(f'source "{HELPERS}"\nmktemp() {{ return 1; }}\ngh_call_counter_install; echo rc=$?\n', env)
	assert result.returncode == 0 and "rc=0" in result.stdout
	assert "GH_CALL_COUNTER outcome=inactive reason=mktemp_failed" in result.stderr


# ---------------------------------------------------------------------------
# Chaining with the comment-signing shim
# ---------------------------------------------------------------------------

def _stub_signer(env: dict[str, str]) -> str:
	return (
		'stub="${AI_COMMENT_SIG_SHIM_DIR}/comment_signature.py"\n'
		"printf '%s\\n' 'import os, sys' "
		"'open(os.environ[\"SIGNED_LOG\"], \"a\").write(\"signed:\" + \" \".join(sys.argv[1:]) + \"\\n\")' > \"${stub}\"\n"
	)


@pytest.mark.skipif(shutil.which("jq") is None or shutil.which("python3") is None, reason="needs jq and python3")
@pytest.mark.parametrize("order", ["counter_first", "signing_first"])
def test_chain_with_comment_signing_shim_never_loops_or_bypasses(tmp_path: Path, order: str) -> None:
	bin_dir = tmp_path / "bin"
	_fake_gh(bin_dir, body="exit 0\n")
	py_dir = Path(shutil.which("python3")).parent
	jq_dir = Path(shutil.which("jq")).parent
	env = _base_env(
		tmp_path, bin_dir, GH_TOKEN="x", SIGNED_LOG=str(tmp_path / "signed"), REAL_CALLS=str(tmp_path / "real"),
	)
	env["PATH"] = f"{bin_dir}:{py_dir}:{jq_dir}:/usr/bin:/bin"
	if order == "counter_first":
		setup = (
			f'source "{HELPERS}"\ngh_call_counter_install\n'
			f'AI_COMMENT_SIGNING_SECRET=fake-secret _ai_comment_sig_activate\n'
		)
	else:
		setup = f'AI_COMMENT_SIGNING_SECRET=fake-secret source "{HELPERS}"\ngh_call_counter_install\n'
	script = (
		setup
		+ "export AI_COMMENT_SIGNING_SECRET=fake-secret\n"
		+ _stub_signer(env)
		+ 'printf "%s\\n" "${PATH%%:*}"\n'
		+ "gh issue comment 5 --body hi\n"
		+ "gh pr list\n"
		+ 'env -i PATH="${PATH}" GH_CALL_COUNTER_LOG="${GH_CALL_COUNTER_LOG}" AI_COMMENT_SIGNING_SECRET=fake-secret '
		+ 'SIGNED_LOG="${SIGNED_LOG}" REAL_CALLS="${REAL_CALLS}" gh issue comment 6 --body there\n'
	)
	result = _run(script, env)
	assert result.returncode == 0, result.stderr
	assert "/gh_call_counter." in result.stdout.splitlines()[0]
	signed = (tmp_path / "signed").read_text().splitlines()
	assert signed == ["signed:gh-shim -- issue comment 5 --body hi", "signed:gh-shim -- issue comment 6 --body there"]
	assert (tmp_path / "real").read_text().splitlines() == ["real:pr list"]
	assert _log_lines(tmp_path) == [
		"v1 cmd=issue paginate=0 token=pat step=unknown",
		"v1 cmd=pr paginate=0 token=pat step=unknown",
		"v1 cmd=issue paginate=0 token=other step=unknown",
	]


def test_signing_shim_and_real_gh_resolution_skip_counter_dirs() -> None:
	helpers = HELPERS.read_text()
	assert "*/ai_comment_sig_shim.*|*/gh_call_counter.*) continue ;;" in helpers
	assert '"${_shim_self_dir}"|*/ai_comment_sig_shim.*|*/gh_call_counter.*) continue ;;' in helpers
	assert "declare -F _gh_call_counter_refront" in helpers
