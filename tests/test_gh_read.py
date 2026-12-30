#!/usr/bin/env python3
"""Tests for gh_read (scripts/gh_helpers.sh) and its release-gate twin
gh_api_safe_job_token_read (scripts/comprehensive_test_and_release_gh_api.sh).

Issue #9888: the polling loops read with the job's GITHUB_TOKEN
(GH_READ_TOKEN) instead of GH_PAT, fall back to the PAT once on
401/403/404 or a rate limit, never send a write through the job token,
and keep today's behaviour when GH_READ_TOKEN is unset or the kill switch
GH_READ_TOKEN_ENABLED is off. A fake ``gh`` on PATH records the token each
call used; the job token's answer comes from FAKE_JOB_* variables and the
PAT always answers ``pat-output``.
"""

from __future__ import annotations

import http.server
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import threading
import time
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
GH_HELPERS = SCRIPTS / "gh_helpers.sh"
RELEASE_GH_API = SCRIPTS / "comprehensive_test_and_release_gh_api.sh"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"

JOB_TOKEN = "job-secret-token-9888"
PAT = "pat-secret-token-9888"
REPO = "owner/repo"

FAKE_GH = r"""#!/usr/bin/env bash
printf 'token=%s args=%s\n' "${GH_TOKEN:-}" "$*" >> "${FAKE_GH_CALLS}"
if [ "${GH_TOKEN:-}" = "${FAKE_JOB_TOKEN}" ]; then
	printf '%s' "${FAKE_JOB_STDOUT-job-output}"
	if [ -n "${FAKE_JOB_STDERR:-}" ]; then
		printf '%s\n' "${FAKE_JOB_STDERR}" >&2
	fi
	exit "${FAKE_JOB_RC:-0}"
fi
printf '%s' "${FAKE_PAT_STDOUT:-pat-output}"
if [ -n "${FAKE_PAT_STDERR:-}" ]; then
	printf '%s\n' "${FAKE_PAT_STDERR}" >&2
fi
exit "${FAKE_PAT_RC:-0}"
"""

FALLBACKS = (
	("gh: Bad credentials (HTTP 401)", "401", True),
	("gh: Resource not accessible by integration (HTTP 403)", "403", True),
	("gh: Not Found (HTTP 404)", "404", False),
	("gh: API rate limit exceeded for installation ID 1. (HTTP 403)", "rate_limit", False),
)

WRITE_COMMANDS = (
	"api -X POST repos/owner/repo/issues/1/comments",
	"api -XPATCH repos/owner/repo/issues/1",
	"api --method PUT repos/owner/repo/pulls/1/merge",
	"api --method=delete repos/owner/repo/issues/comments/1",
	"api repos/owner/repo/issues/1/comments -f body=x",
	"api repos/owner/repo/issues/1/comments --raw-field body=x",
	"api --input body.json repos/owner/repo/issues/1/comments",
	"api graphql -X GET -f query=x",
	"api repos/owner/repo/issues -X",
	"pr merge 1 -R owner/repo",
	"issue comment 1 --body x -R owner/repo",
	"workflow run ci.yml -R owner/repo",
	"run cancel 1 -R owner/repo",
	"label create x -R owner/repo",
)


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	fake = bin_dir / "gh"
	fake.write_text(FAKE_GH, encoding="utf-8")
	fake.chmod(0o755)
	runner_temp = tmp_path / "runner_temp"
	runner_temp.mkdir(exist_ok=True)
	env = {
		"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
		"HOME": str(tmp_path),
		"TMPDIR": str(tmp_path),
		"RUNNER_TEMP": str(runner_temp),
		"GITHUB_RUN_ID": "9888",
		"GITHUB_RUN_ATTEMPT": "1",
		"GITHUB_JOB": "poll",
		"GITHUB_REPOSITORY": REPO,
		"GH_TOKEN": PAT,
		"GH_READ_TOKEN": JOB_TOKEN,
		"FAKE_JOB_TOKEN": JOB_TOKEN,
		"FAKE_GH_CALLS": str(tmp_path / "calls.log"),
		"PYTHONDONTWRITEBYTECODE": "1",
	}
	env.update(extra)
	return env


def _run(
	tmp_path: Path,
	body: str,
	env: dict[str, str],
	helper: Path = GH_HELPERS,
	strict: bool = False,
) -> subprocess.CompletedProcess[str]:
	script = tmp_path / "poller.sh"
	# strict: the callers' order, set -euo pipefail before the helper is sourced.
	prefix = "set -euo pipefail\n" if strict else ""
	script.write_text(f"{prefix}source '{helper}'\n{body}\n", encoding="utf-8")
	return subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=60, check=False)


def _calls(env: dict[str, str]) -> list[str]:
	path = Path(env["FAKE_GH_CALLS"])
	if not path.exists():
		return []
	return path.read_text(encoding="utf-8").splitlines()


def _tokens(env: dict[str, str]) -> list[str]:
	return [line.split(" ", 1)[0].removeprefix("token=") for line in _calls(env)]


# --- gh_read -------------------------------------------------------------------


def test_read_uses_the_job_token(tmp_path: Path) -> None:
	env = _env(tmp_path)
	result = _run(tmp_path, f'gh_read --same-repo-only api "repos/{REPO}/actions/runs/1" --jq .status', env)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "job-output"
	assert _tokens(env) == [JOB_TOKEN]
	assert "GH_READ_FALLBACK" not in result.stderr


@pytest.mark.parametrize("stderr,reason,latches", FALLBACKS)
def test_fallback_once_to_the_pat(tmp_path: Path, stderr: str, reason: str, latches: bool) -> None:
	env = _env(tmp_path, FAKE_JOB_STDERR=stderr, FAKE_JOB_RC="1", FAKE_JOB_STDOUT="partial-page")
	result = _run(tmp_path, f'gh_read --same-repo-only api --paginate "repos/{REPO}/issues/1/comments"', env)
	assert result.returncode == 0, result.stderr
	# The job token's output is dropped; only the PAT's answer reaches stdout.
	assert result.stdout == "pat-output"
	assert _tokens(env) == [JOB_TOKEN, PAT]
	assert f"GH_READ_FALLBACK reason={reason} caller=poller.sh" in result.stderr
	assert stderr not in result.stderr
	assert JOB_TOKEN not in result.stdout + result.stderr


@pytest.mark.parametrize("stderr,reason,latches", FALLBACKS)
def test_latch_only_on_401_and_permission_403(tmp_path: Path, stderr: str, reason: str, latches: bool) -> None:
	env = _env(tmp_path, FAKE_JOB_STDERR=stderr, FAKE_JOB_RC="1")
	body = f'gh_read api "repos/{REPO}/pulls/1"\necho\ngh_read api "repos/{REPO}/pulls/1"'
	result = _run(tmp_path, body, env)
	assert result.returncode == 0, result.stderr
	if latches:
		assert _tokens(env) == [JOB_TOKEN, PAT, PAT]
		assert result.stderr.count("GH_READ_FALLBACK") == 1
		assert list((tmp_path / "runner_temp").glob("gh_read_refused_9888_1_poll"))
	else:
		assert _tokens(env) == [JOB_TOKEN, PAT, JOB_TOKEN, PAT]
		assert result.stderr.count("GH_READ_FALLBACK") == 2
		assert not list((tmp_path / "runner_temp").glob("gh_read_refused_*"))


@pytest.mark.parametrize("stderr", ("gh: Server Error (HTTP 502)", "error connecting to api.github.com"))
def test_other_failures_fall_back_once_to_the_pat_without_latching(tmp_path: Path, stderr: str) -> None:
	# Follow-up to #9888: a 5xx or non-HTTP job-token failure must not fail a
	# read the PAT can answer; the job-token stderr is dropped and no latch is set.
	env = _env(tmp_path, FAKE_JOB_STDERR=stderr, FAKE_JOB_RC="1")
	result = _run(tmp_path, f'gh_read api "repos/{REPO}/pulls/1"\ngh_read api "repos/{REPO}/pulls/2"', env)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "pat-outputpat-output"
	assert _tokens(env) == [JOB_TOKEN, PAT, JOB_TOKEN, PAT]
	assert result.stderr.count("GH_READ_FALLBACK reason=error caller=poller.sh") == 2
	assert stderr not in result.stderr
	assert not list((tmp_path / "runner_temp").glob("gh_read_refused_*"))


def test_other_failure_with_pat_rate_limited_returns_the_job_token_error(tmp_path: Path) -> None:
	# Job token 502 while the PAT is exhausted: gh_retry must see the transient
	# job-token error (backoff + retry), not the PAT's rate limit (alert, breaker,
	# wait for the PAT reset).
	env = _env(
		tmp_path,
		FAKE_JOB_STDERR="gh: Server Error (HTTP 502)",
		FAKE_JOB_RC="1",
		FAKE_PAT_STDERR="gh: API rate limit exceeded for user ID 1. (HTTP 403)",
		FAKE_PAT_RC="1",
	)
	result = _run(tmp_path, f'gh_read api "repos/{REPO}/pulls/1"; echo "rc=$?"', env)
	assert result.stdout == "rc=1\n"
	assert _tokens(env) == [JOB_TOKEN, PAT]
	assert "GH_READ_FALLBACK reason=error caller=poller.sh" in result.stderr
	assert "HTTP 502" in result.stderr
	assert "rate limit" not in result.stderr
	assert not list((tmp_path / "runner_temp").glob("gh_read_refused_*"))


@pytest.mark.parametrize("pat_stderr", ("gh: Bad credentials (HTTP 401)", "gh: Not Found (HTTP 404)"))
def test_other_failure_with_permanent_pat_failure_returns_the_pat_error(tmp_path: Path, pat_stderr: str) -> None:
	# Job token 502 while the PAT is revoked or the target is gone: gh_retry must
	# see the PAT's permanent error so it fails fast and names the real cause.
	env = _env(
		tmp_path,
		FAKE_JOB_STDERR="gh: Server Error (HTTP 502)",
		FAKE_JOB_RC="1",
		FAKE_PAT_STDERR=pat_stderr,
		FAKE_PAT_RC="4",
	)
	result = _run(tmp_path, f'gh_read api "repos/{REPO}/pulls/1"; echo "rc=$?"', env)
	assert result.stdout == "rc=4\n"
	assert _tokens(env) == [JOB_TOKEN, PAT]
	assert "GH_READ_FALLBACK reason=error caller=poller.sh" in result.stderr
	assert pat_stderr in result.stderr
	assert "HTTP 502" not in result.stderr
	assert not list((tmp_path / "runner_temp").glob("gh_read_refused_*"))


@pytest.mark.parametrize("job_fails", [False, True])
@pytest.mark.parametrize("twin", [False, True])
def test_call_counter_kind_marks_only_the_job_token_call(tmp_path: Path, twin: bool, job_fails: bool) -> None:
	"""The counter would otherwise report every job-token read as GH_PAT use."""
	bin_dir = tmp_path / "kind_bin"
	bin_dir.mkdir()
	log = tmp_path / "kinds.log"
	fake = bin_dir / "gh"
	fake.write_text(
		"#!/usr/bin/env bash\n"
		f'printf "%s\\n" "${{GH_CALL_COUNTER_TOKEN_KIND:-unset}}" >> "{log}"\n'
		+ (f'if [ "${{GH_TOKEN:-}}" = "{JOB_TOKEN}" ]; then echo "gh: Not Found (HTTP 404)" >&2; exit 1; fi\n' if job_fails else "")
		+ "printf ok\n"
	)
	fake.chmod(0o755)
	env = {
		"PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(tmp_path), "RUNNER_TEMP": str(tmp_path),
		"GITHUB_REPOSITORY": REPO, "GH_TOKEN": PAT, "GH_READ_TOKEN": JOB_TOKEN,
	}
	source, call = (
		(RELEASE_GH_API, f"GH_API_SAFE_USE_READ_TOKEN=1 gh_api_safe_print repos/{REPO}")
		if twin
		else (GH_HELPERS, f"gh_read api repos/{REPO}")
	)
	result = subprocess.run(
		["bash", "-c", f'source "{source}"; : > "{log}"; {call}; printf "after=%s" "${{GH_CALL_COUNTER_TOKEN_KIND:-unset}}"'],
		env=env, capture_output=True, text=True, timeout=60,
	)
	assert result.stdout == "okafter=unset", result.stderr
	assert log.read_text().split() == (["github_token", "unset"] if job_fails else ["github_token"])


def test_pr_checks_non_zero_returns_the_job_token_result(tmp_path: Path) -> None:
	# `gh pr checks` exits 8 with a valid answer while checks are pending.
	env = _env(tmp_path, FAKE_JOB_STDOUT="pending-checks", FAKE_JOB_RC="8")
	result = _run(tmp_path, f'gh_read pr checks 1 -R {REPO}; echo " rc=$?"', env)
	assert result.stdout == "pending-checks rc=8\n"
	assert _tokens(env) == [JOB_TOKEN]
	assert "GH_READ_FALLBACK" not in result.stderr


