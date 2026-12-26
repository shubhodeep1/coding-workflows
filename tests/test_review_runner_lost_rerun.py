"""Review runs that lost their runner are re-run once by the poller (issue #10458).

`scripts/ci_cancelled_rerun.py review-runner-lost` lists the review wrappers'
recent runs, picks each PR's newest failed run, and re-runs its failed jobs
once when every failed job carries only runner-loss annotations.
"""

import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("ci_cancelled_rerun_review_lost", ROOT / "scripts/ci_cancelled_rerun.py")
assert SPEC and SPEC.loader
HELPER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HELPER)

REPO = "shubhodeep1/tele-funtoken-msg-scoring"
SHA = "a" * 40
OTHER_SHA = "b" * 40
NOW = datetime(2026, 12, 1, 7, 0, tzinfo=timezone.utc)
HOSTED_LOST = ("The hosted runner lost communication with the server. Anything in your workflow that terminates "
	"the runner process, starves it for CPU/Memory, or blocks its network access can cause this error.")
SELF_HOSTED_LOST = "The self-hosted runner: do-123 lost communication with the server."
# Issue #11893 (run 51477978830): the self-hosted form without a runner name.
SELF_HOSTED_LOST_UNNAMED = ("The self-hosted runner lost communication with the server. Verify the machine is running "
	"and has a healthy network connection.")
POLLER = ROOT / "scripts" / "orchestrate_poll_process.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "orchestrate_poll.yml"


def review_run(run_id=500, number=5958, sha=SHA, event="pull_request", status="completed", conclusion="failure",
		attempt=1, created="2026-12-01T05:31:00Z", title=None):
	return {
		"id": run_id, "event": event, "status": status, "conclusion": conclusion, "run_attempt": attempt,
		"created_at": created,
		"head_sha": sha if event == "pull_request" else "d" * 40,
		"pull_requests": [{"number": number, "head": {"sha": sha}}] if event == "pull_request" else [],
		"display_title": title if title is not None else ("Fix" if event == "pull_request" else f"AI Review [pr:{number}]"),
	}


def pr_payload(sha=SHA, state="open", draft=False, title="Validation fix-up", body=None):
	return {"state": state, "draft": draft, "head": {"sha": sha}, "title": title, "body": body}


def review_job(job_id=142, conclusion="failure", name="review / codex-agent"):
	return {"id": job_id, "name": name, "status": "completed", "conclusion": conclusion, "steps": [],
		"check_run_url": f"https://api.github.com/repos/{REPO}/check-runs/{job_id}"}


def failure(message):
	return {"message": message, "annotation_level": "failure"}


