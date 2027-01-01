"""The sweep's CI recovery is head-bound, bounded, and failed-jobs-only."""

import contextlib
import importlib.util
import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest


ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("ci_cancelled_rerun", ROOT / "scripts/ci_cancelled_rerun.py")
assert SPEC and SPEC.loader
HELPER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HELPER)
SHA = "a" * 40
OLD_SHA = "b" * 40


def pr(sha=SHA, number=11, **extra):
	return {"number": number, "head_sha": sha, "head_ref": "topic", "title": "Update", "body": "", **extra}


def run(sha=SHA, number=11, conclusion="cancelled", attempt=1, run_id=123, **extra):
	return {
		"id": run_id, "head_sha": "c" * 40,  # pull_request GITHUB_SHA can be a merge commit
		"pull_requests": [{"number": number, "head": {"sha": sha}}],
		"event": "pull_request", "status": "completed", "conclusion": conclusion,
		"run_attempt": attempt, "created_at": "2026-10-03T06:00:00Z",
		"path": ".github/workflows/ci.yml", **extra,
	}


def exercise(prs=None, completed=None, active=None, enabled=True, dry_run=False, head_filter="", classify="genuine",
		zombie_hours=0):
	prs = [pr()] if prs is None else prs
	completed = [run()] if completed is None else completed
	active = [] if active is None else active
	output = io.StringIO()
	# The fixtures carry a fixed 2026-10-03 created_at, so the wedged-queued
	# filter (issue #9473) is off unless a test turns it on. Load it first so
	# the lazy load cannot overwrite the patched hours.
	HELPER._zombie_lib()
	with mock.patch.dict(HELPER._ZOMBIE_LIB_STATE, {"hours": zombie_hours}), \
		mock.patch.object(HELPER, "list_runs", side_effect=lambda repo, status: completed if status == "completed" else active) as listing, \
		mock.patch.object(HELPER, "current_pr_heads", return_value={item["number"]: item["head_sha"] for item in prs if isinstance(item, dict) and type(item.get("number")) is int}), \
		mock.patch.object(HELPER, "classify_runner_shutdown", return_value=classify) as classifier, \
		mock.patch.object(HELPER, "rerun_failed_jobs", return_value=True) as post, contextlib.redirect_stdout(output):
		HELPER.process(prs, HELPER.SOURCE_REPO, enabled, dry_run, head_filter)
	exercise.classifier = classifier
	return output.getvalue().splitlines(), listing, post


@pytest.mark.parametrize("conclusion", ["cancelled", "startup_failure"])
def test_first_attempt_restarts_failed_jobs(conclusion):
	lines, listing, post = exercise(completed=[run(conclusion=conclusion)])
	assert lines == [f"CI_CANCELLED_RERUN pr=11 head={SHA} run=123 action=rerun reason=cancelled_ci"]
	assert listing.call_count == 4
	post.assert_called_once_with(HELPER.SOURCE_REPO, 123)


@pytest.mark.parametrize("completed,reason", [
	([run(attempt=2)], "already_retried"),
	([run(conclusion="failure")], "other_conclusion"),
	([run(conclusion="success")], "other_conclusion"),
	([run(sha=OLD_SHA)], "no_attributable_run"),
])
def test_ineligible_runs_are_not_retried(completed, reason):
	lines, _, post = exercise(completed=completed)
	assert f"reason={reason}" in lines[0]
	post.assert_not_called()


def test_newer_success_and_visible_retry_on_other_id_block():
	older = run(run_id=120)
	newer = run(run_id=124, conclusion="success", created_at="2026-10-03T07:00:00Z")
	lines, _, post = exercise(completed=[older, newer])
	assert "run=124 action=skip reason=other_conclusion" in lines[0]
	post.assert_not_called()
	lines, _, post = exercise(completed=[run(run_id=121, attempt=2), older])
	assert "reason=already_retried" in lines[0]
	post.assert_not_called()


def test_push_run_on_same_sha_is_included_in_newest_and_retry_checks():
	push = run(run_id=124, event="push", head_sha=SHA, head_branch="stable",
		pull_requests=[], conclusion="success", created_at="2026-10-03T07:00:00Z")
	stable_pr = dict(pr(), head_ref="stable")
	lines, _, post = exercise(prs=[stable_pr], completed=[run(), push])
	assert "run=124 action=skip reason=other_conclusion" in lines[0]
	post.assert_not_called()
	lines, _, post = exercise(prs=[stable_pr], completed=[run(), dict(push, run_attempt=2,
		created_at="2026-10-03T05:00:00Z")])
	assert "reason=already_retried" in lines[0]
	post.assert_not_called()
	lines, _, post = exercise(prs=[stable_pr], completed=[run(), dict(push, conclusion="cancelled")])
	assert "run=124 action=rerun reason=cancelled_ci" in lines[0]
	post.assert_called_once_with(HELPER.SOURCE_REPO, 124)


def test_other_branch_push_on_same_sha_does_not_mask_cancelled_pr_run():
	push = run(run_id=124, event="push", head_sha=SHA, head_branch="stable",
		pull_requests=[], conclusion="success", attempt=2, created_at="2026-10-03T07:00:00Z")
	lines, _, post = exercise(completed=[run(), push])
	assert "run=123 action=rerun reason=cancelled_ci" in lines[0]
	post.assert_called_once_with(HELPER.SOURCE_REPO, 123)


def _iso_hours_ago(hours):
	stamp = datetime.now(timezone.utc) - timedelta(hours=hours)
	return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_wedged_queued_run_does_not_block_but_fresh_queued_and_in_progress_do(capsys):
	"""Issue #9473: only a queued run older than ZOMBIE_RUN_MAX_QUEUED_HOURS is ignored."""
	wedged = run(status="queued", run_id=43095142301, created_at=_iso_hours_ago(25))
	lines, _, post = exercise(active=[wedged], zombie_hours=24)
	assert "action=rerun reason=cancelled_ci" in lines[0]
	post.assert_called_once()
	assert ("ZOMBIE_RUN_IGNORED run=43095142301 workflow=.github/workflows/ci.yml age_h=25 guard=ci_cancelled_rerun"
		in capsys.readouterr().err)
	for blocker in (run(status="queued", run_id=7, created_at=_iso_hours_ago(23)),
			run(status="in_progress", run_id=8, created_at=_iso_hours_ago(100))):
		lines, _, post = exercise(active=[wedged, blocker], zombie_hours=24)
		assert "reason=active_run" in lines[0]
		post.assert_not_called()


@pytest.mark.parametrize("status", ["queued", "in_progress", "pending"])
def test_active_run_on_current_head_blocks(status):
	active = run(status=status)
	lines, _, post = exercise(active=[active])
	assert "reason=active_run" in lines[0]
	post.assert_not_called()


def test_active_run_without_association_on_same_branch_blocks():
	active = run(status="queued", pull_requests=[], head_branch="topic")
	lines, _, post = exercise(active=[active])
	assert "reason=active_run" in lines[0]
	post.assert_not_called()


@pytest.mark.parametrize("association", [
	{"number": 11, "head": {"sha": None}},
	{"number": 11, "head": {}},
	{"number": 11},
])
def test_active_run_with_incomplete_candidate_association_blocks(association):
	active = run(status="queued", pull_requests=[association])
	lines, _, post = exercise(active=[active])
	assert "reason=active_run" in lines[0]
	post.assert_not_called()


def test_unrelated_active_run_on_same_sha_or_branch_does_not_block():
	active = run(status="queued", event="push", head_sha=SHA, head_branch="main", pull_requests=[])
	lines, _, post = exercise(active=[active])
	assert "action=rerun" in lines[0]
	post.assert_called_once()
	active = run(status="queued", event="push", head_sha=OLD_SHA, head_branch="topic", pull_requests=[])
	lines, _, post = exercise(active=[active])
	assert "action=rerun" in lines[0]
	post.assert_called_once()
	active = run(status="queued", number=12, head_branch="topic")
	lines, _, post = exercise(active=[active])
	assert "action=rerun" in lines[0]
	post.assert_called_once()
	active = run(status="queued", sha=OLD_SHA, head_branch="topic")
	lines, _, post = exercise(active=[active])
	assert "action=rerun" in lines[0]
	post.assert_called_once()


def test_push_run_on_current_pr_branch_and_sha_blocks():
	active = run(status="queued", event="push", head_sha=SHA, head_branch="topic", pull_requests=[])
	lines, _, post = exercise(active=[active])
	assert "reason=active_run" in lines[0]
	post.assert_not_called()


def test_switch_off_makes_no_ci_reads():
	lines, listing, post = exercise(enabled=False)
	assert "reason=disabled" in lines[0]
	listing.assert_not_called()
	post.assert_not_called()


def test_head_advanced_after_snapshot_skips_rerun():
	output = io.StringIO()
	with mock.patch.object(HELPER, "list_runs", side_effect=lambda repo, status: [run()] if status == "completed" else []), \
		mock.patch.object(HELPER, "current_pr_heads", return_value={11: OLD_SHA}) as fresh, \
		mock.patch.object(HELPER, "rerun_failed_jobs") as post, contextlib.redirect_stdout(output):
		HELPER.process([pr()], HELPER.SOURCE_REPO, True, False, "")
	assert "action=skip reason=superseded_head" in output.getvalue()
	fresh.assert_called_once_with(HELPER.SOURCE_REPO)
	post.assert_not_called()


def test_unavailable_live_pr_listing_fails_closed():
	output = io.StringIO()
	with mock.patch.object(HELPER, "list_runs", side_effect=lambda repo, status: [run()] if status == "completed" else []), \
		mock.patch.object(HELPER, "current_pr_heads", side_effect=ValueError("invalid_pr_listing")), \
		mock.patch.object(HELPER, "rerun_failed_jobs") as post, contextlib.redirect_stdout(output):
		HELPER.process([pr()], HELPER.SOURCE_REPO, True, False, "")
	assert "action=skip reason=invalid_pr_listing" in output.getvalue()
	post.assert_not_called()


def test_shared_head_posts_once_and_logs_each_pr():
	lines, _, post = exercise(prs=[pr(), pr(number=12)], completed=[run(), run(number=12, run_id=125)])
	assert len(lines) == 2
	assert "reason=shared_head" in lines[1]
	post.assert_called_once()


@pytest.mark.parametrize("prs,reason", [
	([pr(title="[skip ai] Update")], "skip_ai"),
	([pr(head_sha="invalid")], "invalid_snapshot"),
	([pr(number="11")], "invalid_snapshot"),
])
def test_snapshot_input_and_opt_out(prs, reason):
	lines, listing, post = exercise(prs=prs)
	assert f"reason={reason}" in lines[0]
	listing.assert_not_called()
	post.assert_not_called()


def test_filter_and_dry_run():
	lines, listing, _ = exercise(head_filter="other")
	assert "reason=filtered" in lines[0]
	listing.assert_not_called()
	lines, _, post = exercise(dry_run=True)
	assert "reason=dry_run" in lines[0]
	post.assert_not_called()


def test_shared_head_without_first_pr_run_can_still_find_other_pr():
	lines, _, post = exercise(prs=[pr(), pr(number=12)], completed=[run(number=12)])
	assert "reason=no_attributable_run" in lines[0]
	assert "action=rerun" in lines[1]
	post.assert_called_once()


def test_malformed_snapshot_blocks_other_prs():
	lines, listing, post = exercise(prs=[pr(), pr(number="12")])
	assert len(lines) == 2
	assert all("reason=invalid_snapshot" in line for line in lines)
	listing.assert_not_called()
	post.assert_not_called()


def test_failed_listing_fails_closed_for_every_pr():
	output = io.StringIO()
	with mock.patch.object(HELPER, "list_runs", side_effect=ValueError("listing_truncated")), \
		mock.patch.object(HELPER, "rerun_failed_jobs") as post, contextlib.redirect_stdout(output):
		HELPER.process([pr(), pr(number=12)], HELPER.SOURCE_REPO, True, False, "")
	assert output.getvalue().count("reason=listing_truncated") == 2
	post.assert_not_called()


def test_listings_are_fixed_count_with_no_pr_lookup():
	responses = {
		"completed": [run()], "queued": [], "in_progress": [], "pending": [],
	}

	def fake_gh(args, **_kwargs):
		assert args[0:4] == ["gh", "api", "-X", "GET"]
		assert args[4] == f"repos/{HELPER.SOURCE_REPO}/actions/workflows/ci.yml/runs"
		assert args[-2:] == ["-f", "per_page=100"]
		status = args[6].split("=", 1)[1]
		rows = responses[status]
		return mock.Mock(returncode=0, stdout=json.dumps({"total_count": len(rows), "workflow_runs": rows}))

	with mock.patch.object(HELPER.subprocess, "run", side_effect=fake_gh) as gh, \
		mock.patch.object(HELPER, "current_pr_heads", return_value={11: SHA}) as fresh, \
		mock.patch.object(HELPER, "rerun_failed_jobs", return_value=True) as post, contextlib.redirect_stdout(io.StringIO()):
		HELPER.process([pr()], HELPER.SOURCE_REPO, True, False, "")
	assert gh.call_count == 4
	fresh.assert_called_once_with(HELPER.SOURCE_REPO)
	post.assert_called_once()


def test_missing_or_bad_association_does_not_authorize_post():
	for completed in ([run(pull_requests=[])], [run(pull_requests=[{"number": 11, "head": {"sha": OLD_SHA}}])]):
		lines, _, post = exercise(completed=completed)
		assert "reason=no_attributable_run" in lines[0]
		post.assert_not_called()


def test_prior_retry_on_shared_head_blocks_another_pr():
	lines, _, post = exercise(completed=[run(), run(number=12, attempt=2, run_id=124)])
	assert "reason=already_retried" in lines[0]
	post.assert_not_called()


@pytest.mark.parametrize("payload", [
	{"total_count": 101, "workflow_runs": []},
	{"total_count": 1, "workflow_runs": []},
	{"total_count": 1, "workflow_runs": [{"id": "unsafe"}]},
	{"total_count": 99, "workflow_runs": [run()] * 100},
])
def test_malformed_or_truncated_listing_cannot_authorize_post(payload):
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(payload))):
		with pytest.raises(ValueError):
			HELPER.list_runs(HELPER.SOURCE_REPO, "completed")


def test_full_completed_page_is_valid_but_full_active_page_is_not():
	payload = {"total_count": 253, "workflow_runs": [run(run_id=index + 1) for index in range(100)]}
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(payload))):
		assert len(HELPER.list_runs(HELPER.SOURCE_REPO, "completed")) == 100
		with pytest.raises(ValueError, match="listing_truncated"):
			HELPER.list_runs(HELPER.SOURCE_REPO, "queued")


@pytest.mark.parametrize("path", [
	".github/workflows/ci.yml",
	".github/workflows/ci.yml@refs/heads/main",
	".github/workflows/ci.yml@refs/pull/4713/merge",
])
def test_ci_run_path_accepts_ref_suffix(path):
	response = {"total_count": 1, "workflow_runs": [run(path=path)]}
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(response))):
		listed = HELPER.list_runs(HELPER.SOURCE_REPO, "completed")
	lines, _, post = exercise(completed=listed)
	assert "action=rerun" in lines[0]
	post.assert_called_once()


def test_invalid_unrelated_association_does_not_block_valid_candidate():
	unrelated = run(number=12, run_id=120, pull_requests=[{"number": 12, "head": {"sha": None}}])
	response = {"total_count": 2, "workflow_runs": [run(), unrelated]}
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(response))):
		listed = HELPER.list_runs(HELPER.SOURCE_REPO, "completed")
	lines, _, post = exercise(completed=listed)
	assert "action=rerun" in lines[0]
	post.assert_called_once()
	lines, _, post = exercise(prs=[pr(number=12)], completed=listed)
	assert "reason=invalid_association" in lines[0]
	post.assert_not_called()


def test_live_pr_listing_is_batched_and_must_be_valid():
	payload = [[{"number": 11, "draft": False, "head": {"sha": SHA}},
		{"number": 12, "draft": True, "head": {"sha": OLD_SHA}}], []]
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(payload))) as gh:
		assert HELPER.current_pr_heads(HELPER.SOURCE_REPO) == {11: SHA}
		assert gh.call_args.args[0][-1].endswith("/pulls?state=open&per_page=100")
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="[]")):
		with pytest.raises(ValueError, match="invalid_pr_listing"):
			HELPER.current_pr_heads(HELPER.SOURCE_REPO)


@pytest.mark.parametrize("body,skipped", [
	("Intro\n[skip ai]\n", True),
	("Add [skip ai] to the title to opt out.", False),
	("```\n[skip ai]\n```", False),
	("````md\n```\n[skip ai]\n````", False),
	("~~~md\n[skip ai]\n~~~\n[skip ai]", True),
])
def test_body_opt_out_uses_standalone_unfenced_marker(body, skipped):
	lines, _, post = exercise(prs=[pr(body=body)])
	assert ("reason=skip_ai" in lines[0]) is skipped
	if skipped:
		post.assert_not_called()


def test_refused_post_has_no_full_rerun_fallback():
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=1, stdout="", stderr="private")) as gh:
		assert not HELPER.rerun_failed_jobs(HELPER.SOURCE_REPO, 123)
		assert gh.call_count == 1
		assert gh.call_args.args[0][-1].endswith("/rerun-failed-jobs")
	lines, _, _ = exercise()
	assert len(lines) == 1


def test_only_http_201_counts_as_successful_post():
	for code in ("HTTP/2.0 201 Created\r\n\r\n", "HTTP/2.0 204 No Content\r\n\r\n"):
		with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=code)):
			assert HELPER.rerun_failed_jobs(HELPER.SOURCE_REPO, 123) == ("201" in code)


def test_post_refusal_is_logged_as_skip():
	output = io.StringIO()
	with mock.patch.object(HELPER, "list_runs", side_effect=lambda repo, status: [run(conclusion="startup_failure")] if status == "completed" else []), \
		mock.patch.object(HELPER, "current_pr_heads", return_value={11: SHA}), \
		mock.patch.object(HELPER, "rerun_failed_jobs", return_value=False) as post, contextlib.redirect_stdout(output):
		HELPER.process([pr()], HELPER.SOURCE_REPO, True, False, "")
	assert "action=skip reason=rerun_refused" in output.getvalue()
	post.assert_called_once()


def test_workflow_trusted_checkout_snapshot_and_permissions():
	text = (ROOT / ".github/workflows/review_autofix_sweep.yml").read_text(encoding="utf-8")
	assert "head_sha: .head.sha" in text
	assert '"${RUNNER_TEMP}/ci-cancelled-pr-snapshot.json"' in text
	assert "ref: ${{ github.event.repository.default_branch || github.ref_name }}" in text
	assert "persist-credentials: false" in text
	assert "python3 .ci-rerun-support/scripts/ci_cancelled_rerun.py" in text
	assert "actions: write" in text
	assert "checks: read" in text
	assert "CI_CANCELLED_AUTO_RERUN_ENABLED: ${{ vars.CI_CANCELLED_AUTO_RERUN_ENABLED || 'true' }}" in text
	assert "CI_ACTION_RESOLUTION_RERUN_ENABLED: ${{ vars.CI_ACTION_RESOLUTION_RERUN_ENABLED || 'true' }}" in text


# --- Runner-shutdown recovery (issue #7109) -------------------------------

def job(name, job_id, conclusion="failure"):
	return {"id": job_id, "name": name, "status": "completed", "conclusion": conclusion,
		"check_run_url": f"https://api.github.com/repos/{HELPER.SOURCE_REPO}/check-runs/{job_id + 1000}"}


SHUTDOWN = "The runner has received a shutdown signal. This can happen when the runner service is stopped, or a manually started runner is canceled."


def annotation(message, level="failure"):
	return {"message": message, "annotation_level": level}


def classify(jobs, annotations, enabled=True, checkout_enabled=True, abandoned_enabled=True):
	"""Run the real classifier against stubbed jobs/annotations reads."""
	def fake_annotations(repo, check_run_id):
		value = annotations[check_run_id - 1000]
		if isinstance(value, Exception):
			raise value
		return [item for item in value if item["annotation_level"] == "failure"]
	jobs_mock = mock.Mock(side_effect=jobs) if isinstance(jobs, Exception) else mock.Mock(return_value=jobs)
	with mock.patch.object(HELPER, "list_run_jobs", jobs_mock), \
		mock.patch.object(HELPER, "failure_annotations", side_effect=fake_annotations) as reads:
		return HELPER.classify_runner_shutdown(HELPER.SOURCE_REPO, 123, action_resolution_enabled=enabled,
			checkout_fetch_enabled=checkout_enabled, abandoned_job_enabled=abandoned_enabled), reads