def test_pr_checks_error_without_answer_falls_back_to_the_pat(tmp_path: Path) -> None:
	# A `pr checks` 5xx/network failure (rc 1, no check table) is not a valid
	# answer, so it takes the reason=error PAT fallback like every other read.
	env = _env(tmp_path, FAKE_JOB_STDOUT="", FAKE_JOB_STDERR="gh: Server Error (HTTP 502)", FAKE_JOB_RC="1")
	result = _run(tmp_path, f'gh_read pr checks 1 -R {REPO}; echo " rc=$?"', env)
	assert result.stdout == "pat-output rc=0\n"
	assert _tokens(env) == [JOB_TOKEN, PAT]
	assert "GH_READ_FALLBACK reason=error caller=poller.sh" in result.stderr
	assert "HTTP 502" not in result.stderr


@pytest.mark.parametrize("pat_rc", ("8", "1"))
def test_pr_checks_error_keeps_a_valid_non_zero_pat_answer(tmp_path: Path, pat_rc: str) -> None:
	# The PAT's `pr checks` answer (rc 8 pending, rc 1 with the check table) is
	# valid, so it is returned with its own rc instead of the job token's error.
	env = _env(tmp_path, FAKE_JOB_STDOUT="", FAKE_JOB_STDERR="gh: Server Error (HTTP 502)", FAKE_JOB_RC="1", FAKE_PAT_RC=pat_rc)
	result = _run(tmp_path, f'gh_read pr checks 1 -R {REPO}; echo " rc=$?"', env)
	assert result.stdout == f"pat-output rc={pat_rc}\n"
	assert _tokens(env) == [JOB_TOKEN, PAT]
	assert "GH_READ_FALLBACK reason=error caller=poller.sh" in result.stderr
	assert "HTTP 502" not in result.stderr


@pytest.mark.parametrize(
	"overrides",
	(
		{"GH_READ_TOKEN": ""},
		{"GH_READ_TOKEN_ENABLED": "false"},
		{"GH_READ_TOKEN_ENABLED": "OFF"},
		{"GH_READ_TOKEN_ENABLED": "0"},
	),
)
def test_plain_gh_when_unset_or_disabled(tmp_path: Path, overrides: dict[str, str]) -> None:
	env = _env(tmp_path, **overrides)
	result = _run(tmp_path, f'gh_read --same-repo-only api "repos/{REPO}/pulls/1"', env)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "pat-output"
	assert _tokens(env) == [PAT]


def test_plain_gh_when_read_token_is_missing_from_env(tmp_path: Path) -> None:
	env = _env(tmp_path)
	del env["GH_READ_TOKEN"]
	result = _run(tmp_path, f'gh_read api "repos/{REPO}/pulls/1"', env)
	assert result.returncode == 0
	assert _tokens(env) == [PAT]


@pytest.mark.parametrize("command", WRITE_COMMANDS)
@pytest.mark.parametrize("enabled", ("true", "false"))
def test_write_verbs_are_refused(tmp_path: Path, command: str, enabled: str) -> None:
	env = _env(tmp_path, GH_READ_TOKEN_ENABLED=enabled)
	result = _run(tmp_path, f"gh_read {command}", env)
	assert result.returncode == 2
	assert _calls(env) == []
	assert "gh_read: refused non-read command" in result.stderr
	assert "body=x" not in result.stderr


@pytest.mark.parametrize(
	"command",
	(
		f"api -X GET repos/{REPO}/issues -F state=open -F per_page=100",
		f"api --method=get repos/{REPO}/pulls/1",
		f"api -XHEAD repos/{REPO}/pulls/1",
		f"api /repos/{REPO}/pulls/1 --jq .state",
		f"run view 1 -R {REPO}",
		f"pr view 1 --repo {REPO}",
		f"issue list --repo={REPO}",
	),
)
def test_reads_go_through_the_job_token(tmp_path: Path, command: str) -> None:
	env = _env(tmp_path)
	result = _run(tmp_path, f"gh_read --same-repo-only {command}", env)
	assert result.returncode == 0, result.stderr
	assert _tokens(env) == [JOB_TOKEN]


@pytest.mark.parametrize(
	"command",
	(
		"api repos/other/private-repo/actions/runs/1",
		"api user",
		"run view 1 -R other/private-repo",
		"run view 1",
	),
)
def test_same_repo_only_sends_other_targets_to_the_pat(tmp_path: Path, command: str) -> None:
	env = _env(tmp_path)
	result = _run(tmp_path, f"gh_read --same-repo-only {command}", env)
	assert result.returncode == 0, result.stderr
	assert _tokens(env) == [PAT]
	assert "GH_READ_FALLBACK" not in result.stderr


def test_gh_retry_wrapped_fallback_names_the_calling_script(tmp_path: Path) -> None:
	env = _env(tmp_path, FAKE_JOB_STDERR="gh: Not Found (HTTP 404)", FAKE_JOB_RC="1")
	result = _run(tmp_path, f'out="$(gh_retry gh_read --same-repo-only api "repos/{REPO}/pulls/1")"\nprintf "%s" "$out"', env)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "pat-output"
	assert "GH_READ_FALLBACK reason=404 caller=poller.sh" in result.stderr
	assert _tokens(env) == [JOB_TOKEN, PAT]


def test_token_is_never_printed_under_xtrace(tmp_path: Path) -> None:
	env = _env(tmp_path, FAKE_JOB_STDERR="gh: Resource not accessible by integration (HTTP 403)", FAKE_JOB_RC="1")
	result = _run(tmp_path, f'set -x\ngh_read --same-repo-only api "repos/{REPO}/pulls/1"\ngh_read api "repos/{REPO}/pulls/2"\necho "x-$-"', env)
	assert result.returncode == 0
	assert JOB_TOKEN not in result.stdout
	assert JOB_TOKEN not in result.stderr
	# xtrace is restored for the caller.
	assert "x-" in result.stdout and "x" in result.stdout.rsplit("x-", 1)[1]


def test_gh_review_pr_state_reads_through_gh_read(tmp_path: Path) -> None:
	env = _env(tmp_path, FAKE_JOB_STDOUT="open")
	env["RUNNER_TEMP"] = ""
	result = _run(tmp_path, f"gh_review_pr_state {REPO} 7", env)
	assert result.returncode == 0, result.stderr
	assert result.stdout.strip() == "open"
	assert _tokens(env) == [JOB_TOKEN]



def test_gh_review_pr_state_keeps_only_the_fallback_line_on_stderr(tmp_path: Path) -> None:
	env = _env(tmp_path, FAKE_JOB_STDERR="gh: Not Found (HTTP 404)", FAKE_JOB_RC="1")
	env["RUNNER_TEMP"] = ""
	result = _run(tmp_path, f"gh_review_pr_state {REPO} 7", env)
	assert result.returncode == 0, result.stderr
	assert result.stdout.strip() == "open"
	assert _tokens(env) == [JOB_TOKEN, PAT]
	# The caller drops gh's own stderr but keeps the contractual line.
	assert "GH_READ_FALLBACK reason=404 caller=poller.sh" in result.stderr
	assert "HTTP 404" not in result.stderr


def test_fallback_line_survives_a_caller_filter_when_the_pat_also_fails(tmp_path: Path) -> None:
	# The heal queue / gh_review_pr_state filter keeps only lines starting with
	# GH_READ_FALLBACK; gh_retry must replay the line from a failed attempt too.
	env = _env(
		tmp_path,
		FAKE_JOB_STDERR="gh: Not Found (HTTP 404)",
		FAKE_JOB_RC="1",
		FAKE_PAT_STDERR="gh: Not Found (HTTP 404)",
		FAKE_PAT_RC="1",
	)
	body = (
		f'if gh_retry gh_read --same-repo-only api --method GET "repos/{REPO}/pulls/1" > "{tmp_path}/out.json" '
		"2> >(grep -a '^GH_READ_FALLBACK ' >&2 || true); then echo ok; else echo failed; fi\nwait"
	)
	result = _run(tmp_path, body, env)
	assert result.stdout.strip() == "failed"
	assert _tokens(env) == [JOB_TOKEN, PAT]
	assert re.search(r"^GH_READ_FALLBACK reason=404 caller=poller\.sh$", result.stderr, re.MULTILINE), result.stderr
	assert "HTTP 404" not in result.stderr
	assert JOB_TOKEN not in result.stdout + result.stderr


# --- gh_api_safe_job_token_read / gh_api_safe (release-gate twin) ---------------


def test_twin_reads_with_the_job_token(tmp_path: Path) -> None:
	env = _env(tmp_path)
	result = _run(tmp_path, f'gh_api_safe_job_token_read "repos/{REPO}/actions/runs/1" --jq .status', env, RELEASE_GH_API)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "job-output"
	assert _tokens(env) == [JOB_TOKEN]


@pytest.mark.parametrize("stderr,reason,latches", FALLBACKS)
def test_twin_parity_fallback_and_latch(tmp_path: Path, stderr: str, reason: str, latches: bool) -> None:
	env = _env(tmp_path, FAKE_JOB_STDERR=stderr, FAKE_JOB_RC="1")
	body = (
		f'gh_api_safe_job_token_read "repos/{REPO}/pulls/1"; echo "rc=$?"\n'
		f'gh_api_safe_quiet_print_read "repos/{REPO}/pulls/1"; echo " rc2=$?"'
	)
	result = _run(tmp_path, body, env, RELEASE_GH_API)
	assert "rc=3" in result.stdout
	assert "pat-output rc2=0" in result.stdout
	assert f"GH_READ_FALLBACK reason={reason} caller=poller.sh" in result.stderr
	if latches:
		assert _tokens(env) == [JOB_TOKEN, PAT]
	else:
		assert _tokens(env) == [JOB_TOKEN, JOB_TOKEN, PAT]
	assert JOB_TOKEN not in result.stdout + result.stderr


def test_twin_other_failure_falls_through_to_the_pat_loop(tmp_path: Path) -> None:
	env = _env(tmp_path, FAKE_JOB_STDERR="gh: Server Error (HTTP 500)", FAKE_JOB_RC="1")
	result = _run(tmp_path, f'gh_api_safe_job_token_read "repos/{REPO}/pulls/1"; echo "rc=$?"\ngh_api_safe_quiet_print_read "repos/{REPO}/pulls/1"', env, RELEASE_GH_API)
	assert "rc=1" in result.stdout
	assert result.stdout.endswith("pat-output")
	# Parity with gh_read: logged as reason=error, no latch.
	assert result.stderr.count("GH_READ_FALLBACK reason=error caller=poller.sh") == 2
	assert "HTTP 500" not in result.stderr
	assert not list((tmp_path / "runner_temp").glob("gh_read_refused_*"))
	assert _tokens(env) == [JOB_TOKEN, JOB_TOKEN, PAT]


@pytest.mark.parametrize(
	"overrides",
	({"GH_READ_TOKEN": ""}, {"GH_READ_TOKEN_ENABLED": "false"}, {"GITHUB_REPOSITORY": "other/private-repo"}),
)
def test_twin_plain_mode_and_cross_repo_use_the_pat_only(tmp_path: Path, overrides: dict[str, str]) -> None:
	env = _env(tmp_path, **overrides)
	result = _run(tmp_path, f'gh_api_safe_quiet_print_read "repos/{REPO}/pulls/1"', env, RELEASE_GH_API)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "pat-output"
	assert _tokens(env) == [PAT]


def test_gh_api_safe_default_stays_on_the_pat(tmp_path: Path) -> None:
	env = _env(tmp_path)
	result = _run(tmp_path, f'gh_api_safe_quiet_print "repos/{REPO}/pulls/1"', env, RELEASE_GH_API)
	assert result.stdout == "pat-output"
	assert _tokens(env) == [PAT]


@pytest.mark.parametrize(
	"args",
	(
		f"-X POST repos/{REPO}/actions/runs/1/cancel",
		f"repos/{REPO}/issues/1/comments -f body=x",
		f"--input body.json repos/{REPO}/issues/1",
		"graphql",
	),
)
def test_twin_refuses_writes(tmp_path: Path, args: str) -> None:
	env = _env(tmp_path)
	result = _run(tmp_path, f"gh_api_safe_job_token_read {args}; echo \"rc=$?\"", env, RELEASE_GH_API)
	assert "rc=2" in result.stdout
	assert _calls(env) == []
	# gh_api_safe never sends a write through the job token, even opted in.
	opted_in_dir = tmp_path / "opted_in"
	opted_in_dir.mkdir()
	opted_in_env = _env(opted_in_dir)
	_run(opted_in_dir, f"GH_API_SAFE_USE_READ_TOKEN=1 gh_api_safe_quiet_print -X POST repos/{REPO}/actions/runs/1/cancel", opted_in_env, RELEASE_GH_API)
	assert _tokens(opted_in_env) == [PAT]


def test_twin_token_is_never_printed_under_xtrace(tmp_path: Path) -> None:
	env = _env(tmp_path, FAKE_JOB_STDERR="gh: Bad credentials (HTTP 401)", FAKE_JOB_RC="1")
	result = _run(tmp_path, f'set -x\ngh_api_safe_quiet_print_read "repos/{REPO}/pulls/1"', env, RELEASE_GH_API)
	assert JOB_TOKEN not in result.stdout + result.stderr


# --- call sites and workflows ---------------------------------------------------

