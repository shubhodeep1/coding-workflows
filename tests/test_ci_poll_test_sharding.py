#!/usr/bin/env python3
"""Tests for the sharded orchestrate-poll steps in CI and release workflows.

The release-gate contract coverage pins `mark-stable.yml` and
`test-and-mark-stable.yml`.

`tests/test_orchestrate_poll_process.py` is CI's critical path: most of
the 307 tests in its post-fast-fail sharded subset spawn the real poller
as a bash subprocess in a throwaway sandbox, so they cost seconds each.
Run sequentially the module took
~35 minutes on a 4-core box, which alone overran the `lint` job's
`timeout-minutes` and left every CI run — on `main` as well as on PRs —
cancelled mid-suite, so the repo had no completing full-test gate.

The step now shards the module across `CI_POLL_TEST_SHARDS` workers, and
since #4707 the `orchestrate-poll` job runs as a matrix: each group first
takes its `NR % total == n` slice of the module, then shards that slice
locally with the same split. Two things have to hold for that to be safe:

  1. the group split and the shard split must each be a true partition,
     and so must their composition — every test runs exactly once, no
     duplicates and no silent drops;
  2. a failing shard must fail the step.

The partition property is what these tests pin hardest: a sharding bug
that drops tests would turn a green CI into a lie.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from scripts.ci_budget_watch import hosted_timeout_minutes  # noqa: E402
sys.path.insert(0, str(REPO_ROOT / "tests"))
# #12414: seven sharding steps source their tails from scripts/ci_*.sh;
# expanded_ci_text() reads ci.yml with those tails inlined again.
from review_autofix_step_scripts import expanded_ci_text  # noqa: E402
# The seven sourced tails by name, so a change to one of them alone selects
# this file (the pre-push gate's text-reference rule), and the set is pinned
# against the `source` lines in raw ci.yml (#12414).
CI_SOURCED_TAIL_SCRIPTS_12414 = (
	"ci_heal_contract_shards.sh",
	"ci_validation_selftest_lanes.sh",
	"ci_promote_cycle_blocked_verdict_shards.sh",
	"ci_promote_cycle_part1_shards.sh",
	"ci_promote_cycle_part2_shards.sh",
	"ci_promote_cycle_part3_shards.sh",
	"ci_promote_cycle_part4_shards.sh",
)
CI_WF = REPO_ROOT / ".github" / "workflows" / "ci.yml"
POLL_MODULE = REPO_ROOT / "tests" / "test_orchestrate_poll_process.py"
# #11952: both ci.yml orchestrate-poll steps call this shard judge instead of
# carrying the loop inline; expand_ci_poll_shard_judge_11952 splices it back in.
CI_POLL_SHARD_JUDGE_SCRIPT_11952 = REPO_ROOT / "scripts" / "ci_poll_shard_judge.sh"
CI_POLL_SHARD_JUDGE_CALL_11952 = 'CI_POLL_SHARD_JUDGE_SHARDS="${shards}" bash scripts/ci_poll_shard_judge.sh'
CI_POLL_SHARD_JUDGE_MARKER_11952 = "# --- shard judge (moved verbatim from ci.yml, #11952) ---\n"

# The release gates carry a port of the same sharded step (no fast-fail
# subset — the shard input is the full module). Release v1.27.0 (run
# 33073743283) was lost to the exact failure mode #3844 fixed in ci.yml:
# the serial module overran `validate-scripts`' `timeout-minutes: 30`,
# the job was cancelled mid-suite, and `validate`/`release` were skipped.
RELEASE_WORKFLOWS = {
	"mark-stable": REPO_ROOT / ".github" / "workflows" / "mark-stable.yml",
	"test-and-mark-stable": REPO_ROOT / ".github" / "workflows" / "test-and-mark-stable.yml",
}

# Pull the awk expression out of the workflow rather than restating it, so a
# change to the split is exercised here instead of silently diverging from a
# constant that only ever agreed with the shipped step at authoring time.
SHARD_AWK_RE = re.compile(
	r"""awk -v n="\$\{shard\}" -v total="\$\{shards\}" '(?P<expr>[^']+)'"""
)
GROUP_AWK_RE = re.compile(
	r"""awk -v n="\$\{poll_group\}" -v total="\$\{poll_groups\}" '(?P<expr>[^']+)'"""
)
POLL_JOB_ID = "orchestrate-poll"
# #9916: the repository owner raised the poll job's limit from 20 to 30
# minutes after shards were cancelled at the 20-minute cap on 2026-11-21.
POLL_JOB_TIMEOUT_MINUTES = 30
# #10400: the repository owner raised tests-heal-plan-and-validation's limit
# from 20 to 30 minutes after it took 18m08s of 20 (run 46343350862).
HEAL_JOB_TIMEOUT_MINUTES_10400 = 30
# #10459: the repository owner raised tests-system-python's limit from 20 to
# 30 minutes after leg 7 was cancelled at 20 with no test failure (run 46597811875).
SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459 = 30
SINGLE_FILE_MODULES_STEP = "Orchestrate poll single-file module tests"
SINGLE_FILE_MODULES = (
	"tests/test_orchestrate_poll_noop_suspicious_recovery.py",
	"tests/test_state_snapshot.py",
	"tests/test_run_substate_ledger.py",
)


def load_lint_job() -> dict:
	"""The aggregate `lint` job (it needs every other CI job since #4707)."""
	return yaml.safe_load(expanded_ci_text())["jobs"]["lint"]


def load_poll_job() -> dict:
	return yaml.safe_load(expanded_ci_text())["jobs"][POLL_JOB_ID]


def expand_ci_poll_shard_judge_11952(step: dict) -> dict:
	"""Return `step` with its shard-judge call replaced by the script's judge (#11952).

	The ci.yml counterpart of `expanded_review_autofix_text()`: the judge loop
	moved to scripts/ci_poll_shard_judge.sh, so the step's run text gets the
	script text after its marker line back in place of the one-line call,
	keeping the ordering and judge assertions below meaningful. Steps without
	the call come back unchanged.
	"""
	run = step.get("run")
	if not isinstance(run, str) or CI_POLL_SHARD_JUDGE_CALL_11952 not in run:
		return step
	script = CI_POLL_SHARD_JUDGE_SCRIPT_11952.read_text(encoding="utf-8")
	if CI_POLL_SHARD_JUDGE_MARKER_11952 not in script:
		raise AssertionError(f"{CI_POLL_SHARD_JUDGE_SCRIPT_11952} lost its judge marker line")
	judge = script.split(CI_POLL_SHARD_JUDGE_MARKER_11952, 1)[1].rstrip("\n")
	expanded = dict(step)
	expanded["run"] = run.replace(CI_POLL_SHARD_JUDGE_CALL_11952, judge)
	return expanded


def poll_job_step(step_name: str) -> dict:
	for step in load_poll_job()["steps"]:
		if step.get("name") == step_name:
			return expand_ci_poll_shard_judge_11952(step)
	raise AssertionError(f"{step_name!r} step not found in the ci.yml {POLL_JOB_ID} job")


def ci_workflow_step_10662(step_name: str) -> dict:
	"""The one ci.yml step with this name, in whichever job owns it (#10662)."""
	jobs = yaml.safe_load(expanded_ci_text())["jobs"]
	matches = [step for job in jobs.values() for step in job.get("steps", []) if step.get("name") == step_name]
	if len(matches) != 1:
		raise AssertionError(f"{step_name!r} step found {len(matches)} times in ci.yml; expected once")
	return expand_ci_poll_shard_judge_11952(matches[0])


def poll_step() -> dict:
	for step in load_poll_job()["steps"]:
		if step.get("name") == "Orchestrate poll process unit tests":
			return expand_ci_poll_shard_judge_11952(step)
	raise AssertionError("orchestrate-poll step not found in ci.yml")


def _poll_hosted_max_parallel(expression) -> int:
	"""Return the hosted `max-parallel` of the orchestrate-poll matrix.

	Issue #11868: the value is an expression whose droplet arm starts all 5
	groups in a routed final CI or routed integration-branch push; the hosted
	fallback keeps the #10927 cap.
	"""
	text = str(expression)
	if "inputs.self_hosted == 'true')" not in text or "startsWith(github.ref, 'refs/heads/orchestrator/project-'))) && '5')" not in text:
		raise AssertionError(f"orchestrate-poll max-parallel lacks the droplet arm: {text!r}")
	match = re.search(r"\|\| '(\d+)'\) }}$", text)
	if match is None:
		raise AssertionError(f"orchestrate-poll max-parallel lacks a hosted fallback: {text!r}")
	return int(match.group(1))


def poll_group_count() -> int:
	return len(load_poll_job()["strategy"]["matrix"]["poll-group"])


def shard_awk_expression() -> str:
	match = SHARD_AWK_RE.search(poll_step()["run"])
	if match is None:
		raise AssertionError("could not locate the shard-split awk expression in ci.yml")
	return match.group("expr").strip()


def group_awk_expression() -> str:
	match = GROUP_AWK_RE.search(poll_step()["run"])
	if match is None:
		raise AssertionError("could not locate the group-split awk expression in ci.yml")
	return match.group("expr").strip()


POLL_SUBSETS_SCRIPT_11155 = REPO_ROOT / "scripts" / "ci_poll_test_subsets.py"


def load_poll_subsets_script_11155():
	"""Import scripts/ci_poll_test_subsets.py (#11155) without touching sys.path."""
	import importlib.util

	spec = importlib.util.spec_from_file_location("ci_poll_test_subsets_11155", POLL_SUBSETS_SCRIPT_11155)
	if spec is None or spec.loader is None:
		raise AssertionError(f"cannot load {POLL_SUBSETS_SCRIPT_11155}")
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


class ShardPartitionTest(unittest.TestCase):
	"""The awk split must lose nothing and duplicate nothing."""

	def shard(self, lines: list[str], total: int, n: int, expression: str | None = None) -> list[str]:
		result = subprocess.run(
			["awk", "-v", f"n={n}", "-v", f"total={total}", expression or shard_awk_expression()],
			input="\n".join(lines) + "\n",
			capture_output=True,
			text=True,
			check=True,
		)
		return [line for line in result.stdout.splitlines() if line]

	def assert_partition(self, count: int, total: int) -> None:
		lines = [f"test_case_{i:04d}" for i in range(count)]
		collected: list[str] = []
		for n in range(total):
			collected.extend(self.shard(lines, total, n))
		self.assertCountEqual(collected, lines, f"count={count} shards={total}")
		self.assertEqual(len(collected), len(set(collected)), "a test ran in more than one shard")

	def assert_two_level_partition(self, count: int, groups: int, shards: int) -> None:
		"""Group split, then the shard split inside each group, as ci.yml runs them."""
		lines = [f"test_case_{i:04d}" for i in range(count)]
		collected: list[str] = []
		for group in range(groups):
			group_lines = self.shard(lines, groups, group, group_awk_expression())
			for n in range(shards):
				collected.extend(self.shard(group_lines, shards, n))
		self.assertCountEqual(collected, lines, f"count={count} groups={groups} shards={shards}")
		self.assertEqual(len(collected), len(set(collected)), "a test ran in more than one group or shard")

	def test_partition_holds_across_shard_counts(self) -> None:
		for total in (1, 2, 3, 4, 5, 8):
			with self.subTest(shards=total):
				self.assert_partition(307, total)

	def test_two_level_partition_holds_across_group_and_shard_counts(self) -> None:
		for groups in (1, 4, 5):
			for shards in (1, 4):
				with self.subTest(groups=groups, shards=shards):
					self.assert_two_level_partition(307, groups, shards)

	def test_partition_holds_when_tests_are_fewer_than_shards(self) -> None:
		for count in (0, 1, 2, 3):
			with self.subTest(tests=count):
				self.assert_partition(count, 4)

	def test_partition_holds_for_the_real_module_size(self) -> None:
		"""Guard the live test count, not a made-up one.

		Since #11155 the fast-fail and offload selection lives in
		scripts/ci_poll_test_subsets.py (the Derive step calls it), so the
		prefix comes from that script instead of the ci.yml step text, and the
		group split covers the post-offload remaining list.
		"""
		subsets = load_poll_subsets_script_11155()
		names = subsets.collect_test_names(POLL_MODULE)
		fast_fail_prefix = subsets.FAST_FAIL_PREFIX
		fast_fail_names = [name for name in names if name.startswith(fast_fail_prefix)]
		self.assertGreater(len(fast_fail_names), 0, "fast-fail subset unexpectedly empty")
		_fast_fail, remaining_names, _offload = subsets.select_subsets(names)
		self.assertGreater(
			len(remaining_names), 100, "poll subset unexpectedly small; re-check the sharding math"
		)
		self.assert_partition(len(remaining_names), 4)
		self.assert_two_level_partition(len(remaining_names), poll_group_count(), 4)


def run_shard_judge(step_run: str, shard_files: dict[int, dict[str, str]], shards: int = 4) -> subprocess.CompletedProcess:
	"""Run the step's shard judgment loop in bash against fake shard files.

	`shard_files` maps a shard index to the files it left behind (`txt`,
	`log`, `rc`: file contents; a missing key means no file). The loop is
	cut from the shipped step text and pointed at a temp dir, so the test
	exercises the real shell, not a restatement of it.
	"""
	start = step_run.index("shard_failures=0")
	tally_error = step_run.index("orchestrate-poll shard(s) failed.", start)
	end = step_run.index("\nfi\n", tally_error) + len("\nfi\n")
	with tempfile.TemporaryDirectory(prefix="test_shard_judge_") as shard_dir:
		for shard, files in shard_files.items():
			for suffix, content in files.items():
				Path(shard_dir, f"poll_shard_{shard}.{suffix}").write_text(content, encoding="utf-8")
		for shard in range(shards):
			Path(shard_dir, f"poll_shard_{shard}.txt").touch()
		script = step_run[start:end].replace("/tmp/poll_shard_", f"{shard_dir}/poll_shard_")
		return subprocess.run(
			["bash", "-c", f"set -euo pipefail\nshards={shards}\n{script}"],
			capture_output=True,
			text=True,
			check=False,
		)


class PollStepContractTest(unittest.TestCase):
	def setUp(self) -> None:
		self.step = poll_step()
		self.run = self.step["run"]

	def test_shard_count_is_configurable_with_a_default(self) -> None:
		self.assertEqual(
			self.step["env"]["CI_POLL_TEST_SHARDS"],
			"${{ vars.CI_POLL_TEST_SHARDS || '4' }}",
		)

	def test_step_uses_a_locatable_partition_expression(self) -> None:
		"""The partition tests above are only meaningful if this resolves."""
		self.assertEqual(shard_awk_expression(), "NR % total == n")
		self.assertEqual(group_awk_expression(), "NR % total == n")

	def test_group_index_and_count_come_from_the_matrix(self) -> None:
		self.assertEqual(self.step["env"]["CI_POLL_TEST_GROUP_INDEX"], "${{ strategy.job-index }}")
		self.assertEqual(self.step["env"]["CI_POLL_TEST_GROUP_COUNT"], "${{ strategy.job-total }}")
		self.assertEqual(load_poll_job()["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])
		self.assertIs(load_poll_job()["strategy"]["fail-fast"], False)

	def test_shards_read_the_group_slice_not_the_whole_subset(self) -> None:
		group_split = self.run.index("/tmp/orchestrate_poll_group_tests.txt")
		shard_split = self.run.index('awk -v n="${shard}"')
		self.assertLess(group_split, shard_split)
		shard_loop = self.run[shard_split:]
		self.assertIn("/tmp/orchestrate_poll_group_tests.txt", shard_loop)
		self.assertNotIn("/tmp/orchestrate_poll_remaining_tests.txt", shard_loop)

	def test_invalid_group_fails_instead_of_dropping_tests(self) -> None:
		self.assertIn("Invalid orchestrate-poll group", self.run)
		guard = self.run.index("Invalid orchestrate-poll group")
		self.assertLess(guard, self.run.index("/tmp/orchestrate_poll_group_tests.txt"))

	def test_fast_fail_subset_runs_in_group_zero_only(self) -> None:
		"""The fast-fail subset runs once per CI run: in group 0 until #11196, now on tests-system-python leg 4."""
		fast_fail_name = "Orchestrate poll implementation-failed regression fast-fail"
		jobs = yaml.safe_load(expanded_ci_text())["jobs"]
		owners = [
			(job_id, step)
			for job_id, job in jobs.items()
			for step in job.get("steps", [])
			if step.get("name") == fast_fail_name
		]
		self.assertEqual([job_id for job_id, _step in owners], ["tests-system-python"])
		self.assertEqual(owners[0][1]["if"], "strategy.job-index == 4")
		self.assertNotIn(fast_fail_name, [step.get("name") for step in load_poll_job()["steps"]])

	def test_missing_partition_expression_has_clear_failure(self) -> None:
		with mock.patch(f"{__name__}.SHARD_AWK_RE") as missing_expression_pattern:
			missing_expression_pattern.search.return_value = None
			with self.assertRaisesRegex(AssertionError, "could not locate the shard-split awk expression"):
				shard_awk_expression()

	def test_a_failing_shard_fails_the_step(self) -> None:
		self.assertIn("shard_failures=$((shard_failures + 1))", self.run)
		self.assertIn("exit 1", self.run)

	def test_missing_exit_code_is_treated_as_failure(self) -> None:
		"""A subshell that dies before recording an rc must not pass silently."""
		self.assertIn('|| echo 1', self.run)
		self.assertIn("''|*[!0-9]*) shard_rc=1 ;;", self.run)

	def test_failing_test_summary_precedes_the_tally_and_exit(self) -> None:
		"""#6888: the failing tests are named after the loop, then the gate fails."""
		summary = self.run.index("orchestrate-poll failing test:")
		tally = self.run.index("orchestrate-poll shard(s) failed.")
		self.assertLess(self.run.index('wait "${shard_pid}"'), summary)
		self.assertLess(summary, tally)
		self.assertLess(tally, self.run.index("exit 1", tally))

	def test_every_shard_is_reaped_before_any_is_judged(self) -> None:
		reap = self.run.index('wait "${shard_pid}"')
		judge = self.run.index("shard_failures=0")
		self.assertLess(reap, judge, "shards must all be waited on before failures are tallied")

	def test_non_numeric_shard_count_falls_back_to_sequential(self) -> None:
		self.assertIn("shards=1", self.run)
		self.assertIn("is not a positive integer", self.run)

	def test_failure_summary_prints_after_the_loop_and_before_exit(self) -> None:
		"""Failing test names must reach the log tail, outside every ::group:: (#6889)."""
		judge = self.run.index("shard_failures=0")
		loop_end = self.run.index("\ndone\n", judge)
		summary_print = self.run.index('echo "::error::${shard_failure_summary}"')
		tally = self.run.index("orchestrate-poll shard(s) failed.")
		exit_line = self.run.index("exit 1", tally)
		self.assertLess(loop_end, summary_print)
		self.assertLess(summary_print, tally)
		self.assertLess(summary_print, exit_line)
		self.assertIn("shard_failure_summaries=()", self.run)
		self.assertIn("grep -a -E '^  FAIL  [A-Za-z0-9_]+:'", self.run)
		self.assertNotIn(" rg ", self.run)

	def test_the_three_single_file_modules_still_run(self) -> None:
		"""They run once, in their own step (group 1 from #8080, group 3 from #8396; kept there in #8472; tests-system-python leg 3 since #10662), not in the sharded step."""
		single_file_run = ci_workflow_step_10662(SINGLE_FILE_MODULES_STEP)["run"]
		positions = []
		for module in SINGLE_FILE_MODULES:
			with self.subTest(module=module):
				self.assertNotIn(module, self.run)
				self.assertEqual(single_file_run.count(module), 1)
				self.assertTrue((REPO_ROOT / module).is_file(), module)
			positions.append(single_file_run.index(module))
		self.assertEqual(positions, sorted(positions), "single-file modules keep their order")
		self.assertNotIn('if [ "${poll_group}" -eq 0 ]; then', self.run)

	def test_no_group_zero_step_names_the_single_file_modules(self) -> None:
		for step in load_poll_job()["steps"]:
			if str(step.get("if", "")) != "strategy.job-index == 0":
				continue
			for module in SINGLE_FILE_MODULES:
				with self.subTest(step=step.get("name"), module=module):
					self.assertNotIn(module, step.get("run", ""))

	def test_no_group_one_step_names_the_single_file_modules(self) -> None:
		"""#8396 moved them out of group 1; no group-1 step may run them again."""
		for step in load_poll_job()["steps"]:
			if str(step.get("if", "")) != "strategy.job-index == 1":
				continue
			for module in SINGLE_FILE_MODULES:
				with self.subTest(step=step.get("name"), module=module):
					self.assertNotIn(module, step.get("run", ""))

	def test_only_the_single_file_step_names_the_single_file_modules(self) -> None:
		"""No other ci.yml step, in any job or group, runs them a second time."""
		jobs = yaml.safe_load(expanded_ci_text())["jobs"]
		for job_id, job in jobs.items():
			for step in job.get("steps", []):
				# #10662 moved the single-file step to tests-system-python.
				if job_id == SYSTEM_PYTHON_JOB_ID_10587 and step.get("name") == SINGLE_FILE_MODULES_STEP:
					continue
				for module in SINGLE_FILE_MODULES:
					with self.subTest(job=job_id, step=step.get("name"), module=module):
						self.assertNotIn(module, step.get("run", ""))


class JobBudgetTest(unittest.TestCase):
	def test_poll_job_has_headroom_over_the_sharded_runtime(self) -> None:
		# About 5 minutes per group measured (#4707); shards reached 15-20
		# minutes by 2026-11-21 and were cancelled at 20, so #9916 raised it to 30.
		self.assertEqual(hosted_timeout_minutes(load_poll_job()["timeout-minutes"]), POLL_JOB_TIMEOUT_MINUTES)

	def test_lint_aggregate_job_only_reads_results(self) -> None:
		self.assertEqual(load_lint_job()["timeout-minutes"], 5)

	def test_e2e_smoke_job_has_headroom_for_all_phase_budgets(self) -> None:
		e2e_smoke_job = yaml.safe_load(
			RELEASE_WORKFLOWS["test-and-mark-stable"].read_text(encoding="utf-8")
		)["jobs"]["e2e-smoke-test"]
		self.assertEqual(
			e2e_smoke_job["timeout-minutes"],
			e2e_smoke_job["env"]["E2E_JOB_TIMEOUT_MINUTES"],
		)


def load_release_validate_scripts_job(workflow_path: Path) -> dict:
	return yaml.safe_load(workflow_path.read_text(encoding="utf-8"))["jobs"]["validate-scripts"]


def release_poll_step(workflow_path: Path) -> dict:
	for step in load_release_validate_scripts_job(workflow_path)["steps"]:
		if step.get("name") == "Orchestrate poll process unit tests":
			return step
	raise AssertionError(f"orchestrate-poll shard step not found in {workflow_path.name}")


def release_unit_tests_step(workflow_path: Path) -> dict:
	for step in load_release_validate_scripts_job(workflow_path)["steps"]:
		if step.get("name") == "Unit tests":
			return step
	raise AssertionError(f"Unit tests step not found in {workflow_path.name}")


def release_shard_awk_expression(workflow_path: Path) -> str:
	match = SHARD_AWK_RE.search(release_poll_step(workflow_path)["run"])
	if match is None:
		raise AssertionError(
			f"could not locate the shard-split awk expression in {workflow_path.name}"
		)
	return match.group("expr").strip()


class ReleaseValidateScriptsShardContractTest(unittest.TestCase):
	"""The release gates' port of the sharded step must not drift from ci.yml.

	`mark-stable.yml` and `test-and-mark-stable.yml` each run the module in
	their `validate-scripts` job. The port duplicates the awk split, so this
	class pins the same properties `PollStepContractTest` pins for ci.yml —
	a divergence here would reintroduce the silent-drop risk in the release
	path only, where it is least visible.
	"""

	def test_partition_expression_matches_the_verified_split(self) -> None:
		for workflow_name, workflow_path in RELEASE_WORKFLOWS.items():
			with self.subTest(workflow=workflow_name):
				self.assertEqual(release_shard_awk_expression(workflow_path), "NR % total == n")

	def test_shard_count_is_configurable_with_the_same_default(self) -> None:
		for workflow_name, workflow_path in RELEASE_WORKFLOWS.items():
			with self.subTest(workflow=workflow_name):
				self.assertEqual(
					release_poll_step(workflow_path)["env"]["CI_POLL_TEST_SHARDS"],
					"${{ vars.CI_POLL_TEST_SHARDS || '4' }}",
				)

	def test_a_failing_shard_fails_the_step(self) -> None:
		for workflow_name, workflow_path in RELEASE_WORKFLOWS.items():
			with self.subTest(workflow=workflow_name):
				step_run = release_poll_step(workflow_path)["run"]
				self.assertIn("shard_failures=$((shard_failures + 1))", step_run)
				self.assertIn("exit 1", step_run)

	def test_missing_exit_code_is_treated_as_failure(self) -> None:
		for workflow_name, workflow_path in RELEASE_WORKFLOWS.items():
			with self.subTest(workflow=workflow_name):
				step_run = release_poll_step(workflow_path)["run"]
				self.assertIn("|| echo 1", step_run)
				self.assertIn("''|*[!0-9]*) shard_rc=1 ;;", step_run)

	def test_every_shard_is_reaped_before_any_is_judged(self) -> None:
		for workflow_name, workflow_path in RELEASE_WORKFLOWS.items():
			with self.subTest(workflow=workflow_name):
				step_run = release_poll_step(workflow_path)["run"]
				self.assertLess(
					step_run.index('wait "${shard_pid}"'),
					step_run.index("shard_failures=0"),
					"shards must all be waited on before failures are tallied",
				)

	def test_non_numeric_shard_count_falls_back_to_sequential(self) -> None:
		for workflow_name, workflow_path in RELEASE_WORKFLOWS.items():
			with self.subTest(workflow=workflow_name):
				step_run = release_poll_step(workflow_path)["run"]
				self.assertIn("shards=1", step_run)
				self.assertIn("is not a positive integer", step_run)

	def test_shard_input_is_the_full_module_derived_in_step(self) -> None:
		"""No fast-fail split in the release gates: derive + shard the whole module."""
		for workflow_name, workflow_path in RELEASE_WORKFLOWS.items():
			with self.subTest(workflow=workflow_name):
				step_run = release_poll_step(workflow_path)["run"]
				self.assertIn("/tmp/orchestrate_poll_all_tests.txt", step_run)
				self.assertIn('node.name.startswith("test_")', step_run)

	def test_partition_guard_runs_before_the_shards(self) -> None:
		for workflow_name, workflow_path in RELEASE_WORKFLOWS.items():
			with self.subTest(workflow=workflow_name):
				step_run = release_poll_step(workflow_path)["run"]
				guard_invocation_match = re.search(
					r"(?m)^[ \t]*PYTHONDONTWRITEBYTECODE=1 python3 tests/test_ci_poll_test_sharding\.py$",
					step_run,
				)
				self.assertIsNotNone(guard_invocation_match)
				self.assertLess(
					guard_invocation_match.start(),
					step_run.index("/tmp/orchestrate_poll_all_tests.txt"),
					"the partition-contract guard must run before sharding",
				)

	def test_serial_invocation_is_gone_from_the_unit_tests_step(self) -> None:
		"""The module must run exactly once — in the sharded step."""
		for workflow_name, workflow_path in RELEASE_WORKFLOWS.items():
			with self.subTest(workflow=workflow_name):
				self.assertNotIn(
					"test_orchestrate_poll_process.py",
					release_unit_tests_step(workflow_path)["run"],
				)
		# #11674: test-and-mark-stable's "Unit tests" command list lives in the
		# leg script, so check that list too.
		self.assertIn(
			"scripts/release_gate_validate_scripts_leg.sh",
			release_unit_tests_step(RELEASE_WORKFLOWS["test-and-mark-stable"])["run"],
		)
		listing = subprocess.run(
			["bash", str(RELEASE_UNIT_TESTS_LEG_SCRIPT_11674), "list"],
			capture_output=True, text=True, check=False, cwd=str(REPO_ROOT),
		)
		self.assertEqual(listing.returncode, 0, listing.stderr)
		self.assertTrue(listing.stdout.strip())
		self.assertNotIn("test_orchestrate_poll_process.py", listing.stdout)

	def test_validate_scripts_job_has_headroom_over_the_sharded_runtime(self) -> None:
		# test-and-mark-stable run 45567683554 (2026-11-25) was cancelled at
		# exactly 90 minutes partway through "Unit tests", so the serial job's
		# budget is at least 135 (#9838, Refs #10303). mark-stable.yml still
		# runs that serial job and keeps at least 135 minutes. #11674 split
		# test-and-mark-stable's job into 11 legs of 25 minutes or less, so its
		# limit is 45: the longest leg plus at least 25% headroom. #12880 raised
		# that to 14 legs (8 orchestrate-poll) and kept the limit at 45.
		self.assertGreaterEqual(
			load_release_validate_scripts_job(RELEASE_WORKFLOWS["mark-stable"])["timeout-minutes"], 135
		)
		self.assertEqual(
			load_release_validate_scripts_job(RELEASE_WORKFLOWS["test-and-mark-stable"])["timeout-minutes"],
			RELEASE_GATE_VALIDATE_SCRIPTS_TIMEOUT_11674,
		)


RELEASE_UNIT_TESTS_LEG_SCRIPT_11674 = REPO_ROOT / "scripts" / "release_gate_validate_scripts_leg.sh"
RELEASE_GATE_VALIDATE_SCRIPTS_TIMEOUT_11674 = 45
# #12880: 5 -> 8
RELEASE_GATE_POLL_GROUPS_11674 = 8


class ReleaseGatePollGroupSplitTest(unittest.TestCase):
	"""test-and-mark-stable runs the module in 8 orchestrate-poll legs (#11674, #12880).

	Each leg takes its `NR % total == n` group of the full module, as ci.yml's
	orchestrate-poll matrix does, then shards that group locally.
	mark-stable.yml stays serial and has no group split.
	"""

	def setUp(self) -> None:
		self.workflow_path = RELEASE_WORKFLOWS["test-and-mark-stable"]
		self.step = release_poll_step(self.workflow_path)
		self.run = self.step["run"]

	def test_group_split_uses_the_verified_expression(self) -> None:
		match = GROUP_AWK_RE.search(self.run)
		self.assertIsNotNone(match)
		self.assertEqual(match.group("expr").strip(), "NR % total == n")
		self.assertIsNone(GROUP_AWK_RE.search(release_poll_step(RELEASE_WORKFLOWS["mark-stable"])["run"]))

	def test_group_index_and_count_come_from_the_matrix(self) -> None:
		env = self.step["env"]
		self.assertEqual(env["CI_POLL_TEST_GROUP_INDEX"], "${{ matrix.index }}")
		self.assertEqual(str(env["CI_POLL_TEST_GROUP_COUNT"]), str(RELEASE_GATE_POLL_GROUPS_11674))
		include = load_release_validate_scripts_job(self.workflow_path)["strategy"]["matrix"]["include"]
		indices = sorted(entry["index"] for entry in include if entry["leg"] == "orchestrate-poll")
		self.assertEqual(indices, list(range(RELEASE_GATE_POLL_GROUPS_11674)))

	def test_invalid_group_fails(self) -> None:
		self.assertIn("::error::Invalid orchestrate-poll group '${poll_group}' of '${poll_groups}'.", self.run)
		start = self.run.index('poll_group="${CI_POLL_TEST_GROUP_INDEX:-0}"')
		end = self.run.index("\nfi\n", start) + len("\nfi\n")
		snippet = self.run[start:end]
		for index, count, rc in (("0", "5", 0), ("4", "5", 0), ("5", "5", 1), ("-1", "5", 1), ("x", "5", 1), ("0", "0", 1), ("7", "8", 0), ("8", "8", 1)):
			with self.subTest(index=index, count=count):
				result = subprocess.run(
					["bash", "-c", f"set -euo pipefail\nCI_POLL_TEST_GROUP_INDEX='{index}'\nCI_POLL_TEST_GROUP_COUNT='{count}'\n{snippet}"],
					capture_output=True, text=True, check=False,
				)
				self.assertEqual(result.returncode, rc, result.stdout + result.stderr)

	def test_empty_group_fails_before_the_shards(self) -> None:
		empty_check = self.run.index("has no tests")
		self.assertLess(self.run.index("/tmp/orchestrate_poll_all_tests.txt > /tmp/orchestrate_poll_group_tests.txt"), empty_check)
		self.assertLess(empty_check, self.run.index("shard_pids=()"))
		self.assertIn("[ ! -s /tmp/orchestrate_poll_group_tests.txt ]", self.run)

	def test_shards_read_the_group_file(self) -> None:
		shard_loop = self.run[self.run.index("shard_pids=()"):self.run.index('wait "${shard_pid}"')]
		self.assertIn("/tmp/orchestrate_poll_group_tests.txt", shard_loop)
		self.assertNotIn("/tmp/orchestrate_poll_all_tests.txt", shard_loop)

	def test_groups_and_shards_partition_the_module(self) -> None:
		tests = [f"test_{n:04d}" for n in range(317)]
		seen: list[str] = []
		for group in range(RELEASE_GATE_POLL_GROUPS_11674):
			group_tests = [name for n, name in enumerate(tests, 1) if n % RELEASE_GATE_POLL_GROUPS_11674 == group]
			self.assertTrue(group_tests)
			for shard in range(4):
				seen.extend(name for n, name in enumerate(group_tests, 1) if n % 4 == shard)
		self.assertEqual(sorted(seen), tests)


class ShardJudgeTest(unittest.TestCase):
	"""A shard that had tests but left no log must fail the step (#4884 review round 2).

	The judgment loop used to `continue` past any shard without a log, so a
	shard whose subshell died before its runner started was never counted
	and the step could pass on a partial run. Empty shards (more workers
	than tests) still have nothing to judge and are skipped.
	"""

	def step_runs(self) -> dict[str, str]:
		runs = {"ci": poll_step()["run"]}
		for workflow_name, workflow_path in RELEASE_WORKFLOWS.items():
			runs[workflow_name] = release_poll_step(workflow_path)["run"]
		return runs

	def test_all_shards_green_passes(self) -> None:
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				result = run_shard_judge(
					step_run,
					{n: {"txt": f"test_{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(4)},
				)
				self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

	def test_all_shards_green_prints_no_failure_summary(self) -> None:
		result = run_shard_judge(
			poll_step()["run"],
			{n: {"txt": f"test_{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(4)},
		)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertNotIn("failed tests:", result.stdout)

	def test_failure_summary_names_the_failing_test_in_the_tail(self) -> None:
		"""Summary lines are ci.yml-only; the release gates keep the old loop (#6889 D2)."""
		shard_files = {n: {"txt": f"test_{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(4)}
		shard_files[1] = {
			"txt": "test_a\ntest_b\n",
			"log": "  PASS  test_a\n  FAIL  test_b: boom\n2 passed, 1 failed, 3 total\n",
			"rc": "1\n",
		}
		result = run_shard_judge(poll_step()["run"], shard_files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		summary = "::error::orchestrate-poll shard 1 exit 1 failed tests: test_b\n"
		self.assertIn(summary, result.stdout)
		self.assertLess(result.stdout.rindex("::endgroup::"), result.stdout.index(summary))
		self.assertLess(
			result.stdout.index(summary),
			result.stdout.index("1 orchestrate-poll shard(s) failed."),
		)

	def test_failure_summary_without_fail_lines_reports_process_failure(self) -> None:
		shard_files = {n: {"txt": f"test_{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(4)}
		shard_files[0] = {"txt": "test_0\n", "log": "Traceback: boom\n", "rc": "2\n"}
		result = run_shard_judge(poll_step()["run"], shard_files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn(
			"::error::orchestrate-poll shard 0 exit 2 failed tests: no FAIL lines (process failure)",
			result.stdout,
		)

	def test_failure_summary_for_a_shard_without_log(self) -> None:
		shard_files = {n: {"txt": f"test_{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(4)}
		shard_files[3] = {"txt": "test_3\n"}
		result = run_shard_judge(poll_step()["run"], shard_files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn(
			"::error::orchestrate-poll shard 3 exit none failed tests: no log (tests did not run)",
			result.stdout,
		)

	def test_failure_summary_caps_names_at_twenty(self) -> None:
		fail_lines = "".join(f"  FAIL  test_case_{i:02d}: boom\n" for i in range(25))
		shard_files = {n: {"txt": f"test_{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(4)}
		shard_files[2] = {"txt": "test_2\n", "log": fail_lines, "rc": "1\n"}
		result = run_shard_judge(poll_step()["run"], shard_files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		expected_names = ", ".join(f"test_case_{i:02d}" for i in range(20))
		self.assertIn(
			f"::error::orchestrate-poll shard 2 exit 1 failed tests: {expected_names} (+5 more)\n",
			result.stdout,
		)

	def test_failure_summary_never_echoes_failure_text(self) -> None:
		shard_files = {n: {"txt": f"test_{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(4)}
		shard_files[1] = {
			"txt": "test_1\n",
			"log": "  FAIL  test_x: ::warning::forged ::add-mask::x\n  FAIL  bad-name!: oops\n",
			"rc": "1\n",
		}
		result = run_shard_judge(poll_step()["run"], shard_files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		summary_lines = [line for line in result.stdout.splitlines() if "failed tests:" in line]
		self.assertEqual(summary_lines, ["::error::orchestrate-poll shard 1 exit 1 failed tests: test_x"])

	def test_shard_with_tests_but_no_log_fails(self) -> None:
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				shard_files = {n: {"txt": f"test_{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(4)}
				shard_files[2] = {"txt": "test_2\n"}
				result = run_shard_judge(step_run, shard_files)
				self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
				self.assertIn("orchestrate-poll shard 2 produced no log", result.stdout)
				self.assertIn("1 orchestrate-poll shard(s) failed.", result.stdout)

	def test_empty_shard_without_log_is_skipped(self) -> None:
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				shard_files = {n: {"txt": f"test_{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(3)}
				result = run_shard_judge(step_run, shard_files)
				self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
				self.assertNotIn("produced no log", result.stdout)

	def test_shard_with_log_but_no_rc_still_fails(self) -> None:
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				shard_files = {n: {"txt": f"test_{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(4)}
				shard_files[1] = {"txt": "test_1\n", "log": "partial\n"}
				result = run_shard_judge(step_run, shard_files)
				self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
				self.assertIn("orchestrate-poll shard 1 failed (exit 1)", result.stdout)
				self.assertIn("::error::orchestrate-poll shard 1 had no FAIL line", result.stdout)
				self.assertIn("orchestrate-poll shard 1 | partial", result.stdout)

	def green_shards(self) -> dict[int, dict[str, str]]:
		return {n: {"txt": f"test_{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(4)}

	def test_failed_shard_annotates_its_fail_lines(self) -> None:
		"""A failing shard names its failing tests in ::error:: annotations (#6885)."""
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				shard_files = self.green_shards()
				shard_files[1] = {
					"txt": "test_a\ntest_b\n",
					"log": "  PASS  test_a\n  FAIL  test_b: boom 100%\n1 passed, 1 failed, 2 total\n",
					"rc": "1\n",
				}
				result = run_shard_judge(step_run, shard_files)
				self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
				self.assertIn("::error::orchestrate-poll shard 1: FAIL  test_b: boom 100%25\n", result.stdout)
				self.assertNotIn("::error::orchestrate-poll shard 1: PASS", result.stdout)
				self.assertNotIn("had no FAIL line", result.stdout)
				self.assertIn("1 orchestrate-poll shard(s) failed.", result.stdout)

	def test_fail_lines_must_start_with_the_runner_prefix(self) -> None:
		"""Assertion text that merely mentions FAIL is not a runner FAIL line."""
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				shard_files = self.green_shards()
				shard_files[1] = {"txt": "test_a\n", "log": "expected FAIL  marker\nboom\n", "rc": "1\n"}
				result = run_shard_judge(step_run, shard_files)
				self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
				self.assertNotIn("::error::orchestrate-poll shard 1: ", result.stdout)
				self.assertIn("::error::orchestrate-poll shard 1 had no FAIL line", result.stdout)

	def test_failed_shard_without_fail_line_prints_log_tail(self) -> None:
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				log_lines = [f"line {i:02d}" for i in range(1, 31)]
				log_lines[24] = "::warning::injected from the log"
				shard_files = self.green_shards()
				shard_files[1] = {"txt": "test_a\n", "log": "\n".join(log_lines) + "\n", "rc": "137\n"}
				result = run_shard_judge(step_run, shard_files)
				self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
				self.assertIn("orchestrate-poll shard 1 failed (exit 137)", result.stdout)
				self.assertIn("::error::orchestrate-poll shard 1 had no FAIL line; last log lines follow", result.stdout)
				tail_lines = [
					line for line in result.stdout.splitlines() if line.startswith("orchestrate-poll shard 1 | ")
				]
				self.assertEqual(
					tail_lines,
					[f"orchestrate-poll shard 1 | {line}" for line in log_lines[10:]],
				)
				self.assertNotIn("orchestrate-poll shard 1 | line 10", result.stdout)
				# The raw log line appears once, from the existing ::group:: cat;
				# the tail copy carries the fixed prefix.
				raw_warning_lines = [
					line for line in result.stdout.splitlines() if line.startswith("::warning::")
				]
				self.assertEqual(raw_warning_lines, ["::warning::injected from the log"])

	def test_fail_annotations_are_capped(self) -> None:
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				shard_files = self.green_shards()
				shard_files[1] = {
					"txt": "test_a\n",
					"log": "".join(f"  FAIL  test_{i:02d}: boom\n" for i in range(25)),
					"rc": "1\n",
				}
				result = run_shard_judge(step_run, shard_files)
				self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
				annotations = [
					line
					for line in result.stdout.splitlines()
					if line.startswith("::error::orchestrate-poll shard 1: ")
				]
				self.assertEqual(len(annotations), 20)
				self.assertEqual(annotations[0], "::error::orchestrate-poll shard 1: FAIL  test_00: boom")
				self.assertEqual(annotations[-1], "::error::orchestrate-poll shard 1: FAIL  test_19: boom")

	def test_passing_shard_emits_no_fail_annotation(self) -> None:
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				shard_files = self.green_shards()
				shard_files[2] = {"txt": "test_2\n", "log": "  FAIL  stale: noise\n", "rc": "0\n"}
				result = run_shard_judge(step_run, shard_files)
				self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
				self.assertNotIn("::error::", result.stdout)
				self.assertNotIn("had no FAIL line", result.stdout)

	def test_judgment_loop_is_identical_across_workflows(self) -> None:
		"""CI and both release gates must annotate failed shards with the same text (#6885).

		Only the #6885 annotation block is compared: ci.yml's loop also carries
		the ci-only #6889/#6946 failure-summary code, which the release gates
		intentionally do not have.
		"""
		loops = {}
		for workflow_name, step_run in self.step_runs().items():
			start = step_run.index("# Name the failing tests in annotations (#6885)")
			end = step_run.index("shard_failures=$((shard_failures + 1))", start)
			loops[workflow_name] = step_run[start:end]
		self.assertIn("^  FAIL  ", loops["ci"])
		for workflow_name, loop in loops.items():
			with self.subTest(workflow=workflow_name):
				self.assertEqual(loop, loops["ci"])


class ShardFailureSummaryTest(unittest.TestCase):
	"""A failed shard's failing tests are named after the loop (#6888).

	In run 37907017153 the failing shard's log sat inside a collapsed
	`::group::`, so the job tail showed only the last shard's "33 passed"
	and the failing test could not be identified. The judgment loop now
	repeats each failed shard's FAIL lines as `::error::` lines just
	before the tally, in all three workflow copies.
	"""

	FAILING = "::error::orchestrate-poll failing test: "

	def step_runs(self) -> dict[str, str]:
		return ShardJudgeTest.step_runs(self)

	def judge(self, step_run: str, shard_one: dict[str, str]) -> subprocess.CompletedProcess:
		shard_files = {n: {"txt": f"test_{n}\n", "log": "  PASS  ok\n", "rc": "0\n"} for n in range(4)}
		shard_files[1] = shard_one
		return run_shard_judge(step_run, shard_files)

	def summary_lines(self, stdout: str) -> list[str]:
		return [line for line in stdout.splitlines() if line.startswith(self.FAILING)]

	def test_fail_line_is_named_after_the_groups_and_before_the_tally(self) -> None:
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				result = self.judge(step_run, {
					"txt": "test_a\ntest_b\n",
					"log": "  PASS  test_a\n  FAIL  test_b: boom\n",
					"rc": "1\n",
				})
				self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
				expected = self.FAILING + "shard 1: FAIL  test_b: boom"
				self.assertEqual(self.summary_lines(result.stdout), [expected])
				out = result.stdout
				self.assertLess(out.rindex("::endgroup::"), out.index(expected))
				self.assertLess(out.index(expected), out.index("1 orchestrate-poll shard(s) failed."))

	def test_complete_fail_event_is_the_fallback(self) -> None:
		complete = 'TEST_CASE_EVENT: {"elapsed_ms":5,"event":"complete","status":"fail","test_name":"test_c"}'
		slowest = 'TEST_CASE_EVENT: {"elapsed_ms":5,"event":"slowest","rank":1,"status":"fail","test_name":"test_c"}'
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				result = self.judge(step_run, {
					"txt": "test_c\n",
					"log": f"{complete}\n{slowest}\n",
					"rc": "1\n",
				})
				self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
				summary = self.summary_lines(result.stdout)
				self.assertEqual(len(summary), 1, summary)
				self.assertIn('"test_name":"test_c"', summary[0])
				self.assertIn('"event":"complete"', summary[0])

	def test_failed_shard_without_fail_line_says_so(self) -> None:
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				result = self.judge(step_run, {"txt": "test_d\n", "log": "partial\n", "rc": "1\n"})
				self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
				self.assertEqual(
					self.summary_lines(result.stdout),
					[self.FAILING + "shard 1: exit 1, no FAIL line recorded (runner likely died)"],
				)

	def test_shard_without_log_is_named(self) -> None:
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				result = self.judge(step_run, {"txt": "test_e\n"})
				self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
				self.assertEqual(
					self.summary_lines(result.stdout),
					[self.FAILING + "shard 1: no log recorded, its tests did not run"],
				)

	def test_nul_byte_in_log_still_names_the_failing_test(self) -> None:
		"""A NUL byte must not turn the matches into grep's "Binary file" line."""
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				result = self.judge(step_run, {
					"txt": "test_n\n",
					"log": "noise\x00here\n  FAIL  test_n: boom\n",
					"rc": "1\n",
				})
				self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
				self.assertEqual(
					self.summary_lines(result.stdout),
					[self.FAILING + "shard 1: FAIL  test_n: boom"],
				)

	def test_percent_is_escaped_and_carriage_return_removed(self) -> None:
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				result = self.judge(step_run, {
					"txt": "test_p\n",
					"log": "  FAIL  test_p: 100% bad\r\n",
					"rc": "1\n",
				})
				self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
				self.assertEqual(
					self.summary_lines(result.stdout),
					[self.FAILING + "shard 1: FAIL  test_p: 100%25 bad"],
				)
				summary_text = result.stdout[result.stdout.index(self.FAILING):]
				self.assertNotIn("\r", summary_text)

	def test_long_messages_are_cut(self) -> None:
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				result = self.judge(step_run, {
					"txt": "test_l\n",
					"log": "  FAIL  test_l: " + "x" * 1000 + "\n",
					"rc": "1\n",
				})
				summary = self.summary_lines(result.stdout)
				self.assertEqual(len(summary), 1)
				self.assertEqual(len(summary[0]) - len(self.FAILING), 400)

	def test_summary_is_capped_with_an_overflow_line(self) -> None:
		log = "".join(f"  FAIL  test_{i:02d}: boom\n" for i in range(30))
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				shard_files = {n: {"txt": f"test_{n}\n", "log": log, "rc": "1\n"} for n in range(2)}
				result = run_shard_judge(step_run, shard_files)
				self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
				summary = self.summary_lines(result.stdout)
				named = [line for line in summary if line.startswith(self.FAILING + "shard ")]
				# 30 per shard collected (60), 20 shown, 40 more reported.
				self.assertEqual(len(named), 20)
				self.assertEqual(summary[-1], self.FAILING + "... and 40 more (see the shard groups above)")
				self.assertIn("2 orchestrate-poll shard(s) failed.", result.stdout)

	def test_single_shard_overflow_is_reported(self) -> None:
		log = "".join(f"  FAIL  test_{i:02d}: boom\n" for i in range(25))
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				result = self.judge(step_run, {"txt": "test_s\n", "log": log, "rc": "1\n"})
				self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
				summary = self.summary_lines(result.stdout)
				self.assertEqual(len(summary), 21, summary)
				self.assertEqual(summary[-1], self.FAILING + "... and 5 more (see the shard groups above)")

	def test_passing_shards_are_not_scanned(self) -> None:
		for workflow_name, step_run in self.step_runs().items():
			with self.subTest(workflow=workflow_name):
				result = self.judge(step_run, {
					"txt": "test_f\n",
					"log": "  FAIL  not_really: printed by a passing test\n",
					"rc": "0\n",
				})
				self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
				self.assertNotIn("failing test:", result.stdout)


SUMMARY_HEADING = "orchestrate-poll failed-shard summary"
COUNT_LINE = "orchestrate-poll shard(s) failed."


def green_shards(count: int = 4) -> dict[int, dict[str, str]]:
	return {
		n: {"txt": f"test_{n}\n", "log": "33 passed, 0 failed, 33 total\n", "rc": "0\n"}
		for n in range(count)
	}


class CiFailedShardLogSummaryTest(unittest.TestCase):
	"""A failed shard's failing tests must reach the end of the step log (#6946).

	Each shard log is printed in a collapsed group, so before this summary a
	log tail (and the check-failure triage that reads one) showed only the
	last shard's passing summary. ci.yml only: the release-gate copies are
	intentionally unchanged.
	"""

	def run_ci(self, shard_files: dict[int, dict[str, str]]) -> subprocess.CompletedProcess:
		return run_shard_judge(poll_step()["run"], shard_files)

	def test_failing_shard_is_summarised_after_the_last_group(self) -> None:
		shard_files = green_shards()
		shard_files[1] = {
			"txt": "test_alpha\ntest_beta\n",
			"log": (
				"  PASS  test_alpha\n"
				"  FAIL  test_beta: boom\n"
				"Traceback (most recent call last): sentinel-traceback\n"
				"33 passed, 1 failed, 34 total\n"
			),
			"rc": "1\n",
		}
		result = self.run_ci(shard_files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		out = result.stdout
		last_group_end = out.rindex("::endgroup::")
		summary_fail_line = out.index("    |   FAIL  test_beta: boom")
		count_line = out.index(f"1 {COUNT_LINE}")
		self.assertLess(last_group_end, out.index(SUMMARY_HEADING))
		self.assertLess(last_group_end, summary_fail_line)
		self.assertLess(summary_fail_line, count_line)
		self.assertIn("::error::orchestrate-poll shard 1 failing tests: test_beta\n", out)
		self.assertGreater(out.rindex("sentinel-traceback"), last_group_end)

	def test_shard_without_log_is_counted_and_summarised(self) -> None:
		shard_files = green_shards()
		shard_files[2] = {"txt": "test_2\n"}
		result = self.run_ci(shard_files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		out = result.stdout
		self.assertIn(f"1 {COUNT_LINE}", out)
		self.assertGreater(
			out.index("shard 2: no log; its tests did not run"), out.rindex("::endgroup::")
		)

	def test_shard_without_rc_is_counted_and_its_tail_summarised(self) -> None:
		shard_files = green_shards()
		shard_files[3] = {"txt": "test_3\n", "log": "runner killed sentinel-kill\n"}
		result = self.run_ci(shard_files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		out = result.stdout
		self.assertIn("orchestrate-poll shard 3 failed (exit 1)", out)
		self.assertIn(f"1 {COUNT_LINE}", out)
		self.assertGreater(
			out.index("    | runner killed sentinel-kill"), out.rindex("::endgroup::")
		)

	def test_all_green_prints_no_summary(self) -> None:
		result = self.run_ci(green_shards())
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertNotIn(SUMMARY_HEADING, result.stdout)

	def test_log_text_cannot_forge_workflow_commands_in_the_summary(self) -> None:
		shard_files = green_shards()
		shard_files[0] = {
			"txt": "test_0\n",
			"log": "::error::forged\n::endgroup::\n  FAIL  bad%0Aname: x\n",
			"rc": "1\n",
		}
		result = self.run_ci(shard_files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		out = result.stdout
		summary = out[out.index(SUMMARY_HEADING):]
		for line in summary.splitlines():
			if line.startswith("::"):
				# The #6888 per-test annotations are also emitted here, escaped.
				self.assertTrue(
					line.startswith("::error::orchestrate-poll shard ")
					or line.startswith(ShardFailureSummaryTest.FAILING)
					or line == f"::error::1 {COUNT_LINE}",
					f"unexpected workflow command in summary: {line!r}",
				)
		self.assertIn("    | ::error::forged", summary)
		self.assertIn("    | ::endgroup::", summary)
		for line in out.splitlines():
			if line.startswith("::error::"):
				self.assertNotIn("bad%0Aname", line)

	def test_summary_precedes_the_count_line_and_both_branches_record_the_shard(self) -> None:
		step_run = poll_step()["run"]
		self.assertLess(step_run.index(SUMMARY_HEADING), step_run.index(COUNT_LINE))
		self.assertEqual(step_run.count(COUNT_LINE), 1)
		self.assertEqual(step_run.count('failed_shard_ids+=("${shard}")'), 2)
		no_log_branch = step_run.index("produced no log; its tests did not run")
		rc_branch = step_run.index('failed (exit ${shard_rc})')
		first_append = step_run.index('failed_shard_ids+=("${shard}")')
		second_append = step_run.index('failed_shard_ids+=("${shard}")', first_append + 1)
		self.assertLess(no_log_branch, first_append)
		self.assertLess(first_append, rc_branch)
		self.assertLess(rc_branch, second_append)


MERGE_TRAIN_STEP_NAME = "Merge-train and gh_helpers rate-limit tests (CLAUDE.md §15)"
# Moved back to tests-hooks-and-orchestrator from orchestrate-poll group 1
# (budget-watch issue #7766), and from there into orchestrate-poll group 0
# (budget-watch issue #9496), and on to group 2 (#10261). #10587 moved it
# out of the poll matrix to tests-system-python leg 31; see
# MovedPollGroupTwo10587StepsContractTest. MERGE_TRAIN_POLL_GROUP is kept as
# the record of #10261.
SYSTEM_PYTHON_JOB_ID_10587 = "tests-system-python"
MERGE_TRAIN_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
MERGE_TRAIN_POLL_GROUP = 2
MERGE_TRAIN_SYSTEM_PYTHON_LEG = 31
MERGE_TRAIN_MODULE = "tests/test_review_merge_train.py"
MERGE_TRAIN_SMALL_MODULES = (
	"tests/test_gh_helpers_parse_reset_header.py",
	"tests/test_gh_retry_stdout_isolation.py",
	"tests/test_gh_retry_permanent_auth_failures.py",
	"tests/test_gh_api_retry.py",
	"tests/test_gh_api_retry_py.py",
	"tests/test_gh_retry_final_stderr_redaction.py",
)
MERGE_TRAIN_AWK_RE = re.compile(
	r"""awk -v n="\$\{mt_shard\}" -v total="\$\{mt_shards\}" '(?P<expr>[^']+)'"""
)


def merge_train_job_step(step_name: str) -> dict:
	job = yaml.safe_load(expanded_ci_text())["jobs"][MERGE_TRAIN_JOB_ID]
	for step in job["steps"]:
		if step.get("name") == step_name:
			return step
	raise AssertionError(f"{step_name!r} step not found in the ci.yml {MERGE_TRAIN_JOB_ID} job")


def run_merge_train_judge(step_run: str, files: dict[str, dict[str, str]]) -> subprocess.CompletedProcess:
	"""Run the merge-train step's judgment part against fake shard files.

	`files` maps a shard id (`"0"`..`"2"` or `"rest"`) to the files it left
	(`txt`, `log`, `rc`). The cut starts after the reap loop and ends at the
	final exit, so the shipped shell is exercised, pointed at a temp dir.
	"""
	start = step_run.index("mt_ids=()")
	end = step_run.index("\nfi\n", step_run.index("merge-train step shards failed")) + len("\nfi\n")
	with tempfile.TemporaryDirectory(prefix="test_mt_judge_") as tmp:
		for shard_id, shard_files in files.items():
			stem = "merge_train_rest" if shard_id == "rest" else f"merge_train_shard_{shard_id}"
			for suffix, content in shard_files.items():
				Path(tmp, f"{stem}.{suffix}").write_text(content, encoding="utf-8")
		script = step_run[start:end].replace("/tmp/merge_train_", f"{tmp}/merge_train_")
		return subprocess.run(
			["bash", "-c", f"set -euo pipefail\nmt_shards=3\n{script}"],
			capture_output=True,
			text=True,
			check=False,
		)


class MergeTrainStepContractTest(unittest.TestCase):
	"""The merge-train step runs its largest module in local shards (#7579).

	Group 1 of `orchestrate-poll` took 15m13s of its 20 minutes with this step
	running serially. The step was split in place there, keeping its name, and
	splits tests/test_review_merge_train.py across 3 processes beside one process for
	the small modules. Every test must still run exactly once, and a shard that
	fails or records no exit code must fail the step.

	Budget-watch issue #7766: group 1 then took 15m42s of its 20 minutes (run
	39526504422), so the step moved, unchanged and still sharded, to
	`tests-hooks-and-orchestrator`, which has no matrix and so no group guard.

	Budget-watch issue #9496: `tests-hooks-and-orchestrator` then took 16m09s
	of its 20 minutes (run 43544291165), so the step moved, unchanged and
	still sharded, back into `orchestrate-poll`, guarded to group 0. The pick
	is an estimate from test and subprocess counts, not a measurement.

	Budget-watch issue #10261: group 0 then took 27m26s of its 30 minutes (run
	46015617074), so the step, unchanged, was guarded to group 2. The pick
	is again an estimate, not a measurement.

	Budget-watch issue #10587: group 2 then took 27m35s of its 30 minutes (run
	47029212257; this step measured 4m14s), so the step, unchanged, moved to
	tests-system-python leg 31.
	"""

	def setUp(self) -> None:
		self.step = merge_train_job_step(MERGE_TRAIN_STEP_NAME)
		self.run = self.step["run"]

	def green(self) -> dict[str, dict[str, str]]:
		files = {str(n): {"txt": f"t{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(3)}
		files["rest"] = {"log": "ok\n", "rc": "0\n"}
		return files

	def test_step_runs_once_in_poll_group_zero(self) -> None:
		"""Runs once, in tests-system-python leg 31 since #10587 (the name predates the moves)."""
		jobs = yaml.safe_load(expanded_ci_text())["jobs"]
		shards = jobs[SYSTEM_PYTHON_JOB_ID_10587]["strategy"]["matrix"]["system-python-shard"]
		# A guard naming a leg the matrix does not run would skip the step silently.
		self.assertIn(MERGE_TRAIN_SYSTEM_PYTHON_LEG, shards)
		self.assertEqual(self.step.get("if"), f"strategy.job-index == {MERGE_TRAIN_SYSTEM_PYTHON_LEG}")
		self.assertNotIn(MERGE_TRAIN_STEP_NAME, GROUP_PINNED_STEPS)
		owners = [
			job_id
			for job_id, job in jobs.items()
			for step in job.get("steps", [])
			if step.get("name") == MERGE_TRAIN_STEP_NAME
		]
		self.assertEqual(owners, [SYSTEM_PYTHON_JOB_ID_10587])

	def test_step_left_the_hooks_job(self) -> None:
		jobs = yaml.safe_load(expanded_ci_text())["jobs"]
		hooks_step_names = [step.get("name") for step in jobs["tests-hooks-and-orchestrator"]["steps"]]
		self.assertNotIn(MERGE_TRAIN_STEP_NAME, hooks_step_names)

	def test_all_six_modules_are_named_literally(self) -> None:
		for module in (MERGE_TRAIN_MODULE, *MERGE_TRAIN_SMALL_MODULES):
			with self.subTest(module=module):
				self.assertIn(module, self.run)

	def test_partition_and_collection_are_derived_in_step(self) -> None:
		match = MERGE_TRAIN_AWK_RE.search(self.run)
		self.assertIsNotNone(match)
		self.assertEqual(match.group("expr").strip(), "NR % total == n")
		self.assertIn('--collect-only -q -p no:cacheprovider "${mt_module}"', self.run)
		self.assertIn("mt_shards=3", self.run)
		self.assertIn("No tests collected from", self.run)

	def test_serial_invocation_is_gone(self) -> None:
		self.assertNotIn("python3 -m pytest -q -p no:cacheprovider \\\n  tests/test_review_merge_train.py", self.run)
		self.assertNotIn("tests/test_review_merge_train.py \\", self.run)

	def test_every_process_is_reaped_before_any_is_judged(self) -> None:
		self.assertLess(self.run.index('wait "${mt_pid}"'), self.run.index("mt_failed=()"))

	def test_partition_covers_every_test_function_once(self) -> None:
		import ast

		module = ast.parse((REPO_ROOT / MERGE_TRAIN_MODULE).read_text(encoding="utf-8"))
		names = [
			node.name
			for node in ast.walk(module)
			if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
		]
		self.assertGreater(len(names), 0)
		expression = MERGE_TRAIN_AWK_RE.search(self.run).group("expr").strip()
		collected: list[str] = []
		for n in range(3):
			collected.extend(ShardPartitionTest.shard(self, names, 3, n, expression))
		self.assertCountEqual(collected, names)

	def test_all_green_passes(self) -> None:
		result = run_merge_train_judge(self.run, self.green())
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertNotIn("failed", result.stdout)

	def test_failing_shard_fails_the_step_with_prefixed_tail(self) -> None:
		files = self.green()
		files["1"] = {"txt": "t1\n", "log": "::error::forged\nFAILED x\n", "rc": "1\n"}
		result = run_merge_train_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::merge-train step shards failed: 1\n", result.stdout)
		tail = result.stdout[result.stdout.index("shard 1 failed; last 40 log lines"):]
		self.assertIn("| ::error::forged", tail)
		self.assertNotIn("\n::error::forged", tail)

	def test_missing_rc_counts_as_failure(self) -> None:
		files = self.green()
		files["rest"] = {"log": "partial\n"}
		result = run_merge_train_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::merge-train step shards failed: rest\n", result.stdout)

	def test_empty_shard_is_skipped(self) -> None:
		files = self.green()
		del files["2"]
		result = run_merge_train_judge(self.run, files)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


# Budget-watch issue #11763: tests-heal-plan-and-validation's heal step took
# 23m12s of the job's 23m39s (run 51187438743) and cannot move whole, so its
# test functions are split three ways. The kept step runs part 1; moved
# parts pinned to orchestrate-poll would be listed here (step name -> poll group),
# in workflow order. See HealThreeWaySplit11763ContractTest. Budget-watch issue
# #12288 moved part 3 from group 0 (22m38s of 30 minutes, run 52137197288)
# into tests-heal-plan-and-validation, so only part 2 stayed in the poll job;
# see HealPartThreeInHealJob12288ContractTest. Budget-watch issue #12287
# (2026-12-28) moved part 2 from group 2 (24m55s of 30 minutes, run
# 52128088343) to tests-system-python leg 14, so no heal part is pinned to a
# poll group any more; see HealPartTwoOnSystemPythonLeg12287ContractTest.
HEAL_11763_MOVED_PARTS: dict[str, int] = {}


def heal_11763_parts_in_group(group: int) -> list[str]:
	"""The #11763 moved heal parts pinned to orchestrate-poll `group`, in workflow order."""
	return [name for name, part_group in HEAL_11763_MOVED_PARTS.items() if part_group == group]


# Steps moved into single orchestrate-poll groups from tests-heal-plan-and-validation
# (#7690) and from tests-hooks-and-orchestrator (budget-watch issue #7798).
# Without its guard such a step would run in every group.
GROUP_PINNED_STEPS = {
	# "Regression tests wired by the CI wiring guard (part 2)" (group 2, then
	# group 4 in #8772, group 0 in #8980, split across 4 local processes in
	# #9021) left the matrix for tests-release-and-log-analysis in #9214; see
	# MOVED_POLL_GROUP_ZERO_9214_STEPS.
	# "Unblock judge, scan and orphan fix-up close tests (replace-claude-sessions
	# Phase 7)" (moved from group 3 to group 1 in #8072, to group 0 in #8091,
	# and to group 4 in #8118) left the matrix for tests-system-python leg 11
	# in #10956 (leg 15 since #11751); see
	# MovedPollGroupFour10956StepsContractTest.
	# "Isolated agent container tests (codex_isolated_exec.sh)" (moved from
	# group 2 to group 3 in #10320) left the matrix for tests-system-python
	# leg 10 in #10662; see MovedPollGroupThree10662StepsContractTest.
	# "Prebuilt sandbox image tests" (group 2) left the matrix for
	# tests-system-python leg 12 in #11181; see
	# MovedPollGroupTwo11181StepsContractTest.
	# "Review sandbox image build retry tests" (group 2) left the matrix for
	# tests-system-python leg 0 in #11181; see
	# MovedPollGroupTwo11181StepsContractTest.
	# "Orchestrate poll single-file module tests" (moved from group 0 to
	# group 1 in #8080, and to group 3 in #8396) left the matrix for
	# tests-system-python leg 3 in #10662; see
	# MovedPollGroupThree10662StepsContractTest.
	# "Validation self-test unit tests" (group 3 since #8394) left the matrix
	# for static-checks in #8472; back to the matrix in #10301, first group 4,
	# then group 0 after orchestrate-poll (4) was cancelled in final CI run
	# 46222327593. It left the matrix again for tests-system-python leg 0 in
	# #10375 after orchestrate-poll (0) took 27m27s of its 30 minutes; see
	# MovedPollGroupZero10375StepsContractTest. #10413 moved it on to
	# tests-system-python leg 7 after tests-system-python (0) took 18m15s of
	# its 20 minutes (run 46418093416), so it is not pinned here; see
	# MovedSystemPythonLegZero10413StepsContractTest.
	# "Review autofix review-pipeline plumbing contract test" (moved from
	# tests-release-and-log-analysis to group 1 in #8759, and from group 1 to
	# group 0 in #10443) left the matrix for tests-system-python leg 16 in
	# #10695; see MovedPollGroupZero10695StepsContractTest.
	# "Review synthesize-smoke contract test" (group 0 since #8759) and
	# "Clarify loop guard unit tests" (group 0 since #8777) left the matrix
	# for tests-hooks-and-orchestrator in #9046; see
	# MOVED_POLL_GROUP_ZERO_9046_STEPS.
	# "Validation bootstrap and family direct-run tests" (moved from
	# tests-release-and-log-analysis in #8777, and from group 1 to group 2 in
	# #8805) left the matrix for tests-system-python leg 21 in #10587; see
	# MovedPollGroupTwo10587StepsContractTest.
	# "Orchestrator judges on the Claude engine tests (Phase 5c)" (moved from
	# tests-release-and-log-analysis in #7689, and from group 3 to group 4 in
	# #9037) left the matrix for tests-system-python leg 6 in #10956; see
	# MovedPollGroupFour10956StepsContractTest.
	# "Validation harness sandbox tests" (moved from
	# tests-release-and-log-analysis in #7689, and from group 3 to group 4 in
	# #9037) left the matrix for tests-system-python leg 4 in #10956; see
	# MovedPollGroupFour10956StepsContractTest.
	# "Check-failure triage workflow security tests" (moved from
	# tests-release-and-log-analysis in #9450, from group 0 to group 2 in
	# #10261, and from group 2 to group 1 in #10320) left the matrix for
	# tests-heal-plan-and-validation in #10523; see
	# MovedPollGroupOne10523StepsContractTest.
	# "Pre-push affected-test gate tests" (moved from
	# tests-hooks-and-orchestrator to group 3 in #9391, and from group 3 to
	# group 0 in #9639) left the matrix for tests-hooks-and-orchestrator in
	# #9895; see MOVED_POLL_GROUP_ZERO_9895_STEPS.
	# Moved from tests-release-and-log-analysis in #9966.
	"Judge Semble prefetch contract test": 1,
	# "Regression tests wired by the CI wiring guard (part 1)" (group 1 since
	# #9966) left the matrix for tests-heal-plan-and-validation in #10443; see
	# MovedPollGroupOne10443StepsContractTest.
	# "Merge-train and gh_helpers rate-limit tests (CLAUDE.md §15)" (moved
	# from tests-hooks-and-orchestrator in #9496, and from group 0 to group 2
	# in #10261) left the matrix for tests-system-python leg 31 in #10587; see
	# MovedPollGroupTwo10587StepsContractTest.
	# Moved from tests-hooks-and-orchestrator in #9496.
	"Review Semble contract test": 1,
	# Moved from tests-hooks-and-orchestrator in #9496.
	"Clarify sandbox base image pre-seed tests (#6985)": 1,
	# "Review autofix step-script contract and workflow file size guard tests" (moved from
	# tests-promote-stall-and-review to group 3 in #10248) left the matrix for
	# tests-system-python leg 0 in #10662; see
	# MovedPollGroupThree10662StepsContractTest.
	# "Review autofix retired Claude-fixer hand-off and validate target_ref contract tests" (moved from
	# tests-promote-stall-and-review to group 3 in #10248) left the matrix for
	# tests-system-python leg 24 in #10662; see
	# MovedPollGroupThree10662StepsContractTest.
	# "Standalone clarify auto-decide tests (port P3)" (moved from
	# tests-promote-stall-and-review to group 3 in #10248) left the matrix for
	# tests-system-python leg 1 in #10662; see
	# MovedPollGroupThree10662StepsContractTest.
	# "Tracking issue comment cap tests" (moved from
	# tests-heal-plan-and-validation to group 2 in #10200) left the matrix for
	# tests-system-python leg 24 in #11181; see
	# MovedPollGroupTwo11181StepsContractTest.
	# "Workflow log analysis contract tests" (moved from
	# tests-heal-plan-and-validation to group 2 in #10200) left the matrix
	# for tests-system-python leg 30 in #10587; see
	# MovedPollGroupTwo10587StepsContractTest.
	# "Review conflict-resolve sandbox-only tests" (moved from
	# tests-heal-plan-and-validation to group 3 in #10200) left the matrix for
	# tests-system-python leg 25 in #10662 (leg 4 since #11233); see
	# MovedPollGroupThree10662StepsContractTest.
	# "Review conflict-resolve retry-prelude rendering contract test" (moved from
	# tests-heal-plan-and-validation to group 3 in #10200) left the matrix for
	# tests-system-python leg 12 in #10662; see
	# MovedPollGroupThree10662StepsContractTest.
	# "Review-blocked judge security-pass helper tests" (moved from
	# tests-heal-plan-and-validation to group 3 in #10200) left the matrix for
	# tests-system-python leg 13 in #10662; see
	# MovedPollGroupThree10662StepsContractTest.
	# "Orchestrate lib unit tests" (moved from tests-release-and-log-analysis
	# to group 3 in #10182) left the matrix for tests-system-python leg 2 in
	# #10662; see MovedPollGroupThree10662StepsContractTest.
	# "Implement post-Codex recovery unit tests" (moved from
	# tests-release-and-log-analysis in #10182, and from group 0 to group 2 in
	# #10261) left the matrix for tests-system-python leg 18 in #10587; see
	# MovedPollGroupTwo10587StepsContractTest.
	# Heal parts 2 and 3 split from tests-heal-plan-and-validation in #11763;
	# #12288 moved part 3 back into that job, and #12287 moved part 2 to
	# tests-system-python leg 14, so no heal part is pinned here any more
	# (see HealPartTwoOnSystemPythonLeg12287ContractTest).
	**HEAL_11763_MOVED_PARTS,
}
# The only steps pinned to the last matrix group (#8118; #8772's step moved
# on to group 0 in #8980; #9037 moved the Claude engine judges and validation
# harness sandbox steps in from group 3; #10301 pinned the validation
# self-test step here first, then moved it on to group 0 when
# orchestrate-poll (4) was cancelled in final CI run 46222327593). #10956
# moved all three remaining steps (unblock, Claude engine judges, validation
# harness sandbox) to tests-system-python legs 11, 6 and 4, after group 4 took
# 27m06s of its 30 minutes (run 48049661388), so group 4 pins no step.
LAST_GROUP_PINNED_STEPS: tuple[str, ...] = ()
POLL_JOB_UNGUARDED_STEPS = {
	"Checkout repository",
	"Verify the final-CI merge ref is current",
	"Setup Python",
	"Install Python CI dependencies",
	"Derive orchestrate poll test subsets",
	"Orchestrate poll process unit tests",
}


class PollGroupPinnedStepsTest(unittest.TestCase):
	"""Steps added to the orchestrate-poll matrix must run in one group only (#7690)."""

	def test_moved_steps_run_once_in_their_group(self) -> None:
		jobs = yaml.safe_load(expanded_ci_text())["jobs"]
		for step_name, group in GROUP_PINNED_STEPS.items():
			with self.subTest(step=step_name):
				owners = [
					job_id
					for job_id, job in jobs.items()
					for step in job.get("steps", [])
					if step.get("name") == step_name
				]
				self.assertEqual(owners, [POLL_JOB_ID])
				self.assertEqual(poll_job_step(step_name).get("if"), f"strategy.job-index == {group}")
				# A guard naming a group the matrix no longer runs would skip the step silently.
				self.assertLess(group, poll_group_count(), "guard names a group the matrix does not run")

	def test_every_other_poll_job_step_is_group_guarded(self) -> None:
		guard_re = re.compile(r"strategy\.job-index == [0-9]+")
		for step in load_poll_job()["steps"]:
			step_name = step.get("name")
			if step_name in POLL_JOB_UNGUARDED_STEPS:
				continue
			with self.subTest(step=step_name):
				self.assertRegex(str(step.get("if", "")), guard_re)

	def test_last_group_runs_its_slice_and_only_the_unblock_step(self) -> None:
		"""Group 4 was added for capacity (#8113); #8118 moved one step into it.

		#8772 moved the CI wiring guard part 2 step into it as well, and #8980
		moved that step on to group 0. #9037 moved the Claude engine judges
		and validation harness sandbox steps in from group 3. #10301 put the
		validation self-test step here first, then in group 0, because
		orchestrate-poll (4) was cancelled with it (final CI run 46222327593).
		Since #10956 group 4 pins no step: the unblock, Claude engine judges
		and validation harness sandbox steps run on tests-system-python legs
		11, 6 and 4, so group 4 runs only its slice. The method name is kept
		for history.

		A later move into group 4 must update LAST_GROUP_PINNED_STEPS on purpose.
		"""
		self.assertEqual(poll_group_count(), 5)
		last_group = poll_group_count() - 1
		last_group_guard = f"strategy.job-index == {last_group}"
		guarded_last = set()
		for step in load_poll_job()["steps"]:
			guard = str(step.get("if", ""))
			with self.subTest(step=step.get("name")):
				if guard == last_group_guard:
					guarded_last.add(step.get("name"))
				if not guard:
					self.assertIn(step.get("name"), POLL_JOB_UNGUARDED_STEPS)
		self.assertEqual(guarded_last, set(LAST_GROUP_PINNED_STEPS))
		self.assertEqual(
			{name for name, group in GROUP_PINNED_STEPS.items() if group == last_group},
			set(LAST_GROUP_PINNED_STEPS),
		)


# Steps moved out of orchestrate-poll (3), which took 15m08s of its 20 minutes
# (run 40112590944, budget-watch issue #8072): step name -> (new matrix group,
# module paths its body names). The step went to group 1 in #8072; group 1
# then took 16m09s of its 20 minutes (run 40150026157, budget-watch issue
# #8091), so it moved on to group 0. Group 0 then took 17m01s of its 20
# minutes (run 40175309052, budget-watch issue #8118), so it moved on to
# group 4.
MOVED_POLL_GROUP_THREE_STEPS = {
	"Unblock judge, scan and orphan fix-up close tests (replace-claude-sessions Phase 7)": (
		4,
		(
			"tests/test_unblock_judge.py",
			"tests/test_unblock_scan.py",
			"tests/test_orphan_fixup_close.py",
		),
	),
}


class MovedPollGroupThreeStepsContractTest(unittest.TestCase):
	"""The steps moved out of orchestrate-poll (3) run once, in group 4 (#8072, #8091, #8118)."""

	def test_each_step_matches_its_group_pin(self) -> None:
		# Ownership and the `if:` guard are checked once, by
		# PollGroupPinnedStepsTest from GROUP_PINNED_STEPS; this only keeps the
		# two tables in step.
		for name, (group, _modules) in MOVED_POLL_GROUP_THREE_STEPS.items():
			with self.subTest(step=name):
				if poll_group_four_10956_guard(name) is not None:
					# #10956 moved it on to one tests-system-python leg.
					self.assertNotIn(name, GROUP_PINNED_STEPS)
					self.assertEqual(ci_workflow_step_10662(name).get("if"), poll_group_four_10956_guard(name))
					continue
				self.assertEqual(GROUP_PINNED_STEPS.get(name), group)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_group, modules) in MOVED_POLL_GROUP_THREE_STEPS.items():
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertIn(module, ci_workflow_step_10662(name)["run"])
					self.assertTrue((REPO_ROOT / module).is_file(), module)

	def test_moved_steps_left_group_three(self) -> None:
		guarded = [
			step.get("name")
			for step in load_poll_job()["steps"]
			if str(step.get("if", "")) == "strategy.job-index == 3"
		]
		for name in MOVED_POLL_GROUP_THREE_STEPS:
			self.assertNotIn(name, guarded)

	def test_moved_steps_left_group_zero(self) -> None:
		guarded = [
			step.get("name")
			for step in load_poll_job()["steps"]
			if str(step.get("if", "")) == "strategy.job-index == 0"
		]
		for name in MOVED_POLL_GROUP_THREE_STEPS:
			self.assertNotIn(name, guarded)

	def test_moved_steps_left_group_one(self) -> None:
		guarded = [
			step.get("name")
			for step in load_poll_job()["steps"]
			if str(step.get("if", "")) == "strategy.job-index == 1"
		]
		for name in MOVED_POLL_GROUP_THREE_STEPS:
			self.assertNotIn(name, guarded)



UNBLOCK_STEP_NAME = "Unblock judge, scan and orphan fix-up close tests (replace-claude-sessions Phase 7)"
UNBLOCK_STEP_MODULES = MOVED_POLL_GROUP_THREE_STEPS[UNBLOCK_STEP_NAME][1]
UNBLOCK_STEP_AWK_RE = re.compile(
	r"""awk -v n="\$\{ub_shard\}" -v total="\$\{ub_shards\}" '(?P<expr>[^']+)'"""
)


def run_unblock_step_judge(step_run: str, files: dict[int, dict[str, str]]) -> subprocess.CompletedProcess:
	"""Run the unblock step's judgment part against fake shard files.

	`files` maps a shard index to the files it left (`txt`, `log`, `rc`).
	The cut starts after the reap loop and ends at the final exit, so the
	shipped shell is exercised, pointed at a temp dir.
	"""
	start = step_run.index("ub_ids=()")
	end = step_run.index("\nfi\n", step_run.index("unblock step shards failed")) + len("\nfi\n")
	with tempfile.TemporaryDirectory(prefix="test_ub_judge_") as tmp:
		for shard, shard_files in files.items():
			for suffix, content in shard_files.items():
				Path(tmp, f"unblock_step_shard_{shard}.{suffix}").write_text(content, encoding="utf-8")
		script = step_run[start:end].replace("/tmp/unblock_step_", f"{tmp}/unblock_step_")
		return subprocess.run(
			["bash", "-c", f"set -euo pipefail\nub_shards=4\n{script}"],
			capture_output=True,
			text=True,
			check=False,
		)


class UnblockStepShardingContractTest(unittest.TestCase):
	"""The unblock step runs its three modules in local shards (#8150).

	orchestrate-poll (4) took 15m13s of its 20 minutes (run 40198222187)
	after three moves of this step. It now stays in group 4, by name, guard
	and modules, and splits its test functions across 4 processes. Every
	test must still run exactly once, and a shard that fails or records no
	exit code must fail the step. #10956 moved it, name and body unchanged,
	to tests-system-python leg 11 (leg 15 since #11751).
	"""

	def setUp(self) -> None:
		self.step = ci_workflow_step_10662(UNBLOCK_STEP_NAME)
		self.run = self.step["run"]

	def green(self) -> dict[int, dict[str, str]]:
		return {n: {"txt": f"t{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(4)}

	def test_step_keeps_its_group_and_pin_tables(self) -> None:
		# Name kept for history; #10956 moved the step to tests-system-python
		# leg 11, and #11751 moved it on to leg 15.
		self.assertEqual(self.step["if"], "strategy.job-index == 15")
		self.assertEqual(self.step["if"], poll_group_four_10956_guard(UNBLOCK_STEP_NAME))
		self.assertNotIn(UNBLOCK_STEP_NAME, GROUP_PINNED_STEPS)
		self.assertNotIn(UNBLOCK_STEP_NAME, LAST_GROUP_PINNED_STEPS)
		self.assertEqual(poll_group_four_10956_owner(UNBLOCK_STEP_NAME), SYSTEM_PYTHON_JOB_ID_10587)

	def test_body_names_modules_and_shard_count(self) -> None:
		for module in UNBLOCK_STEP_MODULES:
			with self.subTest(module=module):
				self.assertIn(module, self.run)
		self.assertIn("ub_shards=4", self.run)
		self.assertIn('--collect-only -q -p no:cacheprovider "${ub_modules[@]}"', self.run)
		self.assertIn("No tests collected from the unblock step modules.", self.run)
		self.assertIn("Test collection failed for the unblock step modules.", self.run)

	def test_partition_expression_is_a_true_partition(self) -> None:
		match = UNBLOCK_STEP_AWK_RE.search(self.run)
		self.assertIsNotNone(match)
		expression = match.group("expr").strip()
		self.assertEqual(expression, "NR % total == n")
		names = [f"tests/test_x.py::test_{i:03d}" for i in range(97)]
		for total in range(1, 7):
			with self.subTest(shards=total):
				collected: list[str] = []
				for n in range(total):
					collected.extend(ShardPartitionTest.shard(self, names, total, n, expression))
				self.assertCountEqual(collected, names)

	def test_partition_covers_the_real_test_functions(self) -> None:
		import ast

		names: list[str] = []
		for module in UNBLOCK_STEP_MODULES:
			tree = ast.parse((REPO_ROOT / module).read_text(encoding="utf-8"))
			names.extend(
				f"{module}::{node.name}"
				for node in ast.walk(tree)
				if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
			)
		self.assertGreater(len(names), 0)
		expression = UNBLOCK_STEP_AWK_RE.search(self.run).group("expr").strip()
		collected: list[str] = []
		for n in range(4):
			collected.extend(ShardPartitionTest.shard(self, names, 4, n, expression))
		self.assertCountEqual(collected, names)

	def test_collect_filter_matches_each_module_prefix(self) -> None:
		match = re.search(r"grep -E '(?P<pattern>[^']+)' /tmp/unblock_step_collect\.log", self.run)
		self.assertIsNotNone(match)
		pattern = re.compile(match.group("pattern"))
		for module in UNBLOCK_STEP_MODULES:
			with self.subTest(module=module):
				self.assertTrue(pattern.search(f"{module}::test_a"))
		self.assertFalse(pattern.search("3 tests collected in 0.1s"))

	def test_module_array_matches_table_and_filter(self) -> None:
		# The array, the grep filter and the table must name the same modules,
		# or a module named in only one of them silently runs no tests.
		array = re.search(r"ub_modules=\((?P<mods>[^)]*)\)", self.run)
		self.assertIsNotNone(array)
		modules = array.group("mods").split()
		self.assertEqual(modules, list(UNBLOCK_STEP_MODULES))
		pattern = re.compile(
			re.search(r"grep -E '(?P<pattern>[^']+)' /tmp/unblock_step_collect\.log", self.run).group("pattern")
		)
		for module in modules:
			with self.subTest(module=module):
				self.assertTrue(pattern.search(f"{module}::test_a"))

	def test_every_process_is_reaped_before_any_is_judged(self) -> None:
		self.assertLess(self.run.index('wait "${ub_pid}"'), self.run.index("ub_ids=()"))
		self.assertLess(self.run.index('wait "${ub_pid}"'), self.run.index('.rc" 2>/dev/null'))

	def test_all_green_passes(self) -> None:
		result = run_unblock_step_judge(self.run, self.green())
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertNotIn("failed", result.stdout)

	def test_failing_shard_fails_the_step_with_prefixed_tail(self) -> None:
		files = self.green()
		files[1] = {"txt": "t1\n", "log": "::error::forged\nFAILED x\n", "rc": "1\n"}
		result = run_unblock_step_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::unblock step shards failed: 1\n", result.stdout)
		tail = result.stdout[result.stdout.index("shard 1 failed; last 40 log lines"):]
		self.assertIn("| ::error::forged", tail)
		self.assertNotIn("\n::error::forged", tail)

	def test_missing_rc_counts_as_failure(self) -> None:
		files = self.green()
		files[2] = {"txt": "t2\n", "log": "partial\n"}
		result = run_unblock_step_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::unblock step shards failed: 2\n", result.stdout)

	def test_non_numeric_rc_counts_as_failure(self) -> None:
		files = self.green()
		files[0] = {"txt": "t0\n", "log": "ok\n", "rc": "zero\n"}
		result = run_unblock_step_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::unblock step shards failed: 0\n", result.stdout)

	def test_empty_shard_is_skipped(self) -> None:
		files = self.green()
		del files[3]
		result = run_unblock_step_judge(self.run, files)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertNotIn("shard 3", result.stdout)


WIRING_PART1_STEP_NAME = "Regression tests wired by the CI wiring guard (part 1)"
# Issue #9363 moved the step on to tests-release-and-log-analysis.
# Issue #9966 moved the step on to orchestrate-poll group 1.
# Issue #10443 moved the step back to tests-heal-plan-and-validation.
# Issue #10628 moved the step on to tests-system-python leg 26.
WIRING_PART1_JOB_ID = "tests-system-python"
WIRING_PART1_SYSTEM_PYTHON_LEG = 26
WIRING_PART1_MODULES = (
	"tests/test_ai_memory_cli.py",
	"tests/test_branch_rebuild.py",
	"tests/test_clarify_sandbox_base_image_preseed.py",
	"tests/test_codex_thread_reuse_review.py",
	"tests/test_family_python_mongo_flask.py",
	"tests/test_family_python_repo_checks.py",
	"tests/test_heal_plan_grant_body_edit_fix.py",
	"tests/test_implement_heal_preflight.py",
	"tests/test_implement_pr_body_tracking_refs.py",
	"tests/test_partial_delivery.py",
	"tests/test_plan_heal_counterfactual_gate.py",
	"tests/test_issue_pr_status_partial_delivery.py",
	"tests/test_clarify_partial_delivery_restart.py",
	"tests/test_partial_delivery_sweep_guard.py",
	"tests/test_orchestrate_final_merge_required_checks_gate.py",
	"tests/test_prompt_compaction.py",
	"tests/test_render_validation_templates_node_hardhat_regressions.py",
	"tests/test_render_validation_templates_node_runtime_regressions.py",
	"tests/test_review_autofix_last_run_diff_oscillation_guard.py",
	"tests/test_review_commit_new_files_preserved.py",
	"tests/test_review_conflict_resolve_sandbox_only.py",
	"tests/test_review_final_ci.py",
	"tests/test_ci_docs_only_final_ci.py",
	"tests/test_review_freshness_ci_failed.py",
	"tests/test_review_head_gate.py",
	"tests/test_review_parse_consolidator.py",
	"tests/test_review_pipeline_integration.py",
	"tests/test_review_rb_judge_reissue_baseline.py",
	"tests/test_review_sandbox_hidden_build_dirs.py",
	"tests/test_review_sandbox_install_timeout.py",
	"tests/test_review_static_context_readme.py",
	"tests/test_semble_helpers.py",
	"tests/test_validate_driver_credential_scrub.py",
	"tests/test_validate_lint_graceful_shutdown_hooks.py",
	"tests/test_validate_lint_init_true.py",
	"tests/test_validate_preflight_canary_tools_scope.py",
	"tests/test_validate_process_manifest_shell_safety.py",
	"tests/test_validate_process_render_recovery.py",
	"tests/test_validation_import_audit_stdlib.py",
	"tests/test_verify_integration_fingerprints_partial_removal.py",
	"tests/test_verify_integration_fingerprints_post_capture_reintroduction.py",
	"tests/test_workflow_retro_fanout.py",
	"tests/test_retro_comment_patch_reconfirm.py",
	"tests/test_workflow_support_ref_follows_pin.py",
)
WIRING_PART1_AWK_RE = re.compile(
	r"""awk -v n="\$\{wg1_shard\}" -v total="\$\{wg1_shards\}" '(?P<expr>[^']+)'"""
)


def wiring_part1_step() -> dict:
	job = yaml.safe_load(expanded_ci_text())["jobs"][WIRING_PART1_JOB_ID]
	for step in job["steps"]:
		if step.get("name") == WIRING_PART1_STEP_NAME:
			return step
	raise AssertionError(f"{WIRING_PART1_STEP_NAME!r} step not found in {WIRING_PART1_JOB_ID}")


def run_wiring_part1_judge(step_run: str, files: dict[int, dict[str, str]]) -> subprocess.CompletedProcess:
	"""Run the wiring part 1 step's judgment part against fake shard files.

	`files` maps a shard index to the files it left (`txt`, `log`, `rc`).
	The cut starts after the reap loop and ends at the final exit, so the
	shipped shell is exercised, pointed at a temp dir.
	"""
	start = step_run.index("wg1_ids=()")
	end = step_run.index("\nfi\n", step_run.index("wiring guard part 1 shards failed")) + len("\nfi\n")
	with tempfile.TemporaryDirectory(prefix="test_wg1_judge_") as tmp:
		for shard, shard_files in files.items():
			for suffix, content in shard_files.items():
				Path(tmp, f"wiring_part1_shard_{shard}.{suffix}").write_text(content, encoding="utf-8")
		script = step_run[start:end].replace("/tmp/wiring_part1_", f"{tmp}/wiring_part1_")
		return subprocess.run(
			["bash", "-c", f"set -euo pipefail\nwg1_shards=4\n{script}"],
			capture_output=True,
			text=True,
			check=False,
		)


def run_wiring_part1_filter(
	step_run: str, modules: list[str], collect_log: str
) -> tuple[subprocess.CompletedProcess, list[str]]:
	"""Run the step's ID filter and per-module guard against a fake collect log.

	Returns the process result and the filtered test IDs it wrote.
	"""
	start = step_run.index("printf '%s\\n' \"${wg1_modules[@]}\"")
	end = step_run.index("\n", step_run.index('echo "wiring guard part 1: ')) + 1
	with tempfile.TemporaryDirectory(prefix="test_wg1_filter_") as tmp:
		Path(tmp, "wiring_part1_collect.log").write_text(collect_log, encoding="utf-8")
		script = step_run[start:end].replace("/tmp/wiring_part1_", f"{tmp}/wiring_part1_")
		array = " ".join(f"'{module}'" for module in modules)
		result = subprocess.run(
			["bash", "-c", f"set -euo pipefail\nwg1_shards=4\nwg1_modules=({array})\n{script}"],
			capture_output=True,
			text=True,
			check=False,
		)
		tests_file = Path(tmp, "wiring_part1_tests.txt")
		tests = tests_file.read_text(encoding="utf-8").splitlines() if tests_file.exists() else []
		return result, tests


class WiringGuardPartOneShardingContractTest(unittest.TestCase):
	"""The wiring guard part 1 step runs its 44 modules in local shards (#8246).

	`tests-heal-plan-and-validation` took 15m06s of its 20 minutes (run
	40626853481). The step stays in its job, by name and without a guard,
	and splits its test functions across 4 processes, the way #7387 and
	#8150 did. Every listed module must collect at least one test, every
	test must run exactly once, and a shard that fails or records no exit
	code must fail the step. Issue #9018 moved the step, unchanged, to
	tests-promote-stall-and-review. Issue #9363 moved it, unchanged, to
	tests-release-and-log-analysis. Issue #9966 moved it to orchestrate-poll,
	where its only change was the `strategy.job-index == 1` guard that kept
	it in one matrix group. Issue #10443 moved it back to
	tests-heal-plan-and-validation, which has no matrix, so the guard is
	gone again. Issue #10628 moved it on to tests-system-python, where the
	`strategy.job-index == 26` guard runs it after leg 26's shard only.
	"""

	def setUp(self) -> None:
		self.step = wiring_part1_step()
		self.run = self.step["run"]

	def green(self) -> dict[int, dict[str, str]]:
		return {n: {"txt": f"t{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(4)}

	def test_step_stays_in_its_job_on_one_leg(self) -> None:
		jobs = yaml.safe_load(expanded_ci_text())["jobs"]
		owners = [
			job_id
			for job_id, job in jobs.items()
			for step in job.get("steps", [])
			if step.get("name") == WIRING_PART1_STEP_NAME
		]
		self.assertEqual(owners, [WIRING_PART1_JOB_ID])
		# From #9966 until #10443 the step ran in one orchestrate-poll matrix
		# group and from #10443 unguarded in tests-heal-plan-and-validation.
		# Since #10628 it runs on one tests-system-python leg: no guard would
		# run it on all 32 legs, a wrong one on none.
		self.assertEqual(self.step.get("if"), f"strategy.job-index == {WIRING_PART1_SYSTEM_PYTHON_LEG}")
		self.assertIn(WIRING_PART1_SYSTEM_PYTHON_LEG, jobs[WIRING_PART1_JOB_ID]["strategy"]["matrix"]["system-python-shard"])
		self.assertIn("wg1_shards=4", self.run)

	def test_module_array_matches_the_constant_and_files_exist(self) -> None:
		array = re.search(r"wg1_modules=\((?P<mods>[^)]*)\)", self.run)
		self.assertIsNotNone(array)
		self.assertEqual(tuple(array.group("mods").split()), WIRING_PART1_MODULES)
		self.assertEqual(len(WIRING_PART1_MODULES), 44)
		self.assertEqual(len(set(WIRING_PART1_MODULES)), 44)
		for module in WIRING_PART1_MODULES:
			with self.subTest(module=module):
				self.assertTrue((REPO_ROOT / module).is_file(), module)

	def test_collection_error_strings_are_present(self) -> None:
		self.assertIn('--collect-only -q -p no:cacheprovider "${wg1_modules[@]}"', self.run)
		self.assertIn("Test collection failed for the wiring guard part 1 modules.", self.run)
		self.assertIn("No tests collected from ${wg1_module}.", self.run)
		self.assertIn("No tests collected from the wiring guard part 1 modules.", self.run)
		# The collect log reaches the job log prefixed, so its text cannot act
		# as a workflow command.
		self.assertIn("|| { sed 's/^/| /' /tmp/wiring_part1_collect.log;", self.run)
		self.assertNotIn("cat /tmp/wiring_part1_collect.log", self.run)

	def test_partition_expression_is_a_true_partition(self) -> None:
		match = WIRING_PART1_AWK_RE.search(self.run)
		self.assertIsNotNone(match)
		expression = match.group("expr").strip()
		self.assertEqual(expression, "NR % total == n")
		names = [f"tests/test_x.py::test_{i:03d}" for i in range(97)]
		for total in range(1, 7):
			with self.subTest(shards=total):
				collected: list[str] = []
				for n in range(total):
					collected.extend(ShardPartitionTest.shard(self, names, total, n, expression))
				self.assertCountEqual(collected, names)

	def test_partition_covers_the_real_test_functions(self) -> None:
		import ast

		names: list[str] = []
		for module in WIRING_PART1_MODULES:
			tree = ast.parse((REPO_ROOT / module).read_text(encoding="utf-8"))
			names.extend(
				f"{module}::{node.name}"
				for node in ast.walk(tree)
				if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
			)
		self.assertGreater(len(names), 0)
		expression = WIRING_PART1_AWK_RE.search(self.run).group("expr").strip()
		collected: list[str] = []
		for n in range(4):
			collected.extend(ShardPartitionTest.shard(self, names, 4, n, expression))
		self.assertCountEqual(collected, names)

	def test_every_process_is_reaped_before_any_is_judged(self) -> None:
		self.assertLess(self.run.index('wait "${wg1_pid}"'), self.run.index("wg1_ids=()"))
		self.assertLess(self.run.index('wait "${wg1_pid}"'), self.run.index('.rc" 2>/dev/null'))

	def test_filter_keeps_listed_modules_and_groups_parametrized_cases(self) -> None:
		modules = ["tests/test_a.py", "tests/test_b.py"]
		collect_log = (
			"tests/test_a.py::test_one\n"
			"tests/test_a.py::test_two[x]\n"
			"tests/test_a.py::test_two[y]\n"
			"tests/test_b.py::TestK::test_three\n"
			"tests/other_test_a.py::test_stray\n"
			"xtests/test_a.py::test_prefixed\n"
			"\n"
			"4 tests collected in 0.1s\n"
		)
		result, tests = run_wiring_part1_filter(self.run, modules, collect_log)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(
			tests,
			[
				"tests/test_a.py::test_one",
				"tests/test_a.py::test_two",
				"tests/test_b.py::TestK::test_three",
			],
		)
		self.assertIn("wiring guard part 1: 3 test functions across 4 shards", result.stdout)

	def test_module_without_collected_tests_fails(self) -> None:
		modules = ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]
		collect_log = "tests/test_b.py::test_one\n1 test collected in 0.1s\n"
		result, _tests = run_wiring_part1_filter(self.run, modules, collect_log)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::No tests collected from tests/test_a.py.\n", result.stdout)
		self.assertIn("::error::No tests collected from tests/test_c.py.\n", result.stdout)
		self.assertNotIn("tests/test_b.py.", result.stdout)
		self.assertNotIn("test functions across", result.stdout)

	def test_all_green_passes(self) -> None:
		result = run_wiring_part1_judge(self.run, self.green())
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertNotIn("failed", result.stdout)

	def test_failing_shard_fails_the_step_with_prefixed_tail(self) -> None:
		files = self.green()
		files[1] = {"txt": "t1\n", "log": "::error::forged\nFAILED x\n", "rc": "1\n"}
		result = run_wiring_part1_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::wiring guard part 1 shards failed: 1\n", result.stdout)
		tail = result.stdout[result.stdout.index("shard 1 failed; last 40 log lines"):]
		self.assertIn("| ::error::forged", tail)
		self.assertNotIn("\n::error::forged", tail)
		group = result.stdout[: result.stdout.index("shard 1 failed; last 40 log lines")]
		self.assertIn("| ::error::forged", group)
		self.assertNotIn("\n::error::forged", "\n" + group)

	def test_missing_rc_counts_as_failure(self) -> None:
		files = self.green()
		files[2] = {"txt": "t2\n", "log": "partial\n"}
		result = run_wiring_part1_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::wiring guard part 1 shards failed: 2\n", result.stdout)

	def test_non_numeric_rc_counts_as_failure(self) -> None:
		files = self.green()
		files[0] = {"txt": "t0\n", "log": "ok\n", "rc": "zero\n"}
		result = run_wiring_part1_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::wiring guard part 1 shards failed: 0\n", result.stdout)

	def test_empty_shard_is_skipped(self) -> None:
		files = self.green()
		del files[3]
		result = run_wiring_part1_judge(self.run, files)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertNotIn("shard 3", result.stdout)


# Steps moved from tests-release-and-log-analysis (budget-watch issue #7689):
# step name -> (matrix group that runs it, module paths its body names).
# The two group-2 steps moved out of the matrix again in #7697; see
# MOVED_POLL_GROUP_TWO_STEPS below. Both steps below moved from group 3 to
# group 4 in #9037; see MOVED_POLL_GROUP_THREE_9037_STEPS. #10956 moved them
# on to tests-system-python legs 6 and 4; see MOVED_POLL_GROUP_FOUR_10956_STEPS.
MOVED_RELEASE_STEPS = {
	"Orchestrator judges on the Claude engine tests (Phase 5c)": (
		4,
		("tests/test_orchestrator_judges_claude_engine.py",),
	),
	"Validation harness sandbox tests": (
		4,
		("tests/test_validation_harness_sandbox.py",),
	),
}


class MovedReleaseStepsContractTest(unittest.TestCase):
	"""Steps moved into the idle poll groups run once per CI run (#7689).

	`orchestrate-poll` is a multi-group matrix (5 groups since #8113), so each
	moved step needs a single-group guard: without it the step runs in every
	group, and a guard
	naming a group the matrix no longer has would silently never run it.
	"""

	def test_each_step_is_guarded_to_its_group(self) -> None:
		for name, (group, _modules) in MOVED_RELEASE_STEPS.items():
			with self.subTest(step=name):
				if poll_group_four_10956_guard(name) is not None:
					# #10956 moved it on to one tests-system-python leg.
					self.assertNotIn(name, GROUP_PINNED_STEPS)
					self.assertEqual(ci_workflow_step_10662(name)["if"], poll_group_four_10956_guard(name))
					continue
				self.assertEqual(poll_job_step(name)["if"], f"strategy.job-index == {group}")

	def test_guards_avoid_the_loaded_groups_and_stay_in_the_matrix(self) -> None:
		group_count = poll_group_count()
		for name, (group, _modules) in MOVED_RELEASE_STEPS.items():
			with self.subTest(step=name):
				if poll_group_four_10956_guard(name) is not None:
					# #10956 moved it out of the poll matrix; its leg is checked
					# by MovedPollGroupFour10956StepsContractTest.
					continue
				self.assertNotIn(group, (0, 1), "group 0 carries extra steps and group 1 carried the merge-train step until #7766")
				self.assertLess(group, group_count, "guard names a group the matrix does not run")

	def test_each_step_is_owned_only_by_the_poll_job(self) -> None:
		# Name kept for history; #10956 moved both steps on to tests-system-python.
		jobs = yaml.safe_load(expanded_ci_text())["jobs"]
		for name in MOVED_RELEASE_STEPS:
			with self.subTest(step=name):
				owners = [
					job_id
					for job_id, job in jobs.items()
					for step in job.get("steps", [])
					if step.get("name") == name
				]
				self.assertEqual(owners, [poll_group_four_10956_owner(name)])

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_group, modules) in MOVED_RELEASE_STEPS.items():
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertIn(module, ci_workflow_step_10662(name)["run"])
					self.assertTrue((REPO_ROOT / module).is_file(), module)


# Steps moved out of orchestrate-poll (2), which took 19m28s of its 20 minutes
# (run 39245970945, budget-watch issue #7697): step name -> (owning job id,
# module paths its body names). The promote-cycle step moved on to
# tests-promote-stall-and-review in #8278. #10432 moved the label propagation
# step on to tests-system-python, guarded to one leg (MOVED_PROMOTE_10432_STEPS).
MOVED_POLL_GROUP_TWO_STEPS = {
	# #10894 split this step's modules: the three below stay; the others run
	# on tests-system-python legs 28, 15 and 5 (MOVED_PROMOTE_10894_STEPS).
	# Since #11716 part 3 runs in tests-promote-stall-and-review, not leg 5.
	"Promote cycle and blocked-verdict unit tests": (
		"tests-promote-stall-and-review",
		(
			"tests/test_promote_main_cycle.py",
			"tests/test_stable_hold.py",
			"tests/test_implement_blocked_verdict_terminalizes.py",
		),
	),
	"Review-blocked judge label propagation contract test": (
		"tests-system-python",
		("tests/test_review_rb_judge_label_propagation.py",),
	),
}


class MovedPollGroupTwoStepsContractTest(unittest.TestCase):
	"""The steps moved out of orchestrate-poll (2) run once, in one job (#7697).

	The leftover orchestrate-poll `if: strategy.job-index == 2` guard must be
	gone. A step moved on to tests-system-python in #10432 carries exactly its
	one-leg guard (promote_10432_guard); every other step carries no guard.
	Do not delete a one-leg guard to match the test name: an unguarded step
	would run on every tests-system-python leg.
	"""

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		jobs = yaml.safe_load(expanded_ci_text())["jobs"]
		return [
			(job_id, step)
			for job_id, job in jobs.items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_its_job(self) -> None:
		for name, (job_id, _modules) in MOVED_POLL_GROUP_TWO_STEPS.items():
			with self.subTest(step=name):
				owners = [owner for owner, _step in self.owning_steps(name)]
				self.assertEqual(owners, [job_id])

	def test_each_step_has_no_matrix_guard(self) -> None:
		# Since #10432 a step moved on to tests-system-python carries exactly
		# its one-leg guard; every other step still has no guard.
		for name in MOVED_POLL_GROUP_TWO_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					if promote_10432_guard(name) is None:
						self.assertNotIn("if", step)
					else:
						self.assertEqual(step.get("if"), promote_10432_guard(name))

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_job_id, modules) in MOVED_POLL_GROUP_TWO_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertIn(module, steps[0][1]["run"])
					self.assertTrue((REPO_ROOT / module).is_file(), module)


# Steps moved out of tests-hooks-and-orchestrator, which took 15m06s of its 20
# minutes (run 39575950300, budget-watch issue #7798): step name -> (owning job
# id, module paths or tool directory its body names). The group-2 steps of the
# same move are in GROUP_PINNED_STEPS. Issue #8179 added three more steps.
# Issue #8268 moved the Node pair on to tests-heal-plan-and-validation.
# Issue #9018 moved the Node pair on to tests-release-and-log-analysis.
HOOKS_SOURCE_JOB_ID = "tests-hooks-and-orchestrator"
HOOKS_NODE_SETUP_STEP = "Set up Node 22 for the claude-pool-broker Worker tests"
HOOKS_VITEST_STEP = "claude-pool-broker Worker tests (vitest)"
MOVED_HOOKS_JOB_STEPS = {
	HOOKS_NODE_SETUP_STEP: ("tests-release-and-log-analysis", ()),
	HOOKS_VITEST_STEP: ("tests-release-and-log-analysis", ("tools/claude-pool-broker",)),
	# tests-hooks-and-orchestrator took 15m01s of its 20 minutes again (run
	# 40264887710, budget-watch issue #8179); these three steps moved,
	# unchanged, to tests-promote-stall-and-review. Issue #8771 moved
	# "Orchestrate lib unit tests" on to tests-heal-plan-and-validation.
	# Issue #8993 moved it on to tests-release-and-log-analysis.
	# Issue #10182 moved it on to orchestrate-poll group 3.
	# Issue #10662 moved it on to tests-system-python leg 2.
	"Orchestrate lib unit tests": (
		SYSTEM_PYTHON_JOB_ID_10587,
		(
			"tests/test_orchestrate_lib.py",
			"tests/test_task_state.py",
			"tests/test_task_state_unblock.py",
			"tests/test_blocker_check.py",
			"tests/test_codex_stall_guard_poller.py",
			"tests/test_orchestrate_force_tick.py",
			"tests/test_orchestrate_poll_follow_up.py",
			"tests/test_orchestrator_concurrency_caps.py",
		),
	),
	# Issue #9363 moved it on from tests-promote-stall-and-review.
	# Issue #9966 moved it on to orchestrate-poll group 1.
	"Judge Semble prefetch contract test": (
		"orchestrate-poll",
		(
			"tests/test_judge_semble_prefetch_contract.py",
			"tests/test_implement_semble_contract.py",
			"tests/test_record_id_format_contract.py",
			"tests/test_clarify_informal_detect.py",
			"tests/test_repo_root_helper.py",
			"tests/test_generate_resource_id.py",
			"tests/test_update_repo_tree.py",
			"tests/test_validate_semble_contract.py",
			"tests/test_mcp_handshake_probe.py",
			"tests/test_setup_serena_toml.py",
			"tests/test_serena_stats_emit.py",
			"tests/test_validate_process_template_mode.py",
			"tests/test_semble_workflow_parity_contract.py",
			"tests/test_smoke_alert_silencing_contract.py",
		),
	),
	# Issue #10248 moved it on to orchestrate-poll group 3.
	# Issue #10662 moved it on to tests-system-python leg 1.
	"Standalone clarify auto-decide tests (port P3)": (
		SYSTEM_PYTHON_JOB_ID_10587,
		(
			"tests/test_auto_decisions.py",
			"tests/test_clarify_respond_standalone.py",
			"tests/test_clarify_github_facts.py",
			"tests/test_clarify_sandbox_base_image_preseed.py",
			"tests/test_clarify_alert_triage_recommended_only.py",
		),
	),
}
MOVED_HOOKS_GROUP_TWO_STEPS = (
	"Isolated agent container tests (codex_isolated_exec.sh)",
	"Prebuilt sandbox image tests",
	"Review sandbox image build retry tests",
)


class MovedHooksJobStepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-hooks-and-orchestrator run once, in one job (#7798, #8179)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_its_job(self) -> None:
		for name, (job_id, _paths) in MOVED_HOOKS_JOB_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [job_id])

	def test_each_step_has_no_matrix_guard(self) -> None:
		for name in MOVED_HOOKS_JOB_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					# A step moved on into the orchestrate-poll matrix (#9966) keeps
					# its single group guard; every other step stays unguarded.
					# #10662 moved group 3's steps on to one tests-system-python
					# leg each, guarded to that leg.
					if poll_group_three_10662_guard(name) is not None:
						self.assertEqual(step.get("if"), poll_group_three_10662_guard(name))
					elif name in GROUP_PINNED_STEPS:
						self.assertEqual(step.get("if"), f"strategy.job-index == {GROUP_PINNED_STEPS[name]}")
					else:
						self.assertNotIn("if", step)

	def test_moved_step_modules_exist_and_are_named(self) -> None:
		for name, (_job_id, paths) in MOVED_HOOKS_JOB_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for path in paths:
				if (REPO_ROOT / path).is_dir():
					continue
				with self.subTest(step=name, module=path):
					self.assertTrue((REPO_ROOT / path).is_file(), path)
					self.assertIn(path, steps[0][1]["run"])

	def test_vitest_step_keeps_its_working_directory(self) -> None:
		steps = self.owning_steps(HOOKS_VITEST_STEP)
		self.assertEqual(len(steps), 1)
		step = steps[0][1]
		self.assertEqual(step["working-directory"], "tools/claude-pool-broker")
		self.assertIn("npx vitest run", step["run"])
		for path in MOVED_HOOKS_JOB_STEPS[HOOKS_VITEST_STEP][1]:
			self.assertTrue((REPO_ROOT / path).is_dir(), path)

	def test_node_setup_runs_before_vitest_in_the_same_job(self) -> None:
		job_id = MOVED_HOOKS_JOB_STEPS[HOOKS_VITEST_STEP][0]
		names = [step.get("name") for step in self.jobs()[job_id]["steps"]]
		self.assertLess(names.index(HOOKS_NODE_SETUP_STEP), names.index(HOOKS_VITEST_STEP))
		setup = self.jobs()[job_id]["steps"][names.index(HOOKS_NODE_SETUP_STEP)]
		self.assertEqual(str(setup["with"]["node-version"]), "22")

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[HOOKS_SOURCE_JOB_ID]["steps"]}
		for name in (*MOVED_HOOKS_JOB_STEPS, *MOVED_HOOKS_GROUP_TWO_STEPS):
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_group_two_steps_are_registered_as_group_pinned(self) -> None:
		# #10320 moved the isolated agent container step on to group 3; the
		# other two steps stay in group 2.
		# #10662 moved the isolated agent container step out of the matrix to
		# one tests-system-python leg; MovedPollGroupThree10662StepsContractTest
		# pins it there.
		for name in MOVED_HOOKS_GROUP_TWO_STEPS:
			expected_group = MOVED_POLL_GROUP_TWO_10320_STEPS.get(name, (2, ()))[0]
			with self.subTest(step=name):
				if poll_group_three_10662_guard(name) is not None:
					self.assertNotIn(name, GROUP_PINNED_STEPS)
					continue
				# #11181 moved the other two out of the matrix to one
				# tests-system-python leg each.
				if poll_group_two_11181_guard(name) is not None:
					self.assertNotIn(name, GROUP_PINNED_STEPS)
					self.assertEqual(ci_workflow_step_10662(name).get("if"), poll_group_two_11181_guard(name))
					continue
				self.assertEqual(GROUP_PINNED_STEPS.get(name), expected_group)


# Steps moved out of tests-release-and-log-analysis, which took 15m01s of its
# 20 minutes (run 40368173231, budget-watch issue #8208): step name -> module
# paths its body names. #8208 moved them to tests-heal-plan-and-validation; #9420
# moved them on to tests-hooks-and-orchestrator, so "HEAL" in the constant names
# below records where they first went, not where they run now.
RELEASE_TO_HEAL_SOURCE_JOB_ID = "tests-release-and-log-analysis"
RELEASE_TO_HEAL_TARGET_JOB_ID = "tests-hooks-and-orchestrator"
RELEASE_TO_HEAL_SETUP_STEP = "Install Python CI dependencies"
MOVED_RELEASE_TO_HEAL_STEPS = {
	"Mark-stable release-tag refspec contract test": (
		"tests/test_mark_stable_release_tag_refspec_contract.py",
	),
	"Release CI gate tests (stubbed gh; both release workflows)": (
		"tests/test_release_ci_gate.py",
	),
	"Cancelled CI sweep recovery tests": (
		"tests/test_ci_cancelled_rerun.py",
	),
	# Conflict-dispatch moved on to tests-hooks-and-orchestrator in #8993; see
	# MOVED_HEAL_8993_STEPS.
}


class MovedReleaseToHealStepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-release-and-log-analysis run once, in one job (#8208).

	They moved on from tests-heal-plan-and-validation to tests-hooks-and-orchestrator
	in #9420; the test method names are kept.
	"""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_heal_job(self) -> None:
		for name in MOVED_RELEASE_TO_HEAL_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[RELEASE_TO_HEAL_TARGET_JOB_ID],
				)

	def test_each_step_has_no_matrix_guard(self) -> None:
		for name in MOVED_RELEASE_TO_HEAL_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					self.assertNotIn("if", step)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, modules in MOVED_RELEASE_TO_HEAL_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[RELEASE_TO_HEAL_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_RELEASE_TO_HEAL_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_heal_job_setup(self) -> None:
		names = [step.get("name") for step in self.jobs()[RELEASE_TO_HEAL_TARGET_JOB_ID]["steps"]]
		setup_index = names.index(RELEASE_TO_HEAL_SETUP_STEP)
		for name in MOVED_RELEASE_TO_HEAL_STEPS:
			with self.subTest(step=name):
				self.assertLess(setup_index, names.index(name))


# Steps moved out of tests-release-and-log-analysis, which took 15m10s of its
# 20 minutes (run 40625105162, budget-watch issue #8245): step name -> module
# paths its body names. #10432 moved these steps on from
# tests-promote-stall-and-review to tests-system-python, each guarded to one
# leg (MOVED_PROMOTE_10432_STEPS).
RELEASE_TO_PROMOTE_SOURCE_JOB_ID = "tests-release-and-log-analysis"
RELEASE_TO_PROMOTE_TARGET_JOB_ID = "tests-system-python"
RELEASE_TO_PROMOTE_SETUP_STEP = "Install Python CI dependencies"
MOVED_RELEASE_TO_PROMOTE_STEPS = {
	"Test-and-mark-stable plan polling guard regression tests": (
		"tests/test_test_and_mark_stable_plan_polling_guard.py",
	),
	"Release smoke gate run-lookup regression tests": (
		"tests/test_release_smoke_run_lookup.py",
	),
	"Consumer secrets propagation contract tests": (
		"tests/test_propagate_consumer_secrets.py",
	),
	"Review autofix sweep stale-queued guard tests": (
		"tests/test_review_autofix_sweep_stale_queued.py",
	),
}


class MovedReleaseToPromoteStepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-release-and-log-analysis run once, in one job (#8245).

	Since #10432 that job is tests-system-python (RELEASE_TO_PROMOTE_TARGET_JOB_ID),
	not tests-promote-stall-and-review, and each step carries exactly its one-leg
	guard (promote_10432_guard). The method names predate that move.
	"""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_promote_job(self) -> None:
		for name in MOVED_RELEASE_TO_PROMOTE_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[RELEASE_TO_PROMOTE_TARGET_JOB_ID],
				)

	def test_each_step_has_no_matrix_guard(self) -> None:
		# Since #10432 each step carries only its one-leg tests-system-python guard.
		for name in MOVED_RELEASE_TO_PROMOTE_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					if promote_10432_guard(name) is None:
						self.assertNotIn("if", step)
					else:
						self.assertEqual(step.get("if"), promote_10432_guard(name))

	def test_each_step_still_names_its_modules(self) -> None:
		for name, modules in MOVED_RELEASE_TO_PROMOTE_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[RELEASE_TO_PROMOTE_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_RELEASE_TO_PROMOTE_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_promote_job_setup(self) -> None:
		names = [step.get("name") for step in self.jobs()[RELEASE_TO_PROMOTE_TARGET_JOB_ID]["steps"]]
		self.assertIn(RELEASE_TO_PROMOTE_SETUP_STEP, names, RELEASE_TO_PROMOTE_TARGET_JOB_ID)
		setup_index = names.index(RELEASE_TO_PROMOTE_SETUP_STEP)
		for name in MOVED_RELEASE_TO_PROMOTE_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(setup_index, names.index(name))

# Steps moved out of tests-release-and-log-analysis, which took 15m13s of its
# 20 minutes (run 40716905879, budget-watch issue #8268): step name -> module
# paths its body names. The Node pair of the same move is in
# MOVED_HOOKS_JOB_STEPS.
RELEASE_LOG_TO_HEAL_SOURCE_JOB_ID = "tests-release-and-log-analysis"
RELEASE_LOG_TO_HEAL_TARGET_JOB_ID = "tests-heal-plan-and-validation"
RELEASE_LOG_TO_HEAL_SETUP_STEP = "Install Python CI dependencies"
MOVED_RELEASE_LOG_TO_HEAL_STEPS = {
	# "Workflow log analysis contract tests" moved on to orchestrate-poll
	# group 2 in #10200, and on to tests-system-python leg 30 in #10587; see
	# MovedPollGroupTwo10587StepsContractTest.
	"Semantic cache unit tests": (
		"tests/test_semantic_cache.py",
	),
}


class MovedReleaseLogStepsToHealContractTest(unittest.TestCase):
	"""The steps moved out of tests-release-and-log-analysis run once, in one job (#8268)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def target_step_names(self) -> list:
		return [step.get("name") for step in self.jobs()[RELEASE_LOG_TO_HEAL_TARGET_JOB_ID]["steps"]]

	def test_each_step_is_owned_only_by_the_heal_job(self) -> None:
		for name in MOVED_RELEASE_LOG_TO_HEAL_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[RELEASE_LOG_TO_HEAL_TARGET_JOB_ID],
				)

	def test_each_step_has_no_matrix_guard(self) -> None:
		for name in MOVED_RELEASE_LOG_TO_HEAL_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					self.assertNotIn("if", step)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, modules in MOVED_RELEASE_LOG_TO_HEAL_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[RELEASE_LOG_TO_HEAL_SOURCE_JOB_ID]["steps"]}
		# Issue #9018 moved the Node pair back to this class's source job, so
		# only the steps that stayed in the heal job are checked here (two
		# then). Issue #10200 moved the workflow log analysis step on to
		# orchestrate-poll, so only the semantic cache step is left here.
		for name in MOVED_RELEASE_LOG_TO_HEAL_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_heal_job_setup(self) -> None:
		names = self.target_step_names()
		self.assertIn(RELEASE_LOG_TO_HEAL_SETUP_STEP, names, RELEASE_LOG_TO_HEAL_TARGET_JOB_ID)
		setup_index = names.index(RELEASE_LOG_TO_HEAL_SETUP_STEP)
		for name in MOVED_RELEASE_LOG_TO_HEAL_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(setup_index, names.index(name))

	def test_node_pair_runs_in_order_after_the_heal_job_setup(self) -> None:
		# The name is historical (#8268): issue #9018 moved the Node pair to
		# tests-release-and-log-analysis, so the job id comes from
		# MOVED_HOOKS_JOB_STEPS and the order check still holds there.
		job_id = MOVED_HOOKS_JOB_STEPS[HOOKS_VITEST_STEP][0]
		names = [step.get("name") for step in self.jobs()[job_id]["steps"]]
		for name in (RELEASE_LOG_TO_HEAL_SETUP_STEP, HOOKS_NODE_SETUP_STEP, HOOKS_VITEST_STEP):
			self.assertIn(name, names)
		self.assertLess(names.index(RELEASE_LOG_TO_HEAL_SETUP_STEP), names.index(HOOKS_NODE_SETUP_STEP))
		self.assertLess(names.index(HOOKS_NODE_SETUP_STEP), names.index(HOOKS_VITEST_STEP))


# Steps moved out of tests-hooks-and-orchestrator, which took 15m27s of its 20
# minutes (run 40752698170, budget-watch issue #8281): step name -> module
# paths its body names. They run before the release job's coverage gates.
HOOKS_TO_RELEASE_SOURCE_JOB_ID = "tests-hooks-and-orchestrator"
HOOKS_TO_RELEASE_TARGET_JOB_ID = "tests-release-and-log-analysis"
HOOKS_TO_RELEASE_SETUP_STEP = "Install Python CI dependencies"
HOOKS_TO_RELEASE_FIRST_COVERAGE_STEP = "Workflow log collector coverage gate"
MOVED_HOOKS_TO_RELEASE_STEPS = {
	"Claude engine selection and claude_run tests": (
		"tests/test_ai_engine.py",
		"tests/test_claude_engine_utility_roles.py",
		"tests/test_support_script_single_source.py",
	),
	"Single-issue security pass tests (port P1)": (
		"tests/test_single_issue_security_pass.py",
		"tests/test_review_security_hold_sweep.py",
	),
	"Review sandbox Claude role tests (Phase 5c)": (
		"tests/test_review_sandbox_claude_roles.py",
	),
	"Session automation retirement guard and retired labels/files tests": (
		"tests/test_no_session_automation.py",
		"tests/test_ai_labels_retired.py",
		"tests/test_update_workflows_retired_files.py",
		"tests/test_release_manifest.py",
		"tests/test_release_manifest_workflow_contract.py",
		"tests/test_verify_release_manifest.py",
		"tests/test_update_workflows_manifest_verify.py",
		"tests/test_update_workflows_pr_delivery.py",
		"tests/test_update_workflows_template_gate.py",
	),
}


class MovedHooksStepsToReleaseContractTest(unittest.TestCase):
	"""The steps moved out of tests-hooks-and-orchestrator run once, in one job (#8281)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def target_step_names(self) -> list:
		return [step.get("name") for step in self.jobs()[HOOKS_TO_RELEASE_TARGET_JOB_ID]["steps"]]

	def test_each_step_is_owned_only_by_the_release_job(self) -> None:
		# #10703 moved two of these steps on to tests-system-python, one leg each.
		for name in MOVED_HOOKS_TO_RELEASE_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[release_10703_owner(name, HOOKS_TO_RELEASE_TARGET_JOB_ID)],
				)

	def test_each_step_has_no_matrix_guard(self) -> None:
		for name in MOVED_HOOKS_TO_RELEASE_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					if release_10703_guard(name) is not None:
						self.assertEqual(step.get("if"), release_10703_guard(name))
					else:
						self.assertNotIn("if", step)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, modules in MOVED_HOOKS_TO_RELEASE_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[HOOKS_TO_RELEASE_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_HOOKS_TO_RELEASE_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_release_job_setup(self) -> None:
		names = self.target_step_names()
		self.assertIn(HOOKS_TO_RELEASE_SETUP_STEP, names, HOOKS_TO_RELEASE_TARGET_JOB_ID)
		setup_index = names.index(HOOKS_TO_RELEASE_SETUP_STEP)
		for name in MOVED_HOOKS_TO_RELEASE_STEPS:
			if release_10703_guard(name) is not None:
				# Ordering in tests-system-python is pinned by MovedRelease10703StepsContractTest.
				continue
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(setup_index, names.index(name))

	def test_moved_steps_run_before_the_coverage_gates(self) -> None:
		names = self.target_step_names()
		self.assertIn(HOOKS_TO_RELEASE_FIRST_COVERAGE_STEP, names)
		gate_index = names.index(HOOKS_TO_RELEASE_FIRST_COVERAGE_STEP)
		for name in MOVED_HOOKS_TO_RELEASE_STEPS:
			if release_10703_guard(name) is not None:
				continue
			with self.subTest(step=name):
				self.assertLess(names.index(name), gate_index)


# Steps moved out of tests-promote-stall-and-review, which took 15m33s of its
# 20 minutes (run 41042353484, budget-watch issue #8466): step name -> module
# paths its body names. The pick is an estimate from test and subprocess
# counts; the run's step timings were not readable. They run at the end of
# the release job, after its setup.
PROMOTE_8466_SOURCE_JOB_ID = "tests-promote-stall-and-review"
PROMOTE_8466_TARGET_JOB_ID = "tests-release-and-log-analysis"
PROMOTE_8466_SETUP_STEP = "Install Python CI dependencies"
MOVED_PROMOTE_8466_STEPS = {
	# "Validation bootstrap and family direct-run tests" left the release job
	# for orchestrate-poll (1) in #8777, moved on to group 2 in #8805 and to
	# tests-system-python leg 21 in #10587; its module list is in
	# MOVED_STATIC_8394_STEPS.
	"Review/judge/conflict strict-render contract test": (
		"tests/test_memory_record_schema.py",
		"tests/test_render_prompt_foundation.py",
		"tests/test_assemble_prompt.py",
		"tests/test_render_prompt_core_modes.py",
		"tests/test_render_prompt_review_judge_modes.py",
		"tests/test_render_prompt_validate_analytics_modes.py",
	),
	# "Review synthesize-smoke contract test" left the release job for
	# orchestrate-poll (0) in #8759 and moved on to
	# tests-hooks-and-orchestrator in #9046; its module list is in
	# MOVED_POLL_GROUP_ZERO_9046_STEPS.
}


class MovedPromote8466StepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-promote-stall-and-review run once, in the release job (#8466)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_release_job(self) -> None:
		for name in MOVED_PROMOTE_8466_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[PROMOTE_8466_TARGET_JOB_ID],
				)

	def test_each_step_has_no_matrix_guard(self) -> None:
		for name in MOVED_PROMOTE_8466_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					self.assertNotIn("if", step)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, modules in MOVED_PROMOTE_8466_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[PROMOTE_8466_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_PROMOTE_8466_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_release_job_setup(self) -> None:
		names = [step.get("name") for step in self.jobs()[PROMOTE_8466_TARGET_JOB_ID]["steps"]]
		self.assertIn(PROMOTE_8466_SETUP_STEP, names, PROMOTE_8466_TARGET_JOB_ID)
		setup_index = names.index(PROMOTE_8466_SETUP_STEP)
		for name in MOVED_PROMOTE_8466_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(setup_index, names.index(name))


# Steps moved out of tests-promote-stall-and-review, which took 16m02s of its
# 20 minutes (run 41704793081, budget-watch issue #8771): step name -> (target
# job id, module paths its body names). The pick is an estimate from test and
# subprocess counts; the run's step timings were not readable. The two steps
# first went to different jobs; issue #8993 moved "Orchestrate lib unit tests"
# on to tests-release-and-log-analysis, so both ran in that job until issue
# #9450 moved the triage step on to orchestrate-poll group 0. Issue #10182
# moved "Orchestrate lib unit tests" on to orchestrate-poll group 3, so both
# steps ran in the poll matrix again, in different groups, until #10523 moved
# the triage step out of the matrix to tests-heal-plan-and-validation; only
# "Orchestrate lib unit tests" still runs in the poll matrix.
PROMOTE_8771_SOURCE_JOB_ID = "tests-promote-stall-and-review"
PROMOTE_8771_SETUP_STEP = "Install Python CI dependencies"
MOVED_PROMOTE_8771_STEPS = {
	# Issue #8993 moved it on from tests-heal-plan-and-validation.
	# Issue #10182 moved it on to orchestrate-poll group 3.
	# Issue #10662 moved it on to tests-system-python leg 2.
	"Orchestrate lib unit tests": (
		SYSTEM_PYTHON_JOB_ID_10587,
		(
			"tests/test_orchestrate_lib.py",
			"tests/test_orchestrate_initial_state_v2.py",
			"tests/test_task_state.py",
			"tests/test_task_state_unblock.py",
			"tests/test_blocker_check.py",
			"tests/test_codex_stall_guard_poller.py",
			"tests/test_orchestrate_force_tick.py",
			"tests/test_orchestrate_poll_follow_up.py",
			"tests/test_orchestrator_concurrency_caps.py",
		),
	),
	# Issue #9450 moved it on to orchestrate-poll group 0; #10261 to group 2;
	# #10320 to group 1. #10523 moved it on to tests-heal-plan-and-validation,
	# #10628 to tests-system-python leg 27 (see MovedHeal10628StepsContractTest).
	"Check-failure triage workflow security tests": (
		SYSTEM_PYTHON_JOB_ID_10587,
		(
			"tests/test_check_failure_triage_workflow_security.py",
			"tests/test_check_failure_triage_post_stage.py",
		),
	),
}


class MovedPromote8771StepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-promote-stall-and-review run once, in their target jobs (#8771)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_its_target_job(self) -> None:
		for name, (job_id, _modules) in MOVED_PROMOTE_8771_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [job_id])

	def test_each_step_has_no_matrix_guard(self) -> None:
		# Since #10182 the orchestrate lib step runs in the orchestrate-poll
		# matrix; without its group guard it would run once per group. Since
		# #10523 the triage step runs in tests-heal-plan-and-validation, which
		# has no matrix, so it must carry no group guard. Since #10628 it runs
		# on one tests-system-python leg, guarded to that leg.
		for name in MOVED_PROMOTE_8771_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					if heal_10628_guard(name) is not None:
						self.assertEqual(step.get("if"), heal_10628_guard(name))
					elif poll_group_three_10662_guard(name) is not None:
						# #10662: one tests-system-python leg each.
						self.assertEqual(step.get("if"), poll_group_three_10662_guard(name))
					elif name in GROUP_PINNED_STEPS:
						group = GROUP_PINNED_STEPS[name]
						self.assertLess(group, poll_group_count())
						self.assertEqual(step.get("if"), f"strategy.job-index == {group}")
					else:
						self.assertNotIn("if", step)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_job_id, modules) in MOVED_PROMOTE_8771_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[PROMOTE_8771_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_PROMOTE_8771_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_target_job_setup(self) -> None:
		for name, (job_id, _modules) in MOVED_PROMOTE_8771_STEPS.items():
			names = [step.get("name") for step in self.jobs()[job_id]["steps"]]
			with self.subTest(step=name):
				self.assertIn(PROMOTE_8771_SETUP_STEP, names, job_id)
				self.assertIn(name, names)
				self.assertLess(names.index(PROMOTE_8771_SETUP_STEP), names.index(name))


# Steps moved out of tests-promote-stall-and-review, which took 21m25s of its
# 20 minutes (run 43138350536, budget-watch issue #9363): step name -> (target
# job id, module paths its body names). The run's step timings were not
# readable; the pick is an estimate from test and subprocess counts. The steps
# go to two jobs so that no single job takes all of them. The wiring guard
# part 1 modules are pinned by WIRING_PART1_MODULES and the Judge Semble
# modules by MOVED_HOOKS_JOB_STEPS.
PROMOTE_9363_SOURCE_JOB_ID = "tests-promote-stall-and-review"
PROMOTE_9363_SETUP_STEP = "Install Python CI dependencies"
MOVED_PROMOTE_9363_STEPS = {
	# Issue #9966 moved these two on to orchestrate-poll group 1.
	# Issue #10443 moved wiring guard part 1 on to tests-heal-plan-and-validation,
	# and #10628 on to tests-system-python leg 26.
	WIRING_PART1_STEP_NAME: (WIRING_PART1_JOB_ID, ()),
	"Judge Semble prefetch contract test": ("orchestrate-poll", ()),
	# Issue #10200 moved these three on to orchestrate-poll group 3, and
	# #10662 on to tests-system-python legs 25, 12 and 13.
	"Review conflict-resolve sandbox-only tests": (
		SYSTEM_PYTHON_JOB_ID_10587,
		("tests/test_review_conflict_resolve_sandbox_only.py",),
	),
	"Review conflict-resolve retry-prelude rendering contract test": (
		SYSTEM_PYTHON_JOB_ID_10587,
		("tests/test_review_conflict_resolve_retry_prelude_render.py",),
	),
	"Review-blocked judge security-pass helper tests": (
		SYSTEM_PYTHON_JOB_ID_10587,
		(
			"tests/test_review_rb_judge_security_pass.py",
			"tests/test_review_rb_judge_head_binding.py",
			"tests/test_review_enable_auto_merge_cdpath.py",
			"tests/test_review_rb_judge_draft_skip.py",
			"tests/test_rb_judge_incomplete_comment_context.py",
		),
	),
}


class MovedPromote9363StepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-promote-stall-and-review run once, in their target jobs (#9363)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_its_target_job(self) -> None:
		for name, (job_id, _modules) in MOVED_PROMOTE_9363_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [job_id])

	def test_each_step_has_no_matrix_guard(self) -> None:
		for name in MOVED_PROMOTE_9363_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					# A step moved on into the orchestrate-poll matrix (#9966) keeps
					# its single group guard, and one moved on to a
					# tests-system-python leg (#10628) its leg guard; every other
					# step stays unguarded.
					if heal_10628_guard(name) is not None:
						self.assertEqual(step.get("if"), heal_10628_guard(name))
					elif poll_group_three_10662_guard(name) is not None:
						# #10662: one tests-system-python leg each.
						self.assertEqual(step.get("if"), poll_group_three_10662_guard(name))
					elif name in GROUP_PINNED_STEPS:
						self.assertEqual(step.get("if"), f"strategy.job-index == {GROUP_PINNED_STEPS[name]}")
					else:
						self.assertNotIn("if", step)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_job_id, modules) in MOVED_PROMOTE_9363_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[PROMOTE_9363_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_PROMOTE_9363_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_target_job_setup(self) -> None:
		for name, (job_id, _modules) in MOVED_PROMOTE_9363_STEPS.items():
			names = [step.get("name") for step in self.jobs()[job_id]["steps"]]
			with self.subTest(step=name):
				self.assertIn(PROMOTE_9363_SETUP_STEP, names, job_id)
				self.assertIn(name, names)
				self.assertLess(names.index(PROMOTE_9363_SETUP_STEP), names.index(name))

	def test_no_target_is_the_source_job(self) -> None:
		for name, (job_id, _modules) in MOVED_PROMOTE_9363_STEPS.items():
			with self.subTest(step=name):
				self.assertNotEqual(job_id, PROMOTE_9363_SOURCE_JOB_ID)


# Steps moved out of tests-release-and-log-analysis, which took 19m01s of its
# 20 minutes (run 45035315687, budget-watch issue #9966): step name -> module
# paths its body names. The run's step timings were not readable; the pick is
# an estimate from test and subprocess counts; both steps were already in the
# job when it measured 15m19s (run 43352637124), so the cause of the rise to
# 19m01s is not identified. Both go to orchestrate-poll group 1, the job with
# the only 30-minute budget. The wiring guard part 1 modules are pinned by
# WIRING_PART1_MODULES.
RELEASE_9966_SOURCE_JOB_ID = "tests-release-and-log-analysis"
RELEASE_9966_TARGET_GROUP = 1
RELEASE_9966_SETUP_STEP = "Install Python CI dependencies"
MOVED_RELEASE_9966_STEPS = {
	# WIRING_PART1_STEP_NAME moved on to tests-heal-plan-and-validation in
	# #10443; see MovedPollGroupOne10443StepsContractTest.
	"Judge Semble prefetch contract test": (
		"tests/test_judge_semble_prefetch_contract.py",
		"tests/test_implement_semble_contract.py",
		"tests/test_record_id_format_contract.py",
		"tests/test_clarify_informal_detect.py",
		"tests/test_repo_root_helper.py",
		"tests/test_generate_resource_id.py",
		"tests/test_update_repo_tree.py",
		"tests/test_validate_semble_contract.py",
		"tests/test_mcp_handshake_probe.py",
		"tests/test_setup_serena_toml.py",
		"tests/test_serena_stats_emit.py",
		"tests/test_validate_process_template_mode.py",
		"tests/test_semble_workflow_parity_contract.py",
		"tests/test_smoke_alert_silencing_contract.py",
	),
}


class MovedRelease9966StepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-release-and-log-analysis run once, in orchestrate-poll (1) (#9966)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_poll_job(self) -> None:
		for name in MOVED_RELEASE_9966_STEPS:
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [POLL_JOB_ID])

	def test_each_step_is_guarded_to_its_group(self) -> None:
		for name in MOVED_RELEASE_9966_STEPS:
			with self.subTest(step=name):
				self.assertEqual(GROUP_PINNED_STEPS.get(name), RELEASE_9966_TARGET_GROUP)
				for _owner, step in self.owning_steps(name):
					self.assertEqual(step.get("if"), f"strategy.job-index == {RELEASE_9966_TARGET_GROUP}")

	def test_each_step_still_names_its_modules(self) -> None:
		for name, modules in MOVED_RELEASE_9966_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[RELEASE_9966_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_RELEASE_9966_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_poll_job_setup(self) -> None:
		names = [step.get("name") for step in self.jobs()[POLL_JOB_ID]["steps"]]
		for name in MOVED_RELEASE_9966_STEPS:
			with self.subTest(step=name):
				self.assertIn(RELEASE_9966_SETUP_STEP, names)
				self.assertIn(name, names)
				self.assertLess(names.index(RELEASE_9966_SETUP_STEP), names.index(name))


# Steps moved out of tests-promote-stall-and-review, which took 15m57s of its
# 20 minutes (run 46098026068, budget-watch issue #10248): step name -> module
# paths its body names. The run's step timings were not readable (statuses
# only); the pick is an estimate from test and subprocess counts (about 207
# tests and about 173 subprocess or bash call sites together), not a
# measurement. All three go to orchestrate-poll group 3: the poll job has the
# only 30-minute budget, group 3 pinned only the single-file module step and
# #10182's "Orchestrate lib unit tests" when this was planned (its headroom is
# unmeasured), and group 1 already took #9966's steps. #10200 later also moved
# three steps to group 3, so the merged group carries 8 guarded steps, more
# than any other group, and #10320 moved the isolated agent container step
# there too (9 guarded steps); its combined time is unmeasured. The sharded "Promote cycle and
# blocked-verdict unit tests" step stays in the source job.
PROMOTE_10248_SOURCE_JOB_ID = "tests-promote-stall-and-review"
PROMOTE_10248_TARGET_GROUP = 3
PROMOTE_10248_SETUP_STEP = "Install Python CI dependencies"
MOVED_PROMOTE_10248_STEPS = {
	"Review autofix step-script contract and workflow file size guard tests": (
		"tests/test_review_autofix_step_scripts_contract.py",
		"tests/test_workflow_file_size_limit.py",
		"tests/test_implement_step_scripts_contract.py",
		"tests/test_test_and_mark_stable_step_scripts_contract.py",
	),
	"Review autofix retired Claude-fixer hand-off and validate target_ref contract tests": (
		"tests/test_review_autofix_claude_fixer_mode.py",
		"tests/test_validate_target_ref_input.py",
	),
	"Standalone clarify auto-decide tests (port P3)": (
		"tests/test_auto_decisions.py",
		"tests/test_clarify_respond_standalone.py",
		"tests/test_clarify_github_facts.py",
		"tests/test_clarify_sandbox_base_image_preseed.py",
	),
}


class MovedPromote10248StepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-promote-stall-and-review run once, in orchestrate-poll (3) (#10248)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_poll_job(self) -> None:
		# Name kept for history; #10662 moved group 3's steps on to
		# tests-system-python.
		for name in MOVED_PROMOTE_10248_STEPS:
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [poll_group_three_10662_owner(name)])

	def test_each_step_is_guarded_to_its_group(self) -> None:
		# A guard naming a group the matrix does not run would skip the step silently.
		self.assertLess(PROMOTE_10248_TARGET_GROUP, poll_group_count())
		for name in MOVED_PROMOTE_10248_STEPS:
			with self.subTest(step=name):
				if poll_group_three_10662_guard(name) is not None:
					# #10662 moved these on to one tests-system-python leg each.
					self.assertNotIn(name, GROUP_PINNED_STEPS)
					for _owner, step in self.owning_steps(name):
						self.assertEqual(step.get("if"), poll_group_three_10662_guard(name))
					continue
				self.assertEqual(GROUP_PINNED_STEPS.get(name), PROMOTE_10248_TARGET_GROUP)
				for _owner, step in self.owning_steps(name):
					self.assertEqual(step.get("if"), f"strategy.job-index == {PROMOTE_10248_TARGET_GROUP}")

	def test_each_step_still_names_its_modules(self) -> None:
		for name, modules in MOVED_PROMOTE_10248_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[PROMOTE_10248_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_PROMOTE_10248_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_poll_job_setup(self) -> None:
		# Name kept for history; since #10662 the order is checked in each
		# step's current owner job.
		for name in MOVED_PROMOTE_10248_STEPS:
			names = [step.get("name") for step in self.jobs()[poll_group_three_10662_owner(name)]["steps"]]
			with self.subTest(step=name):
				self.assertIn(PROMOTE_10248_SETUP_STEP, names)
				self.assertIn(name, names)
				self.assertLess(names.index(PROMOTE_10248_SETUP_STEP), names.index(name))


# Steps moved out of tests-release-and-log-analysis, which took 18m23s of its
# 20 minutes (run 45766722607, budget-watch issue #10182, re-issued from
# #10162): step name -> (orchestrate-poll group, module paths its body names).
# The run's step timings were not readable; the pick is an estimate from test
# and subprocess counts: the two heaviest steps of that job that run their
# tests one after another and can move whole. They go to two different groups
# of the job with the only 30-minute budget; neither is the last group, whose
# steps LAST_GROUP_PINNED_STEPS locks. #10261 moved the post-Codex recovery
# step on from group 0 to group 2, so RELEASE_10182_GROUP_ZERO_STEPS is empty.
# #10587 moved the post-Codex recovery step out of the poll matrix to
# tests-system-python leg 18; see MovedPollGroupTwo10587StepsContractTest.
RELEASE_10182_SOURCE_JOB_ID = "tests-release-and-log-analysis"
RELEASE_10182_SETUP_STEP = "Install Python CI dependencies"
MOVED_RELEASE_10182_STEPS = {
	"Orchestrate lib unit tests": (
		3,
		(
			"tests/test_orchestrate_lib.py",
			"tests/test_orchestrate_initial_state_v2.py",
			"tests/test_orchestrate_state_v2_compression.py",
			"tests/test_task_state.py",
			"tests/test_task_state_unblock.py",
			"tests/test_blocker_check.py",
			"tests/test_codex_stall_guard_poller.py",
			"tests/test_orchestrate_force_tick.py",
			"tests/test_orchestrate_poll_follow_up.py",
			"tests/test_orchestrator_concurrency_caps.py",
		),
	),
	# "Implement post-Codex recovery unit tests" went to group 0 here, to
	# group 2 in #10261 and to tests-system-python leg 18 in #10587; see
	# MovedPollGroupTwo10587StepsContractTest.
}
RELEASE_10182_GROUP_ZERO_STEPS = tuple(
	name for name, (group, _modules) in MOVED_RELEASE_10182_STEPS.items() if group == 0
)


class MovedRelease10182StepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-release-and-log-analysis run once, in one orchestrate-poll group (#10182)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_poll_job(self) -> None:
		# Name kept for history; #10662 moved group 3's steps on to
		# tests-system-python.
		for name in MOVED_RELEASE_10182_STEPS:
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [poll_group_three_10662_owner(name)])

	def test_each_step_is_guarded_to_its_group(self) -> None:
		last_group = poll_group_count() - 1
		for name, (group, _modules) in MOVED_RELEASE_10182_STEPS.items():
			with self.subTest(step=name):
				if poll_group_three_10662_guard(name) is not None:
					# #10662 moved it on to one tests-system-python leg.
					self.assertNotIn(name, GROUP_PINNED_STEPS)
					for _owner, step in self.owning_steps(name):
						self.assertEqual(step.get("if"), poll_group_three_10662_guard(name))
					continue
				self.assertEqual(GROUP_PINNED_STEPS.get(name), group)
				self.assertLess(group, poll_group_count(), "guard names a group the matrix does not run")
				if group == last_group:
					self.assertIn(name, LAST_GROUP_PINNED_STEPS)
				for _owner, step in self.owning_steps(name):
					self.assertEqual(step.get("if"), f"strategy.job-index == {group}")

	def test_the_steps_go_to_different_groups(self) -> None:
		groups = [group for group, _modules in MOVED_RELEASE_10182_STEPS.values()]
		self.assertEqual(len(groups), len(set(groups)))

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_group, modules) in MOVED_RELEASE_10182_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_each_module_runs_once_in_ci(self) -> None:
		# A module left behind in the release job would run twice per CI run.
		text = expanded_ci_text()
		for name, (_group, modules) in MOVED_RELEASE_10182_STEPS.items():
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertEqual(len(re.findall(rf"\b{re.escape(module)}\b", text)), 1, module)

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[RELEASE_10182_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_RELEASE_10182_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_poll_job_setup(self) -> None:
		# Name kept for history; since #10662 the order is checked in each
		# step's current owner job.
		for name in MOVED_RELEASE_10182_STEPS:
			names = [step.get("name") for step in self.jobs()[poll_group_three_10662_owner(name)]["steps"]]
			with self.subTest(step=name):
				self.assertIn(RELEASE_10182_SETUP_STEP, names)
				self.assertIn(name, names)
				self.assertLess(names.index(RELEASE_10182_SETUP_STEP), names.index(name))


# Steps moved out of tests-heal-plan-and-validation, which took 16m08s of its
# 20 minutes (run 42373283876, budget-watch issue #8993): step name -> (target
# job id, module paths its body names). The run's step timings were not
# readable; the pick is the heal job's slowest unsplit steps in the planning
# sandbox, an estimate. #8993 split them across two jobs so that no single job
# took all of them; #9078 moved the two in tests-hooks-and-orchestrator on, so
# all three ran in tests-release-and-log-analysis until #10182 moved
# "Orchestrate lib unit tests" on to orchestrate-poll group 3.
HEAL_8993_SOURCE_JOB_ID = "tests-heal-plan-and-validation"
HEAL_8993_SETUP_STEP = "Install Python CI dependencies"
MOVED_HEAL_8993_STEPS = {
	# Issue #10182 moved it on to orchestrate-poll group 3.
	# Issue #10662 moved it on to tests-system-python leg 2.
	"Orchestrate lib unit tests": (
		SYSTEM_PYTHON_JOB_ID_10587,
		(
			"tests/test_orchestrate_lib.py",
			"tests/test_orchestrate_initial_state_v2.py",
			"tests/test_task_state.py",
			"tests/test_task_state_unblock.py",
			"tests/test_blocker_check.py",
			"tests/test_codex_stall_guard_poller.py",
			"tests/test_orchestrate_force_tick.py",
			"tests/test_orchestrate_poll_follow_up.py",
			"tests/test_orchestrator_concurrency_caps.py",
		),
	),
	# Issue #9078 moved it on to tests-release-and-log-analysis.
	"Merge-base freshness gate (pr_checks_lib) tests": (
		"tests-release-and-log-analysis",
		("tests/test_pr_base_freshness_gate.py",),
	),
	# Issue #9078 moved it on to tests-release-and-log-analysis.
	"Conflict-dispatch active-run visibility contract tests": (
		"tests-release-and-log-analysis",
		(
			"tests/test_conflict_dispatch_active_run_visibility.py",
			"tests/test_review_dispatch_default_branch.py",
		),
	),
}


class MovedHeal8993StepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-heal-plan-and-validation run once, in their target jobs (#8993)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_its_target_job(self) -> None:
		for name, (job_id, _modules) in MOVED_HEAL_8993_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [job_id])

	def test_each_step_has_no_matrix_guard(self) -> None:
		# Since #10182 the orchestrate lib step runs in the orchestrate-poll
		# matrix; without its group guard it would run once per group. Since
		# #10662 it runs on one tests-system-python leg, guarded to that leg.
		for name in MOVED_HEAL_8993_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					if poll_group_three_10662_guard(name) is not None:
						self.assertEqual(step.get("if"), poll_group_three_10662_guard(name))
					elif name in GROUP_PINNED_STEPS:
						group = GROUP_PINNED_STEPS[name]
						self.assertLess(group, poll_group_count())
						self.assertEqual(step.get("if"), f"strategy.job-index == {group}")
					else:
						self.assertNotIn("if", step)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_job_id, modules) in MOVED_HEAL_8993_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[HEAL_8993_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_HEAL_8993_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_target_job_setup(self) -> None:
		for name, (job_id, _modules) in MOVED_HEAL_8993_STEPS.items():
			names = [step.get("name") for step in self.jobs()[job_id]["steps"]]
			with self.subTest(step=name):
				self.assertIn(HEAL_8993_SETUP_STEP, names, job_id)
				self.assertIn(name, names)
				self.assertLess(names.index(HEAL_8993_SETUP_STEP), names.index(name))

	def test_no_target_is_the_source_job(self) -> None:
		for name, (job_id, _modules) in MOVED_HEAL_8993_STEPS.items():
			with self.subTest(step=name):
				self.assertNotEqual(job_id, HEAL_8993_SOURCE_JOB_ID)


# Steps moved out of tests-heal-plan-and-validation, which took 17m59s of its
# 20 minutes (run 42413379208, budget-watch issue #9018): step name -> (target
# job id, paths its body names). The run's step timings were not readable; the
# pick is the heal job's heaviest steps that can move, an estimate. The wiring
# guard part 1 modules are pinned by WIRING_PART1_MODULES. The steps went to two
# jobs so that no single job took both moves; issue #9363 later moved part 1
# on to the Node pair's job.
HEAL_9018_SOURCE_JOB_ID = "tests-heal-plan-and-validation"
HEAL_9018_SETUP_STEP = "Install Python CI dependencies"
MOVED_HEAL_9018_STEPS = {
	# WIRING_PART1_STEP_NAME: #9363 moved it on from
	# tests-promote-stall-and-review, #9966 to orchestrate-poll group 1, and
	# #10443 back to tests-heal-plan-and-validation, this move's source job,
	# so the left-the-source and target checks no longer apply to it; see
	# MovedPollGroupOne10443StepsContractTest.
	HOOKS_NODE_SETUP_STEP: ("tests-release-and-log-analysis", ()),
	HOOKS_VITEST_STEP: ("tests-release-and-log-analysis", ("tools/claude-pool-broker",)),
}


class MovedHeal9018StepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-heal-plan-and-validation run once, in their target jobs (#9018)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_its_target_job(self) -> None:
		for name, (job_id, _paths) in MOVED_HEAL_9018_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [job_id])

	def test_each_step_has_no_matrix_guard(self) -> None:
		for name in MOVED_HEAL_9018_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					# A step moved on into the orchestrate-poll matrix (#9966) keeps
					# its single group guard; every other step stays unguarded.
					# #10662 moved group 3's steps on to one tests-system-python
					# leg each, guarded to that leg.
					if poll_group_three_10662_guard(name) is not None:
						self.assertEqual(step.get("if"), poll_group_three_10662_guard(name))
					elif name in GROUP_PINNED_STEPS:
						self.assertEqual(step.get("if"), f"strategy.job-index == {GROUP_PINNED_STEPS[name]}")
					else:
						self.assertNotIn("if", step)

	def test_named_directories_exist(self) -> None:
		for name, (_job_id, paths) in MOVED_HEAL_9018_STEPS.items():
			for path in paths:
				with self.subTest(step=name, path=path):
					self.assertTrue((REPO_ROOT / path).is_dir(), path)

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[HEAL_9018_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_HEAL_9018_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_target_job_setup(self) -> None:
		for name, (job_id, _paths) in MOVED_HEAL_9018_STEPS.items():
			names = [step.get("name") for step in self.jobs()[job_id]["steps"]]
			with self.subTest(step=name):
				self.assertIn(HEAL_9018_SETUP_STEP, names, job_id)
				self.assertIn(name, names)
				self.assertLess(names.index(HEAL_9018_SETUP_STEP), names.index(name))

	def test_no_target_is_the_source_job(self) -> None:
		for name, (job_id, _paths) in MOVED_HEAL_9018_STEPS.items():
			with self.subTest(step=name):
				self.assertNotEqual(job_id, HEAL_9018_SOURCE_JOB_ID)

	def test_part1_target_agrees_with_the_9363_move(self) -> None:
		# Issue #9018 sent these steps to two jobs. Issue #9363 moved wiring
		# guard part 1 on to the Node pair's job, so the two-job check no
		# longer holds. Since #10443 part 1 is back in this move's source job
		# and has left MOVED_HEAL_9018_STEPS, so the #9363 registry and the
		# part 1 sharding test must name the same job for it.
		self.assertNotIn(WIRING_PART1_STEP_NAME, MOVED_HEAL_9018_STEPS)
		self.assertEqual(
			MOVED_PROMOTE_9363_STEPS[WIRING_PART1_STEP_NAME][0],
			WIRING_PART1_JOB_ID,
		)

# Steps moved out of tests-release-and-log-analysis, which took 15m14s of its
# 20 minutes (run 40750326439, budget-watch issue #8278): step name -> (new job
# id, module paths its body names). The pick is an estimate. The promote-cycle
# step's modules are pinned by PromoteCycleStepContractTest. The collector and
# analyzer coverage gates stay in the source job, which runs Inventory parity
# (tests/test_ci_inventory_parity_order_contract.py).
RELEASE_8278_SOURCE_JOB_ID = "tests-release-and-log-analysis"
RELEASE_8278_SETUP_STEP = "Install Python CI dependencies"
MOVED_RELEASE_8278_STEPS = {
	"Promote cycle and blocked-verdict unit tests": ("tests-promote-stall-and-review", ()),
	"Workflow scenario trace renderer coverage gate": (
		"tests-hooks-and-orchestrator",
		("tests/test_render_scenario_trace.py", "scripts/render_scenario_trace.py"),
	),
}


class MovedRelease8278StepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-release-and-log-analysis run once, in one job (#8278)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_its_target_job(self) -> None:
		for name, (job_id, _modules) in MOVED_RELEASE_8278_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [job_id])

	def test_each_step_has_no_matrix_guard(self) -> None:
		for name in MOVED_RELEASE_8278_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					self.assertNotIn("if", step)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_job_id, modules) in MOVED_RELEASE_8278_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[RELEASE_8278_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_RELEASE_8278_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_target_job_setup(self) -> None:
		for name, (job_id, _modules) in MOVED_RELEASE_8278_STEPS.items():
			names = [step.get("name") for step in self.jobs()[job_id]["steps"]]
			with self.subTest(step=name):
				self.assertIn(RELEASE_8278_SETUP_STEP, names, job_id)
				self.assertIn(name, names)
				self.assertLess(names.index(RELEASE_8278_SETUP_STEP), names.index(name))


# Steps moved out of tests-heal-plan-and-validation, which took 15m06s of its 20 minutes (run 40750326439, budget-watch issue #8279): step name -> module paths its body names.
HEAL_TO_RELEASE_SOURCE_JOB_ID = "tests-heal-plan-and-validation"
HEAL_TO_RELEASE_TARGET_JOB_ID = "tests-release-and-log-analysis"
HEAL_TO_RELEASE_SETUP_STEP = "Install Python CI dependencies"
MOVED_HEAL_TO_RELEASE_STEPS = {
	"Validate process cross-cycle escalation unit tests": (
		"tests/test_validate_process_cross_cycle_escalation.py",
		"tests/test_validate_process_owner_routing.py",
	),
	"Activation verification tests (port P4)": (
		"tests/test_activation_verify.py",
		"tests/test_operator_step_issue.py",
	),
	# "Clarify loop guard unit tests" left the release job for
	# orchestrate-poll (0) in #8777 and moved on to
	# tests-hooks-and-orchestrator in #9046; its module list is in
	# MOVED_POLL_GROUP_ZERO_9046_STEPS.
	"Implement files_touched scope guard unit tests": (
		"tests/test_files_touched_scope_guard.py",
	),
}


class MovedHealToReleaseStepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-heal-plan-and-validation run once, in one job (#8279)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_release_job(self) -> None:
		# #10703 moved the activation step on to tests-system-python leg 19.
		for name in MOVED_HEAL_TO_RELEASE_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[release_10703_owner(name, HEAL_TO_RELEASE_TARGET_JOB_ID)],
				)

	def test_each_step_has_no_matrix_guard(self) -> None:
		for name in MOVED_HEAL_TO_RELEASE_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					if release_10703_guard(name) is not None:
						self.assertEqual(step.get("if"), release_10703_guard(name))
					else:
						self.assertNotIn("if", step)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, modules in MOVED_HEAL_TO_RELEASE_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[HEAL_TO_RELEASE_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_HEAL_TO_RELEASE_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_release_job_setup(self) -> None:
		names = [step.get("name") for step in self.jobs()[HEAL_TO_RELEASE_TARGET_JOB_ID]["steps"]]
		self.assertIn(HEAL_TO_RELEASE_SETUP_STEP, names, HEAL_TO_RELEASE_TARGET_JOB_ID)
		setup_index = names.index(HEAL_TO_RELEASE_SETUP_STEP)
		for name in MOVED_HEAL_TO_RELEASE_STEPS:
			if release_10703_guard(name) is not None:
				# Ordering in tests-system-python is pinned by MovedRelease10703StepsContractTest.
				continue
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(setup_index, names.index(name))


VALIDATION_SELFTEST_STEP = "Validation self-test unit tests"
VALIDATION_SELFTEST_MODULES = (
	"tests/test_validation_selftest_runner.py",
	"tests/test_validation_selftest_status.py",
	"tests/test_nightly_validation_selftest_workflow_contract.py",
	"tests/test_validation_refresh_runner.py",
	"tests/test_validation_discovery_bootstrap.py",
	"tests/test_validation_refresh_workflow_contract.py",
	"tests/test_workflow_checkout_integration_ref_audit.py",
	"tests/test_resolve_integration_ref_ci_triage.py",
	"tests/test_drift_audit_job.py",
	"tests/test_security_audit_workflow_contract.py",
	"tests/test_security_audit_upstream_report.py",
	"tests/test_security_audit_prompt_policy.py",
	"tests/test_audit_consumer_drift.py",
	"tests/test_workflow_integrity.py",
	"tests/test_fingerprint_quarantine.py",
	"tests/test_review_conflict_resolve_retry_state.py",
	"tests/test_touched_set_symlink_aware.py",
	"tests/test_consumer_artifact_cleanup_preserves_tracked.py",
	"tests/test_verify_integration_fingerprints_tiers.py",
	"tests/test_verify_integration_fingerprints_post_capture_evolution.py",
	"tests/test_verify_integration_fingerprints_resolver_union.py",
)
# VALIDATION_SELFTEST_MODULES is kept as it is for
# MovedPollGroupThree8472StepsContractTest. It lists 21 paths while the step
# runs 25 commands: VALIDATION_SELFTEST_COMMANDS below (budget-watch issue
# #9362) also covers tests/test_review_conflict_resolve_terminal_record.py,
# tests/test_review_conflict_resolve_provenance.py (#9842),
# tests/test_review_conflict_modify_delete.py (#9886) and
# tests/test_epochrealtime_ms_clock.py (#9252), which this tuple leaves out.
# The step's command table, (kind, path) in the original order: "py" runs
# `python3 <path>` and "pytest" runs `python3 -m pytest -q -p no:cacheprovider
# <path>`, as the sequential body did before #9362.
VALIDATION_SELFTEST_COMMANDS = (
	("py", "tests/test_validation_selftest_runner.py"),
	("py", "tests/test_validation_selftest_status.py"),
	("py", "tests/test_nightly_validation_selftest_workflow_contract.py"),
	("py", "tests/test_validation_refresh_runner.py"),
	("py", "tests/test_validation_discovery_bootstrap.py"),
	("py", "tests/test_validation_refresh_workflow_contract.py"),
	("py", "tests/test_workflow_checkout_integration_ref_audit.py"),
	("pytest", "tests/test_resolve_integration_ref_ci_triage.py"),
	("py", "tests/test_drift_audit_job.py"),
	("py", "tests/test_security_audit_workflow_contract.py"),
	("pytest", "tests/test_security_audit_upstream_report.py"),
	("py", "tests/test_security_audit_prompt_policy.py"),
	("py", "tests/test_audit_consumer_drift.py"),
	("pytest", "tests/test_workflow_integrity.py"),
	("py", "tests/test_fingerprint_quarantine.py"),
	("py", "tests/test_review_conflict_resolve_retry_state.py"),
	("pytest", "tests/test_review_conflict_resolve_terminal_record.py"),
	("pytest", "tests/test_review_conflict_resolve_provenance.py"),
	("pytest", "tests/test_review_conflict_modify_delete.py"),
	("pytest", "tests/test_epochrealtime_ms_clock.py"),
	("pytest", "tests/test_touched_set_symlink_aware.py"),
	("py", "tests/test_consumer_artifact_cleanup_preserves_tracked.py"),
	("py", "tests/test_verify_integration_fingerprints_tiers.py"),
	("py", "tests/test_verify_integration_fingerprints_post_capture_evolution.py"),
	("py", "tests/test_verify_integration_fingerprints_resolver_union.py"),
)
# Lane 0 runs this module alone (about six minutes observed in run 41097621008).
VALIDATION_SELFTEST_LANE0_MODULE = "tests/test_security_audit_workflow_contract.py"
VALIDATION_SELFTEST_LANE_COUNT = 4


# Steps moved out of static-checks, which took 11m17s of its 15 minutes (run
# 40954844196, budget-watch issue #8394): step name -> (new job id, module
# paths its body names). The pick is an estimate from test and subprocess
# counts; the run's step timings were not readable. The orchestrate-poll
# step's group guard is checked through GROUP_PINNED_STEPS.
STATIC_8394_SOURCE_JOB_ID = "static-checks"
STATIC_8394_SETUP_STEP = "Install Python CI dependencies"
MOVED_STATIC_8394_STEPS = {
	# Issue #9078 moved it on to tests-release-and-log-analysis.
	# Issue #10182 moved it on to orchestrate-poll group 0, #10261 to group 2
	# and #10587 to tests-system-python leg 18.
	"Implement post-Codex recovery unit tests": (
		SYSTEM_PYTHON_JOB_ID_10587,
		("tests/test_implement_post_codex_recovery.py",),
	),
	# "Validation self-test unit tests" moved on to orchestrate-poll (3), then
	# back to static-checks in budget-watch issue #8472; see
	# MOVED_POLL_GROUP_THREE_8472_STEPS.
	# Moved again, from tests-promote-stall-and-review to the release job (#8466).
	# Moved on to orchestrate-poll (group 1) in budget-watch issue #8777, and
	# on to group 2 in budget-watch issue #8805, and on to tests-system-python
	# leg 21 in budget-watch issue #10587.
	"Validation bootstrap and family direct-run tests": (
		SYSTEM_PYTHON_JOB_ID_10587,
		(
			"tests/test_validate_workflow_validate_bootstrap.py",
			"tests/test_codex_thread_reuse_core.py",
			"tests/test_codex_skip_git_repo_check_contract.py",
			"tests/test_codex_stall_guard_scripts.py",
			"tests/test_workspace_init.py",
			"tests/test_workspace_safety_check.py",
			"tests/test_workspace_hooks.py",
			"tests/test_workspace_cache_maintenance.py",
			"tests/test_family_node_runtime.py",
			"tests/test_orchestrate_poll_workflow_contract.py",
			"tests/test_orchestrate_poll_tracking_issue_list_limit.py",
			"tests/test_workflow_overlay_orchestrator.py",
			"tests/test_workflow_overlay_core.py",
		),
	),
}


# Step moved out of tests-heal-plan-and-validation, which took 15m10s of its 20 minutes (run 40954844196, budget-watch issue #8395): step name -> module paths its body names.
# It first went to tests-hooks-and-orchestrator, then to tests-release-and-log-analysis (budget-watch issue #8730), and now runs in orchestrate-poll (1) (budget-watch issue #8759).
HEAL_TO_HOOKS_SOURCE_JOB_ID = "tests-heal-plan-and-validation"
# moved on to tests-release-and-log-analysis in budget-watch issue #8730; constant name kept
# moved on to orchestrate-poll (group 1) in budget-watch issue #8759; constant name kept
# group 0 since #10443 (GROUP_PINNED_STEPS held the group)
# moved on to tests-system-python leg 16 in #10695; constant name kept
# (MOVED_POLL_GROUP_ZERO_10695_STEPS holds the leg)
HEAL_TO_HOOKS_TARGET_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
HEAL_TO_HOOKS_SETUP_STEP = "Install Python CI dependencies"
MOVED_HEAL_TO_HOOKS_STEPS = {
	"Review autofix review-pipeline plumbing contract test": (
		"tests/test_review_autofix_review_pipeline_contract.py",
		"tests/test_review_pr_tree_python_isolation.py",
		"tests/test_review_autofix_merge_precheck.py",
		"tests/test_review_autofix_terminal_same_head_gate.py",
		"tests/test_slop_scan_local.py",
		"tests/test_review_autofix_editor_noop_cascade_contract.py",
		"tests/test_review_editor_sandbox_excluded_escalation.py",
		"tests/test_validate_editor_audit.py",
		"tests/test_review_apply_fixes_reviewer_manifest_validation.py",
	),
}


class MovedStatic8394StepsContractTest(unittest.TestCase):
	"""The test steps moved out of static-checks run once, in one job (#8394)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_its_target_job(self) -> None:
		for name, (job_id, _modules) in MOVED_STATIC_8394_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [job_id])

	def test_only_the_poll_step_has_a_matrix_guard(self) -> None:
		for name, (job_id, _modules) in MOVED_STATIC_8394_STEPS.items():
			with self.subTest(step=name):
				if job_id == POLL_JOB_ID:
					# The exact guard is asserted by PollGroupPinnedStepsTest.
					self.assertIn(name, GROUP_PINNED_STEPS)
					continue
				if job_id == SYSTEM_PYTHON_JOB_ID_10587:
					# #10587: one tests-system-python leg each.
					self.assertIsNotNone(poll_group_two_10587_guard(name))
					for _owner, step in self.owning_steps(name):
						self.assertEqual(step.get("if"), poll_group_two_10587_guard(name))
					continue
				for _owner, step in self.owning_steps(name):
					self.assertNotIn("if", step)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_job_id, modules) in MOVED_STATIC_8394_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[STATIC_8394_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_STATIC_8394_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_target_job_setup(self) -> None:
		for name, (job_id, _modules) in MOVED_STATIC_8394_STEPS.items():
			names = [step.get("name") for step in self.jobs()[job_id]["steps"]]
			with self.subTest(step=name):
				self.assertIn(STATIC_8394_SETUP_STEP, names, job_id)
				self.assertIn(name, names)
				self.assertLess(names.index(STATIC_8394_SETUP_STEP), names.index(name))


# Step moved out of orchestrate-poll (3), which took 19m30s of its 20 minutes
# (run 41071474282, budget-watch issue #8472): step name -> (new job id, module
# paths its body names). It went to tests-promote-stall-and-review first, which
# was cancelled at its 20-minute timeout on the PR head run 41097621008, and
# then back to static-checks, which took 11m17s with it and two other test
# steps (run 40954844196, #8394).
POLL_GROUP_THREE_8472_SETUP_STEP = "Install Python CI dependencies"
MOVED_POLL_GROUP_THREE_8472_STEPS = {
	# VALIDATION_SELFTEST_STEP ran in static-checks from #8472 until it moved
	# on to orchestrate-poll (0) in #10301 (MOVED_STATIC_10301_STEPS), and on
	# to tests-system-python leg 0 in #10375
	# (MovedPollGroupZero10375StepsContractTest), and on to
	# tests-system-python leg 7 in #10413
	# (MovedSystemPythonLegZero10413StepsContractTest).
	# Empty on purpose: the class below keeps its per-step methods for
	# history, and they check nothing while this is empty.
	# MovedStatic10301StepsContractTest pins the step's location, including
	# that it is no longer in static-checks; test_history_mapping_is_empty
	# fails if a step is added here without its own live contract.
}
# Group 3's pinned steps once #8472 moved the step above out. #9037 then
# moved the Claude engine judges and validation harness sandbox steps on to
# group 4, so only the single-file module step stays. #9391 then pinned the
# pre-push affected-test gate step (moved from tests-hooks-and-orchestrator)
# to group 3, and #9639 moved that step on to group 0, so only the single-file
# module step stays. #10182 then pinned "Orchestrate lib unit tests" (moved
# from tests-release-and-log-analysis) to group 3. #10248 then pinned three
# steps moved from tests-promote-stall-and-review to group 3
# (MOVED_PROMOTE_10248_STEPS). #10320 then moved the isolated agent container
# step from group 2 to group 3 (MOVED_POLL_GROUP_TWO_10320_STEPS). #10662 then
# moved every group-3 step, these and #10200's three review steps, on to
# tests-system-python (MovedPollGroupThree10662StepsContractTest), so group 3
# pins no step and this set is empty.
POLL_GROUP_THREE_8472_REMAINING_STEPS: set[str] = set()


class MovedPollGroupThree8472StepsContractTest(unittest.TestCase):
	"""The step moved out of orchestrate-poll (3) ran once, unguarded, in static-checks (#8472) until #10301."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_its_target_job(self) -> None:
		for name, (job_id, _modules) in MOVED_POLL_GROUP_THREE_8472_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [job_id])

	def test_moved_steps_have_no_guard(self) -> None:
		# The target jobs have no matrix, so a leftover job-index guard would
		# skip the step silently.
		for name in MOVED_POLL_GROUP_THREE_8472_STEPS:
			for owner, step in self.owning_steps(name):
				with self.subTest(step=name, job=owner):
					self.assertNotIn("if", step)
					self.assertNotIn("strategy", self.jobs()[owner])

	def test_moved_steps_run_after_the_target_job_setup(self) -> None:
		for name, (job_id, _modules) in MOVED_POLL_GROUP_THREE_8472_STEPS.items():
			names = [step.get("name") for step in self.jobs()[job_id]["steps"]]
			with self.subTest(step=name):
				self.assertIn(POLL_GROUP_THREE_8472_SETUP_STEP, names, job_id)
				self.assertIn(name, names)
				self.assertLess(names.index(POLL_GROUP_THREE_8472_SETUP_STEP), names.index(name))

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_job_id, modules) in MOVED_POLL_GROUP_THREE_8472_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_poll_job(self) -> None:
		poll_names = {step.get("name") for step in load_poll_job()["steps"]}
		for name in MOVED_POLL_GROUP_THREE_8472_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, poll_names)

	def test_history_mapping_is_empty(self) -> None:
		# Since #10301 the per-step methods above are history only; the moved
		# step's live contract is MovedStatic10301StepsContractTest.
		self.assertEqual(MOVED_POLL_GROUP_THREE_8472_STEPS, {})
		self.assertIn(VALIDATION_SELFTEST_STEP, MOVED_STATIC_10301_STEPS)

	def test_group_three_pins_the_single_file_judges_and_harness_steps(self) -> None:
		# Since #9037 the judges and harness steps run in group 4, so group 3
		# pins the single-file module step (name kept for history). The
		# pre-push gate step #9391 pinned here moved on to group 0 in #9639.
		# #10200 pinned three review steps from tests-heal-plan-and-validation
		# to group 3; MovedHeal10200StepsContractTest pins those, so they are
		# left out of this comparison.
		guarded = {
			step.get("name")
			for step in load_poll_job()["steps"]
			if str(step.get("if", "")) == "strategy.job-index == 3"
		}
		heal_10200_group_three = {
			name for name, (group, _modules) in MOVED_HEAL_10200_STEPS.items() if group == 3
		}
		self.assertEqual(guarded - heal_10200_group_three, POLL_GROUP_THREE_8472_REMAINING_STEPS)
		# Since #10662 group 3 guards no step at all.
		self.assertEqual(guarded, set())


class MovedHealToHooksStepsContractTest(unittest.TestCase):
	"""The step moved out of tests-heal-plan-and-validation runs once (#8395); orchestrate-poll from #8759, tests-system-python leg 16 from #10695, leg 7 since #11417."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_hooks_job(self) -> None:
		for name in MOVED_HEAL_TO_HOOKS_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[HEAL_TO_HOOKS_TARGET_JOB_ID],
				)

	def test_each_step_runs_in_one_poll_group(self) -> None:
		# Name kept for history: from #8759 the step ran in one orchestrate-poll
		# group; since #10695 it runs on one tests-system-python leg. Without
		# its leg guard it would run once per leg.
		for name in MOVED_HEAL_TO_HOOKS_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				self.assertIsNotNone(poll_group_zero_10695_guard(name))
				for _owner, step in self.owning_steps(name):
					self.assertEqual(step.get("if"), poll_group_zero_10695_guard(name))

	def test_each_step_still_names_its_modules(self) -> None:
		for name, modules in MOVED_HEAL_TO_HOOKS_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[HEAL_TO_HOOKS_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_HEAL_TO_HOOKS_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_hooks_job_setup(self) -> None:
		names = [step.get("name") for step in self.jobs()[HEAL_TO_HOOKS_TARGET_JOB_ID]["steps"]]
		self.assertIn(HEAL_TO_HOOKS_SETUP_STEP, names, HEAL_TO_HOOKS_TARGET_JOB_ID)
		setup_index = names.index(HEAL_TO_HOOKS_SETUP_STEP)
		for name in MOVED_HEAL_TO_HOOKS_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(setup_index, names.index(name))


# Step moved out of tests-hooks-and-orchestrator, which took 15m07s of its 20
# minutes (run 41570422282, budget-watch issue #8730), to the end of
# tests-release-and-log-analysis. Picked by test and subprocess counts because
# the run's step timings could not be read. The module list stays in
# MOVED_HEAL_TO_HOOKS_STEPS so it is kept in one place. It moved on to
# orchestrate-poll (1) in budget-watch issue #8759 (MOVED_RELEASE_8759_STEPS).
HOOKS_8730_SOURCE_JOB_ID = "tests-hooks-and-orchestrator"
# moved on to orchestrate-poll (group 1) in budget-watch issue #8759; constant name kept
# moved on to tests-system-python leg 16 in #10695; constant name kept
HOOKS_8730_TARGET_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
HOOKS_8730_SETUP_STEP = "Install Python CI dependencies"
MOVED_HOOKS_8730_STEPS = {
	name: MOVED_HEAL_TO_HOOKS_STEPS[name]
	for name in ("Review autofix review-pipeline plumbing contract test",)
}


class MovedHooks8730StepsContractTest(unittest.TestCase):
	"""The step moved out of tests-hooks-and-orchestrator (#8730) runs once, in one orchestrate-poll group (#8759)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_release_job(self) -> None:
		for name in MOVED_HOOKS_8730_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[HOOKS_8730_TARGET_JOB_ID],
				)

	def test_moved_steps_left_the_hooks_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[HOOKS_8730_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_HOOKS_8730_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_in_one_poll_group(self) -> None:
		# Name kept for history: from #8759 the target was the orchestrate-poll
		# matrix; since #10695 it is the tests-system-python matrix. A missing
		# guard would run the step once per leg;
		# MovedPollGroupZero10695StepsContractTest checks the leg is in the matrix.
		for name in MOVED_HOOKS_8730_STEPS:
			self.assertNotIn(name, GROUP_PINNED_STEPS)
			self.assertIsNotNone(poll_group_zero_10695_guard(name))
			for owner, step in self.owning_steps(name):
				with self.subTest(step=name, job=owner):
					self.assertEqual(step.get("if"), poll_group_zero_10695_guard(name))

	def test_moved_steps_run_after_the_release_job_setup(self) -> None:
		names = [step.get("name") for step in self.jobs()[HOOKS_8730_TARGET_JOB_ID]["steps"]]
		self.assertIn(HOOKS_8730_SETUP_STEP, names, HOOKS_8730_TARGET_JOB_ID)
		setup_index = names.index(HOOKS_8730_SETUP_STEP)
		for name in MOVED_HOOKS_8730_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(setup_index, names.index(name))

	def test_each_step_still_names_its_modules(self) -> None:
		for name, modules in MOVED_HOOKS_8730_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

# Steps moved out of tests-release-and-log-analysis, which took 15m11s of its
# 20 minutes (run 41670184870, budget-watch issue #8759): step name -> (poll
# matrix group, module paths its body names). Picked by test and subprocess
# counts because the run's step timings could not be read (an estimate, not a
# measurement). They go to different groups so that neither leg takes both
# heavy steps: group 1 carried only its slice since #8396, and group 0 only its
# slice and the fast-fail subset. The plumbing module list stays in
# MOVED_HEAL_TO_HOOKS_STEPS so it is kept in one place.
RELEASE_8759_SOURCE_JOB_ID = "tests-release-and-log-analysis"
RELEASE_8759_TARGET_JOB_ID = POLL_JOB_ID
RELEASE_8759_SETUP_STEP = "Install Python CI dependencies"
MOVED_RELEASE_8759_STEPS = {
	# "Review autofix review-pipeline plumbing contract test" (group 1 from
	# #8759, group 0 from #10443) moved on to tests-system-python leg 16 in
	# #10695; see MovedPollGroupZero10695StepsContractTest.
	# "Review synthesize-smoke contract test" (group 0) moved on to
	# tests-hooks-and-orchestrator in budget-watch issue #9046; see
	# MOVED_POLL_GROUP_ZERO_9046_STEPS.
	# The registry is empty since #10695, so the tests below check nothing
	# per step; they are kept as the record of #8759 and fail again if a step
	# is added back here.
}


class MovedRelease8759StepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-release-and-log-analysis run once, each in one orchestrate-poll group (#8759)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_poll_job(self) -> None:
		for name in MOVED_RELEASE_8759_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[RELEASE_8759_TARGET_JOB_ID],
				)

	def test_each_step_is_guarded_to_its_group(self) -> None:
		for name, (group, _modules) in MOVED_RELEASE_8759_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual(GROUP_PINNED_STEPS.get(name), group)
				# A guard naming a group the matrix does not run would skip the step silently.
				self.assertLess(group, poll_group_count())
				for _owner, step in self.owning_steps(name):
					self.assertEqual(step.get("if"), f"strategy.job-index == {group}")

	def test_moved_steps_left_the_release_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[RELEASE_8759_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_RELEASE_8759_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_poll_job_setup(self) -> None:
		names = [step.get("name") for step in self.jobs()[RELEASE_8759_TARGET_JOB_ID]["steps"]]
		self.assertIn(RELEASE_8759_SETUP_STEP, names, RELEASE_8759_TARGET_JOB_ID)
		setup_index = names.index(RELEASE_8759_SETUP_STEP)
		for name in MOVED_RELEASE_8759_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(setup_index, names.index(name))

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_group, modules) in MOVED_RELEASE_8759_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_steps_go_to_different_groups(self) -> None:
		groups = [group for group, _modules in MOVED_RELEASE_8759_STEPS.values()]
		self.assertEqual(len(groups), len(set(groups)), groups)


# Steps moved out of tests-release-and-log-analysis, which took 15m36s of its
# 20 minutes (run 41726718996, budget-watch issue #8777): step name -> (poll
# matrix group, module paths its body names). Picked by test and subprocess
# counts because the run's step timings could not be read (an estimate, not a
# measurement). They go to different groups so that neither leg takes both
# heavy steps, and both avoid the last group, which keeps
# LAST_GROUP_PINNED_STEPS unchanged.
RELEASE_8777_SOURCE_JOB_ID = "tests-release-and-log-analysis"
RELEASE_8777_TARGET_JOB_ID = POLL_JOB_ID
RELEASE_8777_SETUP_STEP = "Install Python CI dependencies"
MOVED_RELEASE_8777_STEPS = {
	# "Clarify loop guard unit tests" (group 0) moved on to
	# tests-hooks-and-orchestrator in budget-watch issue #9046; its module
	# list is in MOVED_POLL_GROUP_ZERO_9046_STEPS.
	# "Validation bootstrap and family direct-run tests" (group 1) moved on
	# to group 2 in budget-watch issue #8805 and out of the poll matrix to
	# tests-system-python leg 21 in #10587; see MOVED_POLL_GROUP_ONE_8805_STEPS
	# and MovedPollGroupTwo10587StepsContractTest. The registry is empty since
	# #10587, so the tests below check nothing per step; they are kept as the
	# record of #8777 and fail again if a step is added back here.
}


class MovedRelease8777StepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-release-and-log-analysis run once, each in one orchestrate-poll group (#8777)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_poll_job(self) -> None:
		for name in MOVED_RELEASE_8777_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[RELEASE_8777_TARGET_JOB_ID],
				)

	def test_each_step_is_guarded_to_its_group(self) -> None:
		for name, (group, _modules) in MOVED_RELEASE_8777_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual(GROUP_PINNED_STEPS.get(name), group)
				# A guard naming a group the matrix does not run would skip the step silently.
				self.assertLess(group, poll_group_count())
				for _owner, step in self.owning_steps(name):
					self.assertEqual(step.get("if"), f"strategy.job-index == {group}")

	def test_moved_steps_left_the_release_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[RELEASE_8777_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_RELEASE_8777_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_poll_job_setup(self) -> None:
		names = [step.get("name") for step in self.jobs()[RELEASE_8777_TARGET_JOB_ID]["steps"]]
		self.assertIn(RELEASE_8777_SETUP_STEP, names, RELEASE_8777_TARGET_JOB_ID)
		setup_index = names.index(RELEASE_8777_SETUP_STEP)
		for name in MOVED_RELEASE_8777_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(setup_index, names.index(name))

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_group, modules) in MOVED_RELEASE_8777_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_steps_go_to_different_groups(self) -> None:
		groups = [group for group, _modules in MOVED_RELEASE_8777_STEPS.values()]
		self.assertEqual(len(groups), len(set(groups)), groups)

	def test_steps_avoid_the_last_group(self) -> None:
		last_group = poll_group_count() - 1
		for name, (group, _modules) in MOVED_RELEASE_8777_STEPS.items():
			with self.subTest(step=name):
				self.assertNotEqual(group, last_group)


# Steps moved out of orchestrate-poll group 0, which took 15m34s of its 20
# minutes (run 42445170048, budget-watch issue #9046): step name -> (target job
# id, module paths its body names). The run's step timings were not readable;
# the pick is group 0's heaviest steps not already split across processes, an
# estimate from the planning sandbox and test and subprocess counts. Both use
# only temp git repos and need no Node or prepared .claude/ live copies, so
# they run at the end of tests-hooks-and-orchestrator without a matrix guard.
POLL_GROUP_ZERO_9046_SOURCE_JOB_ID = POLL_JOB_ID
POLL_GROUP_ZERO_9046_SETUP_STEP = "Install Python CI dependencies"
MOVED_POLL_GROUP_ZERO_9046_STEPS = {
	"Review synthesize-smoke contract test": (
		"tests-hooks-and-orchestrator",
		("tests/test_review_synthesise_smoke.py",),
	),
	"Clarify loop guard unit tests": (
		"tests-hooks-and-orchestrator",
		(
			"tests/test_phase_wrapper_predicate_contract.py",
			"tests/test_orchestrate_clarify_loop_guard.py",
			"tests/test_ai_memory_processed_command_entry.py",
			"tests/test_ai_memory_push_retry_backoff.py",
			"tests/test_ai_memory_push_retry_reasons.py",
			"tests/test_ai_memory_git_env_isolation.py",
			"tests/test_plan_clarify_blocked_output.py",
			"tests/test_plan_check_triage_branch_guard.py",
			"tests/test_plan_clarify_header_prompt_staging.py",
			"tests/test_plan_auto_approve_safe_state_fetch.py",
			"tests/test_plan_split_dispatch.py",
			"tests/test_workflow_gh_retry_fallback_contract.py",
			"tests/test_plan_auto_answer_recommended_parser.py",
			"tests/test_plan_codex_step_extraction.py",
			"tests/test_plan_diagrams_contract.py",
			"tests/test_plan_scope_mode_contract.py",
			"tests/test_phase_skip_gate_telemetry_contract.py",
		),
	),
}


class MovedPollGroupZero9046StepsContractTest(unittest.TestCase):
	"""The steps moved out of orchestrate-poll group 0 run once, in their target job (#9046)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_its_target_job(self) -> None:
		# #12096 moved the clarify loop guard step on to tests-system-python;
		# the owner is resolved through MOVED_HOOKS_12096_STEPS.
		for name, (job_id, _modules) in MOVED_POLL_GROUP_ZERO_9046_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [hooks_12096_owner(name, job_id)])

	def test_each_step_has_no_matrix_guard(self) -> None:
		# Name kept for history; a step #12096 moved carries its one-leg guard.
		for name in MOVED_POLL_GROUP_ZERO_9046_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				for _owner, step in self.owning_steps(name):
					if hooks_12096_guard(name) is not None:
						self.assertEqual(step.get("if"), hooks_12096_guard(name))
					else:
						self.assertNotIn("if", step)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_job_id, modules) in MOVED_POLL_GROUP_ZERO_9046_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_poll_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[POLL_GROUP_ZERO_9046_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_POLL_GROUP_ZERO_9046_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_target_job_setup(self) -> None:
		for name, (recorded_job_id, _modules) in MOVED_POLL_GROUP_ZERO_9046_STEPS.items():
			job_id = hooks_12096_owner(name, recorded_job_id)
			names = [step.get("name") for step in self.jobs()[job_id]["steps"]]
			with self.subTest(step=name):
				self.assertIn(POLL_GROUP_ZERO_9046_SETUP_STEP, names, job_id)
				self.assertIn(name, names)
				self.assertLess(names.index(POLL_GROUP_ZERO_9046_SETUP_STEP), names.index(name))

	def test_no_target_is_the_source_job(self) -> None:
		for name, (job_id, _modules) in MOVED_POLL_GROUP_ZERO_9046_STEPS.items():
			with self.subTest(step=name):
				self.assertNotEqual(job_id, POLL_GROUP_ZERO_9046_SOURCE_JOB_ID)


# Step moved out of orchestrate-poll (2), which took 15m18s of its 20 minutes
# (run 41704793081, budget-watch issue #8772): step name -> new matrix group.
# Picked by test and subprocess counts because the run's step timings could
# not be read (an estimate, not a measurement). Group 4 has the oldest
# budget-watch record (#8150). Name and body unchanged; only the guard moved.
# #9021 later split the body across 4 local processes and kept its 53 modules.
POLL_GROUP_TWO_8772_SOURCE_GROUP = 2
POLL_GROUP_TWO_8772_SETUP_STEP = "Install Python CI dependencies"
POLL_GROUP_TWO_8772_STEP_NAME = "Regression tests wired by the CI wiring guard (part 2)"
MOVED_POLL_GROUP_TWO_8772_STEPS = {
	# Moved on from group 4 to group 0 in budget-watch issue #8980, then
	# moved on to tests-release-and-log-analysis in budget-watch issue #9214;
	# see MOVED_POLL_GROUP_ZERO_9214_STEPS.
}
# The body's first and last module, the module count and the sha256 below pin
# the step's module set, which #9021's in-place sharding kept. #9056 added
# tests/test_ci_actionlint_cache.py (53 -> 54 modules). #9485 added
# tests/test_sync_dependabot_exclusions.py (54 -> 55 modules).
POLL_GROUP_TWO_8772_BOUNDARY_MODULES = (
	"tests/test_ai_memory_sync_reference_files.py",
	"tests/test_workflow_untrusted_input_contract.py",
)
POLL_GROUP_TWO_8772_MODULE_COUNT = 55
# sha256 of the sorted, newline-joined module paths, so swapping an interior
# module for another one is caught too.
POLL_GROUP_TWO_8772_MODULE_SET_SHA256 = "db4ba29afc92a8a0d4aa231c1d7222566427053b460b92addb52b79617e8119c"


class MovedPollGroupTwo8772StepsContractTest(unittest.TestCase):
	"""The CI wiring guard part 2 step ran once per CI run in one poll group (#8772, #8980) until #9214."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_step_is_owned_only_by_the_poll_job(self) -> None:
		for name in MOVED_POLL_GROUP_TWO_8772_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[POLL_JOB_ID],
				)

	def test_step_is_guarded_to_its_new_group(self) -> None:
		for name, group in MOVED_POLL_GROUP_TWO_8772_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual(GROUP_PINNED_STEPS.get(name), group)
				self.assertNotEqual(group, POLL_GROUP_TWO_8772_SOURCE_GROUP)
				# A guard naming a group the matrix does not run would skip the step silently.
				self.assertLess(group, poll_group_count())
				for _owner, step in self.owning_steps(name):
					self.assertEqual(step.get("if"), f"strategy.job-index == {group}")

	def test_step_left_the_source_group(self) -> None:
		source_guard = f"strategy.job-index == {POLL_GROUP_TWO_8772_SOURCE_GROUP}"
		source_names = {
			step.get("name")
			for step in load_poll_job()["steps"]
			if str(step.get("if", "")) == source_guard
		}
		for name in MOVED_POLL_GROUP_TWO_8772_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_step_runs_after_the_poll_job_setup(self) -> None:
		names = [step.get("name") for step in load_poll_job()["steps"]]
		self.assertIn(POLL_GROUP_TWO_8772_SETUP_STEP, names)
		setup_index = names.index(POLL_GROUP_TWO_8772_SETUP_STEP)
		for name in MOVED_POLL_GROUP_TWO_8772_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(setup_index, names.index(name))

	def test_step_body_is_unchanged(self) -> None:
		"""The step's module set is unchanged (#9021 sharded the body in place)."""
		steps = self.owning_steps(POLL_GROUP_TWO_8772_STEP_NAME)
		self.assertEqual(len(steps), 1)
		body = steps[0][1]["run"]
		for module in POLL_GROUP_TWO_8772_BOUNDARY_MODULES:
			with self.subTest(module=module):
				self.assertTrue((REPO_ROOT / module).is_file(), module)
				self.assertIn(module, body)
		named = re.findall(r"tests/[A-Za-z0-9_]+\.py", body)
		self.assertEqual(len(named), POLL_GROUP_TWO_8772_MODULE_COUNT, named)
		self.assertEqual(len(set(named)), POLL_GROUP_TWO_8772_MODULE_COUNT, named)
		digest = hashlib.sha256("\n".join(sorted(named)).encode("utf-8")).hexdigest()
		self.assertEqual(digest, POLL_GROUP_TWO_8772_MODULE_SET_SHA256, named)


# Step moved out of orchestrate-poll (1), which took 16m44s of its 20 minutes
# (run 41765731285, budget-watch issue #8805): step name -> new matrix group.
# Picked by test and subprocess counts because the run's step timings could
# not be read (an estimate, not a measurement). Group 2 had the lightest
# pinned load since #8772. Name and body unchanged; only the guard moved.
# #10587 moved the step out of the poll matrix to tests-system-python leg 21
# (POLL_GROUP_ONE_8805_CURRENT_JOB_ID); the group below is kept as the record
# of #8805.
POLL_GROUP_ONE_8805_SOURCE_GROUP = 1
POLL_GROUP_ONE_8805_CURRENT_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
POLL_GROUP_ONE_8805_SETUP_STEP = "Install Python CI dependencies"
POLL_GROUP_ONE_8805_STEP_NAME = "Validation bootstrap and family direct-run tests"
# Group 1's other heavy pinned step at #8805, kept apart so the two are not
# put back together in one leg. #10443 moved it on to group 0 and #10695 to
# tests-system-python leg 16; it must still run on a different leg from the
# bootstrap step (constant name kept).
POLL_GROUP_ONE_8805_KEPT_STEP_NAME = "Review autofix review-pipeline plumbing contract test"
MOVED_POLL_GROUP_ONE_8805_STEPS = {
	POLL_GROUP_ONE_8805_STEP_NAME: 2,
}
# The body's first and last module and the module count, so an edit to the
# moved body is caught (the move kept it unchanged).
POLL_GROUP_ONE_8805_BOUNDARY_MODULES = (
	"tests/test_validate_workflow_validate_bootstrap.py",
	"tests/test_workflow_overlay_core.py",
)
POLL_GROUP_ONE_8805_MODULE_COUNT = 13
# sha256 of the sorted, newline-joined module paths, so swapping an interior
# module for another one is caught too.
POLL_GROUP_ONE_8805_MODULE_SET_SHA256 = "891658909b261dccbeef9098922f5a28c1da2620ae20eb69536bf03042c27c1e"


class MovedPollGroupOne8805StepsContractTest(unittest.TestCase):
	"""The validation bootstrap step runs once (orchestrate-poll group 2 in #8805; tests-system-python leg 21 since #10587)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_step_is_owned_only_by_the_poll_job(self) -> None:
		# Owned by tests-system-python since #10587 (the name predates the move).
		for name in MOVED_POLL_GROUP_ONE_8805_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[POLL_GROUP_ONE_8805_CURRENT_JOB_ID],
				)

	def test_step_is_guarded_to_its_new_group(self) -> None:
		# Since #10587 the step carries its tests-system-python leg guard, not a
		# poll group guard; MovedPollGroupTwo10587StepsContractTest checks the leg
		# is in the matrix.
		for name, group in MOVED_POLL_GROUP_ONE_8805_STEPS.items():
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				self.assertNotEqual(group, POLL_GROUP_ONE_8805_SOURCE_GROUP)
				self.assertIsNotNone(poll_group_two_10587_guard(name))
				for _owner, step in self.owning_steps(name):
					self.assertEqual(step.get("if"), poll_group_two_10587_guard(name))

	def test_step_left_the_source_group(self) -> None:
		source_guard = f"strategy.job-index == {POLL_GROUP_ONE_8805_SOURCE_GROUP}"
		source_names = {
			step.get("name")
			for step in load_poll_job()["steps"]
			if str(step.get("if", "")) == source_guard
		}
		for name in MOVED_POLL_GROUP_ONE_8805_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_step_runs_after_the_poll_job_setup(self) -> None:
		# The tests-system-python job's setup since #10587.
		names = [step.get("name") for step in self.jobs()[POLL_GROUP_ONE_8805_CURRENT_JOB_ID]["steps"]]
		self.assertIn(POLL_GROUP_ONE_8805_SETUP_STEP, names)
		setup_index = names.index(POLL_GROUP_ONE_8805_SETUP_STEP)
		for name in MOVED_POLL_GROUP_ONE_8805_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(setup_index, names.index(name))

	def test_step_body_is_unchanged(self) -> None:
		steps = self.owning_steps(POLL_GROUP_ONE_8805_STEP_NAME)
		self.assertEqual(len(steps), 1)
		body = steps[0][1]["run"]
		for module in POLL_GROUP_ONE_8805_BOUNDARY_MODULES:
			with self.subTest(module=module):
				self.assertTrue((REPO_ROOT / module).is_file(), module)
				self.assertIn(module, body)
		named = re.findall(r"tests/[A-Za-z0-9_]+\.py", body)
		self.assertEqual(len(named), POLL_GROUP_ONE_8805_MODULE_COUNT, named)
		self.assertEqual(len(set(named)), POLL_GROUP_ONE_8805_MODULE_COUNT, named)
		digest = hashlib.sha256("\n".join(sorted(named)).encode("utf-8")).hexdigest()
		self.assertEqual(digest, POLL_GROUP_ONE_8805_MODULE_SET_SHA256, named)

	def test_step_avoids_the_last_group(self) -> None:
		last_group = poll_group_count() - 1
		for name, group in MOVED_POLL_GROUP_ONE_8805_STEPS.items():
			with self.subTest(step=name):
				self.assertNotEqual(group, last_group)

	def test_group_one_keeps_the_plumbing_step(self) -> None:
		# #8805 kept the plumbing step apart from the moved bootstrap step.
		# #10443 moved the plumbing step on to group 0; the two steps must
		# still run on different legs. Since #10587 the bootstrap step runs in
		# tests-system-python. Since #10695 the plumbing step runs there too
		# (leg 16 from #10695, leg 7 since #11417), so the two must carry
		# different leg guards (the bootstrap step runs on leg 21).
		self.assertIsNone(GROUP_PINNED_STEPS.get(POLL_GROUP_ONE_8805_KEPT_STEP_NAME))
		kept_steps = self.owning_steps(POLL_GROUP_ONE_8805_KEPT_STEP_NAME)
		moved_steps = self.owning_steps(POLL_GROUP_ONE_8805_STEP_NAME)
		kept_owners = [owner for owner, _step in kept_steps]
		moved_owners = [owner for owner, _step in moved_steps]
		self.assertEqual(kept_owners, [SYSTEM_PYTHON_JOB_ID_10587])
		self.assertEqual(moved_owners, [POLL_GROUP_ONE_8805_CURRENT_JOB_ID])
		kept_guard = poll_group_zero_10695_guard(POLL_GROUP_ONE_8805_KEPT_STEP_NAME)
		moved_guard = poll_group_two_10587_guard(POLL_GROUP_ONE_8805_STEP_NAME)
		self.assertIsNotNone(kept_guard)
		self.assertIsNotNone(moved_guard)
		self.assertEqual(kept_steps[0][1].get("if"), kept_guard)
		self.assertEqual(moved_steps[0][1].get("if"), moved_guard)
		self.assertNotEqual(kept_guard, moved_guard)
		for name in MOVED_POLL_GROUP_ONE_8805_STEPS:
			with self.subTest(step=name):
				self.assertNotEqual(GROUP_PINNED_STEPS.get(name), POLL_GROUP_ONE_8805_SOURCE_GROUP)


# Step moved out of orchestrate-poll (4), which took 15m15s of its 20 minutes
# (run 42359183844, budget-watch issue #8980): step name -> new matrix group.
# The run's step timings could not be read (an estimate, not a measurement).
# This was the only step #8772 added to group 4, which budget-watch had not
# named since #8150. Group 0's latest budget-watch record (17m01s, #8118)
# predates the unblock step leaving it, and no group 0 total has been recorded
# since; see the ci.yml comment for the basis and its limits. Name and body
# unchanged; only the guard moved. #9021 later split the body across 4 local
# processes and kept its 53 modules.
POLL_GROUP_FOUR_8980_SOURCE_GROUP = 4
POLL_GROUP_FOUR_8980_SETUP_STEP = "Install Python CI dependencies"
POLL_GROUP_FOUR_8980_STEP_NAME = POLL_GROUP_TWO_8772_STEP_NAME
# Group 4's other pinned step (already split across local processes in #8150);
# it stays there.
POLL_GROUP_FOUR_8980_KEPT_STEP_NAME = UNBLOCK_STEP_NAME
MOVED_POLL_GROUP_FOUR_8980_STEPS = {
	# Moved on to tests-release-and-log-analysis in budget-watch issue #9214;
	# see MOVED_POLL_GROUP_ZERO_9214_STEPS.
}


class MovedPollGroupFour8980StepsContractTest(unittest.TestCase):
	"""The CI wiring guard part 2 step ran once, in orchestrate-poll group 0 (#8980), until #9214."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_step_is_owned_only_by_the_poll_job(self) -> None:
		for name in MOVED_POLL_GROUP_FOUR_8980_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[POLL_JOB_ID],
				)

	def test_step_is_guarded_to_its_new_group(self) -> None:
		for name, group in MOVED_POLL_GROUP_FOUR_8980_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual(GROUP_PINNED_STEPS.get(name), group)
				self.assertNotEqual(group, POLL_GROUP_FOUR_8980_SOURCE_GROUP)
				# A guard naming a group the matrix does not run would skip the step silently.
				self.assertLess(group, poll_group_count())
				for _owner, step in self.owning_steps(name):
					self.assertEqual(step.get("if"), f"strategy.job-index == {group}")

	def test_step_left_the_source_group(self) -> None:
		source_guard = f"strategy.job-index == {POLL_GROUP_FOUR_8980_SOURCE_GROUP}"
		source_names = {
			step.get("name")
			for step in load_poll_job()["steps"]
			if str(step.get("if", "")) == source_guard
		}
		for name in MOVED_POLL_GROUP_FOUR_8980_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_step_runs_after_the_poll_job_setup(self) -> None:
		names = [step.get("name") for step in load_poll_job()["steps"]]
		self.assertIn(POLL_GROUP_FOUR_8980_SETUP_STEP, names)
		setup_index = names.index(POLL_GROUP_FOUR_8980_SETUP_STEP)
		for name in MOVED_POLL_GROUP_FOUR_8980_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(setup_index, names.index(name))

	def test_step_body_is_unchanged(self) -> None:
		"""The step's module set is unchanged (#9021 sharded the body in place)."""
		steps = self.owning_steps(POLL_GROUP_FOUR_8980_STEP_NAME)
		self.assertEqual(len(steps), 1)
		body = steps[0][1]["run"]
		for module in POLL_GROUP_TWO_8772_BOUNDARY_MODULES:
			with self.subTest(module=module):
				self.assertTrue((REPO_ROOT / module).is_file(), module)
				self.assertIn(module, body)
		named = re.findall(r"tests/[A-Za-z0-9_]+\.py", body)
		self.assertEqual(len(named), POLL_GROUP_TWO_8772_MODULE_COUNT, named)
		self.assertEqual(len(set(named)), POLL_GROUP_TWO_8772_MODULE_COUNT, named)
		digest = hashlib.sha256("\n".join(sorted(named)).encode("utf-8")).hexdigest()
		self.assertEqual(digest, POLL_GROUP_TWO_8772_MODULE_SET_SHA256, named)

	def test_step_avoids_the_last_group(self) -> None:
		last_group = poll_group_count() - 1
		for name, group in MOVED_POLL_GROUP_FOUR_8980_STEPS.items():
			with self.subTest(step=name):
				self.assertNotEqual(group, last_group)

	def test_group_four_keeps_the_unblock_step(self) -> None:
		# Name kept for history; #10956 moved the kept step on to
		# tests-system-python leg 11 (leg 15 since #11751), so group 4 pins
		# no step.
		self.assertIsNotNone(poll_group_four_10956_guard(POLL_GROUP_FOUR_8980_KEPT_STEP_NAME))
		self.assertEqual(
			ci_workflow_step_10662(POLL_GROUP_FOUR_8980_KEPT_STEP_NAME).get("if"),
			poll_group_four_10956_guard(POLL_GROUP_FOUR_8980_KEPT_STEP_NAME),
		)
		self.assertEqual(
			[name for name, group in GROUP_PINNED_STEPS.items() if group == POLL_GROUP_FOUR_8980_SOURCE_GROUP],
			[],
		)
		for name in MOVED_POLL_GROUP_FOUR_8980_STEPS:
			with self.subTest(step=name):
				self.assertNotEqual(GROUP_PINNED_STEPS.get(name), POLL_GROUP_FOUR_8980_SOURCE_GROUP)


# Steps moved out of orchestrate-poll (3), which took 15m16s of its 20 minutes
# (run 42436104717, budget-watch issue #9037): step name -> new matrix group.
# The run's step timings could not be read, so the pair was chosen by test and
# subprocess counts (an estimate, not a measurement). Group 4 shed the much
# larger CI wiring guard part 2 step in #8980 and gained nothing since. Names
# and bodies unchanged; only the guards moved.
POLL_GROUP_THREE_9037_SOURCE_GROUP = 3
POLL_GROUP_THREE_9037_TARGET_GROUP = 4
POLL_GROUP_THREE_9037_SETUP_STEP = "Install Python CI dependencies"
MOVED_POLL_GROUP_THREE_9037_STEPS = {
	"Orchestrator judges on the Claude engine tests (Phase 5c)": POLL_GROUP_THREE_9037_TARGET_GROUP,
	"Validation harness sandbox tests": POLL_GROUP_THREE_9037_TARGET_GROUP,
}
POLL_GROUP_THREE_9037_STEP_MODULES = {
	"Orchestrator judges on the Claude engine tests (Phase 5c)": "tests/test_orchestrator_judges_claude_engine.py",
	"Validation harness sandbox tests": "tests/test_validation_harness_sandbox.py",
}


class MovedPollGroupThree9037StepsContractTest(unittest.TestCase):
	"""The Claude engine judges and harness sandbox steps run once, in orchestrate-poll group 4 (#9037)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_steps_are_owned_only_by_the_poll_job(self) -> None:
		# Name kept for history; #10956 moved both steps on to tests-system-python.
		for name in MOVED_POLL_GROUP_THREE_9037_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[poll_group_four_10956_owner(name)],
				)

	def test_steps_are_guarded_to_their_new_group(self) -> None:
		self.assertNotEqual(POLL_GROUP_THREE_9037_TARGET_GROUP, POLL_GROUP_THREE_9037_SOURCE_GROUP)
		for name, group in MOVED_POLL_GROUP_THREE_9037_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual(group, POLL_GROUP_THREE_9037_TARGET_GROUP)
				if poll_group_four_10956_guard(name) is not None:
					# #10956 moved it on to one tests-system-python leg.
					self.assertNotIn(name, GROUP_PINNED_STEPS)
					for _owner, step in self.owning_steps(name):
						self.assertEqual(step.get("if"), poll_group_four_10956_guard(name))
					continue
				self.assertEqual(GROUP_PINNED_STEPS.get(name), group)
				self.assertEqual(MOVED_RELEASE_STEPS[name][0], group)
				# A guard naming a group the matrix does not run would skip the step silently.
				self.assertLess(group, poll_group_count())
				for _owner, step in self.owning_steps(name):
					self.assertEqual(step.get("if"), f"strategy.job-index == {group}")

	def test_steps_left_the_source_group(self) -> None:
		source_guard = f"strategy.job-index == {POLL_GROUP_THREE_9037_SOURCE_GROUP}"
		source_names = {
			step.get("name")
			for step in load_poll_job()["steps"]
			if str(step.get("if", "")) == source_guard
		}
		for name in MOVED_POLL_GROUP_THREE_9037_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)
				self.assertNotIn(name, POLL_GROUP_THREE_8472_REMAINING_STEPS)

	def test_steps_run_after_the_poll_job_setup(self) -> None:
		# Name kept for history; #10956 moved both steps on to
		# tests-system-python, where they also run after the shard step.
		for name in MOVED_POLL_GROUP_THREE_9037_STEPS:
			owner = poll_group_four_10956_owner(name)
			names = [step.get("name") for step in self.jobs()[owner]["steps"]]
			with self.subTest(step=name):
				self.assertIn(POLL_GROUP_THREE_9037_SETUP_STEP, names)
				self.assertIn(name, names)
				self.assertLess(names.index(POLL_GROUP_THREE_9037_SETUP_STEP), names.index(name))
				if owner != POLL_JOB_ID:
					self.assertIn(POLL_GROUP_FOUR_10956_SHARD_STEP, names)
					self.assertLess(names.index(POLL_GROUP_FOUR_10956_SHARD_STEP), names.index(name))

	def test_step_bodies_still_name_their_modules(self) -> None:
		self.assertEqual(set(POLL_GROUP_THREE_9037_STEP_MODULES), set(MOVED_POLL_GROUP_THREE_9037_STEPS))
		for name, module in POLL_GROUP_THREE_9037_STEP_MODULES.items():
			steps = self.owning_steps(name)
			with self.subTest(step=name):
				self.assertEqual(len(steps), 1)
				self.assertTrue((REPO_ROOT / module).is_file(), module)
				self.assertIn(module, steps[0][1]["run"])

	def test_other_pinned_steps_keep_their_groups(self) -> None:
		# #10662 moved the single-file module step out of group 3 to one
		# tests-system-python leg; it carries that leg's guard instead.
		self.assertNotIn(SINGLE_FILE_MODULES_STEP, GROUP_PINNED_STEPS)
		self.assertIsNotNone(poll_group_three_10662_guard(SINGLE_FILE_MODULES_STEP))
		self.assertEqual(
			ci_workflow_step_10662(SINGLE_FILE_MODULES_STEP).get("if"),
			poll_group_three_10662_guard(SINGLE_FILE_MODULES_STEP),
		)
		# #10956 moved the unblock step and both steps here out of group 4 to
		# one tests-system-python leg each; they carry that leg's guard.
		for name in (UNBLOCK_STEP_NAME, *MOVED_POLL_GROUP_THREE_9037_STEPS):
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				self.assertNotIn(name, LAST_GROUP_PINNED_STEPS)
				self.assertIsNotNone(poll_group_four_10956_guard(name))
				self.assertEqual(ci_workflow_step_10662(name).get("if"), poll_group_four_10956_guard(name))


# Steps moved out of tests-hooks-and-orchestrator, which took 15m33s of its 20
# minutes (run 42513195209, budget-watch issue #9078): step name -> (target job
# id, module paths its body names). The run's step timings were not readable;
# the pick is the hooks job's slowest unsplit steps in the planning sandbox, an
# estimate. None needs Node or the prepared .claude/ live copies, so they ran
# at the end of tests-release-and-log-analysis without a guard. Issue #10182
# moved "Implement post-Codex recovery unit tests" on to orchestrate-poll
# group 0 (group 2 since #10261, tests-system-python leg 18 since #10587);
# the other two still run in tests-release-and-log-analysis.
HOOKS_9078_SOURCE_JOB_ID = "tests-hooks-and-orchestrator"
HOOKS_9078_SETUP_STEP = "Install Python CI dependencies"
MOVED_HOOKS_9078_STEPS = {
	# Issue #10182 moved it on to orchestrate-poll group 0, and #10587 to
	# tests-system-python leg 18.
	"Implement post-Codex recovery unit tests": (
		SYSTEM_PYTHON_JOB_ID_10587,
		("tests/test_implement_post_codex_recovery.py",),
	),
	"Merge-base freshness gate (pr_checks_lib) tests": (
		"tests-release-and-log-analysis",
		("tests/test_pr_base_freshness_gate.py",),
	),
	"Conflict-dispatch active-run visibility contract tests": (
		"tests-release-and-log-analysis",
		(
			"tests/test_conflict_dispatch_active_run_visibility.py",
			"tests/test_review_dispatch_default_branch.py",
		),
	),
}


class MovedHooks9078StepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-hooks-and-orchestrator run once, in their target job (#9078)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_its_target_job(self) -> None:
		for name, (job_id, _modules) in MOVED_HOOKS_9078_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [job_id])

	def test_each_step_has_no_guard(self) -> None:
		# Since #10182 the post-Codex recovery step runs in the orchestrate-poll
		# matrix and keeps its single group guard; the steps still in
		# tests-release-and-log-analysis stay unguarded. Since #10587 the
		# post-Codex recovery step runs in tests-system-python with one leg guard.
		for name, (job_id, _modules) in MOVED_HOOKS_9078_STEPS.items():
			with self.subTest(step=name):
				if job_id == SYSTEM_PYTHON_JOB_ID_10587:
					self.assertNotIn(name, GROUP_PINNED_STEPS)
					self.assertIsNotNone(poll_group_two_10587_guard(name))
					for _owner, step in self.owning_steps(name):
						self.assertEqual(step.get("if"), poll_group_two_10587_guard(name))
					continue
				if job_id == POLL_JOB_ID:
					self.assertIn(name, GROUP_PINNED_STEPS)
				else:
					self.assertNotIn(name, GROUP_PINNED_STEPS)
				for _owner, step in self.owning_steps(name):
					if name in GROUP_PINNED_STEPS:
						group = GROUP_PINNED_STEPS[name]
						self.assertLess(group, poll_group_count())
						self.assertEqual(step.get("if"), f"strategy.job-index == {group}")
					else:
						self.assertNotIn("if", step)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_job_id, modules) in MOVED_HOOKS_9078_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[HOOKS_9078_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_HOOKS_9078_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_target_job_setup(self) -> None:
		for name, (job_id, _modules) in MOVED_HOOKS_9078_STEPS.items():
			names = [step.get("name") for step in self.jobs()[job_id]["steps"]]
			with self.subTest(step=name):
				self.assertIn(HOOKS_9078_SETUP_STEP, names, job_id)
				self.assertIn(name, names)
				self.assertLess(names.index(HOOKS_9078_SETUP_STEP), names.index(name))

	def test_no_target_is_the_source_job(self) -> None:
		for name, (job_id, _modules) in MOVED_HOOKS_9078_STEPS.items():
			with self.subTest(step=name):
				self.assertNotEqual(job_id, HOOKS_9078_SOURCE_JOB_ID)


# Step moved out of tests-hooks-and-orchestrator, which took 15m32s of its 20
# minutes (run 43220859648, budget-watch issue #9391): step name -> module
# paths its body names. #9078's three-step move did not show in that job's
# total, and the run's step timings were not readable, so this step was picked
# by test and subprocess counts (the job's largest step that had never moved
# and is not split), an estimate, not a measurement. It needs only temp git
# repos, no Node, no git history beyond HEAD and no prepared .claude/ live
# copies, so #9391 pinned it to orchestrate-poll group 3, then the group with
# the lightest pinned load. #9639 moved it on to group 0, and #9895 out of the
# poll matrix back to tests-hooks-and-orchestrator; it still runs once per CI
# run.
HOOKS_9391_SOURCE_JOB_ID = "tests-hooks-and-orchestrator"
HOOKS_9391_TARGET_JOB_ID = POLL_JOB_ID
# The poll group #9391 pinned the step to (kept as the record of #9391; the
# step moved on to group 0 in #9639, see MovedPollGroupThree9639StepsContractTest).
HOOKS_9391_TARGET_GROUP = 3
HOOKS_9391_SETUP_STEP = "Install Python CI dependencies"
HOOKS_9391_RUFF_LINE = (
	"ruff check --select E,F --ignore E501 workflow-templates/.claude/hooks/prepush_affected_tests.py"
)
MOVED_HOOKS_9391_STEPS = {
	"Pre-push affected-test gate tests": (
		"tests/test_prepush_affected_tests.py",
		"tests/test_implement_prepush_test_gate.py",
		"tests/test_review_prepush_test_gate.py",
		"tests/test_attempt_journal.py",
		"tests/test_acceptance_check.py",
		"tests/test_persist_postmerge_verify.py",
		"tests/test_persist_budget.py",
		"tests/test_persist_orchestrator.py",
		"tests/test_evidence_pack.py",
		"tests/test_evidence_broker.py",
	),
}


class MovedHooks9391StepsContractTest(unittest.TestCase):
	"""The step moved out of tests-hooks-and-orchestrator runs once (#9391; group 0 since #9639; back in tests-hooks-and-orchestrator since #9895)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_poll_job(self) -> None:
		# Name kept for history (#9391 moved the step into the poll job); #9895
		# moved it back to tests-hooks-and-orchestrator, so the owner is read
		# from MOVED_POLL_GROUP_ZERO_9895_STEPS.
		for name in MOVED_HOOKS_9391_STEPS:
			with self.subTest(step=name):
				# #12096 moved it on to tests-system-python leg 17.
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[hooks_12096_owner(name, MOVED_POLL_GROUP_ZERO_9895_STEPS[name])],
				)

	def test_each_step_runs_in_group_three(self) -> None:
		# Name kept for history (#9391 pinned the step to group 3); the step
		# moved on to group 0 in #9639, and out of the poll matrix back to
		# tests-hooks-and-orchestrator in #9895
		# (MovedPollGroupZero9895StepsContractTest). The step is no longer
		# group-pinned; since #12096 it carries only its one
		# tests-system-python leg guard.
		for name in MOVED_HOOKS_9391_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				for _owner, step in self.owning_steps(name):
					if hooks_12096_guard(name) is not None:
						self.assertEqual(step.get("if"), hooks_12096_guard(name))
					else:
						self.assertNotIn("if", step)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, modules in MOVED_HOOKS_9391_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			run = steps[0][1]["run"]
			self.assertIn(HOOKS_9391_RUFF_LINE, run)
			self.assertTrue((REPO_ROOT / "workflow-templates/.claude/hooks/prepush_affected_tests.py").is_file())
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, run)

	def test_moved_steps_left_the_hooks_job(self) -> None:
		# Name kept for history (#9391 moved the step out of this job). #9895
		# moved it back, the only job with a recorded total that includes the
		# step (15m32s, #9391), so the step must now appear here exactly once,
		# and nowhere in this job when its #9895 owner is another job.
		source_names = [step.get("name") for step in self.jobs()[HOOKS_9391_SOURCE_JOB_ID]["steps"]]
		for name in MOVED_HOOKS_9391_STEPS:
			with self.subTest(step=name):
				# #12096 moved it out again, to tests-system-python leg 17.
				owner = hooks_12096_owner(name, MOVED_POLL_GROUP_ZERO_9895_STEPS.get(name, ""))
				expected = 1 if owner == HOOKS_9391_SOURCE_JOB_ID else 0
				self.assertEqual(source_names.count(name), expected)

	def test_moved_steps_run_after_the_poll_job_setup(self) -> None:
		# Name kept for history; since #9895 the setup order is checked in the
		# step's current owner job.
		for name in MOVED_HOOKS_9391_STEPS:
			owner = hooks_12096_owner(name, MOVED_POLL_GROUP_ZERO_9895_STEPS[name])
			names = [step.get("name") for step in self.jobs()[owner]["steps"]]
			with self.subTest(step=name):
				self.assertIn(HOOKS_9391_SETUP_STEP, names, owner)
				self.assertIn(name, names)
				self.assertLess(names.index(HOOKS_9391_SETUP_STEP), names.index(name))


# Steps moved out of tests-hooks-and-orchestrator, which took 16m09s of its 20
# minutes (run 43544291165, budget-watch issue #9496): step name -> (target
# poll group, module paths its body names). The run's step timings were not
# readable, so the steps were picked by test and subprocess counts, an
# estimate, not a measurement. The merge-train step (the job's largest step
# that needs no git history or prepared .claude/ live copies) runs in group 0,
# which had carried its slice, the fast-fail subset, since #9450 the
# check-failure triage step after #9214 and since #9639 the pre-push
# affected-test gate step (its headroom is unmeasured); the
# Semble and pre-seed steps run in group 1, which pinned only the
# review-pipeline plumbing step. #10261 moved the merge-train step on to
# group 2, and #10587 out of the poll matrix to tests-system-python leg 31.
HOOKS_9496_SOURCE_JOB_ID = "tests-hooks-and-orchestrator"
HOOKS_9496_TARGET_JOB_ID = POLL_JOB_ID
HOOKS_9496_SETUP_STEP = "Install Python CI dependencies"
# The merge-train step's module list, kept from MOVED_HOOKS_9496_STEPS when
# #10587 moved the step out of the poll matrix.
MERGE_TRAIN_9496_MODULES = (
	MERGE_TRAIN_MODULE,
	"tests/test_gh_helpers_parse_reset_header.py",
	"tests/test_gh_retry_stdout_isolation.py",
	"tests/test_gh_retry_permanent_auth_failures.py",
	"tests/test_gh_retry_final_stderr_redaction.py",
	"tests/test_gh_api_retry.py",
	"tests/test_gh_api_retry_py.py",
	"tests/test_gh_pr_comments_argv_limit.py",
)
MOVED_HOOKS_9496_STEPS = {
	# The merge-train step (MERGE_TRAIN_STEP_NAME) went to group 0 here, to
	# group 2 in #10261 and to tests-system-python leg 31 in #10587; see
	# MergeTrainStepContractTest and MovedPollGroupTwo10587StepsContractTest.
	"Review Semble contract test": (
		1,
		("tests/test_review_semble_contract.py",),
	),
	"Clarify sandbox base image pre-seed tests (#6985)": (
		1,
		("tests/test_clarify_sandbox_base_image_preseed.py",),
	),
}
# The steps group 0 pins after the fast-fail subset, in order (#9496).
# Empty since #10261 moved the merge-train step on to group 2.
POLL_GROUP_ZERO_9496_PINNED_STEPS = ()


class MovedHooks9496StepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-hooks-and-orchestrator run once, in orchestrate-poll group 1 (#9496; merge-train left the matrix in #10587)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_poll_job(self) -> None:
		for name in MOVED_HOOKS_9496_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[HOOKS_9496_TARGET_JOB_ID],
				)

	def test_each_step_runs_in_its_group(self) -> None:
		# Without the guard a step would run in every group; a wrong index
		# would skip it silently.
		for name, (group, _modules) in MOVED_HOOKS_9496_STEPS.items():
			with self.subTest(step=name):
				self.assertLess(group, poll_group_count())
				self.assertEqual(GROUP_PINNED_STEPS.get(name), group)
				self.assertEqual(poll_job_step(name).get("if"), f"strategy.job-index == {group}")

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_group, modules) in MOVED_HOOKS_9496_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			run = steps[0][1]["run"]
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, run)

	def test_preseed_step_keeps_its_runner_temp_tmpdir(self) -> None:
		run = poll_job_step("Clarify sandbox base image pre-seed tests (#6985)")["run"]
		self.assertIn('TMPDIR="${RUNNER_TEMP}"', run)

	def test_moved_steps_left_the_hooks_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[HOOKS_9496_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_HOOKS_9496_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_poll_job_setup(self) -> None:
		names = [step.get("name") for step in load_poll_job()["steps"]]
		self.assertIn(HOOKS_9496_SETUP_STEP, names)
		for name in MOVED_HOOKS_9496_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(names.index(HOOKS_9496_SETUP_STEP), names.index(name))

	def test_moved_steps_run_after_the_poll_slice(self) -> None:
		"""Appended after the poll slice, so the fast-fail signal and slice are not delayed."""
		names = [step.get("name") for step in load_poll_job()["steps"]]
		slice_index = names.index("Orchestrate poll process unit tests")
		for name in MOVED_HOOKS_9496_STEPS:
			with self.subTest(step=name):
				self.assertLess(slice_index, names.index(name))

	def test_group_one_guarded_steps_match_its_pins(self) -> None:
		"""Every group-1 guarded step is pinned once in GROUP_PINNED_STEPS, and vice versa (#9496)."""
		group_one_guarded = [
			step.get("name")
			for step in load_poll_job()["steps"]
			if str(step.get("if", "")) == "strategy.job-index == 1"
		]
		self.assertEqual(len(group_one_guarded), len(set(group_one_guarded)))
		self.assertEqual(set(group_one_guarded), {name for name, group in GROUP_PINNED_STEPS.items() if group == 1})


# The #9496 picks were estimates because the run's step results had no
# durations (#10071). Each moved step now prints its own elapsed seconds from
# an EXIT trap, so the line also prints when the step fails, and the next
# budget-watch pick can read the duration from the log.
STEP_ELAPSED_TRAP_10071 = "trap 'echo \"step elapsed: ${SECONDS}s\"' EXIT"
STEP_ELAPSED_10071_STEPS = (
	MERGE_TRAIN_STEP_NAME,
	"Review Semble contract test",
	"Clarify sandbox base image pre-seed tests (#6985)",
)
STEP_ELAPSED_10071_LINE_RE = re.compile(r"^step elapsed: \d+s$", re.MULTILINE)


class StepElapsedLine10071ContractTest(unittest.TestCase):
	"""The three #9496 steps print their elapsed seconds on success and on failure (#10071)."""

	def step_run(self, name: str) -> str:
		# #10587 moved the merge-train step to tests-system-python; the other
		# two still run in orchestrate-poll.
		if name == MERGE_TRAIN_STEP_NAME:
			return merge_train_job_step(name)["run"]
		return poll_job_step(name)["run"]

	def run_trap(self, exit_code: int) -> subprocess.CompletedProcess:
		script = f"set -euo pipefail\n{STEP_ELAPSED_TRAP_10071}\nexit {exit_code}\n"
		return subprocess.run(
			["bash", "-c", script],
			capture_output=True,
			text=True,
			timeout=30,
			check=False,
		)

	def test_each_step_prints_its_elapsed_seconds(self) -> None:
		for name in STEP_ELAPSED_10071_STEPS:
			with self.subTest(step=name):
				self.assertEqual(self.step_run(name).count(STEP_ELAPSED_TRAP_10071), 1)

	def test_trap_is_set_before_the_first_command(self) -> None:
		for name in STEP_ELAPSED_10071_STEPS:
			with self.subTest(step=name):
				run = self.step_run(name)
				lines = run.splitlines()
				self.assertEqual(lines[0].strip(), "set -euo pipefail")
				self.assertEqual(lines[1].strip(), STEP_ELAPSED_TRAP_10071)
				trap_index = run.index(STEP_ELAPSED_TRAP_10071)
				self.assertLess(trap_index, run.index("python3"))
				# No `exit` may run before the trap is set, or that path would
				# skip the elapsed line.
				self.assertNotIn("exit", run[:trap_index])

	def test_trap_prints_on_failure_and_keeps_the_exit_status(self) -> None:
		result = self.run_trap(3)
		self.assertEqual(result.returncode, 3)
		self.assertEqual(len(STEP_ELAPSED_10071_LINE_RE.findall(result.stdout)), 1, result.stdout)

	def test_trap_prints_on_success(self) -> None:
		result = self.run_trap(0)
		self.assertEqual(result.returncode, 0)
		self.assertEqual(len(STEP_ELAPSED_10071_LINE_RE.findall(result.stdout)), 1, result.stdout)


# Step moved from orchestrate-poll group 3 to group 0: orchestrate-poll (3)
# took 15m17s of its 20 minutes on main (run 43993691500, budget-watch issue
# #9639). The run's step results gave statuses only, with no durations, so the
# pick is an estimate, not a measurement: the step was group 3's newest load
# (#9391) and likely the heavier of its two pinned steps (about 472 tests in 10
# serial pytest runs). The target is chosen by the weight of a group's pinned
# steps, not their count: group 0 pins the fast-fail subset (11 tests) and the
# triage step (about 162s, #9450). Group 1 is avoided because it pins the
# review-pipeline plumbing step (about 367 tests, 145 subprocess sites), which
# #8805 kept apart from another heavy step (POLL_GROUP_ONE_8805_KEPT_STEP_NAME).
# Name and body unchanged; the step still runs once per CI run.
# #9895 then moved the step out of the poll matrix back to
# tests-hooks-and-orchestrator; POLL_GROUP_THREE_9639_TARGET_GROUP is kept as
# the record of #9639.
POLL_GROUP_THREE_9639_SOURCE_GROUP = 3
POLL_GROUP_THREE_9639_TARGET_GROUP = 0
POLL_GROUP_THREE_9639_SETUP_STEP = "Install Python CI dependencies"
MOVED_POLL_GROUP_THREE_9639_STEPS = {
	"Pre-push affected-test gate tests": POLL_GROUP_THREE_9639_TARGET_GROUP,
}


class MovedPollGroupThree9639StepsContractTest(unittest.TestCase):
	"""The pre-push gate step left orchestrate-poll group 3 (#9639) and runs once (tests-hooks-and-orchestrator since #9895)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_step_runs_once_in_its_target_group(self) -> None:
		# Name kept for history (#9639 pinned the step to group 0); #9895 moved
		# it out of the poll matrix, so it runs once in its new job and is no
		# longer guarded to group 0.
		for name, group in MOVED_POLL_GROUP_THREE_9639_STEPS.items():
			with self.subTest(step=name):
				owners = self.owning_steps(name)
				# Since #12096 the owner is tests-system-python, guarded to leg 17.
				self.assertEqual([owner for owner, _step in owners], [hooks_12096_owner(name, POLL_GROUP_ZERO_9895_TARGET_JOB_ID)])
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				self.assertNotEqual(owners[0][1].get("if"), f"strategy.job-index == {group}")
				if hooks_12096_guard(name) is not None:
					self.assertEqual(owners[0][1].get("if"), hooks_12096_guard(name))
				else:
					self.assertNotIn("if", owners[0][1])

	def test_step_left_group_three(self) -> None:
		source_guard = f"strategy.job-index == {POLL_GROUP_THREE_9639_SOURCE_GROUP}"
		source_names = {
			step.get("name")
			for step in load_poll_job()["steps"]
			if str(step.get("if", "")) == source_guard
		}
		for name in MOVED_POLL_GROUP_THREE_9639_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)
				self.assertNotIn(name, POLL_GROUP_THREE_8472_REMAINING_STEPS)

	def test_step_avoids_the_last_group(self) -> None:
		for name, group in MOVED_POLL_GROUP_THREE_9639_STEPS.items():
			with self.subTest(step=name):
				self.assertNotEqual(group, poll_group_count() - 1)
				self.assertNotIn(name, LAST_GROUP_PINNED_STEPS)

	def test_step_runs_after_the_poll_job_setup(self) -> None:
		# Name kept for history; since #9895 the order is checked in the step's
		# current owner job (tests-system-python since #12096).
		for name in MOVED_POLL_GROUP_THREE_9639_STEPS:
			owner = hooks_12096_owner(name, POLL_GROUP_ZERO_9895_TARGET_JOB_ID)
			names = [step.get("name") for step in self.jobs()[owner]["steps"]]
			self.assertIn(POLL_GROUP_THREE_9639_SETUP_STEP, names)
			setup_index = names.index(POLL_GROUP_THREE_9639_SETUP_STEP)
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(setup_index, names.index(name))

	def test_step_body_is_unchanged(self) -> None:
		for name in MOVED_POLL_GROUP_THREE_9639_STEPS:
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			body = steps[0][1]["run"]
			self.assertIn(HOOKS_9391_RUFF_LINE, body)
			for module in MOVED_HOOKS_9391_STEPS[name]:
				with self.subTest(step=name, module=module):
					self.assertIn(module, body)

	def test_step_stays_apart_from_the_plumbing_step(self) -> None:
		# The review-pipeline plumbing step (group 1 from #8805, group 0 since
		# #10443) and the heavy pre-push gate step must not share a leg.
		# Since #9895 the step is in no poll leg, so this reads the workflow.
		# Since #10695 the plumbing step is in no poll leg either: it runs on
		# its one tests-system-python leg (16 from #10695, 7 since #11417),
		# and the pre-push gate step is absent from the poll job, so the two
		# can share no leg.
		self.assertNotIn(POLL_GROUP_ONE_8805_KEPT_STEP_NAME, GROUP_PINNED_STEPS)
		poll_names = {step.get("name") for step in load_poll_job()["steps"]}
		self.assertNotIn(POLL_GROUP_ONE_8805_KEPT_STEP_NAME, poll_names)
		self.assertIsNotNone(poll_group_zero_10695_guard(POLL_GROUP_ONE_8805_KEPT_STEP_NAME))
		self.assertEqual(
			ci_workflow_step_10662(POLL_GROUP_ONE_8805_KEPT_STEP_NAME).get("if"),
			poll_group_zero_10695_guard(POLL_GROUP_ONE_8805_KEPT_STEP_NAME),
		)
		for name in MOVED_POLL_GROUP_THREE_9639_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, poll_names)
				self.assertNotIn(name, GROUP_PINNED_STEPS)


# Step moved out of the orchestrate-poll matrix (group 0), which took 20m02s of
# its 20 minutes on main (run 44909097036, budget-watch issue #9895), so it
# was cancelled at its timeout. The step arrived in group 0 with #9639 the
# same day; before that, six CI runs were cancelled mid-step while it sat in
# group 3. The run's step results carry statuses only, and no candidate job's
# current total with this step is measured. tests-hooks-and-orchestrator ran
# 15m32s with it (run 43220859648, #9391), but #9420 later moved six steps
# (MOVED_HEAL_9420_STEPS) into that job, so its total now is unmeasured and
# above 15m32s. tests-heal-plan-and-validation last took 15m35s (run
# 43314513853, #9420) and then lost those six steps. The target was kept as
# the only single-leg job that has run this step inside its cap, a judgment,
# not a measured margin. Name and body unchanged; the target job has no
# matrix, so the step runs unguarded, once per CI run, after the same pip
# install.
POLL_GROUP_ZERO_9895_SOURCE_JOB_ID = POLL_JOB_ID
POLL_GROUP_ZERO_9895_TARGET_JOB_ID = "tests-hooks-and-orchestrator"
POLL_GROUP_ZERO_9895_SETUP_STEP = "Install Python CI dependencies"
POLL_GROUP_ZERO_9895_TIMEOUT_MINUTES = 20
MOVED_POLL_GROUP_ZERO_9895_STEPS = {
	"Pre-push affected-test gate tests": POLL_GROUP_ZERO_9895_TARGET_JOB_ID,
}


class MovedPollGroupZero9895StepsContractTest(unittest.TestCase):
	"""The pre-push gate step moved out of orchestrate-poll group 0 runs once, in tests-hooks-and-orchestrator (#9895)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_its_target_job(self) -> None:
		# #12096 moved the step on to tests-system-python leg 17.
		for name, job_id in MOVED_POLL_GROUP_ZERO_9895_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [hooks_12096_owner(name, job_id)])

	def test_each_step_has_no_matrix_guard(self) -> None:
		# Name kept for history; since #12096 the step carries its one-leg guard.
		for name in MOVED_POLL_GROUP_ZERO_9895_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				steps = self.owning_steps(name)
				self.assertEqual(len(steps), 1, name)
				for _owner, step in steps:
					if hooks_12096_guard(name) is not None:
						self.assertEqual(step.get("if"), hooks_12096_guard(name))
					else:
						self.assertNotIn("if", step)

	def test_each_step_body_is_unchanged(self) -> None:
		for name in MOVED_POLL_GROUP_ZERO_9895_STEPS:
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			body = steps[0][1]["run"]
			self.assertIn(HOOKS_9391_RUFF_LINE, body)
			for module in MOVED_HOOKS_9391_STEPS[name]:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, body)

	def test_moved_steps_left_the_poll_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[POLL_GROUP_ZERO_9895_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_POLL_GROUP_ZERO_9895_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_target_job_setup(self) -> None:
		for name, recorded_job_id in MOVED_POLL_GROUP_ZERO_9895_STEPS.items():
			job_id = hooks_12096_owner(name, recorded_job_id)
			names = [step.get("name") for step in self.jobs()[job_id]["steps"]]
			with self.subTest(step=name):
				self.assertIn(POLL_GROUP_ZERO_9895_SETUP_STEP, names, job_id)
				self.assertIn(name, names)
				self.assertLess(names.index(POLL_GROUP_ZERO_9895_SETUP_STEP), names.index(name))

	def test_no_target_is_the_source_job(self) -> None:
		for name, job_id in MOVED_POLL_GROUP_ZERO_9895_STEPS.items():
			with self.subTest(step=name):
				self.assertNotEqual(job_id, POLL_GROUP_ZERO_9895_SOURCE_JOB_ID)

	def test_target_has_no_matrix_and_timeouts_are_unchanged(self) -> None:
		jobs = self.jobs()
		self.assertNotIn("strategy", jobs[POLL_GROUP_ZERO_9895_TARGET_JOB_ID])
		self.assertEqual(
			hosted_timeout_minutes(jobs[POLL_GROUP_ZERO_9895_TARGET_JOB_ID].get("timeout-minutes")),
			POLL_GROUP_ZERO_9895_TIMEOUT_MINUTES,
		)
		# #9916 deliberately raised the source poll job's limit; the target stays at 20.
		self.assertEqual(
			hosted_timeout_minutes(jobs[POLL_GROUP_ZERO_9895_SOURCE_JOB_ID].get("timeout-minutes")),
			POLL_JOB_TIMEOUT_MINUTES,
		)


# Issue #9021: orchestrate-poll (0) took 15m15s of its 20 minutes (run
# 42426489708). The CI wiring guard part 2 step stayed in group 0, by name and
# guard, until #9214, and splits its test functions across 4 local processes,
# the way the part 1 step did in #8246. Its module set stays pinned by the
# #8772 constants.
# Issue #9214: orchestrate-poll (0) took 15m51s of its 20 minutes (run
# 42933243586), so the step moved, name and body unchanged, out of the poll
# matrix into tests-release-and-log-analysis, where it ran unguarded.
# Issue #10703: tests-release-and-log-analysis took 15m24s of its 20 minutes
# (run 47455364938), so the step moved on, name and body unchanged, to
# tests-system-python, guarded to leg 22 (MOVED_RELEASE_10703_STEPS).
WIRING_PART2_STEP_NAME = POLL_GROUP_TWO_8772_STEP_NAME
# The poll group the step ran in before #9214 (kept for reference only).
WIRING_PART2_GROUP = 0
WIRING_PART2_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
WIRING_PART2_SHARDS = 4
WIRING_PART2_AWK_RE = re.compile(
	r"""awk -v n="\$\{wg2_shard\}" -v total="\$\{wg2_shards\}" '(?P<expr>[^']+)'"""
)


def wiring_part2_job_step() -> dict:
	steps = yaml.safe_load(expanded_ci_text())["jobs"][WIRING_PART2_JOB_ID]["steps"]
	for step in steps:
		if step.get("name") == WIRING_PART2_STEP_NAME:
			return step
	raise AssertionError(f"{WIRING_PART2_JOB_ID} step not found: {WIRING_PART2_STEP_NAME}")


def run_wiring_part2_judge(step_run: str, files: dict[int, dict[str, str]]) -> subprocess.CompletedProcess:
	"""Run the wiring part 2 step's judgment part against fake shard files.

	`files` maps a shard index to the files it left (`txt`, `log`, `rc`).
	The cut starts after the reap loop and ends at the final exit, so the
	shipped shell is exercised, pointed at a temp dir.
	"""
	start = step_run.index("wg2_ids=()")
	end = step_run.index("\nfi\n", step_run.index("wiring guard part 2 shards failed")) + len("\nfi\n")
	with tempfile.TemporaryDirectory(prefix="test_wg2_judge_") as tmp:
		for shard, shard_files in files.items():
			for suffix, content in shard_files.items():
				Path(tmp, f"wiring_part2_shard_{shard}.{suffix}").write_text(content, encoding="utf-8")
		script = step_run[start:end].replace("/tmp/wiring_part2_", f"{tmp}/wiring_part2_")
		return subprocess.run(
			["bash", "-c", f"set -euo pipefail\nwg2_shards={WIRING_PART2_SHARDS}\n{script}"],
			capture_output=True,
			text=True,
			check=False,
		)


def run_wiring_part2_filter(
	step_run: str, modules: list[str], collect_log: str
) -> tuple[subprocess.CompletedProcess, list[str]]:
	"""Run the part 2 step's ID filter and per-module guard against a fake collect log.

	Returns the process result and the filtered test IDs it wrote.
	"""
	start = step_run.index("printf '%s\\n' \"${wg2_modules[@]}\"")
	end = step_run.index("\n", step_run.index('echo "wiring guard part 2: ')) + 1
	with tempfile.TemporaryDirectory(prefix="test_wg2_filter_") as tmp:
		Path(tmp, "wiring_part2_collect.log").write_text(collect_log, encoding="utf-8")
		script = step_run[start:end].replace("/tmp/wiring_part2_", f"{tmp}/wiring_part2_")
		array = " ".join(f"'{module}'" for module in modules)
		result = subprocess.run(
			["bash", "-c", f"set -euo pipefail\nwg2_shards={WIRING_PART2_SHARDS}\nwg2_modules=({array})\n{script}"],
			capture_output=True,
			text=True,
			check=False,
		)
		tests_file = Path(tmp, "wiring_part2_tests.txt")
		tests = tests_file.read_text(encoding="utf-8").splitlines() if tests_file.exists() else []
		return result, tests


class WiringGuardPartTwoShardingContractTest(unittest.TestCase):
	"""The wiring guard part 2 step runs its 53 modules in local shards (#9021).

	`orchestrate-poll (0)` took 15m15s of its 20 minutes (run 42426489708).
	The step stayed in group 0, by name and guard, until #9214, and splits
	its test functions across 4 processes, the way #8150 and #8246 did. Its module
	set is pinned by the #8772/#8980 constants. Every listed module must
	collect at least one test, every test must run exactly once, and a shard
	that fails or records no exit code must fail the step.

	From #9214 the step ran, name and body unchanged, in
	tests-release-and-log-analysis without a matrix guard. Since #10703 it
	runs in tests-system-python on leg 22 only.
	"""

	def setUp(self) -> None:
		self.step = wiring_part2_job_step()
		self.run = self.step["run"]

	def green(self) -> dict[int, dict[str, str]]:
		return {n: {"txt": f"t{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(WIRING_PART2_SHARDS)}

	def modules(self) -> tuple[str, ...]:
		array = re.search(r"wg2_modules=\((?P<mods>[^)]*)\)", self.run)
		self.assertIsNotNone(array)
		return tuple(array.group("mods").split())

	def test_step_runs_unguarded_in_the_release_job(self) -> None:
		jobs = yaml.safe_load(expanded_ci_text())["jobs"]
		owners = [
			job_id
			for job_id, job in jobs.items()
			for step in job.get("steps", [])
			if step.get("name") == WIRING_PART2_STEP_NAME
		]
		self.assertEqual(owners, [WIRING_PART2_JOB_ID])
		# Name kept; since #10703 the step runs once per CI run on leg 22 of
		# tests-system-python, so its only guard is that leg.
		self.assertEqual(self.step.get("if"), release_10703_guard(WIRING_PART2_STEP_NAME))
		self.assertIsNotNone(release_10703_guard(WIRING_PART2_STEP_NAME))
		self.assertNotIn(WIRING_PART2_STEP_NAME, GROUP_PINNED_STEPS)
		self.assertIn(f"wg2_shards={WIRING_PART2_SHARDS}", self.run)

	def test_module_array_is_the_pinned_set_and_the_only_paths_named(self) -> None:
		modules = self.modules()
		# No module path may appear in the body outside the array.
		self.assertEqual(modules, tuple(re.findall(r"tests/[A-Za-z0-9_]+\.py", self.run)))
		self.assertEqual(len(modules), POLL_GROUP_TWO_8772_MODULE_COUNT)
		self.assertEqual(len(set(modules)), POLL_GROUP_TWO_8772_MODULE_COUNT)
		digest = hashlib.sha256("\n".join(sorted(modules)).encode("utf-8")).hexdigest()
		self.assertEqual(digest, POLL_GROUP_TWO_8772_MODULE_SET_SHA256, modules)
		for module in modules:
			with self.subTest(module=module):
				self.assertTrue((REPO_ROOT / module).is_file(), module)

	def test_collection_error_strings_are_present(self) -> None:
		self.assertIn('--collect-only -q -p no:cacheprovider "${wg2_modules[@]}"', self.run)
		self.assertIn("Test collection failed for the wiring guard part 2 modules.", self.run)
		self.assertIn("No tests collected from ${wg2_module}.", self.run)
		self.assertIn("No tests collected from the wiring guard part 2 modules.", self.run)
		# The collect log reaches the job log prefixed, so its text cannot act
		# as a workflow command.
		self.assertIn("|| { sed 's/^/| /' /tmp/wiring_part2_collect.log;", self.run)
		self.assertNotIn("cat /tmp/wiring_part2_collect.log", self.run)

	def test_partition_expression_is_a_true_partition(self) -> None:
		match = WIRING_PART2_AWK_RE.search(self.run)
		self.assertIsNotNone(match)
		expression = match.group("expr").strip()
		self.assertEqual(expression, "NR % total == n")
		names = [f"tests/test_x.py::test_{i:03d}" for i in range(97)]
		for total in range(1, 7):
			with self.subTest(shards=total):
				collected: list[str] = []
				for n in range(total):
					collected.extend(ShardPartitionTest.shard(self, names, total, n, expression))
				self.assertCountEqual(collected, names)

	def test_partition_covers_the_real_test_functions(self) -> None:
		import ast

		names: list[str] = []
		for module in self.modules():
			tree = ast.parse((REPO_ROOT / module).read_text(encoding="utf-8"))
			names.extend(
				f"{module}::{node.name}"
				for node in ast.walk(tree)
				if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
			)
		self.assertGreater(len(names), 0)
		expression = WIRING_PART2_AWK_RE.search(self.run).group("expr").strip()
		collected: list[str] = []
		for n in range(WIRING_PART2_SHARDS):
			collected.extend(ShardPartitionTest.shard(self, names, WIRING_PART2_SHARDS, n, expression))
		self.assertCountEqual(collected, names)

	def test_every_process_is_reaped_before_any_is_judged(self) -> None:
		self.assertLess(self.run.index('wait "${wg2_pid}"'), self.run.index("wg2_ids=()"))
		self.assertLess(self.run.index('wait "${wg2_pid}"'), self.run.index('.rc" 2>/dev/null'))

	def test_does_not_share_part_one_scratch_paths(self) -> None:
		self.assertNotIn("/tmp/wiring_part1_", self.run)
		self.assertNotIn("wg1_", self.run)

	def test_filter_keeps_listed_modules_and_groups_parametrized_cases(self) -> None:
		modules = ["tests/test_a.py", "tests/test_b.py"]
		collect_log = (
			"tests/test_a.py::test_one\n"
			"tests/test_a.py::test_two[x]\n"
			"tests/test_a.py::test_two[y]\n"
			"tests/test_b.py::TestK::test_three\n"
			"tests/other_test_a.py::test_stray\n"
			"xtests/test_a.py::test_prefixed\n"
			"\n"
			"4 tests collected in 0.1s\n"
		)
		result, tests = run_wiring_part2_filter(self.run, modules, collect_log)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(
			tests,
			[
				"tests/test_a.py::test_one",
				"tests/test_a.py::test_two",
				"tests/test_b.py::TestK::test_three",
			],
		)
		self.assertIn("wiring guard part 2: 3 test functions across 4 shards", result.stdout)

	def test_module_without_collected_tests_fails(self) -> None:
		modules = ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]
		collect_log = "tests/test_b.py::test_one\n1 test collected in 0.1s\n"
		result, _tests = run_wiring_part2_filter(self.run, modules, collect_log)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::No tests collected from tests/test_a.py.\n", result.stdout)
		self.assertIn("::error::No tests collected from tests/test_c.py.\n", result.stdout)
		self.assertNotIn("tests/test_b.py.", result.stdout)
		self.assertNotIn("test functions across", result.stdout)

	def test_all_green_passes(self) -> None:
		result = run_wiring_part2_judge(self.run, self.green())
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertNotIn("failed", result.stdout)

	def test_failing_shard_fails_the_step_with_prefixed_tail(self) -> None:
		files = self.green()
		files[1] = {"txt": "t1\n", "log": "::error::forged\nFAILED x\n", "rc": "1\n"}
		result = run_wiring_part2_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::wiring guard part 2 shards failed: 1\n", result.stdout)
		tail = result.stdout[result.stdout.index("shard 1 failed; last 40 log lines"):]
		self.assertIn("| ::error::forged", tail)
		self.assertNotIn("\n::error::forged", tail)
		group = result.stdout[: result.stdout.index("shard 1 failed; last 40 log lines")]
		self.assertIn("| ::error::forged", group)
		self.assertNotIn("\n::error::forged", "\n" + group)

	def test_missing_rc_counts_as_failure(self) -> None:
		files = self.green()
		files[2] = {"txt": "t2\n", "log": "partial\n"}
		result = run_wiring_part2_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::wiring guard part 2 shards failed: 2\n", result.stdout)

	def test_non_numeric_rc_counts_as_failure(self) -> None:
		files = self.green()
		files[0] = {"txt": "t0\n", "log": "ok\n", "rc": "zero\n"}
		result = run_wiring_part2_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::wiring guard part 2 shards failed: 0\n", result.stdout)

	def test_empty_shard_is_skipped(self) -> None:
		files = self.green()
		del files[3]
		result = run_wiring_part2_judge(self.run, files)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertNotIn("shard 3", result.stdout)


# Step moved out of orchestrate-poll group 0, which took 15m51s of its 20
# minutes (run 42933243586, budget-watch issue #9214): step name -> (target job
# id, boundary module paths its body names). The run's step timings were not
# readable; this is group 0's only step that can move whole (the fast-fail step
# reads the derive step's /tmp list, and the slice is the matrix). The target
# was chosen by test and subprocess counts, an estimate, not a measurement. The
# step needs no Node or prepared .claude/ live copies, so it runs unguarded in
# tests-release-and-log-analysis, before that job's Node 22 / vitest pair.
POLL_GROUP_ZERO_9214_SOURCE_JOB_ID = POLL_JOB_ID
POLL_GROUP_ZERO_9214_SETUP_STEP = "Install Python CI dependencies"
POLL_GROUP_ZERO_9214_NODE_STEP = HOOKS_NODE_SETUP_STEP
POLL_GROUP_ZERO_9214_FAST_FAIL_STEP = "Orchestrate poll implementation-failed regression fast-fail"
# #10703 moved the step on from tests-release-and-log-analysis to
# tests-system-python leg 22, so the target below is WIRING_PART2_JOB_ID.
MOVED_POLL_GROUP_ZERO_9214_STEPS = {
	WIRING_PART2_STEP_NAME: (WIRING_PART2_JOB_ID, POLL_GROUP_TWO_8772_BOUNDARY_MODULES),
}


class MovedPollGroupZero9214StepsContractTest(unittest.TestCase):
	"""The CI wiring guard part 2 step runs once: in tests-release-and-log-analysis (#9214), then on tests-system-python leg 22 (#10703)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_its_target_job(self) -> None:
		for name, (job_id, _modules) in MOVED_POLL_GROUP_ZERO_9214_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [job_id])

	def test_each_step_has_no_matrix_guard(self) -> None:
		for name in MOVED_POLL_GROUP_ZERO_9214_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				for _owner, step in self.owning_steps(name):
					if release_10703_guard(name) is not None:
						# #10703: one tests-system-python leg, not a poll group.
						self.assertEqual(step.get("if"), release_10703_guard(name))
					else:
						self.assertNotIn("if", step)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_job_id, modules) in MOVED_POLL_GROUP_ZERO_9214_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_poll_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[POLL_GROUP_ZERO_9214_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_POLL_GROUP_ZERO_9214_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_target_job_setup(self) -> None:
		for name, (job_id, _modules) in MOVED_POLL_GROUP_ZERO_9214_STEPS.items():
			names = [step.get("name") for step in self.jobs()[job_id]["steps"]]
			with self.subTest(step=name):
				self.assertIn(POLL_GROUP_ZERO_9214_SETUP_STEP, names, job_id)
				self.assertIn(name, names)
				self.assertLess(names.index(POLL_GROUP_ZERO_9214_SETUP_STEP), names.index(name))

	def test_moved_steps_run_before_the_node_pair(self) -> None:
		"""The Node 22 setup and vitest steps stay together and after the moved step (#9018)."""
		for name, (job_id, _modules) in MOVED_POLL_GROUP_ZERO_9214_STEPS.items():
			if release_10703_guard(name) is not None:
				# #10703 moved the step out of the job that owns the Node pair;
				# the pair must still stay together there.
				release_names = [step.get("name") for step in self.jobs()[RELEASE_10703_SOURCE_JOB_ID]["steps"]]
				with self.subTest(step=name):
					self.assertNotIn(name, release_names)
					self.assertIn(POLL_GROUP_ZERO_9214_NODE_STEP, release_names)
					node_index = release_names.index(POLL_GROUP_ZERO_9214_NODE_STEP)
					self.assertLess(node_index + 1, len(release_names))
					self.assertEqual(release_names[node_index + 1], HOOKS_VITEST_STEP)
				continue
			names = [step.get("name") for step in self.jobs()[job_id]["steps"]]
			with self.subTest(step=name):
				self.assertIn(POLL_GROUP_ZERO_9214_NODE_STEP, names, job_id)
				node_index = names.index(POLL_GROUP_ZERO_9214_NODE_STEP)
				self.assertLess(names.index(name), node_index)
				self.assertLess(node_index + 1, len(names))
				self.assertEqual(names[node_index + 1], HOOKS_VITEST_STEP)

	def test_no_target_is_the_source_job(self) -> None:
		for name, (job_id, _modules) in MOVED_POLL_GROUP_ZERO_9214_STEPS.items():
			with self.subTest(step=name):
				self.assertNotEqual(job_id, POLL_GROUP_ZERO_9214_SOURCE_JOB_ID)

	def test_group_zero_keeps_only_its_slice_and_fast_fail(self) -> None:
		group_zero_guarded = [
			step.get("name")
			for step in self.jobs()[POLL_GROUP_ZERO_9214_SOURCE_JOB_ID]["steps"]
			if str(step.get("if", "")) == "strategy.job-index == 0"
		]
		# Issue #9450 pinned the check-failure triage step to group 0, after the
		# fast-fail step; #9639 pinned the pre-push gate step there, right after
		# the fast-fail step in workflow order, and #9895 moved it out of the
		# poll matrix back to tests-hooks-and-orchestrator. Since #9496 group 0
		# also runs the merge-train step, before the triage step. Since #10182
		# group 0 also runs the post-Codex recovery step, after the triage step.
		# Since #10261 group 0 pins no step besides the fast-fail subset; any
		# new group-0 step must update this test on purpose. #10301 pinned the
		# validation self-test step to group 0, after the fast-fail step, and
		# #10375 moved it on to tests-system-python leg 0 (leg 7 since
		# #10413).
		# #10375 moved it on to tests-system-python leg 0. #10443 pinned the
		# review-pipeline plumbing step to group 0 (moved from group 1), after
		# the fast-fail step in workflow order; #10695 moved it on to
		# tests-system-python leg 16, so group 0 again guards only the
		# fast-fail step.
		# #11196 moved the fast-fail step on to tests-system-python leg 4
		# (MOVED_POLL_GROUP_ZERO_11196_STEPS), so group 0 then guarded no step.
		# #11763 added heal part 3 to group 0 on purpose; #12288 moved it on to
		# tests-heal-plan-and-validation, so group 0 again guards no step.
		self.assertEqual(group_zero_guarded, heal_11763_parts_in_group(0))
		# Since #10695 no other step is pinned to group 0.
		self.assertEqual(
			{name for name, group in GROUP_PINNED_STEPS.items() if group == 0},
			set(heal_11763_parts_in_group(0)),
		)


# Step moved out of tests-release-and-log-analysis, which took 15m19s of its 20
# minutes (run 43352637124, budget-watch issue #9450): step name -> (target job
# id, module paths its body names). The run's step timings were not readable;
# the pick is the job's slowest unsplit step after the CI wiring guard part 2
# step in the planning sandbox (about 162s), a relative weight, not a
# measurement. When #9450 was planned, group 0 had pinned no step since #9214
# moved part 2 out of it; since #9496 it also pins the merge-train step.
RELEASE_9450_SOURCE_JOB_ID = "tests-release-and-log-analysis"
RELEASE_9450_SETUP_STEP = "Install Python CI dependencies"
# #10261 moved the step on from group 0 to group 2, #10320 from group 2 to
# group 1, and #10523 out of the matrix to tests-heal-plan-and-validation
# (see MovedPollGroupOne10523StepsContractTest), which has no matrix and no
# "Derive orchestrate poll test subsets" step. #10628 moved it on to
# tests-system-python leg 27 (see MovedHeal10628StepsContractTest).
RELEASE_9450_TARGET_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
RELEASE_9450_TIMEOUT_MINUTES = 20
RELEASE_9450_STEP_NAME = "Check-failure triage workflow security tests"
MOVED_RELEASE_9450_STEPS = {
	RELEASE_9450_STEP_NAME: (
		RELEASE_9450_TARGET_JOB_ID,
		(
			"tests/test_check_failure_triage_workflow_security.py",
			"tests/test_check_failure_triage_post_stage.py",
		),
	),
}


class MovedRelease9450StepsContractTest(unittest.TestCase):
	"""The check-failure triage step runs once, in tests-system-python leg 27 (#9450, #10261, #10320, #10523, #10628)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_its_target_job(self) -> None:
		for name, (job_id, _modules) in MOVED_RELEASE_9450_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [job_id])

	def test_each_step_runs_once_without_a_group_guard(self) -> None:
		# From #10523 the target job had no matrix, so a group guard would
		# never have matched. Since #10628 the step runs on one
		# tests-system-python leg: without its exact leg guard these security
		# tests would run on all 32 legs, with a wrong one on none.
		for name, (job_id, _modules) in MOVED_RELEASE_9450_STEPS.items():
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				steps = self.owning_steps(name)
				self.assertEqual(len(steps), 1)
				if job_id == SYSTEM_PYTHON_JOB_ID_10587:
					self.assertIsNotNone(heal_10628_guard(name))
					self.assertEqual(steps[0][1].get("if"), heal_10628_guard(name))
				else:
					self.assertNotIn("strategy", self.jobs()[job_id])
					self.assertNotIn("if", steps[0][1])

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_job_id, modules) in MOVED_RELEASE_9450_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[RELEASE_9450_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_RELEASE_9450_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_the_target_job_setup(self) -> None:
		for name, (job_id, _modules) in MOVED_RELEASE_9450_STEPS.items():
			names = [step.get("name") for step in self.jobs()[job_id]["steps"]]
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertIn(RELEASE_9450_SETUP_STEP, names, job_id)
				self.assertLess(names.index(RELEASE_9450_SETUP_STEP), names.index(name))

	def test_no_target_is_the_source_job(self) -> None:
		for name, (job_id, _modules) in MOVED_RELEASE_9450_STEPS.items():
			with self.subTest(step=name):
				self.assertNotEqual(job_id, RELEASE_9450_SOURCE_JOB_ID)

	def test_source_and_target_timeouts_are_unchanged(self) -> None:
		jobs = self.jobs()
		self.assertEqual(hosted_timeout_minutes(jobs[RELEASE_9450_SOURCE_JOB_ID].get("timeout-minutes")), RELEASE_9450_TIMEOUT_MINUTES)
		# #9916 deliberately raised the poll job's limit; the source job stays at 20.
		self.assertEqual(hosted_timeout_minutes(jobs[POLL_JOB_ID].get("timeout-minutes")), POLL_JOB_TIMEOUT_MINUTES)


# Steps moved out of tests-heal-plan-and-validation, which took 15m35s of its 20
# minutes (run 43314513853, budget-watch issue #9420, re-issued as #9684), to the
# end of tests-hooks-and-orchestrator: step name -> module paths its body names.
# That run's step timings could not be read, so the pick is an estimate from
# planning-sandbox timings and test and subprocess counts. The last three are the
# #8208 group pinned by MovedReleaseToHealStepsContractTest.
HEAL_9420_SOURCE_JOB_ID = "tests-heal-plan-and-validation"
HEAL_9420_TARGET_JOB_ID = "tests-hooks-and-orchestrator"
HEAL_9420_SETUP_STEP = "Install Python CI dependencies"
HEAL_9420_TIMEOUT_MINUTES = 20
MOVED_HEAL_9420_STEPS = {
	"Merge probe unit tests": (
		"tests/test_merge_probe.py",
	),
	"Validation shell-quoting and credential-scrub tests": (
		"tests/test_render_validation_templates_shell_quoting.py",
		"tests/test_validate_driver_credential_scrub.py",
		"tests/test_validation_streaming_output.py",
		"tests/test_validate_scheduled_mode.py",
		"tests/test_validate_scheduled_sink.py",
		"tests/test_validate_presetup_cleanup_contract.py",
	),
	"Shared PR check-runs merge gate (pr_checks_lib) tests": (
		"tests/test_pr_checks_lib_required_filter.py",
	),
	"Mark-stable release-tag refspec contract test": (
		"tests/test_mark_stable_release_tag_refspec_contract.py",
	),
	"Release CI gate tests (stubbed gh; both release workflows)": (
		"tests/test_release_ci_gate.py",
	),
	"Cancelled CI sweep recovery tests": (
		"tests/test_ci_cancelled_rerun.py",
	),
}


class MovedHeal9420StepsContractTest(unittest.TestCase):
	"""The six steps moved out of the heal job run once, in tests-hooks-and-orchestrator (#9420)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_hooks_job(self) -> None:
		for name in MOVED_HEAL_9420_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[HEAL_9420_TARGET_JOB_ID],
				)

	def test_each_step_has_no_guard(self) -> None:
		for name in MOVED_HEAL_9420_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					self.assertNotIn("if", step)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, modules in MOVED_HEAL_9420_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[HEAL_9420_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_HEAL_9420_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_setup_in_their_original_order(self) -> None:
		names = [step.get("name") for step in self.jobs()[HEAL_9420_TARGET_JOB_ID]["steps"]]
		self.assertIn(HEAL_9420_SETUP_STEP, names)
		setup_index = names.index(HEAL_9420_SETUP_STEP)
		positions = []
		for name in MOVED_HEAL_9420_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(setup_index, names.index(name))
				positions.append(names.index(name))
		self.assertEqual(positions, sorted(positions))

	def test_target_is_not_the_source_job(self) -> None:
		self.assertNotEqual(HEAL_9420_TARGET_JOB_ID, HEAL_9420_SOURCE_JOB_ID)
		self.assertEqual(RELEASE_TO_HEAL_TARGET_JOB_ID, HEAL_9420_TARGET_JOB_ID)

	def test_source_and_target_timeouts_are_unchanged(self) -> None:
		jobs = self.jobs()
		# #10400 raised the source job to 30 minutes.
		self.assertEqual(hosted_timeout_minutes(jobs[HEAL_9420_SOURCE_JOB_ID].get("timeout-minutes")), HEAL_JOB_TIMEOUT_MINUTES_10400)
		self.assertEqual(hosted_timeout_minutes(jobs[HEAL_9420_TARGET_JOB_ID].get("timeout-minutes")), HEAL_9420_TIMEOUT_MINUTES)


# Steps moved out of tests-heal-plan-and-validation, which took 18m44s of its
# 20 minutes (run 45931627782, budget-watch issue #10200): step name ->
# (orchestrate-poll matrix group, module paths its body names). The run's step
# timings were not readable; the pick is an estimate from test and subprocess
# counts. The tracking comment cap and workflow log analysis steps go to group
# 2 and the three #9363 review steps stay together in group 3, the two groups
# with the least pinned load when this was planned. Dict order is the steps'
# original relative order in the heal job. #10587 moved the workflow log
# analysis step out of the poll matrix to tests-system-python leg 30; see
# MovedPollGroupTwo10587StepsContractTest.
HEAL_10200_SOURCE_JOB_ID = "tests-heal-plan-and-validation"
HEAL_10200_SETUP_STEP = "Install Python CI dependencies"
# #10400 raised the source job to 30 minutes.
HEAL_10200_TIMEOUT_MINUTES = HEAL_JOB_TIMEOUT_MINUTES_10400
MOVED_HEAL_10200_STEPS = {
	"Tracking issue comment cap tests": (
		2,
		(
			"tests/test_tracking_comment_cap.py",
			"tests/test_tg_helpers_cleanup.py",
			"tests/test_tg_tracking_write_status.py",
		),
	),
	# "Workflow log analysis contract tests" went to group 2 here; #10587
	# moved it on to tests-system-python leg 30 (module list in
	# WORKFLOW_LOG_ANALYSIS_10587_MODULES).
	"Review conflict-resolve sandbox-only tests": (
		3,
		("tests/test_review_conflict_resolve_sandbox_only.py",),
	),
	"Review conflict-resolve retry-prelude rendering contract test": (
		3,
		("tests/test_review_conflict_resolve_retry_prelude_render.py",),
	),
	"Review-blocked judge security-pass helper tests": (
		3,
		(
			"tests/test_review_rb_judge_security_pass.py",
			"tests/test_review_rb_judge_head_binding.py",
			"tests/test_review_enable_auto_merge_cdpath.py",
			"tests/test_review_rb_judge_draft_skip.py",
			"tests/test_rb_judge_incomplete_comment_context.py",
		),
	),
}


class MovedHeal10200StepsContractTest(unittest.TestCase):
	"""The steps moved out of the heal job run once, in orchestrate-poll (2) and (3) (#10200; one left the matrix in #10587)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_poll_job(self) -> None:
		# Name kept for history; #10662 moved group 3's steps on to
		# tests-system-python, and #11181 the group 2 step.
		for name in MOVED_HEAL_10200_STEPS:
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [poll_group_two_11181_owner(name)])

	def test_each_step_is_guarded_to_its_group(self) -> None:
		for name, (group, _modules) in MOVED_HEAL_10200_STEPS.items():
			with self.subTest(step=name):
				if poll_group_three_10662_guard(name) is not None:
					# #10662 moved it on to one tests-system-python leg.
					self.assertNotIn(name, GROUP_PINNED_STEPS)
					for _owner, step in self.owning_steps(name):
						self.assertEqual(step.get("if"), poll_group_three_10662_guard(name))
					continue
				if poll_group_two_11181_guard(name) is not None:
					# #11181 moved it on to one tests-system-python leg.
					self.assertNotIn(name, GROUP_PINNED_STEPS)
					for _owner, step in self.owning_steps(name):
						self.assertEqual(step.get("if"), poll_group_two_11181_guard(name))
					continue
				self.assertEqual(GROUP_PINNED_STEPS.get(name), group)
				self.assertLess(group, poll_group_count())
				for _owner, step in self.owning_steps(name):
					self.assertEqual(step.get("if"), f"strategy.job-index == {group}")

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_group, modules) in MOVED_HEAL_10200_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[HEAL_10200_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_HEAL_10200_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_moved_steps_run_after_setup_in_their_original_order(self) -> None:
		# Since #10662 the three review steps run in tests-system-python; the
		# order is checked within each step's current owner job.
		positions: dict[str, list[int]] = {}
		for name in MOVED_HEAL_10200_STEPS:
			owner = poll_group_two_11181_owner(name)
			names = [step.get("name") for step in self.jobs()[owner]["steps"]]
			with self.subTest(step=name, job=owner):
				self.assertIn(HEAL_10200_SETUP_STEP, names)
				self.assertIn(name, names)
				self.assertLess(names.index(HEAL_10200_SETUP_STEP), names.index(name))
				positions.setdefault(owner, []).append(names.index(name))
		for owner, owner_positions in positions.items():
			with self.subTest(job=owner):
				self.assertEqual(owner_positions, sorted(owner_positions))

	def test_source_and_target_timeouts_are_unchanged(self) -> None:
		jobs = self.jobs()
		self.assertEqual(hosted_timeout_minutes(jobs[HEAL_10200_SOURCE_JOB_ID].get("timeout-minutes")), HEAL_10200_TIMEOUT_MINUTES)
		self.assertEqual(hosted_timeout_minutes(jobs[POLL_JOB_ID].get("timeout-minutes")), POLL_JOB_TIMEOUT_MINUTES)


# Issue #9045: tests-heal-plan-and-validation took 17m00s of its 20 minutes
# (run 42445170048). The heal step cannot move whole (#7387), so the 14 modules
# it used to run in two serial pytest commands after its shards now join the
# same 4 local shards. Same job, step name, timeout and module set.
HEAL_9045_JOB_ID = "tests-heal-plan-and-validation"
HEAL_9045_STEP_NAME = "Workflow failure heal contract and driver tests"
HEAL_9045_SHARDS = 4
# #10400 raised the source job to 30 minutes.
HEAL_9045_TIMEOUT_MINUTES = HEAL_JOB_TIMEOUT_MINUTES_10400
HEAL_9045_MAIN_MODULE = "tests/test_workflow_failure_heal.py"
HEAL_9045_MODULES = (
	HEAL_9045_MAIN_MODULE,
	"tests/test_workflow_failure_heal_non_retryable_backfill.py",
	"tests/test_workflow_failure_heal_pr_reconcile.py",
	"tests/test_heal_isolated_editor.py",
	"tests/test_heal_reproduce.py",
	"tests/test_workflow_failure_heal_scope_tests.py",
	"tests/test_workflow_failure_heal_recovery_scan.py",
	"tests/test_workflow_failure_heal_synced_security.py",
	"tests/test_workflow_failure_heal_queue.py",
	"tests/test_workflow_failure_heal_evidence_bundle.py",
	"tests/test_workflow_failure_heal_verify.py",
	"tests/test_heal_port_to_default.py",
	"tests/test_provider_outage.py",
	"tests/test_review_autofix_provider_outage_contract.py",
	"tests/test_claude_capacity_wait_call_sites.py",
)
HEAL_9045_AWK_RE = re.compile(
	r"""awk -v n="\$\{shard\}" -v total="\$\{heal_shards\}" '(?P<expr>[^']+)'"""
)


def heal_9045_job() -> dict:
	return yaml.safe_load(expanded_ci_text())["jobs"][HEAL_9045_JOB_ID]


def heal_9045_step() -> dict:
	matches = [step for step in heal_9045_job()["steps"] if step.get("name") == HEAL_9045_STEP_NAME]
	if len(matches) != 1:
		raise AssertionError(f"expected one {HEAL_9045_STEP_NAME!r} step, found {len(matches)}")
	return matches[0]


def heal_9045_other_modules(step_run: str) -> tuple[str, ...]:
	"""Parse the `heal_other_modules=( ... )` array, skipping comment lines."""
	start = step_run.index("heal_other_modules=(\n") + len("heal_other_modules=(\n")
	end = step_run.index("\n)\n", start)
	entries: list[str] = []
	for line in step_run[start:end].splitlines():
		line = line.strip()
		if line and not line.startswith("#"):
			entries.append(line)
	return tuple(entries)


def run_heal_9045_judge(step_run: str, files: dict[int, dict[str, str]]) -> subprocess.CompletedProcess:
	"""Run the heal step's judgment part against fake shard files.

	`files` maps a shard index to the files it left (`txt`, `log`, `rc`).
	The cut starts at the judge block and ends at the final exit, so the
	shipped shell is exercised, pointed at a temp dir.
	"""
	start = step_run.index("heal_failed_shards=()")
	end = step_run.index("\nfi\n", step_run.index("workflow failure heal modules shards failed")) + len("\nfi\n")
	with tempfile.TemporaryDirectory(prefix="test_heal_9045_judge_") as tmp:
		for shard, shard_files in files.items():
			for suffix, content in shard_files.items():
				Path(tmp, f"heal_shard_{shard}.{suffix}").write_text(content, encoding="utf-8")
		script = step_run[start:end].replace("/tmp/heal_", f"{tmp}/heal_")
		return subprocess.run(
			["bash", "-c", f"set -euo pipefail\nheal_shards={HEAL_9045_SHARDS}\n{script}"],
			capture_output=True,
			text=True,
			check=False,
		)


def run_heal_9045_filter(
	step_run: str, modules: list[str], collect_log: str
) -> tuple[subprocess.CompletedProcess, list[str]]:
	"""Run the heal step's ID filter and per-module guard against a fake collect log.

	Returns the process result and the filtered test IDs it wrote.
	"""
	start = step_run.index(": > /tmp/heal_tests.txt")
	end = step_run.index("\n", step_run.index('echo "heal modules: ')) + 1
	with tempfile.TemporaryDirectory(prefix="test_heal_9045_filter_") as tmp:
		Path(tmp, "heal_collect.log").write_text(collect_log, encoding="utf-8")
		script = step_run[start:end].replace("/tmp/heal_", f"{tmp}/heal_")
		array = " ".join(f"'{module}'" for module in modules)
		result = subprocess.run(
			["bash", "-c", f"set -euo pipefail\nheal_shards={HEAL_9045_SHARDS}\nheal_all_modules=({array})\n{script}"],
			capture_output=True,
			text=True,
			check=False,
		)
		tests_file = Path(tmp, "heal_tests.txt")
		tests = tests_file.read_text(encoding="utf-8").splitlines() if tests_file.exists() else []
		return result, tests


class HealStepShardingContractTest(unittest.TestCase):
	"""The heal step runs all 15 of its modules in its local shards (#9045).

	`tests-heal-plan-and-validation` took 17m00s of its 20 minutes (run
	42445170048). The step's two serial pytest commands after its shards
	are gone; their 14 modules join the main heal module in the same 4
	shards, split by test function. Every listed module must collect at
	least one test, every test must run exactly once, and a shard that
	fails or records no exit code must fail the step.

	Since #11763 the body selects part 1 of 3 of the function list right
	after the `heal modules:` echo; HealThreeWaySplit11763ContractTest
	pins that split and the two moved parts.
	"""

	def setUp(self) -> None:
		self.step = heal_9045_step()
		self.run = self.step["run"]

	def green(self) -> dict[int, dict[str, str]]:
		return {n: {"txt": f"t{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(HEAL_9045_SHARDS)}

	def modules(self) -> tuple[str, ...]:
		main = re.search(r'^heal_module="(?P<module>[^"]+)"$', self.run, re.MULTILINE)
		self.assertIsNotNone(main)
		return (main.group("module"),) + heal_9045_other_modules(self.run)

	def test_step_is_owned_only_by_the_heal_job_and_unguarded(self) -> None:
		jobs = yaml.safe_load(expanded_ci_text())["jobs"]
		owners = [
			job_id
			for job_id, job in jobs.items()
			for step in job.get("steps", [])
			if step.get("name") == HEAL_9045_STEP_NAME
		]
		self.assertEqual(owners, [HEAL_9045_JOB_ID])
		self.assertNotIn("if", self.step)
		self.assertNotIn("continue-on-error", self.step)
		self.assertIn(f"heal_shards={HEAL_9045_SHARDS}\n", self.run)
		self.assertIn('heal_all_modules=("${heal_module}" "${heal_other_modules[@]}")', self.run)

	def test_job_timeout_is_unchanged(self) -> None:
		self.assertEqual(hosted_timeout_minutes(heal_9045_job().get("timeout-minutes")), HEAL_9045_TIMEOUT_MINUTES)

	def test_module_arrays_are_the_pinned_set_and_the_only_paths_named(self) -> None:
		modules = self.modules()
		self.assertEqual(modules, HEAL_9045_MODULES)
		self.assertEqual(len(set(modules)), len(modules))
		# No module path outside the pinned set may appear anywhere in the body.
		self.assertEqual(set(re.findall(r"tests/[A-Za-z0-9_]+\.py", self.run)), set(HEAL_9045_MODULES))
		# Each moved module is named once, in the array, so no serial
		# command still runs it a second time.
		for module in HEAL_9045_MODULES[1:]:
			with self.subTest(module=module):
				self.assertEqual(len(re.findall(re.escape(module) + r"(?![A-Za-z0-9_])", self.run)), 1)
		for module in modules:
			with self.subTest(module=module):
				self.assertTrue((REPO_ROOT / module).is_file(), module)

	def test_no_serial_pytest_run_remains_outside_the_shards(self) -> None:
		invocations = re.findall(r"python3 -m pytest[^\n]*", self.run)
		self.assertEqual(
			invocations,
			[
				'python3 -m pytest --collect-only -q -p no:cacheprovider "${heal_all_modules[@]}" \\',
				"python3 -m pytest -q -p no:cacheprovider \\",
			],
		)
		shard_cmd = self.run.index("python3 -m pytest -q -p no:cacheprovider \\")
		self.assertLess(self.run.rindex("(\n", 0, shard_cmd), shard_cmd)
		self.assertLess(shard_cmd, self.run.index(") &\n", shard_cmd))
		self.assertIn('"${shard_tests[@]}"', self.run)

	def test_collection_error_strings_are_present(self) -> None:
		self.assertIn('--collect-only -q -p no:cacheprovider "${heal_all_modules[@]}"', self.run)
		self.assertIn("Test collection failed for the workflow failure heal modules.", self.run)
		self.assertIn("No tests collected from ${heal_listed_module}.", self.run)
		self.assertIn("No tests collected from the workflow failure heal modules.", self.run)
		self.assertIn("/tmp/heal_tests.txt", self.run[: self.run.index("--collect-only")])
		# The in-group shard log replay is prefixed so its text cannot act as a workflow command.
		self.assertIn("""{ cat "/tmp/heal_shard_${shard}.log" 2>/dev/null || true; } | sed 's/^/| /'""", self.run)

	def test_partition_expression_is_a_true_partition(self) -> None:
		match = HEAL_9045_AWK_RE.search(self.run)
		self.assertIsNotNone(match)
		expression = match.group("expr").strip()
		self.assertEqual(expression, "NR % total == n")
		for count in (1, 2, 3, 4, 5, 97, 600):
			names = [f"tests/test_x.py::test_{i:03d}" for i in range(count)]
			with self.subTest(count=count):
				collected: list[str] = []
				for n in range(HEAL_9045_SHARDS):
					collected.extend(ShardPartitionTest.shard(self, names, HEAL_9045_SHARDS, n, expression))
				self.assertCountEqual(collected, names)

	def test_partition_covers_the_real_test_functions(self) -> None:
		import ast

		names: list[str] = []
		for module in self.modules():
			tree = ast.parse((REPO_ROOT / module).read_text(encoding="utf-8"))
			module_names = [
				f"{module}::{node.name}"
				for node in ast.walk(tree)
				if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
			]
			with self.subTest(module=module):
				self.assertGreater(len(module_names), 0)
			names.extend(module_names)
		expression = HEAL_9045_AWK_RE.search(self.run).group("expr").strip()
		collected: list[str] = []
		for n in range(HEAL_9045_SHARDS):
			collected.extend(ShardPartitionTest.shard(self, names, HEAL_9045_SHARDS, n, expression))
		self.assertCountEqual(collected, names)

	def test_every_process_is_reaped_before_any_is_judged(self) -> None:
		self.assertLess(self.run.index('wait "${shard_pid}"'), self.run.index("heal_failed_shards=()"))
		self.assertLess(self.run.index('wait "${shard_pid}"'), self.run.index('.rc" 2>/dev/null'))

	def test_filter_keeps_listed_modules_and_groups_parametrized_cases(self) -> None:
		modules = ["tests/test_a.py", "tests/test_b.py"]
		collect_log = (
			"tests/test_a.py::test_one\n"
			"tests/test_a.py::test_two[x]\n"
			"tests/test_a.py::test_two[y]\n"
			"tests/test_b.py::TestK::test_three\n"
			"tests/other_test_a.py::test_stray\n"
			"xtests/test_a.py::test_prefixed\n"
			"\n"
			"4 tests collected in 0.1s\n"
		)
		result, tests = run_heal_9045_filter(self.run, modules, collect_log)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(
			tests,
			[
				"tests/test_a.py::test_one",
				"tests/test_a.py::test_two",
				"tests/test_b.py::TestK::test_three",
			],
		)
		self.assertIn("heal modules: 3 test functions from 2 modules across 4 shards", result.stdout)

	def test_filter_does_not_confuse_the_main_module_with_its_siblings(self) -> None:
		modules = [HEAL_9045_MAIN_MODULE, "tests/test_workflow_failure_heal_queue.py"]
		collect_log = (
			"tests/test_workflow_failure_heal_queue.py::test_q\n"
			"tests/test_workflow_failure_heal.py::test_main\n"
			"tests/test_workflow_failure_heal_verify.py::test_unlisted\n"
		)
		result, tests = run_heal_9045_filter(self.run, modules, collect_log)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(
			tests,
			[
				"tests/test_workflow_failure_heal.py::test_main",
				"tests/test_workflow_failure_heal_queue.py::test_q",
			],
		)
		# Only sibling IDs present must still count as "nothing collected"
		# for the main module.
		result, _tests = run_heal_9045_filter(
			self.run, modules, "tests/test_workflow_failure_heal_queue.py::test_q\n"
		)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn(f"::error::No tests collected from {HEAL_9045_MAIN_MODULE}.\n", result.stdout)

	def test_module_without_collected_tests_fails(self) -> None:
		modules = ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]
		collect_log = "tests/test_b.py::test_one\n1 test collected in 0.1s\n"
		result, _tests = run_heal_9045_filter(self.run, modules, collect_log)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::No tests collected from tests/test_a.py.\n", result.stdout)
		self.assertIn("::error::No tests collected from tests/test_c.py.\n", result.stdout)
		self.assertNotIn("tests/test_b.py.", result.stdout)
		self.assertNotIn("test functions from", result.stdout)

	def test_all_green_passes(self) -> None:
		result = run_heal_9045_judge(self.run, self.green())
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertNotIn("failed", result.stdout)

	def test_failing_shard_fails_the_step_and_prints_its_tail(self) -> None:
		files = self.green()
		files[1] = {"txt": "t1\n", "log": "FAILED tests/test_a.py::test_x\n", "rc": "1\n"}
		result = run_heal_9045_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::workflow failure heal modules shards failed: 1\n", result.stdout)
		tail = result.stdout[result.stdout.index("shard 1 failed; last 40 log lines"):]
		self.assertIn("| FAILED tests/test_a.py::test_x", tail)

	def test_missing_rc_counts_as_failure(self) -> None:
		files = self.green()
		files[2] = {"txt": "t2\n", "log": "partial\n"}
		result = run_heal_9045_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::workflow failure heal modules shards failed: 2\n", result.stdout)

	def test_non_numeric_rc_counts_as_failure(self) -> None:
		files = self.green()
		files[0] = {"txt": "t0\n", "log": "ok\n", "rc": "zero\n"}
		result = run_heal_9045_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::workflow failure heal modules shards failed: 0\n", result.stdout)

	def test_empty_shard_is_skipped(self) -> None:
		files = self.green()
		del files[3]
		result = run_heal_9045_judge(self.run, files)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertNotIn("shard 3", result.stdout)



# Budget-watch issue #11763: tests-heal-plan-and-validation took 23m39s of its
# 30 minutes (run 51187438743), 23m12s of it in the heal step. No job had that
# much headroom, so the step's de-duplicated test functions are split three
# ways: part p keeps NR % 3 == p % 3. The kept step runs part 1; part 2 runs
# on tests-system-python leg 14 (#12287) and part 3 in
# tests-heal-plan-and-validation (#12288), so HEAL_11763_MOVED_PARTS is empty.
HEAL_11763_PARTS = 3
HEAL_11763_KEPT_PART = 1
HEAL_11763_PART_NUMBERS = {
	"Workflow failure heal contract and driver tests (moved part 2)": 2,
	"Workflow failure heal contract and driver tests (moved part 3)": 3,
}
# Budget-watch issue #12288: part 3 runs in the heal job, after the kept step.
HEAL_12288_PART3_STEP = "Workflow failure heal contract and driver tests (moved part 3)"
HEAL_12288_SOURCE_GROUP = 0
# The negation of the kept step's CI_HEAL_RUN_ALL_PARTS expression.
HEAL_12288_PART3_GUARD = (
	"!(needs.tests-main-delta.result == 'success' && needs.tests-main-delta.outputs.full_required == 'false'"
	" && !contains(needs.tests-main-delta.outputs.delta_owner_jobs, ',orchestrate-poll,'))"
)
HEAL_11763_PART_LINE_RE = re.compile(r"^heal_part=(?P<part>[^\n]*)$", re.MULTILINE)
# The three steps share one body through a YAML anchor (ci.yml size ceiling,
# #11186); each step's env: CI_HEAL_PART picks its part.
HEAL_11763_PART_FROM_ENV = '"${CI_HEAL_PART:-}"'
HEAL_11763_PART_COUNT_ECHO = 'echo "heal part ${heal_part_label} of ${heal_parts}: ${heal_part_count} test functions"'


def heal_11763_moved_step(step_name: str) -> dict:
	matches = [step for step in load_poll_job()["steps"] if step.get("name") == step_name]
	if len(matches) != 1:
		raise AssertionError(f"expected one {step_name!r} step in {POLL_JOB_ID}, found {len(matches)}")
	return matches[0]


# Budget-watch issue #12287: part 2 runs at the end of tests-system-python,
# on leg 14 (the most headroom in run 52128088343).
HEAL_12287_PART2_STEP = "Workflow failure heal contract and driver tests (moved part 2)"
HEAL_12287_SOURCE_GROUP = 2
HEAL_12287_TARGET_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
HEAL_12287_TARGET_LEG = 14


def heal_12287_part2_step() -> dict:
	steps = yaml.safe_load(expanded_ci_text())["jobs"][HEAL_12287_TARGET_JOB_ID]["steps"]
	matches = [step for step in steps if step.get("name") == HEAL_12287_PART2_STEP]
	if len(matches) != 1:
		raise AssertionError(f"expected one {HEAL_12287_PART2_STEP!r} step in {HEAL_12287_TARGET_JOB_ID}, found {len(matches)}")
	return matches[0]


def heal_12288_part3_step() -> dict:
	matches = [step for step in heal_9045_job()["steps"] if step.get("name") == HEAL_12288_PART3_STEP]
	if len(matches) != 1:
		raise AssertionError(f"expected one {HEAL_12288_PART3_STEP!r} step in {HEAL_9045_JOB_ID}, found {len(matches)}")
	return matches[0]


def run_heal_11763_part_select(
	step_run: str, part: str, tests: list[str], run_all_parts: str | None = None
) -> tuple[subprocess.CompletedProcess, list[str]]:
	"""Run the shipped part-selection block against a synthetic function list.

	The cut runs from `heal_parts=` up to the part-count echo; the
	`heal_part=` line is replaced with `part`. Returns the process result
	and the function list left in heal_tests.txt.
	"""
	start = step_run.index(f"heal_parts={HEAL_11763_PARTS}\n")
	end = step_run.index(HEAL_11763_PART_COUNT_ECHO, start) + len(HEAL_11763_PART_COUNT_ECHO) + 1
	block = HEAL_11763_PART_LINE_RE.sub(f"heal_part={part}", step_run[start:end], count=1)
	with tempfile.TemporaryDirectory(prefix="test_heal_11763_part_") as tmp:
		tests_file = Path(tmp, "heal_tests.txt")
		tests_file.write_text("".join(f"{name}\n" for name in tests), encoding="utf-8")
		script = block.replace("/tmp/heal_", f"{tmp}/heal_")
		env = {key: value for key, value in os.environ.items() if key != "CI_HEAL_RUN_ALL_PARTS"}
		if run_all_parts is not None:
			env["CI_HEAL_RUN_ALL_PARTS"] = run_all_parts
		result = subprocess.run(
			["bash", "-c", f"set -euo pipefail\n{script}"],
			capture_output=True,
			text=True,
			check=False,
			env=env,
		)
		left = tests_file.read_text(encoding="utf-8").splitlines() if tests_file.exists() else []
		return result, left


class HealThreeWaySplit11763ContractTest(unittest.TestCase):
	"""The heal step's functions are split three ways across three jobs (#11763).

	The kept step keeps its name, job and timeout and runs part 1; the two
	"(moved part N)" steps run part 2 on tests-system-python leg 14
	(orchestrate-poll group 2 until #12287) and part 3 (group 0 until #12288)
	in the heal job after the kept step. All three
	steps run one body (a YAML anchor) and differ only in their env:
	CI_HEAL_PART, so the module set, collection, empty-module
	checks, 4 local shards and failure handling stay the same, and the three
	selectors cover every collected function exactly once.
	"""

	def setUp(self) -> None:
		self.kept = heal_9045_step()
		self.moved = {name: heal_11763_moved_step(name) for name in HEAL_11763_MOVED_PARTS}
		self.moved[HEAL_12287_PART2_STEP] = heal_12287_part2_step()
		self.moved[HEAL_12288_PART3_STEP] = heal_12288_part3_step()

	def bodies(self) -> dict[str, str]:
		bodies = {HEAL_9045_STEP_NAME: self.kept["run"]}
		bodies.update({name: step["run"] for name, step in self.moved.items()})
		return bodies

	def test_parts_are_numbered_and_pinned_to_their_jobs_and_groups(self) -> None:
		self.assertEqual(
			set(HEAL_11763_PART_NUMBERS), set(HEAL_11763_MOVED_PARTS) | {HEAL_12287_PART2_STEP, HEAL_12288_PART3_STEP}
		)
		self.assertEqual(HEAL_11763_PART_LINE_RE.findall(self.kept["run"]), [HEAL_11763_PART_FROM_ENV])
		self.assertEqual(str(self.kept["env"]["CI_HEAL_PART"]), str(HEAL_11763_KEPT_PART))
		self.assertIn(f"heal_parts={HEAL_11763_PARTS}\n", self.kept["run"])
		jobs = yaml.safe_load(expanded_ci_text())["jobs"]
		seen_parts = {HEAL_11763_KEPT_PART}
		for name, group in HEAL_11763_MOVED_PARTS.items():
			with self.subTest(step=name):
				owners = [
					job_id
					for job_id, job in jobs.items()
					for step in job.get("steps", [])
					if step.get("name") == name
				]
				self.assertEqual(owners, [POLL_JOB_ID])
				step = self.moved[name]
				self.assertEqual(step.get("if"), f"strategy.job-index == {group}")
				self.assertLess(group, poll_group_count())
				self.assertNotIn("continue-on-error", step)
				self.assertEqual(GROUP_PINNED_STEPS.get(name), group)
				self.assertEqual(HEAL_11763_PART_LINE_RE.findall(step["run"]), [HEAL_11763_PART_FROM_ENV])
				part = str(step["env"]["CI_HEAL_PART"])
				self.assertEqual(part, str(HEAL_11763_PART_NUMBERS[name]))
				seen_parts.add(int(part))
		part2 = self.moved[HEAL_12287_PART2_STEP]
		self.assertEqual(str(part2["env"]["CI_HEAL_PART"]), str(HEAL_11763_PART_NUMBERS[HEAL_12287_PART2_STEP]))
		self.assertEqual(part2.get("if"), f"strategy.job-index == {HEAL_12287_TARGET_LEG}")
		self.assertNotIn("continue-on-error", part2)
		self.assertNotIn(HEAL_12287_PART2_STEP, GROUP_PINNED_STEPS)
		seen_parts.add(int(part2["env"]["CI_HEAL_PART"]))
		part3 = self.moved[HEAL_12288_PART3_STEP]
		self.assertEqual(str(part3["env"]["CI_HEAL_PART"]), str(HEAL_11763_PART_NUMBERS[HEAL_12288_PART3_STEP]))
		seen_parts.add(int(part3["env"]["CI_HEAL_PART"]))
		self.assertEqual(seen_parts, set(range(1, HEAL_11763_PARTS + 1)))
		# At most one heal part is pinned per poll group, so no leg carries two
		# thirds (no part is pinned to a poll group since #12287; this guards
		# future moves).
		self.assertEqual(len(set(HEAL_11763_MOVED_PARTS.values())), len(HEAL_11763_MOVED_PARTS))

	def test_bodies_are_identical_except_the_part_line(self) -> None:
		normalized = {
			name: HEAL_11763_PART_LINE_RE.sub("heal_part=<part>", body, count=1) for name, body in self.bodies().items()
		}
		kept = normalized[HEAL_9045_STEP_NAME]
		for name, body in normalized.items():
			with self.subTest(step=name):
				self.assertEqual(body, kept)
				self.assertIn(f"heal_shards={HEAL_9045_SHARDS}\n", body)
				self.assertEqual(set(re.findall(r"tests/[A-Za-z0-9_]+\.py", body)), set(HEAL_9045_MODULES))

	def test_part_selection_runs_after_the_full_collection_and_before_the_shards(self) -> None:
		for name, body in self.bodies().items():
			with self.subTest(step=name):
				part_line = body.index(f"heal_parts={HEAL_11763_PARTS}\n")
				self.assertLess(body.index('echo "heal modules: '), part_line)
				self.assertLess(body.index("No tests collected from ${heal_listed_module}."), part_line)
				self.assertLess(part_line, body.index("heal_shard_pids=()"))
				self.assertIn("'NR % total == n % total'", body)
				self.assertIn("/tmp/heal_part_tests.txt", body[: body.index("--collect-only")])

	def test_job_timeouts_and_matrix_are_unchanged(self) -> None:
		jobs = yaml.safe_load(expanded_ci_text())["jobs"]
		self.assertEqual(hosted_timeout_minutes(jobs[HEAL_9045_JOB_ID].get("timeout-minutes")), HEAL_9045_TIMEOUT_MINUTES)
		self.assertEqual(hosted_timeout_minutes(jobs[POLL_JOB_ID].get("timeout-minutes")), POLL_JOB_TIMEOUT_MINUTES)
		self.assertEqual(jobs[POLL_JOB_ID]["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])
		self.assertNotIn("strategy", jobs[HEAL_9045_JOB_ID])

	def test_selectors_cover_every_function_exactly_once(self) -> None:
		for count in (1, 2, 3, 7, 602):
			names = [f"tests/test_x.py::test_{i:03d}" for i in range(count)]
			with self.subTest(count=count):
				collected: list[str] = []
				for part in range(1, HEAL_11763_PARTS + 1):
					result, left = run_heal_11763_part_select(self.kept["run"], str(part), names)
					if left:
						self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
						self.assertIn(f"heal part {part} of {HEAL_11763_PARTS}: {len(left)} test functions", result.stdout)
					else:
						self.assertLess(count, HEAL_11763_PARTS)
						self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
						self.assertIn(f"::error::No tests selected for workflow failure heal part {part}.", result.stdout)
					self.assertEqual(left, [name for i, name in enumerate(names, start=1) if i % HEAL_11763_PARTS == part % HEAL_11763_PARTS])
					collected.extend(left)
				self.assertCountEqual(collected, names)
				self.assertEqual(len(set(collected)), len(collected))

	def test_run_all_parts_keeps_every_function(self) -> None:
		names = [f"tests/test_x.py::test_{i:03d}" for i in range(7)]
		result, left = run_heal_11763_part_select(self.kept["run"], "1", names, run_all_parts="true")
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(left, names)
		# The count line names "all", not part 1, when every part ran.
		self.assertIn(f"heal part all of {HEAL_11763_PARTS}: {len(names)} test functions", result.stdout)
		for value in ("false", "", "TRUE", "1"):
			with self.subTest(value=value):
				_result, left = run_heal_11763_part_select(self.kept["run"], "1", names, run_all_parts=value)
				self.assertEqual(left, [names[0], names[3], names[6]])

	def test_invalid_part_fails(self) -> None:
		names = [f"tests/test_x.py::test_{i:03d}" for i in range(7)]
		for part in ("0", "4", "x", "1x", ""):
			with self.subTest(part=part):
				result, _left = run_heal_11763_part_select(self.kept["run"], part, names)
				self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
				self.assertIn("::error::Invalid workflow failure heal part", result.stdout)

	def test_only_the_kept_step_can_run_every_part(self) -> None:
		expression = str(self.kept.get("env", {}).get("CI_HEAL_RUN_ALL_PARTS", ""))
		self.assertIn("needs.tests-main-delta.result == 'success'", expression)
		self.assertIn("needs.tests-main-delta.outputs.full_required == 'false'", expression)
		# When orchestrate-poll is also a delta owner tests-system-python runs
		# (#11659) and its leg 14 runs part 2 (group 2 until #12287), and the
		# "(moved part 3)" step runs part 3, so the kept step must not repeat
		# them.
		self.assertIn("!contains(needs.tests-main-delta.outputs.delta_owner_jobs, ',orchestrate-poll,')", expression)
		self.assertIn('"${CI_HEAL_RUN_ALL_PARTS:-false}" = "true"', self.kept["run"])
		for name, step in self.moved.items():
			with self.subTest(step=name):
				self.assertNotIn("CI_HEAL_RUN_ALL_PARTS", step.get("env", {}) or {})

	def test_moved_parts_filter_and_judge_like_the_kept_step(self) -> None:
		modules = ["tests/test_a.py", "tests/test_b.py"]
		collect_log = "tests/test_a.py::test_one\ntests/test_a.py::test_two[x]\ntests/test_b.py::test_three\n"
		green = {n: {"txt": f"t{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(HEAL_9045_SHARDS)}
		failing = dict(green)
		failing[1] = {"txt": "t1\n", "log": "FAILED x\n", "rc": "1\n"}
		missing_rc = dict(green)
		missing_rc[2] = {"txt": "t2\n", "log": "partial\n"}
		kept_filter = run_heal_9045_filter(self.kept["run"], modules, collect_log)
		for name, step in self.moved.items():
			with self.subTest(step=name):
				moved_filter = run_heal_9045_filter(step["run"], modules, collect_log)
				self.assertEqual(moved_filter[0].returncode, kept_filter[0].returncode)
				self.assertEqual(moved_filter[1], kept_filter[1])
				self.assertEqual(run_heal_9045_judge(step["run"], green).returncode, 0)
				self.assertEqual(run_heal_9045_judge(step["run"], failing).returncode, 1)
				self.assertEqual(run_heal_9045_judge(step["run"], missing_rc).returncode, 1)


PROMOTE_CYCLE_STEP_NAME = "Promote cycle and blocked-verdict unit tests"
# Moved from tests-release-and-log-analysis in budget-watch issue #8278.
PROMOTE_CYCLE_JOB_ID = "tests-promote-stall-and-review"
PROMOTE_CYCLE_AWK_RE = re.compile(
	r"""awk -v n="\$\{pc_shard\}" -v total="\$\{pc_shards\}" '(?P<expr>[^']+)'"""
)


def promote_cycle_step() -> dict:
	job = yaml.safe_load(expanded_ci_text())["jobs"][PROMOTE_CYCLE_JOB_ID]
	for step in job["steps"]:
		if step.get("name") == PROMOTE_CYCLE_STEP_NAME:
			return step
	raise AssertionError(f"{PROMOTE_CYCLE_STEP_NAME!r} step not found in {PROMOTE_CYCLE_JOB_ID}")


def run_promote_cycle_judge(step_run: str, files: dict[int, dict[str, str]]) -> subprocess.CompletedProcess:
	"""Run the promote-cycle step's judgment part against fake shard files.

	`files` maps a shard index to the files it left (`txt`, `log`, `rc`).
	The cut starts after the reap loop and ends at the final exit, so the
	shipped shell is exercised, pointed at a temp dir.
	"""
	start = step_run.index("pc_failed=()")
	end = step_run.index("\nfi\n", step_run.index("promote-cycle step shards failed")) + len("\nfi\n")
	with tempfile.TemporaryDirectory(prefix="test_pc_judge_") as tmp:
		for shard, shard_files in files.items():
			for suffix, content in shard_files.items():
				Path(tmp, f"promote_cycle_shard_{shard}.{suffix}").write_text(content, encoding="utf-8")
		script = step_run[start:end].replace("/tmp/promote_cycle_", f"{tmp}/promote_cycle_")
		return subprocess.run(
			["bash", "-c", f"set -euo pipefail\npc_shards=4\n{script}"],
			capture_output=True,
			text=True,
			check=False,
		)


# Budget-watch issue #12288: orchestrate-poll (0) took 22m38s of its 30
# minutes (run 52137197288: slice 14m31s, heal part 3 7m55s). The slice cannot
# move unchanged, so heal part 3 moved unchanged into
# tests-heal-plan-and-validation (6m31s in that run, the most headroom), after
# the kept heal step. Its guard skips it when the kept step runs every part.
class HealPartThreeInHealJob12288ContractTest(unittest.TestCase):
	"""Heal part 3 runs in the heal job, and group 0 pins no step (#12288)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def test_part_three_runs_once_in_the_heal_job_after_the_kept_step(self) -> None:
		owners = [
			job_id
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == HEAL_12288_PART3_STEP
		]
		self.assertEqual(owners, [HEAL_9045_JOB_ID])
		self.assertNotIn(HEAL_12288_PART3_STEP, HEAL_11763_MOVED_PARTS)
		self.assertNotIn(HEAL_12288_PART3_STEP, GROUP_PINNED_STEPS)
		self.assertEqual(LAST_GROUP_PINNED_STEPS, ())
		names = [step.get("name") for step in heal_9045_job()["steps"]]
		self.assertEqual(names.index(HEAL_12288_PART3_STEP), names.index(HEAL_9045_STEP_NAME) + 1)

	def test_part_three_keeps_its_body_and_env(self) -> None:
		step = heal_12288_part3_step()
		self.assertEqual(step["run"], heal_9045_step()["run"])
		self.assertEqual({key: str(value) for key, value in step["env"].items()}, {"CI_HEAL_PART": "3"})
		self.assertNotIn("continue-on-error", step)

	def test_guard_is_the_negation_of_run_all_parts(self) -> None:
		step = heal_12288_part3_step()
		self.assertEqual(step.get("if"), HEAL_12288_PART3_GUARD)
		run_all = str(heal_9045_step()["env"]["CI_HEAL_RUN_ALL_PARTS"])
		condition = HEAL_12288_PART3_GUARD[len("!(") : -1]
		self.assertEqual(run_all, f"${{{{ ({condition}) && 'true' || 'false' }}}}")

	def test_group_zero_guards_no_step(self) -> None:
		source_guard = f"strategy.job-index == {HEAL_12288_SOURCE_GROUP}"
		guarded = [step.get("name") for step in load_poll_job()["steps"] if str(step.get("if", "")) == source_guard]
		self.assertEqual(guarded, [])
		self.assertEqual([name for name, group in GROUP_PINNED_STEPS.items() if group == HEAL_12288_SOURCE_GROUP], [])
		self.assertNotIn(HEAL_12288_PART3_STEP, [step.get("name") for step in load_poll_job()["steps"]])

	def test_budgets_and_matrix_are_unchanged(self) -> None:
		jobs = self.jobs()
		self.assertEqual(hosted_timeout_minutes(jobs[POLL_JOB_ID].get("timeout-minutes")), POLL_JOB_TIMEOUT_MINUTES)
		self.assertEqual(jobs[POLL_JOB_ID]["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])
		self.assertEqual(hosted_timeout_minutes(jobs[HEAL_9045_JOB_ID].get("timeout-minutes")), HEAL_9045_TIMEOUT_MINUTES)
		self.assertNotIn("strategy", jobs[HEAL_9045_JOB_ID])


# Budget-watch issue #12287 (2026-12-28): orchestrate-poll (2) took 24m55s of
# its 30 minutes (run 52128088343: slice 16m51s, heal part 2 7m52s). The slice
# cannot move unchanged. The heal job runs part 3 since #12288, so part 2 on
# top would bring back the #11763 load there; it moved unchanged to the end of
# tests-system-python, guarded to leg 14 (9m02s in that run, the most
# headroom).
class HealPartTwoOnSystemPythonLeg12287ContractTest(unittest.TestCase):
	"""Heal part 2 runs on tests-system-python leg 14, and group 2 pins no step (#12287)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def test_part_two_runs_once_as_the_last_step_of_leg_14(self) -> None:
		owners = [
			job_id
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == HEAL_12287_PART2_STEP
		]
		self.assertEqual(owners, [HEAL_12287_TARGET_JOB_ID])
		self.assertNotIn(HEAL_12287_PART2_STEP, HEAL_11763_MOVED_PARTS)
		self.assertNotIn(HEAL_12287_PART2_STEP, GROUP_PINNED_STEPS)
		self.assertEqual(heal_12287_part2_step().get("if"), f"strategy.job-index == {HEAL_12287_TARGET_LEG}")
		names = [step.get("name") for step in self.jobs()[HEAL_12287_TARGET_JOB_ID]["steps"]]
		self.assertEqual(names[-1], HEAL_12287_PART2_STEP)

	def test_part_two_keeps_its_name_body_and_env(self) -> None:
		step = heal_12287_part2_step()
		self.assertEqual(step["run"], heal_9045_step()["run"])
		self.assertEqual({key: str(value) for key, value in step["env"].items()}, {"CI_HEAL_PART": "2"})
		self.assertNotIn("continue-on-error", step)
		self.assertEqual(HEAL_11763_PART_NUMBERS[HEAL_12287_PART2_STEP], 2)

	def test_part_two_runs_whenever_the_kept_step_leaves_it_out(self) -> None:
		# The kept step runs every part unless orchestrate-poll is a held-delta
		# owner; tests-system-python runs in exactly that case (#11659), so
		# part 2 is never dropped.
		run_all = str(heal_9045_step()["env"]["CI_HEAL_RUN_ALL_PARTS"])
		self.assertIn("!contains(needs.tests-main-delta.outputs.delta_owner_jobs, ',orchestrate-poll,')", run_all)
		job_if = str(self.jobs()[HEAL_12287_TARGET_JOB_ID]["if"])
		self.assertIn(
			"(needs.tests-main-delta.result == 'success' && needs.tests-main-delta.outputs.full_required == 'false'"
			" && contains(needs.tests-main-delta.outputs.delta_owner_jobs, ',orchestrate-poll,'))",
			job_if,
		)
		self.assertIn("(needs.tests-main-delta.result == 'success' && needs.tests-main-delta.outputs.full_required == 'true')", job_if)

	def test_group_two_guards_no_step(self) -> None:
		source_guard = f"strategy.job-index == {HEAL_12287_SOURCE_GROUP}"
		guarded = [step.get("name") for step in load_poll_job()["steps"] if str(step.get("if", "")) == source_guard]
		self.assertEqual(guarded, [])
		self.assertEqual([name for name, group in GROUP_PINNED_STEPS.items() if group == HEAL_12287_SOURCE_GROUP], [])
		poll_names = [step.get("name") for step in load_poll_job()["steps"]]
		self.assertNotIn(HEAL_12287_PART2_STEP, poll_names)
		self.assertEqual([name for name in poll_names if str(name).startswith(HEAL_9045_STEP_NAME)], [])

	def test_budgets_and_matrices_are_unchanged(self) -> None:
		jobs = self.jobs()
		self.assertEqual(hosted_timeout_minutes(jobs[POLL_JOB_ID].get("timeout-minutes")), POLL_JOB_TIMEOUT_MINUTES)
		self.assertEqual(jobs[POLL_JOB_ID]["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])
		target = jobs[HEAL_12287_TARGET_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(target.get("timeout-minutes")), SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459)
		self.assertEqual(target["strategy"]["matrix"]["system-python-shard"], list(range(32)))
		self.assertLess(HEAL_12287_TARGET_LEG, len(target["strategy"]["matrix"]["system-python-shard"]))


class PromoteCycleStepContractTest(unittest.TestCase):
	"""The promote-cycle step runs its five modules in local shards (#7699).

	`tests-release-and-log-analysis` took 17m04s of its 20 minutes with this
	step running serially (run 39257527801). The step stayed in that job, by
	name and without a guard, and splits its test functions across 4
	processes. Every test must still run exactly once, and a shard that fails
	or records no exit code must fail the step. Budget-watch issue #8278 moved
	it, unchanged, to `tests-promote-stall-and-review`. Budget-watch issue
	#10894 split its modules: three stay here, the other six run on
	tests-system-python legs 25 and 15 (MovedPromote10894StepsContractTest).
	"""

	def setUp(self) -> None:
		self.step = promote_cycle_step()
		self.run = self.step["run"]
		self.modules = MOVED_POLL_GROUP_TWO_STEPS[PROMOTE_CYCLE_STEP_NAME][1]

	def green(self) -> dict[int, dict[str, str]]:
		return {n: {"txt": f"t{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(4)}

	def test_step_keeps_its_job_and_has_no_guard(self) -> None:
		jobs = yaml.safe_load(expanded_ci_text())["jobs"]
		owners = [
			job_id
			for job_id, job in jobs.items()
			for step in job.get("steps", [])
			if step.get("name") == PROMOTE_CYCLE_STEP_NAME
		]
		self.assertEqual(owners, [PROMOTE_CYCLE_JOB_ID])
		self.assertNotIn("if", self.step)

	def test_all_five_modules_are_named_literally(self) -> None:
		# #10894 split the step's modules; three stay here and the other six
		# are pinned by MovedPromote10894StepsContractTest. The method name is
		# kept (renames are breaking).
		self.assertEqual(len(self.modules), 3)
		for module in self.modules:
			with self.subTest(module=module):
				self.assertIn(module, self.run)

	def test_partition_and_collection_are_derived_in_step(self) -> None:
		match = PROMOTE_CYCLE_AWK_RE.search(self.run)
		self.assertIsNotNone(match)
		self.assertEqual(match.group("expr").strip(), "NR % total == n")
		self.assertIn('--collect-only -q -p no:cacheprovider "${pc_modules[@]}"', self.run)
		self.assertIn("pc_shards=4", self.run)
		self.assertIn("No tests collected from ${pc_module}.", self.run)

	def test_serial_invocation_is_gone(self) -> None:
		self.assertNotIn("python3 -m pytest -q \\\n", self.run)
		self.assertNotIn("tests/test_promote_main_cycle.py \\", self.run)

	def test_every_process_is_reaped_before_any_is_judged(self) -> None:
		self.assertLess(self.run.index('wait "${pc_pid}"'), self.run.index("pc_failed=()"))
		self.assertLess(self.run.index('wait "${pc_pid}"'), self.run.index('.rc" 2>/dev/null'))

	def test_partition_runs_every_test_once(self) -> None:
		expression = PROMOTE_CYCLE_AWK_RE.search(self.run).group("expr").strip()
		names = [f"tests/test_x.py::test_{i:03d}" for i in range(119)]
		for total in range(1, 7):
			with self.subTest(shards=total):
				collected: list[str] = []
				for n in range(total):
					collected.extend(ShardPartitionTest.shard(self, names, total, n, expression))
				self.assertCountEqual(collected, names)

	def test_all_green_passes(self) -> None:
		result = run_promote_cycle_judge(self.run, self.green())
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertNotIn("failed", result.stdout)

	def test_failing_shard_fails_the_step_with_prefixed_tail(self) -> None:
		files = self.green()
		files[2] = {"txt": "t2\n", "log": "::error::forged\nFAILED x\n", "rc": "1\n"}
		result = run_promote_cycle_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::promote-cycle step shards failed: 2\n", result.stdout)
		tail = result.stdout[result.stdout.index("shard 2 failed; last 40 log lines"):]
		self.assertIn("| ::error::forged", tail)
		self.assertNotIn("\n::error::forged", tail)

	def test_missing_rc_counts_as_failure(self) -> None:
		files = self.green()
		files[1] = {"txt": "t1\n", "log": "partial\n"}
		result = run_promote_cycle_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::promote-cycle step shards failed: 1\n", result.stdout)

	def test_non_numeric_rc_counts_as_failure(self) -> None:
		files = self.green()
		files[0] = {"txt": "t0\n", "log": "ok\n", "rc": "zero\n"}
		result = run_promote_cycle_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::promote-cycle step shards failed: 0\n", result.stdout)

	def test_empty_shard_is_skipped(self) -> None:
		files = self.green()
		del files[3]
		result = run_promote_cycle_judge(self.run, files)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertNotIn("shard 3", result.stdout)



SINGLE_FILE_STEP_ARRAY_RE = re.compile(r"^sf_modules=\((?P<mods>[^)]*)\)$", re.MULTILINE)
SINGLE_FILE_STEP_CLOCK_RE = re.compile(r"^sf_now_ms\(\) \{[^\n]*\}$", re.MULTILINE)
SINGLE_FILE_STEP_TRAP_RE = re.compile(r"""trap '[^']*kill "\$\{sf_heartbeat_pid\}"[^']*' EXIT""")
# A fake module for the whole-body run: it records its start, waits up to
# 10s until all three fakes have started, records how many it saw, then
# exits with the chosen code. Seeing 3 proves the modules overlapped,
# with no timing threshold.
SINGLE_FILE_FAKE_MODULE = """import pathlib
import sys
import time

markers = pathlib.Path({markers!r})
markers.joinpath("started_{n}").write_text("1")
deadline = time.monotonic() + 10
while time.monotonic() < deadline and len(list(markers.glob("started_*"))) < 3:
	time.sleep(0.05)
markers.joinpath("saw_{n}").write_text(str(len(list(markers.glob("started_*")))))
time.sleep(0.8)
print("::error::forged {n}" if {rc} else "ok {n}")
sys.exit({rc})
"""


def run_single_file_step_judge(step_run: str, files: dict[int, dict[str, str]]) -> subprocess.CompletedProcess:
	"""Run the single-file step's judgment part against fake module files.

	`files` maps a module index to the files it left (`log`, `rc`,
	`start_ms`, `end_ms`). The cut starts after the reap loop and ends at
	the final exit, so the shipped shell is exercised, pointed at a temp dir.
	"""
	start = step_run.index("sf_failed=()")
	end = step_run.index("\nfi\n", step_run.index("single-file module tests failed")) + len("\nfi\n")
	array_line = SINGLE_FILE_STEP_ARRAY_RE.search(step_run).group(0)
	clock_line = SINGLE_FILE_STEP_CLOCK_RE.search(step_run).group(0)
	with tempfile.TemporaryDirectory(prefix="test_sf_judge_") as tmp:
		for index, module_files in files.items():
			for suffix, content in module_files.items():
				Path(tmp, f"single_file_step_{index}.{suffix}").write_text(content, encoding="utf-8")
		script = step_run[start:end].replace("/tmp/single_file_step_", f"{tmp}/single_file_step_")
		return subprocess.run(
			["bash", "-c", f"set -euo pipefail\n{array_line}\n{clock_line}\n{script}"],
			capture_output=True,
			text=True,
			check=False,
		)


def run_single_file_step_body(step_run: str, fake_modules: list[str], tmp: str, prelude: str = "") -> subprocess.CompletedProcess:
	"""Run the whole single-file step body with fake modules.

	The module array points at `fake_modules`, temp files go to `tmp`, and
	the 30s heartbeat interval becomes 0.2s. Everything else is the shipped
	shell, run the way GitHub runs a bash step. `prelude` is shell placed
	before the body (for example a fake `date` function).
	"""
	array_line = SINGLE_FILE_STEP_ARRAY_RE.search(step_run).group(0)
	script = step_run.replace(array_line, "sf_modules=(" + " ".join(fake_modules) + ")")
	script = script.replace("/tmp/single_file_step_", f"{tmp}/single_file_step_")
	if "sleep 30 " not in script:
		raise AssertionError("heartbeat interval `sleep 30 ` not found in the single-file step body")
	script = prelude + script.replace("sleep 30 ", "sleep 0.2 ")
	return subprocess.run(
		["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
		capture_output=True,
		text=True,
		check=False,
		timeout=120,
	)


class SingleFileModulesConcurrencyContractTest(unittest.TestCase):
	"""The group-3 single-file step runs its three modules concurrently.

	Workflow-optimization recommendation Speed 1 / Reliability 1 / Cost 1
	(2026-09-28): the ledger module waits for its 120s default emit bound,
	so the modules now overlap. Each must still run once, every process is
	reaped before any is judged, a failing module or a missing or
	non-numeric rc fails the step, and CI_SUBTEST_START/END/HEARTBEAT lines
	time the modules. The heartbeat loop is killed by an EXIT trap.
	"""

	def setUp(self) -> None:
		# Since #10662 the step runs in tests-system-python.
		self.step = ci_workflow_step_10662(SINGLE_FILE_MODULES_STEP)
		self.run = self.step["run"]

	def green(self) -> dict[int, dict[str, str]]:
		return {
			n: {"log": f"ok {n}\n", "rc": "0\n", "start_ms": "1000\n", "end_ms": f"{3500 + n}\n"}
			for n in range(3)
		}

	def test_step_keeps_name_and_group_three_guard(self) -> None:
		# Name kept for history: since #10662 the step runs on one
		# tests-system-python leg instead of orchestrate-poll group 3.
		self.assertEqual(self.step["if"], poll_group_three_10662_guard(SINGLE_FILE_MODULES_STEP))
		self.assertIn(SINGLE_FILE_MODULES_STEP, MOVED_POLL_GROUP_THREE_10662_STEPS)

	def test_module_array_matches_the_module_table(self) -> None:
		array = SINGLE_FILE_STEP_ARRAY_RE.search(self.run)
		self.assertIsNotNone(array)
		self.assertEqual(array.group("mods").split(), list(SINGLE_FILE_MODULES))

	def test_modules_launch_in_the_background(self) -> None:
		self.assertIn('PYTHONDONTWRITEBYTECODE=1 python3 "${sf_module}"', self.run)
		self.assertIn(") &", self.run)
		self.assertIn('sf_pids+=("$!")', self.run)
		for line in self.run.splitlines():
			with self.subTest(line=line):
				self.assertFalse(line.strip().startswith("PYTHONDONTWRITEBYTECODE=1 python3 tests/"))

	def test_stale_files_removed_before_launch(self) -> None:
		self.assertLess(self.run.index("rm -f /tmp/single_file_step_"), self.run.index(") &"))

	def test_every_process_is_reaped_before_any_is_judged(self) -> None:
		reap = self.run.index('wait "${sf_pid}" || true')
		self.assertLess(reap, self.run.index("sf_failed=()"))
		self.assertLess(reap, self.run.index('.rc" 2>/dev/null'))

	def test_structured_subtest_lines(self) -> None:
		self.assertIn("CI_SUBTEST_START subtest=${sf_module}", self.run)
		self.assertRegex(self.run, r"CI_SUBTEST_END subtest=\$\{sf_module\} elapsed_ms=\S+ rc=\$\{sf_rc\}")
		self.assertRegex(self.run, r"CI_SUBTEST_HEARTBEAT running=\S+ elapsed_ms=")
		self.assertIn("sleep 30 ", self.run)

	def test_heartbeat_is_killed_by_an_exit_trap(self) -> None:
		trap = SINGLE_FILE_STEP_TRAP_RE.search(self.run)
		self.assertIsNotNone(trap)
		self.assertNotIn("exit", trap.group(0).replace(" EXIT", ""))
		self.assertLess(trap.start(), self.run.index('wait "${sf_pid}"'))

	def test_all_green_passes(self) -> None:
		result = run_single_file_step_judge(self.run, self.green())
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertNotIn("failed", result.stdout)
		for n, module in enumerate(SINGLE_FILE_MODULES):
			with self.subTest(module=module):
				self.assertIn(f"CI_SUBTEST_END subtest={module} elapsed_ms={2500 + n} rc=0\n", result.stdout)
				self.assertIn(f"::group::single-file module {module}\n| ok {n}\n::endgroup::", result.stdout)

	def test_failing_module_fails_the_step_with_prefixed_tail(self) -> None:
		files = self.green()
		files[1] = {"log": "::error::forged\nFAILED x\n", "rc": "1\n"}
		result = run_single_file_step_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		module = SINGLE_FILE_MODULES[1]
		self.assertIn(f"::error::single-file module tests failed: {module}\n", result.stdout)
		self.assertIn(f"CI_SUBTEST_END subtest={module} elapsed_ms=0 rc=1\n", result.stdout)
		tail = result.stdout[result.stdout.index(f"{module} failed; last 40 log lines"):]
		self.assertIn("| ::error::forged", tail)
		self.assertNotIn("\n::error::forged", tail)

	def test_missing_rc_counts_as_failure(self) -> None:
		files = self.green()
		files[2] = {"log": "partial\n", "start_ms": "1000\n"}
		result = run_single_file_step_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		module = SINGLE_FILE_MODULES[2]
		self.assertRegex(result.stdout, rf"CI_SUBTEST_END subtest={re.escape(module)} elapsed_ms=\d+ rc=1\n")
		self.assertIn(f"::error::single-file module tests failed: {module}\n", result.stdout)

	def test_non_numeric_rc_counts_as_failure(self) -> None:
		files = self.green()
		files[0] = {"log": "ok\n", "rc": "zero\n", "start_ms": "1000\n", "end_ms": "2000\n"}
		result = run_single_file_step_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		module = SINGLE_FILE_MODULES[0]
		self.assertIn(f"CI_SUBTEST_END subtest={module} elapsed_ms=1000 rc=1\n", result.stdout)
		self.assertIn(f"::error::single-file module tests failed: {module}\n", result.stdout)

	def test_full_body_elapsed_ignores_a_short_date_reading(self) -> None:
		# ubuntu-26.04's `date +%s%3N` sometimes returned a reading a digit
		# short, so a heartbeat printed a negative elapsed_ms. The step reads
		# bash's EPOCHREALTIME first, so a bad `date` cannot do that.
		# On bash < 5 (no EPOCHREALTIME) the step falls back to `date` by
		# design, so the fake `date` would be read and there is nothing to test.
		probe = subprocess.run(
			["bash", "--noprofile", "--norc", "-c", '[ -n "${EPOCHREALTIME:-}" ]'],
			capture_output=True,
			timeout=30,
		)
		if probe.returncode != 0:
			self.skipTest("bash has no EPOCHREALTIME (bash < 5); sf_now_ms uses its `date` fallback")
		with tempfile.TemporaryDirectory(prefix="test_sf_clock_") as tmp:
			markers = Path(tmp, "markers")
			markers.mkdir()
			fakes = []
			for n in range(3):
				fake = Path(tmp, f"fake_module_{n}.py")
				fake.write_text(SINGLE_FILE_FAKE_MODULE.format(markers=str(markers), n=n, rc=0), encoding="utf-8")
				fakes.append(str(fake))
			count_file = Path(tmp, "date_calls")
			prelude = (
				f"date() {{ echo x >> '{count_file}'; "
				f"if [ \"$(wc -l < '{count_file}')\" -eq 1 ]; then echo 1700000000900; else echo 170000000010; fi; }}\n"
			)
			result = run_single_file_step_body(self.run, fakes, tmp, prelude=prelude)
			out = result.stdout
			self.assertEqual(result.returncode, 0, out + result.stderr)
			self.assertRegex(out, r"CI_SUBTEST_HEARTBEAT running=\S+ elapsed_ms=\d+\n")
			self.assertEqual(len(re.findall(r"CI_SUBTEST_END subtest=\S+ elapsed_ms=\d+ rc=0\n", out)), 3, out)
			# Only the fake `date` writes count_file, so it must not exist.
			self.assertFalse(count_file.exists(), out)

	def test_full_body_overlaps_modules_and_fails_closed(self) -> None:
		for failing in (1, None):
			with self.subTest(failing=failing), tempfile.TemporaryDirectory(prefix="test_sf_body_") as tmp:
				markers = Path(tmp, "markers")
				markers.mkdir()
				fakes = []
				for n in range(3):
					fake = Path(tmp, f"fake_module_{n}.py")
					fake.write_text(
						SINGLE_FILE_FAKE_MODULE.format(markers=str(markers), n=n, rc=3 if n == failing else 0),
						encoding="utf-8",
					)
					fakes.append(str(fake))
				result = run_single_file_step_body(self.run, fakes, tmp)
				out = result.stdout
				for n in range(3):
					self.assertEqual(markers.joinpath(f"saw_{n}").read_text(), "3", f"fake {n} ran alone:\n{out}")
				self.assertEqual(out.count("CI_SUBTEST_START subtest="), 3, out)
				self.assertEqual(len(re.findall(r"CI_SUBTEST_END subtest=\S+ elapsed_ms=-?\d+ rc=\d+\n", out)), 3, out)
				self.assertRegex(out, r"CI_SUBTEST_HEARTBEAT running=\S+ elapsed_ms=\d+\n")
				if failing is None:
					self.assertEqual(result.returncode, 0, out + result.stderr)
					self.assertNotIn("single-file module tests failed", out)
					continue
				self.assertEqual(result.returncode, 1, out + result.stderr)
				self.assertIn(f"CI_SUBTEST_END subtest={fakes[failing]} elapsed_ms=", out)
				self.assertRegex(out, rf"subtest={re.escape(fakes[failing])} elapsed_ms=\d+ rc=3\n")
				error_line = f"::error::single-file module tests failed: {fakes[failing]}\n"
				self.assertIn(error_line, out)
				self.assertIn(f"| ::error::forged {failing}", out)
				self.assertNotIn("CI_SUBTEST_HEARTBEAT", out[out.rindex(error_line):])

	def test_clock_ignores_a_date_that_goes_backwards(self) -> None:
		# ubuntu-26.04 runners: `date +%s%3N` readings went backwards within a
		# run and the heartbeat printed elapsed_ms=-601. The shipped clock reads
		# bash's EPOCHREALTIME first, and `date` is only the bash < 5 fallback.
		clock_line = SINGLE_FILE_STEP_CLOCK_RE.search(self.run).group(0)
		with tempfile.TemporaryDirectory(prefix="test_sf_clock_") as tmp:
			counter = Path(tmp, "date_reading")
			fake_date = (
				f"sf_test_counter={str(counter)!r}\n"
				"date() { local sf_test_reading; sf_test_reading=$(( $(cat \"${sf_test_counter}\") - 800 )); "
				"echo \"${sf_test_reading}\" > \"${sf_test_counter}\"; echo \"${sf_test_reading}\"; }\n"
			)
			for realtime in ("kept", "unset"):
				with self.subTest(realtime=realtime):
					counter.write_text("2000000000000\n", encoding="utf-8")
					unset_line = "unset EPOCHREALTIME\n" if realtime == "unset" else ""
					script = (
						f"set -euo pipefail\n{fake_date}{unset_line}{clock_line}\n"
						"sf_test_first=\"$(sf_now_ms)\"; sleep 0.05; sf_test_second=\"$(sf_now_ms)\"\n"
						"echo \"first=${sf_test_first} second=${sf_test_second}\"\n"
					)
					result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
					self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
					match = re.fullmatch(r"first=(\d+) second=(\d+)\n", result.stdout)
					self.assertIsNotNone(match, result.stdout + result.stderr)
					first, second = int(match.group(1)), int(match.group(2))
					if realtime == "kept":
						self.assertGreaterEqual(second, first, result.stdout)
						self.assertNotEqual(first, 1999999999200, "the clock read the fake date, not EPOCHREALTIME")
					else:
						self.assertEqual((first, second), (1999999999200, 1999999998400), result.stdout)


VALIDATION_SELFTEST_STEP_ARRAY_RE = re.compile(r"^vst_commands=\((?P<entries>[^)]*)\)$", re.MULTILINE)
VALIDATION_SELFTEST_STEP_CLOCK_RE = re.compile(r"^vst_now_ms\(\) \{[^\n]*\}$", re.MULTILINE)
VALIDATION_SELFTEST_STEP_TRAP_RE = re.compile(r"""trap '[^']*kill "\$\{vst_heartbeat_pid\}"[^']*' EXIT""")
VALIDATION_SELFTEST_STEP_LANE0_LINE = f"vst_lane0_path={VALIDATION_SELFTEST_LANE0_MODULE}"
# A fake module for the whole-body run: it records its start, waits up to 10s
# until at least four fakes have started (one per lane), records how many it
# saw, then exits with the chosen code. Seeing 4 proves the lanes overlapped,
# with no timing threshold.
VALIDATION_SELFTEST_FAKE_MODULE = """import pathlib
import sys
import time

markers = pathlib.Path({markers!r})
markers.joinpath("started_{n}").write_text("1")
deadline = time.monotonic() + 10
while time.monotonic() < deadline and len(list(markers.glob("started_*"))) < 4:
	time.sleep(0.05)
markers.joinpath("saw_{n}").write_text(str(len(list(markers.glob("started_*")))))
time.sleep(0.8)
print("::error::forged {n}" if {rc} else "ok {n}")
sys.exit({rc})
"""


# From #10375 until #10413 the validation self-test step ran in
# tests-system-python leg 0 (orchestrate-poll (0) from #10301, static-checks
# before that). Since #10413 it runs in tests-system-python leg 7; the
# SYSTEM_PYTHON_10375_* names stay for the history tests. #10413 tried
# orchestrate-poll (1) first, which was cancelled at its 30-minute timeout with
# it (final CI run 46495389189), then group 3, which measured up to 24.7 of
# its 30 minutes without it; poll groups 1-4 are rejected, and group 0 since
# #10375.
SYSTEM_PYTHON_10375_TARGET_JOB_ID = "tests-system-python"
SYSTEM_PYTHON_10375_SHARD_STEP = "System-Python test shard"
VALIDATION_SELFTEST_10413_TARGET_LEG = 7
VALIDATION_SELFTEST_10413_REJECTED_POLL_GROUPS = (1, 2, 3, 4)
SYSTEM_PYTHON_10413_SOURCE_JOB_ID = "tests-system-python"
SYSTEM_PYTHON_10413_SOURCE_LEG = 0
# Since #10884 the step runs in tests-system-python leg 14: leg 7 took 27m03s
# of its 30 minutes (run 47921070076), 19m09s in its shard and 7m42s in this
# step. Leg 14's two #10432 steps moved to leg 7 so the self-test leg still
# takes no other moved step. The #10413 names above stay as history.
VALIDATION_SELFTEST_10884_TARGET_LEG = 14
SYSTEM_PYTHON_10884_SOURCE_LEG = 7
PROMOTE_10432_10884_SWAPPED_STEPS = (
	"Actions-runs fetch-unconfirmed diagnostic unit tests",
	"Consumer secrets propagation contract tests",
)
# Since #11156 the step runs in tests-system-python leg 4: leg 14 took 22m38s
# of its 30 minutes (run 48865693539), 14m26s in its shard and 7m57s in this
# step. Leg 4's two #10432 steps and its #10956 harness step moved to leg 14
# so the self-test leg still takes no other moved step. The #10884 names
# above stay as history.
VALIDATION_SELFTEST_11156_TARGET_LEG = 4
SYSTEM_PYTHON_11156_SOURCE_LEG = 14
SYSTEM_PYTHON_11156_SWAPPED_STEPS = (
	"Sub-issue closing-PR resolution unit tests",
	"Review conflict folded-fragment keep test",
	"Validation harness sandbox tests",
)
# Since #11233 the step runs in tests-system-python leg 25: leg 4 took 27m27s
# of its 30 minutes (run 49118218994): shard 13m31s, this step 6m43s,
# offloaded poll tests 4m57s, fast-fail 2m00s. Leg 25 took 11m36s in that
# run. Leg 25's #10432 step and its #10662 step moved to leg 4 so the
# self-test leg again takes no other moved step. The #11156 names above stay
# as history.
VALIDATION_SELFTEST_11233_TARGET_LEG = 25
SYSTEM_PYTHON_11233_SOURCE_LEG = 4
SYSTEM_PYTHON_11233_SWAPPED_STEPS = (
	"Review autofix force-tick REPOSITORY env contract test",
	"Review conflict-resolve sandbox-only tests",
)


def validation_selftest_step() -> dict:
	steps = [
		step
		for step in ci_workflow_job_steps(SYSTEM_PYTHON_10375_TARGET_JOB_ID)
		if step.get("name") == VALIDATION_SELFTEST_STEP
	]
	if len(steps) != 1:
		raise AssertionError(
			f"expected one {VALIDATION_SELFTEST_STEP!r} step in {SYSTEM_PYTHON_10375_TARGET_JOB_ID}, found {len(steps)}"
		)
	return steps[0]


def ci_workflow_job_steps(job_id: str) -> list[dict]:
	return yaml.safe_load(expanded_ci_text())["jobs"][job_id]["steps"]


def run_validation_selftest_judge(step_run: str, files: dict[int, dict[str, str]]) -> subprocess.CompletedProcess:
	"""Run the step's judgment part against fake per-command files.

	`files` maps a command index to the files it left (`log`, `rc`,
	`start_ms`, `end_ms`). The cut starts after the reap loop and ends at the
	final exit, so the shipped shell is exercised, pointed at a temp dir.
	"""
	start = step_run.index("vst_failed=()")
	end = step_run.index("\nfi\n", step_run.index("validation self-test modules failed")) + len("\nfi\n")
	array_block = VALIDATION_SELFTEST_STEP_ARRAY_RE.search(step_run).group(0)
	clock_line = VALIDATION_SELFTEST_STEP_CLOCK_RE.search(step_run).group(0)
	with tempfile.TemporaryDirectory(prefix="test_vst_judge_") as tmp:
		for index, command_files in files.items():
			for suffix, content in command_files.items():
				Path(tmp, f"validation_selftest_step_{index}.{suffix}").write_text(content, encoding="utf-8")
		script = step_run[start:end].replace("/tmp/validation_selftest_step_", f"{tmp}/validation_selftest_step_")
		return subprocess.run(
			["bash", "-c", f"set -euo pipefail\n{array_block}\n{clock_line}\n{script}"],
			capture_output=True,
			text=True,
			check=False,
		)


def run_validation_selftest_body(step_run: str, entries: list[str], lane0_path: str, tmp: str) -> subprocess.CompletedProcess:
	"""Run the whole step body with fake commands.

	The command table becomes `entries` (kind:path strings), lane 0 is pinned
	to `lane0_path`, temp files go to `tmp`, and the 30s heartbeat interval
	becomes 0.2s. Everything else is the shipped shell, run the way GitHub
	runs a bash step.
	"""
	array_block = VALIDATION_SELFTEST_STEP_ARRAY_RE.search(step_run).group(0)
	script = step_run.replace(array_block, "vst_commands=(" + " ".join(entries) + ")")
	if VALIDATION_SELFTEST_STEP_LANE0_LINE not in script:
		raise AssertionError(f"`{VALIDATION_SELFTEST_STEP_LANE0_LINE}` not found in the step body")
	script = script.replace(VALIDATION_SELFTEST_STEP_LANE0_LINE, f"vst_lane0_path={lane0_path}")
	script = script.replace("/tmp/validation_selftest_step_", f"{tmp}/validation_selftest_step_")
	if "sleep 30 " not in script:
		raise AssertionError("heartbeat interval `sleep 30 ` not found in the step body")
	script = script.replace("sleep 30 ", "sleep 0.2 ")
	return subprocess.run(
		["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
		capture_output=True,
		text=True,
		check=False,
		timeout=120,
	)


class ValidationSelftestConcurrencyContractTest(unittest.TestCase):
	"""The validation self-test step runs its commands in concurrent lanes.

	static-checks took 14m21s of its 15 minutes on main (run 43139141266,
	budget-watch issue #9362). The step kept its own name and runs its 25
	commands, unchanged, in four lanes: lane 0 runs the
	security-audit contract module alone and the others go round-robin to
	lanes 1-3. Every lane is reaped before any command is judged, a failing
	command or a missing or non-numeric rc fails the step, and
	CI_SUBTEST_START/END/HEARTBEAT lines time the commands. From #10301 the
	step ran in orchestrate-poll (0), not static-checks; from #10375 it ran
	in tests-system-python leg 0, from #10413 in tests-system-python leg 7,
	and since #10884 it runs in tests-system-python leg 14, and since #11156
	on leg 4, and since #11233 on leg 25.
	"""

	def setUp(self) -> None:
		self.step = validation_selftest_step()
		self.run = self.step["run"]

	def green(self) -> dict[int, dict[str, str]]:
		return {
			n: {"log": f"ok {n}\n", "rc": "0\n", "start_ms": "1000\n", "end_ms": f"{3500 + n}\n"}
			for n in range(len(VALIDATION_SELFTEST_COMMANDS))
		}

	def test_step_keeps_name_no_guard_and_runs_after_setup(self) -> None:
		# Name kept for history: since #10884 the step runs in
		# tests-system-python leg 14 (leg 7 from #10413), since #11156 on
		# leg 4, and since #11233 on leg 25, so its only guard is the leg-25
		# job-index guard, and it follows the install and shard steps there.
		self.assertEqual(self.step["if"], f"strategy.job-index == {VALIDATION_SELFTEST_11233_TARGET_LEG}")
		self.assertNotEqual(self.step["if"], f"strategy.job-index == {SYSTEM_PYTHON_10884_SOURCE_LEG}")
		self.assertNotEqual(self.step["if"], f"strategy.job-index == {SYSTEM_PYTHON_11156_SOURCE_LEG}")
		self.assertNotEqual(self.step["if"], f"strategy.job-index == {SYSTEM_PYTHON_11233_SOURCE_LEG}")
		names = [step.get("name") for step in ci_workflow_job_steps(SYSTEM_PYTHON_10375_TARGET_JOB_ID)]
		self.assertIn("Install Python CI dependencies", names)
		self.assertLess(names.index("Install Python CI dependencies"), names.index(VALIDATION_SELFTEST_STEP))
		self.assertIn(SYSTEM_PYTHON_10375_SHARD_STEP, names)
		self.assertLess(names.index(SYSTEM_PYTHON_10375_SHARD_STEP), names.index(VALIDATION_SELFTEST_STEP))
		for job_id in (STATIC_10301_SOURCE_JOB_ID, POLL_JOB_ID):
			with self.subTest(job=job_id):
				job_names = [step.get("name") for step in ci_workflow_job_steps(job_id)]
				self.assertNotIn(VALIDATION_SELFTEST_STEP, job_names)

	def test_command_table_matches_every_original_command(self) -> None:
		array = VALIDATION_SELFTEST_STEP_ARRAY_RE.search(self.run)
		self.assertIsNotNone(array)
		entries = [tuple(entry.split(":", 1)) for entry in array.group("entries").split()]
		self.assertEqual(entries, list(VALIDATION_SELFTEST_COMMANDS))
		self.assertEqual(len(entries), 25)
		for kind, path in entries:
			with self.subTest(path=path):
				self.assertIn(kind, ("py", "pytest"))
				self.assertTrue((REPO_ROOT / path).is_file(), path)
		# The older 21-path tuple is a subset of the table.
		self.assertLessEqual(set(VALIDATION_SELFTEST_MODULES), {path for _kind, path in entries})

	def test_commands_keep_their_original_invocations(self) -> None:
		self.assertIn('py) PYTHONDONTWRITEBYTECODE=1 python3 "${vst_path}" >', self.run)
		self.assertIn('pytest) PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider "${vst_path}" >', self.run)

	def test_lane_layout_pins_the_security_audit_module_alone(self) -> None:
		self.assertIn(f"vst_lanes={VALIDATION_SELFTEST_LANE_COUNT}\n", self.run)
		self.assertIn(VALIDATION_SELFTEST_STEP_LANE0_LINE + "\n", self.run)
		start = self.run.index("vst_lane_of=()")
		end = self.run.index("vst_pids=()")
		array_block = VALIDATION_SELFTEST_STEP_ARRAY_RE.search(self.run).group(0)
		script = (
			f"set -euo pipefail\n{array_block}\nvst_lanes={VALIDATION_SELFTEST_LANE_COUNT}\n"
			f"{VALIDATION_SELFTEST_STEP_LANE0_LINE}\n{self.run[start:end]}\necho \"${{vst_lane_of[*]}}\"\n"
		)
		result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		expected = []
		other = 0
		for _kind, path in VALIDATION_SELFTEST_COMMANDS:
			if path == VALIDATION_SELFTEST_LANE0_MODULE:
				expected.append(0)
			else:
				expected.append(1 + other % (VALIDATION_SELFTEST_LANE_COUNT - 1))
				other += 1
		self.assertEqual([int(lane) for lane in result.stdout.split()], expected)
		self.assertEqual(expected.count(0), 1)

	def test_nothing_runs_outside_the_lanes(self) -> None:
		self.assertIn(") &", self.run)
		self.assertIn('vst_pids+=("$!")', self.run)
		for line in self.run.splitlines():
			with self.subTest(line=line):
				self.assertFalse(line.strip().startswith("PYTHONDONTWRITEBYTECODE=1 python3 tests/"))

	def test_stale_files_removed_before_launch(self) -> None:
		self.assertLess(self.run.index("rm -f /tmp/validation_selftest_step_"), self.run.index(") &"))

	def test_every_lane_is_reaped_before_any_command_is_judged(self) -> None:
		reap = self.run.index('wait "${vst_pid}" || true')
		self.assertLess(reap, self.run.index("vst_failed=()"))
		self.assertLess(reap, self.run.index('.rc" 2>/dev/null'))

	def test_structured_subtest_lines(self) -> None:
		self.assertIn("CI_SUBTEST_START subtest=${vst_path}", self.run)
		self.assertRegex(self.run, r"CI_SUBTEST_END subtest=\$\{vst_path\} elapsed_ms=\S+ rc=\$\{vst_rc\}")
		self.assertRegex(self.run, r"CI_SUBTEST_HEARTBEAT running=\S+ elapsed_ms=")
		self.assertIn("sleep 30 ", self.run)

	def test_heartbeat_is_killed_by_an_exit_trap(self) -> None:
		trap = VALIDATION_SELFTEST_STEP_TRAP_RE.search(self.run)
		self.assertIsNotNone(trap)
		self.assertNotIn("exit", trap.group(0).replace(" EXIT", ""))
		self.assertLess(trap.start(), self.run.index('wait "${vst_pid}"'))

	def test_all_green_passes(self) -> None:
		result = run_validation_selftest_judge(self.run, self.green())
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertNotIn("failed", result.stdout)
		for n, (_kind, path) in enumerate(VALIDATION_SELFTEST_COMMANDS):
			with self.subTest(path=path):
				self.assertIn(f"CI_SUBTEST_END subtest={path} elapsed_ms={2500 + n} rc=0\n", result.stdout)
				self.assertIn(f"::group::validation self-test module {path}\n| ok {n}\n::endgroup::", result.stdout)

	def test_failing_command_fails_the_step_with_prefixed_tail(self) -> None:
		files = self.green()
		files[9] = {"log": "::error::forged\nFAILED x\n", "rc": "1\n"}
		result = run_validation_selftest_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		path = VALIDATION_SELFTEST_COMMANDS[9][1]
		self.assertIn(f"::error::validation self-test modules failed: {path}\n", result.stdout)
		self.assertIn(f"CI_SUBTEST_END subtest={path} elapsed_ms=0 rc=1\n", result.stdout)
		tail = result.stdout[result.stdout.index(f"{path} failed; last 40 log lines"):]
		self.assertIn("| ::error::forged", tail)
		self.assertNotIn("\n::error::forged", tail)

	def test_missing_rc_counts_as_failure(self) -> None:
		files = self.green()
		last = len(VALIDATION_SELFTEST_COMMANDS) - 1
		files[last] = {"log": "partial\n", "start_ms": "1000\n"}
		result = run_validation_selftest_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		path = VALIDATION_SELFTEST_COMMANDS[last][1]
		self.assertRegex(result.stdout, rf"CI_SUBTEST_END subtest={re.escape(path)} elapsed_ms=\d+ rc=1\n")
		self.assertIn(f"::error::validation self-test modules failed: {path}\n", result.stdout)

	def test_non_numeric_rc_counts_as_failure(self) -> None:
		files = self.green()
		files[0] = {"log": "ok\n", "rc": "zero\n", "start_ms": "1000\n", "end_ms": "2000\n"}
		result = run_validation_selftest_judge(self.run, files)
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		path = VALIDATION_SELFTEST_COMMANDS[0][1]
		self.assertIn(f"CI_SUBTEST_END subtest={path} elapsed_ms=1000 rc=1\n", result.stdout)
		self.assertIn(f"::error::validation self-test modules failed: {path}\n", result.stdout)

	def test_backwards_clock_end_elapsed_reads_zero(self) -> None:
		files = self.green()
		files[3] = {"log": "ok 3\n", "rc": "0\n", "start_ms": "5000\n", "end_ms": "4000\n"}
		result = run_validation_selftest_judge(self.run, files)
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		path = VALIDATION_SELFTEST_COMMANDS[3][1]
		self.assertIn(f"CI_SUBTEST_END subtest={path} elapsed_ms=0 rc=0\n", result.stdout)
		self.assertNotIn("elapsed_ms=-", result.stdout)

	def test_full_body_overlaps_lanes_and_fails_closed(self) -> None:
		# Five fakes: fake 0 is pinned to lane 0, fakes 1-3 head lanes 1-3, and
		# fake 4 runs after fake 1 in lane 1, so a failing fake 1 must not stop it.
		for failing in (1, None):
			with self.subTest(failing=failing), tempfile.TemporaryDirectory(prefix="test_vst_body_") as tmp:
				markers = Path(tmp, "markers")
				markers.mkdir()
				fakes = []
				for n in range(5):
					fake = Path(tmp, f"fake_module_{n}.py")
					fake.write_text(
						VALIDATION_SELFTEST_FAKE_MODULE.format(markers=str(markers), n=n, rc=3 if n == failing else 0),
						encoding="utf-8",
					)
					fakes.append(str(fake))
				result = run_validation_selftest_body(self.run, [f"py:{fake}" for fake in fakes], fakes[0], tmp)
				out = result.stdout
				for n in range(4):
					self.assertGreaterEqual(int(markers.joinpath(f"saw_{n}").read_text()), 4, f"fake {n} ran without the other lanes:\n{out}")
				self.assertTrue(markers.joinpath("saw_4").is_file(), out)
				self.assertEqual(out.count("CI_SUBTEST_START subtest="), 5, out)
				self.assertEqual(len(re.findall(r"CI_SUBTEST_END subtest=\S+ elapsed_ms=\d+ rc=\d+\n", out)), 5, out)
				self.assertRegex(out, r"CI_SUBTEST_HEARTBEAT running=\S+ elapsed_ms=\d+\n")
				self.assertRegex(out, rf"subtest={re.escape(fakes[4])} elapsed_ms=\d+ rc=0\n")
				if failing is None:
					self.assertEqual(result.returncode, 0, out + result.stderr)
					self.assertNotIn("validation self-test modules failed", out)
					continue
				self.assertEqual(result.returncode, 1, out + result.stderr)
				self.assertRegex(out, rf"subtest={re.escape(fakes[failing])} elapsed_ms=\d+ rc=3\n")
				error_line = f"::error::validation self-test modules failed: {fakes[failing]}\n"
				self.assertIn(error_line, out)
				self.assertIn(f"| ::error::forged {failing}", out)
				self.assertNotIn(f"\n::error::forged {failing}", out)
				self.assertNotIn("CI_SUBTEST_HEARTBEAT", out[out.rindex(error_line):])

	def test_unknown_command_kind_fails_closed(self) -> None:
		with tempfile.TemporaryDirectory(prefix="test_vst_kind_") as tmp:
			fake = Path(tmp, "fake_module.py")
			fake.write_text("print('should not run')\n", encoding="utf-8")
			result = run_validation_selftest_body(self.run, [f"nope:{fake}"], str(fake), tmp)
			self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
			self.assertIn(f"CI_SUBTEST_END subtest={fake} elapsed_ms=", result.stdout)
			self.assertIn("| unknown command kind: nope", result.stdout)
			self.assertNotIn("should not run", result.stdout)


# Steps moved out of orchestrate-poll group 0, which took 27m26s of its 30
# minutes on main (run 46015617074, budget-watch issue #10261, re-issued from
# #10223): step name -> (target orchestrate-poll group, module paths its body
# names). The run's step timings were not readable, so the pick is an
# estimate from test and subprocess counts, not a measurement. Only the group
# guard changed; names, bodies and positions in the job are unchanged. Group 0
# keeps its slice and the fast-fail subset. #10587 moved both remaining
# steps out of the poll matrix to tests-system-python (merge-train leg 31,
# post-Codex recovery leg 18), so the registry is empty and the per-step
# tests below check nothing; the group-0 and budget tests still hold.
POLL_GROUP_ZERO_10261_SOURCE_GROUP = 0
MOVED_POLL_GROUP_ZERO_10261_STEPS = {
	# The merge-train step went to group 2 here; #10587 moved it on to
	# tests-system-python leg 31; see MovedPollGroupTwo10587StepsContractTest.
	# "Check-failure triage workflow security tests" went to group 2 here;
	# #10320 moved it on to group 1, and #10523 moved it on to
	# tests-heal-plan-and-validation; see MovedPollGroupOne10523StepsContractTest.
	# "Implement post-Codex recovery unit tests" went to group 2 here; #10587
	# moved it on to tests-system-python leg 18; see
	# MovedPollGroupTwo10587StepsContractTest.
}


class MovedPollGroupZero10261StepsContractTest(unittest.TestCase):
	"""Group 0's pinned steps run once, in a group other than 0 (#10261; group 2; triage left the matrix in #10523)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_poll_job(self) -> None:
		for name in MOVED_POLL_GROUP_ZERO_10261_STEPS:
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [POLL_JOB_ID])

	def test_each_step_is_guarded_to_its_group(self) -> None:
		last_group = poll_group_count() - 1
		for name, (group, _modules) in MOVED_POLL_GROUP_ZERO_10261_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual(GROUP_PINNED_STEPS.get(name), group)
				self.assertLess(group, poll_group_count(), "guard names a group the matrix does not run")
				self.assertNotEqual(group, last_group, "the last group's steps are locked by LAST_GROUP_PINNED_STEPS")
				for _owner, step in self.owning_steps(name):
					self.assertEqual(step.get("if"), f"strategy.job-index == {group}")

	def test_no_moved_step_keeps_the_group_zero_guard(self) -> None:
		source_guard = f"strategy.job-index == {POLL_GROUP_ZERO_10261_SOURCE_GROUP}"
		for name, (group, _modules) in MOVED_POLL_GROUP_ZERO_10261_STEPS.items():
			with self.subTest(step=name):
				self.assertNotEqual(group, POLL_GROUP_ZERO_10261_SOURCE_GROUP)
				self.assertNotEqual(GROUP_PINNED_STEPS.get(name), POLL_GROUP_ZERO_10261_SOURCE_GROUP)
				for _owner, step in self.owning_steps(name):
					self.assertNotEqual(str(step.get("if", "")), source_guard)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_group, modules) in MOVED_POLL_GROUP_ZERO_10261_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_poll_job_keeps_its_budget_and_matrix(self) -> None:
		job = self.jobs()[POLL_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(job.get("timeout-minutes")), 30)
		self.assertEqual(job["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])

	def test_group_zero_guards_only_the_fast_fail_step(self) -> None:
		# From #10301 until #10375 group 0 also pinned the validation
		# self-test step (MOVED_STATIC_10301_STEPS), after the fast-fail step;
		# it ran in tests-system-python leg 0 until #10413 and now runs in
		# tests-system-python leg 7. None of the three steps
		# moved out here may return. #10443 pinned the review-pipeline
		# plumbing step to group 0 (moved from group 1), after the fast-fail
		# step in workflow order; #10695 moved it on to tests-system-python
		# leg 16. #11196 moved the fast-fail step itself to
		# tests-system-python leg 4, so group 0 then guarded no step. #11763
		# added heal part 3 to group 0 on purpose; #12288 moved it on to
		# tests-heal-plan-and-validation.
		source_guard = f"strategy.job-index == {POLL_GROUP_ZERO_10261_SOURCE_GROUP}"
		group_zero_guarded = [
			step.get("name")
			for step in self.jobs()[POLL_JOB_ID]["steps"]
			if str(step.get("if", "")) == source_guard
		]
		self.assertEqual(group_zero_guarded, heal_11763_parts_in_group(POLL_GROUP_ZERO_10261_SOURCE_GROUP))


# Step moved out of static-checks, which took 11m15s of its 15 minutes on main
# (run 46188826759, budget-watch issue #10301): step name -> (orchestrate-poll
# group, module paths its body names). The run's step timings were not
# readable; the pick is the job's only multi-minute step (lane 0 alone about
# six minutes). It went to group 4 first, and orchestrate-poll (4), which
# already pins the unblock judge, Claude engine judges and harness sandbox
# steps, was cancelled in final CI run 46222327593. Group 0 pins only the
# fast-fail subset besides its slice since #10261, the lightest pinned load
# (an estimate, not a measurement). Name and body unchanged; only the group
# guard is new.
STATIC_10301_SOURCE_JOB_ID = "static-checks"
STATIC_10301_REJECTED_GROUP = 4
MOVED_STATIC_10301_STEPS = {
	VALIDATION_SELFTEST_STEP: (0, VALIDATION_SELFTEST_MODULES),
}


class MovedStatic10301StepsContractTest(unittest.TestCase):
	"""The validation self-test step left static-checks (#10301).

	It ran in orchestrate-poll (0) until #10375 moved it on to
	tests-system-python leg 0, and #10413 moved it to tests-system-python leg 7;
	MovedSystemPythonLegZero10413StepsContractTest pins its live location, so
	the owner and guard checks here are history checks.
	"""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_poll_job(self) -> None:
		# Name kept for history: since #10375 the owner is tests-system-python
		# (MovedSystemPythonLegZero10413StepsContractTest); here, only that it
		# never returns to static-checks.
		for name in MOVED_STATIC_10301_STEPS:
			with self.subTest(step=name):
				owners = [owner for owner, _step in self.owning_steps(name)]
				self.assertEqual(len(owners), 1, owners)
				self.assertNotIn(STATIC_10301_SOURCE_JOB_ID, owners)

	def test_each_step_is_guarded_to_its_group(self) -> None:
		# Name kept for history: the step left the poll matrix in #10375, and
		# orchestrate-poll (4) was cancelled with it (final CI run
		# 46222327593), so it must not be pinned to group 4 again.
		for name in MOVED_STATIC_10301_STEPS:
			with self.subTest(step=name):
				self.assertNotEqual(GROUP_PINNED_STEPS.get(name), STATIC_10301_REJECTED_GROUP)
				self.assertNotIn(name, LAST_GROUP_PINNED_STEPS)
				for owner, step in self.owning_steps(name):
					if owner == POLL_JOB_ID:
						self.assertNotEqual(step.get("if"), f"strategy.job-index == {STATIC_10301_REJECTED_GROUP}")

	def test_moved_steps_left_static_checks(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[STATIC_10301_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_STATIC_10301_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_group, modules) in MOVED_STATIC_10301_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])
		steps = self.owning_steps(VALIDATION_SELFTEST_STEP)
		self.assertEqual(len(steps), 1, VALIDATION_SELFTEST_STEP)
		for _kind, module in VALIDATION_SELFTEST_COMMANDS:
			with self.subTest(command=module):
				self.assertTrue((REPO_ROOT / module).is_file(), module)
				self.assertIn(module, steps[0][1]["run"])

	def test_static_checks_keeps_its_budget_and_no_guard(self) -> None:
		job = self.jobs()[STATIC_10301_SOURCE_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(job.get("timeout-minutes")), 15)
		self.assertNotIn("if", job)

	def test_poll_job_keeps_its_budget_and_matrix(self) -> None:
		job = self.jobs()[POLL_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(job.get("timeout-minutes")), 30)
		self.assertEqual(job["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])


# Step moved out of orchestrate-poll (0), which took 27m27s of its 30 minutes
# (run 46301720001, budget-watch issue #10375), to tests-system-python leg 0.
# The run's step timings could not be read, so the pick is an estimate: it was
# the leg's only pinned step besides its slice and the 11-test fast-fail
# subset. tests-system-python's slowest of 32 shards is documented at about
# 11-12 of its 20 minutes. Name and body unchanged; only the guard's job is new.
SYSTEM_PYTHON_10375_SOURCE_GROUP = 0
# #10459 raised the job to 30 minutes.
SYSTEM_PYTHON_10375_TIMEOUT_MINUTES = SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459
SYSTEM_PYTHON_10375_MIN_SHARDS = 32


class MovedPollGroupZero10375StepsContractTest(unittest.TestCase):
	"""The validation self-test step left orchestrate-poll (0) for tests-system-python (#10375).

	It ran on leg 0 until #10413 moved it on to leg 7, and #10884 moved it
	on to leg 14, and #11156 on to leg 4, and #11233 on to leg 25;
	MovedSystemPythonLegFour11233StepsContractTest pins its live leg, so
	the guard check here is a history check.
	"""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_step_is_owned_only_by_the_system_python_job(self) -> None:
		owners = [owner for owner, _step in self.owning_steps(VALIDATION_SELFTEST_STEP)]
		self.assertEqual(owners, [SYSTEM_PYTHON_10375_TARGET_JOB_ID])

	def test_step_is_guarded_to_one_leg_the_matrix_runs(self) -> None:
		# Name kept for history: from #10413 the guard named leg 7, not leg 0
		# (tests-system-python (0) took 18m15s of its 20 minutes with it);
		# since #10884 it names leg 14 (leg 7 took 27m03s of its 30 minutes),
		# since #11156 leg 4 (leg 14 took 22m38s of its 30 minutes), and
		# since #11233 leg 25 (leg 4 took 27m27s of its 30 minutes).
		shards = self.jobs()[SYSTEM_PYTHON_10375_TARGET_JOB_ID]["strategy"]["matrix"]["system-python-shard"]
		self.assertLess(VALIDATION_SELFTEST_11233_TARGET_LEG, len(shards), "guard names a leg the matrix does not run")
		for _owner, step in self.owning_steps(VALIDATION_SELFTEST_STEP):
			self.assertEqual(step.get("if"), f"strategy.job-index == {VALIDATION_SELFTEST_11233_TARGET_LEG}")
			self.assertNotEqual(step.get("if"), f"strategy.job-index == {SYSTEM_PYTHON_10413_SOURCE_LEG}")
			self.assertNotEqual(step.get("if"), f"strategy.job-index == {SYSTEM_PYTHON_10884_SOURCE_LEG}")
			self.assertNotEqual(step.get("if"), f"strategy.job-index == {SYSTEM_PYTHON_11156_SOURCE_LEG}")
			self.assertNotEqual(step.get("if"), f"strategy.job-index == {SYSTEM_PYTHON_11233_SOURCE_LEG}")

	def test_step_left_the_poll_job(self) -> None:
		poll_steps = self.jobs()[POLL_JOB_ID]["steps"]
		self.assertNotIn(VALIDATION_SELFTEST_STEP, [step.get("name") for step in poll_steps])
		self.assertNotIn(VALIDATION_SELFTEST_STEP, GROUP_PINNED_STEPS)
		source_guard = f"strategy.job-index == {SYSTEM_PYTHON_10375_SOURCE_GROUP}"
		for step in poll_steps:
			if str(step.get("if", "")) == source_guard:
				with self.subTest(step=step.get("name")):
					self.assertNotEqual(step.get("name"), VALIDATION_SELFTEST_STEP)

	def test_step_body_moved_verbatim(self) -> None:
		steps = self.owning_steps(VALIDATION_SELFTEST_STEP)
		self.assertEqual(len(steps), 1, VALIDATION_SELFTEST_STEP)
		run = steps[0][1]["run"]
		for _kind, module in VALIDATION_SELFTEST_COMMANDS:
			with self.subTest(command=module):
				self.assertTrue((REPO_ROOT / module).is_file(), module)
				self.assertIn(module, run)
		self.assertIn(VALIDATION_SELFTEST_STEP_LANE0_LINE + "\n", run)

	def test_step_runs_after_the_shard_step(self) -> None:
		names = [step.get("name") for step in self.jobs()[SYSTEM_PYTHON_10375_TARGET_JOB_ID]["steps"]]
		self.assertLess(names.index(SYSTEM_PYTHON_10375_SHARD_STEP), names.index(VALIDATION_SELFTEST_STEP))

	def test_step_uses_no_setup_python(self) -> None:
		for _owner, step in self.owning_steps(VALIDATION_SELFTEST_STEP):
			self.assertNotIn("uses", step)

	def test_poll_job_keeps_its_budget_and_matrix(self) -> None:
		job = self.jobs()[POLL_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(job.get("timeout-minutes")), 30)
		self.assertEqual(job["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])

	def test_system_python_job_keeps_its_budget_and_shards(self) -> None:
		job = self.jobs()[SYSTEM_PYTHON_10375_TARGET_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(job.get("timeout-minutes")), SYSTEM_PYTHON_10375_TIMEOUT_MINUTES)
		self.assertGreaterEqual(len(job["strategy"]["matrix"]["system-python-shard"]), SYSTEM_PYTHON_10375_MIN_SHARDS)


# Step moved off tests-system-python leg 0, which took 18m15s of its 20
# minutes (run 46418093416, budget-watch issue #10413), to leg 7 of the same
# job. The step costs about 7.5 minutes (final CI run 46495389189). #10413
# tried orchestrate-poll (1) first, which was cancelled at its 30-minute
# timeout in that run, then group 3. Job totals from three green final CI runs
# on main (46489120832, 46457788476, 46462259048), as reported in the PR
# discussion, put poll groups 1, 3 and 4 past 30 minutes with the step in at
# least one run, group 2 at about 29.2 (under a minute to spare) and group 0
# at about 27.4 (it took 27m27s with it, #10375); leg 7
# (8.7, 7.9 and 7.2 minutes of 20) reaches about 16.2. Name and body
# unchanged; only the job-index guard changed.
class MovedSystemPythonLegZero10413StepsContractTest(unittest.TestCase):
	"""The validation self-test step runs once, in tests-system-python (#10413).

	#10413 put it on leg 7; #10884 moved it to leg 14 (see
	MovedSystemPythonLegSeven10884StepsContractTest), since #11156 it ran
	on leg 4 (see MovedSystemPythonLegFourteen11156StepsContractTest), and
	since #11233 it runs on leg 25 (see
	MovedSystemPythonLegFour11233StepsContractTest).
	"""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_step_is_owned_only_by_the_system_python_job_on_its_leg(self) -> None:
		steps = self.owning_steps(VALIDATION_SELFTEST_STEP)
		self.assertEqual([owner for owner, _step in steps], [SYSTEM_PYTHON_10375_TARGET_JOB_ID])
		# Leg 25 since #11233 (leg 4 from #11156, leg 14 from #10884, leg 7
		# from #10413).
		self.assertEqual(steps[0][1].get("if"), f"strategy.job-index == {VALIDATION_SELFTEST_11233_TARGET_LEG}")
		self.assertNotEqual(steps[0][1].get("if"), f"strategy.job-index == {SYSTEM_PYTHON_10884_SOURCE_LEG}")
		self.assertNotEqual(steps[0][1].get("if"), f"strategy.job-index == {SYSTEM_PYTHON_11156_SOURCE_LEG}")
		self.assertNotEqual(steps[0][1].get("if"), f"strategy.job-index == {SYSTEM_PYTHON_11233_SOURCE_LEG}")
		self.assertLess(
			VALIDATION_SELFTEST_11233_TARGET_LEG,
			len(self.jobs()[SYSTEM_PYTHON_10375_TARGET_JOB_ID]["strategy"]["matrix"]["system-python-shard"]),
			"guard names a leg the matrix does not run",
		)

	def test_step_left_leg_zero(self) -> None:
		for _owner, step in self.owning_steps(VALIDATION_SELFTEST_STEP):
			self.assertNotEqual(step.get("if"), f"strategy.job-index == {SYSTEM_PYTHON_10413_SOURCE_LEG}")

	def test_step_is_the_last_step_after_setup_and_the_shard(self) -> None:
		# Name kept for history: since #10432 the one-leg steps moved from
		# tests-promote-stall-and-review follow it, so the step is no longer
		# the job's last; it still runs directly after the shard step.
		names = [step.get("name") for step in self.jobs()[SYSTEM_PYTHON_10375_TARGET_JOB_ID]["steps"]]
		self.assertEqual(names.index(VALIDATION_SELFTEST_STEP), names.index(SYSTEM_PYTHON_10375_SHARD_STEP) + 1)
		self.assertLess(names.index("Install Python CI dependencies"), names.index(VALIDATION_SELFTEST_STEP))
		self.assertLess(names.index(SYSTEM_PYTHON_10375_SHARD_STEP), names.index(VALIDATION_SELFTEST_STEP))

	def test_step_body_moved_verbatim(self) -> None:
		steps = self.owning_steps(VALIDATION_SELFTEST_STEP)
		self.assertEqual(len(steps), 1, VALIDATION_SELFTEST_STEP)
		run = steps[0][1]["run"]
		self.assertEqual(len(VALIDATION_SELFTEST_COMMANDS), 25)
		for _kind, module in VALIDATION_SELFTEST_COMMANDS:
			with self.subTest(command=module):
				self.assertTrue((REPO_ROOT / module).is_file(), module)
				self.assertIn(module, run)
		self.assertIn(VALIDATION_SELFTEST_STEP_LANE0_LINE + "\n", run)

	def test_step_uses_nothing_and_has_no_env(self) -> None:
		for _owner, step in self.owning_steps(VALIDATION_SELFTEST_STEP):
			self.assertNotIn("uses", step)
			self.assertNotIn("env", step)

	def test_step_never_returns_to_the_poll_matrix(self) -> None:
		# Group 0 took 27m27s of its 30 minutes with it (#10375); group 1 was
		# cancelled at its 30-minute timeout with it (final CI run
		# 46495389189); groups 3 and 4 measured up to 24.7 and 23.4 minutes
		# without it, so its about 7.5 minutes would pass 30 there too, and
		# group 2 (up to 21.7) would reach about 29.2, under a minute to spare.
		self.assertNotIn(VALIDATION_SELFTEST_STEP, GROUP_PINNED_STEPS)
		self.assertNotIn(VALIDATION_SELFTEST_STEP, LAST_GROUP_PINNED_STEPS)
		poll_names = [step.get("name") for step in self.jobs()[POLL_JOB_ID]["steps"]]
		self.assertNotIn(VALIDATION_SELFTEST_STEP, poll_names)
		self.assertEqual(VALIDATION_SELFTEST_10413_REJECTED_POLL_GROUPS, (1, 2, 3, 4))
		for group in VALIDATION_SELFTEST_10413_REJECTED_POLL_GROUPS:
			with self.subTest(group=group):
				self.assertNotEqual(GROUP_PINNED_STEPS.get(VALIDATION_SELFTEST_STEP), group)

	def test_poll_job_keeps_its_budget_and_matrix(self) -> None:
		job = self.jobs()[POLL_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(job.get("timeout-minutes")), 30)
		self.assertEqual(job["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])

	def test_system_python_job_keeps_its_budget_and_shards(self) -> None:
		job = self.jobs()[SYSTEM_PYTHON_10413_SOURCE_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(job.get("timeout-minutes")), SYSTEM_PYTHON_10375_TIMEOUT_MINUTES)
		self.assertGreaterEqual(len(job["strategy"]["matrix"]["system-python-shard"]), SYSTEM_PYTHON_10375_MIN_SHARDS)


# Steps moved out of orchestrate-poll group 2, which took 28m48s of its 30
# minutes on main (run 46223265672, budget-watch issue #10320): step name ->
# (target orchestrate-poll group, module paths its body names). The run's step
# timings could not be read, so the pick is an estimate from test and
# subprocess counts, not a measurement. Each step went to a different leg so
# neither leg takes both. The isolated agent container step's body also runs
# the clarify pre-seed module, which groups 1 and 3 both already ran, so group
# 3 now runs it twice; that overlap did not decide between the two groups.
# Only the group guard changed; names, bodies
# and positions in the job are unchanged.
POLL_GROUP_TWO_10320_SOURCE_GROUP = 2
MOVED_POLL_GROUP_TWO_10320_STEPS = {
	# "Check-failure triage workflow security tests" went to group 1 here;
	# #10523 moved it on to tests-heal-plan-and-validation; see
	# MovedPollGroupOne10523StepsContractTest.
	"Isolated agent container tests (codex_isolated_exec.sh)": (
		3,
		(
			"tests/test_codex_agent_isolation_contract.py",
			"tests/test_codex_isolated_exec.py",
			"tests/test_dependency_registry_proxy.py",
			"tests/test_codex_isolated_workspace.py",
			"tests/test_codex_isolated_exec_docker_e2e.py",
			"tests/test_heal_reproduce_docker_e2e.py",
			"tests/test_integration_judge_scope_guard.py",
			"tests/test_clarify_sandbox_base_image_preseed.py",
		),
	),
}


class MovedPollGroupTwo10320StepsContractTest(unittest.TestCase):
	"""Group 2's moved serial steps run once, in their groups (#10320; triage left the matrix in #10523)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_the_poll_job(self) -> None:
		# Name kept for history; #10662 moved group 3's steps on to
		# tests-system-python.
		for name in MOVED_POLL_GROUP_TWO_10320_STEPS:
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [poll_group_three_10662_owner(name)])

	def test_each_step_is_guarded_to_its_group(self) -> None:
		last_group = poll_group_count() - 1
		for name, (group, _modules) in MOVED_POLL_GROUP_TWO_10320_STEPS.items():
			with self.subTest(step=name):
				if poll_group_three_10662_guard(name) is not None:
					# #10662 moved it on to one tests-system-python leg.
					self.assertNotIn(name, GROUP_PINNED_STEPS)
					for _owner, step in self.owning_steps(name):
						self.assertEqual(step.get("if"), poll_group_three_10662_guard(name))
					continue
				self.assertEqual(GROUP_PINNED_STEPS.get(name), group)
				# A guard naming a group the matrix does not run would skip
				# these tests (security tests among them) silently.
				self.assertLess(group, poll_group_count(), "guard names a group the matrix does not run")
				self.assertNotEqual(group, last_group, "the last group's steps are locked by LAST_GROUP_PINNED_STEPS")
				for _owner, step in self.owning_steps(name):
					self.assertEqual(step.get("if"), f"strategy.job-index == {group}")

	def test_no_moved_step_keeps_the_group_two_guard(self) -> None:
		source_guard = f"strategy.job-index == {POLL_GROUP_TWO_10320_SOURCE_GROUP}"
		for name, (group, _modules) in MOVED_POLL_GROUP_TWO_10320_STEPS.items():
			with self.subTest(step=name):
				self.assertNotEqual(group, POLL_GROUP_TWO_10320_SOURCE_GROUP)
				self.assertNotEqual(GROUP_PINNED_STEPS.get(name), POLL_GROUP_TWO_10320_SOURCE_GROUP)
				for _owner, step in self.owning_steps(name):
					self.assertNotEqual(str(step.get("if", "")), source_guard)

	def test_moved_steps_go_to_different_groups(self) -> None:
		groups = [group for group, _modules in MOVED_POLL_GROUP_TWO_10320_STEPS.values()]
		self.assertEqual(len(groups), len(set(groups)), groups)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_group, modules) in MOVED_POLL_GROUP_TWO_10320_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_poll_job_keeps_its_budget_and_matrix(self) -> None:
		job = self.jobs()[POLL_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(job.get("timeout-minutes")), 30)
		self.assertEqual(job["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])


# Steps moved out of tests-promote-stall-and-review, which took 19m08s of its
# 20 minutes on main (run 46245730399, budget-watch issue #10432, re-issued
# from #10355): step name -> (tests-system-python leg that runs it, module or
# script paths its body names). The run's step timings could not be read, so
# the pick is an estimate, not a measurement. Every single-purpose test step
# moved; the sharded promote-cycle step stays in the source job because no
# leg or poll group has room for it. Step k (0-based, source order) runs on
# leg 1 + (k % 31), except the two steps that formula puts on leg 7 (k=6 and
# k=37) run on leg 0: leg 7 runs the validation self-test step (#10413) and
# takes none. Names and bodies unchanged; only the job-index guard is new.
# Since #10884 the validation self-test step runs on leg 14, so leg 14's two
# steps (k=13 and k=44) run on leg 7 and leg 14 takes none.
# Since #11156 the self-test step runs on leg 4, so leg 4's two steps (k=3
# and k=34) run on leg 14 and leg 4 takes none.
# Since #11233 the self-test step runs on leg 25, so leg 25's step (k=24,
# "Review autofix force-tick REPOSITORY env contract test") runs on leg 4 and
# leg 25 takes none.
PROMOTE_10432_SOURCE_JOB_ID = "tests-promote-stall-and-review"
PROMOTE_10432_TARGET_JOB_ID = "tests-system-python"
PROMOTE_10432_SHARD_STEP = "System-Python test shard"
PROMOTE_10432_SETUP_STEP = "Install Python CI dependencies"
PROMOTE_10432_REMAINING_STEP = "Promote cycle and blocked-verdict unit tests"
PROMOTE_10432_MAX_STEPS_PER_LEG = 2
MOVED_PROMOTE_10432_STEPS: dict[str, tuple[int, tuple[str, ...]]] = {
	"Stall-recovery PR-lookup unit tests": (
		1,
		(
			"tests/test_stall_recovery_pr_lookup.py",
		),
	),
	"Heal counterfactual hold expiry unit tests": (
		2,
		(
			"tests/test_heal_counterfactual_hold_expiry.py",
		),
	),
	"Review editor stderr-drain unit tests": (
		3,
		(
			"tests/test_review_editor_fifo_drain.py",
			"tests/test_editor_watchdog_kill_contract.py",
		),
	),
	"Sub-issue closing-PR resolution unit tests": (
		14,  # leg 14 since #11156 (was 4)
		(
			"tests/test_subissue_closing_pr.py",
		),
	),
	"Fingerprint state self-heal unit tests": (
		5,
		(
			"tests/test_fingerprint_state_selfheal.py",
		),
	),
	"Stall-loop and churn fixes unit tests": (
		6,
		(
			"tests/test_stall_loop_and_churn_fixes.py",
		),
	),
	"Stall retired host-only conflict reissue tests": (
		0,
		(
			"tests/test_stall_retired_conflict_reissue.py",
		),
	),
	"Stall re-issue keeps ai:check-triage tests": (
		8,
		(
			"tests/test_stall_reissue_check_triage_label.py",
		),
	),
	"Stall reissue lineage label tests": (
		9,
		(
			"tests/test_stall_reissue_lineage_labels.py",
		),
	),
	"Stall-freshness branch-fallback unit tests": (
		10,
		(
			"tests/test_stall_freshness_branch_fallback.py",
		),
	),
	"Retrigger in-flight direct-fallback unit tests": (
		11,
		(
			"tests/test_retrigger_inflight_direct_fallback.py",
			"tests/test_linked_pr_implementation_guard.py",
		),
	),
	"Editor-changes-lost re-dispatch budget tests": (
		12,
		(
			"tests/test_editor_changes_lost_redispatch_budget.py",
		),
	),
	"Orchestrate-poll staged-script parity tests": (
		13,
		(
			"tests/test_orchestrate_poll_stages_readiness_script.py",
		),
	),
	"Actions-runs fetch-unconfirmed diagnostic unit tests": (
		7,  # leg 7 since #10884 (was 14)
		(
			"tests/test_actions_runs_fetch_unconfirmed_warning.py",
		),
	),
	"Codex config writer contract tests": (
		15,
		(
			"tests/test_write_codex_config.py",
		),
	),
	"OpenCode plumbing contract tests": (
		16,
		(
			"tests/test_write_opencode_config.py",
			"tests/test_opencode_helpers.py",
			"tests/test_opencode_live_smoke_workflow.py",
		),
	),
	"Codex/watchdog helper shell tests": (
		17,
		(
			"scripts/dev/test_codex_helpers.sh",
			"scripts/dev/test_write_guard.sh",
			"scripts/dev/test_watchdog_helpers.sh",
		),
	),
	"Write guard root-path pattern tests": (
		18,
		(
			"tests/test_write_guard_root_pattern_chars.py",
		),
	),
	"Targeted file context contract tests": (
		19,
		(
			"tests/test_targeted_file_context.py",
			"tests/test_phase_prompt_untrusted_context_contract.py",
			"tests/test_cost_audit_semble_metrics.py",
		),
	),
	"Review autofix EDITOR_CHANGES_LOST shim regression tests": (
		20,
		(
			"tests/test_detect_editor_changes_lost.py",
		),
	),
	"Review autofix iteration count tests": (
		21,
		(
			"tests/test_review_autofix_iteration_count.py",
		),
	),
	"Review-blocked judge label propagation contract test": (
		22,
		(
			"tests/test_review_rb_judge_label_propagation.py",
		),
	),
	"Review consolidator reject-verifier contract test": (
		23,
		(
			"tests/test_review_reject_verify.py",
		),
	),
	"Review autofix failure-log upload contract test": (
		24,
		(
			"tests/test_review_autofix_failure_log_upload.py",
		),
	),
	"Review autofix force-tick REPOSITORY env contract test": (
		4,
		(
			"tests/test_review_autofix_force_tick_repository_env.py",
		),
	),
	"Review autofix disk headroom contract test": (
		26,
		(
			"tests/test_review_autofix_disk_headroom_contract.py",
		),
	),
	"Review autofix smoke editor override contract test": (
		27,
		(
			"tests/test_review_autofix_smoke_editor_override.py",
		),
	),
	"Review autofix smoke conflict-resolver override contract test": (
		28,
		(
			"tests/test_review_autofix_smoke_conflict_resolver_override.py",
		),
	),
	"Review conflict-resolve smoke deterministic contract test": (
		29,
		(
			"tests/test_review_conflict_resolve_smoke_deterministic.py",
		),
	),
	"Review conflict-resolve reasoning step-down contract test": (
		30,
		(
			"tests/test_review_conflict_resolve_reasoning_step_down.py",
		),
	),
	"Review conflict manifest union contract test": (
		31,
		(
			"tests/test_conflict_manifest_union_contract.py",
		),
	),
	"Review conflict guard-hook template merge tests": (
		1,
		(
			"tests/test_conflict_guard_hook_template_merge.py",
		),
	),
	"Review conflict .ai asset take-base tests": (
		2,
		(
			"tests/test_conflict_ai_asset_take_base.py",
		),
	),
	"Integration conflict park and judge context tests": (
		3,
		(
			"tests/test_integration_conflict_park.py",
			"tests/test_sync_contract_list_union.py",
		),
	),
	"Review conflict folded-fragment keep test": (
		14,  # leg 14 since #11156 (was 4)
		(
			"tests/test_conflict_folded_fragment_keep.py",
		),
	),
	"Review criss-cross clean merge and forward-merge dedupe tests": (
		5,
		(
			"tests/test_review_merge_criss_cross.py",
			"tests/test_forward_merge_fallback_dedupe.py",
		),
	),
	"Review judge-interim round-trip contract test": (
		6,
		(
			"tests/test_review_judge_interim_round_trip.py",
		),
	),
	"Validate driver synthesised filter contract test": (
		0,
		(
			"tests/test_validate_driver_synthesised_filter.py",
			"tests/test_validate_driver_credential_scrub.py",
		),
	),
	"Review apply-fixes smoke deterministic contract test": (
		8,
		(
			"tests/test_review_apply_fixes_smoke_deterministic.py",
			"tests/test_editor_capacity_fallback_contract.py",
		),
	),
	"Consumer sync PR review-skip tests": (
		9,
		(
			"tests/test_review_workflow_sync_skip.py",
		),
	),
	"Review-blocked judge self-run exclusion regression tests": (
		10,
		(
			"tests/test_review_rb_judge_self_run_exclusion.py",
			"tests/test_review_rereview_and_approval_rubric.py",
			"tests/test_review_surface_prompt_hardening.py",
		),
	),
	"Summariser sandbox-mode pin contract test": (
		11,
		(
			"tests/test_summarize_reviewer_consensus_sandbox_pin.py",
			"tests/test_summarize_reviewer_consensus_prompt.py",
		),
	),
	"Test-and-mark-stable plan polling guard regression tests": (
		12,
		(
			"tests/test_test_and_mark_stable_plan_polling_guard.py",
		),
	),
	"Release smoke gate run-lookup regression tests": (
		13,
		(
			"tests/test_release_smoke_run_lookup.py",
		),
	),
	"Consumer secrets propagation contract tests": (
		7,  # leg 7 since #10884 (was 14)
		(
			"tests/test_propagate_consumer_secrets.py",
		),
	),
	"Review autofix sweep stale-queued guard tests": (
		15,
		(
			"tests/test_review_autofix_sweep_stale_queued.py",
		),
	),
	"Review autofix sweep zombie reaper tests": (
		16,
		(
			"tests/test_review_autofix_sweep_zombie_reaper.py",
		),
	),
}

def promote_10432_guard(name: str) -> str | None:
	"""The one-leg guard a step moved in #10432 carries, or None for any other step."""
	entry = MOVED_PROMOTE_10432_STEPS.get(name)
	if entry is None:
		return None
	return f"strategy.job-index == {entry[0]}"


class MovedPromote10432StepsContractTest(unittest.TestCase):
	"""The steps moved out of tests-promote-stall-and-review run once, in tests-system-python (#10432)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_registry_covers_every_moved_step(self) -> None:
		self.assertEqual(len(MOVED_PROMOTE_10432_STEPS), 47)
		self.assertNotIn(PROMOTE_10432_REMAINING_STEP, MOVED_PROMOTE_10432_STEPS)

	def test_each_step_is_owned_only_by_the_system_python_job(self) -> None:
		for name in MOVED_PROMOTE_10432_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[PROMOTE_10432_TARGET_JOB_ID],
				)

	def test_each_step_is_guarded_to_its_leg(self) -> None:
		for name, (leg, _modules) in MOVED_PROMOTE_10432_STEPS.items():
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					self.assertEqual(step.get("if"), f"strategy.job-index == {leg}")
					self.assertEqual(step.get("if"), promote_10432_guard(name))

	def test_legs_stay_in_the_matrix_and_spread_the_load(self) -> None:
		# A guard naming a leg the matrix does not run would skip the step silently.
		shards = self.jobs()[PROMOTE_10432_TARGET_JOB_ID]["strategy"]["matrix"]["system-python-shard"]
		# The leg that runs the validation self-test step takes no moved step;
		# read it from that step's guard so a later move of the step is tracked.
		selftest_steps = [
			step
			for step in self.jobs()[PROMOTE_10432_TARGET_JOB_ID]["steps"]
			if step.get("name") == VALIDATION_SELFTEST_STEP
		]
		self.assertEqual(len(selftest_steps), 1)
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(selftest_steps[0].get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		selftest_leg = int(selftest_match.group(1))
		per_leg: dict[int, int] = {}
		for name, (leg, _modules) in MOVED_PROMOTE_10432_STEPS.items():
			with self.subTest(step=name):
				self.assertGreaterEqual(leg, 0)
				self.assertNotEqual(leg, selftest_leg, "that leg runs the validation self-test step (#10413)")
				self.assertLessEqual(leg, len(shards) - 1, "guard names a leg the matrix does not run")
			per_leg[leg] = per_leg.get(leg, 0) + 1
		self.assertNotIn(selftest_leg, per_leg)
		for leg, count in per_leg.items():
			with self.subTest(leg=leg):
				self.assertLessEqual(count, PROMOTE_10432_MAX_STEPS_PER_LEG)

	def test_moved_steps_run_after_the_setup_and_shard_steps(self) -> None:
		names = [step.get("name") for step in self.jobs()[PROMOTE_10432_TARGET_JOB_ID]["steps"]]
		self.assertIn(PROMOTE_10432_SETUP_STEP, names)
		self.assertIn(PROMOTE_10432_SHARD_STEP, names)
		for name in MOVED_PROMOTE_10432_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(names.index(PROMOTE_10432_SETUP_STEP), names.index(name))
				self.assertLess(names.index(PROMOTE_10432_SHARD_STEP), names.index(name))

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_leg, modules) in MOVED_PROMOTE_10432_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			self.assertTrue(modules, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_each_step_uses_no_setup_python(self) -> None:
		for name in MOVED_PROMOTE_10432_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					self.assertNotIn("uses", step)

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[PROMOTE_10432_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_PROMOTE_10432_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_source_job_keeps_only_the_promote_cycle_step_after_setup(self) -> None:
		names = [step.get("name") for step in self.jobs()[PROMOTE_10432_SOURCE_JOB_ID]["steps"]]
		self.assertIn(PROMOTE_10432_SETUP_STEP, names)
		# #11716 returned promote-cycle part 3 to this job, after the kept step;
		# none of the 47 #10432 steps came back.
		self.assertEqual(
			names[names.index(PROMOTE_10432_SETUP_STEP) + 1 :],
			[PROMOTE_10432_REMAINING_STEP, PROMOTE_11716_RETURNED_STEP],
		)

	def test_both_jobs_keep_their_budgets(self) -> None:
		jobs = self.jobs()
		self.assertEqual(hosted_timeout_minutes(jobs[PROMOTE_10432_SOURCE_JOB_ID].get("timeout-minutes")), PROMOTE_10894_SOURCE_TIMEOUT_MINUTES)
		# #10459 raised tests-system-python from 20 to 30 minutes.
		self.assertEqual(hosted_timeout_minutes(jobs[PROMOTE_10432_TARGET_JOB_ID].get("timeout-minutes")), SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459)


# The validation self-test step moved, within tests-system-python, from leg 7
# to leg 14: tests-system-python (7) took 27m03s of its 30 minutes (run
# 47921070076, budget-watch issue #10884), 19m09s in its shard and 7m42s in
# this step. Leg 14 took 9m50s in that run and ran only two #10432 steps,
# which moved to leg 7 so the self-test leg still takes no other moved step.
# Names, bodies, timeout and matrix unchanged; only job-index guards changed.
class MovedSystemPythonLegSeven10884StepsContractTest(unittest.TestCase):
	"""The validation self-test step runs on leg 14, and leg 7 runs leg 14's #10432 steps (#10884)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def system_python_steps(self) -> list[dict]:
		return self.jobs()[SYSTEM_PYTHON_10375_TARGET_JOB_ID]["steps"]

	def names_guarded_to(self, leg: int) -> list[str]:
		guard = f"strategy.job-index == {leg}"
		return [step.get("name") for step in self.system_python_steps() if str(step.get("if", "")) == guard]

	def test_selftest_step_is_owned_only_by_the_system_python_job_on_leg_14(self) -> None:
		owners = [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == VALIDATION_SELFTEST_STEP
		]
		self.assertEqual([job_id for job_id, _step in owners], [SYSTEM_PYTHON_10375_TARGET_JOB_ID])
		self.assertEqual(VALIDATION_SELFTEST_10884_TARGET_LEG, 14)
		# Name kept for history: since #11156 the step ran on leg 4, and since
		# #11233 it runs on leg 25.
		self.assertEqual(VALIDATION_SELFTEST_11156_TARGET_LEG, 4)
		self.assertEqual(VALIDATION_SELFTEST_11233_TARGET_LEG, 25)
		self.assertEqual(owners[0][1].get("if"), "strategy.job-index == 25")

	def test_leg_14_runs_only_the_selftest_step(self) -> None:
		# Name kept for history: since #11156 leg 14 runs leg 4's three moved
		# steps; since #11233 leg 25 runs only the self-test step.
		# Since #12287 leg 14 also runs heal part 2.
		self.assertEqual(
			sorted(self.names_guarded_to(VALIDATION_SELFTEST_10884_TARGET_LEG)),
			sorted([*SYSTEM_PYTHON_11156_SWAPPED_STEPS, HEAL_12287_PART2_STEP]),
		)
		self.assertEqual(self.names_guarded_to(VALIDATION_SELFTEST_11233_TARGET_LEG), [VALIDATION_SELFTEST_STEP])

	def test_leg_7_runs_exactly_the_two_swapped_steps(self) -> None:
		# Name kept for history: since #11417 leg 7 also runs the
		# review-pipeline plumbing step moved off leg 16.
		self.assertEqual(SYSTEM_PYTHON_10884_SOURCE_LEG, 7)
		self.assertEqual(
			sorted(self.names_guarded_to(SYSTEM_PYTHON_10884_SOURCE_LEG)),
			sorted([*PROMOTE_10432_10884_SWAPPED_STEPS, POLL_GROUP_ZERO_10695_PLUMBING_STEP]),
		)
		for name in PROMOTE_10432_10884_SWAPPED_STEPS:
			with self.subTest(step=name):
				self.assertEqual(MOVED_PROMOTE_10432_STEPS[name][0], SYSTEM_PYTHON_10884_SOURCE_LEG)

	def test_selftest_step_still_follows_the_shard_step(self) -> None:
		names = [step.get("name") for step in self.system_python_steps()]
		self.assertEqual(names.index(VALIDATION_SELFTEST_STEP), names.index(SYSTEM_PYTHON_10375_SHARD_STEP) + 1)

	def test_job_keeps_its_timeout_and_matrix(self) -> None:
		job = self.jobs()[SYSTEM_PYTHON_10375_TARGET_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(job.get("timeout-minutes")), 30)
		self.assertEqual(job["strategy"]["matrix"]["system-python-shard"], list(range(32)))

	def test_swapped_steps_still_name_their_modules(self) -> None:
		for name in PROMOTE_10432_10884_SWAPPED_STEPS:
			steps = [step for step in self.system_python_steps() if step.get("name") == name]
			self.assertEqual(len(steps), 1, name)
			for module in MOVED_PROMOTE_10432_STEPS[name][1]:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0]["run"])


# The validation self-test step moved, within tests-system-python, from leg 14
# to leg 4: tests-system-python (14) took 22m38s of its 30 minutes (run
# 48865693539, budget-watch issue #11156), 14m26s in its shard and 7m57s in
# this step. Leg 4 took 10m07s in that run (most headroom) and ran two #10432
# steps and the #10956 harness step, which moved to leg 14 so the self-test
# leg still takes no other moved step. Names, bodies, timeout and matrix
# unchanged; only job-index guards changed.
class MovedSystemPythonLegFourteen11156StepsContractTest(unittest.TestCase):
	"""The validation self-test step ran on leg 4, and leg 14 runs leg 4's moved steps (#11156).

	Since #11233 the self-test step runs on leg 25 (see
	MovedSystemPythonLegFour11233StepsContractTest).
	"""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def system_python_steps(self) -> list[dict]:
		return self.jobs()[SYSTEM_PYTHON_10375_TARGET_JOB_ID]["steps"]

	def names_guarded_to(self, leg: int) -> list[str]:
		guard = f"strategy.job-index == {leg}"
		return [step.get("name") for step in self.system_python_steps() if str(step.get("if", "")) == guard]

	def test_selftest_step_is_owned_only_by_the_system_python_job_on_leg_4(self) -> None:
		owners = [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == VALIDATION_SELFTEST_STEP
		]
		self.assertEqual([job_id for job_id, _step in owners], [SYSTEM_PYTHON_10375_TARGET_JOB_ID])
		self.assertEqual(VALIDATION_SELFTEST_11156_TARGET_LEG, 4)
		# Name kept for history: since #11233 the step runs on leg 25.
		self.assertEqual(owners[0][1].get("if"), "strategy.job-index == 25")
		self.assertNotEqual(owners[0][1].get("if"), "strategy.job-index == 4")
		self.assertNotEqual(owners[0][1].get("if"), f"strategy.job-index == {SYSTEM_PYTHON_11156_SOURCE_LEG}")

	def test_leg_4_runs_only_the_selftest_step(self) -> None:
		# Name kept for history: since #11233 leg 4 runs #11196's fast-fail
		# step and leg 25's two moved steps, and leg 25 runs only the
		# self-test step.
		self.assertEqual(
			sorted(self.names_guarded_to(VALIDATION_SELFTEST_11156_TARGET_LEG)),
			sorted([POLL_GROUP_ZERO_9214_FAST_FAIL_STEP, *SYSTEM_PYTHON_11233_SWAPPED_STEPS]),
		)
		self.assertEqual(self.names_guarded_to(VALIDATION_SELFTEST_11233_TARGET_LEG), [VALIDATION_SELFTEST_STEP])

	def test_leg_14_runs_exactly_the_swapped_steps(self) -> None:
		self.assertEqual(SYSTEM_PYTHON_11156_SOURCE_LEG, 14)
		# Since #12287 leg 14 also runs heal part 2
		# (HealPartTwoOnSystemPythonLeg12287ContractTest).
		self.assertEqual(
			sorted(self.names_guarded_to(SYSTEM_PYTHON_11156_SOURCE_LEG)),
			sorted([*SYSTEM_PYTHON_11156_SWAPPED_STEPS, HEAL_12287_PART2_STEP]),
		)
		for name in SYSTEM_PYTHON_11156_SWAPPED_STEPS:
			with self.subTest(step=name):
				if name == POLL_GROUP_FOUR_10956_HARNESS_STEP:
					self.assertEqual(MOVED_POLL_GROUP_FOUR_10956_STEPS[name][0], SYSTEM_PYTHON_11156_SOURCE_LEG)
				else:
					self.assertEqual(MOVED_PROMOTE_10432_STEPS[name][0], SYSTEM_PYTHON_11156_SOURCE_LEG)

	def test_selftest_step_still_follows_the_shard_step(self) -> None:
		names = [step.get("name") for step in self.system_python_steps()]
		self.assertEqual(names.index(VALIDATION_SELFTEST_STEP), names.index(SYSTEM_PYTHON_10375_SHARD_STEP) + 1)

	def test_job_keeps_its_timeout_and_matrix(self) -> None:
		job = self.jobs()[SYSTEM_PYTHON_10375_TARGET_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(job.get("timeout-minutes")), 30)
		self.assertEqual(job["strategy"]["matrix"]["system-python-shard"], list(range(32)))

	def test_swapped_steps_still_name_their_modules(self) -> None:
		for name in SYSTEM_PYTHON_11156_SWAPPED_STEPS:
			steps = [step for step in self.system_python_steps() if step.get("name") == name]
			self.assertEqual(len(steps), 1, name)
			if name == POLL_GROUP_FOUR_10956_HARNESS_STEP:
				modules = MOVED_POLL_GROUP_FOUR_10956_STEPS[name][1]
			else:
				modules = MOVED_PROMOTE_10432_STEPS[name][1]
			self.assertTrue(modules, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0]["run"])


# The validation self-test step moved, within tests-system-python, from leg 4
# to leg 25: tests-system-python (4) took 27m27s of its 30 minutes (run
# 49118218994, budget-watch issue #11233): shard 13m31s, this step 6m43s,
# offloaded poll tests 4m57s, fast-fail 2m00s. Leg 25 took 11m36s in that run
# (most headroom) and ran one #10432 step and one #10662 step, which moved to
# leg 4 so the self-test leg again takes no other moved step; this also clears
# the leg-4 collision with #11196's fast-fail step. Names, bodies, timeout and
# matrix unchanged; only job-index guards changed.
class MovedSystemPythonLegFour11233StepsContractTest(unittest.TestCase):
	"""The validation self-test step runs on leg 25, and leg 4 runs leg 25's moved steps (#11233)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def system_python_steps(self) -> list[dict]:
		return self.jobs()[SYSTEM_PYTHON_10375_TARGET_JOB_ID]["steps"]

	def names_guarded_to(self, leg: int) -> list[str]:
		guard = f"strategy.job-index == {leg}"
		return [step.get("name") for step in self.system_python_steps() if str(step.get("if", "")) == guard]

	def swapped_step_entry(self, name: str) -> tuple[int, tuple[str, ...]]:
		if name in MOVED_PROMOTE_10432_STEPS:
			return MOVED_PROMOTE_10432_STEPS[name]
		return MOVED_POLL_GROUP_THREE_10662_STEPS[name]

	def test_selftest_step_is_owned_only_by_the_system_python_job_on_leg_25(self) -> None:
		owners = [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == VALIDATION_SELFTEST_STEP
		]
		self.assertEqual([job_id for job_id, _step in owners], [SYSTEM_PYTHON_10375_TARGET_JOB_ID])
		self.assertEqual(VALIDATION_SELFTEST_11233_TARGET_LEG, 25)
		self.assertEqual(SYSTEM_PYTHON_11233_SOURCE_LEG, 4)
		self.assertEqual(owners[0][1].get("if"), "strategy.job-index == 25")
		self.assertNotEqual(owners[0][1].get("if"), f"strategy.job-index == {SYSTEM_PYTHON_11233_SOURCE_LEG}")

	def test_leg_25_runs_only_the_selftest_step(self) -> None:
		self.assertEqual(self.names_guarded_to(VALIDATION_SELFTEST_11233_TARGET_LEG), [VALIDATION_SELFTEST_STEP])

	def test_leg_4_runs_the_fast_fail_step_and_the_swapped_steps(self) -> None:
		self.assertEqual(
			sorted(self.names_guarded_to(SYSTEM_PYTHON_11233_SOURCE_LEG)),
			sorted([POLL_GROUP_ZERO_9214_FAST_FAIL_STEP, *SYSTEM_PYTHON_11233_SWAPPED_STEPS]),
		)
		self.assertIn(SYSTEM_PYTHON_11233_SWAPPED_STEPS[0], MOVED_PROMOTE_10432_STEPS)
		self.assertIn(SYSTEM_PYTHON_11233_SWAPPED_STEPS[1], MOVED_POLL_GROUP_THREE_10662_STEPS)
		for name in SYSTEM_PYTHON_11233_SWAPPED_STEPS:
			with self.subTest(step=name):
				self.assertEqual(self.swapped_step_entry(name)[0], SYSTEM_PYTHON_11233_SOURCE_LEG)

	def test_swapped_steps_still_name_their_modules(self) -> None:
		for name in SYSTEM_PYTHON_11233_SWAPPED_STEPS:
			steps = [step for step in self.system_python_steps() if step.get("name") == name]
			self.assertEqual(len(steps), 1, name)
			modules = self.swapped_step_entry(name)[1]
			self.assertTrue(modules, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0]["run"])

	def test_selftest_step_still_follows_the_shard_step(self) -> None:
		names = [step.get("name") for step in self.system_python_steps()]
		self.assertEqual(names.index(VALIDATION_SELFTEST_STEP), names.index(SYSTEM_PYTHON_10375_SHARD_STEP) + 1)

	def test_job_keeps_its_timeout_and_matrix(self) -> None:
		job = self.jobs()[SYSTEM_PYTHON_10375_TARGET_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(job.get("timeout-minutes")), 30)
		self.assertEqual(job["strategy"]["matrix"]["system-python-shard"], list(range(32)))

	def test_leg_25_is_no_offload_or_promote_cycle_leg(self) -> None:
		self.assertNotIn(VALIDATION_SELFTEST_11233_TARGET_LEG, POLL_OFFLOAD_11155_LEGS)
		promote_legs = {leg for leg, _modules in MOVED_PROMOTE_10894_STEPS.values() if leg is not None}
		self.assertNotIn(VALIDATION_SELFTEST_11233_TARGET_LEG, promote_legs)


# Steps moved out of orchestrate-poll group 1, which took 27m00s of its 30
# minutes on main (run 46550415136, budget-watch issue #10443): step name ->
# (target job id, target poll group or None outside the matrix, module paths
# its body names). The run's step timings could not be read, so the two
# largest group-1 steps by test and subprocess count were picked, an
# estimate, not a measurement. Each went to a different job so neither target
# takes both: the review-pipeline plumbing step to group 0 (16.1-19.9 minutes
# on green final CI runs, pinning only the fast-fail subset since #10375) and
# wiring guard part 1 to tests-heal-plan-and-validation (18m08s of its 30
# minutes, run 46343350862), where it ran before #9018. Names and bodies are
# unchanged.
POLL_GROUP_ONE_10443_SOURCE_GROUP = 1
POLL_GROUP_ONE_10443_HEAL_JOB_ID = "tests-heal-plan-and-validation"
POLL_GROUP_ONE_10443_SETUP_STEP = "Install Python CI dependencies"
MOVED_POLL_GROUP_ONE_10443_STEPS = {
	# "Review autofix review-pipeline plumbing contract test" went to group 0
	# here; #10695 moved it on to tests-system-python leg 16; see
	# MovedPollGroupZero10695StepsContractTest.
	# WIRING_PART1_STEP_NAME went to tests-heal-plan-and-validation here;
	# #10628 moved it on to tests-system-python leg 26; see
	# MovedHeal10628StepsContractTest and
	# WiringGuardPartOneShardingContractTest.
}
POLL_GROUP_ONE_10443_KEPT_STEPS = [
	"Judge Semble prefetch contract test",
	"Review Semble contract test",
	"Clarify sandbox base image pre-seed tests (#6985)",
	# "Check-failure triage workflow security tests" left group 1 for
	# tests-heal-plan-and-validation in #10523; see
	# MovedPollGroupOne10523StepsContractTest.
]


class MovedPollGroupOne10443StepsContractTest(unittest.TestCase):
	"""Group 1's two heaviest steps left it (#10443).

	The plumbing step went to group 0 and #10695 moved it on to
	tests-system-python leg 16. Wiring guard part 1 went to the heal job and
	#10628 moved it on to tests-system-python leg 26. Both have left this
	registry.
	"""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_each_step_is_owned_only_by_its_target_job(self) -> None:
		for name, (job_id, _group, _modules) in MOVED_POLL_GROUP_ONE_10443_STEPS.items():
			with self.subTest(step=name):
				self.assertEqual([owner for owner, _step in self.owning_steps(name)], [job_id])

	def test_each_step_has_the_guard_its_job_needs(self) -> None:
		last_group = poll_group_count() - 1
		for name, (job_id, group, _modules) in MOVED_POLL_GROUP_ONE_10443_STEPS.items():
			with self.subTest(step=name):
				steps = self.owning_steps(name)
				self.assertEqual(len(steps), 1, name)
				step = steps[0][1]
				if job_id == POLL_JOB_ID:
					self.assertIsNotNone(group)
					self.assertEqual(GROUP_PINNED_STEPS.get(name), group)
					# A guard naming a group the matrix does not run would skip
					# these tests silently.
					self.assertLess(group, poll_group_count(), "guard names a group the matrix does not run")
					self.assertNotEqual(group, last_group, "the last group's steps are locked by LAST_GROUP_PINNED_STEPS")
					self.assertEqual(step.get("if"), f"strategy.job-index == {group}")
				else:
					# The heal job has no matrix, so a group guard would never match.
					self.assertIsNone(group)
					self.assertNotIn(name, GROUP_PINNED_STEPS)
					self.assertNotIn("if", step)
					self.assertNotIn("strategy", self.jobs()[job_id])

	def test_no_moved_step_keeps_the_group_one_guard(self) -> None:
		source_guard = f"strategy.job-index == {POLL_GROUP_ONE_10443_SOURCE_GROUP}"
		for name, (_job_id, group, _modules) in MOVED_POLL_GROUP_ONE_10443_STEPS.items():
			with self.subTest(step=name):
				self.assertNotEqual(group, POLL_GROUP_ONE_10443_SOURCE_GROUP)
				self.assertNotEqual(GROUP_PINNED_STEPS.get(name), POLL_GROUP_ONE_10443_SOURCE_GROUP)
				for _owner, step in self.owning_steps(name):
					self.assertNotEqual(str(step.get("if", "")), source_guard)

	def test_moved_steps_go_to_different_targets(self) -> None:
		targets = [(job_id, group) for job_id, group, _modules in MOVED_POLL_GROUP_ONE_10443_STEPS.values()]
		self.assertEqual(len(targets), len(set(targets)), targets)

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_job_id, _group, modules) in MOVED_POLL_GROUP_ONE_10443_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			if name == WIRING_PART1_STEP_NAME:
				# Pinned by WiringGuardPartOneShardingContractTest instead.
				self.assertEqual(modules, ())
			else:
				self.assertTrue(modules, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_moved_steps_run_after_the_target_job_setup(self) -> None:
		for name, (job_id, _group, _modules) in MOVED_POLL_GROUP_ONE_10443_STEPS.items():
			names = [step.get("name") for step in self.jobs()[job_id]["steps"]]
			with self.subTest(step=name):
				self.assertIn(POLL_GROUP_ONE_10443_SETUP_STEP, names, job_id)
				self.assertIn(name, names)
				self.assertLess(names.index(POLL_GROUP_ONE_10443_SETUP_STEP), names.index(name))

	def test_group_one_guards_only_the_kept_steps(self) -> None:
		source_guard = f"strategy.job-index == {POLL_GROUP_ONE_10443_SOURCE_GROUP}"
		group_one_guarded = [
			step.get("name")
			for step in self.jobs()[POLL_JOB_ID]["steps"]
			if str(step.get("if", "")) == source_guard
		]
		self.assertEqual(group_one_guarded, POLL_GROUP_ONE_10443_KEPT_STEPS)

	def test_jobs_keep_their_budgets_and_matrix(self) -> None:
		jobs = self.jobs()
		self.assertEqual(hosted_timeout_minutes(jobs[POLL_JOB_ID].get("timeout-minutes")), 30)
		self.assertEqual(jobs[POLL_JOB_ID]["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])
		self.assertEqual(hosted_timeout_minutes(jobs[POLL_GROUP_ONE_10443_HEAL_JOB_ID].get("timeout-minutes")), 30)


# Step moved out of orchestrate-poll group 1, which took 27m58s of its 30
# minutes on main (run 46802743922, budget-watch issue #10523). This time the
# step timings were measured: the poll slice took 18m16s, this step 2m49s,
# the Judge Semble step 0m24s. The run predates #10443, which had already
# moved the plumbing step (3m31s) and wiring guard part 1 (2m41s) out of
# group 1, so this move keeps group 1 clear of budget-watch's 22m30s warning
# line. The step went to tests-heal-plan-and-validation (11m55s of its 30
# minutes in that run, the most headroom), whose setup matches the poll
# job's (Python 3.12 and the same pip install), right after wiring guard
# part 1. That job has no matrix, so the group guard is dropped. Name and
# body are unchanged.
POLL_GROUP_ONE_10523_SOURCE_GROUP = 1
# #10628 moved the step on, with wiring guard part 1 right before it, to
# tests-system-python leg 27 (see MovedHeal10628StepsContractTest).
POLL_GROUP_ONE_10523_TARGET_JOB_ID = "tests-system-python"
POLL_GROUP_ONE_10523_TARGET_LEG = 27
POLL_GROUP_ONE_10523_SETUP_STEP = "Install Python CI dependencies"
POLL_GROUP_ONE_10523_STEP_NAME = "Check-failure triage workflow security tests"
POLL_GROUP_ONE_10523_MODULES = (
	"tests/test_check_failure_triage_workflow_security.py",
	"tests/test_clarify_isolated_run.py",
	"tests/test_check_failure_triage_post_stage.py",
	"tests/test_check_failure_triage_transient_rerun.py",
	"tests/test_check_failure_triage_owned_failures.py",
)
POLL_GROUP_ONE_10523_KEPT_STEPS = [
	"Judge Semble prefetch contract test",
	"Review Semble contract test",
	"Clarify sandbox base image pre-seed tests (#6985)",
]


class MovedPollGroupOne10523StepsContractTest(unittest.TestCase):
	"""The check-failure triage step runs once (#10523).

	#10523 moved it, unguarded, to the heal job; #10628 moved it on to
	tests-system-python, guarded to leg 27.
	"""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_step_is_owned_only_by_the_heal_job(self) -> None:
		# The name predates #10628; the owner is now tests-system-python.
		owners = [owner for owner, _step in self.owning_steps(POLL_GROUP_ONE_10523_STEP_NAME)]
		self.assertEqual(owners, [POLL_GROUP_ONE_10523_TARGET_JOB_ID])

	def test_step_is_guarded_to_its_leg(self) -> None:
		# Since #10628 the step runs in the tests-system-python matrix: a
		# missing guard would run these security tests on all 32 legs, a
		# leftover or wrong one on none while CI stays green.
		self.assertNotIn(POLL_GROUP_ONE_10523_STEP_NAME, GROUP_PINNED_STEPS)
		shards = self.jobs()[POLL_GROUP_ONE_10523_TARGET_JOB_ID]["strategy"]["matrix"]["system-python-shard"]
		self.assertIn(POLL_GROUP_ONE_10523_TARGET_LEG, shards)
		steps = self.owning_steps(POLL_GROUP_ONE_10523_STEP_NAME)
		self.assertEqual(len(steps), 1)
		self.assertEqual(steps[0][1].get("if"), f"strategy.job-index == {POLL_GROUP_ONE_10523_TARGET_LEG}")

	def test_step_still_names_its_modules(self) -> None:
		steps = self.owning_steps(POLL_GROUP_ONE_10523_STEP_NAME)
		self.assertEqual(len(steps), 1)
		for module in POLL_GROUP_ONE_10523_MODULES:
			with self.subTest(module=module):
				self.assertTrue((REPO_ROOT / module).is_file(), module)
				self.assertIn(module, steps[0][1]["run"])

	def test_step_runs_after_the_heal_job_setup(self) -> None:
		names = [step.get("name") for step in self.jobs()[POLL_GROUP_ONE_10523_TARGET_JOB_ID]["steps"]]
		self.assertIn(POLL_GROUP_ONE_10523_SETUP_STEP, names)
		self.assertIn(POLL_GROUP_ONE_10523_STEP_NAME, names)
		self.assertLess(names.index(POLL_GROUP_ONE_10523_SETUP_STEP), names.index(POLL_GROUP_ONE_10523_STEP_NAME))

	def test_step_follows_wiring_guard_part_one(self) -> None:
		names = [step.get("name") for step in self.jobs()[POLL_GROUP_ONE_10523_TARGET_JOB_ID]["steps"]]
		self.assertIn(WIRING_PART1_STEP_NAME, names)
		self.assertEqual(names.index(POLL_GROUP_ONE_10523_STEP_NAME), names.index(WIRING_PART1_STEP_NAME) + 1)

	def test_group_one_guards_only_the_kept_steps(self) -> None:
		source_guard = f"strategy.job-index == {POLL_GROUP_ONE_10523_SOURCE_GROUP}"
		group_one_guarded = [
			step.get("name")
			for step in self.jobs()[POLL_JOB_ID]["steps"]
			if str(step.get("if", "")) == source_guard
		]
		self.assertEqual(group_one_guarded, POLL_GROUP_ONE_10523_KEPT_STEPS)
		self.assertEqual(
			[name for name, group in GROUP_PINNED_STEPS.items() if group == POLL_GROUP_ONE_10523_SOURCE_GROUP],
			POLL_GROUP_ONE_10523_KEPT_STEPS,
		)

	def test_jobs_keep_their_budgets_and_matrix(self) -> None:
		jobs = self.jobs()
		self.assertEqual(hosted_timeout_minutes(jobs[POLL_JOB_ID].get("timeout-minutes")), 30)
		self.assertEqual(jobs[POLL_JOB_ID]["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])
		self.assertEqual(hosted_timeout_minutes(jobs[POLL_GROUP_ONE_10523_TARGET_JOB_ID].get("timeout-minutes")), 30)


# Steps moved out of orchestrate-poll group 2, which took 27m35s of its 30
# minutes on main (run 47029212257, budget-watch issue #10587): step name ->
# (tests-system-python leg, module paths its body names). That run's step
# timings were read: merge-train 4m14s, validation bootstrap 1m58s,
# post-Codex recovery 0m42s and workflow log analysis 0m22s. The group's
# poll slice (19m33s) stays, because every group runs its own share of it.
# Each step goes to its own leg, next to that leg's one #10432 step, so the
# slowest shard (17.0 minutes, #10459) plus merge-train stays under the
# 30-minute limit. Names and bodies are unchanged; only the guard changed.
POLL_GROUP_TWO_10587_SOURCE_GROUP = 2
POLL_GROUP_TWO_10587_TARGET_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
POLL_GROUP_TWO_10587_SETUP_STEP = "Install Python CI dependencies"
POLL_GROUP_TWO_10587_SHARD_STEP = "System-Python test shard"
# A leg carries at most its #10432 step and one step moved here.
POLL_GROUP_TWO_10587_MAX_GUARDED_STEPS_PER_LEG = 2
WORKFLOW_LOG_ANALYSIS_10587_MODULES = (
	"tests/test_workflow_retro.py",
	"tests/test_workflow_log_analysis_failure_contract.py",
	"tests/test_stage_workflow_log_bundle.py",
	"tests/test_check_workflow_analysis_report.py",
	"tests/test_workflow_log_analysis_purge_safety.py",
	"tests/test_workflow_log_analysis_since_last_report.py",
)
# Dict order is the steps' order in ci.yml.
MOVED_POLL_GROUP_TWO_10587_STEPS: dict[str, tuple[int, tuple[str, ...]]] = {
	"Validation bootstrap and family direct-run tests": (
		21,
		MOVED_STATIC_8394_STEPS["Validation bootstrap and family direct-run tests"][1],
	),
	MERGE_TRAIN_STEP_NAME: (
		MERGE_TRAIN_SYSTEM_PYTHON_LEG,
		(*MERGE_TRAIN_9496_MODULES, "tests/test_comment_signature.py"),
	),
	"Workflow log analysis contract tests": (
		30,
		WORKFLOW_LOG_ANALYSIS_10587_MODULES,
	),
	"Implement post-Codex recovery unit tests": (
		18,
		MOVED_STATIC_8394_STEPS["Implement post-Codex recovery unit tests"][1],
	),
}
# Group 2's pinned steps after #10587, in ci.yml order.
POLL_GROUP_TWO_10587_KEPT_STEPS = [
	"Prebuilt sandbox image tests",
	"Review sandbox image build retry tests",
	"Tracking issue comment cap tests",
]


def poll_group_two_10587_guard(name: str) -> str | None:
	"""The one-leg guard a step moved in #10587 carries, or None for any other step."""
	entry = MOVED_POLL_GROUP_TWO_10587_STEPS.get(name)
	if entry is None:
		return None
	return f"strategy.job-index == {entry[0]}"


class MovedPollGroupTwo10587StepsContractTest(unittest.TestCase):
	"""Group 2's four pinned test steps run once, each on one tests-system-python leg (#10587)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_registry_covers_the_four_moved_steps(self) -> None:
		self.assertEqual(len(MOVED_POLL_GROUP_TWO_10587_STEPS), 4)
		self.assertEqual(MOVED_POLL_GROUP_TWO_10587_STEPS[MERGE_TRAIN_STEP_NAME][0], MERGE_TRAIN_SYSTEM_PYTHON_LEG)

	def test_each_step_is_owned_only_by_the_system_python_job(self) -> None:
		for name in MOVED_POLL_GROUP_TWO_10587_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[POLL_GROUP_TWO_10587_TARGET_JOB_ID],
				)

	def test_each_step_is_guarded_to_its_leg(self) -> None:
		# A leftover poll-group guard, or none, would run the step on the
		# wrong legs or on all 32; the exact guard keeps it to one run.
		for name, (leg, _modules) in MOVED_POLL_GROUP_TWO_10587_STEPS.items():
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				self.assertIsNone(promote_10432_guard(name))
				steps = self.owning_steps(name)
				self.assertEqual(len(steps), 1)
				self.assertEqual(steps[0][1].get("if"), f"strategy.job-index == {leg}")
				self.assertEqual(steps[0][1].get("if"), poll_group_two_10587_guard(name))

	def test_legs_are_distinct_and_in_the_matrix(self) -> None:
		job = self.jobs()[POLL_GROUP_TWO_10587_TARGET_JOB_ID]
		shards = job["strategy"]["matrix"]["system-python-shard"]
		# The leg that runs the validation self-test step takes no moved step;
		# read it from that step's guard so a later move of the step is tracked.
		selftest_steps = [step for step in job["steps"] if step.get("name") == VALIDATION_SELFTEST_STEP]
		self.assertEqual(len(selftest_steps), 1)
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(selftest_steps[0].get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		selftest_leg = int(selftest_match.group(1))
		legs = [leg for leg, _modules in MOVED_POLL_GROUP_TWO_10587_STEPS.values()]
		self.assertEqual(len(legs), len(set(legs)), legs)
		for name, (leg, _modules) in MOVED_POLL_GROUP_TWO_10587_STEPS.items():
			with self.subTest(step=name):
				# A guard naming a leg the matrix does not run would skip the step silently.
				self.assertIn(leg, shards)
				self.assertNotEqual(leg, selftest_leg, "that leg runs the validation self-test step (#10413)")
				guarded = [step.get("name") for step in job["steps"] if str(step.get("if", "")) == f"strategy.job-index == {leg}"]
				self.assertLessEqual(len(guarded), POLL_GROUP_TWO_10587_MAX_GUARDED_STEPS_PER_LEG, guarded)

	def test_moved_steps_run_after_the_setup_and_shard_steps(self) -> None:
		names = [step.get("name") for step in self.jobs()[POLL_GROUP_TWO_10587_TARGET_JOB_ID]["steps"]]
		self.assertIn(POLL_GROUP_TWO_10587_SETUP_STEP, names)
		self.assertIn(POLL_GROUP_TWO_10587_SHARD_STEP, names)
		for name in MOVED_POLL_GROUP_TWO_10587_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(names.index(POLL_GROUP_TWO_10587_SETUP_STEP), names.index(name))
				self.assertLess(names.index(POLL_GROUP_TWO_10587_SHARD_STEP), names.index(name))

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_leg, modules) in MOVED_POLL_GROUP_TWO_10587_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			self.assertTrue(modules, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_each_step_uses_no_setup_python(self) -> None:
		for name in MOVED_POLL_GROUP_TWO_10587_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					self.assertNotIn("uses", step)

	def test_moved_steps_left_the_poll_job(self) -> None:
		poll_names = {step.get("name") for step in self.jobs()[POLL_JOB_ID]["steps"]}
		for name in MOVED_POLL_GROUP_TWO_10587_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, poll_names)

	def test_group_two_guards_only_the_kept_steps(self) -> None:
		source_guard = f"strategy.job-index == {POLL_GROUP_TWO_10587_SOURCE_GROUP}"
		group_two_guarded = [
			step.get("name")
			for step in self.jobs()[POLL_JOB_ID]["steps"]
			if str(step.get("if", "")) == source_guard
		]
		# POLL_GROUP_TWO_10587_KEPT_STEPS stays as the #10587 record; #11181
		# moved all three kept steps out of the matrix.
		still_kept = [name for name in POLL_GROUP_TWO_10587_KEPT_STEPS if name not in MOVED_POLL_GROUP_TWO_11181_STEPS]
		# #11763 added heal part 2 to group 2 on purpose; #12287 moved it to
		# tests-system-python leg 14, so no heal part is guarded to group 2 now.
		self.assertEqual(group_two_guarded, still_kept + heal_11763_parts_in_group(POLL_GROUP_TWO_10587_SOURCE_GROUP))
		self.assertEqual(
			[name for name, group in GROUP_PINNED_STEPS.items() if group == POLL_GROUP_TWO_10587_SOURCE_GROUP],
			still_kept + heal_11763_parts_in_group(POLL_GROUP_TWO_10587_SOURCE_GROUP),
		)

	def test_jobs_keep_their_budgets_and_matrices(self) -> None:
		jobs = self.jobs()
		self.assertEqual(hosted_timeout_minutes(jobs[POLL_JOB_ID].get("timeout-minutes")), POLL_JOB_TIMEOUT_MINUTES)
		self.assertEqual(jobs[POLL_JOB_ID]["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])
		target = jobs[POLL_GROUP_TWO_10587_TARGET_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(target.get("timeout-minutes")), SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459)
		self.assertGreaterEqual(len(target["strategy"]["matrix"]["system-python-shard"]), SYSTEM_PYTHON_10375_MIN_SHARDS)


# Steps moved out of tests-heal-plan-and-validation, which took 27m03s of its 30
# minutes on main (run 47246302266, budget-watch issue #10628): step name ->
# (tests-system-python leg, module paths its body names). That run's step
# timings were read: the heal step 18m53s, wiring guard part 1 3m38s,
# check-failure triage 2m49s and alert inbox 1m17s. The heal step stays: it
# cannot move whole (#7387). Each moved step goes to its own leg, next to that
# leg's one #10432 step, and runs after the leg's shard (slowest measured 17.0
# minutes, #10459). Names and bodies are unchanged; only the guard is new.
HEAL_10628_SOURCE_JOB_ID = "tests-heal-plan-and-validation"
HEAL_10628_TARGET_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
HEAL_10628_SETUP_STEP = "Install Python CI dependencies"
HEAL_10628_SHARD_STEP = "System-Python test shard"
HEAL_10628_KEPT_STEP = "Workflow failure heal contract and driver tests"
# A leg carries at most its #10432 step and one step moved here.
HEAL_10628_MAX_GUARDED_STEPS_PER_LEG = 2
ALERT_INBOX_10628_STEP_NAME = "Alert inbox capture and store tests"
ALERT_INBOX_10628_MODULES = (
	"tests/test_tg_helpers_alert_inbox.py",
	"tests/test_alert_inbox_store.py",
	"tests/test_alert_triage.py",
	"tests/test_alert_triage_route.py",
	"tests/test_workflow_failure_heal_alert_triage_kind.py",
	"tests/test_alert_triage_watchdog.py",
	"tests/test_alert_triage_fleet.py",
)
# Dict order is the steps' order in ci.yml.
MOVED_HEAL_10628_STEPS: dict[str, tuple[int, tuple[str, ...]]] = {
	WIRING_PART1_STEP_NAME: (WIRING_PART1_SYSTEM_PYTHON_LEG, WIRING_PART1_MODULES),
	POLL_GROUP_ONE_10523_STEP_NAME: (POLL_GROUP_ONE_10523_TARGET_LEG, POLL_GROUP_ONE_10523_MODULES),
	ALERT_INBOX_10628_STEP_NAME: (29, ALERT_INBOX_10628_MODULES),
}


def heal_10628_guard(name: str) -> str | None:
	"""The one-leg guard a step moved in #10628 carries, or None for any other step."""
	entry = MOVED_HEAL_10628_STEPS.get(name)
	if entry is None:
		return None
	return f"strategy.job-index == {entry[0]}"


class MovedHeal10628StepsContractTest(unittest.TestCase):
	"""Three heal-job steps run once, each on one tests-system-python leg (#10628)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_registry_covers_the_three_moved_steps(self) -> None:
		self.assertEqual(len(MOVED_HEAL_10628_STEPS), 3)
		self.assertNotIn(HEAL_10628_KEPT_STEP, MOVED_HEAL_10628_STEPS)

	def test_each_step_is_owned_only_by_the_system_python_job(self) -> None:
		for name in MOVED_HEAL_10628_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[HEAL_10628_TARGET_JOB_ID],
				)

	def test_each_step_is_guarded_to_its_leg(self) -> None:
		# A missing guard would run the step on all 32 legs, a wrong one on
		# none while CI stays green; the exact guard keeps it to one run.
		for name, (leg, _modules) in MOVED_HEAL_10628_STEPS.items():
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				self.assertIsNone(promote_10432_guard(name))
				self.assertIsNone(poll_group_two_10587_guard(name))
				steps = self.owning_steps(name)
				self.assertEqual(len(steps), 1)
				self.assertEqual(steps[0][1].get("if"), f"strategy.job-index == {leg}")
				self.assertEqual(steps[0][1].get("if"), heal_10628_guard(name))

	def test_legs_are_distinct_and_in_the_matrix(self) -> None:
		job = self.jobs()[HEAL_10628_TARGET_JOB_ID]
		shards = job["strategy"]["matrix"]["system-python-shard"]
		# The leg that runs the validation self-test step takes no moved step;
		# read it from that step's guard so a later move of the step is tracked.
		selftest_steps = [step for step in job["steps"] if step.get("name") == VALIDATION_SELFTEST_STEP]
		self.assertEqual(len(selftest_steps), 1)
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(selftest_steps[0].get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		selftest_leg = int(selftest_match.group(1))
		legs = [leg for leg, _modules in MOVED_HEAL_10628_STEPS.values()]
		self.assertEqual(len(legs), len(set(legs)), legs)
		for name, (leg, _modules) in MOVED_HEAL_10628_STEPS.items():
			with self.subTest(step=name):
				# A guard naming a leg the matrix does not run would skip the step silently.
				self.assertIn(leg, shards)
				self.assertNotEqual(leg, selftest_leg, "that leg runs the validation self-test step (#10413)")
				guarded = [step.get("name") for step in job["steps"] if str(step.get("if", "")) == f"strategy.job-index == {leg}"]
				self.assertLessEqual(len(guarded), HEAL_10628_MAX_GUARDED_STEPS_PER_LEG, guarded)

	def test_moved_steps_run_after_the_setup_and_shard_steps(self) -> None:
		names = [step.get("name") for step in self.jobs()[HEAL_10628_TARGET_JOB_ID]["steps"]]
		self.assertIn(HEAL_10628_SETUP_STEP, names)
		self.assertIn(HEAL_10628_SHARD_STEP, names)
		for name in MOVED_HEAL_10628_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(names.index(HEAL_10628_SETUP_STEP), names.index(name))
				self.assertLess(names.index(HEAL_10628_SHARD_STEP), names.index(name))

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_leg, modules) in MOVED_HEAL_10628_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			self.assertTrue(modules, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_each_step_uses_no_action(self) -> None:
		for name in MOVED_HEAL_10628_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					self.assertNotIn("uses", step)

	def test_moved_steps_left_the_source_job(self) -> None:
		source_names = {step.get("name") for step in self.jobs()[HEAL_10628_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_HEAL_10628_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, source_names)

	def test_source_job_keeps_the_heal_step_and_no_matrix(self) -> None:
		source = self.jobs()[HEAL_10628_SOURCE_JOB_ID]
		self.assertIn(HEAL_10628_KEPT_STEP, [step.get("name") for step in source["steps"]])
		self.assertNotIn("strategy", source)

	def test_jobs_keep_their_budgets(self) -> None:
		jobs = self.jobs()
		self.assertEqual(hosted_timeout_minutes(jobs[HEAL_10628_SOURCE_JOB_ID].get("timeout-minutes")), 30)
		self.assertEqual(hosted_timeout_minutes(jobs[HEAL_10628_TARGET_JOB_ID].get("timeout-minutes")), SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459)
		self.assertEqual(SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459, 30)


# Steps moved out of orchestrate-poll group 3, which took 27m50s of its 30
# minutes on main (run 47316818387, budget-watch issue #10662): step name ->
# (tests-system-python leg, module paths its body names). That run's step
# timings were read: the group's poll slice 20m14s, the single-file module
# step 2m31s, orchestrate lib 1m35s, isolated agent 1m04s and review
# conflict-resolve sandbox-only 0m42s; the other five steps were faster. The
# poll slice stays, because every group runs its own share of it. All nine
# group-3 steps move, one per leg, the heaviest to the legs with the most
# headroom in that run, none to a #10587 or #10628 leg or to the validation
# self-test leg. Names and bodies are unchanged; only the guard changed.
POLL_GROUP_THREE_10662_SOURCE_GROUP = 3
POLL_GROUP_THREE_10662_TARGET_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
POLL_GROUP_THREE_10662_SETUP_STEP = "Install Python CI dependencies"
POLL_GROUP_THREE_10662_SHARD_STEP = "System-Python test shard"
# A leg carries at most its #10432 steps (one or two) and one step moved here.
POLL_GROUP_THREE_10662_MAX_GUARDED_STEPS_PER_LEG = 3
# Dict order is the steps' order in ci.yml.
MOVED_POLL_GROUP_THREE_10662_STEPS: dict[str, tuple[int, tuple[str, ...]]] = {
	"Isolated agent container tests (codex_isolated_exec.sh)": (
		10,
		MOVED_POLL_GROUP_TWO_10320_STEPS["Isolated agent container tests (codex_isolated_exec.sh)"][1],
	),
	SINGLE_FILE_MODULES_STEP: (3, SINGLE_FILE_MODULES),
	"Review autofix step-script contract and workflow file size guard tests": (
		0,
		(
			*MOVED_PROMOTE_10248_STEPS["Review autofix step-script contract and workflow file size guard tests"],
			"tests/test_runner_image_pin_contract.py",
		),
	),
	"Review autofix retired Claude-fixer hand-off and validate target_ref contract tests": (
		24,
		MOVED_PROMOTE_10248_STEPS["Review autofix retired Claude-fixer hand-off and validate target_ref contract tests"],
	),
	"Standalone clarify auto-decide tests (port P3)": (
		1,
		MOVED_HOOKS_JOB_STEPS["Standalone clarify auto-decide tests (port P3)"][1],
	),
	"Review conflict-resolve sandbox-only tests": (
		4,
		MOVED_PROMOTE_9363_STEPS["Review conflict-resolve sandbox-only tests"][1],
	),
	"Review conflict-resolve retry-prelude rendering contract test": (
		12,
		MOVED_PROMOTE_9363_STEPS["Review conflict-resolve retry-prelude rendering contract test"][1],
	),
	"Review-blocked judge security-pass helper tests": (
		13,
		MOVED_PROMOTE_9363_STEPS["Review-blocked judge security-pass helper tests"][1],
	),
	"Orchestrate lib unit tests": (
		2,
		MOVED_RELEASE_10182_STEPS["Orchestrate lib unit tests"][1],
	),
}


def poll_group_three_10662_guard(name: str) -> str | None:
	"""The one-leg guard a step moved in #10662 carries, or None for any other step."""
	entry = MOVED_POLL_GROUP_THREE_10662_STEPS.get(name)
	if entry is None:
		return None
	return f"strategy.job-index == {entry[0]}"


def poll_group_three_10662_owner(name: str) -> str:
	"""The job that owns a step once pinned to orchestrate-poll group 3 (#10662)."""
	if name in MOVED_POLL_GROUP_THREE_10662_STEPS:
		return POLL_GROUP_THREE_10662_TARGET_JOB_ID
	return POLL_JOB_ID


class MovedPollGroupThree10662StepsContractTest(unittest.TestCase):
	"""Group 3's nine pinned test steps run once, each on one tests-system-python leg (#10662)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_registry_covers_the_nine_moved_steps(self) -> None:
		self.assertEqual(len(MOVED_POLL_GROUP_THREE_10662_STEPS), 9)
		self.assertEqual(MOVED_POLL_GROUP_THREE_10662_STEPS[SINGLE_FILE_MODULES_STEP][1], SINGLE_FILE_MODULES)

	def test_each_step_is_owned_only_by_the_system_python_job(self) -> None:
		for name in MOVED_POLL_GROUP_THREE_10662_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[POLL_GROUP_THREE_10662_TARGET_JOB_ID],
				)
				self.assertEqual(poll_group_three_10662_owner(name), POLL_GROUP_THREE_10662_TARGET_JOB_ID)

	def test_each_step_is_guarded_to_its_leg(self) -> None:
		# A leftover poll-group guard, or none, would run the step on the
		# wrong leg or on all 32; the exact guard keeps it to one run.
		for name, (leg, _modules) in MOVED_POLL_GROUP_THREE_10662_STEPS.items():
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				self.assertIsNone(promote_10432_guard(name))
				self.assertIsNone(poll_group_two_10587_guard(name))
				self.assertIsNone(heal_10628_guard(name))
				steps = self.owning_steps(name)
				self.assertEqual(len(steps), 1)
				self.assertEqual(steps[0][1].get("if"), f"strategy.job-index == {leg}")
				self.assertEqual(steps[0][1].get("if"), poll_group_three_10662_guard(name))

	def test_legs_are_distinct_and_in_the_matrix(self) -> None:
		job = self.jobs()[POLL_GROUP_THREE_10662_TARGET_JOB_ID]
		shards = job["strategy"]["matrix"]["system-python-shard"]
		# The leg that runs the validation self-test step takes no moved step;
		# read it from that step's guard so a later move of the step is tracked.
		selftest_steps = [step for step in job["steps"] if step.get("name") == VALIDATION_SELFTEST_STEP]
		self.assertEqual(len(selftest_steps), 1)
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(selftest_steps[0].get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		selftest_leg = int(selftest_match.group(1))
		earlier_legs = {
			leg
			for leg, _modules in (*MOVED_POLL_GROUP_TWO_10587_STEPS.values(), *MOVED_HEAL_10628_STEPS.values())
		}
		legs = [leg for leg, _modules in MOVED_POLL_GROUP_THREE_10662_STEPS.values()]
		self.assertEqual(len(legs), len(set(legs)), legs)
		for name, (leg, _modules) in MOVED_POLL_GROUP_THREE_10662_STEPS.items():
			with self.subTest(step=name):
				# A guard naming a leg the matrix does not run would skip the step silently.
				self.assertIn(leg, shards)
				self.assertNotEqual(leg, selftest_leg, "that leg runs the validation self-test step (#10413)")
				self.assertNotIn(leg, earlier_legs, "that leg already took a #10587 or #10628 step")
				guarded = [step.get("name") for step in job["steps"] if str(step.get("if", "")) == f"strategy.job-index == {leg}"]
				# A step #11181 or #12096 added to the leg counts against that
				# move's own cap (MovedPollGroupTwo11181StepsContractTest,
				# MovedHooks12096StepsContractTest), not this one.
				own_guarded = [
					guarded_name
					for guarded_name in guarded
					if guarded_name not in MOVED_POLL_GROUP_TWO_11181_STEPS and guarded_name not in MOVED_HOOKS_12096_STEPS
				]
				self.assertLessEqual(len(own_guarded), POLL_GROUP_THREE_10662_MAX_GUARDED_STEPS_PER_LEG, guarded)

	def test_moved_steps_run_after_the_setup_and_shard_steps_in_order(self) -> None:
		names = [step.get("name") for step in self.jobs()[POLL_GROUP_THREE_10662_TARGET_JOB_ID]["steps"]]
		self.assertIn(POLL_GROUP_THREE_10662_SETUP_STEP, names)
		self.assertIn(POLL_GROUP_THREE_10662_SHARD_STEP, names)
		positions = []
		for name in MOVED_POLL_GROUP_THREE_10662_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(names.index(POLL_GROUP_THREE_10662_SETUP_STEP), names.index(name))
				self.assertLess(names.index(POLL_GROUP_THREE_10662_SHARD_STEP), names.index(name))
				positions.append(names.index(name))
		self.assertEqual(positions, sorted(positions), "the moved steps keep their old order")

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_leg, modules) in MOVED_POLL_GROUP_THREE_10662_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			self.assertTrue(modules, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_each_step_uses_no_action(self) -> None:
		for name in MOVED_POLL_GROUP_THREE_10662_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					self.assertNotIn("uses", step)

	def test_moved_steps_left_the_poll_job(self) -> None:
		poll_names = {step.get("name") for step in self.jobs()[POLL_JOB_ID]["steps"]}
		for name in MOVED_POLL_GROUP_THREE_10662_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, poll_names)

	def test_group_three_guards_no_step(self) -> None:
		source_guard = f"strategy.job-index == {POLL_GROUP_THREE_10662_SOURCE_GROUP}"
		group_three_guarded = [
			step.get("name")
			for step in self.jobs()[POLL_JOB_ID]["steps"]
			if str(step.get("if", "")) == source_guard
		]
		self.assertEqual(group_three_guarded, [])
		self.assertEqual(
			[name for name, group in GROUP_PINNED_STEPS.items() if group == POLL_GROUP_THREE_10662_SOURCE_GROUP],
			[],
		)
		self.assertEqual(POLL_GROUP_THREE_8472_REMAINING_STEPS, set())

	def test_jobs_keep_their_budgets_and_matrices(self) -> None:
		jobs = self.jobs()
		self.assertEqual(hosted_timeout_minutes(jobs[POLL_JOB_ID].get("timeout-minutes")), POLL_JOB_TIMEOUT_MINUTES)
		self.assertEqual(jobs[POLL_JOB_ID]["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])
		target = jobs[POLL_GROUP_THREE_10662_TARGET_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(target.get("timeout-minutes")), SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459)
		self.assertGreaterEqual(len(target["strategy"]["matrix"]["system-python-shard"]), SYSTEM_PYTHON_10375_MIN_SHARDS)


# Steps moved out of tests-release-and-log-analysis, which took 15m24s of its
# 20 minutes on main (run 47455364938, budget-watch issue #10703): step name ->
# (tests-system-python leg, module paths its body names). That run's step
# timings were read: review-blocked budget 3m20s, Claude engine 2m43s,
# single-issue security pass 1m44s, CI wiring guard part 2 1m32s and
# activation verification 1m07s. Each moves to its own leg, the heaviest to
# the legs with the most headroom in that run, each leg carrying one guarded
# step before; none goes to a #10587, #10628 or #10662 leg or to the
# validation self-test leg. Names and bodies are unchanged; only the one-leg
# guard was added.
RELEASE_10703_SOURCE_JOB_ID = "tests-release-and-log-analysis"
RELEASE_10703_TARGET_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
RELEASE_10703_SETUP_STEP = "Install Python CI dependencies"
RELEASE_10703_SHARD_STEP = "System-Python test shard"
# A leg carries at most its one earlier guarded step and one step moved here.
RELEASE_10703_MAX_GUARDED_STEPS_PER_LEG = 2
RELEASE_10703_SOURCE_TIMEOUT_MINUTES = 20
RELEASE_10703_BUDGET_STEP = "Test-and-mark-stable review-blocked budget contract tests"
RELEASE_10703_CLAUDE_STEP = "Claude engine selection and claude_run tests"
RELEASE_10703_SECURITY_STEP = "Single-issue security pass tests (port P1)"
RELEASE_10703_ACTIVATION_STEP = "Activation verification tests (port P4)"
# Budget-watch issue #12224: tests-system-python (19) took 26m27s of its 30
# minutes in run 52032081944 (shard 13m20s, offloaded poll tests 6m09s, the
# activation step 5m49s). The activation step moved, name and body unchanged,
# to leg 5 (8m53s in that run, 21m07s of headroom).
SYSTEM_PYTHON_12224_SOURCE_LEG = 19
SYSTEM_PYTHON_12224_TARGET_LEG = 5
# Dict order is the steps' order in ci.yml.
MOVED_RELEASE_10703_STEPS: dict[str, tuple[int, tuple[str, ...]]] = {
	RELEASE_10703_BUDGET_STEP: (
		20,
		("tests/test_test_and_mark_stable_review_blocked_budget.py",),
	),
	RELEASE_10703_CLAUDE_STEP: (23, MOVED_HOOKS_TO_RELEASE_STEPS[RELEASE_10703_CLAUDE_STEP]),
	RELEASE_10703_SECURITY_STEP: (17, MOVED_HOOKS_TO_RELEASE_STEPS[RELEASE_10703_SECURITY_STEP]),
	# leg 5 since #12224 (was 19)
	RELEASE_10703_ACTIVATION_STEP: (
		SYSTEM_PYTHON_12224_TARGET_LEG,
		MOVED_HEAL_TO_RELEASE_STEPS[RELEASE_10703_ACTIVATION_STEP],
	),
	WIRING_PART2_STEP_NAME: (22, POLL_GROUP_TWO_8772_BOUNDARY_MODULES),
}


def release_10703_guard(name: str) -> str | None:
	"""The one-leg guard a step moved in #10703 carries, or None for any other step."""
	entry = MOVED_RELEASE_10703_STEPS.get(name)
	if entry is None:
		return None
	return f"strategy.job-index == {entry[0]}"


def release_10703_owner(name: str, default_job_id: str) -> str:
	"""The job that owns a step once pinned to tests-release-and-log-analysis (#10703)."""
	if name in MOVED_RELEASE_10703_STEPS:
		return RELEASE_10703_TARGET_JOB_ID
	return default_job_id


class MovedRelease10703StepsContractTest(unittest.TestCase):
	"""Five release-job steps run once, each on one tests-system-python leg (#10703)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_registry_covers_the_five_moved_steps(self) -> None:
		self.assertEqual(len(MOVED_RELEASE_10703_STEPS), 5)
		self.assertIn(WIRING_PART2_STEP_NAME, MOVED_RELEASE_10703_STEPS)
		self.assertEqual(WIRING_PART2_JOB_ID, RELEASE_10703_TARGET_JOB_ID)

	def test_each_step_is_owned_only_by_the_system_python_job(self) -> None:
		for name in MOVED_RELEASE_10703_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[RELEASE_10703_TARGET_JOB_ID],
				)
				self.assertEqual(release_10703_owner(name, RELEASE_10703_SOURCE_JOB_ID), RELEASE_10703_TARGET_JOB_ID)

	def test_each_step_is_guarded_to_its_leg(self) -> None:
		# No guard would run the step on all 32 legs; the exact guard keeps it to one run.
		for name, (leg, _modules) in MOVED_RELEASE_10703_STEPS.items():
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				self.assertIsNone(promote_10432_guard(name))
				self.assertIsNone(poll_group_two_10587_guard(name))
				self.assertIsNone(heal_10628_guard(name))
				self.assertIsNone(poll_group_three_10662_guard(name))
				steps = self.owning_steps(name)
				self.assertEqual(len(steps), 1)
				self.assertEqual(steps[0][1].get("if"), f"strategy.job-index == {leg}")
				self.assertEqual(steps[0][1].get("if"), release_10703_guard(name))

	def test_legs_are_distinct_and_in_the_matrix(self) -> None:
		job = self.jobs()[RELEASE_10703_TARGET_JOB_ID]
		shards = job["strategy"]["matrix"]["system-python-shard"]
		# The leg that runs the validation self-test step takes no moved step;
		# read it from that step's guard so a later move of the step is tracked.
		selftest_steps = [step for step in job["steps"] if step.get("name") == VALIDATION_SELFTEST_STEP]
		self.assertEqual(len(selftest_steps), 1)
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(selftest_steps[0].get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		selftest_leg = int(selftest_match.group(1))
		earlier_legs = {
			leg
			for leg, _modules in (
				*MOVED_POLL_GROUP_TWO_10587_STEPS.values(),
				*MOVED_HEAL_10628_STEPS.values(),
				*MOVED_POLL_GROUP_THREE_10662_STEPS.values(),
			)
		}
		legs = [leg for leg, _modules in MOVED_RELEASE_10703_STEPS.values()]
		self.assertEqual(len(legs), len(set(legs)), legs)
		for name, (leg, _modules) in MOVED_RELEASE_10703_STEPS.items():
			with self.subTest(step=name):
				# A guard naming a leg the matrix does not run would skip the step silently.
				self.assertIn(leg, shards)
				self.assertNotEqual(leg, selftest_leg, "that leg runs the validation self-test step (#10413)")
				self.assertNotIn(leg, earlier_legs, "that leg already took a #10587, #10628 or #10662 step")
				guarded = [step.get("name") for step in job["steps"] if str(step.get("if", "")) == f"strategy.job-index == {leg}"]
				# A step #12096 added to the leg counts against that move's own
				# cap (MovedHooks12096StepsContractTest), not this one.
				# Leg 5's two #10432 steps (kept there by #11716) do not count
				# against this cap either since #12224 moved the activation step
				# there; MovedSystemPythonLegNineteen12224ActivationContractTest
				# pins leg 5's exact guarded steps instead.
				own_guarded = [
					guarded_name
					for guarded_name in guarded
					if guarded_name not in MOVED_HOOKS_12096_STEPS
					and not (leg == SYSTEM_PYTHON_12224_TARGET_LEG and guarded_name in PROMOTE_11716_FORMER_LEG_KEPT_STEPS)
				]
				self.assertLessEqual(len(own_guarded), RELEASE_10703_MAX_GUARDED_STEPS_PER_LEG, guarded)

	def test_moved_steps_run_after_the_setup_and_shard_steps_in_order(self) -> None:
		names = [step.get("name") for step in self.jobs()[RELEASE_10703_TARGET_JOB_ID]["steps"]]
		self.assertIn(RELEASE_10703_SETUP_STEP, names)
		self.assertIn(RELEASE_10703_SHARD_STEP, names)
		positions = []
		for name in MOVED_RELEASE_10703_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(names.index(RELEASE_10703_SETUP_STEP), names.index(name))
				self.assertLess(names.index(RELEASE_10703_SHARD_STEP), names.index(name))
				positions.append(names.index(name))
		self.assertEqual(positions, sorted(positions), "the moved steps keep their old order")

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_leg, modules) in MOVED_RELEASE_10703_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			self.assertTrue(modules, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_each_step_uses_no_action(self) -> None:
		for name in MOVED_RELEASE_10703_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					self.assertNotIn("uses", step)

	def test_moved_steps_left_the_release_job(self) -> None:
		release_names = {step.get("name") for step in self.jobs()[RELEASE_10703_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_RELEASE_10703_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, release_names)

	def test_jobs_keep_their_budgets(self) -> None:
		jobs = self.jobs()
		self.assertEqual(hosted_timeout_minutes(jobs[RELEASE_10703_SOURCE_JOB_ID].get("timeout-minutes")), RELEASE_10703_SOURCE_TIMEOUT_MINUTES)
		self.assertNotIn("strategy", jobs[RELEASE_10703_SOURCE_JOB_ID])
		target = jobs[RELEASE_10703_TARGET_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(target.get("timeout-minutes")), SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459)
		self.assertGreaterEqual(len(target["strategy"]["matrix"]["system-python-shard"]), SYSTEM_PYTHON_10375_MIN_SHARDS)


# Step moved out of orchestrate-poll group 0, which took 27m47s of its 30
# minutes on main (run 47437794073, budget-watch issue #10695). The step
# timings were measured: the poll slice took 21m55s, this step 3m42s and the
# fast-fail subset 1m57s. The slice stays, because every group runs its own
# share of it, and the fast-fail step stays, because it reads the file the
# poll job's derive step writes (#9214). This step goes to tests-system-python
# leg 16 (9m57s of its 30 minutes in that run, the most headroom), which no
# #10587, #10628 or #10662 step and not the validation self-test step uses.
# Name and body are unchanged; only the guard changed. The module list stays
# in MOVED_HEAL_TO_HOOKS_STEPS so it is kept in one place.
POLL_GROUP_ZERO_10695_SOURCE_GROUP = 0
POLL_GROUP_ZERO_10695_TARGET_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
POLL_GROUP_ZERO_10695_SETUP_STEP = "Install Python CI dependencies"
POLL_GROUP_ZERO_10695_SHARD_STEP = "System-Python test shard"
POLL_GROUP_ZERO_10695_PLUMBING_STEP = "Review autofix review-pipeline plumbing contract test"
# A leg carries at most its #10432 steps (one or two) and one step moved here.
POLL_GROUP_ZERO_10695_MAX_GUARDED_STEPS_PER_LEG = 3
MOVED_POLL_GROUP_ZERO_10695_STEPS: dict[str, tuple[int, tuple[str, ...]]] = {
	POLL_GROUP_ZERO_10695_PLUMBING_STEP: (
		# On leg 7 since #11417 (leg 16 ran out of its 30 minutes).
		7,
		MOVED_HEAL_TO_HOOKS_STEPS[POLL_GROUP_ZERO_10695_PLUMBING_STEP],
	),
}


def poll_group_zero_10695_guard(name: str) -> str | None:
	"""The one-leg guard a step moved in #10695 carries, or None for any other step."""
	entry = MOVED_POLL_GROUP_ZERO_10695_STEPS.get(name)
	if entry is None:
		return None
	return f"strategy.job-index == {entry[0]}"


def poll_group_zero_10695_owner(name: str) -> str:
	"""The job that owns a step once pinned to orchestrate-poll group 0 (#10695)."""
	if name in MOVED_POLL_GROUP_ZERO_10695_STEPS:
		return POLL_GROUP_ZERO_10695_TARGET_JOB_ID
	return POLL_JOB_ID


class MovedPollGroupZero10695StepsContractTest(unittest.TestCase):
	"""Group 0's review-pipeline plumbing step runs once, on one tests-system-python leg (#10695)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_registry_covers_the_moved_step(self) -> None:
		self.assertEqual(list(MOVED_POLL_GROUP_ZERO_10695_STEPS), [POLL_GROUP_ZERO_10695_PLUMBING_STEP])
		self.assertEqual(
			MOVED_POLL_GROUP_ZERO_10695_STEPS[POLL_GROUP_ZERO_10695_PLUMBING_STEP][1],
			MOVED_HEAL_TO_HOOKS_STEPS[POLL_GROUP_ZERO_10695_PLUMBING_STEP],
		)

	def test_each_step_is_owned_only_by_the_system_python_job(self) -> None:
		for name in MOVED_POLL_GROUP_ZERO_10695_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[POLL_GROUP_ZERO_10695_TARGET_JOB_ID],
				)
				self.assertEqual(poll_group_zero_10695_owner(name), POLL_GROUP_ZERO_10695_TARGET_JOB_ID)

	def test_each_step_is_guarded_to_its_leg(self) -> None:
		# A leftover poll-group guard, or none, would run the step on the
		# wrong leg or on all 32; the exact guard keeps it to one run.
		for name, (leg, _modules) in MOVED_POLL_GROUP_ZERO_10695_STEPS.items():
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				self.assertIsNone(promote_10432_guard(name))
				self.assertIsNone(poll_group_two_10587_guard(name))
				self.assertIsNone(heal_10628_guard(name))
				self.assertIsNone(poll_group_three_10662_guard(name))
				steps = self.owning_steps(name)
				self.assertEqual(len(steps), 1)
				self.assertEqual(steps[0][1].get("if"), f"strategy.job-index == {leg}")
				self.assertEqual(steps[0][1].get("if"), poll_group_zero_10695_guard(name))

	def test_leg_is_in_the_matrix_and_free_of_other_moves(self) -> None:
		job = self.jobs()[POLL_GROUP_ZERO_10695_TARGET_JOB_ID]
		shards = job["strategy"]["matrix"]["system-python-shard"]
		# Read the validation self-test leg from that step's guard so a later
		# move of the step is tracked.
		selftest_steps = [step for step in job["steps"] if step.get("name") == VALIDATION_SELFTEST_STEP]
		self.assertEqual(len(selftest_steps), 1)
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(selftest_steps[0].get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		selftest_leg = int(selftest_match.group(1))
		earlier_legs = {
			leg
			for leg, _modules in (
				*MOVED_POLL_GROUP_TWO_10587_STEPS.values(),
				*MOVED_HEAL_10628_STEPS.values(),
				*MOVED_POLL_GROUP_THREE_10662_STEPS.values(),
			)
		}
		for name, (leg, _modules) in MOVED_POLL_GROUP_ZERO_10695_STEPS.items():
			with self.subTest(step=name):
				# A guard naming a leg the matrix does not run would skip the step silently.
				self.assertIn(leg, shards)
				self.assertNotEqual(leg, selftest_leg, "that leg runs the validation self-test step (#10413)")
				self.assertNotIn(leg, earlier_legs, "that leg already took a #10587, #10628 or #10662 step")
				guarded = [step.get("name") for step in job["steps"] if str(step.get("if", "")) == f"strategy.job-index == {leg}"]
				self.assertLessEqual(len(guarded), POLL_GROUP_ZERO_10695_MAX_GUARDED_STEPS_PER_LEG, guarded)
				self.assertIn(name, guarded)

	def test_moved_steps_run_after_the_setup_and_shard_steps(self) -> None:
		names = [step.get("name") for step in self.jobs()[POLL_GROUP_ZERO_10695_TARGET_JOB_ID]["steps"]]
		self.assertIn(POLL_GROUP_ZERO_10695_SETUP_STEP, names)
		self.assertIn(POLL_GROUP_ZERO_10695_SHARD_STEP, names)
		for name in MOVED_POLL_GROUP_ZERO_10695_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(names.index(POLL_GROUP_ZERO_10695_SETUP_STEP), names.index(name))
				self.assertLess(names.index(POLL_GROUP_ZERO_10695_SHARD_STEP), names.index(name))

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_leg, modules) in MOVED_POLL_GROUP_ZERO_10695_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			self.assertTrue(modules, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_each_step_uses_no_action(self) -> None:
		for name in MOVED_POLL_GROUP_ZERO_10695_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					self.assertNotIn("uses", step)

	def test_moved_steps_left_the_poll_job(self) -> None:
		poll_names = {step.get("name") for step in self.jobs()[POLL_JOB_ID]["steps"]}
		for name in MOVED_POLL_GROUP_ZERO_10695_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, poll_names)

	def test_group_zero_guards_only_the_fast_fail_step(self) -> None:
		source_guard = f"strategy.job-index == {POLL_GROUP_ZERO_10695_SOURCE_GROUP}"
		group_zero_guarded = [
			step.get("name")
			for step in self.jobs()[POLL_JOB_ID]["steps"]
			if str(step.get("if", "")) == source_guard
		]
		# #11196 moved the fast-fail step on to tests-system-python leg 4, so
		# group 0 then guarded no step. #11763 added heal part 3 on purpose;
		# #12288 moved it on to tests-heal-plan-and-validation.
		self.assertEqual(group_zero_guarded, heal_11763_parts_in_group(POLL_GROUP_ZERO_10695_SOURCE_GROUP))
		self.assertEqual(
			[name for name, group in GROUP_PINNED_STEPS.items() if group == POLL_GROUP_ZERO_10695_SOURCE_GROUP],
			heal_11763_parts_in_group(POLL_GROUP_ZERO_10695_SOURCE_GROUP),
		)

	def test_jobs_keep_their_budgets_and_matrices(self) -> None:
		jobs = self.jobs()
		self.assertEqual(hosted_timeout_minutes(jobs[POLL_JOB_ID].get("timeout-minutes")), POLL_JOB_TIMEOUT_MINUTES)
		self.assertEqual(jobs[POLL_JOB_ID]["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])
		target = jobs[POLL_GROUP_ZERO_10695_TARGET_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(target.get("timeout-minutes")), SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459)
		self.assertGreaterEqual(len(target["strategy"]["matrix"]["system-python-shard"]), SYSTEM_PYTHON_10375_MIN_SHARDS)


# The review-pipeline plumbing step moved, within tests-system-python, from leg
# 16 to leg 7 (#11417). Leg 16 was cancelled at 30m10s of its 30 minutes in
# final CI for PR #11098 (run 49895206366, job 153766498430): shard step
# 19m47s, offloaded poll tests 5m58s, this step 3m40s. The same leg on main
# the same day took 20m14s, 24m15s and 25m56s (runs 49796895249, 49805339054,
# 49840506142). Leg 7 was picked from the #10587, #10628, #10662, #10695,
# #10703, #10776 and #10956 caps (no step from those moves) and runs no
# offloaded poll share or self-test; it already ran the two #10432 steps
# swapped in by #10884, so it now sits at the three-step cap. Per-leg
# durations were not read; the pick is not a measurement. Leg 16
# keeps its offloaded poll share: that share is assigned by list position, and
# dropping leg 16 would grow every other listed leg. Names, bodies, timeout
# and matrix unchanged; only the job-index guard changed.
SYSTEM_PYTHON_11417_SOURCE_LEG = 16
SYSTEM_PYTHON_11417_TARGET_LEG = 7
SYSTEM_PYTHON_11417_LEG_16_KEPT_STEPS = (
	"OpenCode plumbing contract tests",
	"Review autofix sweep zombie reaper tests",
)


class MovedSystemPythonLegSixteen11417StepsContractTest(unittest.TestCase):
	"""The review-pipeline plumbing step runs on leg 7, not leg 16 (#11417)."""

	# Reuse the #10695 class's helpers without inheriting (and re-running) its tests.
	jobs = MovedPollGroupZero10695StepsContractTest.jobs
	owning_steps = MovedPollGroupZero10695StepsContractTest.owning_steps

	def system_python_job(self) -> dict:
		return self.jobs()[SYSTEM_PYTHON_JOB_ID_10587]

	def names_guarded_to(self, leg: int) -> list[str]:
		guard = f"strategy.job-index == {leg}"
		return [step.get("name") for step in self.system_python_job()["steps"] if str(step.get("if", "")) == guard]

	def test_plumbing_step_runs_on_the_target_leg(self) -> None:
		owners = self.owning_steps(POLL_GROUP_ZERO_10695_PLUMBING_STEP)
		self.assertEqual([job_id for job_id, _step in owners], [SYSTEM_PYTHON_JOB_ID_10587])
		guard = owners[0][1].get("if")
		self.assertEqual(guard, f"strategy.job-index == {SYSTEM_PYTHON_11417_TARGET_LEG}")
		self.assertNotEqual(guard, f"strategy.job-index == {SYSTEM_PYTHON_11417_SOURCE_LEG}")
		self.assertEqual(
			MOVED_POLL_GROUP_ZERO_10695_STEPS[POLL_GROUP_ZERO_10695_PLUMBING_STEP][0],
			SYSTEM_PYTHON_11417_TARGET_LEG,
		)

	def test_leg_16_guards_exactly_its_kept_steps(self) -> None:
		self.assertEqual(
			sorted(self.names_guarded_to(SYSTEM_PYTHON_11417_SOURCE_LEG)),
			sorted(SYSTEM_PYTHON_11417_LEG_16_KEPT_STEPS),
		)

	def test_leg_16_keeps_its_offload_share(self) -> None:
		self.assertIn(SYSTEM_PYTHON_11417_SOURCE_LEG, POLL_OFFLOAD_11155_LEGS)
		steps = [step for step in self.system_python_job()["steps"] if step.get("name") == POLL_OFFLOAD_11155_STEP]
		self.assertEqual(len(steps), 1)
		legs = [int(leg) for leg in steps[0]["env"]["CI_POLL_OFFLOAD_LEGS"].split()]
		self.assertIn(SYSTEM_PYTHON_11417_SOURCE_LEG, legs)

	def test_target_leg_is_free_of_conflicting_moves(self) -> None:
		job = self.system_python_job()
		leg = SYSTEM_PYTHON_11417_TARGET_LEG
		self.assertIn(leg, job["strategy"]["matrix"]["system-python-shard"])
		selftest_steps = [step for step in job["steps"] if step.get("name") == VALIDATION_SELFTEST_STEP]
		self.assertEqual(len(selftest_steps), 1)
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(selftest_steps[0].get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		self.assertNotEqual(leg, int(selftest_match.group(1)))
		self.assertNotIn(leg, POLL_OFFLOAD_11155_LEGS)
		other_legs = {
			other_leg
			for other_leg, _modules in (
				*MOVED_RELEASE_10703_STEPS.values(),
				*MOVED_POLL_GROUP_TWO_10587_STEPS.values(),
				*MOVED_HEAL_10628_STEPS.values(),
				*MOVED_POLL_GROUP_THREE_10662_STEPS.values(),
				*MOVED_HOOKS_10776_STEPS.values(),
				*MOVED_POLL_GROUP_FOUR_10956_STEPS.values(),
				*MOVED_PROMOTE_10894_STEPS.values(),
				*MOVED_POLL_GROUP_TWO_11181_STEPS.values(),
				*MOVED_POLL_GROUP_ZERO_11196_STEPS.values(),
			)
		}
		self.assertNotIn(leg, other_legs)
		guarded = self.names_guarded_to(leg)
		self.assertIn(POLL_GROUP_ZERO_10695_PLUMBING_STEP, guarded)
		self.assertLessEqual(len(guarded), POLL_GROUP_ZERO_10695_MAX_GUARDED_STEPS_PER_LEG, guarded)

	def test_job_keeps_its_timeout_and_matrix(self) -> None:
		job = self.system_python_job()
		self.assertEqual(hosted_timeout_minutes(job.get("timeout-minutes")), 30)
		self.assertEqual(job["strategy"]["matrix"]["system-python-shard"], list(range(32)))



# Steps moved out of tests-hooks-and-orchestrator, which took 16m24s of its 20
# minutes on main (run 47639015007, budget-watch issue #10776): step name ->
# (tests-system-python leg, module paths its body names). That run's step
# timings were read: issue dedup gate 3m11s, Claude Anthropic relay 2m39s,
# pre-push affected-test gate 2m29s, clarify loop guard 1m37s. Only the two
# slowest moved; the next two are pinned to the hooks job by older registries
# (#9391/#9895, #9046). Legs 30, 2, 1, 18 and 12 had more headroom but sit at
# their #10587 or #10662 cap; legs 8 and 9 carry only #10432 steps and are
# not the validation self-test leg. Names and bodies are unchanged; only the
# one-leg guard was added.
HOOKS_10776_SOURCE_JOB_ID = "tests-hooks-and-orchestrator"
HOOKS_10776_TARGET_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
HOOKS_10776_SETUP_STEP = "Install Python CI dependencies"
HOOKS_10776_SHARD_STEP = "System-Python test shard"
# A leg carries at most its #10432 steps (one or two) and one step moved here.
HOOKS_10776_MAX_GUARDED_STEPS_PER_LEG = 3
HOOKS_10776_SOURCE_TIMEOUT_MINUTES = 20
HOOKS_10776_DEDUP_STEP = "Issue dedup gate tests"
HOOKS_10776_RELAY_STEP = "Claude Anthropic relay tests"
MOVED_HOOKS_10776_STEPS: dict[str, tuple[int, tuple[str, ...]]] = {
	HOOKS_10776_DEDUP_STEP: (
		8,
		(
			"tests/test_issue_dedup_gate.py",
			"tests/test_issue_dedup_gate_workflow.py",
			"tests/test_heal_intake_dedup_gate.py",
			"tests/test_check_triage_dedup_gate.py",
		),
	),
	HOOKS_10776_RELAY_STEP: (
		9,
		("tests/test_claude_anthropic_relay.py",),
	),
}


def hooks_10776_guard(name: str) -> str | None:
	"""The one-leg guard a step moved in #10776 carries, or None for any other step."""
	entry = MOVED_HOOKS_10776_STEPS.get(name)
	if entry is None:
		return None
	return f"strategy.job-index == {entry[0]}"


def hooks_10776_owner(name: str, default_job_id: str) -> str:
	"""The job that owns a step once run in tests-hooks-and-orchestrator (#10776)."""
	if name in MOVED_HOOKS_10776_STEPS:
		return HOOKS_10776_TARGET_JOB_ID
	return default_job_id


class MovedHooks10776StepsContractTest(unittest.TestCase):
	"""Two hooks-job steps run once, each on one tests-system-python leg (#10776)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_registry_covers_the_two_moved_steps(self) -> None:
		self.assertEqual(len(MOVED_HOOKS_10776_STEPS), 2)
		self.assertEqual(HOOKS_10776_TARGET_JOB_ID, "tests-system-python")

	def test_each_step_is_owned_only_by_the_system_python_job(self) -> None:
		for name in MOVED_HOOKS_10776_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[HOOKS_10776_TARGET_JOB_ID],
				)
				self.assertEqual(hooks_10776_owner(name, HOOKS_10776_SOURCE_JOB_ID), HOOKS_10776_TARGET_JOB_ID)

	def test_each_step_is_guarded_to_its_leg(self) -> None:
		# No guard would run the step on all 32 legs; the exact guard keeps it to one run.
		for name, (leg, _modules) in MOVED_HOOKS_10776_STEPS.items():
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				self.assertIsNone(promote_10432_guard(name))
				self.assertIsNone(poll_group_two_10587_guard(name))
				self.assertIsNone(heal_10628_guard(name))
				self.assertIsNone(poll_group_three_10662_guard(name))
				self.assertIsNone(release_10703_guard(name))
				self.assertIsNone(poll_group_zero_10695_guard(name))
				steps = self.owning_steps(name)
				self.assertEqual(len(steps), 1)
				self.assertEqual(steps[0][1].get("if"), f"strategy.job-index == {leg}")
				self.assertEqual(steps[0][1].get("if"), hooks_10776_guard(name))

	def test_legs_are_distinct_and_in_the_matrix(self) -> None:
		job = self.jobs()[HOOKS_10776_TARGET_JOB_ID]
		shards = job["strategy"]["matrix"]["system-python-shard"]
		# The leg that runs the validation self-test step takes no moved step;
		# read it from that step's guard so a later move of the step is tracked.
		selftest_steps = [step for step in job["steps"] if step.get("name") == VALIDATION_SELFTEST_STEP]
		self.assertEqual(len(selftest_steps), 1)
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(selftest_steps[0].get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		selftest_leg = int(selftest_match.group(1))
		earlier_legs = {
			leg
			for leg, _modules in (
				*MOVED_POLL_GROUP_TWO_10587_STEPS.values(),
				*MOVED_HEAL_10628_STEPS.values(),
				*MOVED_POLL_GROUP_THREE_10662_STEPS.values(),
				*MOVED_RELEASE_10703_STEPS.values(),
				*MOVED_POLL_GROUP_ZERO_10695_STEPS.values(),
			)
		}
		legs = [leg for leg, _modules in MOVED_HOOKS_10776_STEPS.values()]
		self.assertEqual(len(legs), len(set(legs)), legs)
		for name, (leg, _modules) in MOVED_HOOKS_10776_STEPS.items():
			with self.subTest(step=name):
				# A guard naming a leg the matrix does not run would skip the step silently.
				self.assertIn(leg, shards)
				self.assertNotEqual(leg, selftest_leg, "that leg runs the validation self-test step (#10413)")
				self.assertNotIn(leg, earlier_legs, "that leg already took a #10587, #10628, #10662, #10703 or #10695 step")
				guarded = [step.get("name") for step in job["steps"] if str(step.get("if", "")) == f"strategy.job-index == {leg}"]
				self.assertLessEqual(len(guarded), HOOKS_10776_MAX_GUARDED_STEPS_PER_LEG, guarded)

	def test_moved_steps_run_after_the_setup_and_shard_steps(self) -> None:
		names = [step.get("name") for step in self.jobs()[HOOKS_10776_TARGET_JOB_ID]["steps"]]
		self.assertIn(HOOKS_10776_SETUP_STEP, names)
		self.assertIn(HOOKS_10776_SHARD_STEP, names)
		for name in MOVED_HOOKS_10776_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(names.index(HOOKS_10776_SETUP_STEP), names.index(name))
				self.assertLess(names.index(HOOKS_10776_SHARD_STEP), names.index(name))

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_leg, modules) in MOVED_HOOKS_10776_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			self.assertTrue(modules, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_each_step_uses_no_action(self) -> None:
		for name in MOVED_HOOKS_10776_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					self.assertNotIn("uses", step)

	def test_moved_steps_left_the_hooks_job(self) -> None:
		hooks_names = {step.get("name") for step in self.jobs()[HOOKS_10776_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_HOOKS_10776_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, hooks_names)

	def test_jobs_keep_their_budgets(self) -> None:
		jobs = self.jobs()
		self.assertEqual(hosted_timeout_minutes(jobs[HOOKS_10776_SOURCE_JOB_ID].get("timeout-minutes")), HOOKS_10776_SOURCE_TIMEOUT_MINUTES)
		self.assertNotIn("strategy", jobs[HOOKS_10776_SOURCE_JOB_ID])
		target = jobs[HOOKS_10776_TARGET_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(target.get("timeout-minutes")), SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459)
		self.assertGreaterEqual(len(target["strategy"]["matrix"]["system-python-shard"]), SYSTEM_PYTHON_10375_MIN_SHARDS)


# Steps moved out of tests-hooks-and-orchestrator, which took 15m01s of its 20
# minutes on main (run 51888896347, budget-watch issue #12096): step name ->
# (tests-system-python leg, module paths its body names). That run's step
# timings were read: pre-push affected-test gate 3m33s, clarify loop guard
# 2m27s, Claude pool token action 1m15s. The two slowest moved, one step per
# leg, after the leg's shard: pre-push to leg 17 (7m06s in that run, the most
# headroom), clarify loop guard to leg 24 (7m27s). Legs 0, 12 and 15 sit at
# their #11181 or #10894 cap, legs 30 and 29 at their #10587 or #10628 cap,
# and leg 5's guarded steps are pinned by #11716. The module tuples come from
# the older registries (#9391, #9046), which stay as the record of those
# moves; the clarify tuple extends #9046's with three modules it left out.
# Names and bodies are unchanged; only the one-leg guard was added.
HOOKS_12096_SOURCE_JOB_ID = "tests-hooks-and-orchestrator"
HOOKS_12096_TARGET_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
HOOKS_12096_SETUP_STEP = "Install Python CI dependencies"
HOOKS_12096_SHARD_STEP = "System-Python test shard"
HOOKS_12096_SOURCE_TIMEOUT_MINUTES = 20
HOOKS_12096_PREPUSH_STEP = "Pre-push affected-test gate tests"
HOOKS_12096_CLARIFY_STEP = "Clarify loop guard unit tests"
# Leg 24 then carries four guarded steps (the #11181 cap counts all of them).
HOOKS_12096_MAX_GUARDED_STEPS_PER_LEG = 4
MOVED_HOOKS_12096_STEPS: dict[str, tuple[int, tuple[str, ...]]] = {
	HOOKS_12096_PREPUSH_STEP: (17, MOVED_HOOKS_9391_STEPS[HOOKS_12096_PREPUSH_STEP]),
	# The #9046 tuple left out three modules the body runs (two with pytest,
	# one as a direct python3 call); they are added here so dropping one of
	# them from the step is caught too.
	HOOKS_12096_CLARIFY_STEP: (
		24,
		MOVED_POLL_GROUP_ZERO_9046_STEPS[HOOKS_12096_CLARIFY_STEP][1]
		+ (
			"tests/test_plan_scope_block_route.py",
			"tests/test_plan_blocked_wait_on_pr.py",
			"tests/test_plan_nothing_to_implement_verify.py",
		),
	),
}


def hooks_12096_guard(name: str) -> str | None:
	"""The one-leg guard a step moved in #12096 carries, or None for any other step."""
	entry = MOVED_HOOKS_12096_STEPS.get(name)
	if entry is None:
		return None
	return f"strategy.job-index == {entry[0]}"


def hooks_12096_owner(name: str, default_job_id: str) -> str:
	"""The job that owns a step once run in tests-hooks-and-orchestrator (#12096)."""
	if name in MOVED_HOOKS_12096_STEPS:
		return HOOKS_12096_TARGET_JOB_ID
	return default_job_id


class MovedHooks12096StepsContractTest(unittest.TestCase):
	"""Two more hooks-job steps run once, each on one tests-system-python leg (#12096)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_registry_covers_the_two_moved_steps(self) -> None:
		self.assertEqual(len(MOVED_HOOKS_12096_STEPS), 2)
		self.assertEqual(HOOKS_12096_TARGET_JOB_ID, "tests-system-python")

	def test_each_step_is_owned_only_by_the_system_python_job(self) -> None:
		for name in MOVED_HOOKS_12096_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[HOOKS_12096_TARGET_JOB_ID],
				)
				self.assertEqual(hooks_12096_owner(name, HOOKS_12096_SOURCE_JOB_ID), HOOKS_12096_TARGET_JOB_ID)

	def test_each_step_is_guarded_to_its_leg(self) -> None:
		# No guard would run the step on all 32 legs; the exact guard keeps it to one run.
		for name, (leg, _modules) in MOVED_HOOKS_12096_STEPS.items():
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				self.assertIsNone(promote_10432_guard(name))
				self.assertIsNone(poll_group_two_10587_guard(name))
				self.assertIsNone(heal_10628_guard(name))
				self.assertIsNone(poll_group_three_10662_guard(name))
				self.assertIsNone(release_10703_guard(name))
				self.assertIsNone(poll_group_zero_10695_guard(name))
				self.assertIsNone(hooks_10776_guard(name))
				self.assertIsNone(poll_group_four_10956_guard(name))
				self.assertIsNone(promote_10894_guard(name))
				self.assertIsNone(poll_group_two_11181_guard(name))
				self.assertIsNone(poll_group_zero_11196_guard(name))
				steps = self.owning_steps(name)
				self.assertEqual(len(steps), 1)
				self.assertEqual(steps[0][1].get("if"), f"strategy.job-index == {leg}")
				self.assertEqual(steps[0][1].get("if"), hooks_12096_guard(name))

	def test_legs_are_distinct_and_in_the_matrix(self) -> None:
		job = self.jobs()[HOOKS_12096_TARGET_JOB_ID]
		shards = job["strategy"]["matrix"]["system-python-shard"]
		# The leg that runs the validation self-test step takes no moved step;
		# read it from that step's guard so a later move of the step is tracked.
		selftest_steps = [step for step in job["steps"] if step.get("name") == VALIDATION_SELFTEST_STEP]
		self.assertEqual(len(selftest_steps), 1)
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(selftest_steps[0].get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		selftest_leg = int(selftest_match.group(1))
		# Promote-cycle parts are heavy; no #12096 step joins their legs.
		promote_part_legs = set()
		for step in job["steps"]:
			if str(step.get("name", "")).startswith("Promote cycle unit tests (moved part"):
				part_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(step.get("if", "")))
				if part_match:
					promote_part_legs.add(int(part_match.group(1)))
		legs = [leg for leg, _modules in MOVED_HOOKS_12096_STEPS.values()]
		self.assertEqual(len(legs), len(set(legs)), legs)
		for name, (leg, _modules) in MOVED_HOOKS_12096_STEPS.items():
			with self.subTest(step=name):
				# A guard naming a leg the matrix does not run would skip the step silently.
				self.assertIn(leg, shards)
				self.assertNotEqual(leg, selftest_leg, "that leg runs the validation self-test step (#10413)")
				self.assertNotIn(leg, POLL_OFFLOAD_11155_LEGS, "that leg runs offloaded poll tests (#11155)")
				self.assertNotIn(leg, promote_part_legs, "that leg runs a promote-cycle part")
				guarded = [step.get("name") for step in job["steps"] if str(step.get("if", "")) == f"strategy.job-index == {leg}"]
				self.assertIn(name, guarded)
				self.assertLessEqual(len(guarded), HOOKS_12096_MAX_GUARDED_STEPS_PER_LEG, guarded)

	def test_moved_steps_run_after_the_setup_and_shard_steps(self) -> None:
		names = [step.get("name") for step in self.jobs()[HOOKS_12096_TARGET_JOB_ID]["steps"]]
		self.assertIn(HOOKS_12096_SETUP_STEP, names)
		self.assertIn(HOOKS_12096_SHARD_STEP, names)
		for name in MOVED_HOOKS_12096_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(names.index(HOOKS_12096_SETUP_STEP), names.index(name))
				self.assertLess(names.index(HOOKS_12096_SHARD_STEP), names.index(name))

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_leg, modules) in MOVED_HOOKS_12096_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			self.assertTrue(modules, name)
			run = steps[0][1]["run"]
			if name == HOOKS_12096_PREPUSH_STEP:
				self.assertIn(HOOKS_9391_RUFF_LINE, run)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, run)

	def test_each_step_uses_no_action(self) -> None:
		for name in MOVED_HOOKS_12096_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					self.assertNotIn("uses", step)

	def test_moved_steps_left_the_hooks_job(self) -> None:
		hooks_names = {step.get("name") for step in self.jobs()[HOOKS_12096_SOURCE_JOB_ID]["steps"]}
		for name in MOVED_HOOKS_12096_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, hooks_names)

	def test_jobs_keep_their_budgets(self) -> None:
		jobs = self.jobs()
		self.assertEqual(hosted_timeout_minutes(jobs[HOOKS_12096_SOURCE_JOB_ID].get("timeout-minutes")), HOOKS_12096_SOURCE_TIMEOUT_MINUTES)
		self.assertNotIn("strategy", jobs[HOOKS_12096_SOURCE_JOB_ID])
		target = jobs[HOOKS_12096_TARGET_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(target.get("timeout-minutes")), SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459)
		self.assertEqual(target["strategy"]["matrix"]["system-python-shard"], list(range(32)))

# Steps moved out of orchestrate-poll group 4, which took 27m06s of its 30
# minutes on main (run 48049661388, budget-watch issue #10956): step name ->
# (tests-system-python leg, module paths its body names). That run's step
# timings were read: poll slice 22m16s, the unblock step 4m17s, the Claude
# engine judges step 0m11s, the validation harness sandbox step 0m10s. All
# three moved, one step per leg, after the leg's shard: unblock to leg 11
# (10m58s in that run), judges to leg 6 (12m14s), harness to leg 4 (12m21s).
# Legs 30, 13, 2 and 25 had more headroom but sit at their #10587 or #10662
# cap, leg 17 belongs to #10703, leg 7 took two steps in the #10884 swap and
# leg 28 failed in that run. Names and bodies are unchanged; only the guards
# changed. Group 4 now runs only its poll slice.
# Since #11156 the harness step runs on leg 14: leg 4 took the validation
# self-test step.
# Since #11751 the unblock step runs on leg 15, not leg 11: leg 11
# took 24m37s of its 30 minutes in run 51110805685 (shard 19m18s, unblock
# 5m01s), leg 15 13m14s; see MovedSystemPythonLegEleven11751UnblockContractTest.
POLL_GROUP_FOUR_10956_SOURCE_GROUP = 4
POLL_GROUP_FOUR_10956_TARGET_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
POLL_GROUP_FOUR_10956_SETUP_STEP = "Install Python CI dependencies"
POLL_GROUP_FOUR_10956_SHARD_STEP = "System-Python test shard"
# A leg carries at most its #10432 steps (one or two) and one step moved here.
POLL_GROUP_FOUR_10956_MAX_GUARDED_STEPS_PER_LEG = 3
POLL_GROUP_FOUR_10956_JUDGES_STEP = "Orchestrator judges on the Claude engine tests (Phase 5c)"
POLL_GROUP_FOUR_10956_HARNESS_STEP = "Validation harness sandbox tests"
MOVED_POLL_GROUP_FOUR_10956_STEPS: dict[str, tuple[int, tuple[str, ...]]] = {
	# leg 15 since #11751 (was 11)
	UNBLOCK_STEP_NAME: (15, UNBLOCK_STEP_MODULES),
	POLL_GROUP_FOUR_10956_JUDGES_STEP: (6, ("tests/test_orchestrator_judges_claude_engine.py",)),
	# leg 14 since #11156 (was 4)
	POLL_GROUP_FOUR_10956_HARNESS_STEP: (14, ("tests/test_validation_harness_sandbox.py",)),
}


def poll_group_four_10956_guard(name: str) -> str | None:
	"""The one-leg guard a step moved in #10956 carries, or None for any other step."""
	entry = MOVED_POLL_GROUP_FOUR_10956_STEPS.get(name)
	if entry is None:
		return None
	return f"strategy.job-index == {entry[0]}"


def poll_group_four_10956_owner(name: str) -> str:
	"""The job that owns a step once pinned to orchestrate-poll group 4 (#10956)."""
	if name in MOVED_POLL_GROUP_FOUR_10956_STEPS:
		return POLL_GROUP_FOUR_10956_TARGET_JOB_ID
	return POLL_JOB_ID


class MovedPollGroupFour10956StepsContractTest(unittest.TestCase):
	"""Group 4's three pinned steps run once, each on one tests-system-python leg (#10956)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_registry_covers_the_three_moved_steps(self) -> None:
		self.assertEqual(
			list(MOVED_POLL_GROUP_FOUR_10956_STEPS),
			[UNBLOCK_STEP_NAME, POLL_GROUP_FOUR_10956_JUDGES_STEP, POLL_GROUP_FOUR_10956_HARNESS_STEP],
		)
		self.assertEqual(MOVED_POLL_GROUP_FOUR_10956_STEPS[UNBLOCK_STEP_NAME][1], UNBLOCK_STEP_MODULES)
		self.assertEqual(POLL_GROUP_FOUR_10956_TARGET_JOB_ID, "tests-system-python")

	def test_each_step_is_owned_only_by_the_system_python_job(self) -> None:
		for name in MOVED_POLL_GROUP_FOUR_10956_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[POLL_GROUP_FOUR_10956_TARGET_JOB_ID],
				)
				self.assertEqual(poll_group_four_10956_owner(name), POLL_GROUP_FOUR_10956_TARGET_JOB_ID)

	def test_each_step_is_guarded_to_its_leg(self) -> None:
		# A leftover poll-group guard, or none, would run the step on the
		# wrong leg or on all 32; the exact guard keeps it to one run.
		for name, (leg, _modules) in MOVED_POLL_GROUP_FOUR_10956_STEPS.items():
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				self.assertNotIn(name, LAST_GROUP_PINNED_STEPS)
				self.assertIsNone(promote_10432_guard(name))
				self.assertIsNone(poll_group_two_10587_guard(name))
				self.assertIsNone(heal_10628_guard(name))
				self.assertIsNone(poll_group_three_10662_guard(name))
				self.assertIsNone(poll_group_zero_10695_guard(name))
				self.assertIsNone(release_10703_guard(name))
				self.assertIsNone(hooks_10776_guard(name))
				self.assertIsNone(promote_10894_guard(name))
				steps = self.owning_steps(name)
				self.assertEqual(len(steps), 1)
				self.assertEqual(steps[0][1].get("if"), f"strategy.job-index == {leg}")
				self.assertEqual(steps[0][1].get("if"), poll_group_four_10956_guard(name))

	def test_legs_are_distinct_in_the_matrix_and_free_of_other_moves(self) -> None:
		job = self.jobs()[POLL_GROUP_FOUR_10956_TARGET_JOB_ID]
		shards = job["strategy"]["matrix"]["system-python-shard"]
		# The leg that runs the validation self-test step takes no moved step;
		# read it from that step's guard so a later move of the step is tracked.
		selftest_steps = [step for step in job["steps"] if step.get("name") == VALIDATION_SELFTEST_STEP]
		self.assertEqual(len(selftest_steps), 1)
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(selftest_steps[0].get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		selftest_leg = int(selftest_match.group(1))
		earlier_legs = {
			leg
			for leg, _modules in (
				*MOVED_POLL_GROUP_TWO_10587_STEPS.values(),
				*MOVED_HEAL_10628_STEPS.values(),
				*MOVED_POLL_GROUP_THREE_10662_STEPS.values(),
				*MOVED_POLL_GROUP_ZERO_10695_STEPS.values(),
				*MOVED_RELEASE_10703_STEPS.values(),
				*MOVED_HOOKS_10776_STEPS.values(),
			)
		}
		legs = [leg for leg, _modules in MOVED_POLL_GROUP_FOUR_10956_STEPS.values()]
		self.assertEqual(len(legs), len(set(legs)), legs)
		for name, (leg, _modules) in MOVED_POLL_GROUP_FOUR_10956_STEPS.items():
			with self.subTest(step=name):
				# A guard naming a leg the matrix does not run would skip the step silently.
				self.assertIn(leg, shards)
				self.assertNotEqual(leg, selftest_leg, "that leg runs the validation self-test step (#10413)")
				self.assertNotEqual(leg, SYSTEM_PYTHON_10884_SOURCE_LEG, "that leg took two steps in the #10884 swap")
				self.assertNotIn(
					leg,
					earlier_legs,
					"that leg already took a #10587, #10628, #10662, #10695, #10703 or #10776 step",
				)
				guarded = [step.get("name") for step in job["steps"] if str(step.get("if", "")) == f"strategy.job-index == {leg}"]
				# #11196 added group 0's fast-fail step to leg 4; its own class
				# (MovedPollGroupZero11196FastFailContractTest) caps that leg.
				# Since #11751 leg 15 runs the unblock step next to promote-cycle
				# part 2; MovedPromote10894StepsContractTest caps that part, and
				# MovedSystemPythonLegEleven11751UnblockContractTest pins leg 15's
				# exact guarded steps.
				# Since #12287 leg 14 also runs heal part 2;
				# HealPartTwoOnSystemPythonLeg12287ContractTest and
				# MovedSystemPythonLegFourteen11156StepsContractTest pin leg
				# 14's exact guarded steps.
				own_guarded = [
					guarded_name
					for guarded_name in guarded
					if guarded_name not in MOVED_POLL_GROUP_ZERO_11196_STEPS
					and guarded_name not in MOVED_PROMOTE_10894_STEPS
					and guarded_name != HEAL_12287_PART2_STEP
				]
				self.assertLessEqual(len(own_guarded), POLL_GROUP_FOUR_10956_MAX_GUARDED_STEPS_PER_LEG, guarded)
				self.assertIn(name, guarded)

	def test_moved_steps_run_after_the_setup_and_shard_steps(self) -> None:
		names = [step.get("name") for step in self.jobs()[POLL_GROUP_FOUR_10956_TARGET_JOB_ID]["steps"]]
		self.assertIn(POLL_GROUP_FOUR_10956_SETUP_STEP, names)
		self.assertIn(POLL_GROUP_FOUR_10956_SHARD_STEP, names)
		for name in MOVED_POLL_GROUP_FOUR_10956_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(names.index(POLL_GROUP_FOUR_10956_SETUP_STEP), names.index(name))
				self.assertLess(names.index(POLL_GROUP_FOUR_10956_SHARD_STEP), names.index(name))

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_leg, modules) in MOVED_POLL_GROUP_FOUR_10956_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			self.assertTrue(modules, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_each_step_uses_no_action(self) -> None:
		for name in MOVED_POLL_GROUP_FOUR_10956_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					self.assertNotIn("uses", step)

	def test_moved_steps_left_the_poll_job(self) -> None:
		poll_names = {step.get("name") for step in self.jobs()[POLL_JOB_ID]["steps"]}
		for name in MOVED_POLL_GROUP_FOUR_10956_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, poll_names)

	def test_group_four_guards_no_step(self) -> None:
		source_guard = f"strategy.job-index == {POLL_GROUP_FOUR_10956_SOURCE_GROUP}"
		group_four_guarded = [
			step.get("name")
			for step in self.jobs()[POLL_JOB_ID]["steps"]
			if str(step.get("if", "")) == source_guard
		]
		self.assertEqual(group_four_guarded, [])
		self.assertEqual(
			[name for name, group in GROUP_PINNED_STEPS.items() if group == POLL_GROUP_FOUR_10956_SOURCE_GROUP],
			[],
		)
		self.assertEqual(LAST_GROUP_PINNED_STEPS, ())

	def test_jobs_keep_their_budgets_and_matrices(self) -> None:
		jobs = self.jobs()
		self.assertEqual(hosted_timeout_minutes(jobs[POLL_JOB_ID].get("timeout-minutes")), POLL_JOB_TIMEOUT_MINUTES)
		self.assertEqual(jobs[POLL_JOB_ID]["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])
		target = jobs[POLL_GROUP_FOUR_10956_TARGET_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(target.get("timeout-minutes")), SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459)
		self.assertGreaterEqual(len(target["strategy"]["matrix"]["system-python-shard"]), SYSTEM_PYTHON_10375_MIN_SHARDS)


# Budget-watch issue #10894: tests-promote-stall-and-review took 16m34s of its
# 20 minutes on main (run 47935199474), 16m23s of it in the promote-cycle step.
# Moving the whole step would have put any target past the 22m30s warning line,
# so its nine modules were split into three groups by test function count (169,
# 180 and 152), not by measured time. Group K keeps the step's name and job;
# the other two run as new steps, each guarded to one tests-system-python leg:
# step name -> (leg, module paths its body names). Each moved body is the kept
# body with its own module list, a pcm_ variable prefix, its own /tmp stem and
# a "part N" label. If budget-watch flags leg 25 or 15, move single modules
# between the three groups from that run's step timings.
# #11088 moved part 1 from leg 24 (28m44s of 30 minutes, run 48617668976) to
# leg 25, unchanged except for its guard.
# #11121 took part 1 off leg 25 (20.5 to 25 of 30 minutes on main; PR #10808's
# final CI run 48740129328 was cancelled inside part 1): part 1 keeps two of
# its modules and runs on leg 28, and part 3 runs the other two on leg 5.
# #11716 returned part 3 to tests-promote-stall-and-review, unguarded, after
# the kept step: tests-system-python (5) was cancelled at its 30-minute limit
# inside part 3 (runs 51019842909 and 51024282491), and every other leg was at
# a per-leg step cap. A leg of None below means the step runs unguarded in
# the job promote_10894_unguarded_job_id() returns: PROMOTE_10894_SOURCE_JOB_ID
# for part 3, PROMOTE_11761_PART_FOUR_JOB_ID for part 4.
# #11761 (budget-watch) split part 3 by test-function count: it keeps
# test_orchestrate_poll_promote_cycle.py (86), and test_promote_candidate_follow.py
# (47) runs in part 4, the last step of tests-release-and-log-analysis.
PROMOTE_10894_SOURCE_JOB_ID = "tests-promote-stall-and-review"
PROMOTE_10894_TARGET_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
PROMOTE_10894_SETUP_STEP = "Install Python CI dependencies"
PROMOTE_10894_SHARD_STEP = "System-Python test shard"
# Raised from 20: hosted runs were cancelled inside part 3 after #11716.
PROMOTE_10894_SOURCE_TIMEOUT_MINUTES = 30
# Legs 25 and 15 each carried two guarded steps before; this adds one each.
# Since #11121, leg 28 carries one other guarded step and leg 5 two.
# Leg 14 runs only the validation self-test step since #10884 (since #11156
# leg 4 runs it, and leg 14 runs three moved steps), and leg 29
# carries a #10628 step whose cap is two guarded steps, so neither is used.
PROMOTE_10894_MAX_GUARDED_STEPS_PER_LEG = 3
PROMOTE_10894_ORIGINAL_MODULES = (
	"tests/test_promote_main_cycle.py",
	"tests/test_apply_analysis_on_main.py",
	"tests/test_auto_release_stable.py",
	"tests/test_stable_hold.py",
	"tests/test_rollback_stable.py",
	"tests/test_orchestrate_poll_promote_cycle.py",
	"tests/test_implement_blocked_verdict_terminalizes.py",
	"tests/test_promote_candidate_follow.py",
	"tests/test_promote_cycle_infra_crash_escape.py",
)
PROMOTE_10894_KEPT_MODULES = (
	"tests/test_promote_main_cycle.py",
	"tests/test_stable_hold.py",
	"tests/test_implement_blocked_verdict_terminalizes.py",
)
# Dict order gives each step's part number (part() below), so part 4 must stay
# last. Parts with a leg run in ci.yml in this order; a leg of None (part 3
# since #11716, part 4 since #11761) runs unguarded in the job
# promote_10894_unguarded_job_id() returns.
MOVED_PROMOTE_10894_STEPS: dict[str, tuple[int | None, tuple[str, ...]]] = {
	"Promote cycle unit tests (moved part 1)": (
		28,
		(
			"tests/test_apply_analysis_on_main.py",
			"tests/test_promote_cycle_infra_crash_escape.py",
		),
	),
	"Promote cycle unit tests (moved part 2)": (
		15,
		(
			"tests/test_auto_release_stable.py",
			"tests/test_rollback_stable.py",
		),
	),
	# None: runs unguarded in PROMOTE_10894_SOURCE_JOB_ID since #11716.
	"Promote cycle unit tests (moved part 3)": (
		None,
		("tests/test_orchestrate_poll_promote_cycle.py",),
	),
	# None: runs unguarded in PROMOTE_11761_PART_FOUR_JOB_ID since #11761.
	"Promote cycle unit tests (moved part 4)": (
		None,
		("tests/test_promote_candidate_follow.py",),
	),
}
# #11121: leg 25 used 20.5 to 25 of its 30 minutes with part 1 on it, so no
# promote-cycle part may run there.
PROMOTE_11121_FULL_LEG = 25
# #11716: part 3 left leg 5, which keeps its two #10432 steps.
PROMOTE_11716_RETURNED_STEP = "Promote cycle unit tests (moved part 3)"
PROMOTE_11716_FORMER_LEG = 5
PROMOTE_11716_FORMER_LEG_KEPT_STEPS = (
	"Fingerprint state self-heal unit tests",
	"Review criss-cross clean merge and forward-merge dedupe tests",
)
# Budget-watch issue #11761: tests-promote-stall-and-review took 19m55s of its
# then 20-minute limit (run 51166988081), 15m49s of it in part 3, so part 3's
# smaller module moved to a new part 4 at the end of
# tests-release-and-log-analysis (no matrix, 4m37s of 20 in that run).
PROMOTE_11761_PART_FOUR_STEP = "Promote cycle unit tests (moved part 4)"
PROMOTE_11761_PART_FOUR_JOB_ID = "tests-release-and-log-analysis"
PROMOTE_11761_PART_FOUR_TIMEOUT_MINUTES = 20
PROMOTE_10894_MODULES_RE = re.compile(r"^(?P<prefix>pcm?)_modules=\(\n(?P<mods>.*?)\n\)$", re.MULTILINE | re.DOTALL)


def promote_10894_guard(name: str) -> str | None:
	"""The one-leg guard a step moved in #10894 carries, or None for any other step.

	A step whose leg is None (part 3 since #11716, part 4 since #11761) runs
	unguarded, in the job promote_10894_unguarded_job_id() returns, and has no guard.
	"""
	entry = MOVED_PROMOTE_10894_STEPS.get(name)
	if entry is None or entry[0] is None:
		return None
	return f"strategy.job-index == {entry[0]}"


def promote_10894_unguarded_job_id(name: str) -> str:
	"""The job an unguarded (leg None) moved promote-cycle step runs in."""
	if name == PROMOTE_11761_PART_FOUR_STEP:
		return PROMOTE_11761_PART_FOUR_JOB_ID
	return PROMOTE_10894_SOURCE_JOB_ID


def promote_10894_step_modules(step_run: str) -> tuple[str, ...]:
	"""The module paths in a promote-cycle step body's module array."""
	match = PROMOTE_10894_MODULES_RE.search(step_run)
	if match is None:
		raise AssertionError("no pc_modules/pcm_modules array in the step body")
	return tuple(line.strip() for line in match.group("mods").splitlines() if line.strip())


def promote_10894_normalised_body(step_run: str, part: int) -> str:
	"""A moved step body mapped back to the kept step's names and module list."""
	body = step_run.replace(f"promote-cycle part {part}", "promote-cycle")
	body = body.replace(f"/tmp/promote_cycle_part{part}_", "/tmp/promote_cycle_")
	body = re.sub(r"\bpcm_", "pc_", body)
	kept_array = "pc_modules=(\n" + "".join(f"  {module}\n" for module in PROMOTE_10894_KEPT_MODULES) + ")"
	return PROMOTE_10894_MODULES_RE.sub(lambda _match: kept_array, body, count=1)


class MovedPromote10894StepsContractTest(unittest.TestCase):
	"""The promote-cycle step's nine modules run once, split over five steps: the kept step and four moved parts (#10894, #11121, #11761)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def moved_step(self, name: str) -> dict:
		steps = self.owning_steps(name)
		self.assertEqual(len(steps), 1, name)
		return steps[0][1]

	@staticmethod
	def part(name: str) -> int:
		return list(MOVED_PROMOTE_10894_STEPS).index(name) + 1

	def test_union_is_the_original_nine_without_duplicates(self) -> None:
		groups = [PROMOTE_10894_KEPT_MODULES, *(modules for _leg, modules in MOVED_PROMOTE_10894_STEPS.values())]
		union = [module for group in groups for module in group]
		self.assertEqual(len(PROMOTE_10894_ORIGINAL_MODULES), 9)
		self.assertEqual(len(union), len(set(union)), union)
		self.assertCountEqual(union, PROMOTE_10894_ORIGINAL_MODULES)
		for module in union:
			with self.subTest(module=module):
				self.assertTrue((REPO_ROOT / module).is_file(), module)

	def test_kept_step_keeps_its_name_job_and_modules(self) -> None:
		owners = self.owning_steps(PROMOTE_CYCLE_STEP_NAME)
		self.assertEqual([owner for owner, _step in owners], [PROMOTE_10894_SOURCE_JOB_ID])
		step = owners[0][1]
		self.assertNotIn("if", step)
		self.assertEqual(promote_10894_step_modules(step["run"]), PROMOTE_10894_KEPT_MODULES)
		self.assertEqual(MOVED_POLL_GROUP_TWO_STEPS[PROMOTE_CYCLE_STEP_NAME][1], PROMOTE_10894_KEPT_MODULES)

	def test_each_moved_step_is_owned_only_by_the_system_python_job_and_guarded_to_its_leg(self) -> None:
		for name, (leg, modules) in MOVED_PROMOTE_10894_STEPS.items():
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				self.assertIsNone(promote_10432_guard(name))
				self.assertIsNone(poll_group_two_10587_guard(name))
				self.assertIsNone(heal_10628_guard(name))
				self.assertIsNone(poll_group_three_10662_guard(name))
				self.assertIsNone(release_10703_guard(name))
				self.assertIsNone(poll_group_zero_10695_guard(name))
				self.assertIsNone(hooks_10776_guard(name))
				self.assertIsNone(poll_group_four_10956_guard(name))
				owners = self.owning_steps(name)
				if leg is None:
					# #11716 / #11761: in a job with no matrix, so no guard.
					self.assertEqual([owner for owner, _step in owners], [promote_10894_unguarded_job_id(name)])
					step = owners[0][1]
					self.assertNotIn("if", step)
					self.assertIsNone(promote_10894_guard(name))
					self.assertEqual(promote_10894_step_modules(step["run"]), modules)
					continue
				self.assertEqual([owner for owner, _step in owners], [PROMOTE_10894_TARGET_JOB_ID])
				step = owners[0][1]
				# No guard would run the step on all 32 legs; the exact guard keeps it to one run.
				self.assertEqual(step.get("if"), f"strategy.job-index == {leg}")
				self.assertEqual(step.get("if"), promote_10894_guard(name))
				self.assertEqual(promote_10894_step_modules(step["run"]), modules)

	def test_legs_are_distinct_in_the_matrix_and_within_cap(self) -> None:
		job = self.jobs()[PROMOTE_10894_TARGET_JOB_ID]
		shards = job["strategy"]["matrix"]["system-python-shard"]
		# The leg that runs the validation self-test step takes no moved step;
		# read it from that step's guard so a later move of the step is tracked.
		selftest_steps = [step for step in job["steps"] if step.get("name") == VALIDATION_SELFTEST_STEP]
		self.assertEqual(len(selftest_steps), 1)
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(selftest_steps[0].get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		selftest_leg = int(selftest_match.group(1))
		legs = [leg for leg, _modules in MOVED_PROMOTE_10894_STEPS.values() if leg is not None]
		self.assertEqual(len(legs), len(set(legs)), legs)
		for name, (leg, _modules) in MOVED_PROMOTE_10894_STEPS.items():
			if leg is None:
				continue
			with self.subTest(step=name):
				# A guard naming a leg the matrix does not run would skip the step silently.
				self.assertIn(leg, shards)
				self.assertNotEqual(leg, selftest_leg, "that leg runs the validation self-test step (#10413)")
				guarded = [step.get("name") for step in job["steps"] if str(step.get("if", "")) == f"strategy.job-index == {leg}"]
				self.assertIn(name, guarded)
				# Since #11751 leg 15 also runs the #10956 unblock step;
				# MovedPollGroupFour10956StepsContractTest caps that step, and
				# MovedSystemPythonLegEleven11751UnblockContractTest pins leg 15's
				# exact guarded steps.
				own_guarded = [guarded_name for guarded_name in guarded if guarded_name not in MOVED_POLL_GROUP_FOUR_10956_STEPS]
				self.assertLessEqual(len(own_guarded), PROMOTE_10894_MAX_GUARDED_STEPS_PER_LEG, guarded)

	def test_moved_steps_run_after_the_setup_and_shard_steps(self) -> None:
		names = [step.get("name") for step in self.jobs()[PROMOTE_10894_TARGET_JOB_ID]["steps"]]
		self.assertIn(PROMOTE_10894_SETUP_STEP, names)
		self.assertIn(PROMOTE_10894_SHARD_STEP, names)
		positions = []
		# A step with leg None runs unguarded elsewhere: part 3 in the source job
		# (#11716, pinned by PromotePartThreeReturned11716ContractTest) and part 4
		# in tests-release-and-log-analysis (#11761, pinned by
		# PromotePartFourMoved11761ContractTest).
		for name, (leg, _modules) in MOVED_PROMOTE_10894_STEPS.items():
			if leg is None:
				continue
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(names.index(PROMOTE_10894_SETUP_STEP), names.index(name))
				self.assertLess(names.index(PROMOTE_10894_SHARD_STEP), names.index(name))
				positions.append(names.index(name))
		self.assertEqual(positions, sorted(positions))

	def test_moved_bodies_match_the_kept_body_apart_from_names(self) -> None:
		kept_run = promote_cycle_step()["run"]
		for name in MOVED_PROMOTE_10894_STEPS:
			with self.subTest(step=name):
				part = self.part(name)
				moved_run = self.moved_step(name)["run"]
				# The moved copy must not share the kept step's variables or /tmp files.
				self.assertNotRegex(moved_run, r"\bpc_")
				self.assertNotIn("/tmp/promote_cycle_shard_", moved_run)
				self.assertIn(f"/tmp/promote_cycle_part{part}_", moved_run)
				self.assertEqual(promote_10894_normalised_body(moved_run, part), kept_run)

	def test_moved_step_failing_shard_fails_with_prefixed_tail(self) -> None:
		for name in MOVED_PROMOTE_10894_STEPS:
			with self.subTest(step=name):
				body = promote_10894_normalised_body(self.moved_step(name)["run"], self.part(name))
				files = {n: {"txt": f"t{n}\n", "log": "ok\n", "rc": "0\n"} for n in range(4)}
				green = run_promote_cycle_judge(body, files)
				self.assertEqual(green.returncode, 0, green.stdout + green.stderr)
				files[2] = {"txt": "t2\n", "log": "::error::forged\nFAILED x\n", "rc": "1\n"}
				files[1] = {"txt": "t1\n", "log": "partial\n"}
				result = run_promote_cycle_judge(body, files)
				self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
				self.assertIn("::error::promote-cycle step shards failed: 1 2\n", result.stdout)
				tail = result.stdout[result.stdout.index("shard 2 failed; last 40 log lines"):]
				self.assertIn("| ::error::forged", tail)
				self.assertNotIn("\n::error::forged", tail)

	def test_moved_steps_use_no_action(self) -> None:
		for name in MOVED_PROMOTE_10894_STEPS:
			with self.subTest(step=name):
				self.assertNotIn("uses", self.moved_step(name))

	def test_no_promote_cycle_part_on_leg_25(self) -> None:
		guard = f"strategy.job-index == {PROMOTE_11121_FULL_LEG}"
		steps = self.jobs()[PROMOTE_10894_TARGET_JOB_ID]["steps"]
		on_leg = [step.get("name") for step in steps if str(step.get("if", "")) == guard]
		for name, (leg, _modules) in MOVED_PROMOTE_10894_STEPS.items():
			with self.subTest(step=name):
				self.assertNotEqual(leg, PROMOTE_11121_FULL_LEG)
				self.assertNotIn(name, on_leg)
		self.assertFalse([name for name in on_leg if str(name).startswith("Promote cycle unit tests")], on_leg)

	def test_jobs_keep_their_budgets_and_names(self) -> None:
		jobs = self.jobs()
		self.assertIn(PROMOTE_10894_SOURCE_JOB_ID, jobs)
		self.assertIn(PROMOTE_10894_TARGET_JOB_ID, jobs)
		source = jobs[PROMOTE_10894_SOURCE_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(source.get("timeout-minutes")), PROMOTE_10894_SOURCE_TIMEOUT_MINUTES)
		self.assertNotIn("strategy", source)
		self.assertNotIn("name", source)
		names = [step.get("name") for step in source["steps"]]
		self.assertEqual(
			names[names.index(PROMOTE_10894_SETUP_STEP) + 1 :],
			[PROMOTE_10432_REMAINING_STEP, PROMOTE_11716_RETURNED_STEP],
		)
		target = jobs[PROMOTE_10894_TARGET_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(target.get("timeout-minutes")), SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459)
		self.assertGreaterEqual(len(target["strategy"]["matrix"]["system-python-shard"]), SYSTEM_PYTHON_10375_MIN_SHARDS)

	def test_promote_11144_timing_comments_name_the_monitor(self) -> None:
		"""Parts 1, 3 and 4 cite budget-watch as the timing check (#11144): leg 28, tests-promote-stall-and-review since #11716 and tests-release-and-log-analysis since #11761."""
		text = expanded_ci_text()
		self.assertNotIn("main-branch time was not read", text)
		lines = text.splitlines()
		for name in ("Promote cycle unit tests (moved part 1)", "Promote cycle unit tests (moved part 3)", PROMOTE_11761_PART_FOUR_STEP):
			with self.subTest(step=name):
				self.assertIn(name, MOVED_PROMOTE_10894_STEPS)
				index = next(i for i, line in enumerate(lines) if line.strip() == f"- name: {name}")
				comment: list[str] = []
				for line in reversed(lines[:index]):
					if not line.strip().startswith("#"):
						break
					comment.append(line)
				block = " ".join(comment)
				self.assertIn("#11144", block)
				self.assertIn("budget-watch", block)


# Budget-watch issue #11155: orchestrate-poll (3)'s "Orchestrate poll process
# unit tests" slice took 22m45s of its 30 minutes (run 48865693539) and no
# group-pinned step was left to move. scripts/ci_poll_test_subsets.py takes
# every post-fast-fail test at sorted index i with i % 6 == 5 out of the group
# round-robin; tests-system-python legs 4, 10, 19 and 23 run that offload
# subset in "Orchestrate poll process offloaded unit tests", one
# `NR % total == n` share per leg, sharded locally like the poll step.
# Budget-watch issue #11291 (run 49336800990, orchestrate-poll (1)'s slice
# 22m26s of 23m08s) widened it: i % 3 == 2 (about 1/3) on eight legs, adding
# 9, 16, 18 and 22. Budget-watch issue #11659 (run 50898643745,
# orchestrate-poll (4) 23m18s of 30 minutes) widened it again: i % 2 == 1
# (about 1/2) on twelve legs, adding 1, 2, 6 and 27. The constant names keep
# their #11155 suffix.
POLL_OFFLOAD_11155_STEP = "Orchestrate poll process offloaded unit tests"
POLL_OFFLOAD_11155_DERIVE_STEP = "Derive orchestrate poll test subsets"
POLL_OFFLOAD_11155_TARGET_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
POLL_OFFLOAD_11155_SHARD_STEP = "System-Python test shard"
# Widened from [4, 10, 19, 23] by #11291 and #11659; leg 10 replaced by leg
# 13 in #11716; leg 18 replaced by leg 31 in #12278 (list re-sorted).
POLL_OFFLOAD_11155_LEGS = [1, 2, 4, 6, 9, 13, 16, 19, 22, 23, 27, 31]
POLL_OFFLOAD_11155_GUARD = " || ".join(f"strategy.job-index == {leg}" for leg in POLL_OFFLOAD_11155_LEGS)
# The poll job's ordered step names when #11155 landed; #11155 renamed, added
# and removed none of them.
POLL_OFFLOAD_11155_POLL_STEP_NAMES = [
	"Checkout repository",
	"Verify the final-CI merge ref is current",
	"Setup Python",
	"Install Python CI dependencies",
	"Derive orchestrate poll test subsets",
	"Orchestrate poll implementation-failed regression fast-fail",
	"Orchestrate poll process unit tests",
	"Prebuilt sandbox image tests",
	"Review sandbox image build retry tests",
	"Judge Semble prefetch contract test",
	"Review Semble contract test",
	"Clarify sandbox base image pre-seed tests (#6985)",
	"Tracking issue comment cap tests",
]
POLL_OFFLOAD_11155_LEG_AWK_RE = re.compile(
	r"""awk -v n="\$\{offload_leg\}" -v total="\$\{offload_legs\}" '(?P<expr>[^']+)'"""
)


def poll_offload_11155_step() -> dict:
	return ci_workflow_step_10662(POLL_OFFLOAD_11155_STEP)


def poll_offload_11155_awk(lines: list[str], total: int, n: int, expression: str) -> list[str]:
	result = subprocess.run(
		["awk", "-v", f"n={n}", "-v", f"total={total}", expression],
		input="".join(f"{line}\n" for line in lines),
		capture_output=True,
		text=True,
		check=True,
	)
	return [line for line in result.stdout.splitlines() if line]


class PollSliceOffload11155ContractTest(unittest.TestCase):
	"""A fixed 1/2 of the poll module runs on twelve tests-system-python legs, every test once (#11155, #11291, #11659)."""

	def setUp(self) -> None:
		self.subsets = load_poll_subsets_script_11155()
		self.jobs = yaml.safe_load(expanded_ci_text())["jobs"]

	def post_fast_fail(self, names: list[str]) -> list[str]:
		return [name for name in names if not name.startswith(self.subsets.FAST_FAIL_PREFIX)]

	def test_selection_partitions_the_real_module(self) -> None:
		names = self.subsets.collect_test_names(POLL_MODULE)
		fast_fail, remaining, offload = self.subsets.select_subsets(names)
		self.assertEqual(self.subsets.FAST_FAIL_PREFIX, "test_implementation_failed_")
		self.assertTrue(fast_fail and remaining and offload)
		for left, right in ((fast_fail, remaining), (fast_fail, offload), (remaining, offload)):
			self.assertFalse(set(left) & set(right))
		self.assertCountEqual(fast_fail + remaining + offload, names)
		self.assertEqual(len(names), len(set(names)))
		post = self.post_fast_fail(names)
		self.assertEqual(offload, post[1::2])
		self.assertEqual((self.subsets.OFFLOAD_MODULUS, self.subsets.OFFLOAD_RESIDUE), (2, 1))
		self.assertGreaterEqual(len(offload), len(post) / 4)
		self.assertLessEqual(len(offload), len(post) / 2)

	def test_groups_and_offload_legs_run_every_test_exactly_once(self) -> None:
		names = self.subsets.collect_test_names(POLL_MODULE)
		post = self.post_fast_fail(names)
		step_run = poll_offload_11155_step()["run"]
		leg_match = POLL_OFFLOAD_11155_LEG_AWK_RE.search(step_run)
		self.assertIsNotNone(leg_match, "offload-leg awk split not found in the offload step")
		leg_expression = leg_match.group("expr").strip()
		self.assertEqual(leg_expression, "NR % total == n")
		offload_shard_match = SHARD_AWK_RE.search(step_run)
		self.assertIsNotNone(offload_shard_match, "shard awk split not found in the offload step")
		offload_shard_expression = offload_shard_match.group("expr").strip()
		with tempfile.TemporaryDirectory(prefix="test_poll_offload_11155_") as out_dir:
			result = subprocess.run(
				["python3", str(POLL_SUBSETS_SCRIPT_11155), "--module", str(POLL_MODULE), "--out-dir", out_dir],
				capture_output=True,
				text=True,
				check=False,
				env={**__import__("os").environ, "PYTHONDONTWRITEBYTECODE": "1"},
			)
			self.assertEqual(result.returncode, 0, result.stderr)
			self.assertIn("orchestrate-poll subsets: fast_fail=", result.stdout)
			fast_fail = Path(out_dir, "orchestrate_poll_fast_fail_tests.txt").read_text(encoding="utf-8").split()
			remaining = Path(out_dir, "orchestrate_poll_remaining_tests.txt").read_text(encoding="utf-8").split()
			offload = Path(out_dir, "orchestrate_poll_offload_tests.txt").read_text(encoding="utf-8").split()
		self.assertEqual(fast_fail, [name for name in names if name not in set(post)])
		collected: list[str] = []
		groups = poll_group_count()
		# Each helper re-parses ci.yml, so read both expressions once.
		poll_group_expression = group_awk_expression()
		poll_shard_expression = shard_awk_expression()
		for group in range(groups):
			group_lines = poll_offload_11155_awk(remaining, groups, group, poll_group_expression)
			for shard in range(4):
				collected.extend(poll_offload_11155_awk(group_lines, 4, shard, poll_shard_expression))
		legs = len(POLL_OFFLOAD_11155_LEGS)
		for leg in range(legs):
			leg_lines = poll_offload_11155_awk(offload, legs, leg, leg_expression)
			self.assertTrue(leg_lines, f"offload leg {leg} would have no tests")
			for shard in range(4):
				collected.extend(poll_offload_11155_awk(leg_lines, 4, shard, offload_shard_expression))
		self.assertEqual(len(collected), len(set(collected)), "a test ran in more than one group, leg or shard")
		self.assertCountEqual(collected, post)

	def test_derive_step_calls_the_shared_script(self) -> None:
		derive = poll_job_step(POLL_OFFLOAD_11155_DERIVE_STEP)
		self.assertNotIn("if", derive)
		self.assertIn("python3 scripts/ci_poll_test_subsets.py", derive["run"])
		self.assertIn("--module tests/test_orchestrate_poll_process.py --out-dir /tmp", derive["run"])
		self.assertIn(POLL_OFFLOAD_11155_DERIVE_STEP, POLL_JOB_UNGUARDED_STEPS)
		self.assertTrue(POLL_SUBSETS_SCRIPT_11155.is_file())

	def test_offload_step_is_owned_by_system_python_and_guarded_to_its_legs(self) -> None:
		owners = [
			job_id
			for job_id, job in self.jobs.items()
			for step in job.get("steps", [])
			if step.get("name") == POLL_OFFLOAD_11155_STEP
		]
		self.assertEqual(owners, [POLL_OFFLOAD_11155_TARGET_JOB_ID])
		step = poll_offload_11155_step()
		self.assertEqual(step.get("if"), POLL_OFFLOAD_11155_GUARD)
		guard_legs = [int(leg) for leg in re.findall(r"strategy\.job-index == (\d+)", step["if"])]
		self.assertEqual(guard_legs, POLL_OFFLOAD_11155_LEGS)
		self.assertEqual([int(leg) for leg in step["env"]["CI_POLL_OFFLOAD_LEGS"].split()], POLL_OFFLOAD_11155_LEGS)
		shards = self.jobs[POLL_OFFLOAD_11155_TARGET_JOB_ID]["strategy"]["matrix"]["system-python-shard"]
		for leg in guard_legs:
			self.assertLess(leg, len(shards))
			self.assertIn(leg, shards)
		names = [s.get("name") for s in self.jobs[POLL_OFFLOAD_11155_TARGET_JOB_ID]["steps"]]
		self.assertLess(names.index(POLL_OFFLOAD_11155_SHARD_STEP), names.index(POLL_OFFLOAD_11155_STEP))
		self.assertNotIn(POLL_OFFLOAD_11155_STEP, GROUP_PINNED_STEPS)
		self.assertNotIn(POLL_OFFLOAD_11155_STEP, LAST_GROUP_PINNED_STEPS)
		self.assertNotIn("uses", step)

	def test_offload_step_env(self) -> None:
		env = poll_offload_11155_step()["env"]
		self.assertEqual(env["CI_POLL_TEST_SHARDS"], "${{ vars.CI_POLL_TEST_SHARDS || '4' }}")
		self.assertEqual(env["CI_POLL_OFFLOAD_SHARD_INDEX"], "${{ strategy.job-index }}")
		self.assertEqual(env["CI_POLL_OFFLOAD_LEGS"], "1 2 4 6 9 13 16 19 22 23 27 31")
		self.assertEqual(env["CI_POLL_OFFLOAD_PYTHON"], "${{ steps.poll_offload_python.outputs.python-path }}")

	def test_offload_step_runs_on_python_3_12_without_touching_path(self) -> None:
		"""The offloaded tests keep orchestrate-poll's 3.12; the job keeps /usr/bin/python3 (#9233)."""
		steps = self.jobs[POLL_OFFLOAD_11155_TARGET_JOB_ID]["steps"]
		names = [s.get("name") for s in steps]
		setup = steps[names.index(POLL_OFFLOAD_11155_STEP) - 1]
		self.assertEqual(setup.get("name"), "Setup Python 3.12 for offloaded orchestrate poll tests")
		self.assertEqual(setup.get("id"), "poll_offload_python")
		self.assertEqual(setup.get("if"), POLL_OFFLOAD_11155_GUARD)
		self.assertEqual(setup.get("uses"), poll_job_step("Setup Python").get("uses"))
		self.assertEqual(str(setup["with"]["python-version"]), str(poll_job_step("Setup Python")["with"]["python-version"]))
		self.assertEqual(str(setup["with"]["update-environment"]).lower(), "false")
		step_run = poll_offload_11155_step()["run"]
		venv_path = step_run.index('export PATH="${offload_venv}/bin:${PATH}"')
		self.assertLess(step_run.index('"${offload_python}" -m venv "${offload_venv}"'), venv_path)
		self.assertLess(venv_path, step_run.index('[ "${offload_python_version}" != "3.12" ]'))
		self.assertLess(step_run.index('[ "${offload_python_version}" != "3.12" ]'), step_run.index("python3 scripts/ci_poll_test_subsets.py"))

	def test_offload_shard_block_is_the_poll_steps_copy(self) -> None:
		"""The copied shard, reap and judge block must not drift from the poll step's."""

		def block(run: str) -> list[str]:
			tail = run[run.index("rm -f /tmp/poll_shard_"):]
			return [line.strip() for line in tail.splitlines() if line.strip() and not line.strip().startswith("#")]

		offload = poll_offload_11155_step()["run"].replace("orchestrate_poll_offload_leg_tests.txt", "orchestrate_poll_group_tests.txt")
		self.assertEqual(block(offload), block(poll_step()["run"]))

	def test_offload_step_judges_like_the_poll_step(self) -> None:
		step_run = poll_offload_11155_step()["run"]
		self.assertEqual(run_shard_judge(step_run, green_shards()).returncode, 0)
		failing = green_shards()
		failing[1] = {"txt": "test_a\n", "log": "  FAIL  test_a: boom\n", "rc": "1\n"}
		result = run_shard_judge(step_run, failing)
		self.assertNotEqual(result.returncode, 0)
		self.assertIn("orchestrate-poll failing test:", result.stdout)
		self.assertIn(COUNT_LINE, result.stdout)
		no_log = green_shards()
		no_log[2] = {"txt": "test_b\n", "rc": "0\n"}
		self.assertNotEqual(run_shard_judge(step_run, no_log).returncode, 0)
		bad_rc = green_shards()
		bad_rc[3] = {"txt": "test_c\n", "log": "ok\n", "rc": "abc\n"}
		self.assertNotEqual(run_shard_judge(step_run, bad_rc).returncode, 0)
		self.assertIn('|| echo 1', step_run)
		self.assertIn("''|*[!0-9]*) shard_rc=1 ;;", step_run)
		self.assertIn("rm -f /tmp/poll_shard_*.txt /tmp/poll_shard_*.log /tmp/poll_shard_*.rc", step_run)
		self.assertLess(step_run.index('wait "${shard_pid}"'), step_run.index("shard_failures=0"))
		judge = step_run.index("shard_failures=0")
		loop_end = step_run.index("\ndone\n", judge)
		self.assertLess(loop_end, step_run.index('echo "::error::${shard_failure_summary}"'))
		self.assertIn("grep -a -E '^  FAIL  [A-Za-z0-9_]+:'", step_run)
		invalid = step_run.index("Invalid orchestrate-poll offload leg")
		self.assertLess(invalid, step_run.index('awk -v n="${offload_leg}"'))
		self.assertLess(step_run.index("python3 scripts/ci_poll_test_subsets.py"), step_run.index('awk -v n="${offload_leg}"'))
		self.assertIn("is not a positive integer", step_run)

	def test_offload_step_rejects_a_leg_missing_from_the_list(self) -> None:
		step_run = poll_offload_11155_step()["run"]
		start = step_run.index("read -r -a offload_leg_list")
		end = step_run.index("\nfi\n", step_run.index("Invalid orchestrate-poll offload leg")) + len("\nfi\n")
		check = step_run[start:end] + 'echo "leg=${offload_leg} of=${offload_legs}"\n'
		for index, expected in (("4", "leg=0 of=4"), ("19", "leg=2 of=4"), ("23", "leg=3 of=4")):
			with self.subTest(index=index):
				result = subprocess.run(
					["bash", "-c", f"set -euo pipefail\n{check}"],
					capture_output=True,
					text=True,
					check=False,
					env={"PATH": "/usr/bin:/bin", "CI_POLL_OFFLOAD_LEGS": "4 10 19 23", "CI_POLL_OFFLOAD_SHARD_INDEX": index},
				)
				self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
				self.assertIn(expected, result.stdout)
		result = subprocess.run(
			["bash", "-c", f"set -euo pipefail\n{check}"],
			capture_output=True,
			text=True,
			check=False,
			env={"PATH": "/usr/bin:/bin", "CI_POLL_OFFLOAD_LEGS": "4 10 19 23", "CI_POLL_OFFLOAD_SHARD_INDEX": "5"},
		)
		self.assertNotEqual(result.returncode, 0)
		self.assertIn("::error::Invalid orchestrate-poll offload leg", result.stdout)

	def test_poll_job_is_otherwise_unchanged(self) -> None:
		poll_job = self.jobs[POLL_JOB_ID]
		self.assertEqual(poll_job["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])
		self.assertEqual(_poll_hosted_max_parallel(poll_job["strategy"]["max-parallel"]), 3)
		self.assertEqual(hosted_timeout_minutes(poll_job["timeout-minutes"]), POLL_JOB_TIMEOUT_MINUTES)
		# POLL_OFFLOAD_11155_POLL_STEP_NAMES stays as the #11155 record; #11181
		# moved group 2's three pinned steps out of the poll job, and #11196
		# moved group 0's fast-fail step. #11763 appended the two moved heal
		# parts at the end of the job on purpose; #12288 moved part 3 on to
		# tests-heal-plan-and-validation, and #12287 moved part 2 to
		# tests-system-python leg 14, so no heal part is appended now.
		self.assertEqual(
			[step.get("name") for step in poll_job["steps"]],
			[
				name
				for name in POLL_OFFLOAD_11155_POLL_STEP_NAMES
				if name not in MOVED_POLL_GROUP_TWO_11181_STEPS and name not in MOVED_POLL_GROUP_ZERO_11196_STEPS
			]
			+ list(HEAL_11763_MOVED_PARTS),
		)
		poll_run = poll_step()["run"]
		self.assertNotIn("offload", poll_run)
		self.assertIn("/tmp/orchestrate_poll_remaining_tests.txt", poll_run)
		target = self.jobs[POLL_OFFLOAD_11155_TARGET_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(target.get("timeout-minutes")), SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459)

	def test_script_fails_on_an_empty_subset(self) -> None:
		cases = {
			"no_fast_fail": "def test_a():\n\tpass\n\ndef test_b():\n\tpass\n",
			"only_fast_fail": "def test_implementation_failed_a():\n\tpass\n",
			"no_offload": "def test_implementation_failed_a():\n\tpass\n\ndef test_b():\n\tpass\n",
			"duplicate_name": "def test_implementation_failed_a():\n\tpass\n" + "\ndef test_b():\n\tpass\n" * 7,
		}
		for label, source in cases.items():
			with self.subTest(case=label), tempfile.TemporaryDirectory(prefix="test_poll_offload_11155_") as tmp:
				module = Path(tmp, "test_fake.py")
				module.write_text(source, encoding="utf-8")
				with self.assertRaises(SystemExit) as raised:
					self.subsets.main(["--module", str(module), "--out-dir", tmp])
				self.assertNotIn(raised.exception.code, (0, None))
				self.assertFalse(Path(tmp, "orchestrate_poll_remaining_tests.txt").exists())


# Steps moved out of orchestrate-poll group 2, which took 23m53s of its 30
# minutes on main (run 48923888257, budget-watch issue #11181): step name ->
# (tests-system-python leg, module paths its body names). That run's step
# timings were read: poll slice 23m05s, review sandbox build retry 0m17s,
# tracking comment cap 0m17s, prebuilt sandbox image under 4s. All three
# moved, one step per leg, after the leg's shard: build retry to leg 0
# (19m55s of headroom in that run), tracking cap to leg 24 (19m41s) and
# prebuilt image to leg 12 (18m05s). Every leg had already taken a moved
# step, so these share three #10662 legs; legs 6, 13, 16 and 27 sit at their
# #10956, #10662, #10695 or #10628 caps, leg 7 took two steps in the #10884
# swap, legs 4, 10, 19 and 23 run the #11155 offload, legs 5, 15, 25 and 28
# carry promote-cycle parts and leg 31 failed in that run. Names and bodies
# are unchanged; only the guards changed. Group 2 now runs only its poll
# slice.
POLL_GROUP_TWO_11181_SOURCE_GROUP = 2
POLL_GROUP_TWO_11181_TARGET_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
POLL_GROUP_TWO_11181_SETUP_STEP = "Install Python CI dependencies"
POLL_GROUP_TWO_11181_SHARD_STEP = "System-Python test shard"
# #10432 steps (one or two), the #10662 step, and one step moved here.
POLL_GROUP_TWO_11181_MAX_GUARDED_STEPS_PER_LEG = 4
POLL_GROUP_TWO_11181_PREBUILT_STEP = "Prebuilt sandbox image tests"
POLL_GROUP_TWO_11181_RETRY_STEP = "Review sandbox image build retry tests"
POLL_GROUP_TWO_11181_TRACKING_STEP = "Tracking issue comment cap tests"
# Dict order is the steps' order in ci.yml.
MOVED_POLL_GROUP_TWO_11181_STEPS: dict[str, tuple[int, tuple[str, ...]]] = {
	POLL_GROUP_TWO_11181_PREBUILT_STEP: (12, ("tests/test_sandbox_image.py",)),
	POLL_GROUP_TWO_11181_RETRY_STEP: (0, ("tests/test_review_sandbox_build_retry.py",)),
	POLL_GROUP_TWO_11181_TRACKING_STEP: (24, MOVED_HEAL_10200_STEPS[POLL_GROUP_TWO_11181_TRACKING_STEP][1]),
}


def poll_group_two_11181_guard(name: str) -> str | None:
	"""The one-leg guard a step moved in #11181 carries, or None for any other step."""
	entry = MOVED_POLL_GROUP_TWO_11181_STEPS.get(name)
	if entry is None:
		return None
	return f"strategy.job-index == {entry[0]}"


def poll_group_two_11181_owner(name: str) -> str:
	"""The job that owns a step once pinned to orchestrate-poll group 2 or 3 (#10662, #11181)."""
	if name in MOVED_POLL_GROUP_TWO_11181_STEPS:
		return POLL_GROUP_TWO_11181_TARGET_JOB_ID
	return poll_group_three_10662_owner(name)


class MovedPollGroupTwo11181StepsContractTest(unittest.TestCase):
	"""Group 2's three pinned steps run once, each on one tests-system-python leg (#11181)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_registry_covers_the_three_moved_steps(self) -> None:
		self.assertEqual(
			list(MOVED_POLL_GROUP_TWO_11181_STEPS),
			[POLL_GROUP_TWO_11181_PREBUILT_STEP, POLL_GROUP_TWO_11181_RETRY_STEP, POLL_GROUP_TWO_11181_TRACKING_STEP],
		)
		self.assertEqual(list(MOVED_POLL_GROUP_TWO_11181_STEPS), POLL_GROUP_TWO_10587_KEPT_STEPS)
		self.assertEqual(POLL_GROUP_TWO_11181_TARGET_JOB_ID, "tests-system-python")

	def test_each_step_is_owned_only_by_the_system_python_job(self) -> None:
		for name in MOVED_POLL_GROUP_TWO_11181_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[POLL_GROUP_TWO_11181_TARGET_JOB_ID],
				)
				self.assertEqual(poll_group_two_11181_owner(name), POLL_GROUP_TWO_11181_TARGET_JOB_ID)

	def test_each_step_is_guarded_to_its_leg(self) -> None:
		# A leftover poll-group guard, or none, would run the step on the
		# wrong leg or on all 32; the exact guard keeps it to one run.
		for name, (leg, _modules) in MOVED_POLL_GROUP_TWO_11181_STEPS.items():
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				self.assertNotIn(name, LAST_GROUP_PINNED_STEPS)
				self.assertIsNone(promote_10432_guard(name))
				self.assertIsNone(poll_group_two_10587_guard(name))
				self.assertIsNone(heal_10628_guard(name))
				self.assertIsNone(poll_group_three_10662_guard(name))
				self.assertIsNone(poll_group_zero_10695_guard(name))
				self.assertIsNone(release_10703_guard(name))
				self.assertIsNone(hooks_10776_guard(name))
				self.assertIsNone(poll_group_four_10956_guard(name))
				self.assertIsNone(promote_10894_guard(name))
				steps = self.owning_steps(name)
				self.assertEqual(len(steps), 1)
				self.assertEqual(steps[0][1].get("if"), f"strategy.job-index == {leg}")
				self.assertEqual(steps[0][1].get("if"), poll_group_two_11181_guard(name))

	def test_legs_are_distinct_in_the_matrix_and_avoid_reserved_legs(self) -> None:
		job = self.jobs()[POLL_GROUP_TWO_11181_TARGET_JOB_ID]
		shards = job["strategy"]["matrix"]["system-python-shard"]
		# The leg that runs the validation self-test step takes no moved step;
		# read it from that step's guard so a later move of the step is tracked.
		selftest_steps = [step for step in job["steps"] if step.get("name") == VALIDATION_SELFTEST_STEP]
		self.assertEqual(len(selftest_steps), 1)
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(selftest_steps[0].get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		selftest_leg = int(selftest_match.group(1))
		promote_legs = {leg for leg, _modules in MOVED_PROMOTE_10894_STEPS.values() if leg is not None} | {PROMOTE_11121_FULL_LEG}
		group_three_legs = {leg for leg, _modules in MOVED_POLL_GROUP_THREE_10662_STEPS.values()}
		legs = [leg for leg, _modules in MOVED_POLL_GROUP_TWO_11181_STEPS.values()]
		self.assertEqual(len(legs), len(set(legs)), legs)
		for name, (leg, _modules) in MOVED_POLL_GROUP_TWO_11181_STEPS.items():
			with self.subTest(step=name):
				# A guard naming a leg the matrix does not run would skip the step silently.
				self.assertIn(leg, shards)
				self.assertNotEqual(leg, selftest_leg, "that leg runs the validation self-test step (#10413)")
				self.assertNotEqual(leg, SYSTEM_PYTHON_10884_SOURCE_LEG, "that leg took two steps in the #10884 swap")
				self.assertNotIn(leg, POLL_OFFLOAD_11155_LEGS, "that leg runs the #11155 poll offload")
				self.assertNotIn(leg, promote_legs, "that leg carries a promote-cycle part (#10894, #11121)")
				self.assertIn(leg, group_three_legs, "#11181 shares only #10662 legs")
				guarded = [step.get("name") for step in job["steps"] if str(step.get("if", "")) == f"strategy.job-index == {leg}"]
				self.assertLessEqual(len(guarded), POLL_GROUP_TWO_11181_MAX_GUARDED_STEPS_PER_LEG, guarded)
				self.assertIn(name, guarded)
				self.assertEqual([guarded_name for guarded_name in guarded if guarded_name in MOVED_POLL_GROUP_TWO_11181_STEPS], [name])

	def test_moved_steps_run_after_the_setup_and_shard_steps_in_order(self) -> None:
		names = [step.get("name") for step in self.jobs()[POLL_GROUP_TWO_11181_TARGET_JOB_ID]["steps"]]
		self.assertIn(POLL_GROUP_TWO_11181_SETUP_STEP, names)
		self.assertIn(POLL_GROUP_TWO_11181_SHARD_STEP, names)
		positions = []
		for name in MOVED_POLL_GROUP_TWO_11181_STEPS:
			with self.subTest(step=name):
				self.assertIn(name, names)
				self.assertLess(names.index(POLL_GROUP_TWO_11181_SETUP_STEP), names.index(name))
				self.assertLess(names.index(POLL_GROUP_TWO_11181_SHARD_STEP), names.index(name))
				positions.append(names.index(name))
		self.assertEqual(positions, sorted(positions), "the moved steps keep their old order")

	def test_each_step_still_names_its_modules(self) -> None:
		for name, (_leg, modules) in MOVED_POLL_GROUP_TWO_11181_STEPS.items():
			steps = self.owning_steps(name)
			self.assertEqual(len(steps), 1, name)
			self.assertTrue(modules, name)
			for module in modules:
				with self.subTest(step=name, module=module):
					self.assertTrue((REPO_ROOT / module).is_file(), module)
					self.assertIn(module, steps[0][1]["run"])

	def test_each_step_uses_no_action(self) -> None:
		for name in MOVED_POLL_GROUP_TWO_11181_STEPS:
			with self.subTest(step=name):
				for _owner, step in self.owning_steps(name):
					self.assertNotIn("uses", step)

	def test_moved_steps_left_the_poll_job(self) -> None:
		poll_names = {step.get("name") for step in self.jobs()[POLL_JOB_ID]["steps"]}
		for name in MOVED_POLL_GROUP_TWO_11181_STEPS:
			with self.subTest(step=name):
				self.assertNotIn(name, poll_names)

	def test_group_two_guards_no_step(self) -> None:
		source_guard = f"strategy.job-index == {POLL_GROUP_TWO_11181_SOURCE_GROUP}"
		group_two_guarded = [
			step.get("name")
			for step in self.jobs()[POLL_JOB_ID]["steps"]
			if str(step.get("if", "")) == source_guard
		]
		# #11763 added heal part 2 to group 2 on purpose; #12287 moved it to
		# tests-system-python leg 14, so no heal part is guarded to group 2 now.
		self.assertEqual(group_two_guarded, heal_11763_parts_in_group(POLL_GROUP_TWO_11181_SOURCE_GROUP))
		self.assertEqual(
			[name for name, group in GROUP_PINNED_STEPS.items() if group == POLL_GROUP_TWO_11181_SOURCE_GROUP],
			heal_11763_parts_in_group(POLL_GROUP_TWO_11181_SOURCE_GROUP),
		)

	def test_jobs_keep_their_budgets_and_matrices(self) -> None:
		jobs = self.jobs()
		self.assertEqual(hosted_timeout_minutes(jobs[POLL_JOB_ID].get("timeout-minutes")), POLL_JOB_TIMEOUT_MINUTES)
		self.assertEqual(jobs[POLL_JOB_ID]["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])
		target = jobs[POLL_GROUP_TWO_11181_TARGET_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(target.get("timeout-minutes")), SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459)
		self.assertGreaterEqual(len(target["strategy"]["matrix"]["system-python-shard"]), SYSTEM_PYTHON_10375_MIN_SHARDS)


# Budget-watch issue #11196: orchestrate-poll (0) took 23m19s of its 30
# minutes (run 48963765188: poll slice 21m05s, fast-fail 2m01s). The slice is
# matrix-split and cannot move unchanged, so the fast-fail step, the only step
# pinned to group 0, moved to tests-system-python leg 4: step name -> (leg,
# module paths its body names). Leg 4 runs the #11155 offload, so it already
# builds orchestrate-poll's Python 3.12 venv, and it had the most headroom of
# the four offload legs in that run. The name and the two test lines are
# unchanged; the body gained a fail-closed venv/3.12 prelude and re-derives
# the subset lists itself (#9214). Group 0 now pins no step.
POLL_GROUP_ZERO_11196_SOURCE_GROUP = 0
POLL_GROUP_ZERO_11196_TARGET_JOB_ID = SYSTEM_PYTHON_JOB_ID_10587
POLL_GROUP_ZERO_11196_SETUP_STEP = "Install Python CI dependencies"
POLL_GROUP_ZERO_11196_SHARD_STEP = "System-Python test shard"
# Two #10432 steps, the #10956 step and the step moved here.
POLL_GROUP_ZERO_11196_MAX_GUARDED_STEPS_PER_LEG = 4
POLL_GROUP_ZERO_11196_VENV_LINE_RE = re.compile(r'(?m)^\s*(?:offload_venv|poll_fast_fail_venv)="(?P<path>[^"]+)"\s*$')
MOVED_POLL_GROUP_ZERO_11196_STEPS: dict[str, tuple[int, tuple[str, ...]]] = {
	POLL_GROUP_ZERO_9214_FAST_FAIL_STEP: (4, ("tests/test_orchestrate_poll_process.py",)),
}


def poll_group_zero_11196_guard(name: str) -> str | None:
	"""The one-leg guard a step moved in #11196 carries, or None for any other step."""
	entry = MOVED_POLL_GROUP_ZERO_11196_STEPS.get(name)
	if entry is None:
		return None
	return f"strategy.job-index == {entry[0]}"


def poll_group_zero_11196_owner(name: str) -> str:
	"""The job that owns a step once pinned to orchestrate-poll group 0 (#11196)."""
	if name in MOVED_POLL_GROUP_ZERO_11196_STEPS:
		return POLL_GROUP_ZERO_11196_TARGET_JOB_ID
	return POLL_JOB_ID


class MovedPollGroupZero11196FastFailContractTest(unittest.TestCase):
	"""The fast-fail subset runs once, on tests-system-python leg 4, on Python 3.12 (#11196)."""

	def jobs(self) -> dict:
		return yaml.safe_load(expanded_ci_text())["jobs"]

	def owning_steps(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def fast_fail_step(self) -> dict:
		steps = self.owning_steps(POLL_GROUP_ZERO_9214_FAST_FAIL_STEP)
		self.assertEqual(len(steps), 1)
		return steps[0][1]

	def test_registry_covers_the_fast_fail_step(self) -> None:
		self.assertEqual(list(MOVED_POLL_GROUP_ZERO_11196_STEPS), [POLL_GROUP_ZERO_9214_FAST_FAIL_STEP])
		self.assertEqual(POLL_GROUP_ZERO_11196_TARGET_JOB_ID, "tests-system-python")

	def test_step_is_owned_only_by_the_system_python_job(self) -> None:
		poll_names = {step.get("name") for step in self.jobs()[POLL_JOB_ID]["steps"]}
		for name in MOVED_POLL_GROUP_ZERO_11196_STEPS:
			with self.subTest(step=name):
				self.assertEqual(
					[owner for owner, _step in self.owning_steps(name)],
					[POLL_GROUP_ZERO_11196_TARGET_JOB_ID],
				)
				self.assertEqual(poll_group_zero_11196_owner(name), POLL_GROUP_ZERO_11196_TARGET_JOB_ID)
				self.assertNotIn(name, poll_names)

	def test_step_is_guarded_to_an_offload_leg(self) -> None:
		job = self.jobs()[POLL_GROUP_ZERO_11196_TARGET_JOB_ID]
		shards = job["strategy"]["matrix"]["system-python-shard"]
		# The leg that runs the validation self-test step takes no moved step;
		# read it from that step's guard so a later move of the step is tracked.
		selftest_steps = [step for step in job["steps"] if step.get("name") == VALIDATION_SELFTEST_STEP]
		self.assertEqual(len(selftest_steps), 1)
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(selftest_steps[0].get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		promote_legs = {leg for leg, _modules in MOVED_PROMOTE_10894_STEPS.values() if leg is not None} | {PROMOTE_11121_FULL_LEG}
		step = self.fast_fail_step()
		for name, (leg, _modules) in MOVED_POLL_GROUP_ZERO_11196_STEPS.items():
			with self.subTest(step=name):
				self.assertNotIn(name, GROUP_PINNED_STEPS)
				self.assertNotIn(name, LAST_GROUP_PINNED_STEPS)
				# The exact string keeps the per-leg guard registries counting it.
				self.assertEqual(step.get("if"), "strategy.job-index == 4")
				self.assertEqual(step.get("if"), poll_group_zero_11196_guard(name))
				self.assertIn(leg, shards)
				self.assertIn(leg, POLL_OFFLOAD_11155_LEGS, "the step reuses the #11155 offload venv")
				self.assertNotEqual(leg, int(selftest_match.group(1)), "that leg runs the validation self-test step (#10413)")
				self.assertNotEqual(leg, SYSTEM_PYTHON_10884_SOURCE_LEG, "that leg took two steps in the #10884 swap")
				self.assertNotIn(leg, promote_legs, "that leg carries a promote-cycle part (#10894, #11121)")
				guarded = [s.get("name") for s in job["steps"] if str(s.get("if", "")) == f"strategy.job-index == {leg}"]
				self.assertIn(name, guarded)
				self.assertLessEqual(len(guarded), POLL_GROUP_ZERO_11196_MAX_GUARDED_STEPS_PER_LEG, guarded)

	def test_step_runs_after_the_setup_shard_and_offload_steps(self) -> None:
		names = [step.get("name") for step in self.jobs()[POLL_GROUP_ZERO_11196_TARGET_JOB_ID]["steps"]]
		index = names.index(POLL_GROUP_ZERO_9214_FAST_FAIL_STEP)
		self.assertLess(names.index(POLL_GROUP_ZERO_11196_SETUP_STEP), index)
		self.assertLess(names.index(POLL_GROUP_ZERO_11196_SHARD_STEP), index)
		self.assertLess(names.index(POLL_OFFLOAD_11155_STEP), index)

	def test_body_keeps_the_test_lines_and_runs_on_the_offload_venv(self) -> None:
		step = self.fast_fail_step()
		self.assertNotIn("uses", step)
		run = step["run"]
		mapfile_line = "mapfile -t selected_tests < /tmp/orchestrate_poll_fast_fail_tests.txt"
		test_line = 'PYTHONDONTWRITEBYTECODE=1 python3 tests/test_orchestrate_poll_process.py "${selected_tests[@]}"'
		subsets_call = "python3 scripts/ci_poll_test_subsets.py --module tests/test_orchestrate_poll_process.py --out-dir /tmp"
		self.assertTrue(run.lstrip().startswith("set -euo pipefail"))
		self.assertIn(mapfile_line, run)
		self.assertIn(test_line, run)
		self.assertLess(run.index(mapfile_line), run.index(test_line))
		self.assertLess(run.index(subsets_call), run.index(mapfile_line))
		self.assertLess(run.index('export PATH="${poll_fast_fail_venv}/bin:${PATH}"'), run.index(subsets_call))
		self.assertLess(run.index('[ "${poll_fast_fail_python_version}" != "3.12" ]'), run.index(subsets_call))
		own_venv = POLL_GROUP_ZERO_11196_VENV_LINE_RE.findall(run)
		offload_venv = POLL_GROUP_ZERO_11196_VENV_LINE_RE.findall(poll_offload_11155_step()["run"])
		self.assertEqual(len(own_venv), 1, own_venv)
		self.assertEqual(len(offload_venv), 1, offload_venv)
		self.assertEqual(own_venv, offload_venv, "the step must reuse the offload step's venv path")

	def test_step_fails_closed_when_the_venv_is_missing(self) -> None:
		"""The prelude, cut from the shipped step, stops before any test runs on a missing venv."""
		run = self.fast_fail_step()["run"]
		subsets_at = run.index("python3 scripts/ci_poll_test_subsets.py")
		prelude = run[: run.rindex("\n", 0, subsets_at) + 1]
		with tempfile.TemporaryDirectory(prefix="test_poll_fast_fail_11196_") as runner_temp:
			result = subprocess.run(
				["bash", "-c", prelude + 'echo "prelude passed"\n'],
				capture_output=True,
				text=True,
				check=False,
				env={"PATH": "/usr/bin:/bin", "RUNNER_TEMP": runner_temp},
			)
		self.assertNotEqual(result.returncode, 0)
		self.assertIn("::error::Python 3.12 venv for the orchestrate-poll fast-fail subset is missing", result.stdout)
		self.assertNotIn("prelude passed", result.stdout)

	def test_fast_fail_subset_runs_exactly_once_per_ci_run(self) -> None:
		readers = [
			(job_id, step.get("name"))
			for job_id, job in self.jobs().items()
			for step in job.get("steps", [])
			if "orchestrate_poll_fast_fail_tests.txt" in str(step.get("run", ""))
		]
		self.assertEqual(readers, [(POLL_GROUP_ZERO_11196_TARGET_JOB_ID, POLL_GROUP_ZERO_9214_FAST_FAIL_STEP)])

	def test_group_zero_guards_no_step(self) -> None:
		source_guard = f"strategy.job-index == {POLL_GROUP_ZERO_11196_SOURCE_GROUP}"
		group_zero_guarded = [
			step.get("name")
			for step in self.jobs()[POLL_JOB_ID]["steps"]
			if str(step.get("if", "")) == source_guard
		]
		# #11763 added heal part 3 to group 0 on purpose; #12288 moved it on to
		# tests-heal-plan-and-validation.
		self.assertEqual(group_zero_guarded, heal_11763_parts_in_group(POLL_GROUP_ZERO_11196_SOURCE_GROUP))
		self.assertEqual(
			[name for name, group in GROUP_PINNED_STEPS.items() if group == POLL_GROUP_ZERO_11196_SOURCE_GROUP],
			heal_11763_parts_in_group(POLL_GROUP_ZERO_11196_SOURCE_GROUP),
		)

	def test_jobs_keep_their_budgets_and_matrices(self) -> None:
		jobs = self.jobs()
		self.assertEqual(hosted_timeout_minutes(jobs[POLL_JOB_ID].get("timeout-minutes")), POLL_JOB_TIMEOUT_MINUTES)
		self.assertEqual(jobs[POLL_JOB_ID]["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])
		self.assertEqual(_poll_hosted_max_parallel(jobs[POLL_JOB_ID]["strategy"]["max-parallel"]), 3)
		target = jobs[POLL_GROUP_ZERO_11196_TARGET_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(target.get("timeout-minutes")), SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459)


# Budget-watch issue #11291: orchestrate-poll (1)'s "Orchestrate poll process
# unit tests" slice took 22m26s of the job's 23m08s (run 49336800990), over
# the 22m30s warning line with nothing pinned worth moving. The #11155 offload
# grew from 1/6 on four tests-system-python legs to 1/3 on eight, keeping the
# per-leg share about the same and cutting each group's share by about 20%.
# Leg 15 is a #10894 promote leg and leg 14 the #11156 source leg, so 9 instead.
POLL_OFFLOAD_11291_ADDED_LEGS = [9, 16, 18, 22]
POLL_OFFLOAD_11291_FAST_FAIL_LEG = 4
# The #11155 split this widened: 1/6 of the post-fast-fail tests on four legs.
POLL_OFFLOAD_11291_PREVIOUS_MODULUS = 6
POLL_OFFLOAD_11291_PREVIOUS_LEG_COUNT = 4
# Each group's share must shrink by at least 15% compared with #11155.
POLL_OFFLOAD_11291_MAX_GROUP_SHARE_RATIO = 0.85


class PollSliceOffload11291ContractTest(unittest.TestCase):
	"""The poll offload is 1/3 on eight legs, shrinking each group's share (#11291; widened to 1/2 on twelve legs by #11659)."""

	def setUp(self) -> None:
		self.subsets = load_poll_subsets_script_11155()
		self.jobs = yaml.safe_load(expanded_ci_text())["jobs"]

	def post_fast_fail(self) -> tuple[list[str], list[str], list[str]]:
		names = self.subsets.collect_test_names(POLL_MODULE)
		post = [name for name in names if not name.startswith(self.subsets.FAST_FAIL_PREFIX)]
		_fast_fail, remaining, offload = self.subsets.select_subsets(names)
		return post, remaining, offload

	def test_offload_is_one_third(self) -> None:
		# The #11291 floor (at least 1/3) still holds; #11659 raised the share to 1/2.
		self.assertLessEqual(self.subsets.OFFLOAD_MODULUS, 3)
		self.assertEqual(self.subsets.OFFLOAD_RESIDUE, self.subsets.OFFLOAD_MODULUS - 1)

	def test_each_group_share_shrinks(self) -> None:
		post, remaining, _offload = self.post_fast_fail()
		groups = poll_group_count()
		self.assertEqual(groups, len(self.jobs[POLL_JOB_ID]["strategy"]["matrix"]["poll-group"]))
		previous_remaining = len(post) - -(-len(post) // POLL_OFFLOAD_11291_PREVIOUS_MODULUS)
		previous_group_share = -(-previous_remaining // groups)
		group_share = -(-len(remaining) // groups)
		self.assertLessEqual(group_share, POLL_OFFLOAD_11291_MAX_GROUP_SHARE_RATIO * previous_group_share)

	def test_per_leg_share_stays_at_the_11155_level(self) -> None:
		post, _remaining, offload = self.post_fast_fail()
		previous_offload = -(-len(post) // POLL_OFFLOAD_11291_PREVIOUS_MODULUS)
		previous_leg_share = -(-previous_offload // POLL_OFFLOAD_11291_PREVIOUS_LEG_COUNT)
		leg_share = -(-len(offload) // len(POLL_OFFLOAD_11155_LEGS))
		self.assertLessEqual(leg_share, previous_leg_share + 1)

	def test_added_legs_avoid_reserved_legs(self) -> None:
		job = self.jobs[POLL_OFFLOAD_11155_TARGET_JOB_ID]
		shards = job["strategy"]["matrix"]["system-python-shard"]
		selftest_steps = [step for step in job["steps"] if step.get("name") == VALIDATION_SELFTEST_STEP]
		self.assertEqual(len(selftest_steps), 1)
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(selftest_steps[0].get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		selftest_leg = int(selftest_match.group(1))
		group_two_legs = {leg for leg, _modules in MOVED_POLL_GROUP_TWO_11181_STEPS.values()}
		promote_legs = {leg for leg, _modules in MOVED_PROMOTE_10894_STEPS.values() if leg is not None} | {PROMOTE_11121_FULL_LEG}
		# #11659 added four more legs to the eight #11291 left.
		self.assertGreaterEqual(len(POLL_OFFLOAD_11155_LEGS), 8)
		self.assertEqual(POLL_OFFLOAD_11155_LEGS, sorted(set(POLL_OFFLOAD_11155_LEGS)))
		# #12278 moved leg 18's share to leg 31; the other #11291 legs stay.
		self.assertNotIn(SYSTEM_PYTHON_12278_SOURCE_LEG, POLL_OFFLOAD_11155_LEGS)
		for leg in [added for added in POLL_OFFLOAD_11291_ADDED_LEGS if added != SYSTEM_PYTHON_12278_SOURCE_LEG]:
			with self.subTest(leg=leg):
				self.assertIn(leg, POLL_OFFLOAD_11155_LEGS)
				self.assertIn(leg, shards)
				self.assertNotIn(leg, group_two_legs, "that leg runs a #11181 moved step")
				self.assertNotEqual(leg, selftest_leg, "that leg runs the validation self-test step")
				self.assertNotIn(leg, promote_legs, "that leg carries a promote-cycle part (#10894, #11121)")
				self.assertNotEqual(leg, SYSTEM_PYTHON_10884_SOURCE_LEG, "that leg took two steps in the #10884 swap")
				self.assertNotEqual(leg, SYSTEM_PYTHON_11156_SOURCE_LEG, "that leg took 22m38s before the #11156 move")

	def test_fast_fail_leg_still_offloads(self) -> None:
		self.assertIn(POLL_OFFLOAD_11291_FAST_FAIL_LEG, POLL_OFFLOAD_11155_LEGS)
		env = poll_offload_11155_step()["env"]
		self.assertEqual([int(leg) for leg in env["CI_POLL_OFFLOAD_LEGS"].split()], POLL_OFFLOAD_11155_LEGS)

# Budget-watch issue #11659: orchestrate-poll (4) took 23m18s of its 30
# minutes in run 50898643745 (its "Orchestrate poll process unit tests" slice
# 23m05s), over the 22m30s warning line with nothing pinned left to move. The
# offload grew from 1/3 on eight tests-system-python legs to 1/2 on twelve,
# keeping the per-leg share about the same and cutting each group's share by
# about 25%. Legs 1, 6 and 27 came from that run's headroom table (leg 13
# already ran the offload since #11716); leg 12 runs a #11181 move and leg 17
# the #12096 pre-push step (3m33s, after that run), so both were skipped and
# leg 2 (three short guarded steps, no reserved move) took the fourth place.
POLL_OFFLOAD_11659_ADDED_LEGS = [1, 2, 6, 27]
# The #11291 split this widened: 1/3 of the post-fast-fail tests on eight legs.
POLL_OFFLOAD_11659_PREVIOUS_MODULUS = 3
POLL_OFFLOAD_11659_PREVIOUS_LEG_COUNT = 8
POLL_OFFLOAD_11659_LEG_COUNT = 12
# Each group's share must shrink by at least 20% compared with #11291.
POLL_OFFLOAD_11659_MAX_GROUP_SHARE_RATIO = 0.8
POLL_OFFLOAD_11659_SKIPPED_LEG = 12


class PollSliceOffload11659ContractTest(unittest.TestCase):
	"""The poll offload is 1/2 on twelve legs, shrinking each group's share (#11659)."""

	def setUp(self) -> None:
		self.subsets = load_poll_subsets_script_11155()
		self.jobs = yaml.safe_load(expanded_ci_text())["jobs"]

	def post_fast_fail(self) -> tuple[list[str], list[str], list[str]]:
		names = self.subsets.collect_test_names(POLL_MODULE)
		post = [name for name in names if not name.startswith(self.subsets.FAST_FAIL_PREFIX)]
		_fast_fail, remaining, offload = self.subsets.select_subsets(names)
		return post, remaining, offload

	def step(self, name: str) -> dict:
		steps = [step for step in self.jobs[POLL_OFFLOAD_11155_TARGET_JOB_ID]["steps"] if step.get("name") == name]
		self.assertEqual(len(steps), 1, name)
		return steps[0]

	def test_offload_is_one_half(self) -> None:
		self.assertEqual((self.subsets.OFFLOAD_MODULUS, self.subsets.OFFLOAD_RESIDUE), (2, 1))

	def test_each_group_share_shrinks(self) -> None:
		post, remaining, _offload = self.post_fast_fail()
		groups = poll_group_count()
		self.assertEqual(groups, len(self.jobs[POLL_JOB_ID]["strategy"]["matrix"]["poll-group"]))
		previous_remaining = len(post) - -(-len(post) // POLL_OFFLOAD_11659_PREVIOUS_MODULUS)
		previous_group_share = -(-previous_remaining // groups)
		group_share = -(-len(remaining) // groups)
		self.assertLessEqual(group_share, POLL_OFFLOAD_11659_MAX_GROUP_SHARE_RATIO * previous_group_share)

	def test_per_leg_share_stays_at_the_11291_level(self) -> None:
		post, _remaining, offload = self.post_fast_fail()
		previous_offload = -(-len(post) // POLL_OFFLOAD_11659_PREVIOUS_MODULUS)
		previous_leg_share = -(-previous_offload // POLL_OFFLOAD_11659_PREVIOUS_LEG_COUNT)
		leg_share = -(-len(offload) // len(POLL_OFFLOAD_11155_LEGS))
		self.assertLessEqual(leg_share, previous_leg_share + 1)

	def test_added_legs_avoid_reserved_legs(self) -> None:
		job = self.jobs[POLL_OFFLOAD_11155_TARGET_JOB_ID]
		shards = job["strategy"]["matrix"]["system-python-shard"]
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(self.step(VALIDATION_SELFTEST_STEP).get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		selftest_leg = int(selftest_match.group(1))
		group_two_legs = {leg for leg, _modules in MOVED_POLL_GROUP_TWO_11181_STEPS.values()}
		promote_legs = {leg for leg, _modules in MOVED_PROMOTE_10894_STEPS.values() if leg is not None} | {PROMOTE_11121_FULL_LEG}
		hooks_12096_legs = {leg for leg, _modules in MOVED_HOOKS_12096_STEPS.values()}
		self.assertEqual(len(POLL_OFFLOAD_11155_LEGS), POLL_OFFLOAD_11659_LEG_COUNT)
		self.assertEqual(POLL_OFFLOAD_11155_LEGS, sorted(set(POLL_OFFLOAD_11155_LEGS)))
		self.assertNotIn(POLL_OFFLOAD_11659_SKIPPED_LEG, POLL_OFFLOAD_11155_LEGS)
		self.assertIn(POLL_OFFLOAD_11659_SKIPPED_LEG, group_two_legs)
		for leg in POLL_OFFLOAD_11659_ADDED_LEGS:
			with self.subTest(leg=leg):
				self.assertIn(leg, POLL_OFFLOAD_11155_LEGS)
				self.assertIn(leg, shards)
				self.assertNotIn(leg, group_two_legs, "that leg runs a #11181 moved step")
				self.assertNotEqual(leg, selftest_leg, "that leg runs the validation self-test step")
				self.assertNotIn(leg, promote_legs, "that leg carries a promote-cycle part (#10894, #11121)")
				self.assertNotIn(leg, hooks_12096_legs, "that leg runs a #12096 moved step")
				self.assertNotEqual(leg, SYSTEM_PYTHON_10884_SOURCE_LEG, "that leg took two steps in the #10884 swap")
				self.assertNotEqual(leg, SYSTEM_PYTHON_11156_SOURCE_LEG, "that leg took 22m38s before the #11156 move")
				self.assertNotEqual(leg, SYSTEM_PYTHON_11417_TARGET_LEG, "that leg is the #11417 target leg")
				self.assertNotEqual(leg, SYSTEM_PYTHON_11716_SOURCE_LEG, "that leg was moved off the offload by #11716")
				self.assertNotEqual(leg, SYSTEM_PYTHON_11751_SOURCE_LEG, "that leg took 24m37s before the #11751 move")

	def test_guards_and_env_match_the_leg_list(self) -> None:
		offload = self.step(POLL_OFFLOAD_11155_STEP)
		setup = self.step(SYSTEM_PYTHON_11716_SETUP_STEP)
		self.assertEqual(offload.get("if"), POLL_OFFLOAD_11155_GUARD)
		self.assertEqual(setup.get("if"), POLL_OFFLOAD_11155_GUARD)
		self.assertEqual([int(leg) for leg in offload["env"]["CI_POLL_OFFLOAD_LEGS"].split()], POLL_OFFLOAD_11155_LEGS)

	def test_poll_job_budget_unchanged(self) -> None:
		poll_job = self.jobs[POLL_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(poll_job.get("timeout-minutes")), 30)
		self.assertEqual(poll_job["strategy"]["matrix"]["poll-group"], [0, 1, 2, 3, 4])

	def test_held_delta_run_of_the_poll_module_runs_the_offload_job(self) -> None:
		# orchestrate-poll runs only the remaining subset; the fast-fail and
		# offload subsets run in tests-system-python, so a held delta run whose
		# delta_owner_jobs names orchestrate-poll must start that job too.
		poll_arm = "contains(needs.tests-main-delta.outputs.delta_owner_jobs, ',orchestrate-poll,')"
		self.assertIn(poll_arm, str(self.jobs[POLL_OFFLOAD_11155_TARGET_JOB_ID]["if"]))
		self.assertIn(poll_arm, str(self.jobs[POLL_JOB_ID]["if"]))

	def test_poll_only_delta_run_skips_the_full_shard(self) -> None:
		# The orchestrate-poll arm must not run every leg's full tests/ shard;
		# the shard still runs outside a held delta run, on full_required, and
		# when tests-system-python is itself an owner. The poll steps stay
		# guarded by their leg list only.
		self.assertEqual(
			self.step(POLL_OFFLOAD_11155_SHARD_STEP).get("if"),
			"needs.tests-main-delta.result != 'success' || needs.tests-main-delta.outputs.full_required != 'false'"
			" || contains(needs.tests-main-delta.outputs.delta_owner_jobs, ',tests-system-python,')",
		)
		self.assertEqual(self.step(POLL_OFFLOAD_11155_STEP).get("if"), POLL_OFFLOAD_11155_GUARD)
		self.assertEqual(self.step(SYSTEM_PYTHON_11716_SETUP_STEP).get("if"), POLL_OFFLOAD_11155_GUARD)


# Budget-watch issue #11716: tests-system-python (10) took 25m02s of its 30
# minutes in run 50964249757 (shard 17m37s, offloaded poll tests 5m15s,
# isolated agent container tests 1m48s) and 28 minutes in run 51024719675.
# The offloaded poll tests (and their Python 3.12 setup step) moved to leg 13
# (14m00s in that run), which takes leg 10's list position so every other leg
# keeps its share.
SYSTEM_PYTHON_11716_SOURCE_LEG = 10
SYSTEM_PYTHON_11716_TARGET_LEG = 13
SYSTEM_PYTHON_11716_LIST_POSITION = 2
SYSTEM_PYTHON_11716_SETUP_STEP = "Setup Python 3.12 for offloaded orchestrate poll tests"
SYSTEM_PYTHON_11716_LEG_10_KEPT_STEPS = (
	"Stall-freshness branch-fallback unit tests",
	"Review-blocked judge self-run exclusion regression tests",
	"Isolated agent container tests (codex_isolated_exec.sh)",
)


class MovedSystemPythonLegTen11716OffloadContractTest(unittest.TestCase):
	"""The orchestrate-poll offload runs on leg 13 instead of leg 10 (#11716)."""

	def setUp(self) -> None:
		self.jobs = yaml.safe_load(expanded_ci_text())["jobs"]
		self.job = self.jobs[POLL_OFFLOAD_11155_TARGET_JOB_ID]

	def step(self, name: str) -> dict:
		steps = [step for step in self.job["steps"] if step.get("name") == name]
		self.assertEqual(len(steps), 1, name)
		return steps[0]

	@staticmethod
	def guard_legs(guard: str) -> list[int]:
		return [int(leg) for leg in re.findall(r"strategy\.job-index == (\d+)", guard)]

	def env_legs(self) -> list[int]:
		return [int(leg) for leg in self.step(POLL_OFFLOAD_11155_STEP)["env"]["CI_POLL_OFFLOAD_LEGS"].split()]

	def test_offload_moves_from_leg_10_to_leg_13(self) -> None:
		legs = self.env_legs()
		self.assertNotIn(SYSTEM_PYTHON_11716_SOURCE_LEG, legs)
		self.assertIn(SYSTEM_PYTHON_11716_TARGET_LEG, legs)
		# #11659 added legs around it; leg 13 keeps its position among the #11716 legs.
		legs_11716 = [leg for leg in legs if leg not in POLL_OFFLOAD_11659_ADDED_LEGS]
		self.assertEqual(legs_11716.index(SYSTEM_PYTHON_11716_TARGET_LEG), SYSTEM_PYTHON_11716_LIST_POSITION)
		setup_guard = str(self.step(SYSTEM_PYTHON_11716_SETUP_STEP).get("if", ""))
		offload_guard = str(self.step(POLL_OFFLOAD_11155_STEP).get("if", ""))
		# Diverging guards would run the offload without its Python 3.12 setup.
		self.assertEqual(setup_guard, offload_guard)
		self.assertEqual(self.guard_legs(offload_guard), legs)

	def test_other_legs_keep_their_share(self) -> None:
		previous = [4, 9, SYSTEM_PYTHON_11716_SOURCE_LEG, 16, 18, 19, 22, 23]
		expected = [SYSTEM_PYTHON_11716_TARGET_LEG if leg == SYSTEM_PYTHON_11716_SOURCE_LEG else leg for leg in previous]
		# #12278 moved leg 18's share to leg 31 (re-sorting the list), so legs
		# 19, 22, 23 and 27 each moved down one position on purpose: this test
		# now pins only the relative order of the #11716 legs, and the exact
		# list is pinned by POLL_OFFLOAD_11155_LEGS below.
		expected = [leg for leg in expected if leg != SYSTEM_PYTHON_12278_SOURCE_LEG]
		# #11659 widened the list; the #11716 legs stay in it, in the same order.
		self.assertEqual(
			[leg for leg in self.env_legs() if leg not in POLL_OFFLOAD_11659_ADDED_LEGS and leg != SYSTEM_PYTHON_12278_TARGET_LEG],
			expected,
		)
		self.assertEqual(expected, sorted(expected))
		self.assertEqual(POLL_OFFLOAD_11155_LEGS, self.env_legs())

	def test_target_leg_avoids_reserved_legs(self) -> None:
		leg = SYSTEM_PYTHON_11716_TARGET_LEG
		shards = self.job["strategy"]["matrix"]["system-python-shard"]
		self.assertIn(leg, shards)
		selftest_guard = str(self.step(VALIDATION_SELFTEST_STEP).get("if", ""))
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", selftest_guard)
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		self.assertNotEqual(leg, int(selftest_match.group(1)), "that leg runs the validation self-test step")
		group_two_legs = {other for other, _modules in MOVED_POLL_GROUP_TWO_11181_STEPS.values()}
		self.assertNotIn(leg, group_two_legs, "that leg runs a #11181 moved step")
		promote_legs = {other for other, _modules in MOVED_PROMOTE_10894_STEPS.values() if other is not None}
		self.assertNotIn(leg, promote_legs | {PROMOTE_11121_FULL_LEG}, "that leg carries a promote-cycle part")
		self.assertNotEqual(leg, SYSTEM_PYTHON_10884_SOURCE_LEG, "that leg took two steps in the #10884 swap")
		self.assertNotEqual(leg, SYSTEM_PYTHON_11156_SOURCE_LEG, "that leg took 22m38s before the #11156 move")

	def test_source_leg_keeps_its_one_leg_steps(self) -> None:
		guard = f"strategy.job-index == {SYSTEM_PYTHON_11716_SOURCE_LEG}"
		names = tuple(step.get("name") for step in self.job["steps"] if str(step.get("if", "")) == guard)
		self.assertEqual(names, SYSTEM_PYTHON_11716_LEG_10_KEPT_STEPS)

	def test_job_keeps_its_timeout_and_matrix(self) -> None:
		self.assertEqual(hosted_timeout_minutes(self.job.get("timeout-minutes")), 30)
		self.assertEqual(self.job["strategy"]["matrix"]["system-python-shard"], list(range(32)))


# Budget-watch issue #12278: tests-system-python (18) took 23m30s of its 30
# minutes in run 52110785403 (shard 18m05s, offloaded poll tests 4m29s,
# "Implement post-Codex recovery unit tests" 0m42s). The issue asked for a
# step move, so the offloaded poll tests (and their Python 3.12 setup step)
# moved to leg 31 (10m06s in that run, 19m54s of headroom), and the #12256
# leg-load table moved 197 pinned seconds with them (leg 18 253 -> 56, leg 31
# 273 -> 470), so the weighted shard split follows the move. Legs 0 and
# 12 run #11181 moves, leg 11 is the #11751 source leg, leg 14 the #11156
# source leg and leg 6 already offloads. The post-Codex step stays on leg 18:
# every leg allowed to take it is at the #10587 two-step cap. The leg list
# stays sorted, so legs 19, 22, 23 and 27 each move down one position.
SYSTEM_PYTHON_12278_SOURCE_LEG = 18
SYSTEM_PYTHON_12278_TARGET_LEG = 31
SYSTEM_PYTHON_12278_LEG_18_KEPT_STEPS = frozenset({
	"Write guard root-path pattern tests",
	"Implement post-Codex recovery unit tests",
})
SYSTEM_PYTHON_12278_LEG_31_STEPS = frozenset({
	"Review conflict manifest union contract test",
	MERGE_TRAIN_STEP_NAME,
})
SYSTEM_PYTHON_12278_LEG_COUNT = 12
SYSTEM_PYTHON_12278_MOVED_SECONDS = 197
SYSTEM_PYTHON_12278_LEG_LOAD_TABLE = REPO_ROOT / "tests" / "ci_system_python_leg_load.json"


class MovedSystemPythonLegEighteen12278OffloadContractTest(unittest.TestCase):
	"""The orchestrate-poll offload runs on leg 31 instead of leg 18 (#12278)."""

	def setUp(self) -> None:
		self.jobs = yaml.safe_load(expanded_ci_text())["jobs"]
		self.job = self.jobs[POLL_OFFLOAD_11155_TARGET_JOB_ID]

	def step(self, name: str) -> dict:
		steps = [step for step in self.job["steps"] if step.get("name") == name]
		self.assertEqual(len(steps), 1, name)
		return steps[0]

	def env_legs(self) -> list[int]:
		return [int(leg) for leg in self.step(POLL_OFFLOAD_11155_STEP)["env"]["CI_POLL_OFFLOAD_LEGS"].split()]

	def one_leg_steps(self, leg: int) -> set[str]:
		guard = f"strategy.job-index == {leg}"
		return {str(step.get("name")) for step in self.job["steps"] if str(step.get("if", "")) == guard}

	def test_offload_moves_from_leg_18_to_leg_31(self) -> None:
		legs = self.env_legs()
		self.assertNotIn(SYSTEM_PYTHON_12278_SOURCE_LEG, legs)
		self.assertIn(SYSTEM_PYTHON_12278_TARGET_LEG, legs)

	def test_guards_and_env_match_one_sorted_list(self) -> None:
		legs = self.env_legs()
		self.assertEqual(legs, POLL_OFFLOAD_11155_LEGS)
		self.assertEqual(legs, sorted(set(legs)))
		self.assertEqual(len(legs), SYSTEM_PYTHON_12278_LEG_COUNT)
		# Diverging guards would run the offload without its Python 3.12 setup.
		self.assertEqual(self.step(POLL_OFFLOAD_11155_STEP).get("if"), POLL_OFFLOAD_11155_GUARD)
		self.assertEqual(self.step(SYSTEM_PYTHON_11716_SETUP_STEP).get("if"), POLL_OFFLOAD_11155_GUARD)

	def test_source_leg_keeps_its_one_leg_steps(self) -> None:
		self.assertEqual(self.one_leg_steps(SYSTEM_PYTHON_12278_SOURCE_LEG), set(SYSTEM_PYTHON_12278_LEG_18_KEPT_STEPS))

	def test_target_leg_keeps_its_one_leg_steps(self) -> None:
		self.assertEqual(self.one_leg_steps(SYSTEM_PYTHON_12278_TARGET_LEG), set(SYSTEM_PYTHON_12278_LEG_31_STEPS))

	def test_target_leg_avoids_reserved_legs(self) -> None:
		leg = SYSTEM_PYTHON_12278_TARGET_LEG
		self.assertIn(leg, self.job["strategy"]["matrix"]["system-python-shard"])
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(self.step(VALIDATION_SELFTEST_STEP).get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		self.assertNotEqual(leg, int(selftest_match.group(1)), "that leg runs the validation self-test step")
		group_two_legs = {other for other, _modules in MOVED_POLL_GROUP_TWO_11181_STEPS.values()}
		self.assertNotIn(leg, group_two_legs, "that leg runs a #11181 moved step")
		promote_legs = {other for other, _modules in MOVED_PROMOTE_10894_STEPS.values() if other is not None}
		self.assertNotIn(leg, promote_legs | {PROMOTE_11121_FULL_LEG}, "that leg carries a promote-cycle part")
		hooks_12096_legs = {other for other, _modules in MOVED_HOOKS_12096_STEPS.values()}
		self.assertNotIn(leg, hooks_12096_legs, "that leg runs a #12096 moved step")
		reserved = {
			SYSTEM_PYTHON_10884_SOURCE_LEG: "that leg took two steps in the #10884 swap",
			SYSTEM_PYTHON_11417_TARGET_LEG: "that leg is the #11417 target leg",
			SYSTEM_PYTHON_11716_SOURCE_LEG: "that leg was moved off the offload by #11716",
			SYSTEM_PYTHON_11751_SOURCE_LEG: "that leg took 24m37s before the #11751 move",
			SYSTEM_PYTHON_11156_SOURCE_LEG: "that leg took 22m38s before the #11156 move",
			PROMOTE_11716_FORMER_LEG: "that leg carried promote-cycle part 3 until #11716",
		}
		for other, reason in reserved.items():
			with self.subTest(reserved=other):
				self.assertNotEqual(leg, other, reason)
		self.assertNotEqual(leg, 15, "that leg runs promote-cycle part 2 (#10894)")

	def test_leg_load_table_follows_the_move(self) -> None:
		# A step move that leaves the #12256 table stale skews the weighted split.
		pinned = json.loads(SYSTEM_PYTHON_12278_LEG_LOAD_TABLE.read_text(encoding="utf-8"))["pinned_seconds"]
		moved = pinned[SYSTEM_PYTHON_12278_TARGET_LEG] - pinned[SYSTEM_PYTHON_12278_SOURCE_LEG]
		self.assertGreaterEqual(moved, SYSTEM_PYTHON_12278_MOVED_SECONDS)

	def test_offload_still_runs_after_the_shard(self) -> None:
		names = [step.get("name") for step in self.job["steps"]]
		self.assertLess(names.index(POLL_OFFLOAD_11155_SHARD_STEP), names.index(SYSTEM_PYTHON_11716_SETUP_STEP))
		self.assertEqual(names.index(SYSTEM_PYTHON_11716_SETUP_STEP) + 1, names.index(POLL_OFFLOAD_11155_STEP))

	def test_job_keeps_its_timeout_and_matrix(self) -> None:
		self.assertEqual(hosted_timeout_minutes(self.job.get("timeout-minutes")), 30)
		self.assertEqual(self.job["strategy"]["matrix"]["system-python-shard"], list(range(32)))


class PromotePartThreeReturned11716ContractTest(unittest.TestCase):
	"""Promote-cycle part 3 runs once, unguarded, in tests-promote-stall-and-review (#11716)."""

	def setUp(self) -> None:
		self.jobs = yaml.safe_load(expanded_ci_text())["jobs"]

	def test_part_three_runs_once_in_the_promote_job_unguarded(self) -> None:
		owners = [
			(job_id, step)
			for job_id, job in self.jobs.items()
			for step in job.get("steps", [])
			if step.get("name") == PROMOTE_11716_RETURNED_STEP
		]
		self.assertEqual([owner for owner, _step in owners], [PROMOTE_10894_SOURCE_JOB_ID])
		step = owners[0][1]
		# The job has no matrix: a job-index guard would skip the step silently.
		self.assertNotIn("if", step)
		self.assertNotIn("uses", step)
		leg, modules = MOVED_PROMOTE_10894_STEPS[PROMOTE_11716_RETURNED_STEP]
		self.assertIsNone(leg)
		self.assertEqual(promote_10894_step_modules(step["run"]), modules)

	def test_part_three_follows_the_kept_promote_step(self) -> None:
		names = [step.get("name") for step in self.jobs[PROMOTE_10894_SOURCE_JOB_ID]["steps"]]
		self.assertIn(PROMOTE_10894_SETUP_STEP, names)
		self.assertEqual(
			names[names.index(PROMOTE_10894_SETUP_STEP) + 1 :],
			[PROMOTE_CYCLE_STEP_NAME, PROMOTE_11716_RETURNED_STEP],
		)

	def test_former_leg_keeps_only_its_two_10432_steps(self) -> None:
		# Since #12224 leg 5 also runs the activation verification step (#10703),
		# after its two #10432 steps; no promote-cycle part returns to it.
		guard = f"strategy.job-index == {PROMOTE_11716_FORMER_LEG}"
		steps = self.jobs[PROMOTE_10894_TARGET_JOB_ID]["steps"]
		on_leg = tuple(step.get("name") for step in steps if str(step.get("if", "")) == guard)
		self.assertEqual(on_leg, PROMOTE_11716_FORMER_LEG_KEPT_STEPS + (RELEASE_10703_ACTIVATION_STEP,))
		self.assertFalse([name for name in on_leg if str(name).startswith("Promote cycle unit tests")], on_leg)
		self.assertNotIn(PROMOTE_11716_RETURNED_STEP, [step.get("name") for step in steps])

	def test_promote_job_keeps_budget_and_has_no_matrix(self) -> None:
		job = self.jobs[PROMOTE_10894_SOURCE_JOB_ID]
		self.assertEqual(hosted_timeout_minutes(job.get("timeout-minutes")), PROMOTE_10894_SOURCE_TIMEOUT_MINUTES)
		self.assertNotIn("strategy", job)
		setup = [step for step in job["steps"] if step.get("name") == "Setup Python"]
		self.assertEqual(len(setup), 1)
		self.assertEqual(str(setup[0]["with"]["python-version"]), "3.12")

	def test_part_three_comment_cites_11716(self) -> None:
		lines = expanded_ci_text().splitlines()
		index = next(i for i, line in enumerate(lines) if line.strip() == f"- name: {PROMOTE_11716_RETURNED_STEP}")
		comment: list[str] = []
		for line in reversed(lines[:index]):
			if not line.strip().startswith("#"):
				break
			comment.append(line)
		block = " ".join(comment)
		self.assertIn("#11716", block)
		self.assertIn("budget-watch", block)


class PromotePartFourMoved11761ContractTest(unittest.TestCase):
	"""Part 3's smaller module runs once, as part 4, last in tests-release-and-log-analysis (#11761)."""

	PART_THREE_MODULES = ("tests/test_orchestrate_poll_promote_cycle.py",)
	PART_FOUR_MODULES = ("tests/test_promote_candidate_follow.py",)

	def setUp(self) -> None:
		self.jobs = yaml.safe_load(expanded_ci_text())["jobs"]

	def owners(self, name: str) -> list[tuple[str, dict]]:
		return [
			(job_id, step)
			for job_id, job in self.jobs.items()
			for step in job.get("steps", [])
			if step.get("name") == name
		]

	def test_registry_matches_the_split(self) -> None:
		self.assertEqual(list(MOVED_PROMOTE_10894_STEPS)[-1], PROMOTE_11761_PART_FOUR_STEP)
		self.assertEqual(MOVED_PROMOTE_10894_STEPS[PROMOTE_11761_PART_FOUR_STEP], (None, self.PART_FOUR_MODULES))
		self.assertEqual(MOVED_PROMOTE_10894_STEPS[PROMOTE_11716_RETURNED_STEP], (None, self.PART_THREE_MODULES))
		self.assertEqual(promote_10894_unguarded_job_id(PROMOTE_11761_PART_FOUR_STEP), PROMOTE_11761_PART_FOUR_JOB_ID)
		self.assertEqual(promote_10894_unguarded_job_id(PROMOTE_11716_RETURNED_STEP), PROMOTE_10894_SOURCE_JOB_ID)

	def test_part_four_runs_once_in_the_release_job_unguarded(self) -> None:
		owners = self.owners(PROMOTE_11761_PART_FOUR_STEP)
		self.assertEqual([owner for owner, _step in owners], [PROMOTE_11761_PART_FOUR_JOB_ID])
		step = owners[0][1]
		# The job has no matrix: a job-index guard would skip the step silently.
		self.assertNotIn("if", step)
		self.assertNotIn("uses", step)
		self.assertEqual(promote_10894_step_modules(step["run"]), self.PART_FOUR_MODULES)
		self.assertIn("/tmp/promote_cycle_part4_", step["run"])
		self.assertNotIn("/tmp/promote_cycle_part3_", step["run"])

	def test_part_three_keeps_only_the_larger_module(self) -> None:
		owners = self.owners(PROMOTE_11716_RETURNED_STEP)
		self.assertEqual([owner for owner, _step in owners], [PROMOTE_10894_SOURCE_JOB_ID])
		self.assertEqual(promote_10894_step_modules(owners[0][1]["run"]), self.PART_THREE_MODULES)

	def test_part_four_is_last_after_python_setup(self) -> None:
		steps = self.jobs[PROMOTE_11761_PART_FOUR_JOB_ID]["steps"]
		names = [step.get("name") for step in steps]
		self.assertEqual(names[-1], PROMOTE_11761_PART_FOUR_STEP)
		self.assertEqual(names.count(PROMOTE_11761_PART_FOUR_STEP), 1)
		self.assertLess(names.index("Setup Python"), names.index(PROMOTE_11761_PART_FOUR_STEP))
		self.assertLess(names.index(PROMOTE_10894_SETUP_STEP), names.index(PROMOTE_11761_PART_FOUR_STEP))
		setup = [step for step in steps if step.get("name") == "Setup Python"]
		self.assertEqual(len(setup), 1)
		self.assertEqual(str(setup[0]["with"]["python-version"]), "3.12")
		install = next(step for step in steps if step.get("name") == PROMOTE_10894_SETUP_STEP)
		self.assertRegex(install["run"], r"\bpytest\b")

	def test_release_job_keeps_budget_name_and_no_matrix(self) -> None:
		job = self.jobs[PROMOTE_11761_PART_FOUR_JOB_ID]
		self.assertNotIn("strategy", job)
		self.assertNotIn("name", job)
		self.assertEqual(hosted_timeout_minutes(job.get("timeout-minutes")), PROMOTE_11761_PART_FOUR_TIMEOUT_MINUTES)
		self.assertEqual(
			hosted_timeout_minutes(self.jobs[PROMOTE_10894_SOURCE_JOB_ID].get("timeout-minutes")),
			PROMOTE_10894_SOURCE_TIMEOUT_MINUTES,
		)

	def test_each_split_module_runs_in_exactly_one_step(self) -> None:
		runs = [
			str(step.get("run", ""))
			for job in self.jobs.values()
			for step in job.get("steps", [])
		]
		for module in (*self.PART_THREE_MODULES, *self.PART_FOUR_MODULES):
			with self.subTest(module=module):
				pattern = re.compile(rf"(?<![\w/.]){re.escape(module)}(?![\w.])")
				self.assertEqual(sum(1 for run in runs if pattern.search(run)), 1, module)

	def test_part_four_comment_cites_11761(self) -> None:
		lines = expanded_ci_text().splitlines()
		index = next(i for i, line in enumerate(lines) if line.strip() == f"- name: {PROMOTE_11761_PART_FOUR_STEP}")
		comment: list[str] = []
		for line in reversed(lines[:index]):
			if not line.strip().startswith("#"):
				break
			comment.append(line)
		block = " ".join(comment)
		self.assertIn("#11761", block)
		self.assertIn("budget-watch", block)


# Budget-watch issue #11751: tests-system-python (11) took 24m37s of its 30
# minutes in run 51110805685 (shard 19m18s, unblock step 5m01s). The unblock
# step (#10956) moved, name and body unchanged, to leg 15 (13m14s in that run,
# 16m46s of headroom). Projection from that one run, not a measurement: leg 11
# about 19m36s, leg 15 about 18m15s. Leg 15 also runs promote-cycle part 2
# (#10894) and two #10432 steps, so each per-leg cap counts only its own moved
# steps there and this class pins leg 15's guarded steps exactly.
SYSTEM_PYTHON_11751_SOURCE_LEG = 11
SYSTEM_PYTHON_11751_TARGET_LEG = 15
SYSTEM_PYTHON_11751_LEG_11_KEPT_STEPS = frozenset({
	"Retrigger in-flight direct-fallback unit tests",
	"Summariser sandbox-mode pin contract test",
})
SYSTEM_PYTHON_11751_LEG_15_STEPS = frozenset({
	"Codex config writer contract tests",
	"Review autofix sweep stale-queued guard tests",
	"Promote cycle unit tests (moved part 2)",
	UNBLOCK_STEP_NAME,
})


class MovedSystemPythonLegEleven11751UnblockContractTest(unittest.TestCase):
	"""The unblock step runs on tests-system-python leg 15 instead of leg 11 (#11751)."""

	def setUp(self) -> None:
		self.jobs = yaml.safe_load(expanded_ci_text())["jobs"]
		self.job = self.jobs[SYSTEM_PYTHON_JOB_ID_10587]

	def guarded_names(self, leg: int) -> frozenset[str]:
		guard = f"strategy.job-index == {leg}"
		return frozenset(step.get("name") for step in self.job["steps"] if str(step.get("if", "")) == guard)

	def test_unblock_step_is_owned_by_the_system_python_job_on_leg_15(self) -> None:
		owners = [
			(job_id, step)
			for job_id, job in self.jobs.items()
			for step in job.get("steps", [])
			if step.get("name") == UNBLOCK_STEP_NAME
		]
		self.assertEqual([owner for owner, _step in owners], [SYSTEM_PYTHON_JOB_ID_10587])
		guard = f"strategy.job-index == {SYSTEM_PYTHON_11751_TARGET_LEG}"
		self.assertEqual(owners[0][1].get("if"), guard)
		self.assertEqual(poll_group_four_10956_guard(UNBLOCK_STEP_NAME), guard)
		self.assertEqual(MOVED_POLL_GROUP_FOUR_10956_STEPS[UNBLOCK_STEP_NAME][0], SYSTEM_PYTHON_11751_TARGET_LEG)

	def test_leg_11_keeps_only_its_other_steps(self) -> None:
		names = self.guarded_names(SYSTEM_PYTHON_11751_SOURCE_LEG)
		self.assertNotIn(UNBLOCK_STEP_NAME, names)
		self.assertEqual(names, SYSTEM_PYTHON_11751_LEG_11_KEPT_STEPS)

	def test_leg_15_runs_exactly_four_guarded_steps(self) -> None:
		# The #10956 and #10894 cap tests each skip the other's step on this
		# leg; the exact set keeps leg 15 from silently taking more.
		self.assertEqual(self.guarded_names(SYSTEM_PYTHON_11751_TARGET_LEG), SYSTEM_PYTHON_11751_LEG_15_STEPS)

	def test_target_leg_avoids_reserved_legs(self) -> None:
		leg = SYSTEM_PYTHON_11751_TARGET_LEG
		self.assertIn(leg, self.job["strategy"]["matrix"]["system-python-shard"])
		selftest_steps = [step for step in self.job["steps"] if step.get("name") == VALIDATION_SELFTEST_STEP]
		self.assertEqual(len(selftest_steps), 1)
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(selftest_steps[0].get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		self.assertNotEqual(leg, int(selftest_match.group(1)), "that leg runs the validation self-test step")
		self.assertNotIn(leg, POLL_OFFLOAD_11155_LEGS, "that leg runs the orchestrate-poll offload")
		self.assertNotEqual(leg, SYSTEM_PYTHON_10884_SOURCE_LEG, "that leg took two steps in the #10884 swap")

	def test_job_keeps_its_timeout(self) -> None:
		self.assertEqual(hosted_timeout_minutes(self.job.get("timeout-minutes")), SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459)

	def test_step_body_is_unchanged(self) -> None:
		step = [step for step in self.job["steps"] if step.get("name") == UNBLOCK_STEP_NAME][0]
		for module in UNBLOCK_STEP_MODULES:
			with self.subTest(module=module):
				self.assertIn(module, step["run"])
		self.assertIn("ub_shards=4", step["run"])
		self.assertIn("set -euo pipefail", step["run"])


# Budget-watch issue #12224: tests-system-python (19) took 26m27s of its 30
# minutes in run 52032081944 (shard 13m20s, offloaded poll tests 6m09s, the
# activation step 5m49s). The activation step (#10703) moved, name and body
# unchanged, to leg 5 (8m53s in that run, 21m07s of headroom). Projection from
# that one run, not a measurement: leg 19 about 20m38s, leg 5 about 14m42s.
# Leg 5 also runs two #10432 steps, so the #10703 per-leg cap skips them there
# and this class pins leg 5's guarded steps exactly.
SYSTEM_PYTHON_12224_LEG_19_KEPT_STEPS = ["Targeted file context contract tests"]
SYSTEM_PYTHON_12224_ACTIVATION_MODULES = (
	"tests/test_activation_verify.py",
	"tests/test_activation_cross_repo.py",
	"tests/test_operator_step_issue.py",
	"tests/test_consumer_activation_gates.py",
)


class MovedSystemPythonLegNineteen12224ActivationContractTest(unittest.TestCase):
	"""The activation step runs on tests-system-python leg 5 instead of leg 19 (#12224)."""

	def setUp(self) -> None:
		self.jobs = yaml.safe_load(expanded_ci_text())["jobs"]
		self.job = self.jobs[SYSTEM_PYTHON_JOB_ID_10587]

	def guarded_names(self, leg: int) -> list[str]:
		guard = f"strategy.job-index == {leg}"
		return [step.get("name") for step in self.job["steps"] if str(step.get("if", "")) == guard]

	def test_activation_step_is_owned_by_the_system_python_job_on_leg_5(self) -> None:
		owners = [
			(job_id, step)
			for job_id, job in self.jobs.items()
			for step in job.get("steps", [])
			if step.get("name") == RELEASE_10703_ACTIVATION_STEP
		]
		self.assertEqual([owner for owner, _step in owners], [SYSTEM_PYTHON_JOB_ID_10587])
		guard = f"strategy.job-index == {SYSTEM_PYTHON_12224_TARGET_LEG}"
		self.assertEqual(owners[0][1].get("if"), guard)
		self.assertEqual(release_10703_guard(RELEASE_10703_ACTIVATION_STEP), guard)
		self.assertEqual(MOVED_RELEASE_10703_STEPS[RELEASE_10703_ACTIVATION_STEP][0], SYSTEM_PYTHON_12224_TARGET_LEG)

	def test_leg_19_keeps_only_its_other_single_leg_step(self) -> None:
		# The offloaded poll steps use a multi-leg guard and are not counted here.
		names = self.guarded_names(SYSTEM_PYTHON_12224_SOURCE_LEG)
		self.assertNotIn(RELEASE_10703_ACTIVATION_STEP, names)
		self.assertEqual(names, SYSTEM_PYTHON_12224_LEG_19_KEPT_STEPS)

	def test_leg_5_runs_exactly_three_guarded_steps(self) -> None:
		# The #10703 cap test skips leg 5's two #10432 steps; the exact list
		# keeps leg 5 from silently taking more.
		self.assertEqual(
			tuple(self.guarded_names(SYSTEM_PYTHON_12224_TARGET_LEG)),
			PROMOTE_11716_FORMER_LEG_KEPT_STEPS + (RELEASE_10703_ACTIVATION_STEP,),
		)

	def test_target_leg_avoids_reserved_legs(self) -> None:
		leg = SYSTEM_PYTHON_12224_TARGET_LEG
		self.assertIn(leg, self.job["strategy"]["matrix"]["system-python-shard"])
		selftest_steps = [step for step in self.job["steps"] if step.get("name") == VALIDATION_SELFTEST_STEP]
		self.assertEqual(len(selftest_steps), 1)
		selftest_match = re.fullmatch(r"strategy\.job-index == (\d+)", str(selftest_steps[0].get("if", "")))
		self.assertIsNotNone(selftest_match, "the validation self-test step must be guarded to one leg")
		self.assertNotEqual(leg, int(selftest_match.group(1)), "that leg runs the validation self-test step")
		self.assertNotIn(leg, POLL_OFFLOAD_11155_LEGS, "that leg runs the orchestrate-poll offload")
		earlier_legs = {
			moved_leg
			for moved_leg, _modules in (
				*MOVED_POLL_GROUP_TWO_10587_STEPS.values(),
				*MOVED_HEAL_10628_STEPS.values(),
				*MOVED_POLL_GROUP_THREE_10662_STEPS.values(),
			)
		}
		self.assertNotIn(leg, earlier_legs, "that leg already took a #10587, #10628 or #10662 step")

	def test_job_keeps_its_timeout_and_matrix(self) -> None:
		self.assertEqual(hosted_timeout_minutes(self.job.get("timeout-minutes")), SYSTEM_PYTHON_JOB_TIMEOUT_MINUTES_10459)
		self.assertGreaterEqual(len(self.job["strategy"]["matrix"]["system-python-shard"]), SYSTEM_PYTHON_10375_MIN_SHARDS)

	def test_step_body_is_unchanged(self) -> None:
		step = [step for step in self.job["steps"] if step.get("name") == RELEASE_10703_ACTIVATION_STEP][0]
		for module in SYSTEM_PYTHON_12224_ACTIVATION_MODULES:
			with self.subTest(module=module):
				self.assertIn(module, step["run"])
		self.assertIn("set -euo pipefail", step["run"])
		self.assertNotIn("uses", step)


class SourcedTailScripts12414ContractTest(unittest.TestCase):
	"""Raw ci.yml sources exactly the seven tails this file tests through expanded_ci_text() (#12414)."""

	def test_raw_ci_yml_sources_exactly_the_named_tails(self) -> None:
		sourced = re.findall(r"(?m)^ *source scripts/(ci_[a-z0-9_]+\.sh)$", CI_WF.read_text(encoding="utf-8"))
		self.assertEqual(sorted(sourced), sorted(CI_SOURCED_TAIL_SCRIPTS_12414))
		for script in CI_SOURCED_TAIL_SCRIPTS_12414:
			with self.subTest(script=script):
				self.assertTrue((REPO_ROOT / "scripts" / script).is_file())


if __name__ == "__main__":
	unittest.main()
