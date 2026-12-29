#!/usr/bin/env python3
"""Tests for scripts/auto_release_stable.sh and its workflow wrapper."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "auto_release_stable.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "auto-release-stable.yml"

TIP = "1" * 40
TAG_OBJECT = "2" * 40
RUN_ID = "4242"

MOCK_GH = r'''#!/usr/bin/env python3
import base64, json, os, sys
from pathlib import Path
state_path = Path(os.environ["MOCK_GH_STATE"])
state = json.loads(state_path.read_text())
args = sys.argv[1:]
state.setdefault("calls", []).append(args)
def save():
    state_path.write_text(json.dumps(state))
def respond(payload):
    save()
    sys.stdout.write(json.dumps(payload))
    sys.exit(0)
if args[:3] == ["api", "-X", "POST"] and args[3].endswith("/dispatches"):
    if state.get("dispatch_error"):
        save(); sys.stderr.write("HTTP 403: Resource not accessible by integration\n"); sys.exit(1)
    body = json.loads(Path(args[args.index("--input") + 1]).read_text())
    state.setdefault("heal_dispatches", []).append(body)
    respond({})
if args[:1] == ["api"]:
    rest = args[1:]
    method = "GET"
    if rest[:1] == ["-X"]:
        method = rest[1]
        rest = rest[2:]
    path = rest[0]
    fields = dict(f.split("=", 1) for f in rest[1:] if "=" in f and not f.startswith("-"))
    if "/contents/stable-hold.json" in path:
        # Stable rollback hold (#9342); default: no hold branch (inactive).
        hold = state.get("stable_hold", "inactive")
        if hold == "inactive":
            save(); sys.stderr.write("gh: Not Found (HTTP 404)\n"); sys.exit(1)
        if hold == "unknown":
            save(); sys.stderr.write("HTTP 503: Service Unavailable\n"); sys.exit(1)
        doc = {"schema": "stable_hold.v1", "active": True, "to_version": "v1.45.0", "from_version": "v1.46.0"}
        if hold == "malformed":
            doc["schema"] = "other"
        respond({"sha": "a" * 40, "encoding": "base64", "content": base64.b64encode(json.dumps(doc).encode()).decode()})
    if path == "graphql":
        # Issue #10344: the ready-PR check's one read of open PRs into stable.
        state.setdefault("graphql_calls", []).append(fields)
        if state.get("graphql_error"):
            save(); sys.stderr.write("HTTP 502\n"); sys.exit(1)
        if "graphql_response" in state:
            respond(state["graphql_response"])
        if "graphql_pages" in state:
            pages = state["graphql_pages"]
            respond(pages[min(len(state["graphql_calls"]) - 1, len(pages) - 1)])
        respond({"data": {"repository": {"pullRequests": {"pageInfo": {"hasNextPage": False}, "nodes": state.get("ready_prs", [])}}}})
    if path == "user":
        if state.get("user_error"):
            save(); sys.stderr.write("HTTP 403\n"); sys.exit(1)
        save(); sys.stdout.write(state.get("login", "pipeline-bot") + "\n"); sys.exit(0)
    if path == "search/issues":
        if state.get("search_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        query = fields.get("q", "")
        state.setdefault("search_queries", []).append(query)
        kind = "pr" if "is:pull-request" in query else "issue"
        items = [i for i in state.get("fixtures", []) if ("pull_request" in i) == (kind == "pr")]
        if not state.get("search_ignores_qualifiers"):
            items = [i for i in items if ("author:" + i["user"]["login"]) in query.split()]
            items = [i for i in items if not any(("-label:" + l["name"]) in query.split() for l in i.get("labels", []))]
        respond({"items": items})
    if "/issues?labels=" in path:
        # Issue #11980: the promote-cycle hold's labelled-issues read.
        state.setdefault("promote_cycle_issue_reads", []).append(path)
        if state.get("promote_cycle_issues_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        if state.get("promote_cycle_issues_malformed"):
            respond({"message": "unexpected"})
        respond(state.get("promote_cycle_issues", []))
    if method == "PATCH":
        if path.rsplit("/", 1)[-1] in [str(n) for n in state.get("close_fails", [])]:
            save(); sys.stderr.write("HTTP 422\n"); sys.exit(1)
        state.setdefault("closed", []).append([path, fields])
        respond({})
    if path.endswith("/comments"):
        state.setdefault("comments", []).append([path, fields.get("body", "")])
        respond({})
    if "/actions/runs?status=queued" in path and "created=" in path:
        state.setdefault("wedged_queries", []).append(path)
        if state.get("wedged_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        respond({"total_count": state.get("wedged_runs", 0), "workflow_runs": []})
    if "/actions/runs?status=queued" in path:
        if state.get("queued_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        respond({"total_count": state.get("queued_runs", 0), "workflow_runs": []})
    if path.endswith("/actions/runs") and fields.get("status") == "queued":
        # Issue #10037: the created-range read of queued runs.
        state.setdefault("window_reads", []).append(fields)
        if state.get("window_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        if fields.get("page") in state.get("window_pages", {}):
            respond({"total_count": state.get("window_total", 0), "workflow_runs": state["window_pages"][fields["page"]]})
        if fields.get("page"):
            respond({"total_count": state.get("window_total", 0), "workflow_runs": state.get("window_last_page", [])})
        runs = state.get("window_runs", [])
        respond({"total_count": state.get("window_total", len(runs)), "workflow_runs": runs})
    if "/actions/runs/" in path and "/jobs" in path:
        # Issue #10181: a candidate run's jobs. A run without a window_jobs
        # entry gets one queued job created with the run; [] means no jobs.
        state.setdefault("window_jobs_reads", []).append(path)
        if state.get("window_jobs_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        run_id = path.split("/actions/runs/")[1].split("/")[0]
        jobs = state.get("window_jobs", {}).get(run_id)
        if jobs is None:
            pages = [r for page in state.get("window_pages", {}).values() for r in page]
            run = next((r for r in state.get("window_runs", []) + state.get("window_last_page", []) + pages if str(r.get("id")) == run_id), None)
            jobs = [{"id": 1, "status": "queued", "created_at": run["created_at"]}] if run else []
        respond({"total_count": len(jobs), "jobs": jobs})
    if "/git/ref/heads/" in path:
        respond({"object": {"type": "commit", "sha": state["branch_tip"]}})
    if path.endswith("/git/ref/tags/stable"):
        if state.get("tag_missing"):
            save(); sys.stderr.write("404\n"); sys.exit(1)
        if state.get("tag_lookup_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        if state.get("tag_lightweight"):
            respond({"object": {"type": "commit", "sha": state["tag_commit"]}})
        respond({"object": {"type": "tag", "sha": state["tag_object"]}})
    if "/git/tags/" in path:
        tag = {"object": {"type": "commit", "sha": state["tag_commit"]}}
        if state.get("tagger_date"):
            tag["tagger"] = {"date": state["tagger_date"]}
        respond(tag)
    if "/compare/main..." in path:
        # Issue #10363: forward-merge retry compare main...<stable tip>.
        state.setdefault("forward_compares", []).append(path)
        if state.get("forward_compare_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        respond({"status": state.get("forward_compare_status", "behind")})
    if "/compare/" + state["branch_tip"] + "..." in path:
        # Issue #10363: <tip>...<open forward-merge PR head>.
        state.setdefault("pr_compares", []).append(path)
        head = path.rsplit("...", 1)[1]
        if head in state.get("pr_compare_errors", []):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        respond({"status": state.get("pr_compare", {}).get(head, "behind")})
    if "/pulls?state=open" in path:
        state.setdefault("pull_reads", []).append(rest)
        if state.get("pulls_error"):
            save(); sys.stderr.write("HTTP 403\n"); sys.exit(1)
        respond(state.get("open_prs", []))
    if "/compare/" in path:
        compare = {"status": state.get("compare_status", "ahead"), "ahead_by": 1, "behind_by": 0}
        if state.get("compare_commit_dates"):
            compare["commits"] = [{"commit": {"committer": {"date": d}}} for d in state["compare_commit_dates"]]
        if state.get("base_commit_date"):
            compare["base_commit"] = {"commit": {"committer": {"date": state["base_commit_date"]}}}
        respond(compare)
    if "/actions/workflows/forward-merge-stable-to-main.yml/runs" in path:
        if state.get("forward_runs_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        respond({"workflow_runs": state.get("forward_merge_runs", [])})
    if "/actions/workflows/promote-main-to-stable.yml/runs" in path:
        respond({"workflow_runs": state.get("promote_runs", [])})
    if "/actions/workflows/mark-stable.yml/runs" in path:
        respond({"workflow_runs": state.get("legacy_runs", [])})
    if "/actions/workflows/" in path and "/runs" in path:
        # One page, newest first, as GitHub returns it (issue #10358): the
        # shared `?per_page=30` listing can miss older runs on the stable tip,
        # while the tip-scoped read (-f branch= -f head_sha=) finds them.
        from urllib.parse import parse_qs, urlsplit
        query = parse_qs(urlsplit(path).query)
        per_page = int(fields.get("per_page") or (query.get("per_page") or ["30"])[0])
        runs = list(state.get("runs", []))
        if "branch" in fields or "head_sha" in fields:
            state.setdefault("tip_reads", []).append(fields)
            if state.get("tip_runs_error"):
                save(); sys.stderr.write("HTTP 503: Service Unavailable\n"); sys.exit(1)
            if state.get("tip_runs_malformed"):
                respond({"message": "unexpected"})
            runs = [r for r in runs if r.get("head_branch") == fields.get("branch") and r.get("head_sha") == fields.get("head_sha")]
        runs.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        respond({"workflow_runs": runs[:per_page]})
    save(); sys.stderr.write("unexpected api path " + path + "\n"); sys.exit(1)
if args[:2] == ["workflow", "run"]:
    if args[2:3] == ["forward-merge-stable-to-main.yml"]:
        if state.get("forward_dispatch_error"):
            save(); sys.stderr.write("HTTP 403\n"); sys.exit(1)
        state.setdefault("forward_dispatches", []).append(args[2:])
        save(); sys.exit(0)
    state.setdefault("dispatches", []).append(args[2:])
    save(); sys.exit(0)
save(); sys.stderr.write("unexpected gh call " + " ".join(args) + "\n"); sys.exit(1)
'''


def _run(tmp: Path, state: dict, env: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess[str], dict]:
	bin_dir = tmp / "bin"
	bin_dir.mkdir()
	(bin_dir / "gh").write_text(MOCK_GH, encoding="utf-8")
	(bin_dir / "gh").chmod(0o755)
	state_file = tmp / "state.json"
	state_file.write_text(json.dumps(state), encoding="utf-8")
	output_file = tmp / "out.txt"
	output_file.write_text("", encoding="utf-8")
	run_env = os.environ.copy()
	run_env.update(
		{
			"PATH": f"{bin_dir}:{run_env['PATH']}",
			"MOCK_GH_STATE": str(state_file),
			"GITHUB_REPOSITORY": "owner/repo",
			"GH_TOKEN": "x",
			"GITHUB_OUTPUT": str(output_file),
			"PYTHONDONTWRITEBYTECODE": "1",
			"GITHUB_RUN_ID": RUN_ID,
			"GITHUB_RUN_ATTEMPT": "1",
			"GITHUB_WORKFLOW": "Auto release stable",
			"GH_RETRY_MAX_ATTEMPTS": "1",
		}
	)
	# Keep a CI runner's OIDC and Telegram settings out of the script under test.
	for key in ("BASH_ENV", "ENV", "ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN", "TG_BOT_SECRET", "TG_ADMIN_CHAT_ID", "TG_CHAT_ID", "RELEASE_BLOCKER_HEAL_ENABLED", "RELEASE_BLOCKER_GATE_FAILED_MIN_AGE_SECS", "RELEASE_BLOCKER_IN_FLIGHT_MIN_AGE_SECS", "RELEASE_BLOCKER_STABLE_STALE_SECS", "RELEASE_BLOCKER_HEAL_PY", "AUTO_RELEASE_STABLE_BRANCH"):
		run_env.pop(key, None)
	if env:
		run_env.update(env)
	proc = subprocess.run(["bash", str(SCRIPT)], cwd=str(tmp), env=run_env, text=True, capture_output=True, timeout=60)
	final_state = json.loads(state_file.read_text(encoding="utf-8"))
	final_state["github_output"] = output_file.read_text(encoding="utf-8")
	return proc, final_state


def _state(**overrides: object) -> dict:
	base: dict = {"branch_tip": TIP, "tag_object": TAG_OBJECT, "tag_commit": TIP, "runs": []}
	base.update(overrides)
	return base


def test_kill_switch_skips_without_api_calls() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(), env={"AUTO_RELEASE_STABLE_ENABLED": "false"})
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_SKIPPED reason=disabled" in proc.stdout
	assert state.get("calls", []) == []


def test_up_to_date_skips_after_dereferencing_annotated_tag() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state())
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_SKIPPED reason=up_to_date sha={TIP}" in proc.stdout
	assert not state.get("dispatches")
	assert "dispatched=false" in state["github_output"]


def test_branch_ahead_of_tag_dispatches_release_gate() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40))
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_DISPATCHED sha={TIP}" in proc.stdout
	assert state["dispatches"] == [["test-and-mark-stable.yml", "--repo", "owner/repo", "--ref", "refs/heads/stable"]]
	assert "dispatched=true" in state["github_output"]


def test_missing_tag_counts_as_unreleased() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_missing=True))
	assert proc.returncode == 0, proc.stderr
	assert "does not exist" in proc.stdout + proc.stderr
	assert len(state["dispatches"]) == 1


def test_tag_lookup_failure_fails_closed() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_lookup_error=True))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_SKIPPED reason=guard_unavailable lookup=tag:stable" in proc.stdout
	assert not state.get("dispatches")


def test_in_flight_gate_run_skips() -> None:
	runs = [{"status": "in_progress", "conclusion": None, "head_sha": TIP, "head_branch": "stable", "created_at": "2026-09-19T00:00:00Z"}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout
	assert not state.get("dispatches")


def test_in_flight_gate_only_run_on_main_blocks() -> None:
	# The gate's e2e job shares one cancel-in-progress group per repository:
	# dispatching a stable gate now would cancel the cycle's smoke gate.
	runs = [{"status": "in_progress", "conclusion": None, "head_sha": TIP, "head_branch": "main", "created_at": "2026-09-19T00:00:00Z"}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout
	assert not state.get("dispatches")


def test_in_flight_promotion_run_skips() -> None:
	promote_runs = [{"event": "workflow_dispatch", "status": "in_progress", "conclusion": None, "head_sha": TIP, "created_at": "2026-09-19T00:00:00Z"}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, promote_runs=promote_runs))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout
	assert not state.get("dispatches")


def test_in_flight_scheduled_promote_cycle_blocks() -> None:
	# A scheduled cycle tick is about to dispatch, or waiting on, its own gate.
	promote_runs = [{"event": "schedule", "status": "in_progress", "conclusion": None, "head_sha": TIP, "created_at": "2026-09-19T00:00:00Z"}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, promote_runs=promote_runs))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout
	assert not state.get("dispatches")


def test_cancelled_gate_on_same_tip_is_retried() -> None:
	runs = [{"status": "completed", "conclusion": "cancelled", "head_sha": TIP, "head_branch": "stable", "created_at": "2026-09-19T00:00:00Z"}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs))
	assert proc.returncode == 0, proc.stderr
	assert "last_gate_failed" not in proc.stdout
	assert len(state["dispatches"]) == 1


def test_in_flight_legacy_mark_stable_run_skips() -> None:
	legacy_runs = [{"status": "in_progress", "conclusion": None, "head_sha": TIP, "created_at": "2026-09-19T00:00:00Z"}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, legacy_runs=legacy_runs))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout
	assert not state.get("dispatches")


def test_failed_gate_on_same_tip_skips_until_branch_moves() -> None:
	# Budget of one: a single failure holds the tip, as before the retry budget.
	runs = [
		{"status": "completed", "conclusion": "success", "head_sha": TIP, "head_branch": "stable", "created_at": "2026-09-18T00:00:00Z"},
		{"status": "completed", "conclusion": "failure", "head_sha": TIP, "head_branch": "stable", "created_at": "2026-09-19T00:00:00Z"},
	]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs), env={"AUTO_RELEASE_STABLE_MAX_ATTEMPTS": "1"})
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_SKIPPED reason=last_gate_failed sha={TIP} conclusion=failure attempts=1 max=1" in proc.stdout
	assert not state.get("dispatches")


def test_failed_gate_on_same_tip_is_retried_within_the_default_budget() -> None:
	# One failed and one timed-out gate on the tip: two of the default three
	# attempts are spent, so the next tick dispatches again.
	runs = [
		{"status": "completed", "conclusion": "failure", "head_sha": TIP, "head_branch": "stable", "created_at": "2026-09-19T00:00:00Z"},
		{"status": "completed", "conclusion": "timed_out", "head_sha": TIP, "head_branch": "stable", "created_at": "2026-09-19T06:00:00Z"},
	]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs))
	assert proc.returncode == 0, proc.stderr
	assert "last_gate_failed" not in proc.stdout
	assert f"Retrying test-and-mark-stable.yml on stable@{TIP}: 2 failed attempt(s) so far, budget 3." in proc.stdout
	assert f"AUTO_RELEASE_DISPATCHED sha={TIP}" in proc.stdout
	assert len(state["dispatches"]) == 1


def test_failed_gate_on_same_tip_holds_once_the_budget_is_spent() -> None:
	runs = [
		{"status": "completed", "conclusion": "failure", "head_sha": TIP, "head_branch": "stable", "created_at": "2026-09-19T00:00:00Z"},
		{"status": "completed", "conclusion": "cancelled", "head_sha": TIP, "head_branch": "stable", "created_at": "2026-09-19T03:00:00Z"},
		{"status": "completed", "conclusion": "startup_failure", "head_sha": TIP, "head_branch": "stable", "created_at": "2026-09-19T06:00:00Z"},
		{"status": "completed", "conclusion": "failure", "head_sha": TIP, "head_branch": "stable", "created_at": "2026-09-19T12:00:00Z"},
	]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs))
	assert proc.returncode == 0, proc.stderr
	# The cancelled run is not an attempt; the three real failures spend the budget.
	assert f"AUTO_RELEASE_SKIPPED reason=last_gate_failed sha={TIP} conclusion=failure attempts=3 max=3" in proc.stdout
	assert not state.get("dispatches")


def test_failed_gates_on_other_tips_or_branches_do_not_spend_the_budget() -> None:
	runs = [
		{"status": "completed", "conclusion": "failure", "head_sha": "9" * 40, "head_branch": "stable", "created_at": "2026-09-18T00:00:00Z"},
		{"status": "completed", "conclusion": "failure", "head_sha": TIP, "head_branch": "main", "created_at": "2026-09-19T00:00:00Z"},
		{"status": "completed", "conclusion": "failure", "head_sha": TIP, "head_branch": "stable", "created_at": "2026-09-19T06:00:00Z"},
	]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs), env={"AUTO_RELEASE_STABLE_MAX_ATTEMPTS": "2"})
	assert proc.returncode == 0, proc.stderr
	assert "1 failed attempt(s) so far, budget 2." in proc.stdout
	assert len(state["dispatches"]) == 1


def test_invalid_max_attempts_fails_fast() -> None:
	for bad in ("0", "many", "-1"):
		with tempfile.TemporaryDirectory() as tmp:
			proc, state = _run(Path(tmp), _state(tag_commit="3" * 40), env={"AUTO_RELEASE_STABLE_MAX_ATTEMPTS": bad})
		assert proc.returncode == 1, bad
		assert "AUTO_RELEASE_STABLE_MAX_ATTEMPTS must be a positive integer" in proc.stdout + proc.stderr, bad
		assert not state.get("dispatches"), bad


def test_failed_gate_only_run_on_main_with_same_tip_does_not_block() -> None:
	# The promote cycle runs the same workflow in gate_only mode on main; when
	# main and stable share a tip, its failure is not a failed stable release.
	runs = [{"status": "completed", "conclusion": "failure", "head_sha": TIP, "head_branch": "main", "created_at": "2026-09-19T00:00:00Z"}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs))
	assert proc.returncode == 0, proc.stderr
	assert "last_gate_failed" not in proc.stdout
	assert len(state["dispatches"]) == 1


def test_failed_gate_on_older_tip_does_not_block() -> None:
	runs = [{"status": "completed", "conclusion": "failure", "head_sha": "9" * 40, "created_at": "2026-09-19T00:00:00Z"}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs))
	assert proc.returncode == 0, proc.stderr
	assert len(state["dispatches"]) == 1


def test_workflow_contract() -> None:
	wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	assert wf["on"]["schedule"] == [{"cron": "30 */6 * * *"}]
	assert "workflow_dispatch" in wf["on"]
	assert wf["concurrency"]["group"] == "promote-main-to-stable", "must share the promote job's group so check-then-dispatch never interleaves with a promotion"
	assert wf["concurrency"]["cancel-in-progress"] is False
	assert wf["permissions"] == {"contents": "read", "actions": "write", "id-token": "write"}
	run_step = next(s for s in wf["jobs"]["release-check"]["steps"] if "run" in s)
	assert "bash scripts/auto_release_stable.sh" in run_step["run"]
	assert "${{" not in run_step["run"], "bind expressions through env:, never inside run:"
	for name, default in (
		("RELEASE_BLOCKER_HEAL_ENABLED", "true"),
		("RELEASE_BLOCKER_GATE_FAILED_MIN_AGE_SECS", "86400"),
		("RELEASE_BLOCKER_IN_FLIGHT_MIN_AGE_SECS", "21600"),
		("RELEASE_BLOCKER_STABLE_STALE_SECS", "86400"),
	):
		assert run_step["env"][name] == "${{ vars." + name + " || '" + default + "' }}", name
	assert run_step["env"]["TG_BOT_SECRET"] == "${{ secrets.TG_BOT_SECRET }}"
	assert run_step["env"]["TG_ADMIN_CHAT_ID"] == "${{ vars.TG_ADMIN_CHAT_ID }}"
	assert run_step["env"]["TG_CHAT_ID"] == "${{ vars.TG_ADMIN_CHAT_ID }}"
	assert run_step["env"]["AUTO_RELEASE_STABLE_ENABLED"] == "${{ vars.AUTO_RELEASE_STABLE_ENABLED || 'true' }}"
	assert run_step["env"]["AUTO_RELEASE_STABLE_MAX_ATTEMPTS"] == "${{ vars.AUTO_RELEASE_STABLE_MAX_ATTEMPTS || '3' }}"
	assert run_step["env"]["AUTO_RELEASE_FORWARD_MERGE_RETRY_ENABLED"] == "${{ vars.AUTO_RELEASE_FORWARD_MERGE_RETRY_ENABLED || 'true' }}"


def test_branch_behind_or_diverged_from_tag_fails_closed() -> None:
	for status in ("behind", "diverged"):
		with tempfile.TemporaryDirectory() as tmp:
			proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, compare_status=status))
		assert proc.returncode == 0, proc.stderr
		assert f"AUTO_RELEASE_SKIPPED reason=branch_not_ahead sha={TIP} tag={'3' * 40} status={status}" in proc.stdout, status
		assert not state.get("dispatches"), status


def test_compare_identical_counts_as_up_to_date() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, compare_status="identical"))
	assert "AUTO_RELEASE_SKIPPED reason=up_to_date" in proc.stdout
	assert not state.get("dispatches")


def test_stable_hold_active_skips_release() -> None:
	# rollback-stable.yml moved the tag back (#9342): the branch is ahead of
	# the tag by design, and releasing it would re-ship the regression.
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, stable_hold="active"))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_SKIPPED reason=stable_hold_active to=v1.45.0" in proc.stdout
	assert not state.get("dispatches")
	assert len(state["calls"]) == 1 and "/contents/stable-hold.json?ref=ai%2Fstable-hold" in state["calls"][0][1]
	assert "dispatched=false" in state["github_output"]


def test_stable_hold_unknown_skips_release() -> None:
	for hold in ("unknown", "malformed"):
		with tempfile.TemporaryDirectory() as tmp:
			proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, stable_hold=hold), env={"GH_RETRY_MAX_ATTEMPTS": "1"})
		assert proc.returncode == 0, proc.stderr
		assert "AUTO_RELEASE_SKIPPED reason=stable_hold_unknown" in proc.stdout, hold
		assert not state.get("dispatches"), hold


def test_stable_hold_inactive_keeps_existing_behaviour() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40))
	assert proc.returncode == 0, proc.stderr
	assert "stable_hold" not in proc.stdout
	assert f"AUTO_RELEASE_DISPATCHED sha={TIP}" in proc.stdout
	assert "/contents/stable-hold.json" in state["calls"][0][1]
	assert state["dispatches"] == [["test-and-mark-stable.yml", "--repo", "owner/repo", "--ref", "refs/heads/stable"]]


def _hours_ago(hours: int) -> str:
	from datetime import datetime, timedelta, timezone
	return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_wedged_queued_gate_run_does_not_hold_the_release() -> None:
	"""Issue #9473: a queued run older than ZOMBIE_RUN_MAX_QUEUED_HOURS is not in flight."""
	wedged = {"id": 43095142301, "status": "queued", "conclusion": None, "head_sha": TIP, "head_branch": "stable",
		"path": ".github/workflows/test-and-mark-stable.yml", "created_at": _hours_ago(25)}
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=[wedged]))
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_DISPATCHED sha={TIP}" in proc.stdout
	assert "ZOMBIE_RUN_IGNORED run=43095142301 workflow=.github/workflows/test-and-mark-stable.yml age_h=25 guard=auto_release_gate" in proc.stderr
	fresh = dict(wedged, id=7, created_at=_hours_ago(23))
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=[wedged, fresh]))
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=[wedged]), env={"ZOMBIE_RUN_MAX_QUEUED_HOURS": "0"})
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout


