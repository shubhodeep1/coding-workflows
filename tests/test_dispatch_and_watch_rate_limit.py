#!/usr/bin/env python3
"""The dispatch watcher waits out GitHub rate limits on `gh workflow run` (#10197).

Release gate run 45927857867 failed its orphan-workflows-test job because one
`gh workflow run update_workflows.yml` hit the PAT's primary REST rate limit
(HTTP 403 at 03:14:38). scripts/dispatch_and_watch_workflow_run.sh retried 5
times in 32 seconds and gave up; the limit reset at 03:23:03. A rate-limited
dispatch now waits (60 s on a secondary limit, until the core reset on a
primary one), bounded by DISPATCH_RATE_LIMIT_MAX_WAIT_SECS (default 1500, 0 =
off), without using up one of the dispatch attempts. Each wait logs one
`DISPATCH_RATE_LIMIT_WAIT` line; a wait past the cap logs
`outcome=cap_reached` and the existing `failed after N attempts` error line.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
HELPERS = ("dispatch_and_watch_workflow_run.sh", "comprehensive_test_and_release_gh_api.sh")
WATCHER = REPO_ROOT / "scripts" / "dispatch_and_watch_workflow_run.sh"
GH_HELPERS = REPO_ROOT / "scripts" / "gh_helpers.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test-and-mark-stable.yml"
# Issue #10205: the lowest DISPATCH_RATE_LIMIT_MAX_WAIT_SECS a release-gate
# dispatch step may set. A primary limit resets once an hour, so a refusal can
# come up to 3600 s before the reset; 1500 s is the script default and covers
# 42% of that window. The 2026-11-27 refusal (run 45927857867) needed 505 s and
# failed under the 410 s cap #10201 had set to fit the step limit. To fit a step
# limit, raise its timeout-minutes; never lower the cap below this floor.
GATE_RATE_LIMIT_CAP_FLOOR_SECS = 1500
UPDATE_WORKFLOWS_STEP = "Dispatch & watch — update_workflows (allow_workflow_edits=false)"
# A dispatch step without its own timeout-minutes shares its job limit with the
# job's other steps; the workflow budgets 360 s for them (orchestrate-decompose-test:
# 3000s watch + 1500s cap + 360s = 4860s, plus 1200s for one gh_api_retry reset
# wait (#10225) = 6060s = 101m). The floor test counts that reserve.
GATE_JOB_OTHER_STEPS_RESERVE_SECS = 360

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required by the watcher")

PRIMARY_ERR = "HTTP 403: API rate limit exceeded for user ID 11442166. (https://api.github.com/repos/owner/repo/actions/workflows/update_workflows.yml/dispatches)"
SECONDARY_ERR = "HTTP 403: You have exceeded a secondary rate limit. Please wait a few minutes before you try again."
SERVER_ERR = "HTTP 500: Internal Server Error (https://api.github.com/repos/owner/repo/actions/workflows/update_workflows.yml/dispatches)"
FAILED_LINE = "::error::gh workflow run update_workflows.yml failed after 5 attempts"
WAIT_RE = re.compile(
	r"^DISPATCH_RATE_LIMIT_WAIT workflow=update_workflows\.yml kind=(primary|secondary) "
	r"wait_s=([0-9]+) waited_total_s=([0-9]+) max_s=([0-9]+)(?: elapsed_s=([0-9]+)(?= outcome=cap_reached))?"
	r"( outcome=cap_reached)?$"
)

GH_STUB = r"""#!/usr/bin/env bash
echo "$*" >> "${STUB_GH_LOG}"
if [ "${1:-}" = "workflow" ]; then
	n="$(cat "${STUB_DISPATCH_COUNT}" 2>/dev/null || echo 0)"
	n=$((n + 1))
	echo "${n}" > "${STUB_DISPATCH_COUNT}"
	if [ "${n}" -le "${STUB_DISPATCH_FAILS:-0}" ]; then
		printf '%s\n' "${STUB_DISPATCH_ERR}" >&2
		exit 1
	fi
	[ -z "${STUB_DISPATCH_STDOUT:-}" ] || printf '%s\n' "${STUB_DISPATCH_STDOUT}"
	exit 0
fi
shift
jq_expr=""
path=""
while [ "$#" -gt 0 ]; do
	case "$1" in
		--jq) jq_expr="$2"; shift 2 ;;
		-X) shift 2 ;;
		*) path="$1"; shift ;;
	esac