def test_shutdown_failure_with_lint_aggregate_is_classified_shutdown():
	jobs = [job("static-checks", 1), job("tests-hooks-and-orchestrator", 2, "success"), job("lint", 3)]
	verdict, _ = classify(jobs, {
		1: [annotation(SHUTDOWN), annotation("The operation was canceled.")],
		3: [annotation("CI jobs that did not succeed: static-checks"),
			annotation("Process completed with exit code 1.")],
	})
	assert verdict == "shutdown"


def test_shutdown_classification_reruns_once_with_new_reason():
	lines, _, post = exercise(completed=[run(conclusion="failure")], classify="shutdown")
	assert lines == [f"CI_CANCELLED_RERUN pr=11 head={SHA} run=123 action=rerun reason=runner_shutdown"]
	post.assert_called_once_with(HELPER.SOURCE_REPO, 123)


# --- Hosted / self-hosted lost-runner wording (issue #10458) ---------------

HOSTED_LOST = ("The hosted runner lost communication with the server. Anything in your workflow that terminates "
	"the runner process, starves it for CPU/Memory, or blocks its network access can cause this error.")
SELF_HOSTED_LOST = "The self-hosted runner: do-123 lost communication with the server."
# Issue #11893 (consumer run 51477978830): the self-hosted form without a runner name.
SELF_HOSTED_LOST_UNNAMED = ("The self-hosted runner lost communication with the server. Verify the machine is running "
	"and has a healthy network connection.")


def test_hosted_runner_lost_annotation_is_classified_shutdown():
	jobs = [job("static-checks", 1), job("lint", 3)]
	verdict, _ = classify(jobs, {
		1: [annotation(HOSTED_LOST)],
		3: [annotation("CI jobs that did not succeed: static-checks"),
			annotation("Process completed with exit code 1.")],
	})
	assert verdict == "shutdown"
	# The named hosted form counts too.
	verdict, _ = classify([job("static-checks", 1)], {
		1: [annotation("The hosted runner: GitHub Actions 7 lost communication with the server.")]})
	assert verdict == "shutdown"


def test_self_hosted_runner_lost_annotation_is_classified_shutdown():
	verdict, _ = classify([job("static-checks", 1)], {
		1: [annotation(SELF_HOSTED_LOST), annotation("The operation was canceled.")]})
	assert verdict == "shutdown"


def test_self_hosted_runner_lost_unnamed_annotation_is_classified_shutdown():
	verdict, _ = classify([job("static-checks", 1)], {1: [annotation(SELF_HOSTED_LOST_UNNAMED)]})
	assert verdict == "shutdown"
	verdict, _ = classify([job("static-checks", 1)], {
		1: [annotation(SELF_HOSTED_LOST_UNNAMED), annotation("The operation was canceled.")]})
	assert verdict == "shutdown"
	verdict, _ = classify([job("static-checks", 1)], {
		1: [annotation(SELF_HOSTED_LOST_UNNAMED), annotation("Process completed with exit code 1.")]})
	assert verdict == "genuine"
	# The wording must start the annotation; quoted mid-line it is no evidence.
	verdict, _ = classify([job("static-checks", 1)], {1: [annotation("step said: " + SELF_HOSTED_LOST_UNNAMED)]})
	assert verdict == "genuine"
	assert HELPER.runner_loss_message(SELF_HOSTED_LOST_UNNAMED)
	assert HELPER.runner_loss_message(SELF_HOSTED_LOST)
	assert not HELPER.runner_loss_message("step said: " + SELF_HOSTED_LOST_UNNAMED)
	assert not HELPER.runner_loss_message("x The self-hosted runner lost communication with the server")


def test_hosted_runner_lost_mixed_with_real_failure_is_genuine():
	verdict, _ = classify([job("static-checks", 1)], {
		1: [annotation(HOSTED_LOST), annotation("Process completed with exit code 1.")]})
	assert verdict == "genuine"
	# The wording must start the message; a step quoting it is no evidence.
	verdict, _ = classify([job("static-checks", 1)], {1: [annotation("step said: " + HOSTED_LOST)]})
	assert verdict == "genuine"


def test_shutdown_only_annotations_accepts_lost_runner_wording():
	assert HELPER.shutdown_only_annotations([annotation(HOSTED_LOST)])
	assert HELPER.shutdown_only_annotations([annotation(SELF_HOSTED_LOST), annotation("The operation was canceled.")])
	assert not HELPER.shutdown_only_annotations([annotation(HOSTED_LOST), annotation("Process completed with exit code 1.")])
	assert HELPER.runner_loss_message(SHUTDOWN)
	assert not HELPER.runner_loss_message("The operation was canceled.")


def test_failure_without_signal_is_other_conclusion():
	verdict, _ = classify([job("static-checks", 1)], {1: [annotation("Process completed with exit code 1.")]})
	assert verdict == "genuine"
	lines, _, post = exercise(completed=[run(conclusion="failure")], classify="genuine")
	assert "action=skip reason=other_conclusion" in lines[0]
	post.assert_not_called()


def test_mixed_shutdown_and_genuine_failure_is_genuine():
	jobs = [job("static-checks", 1), job("tests-heal-plan-and-validation", 2), job("lint", 3)]
	verdict, _ = classify(jobs, {
		1: [annotation(SHUTDOWN)],
		2: [annotation("Process completed with exit code 1.")],
		3: [annotation("CI jobs that did not succeed: static-checks, tests-heal-plan-and-validation")],
	})
	assert verdict == "genuine"


def test_lint_naming_a_genuinely_failed_job_is_genuine():
	jobs = [job("static-checks", 1), job("orchestrate-poll (1)", 2, "success"), job("lint", 3)]
	verdict, _ = classify(jobs, {
		1: [annotation(SHUTDOWN)],
		3: [annotation("CI jobs that did not succeed: static-checks, orchestrate-poll")],
	})
	assert verdict == "genuine"


def test_lint_with_unparseable_message_is_unverified_or_genuine():
	jobs = [job("static-checks", 1), job("lint", 3)]
	verdict, _ = classify(jobs, {1: [annotation(SHUTDOWN)], 3: [annotation("Process completed with exit code 1.")]})
	assert verdict == "unverified"
	verdict, _ = classify(jobs, {1: [annotation(SHUTDOWN)], 3: [annotation("something else")]})
	assert verdict == "genuine"
	lines, _, post = exercise(completed=[run(conclusion="failure")], classify="unverified")
	assert "action=skip reason=runner_shutdown_unverified" in lines[0]
	post.assert_not_called()


def test_matrix_key_matches_matrix_job_names():
	jobs = [job("orchestrate-poll (0)", 1, "cancelled"), job("orchestrate-poll (2)", 2), job("lint", 3)]
	verdict, _ = classify(jobs, {
		2: [annotation(SHUTDOWN)],
		3: [annotation("CI jobs that did not succeed: orchestrate-poll")],
	})
	assert verdict == "shutdown"


def test_successful_matrix_sibling_does_not_block_shutdown():
	jobs = [job("orchestrate-poll (0)", 1, "success"), job("orchestrate-poll (2)", 2), job("lint", 3)]
	verdict, _ = classify(jobs, {
		2: [annotation(SHUTDOWN), annotation("The operation was canceled.")],
		3: [annotation("CI jobs that did not succeed: orchestrate-poll")],
	})
	assert verdict == "shutdown"


def test_shutdown_text_next_to_a_real_failure_is_genuine():
	jobs = [job("static-checks", 1), job("lint", 3)]
	verdict, _ = classify(jobs, {
		1: [annotation(SHUTDOWN), annotation("Process completed with exit code 1.")],
		3: [annotation("CI jobs that did not succeed: static-checks")],
	})
	assert verdict == "genuine"


def test_lint_alone_without_shutdown_job_is_unverified_or_genuine():
	jobs = [job("static-checks", 1, "cancelled"), job("lint", 3)]
	verdict, _ = classify(jobs, {3: [annotation("CI jobs that did not succeed: static-checks")]},
		abandoned_enabled=False)
	assert verdict == "unverified"


def test_second_attempt_never_classifies():
	lines, _, post = exercise(completed=[run(conclusion="failure", attempt=2)], classify="shutdown")
	assert "reason=already_retried" in lines[0]
	exercise.classifier.assert_not_called()
	post.assert_not_called()


@pytest.mark.parametrize("failure", ["jobs", "annotations"])
def test_unreadable_reads_are_unverified(failure):
	jobs = [job("static-checks", 1)]
	if failure == "jobs":
		verdict, reads = classify(ValueError("jobs_unreadable"), {})
		reads.assert_not_called()
	else:
		verdict, _ = classify(jobs, {1: ValueError("annotations_unreadable")})
	assert verdict == "unverified"


def test_too_many_failed_jobs_is_unverified():
	jobs = [job(f"job-{index}", index + 1) for index in range(HELPER.MAX_FAILED_JOBS_CLASSIFIED + 1)]
	verdict, reads = classify(jobs, {})
	assert verdict == "unverified"
	reads.assert_not_called()


def test_timed_out_job_is_genuine():
	verdict, reads = classify([job("static-checks", 1), job("tests-hooks-and-orchestrator", 2, "timed_out")], {})
	assert verdict == "genuine"
	reads.assert_not_called()


def test_per_tick_classification_budget():
	count = HELPER.MAX_FAILURE_CLASSIFICATIONS_PER_TICK + 1
	shas = [f"{index:040x}" for index in range(1, count + 1)]
	prs = [pr(sha=sha, number=20 + index) for index, sha in enumerate(shas)]
	completed = [run(sha=sha, number=20 + index, run_id=200 + index, conclusion="failure")
		for index, sha in enumerate(shas)]
	lines, _, post = exercise(prs=prs, completed=completed, classify="shutdown")
	assert exercise.classifier.call_count == HELPER.MAX_FAILURE_CLASSIFICATIONS_PER_TICK
	assert post.call_count == HELPER.MAX_FAILURE_CLASSIFICATIONS_PER_TICK
	assert "action=skip reason=runner_shutdown_unverified" in lines[-1]


def test_dry_run_and_active_run_short_circuit_classification():
	lines, _, post = exercise(completed=[run(conclusion="failure")], dry_run=True, classify="shutdown")
	assert "reason=dry_run" in lines[0]
	exercise.classifier.assert_not_called()
	lines, _, post = exercise(completed=[run(conclusion="failure")], active=[run(status="queued")], classify="shutdown")
	assert "reason=active_run" in lines[0]
	exercise.classifier.assert_not_called()
	post.assert_not_called()


@pytest.mark.parametrize("conclusion", ["cancelled", "startup_failure"])
def test_cancelled_path_never_classifies(conclusion):
	lines, _, post = exercise(completed=[run(conclusion=conclusion)], classify="genuine")
	assert "reason=cancelled_ci" in lines[0]
	exercise.classifier.assert_not_called()
	post.assert_called_once()


def test_list_run_jobs_parser():
	good = {"total_count": 1, "jobs": [job("static-checks", 1)]}
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(good))) as gh:
		assert HELPER.list_run_jobs(HELPER.SOURCE_REPO, 123) == good["jobs"]
		assert gh.call_args.args[0][4] == f"repos/{HELPER.SOURCE_REPO}/actions/runs/123/attempts/1/jobs"
	bad_payloads = [
		"not json", "[]",
		json.dumps({"total_count": 2, "jobs": [job("a", 1)]}),
		json.dumps({"total_count": 100, "jobs": [job("a", index + 1) for index in range(100)]}),
		json.dumps({"total_count": 1, "jobs": [dict(job("a", 1), status="in_progress")]}),
		json.dumps({"total_count": 1, "jobs": [dict(job("a", 1), check_run_url="https://x/checks")]}),
	]
	for stdout in bad_payloads:
		with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=stdout)):
			with pytest.raises(ValueError, match="jobs_unreadable"):
				HELPER.list_run_jobs(HELPER.SOURCE_REPO, 123)
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=1, stdout="")):
		with pytest.raises(ValueError, match="jobs_unreadable"):
			HELPER.list_run_jobs(HELPER.SOURCE_REPO, 123)


def test_failure_annotations_parser():
	payload = [annotation(SHUTDOWN), annotation("note", "notice")]
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(payload))) as gh:
		assert HELPER.failure_annotations(HELPER.SOURCE_REPO, 1001) == [annotation(SHUTDOWN)]
		assert gh.call_args.args[0][4] == f"repos/{HELPER.SOURCE_REPO}/check-runs/1001/annotations"
	for stdout in ("not json", "{}", json.dumps([annotation("x")] * 100), json.dumps([{"message": 1}])):
		with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=stdout)):
			with pytest.raises(ValueError, match="annotations_unreadable"):
				HELPER.failure_annotations(HELPER.SOURCE_REPO, 1001)
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=1, stdout="")):
		with pytest.raises(ValueError, match="annotations_unreadable"):
			HELPER.failure_annotations(HELPER.SOURCE_REPO, 1001)


# --- Action-resolution recovery (issue #8471) ------------------------------

ACTION_RESOLUTION = ("Unable to resolve action `actions/checkout@v5`, unable to find version `v5`. "
	"Unable to resolve action `actions/setup-python@v6`, unable to find version `v6`.")


def no_step_job(name, job_id, steps=None):
	return dict(job(name, job_id), steps=[] if steps is None else steps)


@pytest.mark.parametrize("message,steps", [
	(ACTION_RESOLUTION, []),
	("Unable to resolve action `actions/checkout@v5`, unable to find version `v5`", []),
	(ACTION_RESOLUTION, [{"name": "Set up job", "conclusion": "skipped"}, {"name": "Run", "conclusion": None}]),
])
def test_action_resolution_job_is_eligible(message, steps):
	jobs = [no_step_job("tests-hooks-and-orchestrator", 2, steps), job("static-checks", 1, "success")]
	verdict, _ = classify(jobs, {2: [annotation(message)]})
	assert verdict == "action_resolution"


def test_action_resolution_verdict_reruns_once_with_new_reason():
	lines, _, post = exercise(completed=[run(conclusion="failure")], classify="action_resolution")
	assert lines == [f"CI_CANCELLED_RERUN pr=11 head={SHA} run=123 action=rerun reason=action_resolution"]
	post.assert_called_once_with(HELPER.SOURCE_REPO, 123)
	assert exercise.classifier.call_args.kwargs == {"action_resolution_enabled": True, "checkout_fetch_enabled": True,
		"abandoned_job_enabled": True}


def test_action_resolution_flag_off_falls_back_to_genuine():
	jobs = [no_step_job("tests-hooks-and-orchestrator", 2)]
	verdict, _ = classify(jobs, {2: [annotation(ACTION_RESOLUTION)]}, enabled=False)
	assert verdict == "genuine"
	output = io.StringIO()
	with mock.patch.object(HELPER, "list_runs", side_effect=lambda repo, status: [run(conclusion="failure")] if status == "completed" else []), \
		mock.patch.object(HELPER, "current_pr_heads", return_value={11: SHA}), \
		mock.patch.object(HELPER, "classify_runner_shutdown", return_value="genuine") as classifier, \
		mock.patch.object(HELPER, "rerun_failed_jobs") as post, contextlib.redirect_stdout(output):
		HELPER.process([pr()], HELPER.SOURCE_REPO, True, False, "", action_resolution_enabled=False)
	assert classifier.call_args.kwargs == {"action_resolution_enabled": False, "checkout_fetch_enabled": True,
		"abandoned_job_enabled": True}
	assert "action=skip reason=other_conclusion" in output.getvalue()
	post.assert_not_called()


@pytest.mark.parametrize("raw,expected,warned", [
	(None, True, False), ("", True, False), ("true", True, False), ("TRUE", True, False),
	("false", False, False), ("FALSE", False, False), ("yes", False, True),
])
def test_action_resolution_flag_parser(raw, expected, warned):
	err = io.StringIO()
	with contextlib.redirect_stderr(err):
		assert HELPER.action_resolution_rerun_enabled(raw) is expected
	assert ("::warning::CI_ACTION_RESOLUTION_RERUN_ENABLED" in err.getvalue()) is warned
	if warned:
		assert raw not in err.getvalue()


def test_main_reads_action_resolution_flag(tmp_path, monkeypatch):
	snapshot = tmp_path / "snapshot.json"
	snapshot.write_text(json.dumps([pr()]), encoding="utf-8")
	monkeypatch.setenv("CI_CANCELLED_PR_SNAPSHOT", str(snapshot))
	monkeypatch.delenv("CI_CHECKOUT_FETCH_RERUN_ENABLED", raising=False)
	monkeypatch.delenv("CI_ABANDONED_JOB_RERUN_ENABLED", raising=False)
	for value, expected in ((None, True), ("false", False), ("bogus", False)):
		if value is None:
			monkeypatch.delenv("CI_ACTION_RESOLUTION_RERUN_ENABLED", raising=False)
		else:
			monkeypatch.setenv("CI_ACTION_RESOLUTION_RERUN_ENABLED", value)
		with mock.patch.object(HELPER, "process") as processed, contextlib.redirect_stderr(io.StringIO()):
			HELPER.main()
		assert processed.call_args.kwargs == {"action_resolution_enabled": expected, "checkout_fetch_enabled": True,
			"abandoned_job_enabled": True, "budget_timeout_enabled": True}


@pytest.mark.parametrize("steps", [
	[{"name": "Set up job", "conclusion": "success"}],
	[{"name": "Set up job", "conclusion": "failure"}],
	None,
	"not-a-list",
	["not-a-dict"],
])
def test_step_ran_or_unknown_steps_job_is_genuine(steps):
	base = job("tests-hooks-and-orchestrator", 2)
	failed = base if steps is None else dict(base, steps=steps)
	verdict, _ = classify([failed], {2: [annotation(ACTION_RESOLUTION)]})
	assert verdict == "genuine"


@pytest.mark.parametrize("messages", [
	[ACTION_RESOLUTION, "Process completed with exit code 1."],
	[ACTION_RESOLUTION + " Also, something else"],
	["Unable to resolve action `actions/checkout@v5`"],
])
def test_mixed_or_extended_action_resolution_annotations_are_genuine(messages):
	jobs = [no_step_job("tests-hooks-and-orchestrator", 2)]
	verdict, _ = classify(jobs, {2: [annotation(message) for message in messages]})
	assert verdict == "genuine"


def test_action_resolution_job_without_failure_annotation_is_genuine():
	jobs = [no_step_job("tests-hooks-and-orchestrator", 2)]
	verdict, _ = classify(jobs, {2: [annotation(ACTION_RESOLUTION, "warning")]})
	assert verdict == "genuine"


def test_shutdown_and_action_resolution_mix_still_reruns_as_shutdown():
	jobs = [job("static-checks", 1), no_step_job("tests-hooks-and-orchestrator", 2), job("lint", 3)]
	verdict, _ = classify(jobs, {
		1: [annotation(SHUTDOWN), annotation("The operation was canceled.")],
		2: [annotation(ACTION_RESOLUTION)],
		3: [annotation("CI jobs that did not succeed: static-checks, tests-hooks-and-orchestrator"),
			annotation("Process completed with exit code 1.")],
	})
	assert verdict == "shutdown"


def test_lint_aggregate_naming_action_resolution_job():
	jobs = [no_step_job("tests-hooks-and-orchestrator", 2), job("static-checks", 1, "success"), job("lint", 3)]
	verdict, _ = classify(jobs, {
		2: [annotation(ACTION_RESOLUTION)],
		3: [annotation("CI jobs that did not succeed: tests-hooks-and-orchestrator"),
			annotation("Process completed with exit code 1.")],
	})
	assert verdict == "action_resolution"
	jobs = [no_step_job("tests-hooks-and-orchestrator", 2), job("static-checks", 1, "cancelled"),
		job("orchestrate-poll (1)", 4, "success"), job("lint", 3)]
	verdict, _ = classify(jobs, {
		2: [annotation(ACTION_RESOLUTION)],
		3: [annotation("CI jobs that did not succeed: tests-hooks-and-orchestrator, orchestrate-poll")],
	})
	assert verdict == "genuine"


def test_lint_job_with_action_resolution_annotation_is_genuine():
	jobs = [no_step_job("lint", 3)]
	verdict, _ = classify(jobs, {3: [annotation(ACTION_RESOLUTION)]})
	assert verdict == "genuine"


def test_action_resolution_keeps_once_per_head_cap():
	lines, _, post = exercise(completed=[run(conclusion="failure", attempt=2)], classify="action_resolution")
	assert "reason=already_retried" in lines[0]
	exercise.classifier.assert_not_called()
	post.assert_not_called()


# --- Checkout-fetch recovery (issue #8671) ---------------------------------