READ_HELPER_CALL_RE = re.compile(r"\b(gh_read|gh_api_safe_quiet_print_read|gh_api_safe_job_token_read)\b(?!\(\))(.*)")
WRITE_MARKERS_RE = re.compile(
	r"-X\s*(POST|PATCH|PUT|DELETE)|--method[ =](POST|PATCH|PUT|DELETE)|--input|\s-[fF]\s|--raw-field|--field"
	r"|\bpr merge\b|\bissue comment\b|\bworkflow run\b|\brun cancel\b|/cancel\b|force-cancel",
	re.IGNORECASE,
)


def test_no_write_verb_goes_through_a_read_helper() -> None:
	offenders = []
	for path in sorted(SCRIPTS.glob("*.sh")):
		for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
			stripped = line.strip()
			if stripped.startswith("#") or stripped.startswith("type "):
				continue
			match = READ_HELPER_CALL_RE.search(line)
			if match and WRITE_MARKERS_RE.search(match.group(2)):
				offenders.append(f"{path.name}:{number}: {stripped}")
	assert offenders == []


def test_polling_call_sites_use_the_read_helpers() -> None:
	promote = (SCRIPTS / "promote_main_cycle.sh").read_text(encoding="utf-8")
	# Issue #10101: both gate-run reads go through promote_cycle_gate_runs_read
	# (the job token once through gh_read, then the bounded PAT loop). Issue
	# #11043 adds the async gate listing (guard 2b, finish check, streak).
	assert promote.count('promote_cycle_gate_runs_read "repos/${GITHUB_REPOSITORY}/actions/workflows/${PROMOTE_CYCLE_GATE_WORKFLOW_FILE}/runs?') == 3
	gate_runs_read = _promote_gate_runs_read_function()
	assert 'gh_read --same-repo-only api "$1"' in gate_runs_read
	assert 'gh_retry gh api "$1"' in gate_runs_read
	# The GH_READ_FALLBACK line must reach the job log: no gh_read call in the
	# promote cycle may send its stderr to /dev/null.
	assert not [line for line in promote.splitlines() if "gh_read --same-repo-only" in line and "2>/dev/null" in line]
	assert 'gh_retry gh workflow run "${PROMOTE_CYCLE_GATE_WORKFLOW_FILE}"' in promote
	queue = (SCRIPTS / "workflow_failure_heal_queue.sh").read_text(encoding="utf-8")
	assert queue.count("gh_retry gh_read --same-repo-only api --method GET") == 2
	assert 'gh_retry gh api --method POST "repos/${SELF_REPO}/issues/${QUEUE_ISSUE}/comments"' in queue
	watch = (SCRIPTS / "dispatch_and_watch_workflow_run.sh").read_text(encoding="utf-8")
	watch_code = "\n".join(line for line in watch.splitlines() if not line.lstrip().startswith("#"))
	# Registration, status poll, the post-deadline status read and the watched-run
	# jobs read (issue #10541).
	assert watch_code.count("gh_api_safe_quiet_print_read") == 4
	wait_review = (SCRIPTS / "stable_e2e_step_wait_review.sh").read_text(encoding="utf-8")
	assert 'GH_API_SAFE_USE_READ_TOKEN="${GH_API_SAFE_USE_READ_TOKEN:-1}"' in wait_review
	cancel = (SCRIPTS / "stable_orchestrate_cancel_dispatched_run.sh").read_text(encoding="utf-8")
	assert 'gh_api_safe_job_token_read "repos/${TEST_REPO}/actions/runs/${1}"' in cancel
	helpers = GH_HELPERS.read_text(encoding="utf-8")
	assert helpers.count('gh_retry gh_read --same-repo-only api "repos/${repo}/pulls/${number}" --jq .state') == 2


def _step(text: str, name_line: str) -> str:
	start = text.index(name_line)
	end = text.find("\n      - name:", start + 1)
	return text[start:end if end != -1 else len(text)]


TOKEN_LINE = "GH_READ_TOKEN: ${{ vars.GH_READ_TOKEN_ENABLED != 'false' && github.token || '' }}"


@pytest.mark.parametrize(
	"workflow,step",
	(
		("promote-main-to-stable.yml", "      - name: Run the promote cycle\n"),
		("test-and-mark-stable.yml", '      - name: "Phase 4: Wait for review & autofix to complete"\n'),
		("test-and-mark-stable.yml", "      - name: Dispatch & snapshot — workflow-log-analysis\n"),
		("test-and-mark-stable.yml", "      - name: Dispatch & watch — validation-refresh\n"),
		("test-and-mark-stable.yml", "      - name: Dispatch & watch — update_workflows (allow_workflow_edits=false)\n"),
		("test-and-mark-stable.yml", "      - name: Dispatch & watch — internal-memory-maintenance\n"),
		("test-and-mark-stable.yml", "      - name: Dispatch internal-orchestrate.yml with multi-issue project\n"),
		("test-and-mark-stable.yml", "      - name: Cleanup orchestrate test issues\n"),
		("test-and-mark-stable.yml", "      - name: Dispatch internal-validate.yml standalone\n"),
		("review_autofix.yml", '      - name: "Preflight: Verify required files before reviewer invocation"\n'),
		("review_autofix.yml", "      - name: Run reviewer models\n"),
		("review_autofix.yml", "      - name: Apply fixes with editor model\n"),
	),
)
def test_polling_steps_export_the_job_token(workflow: str, step: str) -> None:
	text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
	assert text.count(step) == 1
	assert TOKEN_LINE in _step(text, step)


def test_heal_intake_jobs_export_the_job_token() -> None:
	text = (WORKFLOWS / "workflow-failure-heal-intake.yml").read_text(encoding="utf-8")
	intake = text[text.index("\n  intake:\n"):text.index("\n  recovery-candidates:\n")]
	scan = text[text.index("\n  recovery-scan:\n"):text.index("\n  heal-verify:\n")]
	assert TOKEN_LINE in intake
	assert TOKEN_LINE in scan
	assert text.count(TOKEN_LINE) == 2


def test_release_gate_adds_only_read_scopes() -> None:
	text = (WORKFLOWS / "test-and-mark-stable.yml").read_text(encoding="utf-8")
	block = text[text.index("\npermissions:\n") + 1:text.index("\njobs:\n")]
	scopes = dict(
		line.strip().split(": ", 1)
		for line in block.splitlines()[1:]
		if line.strip() and not line.strip().startswith("#")
	)
	assert scopes == {"contents": "write", "actions": "read", "pull-requests": "read", "issues": "read"}


# --- issue #10101: a job-token failure never stops a call site -----------------
#
# Each case fails the job-token call and lets the PAT answer. Every call site
# runs under set -euo pipefail and must exit 0, use the PAT output, and never
# print a token value.

JOB_FAILURES = (
	pytest.param("gh: Resource not accessible by integration (HTTP 403)", id="http_403"),
	pytest.param("gh: API rate limit exceeded for installation ID 1. (HTTP 403)", id="rate_limit"),
	pytest.param("gh: HTTP 502: Bad Gateway (https://api.github.com/repos/owner/repo)", id="http_502"),
	pytest.param("error connecting to api.github.com", id="non_http"),
)

# Every test-and-mark-stable.yml step that exports GH_READ_TOKEN, and the
# script whose read helpers it reaches.
RELEASE_GATE_READ_STEPS = {
	'      - name: "Phase 4: Wait for review & autofix to complete"\n': "stable_e2e_step_wait_review.sh",
	"      - name: Dispatch & snapshot — workflow-log-analysis\n": "dispatch_and_watch_workflow_run.sh",
	"      - name: Dispatch & watch — validation-refresh\n": "dispatch_and_watch_workflow_run.sh",
	"      - name: Dispatch & watch — update_workflows (allow_workflow_edits=false)\n": "dispatch_and_watch_workflow_run.sh",
	"      - name: Dispatch & watch — internal-memory-maintenance\n": "dispatch_and_watch_workflow_run.sh",
	"      - name: Dispatch internal-orchestrate.yml with multi-issue project\n": "dispatch_and_watch_workflow_run.sh",
	"      - name: Cleanup orchestrate test issues\n": "stable_orchestrate_cancel_dispatched_run.sh",
	"      - name: Dispatch internal-validate.yml standalone\n": "dispatch_and_watch_workflow_run.sh",
}

# Issue #10101: every job-token read call those steps reach, per script and
# helper. Comment lines, `type <helper>` probes and function definitions are
# not counted. In stable_e2e_step_wait_review.sh every gh_api_safe_quiet_print
# runs after the GH_API_SAFE_USE_READ_TOKEN opt-in, so each one tries the job
# token first. The four plain gh_api_safe_quiet_print calls in
# dispatch_and_watch_workflow_run.sh (stop-jobs check, pre-dispatch run id,
# snapshot read, and the watched-run jobs read when
# DISPATCH_WATCH_FINAL_READ_ENABLED=false) stay on the PAT (no opt-in there).
# Its four gh_api_safe_quiet_print_read calls are the registration poll, the
# status poll, the post-deadline status read and the watched-run jobs read
# (issue #10541). A new call site changes a count and must get a fallback test.
RELEASE_GATE_READ_CALL_SITES = {
	"stable_e2e_step_wait_review.sh": {"gh_api_safe_quiet_print": 14},
	"dispatch_and_watch_workflow_run.sh": {"gh_api_safe_quiet_print_read": 4},
	"stable_orchestrate_cancel_dispatched_run.sh": {"gh_api_safe_job_token_read": 1},
	"promote_main_cycle.sh": {"gh_read": 1, "promote_cycle_gate_runs_read": 3},
}
# Calls of the same helpers that stay on the PAT; listed so the counts above
# can be exact.
RELEASE_GATE_PAT_ONLY_CALLS = {
	"dispatch_and_watch_workflow_run.sh": {"gh_api_safe_quiet_print": 4},
}
READ_HELPERS = (
	"gh_api_safe_job_token_read",
	"gh_api_safe_quiet_print_read",
	"gh_api_safe_quiet_print",
	"gh_read",
	"promote_cycle_gate_runs_read",
)


def _read_helper_calls(text: str, helper: str) -> list[int]:
	pattern = re.compile(r"(?<![\w$-])(?<!type )" + re.escape(helper) + r"(?![\w(-])")
	return [
		number
		for number, line in enumerate(text.splitlines(), start=1)
		if not line.lstrip().startswith("#")
		for _ in pattern.finditer(line)
	]


WAIT_REVIEW_OPT_IN = 'GH_API_SAFE_USE_READ_TOKEN="${GH_API_SAFE_USE_READ_TOKEN:-1}"'
DISPATCH_WATCH_REGISTRATION = 'NEW_ID="$(gh_api_safe_quiet_print_read "${REGISTRATION_QUERY}" --jq "${REGISTRATION_JQ}" || echo "")"'
DISPATCH_WATCH_STATUS = (
	'RUN_JSON="$(gh_api_safe_quiet_print_read "repos/${TARGET_REPO}/actions/runs/${NEW_ID}" --jq \'{status, conclusion}\' || echo "")"'
)
PROMOTE_IDLE_READ = (
	'gate_runs_json="$(promote_cycle_gate_runs_read "repos/${GITHUB_REPOSITORY}/actions/workflows/'
	'${PROMOTE_CYCLE_GATE_WORKFLOW_FILE}/runs?per_page=30" 2> >(grep -a \'^GH_READ_FALLBACK \' >&2 || true) || echo "")"'
)
PROMOTE_WAIT_READ = (
	'runs_json="$(promote_cycle_gate_runs_read "repos/${GITHUB_REPOSITORY}/actions/workflows/'
	'${PROMOTE_CYCLE_GATE_WORKFLOW_FILE}/runs?event=workflow_dispatch&per_page=50")" || continue'
)


def _promote_gate_runs_read_function() -> str:
	text = (SCRIPTS / "promote_main_cycle.sh").read_text(encoding="utf-8")
	match = re.search(r"^promote_cycle_gate_runs_read\(\)\n\{\n.*?^\}\n", text, re.MULTILINE | re.DOTALL)
	assert match, "promote_cycle_gate_runs_read() is missing from scripts/promote_main_cycle.sh"
	return match.group(0)


def _assert_pat_fallback(result: subprocess.CompletedProcess[str], env: dict[str, str]) -> None:
	assert result.returncode == 0, result.stderr
	assert "rc=0" in result.stdout, result.stdout + result.stderr
	assert "job-output" not in result.stdout
	for token in (JOB_TOKEN, PAT):
		assert token not in result.stdout
		assert token not in result.stderr
	tokens = _tokens(env)
	assert tokens and tokens[0] == JOB_TOKEN and tokens[-1] == PAT, tokens


def test_release_gate_read_token_step_inventory() -> None:
	text = (WORKFLOWS / "test-and-mark-stable.yml").read_text(encoding="utf-8")
	# A new step that exports the job token must be added to the inventory
	# (and get a fallback test) before CI passes.
	assert text.count(TOKEN_LINE) == len(RELEASE_GATE_READ_STEPS) == 8
	for step, script in RELEASE_GATE_READ_STEPS.items():
		assert text.count(step) == 1, step
		body = _step(text, step)
		assert TOKEN_LINE in body, step
		assert f"scripts/{script}" in body, (step, script)
		assert (SCRIPTS / script).is_file(), script