done
case "${path}" in
	rate_limit)
		[ "${STUB_RATE_LIMIT_FAIL:-0}" = "1" ] && exit 1
		reset=$(( $(date +%s) + ${STUB_RESET_OFFSET:-505} ))
		body="{\"resources\":{\"core\":{\"limit\":5000,\"remaining\":${STUB_REMAINING:-0},\"reset\":${reset}}}}" ;;
	*"/runs?event=workflow_dispatch&per_page=1")
		if [ "${STUB_PRE_LOOKUP_RATE_LIMIT:-0}" = "1" ]; then
			echo "HTTP 403: API rate limit exceeded for user ID 11442166." >&2
			exit 1
		fi
		body='{"workflow_runs":[]}' ;;
	# created_at follows the (possibly stubbed) clock: the watcher's
	# created_at floor (issue #11765) rejects a run listed from before the dispatch.
	*"/runs?event=workflow_dispatch&"*) body='{"workflow_runs":[{"id":4242,"created_at":"'"$(date -u -d "@$(date +%s)" +%Y-%m-%dT%H:%M:%SZ)"'"}]}' ;;
	*"/actions/runs/5151") body='{"status":"completed","conclusion":"success"}' ;;
	*"/actions/runs/4242") [ "${STUB_LISTED_RUN_FAILED:-0}" = "1" ] && body='{"status":"completed","conclusion":"failure"}' || body='{"status":"completed","conclusion":"success"}' ;;
	*) exit 1 ;;
esac
if [ -n "${jq_expr}" ]; then
	printf '%s' "${body}" | jq -r "${jq_expr}"
else
	printf '%s\n' "${body}"
fi
"""

SLEEP_STUB = """#!/usr/bin/env bash
echo "$1" >> "${STUB_SLEEP_LOG}"
if [ -n "${STUB_CLOCK_OFFSET:-}" ]; then
	off="$(cat "${STUB_CLOCK_OFFSET}" 2>/dev/null || echo 0)"
	echo "$(( off + $1 ))" > "${STUB_CLOCK_OFFSET}"
fi
"""

# Fake clock: `date +%s` returns the real start time plus every stubbed sleep,
# so time spent in stubbed backoffs shows up as elapsed time.
DATE_STUB = """#!/usr/bin/env bash
if [ "$#" -eq 1 ] && [ "$1" = "+%s" ]; then
	off="$(cat "${STUB_CLOCK_OFFSET}" 2>/dev/null || echo 0)"
	echo "$(( STUB_CLOCK_BASE + off ))"
	exit 0
