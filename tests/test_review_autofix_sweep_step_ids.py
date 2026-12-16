#!/usr/bin/env python3
"""Every GH_PAT-spending step of the review sweep carries a readable `id:`.

The gh call counter (`scripts/gh_helpers.sh`, `_gcc_step="${GITHUB_ACTION:-}"`)
keys on `GITHUB_ACTION`, which GitHub sets to the step id, or to a positional
`__run_N` when the step has no id. Sweep run 49182242307 logged
`GH_PAT_STEP_CALLS top=__run_6:128` (128 of 158 calls) and the step behind it
could not be identified (issue #11326). These tests pin the ids, check they
are unique and valid, and check the change added no steps.
"""

from __future__ import annotations

import os
import re
import unittest
from pathlib import Path

try:
	import yaml
except ImportError:  # pragma: no cover - CI installs PyYAML
	yaml = None

REPO_ROOT = Path(__file__).resolve().parent.parent
SWEEP_WF = REPO_ROOT / ".github" / "workflows" / "review_autofix_sweep.yml"

EXPECTED_IDS = {
	"Record GH_PAT budget at sweep start": "sweep_budget_start",
	"Install gh call counter": "sweep_call_counter",
	"Enumerate open PRs and dispatch internal-review.yml": "sweep_enumerate",
	"Backfill non-retryable autofix failure reports": "sweep_nonretryable_backfill",
	"Re-run cancelled CI failed jobs once": "sweep_ci_cancelled_rerun",
	"Ensure the final CI run on reviewed PR heads": "sweep_final_ci",
	"Re-dispatch stale security holds": "sweep_security_holds",
	"Record GH_PAT budget at sweep end": "sweep_budget_end",
}

# The step list as it stood before the ids were added; ids must not add steps.
EXPECTED_STEP_NAMES = [
	"Check out budget helper",
	"Record GH_PAT budget at sweep start",
	"Install gh call counter",
	"Check out trusted CI recovery helper",
	"Provider outage probe and resume",
	"Restore PR head desync idle state",
	"Enumerate open PRs and dispatch internal-review.yml",
	"Save PR head desync idle state",
	"Backfill non-retryable autofix failure reports",
	"Re-run cancelled CI failed jobs once",
	"Ensure the final CI run on reviewed PR heads",
	"Re-dispatch stale security holds",
	"Record GH_PAT budget at sweep end",
]

STEP_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")


if yaml is None and os.environ.get("GITHUB_ACTIONS") == "true":
	# CI installs PyYAML; a silent skip there would drop the contract unnoticed.
	raise RuntimeError("PyYAML required for the review sweep step id contract")


@unittest.skipIf(yaml is None, "PyYAML is not installed")
class ReviewAutofixSweepStepIdsTest(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.text = SWEEP_WF.read_text(encoding="utf-8")
		cls.workflow = yaml.safe_load(cls.text)
		cls.steps = cls.workflow["jobs"]["sweep"]["steps"]

	def test_each_named_step_has_expected_id(self):
		for name, expected in EXPECTED_IDS.items():
			with self.subTest(step=name):
				matches = [s for s in self.steps if s.get("name") == name]
				self.assertEqual(len(matches), 1, f"expected exactly one step named {name!r}")
				self.assertEqual(matches[0].get("id"), expected)

	def test_ids_unique_per_job_and_valid(self):
		for job_name, job in self.workflow["jobs"].items():
			ids = [s["id"] for s in job.get("steps", []) if "id" in s]
			with self.subTest(job=job_name):
				self.assertEqual(len(ids), len(set(ids)), f"duplicate step ids in job {job_name}: {ids}")
				for step_id in ids:
					self.assertRegex(str(step_id), STEP_ID_RE)

	def test_provider_outage_unchanged(self):
		matches = [s for s in self.steps if s.get("name") == "Provider outage probe and resume"]
		self.assertEqual(len(matches), 1)
		self.assertEqual(matches[0].get("id"), "provider_outage")
		self.assertEqual(self.text.count("steps.provider_outage"), 2)

	def test_step_references_resolve(self):
		ids = {s["id"] for s in self.steps if "id" in s}
		for ref in re.findall(r"steps\.([A-Za-z_][A-Za-z0-9_-]*)", self.text):
			with self.subTest(ref=ref):
				self.assertIn(ref, ids)

	def test_no_steps_added_or_reordered(self):
		self.assertEqual([s.get("name") for s in self.steps], EXPECTED_STEP_NAMES)


if __name__ == "__main__":
	unittest.main()
