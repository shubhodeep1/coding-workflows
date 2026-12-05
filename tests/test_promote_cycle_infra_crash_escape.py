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
import time
from datetime import datetime, timedelta, timezone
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
	assert 'REVIEW_RUNNER_LOST_LISTING_FILE="${_rrl_listing_file}"' in poller
	assert "promote_cycle_infra_crash_fold_final_ci \"${final_red_pr}\" || true" in poller
	workflow = (ROOT / ".github/workflows/orchestrate_poll.yml").read_text(encoding="utf-8")
	assert workflow.count("PROMOTE_CYCLE_INFRA_CRASH_LIMIT: ${{ vars.PROMOTE_CYCLE_INFRA_CRASH_LIMIT || '3' }}") == 2


# --- ci_cancelled_rerun.py infra-crash-scan ------------------------------------

REPO = "shubhodeep1/coding-workflows"
SHA = "a" * 40
HOSTED_LOST = "The hosted runner lost communication with the server. Anything in your workflow can cause this error."
SHUTDOWN = "The runner has received a shutdown signal. This can happen when the runner service is stopped."


def review_run(run_id: int, *, number: int = 10707, branch: str | None = "ai/issue-10", event: str = "pull_request",
		conclusion: str = "failure", attempt: int = 1, created: str = CRASH_TIMES[0], title: str | None = None) -> dict:
	return {
		"id": run_id, "event": event, "status": "completed", "conclusion": conclusion, "run_attempt": attempt,
		"created_at": created, "head_sha": SHA if event == "pull_request" else "d" * 40,
		"head_branch": branch if event == "pull_request" else "main",
		"pull_requests": [{"number": number, "head": {"sha": SHA}}] if event == "pull_request" else [],
		"display_title": title if title is not None else ("Fix" if event == "pull_request" else f"Internal: AI Review & Autofix [pr:{number}]"),
	}


def job(job_id: int, conclusion: str = "failure") -> dict:
	return {"id": job_id, "name": "review / codex-agent", "status": "completed", "conclusion": conclusion, "steps": [],
		"check_run_url": f"https://api.github.com/repos/{REPO}/check-runs/{job_id}"}


def failure(message: str) -> dict:
	return {"message": message, "annotation_level": "failure"}


class FakeGh:
	def __init__(self, runs=None, jobs=None, annotations=None, prs=None, listing_error=False):
		self.runs = runs or {}
		self.jobs = jobs or {}
		self.annotations = annotations or {}
		self.prs = prs or {}
		self.listing_error = listing_error
		self.calls: list[list[str]] = []

	@staticmethod
	def answer(argv, stdout="", returncode=0, stderr=""):
		return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr=stderr)

	def __call__(self, argv, **_kwargs):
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


def scan(fake: FakeGh, *, issues=frozenset({10}), final_pr: int = 0, known=frozenset(), pr_issue=None, listing_out: str = "") -> dict:
	with mock.patch.object(HELPER.subprocess, "run", fake):
		return HELPER.infra_crash_scan(REPO, FROZEN_ISO, set(issues), final_pr, set(known), dict(pr_issue or {}), listing_out)


def test_runner_lost_and_memory_limit_runs_count_and_genuine_is_checked() -> None:
	fake = FakeGh(
		runs={"internal-review.yml": [review_run(1), review_run(2, created=CRASH_TIMES[1]), review_run(3, created=CRASH_TIMES[2])]},
		jobs={(1, 1): [job(11)], (2, 1): [job(21)], (3, 1): [job(31)]},
		annotations={
			11: [failure(HOSTED_LOST)],
			21: [failure("reviewer died failure_class=memory_limit"), failure("Process completed with exit code 137.")],
			# An ordinary test failure: a failed step's exit-code annotation.
			31: [failure("Process completed with exit code 1.")],
		},
	)
	result = scan(fake)
	assert result["outcome"] == "ok"
	assert [(crash["run_id"], crash["kind"], crash["issue"]) for crash in result["crashes"]] == [(1, "runner_lost", 10), (2, "memory_limit", 10)]
	assert result["checked"] == ["3:1"]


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
	# Run 1 has no annotation (unverified: left out); only five runs are read.
	assert [crash["run_id"] for crash in result["crashes"]] == [2, 3, 4, 5]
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
			"--known-file", str(known), "--listing-out", str(tmp_path / "listing.json")])
	lines = out.getvalue().splitlines()
	assert len(lines) == 1 and json.loads(lines[0])["outcome"] == "ok"
	listing = json.loads((tmp_path / "listing.json").read_text(encoding="utf-8"))
	assert listing["cutoff"] == FROZEN_ISO and [run["id"] for run in listing["runs"]] == [1]
	for bad in (["--repo", "bad repo", "--since", FROZEN_ISO], ["--repo", REPO, "--since", "yesterday"],
			["--repo", REPO, "--since", FROZEN_ISO, "--issues", "1;rm"]):
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			HELPER.infra_crash_scan_cli(bad)
		assert json.loads(out.getvalue())["outcome"] == "invalid_args"


def test_review_runner_lost_pass_reuses_a_fresh_listing(tmp_path) -> None:
	now = datetime(2026, 12, 5, 13, 0, tzinfo=timezone.utc)
	run = review_run(1, created="2026-12-05T12:59:00Z")
	run[HELPER.REVIEW_RUNNER_LOST_LISTED_KEY] = "internal-review.yml"
	listing = tmp_path / "listing.json"
	listing.write_text(json.dumps({"cutoff": FROZEN_ISO, "written_at": int(time.time()), "truncated": False, "runs": [run]}),
		encoding="utf-8")
	cutoff = now - timedelta(minutes=HELPER.REVIEW_RUNNER_LOST_LOOKBACK_MINUTES)
	with mock.patch.dict(HELPER.os.environ, {"REVIEW_RUNNER_LOST_LISTING_FILE": str(listing)}):
		reused = HELPER.review_runner_lost_reused_listing(cutoff)
		assert [item["id"] for item in reused] == [1]
		fake = FakeGh(runs={"internal-review.yml": []})
		out = io.StringIO()
		with mock.patch.object(HELPER.subprocess, "run", fake), contextlib.redirect_stdout(out):
			HELPER.review_runner_lost_process(REPO, True, True, now=now)
	assert not any("/actions/workflows/" in " ".join(call) for call in fake.calls)


def test_review_runner_lost_pass_lists_again_when_the_listing_is_unusable(tmp_path) -> None:
	cutoff = datetime(2026, 12, 5, 7, 0, tzinfo=timezone.utc)
	listing = tmp_path / "listing.json"
	for payload in ("not json",
			json.dumps({"cutoff": "2026-12-05T09:00:00Z", "written_at": int(time.time()), "truncated": False, "runs": []}),
			json.dumps({"cutoff": FROZEN_ISO, "written_at": int(time.time()), "truncated": True, "runs": []}),
			json.dumps({"cutoff": FROZEN_ISO, "written_at": 1, "truncated": False, "runs": []}),
			json.dumps({"cutoff": FROZEN_ISO, "written_at": int(time.time()), "truncated": False, "runs": [{"id": 1}]})):
		listing.write_text(payload, encoding="utf-8")
		with mock.patch.dict(HELPER.os.environ, {"REVIEW_RUNNER_LOST_LISTING_FILE": str(listing)}):
			assert HELPER.review_runner_lost_reused_listing(cutoff) is None
	with mock.patch.dict(HELPER.os.environ, {"REVIEW_RUNNER_LOST_LISTING_FILE": ""}):
		assert HELPER.review_runner_lost_reused_listing(cutoff) is None