# --- Release-blocker reporters (stuck-states P4 / release-blocker Phase 2a) ---


def _ago(seconds: int) -> str:
	return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _reports(state: dict) -> list[dict]:
	return [body["client_payload"]["report"] for body in state.get("heal_dispatches", [])]


def _failed_gate(updated_at: str | None, run_id: int = 777) -> dict:
	run = {"id": run_id, "status": "completed", "conclusion": "failure", "head_sha": TIP, "head_branch": "stable", "created_at": _ago(3 * 86400)}
	if updated_at is not None:
		run["updated_at"] = updated_at
	return run


def test_last_gate_failed_past_threshold_sends_one_report() -> None:
	runs = [_failed_gate(_ago(2 * 86400))]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs), env={"AUTO_RELEASE_STABLE_MAX_ATTEMPTS": "1"})
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_SKIPPED reason=last_gate_failed sha={TIP} conclusion=failure attempts=1 max=1" in proc.stdout
	assert "dispatched=false" in state["github_output"]
	assert not state.get("dispatches")
	assert len(state["heal_dispatches"]) == 1
	assert state["heal_dispatches"][0]["event_type"] == "workflow-failure-heal"
	report = _reports(state)[0]
	assert report["source_kind"] == "release_blocker"
	assert report["blocker_reason"] == "last_gate_failed"
	assert report["head_branch"] == "stable"
	assert report["head_sha"] == TIP
	assert report["run_refs"][0]["run_id"] == "777"
	assert report["reporter_run"]["run_id"] == RUN_ID
	assert report["workflow_name"] == "Auto release stable"
	assert report["blocker_evidence"].startswith("reason=last_gate_failed")
	assert "/actions/runs/777" in report["blocker_evidence"]
	assert "RELEASE_BLOCKER_REPORTED reason=last_gate_failed age=" in proc.stdout
	assert "run_ref=777" in proc.stdout
	# The report comes before the unchanged skip line.
	assert proc.stdout.index("RELEASE_BLOCKER_REPORTED") < proc.stdout.index("AUTO_RELEASE_SKIPPED")


def test_last_gate_failed_recently_does_not_report() -> None:
	runs = [_failed_gate(_ago(600))]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs), env={"AUTO_RELEASE_STABLE_MAX_ATTEMPTS": "1"})
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_SKIPPED reason=last_gate_failed" in proc.stdout
	assert not state.get("heal_dispatches")


def test_last_gate_failed_without_updated_at_is_guard_unavailable() -> None:
	runs = [_failed_gate(None)]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs), env={"AUTO_RELEASE_STABLE_MAX_ATTEMPTS": "1"})
	assert proc.returncode == 0, proc.stderr
	assert "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=last_gate_failed lookup=updated_at" in proc.stdout
	assert not state.get("heal_dispatches")


