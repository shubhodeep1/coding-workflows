"""Final CI run at the end of review (cut-ci-runner-time Phase 4).

Covers `_pr_ensure_final_ci` and its hook in `_pr_wait_for_required_checks`
(scripts/pr_checks_lib.sh), the red-final-CI hand-back
(scripts/review_final_ci_failed.sh), the review sweep's safety net
(scripts/review_final_ci_sweep.sh) and the auto-merge step's call
(scripts/review_enable_auto_merge.sh).

A fake `gh` on PATH answers `gh api <path>` from a JSON fixture map (longest
matching key wins; `--jq` is applied with the real jq) and records every
call, including `gh workflow run`, in a log file.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shlex
import subprocess
import textwrap
import time
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
REPO = "o/r"
SHA = "a" * 40
OTHER_SHA = "b" * 40

FAKE_GH = textwrap.dedent(
	r'''
	#!/usr/bin/env python3
	import json, os, subprocess, sys
	args = sys.argv[1:]
	with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as log:
		log.write(json.dumps(args) + "\n")
	if args[:2] == ["workflow", "run"]:
		if os.environ.get("FAKE_GH_SELF_HOSTED_UNKNOWN") and "self_hosted=true" in args:
			sys.stderr.write('could not create workflow dispatch event: HTTP 422: Unexpected inputs provided: ["self_hosted"]\n')
			sys.exit(1)
		sys.exit(int(os.environ.get("FAKE_GH_DISPATCH_RC", "0")))
	if args and args[0] == "api":
		rest = args[1:]
		jq = None
		path = None
		i = 0
		while i < len(rest):
			a = rest[i]
			if a == "--jq":
				jq = rest[i + 1]; i += 2; continue
			if a in ("-X", "-f", "-F", "--method", "--field", "--raw-field"):
				i += 2; continue
			if a.startswith("-"):
				i += 1; continue
			if path is None:
				path = a
			i += 1
		with open(os.environ["FAKE_GH_FIXTURES"], encoding="utf-8") as fh:
			fixtures = json.load(fh)
		key = max((k for k in fixtures if k in (path or "")), key=len, default=None)
		if key is None:
			sys.exit(1)
		entry = fixtures[key]
		if entry.get("rc", 0) != 0:
			sys.exit(entry["rc"])
		if "raw" in entry:
			# The runners' gh refuses a job log (ANSI codes) without the flag.
			if (path or "").endswith("/logs") and "--allow-escape-sequences" not in rest:
				sys.stderr.write("use `--allow-escape-sequences` to show the response\\n")
				sys.exit(1)
			sys.stdout.write(entry["raw"])
			sys.exit(0)
		body = json.dumps(entry.get("body", {}))
		if jq is not None:
			out = subprocess.run(["jq", "-r", jq], input=body, capture_output=True, text=True)
			sys.stdout.write(out.stdout)
			sys.exit(out.returncode)
		sys.stdout.write(body)
		sys.exit(0)
	sys.exit(0)
	'''
).lstrip()


@pytest.fixture()
def fake_gh(tmp_path: Path):
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	gh = bin_dir / "gh"
	gh.write_text(FAKE_GH, encoding="utf-8")
	gh.chmod(0o755)
	log = tmp_path / "gh.log"
	log.write_text("", encoding="utf-8")
	fixtures = tmp_path / "fixtures.json"

	def run(script: str, fixture_map: dict, env: dict | None = None) -> tuple[subprocess.CompletedProcess, list[list[str]]]:
		fixtures.write_text(json.dumps(fixture_map), encoding="utf-8")
		log.write_text("", encoding="utf-8")
		full_env = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "GH_", "REVIEW_FINAL", "PR_CHECKS", "PR_FINAL"))}
		full_env.pop("BASH_ENV", None)
		full_env.update({
			"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
			"FAKE_GH_LOG": str(log),
			"FAKE_GH_FIXTURES": str(fixtures),
			"GITHUB_REPOSITORY": REPO,
			"GH_RETRY_MAX_ATTEMPTS": "1",
			"PYTHONDONTWRITEBYTECODE": "1",
		})
		full_env.update(env or {})
		# A None value removes the variable, so a test can run with it truly unset.
		full_env = {k: v for k, v in full_env.items() if v is not None}
		result = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=full_env, capture_output=True, text=True)
		calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
		return result, calls

	return run


LIB_PRELUDE = f"""
set -uo pipefail
source "{SCRIPTS}/gh_helpers.sh"
source "{SCRIPTS}/pr_checks_lib.sh"
"""


def _runs(*runs: dict) -> dict:
	return {"workflow_runs": [{"path": ".github/workflows/ci.yml", "head_sha": SHA, **run} for run in runs]}


def _dispatches(calls: list[list[str]]) -> list[list[str]]:
	return [call for call in calls if call[:2] == ["workflow", "run"]]


def _ensure(fake_gh, fixture_map: dict, ref: str = "ai/issue-1", env: dict | None = None):
	script = LIB_PRELUDE + f'_pr_ensure_final_ci "{REPO}" 7 "{SHA}" "{ref}"; echo "rc=$? outcome=${{PR_FINAL_CI_OUTCOME}}"'
	return fake_gh(script, fixture_map, {"REVIEW_FINAL_CI_WORKFLOW": "ci.yml", **(env or {})})


RUNS_KEY = f"repos/{REPO}/actions/workflows/ci.yml/runs?head_sha={SHA}"


def test_disabled_makes_no_call(fake_gh) -> None:
	script = LIB_PRELUDE + f'_pr_ensure_final_ci "{REPO}" 7 "{SHA}" ai/issue-1; echo "outcome=${{PR_FINAL_CI_OUTCOME}}"'
	result, calls = fake_gh(script, {})
	assert "outcome=disabled" in result.stdout
	assert "REVIEW_FINAL_CI pr=7 head=" + SHA + " outcome=disabled" in result.stdout
	assert calls == []


def test_no_run_dispatches_on_the_head_ref(fake_gh) -> None:
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": {"workflow_runs": []}}})
	assert "rc=0 outcome=dispatched" in result.stdout, result.stdout + result.stderr
	assert "outcome=dispatched reason=no_run workflow=ci.yml" in result.stdout
	assert _dispatches(calls) == [["workflow", "run", "ci.yml", "--repo", REPO, "--ref", "ai/issue-1", "-f", "pr_number=7", "-f", f"head_sha={SHA}"]]


@pytest.mark.parametrize("run,reason", [
	({"status": "queued", "conclusion": None}, "in_flight"),
	({"status": "in_progress", "conclusion": None}, "in_flight"),
	({"status": "completed", "conclusion": "success"}, "success"),
	({"status": "completed", "conclusion": "failure"}, "failure"),
])
def test_existing_run_is_left_alone(fake_gh, run: dict, reason: str) -> None:
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": _runs(run)}})
	assert "outcome=exists" in result.stdout
	assert f"reason={reason}" in result.stdout
	assert _dispatches(calls) == []


def test_a_failed_sync_quick_run_is_answered_with_the_full_suite(fake_gh) -> None:
	# A failed sync-quick run skipped the full suite, so it is not the head's
	# final result: the full run is dispatched, and never another quick one.
	runs = _runs({"status": "completed", "conclusion": "failure", "display_title": "CI [pr:7] [sync-quick]"})
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": runs}}, env={"PR_FINAL_CI_SYNC_QUICK": "true"})
	assert "outcome=dispatched reason=sync_quick_failed" in result.stdout, result.stdout + result.stderr
	assert _dispatches(calls) == [["workflow", "run", "ci.yml", "--repo", REPO, "--ref", "ai/issue-1", "-f", "pr_number=7", "-f", f"head_sha={SHA}"]]


def test_a_failed_full_run_still_counts_next_to_a_failed_sync_quick_run(fake_gh) -> None:
	runs = _runs(
		{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:7] [sync-quick]"},
		{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:7]"},
	)
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": runs}})
	assert "outcome=exists reason=failure" in result.stdout
	assert _dispatches(calls) == []


def test_push_run_on_the_head_counts(fake_gh) -> None:
	# An orchestrator/project-* head already has its push run (plan D4).
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": _runs({"status": "completed", "conclusion": "success", "event": "push"})}})
	assert "outcome=exists reason=success" in result.stdout
	assert _dispatches(calls) == []


def test_only_cancelled_runs_dispatch_again(fake_gh) -> None:
	runs = _runs({"status": "completed", "conclusion": "cancelled"}, {"status": "completed", "conclusion": "timed_out"},
		{"status": "completed", "conclusion": "startup_failure"})
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": runs}})
	assert "outcome=dispatched reason=only_unfinished" in result.stdout
	assert len(_dispatches(calls)) == 1


def test_runs_of_other_workflows_or_heads_do_not_count(fake_gh) -> None:
	runs = {"workflow_runs": [
		{"path": ".github/workflows/ci_pr_quick.yml", "head_sha": SHA, "status": "completed", "conclusion": "success"},
		{"path": ".github/workflows/ci.yml", "head_sha": OTHER_SHA, "status": "completed", "conclusion": "success"},
	]}
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": runs}})
	assert "outcome=dispatched reason=no_run" in result.stdout
	assert len(_dispatches(calls)) == 1


def test_read_failure_dispatches_anyway(fake_gh) -> None:
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"rc": 1}})
	assert "outcome=read_failed action=dispatch" in result.stdout
	assert "outcome=dispatched reason=read_failed" in result.stdout
	assert len(_dispatches(calls)) == 1


def test_dispatch_failure_is_reported_and_not_retried(fake_gh) -> None:
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": {"workflow_runs": []}}}, env={"FAKE_GH_DISPATCH_RC": "1"})
	assert "rc=0 outcome=dispatch_failed" in result.stdout
	assert "::warning::REVIEW_FINAL_CI pr=7 head=" in result.stdout
	assert len(_dispatches(calls)) == 1


def test_missing_head_ref_is_read_from_the_pr(fake_gh) -> None:
	fixtures = {
		RUNS_KEY: {"body": {"workflow_runs": []}},
		f"repos/{REPO}/pulls/7": {"body": {"head": {"ref": "claude/x", "repo": {"full_name": REPO}}}},
	}
	result, calls = _ensure(fake_gh, fixtures, ref="")
	assert "outcome=dispatched" in result.stdout, result.stdout + result.stderr
	assert _dispatches(calls)[0][6] == "claude/x"


def test_fork_head_is_not_dispatched(fake_gh) -> None:
	fixtures = {
		RUNS_KEY: {"body": {"workflow_runs": []}},
		f"repos/{REPO}/pulls/7": {"body": {"head": {"ref": "main", "repo": {"full_name": "someone/fork"}}}},
	}
	result, calls = _ensure(fake_gh, fixtures, ref="")
	assert "outcome=dispatch_failed reason=fork_head" in result.stdout
	assert _dispatches(calls) == []


@pytest.mark.parametrize("workflow,pr,sha", [("../x.yml", "7", SHA), ("ci.yml", "7;x", SHA), ("ci.yml", "7", "nothex")])
def test_invalid_input_fails_closed(fake_gh, workflow: str, pr: str, sha: str) -> None:
	script = LIB_PRELUDE + f'_pr_ensure_final_ci "{REPO}" "{pr}" "{sha}" ai/issue-1; echo "rc=$? outcome=${{PR_FINAL_CI_OUTCOME}}"'
	result, calls = fake_gh(script, {}, {"REVIEW_FINAL_CI_WORKFLOW": workflow})
	assert "rc=1 outcome=invalid_input" in result.stdout
	assert calls == []


def test_caller_listing_is_reused_without_a_read(fake_gh) -> None:
	listing = json.dumps(_runs({"status": "in_progress", "conclusion": None}))
	result, calls = _ensure(fake_gh, {}, env={"PR_FINAL_CI_RUNS_JSON": listing})
	assert "outcome=exists reason=in_flight" in result.stdout
	assert calls == []


def test_unsafe_head_ref_is_refused(fake_gh) -> None:
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": {"workflow_runs": []}}}, ref="--upload-pack=x")
	assert "outcome=dispatch_failed reason=head_ref_unavailable" in result.stdout
	assert _dispatches(calls) == []


# ---------------------------------------------------------------------------
# _pr_wait_for_required_checks hook


def _wait(fake_gh, fixtures: dict, env: dict):
	script = LIB_PRELUDE + f'_pr_wait_for_required_checks 7 "{SHA}" main 0; echo "rc=$? outcome=${{PR_CHECKS_WAIT_OUTCOME}} final=${{PR_FINAL_CI_OUTCOME:-unset}}"'
	base_env = {
		"AUTO_MERGE_CHECKS_POLL_SECONDS": "1",
		"AUTO_MERGE_REQUIRED_CI_CHECK": "lint",
		"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "",
		"PR_CHECKS_HEAD_REF": "ai/issue-1",
	}
	base_env.update(env)
	return fake_gh(script, fixtures, base_env)


WAIT_FIXTURES = {
	f"repos/{REPO}/actions/runs?head_sha={SHA}": {"body": {"workflow_runs": []}},
	f"repos/{REPO}/commits/{SHA}/check-runs": {"body": {"total_count": 0, "check_runs": []}},
	f"repos/{REPO}/branches/main/protection": {"rc": 1},
}


def test_wait_dispatches_the_final_run_when_lint_is_absent(fake_gh) -> None:
	result, calls = _wait(fake_gh, WAIT_FIXTURES, {"REVIEW_FINAL_CI_WORKFLOW": "ci.yml"})
	assert "outcome=dispatched reason=no_run workflow=ci.yml" in result.stdout, result.stdout + result.stderr
	assert len(_dispatches(calls)) == 1
	# The hook reused the wait's runs listing: no head-SHA read of ci.yml runs.
	assert not any("actions/workflows/ci.yml/runs" in " ".join(call) for call in calls)
	assert "rc=1" in result.stdout  # max_minutes=0: no green lint yet, so no merge


def test_wait_stops_at_once_when_the_final_run_cannot_be_dispatched(fake_gh) -> None:
	"""A head whose final CI dispatch is refused (its ci.yml predates the
	workflow_dispatch trigger) never gets `lint`: no 45-minute wait (PR #9579)."""
	script = LIB_PRELUDE + f'_pr_wait_for_required_checks 7 "{SHA}" main 5; echo "rc=$? outcome=${{PR_CHECKS_WAIT_OUTCOME}} final=${{PR_FINAL_CI_OUTCOME:-unset}}"'
	env = {
		"AUTO_MERGE_CHECKS_POLL_SECONDS": "30",
		"AUTO_MERGE_REQUIRED_CI_CHECK": "lint",
		"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "",
		"PR_CHECKS_HEAD_REF": "ai/issue-1",
		"REVIEW_FINAL_CI_WORKFLOW": "ci.yml",
		"FAKE_GH_DISPATCH_RC": "1",
	}
	result, calls = fake_gh(script, WAIT_FIXTURES, env)
	assert "outcome=dispatch_failed reason=dispatch_refused" in result.stdout, result.stdout + result.stderr
	assert "outcome=timeout waited_s=0 pending=0 reason=final_ci_dispatch_failed ci_check=lint ci_state=absent" in result.stdout
	assert "rc=1 outcome=timeout final=dispatch_failed" in result.stdout
	assert len(_dispatches(calls)) == 1


def test_wait_hook_is_off_without_the_workflow(fake_gh) -> None:
	result, calls = _wait(fake_gh, WAIT_FIXTURES, {})
	assert "REVIEW_FINAL_CI" not in result.stdout
	assert _dispatches(calls) == []


# ---------------------------------------------------------------------------
# scripts/review_final_ci_failed.sh


def _comments_key() -> str:
	return f"repos/{REPO}/issues/7/comments"


def _failed(fake_gh, fixtures: dict, env: dict | None = None, pr_head: str = SHA):
	full_env = {"REPOSITORY": REPO, "PR_NUMBER": "7", "PR_HEAD_SHA": SHA, "FINAL_CI_FAILED_RETRY_SLEEP_SECS": "0"}
	full_env.update(env or {})
	fixtures = {f"repos/{REPO}/pulls/7": {"body": {"state": "open", "head": {"sha": pr_head}}}, **fixtures}
	return fake_gh(f'bash "{SCRIPTS}/review_final_ci_failed.sh"', fixtures, full_env)


def test_hand_back_skips_a_superseded_head(fake_gh) -> None:
	result, calls = _failed(fake_gh, {_comments_key(): {"body": []}}, pr_head=OTHER_SHA)
	assert f"outcome=superseded current={OTHER_SHA}" in result.stdout
	assert not any(call[:3] == ["api", "-X", "POST"] for call in calls)
	assert _dispatches(calls) == []


def test_failed_final_run_posts_marker_and_dispatches_review(fake_gh) -> None:
	result, calls = _failed(fake_gh, {_comments_key(): {"body": []}})
	assert "REVIEW_FINAL_CI_FAILED pr=7 head=" + SHA + " outcome=redispatched workflow=internal-review.yml" in result.stdout, result.stdout + result.stderr
	posts = [call for call in calls if call[:3] == ["api", "-X", "POST"]]
	assert len(posts) == 1
	assert f"<!-- ai:final-ci-failed:v1 pr=7 head={SHA} -->" in posts[0][-1]
	assert _dispatches(calls)[0][2] == "internal-review.yml"
	assert "pr_number=7" in _dispatches(calls)[0]


def test_existing_trusted_marker_skips_everything(fake_gh) -> None:
	marker = f"x\n\n<!-- ai:final-ci-failed:v1 pr=7 head={SHA} -->"
	comments = [{"body": marker, "user": {"type": "Bot"}, "author_association": "NONE"}]
	result, calls = _failed(fake_gh, {_comments_key(): {"body": comments}})
	assert "outcome=already_reported" in result.stdout
	assert not any(call[:3] == ["api", "-X", "POST"] for call in calls)
	assert _dispatches(calls) == []


def test_untrusted_marker_does_not_suppress_the_hand_back(fake_gh) -> None:
	marker = f"<!-- ai:final-ci-failed:v1 pr=7 head={SHA} -->"
	comments = [{"body": marker, "user": {"type": "User"}, "author_association": "NONE"}]
	result, calls = _failed(fake_gh, {_comments_key(): {"body": comments}})
	assert "outcome=redispatched" in result.stdout


def test_marker_for_another_head_does_not_count(fake_gh) -> None:
	marker = f"<!-- ai:final-ci-failed:v1 pr=7 head={OTHER_SHA} -->"
	comments = [{"body": marker, "user": {"type": "Bot"}, "author_association": "NONE"}]
	result, calls = _failed(fake_gh, {_comments_key(): {"body": comments}})
	assert "outcome=redispatched" in result.stdout


def test_hand_back_disabled_and_invalid_input(fake_gh) -> None:
	result, calls = _failed(fake_gh, {}, {"FINAL_CI_FAILED_REDISPATCH_ENABLED": "false"})
	assert "outcome=disabled" in result.stdout and calls == []
	result, calls = _failed(fake_gh, {}, {"PR_HEAD_SHA": "nothex"})
	assert "outcome=invalid_input" in result.stdout and calls == []


def _failed_sync_quick(fake_gh, head: dict, env: dict | None = None):
	fixtures = {f"repos/{REPO}/pulls/7": {"body": {"state": "open", "head": head}}, _comments_key(): {"body": []}}
	full_env = {"REPOSITORY": REPO, "PR_NUMBER": "7", "PR_HEAD_SHA": SHA, "FINAL_CI_FAILED_SYNC_QUICK": "true"}
	full_env.update(env or {})
	return fake_gh(f'bash "{SCRIPTS}/review_final_ci_failed.sh"', fixtures, full_env)


def test_failed_sync_quick_run_dispatches_the_full_suite_not_review(fake_gh) -> None:
	result, calls = _failed_sync_quick(fake_gh, {"sha": SHA, "ref": "ai/issue-7", "repo": {"full_name": REPO}})
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=full_suite_dispatched workflow=ci.yml" in result.stdout, result.stdout + result.stderr
	assert _dispatches(calls) == [["workflow", "run", "ci.yml", "--repo", REPO, "--ref", "ai/issue-7", "-f", "pr_number=7", "-f", f"head_sha={SHA}"]]
	assert not any(call[:3] == ["api", "-X", "POST"] for call in calls)
	assert not any("comments" in arg for call in calls for arg in call)


@pytest.mark.parametrize("head, env", [
	({"sha": SHA, "ref": "ai/issue-7", "repo": {"full_name": "fork/r"}}, {}),
	({"sha": SHA, "ref": "-x", "repo": {"full_name": REPO}}, {}),
	({"sha": SHA, "repo": {"full_name": REPO}}, {}),
	({"sha": SHA, "ref": "ai/issue-7", "repo": {"full_name": REPO}}, {"FAKE_GH_DISPATCH_RC": "1"}),
])
def test_failed_sync_quick_run_never_falls_back_to_review(fake_gh, head: dict, env: dict) -> None:
	result, calls = _failed_sync_quick(fake_gh, head, env)
	assert "outcome=full_suite_dispatch_failed" in result.stdout, result.stdout + result.stderr
	assert not any(call[:3] == ["api", "-X", "POST"] for call in calls)
	assert all(call[2] == "ci.yml" for call in _dispatches(calls))


def test_failed_sync_quick_run_on_a_superseded_head_does_nothing(fake_gh) -> None:
	result, calls = _failed_sync_quick(fake_gh, {"sha": OTHER_SHA, "ref": "ai/issue-7", "repo": {"full_name": REPO}})
	assert "outcome=superseded" in result.stdout
	assert _dispatches(calls) == []


def test_comment_read_failure_does_not_dispatch(fake_gh) -> None:
	result, calls = _failed(fake_gh, {_comments_key(): {"rc": 1}})
	assert "outcome=read_failed" in result.stdout
	assert _dispatches(calls) == []


# ---------------------------------------------------------------------------
# Infra failures are left to the sweep's re-run (final-ci-failure-ci-fix plan,
# Phase 1).

SHUTDOWN_TEXT = "The runner has received a shutdown signal. This can happen when the runner service is stopped."
JOBS_KEY = "actions/runs/555/attempts/1/jobs"


def _job(name: str, job_id: int, conclusion: str | None = "failure", status: str = "completed") -> dict:
	return {"id": job_id, "name": name, "status": status, "conclusion": conclusion,
		"check_run_url": f"https://api.github.com/repos/{REPO}/check-runs/{job_id + 1000}"}


def _infra_fixtures(static_message: str = SHUTDOWN_TEXT) -> dict:
	jobs = [_job("static-checks", 1), _job("lint", 2), _job("final-ci-failed", 3, None, "in_progress")]
	return {
		_comments_key(): {"body": []},
		f"repos/{REPO}/{JOBS_KEY}": {"body": {"total_count": 3, "jobs": jobs}},
		f"repos/{REPO}/check-runs/1001/annotations": {"body": [{"message": static_message, "annotation_level": "failure"}]},
		f"repos/{REPO}/check-runs/1002/annotations": {"body": [{"message": "CI jobs that did not succeed: static-checks", "annotation_level": "failure"}]},
	}


INFRA_REPO = "shubhodeep1/coding-workflows"
# The overflow check (scripts/final_ci_overflow.sh) never reads the live
# scaler in these tests: an unreadable URL keeps the full suite on hosted runners.
INFRA_ENV = {"FINAL_CI_FAILED_RUN_ID": "555", "FINAL_CI_FAILED_RUN_ATTEMPT": "1", "REPOSITORY": INFRA_REPO, "CI_OVERFLOW_MINUTES": "15", "RUNNER_SCALER_CI_OVERFLOW_URL": "file:///nonexistent/ci-overflow"}


def _infra_failed(fake_gh, fixtures: dict, env: dict):
	# Serve the fixtures under the env's repository (the sweep's re-run
	# exists only in shubhodeep1/coding-workflows).
	repo = env.get("REPOSITORY", REPO)
	renamed = {key.replace(f"repos/{REPO}/", f"repos/{repo}/"): value for key, value in fixtures.items()}
	renamed.setdefault(f"repos/{repo}/pulls/7", {"body": {"state": "open", "head": {"sha": SHA}}})
	return _failed(fake_gh, renamed, env)


def test_infra_failure_posts_no_marker_and_dispatches_nothing(fake_gh) -> None:
	result, calls = _infra_failed(fake_gh, _infra_fixtures(), INFRA_ENV)
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=infra_rerun_deferred reason=shutdown" in result.stdout, result.stdout + result.stderr
	assert not any(call[:3] == ["api", "-X", "POST"] for call in calls)
	assert _dispatches(calls) == []
	assert any(JOBS_KEY in arg for call in calls for arg in call)
	# Only the abandoned (cancelled-jobs) verdict adds the deferred line.
	assert "outcome=deferred" not in result.stdout


def _abandoned_fixtures(cancelled_message: str | None = None) -> dict:
	# Issue #10023: `static-checks` was cancelled (no failed test); the lint
	# aggregate names it. No annotation (or a timeout annotation) on the job.
	jobs = [_job("static-checks", 1, "cancelled"), _job("lint", 2), _job("final-ci-failed", 3, None, "in_progress")]
	cancelled = [{"message": cancelled_message, "annotation_level": "failure"}] if cancelled_message else []
	return {
		_comments_key(): {"body": []},
		f"repos/{REPO}/{JOBS_KEY}": {"body": {"total_count": 3, "jobs": jobs}},
		f"repos/{REPO}/check-runs/1001/annotations": {"body": cancelled},
		f"repos/{REPO}/check-runs/1002/annotations": {"body": [{"message": "CI jobs that did not succeed: static-checks", "annotation_level": "failure"}]},
	}


def test_abandoned_jobs_defer_with_cancelled_jobs_rerun(fake_gh) -> None:
	result, calls = _infra_failed(fake_gh, _abandoned_fixtures(), INFRA_ENV)
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=infra_rerun_deferred reason=abandoned" in result.stdout, result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=deferred reason=cancelled_jobs_rerun" in result.stdout
	assert not any(call[:3] == ["api", "-X", "POST"] for call in calls)
	assert _dispatches(calls) == []


@pytest.mark.parametrize("fixtures, env", [
	# A real test failure is handed back as before.
	(_infra_fixtures("Process completed with exit code 1."), INFRA_ENV),
	# A classifier read error keeps the hand-back.
	({**_infra_fixtures(), f"repos/{REPO}/{JOBS_KEY}": {"rc": 1}}, INFRA_ENV),
	# A job cancelled at its timeout-minutes limit is genuine (issue #10023, AD-1).
	(_abandoned_fixtures("The job running on runner r has exceeded the maximum execution time of 20 minutes."), INFRA_ENV),
	# The re-run's attempt 2 is handed back.
	(_abandoned_fixtures(), {**INFRA_ENV, "FINAL_CI_FAILED_RUN_ATTEMPT": "2"}),
	# The abandoned-job class switched off in the classifier.
	(_abandoned_fixtures(), {**INFRA_ENV, "CI_ABANDONED_JOB_RERUN_ENABLED": "false"}),
])
def test_genuine_or_unreadable_failure_keeps_the_hand_back(fake_gh, fixtures: dict, env: dict) -> None:
	result, calls = _infra_failed(fake_gh, fixtures, env)
	assert "outcome=redispatched" in result.stdout, result.stdout + result.stderr
	assert "outcome=deferred" not in result.stdout and "infra_rerun_deferred" not in result.stdout
	assert len([call for call in calls if call[:3] == ["api", "-X", "POST"]]) == 1


@pytest.mark.parametrize("env", [
	{**INFRA_ENV, "FINAL_CI_FAILED_RUN_ATTEMPT": "2"},
	{**INFRA_ENV, "FINAL_CI_FAILED_INFRA_RERUN_ENABLED": "false"},
	{**INFRA_ENV, "FINAL_CI_FAILED_INFRA_RERUN_ENABLED": "maybe"},
	{**INFRA_ENV, "CI_CANCELLED_AUTO_RERUN_ENABLED": "false"},
	{**INFRA_ENV, "CI_CANCELLED_AUTO_RERUN_ENABLED": ""},
	{**INFRA_ENV, "FINAL_CI_FAILED_RUN_ID": "x"},
	{"FINAL_CI_FAILED_RUN_ATTEMPT": "1", "REPOSITORY": INFRA_REPO},
	# Another repository has no sweep re-run to defer to.
	{"FINAL_CI_FAILED_RUN_ATTEMPT": "1", "FINAL_CI_FAILED_RUN_ID": "555", "REPOSITORY": "other/repo"},
])
def test_infra_deferral_needs_attempt_one_and_both_switches(fake_gh, env: dict) -> None:
	result, calls = _infra_failed(fake_gh, _infra_fixtures(), env)
	assert "outcome=redispatched" in result.stdout, result.stdout + result.stderr
	assert "outcome=deferred" not in result.stdout
	assert not any(JOBS_KEY in arg for call in calls for arg in call)


def test_already_reported_head_is_not_classified(fake_gh) -> None:
	marker = f"x\n\n<!-- ai:final-ci-failed:v1 pr=7 head={SHA} -->"
	fixtures = {**_infra_fixtures(), _comments_key(): {"body": [{"body": marker, "user": {"type": "Bot"}, "author_association": "NONE"}]}}
	result, calls = _infra_failed(fake_gh, fixtures, INFRA_ENV)
	assert "outcome=already_reported" in result.stdout
	assert not any(JOBS_KEY in arg for call in calls for arg in call)


def test_ci_workflow_passes_the_run_identity_and_switches() -> None:
	text = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
	job = text[text.index("\n  final-ci-failed:\n"):]
	for line in (
		"FINAL_CI_FAILED_RUN_ID: ${{ github.run_id }}",
		"FINAL_CI_FAILED_RUN_ATTEMPT: ${{ github.run_attempt }}",
		"FINAL_CI_FAILED_INFRA_RERUN_ENABLED: ${{ vars.FINAL_CI_FAILED_INFRA_RERUN_ENABLED || 'true' }}",
		"CI_CANCELLED_AUTO_RERUN_ENABLED: ${{ vars.CI_CANCELLED_AUTO_RERUN_ENABLED || 'true' }}",
		"      checks: read\n",
	):
		assert line in job, line
	script = (SCRIPTS / "review_final_ci_failed.sh").read_text(encoding="utf-8")
	assert "classify-run" in script and "--ignore-job final-ci-failed" in script


def _det_skip_final_ci_jq() -> str:
	text = (SCRIPTS / "review_autofix_step_evaluate_gate.sh").read_text(encoding="utf-8")
	block = text[text.index('FRESHNESS_CI_FAILED_SKIP_SUPPRESSED="false"'):]
	block = block[:block.index("reason=final_ci_failed pr=${PR_NUMBER} candidate=${candidate_skip_reason}")]
	start = block.rindex("jq -e --arg login")
	program = block[start:].split("'", 2)[1]
	return program


@pytest.mark.parametrize("comment, expected", [
	({"author_login": "github-actions[bot]", "author_type": "Bot"}, 0),
	({"author_login": "Workflow-PAT-User", "author_type": "User"}, 0),
	({"author_login": "github-actions[bot]", "author_type": "User"}, 1),
	({"author_login": "mallory", "author_type": "Bot"}, 1),
])
def test_final_ci_marker_suppresses_the_deterministic_skip(tmp_path: Path, comment: dict, expected: int) -> None:
	comments = tmp_path / "comments.json"
	comments.write_text(json.dumps([{**comment, "body": f"x\n\n<!-- ai:final-ci-failed:v1 pr=7 head={SHA} -->"}]), encoding="utf-8")
	result = subprocess.run(["jq", "-e", "--arg", "login", "workflow-pat-user", "--arg", "pr", "7", "--arg", "head", SHA,
		_det_skip_final_ci_jq(), str(comments)], capture_output=True, text=True)
	assert result.returncode == expected, result.stderr
	result = subprocess.run(["jq", "-e", "--arg", "login", "workflow-pat-user", "--arg", "pr", "7", "--arg", "head", OTHER_SHA,
		_det_skip_final_ci_jq(), str(comments)], capture_output=True, text=True)
	assert result.returncode == 1


# ---------------------------------------------------------------------------
# scripts/review_final_ci_sweep.sh


def _sweep(fake_gh, tmp_path: Path, snapshot: list, fixtures: dict, env: dict | None = None):
	snapshot_file = tmp_path / "snapshot.json"
	snapshot_file.write_text(json.dumps(snapshot), encoding="utf-8")
	active_runs = tmp_path / "active-review-runs.txt"
	if not active_runs.exists():
		active_runs.write_text("", encoding="utf-8")
	full_env = {"REVIEW_FINAL_CI_WORKFLOW": "ci.yml", "REPOSITORY": REPO, "FINAL_CI_SWEEP_PR_SNAPSHOT": str(snapshot_file),
		"FINAL_CI_SWEEP_ACTIVE_REVIEW_RUNS": str(active_runs)}
	full_env.update(env or {})
	return fake_gh(f'bash "{SCRIPTS}/review_final_ci_sweep.sh"', fixtures, full_env)


def _sweep_at(fake_gh, tmp_path: Path, snapshot: list, fixtures: dict, epoch, env: dict | None = None):
	"""Like `_sweep`, with the rotation clock (issue #12216) pinned to `epoch`."""
	snapshot_file = tmp_path / "snapshot.json"
	snapshot_file.write_text(json.dumps(snapshot), encoding="utf-8")
	active_runs = tmp_path / "active-review-runs.txt"
	if not active_runs.exists():
		active_runs.write_text("", encoding="utf-8")
	full_env = {"REVIEW_FINAL_CI_WORKFLOW": "ci.yml", "REPOSITORY": REPO, "FINAL_CI_SWEEP_PR_SNAPSHOT": str(snapshot_file),
		"FINAL_CI_SWEEP_ACTIVE_REVIEW_RUNS": str(active_runs)}
	full_env.update(env or {})
	script = (f'source "{SCRIPTS}/review_final_ci_sweep.sh"; '
		f"review_final_ci_sweep_now_epoch() {{ printf '%s\\n' {shlex.quote(str(epoch))}; }}; review_final_ci_sweep_main")
	return fake_gh(script, fixtures, full_env)


def test_sweep_disabled_makes_no_call(fake_gh, tmp_path: Path) -> None:
	result, calls = _sweep(fake_gh, tmp_path, [], {}, {"REVIEW_FINAL_CI_WORKFLOW": ""})
	assert "REVIEW_FINAL_CI_SWEEP outcome=disabled" in result.stdout
	assert calls == []


def test_sweep_dispatches_only_for_gated_heads_without_a_run(fake_gh, tmp_path: Path) -> None:
	c_sha, d_sha = "c" * 40, "d" * 40
	snapshot = [
		{"number": 1, "head_ref": "ai/issue-1", "head_sha": SHA},  # gate success, no run -> dispatch
		{"number": 2, "head_ref": "ai/issue-2", "head_sha": OTHER_SHA},  # has a success run -> skip
		{"number": 3, "head_ref": "orchestrator/project-3", "head_sha": c_sha},  # push run covers it
		{"number": 4, "head_ref": "ai/issue-4", "head_sha": d_sha},  # gate pending -> skip
	]
	fixtures = {
		f"repos/{REPO}/actions/workflows/ci.yml/runs?per_page=100": {"body": {"workflow_runs": [
			{"head_sha": OTHER_SHA, "status": "completed", "conclusion": "success", "path": ".github/workflows/ci.yml"},
		]}},
		f"repos/{REPO}/commits/{SHA}/status": {"body": {"statuses": [{"context": "ai-review/head-gate", "state": "success"}]}},
		f"repos/{REPO}/commits/{d_sha}/status": {"body": {"statuses": [{"context": "ai-review/head-gate", "state": "pending"}]}},
		f"repos/{REPO}/actions/workflows/ci.yml/runs?head_sha={SHA}": {"body": {"workflow_runs": []}},
	}
	result, calls = _sweep(fake_gh, tmp_path, snapshot, fixtures)
	assert "REVIEW_FINAL_CI_SWEEP outcome=done candidates=2 checked=2 gate_not_success=1 ensured=1" in result.stdout, result.stdout + result.stderr
	dispatches = _dispatches(calls)
	assert len(dispatches) == 1 and "pr_number=1" in dispatches[0]
	assert not any(f"commits/{c_sha}" in " ".join(call) for call in calls)


def test_sweep_respects_the_per_tick_cap(fake_gh, tmp_path: Path) -> None:
	snapshot = [{"number": n, "head_ref": f"ai/issue-{n}", "head_sha": f"{n:040x}"} for n in range(1, 6)]
	fixtures = {
		f"repos/{REPO}/actions/workflows/ci.yml/runs?per_page=100": {"body": {"workflow_runs": []}},
		"/status": {"body": {"statuses": []}},
	}
	result, calls = _sweep(fake_gh, tmp_path, snapshot, fixtures, {"FINAL_CI_SWEEP_MAX_PER_TICK": "2"})
	assert "candidates=5 checked=2 gate_not_success=2 ensured=0 cap=2" in result.stdout, result.stdout + result.stderr


def test_sweep_listing_failure_skips_the_tick(fake_gh, tmp_path: Path) -> None:
	result, calls = _sweep(fake_gh, tmp_path, [{"number": 1, "head_ref": "a", "head_sha": SHA}], {})
	assert "REVIEW_FINAL_CI_SWEEP outcome=skip reason=listing_failed" in result.stdout
	assert _dispatches(calls) == []


# --- loop vital signs (scripts/pipeline_loop_vitals.py) -----------------------


VITALS_NOW = 1796191200  # 2026-12-02T06:00:00Z
VITALS_REPO = "shubhodeep1/coding-workflows"


def _ci_run(title: str, created: str, conclusion: str | None = "success", event: str = "workflow_dispatch") -> dict:
	return {"display_title": title, "event": event, "created_at": created,
		"status": "completed" if conclusion else "in_progress", "conclusion": conclusion}


VITALS_LISTING = {"workflow_runs": [
	_ci_run("CI [pr:1]", "2026-12-02T05:00:00Z", "failure"),
	_ci_run("CI [pr:2]", "2026-12-02T04:00:00Z"),
	_ci_run("CI [pr:2] [sync-quick]", "2026-12-02T03:00:00Z", "failure"),
	_ci_run("CI [pr:3]", "2026-12-02T02:00:00Z", None),
	_ci_run("CI [pr:4]", "2026-12-01T20:00:00Z"),            # outside the 6-hour window
	_ci_run("Merge pull request #9", "2026-12-02T05:30:00Z", event="push"),
	_ci_run("CI [pr:5] extra", "2026-12-02T05:30:00Z"),
]}
VITALS_SNAPSHOT = [
	{"number": 11, "head_ref": "ai/issue-1", "head_repo": VITALS_REPO},
	{"number": 12, "head_ref": "ai/issue-2", "head_repo": "Shubhodeep1/Coding-Workflows"},
	{"number": 13, "head_ref": "ai/issue-3", "head_repo": "fork/coding-workflows"},
	{"number": 14, "head_ref": "claude/work", "head_repo": VITALS_REPO},
	{"number": 15, "head_ref": "auto/forward-merge-stable-1", "head_repo": VITALS_REPO},
]


def _vitals_fixtures(repo: str = VITALS_REPO) -> dict:
	return {
		f"repos/{repo}/issues": {"body": [
			{"number": 21, "updated_at": "2026-12-02T03:30:00Z"},
			{"number": 22, "updated_at": "2026-12-02T05:00:00Z"},
			{"number": 23, "updated_at": "2026-12-01T00:00:00Z", "pull_request": {}}]},
		f"repos/{repo}/actions/workflows/internal-review.yml/runs": {"body": {"workflow_runs": [
			{"created_at": "2026-12-02T05:00:00Z"}, {"created_at": "2026-12-02T01:00:00Z"}, {"created_at": "2026-12-01T10:00:00Z"}]}},
		f"repos/{repo}/pulls": {"body": [
			{"merged_at": "2026-12-02T04:00:00Z", "head": {"ref": "ai/issue-7"}},
			{"merged_at": "2026-12-02T05:00:00Z", "head": {"ref": "ai/issue-8"}},
			{"merged_at": "2026-12-02T05:00:00Z", "head": {"ref": "claude/work"}},
			{"merged_at": None, "head": {"ref": "ai/issue-9"}},
			{"merged_at": "2026-12-01T05:00:00Z", "head": {"ref": "ai/issue-10"}}]},
	}


def _vitals(fake_gh, tmp_path: Path, fixtures: dict, env: dict | None = None, listing: dict | None = None,
		snapshot: object = None, repo: str = VITALS_REPO):
	listing_file = tmp_path / "listing.json"
	listing_file.write_text(json.dumps(VITALS_LISTING if listing is None else listing), encoding="utf-8")
	snapshot_file = tmp_path / "vitals-snapshot.json"
	snapshot_file.write_text(json.dumps(VITALS_SNAPSHOT if snapshot is None else snapshot), encoding="utf-8")
	script = (f'python3 "{SCRIPTS}/pipeline_loop_vitals.py" --repo {repo} --listing-file "{listing_file}" '
		f'--snapshot-file "{snapshot_file}" --now {VITALS_NOW}')
	return fake_gh(script, fixtures, {"PIPELINE_WIP_CAP": "", **(env or {})})


def test_vitals_line_counts_the_loop(fake_gh, tmp_path: Path) -> None:
	result, calls = _vitals(fake_gh, tmp_path, _vitals_fixtures())
	assert result.returncode == 0, result.stderr
	assert result.stdout.strip() == (
		"PIPELINE_LOOP_VITALS window_minutes=360 in_flight=2 cap=10 waiting=2 oldest_wait_minutes=150"
		" full_ci_runs=3 quick_ci_runs=1 final_ci_failed=2 review_runs=2 merged=2"
		" full_ci_per_merged=1.5 review_runs_per_merged=1.0"), result.stdout
	assert len(calls) == 3
	assert all(call[:3] == ["api", "-X", "GET"] for call in calls)


def test_vitals_read_failures_print_unknown_and_never_fail(fake_gh, tmp_path: Path) -> None:
	result, _calls = _vitals(fake_gh, tmp_path, {})
	assert result.returncode == 0
	assert result.stdout.strip() == (
		"PIPELINE_LOOP_VITALS window_minutes=360 in_flight=2 cap=10 waiting=unknown oldest_wait_minutes=unknown"
		" full_ci_runs=3 quick_ci_runs=1 final_ci_failed=2 review_runs=unknown merged=unknown"
		" full_ci_per_merged=unknown review_runs_per_merged=unknown")


def test_vitals_default_cap_matches_plan_gate_helper() -> None:
	# The vitals line must report the same default cap the plan gate enforces.
	shell_values = re.findall(r"^PIPELINE_WIP_CAP_SOURCE_REPO_DEFAULT=([0-9]+)$",
		(SCRIPTS / "plan_base_ci_gate.sh").read_text(encoding="utf-8"), re.MULTILINE)
	python_values = re.findall(r"^SOURCE_REPO_DEFAULT_CAP = ([0-9]+)$",
		(SCRIPTS / "pipeline_loop_vitals.py").read_text(encoding="utf-8"), re.MULTILINE)
	assert len(shell_values) == 1, shell_values
	assert len(python_values) == 1, python_values
	assert int(shell_values[0]) == int(python_values[0])
	assert int(shell_values[0]) == 10


def test_vitals_cap_window_and_empty_states(fake_gh, tmp_path: Path) -> None:
	fixtures = _vitals_fixtures()
	fixtures[f"repos/{VITALS_REPO}/issues"] = {"body": []}
	fixtures[f"repos/{VITALS_REPO}/pulls"] = {"body": []}
	result, _calls = _vitals(fake_gh, tmp_path, fixtures, {"PIPELINE_WIP_CAP": "8", "PIPELINE_LOOP_VITALS_WINDOW_HOURS": "2"})
	# The window is inclusive: the 04:00 run is exactly two hours old.
	assert ("window_minutes=120 in_flight=2 cap=8 waiting=0 oldest_wait_minutes=na full_ci_runs=2 quick_ci_runs=0"
		" final_ci_failed=1 review_runs=1 merged=0 full_ci_per_merged=na review_runs_per_merged=na") in result.stdout, result.stdout
	other, _calls = _vitals(fake_gh, tmp_path, _vitals_fixtures("o/r"), repo="o/r", snapshot=[])
	assert " in_flight=0 cap=0 " in other.stdout
	invalid, _calls = _vitals(fake_gh, tmp_path, fixtures, {"PIPELINE_WIP_CAP": "many", "PIPELINE_LOOP_VITALS_WINDOW_HOURS": "0"})
	assert "window_minutes=360" in invalid.stdout and " cap=0 " in invalid.stdout


def test_vitals_full_listing_page_shrinks_the_window(fake_gh, tmp_path: Path) -> None:
	runs = [_ci_run(f"CI [pr:{n}]", "2026-12-02T05:00:00Z") for n in range(1, 100)] + [_ci_run("CI [pr:100]", "2026-12-02T04:00:00Z")]
	result, _calls = _vitals(fake_gh, tmp_path, _vitals_fixtures(), listing={"workflow_runs": runs})
	assert "window_minutes=120 " in result.stdout and " full_ci_runs=100 " in result.stdout and " review_runs=1 " in result.stdout, result.stdout


def test_vitals_full_review_page_inside_the_window_is_a_lower_bound(fake_gh, tmp_path: Path) -> None:
	fixtures = _vitals_fixtures()
	key = f"repos/{VITALS_REPO}/actions/workflows/internal-review.yml/runs"
	fixtures[key] = {"body": {"workflow_runs": [{"created_at": "2026-12-02T05:00:00Z"}] * 100}}
	result, _calls = _vitals(fake_gh, tmp_path, fixtures)
	assert " review_runs=100+ merged=2 " in result.stdout and result.stdout.strip().endswith("review_runs_per_merged=50.0+"), result.stdout
	# One run outside the window: the page reaches past it, so the count is exact.
	fixtures[key]["body"]["workflow_runs"] = [{"created_at": "2026-12-02T05:00:00Z"}] * 99 + [{"created_at": "2026-12-01T05:00:00Z"}]
	result, _calls = _vitals(fake_gh, tmp_path, fixtures)
	assert " review_runs=99 merged=2 " in result.stdout and result.stdout.strip().endswith("review_runs_per_merged=49.5"), result.stdout


def test_vitals_switch_off_and_bad_input_print_nothing(fake_gh, tmp_path: Path) -> None:
	for value in ("false", "0", "off", "No"):
		result, calls = _vitals(fake_gh, tmp_path, _vitals_fixtures(), {"PIPELINE_LOOP_VITALS_ENABLED": value})
		assert result.returncode == 0 and result.stdout == "" and calls == [], value
	for listing, snapshot in (({"message": "bad"}, None), (None, {"not": "a list"})):
		result, calls = _vitals(fake_gh, tmp_path, _vitals_fixtures(), listing=listing, snapshot=snapshot)
		assert result.returncode == 0 and result.stdout == "" and calls == []
	result, calls = _vitals(fake_gh, tmp_path, _vitals_fixtures(), repo="bad..repo/x")
	assert result.returncode == 0 and result.stdout == "" and calls == []


def test_sweep_prints_the_vitals_line_after_the_base_sync_pass(fake_gh, tmp_path: Path) -> None:
	fixtures = {f"repos/{REPO}/actions/workflows/ci.yml/runs?per_page=100": {"body": {"workflow_runs": []}}, "/status": {"body": {"statuses": []}}}
	result, _calls = _sweep(fake_gh, tmp_path, [{"number": 1, "head_ref": "ai/issue-1", "head_sha": SHA, "head_repo": REPO}], fixtures)
	lines = result.stdout.splitlines()
	vitals = [n for n, line in enumerate(lines) if line.startswith("PIPELINE_LOOP_VITALS ")]
	done = [n for n, line in enumerate(lines) if line.startswith("REVIEW_FINAL_CI_SWEEP_BASE_SYNC outcome=done")]
	assert len(vitals) == 1 and len(done) == 1 and vitals[0] < done[0], result.stdout + result.stderr
	assert " in_flight=1 cap=0 " in lines[vitals[0]]
	off, _calls = _sweep(fake_gh, tmp_path, [{"number": 1, "head_ref": "ai/issue-1", "head_sha": SHA}], fixtures,
		{"PIPELINE_LOOP_VITALS_ENABLED": "false"})
	assert "PIPELINE_LOOP_VITALS" not in off.stdout and "REVIEW_FINAL_CI_SWEEP_BASE_SYNC outcome=done" in off.stdout


def test_sweep_workflow_passes_the_vitals_switches() -> None:
	sweep = (REPO_ROOT / ".github/workflows/review_autofix_sweep.yml").read_text(encoding="utf-8")
	step = sweep[sweep.index("- name: Ensure the final CI run on reviewed PR heads"):]
	step = step[:step.index("\n      - name:")]
	for line in (
		"PIPELINE_LOOP_VITALS_ENABLED: ${{ vars.PIPELINE_LOOP_VITALS_ENABLED || 'true' }}",
		"PIPELINE_LOOP_VITALS_WINDOW_HOURS: ${{ vars.PIPELINE_LOOP_VITALS_WINDOW_HOURS || '6' }}",
		"PIPELINE_WIP_CAP: ${{ vars.PIPELINE_WIP_CAP || '' }}",
	):
		assert line in step, line


# ---------------------------------------------------------------------------
# Sweep: base sync after a failed final CI run


MERGE_SHA = "e" * 40
BASE_TIP = "f" * 40
OLD_FAILURE = "2026-01-01T00:00:00Z"
LISTING_KEY = f"repos/{REPO}/actions/workflows/ci.yml/runs?per_page=100"
SYNC_ENV = {
	"MERGE_BASE_SYNC_HEAD_POLL_ATTEMPTS": "1",
	"MERGE_BASE_SYNC_HEAD_POLL_SECONDS": "1",
	"MERGE_BASE_SYNC_MERGE_REF_POLL_ATTEMPTS": "0",
}


def _base_sync_fixtures(*, base: str = "ai/issue-9", ahead_by: int = 2, failed_at: str = OLD_FAILURE,
		comments: list | None = None, listing_runs: list | None = None, gate: str = "success",
		gate_creator: str = "pipeline-bot") -> dict:
	runs = listing_runs if listing_runs is not None else [
		{"head_sha": SHA, "status": "completed", "conclusion": "failure", "path": ".github/workflows/ci.yml",
			"event": "workflow_dispatch", "display_title": "CI [pr:1]", "updated_at": failed_at},
	]
	return {
		LISTING_KEY: {"body": {"workflow_runs": runs}},
		f"repos/{REPO}/commits/{SHA}/status": {"body": {"statuses": [{"context": "ai-review/head-gate", "state": gate}]}},
		f"repos/{REPO}/commits/{SHA}/statuses": {"body": [
			{"context": "ai-review/head-gate", "state": gate, "creator": {"login": gate_creator}},
			{"context": "ai-review/head-gate", "state": "pending", "creator": {"login": "pipeline-bot"}},
		]},
		f"repos/{REPO}/pulls/1": {"body": {"number": 1, "head": {"sha": MERGE_SHA, "ref": "ai/issue-1", "repo": {"full_name": REPO}},
			"base": {"ref": base}, "mergeable": True}},
		f"repos/{REPO}/compare/{SHA}...{base}": {"body": {"ahead_by": ahead_by, "files": [{"filename": "other.txt"}],
			"commits": [{"sha": "1" * 40}, {"sha": BASE_TIP}][-ahead_by:] if ahead_by else []}},
		f"repos/{REPO}/pulls/1/files": {"body": [{"filename": "docs/INVENTORY.md"}]},
		"user": {"body": {"login": "pipeline-bot"}},
		f"repos/{REPO}/issues/1/comments": {"body": comments or []},
		f"repos/{REPO}/pulls/1/update-branch": {"body": {}},
		f"repos/{REPO}/commits/{MERGE_SHA}": {"body": {"parents": [{"sha": SHA}, {"sha": BASE_TIP}],
			"commit": {"verification": {"verified": True}}, "committer": {"login": "web-flow"}}},
		f"repos/{REPO}/actions/workflows/ci.yml/runs?head_sha={MERGE_SHA}": {"body": {"workflow_runs": []}},
	}


def _puts(calls: list[list[str]]) -> list[list[str]]:
	return [call for call in calls if "PUT" in call]


def _posted_bodies(calls: list[list[str]]) -> list[str]:
	return [arg[len("body="):] for call in calls if "POST" in call for arg in call if arg.startswith("body=")]


def _sweep_one(fake_gh, tmp_path: Path, fixtures: dict, env: dict | None = None, ref: str = "ai/issue-1"):
	return _sweep(fake_gh, tmp_path, [{"number": 1, "head_ref": ref, "head_sha": SHA}], fixtures, {**SYNC_ENV, **(env or {})})


def test_base_sync_updates_a_behind_head_whose_final_run_failed(fake_gh, tmp_path: Path) -> None:
	result, calls = _sweep_one(fake_gh, tmp_path, _base_sync_fixtures())
	out = result.stdout + result.stderr
	assert "REVIEW_FINAL_CI_BASE_SYNC pr=1 head=" + SHA + " outcome=synced reason=behind base=ai/issue-9 behind_by=2 merge=" + MERGE_SHA in out, out
	puts = _puts(calls)
	assert len(puts) == 1 and f"repos/{REPO}/pulls/1/update-branch" in puts[0] and f"expected_head_sha={SHA}" in puts[0]
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1
	assert bodies[0].startswith("**Branch updated from `ai/issue-9` before merging**")
	assert "<!-- ai:final-ci-base-sync:v1 pr=1 -->" in bodies[0]
	assert "The final CI run on this head failed" in bodies[0]
	assert bodies[0].rstrip().endswith(f"<!-- ai:merge-base-sync:v1 pr=1 from={SHA} sync=1 base={BASE_TIP} merge={MERGE_SHA} -->")
	dispatches = _dispatches(calls)
	assert len(dispatches) == 1 and f"head_sha={MERGE_SHA}" in dispatches[0] and "ai/issue-1" in dispatches[0]
	assert "REVIEW_FINAL_CI_SWEEP_BASE_SYNC outcome=done candidates=1 checked=1" in out


def test_base_sync_marker_is_counted_and_read_by_the_review_gate(fake_gh, tmp_path: Path) -> None:
	"""The sweep's marker keeps the merge-path shape: the review gate parses it and the cap counts it."""
	result, calls = _sweep_one(fake_gh, tmp_path, _base_sync_fixtures())
	body = _posted_bodies(calls)[0]
	comments = [{"user": {"login": "pipeline-bot"}, "body": body}]
	script = LIB_PRELUDE + '_pr_base_sync_count 1; echo "count=${PR_BASE_SYNC_COUNT} final=${PR_BASE_SYNC_FINAL_CI_COUNT}"'
	result, _ = fake_gh(script, {"user": {"body": {"login": "pipeline-bot"}}, f"repos/{REPO}/issues/1/comments": {"body": comments}})
	assert "count=1 final=1" in result.stdout, result.stdout + result.stderr
	gate_comments = tmp_path / "gate_comments.json"
	gate_comments.write_text(json.dumps([{"author_login": "pipeline-bot", "body": body}]), encoding="utf-8")
	script = (f'source "{SCRIPTS}/gh_helpers.sh"; source "{SCRIPTS}/review_head_gate.sh"; '
		f'review_head_gate_freshness_sync "{REPO}" 1 "{MERGE_SHA}" "ai/issue-9" pipeline-bot "{gate_comments}"; echo "rc=$?"')
	result, _ = fake_gh(script, {
		f"repos/{REPO}/commits/{MERGE_SHA}": {"body": {"parents": [{"sha": SHA}, {"sha": BASE_TIP}], "commit": {"verification": {"verified": True}}, "committer": {"login": "web-flow"}}},
		f"repos/{REPO}/compare/{BASE_TIP}...ai/issue-9": {"body": {"status": "identical"}},
	})
	assert "outcome=skip reason=freshness_sync" in result.stdout and "rc=0" in result.stdout, result.stdout + result.stderr


def test_merge_path_marker_text_is_unchanged(fake_gh) -> None:
	script = LIB_PRELUDE + (f'PR_BASE_FRESHNESS_BASE_REF=main PR_BASE_FRESHNESS_BEHIND_BY=3 PR_BASE_FRESHNESS_OVERLAP=a.sh '
		f'_pr_base_sync_marker_post 1 "{SHA}" 1 2 "{BASE_TIP}" "{MERGE_SHA}"')
	_, calls = fake_gh(script, {f"repos/{REPO}/issues/1/comments": {"body": {}}})
	body = _posted_bodies(calls)[0]
	assert "`main` gained 3 commit(s) that touch files this PR also changes (a.sh), so CI must run on the combined tree first. This head was already approved" in body
	assert "final-ci-base-sync" not in body


def test_base_sync_waits_for_a_red_base(fake_gh, tmp_path: Path) -> None:
	fixtures = _base_sync_fixtures(base="main")
	fixtures[LISTING_KEY]["body"]["workflow_runs"].append(
		{"head_sha": "9" * 40, "head_branch": "main", "event": "push", "status": "completed", "conclusion": "failure",
			"path": ".github/workflows/ci.yml", "created_at": "2026-11-17T08:00:00Z"})
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures)
	assert "outcome=skipped reason=base_red base=main" in result.stdout, result.stdout + result.stderr
	assert _puts(calls) == [] and _dispatches(calls) == []


def test_base_sync_reads_the_base_result_when_the_listing_has_none(fake_gh, tmp_path: Path) -> None:
	fixtures = _base_sync_fixtures(base="orchestrator/project-5")
	fixtures[f"repos/{REPO}/actions/workflows/ci.yml/runs?branch=orchestrator/project-5&status=completed"] = {"body": {"workflow_runs": [
		{"event": "push", "conclusion": "failure", "created_at": "2026-11-17T07:00:00Z"},
		{"event": "push", "conclusion": "success", "created_at": "2026-11-17T08:00:00Z"},
		# Dispatch final runs are not the base's own result (issue #10156).
		{"event": "workflow_dispatch", "conclusion": "failure", "created_at": "2026-11-17T09:00:00Z"},
	]}}
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures)
	assert "outcome=synced reason=behind base=orchestrator/project-5" in result.stdout, result.stdout + result.stderr
	assert len(_puts(calls)) == 1
	assert not any("&event=push" in arg for call in calls for arg in call)


def test_base_sync_reads_a_red_scheduled_run_as_a_red_base(fake_gh, tmp_path: Path) -> None:
	# Issue #10156: main's push runs are a delta suite; a failed scheduled full
	# run newer than a green push run is a red base.
	fixtures = _base_sync_fixtures(base="main")
	fixtures[LISTING_KEY]["body"]["workflow_runs"].extend([
		{"head_sha": "8" * 40, "head_branch": "main", "event": "push", "status": "completed", "conclusion": "success",
			"path": ".github/workflows/ci.yml", "created_at": "2026-11-17T07:00:00Z"},
		{"head_sha": "9" * 40, "head_branch": "main", "event": "schedule", "status": "completed", "conclusion": "failure",
			"path": ".github/workflows/ci.yml", "created_at": "2026-11-17T08:00:00Z"},
	])
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures)
	assert "outcome=skipped reason=base_red base=main" in result.stdout, result.stdout + result.stderr
	assert _puts(calls) == [] and _dispatches(calls) == []


def test_base_sync_orders_base_runs_by_completion(fake_gh, tmp_path: Path) -> None:
	# Push and scheduled runs overlap: a delta push created after a scheduled
	# full run but finishing green first must not hide the red scheduled run.
	fixtures = _base_sync_fixtures(base="main")
	fixtures[LISTING_KEY]["body"]["workflow_runs"].extend([
		{"head_sha": "9" * 40, "head_branch": "main", "event": "schedule", "status": "completed", "conclusion": "failure",
			"path": ".github/workflows/ci.yml", "created_at": "2026-11-17T07:00:00Z", "updated_at": "2026-11-17T07:40:00Z"},
		{"head_sha": "8" * 40, "head_branch": "main", "event": "push", "status": "completed", "conclusion": "success",
			"path": ".github/workflows/ci.yml", "created_at": "2026-11-17T07:05:00Z", "updated_at": "2026-11-17T07:15:00Z"},
	])
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures)
	assert "outcome=skipped reason=base_red base=main" in result.stdout, result.stdout + result.stderr
	assert _puts(calls) == [] and _dispatches(calls) == []


def test_base_sync_green_push_created_before_the_red_run_finished_does_not_clear_it(fake_gh, tmp_path: Path) -> None:
	# The delta push chose its base while the scheduled full run was running;
	# the scheduled run failed, then the push finished green. The base is red.
	fixtures = _base_sync_fixtures(base="main")
	fixtures[LISTING_KEY]["body"]["workflow_runs"].extend([
		{"head_sha": "9" * 40, "head_branch": "main", "event": "schedule", "status": "completed", "conclusion": "failure",
			"path": ".github/workflows/ci.yml", "created_at": "2026-11-17T07:00:00Z", "updated_at": "2026-11-17T07:10:00Z"},
		{"head_sha": "8" * 40, "head_branch": "main", "event": "push", "status": "completed", "conclusion": "success",
			"path": ".github/workflows/ci.yml", "created_at": "2026-11-17T07:05:00Z", "updated_at": "2026-11-17T07:15:00Z"},
	])
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures)
	assert "outcome=skipped reason=base_red base=main" in result.stdout, result.stdout + result.stderr
	assert _puts(calls) == [] and _dispatches(calls) == []


def test_base_sync_green_run_created_after_the_red_run_finished_clears_it(fake_gh, tmp_path: Path) -> None:
	fixtures = _base_sync_fixtures(base="main")
	fixtures[LISTING_KEY]["body"]["workflow_runs"].extend([
		{"head_sha": "9" * 40, "head_branch": "main", "event": "schedule", "status": "completed", "conclusion": "failure",
			"path": ".github/workflows/ci.yml", "created_at": "2026-11-17T07:00:00Z", "updated_at": "2026-11-17T07:10:00Z"},
		{"head_sha": "8" * 40, "head_branch": "main", "event": "push", "status": "completed", "conclusion": "success",
			"path": ".github/workflows/ci.yml", "created_at": "2026-11-17T07:11:00Z", "updated_at": "2026-11-17T07:30:00Z"},
	])
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures)
	assert "outcome=synced reason=behind base=main" in result.stdout, result.stdout + result.stderr
	assert len(_puts(calls)) == 1


def test_base_sync_green_push_queued_behind_the_red_run_clears_it(fake_gh, tmp_path: Path) -> None:
	# Same-group push runs on stable: the green push was created before the
	# red one finished but only started after it, so it clears the red.
	fixtures = _base_sync_fixtures(base="stable")
	fixtures[LISTING_KEY]["body"]["workflow_runs"].extend([
		{"head_sha": "9" * 40, "head_branch": "stable", "event": "push", "status": "completed", "conclusion": "failure",
			"path": ".github/workflows/ci.yml", "created_at": "2026-11-17T07:00:00Z", "run_started_at": "2026-11-17T07:00:05Z",
			"updated_at": "2026-11-17T07:30:00Z"},
		{"head_sha": "8" * 40, "head_branch": "stable", "event": "push", "status": "completed", "conclusion": "success",
			"path": ".github/workflows/ci.yml", "created_at": "2026-11-17T07:15:00Z", "run_started_at": "2026-11-17T07:30:05Z",
			"updated_at": "2026-11-17T08:00:00Z"},
	])
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures)
	assert "outcome=synced reason=behind base=stable" in result.stdout, result.stdout + result.stderr
	assert len(_puts(calls)) == 1


def test_base_sync_partial_rerun_of_a_delta_push_does_not_clear_a_red_run(fake_gh, tmp_path: Path) -> None:
	# A re-run (run_attempt 2) of the delta push starts after the scheduled
	# full run failed but reuses its first attempt's delta selection.
	fixtures = _base_sync_fixtures(base="main")
	fixtures[LISTING_KEY]["body"]["workflow_runs"].extend([
		{"head_sha": "9" * 40, "head_branch": "main", "event": "schedule", "status": "completed", "conclusion": "failure",
			"path": ".github/workflows/ci.yml", "created_at": "2026-11-17T07:00:00Z", "updated_at": "2026-11-17T07:10:00Z"},
		{"head_sha": "8" * 40, "head_branch": "main", "event": "push", "status": "completed", "conclusion": "success",
			"path": ".github/workflows/ci.yml", "created_at": "2026-11-17T07:05:00Z", "run_started_at": "2026-11-17T07:30:00Z",
			"run_attempt": 2, "updated_at": "2026-11-17T07:45:00Z"},
	])
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures)
	assert "outcome=skipped reason=base_red base=main" in result.stdout, result.stdout + result.stderr
	assert _puts(calls) == [] and _dispatches(calls) == []


@pytest.mark.parametrize("conclusion", ["timed_out", "startup_failure"])
def test_base_sync_reads_a_timed_out_scheduled_run_as_a_red_base(fake_gh, tmp_path: Path, conclusion: str) -> None:
	# Every conclusion that reports a result other than success is red, as in
	# the triage readers; only cancelled, skipped, neutral and empty are dropped.
	fixtures = _base_sync_fixtures(base="main")
	fixtures[LISTING_KEY]["body"]["workflow_runs"].extend([
		{"head_sha": "8" * 40, "head_branch": "main", "event": "push", "status": "completed", "conclusion": "success",
			"path": ".github/workflows/ci.yml", "created_at": "2026-11-17T07:00:00Z", "updated_at": "2026-11-17T07:20:00Z"},
		{"head_sha": "9" * 40, "head_branch": "main", "event": "schedule", "status": "completed", "conclusion": conclusion,
			"path": ".github/workflows/ci.yml", "created_at": "2026-11-17T07:30:00Z", "updated_at": "2026-11-17T08:30:00Z"},
		{"head_sha": "7" * 40, "head_branch": "main", "event": "push", "status": "completed", "conclusion": "cancelled",
			"path": ".github/workflows/ci.yml", "created_at": "2026-11-17T08:40:00Z", "updated_at": "2026-11-17T08:41:00Z"},
	])
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures)
	assert "outcome=skipped reason=base_red base=main" in result.stdout, result.stdout + result.stderr
	assert _puts(calls) == [] and _dispatches(calls) == []


def test_base_sync_fallback_read_counts_a_red_scheduled_run(fake_gh, tmp_path: Path) -> None:
	fixtures = _base_sync_fixtures(base="orchestrator/project-5")
	fixtures[f"repos/{REPO}/actions/workflows/ci.yml/runs?branch=orchestrator/project-5&status=completed"] = {"body": {"workflow_runs": [
		{"event": "push", "conclusion": "success", "created_at": "2026-11-17T07:00:00Z"},
		{"event": "schedule", "conclusion": "failure", "created_at": "2026-11-17T08:00:00Z"},
	]}}
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures)
	assert "outcome=skipped reason=base_red base=orchestrator/project-5" in result.stdout, result.stdout + result.stderr
	assert _puts(calls) == []


@pytest.mark.parametrize(
	("overrides", "env", "reason"),
	[
		({"ahead_by": 0}, {}, "reason=up_to_date"),
		({"failed_at": "2099-01-01T00:00:00Z"}, {}, "reason=too_recent"),
		({"gate": "pending"}, {}, "reason=gate_pending"),
		({"gate_creator": "someone-else"}, {}, "reason=gate_untrusted"),
		({"comments": [{"user": {"login": "pipeline-bot"}, "body": f"**Branch updated from `x` before merging** <!-- ai:final-ci-base-sync:v1 pr=1 -->\n\n<!-- ai:merge-base-sync:v1 pr=1 from={SHA} sync={n} base={BASE_TIP} merge={MERGE_SHA} -->"} for n in (1, 2, 3)]},
			{}, "reason=max_syncs syncs=3 max=3"),
		({}, {"FINAL_CI_SWEEP_BASE_SYNC_MAX": "0"}, "reason=cap_zero"),
		({}, {"DRY_RUN": "true"}, "outcome=dry_run reason=behind"),
	],
)
def test_base_sync_skips(fake_gh, tmp_path: Path, overrides: dict, env: dict, reason: str) -> None:
	result, calls = _sweep_one(fake_gh, tmp_path, _base_sync_fixtures(**overrides), env)
	assert reason in result.stdout, result.stdout + result.stderr
	assert _puts(calls) == [] and _dispatches(calls) == [] and _posted_bodies(calls) == []


@pytest.mark.parametrize(
	"active",
	["internal-review.yml:ai/issue-1 1\n", "review_autofix.yml:pr:1 2\n", "incomplete\n", None],
)
def test_base_sync_waits_for_an_active_review_run(fake_gh, tmp_path: Path, active: str | None) -> None:
	active_file = tmp_path / "active-review-runs.txt"
	env = {}
	if active is None:
		env["FINAL_CI_SWEEP_ACTIVE_REVIEW_RUNS"] = str(tmp_path / "missing.txt")
	else:
		active_file.write_text(active, encoding="utf-8")
	result, calls = _sweep_one(fake_gh, tmp_path, _base_sync_fixtures(), env)
	assert "outcome=skipped reason=review_in_flight head_ref=ai/issue-1" in result.stdout, result.stdout + result.stderr
	assert _puts(calls) == [] and not any("compare/" in " ".join(c) for c in calls)
	# Stopped before any API call, so it does not use up the per-tick cap.
	assert "REVIEW_FINAL_CI_SWEEP_BASE_SYNC outcome=done candidates=1 checked=0" in result.stdout


def test_base_sync_ignores_other_prs_active_runs(fake_gh, tmp_path: Path) -> None:
	(tmp_path / "active-review-runs.txt").write_text("internal-review.yml:ai/issue-10 1\nreview_autofix.yml:pr:11 1\ninternal-review.yml:ai/issue-1 0\n", encoding="utf-8")
	result, calls = _sweep_one(fake_gh, tmp_path, _base_sync_fixtures())
	assert "outcome=synced reason=behind" in result.stdout, result.stdout + result.stderr


def test_base_sync_takes_the_oldest_failure_first(fake_gh, tmp_path: Path) -> None:
	other = "c" * 40
	fixtures = _base_sync_fixtures(listing_runs=[
		{"head_sha": SHA, "status": "completed", "conclusion": "failure", "path": ".github/workflows/ci.yml", "display_title": "CI [pr:1]", "updated_at": "2026-01-02T00:00:00Z"},
		{"head_sha": other, "status": "completed", "conclusion": "failure", "path": ".github/workflows/ci.yml", "display_title": "CI [pr:2]", "updated_at": "2026-01-01T00:00:00Z"},
	])
	snapshot = [{"number": 1, "head_ref": "ai/issue-1", "head_sha": SHA}, {"number": 2, "head_ref": "ai/issue-2", "head_sha": other}]
	result, _ = _sweep(fake_gh, tmp_path, snapshot, fixtures, {**SYNC_ENV, "FINAL_CI_SWEEP_MAX_PER_TICK": "1"})
	lines = [line for line in result.stdout.splitlines() if line.startswith("REVIEW_FINAL_CI_BASE_SYNC ")]
	assert len(lines) == 1 and lines[0].startswith(f"REVIEW_FINAL_CI_BASE_SYNC pr=2 head={other}"), result.stdout


def test_base_sync_skips_an_unknown_failure_time(fake_gh, tmp_path: Path) -> None:
	"""A failed run without `updated_at` must not count as old enough (GNU date reads "-" as today)."""
	fixtures = _base_sync_fixtures(listing_runs=[])
	fixtures[RUNS_KEY] = {"body": {"workflow_runs": [{"path": ".github/workflows/ci.yml", "head_sha": SHA, "event": "pull_request",
		"status": "completed", "conclusion": "failure", "display_title": "AI implementation for issue #1"}]}}
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures)
	assert "outcome=skipped reason=failed_at_unknown" in result.stdout, result.stdout + result.stderr
	assert _puts(calls) == []


def test_base_sync_switch_off_makes_no_base_sync_call(fake_gh, tmp_path: Path) -> None:
	result, calls = _sweep_one(fake_gh, tmp_path, _base_sync_fixtures(), {"FINAL_CI_SWEEP_BASE_SYNC_ENABLED": "false"})
	assert "REVIEW_FINAL_CI_SWEEP_BASE_SYNC outcome=disabled" in result.stdout
	assert not any("compare/" in " ".join(call) or "status" in " ".join(call) for call in calls)


@pytest.mark.parametrize(
	"runs",
	[
		[{"status": "completed", "conclusion": "failure"}, {"status": "completed", "conclusion": "success"}],
		[{"status": "completed", "conclusion": "failure"}, {"status": "in_progress", "conclusion": None}],
		[{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:1] [sync-quick]"}],
		[{"status": "completed", "conclusion": "cancelled"}],
	],
)
def test_base_sync_ignores_heads_without_a_settled_failure(fake_gh, tmp_path: Path, runs: list) -> None:
	listing = [{"head_sha": SHA, "path": ".github/workflows/ci.yml", "updated_at": OLD_FAILURE, "display_title": "CI [pr:1]", **r} for r in runs]
	fixtures = _base_sync_fixtures(listing_runs=listing)
	fixtures[RUNS_KEY] = {"body": {"workflow_runs": []}}
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures, {"DRY_RUN": "true"})
	assert "REVIEW_FINAL_CI_BASE_SYNC" not in result.stdout, result.stdout
	assert _puts(calls) == []


def test_base_sync_takes_an_old_pull_request_run_found_by_the_head_read(fake_gh, tmp_path: Path) -> None:
	"""A retired `pull_request` run outside the listing: `_pr_ensure_final_ci` finds it and the head is queued."""
	fixtures = _base_sync_fixtures(listing_runs=[])
	fixtures[RUNS_KEY] = {"body": {"workflow_runs": [{"path": ".github/workflows/ci.yml", "head_sha": SHA, "event": "pull_request",
		"status": "completed", "conclusion": "failure", "display_title": "AI implementation for issue #1", "updated_at": OLD_FAILURE}]}}
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures)
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI pr=1 head={SHA} outcome=exists reason=failure" in out
	assert "outcome=synced reason=behind" in out, out
	assert len(_puts(calls)) == 1


def test_ensure_reports_the_failure_time(fake_gh) -> None:
	result, _ = _ensure(fake_gh, {RUNS_KEY: {"body": _runs(
		{"status": "completed", "conclusion": "failure", "updated_at": "2026-11-16T10:00:00Z"},
		{"status": "completed", "conclusion": "failure", "updated_at": "2026-11-16T12:00:00Z"},
	)}})
	script_out = result.stdout
	assert "outcome=exists reason=failure" in script_out
	result, _ = fake_gh(LIB_PRELUDE + f'_pr_ensure_final_ci "{REPO}" 7 "{SHA}" ai/issue-1; echo "at=${{PR_FINAL_CI_FAILED_AT}} reason=${{PR_FINAL_CI_REASON}}"',
		{RUNS_KEY: {"body": _runs({"status": "completed", "conclusion": "failure", "updated_at": "2026-11-16T10:00:00Z"},
			{"status": "completed", "conclusion": "failure", "updated_at": "2026-11-16T12:00:00Z"})}},
		{"REVIEW_FINAL_CI_WORKFLOW": "ci.yml"})
	assert "at=2026-11-16T12:00:00Z reason=failure" in result.stdout, result.stdout + result.stderr


# ---------------------------------------------------------------------------
# Wiring


def test_review_autofix_exports_the_input_and_the_sweep_runs_the_helper() -> None:
	import yaml

	review = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "review_autofix.yml").read_text(encoding="utf-8"))
	on = review.get("on") or review.get(True)
	assert on["workflow_call"]["inputs"]["final_ci_workflow"]["default"] == ""
	assert review["env"]["REVIEW_FINAL_CI_WORKFLOW"] == "${{ inputs.final_ci_workflow || '' }}"
	auto_merge = (SCRIPTS / "review_enable_auto_merge.sh").read_text(encoding="utf-8")
	assert auto_merge.count("review_enable_auto_merge_ensure_final_ci\n") >= 2
	assert 'PR_CHECKS_HEAD_REF="${_orch_pr_head_ref}"' in auto_merge
	sweep = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "review_autofix_sweep.yml").read_text(encoding="utf-8"))
	step = next(s for s in sweep["jobs"]["sweep"]["steps"] if s.get("name") == "Ensure the final CI run on reviewed PR heads")
	assert step["run"] == "bash .ci-rerun-support/scripts/review_final_ci_sweep.sh"
	assert "REVIEW_FINAL_CI_WORKFLOW" in step["env"]
	assert step["env"]["FINAL_CI_SWEEP_BASE_SYNC_ENABLED"] == "${{ vars.FINAL_CI_SWEEP_BASE_SYNC_ENABLED || 'true' }}"
	assert step["env"]["FINAL_CI_SWEEP_BASE_SYNC_MIN_AGE_MINUTES"] == "${{ vars.FINAL_CI_SWEEP_BASE_SYNC_MIN_AGE_MINUTES || '30' }}"
	assert step["env"]["FINAL_CI_SWEEP_BASE_SYNC_MAX"] == "${{ vars.FINAL_CI_SWEEP_BASE_SYNC_MAX || '3' }}"
	assert step["env"]["FINAL_CI_SWEEP_ACTIVE_REVIEW_RUNS"] == "${{ runner.temp }}/final-ci-active-review-runs.txt"
	# Issue #10093: the stale-workflow switch and what the hand-back reads.
	assert step["env"]["FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED"] == "${{ vars.FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED || 'true' }}"
	assert step["env"]["FINAL_CI_FAILED_REDISPATCH_ENABLED"] == "${{ vars.FINAL_CI_FAILED_REDISPATCH_ENABLED || 'true' }}"
	assert "ALLOW_WORKFLOW_EDITS" in step["env"]
	enumerate_step = next(s for s in sweep["jobs"]["sweep"]["steps"] if s.get("name") == "Enumerate open PRs and dispatch internal-review.yml")
	assert '> "${RUNNER_TEMP}/final-ci-active-review-runs.txt"' in enumerate_step["run"]
	assert enumerate_step["run"].index("final-ci-active-review-runs.txt") > enumerate_step["run"].index('snapshot_active_review_runs "${wf}"')


# ---------------------------------------------------------------------------
# Head-gate state in the sweep snapshot (scripts/review_sweep_head_gate.sh)
# and the final-CI sweep's use of it.


def test_sweep_checks_known_success_heads_first_and_reads_no_known_state(fake_gh, tmp_path: Path) -> None:
	"""2026-11-17 08:30: the cap of 10 went to gate-pending heads listed first
	(checked=10 gate_not_success=10 ensured=0). Known-success heads go first,
	known non-success heads cost neither a read nor a cap slot."""
	shas = {n: f"{n:040x}" for n in range(1, 7)}
	snapshot = [
		{"number": 1, "head_ref": "ai/issue-1", "head_sha": shas[1], "head_gate_state": "pending"},
		{"number": 2, "head_ref": "ai/issue-2", "head_sha": shas[2], "head_gate_state": "pending"},
		{"number": 3, "head_ref": "ai/issue-3", "head_sha": shas[3]},  # unknown: read
		{"number": 4, "head_ref": "ai/issue-4", "head_sha": shas[4], "head_gate_state": "failure"},
		{"number": 5, "head_ref": "ai/issue-5", "head_sha": shas[5], "head_gate_state": "success"},
		{"number": 6, "head_ref": "ai/issue-6", "head_sha": shas[6], "head_gate_state": "success"},
	]
	fixtures = {
		f"repos/{REPO}/actions/workflows/ci.yml/runs?per_page=100": {"body": {"workflow_runs": []}},
		"/status": {"body": {"statuses": [{"context": "ai-review/head-gate", "state": "pending"}]}},
		"/actions/workflows/ci.yml/runs?head_sha=": {"body": {"workflow_runs": []}},
	}
	result, calls = _sweep(fake_gh, tmp_path, snapshot, fixtures, {"FINAL_CI_SWEEP_MAX_PER_TICK": "2"})
	assert "candidates=6 checked=2 gate_not_success=3 ensured=2 cap=2" in result.stdout, result.stdout + result.stderr
	assert sorted(d[d.index("-f") + 1] for d in _dispatches(calls)) == ["pr_number=5", "pr_number=6"]
	assert not any(call[1].endswith("/status") for call in calls if len(call) > 1 and call[0] == "api")


def _gate_page(*nodes: tuple) -> dict:
	"""GraphQL page: (number, head oid, commit oid, state or None)."""
	return {"data": {"repository": {"pullRequests": {
		"pageInfo": {"hasNextPage": False, "endCursor": None},
		"nodes": [{"number": n, "headRefOid": head, "commits": {"nodes": [{"commit": {
			"oid": oid, "status": None if state is None else {"context": {"state": state} if state != "-" else None}}}]}}
			for n, head, oid, state in nodes],
	}}}}


HELPER_PRELUDE = f"""
set -uo pipefail
source "{SCRIPTS}/review_sweep_head_gate.sh"
"""


def test_annotate_adds_the_gate_state_only_for_the_snapshot_head(fake_gh) -> None:
	c_sha = "c" * 40
	snapshot = [
		{"number": 1, "head_sha": SHA}, {"number": 2, "head_sha": OTHER_SHA},
		{"number": 3, "head_sha": c_sha}, {"number": 4, "head_sha": "d" * 40}, {"number": 5, "head_sha": "e" * 40},
	]
	page = _gate_page(
		(1, SHA, SHA, "SUCCESS"),
		(2, c_sha, c_sha, "SUCCESS"),  # head moved since the snapshot: unknown
		(3, c_sha, c_sha, "-"),  # no head-gate status: absent
		(4, "d" * 40, "d" * 40, "PENDING"),
	)  # PR 5 missing from the read: unknown
	script = HELPER_PRELUDE + f"printf '%s' {json.dumps(json.dumps(snapshot))} | review_sweep_annotate_head_gate {REPO}"
	result, calls = fake_gh(script, {"graphql": {"body": page}})
	rows = {row["number"]: row for row in json.loads(result.stdout)}
	assert rows[1]["head_gate_state"] == "success"
	assert "head_gate_state" not in rows[2]
	assert rows[3]["head_gate_state"] == "absent"
	assert rows[4]["head_gate_state"] == "pending"
	assert "head_gate_state" not in rows[5]
	assert "REVIEW_SWEEP_HEAD_GATE outcome=annotated prs=5 annotated=3 success=1" in result.stderr
	assert len(calls) == 1 and calls[0][:2] == ["api", "graphql"] and "--paginate" in calls[0]


@pytest.mark.parametrize("fixture", [{"graphql": {"rc": 1}}, {"graphql": {"body": {"errors": [{"message": "x"}]}}}])
def test_annotate_fails_open_with_the_snapshot_unchanged(fake_gh, fixture: dict) -> None:
	snapshot = [{"number": 1, "head_sha": SHA, "title": "t"}]
	script = HELPER_PRELUDE + f"printf '%s' {json.dumps(json.dumps(snapshot))} | review_sweep_annotate_head_gate {REPO}"
	result, _ = fake_gh(script, fixture)
	assert json.loads(result.stdout) == snapshot
	assert "REVIEW_SWEEP_HEAD_GATE outcome=read_failed reason=graphql prs=1" in result.stderr


@pytest.mark.parametrize("runs, expected", [
	([], "none"),
	([{"status": "in_progress", "conclusion": None}], "in_flight"),
	# Issue #10925: a delta run re-running its failed jobs (attempt 2) is in flight.
	([{"status": "in_progress", "conclusion": None, "display_title": "CI [pr:7] [delta]", "run_attempt": 2}], "in_flight"),
	([{"status": "completed", "conclusion": "failure"}, {"status": "completed", "conclusion": "success"}], "success"),
	([{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:7]"}], "failure"),
	([{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:7] [sync-quick]"}], "none"),
	([{"status": "completed", "conclusion": "cancelled"}], "none"),
	([{"status": "completed", "conclusion": "failure", "path": ".github/workflows/other.yml"}], "none"),
])
def test_final_ci_state_matches_the_ensure_decision(fake_gh, runs: list, expected: str) -> None:
	script = HELPER_PRELUDE + f'review_sweep_final_ci_state {REPO} {SHA} ci.yml'
	result, calls = fake_gh(script, {RUNS_KEY: {"body": _runs(*runs)}})
	assert result.stdout.strip() == expected, result.stdout + result.stderr
	assert len(calls) == 1


def test_final_ci_state_read_failure_and_bad_input(fake_gh) -> None:
	result, _ = fake_gh(HELPER_PRELUDE + f'review_sweep_final_ci_state {REPO} {SHA}', {RUNS_KEY: {"rc": 1}})
	assert result.stdout.strip() == "read_failed"
	result, calls = fake_gh(HELPER_PRELUDE + f'review_sweep_final_ci_state {REPO} nothex', {})
	assert result.stdout.strip() == "read_failed" and calls == []


# ---------------------------------------------------------------------------
# Base update for a refused final-CI dispatch (_pr_final_ci_refused_base_update)

REFUSED_BASE_TIP = "f" * 40
UPDATE_SHA = "9" * 40


def _contents(text: str) -> dict:
	return {"body": {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}}


OLD_CI = "name: CI\non:\n  pull_request:\n  push:\n"
NEW_CI = "name: CI\non:\n  push:\n  workflow_dispatch:\n    inputs: {}\n"


def _refused_fixtures(head_ci: str = OLD_CI, base_ci: str = NEW_CI) -> dict:
	return {
		**WAIT_FIXTURES,
		f"repos/{REPO}/contents/.github/workflows/ci.yml?ref={SHA}": _contents(head_ci),
		f"repos/{REPO}/contents/.github/workflows/ci.yml?ref=main": _contents(base_ci),
		f"repos/{REPO}/pulls/7/update-branch": {"body": {"message": "Updating pull request branch."}},
		f"repos/{REPO}/pulls/7": {"body": {"head": {"sha": UPDATE_SHA, "ref": "ai/issue-1", "repo": {"full_name": REPO}}, "mergeable": True}},
		f"repos/{REPO}/commits/{UPDATE_SHA}": {"body": {
			"parents": [{"sha": SHA}, {"sha": REFUSED_BASE_TIP}], "committer": {"login": "web-flow"},
			"commit": {"verification": {"verified": True}}}},
		f"repos/{REPO}/issues/7/comments": {"body": {"id": 1}},
	}


def _refused_wait(fake_gh, fixtures: dict, env: dict | None = None):
	script = LIB_PRELUDE + f'_pr_wait_for_required_checks 7 "{SHA}" main 5; echo "rc=$? outcome=${{PR_CHECKS_WAIT_OUTCOME}}"'
	full_env = {
		"AUTO_MERGE_CHECKS_POLL_SECONDS": "30",
		"AUTO_MERGE_REQUIRED_CI_CHECK": "lint",
		"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "",
		"PR_CHECKS_HEAD_REF": "ai/issue-1",
		"REVIEW_FINAL_CI_WORKFLOW": "ci.yml",
		"FAKE_GH_DISPATCH_RC": "1",
		"MERGE_BASE_SYNC_HEAD_POLL_SECONDS": "1",
		"MERGE_BASE_SYNC_HEAD_POLL_ATTEMPTS": "1",
		"MERGE_BASE_SYNC_MERGE_REF_POLL_ATTEMPTS": "0",
		# What _pr_base_fresh_for_merge left behind for this head (clean).
		"PR_BASE_FRESHNESS_OUTCOME": "clean",
		"PR_BASE_FRESHNESS_HEAD_SHA": SHA,
		"PR_BASE_FRESHNESS_BASE_SHA": REFUSED_BASE_TIP,
		"PR_BASE_FRESHNESS_BASE_REF": "main",
		"PR_BASE_FRESHNESS_BEHIND_BY": "21",
	}
	full_env.update(env or {})
	return fake_gh(script, fixtures, full_env)


def _refused_puts(calls: list[list[str]]) -> list[list[str]]:
	return [c for c in calls if c[:3] == ["api", "-X", "PUT"]]


def test_refused_dispatch_updates_the_approved_branch_once(fake_gh) -> None:
	result, calls = _refused_wait(fake_gh, _refused_fixtures())
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_BASE_UPDATE pr=7 head={SHA} outcome=updated reason=workflow_predates_dispatch" in out, out
	assert "reason=final_ci_dispatch_failed" in out and "rc=1 outcome=timeout" in out
	puts = _refused_puts(calls)
	assert len(puts) == 1 and puts[0][3] == f"repos/{REPO}/pulls/7/update-branch" and f"expected_head_sha={SHA}" in puts[0]
	posts = [c for c in calls if c[:3] == ["api", "-X", "POST"]]
	assert len(posts) == 1
	body = posts[0][-1]
	assert body.startswith("body=**Branch updated from `main` before merging**")
	assert "predates its `workflow_dispatch` trigger" in body
	assert body.rstrip().endswith(f"<!-- ai:merge-base-sync:v1 pr=7 from={SHA} sync=1 base={REFUSED_BASE_TIP} merge={UPDATE_SHA} -->")
	# The update head's final CI is dispatched right away (refused here too by the fake).
	assert any(f"head_sha={UPDATE_SHA}" in arg for d in _dispatches(calls) for arg in d)


@pytest.mark.parametrize("fixtures, env, reason", [
	(_refused_fixtures(head_ci=NEW_CI), {}, "head_workflow_yes"),
	(_refused_fixtures(head_ci="name: CI\non: [push, workflow_dispatch]\n"), {}, "head_workflow_yes"),
	(_refused_fixtures(head_ci='name: CI\n"on": {"push": {}, "workflow_dispatch": {}}\n'), {}, "head_workflow_yes"),
	(_refused_fixtures(head_ci="name: CI\non:\n  push:\n  # workflow_dispatch:\n", base_ci=OLD_CI), {}, "base_workflow_no"),
	(_refused_fixtures(base_ci=OLD_CI), {}, "base_workflow_no"),
	({**WAIT_FIXTURES}, {}, "head_workflow_unreadable"),
	(_refused_fixtures(), {"PR_BASE_FRESHNESS_OUTCOME": "fresh"}, "freshness_fresh"),
	(_refused_fixtures(), {"PR_BASE_FRESHNESS_HEAD_SHA": OTHER_SHA}, "freshness_clean"),
	(_refused_fixtures(), {"FINAL_CI_REFUSED_BASE_UPDATE_ENABLED": "false"}, "disabled"),
])
def test_refused_dispatch_base_update_skips(fake_gh, fixtures: dict, env: dict, reason: str) -> None:
	result, calls = _refused_wait(fake_gh, fixtures, env)
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_BASE_UPDATE pr=7 head={SHA} outcome=skipped reason={reason}" in out, out
	assert _refused_puts(calls) == []
	assert "rc=1 outcome=timeout" in out


def test_other_dispatch_failures_never_update_the_branch(fake_gh) -> None:
	"""A fork head or an unreadable head ref is not a stale workflow file."""
	env = {"PR_CHECKS_HEAD_REF": ""}
	fixtures = {**_refused_fixtures(), f"repos/{REPO}/pulls/7": {"body": {"head": {"ref": "x", "repo": {"full_name": "fork/r"}}}}}
	result, calls = _refused_wait(fake_gh, fixtures, env)
	out = result.stdout + result.stderr
	assert "reason=fork_head" in out, out
	assert "REVIEW_FINAL_CI_BASE_UPDATE" not in out
	assert _refused_puts(calls) == []


def test_refused_dispatch_marker_numbers_the_update_after_earlier_syncs(fake_gh) -> None:
	earlier = [
		{"user": {"login": "bot"}, "body": f"**Branch updated from `main` before merging** (update {k}; warning threshold 2).\n\nx\n\n<!-- ai:merge-base-sync:v1 pr=7 from={OTHER_SHA} sync={k} -->"}
		for k in (1, 2)
	]
	fixtures = {**_refused_fixtures(), f"repos/{REPO}/issues/7/comments": {"body": earlier}, "user": {"body": {"login": "bot"}}}
	result, calls = _refused_wait(fake_gh, fixtures)
	out = result.stdout + result.stderr
	assert "outcome=updated reason=workflow_predates_dispatch" in out, out
	body = [c for c in calls if c[:3] == ["api", "-X", "POST"]][0][-1]
	assert "(update 3; warning threshold 2)" in body
	assert f"from={SHA} sync=3 base={REFUSED_BASE_TIP} merge={UPDATE_SHA} -->" in body
	assert "predates its `workflow_dispatch` trigger" in body



# ---------------------------------------------------------------------------
# Sweep: priority lane (issue #10048)


def _lane_snapshot(updated_at: str = "") -> list:
	if not updated_at:
		updated_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
	return [
		{"number": n, "head_ref": f"ai/issue-{n}", "head_sha": f"{n:040x}", "head_gate_state": "success",
			"priority_lane": n == 3, "updated_at": updated_at}
		for n in (1, 2, 3)
	]


LANE_FIXTURES = {
	f"repos/{REPO}/actions/workflows/ci.yml/runs?per_page=100": {"body": {"workflow_runs": []}},
	"runs?head_sha=": {"body": {"workflow_runs": []}},
}


def _dispatched_prs(calls: list[list[str]]) -> list[str]:
	return [arg.split("=", 1)[1] for call in _dispatches(calls) for arg in call if arg.startswith("pr_number=")]


def test_sweep_checks_priority_heads_first_under_the_cap(fake_gh, tmp_path: Path) -> None:
	result, calls = _sweep(fake_gh, tmp_path, _lane_snapshot(), LANE_FIXTURES, {"FINAL_CI_SWEEP_MAX_PER_TICK": "1"})
	assert _dispatched_prs(calls) == ["3"], result.stdout + result.stderr
	assert "PRIORITY_LANE pr=3 outcome=first reason=verified_label surface=final_ci" in result.stdout


def test_sweep_order_is_unchanged_with_the_lane_off(fake_gh, tmp_path: Path) -> None:
	result, calls = _sweep_at(fake_gh, tmp_path, _lane_snapshot(), LANE_FIXTURES, 0,
		{"FINAL_CI_SWEEP_MAX_PER_TICK": "1", "PRIORITY_LANE_ENABLED": "false"})
	assert _dispatched_prs(calls) == ["1"], result.stdout + result.stderr
	assert "PRIORITY_LANE" not in result.stdout


def test_sweep_hold_file_defers_other_heads_until_the_cap(fake_gh, tmp_path: Path) -> None:
	hold = tmp_path / "hold.txt"
	hold.write_text("hold=true\npriority=3\n", encoding="utf-8")
	result, calls = _sweep(fake_gh, tmp_path, _lane_snapshot(), LANE_FIXTURES, {"FINAL_CI_SWEEP_PRIORITY_LANE_FILE": str(hold)})
	assert _dispatched_prs(calls) == ["3"], result.stdout + result.stderr
	assert "PRIORITY_LANE pr=1 outcome=deferred reason=priority_run_queued surface=final_ci" in result.stdout
	assert "deferred_priority_lane=2" in result.stdout
	# Past PRIORITY_LANE_MAX_DEFER_MINUTES the other heads go ahead as before.
	result, calls = _sweep(fake_gh, tmp_path, _lane_snapshot("2020-01-01T00:00:00Z"), LANE_FIXTURES,
		{"FINAL_CI_SWEEP_PRIORITY_LANE_FILE": str(hold)})
	assert sorted(_dispatched_prs(calls)) == ["1", "2", "3"], result.stdout + result.stderr
	assert "PRIORITY_LANE pr=1 outcome=released reason=max_defer surface=final_ci" in result.stdout
	# With the hold start in the file, the cap counts from it, not updated_at.
	hold.write_text(f"hold=true\npriority=3\nsince={int(time.time()) - 60}\n", encoding="utf-8")
	result, calls = _sweep(fake_gh, tmp_path, _lane_snapshot("2020-01-01T00:00:00Z"), LANE_FIXTURES,
		{"FINAL_CI_SWEEP_PRIORITY_LANE_FILE": str(hold)})
	assert _dispatched_prs(calls) == ["3"], result.stdout + result.stderr
	hold.write_text(f"hold=true\npriority=3\nsince={int(time.time()) - 3 * 3600}\n", encoding="utf-8")
	result, calls = _sweep(fake_gh, tmp_path, _lane_snapshot(), LANE_FIXTURES, {"FINAL_CI_SWEEP_PRIORITY_LANE_FILE": str(hold)})
	assert sorted(_dispatched_prs(calls)) == ["1", "2", "3"], result.stdout + result.stderr


def test_sweep_deferred_heads_spend_no_per_tick_slot(fake_gh, tmp_path: Path) -> None:
	# PRs 1 and 2 are held; PR 4 is past the cap (stale updated_at, no since=)
	# and must still be reached under a cap of 2 after priority PR 3.
	hold = tmp_path / "hold.txt"
	hold.write_text("hold=true\npriority=3\n", encoding="utf-8")
	snapshot = _lane_snapshot() + [{"number": 4, "head_ref": "ai/issue-4", "head_sha": f"{4:040x}",
		"head_gate_state": "success", "priority_lane": False, "updated_at": "2020-01-01T00:00:00Z"}]
	result, calls = _sweep_at(fake_gh, tmp_path, snapshot, LANE_FIXTURES, 0,
		{"FINAL_CI_SWEEP_PRIORITY_LANE_FILE": str(hold), "FINAL_CI_SWEEP_MAX_PER_TICK": "2"})
	assert sorted(_dispatched_prs(calls)) == ["3", "4"], result.stdout + result.stderr
	assert "PRIORITY_LANE pr=4 outcome=released reason=max_defer surface=final_ci" in result.stdout


def test_sweep_missing_or_malformed_hold_file_holds_nothing(fake_gh, tmp_path: Path) -> None:
	bad = tmp_path / "bad.txt"
	bad.write_text("hold=true\npriority=3\nhold=$(id)\n", encoding="utf-8")
	for path in (str(tmp_path / "missing.txt"), str(bad)):
		result, calls = _sweep(fake_gh, tmp_path, _lane_snapshot(), LANE_FIXTURES, {"FINAL_CI_SWEEP_PRIORITY_LANE_FILE": path})
		assert sorted(_dispatched_prs(calls)) == ["1", "2", "3"], result.stdout + result.stderr
		assert "outcome=deferred" not in result.stdout


def test_sweep_workflow_passes_the_priority_lane_settings() -> None:
	text = (REPO_ROOT / ".github" / "workflows" / "review_autofix_sweep.yml").read_text(encoding="utf-8")
	step = text[text.index("- name: Ensure the final CI run on reviewed PR heads"):]
	step = step[:step.index("\n      - name:")]
	assert "FINAL_CI_SWEEP_PRIORITY_LANE_FILE: ${{ runner.temp }}/priority-lane-hold.txt" in step
	assert "PRIORITY_LANE_ENABLED: ${{ vars.PRIORITY_LANE_ENABLED || 'true' }}" in step


def test_sweep_released_line_only_when_a_slot_is_left(fake_gh, tmp_path: Path) -> None:
	# Cap 1: priority PR 3 takes the only slot. PR 4 is past the defer cap but
	# gets no check this tick, so no `released` line is logged for it.
	hold = tmp_path / "hold.txt"
	hold.write_text("hold=true\npriority=3\n", encoding="utf-8")
	snapshot = _lane_snapshot() + [{"number": 4, "head_ref": "ai/issue-4", "head_sha": f"{4:040x}",
		"head_gate_state": "success", "priority_lane": False, "updated_at": "2020-01-01T00:00:00Z"}]
	result, calls = _sweep_at(fake_gh, tmp_path, snapshot, LANE_FIXTURES, 0,
		{"FINAL_CI_SWEEP_PRIORITY_LANE_FILE": str(hold), "FINAL_CI_SWEEP_MAX_PER_TICK": "1"})
	assert _dispatched_prs(calls) == ["3"], result.stdout + result.stderr
	assert "PRIORITY_LANE pr=4 outcome=released" not in result.stdout


def test_sweep_checks_unread_priority_heads_before_other_heads(fake_gh, tmp_path: Path) -> None:
	# Cap 1, no hold: the priority PR whose gate still needs a read comes
	# before a non-priority head already known as success.
	snapshot = [
		{"number": 1, "head_ref": "ai/issue-1", "head_sha": f"{1:040x}", "head_gate_state": "success", "priority_lane": False},
		{"number": 2, "head_ref": "ai/issue-2", "head_sha": f"{2:040x}", "priority_lane": True},
	]
	fixtures = {**LANE_FIXTURES,
		f"repos/{REPO}/commits/{2:040x}/status": {"body": {"statuses": [{"context": "ai-review/head-gate", "state": "success"}]}}}
	result, calls = _sweep(fake_gh, tmp_path, snapshot, fixtures, {"FINAL_CI_SWEEP_MAX_PER_TICK": "1"})
	assert _dispatched_prs(calls) == ["2"], result.stdout + result.stderr
	assert "PRIORITY_LANE pr=2 outcome=first reason=verified_label surface=final_ci" in result.stdout


def test_sweep_defers_unread_heads_before_the_status_read(fake_gh, tmp_path: Path) -> None:
	# PR 1's gate is unknown: under the hold it is deferred without a status
	# read and without spending a slot.
	hold = tmp_path / "hold.txt"
	hold.write_text("hold=true\npriority=3\n", encoding="utf-8")
	now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
	snapshot = [
		{"number": 1, "head_ref": "ai/issue-1", "head_sha": f"{1:040x}", "priority_lane": False, "updated_at": now},
		{"number": 3, "head_ref": "ai/issue-3", "head_sha": f"{3:040x}", "head_gate_state": "success", "priority_lane": True, "updated_at": now},
	]
	fixtures = {**LANE_FIXTURES,
		f"repos/{REPO}/commits/{1:040x}/status": {"body": {"statuses": [{"context": "ai-review/head-gate", "state": "success"}]}}}
	result, calls = _sweep(fake_gh, tmp_path, snapshot, fixtures,
		{"FINAL_CI_SWEEP_PRIORITY_LANE_FILE": str(hold), "FINAL_CI_SWEEP_MAX_PER_TICK": "2"})
	assert _dispatched_prs(calls) == ["3"], result.stdout + result.stderr
	assert "PRIORITY_LANE pr=1 outcome=deferred reason=priority_run_queued surface=final_ci" in result.stdout
	assert not any(f"commits/{1:040x}/status" in " ".join(call) for call in calls)
	assert "checked=1 " in result.stdout


# ---------------------------------------------------------------------------
# Sweep: rotation by 30-minute slot (issue #12216)


def _rotation_snapshot(count: int, gate: str | None = "success", priority: tuple = ()) -> list:
	rows = []
	for n in range(1, count + 1):
		row = {"number": n, "head_ref": f"ai/issue-{n}", "head_sha": f"{n:040x}", "priority_lane": n in priority}
		if gate is not None:
			row["head_gate_state"] = gate
		rows.append(row)
	return rows


def _done_line(stdout: str) -> str:
	lines = [line for line in stdout.splitlines() if line.startswith("REVIEW_FINAL_CI_SWEEP outcome=done ")]
	assert len(lines) == 1, stdout
	return lines[0]


@pytest.mark.parametrize("lane", ["false", "true"])
def test_sweep_rotation_reaches_every_known_success_head_in_three_ticks(fake_gh, tmp_path: Path, lane: str) -> None:
	"""2026-12-26: the cap of 10 always went to the newest PRs; older approved
	heads were never reached. Three slots in a row now cover all 25."""
	snapshot = _rotation_snapshot(25)
	reached: set[str] = set()
	for slot, offset in ((0, 0), (1, 10), (2, 20)):
		result, calls = _sweep_at(fake_gh, tmp_path, snapshot, LANE_FIXTURES, slot * 1800 + 17,
			{"FINAL_CI_SWEEP_MAX_PER_TICK": "10", "PRIORITY_LANE_ENABLED": lane})
		prs = _dispatched_prs(calls)
		assert len(prs) == 10, result.stdout + result.stderr
		assert prs[0] == str(offset + 1), prs
		# Issue #12505: api_calls= follows rotate_offset= as the last field.
		assert f" deferred_priority_lane=0 rotate_offset={offset} api_calls=" in _done_line(result.stdout), result.stdout
		assert "candidates=25 checked=10 " in result.stdout
		reached.update(prs)
	assert reached == {str(n) for n in range(1, 26)}


@pytest.mark.parametrize("count", [3, 10])
def test_sweep_rotation_keeps_order_when_group_fits_the_cap(fake_gh, tmp_path: Path, count: int) -> None:
	snapshot = _rotation_snapshot(count)
	result, calls = _sweep_at(fake_gh, tmp_path, snapshot, LANE_FIXTURES, 7 * 1800,
		{"FINAL_CI_SWEEP_MAX_PER_TICK": str(count)})
	assert _dispatched_prs(calls) == [str(n) for n in range(1, count + 1)], result.stdout + result.stderr
	assert " deferred_priority_lane=0 rotate_offset=0 api_calls=" in _done_line(result.stdout), result.stdout


def test_sweep_rotation_keeps_priority_heads_first(fake_gh, tmp_path: Path) -> None:
	snapshot = _rotation_snapshot(13, priority=(13,))
	for slot in (0, 1, 2, 5, 11):
		result, calls = _sweep_at(fake_gh, tmp_path, snapshot, LANE_FIXTURES, slot * 1800,
			{"FINAL_CI_SWEEP_MAX_PER_TICK": "1"})
		assert _dispatched_prs(calls) == ["13"], result.stdout + result.stderr
		assert "PRIORITY_LANE pr=13 outcome=first reason=verified_label surface=final_ci" in result.stdout
		assert f" rotate_offset={slot % 12} api_calls=" in _done_line(result.stdout), result.stdout


def test_sweep_rotation_rotates_unread_heads_on_their_own_size(fake_gh, tmp_path: Path) -> None:
	snapshot = _rotation_snapshot(12, gate=None)
	fixtures = {**LANE_FIXTURES, "/status": {"body": {"statuses": [{"context": "ai-review/head-gate", "state": "success"}]}}}
	firsts = []
	for slot in (0, 1):
		result, calls = _sweep_at(fake_gh, tmp_path, snapshot, fixtures, slot * 1800,
			{"FINAL_CI_SWEEP_MAX_PER_TICK": "10"})
		prs = _dispatched_prs(calls)
		assert len(prs) == 10, result.stdout + result.stderr
		firsts.append(prs[0])
		# The known-success group is empty, so the reported offset stays 0.
		assert " rotate_offset=0 api_calls=" in _done_line(result.stdout), result.stdout
	assert firsts == ["1", "11"]


@pytest.mark.parametrize("epoch", ["abc", "", "-5", "12345678901234"])
def test_sweep_rotation_invalid_clock_gives_offset_zero(fake_gh, tmp_path: Path, epoch: str) -> None:
	snapshot = _rotation_snapshot(12)
	# Issue #12505: pin the gh call counter log to a missing file, so the
	# runner's own ${RUNNER_TEMP}/gh_call_counter.log cannot leak in.
	result, calls = _sweep_at(fake_gh, tmp_path, snapshot, LANE_FIXTURES, epoch,
		{"FINAL_CI_SWEEP_MAX_PER_TICK": "10", "GH_CALL_COUNTER_LOG": str(tmp_path / "no-counter.log")})
	assert _dispatched_prs(calls) == [str(n) for n in range(1, 11)], result.stdout + result.stderr
	line = _done_line(result.stdout)
	assert line == ("REVIEW_FINAL_CI_SWEEP outcome=done candidates=12 checked=10 gate_not_success=0 ensured=10 cap=10 "
		"deferred_priority_lane=0 rotate_offset=0 api_calls=unknown"), line


# --- per-pass gh call counts on the summary lines (issue #12505) -------------


def _base_sync_done_line(stdout: str) -> str:
	lines = [line for line in stdout.splitlines() if line.startswith("REVIEW_FINAL_CI_SWEEP_BASE_SYNC outcome=done ")]
	assert len(lines) == 1, stdout
	return lines[0]


def _gated_sweep_fixture() -> tuple[list, dict]:
	"""The data of test_sweep_dispatches_only_for_gated_heads_without_a_run."""
	c_sha, d_sha = "c" * 40, "d" * 40
	snapshot = [
		{"number": 1, "head_ref": "ai/issue-1", "head_sha": SHA},
		{"number": 2, "head_ref": "ai/issue-2", "head_sha": OTHER_SHA},
		{"number": 3, "head_ref": "orchestrator/project-3", "head_sha": c_sha},
		{"number": 4, "head_ref": "ai/issue-4", "head_sha": d_sha},
	]
	fixtures = {
		f"repos/{REPO}/actions/workflows/ci.yml/runs?per_page=100": {"body": {"workflow_runs": [
			{"head_sha": OTHER_SHA, "status": "completed", "conclusion": "success", "path": ".github/workflows/ci.yml"},
		]}},
		f"repos/{REPO}/commits/{SHA}/status": {"body": {"statuses": [{"context": "ai-review/head-gate", "state": "success"}]}},
		f"repos/{REPO}/commits/{d_sha}/status": {"body": {"statuses": [{"context": "ai-review/head-gate", "state": "pending"}]}},
		f"repos/{REPO}/actions/workflows/ci.yml/runs?head_sha={SHA}": {"body": {"workflow_runs": []}},
	}
	return snapshot, fixtures


def _v1_cmd_lines(log: Path) -> int:
	return sum(1 for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("v1 cmd="))


def test_sweep_summary_lines_carry_api_calls(fake_gh, tmp_path: Path) -> None:
	counter_dir = tmp_path / "counter"
	counter_dir.mkdir()
	shim = counter_dir / "gh"
	shim.write_text((SCRIPTS / "gh_call_counter" / "gh").read_text(encoding="utf-8"), encoding="utf-8")
	shim.chmod(0o755)
	counter_log = tmp_path / "gh_call_counter.log"
	# An earlier step's lines: neither counts towards this sweep's passes.
	counter_log.write_text("v1 cmd=api paginate=0 token=pat step=earlier\nv1pages pages=3 step=earlier\n", encoding="utf-8")
	snapshot, fixtures = _gated_sweep_fixture()
	env = {
		"PATH": f"{counter_dir}:{tmp_path / 'bin'}:{os.environ.get('PATH', '')}",
		"GH_CALL_COUNTER_LOG": str(counter_log),
	}
	result, calls = _sweep(fake_gh, tmp_path, snapshot, fixtures, env)
	main_line = _done_line(result.stdout)
	base_line = _base_sync_done_line(result.stdout)
	assert main_line.startswith("REVIEW_FINAL_CI_SWEEP outcome=done candidates=2 checked=2 gate_not_success=1 ensured=1 cap=10 "
		"deferred_priority_lane=0 rotate_offset=0 api_calls="), main_line
	main_match = re.search(r" api_calls=([0-9]+)$", main_line)
	base_match = re.search(r" api_calls=([0-9]+)$", base_line)
	assert main_match and base_match, result.stdout + result.stderr
	assert re.match(r"^REVIEW_FINAL_CI_SWEEP_BASE_SYNC outcome=done candidates=[0-9]+ checked=[0-9]+ cap=10 "
		r"deferred_priority_lane=0 api_calls=[0-9]+$", base_line), base_line
	main_calls, base_calls = int(main_match.group(1)), int(base_match.group(1))
	assert main_calls >= 1  # at least the runs listing
	assert main_calls + base_calls == _v1_cmd_lines(counter_log) - 1, counter_log.read_text(encoding="utf-8")
	assert _dispatches(calls) and len(calls) >= main_calls + base_calls


def test_sweep_summary_api_calls_unknown_without_counter(fake_gh, tmp_path: Path) -> None:
	snapshot, fixtures = _gated_sweep_fixture()
	result, _calls = _sweep(fake_gh, tmp_path, snapshot, fixtures, {"GH_CALL_COUNTER_LOG": str(tmp_path / "absent.log")})
	assert _done_line(result.stdout).endswith(" rotate_offset=0 api_calls=unknown"), result.stdout + result.stderr
	assert _base_sync_done_line(result.stdout).endswith(" deferred_priority_lane=0 api_calls=unknown"), result.stdout
	present = tmp_path / "present.log"
	present.write_text("v1 cmd=api paginate=0 token=pat step=x\n", encoding="utf-8")
	result, _calls = _sweep(fake_gh, tmp_path, snapshot, fixtures,
		{"GH_CALL_COUNTER_LOG": str(present), "GH_CALL_COUNTER_ENABLED": "false"})
	assert _done_line(result.stdout).endswith(" api_calls=unknown"), result.stdout + result.stderr
	assert _base_sync_done_line(result.stdout).endswith(" api_calls=unknown"), result.stdout


def test_fci_gh_call_count_helper(tmp_path: Path) -> None:
	log = tmp_path / "counter.log"
	log.write_text("v1 cmd=api paginate=1 token=pat step=a\nv1pages pages=2 step=a\n v1 cmd=api paginate=0 token=pat step=b\n"
		"xv1 cmd=pr paginate=0 token=pat step=c\n", encoding="utf-8")
	empty = tmp_path / "empty.log"
	empty.write_text("", encoding="utf-8")
	adir = tmp_path / "a-dir"
	adir.mkdir()
	script = textwrap.dedent(f"""
		source "{SCRIPTS}/review_final_ci_sweep.sh"
		for p in {shlex.quote(str(log))} {shlex.quote(str(empty))} {shlex.quote(str(adir))} {shlex.quote(str(tmp_path / "missing.log"))}; do
			GH_CALL_COUNTER_LOG="$p" _fci_gh_call_count; echo "rc=$?"
		done
		GH_CALL_COUNTER_LOG={shlex.quote(str(log))} GH_CALL_COUNTER_ENABLED=false _fci_gh_call_count; echo "rc=$?"
		for pair in "5 3" "unknown 3" "3 x" "3 7" "0 0" "08 09"; do
			_fci_gh_call_delta $pair; echo "rc=$?"
		done
	""")
	env = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "GH_"))}
	env.pop("BASH_ENV", None)
	result = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
	assert result.returncode == 0, result.stderr
	assert result.stdout.split() == [
		"1", "rc=0", "0", "rc=0", "unknown", "rc=0", "unknown", "rc=0",
		"unknown", "rc=0",
		"unknown", "rc=0", "unknown", "rc=0", "unknown", "rc=0", "4", "rc=0", "0", "rc=0", "1", "rc=0",
	], result.stdout + result.stderr


# ---------------------------------------------------------------------------
# CI wiring behind the base (issue #9993): _pr_final_ci_wiring_behind_update,
# its hook in _pr_ensure_final_ci and _pr_sync_merge_blocked_guard (G3).

WIRING_BASE_TIP = "f" * 40
WIRING_UPDATE_SHA = "9" * 40
WIRING_MARKER = f"<!-- ai:final-ci-wiring-behind:v1 pr=7 head={SHA} reason=update_branch_refused -->"
COMPARE_KEY = f"repos/{REPO}/compare/{SHA}...main"
WIRING_ENV = {
	"PR_FINAL_CI_BASE_REF": "main",
	"MERGE_LEASE_ENABLED": "false",
	"MERGE_BASE_SYNC_HEAD_POLL_SECONDS": "1",
	"MERGE_BASE_SYNC_HEAD_POLL_ATTEMPTS": "1",
	"MERGE_BASE_SYNC_MERGE_REF_POLL_ATTEMPTS": "0",
}


def _wiring_fixtures(base_files: list | None = None, *, comments: list | None = None, update_rc: int = 0, runs: dict | None = None) -> dict:
	files = [{"filename": ".github/workflows/ci.yml"}, {"filename": "scripts/x.sh"}] if base_files is None else base_files
	fixtures = {
		RUNS_KEY: {"body": runs if runs is not None else {"workflow_runs": []}},
		COMPARE_KEY: {"body": {"ahead_by": 2, "files": files, "commits": [{"sha": "1" * 40}, {"sha": WIRING_BASE_TIP}]}},
		"user": {"body": {"login": "bot"}},
		f"repos/{REPO}/issues/7/comments": {"body": comments or []},
		f"repos/{REPO}/pulls/7/update-branch": {"rc": update_rc} if update_rc else {"body": {}},
		f"repos/{REPO}/pulls/7/files": {"body": [{"filename": "scripts/y.sh"}]},
		# A refused update leaves the head where it was, and GitHub reports
		# the conflict as `mergeable: false`.
		f"repos/{REPO}/pulls/7": {"body": {"head": {"sha": SHA if update_rc else WIRING_UPDATE_SHA, "ref": "ai/issue-1", "repo": {"full_name": REPO}},
			"base": {"ref": "main"}, "mergeable": False if update_rc else True}},
		f"repos/{REPO}/commits/{WIRING_UPDATE_SHA}": {"body": {"parents": [{"sha": SHA}, {"sha": WIRING_BASE_TIP}],
			"committer": {"login": "web-flow"}, "commit": {"verification": {"verified": True}}}},
		f"repos/{REPO}/actions/workflows/ci.yml/runs?head_sha={WIRING_UPDATE_SHA}": {"body": {"workflow_runs": []}},
	}
	return fixtures


def _puts_of(calls: list[list[str]]) -> list[list[str]]:
	return [c for c in calls if c[:3] == ["api", "-X", "PUT"]]


def _posts_of(calls: list[list[str]]) -> list[list[str]]:
	return [c for c in calls if c[:3] == ["api", "-X", "POST"]]


def _old_head_dispatches(calls: list[list[str]]) -> list[list[str]]:
	return [d for d in _dispatches(calls) if f"head_sha={SHA}" in d]


def test_wiring_behind_head_is_updated_not_dispatched(fake_gh) -> None:
	result, calls = _ensure(fake_gh, _wiring_fixtures(), env=WIRING_ENV)
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_WIRING pr=7 head={SHA} entry=dispatch outcome=updated reason=ci_wiring_behind" in out, out
	assert f"REVIEW_FINAL_CI pr=7 head={SHA} outcome=deferred reason=ci_wiring_behind" in out
	assert "rc=0 outcome=deferred" in out
	puts = _puts_of(calls)
	assert len(puts) == 1 and puts[0][3] == f"repos/{REPO}/pulls/7/update-branch" and f"expected_head_sha={SHA}" in puts[0]
	assert _old_head_dispatches(calls) == []
	assert [d for d in _dispatches(calls) if f"head_sha={WIRING_UPDATE_SHA}" in d], calls
	posts = _posts_of(calls)
	assert len(posts) == 1
	body = posts[0][-1]
	assert body.startswith("body=**Branch updated from `main` before merging** (update 1;")
	assert "lacks commits that `main` (2 commit(s) ahead) made to it" in body
	assert body.rstrip().endswith(f"<!-- ai:merge-base-sync:v1 pr=7 from={SHA} sync=1 base={WIRING_BASE_TIP} merge={WIRING_UPDATE_SHA} -->")
	assert "final-ci-wiring-behind" not in body


def test_wiring_behind_long_base_path_list_reads_behind(fake_gh) -> None:
	"""Issue #11846: the wiring check must see a match on line 1 of a long list.

	The old `printf '%s\\n' "${wiring_paths}" | grep -Fxq` form failed here on
	every run: grep matched in its first read and exited, printf got SIGPIPE
	writing the rest (well over one 64 KiB pipe buffer), and pipefail turned
	the match into `reason=not_behind`. 290 files stays under the 300-file
	`__truncated__` cut-off; jq `unique` sorts `.github/...` first.
	"""
	base_files = [{"filename": ".github/workflows/ci.yml"}] + [{"filename": f"z/{i:03d}/" + "a" * 1000} for i in range(290)]
	result, calls = _ensure(fake_gh, _wiring_fixtures(base_files), env=WIRING_ENV)
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_WIRING pr=7 head={SHA} entry=dispatch outcome=updated reason=ci_wiring_behind" in out, out[-4000:]
	assert "reason=not_behind" not in out
	assert _old_head_dispatches(calls) == []


def test_wiring_current_head_dispatches_with_no_extra_call(fake_gh) -> None:
	fixtures = _wiring_fixtures()
	off, off_calls = _ensure(fake_gh, fixtures, env={**WIRING_ENV, "FINAL_CI_WIRING_BEHIND_UPDATE_ENABLED": "false"})
	assert "outcome=dispatched reason=no_run" in off.stdout, off.stdout + off.stderr
	fresh_env = {**WIRING_ENV, "PR_FINAL_CI_BASE_REF": "", "PR_BASE_FRESHNESS_OUTCOME": "fresh",
		"PR_BASE_FRESHNESS_HEAD_SHA": SHA, "PR_BASE_FRESHNESS_BASE_REF": "main"}
	result, calls = _ensure(fake_gh, fixtures, env=fresh_env)
	assert f"REVIEW_FINAL_CI_WIRING pr=7 head={SHA} entry=dispatch outcome=current reason=not_behind" in result.stdout, result.stdout + result.stderr
	assert "outcome=dispatched reason=no_run" in result.stdout
	assert calls == off_calls
	assert not any("compare/" in " ".join(c) or c[:2] == ["api", "user"] for c in calls)


def test_freshness_side_channel_spares_the_compare(fake_gh) -> None:
	"""_pr_base_freshness keeps the base-side paths; the hook reads no second compare (G4)."""
	fixtures = _wiring_fixtures(base_files=[{"filename": "docs/a.md"}, {"filename": "x.sh", "previous_filename": "y.sh"}])
	script = LIB_PRELUDE + (f'_pr_base_freshness 7 "{SHA}" main >/dev/null; printf "paths=%s\\n" "$(printf %s "$PR_BASE_FRESHNESS_BASE_PATHS" | paste -sd, -)"; '
		f'_pr_ensure_final_ci "{REPO}" 7 "{SHA}" ai/issue-1; echo "outcome=${{PR_FINAL_CI_OUTCOME}}"')
	result, calls = fake_gh(script, fixtures, {"REVIEW_FINAL_CI_WORKFLOW": "ci.yml", **WIRING_ENV, "PR_FINAL_CI_BASE_REF": ""})
	assert "paths=docs/a.md,x.sh,y.sh" in result.stdout, result.stdout + result.stderr
	assert "outcome=current reason=not_behind" in result.stdout
	assert "outcome=dispatched" in result.stdout
	assert len([c for c in calls if "compare/" in " ".join(c)]) == 1


def test_pr_changing_ci_yml_itself_dispatches_as_today(fake_gh) -> None:
	fixtures = _wiring_fixtures(base_files=[{"filename": "scripts/x.sh"}])
	fixtures[f"repos/{REPO}/pulls/7/files"] = {"body": [{"filename": ".github/workflows/ci.yml"}]}
	result, calls = _ensure(fake_gh, fixtures, env=WIRING_ENV)
	assert "outcome=current reason=not_behind" in result.stdout, result.stdout + result.stderr
	assert "outcome=dispatched reason=no_run" in result.stdout
	assert len(_old_head_dispatches(calls)) == 1
	assert _puts_of(calls) == []
	# Same through the freshness side channel (clean, base paths known): no compare.
	env = {**WIRING_ENV, "PR_BASE_FRESHNESS_OUTCOME": "clean", "PR_BASE_FRESHNESS_HEAD_SHA": SHA,
		"PR_BASE_FRESHNESS_BASE_REF": "main", "PR_BASE_FRESHNESS_BASE_PATHS": "scripts/x.sh\ndocs/a.md"}
	result, calls = _ensure(fake_gh, fixtures, env=env)
	assert "outcome=current reason=not_behind" in result.stdout
	assert len(_old_head_dispatches(calls)) == 1
	assert not any("compare/" in " ".join(c) for c in calls)


def test_wiring_behind_update_refused_records_reason_and_does_not_dispatch(fake_gh) -> None:
	result, calls = _ensure(fake_gh, _wiring_fixtures(update_rc=1), env=WIRING_ENV)
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_WIRING pr=7 head={SHA} entry=dispatch outcome=held reason=update_branch_refused" in out, out
	assert "outcome=deferred reason=ci_wiring_behind" in out
	assert _dispatches(calls) == []
	posts = _posts_of(calls)
	assert len(posts) == 1 and posts[0][-1].rstrip().endswith(WIRING_MARKER)
	assert "Final CI held" in posts[0][-1]
	assert "because of a merge conflict" in posts[0][-1]
	# The recorded refusal (by the token's own login) holds the head: no new attempt.
	recorded = [{"user": {"login": "bot"}, "body": "x\n\n" + WIRING_MARKER}]
	result, calls = _ensure(fake_gh, _wiring_fixtures(update_rc=1, comments=recorded), env=WIRING_ENV)
	assert "outcome=held reason=recorded" in result.stdout, result.stdout + result.stderr
	assert _puts_of(calls) == [] and _posts_of(calls) == [] and _dispatches(calls) == []
	# A forged marker from another login does not suppress the update.
	forged = [{"user": {"login": "mallory"}, "body": WIRING_MARKER}]
	result, calls = _ensure(fake_gh, _wiring_fixtures(update_rc=1, comments=forged), env=WIRING_ENV)
	assert "outcome=held reason=update_branch_refused" in result.stdout, result.stdout + result.stderr
	assert len(_puts_of(calls)) == 1


def test_wiring_behind_refusal_without_conflict_or_after_a_move_posts_no_marker(fake_gh) -> None:
	"""A head another caller already moved records nothing; a refusal without a
	confirmed conflict (mergeable true, null, or an unreadable PR read) posts only
	the one-time retry note, never the hold marker."""
	pr_key = f"repos/{REPO}/pulls/7"
	retry_marker = f"<!-- ai:final-ci-wiring-behind:v1 pr=7 head={SHA} reason=update_branch_failed -->"
	cases = (
		({"body": {"head": {"sha": WIRING_UPDATE_SHA, "ref": "ai/issue-1", "repo": {"full_name": REPO}}, "base": {"ref": "main"}, "mergeable": False}}, "head_moved"),
		({"body": {"head": {"sha": SHA, "ref": "ai/issue-1", "repo": {"full_name": REPO}}, "base": {"ref": "main"}, "mergeable": True}}, "update_branch_failed"),
		({"body": {"head": {"sha": SHA, "ref": "ai/issue-1", "repo": {"full_name": REPO}}, "base": {"ref": "main"}, "mergeable": None}}, "update_branch_failed"),
		({"rc": 1}, "update_branch_failed"),
	)
	for pr_fixture, reason in cases:
		fixtures = _wiring_fixtures(update_rc=1)
		fixtures[pr_key] = pr_fixture
		result, calls = _ensure(fake_gh, fixtures, env=WIRING_ENV)
		out = result.stdout + result.stderr
		assert f"REVIEW_FINAL_CI_WIRING pr=7 head={SHA} entry=dispatch outcome=held reason={reason}" in out, out
		assert "outcome=deferred reason=ci_wiring_behind" in out
		assert len(_puts_of(calls)) == 1 and _dispatches(calls) == []
		posts = _posts_of(calls)
		if reason == "head_moved":
			assert posts == []
		else:
			assert len(posts) == 1 and posts[0][-1].rstrip().endswith(retry_marker), posts
			assert WIRING_MARKER not in posts[0][-1]


def test_wiring_behind_second_refusal_after_retry_note_records_the_hold(fake_gh) -> None:
	"""The retry note allows one more attempt; a second refusal posts the hold marker."""
	retry_note = [{"user": {"login": "bot"}, "body": f"x\n\n<!-- ai:final-ci-wiring-behind:v1 pr=7 head={SHA} reason=update_branch_failed -->"}]
	fixtures = _wiring_fixtures(update_rc=1, comments=retry_note)
	fixtures[f"repos/{REPO}/pulls/7"] = {"body": {"head": {"sha": SHA, "ref": "ai/issue-1", "repo": {"full_name": REPO}},
		"base": {"ref": "main"}, "mergeable": True}}
	result, calls = _ensure(fake_gh, fixtures, env=WIRING_ENV)
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_WIRING pr=7 head={SHA} entry=dispatch outcome=held reason=update_branch_refused" in out, out
	assert len(_puts_of(calls)) == 1 and _dispatches(calls) == []
	posts = _posts_of(calls)
	assert len(posts) == 1 and posts[0][-1].rstrip().endswith(WIRING_MARKER)
	assert "without reporting a merge conflict" in posts[0][-1]


NO_UPDATE_NOTE = f"<!-- ai:final-ci-wiring-behind:v1 pr=7 head={SHA} reason=no_update_path -->"


def test_wiring_behind_check_only_holds_without_lease_update_or_dispatch(fake_gh) -> None:
	"""PR_FINAL_CI_WIRING_NO_UPDATE (review exits that never merge): hold, no update, no stale
	dispatch, and one note on the PR (G2) that is not a hold."""
	result, calls = _ensure(fake_gh, _wiring_fixtures(), env={**WIRING_ENV, "PR_FINAL_CI_WIRING_NO_UPDATE": "true"})
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_WIRING pr=7 head={SHA} entry=dispatch outcome=held reason=no_update_path" in out, out
	assert "outcome=deferred reason=ci_wiring_behind" in out
	assert _puts_of(calls) == [] and _dispatches(calls) == []
	posts = _posts_of(calls)
	assert len(posts) == 1 and posts[0][-1].rstrip().endswith(NO_UPDATE_NOTE), posts
	# The note is posted once per head.
	noted = [{"user": {"login": "bot"}, "body": "x\n\n" + NO_UPDATE_NOTE}]
	result, calls = _ensure(fake_gh, _wiring_fixtures(comments=noted), env={**WIRING_ENV, "PR_FINAL_CI_WIRING_NO_UPDATE": "true"})
	assert "outcome=held reason=no_update_path" in result.stdout, result.stdout + result.stderr
	assert _puts_of(calls) == [] and _posts_of(calls) == [] and _dispatches(calls) == []
	# The note is not a hold: a merge path still updates the branch.
	result, calls = _ensure(fake_gh, _wiring_fixtures(comments=noted), env=WIRING_ENV)
	assert "outcome=updated reason=ci_wiring_behind" in result.stdout, result.stdout + result.stderr
	assert len(_puts_of(calls)) == 1
	# A current head still dispatches as before.
	fixtures = _wiring_fixtures(base_files=[{"filename": "scripts/x.sh"}])
	result, calls = _ensure(fake_gh, fixtures, env={**WIRING_ENV, "PR_FINAL_CI_WIRING_NO_UPDATE": "true"})
	assert "outcome=dispatched reason=no_run" in result.stdout, result.stdout + result.stderr
	assert len(_old_head_dispatches(calls)) == 1


def test_e2e_labelled_pr_is_never_updated_by_the_sweep_path(fake_gh) -> None:
	"""The sweep calls _pr_ensure_final_ci without the check-only flag; the e2e-smoke-test
	label in the PR read it already makes (no base ref known) holds the head instead."""
	fixtures = _wiring_fixtures()
	fixtures[f"repos/{REPO}/pulls/7"] = {"body": {"head": {"sha": SHA, "ref": "ai/issue-1", "repo": {"full_name": REPO}},
		"base": {"ref": "main"}, "labels": [{"name": "e2e-smoke-test"}]}}
	result, calls = _ensure(fake_gh, fixtures, env={**WIRING_ENV, "PR_FINAL_CI_BASE_REF": ""})
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_WIRING pr=7 head={SHA} entry=dispatch outcome=held reason=no_update_path" in out, out
	assert _puts_of(calls) == [] and _dispatches(calls) == []


def test_non_merge_auto_merge_exits_skip_the_wiring_update() -> None:
	"""The auto-merge-off and e2e-smoke-test exits never merge: check only (no lease, no branch update)."""
	text = (REPO_ROOT / "scripts/review_enable_auto_merge.sh").read_text(encoding="utf-8")
	calls = re.findall(r"^\s*(.*)review_enable_auto_merge_ensure_final_ci\s*$", text, re.M)
	assert len(calls) == 2, calls
	assert all(c.strip() == "PR_FINAL_CI_WIRING_NO_UPDATE=true" for c in calls), calls


def test_poller_ruleset_blocked_final_merge_routes_missing_ci_final() -> None:
	"""G3 on the poller's final merge: the rc=1 early return calls the wiring update first."""
	text = (REPO_ROOT / "scripts/orchestrate_poll_process.sh").read_text(encoding="utf-8")
	start = text.index('if [ "${final_ruleset_rc}" = "1" ]; then')
	branch = text[start:text.index("return 1", start)]
	assert '"${FINAL_CI_WIRING_STATUS_CONTEXT:-ci/final} (missing)"' in branch
	assert '_pr_final_ci_wiring_behind_update "${final_pr}" "${pr_head_sha}" "${default_branch}"' in branch
	assert "blocked_status || true" in branch


def test_wiring_behind_unreadable_comments_attempt_without_posting(fake_gh) -> None:
	fixtures = _wiring_fixtures(update_rc=1)
	fixtures["user"] = {"rc": 1}
	result, calls = _ensure(fake_gh, fixtures, env=WIRING_ENV)
	assert "outcome=held reason=update_branch_refused" in result.stdout, result.stdout + result.stderr
	assert "comment=skipped reason=notes_unreadable" in result.stdout + result.stderr
	assert len(_puts_of(calls)) == 1 and _posts_of(calls) == [] and _dispatches(calls) == []


def test_wiring_behind_waits_for_a_merge_lease_held_by_another_pr(fake_gh) -> None:
	import time

	lease_sha, tree_sha, now = "3" * 40, "4" * 40, int(time.time())
	fixtures = _wiring_fixtures()
	fixtures[f"repos/{REPO}/git/matching-refs/merge-lease/main"] = {"body": [{"ref": "refs/merge-lease/main", "object": {"sha": lease_sha}}]}
	fixtures[f"repos/{REPO}/git/commits/{lease_sha}"] = {"body": {"tree": {"sha": tree_sha},
		"message": f"merge-lease v1\nstate=held\nbase=main\npr=5\nhead={'b' * 40}\nexpires={now + 3600}\nacquired={now}\nupdated={now}\npaths:\n"}}
	result, calls = _ensure(fake_gh, fixtures, env={**WIRING_ENV, "MERGE_LEASE_ENABLED": "true"})
	out = result.stdout + result.stderr
	assert "REVIEW_FINAL_CI_WIRING pr=7 head=" + SHA + " entry=dispatch outcome=held reason=merge_lease_" in out, out
	assert "outcome=deferred reason=ci_wiring_behind" in out
	assert _puts_of(calls) == [] and _dispatches(calls) == []



# Issue #11554: the stall path's entry. invoke_stall_judge calls the helper
# after a failed final CI on the head; no runs read, a stall-specific marker
# lead tagged ai:final-ci-base-sync:v1 (the cap shared with the review sweep),
# and no "Final CI held" note on a refusal.
def _wiring_stall(fake_gh, fixtures: dict, entry: str = "stall_final_ci_failed"):
	script = LIB_PRELUDE + (
		f'_pr_final_ci_wiring_behind_update 7 "{SHA}" main ci.yml {entry}; '
		'echo "wiring outcome=${PR_FINAL_CI_WIRING_OUTCOME} reason=${PR_FINAL_CI_WIRING_REASON}"'
	)
	return fake_gh(script, fixtures, {**WIRING_ENV, "REVIEW_FINAL_CI_WORKFLOW": "ci.yml"})


def test_wiring_behind_stall_entry_marks_final_ci_base_sync(fake_gh) -> None:
	result, calls = _wiring_stall(fake_gh, _wiring_fixtures())
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_WIRING pr=7 head={SHA} entry=stall_final_ci_failed outcome=updated reason=ci_wiring_behind" in out, out
	assert "wiring outcome=updated reason=ci_wiring_behind" in out
	assert not any(RUNS_KEY in " ".join(call) for call in calls), calls
	puts = _puts_of(calls)
	assert len(puts) == 1 and f"expected_head_sha={SHA}" in puts[0]
	posts = _posts_of(calls)
	assert len(posts) == 1
	body = posts[0][-1]
	assert body.startswith("body=**Branch updated from `main` before merging** (update 1;")
	assert "The final CI run on this head failed under the branch's older `.github/workflows/ci.yml`" in body
	assert "<!-- ai:final-ci-base-sync:v1 pr=7 -->" in body
	assert body.rstrip().endswith(f"<!-- ai:merge-base-sync:v1 pr=7 from={SHA} sync=1 base={WIRING_BASE_TIP} merge={WIRING_UPDATE_SHA} -->")
	assert [d for d in _dispatches(calls) if f"head_sha={WIRING_UPDATE_SHA}" in d], calls
	# The marker counts against the shared FINAL_CI_SWEEP_BASE_SYNC_MAX cap.
	posted = [{"user": {"login": "bot"}, "body": body[len("body="):]}]
	fixtures = {"user": {"body": {"login": "bot"}}, f"repos/{REPO}/issues/7/comments": {"body": posted}}
	script = LIB_PRELUDE + '_pr_base_sync_count 7; echo "count=${PR_BASE_SYNC_COUNT} final_ci=${PR_BASE_SYNC_FINAL_CI_COUNT}"'
	result, _ = fake_gh(script, fixtures, {})
	assert "count=1 final_ci=1" in result.stdout, result.stdout + result.stderr


def test_wiring_behind_stall_entry_refusal_is_recorded_once_per_head(fake_gh) -> None:
	"""A refused stall-path update posts the retry note first, then the hold, so the lease is taken at most twice per head."""
	result, calls = _wiring_stall(fake_gh, _wiring_fixtures(update_rc=1))
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_WIRING pr=7 head={SHA} entry=stall_final_ci_failed outcome=held reason=update_branch_refused" in out, out
	assert len(_puts_of(calls)) == 1
	assert _dispatches(calls) == []
	# One PR read before the note: the head did not move.
	assert sum(1 for c in calls if c[:2] == ["api", f"repos/{REPO}/pulls/7"]) == 1, calls
	posts = _posts_of(calls)
	assert len(posts) == 1, calls
	first = posts[0][-1]
	assert first.startswith("body=**Branch update refused after a failed final CI**"), first
	assert first.rstrip().endswith(f"<!-- ai:final-ci-wiring-behind:v1 pr=7 head={SHA} reason=update_branch_failed -->"), first
	# Second refusal on the same head: the hold marker.
	retry = [{"user": {"login": "bot"}, "body": first[len("body="):]}]
	result, calls = _wiring_stall(fake_gh, _wiring_fixtures(update_rc=1, comments=retry))
	assert "outcome=held reason=update_branch_refused" in result.stdout + result.stderr
	posts = _posts_of(calls)
	assert len(posts) == 1, calls
	held = posts[0][-1]
	assert held.rstrip().endswith(f"<!-- ai:final-ci-wiring-behind:v1 pr=7 head={SHA} reason=update_branch_refused -->"), held
	# Third call: recorded, no lease, no update attempt, no note.
	recorded = retry + [{"user": {"login": "bot"}, "body": held[len("body="):]}]
	result, calls = _wiring_stall(fake_gh, _wiring_fixtures(update_rc=1, comments=recorded))
	assert "entry=stall_final_ci_failed outcome=held reason=recorded" in result.stdout + result.stderr, result.stdout + result.stderr
	assert _puts_of(calls) == [] and _posts_of(calls) == []


def test_wiring_behind_stall_entry_refusal_after_the_head_moved_posts_no_note(fake_gh) -> None:
	"""Another caller updated the branch first: the head-bound update is refused, but nothing is recorded."""
	fixtures = _wiring_fixtures(update_rc=1)
	fixtures[f"repos/{REPO}/pulls/7"]["body"]["head"]["sha"] = WIRING_UPDATE_SHA
	result, calls = _wiring_stall(fake_gh, fixtures)
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_WIRING pr=7 head={SHA} entry=stall_final_ci_failed outcome=held reason=head_moved" in out, out
	assert _posts_of(calls) == [] and _dispatches(calls) == []


def test_wiring_behind_stall_entry_not_behind_is_current(fake_gh) -> None:
	result, calls = _wiring_stall(fake_gh, _wiring_fixtures(base_files=[{"filename": "scripts/x.sh"}]))
	assert "entry=stall_final_ci_failed outcome=current reason=not_behind" in result.stdout, result.stdout + result.stderr
	assert _puts_of(calls) == [] and _posts_of(calls) == []


def test_wiring_behind_unknown_entry_is_still_invalid(fake_gh) -> None:
	result, calls = _wiring_stall(fake_gh, _wiring_fixtures(), entry="stall_bogus")
	assert f"REVIEW_FINAL_CI_WIRING pr=7 head={SHA} entry=invalid outcome=unknown reason=invalid_input" in result.stdout, result.stdout + result.stderr
	assert calls == []


# Issue #12279: the stall path's inherited-check entry. invoke_stall_judge's
# _stall_inherited_check_sync calls the helper after every failed check of the
# head was seen green on the base tip: "behind" is any base commit the head
# lacks (no workflow-file test), the marker lead carries
# ai:inherited-check-sync:v1 with the base tip, and never the
# final-ci-base-sync tag.
INHERITED_TAG = f"<!-- ai:inherited-check-sync:v1 pr=7 base={WIRING_BASE_TIP} -->"


def _wiring_inherited(fake_gh, fixtures: dict, *, workflow: str = "ci.yml", env: dict | None = None):
	script = LIB_PRELUDE + (
		f'_pr_final_ci_wiring_behind_update 7 "{SHA}" main "{workflow}" stall_inherited_check; '
		'echo "wiring outcome=${PR_FINAL_CI_WIRING_OUTCOME} reason=${PR_FINAL_CI_WIRING_REASON}"'
	)
	return fake_gh(script, fixtures, {**WIRING_ENV, "REVIEW_FINAL_CI_WORKFLOW": workflow, **(env or {})})


def test_wiring_behind_stall_inherited_check_entry_updates_without_workflow_change(fake_gh) -> None:
	result, calls = _wiring_inherited(fake_gh, _wiring_fixtures(base_files=[{"filename": "package-lock.json"}]))
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_WIRING pr=7 head={SHA} entry=stall_inherited_check outcome=updated reason=ci_wiring_behind" in out, out
	assert "wiring outcome=updated reason=ci_wiring_behind" in out
	assert not any(RUNS_KEY in " ".join(call) for call in calls), calls
	puts = _puts_of(calls)
	assert len(puts) == 1 and f"expected_head_sha={SHA}" in puts[0]
	posts = _posts_of(calls)
	assert len(posts) == 1
	body = posts[0][-1]
	assert body.startswith("body=**Branch updated from `main` before merging** (update 1;")
	assert f"The checks that failed on this head pass on `main`'s current tip `{WIRING_BASE_TIP}`" in body
	assert INHERITED_TAG in body
	assert "final-ci-base-sync" not in body
	assert body.rstrip().endswith(f"<!-- ai:merge-base-sync:v1 pr=7 from={SHA} sync=1 base={WIRING_BASE_TIP} merge={WIRING_UPDATE_SHA} -->")
	assert [d for d in _dispatches(calls) if f"head_sha={WIRING_UPDATE_SHA}" in d], calls
	# The marker counts in the inherited-check cap, not in the sweep's cap,
	# and only the token's own login counts.
	posted = [{"user": {"login": "bot"}, "body": body[len("body="):]}, {"user": {"login": "mallory"}, "body": body[len("body="):]}]
	fixtures = {"user": {"body": {"login": "bot"}}, f"repos/{REPO}/issues/7/comments": {"body": posted}}
	script = LIB_PRELUDE + ('_pr_base_sync_count 7; echo "count=${PR_BASE_SYNC_COUNT} final_ci=${PR_BASE_SYNC_FINAL_CI_COUNT} '
		'inherited=${PR_BASE_SYNC_INHERITED_CHECK_COUNT} tips=${PR_BASE_SYNC_INHERITED_CHECK_TIPS}"')
	result, _ = fake_gh(script, fixtures, {})
	assert f"count=1 final_ci=0 inherited=1 tips={WIRING_BASE_TIP}" in result.stdout, result.stdout + result.stderr
	# No tagged marker: zero and no tips; a failed read leaves both empty.
	fixtures = {"user": {"body": {"login": "bot"}}, f"repos/{REPO}/issues/7/comments": {"body": []}}
	result, _ = fake_gh(script, fixtures, {})
	assert "count=0 final_ci=0 inherited=0 tips=\n" in result.stdout, result.stdout + result.stderr
	fixtures = {"user": {"body": {"login": "bot"}}, f"repos/{REPO}/issues/7/comments": {"rc": 1}}
	result, _ = fake_gh(script, fixtures, {})
	assert "inherited= tips=\n" in result.stdout, result.stdout + result.stderr


def test_wiring_behind_stall_inherited_check_side_channel_spares_the_compare(fake_gh) -> None:
	side = {"PR_BASE_FRESHNESS_HEAD_SHA": SHA, "PR_BASE_FRESHNESS_BASE_REF": "main",
		"PR_BASE_FRESHNESS_BASE_SHA": WIRING_BASE_TIP, "PR_BASE_FRESHNESS_BEHIND_BY": "2"}
	result, calls = _wiring_inherited(fake_gh, _wiring_fixtures(), env=side)
	out = result.stdout + result.stderr
	assert "entry=stall_inherited_check outcome=updated reason=ci_wiring_behind" in out, out
	assert not any("compare/" in " ".join(c) for c in calls), calls
	assert INHERITED_TAG in _posts_of(calls)[0][-1]
	# Not behind (side channel or compare): current, nothing written.
	result, calls = _wiring_inherited(fake_gh, _wiring_fixtures(), env={**side, "PR_BASE_FRESHNESS_BEHIND_BY": "0"})
	assert "entry=stall_inherited_check outcome=current reason=not_behind" in result.stdout, result.stdout + result.stderr
	assert _puts_of(calls) == [] and _posts_of(calls) == []
	fixtures = {**_wiring_fixtures(), COMPARE_KEY: {"body": {"ahead_by": 0, "files": [], "commits": []}}}
	result, calls = _wiring_inherited(fake_gh, fixtures)
	assert "entry=stall_inherited_check outcome=current reason=not_behind" in result.stdout, result.stdout + result.stderr
	assert _puts_of(calls) == []


def test_wiring_behind_stall_inherited_check_empty_workflow_updates_without_final_ci(fake_gh) -> None:
	result, calls = _wiring_inherited(fake_gh, _wiring_fixtures(), workflow="")
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_WIRING pr=7 head={SHA} entry=stall_inherited_check outcome=updated reason=ci_wiring_behind" in out, out
	assert len(_puts_of(calls)) == 1
	assert _dispatches(calls) == [], calls
	# Other entries still reject an empty workflow.
	script = LIB_PRELUDE + f'_pr_final_ci_wiring_behind_update 7 "{SHA}" main "" stall_final_ci_failed'
	result, calls = fake_gh(script, _wiring_fixtures(), {**WIRING_ENV})
	assert "entry=stall_final_ci_failed outcome=unknown reason=invalid_input" in result.stdout, result.stdout + result.stderr
	assert calls == []


def test_wiring_behind_stall_inherited_check_refusal_posts_own_wording(fake_gh) -> None:
	result, calls = _wiring_inherited(fake_gh, _wiring_fixtures(update_rc=1))
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_WIRING pr=7 head={SHA} entry=stall_inherited_check outcome=held reason=update_branch_refused" in out, out
	posts = _posts_of(calls)
	assert len(posts) == 1, calls
	first = posts[0][-1]
	assert first.startswith("body=**Branch update refused after inherited check failures**"), first
	assert "Final CI held" not in first
	assert first.rstrip().endswith(f"<!-- ai:final-ci-wiring-behind:v1 pr=7 head={SHA} reason=update_branch_failed -->"), first
	# Another caller moved the head: nothing is recorded.
	fixtures = _wiring_fixtures(update_rc=1)
	fixtures[f"repos/{REPO}/pulls/7"]["body"]["head"]["sha"] = WIRING_UPDATE_SHA
	result, calls = _wiring_inherited(fake_gh, fixtures)
	assert "entry=stall_inherited_check outcome=held reason=head_moved" in result.stdout + result.stderr
	assert _posts_of(calls) == [] and _dispatches(calls) == []


def _guard(fake_gh, fixtures: dict, blockers: str, env: dict | None = None):
	pr_json = json.dumps({"number": 7, "head": {"sha": SHA}, "base": {"ref": "main"}, "mergeable_state": "blocked"})
	script = LIB_PRELUDE + f"_pr_sync_merge_blocked_guard '{pr_json}' main '{blockers}'; echo \"guard_rc=$?\""
	return fake_gh(script, fixtures, {**WIRING_ENV, **(env or {})})


def test_blocked_by_missing_ci_final_routes_to_update(fake_gh) -> None:
	runs = _runs({"status": "completed", "conclusion": "success"})
	result, calls = _guard(fake_gh, _wiring_fixtures(runs=runs), "ci/final (missing)")
	out = result.stdout + result.stderr
	assert f"SYNC_MERGE_BLOCKED_GUARD outcome=deferred pr=7 head={SHA} state=blocked blockers=ci/final (missing)" in out
	assert f"REVIEW_FINAL_CI_WIRING pr=7 head={SHA} entry=blocked_status outcome=updated reason=ci_wiring_behind" in out, out
	assert "guard_rc=1" in out
	puts = _puts_of(calls)
	assert len(puts) == 1 and f"expected_head_sha={SHA}" in puts[0]
	# The poller never sets REVIEW_FINAL_CI_WORKFLOW; the update head still gets its final CI.
	assert [d for d in _dispatches(calls) if f"head_sha={WIRING_UPDATE_SHA}" in d], out
	# Any other blocker set: no wiring check at all.
	result, calls = _guard(fake_gh, _wiring_fixtures(runs=runs), "ci/final (missing), ai-review/head-gate (pending)")
	assert "REVIEW_FINAL_CI_WIRING" not in result.stdout and "guard_rc=1" in result.stdout
	assert _puts_of(calls) == []
	# A final CI run still in flight is not a wiring problem.
	result, calls = _guard(fake_gh, _wiring_fixtures(runs=_runs({"status": "in_progress", "conclusion": None})), "ci/final (missing)")
	assert "entry=blocked_status outcome=current reason=final_ci_in_flight" in result.stdout, result.stdout + result.stderr
	assert _puts_of(calls) == [] and not any("compare/" in " ".join(c) for c in calls)


def test_wiring_behind_switch_off_and_failed_compare_dispatch_as_today(fake_gh) -> None:
	result, calls = _ensure(fake_gh, _wiring_fixtures(), env={**WIRING_ENV, "FINAL_CI_WIRING_BEHIND_UPDATE_ENABLED": "false"})
	assert "REVIEW_FINAL_CI_WIRING pr=7 head=" + SHA + " entry=dispatch outcome=current reason=disabled" in result.stdout, result.stdout
	assert "outcome=dispatched reason=no_run" in result.stdout
	assert len(_old_head_dispatches(calls)) == 1 and _puts_of(calls) == []
	assert not any("compare/" in " ".join(c) for c in calls)
	fixtures = {**_wiring_fixtures(), COMPARE_KEY: {"rc": 1}}
	result, calls = _ensure(fake_gh, fixtures, env=WIRING_ENV)
	assert "entry=dispatch outcome=unknown reason=compare_failed" in result.stdout, result.stdout + result.stderr
	assert "outcome=dispatched reason=no_run" in result.stdout
	assert len(_old_head_dispatches(calls)) == 1 and _puts_of(calls) == []


def test_wiring_behind_truncated_compare_asks_for_the_file_commit(fake_gh) -> None:
	file_sha = "5" * 40
	many = [{"filename": f"f{n}.txt"} for n in range(300)]
	base = {**_wiring_fixtures(base_files=many),
		f"repos/{REPO}/commits?sha=main&path=.github/workflows/ci.yml": {"body": [{"sha": file_sha}]}}
	for status, expected in (("ahead", "outcome=current reason=not_behind"), ("diverged", "outcome=updated reason=ci_wiring_behind")):
		fixtures = {**base, f"repos/{REPO}/compare/{file_sha}...{SHA}": {"body": {"status": status}}}
		result, calls = _ensure(fake_gh, fixtures, env=WIRING_ENV)
		assert expected in result.stdout, result.stdout + result.stderr


def test_wait_stops_at_once_when_the_wiring_is_behind(fake_gh) -> None:
	fixtures = {**WAIT_FIXTURES, **_wiring_fixtures(update_rc=1)}
	fixtures[f"repos/{REPO}/actions/runs?head_sha={SHA}"] = {"body": {"workflow_runs": []}}
	script = LIB_PRELUDE + f'_pr_wait_for_required_checks 7 "{SHA}" main 5; echo "rc=$? outcome=${{PR_CHECKS_WAIT_OUTCOME}} final=${{PR_FINAL_CI_OUTCOME:-unset}}"'
	env = {**WIRING_ENV, "PR_FINAL_CI_BASE_REF": "", "AUTO_MERGE_CHECKS_POLL_SECONDS": "30", "AUTO_MERGE_REQUIRED_CI_CHECK": "lint",
		"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "", "PR_CHECKS_HEAD_REF": "ai/issue-1", "REVIEW_FINAL_CI_WORKFLOW": "ci.yml"}
	result, calls = fake_gh(script, fixtures, env)
	out = result.stdout + result.stderr
	assert "outcome=timeout waited_s=0 pending=0 reason=final_ci_wiring_behind ci_check=lint ci_state=absent" in out, out
	assert "rc=1 outcome=timeout final=deferred" in out
	assert _dispatches(calls) == []


def test_ci_workflow_calls_no_local_reusable_workflow() -> None:
	"""_pr_final_ci_wiring_behind_update checks only .github/workflows/<file>."""
	text = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
	assert "uses: ./.github/workflows/" not in text


def test_blocked_guard_honours_an_empty_final_ci_workflow(fake_gh) -> None:
	"""REVIEW_FINAL_CI_WORKFLOW set to empty is the documented "final CI off": the guard's
	G3 hook makes no wiring call, no update and no dispatch (unset still means ci.yml)."""
	runs = _runs({"status": "completed", "conclusion": "success"})
	result, calls = _guard(fake_gh, _wiring_fixtures(runs=runs), "ci/final (missing)", env={"REVIEW_FINAL_CI_WORKFLOW": ""})
	out = result.stdout + result.stderr
	assert "SYNC_MERGE_BLOCKED_GUARD outcome=deferred" in out and "guard_rc=1" in out, out
	assert "REVIEW_FINAL_CI_WIRING" not in out
	assert calls == []


def test_blocked_status_hooks_do_not_turn_an_empty_workflow_into_ci_yml() -> None:
	"""Both G3 hooks resolve the workflow through _pr_final_ci_wiring_workflow, never `:-ci.yml`."""
	lib = (REPO_ROOT / "scripts/pr_checks_lib.sh").read_text(encoding="utf-8")
	poller = (REPO_ROOT / "scripts/orchestrate_poll_process.sh").read_text(encoding="utf-8")
	assert "${REVIEW_FINAL_CI_WORKFLOW:-ci.yml}" not in lib
	assert "${REVIEW_FINAL_CI_WORKFLOW:-ci.yml}" not in poller
	assert 'local REVIEW_FINAL_CI_WORKFLOW="${REVIEW_FINAL_CI_WORKFLOW-${wiring_wf}}"' in lib
	assert poller.count("_pr_final_ci_wiring_workflow") >= 1 and lib.count('="$(_pr_final_ci_wiring_workflow)"') == 1


# ---------------------------------------------------------------------------
# Stale workflow file (issue #10093): a job cut off under the branch's older
# ci.yml goes to the sweep's base sync instead of a review round.

STALE_TIMEOUT_TEXT = "The job has exceeded the maximum execution time of 20m0s"
STALE_HEAD_CI = "jobs:\n  orchestrate-poll:\n    timeout-minutes: 20\n  lint:\n    timeout-minutes: 5\n"
STALE_BASE_CI = STALE_HEAD_CI.replace("timeout-minutes: 20", "timeout-minutes: 30")
STALE_ENV = {**INFRA_ENV, "FINAL_CI_SWEEP_BASE_SYNC_ENABLED": "true"}


def _blob(text: str, blob: str) -> dict:
	return {"body": {**_contents(text)["body"], "sha": blob}}


def _stale_step(name: str, conclusion: str) -> dict:
	return {"name": name, "status": "completed", "conclusion": conclusion}


def _stale_fixtures(*, base_ci: str = STALE_BASE_CI, base_blob: str = "2" * 40, poll_step: str = "cancelled",
		head: dict | None = None) -> dict:
	# Mirrors run 45520845433 (PR #9832): orchestrate-poll (0) cancelled at
	# its 20-minute limit with no failed step; lint failed at its require step.
	poll = {**_job("orchestrate-poll (0)", 1, "cancelled"), "steps": [
		_stale_step("Set up job", "success"), _stale_step("Run the main poll suite", "success"),
		_stale_step("Check-failure triage workflow security tests", poll_step)]}
	lint = {**_job("lint", 2), "steps": [
		_stale_step("Set up job", "success"), _stale_step("Require every CI job to succeed", "failure")]}
	jobs = [poll, lint, _job("static-checks", 4, "success"), _job("final-ci-failed", 3, None, "in_progress")]
	return {
		f"repos/{REPO}/pulls/7": {"body": {"state": "open", "head": head or {"sha": SHA, "ref": "ai/issue-7", "repo": {"full_name": INFRA_REPO}},
			"base": {"ref": "main"}}},
		_comments_key(): {"body": []},
		f"repos/{REPO}/{JOBS_KEY}": {"body": {"total_count": 4, "jobs": jobs}},
		f"repos/{REPO}/check-runs/1001/annotations": {"body": [
			{"message": "fingerprint drift (a passing test's ##[error] line)", "annotation_level": "failure"},
			{"message": STALE_TIMEOUT_TEXT, "annotation_level": "failure"},
			{"message": "The operation was canceled.", "annotation_level": "failure"}]},
		f"repos/{REPO}/check-runs/1002/annotations": {"body": [
			{"message": "CI jobs that did not succeed: orchestrate-poll", "annotation_level": "failure"},
			{"message": "Process completed with exit code 1.", "annotation_level": "failure"}]},
		f"repos/{REPO}/contents/.github/workflows/ci.yml?ref={SHA}": _blob(STALE_HEAD_CI, "1" * 40),
		f"repos/{REPO}/contents/.github/workflows/ci.yml?ref=main": _blob(base_ci, base_blob),
	}


def test_stale_workflow_timeout_posts_no_failed_marker_and_defers_to_the_sweep(fake_gh) -> None:
	result, calls = _infra_failed(fake_gh, _stale_fixtures(), STALE_ENV)
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=stale_workflow_sync_deferred reason=stale_workflow_timeout" in result.stdout, out
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1
	assert bodies[0].rstrip().endswith(f"<!-- ai:final-ci-stale-workflow:v1 pr=7 head={SHA} -->")
	assert "ai:final-ci-failed:v1" not in bodies[0]
	assert _dispatches(calls) == []
	reads = [" ".join(call) for call in calls]
	assert any(f"contents/.github/workflows/ci.yml?ref={SHA}" in call for call in reads)
	assert any("contents/.github/workflows/ci.yml?ref=main" in call for call in reads)
	assert "infra_rerun_deferred" not in result.stdout


@pytest.mark.parametrize("fixtures, env", [
	# The synced head fails again under the same workflow file: handed back.
	(_stale_fixtures(base_ci=STALE_HEAD_CI, base_blob="1" * 40), STALE_ENV),
	# A step really failed.
	(_stale_fixtures(poll_step="failure"), STALE_ENV),
	# Base limit not higher than the head's.
	(_stale_fixtures(base_ci=STALE_HEAD_CI + "# other change\n"), STALE_ENV),
	({**_stale_fixtures(), f"repos/{REPO}/contents/.github/workflows/ci.yml?ref=main": {"rc": 1}}, STALE_ENV),
	(_stale_fixtures(), {**STALE_ENV, "FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED": "false"}),
	(_stale_fixtures(), {**STALE_ENV, "FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED": "maybe"}),
	(_stale_fixtures(), {**STALE_ENV, "FINAL_CI_SWEEP_BASE_SYNC_MAX": "0"}),
	(_stale_fixtures(), {**STALE_ENV, "FINAL_CI_SWEEP_BASE_SYNC_ENABLED": "false"}),
	(_stale_fixtures(), {**STALE_ENV, "REPOSITORY": "other/repo"}),
	(_stale_fixtures(head={"sha": SHA, "ref": "orchestrator/project-5", "repo": {"full_name": INFRA_REPO}}), STALE_ENV),
	(_stale_fixtures(head={"sha": SHA, "ref": "ai/issue-7", "repo": {"full_name": "fork/r"}}), STALE_ENV),
])
def test_stale_workflow_deferral_falls_back_to_the_hand_back(fake_gh, fixtures: dict, env: dict) -> None:
	result, calls = _infra_failed(fake_gh, fixtures, env)
	out = result.stdout + result.stderr
	assert "outcome=redispatched" in result.stdout, out
	assert "stale_workflow_sync_deferred" not in result.stdout
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1 and f"<!-- ai:final-ci-failed:v1 pr=7 head={SHA} -->" in bodies[0]
	if env.get("FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED") == "maybe":
		assert "::warning::FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED has an unrecognised value" in out
		assert "maybe" not in out


def test_stale_marker_post_failure_falls_back_to_the_hand_back(fake_gh) -> None:
	fixtures = {**_stale_fixtures(), _comments_key(): {"rc": 1}, f"{_comments_key()}?per_page=100": {"body": []}}
	result, calls = _infra_failed(fake_gh, fixtures, STALE_ENV)
	out = result.stdout + result.stderr
	assert "::warning::Could not post the stale-workflow marker" in out, out
	assert "stale_workflow_sync_deferred" not in result.stdout
	# The fallback is today's hand-back (its marker POST fails the same way here).
	assert "outcome=marker_failed" in result.stdout


# Stale workflow definition (issue #11974): a run the verify step stopped
# because the branch's older ci.yml differs from the merged tree's copy goes
# to the sweep's base sync as well.

DEFINITION_ERROR_TEXT = ("CI_FINAL_MERGE_REF: this final CI run uses the PR head's .github/workflows/ci.yml ("
	+ "59f9ae3d6a" + "0" * 30 + "), but the tree it tests carries the base's newer copy (" + "47b214abbb" + "0" * 30
	+ "). The steps would test the base's scripts against old expectations, so the job stops here; this is not a "
	"defect in the PR. Updating the branch from main fixes it.")
DEFINITION_CONFLICT_TEXT = ("CI_FINAL_MERGE_REF: PR #7 (" + SHA + ") does not merge cleanly into main at " + "3" * 40
	+ ". Resolve the conflict with the base; this is not a test failure.")


def _definition_fixtures(*, message: str = DEFINITION_ERROR_TEXT, failed_step: str = "Verify the final-CI merge ref is current",
		head: dict | None = None, base_blob: str = "47b214abbb" + "0" * 30) -> dict:
	# Mirrors PR #11968's final run on a2f7fa35893: the test jobs stopped at
	# the verify step with outcome=stale_workflow_definition; lint at its
	# require step.
	def verify(name: str, job_id: int, step_name: str) -> dict:
		return {**_job(name, job_id), "steps": [
			_stale_step("Set up job", "success"),
			_stale_step("Verify the final-CI merge ref is current", "failure" if step_name == "Verify the final-CI merge ref is current" else "success"),
			_stale_step("Run the main poll suite", "failure" if step_name != "Verify the final-CI merge ref is current" else "skipped")]}
	lint = {**_job("lint", 2), "steps": [
		_stale_step("Set up job", "success"), _stale_step("Require every CI job to succeed", "failure")]}
	jobs = [verify("orchestrate-poll (0)", 1, "Verify the final-CI merge ref is current"), lint,
		verify("orchestrate-poll (1)", 5, failed_step), _job("static-checks", 4, "success"),
		_job("final-ci-failed", 3, None, "in_progress")]
	verify_body = {"body": [{"message": message, "annotation_level": "failure"},
		{"message": "Process completed with exit code 1.", "annotation_level": "failure"}]}
	return {
		f"repos/{REPO}/pulls/7": {"body": {"state": "open", "head": head or {"sha": SHA, "ref": "ai/issue-7", "repo": {"full_name": INFRA_REPO}},
			"base": {"ref": "main"}}},
		_comments_key(): {"body": []},
		f"repos/{REPO}/{JOBS_KEY}": {"body": {"total_count": 5, "jobs": jobs}},
		f"repos/{REPO}/check-runs/1001/annotations": verify_body,
		f"repos/{REPO}/check-runs/1005/annotations": verify_body if failed_step == "Verify the final-CI merge ref is current" else {"body": [
			{"message": "AssertionError: a real test failure", "annotation_level": "failure"},
			{"message": "Process completed with exit code 1.", "annotation_level": "failure"}]},
		f"repos/{REPO}/check-runs/1002/annotations": {"body": [
			{"message": "CI jobs that did not succeed: orchestrate-poll", "annotation_level": "failure"},
			{"message": "Process completed with exit code 1.", "annotation_level": "failure"}]},
		f"repos/{REPO}/contents/.github/workflows/ci.yml?ref={SHA}": _blob(STALE_HEAD_CI, "59f9ae3d6a" + "0" * 30),
		f"repos/{REPO}/contents/.github/workflows/ci.yml?ref=main": _blob(STALE_BASE_CI, base_blob),
	}


def test_stale_workflow_definition_posts_no_failed_marker_and_defers_to_the_sweep(fake_gh) -> None:
	result, calls = _infra_failed(fake_gh, _definition_fixtures(), STALE_ENV)
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=stale_workflow_sync_deferred reason=stale_workflow_definition" in result.stdout, out
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1
	assert bodies[0].rstrip().endswith(f"<!-- ai:final-ci-stale-workflow:v1 pr=7 head={SHA} -->")
	assert "Verify the final-CI merge ref is current" in bodies[0]
	assert "base's scripts" in bodies[0]
	assert "ai:final-ci-failed:v1" not in bodies[0]
	assert _dispatches(calls) == []
	reads = [" ".join(call) for call in calls]
	assert any(f"contents/.github/workflows/ci.yml?ref={SHA}" in call for call in reads)
	assert any("contents/.github/workflows/ci.yml?ref=main" in call for call in reads)
	assert "infra_rerun_deferred" not in result.stdout
	assert "stopped because the branch's older ci.yml differs" in out


@pytest.mark.parametrize("fixtures, env", [
	# A job also failed in a real test.
	(_definition_fixtures(failed_step="Run the main poll suite"), STALE_ENV),
	# The verify step failed for another outcome.
	(_definition_fixtures(message=DEFINITION_CONFLICT_TEXT), STALE_ENV),
	# The PR-written step and text alone: head and base ci.yml are the same.
	(_definition_fixtures(base_blob="59f9ae3d6a" + "0" * 30), STALE_ENV),
	({**_definition_fixtures(), f"repos/{REPO}/contents/.github/workflows/ci.yml?ref=main": {"rc": 1}}, STALE_ENV),
	(_definition_fixtures(), {**STALE_ENV, "FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED": "false"}),
	(_definition_fixtures(), {**STALE_ENV, "FINAL_CI_SWEEP_BASE_SYNC_MAX": "0"}),
	(_definition_fixtures(), {**STALE_ENV, "FINAL_CI_SWEEP_BASE_SYNC_ENABLED": "false"}),
	(_definition_fixtures(), {**STALE_ENV, "REPOSITORY": "other/repo"}),
	(_definition_fixtures(head={"sha": SHA, "ref": "orchestrator/project-5", "repo": {"full_name": INFRA_REPO}}), STALE_ENV),
	(_definition_fixtures(head={"sha": SHA, "ref": "ai/issue-7", "repo": {"full_name": "fork/r"}}), STALE_ENV),
])
def test_stale_workflow_definition_deferral_falls_back_to_the_hand_back(fake_gh, fixtures: dict, env: dict) -> None:
	result, calls = _infra_failed(fake_gh, fixtures, env)
	out = result.stdout + result.stderr
	assert "outcome=redispatched" in result.stdout, out
	assert "stale_workflow_sync_deferred" not in result.stdout
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1 and f"<!-- ai:final-ci-failed:v1 pr=7 head={SHA} -->" in bodies[0]
	assert "ai:final-ci-stale-workflow:v1" not in bodies[0]


def test_stale_workflow_definition_marker_post_failure_falls_back_to_the_hand_back(fake_gh) -> None:
	fixtures = {**_definition_fixtures(), _comments_key(): {"rc": 1}, f"{_comments_key()}?per_page=100": {"body": []}}
	result, _calls = _infra_failed(fake_gh, fixtures, STALE_ENV)
	out = result.stdout + result.stderr
	assert "::warning::Could not post the stale-workflow marker" in out, out
	assert "stale_workflow_sync_deferred" not in result.stdout
	assert "outcome=marker_failed" in result.stdout


# Issue #12229: a later attempt (e.g. the runner scaler's reroute of a
# droplet run to GitHub-hosted runners) still goes to the base sync on a
# stale-workflow verdict, classified on that attempt's own jobs; the infra
# verdicts stay attempt-1 only.

def _at_attempt(fixtures: dict, attempt: str) -> dict:
	moved = dict(fixtures)
	moved[f"repos/{REPO}/actions/runs/555/attempts/{attempt}/jobs"] = moved.pop(f"repos/{REPO}/{JOBS_KEY}")
	return moved


def _job_reads(calls: list[list[str]], attempt: str) -> int:
	return sum(1 for call in calls if any(arg.endswith(f"actions/runs/555/attempts/{attempt}/jobs") for arg in call))


@pytest.mark.parametrize("fixtures, verdict", [
	(_definition_fixtures(), "stale_workflow_definition"),
	(_stale_fixtures(), "stale_workflow_timeout"),
])
def test_later_attempt_stale_verdict_defers_to_the_sweep(fake_gh, fixtures: dict, verdict: str) -> None:
	result, calls = _infra_failed(fake_gh, _at_attempt(fixtures, "2"), {**STALE_ENV, "FINAL_CI_FAILED_RUN_ATTEMPT": "2"})
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=stale_workflow_sync_deferred reason={verdict}" in result.stdout, out
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1
	assert bodies[0].rstrip().endswith(f"<!-- ai:final-ci-stale-workflow:v1 pr=7 head={SHA} -->")
	assert "ai:final-ci-failed:v1" not in bodies[0]
	assert _dispatches(calls) == []
	assert _job_reads(calls, "2") >= 1
	assert _job_reads(calls, "1") == 0
	assert "infra_rerun_deferred" not in result.stdout


_SAME_REPO_PULL = {f"repos/{REPO}/pulls/7": {"body": {"state": "open",
	"head": {"sha": SHA, "ref": "ai/issue-7", "repo": {"full_name": INFRA_REPO}}, "base": {"ref": "main"}}}}


@pytest.mark.parametrize("make_fixtures", [
	lambda: {**_infra_fixtures(), **_SAME_REPO_PULL},
	lambda: {**_abandoned_fixtures(), **_SAME_REPO_PULL},
	lambda: {**_infra_fixtures("Process completed with exit code 1."), **_SAME_REPO_PULL},
	# _budget_fixtures is defined further down; resolved at test time.
	lambda: _budget_fixtures(),
], ids=["shutdown", "abandoned", "genuine", "budget_timeout"])
def test_later_attempt_infra_or_genuine_verdict_keeps_the_hand_back(fake_gh, make_fixtures) -> None:
	result, calls = _infra_failed(fake_gh, _at_attempt(make_fixtures(), "2"), {**STALE_ENV, "FINAL_CI_FAILED_RUN_ATTEMPT": "2"})
	out = result.stdout + result.stderr
	assert "outcome=redispatched" in result.stdout, out
	assert "infra_rerun_deferred" not in result.stdout
	assert "stale_workflow_sync_deferred" not in result.stdout
	assert "outcome=deferred" not in result.stdout
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1 and f"<!-- ai:final-ci-failed:v1 pr=7 head={SHA} -->" in bodies[0]
	# The stale deferral is allowed, so the attempt's own jobs are classified,
	# but the budget class (and its issues read) stays off.
	assert _job_reads(calls, "2") >= 1
	assert _issue_reads(calls) == 0


@pytest.mark.parametrize("attempt", ["x", "", "0", "12345"])
def test_malformed_attempt_keeps_the_hand_back_without_reading_jobs(fake_gh, attempt: str) -> None:
	result, calls = _infra_failed(fake_gh, _definition_fixtures(), {**STALE_ENV, "FINAL_CI_FAILED_RUN_ATTEMPT": attempt})
	out = result.stdout + result.stderr
	assert "outcome=redispatched" in result.stdout, out
	assert "stale_workflow_sync_deferred" not in result.stdout
	assert not any("/jobs" in arg for call in calls for arg in call)


def test_ci_workflow_passes_the_stale_workflow_switches() -> None:
	text = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
	job = text[text.index("\n  final-ci-failed:\n"):]
	for line in (
		"FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED: ${{ vars.FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED || 'true' }}",
		"FINAL_CI_SWEEP_BASE_SYNC_ENABLED: ${{ vars.FINAL_CI_SWEEP_BASE_SYNC_ENABLED || 'true' }}",
		"FINAL_CI_SWEEP_BASE_SYNC_MAX: ${{ vars.FINAL_CI_SWEEP_BASE_SYNC_MAX || '3' }}",
	):
		assert line in job, line
	sweep = (REPO_ROOT / ".github/workflows/review_autofix_sweep.yml").read_text(encoding="utf-8")
	step = sweep[sweep.index("- name: Ensure the final CI run on reviewed PR heads"):]
	step = step[:step.index("\n      - name:")]
	for line in (
		"FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED: ${{ vars.FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED || 'true' }}",
		"FINAL_CI_FAILED_REDISPATCH_ENABLED: ${{ vars.FINAL_CI_FAILED_REDISPATCH_ENABLED || 'true' }}",
		"ALLOW_WORKFLOW_EDITS: ${{ contains(' 1 true yes on ', format(' {0} ', vars.ALLOW_WORKFLOW_EDITS || 'true')) }}",
	):
		assert line in step, line


def _stale_marker_comment(head: str = SHA) -> dict:
	return {"user": {"login": "github-actions[bot]", "type": "Bot"}, "author_association": "NONE",
		"body": f"cut off\n\n<!-- ai:final-ci-stale-workflow:v1 pr=1 head={head} -->"}


def _stale_sync_fixtures(comments: list, **overrides) -> dict:
	fixtures = _base_sync_fixtures(comments=comments, **overrides)
	# The hand-back reads the PR: still open on the marked head.
	fixtures[f"repos/{REPO}/pulls/1"]["body"].update({"state": "open", "head": {"sha": SHA, "ref": "ai/issue-1", "repo": {"full_name": REPO}}})
	return fixtures


SYNC_MARKERS = [{"user": {"login": "pipeline-bot"}, "body": f"**Branch updated from `x` before merging** <!-- ai:final-ci-base-sync:v1 pr=1 -->\n\n<!-- ai:merge-base-sync:v1 pr=1 from={SHA} sync={n} base={BASE_TIP} merge={MERGE_SHA} -->"} for n in (1, 2, 3)]


@pytest.mark.parametrize(("case", "reason"), [
	("up_to_date", "outcome=skipped reason=up_to_date stale_workflow=handed_back"),
	("max_syncs", "outcome=skipped reason=max_syncs syncs=3 max=3 stale_workflow=handed_back"),
	("refused", "outcome=failed reason=update_branch_refused base=ai/issue-9 stale_workflow=handed_back"),
	("switch_off", "outcome=skipped reason=stale_workflow_sync_disabled stale_workflow=handed_back"),
	# An older branch's ci.yml does not pass the base-sync switches to the
	# deferral, so the marker can appear while the sweep cannot sync at all.
	("cap_zero", "outcome=skipped reason=cap_zero stale_workflow=handed_back"),
	("base_sync_disabled", "outcome=skipped reason=base_sync_disabled stale_workflow=handed_back"),
])
def test_sweep_hands_a_stale_marked_head_back_when_it_cannot_sync(fake_gh, tmp_path: Path, case: str, reason: str) -> None:
	env = {}
	if case == "up_to_date":
		fixtures = _stale_sync_fixtures([_stale_marker_comment()], ahead_by=0)
	elif case == "max_syncs":
		fixtures = _stale_sync_fixtures(SYNC_MARKERS + [_stale_marker_comment()])
	elif case == "refused":
		fixtures = _stale_sync_fixtures([_stale_marker_comment()])
		fixtures[f"repos/{REPO}/pulls/1/update-branch"] = {"rc": 1}
	elif case == "cap_zero":
		fixtures = _stale_sync_fixtures([_stale_marker_comment()])
		env["FINAL_CI_SWEEP_BASE_SYNC_MAX"] = "0"
	elif case == "base_sync_disabled":
		fixtures = _stale_sync_fixtures([_stale_marker_comment()])
		env["FINAL_CI_SWEEP_BASE_SYNC_ENABLED"] = "false"
	else:
		fixtures = _stale_sync_fixtures([_stale_marker_comment()])
		env["FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED"] = "false"
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures, env)
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_BASE_SYNC pr=1 head={SHA} {reason}" in result.stdout, out
	assert f"REVIEW_FINAL_CI_FAILED pr=1 head={SHA} outcome=redispatched workflow=internal-review.yml" in result.stdout, out
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1 and f"<!-- ai:final-ci-failed:v1 pr=1 head={SHA} -->" in bodies[0]
	dispatches = _dispatches(calls)
	assert len(dispatches) == 1 and dispatches[0][2] == "internal-review.yml" and "pr_number=1" in dispatches[0]
	if case != "refused":
		assert _puts(calls) == []


def test_sweep_syncs_a_stale_marked_head_that_is_behind(fake_gh, tmp_path: Path) -> None:
	result, calls = _sweep_one(fake_gh, tmp_path, _base_sync_fixtures(comments=[_stale_marker_comment()]))
	out = result.stdout + result.stderr
	assert "outcome=synced reason=behind base=ai/issue-9" in result.stdout, out
	assert "stale_workflow=" not in result.stdout and "REVIEW_FINAL_CI_FAILED" not in result.stdout
	assert len(_puts(calls)) == 1
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1 and "<!-- ai:final-ci-base-sync:v1 pr=1 -->" in bodies[0]


@pytest.mark.parametrize("comments, overrides", [
	# A transient skip retries on a later tick.
	([_stale_marker_comment()], {"gate": "pending"}),
	# A marker for another head, or an untrusted author, does not count.
	([_stale_marker_comment(OTHER_SHA)], {"ahead_by": 0}),
	([{**_stale_marker_comment(), "user": {"login": "mallory", "type": "User"}}], {"ahead_by": 0}),
	# Already handed back once: the failed marker is on the head.
	([_stale_marker_comment(), {"user": {"type": "Bot"}, "body": f"<!-- ai:final-ci-failed:v1 pr=1 head={SHA} -->"}], {"ahead_by": 0}),
])
def test_sweep_does_not_hand_back_unmarked_or_transient_heads(fake_gh, tmp_path: Path, comments: list, overrides: dict) -> None:
	result, calls = _sweep_one(fake_gh, tmp_path, _stale_sync_fixtures(comments, **overrides))
	assert "REVIEW_FINAL_CI_BASE_SYNC pr=1" in result.stdout, result.stdout + result.stderr
	assert "stale_workflow=" not in result.stdout and "REVIEW_FINAL_CI_FAILED" not in result.stdout
	assert _dispatches(calls) == [] and _posted_bodies(calls) == []


def test_sweep_stale_hand_back_runs_nothing_in_dry_run(fake_gh, tmp_path: Path) -> None:
	result, calls = _sweep_one(fake_gh, tmp_path, _stale_sync_fixtures([_stale_marker_comment()], ahead_by=0), {"DRY_RUN": "true"})
	assert "reason=up_to_date stale_workflow=dry_run" in result.stdout, result.stdout + result.stderr
	assert _dispatches(calls) == [] and _posted_bodies(calls) == []


def test_sweep_logs_a_failed_stale_hand_back(fake_gh, tmp_path: Path) -> None:
	# The hand-back script ran but dispatched nothing: the note says so.
	fixtures = _stale_sync_fixtures([_stale_marker_comment()], ahead_by=0)
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures, {"FINAL_CI_FAILED_REDISPATCH_ENABLED": "false"})
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_BASE_SYNC pr=1 head={SHA} outcome=skipped reason=up_to_date stale_workflow=hand_back_failed" in result.stdout, out
	assert "stale_workflow=handed_back" not in result.stdout
	assert _dispatches(calls) == [] and _posted_bodies(calls) == []


def test_sweep_unmarked_head_is_not_handed_back_when_syncing_is_off(fake_gh, tmp_path: Path) -> None:
	for env, reason in (({"FINAL_CI_SWEEP_BASE_SYNC_MAX": "0"}, "cap_zero"), ({"FINAL_CI_SWEEP_BASE_SYNC_ENABLED": "false"}, "base_sync_disabled")):
		result, calls = _sweep_one(fake_gh, tmp_path, _stale_sync_fixtures([]), env)
		assert f"REVIEW_FINAL_CI_BASE_SYNC pr=1 head={SHA} outcome=skipped reason={reason}" in result.stdout, result.stdout + result.stderr
		assert "stale_workflow=" not in result.stdout and "REVIEW_FINAL_CI_FAILED" not in result.stdout
		assert _puts(calls) == [] and _dispatches(calls) == [] and _posted_bodies(calls) == []


# --- failures inherited from a red base ---------------------------------------


BASE_RUN = 900
INHERITED_PR = {"state": "open", "head": {"sha": SHA, "ref": "ai/issue-7", "repo": {"full_name": INFRA_REPO}}, "base": {"ref": "main"}}
RED_BASE_RUNS = [
	{"id": 800, "event": "push", "head_branch": "main", "conclusion": "success", "created_at": "2026-12-01T20:00:00Z",
		"run_started_at": "2026-12-01T20:00:00Z", "updated_at": "2026-12-01T20:30:00Z"},
	{"id": BASE_RUN, "event": "push", "head_branch": "main", "conclusion": "failure", "created_at": "2026-12-01T23:00:00Z",
		"run_started_at": "2026-12-01T23:00:00Z", "updated_at": "2026-12-01T23:54:00Z"},
	{"id": 950, "event": "workflow_dispatch", "head_branch": "main", "conclusion": "success", "created_at": "2026-12-02T01:00:00Z",
		"run_started_at": "2026-12-02T01:00:00Z", "updated_at": "2026-12-02T01:30:00Z"},
]
POLLUTED = "tests/test_review_prepush_test_gate.py::test_acceptance_fetch_reads_the_newest_trusted_plan_comment"


def _test_job(name: str, job_id: int, conclusion: str = "failure", failed_steps: tuple[str, ...] = ("Run tests",)) -> dict:
	steps = [{"name": "Checkout", "conclusion": "success"}]
	steps += [{"name": step, "conclusion": "failure"} for step in failed_steps]
	return {**_job(name, job_id, conclusion), "steps": steps}


def _pytest_log(*failed: str) -> str:
	lines = ["2026-12-02T00:00:01.0000000Z collected 4000 items", "2026-12-02T00:00:02.0000000Z FAILING is a word in prose"]
	lines += [f"2026-12-02T00:00:03.0000000Z FAILED {test} - AssertionError: boom" for test in failed]
	return "\n".join(lines) + "\n"


def _inherited_fixtures(*, pr_tests: tuple[str, ...] = (POLLUTED,), base_tests: tuple[str, ...] = (POLLUTED,),
		base_runs: list | None = None, pr_jobs: list | None = None, base_jobs: list | None = None, comments: list | None = None) -> dict:
	repo = f"repos/{INFRA_REPO}"
	pr_jobs = pr_jobs if pr_jobs is not None else [
		_test_job("tests-promote-stall-and-review", 11), _test_job("static-checks", 12, "success", ()),
		_test_job("lint", 13, "failure", ("Require every CI job to succeed",)), _job("final-ci-failed", 14, None, "in_progress")]
	base_jobs = base_jobs if base_jobs is not None else [
		_test_job("tests-promote-stall-and-review", 21), _test_job("lint", 23, "failure", ("Require every CI job to succeed",))]
	return {
		f"{repo}/pulls/7": {"body": INHERITED_PR},
		f"{repo}/issues/7/comments": {"body": comments or []},
		f"{repo}/{JOBS_KEY}": {"body": {"total_count": len(pr_jobs), "jobs": pr_jobs}},
		f"{repo}/check-runs/": {"body": [{"message": "Process completed with exit code 1.", "annotation_level": "failure"}]},
		f"{repo}/actions/workflows/ci.yml/runs": {"body": {"workflow_runs": base_runs if base_runs is not None else RED_BASE_RUNS}},
		f"{repo}/actions/runs/{BASE_RUN}/jobs": {"body": {"total_count": len(base_jobs), "jobs": base_jobs}},
		f"{repo}/actions/jobs/11/logs": {"raw": _pytest_log(*pr_tests)},
		f"{repo}/actions/jobs/21/logs": {"raw": _pytest_log(*base_tests)},
	}


def _inherited_failed(fake_gh, fixtures: dict, env: dict | None = None):
	return _failed(fake_gh, fixtures, {**INFRA_ENV, **(env or {})})


def test_failure_inherited_from_a_red_base_is_not_sent_back_to_review(fake_gh) -> None:
	result, calls = _inherited_failed(fake_gh, _inherited_fixtures(base_tests=(POLLUTED, "tests/test_other.py::test_two")))
	out = result.stdout + result.stderr
	assert (f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=inherited_deferred reason=base_red "
		f"base_run={BASE_RUN} tests=1") in result.stdout, out
	assert _dispatches(calls) == []
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1, out
	assert bodies[0].endswith(f"<!-- ai:final-ci-inherited:v1 pr=7 head={SHA} base_run={BASE_RUN} -->")
	assert "ai:final-ci-failed:v1" not in bodies[0] and f"/actions/runs/{BASE_RUN}" in bodies[0]


def test_cancelled_jobs_in_the_red_base_run_do_not_block_the_comparison(fake_gh) -> None:
	base_jobs = [_test_job("tests-promote-stall-and-review", 21), _test_job("orchestrate-poll (2)", 22, "cancelled", ()),
		_test_job("lint", 23, "failure", ("Require every CI job to succeed",))]
	result, calls = _inherited_failed(fake_gh, _inherited_fixtures(base_jobs=base_jobs))
	assert "outcome=inherited_deferred reason=base_red" in result.stdout, result.stdout + result.stderr
	assert _dispatches(calls) == []


def test_the_same_test_in_another_shard_of_the_base_run_is_inherited(fake_gh) -> None:
	# Run 46788698933 failed in `tests-system-python (8)`; main's red run 46811650319 in `(16)`.
	pr_jobs = [_test_job("tests-system-python (8)", 11, "failure", ("System-Python test shard",)),
		_test_job("lint", 13, "failure", ("Require every CI job to succeed",)), _job("final-ci-failed", 14, None, "in_progress")]
	base_jobs = [_test_job("tests-system-python (3)", 20, "failure", ("System-Python test shard",)),
		_test_job("tests-system-python (16)", 21, "failure", ("System-Python test shard",)),
		_test_job("tests-sandbox-python (8)", 22, "failure", ("System-Python test shard",))]
	fixtures = _inherited_fixtures(pr_jobs=pr_jobs, base_jobs=base_jobs)
	fixtures[f"repos/{INFRA_REPO}/actions/jobs/20/logs"] = {"raw": _pytest_log("tests/test_other.py::test_two")}
	result, calls = _inherited_failed(fake_gh, fixtures)
	assert f"outcome=inherited_deferred reason=base_red base_run={BASE_RUN} tests=1" in result.stdout, result.stdout + result.stderr
	# The other job family's log is never read.
	assert not any("actions/jobs/22/logs" in arg for call in calls for arg in call)
	# The same shard number in another job family does not vouch for it.
	other = _inherited_fixtures(pr_jobs=pr_jobs, base_jobs=[_test_job("tests-sandbox-python (8)", 21, "failure", ("System-Python test shard",))])
	result, _calls = _inherited_failed(fake_gh, other)
	assert "outcome=redispatched" in result.stdout and "inherited_deferred" not in result.stdout


def test_inherited_marker_is_posted_once_per_head(fake_gh) -> None:
	marker = {"user": {"login": "github-actions[bot]", "type": "Bot"}, "author_association": "NONE",
		"body": f"x\n\n<!-- ai:final-ci-inherited:v1 pr=7 head={SHA} base_run=1 -->"}
	result, calls = _inherited_failed(fake_gh, _inherited_fixtures(comments=[marker]))
	assert "outcome=inherited_deferred" in result.stdout, result.stdout + result.stderr
	assert _posted_bodies(calls) == [] and _dispatches(calls) == []


@pytest.mark.parametrize(("case", "overrides", "env"), [
	("own test also fails", {"pr_tests": (POLLUTED, "tests/test_mine.py::test_new")}, {}),
	("no test named", {"pr_tests": ()}, {}),
	("capped test list", {"pr_tests": tuple(f"tests/test_a.py::test_{n}" for n in range(20)),
		"base_tests": tuple(f"tests/test_a.py::test_{n}" for n in range(20))}, {}),
	("base green again", {"base_runs": RED_BASE_RUNS + [{"id": 990, "event": "schedule", "head_branch": "main",
		"conclusion": "success", "created_at": "2026-12-02T04:30:00Z", "run_started_at": "2026-12-02T04:30:00Z",
		"updated_at": "2026-12-02T05:00:00Z"}]}, {}),
	("base never red", {"base_runs": RED_BASE_RUNS[:1]}, {}),
	("job green on base", {"base_jobs": [_test_job("tests-system-python", 21)]}, {}),
	("another step failed on base", {"base_jobs": [_test_job("tests-promote-stall-and-review", 21, "failure", ("Install",))]}, {}),
	("two failed steps", {"pr_jobs": [_test_job("tests-promote-stall-and-review", 11, "failure", ("Run tests", "Upload"))]}, {}),
	("a cancelled job", {"pr_jobs": [_test_job("tests-promote-stall-and-review", 11), _test_job("orchestrate-poll (1)", 15, "cancelled", ())]}, {}),
	("switch off", {}, {"FINAL_CI_INHERITED_FAILURE_ENABLED": "false"}),
	("switch invalid", {}, {"FINAL_CI_INHERITED_FAILURE_ENABLED": "maybe"}),
	("sweep sync off", {}, {"FINAL_CI_SWEEP_BASE_SYNC_ENABLED": "false"}),
	("sweep sync cap zero", {}, {"FINAL_CI_SWEEP_BASE_SYNC_MAX": "0"}),
	("no run id", {}, {"FINAL_CI_FAILED_RUN_ID": ""}),
])
def test_anything_but_a_clean_inherited_failure_keeps_the_hand_back(fake_gh, case: str, overrides: dict, env: dict) -> None:
	result, calls = _inherited_failed(fake_gh, _inherited_fixtures(**overrides), env)
	out = result.stdout + result.stderr
	assert "outcome=redispatched" in result.stdout, f"{case}: {out}"
	assert "inherited_deferred" not in result.stdout, case
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1 and f"<!-- ai:final-ci-failed:v1 pr=7 head={SHA} -->" in bodies[0], case


@pytest.mark.parametrize("broken", ["actions/workflows/ci.yml/runs", f"actions/runs/{BASE_RUN}/jobs", "actions/jobs/11/logs", "actions/jobs/21/logs"])
def test_inherited_check_read_failure_keeps_the_hand_back(fake_gh, broken: str) -> None:
	fixtures = _inherited_fixtures()
	fixtures[f"repos/{INFRA_REPO}/{broken}"] = {"rc": 1}
	result, _calls = _inherited_failed(fake_gh, fixtures)
	assert "outcome=redispatched" in result.stdout and "inherited_deferred" not in result.stdout, result.stdout + result.stderr


def test_inherited_deferral_only_where_the_sweep_can_pick_it_up(fake_gh) -> None:
	for pull in ({**INHERITED_PR, "base": {"ref": "ai/issue-3"}},
			{**INHERITED_PR, "head": {**INHERITED_PR["head"], "repo": {"full_name": "fork/coding-workflows"}}}):
		fixtures = _inherited_fixtures()
		fixtures[f"repos/{INFRA_REPO}/pulls/7"] = {"body": pull}
		result, calls = _inherited_failed(fake_gh, fixtures)
		assert "outcome=redispatched" in result.stdout, result.stdout + result.stderr
		assert not any("classify-inherited" in arg or "/logs" in arg for call in calls for arg in call)
	other = {key.replace(INFRA_REPO, "other/repo"): value for key, value in _inherited_fixtures().items()}
	result, _calls = _failed(fake_gh, other, {**INFRA_ENV, "REPOSITORY": "other/repo"})
	assert "outcome=redispatched" in result.stdout and "inherited_deferred" not in result.stdout


def test_inherited_check_runs_after_the_infra_check_and_before_the_failed_marker() -> None:
	script = (SCRIPTS / "review_final_ci_failed.sh").read_text(encoding="utf-8")
	main = script[script.index("review_final_ci_failed_main()\n{"):]
	infra = main.index('review_final_ci_failed_log infra_rerun_deferred')
	inherited = main.index('review_final_ci_failed_inherited_verdict "${final_ci_failed_base_ref}"')
	failed_marker = main.index("body=\"$(printf '**The final CI run failed on head")
	assert infra < inherited < failed_marker
	# A marker that cannot be posted falls through to the hand-back.
	assert main.index("Could not post the inherited-failure marker") < failed_marker


def test_a_later_attempt_is_classified_on_its_own_jobs(fake_gh) -> None:
	fixtures = _inherited_fixtures()
	jobs = fixtures.pop(f"repos/{INFRA_REPO}/{JOBS_KEY}")
	fixtures[f"repos/{INFRA_REPO}/actions/runs/555/attempts/2/jobs"] = jobs
	result, calls = _inherited_failed(fake_gh, fixtures, {"FINAL_CI_FAILED_RUN_ATTEMPT": "2"})
	assert "outcome=inherited_deferred reason=base_red" in result.stdout, result.stdout + result.stderr
	assert _dispatches(calls) == []


def test_ci_workflow_passes_the_inherited_failure_switch() -> None:
	text = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
	job = text[text.index("\n  final-ci-failed:\n"):]
	assert "FINAL_CI_INHERITED_FAILURE_ENABLED: ${{ vars.FINAL_CI_INHERITED_FAILURE_ENABLED || 'true' }}" in job
	assert "      actions: write\n" in job
	sweep = (SCRIPTS / "review_final_ci_sweep.sh").read_text(encoding="utf-8")
	assert "FINAL_CI_INHERITED_FAILURE_ENABLED=false \\\n" in sweep


# --- issue #11340: more failed shards, and the inherited count ---------------


def _sharded_inherited_fixtures(pr_shards: int, base_shards: int = 1, *, pr_family_count: int = 2) -> dict:
	"""PR jobs: `pr_shards` shards in each of `pr_family_count` families, each failing on its own test.
	Base jobs: `base_shards` shards per family whose logs name every PR test of that family."""
	families = [("orchestrate-poll", "Run tests", 100), ("tests-system-python", "System-Python test shard", 300)][:pr_family_count]
	pr_jobs, base_jobs, logs = [], [], {}
	for family, step, offset in families:
		family_tests = [f"tests/test_{family.replace('-', '_')}.py::test_shard_{k}" for k in range(1, pr_shards + 1)]
		for k in range(1, pr_shards + 1):
			pr_jobs.append(_test_job(f"{family} ({k})", offset + k, "failure", (step,)))
			logs[offset + k] = _pytest_log(family_tests[k - 1])
		for k in range(1, base_shards + 1):
			base_jobs.append(_test_job(f"{family} ({k + 20})", offset + 50 + k, "failure", (step,)))
			logs[offset + 50 + k] = _pytest_log(*family_tests)
	pr_jobs += [_test_job("lint", 13, "failure", ("Require every CI job to succeed",)), _job("final-ci-failed", 14, None, "in_progress")]
	base_jobs.append(_test_job("lint", 23, "failure", ("Require every CI job to succeed",)))
	fixtures = _inherited_fixtures(pr_jobs=pr_jobs, base_jobs=base_jobs)
	for job_id, text in logs.items():
		fixtures[f"repos/{INFRA_REPO}/actions/jobs/{job_id}/logs"] = {"raw": text}
	return fixtures


def _inherited_count_line(count: int, base: str = "main") -> str:
	return f"Tests in this run that are also failing on `{base}`: inherited={count}."


def test_inherited_failure_across_more_than_four_shards_is_deferred(fake_gh) -> None:
	# Run 49519513405 (#11297): several orchestrate-poll and tests-system-python
	# shards failed on tests its red base also failed; 4 jobs was the old cap.
	result, calls = _inherited_failed(fake_gh, _sharded_inherited_fixtures(3))
	out = result.stdout + result.stderr
	assert f"outcome=inherited_deferred reason=base_red base_run={BASE_RUN} tests=6" in result.stdout, out
	assert _dispatches(calls) == []
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1 and bodies[0].endswith(f"<!-- ai:final-ci-inherited:v1 pr=7 head={SHA} base_run={BASE_RUN} -->"), out


def test_partly_inherited_hand_back_reports_the_inherited_count(fake_gh) -> None:
	fixtures = _inherited_fixtures(pr_tests=(POLLUTED, "tests/test_mine.py::test_new"))
	result, calls = _inherited_failed(fake_gh, fixtures)
	out = result.stdout + result.stderr
	assert "outcome=redispatched" in result.stdout and "inherited_deferred" not in result.stdout, out
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1, out
	marker = f"<!-- ai:final-ci-failed:v1 pr=7 head={SHA} -->"
	assert bodies[0].endswith(marker), bodies[0]
	assert f"{_inherited_count_line(1)}\n\n{marker}" in bodies[0], bodies[0]
	# The REVIEW_FINAL_CI_FAILED line is unchanged.
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=redispatched workflow=" in result.stdout


def test_partly_inherited_count_keeps_comparing_after_a_job_green_on_base(fake_gh) -> None:
	# One shard's family is green on the base; the other family's test is inherited.
	fixtures = _sharded_inherited_fixtures(1)
	base_jobs = fixtures[f"repos/{INFRA_REPO}/actions/runs/{BASE_RUN}/jobs"]["body"]["jobs"]
	fixtures[f"repos/{INFRA_REPO}/actions/runs/{BASE_RUN}/jobs"]["body"]["jobs"] = [
		job for job in base_jobs if not job["name"].startswith("orchestrate-poll")]
	result, calls = _inherited_failed(fake_gh, fixtures)
	bodies = _posted_bodies(calls)
	assert "outcome=redispatched" in result.stdout and len(bodies) == 1, result.stdout + result.stderr
	assert _inherited_count_line(1) in bodies[0], bodies[0]
	# The job with no base match is never read.
	assert not any("actions/jobs/101/logs" in arg for call in calls for arg in call)


@pytest.mark.parametrize(("case", "overrides"), [
	("base never red", {"base_runs": RED_BASE_RUNS[:1]}),
	("job green on base", {"base_jobs": [_test_job("tests-system-python", 21)]}),
	("test green on base", {"pr_tests": ("tests/test_mine.py::test_new",)}),
])
def test_none_inherited_hand_back_reports_zero(fake_gh, case: str, overrides: dict) -> None:
	result, calls = _inherited_failed(fake_gh, _inherited_fixtures(**overrides))
	bodies = _posted_bodies(calls)
	assert "outcome=redispatched" in result.stdout and len(bodies) == 1, f"{case}: {result.stdout + result.stderr}"
	assert _inherited_count_line(0) in bodies[0], case
	assert bodies[0].endswith(f"<!-- ai:final-ci-failed:v1 pr=7 head={SHA} -->"), case


@pytest.mark.parametrize(("case", "overrides", "broken"), [
	("a cancelled job", {"pr_jobs": [_test_job("tests-promote-stall-and-review", 11), _test_job("orchestrate-poll (1)", 15, "cancelled", ())]}, ""),
	("capped test list", {"pr_tests": tuple(f"tests/test_a.py::test_{n}" for n in range(20)),
		"base_tests": tuple(f"tests/test_a.py::test_{n}" for n in range(20))}, ""),
	("unreadable run log", {}, "actions/jobs/11/logs"),
	("unreadable base log", {"pr_tests": (POLLUTED, "tests/test_mine.py::test_new")}, "actions/jobs/21/logs"),
	("switch off", {}, ""),
])
def test_unknown_inherited_count_leaves_the_line_out(fake_gh, case: str, overrides: dict, broken: str) -> None:
	fixtures = _inherited_fixtures(**overrides)
	if broken:
		fixtures[f"repos/{INFRA_REPO}/{broken}"] = {"rc": 1}
	env = {"FINAL_CI_INHERITED_FAILURE_ENABLED": "false"} if case == "switch off" else {}
	result, calls = _inherited_failed(fake_gh, fixtures, env)
	bodies = _posted_bodies(calls)
	assert "outcome=redispatched" in result.stdout and len(bodies) == 1, f"{case}: {result.stdout + result.stderr}"
	assert "inherited=" not in bodies[0], case


def test_inherited_classifier_keeps_the_log_read_bound(fake_gh) -> None:
	# 11 failed jobs: over INHERITED_MAX_FAILED_JOBS, no log is read.
	result, calls = _inherited_failed(fake_gh, _sharded_inherited_fixtures(11, pr_family_count=1))
	bodies = _posted_bodies(calls)
	assert "outcome=redispatched" in result.stdout and "inherited_deferred" not in result.stdout, result.stdout + result.stderr
	assert not any("/logs" in arg for call in calls for arg in call)
	assert len(bodies) == 1 and "inherited=" not in bodies[0]
	# 10 failed jobs and 11 matching base jobs: 21 log reads, over INHERITED_MAX_LOG_READS.
	result, calls = _inherited_failed(fake_gh, _sharded_inherited_fixtures(10, base_shards=11, pr_family_count=1))
	assert "outcome=redispatched" in result.stdout and "inherited_deferred" not in result.stdout, result.stdout + result.stderr
	assert not any("/logs" in arg for call in calls for arg in call)
	# 10 failed jobs and 10 matching base jobs (20 reads) are still compared.
	result, calls = _inherited_failed(fake_gh, _sharded_inherited_fixtures(10, base_shards=10, pr_family_count=1))
	assert f"outcome=inherited_deferred reason=base_red base_run={BASE_RUN} tests=10" in result.stdout, result.stdout + result.stderr
	script = (SCRIPTS / "ci_cancelled_rerun.py").read_text(encoding="utf-8")
	assert "\nINHERITED_MAX_FAILED_JOBS = 10\n" in script and "\nINHERITED_MAX_LOG_READS = 20\n" in script
	shell = (SCRIPTS / "review_final_ci_failed.sh").read_text(encoding="utf-8")
	# 120 s classify-run plus 100 s classify-inherited fit the 5-minute job.
	assert "timeout 100 python3" in shell and "classify-inherited" in shell


def _inherited_marker_comment(head: str = SHA) -> dict:
	return {"user": {"login": "github-actions[bot]", "type": "Bot"}, "author_association": "NONE",
		"body": f"inherited\n\n<!-- ai:final-ci-inherited:v1 pr=1 head={head} base_run={BASE_RUN} -->"}


RED_MAIN_PUSH = {"head_sha": "9" * 40, "head_branch": "main", "event": "push", "status": "completed", "conclusion": "failure",
	"path": ".github/workflows/ci.yml", "created_at": "2026-11-17T08:00:00Z"}


def test_sweep_waits_for_an_inherited_head_that_already_carries_the_red_base(fake_gh, tmp_path: Path) -> None:
	fixtures = _stale_sync_fixtures([_inherited_marker_comment()], base="main", ahead_by=0)
	fixtures[LISTING_KEY]["body"]["workflow_runs"].append(RED_MAIN_PUSH)
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures)
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_BASE_SYNC pr=1 head={SHA} outcome=skipped reason=base_red base=main behind_by=0 inherited=waiting" in result.stdout, out
	assert "REVIEW_FINAL_CI_FAILED" not in result.stdout
	assert _posted_bodies(calls) == [] and _dispatches(calls) == [] and _puts(calls) == []


def test_sweep_syncs_an_inherited_head_once_the_base_is_green(fake_gh, tmp_path: Path) -> None:
	fixtures = _stale_sync_fixtures([_inherited_marker_comment()], base="main")
	fixtures[f"repos/{REPO}/pulls/1"]["body"]["head"]["sha"] = MERGE_SHA
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures)
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_BASE_SYNC pr=1 head={SHA} outcome=synced" in result.stdout, out
	assert len(_puts(calls)) == 1
	assert "REVIEW_FINAL_CI_FAILED" not in result.stdout


@pytest.mark.parametrize(("case", "reason"), [
	("up_to_date_green_base", "outcome=skipped reason=up_to_date stale_workflow=handed_back"),
	("max_syncs", "outcome=skipped reason=max_syncs syncs=3 max=3 stale_workflow=handed_back"),
	("cap_zero", "outcome=skipped reason=cap_zero stale_workflow=handed_back"),
])
def test_sweep_hands_an_inherited_head_back_when_it_cannot_sync(fake_gh, tmp_path: Path, case: str, reason: str) -> None:
	env = {}
	if case == "up_to_date_green_base":
		fixtures = _stale_sync_fixtures([_inherited_marker_comment()], base="main", ahead_by=0)
	elif case == "max_syncs":
		fixtures = _stale_sync_fixtures(SYNC_MARKERS + [_inherited_marker_comment()])
	else:
		fixtures = _stale_sync_fixtures([_inherited_marker_comment()])
		env["FINAL_CI_SWEEP_BASE_SYNC_MAX"] = "0"
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures, env)
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_BASE_SYNC pr=1 head={SHA} {reason}" in result.stdout, out
	assert f"REVIEW_FINAL_CI_FAILED pr=1 head={SHA} outcome=redispatched workflow=internal-review.yml" in result.stdout, out
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1 and f"<!-- ai:final-ci-failed:v1 pr=1 head={SHA} -->" in bodies[0]


def test_stale_switch_off_does_not_hand_an_inherited_head_back(fake_gh, tmp_path: Path) -> None:
	fixtures = _stale_sync_fixtures([_inherited_marker_comment()], base="main", ahead_by=0)
	fixtures[LISTING_KEY]["body"]["workflow_runs"].append(RED_MAIN_PUSH)
	result, calls = _sweep_one(fake_gh, tmp_path, fixtures, {"FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED": "false"})
	assert "inherited=waiting" in result.stdout and "stale_workflow_sync_disabled" not in result.stdout, result.stdout + result.stderr
	assert _posted_bodies(calls) == []


# --- Release-gate hold of a full final CI (issue #10266) ---

GATE_PATH = ".github/workflows/test-and-mark-stable.yml"


def _gate_run(minutes_ago: float, status: str = "in_progress", run_id: int = 46140903455, path: str = GATE_PATH + "@refs/heads/main") -> dict:
	created = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - minutes_ago * 60))
	return {"id": run_id, "status": status, "path": path, "created_at": created, "head_sha": "c" * 40}


def _hold_env(runs, **extra) -> dict:
	env = {"PR_FINAL_CI_RELEASE_GATE_RUNS_JSON": runs if isinstance(runs, str) else json.dumps(runs)}
	env.update(extra)
	return env


def test_full_final_ci_deferred_while_release_gate_active(fake_gh) -> None:
	no_run = {RUNS_KEY: {"body": {"workflow_runs": []}}}
	other_run = {"id": 9, "status": "in_progress", "path": ".github/workflows/review_autofix.yml", "created_at": "2026-11-28T12:00:00Z"}
	# An active gate younger than the bound defers the full-suite dispatch.
	result, calls = _ensure(fake_gh, no_run, env=_hold_env([other_run, _gate_run(87)]))
	out = result.stdout + result.stderr
	assert "rc=0 outcome=deferred" in result.stdout, out
	assert f"RELEASE_GATE_FINAL_CI_HOLD outcome=deferred pr=7 head={SHA} gate_run=46140903455 gate_age_min=87 max=300" in result.stdout, out
	assert f"REVIEW_FINAL_CI pr=7 head={SHA} outcome=deferred reason=release_gate_active" in result.stdout, out
	assert _dispatches(calls) == []
	# A queued gate holds too; the newest active gate is named.
	result, calls = _ensure(fake_gh, no_run, env=_hold_env([_gate_run(200, run_id=1), _gate_run(5, status="queued", run_id=2)]))
	assert "gate_run=2 gate_age_min=5 max=300" in result.stdout, result.stdout
	assert _dispatches(calls) == []
	# Docs-only and sync-quick dispatches are never held.
	docs = {**no_run, f"repos/{REPO}/pulls/7/files": {"body": [{"filename": "docs/plans/x-plan.md"}]}}
	result, calls = _ensure(fake_gh, docs, env=_hold_env([_gate_run(10)]))
	assert "RELEASE_GATE_FINAL_CI_HOLD" not in result.stdout, result.stdout + result.stderr
	assert [d[-1] for d in _dispatches(calls)] == ["docs_only=true"]
	result, calls = _ensure(fake_gh, no_run, env=_hold_env([_gate_run(10)], PR_FINAL_CI_SYNC_QUICK="true"))
	assert "RELEASE_GATE_FINAL_CI_HOLD" not in result.stdout, result.stdout + result.stderr
	assert [d[-1] for d in _dispatches(calls)] == ["sync_quick=true"]
	# A refused sync-quick dispatch that falls through to the full suite is held.
	result, calls = _ensure(fake_gh, no_run, env=_hold_env([_gate_run(10)], PR_FINAL_CI_SYNC_QUICK="true", FAKE_GH_DISPATCH_RC="1"))
	assert "RELEASE_GATE_FINAL_CI_HOLD outcome=deferred" in result.stdout, result.stdout
	assert len(_dispatches(calls)) == 1
	# A gate at or past the bound dispatches.
	result, calls = _ensure(fake_gh, no_run, env=_hold_env([_gate_run(301)]))
	assert f"RELEASE_GATE_FINAL_CI_HOLD outcome=bound_reached pr=7 head={SHA} gate_run=46140903455 gate_age_min=301 max=300" in result.stdout, result.stdout
	assert "rc=0 outcome=dispatched" in result.stdout
	assert len(_dispatches(calls)) == 1
	result, calls = _ensure(fake_gh, no_run, env=_hold_env([_gate_run(30)], RELEASE_GATE_FINAL_CI_HOLD_MAX_MINUTES="20"))
	assert "outcome=bound_reached" in result.stdout and "max=20" in result.stdout, result.stdout
	assert len(_dispatches(calls)) == 1
	# 0 turns the hold off; a bad bound warns and uses 300.
	result, calls = _ensure(fake_gh, no_run, env=_hold_env([_gate_run(10)], RELEASE_GATE_FINAL_CI_HOLD_MAX_MINUTES="0"))
	assert "RELEASE_GATE_FINAL_CI_HOLD" not in result.stdout
	assert len(_dispatches(calls)) == 1
	result, calls = _ensure(fake_gh, no_run, env=_hold_env([_gate_run(10)], RELEASE_GATE_FINAL_CI_HOLD_MAX_MINUTES="abc"))
	assert "::warning::RELEASE_GATE_FINAL_CI_HOLD_MAX_MINUTES must be an integer from 0 to 99999; using 300." in result.stdout
	assert "outcome=deferred" in result.stdout and _dispatches(calls) == []
	# Invalid JSON fails open and dispatches.
	result, calls = _ensure(fake_gh, no_run, env=_hold_env("not json"))
	assert f"RELEASE_GATE_FINAL_CI_HOLD outcome=runs_unreadable pr=7 head={SHA}" in result.stdout, result.stdout
	assert len(_dispatches(calls)) == 1
	# No active gate (completed gate, other workflows): unchanged dispatch, no line.
	for runs in ([], [other_run], [_gate_run(10, status="completed")], [_gate_run(10, path=".github/workflows/ci.yml")]):
		result, calls = _ensure(fake_gh, no_run, env=_hold_env(runs))
		assert "RELEASE_GATE_FINAL_CI_HOLD" not in result.stdout, runs
		assert "rc=0 outcome=dispatched" in result.stdout, runs
		assert len(_dispatches(calls)) == 1
	# With the input empty, every caller behaves as before (no extra call).
	result, calls = _ensure(fake_gh, no_run)
	baseline = calls
	assert "RELEASE_GATE_FINAL_CI_HOLD" not in result.stdout and len(_dispatches(calls)) == 1
	result, calls = _ensure(fake_gh, no_run, env=_hold_env([_gate_run(10)]))
	assert [c for c in calls if c[:1] == ["api"]] == [c for c in baseline if c[:1] == ["api"]]


def test_release_gate_hold_helper_return_codes(fake_gh) -> None:
	body = 'out="$(_pr_final_ci_release_gate_active "$RUNS")"; echo "rc=$? out=${out}"'
	for runs, expected in (
		(json.dumps([_gate_run(3, run_id=5)]), "rc=0 out=5 3"),
		(json.dumps({"workflow_runs": [_gate_run(3, run_id=6, path=GATE_PATH)]}), "rc=0 out=6 3"),
		(json.dumps([dict(_gate_run(3), created_at="bad")]), "rc=1 out="),
		(json.dumps([dict(_gate_run(3), id="x;y")]), "rc=1 out="),
		(json.dumps([_gate_run(3, run_id=7, path="owner/repo/" + GATE_PATH + "@refs/heads/main")]), "rc=0 out=7 3"),
		(json.dumps([_gate_run(3, run_id=8, path="owner/repo/.github/workflows/test-and-mark-stable.yml.bak")]), "rc=1 out="),
		("[]", "rc=1 out="),
		("{}", "rc=2 out="),
		("oops", "rc=2 out="),
	):
		result, calls = fake_gh(LIB_PRELUDE + body, {}, {"RUNS": runs})
		assert expected in result.stdout, (runs, result.stdout, result.stderr)
		assert calls == []


def test_runs_unread_is_logged_only_for_a_full_suite_dispatch(fake_gh) -> None:
	# A caller without a run listing (PR_FINAL_CI_RELEASE_GATE_RUNS_UNREAD=1):
	# the full suite logs runs_unread and dispatches; docs-only and sync-quick
	# dispatches, which the hold never applies to, log no hold line.
	no_run = {RUNS_KEY: {"body": {"workflow_runs": []}}}
	unread = {"PR_FINAL_CI_RELEASE_GATE_RUNS_UNREAD": "1"}
	result, calls = _ensure(fake_gh, no_run, env=unread)
	assert f"RELEASE_GATE_FINAL_CI_HOLD outcome=runs_unread pr=7 head={SHA}" in result.stdout, result.stdout + result.stderr
	assert "rc=0 outcome=dispatched" in result.stdout
	assert len(_dispatches(calls)) == 1
	docs = {**no_run, f"repos/{REPO}/pulls/7/files": {"body": [{"filename": "docs/plans/x-plan.md"}]}}
	result, calls = _ensure(fake_gh, docs, env=unread)
	assert "RELEASE_GATE_FINAL_CI_HOLD" not in result.stdout, result.stdout
	assert [d[-1] for d in _dispatches(calls)] == ["docs_only=true"]
	result, calls = _ensure(fake_gh, no_run, env={**unread, "PR_FINAL_CI_SYNC_QUICK": "true"})
	assert "RELEASE_GATE_FINAL_CI_HOLD" not in result.stdout, result.stdout
	assert [d[-1] for d in _dispatches(calls)] == ["sync_quick=true"]
	result, calls = _ensure(fake_gh, no_run, env={**unread, "RELEASE_GATE_FINAL_CI_HOLD_MAX_MINUTES": "0"})
	assert "RELEASE_GATE_FINAL_CI_HOLD" not in result.stdout, result.stdout
	assert len(_dispatches(calls)) == 1


# ---------------------------------------------------------------------------
# Budget timeout (issue #10440): a job cut off at its time limit that an open
# `ai:ci-budget` job-duration issue covers is re-run once by the sweep
# instead of a review round.

BUDGET_CI_TEXT = "jobs:\n  tests-system-python:\n    timeout-minutes: 20\n  lint:\n    timeout-minutes: 5\n"
BUDGET_BLOB = "5" * 40


def _budget_issue(number: int = 10413, subject: str = "tests-system-python", **extra) -> dict:
	return {"number": number, "state": "open", "user": {"type": "User"}, "author_association": "OWNER",
		"body": f"Slow job.\n\n<!-- ai:ci-budget:v1 kind=job_duration subject={subject} -->", **extra}


def _budget_fixtures(*, issues: object = None, base_ci: str = BUDGET_CI_TEXT, base_blob: str = BUDGET_BLOB,
		system_step: str = "cancelled", extra_failed: bool = False) -> dict:
	# Modelled on run 46509172239 (PR #10404): tests-system-python (0) cut off
	# at its 20-minute limit, no failed step; lint failed at its require step.
	system = {**_job("tests-system-python (0)", 1, "cancelled"), "steps": [
		_stale_step("Set up job", "success"), _stale_step("Run system-python tests", system_step)]}
	lint = {**_job("lint", 2), "steps": [
		_stale_step("Set up job", "success"), _stale_step("Require every CI job to succeed", "failure")]}
	jobs = [system, lint, _job("static-checks", 4, "success"), _job("final-ci-failed", 3, None, "in_progress")]
	fixtures = {
		f"repos/{REPO}/pulls/7": {"body": {"state": "open",
			"head": {"sha": SHA, "ref": "ai/issue-10400", "repo": {"full_name": INFRA_REPO}}, "base": {"ref": "main"}}},
		_comments_key(): {"body": []},
		f"repos/{REPO}/check-runs/1001/annotations": {"body": [
			{"message": STALE_TIMEOUT_TEXT, "annotation_level": "failure"},
			{"message": "The operation was canceled.", "annotation_level": "failure"}]},
		f"repos/{REPO}/check-runs/1002/annotations": {"body": [
			{"message": "CI jobs that did not succeed: tests-system-python", "annotation_level": "failure"},
			{"message": "Process completed with exit code 1.", "annotation_level": "failure"}]},
		f"repos/{REPO}/contents/.github/workflows/ci.yml?ref={SHA}": _blob(BUDGET_CI_TEXT, BUDGET_BLOB),
		f"repos/{REPO}/contents/.github/workflows/ci.yml?ref=main": _blob(base_ci, base_blob),
		f"repos/{REPO}/issues": {"body": [_budget_issue()]} if issues is None else issues,
	}
	if extra_failed:
		jobs.append(_job("tests-hooks", 5))
		fixtures[f"repos/{REPO}/check-runs/1005/annotations"] = {"body": [
			{"message": "AssertionError: boom", "annotation_level": "failure"}]}
	fixtures[f"repos/{REPO}/{JOBS_KEY}"] = {"body": {"total_count": len(jobs), "jobs": jobs}}
	return fixtures


def _issue_reads(calls: list[list[str]]) -> int:
	return sum(1 for call in calls if any(arg == f"repos/{INFRA_REPO}/issues" for arg in call))


@pytest.mark.parametrize("env", [INFRA_ENV, {**INFRA_ENV, "FINAL_CI_STALE_WORKFLOW_SYNC_ENABLED": "false"},
	{**INFRA_ENV, "CI_BUDGET_TIMEOUT_RERUN_ENABLED": "TRUE"}])
def test_budget_timeout_defers_without_hand_back(fake_gh, env: dict) -> None:
	result, calls = _infra_failed(fake_gh, _budget_fixtures(), env)
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=infra_rerun_deferred reason=budget_timeout" in result.stdout, out
	assert ("CI_BUDGET_TIMEOUT_RERUN verdict=budget_timeout run=555 jobs=tests-system-python issues=10413 "
		"source=classify_run") in result.stderr, out
	# No marker, no review dispatch, no new final CI.
	assert not any(call[:3] == ["api", "-X", "POST"] for call in calls)
	assert _dispatches(calls) == []
	assert _issue_reads(calls) == 1
	assert "outcome=deferred " not in result.stdout and "redispatched" not in result.stdout
	# The stale switch off does not stop the classifier from getting head/base.
	assert any(f"contents/.github/workflows/ci.yml?ref={SHA}" in arg for call in calls for arg in call)


@pytest.mark.parametrize("fixtures, env", [
	# No open budget issue, a closed one, a marker for another job, an unreadable listing.
	(_budget_fixtures(issues={"body": []}), INFRA_ENV),
	(_budget_fixtures(issues={"body": [_budget_issue(state="closed")]}), INFRA_ENV),
	(_budget_fixtures(issues={"body": [_budget_issue(subject="tests-hooks")]}), INFRA_ENV),
	(_budget_fixtures(issues={"body": [_budget_issue(author_association="NONE")]}), INFRA_ENV),
	(_budget_fixtures(issues={"rc": 1}), INFRA_ENV),
	# A named job had a failed step, or a second failed job is a real failure.
	(_budget_fixtures(system_step="failure"), INFRA_ENV),
	(_budget_fixtures(extra_failed=True), INFRA_ENV),
	# The re-run's attempt 2 timed out again: handed back.
	(_budget_fixtures(), {**INFRA_ENV, "FINAL_CI_FAILED_RUN_ATTEMPT": "2"}),
	# Switches off and another repository.
	(_budget_fixtures(), {**INFRA_ENV, "CI_BUDGET_TIMEOUT_RERUN_ENABLED": "false"}),
	(_budget_fixtures(), {**INFRA_ENV, "CI_BUDGET_TIMEOUT_RERUN_ENABLED": "maybe"}),
	(_budget_fixtures(), {**INFRA_ENV, "FINAL_CI_FAILED_INFRA_RERUN_ENABLED": "false"}),
	(_budget_fixtures(), {**INFRA_ENV, "CI_CANCELLED_AUTO_RERUN_ENABLED": "false"}),
	(_budget_fixtures(), {**INFRA_ENV, "REPOSITORY": "other/repo"}),
	# Head and base limits differ without a stale verdict.
	(_budget_fixtures(base_ci=BUDGET_CI_TEXT.replace("timeout-minutes: 20", "timeout-minutes: 10"), base_blob="6" * 40),
		INFRA_ENV),
])
def test_budget_timeout_fallbacks_keep_the_hand_back(fake_gh, fixtures: dict, env: dict) -> None:
	result, calls = _infra_failed(fake_gh, fixtures, env)
	out = result.stdout + result.stderr
	assert "outcome=redispatched" in result.stdout, out
	assert "budget_timeout" not in out
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1 and f"<!-- ai:final-ci-failed:v1 pr=7 head={SHA} -->" in bodies[0]
	if env.get("CI_BUDGET_TIMEOUT_RERUN_ENABLED") in ("false", "maybe"):
		assert _issue_reads(calls) == 0


def test_budget_timeout_stale_workflow_still_wins(fake_gh) -> None:
	fixtures = _budget_fixtures(base_ci=BUDGET_CI_TEXT.replace("timeout-minutes: 20", "timeout-minutes: 30"),
		base_blob="6" * 40)
	result, calls = _infra_failed(fake_gh, fixtures, INFRA_ENV)
	out = result.stdout + result.stderr
	assert "outcome=stale_workflow_sync_deferred reason=stale_workflow_timeout" in result.stdout, out
	assert "budget_timeout" not in out
	assert _issue_reads(calls) == 0


def test_ci_workflow_passes_the_budget_timeout_switch() -> None:
	text = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
	job = text[text.index("\n  final-ci-failed:\n"):]
	assert "CI_BUDGET_TIMEOUT_RERUN_ENABLED: ${{ vars.CI_BUDGET_TIMEOUT_RERUN_ENABLED || 'true' }}" in job
	assert "      issues: write\n" in job


def test_budget_timeout_unrecognised_switch_warns_without_the_value(fake_gh) -> None:
	result, _ = _infra_failed(fake_gh, _budget_fixtures(), {**INFRA_ENV, "CI_BUDGET_TIMEOUT_RERUN_ENABLED": "maybe"})
	assert "::warning::CI_BUDGET_TIMEOUT_RERUN_ENABLED has an unrecognised value" in result.stderr, result.stderr
	assert "maybe" not in result.stdout + result.stderr
	assert "outcome=redispatched" in result.stdout


# ci/final already success (issue #10489, activation-log fast path)


def test_sweep_skips_a_head_whose_ci_final_is_already_success(fake_gh, tmp_path: Path) -> None:
	snapshot = [
		{"number": 1, "head_ref": "docs/activation", "head_sha": SHA, "head_gate_state": "success", "ci_final_state": "success"},
		{"number": 2, "head_ref": "ai/issue-2", "head_sha": OTHER_SHA, "head_gate_state": "success", "ci_final_state": "absent"},
	]
	fixtures = {
		f"repos/{REPO}/actions/workflows/ci.yml/runs?per_page=100": {"body": {"workflow_runs": []}},
		"/actions/workflows/ci.yml/runs?head_sha=": {"body": {"workflow_runs": []}},
	}
	result, calls = _sweep(fake_gh, tmp_path, snapshot, fixtures, {"FINAL_CI_SWEEP_MAX_PER_TICK": "1"})
	assert f"REVIEW_FINAL_CI pr=1 head={SHA} outcome=exists reason=status_success" in result.stdout, result.stdout + result.stderr
	# The skipped head spent no slot: the cap of one still reached PR 2.
	assert "candidates=2 checked=1 gate_not_success=0 ensured=1 cap=1" in result.stdout, result.stdout
	dispatches = _dispatches(calls)
	assert len(dispatches) == 1 and "pr_number=2" in dispatches[0]
	assert not any(f"head_sha={SHA}" in " ".join(call) for call in calls)


def test_sweep_ci_final_success_still_counts_a_non_success_head_gate(fake_gh, tmp_path: Path) -> None:
	# The skip keeps the summary's gate_not_success field accurate.
	snapshot = [{"number": 1, "head_ref": "docs/activation", "head_sha": SHA, "head_gate_state": "pending", "ci_final_state": "success"}]
	fixtures = {f"repos/{REPO}/actions/workflows/ci.yml/runs?per_page=100": {"body": {"workflow_runs": []}}}
	result, calls = _sweep(fake_gh, tmp_path, snapshot, fixtures)
	assert f"REVIEW_FINAL_CI pr=1 head={SHA} outcome=exists reason=status_success" in result.stdout, result.stdout + result.stderr
	assert "candidates=1 checked=0 gate_not_success=1 ensured=0" in result.stdout, result.stdout
	assert _dispatches(calls) == []


def test_sweep_fallback_reads_ci_final_from_the_same_status_call(fake_gh, tmp_path: Path) -> None:
	snapshot = [{"number": 1, "head_ref": "docs/activation", "head_sha": SHA}]
	fixtures = {
		f"repos/{REPO}/actions/workflows/ci.yml/runs?per_page=100": {"body": {"workflow_runs": []}},
		f"repos/{REPO}/commits/{SHA}/status": {"body": {"statuses": [
			{"context": "ai-review/head-gate", "state": "success"}, {"context": "ci/final", "state": "success"}]}},
	}
	result, calls = _sweep(fake_gh, tmp_path, snapshot, fixtures)
	assert f"REVIEW_FINAL_CI pr=1 head={SHA} outcome=exists reason=status_success" in result.stdout, result.stdout + result.stderr
	assert _dispatches(calls) == []
	assert len([call for call in calls if any(arg.endswith(f"commits/{SHA}/status") for arg in call)]) == 1


def test_annotate_adds_the_ci_final_state(fake_gh) -> None:
	snapshot = [{"number": 1, "head_sha": SHA}, {"number": 2, "head_sha": OTHER_SHA}]
	page = _gate_page((1, SHA, SHA, "SUCCESS"), (2, OTHER_SHA, OTHER_SHA, "PENDING"))
	page["data"]["repository"]["pullRequests"]["nodes"][0]["commits"]["nodes"][0]["commit"]["status"]["ciFinal"] = {"state": "SUCCESS"}
	script = HELPER_PRELUDE + f"printf '%s' {json.dumps(json.dumps(snapshot))} | review_sweep_annotate_head_gate {REPO}"
	result, calls = fake_gh(script, {"graphql": {"body": page}})
	rows = {row["number"]: row for row in json.loads(result.stdout)}
	assert rows[1]["ci_final_state"] == "success"
	assert rows[2]["ci_final_state"] == "absent"
	assert len(calls) == 1
	assert 'ciFinal: context(name: "ci/final") { state }' in " ".join(calls[0])


# --- delta final CI (owner decision Q12 A) ------------------------------------


FULL_DISPATCH = ["workflow", "run", "ci.yml", "--repo", REPO, "--ref", "ai/issue-1", "-f", "pr_number=7", "-f", f"head_sha={SHA}"]
DELTA_DISPATCH = [*FULL_DISPATCH, "-f", "pr_delta=true"]


@pytest.mark.parametrize("value", ["true", "TRUE", "1", "yes", "on"])
def test_delta_on_dispatches_the_delta_suite_first(fake_gh, value: str) -> None:
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": {"workflow_runs": []}}}, env={"FINAL_CI_DELTA_ENABLED": value})
	assert "rc=0 outcome=dispatched" in result.stdout, result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_DELTA pr=7 head={SHA} outcome=dispatched" in result.stdout
	assert _dispatches(calls) == [DELTA_DISPATCH]


@pytest.mark.parametrize("value", ["false", "0", "off", "", "maybe"])
def test_delta_off_unset_elsewhere_or_invalid_dispatches_the_full_suite(fake_gh, value: str) -> None:
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": {"workflow_runs": []}}}, env={"FINAL_CI_DELTA_ENABLED": value})
	assert _dispatches(calls) == [FULL_DISPATCH], result.stdout + result.stderr
	assert "REVIEW_FINAL_CI_DELTA" not in result.stdout
	assert ("FINAL_CI_DELTA_ENABLED has an unrecognised value" in result.stdout) == (value == "maybe")


def test_delta_is_on_by_default_only_in_the_source_repository(fake_gh) -> None:
	source = "shubhodeep1/coding-workflows"
	script = LIB_PRELUDE + f'_pr_ensure_final_ci "{source}" 7 "{SHA}" ai/issue-1; echo "outcome=${{PR_FINAL_CI_OUTCOME}}"'
	result, calls = fake_gh(script, {f"repos/{source}/actions/workflows/ci.yml/runs?head_sha={SHA}": {"body": {"workflow_runs": []}}},
		{"REVIEW_FINAL_CI_WORKFLOW": "ci.yml", "GITHUB_REPOSITORY": source})
	assert _dispatches(calls)[0][-2:] == ["-f", "pr_delta=true"], result.stdout + result.stderr


def test_a_failed_delta_run_is_answered_with_the_full_suite(fake_gh) -> None:
	runs = _runs({"status": "completed", "conclusion": "failure", "display_title": "CI [pr:7] [delta]"})
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": runs}}, env={"FINAL_CI_DELTA_ENABLED": "true"})
	assert "outcome=dispatched reason=delta_failed" in result.stdout, result.stdout + result.stderr
	assert _dispatches(calls) == [FULL_DISPATCH]


@pytest.mark.parametrize("run,reason", [
	({"status": "completed", "conclusion": "success", "display_title": "CI [pr:7] [delta]"}, "success"),
	({"status": "in_progress", "conclusion": None, "display_title": "CI [pr:7] [delta]"}, "in_flight"),
])
def test_a_green_or_running_delta_run_is_the_heads_final_run(fake_gh, run: dict, reason: str) -> None:
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": _runs(run)}}, env={"FINAL_CI_DELTA_ENABLED": "true"})
	assert f"outcome=exists reason={reason}" in result.stdout
	assert _dispatches(calls) == []


def test_a_failed_full_run_next_to_a_failed_delta_run_stays_final(fake_gh) -> None:
	runs = _runs(
		{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:7] [delta]", "updated_at": "2026-12-02T10:00:00Z"},
		{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:7]", "updated_at": "2026-12-02T09:00:00Z"},
	)
	script = LIB_PRELUDE + f'_pr_ensure_final_ci "{REPO}" 7 "{SHA}" ai/issue-1; echo "failed_at=${{PR_FINAL_CI_FAILED_AT}}"'
	result, calls = fake_gh(script, {RUNS_KEY: {"body": runs}}, {"REVIEW_FINAL_CI_WORKFLOW": "ci.yml", "FINAL_CI_DELTA_ENABLED": "true"})
	assert "outcome=exists reason=failure" in result.stdout
	# The failed full run's time, not the later delta run's.
	assert "failed_at=2026-12-02T09:00:00Z" in result.stdout
	assert _dispatches(calls) == []


def test_a_refused_delta_dispatch_falls_back_to_the_full_suite(fake_gh, tmp_path: Path) -> None:
	# A branch whose ci.yml predates the pr_delta input refuses it; the fake gh
	# refuses every dispatch, so both attempts are logged and the second has no pr_delta.
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": {"workflow_runs": []}}},
		env={"FINAL_CI_DELTA_ENABLED": "true", "FAKE_GH_DISPATCH_RC": "1"})
	assert f"REVIEW_FINAL_CI_DELTA pr=7 head={SHA} outcome=dispatch_refused" in result.stdout + result.stderr
	assert _dispatches(calls) == [DELTA_DISPATCH, FULL_DISPATCH]


def test_sweep_does_not_treat_a_failed_delta_run_as_the_failed_final_run() -> None:
	sweep = (SCRIPTS / "review_final_ci_sweep.sh").read_text(encoding="utf-8")
	assert '(endswith(" [sync-quick]") or endswith(" [delta]"))' in sweep
	lib = (SCRIPTS / "pr_checks_lib.sh").read_text(encoding="utf-8")
	assert lib.count('(endswith(" [sync-quick]") or endswith(" [delta]"))') == 2


# ---------------------------------------------------------------------------
# review_sweep_final_ci_state failed-at side output (issue #10712)


def test_final_ci_state_writes_the_newest_full_failed_run_time(fake_gh, tmp_path: Path) -> None:
	at_file = tmp_path / "failed-at.txt"
	runs = _runs(
		{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:7]", "created_at": "2026-12-05T10:00:00Z"},
		{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:7]", "created_at": "2026-12-05T12:19:00Z"},
		{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:7] [sync-quick]", "created_at": "2026-12-05T13:00:00Z"},
		{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:7] [delta]", "created_at": "2026-12-05T13:30:00Z"},
		{"status": "completed", "conclusion": "cancelled", "display_title": "CI [pr:7]", "created_at": "2026-12-05T14:00:00Z"},
	)
	result, calls = fake_gh(HELPER_PRELUDE + f'review_sweep_final_ci_state {REPO} {SHA} ci.yml', {RUNS_KEY: {"body": runs}},
		{"REVIEW_SWEEP_FINAL_CI_FAILED_AT_FILE": str(at_file)})
	assert result.stdout == "failure\n", result.stderr
	assert at_file.read_text(encoding="utf-8") == "2026-12-05T12:19:00Z\n"
	assert len(calls) == 1


@pytest.mark.parametrize("runs", [
	[{"status": "completed", "conclusion": "success", "created_at": "2026-12-05T12:00:00Z"}],
	[{"status": "in_progress", "conclusion": None, "created_at": "2026-12-05T12:00:00Z"}],
	[{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:7] [sync-quick]", "created_at": "2026-12-05T12:00:00Z"}],
	[{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:7]"}],
	[{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:7]", "created_at": "yesterday"}],
])
def test_final_ci_state_writes_no_failed_at_otherwise(fake_gh, tmp_path: Path, runs: list) -> None:
	at_file = tmp_path / "failed-at.txt"
	result, _ = fake_gh(HELPER_PRELUDE + f'review_sweep_final_ci_state {REPO} {SHA} ci.yml', {RUNS_KEY: {"body": _runs(*runs)}},
		{"REVIEW_SWEEP_FINAL_CI_FAILED_AT_FILE": str(at_file)})
	assert result.stdout.strip() in ("success", "in_flight", "none", "failure"), result.stderr
	assert not at_file.exists()


def test_final_ci_state_never_writes_through_a_symlink(fake_gh, tmp_path: Path) -> None:
	target = tmp_path / "target.txt"
	target.write_text("keep", encoding="utf-8")
	link = tmp_path / "failed-at.txt"
	link.symlink_to(target)
	runs = _runs({"status": "completed", "conclusion": "failure", "display_title": "CI [pr:7]", "created_at": "2026-12-05T12:19:00Z"})
	result, _ = fake_gh(HELPER_PRELUDE + f'review_sweep_final_ci_state {REPO} {SHA} ci.yml', {RUNS_KEY: {"body": runs}},
		{"REVIEW_SWEEP_FINAL_CI_FAILED_AT_FILE": str(link)})
	assert result.stdout == "failure\n"
	assert target.read_text(encoding="utf-8") == "keep"


# --- delta run failing only on the PR's own tests (issue #10916) ---------------


DELTA_OWN_TEST = ("tests/test_orchestrate_poll_process.py::"
	"test_standalone_full_history_recheck_labeled_issue_keeps_clarification_10343")
DELTA_ENV = {**INFRA_ENV, "FINAL_CI_FAILED_SYNC_QUICK": "true", "FINAL_CI_FAILED_PR_DELTA": "true"}
DELTA_FILES_KEY = f"repos/{INFRA_REPO}/pulls/7/files"


def _patch_adding(*names: str) -> str:
	lines = ["@@ -10,2 +10,8 @@ class X:", " \tpass"]
	for name in names:
		lines += [f"+def {name}(tmp_path) -> None:", "+\tassert True"]
	return "\n".join(lines)


def _delta_fixtures(*, pr_tests: tuple[str, ...] = (DELTA_OWN_TEST,), files: list | None = None,
		pr_jobs: list | None = None, changed_files: int | None = None, head_repo: str = INFRA_REPO) -> dict:
	repo = f"repos/{INFRA_REPO}"
	if files is None:
		files = [
			{"filename": "tests/test_orchestrate_poll_process.py", "status": "modified",
				"patch": _patch_adding("test_standalone_full_history_recheck_labeled_issue_keeps_clarification_10343")},
			{"filename": "scripts/orchestrate_poll_process.sh", "status": "modified", "patch": "@@ -1 +1 @@\n-a\n+b"},
			{"filename": "tests/fixtures/blob.bin", "status": "added"},
		]
	pr_jobs = pr_jobs if pr_jobs is not None else [
		_test_job("tests-system-python (10)", 11, "failure", ("System-Python test shard",)),
		_test_job("static-checks", 12, "success", ()),
		_test_job("lint", 13, "failure", ("Require every CI job to succeed",)), _job("final-ci-failed", 14, None, "in_progress")]
	pull = {"state": "open", "head": {"sha": SHA, "ref": "ai/issue-7", "repo": {"full_name": head_repo}},
		"base": {"ref": "main"}, "changed_files": len(files) if changed_files is None else changed_files}
	return {
		f"{repo}/pulls/7": {"body": pull},
		DELTA_FILES_KEY: {"body": files},
		f"{repo}/issues/7/comments": {"body": []},
		f"{repo}/{JOBS_KEY}": {"body": {"total_count": len(pr_jobs), "jobs": pr_jobs}},
		f"{repo}/check-runs/": {"body": [{"message": "Process completed with exit code 1.", "annotation_level": "failure"}]},
		f"{repo}/actions/jobs/11/logs": {"raw": _pytest_log(*pr_tests)},
	}


def _classify_delta_own(fake_gh, fixtures: dict, args: str | None = None):
	changed = fixtures[f"repos/{INFRA_REPO}/pulls/7"]["body"]["changed_files"]
	argv = args if args is not None else f"--repo {INFRA_REPO} --run-id 555 --pr 7 --changed-files {changed}"
	return fake_gh(f'python3 "{SCRIPTS}/ci_cancelled_rerun.py" classify-delta-own {argv}', fixtures)


def _files_read(calls: list[list[str]]) -> bool:
	return any("pulls/7/files" in arg for call in calls for arg in call)


def test_classify_delta_own_replays_pr_10807(fake_gh) -> None:
	result, calls = _classify_delta_own(fake_gh, _delta_fixtures())
	assert result.stdout.strip().splitlines()[-1] == "own_tests tests=1", result.stdout + result.stderr
	assert _files_read(calls)


@pytest.mark.parametrize("pr_tests, files", [
	# A test file the PR adds: every test in it is the PR's own.
	(("tests/test_new_feature.py::test_new_feature_works",),
		[{"filename": "tests/test_new_feature.py", "status": "added", "patch": "@@ -0,0 +1,2 @@\n+import os\n+X = 1"}]),
	# A parametrized id matches its `def`.
	(("tests/test_x.py::test_x[a]",),
		[{"filename": "tests/test_x.py", "status": "modified", "patch": _patch_adding("test_x")}]),
	# An async test defined on a `+` line.
	(("tests/test_x.py::TestY::test_async_case",),
		[{"filename": "tests/test_x.py", "status": "modified", "patch": "@@ -1 +1,2 @@\n x\n+\tasync def test_async_case(self):"}]),
])
def test_classify_delta_own_counts_added_and_changed_tests(fake_gh, pr_tests: tuple, files: list) -> None:
	result, _ = _classify_delta_own(fake_gh, _delta_fixtures(pr_tests=pr_tests, files=files))
	assert result.stdout.strip().splitlines()[-1] == "own_tests tests=1", result.stdout + result.stderr


FOREIGN_TEST = "tests/test_other.py::test_untouched_on_this_pr"
TOO_MANY_TESTS = tuple(f"tests/test_orchestrate_poll_process.py::test_case_{n}" for n in range(25))


@pytest.mark.parametrize("overrides, extra, args, expected", [
	({"pr_tests": (DELTA_OWN_TEST, FOREIGN_TEST)}, {}, None, "not_own reason=foreign_test name="),
	({"pr_jobs": [_test_job("tests-system-python (10)", 11, "failure", ("System-Python test shard",)),
		_test_job("orchestrate-poll (3)", 15, "cancelled", ()), _job("final-ci-failed", 14, None, "in_progress")]},
		{}, None, "not_own reason=non_test_failure"),
	({"files": [{"filename": "tests/test_orchestrate_poll_process.py", "status": "modified"}]}, {}, None,
		"not_own reason=patch_unavailable"),
	({}, {f"repos/{INFRA_REPO}/actions/jobs/11/logs": {"rc": 1}}, None, "not_own reason=log_unreadable"),
	({"pr_tests": TOO_MANY_TESTS, "files": [{"filename": "tests/test_orchestrate_poll_process.py", "status": "modified",
		"patch": _patch_adding(*(test.split("::")[1] for test in TOO_MANY_TESTS))}]}, {}, None, "not_own reason=tests_incomplete"),
	({"pr_tests": ()}, {}, None, "not_own reason=no_tests"),
	({"changed_files": 301}, {}, None, "not_own reason=too_many_files"),
	({"changed_files": 4}, {}, None, "not_own reason=files_unreadable"),
	({}, {DELTA_FILES_KEY: {"rc": 1}}, None, "not_own reason=files_unreadable"),
	({}, {f"repos/{INFRA_REPO}/{JOBS_KEY}": {"rc": 1}}, None, "not_own reason=jobs_unreadable"),
	({"pr_jobs": [_test_job("lint", 13, "failure", ("Require every CI job to succeed",)), _job("final-ci-failed", 14, None, "in_progress")]},
		{}, None, "not_own reason=failed_job_count"),
	({}, {}, f"--repo {INFRA_REPO} --run-id 555 --pr 7", "not_own reason=invalid_input"),
	({}, {}, "--repo ../x --run-id 555 --pr 7 --changed-files 1", "not_own reason=invalid_input"),
	({}, {}, f"--repo {INFRA_REPO} --run-id 555 --pr 7 --changed-files 1x", "not_own reason=invalid_input"),
])
def test_classify_delta_own_fails_open(fake_gh, overrides: dict, extra: dict, args: str | None, expected: str) -> None:
	fixtures = {**_delta_fixtures(**overrides), **extra}
	result, _ = _classify_delta_own(fake_gh, fixtures, args)
	last = result.stdout.strip().splitlines()[-1]
	assert last.startswith(expected), result.stdout + result.stderr
	assert result.returncode == 0
	if "foreign_test" in expected:
		assert re.fullmatch(r"not_own reason=foreign_test name=[A-Za-z0-9_:./\[\]-]{1,120}", last), last


def _delta_failed(fake_gh, fixtures: dict, env: dict | None = None):
	return _failed(fake_gh, fixtures, {**DELTA_ENV, **(env or {})})


def test_delta_run_failing_only_on_its_own_tests_is_handed_back_to_review(fake_gh) -> None:
	result, calls = _delta_failed(fake_gh, _delta_fixtures())
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=delta_own_tests_handback tests=1" in result.stdout, out
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=redispatched workflow=internal-review.yml" in result.stdout, out
	assert "REVIEW_FINAL_CI_DELTA_OWN" not in result.stdout
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1 and bodies[0].endswith(f"<!-- ai:final-ci-failed:v1 pr=7 head={SHA} -->"), out
	assert [call[2] for call in _dispatches(calls)] == ["internal-review.yml"]
	# The inherited-from-base check is skipped on this path (issue #10916 D4).
	assert not any("actions/workflows/ci.yml/runs" in arg for call in calls for arg in call)


def test_delta_run_with_a_foreign_failing_test_dispatches_the_full_suite(fake_gh) -> None:
	result, calls = _delta_failed(fake_gh, _delta_fixtures(pr_tests=(DELTA_OWN_TEST, FOREIGN_TEST)))
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_DELTA_OWN pr=7 head={SHA} outcome=full_run reason=foreign_test" in result.stdout, out
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=full_suite_dispatched workflow=ci.yml" in result.stdout, out
	assert "delta_own_tests_handback" not in result.stdout
	assert "name=" not in result.stdout
	assert _posted_bodies(calls) == []
	assert [call[2] for call in _dispatches(calls)] == ["ci.yml"]


@pytest.mark.parametrize("switch", ["false", "FALSE"])
def test_delta_own_test_handback_switch_off_dispatches_the_full_suite(fake_gh, switch: str) -> None:
	result, calls = _delta_failed(fake_gh, _delta_fixtures(), {"FINAL_CI_DELTA_OWN_TEST_HANDBACK_ENABLED": switch})
	assert f"REVIEW_FINAL_CI_DELTA_OWN pr=7 head={SHA} outcome=full_run reason=disabled" in result.stdout, result.stdout + result.stderr
	assert "outcome=full_suite_dispatched workflow=ci.yml" in result.stdout
	assert _posted_bodies(calls) == [] and not _files_read(calls)


def test_delta_own_test_handback_invalid_switch_warns_and_keeps_the_full_run(fake_gh) -> None:
	result, calls = _delta_failed(fake_gh, _delta_fixtures(), {"FINAL_CI_DELTA_OWN_TEST_HANDBACK_ENABLED": "maybe"})
	assert "::warning::FINAL_CI_DELTA_OWN_TEST_HANDBACK_ENABLED has an unrecognised value" in result.stderr
	assert "maybe" not in result.stdout + result.stderr
	assert "outcome=full_run reason=disabled" in result.stdout
	assert "outcome=full_suite_dispatched" in result.stdout and not _files_read(calls)


@pytest.mark.parametrize("fixtures, env, reason", [
	(_delta_fixtures(head_repo="fork/r"), {}, "fork_head"),
	(_delta_fixtures(), {"FINAL_CI_FAILED_RUN_ID": "x"}, "invalid_input"),
	({**_delta_fixtures(), f"repos/{INFRA_REPO}/pulls/7": {"body": INHERITED_PR}}, {}, "pull_unreadable"),
])
def test_delta_own_test_handback_guards_keep_the_full_run(fake_gh, fixtures: dict, env: dict, reason: str) -> None:
	result, calls = _delta_failed(fake_gh, fixtures, env)
	assert f"REVIEW_FINAL_CI_DELTA_OWN pr=7 head={SHA} outcome=full_run reason={reason}" in result.stdout, result.stdout + result.stderr
	assert "outcome=full_suite_dispatch" in result.stdout
	assert _posted_bodies(calls) == [] and not _files_read(calls)


def test_sync_quick_run_never_runs_the_delta_own_classifier(fake_gh) -> None:
	env = {**DELTA_ENV}
	env.pop("FINAL_CI_FAILED_PR_DELTA")
	result, calls = _delta_failed(fake_gh, _delta_fixtures(), {"FINAL_CI_FAILED_PR_DELTA": "false", **env})
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=full_suite_dispatched workflow=ci.yml" in result.stdout, result.stdout + result.stderr
	assert "REVIEW_FINAL_CI_DELTA_OWN" not in result.stdout
	assert not _files_read(calls) and not any(JOBS_KEY in arg for call in calls for arg in call)
	assert _posted_bodies(calls) == []


def test_ci_workflow_passes_the_delta_own_switches() -> None:
	text = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
	job = text[text.index("\n  final-ci-failed:\n"):]
	for line in (
		"FINAL_CI_FAILED_SYNC_QUICK: ${{ inputs.sync_quick == 'true' || inputs.pr_delta == 'true' }}",
		"FINAL_CI_FAILED_PR_DELTA: ${{ inputs.pr_delta == 'true' && inputs.sync_quick != 'true' }}",
		"FINAL_CI_DELTA_OWN_TEST_HANDBACK_ENABLED: ${{ vars.FINAL_CI_DELTA_OWN_TEST_HANDBACK_ENABLED || 'true' }}",
	):
		assert line in job, line


DELTA_LOGS_KEY = f"repos/{INFRA_REPO}/actions/jobs/11/logs"
DELTA_OWN_NAME = DELTA_OWN_TEST.split("::")[1]


@pytest.mark.parametrize("overrides, extra, expected", [
	# A job that failed in a non-test step names no test: a non-test failure, the full run stays.
	({"pr_jobs": [_test_job("static-checks", 11, "failure", ("Run ruff",)), _job("final-ci-failed", 14, None, "in_progress")]},
		{DELTA_LOGS_KEY: {"raw": "2026-12-02T00:00:01.0000000Z ruff: 3 errors found\n##[error]Process completed with exit code 1.\n"}},
		"not_own reason=non_test_failure"),
	# The delta job's selection step runs no tests: a failed selection is a non-test failure.
	({"pr_jobs": [_test_job("tests-main-delta", 11, "failure", ("Select the delta tests",)), _job("final-ci-failed", 14, None, "in_progress")]},
		{DELTA_LOGS_KEY: {"raw": "2026-12-02T00:00:01.0000000Z ##[error]Process completed with exit code 1.\n"}},
		"not_own reason=non_test_failure"),
	# pytest crashed or was interrupted after naming an owned test.
	({}, {DELTA_LOGS_KEY: {"raw": _pytest_log(DELTA_OWN_TEST)
		+ "2026-12-02T00:00:04.0000000Z INTERNALERROR> Traceback (most recent call last):\n"}},
		"not_own reason=tests_incomplete"),
	({}, {DELTA_LOGS_KEY: {"raw": _pytest_log(DELTA_OWN_TEST)
		+ "2026-12-02T00:00:04.0000000Z !!!!!!!!!! Interrupted: KeyboardInterrupt !!!!!!!!!!\n"}},
		"not_own reason=tests_incomplete"),
	# A foreign pytest fixture ERROR next to an owned FAILED test.
	({}, {DELTA_LOGS_KEY: {"raw": _pytest_log(DELTA_OWN_TEST)
		+ "2026-12-02T00:00:04.0000000Z ERROR tests/test_other.py::test_fixture_case - RuntimeError: boom\n"}},
		"not_own reason=tests_incomplete"),
	# A foreign collection error.
	({}, {DELTA_LOGS_KEY: {"raw": _pytest_log(DELTA_OWN_TEST) + "2026-12-02T00:00:04.0000000Z ERROR collecting tests/test_other.py\n"}},
		"not_own reason=tests_incomplete"),
	# A pytest summary that counts errors.
	({}, {DELTA_LOGS_KEY: {"raw": _pytest_log(DELTA_OWN_TEST) + "2026-12-02T00:00:05.0000000Z 1 failed, 40 passed, 1 error in 9.12s\n"}},
		"not_own reason=tests_incomplete"),
	# The delta runner also ran shell tests, whose failures name no test.
	({}, {DELTA_LOGS_KEY: {"raw": "2026-12-02T00:00:00.0000000Z CI_MAIN_DELTA mode=run_tests outcome=start reason=selected"
		" script=0 pytest=3 shell=1 job_elapsed=10 window=600\n" + _pytest_log(DELTA_OWN_TEST)}},
		"not_own reason=tests_incomplete"),
	# A same-named test in a file the PR does not touch is not the PR's own.
	({"pr_tests": (f"tests/test_untouched.py::{DELTA_OWN_NAME}",)}, {}, "not_own reason=foreign_test name="),
])
def test_classify_delta_own_unexplained_failures_keep_the_full_run(fake_gh, overrides: dict, extra: dict, expected: str) -> None:
	result, _ = _classify_delta_own(fake_gh, {**_delta_fixtures(**overrides), **extra})
	assert result.stdout.strip().splitlines()[-1].startswith(expected), result.stdout + result.stderr
	assert result.returncode == 0


def test_classify_delta_own_accepts_a_pure_pytest_delta_log(fake_gh) -> None:
	raw = ("2026-12-02T00:00:00.0000000Z CI_MAIN_DELTA mode=run_tests outcome=start reason=selected"
		" script=0 pytest=3 shell=0 job_elapsed=10 window=600\n" + _pytest_log(DELTA_OWN_TEST)
		+ "2026-12-02T00:00:05.0000000Z 1 failed, 40 passed in 9.12s\n")
	result, _ = _classify_delta_own(fake_gh, {**_delta_fixtures(), DELTA_LOGS_KEY: {"raw": raw}})
	assert result.stdout.strip().splitlines()[-1] == "own_tests tests=1", result.stdout + result.stderr


def test_delta_own_handback_marker_names_the_delta_run_and_skips_the_infra_check(fake_gh) -> None:
	result, calls = _delta_failed(fake_gh, _delta_fixtures())
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1 and "only on tests this PR adds or changes" in bodies[0], result.stdout + result.stderr
	assert "CI runs the full suite once" not in bodies[0]
	# One jobs read (the delta classifier); the infra classifier does not run.
	assert sum(1 for call in calls for arg in call if JOBS_KEY in arg) == 1


@pytest.mark.parametrize("extra, outcome", [
	({f"repos/{INFRA_REPO}/issues/7/comments?per_page=100": {"rc": 1}}, "read_failed"),
	({f"repos/{INFRA_REPO}/issues/7/comments": {"rc": 1}, f"repos/{INFRA_REPO}/issues/7/comments?per_page=100": {"body": []}},
		"marker_failed"),
])
def test_delta_own_handback_that_cannot_post_its_marker_dispatches_the_full_run(fake_gh, extra: dict, outcome: str) -> None:
	result, calls = _delta_failed(fake_gh, {**_delta_fixtures(), **extra})
	out = result.stdout + result.stderr
	assert "outcome=delta_own_tests_handback tests=1" in result.stdout, out
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome={outcome}" in result.stdout, out
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=full_suite_dispatched workflow=ci.yml" in result.stdout, out
	assert [call[2] for call in _dispatches(calls)] == ["ci.yml"]


# --- delta run failing on a test the base passes (issue #10925) ---------------


def _rerun_module():
	import importlib.util
	spec = importlib.util.spec_from_file_location("_ci_cancelled_rerun_10925", SCRIPTS / "ci_cancelled_rerun.py")
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


FOREIGN_BASE_RUN = 910
FOREIGN_BASE_RUNS = [
	{"id": 905, "event": "push", "head_branch": "main", "conclusion": "success", "created_at": "2026-12-01T20:00:00Z",
		"updated_at": "2026-12-01T20:40:00Z"},
	{"id": FOREIGN_BASE_RUN, "event": "schedule", "head_branch": "main", "conclusion": "success",
		"created_at": "2026-12-01T23:00:00Z", "updated_at": "2026-12-01T23:50:00Z"},
	{"id": 990, "event": "workflow_dispatch", "head_branch": "main", "conclusion": "success",
		"created_at": "2026-12-02T01:00:00Z", "updated_at": "2026-12-02T01:30:00Z"},
]
FOREIGN_BASE_LOG_KEY = f"repos/{INFRA_REPO}/actions/jobs/31/logs"
# A push run of main that ran only the delta selection (MAIN_PUSH_DELTA_CI_ENABLED):
# it proves nothing by its green result, so the base logs must name the test as passed.
FOREIGN_DELTA_PUSH_BASE_RUNS = [{**run, "event": "push"} if run["id"] == FOREIGN_BASE_RUN else run for run in FOREIGN_BASE_RUNS]
FOREIGN_TEST_2 = "tests/test_third.py::test_other_untouched_case"


def _pytest_pass_log(*passed: str) -> str:
	lines = ["2026-12-01T23:10:00.0000000Z collected 4000 items"]
	lines += [f"2026-12-01T23:10:01.0000000Z {test} PASSED [ 10%]" for test in passed]
	return "\n".join(lines) + "\n"


def _foreign_fixtures(*, pr_tests: tuple[str, ...] = (FOREIGN_TEST,), base_jobs: list | None = None,
		base_log: str | None = None, base_runs: list | None = None, delta_base: bool = False, **overrides) -> dict:
	fixtures = _delta_fixtures(pr_tests=pr_tests, **overrides)
	repo = f"repos/{INFRA_REPO}"
	pr_jobs = fixtures[f"{repo}/{JOBS_KEY}"]
	fixtures[f"{repo}/actions/runs/555/attempts/2/jobs"] = pr_jobs
	base_jobs = base_jobs if base_jobs is not None else [
		_test_job("tests-system-python (10)", 31, "success", ()), _test_job("static-checks", 32, "success", ()),
		_test_job("lint", 33, "success", ())]
	if delta_base:
		base_jobs = [*base_jobs, _test_job("tests-main-delta", 35, "success", ())]
		base_runs = FOREIGN_DELTA_PUSH_BASE_RUNS if base_runs is None else base_runs
	fixtures[f"{repo}/actions/workflows/ci.yml/runs"] = {"body": {"workflow_runs": FOREIGN_BASE_RUNS if base_runs is None else base_runs}}
	fixtures[f"{repo}/actions/runs/{FOREIGN_BASE_RUN}/jobs"] = {"body": {"total_count": len(base_jobs), "jobs": base_jobs}}
	fixtures[FOREIGN_BASE_LOG_KEY] = {"raw": base_log if base_log is not None else _pytest_pass_log(FOREIGN_TEST)}
	return fixtures


def _classify_delta_foreign(fake_gh, fixtures: dict, extra_args: str = "", args: str | None = None):
	changed = fixtures[f"repos/{INFRA_REPO}/pulls/7"]["body"]["changed_files"]
	argv = args if args is not None else f"--repo {INFRA_REPO} --run-id 555 --pr 7 --changed-files {changed} --base main {extra_args}"
	return fake_gh(f'python3 "{SCRIPTS}/ci_cancelled_rerun.py" classify-delta-foreign {argv}', fixtures)


def _count_calls(calls: list[list[str]], fragment: str) -> int:
	return sum(1 for call in calls if any(fragment in arg for arg in call))


@pytest.mark.parametrize("fixture_kwargs, extra, extra_args, args, expected", [
	# A green scheduled (full-suite) base run vouches for every test without a
	# log read: one re-run on attempt 1, a hand-back on attempt 2.
	({}, {}, "", None, f"rerun tests=1 base_run={FOREIGN_BASE_RUN}"),
	({}, {}, "--attempt 2", None, f"handback tests=1 base_run={FOREIGN_BASE_RUN}"),
	# A base run that is red overall keeps the full run (issue #10925).
	({"base_runs": [{**run, "conclusion": "failure"} for run in FOREIGN_BASE_RUNS]}, {}, "", None, "full_run reason=base_red"),
	# Delta push base: the logs must vouch. The matrix family vouches when no
	# ran base job has the exact name, also when the same-name job was skipped.
	({"base_jobs": [_test_job("tests-system-python (3)", 31, "success", ())], "delta_base": True}, {}, "", None,
		f"rerun tests=1 base_run={FOREIGN_BASE_RUN}"),
	({"base_jobs": [_test_job("tests-system-python (10)", 30, "skipped", ()), _test_job("tests-system-python (3)", 31, "success", ())],
		"delta_base": True}, {}, "", None, f"rerun tests=1 base_run={FOREIGN_BASE_RUN}"),
	# A delta push base whose `tests-main-delta` asked for the full suite
	# (full_required=true: every gated full-suite job ran) vouches like a full
	# run, with no log read, even though its `-q` logs name no passing test.
	({"base_jobs": [_test_job(f"{family} (1)", 50 + index, "success", ())
		for index, family in enumerate(_rerun_module().DELTA_FOREIGN_FULL_SUITE_JOB_FAMILIES)]
		+ [_test_job("tests-system-python (10)", 31, "success", ())],
		"delta_base": True, "base_log": _pytest_pass_log("tests/test_other.py::test_something_else")}, {}, "", None,
		f"rerun tests=1 base_run={FOREIGN_BASE_RUN}"),
	# A script-runner `PASS <name>` line vouches for a bare failing id.
	({"pr_tests": (), "delta_base": True, "base_log": "2026-12-01T23:10:00.0000000Z PASS test_untouched_on_this_pr\n"},
		{f"repos/{INFRA_REPO}/actions/jobs/11/logs": {"raw": "2026-12-02T00:00:03.0000000Z FAIL test_untouched_on_this_pr: boom\n"}},
		"", None, f"rerun tests=1 base_run={FOREIGN_BASE_RUN}"),
	# The base job failed, or the base log names the test as failing.
	({"base_jobs": [_test_job("tests-system-python (10)", 31, "failure", ("System-Python test shard",))]}, {}, "", None,
		"full_run reason=base_red_for_test"),
	({"base_log": _pytest_pass_log(FOREIGN_TEST) + _pytest_log(FOREIGN_TEST), "delta_base": True}, {}, "", None,
		"full_run reason=base_red_for_test"),
	# The base run has no such job, only a skipped one, or no pass line for the test.
	({"base_jobs": [_test_job("orchestrate-poll (1)", 31, "success", ())], "delta_base": True}, {}, "", None,
		"full_run reason=test_not_in_base"),
	({"base_jobs": [_test_job("tests-system-python (10)", 31, "skipped", ())]}, {}, "", None, "full_run reason=test_not_in_base"),
	({"base_log": _pytest_pass_log("tests/test_other.py::test_something_else"), "delta_base": True}, {}, "", None,
		"full_run reason=test_not_in_base"),
	# The same name passed only in another file does not vouch for a file-qualified id.
	({"base_log": _pytest_pass_log("tests/test_third.py::test_untouched_on_this_pr"), "delta_base": True}, {}, "", None,
		"full_run reason=test_not_in_base"),
	# Unreadable base log, no base run, a base without push CI.
	({"delta_base": True}, {FOREIGN_BASE_LOG_KEY: {"rc": 1}}, "", None, "full_run reason=log_unreadable"),
	({"base_runs": []}, {}, "", None, "full_run reason=base_missing"),
	({}, {f"repos/{INFRA_REPO}/actions/workflows/ci.yml/runs": {"rc": 1}}, "", None, "full_run reason=base_missing"),
	({}, {}, None, f"--repo {INFRA_REPO} --run-id 555 --pr 7 --changed-files 3 --base feature/x", "full_run reason=base_missing"),
	# The #10916 answers pass through unchanged.
	({"pr_tests": (DELTA_OWN_TEST,)}, {}, "", None, "own_tests tests=1"),
	({}, {f"repos/{INFRA_REPO}/actions/jobs/11/logs": {"raw": _pytest_log(FOREIGN_TEST) + "2026-12-02T00:00:04.0000000Z INTERNALERROR> x\n"}},
		"", None, "not_own reason=tests_incomplete"),
	# Bad arguments.
	({}, {}, None, f"--repo {INFRA_REPO} --run-id 555 --pr 7 --changed-files 3", "full_run reason=invalid_input"),
	({}, {}, None, f"--repo {INFRA_REPO} --run-id 555 --pr 7 --changed-files 3 --base -x", "full_run reason=invalid_input"),
	({}, {}, None, f"--repo {INFRA_REPO} --run-id 555 --pr 7 --changed-files 3 --base main --attempt 0", "full_run reason=invalid_input"),
])
def test_classify_delta_foreign_verdicts(fake_gh, fixture_kwargs: dict, extra: dict, extra_args: str | None,
		args: str | None, expected: str) -> None:
	fixtures = {**_foreign_fixtures(**fixture_kwargs), **extra}
	result, calls = _classify_delta_foreign(fake_gh, fixtures, extra_args or "", args)
	lines = result.stdout.strip().splitlines()
	assert lines and lines[-1] == expected, result.stdout + result.stderr
	assert len(lines) == 1 and result.returncode == 0
	# At most one base log read, never a write.
	assert _count_calls(calls, "/actions/jobs/31/logs") <= 1
	assert not any("POST" in call for call in calls)


@pytest.mark.parametrize("delta_base", [False, True])
def test_classify_delta_foreign_replays_pr_10833(fake_gh, delta_base: bool) -> None:
	# Run 47970165166 failed only in `orchestrate-poll (1)` on a pin test in a
	# file the PR does not change; main's own run passed that shard.
	name = "test_step_level_alert_level_declarations_are_pinned"
	pr_jobs = [_test_job("orchestrate-poll (1)", 11, "failure", ("Run orchestrate-poll tests",)),
		_test_job("static-checks", 12, "success", ()),
		_test_job("lint", 13, "failure", ("Require every CI job to succeed",)), _job("final-ci-failed", 14, None, "in_progress")]
	files = [{"filename": ".github/workflows/orchestrate_poll.yml", "status": "modified", "patch": "@@ -1 +1,2 @@\n x\n+  alert: y"},
		{"filename": "scripts/alert_step.sh", "status": "added", "patch": "@@ -0,0 +1 @@\n+echo hi"}]
	base_jobs = [_test_job("orchestrate-poll (1)", 41, "success", ()), _test_job("orchestrate-poll (2)", 42, "success", ()),
		_test_job("lint", 43, "success", ())]
	fixtures = _foreign_fixtures(pr_jobs=pr_jobs, files=files, base_jobs=base_jobs, delta_base=delta_base)
	fixtures[f"repos/{INFRA_REPO}/actions/jobs/11/logs"] = {"raw": "2026-12-08T02:20:00.0000000Z PASS test_alert_levels_known\n"
		f"2026-12-08T02:20:01.0000000Z FAIL {name}: orchestrate_poll.yml\n"}
	fixtures[f"repos/{INFRA_REPO}/actions/jobs/41/logs"] = {"raw": "2026-12-08T00:10:00.0000000Z PASS test_alert_levels_known\n"
		f"2026-12-08T00:10:01.0000000Z PASS {name}\n"}
	result, calls = _classify_delta_foreign(fake_gh, fixtures)
	assert result.stdout.strip() == f"rerun tests=1 base_run={FOREIGN_BASE_RUN}", result.stdout + result.stderr
	assert _count_calls(calls, "/actions/workflows/ci.yml/runs") == 1
	assert _count_calls(calls, f"/actions/runs/{FOREIGN_BASE_RUN}/jobs") == 1
	# A green scheduled full run vouches without a log read; a delta push base
	# needs the same shard's `PASS` line.
	assert _count_calls(calls, "/actions/jobs/41/logs") == (1 if delta_base else 0)
	assert _count_calls(calls, "/actions/jobs/42/logs") == 0
	# The run's own jobs and log are read once (classify-delta-own's reads are reused).
	assert _count_calls(calls, JOBS_KEY) == 1 and _count_calls(calls, "/actions/jobs/11/logs") == 1


def test_delta_foreign_rerun_defers_without_marker_or_dispatch(fake_gh) -> None:
	result, calls = _delta_failed(fake_gh, _foreign_fixtures())
	out = result.stdout + result.stderr
	notice = _rerun_module().DELTA_FOREIGN_RERUN_NOTICE.format(number=7)
	assert f"::notice::{notice}" in result.stdout.splitlines(), out
	assert (f"REVIEW_FINAL_CI_DELTA_FOREIGN pr=7 head={SHA} outcome=rerun base_run={FOREIGN_BASE_RUN} tests=1"
		in result.stdout), out
	assert (f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=delta_foreign_rerun_deferred base_run={FOREIGN_BASE_RUN} tests=1"
		in result.stdout), out
	assert "REVIEW_FINAL_CI_DELTA_OWN" not in result.stdout
	assert _posted_bodies(calls) == [] and _dispatches(calls) == []
	assert not any("comments" in arg for call in calls for arg in call)


def test_delta_foreign_rerun_is_never_deferred_twice(fake_gh) -> None:
	# Loop guard: attempt 2 answers `handback`, never `rerun`, so no second notice is written.
	result, calls = _delta_failed(fake_gh, _foreign_fixtures(), {"FINAL_CI_FAILED_RUN_ATTEMPT": "2"})
	assert "outcome=delta_foreign_rerun_deferred" not in result.stdout, result.stdout + result.stderr
	assert "::notice::The delta final CI run" not in result.stdout


def test_delta_foreign_attempt_two_hands_back(fake_gh) -> None:
	result, calls = _delta_failed(fake_gh, _foreign_fixtures(), {"FINAL_CI_FAILED_RUN_ATTEMPT": "2"})
	out = result.stdout + result.stderr
	assert (f"REVIEW_FINAL_CI_DELTA_FOREIGN pr=7 head={SHA} outcome=handback base_run={FOREIGN_BASE_RUN} tests=1"
		in result.stdout), out
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=delta_foreign_handback tests=1" in result.stdout, out
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=redispatched workflow=internal-review.yml" in result.stdout, out
	bodies = _posted_bodies(calls)
	assert len(bodies) == 1 and bodies[0].endswith(f"<!-- ai:final-ci-failed:v1 pr=7 head={SHA} -->"), out
	assert "failed again" in bodies[0] and "pass on the base branch" in bodies[0]
	assert [call[2] for call in _dispatches(calls)] == ["internal-review.yml"]
	assert "::notice::The delta final CI run" not in result.stdout
	# A hand-back that cannot post its marker dispatches the full run after all.
	failing = {**_foreign_fixtures(), f"repos/{INFRA_REPO}/issues/7/comments": {"rc": 1},
		f"repos/{INFRA_REPO}/issues/7/comments?per_page=100": {"body": []}}
	result, calls = _delta_failed(fake_gh, failing, {"FINAL_CI_FAILED_RUN_ATTEMPT": "2"})
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=marker_failed" in result.stdout, result.stdout + result.stderr
	assert [call[2] for call in _dispatches(calls)] == ["ci.yml"]


@pytest.mark.parametrize("fixture_kwargs, reason", [
	({"base_jobs": [_test_job("tests-system-python (10)", 31, "failure", ("System-Python test shard",))]}, "base_red_for_test"),
	({"base_log": _pytest_pass_log("tests/test_other.py::test_something_else"), "delta_base": True}, "test_not_in_base"),
	({"base_runs": []}, "base_missing"),
])
def test_delta_foreign_full_run_keeps_the_full_suite(fake_gh, fixture_kwargs: dict, reason: str) -> None:
	result, calls = _delta_failed(fake_gh, _foreign_fixtures(**fixture_kwargs))
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_DELTA_OWN pr=7 head={SHA} outcome=full_run reason=foreign_test" in result.stdout, out
	assert f"REVIEW_FINAL_CI_DELTA_FOREIGN pr=7 head={SHA} outcome=full_run reason={reason}" in result.stdout, out
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=full_suite_dispatched workflow=ci.yml" in result.stdout, out
	assert _posted_bodies(calls) == [] and [call[2] for call in _dispatches(calls)] == ["ci.yml"]


@pytest.mark.parametrize("switch", ["false", "maybe"])
def test_delta_foreign_switch_off_keeps_the_full_run_and_calls_classify_delta_own(fake_gh, switch: str) -> None:
	result, calls = _delta_failed(fake_gh, _foreign_fixtures(), {"FINAL_CI_DELTA_FOREIGN_RERUN_ENABLED": switch})
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_DELTA_OWN pr=7 head={SHA} outcome=full_run reason=foreign_test" in result.stdout, out
	assert f"REVIEW_FINAL_CI_DELTA_FOREIGN pr=7 head={SHA} outcome=full_run reason=disabled" in result.stdout, out
	assert "outcome=full_suite_dispatched workflow=ci.yml" in result.stdout
	# The base is never read with the switch off.
	assert _count_calls(calls, "/actions/workflows/ci.yml/runs") == 0
	if switch == "maybe":
		assert "::warning::FINAL_CI_DELTA_FOREIGN_RERUN_ENABLED has an unrecognised value" in result.stderr
		assert "maybe" not in out


def test_sync_quick_run_never_runs_the_delta_foreign_classifier(fake_gh) -> None:
	result, calls = _delta_failed(fake_gh, _foreign_fixtures(), {"FINAL_CI_FAILED_PR_DELTA": "false"})
	assert f"REVIEW_FINAL_CI_FAILED pr=7 head={SHA} outcome=full_suite_dispatched workflow=ci.yml" in result.stdout, result.stdout + result.stderr
	assert "REVIEW_FINAL_CI_DELTA_FOREIGN" not in result.stdout
	assert _count_calls(calls, "/actions/workflows/ci.yml/runs") == 0


def test_delta_foreign_notice_text_matches_the_classifier() -> None:
	text = (SCRIPTS / "review_final_ci_failed.sh").read_text(encoding="utf-8")
	expected = _rerun_module().DELTA_FOREIGN_RERUN_NOTICE.format(number="${PR_NUMBER}")
	assert f'echo "::notice::{expected}"' in text


def test_ci_workflow_passes_the_delta_foreign_switch() -> None:
	text = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
	job = text[text.index("\n  final-ci-failed:\n"):]
	assert "FINAL_CI_DELTA_FOREIGN_RERUN_ENABLED: ${{ vars.FINAL_CI_DELTA_FOREIGN_RERUN_ENABLED || 'true' }}" in job
	assert "FINAL_CI_FAILED_RUN_ATTEMPT: ${{ github.run_attempt }}" in job


ENSURE_RERUN_KEY = f"repos/{REPO}/actions/runs/555/rerun-failed-jobs"
ENSURE_RUN_KEY = f"repos/{REPO}/actions/runs/555"


def _ensure_delta_fixtures(*, run_attempt: object = 1, notice: bool = True, rerun: dict | None = None,
		run: dict | None = None) -> dict:
	delta_run = {"id": 555, "status": "completed", "conclusion": "failure", "display_title": "CI [pr:7] [delta]",
		"created_at": "2026-12-08T02:00:00Z"}
	if run_attempt is not None:
		delta_run["run_attempt"] = run_attempt
	jobs = [_job("orchestrate-poll (1)", 11), _job("lint", 13), _job("final-ci-failed", 14, "success")]
	message = _rerun_module().DELTA_FOREIGN_RERUN_NOTICE.format(number=7) if notice else "something else"
	return {
		RUNS_KEY: {"body": _runs(delta_run)},
		f"repos/{REPO}/{JOBS_KEY}": {"body": {"total_count": len(jobs), "jobs": jobs}},
		f"repos/{REPO}/check-runs/1014/annotations": {"body": [{"message": message, "annotation_level": "notice"}]},
		ENSURE_RERUN_KEY: rerun if rerun is not None else {"raw": "HTTP/2.0 201 Created\r\n\r\n"},
		ENSURE_RUN_KEY: {"body": run if run is not None else {"id": 555, "status": "completed", "run_attempt": 1}},
	}


def _posted_reruns(calls: list[list[str]]) -> int:
	return sum(1 for call in calls if "POST" in call and any("rerun-failed-jobs" in arg for arg in call))


def test_ensure_final_ci_reruns_a_noticed_delta_run(fake_gh) -> None:
	result, calls = _ensure(fake_gh, _ensure_delta_fixtures())
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI_DELTA_FOREIGN_RERUN pr=7 head={SHA} run=555 outcome=posted" in result.stdout, out
	assert f"REVIEW_FINAL_CI pr=7 head={SHA} outcome=exists reason=in_flight" in result.stdout, out
	assert "rc=0 outcome=exists" in result.stdout
	assert _dispatches(calls) == [] and _posted_reruns(calls) == 1

	# No notice: the full run is dispatched as before.
	result, calls = _ensure(fake_gh, _ensure_delta_fixtures(notice=False))
	assert f"REVIEW_FINAL_CI_DELTA_FOREIGN_RERUN pr=7 head={SHA} run=555 outcome=skip reason=no_notice" in result.stdout, result.stdout
	assert "outcome=dispatched reason=delta_failed" in result.stdout
	assert len(_dispatches(calls)) == 1 and _posted_reruns(calls) == 0

	# A refused POST while the run is running again: another caller re-ran it.
	result, calls = _ensure(fake_gh, _ensure_delta_fixtures(rerun={"rc": 1}, run={"status": "in_progress", "run_attempt": 2}))
	assert "outcome=in_flight" in result.stdout and "outcome=exists reason=in_flight" in result.stdout, result.stdout
	assert _dispatches(calls) == []

	# A refused POST on a finished run: the full run.
	result, calls = _ensure(fake_gh, _ensure_delta_fixtures(rerun={"rc": 1}))
	assert "outcome=skip reason=refused" in result.stdout, result.stdout
	assert len(_dispatches(calls)) == 1


@pytest.mark.parametrize("fixture_kwargs, env, reason", [
	({"run_attempt": 2}, {}, "not_attempt_one"),
	({"run_attempt": None}, {}, "attempt_unknown"),
	({}, {"FINAL_CI_DELTA_FOREIGN_RERUN_ENABLED": "false"}, "disabled"),
])
def test_ensure_final_ci_delta_foreign_rerun_guards(fake_gh, fixture_kwargs: dict, env: dict, reason: str) -> None:
	result, calls = _ensure(fake_gh, _ensure_delta_fixtures(**fixture_kwargs), env=env)
	assert f"REVIEW_FINAL_CI_DELTA_FOREIGN_RERUN pr=7 head={SHA} " in result.stdout, result.stdout + result.stderr
	assert f"outcome=skip reason={reason}" in result.stdout
	assert "outcome=dispatched reason=delta_failed" in result.stdout
	# No jobs, annotations or re-run call on a guarded path.
	assert _count_calls(calls, JOBS_KEY) == 0 and _count_calls(calls, "annotations") == 0 and _posted_reruns(calls) == 0


def test_final_ci_state_sees_a_rerunning_delta_run_as_in_flight(fake_gh) -> None:
	run = {"status": "in_progress", "conclusion": None, "display_title": "CI [pr:7] [delta]", "run_attempt": 2}
	result, _ = fake_gh(HELPER_PRELUDE + f'review_sweep_final_ci_state {REPO} {SHA} ci.yml', {RUNS_KEY: {"body": _runs(run)}})
	assert result.stdout.strip() == "in_flight", result.stdout + result.stderr
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": _runs(run)}})
	assert f"REVIEW_FINAL_CI pr=7 head={SHA} outcome=exists reason=in_flight" in result.stdout
	assert _dispatches(calls) == [] and "REVIEW_FINAL_CI_DELTA_FOREIGN_RERUN" not in result.stdout


def test_classify_delta_foreign_attempt_two_on_new_tests_keeps_the_full_run(fake_gh) -> None:
	# Attempt 2 must fail again on tests that failed on attempt 1; a new failing
	# test (here attempt 2's job 21 names another test) keeps the full run.
	fixtures = _foreign_fixtures(pr_tests=(FOREIGN_TEST_2,))
	fixtures[f"repos/{INFRA_REPO}/actions/runs/555/attempts/2/jobs"] = {"body": {"total_count": 2, "jobs": [
		_test_job("tests-system-python (10)", 21, "failure", ("System-Python test shard",)),
		_test_job("lint", 23, "failure", ("Require every CI job to succeed",))]}}
	fixtures[f"repos/{INFRA_REPO}/actions/jobs/21/logs"] = {"raw": _pytest_log(FOREIGN_TEST)}
	result, calls = _classify_delta_foreign(fake_gh, fixtures, "--attempt 2")
	assert result.stdout.strip() == "full_run reason=tests_changed", result.stdout + result.stderr
	assert _count_calls(calls, "/actions/jobs/11/logs") == 1 and not any("POST" in call for call in calls)
	# The same test on both attempts hands back.
	fixtures[f"repos/{INFRA_REPO}/actions/jobs/11/logs"] = {"raw": _pytest_log(FOREIGN_TEST)}
	result, _ = _classify_delta_foreign(fake_gh, fixtures, "--attempt 2")
	assert result.stdout.strip() == f"handback tests=1 base_run={FOREIGN_BASE_RUN}", result.stdout + result.stderr


def test_delta_foreign_rerun_helper_acts_only_on_a_failed_delta_decision(fake_gh) -> None:
	# The shared helper (also called by the merge-lease eligibility check) makes
	# no call and logs nothing unless the listing's decision is `dispatch delta_failed`.
	runs = _runs({"id": 555, "status": "completed", "conclusion": "success", "display_title": "CI [pr:7] [delta]"})
	script = LIB_PRELUDE + f"""_pr_final_ci_delta_foreign_rerun "{REPO}" 7 "{SHA}" '{json.dumps(runs)}' ci.yml; echo "rc=$?" """
	result, calls = fake_gh(script, {})
	assert result.stdout.strip().splitlines()[-1] == "rc=2", result.stdout + result.stderr
	assert calls == [] and "REVIEW_FINAL_CI_DELTA_FOREIGN_RERUN" not in result.stdout
	fixtures = _ensure_delta_fixtures()
	runs = fixtures[RUNS_KEY]["body"]
	script = LIB_PRELUDE + f"""_pr_final_ci_delta_foreign_rerun "{REPO}" 7 "{SHA}" '{json.dumps(runs)}' ci.yml; echo "rc=$?" """
	result, calls = fake_gh(script, fixtures)
	assert f"REVIEW_FINAL_CI_DELTA_FOREIGN_RERUN pr=7 head={SHA} run=555 outcome=posted" in result.stdout, result.stdout + result.stderr
	assert result.stdout.strip().splitlines()[-1] == "rc=0" and _posted_reruns(calls) == 1
	# A refused POST on a finished run is a skip with a warning.
	fixtures = _ensure_delta_fixtures(rerun={"rc": 1})
	result, _ = fake_gh(script, fixtures)
	assert "outcome=skip reason=refused" in result.stdout and "::warning::The deferred re-run" in result.stdout, result.stdout
	assert result.stdout.strip().splitlines()[-1] == "rc=1"


def test_merge_lease_eligibility_sends_the_deferred_rerun_before_revoking() -> None:
	text = (SCRIPTS / "pr_checks_lib.sh").read_text(encoding="utf-8")
	body = text[text.index("\n_merge_lease_pr_eligible()\n"):]
	body = body[:body.index("\n}\n")]
	call = body.index('_pr_final_ci_delta_foreign_rerun "${elig_repo}" "${elig_pr}" "${elig_head}" "${PR_CHECKS_RUNS_RAW_JSON}"')
	assert call < body.index('MERGE_LEASE_INELIGIBLE_REASON="final_ci_failed"')


def test_delta_foreign_full_suite_families_match_the_gated_ci_jobs() -> None:
	# Issue #10925: the families whose all-ran shape marks a full_required base
	# run are exactly the jobs ci.yml gates on tests-main-delta's full_required.
	import re as _re
	text = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
	gated: list[str] = []
	job = ""
	for line in text.split("\n"):
		found = _re.match(r"^  ([A-Za-z0-9_-]+):$", line)
		if found:
			job = found.group(1)
		elif line.startswith("    if:") and "needs.tests-main-delta.outputs.full_required == 'true'" in line:
			gated.append(job)
	assert sorted(gated) == sorted(_rerun_module().DELTA_FOREIGN_FULL_SUITE_JOB_FAMILIES)


# ---------------------------------------------------------------------------
# Issue #11092: the review-blocked judge's merge wait never got final CI.
# The wait passes its all-workflows runs listing as `PR_FINAL_CI_RUNS_JSON=...
# _pr_ensure_final_ci`; bash exports that prefix to every program the helper
# starts, and a listing over Linux's 128 KiB per-string limit made every jq
# and gh fail (E2BIG): `read_failed`, then `head_ref_unavailable`.


def _big_listing(tmp_path: Path) -> Path:
	pad = "x" * 2500
	runs = [{"path": ".github/workflows/internal-review.yml", "head_sha": SHA, "status": "completed",
		"conclusion": "success", "display_title": f"review {n}", "padding": pad} for n in range(100)]
	listing = tmp_path / "listing.json"
	listing.write_text(json.dumps({"workflow_runs": runs}), encoding="utf-8")
	assert listing.stat().st_size > 200_000
	return listing


def test_large_caller_listing_no_longer_breaks_the_helper(fake_gh, tmp_path: Path) -> None:
	listing = _big_listing(tmp_path)
	# The value is set inside the script: an environment string this large
	# could not even start bash.
	script = LIB_PRELUDE + (f'big="$(cat "{listing}")"\n'
		f'PR_FINAL_CI_RUNS_JSON="${{big}}" PR_FINAL_CI_WIRING_SKIP=true _pr_ensure_final_ci "{REPO}" 7 "{SHA}" ""\n'
		'echo "rc=$? outcome=${PR_FINAL_CI_OUTCOME}"')
	fixtures = {f"repos/{REPO}/pulls/7": {"body": {"head": {"ref": "ai/issue-7", "repo": {"full_name": REPO}}}}}
	result, calls = fake_gh(script, fixtures, {"REVIEW_FINAL_CI_WORKFLOW": "ci.yml"})
	out = result.stdout + result.stderr
	assert "outcome=read_failed" not in out, out
	assert "head_ref_unavailable" not in out, out
	assert "outcome=dispatched reason=no_run" in result.stdout, out
	assert [d[6] for d in _dispatches(calls)] == ["ai/issue-7"]
	# The caller's listing was used: no ci.yml runs read.
	assert not any("actions/workflows/ci.yml/runs" in " ".join(call) for call in calls)


@pytest.mark.parametrize("fixture, env, expected", [
	({RUNS_KEY: {"rc": 1}}, {}, "detail=runs_json_empty source=own_read bytes=0"),
	({RUNS_KEY: {"raw": "not json"}}, {}, "detail=runs_json_unparseable source=own_read bytes=8"),
	({}, {"PR_FINAL_CI_RUNS_JSON": '{"x":1}'}, "detail=runs_json_unparseable source=caller_listing bytes=7"),
])
def test_read_failure_names_the_failed_read(fake_gh, fixture: dict, env: dict, expected: str) -> None:
	result, calls = _ensure(fake_gh, fixture, env={"PR_FINAL_CI_WIRING_SKIP": "true", **env})
	assert f"REVIEW_FINAL_CI pr=7 head={SHA} outcome=read_failed action=dispatch {expected}" in result.stdout, result.stdout
	assert len(_dispatches(calls)) == 1


def _pull_reads(calls: list[list[str]]) -> int:
	return sum(1 for call in calls if call[:1] == ["api"] and f"repos/{REPO}/pulls/7" in call)


def test_failed_pr_read_is_retried_once_then_uses_the_caller_fallback(fake_gh) -> None:
	fixtures = {RUNS_KEY: {"body": {"workflow_runs": []}}, f"repos/{REPO}/pulls/7": {"rc": 1}}
	result, calls = _ensure(fake_gh, fixtures, ref="",
		env={"PR_FINAL_CI_WIRING_SKIP": "true", "PR_FINAL_CI_HEAD_REF_FALLBACK": "ai/issue-1"})
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI pr=7 head={SHA} outcome=ref_fallback source=caller detail=pr_read_empty" in result.stdout, out
	assert "outcome=dispatched" in result.stdout, out
	assert [d[6] for d in _dispatches(calls)] == ["ai/issue-1"]
	# The first read plus exactly one retry.
	assert _pull_reads(calls) == 2


def test_same_repo_pr_read_without_a_head_ref_uses_the_caller_fallback(fake_gh) -> None:
	fixtures = {RUNS_KEY: {"body": {"workflow_runs": []}},
		f"repos/{REPO}/pulls/7": {"body": {"head": {"repo": {"full_name": REPO}}}}}
	result, calls = _ensure(fake_gh, fixtures, ref="",
		env={"PR_FINAL_CI_WIRING_SKIP": "true", "PR_FINAL_CI_HEAD_REF_FALLBACK": "ai/issue-1"})
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI pr=7 head={SHA} outcome=ref_fallback source=caller detail=head_ref_missing" in result.stdout, out
	assert [d[6] for d in _dispatches(calls)] == ["ai/issue-1"]
	assert _pull_reads(calls) == 2


def test_a_successful_pr_read_makes_no_retry(fake_gh) -> None:
	fixtures = {RUNS_KEY: {"body": {"workflow_runs": []}},
		f"repos/{REPO}/pulls/7": {"body": {"head": {"ref": "claude/x", "repo": {"full_name": REPO}}}}}
	result, calls = _ensure(fake_gh, fixtures, ref="",
		env={"PR_FINAL_CI_WIRING_SKIP": "true", "PR_FINAL_CI_HEAD_REF_FALLBACK": "ai/issue-1"})
	assert "outcome=ref_fallback" not in result.stdout
	assert [d[6] for d in _dispatches(calls)] == ["claude/x"]
	assert _pull_reads(calls) == 1


@pytest.mark.parametrize("fallback, pulls, detail", [
	("", {"rc": 1}, "pr_read_empty"),
	("--upload-pack=x", {"rc": 1}, "pr_read_empty"),
	("a/../b", {"raw": "garbage"}, "pr_read_unparseable"),
	("", {"body": {"head": {}}}, "head_ref_missing"),
])
def test_unusable_fallback_ends_head_ref_unavailable_with_the_detail(fake_gh, fallback: str, pulls: dict, detail: str) -> None:
	fixtures = {RUNS_KEY: {"body": {"workflow_runs": []}}, f"repos/{REPO}/pulls/7": pulls}
	result, calls = _ensure(fake_gh, fixtures, ref="",
		env={"PR_FINAL_CI_WIRING_SKIP": "true", "PR_FINAL_CI_HEAD_REF_FALLBACK": fallback})
	assert f"outcome=dispatch_failed reason=head_ref_unavailable detail={detail}" in result.stdout, result.stdout
	assert "outcome=ref_fallback" not in result.stdout
	assert _dispatches(calls) == []
	# A read with no object or no head ref is retried exactly once.
	assert _pull_reads(calls) == 2


def test_fallback_never_overrides_a_fork_head(fake_gh) -> None:
	fixtures = {RUNS_KEY: {"body": {"workflow_runs": []}},
		f"repos/{REPO}/pulls/7": {"body": {"head": {"repo": {"full_name": "someone/fork"}}}}}
	result, calls = _ensure(fake_gh, fixtures, ref="", env={"PR_FINAL_CI_HEAD_REF_FALLBACK": "ai/issue-1"})
	assert "outcome=dispatch_failed reason=fork_head" in result.stdout
	assert _dispatches(calls) == []
	# The reason is recorded so the judge does not mark a fork head as
	# waiting for final CI (rb_judge_mark_final_ci_wait).
	script = LIB_PRELUDE + f'_pr_ensure_final_ci "{REPO}" 7 "{SHA}" ""; echo "reason=${{PR_FINAL_CI_REASON}}"'
	result, _ = fake_gh(script, fixtures, {"REVIEW_FINAL_CI_WORKFLOW": "ci.yml"})
	assert "reason=fork_head" in result.stdout, result.stdout


def test_unsafe_caller_ref_names_the_detail(fake_gh) -> None:
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": {"workflow_runs": []}}}, ref="a/../b")
	assert "outcome=dispatch_failed reason=head_ref_unavailable detail=caller_ref_invalid" in result.stdout
	assert _dispatches(calls) == []


JUDGE_FINAL_CI_DESC = "Review-blocked judge decided merge; waiting for final CI"


def test_sweep_ensures_final_ci_for_a_judge_final_ci_wait_head(fake_gh, tmp_path: Path) -> None:
	shas = {n: f"{n:040x}" for n in range(1, 5)}
	snapshot = [
		# Judge decided merge and waits for final CI: ensured.
		{"number": 1, "head_ref": "ai/issue-1", "head_sha": shas[1], "head_gate_state": "absent",
			"judge_merge_pending_state": "success", "judge_merge_pending_reason": "final_ci"},
		# A lease-wait mark alone does not make the head approved here.
		{"number": 2, "head_ref": "ai/issue-2", "head_sha": shas[2], "head_gate_state": "pending",
			"judge_merge_pending_state": "success", "judge_merge_pending_reason": "lease"},
		# Unknown gate: the one status read sees the judge's final-CI mark.
		{"number": 3, "head_ref": "ai/issue-3", "head_sha": shas[3]},
		# Unknown gate, the mark says lease: not success.
		{"number": 4, "head_ref": "ai/issue-4", "head_sha": shas[4]},
	]
	fixtures = {
		f"repos/{REPO}/actions/workflows/ci.yml/runs?per_page=100": {"body": {"workflow_runs": []}},
		f"repos/{REPO}/commits/{shas[3]}/status": {"body": {"statuses": [
			{"context": "ai-review/head-gate", "state": "pending"},
			{"context": "ai-review/judge-merge-pending", "state": "success", "description": JUDGE_FINAL_CI_DESC}]}},
		f"repos/{REPO}/commits/{shas[4]}/status": {"body": {"statuses": [
			{"context": "ai-review/judge-merge-pending", "state": "success",
				"description": "Review-blocked judge decided merge; waiting for the merge lease"}]}},
		"/actions/workflows/ci.yml/runs?head_sha=": {"body": {"workflow_runs": []}},
	}
	result, calls = _sweep(fake_gh, tmp_path, snapshot, fixtures, {"PR_FINAL_CI_WIRING_SKIP": "true"})
	out = result.stdout + result.stderr
	assert "candidates=4 checked=3 gate_not_success=2 ensured=2" in result.stdout, out
	assert sorted(d[d.index("-f") + 1] for d in _dispatches(calls)) == ["pr_number=1", "pr_number=3"]


def test_sweep_retries_a_wiring_behind_hold_on_the_next_tick(fake_gh, tmp_path: Path) -> None:
	helpers = tmp_path / "helpers"
	helpers.mkdir()
	(helpers / "gh_helpers.sh").write_text(f'source "{SCRIPTS}/gh_helpers.sh"\n', encoding="utf-8")
	(helpers / "pr_checks_lib.sh").write_text(
		f'source "{SCRIPTS}/pr_checks_lib.sh"\n'
		'_pr_final_ci_wiring_enabled() { return 0; }\n'
		'_pr_final_ci_wiring_behind_update() { echo "WIRING_STUB pr=$1 head=$2"; PR_FINAL_CI_WIRING_OUTCOME=held; return 0; }\n',
		encoding="utf-8")
	snapshot = [{"number": 1, "head_ref": "ai/issue-1", "head_sha": SHA, "head_gate_state": "absent",
		"judge_merge_pending_state": "success", "judge_merge_pending_reason": "final_ci"}]
	fixtures = {
		f"repos/{REPO}/actions/workflows/ci.yml/runs?per_page=100": {"body": {"workflow_runs": []}},
		"/actions/workflows/ci.yml/runs?head_sha=": {"body": {"workflow_runs": []}},
		f"repos/{REPO}/pulls/1": {"body": {"base": {"ref": "main"}, "head": {"ref": "ai/issue-1", "repo": {"full_name": REPO}}}},
	}
	env = {"FINAL_CI_SWEEP_HELPERS_DIR": str(helpers), "FINAL_CI_SWEEP_BASE_SYNC_ENABLED": "false"}
	for _ in range(2):
		result, calls = _sweep(fake_gh, tmp_path, snapshot, fixtures, env)
		out = result.stdout + result.stderr
		assert f"WIRING_STUB pr=1 head={SHA}" in result.stdout, out
		assert f"REVIEW_FINAL_CI pr=1 head={SHA} outcome=deferred reason=ci_wiring_behind" in result.stdout, out
		assert _dispatches(calls) == []


# --- Self-hosted final CI (issue #11421) ---------------------------------------

SOURCE = "shubhodeep1/coding-workflows"
SOURCE_RUNS_KEY = f"repos/{SOURCE}/actions/workflows/ci.yml/runs?head_sha={SHA}"


def _ensure_source(fake_gh, head_repo: object, ref: str = "ai/issue-1", env: dict | None = None, pull_rc: int = 0, workflow: str = "ci.yml"):
	pull: dict = {"body": {"head": {"ref": "ai/issue-1", "repo": {"full_name": head_repo} if head_repo else None}}}
	if pull_rc:
		pull = {"rc": pull_rc}
	fixtures = {SOURCE_RUNS_KEY: {"body": {"workflow_runs": []}}, f"repos/{SOURCE}/pulls/7": pull}
	script = LIB_PRELUDE + f'_pr_ensure_final_ci "{SOURCE}" 7 "{SHA}" "{ref}"; echo "rc=$? outcome=${{PR_FINAL_CI_OUTCOME}}"'
	full_env = {"REVIEW_FINAL_CI_WORKFLOW": workflow, "GITHUB_REPOSITORY": SOURCE, "PR_FINAL_CI_WIRING_SKIP": "true", "CI_OVERFLOW_MINUTES": "0", **(env or {})}
	return fake_gh(script, fixtures, full_env)


def _overflow(fake_gh, tmp_path, body: str | None, minutes: str | None = "15"):
	url = "file:///nonexistent/ci-overflow"
	if body is not None:
		status = tmp_path / "ci-overflow.json"
		status.write_text(body, encoding="utf-8")
		url = status.as_uri()
	return _ensure_source(fake_gh, SOURCE, env={"CI_OVERFLOW_MINUTES": minutes, "RUNNER_SCALER_CI_OVERFLOW_URL": url})


def test_overflow_uses_droplets_only_when_the_hosted_wait_passes_the_threshold(fake_gh, tmp_path) -> None:
	result, calls = _overflow(fake_gh, tmp_path, '{"hosted_oldest_queued_seconds": 900, "age_seconds": 30}')
	assert "self_hosted=true" in _dispatches(calls)[0], result.stdout + result.stderr
	assert "overflow=droplets hosted_wait_s=900 threshold_min=15" in result.stdout
	result, calls = _overflow(fake_gh, tmp_path, '{"hosted_oldest_queued_seconds": 899, "age_seconds": 30}')
	assert "self_hosted=true" not in _dispatches(calls)[0]
	assert "overflow=hosted hosted_wait_s=899 threshold_min=15" in result.stdout
	result, calls = _overflow(fake_gh, tmp_path, '{"hosted_oldest_queued_seconds": 120, "age_seconds": 30}', minutes="2")
	assert "self_hosted=true" in _dispatches(calls)[0]


@pytest.mark.parametrize("body", [None, "not json", '{"hosted_oldest_queued_seconds": 5000, "age_seconds": 901}', '{"hosted_oldest_queued_seconds": 5000, "age_seconds": -1}', '{"age_seconds": 3}'])
def test_overflow_signal_unknown_or_stale_stays_hosted(fake_gh, tmp_path, body) -> None:
	result, calls = _overflow(fake_gh, tmp_path, body)
	assert len(_dispatches(calls)) == 1
	assert "self_hosted=true" not in _dispatches(calls)[0]
	assert "overflow=hosted reason=signal_unknown" in result.stdout


def test_overflow_minutes_zero_always_uses_droplets(fake_gh, tmp_path) -> None:
	result, calls = _overflow(fake_gh, tmp_path, None, minutes="0")
	assert "self_hosted=true" in _dispatches(calls)[0]
	assert "overflow=droplets reason=threshold_zero threshold_min=0" in result.stdout


@pytest.mark.parametrize("minutes", ["", None])
@pytest.mark.parametrize("wait", [0, 899])
def test_overflow_default_uses_droplets_straight_away(fake_gh, tmp_path, wait, minutes) -> None:
	result, calls = _overflow(fake_gh, tmp_path, f'{{"hosted_oldest_queued_seconds": {wait}, "age_seconds": 30}}', minutes=minutes)
	assert "self_hosted=true" in _dispatches(calls)[0], result.stdout + result.stderr
	assert f"overflow=droplets hosted_wait_s={wait} threshold_min=0" in result.stdout


@pytest.mark.parametrize("body", [None, "not json", '{"hosted_oldest_queued_seconds": 0, "age_seconds": 901}', '{"hosted_oldest_queued_seconds": 0, "age_seconds": -1}'])
def test_overflow_default_stays_hosted_without_a_fresh_scaler_reading(fake_gh, tmp_path, body) -> None:
	result, calls = _overflow(fake_gh, tmp_path, body, minutes="")
	assert len(_dispatches(calls)) == 1
	assert "self_hosted=true" not in _dispatches(calls)[0]
	assert "overflow=hosted reason=signal_unknown" in result.stdout


@pytest.mark.parametrize(("minutes", "threshold"), [("08", "8"), ("010", "10"), ("off", "15"), ("123456", "15")])
def test_overflow_minutes_parsed_as_base_ten(fake_gh, tmp_path, minutes, threshold) -> None:
	result, calls = _overflow(fake_gh, tmp_path, '{"hosted_oldest_queued_seconds": 1, "age_seconds": 30}', minutes=minutes)
	assert len(_dispatches(calls)) == 1, result.stdout + result.stderr
	assert f"overflow=hosted hosted_wait_s=1 threshold_min={threshold}" in result.stdout


def test_overflow_helper_missing_stays_hosted_and_logs(fake_gh, tmp_path) -> None:
	lib_dir = tmp_path / "lib"
	lib_dir.mkdir()
	(lib_dir / "pr_checks_lib.sh").write_text((Path(SCRIPTS) / "pr_checks_lib.sh").read_text(encoding="utf-8"), encoding="utf-8")
	script = LIB_PRELUDE.replace(f"{SCRIPTS}/pr_checks_lib.sh", f"{lib_dir}/pr_checks_lib.sh") + f'final_ci_self_hosted=true; _pr_final_ci_overflow 7 "{SHA}"; echo "self_hosted=${{final_ci_self_hosted}}"'
	result, _calls = fake_gh(script, {}, {"GITHUB_REPOSITORY": SOURCE})
	assert f"REVIEW_FINAL_CI pr=7 head={SHA} overflow=hosted reason=helper_missing" in result.stdout, result.stdout + result.stderr
	assert "self_hosted=false" in result.stdout


def test_same_repository_head_dispatches_self_hosted(fake_gh) -> None:
	for ref in ("ai/issue-1", ""):
		result, calls = _ensure_source(fake_gh, SOURCE, ref=ref)
		dispatches = _dispatches(calls)
		assert len(dispatches) == 1, result.stdout + result.stderr
		assert "self_hosted=true" in dispatches[0]
		assert "outcome=dispatched" in result.stdout and "self_hosted=true" in result.stdout


def test_sync_quick_and_full_arms_carry_self_hosted(fake_gh) -> None:
	result, calls = _ensure_source(fake_gh, SOURCE, env={"PR_FINAL_CI_SYNC_QUICK": "true"})
	assert "sync_quick=true" in _dispatches(calls)[0] and "self_hosted=true" in _dispatches(calls)[0]
	result, calls = _ensure_source(fake_gh, SOURCE, env={"FINAL_CI_DELTA_ENABLED": "false"})
	dispatch = _dispatches(calls)[0]
	assert "pr_delta=true" not in dispatch and "self_hosted=true" in dispatch, result.stdout


@pytest.mark.parametrize(("head_repo", "pull_rc"), [("someone/fork", 0), (None, 0), (SOURCE, 1)])
def test_fork_null_or_unread_head_stays_hosted(fake_gh, head_repo, pull_rc) -> None:
	result, calls = _ensure_source(fake_gh, head_repo, pull_rc=pull_rc)
	assert all("self_hosted=true" not in call for call in _dispatches(calls)), calls
	assert "self_hosted=true" not in result.stdout


def test_other_repository_or_workflow_never_passes_self_hosted(fake_gh) -> None:
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": {"workflow_runs": []}}})
	assert all("self_hosted=true" not in call for call in _dispatches(calls))
	result, calls = _ensure_source(fake_gh, SOURCE, workflow="other.yml")
	assert all("self_hosted=true" not in call for call in _dispatches(calls))


def test_unknown_self_hosted_input_is_retried_once_without_it(fake_gh) -> None:
	result, calls = _ensure_source(fake_gh, SOURCE, env={"FAKE_GH_SELF_HOSTED_UNKNOWN": "1"})
	dispatches = _dispatches(calls)
	assert len(dispatches) == 2
	assert "self_hosted=true" in dispatches[0] and "self_hosted=true" not in dispatches[1]
	assert "self_hosted=dropped reason=input_unknown" in result.stdout
	assert "rc=0 outcome=dispatched" in result.stdout
	assert "Unexpected inputs provided" not in result.stdout


def test_other_self_hosted_dispatch_failure_is_not_retried(fake_gh) -> None:
	result, calls = _ensure_source(fake_gh, SOURCE, env={"FAKE_GH_DISPATCH_RC": "1", "FINAL_CI_DELTA_ENABLED": "false"})
	assert len(_dispatches(calls)) == 1
	assert "rc=0 outcome=dispatch_failed" in result.stdout


def _failed_sync_quick_source(fake_gh, tmp_path, body: str | None, minutes: str = "15", env: dict | None = None):
	url = "file:///nonexistent/ci-overflow"
	if body is not None:
		status = tmp_path / "ci-overflow.json"
		status.write_text(body, encoding="utf-8")
		url = status.as_uri()
	fixtures = {f"repos/{SOURCE}/pulls/7": {"body": {"state": "open", "head": {"sha": SHA, "ref": "ai/issue-7", "repo": {"full_name": SOURCE}}}}, f"repos/{SOURCE}/issues/7/comments": {"body": []}}
	full_env = {"REPOSITORY": SOURCE, "PR_NUMBER": "7", "PR_HEAD_SHA": SHA, "FINAL_CI_FAILED_SYNC_QUICK": "true", "CI_OVERFLOW_MINUTES": minutes, "RUNNER_SCALER_CI_OVERFLOW_URL": url, **(env or {})}
	return fake_gh(f'bash "{SCRIPTS}/review_final_ci_failed.sh"', fixtures, full_env)


def test_failed_quick_run_full_suite_overflows_to_droplets_in_the_source_repository(fake_gh, tmp_path) -> None:
	result, calls = _failed_sync_quick_source(fake_gh, tmp_path, '{"hosted_oldest_queued_seconds": 2400, "age_seconds": 60}')
	assert _dispatches(calls) == [["workflow", "run", "ci.yml", "--repo", SOURCE, "--ref", "ai/issue-7", "-f", "pr_number=7", "-f", f"head_sha={SHA}", "-f", "self_hosted=true"]], result.stdout + result.stderr
	assert "REVIEW_FINAL_CI_FAILED pr=7 head=" in result.stdout and "overflow=droplets hosted_wait_s=2400" in result.stdout
	assert "outcome=full_suite_dispatched workflow=ci.yml self_hosted=true" in result.stdout


@pytest.mark.parametrize(("body", "minutes"), [('{"hosted_oldest_queued_seconds": 60, "age_seconds": 60}', "15"), (None, "15")])
def test_failed_quick_run_full_suite_stays_hosted_without_a_backlog(fake_gh, tmp_path, body, minutes) -> None:
	result, calls = _failed_sync_quick_source(fake_gh, tmp_path, body, minutes)
	assert _dispatches(calls) == [["workflow", "run", "ci.yml", "--repo", SOURCE, "--ref", "ai/issue-7", "-f", "pr_number=7", "-f", f"head_sha={SHA}"]], result.stdout + result.stderr
	assert "overflow=hosted" in result.stdout
	assert "outcome=full_suite_dispatched workflow=ci.yml" in result.stdout and "self_hosted=true" not in result.stdout


def test_failed_quick_run_full_suite_retries_without_an_unknown_self_hosted_input(fake_gh, tmp_path) -> None:
	result, calls = _failed_sync_quick_source(fake_gh, tmp_path, None, "0", {"FAKE_GH_SELF_HOSTED_UNKNOWN": "1"})
	dispatches = _dispatches(calls)
	assert len(dispatches) == 2 and "self_hosted=true" in dispatches[0] and "self_hosted=true" not in dispatches[1]
	assert "outcome=full_suite_dispatched workflow=ci.yml self_hosted=dropped" in result.stdout


# ---------------------------------------------------------------------------
# Issue #11616: the overflow helper is staged next to pr_checks_lib.sh on every
# load path, and CI_OVERFLOW_MINUTES reaches every step that dispatches final CI.

# Empty fallback, not '0': an empty value keeps the helper default (droplets on a
# fresh scaler reading), while an explicit 0 skips the reading (#12095).
CI_OVERFLOW_MINUTES_EXPR = "${{ vars.CI_OVERFLOW_MINUTES || '' }}"


def _load_workflow(name: str) -> dict:
	yaml = pytest.importorskip("yaml")
	return yaml.safe_load((REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))


def _run_staging_step(run_body: str, workdir: Path, helpers: list[str]) -> subprocess.CompletedProcess:
	src = workdir / ".codex-workflow-src" / "scripts"
	src.mkdir(parents=True)
	for helper in helpers:
		(src / helper).write_text("#!/usr/bin/env bash\n", encoding="utf-8")
	env = {**os.environ, "SCRIPT_REF": "stable"}
	return subprocess.run(["bash", "-c", run_body], cwd=workdir, env=env, capture_output=True, text=True, timeout=60)


def test_overflow_helper_staged_next_to_pr_checks_lib_on_every_load_path(tmp_path) -> None:
	review = _load_workflow("review_autofix.yml")
	checkouts = [
		step
		for job in review["jobs"].values()
		for step in job.get("steps") or []
		if step.get("name") == "Checkout merge-base freshness helper"
	]
	assert checkouts
	for step in checkouts:
		sparse = step["with"]["sparse-checkout"].split()
		assert "scripts/pr_checks_lib.sh" in sparse and "scripts/final_ci_overflow.sh" in sparse
	marker = "for helper in review_merge_train.sh label_helpers.sh pr_checks_lib.sh; do"
	for name in ("orchestrate_poll.yml", "cancel_on_pr_close.yml"):
		workflow = _load_workflow(name)
		steps = [
			step
			for job in workflow["jobs"].values()
			for step in job.get("steps") or []
			if marker in (step.get("run") or "")
		]
		assert len(steps) == 1, name
		run_body = steps[0]["run"]
		with_helper = tmp_path / name / "with"
		result = _run_staging_step(run_body, with_helper, ["gh_helpers.sh", "pr_checks_lib.sh", "final_ci_overflow.sh"])
		assert result.returncode == 0, result.stdout + result.stderr
		staged = with_helper / "scripts" / "final_ci_overflow.sh"
		assert staged.is_file() and staged.stat().st_mode & 0o111, name
		assert (with_helper / "scripts" / "pr_checks_lib.sh").is_file(), name
		# Best-effort: an older support ref without the helper still stages the rest.
		without_helper = tmp_path / name / "without"
		result = _run_staging_step(run_body, without_helper, ["gh_helpers.sh", "pr_checks_lib.sh"])
		assert result.returncode == 0, result.stdout + result.stderr
		assert (without_helper / "scripts" / "pr_checks_lib.sh").is_file()
		assert not (without_helper / "scripts" / "final_ci_overflow.sh").exists()


def test_ci_overflow_minutes_forwarded_to_every_final_ci_step() -> None:
	final_ci_keys = {"FINAL_CI_DELTA_ENABLED", "REVIEW_FINAL_CI_WORKFLOW"}
	checked = 0
	for path in sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")):
		workflow = _load_workflow(path.name)
		if not isinstance(workflow, dict):
			continue
		workflow_env = workflow.get("env") or {}
		for job_id, job in (workflow.get("jobs") or {}).items():
			if not isinstance(job, dict):
				continue
			job_env = {**workflow_env, **(job.get("env") or {})}
			scopes = [(f"{path.name}:{job_id}", job_env, set(workflow_env) | set(job.get("env") or {}))]
			for step in job.get("steps") or []:
				step_env = step.get("env") or {}
				scopes.append((f"{path.name}:{job_id}:{step.get('name')}", {**job_env, **step_env}, set(step_env)))
			for label, effective, own_keys in scopes:
				if final_ci_keys & own_keys:
					assert effective.get("CI_OVERFLOW_MINUTES") == CI_OVERFLOW_MINUTES_EXPR, label
					checked += 1
	assert checked >= 7
	ci = _load_workflow("ci.yml")
	hand_back = [
		step
		for job in ci["jobs"].values()
		for step in job.get("steps") or []
		if step.get("name") == "Send the PR back to review"
	]
	assert hand_back
	for step in hand_back:
		assert step["env"]["CI_OVERFLOW_MINUTES"] == CI_OVERFLOW_MINUTES_EXPR
	helper = (SCRIPTS / "final_ci_overflow.sh").read_text(encoding="utf-8")
	default = re.search(r"\$\{CI_OVERFLOW_MINUTES:-([0-9]+)\}", helper)
	assert default is not None and default.group(1) == "0"
	assert '[ -n "${CI_OVERFLOW_MINUTES:-}" ]' in helper
	assert CI_OVERFLOW_MINUTES_EXPR.endswith("|| '' }}")


# ---------------------------------------------------------------------------
# Issue #12275 (Refs #12239): the sweep uses the shared final-CI rule, and the
# merge-lease tick forces one final-CI dispatch per head for a finished run
# that never posted ci/final.


def _shared_decision(fake_gh, listing: dict, sha: str = SHA) -> str:
	script = LIB_PRELUDE + (f'printf \'%s\' "$LISTING" | jq -r --arg path .github/workflows/ci.yml --arg sha {sha} '
		'"${PR_FINAL_CI_JQ_DECISION_DEF}"\' _pr_final_ci_decision\'')
	result, _ = fake_gh(script, {}, {"LISTING": json.dumps(listing)})
	return result.stdout.strip().splitlines()[-1]


SWEEP_RULE_SHAPES = {
	"none": [],
	"in_progress": [{"status": "in_progress", "conclusion": None}],
	"success": [{"status": "completed", "conclusion": "success"}],
	"full_failure": [{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:1]"}],
	"delta_failure": [{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:1] [delta]"}],
	"sync_quick_failure": [{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:1] [sync-quick]"}],
	"cancelled_only": [{"status": "completed", "conclusion": "cancelled"}],
	"success_and_delta_failure": [{"status": "completed", "conclusion": "success"},
		{"status": "completed", "conclusion": "failure", "display_title": "CI [pr:1] [delta]"}],
}


@pytest.mark.parametrize("shape", sorted(SWEEP_RULE_SHAPES))
def test_sweep_covered_matches_the_shared_final_ci_rule(fake_gh, tmp_path: Path, shape: str) -> None:
	listing = _runs(*SWEEP_RULE_SHAPES[shape])
	decision = _shared_decision(fake_gh, listing)
	assert decision.startswith(("exists ", "dispatch ")), decision
	# A known non-success gate keeps the sweep from any further read.
	snapshot = [{"number": 1, "head_ref": "ai/issue-1", "head_sha": SHA, "head_gate_state": "failure"}]
	fixtures = {f"repos/{REPO}/actions/workflows/ci.yml/runs?per_page=100": {"body": listing}}
	result, calls = _sweep(fake_gh, tmp_path, snapshot, fixtures)
	expected = 0 if decision.startswith("exists ") else 1
	assert f"REVIEW_FINAL_CI_SWEEP outcome=done candidates={expected} " in result.stdout, (shape, decision, result.stdout + result.stderr)
	assert _dispatches(calls) == []


def test_sweep_still_covers_a_listing_run_without_a_path(fake_gh, tmp_path: Path) -> None:
	# The listing is the workflow's own, so a run with no `path` is still that
	# workflow's run (older API shapes, fixtures).
	listing = {"workflow_runs": [{"head_sha": SHA, "status": "completed", "conclusion": "success"}]}
	snapshot = [{"number": 1, "head_ref": "ai/issue-1", "head_sha": SHA, "head_gate_state": "success"}]
	fixtures = {f"repos/{REPO}/actions/workflows/ci.yml/runs?per_page=100": {"body": listing}}
	result, calls = _sweep(fake_gh, tmp_path, snapshot, fixtures)
	assert "REVIEW_FINAL_CI_SWEEP outcome=done candidates=0 " in result.stdout, result.stdout + result.stderr
	assert _dispatches(calls) == []


def test_sweep_lists_a_head_with_only_a_failed_delta_run(fake_gh, tmp_path: Path) -> None:
	listing = _runs({"status": "completed", "conclusion": "failure", "display_title": "CI [pr:1] [delta]"})
	snapshot = [{"number": 1, "head_ref": "ai/issue-1", "head_sha": SHA, "head_gate_state": "success"}]
	fixtures = {
		f"repos/{REPO}/actions/workflows/ci.yml/runs?per_page=100": {"body": listing},
		f"repos/{REPO}/actions/workflows/ci.yml/runs?head_sha={SHA}": {"body": listing},
	}
	result, calls = _sweep(fake_gh, tmp_path, snapshot, fixtures)
	out = result.stdout + result.stderr
	assert "REVIEW_FINAL_CI_SWEEP outcome=done candidates=1 checked=1 gate_not_success=0 ensured=1" in result.stdout, out
	assert f"REVIEW_FINAL_CI pr=1 head={SHA} outcome=dispatched reason=delta_failed workflow=ci.yml" in result.stdout, out
	assert _dispatches(calls) == [["workflow", "run", "ci.yml", "--repo", REPO, "--ref", "ai/issue-1", "-f", "pr_number=1", "-f", f"head_sha={SHA}"]]


def _failed_delta_sweep(fake_gh, tmp_path: Path, active_text: str, title: str = "CI [pr:1] [delta]", env: dict | None = None):
	listing = _runs({"status": "completed", "conclusion": "failure", "display_title": title})
	(tmp_path / "active-review-runs.txt").write_text(active_text, encoding="utf-8")
	snapshot = [{"number": 1, "head_ref": "ai/issue-1", "head_sha": SHA, "head_gate_state": "success"}]
	fixtures = {
		f"repos/{REPO}/actions/workflows/ci.yml/runs?per_page=100": {"body": listing},
		f"repos/{REPO}/actions/workflows/ci.yml/runs?head_sha={SHA}": {"body": listing},
	}
	return _sweep(fake_gh, tmp_path, snapshot, fixtures, env)


@pytest.mark.parametrize("active", ["internal-review.yml:pr:1 1", "internal-review.yml:ai/issue-1 2", "review_autofix.yml:pr:1 1"])
def test_sweep_waits_with_the_full_run_while_review_repairs_a_failed_delta_head(fake_gh, tmp_path: Path, active: str) -> None:
	# PR #12889, 2027-01-02: the hand-back's review was running when the sweep
	# dispatched a full run of the head that review was about to replace.
	result, calls = _failed_delta_sweep(fake_gh, tmp_path, active + "\n")
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI pr=1 head={SHA} outcome=deferred reason=delta_failed_review_in_flight" in result.stdout, out
	assert "REVIEW_FINAL_CI_SWEEP outcome=done candidates=1 checked=0 gate_not_success=0 ensured=0" in result.stdout, out
	assert _dispatches(calls) == []


@pytest.mark.parametrize("active_text,title,env", [
	("internal-review.yml:pr:2 1\n", "CI [pr:1] [delta]", None),
	("internal-review.yml:pr:1 0\n", "CI [pr:1] [delta]", None),
	("internal-review.yml:pr:1 1\nincomplete\n", "CI [pr:1] [delta]", None),
	("internal-review.yml:pr:1 1\n", "CI [pr:1] [delta]", {"FINAL_CI_SWEEP_ACTIVE_REVIEW_RUNS": "/nonexistent/active.txt"}),
	("internal-review.yml:pr:1 1\n", "CI [pr:1] [sync-quick]", None),
])
def test_sweep_keeps_the_full_run_without_a_known_review_of_a_failed_delta_head(fake_gh, tmp_path: Path, active_text: str, title: str, env: dict | None) -> None:
	result, calls = _failed_delta_sweep(fake_gh, tmp_path, active_text, title, env)
	assert "delta_failed_review_in_flight" not in result.stdout
	assert len(_dispatches(calls)) == 1, result.stdout + result.stderr


def _off_page_delta_sweep(fake_gh, tmp_path: Path, active_text: str, head_entry: dict):
	# The tick's 100-run page holds only another head's run; the failed delta
	# run of this head is found only by the head-SHA read.
	page = {"workflow_runs": [{"path": ".github/workflows/ci.yml", "head_sha": "b" * 40, "status": "completed", "conclusion": "success", "display_title": "CI [pr:9]"}]}
	(tmp_path / "active-review-runs.txt").write_text(active_text, encoding="utf-8")
	snapshot = [{"number": 1, "head_ref": "ai/issue-1", "head_sha": SHA, "head_gate_state": "success"}]
	fixtures = {
		f"repos/{REPO}/actions/workflows/ci.yml/runs?per_page=100": {"body": page},
		f"repos/{REPO}/actions/workflows/ci.yml/runs?head_sha={SHA}": head_entry,
	}
	return _sweep(fake_gh, tmp_path, snapshot, fixtures)


def _head_reads(calls: list[list[str]]) -> list[list[str]]:
	return [call for call in calls if call[:1] == ["api"] and any(f"runs?head_sha={SHA}" in a for a in call)]


def test_sweep_waits_when_the_failed_delta_run_is_off_the_listing_page(fake_gh, tmp_path: Path) -> None:
	head = {"body": _runs({"status": "completed", "conclusion": "failure", "display_title": "CI [pr:1] [delta]"})}
	result, calls = _off_page_delta_sweep(fake_gh, tmp_path, "internal-review.yml:pr:1 1\n", head)
	out = result.stdout + result.stderr
	assert f"REVIEW_FINAL_CI pr=1 head={SHA} outcome=deferred reason=delta_failed_review_in_flight" in result.stdout, out
	assert "REVIEW_FINAL_CI_SWEEP outcome=done candidates=1 checked=1 gate_not_success=0 ensured=0" in result.stdout, out
	assert _dispatches(calls) == [], out
	assert len(_head_reads(calls)) == 1, out


@pytest.mark.parametrize("active_text,head", [
	# No review in flight: the helper makes its own read and dispatches.
	("", {"body": _runs({"status": "completed", "conclusion": "failure", "display_title": "CI [pr:1] [delta]"})}),
	# Review in flight, but the head read shows a failed [sync-quick] run only:
	# the read is handed to the helper, so it is made once.
	("internal-review.yml:pr:1 1\n", {"body": _runs({"status": "completed", "conclusion": "failure", "display_title": "CI [pr:1] [sync-quick]"})}),
	# Review in flight, failed head read: fail open (full run kept).
	("internal-review.yml:pr:1 1\n", {"rc": 1}),
])
def test_sweep_keeps_the_full_run_off_the_listing_page_without_a_deferral(fake_gh, tmp_path: Path, active_text: str, head: dict) -> None:
	result, calls = _off_page_delta_sweep(fake_gh, tmp_path, active_text, head)
	out = result.stdout + result.stderr
	assert "delta_failed_review_in_flight" not in result.stdout, out
	assert len(_dispatches(calls)) == 1, out
	if "rc" not in head:
		assert len(_head_reads(calls)) == 1, out


@pytest.mark.parametrize("force", [None, "", "bogus", "UNPOSTED"])
@pytest.mark.parametrize("conclusion", ["success", "failure"])
def test_ensure_final_ci_force_reason_empty_or_unknown_keeps_exists(fake_gh, force: str | None, conclusion: str) -> None:
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": _runs({"status": "completed", "conclusion": conclusion})}},
		env={"PR_FINAL_CI_FORCE_REASON": force})
	assert "rc=0 outcome=exists" in result.stdout, result.stdout + result.stderr
	assert f"outcome=exists reason={conclusion}" in result.stdout
	assert _dispatches(calls) == []


def test_ensure_final_ci_force_reason_never_dispatches_over_a_run_in_flight(fake_gh) -> None:
	runs = _runs({"status": "completed", "conclusion": "success"}, {"status": "in_progress", "conclusion": None})
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": runs}}, env={"PR_FINAL_CI_FORCE_REASON": "unposted"})
	assert "outcome=exists reason=in_flight" in result.stdout, result.stdout + result.stderr
	assert _dispatches(calls) == []


@pytest.mark.parametrize("force,conclusion", [("unposted", "success"), ("unposted", "failure"), ("infra", "failure")])
def test_ensure_final_ci_force_reason_dispatches_the_full_suite(fake_gh, force: str, conclusion: str) -> None:
	result, calls = _ensure(fake_gh, {RUNS_KEY: {"body": _runs({"status": "completed", "conclusion": conclusion})}},
		env={"PR_FINAL_CI_FORCE_REASON": force, "PR_FINAL_CI_SYNC_QUICK": "true", "FINAL_CI_DELTA_ENABLED": "true"})
	assert "rc=0 outcome=dispatched" in result.stdout, result.stdout + result.stderr
	assert f"outcome=dispatched reason=force_{force} workflow=ci.yml" in result.stdout
	assert _dispatches(calls) == [["workflow", "run", "ci.yml", "--repo", REPO, "--ref", "ai/issue-1", "-f", "pr_number=7", "-f", f"head_sha={SHA}"]]


def _lease_harness():
	"""The merge-lease harness (functions and constants only, never TestCase
	classes, so pytest does not collect those tests twice)."""
	import sys
	tests_dir = str(Path(__file__).resolve().parent)
	if tests_dir not in sys.path:
		sys.path.insert(0, tests_dir)
	import test_merge_lease as ml
	import test_merge_lease_ready_grant as rg
	return ml, rg


def _iso_ago(minutes: int) -> str:
	return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - minutes * 60))


def _lease_waiters(rg, ml, runs_for_5: list[dict]) -> dict:
	st = rg._free([ml._pull(5), ml._pull(6)], [5, 6])
	ml._gates_ok(st, 5, 6)
	st["wf_runs"] = {ml._sha(5): runs_for_5}
	return st


def _ci_dispatches_for(rg, h, num: int) -> list[list[str]]:
	return [d for d in rg._ci_dispatches(h) if f"pr_number={num}" in d]


def test_lease_forces_one_final_ci_dispatch_for_an_unposted_finished_run() -> None:
	ml, rg = _lease_harness()
	sha5 = ml._sha(5)
	marker = f"redispatch=5:{sha5}:unposted"
	for env in ({}, rg.MULTI):
		for conclusion in ("success", "failure"):
			ctx = (env, conclusion)
			old_run = dict(rg._wf_run(5, "completed", conclusion), updated_at=_iso_ago(31))
			st = _lease_waiters(rg, ml, [old_run])
			h, out = rg._tick(st, {**rg.FCI, **env, "FINAL_CI_DELTA_ENABLED": "true"})
			forced = _ci_dispatches_for(rg, h, 5)
			assert len(forced) == 1, (ctx, out)
			assert "pr_delta=true" not in forced[0], (ctx, forced)
			assert f"MERGE_LEASE pr=5 base=main mode=tick outcome=final_ci_force reason=dispatched head={sha5}\n" in out, (ctx, out)
			assert f"REVIEW_FINAL_CI pr=5 head={sha5} outcome=dispatched reason=force_unposted" in out, (ctx, out)
			assert ml.WAIT in h.state["labels"]["5"], (ctx, out)
			assert "pr=5 base=main mode=tick outcome=handed_back" not in out, (ctx, out)
			assert marker in h.record().splitlines(), (ctx, h.record())
			# The forced run also ends without ci/final: the attempt is spent, so
			# no second dispatch, and the waiter is handed back.
			st2 = h.state
			st2["dispatched"] = []
			st2["wf_runs"] = {sha5: [old_run, dict(old_run, id=990, updated_at=_iso_ago(31))]}
			h2, out2 = rg._tick(st2, {**rg.FCI, **env, "FINAL_CI_DELTA_ENABLED": "true"})
			assert _ci_dispatches_for(rg, h2, 5) == [], (ctx, out2)
			assert f"MERGE_LEASE pr=5 base=main mode=tick outcome=final_ci_force reason=spent head={sha5}\n" in out2, (ctx, out2)
			assert "MERGE_LEASE pr=5 base=main mode=tick outcome=handed_back reason=final_ci_missing route=final_ci_sweep\n" in out2, (ctx, out2)
			assert ml.WAIT not in h2.state["labels"]["5"], (ctx, out2)
			assert marker in h2.record().splitlines(), (ctx, h2.record())


def test_lease_waits_30_minutes_before_forcing_a_final_ci_dispatch() -> None:
	ml, rg = _lease_harness()
	for env in ({}, rg.MULTI):
		for runs in ([dict(rg._wf_run(5, "completed", "success"), updated_at=_iso_ago(10))],
				# No usable finish time: fail closed, as before.
				[rg._wf_run(5, "completed", "success")]):
			st = _lease_waiters(rg, ml, runs)
			h, out = rg._tick(st, {**rg.FCI, **env})
			assert _ci_dispatches_for(rg, h, 5) == [], (env, out)
			assert "final_ci_force" not in out, (env, out)
			assert ml.WAIT in h.state["labels"]["5"], (env, out)
			assert "pr=5 base=main mode=tick outcome=handed_back" not in out, (env, out)
			assert ":unposted" not in h.record(), (env, h.record())


def test_lease_in_flight_run_blocks_the_forced_final_ci_dispatch() -> None:
	ml, rg = _lease_harness()
	for env in ({}, rg.MULTI):
		runs = [dict(rg._wf_run(5, "completed", "success"), updated_at=_iso_ago(90)),
			dict(rg._wf_run(5, "in_progress"), id=991, updated_at=_iso_ago(60))]
		st = _lease_waiters(rg, ml, runs)
		h, out = rg._tick(st, {**rg.FCI, **env})
		assert _ci_dispatches_for(rg, h, 5) == [], (env, out)
		assert "final_ci_force" not in out, (env, out)
		assert ml.WAIT in h.state["labels"]["5"], (env, out)
		assert "pr=5 base=main mode=tick outcome=handed_back" not in out, (env, out)


def test_lease_release_gate_hold_gives_the_forced_attempt_back() -> None:
	ml, rg = _lease_harness()
	sha5 = ml._sha(5)
	for env in ({}, rg.MULTI):
		st = _lease_waiters(rg, ml, [dict(rg._wf_run(5, "completed", "success"), updated_at=_iso_ago(45))])
		prelude = '_MT_LEASE_RUNS_SEEDED=1; _MT_LEASE_RUNS_STATE=ok; _MT_LEASE_RUNS_JSON="${GATE_CACHE}"'
		h, out = rg._tick(st, {**rg.FCI, **env, "GATE_CACHE": rg._gate_cache()}, prelude=prelude)
		assert f"MERGE_LEASE pr=5 base=main mode=tick outcome=final_ci_force reason=gate_held head={sha5}\n" in out, (env, out)
		# The hold is seen before the marker is written: no forced call at all.
		assert f"REVIEW_FINAL_CI pr=5 head={sha5} outcome=deferred" not in out, (env, out)
		assert rg._ci_dispatches(h) == [], (env, out)
		assert ml.WAIT in h.state["labels"]["5"], (env, out)
		assert "pr=5 base=main mode=tick outcome=handed_back" not in out, (env, out)
		assert ":unposted" not in h.record(), (env, h.record())


def test_merge_lease_record_keeps_the_unposted_marker_across_writes() -> None:
	ml, _ = _lease_harness()
	forced = f"9:{'e' * 40}:unposted"
	holder = f"7:{'d' * 40}"
	record = ml._record(3, state="released", paths="").replace("paths:\n", f"redispatch={holder}\nredispatch={forced}\npaths:\n")
	st = {"pulls": [ml._pull(4), ml._pull(7)], "files": {"4": ["a.py"], "7": ["b.py"]}}
	ml._seed_lease(st, record)
	now = int(time.time())
	for write, keeps_holder in (
			('_merge_lease_write main released "" "" ""', False),
			(f'_merge_lease_write main held 4 {ml._sha(4)} a.py', False),
			(f'_merge_lease_write main held 7 {ml._sha(7)} b.py', True),
			(f'_merge_lease_write_holders main "4 {ml._sha(4)} {now + 600} {now} {now}"', False),
			(f'_merge_lease_write_holders main "4 {ml._sha(4)} {now + 600} {now} {now}\n7 {ml._sha(7)} {now + 600} {now} {now}"', True)):
		h = ml._Harness(json.loads(json.dumps(st)))
		res = h.lib(f'_merge_lease_read main; {write}; echo "rc=$?"')
		assert "rc=0" in res.stdout, (write, res.stdout + res.stderr)
		lines = h.record().splitlines()
		assert f"redispatch={forced}" in lines, (write, lines)
		assert (f"redispatch={holder}" in lines) == keeps_holder, (write, lines)
		assert lines.index(f"redispatch={forced}") < lines.index("paths:"), (write, lines)
	# Separate caps: 25 holder markers and 27 forced markers keep the newest 20 of each.
	h = ml._Harness(json.loads(json.dumps(st)))
	entries = [f"{n}:{n:040x}" for n in range(1, 26)] + [f"{n}:{n:040x}:unposted" for n in range(1, 26)] + [f"{n}:{n:040x}:infra" for n in range(1, 3)]
	res = h.lib('_merge_lease_redispatched_normalize "$ENTRIES"', {"ENTRIES": "\n".join(entries + ["5:bogus:unposted", f"5:{'e' * 40}:other"])})
	out = res.stdout.splitlines()
	assert out[:20] == entries[5:25], out
	assert out[20:] == entries[32:52], out
	# The marker helper adds and drops exactly its own line, through the CAS.
	h = ml._Harness(json.loads(json.dumps(st)))
	res = h.lib(f'_merge_lease_read main; _merge_lease_final_ci_force_mark 5 {ml._sha(5)} add; echo "add=$?"; '
		f'printf "%s\\n" "$MERGE_LEASE_REDISPATCHED" | sed "s/^/mem=/"; '
		f'_merge_lease_final_ci_force_mark 5 {ml._sha(5)} add; echo "again=$?"; '
		f'_merge_lease_final_ci_force_mark 5 bogus add; echo "bad=$?"')
	assert "add=0" in res.stdout and "again=0" in res.stdout and "bad=2" in res.stdout, res.stdout + res.stderr
	assert f"mem=5:{ml._sha(5)}:unposted" in res.stdout, res.stdout
	lines = h.record().splitlines()
	assert lines.count(f"redispatch=5:{ml._sha(5)}:unposted") == 1, lines
	assert f"redispatch={holder}" in lines and f"redispatch={forced}" in lines, lines
	res = h.lib(f'_merge_lease_read main; _merge_lease_final_ci_force_mark 5 {ml._sha(5)} drop; echo "drop=$?"')
	assert "drop=0" in res.stdout, res.stdout + res.stderr
	assert f"redispatch=5:{ml._sha(5)}:unposted" not in h.record().splitlines()
	assert f"redispatch={forced}" in h.record().splitlines()
	# No record: nothing to dedupe against.
	h = ml._Harness({"pulls": []})
	res = h.lib(f'_merge_lease_read main; _merge_lease_final_ci_force_mark 5 {ml._sha(5)} add; echo "none=$?"')
	assert "none=2" in res.stdout, res.stdout + res.stderr


def test_ensure_final_ci_force_reason_skips_the_docs_only_run(fake_gh) -> None:
	# A forced dispatch is the full suite even for a docs-only PR.
	fixtures = {RUNS_KEY: {"body": _runs({"status": "completed", "conclusion": "success"})},
		f"repos/{REPO}/pulls/7/files": {"body": [{"filename": "docs/plans/x-plan.md"}]}}
	result, calls = _ensure(fake_gh, fixtures, env={"PR_FINAL_CI_FORCE_REASON": "unposted"})
	assert "outcome=dispatched reason=force_unposted workflow=ci.yml" in result.stdout, result.stdout + result.stderr
	assert _dispatches(calls) == [["workflow", "run", "ci.yml", "--repo", REPO, "--ref", "ai/issue-1", "-f", "pr_number=7", "-f", f"head_sha={SHA}"]]


def test_force_mark_refused_cas_restores_the_record_globals() -> None:
	# A refused marker write re-reads the record; the tick's globals are put
	# back so a later write still fails on the parent the tick decided on.
	ml, _ = _lease_harness()
	record = ml._record(3, state="released", paths="").replace("paths:\n", "skip=4\npaths:\n")
	st = {"pulls": [ml._pull(4)], "files": {"4": ["a.py"]}}
	ml._seed_lease(st, record)
	for rc in (3, 1):
		h = ml._Harness(json.loads(json.dumps(st)))
		res = h.lib('_merge_lease_read main; before="$MERGE_LEASE_SHA|$MERGE_LEASE_SKIPS|$MERGE_LEASE_RECORD_MESSAGE"; '
			f'_merge_lease_cas_commit() {{ MERGE_LEASE_SHA={"f" * 40}; MERGE_LEASE_SKIPS=""; MERGE_LEASE_RECORD_MESSAGE=""; return {rc}; }}; '
			f'_merge_lease_final_ci_force_mark 5 {ml._sha(5)} add; echo "mark=$?"; '
			'after="$MERGE_LEASE_SHA|$MERGE_LEASE_SKIPS|$MERGE_LEASE_RECORD_MESSAGE"; '
			'[ "$before" = "$after" ] && echo restored=yes; case "$MERGE_LEASE_REDISPATCHED" in *:unposted*) echo marked=yes ;; esac')
		assert f"mark={rc}" in res.stdout and "restored=yes" in res.stdout, (rc, res.stdout + res.stderr)
		assert "marked=yes" not in res.stdout, (rc, res.stdout)
