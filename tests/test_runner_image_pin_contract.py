#!/usr/bin/env python3
"""Runner image pin and nightly runner-image canary contract.

GitHub moved ``ubuntu-latest`` to the ``ubuntu-26.04`` image (Python 3.14) on
2026-11-10, and ``scripts/render_prompt.py`` then crashed on every clarify,
plan, review and judge run (#9200). A floating runner label lets the next image
change break the pipeline without warning, so every hosted job is pinned to
``ubuntu-26.04`` (stuck-backlog plan Phase 1). ``ci.yml`` is callable with a
``runner_image`` input, and the ``runner-image-canary`` job in
``nightly-validation-selftest.yml`` runs all of it on the floating
``ubuntu-latest`` label each night (Q12: A). A failing canary fails the Nightly
run, which the workflow failure heal intake already turns into a heal issue.

The three ``ubuntu-24.04`` jobs predate the pin and stay as they are.

The jobs main routes through #9722's ``PIPELINE_RUNS_ON`` switch (fallback
``ubuntu-latest``, or ``ubuntu-24.04`` for ``security-audit``) keep main's
``runs-on`` line byte for byte, so the pin is dropped on those lines only
(unblock descope of #9421). ``ROUTED_RUNS_ON_RE`` matches only that exact
expression; any other floating ``runs-on`` is still flagged.

To move the pin once the canary is green on a new image, update every
``runs-on``, the ``ci.yml`` fallback, ``PINNED_RUNNER_LABEL`` below and
``.github/actionlint.yaml`` together.
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent
# CI runs this file as a plain script, so `from scripts import ...` needs the repo root.
sys.path.insert(0, str(REPO_ROOT))
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
TEMPLATES_DIR = REPO_ROOT / "workflow-templates"
CI_WORKFLOW = WORKFLOWS_DIR / "ci.yml"
NIGHTLY_WORKFLOW = WORKFLOWS_DIR / "nightly-validation-selftest.yml"
INTAKE_WORKFLOW = WORKFLOWS_DIR / "workflow-failure-heal-intake.yml"
HEAL_SCRIPT = REPO_ROOT / "scripts" / "workflow_failure_heal.py"
ACTIONLINT_CONFIG = REPO_ROOT / ".github" / "actionlint.yaml"

PINNED_RUNNER_LABEL = "ubuntu-26.04"
FLOATING_RUNNER_LABEL = "ubuntu-latest"
CI_RUNS_ON_EXPRESSION = "${{ inputs.runner_image || '" + PINNED_RUNNER_LABEL + "' }}"
# Issue #11421 (owner decision Q152 A, Q154 B): the read-only test jobs of a
# same-repository final CI ask for the per-run runner-scaler label while
# CI_SELF_HOSTED_ENABLED is true, and so does a push to an integration branch
# (orchestrator/project-<n>) while CW_DO_OVERFLOW is true too. Every re-run
# (attempt > 1), other push, schedule and canary run stays on the pin. One expression on every routed job, except
# that any job listed in CI_4GB_JOBS below adds the run's -4gb suffix.
CI_ROUTED_JOBS = (
	"static-checks",
	"tests-hooks-and-orchestrator",
	"tests-heal-plan-and-validation",
	"tests-promote-stall-and-review",
	"tests-release-and-log-analysis",
	"orchestrate-poll",
	"tests-system-python",
	"tests-sandbox-python",
	"tests-sync-quick",
	"tests-main-delta",
	"tests-main-delta-shards",
)
CI_HOSTED_ONLY_JOBS = ("lint", "budget-watch", "final-ci-failed")
CI_ROUTED_RUNS_ON_EXPRESSION = (
	"${{ inputs.runner_image || (vars.CI_SELF_HOSTED_ENABLED == 'true' && github.repository == 'shubhodeep1/coding-workflows'"
	" && github.run_attempt == '1' && ((github.event_name == 'workflow_dispatch' && inputs.pr_number && inputs.self_hosted == 'true')"
	" || (vars.CI_QUICK_SELF_HOSTED_ENABLED == 'true' && github.event_name == 'pull_request' && inputs.mode == 'quick'"
	" && github.event.pull_request.head.repo.full_name == github.repository)"
	" || (vars.CW_DO_OVERFLOW == 'true' && github.event_name == 'push' && startsWith(github.ref, 'refs/heads/orchestrator/project-')))"
	" && format('do-runner-ci-{0}', github.run_id)) || '" + PINNED_RUNNER_LABEL + "' }}"
)
# Routed jobs listed here ask for the run's -4gb label, which the runner scaler
# serves on its CI small size (#11621 listed four jobs whose memory peaks of
# 1.0-2.0 GB fit). Empty since 2026-12-21: on a 2-vCPU 4 GB droplet tests-hooks-and-orchestrator
# ran past its 20-minute limit and the system-python shards past 22 minutes
# (15 and 17-25 minutes on the 4-vCPU CI size), so every routed job keeps the
# full CI size. The scaler still serves the -4gb label for a job listed here.
CI_4GB_JOBS: tuple[str, ...] = ()
# A job id the runner scaler lists in CW_CI_8GB_JOBS (after an OOM kill on a
# 4 GB droplet) asks for the full-size label instead.


def ci_routed_4gb_runs_on_expression(job_id: str) -> str:
	return CI_ROUTED_RUNS_ON_EXPRESSION.replace(
		"format('do-runner-ci-{0}', github.run_id)",
		"format('do-runner-ci-{0}{1}', github.run_id, !contains(format(',{0},', vars.CW_CI_8GB_JOBS), ',"
		+ job_id + ",') && '-4gb' || '')",
	)



CANARY_JOB_ID = "runner-image-canary"
CANARY_USES = "./.github/workflows/ci.yml"
CANARY_SMOKE_STEP_NAME = "Runner-image canary system python smoke"
CI_STATUS_JOB_ID = "lint"
CI_STATUS_STEP_NAMES = ("Checkout the final CI status script", "Report the final CI result as a commit status")
EXPLICIT_24_04_PIN_FILES = ("drift-audit.yml", "security-audit.yml", "review_autofix_sweep.yml")
RUNS_ON_FLOATING_LINE_RE = re.compile(r"^\s*runs-on:.*" + re.escape(FLOATING_RUNNER_LABEL))
PERMISSION_LEVELS = {"none": 0, "read": 1, "write": 2}
SECRET_EXPRESSION_RE = re.compile(r"\$\{\{[^}]*\bsecrets\.")
TAB_INDENT_RE = re.compile(r"^ *\t")
PIPELINE_RUNS_ON_VARIABLE = "PIPELINE_RUNS_ON"
ROUTED_RUNS_ON_FALLBACKS = ("ubuntu-latest", "ubuntu-24.04")
# (workflow file, job id) -> (caller variable, runner scaler size label): the
# job runs on that label when the variable names it, else on `do-runner`.
SIZED_RUNS_ON = {
	("orchestrate_poll.yml", "poll"): ("PIPELINE_RUNS_ON_POLL", "do-runner-4gb"),
	("review_autofix.yml", "codex-agent"): ("PIPELINE_RUNS_ON_REVIEW_AGENT", "do-runner-16gb"),
}
# Issue #12158: review_autofix.yml's gate overflows with CW_OVERFLOW_BRANCH plus a
# closed-PR guard (issue #12206: so does deterministic-skip-merge); a copy of REVIEW_PATH_OVERFLOW_BRANCH in
# tests/test_cw_do_overflow_contract.py, which holds the two equal.
CW_REVIEW_PATH_OVERFLOW_BRANCH = "(vars.CW_DO_OVERFLOW == 'true' && github.repository == 'shubhodeep1/coding-workflows' && github.run_attempt == '1' && github.event.action != 'closed' && (!github.event.pull_request || github.event.pull_request.head.repo.full_name == github.repository) && format('do-runner-ci-{0}', github.run_id))"
# coding-workflows' own review agent may also take a runner-scaler CI droplet,
# and its review gate and deterministic-skip-merge job overflow to one.
CW_SELF_HOSTED_RUNS_ON = {
	("review_autofix.yml", "gate"): CW_REVIEW_PATH_OVERFLOW_BRANCH,
	("review_autofix.yml", "deterministic-skip-merge"): CW_REVIEW_PATH_OVERFLOW_BRANCH,
	("review_autofix.yml", "codex-agent"): "(vars.REVIEW_AGENT_SELF_HOSTED_ENABLED == 'true' && github.repository == 'shubhodeep1/coding-workflows' && github.run_attempt == '1' && contains(github.workflow_ref, '/.github/workflows/internal-review.yml@') && (github.event_name == 'workflow_dispatch' || (github.event_name == 'pull_request' && github.event.action != 'closed' && github.event.pull_request.head.repo.full_name == github.repository)) && format('do-runner-ci-{0}', github.run_id))",
}
# coding-workflows' own runs ask for a per-run do-runner-ci label while the
# runner scaler's CW_DO_OVERFLOW variable says GitHub-hosted runners are backed
# up (attempt 1, never a fork's PR); in any other repository the branch is
# false. Inserted before every routed or pinned job's fallback, except in the
# repair path, the runner checks and the workflows final CI, CI quick and the
# review agent route on their own.
# Trust boundary: unlike ci.yml's routed jobs (untrusted PR test code, hence
# test_ci_droplet_routed_jobs_hold_no_secret_or_write_scope), these jobs run
# this repository's own attempt-1, non-fork code on a single-use droplet bound
# to their run id, so they keep their secrets and write scopes there, as the
# consumer PIPELINE_RUNS_ON=do-runner jobs already do. Accepted exception:
# pr-checks.yml `pr-body-lint` and integration-pr-readiness.yml `readiness` run a
# same-repository PR's own checkout with `statuses: write` and no secret; a
# `pull_request` run already uses the PR's workflow copy, so the droplet adds
# no capability. The CW_DO_OVERFLOW entry under 'Workflow architecture' in the
# agents doc records the decision.
CW_OVERFLOW_BRANCH = "(vars.CW_DO_OVERFLOW == 'true' && github.repository == 'shubhodeep1/coding-workflows' && github.run_attempt == '1' && (!github.event.pull_request || github.event.pull_request.head.repo.full_name == github.repository) && format('do-runner-ci-{0}', github.run_id))"
CW_OVERFLOW_EXCLUDED_FILES = frozenset({"review_autofix.yml"})
# Repair-path and runner-check jobs inside routed workflows that keep their
# previous runner; a copy of OVERFLOW_EXCLUDED_JOBS in
# tests/test_cw_do_overflow_contract.py, which holds the two equal.
CW_OVERFLOW_EXCLUDED_JOBS = frozenset({("clarify.yml", "heal-report"), ("plan.yml", "heal-report"), ("implement.yml", "heal-report"), ("validate.yml", "heal-report"), ("nightly-validation-selftest.yml", "harness-sandbox-check")})


def _overflow_runs_on(fallback: str) -> str:
	return "${{ " + CW_OVERFLOW_BRANCH + " || '" + fallback + "' }}"


ROUTED_RUNS_ON_RE = re.compile(
	r"^(?:\s*runs-on: )?\$\{\{ vars\." + PIPELINE_RUNS_ON_VARIABLE
	+ r" == 'do-runner' && (?:'do-runner'|"
	+ "|".join(re.escape(f"(vars.{variable} == '{label}' && '{label}' || 'do-runner')") for variable, label in SIZED_RUNS_ON.values())
	+ r")(?: \|\| (?:" + "|".join(re.escape(segment) for segment in (CW_OVERFLOW_BRANCH, *CW_SELF_HOSTED_RUNS_ON.values())) + r"))? \|\| '(?:"
	+ "|".join(re.escape(label) for label in ROUTED_RUNS_ON_FALLBACKS)
	+ r")' \}\}$"
)
# (workflow file, job id, fallback label) for every job main routes through PIPELINE_RUNS_ON.
ROUTED_RUNS_ON_JOBS = (
	("cancel_on_pr_close.yml", "cancel-active-runs", "ubuntu-latest"),
	("clarify.yml", "clarify", "ubuntu-latest"),
	("clarify.yml", "heal-report", "ubuntu-latest"),
	("cs_investigate.yml", "investigate", "ubuntu-latest"),
	("tg_group_pool.yml", "analyze", "ubuntu-latest"),
	("implement.yml", "implement", "ubuntu-latest"),
	("issue_dedup_gate.yml", "gate", "ubuntu-latest"),
	("implement.yml", "heal-report", "ubuntu-latest"),
	("issue_pr_status.yml", "sync-issue-status", "ubuntu-latest"),
	("issue_pr_status.yml", "activation-verify", "ubuntu-latest"),
	("memory_maintenance.yml", "memory_maintenance", "ubuntu-latest"),
	("orchestrate.yml", "orchestrate", "ubuntu-latest"),
	("orchestrate_clarify_respond.yml", "respond", "ubuntu-latest"),
	("orchestrate_poll.yml", "poll", "ubuntu-latest"),
	("orchestrate_poll.yml", "claude_pool_daily_usage", "ubuntu-latest"),
	("orchestrate_poll.yml", "plan_autopilot", "ubuntu-latest"),
	("plan.yml", "plan", "ubuntu-latest"),
	("plan.yml", "heal-report", "ubuntu-latest"),
	("review_autofix.yml", "gate", "ubuntu-latest"),
	("review_autofix.yml", "post-merge-validate-dispatch", "ubuntu-latest"),
	("review_autofix.yml", "post-merge-force-poll", "ubuntu-latest"),
	("review_autofix.yml", "deterministic-skip-merge", "ubuntu-latest"),
	("review_autofix.yml", "claude-fixer-auto-merge", "ubuntu-latest"),
	("review_autofix.yml", "fingerprint-cap-block", "ubuntu-latest"),
	("review_autofix.yml", "codex-agent", "ubuntu-latest"),
	("security-audit.yml", "security-audit", "ubuntu-24.04"),
	("sync_ai_labels.yml", "sync-labels", "ubuntu-latest"),
	("unblock_judge.yml", "unblock-judge", "ubuntu-latest"),
	("update_workflows.yml", "update-wrappers", "ubuntu-latest"),
	("update_workflows.yml", "verify", "ubuntu-latest"),
	("validate.yml", "validate", "ubuntu-latest"),
	("validate.yml", "heal-report", "ubuntu-latest"),
	("workflow_integrity.yml", "integrity", "ubuntu-latest"),
)


def _is_routed_runs_on(text: str) -> bool:
	"""True only for main's exact PIPELINE_RUNS_ON expression, as a runs-on line or job value."""
	return bool(ROUTED_RUNS_ON_RE.match(text))