def test_release_gate_read_call_site_inventory() -> None:
	assert set(RELEASE_GATE_READ_CALL_SITES) == set(RELEASE_GATE_READ_STEPS.values()) | {"promote_main_cycle.sh"}
	for script, expected in RELEASE_GATE_READ_CALL_SITES.items():
		text = (SCRIPTS / script).read_text(encoding="utf-8")
		found = {helper: len(_read_helper_calls(text, helper)) for helper in READ_HELPERS}
		listed = {**expected, **RELEASE_GATE_PAT_ONLY_CALLS.get(script, {})}
		assert {helper: count for helper, count in found.items() if count} == listed, (script, found)
	wait_review = (SCRIPTS / "stable_e2e_step_wait_review.sh").read_text(encoding="utf-8")
	opt_in_line = wait_review[: wait_review.index(WAIT_REVIEW_OPT_IN)].count("\n") + 1
	assert min(_read_helper_calls(wait_review, "gh_api_safe_quiet_print")) > opt_in_line
	watch = (SCRIPTS / "dispatch_and_watch_workflow_run.sh").read_text(encoding="utf-8")
	assert "GH_API_SAFE_USE_READ_TOKEN" not in watch


@pytest.mark.parametrize("job_stderr", JOB_FAILURES)
def test_wait_review_reads_fall_back_to_the_pat(tmp_path: Path, job_stderr: str) -> None:
	wait_review = (SCRIPTS / "stable_e2e_step_wait_review.sh").read_text(encoding="utf-8")
	assert ". ./scripts/comprehensive_test_and_release_gh_api.sh" in wait_review
	assert WAIT_REVIEW_OPT_IN in wait_review
	assert wait_review.index(WAIT_REVIEW_OPT_IN) < wait_review.index("gh_api_safe_quiet_print ")
	env = _env(tmp_path, FAKE_JOB_STDERR=job_stderr, FAKE_JOB_RC="1", FAKE_JOB_STDOUT="job-output")
	log_file = tmp_path / "job.log"
	body = (
		f"{WAIT_REVIEW_OPT_IN}\n"
		f'x=$(gh_api_safe_quiet_print "repos/{REPO}/actions/runs/1/jobs?per_page=10" || echo "")\n'
		'printf "jobs=%s\\n" "$x"\n'
		"if [ -z \"$x\" ]; then\n"
		"\techo log_skipped\n"
		f'elif gh_api_safe_quiet_print "repos/{REPO}/actions/jobs/1/logs" > "{log_file}"; then\n'
		f'\tprintf "log=%s\\n" "$(cat "{log_file}")"\n'
		"else\n"
		"\techo log_failed\n"
		"fi\n"
		'echo "rc=$?"'
	)
	result = _run(tmp_path, body, env, RELEASE_GH_API, strict=True)
	_assert_pat_fallback(result, env)
	assert "jobs=pat-output" in result.stdout
	assert "log=pat-output" in result.stdout


def _wait_review_call_statements() -> list[str]:
	"""Each real gh_api_safe_quiet_print statement of the wait-review step,
	joined over its backslash continuation lines (issue #10101)."""
	lines = (SCRIPTS / "stable_e2e_step_wait_review.sh").read_text(encoding="utf-8").splitlines()
	statements = []
	for number in _read_helper_calls("\n".join(lines), "gh_api_safe_quiet_print"):
		index = number - 1
		parts = [lines[index].strip()]
		while parts[-1].endswith("\\"):
			index += 1
			parts[-1] = parts[-1][:-1].rstrip()
			parts.append(lines[index].strip())
		statements.append(" ".join(parts))
	return statements


@pytest.mark.parametrize("job_stderr", JOB_FAILURES)
def test_wait_review_real_call_lines_fall_back_to_the_pat(tmp_path: Path, job_stderr: str) -> None:
	# Issue #10101: run every real wait-review call statement, verbatim from the
	# script, against the stub gh. `if`/`elif ... then` fragments are closed so
	# they run on their own; the read's result is then printed.
	statements = _wait_review_call_statements()
	assert len(statements) == RELEASE_GATE_READ_CALL_SITES["stable_e2e_step_wait_review.sh"]["gh_api_safe_quiet_print"]
	for site, statement in enumerate(statements):
		run_dir = tmp_path / f"site{site}"
		run_dir.mkdir()
		out_file = run_dir / "out.log"
		env = _env(run_dir, FAKE_JOB_STDERR=job_stderr, FAKE_JOB_RC="1", FAKE_JOB_STDOUT="job-output")
		setup = "\n".join(
			f'{name}="{value}"'
			for name, value in (
				("TEST_REPO", REPO),
				("coverage_run_id", "1"),
				("coverage_job_id", "1"),
				("coverage_log", out_file),
				("BAIT_SHA", "abc"),
				("coverage_checked", "def"),
				("PR_BRANCH", "ai/issue-1"),
				("PIN_SHA", "abc"),
				("PR_NUMBER", "7"),
				("RUN_ID", "1"),
				("JOB_ID", "1"),
				("LOG_FILE", out_file),
				("JOB_ID_FOR_SIZE", "1"),
			)
		)
		call = re.sub(r"^elif ", "if ", statement)
		if call.startswith("if "):
			assert call.endswith("; then"), (site, statement)
			call += " echo site_then; else echo site_else; fi"
		assigned = re.search(r"\b(\w+)=\$\(gh_api_safe_quiet_print\b", statement)
		redirected = re.search(r'> "\$(\w+)"', statement)
		if assigned:
			show = f'printf "out=%s\\n" "${{{assigned.group(1)}}}"'
		elif redirected:
			show = f'printf "out=%s\\n" "$(cat "{out_file}")"'
		else:
			# The diagnostic inventory read prints to stderr.
			assert ">&2" in statement, (site, statement)
			show = ""
		body = f'{WAIT_REVIEW_OPT_IN}\n{setup}\n{call}\n{show}\necho "rc=$?"'
		result = _run(run_dir, body, env, RELEASE_GH_API, strict=True)
		_assert_pat_fallback(result, env)
		if "| wc -c" in statement:
			assert re.search(rf"^out=\s*{len('pat-output')}$", result.stdout, re.MULTILINE), (site, result.stdout)
		elif show:
			assert "out=pat-output\n" in result.stdout, (site, statement, result.stdout)
		else:
			assert "pat-output" in result.stderr, (site, result.stderr)
			assert "(inventory fetch failed)" not in result.stderr, (site, result.stderr)


@pytest.mark.parametrize("job_stderr", JOB_FAILURES)
def test_dispatch_watch_reads_fall_back_to_the_pat(tmp_path: Path, job_stderr: str) -> None:
	watch = (SCRIPTS / "dispatch_and_watch_workflow_run.sh").read_text(encoding="utf-8")
	assert ". \"${SCRIPT_DIR}/comprehensive_test_and_release_gh_api.sh\"" in watch
	assert f"\t{DISPATCH_WATCH_REGISTRATION}\n" in watch
	assert DISPATCH_WATCH_STATUS in watch
	env = _env(tmp_path, FAKE_JOB_STDERR=job_stderr, FAKE_JOB_RC="1", FAKE_PAT_STDOUT="4242")
	body = (
		f'TARGET_REPO="{REPO}"\n'
		f'REGISTRATION_QUERY="repos/{REPO}/actions/workflows/x.yml/runs?event=workflow_dispatch&per_page=10"\n'
		"REGISTRATION_JQ='[.workflow_runs[]] | sort_by(.created_at) | last | .id // empty'\n"
		f"{DISPATCH_WATCH_REGISTRATION}\n"
		'printf "new_id=%s\\n" "${NEW_ID}"\n'
		f"{DISPATCH_WATCH_STATUS}\n"
		'printf "run_json=%s\\n" "${RUN_JSON}"\n'
		'echo "rc=$?"'
	)
	result = _run(tmp_path, body, env, RELEASE_GH_API, strict=True)
	_assert_pat_fallback(result, env)
	assert "new_id=4242\n" in result.stdout
	assert "run_json=4242\n" in result.stdout


@pytest.mark.parametrize("job_stderr", JOB_FAILURES)
def test_smoke_cancel_status_falls_back_to_the_pat(tmp_path: Path, job_stderr: str) -> None:
	script = SCRIPTS / "stable_orchestrate_cancel_dispatched_run.sh"
	env = _env(
		tmp_path,
		FAKE_JOB_STDERR=job_stderr,
		FAKE_JOB_RC="1",
		FAKE_PAT_STDOUT="completed",
		TEST_REPO=REPO,
		DISPATCHED_RUN_ID="4242",
		TRACKING_NUMBER="7",
		SMOKE_CANCEL_POLL_SECS="0",
	)
	wrapper = tmp_path / "cleanup_step.sh"
	wrapper.write_text(f"set -euo pipefail\nbash '{script}'\necho \"rc=$?\"\n", encoding="utf-8")
	result = subprocess.run(["bash", str(wrapper)], env=env, capture_output=True, text=True, timeout=60, check=False)
	_assert_pat_fallback(result, env)
	assert "ORCHESTRATE_SMOKE_DISPATCH_CANCEL run=4242 outcome=already_completed" in result.stderr
	assert not [call for call in _calls(env) if "-X POST" in call]


@pytest.mark.parametrize("job_stderr", JOB_FAILURES)
def test_promote_cycle_gate_runs_read_falls_back_to_the_pat(tmp_path: Path, job_stderr: str) -> None:
	promote = (SCRIPTS / "promote_main_cycle.sh").read_text(encoding="utf-8")
	assert f"\t{PROMOTE_IDLE_READ}\n" in promote
	assert f"\t{PROMOTE_WAIT_READ}\n" in promote
	function = _promote_gate_runs_read_function()
	shapes = {
		"idle": f'{PROMOTE_IDLE_READ}\nprintf "idle=%s\\n" "${{gate_runs_json}}"',
		"wait": f'for _pass in 1; do\n\t{PROMOTE_WAIT_READ}\n\tprintf "wait=%s\\n" "${{runs_json}}"\ndone',
	}
	for shape, call in shapes.items():
		run_dir = tmp_path / shape
		run_dir.mkdir()
		env = _env(
			run_dir,
			FAKE_JOB_STDERR=job_stderr,
			FAKE_JOB_RC="1",
			FAKE_JOB_STDOUT="job-output",
			GH_RETRY_MAX_ATTEMPTS="1",
			PROMOTE_CYCLE_GATE_WORKFLOW_FILE="test-and-mark-stable.yml",
		)
		body = f'{function}\n{call}\nwait\necho "rc=$?"'
		result = _run(run_dir, body, env, GH_HELPERS, strict=True)
		_assert_pat_fallback(result, env)
		assert f"{shape}=pat-output\n" in result.stdout
		assert _tokens(env) == [JOB_TOKEN, PAT]
		if shape == "idle":
			# The caller's stderr filter keeps only the contractual line.
			assert "HTTP 502" not in result.stderr
			assert "error connecting" not in result.stderr
		if "HTTP 403" in job_stderr:
			assert "GH_READ_FALLBACK reason=" in result.stderr


@pytest.mark.parametrize("overrides", ({"GH_READ_TOKEN": ""}, {"GH_READ_TOKEN_ENABLED": "false"}))
def test_promote_cycle_gate_runs_read_stays_on_the_pat_when_unset_or_disabled(
	tmp_path: Path, overrides: dict[str, str]
) -> None:
	env = _env(tmp_path, GH_RETRY_MAX_ATTEMPTS="1", PROMOTE_CYCLE_GATE_WORKFLOW_FILE="test-and-mark-stable.yml", **overrides)
	body = f'{_promote_gate_runs_read_function()}\n{PROMOTE_IDLE_READ}\nprintf "idle=%s\\n" "${{gate_runs_json}}"\nwait\necho "rc=$?"'
	result = _run(tmp_path, body, env, GH_HELPERS, strict=True)
	assert result.returncode == 0, result.stderr
	assert "idle=pat-output\n" in result.stdout
	assert _tokens(env) == [PAT]


# --- job-token failures never fail a release-gate polling step ------------------
#
# Follow-up to #9888 (unblock judge on PR #9897): every read that a step with
# GH_READ_TOKEN reaches must fall back to the PAT when the job-token call
# fails with a permission 403, a rate limit, an HTTP 502 or a non-HTTP error,
# so the step keeps the PAT's answer and exits 0. The stub below fails every
# job-token call and answers PAT calls per endpoint; `sleep` is stubbed so the
# loops run instantly. Scripts run under `set -euo pipefail` (bash -euo).

JOB_TOKEN_FAILURES = (
	pytest.param("gh: Resource not accessible by integration (HTTP 403)", "403", id="http403"),
	pytest.param("gh: API rate limit exceeded for installation ID 1. (HTTP 403)", "rate_limit", id="rate_limit"),
	pytest.param("gh: Server Error (HTTP 502)", "error", id="http502"),
	pytest.param("error connecting to api.github.com", "error", id="non_http"),
)

REVIEW_HEAD_SHA = "a" * 40