CHECKOUT_8433 = [
	"RPC failed; HTTP 408 curl 22 The requested URL returned error: 408",
	"expected 'packfile'",
	"RPC failed; HTTP 408 curl 22 The requested URL returned error: 408",
	"expected 'packfile'",
	"RPC failed; HTTP 408 curl 22 The requested URL returned error: 408",
	"expected 'packfile'",
	"The process '/usr/bin/git' failed with exit code 128",
]


def checkout_steps(checkout_name="Checkout repository", after=None):
	steps = [
		{"name": "Set up job", "conclusion": "success"},
		{"name": checkout_name, "conclusion": "failure"},
	]
	steps += after if after is not None else [
		{"name": "Set up Python", "conclusion": "skipped"},
		{"name": "Run tests", "conclusion": "skipped"},
		{"name": "Post Checkout repository", "conclusion": "success"},
		{"name": "Complete job", "conclusion": "success"},
	]
	return steps


def checkout_job(job_id=2, steps=None):
	return dict(job("tests-hooks-and-orchestrator", job_id), steps=checkout_steps() if steps is None else steps)


@pytest.mark.parametrize("checkout_name", ["Checkout repository", "Run actions/checkout@v5"])
def test_checkout_fetch_job_is_eligible(checkout_name):
	jobs = [checkout_job(steps=checkout_steps(checkout_name)), job("static-checks", 1, "success")]
	verdict, reads = classify(jobs, {2: [annotation(message) for message in CHECKOUT_8433]})
	assert verdict == "checkout_fetch"
	assert reads.call_count == 1


def test_checkout_fetch_verdict_reruns_once_with_new_reason():
	lines, _, post = exercise(completed=[run(conclusion="failure")], classify="checkout_fetch")
	assert lines == [f"CI_CANCELLED_RERUN pr=11 head={SHA} run=123 action=rerun reason=checkout_fetch"]
	post.assert_called_once_with(HELPER.SOURCE_REPO, 123)


def test_checkout_fetch_already_retried_is_not_rerun():
	lines, _, post = exercise(completed=[run(conclusion="failure", attempt=2)], classify="checkout_fetch")
	assert lines == [f"CI_CANCELLED_RERUN pr=11 head={SHA} run=123 action=skip reason=already_retried"]
	post.assert_not_called()


@pytest.mark.parametrize("steps", [
	checkout_steps(after=[{"name": "Run tests", "conclusion": "failure"}]),
	checkout_steps(after=[{"name": "Run tests", "conclusion": "success"}]),
	checkout_steps(checkout_name="Run tests"),
	[{"name": "Set up job", "conclusion": "success"}, {"name": "Prepare", "conclusion": "success"},
		{"name": "Checkout repository", "conclusion": "failure"}],
	[{"name": "Checkout repository", "conclusion": "failure"}, {"name": 5, "conclusion": "skipped"}],
	[],
	"not-a-list",
])
def test_checkout_fetch_requires_failure_at_checkout_before_any_step(steps):
	verdict, _ = classify([checkout_job(steps=steps)], {2: [annotation(message) for message in CHECKOUT_8433]})
	assert verdict == "genuine"


@pytest.mark.parametrize("messages", [
	CHECKOUT_8433 + ["Process completed with exit code 1."],
	["The process '/usr/bin/git' failed with exit code 128"],
	["early EOF", "expected 'packfile'"],
	["RPC failed; HTTP 403 curl 22 The requested URL returned error: 403"],
	[],
])
def test_checkout_fetch_annotations_must_all_be_fetch_errors(messages):
	verdict, _ = classify([checkout_job()], {2: [annotation(message) for message in messages]})
	assert verdict == "genuine"


@pytest.mark.parametrize("messages", [
	["fetch-pack: unexpected disconnect while reading sideband packet", "early EOF"],
	["the remote end hung up unexpectedly", "The process '/usr/bin/git' failed with exit code 128"],
	["RPC failed; HTTP 502 curl 22 The requested URL returned error: 502"],
])
def test_checkout_fetch_other_fetch_errors_are_eligible(messages):
	verdict, _ = classify([checkout_job()], {2: [annotation(message) for message in messages]})
	assert verdict == "checkout_fetch"


def test_checkout_fetch_flag_off_is_genuine():
	verdict, _ = classify([checkout_job()], {2: [annotation(message) for message in CHECKOUT_8433]},
		checkout_enabled=False)
	assert verdict == "genuine"


def test_checkout_fetch_mixed_with_shutdown_and_lint_reruns():
	jobs = [job("static-checks", 1), checkout_job(), job("lint", 3)]
	verdict, _ = classify(jobs, {
		1: [annotation(SHUTDOWN), annotation("The operation was canceled.")],
		2: [annotation(message) for message in CHECKOUT_8433],
		3: [annotation("CI jobs that did not succeed: static-checks, tests-hooks-and-orchestrator"),
			annotation("Process completed with exit code 1.")],
	})
	assert verdict == "checkout_fetch"


def test_checkout_fetch_next_to_genuine_failure_is_genuine():
	jobs = [job("static-checks", 1), checkout_job()]
	verdict, _ = classify(jobs, {
		1: [annotation("Process completed with exit code 1.")],
		2: [annotation(message) for message in CHECKOUT_8433],
	})
	assert verdict == "genuine"


@pytest.mark.parametrize("raw,expected,warned", [
	(None, True, False), ("", True, False), ("True", True, False),
	("false", False, False), ("enable", False, True),
])
def test_checkout_fetch_flag_parser(raw, expected, warned):
	err = io.StringIO()
	with contextlib.redirect_stderr(err):
		assert HELPER.checkout_fetch_rerun_enabled(raw) is expected
	assert ("::warning::CI_CHECKOUT_FETCH_RERUN_ENABLED" in err.getvalue()) is warned
	if warned:
		assert raw not in err.getvalue()


def test_main_reads_checkout_fetch_flag(tmp_path, monkeypatch):
	snapshot = tmp_path / "snapshot.json"
	snapshot.write_text(json.dumps([pr()]), encoding="utf-8")
	monkeypatch.setenv("CI_CANCELLED_PR_SNAPSHOT", str(snapshot))
	monkeypatch.delenv("CI_ACTION_RESOLUTION_RERUN_ENABLED", raising=False)
	monkeypatch.delenv("CI_ABANDONED_JOB_RERUN_ENABLED", raising=False)
	for value, expected in ((None, True), ("false", False), ("bogus", False)):
		if value is None:
			monkeypatch.delenv("CI_CHECKOUT_FETCH_RERUN_ENABLED", raising=False)
		else:
			monkeypatch.setenv("CI_CHECKOUT_FETCH_RERUN_ENABLED", value)
		with mock.patch.object(HELPER, "process") as processed, contextlib.redirect_stderr(io.StringIO()):
			HELPER.main()
		assert processed.call_args.kwargs == {"action_resolution_enabled": True, "checkout_fetch_enabled": expected,
			"abandoned_job_enabled": True, "budget_timeout_enabled": True}


def test_workflow_forwards_checkout_fetch_flag():
	text = (ROOT / ".github/workflows/review_autofix_sweep.yml").read_text(encoding="utf-8")
	assert "CI_CHECKOUT_FETCH_RERUN_ENABLED: ${{ vars.CI_CHECKOUT_FETCH_RERUN_ENABLED || 'true' }}" in text


# --- Abandoned-job recovery (issue #9146) ----------------------------------

ABANDONED_LINT = [
	annotation("CI jobs that did not succeed: static-checks, tests-hooks-and-orchestrator, "
		"tests-release-and-log-analysis, orchestrate-poll"),
	annotation("Process completed with exit code 1."),
]
CANCELED = "The operation was canceled."
TIMEOUT = "The job running on runner GitHub Actions 12 has exceeded the maximum execution time of 30 minutes."


def abandoned_jobs():
	# Mirrors run 42673813893: four abandoned (reported cancelled), two green.
	return [
		job("static-checks", 1, "cancelled"),
		job("tests-hooks-and-orchestrator", 2, "cancelled"),
		job("tests-heal-plan-and-validation", 3, "success"),
		job("tests-promote-stall-and-review", 4, "success"),
		job("tests-release-and-log-analysis", 5, "cancelled"),
		job("orchestrate-poll (0)", 6, "cancelled"),
		job("lint", 9),
	]


@pytest.mark.parametrize("named_annotations", [
	[],
	[annotation(SHUTDOWN), annotation(CANCELED)],
	[annotation(CANCELED)],
])
def test_lint_only_with_abandoned_named_jobs_is_abandoned(named_annotations):
	annotations = {index: list(named_annotations) for index in (1, 2, 5, 6)}
	annotations[9] = ABANDONED_LINT
	verdict, reads = classify(abandoned_jobs(), annotations)
	assert verdict == "abandoned"
	assert reads.call_count == 1 + 4
	assert {call.args[1] for call in reads.call_args_list} == {1009, 1001, 1002, 1005, 1006}


@pytest.mark.parametrize("bad", [
	[annotation(TIMEOUT), annotation(CANCELED)],
	[annotation("Error: something broke")],
	[annotation(SHUTDOWN), annotation("Process completed with exit code 1.")],
])
def test_abandoned_named_job_with_timeout_or_other_annotation_is_genuine(bad):
	annotations = {index: [annotation(CANCELED)] for index in (1, 2, 5, 6)}
	annotations[5] = bad
	annotations[9] = ABANDONED_LINT
	verdict, _ = classify(abandoned_jobs(), annotations)
	assert verdict == "genuine"


def test_abandoned_job_flag_off_keeps_unverified():
	verdict, reads = classify(abandoned_jobs(), {9: ABANDONED_LINT}, abandoned_enabled=False)
	assert verdict == "unverified"
	assert [call.args[1] for call in reads.call_args_list] == [1009]


def test_abandoned_over_read_cap_is_unverified():
	count = HELPER.MAX_FAILED_JOBS_CLASSIFIED
	jobs = [job(f"job-{index}", index, "cancelled") for index in range(1, count + 1)] + [job("lint", 99)]
	names = ", ".join(f"job-{index}" for index in range(1, count + 1))
	verdict, reads = classify(jobs, {99: [annotation(f"CI jobs that did not succeed: {names}")]})
	assert verdict == "unverified"
	assert [call.args[1] for call in reads.call_args_list] == [1099]


def test_abandoned_within_read_cap_is_classified():
	count = HELPER.MAX_FAILED_JOBS_CLASSIFIED - 1
	jobs = [job(f"job-{index}", index, "cancelled") for index in range(1, count + 1)] + [job("lint", 99)]
	names = ", ".join(f"job-{index}" for index in range(1, count + 1))
	annotations = {index: [] for index in range(1, count + 1)}
	annotations[99] = [annotation(f"CI jobs that did not succeed: {names}")]
	verdict, reads = classify(jobs, annotations)
	assert verdict == "abandoned"
	assert reads.call_count == HELPER.MAX_FAILED_JOBS_CLASSIFIED


def test_abandoned_unreadable_annotations_is_unverified():
	annotations = {index: [annotation(CANCELED)] for index in (1, 2, 5, 6)}
	annotations[2] = ValueError("annotations_unreadable")
	annotations[9] = ABANDONED_LINT
	verdict, _ = classify(abandoned_jobs(), annotations)
	assert verdict == "unverified"


def test_abandoned_named_jobs_are_deduplicated():
	jobs = [job("orchestrate-poll (0)", 1, "cancelled"), job("lint", 9)]
	verdict, reads = classify(jobs, {
		1: [],
		9: [annotation("CI jobs that did not succeed: orchestrate-poll, orchestrate-poll (0)")],
	})
	assert verdict == "abandoned"
	assert [call.args[1] for call in reads.call_args_list] == [1009, 1001]


def test_abandoned_does_not_change_mixed_shutdown_runs():
	jobs = [job("static-checks", 1), job("orchestrate-poll (0)", 2, "cancelled"), job("lint", 3)]
	verdict, reads = classify(jobs, {
		1: [annotation(SHUTDOWN)],
		3: [annotation("CI jobs that did not succeed: static-checks, orchestrate-poll")],
	})
	assert verdict == "shutdown"
	assert reads.call_count == 2


def test_abandoned_verdict_reruns_once_with_new_reason():
	lines, _, post = exercise(completed=[run(conclusion="failure")], classify="abandoned")
	assert lines == [f"CI_CANCELLED_RERUN pr=11 head={SHA} run=123 action=rerun reason=abandoned"]
	post.assert_called_once_with(HELPER.SOURCE_REPO, 123)


def test_abandoned_already_retried_is_not_rerun():
	lines, _, post = exercise(completed=[run(conclusion="failure", attempt=2)], classify="abandoned")
	assert lines == [f"CI_CANCELLED_RERUN pr=11 head={SHA} run=123 action=skip reason=already_retried"]
	exercise.classifier.assert_not_called()
	post.assert_not_called()


@pytest.mark.parametrize("raw,expected,warned", [
	(None, True, False), ("", True, False), ("true", True, False), ("TRUE", True, False),
	("false", False, False), ("bogus", False, True),
])
def test_abandoned_job_flag_parser(raw, expected, warned):
	err = io.StringIO()
	with contextlib.redirect_stderr(err):
		assert HELPER.abandoned_job_rerun_enabled(raw) is expected
	assert ("::warning::CI_ABANDONED_JOB_RERUN_ENABLED" in err.getvalue()) is warned
	if warned:
		assert raw not in err.getvalue()


def test_main_reads_abandoned_job_flag(tmp_path, monkeypatch):
	snapshot = tmp_path / "snapshot.json"
	snapshot.write_text(json.dumps([pr()]), encoding="utf-8")
	monkeypatch.setenv("CI_CANCELLED_PR_SNAPSHOT", str(snapshot))
	monkeypatch.delenv("CI_ACTION_RESOLUTION_RERUN_ENABLED", raising=False)
	monkeypatch.delenv("CI_CHECKOUT_FETCH_RERUN_ENABLED", raising=False)
	for value, expected in ((None, True), ("false", False), ("bogus", False)):
		if value is None:
			monkeypatch.delenv("CI_ABANDONED_JOB_RERUN_ENABLED", raising=False)
		else:
			monkeypatch.setenv("CI_ABANDONED_JOB_RERUN_ENABLED", value)
		with mock.patch.object(HELPER, "process") as processed, contextlib.redirect_stderr(io.StringIO()):
			HELPER.main()
		assert processed.call_args.kwargs == {"action_resolution_enabled": True, "checkout_fetch_enabled": True,
			"abandoned_job_enabled": expected, "budget_timeout_enabled": True}


def test_process_forwards_abandoned_job_flag():
	output = io.StringIO()
	with mock.patch.object(HELPER, "list_runs", side_effect=lambda repo, status: [run(conclusion="failure")] if status == "completed" else []), \
		mock.patch.object(HELPER, "current_pr_heads", return_value={11: SHA}), \
		mock.patch.object(HELPER, "classify_runner_shutdown", return_value="unverified") as classifier, \
		mock.patch.object(HELPER, "rerun_failed_jobs") as post, contextlib.redirect_stdout(output):
		HELPER.process([pr()], HELPER.SOURCE_REPO, True, False, "", abandoned_job_enabled=False)
	assert classifier.call_args.kwargs["abandoned_job_enabled"] is False
	assert "action=skip reason=runner_shutdown_unverified" in output.getvalue()
	post.assert_not_called()


def test_workflow_forwards_abandoned_job_flag():
	text = (ROOT / ".github/workflows/review_autofix_sweep.yml").read_text(encoding="utf-8")
	assert "CI_ABANDONED_JOB_RERUN_ENABLED: ${{ vars.CI_ABANDONED_JOB_RERUN_ENABLED || 'true' }}" in text


# --- Final-CI dispatch runs (final-ci-failure-ci-fix plan, Phase 1) ---------

def final_run(sha=SHA, number=11, conclusion="failure", attempt=1, run_id=321, title=None, **extra):
	return {
		"id": run_id, "head_sha": sha, "pull_requests": [], "event": "workflow_dispatch",
		"display_title": f"CI [pr:{number}]" if title is None else title, "status": "completed",
		"conclusion": conclusion, "run_attempt": attempt, "created_at": "2026-11-17T06:00:00Z",
		"path": ".github/workflows/ci.yml", "head_branch": "topic", **extra,
	}


@pytest.mark.parametrize("verdict,reason", [
	("shutdown", "runner_shutdown"), ("action_resolution", "action_resolution"),
	("checkout_fetch", "checkout_fetch"), ("abandoned", "abandoned"),
])
def test_final_ci_infra_failure_is_rerun_once_with_final_ci_flag(verdict, reason):
	lines, _, post = exercise(completed=[final_run()], classify=verdict)
	assert lines == [f"CI_CANCELLED_RERUN pr=11 head={SHA} run=321 action=rerun reason={reason} final_ci=true"]
	post.assert_called_once_with(HELPER.SOURCE_REPO, 321)


@pytest.mark.parametrize("verdict,reason", [("genuine", "other_conclusion"), ("unverified", "runner_shutdown_unverified")])
def test_final_ci_genuine_or_unverified_failure_is_not_rerun(verdict, reason):
	lines, _, post = exercise(completed=[final_run()], classify=verdict)
	assert lines == [f"CI_CANCELLED_RERUN pr=11 head={SHA} run=321 action=skip reason={reason} final_ci=true"]
	post.assert_not_called()


def test_final_ci_cancelled_run_is_rerun_like_a_pr_run():
	lines, _, post = exercise(completed=[final_run(conclusion="cancelled")])
	assert lines == [f"CI_CANCELLED_RERUN pr=11 head={SHA} run=321 action=rerun reason=cancelled_ci final_ci=true"]
	exercise.classifier.assert_not_called()
	post.assert_called_once_with(HELPER.SOURCE_REPO, 321)


@pytest.mark.parametrize("completed", [
	[final_run(sha=OLD_SHA)],
	[final_run(number=12)],
	[final_run(title="CI [pr:11] [sync-quick]")],
	[final_run(title="CI")],
	[final_run(title="CI [pr:011]")],
])
def test_final_ci_run_must_name_the_pr_on_its_current_head(completed):
	lines, _, post = exercise(completed=completed, classify="shutdown")
	assert "reason=no_attributable_run" in lines[0]
	post.assert_not_called()


def test_final_ci_second_attempt_is_never_rerun():
	lines, _, post = exercise(completed=[final_run(attempt=2)], classify="shutdown")
	assert lines == [f"CI_CANCELLED_RERUN pr=11 head={SHA} run=321 action=skip reason=already_retried final_ci=true"]
	exercise.classifier.assert_not_called()
	post.assert_not_called()
	# An older, re-attempted sync-quick or manual dispatch on the head does
	# not use up the final run's re-run (the hand-back deferred to it).
	for title in ("CI [pr:11] [sync-quick]", ""):
		older = final_run(run_id=300, attempt=2, title=title, created_at="2026-11-17T05:00:00Z")
		lines, _, post = exercise(completed=[final_run(), older], classify="shutdown")
		assert lines == [f"CI_CANCELLED_RERUN pr=11 head={SHA} run=321 action=rerun reason=runner_shutdown final_ci=true"], title
		post.assert_called_once_with(HELPER.SOURCE_REPO, 321)


def test_newer_sync_quick_run_on_the_head_is_not_a_candidate():
	newer = final_run(run_id=400, title="CI [pr:11] [sync-quick]", created_at="2026-11-17T07:00:00Z")
	lines, _, post = exercise(completed=[final_run(), newer], classify="shutdown")
	assert lines == [f"CI_CANCELLED_RERUN pr=11 head={SHA} run=400 action=skip reason=not_final_ci"]
	post.assert_not_called()


@pytest.mark.parametrize("title", ["CI [pr:11]", "CI [pr:11] [sync-quick]", "CI [pr:99]"])
def test_active_dispatch_on_the_head_blocks(title):
	active = final_run(run_id=500, title=title, status="in_progress", conclusion=None)
	lines, _, post = exercise(completed=[final_run()], active=[active], classify="shutdown")
	assert lines == [f"CI_CANCELLED_RERUN pr=11 head={SHA} run=321 action=skip reason=active_run final_ci=true"]
	post.assert_not_called()


def test_listing_accepts_dispatch_runs_only_with_a_title():
	good = {"total_count": 2, "workflow_runs": [run(), final_run()]}
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(good))):
		assert len(HELPER.list_runs(HELPER.SOURCE_REPO, "completed")) == 2
	bad = {"total_count": 1, "workflow_runs": [{k: v for k, v in final_run().items() if k != "display_title"}]}
	# An unknown event still fails the whole listing closed (issue #10559).
	other_event = {"total_count": 1, "workflow_runs": [final_run(event="repository_dispatch")]}
	for payload in (bad, other_event):
		with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(payload))):
			with pytest.raises(ValueError, match="invalid_listing"):
				HELPER.list_runs(HELPER.SOURCE_REPO, "completed")