def _routed_runs_on_expression(fallback: str, sized: tuple[str, str] | None = None, overflow: bool = True, self_hosted: str | None = None) -> str:
	target = "'do-runner'" if sized is None else f"(vars.{sized[0]} == '{sized[1]}' && '{sized[1]}' || 'do-runner')"
	branch = " || " + CW_OVERFLOW_BRANCH if overflow else ""
	if self_hosted:
		branch += " || " + self_hosted
	return "${{ vars." + PIPELINE_RUNS_ON_VARIABLE + " == 'do-runner' && " + target + branch + " || '" + fallback + "' }}"


def _workflow_files() -> list[Path]:
	files: list[Path] = []
	for directory in (WORKFLOWS_DIR, TEMPLATES_DIR):
		files.extend(directory.glob("*.yml"))
		files.extend(directory.glob("*.yaml"))
	return sorted(files)


def _rel(path: Path) -> str:
	return path.relative_to(REPO_ROOT).as_posix()


def _load(path: Path) -> dict:
	doc = yaml.safe_load(path.read_text(encoding="utf-8"))
	assert isinstance(doc, dict), f"{_rel(path)} is not a YAML mapping"
	return doc


def _on(doc: dict) -> dict:
	"""PyYAML reads an unquoted `on:` key as True and a quoted `"on":` as a string."""
	value = doc[True] if True in doc else doc.get("on")
	return value if isinstance(value, dict) else {}


