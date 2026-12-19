"""Issue #10168: STALL_REVIEW_RETRIGGER_SKIP lines for stall-recovery
retrigger_review passes that dispatch no review.

Three layers:
- the helper `_stall_retrigger_review_skip_log`, extracted and run on its own
  (line format, sanitising, return code);
- a static contract over both retrigger_review arms of
  scripts/orchestrate_poll_process.sh (every skip site logs, the reason set
  per path is closed, the standalone arm has a single emit site) and over the
  managed pre-executor guards of recover_stalled_issue (`path=managed`);
- behavioural scenarios through the shared `_run_poller` harness for the
  standalone arm and guards (`path=standalone`), the managed executor
  (`path=executor`) and the managed pre-executor guards (`path=managed`).
  Sites the harness cannot reach are covered by the static contract only:
  executor default_branch_unavailable and executor listing_incomplete on the
  direct check (the review dispatch helper reads the same PR-named listing
  and default branch first and returns rc 2), standalone pr_lookup_failed
  with detail=implementation (a mention-only rejection always outranks a PR
  fetch failure in _resolve_issue_implementation_pr), and the executor-arm
  merge_train / capacity_wait guards that the managed pre-executor guards
  reach first. The executor-arm pr_ai_hold re-check is reached when the
  linked-PR cache lacks the hold fields (graphql_omit_pr_hold_fields).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from tests.agents_doc import agents_text
from tests.test_orchestrate_poll_process import (
	_extract_latest_standalone_state,
	_managed_held_pr_run,
	_run_poller,
	_base_state,
	_standalone_dispatch_first_run,
	_standalone_pr_ai_hold_run,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
PREFIX = "STALL_REVIEW_RETRIGGER_SKIP"

EXECUTOR_REASONS = {
	"pr_lookup_failed",
	"merge_train",
	"capacity_wait",
	"pr_ai_hold",
	"merge_conflict",
	"listing_incomplete",
	"dispatch_already_active",
	"default_branch_unavailable",
	"inflight",
	"head_advanced",
	"fallback_push_failed",
	"missing_head",
	"no_implementation_pr",
}
STANDALONE_ARM_REASONS = {
	"wrong_pr",
	"pr_lookup_failed",
	"pr_ai_hold",
	"inflight",
	"default_branch_unavailable",
	"listing_incomplete",
	"dispatch_already_active",
	"head_advanced",
	"missing_head",
	"fallback_push_failed",
	"no_implementation_pr",
}
STANDALONE_GUARD_REASONS = {
	"active_workflow",
	"merge_train",
	"capacity_wait",
	"merge_conflict",
	"pr_ai_hold",
	# Issue #11087: the fresh-push, truncated-queue-page, phase-cap and queue
	# backpressure guards also log a retrigger_review skip.
	"fresh_push",
	"queue_linkage_truncated",
	"phase_capped",
	"queue_backpressure",
	# Issue #11087: the merged-linked-PR guard too.
	"linked_pr_merged",
}
MANAGED_GUARD_REASONS = {"active_workflow", "merge_train", "capacity_wait", "pr_ai_hold"}


def _text() -> str:
	return SCRIPT.read_text(encoding="utf-8")


def _helper_source() -> str:
	text = _text()
	start = text.index("_stall_retrigger_review_skip_log()\n{\n")
	end = text.index("\n}\n", start) + 3
	return text[start:end]


def _executor_arm() -> str:
	text = _text()
	fn = text.index("\nexecute_stall_recovery_action() {\n")
	start = text.index("\n    retrigger_review)\n", fn)
	end = text.index("\n    attempt_merge)\n", start)
	return text[start:end]


def _standalone_fn() -> str:
	text = _text()
	start = text.index("\nrun_standalone_stall_recovery() {\n")
	end = text.index("\n}\n", start)
	return text[start:end]


def _standalone_arm() -> str:
	fn = _standalone_fn()
	start = fn.index("\n      retrigger_review)\n")
	end = fn.index("\n      attempt_merge)\n", start)
	return fn[start:end]


def _recover_fn() -> str:
	text = _text()
	start = text.index("\nrecover_stalled_issue() {\n")
	end = text.index("\n}\n", start)
	return text[start:end]


def _run_helper(*args: str) -> subprocess.CompletedProcess:
	script = "set -euo pipefail\n" + _helper_source() + '\n_stall_retrigger_review_skip_log "$@"\necho "rc=$?"\n'
	return subprocess.run(["bash", "-c", script, "helper", *args], capture_output=True, text=True, check=False, timeout=30)


def _skip_lines(stdout: str) -> list[str]:
	return [line for line in stdout.splitlines() if line.startswith(PREFIX + " ")]


# --- helper ------------------------------------------------------------------------------


def test_helper_line_format():
	result = _run_helper("executor", "501", "418", "inflight", "cached", "ai:done")
	assert result.returncode == 0, result.stderr
	assert result.stdout.splitlines() == [
		"STALL_REVIEW_RETRIGGER_SKIP issue=501 pr=418 path=executor reason=inflight detail=cached phase=ai:done",
		"rc=0",
	]


def test_helper_non_numeric_pr_and_issue_and_empty_fields():
	result = _run_helper("", "abc", "null", "", "", "")
	assert result.returncode == 0, result.stderr
	assert result.stdout.splitlines()[0] == (
		"STALL_REVIEW_RETRIGGER_SKIP issue=unknown pr=none path=unknown reason=unknown detail=none phase=none"
	)


def test_helper_strips_newlines_and_workflow_commands():
	result = _run_helper("standalone", "7", "8", "inflight\n::error::forged", "draft\r\nSTALL_REVIEW_RETRIGGER_SKIP x", "ai:done")
	assert result.returncode == 0, result.stderr
	lines = result.stdout.splitlines()
	assert len(lines) == 2 and lines[1] == "rc=0"
	assert lines[0] == (
		"STALL_REVIEW_RETRIGGER_SKIP issue=7 pr=8 path=standalone reason=inflight:error:forged "
		"detail=draftSTALL_REVIEW_RETRIGGER_SKIPx phase=ai:done"
	)
	assert "::" not in lines[0]


def test_helper_returns_zero_without_arguments():
	result = _run_helper()
	assert result.returncode == 0, result.stderr
	assert result.stdout.splitlines()[-1] == "rc=0"


# --- static contract ---------------------------------------------------------------------


def test_helper_defined_before_executor():
	text = _text()
	assert text.count("\n_stall_retrigger_review_skip_log()\n{\n") == 1
	assert text.index("\n_stall_retrigger_review_skip_log()\n{\n") < text.index("\nexecute_stall_recovery_action() {\n")


def test_executor_arm_reason_set_and_every_skip_logs():
	arm = _executor_arm()
	reasons = set(re.findall(r'_stall_retrigger_review_skip_log executor "[^"]*" "[^"]*" ([a-z_]+) ', arm))
	assert reasons == EXECUTOR_REASONS
	lines = arm.splitlines()
	skipped = [i for i, line in enumerate(lines) if 'STALL_RECOVERY_EFFECTIVE_ACTION="retrigger_review_skipped_' in line]
	assert skipped
	for index in skipped:
		window = "\n".join(lines[max(0, index - 3):index])
		assert "_stall_retrigger_review_skip_log executor" in window, lines[index]
	# Each return 1 inside the arm is preceded by a skip line.
	for index, line in enumerate(lines):
		if line.strip() == "return 1":
			window = "\n".join(lines[max(0, index - 3):index])
			assert "_stall_retrigger_review_skip_log executor" in window, index
	# Both rc 2 dispatch skips log.
	assert arm.count("dispatch_already_active redispatch ") == 1
	assert arm.count("dispatch_already_active dispatch_first ") == 1


def test_standalone_arm_reason_set_and_single_emit_site():
	arm = _standalone_arm()
	reasons = set(re.findall(r'_std_rtr_skip_reason="([a-z_]+)"', arm))
	assert reasons == STANDALONE_ARM_REASONS
	assert arm.count("_stall_retrigger_review_skip_log standalone") == 1
	lines = arm.splitlines()
	for index, line in enumerate(lines):
		if 'STALL_RECOVERY_EFFECTIVE_ACTION="retrigger_review_skipped_' in line:
			window = "\n".join(lines[max(0, index - 6):index])
			assert "_std_rtr_skip_reason=" in window, line
	# The per-pass state is reset explicitly (the arm runs inside the loop).
	for name in ("_std_rtr_skip_reason", "_std_rtr_skip_detail", "_std_rtr_default_branch_missing", "_std_rtr_push_fail_stage"):
		assert re.search(rf'^\s+{name}="[a-z]*"$', arm, re.M), name


def test_standalone_pre_dispatch_guards_log():
	fn = _standalone_fn()
	pre = fn[:fn.index("\n      retrigger_review)\n")]
	reasons = set(re.findall(r'_stall_retrigger_review_skip_log standalone "[^"]*" (?:"[^"]*"|"\$\(.*?\)") ([a-z_]+) ', pre))
	assert reasons == STANDALONE_GUARD_REASONS
	# The active-workflow, ai:done merge-train / capacity, owner-hold,
	# fresh-push, merged-linked-PR, truncated-queue-page, phase-cap and
	# queue-backpressure guards fire for any action; they log only for
	# retrigger_review.
	assert pre.count('if [ "${action}" = "retrigger_review" ]; then\n        _stall_retrigger_review_skip_log standalone') == 9


def test_managed_pre_executor_guards_log_only_for_retrigger_review():
	fn = _recover_fn()
	calls = re.findall(r'_stall_retrigger_review_skip_log managed "[^"]*" (?:"[^"]*"|"\$\(.*?\)") ([a-z_]+) ', fn)
	assert set(calls) == MANAGED_GUARD_REASONS
	# Every managed call sits directly under an action == retrigger_review gate.
	# Four sites: the open-PR owner-hold re-check runs only for the early-phase
	# actions (its case arm excludes retrigger_review), so it does not log.
	lines = fn.splitlines()
	sites = [i for i, line in enumerate(lines) if "_stall_retrigger_review_skip_log managed" in line]
	assert len(sites) == len(calls) == 4
	for index in sites:
		assert lines[index - 1].strip() == 'if [ "${action}" = "retrigger_review" ]; then', lines[index]


def test_prefix_registered_in_agents_doc():
	# Read through agents_doc so the check holds before and after the release
	# fold deletes the agents.d fragment.
	text = agents_text()
	assert f"- `{PREFIX}`" in text
	assert f"LOG_PREFIX.name={PREFIX}" in text


# --- behavioural: standalone ---------------------------------------------------------------


def _standalone_wrong_pr_run() -> dict:
	import json

	comment = (
		"<!-- AI_STANDALONE_STALL_STATE_V1\n"
		+ json.dumps({"schema_version": 1, "last_seen_phase": "ai:done", "status_since_ts": 1, "stall_recovery_count": 0})
		+ "\nAI_STANDALONE_STALL_STATE_V1 -->"
	)
	return _run_poller(
		state=_base_state(status="complete"),
		enable_validation="false",
		max_validate_cycles="3",
		issue_labels={10: ["ai:merged"], 501: ["ai:done"]},
		issue_comments={501: [comment]},
		issue_linked_prs={501: 416},
		mock_gh_issue_list_label_filter=True,
		prs=[{
			"number": 416,
			"body": "Refs #501",
			"state": "open",
			"baseRefName": "main",
			"headRefName": "claude/unrelated-fix",
			"headRefFromApi": "claude/unrelated-fix",
			"headSha": "0000000000000000000000000000000000000416",
			"mergeable": True,
			"mergeable_state": "clean",
		}],
		mock_git_push_success=True,
	)


def _review_run_in_progress(branch: str) -> list[dict]:
	# A fresh in-progress review_autofix run on `branch` (far-future start so
	# it stays under the zombie cutoff), as in
	# test_retrigger_review_skips_empty_commit_when_review_run_inflight.
	return [{
		"id": 26088864015,
		"name": "Review Autofix",
		"path": ".github/workflows/review_autofix.yml",
		"status": "in_progress",
		"head_branch": branch,
		"run_started_at": "2999-01-01T00:00:00Z",
	}]


def _iso_minutes_ago(minutes: int) -> str:
	from datetime import datetime, timedelta, timezone

	return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


# A head branch that is not the issue's ai/issue-<n> branch, so the
# active-workflow guard does not claim the run and the in-flight check does.
INFLIGHT_HEAD_REF = "claude/retrigger-review-inflight-run"


def _direct_inflight_run(branch: str) -> list[dict]:
	# A live review run that only the direct `gh run list --branch` check sees
	# (the cached actions-runs scan is empty).
	return [{"branch": branch, "status": "in_progress", "name": "Review Autofix", "databaseId": 4242}]


# Issue #11534: a PR whose head branch is literally `stable`.
STABLE_HEAD = {"headRefName": "stable", "headRefFromApi": "stable"}


# A completed failed review run on the head branch: the executor takes the
# redispatch path and skips its own PR-named lookup.
FAILED_REVIEW_RUN = [{
	"workflow": "review_autofix.yml",
	"branch": "ai/issue-10",
	"status": "completed",
	"conclusion": "failure",
	"createdAt": "2026-01-01T00:00:00Z",
}]


def _standalone_no_pr_run(**extra) -> dict:
	# Standalone ai:done issue #505 with no linked PR.
	import json

	comment = (
		"<!-- AI_STANDALONE_STALL_STATE_V1\n"
		+ json.dumps({"schema_version": 1, "last_seen_phase": "ai:done", "status_since_ts": 1, "stall_recovery_count": 0})
		+ "\nAI_STANDALONE_STALL_STATE_V1 -->"
	)
	return _run_poller(
		state=_base_state(status="complete"),
		enable_validation="false",
		max_validate_cycles="3",
		issue_labels={10: ["ai:merged"], 505: ["ai:done"]},
		issue_comments={505: [comment]},
		mock_gh_issue_list_label_filter=True,
		prs=[],
		mock_git_push_success=True,
		**extra,
	)


def _managed_no_pr_run(**extra) -> dict:
	# Managed issue #10 in ai:done with no linked PR.
	state = _base_state(status="in_progress")
	issue = state["waves"][0]["issues"][0]
	issue.update(status="in_progress", last_seen_phase="ai:done", status_since_ts=1, stall_recovery_count=0)
	return _run_poller(
		state=state,
		enable_validation="false",
		max_validate_cycles="3",
		issue_labels={10: ["ai:done"]},
		prs=[],
		mock_git_push_success=True,
		env_overrides={"STALL_FINGERPRINT_BREAKER_ENABLED": "false"},
		**extra,
	)


STANDALONE_CASES = {
	"active_workflow": (
		lambda: _standalone_dispatch_first_run(actions_runs_workflow_runs=_review_run_in_progress("ai/issue-503")),
		"STALL_REVIEW_RETRIGGER_SKIP issue=503 pr=none path=standalone reason=active_workflow detail=none phase=ai:done",
	),
	"dispatch_already_active": (
		lambda: _standalone_dispatch_first_run(active_autofix_runs=[
			{"workflow": "review_autofix.yml", "branch": "ai/issue-503", "status": "queued", "conclusion": ""},
		]),
		"STALL_REVIEW_RETRIGGER_SKIP issue=503 pr=418 path=standalone reason=dispatch_already_active detail=dispatch_first phase=ai:done",
	),
	"default_branch_unavailable": (
		lambda: _standalone_dispatch_first_run(default_branch_fail=True),
		"STALL_REVIEW_RETRIGGER_SKIP issue=503 pr=418 path=standalone reason=default_branch_unavailable detail=none phase=ai:done",
	),
	"fallback_push_failed": (
		lambda: _standalone_dispatch_first_run(review_dispatch_fail_for_prs=[418], mock_git_checkout_fail=True),
		"STALL_REVIEW_RETRIGGER_SKIP issue=503 pr=418 path=standalone reason=fallback_push_failed detail=checkout phase=ai:done",
	),
	"fallback_push_failed_fetch": (
		lambda: _standalone_dispatch_first_run(review_dispatch_fail_for_prs=[418], missing_git_branch_fetches=["ai/issue-503"]),
		"STALL_REVIEW_RETRIGGER_SKIP issue=503 pr=418 path=standalone reason=fallback_push_failed detail=fetch phase=ai:done",
	),
	"missing_head": (
		lambda: _standalone_pr_ai_hold_run({"headRefName": "", "headRefFromApi": ""}),
		"STALL_REVIEW_RETRIGGER_SKIP issue=504 pr=419 path=standalone reason=missing_head detail=none phase=ai:done",
	),
	"head_advanced": (
		# PR #419's 40-hex snapshot head differs from the fetched origin head.
		lambda: _standalone_pr_ai_hold_run({}, review_dispatch_fail_for_prs=[419]),
		"STALL_REVIEW_RETRIGGER_SKIP issue=504 pr=419 path=standalone reason=head_advanced detail=none phase=ai:done",
	),
	"pr_ai_hold": (
		lambda: _standalone_pr_ai_hold_run({"draft": True}),
		"STALL_REVIEW_RETRIGGER_SKIP issue=504 pr=419 path=standalone reason=pr_ai_hold detail=draft phase=ai:done",
	),
	"merge_train": (
		lambda: _standalone_pr_ai_hold_run({"labels": ["ai:merge-queued"]}),
		"STALL_REVIEW_RETRIGGER_SKIP issue=504 pr=419 path=standalone reason=merge_train detail=none phase=ai:done",
	),
	"capacity_wait": (
		lambda: _standalone_pr_ai_hold_run({"labels": ["ai:claude-capacity-wait"]}),
		"STALL_REVIEW_RETRIGGER_SKIP issue=504 pr=419 path=standalone reason=capacity_wait detail=none phase=ai:done",
	),
	"merge_conflict": (
		lambda: _standalone_pr_ai_hold_run({"mergeable": False, "mergeable_state": "dirty"}),
		"STALL_REVIEW_RETRIGGER_SKIP issue=504 pr=419 path=standalone reason=merge_conflict detail=dispatch_conflict_resolver phase=ai:done",
	),
	"wrong_pr": (
		_standalone_wrong_pr_run,
		"STALL_REVIEW_RETRIGGER_SKIP issue=501 pr=416 path=standalone reason=wrong_pr detail=none phase=ai:done",
	),
	"inflight_direct": (
		lambda: _standalone_dispatch_first_run(active_autofix_runs=_direct_inflight_run("ai/issue-503")),
		"STALL_REVIEW_RETRIGGER_SKIP issue=503 pr=418 path=standalone reason=inflight detail=direct phase=ai:done",
	),
	"listing_incomplete": (
		lambda: _standalone_dispatch_first_run(mock_store_extra={"pr_named_listing_fail": True}),
		"STALL_REVIEW_RETRIGGER_SKIP issue=503 pr=418 path=standalone reason=listing_incomplete detail=direct phase=ai:done",
	),
	"no_implementation_pr": (
		_standalone_no_pr_run,
		"STALL_REVIEW_RETRIGGER_SKIP issue=505 pr=none path=standalone reason=no_implementation_pr detail=retrigger_implement phase=ai:done",
	),
	"pr_lookup_failed_cross_ref": (
		lambda: _standalone_no_pr_run(timeline_fail_for_issues=[505]),
		"STALL_REVIEW_RETRIGGER_SKIP issue=505 pr=none path=standalone reason=pr_lookup_failed detail=cross_ref phase=ai:done",
	),
	"fresh_push": (
		# Issue #11087: the head was pushed inside the fresh-push window.
		lambda: _standalone_pr_ai_hold_run({"headPushedAt": _iso_minutes_ago(1)}),
		"STALL_REVIEW_RETRIGGER_SKIP issue=504 pr=419 path=standalone reason=fresh_push detail=none phase=ai:done",
	),
	"fallback_push_failed_stable_refused": (
		# Issue #11534: the empty-commit fallback never pushes onto `stable`.
		lambda: _standalone_pr_ai_hold_run(STABLE_HEAD, review_dispatch_fail_for_prs=[419]),
		"STALL_REVIEW_RETRIGGER_SKIP issue=504 pr=419 path=standalone reason=fallback_push_failed detail=stable_refused phase=ai:done",
	),
}


@pytest.mark.parametrize("reason", sorted(STANDALONE_CASES))
def test_standalone_skip_logs_one_line(reason: str):
	run, expected = STANDALONE_CASES[reason]
	result = run()
	lines = _skip_lines(result["stdout"])
	assert lines == [expected], result["stdout"]
	assert result.get("git_push_calls", []) in ([], None)
	if reason != "merge_conflict":
		# merge_conflict dispatches the conflict resolver, not a review retrigger.
		assert result.get("review_dispatches", []) == []


def test_standalone_skips_keep_budget_outcome():
	# Logging only: the rc 2 skip still spends no budget, the wrong-PR skip
	# still counts one attempt (the existing tests pin the same values).
	result = STANDALONE_CASES["dispatch_already_active"][0]()
	state = _extract_latest_standalone_state(result["issues"]["503"]["comments"])
	assert state is None or state["stall_recovery_count"] == 0
	result = _standalone_wrong_pr_run()
	state = _extract_latest_standalone_state(result["issues"]["501"]["comments"])
	assert state is not None and state["stall_recovery_count"] == 1


def test_standalone_dispatch_writes_no_skip_line():
	result = _standalone_dispatch_first_run()
	assert any(d.get("pr_number") == 418 for d in result.get("review_dispatches", [])), result["stdout"]
	assert _skip_lines(result["stdout"]) == []


# --- behavioural: executor (managed path) ---------------------------------------------------


EXECUTOR_CASES = {
	"dispatch_already_active": (
		{"active_autofix_runs": [{"workflow": "review_autofix.yml", "branch": "ai/issue-10", "status": "queued", "conclusion": ""}]},
		{},
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=91 path=executor reason=dispatch_already_active detail=dispatch_first phase=ai:done",
	),
	"inflight": (
		{"actions_runs_workflow_runs": _review_run_in_progress(INFLIGHT_HEAD_REF)},
		{"headRefName": INFLIGHT_HEAD_REF, "headRefFromApi": INFLIGHT_HEAD_REF},
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=91 path=executor reason=inflight detail=cached phase=ai:done",
	),
	"fallback_push_failed": (
		{"review_dispatch_fail_for_prs": [91], "mock_git_checkout_fail": True},
		{},
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=91 path=executor reason=fallback_push_failed detail=checkout phase=ai:done",
	),
	"fallback_push_failed_fetch": (
		{"review_dispatch_fail_for_prs": [91], "missing_git_branch_fetches": ["ai/issue-10"]},
		{},
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=91 path=executor reason=fallback_push_failed detail=fetch phase=ai:done",
	),
	"missing_head": (
		# A numeric PR without a head ref reaches no dispatch.
		{},
		{"headRefName": "", "headRefFromApi": ""},
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=91 path=executor reason=missing_head detail=none phase=ai:done",
	),
	"head_advanced": (
		# A 40-hex snapshot head that differs from the fetched origin head.
		{"review_dispatch_fail_for_prs": [91]},
		{"headSha": "f" * 40},
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=91 path=executor reason=head_advanced detail=none phase=ai:done",
	),
	"merge_conflict": (
		{},
		{"mergeable": False, "mergeable_state": "dirty"},
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=91 path=executor reason=merge_conflict detail=resolve_merge_conflict phase=ai:done",
	),
	"listing_incomplete": (
		{"default_branch_fail": True},
		{},
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=91 path=executor reason=listing_incomplete detail=pr_named phase=ai:done",
	),
	"inflight_direct": (
		{"active_autofix_runs": _direct_inflight_run("ai/issue-10")},
		{},
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=91 path=executor reason=inflight detail=direct phase=ai:done",
	),
	"dispatch_already_active_redispatch": (
		# The redispatch helper cannot rule out a live PR-named run (rc 2).
		{"active_autofix_runs": FAILED_REVIEW_RUN, "mock_store_extra": {"pr_named_listing_fail": True}},
		{},
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=91 path=executor reason=dispatch_already_active detail=redispatch phase=ai:done",
	),
	"fallback_push_failed_stable_refused": (
		# Issue #11534: the dispatch fails and the head is `stable`.
		{"review_dispatch_fail_for_prs": [91]},
		STABLE_HEAD,
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=91 path=executor reason=fallback_push_failed detail=stable_refused phase=ai:done",
	),
	"pr_ai_hold": (
		# The linked-PR cache lacks isDraft/title, so the managed owner-hold
		# guard fails open and the executor's REST re-check stops the draft PR
		# (as in test_managed_retrigger_review_rechecks_hold_on_rest_payload).
		{"mock_store_extra": {"graphql_omit_pr_hold_fields": True}},
		{"draft": True},
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=91 path=executor reason=pr_ai_hold detail=draft phase=ai:done",
	),
}


@pytest.mark.parametrize("reason", sorted(EXECUTOR_CASES))
def test_executor_skip_logs_one_line(reason: str):
	extra, pr_extra, expected = EXECUTOR_CASES[reason]
	result = _managed_held_pr_run("ai:done", 0, pr_extra, **extra)
	assert _skip_lines(result["stdout"]) == [expected], result["stdout"]
	assert result.get("git_push_calls", []) in ([], None)
	if reason != "merge_conflict":
		assert result.get("review_dispatches", []) == []


EXECUTOR_NO_PR_CASES = {
	"no_implementation_pr": (
		{},
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=none path=executor reason=no_implementation_pr detail=retrigger_implement phase=ai:done",
	),
	"pr_lookup_failed": (
		# Cross-reference discovery fails, so the implementation-PR lookup is
		# inconclusive.
		{"timeline_fail_for_issues": [10]},
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=none path=executor reason=pr_lookup_failed detail=implementation phase=ai:done",
	),
}


@pytest.mark.parametrize("reason", sorted(EXECUTOR_NO_PR_CASES))
def test_executor_no_pr_skip_logs_one_line(reason: str):
	extra, expected = EXECUTOR_NO_PR_CASES[reason]
	result = _managed_no_pr_run(**extra)
	assert "Action: retrigger_review" in result["stdout"], result["stdout"]
	assert _skip_lines(result["stdout"]) == [expected], result["stdout"]
	assert result.get("git_push_calls", []) in ([], None)
	assert result.get("review_dispatches", []) == []


def test_executor_dispatch_writes_no_skip_line():
	result = _managed_held_pr_run("ai:done", 0, {})
	assert any(str(d.get("pr_number")) == "91" for d in result.get("review_dispatches", [])), result["stdout"]
	assert _skip_lines(result["stdout"]) == []


# --- behavioural: managed pre-executor guards -------------------------------------------------


MANAGED_CASES = {
	"active_workflow": (
		{"actions_runs_workflow_runs": _review_run_in_progress("ai/issue-10")},
		{},
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=none path=managed reason=active_workflow detail=none phase=ai:done",
	),
	"merge_train": (
		{},
		{"labels": ["ai:merge-queued"]},
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=91 path=managed reason=merge_train detail=none phase=ai:done",
	),
	"capacity_wait": (
		{},
		{"labels": ["ai:claude-capacity-wait"]},
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=91 path=managed reason=capacity_wait detail=none phase=ai:done",
	),
}


@pytest.mark.parametrize("reason", sorted(MANAGED_CASES))
def test_managed_guard_logs_one_line(reason: str):
	extra, pr_extra, expected = MANAGED_CASES[reason]
	result = _managed_held_pr_run("ai:done", 0, pr_extra, **extra)
	assert _skip_lines(result["stdout"]) == [expected], result["stdout"]
	assert result.get("git_push_calls", []) in ([], None)
	assert result.get("review_dispatches", []) == []


def test_managed_owner_hold_guard_logs_for_retrigger_review():
	# The pre-executor owner-hold guard in recover_stalled_issue stops the
	# ai:done retrigger_review before the executor arm runs.
	result = _managed_held_pr_run("ai:done", 0, {"draft": True})
	assert "Action: retrigger_review" in result["stdout"], result["stdout"]
	assert _skip_lines(result["stdout"]) == [
		"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=91 path=managed reason=pr_ai_hold detail=draft phase=ai:done",
	], result["stdout"]
	assert result.get("review_dispatches", []) == []


# --- Issue #11087: a lapsed merge-lease hold does not skip the review ------------------------


def test_standalone_lapsed_lease_hold_dispatches_review():
	# PR #419 has carried ai:merge-lease-wait for longer than
	# STALL_MERGE_LEASE_WAIT_MAX_MINUTES (default 1440), so the hold lapses:
	# the retrigger_review dispatches a review and writes no pr_ai_hold skip
	# line.
	labeled = [{"createdAt": _iso_minutes_ago(1500), "label": {"name": "ai:merge-lease-wait"}}]
	result = _standalone_pr_ai_hold_run(
		{"labels": ["ai:merge-lease-wait"]},
		mock_store_extra={"pr_labeled_events": {"419": labeled}},
	)
	output = result["stdout"] + result.get("stderr", "")
	assert "STALL_MERGE_LEASE_HOLD_LAPSED pr=419" in output, output
	# The age comes from the fixture's LABELED_EVENT (a number), not the
	# unknown-age stall-clock backstop.
	assert re.search(r"STALL_MERGE_LEASE_HOLD_LAPSED pr=419 label_age_minutes=\d+ ", output), output
	assert not [line for line in _skip_lines(result["stdout"]) if "reason=pr_ai_hold" in line], result["stdout"]
	assert "reason=pr_ai_hold pr=419" not in result["stdout"]
	assert any(str(d.get("pr_number")) == "419" for d in result.get("review_dispatches", [])), result["stdout"]
	assert _skip_lines(result["stdout"]) == []



# --- Issue #11534: stall-recovery empty-commit pushes refuse `stable` -------------------------


def test_stall_recovery_stable_head_refuses_push():
	runs = {
		"executor": (
			_managed_held_pr_run("ai:done", 0, dict(STABLE_HEAD), review_dispatch_fail_for_prs=[91]),
			"STALL_REVIEW_RETRIGGER_SKIP issue=10 pr=91 path=executor reason=fallback_push_failed detail=stable_refused phase=ai:done",
		),
		"standalone": (
			_standalone_pr_ai_hold_run(dict(STABLE_HEAD), review_dispatch_fail_for_prs=[419]),
			"STALL_REVIEW_RETRIGGER_SKIP issue=504 pr=419 path=standalone reason=fallback_push_failed detail=stable_refused phase=ai:done",
		),
	}
	for path, (result, expected) in runs.items():
		stdout = result["stdout"]
		assert "STABLE_DIRECT_PUSH_REFUSED source=stall_recovery ref=refs/heads/stable" in stdout, (path, stdout)
		assert _skip_lines(stdout) == [expected], (path, stdout)
		assert result.get("git_push_calls", []) == [], (path, result.get("git_push_calls"))
		assert result.get("review_dispatches", []) == [], path


def test_stall_recovery_issue_branch_still_pushes_empty_commit():
	# The guard leaves the normal ai/issue-<n> fallback untouched.
	runs = {
		"executor": (_managed_held_pr_run("ai:done", 0, {}, review_dispatch_fail_for_prs=[91]), "HEAD:ai/issue-10"),
		"standalone": (_standalone_dispatch_first_run(review_dispatch_fail_for_prs=[418]), "HEAD:ai/issue-503"),
	}
	for path, (result, ref) in runs.items():
		stdout = result["stdout"]
		assert "STABLE_DIRECT_PUSH_REFUSED" not in stdout, (path, stdout)
		assert any(ref in " ".join(call) for call in result.get("git_push_calls", [])), (path, result.get("git_push_calls"), stdout)
		assert _skip_lines(stdout) == [], (path, stdout)
