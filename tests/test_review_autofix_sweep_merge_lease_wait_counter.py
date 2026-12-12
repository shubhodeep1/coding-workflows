#!/usr/bin/env python3
"""The review sweep counts its merge-lease-wait skips on the END line.

Sweep 48797850774 dispatched 1 of 45 candidates and most skips were
`reason=merge_lease_wait`, yet `AUTOFIX_SWEEP_END` carried no count for them
(Refs #11160, issue #11165). Every `AUTOFIX_SWEEP_END` line now ends with
` skipped_merge_lease_wait=<n>`, so earlier fields keep their positions.

The behaviour checks run the sweep step's shell **as extracted from the
shipped workflow file** against a fake `gh`, reusing the helpers of
tests/test_review_autofix_sweep_merge_queued_skip.py.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SWEEP_WF = REPO_ROOT / ".github" / "workflows" / "review_autofix_sweep.yml"
END_FIELD = "skipped_merge_lease_wait=${skipped_merge_lease_wait}"


def _load_merge_queued_helpers():
	"""Load the merge-queued test module under a private name and return only
	its helpers, so pytest never collects its test classes a second time."""
	spec = importlib.util.spec_from_file_location(
		"review_autofix_sweep_merge_lease_wait_helpers",
		Path(__file__).resolve().parent / "test_review_autofix_sweep_merge_queued_skip.py",
	)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module.extract_step_script, module.pr, module.write_fake_gh


extract_step_script, pr, write_fake_gh = _load_merge_queued_helpers()


class SweepMergeLeaseWaitCounterStaticTest(unittest.TestCase):
	def test_counter_is_initialised_before_the_loop(self) -> None:
		script = extract_step_script()
		init_at = script.find("skipped_merge_lease_wait=0\n")
		loop_at = script.find('for row in "${rows[@]}"; do')
		self.assertNotEqual(init_at, -1)
		self.assertNotEqual(loop_at, -1)
		self.assertLess(init_at, loop_at)

	def test_counter_is_incremented_before_the_lease_wait_continue(self) -> None:
		script = extract_step_script()
		skip_at = script.find("reason=merge_lease_wait")
		self.assertNotEqual(skip_at, -1)
		tail = script[skip_at:]
		increment_at = tail.find("skipped_merge_lease_wait=$((skipped_merge_lease_wait + 1))")
		continue_at = tail.find("continue")
		capacity_at = tail.find("ai:claude-capacity-wait")
		self.assertNotEqual(increment_at, -1)
		self.assertNotEqual(continue_at, -1)
		self.assertNotEqual(capacity_at, -1)
		self.assertLess(increment_at, continue_at)
		self.assertLess(continue_at, capacity_at)

	def test_every_end_line_ends_with_the_new_field(self) -> None:
		end_lines = [
			line.strip()
			for line in SWEEP_WF.read_text(encoding="utf-8").splitlines()
			if 'echo "AUTOFIX_SWEEP_END' in line
		]
		self.assertEqual(len(end_lines), 3, end_lines)
		for line in end_lines:
			self.assertTrue(line.endswith(f' {END_FIELD}"'), line)


@unittest.skipUnless(shutil.which("jq"), "jq is required")
class SweepMergeLeaseWaitCounterTest(unittest.TestCase):
	def setUp(self) -> None:
		self.tmp = Path(os.environ.get("TMPDIR", "/tmp")) / f"sweep_mlw_{os.getpid()}_{self._testMethodName}"
		if self.tmp.exists():
			shutil.rmtree(self.tmp)
		self.tmp.mkdir(parents=True)
		self.addCleanup(shutil.rmtree, self.tmp, True)

	def reset_tmp(self) -> None:
		shutil.rmtree(self.tmp)
		self.tmp.mkdir()

	def run_sweep(self, prs: list[dict], **env: str) -> subprocess.CompletedProcess:
		bin_dir = write_fake_gh(self.tmp, prs)
		full_env = {
			"PATH": f"{bin_dir}:{os.environ['PATH']}",
			"RUNNER_TEMP": str(self.tmp),
			"REPOSITORY": "o/r",
			"GH_TOKEN": "x",
			"READ_TOKEN": "x",
			"HEAD_REF_FILTER": "",
			"DRY_RUN": "false",
			"ALLOW_WORKFLOW_EDITS": "true",
			"SWEEP_STALE_QUEUED_MINUTES": "120",
		}
		full_env.update(env)
		return subprocess.run(
			["bash", "-c", extract_step_script()],
			env=full_env, capture_output=True, text=True, cwd=self.tmp,
		)

	def dispatched(self) -> list[str]:
		log = self.tmp / "dispatches.log"
		if not log.exists():
			return []
		return [line.split("pr_number=")[1].split()[0] for line in log.read_text().splitlines()]

	@staticmethod
	def end_line(stdout: str) -> str:
		lines = [line for line in stdout.splitlines() if line.startswith("AUTOFIX_SWEEP_END ")]
		assert len(lines) == 1, lines
		return lines[0]

	def test_lease_wait_skip_is_counted(self) -> None:
		result = self.run_sweep([
			pr(10, "ai/issue-1"),
			pr(11, "ai/issue-2", labels=["ai:merge-lease-wait"]),
		])
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.dispatched(), ["10"])
		self.assertIn("AUTOFIX_SWEEP_SKIP pr=#11 reason=merge_lease_wait", result.stdout)
		end = self.end_line(result.stdout)
		self.assertIn("dispatched=1", end)
		self.assertTrue(end.endswith(" skipped_merge_lease_wait=1"), end)

	def test_switches_off_dispatch_and_count_nothing(self) -> None:
		for name in ("MERGE_TRAIN_ENABLED", "MERGE_LEASE_ENABLED"):
			with self.subTest(switch=name):
				self.reset_tmp()
				result = self.run_sweep([
					pr(10, "ai/issue-1"),
					pr(11, "ai/issue-2", labels=["ai:merge-lease-wait"]),
				], **{name: "false"})
				self.assertEqual(result.returncode, 0, result.stderr)
				self.assertEqual(self.dispatched(), ["10", "11"])
				self.assertTrue(self.end_line(result.stdout).endswith(" skipped_merge_lease_wait=0"))

	def test_custom_wait_label_is_counted(self) -> None:
		result = self.run_sweep(
			[pr(12, "ai/issue-3", labels=["custom:wait"])],
			MERGE_LEASE_WAIT_LABEL="custom:wait",
		)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertEqual(self.dispatched(), [])
		self.assertIn("AUTOFIX_SWEEP_SKIP pr=#12 reason=merge_lease_wait", result.stdout)
		self.assertTrue(self.end_line(result.stdout).endswith(" skipped_merge_lease_wait=1"))

	def test_zero_candidates_report_zero(self) -> None:
		result = self.run_sweep([])
		self.assertEqual(result.returncode, 0, result.stderr)
		end = self.end_line(result.stdout)
		self.assertIn("candidates=0", end)
		self.assertTrue(re.search(r" skipped_merge_lease_wait=0$", end), end)


if __name__ == "__main__":
	unittest.main()