# --- Scheduled ci.yml runs (issue #10559; ci.yml `schedule:` from #10156) ----

def scheduled_run(**extra):
	return run(**{"run_id": 900, "event": "schedule", "head_sha": "d" * 40, "head_branch": "main",
		"pull_requests": [], "conclusion": "success", "created_at": "2026-10-03T07:00:00Z", **extra})


def test_listing_with_scheduled_run_is_accepted():
	response = {"total_count": 2, "workflow_runs": [run(), scheduled_run()]}
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(response))):
		listed = HELPER.list_runs(HELPER.SOURCE_REPO, "completed")
	assert len(listed) == 2
	lines, _, post = exercise(completed=listed)
	assert lines == [f"CI_CANCELLED_RERUN pr=11 head={SHA} run=123 action=rerun reason=cancelled_ci"]
	post.assert_called_once_with(HELPER.SOURCE_REPO, 123)
	queued = {k: v for k, v in scheduled_run(status="queued").items() if k != "conclusion"}
	active = {"total_count": 1, "workflow_runs": [queued]}
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(active))):
		assert len(HELPER.list_runs(HELPER.SOURCE_REPO, "queued")) == 1


def test_scheduled_run_is_never_newest_retry_or_active():
	# Hardest case: a scheduled run on the PR's own head and head_ref.
	on_head = {"head_sha": SHA, "head_branch": "topic"}
	expected = [f"CI_CANCELLED_RERUN pr=11 head={SHA} run=123 action=rerun reason=cancelled_ci"]
	# (a) A later, successful scheduled run does not become newest.
	lines, _, post = exercise(completed=[run(), scheduled_run(**on_head)])
	assert lines == expected
	post.assert_called_once_with(HELPER.SOURCE_REPO, 123)
	# (b) A re-attempted scheduled run does not use up the head's re-run.
	lines, _, post = exercise(completed=[run(), scheduled_run(attempt=2, **on_head)])
	assert lines == expected
	post.assert_called_once_with(HELPER.SOURCE_REPO, 123)
	# (c) An in-progress scheduled run does not block as active_run.
	active = scheduled_run(status="in_progress", conclusion=None, **on_head)
	lines, _, post = exercise(completed=[run()], active=[active])
	assert lines == expected
	post.assert_called_once_with(HELPER.SOURCE_REPO, 123)


def test_list_run_jobs_can_ignore_the_callers_running_job():
	payload = {"total_count": 2, "jobs": [job("lint", 1), dict(job("final-ci-failed", 2), status="in_progress", conclusion=None)]}
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(payload))):
		with pytest.raises(ValueError, match="jobs_unreadable"):
			HELPER.list_run_jobs(HELPER.SOURCE_REPO, 123)
		assert [item["name"] for item in HELPER.list_run_jobs(HELPER.SOURCE_REPO, 123, ("final-ci-failed",))] == ["lint"]
	# The count must still match the whole page.
	short = dict(payload, total_count=3)
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(short))):
		with pytest.raises(ValueError, match="jobs_unreadable"):
			HELPER.list_run_jobs(HELPER.SOURCE_REPO, 123, ("final-ci-failed",))


def test_classify_run_cli_prints_the_verdict(monkeypatch):
	output = io.StringIO()
	with mock.patch.object(HELPER, "classify_runner_shutdown", return_value="shutdown") as classifier, \
		contextlib.redirect_stdout(output):
		assert HELPER.classify_run_cli(["--repo", "o/r", "--run-id", "77", "--ignore-job", "final-ci-failed"]) == 0
	assert output.getvalue() == "shutdown\n"
	assert classifier.call_args.args == ("o/r", 77)
	assert classifier.call_args.kwargs["ignore_job_names"] == ("final-ci-failed",)
	monkeypatch.setenv("CI_CHECKOUT_FETCH_RERUN_ENABLED", "false")
	with mock.patch.object(HELPER, "classify_runner_shutdown", return_value="genuine") as classifier, \
		contextlib.redirect_stdout(io.StringIO()):
		HELPER.classify_run_cli(["--repo", "o/r", "--run-id", "77"])
	assert classifier.call_args.kwargs["checkout_fetch_enabled"] is False
	assert classifier.call_args.kwargs["ignore_job_names"] == ()


@pytest.mark.parametrize("argv", [
	[], ["--repo", "o/r"], ["--repo", "o/r", "--run-id", "0"], ["--repo", "../r", "--run-id", "7"],
	["--repo", "o/r", "--run-id", "7", "--bogus"], ["--repo", "o/r", "--run-id", "7", "--ignore-job", "a;b"],
	# Issue #12229: a bad, missing or repeated --attempt.
	["--repo", "o/r", "--run-id", "7", "--attempt", "0"], ["--repo", "o/r", "--run-id", "7", "--attempt"],
	["--repo", "o/r", "--run-id", "7", "--attempt", "2", "--attempt", "3"],
	["--repo", "o/r", "--run-id", "7", "--attempt", "12345"],
])
def test_classify_run_cli_bad_arguments_print_unverified(argv):
	output = io.StringIO()
	with mock.patch.object(HELPER, "classify_runner_shutdown") as classifier, contextlib.redirect_stdout(output):
		assert HELPER.classify_run_cli(argv) == 0
	assert output.getvalue() == "unverified\n"
	classifier.assert_not_called()


def test_classify_run_cli_passes_the_attempt():
	# Issue #12229: a later attempt is classified on its own jobs.
	with mock.patch.object(HELPER, "classify_runner_shutdown", return_value="stale_workflow_definition") as classifier, \
		contextlib.redirect_stdout(io.StringIO()) as output:
		assert HELPER.classify_run_cli(["--repo", "o/r", "--run-id", "77", "--attempt", "2",
			"--ignore-job", "final-ci-failed", "--stale-workflow-head", SHA, "--stale-workflow-base", "main"]) == 0
	assert output.getvalue() == "stale_workflow_definition\n"
	assert classifier.call_args.args == ("o/r", 77)
	assert classifier.call_args.kwargs["attempt"] == 2
	assert classifier.call_args.kwargs["ignore_job_names"] == ("final-ci-failed",)
	assert classifier.call_args.kwargs["stale_workflow_head"] == SHA
	assert classifier.call_args.kwargs["stale_workflow_base"] == "main"
	with mock.patch.object(HELPER, "classify_runner_shutdown", return_value="genuine") as classifier, \
		contextlib.redirect_stdout(io.StringIO()):
		HELPER.classify_run_cli(["--repo", "o/r", "--run-id", "77"])
	assert classifier.call_args.kwargs.get("attempt", 1) == 1


def test_classify_runner_shutdown_reads_the_given_attempt():
	with mock.patch.object(HELPER, "list_run_jobs", return_value=[]) as lister:
		HELPER.classify_runner_shutdown(HELPER.SOURCE_REPO, 9, ignore_job_names=("final-ci-failed",), attempt=2)
	assert lister.call_args.kwargs["attempt"] == 2
	with mock.patch.object(HELPER, "list_run_jobs", return_value=[]) as lister:
		HELPER.classify_runner_shutdown(HELPER.SOURCE_REPO, 9)
	assert lister.call_args.kwargs.get("attempt", 1) == 1


def test_classify_run_against_its_own_running_run():
	jobs = [job("static-checks", 1), job("lint", 2),
		dict(job("final-ci-failed", 3), status="in_progress", conclusion=None)]
	reads = {1: [annotation(SHUTDOWN)], 2: [annotation("CI jobs that did not succeed: static-checks")]}
	payload = json.dumps({"total_count": 3, "jobs": jobs})
	def fake(argv, **_kwargs):
		endpoint = argv[4]
		if endpoint.endswith("/attempts/1/jobs"):
			return mock.Mock(returncode=0, stdout=payload)
		check_run = int(endpoint.split("/")[-2]) - 1000
		return mock.Mock(returncode=0, stdout=json.dumps(reads[check_run]))
	with mock.patch.object(HELPER.subprocess, "run", side_effect=fake):
		assert HELPER.classify_runner_shutdown(HELPER.SOURCE_REPO, 9, ignore_job_names=("final-ci-failed",)) == "shutdown"
		assert HELPER.classify_runner_shutdown(HELPER.SOURCE_REPO, 9) == "unverified"


# --- Run-cancelled verdict for ci/final (issue #10131) -----------------------

def cancelled_job(name, job_id, started=False, runner_id=None, conclusion="cancelled"):
	item = dict(job(name, job_id, conclusion), steps=[], runner_id=runner_id)
	if started:
		item["steps"] = [{"name": "Set up job", "conclusion": "success"}]
		item["runner_id"] = job_id + 50 if runner_id is None else runner_id
	return item


def classify_cancelled(jobs, annotations=None, attempt=1):
	annotations = annotations or {}
	def fake_annotations(repo, check_run_id):
		value = annotations[check_run_id - 1000]
		if isinstance(value, Exception):
			raise value
		return [item for item in value if item["annotation_level"] == "failure"]
	jobs_mock = mock.Mock(side_effect=jobs) if isinstance(jobs, Exception) else mock.Mock(return_value=jobs)
	with mock.patch.object(HELPER, "list_run_jobs", jobs_mock) as listing, \
		mock.patch.object(HELPER, "failure_annotations", side_effect=fake_annotations) as reads, \
		mock.patch.object(HELPER.time, "sleep") as sleeper:
		verdict = HELPER.classify_cancelled_run(HELPER.SOURCE_REPO, 123, ignore_job_names=("lint",), attempt=attempt)
	assert listing.call_args.args == (HELPER.SOURCE_REPO, 123, ("lint",))
	assert listing.call_args.kwargs == {"attempt": attempt}
	# One retry of the jobs read when it fails, none otherwise.
	assert listing.call_count == (2 if isinstance(jobs, Exception) else 1)
	assert sleeper.call_count == listing.call_count - 1
	return verdict, reads


def test_cancelled_run_never_started_job_is_run_cancelled_without_annotation_reads():
	jobs = [cancelled_job("static-checks", 1), cancelled_job("orchestrate-poll (0)", 2, started=True),
		job("tests-sync-quick", 3, "skipped")]
	verdict, reads = classify_cancelled(jobs)
	assert verdict == "run_cancelled"
	reads.assert_not_called()


def test_cancelled_run_any_failure_is_not_cancelled():
	jobs = [cancelled_job("static-checks", 1), job("orchestrate-poll", 2, "failure")]
	verdict, reads = classify_cancelled(jobs)
	assert verdict == "not_cancelled"
	reads.assert_not_called()


def test_cancelled_run_other_conclusion_is_not_cancelled():
	verdict, _ = classify_cancelled([cancelled_job("static-checks", 1), job("x", 2, "timed_out")])
	assert verdict == "not_cancelled"


def test_cancelled_run_without_cancelled_job_is_unverified():
	verdict, _ = classify_cancelled([job("static-checks", 1, "success"), job("x", 2, "skipped")])
	assert verdict == "unverified"


def test_cancelled_run_runner_assigned_without_steps_counts_as_started():
	jobs = [cancelled_job("static-checks", 1, runner_id=7)]
	verdict, reads = classify_cancelled(jobs, {1: [annotation(TIMEOUT)]})
	assert verdict == "not_cancelled"
	assert [call.args[1] for call in reads.call_args_list] == [1001]


@pytest.mark.parametrize("named", [[], [annotation(CANCELED)], [annotation(SHUTDOWN), annotation(CANCELED)],
	[annotation("The run was canceled by @someone."), annotation(CANCELED)],
	[annotation("The run was canceled by @github-actions[bot].")],
	[annotation("Canceling since a higher priority waiting request for 'ci-final-pr-12' exists"), annotation(CANCELED)]])
def test_cancelled_run_started_jobs_with_cancel_annotations_only_are_run_cancelled(named):
	jobs = [cancelled_job("static-checks", 1, started=True), cancelled_job("orchestrate-poll (0)", 2, started=True)]
	verdict, reads = classify_cancelled(jobs, {1: list(named), 2: list(named)})
	assert verdict == "run_cancelled"
	assert reads.call_count == 2


@pytest.mark.parametrize("bad", [
	[annotation(TIMEOUT), annotation(CANCELED)],
	[annotation("Error: something broke")],
	[annotation("The run was canceled by @someone."), annotation(TIMEOUT)],
	[annotation("The run was canceled by @someone. Error: extra")],
])
def test_cancelled_run_started_job_with_timeout_or_other_annotation_is_not_cancelled(bad):
	jobs = [cancelled_job("static-checks", 1, started=True), cancelled_job("orchestrate-poll (0)", 2, started=True)]
	verdict, _ = classify_cancelled(jobs, {1: [annotation(CANCELED)], 2: bad})
	assert verdict == "not_cancelled"


def test_cancelled_run_over_read_cap_is_unverified():
	count = HELPER.MAX_FAILED_JOBS_CLASSIFIED + 1
	jobs = [cancelled_job(f"job-{index}", index, started=True) for index in range(1, count + 1)]
	verdict, reads = classify_cancelled(jobs)
	assert verdict == "unverified"
	reads.assert_not_called()


def test_cancelled_run_at_read_cap_is_classified():
	count = HELPER.MAX_FAILED_JOBS_CLASSIFIED
	jobs = [cancelled_job(f"job-{index}", index, started=True) for index in range(1, count + 1)]
	verdict, reads = classify_cancelled(jobs, {index: [] for index in range(1, count + 1)})
	assert verdict == "run_cancelled"
	assert reads.call_count == count


@pytest.mark.parametrize("error", [ValueError("jobs_unreadable"), OSError("boom")])
def test_cancelled_run_unreadable_jobs_is_unverified(error):
	verdict, _ = classify_cancelled(error)
	assert verdict == "unverified"


def test_cancelled_run_passes_the_attempt_to_the_jobs_read():
	verdict, _ = classify_cancelled([cancelled_job("static-checks", 1)], attempt=3)
	assert verdict == "run_cancelled"


def test_cancelled_run_jobs_read_retry_recovers():
	jobs_mock = mock.Mock(side_effect=[ValueError("jobs_unreadable"), [cancelled_job("static-checks", 1)]])
	with mock.patch.object(HELPER, "list_run_jobs", jobs_mock), mock.patch.object(HELPER.time, "sleep") as sleeper:
		assert HELPER.classify_cancelled_run(HELPER.SOURCE_REPO, 123) == "run_cancelled"
	assert jobs_mock.call_count == 2
	sleeper.assert_called_once_with(2)


def test_list_run_jobs_defaults_to_attempt_1_and_honours_attempt():
	seen = []
	def fake(argv, **_kwargs):
		seen.append(argv[4])
		return mock.Mock(returncode=0, stdout=json.dumps({"total_count": 0, "jobs": []}))
	with mock.patch.object(HELPER.subprocess, "run", side_effect=fake):
		HELPER.list_run_jobs("o/r", 9)
		HELPER.list_run_jobs("o/r", 9, attempt=2)
	assert seen == ["repos/o/r/actions/runs/9/attempts/1/jobs", "repos/o/r/actions/runs/9/attempts/2/jobs"]


def test_cancelled_run_stops_annotation_reads_past_the_time_limit():
	jobs = [cancelled_job("static-checks", 1, started=True), cancelled_job("orchestrate-poll (0)", 2, started=True)]
	limit = HELPER.CLASSIFY_CANCELLED_READ_START_LIMIT_SECONDS
	# Start, first read check (in time), second read check (past the limit).
	clock = mock.Mock(side_effect=[0.0, 1.0, limit + 1.0])
	with mock.patch.object(HELPER.time, "monotonic", clock):
		verdict, reads = classify_cancelled(jobs, {1: [annotation(CANCELED)], 2: [annotation(CANCELED)]})
	assert verdict == "unverified"
	assert [call.args[1] for call in reads.call_args_list] == [1001]


def test_cancelled_run_slow_jobs_read_leaves_no_annotation_reads():
	# Worst case: the jobs reads used up the budget before the first
	# annotation read, so none starts and the caller posts failure.
	jobs = [cancelled_job("static-checks", 1, started=True)]
	limit = HELPER.CLASSIFY_CANCELLED_READ_START_LIMIT_SECONDS
	clock = mock.Mock(side_effect=[0.0, limit + 7.0])
	with mock.patch.object(HELPER.time, "monotonic", clock):
		verdict, reads = classify_cancelled(jobs, {1: [annotation(TIMEOUT)]})
	assert verdict == "unverified"
	reads.assert_not_called()


def test_cancelled_run_unreadable_annotations_is_unverified():
	jobs = [cancelled_job("static-checks", 1, started=True)]
	verdict, _ = classify_cancelled(jobs, {1: ValueError("annotations_unreadable")})
	assert verdict == "unverified"


def test_classify_cancelled_run_cli_prints_the_verdict():
	output = io.StringIO()
	with mock.patch.object(HELPER, "classify_cancelled_run", return_value="run_cancelled") as classifier, \
		contextlib.redirect_stdout(output):
		assert HELPER.classify_cancelled_run_cli(["--repo", "o/r", "--run-id", "77",
			"--ignore-job", "lint", "--ignore-job", "final-ci-failed"]) == 0
	assert output.getvalue() == "run_cancelled\n"
	assert classifier.call_args.args == ("o/r", 77)
	assert classifier.call_args.kwargs["ignore_job_names"] == ("lint", "final-ci-failed")
	assert classifier.call_args.kwargs["attempt"] == 1


def test_classify_cancelled_run_cli_passes_the_attempt():
	output = io.StringIO()
	with mock.patch.object(HELPER, "classify_cancelled_run", return_value="run_cancelled") as classifier, \
		contextlib.redirect_stdout(output):
		assert HELPER.classify_cancelled_run_cli(["--repo", "o/r", "--run-id", "77", "--attempt", "2",
			"--ignore-job", "lint"]) == 0
	assert classifier.call_args.kwargs["attempt"] == 2


@pytest.mark.parametrize("argv", [
	[], ["--repo", "o/r"], ["--repo", "o/r", "--run-id", "0"], ["--repo", "../r", "--run-id", "7"],
	["--repo", "o/r", "--run-id", "7", "--bogus"], ["--repo", "o/r", "--run-id", "7", "--ignore-job", "a;b"],
	["--repo", "o/r", "--run-id", "7", "--attempt", "0"], ["--repo", "o/r", "--run-id", "7", "--attempt"],
	["--repo", "o/r", "--run-id", "7", "--attempt", "2", "--attempt", "3"],
])
def test_classify_cancelled_run_cli_bad_arguments_print_unverified(argv):
	output = io.StringIO()
	with mock.patch.object(HELPER, "classify_cancelled_run") as classifier, contextlib.redirect_stdout(output):
		assert HELPER.classify_cancelled_run_cli(argv) == 0
	assert output.getvalue() == "unverified\n"
	classifier.assert_not_called()


def test_main_dispatches_classify_cancelled_run(monkeypatch):
	monkeypatch.setattr(HELPER.sys, "argv", ["ci_cancelled_rerun.py", "classify-cancelled-run", "--repo", "o/r", "--run-id", "5"])
	output = io.StringIO()
	with mock.patch.object(HELPER, "classify_cancelled_run", return_value="not_cancelled"), \
		mock.patch.object(HELPER, "classify_runner_shutdown") as other, contextlib.redirect_stdout(output):
		with pytest.raises(SystemExit) as exit_info:
			HELPER.main()
	assert exit_info.value.code == 0
	assert output.getvalue() == "not_cancelled\n"
	other.assert_not_called()


# --- Stale workflow file (issue #10093) -------------------------------------

STALE_TIMEOUT = "The job has exceeded the maximum execution time of 20m0s"
STALE_HEAD_BLOB, STALE_BASE_BLOB = "1" * 40, "2" * 40
STALE_HEAD_CI = ("jobs:\n  orchestrate-poll:\n    # matrix\n    runs-on: ubuntu-latest\n    timeout-minutes: 20\n"
	"    steps:\n      - run: x\n        timeout-minutes: 99\n  lint:\n    timeout-minutes: 5\n")
STALE_BASE_CI = STALE_HEAD_CI.replace("timeout-minutes: 20", "timeout-minutes: 30")


def step(name, conclusion):
	return {"name": name, "status": "completed", "conclusion": conclusion}


def stale_jobs(timeout_step_conclusion="cancelled", lint_step="Require every CI job to succeed"):
	# Mirrors run 45520845433: orchestrate-poll (0) cut off at 20 minutes with
	# no failed step, `lint` failed only at its require step, the rest green.
	poll = dict(job("orchestrate-poll (0)", 1, "cancelled"), steps=[
		step("Set up job", "success"), step("Checkout repository", "success"),
		step("Run the main poll suite", "success"),
		step("Check-failure triage workflow security tests", timeout_step_conclusion),
		step("Complete job", "success"),
	])
	lint = dict(job("lint", 9), steps=[
		step("Set up job", "success"), step(lint_step, "failure"), step("Complete job", "success"),
	])
	return [job("static-checks", 2, "success"), poll, job("orchestrate-poll (1)", 3, "success"), lint]