def test_release_in_flight_past_threshold_reports_from_each_run_list() -> None:
	active = {"id": 991, "status": "in_progress", "conclusion": None, "head_sha": TIP, "head_branch": "stable", "created_at": _ago(8 * 3600), "run_started_at": _ago(7 * 3600)}
	for key, workflow in (("runs", "test-and-mark-stable.yml"), ("promote_runs", "promote-main-to-stable.yml"), ("legacy_runs", "mark-stable.yml")):
		with tempfile.TemporaryDirectory() as tmp:
			proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, **{key: [active]}))
		assert proc.returncode == 0, (key, proc.stderr)
		assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout, key
		assert not state.get("dispatches"), key
		reports = _reports(state)
		assert len(reports) == 1, key
		assert reports[0]["blocker_reason"] == "release_in_flight", key
		assert reports[0]["run_refs"] == [], key
		assert f"workflow={workflow}" in reports[0]["blocker_evidence"], key
		assert "/actions/runs/991" in reports[0]["blocker_evidence"], key


def test_release_in_flight_recent_run_does_not_report() -> None:
	active = {"id": 991, "status": "queued", "conclusion": None, "head_sha": TIP, "head_branch": "stable", "created_at": _ago(3600)}
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=[active]))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout
	assert not state.get("heal_dispatches")


def test_stable_release_stale_reports_and_still_dispatches_the_gate() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, tagger_date=_ago(3 * 86400), compare_commit_dates=[_ago(2 * 86400), _ago(3600)]))
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_DISPATCHED sha={TIP}" in proc.stdout
	assert len(state["dispatches"]) == 1
	reports = _reports(state)
	assert len(reports) == 1
	assert reports[0]["blocker_reason"] == "stable_release_stale"
	assert reports[0]["run_refs"] == []
	assert reports[0]["blocker_evidence"].startswith("reason=stable_release_stale")
	assert 2 * 86400 - 120 <= reports[0]["blocker_age_secs"] <= 2 * 86400 + 120


def test_stable_release_stale_ignores_a_fresh_patch_on_an_old_tag() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, tagger_date=_ago(30 * 86400), compare_commit_dates=[_ago(3600)]))
	assert proc.returncode == 0, proc.stderr
	assert len(state["dispatches"]) == 1
	assert not state.get("heal_dispatches")


def test_stable_release_stale_uses_the_base_commit_date_for_a_lightweight_tag() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, tag_lightweight=True, base_commit_date=_ago(3 * 86400), compare_commit_dates=[_ago(2 * 86400)]))
	assert proc.returncode == 0, proc.stderr
	assert len(state["dispatches"]) == 1
	reports = _reports(state)
	assert [r["blocker_reason"] for r in reports] == ["stable_release_stale"]


def test_stable_release_stale_without_dates_is_guard_unavailable() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40))
	assert proc.returncode == 0, proc.stderr
	assert "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=stable_release_stale lookup=tag_time" in proc.stdout
	assert len(state["dispatches"]) == 1
	assert not state.get("heal_dispatches")


def test_at_most_one_report_per_tick_prefers_release_in_flight() -> None:
	active = {"id": 991, "status": "in_progress", "conclusion": None, "head_sha": TIP, "head_branch": "stable", "created_at": _ago(7 * 3600)}
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=[active], tagger_date=_ago(3 * 86400), compare_commit_dates=[_ago(2 * 86400)]))
	assert proc.returncode == 0, proc.stderr
	assert [r["blocker_reason"] for r in _reports(state)] == ["release_in_flight"]


def test_stale_not_reported_while_a_gate_run_is_active_on_the_tip() -> None:
	# A gate already started on the tip: the release is progressing, so the
	# plan's "no gate run started on the tip since" condition does not hold.
	active = {"id": 991, "status": "in_progress", "conclusion": None, "head_sha": TIP, "head_branch": "stable", "created_at": _ago(600)}
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=[active], tagger_date=_ago(3 * 86400), compare_commit_dates=[_ago(2 * 86400)]))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout
	assert not state.get("heal_dispatches")


def test_stale_reported_on_in_flight_path_when_no_gate_ran_on_the_tip() -> None:
	active = {"id": 992, "status": "in_progress", "conclusion": None, "head_sha": "5" * 40, "head_branch": "main", "created_at": _ago(600)}
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, promote_runs=[active], tagger_date=_ago(3 * 86400), compare_commit_dates=[_ago(2 * 86400)]))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout
	assert [r["blocker_reason"] for r in _reports(state)] == ["stable_release_stale"]


def test_stale_not_reported_on_the_retry_path() -> None:
	runs = [_failed_gate(_ago(3600))]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs, tagger_date=_ago(3 * 86400), compare_commit_dates=[_ago(2 * 86400)]))
	assert proc.returncode == 0, proc.stderr
	assert len(state["dispatches"]) == 1
	assert not state.get("heal_dispatches")


def test_last_gate_failed_startup_failure_is_not_claimed_in_run_refs() -> None:
	run = _failed_gate(_ago(2 * 86400), run_id=778)
	run["conclusion"] = "startup_failure"
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=[run]), env={"AUTO_RELEASE_STABLE_MAX_ATTEMPTS": "1"})
	assert proc.returncode == 0, proc.stderr
	reports = _reports(state)
	assert [r["blocker_reason"] for r in reports] == ["last_gate_failed"]
	assert reports[0]["run_refs"] == []
	assert "/actions/runs/778" in reports[0]["blocker_evidence"]
	assert "run_ref=none" in proc.stdout


def test_reporter_kill_switch_sends_nothing() -> None:
	active = {"id": 991, "status": "in_progress", "conclusion": None, "head_sha": TIP, "head_branch": "stable", "created_at": _ago(7 * 3600)}
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=[active]), env={"RELEASE_BLOCKER_HEAL_ENABLED": "false"})
	assert proc.returncode == 0, proc.stderr
	assert "RELEASE_BLOCKER_REPORT_SKIPPED reason=disabled blocker=release_in_flight" in proc.stdout
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout
	assert not state.get("heal_dispatches")


def test_dispatch_denied_warns_and_keeps_the_tick_outcome() -> None:
	active = {"id": 991, "status": "in_progress", "conclusion": None, "head_sha": TIP, "head_branch": "stable", "created_at": _ago(7 * 3600)}
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=[active], dispatch_error=True))
	assert proc.returncode == 0, proc.stderr
	assert "RELEASE_BLOCKER_REPORT_SKIPPED reason=dispatch_denied blocker=release_in_flight detail=" in proc.stdout
	assert "::warning::Release blocker report release_in_flight on stable could not be dispatched" in proc.stdout
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout
	assert "dispatched=false" in state["github_output"]


def test_invalid_threshold_warns_and_uses_the_default() -> None:
	active = {"id": 991, "status": "in_progress", "conclusion": None, "head_sha": TIP, "head_branch": "stable", "created_at": _ago(7 * 3600)}
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=[active]), env={"RELEASE_BLOCKER_IN_FLIGHT_MIN_AGE_SECS": "abc"})
	assert proc.returncode == 0, proc.stderr
	assert "::warning::RELEASE_BLOCKER_IN_FLIGHT_MIN_AGE_SECS must be a non-negative integer (got 'abc'); using 21600." in proc.stdout
	assert [r["blocker_reason"] for r in _reports(state)] == ["release_in_flight"]


def test_unsupported_branch_is_payload_invalid_without_failing_the_tick() -> None:
	active = {"id": 991, "status": "in_progress", "conclusion": None, "head_sha": TIP, "head_branch": "release", "created_at": _ago(7 * 3600)}
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=[active]), env={"AUTO_RELEASE_STABLE_BRANCH": "release"})
	assert proc.returncode == 0, proc.stderr
	assert "RELEASE_BLOCKER_REPORT_SKIPPED reason=payload_invalid blocker=release_in_flight stage=build" in proc.stdout
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout
	assert not state.get("heal_dispatches")


def test_stale_reported_when_the_tip_only_has_cancelled_gate_runs() -> None:
	# Cancelled gates spend no attempt and no other reporter owns them, so
	# they must not suppress stable_release_stale.
	runs = [{"id": 993, "status": "completed", "conclusion": "cancelled", "head_sha": TIP, "head_branch": "stable", "created_at": _ago(3600)}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs, tagger_date=_ago(3 * 86400), compare_commit_dates=[_ago(2 * 86400)]))
	assert proc.returncode == 0, proc.stderr
	assert len(state["dispatches"]) == 1
	reports = _reports(state)
	assert [r["blocker_reason"] for r in reports] == ["stable_release_stale"]
	assert "/actions/runs/993" in reports[0]["blocker_evidence"]
	assert "conclusion=cancelled" in reports[0]["blocker_evidence"]


# Issue #10358: the per-tip checks read a tip-scoped list of gate runs, not
# the shared 30-run page that newer gate_only runs on main can fill.


def _main_gate_only_runs(count: int = 35) -> list[dict]:
	return [
		{"id": 50000 + i, "status": "completed", "conclusion": "success", "head_sha": "5" * 40, "head_branch": "main", "created_at": _ago(60 * (i + 1)), "updated_at": _ago(60 * i + 30)}
		for i in range(count)
	]


def test_tip_failures_outside_the_shared_page_still_spend_the_budget() -> None:
	tip_failures = [
		{"id": 881 + i, "status": "completed", "conclusion": "failure", "head_sha": TIP, "head_branch": "stable", "created_at": _ago(3 * 86400 - 3600 * i), "updated_at": _ago(2 * 86400 - 3600 * i)}
		for i in range(3)
	]
	state = _state(tag_commit="3" * 40, runs=_main_gate_only_runs() + tip_failures, tagger_date=_ago(3 * 86400), compare_commit_dates=[_ago(2 * 86400)])
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_SKIPPED reason=last_gate_failed sha={TIP} conclusion=failure attempts=3 max=3" in proc.stdout
	assert not final.get("dispatches")
	assert "dispatched=false" in final["github_output"]
	reports = _reports(final)
	assert not any(r["blocker_reason"] == "stable_release_stale" for r in reports)
	# The gate-failed reporter finds the newest failed tip run in the tip list.
	assert [r["blocker_reason"] for r in reports] == ["last_gate_failed"]
	assert "run_ref=883" in proc.stdout
	read = final["tip_reads"][0]
	assert read["branch"] == "stable" and read["head_sha"] == TIP and read["per_page"] == "100"
	assert len(final["tip_reads"]) == 1


def test_tip_scoped_gate_read_failure_fails_closed() -> None:
	for flag in ("tip_runs_error", "tip_runs_malformed"):
		with tempfile.TemporaryDirectory() as tmp:
			proc, final = _run(Path(tmp), _state(tag_commit="3" * 40, **{flag: True}))
		assert proc.returncode == 0, (flag, proc.stderr)
		assert "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=stable_release_stale lookup=gate_runs" in proc.stdout, flag
		assert f"AUTO_RELEASE_SKIPPED reason=guard_unavailable lookup=gate_runs_on_tip sha={TIP}" in proc.stdout, flag
		assert "AUTO_RELEASE_DISPATCHED" not in proc.stdout, flag
		assert not final.get("dispatches"), flag
		assert not final.get("heal_dispatches"), flag
		assert "dispatched=false" in final["github_output"], flag


def test_tip_scoped_gate_read_failure_keeps_the_in_flight_outcome() -> None:
	active = {"id": 992, "status": "in_progress", "conclusion": None, "head_sha": "5" * 40, "head_branch": "main", "created_at": _ago(600)}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _state(tag_commit="3" * 40, promote_runs=[active], tip_runs_error=True, tagger_date=_ago(3 * 86400), compare_commit_dates=[_ago(2 * 86400)]))
	assert proc.returncode == 0, proc.stderr
	assert "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=stable_release_stale lookup=gate_runs" in proc.stdout
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout
	assert "lookup=gate_runs_on_tip" not in proc.stdout
	assert not final.get("dispatches")
	assert not final.get("heal_dispatches")


def test_tip_scoped_read_is_not_made_when_the_branch_is_up_to_date() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _state())
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_SKIPPED reason=up_to_date" in proc.stdout
	assert not final.get("tip_reads")


# Runner-queue back-off and fixture cleanup before a retry.

GATE_RUN = 43934729786


def _queue_failed_gate(run_id: int = GATE_RUN, conclusion: str = "failure", branch: str = "stable", sha: str = TIP, hours_ago: float = 3) -> dict:
	ended = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
	started = ended - timedelta(hours=3)
	return {
		"id": run_id,
		"status": "completed",
		"conclusion": conclusion,
		"head_sha": sha,
		"head_branch": branch,
		"created_at": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
		"updated_at": ended.strftime("%Y-%m-%dT%H:%M:%SZ"),
	}


def _api_paths(state: dict) -> list[str]:
	return [" ".join(call) for call in state.get("calls", []) if call[:1] == ["api"]]


def test_retry_waits_while_the_queue_is_deep_after_a_recent_failed_gate() -> None:
	for conclusion in ("failure", "timed_out"):
		state = _state(tag_commit="3" * 40, runs=[_queue_failed_gate(conclusion=conclusion)], queued_runs=375)
		with tempfile.TemporaryDirectory() as tmp:
			proc, final = _run(Path(tmp), state)
		assert proc.returncode == 0, proc.stderr
		assert f"AUTO_RELEASE_SKIPPED reason=runner_queue_deep sha={TIP} queued=375 wedged=0 max=100 last_run={GATE_RUN} last_age_hours=3 window_hours=24" in proc.stdout
		assert not final.get("dispatches")
		assert "dispatched=false" in final["github_output"]


def test_retry_goes_ahead_once_the_queue_has_drained() -> None:
	state = _state(tag_commit="3" * 40, runs=[_queue_failed_gate()], queued_runs=99)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_QUEUE_CHECK outcome=clear queued=99 wedged=0 max=100 last_run={GATE_RUN} last_age_hours=3" in proc.stdout
	assert len(final["dispatches"]) == 1


# Issue #10032: wedged queued runs (older than ZOMBIE_RUN_MAX_QUEUED_HOURS) are
# not load, so the back-off compares only live queued runs with the limit.