class FakeGh:
	"""Routes `gh api` argv to canned answers and records every call."""

	def __init__(self, runs=None, prs=None, jobs=None, annotations=None, missing=("internal-review.yml",),
			listing_error=(), post_status=201, jobs_error=False, default_branch="main", commit_dates=None):
		self.runs = runs or {}
		self.prs = prs or {}
		self.jobs = jobs or {}
		self.annotations = annotations or {}
		self.missing = missing
		self.listing_error = listing_error
		self.post_status = post_status
		self.jobs_error = jobs_error
		self.default_branch = default_branch
		self.commit_dates = commit_dates or {}
		self.calls = []

	@staticmethod
	def answer(argv, stdout="", returncode=0, stderr=""):
		return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr=stderr)

	def __call__(self, argv, **_kwargs):
		self.calls.append(list(argv))
		endpoint = next(part for part in argv if part.startswith("repos/"))
		listing = re.fullmatch(rf"repos/{REPO}/actions/workflows/([^/]+)/runs", endpoint)
		if listing:
			wrapper = listing[1]
			if wrapper in self.listing_error:
				return self.answer(argv, returncode=1, stderr="gh: Server Error (HTTP 502)")
			if wrapper in self.missing:
				return self.answer(argv, returncode=1, stderr="gh: Not Found (HTTP 404)")
			runs = self.runs.get(wrapper, [])
			page = int(next((part[len("page="):] for part in argv if part.startswith("page=")), "1"))
			return self.answer(argv, json.dumps({"total_count": len(runs),
				"workflow_runs": runs[(page - 1) * 100: page * 100]}))
		if endpoint == f"repos/{REPO}":
			if self.default_branch is None:
				return self.answer(argv, returncode=1, stderr="gh: Server Error (HTTP 502)")
			return self.answer(argv, self.default_branch + "\n")
		commit = re.fullmatch(rf"repos/{REPO}/git/commits/([0-9a-f]{{40}})", endpoint)
		if commit:
			# Default: the head commit predates the runs' created_at.
			return self.answer(argv, self.commit_dates.get(commit[1], "2026-12-01T05:00:00Z") + "\n")
		pull = re.fullmatch(rf"repos/{REPO}/pulls/([0-9]+)", endpoint)
		if pull:
			return self.answer(argv, json.dumps(self.prs.get(int(pull[1]), pr_payload())))
		jobs = re.fullmatch(rf"repos/{REPO}/actions/runs/([0-9]+)/attempts/1/jobs", endpoint)
		if jobs:
			if self.jobs_error:
				return self.answer(argv, returncode=1, stderr="gh: boom")
			items = self.jobs.get(int(jobs[1]), [review_job()])
			return self.answer(argv, json.dumps({"total_count": len(items), "jobs": items}))
		notes = re.fullmatch(rf"repos/{REPO}/check-runs/([0-9]+)/annotations", endpoint)
		if notes:
			return self.answer(argv, json.dumps(self.annotations.get(int(notes[1]), [failure(HOSTED_LOST)])))
		if re.fullmatch(rf"repos/{REPO}/actions/runs/[0-9]+/rerun-failed-jobs", endpoint):
			return self.answer(argv, f"HTTP/2.0 {self.post_status} Created\r\n\r\n{{}}")
		raise AssertionError(f"unexpected call {argv}")

	def posts(self):
		return [call for call in self.calls if call[-1].endswith("/rerun-failed-jobs")]

	def non_listing_calls(self):
		return [call for call in self.calls if not any(part.endswith("/runs") and "/workflows/" in part for part in call)]


def exercise(fake, enabled=True, dry_run=False, env=None):
	output = io.StringIO()
	environment = {"REVIEW_RUNNER_LOST_SKIP_PRS_FILE": "", "REVIEW_RUNNER_LOST_DEFAULT_BRANCH": ""}
	environment.update(env or {})
	with mock.patch.object(HELPER.subprocess, "run", side_effect=fake), contextlib.redirect_stdout(output), \
			mock.patch.dict(os.environ, environment):
		HELPER.review_runner_lost_process(REPO, enabled, dry_run, now=NOW)
	return output.getvalue().splitlines()


def test_hosted_runner_lost_review_run_is_rerun_once():
	fake = FakeGh(runs={"ai-review.yml": [review_run()]})
	lines = exercise(fake)
	assert lines == [f"REVIEW_RUNNER_LOST_RERUN pr=5958 head={SHA} run=500 outcome=rerun reason=runner_lost"]
	assert len(fake.posts()) == 1 and fake.posts()[0][-1] == f"repos/{REPO}/actions/runs/500/rerun-failed-jobs"
	assert "POST" in fake.posts()[0]
	# The listing is bounded to recent runs.
	listing = fake.calls[0]
	assert "created=>=2026-12-01T01:00:00Z" in listing and "per_page=100" in listing


def test_self_hosted_wording_with_cancel_companion_is_rerun():
	fake = FakeGh(runs={"ai-review.yml": [review_run()]},
		annotations={142: [failure(SELF_HOSTED_LOST), failure("The operation was canceled.")]})
	lines = exercise(fake)
	assert lines[-1].endswith("outcome=rerun reason=runner_lost")
	assert len(fake.posts()) == 1