def _jobs(doc: dict) -> dict:
	jobs = doc.get("jobs")
	return jobs if isinstance(jobs, dict) else {}


def _runs_on_labels(value: object) -> list[str]:
	if value is None:
		return []
	if isinstance(value, str):
		return [value]
	if isinstance(value, list):
		return [str(item) for item in value]
	if isinstance(value, dict):
		labels: list[str] = []
		for key in ("labels", "group"):
			labels.extend(_runs_on_labels(value.get(key)))
		return labels
	return [str(value)]


def _heal_constant(name: str) -> tuple[str, ...]:
	"""Read a literal tuple from scripts/workflow_failure_heal.py without importing it."""
	tree = ast.parse(HEAL_SCRIPT.read_text(encoding="utf-8"))
	for node in tree.body:
		if isinstance(node, ast.Assign):
			targets = [target.id for target in node.targets if isinstance(target, ast.Name)]
		elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
			targets = [node.target.id]
		else:
			continue
		if name in targets and node.value is not None:
			return tuple(ast.literal_eval(node.value))
	raise AssertionError(f"{name} not found in {_rel(HEAL_SCRIPT)}")


def test_no_floating_label_in_runs_on() -> None:
	offenders: list[str] = []
	for path in _workflow_files():
		for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
			if RUNS_ON_FLOATING_LINE_RE.match(line) and not _is_routed_runs_on(line):
				offenders.append(f"{_rel(path)}:{line_no}")
		for job_id, job in _jobs(_load(path)).items():
			if not isinstance(job, dict):
				continue
			labels = _runs_on_labels(job.get("runs-on"))
			if any(FLOATING_RUNNER_LABEL in label and not _is_routed_runs_on(label) for label in labels):
				offenders.append(f"{_rel(path)} job={job_id}")
	assert not offenders, (
		f"runs-on must not use the floating {FLOATING_RUNNER_LABEL} label (pin {PINNED_RUNNER_LABEL}; "
		f"the nightly {CANARY_JOB_ID} job watches the floating image): " + ", ".join(offenders)
	)