def _queued_reads(state: dict) -> list[str]:
	# The queue-count reads (`actions/runs?status=queued&per_page=1...`); the
	# runner-wait read (issue #10037, `-f status=queued -f created=...`) is
	# tracked separately as window_reads.
	return [path for path in _api_paths(state) if "actions/runs?status=queued" in path]


def test_queue_back_off_leaves_wedged_runs_out_of_the_count() -> None:
	state = _state(tag_commit="3" * 40, runs=[_queue_failed_gate()], queued_runs=245, wedged_runs=240)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state, env={"ZOMBIE_RUN_MAX_QUEUED_HOURS": "24"})
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_QUEUE_CHECK outcome=clear queued=5 wedged=240 max=100 last_run={GATE_RUN} last_age_hours=3" in proc.stdout
	assert len(final["dispatches"]) == 1
	reads = _queued_reads(final)
	assert len(reads) == 2, reads
	assert "created=" not in reads[0]
	assert len(final["wedged_queries"]) == 1
	query = final["wedged_queries"][0]
	assert "per_page=1" in query and "created=%3C%3D" in query
	cutoff = datetime.strptime(query.split("created=%3C%3D", 1)[1], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
	expected = datetime.now(timezone.utc) - timedelta(hours=24)
	assert abs((cutoff - expected).total_seconds()) < 300


def test_queue_back_off_still_holds_on_live_runs_over_the_limit() -> None:
	state = _state(tag_commit="3" * 40, runs=[_queue_failed_gate()], queued_runs=150, wedged_runs=10)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state, env={"ZOMBIE_RUN_MAX_QUEUED_HOURS": "24"})
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_SKIPPED reason=runner_queue_deep sha={TIP} queued=140 wedged=10 max=100 last_run={GATE_RUN} last_age_hours=3 window_hours=24" in proc.stdout
	assert not final.get("dispatches")
	assert "dispatched=false" in final["github_output"]


def test_queue_under_the_limit_reads_the_total_only() -> None:
	state = _state(tag_commit="3" * 40, runs=[_queue_failed_gate()], queued_runs=99, wedged_runs=90)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state, env={"ZOMBIE_RUN_MAX_QUEUED_HOURS": "24"})
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_QUEUE_CHECK outcome=clear queued=99 wedged=0 max=100 last_run={GATE_RUN}" in proc.stdout
	assert len(_queued_reads(final)) == 1
	assert not final.get("wedged_queries")
	assert len(final["dispatches"]) == 1


def test_wedged_filter_off_compares_the_raw_count() -> None:
	for hours in ("0", "soon"):
		state = _state(tag_commit="3" * 40, runs=[_queue_failed_gate()], queued_runs=375, wedged_runs=370)
		with tempfile.TemporaryDirectory() as tmp:
			proc, final = _run(Path(tmp), state, env={"ZOMBIE_RUN_MAX_QUEUED_HOURS": hours})
		assert proc.returncode == 0, (hours, proc.stderr)
		assert f"AUTO_RELEASE_SKIPPED reason=runner_queue_deep sha={TIP} queued=375 wedged=0 max=100" in proc.stdout, hours
		assert len(_queued_reads(final)) == 1, hours
		assert not final.get("wedged_queries"), hours
		assert not final.get("dispatches"), hours


def test_wedged_count_read_failure_fails_open() -> None:
	state = _state(tag_commit="3" * 40, runs=[_queue_failed_gate()], queued_runs=375, wedged_error=True)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state, env={"ZOMBIE_RUN_MAX_QUEUED_HOURS": "24"})
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_QUEUE_CHECK outcome=read_failed lookup=wedged_runs last_run={GATE_RUN}" in proc.stdout
	assert "reason=runner_queue_deep" not in proc.stdout
	assert len(final["dispatches"]) == 1


def test_wedged_count_is_clamped_to_the_total() -> None:
	state = _state(tag_commit="3" * 40, runs=[_queue_failed_gate()], queued_runs=245, wedged_runs=400)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state, env={"ZOMBIE_RUN_MAX_QUEUED_HOURS": "24"})
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_QUEUE_CHECK outcome=clear queued=0 wedged=245 max=100" in proc.stdout
	assert len(final["dispatches"]) == 1


def test_failure_older_than_the_window_gets_one_cycle_whatever_the_queue() -> None:
	# A deep queue delays a release by at most the window; it never holds it.
	state = _state(tag_commit="3" * 40, runs=[_queue_failed_gate(hours_ago=25)], queued_runs=375)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_QUEUE_CHECK outcome=not_recent last_run={GATE_RUN} last_age_hours=25 window_hours=24" in proc.stdout
	assert not any("status=queued" in path for path in _api_paths(final))
	assert len(final["dispatches"]) == 1


def test_failed_gate_without_a_readable_end_time_does_not_hold_the_release() -> None:
	run = _queue_failed_gate()
	del run["updated_at"]
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _state(tag_commit="3" * 40, runs=[run], queued_runs=375))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_QUEUE_CHECK outcome=not_recent" in proc.stdout
	assert len(final["dispatches"]) == 1


def test_queue_back_off_reads_nothing_when_the_last_gate_did_not_fail() -> None:
	for runs in ([], [_queue_failed_gate(conclusion="success")], [_queue_failed_gate(conclusion="cancelled")], [_queue_failed_gate(branch="main")]):
		with tempfile.TemporaryDirectory() as tmp:
			proc, final = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs, queued_runs=900))
		assert proc.returncode == 0, proc.stderr
		assert not any("actions/runs?status=queued" in path for path in _api_paths(final)), runs
		assert len(final["dispatches"]) == 1, runs


def test_newest_completed_stable_gate_decides_the_back_off() -> None:
	# A success after the failure means the queue problem is over; a cancelled
	# run after it decides nothing, so the failure before it still counts.
	failed = _queue_failed_gate(hours_ago=10)
	for later, held in (("success", False), ("cancelled", True)):
		runs = [failed, _queue_failed_gate(run_id=GATE_RUN + 5, conclusion=later, hours_ago=1)]
		with tempfile.TemporaryDirectory() as tmp:
			proc, final = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs, queued_runs=900))
		assert proc.returncode == 0, proc.stderr
		assert ("reason=runner_queue_deep" in proc.stdout) is held, later
		assert bool(final.get("dispatches")) is not held, later


def test_queue_back_off_fails_open_and_can_be_disabled() -> None:
	base = {"tag_commit": "3" * 40, "runs": [_queue_failed_gate()], "queued_runs": 375}
	for overrides, env, expected, dispatched in (
		({"queued_error": True}, None, f"AUTO_RELEASE_QUEUE_CHECK outcome=read_failed lookup=queued_runs last_run={GATE_RUN}", True),
		({}, {"AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS": "0"}, f"AUTO_RELEASE_DISPATCHED sha={TIP}", True),
		({}, {"AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS": "0"}, "AUTO_RELEASE_QUEUE_CHECK outcome=not_recent", True),
		({}, {"AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS": "many"}, "AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS is not a non-negative integer of at most 6 digits; using 100.", False),
		({}, {"AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS": "soon"}, "AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS is not a non-negative integer of at most 5 digits; using 24.", False),
	):
		with tempfile.TemporaryDirectory() as tmp:
			proc, final = _run(Path(tmp), _state(**base, **overrides), env=env)
		assert proc.returncode == 0, proc.stderr
		assert expected in proc.stdout, (overrides, env)
		assert bool(final.get("dispatches")) is dispatched, (overrides, env)
		assert ("reason=runner_queue_deep" in proc.stdout) is not dispatched, (overrides, env)


def _fixture(number: int, title: str, login: str = "pipeline-bot", pr: bool = False, labels: tuple[str, ...] = ()) -> dict:
	item: dict = {"number": number, "title": title, "user": {"login": login}, "labels": [{"name": name} for name in labels]}
	if pr:
		item["pull_request"] = {"url": "x"}
	return item


def _fixtures() -> list[dict]:
	return [
		_fixture(101, f"[E2E Smoke Test] Update smoke-test canary (run {GATE_RUN})"),
		_fixture(102, f"[E2E Smoke Test] Review-Blocked Simulation (run {GATE_RUN})", pr=True),
		_fixture(103, f"[E2E Orchestrate Smoke {GATE_RUN}] child task"),
		# Not closed: another author, a run this listing does not show as
		# finished, a project the poller owns, no run id, not a fixture title,
		# and the pipeline's own PR for a fixture issue (the sweep closes it).
		_fixture(104, f"[E2E Smoke Test] hand-written (run {GATE_RUN})", login="someone-else"),
		_fixture(105, "[E2E Smoke Test] Update smoke-test canary (run 55555555555)"),
		_fixture(106, f"[E2E Orchestrate Smoke {GATE_RUN}] project", labels=("ai:orchestrator-tracking",)),
		_fixture(107, f"[E2E Orchestrate Smoke {GATE_RUN}] wave issue", labels=("ai:orchestrator-managed",)),
		_fixture(108, "[E2E Smoke Test] no run id"),
		_fixture(109, f"Release gate: mentions [E2E Smoke Test] (run {GATE_RUN})"),
		_fixture(110, "AI implementation for issue #101", pr=True, labels=("e2e-smoke-test",)),
	]


def test_retry_closes_the_previous_cycles_fixtures_before_dispatching() -> None:
	# search_ignores_qualifiers: the script's own filters must hold even when
	# the search returns rows its qualifiers should have excluded.
	for ignores in (False, True):
		state = _state(tag_commit="3" * 40, runs=[_queue_failed_gate()], fixtures=_fixtures(), search_ignores_qualifiers=ignores)
		with tempfile.TemporaryDirectory() as tmp:
			proc, final = _run(Path(tmp), state)
		assert proc.returncode == 0, proc.stderr
		assert final["closed"] == [
			["repos/owner/repo/issues/101", {"state": "closed", "state_reason": "not_planned"}],
			["repos/owner/repo/issues/103", {"state": "closed", "state_reason": "not_planned"}],
			["repos/owner/repo/pulls/102", {"state": "closed"}],
		], ignores
		# No comment: issue_comment starts eleven workflows.
		assert not final.get("comments"), ignores
		assert "AUTO_RELEASE_FIXTURE_CLEANUP outcome=done closed=3 failed=0 skipped=0" in proc.stdout
		assert f"AUTO_RELEASE_FIXTURE_CLEANUP outcome=closed number=102 type=pr gate_run={GATE_RUN}" in proc.stdout
		for query in final["search_queries"]:
			assert "author:pipeline-bot" in query and "-label:ai:orchestrator-tracking" in query and "-label:ai:orchestrator-managed" in query
		# The cleanup runs before the dispatch, and the dispatch still happens.
		calls = [" ".join(call) for call in final["calls"]]
		assert max(i for i, call in enumerate(calls) if "PATCH" in call) < next(i for i, call in enumerate(calls) if call.startswith("workflow run"))
		assert len(final["dispatches"]) == 1


def test_fixtures_are_closed_even_when_the_tick_then_waits_for_the_queue() -> None:
	state = _state(tag_commit="3" * 40, runs=[_queue_failed_gate()], fixtures=_fixtures(), queued_runs=375)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr
	assert len(final["closed"]) == 3
	assert "AUTO_RELEASE_SKIPPED reason=runner_queue_deep" in proc.stdout
	assert not final.get("dispatches")


def test_fixtures_of_gate_runs_on_other_branches_and_of_cancelled_runs_are_closed() -> None:
	for run in (_queue_failed_gate(branch="main"), _queue_failed_gate(conclusion="cancelled")):
		with tempfile.TemporaryDirectory() as tmp:
			proc, final = _run(Path(tmp), _state(tag_commit="3" * 40, runs=[run], fixtures=_fixtures()))
		assert proc.returncode == 0, proc.stderr
		assert len(final["closed"]) == 3, run
		assert len(final["dispatches"]) == 1, run


def test_fixture_cleanup_is_skipped_when_no_gate_run_failed() -> None:
	for runs in ([], [_queue_failed_gate(conclusion="success")]):
		with tempfile.TemporaryDirectory() as tmp:
			proc, final = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs, fixtures=_fixtures()))
		assert proc.returncode == 0, proc.stderr
		assert "AUTO_RELEASE_FIXTURE_CLEANUP" not in proc.stdout, runs
		assert not any("search/issues" in path or path == "api user --jq .login // \"\"" for path in _api_paths(final)), runs
		assert not final.get("closed"), runs
		assert len(final["dispatches"]) == 1, runs


def test_fixture_cleanup_does_not_run_while_a_gate_is_in_flight() -> None:
	# A running gate still owns its fixtures: the in-flight skip comes before
	# the cleanup, so even a failed earlier run's fixtures wait for a later tick.
	running = {**_queue_failed_gate(run_id=GATE_RUN + 5), "status": "in_progress", "conclusion": None}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _state(tag_commit="3" * 40, runs=[running, _queue_failed_gate()], fixtures=_fixtures()))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight" in proc.stdout
	assert not any("search/issues" in path for path in _api_paths(final))
	assert not final.get("closed")
	assert not final.get("dispatches")


def test_fixture_cleanup_never_blocks_the_dispatch() -> None:
	base = {"tag_commit": "3" * 40, "runs": [_queue_failed_gate(conclusion="cancelled")], "fixtures": _fixtures()}
	for overrides, env, expected, closed in (
		({"search_error": True}, None, "AUTO_RELEASE_FIXTURE_CLEANUP outcome=read_failed lookup=search kind=issue", 0),
		({"user_error": True}, None, "AUTO_RELEASE_FIXTURE_CLEANUP outcome=read_failed lookup=user", 0),
		({"close_fails": [101]}, None, f"AUTO_RELEASE_FIXTURE_CLEANUP outcome=close_failed number=101 type=issue gate_run={GATE_RUN}", 2),
		({}, {"AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_MAX": "1"}, "AUTO_RELEASE_FIXTURE_CLEANUP outcome=done closed=1 failed=0 skipped=2", 1),
		({}, {"AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_ENABLED": "false"}, f"AUTO_RELEASE_DISPATCHED sha={TIP}", 0),
	):
		with tempfile.TemporaryDirectory() as tmp:
			proc, final = _run(Path(tmp), _state(**base, **overrides), env=env)
		assert proc.returncode == 0, proc.stderr
		assert expected in proc.stdout, (overrides, env, proc.stdout)
		assert len(final.get("closed", [])) == closed, (overrides, env)
		assert len(final["dispatches"]) == 1, (overrides, env)