def test_unnamed_self_hosted_wording_is_rerun():
	fake = FakeGh(runs={"ai-review.yml": [review_run()]}, annotations={142: [failure(SELF_HOSTED_LOST_UNNAMED)]})
	assert exercise(fake) == [f"REVIEW_RUNNER_LOST_RERUN pr=5958 head={SHA} run=500 outcome=rerun reason=runner_lost"]
	assert len(fake.posts()) == 1
	# The same words in the middle of a line are refused.
	fake = FakeGh(runs={"ai-review.yml": [review_run()]},
		annotations={142: [failure("step said: " + SELF_HOSTED_LOST_UNNAMED)]})
	assert exercise(fake) == [f"REVIEW_RUNNER_LOST_RERUN pr=5958 head={SHA} run=500 outcome=skipped reason=not_runner_lost"]
	assert not fake.posts()


def test_runner_loss_mixed_with_real_failure_is_not_rerun():
	fake = FakeGh(runs={"ai-review.yml": [review_run()]},
		annotations={142: [failure(HOSTED_LOST), failure("Process completed with exit code 1.")]})
	lines = exercise(fake)
	assert lines == [f"REVIEW_RUNNER_LOST_RERUN pr=5958 head={SHA} run=500 outcome=skipped reason=not_runner_lost"]
	assert not fake.posts()


def test_second_failed_job_with_real_failure_is_not_rerun():
	fake = FakeGh(runs={"ai-review.yml": [review_run()]},
		jobs={500: [review_job(142), review_job(143, name="review / summary")]},
		annotations={142: [failure(HOSTED_LOST)], 143: [failure("Process completed with exit code 1.")]})
	assert exercise(fake)[-1].endswith("reason=not_runner_lost")
	assert not fake.posts()


def test_newer_review_run_blocks_the_older_failed_one():
	older = review_run(run_id=500)
	newer = review_run(run_id=501, status="in_progress", conclusion=None, created="2026-12-01T06:40:00Z")
	fake = FakeGh(runs={"ai-review.yml": [newer, older]})
	lines = exercise(fake)
	assert lines == [f"REVIEW_RUNNER_LOST_RERUN pr=5958 head={SHA} run=500 outcome=skipped reason=newer_review_run"]
	assert not fake.non_listing_calls()


def test_retried_run_and_retried_same_head_sibling_block():
	fake = FakeGh(runs={"ai-review.yml": [review_run(attempt=2)]})
	assert exercise(fake)[-1].endswith("outcome=skipped reason=already_retried")
	assert not fake.non_listing_calls()
	sibling = review_run(run_id=499, attempt=2, conclusion="failure", created="2026-12-01T05:00:00Z")
	fake = FakeGh(runs={"ai-review.yml": [review_run(), sibling]})
	lines = exercise(fake)
	assert lines[0].endswith("run=500 outcome=skipped reason=already_retried")
	assert lines[1].endswith("run=499 outcome=skipped reason=newer_review_run")
	assert not fake.non_listing_calls()


def test_head_moved_skips():
	fake = FakeGh(runs={"ai-review.yml": [review_run()]}, prs={5958: pr_payload(sha=OTHER_SHA)})
	assert exercise(fake) == [f"REVIEW_RUNNER_LOST_RERUN pr=5958 head={SHA} run=500 outcome=skipped reason=head_moved"]
	assert not fake.posts()


def test_pr_guards():
	for payload, reason in (
		(pr_payload(state="closed"), "pr_closed"),
		(pr_payload(draft=True), "draft"),
		(pr_payload(title="[skip ai] hold"), "skip_ai"),
		(pr_payload(body="Holding.\n[skip ai]\n"), "skip_ai"),
	):
		fake = FakeGh(runs={"ai-review.yml": [review_run()]}, prs={5958: payload})
		assert exercise(fake)[-1].endswith(f"outcome=skipped reason={reason}"), reason
		assert not fake.posts()
		assert not [call for call in fake.calls if "/jobs" in call[-1] or "/annotations" in call[-1]]


def test_unavailable_pr_skips():
	fake = FakeGh(runs={"ai-review.yml": [review_run()]}, prs={5958: {"state": "open"}})
	assert exercise(fake)[-1].endswith("reason=pr_unavailable")
	assert not fake.posts()


