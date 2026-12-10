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
			env=env, text=True, capture_output=True, timeout=120,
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
		self.assertGreaterEqual(int(match.group(1)) * 60, 90 + 1500 + 600 + 60 + 15 + 60 + 360 + 1200)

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
		self.assertIn("/actions/runs?per_page=100&created=>", reads)


if __name__ == "__main__":
	unittest.main()
