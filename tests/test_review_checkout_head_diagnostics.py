#!/usr/bin/env python3
"""Contract tests for the REVIEW_HEAD_CHECKOUT summary line.

scripts/review_autofix_step_checkout_pr_head_branch.sh (the body of the
"Checkout PR head branch" step in review_autofix.yml) prints exactly one
REVIEW_HEAD_CHECKOUT line per step run from its EXIT trap. The tests run the
real step body against a real seed/source/split git layout (the harness of
tests/test_review_autofix_merge_precheck.py), with `git` and `sleep` shell
functions (FAKE_FUNCTIONS) defined ahead of the step body, not executables on
PATH. The `git` function can fail `git fetch` with a configured stderr and the
`sleep` function records the backoff without waiting, so the retry policy is
checked unchanged and no real waits run.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from review_autofix_step_scripts import review_autofix_step_script_body  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "review_autofix_step_checkout_pr_head_branch.sh"
SUMMARY_RE = re.compile(
	r"^REVIEW_HEAD_CHECKOUT stage=(?P<stage>[a-z_]+) "
	r"outcome=(?P<outcome>ok|skipped_stale|skipped_no_push|skipped_closed|failed) "
	r"duration_ms=(?P<duration_ms>[0-9]+) "
	r"fetch_ms=(?P<fetch_ms>[0-9]+|na) "
	r"switch_ms=(?P<switch_ms>[0-9]+|na) "
	r"fetch_attempts=(?P<fetch_attempts>[0-9]+) "
	r"git_exit_class=(?P<git_exit_class>none|transport_5xx|network|auth|not_found|other) "
	r"head_match=(?P<head_match>true|false|na) "
	r"exit_code=(?P<exit_code>[0-9]+)$"
)
REAL_GIT = shutil.which("git")

# The fakes are shell functions defined ahead of the step body, not
# executables on PATH: the pre-push gate container mounts the temp dir noexec,
# so PATH shims under tmp_path were skipped and the real git/sleep ran.
#
# git: fails `git fetch` FAKE_GIT_FETCH_FAILURES times with the stderr in
# FAKE_GIT_FETCH_STDERR_FILE, fails FAKE_GIT_FAIL_SUBCMD, and otherwise
# delegates to the real git. sleep: records the backoff, never waits.
FAKE_FUNCTIONS = """git() {
  if [ -n "${FAKE_GIT_TOKEN_LOG:-}" ]; then echo "token=${GH_TOKEN:+set}" >> "${FAKE_GIT_TOKEN_LOG}"; fi
  if [ "${1:-}" = "fetch" ] && [ -n "${FAKE_GIT_FETCH_COUNTER:-}" ]; then
    local fake_git_failed=0
    if [ -f "${FAKE_GIT_FETCH_COUNTER}" ]; then fake_git_failed="$(cat "${FAKE_GIT_FETCH_COUNTER}")"; fi
    if [ "${fake_git_failed}" -lt "${FAKE_GIT_FETCH_FAILURES:-0}" ]; then
      echo "$((fake_git_failed + 1))" > "${FAKE_GIT_FETCH_COUNTER}"
      cat "${FAKE_GIT_FETCH_STDERR_FILE}" >&2
      return 128
    fi
  fi
  if [ -n "${FAKE_GIT_FAIL_SUBCMD:-}" ] && [ "${1:-}" = "${FAKE_GIT_FAIL_SUBCMD}" ]; then
    echo "fake git: ${FAKE_GIT_FAIL_SUBCMD} failed" >&2
    return 1
  fi
  command "${REAL_GIT_BIN}" "$@"
}
sleep() {
  echo "$*" >> "${FAKE_SLEEP_LOG}"
  return 0
}
timeout() {
  echo "$*" >> "${FAKE_TIMEOUT_LOG}"
  shift
  "$@"
}
gh() {
  echo "$* token=${GH_TOKEN:+set}" >> "${FAKE_GH_LOG}"
  if [ -n "${FAKE_GH_RC:-}" ] && [ "${FAKE_GH_RC}" != "0" ]; then
    echo "fake gh: failed" >&2
    return "${FAKE_GH_RC}"
  fi
  printf '%s\\n' "${FAKE_GH_STATE:-}"
  return 0
}
"""


class Layout:
	def __init__(self, root: Path) -> None:
		self.root = root
		self.seed = root / "seed"
		self.source = root / "source"
		self.split = root / "split"
		self.runner_temp = root / "runner_temp"
		self.github_env = root / "github_env"
		self.metadata = root / "meta.json"
		self.payload = root / "payload.json"
		self.sleep_log = root / "sleep.log"
		self.fetch_counter = root / "fetch_counter"
		self.fetch_stderr = root / "fetch_stderr.txt"
		self.gh_log = root / "gh.log"
		self.timeout_log = root / "timeout.log"
		self.git_token_log = root / "git_token.log"
		self.reviewed_sha = ""

	def git(self, *args: str, cwd: Path | None = None) -> str:
		return subprocess.check_output([REAL_GIT, "-C", str(cwd or self.seed), *args], text=True).strip()

	def build(self) -> None:
		self.seed.mkdir()
		self.git("init", "-q", "-b", "main")
		self.git("config", "user.name", "test")
		self.git("config", "user.email", "test@example.invalid")
		(self.seed / "README.md").write_text("base\n")
		self.git("add", "README.md")
		self.git("commit", "-qm", "base")
		self.git("checkout", "-qb", "review/head")
		(self.seed / "added-only-on-pr.txt").write_text("reviewed head\n")
		self.git("add", "added-only-on-pr.txt")
		self.git("commit", "-qm", "pr head")
		self.reviewed_sha = self.git("rev-parse", "HEAD")
		subprocess.run([REAL_GIT, "clone", "-qb", "review/head", str(self.seed), str(self.source)], check=True)
		shutil.copytree(self.source, self.split, ignore=shutil.ignore_patterns(".git"))
		support = self.root / "support"
		support.mkdir()
		(support / "git_ref_health_check.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
		self.support = support
		self.runner_temp.mkdir()
		self.metadata.write_text(json.dumps({"headRefName": "review/head", "headRepoFullName": "o/r"}))
		self.payload.write_text(json.dumps({"head": {"sha": self.reviewed_sha}}))

	def env(self, **overrides: str) -> dict[str, str]:
		env = {
			**os.environ,
			"REAL_GIT_BIN": REAL_GIT,
			"GIT_DIR": str(self.source / ".git"), "GIT_WORK_TREE": str(self.split),
			"PR_NUMBER": "42", "GITHUB_WORKSPACE": str(self.source), "WORKSPACE_PATH": str(self.split),
			"PR_META_FILE": str(self.metadata), "PR_PAYLOAD_FILE": str(self.payload),
			"SUPPORT_SCRIPTS_DIR": str(self.support), "GITHUB_ENV": str(self.github_env),
			"REVIEW_CHECKOUT_SHA": self.reviewed_sha, "REVIEW_HEAD_CHECKOUT_REPOSITORY": "o/r",
			"RUNNER_TEMP": str(self.runner_temp), "FAKE_SLEEP_LOG": str(self.sleep_log),
			"FAKE_GIT_FETCH_COUNTER": str(self.fetch_counter),
			"FAKE_GIT_FETCH_STDERR_FILE": str(self.fetch_stderr),
			# Never let a real runner token reach the step under test.
			"GH_TOKEN": "",
			"FAKE_GH_LOG": str(self.gh_log), "FAKE_TIMEOUT_LOG": str(self.timeout_log),
			"FAKE_GIT_TOKEN_LOG": str(self.git_token_log),
		}
		env.update(overrides)
		return env

	def run(self, *, sourced: bool = False, **overrides: str) -> subprocess.CompletedProcess[str]:
		self.github_env.write_text("")
		if sourced:
			# Mirrors the workflow step: GitHub's bash -eo pipefail shell sources the script file.
			cmd = ["bash", "-c", FAKE_FUNCTIONS + 'set -eo pipefail; source "$1"', "_", str(SCRIPT_PATH)]
		else:
			cmd = ["bash", "-c", FAKE_FUNCTIONS + review_autofix_step_script_body("review_autofix_step_checkout_pr_head_branch.sh")]
		return subprocess.run(cmd, cwd=self.split, env=self.env(**overrides), capture_output=True, text=True)


@pytest.fixture()
def layout(tmp_path: Path) -> Layout:
	if REAL_GIT is None:
		pytest.skip("git is not available")
	if shutil.which("jq") is None:
		pytest.skip("jq is not available")
	built = Layout(tmp_path)
	built.build()
	return built


def _summary(result: subprocess.CompletedProcess[str]) -> tuple[str, dict[str, str]]:
	lines = [line for line in result.stdout.splitlines() if line.startswith("REVIEW_HEAD_CHECKOUT")]
	assert len(lines) == 1, (result.stdout, result.stderr)
	assert not any("REVIEW_HEAD_CHECKOUT " in line for line in result.stderr.splitlines()), result.stderr
	match = SUMMARY_RE.match(lines[0])
	assert match, lines[0]
	return lines[0], match.groupdict()


def _assert_no_temp_files(layout: Layout) -> None:
	assert list(layout.runner_temp.glob("review-head-checkout-fetch.*")) == []


def test_first_attempt_success_reports_done(layout: Layout) -> None:
	result = layout.run()
	assert result.returncode == 0, result.stderr
	_, fields = _summary(result)
	assert fields["stage"] == "done"
	assert fields["outcome"] == "ok"
	assert fields["fetch_attempts"] == "1"
	assert fields["git_exit_class"] == "none"
	assert fields["head_match"] == "true"
	assert fields["exit_code"] == "0"
	assert fields["fetch_ms"].isdigit() and fields["switch_ms"].isdigit()
	assert "TARGET_BRANCH=review/head" in layout.github_env.read_text()
	assert "CAN_PUSH=true" in layout.github_env.read_text()
	assert not layout.sleep_log.exists()
	_assert_no_temp_files(layout)


def test_sourced_like_the_workflow_step_reports_exactly_once(layout: Layout) -> None:
	result = layout.run(sourced=True)
	assert result.returncode == 0, result.stderr
	_, fields = _summary(result)
	assert (fields["stage"], fields["outcome"], fields["exit_code"]) == ("done", "ok", "0")
	_assert_no_temp_files(layout)


def test_four_failed_fetches_report_transport_5xx_and_keep_retry_policy(layout: Layout) -> None:
	marker = f"MARKER{uuid.uuid4().hex}"
	layout.fetch_stderr.write_text(
		f"remote: Internal Server Error {marker}\n"
		f"fatal: unable to access 'https://github.com/o/r/': The requested URL returned error: 500\n"
	)
	result = layout.run(FAKE_GIT_FETCH_FAILURES="99")
	assert result.returncode == 1
	line, fields = _summary(result)
	assert fields["stage"] == "fetch"
	assert fields["outcome"] == "failed"
	assert fields["fetch_attempts"] == "4"
	assert fields["git_exit_class"] == "transport_5xx"
	assert fields["switch_ms"] == "na"
	assert fields["fetch_ms"].isdigit()
	assert fields["exit_code"] == "1"
	# Git stderr stays visible in the step log but never enters the summary.
	assert result.stderr.count(marker) == 4
	assert marker not in line and "Internal Server Error" not in line and "github.com" not in line
	assert marker not in result.stdout
	# Retry count and backoff are unchanged: 4 attempts, 2/4/8 s between them.
	assert layout.sleep_log.read_text().split() == ["2", "4", "8"]
	assert "failed after 4 attempts" in result.stdout + result.stderr
	_assert_no_temp_files(layout)


@pytest.mark.parametrize(
	("stderr_text", "expected"),
	[
		("fatal: unable to access 'https://github.com/o/r/': The requested URL returned error: 403", "auth"),
		("fatal: couldn't find remote ref refs/heads/review/head", "not_found"),
		("fatal: unable to access 'https://github.com/o/r/': Could not resolve host: github.com", "network"),
		("fatal: something unexpected happened", "other"),
	],
)
def test_fetch_failure_classification(layout: Layout, stderr_text: str, expected: str) -> None:
	marker = f"MARKER{uuid.uuid4().hex}"
	layout.fetch_stderr.write_text(f"{stderr_text}\n{marker}\n")
	result = layout.run(FAKE_GIT_FETCH_FAILURES="99")
	assert result.returncode == 1
	line, fields = _summary(result)
	assert (fields["stage"], fields["outcome"], fields["git_exit_class"]) == ("fetch", "failed", expected)
	assert marker in result.stderr
	assert marker not in line and "fatal" not in line
	_assert_no_temp_files(layout)


def test_retry_success_keeps_last_failed_class(layout: Layout) -> None:
	layout.fetch_stderr.write_text("fatal: unable to access 'x': The requested URL returned error: 502\n")
	result = layout.run(FAKE_GIT_FETCH_FAILURES="1")
	assert result.returncode == 0, result.stderr
	_, fields = _summary(result)
	assert (fields["stage"], fields["outcome"]) == ("done", "ok")
	assert fields["fetch_attempts"] == "2"
	assert fields["git_exit_class"] == "transport_5xx"
	assert layout.sleep_log.read_text().split() == ["2"]
	_assert_no_temp_files(layout)


def test_head_moved_after_switch_reports_skipped_stale(layout: Layout) -> None:
	(layout.seed / "newer.txt").write_text("new head\n")
	layout.git("add", "newer.txt")
	layout.git("commit", "-qm", "advanced head")
	result = layout.run()
	assert result.returncode == 0, result.stderr
	_, fields = _summary(result)
	assert fields["stage"] == "head_moved_guard"
	assert fields["outcome"] == "skipped_stale"
	assert fields["head_match"] == "false"
	assert fields["exit_code"] == "0"
	assert fields["fetch_ms"].isdigit() and fields["switch_ms"].isdigit()
	assert "AUTOFIX_STALE_BASE_SKIP=true" in layout.github_env.read_text()
	assert "TARGET_BRANCH=" not in layout.github_env.read_text()
	_assert_no_temp_files(layout)


def test_head_match_guard_skip_reports_before_fetch(layout: Layout) -> None:
	layout.payload.write_text(json.dumps({"head": {"sha": "f" * 40}}))
	result = layout.run()
	assert result.returncode == 0, result.stderr
	_, fields = _summary(result)
	assert fields["stage"] == "head_match_guard"
	assert fields["outcome"] == "skipped_stale"
	assert fields["head_match"] == "false"
	assert fields["fetch_ms"] == "na" and fields["switch_ms"] == "na"
	assert fields["fetch_attempts"] == "0"
	assert fields["git_exit_class"] == "none"
	assert "AUTOFIX_STALE_BASE_SKIP=true" in layout.github_env.read_text()


def test_foreign_head_repo_reports_skipped_no_push(layout: Layout) -> None:
	result = layout.run(REVIEW_HEAD_CHECKOUT_REPOSITORY="other/repo")
	assert result.returncode == 0, result.stderr
	_, fields = _summary(result)
	assert (fields["stage"], fields["outcome"], fields["exit_code"]) == ("head_repo_foreign", "skipped_no_push", "0")
	assert fields["fetch_attempts"] == "0"
	assert "CAN_PUSH=false" in layout.github_env.read_text()


def test_missing_workspace_reports_failed_guard(layout: Layout) -> None:
	result = layout.run(WORKSPACE_PATH=str(layout.root / "absent"))
	assert result.returncode == 1
	_, fields = _summary(result)
	assert (fields["stage"], fields["outcome"], fields["exit_code"]) == ("workspace_guard", "failed", "1")


def test_errexit_abort_in_branch_switch_is_recorded(layout: Layout) -> None:
	# The source clone is on review/head, so the switch uses `git reset --hard`.
	result = layout.run(FAKE_GIT_FAIL_SUBCMD="reset")
	assert result.returncode != 0
	_, fields = _summary(result)
	assert fields["stage"] == "branch_switch"
	assert fields["outcome"] == "failed"
	assert fields["exit_code"] == str(result.returncode)
	assert fields["switch_ms"].isdigit()
	assert fields["fetch_attempts"] == "1"
	assert "TARGET_BRANCH=" not in layout.github_env.read_text()
	_assert_no_temp_files(layout)


# Issue #9405: on ubuntu-26.04 runners `date +%s%3N` sometimes printed a
# reading one digit short, so the fetch start and the exit-trap clock came
# from different fallbacks and fetch_ms went negative -> `na`. The clock
# must read bash's EPOCHREALTIME first. `date` is a shell function (not a
# PATH shim) because the pre-push gate mounts temp dirs noexec.
FAKE_SHORT_DATE = """date() {
  case "${1:-}" in
    +%s%3N) printf '170000000000\\n'; return 0 ;;
    +%s) printf '1700000000\\n'; return 0 ;;
  esac
  return 1
}
"""


# A `date` that goes backwards on every call, like `date +%s%3N` on the
# ubuntu-26.04 runners (Rust uutils coreutils, #9240 / #9375).
BACKWARDS_DATE_FUNCTION = """date() {
  local fake_date_now=1800000000000
  if [ -f "${FAKE_DATE_COUNTER}" ]; then fake_date_now="$(cat "${FAKE_DATE_COUNTER}")"; fi
  echo "$((fake_date_now - 100000))" > "${FAKE_DATE_COUNTER}"
  printf '%s\\n' "${fake_date_now}"
}
"""


def _now_ms_function() -> str:
	src = SCRIPT_PATH.read_text(encoding="utf-8")
	match = re.search(r"^review_head_checkout_now_ms\(\)\n\{\n.*?^\}\n", src, re.M | re.S)
	assert match, "review_head_checkout_now_ms not found"
	return match.group(0)


def _run_now_ms(prelude: str) -> str:
	script = FAKE_SHORT_DATE + _now_ms_function() + prelude + "review_head_checkout_now_ms\n"
	result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
	return result.stdout.strip()


def test_now_ms_prefers_epochrealtime_over_short_date_reading() -> None:
	value = _run_now_ms("")
	assert re.fullmatch(r"[0-9]{13,}", value), value
	assert abs(int(value) - time.time() * 1000) < 5000, value
	# Without EPOCHREALTIME a short `date +%s%3N` reading is rejected and the
	# whole-seconds fallback is used.
	assert _run_now_ms("unset EPOCHREALTIME\n") == "1700000000000"


def test_elapsed_fields_ignore_a_date_clock_that_goes_backwards(layout: Layout) -> None:
	# #9375: the timers read bash's EPOCHREALTIME first, so a `date` clock that
	# goes backwards can no longer make fetch_ms / switch_ms negative (reported
	# as na). `date` stays only as the fallback for bash < 5.
	probe = subprocess.run(["bash", "-c", 'printf "%s" "${EPOCHREALTIME:-}"'], capture_output=True, text=True)
	if not re.fullmatch(r"[0-9]+[.,][0-9]{6}", probe.stdout):
		pytest.skip("bash has no EPOCHREALTIME (bash < 5)")
	date_counter = layout.root / "fake_date_counter"
	layout.github_env.write_text("")
	cmd = [
		"bash", "-c",
		FAKE_FUNCTIONS + BACKWARDS_DATE_FUNCTION
		+ review_autofix_step_script_body("review_autofix_step_checkout_pr_head_branch.sh"),
	]
	result = subprocess.run(
		cmd,
		cwd=layout.split,
		env=layout.env(FAKE_DATE_COUNTER=str(date_counter)),
		capture_output=True,
		text=True,
	)
	assert result.returncode == 0, result.stderr
	_, fields = _summary(result)
	assert (fields["stage"], fields["outcome"]) == ("done", "ok")
	assert fields["fetch_ms"].isdigit(), fields
	assert fields["switch_ms"].isdigit(), fields
	assert fields["duration_ms"].isdigit(), fields
	# The backwards clock was never consulted.
	assert not date_counter.exists()
	_assert_no_temp_files(layout)


def test_script_contract_is_additive() -> None:
	text = SCRIPT_PATH.read_text()
	assert len(re.findall(r"^\s*trap ", text, re.MULTILINE)) == 1
	assert "trap 'review_head_checkout_on_exit \"$?\" || true' EXIT" in text
	assert text.index("trap 'review_head_checkout_on_exit") < text.index('HEAD_REF="$(jq')
	assert "fetch_max_attempts=4" in text and "fetch_backoff=2" in text
	assert "date +%s%3N" in text
	handler = text[text.index("review_head_checkout_on_exit()"):text.index("REVIEW_HEAD_CHECKOUT_START_MS=")]
	assert "exit " not in handler
	assert "REVIEW_CHECKOUT_SHA=" not in text


# Issue #12509: run 52488362256 failed at "Checkout PR head branch" because the
# PR closed after "Collect PR metadata"; the head ref fetch then reported
# not_found. One bounded `gh pr view` now turns CLOSED/MERGED into a clean skip.
NOT_FOUND_STDERR = "fatal: couldn't find remote ref refs/heads/review/head\n"


def _gh_calls(layout: Layout) -> list[str]:
	if not layout.gh_log.exists():
		return []
	return layout.gh_log.read_text().splitlines()


@pytest.mark.parametrize("state", ["CLOSED", "MERGED"])
def test_not_found_on_closed_or_merged_pr_reports_skipped_closed(layout: Layout, state: str) -> None:
	layout.fetch_stderr.write_text(NOT_FOUND_STDERR)
	result = layout.run(FAKE_GIT_FETCH_FAILURES="99", GH_TOKEN="test-token", FAKE_GH_STATE=state)
	assert result.returncode == 0, result.stderr
	line, fields = _summary(result)
	assert fields["stage"] == "pr_closed"
	assert fields["outcome"] == "skipped_closed"
	assert fields["git_exit_class"] == "not_found"
	assert fields["fetch_attempts"] == "1"
	assert fields["exit_code"] == "0"
	assert fields["switch_ms"] == "na"
	assert "test-token" not in result.stdout + result.stderr
	github_env = layout.github_env.read_text()
	assert "PR_CLOSED=true" in github_env
	assert "CAN_PUSH" not in github_env and "TARGET_BRANCH=" not in github_env
	assert _gh_calls(layout) == ["pr view 42 --repo o/r --json state --jq .state token=set"]
	timeout_calls = layout.timeout_log.read_text().splitlines()
	assert len(timeout_calls) == 1 and timeout_calls[0].startswith("30 gh pr view 42")
	assert not layout.sleep_log.exists()
	# git (fetch, rev-parse, ...) never saw the PAT.
	assert layout.git_token_log.read_text().splitlines()
	assert set(layout.git_token_log.read_text().splitlines()) == {"token="}
	_assert_no_temp_files(layout)


def test_not_found_on_closed_pr_reports_once_when_sourced(layout: Layout) -> None:
	layout.fetch_stderr.write_text(NOT_FOUND_STDERR)
	result = layout.run(sourced=True, FAKE_GIT_FETCH_FAILURES="99", GH_TOKEN="test-token", FAKE_GH_STATE="CLOSED")
	assert result.returncode == 0, result.stderr
	_, fields = _summary(result)
	assert (fields["stage"], fields["outcome"], fields["exit_code"]) == ("pr_closed", "skipped_closed", "0")
	assert "PR_CLOSED=true" in layout.github_env.read_text()


@pytest.mark.parametrize(
	"gh_overrides",
	[
		{"FAKE_GH_STATE": "OPEN"},
		{"FAKE_GH_RC": "1"},
		{"FAKE_GH_STATE": ""},
		{"FAKE_GH_STATE": "PR_CLOSED=true"},
	],
)
def test_not_found_on_open_pr_or_gh_failure_keeps_retry_and_fails(layout: Layout, gh_overrides: dict[str, str]) -> None:
	layout.fetch_stderr.write_text(NOT_FOUND_STDERR)
	result = layout.run(FAKE_GIT_FETCH_FAILURES="99", GH_TOKEN="test-token", **gh_overrides)
	assert result.returncode == 1
	_, fields = _summary(result)
	assert (fields["stage"], fields["outcome"], fields["exit_code"]) == ("fetch", "failed", "1")
	assert fields["fetch_attempts"] == "4"
	assert fields["git_exit_class"] == "not_found"
	assert layout.sleep_log.read_text().split() == ["2", "4", "8"]
	assert "PR_CLOSED" not in layout.github_env.read_text()
	# At most one state check per step run, even across 4 not_found attempts.
	assert len(_gh_calls(layout)) == 1
	_assert_no_temp_files(layout)


@pytest.mark.parametrize(
	"stderr_text",
	[
		"fatal: unable to access 'x': The requested URL returned error: 500",
		"fatal: unable to access 'x': The requested URL returned error: 403",
		"fatal: unable to access 'x': Could not resolve host: github.com",
		"fatal: something unexpected happened",
	],
)
def test_non_not_found_class_never_calls_gh(layout: Layout, stderr_text: str) -> None:
	layout.fetch_stderr.write_text(stderr_text + "\n")
	result = layout.run(FAKE_GIT_FETCH_FAILURES="99", GH_TOKEN="test-token", FAKE_GH_STATE="CLOSED")
	assert result.returncode == 1
	_, fields = _summary(result)
	assert fields["git_exit_class"] != "not_found"
	assert fields["fetch_attempts"] == "4"
	assert _gh_calls(layout) == []
	assert "PR_CLOSED" not in layout.github_env.read_text()


@pytest.mark.parametrize(
	"overrides",
	[
		{"PR_NUMBER": "abc", "GH_TOKEN": "test-token"},
		{"PR_NUMBER": "42; echo pwned", "GH_TOKEN": "test-token"},
		{"GH_TOKEN": ""},
	],
)
def test_non_numeric_pr_number_or_missing_token_never_calls_gh(layout: Layout, overrides: dict[str, str]) -> None:
	layout.fetch_stderr.write_text(NOT_FOUND_STDERR)
	result = layout.run(FAKE_GIT_FETCH_FAILURES="99", FAKE_GH_STATE="CLOSED", **overrides)
	assert result.returncode == 1
	_, fields = _summary(result)
	assert (fields["stage"], fields["outcome"], fields["git_exit_class"]) == ("fetch", "failed", "not_found")
	assert fields["fetch_attempts"] == "4"
	assert _gh_calls(layout) == []
	assert not layout.timeout_log.exists()
	assert "PR_CLOSED" not in layout.github_env.read_text()
