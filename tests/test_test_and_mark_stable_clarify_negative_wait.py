#!/usr/bin/env python3
"""Runner-queue time does not count against the clarify negative test (#10910).

Release gate run 47966939488: the clarify run of the negative-test issue
waited 29.5 minutes for a runner and then took 48 seconds, but the wait step
"Wait for clarify to flag for clarification" had already failed on its fixed
1500 s deadline. The "Capture clarify run id" step also found nothing, as it
polled the reusable clarify.yml, which has no runs of its own.

These tests run the shipped capture and wait step bodies of the
clarify-rejects-unsolvable-test job, which source
scripts/test_and_mark_stable_clarify_negative_wait.sh, against a fake `gh`
and a fake clock (`date +%s` reads a file that `sleep` advances).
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


REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test-and-mark-stable.yml"
HELPER = REPO_ROOT / "scripts" / "test_and_mark_stable_clarify_negative_wait.sh"
JOB = "clarify-rejects-unsolvable-test"
TITLE = "[E2E Clarify Negative Test] under-specified task (run 1)"
BASE = 1796700000  # issue creation epoch (created_after_epoch)
RUN_CREATED = BASE + 3
TIMEOUT_ERROR = "::error::Clarify did not act on the under-specified issue within timeout"
RUNNER_WAIT_ERROR_RE = re.compile(r"^::error::Clarify run never got a runner within [0-9]+s \(runner wait, not a clarify failure\)$", re.M)

STUB_GH = r'''#!/usr/bin/env python3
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
# from STUB_LABELS once the clock reaches STUB_BASE + STUB_LABELS_AT. Every
# other read goes to the Python stub.
STUB_FAKES = r'''gh() { "$STUB_PYTHON" "$STUB_GH_PY" "$@"; }
gh_api_retry() {
  case "$1" in
    */issues/*/comments*) return 0 ;;
    */issues/*)
      if [ -n "${STUB_LABELS_AT:-}" ] && [ "$(<"$CLOCK_FILE")" -ge $(( STUB_BASE + STUB_LABELS_AT )) ]; then
        printf '%s\n' "$STUB_LABELS"
      fi
      return 0 ;;
  esac
  gh api "$@"
}
date() { if [ "${1:-}" = "+%s" ]; then printf '%s\n' "$(<"$CLOCK_FILE")"; else command date "$@"; fi; }
sleep() { local stub_now; stub_now="$(<"$CLOCK_FILE")"; printf '%s\n' "$(( stub_now + ${1%s} ))" > "$CLOCK_FILE"; }
'''


def _job_block() -> list[str]:
	lines = WORKFLOW.read_text(encoding="utf-8").split("\n")
	start = lines.index(f"  {JOB}:")
	end = next((k for k in range(start + 1, len(lines)) if re.match(r"^  [A-Za-z0-9_-]+:\s*$", lines[k])), len(lines))
	return lines[start:end]


def _step_text(marker: str) -> list[str]:
	"""Lines of the step whose `- name:` or `id:` line equals `marker`."""
	block = _job_block()
	idx = next(i for i, line in enumerate(block) if line.strip() == marker)
	first = idx
	while not block[first].startswith("      - "):
		first -= 1
	last = first + 1
	while last < len(block) and not block[last].startswith("      - "):
		last += 1
	return block[first:last]


def _step_script(marker: str) -> str:
	step = _step_text(marker)
	k = step.index("        run: |")
	body = []
	for line in step[k + 1:]:
		if line.strip() and not line.startswith(" " * 10):
			break
		body.append(line[10:])
	while body and not body[-1].strip():
		body.pop()
	return "\n".join(body) + "\n"


def _run_ref(**runs: object) -> dict:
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
class ClarifyNegativeWaitTest(unittest.TestCase):
	def setUp(self) -> None:
		self._tmp = tempfile.TemporaryDirectory()
		self.tmp = Path(self._tmp.name)
		self.stub = self.tmp / "stub_gh.py"
		self.stub.write_text(STUB_GH, encoding="utf-8")
		self.clock = self.tmp / "clock"
		self.state_file = self.tmp / "state.json"
		self.output = self.tmp / "github_output"
		self.gh_log = self.tmp / "gh.log"

	def tearDown(self) -> None:
		self._tmp.cleanup()

	def _run(self, marker: str, state: dict, cwd: Path = REPO_ROOT, **extra: str) -> subprocess.CompletedProcess:
		self.clock.write_text(str(BASE + 10), encoding="utf-8")
		self.state_file.write_text(json.dumps({"base": BASE, **state}), encoding="utf-8")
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
			"CREATED_AFTER_EPOCH": str(BASE),
			"STUB_BASE": str(BASE),
		}
		if labels:
			env["STUB_LABELS_AT"] = str(labels[0][0])
			env["STUB_LABELS"] = labels[0][1]
		env.update(extra)
		return subprocess.run(
			["bash", "-c", STUB_FAKES + _step_script(marker)],
			cwd=cwd,
			env=env,
			text=True,
			capture_output=True,
			timeout=300,
		)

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
		self.assertGreaterEqual(self._now(), BASE + 2100)
		reads = self._jobs_read_times()
		self.assertTrue(reads)
		self.assertGreaterEqual(reads[0], BASE + 1510)
		for earlier, later in zip(reads, reads[1:]):
			self.assertGreaterEqual(later - earlier, 60, reads)
		self.assertEqual(self._outputs(), [])

	def test_started_job_times_out_at_started_at_plus_1500(self) -> None:
		result = self._wait({"job_start": 600})
		out = result.stdout + result.stderr
		self.assertEqual(result.returncode, 1, out)
		self.assertEqual(out.strip().splitlines()[-1], TIMEOUT_ERROR)
		self.assertRegex(out, r"(?m)^CLARIFY_NEGATIVE_WAIT outcome=budget_spent started_at=")
		self.assertGreaterEqual(self._now(), BASE + 600 + 1500)
		self.assertLess(self._now(), BASE + 600 + 1500 + 30)
		self.assertNotIn("runner wait", out)

	def test_job_that_never_gets_a_runner_ends_on_the_cap(self) -> None:
		result = self._wait({"job_start": None})
		out = result.stdout + result.stderr
		self.assertEqual(result.returncode, 0, out)
		self.assertNotIn(TIMEOUT_ERROR, out)
		self.assertRegex(out, r"(?m)^CLARIFY_NEGATIVE_WAIT outcome=runner_wait_cap queued_secs=[0-9]+ cap_secs=2700$")
		outputs = self._outputs()
		self.assertIn("runner_wait=true", outputs)
		secs = [int(line.split("=", 1)[1]) for line in outputs if line.startswith("runner_wait_secs=")]
		self.assertEqual(len(secs), 1, outputs)
		self.assertGreaterEqual(secs[0], 2700)
		self.assertLess(self._now(), RUN_CREATED + 2700 + 30)
		for line in outputs:
			self.assertRegex(line, r"^runner_wait(_secs)?=(true|[0-9]+)$")

	def test_cap_env_shortens_the_runner_wait(self) -> None:
		result = self._wait({"job_start": None}, CLARIFY_NEGATIVE_MAX_RUNNER_WAIT_SECS="1800")
		out = result.stdout + result.stderr
		self.assertEqual(result.returncode, 0, out)
		self.assertRegex(out, r"(?m)^CLARIFY_NEGATIVE_WAIT outcome=runner_wait_cap queued_secs=[0-9]+ cap_secs=1800$")
		self.assertLess(self._now(), RUN_CREATED + 1800 + 30)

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
				self.assertEqual(out.strip().splitlines()[-1], TIMEOUT_ERROR)
				self.assertIn(f"CLARIFY_NEGATIVE_WAIT outcome=fail_open {reason}", out)
				self.assertLess(self._now(), BASE + 10 + 1500 + 30)
				self.assertNotIn("Server Error", out)
				self.assertEqual(self._outputs(), [])
		with self.subTest("missing helper"):
			# A checkout without the helper (and without gh_helpers.sh, which
			# the fakes replace) keeps today's fixed deadline.
			result = self._run("id: wait", {"job_start": None}, cwd=self.tmp, CLARIFY_RUN_ID="777")
			out = result.stdout + result.stderr
			self.assertEqual(result.returncode, 1, out)
			self.assertEqual(out.strip().splitlines()[-1], TIMEOUT_ERROR)
			self.assertNotIn("CLARIFY_NEGATIVE_WAIT", out)
			self.assertEqual(self._jobs_read_times(), [])
			self.assertLess(self._now(), BASE + 10 + 1500 + 30)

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
				self.assertRegex(out, RUNNER_WAIT_ERROR_RE)
			self.assertNotIn("rm -rf", out)

	# --- capture step ------------------------------------------------------

	def test_capture_finds_the_issue_run_by_name_title_and_window(self) -> None:
		runs = [
			_run_ref(id=900, display_title="[E2E Clarify Negative Test] under-specified task (run 2)", created_at="2026-12-08T02:57:13Z"),
			_run_ref(id=901, conclusion="skipped", created_at="2026-12-08T02:57:14Z"),
			_run_ref(id=902, name="Internal: AI Plan", created_at="2026-12-08T02:57:14Z"),
			_run_ref(id=904, created_at="2026-12-08T02:59:00Z"),
			_run_ref(id=903, name="AI Clarify", created_at="2026-12-08T02:57:15Z"),
		]
		result = self._run("id: capture_clarify_run", {"runs": runs}, PRE="0")
		out = result.stdout + result.stderr
		self.assertEqual(result.returncode, 0, out)
		self.assertEqual(self._outputs(), ["run_id=903"])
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
		self.assertEqual((int(lo), int(hi)), (BASE - 5, BASE + 600))

	def test_capture_without_a_match_writes_nothing(self) -> None:
		runs = [_run_ref(id=901, conclusion="skipped"), _run_ref(id=902, display_title="other")]
		result = self._run("id: capture_clarify_run", {"runs": runs}, PRE="0")
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(self._outputs(), [])
		self.assertIn("::warning::Could not capture clarify run id for negative-test issue (analyser will be skipped)", result.stdout)

	# --- helper ------------------------------------------------------------

	def test_cap_env_is_validated_and_clamped(self) -> None:
		for value, expect, warned in (("", 2700, False), ("1800", 1800, False), ("1500", 1500, False), ("01600", 1600, False), ("0900", 1500, True), ("0", 1500, True), ("99999", 2700, True), ("abc", 2700, True), ("1e3", 2700, True)):
			with self.subTest(value=value):
				script = f'source "{HELPER}"\nclarify_negative_wait_init\nclarify_negative_wait_init\necho "cap=${{CNW_MAX_RUNNER_WAIT}} run=${{CNW_RUN_ID}}"\n'
				env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "CLARIFY_NEGATIVE_MAX_RUNNER_WAIT_SECS": value, "CLARIFY_RUN_ID": "12a"}
				result = subprocess.run(["bash", "-euc", script], env=env, text=True, capture_output=True, timeout=30)
				self.assertEqual(result.returncode, 0, result.stderr)
				self.assertIn(f"cap={expect} run=", result.stdout)
				self.assertEqual(result.stdout.count("::warning::"), 1 if warned else 0, result.stdout)


class ClarifyNegativeWaitContractTest(unittest.TestCase):
	def test_job_and_step_wiring(self) -> None:
		block = "\n".join(_job_block())
		self.assertRegex(block, r"(?m)^    timeout-minutes: 110$")
		capture = "\n".join(_step_text("id: capture_clarify_run"))
		self.assertIn("CREATED_AFTER_EPOCH: ${{ steps.create.outputs.created_after_epoch }}", capture)
		self.assertIn("source scripts/test_and_mark_stable_clarify_negative_wait.sh", capture)
		self.assertNotIn("clarify.yml/runs?per_page=10", capture)
		wait = "\n".join(_step_text("id: wait"))
		self.assertIn("CLARIFY_RUN_ID: ${{ steps.capture_clarify_run.outputs.run_id }}", wait)
		self.assertIn("CREATED_AFTER_EPOCH: ${{ steps.create.outputs.created_after_epoch }}", wait)
		self.assertIn("CLARIFY_NEGATIVE_MAX_RUNNER_WAIT_SECS: ${{ vars.CLARIFY_NEGATIVE_MAX_RUNNER_WAIT_SECS || '2700' }}", wait)
		self.assertIn("clarify_negative_wait_extend", wait)
		marker = "\n".join(_step_text('- name: "RUNNER_WAIT_ONLY: clarify run got no runner"'))
		self.assertIn("if: steps.wait.outputs.runner_wait == 'true'", marker)
		# The marker step sits after the wait step and before the analyser.
		self.assertLess(block.index("        id: wait\n"), block.index('RUNNER_WAIT_ONLY: clarify run got no runner'))
		self.assertLess(block.index('RUNNER_WAIT_ONLY: clarify run got no runner'), block.index('"Soft-error analyser (clarify negative test)"'))

	def test_marker_prefix_matches_the_gate_stop_check(self) -> None:
		script = (REPO_ROOT / "scripts" / "dispatch_and_watch_workflow_run.sh").read_text(encoding="utf-8")
		prefix = re.search(r'^DISPATCH_WATCH_RUNNER_WAIT_STEP_PREFIX="([^"]+)"$', script, re.M)
		assert prefix is not None
		names = re.findall(r'^      - name: "?(RUNNER_WAIT_ONLY[^"\n]*)"?$', WORKFLOW.read_text(encoding="utf-8"), re.M)
		self.assertTrue(names)
		for name in names:
			self.assertTrue(name.startswith(prefix.group(1)), name)

	def test_helper_reads_only_through_gh_api_retry(self) -> None:
		text = HELPER.read_text(encoding="utf-8")
		code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
		self.assertNotRegex(code, r"(?<![A-Za-z_])gh\s+(api|run|pr|issue)\b")
		self.assertIn("gh_api_retry", code)
		self.assertNotIn("${{", text)
		self.assertNotIn("date -d", code)


if __name__ == "__main__":
	unittest.main()