def test_workflow_passes_the_back_off_and_cleanup_knobs() -> None:
	wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	run_step = next(s for s in wf["jobs"]["release-check"]["steps"] if "run" in s)
	assert run_step["env"]["AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS"] == "${{ vars.AUTO_RELEASE_STABLE_MAX_QUEUED_RUNS || '100' }}"
	assert run_step["env"]["AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS"] == "${{ vars.AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS || '24' }}"
	assert run_step["env"]["AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_ENABLED"] == "${{ vars.AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_ENABLED || 'true' }}"
	assert run_step["env"]["AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_MAX"] == "${{ vars.AUTO_RELEASE_STABLE_FIXTURE_CLEANUP_MAX || '30' }}"


# --- Runner-wait check (issue #10037) ---


def _minutes_ago(minutes: float) -> str:
	return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _recent_stable_gate(hours_ago: float = 2, run_id: int = 9100) -> dict:
	# A recent successful gate on another tip: keeps the AD-2 bound open
	# without spending an attempt or starting the queue back-off.
	return {"id": run_id, "status": "completed", "conclusion": "success", "head_sha": "7" * 40, "head_branch": "stable",
		"created_at": _minutes_ago(hours_ago * 60), "updated_at": _minutes_ago(hours_ago * 60 - 30)}


def _queued(run_id: int, minutes_ago: float) -> dict:
	return {"id": run_id, "status": "queued", "conclusion": None, "path": ".github/workflows/internal-plan.yml", "created_at": _minutes_ago(minutes_ago)}


def test_runner_wait_long_skips_without_spending_an_attempt() -> None:
	state = _state(tag_commit="3" * 40, runs=[_recent_stable_gate()], window_runs=[_queued(11, 50), _queued(12, 40)])
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_SKIPPED reason=runner_wait_long oldest_queued_min=50 max=30 sha={TIP} last_run=9100 last_age_hours=2 window_hours=24" in proc.stdout
	assert not final.get("dispatches")
	assert "dispatched=false" in final["github_output"]
	read = final["window_reads"][0]
	assert read["status"] == "queued" and read["per_page"] == "100"
	lower, upper = read["created"].split("..")
	assert lower.endswith("Z") and upper.endswith("Z") and lower < upper
	assert len(final["window_reads"]) == 1


def test_runner_wait_short_dispatches() -> None:
	# A run younger than the limit is outside the created range; the helper
	# re-checks the upper bound too.
	state = _state(tag_commit="3" * 40, runs=[_recent_stable_gate()], window_runs=[_queued(11, 10)])
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=clear max=30 calls=1" in proc.stdout
	assert f"AUTO_RELEASE_DISPATCHED sha={TIP}" in proc.stdout
	assert len(final["dispatches"]) == 1


def test_runner_wait_only_wedged_queued_runs_dispatches() -> None:
	state = _state(tag_commit="3" * 40, runs=[_recent_stable_gate()], window_runs=[_queued(11, 30 * 60)])
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=clear" in proc.stdout
	assert len(final["dispatches"]) == 1
	# The lower bound of the range is the wedged cutoff (24 h), not the epoch.
	assert not final["window_reads"][0]["created"].startswith("1970-")


def test_runner_wait_read_failure_dispatches_with_a_warning() -> None:
	state = _state(tag_commit="3" * 40, runs=[_recent_stable_gate()], window_error=True)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr
	assert "::warning::AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=read_failed" in proc.stdout
	assert len(final["dispatches"]) == 1


def test_runner_wait_limit_zero_makes_no_read() -> None:
	state = _state(tag_commit="3" * 40, runs=[_recent_stable_gate()], window_runs=[_queued(11, 50)])
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state, env={"RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES": "0"})
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=disabled" in proc.stdout
	assert not final.get("window_reads")
	assert len(final["dispatches"]) == 1


def test_runner_wait_invalid_limit_warns_and_uses_the_default() -> None:
	state = _state(tag_commit="3" * 40, runs=[_recent_stable_gate()], window_runs=[_queued(11, 50)])
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state, env={"RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES": "soon"})
	assert "RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES is not a non-negative integer" in proc.stdout
	assert "reason=runner_wait_long oldest_queued_min=50 max=30" in proc.stdout
	assert not final.get("dispatches")


def test_runner_wait_bound_reached_dispatches_without_a_read() -> None:
	# No stable-branch gate run in the listing (D6), a main-branch run only,
	# or a newest stable gate run a full window old: dispatch whatever the wait.
	main_only = dict(_recent_stable_gate(), head_branch="main")
	for runs, last in (([], "none"), ([main_only], "none"), ([_recent_stable_gate(hours_ago=30)], "9100")):
		state = _state(tag_commit="3" * 40, runs=runs, window_runs=[_queued(11, 500)])
		with tempfile.TemporaryDirectory() as tmp:
			proc, final = _run(Path(tmp), state)
		assert proc.returncode == 0, proc.stderr
		assert f"AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=bound_reached last_run={last}" in proc.stdout, runs
		assert "window_hours=24" in proc.stdout
		assert not final.get("window_reads"), runs
		assert len(final["dispatches"]) == 1, runs


def test_runner_wait_reads_the_last_page_when_more_than_100_match() -> None:
	first_page = [_queued(100 + i, 35) for i in range(100)]
	state = _state(tag_commit="3" * 40, runs=[_recent_stable_gate()], window_runs=first_page, window_total=250,
		window_last_page=[_queued(9, 120), _queued(10, 90)], window_pages={"2": [_queued(300 + i, 40) for i in range(100)]})
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state)
	assert "reason=runner_wait_long oldest_queued_min=120 max=30" in proc.stdout
	# The last page holds 2 runs (< 3 job reads), so the page before it is
	# merged in too (issue #10181).
	assert len(final["window_reads"]) == 3
	assert [r["page"] for r in final["window_reads"][1:]] == ["3", "2"]
	assert not final.get("dispatches")


def test_runner_wait_last_page_is_capped_at_ten() -> None:
	state = _state(tag_commit="3" * 40, runs=[_recent_stable_gate()], window_runs=[_queued(1, 35)], window_total=5000,
		window_last_page=[_queued(9, 120)])
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state)
	assert final["window_reads"][1]["page"] == "10"
	assert "reason=runner_wait_long oldest_queued_min=120" in proc.stdout


def test_runner_queue_deep_still_takes_precedence_over_runner_wait() -> None:
	state = _state(tag_commit="3" * 40, runs=[_queue_failed_gate()], queued_runs=375, window_runs=[_queued(11, 50)])
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state)
	assert "AUTO_RELEASE_SKIPPED reason=runner_queue_deep" in proc.stdout
	assert "runner_wait_long" not in proc.stdout
	assert not final.get("window_reads")


def test_runner_wait_skip_after_a_recent_failed_gate_with_a_short_queue() -> None:
	# The queue back-off clears (few queued runs) but those runs waited long.
	state = _state(tag_commit="3" * 40, runs=[_queue_failed_gate()], queued_runs=5, window_runs=[_queued(11, 45)])
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state)
	assert "AUTO_RELEASE_QUEUE_CHECK outcome=clear" in proc.stdout
	assert f"AUTO_RELEASE_SKIPPED reason=runner_wait_long oldest_queued_min=45 max=30 sha={TIP} last_run={GATE_RUN}" in proc.stdout
	assert not final.get("dispatches")


def test_runner_wait_limit_beyond_the_wedged_cutoff_makes_no_read() -> None:
	# 2000 minutes > 24 h wedged cutoff: the created range would be inverted.
	state = _state(tag_commit="3" * 40, runs=[_recent_stable_gate()], window_runs=[_queued(11, 50)])
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state, env={"RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES": "2000"})
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=clear max=2000 calls=0" in proc.stdout
	assert not final.get("window_reads")
	assert len(final["dispatches"]) == 1


def _job(status: str, minutes_ago: float) -> dict:
	return {"id": int(minutes_ago * 10) + 1, "status": status, "created_at": _minutes_ago(minutes_ago)}


def _helper_output(tmp: Path, state: dict, limit: str = "30") -> str:
	"""Run release_gate_oldest_queued_wait directly against the fake gh."""
	bin_dir = tmp / "bin"
	bin_dir.mkdir()
	(bin_dir / "gh").write_text(MOCK_GH, encoding="utf-8")
	(bin_dir / "gh").chmod(0o755)
	state_file = tmp / "state.json"
	state_file.write_text(json.dumps(state), encoding="utf-8")
	run_env = os.environ.copy()
	run_env.update({"PATH": f"{bin_dir}:{run_env['PATH']}", "MOCK_GH_STATE": str(state_file), "GH_TOKEN": "x",
		"PYTHONDONTWRITEBYTECODE": "1", "GH_RETRY_MAX_ATTEMPTS": "1"})
	for key in ("BASH_ENV", "ENV"):
		run_env.pop(key, None)
	helpers = REPO_ROOT / "scripts" / "gh_helpers.sh"
	proc = subprocess.run(["bash", "-c", f'source "{helpers}" >/dev/null 2>&1; release_gate_oldest_queued_wait owner/repo {limit} 0'],
		env=run_env, text=True, capture_output=True, timeout=60)
	assert proc.returncode == 0, proc.stderr
	return proc.stdout.strip()


def test_runner_wait_held_run_without_jobs_dispatches() -> None:
	# Issue #10181: a run held by a concurrency group is queued but has no
	# jobs; its age is not a runner wait.
	state = _state(tag_commit="3" * 40, runs=[_recent_stable_gate()], window_runs=[_queued(11, 70)], window_jobs={"11": []})
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=clear max=30 calls=2" in proc.stdout
	assert "runner_wait_long" not in proc.stdout
	assert len(final["dispatches"]) == 1
	with tempfile.TemporaryDirectory() as tmp:
		out = _helper_output(Path(tmp), {"window_runs": [_queued(11, 70)], "window_jobs": {"11": []}})
	assert out.startswith("outcome=short oldest_queued_min=- queued_in_window=1 calls=2"), out
	assert "runs_unread" not in out


def test_runner_wait_fresh_job_in_an_old_run_dispatches() -> None:
	# A long run whose aggregate job was just created: the queued job's wait
	# counts, not the run's age, and in-progress jobs are left out.
	jobs = {"11": [_job("in_progress", 60), _job("queued", 2)]}
	state = _state(tag_commit="3" * 40, runs=[_recent_stable_gate()], window_runs=[_queued(11, 70)], window_jobs=jobs)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=clear max=30 calls=2" in proc.stdout
	assert len(final["dispatches"]) == 1
	with tempfile.TemporaryDirectory() as tmp:
		out = _helper_output(Path(tmp), {"window_runs": [_queued(11, 70)], "window_jobs": jobs})
	assert out.startswith("outcome=short oldest_queued_min=2 "), out


def test_runner_wait_job_waiting_past_the_limit_skips() -> None:
	jobs = {"11": [_job("queued", 45)]}
	state = _state(tag_commit="3" * 40, runs=[_recent_stable_gate()], window_runs=[_queued(11, 70)], window_jobs=jobs)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_SKIPPED reason=runner_wait_long oldest_queued_min=45 max=30 sha={TIP}" in proc.stdout
	assert not final.get("dispatches")
	with tempfile.TemporaryDirectory() as tmp:
		out = _helper_output(Path(tmp), {"window_runs": [_queued(11, 70)], "window_jobs": jobs})
	assert out == "outcome=long oldest_queued_min=45 queued_in_window=1 calls=2", out


def _leg(status: str, leg: int, created: float, started: float | None = None, completed: float | None = None, base: str = "tests-system-python") -> dict:
	return {**_job(status, created), "name": f"{base} ({leg})", "conclusion": "success" if completed is not None else None,
		"started_at": _minutes_ago(created if started is None else started),
		"completed_at": None if completed is None else _minutes_ago(completed)}


def _wait_output(jobs: list[dict]) -> str:
	with tempfile.TemporaryDirectory() as tmp:
		return _helper_output(Path(tmp), {"window_runs": [_queued(11, 90)], "window_jobs": {"11": jobs}})


def test_runner_wait_matrix_leg_behind_its_own_max_parallel_is_not_a_runner_wait() -> None:
	# 2026-12-28: the last legs of a 32-leg matrix that runs 8 at once were 70
	# minutes old while a new leg started seconds after each one ended.
	jobs = [_leg("completed", 1, 70, 60, 5), _leg("in_progress", 2, 70, 4), _leg("queued", 3, 70)]
	out = _wait_output(jobs)
	assert out.startswith("outcome=short oldest_queued_min=4 "), out
	# A leg that just finished counts as movement too.
	out = _wait_output([_leg("completed", 1, 70, 60, 5), _leg("queued", 3, 70)])
	assert out.startswith("outcome=short oldest_queued_min=5 "), out


def test_runner_wait_matrix_leg_without_recent_movement_still_counts() -> None:
	# No leg moved for longer than the limit, or no leg ever started.
	assert _wait_output([_leg("in_progress", 1, 70, 45), _leg("queued", 2, 70)]).startswith("outcome=long oldest_queued_min=45 ")
	assert _wait_output([_leg("queued", 1, 70), _leg("queued", 2, 70)]).startswith("outcome=long oldest_queued_min=70 ")
	# Skipped legs and unreadable times are no movement.
	skipped = {**_leg("completed", 1, 70, 2, 2), "conclusion": "skipped"}
	unreadable = {**_leg("in_progress", 2, 70), "started_at": "soon"}
	assert _wait_output([skipped, unreadable, _leg("queued", 3, 70)]).startswith("outcome=long oldest_queued_min=70 ")


def test_runner_wait_matrix_below_its_limit_counts_from_the_freed_slot() -> None:
	# Three legs ran at once; one finished 45 minutes ago and no leg took its
	# slot, so the queued leg waits for a runner. A later finish does not move
	# the clock forward again.
	jobs = [_leg("completed", 1, 60, 60, 45), _leg("completed", 2, 60, 60, 10), _leg("in_progress", 3, 60), _leg("queued", 4, 60)]
	assert _wait_output(jobs).startswith("outcome=long oldest_queued_min=45 "), _wait_output(jobs)
	# Back at the limit after a start, then below it again 10 minutes ago.
	jobs = [_leg("completed", 1, 60, 60, 45), _leg("completed", 2, 60, 30, 10), _leg("in_progress", 3, 60), _leg("queued", 4, 60)]
	assert _wait_output(jobs).startswith("outcome=short oldest_queued_min=10 "), _wait_output(jobs)