def test_tick_cap_after_five_candidates():
	runs = [review_run(run_id=600 + index, number=100 + index, created=f"2026-12-01T05:{10 + index}:00Z")
		for index in range(HELPER.MAX_FAILURE_CLASSIFICATIONS_PER_TICK + 1)]
	fake = FakeGh(runs={"ai-review.yml": runs},
		jobs={600 + index: [review_job(700 + index)] for index in range(len(runs))},
		annotations={700 + index: [failure(HOSTED_LOST)] for index in range(len(runs))})
	lines = exercise(fake)
	assert sum("outcome=rerun" in line for line in lines) == HELPER.MAX_FAILURE_CLASSIFICATIONS_PER_TICK
	assert sum(line.endswith("reason=tick_cap") for line in lines) == 1
	# The oldest candidate is the one capped.
	assert [line for line in lines if line.endswith("reason=tick_cap")][0].startswith("REVIEW_RUNNER_LOST_RERUN pr=100 ")


def test_dry_run_reads_no_jobs_and_posts_nothing():
	fake = FakeGh(runs={"ai-review.yml": [review_run()]})
	assert exercise(fake, dry_run=True)[-1].endswith("outcome=skipped reason=dry_run")
	assert not [call for call in fake.calls if "/jobs" in call[-1] or call[-1].endswith("/rerun-failed-jobs")]


def test_refused_post_is_logged_without_fallback():
	fake = FakeGh(runs={"ai-review.yml": [review_run()]}, post_status=403)
	assert exercise(fake)[-1].endswith("outcome=skipped reason=rerun_refused")
	assert len(fake.posts()) == 1
	assert not [call for call in fake.calls if call[-1].endswith("/rerun")]


def test_unreadable_jobs_are_unverified():
	fake = FakeGh(runs={"ai-review.yml": [review_run()]}, jobs_error=True)
	assert exercise(fake)[-1].endswith("outcome=skipped reason=unverified")
	assert not fake.posts()


def listed(run, wrapper="ai-review.yml"):
	return dict(run, **{HELPER.REVIEW_RUNNER_LOST_LISTED_KEY: wrapper})


def test_dispatch_title_maps_to_its_pr():
	run = review_run(event="workflow_dispatch", number=5958)
	assert HELPER.review_run_pr(listed(run), "main") == 5958
	assert HELPER.review_run_pr(listed(review_run(event="workflow_dispatch",
		title="Internal: AI Review & Autofix [pr:12]"), "internal-review.yml"), "main") == 12
	assert HELPER.review_run_pr(listed(review_run(event="workflow_dispatch", title="AI Review [pr:12] [sync]")), "main") is None
	assert HELPER.review_run_pr(listed(review_run(event="schedule", title="AI Review")), "main") is None
	# Provenance (trusted_pr_named, issue #6629): the title must be its own
	# wrapper's, head_branch null/empty/default, and the default branch known.
	assert HELPER.review_run_pr(listed(review_run(event="workflow_dispatch",
		title="Internal: AI Review & Autofix [pr:12]")), "main") is None
	assert HELPER.review_run_pr(listed(dict(run, head_branch="main")), "main") == 5958
	assert HELPER.review_run_pr(listed(dict(run, head_branch="feature")), "main") is None
	assert HELPER.review_run_pr(listed(run), "") is None
	assert HELPER.review_run_pr(run, "main") is None
	# A dispatched run is re-run when the PR head commit predates the run.
	fake = FakeGh(runs={"ai-review.yml": [run]}, prs={5958: pr_payload(sha=OTHER_SHA)})
	assert exercise(fake) == [f"REVIEW_RUNNER_LOST_RERUN pr=5958 head={OTHER_SHA} run=500 outcome=rerun reason=runner_lost"]
	assert [call for call in fake.calls if call[-3] == f"repos/{REPO}/git/commits/{OTHER_SHA}"]