SITES_FAKE_GH = r"""#!/usr/bin/env bash
printf 'token=%s args=%s\n' "${GH_TOKEN:-}" "$*" >> "${FAKE_GH_CALLS}"
if [ "${GH_TOKEN:-}" = "${FAKE_JOB_TOKEN}" ]; then
	printf '%s\n' "${FAKE_JOB_STDERR}" >&2
	exit 1
fi
next_count()
{
	local count_file="${FAKE_STATE_DIR}/$1" count=0
	[ -f "${count_file}" ] && count="$(cat "${count_file}")"
	count=$((count + 1))
	printf '%s' "${count}" > "${count_file}"
	printf '%s' "${count}"
}
args="$*"
case "${args}" in
	"workflow run "*) exit 0 ;;
	*"-X POST "*"/cancel") exit 0 ;;
	*"/runs?event=workflow_dispatch&per_page=1 "*) echo 100 ;;
	*"/runs?event=workflow_dispatch&per_page=10 "*) echo 101 ;;
	*"actions/runs/101 --jq {status, conclusion}") echo '{"status":"completed","conclusion":"success"}' ;;
	*"actions/runs/101 --jq .status"*)
		if [ "$(next_count cancel_status)" -le 1 ]; then echo queued; else echo completed; fi
		;;
	*"actions/runs?branch=ai/issue-1&event=pull_request&per_page=5 "*)
		if [ "$(next_count review_runs)" -le 1 ]; then
			echo '{"id":555,"name":"Internal: AI Review & Autofix","path":".github/workflows/internal-review.yml","status":"in_progress","conclusion":null,"head_sha":"FAKE_SHA"}'
		else
			echo '{"id":555,"name":"Internal: AI Review & Autofix","path":".github/workflows/internal-review.yml","status":"completed","conclusion":"success","head_sha":"FAKE_SHA"}'
		fi
		;;
	*"actions/runs/555/jobs?per_page=10"*)
		echo '{"total_count":1,"jobs":[{"id":77,"name":"review / codex-agent","status":"in_progress","conclusion":null,"steps":[{"name":"Run reviewer models","status":"in_progress","conclusion":null,"started_at":"2026-11-25T00:00:00Z"}]}]}'
		;;
	*"pulls/7 --jq .head.sha"*) echo FAKE_SHA ;;
	*"pulls/7/comments"*) echo 0 ;;
	*"actions/jobs/77/logs"*) echo 'reviewer log line' ;;
	*) printf '%s' "${FAKE_PAT_STDOUT:-pat-output}" ;;
esac
""".replace("FAKE_SHA", REVIEW_HEAD_SHA)


def _sites_env(tmp_path: Path, job_stderr: str, **extra: str) -> dict[str, str]:
	env = _env(tmp_path, FAKE_JOB_STDERR=job_stderr, **extra)
	bin_dir = tmp_path / "bin"
	(bin_dir / "gh").write_text(SITES_FAKE_GH, encoding="utf-8")
	sleep_stub = bin_dir / "sleep"
	sleep_stub.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
	sleep_stub.chmod(0o755)
	state_dir = tmp_path / "fake_state"
	state_dir.mkdir(exist_ok=True)
	env["FAKE_STATE_DIR"] = str(state_dir)
	env["GITHUB_OUTPUT"] = str(tmp_path / "github_output")
	return env