def stale_annotations(timeout_message=STALE_TIMEOUT):
	return {
		# Passing tests print ##[error] lines; step conclusions decide.
		1: [annotation("integration fingerprint drift detected (expected in this test)"),
			annotation(timeout_message), annotation(CANCELED)],
		9: [annotation("CI jobs that did not succeed: orchestrate-poll"), annotation("Process completed with exit code 1.")],
	}


def classify_stale(jobs, annotations, files=None, head=SHA, base="main", **kwargs):
	files = files if files is not None else {
		SHA: (STALE_HEAD_BLOB, STALE_HEAD_CI), "main": (STALE_BASE_BLOB, STALE_BASE_CI)}

	def fake_annotations(repo, check_run_id):
		return [item for item in annotations[check_run_id - 1000] if item["annotation_level"] == "failure"]

	def fake_file(repo, ref):
		value = files[ref]
		if isinstance(value, Exception):
			raise value
		return value
	with mock.patch.object(HELPER, "list_run_jobs", return_value=jobs), \
		mock.patch.object(HELPER, "failure_annotations", side_effect=fake_annotations) as reads, \
		mock.patch.object(HELPER, "workflow_file_at_ref", side_effect=fake_file) as file_reads:
		verdict = HELPER.classify_runner_shutdown(HELPER.SOURCE_REPO, 123, stale_workflow_head=head,
			stale_workflow_base=base, **kwargs)
	return verdict, reads, file_reads


@pytest.mark.parametrize("message", [STALE_TIMEOUT, TIMEOUT])
def test_stale_workflow_timeout_verdict_for_a_cut_off_job_on_an_old_workflow(message):
	verdict, reads, file_reads = classify_stale(stale_jobs(), stale_annotations(message))
	assert verdict == "stale_workflow_timeout"
	assert reads.call_count == 2
	assert [call.args[1] for call in file_reads.call_args_list] == [SHA, "main"]
	assert "stale_workflow_timeout" not in HELPER.INFRA_VERDICTS
	# Without the stale arguments (the sweep's own path) nothing changes.
	verdict, _ = classify(stale_jobs(), stale_annotations(message))
	assert verdict == "genuine"
	# The abandoned switch does not gate the stale class.
	verdict, _, _ = classify_stale(stale_jobs(), stale_annotations(message), abandoned_job_enabled=False)
	assert verdict == "stale_workflow_timeout"


def test_stale_workflow_timeout_falls_back_to_the_file_difference_when_limits_do_not_parse():
	files = {SHA: (STALE_HEAD_BLOB, ""), "main": (STALE_BASE_BLOB, "jobs:\n  other:\n    timeout-minutes: 5\n")}
	verdict, _, _ = classify_stale(stale_jobs(), stale_annotations(), files=files)
	assert verdict == "stale_workflow_timeout"


@pytest.mark.parametrize("case", [
	"equal_files", "step_failed", "base_limit_not_higher", "lint_failed_elsewhere", "abandoned_mixed_in",
	"other_job_red", "no_timeout_annotation",
])
def test_stale_workflow_timeout_is_not_returned_when_files_match_or_a_step_failed(case):
	jobs, annotations, files = stale_jobs(), stale_annotations(), None
	if case == "equal_files":
		files = {SHA: (STALE_HEAD_BLOB, STALE_HEAD_CI), "main": (STALE_HEAD_BLOB, STALE_HEAD_CI)}
	elif case == "step_failed":
		jobs = stale_jobs(timeout_step_conclusion="failure")
	elif case == "base_limit_not_higher":
		files = {SHA: (STALE_HEAD_BLOB, STALE_HEAD_CI), "main": (STALE_BASE_BLOB, STALE_HEAD_CI + "# changed\n")}
	elif case == "lint_failed_elsewhere":
		jobs = stale_jobs(lint_step="Check out the PR")
	elif case == "abandoned_mixed_in":
		jobs.append(job("tests-hooks-and-orchestrator", 4, "cancelled"))
		annotations[4] = [annotation(SHUTDOWN)]
		annotations[9][0] = annotation("CI jobs that did not succeed: orchestrate-poll, tests-hooks-and-orchestrator")
	elif case == "other_job_red":
		jobs.append(job("tests-hooks-and-orchestrator", 4, "cancelled"))
	elif case == "no_timeout_annotation":
		annotations[1] = [annotation("Error: something broke")]
	verdict, _, file_reads = classify_stale(jobs, annotations, files=files)
	assert verdict == "genuine"
	if case not in ("equal_files", "base_limit_not_higher"):
		file_reads.assert_not_called()


def test_stale_workflow_unreadable_file_is_unverified():
	files = {SHA: (STALE_HEAD_BLOB, STALE_HEAD_CI), "main": ValueError("workflow_unreadable")}
	verdict, _, _ = classify_stale(stale_jobs(), stale_annotations(), files=files)
	assert verdict == "unverified"


def test_stale_workflow_verdict_is_never_rerun_by_the_sweep():
	lines, _, post = exercise(completed=[run(conclusion="failure")], classify="stale_workflow_timeout")
	assert "action=skip reason=runner_shutdown_unverified" in lines[0]
	post.assert_not_called()


def test_workflow_file_at_ref_parser():
	import base64
	payload = {"sha": STALE_HEAD_BLOB, "encoding": "base64", "content": base64.b64encode(STALE_HEAD_CI.encode()).decode()}
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(payload))) as call:
		assert HELPER.workflow_file_at_ref("o/r", "main") == (STALE_HEAD_BLOB, STALE_HEAD_CI)
	assert call.call_args.args[0][-1] == "repos/o/r/contents/.github/workflows/ci.yml?ref=main"
	for bad in ({"encoding": "base64"}, {"sha": "x"}, []):
		with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(bad))):
			with pytest.raises(ValueError, match="workflow_unreadable"):
				HELPER.workflow_file_at_ref("o/r", "main")
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=1, stdout="")):
		with pytest.raises(ValueError, match="workflow_unreadable"):
			HELPER.workflow_file_at_ref("o/r", "main")
	assert HELPER.job_timeout_minutes(STALE_HEAD_CI, "orchestrate-poll") == 20
	assert HELPER.job_timeout_minutes(STALE_HEAD_CI, "missing") is None


def test_job_timeout_minutes_with_matrix_step_level_limit_and_matrix_suffix():
	# Issue #10136: a strategy/matrix block, a step-only limit, and the
	# matrix-suffixed job name that stale_workflow_verdict strips.
	matrix_ci = ("jobs:\n  orchestrate-poll:\n    strategy:\n      fail-fast: false\n      matrix:\n"
		"        shard: [0, 1]\n    runs-on: ubuntu-latest\n    timeout-minutes: 25\n    steps:\n"
		"      - run: x\n  lint:\n    timeout-minutes: 5\n")
	assert HELPER.job_timeout_minutes(matrix_ci, "orchestrate-poll") == 25
	assert HELPER.job_timeout_minutes(matrix_ci, "lint") == 5
	step_only_ci = ("jobs:\n  orchestrate-poll:\n    runs-on: ubuntu-latest\n    steps:\n      - run: x\n"
		"        timeout-minutes: 99\n  lint:\n    timeout-minutes: 5\n")
	assert HELPER.job_timeout_minutes(step_only_ci, "orchestrate-poll") is None
	timeout_jobs = [job("orchestrate-poll (0)", 1, "cancelled")]

	def verdict_for(head_text, base_text):
		files = {SHA: (STALE_HEAD_BLOB, head_text), "main": (STALE_BASE_BLOB, base_text)}
		with mock.patch.object(HELPER, "workflow_file_at_ref", side_effect=lambda repo, ref: files[ref]) as reads:
			verdict = HELPER.stale_workflow_verdict(HELPER.SOURCE_REPO, SHA, "main", timeout_jobs)
		assert [call.args[1] for call in reads.call_args_list] == [SHA, "main"]
		return verdict

	assert verdict_for(matrix_ci, matrix_ci.replace("timeout-minutes: 25", "timeout-minutes: 30")) == "stale_workflow_timeout"
	# Equal or lower base limits are only seen when the " (0)" suffix is removed.
	for base_limit in (25, 20):
		base_ci = matrix_ci.replace("timeout-minutes: 25", f"timeout-minutes: {base_limit}") + "# base\n"
		assert verdict_for(matrix_ci, base_ci) == "genuine"
	# Neither limit parses: the differing files decide.
	assert verdict_for(step_only_ci, step_only_ci) == "stale_workflow_timeout"


def test_classify_run_cli_forwards_the_stale_workflow_arguments():
	with mock.patch.object(HELPER, "classify_runner_shutdown", return_value="stale_workflow_timeout") as classifier, \
		contextlib.redirect_stdout(io.StringIO()) as output:
		HELPER.classify_run_cli(["--repo", "o/r", "--run-id", "7", "--stale-workflow-head", SHA,
			"--stale-workflow-base", "ai/issue-9"])
	assert output.getvalue() == "stale_workflow_timeout\n"
	assert classifier.call_args.kwargs["stale_workflow_head"] == SHA
	assert classifier.call_args.kwargs["stale_workflow_base"] == "ai/issue-9"


@pytest.mark.parametrize("extra", [
	["--stale-workflow-head", "nothex"], ["--stale-workflow-base", "a..b"], ["--stale-workflow-base", "-x"],
	["--stale-workflow-base", "a b"], ["--stale-workflow-head"],
])
def test_classify_run_cli_rejects_bad_stale_workflow_arguments(extra):
	with mock.patch.object(HELPER, "classify_runner_shutdown") as classifier, \
		contextlib.redirect_stdout(io.StringIO()) as output:
		HELPER.classify_run_cli(["--repo", "o/r", "--run-id", "7"] + extra)
	assert output.getvalue() == "unverified\n"
	classifier.assert_not_called()


# --- Budget timeout (issue #10440) ------------------------------------------

BUDGET_TIMEOUT = "The job has exceeded the maximum execution time of 20m0s"
BUDGET_BLOB, BUDGET_OTHER_BLOB = "3" * 40, "4" * 40
BUDGET_CI = ("jobs:\n  tests-system-python:\n    strategy:\n      fail-fast: false\n    runs-on: ubuntu-latest\n"
	"    timeout-minutes: 20\n    steps:\n      - run: x\n  lint:\n    timeout-minutes: 5\n")
BUDGET_RUN_ID = 46509172239


def budget_jobs(step_conclusion="cancelled"):
	# Modelled on run 46509172239 (PR #10404): tests-system-python (0) cut off
	# at its 20-minute limit with no failed step, `lint` failed only at its
	# require step, every other job green.
	system = dict(job("tests-system-python (0)", 1, "cancelled"), steps=[
		step("Set up job", "success"), step("Checkout repository", "success"),
		step("Run system-python tests", step_conclusion), step("Complete job", "success"),
	])
	lint = dict(job("lint", 9), steps=[
		step("Set up job", "success"), step("Require every CI job to succeed", "failure"),
		step("Complete job", "success"),
	])
	return [job("static-checks", 2, "success"), system, job("tests-system-python (1)", 3, "success"), lint]


def budget_annotations():
	return {
		1: [annotation(BUDGET_TIMEOUT), annotation(CANCELED)],
		9: [annotation("CI jobs that did not succeed: tests-system-python"),
			annotation("Process completed with exit code 1.")],
	}


def budget_issue(number=10413, subject="tests-system-python", association="OWNER", user_type="User",
		kind="job_duration", **extra):
	return {"number": number, "state": "open", "user": {"type": user_type}, "author_association": association,
		"body": f"`{subject}` is close to its limit.\n\n<!-- ai:ci-budget:v1 kind={kind} subject={subject} -->",
		**extra}


class BudgetGh:
	"""Fake `gh api` covering every read and write of this path."""

	def __init__(self, jobs=None, annotations=None, issues=None, files=None, completed=None, prs=None):
		import base64
		self.b64 = base64.b64encode
		self.jobs = budget_jobs() if jobs is None else jobs
		self.annotations = budget_annotations() if annotations is None else annotations
		self.issues = [budget_issue()] if issues is None else issues
		self.files = {SHA: (BUDGET_BLOB, BUDGET_CI), OLD_SHA: (BUDGET_BLOB, BUDGET_CI),
			"main": (BUDGET_BLOB, BUDGET_CI)} if files is None else files
		self.completed = completed or []
		self.prs = prs or []
		self.calls = []

	def __call__(self, argv, **_kwargs):
		self.calls.append(list(argv))
		endpoint = next(arg for arg in argv if arg.startswith("repos/"))
		repo = HELPER.SOURCE_REPO

		def ok(payload):
			return mock.Mock(returncode=0, stdout=json.dumps(payload))
		if endpoint.endswith("/rerun-failed-jobs"):
			return mock.Mock(returncode=0, stdout="HTTP/2.0 201 Created\n\n{}")
		if "/attempts/" in endpoint:
			return ok({"total_count": len(self.jobs), "jobs": self.jobs})
		if "/check-runs/" in endpoint:
			return ok(self.annotations.get(int(endpoint.split("/")[-2]) - 1000, []))
		if "/contents/" in endpoint:
			value = self.files[endpoint.split("?ref=", 1)[1]]
			if isinstance(value, Exception):
				return mock.Mock(returncode=1, stdout="")
			return ok({"sha": value[0], "encoding": "base64", "content": self.b64(value[1].encode()).decode()})
		if endpoint == f"repos/{repo}/issues":
			if isinstance(self.issues, Exception):
				return mock.Mock(returncode=1, stdout="")
			return ok(self.issues)
		if endpoint == f"repos/{repo}/actions/workflows/ci.yml/runs":
			status = next(arg.split("=", 1)[1] for arg in argv if arg.startswith("status="))
			runs = self.completed if status == "completed" else []
			return ok({"total_count": len(runs), "workflow_runs": runs})
		if endpoint.startswith(f"repos/{repo}/pulls"):
			return ok([self.prs])
		raise AssertionError(f"unexpected gh call {endpoint}")

	def count(self, marker):
		return sum(1 for argv in self.calls if any(marker in arg for arg in argv))

	def order(self):
		return [("issues" if arg.endswith("/issues") else "contents") for argv in self.calls for arg in argv
			if arg.startswith("repos/") and (arg.endswith("/issues") or "/contents/" in arg)]


def classify_budget(gh=None, stale=True, enabled=True, cache=None, base="main"):
	gh = gh or BudgetGh()
	details = {}
	with mock.patch.object(HELPER.subprocess, "run", side_effect=gh):
		verdict = HELPER.classify_runner_shutdown(HELPER.SOURCE_REPO, BUDGET_RUN_ID, stale_workflow_head=SHA,
			stale_workflow_base=base, stale_workflow_check=stale, budget_timeout_enabled=enabled,
			budget_issue_cache=cache, details=details)
	return verdict, gh, details


def test_budget_timeout_is_an_infra_verdict():
	assert "budget_timeout" in HELPER.INFRA_VERDICTS
	assert "stale_workflow_timeout" not in HELPER.INFRA_VERDICTS


@pytest.mark.parametrize("stale,order", [(True, ["contents", "contents", "issues"]),
	(False, ["issues", "contents", "contents"])])
def test_budget_timeout_with_a_matching_open_budget_issue(stale, order):
	verdict, gh, details = classify_budget(stale=stale)
	assert verdict == "budget_timeout"
	assert gh.count("/issues") == 1
	# In-run: the stale read comes first; sweep: the pair only after a match.
	assert gh.order() == order
	assert details == {"budget_jobs": ["tests-system-python"], "budget_issues": [10413]}


@pytest.mark.parametrize("issues", [
	[], [budget_issue(state="closed")], [budget_issue(subject="tests-hooks-and-orchestrator")],
	[budget_issue(subject="tests-system")], [budget_issue(association="NONE")],
	[budget_issue(association="CONTRIBUTOR")], [budget_issue(pull_request={"url": "x"})],
	[budget_issue(kind="gate_duration")], ValueError("unreadable"), {"not": "a list"},
])
def test_budget_timeout_fails_closed_without_a_matching_trusted_open_issue(issues):
	for stale in (True, False):
		verdict, gh, details = classify_budget(BudgetGh(issues=issues), stale=stale)
		assert verdict == "genuine"
		assert details == {}
		if not stale:
			assert gh.count("/contents/") == 0


def test_budget_timeout_bot_author_counts():
	verdict, _, _ = classify_budget(BudgetGh(issues=[budget_issue(association="NONE", user_type="Bot")]))
	assert verdict == "budget_timeout"


def test_budget_timeout_failed_step_or_other_red_job_is_genuine():
	verdict, gh, _ = classify_budget(BudgetGh(jobs=budget_jobs(step_conclusion="failure")))
	assert verdict == "genuine"
	assert gh.count("/issues") == 0
	jobs = budget_jobs() + [job("tests-hooks-and-orchestrator", 4)]
	annotations = {**budget_annotations(), 4: [annotation("AssertionError: boom")]}
	verdict, gh, _ = classify_budget(BudgetGh(jobs=jobs, annotations=annotations))
	assert verdict == "genuine"
	assert gh.count("/issues") == 0


def test_budget_timeout_stale_workflow_still_wins():
	files = {SHA: (BUDGET_BLOB, BUDGET_CI),
		"main": (BUDGET_OTHER_BLOB, BUDGET_CI.replace("timeout-minutes: 20", "timeout-minutes: 30"))}
	verdict, gh, _ = classify_budget(BudgetGh(files=files))
	assert verdict == "stale_workflow_timeout"
	assert gh.count("/issues") == 0


def test_flat_limit_branch_is_stale_against_a_base_with_a_droplet_limit():
	routed = BUDGET_CI.replace("timeout-minutes: 20", "timeout-minutes: ${{ (vars.X == 'true' && 60) || 20 }}")
	assert routed != BUDGET_CI
	verdict, _, _ = classify_budget(BudgetGh(files={SHA: (BUDGET_BLOB, BUDGET_CI), "main": (BUDGET_OTHER_BLOB, routed)}))
	assert verdict == "stale_workflow_timeout"
	verdict, _, _ = classify_budget(BudgetGh(files={SHA: (BUDGET_BLOB, routed), "main": (BUDGET_OTHER_BLOB, routed + "\n")}))
	assert verdict == "budget_timeout"


@pytest.mark.parametrize("stale", [True, False])
def test_budget_timeout_limits_that_differ_or_do_not_parse_are_genuine(stale):
	raised = {SHA: (BUDGET_BLOB, BUDGET_CI.replace("timeout-minutes: 20", "timeout-minutes: 30")),
		"main": (BUDGET_OTHER_BLOB, BUDGET_CI)}
	unparsed = {SHA: (BUDGET_BLOB, BUDGET_CI), "main": (BUDGET_OTHER_BLOB, "jobs:\n  other:\n    timeout-minutes: 5\n")}
	for files in (raised, unparsed):
		verdict, _, _ = classify_budget(BudgetGh(files=files), stale=stale)
		assert verdict == ("stale_workflow_timeout" if stale and files is unparsed else "genuine")


def test_budget_timeout_unreadable_workflow_in_the_sweep_is_genuine():
	files = {SHA: (BUDGET_BLOB, BUDGET_CI), "main": ValueError("x")}
	verdict, _, _ = classify_budget(BudgetGh(files=files), stale=False)
	assert verdict == "genuine"


def test_budget_timeout_switch_off_keeps_todays_verdict():
	verdict, gh, _ = classify_budget(enabled=False, stale=False)
	assert verdict == "genuine"
	assert gh.count("/issues") == 0
	verdict, gh, _ = classify_budget(enabled=False, stale=True)
	assert verdict == "genuine"
	assert gh.count("/issues") == 0


def test_budget_issue_cache_reads_once_including_failures():
	cache = {}
	for _ in range(2):
		verdict, gh, _ = classify_budget(cache=cache)
	assert verdict == "budget_timeout"
	assert gh.count("/issues") == 0
	cache = {}
	classify_budget(BudgetGh(issues=ValueError("x")), cache=cache)
	verdict, gh, _ = classify_budget(cache=cache)
	assert verdict == "genuine"
	assert gh.count("/issues") == 0