def test_dispatched_run_whose_head_moved_is_not_rerun():
	# rerun-failed-jobs keeps gate's attempt-1 review_checkout_sha, so a head
	# pushed after the dispatch would not be the head re-reviewed.
	run = review_run(event="workflow_dispatch")
	fake = FakeGh(runs={"ai-review.yml": [run]}, prs={5958: pr_payload(sha=OTHER_SHA)},
		commit_dates={OTHER_SHA: "2026-12-01T06:00:00Z"})
	assert exercise(fake) == [f"REVIEW_RUNNER_LOST_RERUN pr=5958 head={OTHER_SHA} run=500 outcome=skipped reason=head_moved"]
	assert not fake.posts()
	assert not [call for call in fake.calls if "/jobs" in call[-1]]


def test_dispatched_run_with_unreadable_head_commit_is_unproven():
	fake = FakeGh(runs={"ai-review.yml": [review_run(event="workflow_dispatch")]},
		commit_dates={SHA: "not-a-date"})
	assert exercise(fake)[-1].endswith("outcome=skipped reason=head_unproven")
	assert not fake.posts()


def test_dispatched_run_after_a_retried_same_head_pull_request_run_is_already_retried():
	sibling = review_run(run_id=499, attempt=2, conclusion="success", created="2026-12-01T05:00:00Z")
	fake = FakeGh(runs={"ai-review.yml": [review_run(event="workflow_dispatch"), sibling]})
	assert exercise(fake)[-1].endswith("run=500 outcome=skipped reason=already_retried")
	assert not fake.posts()


def test_dispatched_run_after_a_retried_same_head_dispatched_run_is_already_retried():
	# The stall ladder re-dispatches on the same head: an earlier dispatched
	# run created after the head commit and already re-run used the one re-run.
	older = review_run(run_id=499, event="workflow_dispatch", attempt=2, created="2026-12-01T05:10:00Z")
	fake = FakeGh(runs={"ai-review.yml": [review_run(event="workflow_dispatch"), older]})
	lines = exercise(fake)
	assert lines[0].endswith("run=500 outcome=skipped reason=already_retried")
	assert lines[1].endswith("run=499 outcome=skipped reason=newer_review_run")
	assert not fake.posts()
	# A re-run dispatched run from before the head commit was on another head.
	older = review_run(run_id=499, event="workflow_dispatch", attempt=2, created="2026-12-01T04:50:00Z")
	fake = FakeGh(runs={"ai-review.yml": [review_run(event="workflow_dispatch"), older]})
	assert exercise(fake)[0].endswith("run=500 outcome=rerun reason=runner_lost")
	assert len(fake.posts()) == 1


def test_retried_dispatched_sibling_with_a_pull_request_run_on_another_head_between_does_not_block():
	# A pull_request run on another head between the re-run dispatched run and
	# the candidate shows the head changed after that re-run.
	older = review_run(run_id=498, event="workflow_dispatch", attempt=2, created="2026-12-01T05:10:00Z")
	between = review_run(run_id=499, sha=OTHER_SHA, conclusion="success", created="2026-12-01T05:20:00Z")
	fake = FakeGh(runs={"ai-review.yml": [review_run(event="workflow_dispatch"), between, older]})
	assert exercise(fake)[0].endswith("run=500 outcome=rerun reason=runner_lost")
	assert len(fake.posts()) == 1


