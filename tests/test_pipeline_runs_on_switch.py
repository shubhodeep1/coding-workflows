#!/usr/bin/env python3
"""Consumer pipeline jobs pick their runner from the caller's PIPELINE_RUNS_ON.

docs/plans/digitalocean-runners-for-consumer-pipelines-plan.md, Phase 1 (goals
G1, G2 and G8). Every job of the reusable workflows that consumers call runs on
`do-runner` (single-use DigitalOcean droplets) only when the calling
repository's variable PIPELINE_RUNS_ON is exactly `do-runner`; any other value,
or none, keeps the job's previous GitHub-hosted runner. The heal and triage
workflows, `ci.yml` (called only by this repository) and every workflow that is
not reusable never read the variable, so the repair path never depends on the
droplet fleet through it. coding-workflows' own jobs may still land on a
droplet through the separate CW_DO_OVERFLOW branch (CW_OVERFLOW_BRANCH below,
pinned in tests/test_cw_do_overflow_contract.py) while GitHub-hosted runners
are backed up; that branch is false in every other repository, and the heal,
triage and alert workflows, the heal-report jobs of clarify, plan, implement
and validate, the runner checks, rollback-stable and ci.yml never read it;
review_autofix.yml reads it only in its `gate` and `deterministic-skip-merge` jobs,
through the review-path branch CW_REVIEW_PATH_OVERFLOW_BRANCH (#12158, #12206),
which adds a closed-PR guard. The one exception is the consumer
wrapper template jobs in ROUTED_TEMPLATE_JOBS (the hourly `ai-review.yml`
sweeps), whose `runs-on` reads the variable with their previous pin as fallback.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = ROOT / ".github" / "workflows"
TEMPLATES_DIR = ROOT / "workflow-templates"
VARIABLE = "PIPELINE_RUNS_ON"
# Reusable workflows that keep GitHub-hosted runners whatever the caller sets.
# workflow_failure_heal_non_retryable_backfill.yml (#10476) hosts the consumer
# ai-review.yml backfill job, which was pinned to ubuntu-26.04 (#9442) before
# and still is: the called workflow's runs-on carries the pin now.
# lint_plan_activation_gates.yml (#12840) is a seconds-long consumer plan lint
# pinned to ubuntu-26.04; droplet routing gains it nothing.
UNROUTED_REUSABLE = {"ci.yml", "workflow_failure_heal.yml", "check_failure_triage.yml", "workflow_failure_heal_non_retryable_backfill.yml", "lint_plan_activation_gates.yml"}
# Consumer wrapper template jobs routed by the caller's variable, with their
# previous pin as the fallback: the hourly review sweeps, which queued behind
# GitHub-hosted capacity while the warm droplet pool starts a job at once.
# Issue #11899: the security-hold sweep is a step of provider-outage-resume now.
ROUTED_TEMPLATE_JOBS = {("ai-review.yml", "provider-outage-resume"): "ubuntu-26.04"}
# The caller's second variable and size label for those jobs, as in SIZED_JOBS:
# each sweep runs for seconds, so it shares the poller's 4 GB opt-in.
SIZED_TEMPLATE_JOBS = {job: ("PIPELINE_RUNS_ON_POLL", "do-runner-4gb") for job in ROUTED_TEMPLATE_JOBS}
# A job's previous runner, kept as the fallback; every other routed job used ubuntu-latest.
FALLBACK_RUNNER = {("security-audit.yml", "security-audit"): "ubuntu-24.04"}
# Jobs that a second caller variable can move to a size label of the runner
# scaler (RUNNER_SCALER_SIZE_LABELS): (variable, label). Any other value of
# the variable, or none, keeps `do-runner`.
# Issue #12158: review_autofix.yml's gate overflows with CW_OVERFLOW_BRANCH plus a
# closed-PR guard (issue #12206: so does deterministic-skip-merge); a copy of REVIEW_PATH_OVERFLOW_BRANCH in
# tests/test_cw_do_overflow_contract.py, which holds the two equal.
CW_REVIEW_PATH_OVERFLOW_BRANCH = "(vars.CW_DO_OVERFLOW == 'true' && github.repository == 'shubhodeep1/coding-workflows' && github.run_attempt == '1' && github.event.action != 'closed' && (!github.event.pull_request || github.event.pull_request.head.repo.full_name == github.repository) && format('do-runner-ci-{0}', github.run_id))"
# coding-workflows' own review agent can run on a runner-scaler CI droplet
# (REVIEW_AGENT_SELF_HOSTED_ENABLED), and its review gate and skip-merge job overflow to one;
# consumers never match github.repository.
CW_SELF_HOSTED_JOBS = {
	("review_autofix.yml", "gate"): CW_REVIEW_PATH_OVERFLOW_BRANCH,
	("review_autofix.yml", "deterministic-skip-merge"): CW_REVIEW_PATH_OVERFLOW_BRANCH,
	("review_autofix.yml", "codex-agent"): "(vars.REVIEW_AGENT_SELF_HOSTED_ENABLED == 'true' && github.repository == 'shubhodeep1/coding-workflows' && github.run_attempt == '1' && contains(github.workflow_ref, '/.github/workflows/internal-review.yml@') && (github.event_name == 'workflow_dispatch' || (github.event_name == 'pull_request' && github.event.action != 'closed' && github.event.pull_request.head.repo.full_name == github.repository)) && format('do-runner-ci-{0}', github.run_id))",
}
SIZED_JOBS = {
	("orchestrate_poll.yml", "poll"): ("PIPELINE_RUNS_ON_POLL", "do-runner-4gb"),
	("review_autofix.yml", "codex-agent"): ("PIPELINE_RUNS_ON_REVIEW_AGENT", "do-runner-16gb"),
}


# coding-workflows' own runs ask for a per-run do-runner-ci label while the
# runner scaler's CW_DO_OVERFLOW variable says GitHub-hosted runners are backed
# up (attempt 1, never a fork's PR); in any other repository the branch is
# false. Inserted before every routed or pinned job's fallback, except in the
# repair path, the runner checks and the workflows final CI, CI quick and the
# review agent route on their own.
CW_OVERFLOW_BRANCH = "(vars.CW_DO_OVERFLOW == 'true' && github.repository == 'shubhodeep1/coding-workflows' && github.run_attempt == '1' && (!github.event.pull_request || github.event.pull_request.head.repo.full_name == github.repository) && format('do-runner-ci-{0}', github.run_id))"
CW_OVERFLOW_EXCLUDED_FILES = frozenset({"review_autofix.yml"})
# Repair-path jobs inside routed workflows that keep their previous runner; a
# copy of OVERFLOW_EXCLUDED_JOBS in tests/test_cw_do_overflow_contract.py,
# which holds the two equal.
CW_OVERFLOW_EXCLUDED_JOBS = frozenset({("clarify.yml", "heal-report"), ("plan.yml", "heal-report"), ("implement.yml", "heal-report"), ("validate.yml", "heal-report"), ("nightly-validation-selftest.yml", "harness-sandbox-check")})


def _expression(fallback: str, sized: tuple[str, str] | None = None, overflow: bool = False, self_hosted: str | None = None) -> str:
	branch = f" || {CW_OVERFLOW_BRANCH}" if overflow else ""
	if self_hosted:
		branch += f" || {self_hosted}"
	if sized is None:
		return f"${{{{ vars.{VARIABLE} == 'do-runner' && 'do-runner'{branch} || '{fallback}' }}}}"
	variable, label = sized
	return f"${{{{ vars.{VARIABLE} == 'do-runner' && (vars.{variable} == '{label}' && '{label}' || 'do-runner'){branch} || '{fallback}' }}}}"


def _load(path: Path) -> dict:
	return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _triggers(doc: dict) -> dict:
	# PyYAML reads an unquoted `on:` key as True.
	on = doc.get("on", doc.get(True))
	if isinstance(on, dict):
		return on
	if isinstance(on, list):
		return {name: None for name in on}
	if isinstance(on, str):
		return {on: None}
	return {}


def _reusable_workflows() -> list[Path]:
	return sorted(path for path in WORKFLOWS_DIR.glob("*.yml") if "workflow_call" in _triggers(_load(path)))


ROUTED = [path for path in _reusable_workflows() if path.name not in UNROUTED_REUSABLE]


def test_the_routed_set_is_the_planned_one() -> None:
	names = {path.name for path in ROUTED}
	# 18: issue_dedup_gate.yml (docs/plans/issue-dedup-gate-plan.md) joined the routed set.
	# 19: tg_group_pool.yml (#10889) joined the routed set.
	assert len(names) == 19, sorted(names)
	assert not names & UNROUTED_REUSABLE
	# Every unrouted reusable workflow still exists, so the exclusion list cannot go stale.
	assert UNROUTED_REUSABLE <= {path.name for path in _reusable_workflows()}


@pytest.mark.parametrize("path", ROUTED, ids=lambda path: path.name)
def test_every_routed_job_reads_the_caller_variable(path: Path) -> None:
	jobs = _load(path).get("jobs") or {}
	assert jobs, path.name
	for job_id, job in jobs.items():
		if "uses" in job:
			# A job that calls another reusable workflow has no runner of its own.
			continue
		fallback = FALLBACK_RUNNER.get((path.name, job_id), "ubuntu-latest")
		expected = _expression(fallback, SIZED_JOBS.get((path.name, job_id)), path.name not in CW_OVERFLOW_EXCLUDED_FILES and (path.name, job_id) not in CW_OVERFLOW_EXCLUDED_JOBS, CW_SELF_HOSTED_JOBS.get((path.name, job_id)))
		assert job.get("runs-on") == expected, (path.name, job_id, job.get("runs-on"))


def test_the_fallback_map_names_real_jobs() -> None:
	for (name, job_id), _ in [*FALLBACK_RUNNER.items(), *SIZED_JOBS.items()]:
		assert job_id in (_load(WORKFLOWS_DIR / name).get("jobs") or {}), (name, job_id)


@pytest.mark.parametrize(
	"path",
	[path for path in sorted(WORKFLOWS_DIR.glob("*.yml")) if path not in ROUTED]
	+ [path for path in sorted(TEMPLATES_DIR.glob("*.yml")) if path.name not in {name for name, _ in ROUTED_TEMPLATE_JOBS}],
	ids=lambda path: f"{path.parent.name}/{path.name}",
)
def test_unrouted_workflows_never_read_the_variable(path: Path) -> None:
	assert VARIABLE not in path.read_text(encoding="utf-8"), path


def test_routed_template_jobs_read_the_caller_variable_and_no_other_template_job_does() -> None:
	for name in sorted({name for name, _ in ROUTED_TEMPLATE_JOBS}):
		jobs = _load(TEMPLATES_DIR / name).get("jobs") or {}
		routed = [job_id for template, job_id in ROUTED_TEMPLATE_JOBS if template == name]
		# Every registered job exists, and the file reads the variable only in their runs-on.
		assert all(job_id in jobs for job_id in routed), (name, routed, sorted(jobs))
		text = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
		assert text.count(f"vars.{VARIABLE} ") == len(routed), (name, text.count(f"vars.{VARIABLE} "))
		sized = [SIZED_TEMPLATE_JOBS[(name, job_id)] for job_id in routed if (name, job_id) in SIZED_TEMPLATE_JOBS]
		assert text.count(f"vars.{VARIABLE}_") == len(sized), (name, text.count(f"vars.{VARIABLE}_"))
		# Every read is one of the two forms above, so a read followed by `}`, `)` or `,` fails.
		assert text.count(f"vars.{VARIABLE}") == len(routed) + len(sized), (name, text.count(f"vars.{VARIABLE}"))
		for job_id, job in jobs.items():
			runs_on = job.get("runs-on")
			if (name, job_id) in ROUTED_TEMPLATE_JOBS:
				assert runs_on == _expression(ROUTED_TEMPLATE_JOBS[(name, job_id)], SIZED_TEMPLATE_JOBS.get((name, job_id))), (name, job_id, runs_on)
			else:
				assert VARIABLE not in str(runs_on), (name, job_id, runs_on)
