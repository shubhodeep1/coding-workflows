"""Workflow contract for the plan autopilot job (issue #10091).

Text-based on purpose: the slices below pin the exact gate, job shape and
secret boundaries in .github/workflows/orchestrate_poll.yml.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
POLL = REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml"
CLARIFY_FILES = (
	REPO_ROOT / ".github" / "workflows" / "clarify.yml",
	REPO_ROOT / ".github" / "workflows" / "internal-clarify.yml",
	REPO_ROOT / "workflow-templates" / "ai-clarify.yml",
)
LABELS = ("ai:plan-autopilot", "ai:plan-decision")
# coding-workflows' own overflow branch (CW_DO_OVERFLOW); tests/test_cw_do_overflow_contract.py pins it byte-for-byte on every job.
CW_OVERFLOW_BRANCH = "(vars.CW_DO_OVERFLOW == 'true' && github.repository == 'shubhodeep1/coding-workflows' && github.run_attempt == '1' && (!github.event.pull_request || github.event.pull_request.head.repo.full_name == github.repository) && format('do-runner-ci-{0}', github.run_id))"


def _text() -> str:
	return POLL.read_text(encoding="utf-8")


def _job(name: str) -> str:
	text = _text()
	start = text.index(f"\n  {name}:\n")
	match = re.search(r"\n  [A-Za-z0-9_-]+:\n", text[start + 1:])
	end = start + 1 + match.start() if match else len(text)
	return text[start:end]


def _steps(job: str) -> list[str]:
	parts = re.split(r"\n      - name: ", job)
	return ["name: " + p for p in parts[1:]]


def _step(job: str, name: str) -> str:
	for step in _steps(job):
		if step.startswith(f"name: {name}\n"):
			return step
	raise AssertionError(f"step {name!r} missing")


def test_poll_outputs_and_idle_path_gate() -> None:
	poll = _job("poll")
	# Issue #11978: due on the idle path, or when the open-projects check says every project waits.
	assert "plan_autopilot_due: ${{ steps.plan_autopilot_seen.outcome == 'success' && steps.plan_autopilot_seen.outputs.cache-hit != 'true' && (steps.find_tracking.outputs.has_tracking == 'false' || (steps.plan_autopilot_projects.outcome == 'success' && steps.plan_autopilot_projects.outputs.proceed == 'true')) && 'true' || 'false' }}" in poll
	assert "plan_autopilot_key: ${{ steps.plan_autopilot_slot.outputs.key }}" in poll
	assert "plan_autopilot_support_ref: ${{ steps.plan_autopilot_slot.outputs.support_ref }}" in poll
	slot = _step(poll, "Check plan autopilot slot")
	assert "id: plan_autopilot_slot" in slot
	# The slot runs with open projects too; it still makes no API call.
	assert "if: vars.PLAN_AUTOPILOT_ENABLED == 'true' && steps.find_tracking.outcome == 'success'\n" in slot
	assert "has_tracking" not in slot
	assert "gh " not in slot and "curl" not in slot
	assert "plan-autopilot-v1-${PLAN_AUTOPILOT_SHA}-$(date -u +%Y%m%d)" in slot
	seen = _step(poll, "Look up plan autopilot marker")
	assert "uses: actions/cache/restore@v4" in seen and "lookup-only: true" in seen
	assert "continue-on-error: true" in seen
	projects = _step(poll, "Check plan autopilot open projects")
	assert "id: plan_autopilot_projects" in projects
	# Only after a marker miss, and only with open projects.
	assert "if: steps.plan_autopilot_seen.outcome == 'success' && steps.plan_autopilot_seen.outputs.cache-hit != 'true' && steps.find_tracking.outputs.has_tracking == 'true'" in projects
	assert "continue-on-error: true" in projects
	assert "GH_TOKEN: ${{ secrets.GH_PAT }}" in projects
	assert "run: python3 -I -B .codex-workflow-src/scripts/plan_autopilot.py projects --repo \"${GITHUB_REPOSITORY}\" --tracking-file \"${RUNTIME_DIR}/tracking_issues.json\"" in projects
	run_line = re.search(r"\n        run: ([^\n]*)", projects)
	assert run_line and "${{" not in run_line.group(1)
	# The steps come straight after find_tracking, whose idle early exit only
	# ends that step; the marker is looked up before the helper reads GitHub.
	names = [s.split("\n", 1)[0] for s in _steps(poll)]
	idx = names.index("name: Find active tracking issues")
	assert names[idx + 1:idx + 4] == ["name: Check plan autopilot slot", "name: Look up plan autopilot marker", "name: Check plan autopilot open projects"]


def test_blocking_verdict_starts_no_job() -> None:
	"""A failed or blocking open-projects check leaves plan_autopilot_due false."""
	poll = _job("poll")
	due = re.search(r"plan_autopilot_due: \$\{\{ (.*) \}\}", poll).group(1)
	assert "steps.plan_autopilot_projects.outputs.proceed == 'true'" in due
	assert "steps.plan_autopilot_projects.outcome == 'success'" in due
	assert "if: ${{ !cancelled() && needs.poll.outputs.plan_autopilot_due == 'true' }}" in _job("plan_autopilot")


def test_enable_variable_defaults_off() -> None:
	text = _text()
	assert "vars.PLAN_AUTOPILOT_ENABLED == 'true'" in text
	assert "vars.PLAN_AUTOPILOT_ENABLED ||" not in text
	assert "PLAN_AUTOPILOT_MAINTENANCE_PR_STALE_HOURS: ${{ vars.PLAN_AUTOPILOT_MAINTENANCE_PR_STALE_HOURS || '24' }}" in text
	# Issue #12598: the decision re-ask window; the script defaults to 72 too.
	assert "PLAN_AUTOPILOT_DECISION_REASK_HOURS: ${{ vars.PLAN_AUTOPILOT_DECISION_REASK_HOURS || '72' }}" in _job("plan_autopilot")
	assert "PLAN_AUTOPILOT_CODEX_MODEL: ${{ vars.PLAN_AUTOPILOT_CODEX_MODEL || '' }}" in _job("plan_autopilot")
	# Issue #10848: auto-decide defaults on; job-level env reaches collect and decisions.
	assert "PLAN_AUTOPILOT_AUTO_DECIDE_ENABLED: ${{ vars.PLAN_AUTOPILOT_AUTO_DECIDE_ENABLED || 'true' }}" in _job("plan_autopilot")
	switches = (REPO_ROOT / "scripts" / "stage_switches.json").read_text(encoding="utf-8")
	assert "PLAN_AUTOPILOT_ENABLED" not in switches


def test_job_shape() -> None:
	job = _job("plan_autopilot")
	assert "\n    needs: poll\n" in job
	assert "if: ${{ !cancelled() && needs.poll.outputs.plan_autopilot_due == 'true' }}" in job
	assert "timeout-minutes: 90" in job
	assert "group: plan-autopilot-${{ github.repository }}" in job
	assert "cancel-in-progress: false" in job
	assert "runs-on: ${{ vars.PIPELINE_RUNS_ON == 'do-runner' && 'do-runner' || " + CW_OVERFLOW_BRANCH + " || 'ubuntu-latest' }}" in job
	text = _text()
	comment = text[:text.index("\n  plan_autopilot:\n")][-1500:]
	assert "§26" in comment and "Jobs per poll tick" in comment


def test_script_steps_are_one_line_calls() -> None:
	job = _job("plan_autopilot")
	subcommands = []
	for step in _steps(job):
		if "scripts/plan_autopilot.py " not in step or "run: |" in step:
			continue
		match = re.search(r"\n        run: (python3 -I -B \.codex-workflow-src/scripts/plan_autopilot\.py (\w+)[^\n]*)\n?", step + "\n")
		assert match, step
		assert "${{" not in match.group(1)
		subcommands.append(match.group(2))
	assert subcommands == ["gate", "collect", "engine", "audit", "apply", "decisions", "dispatch", "report"]


def test_audit_step_gets_no_github_token() -> None:
	job = _job("plan_autopilot")
	audit = _step(job, "Run plan audit")
	assert "GH_TOKEN" not in audit and "GH_PAT" not in audit and "GITHUB_TOKEN" not in audit
	assert "AI_ENGINE_PLAN_AUDIT: ${{ steps.engine.outputs.engine || 'codex' }}" in audit
	for name in ("Plan autopilot gate", "Collect plan audit input", "Apply plan audit changes", "Start the recommended plan", "Report plan autopilot status"):
		assert "GH_TOKEN: ${{ secrets.GH_PAT }}" in _step(job, name)
	checkout = _step(job, "Checkout repository for the plan audit")
	assert "persist-credentials: false" in checkout


def test_marker_saved_only_from_report_decision() -> None:
	job = _job("plan_autopilot")
	recheck = _step(job, "Re-check plan autopilot marker")
	assert "key: ${{ needs.poll.outputs.plan_autopilot_key }}" in recheck and "lookup-only: true" in recheck
	gate = _step(job, "Plan autopilot gate")
	assert "steps.plan_autopilot_recheck.outputs.cache-hit != 'true'" in gate
	save = _step(job, "Save plan autopilot marker")
	assert "if: always() && steps.report.outputs.save_marker == 'true'" in save
	assert "uses: actions/cache/save@v4" in save
	assert "key: ${{ needs.poll.outputs.plan_autopilot_key }}" in save
	report = _step(job, "Report plan autopilot status")
	assert "if: always() && steps.gate.outcome == 'success'" in report


def test_support_checkout_is_pinned_to_poll_ref() -> None:
	job = _job("plan_autopilot")
	support = _step(job, "Checkout plan autopilot support")
	assert "ref: ${{ needs.poll.outputs.plan_autopilot_support_ref }}" in support
	verify = _step(job, "Verify plan autopilot support commit")
	assert "refusing to run" in verify


def test_clarify_predicates_skip_both_labels() -> None:
	for path in CLARIFY_FILES:
		text = path.read_text(encoding="utf-8")
		for label in LABELS:
			assert f"!contains(toJson(github.event.issue.labels.*.name), '{label}')" in text, (path, label)


def test_label_contract_and_helper_entries() -> None:
	contract = json.loads((REPO_ROOT / ".github" / "ai" / "label_contract.v1.json").read_text(encoding="utf-8"))
	helpers = (REPO_ROOT / "scripts" / "label_helpers.sh").read_text(encoding="utf-8")
	expected = {
		"ai:plan-autopilot": ("5319e7", "Stable status issue for the plan autopilot"),
		"ai:plan-decision": ("fbca04", "Plan the autopilot cannot refresh without a decision"),
	}
	for label, (color, description) in expected.items():
		assert contract["labels"][label] == {"color": color, "description": description}
		assert f'["{label}"]="{color}"' in helpers
		assert f'["{label}"]="{description}"' in helpers


def test_workflow_stays_under_size_guard() -> None:
	assert POLL.stat().st_size < 480_000