def _run_script(script: Path, args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
	return subprocess.run(
		["bash", "-euo", "pipefail", str(script), *args],
		cwd=REPO_ROOT,
		env=env,
		capture_output=True,
		text=True,
		timeout=120,
		check=False,
	)


def _assert_job_token_tried_then_pat(env: dict[str, str], result: subprocess.CompletedProcess[str], reason: str) -> None:
	tokens = _tokens(env)
	assert JOB_TOKEN in tokens, tokens
	assert tokens[-1] == PAT
	assert f"GH_READ_FALLBACK reason={reason} " in result.stderr
	assert JOB_TOKEN not in result.stdout + result.stderr
	# Every write went out with the PAT.
	for line in _calls(env):
		if "workflow run " in line or "-X POST" in line:
			assert line.startswith(f"token={PAT} "), line


@pytest.mark.parametrize("job_stderr,reason", JOB_TOKEN_FAILURES)
def test_dispatch_and_watch_survives_job_token_failures(tmp_path: Path, job_stderr: str, reason: str) -> None:
	env = _sites_env(tmp_path, job_stderr)
	result = _run_script(
		SCRIPTS / "dispatch_and_watch_workflow_run.sh",
		[
			"--repo", REPO,
			"--workflow", "x.yml",
			"--registration-timeout-secs", "60",
			"--completion-timeout-secs", "60",
		],
		env,
	)
	assert result.returncode == 0, result.stdout + result.stderr
	outputs = Path(env["GITHUB_OUTPUT"]).read_text(encoding="utf-8")
	assert "dispatched_run_id=101" in outputs
	assert "run_id=101" in outputs
	assert "workflow_conclusion=success" in outputs
	_assert_job_token_tried_then_pat(env, result, reason)


@pytest.mark.parametrize("job_stderr,reason", JOB_TOKEN_FAILURES)
def test_review_wait_survives_job_token_failures(tmp_path: Path, job_stderr: str, reason: str) -> None:
	# First poll: in_progress (jobs, PR head, PR comments and job-log reads);
	# second poll: completed/success. All reads opt in to the job token.
	env = _sites_env(
		tmp_path,
		job_stderr,
		TEST_REPO=REPO,
		ISSUE_NUMBER="1",
		PR_NUMBER="7",
		REVIEW_TIMEOUT="30",
		REVIEW_PHASE_HANDOFF_BUDGET_MINUTES="10",
		POLL_INTERVAL="1",
	)
	result = _run_script(SCRIPTS / "stable_e2e_step_wait_review.sh", [], env)
	assert result.returncode == 0, result.stdout + result.stderr
	outputs = Path(env["GITHUB_OUTPUT"]).read_text(encoding="utf-8")
	assert "status=success" in outputs
	assert "review_run_id=555" in outputs
	assert "Review run #555: status=in_progress" in result.stdout
	calls = "\n".join(_calls(env))
	for endpoint in ("actions/runs/555/jobs", "pulls/7 --jq", "pulls/7/comments", "actions/jobs/77/logs"):
		assert f"token={PAT} args=api repos/{REPO}/{endpoint}" in calls, endpoint
	_assert_job_token_tried_then_pat(env, result, reason)


@pytest.mark.parametrize("job_stderr,reason", JOB_TOKEN_FAILURES)
def test_orchestrate_cancel_status_poll_survives_job_token_failures(tmp_path: Path, job_stderr: str, reason: str) -> None:
	env = _sites_env(
		tmp_path,
		job_stderr,
		TEST_REPO=REPO,
		DISPATCHED_RUN_ID="101",
		RUN_ID="",
		TRACKING_NUMBER="",
		SMOKE_CANCEL_POLL_SECS="0",
	)
	result = _run_script(SCRIPTS / "stable_orchestrate_cancel_dispatched_run.sh", [], env)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "ORCHESTRATE_SMOKE_DISPATCH_CANCEL run=101 outcome=cancelled" in result.stderr
	assert f"token={PAT} args=api -X POST repos/{REPO}/actions/runs/101/cancel" in _calls(env)
	_assert_job_token_tried_then_pat(env, result, reason)


# Each case runs the call site's own source text (asserted present in the
# script) with its variables bound, so a changed call site fails here.
# The promote cycle's gate-run reads go through promote_cycle_gate_runs_read
# and are covered by test_promote_cycle_gate_runs_read_falls_back_to_the_pat.
GH_READ_CALL_SITES = (
	pytest.param(
		"workflow_failure_heal_queue.sh",
		'gh_retry gh_read --same-repo-only api --method GET --paginate --slurp "repos/${SELF_REPO}/issues/${QUEUE_ISSUE}/comments?per_page=100" > "${COMMENTS_FILE}" 2> >(grep -a \'^GH_READ_FALLBACK \' >&2 || true)',
		'cat "${COMMENTS_FILE}"',
		id="heal_queue_comments",
	),
	pytest.param(
		"workflow_failure_heal_queue.sh",
		'gh_retry gh_read --same-repo-only api --method GET "repos/${SELF_REPO}/actions/runs/${HOLDER_RUN}" > "${HOLDER_RUN_FILE}" 2> >(grep -a \'^GH_READ_FALLBACK \' >&2 || true)',
		'cat "${HOLDER_RUN_FILE}"',
		id="heal_queue_holder_run",
	),
)


@pytest.mark.parametrize("job_stderr,reason", JOB_TOKEN_FAILURES)
@pytest.mark.parametrize("script_name,call_site,show", GH_READ_CALL_SITES)
def test_gh_read_call_sites_survive_job_token_failures(
	tmp_path: Path, script_name: str, call_site: str, show: str, job_stderr: str, reason: str
) -> None:
	assert call_site in (SCRIPTS / script_name).read_text(encoding="utf-8")
	env = _sites_env(tmp_path, job_stderr)
	body = "\n".join(
		(
			"set -euo pipefail",
			f'PROMOTE_CYCLE_GATE_WORKFLOW_FILE=x.yml SELF_REPO="{REPO}" QUEUE_ISSUE=1 HOLDER_RUN=5',
			f'COMMENTS_FILE="{tmp_path}/comments.json" HOLDER_RUN_FILE="{tmp_path}/holder.json"',
			call_site,
			show,
			"wait",
		)
	)
	result = _run(tmp_path, body, env)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "pat-output"
	assert _tokens(env) == [JOB_TOKEN, PAT]
	assert re.search(rf"^GH_READ_FALLBACK reason={reason} caller=poller\.sh$", result.stderr, re.MULTILINE), result.stderr
	assert job_stderr not in result.stderr
	assert JOB_TOKEN not in result.stdout + result.stderr


@pytest.mark.parametrize("job_stderr,reason", JOB_TOKEN_FAILURES)
def test_gh_review_pr_state_survives_job_token_failures(tmp_path: Path, job_stderr: str, reason: str) -> None:
	env = _sites_env(tmp_path, job_stderr, FAKE_PAT_STDOUT="closed")
	env["RUNNER_TEMP"] = ""
	result = _run(tmp_path, f"set -euo pipefail\ngh_review_pr_state {REPO} 7\nwait", env)
	assert result.returncode == 0, result.stderr
	assert result.stdout.strip() == "closed"
	assert _tokens(env) == [JOB_TOKEN, PAT]
	assert f"GH_READ_FALLBACK reason={reason} caller=poller.sh" in result.stderr
	assert JOB_TOKEN not in result.stdout + result.stderr


# --- issue #12485: the App token goes first (App, job token, GH_PAT) -----------
#
# A fake gh that also knows the App token (FAKE_APP_*). The token folder sits
# where scripts/gh_app_read_token.sh writes it: $RUNNER_TEMP/gh-app-read.

APP_TOKEN = "app-secret-token-12485"
APP_OLD_TOKEN = "app-old-token-12485"
APP_RATE_LIMIT = "gh: API rate limit exceeded for installation ID 2. (HTTP 403)"
APP_SECONDARY_LIMIT = "gh: You have exceeded a secondary rate limit. (HTTP 403)"

APP_FAKE_GH = r"""#!/usr/bin/env bash
printf 'token=%s args=%s\n' "${GH_TOKEN:-}" "$*" >> "${FAKE_GH_CALLS}"
if [ -n "${FAKE_APP_TOKEN:-}" ] && { [ "${GH_TOKEN:-}" = "${FAKE_APP_TOKEN}" ] || [ "${GH_TOKEN:-}" = "${FAKE_APP_OLD_TOKEN:-unset-old}" ]; }; then
	if [ "${1:-} ${2:-}" = "api -i" ]; then
		printf 'HTTP/2.0 403 Forbidden\r\nX-Ratelimit-Resource: core\r\nX-Ratelimit-Remaining: 0\r\nX-Ratelimit-Reset: %s\r\n\r\n{}' "${FAKE_APP_RESET:-0}"
		exit 1
	fi
	printf '%s' "${FAKE_APP_STDOUT-app-output}"
	if [ -n "${FAKE_APP_STDERR:-}" ]; then
		printf '%s\n' "${FAKE_APP_STDERR}" >&2
	fi
	exit "${FAKE_APP_RC:-0}"
fi
if [ "${GH_TOKEN:-}" = "${FAKE_JOB_TOKEN}" ]; then
	printf '%s' "${FAKE_JOB_STDOUT-job-output}"
	if [ -n "${FAKE_JOB_STDERR:-}" ]; then
		printf '%s\n' "${FAKE_JOB_STDERR}" >&2
	fi
	exit "${FAKE_JOB_RC:-0}"
fi
printf '%s' "${FAKE_PAT_STDOUT:-pat-output}"
if [ -n "${FAKE_PAT_STDERR:-}" ]; then
	printf '%s\n' "${FAKE_PAT_STDERR}" >&2
fi
exit "${FAKE_PAT_RC:-0}"
"""


def _app_folder(tmp_path: Path, expires_in: int = 3600, token: str = APP_TOKEN) -> Path:
	folder = tmp_path / "runner_temp" / "gh-app-read"
	folder.mkdir(mode=0o700, exist_ok=True)
	(folder / "token").write_text(token, encoding="utf-8")
	(folder / "expires_epoch").write_text(str(int(time.time()) + expires_in), encoding="utf-8")
	(folder / "last_attempt").write_text(str(int(time.time())), encoding="utf-8")
	return folder


def _app_env(tmp_path: Path, folder: bool = True, **extra: str) -> dict[str, str]:
	values = {"GH_APP_READ_ENABLED": "true", "FAKE_APP_TOKEN": APP_TOKEN}
	values.update(extra)
	env = _env(tmp_path, **values)
	(tmp_path / "bin" / "gh").write_text(APP_FAKE_GH, encoding="utf-8")
	if folder:
		_app_folder(tmp_path)
	return env


def _app_latch(tmp_path: Path, kind: str) -> Path:
	return tmp_path / "runner_temp" / f"gh_read_app_{kind}_9888_1_poll"


def _fallback_lines(stderr: str) -> list[str]:
	return [line for line in stderr.splitlines() if line.startswith("GH_READ_FALLBACK ")]


def test_app_token_goes_first(tmp_path: Path) -> None:
	env = _app_env(tmp_path)
	result = _run(tmp_path, f'gh_read --same-repo-only api "repos/{REPO}/pulls/1" --jq .state', env, strict=True)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "app-output"
	assert _tokens(env) == [APP_TOKEN]
	assert result.stderr == ""
	assert not list((tmp_path / "runner_temp").glob("gh_read_*"))


@pytest.mark.parametrize(
	"overrides,expected",
	(
		pytest.param({}, [APP_TOKEN, JOB_TOKEN], id="job_token_next"),
		pytest.param({"GH_READ_TOKEN_ENABLED": "false"}, [APP_TOKEN, PAT], id="job_token_off"),
		pytest.param({"GH_READ_TOKEN": ""}, [APP_TOKEN, PAT], id="no_job_token"),
		pytest.param({"FAKE_JOB_STDERR": "gh: Not Found (HTTP 404)", "FAKE_JOB_RC": "1"}, [APP_TOKEN, JOB_TOKEN, PAT], id="pat_last"),
	),
)
def test_token_order_app_then_job_then_pat(tmp_path: Path, overrides: dict[str, str], expected: list[str]) -> None:
	env = _app_env(tmp_path, FAKE_APP_STDERR="gh: Not Found (HTTP 404)", FAKE_APP_RC="1", FAKE_APP_STDOUT="app-partial", **overrides)
	result = _run(tmp_path, f'gh_read --same-repo-only api "repos/{REPO}/pulls/1"', env, strict=True)
	assert result.returncode == 0, result.stderr
	assert _tokens(env) == expected
	assert result.stdout == ("job-output" if expected[-1] == JOB_TOKEN else "pat-output")
	lines = _fallback_lines(result.stderr)
	assert lines[0] == "GH_READ_FALLBACK reason=404 caller=poller.sh token=app"
	# The job-token line keeps its exact format, with no token= key.
	assert lines[1:] == (["GH_READ_FALLBACK reason=404 caller=poller.sh"] if len(expected) == 3 else [])
	assert "HTTP 404" not in result.stderr
	assert APP_TOKEN not in result.stdout + result.stderr


APP_FAILURES = (
	pytest.param("gh: Bad credentials (HTTP 401)", "401", True, id="http401"),
	pytest.param("gh: Resource not accessible by integration (HTTP 403)", "403", True, id="permission403"),
	pytest.param("gh: Not Found (HTTP 404)", "404", False, id="http404"),
	pytest.param("gh: Server Error (HTTP 502)", "error", False, id="http502"),
	pytest.param("error connecting to api.github.com", "error", False, id="non_http"),
)


@pytest.mark.parametrize("app_stderr,reason,latches", APP_FAILURES)
def test_app_failure_kinds(tmp_path: Path, app_stderr: str, reason: str, latches: bool) -> None:
	env = _app_env(tmp_path, FAKE_APP_STDERR=app_stderr, FAKE_APP_RC="1")
	body = f'gh_read api "repos/{REPO}/pulls/1"\necho\ngh_read api "repos/{REPO}/pulls/2"'
	result = _run(tmp_path, body, env, strict=True)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "job-output\njob-output"
	line = f"GH_READ_FALLBACK reason={reason} caller=poller.sh token=app"
	if latches:
		# The App is off for the rest of the job; the job token is untouched.
		assert _tokens(env) == [APP_TOKEN, JOB_TOKEN, JOB_TOKEN]
		assert _fallback_lines(result.stderr) == [line]
		assert _app_latch(tmp_path, "refused").exists()
		assert not (tmp_path / "runner_temp" / "gh_read_refused_9888_1_poll").exists()
	else:
		assert _tokens(env) == [APP_TOKEN, JOB_TOKEN, APP_TOKEN, JOB_TOKEN]
		assert _fallback_lines(result.stderr) == [line, line]
		assert not list((tmp_path / "runner_temp").glob("gh_read_*"))
	assert app_stderr not in result.stderr


@pytest.mark.parametrize(
	"reset_offset,expected_offset",
	(
		pytest.param(1234, 1234, id="header_reset"),
		pytest.param(99999, 300, id="too_far_bounded"),
		pytest.param(None, 300, id="no_reset"),
	),
)
def test_app_primary_rate_limit_latches_until_the_reset(tmp_path: Path, reset_offset: int | None, expected_offset: int) -> None:
	now = int(time.time())
	reset = str(now + reset_offset) if reset_offset is not None else "0"
	env = _app_env(tmp_path, FAKE_APP_STDERR=APP_RATE_LIMIT, FAKE_APP_RC="1", FAKE_APP_RESET=reset)
	body = f'gh_read api "repos/{REPO}/pulls/1"\necho\ngh_read api "repos/{REPO}/pulls/2"'
	result = _run(tmp_path, body, env, strict=True)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "job-output\njob-output"
	# One header probe with the App token, then no App call while latched.
	assert _tokens(env) == [APP_TOKEN, APP_TOKEN, JOB_TOKEN, JOB_TOKEN]
	assert f"args=api -i repos/{REPO}" in _calls(env)[1]
	assert _fallback_lines(result.stderr) == ["GH_READ_FALLBACK reason=rate_limit caller=poller.sh token=app"]
	value = int(_app_latch(tmp_path, "limited").read_text(encoding="utf-8"))
	if reset_offset == expected_offset:
		assert value == now + reset_offset
	else:
		assert now + expected_offset - 5 <= value <= now + expected_offset + 30
	assert not _app_latch(tmp_path, "refused").exists()


def test_app_secondary_rate_limit_latches_for_a_minute(tmp_path: Path) -> None:
	now = int(time.time())
	env = _app_env(tmp_path, FAKE_APP_STDERR=APP_SECONDARY_LIMIT, FAKE_APP_RC="1")
	result = _run(tmp_path, f'gh_read api "repos/{REPO}/pulls/1"', env, strict=True)
	assert result.returncode == 0, result.stderr
	assert _tokens(env) == [APP_TOKEN, JOB_TOKEN]
	value = int(_app_latch(tmp_path, "limited").read_text(encoding="utf-8"))
	assert now + 55 <= value <= now + 90
	assert "GH_READ_FALLBACK reason=rate_limit caller=poller.sh token=app" in result.stderr.splitlines()


def test_app_is_used_again_after_the_reset(tmp_path: Path) -> None:
	env = _app_env(tmp_path)
	limited = _app_latch(tmp_path, "limited")
	limited.write_text(str(int(time.time()) - 1), encoding="utf-8")
	result = _run(tmp_path, f'gh_read api "repos/{REPO}/pulls/1"', env, strict=True)
	assert result.stdout == "app-output"
	assert not limited.exists()
	limited.write_text(str(int(time.time()) + 600), encoding="utf-8")
	result = _run(tmp_path, f'gh_read api "repos/{REPO}/pulls/1"', env, strict=True)
	assert result.stdout == "job-output"
	assert _tokens(env) == [APP_TOKEN, JOB_TOKEN]


@pytest.mark.parametrize("command", WRITE_COMMANDS)
def test_writes_are_refused_with_the_app_on(tmp_path: Path, command: str) -> None:
	env = _app_env(tmp_path)
	result = _run(tmp_path, f"gh_read {command}", env)
	assert result.returncode == 2
	assert _calls(env) == []
	assert "gh_read: refused non-read command" in result.stderr


@pytest.mark.parametrize(
	"command",
	(
		"api user",
		"api /user/repos",
		"api rate_limit",
		f"api repos/{REPO}/actions/variables",
		f"api repos/{REPO}/actions/secrets/NAME",
		f"api repos/{REPO}/actions/variables?per_page=5",
	),
)
def test_endpoints_that_stay_off_the_app_token(tmp_path: Path, command: str) -> None:
	env = _app_env(tmp_path)
	result = _run(tmp_path, f"gh_read {command}", env, strict=True)
	assert result.returncode == 0, result.stderr
	assert APP_TOKEN not in _tokens(env)
	assert "token=app" not in result.stderr


def test_same_repo_only_keeps_other_repos_off_the_app_token(tmp_path: Path) -> None:
	env = _app_env(tmp_path)
	result = _run(tmp_path, "gh_read --same-repo-only api repos/other/private-repo/pulls/1", env, strict=True)
	assert result.returncode == 0, result.stderr
	assert _tokens(env) == [PAT]


@pytest.mark.parametrize("damage", ("expired", "symlink", "empty", "no_folder", "outside_runner_temp", "folder_symlink"))
def test_unusable_token_folder_skips_the_app_quietly(tmp_path: Path, damage: str) -> None:
	env = _app_env(tmp_path, folder=False)
	runner_temp = tmp_path / "runner_temp"
	if damage == "outside_runner_temp":
		env["GH_APP_READ_TOKEN_DIR"] = str(tmp_path / "elsewhere")
		(tmp_path / "elsewhere").mkdir()
		(tmp_path / "elsewhere" / "token").write_text(APP_TOKEN, encoding="utf-8")
		(tmp_path / "elsewhere" / "expires_epoch").write_text(str(int(time.time()) + 3600), encoding="utf-8")
	elif damage == "folder_symlink":
		real = _app_folder(tmp_path)
		real.rename(runner_temp / "real-folder")
		(runner_temp / "gh-app-read").symlink_to(runner_temp / "real-folder")
	elif damage != "no_folder":
		folder = _app_folder(tmp_path, expires_in=-10 if damage == "expired" else 3600)
		if damage == "symlink":
			(tmp_path / "other_token").write_text(APP_TOKEN, encoding="utf-8")
			(folder / "token").unlink()
			(folder / "token").symlink_to(tmp_path / "other_token")
		elif damage == "empty":
			(folder / "token").write_text("", encoding="utf-8")
	result = _run(tmp_path, f'gh_read --same-repo-only api "repos/{REPO}/pulls/1"', env, strict=True)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "job-output"
	assert _tokens(env) == [JOB_TOKEN]
	assert result.stderr == ""


@pytest.mark.parametrize("twin", (False, True))
@pytest.mark.parametrize("app_fails", (False, True))
def test_app_token_is_never_printed_under_xtrace(tmp_path: Path, twin: bool, app_fails: bool) -> None:
	extra = {"FAKE_APP_STDERR": APP_RATE_LIMIT, "FAKE_APP_RC": "1", "FAKE_APP_RESET": str(int(time.time()) + 100)} if app_fails else {}
	env = _app_env(tmp_path, **extra)
	call = f'gh_api_safe_quiet_print_read "repos/{REPO}/pulls/1"' if twin else f'gh_read api "repos/{REPO}/pulls/1"'
	result = _run(tmp_path, f'set -x\n{call}\necho "x-$-"', env, RELEASE_GH_API if twin else GH_HELPERS)
	assert result.returncode == 0, result.stderr
	assert APP_TOKEN not in result.stdout + result.stderr
	assert JOB_TOKEN not in result.stdout + result.stderr
	assert _tokens(env)[0] == APP_TOKEN
	# xtrace is restored for the caller.
	assert "x" in result.stdout.rsplit("x-", 1)[1]


@pytest.mark.parametrize("twin", (False, True))
@pytest.mark.parametrize("switch", (None, "false", "TRUE-ish", "yes", "1"))
def test_switch_off_is_byte_identical(tmp_path: Path, twin: bool, switch: str | None) -> None:
	if twin:
		body = f'gh_api_safe_quiet_print_read "repos/{REPO}/pulls/1"; echo " rc=$?"\ngh_api_safe_job_token_read "repos/{REPO}/pulls/2"; echo " rc=$?"'
	else:
		body = f'gh_read --same-repo-only api "repos/{REPO}/pulls/1"; echo " rc=$?"\ngh_read api "repos/{REPO}/pulls/2" --jq .state; echo " rc=$?"'
	helper = RELEASE_GH_API if twin else GH_HELPERS
	results = []
	for name, with_folder in (("with_folder", True), ("plain", False)):
		run_dir = tmp_path / name
		run_dir.mkdir()
		env = _app_env(run_dir, folder=with_folder, FAKE_JOB_STDERR="gh: Not Found (HTTP 404)", FAKE_JOB_RC="1")
		if with_folder and switch is not None:
			env["GH_APP_READ_ENABLED"] = switch
		else:
			del env["GH_APP_READ_ENABLED"]
		result = _run(run_dir, body, env, helper, strict=True)
		results.append((result.returncode, result.stdout, result.stderr, _calls(env)))
		assert not list((run_dir / "runner_temp").glob("gh_read_app_*"))
	assert results[0] == results[1]
	assert APP_TOKEN not in "".join(results[0][3])


def test_app_rate_limit_never_opens_the_pat_breaker(tmp_path: Path) -> None:
	env = _app_env(
		tmp_path,
		FAKE_APP_STDERR=APP_SECONDARY_LIMIT,
		FAKE_APP_RC="1",
		FAKE_JOB_STDERR="gh: API rate limit exceeded for installation ID 1. (HTTP 403)",
		FAKE_JOB_RC="1",
		GH_RETRY_READ_ROUTING_ENABLED="true",
		GH_RATE_LIMIT_BREAKER_FILE=str(tmp_path / "breaker"),
		GH_RETRY_MAX_ATTEMPTS="1",
	)
	result = _run(tmp_path, f'gh_retry gh_read --same-repo-only api "repos/{REPO}/pulls/1"', env, strict=True)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "pat-output"
	assert _tokens(env) == [APP_TOKEN, JOB_TOKEN, PAT]
	assert not (tmp_path / "breaker").exists()


def _gh_app_read_token_test_module():
	path = REPO_ROOT / "tests" / "test_gh_app_read_token.py"
	spec = importlib.util.spec_from_file_location("_gh_read_app_refresh_stub", path)
	assert spec and spec.loader
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def test_refresh_near_expiry_fetches_once_for_parallel_callers(tmp_path: Path) -> None:
	stub = _gh_app_read_token_test_module()
	stub_cls = stub._Stub
	stub_cls.seen = []
	stub_cls.broker_status = 200
	stub_cls.broker_raw = None
	stub_cls.broker_delay = 1.0
	stub_cls.expires_in = 3600
	stub_cls.grants = 0
	server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), stub_cls)
	server.daemon_threads = True
	threading.Thread(target=server.serve_forever, daemon=True).start()
	try:
		port = server.server_address[1]
		config = tmp_path / "claude_engine.json"
		config.write_text(json.dumps({"broker_url": f"http://127.0.0.1:{port}/v1/pool"}), encoding="utf-8")
		curl_bin = tmp_path / "curl-bin"
		curl_bin.mkdir()
		if shutil.which("curl") is None:
			fake_curl = curl_bin / "curl"
			fake_curl.write_text(stub.FAKE_CURL, encoding="utf-8")
			fake_curl.chmod(fake_curl.stat().st_mode | stat.S_IXUSR)
		env = _app_env(
			tmp_path,
			folder=False,
			FAKE_APP_TOKEN="ghs_appReadToken1x",
			FAKE_APP_OLD_TOKEN=APP_OLD_TOKEN,
			GITHUB_ACTIONS="false",
			CLAUDE_ENGINE_CONFIG=str(config),
			ACTIONS_ID_TOKEN_REQUEST_URL=f"http://127.0.0.1:{port}/oidc?api-version=2.0",
			ACTIONS_ID_TOKEN_REQUEST_TOKEN=stub.REQUEST_TOKEN,
			NO_PROXY="127.0.0.1,localhost",
			no_proxy="127.0.0.1,localhost",
		)
		env["PATH"] = f"{env['PATH']}{os.pathsep}{curl_bin}"
		folder = _app_folder(tmp_path, expires_in=60, token=APP_OLD_TOKEN)
		(folder / "last_attempt").write_text(str(int(time.time()) - 600), encoding="utf-8")
		(folder / "broker_requests").write_text("1", encoding="utf-8")
		script = tmp_path / "poller.sh"
		script.write_text(f"set -euo pipefail\nsource '{GH_HELPERS}'\ngh_read api \"repos/{REPO}/pulls/1\"\n", encoding="utf-8")
		procs = [
			subprocess.Popen(["bash", str(script)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
			for _ in range(5)
		]
		outputs = [proc.communicate(timeout=60) for proc in procs]
	finally:
		server.shutdown()
		server.server_close()
	assert all(proc.returncode == 0 for proc in procs), outputs
	assert [out for out, _err in outputs] == ["app-output"] * 5
	assert len(stub.broker_posts()) == 1
	every_stream = "".join(out + err for out, err in outputs)
	assert "::add-mask::" not in every_stream
	assert "ghs_appReadToken1x" not in every_stream
	assert APP_OLD_TOKEN not in every_stream
	assert every_stream.count("GH_APP_READ_TOKEN op=refresh outcome=granted reason=ok") == 1
	assert (folder / "token").read_text(encoding="utf-8") == "ghs_appReadToken1x"
	assert JOB_TOKEN not in _tokens(env)


# --- the twin: App, job token, then the PAT loop --------------------------------


@pytest.mark.parametrize(
	"overrides,expected,stdout",
	(
		pytest.param({}, [APP_TOKEN], "app-output", id="app_answers"),
		pytest.param({"FAKE_APP_STDERR": "gh: Not Found (HTTP 404)", "FAKE_APP_RC": "1"}, [APP_TOKEN, JOB_TOKEN], "job-output", id="job_next"),
		pytest.param(
			{"FAKE_APP_STDERR": "gh: Not Found (HTTP 404)", "FAKE_APP_RC": "1", "FAKE_JOB_STDERR": "gh: Not Found (HTTP 404)", "FAKE_JOB_RC": "1"},
			[APP_TOKEN, JOB_TOKEN, PAT],
			"pat-output",
			id="pat_last",
		),
		pytest.param({"FAKE_APP_STDERR": "gh: Server Error (HTTP 502)", "FAKE_APP_RC": "1", "GH_READ_TOKEN": ""}, [APP_TOKEN, PAT], "pat-output", id="no_job_token"),
	),
)
def test_twin_order_app_then_job_then_pat(tmp_path: Path, overrides: dict[str, str], expected: list[str], stdout: str) -> None:
	env = _app_env(tmp_path, **overrides)
	result = _run(tmp_path, f'gh_api_safe_quiet_print_read "repos/{REPO}/pulls/1"', env, RELEASE_GH_API, strict=True)
	assert result.returncode == 0, result.stderr
	assert result.stdout == stdout
	assert _tokens(env) == expected
	lines = _fallback_lines(result.stderr)
	if len(expected) > 1:
		assert lines[0].startswith("GH_READ_FALLBACK reason=") and lines[0].endswith(" caller=poller.sh token=app")
		assert all("token=" not in line for line in lines[1:])
	else:
		assert lines == []


def test_twin_shares_the_refused_latch_with_gh_read(tmp_path: Path) -> None:
	env = _app_env(tmp_path, FAKE_APP_STDERR="gh: Bad credentials (HTTP 401)", FAKE_APP_RC="1")
	result = _run(tmp_path, f'gh_api_safe_quiet_print_read "repos/{REPO}/pulls/1"', env, RELEASE_GH_API, strict=True)
	assert result.stdout == "job-output"
	assert "GH_READ_FALLBACK reason=401 caller=poller.sh token=app" in result.stderr.splitlines()
	assert _app_latch(tmp_path, "refused").exists()
	result = _run(tmp_path, f'gh_read api "repos/{REPO}/pulls/1"', env, strict=True)
	assert result.stdout == "job-output"
	assert _tokens(env) == [APP_TOKEN, JOB_TOKEN, JOB_TOKEN]


def test_twin_primary_rate_limit_reads_the_reset_header(tmp_path: Path) -> None:
	reset = int(time.time()) + 777
	env = _app_env(tmp_path, FAKE_APP_STDERR=APP_RATE_LIMIT, FAKE_APP_RC="1", FAKE_APP_RESET=str(reset))
	body = f'gh_api_safe_quiet_print_read "repos/{REPO}/pulls/1"\necho\ngh_api_safe_quiet_print_read "repos/{REPO}/pulls/2"'
	result = _run(tmp_path, body, env, RELEASE_GH_API, strict=True)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "job-output\njob-output"
	assert _tokens(env) == [APP_TOKEN, APP_TOKEN, JOB_TOKEN, JOB_TOKEN]
	assert f"args=api -i repos/{REPO}" in _calls(env)[1]
	assert int(_app_latch(tmp_path, "limited").read_text(encoding="utf-8")) == reset
	assert _fallback_lines(result.stderr) == ["GH_READ_FALLBACK reason=rate_limit caller=poller.sh token=app"]


@pytest.mark.parametrize("args", (f"repos/{REPO}/actions/variables", "repos/other/private-repo/pulls/1", "user"))
def test_twin_keeps_excluded_and_other_targets_off_the_app_token(tmp_path: Path, args: str) -> None:
	env = _app_env(tmp_path)
	_run(tmp_path, f'gh_api_safe_quiet_print_read "{args}"', env, RELEASE_GH_API)
	assert APP_TOKEN not in _tokens(env)


@pytest.mark.parametrize("args", (f"-X POST repos/{REPO}/actions/runs/1/cancel", f"repos/{REPO}/issues/1/comments -f body=x", "graphql"))
def test_twin_never_sends_a_write_through_the_app_token(tmp_path: Path, args: str) -> None:
	env = _app_env(tmp_path)
	result = _run(tmp_path, f'gh_api_safe_job_token_read {args}; echo "rc=$?"', env, RELEASE_GH_API)
	assert "rc=2" in result.stdout
	assert _calls(env) == []
	_run(tmp_path, f"GH_API_SAFE_USE_READ_TOKEN=1 gh_api_safe_quiet_print {args}", env, RELEASE_GH_API)
	assert _tokens(env) == [PAT]


# --- a refreshed token is masked inside Actions (review of #12485) -------------

APP_REFRESHED_TOKEN = "app-refreshed-token-12485"

FAKE_REFRESH_HELPER = r"""#!/usr/bin/env bash
[ "${1:-}" = "refresh" ] || exit 0
printf '%s' "${FAKE_REFRESH_TOKEN}" > "${GH_APP_READ_TOKEN_DIR}/token"
printf '%s' "$(( $(date +%s) + 3600 ))" > "${GH_APP_READ_TOKEN_DIR}/expires_epoch"
printf '%s' "$(date +%s)" > "${GH_APP_READ_TOKEN_DIR}/last_attempt"
echo "::add-mask::${FAKE_REFRESH_TOKEN}"
echo "helper noise ${FAKE_REFRESH_TOKEN}"
echo "GH_APP_READ_TOKEN op=refresh outcome=granted reason=ok" >&2
exit 0
"""


@pytest.mark.parametrize("caller", ("gh_read", "gh_retry", "twin"))
@pytest.mark.parametrize("in_actions", (True, False))
def test_refreshed_token_mask_line_reaches_the_runner_only_in_actions(tmp_path: Path, caller: str, in_actions: bool) -> None:
	helper_dir = tmp_path / "fake-helper"
	helper_dir.mkdir()
	(helper_dir / "gh_app_read_token.sh").write_text(FAKE_REFRESH_HELPER, encoding="utf-8")
	env = _app_env(
		tmp_path,
		folder=False,
		FAKE_APP_TOKEN=APP_REFRESHED_TOKEN,
		FAKE_REFRESH_TOKEN=APP_REFRESHED_TOKEN,
		GITHUB_ACTIONS="true" if in_actions else "false",
		GH_RETRY_READ_ROUTING_ENABLED="true",
	)
	folder = _app_folder(tmp_path, expires_in=60, token=APP_OLD_TOKEN)
	(folder / "last_attempt").write_text(str(int(time.time()) - 600), encoding="utf-8")
	if caller == "twin":
		body = f"_GH_API_SAFE_APP_HELPER_DIR='{helper_dir}'\ncd /\ngh_api_safe_quiet_print_read \"repos/{REPO}/pulls/1\""
		helper = RELEASE_GH_API
	else:
		call = f'gh_read api "repos/{REPO}/pulls/1"' if caller == "gh_read" else f'gh_retry gh_read --same-repo-only api "repos/{REPO}/pulls/1"'
		body = f"_GH_READ_APP_HELPER_DIR='{helper_dir}'\n{call}"
		helper = GH_HELPERS
	result = _run(tmp_path, body, env, helper, strict=True)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "app-output"
	assert _tokens(env) == [APP_REFRESHED_TOKEN]
	lines = result.stderr.splitlines()
	assert "GH_APP_READ_TOKEN op=refresh outcome=granted reason=ok" in lines
	assert "helper noise" not in result.stderr
	mask_line = f"::add-mask::{APP_REFRESHED_TOKEN}"
	if in_actions:
		# The mask line comes before the log line, as the helper printed them.
		assert lines.index(mask_line) < lines.index("GH_APP_READ_TOKEN op=refresh outcome=granted reason=ok")
		assert result.stderr.count(APP_REFRESHED_TOKEN) == 1
	else:
		assert APP_REFRESHED_TOKEN not in result.stdout + result.stderr


def test_gh_retry_never_replays_a_foreign_mask_line(tmp_path: Path) -> None:
	env = _app_env(
		tmp_path,
		FAKE_APP_STDERR=f"::add-mask::zzz\n::add-mask::{APP_TOKEN}x",
		GITHUB_ACTIONS="true",
		GH_RETRY_READ_ROUTING_ENABLED="true",
	)
	result = _run(tmp_path, f'gh_retry gh_read --same-repo-only api "repos/{REPO}/pulls/1"', env, strict=True)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "app-output"
	assert "::add-mask::" not in result.stderr


@pytest.mark.parametrize("twin", (False, True))
def test_refreshed_token_never_reaches_a_captured_stderr(tmp_path: Path, twin: bool) -> None:
	# Review of #12485: a routed gh_retry (or the twin) whose stderr a caller
	# captures and prints again mid-line must not hold the refreshed token; the
	# mask line goes to the step's stderr copy taken when the helper is sourced.
	helper_dir = tmp_path / "fake-helper"
	helper_dir.mkdir()
	(helper_dir / "gh_app_read_token.sh").write_text(FAKE_REFRESH_HELPER, encoding="utf-8")
	failure = "gh: Server Error (HTTP 502)"
	env = _app_env(
		tmp_path,
		folder=False,
		FAKE_APP_TOKEN=APP_REFRESHED_TOKEN,
		FAKE_REFRESH_TOKEN=APP_REFRESHED_TOKEN,
		FAKE_APP_STDERR=failure,
		FAKE_APP_RC="1",
		FAKE_JOB_STDERR=failure,
		FAKE_JOB_RC="1",
		FAKE_PAT_STDERR=failure,
		FAKE_PAT_RC="1",
		GITHUB_ACTIONS="true",
		GH_RETRY_READ_ROUTING_ENABLED="true",
		GH_RETRY_MAX_ATTEMPTS="1",
	)
	folder = _app_folder(tmp_path, expires_in=60, token=APP_OLD_TOKEN)
	(folder / "last_attempt").write_text(str(int(time.time()) - 600), encoding="utf-8")
	captured = tmp_path / "captured_err"
	if twin:
		call = f'gh_api_safe_quiet_print_read "repos/{REPO}/pulls/1"'
		body = f"_GH_API_SAFE_APP_HELPER_DIR='{helper_dir}'\nrc=0\n{call} 2>'{captured}' || rc=$?\necho \"rc=$rc\""
		helper = RELEASE_GH_API
	else:
		call = f'gh_retry gh_read --same-repo-only api "repos/{REPO}/pulls/1"'
		body = f"_GH_READ_APP_HELPER_DIR='{helper_dir}'\nrc=0\n{call} 2>'{captured}' || rc=$?\necho \"rc=$rc\""
		helper = GH_HELPERS
	result = _run(tmp_path, body, env, helper, strict=True)
	assert result.returncode == 0, result.stderr
	assert "rc=0" not in result.stdout
	assert _tokens(env)[0] == APP_REFRESHED_TOKEN
	captured_text = captured.read_text(encoding="utf-8")
	assert "GH_APP_READ_TOKEN op=refresh outcome=granted reason=ok" in captured_text
	assert APP_REFRESHED_TOKEN not in captured_text
	assert "::add-mask::" not in captured_text
	assert result.stderr.splitlines().count(f"::add-mask::{APP_REFRESHED_TOKEN}") == 1


@pytest.mark.parametrize("helper_name", ("gh_helpers", "twin"))
@pytest.mark.parametrize("switch", (None, "false"))
def test_switch_off_opens_no_mask_fd(tmp_path: Path, helper_name: str, switch: str | None) -> None:
	env = _app_env(tmp_path, GITHUB_ACTIONS="true")
	if switch is None:
		del env["GH_APP_READ_ENABLED"]
	else:
		env["GH_APP_READ_ENABLED"] = switch
	var = "_GH_READ_APP_MASK_FD" if helper_name == "gh_helpers" else "_GH_API_SAFE_APP_MASK_FD"
	helper = GH_HELPERS if helper_name == "gh_helpers" else RELEASE_GH_API
	result = _run(tmp_path, f'echo "fd=${{{var}:-none}}"', env, helper, strict=True)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "fd=none\n"
	assert result.stderr == ""


@pytest.mark.parametrize("twin", (False, True))
@pytest.mark.parametrize("sink", ("devnull", "file"))
def test_no_mask_fd_from_a_discarded_stderr_and_no_unmasked_refresh(tmp_path: Path, twin: bool, sink: str) -> None:
	# Review of #12485: a caller that sources the helper with `2>/dev/null` (or
	# into a file) must not get a mask fd that points there; inside Actions the
	# refresh is then skipped, so the runner never holds an unmasked token.
	helper_dir = tmp_path / "fake-helper"
	helper_dir.mkdir()
	(helper_dir / "gh_app_read_token.sh").write_text(FAKE_REFRESH_HELPER, encoding="utf-8")
	env = _app_env(
		tmp_path,
		folder=False,
		FAKE_APP_TOKEN=APP_OLD_TOKEN,
		FAKE_REFRESH_TOKEN=APP_REFRESHED_TOKEN,
		GITHUB_ACTIONS="true",
	)
	folder = _app_folder(tmp_path, expires_in=60, token=APP_OLD_TOKEN)
	(folder / "last_attempt").write_text(str(int(time.time()) - 600), encoding="utf-8")
	target = "/dev/null" if sink == "devnull" else str(tmp_path / "source_err")
	if twin:
		helper, var, dir_var = RELEASE_GH_API, "_GH_API_SAFE_APP_MASK_FD", "_GH_API_SAFE_APP_HELPER_DIR"
		call = f'gh_api_safe_quiet_print_read "repos/{REPO}/pulls/1"'
	else:
		helper, var, dir_var = GH_HELPERS, "_GH_READ_APP_MASK_FD", "_GH_READ_APP_HELPER_DIR"
		call = f'gh_read api "repos/{REPO}/pulls/1"'
	script = tmp_path / "poller.sh"
	script.write_text(
		f"set -euo pipefail\nsource '{helper}' 2>'{target}'\necho \"fd=${{{var}:-none}}\"\n{dir_var}='{helper_dir}'\n{call}\n",
		encoding="utf-8",
	)
	result = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=60, check=False)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "fd=none\napp-output"
	assert _tokens(env) == [APP_OLD_TOKEN]
	assert (folder / "token").read_text(encoding="utf-8") == APP_OLD_TOKEN
	assert APP_REFRESHED_TOKEN not in result.stdout + result.stderr
	if sink == "file":
		assert APP_REFRESHED_TOKEN not in Path(target).read_text(encoding="utf-8")


@pytest.mark.parametrize("twin", (False, True))
def test_refresh_skip_without_mask_fd_is_logged_once_per_job(tmp_path: Path, twin: bool) -> None:
	# Review of #12485: inside Actions, a caller that sourced the helper with
	# `2>/dev/null` gets no mask fd, so the near-expiry refresh is skipped; the
	# skip is logged once per job (token-free) instead of silently.
	helper_dir = tmp_path / "fake-helper"
	helper_dir.mkdir()
	(helper_dir / "gh_app_read_token.sh").write_text(FAKE_REFRESH_HELPER, encoding="utf-8")
	env = _app_env(
		tmp_path,
		folder=False,
		FAKE_APP_TOKEN=APP_OLD_TOKEN,
		FAKE_REFRESH_TOKEN=APP_REFRESHED_TOKEN,
		GITHUB_ACTIONS="true",
	)
	folder = _app_folder(tmp_path, expires_in=60, token=APP_OLD_TOKEN)
	(folder / "last_attempt").write_text(str(int(time.time()) - 600), encoding="utf-8")
	if twin:
		helper, dir_var = RELEASE_GH_API, "_GH_API_SAFE_APP_HELPER_DIR"
		call = f'gh_api_safe_quiet_print_read "repos/{REPO}/pulls/1"'
	else:
		helper, dir_var = GH_HELPERS, "_GH_READ_APP_HELPER_DIR"
		call = f'gh_read api "repos/{REPO}/pulls/1"'
	script = tmp_path / "poller.sh"
	script.write_text(
		f"set -euo pipefail\nsource '{helper}' 2>/dev/null\n{dir_var}='{helper_dir}'\n{call}\necho\n{call}\n",
		encoding="utf-8",
	)
	result = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=60, check=False)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "app-output\napp-output"
	assert _tokens(env) == [APP_OLD_TOKEN, APP_OLD_TOKEN]
	assert (folder / "token").read_text(encoding="utf-8") == APP_OLD_TOKEN
	assert result.stderr.splitlines().count("GH_APP_READ_TOKEN op=refresh outcome=skipped reason=no_mask_fd") == 1
	assert (tmp_path / "runner_temp" / "gh_read_app_refresh_skipped_9888_1_poll").exists()
	assert APP_REFRESHED_TOKEN not in result.stdout + result.stderr