fi
exec "${STUB_REAL_DATE}" "$@"
"""


def _run(
	*,
	dispatch_err: str = PRIMARY_ERR,
	dispatch_fails: int = 0,
	reset_offset: int = 505,
	remaining: int = 0,
	rate_limit_fail: bool = False,
	cap: str | None = None,
	pre_lookup_rate_limit: bool = False,
	fake_clock: bool = False,
	dispatch_stdout: str = "",
	listed_run_failed: bool = False,
) -> tuple[int, str, list[str], list[int], int]:
	bash = shutil.which("bash")
	assert bash is not None
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp = Path(tmp_name)
		(tmp / "scripts").mkdir()
		for helper in HELPERS:
			shutil.copyfile(REPO_ROOT / "scripts" / helper, tmp / "scripts" / helper)
		bindir = tmp / "bin"
		bindir.mkdir()
		stubs = [("gh", GH_STUB), ("sleep", SLEEP_STUB)]
		if fake_clock:
			stubs.append(("date", DATE_STUB))
		for name, body in stubs:
			stub = bindir / name
			stub.write_text(body, encoding="utf-8")
			stub.chmod(0o755)
		gh_log = tmp / "gh.log"
		gh_log.write_text("", encoding="utf-8")
		sleep_log = tmp / "sleep.log"
		sleep_log.write_text("", encoding="utf-8")
		count = tmp / "dispatch_count"
		output = tmp / "github_output"
		output.write_text("", encoding="utf-8")
		env = {
			"PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}",
			"HOME": str(tmp),
			"GITHUB_OUTPUT": str(output),
			"STUB_GH_LOG": str(gh_log),
			"STUB_SLEEP_LOG": str(sleep_log),
			"STUB_DISPATCH_COUNT": str(count),
			"STUB_DISPATCH_FAILS": str(dispatch_fails),
			"STUB_DISPATCH_ERR": dispatch_err,
			"STUB_RESET_OFFSET": str(reset_offset),
			"STUB_REMAINING": str(remaining),
			"STUB_RATE_LIMIT_FAIL": "1" if rate_limit_fail else "0",
		}
		if dispatch_stdout:
			env["STUB_DISPATCH_STDOUT"] = dispatch_stdout
		if listed_run_failed:
			env["STUB_LISTED_RUN_FAILED"] = "1"
		if cap is not None:
			env["DISPATCH_RATE_LIMIT_MAX_WAIT_SECS"] = cap
		if pre_lookup_rate_limit:
			env["STUB_PRE_LOOKUP_RATE_LIMIT"] = "1"
		if fake_clock:
			real_date = shutil.which("date")
			assert real_date is not None
			clock = tmp / "clock_offset"
			clock.write_text("0", encoding="utf-8")
			env["STUB_CLOCK_OFFSET"] = str(clock)
			env["STUB_CLOCK_BASE"] = str(int(time.time()))
			env["STUB_REAL_DATE"] = real_date
		proc = subprocess.run(
			[
				bash,
				"scripts/dispatch_and_watch_workflow_run.sh",
				"--repo", "owner/repo",
				"--workflow", "update_workflows.yml",
				"--display-name", "update_workflows",
				"--registration-timeout-secs", "600",
				"--registration-poll-interval-secs", "5",
				"--completion-timeout-secs", "600",
				"--completion-poll-interval-secs", "15",
				"--dispatch-max-attempts", "5",
				"--dispatch-backoff-base-secs", "2",
			],
			cwd=tmp,
			env=env,
			capture_output=True,
			text=True,
			check=False,
			timeout=120,
		)
		calls = [line for line in gh_log.read_text(encoding="utf-8").splitlines() if line]
		sleeps = [int(line) for line in sleep_log.read_text(encoding="utf-8").splitlines() if line.strip()]
		dispatches = int(count.read_text(encoding="utf-8").strip()) if count.exists() else 0
	return proc.returncode, proc.stdout + proc.stderr, calls, sleeps, dispatches


def _waits(out: str) -> list[re.Match[str]]:
	return [m for m in (WAIT_RE.match(line) for line in out.splitlines()) if m]


def _rate_limit_reads(calls: list[str]) -> list[str]:
	return [c for c in calls if c.startswith("api rate_limit")]


def test_primary_rate_limit_replay_waits_for_reset_then_dispatches() -> None:
	# The 03:14:38 403 with the reset at 03:23:03 (505 s later).
	rc, out, calls, sleeps, dispatches = _run(dispatch_fails=1, reset_offset=505)
	assert rc == 0, out
	waits = _waits(out)
	assert len(waits) == 1, out
	kind, wait_s, total, max_s, _elapsed, cap_reached = waits[0].groups()
	assert kind == "primary" and cap_reached is None, out
	assert 509 <= int(wait_s) <= 511, out
	assert int(total) == int(wait_s) and max_s == "1500", out
	assert sleeps == [int(wait_s)], sleeps
	assert dispatches == 2, out
	assert len(_rate_limit_reads(calls)) == 1, calls
	assert "(attempt 1/5)" not in out, out
	# gh's own error text is still printed.
	assert PRIMARY_ERR in out, out


def test_two_primary_failures_then_success_keep_the_attempt_counter() -> None:
	rc, out, calls, sleeps, dispatches = _run(dispatch_fails=2, reset_offset=300)
	assert rc == 0, out
	waits = _waits(out)
	assert [w.group(1) for w in waits] == ["primary", "primary"], out
	assert all(304 <= int(w.group(2)) <= 306 for w in waits), out
	assert int(waits[1].group(3)) == int(waits[0].group(2)) + int(waits[1].group(2)), out
	assert sleeps == [int(w.group(2)) for w in waits], sleeps
	assert dispatches == 3, out
	assert len(_rate_limit_reads(calls)) == 2, calls
	assert "::warning::gh workflow run" not in out, out


def test_secondary_rate_limit_waits_sixty_seconds_without_a_rate_limit_read() -> None:
	rc, out, calls, sleeps, dispatches = _run(dispatch_err=SECONDARY_ERR, dispatch_fails=1)
	assert rc == 0, out
	waits = _waits(out)
	assert [(w.group(1), w.group(2), w.group(3)) for w in waits] == [("secondary", "60", "60")], out
	assert sleeps == [60], sleeps
	assert dispatches == 2, out
	assert not _rate_limit_reads(calls), calls


def test_reset_beyond_cap_fails_at_once_with_the_existing_error_line() -> None:
	rc, out, calls, sleeps, dispatches = _run(dispatch_fails=99, reset_offset=900, cap="300")
	assert rc == 1, out
	waits = _waits(out)
	assert len(waits) == 1, out
	kind, wait_s, total, max_s, _elapsed, cap_reached = waits[0].groups()
	assert kind == "primary" and cap_reached == " outcome=cap_reached", out
	assert int(wait_s) >= 904 and total == "0" and max_s == "300", out
	assert FAILED_LINE in out.splitlines(), out
	assert sleeps == [], sleeps
	assert dispatches == 1, out


def test_wait_that_outlasts_the_remaining_cap_reports_cap_reached() -> None:
	rc, out, _, sleeps, dispatches = _run(dispatch_err=SECONDARY_ERR, dispatch_fails=99, cap="150")
	assert rc == 1, out
	waits = _waits(out)
	assert [(w.group(3), w.group(6)) for w in waits] == [("60", None), ("120", None), ("120", " outcome=cap_reached")], out
	assert sleeps == [60, 60], sleeps
	assert dispatches == 3, out
	assert FAILED_LINE in out.splitlines(), out


def test_pre_lookup_backoff_counts_against_the_cap() -> None:
	# The PAT's core bucket is empty, so the pre-dispatch run-id lookup backs
	# off 30+60+120 s before the dispatch is rate-limited too. That time counts
	# against the cap, so a 300 s wait under a 410 s cap is refused at once and
	# the step stays inside its timeout-minutes.
	rc, out, _, sleeps, dispatches = _run(
		dispatch_fails=99, reset_offset=295, cap="410", pre_lookup_rate_limit=True, fake_clock=True
	)
	assert rc == 1, out
	assert sleeps == [30, 60, 120], sleeps
	waits = _waits(out)
	assert len(waits) == 1, out
	kind, wait_s, total, max_s, elapsed, cap_reached = waits[0].groups()
	assert (kind, total, max_s, cap_reached) == ("primary", "0", "410", " outcome=cap_reached"), out
	assert 299 <= int(wait_s) <= 301 and int(elapsed) == 210, out
	assert FAILED_LINE in out.splitlines(), out
	assert dispatches == 1, out


def test_pre_lookup_failure_then_wait_restarts_the_fallback_window() -> None:
	# The fake clock's base is taken inside _run, so it is at least this value.
	clock_floor = int(time.time())
	rc, out, calls, sleeps, dispatches = _run(
		dispatch_fails=1, reset_offset=295, pre_lookup_rate_limit=True, fake_clock=True
	)
	assert rc == 0, out
	assert sleeps[:3] == [30, 60, 120], sleeps
	waits = _waits(out)
	assert len(waits) == 1 and waits[0].group(6) is None, out
	assert dispatches == 2, out
	fallback = [c for c in calls if "&created=>" in c]
	assert fallback, calls
	created = re.search(r"created=>([0-9TZ:-]+)", fallback[0])
	assert created is not None, fallback
	window_start = int(
		subprocess.run(
			["date", "-u", "-d", created.group(1), "+%s"], capture_output=True, text=True, check=True
		).stdout.strip()
	)
	# The window starts after the 210 s lookup backoff and the rate-limit wait,
	# not before the lookup.
	# Compared on the fake clock only, so a slow runner cannot fail it.
	assert window_start >= clock_floor + 210 + int(waits[0].group(2)) - 1, (window_start, out)


def test_non_rate_limit_failure_keeps_todays_backoff() -> None:
	rc, out, calls, sleeps, dispatches = _run(dispatch_err=SERVER_ERR, dispatch_fails=99)
	assert rc == 1, out
	assert sleeps == [2, 4, 8, 16], sleeps
	assert dispatches == 5, out
	for attempt, backoff in ((1, 2), (2, 4), (3, 8), (4, 16)):
		assert (
			f"::warning::gh workflow run update_workflows.yml failed (attempt {attempt}/5), retrying in {backoff}s..."
			in out
		), out
	assert FAILED_LINE in out.splitlines(), out
	assert not _waits(out), out
	assert not _rate_limit_reads(calls), calls


def test_cap_zero_keeps_todays_behaviour_on_a_rate_limit() -> None:
	rc, out, calls, sleeps, dispatches = _run(dispatch_fails=99, cap="0")
	assert rc == 1, out
	assert sleeps == [2, 4, 8, 16], sleeps
	assert dispatches == 5, out
	assert FAILED_LINE in out.splitlines(), out
	assert "DISPATCH_RATE_LIMIT_WAIT" not in out, out
	assert not _rate_limit_reads(calls), calls


def test_invalid_cap_warns_and_uses_the_default() -> None:
	rc, out, _, _, _ = _run(dispatch_fails=1, cap="abc")
	assert rc == 0, out
	assert "::warning::DISPATCH_RATE_LIMIT_MAX_WAIT_SECS must be an integer (0-99999); using 1500" in out, out
	waits = _waits(out)
	assert len(waits) == 1 and waits[0].group(4) == "1500", out
	assert waits[0].group(5) is None, out


def test_failed_rate_limit_read_waits_one_minute() -> None:
	rc, out, calls, sleeps, _ = _run(dispatch_fails=1, rate_limit_fail=True)
	assert rc == 0, out
	waits = _waits(out)
	assert [(w.group(1), w.group(2)) for w in waits] == [("primary", "60")], out
	assert sleeps == [60], sleeps
	assert len(_rate_limit_reads(calls)) == 1, calls


def test_core_quota_left_is_treated_as_secondary() -> None:
	rc, out, calls, sleeps, _ = _run(dispatch_err="HTTP 429: Too Many Requests", dispatch_fails=1, remaining=42)
	assert rc == 0, out
	waits = _waits(out)
	assert [(w.group(1), w.group(2)) for w in waits] == [("secondary", "60")], out
	assert sleeps == [60], sleeps
	assert len(_rate_limit_reads(calls)) == 1, calls


def test_local_regex_matches_gh_helpers_is_gh_rate_limit() -> None:
	helpers = GH_HELPERS.read_text(encoding="utf-8")
	body = re.search(r"^_is_gh_rate_limit\(\)\n\{\n(.*?)\n\}", helpers, re.M | re.S)
	assert body is not None
	shared = re.search(r"grep -qiE '([^']+)'", body.group(1))
	assert shared is not None
	local = re.search(r"^DISPATCH_WATCH_RATE_LIMIT_RE='([^']+)'$", WATCHER.read_text(encoding="utf-8"), re.M)
	assert local is not None
	assert local.group(1) == shared.group(1)


def _workflow_steps(text: str) -> list[tuple[str, str]]:
	chunks = re.split(r"\n(?=      - name: )", text)[1:]
	steps = []
	for chunk in chunks:
		name = chunk.split("\n", 1)[0][len("      - name: "):].strip().strip("\"'")
		steps.append((name, chunk))
	return steps


def _workflow_jobs(text: str) -> list[tuple[str, str]]:
	"""Split the workflow's `jobs:` section into (job id, job text) pairs."""
	jobs_match = re.search(r"^jobs:\n", text, re.M)
	assert jobs_match is not None
	chunks = re.split(r"\n(?=  [A-Za-z0-9_-]+:\n)", "\n" + text[jobs_match.end():])
	jobs = []
	for chunk in chunks:
		if not chunk.startswith("  ") or chunk.startswith("   "):
			continue
		jobs.append((chunk.split(":", 1)[0].strip(), chunk))
	return jobs


