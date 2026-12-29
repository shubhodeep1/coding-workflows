#!/usr/bin/env python3
"""coding-workflows' own jobs overflow to droplets while GitHub-hosted runners are backed up.

The runner scaler keeps the repository variable CW_DO_OVERFLOW "true" once
the oldest queued GitHub-hosted job of this repository has waited 15 minutes
("false" again below 5). Every job of this repository's workflows then asks
for its run's single-use `do-runner-ci-<run id>` label, which the scaler
serves after checking the run against the API (head repository
coding-workflows, attempt 1). The workflow-side guard repeats both checks and
keeps a fork's pull request on GitHub-hosted runners; in any other repository
(a consumer calling a reusable workflow) the branch is false.

Never routed: the repair path (heal, triage, alert intake, and the heal-report
jobs of clarify, plan, implement and validate), the runner checks and image
builds (including the nightly harness-sandbox-check), rollback-stable, and the
workflows that route final CI, CI quick and the review agent on their own
(ci.yml, review_autofix.yml). review_autofix.yml routes the review agent itself;
only its `gate` and `deterministic-skip-merge` jobs overflow (#12158, #12206),
through REVIEW_PATH_OVERFLOW_BRANCH, which adds a closed-PR guard and so never
routes a closed pull request's run.
ci.yml reads CW_DO_OVERFLOW only in its own
droplet route, for attempt-1 pushes to orchestrator/project-* branches: the
runs-on, the droplet timeout and, for the orchestrate-poll,
tests-system-python and tests-sandbox-python matrices, the droplet arm of
max-parallel.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = ROOT / ".github" / "workflows"
BRANCH = (
	"(vars.CW_DO_OVERFLOW == 'true' && github.repository == 'shubhodeep1/coding-workflows'"
	" && github.run_attempt == '1'"
	" && (!github.event.pull_request || github.event.pull_request.head.repo.full_name == github.repository)"
	" && format('do-runner-ci-{0}', github.run_id))"
)
EXCLUDED = {
	# Route final CI, CI quick and the review agent themselves; review_autofix.yml's
	# gate and deterministic-skip-merge carry REVIEW_PATH_OVERFLOW_BRANCH instead of
	# the generic branch (#12158, #12206).
	"ci.yml", "review_autofix.yml",
	# The repair path must not depend on the droplet fleet.
	"check_failure_triage.yml", "internal-check-failure-triage.yml", "workflow_failure_heal.yml",
	"workflow-failure-heal-intake.yml", "workflow_failure_heal_non_retryable_backfill.yml",
	"alert-self-fix.yml", "alert-triage.yml", "alert-inbox-intake.yml",
	# The runner checks, image builds and the rollback must work when droplets do not.
	"runner-env-gap-check.yml", "runner-image-rebake.yml", "runner-scaler-health-probe.yml",
	"publish-sandbox-images.yml", "rollback-stable.yml",
}
# Single jobs kept off the overflow branch inside otherwise routed workflows, as (workflow file, job id):
# the heal-report repair-path jobs and the nightly runner-image sandbox check keep their previous runner.
# tests/test_pipeline_runs_on_switch.py and tests/test_runner_image_pin_contract.py keep copies of this set
# as CW_OVERFLOW_EXCLUDED_JOBS; test_copies_in_other_tests_match_the_contract holds them equal.
OVERFLOW_EXCLUDED_JOBS = frozenset({
	("clarify.yml", "heal-report"), ("plan.yml", "heal-report"), ("implement.yml", "heal-report"),
	("validate.yml", "heal-report"), ("nightly-validation-selftest.yml", "harness-sandbox-check"),
})
# Issue #12158: review_autofix.yml's gate overflows with the generic branch plus a closed-PR guard
# (issue #12206: so does deterministic-skip-merge, which merges an already-reviewed head),
# because the runner scaler rejects a closed pull request's review run (pr_not_open) with a cancel
# and drops its re-run, so the run's post-merge jobs would be lost. tests/test_pipeline_runs_on_switch.py and tests/test_runner_image_pin_contract.py keep
# copies as CW_REVIEW_PATH_OVERFLOW_BRANCH; test_copies_in_other_tests_match_the_contract holds them equal.
_REVIEW_PATH_GUARD_ANCHOR = " && (!github.event.pull_request"
assert BRANCH.count(_REVIEW_PATH_GUARD_ANCHOR) == 1
REVIEW_PATH_OVERFLOW_BRANCH = BRANCH.replace(_REVIEW_PATH_GUARD_ANCHOR, " && github.event.action != 'closed'" + _REVIEW_PATH_GUARD_ANCHOR)
REVIEW_PATH_OVERFLOW_FILE = "review_autofix.yml"
REVIEW_PATH_OVERFLOW_JOBS = frozenset({"gate", "deterministic-skip-merge"})
# Short review_autofix.yml jobs no merge waits on; they keep their hosted runner (#12206).
REVIEW_HOSTED_JOBS = ("post-merge-validate-dispatch", "post-merge-force-poll", "claude-fixer-auto-merge", "fingerprint-cap-block")
# A routed job's timeout must leave room for boot inside the scaler's default 300-minute droplet lifetime.
DROPLET_JOB_TIMEOUT_CAP = 285
# Routed jobs whose cap (360 when unset) is longer; they need RUNNER_SCALER_MAX_LIFETIME_MINUTES >= 380
# (the CW_DO_OVERFLOW entry under 'Workflow architecture' in the agents doc records this decision).
# Do not add to this set without that scaler setting.
LONG_ROUTED_JOBS = {
	("test-and-mark-stable.yml", "e2e-smoke-test"), ("test-and-mark-stable.yml", "orphan-workflows-test"),
	("promote-main-to-stable.yml", "cycle"), ("orchestrate_poll.yml", "poll"),
	("review_autofix_sweep.yml", "sweep"), ("internal-cancel-on-pr-close.yml", "heal-pr-reconcile"),
}


def _jobs(path: Path) -> dict:
	doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
	jobs = doc.get("jobs") or {}
	return {job_id: job for job_id, job in jobs.items() if isinstance(job, dict) and "uses" not in job}


def test_excluded_workflows_exist_and_only_ci_reads_the_variable() -> None:
	for name in sorted(EXCLUDED):
		path = WORKFLOWS_DIR / name
		assert path.is_file(), name
		if name == "ci.yml":
			continue
		text = path.read_text(encoding="utf-8")
		if name == REVIEW_PATH_OVERFLOW_FILE:
			# Only the review-path jobs read the variable, once each in their runs-on.
			for job_id, job in _jobs(path).items():
				if job_id not in REVIEW_PATH_OVERFLOW_JOBS:
					assert "CW_DO_OVERFLOW" not in str(job.get("runs-on")), (name, job_id)
			runs_on_reads = [line for line in text.splitlines() if "vars.CW_DO_OVERFLOW" in line]
			assert len(runs_on_reads) == len(REVIEW_PATH_OVERFLOW_JOBS), (name, runs_on_reads)
			assert all(line.lstrip().startswith("runs-on: ") for line in runs_on_reads), (name, runs_on_reads)
			continue
		assert "CW_DO_OVERFLOW" not in text, name


def test_review_gate_carries_the_review_path_overflow_branch() -> None:
	jobs = _jobs(WORKFLOWS_DIR / REVIEW_PATH_OVERFLOW_FILE)
	expected = "${{ vars.PIPELINE_RUNS_ON == 'do-runner' && 'do-runner' || " + REVIEW_PATH_OVERFLOW_BRANCH + " || 'ubuntu-latest' }}"
	for job_id in sorted(REVIEW_PATH_OVERFLOW_JOBS):
		assert job_id in jobs, job_id
		assert jobs[job_id].get("runs-on") == expected, (job_id, jobs[job_id].get("runs-on"))
		timeout = jobs[job_id].get("timeout-minutes")
		assert isinstance(timeout, int) and timeout <= DROPLET_JOB_TIMEOUT_CAP, (job_id, timeout)
	# The review agent keeps its own routing.
	assert "CW_DO_OVERFLOW" not in str(jobs["codex-agent"].get("runs-on"))


def test_skip_merge_overflow_matches_the_gate() -> None:
	# Issue #12206: deterministic-skip-merge overflows with exactly the gate's expression.
	jobs = _jobs(WORKFLOWS_DIR / REVIEW_PATH_OVERFLOW_FILE)
	runs_on = jobs["deterministic-skip-merge"].get("runs-on")
	assert runs_on == jobs["gate"].get("runs-on"), runs_on
	# The branch sits between the PIPELINE_RUNS_ON switch and the hosted fallback.
	head, sep, fallback = runs_on.partition(" || " + REVIEW_PATH_OVERFLOW_BRANCH)
	assert sep and head == "${{ vars.PIPELINE_RUNS_ON == 'do-runner' && 'do-runner'" and fallback == " || 'ubuntu-latest' }}", runs_on
	# Each guard keeps the branch false for a consumer, a re-run, a closing run and a fork's PR.
	for guard in (
		"github.repository == 'shubhodeep1/coding-workflows'",
		"github.run_attempt == '1'",
		"github.event.action != 'closed'",
		"github.event.pull_request.head.repo.full_name == github.repository",
	):
		assert guard in REVIEW_PATH_OVERFLOW_BRANCH, guard
	for job_id in REVIEW_HOSTED_JOBS:
		assert job_id in jobs, job_id
		assert "CW_DO_OVERFLOW" not in str(jobs[job_id].get("runs-on")), job_id


def test_ci_reads_the_variable_only_for_integration_branch_pushes() -> None:
	# ci.yml's jobs share one expression (tests/test_runner_image_pin_contract.py):
	# the runs-on and the longer droplet timeout of a job must agree. A routed
	# matrix whose max-parallel has a droplet arm (#11868) carries it a third
	# time, so a routed integration push starts every leg at once.
	arm = "(vars.CW_DO_OVERFLOW == 'true' && github.event_name == 'push' && startsWith(github.ref, 'refs/heads/orchestrator/project-'))"
	droplet_cap_jobs = {"orchestrate-poll", "tests-system-python", "tests-sandbox-python"}
	jobs = _jobs(WORKFLOWS_DIR / "ci.yml")
	routed = {job_id for job_id, job in jobs.items() if "do-runner-ci-" in str(job.get("runs-on"))}
	assert routed
	assert droplet_cap_jobs <= routed
	for job_id, job in jobs.items():
		text = str(job)
		expected = (3 if job_id in droplet_cap_jobs else 2) if job_id in routed else 0
		assert text.count("CW_DO_OVERFLOW") == text.count(arm) == expected, job_id
		if job_id in routed:
			assert arm in job["runs-on"] and arm in job["timeout-minutes"], job_id
		if job_id in droplet_cap_jobs:
			assert arm in str(job["strategy"]["max-parallel"]), job_id


@pytest.mark.parametrize("path", [p for p in sorted(WORKFLOWS_DIR.glob("*.yml")) if p.name not in EXCLUDED], ids=lambda p: p.name)
def test_every_other_job_carries_the_overflow_branch_before_its_fallback(path: Path) -> None:
	for job_id, job in _jobs(path).items():
		if (path.name, job_id) in OVERFLOW_EXCLUDED_JOBS:
			continue
		runs_on = job.get("runs-on")
		assert isinstance(runs_on, str), (path.name, job_id, runs_on)
		assert runs_on.count(BRANCH) == 1, (path.name, job_id, runs_on)
		# The branch comes last but one, so its fallback is the job's previous runner.
		head, _, fallback = runs_on.rpartition(BRANCH)
		assert fallback.startswith(" || 'ubuntu-") and fallback.endswith("' }}"), (path.name, job_id, runs_on)
		assert head == "${{ " or (head.startswith("${{ vars.PIPELINE_RUNS_ON == 'do-runner' && ") and head.endswith(" || ")), (path.name, job_id, runs_on)
		# The scaler destroys a droplet older than RUNNER_SCALER_MAX_LIFETIME_MINUTES (300 by default, boot included).
		if (path.name, job_id) not in LONG_ROUTED_JOBS:
			assert int(job.get("timeout-minutes") or 360) <= DROPLET_JOB_TIMEOUT_CAP, (path.name, job_id, "timeout above the droplet lifetime")


def test_excluded_jobs_exist_and_never_read_the_variable() -> None:
	# A job in OVERFLOW_EXCLUDED_JOBS must stay real and must not pick the overflow branch up again.
	for name, job_id in sorted(OVERFLOW_EXCLUDED_JOBS):
		assert name not in EXCLUDED, (name, job_id)
		jobs = _jobs(WORKFLOWS_DIR / name)
		assert job_id in jobs, (name, job_id)
		assert "CW_DO_OVERFLOW" not in str(jobs[job_id].get("runs-on")), (name, job_id)


def test_copies_in_other_tests_match_the_contract() -> None:
	# The other workflow tests keep their own copy of the branch and exclusion set; they must not drift.
	for path in sorted(p for p in (ROOT / "tests").glob("test_*.py") if p.name != Path(__file__).name):
		text = path.read_text(encoding="utf-8")
		if "CW_OVERFLOW_BRANCH = " in text:
			assert f'CW_OVERFLOW_BRANCH = "{BRANCH}"' in text, path.name
		if "CW_REVIEW_PATH_OVERFLOW_BRANCH = " in text:
			assert f'CW_REVIEW_PATH_OVERFLOW_BRANCH = "{REVIEW_PATH_OVERFLOW_BRANCH}"' in text, path.name
		for names in re.findall(r"CW_OVERFLOW_EXCLUDED_FILES = frozenset\(\{([^}]*)\}\)", text):
			assert set(re.findall(r'"([^"]+)"', names)) <= EXCLUDED, path.name
		if "CW_OVERFLOW_EXCLUDED_JOBS = " in text:
			copies = re.findall(r"CW_OVERFLOW_EXCLUDED_JOBS = frozenset\(\{([^}]*)\}\)", text)
			assert len(copies) == 1, path.name
			assert set(re.findall(r'\("([^"]+)", "([^"]+)"\)', copies[0])) == OVERFLOW_EXCLUDED_JOBS, path.name


def test_pr_code_exceptions_hold_no_secret() -> None:
	# pr-body-lint and readiness run a same-repository PR's checkout on the droplet (accepted exception).
	# "secrets" also covers secrets[...], toJSON(secrets) and secrets: inherit; the only write scope is statuses.
	for name in ("pr-checks.yml", "integration-pr-readiness.yml"):
		text = (WORKFLOWS_DIR / name).read_text(encoding="utf-8")
		assert "secrets" not in text, name
		doc = yaml.safe_load(text) or {}
		# A deleted block would fall back to the repository's default token scopes; a scalar such as write-all is not a mapping.
		permissions = doc.get("permissions")
		assert isinstance(permissions, dict), (name, "workflow-level permissions must be an explicit mapping", permissions)
		assert {s for s, level in permissions.items() if level in ("write", "write-all")} <= {"statuses"}, name
		for job_id, job in (doc.get("jobs") or {}).items():
			assert "write" not in str(job.get("permissions") or ""), (name, job_id)