def test_open_budget_issue_numbers_parser():
	issues = [budget_issue(number=20), budget_issue(number=7), budget_issue(number=8, subject="lint"),
		budget_issue(number=3, association="NONE")]
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(issues))) as call:
		assert HELPER.open_budget_issue_numbers("o/r") == {"tests-system-python": 7, "lint": 8}
	argv = call.call_args.args[0]
	assert argv[4] == "repos/o/r/issues" and "labels=ai:ci-budget" in argv and "state=open" in argv
	for bad in ({"x": 1}, [1], "nope"):
		with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=json.dumps(bad))):
			with pytest.raises(ValueError, match="budget_issues_unreadable"):
				HELPER.open_budget_issue_numbers("o/r")


@pytest.mark.parametrize("raw,expected,warned", [
	(None, True, False), ("", True, False), ("TRUE", True, False), ("false", False, False), ("maybe", False, True),
])
def test_budget_timeout_flag_parser(raw, expected, warned):
	err = io.StringIO()
	with contextlib.redirect_stderr(err):
		assert HELPER.budget_timeout_rerun_enabled(raw) is expected
	assert ("::warning::" in err.getvalue()) is warned
	assert "maybe" not in err.getvalue()


def test_classify_run_cli_prints_the_budget_line_then_the_verdict(monkeypatch):
	argv = ["--repo", HELPER.SOURCE_REPO, "--run-id", str(BUDGET_RUN_ID), "--ignore-job", "final-ci-failed",
		"--stale-workflow-head", SHA, "--stale-workflow-base", "main"]
	monkeypatch.delenv("CI_BUDGET_TIMEOUT_RERUN_ENABLED", raising=False)
	output = io.StringIO()
	with mock.patch.object(HELPER.subprocess, "run", side_effect=BudgetGh()), contextlib.redirect_stdout(output):
		assert HELPER.classify_run_cli(argv) == 0
	assert output.getvalue() == (f"CI_BUDGET_TIMEOUT_RERUN verdict=budget_timeout run={BUDGET_RUN_ID} "
		"jobs=tests-system-python issues=10413 source=classify_run\nbudget_timeout\n")
	monkeypatch.setenv("CI_BUDGET_TIMEOUT_RERUN_ENABLED", "false")
	output = io.StringIO()
	with mock.patch.object(HELPER.subprocess, "run", side_effect=BudgetGh()), contextlib.redirect_stdout(output):
		HELPER.classify_run_cli(argv)
	assert output.getvalue() == "genuine\n"


def run_budget_sweep(prs, completed, gh=None, **kwargs):
	gh = gh or BudgetGh()
	gh.completed = completed
	gh.prs = [{"number": item["number"], "head": {"sha": item["head_sha"]}, "draft": False} for item in prs]
	output = io.StringIO()
	with mock.patch.object(HELPER.subprocess, "run", side_effect=gh), contextlib.redirect_stdout(output):
		HELPER.process(prs, HELPER.SOURCE_REPO, True, False, "", **kwargs)
	return output.getvalue().splitlines(), gh


def test_budget_timeout_replay_of_run_46509172239_reruns_once():
	lines, gh = run_budget_sweep([pr(number=10404, base_ref="main")],
		[final_run(number=10404, run_id=BUDGET_RUN_ID)])
	assert lines == [
		f"CI_CANCELLED_RERUN pr=10404 head={SHA} run={BUDGET_RUN_ID} action=rerun reason=budget_timeout final_ci=true",
		f"CI_BUDGET_TIMEOUT_RERUN verdict=budget_timeout run={BUDGET_RUN_ID} jobs=tests-system-python issues=10413 "
		"source=sweep action=rerun",
	]
	assert gh.count("/rerun-failed-jobs") == 1
	assert gh.count(f"/actions/runs/{BUDGET_RUN_ID}/rerun-failed-jobs") == 1
	assert gh.count("/issues") == 1
	# No second `CI [pr:10404]` dispatch and no full re-run.
	assert gh.count("/dispatches") == 0 and gh.count("/rerun") == 1
	assert not any("workflow" in argv[:3] for argv in gh.calls)


def test_budget_timeout_second_attempt_is_never_rerun():
	lines, gh = run_budget_sweep([pr(number=10404, base_ref="main")],
		[final_run(number=10404, run_id=BUDGET_RUN_ID, attempt=2)])
	assert lines == [f"CI_CANCELLED_RERUN pr=10404 head={SHA} run={BUDGET_RUN_ID} action=skip reason=already_retried final_ci=true"]
	assert gh.count("/rerun-failed-jobs") == 0


def test_budget_timeout_without_issue_in_the_sweep_is_other_conclusion():
	lines, gh = run_budget_sweep([pr(number=10404, base_ref="main")],
		[final_run(number=10404, run_id=BUDGET_RUN_ID)], gh=BudgetGh(issues=[]))
	assert lines == [f"CI_CANCELLED_RERUN pr=10404 head={SHA} run={BUDGET_RUN_ID} action=skip reason=other_conclusion final_ci=true"]
	assert gh.count("/rerun-failed-jobs") == 0
	assert gh.count("/contents/") == 0


def test_budget_issues_are_read_once_per_tick():
	prs = [pr(number=11, base_ref="main"), pr(sha=OLD_SHA, number=12, base_ref="main")]
	completed = [final_run(number=11, run_id=321), final_run(sha=OLD_SHA, number=12, run_id=322)]
	lines, gh = run_budget_sweep(prs, completed)
	assert [line for line in lines if line.startswith("CI_CANCELLED_RERUN")] == [
		f"CI_CANCELLED_RERUN pr=11 head={SHA} run=321 action=rerun reason=budget_timeout final_ci=true",
		f"CI_CANCELLED_RERUN pr=12 head={OLD_SHA} run=322 action=rerun reason=budget_timeout final_ci=true",
	]
	assert gh.count("/issues") == 1
	assert gh.count("/rerun-failed-jobs") == 2


@pytest.mark.parametrize("base_ref", [None, "", "a..b", "-x", "a b", 7])
def test_invalid_base_ref_or_switch_off_disables_budget_mode_in_the_sweep(base_ref):
	extra = {} if base_ref is None else {"base_ref": base_ref}
	lines, gh = run_budget_sweep([pr(number=10404, **extra)], [final_run(number=10404, run_id=BUDGET_RUN_ID)])
	assert "action=skip reason=other_conclusion" in lines[0]
	assert gh.count("/issues") == 0
	lines, gh = run_budget_sweep([pr(number=10404, base_ref="main")], [final_run(number=10404, run_id=BUDGET_RUN_ID)],
		budget_timeout_enabled=False)
	assert "action=skip reason=other_conclusion" in lines[0]
	assert gh.count("/issues") == 0


def test_sweep_never_runs_the_stale_check_itself():
	files = {SHA: (BUDGET_BLOB, BUDGET_CI),
		"main": (BUDGET_OTHER_BLOB, BUDGET_CI.replace("timeout-minutes: 20", "timeout-minutes: 30"))}
	lines, gh = run_budget_sweep([pr(number=10404, base_ref="main")], [final_run(number=10404, run_id=BUDGET_RUN_ID)],
		gh=BudgetGh(files=files))
	assert "action=skip reason=other_conclusion" in lines[0]
	assert gh.count("/rerun-failed-jobs") == 0


def test_workflows_forward_the_budget_timeout_flag():
	line = "CI_BUDGET_TIMEOUT_RERUN_ENABLED: ${{ vars.CI_BUDGET_TIMEOUT_RERUN_ENABLED || 'true' }}"
	for path in (".github/workflows/review_autofix_sweep.yml", ".github/workflows/ci.yml"):
		assert line in (ROOT / path).read_text(encoding="utf-8")


# The in-run deferral posts no marker: when the sweep's own check flips
# (issue closed, base limits changed, a read failed), the `final-ci-failed`
# job's deferral notice still re-runs the run once (issue #10440 review).

def budget_deferral_gh(notice_pr=10404, level="notice", **kwargs):
	jobs = budget_jobs() + [job("final-ci-failed", 6, "success")]
	annotations = {**budget_annotations(),
		6: [annotation(HELPER.BUDGET_DEFERRAL_NOTICE.format(number=notice_pr), level)]}
	return BudgetGh(jobs=jobs, annotations=annotations, **kwargs)


@pytest.mark.parametrize("kwargs", [
	{"issues": []}, {"issues": ValueError("unreadable")},
	{"files": {SHA: (BUDGET_BLOB, BUDGET_CI),
		"main": (BUDGET_OTHER_BLOB, BUDGET_CI.replace("timeout-minutes: 20", "timeout-minutes: 30"))}},
])
def test_budget_deferral_notice_reruns_when_the_sweep_check_flips(kwargs):
	lines, gh = run_budget_sweep([pr(number=10404, base_ref="main")],
		[final_run(number=10404, run_id=BUDGET_RUN_ID)], gh=budget_deferral_gh(**kwargs))
	assert lines == [
		f"CI_CANCELLED_RERUN pr=10404 head={SHA} run={BUDGET_RUN_ID} action=rerun reason=budget_timeout final_ci=true",
		f"CI_BUDGET_TIMEOUT_RERUN verdict=budget_timeout run={BUDGET_RUN_ID} jobs=tests-system-python issues=none "
		"source=sweep action=rerun",
	]
	assert gh.count("/rerun-failed-jobs") == 1
	assert gh.count("/check-runs/1006/") == 1


@pytest.mark.parametrize("notice_pr,level", [(999, "notice"), (10404, "warning")])
def test_budget_deferral_notice_for_another_pr_or_level_is_ignored(notice_pr, level):
	lines, gh = run_budget_sweep([pr(number=10404, base_ref="main")],
		[final_run(number=10404, run_id=BUDGET_RUN_ID)], gh=budget_deferral_gh(notice_pr, level, issues=[]))
	assert lines == [f"CI_CANCELLED_RERUN pr=10404 head={SHA} run={BUDGET_RUN_ID} action=skip reason=other_conclusion final_ci=true"]
	assert gh.count("/rerun-failed-jobs") == 0


def test_budget_deferral_notice_is_not_read_when_the_sweep_check_passes():
	_, gh = run_budget_sweep([pr(number=10404, base_ref="main")],
		[final_run(number=10404, run_id=BUDGET_RUN_ID)], gh=budget_deferral_gh())
	assert gh.count("/check-runs/1006/") == 0
	assert gh.count("/rerun-failed-jobs") == 1


def test_budget_deferral_notice_is_never_read_by_classify_run():
	gh = budget_deferral_gh(issues=[])
	verdict, gh, _ = classify_budget(gh)
	assert verdict == "genuine"
	assert gh.count("/check-runs/1006/") == 0


def test_budget_deferral_notice_matches_the_final_ci_failed_script():
	text = (ROOT / "scripts/review_final_ci_failed.sh").read_text(encoding="utf-8")
	assert 'echo "::notice::' + HELPER.BUDGET_DEFERRAL_NOTICE.format(number="${PR_NUMBER}") + '"' in text


@pytest.mark.parametrize("extra,kwargs", [
	({"base_ref": "main"}, {"budget_timeout_enabled": False}),
	({}, {}), ({"base_ref": "a..b"}, {}),
])
def test_budget_deferral_notice_reruns_when_the_budget_class_is_off_in_the_sweep(extra, kwargs):
	# The switch flipped to false, or the snapshot lost its base_ref, after
	# final-ci-failed deferred the run: the notice still re-runs it once.
	lines, gh = run_budget_sweep([pr(number=10404, **extra)],
		[final_run(number=10404, run_id=BUDGET_RUN_ID)], gh=budget_deferral_gh(), **kwargs)
	assert lines == [
		f"CI_CANCELLED_RERUN pr=10404 head={SHA} run={BUDGET_RUN_ID} action=rerun reason=budget_timeout final_ci=true",
		f"CI_BUDGET_TIMEOUT_RERUN verdict=budget_timeout run={BUDGET_RUN_ID} jobs=tests-system-python issues=none "
		"source=sweep action=rerun",
	]
	assert gh.count("/rerun-failed-jobs") == 1
	assert gh.count("/issues") == 0 and gh.count("/contents/") == 0


def test_budget_class_off_without_a_notice_keeps_the_skip():
	lines, gh = run_budget_sweep([pr(number=10404, base_ref="main")],
		[final_run(number=10404, run_id=BUDGET_RUN_ID)], gh=budget_deferral_gh(notice_pr=999),
		budget_timeout_enabled=False)
	assert lines == [f"CI_CANCELLED_RERUN pr=10404 head={SHA} run={BUDGET_RUN_ID} action=skip reason=other_conclusion final_ci=true"]
	assert gh.count("/rerun-failed-jobs") == 0 and gh.count("/issues") == 0


# --- classify-review-runner-lost (issue #10712) -----------------------------

def _review_lost_jobs():
	return {"total_count": 1, "jobs": [{"id": 1, "name": "codex-agent", "status": "completed", "conclusion": "failure",
		"check_run_url": "https://api.github.com/repos/o/r/check-runs/501"}]}


def _review_lost_fake(calls):
	def fake(argv, **_kwargs):
		calls.append(argv[4])
		if argv[4].endswith("/jobs"):
			return HELPER.subprocess.CompletedProcess(argv, 0, stdout=json.dumps(_review_lost_jobs()), stderr="")
		return HELPER.subprocess.CompletedProcess(argv, 0, stdout=json.dumps([{"annotation_level": "failure",
			"message": "The runner has received a shutdown signal. This can happen when the runner service is stopped."}]),
			stderr="")
	return fake


def test_classify_review_runner_lost_cli_reads_the_given_attempt():
	calls: list[str] = []
	output = io.StringIO()
	with mock.patch.object(HELPER.subprocess, "run", side_effect=_review_lost_fake(calls)), contextlib.redirect_stdout(output):
		assert HELPER.classify_review_runner_lost_cli(["--repo", "o/r", "--run-id", "77", "--attempt", "2"]) == 0
	assert output.getvalue() == "runner_lost\n"
	assert calls[0] == "repos/o/r/actions/runs/77/attempts/2/jobs"


def test_classify_review_runner_lost_reads_attempt_one_by_default():
	calls: list[str] = []
	with mock.patch.object(HELPER.subprocess, "run", side_effect=_review_lost_fake(calls)):
		assert HELPER.classify_review_runner_lost("o/r", 77) == "runner_lost"
	assert calls[0] == "repos/o/r/actions/runs/77/attempts/1/jobs"


@pytest.mark.parametrize("argv", [
	[], ["--repo", "o/r"], ["--repo", "o/r", "--run-id", "0"], ["--repo", "../r", "--run-id", "7"],
	["--repo", "o/r", "--run-id", "7", "--bogus"], ["--repo", "o/r", "--run-id", "7", "--attempt", "0"],
	["--repo", "o/r", "--run-id", "7", "--attempt"], ["--repo", "o/r", "--run-id", "7", "--ignore-job", "lint"],
])
def test_classify_review_runner_lost_cli_bad_arguments_print_unverified(argv):
	output = io.StringIO()
	with mock.patch.object(HELPER, "classify_review_runner_lost") as classifier, contextlib.redirect_stdout(output):
		assert HELPER.classify_review_runner_lost_cli(argv) == 0
	assert output.getvalue() == "unverified\n"
	classifier.assert_not_called()


def test_main_dispatches_classify_review_runner_lost(monkeypatch):
	monkeypatch.setattr(HELPER.sys, "argv", ["ci_cancelled_rerun.py", "classify-review-runner-lost", "--repo", "o/r",
		"--run-id", "5", "--attempt", "3"])
	output = io.StringIO()
	with mock.patch.object(HELPER, "classify_review_runner_lost", return_value="genuine") as classifier, \
		contextlib.redirect_stdout(output):
		with pytest.raises(SystemExit) as exit_info:
			HELPER.main()
	assert exit_info.value.code == 0
	assert output.getvalue() == "genuine\n"
	assert classifier.call_args.args == ("o/r", 5)
	assert classifier.call_args.kwargs["attempt"] == 3


def _review_cancelled_fake(calls, message):
	def fake(argv, **_kwargs):
		calls.append(argv[4])
		if argv[4].endswith("/jobs"):
			jobs = _review_lost_jobs()
			jobs["jobs"][0]["conclusion"] = "cancelled"
			return HELPER.subprocess.CompletedProcess(argv, 0, stdout=json.dumps(jobs), stderr="")
		return HELPER.subprocess.CompletedProcess(argv, 0, stdout=json.dumps([{"annotation_level": "failure",
			"message": message}]), stderr="")
	return fake


def test_classify_review_runner_lost_cli_judges_cancelled_jobs_when_none_failed():
	calls: list[str] = []
	output = io.StringIO()
	shutdown = "The runner has received a shutdown signal. This can happen when the runner service is stopped."
	with mock.patch.object(HELPER.subprocess, "run", side_effect=_review_cancelled_fake(calls, shutdown)), \
		contextlib.redirect_stdout(output):
		assert HELPER.classify_review_runner_lost_cli(["--repo", "o/r", "--run-id", "77"]) == 0
	assert output.getvalue() == "runner_lost\n"
	assert len(calls) == 2


def test_classify_review_runner_lost_manual_cancel_stays_genuine():
	calls: list[str] = []
	with mock.patch.object(HELPER.subprocess, "run", side_effect=_review_cancelled_fake(calls, "The operation was canceled.")):
		assert HELPER.classify_review_runner_lost("o/r", 77, include_cancelled_jobs=True) == "genuine"


def test_classify_review_runner_lost_poller_default_ignores_cancelled_jobs():
	calls: list[str] = []
	shutdown = "The runner has received a shutdown signal. This can happen when the runner service is stopped."
	with mock.patch.object(HELPER.subprocess, "run", side_effect=_review_cancelled_fake(calls, shutdown)):
		assert HELPER.classify_review_runner_lost("o/r", 77) == "unverified"
	assert len(calls) == 1


# ---------------------------------------------------------------------------
# failing-test-files (issue #11000): the review-blocked judge's base sync
# names the test files that failed on a red head.
# ---------------------------------------------------------------------------


FTF_LOG = (
	b"2026-12-09T06:30:00.1Z FAILED tests/test_heal_isolated_editor.py::test_implement_workflow_maps_exit_43_to_repro_not_fixed"
	b" - AssertionError\n"
	b"2026-12-09T06:30:00.2Z FAILED tests/test_b.py::test_two - x\n"
	b"2026-12-09T06:30:00.3Z FAILED ../tests/evil.py::test_x - x\n"
	b"2026-12-09T06:30:00.4Z ##[error]Process completed with exit code 1.\n"
)


def _ftf(argv, logs=None, jobs=None, log_rc=0):
	"""Runs failing_test_files_cli with gh mocked; returns (stdout lines, stderr, gh calls)."""
	logs = logs or {}
	calls = []

	def fake_run(cmd, **_kwargs):
		calls.append(cmd)
		if cmd[:3] == ["gh", "api", "-X"]:
			run_id = cmd[4].split("/actions/runs/")[1].split("/")[0]
			return mock.Mock(returncode=0, stdout=json.dumps({"jobs": (jobs or {}).get(run_id, [])}), stderr="")
		job_id = cmd[2].split("/actions/jobs/")[1].split("/")[0]
		# The runners' gh refuses a job log (ANSI codes) without the flag.
		if "--allow-escape-sequences" not in cmd:
			return mock.Mock(returncode=1, stdout=b"", stderr=b"use `--allow-escape-sequences` to show the response")
		return mock.Mock(returncode=log_rc, stdout=logs.get(job_id, b""), stderr=b"")

	out, err = io.StringIO(), io.StringIO()
	with mock.patch.object(HELPER.subprocess, "run", side_effect=fake_run), \
			contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
		assert HELPER.failing_test_files_cli(argv) == 0
	return [line for line in out.getvalue().splitlines() if line], err.getvalue(), calls


def test_failing_test_files_reads_the_given_job_logs():
	lines, err, calls = _ftf(["--repo", "o/r", "--job-id", "901", "--job-id", "902"], logs={"901": FTF_LOG})
	assert lines == ["tests/test_b.py", "tests/test_heal_isolated_editor.py"]
	assert [call[2] for call in calls] == ["repos/o/r/actions/jobs/901/logs", "repos/o/r/actions/jobs/902/logs"]
	assert "FAILING_TEST_FILES jobs=2 unreadable=0 files=2" in err


def test_failing_test_files_reads_at_most_three_logs():
	argv = ["--repo", "o/r"] + [arg for job in range(1, 6) for arg in ("--job-id", str(job))]
	_, err, calls = _ftf(argv)
	assert len(calls) == 3 and "jobs=3" in err