# --- refresh from the helper `fetch` recorded (review of #12405) ---------------
#
# The staged runtime copies of gh_helpers.sh (stage_workflow_support.sh, the
# poller's scripts/) have no gh_app_read_token.sh next to them; the refresh
# then runs the helper path `fetch` wrote to <folder>/helper_path, and logs
# `reason=helper_missing` once per job when neither copy exists.


@pytest.mark.parametrize("twin", (False, True))
def test_refresh_falls_back_to_the_recorded_helper(tmp_path: Path, twin: bool) -> None:
	helper_dir = tmp_path / "support" / "scripts"
	helper_dir.mkdir(parents=True)
	(helper_dir / "gh_app_read_token.sh").write_text(FAKE_REFRESH_HELPER, encoding="utf-8")
	empty_dir = tmp_path / "staged-scripts"
	empty_dir.mkdir()
	env = _app_env(
		tmp_path,
		folder=False,
		FAKE_APP_TOKEN=APP_REFRESHED_TOKEN,
		FAKE_REFRESH_TOKEN=APP_REFRESHED_TOKEN,
		GITHUB_ACTIONS="false",
	)
	folder = _app_folder(tmp_path, expires_in=60, token=APP_OLD_TOKEN)
	(folder / "last_attempt").write_text(str(int(time.time()) - 600), encoding="utf-8")
	(folder / "helper_path").write_text(str(helper_dir / "gh_app_read_token.sh"), encoding="utf-8")
	if twin:
		body = f"_GH_API_SAFE_APP_HELPER_DIR='{empty_dir}'\ngh_api_safe_quiet_print_read \"repos/{REPO}/pulls/1\""
		helper = RELEASE_GH_API
	else:
		body = f"_GH_READ_APP_HELPER_DIR='{empty_dir}'\ngh_read api \"repos/{REPO}/pulls/1\""
		helper = GH_HELPERS
	result = _run(tmp_path, body, env, helper, strict=True)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "app-output"
	assert _tokens(env) == [APP_REFRESHED_TOKEN]
	assert "GH_APP_READ_TOKEN op=refresh outcome=granted reason=ok" in result.stderr.splitlines()
	assert "helper_missing" not in result.stderr
	assert (folder / "token").read_text(encoding="utf-8") == APP_REFRESHED_TOKEN