def test_only_the_canary_passes_the_floating_label() -> None:
	found: list[str] = []
	for path in _workflow_files():
		for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
			if _is_routed_runs_on(line):
				continue
			if FLOATING_RUNNER_LABEL in line and not line.strip().startswith("#"):
				found.append(f"{_rel(path)}:{line_no}:{line.strip()}")
	assert len(found) == 1, (
		f"The only non-comment {FLOATING_RUNNER_LABEL} in workflows and templates must be the "
		f"{CANARY_JOB_ID} job's runner_image input; found: {found}"
	)
	assert found[0].startswith(_rel(NIGHTLY_WORKFLOW) + ":"), found
	assert found[0].endswith(f"runner_image: {FLOATING_RUNNER_LABEL}"), found
	canary = _jobs(_load(NIGHTLY_WORKFLOW)).get(CANARY_JOB_ID)
	assert isinstance(canary, dict), f"{_rel(NIGHTLY_WORKFLOW)} lost the {CANARY_JOB_ID} job"
	assert canary.get("with", {}).get("runner_image") == FLOATING_RUNNER_LABEL


def test_ci_runs_on_defaults_to_the_pin() -> None:
	doc = _load(CI_WORKFLOW)
	on = _on(doc)
	# Since cut-ci-runner-time Phase 4 (#9563), PRs run ci_pr_quick.yml per push and get this full
	# suite through a final-CI workflow_dispatch, so ci.yml has no pull_request trigger.
	assert "push" in on and "workflow_dispatch" in on, "ci.yml must keep its push and workflow_dispatch triggers"
	workflow_call = on.get("workflow_call")
	assert isinstance(workflow_call, dict), "ci.yml must be callable (workflow_call) for the runner-image canary"
	runner_input = (workflow_call.get("inputs") or {}).get("runner_image")
	assert isinstance(runner_input, dict), "ci.yml workflow_call must declare the runner_image input"
	assert runner_input.get("type") == "string"
	assert runner_input.get("required") in (False, None)
	assert runner_input.get("default") == ""
	jobs = _jobs(doc)
	assert jobs, "ci.yml has no jobs"
	assert set(CI_ROUTED_JOBS) <= set(jobs) and set(CI_HOSTED_ONLY_JOBS) <= set(jobs)
	assert set(CI_4GB_JOBS) <= set(CI_ROUTED_JOBS)
	wrong = {
		job_id: job.get("runs-on") for job_id, job in jobs.items()
		if job.get("runs-on") != (ci_routed_4gb_runs_on_expression(job_id) if job_id in CI_4GB_JOBS else CI_ROUTED_RUNS_ON_EXPRESSION if job_id in CI_ROUTED_JOBS else CI_RUNS_ON_EXPRESSION)
	}
	assert not wrong, (
		f"ci.yml jobs {sorted(set(CI_ROUTED_JOBS) - set(CI_4GB_JOBS))} must use runs-on: {CI_ROUTED_RUNS_ON_EXPRESSION}, "
		f"jobs {CI_4GB_JOBS} must use ci_routed_4gb_runs_on_expression(<job id>) "
		f"(for example {ci_routed_4gb_runs_on_expression(CI_4GB_JOBS[0] if CI_4GB_JOBS else '<job id>')}), every other job "
		f"runs-on: {CI_RUNS_ON_EXPRESSION}; found {wrong}"
	)
	for job_id in CI_HOSTED_ONLY_JOBS:
		assert jobs[job_id].get("runs-on") == CI_RUNS_ON_EXPRESSION, f"{job_id} must stay GitHub-hosted"