def _gate_dispatch_steps(text: str) -> list[dict]:
	"""Every step that runs the dispatch watcher, with its cap and limits.

	`cap` is the explicit DISPATCH_RATE_LIMIT_MAX_WAIT_SECS env value or the
	script default 1500; `need` is cap + the longest watch deadline + the
	runner-wait cap (--max-runner-wait-secs, issue #11042; 0 when absent) + 4 s
	pre-sleep + 60 s margin; `step_minutes` is None when the step has no
	timeout-minutes of its own.
	"""
	# A workflow-level env cap would reach every step yet be scored as the default.
	workflow_prefix = text.split("\njobs:\n", 1)[0]
	assert not re.search(r"^\s*DISPATCH_RATE_LIMIT_MAX_WAIT_SECS\s*:", workflow_prefix, re.M), "set the cap on the step, not the workflow"
	steps = []
	for job_id, job_text in _workflow_jobs(text):
		job_header = job_text.split("\n    steps:\n", 1)[0]
		job_budget = re.search(r"^    timeout-minutes: ([0-9]+)$", job_header, re.M)
		for name, chunk in _workflow_steps(job_text):
			if "bash ./scripts/dispatch_and_watch_workflow_run.sh \\\n" not in chunk or "--workflow" not in chunk:
				continue
			header = chunk.split("        run: |", 1)[0]
			cap_match = re.search(r'^          DISPATCH_RATE_LIMIT_MAX_WAIT_SECS: "([0-9]+)"$', header, re.M)
			# Fail closed: a cap key set any other way (unquoted, an expression, or a
			# job-level env entry) must not be scored as the 1500 default.
			cap_key_re = r"^\s*DISPATCH_RATE_LIMIT_MAX_WAIT_SECS\s*:"
			assert cap_match is not None or not re.search(cap_key_re, header, re.M), (name, "cap must be a quoted integer")
			assert not re.search(cap_key_re, job_header, re.M), (job_id, "set the cap on the step, not the job")
			cap = int(cap_match.group(1)) if cap_match else 1500
			budget = re.search(r"^        timeout-minutes: ([0-9]+)$", header, re.M)
			deadlines = [
				int(v) for v in re.findall(r"--(?:completion|registration)-timeout-secs ([0-9]+)", chunk)
			]
			assert deadlines, name
			# Issue #11042: a runner-wait cap (--max-runner-wait-secs) extends the
			# completion deadline by up to that cap, so it counts in the budget.
			runner_caps = [int(v) for v in re.findall(r"--max-runner-wait-secs ([0-9]+)", chunk)]
			steps.append({
				"job": job_id,
				"job_minutes": int(job_budget.group(1)) if job_budget else None,
				"name": name,
				"chunk": chunk,
				"explicit_cap": cap_match.group(1) if cap_match else None,
				"cap": cap,
				"step_minutes": int(budget.group(1)) if budget else None,
				"runner_cap": max(runner_caps, default=0),
				"need": cap + max(deadlines) + max(runner_caps, default=0) + 64,
			})
	return steps