@pytest.mark.parametrize("twin", (False, True))
@pytest.mark.parametrize("recorded", ("none", "symlink", "wrong_name", "relative"))
def test_refresh_without_any_helper_logs_helper_missing_once(tmp_path: Path, twin: bool, recorded: str) -> None:
	empty_dir = tmp_path / "staged-scripts"
	empty_dir.mkdir()
	env = _app_env(tmp_path, folder=False, FAKE_APP_TOKEN=APP_OLD_TOKEN, GITHUB_ACTIONS="false")
	folder = _app_folder(tmp_path, expires_in=60, token=APP_OLD_TOKEN)
	(folder / "last_attempt").write_text(str(int(time.time()) - 600), encoding="utf-8")
	real = tmp_path / "real" / "gh_app_read_token.sh"
	real.parent.mkdir()
	real.write_text(FAKE_REFRESH_HELPER, encoding="utf-8")
	if recorded == "symlink":
		link = tmp_path / "link" / "gh_app_read_token.sh"
		link.parent.mkdir()
		link.symlink_to(real)
		(folder / "helper_path").write_text(str(link), encoding="utf-8")
	elif recorded == "wrong_name":
		other = tmp_path / "real" / "other.sh"
		other.write_text(FAKE_REFRESH_HELPER, encoding="utf-8")
		(folder / "helper_path").write_text(str(other), encoding="utf-8")
	elif recorded == "relative":
		(folder / "helper_path").write_text("real/gh_app_read_token.sh", encoding="utf-8")
	if twin:
		call = f'gh_api_safe_quiet_print_read "repos/{REPO}/pulls/1"'
		body = f"_GH_API_SAFE_APP_HELPER_DIR='{empty_dir}'\n{call}\necho\n{call}"
		helper = RELEASE_GH_API
	else:
		call = f'gh_read api "repos/{REPO}/pulls/1"'
		body = f"_GH_READ_APP_HELPER_DIR='{empty_dir}'\n{call}\necho\n{call}"
		helper = GH_HELPERS
	result = _run(tmp_path, body, env, helper, strict=True)
	assert result.returncode == 0, result.stderr
	assert result.stdout == "app-output\napp-output"
	assert _tokens(env) == [APP_OLD_TOKEN, APP_OLD_TOKEN]
	assert (folder / "token").read_text(encoding="utf-8") == APP_OLD_TOKEN
	assert result.stderr.splitlines().count("GH_APP_READ_TOKEN op=refresh outcome=skipped reason=helper_missing") == 1
	assert (tmp_path / "runner_temp" / "gh_read_app_refresh_helper_missing_9888_1_poll").exists()