def test_pull_request_run_after_a_retried_same_head_dispatched_run_is_already_retried():
	# Issue #10458 once-per-head cap, other direction: a reopen on the same
	# head after a dispatched re-run must not earn the head a second re-run.
	older = review_run(run_id=499, event="workflow_dispatch", attempt=2, created="2026-12-01T05:10:00Z")
	fake = FakeGh(runs={"ai-review.yml": [review_run(), older]})
	lines = exercise(fake)
	assert lines[0] == f"REVIEW_RUNNER_LOST_RERUN pr=5958 head={SHA} run=500 outcome=skipped reason=already_retried"
	assert not fake.posts()
	assert [call for call in fake.calls if call[-3] == f"repos/{REPO}/git/commits/{SHA}"]
	# A dispatched re-run from before the head commit was on another head.
	older = review_run(run_id=499, event="workflow_dispatch", attempt=2, created="2026-12-01T04:50:00Z")
	fake = FakeGh(runs={"ai-review.yml": [review_run(), older]})
	assert exercise(fake)[0].endswith("run=500 outcome=rerun reason=runner_lost")
	assert len(fake.posts()) == 1
	# An unreadable head commit fails safe.
	older = review_run(run_id=499, event="workflow_dispatch", attempt=2, created="2026-12-01T05:10:00Z")
	fake = FakeGh(runs={"ai-review.yml": [review_run(), older]}, commit_dates={SHA: "not-a-date"})
	assert exercise(fake)[0].endswith("run=500 outcome=skipped reason=head_unproven")
	assert not fake.posts()
	# No re-run dispatched sibling: no commit read for a pull_request run.
	fake = FakeGh(runs={"ai-review.yml": [review_run()]})
	exercise(fake)
	assert not [call for call in fake.calls if "/git/commits/" in call[-3]]


def test_branch_copy_dispatch_is_ignored_and_does_not_hide_the_real_run():
	spoof = dict(review_run(run_id=777, event="workflow_dispatch", created="2026-12-01T06:50:00Z"), head_branch="evil")
	fake = FakeGh(runs={"ai-review.yml": [spoof, review_run()]})
	lines = exercise(fake)
	assert lines == [f"REVIEW_RUNNER_LOST_RERUN pr=5958 head={SHA} run=500 outcome=rerun reason=runner_lost"]
	assert [call[-1] for call in fake.posts()] == [f"repos/{REPO}/actions/runs/500/rerun-failed-jobs"]


def test_default_branch_unavailable_fails_closed():
	fake = FakeGh(runs={"ai-review.yml": [review_run(event="workflow_dispatch")]}, default_branch=None)
	assert exercise(fake) == [
		"REVIEW_RUNNER_LOST_RERUN pr=none head=none run=none outcome=skipped reason=default_branch_unavailable"]
	assert not fake.posts()
	# A default branch passed by the poller saves the repository read.
	fake = FakeGh(runs={"ai-review.yml": [review_run(event="workflow_dispatch")]}, default_branch=None)
	assert exercise(fake, env={"REVIEW_RUNNER_LOST_DEFAULT_BRANCH": "main"})[-1].endswith("outcome=rerun reason=runner_lost")
	assert not [call for call in fake.calls if call[-3:] == [f"repos/{REPO}", "--jq", ".default_branch"]]


def test_pr_dispatched_this_tick_is_skipped(tmp_path):
	tracker = tmp_path / "tracker"
	tracker.write_text("rb-judge:5958\n5958\n", encoding="utf-8")
	fake = FakeGh(runs={"ai-review.yml": [review_run()]})
	lines = exercise(fake, env={"REVIEW_RUNNER_LOST_SKIP_PRS_FILE": str(tracker)})
	assert lines == [f"REVIEW_RUNNER_LOST_RERUN pr=5958 head={SHA} run=500 outcome=skipped reason=dispatched_this_tick"]
	assert not fake.non_listing_calls()
	# Only plain PR numbers count.
	tracker.write_text("rb-judge:5958\n", encoding="utf-8")
	fake = FakeGh(runs={"ai-review.yml": [review_run()]})
	assert exercise(fake, env={"REVIEW_RUNNER_LOST_SKIP_PRS_FILE": str(tracker)})[-1].endswith("outcome=rerun reason=runner_lost")
	# An unreadable tracker fails closed.
	fake = FakeGh(runs={"ai-review.yml": [review_run()]})
	assert exercise(fake, env={"REVIEW_RUNNER_LOST_SKIP_PRS_FILE": str(tmp_path / "missing")}) == [
		"REVIEW_RUNNER_LOST_RERUN pr=none head=none run=none outcome=skipped reason=skip_list_unavailable"]
	assert not fake.non_listing_calls()