def test_gate_dispatch_steps_fit_rate_limit_cap_in_step_budget() -> None:
	"""cap + watch deadline + 4 s pre-sleep + 60 s margin fits each step budget.

	The cap clock starts before the pre-dispatch run-id lookup, so its
	rate-limit backoff and the `GET /rate_limit` reads are inside the cap; the
	60 s margin covers the backoff after the last wait (<= 30 s) and gh calls.
	A step without its own timeout-minutes is checked against its job limit.
	"""
	text = WORKFLOW.read_text(encoding="utf-8")
	checked = []
	orchestrate_cap = None
	for step in _gate_dispatch_steps(text):
		name = step["name"]
		if name == "Dispatch internal-orchestrate.yml with multi-issue project":
			orchestrate_cap = step["explicit_cap"]
		if step["step_minutes"] is None:
			assert step["job_minutes"] is not None, (step["job"], name)
			assert step["need"] <= step["job_minutes"] * 60, (name, step["need"], step["job_minutes"])
			continue
		assert step["need"] <= step["step_minutes"] * 60, (name, step["need"], step["step_minutes"])
		checked.append(name)
	assert "Dispatch & watch — update_workflows (allow_workflow_edits=false)" in checked, checked
	assert len(checked) >= 5, checked
	assert orchestrate_cap is not None, "the orchestrate dispatch step must set an explicit cap"


