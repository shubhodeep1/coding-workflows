#!/usr/bin/env python3
"""Contract tests for the parallel job layout of `.github/workflows/ci.yml`.

Until #4707, CI ran as one `lint` job of about 120 sequential steps and
took 40-45 minutes. It now runs as parallel jobs, and the job id `lint`
names the aggregate job, which needs every other job. These tests pin what
keeps that split honest:

  1. `lint` needs every other CI job except the named advisory jobs in
     `ADVISORY_JOB_IDS`, so a new job cannot fall outside the aggregate
     status unless it is listed there on purpose;
  2. `lint` runs even when a needed job fails (`if: always()`) and fails
     unless every needed job succeeded. Without `always()` it would be
     skipped, and GitHub counts a skipped required check as passing;
  3. no test step runs in more than one job, and every job has a budget
     that keeps CI well under 20 minutes, except the pinned exceptions in
     `JOB_TIMEOUT_EXCEPTIONS_MINUTES` (#9916, #10400, #10459);
  4. `tests-system-python` splits its functions with
     `scripts/ci_system_python_shard.py` and the leg-load table (#12256), and caps how many of its legs run at once through
     `CI_SYSTEM_PYTHON_MAX_PARALLEL` (default 16, #10580); `orchestrate-poll`
     and `tests-sandbox-python` carry literal caps of 3 and 2 on hosted
     runners (#10927) and start every leg at once when a final CI, or an
     integration-branch push, is routed to droplets (#11868).

The aggregate step's shell is run for real against simulated `needs`
results, so the tests cover what it does, not only what it says.

Run directly: `python3 tests/test_ci_job_split_contract.py`.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from scripts.ci_budget_watch import hosted_timeout_minutes  # noqa: E402
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
AGGREGATE_JOB_ID = "lint"
AGGREGATE_STEP_NAME = "Require every CI job to succeed"
# Steps every job repeats to set itself up; everything else runs exactly once.
# "Verify the final-CI merge ref is current" follows every final-CI checkout
# (scripts/ci_final_merge_ref_fresh.sh; tests/test_ci_final_merge_ref_fresh.py).
PER_JOB_SETUP_STEPS = ("Checkout repository", "Verify the final-CI merge ref is current", "Setup Python", "Install Python CI dependencies")
MAX_JOB_TIMEOUT_MINUTES = 20
# Per-job exceptions to MAX_JOB_TIMEOUT_MINUTES. Adding or widening an entry
# here is a reviewed decision. #9916: the repository owner raised
# `orchestrate-poll` to 30 minutes after its shards were cancelled at the
# 20-minute cap on 2026-11-21 (runs 44915291684 and 44917124015).
# tests-sync-quick: 30 minutes for the delta suite after a clean merge-base
# update (merge-lease short critical section, Phase 2).
# #10400: the repository owner raised `tests-heal-plan-and-validation` to 30
# minutes after it took 18m08s of 20 (run 46343350862); its heal step cannot
# move whole (#7387).
# #10459: the repository owner raised `tests-system-python` to 30 minutes
# after leg 7 was cancelled at 20 with no test failure (final CI run
# 46597811875: shard step 16m51s, then the ~7.5-minute validation self-test
# step). 3-7 of 32 shards go past 12.5 minutes per run, a different one each time.
# tests-promote-stall-and-review: 30 since #11716 moved promote-cycle part 3
# back; two of six hosted runs were cancelled at 20 inside it (2026-12-22).
JOB_TIMEOUT_EXCEPTIONS_MINUTES = {"orchestrate-poll": 30, "tests-sync-quick": 30, "tests-heal-plan-and-validation": 30, "tests-system-python": 30, "tests-promote-stall-and-review": 30}
# The single `lint` job's budget before the #4707 split; no exception may
# reach it.
OLD_SINGLE_JOB_BUDGET_MINUTES = 45
# Jobs deliberately outside the aggregate: they run only on pushes to main,
# wait for the worker jobs so they can read their durations, and must never
# gate merges. Their own predicate and `lint.needs` exclusion are pinned in
# `tests/test_ci_budget_watch.py`. Adding a job here is a reviewed decision.
# They are skipped on pull requests, and a skipped needed job would fail the
# aggregate. `budget-watch` reads this run's job durations, so it has to
# wait for the worker jobs (#7012).
ADVISORY_JOB_IDS = frozenset({"budget-watch"})
# Alias kept for the advisory-job wiring test below.
POST_AGGREGATE_ADVISORY_JOBS = ADVISORY_JOB_IDS
# Pushes to main and the scheduled full runs on main (issue #10156).
ADVISORY_JOB_IF = "always() && (github.event_name == 'push' || github.event_name == 'schedule') && github.ref == 'refs/heads/main'"
# Issue #10156: on a push to main the seven gated test jobs wait for the delta
# job, which is skipped at once in every other run, and run only when it asks
# for the full suite. This is the one `needs` a worker job may carry.
MAIN_DELTA_JOB_ID = "tests-main-delta"
MAIN_DELTA_JOB_IF = "inputs.mode != 'quick' && ((github.event_name == 'push' && github.ref == 'refs/heads/main' && vars.MAIN_PUSH_DELTA_CI_ENABLED != 'false') || (github.event_name == 'push' && startsWith(github.ref, 'refs/heads/orchestrator/project-') && vars.INTEGRATION_PUSH_DELTA_CI_ENABLED != 'false') || (github.event_name == 'workflow_dispatch' && inputs.pr_number && inputs.pr_delta == 'true' && inputs.docs_only != 'true' && inputs.sync_quick != 'true'))"
MAIN_DELTA_GATED_IF = "!cancelled() && inputs.mode != 'quick' && inputs.docs_only != 'true' && inputs.sync_quick != 'true' && (((github.event_name != 'push' || ((github.ref != 'refs/heads/main' || vars.MAIN_PUSH_DELTA_CI_ENABLED == 'false') && (!startsWith(github.ref, 'refs/heads/orchestrator/project-') || vars.INTEGRATION_PUSH_DELTA_CI_ENABLED == 'false'))) && (github.event_name != 'workflow_dispatch' || inputs.pr_delta != 'true')) || (needs.tests-main-delta.result == 'success' && needs.tests-main-delta.outputs.full_required == 'true'))"
# Issue #10316: the shard legs of an over-cap delta selection wait for
# tests-main-delta's selection, and run only when it sharded the list.
MAIN_DELTA_SHARDS_JOB_ID = "tests-main-delta-shards"
MAIN_DELTA_SHARDS_JOB_IF = "inputs.mode != 'quick' && needs.tests-main-delta.outputs.full_required == 'false' && needs.tests-main-delta.outputs.shard_count != '0' && needs.tests-main-delta.outputs.shard_count != ''"
# Issue #11094: the gated jobs that also run a selected sharded test file in a
# held delta run (delta_owner_jobs); their `if:` adds one arm naming their id.
MAIN_DELTA_OWNER_JOBS = frozenset({"orchestrate-poll", "tests-heal-plan-and-validation", "tests-system-python"})


def _main_delta_gated_if(job_id: str) -> str:
	if job_id not in MAIN_DELTA_OWNER_JOBS:
		return MAIN_DELTA_GATED_IF
	# Issue #11659: tests-system-python also runs when orchestrate-poll owns the
	# poll module, because it runs that module's fast-fail and offload subsets.
	extra = ""
	if job_id == "tests-system-python":
		extra = (" || (needs.tests-main-delta.result == 'success' && needs.tests-main-delta.outputs.full_required == 'false'"
			" && contains(needs.tests-main-delta.outputs.delta_owner_jobs, ',orchestrate-poll,'))")
	return MAIN_DELTA_GATED_IF[:-1] + extra + (" || (needs.tests-main-delta.result == 'success' && needs.tests-main-delta.outputs.full_required == 'false'"
		f" && contains(needs.tests-main-delta.outputs.delta_owner_jobs, ',{job_id},')))")


MAIN_DELTA_GATED_JOBS = frozenset({
	"tests-hooks-and-orchestrator",
	"tests-heal-plan-and-validation",
	"tests-promote-stall-and-review",
	"tests-release-and-log-analysis",
	"orchestrate-poll",
	"tests-system-python",
	"tests-sandbox-python",
})
# The final-CI hand-back job (cut-ci-runner-time Phase 4) runs only after a
# failed `lint` in a workflow_dispatch run and gates nothing, so it is neither
# a worker job nor in `lint.needs`. Pinned in FinalCiFailedJobTest below.
FINAL_CI_JOB_IDS = frozenset({"final-ci-failed"})
FINAL_CI_JOB_IF = "failure() && !cancelled() && github.event_name == 'workflow_dispatch' && !inputs.runner_image && needs.lint.result == 'failure'"
# `lint` runs even when a needed job fails, except in quick mode, where its
# needed test jobs are skipped (Phase 4).
AGGREGATE_JOB_IF = "always() && inputs.mode != 'quick'"
# The droplet arm of a matrix `max-parallel` (issues #11421, #11868): true only
# in a first-attempt final CI, or integration-branch push run, routed to the
# runner-scaler droplets. Every
# droplet-arm `max-parallel` uses this exact condition.
_DROPLET_FINAL_CI_CONDITION = (
	"!inputs.runner_image && vars.CI_SELF_HOSTED_ENABLED == 'true'"
	" && github.repository == 'shubhodeep1/coding-workflows' && github.run_attempt == '1'"
	" && ((github.event_name == 'workflow_dispatch' && inputs.pr_number && inputs.self_hosted == 'true')"
	" || (vars.CW_DO_OVERFLOW == 'true' && github.event_name == 'push' && startsWith(github.ref, 'refs/heads/orchestrator/project-')))"
)


def _ci_jobs() -> dict:
	workflow = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
	jobs = workflow.get("jobs")
	if not isinstance(jobs, dict):
		raise AssertionError(f"jobs mapping missing in {CI_WORKFLOW}")
	return jobs


def _worker_job_ids(jobs: dict) -> list[str]:
	return [job_id for job_id in jobs if job_id != AGGREGATE_JOB_ID and job_id not in ADVISORY_JOB_IDS and job_id not in FINAL_CI_JOB_IDS]


def _aggregate_step() -> dict:
	steps = [step for step in _ci_jobs()[AGGREGATE_JOB_ID]["steps"] if step.get("name") == AGGREGATE_STEP_NAME]
	if len(steps) != 1:
		raise AssertionError(f"expected exactly one {AGGREGATE_STEP_NAME!r} step in the {AGGREGATE_JOB_ID} job")
	return steps[0]


def _run_aggregate(needs_json: str) -> subprocess.CompletedProcess[str]:
	environment = os.environ.copy()
	environment.pop("BASH_ENV", None)
	environment["CI_NEEDS_JSON"] = needs_json
	return subprocess.run(
		["bash", "-c", _aggregate_step()["run"]],
		env=environment,
		capture_output=True,
		text=True,
		check=False,
	)


def _needs(**results: str) -> str:
	return json.dumps({job_id: {"result": result, "outputs": {}} for job_id, result in results.items()})


class AggregateJobWiringTest(unittest.TestCase):
	def test_lint_needs_every_other_job(self) -> None:
		jobs = _ci_jobs()
		self.assertIn(AGGREGATE_JOB_ID, jobs)
		needs = jobs[AGGREGATE_JOB_ID]["needs"]
		self.assertIsInstance(needs, list)
		self.assertEqual(sorted(needs), sorted(_worker_job_ids(jobs)))
		self.assertEqual(len(needs), len(set(needs)))

	def test_advisory_jobs_never_gate_the_aggregate(self) -> None:
		"""A job treated as advisory here must not also gate the aggregate."""
		jobs = _ci_jobs()
		needs = jobs[AGGREGATE_JOB_ID]["needs"]
		for job_id in sorted(ADVISORY_JOB_IDS):
			if job_id not in jobs:
				continue
			with self.subTest(job=job_id):
				self.assertNotIn(job_id, needs)

	def test_lint_runs_even_when_a_needed_job_fails(self) -> None:
		self.assertEqual(_ci_jobs()[AGGREGATE_JOB_ID]["if"], AGGREGATE_JOB_IF)

	def test_lint_reads_every_needed_result(self) -> None:
		self.assertEqual(_aggregate_step()["env"]["CI_NEEDS_JSON"], "${{ toJSON(needs) }}")

	def test_no_other_job_waits_on_another(self) -> None:
		"""The split only helps if the worker jobs start together.

		Exception (issue #10156): the seven gated test jobs need
		tests-main-delta, which is skipped at once outside a push to main.
		Issue #10316: so do the delta shard legs, which run only on a push to
		main whose selection was sharded.
		"""
		jobs = _ci_jobs()
		for job_id in _worker_job_ids(jobs):
			with self.subTest(job=job_id):
				if job_id in MAIN_DELTA_GATED_JOBS:
					self.assertEqual(jobs[job_id]["needs"], MAIN_DELTA_JOB_ID)
					self.assertEqual(jobs[job_id]["if"], _main_delta_gated_if(job_id))
				elif job_id == MAIN_DELTA_SHARDS_JOB_ID:
					self.assertEqual(jobs[job_id]["needs"], MAIN_DELTA_JOB_ID)
					self.assertEqual(jobs[job_id]["if"], MAIN_DELTA_SHARDS_JOB_IF)
				else:
					self.assertNotIn("needs", jobs[job_id])
		self.assertEqual(jobs[MAIN_DELTA_JOB_ID]["if"], MAIN_DELTA_JOB_IF)

	def test_advisory_jobs_stay_outside_the_aggregate_and_main_only(self) -> None:
		jobs = _ci_jobs()
		for job_id in POST_AGGREGATE_ADVISORY_JOBS:
			with self.subTest(job=job_id):
				self.assertIn(job_id, jobs)
				self.assertNotIn(job_id, jobs[AGGREGATE_JOB_ID]["needs"])
				self.assertEqual(jobs[job_id]["if"], ADVISORY_JOB_IF)
				self.assertEqual(jobs[job_id]["steps"][0].get("name"), "Checkout repository")


class FinalCiFailedJobTest(unittest.TestCase):
	"""cut-ci-runner-time Phase 4: a red final CI run goes back to review."""

	def test_job_runs_only_after_a_failed_lint_in_dispatch_runs(self) -> None:
		jobs = _ci_jobs()
		for job_id in sorted(FINAL_CI_JOB_IDS):
			with self.subTest(job=job_id):
				job = jobs[job_id]
				self.assertEqual(job["needs"], AGGREGATE_JOB_ID)
				self.assertEqual(job["if"], FINAL_CI_JOB_IF)
				self.assertNotIn(job_id, jobs[AGGREGATE_JOB_ID]["needs"])

	def test_job_runs_the_trusted_script_from_the_default_branch(self) -> None:
		job = _ci_jobs()["final-ci-failed"]
		checkout = job["steps"][0]
		self.assertEqual(checkout["with"]["ref"], "${{ github.event.repository.default_branch }}")
		self.assertIs(checkout["with"]["persist-credentials"], False)
		step = job["steps"][1]
		self.assertEqual(step["run"], "bash scripts/review_final_ci_failed.sh")
		self.assertEqual(step["env"]["PR_NUMBER"], "${{ inputs.pr_number }}")
		self.assertEqual(step["env"]["PR_HEAD_SHA"], "${{ github.sha }}")
		self.assertTrue((REPO_ROOT / "scripts" / "review_final_ci_failed.sh").is_file())

	def test_worker_jobs_skip_in_quick_mode_except_static_checks(self) -> None:
		jobs = _ci_jobs()
		for job_id in _worker_job_ids(jobs):
			with self.subTest(job=job_id):
				if job_id == "static-checks":
					self.assertNotIn("if", jobs[job_id])
				elif job_id == MAIN_DELTA_JOB_ID:
					# Runs only on a push to main; tests/test_ci_main_delta.py pins it.
					self.assertEqual(jobs[job_id]["if"], MAIN_DELTA_JOB_IF)
				elif job_id == MAIN_DELTA_SHARDS_JOB_ID:
					# Needs tests-main-delta, which quick mode skips, so the legs
					# skip too; tests/test_ci_main_delta.py pins the job.
					self.assertEqual(jobs[job_id]["if"], MAIN_DELTA_SHARDS_JOB_IF)
				elif job_id == "tests-sync-quick":
					# Runs only in a sync-quick final-CI dispatch, never in quick
					# mode; tests/test_ci_sync_quick.py pins that gate.
					self.assertEqual(jobs[job_id]["if"], "inputs.mode != 'quick' && github.event_name == 'workflow_dispatch' && inputs.sync_quick == 'true'")
				else:
					# Docs-only and sync-quick final CI also skip them;
					# tests/test_ci_docs_only_final_ci.py and
					# tests/test_ci_sync_quick.py pin those gates.
					self.assertEqual(jobs[job_id]["if"], _main_delta_gated_if(job_id))


class SystemPythonJobTest(unittest.TestCase):
	"""`tests-system-python` must test the runner's own interpreter (#9233)."""

	SYSTEM_PYTHON_JOB_ID = "tests-system-python"
	SANDBOX_PYTHON_JOB_ID = "tests-sandbox-python"

	def _steps(self) -> dict:
		return {step.get("name"): step for step in _ci_jobs()[self.SYSTEM_PYTHON_JOB_ID]["steps"]}

	def test_system_python_job_uses_the_runner_interpreter(self) -> None:
		jobs = _ci_jobs()
		for step in jobs[self.SYSTEM_PYTHON_JOB_ID]["steps"]:
			with self.subTest(step=step.get("name")):
				if step.get("name") == "Setup Python 3.12 for offloaded orchestrate poll tests":
					# #11155: 3.12 only for the offloaded poll tests; it must not
					# touch PATH, so the job keeps testing /usr/bin/python3.
					self.assertEqual(str(step.get("with", {}).get("update-environment")).lower(), "false")
					self.assertIn("strategy.job-index", step.get("if", ""))
					continue
				self.assertFalse(str(step.get("uses", "")).startswith("actions/setup-python"))
		steps = self._steps()
		self.assertIn('/usr/bin/python3 -m venv "${RUNNER_TEMP}/system-python-venv"', steps["Setup Python"]["run"])
		self.assertIn("GITHUB_PATH", steps["Setup Python"]["run"])
		install = steps["Install Python CI dependencies"]["run"]
		self.assertIn("sys.base_prefix", install)
		self.assertIn('!= "/usr"', install)
		# Pinned like every other ci.yml job; the nightly runner-image canary
		# passes runner_image: ubuntu-latest (tests/test_runner_image_pin_contract.py).
		# Issue #11421: the per-run droplet label for a routed final CI; the
		# pinned hosted image everywhere else (tests/test_runner_image_pin_contract.py).
		self.assertEqual(
			jobs[self.SYSTEM_PYTHON_JOB_ID]["runs-on"],
			"${{ inputs.runner_image || (vars.CI_SELF_HOSTED_ENABLED == 'true' && github.repository == 'shubhodeep1/coding-workflows'"
			" && github.run_attempt == '1' && ((github.event_name == 'workflow_dispatch' && inputs.pr_number && inputs.self_hosted == 'true')"
			" || (vars.CI_QUICK_SELF_HOSTED_ENABLED == 'true' && github.event_name == 'pull_request' && inputs.mode == 'quick'"
			" && github.event.pull_request.head.repo.full_name == github.repository)"
			" || (vars.CW_DO_OVERFLOW == 'true' && github.event_name == 'push' && startsWith(github.ref, 'refs/heads/orchestrator/project-')))"
			" && format('do-runner-ci-{0}', github.run_id)) || 'ubuntu-26.04' }}",
		)

	def test_system_python_shards_come_from_the_matrix(self) -> None:
		job = _ci_jobs()[self.SYSTEM_PYTHON_JOB_ID]
		shards = job["strategy"]["matrix"]["system-python-shard"]
		self.assertEqual(shards, list(range(len(shards))))
		self.assertFalse(job["strategy"]["fail-fast"])
		shard_step = self._steps()["System-Python test shard"]
		self.assertEqual(shard_step["env"]["CI_SYSTEM_PYTHON_SHARD_INDEX"], "${{ strategy.job-index }}")
		self.assertEqual(shard_step["env"]["CI_SYSTEM_PYTHON_SHARD_TOTAL"], "${{ strategy.job-total }}")
		self.assertIn("pytest --collect-only -q -p no:cacheprovider tests", shard_step["run"])
		# Issue #12256: the leg's functions come from the weighted shard script
		# and the committed leg-load table, never from the inline awk split.
		self.assertIn(
			'python3 scripts/ci_system_python_shard.py --tests "${all_tests}" --index "${shard_index}" --total "${shard_total}"'
			' --table tests/ci_system_python_leg_load.json > "${shard_file}"',
			shard_step["run"],
		)
		self.assertNotIn("'NR % total == n'", shard_step["run"])
		# The invocation line itself, not a comment that names the script.
		invocations = [line for line in shard_step["run"].splitlines() if line.strip().startswith("python3 scripts/ci_system_python_shard.py")]
		self.assertEqual(len(invocations), 1)
		self.assertNotIn("||", invocations[0])
		self.assertTrue((REPO_ROOT / "scripts" / "ci_system_python_shard.py").is_file())
		# One sequential pytest process used one of the runner's four cores. The
		# short --basetemp keeps broker sockets under the AF_UNIX path limit.
		self.assertIn('--durations=15 -n 4 --basetemp=/tmp/pt "${shard_tests[@]}"', shard_step["run"])
		self.assertIn("pytest-xdist", self._steps()["Install Python CI dependencies"]["run"])

	def test_system_python_leg_load_table_matches_the_matrix(self) -> None:
		"""#12256: the committed table has one entry per leg, so it is not ignored."""
		from scripts.ci_system_python_shard import load_table

		shards = _ci_jobs()[self.SYSTEM_PYTHON_JOB_ID]["strategy"]["matrix"]["system-python-shard"]
		table_path = REPO_ROOT / "tests" / "ci_system_python_leg_load.json"
		table = json.loads(table_path.read_text(encoding="utf-8"))
		self.assertEqual(len(table["pinned_seconds"]), len(shards))
		loaded, reason = load_table(table_path, len(shards))
		self.assertEqual(reason, "ok")
		self.assertIsNotNone(loaded)
		# A non-uniform table with no shard seconds silently gives the equal split.
		if len(set(table["pinned_seconds"])) > 1:
			self.assertGreater(table["shard_seconds_total"], 0)

	def test_system_python_max_parallel_reads_repo_variable(self) -> None:
		"""#10580: cap how many legs run at once so one run leaves runner slots.

		The cap reads `CI_SYSTEM_PYTHON_MAX_PARALLEL` with a default of 16, so
		the orchestrate poll and the merge jobs still find a runner while a
		full CI run is going. Sharding is unchanged: the shard step still reads
		`strategy.job-total`, which counts every leg, not only the running ones.
		"""
		job = _ci_jobs()[self.SYSTEM_PYTHON_JOB_ID]
		strategy = job["strategy"]
		# Issue #11421: a final CI routed to the runner-scaler droplets runs
		# all 32 legs at once (droplet arm); the hosted arm keeps the #10580 cap.
		self.assertEqual(
			strategy.get("max-parallel"),
			"${{ fromJSON((" + _DROPLET_FINAL_CI_CONDITION
			+ " && '32') || vars.CI_SYSTEM_PYTHON_MAX_PARALLEL || '16') }}",
		)
		self.assertEqual(len(strategy["matrix"]["system-python-shard"]), 32)
		self.assertIs(strategy["fail-fast"], False)
		default_cap = 16
		self.assertLess(default_cap, len(strategy["matrix"]["system-python-shard"]))
		shard_step = self._steps()["System-Python test shard"]
		self.assertEqual(shard_step["env"]["CI_SYSTEM_PYTHON_SHARD_TOTAL"], "${{ strategy.job-total }}")

	def test_orchestrate_poll_and_sandbox_python_cap_running_legs(self) -> None:
		"""#10927: one CI run cannot take every free runner slot.

		The hosted caps are literal fallbacks (no variable), the per-leg
		`timeout-minutes` and the matrices are unchanged, and each hosted cap is
		below its leg count. #11868: a final CI, or integration-branch push,
		routed to droplets runs on its own single-use droplets, so its droplet
		arm equals the leg count and every leg starts at once (run 51449721914).
		"""
		jobs = _ci_jobs()
		for job_id, matrix_key, cap, timeout in (
			("orchestrate-poll", "poll-group", 3, 30),
			(self.SANDBOX_PYTHON_JOB_ID, "sandbox-family", 2, 20),
		):
			with self.subTest(job=job_id):
				strategy = jobs[job_id]["strategy"]
				leg_count = len(strategy["matrix"][matrix_key])
				expression = strategy.get("max-parallel")
				self.assertEqual(
					expression,
					"${{ fromJSON((" + _DROPLET_FINAL_CI_CONDITION + f" && '{leg_count}') || '{cap}') }}}}",
				)
				arms = re.search(r"&& '(\d+)'\) \|\| '(\d+)'\) }}$", expression)
				self.assertIsNotNone(arms, expression)
				self.assertEqual(int(arms.group(1)), leg_count)
				self.assertEqual(int(arms.group(2)), cap)
				self.assertIs(strategy["fail-fast"], False)
				self.assertLess(cap, len(strategy["matrix"][matrix_key]))
				self.assertEqual(hosted_timeout_minutes(jobs[job_id]["timeout-minutes"]), timeout)

	def test_system_python_shard_count_covers_budget(self) -> None:
		# 24 shards let shard 11 take 15m16s of 20 minutes (run 43412753795, #9469).
		shards = _ci_jobs()[self.SYSTEM_PYTHON_JOB_ID]["strategy"]["matrix"]["system-python-shard"]
		self.assertGreaterEqual(
			len(shards),
			32,
			"run 43412753795 (#9469): 24 shards left shard 11 at 15m16s of its 20-minute timeout",
		)

	def test_system_python_shard_keeps_default_tmpdir(self) -> None:
		"""Regression guard for run 43053071771 (#9313).

		A `TMPDIR` under `RUNNER_TEMP` made pytest's `tmp_path` long enough to
		push the heal tests' broker socket past the 108-byte `AF_UNIX` limit.
		A short `/tmp/...` `TMPDIR` stays allowed.
		"""
		step = self._steps()["System-Python test shard"]
		long_tmpdir_markers = ("runner_temp", "runner.temp", "/home/runner/work")
		step_tmpdir = (step.get("env") or {}).get("TMPDIR")
		if step_tmpdir is not None:
			step_tmpdir_value = str(step_tmpdir).lower()
			self.assertNotIn("runner_temp", step_tmpdir_value)
			self.assertNotIn("runner.temp", step_tmpdir_value)
			self.assertFalse(step_tmpdir_value.startswith("/home/runner/work"), step_tmpdir_value)
		# The shard step inherits a job-level `TMPDIR`, so hold it to the same rule.
		job_tmpdir = (_ci_jobs()[self.SYSTEM_PYTHON_JOB_ID].get("env") or {}).get("TMPDIR")
		if job_tmpdir is not None:
			job_tmpdir_value = str(job_tmpdir).lower()
			for marker in ("runner_temp", "runner.temp"):
				self.assertNotIn(marker, job_tmpdir_value)
			self.assertFalse(job_tmpdir_value.startswith("/home/runner/work"), job_tmpdir_value)
		for raw_line in str(step.get("run", "")).splitlines():
			run_line = raw_line.strip()
			if not run_line or run_line.startswith("#") or "TMPDIR=" not in run_line:
				continue
			with self.subTest(line=run_line):
				for marker in long_tmpdir_markers:
					self.assertNotIn(marker, run_line.lower())

	def test_system_python_shard_count_fits_the_job_budget(self) -> None:
		shards = _ci_jobs()[self.SYSTEM_PYTHON_JOB_ID]["strategy"]["matrix"]["system-python-shard"]
		self.assertGreaterEqual(
			len(shards),
			24,
			"run 43053071771: 12 system-python shards hit the 20-minute job budget",
		)

	def test_main_delta_shards_install_pytest_xdist(self) -> None:
		"""#12259: run-shard runs each pytest file on four xdist workers."""
		steps = [step for step in _ci_jobs()[MAIN_DELTA_SHARDS_JOB_ID]["steps"] if step.get("name") == "Install Python CI dependencies"]
		self.assertEqual(len(steps), 1)
		self.assertIn("pytest-xdist", steps[0]["run"].split())

	def test_runtime_python_jobs_gate_lint_and_feed_budget_watch(self) -> None:
		jobs = _ci_jobs()
		for job_id in (self.SYSTEM_PYTHON_JOB_ID, self.SANDBOX_PYTHON_JOB_ID):
			with self.subTest(job=job_id):
				self.assertIn(job_id, jobs[AGGREGATE_JOB_ID]["needs"])
				self.assertIn(job_id, jobs["budget-watch"]["needs"])


class AggregateJobBehaviourTest(unittest.TestCase):
	def test_all_success_passes(self) -> None:
		result = _run_aggregate(_needs(**{"static-checks": "success", "orchestrate-poll": "success"}))
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertIn("All 2 CI jobs succeeded.", result.stdout)

	def test_any_other_result_fails_and_is_named(self) -> None:
		for bad_result in ("failure", "cancelled", "skipped"):
			with self.subTest(result=bad_result):
				completed = _run_aggregate(_needs(**{"static-checks": "success", "orchestrate-poll": bad_result}))
				self.assertEqual(completed.returncode, 1)
				self.assertIn("CI jobs that did not succeed: orchestrate-poll", completed.stdout)

	def test_every_unsuccessful_job_is_listed(self) -> None:
		completed = _run_aggregate(
			_needs(**{"static-checks": "failure", "tests-a": "success", "orchestrate-poll": "cancelled"})
		)
		self.assertEqual(completed.returncode, 1)
		self.assertIn("static-checks, orchestrate-poll", completed.stdout)

	def test_empty_or_unreadable_results_fail_closed(self) -> None:
		for needs_json in ("{}", "", "not json"):
			with self.subTest(needs_json=needs_json):
				self.assertNotEqual(_run_aggregate(needs_json).returncode, 0)


class JobLayoutTest(unittest.TestCase):
	def test_every_job_has_a_budget_well_under_the_old_one(self) -> None:
		for job_id, job in _ci_jobs().items():
			with self.subTest(job=job_id):
				self.assertIsInstance(hosted_timeout_minutes(job.get("timeout-minutes")), int)
				self.assertGreater(hosted_timeout_minutes(job["timeout-minutes"]), 0)
				self.assertLessEqual(
					hosted_timeout_minutes(job["timeout-minutes"]),
					JOB_TIMEOUT_EXCEPTIONS_MINUTES.get(job_id, MAX_JOB_TIMEOUT_MINUTES),
				)

	def test_timeout_exceptions_are_pinned(self) -> None:
		jobs = _ci_jobs()
		for job_id, exception_minutes in JOB_TIMEOUT_EXCEPTIONS_MINUTES.items():
			with self.subTest(job=job_id):
				self.assertIn(job_id, jobs)
				self.assertEqual(hosted_timeout_minutes(jobs[job_id].get("timeout-minutes")), exception_minutes)
				self.assertGreater(exception_minutes, MAX_JOB_TIMEOUT_MINUTES)
				self.assertLess(exception_minutes, OLD_SINGLE_JOB_BUDGET_MINUTES)

	def test_no_step_runs_in_more_than_one_job(self) -> None:
		seen: dict[str, str] = {}
		for job_id, job in _ci_jobs().items():
			for step in job.get("steps", []):
				step_name = step.get("name")
				if step_name in PER_JOB_SETUP_STEPS:
					continue
				with self.subTest(step=step_name):
					self.assertNotIn(step_name, seen, f"{step_name!r} runs in {seen.get(step_name)} and {job_id}")
				seen[step_name] = job_id

	def test_every_worker_job_sets_itself_up_first(self) -> None:
		jobs = _ci_jobs()
		for job_id in _worker_job_ids(jobs):
			with self.subTest(job=job_id):
				step_names = [step.get("name") for step in jobs[job_id]["steps"]]
				self.assertEqual(step_names[0], "Checkout repository")
				for setup_step in PER_JOB_SETUP_STEPS:
					self.assertIn(setup_step, step_names)

	def test_this_contract_is_wired_into_ci(self) -> None:
		self.assertIn(
			"PYTHONDONTWRITEBYTECODE=1 python3 tests/test_ci_job_split_contract.py",
			CI_WORKFLOW.read_text(encoding="utf-8"),
		)


# #12361: run 52168288080 spent 3,598 s in the tests-main-delta checkout until
# the job timeout cancelled it; the step now fails a stalled clone at 15 minutes.
MAIN_DELTA_CHECKOUT_TIMEOUT_MINUTES = 15


class MainDeltaCheckoutTimeoutTest(unittest.TestCase):
	def test_delta_checkout_has_a_step_timeout(self) -> None:
		job = _ci_jobs()[MAIN_DELTA_JOB_ID]
		step = job["steps"][0]
		self.assertEqual(step["name"], "Checkout repository")
		self.assertIs(type(step.get("timeout-minutes")), int)
		self.assertEqual(step["timeout-minutes"], MAIN_DELTA_CHECKOUT_TIMEOUT_MINUTES)
		# A step timeout at or above the job timeout does nothing on the hosted route.
		self.assertLess(step["timeout-minutes"], hosted_timeout_minutes(job["timeout-minutes"]))


if __name__ == "__main__":
	unittest.main()