def test_pull_request_run_without_a_head_is_head_unbound():
	run = review_run()
	run["pull_requests"] = [{"number": 5958}]
	fake = FakeGh(runs={"ai-review.yml": [run]})
	assert exercise(fake) == ["REVIEW_RUNNER_LOST_RERUN pr=5958 head=none run=500 outcome=skipped reason=head_unbound"]
	assert not fake.posts()


def test_long_listing_is_paginated_and_truncation_logged():
	runs = [review_run(run_id=1000 + index, number=1 + index, conclusion="success",
		created="2026-12-01T05:00:00Z") for index in range(HELPER.REVIEW_RUNNER_LOST_MAX_PAGES * 100 + 1)]
	fake = FakeGh(runs={"ai-review.yml": runs})
	lines = exercise(fake)
	assert lines == [
		"REVIEW_RUNNER_LOST_RERUN pr=none head=none run=none outcome=skipped reason=listing_truncated wrapper=ai-review.yml",
		"REVIEW_RUNNER_LOST_RERUN pr=none head=none run=none outcome=none reason=no_failed_review_run",
	]
	pages = [call for call in fake.calls if call[4].endswith("/ai-review.yml/runs")]
	assert [call[-1] for call in pages] == [f"page={page}" for page in range(1, HELPER.REVIEW_RUNNER_LOST_MAX_PAGES + 1)]
	# A failed run on the second page is still found.
	runs = [review_run(run_id=1000 + index, number=1 + index, conclusion="success") for index in range(150)]
	runs[120]["conclusion"] = "failure"
	fake = FakeGh(runs={"ai-review.yml": runs})
	assert exercise(fake)[-1] == f"REVIEW_RUNNER_LOST_RERUN pr=121 head={SHA} run=1120 outcome=rerun reason=runner_lost"


def test_fork_pull_request_run_is_never_a_candidate():
	run = review_run()
	run["pull_requests"] = []
	fake = FakeGh(runs={"ai-review.yml": [run]})
	assert exercise(fake) == ["REVIEW_RUNNER_LOST_RERUN pr=none head=none run=none outcome=none reason=no_failed_review_run"]


def test_missing_wrapper_is_an_empty_listing_and_no_failure_makes_two_calls():
	fake = FakeGh(runs={"ai-review.yml": [review_run(conclusion="success")]})
	lines = exercise(fake)
	assert lines == ["REVIEW_RUNNER_LOST_RERUN pr=none head=none run=none outcome=none reason=no_failed_review_run"]
	assert len(fake.calls) == 2 and not fake.non_listing_calls()
	# A non-failed PR-named dispatched run costs no default-branch read.
	fake = FakeGh(runs={"ai-review.yml": [review_run(event="workflow_dispatch", conclusion="success")]},
		default_branch=None)
	assert exercise(fake) == ["REVIEW_RUNNER_LOST_RERUN pr=none head=none run=none outcome=none reason=no_failed_review_run"]
	assert len(fake.calls) == 2 and not fake.non_listing_calls()


def test_listing_failure_stops_the_tick():
	# Without both listings the PR's newest run cannot be proven.
	fake = FakeGh(runs={"internal-review.yml": [review_run(event="workflow_dispatch",
		title="Internal: AI Review & Autofix [pr:5958]")]}, missing=(), listing_error=("ai-review.yml",))
	lines = exercise(fake)
	assert lines == [("REVIEW_RUNNER_LOST_RERUN pr=none head=none run=none outcome=skipped "
		"reason=listing_unavailable wrapper=ai-review.yml")]
	assert not fake.non_listing_calls()
	# The same dispatched run is re-run when both listings answer.
	fake = FakeGh(runs={"internal-review.yml": [review_run(event="workflow_dispatch",
		title="Internal: AI Review & Autofix [pr:5958]")]}, missing=("ai-review.yml",))
	assert exercise(fake)[-1].endswith("outcome=rerun reason=runner_lost")


def test_malformed_listing_is_listing_unavailable():
	fake = FakeGh(runs={"ai-review.yml": [{"id": "x"}]})
	lines = exercise(fake)
	assert "reason=listing_unavailable wrapper=ai-review.yml" in lines[0]
	assert not fake.non_listing_calls()