def test_gate_dispatch_steps_rate_limit_cap_meets_floor() -> None:
	"""Issue #10205: every gate dispatch can wait >= the floor for a reset.

	Each cap is at least GATE_RATE_LIMIT_CAP_FLOOR_SECS, each step's limit (or,
	without one, its job's limit) holds the cap plus its watch deadline, and the
	dispatch steps of one job fit that job's limit together (a step without its
	own limit also keeps GATE_JOB_OTHER_STEPS_RESERVE_SECS for the other steps).
	"""
	text = WORKFLOW.read_text(encoding="utf-8")
	steps = _gate_dispatch_steps(text)
	per_job: dict[str, int] = {}
	job_limits: dict[str, int] = {}
	for step in steps:
		name = step["name"]
		assert step["cap"] >= GATE_RATE_LIMIT_CAP_FLOOR_SECS, (name, step["cap"])
		assert step["job_minutes"] is not None, (step["job"], name)
		assert step["job_minutes"] <= 360, (step["job"], step["job_minutes"])
		job_limits[step["job"]] = step["job_minutes"]
		if step["step_minutes"] is not None:
			assert step["need"] <= step["step_minutes"] * 60, (name, step["need"], step["step_minutes"])
			spent = step["step_minutes"] * 60
		else:
			assert step["need"] <= step["job_minutes"] * 60, (name, step["need"], step["job_minutes"])
			# cap + watch deadline + the reserve for the job's other steps, which
			# also covers the step's own 64 s margin.
			spent = step["need"] - 64 + GATE_JOB_OTHER_STEPS_RESERVE_SECS
		per_job[step["job"]] = per_job.get(step["job"], 0) + spent
	for job, total in per_job.items():
		assert total <= job_limits[job] * 60, (job, total, job_limits[job])
	names = {step["name"] for step in steps}
	for expected in (
		"Dispatch & watch — validation-refresh",
		UPDATE_WORKFLOWS_STEP,
		"Dispatch & watch — internal-memory-maintenance",
		"Dispatch internal-orchestrate.yml with multi-issue project",
		"Dispatch internal-validate.yml standalone",
		"Dispatch & snapshot — workflow-log-analysis",
	):
		assert expected in names, (expected, sorted(names))