def test_ci_droplet_routed_jobs_get_three_times_the_hosted_time_limit() -> None:
	"""Droplet CPUs are slower, so the hosted limits cancelled every heavy job there.

	The condition must match `runs-on`: a hosted run keeps its own limit. Both
	scripts that read ci.yml's limits must parse the expression.
	`tests-system-python` gets four times its hosted limit instead of three.
	"""
	from scripts import ci_budget_watch, ci_cancelled_rerun

	text = CI_WORKFLOW.read_text(encoding="utf-8")
	jobs = _load(CI_WORKFLOW)["jobs"]
	routed = CI_ROUTED_RUNS_ON_EXPRESSION.split("inputs.runner_image || (", 1)[1].split(" && format(", 1)[0]
	for job_id in CI_ROUTED_JOBS:
		hosted = ci_budget_watch.hosted_timeout_minutes(jobs[job_id]["timeout-minutes"])
		assert hosted in (15, 20, 30), job_id
		# One tests-system-python leg took 86 minutes on a droplet (run 50984268828).
		droplet = (4 if job_id == "tests-system-python" else 3) * hosted
		assert jobs[job_id]["timeout-minutes"] == f"${{{{ (!inputs.runner_image && {routed} && {droplet}) || {hosted} }}}}", job_id
		assert ci_cancelled_rerun.job_timeout_minutes(text, job_id) == droplet, job_id
	for job_id in CI_HOSTED_ONLY_JOBS:
		assert isinstance(jobs[job_id]["timeout-minutes"], int), job_id


def test_ci_droplet_routed_jobs_hold_no_secret_or_write_scope() -> None:
	"""Issue #11421: a routed job runs untrusted test code on a droplet, so it reads no secret and writes nothing."""
	doc = _load(CI_WORKFLOW)
	jobs = _jobs(doc)
	assert doc.get("permissions") is None or all(level != "write" for level in (doc.get("permissions") or {}).values())
	for job_id in CI_ROUTED_JOBS:
		job = jobs[job_id]
		assert not SECRET_EXPRESSION_RE.search(json.dumps(job)), f"routed ci.yml job {job_id} must not reference secrets."
		permissions = job.get("permissions")
		assert isinstance(permissions, dict) and permissions, (
			f"routed ci.yml job {job_id} needs an explicit read-only permissions block (the default token may write)"
		)
		assert all(level in ("read", "none") for level in permissions.values()), (
			f"routed ci.yml job {job_id} must hold no write scope, got {permissions}"
		)