def test_runner_wait_matrix_same_second_finish_and_start_does_not_raise_the_limit() -> None:
	# A finish and a start in the same second replay finish first, so the peak
	# stays 2; ordering the start first would read 3 and report the 40-minute drop.
	first = _leg("completed", 1, 70, 60, 40)
	jobs = [first, {**_leg("in_progress", 2, 70), "started_at": first["completed_at"]}, _leg("completed", 3, 70, 50, 6), _leg("in_progress", 4, 70, 5), _leg("queued", 5, 70)]
	assert _wait_output(jobs).startswith("outcome=short oldest_queued_min=5 "), _wait_output(jobs)


def test_runner_wait_movement_in_another_job_does_not_hide_a_waiting_job() -> None:
	moving = _leg("in_progress", 1, 70, 1)
	assert _wait_output([moving, _leg("queued", 1, 50, base="orchestrate-poll")]).startswith("outcome=long oldest_queued_min=50 ")
	assert _wait_output([moving, {**_job("queued", 40), "name": "static-checks"}]).startswith("outcome=long oldest_queued_min=40 ")


def test_runner_wait_jobs_read_failure_dispatches_with_a_warning() -> None:
	state = _state(tag_commit="3" * 40, runs=[_recent_stable_gate()], window_runs=[_queued(11, 70)], window_jobs_error=True)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state, env={"GH_RETRY_MAX_ATTEMPTS": "1"})
	assert proc.returncode == 0, proc.stderr
	assert "::warning::AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=read_failed calls=2" in proc.stdout
	assert "runner_wait_long" not in proc.stdout
	assert len(final["dispatches"]) == 1
	with tempfile.TemporaryDirectory() as tmp:
		out = _helper_output(Path(tmp), {"window_runs": [_queued(11, 70)], "window_jobs_error": True})
	assert out == "outcome=read_failed oldest_queued_min=- queued_in_window=- calls=2", out


def test_runner_wait_reads_at_most_three_runs_and_reports_runs_unread() -> None:
	window = [_queued(20 + i, 70 - i * 5) for i in range(5)]
	jobs = {str(20 + i): [_job("queued", 2)] for i in range(5)}
	state = _state(tag_commit="3" * 40, runs=[_recent_stable_gate()], window_runs=list(reversed(window)), window_jobs=jobs)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_RUNNER_WAIT_CHECK outcome=clear max=30 calls=4 runs_unread=2" in proc.stdout
	assert len(final["dispatches"]) == 1
	reads = final["window_jobs_reads"]
	assert [r.split("/actions/runs/")[1].split("/")[0] for r in reads] == ["20", "21", "22"], reads
	for read in reads:
		assert "per_page=100" in read and "filter=latest" in read, read
	with tempfile.TemporaryDirectory() as tmp:
		out = _helper_output(Path(tmp), {"window_runs": window, "window_jobs": jobs})
	assert out.startswith("outcome=short oldest_queued_min=2 queued_in_window=5 calls=4 runs_unread=2"), out


def test_runner_wait_unparseable_queued_job_created_at_is_read_failed() -> None:
	# A queued job whose created_at does not parse is an unparseable read, not
	# a run without queued jobs.
	jobs = {"11": [{"id": 1, "status": "queued", "created_at": "not-a-date"}]}
	with tempfile.TemporaryDirectory() as tmp:
		out = _helper_output(Path(tmp), {"window_runs": [_queued(11, 70)], "window_jobs": jobs})
	assert out == "outcome=read_failed oldest_queued_min=- queued_in_window=- calls=2", out


def test_runner_wait_runs_unread_counts_pages_not_fetched() -> None:
	# 250 queued runs: only the last page (5 runs here) is listed, so the 245
	# runs on the pages not fetched are unread too: 5 + 245 - 3 read = 247.
	last_page = [_queued(20 + i, 70 - i * 5) for i in range(5)]
	jobs = {str(20 + i): [_job("queued", 2)] for i in range(5)}
	with tempfile.TemporaryDirectory() as tmp:
		out = _helper_output(Path(tmp), {"window_total": 250, "window_runs": [], "window_last_page": last_page, "window_jobs": jobs})
	assert out == "outcome=short oldest_queued_min=2 queued_in_window=250 calls=5 runs_unread=247", out


def test_runner_wait_short_page_2_merges_the_first_page_without_a_call() -> None:
	# 101 runs: page 2 holds only the oldest run, a concurrency hold. The first
	# page already held is merged in, so its aged queued job is still read.
	jobs = {"9": [], "30": [_job("queued", 45)]}
	state = {"window_total": 101, "window_runs": [_queued(30, 60)], "window_last_page": [_queued(9, 120)], "window_jobs": jobs}
	with tempfile.TemporaryDirectory() as tmp:
		out = _helper_output(Path(tmp), state)
	assert out == "outcome=long oldest_queued_min=45 queued_in_window=101 calls=4", out


def test_runner_wait_short_last_page_reads_the_page_before_it() -> None:
	# 201 runs: page 3 holds only a concurrency hold; page 2 is fetched (call 3)
	# and its aged queued job is read.
	jobs = {"9": [], "40": [_job("queued", 50)], "41": []}
	state = {"window_total": 201, "window_runs": [_queued(50, 35)], "window_last_page": [_queued(9, 120)],
		"window_pages": {"3": [_queued(9, 120)], "2": [_queued(40, 90), _queued(41, 80)]}, "window_jobs": jobs}
	with tempfile.TemporaryDirectory() as tmp:
		out = _helper_output(Path(tmp), state)
	assert out == "outcome=long oldest_queued_min=50 queued_in_window=201 calls=6", out


def test_runner_wait_overlapping_pages_read_each_run_once() -> None:
	# The page before a short last page is read seconds later; when the queue
	# shifts, the oldest run can be on both. It is read once, so the third
	# candidate's aged queued job is still read.
	jobs = {"9": [], "40": [], "41": [_job("queued", 50)]}
	state = {"window_total": 201, "window_runs": [_queued(50, 35)],
		"window_pages": {"3": [_queued(9, 120)], "2": [_queued(9, 120), _queued(40, 90), _queued(41, 80)]}, "window_jobs": jobs}
	with tempfile.TemporaryDirectory() as tmp:
		out = _helper_output(Path(tmp), state)
	assert out == "outcome=long oldest_queued_min=50 queued_in_window=201 calls=6", out


def test_runner_wait_overlapping_pages_count_runs_unread_once() -> None:
	# Run 9 is on both merged pages: 4 distinct runs fetched, 3 read, so
	# runs_unread = 4 + (201 - 4) - 3 = 198 (197 if the duplicate counted).
	jobs = {"9": [], "40": [], "41": [_job("queued", 2)], "42": []}
	state = {"window_total": 201, "window_runs": [_queued(50, 35)],
		"window_pages": {"3": [_queued(9, 120)], "2": [_queued(9, 120), _queued(40, 90), _queued(41, 80), _queued(42, 70)]}, "window_jobs": jobs}
	with tempfile.TemporaryDirectory() as tmp:
		out = _helper_output(Path(tmp), state)
	assert out == "outcome=short oldest_queued_min=2 queued_in_window=201 calls=6 runs_unread=198", out


def test_runner_wait_empty_listing_makes_no_jobs_read() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		out = _helper_output(Path(tmp), {"window_runs": []})
	assert out == "outcome=short oldest_queued_min=- queued_in_window=0 calls=1", out


def test_workflow_passes_the_runner_wait_limit() -> None:
	text = WORKFLOW.read_text(encoding="utf-8")
	assert "RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES: ${{ vars.RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES || '30' }}" in text


def test_runner_wait_helper_fallback_is_declared() -> None:
	text = SCRIPT.read_text(encoding="utf-8")
	assert "declare -F release_gate_oldest_queued_wait >/dev/null 2>&1 || release_gate_oldest_queued_wait()" in text
	assert 'skip_release runner_wait_long "oldest_queued_min=' in text


# --- Ready-PR skip and stale-tip retry (issue #10344, Refs #10303) ---
# 2026-11-29: the gate started at 06:43 on d430a6f1 while PR #10311 into
# stable was in review; it merged at 08:16 and the release job refused to
# publish (RELEASE_STALE_TIP) after 2h58m.

READY_HEAD = "c" * 40


def _ready_pr(number: int = 10311, *, gate_minutes_ago: float | None = 30, label_minutes_ago: float | None = None,
		draft: bool = False, commit_oid: str = READY_HEAD, gate_state: str = "SUCCESS") -> dict:
	status = None
	if gate_minutes_ago is not None:
		status = {"context": {"state": gate_state, "createdAt": _minutes_ago(gate_minutes_ago)}}
	labels = []
	events = []
	if label_minutes_ago is not None:
		labels.append({"name": "ai:ready-to-merge"})
		events.append({"createdAt": _minutes_ago(label_minutes_ago + 60), "label": {"name": "ai:ready-to-merge"}})
		events.append({"createdAt": _minutes_ago(label_minutes_ago), "label": {"name": "ai:ready-to-merge"}})
		events.append({"createdAt": _minutes_ago(1), "label": {"name": "other"}})
	return {"number": number, "isDraft": draft, "headRefOid": READY_HEAD,
		"labels": {"nodes": labels + [{"name": "ai:pr-review"}]},
		"timelineItems": {"nodes": events},
		"commits": {"nodes": [{"commit": {"oid": commit_oid, "status": status}}]}}


def _dispatching_state(**overrides: object) -> dict:
	# Branch ahead, nothing in flight, no recent gate: the tick would dispatch.
	return _state(tag_commit="3" * 40, **overrides)


def test_ready_pr_into_stable_skips_dispatch() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _dispatching_state(ready_prs=[_ready_pr(gate_minutes_ago=30)]))
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_SKIPPED reason=ready_pr_pending pr=10311 head={READY_HEAD} signal=head_gate ready_age_min=30 max_hours=6 sha={TIP}" in proc.stdout
	assert not final.get("dispatches")
	assert "dispatched=false" in final["github_output"]
	assert len(final["graphql_calls"]) == 1
	call = final["graphql_calls"][0]
	assert call["owner"] == "owner" and call["name"] == "repo" and call["branch"] == "stable"
	assert "baseRefName: $branch" in call["query"] and 'context(name: "ai-review/head-gate")' in call["query"]
	# The ai:ready-to-merge event must stay inside the labelled-event window
	# for the PR and each linked issue, even with heavy label churn.
	assert call["query"].count("timelineItems(itemTypes: [LABELED_EVENT], last: 100)") == 2


def test_ready_to_merge_label_skips_dispatch() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _dispatching_state(ready_prs=[_ready_pr(gate_minutes_ago=None, label_minutes_ago=45)]))
	assert proc.returncode == 0, proc.stderr
	# The newest ai:ready-to-merge labelled event dates the label.
	assert "AUTO_RELEASE_SKIPPED reason=ready_pr_pending pr=10311" in proc.stdout
	assert "signal=label ready_age_min=45 " in proc.stdout
	assert not final.get("dispatches")


def test_newer_of_both_signals_dates_the_ready_pr() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _dispatching_state(ready_prs=[_ready_pr(gate_minutes_ago=600, label_minutes_ago=20)]))
	assert "signal=label ready_age_min=20 " in proc.stdout
	assert not final.get("dispatches")


def test_draft_pr_and_gate_on_an_old_head_do_not_hold() -> None:
	for pr in (_ready_pr(draft=True), _ready_pr(commit_oid="d" * 40), _ready_pr(gate_state="PENDING"), _ready_pr(gate_minutes_ago=None)):
		with tempfile.TemporaryDirectory() as tmp:
			proc, final = _run(Path(tmp), _dispatching_state(ready_prs=[pr]))
		assert proc.returncode == 0, proc.stderr
		assert "AUTO_RELEASE_READY_PR_CHECK outcome=clear open_prs=1 ready=0" in proc.stdout, pr
		assert len(final["dispatches"]) == 1, pr


def test_ready_pr_past_bound_dispatches() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _dispatching_state(ready_prs=[_ready_pr(gate_minutes_ago=7 * 60)]))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_READY_PR_CHECK outcome=bound_reached pr=10311 ready_age_hours=7 max=6" in proc.stdout
	assert "ready_pr_pending" not in proc.stdout
	assert f"AUTO_RELEASE_DISPATCHED sha={TIP}" in proc.stdout
	assert len(final["dispatches"]) == 1


def test_ready_pr_without_a_readable_time_does_not_hold() -> None:
	pr = _ready_pr()
	pr["commits"]["nodes"][0]["commit"]["status"]["context"]["createdAt"] = "garbage"
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _dispatching_state(ready_prs=[pr]))
	assert "AUTO_RELEASE_READY_PR_CHECK outcome=bound_reached pr=10311 ready_age_hours=unknown max=6" in proc.stdout
	assert len(final["dispatches"]) == 1


def test_ready_pr_check_read_failure_fails_open() -> None:
	for overrides in ({"graphql_error": True}, {"graphql_response": {"errors": [{"message": "x"}], "data": None}}):
		with tempfile.TemporaryDirectory() as tmp:
			proc, final = _run(Path(tmp), _dispatching_state(ready_prs=[_ready_pr()], **overrides))
		assert proc.returncode == 0, proc.stderr
		assert "::warning::AUTO_RELEASE_READY_PR_CHECK outcome=read_failed" in proc.stdout, overrides
		assert len(final["dispatches"]) == 1, overrides


def test_ready_pr_check_zero_disables_and_invalid_uses_the_default() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _dispatching_state(ready_prs=[_ready_pr()]), env={"AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS": "0"})
	assert "AUTO_RELEASE_READY_PR_CHECK outcome=disabled" in proc.stdout
	assert not final.get("graphql_calls")
	assert len(final["dispatches"]) == 1
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _dispatching_state(ready_prs=[_ready_pr()]), env={"AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS": "x"})
	assert "AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS is not a non-negative integer of at most 5 digits; using 6." in proc.stdout
	assert "max_hours=6" in proc.stdout
	assert not final.get("dispatches")


