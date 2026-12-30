#!/usr/bin/env python3
"""Crash-count escape for a pinned promote cycle (issue #10711).

While a pinned cycle holds the promote-cycle-frozen tag, reviews of its own
proving PRs run the frozen code. Once PROMOTE_CYCLE_INFRA_CRASH_LIMIT review /
final-CI runs of those PRs died from runner infrastructure loss and main is
ahead of the candidate, the poller releases the pin early and never promotes
the old candidate.

The poller cases drive the real poller with the mocked `gh` from
test_orchestrate_poll_process.py and seed the crash ledger in the state; the
scan itself (`ci_cancelled_rerun.py infra-crash-scan`) is covered at the Python
level with a routed fake `subprocess.run`.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from tests.test_orchestrate_poll_process import _base_state, _run_poller
from tests.test_orchestrate_poll_promote_cycle import (
	LABEL,
	PIN_TAG,
	PIN_TAG_OBJECT,
	PROMOTE_SHA,
	PROVING_MERGE_SHA,
	STABLE_BRANCH_SHA,
	_marker,
	_open_final_pr,
	_trusted,
	_untrusted,
)

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("ci_cancelled_rerun_infra_crash", ROOT / "scripts/ci_cancelled_rerun.py")
assert SPEC and SPEC.loader
HELPER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HELPER)

MAIN_SHA = "5" * 40
OTHER_CYCLE_SHA = "4" * 40
ESCAPE_MARKER = "<!-- promote-cycle-infra-crash-escape -->"
FROZEN = datetime(2026, 12, 4, 16, 11, tzinfo=timezone.utc)
FROZEN_AT = int(FROZEN.timestamp())
FROZEN_ISO = "2026-12-04T16:11:00Z"
# The 2026-12-05 replay: #10707's reviews died at 08:49, 11:48 and 12:59.
CRASH_TIMES = ("2026-12-05T08:49:00Z", "2026-12-05T11:48:00Z", "2026-12-05T12:59:00Z")


def _ledger_runs(count: int) -> list[dict]:
	return [{"run_id": 900 + index, "attempt": 1, "pr": 10707, "issue": 10, "kind": "runner_lost",
		"created_at": CRASH_TIMES[index % len(CRASH_TIMES)], "wrapper": "internal-review.yml"}
		for index in range(count)]


def _state(crashes: int = 0, **ledger_extra) -> dict:
	state = _base_state(status="in_progress")
	state["integration_branch"] = "orchestrator/project-192"
	if crashes or ledger_extra:
		state["promote_cycle_infra_crash"] = dict({"runs": _ledger_runs(crashes), "checked": [], "pr_issue": {}}, **ledger_extra)
	return state


def _escape_run(state: dict, *, main_sha: str = MAIN_SHA, compare_status: str = "ahead", pin_tag_commit: str | None = PROMOTE_SHA,
		frozen_message: str | None = None, env_overrides: dict | None = None, extra_comments: list[dict] | None = None):
	tag_refs = {"stable": {"type": "tag", "sha": "8" * 40}}
	tag_objects = {"8" * 40: "9" * 40}
	tag_messages = {}
	if pin_tag_commit is not None:
		tag_refs[PIN_TAG] = {"type": "tag", "sha": PIN_TAG_OBJECT}
		tag_objects[PIN_TAG_OBJECT] = pin_tag_commit
		tag_messages[PIN_TAG_OBJECT] = frozen_message if frozen_message is not None else f"frozen_at={FROZEN_AT} cycle_run=47372862837"
	extra = {
		"compare_commits_detail": [],
		"tag_refs": tag_refs,
		"tag_objects": tag_objects,
		"tag_messages": tag_messages,
		"compare_status_by_range": {
			f"{STABLE_BRANCH_SHA}...{PROMOTE_SHA}": "ahead",
			f"{pin_tag_commit or PROMOTE_SHA}...{main_sha}": compare_status,
		},
	}
	shas = {"cycle_baseline_sha": PROMOTE_SHA, "smoke_sha": PROMOTE_SHA, "promote_sha": PROMOTE_SHA, "proving_merge_sha": PROVING_MERGE_SHA}
	return _run_poller(
		state=state,
		enable_validation="false",
		max_validate_cycles="3",
		tracking_labels=[LABEL],
		tracking_comments=[_trusted(_marker("verifying", pinned="true", **shas))] + list(extra_comments or []),
		issue_labels={10: ["ai:merged"]},
		prs=[_open_final_pr()],
		existing_branches=["main", "orchestrator/project-192", "promote-candidate", "stable"],
		branch_ref_shas={"promote-candidate": PROMOTE_SHA, "stable": STABLE_BRANCH_SHA, "main": main_sha},
		mock_store_extra=extra,
		env_overrides=env_overrides,
		capture_telegram_calls=True,
	)


def _escape_comments(result: dict) -> list[str]:
	return [comment.get("body", "") for comment in result["issues"]["192"]["comments"]
		if ESCAPE_MARKER in (comment.get("body") or "")]


# --- poller ------------------------------------------------------------------


def test_below_the_limit_does_not_trip() -> None:
	result = _escape_run(_state(crashes=2))
	assert "PROMOTE_CYCLE_INFRA_CRASH_COUNT tracking_issue=192 crashes=2 limit=3" in result["stdout"]
	assert "PROMOTE_CYCLE_PIN_RELEASED reason=infra_crash_limit" not in result["stdout"]
	assert result.get("deleted_tags", []) == []
	assert _escape_comments(result) == []
	# The healthy pinned cycle still promotes its candidate.
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "dispatched"
	assert len(result["release_dispatches"]) == 1


def test_at_the_limit_with_main_ahead_releases_the_pin_and_skips_the_promotion() -> None:
	# Replay of 2026-12-05: the third crash (12:59) trips the escape.
	result = _escape_run(_state(crashes=3))
	stdout = result["stdout"]
	assert (f"PROMOTE_CYCLE_PIN_RELEASED reason=infra_crash_limit crashes=3 candidate={PROMOTE_SHA} main={MAIN_SHA}"
		in stdout), stdout
	assert PIN_TAG in result.get("deleted_tags", [])
	comments = _escape_comments(result)
	assert len(comments) == 1
	assert "Pin released early" in comments[0]
	assert all(f"run {run_id} attempt 1: runner_lost" in comments[0] for run_id in (900, 901, 902))
	assert PROMOTE_SHA in comments[0] and MAIN_SHA in comments[0]
	ledger = result["latest_state"]["promote_cycle_infra_crash"]
	assert ledger["tripped"] is True
	assert ledger["candidate"] == PROMOTE_SHA and ledger["main"] == MAIN_SHA
	assert ledger["run_ids"] == [900, 901, 902]
	warnings = [n for n in result["telegram_notifications"] if n["level"] == "WARNING" and "pin released early" in n["message"]]
	assert len(warnings) == 1, result["telegram_notifications"]
	# The verifying run's gate never promotes the old candidate.
	promotion = result["latest_state"]["comprehensive_promotion"]
	assert promotion["status"] == "deferred" and promotion["reason"] == "pin_released"
	assert promotion["detail"] == "infra_crash_escape"
	assert "PROMOTE_CYCLE_PROMOTION_SKIPPED reason=pin_released tracking_issue=192" in stdout
	assert result["release_dispatches"] == []


def test_at_the_limit_with_main_identical_does_not_trip() -> None:
	result = _escape_run(_state(crashes=3), main_sha=PROMOTE_SHA)
	assert "PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=no_newer_main tracking_issue=192 crashes=3" in result["stdout"]
	assert "PROMOTE_CYCLE_PIN_RELEASED reason=infra_crash_limit" not in result["stdout"]
	assert result.get("deleted_tags", []) == []
	assert _escape_comments(result) == []


def test_at_the_limit_with_main_behind_does_not_trip() -> None:
	result = _escape_run(_state(crashes=3), compare_status="diverged")
	assert "PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=main_not_ahead" in result["stdout"]
	assert result.get("deleted_tags", []) == []


def test_marker_already_present_does_not_trip_twice() -> None:
	previous = _trusted(f"{ESCAPE_MARKER}\n## ⚠️ Pin released early\n")
	result = _escape_run(_state(crashes=3), extra_comments=[previous])
	assert "PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=already_released tracking_issue=192" in result["stdout"]
	assert "PROMOTE_CYCLE_PIN_RELEASED reason=infra_crash_limit" not in result["stdout"]
	assert len(_escape_comments(result)) == 1
	# The gate still refuses the candidate, even though the tag holds it.
	assert result["latest_state"]["comprehensive_promotion"]["detail"] == "infra_crash_escape"
	assert "PROMOTE_CYCLE_PROMOTION_SKIPPED reason=pin_released" in result["stdout"]
	assert result["release_dispatches"] == []


def test_tripped_state_does_not_trip_twice() -> None:
	result = _escape_run(_state(crashes=3, tripped=True))
	assert "reason=already_released" in result["stdout"]
	assert _escape_comments(result) == []
	assert result["release_dispatches"] == []


def test_untrusted_marker_neither_forces_nor_blocks() -> None:
	forged = _untrusted(f"{ESCAPE_MARKER}\nforged\n")
	result = _escape_run(_state(crashes=2), extra_comments=[forged])
	assert "reason=already_released" not in result["stdout"]
	assert "PROMOTE_CYCLE_INFRA_CRASH_COUNT tracking_issue=192 crashes=2 limit=3" in result["stdout"]
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "dispatched"


def test_limit_zero_turns_the_escape_off() -> None:
	result = _escape_run(_state(crashes=5), env_overrides={"PROMOTE_CYCLE_INFRA_CRASH_LIMIT": "0"})
	assert "PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=disabled" in result["stdout"]
	assert "PROMOTE_CYCLE_INFRA_CRASH_SCAN" not in result["stdout"]
	assert "PROMOTE_CYCLE_PIN_RELEASED reason=infra_crash_limit" not in result["stdout"]
	assert result.get("deleted_tags", []) == []


def test_limit_above_the_ledger_size_falls_back_to_three() -> None:
	result = _escape_run(_state(crashes=3), env_overrides={"PROMOTE_CYCLE_INFRA_CRASH_LIMIT": "500"})
	assert "PROMOTE_CYCLE_INFRA_CRASH_LIMIT is above 200" in result["stdout"]
	assert "PROMOTE_CYCLE_INFRA_CRASH_COUNT tracking_issue=192 crashes=3 limit=3" in result["stdout"]
	assert "PROMOTE_CYCLE_PIN_RELEASED reason=infra_crash_limit" in result["stdout"]


def test_promotion_already_decided_never_trips() -> None:
	# The gate already left `pending` (here: promoted); the escape must not
	# delete the tag or claim the candidate will not be promoted.
	state = _state(crashes=3)
	state["comprehensive_promotion"] = {"status": "promoted", "promote_sha": PROMOTE_SHA}
	result = _escape_run(state)
	assert "PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=promotion_started tracking_issue=192 status=promoted" in result["stdout"]
	assert "PROMOTE_CYCLE_PIN_RELEASED reason=infra_crash_limit" not in result["stdout"]
	assert PIN_TAG not in result.get("deleted_tags", [])
	assert _escape_comments(result) == []


def test_another_cycles_tag_is_never_deleted_by_the_escape() -> None:
	result = _escape_run(_state(crashes=3), pin_tag_commit=OTHER_CYCLE_SHA)
	assert f"PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=tag_not_this_cycle tracking_issue=192 candidate={OTHER_CYCLE_SHA}" in result["stdout"]
	assert "PROMOTE_CYCLE_PIN_RELEASED reason=infra_crash_limit" not in result["stdout"]
	assert _escape_comments(result) == []


def test_tag_without_frozen_at_is_skipped() -> None:
	result = _escape_run(_state(crashes=3), frozen_message="no timestamp here")
	assert "reason=frozen_at_unknown" in result["stdout"]
	assert _escape_comments(result) == []


def test_crashes_before_the_freeze_do_not_count() -> None:
	state = _state(crashes=3)
	for run in state["promote_cycle_infra_crash"]["runs"]:
		run["created_at"] = "2026-12-03T10:00:00Z"
	result = _escape_run(state)
	assert "PROMOTE_CYCLE_INFRA_CRASH_COUNT tracking_issue=192 crashes=0 limit=3" in result["stdout"]
	assert _escape_comments(result) == []


def test_unpinned_or_unlabelled_cycle_is_a_no_op() -> None:
	state = _state(crashes=3)
	result = _run_poller(
		state=state,
		enable_validation="false",
		max_validate_cycles="3",
		tracking_labels=[],
		tracking_comments=[_trusted(_marker("verifying", pinned="true", smoke_sha=PROMOTE_SHA, promote_sha=PROMOTE_SHA))],
		issue_labels={10: ["ai:merged"]},
		prs=[_open_final_pr()],
		existing_branches=["main", "orchestrator/project-192"],
	)
	assert "PROMOTE_CYCLE_" not in result["stdout"]


def test_poller_wiring_and_defaults() -> None:
	poller = (ROOT / "scripts/orchestrate_poll_process.sh").read_text(encoding="utf-8")
	assert 'PROMOTE_CYCLE_INFRA_CRASH_LIMIT="${PROMOTE_CYCLE_INFRA_CRASH_LIMIT:-3}"' in poller
	assert "promote_cycle_infra_crash_escape || true" in poller
	# The rerun pass keeps its own fresh listing (its newest-run guard needs it).
	assert "REVIEW_RUNNER_LOST_LISTING_FILE" not in poller
	assert "--listing-out" not in poller
	assert "promote_cycle_infra_crash_fold_final_ci \"${final_red_pr}\" || true" in poller
	assert '--final-branch "${pcic_final_branch}"' in poller
	workflow = (ROOT / ".github/workflows/orchestrate_poll.yml").read_text(encoding="utf-8")
	assert workflow.count("PROMOTE_CYCLE_INFRA_CRASH_LIMIT: ${{ vars.PROMOTE_CYCLE_INFRA_CRASH_LIMIT || '3' }}") == 2


# --- ci_cancelled_rerun.py infra-crash-scan ------------------------------------

REPO = "shubhodeep1/coding-workflows"
SHA = "a" * 40
HOSTED_LOST = "The hosted runner lost communication with the server. Anything in your workflow can cause this error."
SHUTDOWN = "The runner has received a shutdown signal. This can happen when the runner service is stopped."


def review_run(run_id: int, *, number: int = 10707, branch: str | None = "ai/issue-10", event: str = "pull_request",
		conclusion: str = "failure", attempt: int = 1, created: str = CRASH_TIMES[0], title: str | None = None,
		dispatch_branch: str = "main") -> dict:
	return {
		"id": run_id, "event": event, "status": "completed", "conclusion": conclusion, "run_attempt": attempt,
		"created_at": created, "head_sha": SHA if event == "pull_request" else "d" * 40,
		"head_branch": branch if event == "pull_request" else dispatch_branch,
		"pull_requests": [{"number": number, "head": {"sha": SHA}}] if event == "pull_request" else [],
		"display_title": title if title is not None else ("Fix" if event == "pull_request" else f"Internal: AI Review & Autofix [pr:{number}]"),
	}


def job(job_id: int, conclusion: str = "failure") -> dict:
	return {"id": job_id, "name": "review / codex-agent", "status": "completed", "conclusion": conclusion, "steps": [],
		"check_run_url": f"https://api.github.com/repos/{REPO}/check-runs/{job_id}"}


def failure(message: str) -> dict:
	return {"message": message, "annotation_level": "failure"}


class FakeGh:
	def __init__(self, runs=None, jobs=None, annotations=None, prs=None, listing_error=False, logs=None):
		self.runs = runs or {}
		self.logs = logs or {}
		self.jobs = jobs or {}
		self.annotations = annotations or {}
		self.prs = prs or {}
		self.listing_error = listing_error
		self.calls: list[list[str]] = []

	@staticmethod
	def answer(argv, stdout="", returncode=0, stderr=""):
		return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr=stderr)

	def __call__(self, argv, **kwargs):
		self.calls.append(list(argv))
		endpoint = next(part for part in argv if part.startswith("repos/"))
		listing = re.fullmatch(rf"repos/{REPO}/actions/workflows/([^/]+)/runs", endpoint)
		if listing:
			if self.listing_error:
				return self.answer(argv, returncode=1, stderr="gh: Server Error (HTTP 502)")
			runs = self.runs.get(listing[1])
			if runs is None:
				return self.answer(argv, returncode=1, stderr="gh: Not Found (HTTP 404)")
			return self.answer(argv, json.dumps({"total_count": len(runs), "workflow_runs": runs}))
		jobs = re.fullmatch(rf"repos/{REPO}/actions/runs/([0-9]+)/attempts/([0-9]+)/jobs", endpoint)
		if jobs:
			listed = self.jobs.get((int(jobs[1]), int(jobs[2])), [])
			return self.answer(argv, json.dumps({"total_count": len(listed), "jobs": listed}))
		log = re.fullmatch(rf"repos/{REPO}/actions/jobs/([0-9]+)/logs", endpoint)
		if log:
			text = self.logs.get(int(log[1]))
			if text is None:
				return self.answer(argv, returncode=1, stderr=b"gh: Not Found (HTTP 404)")
			# The log is streamed to the caller's file (bounded memory).
			kwargs["stdout"].write(text.encode("utf-8"))
			return self.answer(argv, stdout=None, stderr=b"")
		annotations = re.fullmatch(rf"repos/{REPO}/check-runs/([0-9]+)/annotations", endpoint)
		if annotations:
			return self.answer(argv, json.dumps(self.annotations.get(int(annotations[1]), [])))
		pull = re.fullmatch(rf"repos/{REPO}/pulls/([0-9]+)", endpoint)
		if pull:
			ref = self.prs.get(int(pull[1]))
			if ref is None:
				return self.answer(argv, returncode=1, stderr="HTTP 404")
			return self.answer(argv, json.dumps({"state": "open", "draft": False, "title": "t", "body": "",
				"head": {"sha": SHA, "ref": ref}}))
		if endpoint == f"repos/{REPO}":
			return self.answer(argv, "main\n")
		raise AssertionError(f"unexpected call {argv}")


def scan(fake: FakeGh, *, issues=frozenset({10}), final_pr: int = 0, known=frozenset(), pr_issue=None,
		final_branch: str = "") -> dict:
	with mock.patch.object(HELPER.subprocess, "run", fake):
		return HELPER.infra_crash_scan(REPO, FROZEN_ISO, set(issues), final_pr, set(known), dict(pr_issue or {}),
			final_branch)


def test_runner_lost_and_memory_limit_runs_count_and_genuine_is_checked() -> None:
	fake = FakeGh(
		runs={"internal-review.yml": [review_run(1), review_run(2, created=CRASH_TIMES[1]), review_run(3, created=CRASH_TIMES[2])]},
		jobs={(1, 1): [job(11)], (2, 1): [job(21)], (3, 1): [job(31)]},
		annotations={
			11: [failure(HOSTED_LOST)],
			# The reviewer writes failure_class=memory_limit only into its log
			# (scripts/review_run_reviewers.sh reviewer_attempt_result_line);
			# the step itself was killed by a signal.
			21: [failure("Process completed with exit code 137.")],
			# An ordinary test failure: a failed step's exit-code annotation.
			31: [failure("Process completed with exit code 1.")],
		},
		logs={
			21: "2026-12-05T11:48:00Z REVIEWER_ATTEMPT_RESULT pass=2 slot=opencode attempt=1 model=m exit_code=137 "
				"duration_secs=900 wd_reason=memory_limit stall_state=none failure_class=memory_limit output_bytes=0\n",
			31: "2026-12-05T12:59:00Z FAILED tests/test_x.py::test_y - AssertionError\n",
		},
	)
	result = scan(fake)
	assert result["outcome"] == "ok"
	assert sorted((crash["run_id"], crash["kind"], crash["issue"]) for crash in result["crashes"]) == [(1, "runner_lost", 10), (2, "memory_limit", 10)]
	assert result["checked"] == ["3:1"]
	# Runner-loss jobs need no log read. An exit code 1 review job's log is read
	# for the panel's memory-cap failure; without it the job stays genuine.
	assert not any("/actions/jobs/11/logs" in " ".join(call) for call in fake.calls)


def test_memory_limit_line_in_an_ordinary_failure_does_not_count() -> None:
	# The memory cap kills one reviewer and the panel continues; a job that then
	# failed for an ordinary reason (exit code 1) is not an infrastructure crash.
	memory_line = ("REVIEWER_ATTEMPT_RESULT pass=2 slot=opencode attempt=1 model=m exit_code=137 "
		"wd_reason=memory_limit failure_class=memory_limit output_bytes=0\n")
	fake = FakeGh(runs={"internal-review.yml": [review_run(1), review_run(2)]},
		jobs={(1, 1): [job(11)], (2, 1): [job(21), job(22)]},
		annotations={11: [failure("Process completed with exit code 1.")],
			21: [failure(HOSTED_LOST)], 22: [failure("Process completed with exit code 2.")]},
		logs={11: memory_line, 22: memory_line})
	result = scan(fake)
	assert result["crashes"] == []
	assert sorted(result["checked"]) == ["1:1", "2:1"]
	# Exit code 1 reads the log (no panel failure line there); exit code 2 never does.
	assert not any("/actions/jobs/22/logs" in " ".join(call) for call in fake.calls)


PANEL_FAILED = "2026-12-05T11:50:00Z All reviewers failed.\n"


def _attempt(slot: str, attempt: int, failure_class: str) -> str:
	return (f"2026-12-05T11:48:00Z REVIEWER_ATTEMPT_RESULT pass=review slot={slot} attempt={attempt} model=m "
		f"exit_code=147 duration_secs=900 wd_reason=memory_limit stall_state=none failure_class={failure_class} output_bytes=0\n")


def test_panel_exit_one_with_every_slot_memory_capped_counts() -> None:
	# The real #10660 path: the watchdog kills each reviewer (exit 147), the
	# panel prints "All reviewers failed." and the review step exits 1.
	log = (_attempt("opencode", 1, "rate_limit") + "\x1b[31m" + _attempt("opencode", 2, "memory_limit")
		+ _attempt("codex", 1, "memory_limit") + PANEL_FAILED)
	fake = FakeGh(runs={"internal-review.yml": [review_run(1)]}, jobs={(1, 1): [job(11)]},
		annotations={11: [failure("Process completed with exit code 1.")]}, logs={11: log})
	result = scan(fake)
	assert [(crash["run_id"], crash["kind"]) for crash in result["crashes"]] == [(1, "memory_limit")]
	log_calls = [call for call in fake.calls if "/actions/jobs/11/logs" in " ".join(call)]
	assert log_calls and "--allow-escape-sequences" in log_calls[0]


def test_panel_exit_one_with_another_failure_class_is_genuine() -> None:
	for log in (_attempt("opencode", 1, "memory_limit") + _attempt("codex", 1, "timeout") + PANEL_FAILED,
			_attempt("opencode", 1, "memory_limit") + _attempt("codex", 1, "memory_limit")):
		fake = FakeGh(runs={"internal-review.yml": [review_run(1)]}, jobs={(1, 1): [job(11)]},
			annotations={11: [failure("Process completed with exit code 1.")]}, logs={11: log})
		result = scan(fake)
		assert result["crashes"] == [] and result["checked"] == ["1:1"]


def _panel_scan(log: str) -> dict:
	fake = FakeGh(runs={"internal-review.yml": [review_run(1)]}, jobs={(1, 1): [job(11)]},
		annotations={11: [failure("Process completed with exit code 1.")]}, logs={11: log})
	return scan(fake)


def test_panel_exit_one_ignores_a_successful_pass_one() -> None:
	# Two-pass mode: pass 1 succeeded, then every pass-2 (`review`) reviewer hit
	# the memory cap. Only the deciding pass counts.
	log = (_attempt("opencode", 1, "ok").replace("pass=review", "pass=pass1")
		+ _attempt("opencode", 1, "memory_limit") + _attempt("codex", 1, "memory_limit") + PANEL_FAILED)
	result = _panel_scan(log)
	assert [(crash["run_id"], crash["kind"]) for crash in result["crashes"]] == [(1, "memory_limit")]


def test_panel_exit_one_with_a_failed_pool_slot_is_genuine() -> None:
	# A Claude-pool / ChatGPT slot logs no attempt-result line; its failed
	# REVIEWER_POOL status is an ordinary failure, so the job does not count.
	pool_failed = ("2026-12-05T11:49:00Z REVIEWER_POOL: slot=anthropic/claude-sonnet-5.5 pass=review "
		"status=failed model=m attempts=1 reason=empty_prompt\n")
	result = _panel_scan(_attempt("opencode", 1, "memory_limit") + pool_failed + PANEL_FAILED)
	assert result["crashes"] == [] and result["checked"] == ["1:1"]
	# A skipped pool slot (pool unavailable) is not a failure.
	pool_skipped = pool_failed.replace("status=failed", "status=skipped_pool")
	result = _panel_scan(_attempt("opencode", 1, "memory_limit") + pool_skipped + PANEL_FAILED)
	assert [crash["kind"] for crash in result["crashes"]] == ["memory_limit"]


def test_panel_exit_one_with_a_budget_skipped_slot_is_genuine() -> None:
	# A slot skipped for its run budget logs no attempt-result line; the panel
	# counts it as a hard failure, so the job does not count.
	budget_skip = ("2026-12-05T11:49:00Z Reviewer slot codex (gpt-x) skipped \u2014 only 120s remain before "
		"the run deadline (need 300s minimum for attempt 1).\n")
	result = _panel_scan(_attempt("opencode", 1, "memory_limit") + budget_skip + PANEL_FAILED)
	assert result["crashes"] == [] and result["checked"] == ["1:1"]


def test_echoed_result_lines_are_not_parsed() -> None:
	# Reviewer stderr echoed with a "  | " prefix is untrusted text.
	echoed = "2026-12-05T11:48:00Z   | " + _attempt("codex", 1, "memory_limit").split("Z ", 1)[1]
	result = _panel_scan(_attempt("opencode", 1, "timeout") + echoed + "  | All reviewers failed.\n")
	assert result["crashes"] == [] and result["checked"] == ["1:1"]


def test_panel_exit_one_on_a_ci_run_is_genuine() -> None:
	fake = FakeGh(runs={"ci.yml": [review_run(5, event="workflow_dispatch", title="CI [pr:10707]", dispatch_branch="ai/issue-10")]},
		jobs={(5, 1): [job(51)]}, annotations={51: [failure("Process completed with exit code 1.")]},
		logs={51: _attempt("opencode", 1, "memory_limit") + PANEL_FAILED})
	result = scan(fake)
	assert result["crashes"] == [] and result["checked"] == ["5:1"]
	assert not any("/logs" in " ".join(call) for call in fake.calls)


def test_signal_exit_without_memory_line_is_genuine() -> None:
	fake = FakeGh(runs={"internal-review.yml": [review_run(1)]}, jobs={(1, 1): [job(11)]},
		annotations={11: [failure("Process completed with exit code 137.")]},
		logs={11: "2026-12-05T08:49:00Z something else\n"})
	result = scan(fake)
	assert result["crashes"] == [] and result["checked"] == ["1:1"]


def test_long_log_is_scanned_line_by_line() -> None:
	# A long log (here a line longer than the per-read limit) is still searched
	# to the end with bounded memory.
	filler = "x" * (HELPER.INFRA_CRASH_LOG_LINE_LIMIT * 3) + "\n"
	fake = FakeGh(runs={"internal-review.yml": [review_run(1)]}, jobs={(1, 1): [job(11)]},
		annotations={11: [failure("Process completed with exit code 137.")]},
		logs={11: filler + "REVIEWER_ATTEMPT_RESULT pass=2 slot=s failure_class=memory_limit\n"})
	result = scan(fake)
	assert [(crash["run_id"], crash["kind"]) for crash in result["crashes"]] == [(1, "memory_limit")]


def test_past_the_deadline_the_attempt_stays_unverified() -> None:
	fake = FakeGh(runs={"internal-review.yml": [review_run(1)]}, jobs={(1, 1): [job(11)]},
		annotations={11: [failure(HOSTED_LOST)]})
	with mock.patch.object(HELPER.subprocess, "run", fake):
		verdict = HELPER.classify_infra_crash(REPO, 1, 1, read_logs=True, deadline=HELPER.time.monotonic() - 1)
	assert verdict == "unverified"
	assert not any("/annotations" in " ".join(call) for call in fake.calls)


def test_latest_clean_attempt_and_too_many_failed_jobs_are_checked() -> None:
	many = [job(100 + index) for index in range(HELPER.MAX_FAILED_JOBS_CLASSIFIED + 1)]
	fake = FakeGh(runs={"internal-review.yml": [review_run(1), review_run(2)]},
		jobs={(1, 1): [job(11, conclusion="cancelled")], (2, 1): many})
	result = scan(fake)
	assert result["crashes"] == [] and sorted(result["checked"]) == ["1:1", "2:1"]


def test_crashed_attempt_whose_rerun_passed_still_counts() -> None:
	# 2026-12-05: one #10707 review crashed and its re-run passed at about 11:30.
	fake = FakeGh(runs={"internal-review.yml": [review_run(1, conclusion="success", attempt=2)]},
		jobs={(1, 1): [job(11)]}, annotations={11: [failure(HOSTED_LOST)]})
	result = scan(fake)
	assert [(crash["run_id"], crash["attempt"], crash["kind"]) for crash in result["crashes"]] == [(1, 1, "runner_lost")]
	assert not any("attempts/2/jobs" in " ".join(call) for call in fake.calls)


def test_clean_earlier_attempt_is_checked_once() -> None:
	fake = FakeGh(runs={"internal-review.yml": [review_run(1, conclusion="success", attempt=2)]},
		jobs={(1, 1): [job(11, conclusion="cancelled")]})
	result = scan(fake)
	assert result["crashes"] == [] and result["checked"] == ["1:1"]


def test_final_ci_runs_of_wave_prs_count() -> None:
	# ci.yml has no pull_request trigger: final CI is a dispatch on the PR's
	# head branch named `CI [pr:<n>]` (.github/workflows/ci.yml run-name).
	fake = FakeGh(runs={"ci.yml": [
		review_run(5, event="workflow_dispatch", title="CI [pr:10707]", dispatch_branch="ai/issue-10"),
		review_run(6, event="workflow_dispatch", title="CI [pr:10707] [sync-quick]", dispatch_branch="ai/issue-10"),
		# A dispatch on a branch that is not a wave branch never counts.
		review_run(7, event="workflow_dispatch", title="CI [pr:10800]", dispatch_branch="feature/x"),
		# A push run on main is not a PR's final CI.
		review_run(8, event="push", title=""),
	]}, jobs={(5, 1): [job(51)], (6, 1): [job(61)]},
		annotations={51: [failure(SHUTDOWN)], 61: [failure(HOSTED_LOST)]})
	result = scan(fake)
	assert sorted((crash["run_id"], crash["wrapper"], crash["pr"], crash["issue"]) for crash in result["crashes"]) \
		== [(5, "ci.yml", 10707, 10), (6, "ci.yml", 10707, 10)]
	# ci.yml runs never read job logs, and need no PR or repository read.
	assert not any("/logs" in " ".join(call) or "/pulls/" in " ".join(call) for call in fake.calls)
	assert not any(f"repos/{REPO}" in call for call in fake.calls)


def test_final_pr_ci_dispatch_counts_only_on_the_integration_branch() -> None:
	runs = [review_run(5, event="workflow_dispatch", title="CI [pr:360]", dispatch_branch="orchestrator/project-192"),
		review_run(6, event="workflow_dispatch", title="CI [pr:360]", dispatch_branch="someone/else")]
	fake = FakeGh(runs={"ci.yml": runs}, jobs={(5, 1): [job(51)], (6, 1): [job(61)]},
		annotations={51: [failure(SHUTDOWN)], 61: [failure(SHUTDOWN)]})
	result = scan(fake, final_pr=360, final_branch="orchestrator/project-192")
	assert [(crash["run_id"], crash["pr"], crash["issue"]) for crash in result["crashes"]] == [(5, 360, None)]
	assert scan(FakeGh(runs={"ci.yml": runs}), final_pr=360)["crashes"] == []


def test_ci_listing_failure_keeps_the_review_runs() -> None:
	fake = FakeGh(runs={"internal-review.yml": [review_run(1)]}, jobs={(1, 1): [job(11)]},
		annotations={11: [failure(HOSTED_LOST)]})
	original = fake.__call__

	def flaky(argv, **kwargs):
		if any("workflows/ci.yml/runs" in part for part in argv):
			return FakeGh.answer(argv, returncode=1, stderr="gh: Server Error (HTTP 502)")
		return original(argv, **kwargs)

	with mock.patch.object(HELPER.subprocess, "run", flaky):
		result = HELPER.infra_crash_scan(REPO, FROZEN_ISO, {10}, 0, set(), {})
	assert result["outcome"] == "ok" and result["truncated"] is True
	assert [crash["run_id"] for crash in result["crashes"]] == [1]


def test_branch_with_a_longer_name_is_not_a_wave_branch() -> None:
	assert HELPER.infra_crash_branch_issue("ai/issue-10x", {10}) is None
	assert HELPER.infra_crash_branch_issue("ai/issue-10_y", {10}) is None
	assert HELPER.infra_crash_branch_issue("ai/issue-10-retry", {10}) == 10


def test_shutdown_with_cancel_companion_counts_but_mixed_failure_does_not() -> None:
	fake = FakeGh(
		runs={"internal-review.yml": [review_run(1), review_run(2)]},
		jobs={(1, 1): [job(11)], (2, 1): [job(21)]},
		annotations={11: [failure(SHUTDOWN), failure("The operation was canceled.")],
			21: [failure(SHUTDOWN), failure("AssertionError: boom")]},
	)
	result = scan(fake)
	assert [crash["run_id"] for crash in result["crashes"]] == [1]
	assert result["checked"] == ["2:1"]


def test_attempt_two_is_classified_on_its_own_attempt() -> None:
	fake = FakeGh(runs={"internal-review.yml": [review_run(1, attempt=2)]}, jobs={(1, 2): [job(12)]},
		annotations={12: [failure(HOSTED_LOST)]})
	result = scan(fake, known={"1:1"})
	assert [(crash["run_id"], crash["attempt"]) for crash in result["crashes"]] == [(1, 2)]
	assert any("attempts/2/jobs" in " ".join(call) for call in fake.calls)


def test_known_runs_old_runs_and_non_wave_branches_cost_nothing() -> None:
	fake = FakeGh(runs={"internal-review.yml": [
		review_run(1),
		review_run(2, created="2026-12-03T10:00:00Z"),
		review_run(3, branch="feature/unrelated", number=500),
		review_run(4, conclusion="success"),
	]})
	result = scan(fake, known={"1:1"})
	assert result == {"outcome": "ok", "crashes": [], "checked": [], "pr_issue": {}, "truncated": False}
	assert not any("/jobs" in " ".join(call) or "/pulls/" in " ".join(call) for call in fake.calls)


def test_dispatched_run_maps_through_pr_issue_or_one_pr_read() -> None:
	dispatched = [review_run(1, event="workflow_dispatch", number=10707), review_run(2, event="workflow_dispatch", number=10800)]
	fake = FakeGh(runs={"internal-review.yml": dispatched}, jobs={(1, 1): [job(11)], (2, 1): [job(21)]},
		annotations={11: [failure(HOSTED_LOST)], 21: [failure(HOSTED_LOST)]}, prs={10800: "unrelated-branch"})
	with mock.patch.dict(HELPER.os.environ, {"REVIEW_RUNNER_LOST_DEFAULT_BRANCH": "main"}):
		result = scan(fake, pr_issue={"10707": 10})
	assert [(crash["run_id"], crash["pr"], crash["issue"]) for crash in result["crashes"]] == [(1, 10707, 10)]
	assert result["pr_issue"] == {"10707": 10, "10800": 0}
	assert sum("/pulls/" in " ".join(call) for call in fake.calls) == 1


def test_final_pr_runs_count_with_no_issue() -> None:
	fake = FakeGh(runs={"internal-review.yml": [review_run(1, branch="orchestrator/project-192", number=360)]},
		jobs={(1, 1): [job(11)]}, annotations={11: [failure(HOSTED_LOST)]})
	result = scan(fake, final_pr=360)
	assert [(crash["pr"], crash["issue"]) for crash in result["crashes"]] == [(360, None)]


def test_unverified_runs_are_retried_and_the_tick_cap_holds() -> None:
	runs = [review_run(index, created=f"2026-12-05T0{index}:00:00Z") for index in range(1, 8)]
	fake = FakeGh(runs={"internal-review.yml": runs},
		jobs={(index, 1): [job(index * 10)] for index in range(2, 8)},
		annotations={index * 10: [failure(HOSTED_LOST)] for index in range(2, 8)})
	result = scan(fake)
	# Newest first: only five runs are read, so the oldest ones (2 and 1, which
	# has no annotation and stays unverified) wait for the next tick.
	assert [crash["run_id"] for crash in result["crashes"]] == [7, 6, 5, 4, 3]
	assert result["checked"] == []
	assert sum("/jobs" in " ".join(call) for call in fake.calls) == HELPER.MAX_FAILURE_CLASSIFICATIONS_PER_TICK


def test_listing_failure_is_reported_and_nothing_counts() -> None:
	result = scan(FakeGh(listing_error=True))
	assert result["outcome"] == "listing_unavailable" and result["crashes"] == []


def test_cli_prints_one_json_line_and_rejects_bad_input(tmp_path) -> None:
	known = tmp_path / "known.json"
	known.write_text(json.dumps({"keys": ["1:1"], "pr_issue": {}}), encoding="utf-8")
	fake = FakeGh(runs={"internal-review.yml": [review_run(1)]})
	out = io.StringIO()
	with mock.patch.object(HELPER.subprocess, "run", fake), contextlib.redirect_stdout(out):
		HELPER.infra_crash_scan_cli(["--repo", REPO, "--since", FROZEN_ISO, "--issues", "10", "--final-pr", "0",
			"--known-file", str(known)])
	lines = out.getvalue().splitlines()
	assert len(lines) == 1 and json.loads(lines[0])["outcome"] == "ok"
	for bad in (["--repo", REPO, "--since", FROZEN_ISO, "--listing-out", "x"], ["--repo", "bad repo", "--since", FROZEN_ISO], ["--repo", REPO, "--since", "yesterday"],
			["--repo", REPO, "--since", FROZEN_ISO, "--final-branch", "a b;rm"],
			["--repo", REPO, "--since", FROZEN_ISO, "--issues", "1;rm"]):
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			HELPER.infra_crash_scan_cli(bad)
		assert json.loads(out.getvalue())["outcome"] == "invalid_args"


# --- the follower's copy of the escape (issue #10753) ---------------------------


def _count_and_release(stdout: str, prefix: str) -> tuple[tuple[int, int] | None, bool]:
	match = re.search(rf"PROMOTE_CYCLE_INFRA_CRASH_COUNT {prefix}tracking_issue=192 crashes=([0-9]+) limit=([0-9]+)", stdout)
	count = (int(match.group(1)), int(match.group(2))) if match else None
	return count, "PROMOTE_CYCLE_PIN_RELEASED reason=infra_crash_limit" in stdout


def test_poller_and_follower_agree_on_count_and_limit() -> None:
	# The poller runs the frozen candidate during a freeze, so the follower
	# (scripts/promote_candidate_follow.sh, run from main) applies the same
	# escape. Same ledger, same freeze, same candidate and main: the two must
	# report the same count and limit and take the same release decision.
	from tests.test_promote_candidate_follow import run_crash_cycle

	early = _state(crashes=3)
	for run in early["promote_cycle_infra_crash"]["runs"][:2]:
		run["created_at"] = "2026-12-03T10:00:00Z"
	cases = [(_state(crashes=3), limit) for limit in ("0", "2", "3", "x", "201")]
	cases += [(_state(crashes=2), "3"), (early, "3")]
	for state, limit in cases:
		poller = _escape_run(json.loads(json.dumps(state)), env_overrides={"PROMOTE_CYCLE_INFRA_CRASH_LIMIT": limit})
		follower = run_crash_cycle(state=json.loads(json.dumps(state)), frozen_at=FROZEN_AT, now=FROZEN_AT + 86_400,
			candidate=PROMOTE_SHA, main_sha=MAIN_SHA, env={"PROMOTE_CYCLE_INFRA_CRASH_LIMIT": limit})
		poller_view = _count_and_release(poller["stdout"], "")
		follower_view = _count_and_release(follower["result"].stdout, "source=follower ")
		assert poller_view == follower_view, (limit, poller_view, follower_view)
		if limit == "0":
			assert poller_view == (None, False)
			assert "PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=disabled source=follower" in follower["result"].stdout
		if follower_view[1]:
			assert follower["line"].startswith("PROMOTE_CANDIDATE_FOLLOW outcome=crash_limit_released ")
		else:
			assert follower["line"] == "PROMOTE_CANDIDATE_FOLLOW outcome=frozen age_secs=86400 protected=true"
	# Both read the limit's default from their own script (§8).
	follower_text = (ROOT / "scripts/promote_candidate_follow.sh").read_text(encoding="utf-8")
	assert "FOLLOW_DEFAULT_INFRA_CRASH_LIMIT=3" in follower_text
	assert "<!-- promote-cycle-infra-crash-escape -->" in follower_text


def test_scan_max_reads_flag_default_matches_tick_cap(tmp_path) -> None:
	import inspect

	assert inspect.signature(HELPER.infra_crash_scan).parameters["max_reads"].default == HELPER.MAX_FAILURE_CLASSIFICATIONS_PER_TICK == 5
	known = tmp_path / "known.json"
	known.write_text(json.dumps({"keys": [], "pr_issue": {}}), encoding="utf-8")

	def fake() -> FakeGh:
		runs = [review_run(index, created=f"2026-12-05T0{index}:00:00Z") for index in range(1, 8)]
		return FakeGh(runs={"internal-review.yml": runs}, jobs={(index, 1): [job(index * 10)] for index in range(1, 8)},
			annotations={index * 10: [failure(HOSTED_LOST)] for index in range(1, 8)})

	def cli(extra: list[str]) -> dict:
		out = io.StringIO()
		with mock.patch.object(HELPER.subprocess, "run", fake()), contextlib.redirect_stdout(out):
			HELPER.infra_crash_scan_cli(["--repo", REPO, "--since", FROZEN_ISO, "--issues", "10", "--known-file", str(known)] + extra)
		return json.loads(out.getvalue())

	assert len(cli([])["crashes"]) == HELPER.MAX_FAILURE_CLASSIFICATIONS_PER_TICK
	assert len(cli(["--max-reads", "30"])["crashes"]) == 7
	assert len(cli(["--max-reads", "2"])["crashes"]) == 2
	for bad in ("0", "51", "99", "abc", "", "05"):
		assert cli(["--max-reads", bad])["outcome"] == "invalid_args", bad