def test_ci_self_hosted_input_defaults_off() -> None:
	dispatch = _on(_load(CI_WORKFLOW)).get("workflow_dispatch") or {}
	self_hosted = (dispatch.get("inputs") or {}).get("self_hosted")
	assert isinstance(self_hosted, dict), "ci.yml workflow_dispatch must declare the self_hosted input"
	assert self_hosted.get("type") == "string"
	assert self_hosted.get("required") in (False, None)
	assert self_hosted.get("default") == "false"


def test_canary_smoke_runs_system_python_before_setup_python() -> None:
	"""The canary must exercise the image's own python3 (the #9200 failure), not only setup-python's."""
	steps = _jobs(_load(CI_WORKFLOW))["static-checks"]["steps"]
	names = [step.get("name") for step in steps]
	assert CANARY_SMOKE_STEP_NAME in names, f"ci.yml static-checks lost the {CANARY_SMOKE_STEP_NAME!r} step"
	assert "Setup Python" in names, "ci.yml static-checks lost its Setup Python step"
	assert names.index(CANARY_SMOKE_STEP_NAME) < names.index("Setup Python"), (
		f"{CANARY_SMOKE_STEP_NAME!r} must run before Setup Python so it uses the runner image's system python3"
	)
	smoke = steps[names.index(CANARY_SMOKE_STEP_NAME)]
	assert smoke.get("if") == "inputs.runner_image != ''", "the smoke step must run only under the canary call"
	assert "python3 scripts/render_prompt.py --help" in str(smoke.get("run", ""))


def test_canary_job_calls_ci_on_the_floating_label() -> None:
	text = NIGHTLY_WORKFLOW.read_text(encoding="utf-8")
	tab_lines = [n for n, line in enumerate(text.splitlines(), start=1) if TAB_INDENT_RE.match(line)]
	assert not tab_lines, f"{_rel(NIGHTLY_WORKFLOW)} must use 2-space indentation (YAML forbids tabs): lines {tab_lines}"
	doc = _load(NIGHTLY_WORKFLOW)
	on = _on(doc)
	schedule = on.get("schedule")
	assert isinstance(schedule, list) and any(isinstance(item, dict) and item.get("cron") for item in schedule), (
		"the Nightly workflow must keep its schedule cron so the canary runs every night"
	)
	assert "workflow_dispatch" in on, "the Nightly workflow must keep workflow_dispatch for manual canary reruns"
	jobs = _jobs(doc)
	canary = jobs.get(CANARY_JOB_ID)
	assert isinstance(canary, dict), f"{_rel(NIGHTLY_WORKFLOW)} lost the {CANARY_JOB_ID} job"
	assert canary.get("uses") == CANARY_USES
	assert canary.get("with") == {"runner_image": FLOATING_RUNNER_LABEL}
	assert "secrets" not in canary, "the canary must forward no secrets to ci.yml"
	assert "needs" not in canary, "the canary must not depend on (or delay) the self-test jobs"
	canary_group = (canary.get("concurrency") or {}).get("group")
	assert canary_group, "the canary job needs its own concurrency group"
	for job_id, job in jobs.items():
		if job_id == CANARY_JOB_ID or not isinstance(job, dict):
			continue
		concurrency = job.get("concurrency")
		other_group = concurrency.get("group") if isinstance(concurrency, dict) else concurrency
		assert other_group != canary_group, f"the canary's concurrency group would cancel job {job_id}"


def test_canary_grants_exactly_what_ci_jobs_request() -> None:
	ci_doc = _load(CI_WORKFLOW)
	scopes = [ci_doc.get("permissions")] + [job.get("permissions") for job in _jobs(ci_doc).values()]
	union: dict[str, str] = {}
	for permissions in scopes:
		if permissions is None:
			continue
		assert isinstance(permissions, dict), f"ci.yml permissions must be a scope mapping, got {permissions!r}"
		for scope, level in permissions.items():
			assert level in PERMISSION_LEVELS, f"unexpected ci.yml permission level {scope}: {level!r}"
			if PERMISSION_LEVELS[level] > PERMISSION_LEVELS[union.get(scope, "none")]:
				union[scope] = level
	union = {scope: level for scope, level in union.items() if level != "none"}
	union.setdefault("contents", "read")
	canary = _jobs(_load(NIGHTLY_WORKFLOW))[CANARY_JOB_ID]
	assert canary.get("permissions") == union, (
		f"GitHub rejects the whole Nightly run at startup when a nested ci.yml job requests more than the "
		f"{CANARY_JOB_ID} job grants; its permissions must equal {union}, got {canary.get('permissions')}"
	)