def test_failing_test_files_run_fallback_drops_aggregates_and_caps_runs():
	jobs = {
		"500": [
			{"id": 1, "name": "lint", "conclusion": "failure"},
			{"id": 2, "name": "tests (1)", "conclusion": "failure"},
			{"id": 3, "name": "tests (2)", "conclusion": "success"},
		],
		"501": [{"id": 4, "name": "tests (3)", "conclusion": "failure"}],
	}
	lines, err, calls = _ftf(["--repo", "o/r", "--run-id", "500", "--run-id", "501", "--run-id", "502"],
		logs={"2": FTF_LOG}, jobs=jobs)
	listings = [call for call in calls if call[:3] == ["gh", "api", "-X"]]
	assert [call[4] for call in listings] == ["repos/o/r/actions/runs/500/jobs", "repos/o/r/actions/runs/501/jobs"]
	reads = [call[2] for call in calls if call[:3] != ["gh", "api", "-X"]]
	assert reads == ["repos/o/r/actions/jobs/2/logs", "repos/o/r/actions/jobs/4/logs"]
	assert "tests/test_heal_isolated_editor.py" in lines and "jobs=2" in err


def test_failing_test_files_unreadable_or_oversized_log_prints_nothing():
	lines, err, _ = _ftf(["--repo", "o/r", "--job-id", "901"], logs={"901": FTF_LOG}, log_rc=1)
	assert lines == [] and "unreadable=1 files=0" in err
	with mock.patch.object(HELPER, "INHERITED_MAX_LOG_BYTES", 10):
		lines, err, _ = _ftf(["--repo", "o/r", "--job-id", "901"], logs={"901": FTF_LOG})
	assert lines == [] and "unreadable=1" in err


def test_failing_test_files_rejects_invalid_input_without_api_calls():
	for argv in (["--repo", "o/r/x", "--job-id", "1"], ["--repo", "../r", "--job-id", "1"],
			["--repo", "o/r", "--job-id", "0"], ["--repo", "o/r", "--job-id", "1x"], ["--repo", "o/r", "--bogus", "1"],
			["--repo"]):
		lines, err, calls = _ftf(argv)
		assert lines == [] and calls == [] and "reason=invalid_input" in err, argv


def test_job_failing_tests_keeps_its_results():
	heal = HELPER._heal_lib()
	assert heal is not None
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=FTF_LOG)):
		tests, complete = HELPER.job_failing_tests("o/r", 901, heal)
	assert complete is True
	assert "tests/test_b.py::test_two" in tests and "test_two" in tests
	with mock.patch.object(HELPER.subprocess, "run", return_value=mock.Mock(returncode=1, stdout=b"")):
		with pytest.raises(ValueError):
			HELPER.job_failing_tests("o/r", 901, heal)


# --- Self-hosted final CI (issue #11421) ---------------------------------------

BACKSTOP_NOW = int(datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc).timestamp())
BACKSTOP_SHA = "c" * 40
BACKSTOP_HEADS = {7: BACKSTOP_SHA}


def _iso_at(epoch):
	return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _final_run(run_id=500, *, status="queued", age_minutes=30, attempt=1, conclusion=None, title="CI [pr:7]"):
	return {"id": run_id, "event": "workflow_dispatch", "path": ".github/workflows/ci.yml", "run_attempt": attempt,
		"display_title": title, "status": status, "conclusion": conclusion, "created_at": _iso_at(BACKSTOP_NOW - age_minutes * 60),
		"head_sha": BACKSTOP_SHA}


def _droplet_job(run_id=500, *, status="queued", age_minutes=30, conclusion=None, steps=None, job_id=1):
	return {"id": job_id, "name": "tests-system-python (0)", "status": status, "conclusion": conclusion, "run_attempt": 1,
		"labels": [f"do-runner-ci-{run_id}"], "created_at": _iso_at(BACKSTOP_NOW - age_minutes * 60), "steps": steps or []}


def _backstop(active=(), completed=(), jobs=None, dry_run=False, minutes=20, repo=None, cancel_ok=True, state="completed", rerun_ok=True,
		heads=BACKSTOP_HEADS, blocker=""):
	output = io.StringIO()
	jobs = jobs if jobs is not None else {}
	HELPER._RERUN_SENT_RUN_IDS.clear()
	with mock.patch.object(HELPER, "_ci_latest_jobs_any_status", side_effect=lambda r, run_id: jobs.get(run_id, [])) as reads, \
		mock.patch.object(HELPER, "cancel_ci_run", return_value=cancel_ok) as cancel, \
		mock.patch.object(HELPER, "_ci_run_state", return_value={"status": state}), \
		mock.patch.object(HELPER, "_ci_backstop_rerun_blocker", return_value=blocker), \
		mock.patch.object(HELPER, "rerun_failed_jobs", return_value=rerun_ok) as post, contextlib.redirect_stdout(output):
		HELPER.ci_self_hosted_backstop(repo or HELPER.SOURCE_REPO, list(active), list(completed), BACKSTOP_NOW, dry_run, minutes, sleep=lambda _s: None, heads=heads)
	return output.getvalue().splitlines(), reads, cancel, post


def test_backstop_reroutes_a_run_stuck_on_its_droplet_label():
	lines, reads, cancel, post = _backstop(active=[_final_run()], jobs={500: [_droplet_job()]})
	assert lines == ["CI_SELF_HOSTED_BACKSTOP run=500 outcome=rerouted reason=queue_timeout queued_jobs=1"]
	cancel.assert_called_once_with(HELPER.SOURCE_REPO, 500)
	post.assert_called_once_with(HELPER.SOURCE_REPO, 500)


def test_backstop_counts_the_runs_4gb_droplet_label():
	"""Jobs routed to the run's -4gb label are rerouted and re-run like full-size ones."""
	small = {**_droplet_job(), "labels": ["do-runner-ci-500-4gb"]}
	lines, reads, cancel, post = _backstop(active=[_final_run()], jobs={500: [small]})
	assert lines == ["CI_SELF_HOSTED_BACKSTOP run=500 outcome=rerouted reason=queue_timeout queued_jobs=1"]
	run = _final_run(status="completed", conclusion="cancelled", age_minutes=40)
	unserved = {**_droplet_job(status="completed", conclusion="cancelled"), "labels": ["do-runner-ci-500-4gb"]}
	lines, reads, cancel, post = _backstop(completed=[run], jobs={500: [unserved]})
	assert lines == ["CI_SELF_HOSTED_BACKSTOP run=500 outcome=rerun_sent reason=cancelled_unserved"]
	# Another run's label or an unknown suffix is not this run's droplet route.
	for label in ("do-runner-ci-501-4gb", "do-runner-ci-500-2gb"):
		lines, reads, cancel, post = _backstop(active=[_final_run()], jobs={500: [{**_droplet_job(), "labels": [label]}]})
		assert lines == [] and not cancel.called


def test_backstop_leaves_a_run_alone_while_a_droplet_serves_it():
	"""`max-parallel` legs wait for the first ones; run 51033115392 was cancelled with 39 jobs running."""
	running = _droplet_job(status="in_progress", job_id=2)
	lines, reads, cancel, post = _backstop(active=[_final_run(status="in_progress")], jobs={500: [_droplet_job(), running]})
	assert lines == ["CI_SELF_HOSTED_BACKSTOP run=500 outcome=skipped reason=run_busy queued_jobs=1"]
	assert not cancel.called and not post.called
	# A job running on a GitHub-hosted runner says nothing about the droplets.
	lines, reads, cancel, post = _backstop(active=[_final_run(status="in_progress")], jobs={500: [_droplet_job(), {**running, "labels": ["ubuntu-26.04"]}]})
	assert cancel.called


def test_backstop_skips_young_hosted_or_other_repo_runs():
	lines, reads, cancel, post = _backstop(active=[_final_run(age_minutes=10)], jobs={500: [_droplet_job(age_minutes=10)]})
	assert lines == [] and reads.call_count == 0 and not cancel.called
	hosted_job = {**_droplet_job(), "labels": ["ubuntu-26.04"]}
	lines, reads, cancel, post = _backstop(active=[_final_run()], jobs={500: [hosted_job]})
	assert lines == [] and not cancel.called
	lines, reads, cancel, post = _backstop(active=[_final_run(attempt=2)], jobs={500: [_droplet_job()]})
	assert reads.call_count == 0 and not cancel.called
	lines, reads, cancel, post = _backstop(active=[_final_run()], jobs={500: [_droplet_job()]}, repo="o/r")
	assert lines == [] and reads.call_count == 0


def test_backstop_leaves_the_rerun_to_a_later_tick_until_the_run_completed():
	lines, reads, cancel, post = _backstop(active=[_final_run()], jobs={500: [_droplet_job()]}, state="in_progress")
	assert lines == ["CI_SELF_HOSTED_BACKSTOP run=500 outcome=rerouted reason=rerun_pending queued_jobs=1"]
	assert not post.called


def test_backstop_reads_at_most_five_runs_per_tick():
	runs = [_final_run(run_id) for run_id in range(501, 508)]
	jobs = {run_id: [_droplet_job(run_id)] for run_id in range(501, 508)}
	lines, reads, cancel, post = _backstop(active=runs, jobs=jobs, dry_run=True)
	assert reads.call_count == HELPER.CI_SELF_HOSTED_BACKSTOP_MAX_RUNS == 5
	assert sum("reason=tick_cap" in line for line in lines) == 2
	assert not cancel.called and not post.called


def test_backstop_sends_the_missing_rerun_for_a_cancelled_unserved_run_once():
	run = _final_run(status="completed", conclusion="cancelled", age_minutes=40)
	unserved = _droplet_job(status="completed", conclusion="cancelled")
	lines, reads, cancel, post = _backstop(completed=[run], jobs={500: [unserved]})
	assert lines == ["CI_SELF_HOSTED_BACKSTOP run=500 outcome=rerun_sent reason=cancelled_unserved"]
	post.assert_called_once_with(HELPER.SOURCE_REPO, 500)
	# A job that ran steps was a real cancellation, not a reroute.
	ran = _droplet_job(status="completed", conclusion="cancelled", steps=[{"name": "Set up job"}])
	lines, reads, cancel, post = _backstop(completed=[run], jobs={500: [ran]})
	assert lines == [] and not post.called
	# Attempt 2 exists: never re-run twice.
	lines, reads, cancel, post = _backstop(completed=[{**run, "run_attempt": 2}], jobs={500: [unserved]})
	assert reads.call_count == 0 and not post.called
	# Re-run already sent by the per-PR loop this tick.
	output = io.StringIO()
	with mock.patch.object(HELPER, "_ci_latest_jobs_any_status", return_value=[unserved]) as reads2, \
		mock.patch.object(HELPER, "rerun_failed_jobs") as post2, contextlib.redirect_stdout(output):
		HELPER._RERUN_SENT_RUN_IDS.add(500)
		HELPER.ci_self_hosted_backstop(HELPER.SOURCE_REPO, [], [run], BACKSTOP_NOW, False, 20, sleep=lambda _s: None, heads=BACKSTOP_HEADS)
	HELPER._RERUN_SENT_RUN_IDS.clear()
	assert reads2.call_count == 0 and not post2.called


@pytest.mark.parametrize(
	("heads", "reason"),
	[({7: "d" * 40}, "superseded_head"), ({}, "superseded_head"), (None, "heads_unavailable")],
)
def test_backstop_never_reruns_a_superseded_closed_or_unknown_head(heads, reason):
	"""ci-final-pr-<n> cancels a superseded head's queued jobs too; its attempt 2 would cancel the current head's final CI."""
	run = _final_run(status="completed", conclusion="cancelled", age_minutes=40)
	unserved = _droplet_job(status="completed", conclusion="cancelled")
	lines, reads, cancel, post = _backstop(completed=[run], jobs={500: [unserved]}, heads=heads)
	assert lines == [f"CI_SELF_HOSTED_BACKSTOP run=500 outcome=skipped reason={reason}"]
	assert reads.call_count == 0 and not post.called


def test_backstop_main_lists_completed_runs_and_heads_without_process_listings():
	run = _final_run(status="completed", conclusion="cancelled", age_minutes=40)
	listings = {"queued": [], "in_progress": [], "pending": [], "completed": [run]}
	HELPER._CI_BACKSTOP_LISTINGS.clear()
	with mock.patch.object(HELPER.time, "time", return_value=BACKSTOP_NOW), \
		mock.patch.object(HELPER, "list_runs", side_effect=lambda _r, status: listings[status]) as lister, \
		mock.patch.object(HELPER, "current_pr_heads", return_value=BACKSTOP_HEADS) as heads, \
		mock.patch.object(HELPER, "ci_self_hosted_backstop") as backstop, contextlib.redirect_stdout(io.StringIO()):
		HELPER.ci_self_hosted_backstop_main(HELPER.SOURCE_REPO, False)
	assert sorted(call.args[1] for call in lister.call_args_list) == ["completed", "in_progress", "pending", "queued"]
	heads.assert_called_once_with(HELPER.SOURCE_REPO)
	assert backstop.call_args.args[2] == [run] and backstop.call_args.kwargs["heads"] == BACKSTOP_HEADS
	# No recent cancelled final CI: no heads read.
	listings["completed"] = []
	with mock.patch.object(HELPER, "list_runs", side_effect=lambda _r, status: listings[status]), \
		mock.patch.object(HELPER, "current_pr_heads") as heads2, \
		mock.patch.object(HELPER, "ci_self_hosted_backstop"), contextlib.redirect_stdout(io.StringIO()):
		HELPER.ci_self_hosted_backstop_main(HELPER.SOURCE_REPO, False)
	assert not heads2.called


@pytest.mark.parametrize(("raw", "expected"), [(None, 20), ("", 20), ("45", 45), ("4", 20), ("601", 20), ("x", 20)])
def test_backstop_minutes_are_clamped_to_the_default(raw, expected):
	with contextlib.redirect_stdout(io.StringIO()):
		assert HELPER.ci_self_hosted_backstop_minutes(raw) == expected


def _timing_job(name, created, started, labels=("ubuntu-26.04",)):
	return {"id": abs(hash(name)) % 10_000 + 1, "name": name, "status": "completed", "conclusion": "success",
		"labels": list(labels), "created_at": _iso_at(created) if created is not None else None,
		"started_at": _iso_at(started) if started is not None else None}


def test_ci_run_timing_line_percentiles_and_routes():
	t0 = BACKSTOP_NOW
	jobs = [
		_timing_job("static-checks", t0, t0 + 10, labels=("do-runner-ci-9",)),
		_timing_job("tests-a", t0 + 100, t0 + 200, labels=("do-runner-ci-9",)),
		_timing_job("tests-b", t0 + 100, t0 + 400),
		_timing_job("tests-c", t0 + 100, None),
		_timing_job("lint", t0 + 900, t0 + 1000),
	]
	line = HELPER.ci_run_timing_line(9, 1, "workflow_dispatch", True, jobs, t0)
	assert line == ("CI_RUN_TIMING run=9 attempt=1 event=workflow_dispatch route=self_hosted jobs=3 self_hosted_jobs=2 "
		"queue_wait_p50_s=100 queue_wait_p90_s=300 queue_wait_max_s=300 first_job_start_s=10 wall_s=1000")
	assert "route=rerouted" in HELPER.ci_run_timing_line(9, 2, "workflow_dispatch", True, jobs, t0)
	assert "route=hosted" in HELPER.ci_run_timing_line(9, 1, "push", False, jobs, t0)


def test_ci_run_timing_cli_never_fails():
	output = io.StringIO()
	with mock.patch.object(HELPER, "_ci_latest_jobs_any_status", side_effect=ValueError("jobs_unreadable")), \
		contextlib.redirect_stdout(output):
		assert HELPER.ci_run_timing_cli(["--repo", "o/r", "--run-id", "9", "--attempt", "1"]) == 0
	assert output.getvalue().strip() == "CI_RUN_TIMING run=9 outcome=unavailable"
	output = io.StringIO()
	with contextlib.redirect_stdout(output):
		assert HELPER.ci_run_timing_cli(["--repo", "o/r", "--run-id", "x; rm", "--attempt", "1"]) == 0
	assert "outcome=unavailable reason=invalid_input" in output.getvalue()
	output = io.StringIO()
	t0 = BACKSTOP_NOW
	with mock.patch.object(HELPER, "_ci_latest_jobs_any_status", return_value=[_timing_job("lint", t0, t0 + 60)]), \
		mock.patch.object(HELPER, "_ci_run_state", return_value={"created_at": _iso_at(t0)}), \
		mock.patch.dict(HELPER.os.environ, {"CI_RUN_TIMING_EVENT": "push", "CI_RUN_TIMING_SELF_HOSTED_REQUESTED": "false"}), \
		contextlib.redirect_stdout(output):
		assert HELPER.ci_run_timing_cli(["--repo", "o/r", "--run-id", "9", "--attempt", "1"]) == 0
	assert output.getvalue().startswith("CI_RUN_TIMING run=9 attempt=1 event=push route=hosted jobs=0 ")
	assert "wall_s=60" in output.getvalue()


@pytest.mark.parametrize("heads", [{7: "d" * 40}, {}, None])
def test_backstop_active_arm_cancels_but_never_reruns_a_superseded_or_unknown_head(heads):
	"""Issue #11421: an attempt 2 of an old head would cancel the current head's final CI (ci-final-pr-<n>)."""
	lines, reads, cancel, post = _backstop(active=[_final_run()], jobs={500: [_droplet_job()]}, heads=heads)
	cancel.assert_called_once_with(HELPER.SOURCE_REPO, 500)
	assert not post.called
	assert lines == ["CI_SELF_HOSTED_BACKSTOP run=500 outcome=rerouted reason=rerun_pending queued_jobs=1"]


def test_backstop_main_keeps_the_completed_arm_when_an_active_listing_is_truncated():
	run = _final_run(status="completed", conclusion="cancelled", age_minutes=40)

	def lister(_repo, status):
		if status == "queued":
			raise ValueError("listing_truncated")
		return [run] if status == "completed" else []

	HELPER._CI_BACKSTOP_LISTINGS.clear()
	output = io.StringIO()
	with mock.patch.object(HELPER.time, "time", return_value=BACKSTOP_NOW), \
		mock.patch.object(HELPER, "list_runs", side_effect=lister), \
		mock.patch.object(HELPER, "current_pr_heads", return_value=BACKSTOP_HEADS), \
		mock.patch.object(HELPER, "ci_self_hosted_backstop") as backstop, contextlib.redirect_stdout(output):
		HELPER.ci_self_hosted_backstop_main(HELPER.SOURCE_REPO, False)
	assert "outcome=failed reason=listing_unavailable status=queued detail=listing_truncated" in output.getvalue()
	assert backstop.called and backstop.call_args.args[2] == [run]


def test_backstop_main_reads_heads_for_a_stuck_active_run_without_process_listings():
	"""Issue #11421: without process() listings, a stuck run's same-tick re-run still gets a head map."""
	run = _final_run()
	listings = {"queued": [run], "in_progress": [], "pending": [], "completed": []}
	HELPER._CI_BACKSTOP_LISTINGS.clear()
	with mock.patch.object(HELPER.time, "time", return_value=BACKSTOP_NOW), \
		mock.patch.object(HELPER, "list_runs", side_effect=lambda _r, status: listings[status]), \
		mock.patch.object(HELPER, "current_pr_heads", return_value=BACKSTOP_HEADS) as heads, \
		mock.patch.object(HELPER, "ci_self_hosted_backstop") as backstop, contextlib.redirect_stdout(io.StringIO()):
		HELPER.ci_self_hosted_backstop_main(HELPER.SOURCE_REPO, False)
	heads.assert_called_once_with(HELPER.SOURCE_REPO)
	assert backstop.call_args.kwargs["heads"] == BACKSTOP_HEADS
	# A young active run (below the threshold) needs no heads read.
	listings["queued"] = [_final_run(age_minutes=10)]
	with mock.patch.object(HELPER.time, "time", return_value=BACKSTOP_NOW), \
		mock.patch.object(HELPER, "list_runs", side_effect=lambda _r, status: listings[status]), \
		mock.patch.object(HELPER, "current_pr_heads") as heads2, \
		mock.patch.object(HELPER, "ci_self_hosted_backstop"), contextlib.redirect_stdout(io.StringIO()):
		HELPER.ci_self_hosted_backstop_main(HELPER.SOURCE_REPO, False)
	assert not heads2.called


def test_backstop_completed_arm_window_covers_a_long_threshold():
	"""A run cancelled under a 180-minute threshold is older than 2 hours on the next tick and still gets its re-run."""
	run = _final_run(status="completed", conclusion="cancelled", age_minutes=200)
	unserved = _droplet_job(status="completed", conclusion="cancelled")
	lines, _reads, _cancel, post = _backstop(completed=[run], jobs={500: [unserved]}, minutes=180)
	assert lines == ["CI_SELF_HOSTED_BACKSTOP run=500 outcome=rerun_sent reason=cancelled_unserved"]
	post.assert_called_once_with(HELPER.SOURCE_REPO, 500)
	# The default threshold keeps the 2-hour window.
	lines, _reads, _cancel, post = _backstop(completed=[run], jobs={500: [unserved]}, minutes=20)
	assert lines == [] and not post.called
	assert HELPER._ci_backstop_recent_seconds(20) == HELPER.CI_SELF_HOSTED_BACKSTOP_RECENT_SECONDS
	assert HELPER._ci_backstop_recent_seconds(600) == 600 * 60 + 3600