def test_earlier_skips_make_no_graphql_read() -> None:
	runs = [{"id": 1, "status": "in_progress", "conclusion": None, "head_sha": TIP, "head_branch": "stable", "created_at": _minutes_ago(10)}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _dispatching_state(runs=runs, ready_prs=[_ready_pr()]))
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout
	assert not final.get("graphql_calls")


def test_ready_to_merge_label_on_the_linked_issue_skips_dispatch() -> None:
	# The pipeline labels linked issues ai:ready-to-merge, not the PR.
	pr = _ready_pr(gate_minutes_ago=None)
	pr["closingIssuesReferences"] = {"nodes": [{"labels": {"nodes": [{"name": "ai:ready-to-merge"}]},
		"timelineItems": {"nodes": [{"createdAt": _minutes_ago(40), "label": {"name": "ai:ready-to-merge"}}]}}]}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _dispatching_state(ready_prs=[pr]))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_SKIPPED reason=ready_pr_pending pr=10311" in proc.stdout
	assert "signal=label ready_age_min=40 " in proc.stdout
	assert not final.get("dispatches")
	assert "closingIssuesReferences" in final["graphql_calls"][0]["query"]


def test_armed_auto_merge_skips_dispatch() -> None:
	# GitHub completes an armed auto-merge without passing the merge hold.
	pr = _ready_pr(gate_minutes_ago=None)
	pr["autoMergeRequest"] = {"enabledAt": _minutes_ago(25)}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _dispatching_state(ready_prs=[pr]))
	assert "AUTO_RELEASE_SKIPPED reason=ready_pr_pending pr=10311" in proc.stdout
	assert "signal=auto_merge ready_age_min=25 " in proc.stdout
	assert not final.get("dispatches")


def test_reposted_head_gate_cannot_reset_the_bound() -> None:
	# Every review round re-posts head-gate success on the same head; the head
	# commit's committedDate anchors the age, so the bound still ends the hold.
	pr = _ready_pr(gate_minutes_ago=5)
	pr["commits"]["nodes"][0]["commit"]["committedDate"] = _minutes_ago(7 * 60)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _dispatching_state(ready_prs=[pr]))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_READY_PR_CHECK outcome=bound_reached pr=10311 ready_age_hours=7 max=6" in proc.stdout
	assert "ready_pr_pending" not in proc.stdout
	assert len(final["dispatches"]) == 1
	# A head committed after the status (clock skew) keeps the status time.
	pr["commits"]["nodes"][0]["commit"]["committedDate"] = _minutes_ago(1)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _dispatching_state(ready_prs=[pr]))
	assert "signal=head_gate ready_age_min=5 " in proc.stdout
	assert not final.get("dispatches")


def test_offset_committed_date_still_floors_a_reposted_head_gate() -> None:
	# committedDate is a GitTimestamp in the committer offset; a +02:00 value
	# must still floor a freshly re-posted head-gate status at the old head.
	committed = (datetime.now(timezone(timedelta(hours=2))) - timedelta(hours=7)).strftime("%Y-%m-%dT%H:%M:%S+02:00")
	pr = _ready_pr(gate_minutes_ago=5)
	pr["commits"]["nodes"][0]["commit"]["committedDate"] = committed
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _dispatching_state(ready_prs=[pr]))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_READY_PR_CHECK outcome=bound_reached pr=10311 ready_age_hours=7 max=6" in proc.stdout
	assert "ready_pr_pending" not in proc.stdout
	assert len(final["dispatches"]) == 1


def test_fresh_label_or_auto_merge_on_an_old_head_still_holds() -> None:
	# The committedDate floor applies to the head-gate time only: a PR armed or
	# labelled 10 minutes ago on a 7-hour-old head is ready for 10 minutes.
	armed = _ready_pr(gate_minutes_ago=None)
	armed["autoMergeRequest"] = {"enabledAt": _minutes_ago(10)}
	labelled = _ready_pr(gate_minutes_ago=None, label_minutes_ago=10)
	for pr, signal in ((armed, "auto_merge"), (labelled, "label")):
		pr["commits"]["nodes"][0]["commit"]["committedDate"] = _minutes_ago(7 * 60)
		with tempfile.TemporaryDirectory() as tmp:
			proc, final = _run(Path(tmp), _dispatching_state(ready_prs=[pr]))
		assert proc.returncode == 0, proc.stderr
		assert f"reason=ready_pr_pending pr=10311 head={READY_HEAD} signal={signal} ready_age_min=10 " in proc.stdout, signal
		assert not final.get("dispatches"), signal


def _page(nodes: list[dict], *, has_next: bool, cursor: str | None = None) -> dict:
	return {"data": {"repository": {"pullRequests": {"pageInfo": {"hasNextPage": has_next, "endCursor": cursor}, "nodes": nodes}}}}


def test_ready_pr_on_a_later_page_skips_dispatch() -> None:
	idle = _ready_pr(10, gate_minutes_ago=None)
	pages = [_page([idle], has_next=True, cursor="Y3Vyc29yOjUw"), _page([_ready_pr(10311)], has_next=False)]
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _dispatching_state(graphql_pages=pages))
	assert "AUTO_RELEASE_SKIPPED reason=ready_pr_pending pr=10311" in proc.stdout
	assert not final.get("dispatches")
	assert len(final["graphql_calls"]) == 2
	assert "after" not in final["graphql_calls"][0]
	assert final["graphql_calls"][1]["after"] == "Y3Vyc29yOjUw"


def test_ready_pr_listing_paging_is_bounded() -> None:
	idle = _ready_pr(10, gate_minutes_ago=None)
	pages = [_page([idle], has_next=True, cursor="Y3Vyc29y")]
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _dispatching_state(graphql_pages=pages))
	assert len(final["graphql_calls"]) == 4
	assert "::warning::AUTO_RELEASE_READY_PR_CHECK listing truncated after 4 page(s)" in proc.stdout
	assert "AUTO_RELEASE_READY_PR_CHECK outcome=clear open_prs=4 ready=0 truncated=true" in proc.stdout
	assert len(final["dispatches"]) == 1


STALE_RUN = 46234788999


def _stale_gate(status: str = "in_progress", branch: str = "stable") -> dict:
	return {"id": STALE_RUN, "status": status, "conclusion": None, "head_sha": "8" * 40, "head_branch": branch,
		"display_title": "Test & Mark Stable Release", "created_at": _minutes_ago(180)}


def _release_job(status: str = "completed", conclusion: str | None = "failure") -> list[dict]:
	return [{"id": 1, "name": "validate", "status": "completed", "conclusion": "success"},
		{"id": 2, "name": "release", "status": status, "conclusion": conclusion}]


def test_stale_tip_retry_excludes_verified_run() -> None:
	state = _dispatching_state(runs=[_stale_gate()], window_jobs={str(STALE_RUN): _release_job()})
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state, env={"AUTO_RELEASE_STALE_TIP_RUN_ID": str(STALE_RUN)})
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_STALE_TIP_RETRY outcome=excluded run={STALE_RUN}" in proc.stdout
	assert "release_in_flight" not in proc.stdout
	assert f"AUTO_RELEASE_DISPATCHED sha={TIP}" in proc.stdout
	assert final["window_jobs_reads"] == [f"repos/owner/repo/actions/runs/{STALE_RUN}/jobs?per_page=100"]


def test_stale_tip_retry_accepts_an_in_progress_release_job_with_the_failed_stale_tip_step() -> None:
	# The dispatch comes from the release job's own last step, so the job is
	# usually still in_progress when the tick reads it.
	for step_name in ("Assemble changelog fragments", "Tag version and update stable pointer"):
		jobs = _release_job("in_progress", None)
		jobs[1]["steps"] = [{"name": "Set up job", "status": "completed", "conclusion": "success"},
			{"name": step_name, "status": "completed", "conclusion": "failure"},
			{"name": "Retry the release check after a stale tip", "status": "in_progress", "conclusion": None}]
		state = _dispatching_state(runs=[_stale_gate()], window_jobs={str(STALE_RUN): jobs})
		with tempfile.TemporaryDirectory() as tmp:
			proc, final = _run(Path(tmp), state, env={"AUTO_RELEASE_STALE_TIP_RUN_ID": str(STALE_RUN)})
		assert f"AUTO_RELEASE_STALE_TIP_RETRY outcome=excluded run={STALE_RUN}" in proc.stdout, step_name
		assert len(final["dispatches"]) == 1, step_name
	# A failed step elsewhere in a running release job does not verify it.
	jobs = _release_job("in_progress", None)
	jobs[1]["steps"] = [{"name": "Create GitHub Release", "status": "completed", "conclusion": "failure"}]
	state = _dispatching_state(runs=[_stale_gate()], window_jobs={str(STALE_RUN): jobs})
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state, env={"AUTO_RELEASE_STALE_TIP_RUN_ID": str(STALE_RUN)})
	assert "reason=release_not_failed" in proc.stdout
	assert not final.get("dispatches")


def test_stale_tip_retry_still_counts_other_active_runs() -> None:
	other = {"id": 5, "status": "queued", "conclusion": None, "head_sha": TIP, "head_branch": "main", "created_at": _minutes_ago(5)}
	state = _dispatching_state(runs=[_stale_gate(), other], window_jobs={str(STALE_RUN): _release_job()})
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), state, env={"AUTO_RELEASE_STALE_TIP_RUN_ID": str(STALE_RUN)})
	assert "AUTO_RELEASE_STALE_TIP_RETRY outcome=excluded" in proc.stdout
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout
	assert not final.get("dispatches")


def test_stale_tip_retry_refuses_unverified_runs() -> None:
	cases = (
		("abc", [_stale_gate()], _release_job(), "run=invalid reason=invalid_id", False),
		(str(STALE_RUN), [_stale_gate()], _release_job("in_progress", None), "reason=release_not_failed", True),
		(str(STALE_RUN), [_stale_gate()], _release_job("completed", "success"), "reason=release_not_failed", True),
		(str(STALE_RUN), [_stale_gate(branch="main")], _release_job(), "reason=other_branch", False),
		("999", [_stale_gate()], _release_job(), "run=999 reason=not_listed", False),
	)
	for run_id, runs, jobs, reason, jobs_read in cases:
		state = _dispatching_state(runs=runs, window_jobs={str(STALE_RUN): jobs})
		with tempfile.TemporaryDirectory() as tmp:
			proc, final = _run(Path(tmp), state, env={"AUTO_RELEASE_STALE_TIP_RUN_ID": run_id})
		assert proc.returncode == 0, proc.stderr
		assert "AUTO_RELEASE_STALE_TIP_RETRY outcome=not_excluded" in proc.stdout and reason in proc.stdout, (run_id, reason, proc.stdout)
		assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout, reason
		assert not final.get("dispatches"), reason
		assert bool(final.get("window_jobs_reads")) is jobs_read, reason


def test_stale_tip_retry_completed_run_is_not_active_and_jobs_failure_fails_closed() -> None:
	done = _stale_gate(status="completed")
	done["conclusion"] = "failure"
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _dispatching_state(runs=[done]), env={"AUTO_RELEASE_STALE_TIP_RUN_ID": str(STALE_RUN)})
	assert f"AUTO_RELEASE_STALE_TIP_RETRY outcome=not_excluded run={STALE_RUN} reason=not_active" in proc.stdout
	assert not final.get("window_jobs_reads")
	with tempfile.TemporaryDirectory() as tmp:
		proc, final = _run(Path(tmp), _dispatching_state(runs=[_stale_gate()], window_jobs_error=True), env={"AUTO_RELEASE_STALE_TIP_RUN_ID": str(STALE_RUN)})
	assert "reason=jobs_unreadable" in proc.stdout
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout


def test_workflow_passes_the_ready_pr_bound_and_the_stale_tip_input() -> None:
	wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	stale_input = wf["on"]["workflow_dispatch"]["inputs"]["stale_tip_run_id"]
	assert stale_input["type"] == "string" and stale_input["required"] is False and stale_input["default"] == ""
	run_step = next(s for s in wf["jobs"]["release-check"]["steps"] if "run" in s)
	assert run_step["env"]["AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS"] == "${{ vars.AUTO_RELEASE_STABLE_READY_PR_MAX_HOURS || '6' }}"
	assert run_step["env"]["AUTO_RELEASE_STALE_TIP_RUN_ID"] == "${{ inputs.stale_tip_run_id || '' }}"
	assert "stale_tip" not in run_step["run"]
	assert set(wf["on"]) == {"schedule", "workflow_dispatch"}, "no new trigger"
	assert list(wf["jobs"]) == ["release-check"], "no new job"


# The wedged-queued guard contract cases (issue #9473) live in
# tests/test_zombie_queued_guard_contract.py and are collected here, since CI
# already runs this file and ci.yml was outside that issue's file grant. A
# name clash would hide a test, so it fails loudly.
def _collect_zombie_queued_guard_contract_cases() -> None:
	import importlib.util

	spec = importlib.util.spec_from_file_location(
		"zombie_queued_guard_contract_cases",
		Path(__file__).resolve().parent / "test_zombie_queued_guard_contract.py",
	)
	cases = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(cases)
	for case_name, case in sorted(vars(cases).items()):
		if not case_name.startswith("test_") or not callable(case):
			continue
		assert case_name not in globals(), case_name
		globals()[case_name] = case


_collect_zombie_queued_guard_contract_cases()


# --- Forward-merge retry (issue #10363) -------------------------------------
# A forward-merge run cancelled inside its checkout is not retried by its own
# triggers. Each tick dispatches forward-merge-stable-to-main.yml on main once
# when the stable tip is not in main, no forward-merge run is active and no
# open forward-merge PR carries the tip. The release decision never changes.

FORWARD_DISPATCH = ["forward-merge-stable-to-main.yml", "--repo", "owner/repo", "--ref", "refs/heads/main"]


def _fm_pr(number: int, head_sha: str, *, repo: str = "owner/repo", ref: str | None = None) -> dict:
	return {
		"number": number,
		"head": {"sha": head_sha, "ref": ref or f"auto/forward-merge-stable-{number}-1", "repo": {"full_name": repo}},
	}