def test_ci_side_effects_stay_push_only() -> None:
	doc = _load(CI_WORKFLOW)
	# The workflow-level group (cut-ci-runner-time Phases 2 and 4) cancels pull_request and
	# final-CI workflow_dispatch runs, and gives every other run its own run_id group, so the
	# canary's schedule call never cancels a push run. Issue #11239 adds one push arm: a newer
	# push to an orchestrator/project-* branch cancels the superseded push run in its own
	# ci-push-<ref> group (gated by INTEGRATION_PUSH_CI_CANCEL_SUPERSEDED). That arm needs
	# github.event_name == 'push', so schedule and workflow_call runs still never cancel, and
	# no other push arm (main, stable) may appear.
	concurrency = doc.get("concurrency")
	if concurrency is not None:
		assert isinstance(concurrency, dict), "ci.yml concurrency must be a mapping"
		assert "github.event_name" in str(concurrency.get("group", "")), (
			"ci.yml's concurrency group must key on github.event_name so the nightly runner-image "
			"canary call cannot cancel a push CI run"
		)
		assert "format('ci-{0}', github.run_id)" in str(concurrency.get("group", ""))
		cancel = str(concurrency.get("cancel-in-progress", ""))
		integration_push_arm = (
			" || github.event_name == 'push' && startsWith(github.ref, 'refs/heads/orchestrator/project-')"
			" && vars.INTEGRATION_PUSH_CI_CANCEL_SUPERSEDED != 'false'"
		)
		assert "github.event_name == 'workflow_dispatch'" in cancel
		assert "'push'" not in cancel.replace(integration_push_arm, ""), (
			"ci.yml's cancel-in-progress may cancel push runs only through the gated "
			"orchestrator/project-* arm (issue #11239)"
		)
	for job_id, job in _jobs(doc).items():
		assert "concurrency" not in job, (
			f"ci.yml job {job_id} gained a concurrency group; include github.event_name in it so the "
			"nightly runner-image canary call cannot cancel a push or pull_request CI run"
		)
		job_if = str(job.get("if", ""))
		if "github.event_name == 'workflow_dispatch'" in job_if and "!inputs.runner_image" in job_if:
			# Final-CI only (e.g. final-ci-failed): never runs under the canary call.
			continue
		permissions = job.get("permissions") if isinstance(job.get("permissions"), dict) else {}
		writes = any(level == "write" for level in permissions.values())
		reads_secret = bool(SECRET_EXPRESSION_RE.search(json.dumps(job)))
		if job_id == CI_STATUS_JOB_ID and not reads_secret:
			# `lint` runs on every event and holds statuses: write for the
			# `ci/final` status (#9939). It may keep that one write scope while
			# every step that carries a token is off under the canary call:
			# guarded on `!inputs.runner_image`, or on a docs-only final CI
			# (the canary passes neither docs_only nor pr_number).
			write_scopes = {scope for scope, level in permissions.items() if level == "write"}
			assert write_scopes == {"statuses"}, f"ci.yml job {job_id} may only write statuses, got {sorted(write_scopes)}"
			steps = [step for step in job.get("steps", []) if isinstance(step, dict)]
			for name in CI_STATUS_STEP_NAMES:
				guarded = [step for step in steps if step.get("name") == name]
				assert len(guarded) == 1 and "!inputs.runner_image" in str(guarded[0].get("if", "")), (
					f"ci.yml step {name!r} must carry `!inputs.runner_image` so the runner-image canary never posts a commit status"
				)
			for step in steps:
				if "GH_TOKEN" not in (step.get("env") or {}) and not str(step.get("uses", "")).startswith("actions/checkout@"):
					continue
				step_if = str(step.get("if", ""))
				assert "!inputs.runner_image" in step_if or "inputs.docs_only == 'true'" in step_if, (
					f"ci.yml job {job_id} step {step.get('name')!r} carries a token and must be off under the runner-image canary"
				)
			continue
		if writes or reads_secret:
			assert "github.event_name == 'push'" in str(job.get("if", "")), (
				f"ci.yml job {job_id} writes or reads a secret, so it must stay push-only "
				"(the runner-image canary calls ci.yml under schedule / workflow_dispatch)"
			)


def test_final_ci_arms_need_a_pr_number() -> None:
	"""A hand-run Nightly gives the canary call workflow_dispatch but no pr_number (no refs/pull//merge)."""
	doc = _load(CI_WORKFLOW)
	exprs = [str((doc.get("concurrency") or {}).get("group", ""))]
	for job in _jobs(doc).values():
		exprs += [str(s.get("with", {}).get("ref", "")) for s in job.get("steps", []) if isinstance(s, dict)]
	unguarded = [e for e in exprs if "github.event_name == 'workflow_dispatch' && format(" in e]
	assert not unguarded, f"guard the final-CI arm with `inputs.pr_number &&`: {unguarded}"

def test_canary_failure_reaches_heal_intake() -> None:
	nightly_name = _load(NIGHTLY_WORKFLOW).get("name")
	assert nightly_name in _heal_constant("SCHEDULED_CHECK_WORKFLOW_NAMES")
	assert NIGHTLY_WORKFLOW.name in _heal_constant("SCHEDULED_CHECK_WORKFLOW_FILES")
	workflow_run = _on(_load(INTAKE_WORKFLOW)).get("workflow_run") or {}
	assert nightly_name in (workflow_run.get("workflows") or []), (
		"the heal intake must keep watching the Nightly workflow, which carries the runner-image canary"
	)