def test_disabled_makes_no_call():
	fake = FakeGh(runs={"ai-review.yml": [review_run()]})
	assert exercise(fake, enabled=False) == [
		"REVIEW_RUNNER_LOST_RERUN pr=none head=none run=none outcome=skipped reason=disabled"]
	assert not fake.calls


def test_cli_reads_switch_and_rejects_bad_repo(monkeypatch):
	monkeypatch.setenv("REVIEW_RUNNER_LOST_RERUN_ENABLED", "false")
	with mock.patch.object(HELPER.subprocess, "run") as run, contextlib.redirect_stdout(io.StringIO()) as output:
		assert HELPER.review_runner_lost_cli(["--repo", REPO]) == 0
	assert output.getvalue().endswith("reason=disabled\n")
	run.assert_not_called()
	monkeypatch.delenv("REVIEW_RUNNER_LOST_RERUN_ENABLED")
	with mock.patch.object(HELPER.subprocess, "run") as run, contextlib.redirect_stdout(io.StringIO()) as output:
		assert HELPER.review_runner_lost_cli(["--repo", "../x"]) == 0
	assert output.getvalue().endswith("reason=invalid_args\n")
	run.assert_not_called()


def test_poller_runs_the_pass_after_stall_recovery_fail_open():
	poller = POLLER.read_text(encoding="utf-8")
	assert "\nrun_review_runner_lost_rerun() {\n" in poller
	body = poller.split("\nrun_review_runner_lost_rerun() {\n", 1)[1].split("\n}\n", 1)[0]
	assert 'REVIEW_RUNNER_LOST_RERUN_ENABLED:-true' in body
	# Only `true` (any case) keeps it on, as in the helper; the raw value is forwarded.
	assert "_is_truthy" not in body and 'REVIEW_RUNNER_LOST_RERUN_ENABLED="${_rrl_switch}"' in body
	assert 'REVIEW_RUNNER_LOST_SKIP_PRS_FILE="${_CONFLICT_DISPATCH_TRACKER:-}"' in body
	assert 'REVIEW_RUNNER_LOST_DEFAULT_BRANCH="${_rrl_default_branch}"' in body
	assert "timeout 300 python3 scripts/ci_cancelled_rerun.py review-runner-lost" in body
	assert "reason=error rc=" in body and "reason=helper_missing" in body
	assert "return 0" in body and "exit" not in body
	call = "  # Issue #10458: after recovery, re-run review runs that lost their runner.\n  run_review_runner_lost_rerun || true\n"
	assert poller.count(call) == 2
	sweep = poller.index('if _is_truthy "${STANDALONE_RECOVERY_SWEEP_ONLY:-false}"; then')
	sweep_end = poller.index("  exit 0\nfi\n", sweep)
	assert sweep < poller.index("  run_standalone_stall_recovery\n", sweep) < poller.index(call, sweep) < sweep_end
	# Issue #10567: recovery is gated as optional work there; this pass is not.
	post_loop = poller.index('_orch_poll_cycle_project_flush || true\n\nif [ "${STANDALONE_PR_SWEEP_ONLY_ACTIVE}" != "true" ]; then\n')
	post_loop_end = poller.index("\nfi\n", post_loop)
	recovery = poller.index("    run_standalone_stall_recovery\n  fi\n", post_loop)
	assert post_loop < recovery < poller.index(call, post_loop) < post_loop_end


def test_workflow_stages_helper_and_passes_switch():
	workflow = WORKFLOW.read_text(encoding="utf-8")
	staged = workflow[workflow.index("for f in gh_helpers.sh "):]
	staged = staged[: staged.index("; do")]
	assert " ci_cancelled_rerun.py " in staged and " orchestrate_lib.py " in staged
	assert workflow.count(
		"REVIEW_RUNNER_LOST_RERUN_ENABLED: ${{ vars.REVIEW_RUNNER_LOST_RERUN_ENABLED || 'true' }}") == 2
