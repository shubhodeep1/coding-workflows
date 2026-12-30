"""Issue #10260: AI Cancel on PR Close cancels the closed PR's runs even after
GitHub stopped linking them to the PR.

GitHub fills a run's `pull_requests` list with the open PRs whose head matches
at the moment of the request, so after the close the list is empty and the
linked-only filter cancelled nothing. tele-funtoken-msg-scoring PR #5800's
review run (gate done, merge job queued) kept going and merged the closed PR.
The step now also matches unlinked runs on the closed head branch that ran on
the PR's head repository and started at or after the PR was opened and before
it was closed (runs the close itself starts are left alone). A merged close
keeps the linked-only match, so the run that merged finishes its work.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "cancel_on_pr_close.yml"
STEP = "Cancel queued/in-progress runs for closed PR branch"

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_CALLS"], "a", encoding="utf-8") as fh:
	fh.write(" ".join(a.replace("\n", " ") for a in args) + "\n")
if "-X" in args and "POST" in args:
	sys.exit(0)
if args[:2] == ["api", "graphql"]:
	if os.environ.get("FAKE_GRAPHQL_FAIL") == "1":
		sys.exit(1)
	fields = {}
	for i, a in enumerate(args):
		if a == "-f" and i + 1 < len(args) and "=" in args[i + 1]:
			k, v = args[i + 1].split("=", 1)
			fields[k] = v
	query = fields.get("query", "")
	repo = {}
	if "pullRequests(headRefName" in query:
		prs = json.loads(os.environ.get("FAKE_PRS", "{}"))
		for k, v in fields.items():
			if k.startswith("h") and k[1:].isdigit():
				entry = prs.get(v, {"nodes": []})
				repo["b" + k[1:]] = {"pageInfo": {"hasNextPage": entry.get("hasNextPage", False)},
					"nodes": entry.get("nodes", [])}
	else:
		states = json.loads(os.environ.get("FAKE_PR_STATES", "{}"))
		for number, state in states.items():
			repo["pr_" + number] = {"number": int(number), "state": state}
	sys.stdout.write(json.dumps({"data": {"repository": repo}}))
	sys.exit(0)
if args and args[0] == "api" and any(a.endswith("/actions/runs") for a in args):
	status = next((a.split("=", 1)[1] for a in args if a.startswith("status=")), "")
	runs = json.load(open(os.environ["FAKE_RUNS"]))
	sys.stdout.write(json.dumps({"workflow_runs": [r for r in runs if r["status"] == status]}))
	sys.exit(0)
sys.exit(0)
'''
BRANCH = "ai/issue-5797"
REPO = "o/r"


def _step_run_body() -> str:
	text = WORKFLOW.read_text(encoding="utf-8")
	start = text.find(f"      - name: {STEP}\n")
	assert start != -1
	lines = text[start:].splitlines()
	run_idx = next(i for i, line in enumerate(lines) if line == "        run: |")
	body: list[str] = []
	for line in lines[run_idx + 1:]:
		if line.strip() and not line.startswith(" " * 10):
			break
		body.append(line[10:])
	return "\n".join(body) + "\n"


def _run(run_id: int, *, status: str = "in_progress", linked: list[int] | None = None, head_repo: str = REPO,
		created_at: str = "2026-11-24T11:50:00Z", branch: str = BRANCH, path: str = ".github/workflows/ai-review.yml") -> dict:
	return {
		"id": run_id, "event": "pull_request", "status": status, "head_branch": branch, "path": path,
		"pull_requests": [{"number": n} for n in (linked or [])],
		"head_repository": {"full_name": head_repo}, "created_at": created_at,
	}


def _cancel(tmp_path: Path, runs: list[dict], helpers: str | None = None,
		**env_extra: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	if helpers is not None:
		(tmp_path / "scripts").mkdir()
		(tmp_path / "scripts" / "gh_helpers.sh").write_text(helpers, encoding="utf-8")
	gh = bin_dir / "gh"
	gh.write_text(FAKE_GH, encoding="utf-8")
	gh.chmod(0o755)
	(tmp_path / "runs.json").write_text(json.dumps(runs), encoding="utf-8")
	calls = tmp_path / "calls.log"
	calls.write_text("", encoding="utf-8")
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
	env.update({
		"PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_RUNS": str(tmp_path / "runs.json"), "FAKE_CALLS": str(calls),
		"EVENT_NAME": "pull_request", "PR_NUMBER": "5800", "PR_HEAD_REF": BRANCH, "REPOSITORY": REPO,
		"CURRENT_RUN_ID": "1", "PR_HEAD_REPO": REPO, "PR_CREATED_AT": "2026-11-24T11:40:00Z",
		"PR_CLOSED_AT": "2026-11-24T12:04:00Z", "PR_MERGED": "false",
	})
	env.update(env_extra)
	res = subprocess.run(["bash", "-c", _step_run_body()], cwd=tmp_path, env=env, capture_output=True, text=True,
		check=False)
	cancelled = [line.split("/")[-2] for line in calls.read_text(encoding="utf-8").splitlines() if line.endswith("/cancel")]
	return res, cancelled


def test_unlinked_review_run_with_queued_merge_job_is_cancelled(tmp_path: Path) -> None:
	# Gate job finished, merge job queued: the run itself is in_progress and,
	# after the close, GitHub returns it with an empty pull_requests list.
	res, cancelled = _cancel(tmp_path, [_run(45386407946)])
	assert res.returncode == 0, res.stdout + res.stderr
	assert cancelled == ["45386407946"]


def test_queued_unlinked_run_is_cancelled(tmp_path: Path) -> None:
	_, cancelled = _cancel(tmp_path, [_run(11, status="queued")])
	assert cancelled == ["11"]


def test_linked_run_is_still_cancelled(tmp_path: Path) -> None:
	_, cancelled = _cancel(tmp_path, [_run(12, linked=[5800])])
	assert cancelled == ["12"]


def test_fork_run_on_the_same_branch_is_left_alone(tmp_path: Path) -> None:
	_, cancelled = _cancel(tmp_path, [_run(13, head_repo="fork/r")])
	assert cancelled == []


def test_run_linked_to_another_pr_is_left_alone(tmp_path: Path) -> None:
	_, cancelled = _cancel(tmp_path, [_run(14, linked=[6000])])
	assert cancelled == []


def test_run_older_than_the_pr_is_left_alone(tmp_path: Path) -> None:
	_, cancelled = _cancel(tmp_path, [_run(15, created_at="2026-11-24T11:00:00Z")])
	assert cancelled == []


def test_cancel_workflow_itself_is_never_cancelled(tmp_path: Path) -> None:
	_, cancelled = _cancel(tmp_path, [_run(16, path=".github/workflows/ai-cancel-on-pr-close.yml")])
	assert cancelled == []


def test_missing_env_keeps_linked_only_behaviour(tmp_path: Path) -> None:
	runs = [_run(17), _run(18, linked=[5800])]
	_, cancelled = _cancel(tmp_path, runs, PR_HEAD_REPO="")
	assert cancelled == ["18"]


def test_malformed_created_at_keeps_linked_only_behaviour(tmp_path: Path) -> None:
	runs = [_run(19), _run(20, linked=[5800])]
	_, cancelled = _cancel(tmp_path, runs, PR_CREATED_AT="yesterday")
	assert cancelled == ["20"]


def test_sibling_runs_started_by_the_close_are_left_alone(tmp_path: Path) -> None:
	# AI Issue PR Status / post-merge AI Review start on the close event itself.
	runs = [_run(21, created_at="2026-11-24T12:04:00Z"), _run(22, created_at="2026-11-24T12:04:05Z"),
		_run(23, path=".github/workflows/ai-issue-pr-status.yml", created_at="2026-11-24T12:04:01Z")]
	_, cancelled = _cancel(tmp_path, runs)
	assert cancelled == []


def test_merged_close_keeps_linked_only_behaviour(tmp_path: Path) -> None:
	# The run that merged the PR still has post-merge work (labels, follow-up).
	runs = [_run(24), _run(25, linked=[5800])]
	_, cancelled = _cancel(tmp_path, runs, PR_MERGED="true")
	assert cancelled == ["25"]


def test_missing_closed_at_keeps_linked_only_behaviour(tmp_path: Path) -> None:
	runs = [_run(26), _run(27, linked=[5800])]
	_, cancelled = _cancel(tmp_path, runs, PR_CLOSED_AT="")
	assert cancelled == ["27"]


def test_job_env_wires_the_head_repository_and_creation_time() -> None:
	text = WORKFLOW.read_text(encoding="utf-8")
	assert "PR_HEAD_REPO: ${{ github.event.pull_request.head.repo.full_name }}" in text
	assert "PR_CREATED_AT: ${{ github.event.pull_request.created_at }}" in text
	assert "PR_CLOSED_AT: ${{ github.event.pull_request.closed_at }}" in text
	assert "PR_MERGED: ${{ github.event.pull_request.merged }}" in text


# Issue #12200: the close run gives up on a rate limit (gh_retry exit 75 under
# GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS=120) and the hourly sweep then cancels the
# closed PR's runs, which GitHub returns unlinked (#10260).

GIVE_UP_HELPERS = """
gh_retry()
{
	if [[ "$*" == *"/actions/runs"* && "$*" != *"/cancel"* ]]; then
		return "${STUB_RC}"
	fi
	"$@"
}
"""

SCHEDULE = {"EVENT_NAME": "schedule", "PR_NUMBER": "", "PR_HEAD_REF": "", "PR_HEAD_REPO": "", "PR_CREATED_AT": "",
	"PR_CLOSED_AT": "", "PR_MERGED": ""}


def _pr(state: str, *, created: str = "2026-11-24T11:40:00Z", closed: str | None = "2026-11-24T12:04:00Z",
		head_repo: str = REPO, number: int = 5800) -> dict:
	return {"number": number, "state": state, "createdAt": created, "closedAt": closed,
		"headRepository": {"nameWithOwner": head_repo}}


def _sweep(tmp_path: Path, runs: list[dict], prs: dict, **extra: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
	env = dict(SCHEDULE)
	env["FAKE_PRS"] = json.dumps(prs)
	env.update(extra)
	return _cancel(tmp_path, runs, **env)


@pytest.mark.parametrize("event", ["pull_request", "schedule"])
def test_rate_limit_give_up_ends_green_without_cancelling(tmp_path: Path, event: str) -> None:
	env = dict(SCHEDULE) if event == "schedule" else {}
	res, cancelled = _cancel(tmp_path, [_run(30), _run(31, linked=[5800])], helpers=GIVE_UP_HELPERS, STUB_RC="75", **env)
	assert res.returncode == 0, res.stdout + res.stderr
	assert cancelled == []
	assert "::warning::Cancel on PR close gave up on a GitHub API rate limit; leaving the runs to the hourly cleanup." in res.stdout
	assert f"CANCEL_ON_PR_CLOSE op=fetch_active_runs outcome=gave_up reason=rate_limit event={event}" in res.stdout


def test_other_fetch_failure_still_fails_the_step(tmp_path: Path) -> None:
	res, cancelled = _cancel(tmp_path, [_run(32)], helpers=GIVE_UP_HELPERS, STUB_RC="1")
	assert res.returncode != 0
	assert cancelled == []
	assert "outcome=gave_up" not in res.stdout


def test_hourly_sweep_cancels_unlinked_run_of_closed_pr(tmp_path: Path) -> None:
	res, cancelled = _sweep(tmp_path, [_run(40)], {BRANCH: {"nodes": [_pr("CLOSED")]}})
	assert res.returncode == 0, res.stdout + res.stderr
	assert cancelled == ["40"]
	assert "CANCEL_ON_PR_CLOSE op=sweep_unlinked unlinked=1 branches=1 matched=1 lookup=ok" in res.stdout


def test_hourly_sweep_keeps_run_when_an_open_pr_exists(tmp_path: Path) -> None:
	prs = {BRANCH: {"nodes": [_pr("OPEN", created="2026-11-24T12:10:00Z", closed=None, number=5900), _pr("CLOSED")]}}
	_, cancelled = _sweep(tmp_path, [_run(41)], prs)
	assert cancelled == []


def test_hourly_sweep_keeps_run_of_merged_pr_in_window(tmp_path: Path) -> None:
	prs = {BRANCH: {"nodes": [_pr("MERGED", number=5801), _pr("CLOSED")]}}
	_, cancelled = _sweep(tmp_path, [_run(42)], prs)
	assert cancelled == []


def test_hourly_sweep_keeps_run_created_after_close(tmp_path: Path) -> None:
	_, cancelled = _sweep(tmp_path, [_run(43, created_at="2026-11-24T12:30:00Z")], {BRANCH: {"nodes": [_pr("CLOSED")]}})
	assert cancelled == []


def test_hourly_sweep_keeps_fork_run(tmp_path: Path) -> None:
	_, cancelled = _sweep(tmp_path, [_run(44, head_repo="fork/r")], {BRANCH: {"nodes": [_pr("CLOSED")]}})
	assert cancelled == []


def test_hourly_sweep_keeps_runs_when_lookup_fails(tmp_path: Path) -> None:
	res, cancelled = _sweep(tmp_path, [_run(45)], {BRANCH: {"nodes": [_pr("CLOSED")]}}, FAKE_GRAPHQL_FAIL="1")
	assert res.returncode == 0, res.stdout + res.stderr
	assert cancelled == []
	assert "op=sweep_unlinked unlinked=1 branches=1 matched=0 lookup=failed" in res.stdout


def test_hourly_sweep_keeps_runs_when_more_pages_exist(tmp_path: Path) -> None:
	_, cancelled = _sweep(tmp_path, [_run(46)], {BRANCH: {"nodes": [_pr("CLOSED")], "hasNextPage": True}})
	assert cancelled == []


def test_hourly_sweep_still_cancels_linked_runs_of_closed_prs(tmp_path: Path) -> None:
	res, cancelled = _sweep(tmp_path, [_run(47, linked=[5800])], {}, FAKE_PR_STATES=json.dumps({"5800": "CLOSED"}))
	assert res.returncode == 0, res.stdout + res.stderr
	assert cancelled == ["47"]
	assert "op=sweep_unlinked unlinked=0 branches=0 matched=0 lookup=skipped" in res.stdout


def test_hourly_sweep_unlinked_and_linked_union(tmp_path: Path) -> None:
	runs = [_run(48, linked=[5800]), _run(49)]
	_, cancelled = _sweep(tmp_path, runs, {BRANCH: {"nodes": [_pr("CLOSED")]}},
		FAKE_PR_STATES=json.dumps({"5800": "CLOSED"}))
	assert sorted(cancelled) == ["48", "49"]


def test_cancel_and_merge_train_steps_bound_the_rate_limit_wait() -> None:
	doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	job = doc["jobs"]["cancel-active-runs"]
	assert job["timeout-minutes"] == 5
	steps = {step.get("name"): step for step in job["steps"]}
	assert steps[STEP]["env"]["GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS"] == "120"
	# One rate-limit wait per call; a limited last attempt returns 75 (gh_retry).
	assert steps[STEP]["env"]["GH_RETRY_MAX_ATTEMPTS"] == "2"
	assert steps["Release merge-queued PRs (merge train)"]["env"]["GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS"] == "120"