def test_explicit_24_04_pins_untouched() -> None:
	# Only files ROUTED_RUNS_ON_JOBS registers with an ubuntu-24.04 fallback may
	# carry the routed expression; the others must keep the literal pin.
	routed_24_04_files = {name for name, _job_id, fallback in ROUTED_RUNS_ON_JOBS if fallback == "ubuntu-24.04"}
	routed_24_04 = "runs-on: " + _routed_runs_on_expression("ubuntu-24.04")
	for name in EXPLICIT_24_04_PIN_FILES:
		path = WORKFLOWS_DIR / name
		assert path.is_file(), f"{_rel(path)} is missing"
		text = path.read_text(encoding="utf-8")
		if name in routed_24_04_files:
			assert routed_24_04 in text, f"{_rel(path)} lost its routed ubuntu-24.04 fallback"
		else:
			assert "runs-on: ubuntu-24.04" in text or "runs-on: " + _overflow_runs_on("ubuntu-24.04") in text, f"{_rel(path)} lost its ubuntu-24.04 pin"
			assert PIPELINE_RUNS_ON_VARIABLE not in text, f"{_rel(path)} is not registered as routed"


def test_routed_jobs_keep_the_pipeline_runs_on_line() -> None:
	"""The descoped jobs carry main's #9722 PIPELINE_RUNS_ON line, not the ubuntu-26.04 pin."""
	wrong: list[str] = []
	for name, job_id, fallback in ROUTED_RUNS_ON_JOBS:
		path = WORKFLOWS_DIR / name
		assert path.is_file(), f"{_rel(path)} is missing"
		job = _jobs(_load(path)).get(job_id)
		assert isinstance(job, dict), f"{_rel(path)} lost job {job_id}"
		expected = _routed_runs_on_expression(fallback, SIZED_RUNS_ON.get((name, job_id)), name not in CW_OVERFLOW_EXCLUDED_FILES and (name, job_id) not in CW_OVERFLOW_EXCLUDED_JOBS, CW_SELF_HOSTED_RUNS_ON.get((name, job_id)))
		if job.get("runs-on") != expected or not _is_routed_runs_on(expected):
			wrong.append(f"{_rel(path)} job={job_id} runs-on={job.get('runs-on')!r}")
	assert not wrong, f"routed jobs must keep main's PIPELINE_RUNS_ON runs-on line: {wrong}"
	# Reverse check: the floating-label exemption applies only to registered jobs.
	registered = {(name, job_id) for name, job_id, _fallback in ROUTED_RUNS_ON_JOBS}
	unregistered = [
		f"{_rel(path)} job={job_id}" for path in _workflow_files() if path.parent == WORKFLOWS_DIR
		for job_id, job in _jobs(_load(path)).items()
		if isinstance(job, dict) and (path.name, job_id) not in registered
		and any(_is_routed_runs_on(label) for label in _runs_on_labels(job.get("runs-on")))
	]
	assert not unregistered, f"register these routed jobs in ROUTED_RUNS_ON_JOBS: {unregistered}"
	# Template jobs keep their ubuntu-26.04 pin, except the one hourly ai-review.yml
	# sweep job (it also runs the security-hold sweep, issue #11899), whose pin is
	# the fallback of the PIPELINE_RUNS_ON switch and which shares the poller's
	# PIPELINE_RUNS_ON_POLL 4 GB opt-in.
	allowed = {("ai-review.yml", "provider-outage-resume")}
	pinned_expression = _routed_runs_on_expression(PINNED_RUNNER_LABEL, SIZED_RUNS_ON[("orchestrate_poll.yml", "poll")], overflow=False)
	templated = [
		f"{_rel(path)} job={job_id} runs-on={job.get('runs-on')!r}" for path in sorted(TEMPLATES_DIR.glob("*.y*ml"))
		for job_id, job in _jobs(_load(path)).items()
		if isinstance(job, dict) and PIPELINE_RUNS_ON_VARIABLE in str(job.get("runs-on"))
		and ((path.name, job_id) not in allowed or job.get("runs-on") != pinned_expression)
	]
	assert not templated, f"workflow-templates/ must keep their runner pins, not {PIPELINE_RUNS_ON_VARIABLE}: {templated}"


def test_actionlint_config_declares_the_pin() -> None:
	assert ACTIONLINT_CONFIG.is_file(), f"{_rel(ACTIONLINT_CONFIG)} is missing"
	config = yaml.safe_load(ACTIONLINT_CONFIG.read_text(encoding="utf-8"))
	assert config["self-hosted-runner"]["labels"] == [PINNED_RUNNER_LABEL]


def main() -> int:
	test_functions = [value for key, value in sorted(globals().items()) if key.startswith("test_")]
	for func in test_functions:
		func()
	print(f"OK: {len(test_functions)} runner image pin checks passed (pin {PINNED_RUNNER_LABEL})")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