def test_update_workflows_step_cap_replays_2026_11_27_refusal() -> None:
	"""Release gate run 45927857867: refused 505 s before the core reset.

	With the update_workflows step's real cap the dispatch now waits once and
	dispatches instead of logging outcome=cap_reached.
	"""
	text = WORKFLOW.read_text(encoding="utf-8")
	chunks = [chunk for name, chunk in _workflow_steps(text) if name == UPDATE_WORKFLOWS_STEP]
	assert len(chunks) == 1, len(chunks)
	header = chunks[0].split("        run: |", 1)[0]
	cap_match = re.search(r'^          DISPATCH_RATE_LIMIT_MAX_WAIT_SECS: "([0-9]+)"$', header, re.M)
	assert cap_match is not None
	cap = cap_match.group(1)
	# _run watches with the same 600 s completion deadline.
	assert "--completion-timeout-secs 600 " in chunks[0], chunks[0]
	rc, out, _, sleeps, dispatches = _run(dispatch_fails=1, reset_offset=505, cap=cap)
	assert rc == 0, out
	assert "outcome=cap_reached" not in out, out
	waits = _waits(out)
	assert len(waits) == 1, out
	kind, wait_s, _total, max_s, _elapsed, cap_reached = waits[0].groups()
	assert kind == "primary" and cap_reached is None, out
	assert max_s == cap, out
	assert sleeps == [int(wait_s)], sleeps
	assert dispatches == 2, out


def _registration_lookups(calls: list[str]) -> list[str]:
	return [c for c in calls if "/runs?event=workflow_dispatch&per_page=10" in c]


@pytest.mark.parametrize("dispatch_fails", [0, 1])
def test_run_id_returned_by_gh_is_watched_instead_of_a_stale_listed_run(dispatch_fails: int) -> None:
	# Release run 51100997092, attempt 2: gh printed the new child's URL, but
	# the run list returned attempt 1's failed child, which failed the gate.
	url = "https://github.com/owner/repo/actions/runs/5151"
	rc, out, calls, _sleeps, _dispatches = _run(
		dispatch_fails=dispatch_fails, dispatch_err=SERVER_ERR, dispatch_stdout=url, listed_run_failed=True
	)
	assert rc == 0, out
	assert "Watching run #5151" in out, out
	assert url in out, out
	assert _registration_lookups(calls) == [], calls
	assert not any("/actions/runs/4242" in c for c in calls), calls


@pytest.mark.parametrize(
	"dispatch_stdout",
	[
		"",
		"Created workflow_dispatch event for update_workflows.yml at main",
		"https://github.com/other/repo/actions/runs/5151",
		"https://github.com/owner/repo/actions/runs/5151/job/7",
	],
)
def test_run_list_lookup_is_kept_when_gh_returns_no_run_url(dispatch_stdout: str) -> None:
	rc, out, calls, _sleeps, _dispatches = _run(dispatch_stdout=dispatch_stdout)
	assert rc == 0, out
	assert "Watching run #4242" in out, out
	assert len(_registration_lookups(calls)) == 1, calls
