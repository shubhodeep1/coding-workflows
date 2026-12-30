#!/usr/bin/env python3
"""Regression checks for the clarify negative test's wait deadline (#11059).

Release gate run 48490138596 failed in "Wait for clarify to flag for
clarification": a GH_PAT rate-limit reset wait used about 10 of the 25
minutes, and `ai:clarification` appeared 11 s before the fixed deadline, so
the 60 s persistence check could not finish. These tests run the shipped step
bodies against a virtual clock and a fake `gh_api_retry`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_test_and_mark_stable_clarify_negative_outputs import WORKFLOW, _step_script  # noqa: E402
from review_autofix_step_scripts import expanded_test_and_mark_stable_text  # noqa: E402


BASE = 1000
DEADLINE_OFFSET = 1500
CREDIT_MAX = 600
HARD_DEADLINE_OFFSET = DEADLINE_OFFSET + CREDIT_MAX + 60 + 15
TITLE = "[E2E Clarify Negative Test] under-specified task (run 1)"

# Fake gh_api_retry for the wait step. Comments reads return nothing. A label
# read first applies the first unconsumed STUB_SLOW entry whose offset has
# passed (advancing the clock by its seconds, a rate-limit reset wait), then
# returns the labels of the last STUB_LABELS entry whose offset has passed.
# Optional: STUB_STARTS records each label read's start offset, and a label
# read that ends inside STUB_FAIL_WINDOW ("from,to" offsets) fails.
STUB_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["STUB_GH_LOG"], "a", encoding="utf-8") as log:
	log.write(json.dumps(args) + "\n")
path = args[0] if args else ""
clock_path = os.environ["STUB_CLOCK"]
if "/comments" in path:
	sys.exit(0)
base = int(os.environ["STUB_BASE"])
now = int(open(clock_path).read())
consumed_path = os.environ["STUB_CONSUMED"]
consumed = set(json.load(open(consumed_path))) if os.path.exists(consumed_path) else set()
for index, (offset, secs) in enumerate(json.loads(os.environ.get("STUB_SLOW", "[]"))):
	if index not in consumed and now - base >= offset:
		consumed.add(index)
		now += secs
		open(clock_path, "w").write(str(now))
		json.dump(sorted(consumed), open(consumed_path, "w"))
		break
if os.environ.get("STUB_STARTS"):
	with open(os.environ["STUB_STARTS"], "a", encoding="utf-8") as starts:
		starts.write(str(now - base) + "\n")
now += int(os.environ.get("STUB_READ_SECS", "0"))
open(clock_path, "w").write(str(now))
fail_window = os.environ.get("STUB_FAIL_WINDOW", "")
if fail_window:
	fail_from, fail_to = (int(part) for part in fail_window.split(","))
	if fail_from <= now - base < fail_to:
		sys.stderr.write("gh: HTTP 403: API rate limit exceeded\n")
		sys.exit(1)
labels = ""
for offset, value in json.loads(os.environ.get("STUB_LABELS", "[]")):
	if now - base >= offset:
		labels = value
sys.stdout.write(labels + "\n")
'''

WAIT_FAKES = (
	'date() { if [ "${1:-}" = "+%s" ]; then cat "$STUB_CLOCK"; else command date "$@"; fi; }\n'
	'sleep() { echo $(( $(cat "$STUB_CLOCK") + $1 )) > "$STUB_CLOCK"; }\n'
	'gh_api_retry() { "$STUB_PYTHON" "$STUB_GH_PY" "$@"; }\n'
)

CAPTURE_FAKES = (
	'gh_api_retry() {\n'
	'  echo "$1" >> "$STUB_GH_LOG"\n'
	'  local f=""\n'
	'  while [ "$#" -gt 0 ]; do if [ "$1" = "--jq" ]; then f="$2"; fi; shift; done\n'
	'  jq -r "$f" <<< "$STUB_RUNS_PAYLOAD"\n'
	'}\n'
	'sleep() { :; }\n'
)


def _job_block(job: str) -> str:
	text = WORKFLOW.read_text(encoding="utf-8")
	start = text.index(f"  {job}:\n")
	match = re.search(r"^  [A-Za-z0-9_-]+:\s*$", text[start + 1:], re.M)
	end = start + 1 + match.start() if match else len(text)
	return text[start:end]


class ClarifyNegativeWaitTest(unittest.TestCase):
	def setUp(self) -> None:
		self._tmp = tempfile.TemporaryDirectory()
		self.tmp = Path(self._tmp.name)
		stub = self.tmp / "stub_gh.py"
		stub.write_text(STUB_GH, encoding="utf-8")
		self.clock = self.tmp / "clock"
		self.clock.write_text(str(BASE), encoding="utf-8")
		self.gh_log = self.tmp / "gh.log"
		self.output = self.tmp / "github_output"
		self.output.write_text("", encoding="utf-8")
		self.env = {
			"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
			"HOME": str(self.tmp),
			"STUB_PYTHON": sys.executable,
			"STUB_GH_PY": str(stub),
			"STUB_CLOCK": str(self.clock),
			"STUB_BASE": str(BASE),
			"STUB_CONSUMED": str(self.tmp / "consumed.json"),
			"STUB_GH_LOG": str(self.gh_log),
			"GITHUB_OUTPUT": str(self.output),
			"GITHUB_RUN_ID": "1",
			"TEST_REPO": "owner/repo",
			"ISSUE_NUMBER": "11052",
		}

	def tearDown(self) -> None:
		self._tmp.cleanup()

	def _wait(self, labels: list, slow: list | None = None, read_secs: int = 0, **extra: str) -> subprocess.CompletedProcess:
		env = dict(self.env)
		env.update(extra)
		env["STUB_READ_SECS"] = str(read_secs)
		env["STUB_LABELS"] = json.dumps(labels)
		env["STUB_SLOW"] = json.dumps(slow or [])
		return subprocess.run(
			["bash", "-c", WAIT_FAKES + _step_script("wait")],
			cwd=self.tmp, env=env, text=True, capture_output=True, timeout=120,
		)

	def _elapsed(self) -> int:
		return int(self.clock.read_text(encoding="utf-8")) - BASE

	def test_label_seen_just_before_deadline_is_confirmed(self) -> None:
		result = self._wait([[1480, "ai:clarification"]])
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertIn("Clarify correctly rejected", result.stdout)

	def test_observed_rate_limit_timeline_passes(self) -> None:
		for label_at in (1489, 1800):
			with self.subTest(label_at=label_at):
				self.clock.write_text(str(BASE), encoding="utf-8")
				consumed = self.tmp / "consumed.json"
				if consumed.exists():
					consumed.unlink()
				result = self._wait([[label_at, "ai:clarification"]], slow=[[328, 608]])
				self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
				self.assertIn("Clarify correctly rejected", result.stdout)
				self.assertIn("deadline extended by 600s (credit 600/600s)", result.stdout)

	def test_slow_reads_confirm_label_seen_before_full_credit_deadline(self) -> None:
		# Full credit used, label first seen on the last poll before the
		# extended deadline, and every label read takes virtual time.
		for read_secs in (0, 4, 10, 14, 44):
			with self.subTest(read_secs=read_secs):
				self.clock.write_text(str(BASE), encoding="utf-8")
				(self.tmp / "consumed.json").unlink(missing_ok=True)
				label_at = DEADLINE_OFFSET + CREDIT_MAX - (15 + read_secs)
				result = self._wait([[label_at, "ai:clarification"]], slow=[[100, 608]], read_secs=read_secs)
				self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
				self.assertIn("Clarify correctly rejected", result.stdout)

	def _reset_clock(self) -> None:
		self.clock.write_text(str(BASE), encoding="utf-8")
		(self.tmp / "consumed.json").unlink(missing_ok=True)

	def test_sighting_read_ending_past_the_deadline_is_confirmed(self) -> None:
		# The poll that first sees ai:clarification starts before the
		# (extended) deadline, but its label read ends after it. The
		# confirmation started before the deadline, so it must finish.
		for slow, deadline, read_secs in (([], DEADLINE_OFFSET, 7), ([[100, 608]], DEADLINE_OFFSET + CREDIT_MAX, 44)):
			with self.subTest(slow=slow, read_secs=read_secs):
				self._reset_clock()
				starts = self.tmp / "starts"
				starts.unlink(missing_ok=True)
				probe = self._wait([], slow=slow, read_secs=read_secs, STUB_STARTS=str(starts))
				self.assertEqual(probe.returncode, 1, probe.stdout + probe.stderr)
				last_start = max(int(x) for x in starts.read_text(encoding="utf-8").split() if int(x) < deadline)
				self.assertGreaterEqual(last_start + read_secs, deadline)
				self._reset_clock()
				result = self._wait([[last_start + read_secs, "ai:clarification"]], slow=slow, read_secs=read_secs)
				self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
				self.assertIn("Clarify correctly rejected", result.stdout)

	def test_label_applied_during_uncredited_reset_wait_still_fails(self) -> None:
		# The 600 s credit is used up, then the last poll before the extended
		# deadline sits in a second reset wait, and ai:clarification is
		# applied during it (after the deadline). Its read starts before the
		# deadline, but the stretched ceiling is capped, so the late label
		# cannot be confirmed and the step fails.
		deadline = DEADLINE_OFFSET + CREDIT_MAX
		result = self._wait([[deadline + 300, "ai:clarification"]], slow=[[100, 608], [deadline - 10, 600]])
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("still awaiting its 60s confirmation", result.stdout)
		self.assertIn("::error::Clarify applied a label but its confirmation could not finish before the hard ceiling", result.stdout)
		self.assertNotIn("Clarify did not act", result.stdout)
		self.assertNotIn("Clarify correctly rejected", result.stdout)

	def test_failed_label_read_keeps_pending_confirmation(self) -> None:
		# A label read that fails after the deadline is not a sign that the
		# label went away, so it must not discard the running confirmation.
		result = self._wait([[1480, "ai:clarification"]], STUB_FAIL_WINDOW=f"{DEADLINE_OFFSET},{DEADLINE_OFFSET + 30}")
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertIn("label read failed", result.stdout)
		self.assertIn("Clarify correctly rejected", result.stdout)

	def test_planning_after_clarification_still_fails(self) -> None:
		result = self._wait([[1400, "ai:clarification"], [1450, "ai:planning"]])
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::Clarify advanced an under-specified issue to planning", result.stdout)

	def test_no_label_times_out_at_deadline(self) -> None:
		result = self._wait([])
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::Clarify did not act on the under-specified issue within timeout", result.stdout)
		self.assertLessEqual(self._elapsed(), DEADLINE_OFFSET + 15)

	def test_repeated_rate_limit_waits_cap_the_credit(self) -> None:
		slow = [[offset, 608] for offset in (100, 800, 1500, 2200, 2900)]
		result = self._wait([], slow=slow)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::Clarify did not act on the under-specified issue within timeout", result.stdout)
		self.assertNotIn("credit 1200", result.stdout)
		self.assertIn("(credit 600/600s)", result.stdout)
		self.assertLessEqual(self._elapsed(), HARD_DEADLINE_OFFSET + 608 + 15)

	def test_job_timeout_holds_the_worst_case(self) -> None:
		match = re.search(r"^    timeout-minutes: (\d+)\s*$", _job_block("clarify-rejects-unsolvable-test"), re.M)
		self.assertIsNotNone(match)
		# #11059 (credit + confirmation + stretch) on top of the #10910 runner
		# wait (2700 s cap + 60 s poll slack) and the 12 min Claude pool steps.
		self.assertGreaterEqual(int(match.group(1)) * 60, 90 + 2700 + 60 + 1500 + 600 + 60 + 15 + 60 + 360 + 1200 + 720)

	def test_capture_step_does_not_read_clarify_workflow_listing(self) -> None:
		self.assertNotIn("actions/workflows/clarify.yml/runs", _step_script("capture_clarify_run"))

	@unittest.skipIf(shutil.which("jq") is None, "jq is required")
	def test_capture_step_selects_only_the_matching_run(self) -> None:
		runs = [
			{"id": 10, "event": "issues", "path": ".github/workflows/internal-clarify.yml", "display_title": "older run", "conclusion": "success", "created_at": "2026-12-10T07:07:58Z"},
			{"id": 11, "event": "issues", "path": ".github/workflows/internal-clarify.yml", "display_title": TITLE, "conclusion": None, "created_at": "2026-12-10T07:08:00Z"},
			{"id": 12, "event": "issue_comment", "path": ".github/workflows/internal-clarify.yml", "display_title": TITLE, "conclusion": "skipped", "created_at": "2026-12-10T07:08:05Z"},
			{"id": 13, "event": "issues", "path": ".github/workflows/internal-orchestrate-clarify-respond.yml", "display_title": TITLE, "conclusion": None, "created_at": "2026-12-10T07:08:06Z"},
			{"id": 14, "event": "issues", "path": ".github/workflows/internal-clarify.yml", "display_title": TITLE, "conclusion": "skipped", "created_at": "2026-12-10T07:08:07Z"},
		]
		env = dict(self.env)
		env["STUB_RUNS_PAYLOAD"] = json.dumps({"workflow_runs": runs})
		env["CREATED_AFTER_EPOCH"] = "1796886476"
		result = subprocess.run(
			["bash", "-c", CAPTURE_FAKES + _step_script("capture_clarify_run")],
			env=env, text=True, capture_output=True, timeout=60,
		)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(self.output.read_text(encoding="utf-8").splitlines(), ["run_id=11"])
		reads = self.gh_log.read_text(encoding="utf-8")
		self.assertNotIn("clarify.yml/runs", reads)
		self.assertIn("/actions/runs?event=issues&per_page=100&created=>", reads)


# --- Issue #10910: runner-queue time does not count against the 1500 s -----
#
# Release gate run 47966939488: the clarify run of the negative-test issue
# waited 29.5 minutes for a runner and then took 48 seconds, but the wait step
# had already failed on its fixed 1500 s deadline. These tests run the shipped
# wait step (which sources scripts/test_and_mark_stable_clarify_negative_wait.sh)
# and the helper against a fake `gh` and a fake clock (`date +%s` reads a file
# that `sleep` advances). Forward-merge of #11059: the rate-limit credit of
# the wait step is reset whenever the helper moves the deadline.

RW_REPO_ROOT = Path(__file__).resolve().parent.parent
RW_HELPER = RW_REPO_ROOT / "scripts" / "test_and_mark_stable_clarify_negative_wait.sh"
RW_JOB = "clarify-rejects-unsolvable-test"
RW_BASE = 1796700000  # issue creation epoch (created_after_epoch)
RW_RUN_CREATED = RW_BASE + 3
RW_TIMEOUT_ERROR = "::error::Clarify did not act on the under-specified issue within timeout"
RW_RUNNER_WAIT_ERROR_RE = re.compile(r"^::error::Clarify run never got a runner within [0-9]+s \(runner wait, not a clarify failure\)$", re.M)

RW_STUB_GH = r'''#!/usr/bin/env python3
import json, os, re, subprocess, sys, time
args = sys.argv[1:]
now = int(open(os.environ["CLOCK_FILE"], encoding="utf-8").read().strip())
with open(os.environ["STUB_GH_LOG"], "a", encoding="utf-8") as log:
	log.write(json.dumps([now] + args) + "\n")
state = json.load(open(os.environ["STUB_STATE"], encoding="utf-8"))
if len(args) < 2 or args[0] != "api":
	sys.exit(1)
path = args[1]
jq_filter = args[args.index("--jq") + 1] if "--jq" in args else None
base = int(state["base"])

def iso(epoch):
	return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))

start = state.get("job_start")
started = start is not None and now >= base + int(start)
if re.search(r"/issues/[0-9]+/comments", path):
	kind, body = "comments", []
elif re.search(r"/issues/[0-9]+$", path):
	labels = ""
	for at, value in state.get("labels", []):
		if now >= base + int(at):
			labels = value
	kind, body = "issue", {"labels": [{"name": n} for n in labels.split(",") if n]}
elif "/actions/runs?" in path:
	kind, body = "list", {"workflow_runs": state.get("runs", [])}
elif re.search(r"/actions/runs/[0-9]+/jobs", path):
	created = iso(base + 3)
	if started:
		job = {"name": "clarify / clarify", "status": "in_progress", "conclusion": None, "started_at": iso(base + int(start)), "steps": [{"name": "Set up job", "started_at": iso(base + int(start))}]}
	else:
		# GitHub fills started_at for a queued job too.
		job = {"name": "clarify / clarify", "status": "queued", "conclusion": None, "started_at": created, "steps": []}
	kind, body = "jobs", {"jobs": [job, {"name": "clarify / heal-report", "status": "completed", "conclusion": "skipped", "started_at": created, "steps": []}]}
elif re.search(r"/actions/runs/[0-9]+$", path):
	kind, body = "run", {"id": 777, "status": "in_progress" if started else "queued", "created_at": iso(base + 3)}
else:
	sys.exit(1)
if kind in state.get("fail", []):
	sys.stdout.write('{"message": "Server Error"}\n')
	sys.stderr.write("gh: HTTP 500\n")
	sys.exit(1)
text = json.dumps(body)
if jq_filter is None:
	sys.stdout.write(text + "\n")
	sys.exit(0)
result = subprocess.run(["jq", "-r", jq_filter], input=text, text=True, capture_output=True)
sys.stdout.write(result.stdout)
sys.exit(result.returncode)
'''

# The label and comment reads of the 15 s poll are answered in bash (no
# process per read) so a 70-minute fake wait runs in seconds; the labels come
# from STUB_LABELS once the clock reaches STUB_BASE + STUB_LABELS_AT. The first
# label read at or after STUB_BASE + STUB_SLOW_AT advances the clock by
# STUB_SLOW_SECS (a rate-limit reset wait). Every other read goes to the
# Python stub.
RW_STUB_FAKES = r'''gh() { "$STUB_PYTHON" "$STUB_GH_PY" "$@"; }
gh_api_retry() {
  case "$1" in
    */issues/*/comments*) return 0 ;;
    */issues/*)
      if [ -n "${STUB_SLOW_AT:-}" ] && [ ! -e "${CLOCK_FILE}.slow" ] && [ "$(<"$CLOCK_FILE")" -ge $(( STUB_BASE + STUB_SLOW_AT )) ]; then
        : > "${CLOCK_FILE}.slow"
        printf '%s\n' "$(( $(<"$CLOCK_FILE") + STUB_SLOW_SECS ))" > "$CLOCK_FILE"
      fi
      if [ -n "${STUB_LABELS_AT:-}" ] && [ "$(<"$CLOCK_FILE")" -ge $(( STUB_BASE + STUB_LABELS_AT )) ]; then
        printf '%s\n' "$STUB_LABELS"
      fi
      return 0 ;;
    */actions/runs/*/jobs*)
      if [ -n "${STUB_HELPER_SLOW_AT:-}" ] && [ ! -e "${CLOCK_FILE}.hslow" ] && [ "$(<"$CLOCK_FILE")" -ge $(( STUB_BASE + STUB_HELPER_SLOW_AT )) ]; then
        : > "${CLOCK_FILE}.hslow"
        printf '%s\n' "$(( $(<"$CLOCK_FILE") + STUB_HELPER_SLOW_SECS ))" > "$CLOCK_FILE"
      fi ;;
  esac
  gh api "$@"
}
date() { if [ "${1:-}" = "+%s" ]; then printf '%s\n' "$(<"$CLOCK_FILE")"; else command date "$@"; fi; }
sleep() { local stub_now; stub_now="$(<"$CLOCK_FILE")"; printf '%s\n' "$(( stub_now + ${1%s} ))" > "$CLOCK_FILE"; }
'''


def _rw_job_block() -> list[str]:
	# #11600: the wait step's body moved to scripts/; read it inlined again.
	lines = expanded_test_and_mark_stable_text().split("\n")
	start = lines.index(f"  {RW_JOB}:")
	end = next((k for k in range(start + 1, len(lines)) if re.match(r"^  [A-Za-z0-9_-]+:\s*$", lines[k])), len(lines))
	return lines[start:end]


def _rw_step_text(marker: str) -> list[str]:
	"""Lines of the step whose `- name:` or `id:` line equals `marker`."""
	block = _rw_job_block()
	idx = next(i for i, line in enumerate(block) if line.strip() == marker)
	first = idx
	while not block[first].startswith("      - "):
		first -= 1
	last = first + 1
	while last < len(block) and not block[last].startswith("      - "):
		last += 1
	return block[first:last]


def _rw_step_script(marker: str) -> str:
	step = _rw_step_text(marker)
	k = step.index("        run: |")
	body = []
	for line in step[k + 1:]:
		if line.strip() and not line.startswith(" " * 10):
			break
		body.append(line[10:])
	while body and not body[-1].strip():
		body.pop()
	return "\n".join(body) + "\n"


def _rw_run_ref(**runs: object) -> dict:
	return {
		"id": 777,
		"name": "Internal: AI Clarify",
		"display_title": TITLE,
		"event": "issues",
		"conclusion": None,
		"created_at": "2026-12-08T02:57:15Z",
		**runs,
	}


@unittest.skipIf(shutil.which("jq") is None, "jq is required")
class ClarifyNegativeRunnerWaitTest(unittest.TestCase):
	def setUp(self) -> None:
		self._tmp = tempfile.TemporaryDirectory()
		self.tmp = Path(self._tmp.name)
		self.stub = self.tmp / "stub_gh.py"
		self.stub.write_text(RW_STUB_GH, encoding="utf-8")
		self.clock = self.tmp / "clock"
		self.state_file = self.tmp / "state.json"
		self.output = self.tmp / "github_output"
		self.gh_log = self.tmp / "gh.log"

	def tearDown(self) -> None:
		self._tmp.cleanup()

	def _run_body(self, body: str, state: dict, cwd: Path = RW_REPO_ROOT, **extra: str) -> subprocess.CompletedProcess:
		self.clock.write_text(str(RW_BASE + 10), encoding="utf-8")
		(self.tmp / "clock.slow").unlink(missing_ok=True)
		(self.tmp / "clock.hslow").unlink(missing_ok=True)
		self.state_file.write_text(json.dumps({"base": RW_BASE, **state}), encoding="utf-8")
		labels = state.get("labels") or []
		assert len(labels) <= 1, labels
		self.output.write_text("", encoding="utf-8")
		self.gh_log.write_text("", encoding="utf-8")
		env = {
			"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
			"HOME": str(self.tmp),
			"STUB_PYTHON": sys.executable,
			"STUB_GH_PY": str(self.stub),
			"STUB_STATE": str(self.state_file),
			"STUB_GH_LOG": str(self.gh_log),
			"CLOCK_FILE": str(self.clock),
			"GITHUB_OUTPUT": str(self.output),
			"GITHUB_RUN_ID": "1",
			"TEST_REPO": "owner/repo",
			"ISSUE_NUMBER": "10900",
			"CREATED_AFTER_EPOCH": str(RW_BASE),
			"STUB_BASE": str(RW_BASE),
		}
		if labels:
			env["STUB_LABELS_AT"] = str(labels[0][0])
			env["STUB_LABELS"] = labels[0][1]
		env.update(extra)
		return subprocess.run(
			["bash", "-c", RW_STUB_FAKES + body],
			cwd=cwd,
			env=env,
			text=True,
			capture_output=True,
			timeout=300,
		)

	def _run(self, marker: str, state: dict, cwd: Path = RW_REPO_ROOT, **extra: str) -> subprocess.CompletedProcess:
		return self._run_body(_rw_step_script(marker), state, cwd=cwd, **extra)

	def _wait(self, state: dict, **extra: str) -> subprocess.CompletedProcess:
		extra.setdefault("CLARIFY_RUN_ID", "777")
		return self._run("id: wait", state, **extra)

	def _now(self) -> int:
		return int(self.clock.read_text(encoding="utf-8").strip())

	def _calls(self) -> list[list]:
		return [json.loads(line) for line in self.gh_log.read_text(encoding="utf-8").splitlines() if line]

	def _jobs_read_times(self) -> list[int]:
		return [call[0] for call in self._calls() if "/jobs" in call[2]]

	def _outputs(self) -> list[str]:
		return self.output.read_text(encoding="utf-8").splitlines()

	# --- wait step ---------------------------------------------------------

	def test_queued_job_extends_past_1500s_then_started_job_passes(self) -> None:
		state = {"job_start": 2000, "labels": [[2100, "ai:awaiting-clarification"]]}
		result = self._wait(state)
		out = result.stdout + result.stderr
		self.assertEqual(result.returncode, 0, out)
		self.assertIn("✓ Clarify correctly rejected the under-specified task", out)
		self.assertRegex(out, r"(?m)^CLARIFY_NEGATIVE_WAIT outcome=extended reason=runner_wait queued_secs=[0-9]+$")
		self.assertRegex(out, r"(?m)^CLARIFY_NEGATIVE_WAIT outcome=started_budget started_at=2026-[0-9T:-]+Z remaining_secs=[0-9]+$")
		self.assertGreaterEqual(self._now(), RW_BASE + 2100)
		reads = self._jobs_read_times()
		self.assertTrue(reads)
		self.assertGreaterEqual(reads[0], RW_BASE + 1510)
		for earlier, later in zip(reads, reads[1:]):
			self.assertGreaterEqual(later - earlier, 60, reads)
		self.assertEqual(self._outputs(), [])

	def test_started_job_times_out_at_started_at_plus_1500(self) -> None:
		result = self._wait({"job_start": 600})
		out = result.stdout + result.stderr
		self.assertEqual(result.returncode, 1, out)
		self.assertEqual(out.strip().splitlines()[-1], RW_TIMEOUT_ERROR)
		self.assertRegex(out, r"(?m)^CLARIFY_NEGATIVE_WAIT outcome=budget_spent started_at=")
		self.assertGreaterEqual(self._now(), RW_BASE + 600 + 1500)
		self.assertLess(self._now(), RW_BASE + 600 + 1500 + 30)
		self.assertNotIn("runner wait", out)

	def test_job_that_never_gets_a_runner_ends_on_the_cap(self) -> None:
		result = self._wait({"job_start": None})
		out = result.stdout + result.stderr
		self.assertEqual(result.returncode, 0, out)
		self.assertNotIn(RW_TIMEOUT_ERROR, out)
		self.assertRegex(out, r"(?m)^CLARIFY_NEGATIVE_WAIT outcome=runner_wait_cap queued_secs=[0-9]+ cap_secs=2700$")
		outputs = self._outputs()
		self.assertIn("runner_wait=true", outputs)
		secs = [int(line.split("=", 1)[1]) for line in outputs if line.startswith("runner_wait_secs=")]
		self.assertEqual(len(secs), 1, outputs)
		self.assertGreaterEqual(secs[0], 2700)
		self.assertLess(self._now(), RW_RUN_CREATED + 2700 + 30)
		for line in outputs:
			self.assertRegex(line, r"^runner_wait(_secs)?=(true|[0-9]+)$")

	def test_cap_env_shortens_the_runner_wait(self) -> None:
		result = self._wait({"job_start": None}, CLARIFY_NEGATIVE_MAX_RUNNER_WAIT_SECS="1800")
		out = result.stdout + result.stderr
		self.assertEqual(result.returncode, 0, out)
		self.assertRegex(out, r"(?m)^CLARIFY_NEGATIVE_WAIT outcome=runner_wait_cap queued_secs=[0-9]+ cap_secs=1800$")
		self.assertLess(self._now(), RW_RUN_CREATED + 1800 + 30)

	def test_rate_limit_credit_does_not_extend_the_started_budget(self) -> None:
		# Forward-merge of #11059: a 608 s read before the 1500 s deadline
		# earns the full 600 s credit. Once the helper sets the deadline to
		# started_at + 1500, that credit must not move it a second time.
		result = self._wait({"job_start": 1000}, STUB_SLOW_AT="100", STUB_SLOW_SECS="608")
		out = result.stdout + result.stderr
		self.assertEqual(result.returncode, 1, out)
		self.assertIn("deadline extended by 600s (credit 600/600s)", out)
		self.assertRegex(out, r"(?m)^CLARIFY_NEGATIVE_WAIT outcome=started_budget ")
		self.assertRegex(out, r"(?m)^CLARIFY_NEGATIVE_WAIT outcome=budget_spent started_at=")
		self.assertEqual(out.strip().splitlines()[-1], RW_TIMEOUT_ERROR)
		self.assertGreaterEqual(self._now(), RW_BASE + 1000 + 1500)
		self.assertLess(self._now(), RW_BASE + 1000 + 1500 + 30)

	def test_rate_limit_credit_does_not_delay_the_runner_wait_cap(self) -> None:
		# The job gets a runner 17 s after the 2700 s cap. The credit earned
		# while it was queued must not push the cap check past that point,
		# or the step would take the started branch instead of runner_wait.
		result = self._wait({"job_start": 2720}, STUB_SLOW_AT="100", STUB_SLOW_SECS="608")
		out = result.stdout + result.stderr
		self.assertEqual(result.returncode, 0, out)
		self.assertIn("deadline extended by 600s (credit 600/600s)", out)
		self.assertRegex(out, r"(?m)^CLARIFY_NEGATIVE_WAIT outcome=runner_wait_cap queued_secs=[0-9]+ cap_secs=2700$")
		self.assertIn("runner_wait=true", self._outputs())
		self.assertNotIn("outcome=started_budget", out)

	def test_slow_poll_past_the_ceiling_still_asks_the_helper(self) -> None:
		# The last poll before the 1500 s deadline sits in a 700 s reset wait
		# and lands past the hard ceiling (deadline + 675 s) with no label
		# pending. The runner-wait helper must still run, so a job that never
		# gets a runner ends on the cap, not on the clarify timeout.
		result = self._wait({"job_start": None}, STUB_SLOW_AT="1490", STUB_SLOW_SECS="700")
		out = result.stdout + result.stderr
		self.assertEqual(result.returncode, 0, out)
		self.assertNotIn(RW_TIMEOUT_ERROR, out)
		self.assertRegex(out, r"(?m)^CLARIFY_NEGATIVE_WAIT outcome=extended reason=runner_wait queued_secs=[0-9]+$")
		self.assertRegex(out, r"(?m)^CLARIFY_NEGATIVE_WAIT outcome=runner_wait_cap queued_secs=[0-9]+ cap_secs=2700$")
		self.assertIn("runner_wait=true", self._outputs())

	def test_started_budget_is_capped_after_a_read_spanning_the_cap(self) -> None:
		# A 1,200 s read starts just before the 2700 s runner-wait cap and the
		# job starts during it (at +3500). The helper's started_at + 1500 is
		# capped at issue time + 2700 + 60 + 1500, the window timeout-minutes
		# holds. The job queued past the cap, so a wait that ends without a
		# verdict is a runner wait, as when a read sees it still queued.
		result = self._wait({"job_start": 3500}, STUB_SLOW_AT="2690", STUB_SLOW_SECS="1200")
		out = result.stdout + result.stderr
		self.assertEqual(result.returncode, 0, out)
		self.assertRegex(out, r"(?m)^CLARIFY_NEGATIVE_WAIT outcome=started_budget ")
		self.assertRegex(out, r"(?m)^CLARIFY_NEGATIVE_WAIT outcome=started_budget_capped queued_secs=3500 remaining_secs=[0-9]+$")
		self.assertRegex(out, r"(?m)^CLARIFY_NEGATIVE_WAIT outcome=runner_wait_cap queued_secs=3500 cap_secs=2700$")
		self.assertNotIn(RW_TIMEOUT_ERROR, out)
		self.assertEqual(self._outputs(), ["runner_wait=true", "runner_wait_secs=3500"])
		self.assertGreaterEqual(self._now(), RW_BASE + 2700 + 60 + 1500)
		self.assertLess(self._now(), RW_BASE + 2700 + 60 + 1500 + 30)

	def test_slow_helper_read_does_not_earn_credit(self) -> None:
		# The helper's jobs read sits in a 1,700 s reset wait and sees the job
		# started at +2750, so started_at + 1500 has already passed when it
		# returns. The step must stop on a fresh clock reading, not keep
		# polling and earn credit for the helper's read.
		result = self._wait({"job_start": 2750}, STUB_HELPER_SLOW_AT="2700", STUB_HELPER_SLOW_SECS="1700")
		out = result.stdout + result.stderr
		self.assertEqual(result.returncode, 1, out)
		self.assertRegex(out, r"(?m)^CLARIFY_NEGATIVE_WAIT outcome=started_budget ")
		self.assertNotIn("deadline extended by", out)
		self.assertEqual(out.strip().splitlines()[-1], RW_TIMEOUT_ERROR)
		self.assertLess(self._now(), RW_BASE + 2700 + 1700 + 60)

	def test_capped_budget_still_takes_a_label_verdict(self) -> None:
		# The cut keeps label verdicts: a label inside the capped window passes.
		result = self._wait({"job_start": 3500, "labels": [[4000, "ai:awaiting-clarification"]]}, STUB_SLOW_AT="2690", STUB_SLOW_SECS="1200")
		out = result.stdout + result.stderr
		self.assertEqual(result.returncode, 0, out)
		self.assertIn("outcome=started_budget_capped", out)
		self.assertIn("✓ Clarify correctly rejected the under-specified task", out)
		self.assertEqual(self._outputs(), [])

	def test_read_failures_and_missing_helper_keep_the_1500s_deadline(self) -> None:
		cases = (
			("jobs", {"fail": ["jobs"]}, {}, "reason=jobs_read_failed"),
			("run", {"fail": ["run"]}, {}, "reason=jobs_read_failed"),
			("list", {"fail": ["list"]}, {"CLARIFY_RUN_ID": ""}, "reason=run_lookup_failed"),
			("not found", {"runs": []}, {"CLARIFY_RUN_ID": ""}, "reason=run_not_found"),
			("no epoch", {}, {"CLARIFY_RUN_ID": "", "CREATED_AFTER_EPOCH": ""}, "reason=run_lookup_failed"),
		)
		for label, state, extra, reason in cases:
			with self.subTest(label):
				result = self._wait({"job_start": None, **state}, **extra)
				out = result.stdout + result.stderr
				self.assertEqual(result.returncode, 1, out)
				self.assertEqual(out.strip().splitlines()[-1], RW_TIMEOUT_ERROR)
				self.assertIn(f"CLARIFY_NEGATIVE_WAIT outcome=fail_open {reason}", out)
				self.assertLess(self._now(), RW_BASE + 10 + 1500 + 30)
				self.assertNotIn("Server Error", out)
				self.assertEqual(self._outputs(), [])
		with self.subTest("missing helper"):
			# A checkout without the helper (and without gh_helpers.sh, which
			# the fakes replace) keeps the fixed deadline.
			result = self._run("id: wait", {"job_start": None}, cwd=self.tmp, CLARIFY_RUN_ID="777")
			out = result.stdout + result.stderr
			self.assertEqual(result.returncode, 1, out)
			self.assertEqual(out.strip().splitlines()[-1], RW_TIMEOUT_ERROR)
			self.assertNotIn("CLARIFY_NEGATIVE_WAIT", out)
			self.assertEqual(self._jobs_read_times(), [])
			self.assertLess(self._now(), RW_BASE + 10 + 1500 + 30)

	def test_verdicts_are_unchanged(self) -> None:
		result = self._wait({"job_start": None, "labels": [[0, "ai:rejected"]]})
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertIn("✓ Clarify correctly rejected the under-specified task", result.stdout)
		self.assertEqual(self._jobs_read_times(), [])
		result = self._wait({"job_start": None, "labels": [[0, "ai:planning"]]})
		out = result.stdout + result.stderr
		self.assertEqual(result.returncode, 1, out)
		self.assertIn("::error::Clarify advanced an under-specified issue to planning — rejection path is broken", out)
		self.assertEqual(self._jobs_read_times(), [])
		# A verdict after an extension is still the label verdict.
		result = self._wait({"job_start": 1700, "labels": [[1800, "ai:planning"]]})
		out = result.stdout + result.stderr
		self.assertEqual(result.returncode, 1, out)
		self.assertIn("::error::Clarify advanced an under-specified issue to planning — rejection path is broken", out)

	def test_runner_wait_marker_step_fails_with_the_runner_wait_message(self) -> None:
		marker = '      - name: "RUNNER_WAIT_ONLY: clarify run got no runner"'
		for secs, ok in (("2705", True), ("x; rm -rf /", False)):
			result = self._run(marker.strip(), {}, RUNNER_WAIT_SECS=secs)
			out = result.stdout + result.stderr
			self.assertEqual(result.returncode, 1, out)
			if ok:
				self.assertIn("::error::Clarify run never got a runner within 2705s (runner wait, not a clarify failure)", out)
				self.assertRegex(out, RW_RUNNER_WAIT_ERROR_RE)
			self.assertNotIn("rm -rf", out)

	# --- helper run lookup (used by the wait step without a captured id) ---

	def test_find_run_id_matches_the_issue_run_by_name_title_and_window(self) -> None:
		runs = [
			_rw_run_ref(id=900, display_title="[E2E Clarify Negative Test] under-specified task (run 2)", created_at="2026-12-08T02:57:13Z"),
			_rw_run_ref(id=901, conclusion="skipped", created_at="2026-12-08T02:57:14Z"),
			_rw_run_ref(id=902, name="Internal: AI Plan", created_at="2026-12-08T02:57:14Z"),
			_rw_run_ref(id=904, created_at="2026-12-08T02:59:00Z"),
			_rw_run_ref(id=903, name="AI Clarify", created_at="2026-12-08T02:57:15Z"),
		]
		body = f'source "{RW_HELPER}"\nclarify_negative_find_run_id\n'
		result = self._run_body(body, {"runs": runs})
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(result.stdout.strip(), "903")
		paths = [call[2] for call in self._calls()]
		self.assertTrue(paths)
		self.assertNotIn("clarify.yml", " ".join(paths))
		self.assertRegex(
			paths[0],
			r"^repos/owner/repo/actions/runs\?event=issues&per_page=100&created=[0-9TZ:-]+\.\.[0-9TZ:-]+&page=1$",
		)
		window = re.search(r"created=([0-9TZ:-]+)\.\.([0-9TZ:-]+)&", paths[0])
		assert window is not None
		from datetime import datetime, timezone
		lo = datetime.strptime(window.group(1), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
		hi = datetime.strptime(window.group(2), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
		self.assertEqual((int(lo), int(hi)), (RW_BASE - 5, RW_BASE + 600))

	def test_find_run_id_without_a_match_prints_nothing(self) -> None:
		runs = [_rw_run_ref(id=901, conclusion="skipped"), _rw_run_ref(id=902, display_title="other")]
		body = f'source "{RW_HELPER}"\nclarify_negative_find_run_id\n'
		result = self._run_body(body, {"runs": runs})
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(result.stdout.strip(), "")

	# --- helper ------------------------------------------------------------

	def test_cap_env_is_validated_and_clamped(self) -> None:
		for value, expect, warned in (("", 2700, False), ("1800", 1800, False), ("1500", 1500, False), ("01600", 1600, False), ("0900", 1500, True), ("0", 1500, True), ("99999", 2700, True), ("abc", 2700, True), ("1e3", 2700, True)):
			with self.subTest(value=value):
				script = f'source "{RW_HELPER}"\nclarify_negative_wait_init\nclarify_negative_wait_init\necho "cap=${{CNW_MAX_RUNNER_WAIT}} run=${{CNW_RUN_ID}}"\n'
				env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "CLARIFY_NEGATIVE_MAX_RUNNER_WAIT_SECS": value, "CLARIFY_RUN_ID": "12a"}
				result = subprocess.run(["bash", "-euc", script], env=env, text=True, capture_output=True, timeout=30)
				self.assertEqual(result.returncode, 0, result.stderr)
				self.assertIn(f"cap={expect} run=", result.stdout)
				self.assertEqual(result.stdout.count("::warning::"), 1 if warned else 0, result.stdout)


class ClarifyNegativeWaitContractTest(unittest.TestCase):
	def test_job_and_step_wiring(self) -> None:
		block = "\n".join(_rw_job_block())
		self.assertRegex(block, r"(?m)^    timeout-minutes: 125$")
		capture = "\n".join(_rw_step_text("id: capture_clarify_run"))
		self.assertIn("CREATED_AFTER_EPOCH: ${{ steps.create.outputs.created_after_epoch }}", capture)
		self.assertIn("actions/runs?event=issues&per_page=100&created=>", capture)
		self.assertNotIn("clarify.yml/runs?per_page=10", capture)
		wait = "\n".join(_rw_step_text("id: wait"))
		self.assertIn("CLARIFY_RUN_ID: ${{ steps.capture_clarify_run.outputs.run_id }}", wait)
		self.assertIn("CREATED_AFTER_EPOCH: ${{ steps.create.outputs.created_after_epoch }}", wait)
		self.assertIn("CLARIFY_NEGATIVE_MAX_RUNNER_WAIT_SECS: ${{ vars.CLARIFY_NEGATIVE_MAX_RUNNER_WAIT_SECS || '2700' }}", wait)
		self.assertIn("source scripts/test_and_mark_stable_clarify_negative_wait.sh", wait)
		self.assertIn("clarify_negative_wait_extend", wait)
		# #11059 loop body: poll-time credit and the failed-read guard.
		self.assertIn("deadline extended by", wait)
		self.assertIn("CLARIFY_NEG_LABELS_OK=0", wait)
		marker = "\n".join(_rw_step_text('- name: "RUNNER_WAIT_ONLY: clarify run got no runner"'))
		self.assertIn("if: steps.wait.outputs.runner_wait == 'true'", marker)
		# The marker step sits after the wait step and before the analyser.
		self.assertLess(block.index("        id: wait\n"), block.index('RUNNER_WAIT_ONLY: clarify run got no runner'))
		self.assertLess(block.index('RUNNER_WAIT_ONLY: clarify run got no runner'), block.index('"Soft-error analyser (clarify negative test)"'))

	def test_marker_prefix_matches_the_gate_stop_check(self) -> None:
		script = (RW_REPO_ROOT / "scripts" / "dispatch_and_watch_workflow_run.sh").read_text(encoding="utf-8")
		prefix = re.search(r'^DISPATCH_WATCH_RUNNER_WAIT_STEP_PREFIX="([^"]+)"$', script, re.M)
		assert prefix is not None
		names = re.findall(r'^      - name: "?(RUNNER_WAIT_ONLY[^"\n]*)"?$', WORKFLOW.read_text(encoding="utf-8"), re.M)
		self.assertTrue(names)
		for name in names:
			self.assertTrue(name.startswith(prefix.group(1)), name)

	def test_helper_reads_only_through_gh_api_retry(self) -> None:
		text = RW_HELPER.read_text(encoding="utf-8")
		code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
		self.assertNotRegex(code, r"(?<![A-Za-z_])gh\s+(api|run|pr|issue)\b")
		self.assertIn("gh_api_retry", code)
		self.assertNotIn("${{", text)
		self.assertNotIn("date -d", code)


if __name__ == "__main__":
	unittest.main()