def test_forward_merge_retry_dispatches_when_stable_is_not_in_main() -> None:
	for status in ("ahead", "diverged"):
		with tempfile.TemporaryDirectory() as tmp:
			proc, state = _run(Path(tmp), _state(forward_compare_status=status))
		assert proc.returncode == 0, proc.stderr
		assert state["forward_dispatches"] == [FORWARD_DISPATCH], status
		assert f"AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=dispatched stable={TIP} base=main compare={status}" in proc.stdout
		# The 2026-11-29 case: the tag is current, so the release still skips.
		assert f"AUTO_RELEASE_SKIPPED reason=up_to_date sha={TIP}" in proc.stdout
		assert not state.get("dispatches")
		assert "dispatched=false" in state["github_output"]
		assert state["forward_compares"] == [f"repos/owner/repo/compare/main...{TIP}"]


def test_forward_merge_retry_keeps_the_release_dispatch() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, forward_compare_status="ahead"))
	assert proc.returncode == 0, proc.stderr
	assert state["forward_dispatches"] == [FORWARD_DISPATCH]
	assert state["dispatches"] == [["test-and-mark-stable.yml", "--repo", "owner/repo", "--ref", "refs/heads/stable"]]
	assert "dispatched=true" in state["github_output"]


def test_forward_merge_retry_not_needed_when_stable_is_in_main() -> None:
	for status in ("behind", "identical"):
		with tempfile.TemporaryDirectory() as tmp:
			proc, state = _run(Path(tmp), _state(forward_compare_status=status))
		assert proc.returncode == 0, proc.stderr
		assert f"AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=not_needed stable={TIP} base=main compare={status}" in proc.stdout
		assert not state.get("forward_dispatches"), status
		assert not any("forward-merge-stable-to-main.yml/runs" in " ".join(c) for c in state["calls"]), status
		assert not state.get("pull_reads"), status


def test_forward_merge_retry_skips_while_a_run_is_in_flight() -> None:
	for run_status in ("queued", "in_progress"):
		runs = [{"id": 7, "status": run_status, "conclusion": None, "created_at": _hours_ago(0)}]
		with tempfile.TemporaryDirectory() as tmp:
			proc, state = _run(Path(tmp), _state(forward_compare_status="ahead", forward_merge_runs=runs))
		assert proc.returncode == 0, proc.stderr
		assert f"AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=skipped reason=run_in_flight active_runs=1 stable={TIP}" in proc.stdout
		assert not state.get("forward_dispatches"), run_status
		assert not state.get("pull_reads"), run_status


def test_forward_merge_retry_ignores_a_wedged_queued_run() -> None:
	runs = [{"id": 7, "status": "queued", "conclusion": None, "created_at": _hours_ago(48)}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(forward_compare_status="ahead", forward_merge_runs=runs))
	assert proc.returncode == 0, proc.stderr
	assert state["forward_dispatches"] == [FORWARD_DISPATCH]


def test_forward_merge_retry_skips_when_an_open_pr_carries_the_tip() -> None:
	merge_head = "5" * 40
	cases = [
		([_fm_pr(10336, TIP)], {}),
		([_fm_pr(10336, merge_head)], {merge_head: "ahead"}),
		([_fm_pr(10336, merge_head)], {merge_head: "identical"}),
	]
	for prs, pr_compare in cases:
		with tempfile.TemporaryDirectory() as tmp:
			proc, state = _run(Path(tmp), _state(forward_compare_status="ahead", open_prs=prs, pr_compare=pr_compare))
		assert proc.returncode == 0, proc.stderr
		assert f"AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=skipped reason=pr_open pr=10336 stable={TIP}" in proc.stdout
		assert not state.get("forward_dispatches"), pr_compare
	assert state["pull_reads"][0][1:] == ["--paginate"]


def test_forward_merge_retry_dispatches_past_an_older_or_fork_pr() -> None:
	older = "6" * 40
	prs = [
		_fm_pr(10336, older),
		_fm_pr(10400, TIP, repo="someone/fork"),
		_fm_pr(10401, TIP, ref="feature/other"),
	]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(forward_compare_status="ahead", open_prs=prs, pr_compare={older: "behind"}))
	assert proc.returncode == 0, proc.stderr
	assert state["forward_dispatches"] == [FORWARD_DISPATCH]
	# Only the same-repository forward-merge PR was compared.
	assert state["pr_compares"] == [f"repos/owner/repo/compare/{TIP}...{older}"]


def test_forward_merge_retry_failed_pr_compare_does_not_count_as_carrying() -> None:
	head = "7" * 40
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(forward_compare_status="ahead", open_prs=[_fm_pr(10336, head)], pr_compare_errors=[head]))
	assert proc.returncode == 0, proc.stderr
	assert state["forward_dispatches"] == [FORWARD_DISPATCH]


def test_forward_merge_retry_compares_at_most_five_prs() -> None:
	prs = [_fm_pr(20000 + i, f"{i:x}" * 40) for i in range(2, 10)]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(forward_compare_status="ahead", open_prs=prs))
	assert proc.returncode == 0, proc.stderr
	assert len(state["pr_compares"]) == 5
	assert state["forward_dispatches"] == [FORWARD_DISPATCH]


def test_forward_merge_retry_read_failures_fail_closed() -> None:
	cases = [
		({"forward_compare_error": True}, "compare"),
		({"forward_compare_status": "weird"}, "compare"),
		({"forward_compare_status": "ahead", "forward_runs_error": True}, "runs"),
		({"forward_compare_status": "ahead", "pulls_error": True}, "pulls"),
	]
	for overrides, lookup in cases:
		with tempfile.TemporaryDirectory() as tmp:
			proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, **overrides))
		assert proc.returncode == 0, proc.stderr
		assert f"AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=skipped reason=read_failed lookup={lookup} stable={TIP}" in proc.stdout, lookup
		assert not state.get("forward_dispatches"), lookup
		# The release decision is unaffected.
		assert f"AUTO_RELEASE_DISPATCHED sha={TIP}" in proc.stdout, lookup


def test_forward_merge_retry_dispatch_failure_warns_and_release_goes_on() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, forward_compare_status="ahead", forward_dispatch_error=True))
	assert proc.returncode == 0, proc.stderr
	assert f"::warning::AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=dispatch_failed stable={TIP} base=main" in proc.stdout
	assert len(state["dispatches"]) == 1


def test_forward_merge_retry_kill_switch() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(forward_compare_status="ahead"), env={"AUTO_RELEASE_FORWARD_MERGE_RETRY_ENABLED": "false"})
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_FORWARD_MERGE_RETRY outcome=disabled" in proc.stdout
	assert not state.get("forward_compares")
	assert not state.get("forward_dispatches")


def test_forward_merge_retry_does_not_run_during_a_stable_hold() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(forward_compare_status="ahead", stable_hold="active"))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_FORWARD_MERGE_RETRY" not in proc.stdout
	assert not state.get("forward_dispatches")


# --- Pending-fixes line (issue #11681) ---------------------------------------

FIXED_MARKER = "<!-- changelog: fixed -->"


def _write_fragments(tmp: Path, fragments: dict[str, str]) -> None:
	frag_dir = tmp / "changelog.d"
	frag_dir.mkdir(exist_ok=True)
	for name, content in fragments.items():
		(frag_dir / name).write_text(content, encoding="utf-8")


def _pending_lines(stdout: str) -> list[str]:
	return [line for line in stdout.splitlines() if line.startswith("AUTO_RELEASE_PENDING_FIXES")]


def test_pending_fixes_line_lists_only_fixed_numeric_refs() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		tmp_path = Path(tmp)
		_write_fragments(
			tmp_path,
			{
				"11620-tg-peel.md": FIXED_MARKER + "\n- fix one\n",
				"11536-deadline.md": FIXED_MARKER + "\r\n- fix two\r\n",
				"11536-second.md": FIXED_MARKER + "\n- fix two again\n",
				"wfopt-2026-12-21-x.md": FIXED_MARKER,
				"11000-x.md": "<!-- changelog: changed -->\n- changed\n",
				"9999-x.md": "- no marker\n",
				"12000-x.md": "\n" + FIXED_MARKER + "\n- late marker\n",
				"README.md": "# fragments\n",
				"13000-x.txt": FIXED_MARKER + "\n",
			},
		)
		proc, state = _run(tmp_path, _state())
	assert proc.returncode == 0, proc.stderr
	assert _pending_lines(proc.stdout) == ["AUTO_RELEASE_PENDING_FIXES count=4 refs=11536,11620"]
	assert f"AUTO_RELEASE_SKIPPED reason=up_to_date sha={TIP}" in proc.stdout
	assert "PENDING_FIXES" not in state["github_output"]


def test_pending_fixes_line_caps_refs_at_twenty() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		tmp_path = Path(tmp)
		_write_fragments(tmp_path, {f"{n}-x.md": FIXED_MARKER + "\n- fix\n" for n in range(100, 125)})
		proc, _ = _run(tmp_path, _state())
	assert proc.returncode == 0, proc.stderr
	expected_refs = ",".join(str(n) for n in range(100, 120))
	assert _pending_lines(proc.stdout) == [f"AUTO_RELEASE_PENDING_FIXES count=25 refs={expected_refs} truncated=true"]


def test_pending_fixes_line_missing_directory_is_unknown() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state())
	assert proc.returncode == 0, proc.stderr
	assert _pending_lines(proc.stdout) == ["AUTO_RELEASE_PENDING_FIXES count=unknown refs=none"]
	assert proc.stdout.rstrip().splitlines()[-1] == f"AUTO_RELEASE_SKIPPED reason=up_to_date sha={TIP}"
	assert "dispatched=false" in state["github_output"]


def test_pending_fixes_line_on_dispatch_and_skip_ticks_keeps_decisions() -> None:
	cases = [
		(_state(tag_commit="3" * 40), f"AUTO_RELEASE_DISPATCHED sha={TIP}", "dispatched=true", 1),
		(_state(), f"AUTO_RELEASE_SKIPPED reason=up_to_date sha={TIP}", "dispatched=false", 0),
		(_state(stable_hold="active"), "AUTO_RELEASE_SKIPPED reason=stable_hold_active to=v1.45.0", "dispatched=false", 0),
	]
	for tick_state, decision, output_flag, dispatch_count in cases:
		with tempfile.TemporaryDirectory() as tmp:
			tmp_path = Path(tmp)
			_write_fragments(tmp_path, {"11620-tg-peel.md": FIXED_MARKER + "\n- fix\n"})
			proc, state = _run(tmp_path, tick_state)
		assert proc.returncode == 0, proc.stderr
		lines = proc.stdout.splitlines()
		pending = "AUTO_RELEASE_PENDING_FIXES count=1 refs=11620"
		assert _pending_lines(proc.stdout) == [pending]
		assert decision in lines
		assert lines.index(pending) < lines.index(decision)
		assert output_flag in state["github_output"]
		assert "PENDING_FIXES" not in state["github_output"]
		assert len(state.get("dispatches", [])) == dispatch_count
	# The kill switch exits before the line.
	with tempfile.TemporaryDirectory() as tmp:
		tmp_path = Path(tmp)
		_write_fragments(tmp_path, {"11620-tg-peel.md": FIXED_MARKER + "\n"})
		proc, state = _run(tmp_path, _state(), env={"AUTO_RELEASE_STABLE_ENABLED": "false"})
	assert proc.returncode == 0, proc.stderr
	assert _pending_lines(proc.stdout) == []
	assert "AUTO_RELEASE_SKIPPED reason=disabled" in proc.stdout
	assert state.get("calls", []) == []


def test_pending_fixes_line_documented_in_header() -> None:
	text = SCRIPT.read_text(encoding="utf-8")
	assert "AUTO_RELEASE_PENDING_FIXES count=" in text
	assert "auto_release_pending_fixes_report || true" in text


# --- Promote-cycle hold (issue #11980) ----------------------------------------

def test_open_promote_cycle_issue_holds_the_release() -> None:
	issues = [{"number": 42}, {"number": 7}, {"number": 99, "pull_request": {"url": "x"}}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, promote_cycle_issues=issues))
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_SKIPPED reason=promote_cycle_in_flight tracking_issues=7,42\n" in proc.stdout, proc.stdout
	assert not state.get("dispatches")
	assert "dispatched=false" in state["github_output"]
	assert state["promote_cycle_issue_reads"] == ["repos/owner/repo/issues?labels=ai%3Acomprehensive-test-pending&state=open&per_page=100"]


def test_promote_cycle_hold_lists_at_most_ten_issues_and_honours_the_label() -> None:
	issues = [{"number": n} for n in range(20, 8, -1)]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, promote_cycle_issues=issues),
			env={"PROMOTE_CYCLE_TRACKING_LABEL": "custom:label,x"})
	assert proc.returncode == 0, proc.stderr
	assert "AUTO_RELEASE_SKIPPED reason=promote_cycle_in_flight tracking_issues=9,10,11,12,13,14,15,16,17,18\n" in proc.stdout, proc.stdout
	assert state["promote_cycle_issue_reads"] == ["repos/owner/repo/issues?labels=custom%3Alabel%2Cx&state=open&per_page=100"]


def test_only_pull_requests_with_the_label_do_not_hold_the_release() -> None:
	issues = [{"number": 99, "pull_request": {"url": "x"}}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, promote_cycle_issues=issues))
	assert proc.returncode == 0, proc.stderr
	assert f"AUTO_RELEASE_DISPATCHED sha={TIP}" in proc.stdout
	assert len(state["dispatches"]) == 1


def test_promote_cycle_issue_read_failure_fails_closed() -> None:
	for key in ("promote_cycle_issues_error", "promote_cycle_issues_malformed"):
		with tempfile.TemporaryDirectory() as tmp:
			proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, **{key: True}))
		assert proc.returncode == 0, proc.stderr
		assert "AUTO_RELEASE_SKIPPED reason=guard_unavailable lookup=promote_cycle_issues\n" in proc.stdout, proc.stdout
		assert not state.get("dispatches")


def test_promote_cycle_hold_makes_no_read_when_up_to_date_or_in_flight() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(promote_cycle_issues=[{"number": 5}]))
	assert "AUTO_RELEASE_SKIPPED reason=up_to_date" in proc.stdout
	assert not state.get("promote_cycle_issue_reads")
	runs = [{"status": "in_progress", "conclusion": None, "head_sha": TIP, "head_branch": "stable", "created_at": "2026-09-19T00:00:00Z"}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, state = _run(Path(tmp), _state(tag_commit="3" * 40, runs=runs, promote_cycle_issues=[{"number": 5}]))
	assert "AUTO_RELEASE_SKIPPED reason=release_in_flight active_runs=1" in proc.stdout
	assert not state.get("promote_cycle_issue_reads")