@pytest.mark.parametrize("where", ["active", "completed"])
def test_backstop_completed_arm_skips_a_run_with_a_newer_final_ci_on_its_head(where):
	"""Issue #11421: an attempt 2 of the older run would cancel the newer one (ci-final-pr-<n>, cancel-in-progress)."""
	run = _final_run(status="completed", conclusion="cancelled", age_minutes=40)
	unserved = _droplet_job(status="completed", conclusion="cancelled")
	newer = _final_run(501, status="queued" if where == "active" else "completed", age_minutes=10,
		conclusion=None if where == "active" else "success", title="CI [pr:7] [delta]")
	kwargs = {"active": [newer], "completed": [run]} if where == "active" else {"completed": [run, newer]}
	lines, reads, _cancel, post = _backstop(jobs={500: [unserved]}, **kwargs)
	assert "CI_SELF_HOSTED_BACKSTOP run=500 outcome=skipped reason=newer_run_on_head" in lines
	assert not post.called and all(call.args[1] != 500 for call in reads.call_args_list)
	# An older final CI on the same head does not block the re-run.
	older = _final_run(499, status="completed", conclusion="cancelled", age_minutes=50, attempt=2)
	lines, _reads, _cancel, post = _backstop(completed=[run, older], jobs={500: [unserved]})
	assert lines == ["CI_SELF_HOSTED_BACKSTOP run=500 outcome=rerun_sent reason=cancelled_unserved"]


def test_backstop_active_arm_defers_the_rerun_when_a_newer_final_ci_exists():
	newer = _final_run(501, status="completed", conclusion="success", age_minutes=5)
	lines, _reads, cancel, post = _backstop(active=[_final_run()], completed=[newer], jobs={500: [_droplet_job()]})
	cancel.assert_called_once_with(HELPER.SOURCE_REPO, 500)
	assert not post.called
	assert lines == ["CI_SELF_HOSTED_BACKSTOP run=500 outcome=rerouted reason=rerun_pending queued_jobs=1"]


def test_backstop_main_fallback_listing_drops_wedged_queued_runs():
	run = _final_run()
	wedged = _final_run(502)
	listings = {"queued": [run, wedged], "in_progress": [], "pending": [], "completed": []}
	HELPER._CI_BACKSTOP_LISTINGS.clear()
	with mock.patch.object(HELPER.time, "time", return_value=BACKSTOP_NOW), \
		mock.patch.object(HELPER, "list_runs", side_effect=lambda _r, status: listings[status]), \
		mock.patch.object(HELPER, "_is_wedged_queued", side_effect=lambda item, _now, _guard: item["id"] == 502), \
		mock.patch.object(HELPER, "current_pr_heads", return_value=BACKSTOP_HEADS), \
		mock.patch.object(HELPER, "ci_self_hosted_backstop") as backstop, contextlib.redirect_stdout(io.StringIO()):
		HELPER.ci_self_hosted_backstop_main(HELPER.SOURCE_REPO, False)
	assert backstop.call_args.args[1] == [run]


def test_backstop_newer_final_ci_of_another_pr_on_the_same_head_does_not_block_the_rerun():
	"""Issue #11421: ci-final-pr-<n> is keyed by PR number, so another PR's newer run on the same SHA is never cancelled."""
	run = _final_run(status="completed", conclusion="cancelled", age_minutes=40)
	unserved = _droplet_job(status="completed", conclusion="cancelled")
	other_pr = _final_run(501, status="queued", age_minutes=10, title="CI [pr:8]")
	lines, _reads, _cancel, post = _backstop(active=[other_pr], completed=[run], jobs={500: [unserved]})
	assert lines == ["CI_SELF_HOSTED_BACKSTOP run=500 outcome=rerun_sent reason=cancelled_unserved"]
	post.assert_called_once_with(HELPER.SOURCE_REPO, 500)


def test_backstop_same_pr_run_without_created_at_counts_as_newer():
	"""Fail closed: a same-PR, same-head final CI that cannot be ordered blocks the re-run."""
	run = _final_run(status="completed", conclusion="cancelled", age_minutes=40)
	unserved = _droplet_job(status="completed", conclusion="cancelled")
	unordered = {**_final_run(499, status="queued"), "created_at": None}
	lines, _reads, _cancel, post = _backstop(active=[unordered], completed=[run], jobs={500: [unserved]})
	assert lines == ["CI_SELF_HOSTED_BACKSTOP run=500 outcome=skipped reason=newer_run_on_head"]
	assert not post.called


@pytest.mark.parametrize("newer, others, returncode, expected", [
	({"status": "in_progress"}, True, 0, "newer_run_on_head"),
	({"status": "completed", "conclusion": "success"}, True, 0, "newer_run_on_head"),
	({"status": "in_progress", "display_title": "CI [pr:8]"}, True, 0, ""),
	(None, True, 0, ""),
	(None, False, 0, "newer_run_unreadable"),
	(None, True, 1, "newer_run_unreadable"),
	({"id": 500, "run_attempt": 2, "status": "in_progress"}, False, 0, "already_rerun"),
])
def test_backstop_rerun_blocker_reads_the_heads_runs_again(newer, others, returncode, expected):
	run = _final_run(status="completed", conclusion="cancelled", age_minutes=60)
	listed = ([{**_final_run(501, age_minutes=58), **newer}] if newer else []) + ([run] if others else [])
	answer = mock.Mock(returncode=returncode, stdout=json.dumps({"total_count": len(listed), "workflow_runs": listed}))
	with mock.patch.object(HELPER.subprocess, "run", return_value=answer) as call:
		assert HELPER._ci_backstop_rerun_blocker(HELPER.SOURCE_REPO, run) == expected
	assert f"head_sha={BACKSTOP_SHA}" in call.call_args.args[0]


@pytest.mark.parametrize("other, wedged, expected", [
	({"status": "in_progress"}, False, "active_run_on_head"),
	({"status": "queued"}, False, "active_run_on_head"),
	({"status": "in_progress", "display_title": "CI [pr:7] [delta]"}, False, "active_run_on_head"),
	({"status": "queued"}, True, ""),
	({"status": "completed", "conclusion": "failure"}, False, ""),
	({"status": "completed", "conclusion": "cancelled"}, False, ""),
	({"status": "completed", "conclusion": "success", "updated_at": _iso_at(BACKSTOP_NOW - 5 * 60)}, False, "passed_run_on_head"),
	({"status": "completed", "conclusion": "success", "updated_at": _iso_at(BACKSTOP_NOW - 5 * 60),
		"display_title": "CI [pr:7] [delta]"}, False, "passed_run_on_head"),
	# Finished in the same second the cancelled run was created: cannot be ordered, so the re-run is sent.
	({"status": "completed", "conclusion": "success", "updated_at": _iso_at(BACKSTOP_NOW - 26 * 60)}, False, ""),
	({"status": "completed", "conclusion": "success", "updated_at": _iso_at(BACKSTOP_NOW - 26 * 60 + 1)}, False, "passed_run_on_head"),
	({"status": "completed", "conclusion": "success", "updated_at": _iso_at(BACKSTOP_NOW - 5 * 60),
		"display_title": "CI [pr:8]"}, False, ""),
	({"status": "completed", "conclusion": "success", "updated_at": _iso_at(BACKSTOP_NOW - 5 * 60),
		"head_sha": "d" * 40}, False, ""),
	# Issue #12275: an older success the forced unposted run was dispatched over.
	({"status": "completed", "conclusion": "success", "created_at": _iso_at(BACKSTOP_NOW - 90 * 60),
		"updated_at": _iso_at(BACKSTOP_NOW - 60 * 60)}, False, ""),
	({"status": "completed", "conclusion": "success"}, False, ""),
	({"status": "completed", "conclusion": "success", "updated_at": "not-a-date"}, False, ""),
	({"status": "in_progress", "display_title": "CI [pr:8]"}, False, ""),
	({"status": "in_progress", "head_sha": "d" * 40}, False, ""),
])
def test_backstop_rerun_blocker_keeps_an_older_live_run_of_the_same_pr(other, wedged, expected):
	"""1 Jan 2027, PR 12815: two final runs dispatched in the same second; the re-run of the cancelled one cancelled the live, older one."""
	run = _final_run(status="completed", conclusion="cancelled", age_minutes=26)
	listed = [run, {**_final_run(499, age_minutes=26), **other}]
	answer = mock.Mock(returncode=0, stdout=json.dumps({"total_count": 2, "workflow_runs": listed}))
	with mock.patch.object(HELPER.subprocess, "run", return_value=answer), \
		mock.patch.object(HELPER, "_is_wedged_queued", return_value=wedged):
		assert HELPER._ci_backstop_rerun_blocker(HELPER.SOURCE_REPO, run) == expected


def test_backstop_sends_no_rerun_when_the_fresh_listing_shows_a_newer_run():
	"""27 Dec 2026, PR 12155: the in_progress listing was truncated, so the tick did not see the newer run."""
	run = _final_run(status="completed", conclusion="cancelled", age_minutes=60)
	unserved = _droplet_job(status="completed", conclusion="cancelled")
	lines, _reads, _cancel, post = _backstop(completed=[run], jobs={500: [unserved]}, blocker="newer_run_on_head")
	assert lines == ["CI_SELF_HOSTED_BACKSTOP run=500 outcome=skipped reason=newer_run_on_head"]
	assert not post.called
	lines, _reads, cancel, post = _backstop(active=[_final_run()], jobs={500: [_droplet_job()]}, blocker="newer_run_unreadable")
	assert lines == ["CI_SELF_HOSTED_BACKSTOP run=500 outcome=rerouted reason=rerun_pending queued_jobs=1"]
	assert cancel.called and not post.called


def test_backstop_reads_the_heads_runs_once_per_rerun_and_never_on_a_dry_run():
	run = _final_run(status="completed", conclusion="cancelled", age_minutes=60)
	unserved = _droplet_job(status="completed", conclusion="cancelled")
	for dry_run, calls in ((False, 1), (True, 0)):
		HELPER._RERUN_SENT_RUN_IDS.clear()
		with mock.patch.object(HELPER, "_ci_latest_jobs_any_status", return_value=[unserved]), \
			mock.patch.object(HELPER, "_ci_backstop_rerun_blocker", return_value="") as blocker, \
			mock.patch.object(HELPER, "rerun_failed_jobs", return_value=True), contextlib.redirect_stdout(io.StringIO()):
			HELPER.ci_self_hosted_backstop(HELPER.SOURCE_REPO, [], [run], BACKSTOP_NOW, dry_run, 20, sleep=lambda _s: None, heads=BACKSTOP_HEADS)
		assert blocker.call_count == calls and (not calls or blocker.call_args.args == (HELPER.SOURCE_REPO, run))
	HELPER._RERUN_SENT_RUN_IDS.clear()


# --- Stale workflow definition (issue #11974) -------------------------------

VERIFY_STEP = "Verify the final-CI merge ref is current"
DEFINITION_ERROR = ("CI_FINAL_MERGE_REF: this final CI run uses the PR head's .github/workflows/ci.yml ("
	+ "1" * 40 + "), but the tree it tests carries the base's newer copy (" + "2" * 40 + "). The steps would "
	"test the base's scripts against old expectations, so the job stops here; this is not a defect in the PR. "
	"Updating the branch from main fixes it.")
CONFLICT_ERROR = ("CI_FINAL_MERGE_REF: PR #7 (" + SHA + ") does not merge cleanly into main at " + "3" * 40
	+ ". Resolve the conflict with the base; this is not a test failure.")
STALE_REF_ERROR = ("CI_FINAL_MERGE_REF: refs/pull/7/merge merges into unknown, not " + "3" * 40 + " (main), and "
	"the job could not build the merge itself (unknown). This run would test an old base, so it stops here; "
	"this is not a defect in the PR.")


def verify_job(name, job_id, failed_step=VERIFY_STEP):
	return dict(job(name, job_id), steps=[
		step("Set up job", "success"), step("Checkout repository", "success"),
		step(VERIFY_STEP, "failure" if failed_step == VERIFY_STEP else "success"),
		step("Run the suite", "failure" if failed_step != VERIFY_STEP else "skipped"),
		step("Complete job", "success"),
	])


def definition_jobs(count=3):
	# Mirrors PR #11968's final run: every test job stopped at the verify
	# step, `lint` failed only at its require step, static-checks passed.
	test_jobs = [verify_job(f"orchestrate-poll ({index})", index + 1) for index in range(count)]
	lint = dict(job("lint", 900), steps=[
		step("Set up job", "success"), step("Require every CI job to succeed", "failure"),
		step("Complete job", "success"),
	])
	return [job("static-checks", 800, "success"), *test_jobs, lint]


def definition_annotations(count=3, message=DEFINITION_ERROR):
	annotations = {index + 1: [annotation(message), annotation("Process completed with exit code 1.")]
		for index in range(count)}
	annotations[900] = [annotation("CI jobs that did not succeed: orchestrate-poll"),
		annotation("Process completed with exit code 1.")]
	return annotations


def classify_definition(jobs, annotations, head=SHA, base="main", blobs=None, **kwargs):
	# ``blobs`` maps ref -> ci.yml blob sha (or an exception); head and base
	# differ by default, as for a real stale definition.
	blobs = {head: "1" * 40, base: "2" * 40} if blobs is None else blobs

	def fake_file(repo, ref):
		value = blobs[ref]
		if isinstance(value, Exception):
			raise value
		return value, ""

	def fake_annotations(repo, check_run_id):
		value = annotations[check_run_id - 1000]
		if isinstance(value, Exception):
			raise value
		return [item for item in value if item["annotation_level"] == "failure"]
	with mock.patch.object(HELPER, "list_run_jobs", return_value=jobs), \
		mock.patch.object(HELPER, "failure_annotations", side_effect=fake_annotations) as reads, \
		mock.patch.object(HELPER, "workflow_file_at_ref", side_effect=fake_file) as file_reads:
		verdict = HELPER.classify_runner_shutdown(HELPER.SOURCE_REPO, 123, stale_workflow_head=head,
			stale_workflow_base=base, **kwargs)
	return verdict, reads, file_reads


def test_stale_workflow_definition_verdict_when_every_failed_job_stopped_at_the_verify_step():
	verdict, reads, file_reads = classify_definition(definition_jobs(), definition_annotations())
	assert verdict == "stale_workflow_definition"
	assert "stale_workflow_definition" not in HELPER.INFRA_VERDICTS
	assert reads.call_count == 4
	assert [call.args[1] for call in file_reads.call_args_list] == [SHA, "main"]
	# Without the stale arguments (the sweep's path) the result is today's.
	verdict, _ = classify(definition_jobs(), definition_annotations())
	assert verdict == "genuine"
	# The sweep keeps head and base only for the budget class: no verdict.
	verdict, _, _ = classify_definition(definition_jobs(), definition_annotations(), stale_workflow_check=False)
	assert verdict == "genuine"
	# A `none` blob (a tree without the file) matches as well.
	message = DEFINITION_ERROR.replace("2" * 40, "none")
	verdict, _, _ = classify_definition(definition_jobs(), definition_annotations(message=message))
	assert verdict == "stale_workflow_definition"


def test_stale_workflow_definition_over_the_annotation_limit_uses_step_names():
	verdict, reads, _ = classify_definition(definition_jobs(15), definition_annotations(15))
	assert verdict == "stale_workflow_definition"
	assert reads.call_count == HELPER.MAX_FAILED_JOBS_CLASSIFIED
	# One unread job failed in a test step: not given; the failed-job limit
	# then keeps today's answer.
	jobs = definition_jobs(15)
	jobs[15] = verify_job("orchestrate-poll (14)", 15, failed_step="Run the suite")
	verdict, reads, _ = classify_definition(jobs, definition_annotations(15))
	assert verdict == "unverified"
	assert reads.call_count == 0


@pytest.mark.parametrize("case", [
	"test_step_failed", "conflict_text", "stale_ref_text", "cancelled_job", "lint_names_other_job",
	"missing_definition_text", "extra_annotation", "lint_failed_elsewhere", "other_job_failed",
])
def test_stale_workflow_definition_is_not_returned_for_other_failures(case):
	jobs, annotations = definition_jobs(), definition_annotations()
	if case == "test_step_failed":
		jobs[2] = dict(jobs[2], steps=[step(VERIFY_STEP, "failure"), step("Run the suite", "failure")])
	elif case == "conflict_text":
		annotations = definition_annotations(message=CONFLICT_ERROR)
	elif case == "stale_ref_text":
		annotations[2] = [annotation(STALE_REF_ERROR), annotation("Process completed with exit code 1.")]
	elif case == "cancelled_job":
		jobs.append(job("tests-hooks-and-orchestrator", 50, "cancelled"))
		annotations[50] = [annotation(CANCELED)]
	elif case == "lint_names_other_job":
		annotations[900][0] = annotation("CI jobs that did not succeed: orchestrate-poll, tests-hooks-and-orchestrator")
	elif case == "missing_definition_text":
		annotations[1] = [annotation("Process completed with exit code 1.")]
	elif case == "extra_annotation":
		annotations[3].append(annotation("AssertionError: boom"))
	elif case == "lint_failed_elsewhere":
		jobs[-1] = dict(jobs[-1], steps=[step("Check out the PR", "failure")])
	elif case == "other_job_failed":
		jobs.append(job("static-checks-2", 60))
		annotations[60] = [annotation("Process completed with exit code 1.")]
	verdict, _, file_reads = classify_definition(jobs, annotations)
	assert verdict in ("genuine", "unverified")
	file_reads.assert_not_called()


def test_stale_workflow_definition_unreadable_annotations_are_unverified():
	annotations = definition_annotations()
	annotations[2] = ValueError("annotations_unreadable")
	verdict, _, _ = classify_definition(definition_jobs(), annotations)
	assert verdict == "unverified"


@pytest.mark.parametrize("blobs", [
	{SHA: "1" * 40, "main": "1" * 40},
	{SHA: ValueError("workflow_unreadable"), "main": "2" * 40},
	{SHA: "1" * 40, "main": ValueError("workflow_unreadable")},
])
def test_stale_workflow_definition_needs_differing_head_and_base_workflow_files(blobs):
	# The step name and `::error::` text come from the PR's tree: equal or
	# unreadable ci.yml blobs refuse the verdict.
	verdict, _, _ = classify_definition(definition_jobs(), definition_annotations(), blobs=blobs)
	assert verdict == "unverified"


def test_stale_workflow_definition_needs_the_quoted_head_blob_to_be_the_live_one():
	# The head SHA is fixed for the run: a quoted head blob that is not the
	# head's ci.yml blob (a forged `::error::` text) refuses the verdict.
	message = DEFINITION_ERROR.replace("1" * 40, "3" * 40)
	verdict, _, file_reads = classify_definition(definition_jobs(), definition_annotations(message=message))
	assert verdict == "unverified"
	assert [call.args[1] for call in file_reads.call_args_list] == [SHA]


def test_stale_workflow_definition_fall_through_reads_each_check_run_once():
	# The verify-step check reads job 1, fails on job 2's text, and the shutdown
	# loop below reuses both reads.
	annotations = definition_annotations()
	annotations[2] = [annotation("AssertionError: boom")]
	verdict, reads, _ = classify_definition(definition_jobs(), annotations)
	assert verdict == "genuine"
	ids = [call.args[1] for call in reads.call_args_list]
	assert len(ids) == len(set(ids))


def test_classify_run_cli_prints_the_stale_workflow_definition_verdict():
	with mock.patch.object(HELPER, "list_run_jobs", return_value=definition_jobs()), \
		mock.patch.object(HELPER, "failure_annotations",
			side_effect=lambda repo, check_run_id: definition_annotations()[check_run_id - 1000]), \
		mock.patch.object(HELPER, "workflow_file_at_ref",
			side_effect=lambda repo, ref: ("1" * 40 if ref == SHA else "2" * 40, "")), \
		contextlib.redirect_stdout(io.StringIO()) as output:
		HELPER.classify_run_cli(["--repo", "o/r", "--run-id", "7", "--ignore-job", "final-ci-failed",
			"--stale-workflow-head", SHA, "--stale-workflow-base", "main"])
	assert output.getvalue().splitlines()[-1] == "stale_workflow_definition"
