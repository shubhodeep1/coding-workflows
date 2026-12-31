#!/usr/bin/env python3
"""Tests for scripts/promote_main_cycle.sh (the daily promote cycle)."""

from __future__ import annotations

import json
import os
import stat
import re
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "promote_main_cycle.sh"

TIP = "1" * 40
TAG_COMMIT = "2" * 40
OLD_BASELINE = "3" * 40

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
# Release-blocker reporters (Phase 2b): the heal report dispatch.
if args[:3] == ["api", "-X", "POST"] and args[3].endswith("/dispatches"):
    if state.get("heal_dispatch_error"):
        save(); sys.stderr.write("HTTP 403: Resource not accessible by integration\n"); sys.exit(1)
    body = json.loads(Path(args[args.index("--input") + 1]).read_text())
    state.setdefault("heal_dispatches", []).append(body)
    respond({})
if args[:1] == ["api"]:
    method = "GET"
    path = None
    rest = args[1:]
    i = 0
    while i < len(rest):
        a = rest[i]
        if a in ("-X", "--method"):
            method = rest[i + 1]; i += 2; continue
        if a in ("-f", "-F", "--jq", "--input", "-H"):
            i += 2; continue
        if not a.startswith("-") and path is None:
            path = a
        i += 1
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
    # Bounded hold (stuck-states P4): aliased LabeledEvent history batch.
    if path == "graphql":
        import re as _re
        query = next((a[len("query="):] for a in args if a.startswith("query=")), "")
        state.setdefault("graphql_queries", []).append(query)
        if state.get("graphql_error"):
            save(); sys.stderr.write("HTTP 404: Not Found\n"); sys.exit(1)
        repo = {}
        for num in _re.findall(r"i(\d+):issue", query):
            events = state.get("latch_events", {}).get(num, [])
            nodes = [{"createdAt": e["createdAt"], "label": {"name": e["label"]}} for e in events]
            number = int(num) + 1000 if state.get("graphql_wrong_number") else int(num)
            repo["i" + num] = {"number": number, "timelineItems": {"pageInfo": {"hasPreviousPage": bool(state.get("graphql_has_previous"))}, "nodes": nodes}}
        # Release-blocker untrusted-hold check: aliased comments batch.
        for num in _re.findall(r"u(\d+):issue", query):
            repo["u" + num] = {"number": int(num), "comments": {"nodes": state.get("issue_comments_gql", {}).get(num, [])}}
        respond({"data": {"repository": repo}})
    # Pinned mode (phase 3): promote-candidate branch and promote-cycle-frozen tag.
    if path.endswith("/branches/promote-candidate"):
        pin = state.get("pin_branch", "missing")
        if pin == "missing":
            save(); sys.stderr.write("HTTP 404: Not Found\n"); sys.exit(1)
        if pin == "error":
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        respond({"name": "promote-candidate", "protected": pin == "protected"})
    if path.endswith("/git/refs/tags/promote-cycle-frozen"):
        if method == "DELETE":
            state["tag_deletes"] = state.get("tag_deletes", 0) + 1
            respond({})
        state.setdefault("tag_ref_patches", []).append(args)
        respond({})
    if path.endswith("/git/ref/tags/promote-cycle-frozen"):
        if state.get("pin_tag_lookup_error"):
            save(); sys.stderr.write("HTTP 503: Service Unavailable\n"); sys.exit(1)
        if state.get("pin_tag_exists"):
            respond({"object": {"type": "tag", "sha": "8" * 40}})
        save(); sys.stderr.write("HTTP 404: Not Found\n"); sys.exit(1)
    if path.endswith("/git/tags") and method == "POST":
        created = state.setdefault("tag_objects_created", [])
        created.append(args)
        respond({"sha": str(6 + len(created) - 1)[-1] * 40})
    if path.endswith("/git/refs") and method == "POST":
        state.setdefault("ref_creates", []).append(args)
        if state.get("tag_ref_race"):
            save(); sys.stderr.write("HTTP 422: Reference already exists\n"); sys.exit(1)
        if state.get("tag_ref_fail"):
            save(); sys.stderr.write("HTTP 502: Bad Gateway\n"); sys.exit(1)
        respond({})
    if path.endswith("/git/refs/heads/promote-candidate") and method == "PATCH":
        state.setdefault("branch_patches", []).append(args)
        mode = state.get("pin_branch_patch", "ok")
        if mode == "not_ff":
            save(); sys.stderr.write("HTTP 422: Update is not a fast forward\n"); sys.exit(1)
        if mode == "error":
            save(); sys.stderr.write("HTTP 403: Forbidden\n"); sys.exit(1)
        respond({})
    if path.endswith("/git/ref/heads/promote-candidate"):
        respond({"object": {"type": "commit", "sha": state.get("pin_branch_tip", state["main_tip"])}})
    if path.endswith("/git/ref/heads/stable"):
        # The stable BRANCH (#7888); defaults to the stable tag's commit.
        if state.get("stable_branch_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        seq = state.get("stable_branch_sequence")
        if seq:
            n = state.get("stable_branch_reads", 0)
            state["stable_branch_reads"] = n + 1
            respond({"object": {"type": "commit", "sha": seq[min(n, len(seq) - 1)]}})
        respond({"object": {"type": "commit", "sha": state.get("stable_branch_sha", state["tag_commit"])}})
    if path.endswith("/git/ref/heads/main"):
        respond({"object": {"type": "commit", "sha": state["main_tip"]}})
    if path.endswith("/git/ref/tags/stable"):
        if state.get("tag_missing"):
            save(); sys.stderr.write("404\n"); sys.exit(1)
        if state.get("tag_lookup_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        respond({"object": {"type": "tag", "sha": "9" * 40}})
    if "/git/tags/" in path:
        respond({"object": {"type": "commit", "sha": state["tag_commit"]}, "message": state.get("tag_message", "")})
    if "/compare/" in path:
        base = path.split("/compare/")[1].split("...")[0]
        # Issue #10886: a "<base>...<head>" key wins over the base-only key,
        # so a test can tell the stable branch SHA from the bare name.
        full = path.split("/compare/")[1].split("?")[0]
        entry = state.get("compares", {}).get(full, state.get("compares", {}).get(base))
        if entry == "api_error":
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        if entry is None:
            respond({"status": "ahead", "total_commits": 1, "files": [{"filename": "scripts/x.sh"}]})
        respond(entry)
    if path.startswith("search/issues"):
        q = next(a for a in args if a.startswith("q="))
        if "apply-analysis-cycle-baseline-sha:" in q:
            if state.get("baseline_search_error"):
                save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
            respond({"total_count": 1 if state.get("last_cycle_issue") else 0, "items": ([{"number": state["last_cycle_issue"]}] if state.get("last_cycle_issue") else [])})
        respond({"total_count": 0, "items": []})
    if "/issues/" in path and path.endswith("/comments?per_page=100"):
        respond(state.get("cycle_comments", [{"body": "apply-analysis-source-doc: x\napply-analysis-cycle-baseline-sha: " + state.get("last_cycle_baseline", ""), "user": {"login": "github-actions[bot]"}, "author_association": "NONE"}]))
    if "/pulls?" in path:
        # Forward-merge pending alert (#9919): open PRs into main.
        state.setdefault("pulls_reads", []).append(path)
        if state.get("pulls_error"):
            save(); sys.stderr.write("HTTP 404: Not Found\n"); sys.exit(1)
        respond(state.get("open_pulls", []))
    if "/issues?" in path:
        # Promote-cycle P2: the cycle_ended labelled-issues read can fail.
        if state.get("issues_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        labels = state.get("in_flight_labels", {})
        respond([{"number": n, "labels": [{"name": l} for l in labels.get(str(n), [])]} for n in state.get("in_flight", [])])
    if path.endswith("/actions/runs") and "status=queued" in args:
        # Issue #10037: the created-range read of queued runs.
        state.setdefault("window_reads", []).append([a for a in args if "=" in a])
        if state.get("window_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        runs = state.get("window_runs", [])
        respond({"total_count": len(runs), "workflow_runs": runs})
    if "/actions/workflows/internal-orchestrate.yml/runs" in path:
        # Promote-cycle P2: the orchestrator-run check after a dispatch marker.
        state.setdefault("orchestrate_runs_reads", []).append(path)
        if state.get("orchestrate_runs_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        respond({"workflow_runs": state.get("orchestrate_runs", [])})
    if "/actions/workflows/promote-main-to-stable.yml/runs" in path:
        if state.get("self_runs_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        respond({"workflow_runs": state.get("self_runs", [])})
    if "/actions/workflows/test-and-mark-stable.yml/runs" in path and "exclude_pull_requests=true" in path:
        # Issue #11043: the async gate listing (guard 2b, finish check, streak).
        state.setdefault("async_gate_reads", []).append(path)
        if state.get("async_gate_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        respond({"workflow_runs": state.get("async_gate_runs", [])})
    if "/actions/runs/" in path and "/artifacts" in path:
        # Issue #11043: the start run's promote-cycle-state artifact.
        state.setdefault("artifact_reads", []).append(path)
        if state.get("artifacts_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        respond({"total_count": len(state.get("artifacts", [])), "artifacts": state.get("artifacts", [])})
    if "/actions/workflows/test-and-mark-stable.yml/runs" in path and "event=workflow_dispatch" not in path:
        # The idle check before dispatch (any branch, any event).
        itick = state.get("gate_idle_tick", 0)
        state["gate_idle_tick"] = itick + 1
        iseq = state.get("gate_idle_sequence") or []
        respond({"workflow_runs": iseq[min(itick, len(iseq) - 1)] if iseq else []})
    if "/actions/workflows/test-and-mark-stable.yml/runs" in path:
        tick = state.get("gate_tick", 0)
        state["gate_tick"] = tick + 1
        seq = state.get("gate_runs_sequence") or []
        runs = seq[min(tick, len(seq) - 1)] if seq else []
        respond({"workflow_runs": runs})
    if "/actions/runs/" in path and "/jobs" in path and path.split("/actions/runs/")[1].split("/")[0] in state.get("self_run_jobs", {}):
        # Release-blocker streak check: an earlier cycle run's jobs.
        state.setdefault("self_jobs_reads", []).append(path)
        respond(state["self_run_jobs"][path.split("/actions/runs/")[1].split("/")[0]])
    if "/actions/runs/" in path and "/jobs" in path and path.split("/actions/runs/")[1].split("/")[0] in state.get("rw_gate_jobs", {}):
        # Issue #10987: a cancelled gate run read by the runner-wait bound.
        state.setdefault("rw_jobs_reads", []).append(path)
        rw_entry = state["rw_gate_jobs"][path.split("/actions/runs/")[1].split("/")[0]]
        if rw_entry == "error":
            save(); sys.stderr.write("HTTP 503: Service Unavailable\n"); sys.exit(1)
        respond(rw_entry)
    if "/actions/runs/" in path and "/jobs" in path and (path.split("/actions/runs/")[1].split("/")[0] in state.get("window_jobs", {})
            or any(str(r.get("id")) == path.split("/actions/runs/")[1].split("/")[0] for r in state.get("window_runs", []))):
        # Issue #10181: a runner-wait candidate run's jobs. A window run
        # without a window_jobs entry gets one queued job created with the
        # run; [] means the run has no jobs (concurrency hold).
        state.setdefault("window_jobs_reads", []).append(path)
        if state.get("window_jobs_error"):
            save(); sys.stderr.write("HTTP 503\n"); sys.exit(1)
        run_id = path.split("/actions/runs/")[1].split("/")[0]
        jobs = state.get("window_jobs", {}).get(run_id)
        if jobs is None:
            run = next((r for r in state.get("window_runs", []) if str(r.get("id")) == run_id), None)
            jobs = [{"id": 1, "status": "queued", "created_at": run["created_at"]}] if run else []
        respond({"total_count": len(jobs), "jobs": jobs})
    if "/actions/jobs/" in path and path.endswith("/logs"):
        state.setdefault("log_reads", []).append(path)
        if state.get("job_logs_error"):
            save(); sys.stderr.write("HTTP 410: Gone\n"); sys.exit(1)
        save()
        sys.stdout.write(state.get("job_logs", {}).get(path.split("/actions/jobs/")[1].split("/")[0], ""))
        sys.exit(0)
    # Issue #11869: check-run annotations of a cancelled gate job ([] by default).
    if "/check-runs/" in path and "/annotations" in path:
        state.setdefault("annotation_reads", []).append(path)
        if state.get("annotations_error"):
            save(); sys.stderr.write("HTTP 503: Service Unavailable\n"); sys.exit(1)
        respond(state.get("check_run_annotations", {}).get(path.split("/check-runs/")[1].split("/")[0], []))
    # Issue #10924: the gate cancel after the gate wait ran out.
    if path.endswith("/cancel") and method == "POST":
        state.setdefault("gate_cancels", []).append(path)
        if not state.get("gate_cancel_ok"):
            save(); sys.stderr.write("HTTP 409: Conflict\n"); sys.exit(1)
        respond({})
    # Issue #10924: the one gate-run read after a refused cancel.
    if state.get("gate_run_get") is not None and path.endswith("/actions/runs/" + str(state["gate_run_get"].get("id"))):
        state.setdefault("gate_run_gets", []).append(path)
        respond(state["gate_run_get"])
    if "/actions/runs/" in path and "/jobs" in path:
        state.setdefault("jobs_reads", []).append(path)
        if state.get("gate_jobs_error"):
            save(); sys.stderr.write("HTTP 404: Not Found\n"); sys.exit(1)
        respond(state.get("gate_jobs", {"jobs": []}))
    save(); sys.stderr.write("unexpected api path " + path + "\n"); sys.exit(1)
if args[:2] == ["run", "download"]:
    # Issue #11043: the finish run downloads the start run's state artifact.
    state.setdefault("downloads", []).append(args[2:])
    if state.get("download_error") or "download_state" not in state:
        save(); sys.stderr.write("no valid artifacts found to download\n"); sys.exit(1)
    out_dir = Path(args[args.index("--dir") + 1])
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "promote-cycle-state.json").write_text(json.dumps(state["download_state"]))
    save(); sys.exit(0)
if args[:2] == ["workflow", "run"]:
    if state.get("workflow_run_error"):
        save(); sys.stderr.write("HTTP 500\n"); sys.exit(1)
    state.setdefault("dispatches", []).append(args[2:])
    save(); sys.exit(0)
save(); sys.stderr.write("unexpected gh call " + " ".join(args) + "\n"); sys.exit(1)
'''

STUB_DISPATCHER = r'''#!/usr/bin/env bash
set -euo pipefail
# Issue #11400: the hold guard's stall check (stall-check-only mode).
if [ "${APPLY_ANALYSIS_STALL_CHECK_ONLY:-false}" = "true" ]; then
  if [ -n "${STUB_STALL_CHECK_LOG:-}" ]; then
    printf '%s\n' "${APPLY_ANALYSIS_STALL_CHECK_ISSUES:-}" >> "${STUB_STALL_CHECK_LOG}"
  fi
  if [ -n "${STUB_STALL_CHECK_LINE:-}" ]; then
    echo "${STUB_STALL_CHECK_LINE}"
  fi
  exit 0
fi
if [ "${APPLY_ANALYSIS_LIST_ONLY:-false}" = "true" ]; then
  echo "APPLY_ANALYSIS_CANDIDATES count=${STUB_CANDIDATES:-2} docs=a,b${STUB_CANDIDATES_SUFFIX:-}"
  exit 0
fi
env | grep -E '^(APPLY_ANALYSIS_|GITHUB_SHA)' | sort > "${STUB_ENV_OUT}"
if [ "${STUB_DISPATCH_OUTCOME:-dispatched}" = "dispatched" ]; then
  echo "APPLY_ANALYSIS_DISPATCHED doc=analysis/workflow-optimization-2026-08-30.md role=${APPLY_ANALYSIS_ROLE}"
else
  echo "APPLY_ANALYSIS_SKIPPED reason=all_docs_processed"
fi
'''


MOCK_GIT = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
state_path = Path(os.environ["MOCK_GH_STATE"])
state = json.loads(state_path.read_text())
args = sys.argv[1:]
state.setdefault("git_calls", []).append(args)
if args[:1] == ["fetch"] and state.get("git_fetch_fail"):
    state_path.write_text(json.dumps(state))
    sys.stderr.write("fatal: simulated fetch failure\\n")
    sys.exit(1)
if args[:1] == ["checkout"]:
    state["git_head"] = args[-1]
if args[:2] == ["rev-parse", "HEAD"]:
    sys.stdout.write(state.get("git_head", "1" * 40) + "\\n")
if args[:2] == ["rev-parse", "--is-shallow-repository"]:
    sys.stdout.write(state.get("git_shallow", "true") + "\\n")
state_path.write_text(json.dumps(state))
sys.exit(0)
"""

# Stands in for scripts/operator_step_issue.py (PROMOTE_CYCLE_OPERATOR_STEP_HELPER).
STUB_TICK_HELPER = r'''#!/usr/bin/env python3
import json, os, sys
with open(os.environ["STUB_TICK_ARGS_OUT"], "a", encoding="utf-8") as out:
    out.write(json.dumps(sys.argv[1:]) + "\n")
if os.environ.get("STUB_TICK_FAIL") == "1":
    print(json.dumps({"error": "simulated tick failure"}))
    sys.exit(2)
print(json.dumps({"issue": 5, "ticked": ["pr-1"], "skipped": {}}))
'''


MOCK_CURL = r'''#!/usr/bin/env python3
import json, os, sys
with open(os.environ["MOCK_CURL_LOG"], "a", encoding="utf-8") as out:
    out.write(json.dumps(sys.argv[1:]) + "\n")
sys.stdout.write(json.dumps({"ok": True, "result": {"message_id": 1}}))
'''


def _run(tmp: Path, state: dict, env: dict[str, str] | None = None, script: Path = SCRIPT) -> tuple[subprocess.CompletedProcess[str], dict, Path]:
	bin_dir = tmp / "bin"
	bin_dir.mkdir()
	(bin_dir / "gh").write_text(MOCK_GH, encoding="utf-8")
	(bin_dir / "gh").chmod(0o755)
	# The script only touches git when the smoke gate tested a newer commit
	# than the tip it started from; never let a test move the real checkout.
	(bin_dir / "git").write_text(MOCK_GIT, encoding="utf-8")
	(bin_dir / "git").chmod(0o755)
	stub = tmp / "dispatcher_stub.sh"
	stub.write_text(STUB_DISPATCHER, encoding="utf-8")
	stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
	env_out = tmp / "dispatcher_env.txt"
	tick_helper = tmp / "operator_step_stub.py"
	tick_helper.write_text(STUB_TICK_HELPER, encoding="utf-8")
	tick_args_out = tmp / "tick_args.jsonl"
	state_file = tmp / "state.json"
	base_state = {"main_tip": TIP, "tag_commit": TAG_COMMIT, "self_runs": [], "compares": {}}
	base_state.update(state)
	state_file.write_text(json.dumps(base_state), encoding="utf-8")
	output_file = tmp / "out.txt"
	output_file.write_text("", encoding="utf-8")
	run_env = os.environ.copy()
	run_env.update(
		{
			"PATH": f"{bin_dir}:{run_env['PATH']}",
			"MOCK_GH_STATE": str(state_file),
			"GITHUB_REPOSITORY": "owner/repo",
			"GH_TOKEN": "x",
			"GITHUB_RUN_ID": "777",
			"GITHUB_OUTPUT": str(output_file),
			"APPLY_ANALYSIS_DISPATCHER": str(stub),
			"STUB_ENV_OUT": str(env_out),
			"PROMOTE_CYCLE_OPERATOR_STEP_HELPER": str(tick_helper),
			"STUB_TICK_ARGS_OUT": str(tick_args_out),
			"PROMOTE_CYCLE_GATE_POLL_SECS": "1",
			"PROMOTE_CYCLE_GATE_WAIT_SECS": "6",
			"PROMOTE_CYCLE_GATE_IDLE_WAIT_SECS": "6",
			# Issue #11043: the switch defaults to true in the script; these
			# cases cover the in-job wait, the async tests opt in.
			"PROMOTE_CYCLE_ASYNC_GATE_ENABLED": "false",
			"PYTHONDONTWRITEBYTECODE": "1",
			"RELEASE_BLOCKER_HEAL_PY": str(REPO_ROOT / "scripts" / "workflow_failure_heal.py"),
		}
	)
	for key in (
		"BASH_ENV", "ENV", "TG_BOT_SECRET", "TG_ADMIN_CHAT_ID", "TG_CHAT_ID", "ALERT_MSG_LEVEL", "SUPPORT_SCRIPTS_DIR",
		"ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN", "GITHUB_WORKFLOW", "GITHUB_RUN_ATTEMPT",
		"RELEASE_BLOCKER_HEAL_ENABLED", "RELEASE_BLOCKER_CYCLE_SKIP_STREAK", "RELEASE_BLOCKER_UNTRUSTED_HOLD_SECS", "RELEASE_BLOCKER_CYCLE_STALE_SECS",
		"PROMOTE_CYCLE_FINISH_CHECK_ONLY", "PROMOTE_CYCLE_FINISH_GATE_RUN", "PROMOTE_CYCLE_GATE_MAX_HOURS", "PROMOTE_CYCLE_STATE_DIR", "RUNNER_TEMP",
		"PROMOTE_STABLE_LAG_WARN_HOURS",
	):
		run_env.pop(key, None)
	# Pin alert inbox capture off (project #9394 ships capture_enabled=true):
	# capture would add an alert-inbox repository_dispatch curl call to
	# tg_posts, and these tests assert on Telegram posts only. SUPPORT_ROOT_DIR
	# is the first trusted root alert_inbox_capture.sh reads the switches from.
	inbox_support = tmp / "alert_inbox_support"
	(inbox_support / ".github" / "ai").mkdir(parents=True)
	(inbox_support / ".github" / "ai" / "alert_inbox.json").write_text(json.dumps({"capture_enabled": False, "route_warning_error_to_inbox": False}), encoding="utf-8")
	run_env["SUPPORT_ROOT_DIR"] = str(inbox_support)
	# Alert relay (Phase 2) off: these cases count direct sends;
	# tests/test_alert_relay_senders.py covers the relay path.
	run_env["ALERT_RELAY_URL"] = "off"
	if env:
		run_env.update(env)
	curl_log = tmp / "curl_log.jsonl"
	if run_env.get("TG_BOT_SECRET"):
		# Opt-in Telegram stub: records each post instead of sending it.
		(bin_dir / "curl").write_text(MOCK_CURL, encoding="utf-8")
		(bin_dir / "curl").chmod(0o755)
		run_env["MOCK_CURL_LOG"] = str(curl_log)
	proc = subprocess.run(["bash", str(script)], cwd=str(tmp), env=run_env, text=True, capture_output=True, timeout=120)
	final = json.loads(state_file.read_text(encoding="utf-8"))
	final["tg_posts"] = [json.loads(line) for line in curl_log.read_text(encoding="utf-8").splitlines()] if curl_log.exists() else []
	final["github_output"] = output_file.read_text(encoding="utf-8")
	final["tick_calls"] = [json.loads(line) for line in tick_args_out.read_text(encoding="utf-8").splitlines()] if tick_args_out.exists() else []
	return proc, final, env_out


def _compare(files: list[str], status: str = "ahead") -> dict:
	return {"status": status, "total_commits": 1, "files": [{"filename": f} for f in files]}


GATE_SUCCESS = [
	[],
	[{"id": 500, "status": "in_progress", "conclusion": None, "head_branch": "main", "head_sha": TIP, "display_title": "Test & Mark Stable Release [cycle:777]", "created_at": "2026-09-19T00:00:01Z"}],
	[{"id": 500, "status": "completed", "conclusion": "success", "head_branch": "main", "head_sha": TIP, "display_title": "Test & Mark Stable Release [cycle:777]", "created_at": "2026-09-19T00:00:01Z"}],
]
ADVANCED_TIP = "5" * 40
GATE_SUCCESS_ON_ADVANCED_MAIN = [
	[],
	[{"id": 500, "status": "completed", "conclusion": "success", "head_branch": "main", "head_sha": ADVANCED_TIP, "display_title": "Test & Mark Stable Release [cycle:777]", "created_at": "2026-09-19T00:00:01Z"}],
]


def test_kill_switch() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {}, env={"PROMOTE_CYCLE_ENABLED": "false"})
	assert proc.returncode == 0, proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=disabled" in proc.stdout
	assert final.get("calls", []) == []


def test_skips_when_another_cycle_run_is_active() -> None:
	runs = [{"id": 1, "status": "in_progress", "event": "schedule", "conclusion": None, "head_sha": TIP, "created_at": "2026-09-19T00:00:00Z"}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"self_runs": runs})
	assert "PROMOTE_CYCLE_SKIPPED reason=another_run_active active_runs=1" in proc.stdout
	assert not final.get("dispatches")


def test_own_run_id_is_not_counted_as_active() -> None:
	runs = [{"id": 777, "status": "in_progress", "event": "schedule", "conclusion": None, "head_sha": TIP, "created_at": "2026-09-19T00:00:00Z"}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, _, _ = _run(Path(tmp), {"self_runs": runs, "compares": {TAG_COMMIT: _compare(["docs/a.md"])}})
	assert "reason=another_run_active" not in proc.stdout


def test_skips_when_cycle_in_flight() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"in_flight": [42]})
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42" in proc.stdout
	assert not final.get("dispatches")


def test_non_code_changes_do_not_start_a_cycle() -> None:
	files = ["analysis/workflow-optimization-2026-09-19.md", "ai-memory/x.json", "docs/plans/p.md", "docs/README.md", "changelog.d/x.md", "CHANGELOG.md", "tests/e2e_smoke_canary.txt"]
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(files)}})
	assert proc.returncode == 0, proc.stderr
	assert f"PROMOTE_CYCLE_SKIPPED reason=no_code_changes base={TAG_COMMIT} head={TIP}" in proc.stdout
	assert not final.get("dispatches")


def test_claude_md_and_dot_claude_count_as_code() -> None:
	# workflow-templates/.claude/ is the tree consumers receive on the @stable sync.
	for path in ("CLAUDE.md", "workflow-templates/CLAUDE.md", ".claude/commands/investigate-issue.md", "workflow-templates/.claude/commands/investigate-issue.md"):
		with tempfile.TemporaryDirectory() as tmp:
			proc, _, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare([path, "docs/x.md"])}, "gate_runs_sequence": GATE_SUCCESS})
		assert "reason=no_code_changes" not in proc.stdout, path
		assert "PROMOTE_CYCLE_DISPATCHED" in proc.stdout, (path, proc.stdout, proc.stderr)


def test_pipeline_instruction_files_count_as_code() -> None:
	# Markdown the pipeline reads into model context steers it, so it is code (#7662).
	for path in ("README.md", "unattended_system_instructions.md", "ai_pipeline.md", "agents.md", "AGENTS.md", "codex.md", "probably_unnecessary_but_read_if_stuck.md", "agents.d/123-x.md"):
		with tempfile.TemporaryDirectory() as tmp:
			proc, _, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare([path, "docs/x.md"])}, "gate_runs_sequence": GATE_SUCCESS})
		assert "reason=no_code_changes" not in proc.stdout, path
		assert "PROMOTE_CYCLE_DISPATCHED" in proc.stdout, (path, proc.stdout, proc.stderr)


def _case_pattern_lines(path: Path, function: str) -> list[str]:
	lines = path.read_text(encoding="utf-8").splitlines()
	start = next(i for i, line in enumerate(lines) if line.strip().startswith(f"{function}()"))
	patterns: list[str] = []
	for line in lines[start + 1:]:
		stripped = line.strip()
		if stripped == "}":
			break
		if stripped.endswith(";;"):
			patterns.append(stripped)
	return patterns


def test_code_path_case_lists_match_poller() -> None:
	cycle = _case_pattern_lines(SCRIPT, "is_code_path")
	poller = _case_pattern_lines(REPO_ROOT / "scripts" / "orchestrate_poll_process.sh", "comprehensive_cycle_is_code_path")
	assert len(cycle) == 2
	assert cycle == poller


def test_identical_tip_and_tag_skips() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, _, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: {"status": "identical", "total_commits": 0, "files": []}}})
	assert "PROMOTE_CYCLE_SKIPPED reason=no_code_changes" in proc.stdout


def test_no_code_change_since_last_cycle_baseline_skips() -> None:
	state = {
		"compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), OLD_BASELINE: _compare(["analysis/a.md"])},
		"last_cycle_issue": 900,
		"last_cycle_baseline": OLD_BASELINE,
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert f"PROMOTE_CYCLE_SKIPPED reason=no_code_changes_since_last_cycle base={OLD_BASELINE} head={TIP}" in proc.stdout
	assert not final.get("dispatches")


def test_non_marker_comments_do_not_break_last_cycle_baseline_lookup() -> None:
	state = {
		"compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), OLD_BASELINE: _compare(["analysis/a.md"])},
		"last_cycle_issue": 900,
		"last_cycle_baseline": OLD_BASELINE,
		"cycle_comments": [
			{"body": "unrelated orchestrator state", "user": {"login": "github-actions[bot]"}},
			{"body": f"apply-analysis-cycle-baseline-sha: {OLD_BASELINE}", "user": {"login": "shubhodeep1"}, "author_association": "OWNER"},
			{"body": "another progress comment", "user": {"login": "github-actions[bot]"}},
		],
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr
	assert "reason=guard_unavailable" not in proc.stdout
	assert "reason=no_code_changes_since_last_cycle" in proc.stdout
	assert not final.get("dispatches")


def test_untrusted_baseline_marker_comment_is_ignored() -> None:
	# An outside account posting the current tip as a baseline must not make
	# the tick believe a cycle already covered it.
	state = {
		"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])},
		"last_cycle_issue": 900,
		"last_cycle_baseline": TIP,
		"cycle_comments": [{"body": f"apply-analysis-cycle-baseline-sha: {TIP}", "user": {"login": "stranger"}, "author_association": "NONE"}],
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, _final, _ = _run(Path(tmp), state)
	assert "only in comments from untrusted authors" in proc.stderr
	assert "reason=no_code_changes_since_last_cycle" not in proc.stdout
	# The tick got past the baseline guard and on to the smoke gate.
	assert "Dispatching test-and-mark-stable.yml on main with gate_only=true" in proc.stdout


def test_diverged_main_skips_before_the_smoke_gate() -> None:
	# main no longer descends from the stable tag: the promotion's
	# fast-forward would refuse it, so the tick must not spend a cycle.
	state = {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"], status="diverged")}}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr
	assert f"PROMOTE_CYCLE_SKIPPED reason=base_not_ancestor base={TAG_COMMIT} head={TIP} status=diverged" in proc.stdout
	assert not final.get("dispatches")


def test_tag_lookup_failure_fails_closed() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"tag_lookup_error": True})
	assert proc.returncode == 0, proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=guard_unavailable lookup=tag:stable" in proc.stdout
	assert not final.get("dispatches")


def test_no_code_change_since_failed_run_skips() -> None:
	# Budget of one: a single failed cycle holds the tip, as before the retry budget.
	failed_head = "4" * 40
	runs = [{"id": 2, "status": "completed", "event": "schedule", "conclusion": "failure", "head_sha": failed_head, "created_at": "2026-09-18T00:00:00Z"}]
	state = {"self_runs": runs, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), failed_head: _compare(["docs/README.md"])}}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env={"PROMOTE_CYCLE_MAX_ATTEMPTS": "1"})
	assert f"PROMOTE_CYCLE_SKIPPED reason=no_code_changes_since_failed_run base={failed_head} head={TIP} attempts=1 max=1" in proc.stdout
	assert not final.get("dispatches")


def test_failed_run_on_same_tip_is_retried_within_the_default_budget() -> None:
	# Two failed ticks (one on the tip itself, one a docs-only commit behind
	# it) spend two of the default three attempts; the tick runs the gate.
	docs_only_head = "4" * 40
	runs = [
		{"id": 2, "status": "completed", "event": "schedule", "conclusion": "failure", "head_sha": docs_only_head, "created_at": "2026-09-17T00:00:00Z"},
		{"id": 3, "status": "completed", "event": "schedule", "conclusion": "timed_out", "head_sha": TIP, "created_at": "2026-09-18T00:00:00Z"},
	]
	state = {"self_runs": runs, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), docs_only_head: _compare(["docs/README.md"])}, "gate_runs_sequence": GATE_SUCCESS}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr + proc.stdout
	assert "no_code_changes_since_failed_run" not in proc.stdout
	assert f"Retrying the cycle on {TIP}: 2 failed attempt(s) since the last code change, budget 3." in proc.stdout
	assert "PROMOTE_CYCLE_DISPATCHED" in proc.stdout


def test_failed_runs_on_same_tip_hold_once_the_budget_is_spent() -> None:
	older_head = "4" * 40
	runs = [
		{"id": 2, "status": "completed", "event": "schedule", "conclusion": "failure", "head_sha": TIP, "created_at": "2026-09-16T00:00:00Z"},
		{"id": 3, "status": "completed", "event": "schedule", "conclusion": "cancelled", "head_sha": older_head, "created_at": "2026-09-17T00:00:00Z"},
		{"id": 4, "status": "completed", "event": "schedule", "conclusion": "success", "head_sha": TIP, "created_at": "2026-09-17T12:00:00Z"},
		{"id": 5, "status": "completed", "event": "schedule", "conclusion": "failure", "head_sha": TIP, "created_at": "2026-09-18T00:00:00Z"},
	]
	state = {"self_runs": runs, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), older_head: _compare(["docs/notes.md"])}}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	# Skipped ticks (conclusion success) are not attempts; the three failed
	# or cancelled ones are, so the newest failed head is reported as base.
	assert f"PROMOTE_CYCLE_SKIPPED reason=no_code_changes_since_failed_run base={TIP} head={TIP} attempts=3 max=3" in proc.stdout
	assert not final.get("dispatches")


def test_failed_runs_before_a_code_change_do_not_spend_the_budget() -> None:
	# Newest failed run has no code change to the tip (one attempt); the one
	# before it is separated from the tip by a code change, so the walk stops
	# there and the older failure is never compared or counted.
	recent_head = "4" * 40
	old_head = "6" * 40
	oldest_head = "7" * 40
	runs = [
		{"id": 2, "status": "completed", "event": "schedule", "conclusion": "failure", "head_sha": oldest_head, "created_at": "2026-09-15T00:00:00Z"},
		{"id": 3, "status": "completed", "event": "schedule", "conclusion": "failure", "head_sha": old_head, "created_at": "2026-09-16T00:00:00Z"},
		{"id": 4, "status": "completed", "event": "schedule", "conclusion": "failure", "head_sha": recent_head, "created_at": "2026-09-18T00:00:00Z"},
	]
	state = {"self_runs": runs, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), recent_head: _compare(["docs/README.md"]), old_head: _compare(["scripts/y.sh"]), oldest_head: _compare(["docs/README.md"])}, "gate_runs_sequence": GATE_SUCCESS}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env={"PROMOTE_CYCLE_MAX_ATTEMPTS": "2"})
	assert proc.returncode == 0, proc.stderr + proc.stdout
	assert f"Retrying the cycle on {TIP}: 1 failed attempt(s) since the last code change, budget 2." in proc.stdout
	assert "PROMOTE_CYCLE_DISPATCHED" in proc.stdout
	compared = [c[1].split("/compare/")[1].split("...")[0] for c in final["calls"] if c[:1] == ["api"] and "/compare/" in c[1]]
	assert oldest_head not in compared


def test_diverged_newest_failed_run_still_skips_base_not_ancestor() -> None:
	failed_head = "4" * 40
	runs = [{"id": 2, "status": "completed", "event": "schedule", "conclusion": "failure", "head_sha": failed_head, "created_at": "2026-09-18T00:00:00Z"}]
	state = {"self_runs": runs, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), failed_head: _compare([], status="diverged")}}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert f"PROMOTE_CYCLE_SKIPPED reason=base_not_ancestor base={failed_head} head={TIP} status=diverged" in proc.stdout
	assert not final.get("dispatches")


def test_newest_failed_run_compare_error_still_skips_guard_unavailable() -> None:
	failed_head = "4" * 40
	runs = [{"id": 2, "status": "completed", "event": "schedule", "conclusion": "failure", "head_sha": failed_head, "created_at": "2026-09-18T00:00:00Z"}]
	state = {"self_runs": runs, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), failed_head: "api_error"}}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert f"PROMOTE_CYCLE_SKIPPED reason=guard_unavailable compare={failed_head}...{TIP}" in proc.stdout
	assert not final.get("dispatches")


def test_older_failed_run_compare_error_stops_walk_without_skipping() -> None:
	older_head = "4" * 40
	runs = [
		{"id": 2, "status": "completed", "event": "schedule", "conclusion": "failure", "head_sha": older_head, "created_at": "2026-09-17T00:00:00Z"},
		{"id": 3, "status": "completed", "event": "schedule", "conclusion": "failure", "head_sha": TIP, "created_at": "2026-09-18T00:00:00Z"},
	]
	state = {"self_runs": runs, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), older_head: "api_error"}, "gate_runs_sequence": GATE_SUCCESS}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr + proc.stdout
	assert "reason=guard_unavailable" not in proc.stdout
	assert f"Retrying the cycle on {TIP}: 1 failed attempt(s) since the last code change, budget 3." in proc.stdout
	assert "PROMOTE_CYCLE_DISPATCHED" in proc.stdout


def test_invalid_max_attempts_fails_fast() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {}, env={"PROMOTE_CYCLE_MAX_ATTEMPTS": "0"})
	assert proc.returncode == 1
	assert "PROMOTE_CYCLE_MAX_ATTEMPTS must be a positive integer" in proc.stdout + proc.stderr
	assert not final.get("calls")


def test_insufficient_docs_skips_before_the_smoke_gate() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}}, env={"STUB_CANDIDATES": "1"})
	assert "PROMOTE_CYCLE_SKIPPED reason=insufficient_docs available=1 required=2" in proc.stdout
	assert "scan_capped_behind_markers" not in proc.stdout + proc.stderr
	assert not final.get("dispatches")


def test_capped_candidates_line_skips_as_scan_capped_behind_markers() -> None:
	# Plan P6 step 3 (Refs #9116): the dispatcher's doc scan stopped behind
	# dispatch markers, so a low count is not "insufficient docs".
	for count in ("0", "1"):
		with tempfile.TemporaryDirectory() as tmp:
			proc, final, _ = _run(
				Path(tmp),
				{"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}},
				env={"STUB_CANDIDATES": count, "STUB_CANDIDATES_SUFFIX": " capped_behind_markers=true"},
			)
		assert proc.returncode == 0, proc.stderr + proc.stdout
		assert f"PROMOTE_CYCLE_SKIPPED reason=scan_capped_behind_markers available={count} required=2" in proc.stdout
		assert f"::warning::PROMOTE_CYCLE_SKIPPED reason=scan_capped_behind_markers available={count} required=2" in proc.stdout
		assert "insufficient_docs" not in proc.stdout
		assert "outcome=skipped:scan_capped_behind_markers" in final["github_output"]
		assert not final.get("dispatches")


def test_capped_candidates_line_with_enough_docs_still_runs_the_cycle() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(
			Path(tmp),
			{"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_SUCCESS},
			env={"STUB_CANDIDATES": "2", "STUB_CANDIDATES_SUFFIX": " capped_behind_markers=true"},
		)
	assert proc.returncode == 0, proc.stderr + proc.stdout
	assert "scan_capped_behind_markers" not in proc.stdout
	assert "PROMOTE_CYCLE_DISPATCHED doc=" in proc.stdout


def test_promote_cycle_forwards_min_docs_to_the_list_only_scan() -> None:
	text = SCRIPT.read_text(encoding="utf-8")
	assert 'PROMOTE_CYCLE_MIN_DOCS="${PROMOTE_CYCLE_MIN_DOCS}" APPLY_ANALYSIS_LIST_ONLY=true' in text


def test_full_cycle_runs_smoke_gate_then_dispatches_proving_run() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, env_out = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh", "README.md"])}, "gate_runs_sequence": GATE_SUCCESS})
		env_lines = env_out.read_text(encoding="utf-8").splitlines()
	assert proc.returncode == 0, proc.stderr + proc.stdout
	assert final["dispatches"] == [["test-and-mark-stable.yml", "--repo", "owner/repo", "--ref", "main", "-f", "gate_only=true", "-f", "gate_cycle_id=777"]]
	assert "Smoke gate passed on " + TIP + " (run 500)" in proc.stdout
	assert f"PROMOTE_CYCLE_DISPATCHED doc=analysis/workflow-optimization-2026-08-30.md baseline={TIP} smoke={TIP}" in proc.stdout
	assert "APPLY_ANALYSIS_ROLE=proving" in env_lines
	assert f"APPLY_ANALYSIS_CYCLE_BASELINE_SHA={TIP}" in env_lines
	assert f"APPLY_ANALYSIS_SMOKE_SHA={TIP}" in env_lines
	assert "outcome=dispatched" in final["github_output"]
	assert "smoke_run_id=500" in final["github_output"]


def test_smoke_gate_failure_fails_the_cycle_without_dispatching_a_proving_run() -> None:
	seq = [[], [{"id": 501, "status": "completed", "conclusion": "failure", "head_branch": "main", "display_title": "Test & Mark Stable Release [cycle:777]", "created_at": "2026-09-19T00:00:01Z"}]]
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, env_out = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": seq})
		assert not env_out.exists()
	assert proc.returncode == 1
	assert "PROMOTE_CYCLE_FAILED reason=smoke_gate_failed run=501 conclusion=failure" in proc.stdout
	assert len(final["dispatches"]) == 1


def test_cycle_waits_for_an_active_release_gate_before_dispatching() -> None:
	# A stable release gate is running: dispatching ours now would cancel its
	# e2e job. Wait until the gate workflow is idle, then dispatch as usual.
	stable_gate = [{"id": 400, "status": "in_progress", "conclusion": None, "head_branch": "stable", "head_sha": "9" * 40, "display_title": "Test & Mark Stable Release", "created_at": "2026-09-18T23:50:00Z"}]
	idle = [stable_gate, stable_gate, []]
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_SUCCESS, "gate_idle_sequence": idle}, env={"PROMOTE_CYCLE_GATE_WAIT_SECS": "3"})
	assert proc.returncode == 0, proc.stderr + proc.stdout
	assert proc.stdout.count("run(s) active (a stable release gate must not be cancelled by ours)") == 2
	assert "reason=smoke_gate_timeout" not in proc.stdout
	assert "PROMOTE_CYCLE_DISPATCHED doc=analysis/workflow-optimization-2026-08-30.md" in proc.stdout
	# Only the smoke gate goes through gh; the proving run goes through the stub.
	assert [d[0] for d in final["dispatches"]] == ["test-and-mark-stable.yml"]


def test_cycle_skips_when_the_gate_stays_busy_for_the_whole_budget() -> None:
	stable_gate = [{"id": 400, "status": "in_progress", "conclusion": None, "head_branch": "stable", "head_sha": "9" * 40, "display_title": "Test & Mark Stable Release", "created_at": "2026-09-18T23:50:00Z"}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, env_out = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_idle_sequence": [stable_gate]}, env={"PROMOTE_CYCLE_GATE_IDLE_WAIT_SECS": "3"})
		assert not env_out.exists()
	assert proc.returncode == 0, proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=gate_busy active_runs=1 waited=3s" in proc.stdout
	assert not final.get("dispatches")
	assert "outcome=skipped:gate_busy" in final["github_output"]


def test_cancelled_smoke_gate_is_a_skip_not_a_failure() -> None:
	seq = [
		[],
		[{"id": 500, "status": "in_progress", "conclusion": None, "head_branch": "main", "head_sha": TIP, "display_title": "Test & Mark Stable Release [cycle:777]", "created_at": "2026-09-19T00:00:01Z"}],
		[{"id": 500, "status": "completed", "conclusion": "cancelled", "head_branch": "main", "head_sha": TIP, "display_title": "Test & Mark Stable Release [cycle:777]", "created_at": "2026-09-19T00:00:01Z"}],
	]
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, env_out = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": seq})
		assert not env_out.exists()
	assert proc.returncode == 0, proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=smoke_gate_cancelled run=500" in proc.stdout
	assert "PROMOTE_CYCLE_FAILED" not in proc.stdout
	assert "outcome=skipped:smoke_gate_cancelled" in final["github_output"]


def test_smoke_gate_timeout_fails_the_cycle() -> None:
	seq = [[], [{"id": 502, "status": "in_progress", "conclusion": None, "head_branch": "main", "display_title": "Test & Mark Stable Release [cycle:777]", "created_at": "2026-09-19T00:00:01Z"}]]
	with tempfile.TemporaryDirectory() as tmp:
		proc, _, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": seq}, env={"PROMOTE_CYCLE_GATE_WAIT_SECS": "3"})
	assert proc.returncode == 1
	assert "PROMOTE_CYCLE_FAILED reason=smoke_gate_timeout" in proc.stdout


def test_smoke_gate_ignores_unrelated_concurrent_dispatch() -> None:
	seq = [
		[],
		[
			{"id": 503, "status": "completed", "conclusion": "failure", "head_branch": "main", "display_title": "Test & Mark Stable Release", "created_at": "2026-09-19T00:00:01Z"},
			{"id": 504, "status": "in_progress", "conclusion": None, "head_branch": "main", "display_title": "Test & Mark Stable Release [cycle:777]", "created_at": "2026-09-19T00:00:02Z"},
		],
		[{"id": 504, "status": "completed", "conclusion": "success", "head_branch": "main", "display_title": "Test & Mark Stable Release [cycle:777]", "created_at": "2026-09-19T00:00:02Z"}],
	]
	with tempfile.TemporaryDirectory() as tmp:
		proc, _, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": seq})
	assert proc.returncode == 0, proc.stderr
	assert "Smoke gate run: 504" in proc.stdout
	assert "PROMOTE_CYCLE_DISPATCHED" in proc.stdout


def test_dispatcher_skip_after_gate_is_reported_as_skip() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, _, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_SUCCESS}, env={"STUB_DISPATCH_OUTCOME": "skipped"})
	assert proc.returncode == 0, proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=dispatcher:all_docs_processed smoke_run=500" in proc.stdout


def test_smoke_sha_is_the_gate_runs_head_when_main_advanced_before_the_gate() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, env_out = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_SUCCESS_ON_ADVANCED_MAIN})
		env_lines = env_out.read_text(encoding="utf-8").splitlines()
	assert proc.returncode == 0, proc.stderr + proc.stdout
	assert "main advanced from " + TIP + " to " + ADVANCED_TIP in proc.stdout + proc.stderr
	assert f"Smoke gate passed on {ADVANCED_TIP} (run 500)" in proc.stdout
	assert f"APPLY_ANALYSIS_SMOKE_SHA={ADVANCED_TIP}" in env_lines
	assert f"APPLY_ANALYSIS_CYCLE_BASELINE_SHA={TIP}" in env_lines
	# The dispatcher runs against the smoke-tested commit, not the older tip.
	assert f"GITHUB_SHA={ADVANCED_TIP}" in env_lines
	assert ["checkout", "--quiet", "--detach", ADVANCED_TIP] in final["git_calls"]
	assert f"PROMOTE_CYCLE_DISPATCHED doc=analysis/workflow-optimization-2026-08-30.md baseline={TIP} smoke={ADVANCED_TIP}" in proc.stdout


def test_smoke_head_checkout_failure_fails_the_cycle() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, env_out = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_SUCCESS_ON_ADVANCED_MAIN, "git_fetch_fail": True})
		assert not env_out.exists()
	assert proc.returncode != 0
	assert f"PROMOTE_CYCLE_FAILED reason=smoke_head_checkout_failed sha={ADVANCED_TIP}" in proc.stdout
	# The smoke gate was dispatched (that is what moved main), but nothing else.
	assert [d for d in final.get("dispatches", []) if d and d[0] != "test-and-mark-stable.yml"] == []
	assert "outcome=failed:smoke_head_checkout_failed" in final["github_output"]


# --- operator-step drain (plan item 4d) ---------------------------------------

TICK_ARGS = ["tick", "--repo", "owner/repo", "--stable-sha", TAG_COMMIT, "--repo-dir", str(REPO_ROOT)]


def test_operator_steps_are_ticked_before_the_no_code_changes_skip() -> None:
	# Right after a promotion main equals the tag: the cycle skips, but only after ticking.
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["docs/a.md"])}})
	assert proc.returncode == 0, proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=no_code_changes" in proc.stdout
	assert final["tick_calls"] == [TICK_ARGS]
	assert '"ticked": ["pr-1"]' in proc.stdout
	fetch = next(call for call in final["git_calls"] if call[:1] == ["fetch"])
	assert "--filter=tree:0" in fetch and "--unshallow" in fetch
	assert "+refs/tags/stable:refs/tags/stable" in fetch and fetch[-1] == "main"


def test_operator_steps_are_ticked_on_a_cycle_that_continues() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"gate_runs_sequence": GATE_SUCCESS, "git_shallow": "false"})
	assert "PROMOTE_CYCLE_DISPATCHED" in proc.stdout, (proc.stdout, proc.stderr)
	assert final["tick_calls"] == [TICK_ARGS]
	fetch = next(call for call in final["git_calls"] if call[:1] == ["fetch"])
	assert "--unshallow" not in fetch  # A full clone rejects --unshallow.


def test_operator_step_tick_failure_is_not_fatal() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["docs/a.md"])}}, env={"STUB_TICK_FAIL": "1"})
	assert proc.returncode == 0, proc.stderr
	assert "::warning::Operator-step tick failed (rc=2)" in proc.stdout
	assert "PROMOTE_CYCLE_SKIPPED reason=no_code_changes" in proc.stdout
	assert final["tick_calls"] == [TICK_ARGS]


def test_operator_step_fetch_failure_still_ticks() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["docs/a.md"])}, "git_fetch_fail": True})
	assert proc.returncode == 0, proc.stderr
	assert "::warning::Operator-step tick: commit history fetch failed" in proc.stdout
	assert final["tick_calls"] == [TICK_ARGS]


def test_operator_step_missing_helper_is_not_fatal() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["docs/a.md"])}},
			env={"PROMOTE_CYCLE_OPERATOR_STEP_HELPER": str(Path(tmp) / "absent.py")})
	assert proc.returncode == 0, proc.stderr
	assert "::warning::Operator-step tick skipped" in proc.stdout
	assert "PROMOTE_CYCLE_SKIPPED reason=no_code_changes" in proc.stdout
	assert final["tick_calls"] == []


def test_operator_steps_are_not_ticked_without_a_tag_or_when_disabled() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		_, final, _ = _run(Path(tmp), {"tag_missing": True, "gate_runs_sequence": GATE_SUCCESS})
	assert final["tick_calls"] == []
	with tempfile.TemporaryDirectory() as tmp:
		_, final, _ = _run(Path(tmp), {"tag_lookup_error": True})
	assert final["tick_calls"] == []
	with tempfile.TemporaryDirectory() as tmp:
		_, final, _ = _run(Path(tmp), {}, env={"PROMOTE_CYCLE_ENABLED": "false"})
	assert final["tick_calls"] == []


# --- failed job / step on the smoke-gate failure line (#7614) -----------------

GATE_FAILURE = [[], [{"id": 501, "status": "completed", "conclusion": "failure", "head_branch": "main", "head_sha": TIP, "display_title": "Test & Mark Stable Release [cycle:777]", "created_at": "2026-09-19T00:00:01Z"}]]


def _job(name: str, conclusion: str, steps: list[tuple[str, str]]) -> dict:
	return {"name": name, "conclusion": conclusion, "steps": [{"name": n, "conclusion": c} for n, c in steps]}


def test_smoke_gate_failure_logs_failed_job_and_step() -> None:
	jobs = {"jobs": [
		_job("validate", "success", [("Checkout", "success")]),
		_job("e2e-smoke-test", "failure", [("Checkout", "success"), ("Phase 7: Close PR", "failure"), ("Later step", "failure")]),
		_job("release", "failure", [("Tag", "failure")]),
	]}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, env_out = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_FAILURE, "gate_jobs": jobs})
		assert not env_out.exists()
	assert proc.returncode == 1
	assert "PROMOTE_CYCLE_FAILED reason=smoke_gate_failed run=501 conclusion=failure failed_job=e2e-smoke-test failed_step=Phase_7:_Close_PR cause=unknown\n" in proc.stdout
	assert final["jobs_reads"] == ["repos/owner/repo/actions/runs/501/jobs?per_page=100"]
	assert "outcome=failed:smoke_gate_failed" in final["github_output"]


def test_smoke_gate_failure_names_are_sanitised_and_timed_out_job_is_picked() -> None:
	long_step = "bad=step`name " + "x" * 100
	jobs = {"jobs": [
		_job("lint", "success", []),
		_job("smoke job\nnext", "timed_out", [("ok", "success"), (long_step, "failure")]),
	]}
	expected_step = ("badstepname_" + "x" * 100)[:80]
	with tempfile.TemporaryDirectory() as tmp:
		proc, _, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_FAILURE, "gate_jobs": jobs})
	assert proc.returncode == 1
	assert f"PROMOTE_CYCLE_FAILED reason=smoke_gate_failed run=501 conclusion=failure failed_job=smoke_job_next failed_step={expected_step} cause=unknown\n" in proc.stdout


def test_smoke_gate_failure_job_without_failed_step_logs_unknown_step() -> None:
	jobs = {"jobs": [_job("e2e-smoke-test", "timed_out", [("Wait", "cancelled")])]}
	with tempfile.TemporaryDirectory() as tmp:
		proc, _, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_FAILURE, "gate_jobs": jobs})
	assert proc.returncode == 1
	assert "conclusion=failure failed_job=e2e-smoke-test failed_step=unknown cause=unknown\n" in proc.stdout


def test_smoke_gate_failure_jobs_read_failure_logs_unknown() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, env_out = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_FAILURE, "gate_jobs_error": True}, env={"GH_RETRY_MAX_ATTEMPTS": "1"})
		assert not env_out.exists()
	assert proc.returncode == 1
	assert "PROMOTE_CYCLE_FAILED reason=smoke_gate_failed run=501 conclusion=failure failed_job=unknown failed_step=unknown cause=unknown\n" in proc.stdout
	assert final["jobs_reads"]
	assert len(final["dispatches"]) == 1


def test_successful_gate_makes_no_jobs_read() -> None:
	# Issue #10266: a cancelled gate now makes the cause reads
	# (test_cancelled_gate_records_runner_wait_cause); a successful one none.
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_SUCCESS})
	assert proc.returncode == 0, proc.stderr + proc.stdout
	assert not final.get("jobs_reads")
	assert not any("/jobs" in a for call in final["calls"] for a in call)


# --- Cause of a cancelled smoke gate (issue #10266) ---------------------------

GATE_CANCELLED = [[], [{"id": 500, "status": "completed", "conclusion": "cancelled", "head_branch": "main", "head_sha": TIP, "display_title": "Test & Mark Stable Release [cycle:777]", "created_at": "2026-09-19T00:00:01Z"}]]
ALT_MODEL_STEP = "Wait for clarify\u2192plan\u2192implement (alt-model)"
GATE_WAIT_LINE = "RELEASE_GATE_RUNNER_WAIT outcome=cancel_requested gate_run={gate} watched_run=46144400003 reason=late_assigned display_name=alt-model"


def _cancelled_gate_jobs(step: str = ALT_MODEL_STEP) -> dict:
	return {"jobs": [
		{"id": 60, "name": "source", "conclusion": "success", "steps": [{"name": "Checkout", "conclusion": "success"}]},
		{"id": 61, "name": "e2e-alt-model-test", "conclusion": "cancelled", "steps": [{"name": "Checkout", "conclusion": "success"}, {"name": step, "conclusion": "cancelled"}]},
		{"id": 62, "name": "e2e-smoke-test", "conclusion": "cancelled", "steps": [{"name": "Phase 4: Wait for review & autofix to complete", "conclusion": "cancelled"}]},
	]}


def _cancel_cause_run(**state):
	base = {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_CANCELLED}
	base.update(state)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, env_out = _run(Path(tmp), base, env={"GH_RETRY_MAX_ATTEMPTS": "1"})
		assert not env_out.exists()
	assert proc.returncode == 0, proc.stderr + proc.stdout
	assert "PROMOTE_CYCLE_FAILED" not in proc.stdout
	assert "outcome=skipped:smoke_gate_cancelled" in final["github_output"]
	return proc, final


def test_cancelled_gate_records_runner_wait_cause() -> None:
	# The 2026-11-28 replay: the alt-model job's watch step logged the
	# self-cancel line (ANSI colour and CRLF included).
	logs = {"61": "2026-11-28T13:06:51.1Z other line\r\n2026-11-28T13:06:54.2Z \x1b[36m" + GATE_WAIT_LINE.format(gate=500) + "\x1b[0m\r\n"}
	proc, final = _cancel_cause_run(gate_jobs=_cancelled_gate_jobs(), job_logs=logs)
	assert "PROMOTE_CYCLE_SKIPPED reason=smoke_gate_cancelled run=500 cause=runner_wait\n" in proc.stdout
	assert "gate_cancel_cause=runner_wait\n" in final["github_output"]
	assert final["jobs_reads"] == ["repos/owner/repo/actions/runs/500/jobs?per_page=100"]
	# It stops at the first match.
	assert final["log_reads"] == ["repos/owner/repo/actions/jobs/61/logs"]
	# No self-cancel line (a person or another run cancelled the gate): other.
	proc, final = _cancel_cause_run(gate_jobs=_cancelled_gate_jobs(), job_logs={"61": "2026-11-28T13:06:54Z nothing here\n"})
	assert "PROMOTE_CYCLE_SKIPPED reason=smoke_gate_cancelled run=500 cause=other\n" in proc.stdout
	assert "gate_cancel_cause=other\n" in final["github_output"]
	assert len(final["log_reads"]) == 2
	# A line naming another gate run, or not at the start of the line, does not count.
	for line in ("2026-11-28T13:06:54Z " + GATE_WAIT_LINE.format(gate=5000), "2026-11-28T13:06:54Z echo: " + GATE_WAIT_LINE.format(gate=500)):
		proc, _ = _cancel_cause_run(gate_jobs=_cancelled_gate_jobs(), job_logs={"61": line + "\n"})
		assert "cause=other\n" in proc.stdout, line
	# A job cancelled outside a watch step is never read.
	proc, final = _cancel_cause_run(gate_jobs={"jobs": [_cancelled_gate_jobs("Some other step")["jobs"][1]]}, job_logs={"61": "x " + GATE_WAIT_LINE.format(gate=500)})
	assert "cause=other\n" in proc.stdout
	assert not final.get("log_reads")
	# A failed jobs read or log read gives unknown; no marker output.
	for state in ({"gate_jobs_error": True}, {"gate_jobs": _cancelled_gate_jobs(), "job_logs_error": True}):
		proc, final = _cancel_cause_run(**state)
		assert "PROMOTE_CYCLE_SKIPPED reason=smoke_gate_cancelled run=500 cause=unknown\n" in proc.stdout, state
		assert "gate_cancel_cause=unknown\n" in final["github_output"], state


def test_cancelled_gate_cause_is_unknown_when_candidates_stay_unread() -> None:
	# Seven cancelled watch-step jobs: the six-read budget leaves the seventh
	# (the one carrying the self-cancel line) unread, so the cause is not
	# proven foreign: unknown, not other.
	jobs = {"jobs": [{"id": 70 + i, "name": f"e2e-{i}", "conclusion": "cancelled",
		"steps": [{"name": f"Dispatch & watch — job {i}", "conclusion": "cancelled"}]} for i in range(7)]}
	logs = {str(70 + i): "2026-11-28T13:06:54Z nothing here\n" for i in range(6)}
	logs["76"] = "2026-11-28T13:06:54Z " + GATE_WAIT_LINE.format(gate=500) + "\n"
	proc, final = _cancel_cause_run(gate_jobs=jobs, job_logs=logs)
	assert "PROMOTE_CYCLE_SKIPPED reason=smoke_gate_cancelled run=500 cause=unknown\n" in proc.stdout
	assert len(final["log_reads"]) == 6


def test_gate_cancel_cause_watch_steps_exist_in_the_gate_workflow() -> None:
	# A renamed watch step would silently turn every runner-wait cancel into
	# cause=other; keep the names in gate_cancel_cause and the gate in step.
	gate = (REPO_ROOT / ".github" / "workflows" / "test-and-mark-stable.yml").read_text(encoding="utf-8")
	names = [m.group(1) for m in re.finditer(r'^\s*- name:\s*"?(.*?)"?\s*$', gate, re.M)]
	for exact in ("Phase 4: Wait for review & autofix to complete", "Dispatch internal-orchestrate.yml with multi-issue project",
		"Dispatch internal-validate.yml standalone", ALT_MODEL_STEP):
		assert exact in names, exact
		assert exact in SCRIPT.read_text(encoding="utf-8"), exact
	assert any(n.startswith("Dispatch & watch — ") for n in names)


# --- pinned promote cycle (phase 3) -------------------------------------------

PIN_REUSABLE = (
	"cancel_on_pr_close", "check_failure_triage", "clarify", "implement", "issue_pr_status",
	"memory_maintenance", "orchestrate_clarify_respond", "orchestrate_poll", "orchestrate",
	"plan", "review_autofix", "validate", "workflow_failure_heal",
)
PIN_ADVANCED = "4" * 40


def _pinned_repo(tmp: Path, *, wrappers_pinned: bool = True, support_pinned: bool = True, extra_wrappers: dict[str, str] | None = None) -> Path:
	"""A copy of the script in a fixture repo whose workflow files the pre-flight reads."""
	repo = tmp / "repo"
	(repo / "scripts").mkdir(parents=True)
	workflows = repo / ".github" / "workflows"
	workflows.mkdir(parents=True)
	script = repo / "scripts" / "promote_main_cycle.sh"
	script.write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
	# The stable-hold read (#9342) runs from the script's own directory.
	(repo / "scripts" / "stable_hold.sh").write_text((SCRIPT.parent / "stable_hold.sh").read_text(encoding="utf-8"), encoding="utf-8")
	# The real Telegram helper, so alert assertions in pinned tests can fail.
	(repo / "scripts" / "tg_helpers.sh").write_text((REPO_ROOT / "scripts" / "tg_helpers.sh").read_text(encoding="utf-8"), encoding="utf-8")
	(workflows / "internal-review.yml").write_text("jobs:\n  r:\n    uses: o/r/.github/workflows/review_autofix.yml@promote-candidate\n", encoding="utf-8")
	ref = "main" if not wrappers_pinned else "promote-candidate"
	(workflows / "internal-plan.yml").write_text(f"jobs:\n  p:\n    uses: o/r/.github/workflows/plan.yml@{ref}\n", encoding="utf-8")
	for wrapper_name, wrapper_text in (extra_wrappers or {}).items():
		(workflows / wrapper_name).write_text(wrapper_text, encoding="utf-8")
	for index, name in enumerate(PIN_REUSABLE):
		marker = "SUPPORT_REF source=promote_candidate" if support_pinned or index else "SUPPORT_REF ref=main"
		(workflows / f"{name}.yml").write_text(f"jobs:\n  j:\n    steps:\n      - run: echo {marker}\n", encoding="utf-8")
	return script


def _gate_on(branch: str, head: str) -> list:
	run = {"id": 500, "head_branch": branch, "head_sha": head, "display_title": "Test & Mark Stable Release [cycle:777]", "created_at": "2026-09-19T00:00:01Z"}
	return [[], [dict(run, status="completed", conclusion="success")]]


def _pinned_run(tmp: Path, state: dict, env: dict[str, str] | None = None, **repo_kwargs):
	base = {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "pin_branch": "protected", "gate_runs_sequence": _gate_on("promote-candidate", TIP)}
	base.update(state)
	return _run(tmp, base, env=env, script=_pinned_repo(tmp, **repo_kwargs))


def _assert_unpinned_dispatch(proc, final, reason: str) -> None:
	assert f"PROMOTE_CYCLE_PIN outcome=skipped reason={reason}" in proc.stdout, proc.stdout + proc.stderr
	assert final["dispatches"][0][:5] == ["test-and-mark-stable.yml", "--repo", "owner/repo", "--ref", "main"]
	assert "PROMOTE_CYCLE_DISPATCHED" in proc.stdout and "pinned=false" in proc.stdout
	assert not final.get("ref_creates")


def test_pin_skips_when_disabled() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _pinned_run(Path(tmp), {"gate_runs_sequence": GATE_SUCCESS}, env={"PROMOTE_CYCLE_PIN_ENABLED": "FALSE"})
	_assert_unpinned_dispatch(proc, final, "disabled")


def test_pin_skips_when_a_wrapper_is_not_pinned() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _pinned_run(Path(tmp), {"gate_runs_sequence": GATE_SUCCESS}, wrappers_pinned=False)
	_assert_unpinned_dispatch(proc, final, "wrappers_not_pinned")


LOCAL_CALLER_WRAPPER = "jobs:\n  sync:\n    uses: ./.github/workflows/sync_ai_labels.yml\n"


def test_pin_runs_with_a_wrapper_that_only_calls_a_local_workflow() -> None:
	# internal-sync-ai-labels.yml (#8307) calls ./.github/workflows/sync_ai_labels.yml
	# and never names promote-candidate. It kept every cycle from 2026-11-21 unpinned.
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _pinned_run(Path(tmp), {}, extra_wrappers={"internal-sync-ai-labels.yml": LOCAL_CALLER_WRAPPER})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert f"PROMOTE_CYCLE_PIN outcome=frozen candidate={TIP}" in proc.stdout, proc.stdout + proc.stderr
	assert "reason=wrappers_not_pinned" not in proc.stdout
	assert final["dispatches"][0][4] == "promote-candidate"


def test_pin_skips_when_a_wrapper_without_the_ref_is_not_a_pure_local_caller() -> None:
	cases = {
		# A local call beside a call of another ref.
		"internal-mixed.yml": LOCAL_CALLER_WRAPPER + "  other:\n    uses: o/r/.github/workflows/plan.yml@main\n",
		# A @promote-candidate call beside a call of another ref.
		"internal-pinned-mixed.yml": "jobs:\n  r:\n    uses: o/r/.github/workflows/review_autofix.yml@promote-candidate\n  p:\n    uses: o/r/.github/workflows/plan.yml@main\n",
		# A quoted call of another ref.
		"internal-quoted.yml": "jobs:\n  p:\n    uses: \"o/r/.github/workflows/plan.yml@main\"\n",
		# The ref named only in an inline comment.
		"internal-comment.yml": "jobs:\n  p:\n    uses: o/r/.github/workflows/plan.yml@main # @promote-candidate\n",
		# A longer ref that starts with the pin branch name.
		"internal-prefixed.yml": "jobs:\n  p:\n    uses: o/r/.github/workflows/plan.yml@promote-candidate-2\n",
		# No reusable-workflow call at all.
		"internal-plain.yml": "jobs:\n  p:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n",
	}
	for wrapper_name, wrapper_text in cases.items():
		with tempfile.TemporaryDirectory() as tmp:
			proc, final, _ = _pinned_run(Path(tmp), {"gate_runs_sequence": GATE_SUCCESS}, extra_wrappers={wrapper_name: wrapper_text})
		_assert_unpinned_dispatch(proc, final, "wrappers_not_pinned")
		assert f"pin_preflight: wrapper without @promote-candidate: .github/workflows/{wrapper_name}" in proc.stderr, proc.stderr


def test_real_wrappers_and_support_pass_the_pin_preflight() -> None:
	# The repository's own internal-*.yml and reusable workflows, with the
	# branch present and protected: the cycle must pin. A new wrapper that the
	# pre-flight rejects fails here instead of silently unpinning every cycle.
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "pin_branch": "protected", "gate_runs_sequence": _gate_on("promote-candidate", TIP)})
	assert "PROMOTE_CYCLE_PIN outcome=skipped" not in proc.stdout, proc.stdout + proc.stderr
	assert f"PROMOTE_CYCLE_PIN outcome=frozen candidate={TIP}" in proc.stdout, proc.stdout + proc.stderr
	assert final["dispatches"][0][4] == "promote-candidate"


def test_pin_skips_when_support_is_not_pinned() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _pinned_run(Path(tmp), {"gate_runs_sequence": GATE_SUCCESS}, support_pinned=False)
	_assert_unpinned_dispatch(proc, final, "support_not_pinned")


def test_pin_skips_when_branch_missing_or_unprotected() -> None:
	for pin_state, reason in (("missing", "branch_missing"), ("unprotected", "branch_unprotected"), ("error", "branch_lookup_failed")):
		with tempfile.TemporaryDirectory() as tmp:
			proc, final, _ = _pinned_run(Path(tmp), {"pin_branch": pin_state, "gate_runs_sequence": GATE_SUCCESS})
		_assert_unpinned_dispatch(proc, final, reason)


def test_real_repo_without_branch_keeps_todays_path() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_SUCCESS})
	assert "PROMOTE_CYCLE_PIN outcome=skipped reason=" in proc.stdout
	assert final["dispatches"][0][4] == "main"


def test_pinned_cycle_freezes_and_gates_the_candidate() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, env_out = _pinned_run(Path(tmp), {})
		env_lines = env_out.read_text(encoding="utf-8").splitlines()
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert f"PROMOTE_CYCLE_PIN outcome=frozen candidate={TIP}" in proc.stdout
	tag_args = final["tag_objects_created"][0]
	assert "tag=promote-cycle-frozen" in tag_args and f"object={TIP}" in tag_args
	assert any(a.startswith("message=frozen_at=") and a.endswith(" cycle_run=777") for a in tag_args)
	assert "ref=refs/tags/promote-cycle-frozen" in final["ref_creates"][0]
	patch = final["branch_patches"][0]
	assert f"sha={TIP}" in patch and "force=false" in patch
	assert final["dispatches"][0] == ["test-and-mark-stable.yml", "--repo", "owner/repo", "--ref", "promote-candidate", "-f", "gate_only=true", "-f", "gate_cycle_id=777"]
	assert "APPLY_ANALYSIS_PINNED=true" in env_lines
	assert f"APPLY_ANALYSIS_CYCLE_BASELINE_SHA={TIP}" in env_lines
	assert f"APPLY_ANALYSIS_SMOKE_SHA={TIP}" in env_lines
	assert f"PROMOTE_CYCLE_DISPATCHED doc=analysis/workflow-optimization-2026-08-30.md baseline={TIP} smoke={TIP} pinned=true" in proc.stdout
	assert final.get("tag_deletes", 0) == 0
	assert "pinned=true" in final["github_output"]


def test_pinned_cycle_tag_race_skips_as_cycle_in_flight() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, env_out = _pinned_run(Path(tmp), {"tag_ref_race": True})
		assert not env_out.exists()
	assert proc.returncode == 0
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tag=promote-cycle-frozen" in proc.stdout
	assert final.get("tag_deletes", 0) == 0
	assert not final.get("dispatches")


def test_pinned_cycle_deletes_a_stale_tag_before_freezing() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _pinned_run(Path(tmp), {"pin_tag_exists": True})
	assert "PROMOTE_CYCLE_PIN outcome=stale_tag_deleted" in proc.stdout
	assert final["tag_deletes"] == 1
	assert "PROMOTE_CYCLE_PIN outcome=frozen" in proc.stdout


def test_pinned_cycle_reports_the_stale_tag_age() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _pinned_run(Path(tmp), {"pin_tag_exists": True, "tag_message": "frozen_at=1 cycle_run=5"})
	assert re.search(r"PROMOTE_CYCLE_PIN outcome=stale_tag_deleted age=[0-9]+s", proc.stdout), proc.stdout
	assert final["tag_deletes"] == 1


def test_pinned_cycle_reconciles_an_advanced_branch() -> None:
	state = {
		"pin_branch_patch": "not_ff",
		"pin_branch_tip": PIN_ADVANCED,
		"compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), TIP: {"status": "ahead", "total_commits": 1, "files": []}},
		"gate_runs_sequence": _gate_on("promote-candidate", PIN_ADVANCED),
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, env_out = _pinned_run(Path(tmp), state)
		env_lines = env_out.read_text(encoding="utf-8").splitlines()
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert f"PROMOTE_CYCLE_PIN outcome=candidate_advanced main_tip={TIP} candidate={PIN_ADVANCED}" in proc.stdout
	assert f"object={PIN_ADVANCED}" in final["tag_objects_created"][1]
	assert any("force=true" in patch for patch in final["tag_ref_patches"])
	assert f"APPLY_ANALYSIS_SMOKE_SHA={PIN_ADVANCED}" in env_lines
	# The dispatcher reads docs from the checkout, so it must be the candidate.
	assert ["checkout", "--quiet", "--detach", PIN_ADVANCED] in final["git_calls"]


def test_pinned_cycle_trap_deletes_tag_on_gate_failure() -> None:
	seq = [[], [{"id": 501, "status": "completed", "conclusion": "failure", "head_branch": "promote-candidate", "head_sha": TIP, "display_title": "Test & Mark Stable Release [cycle:777]", "created_at": "2026-09-19T00:00:01Z"}]]
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _pinned_run(Path(tmp), {"gate_runs_sequence": seq})
	assert proc.returncode == 1
	assert "PROMOTE_CYCLE_FAILED reason=smoke_gate_failed run=501" in proc.stdout
	assert final["tag_deletes"] == 1


def test_pinned_cycle_gate_on_main_is_not_matched() -> None:
	# The run is matched on head_branch == promote-candidate; a main run is ignored.
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _pinned_run(Path(tmp), {"gate_runs_sequence": GATE_SUCCESS})
	assert "PROMOTE_CYCLE_FAILED reason=smoke_gate_timeout" in proc.stdout
	assert final["tag_deletes"] == 1


def test_pinned_cycle_head_mismatch_fails_and_releases() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, env_out = _pinned_run(Path(tmp), {"gate_runs_sequence": _gate_on("promote-candidate", ADVANCED_TIP)})
		assert not env_out.exists()
	assert proc.returncode == 1
	assert f"PROMOTE_CYCLE_FAILED reason=pin_head_mismatch gate_head={ADVANCED_TIP} candidate={TIP}" in proc.stdout
	assert final["tag_deletes"] == 1


def test_pinned_cycle_freeze_failure_runs_unpinned() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _pinned_run(Path(tmp), {"pin_branch_patch": "error", "pin_branch_tip": "0" * 40, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), TIP: {"status": "diverged"}}, "gate_runs_sequence": GATE_SUCCESS})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "PROMOTE_CYCLE_PIN outcome=skipped reason=freeze_failed detail=branch_not_fast_forward" in proc.stdout
	assert final["tag_deletes"] == 1
	assert final["dispatches"][0][4] == "main"
	assert "pinned=false" in proc.stdout


def test_pinned_cycle_tag_ref_create_failure_deletes_tag_and_runs_unpinned() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _pinned_run(Path(tmp), {"tag_ref_fail": True, "gate_runs_sequence": GATE_SUCCESS})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "PROMOTE_CYCLE_PIN outcome=skipped reason=freeze_failed detail=tag_ref_create" in proc.stdout
	assert final["tag_deletes"] == 1
	assert final["dispatches"][0][4] == "main"


def test_pinned_cycle_compare_failure_is_reported_as_unavailable() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _pinned_run(Path(tmp), {"pin_branch_patch": "error", "pin_branch_tip": "0" * 40, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), TIP: {}}, "gate_runs_sequence": GATE_SUCCESS})
	assert "PROMOTE_CYCLE_PIN outcome=skipped reason=freeze_failed detail=compare_unavailable" in proc.stdout
	assert final["tag_deletes"] == 1


# --- stable branch must be an ancestor of the candidate (#7888) ---------------

STABLE_BRANCH_OTHER = "7" * 40


def _compare_bases(final: dict) -> list[str]:
	return [c[1].split("/compare/")[1].split("...")[0] for c in final["calls"] if c[:1] == ["api"] and "/compare/" in c[1]]


def test_stable_branch_at_the_tag_commit_needs_no_extra_compare() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_SUCCESS})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "PROMOTE_CYCLE_DISPATCHED" in proc.stdout
	assert _compare_bases(final) == [TAG_COMMIT]
	assert any(c[:1] == ["api"] and c[1].endswith("/git/ref/heads/stable") for c in final["calls"])


def test_stable_branch_identical_to_the_tip_proceeds() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"stable_branch_sha": TIP, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_SUCCESS})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "PROMOTE_CYCLE_DISPATCHED" in proc.stdout
	assert STABLE_BRANCH_OTHER not in _compare_bases(final)


def test_stable_branch_behind_the_tip_with_another_sha_proceeds() -> None:
	state = {
		"stable_branch_sha": STABLE_BRANCH_OTHER,
		"compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), STABLE_BRANCH_OTHER: _compare(["scripts/y.sh"])},
		"gate_runs_sequence": GATE_SUCCESS,
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "PROMOTE_CYCLE_DISPATCHED" in proc.stdout
	assert STABLE_BRANCH_OTHER in _compare_bases(final)


def test_stable_branch_not_an_ancestor_skips_before_the_gate() -> None:
	for status in ("behind", "diverged"):
		state = {
			"stable_branch_sha": STABLE_BRANCH_OTHER,
			"compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), STABLE_BRANCH_OTHER: {"status": status, "total_commits": 0, "files": []}},
			"gate_runs_sequence": GATE_SUCCESS,
		}
		with tempfile.TemporaryDirectory() as tmp:
			proc, final, env_out = _run(Path(tmp), state)
			assert not env_out.exists()
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert f"PROMOTE_CYCLE_SKIPPED reason=base_not_ancestor base={STABLE_BRANCH_OTHER} head={TIP} status={status} ref=heads/stable" in proc.stdout
		assert not final.get("dispatches")


def test_stable_branch_lookup_failure_fails_closed() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"stable_branch_error": True, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_SUCCESS})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=guard_unavailable lookup=branch:stable" in proc.stdout
	assert not final.get("dispatches")


def test_stable_branch_checked_when_the_tag_is_missing() -> None:
	state = {
		"tag_missing": True,
		"stable_branch_sha": STABLE_BRANCH_OTHER,
		"compares": {STABLE_BRANCH_OTHER: {"status": "diverged", "total_commits": 0, "files": []}},
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert "PROMOTE_CYCLE_SKIPPED reason=base_not_ancestor" in proc.stdout and "ref=heads/stable" in proc.stdout
	assert not final.get("dispatches")


def test_pinned_cycle_checks_the_stable_branch_after_the_freeze() -> None:
	# Step 3 sees the branch at the tag commit; by the freeze it moved sideways.
	state = {
		"stable_branch_sequence": [TAG_COMMIT, STABLE_BRANCH_OTHER],
		"compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), STABLE_BRANCH_OTHER: {"status": "diverged", "total_commits": 0, "files": []}},
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, env_out = _pinned_run(Path(tmp), state)
		assert not env_out.exists()
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert f"PROMOTE_CYCLE_PIN outcome=frozen candidate={TIP}" in proc.stdout
	assert f"PROMOTE_CYCLE_SKIPPED reason=base_not_ancestor base={STABLE_BRANCH_OTHER} head={TIP} status=diverged ref=heads/stable" in proc.stdout
	assert f"PROMOTE_CYCLE_FORWARD_MERGE_PENDING prs=none base={STABLE_BRANCH_OTHER} head={TIP} ref=heads/stable" in proc.stdout
	assert not final.get("dispatches")
	assert final["tag_deletes"] == 1


# --- Forward-merge pending alert on a stable-branch divergence (#9919) -------

def _fm_diverged_stable_state(**extra) -> dict:
	state = {
		"stable_branch_sha": STABLE_BRANCH_OTHER,
		"compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), STABLE_BRANCH_OTHER: {"status": "diverged", "total_commits": 0, "files": []}},
	}
	state.update(extra)
	return state


def _fm_open_pull(num: int, ref: str, repo: str = "owner/repo") -> dict:
	return {"number": num, "title": "evil https://phish.example", "html_url": "https://phish.example/x",
		"head": {"ref": ref, "repo": {"full_name": repo}}, "base": {"ref": "main"}}


def _fm_tg_texts(final: dict) -> list[str]:
	return [next(a for a in post if a.startswith("text=")) for post in final["tg_posts"]]


def test_stable_branch_divergence_alerts_open_forward_merge_pr() -> None:
	state = _fm_diverged_stable_state(open_pulls=[
		_fm_open_pull(9891, "auto/forward-merge-stable-1-1"),
		_fm_open_pull(12, "auto/forward-merge-stable-2-1", repo="attacker/repo"),
		_fm_open_pull(13, "ai/issue-13"),
		{"number": 14, "head": {"ref": "auto/forward-merge-stable-3-1", "repo": None}},
	])
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env=TG_ENV)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	pending = f"PROMOTE_CYCLE_FORWARD_MERGE_PENDING prs=9891 base={STABLE_BRANCH_OTHER} head={TIP} ref=heads/stable"
	skipped = f"PROMOTE_CYCLE_SKIPPED reason=base_not_ancestor base={STABLE_BRANCH_OTHER} head={TIP} status=diverged ref=heads/stable"
	assert pending in proc.stdout and skipped in proc.stdout
	assert proc.stdout.index(pending) < proc.stdout.index(skipped)
	assert final["github_output"].strip().endswith("outcome=skipped:base_not_ancestor")
	assert len(final["pulls_reads"]) == 1
	assert "base=main" in final["pulls_reads"][0] and "state=open" in final["pulls_reads"][0]
	texts = _fm_tg_texts(final)
	assert len(texts) == 1
	assert "https://github.com/owner/repo/pull/9891" in texts[0]
	assert "Create a merge commit" in texts[0]
	assert STABLE_BRANCH_OTHER in texts[0] and TIP in texts[0]
	assert "/pull/12" not in texts[0] and "/pull/13" not in texts[0] and "/pull/14" not in texts[0]
	assert "phish" not in texts[0]


def test_stable_branch_divergence_without_forward_merge_pr() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), _fm_diverged_stable_state(), env=TG_ENV)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "PROMOTE_CYCLE_FORWARD_MERGE_PENDING prs=none " in proc.stdout
	texts = _fm_tg_texts(final)
	assert len(texts) == 1
	assert "No open forward-merge PR: check forward-merge-stable-to-main.yml runs" in texts[0]


def test_stable_branch_divergence_forward_merge_lookup_failure_still_skips() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), _fm_diverged_stable_state(pulls_error=True), env=TG_ENV)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "PROMOTE_CYCLE_FORWARD_MERGE_PENDING prs=lookup_failed " in proc.stdout
	assert "PROMOTE_CYCLE_SKIPPED reason=base_not_ancestor" in proc.stdout
	assert final["github_output"].strip().endswith("outcome=skipped:base_not_ancestor")
	texts = _fm_tg_texts(final)
	assert len(texts) == 1 and "lookup failed" in texts[0]
	assert not final.get("dispatches")


def test_other_skips_make_no_forward_merge_lookup() -> None:
	failed_head = "4" * 40
	runs = [{"id": 2, "status": "completed", "event": "schedule", "conclusion": "failure", "head_sha": failed_head, "created_at": "2026-09-18T00:00:00Z"}]
	cases = [
		({"self_runs": runs, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), failed_head: _compare([], status="diverged")}}, {}),
		({"stable_branch_error": True, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}}, {}),
		({"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}}, {"STUB_CANDIDATES": "1"}),
	]
	for state, env in cases:
		with tempfile.TemporaryDirectory() as tmp:
			proc, final, _ = _run(Path(tmp), state, env={**TG_ENV, **env})
		assert "PROMOTE_CYCLE_SKIPPED" in proc.stdout, proc.stdout + proc.stderr
		assert "PROMOTE_CYCLE_FORWARD_MERGE_PENDING" not in proc.stdout
		assert not final.get("pulls_reads")
		assert not any("Create a merge commit" in t for t in _fm_tg_texts(final))


def test_stable_branch_compare_keeps_the_tag_change_log() -> None:
	state = {
		"stable_branch_sha": STABLE_BRANCH_OTHER,
		"compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), STABLE_BRANCH_OTHER: _compare(["scripts/y.sh"])},
		"gate_runs_sequence": GATE_SUCCESS,
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, _final, _ = _run(Path(tmp), state)
	assert "  scripts/x.sh" in proc.stdout
	assert "  scripts/y.sh" not in proc.stdout


def test_stable_hold_active_skips_cycle() -> None:
	# rollback-stable.yml moved the tag back (#9342): no guard runs, nothing
	# is frozen, no gate is dispatched until a deliberate release clears it.
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"stable_hold": "active", "pin_branch": "protected"})
	assert proc.returncode == 0, proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=stable_hold_active to=v1.45.0" in proc.stdout
	assert "outcome=skipped:stable_hold_active" in final["github_output"]
	assert len(final["calls"]) == 1 and "/contents/stable-hold.json?ref=ai%2Fstable-hold" in final["calls"][0][1]
	assert not final.get("dispatches") and not final.get("tag_objects_created")


def test_stable_hold_unknown_skips_cycle() -> None:
	for hold in ("unknown", "malformed"):
		with tempfile.TemporaryDirectory() as tmp:
			proc, final, _ = _run(Path(tmp), {"stable_hold": hold}, env={"GH_RETRY_MAX_ATTEMPTS": "1"})
		assert proc.returncode == 0, proc.stderr
		assert "PROMOTE_CYCLE_SKIPPED reason=stable_hold_unknown" in proc.stdout, hold
		assert "outcome=skipped:stable_hold_unknown" in final["github_output"], hold
		assert not final.get("dispatches"), hold


def test_stable_hold_inactive_keeps_existing_behaviour() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_SUCCESS})
	assert proc.returncode == 0, proc.stderr
	assert "stable_hold" not in proc.stdout
	assert "/contents/stable-hold.json" in final["calls"][0][1]
	assert "PROMOTE_CYCLE_DISPATCHED" in proc.stdout


# --- Bounded hold for human-latched tracking issues (stuck-states P4) --------

TG_ENV = {"TG_BOT_SECRET": "test-secret", "TG_ADMIN_CHAT_ID": "123"}


def _hours_ago(hours: float) -> str:
	return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _graphql_calls(final: dict) -> int:
	# The hold guard's LabeledEvent batch only; the release-blocker
	# untrusted-hold check makes its own comments batch on cycle_in_flight.
	return sum(1 for query in final.get("graphql_queries", []) if "LABELED_EVENT" in query)


def test_hold_release_disabled_keeps_todays_skip_and_makes_no_graphql_call() -> None:
	state = {"in_flight": [42], "in_flight_labels": {"42": ["ai:blocked"]}, "latch_events": {"42": [{"label": "ai:blocked", "createdAt": _hours_ago(30)}]}}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env={"PROMOTE_CYCLE_HOLD_RELEASE_ENABLED": "false"})
	assert proc.returncode == 0, proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42" in proc.stdout
	assert "PROMOTE_CYCLE_HOLD_RELEASED" not in proc.stdout
	assert _graphql_calls(final) == 0
	assert not final.get("dispatches")


def test_hold_without_latch_label_makes_no_graphql_call() -> None:
	state = {"in_flight": [42], "in_flight_labels": {"42": ["ai:orchestrator-tracking", "ai:comprehensive-test-pending"]}}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42" in proc.stdout
	assert _graphql_calls(final) == 0


def test_old_latch_releases_the_hold_and_alerts() -> None:
	state = {
		"in_flight": [42],
		"in_flight_labels": {"42": ["ai:orchestrator-tracking", "ai:blocked"]},
		"latch_events": {"42": [{"label": "ai:blocked", "createdAt": _hours_ago(30)}]},
		"gate_runs_sequence": GATE_SUCCESS,
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env=TG_ENV)
	assert proc.returncode == 0, proc.stderr
	assert re.search(r"^PROMOTE_CYCLE_HOLD_RELEASED tracking_issue=42 reason=ai:blocked latch_age_secs=\d+ max_hours=24$", proc.stdout, re.MULTILINE), proc.stdout
	assert "reason=cycle_in_flight" not in proc.stdout
	assert "PROMOTE_CYCLE_DISPATCHED" in proc.stdout
	assert _graphql_calls(final) == 1
	assert len(final["tg_posts"]) == 1
	text = next(a for a in final["tg_posts"][0] if a.startswith("text="))
	assert "WARNING" in text and "#42" in text
	assert "test-secret" not in proc.stdout + proc.stderr


def test_recent_latch_keeps_holding() -> None:
	state = {"in_flight": [42], "in_flight_labels": {"42": ["ai:needs-human"]}, "latch_events": {"42": [{"label": "ai:needs-human", "createdAt": _hours_ago(2)}]}}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env=TG_ENV)
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42" in proc.stdout
	assert "PROMOTE_CYCLE_HOLD_RELEASED" not in proc.stdout
	assert _graphql_calls(final) == 1
	assert final["tg_posts"] == []


def test_custom_cap_releases_a_younger_latch() -> None:
	state = {"in_flight": [42], "in_flight_labels": {"42": ["ai:validation-failed"]}, "latch_events": {"42": [{"label": "ai:validation-failed", "createdAt": _hours_ago(2)}]}}
	with tempfile.TemporaryDirectory() as tmp:
		proc, _final, _ = _run(Path(tmp), state, env={"PROMOTE_CYCLE_HOLD_MAX_HOURS": "1"})
	assert "PROMOTE_CYCLE_HOLD_RELEASED tracking_issue=42 reason=ai:validation-failed" in proc.stdout
	assert "max_hours=1" in proc.stdout
	assert "reason=cycle_in_flight" not in proc.stdout


def test_newest_of_several_latch_labels_sets_the_age() -> None:
	state = {
		"in_flight": [42],
		"in_flight_labels": {"42": ["ai:blocked", "ai:needs-human"]},
		"latch_events": {"42": [{"label": "ai:blocked", "createdAt": _hours_ago(48)}, {"label": "ai:needs-human", "createdAt": _hours_ago(1)}]},
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, _final, _ = _run(Path(tmp), state)
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42" in proc.stdout
	assert "PROMOTE_CYCLE_HOLD_RELEASED" not in proc.stdout


def test_missing_label_history_keeps_holding() -> None:
	for has_previous in (False, True):
		state = {
			"in_flight": [42],
			"in_flight_labels": {"42": ["ai:blocked", "ai:harness-broken"]},
			"latch_events": {"42": [{"label": "ai:blocked", "createdAt": _hours_ago(48)}]},
			"graphql_has_previous": has_previous,
		}
		with tempfile.TemporaryDirectory() as tmp:
			proc, _final, _ = _run(Path(tmp), state)
		assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42" in proc.stdout, has_previous
		assert "::warning::Promote cycle hold: tracking issue #42 keeps holding (history_incomplete)" in proc.stdout
		assert "PROMOTE_CYCLE_HOLD_RELEASED" not in proc.stdout


def test_unparseable_latch_timestamp_keeps_holding() -> None:
	state = {"in_flight": [42], "in_flight_labels": {"42": ["ai:blocked"]}, "latch_events": {"42": [{"label": "ai:blocked", "createdAt": "not-a-date"}]}}
	with tempfile.TemporaryDirectory() as tmp:
		proc, _final, _ = _run(Path(tmp), state)
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42" in proc.stdout
	assert "(history_unparseable)" in proc.stdout


def test_graphql_failure_or_wrong_alias_number_keeps_holding() -> None:
	events = {"42": [{"label": "ai:blocked", "createdAt": _hours_ago(48)}]}
	for extra, marker in (({"graphql_error": True}, "label history unavailable"), ({"graphql_wrong_number": True}, "(history_unverified)")):
		state = {"in_flight": [42], "in_flight_labels": {"42": ["ai:blocked"]}, "latch_events": events, **extra}
		with tempfile.TemporaryDirectory() as tmp:
			proc, final, _ = _run(Path(tmp), state)
		assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42" in proc.stdout, extra
		assert marker in proc.stdout, (extra, proc.stdout)
		assert "PROMOTE_CYCLE_HOLD_RELEASED" not in proc.stdout
		assert not final.get("dispatches")


def test_mixed_holders_skip_lists_only_the_remaining_issue() -> None:
	state = {
		"in_flight": [42, 43],
		"in_flight_labels": {"42": ["ai:blocked"], "43": ["ai:security-pass-failed"]},
		"latch_events": {"42": [{"label": "ai:blocked", "createdAt": _hours_ago(30)}], "43": [{"label": "ai:security-pass-failed", "createdAt": _hours_ago(3)}]},
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert "PROMOTE_CYCLE_HOLD_RELEASED tracking_issue=42 reason=ai:blocked" in proc.stdout
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=43\n" in proc.stdout
	assert _graphql_calls(final) == 1
	query = final["graphql_queries"][0]
	assert "i42:issue(number:42)" in query and "i43:issue(number:43)" in query


def test_unlatched_holder_still_holds_beside_a_released_one() -> None:
	state = {
		"in_flight": [42, 44],
		"in_flight_labels": {"42": ["ai:blocked"], "44": []},
		"latch_events": {"42": [{"label": "ai:blocked", "createdAt": _hours_ago(30)}]},
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert "PROMOTE_CYCLE_HOLD_RELEASED tracking_issue=42" in proc.stdout
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=44\n" in proc.stdout
	# Only latch candidates are queried.
	assert "i44:" not in final["graphql_queries"][0]


def test_invalid_hold_max_hours_falls_back_to_24() -> None:
	for bad in ("abc", "0", "08", "1234567"):
		state = {"in_flight": [42], "in_flight_labels": {"42": ["ai:blocked"]}, "latch_events": {"42": [{"label": "ai:blocked", "createdAt": _hours_ago(30)}]}, "gate_runs_sequence": GATE_SUCCESS}
		with tempfile.TemporaryDirectory() as tmp:
			proc, _final, _ = _run(Path(tmp), state, env={"PROMOTE_CYCLE_HOLD_MAX_HOURS": bad})
		assert proc.returncode == 0, (bad, proc.stderr)
		assert "::warning::PROMOTE_CYCLE_HOLD_MAX_HOURS must be a positive integer; using 24." in proc.stdout, bad
		assert "PROMOTE_CYCLE_HOLD_RELEASED tracking_issue=42 reason=ai:blocked" in proc.stdout, bad
		assert "max_hours=24" in proc.stdout, bad


def test_cycle_step_env_wires_the_hold_and_telegram() -> None:
	text = (REPO_ROOT / ".github" / "workflows" / "promote-main-to-stable.yml").read_text(encoding="utf-8")
	cycle_job = text.split("\n  cycle:\n", 1)[1].split("\n  promote:\n", 1)[0]
	for row in (
		"PROMOTE_CYCLE_HOLD_RELEASE_ENABLED: ${{ vars.PROMOTE_CYCLE_HOLD_RELEASE_ENABLED || 'true' }}",
		"PROMOTE_CYCLE_HOLD_MAX_HOURS: ${{ vars.PROMOTE_CYCLE_HOLD_MAX_HOURS || '24' }}",
		"TG_BOT_SECRET: ${{ secrets.TG_BOT_SECRET }}",
		"TG_ADMIN_CHAT_ID: ${{ vars.TG_ADMIN_CHAT_ID || '' }}",
		"TG_CHAT_ID: ${{ vars.TG_ADMIN_CHAT_ID || '' }}",
		"ALERT_MSG_LEVEL: ${{ vars.ALERT_MSG_LEVEL || 'WARNING' }}",
	):
		assert f"          {row}\n" in cycle_job, row


def test_release_reason_names_the_label_with_the_newest_event() -> None:
	state = {
		"in_flight": [42],
		"in_flight_labels": {"42": ["ai:harness-broken", "ai:blocked"]},
		"latch_events": {"42": [{"label": "ai:harness-broken", "createdAt": _hours_ago(48)}, {"label": "ai:blocked", "createdAt": _hours_ago(30)}]},
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, _final, _ = _run(Path(tmp), state)
	match = re.search(r"^PROMOTE_CYCLE_HOLD_RELEASED tracking_issue=42 reason=(\S+) latch_age_secs=(\d+) ", proc.stdout, re.MULTILINE)
	assert match, proc.stdout
	assert match.group(1) == "ai:blocked"
	assert 29 * 3600 < int(match.group(2)) < 31 * 3600


def test_graphql_failure_reason_is_logged() -> None:
	state = {"in_flight": [42], "in_flight_labels": {"42": ["ai:blocked"]}, "latch_events": {"42": [{"label": "ai:blocked", "createdAt": _hours_ago(48)}]}, "graphql_error": True}
	with tempfile.TemporaryDirectory() as tmp:
		proc, _final, _ = _run(Path(tmp), state)
	match = re.search(r"^::warning::Promote cycle hold: GraphQL label history read failed: (.+)$", proc.stdout + proc.stderr, re.MULTILINE)
	assert match, proc.stdout + proc.stderr
	assert match.group(1).strip() and match.group(1) != "no error output"
	assert "::" not in match.group(1)


def test_released_tick_runs_the_cycle_unpinned() -> None:
	state = {
		"in_flight": [42],
		"in_flight_labels": {"42": ["ai:blocked"]},
		"latch_events": {"42": [{"label": "ai:blocked", "createdAt": _hours_ago(30)}]},
		"gate_runs_sequence": GATE_SUCCESS,
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _pinned_run(Path(tmp), state, env=TG_ENV)
	assert "PROMOTE_CYCLE_HOLD_RELEASED tracking_issue=42" in proc.stdout
	# The pinned fixture carries tg_helpers.sh, so the release alert is sent.
	assert len(final["tg_posts"]) == 1
	_assert_unpinned_dispatch(proc, final, "released_cycle_holds_pin")
	assert "PROMOTE_CYCLE_PIN outcome=stale_tag_deleted" not in proc.stdout


def test_released_issue_keeps_holding_while_the_freeze_tag_exists() -> None:
	state = {
		"in_flight": [42],
		"in_flight_labels": {"42": ["ai:blocked"]},
		"latch_events": {"42": [{"label": "ai:blocked", "createdAt": _hours_ago(30)}]},
		"pin_tag_exists": True,
		"gate_runs_sequence": GATE_SUCCESS,
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _pinned_run(Path(tmp), state, env=TG_ENV)
	assert proc.returncode == 0, proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42 tag=promote-cycle-frozen" in proc.stdout
	assert "PROMOTE_CYCLE_HOLD_RELEASED" not in proc.stdout
	assert not final.get("dispatches")
	assert not final.get("tag_deletes")
	assert final["tg_posts"] == []


def test_released_issue_freeze_tag_lookup_failure_fails_closed() -> None:
	state = {
		"in_flight": [42],
		"in_flight_labels": {"42": ["ai:blocked"]},
		"latch_events": {"42": [{"label": "ai:blocked", "createdAt": _hours_ago(30)}]},
		"pin_tag_lookup_error": True,
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env={"GH_RETRY_MAX_ATTEMPTS": "1"})
	assert "PROMOTE_CYCLE_SKIPPED reason=guard_unavailable lookup=tag:promote-cycle-frozen" in proc.stdout
	assert not final.get("dispatches")


def test_freeze_tag_is_ignored_with_pinning_disabled() -> None:
	state = {
		"in_flight": [42],
		"in_flight_labels": {"42": ["ai:blocked"]},
		"latch_events": {"42": [{"label": "ai:blocked", "createdAt": _hours_ago(30)}]},
		"pin_tag_exists": True,
		"gate_runs_sequence": GATE_SUCCESS,
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, _final, _ = _run(Path(tmp), state, env={"PROMOTE_CYCLE_PIN_ENABLED": "false"})
	assert "PROMOTE_CYCLE_HOLD_RELEASED tracking_issue=42" in proc.stdout
	assert "reason=cycle_in_flight" not in proc.stdout
	assert "PROMOTE_CYCLE_DISPATCHED" in proc.stdout


# --- Release-blocker reporters (stuck-states P4 / Phase 2b, Refs #8291) ------

STABLE_GATE_BUSY = [{"id": 400, "status": "in_progress", "conclusion": None, "head_branch": "stable", "head_sha": "9" * 40, "display_title": "Test & Mark Stable Release", "created_at": "2026-09-18T23:50:00Z"}]
GATE_BUSY_ENV = {"PROMOTE_CYCLE_GATE_IDLE_WAIT_SECS": "1"}
UNTRUSTED_ALERT = "## ⚠️ Untrusted apply-analysis marker\n\nThis tracking issue carries `ai:comprehensive-test-pending` but ..."


def _reports(final: dict) -> list[dict]:
	return [body["client_payload"]["report"] for body in final.get("heal_dispatches", [])]


def _prior_tick(run_id: int, run_number: int, hours: float, skip: str = "gate_busy", conclusion: str = "success") -> tuple[dict, dict, dict]:
	"""An earlier scheduled cycle run, its jobs listing and its cycle job log."""
	run = {"id": run_id, "run_number": run_number, "status": "completed", "event": "schedule", "conclusion": conclusion, "head_sha": TIP, "created_at": _hours_ago(hours)}
	jobs = {str(run_id): {"jobs": [{"id": run_id + 9000, "name": "cycle"}]}}
	log = {str(run_id + 9000): f"2026-11-02T00:00:01.0000000Z Waiting\n2026-11-02T00:30:01.1234567Z PROMOTE_CYCLE_SKIPPED reason={skip} active_runs=1 waited=1800s\r\n"}
	return run, jobs, log


def _streak_state(*ticks: tuple[dict, dict, dict], **extra) -> dict:
	state = {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_idle_sequence": [STABLE_GATE_BUSY], "self_runs": [], "self_run_jobs": {}, "job_logs": {}}
	for run, jobs, log in ticks:
		state["self_runs"].append(run)
		state["self_run_jobs"].update(jobs)
		state["job_logs"].update(log)
	state.update(extra)
	return state


def test_gate_busy_streak_reports_cycle_gate_unavailable_once() -> None:
	state = _streak_state(_prior_tick(701, 11, 24), _prior_tick(700, 10, 48, skip="smoke_gate_cancelled"))
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env=GATE_BUSY_ENV)
	assert proc.returncode == 0, proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=gate_busy" in proc.stdout
	assert "outcome=skipped:gate_busy" in final["github_output"]
	assert proc.stdout.index("RELEASE_BLOCKER_REPORTED reason=cycle_gate_unavailable") < proc.stdout.index("PROMOTE_CYCLE_SKIPPED")
	assert re.search(rf"^RELEASE_BLOCKER_REPORTED reason=cycle_gate_unavailable age=\d+ branch=main sha={TIP} run_ref=none$", proc.stdout, re.MULTILINE), proc.stdout
	reports = _reports(final)
	assert len(reports) == 1
	assert final["heal_dispatches"][0]["event_type"] == "workflow-failure-heal"
	report = reports[0]
	assert report["source_kind"] == "release_blocker"
	assert report["blocker_reason"] == "cycle_gate_unavailable"
	assert report["head_branch"] == "main"
	assert report["head_sha"] == TIP
	assert report["run_refs"] == []
	assert report["workflow_name"] == "Promote main to stable"
	assert report["reporter_run"]["run_id"] == "777"
	assert report["blocker_age_secs"] >= 47 * 3600
	lines = report["blocker_evidence"].splitlines()
	assert lines[0] == "reason=cycle_gate_unavailable"
	assert any("actions/runs/777 reason=gate_busy" in line for line in lines)
	assert any("actions/runs/700 reason=smoke_gate_cancelled" in line for line in lines)
	assert len(final["self_jobs_reads"]) == 2 and len(final["log_reads"]) == 2


def test_gate_busy_without_enough_prior_ticks_sends_nothing() -> None:
	state = _streak_state(_prior_tick(701, 11, 24))
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env=GATE_BUSY_ENV)
	assert "PROMOTE_CYCLE_SKIPPED reason=gate_busy" in proc.stdout
	assert not final.get("heal_dispatches")
	assert not final.get("self_jobs_reads") and not final.get("log_reads")
	assert "RELEASE_BLOCKER_" not in proc.stdout


def test_prior_tick_with_another_skip_breaks_the_streak() -> None:
	state = _streak_state(_prior_tick(701, 11, 24), _prior_tick(700, 10, 48, skip="no_code_changes"))
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env=GATE_BUSY_ENV)
	assert "PROMOTE_CYCLE_SKIPPED reason=gate_busy" in proc.stdout
	assert not final.get("heal_dispatches")
	assert "RELEASE_BLOCKER_REPORTED" not in proc.stdout


def test_non_success_prior_tick_makes_no_job_or_log_read() -> None:
	state = _streak_state(_prior_tick(701, 11, 24), _prior_tick(700, 10, 48, conclusion="failure"))
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env=GATE_BUSY_ENV)
	assert "PROMOTE_CYCLE_SKIPPED reason=gate_busy" in proc.stdout
	assert not final.get("heal_dispatches")
	assert not final.get("self_jobs_reads") and not final.get("log_reads")


def test_smoke_gate_cancelled_streak_reports() -> None:
	seq = [
		[],
		[{"id": 500, "status": "completed", "conclusion": "cancelled", "head_branch": "main", "head_sha": TIP, "display_title": "Test & Mark Stable Release [cycle:777]", "created_at": "2026-09-19T00:00:01Z"}],
	]
	state = _streak_state(_prior_tick(701, 11, 24, skip="smoke_gate_cancelled"), _prior_tick(700, 10, 48), gate_runs_sequence=seq, gate_idle_sequence=[])
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=smoke_gate_cancelled run=500" in proc.stdout
	reports = _reports(final)
	assert [r["blocker_reason"] for r in reports] == ["cycle_gate_unavailable"]
	assert "reason=smoke_gate_cancelled detail=run=500" in reports[0]["blocker_evidence"]


def test_cycle_gate_unavailable_evidence_names_the_cancelled_gate_run() -> None:
	# Issue #10992: the evidence carries a whole `gate_run=` line naming the
	# cancelled gate run (key run=), placed before the earlier ticks.
	seq = [
		[],
		[{"id": 500, "status": "completed", "conclusion": "cancelled", "head_branch": "main", "head_sha": TIP, "display_title": "Test & Mark Stable Release [cycle:777]", "created_at": "2026-09-19T00:00:01Z"}],
	]
	state = _streak_state(_prior_tick(701, 11, 24, skip="smoke_gate_cancelled"), _prior_tick(700, 10, 48), gate_runs_sequence=seq, gate_idle_sequence=[])
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr
	reports = _reports(final)
	assert [r["blocker_reason"] for r in reports] == ["cycle_gate_unavailable"]
	lines = reports[0]["blocker_evidence"].splitlines()
	assert "gate_run=500 gate_run_key=run" in lines
	gate_idx = lines.index("gate_run=500 gate_run_key=run")
	assert "reason=smoke_gate_cancelled detail=run=500" in lines[gate_idx - 1]
	assert all("actions/runs/70" not in line for line in lines[:gate_idx])
	# A gate_busy streak names no gate run.
	busy = _streak_state(_prior_tick(701, 11, 24), _prior_tick(700, 10, 48, skip="smoke_gate_cancelled"))
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), busy, env=GATE_BUSY_ENV)
	assert proc.returncode == 0, proc.stderr
	reports = _reports(final)
	assert [r["blocker_reason"] for r in reports] == ["cycle_gate_unavailable"]
	assert "gate_run=none gate_run_key=none" in reports[0]["blocker_evidence"].splitlines()


def test_log_read_error_is_guard_unavailable_and_keeps_the_tick() -> None:
	state = _streak_state(_prior_tick(701, 11, 24), _prior_tick(700, 10, 48), job_logs_error=True)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env=GATE_BUSY_ENV)
	assert proc.returncode == 0, proc.stderr
	assert "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=cycle_gate_unavailable lookup=logs run=701" in proc.stdout
	assert "PROMOTE_CYCLE_SKIPPED reason=gate_busy" in proc.stdout
	assert "outcome=skipped:gate_busy" in final["github_output"]
	assert not final.get("heal_dispatches")


def _untrusted_state(comments: list[dict]) -> dict:
	return {"in_flight": [42], "in_flight_labels": {"42": ["ai:orchestrator-tracking", "ai:comprehensive-test-pending"]}, "issue_comments_gql": {"42": comments}}


def _gql_comment(body: str, hours: float, login: str = "owner", association: str = "OWNER") -> dict:
	return {"createdAt": _hours_ago(hours), "body": body, "authorAssociation": association, "author": {"login": login}}


def test_old_untrusted_marker_alert_reports_cycle_held_untrusted_marker() -> None:
	state = _untrusted_state([_gql_comment(UNTRUSTED_ALERT, 30), _gql_comment("state", 1, login="github-actions", association="NONE")])
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42" in proc.stdout
	reports = _reports(final)
	assert [r["blocker_reason"] for r in reports] == ["cycle_held_untrusted_marker"]
	assert reports[0]["head_branch"] == "main"
	assert reports[0]["head_sha"] == TIP
	assert reports[0]["blocker_evidence"].splitlines()[0] == "reason=cycle_held_untrusted_marker"
	assert "/issues/42 alerted_at=" in reports[0]["blocker_evidence"]
	query = next(q for q in final["graphql_queries"] if "u42:issue" in q)
	assert "comments(last:30)" in query
	assert _graphql_calls(final) == 0


def test_untrusted_hold_not_reported_when_young_superseded_or_untrusted() -> None:
	baseline = "apply-analysis-source-doc: x\napply-analysis-cycle-baseline-sha: " + "a" * 40
	cases = {
		"young": [_gql_comment(UNTRUSTED_ALERT, 2)],
		"superseded": [_gql_comment(UNTRUSTED_ALERT, 30), _gql_comment(baseline, 20, login="github-actions", association="NONE")],
		"untrusted_author": [_gql_comment(UNTRUSTED_ALERT, 30, login="drive-by", association="NONE")],
	}
	for name, comments in cases.items():
		with tempfile.TemporaryDirectory() as tmp:
			proc, final, _ = _run(Path(tmp), _untrusted_state(comments))
		assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42" in proc.stdout, name
		assert not final.get("heal_dispatches"), name
		assert "RELEASE_BLOCKER_REPORTED" not in proc.stdout, name


def test_untrusted_comments_read_failure_is_guard_unavailable() -> None:
	state = {**_untrusted_state([_gql_comment(UNTRUSTED_ALERT, 30)]), "graphql_error": True}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert "RELEASE_BLOCKER_REPORT_SKIPPED reason=guard_unavailable blocker=cycle_held_untrusted_marker lookup=untrusted_comments" in proc.stdout
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42" in proc.stdout
	assert not final.get("heal_dispatches")


def _stale_compare(commit_hours: float) -> dict:
	entry = _compare(["scripts/x.sh"])
	entry["commits"] = [{"commit": {"committer": {"date": _hours_ago(commit_hours)}}}]
	return entry


def _stale_state(commit_hours: float, marker_hours: float | None) -> dict:
	comments = [{"body": "apply-analysis-source-doc: x\napply-analysis-cycle-baseline-sha: " + OLD_BASELINE, "user": {"login": "github-actions[bot]"}, "author_association": "NONE"}]
	if marker_hours is not None:
		comments[0]["created_at"] = _hours_ago(marker_hours)
	return {
		"compares": {TAG_COMMIT: _stale_compare(commit_hours), OLD_BASELINE: _compare(["docs/a.md"])},
		"last_cycle_issue": 9,
		"last_cycle_baseline": OLD_BASELINE,
		"cycle_comments": comments,
	}


def test_cycle_stale_reports_when_the_later_clock_is_past_the_threshold() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), _stale_state(commit_hours=200, marker_hours=80))
	assert proc.returncode == 0, proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=no_code_changes_since_last_cycle" in proc.stdout
	reports = _reports(final)
	assert [r["blocker_reason"] for r in reports] == ["cycle_stale"]
	# max(marker 80h ago, oldest commit 200h ago) = 80h.
	assert 79 * 3600 <= reports[0]["blocker_age_secs"] <= 81 * 3600
	evidence = reports[0]["blocker_evidence"]
	assert evidence.splitlines()[0] == "reason=cycle_stale"
	assert "skip_reason=no_code_changes_since_last_cycle" in evidence
	# Issue #10992: the masked skip detail is carried; it names no gate run.
	assert any(line.startswith("skip_detail=base=") for line in evidence.splitlines()), evidence
	assert "gate_run=none gate_run_key=none" in evidence.splitlines()


def test_cycle_stale_not_reported_under_the_threshold_or_for_excluded_skips() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), _stale_state(commit_hours=200, marker_hours=10))
	assert "PROMOTE_CYCLE_SKIPPED reason=no_code_changes_since_last_cycle" in proc.stdout
	assert not final.get("heal_dispatches")
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _stale_compare(200)}}, env={"STUB_CANDIDATES": "1"})
	assert "PROMOTE_CYCLE_SKIPPED reason=insufficient_docs" in proc.stdout
	assert not final.get("heal_dispatches")
	assert "RELEASE_BLOCKER_" not in proc.stdout
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"in_flight": [42], "compares": {TAG_COMMIT: _stale_compare(200)}})
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight" in proc.stdout
	assert not final.get("heal_dispatches")


def test_only_one_report_per_tick() -> None:
	state = _streak_state(_prior_tick(701, 11, 24), _prior_tick(700, 10, 48))
	state["compares"] = {TAG_COMMIT: _stale_compare(200)}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env=GATE_BUSY_ENV)
	assert [r["blocker_reason"] for r in _reports(final)] == ["cycle_gate_unavailable"]
	assert proc.stdout.count("RELEASE_BLOCKER_REPORTED") == 1


def test_kill_switch_sends_nothing_and_reads_nothing() -> None:
	state = _streak_state(_prior_tick(701, 11, 24), _prior_tick(700, 10, 48))
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env={**GATE_BUSY_ENV, "RELEASE_BLOCKER_HEAL_ENABLED": "false"})
	assert "RELEASE_BLOCKER_REPORT_SKIPPED reason=disabled" in proc.stdout
	assert "PROMOTE_CYCLE_SKIPPED reason=gate_busy" in proc.stdout
	assert not final.get("heal_dispatches")
	assert not final.get("self_jobs_reads") and not final.get("log_reads")
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), _untrusted_state([_gql_comment(UNTRUSTED_ALERT, 30)]), env={"RELEASE_BLOCKER_HEAL_ENABLED": "false"})
	assert not final.get("graphql_queries")
	assert not final.get("heal_dispatches")


def test_denied_dispatch_alerts_and_keeps_the_tick_outcome() -> None:
	state = _streak_state(_prior_tick(701, 11, 24), _prior_tick(700, 10, 48), heal_dispatch_error=True)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env={**GATE_BUSY_ENV, **TG_ENV, "GH_RETRY_MAX_ATTEMPTS": "1"})
	assert proc.returncode == 0, proc.stderr
	assert "RELEASE_BLOCKER_REPORT_SKIPPED reason=dispatch_denied blocker=cycle_gate_unavailable detail=" in proc.stdout
	assert "PROMOTE_CYCLE_SKIPPED reason=gate_busy" in proc.stdout
	assert "outcome=skipped:gate_busy" in final["github_output"]
	assert len(final["tg_posts"]) == 1
	text = next(a for a in final["tg_posts"][0] if a.startswith("text="))
	assert "WARNING" in text and "cycle_gate_unavailable" in text
	assert "test-secret" not in proc.stdout + proc.stderr


def test_invalid_release_blocker_settings_warn_and_fall_back() -> None:
	env = {"RELEASE_BLOCKER_CYCLE_SKIP_STREAK": "11", "RELEASE_BLOCKER_UNTRUSTED_HOLD_SECS": "1d", "RELEASE_BLOCKER_CYCLE_STALE_SECS": "-5"}
	with tempfile.TemporaryDirectory() as tmp:
		proc, _final, _ = _run(Path(tmp), {"in_flight": [42]}, env=env)
	assert proc.returncode == 0, proc.stderr
	assert "::warning::RELEASE_BLOCKER_CYCLE_SKIP_STREAK must be an integer from 1 to 10 (got '11'); using 3." in proc.stdout
	assert "::warning::RELEASE_BLOCKER_UNTRUSTED_HOLD_SECS must be a non-negative integer (got '1d'); using 86400." in proc.stdout
	assert "::warning::RELEASE_BLOCKER_CYCLE_STALE_SECS must be a non-negative integer (got '-5'); using 259200." in proc.stdout
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42" in proc.stdout


def test_cycle_job_grants_oidc_and_wires_the_reporter_settings() -> None:
	text = (REPO_ROOT / ".github" / "workflows" / "promote-main-to-stable.yml").read_text(encoding="utf-8")
	cycle_job = text.split("\n  cycle:\n", 1)[1].split("\n  promote:\n", 1)[0]
	permissions = cycle_job.split("    permissions:\n", 1)[1].split("\n    steps:\n", 1)[0]
	assert "      id-token: write" in permissions
	for row in (
		"RELEASE_BLOCKER_HEAL_ENABLED: ${{ vars.RELEASE_BLOCKER_HEAL_ENABLED || 'true' }}",
		"RELEASE_BLOCKER_CYCLE_SKIP_STREAK: ${{ vars.RELEASE_BLOCKER_CYCLE_SKIP_STREAK || '3' }}",
		"RELEASE_BLOCKER_UNTRUSTED_HOLD_SECS: ${{ vars.RELEASE_BLOCKER_UNTRUSTED_HOLD_SECS || '86400' }}",
		"RELEASE_BLOCKER_CYCLE_STALE_SECS: ${{ vars.RELEASE_BLOCKER_CYCLE_STALE_SECS || '259200' }}",
	):
		assert f"          {row}\n" in cycle_job, row


def test_untrusted_alert_heading_matches_the_poller() -> None:
	# The detector regex in promote_main_cycle.sh must match the heading the
	# poller posts (orchestrate_poll_process.sh), or the reporter goes silent.
	script = SCRIPT.read_text(encoding="utf-8")
	assert 'test("^## .{0,8}Untrusted apply-analysis marker")' in script
	poller = (REPO_ROOT / "scripts" / "orchestrate_poll_process.sh").read_text(encoding="utf-8")
	headings = [line.split('"', 1)[1] for line in poller.splitlines() if "Untrusted apply-analysis marker" in line and 'post_tracking_comment "' in line]
	assert headings, "poller no longer posts the untrusted-marker alert"
	assert all(re.match(r"^## .{0,8}Untrusted apply-analysis marker", heading) for heading in headings)


def test_leading_zero_untrusted_hold_threshold_still_detects() -> None:
	# 0086400 passes validation; it must reach jq --argjson as 86400.
	state = _untrusted_state([_gql_comment(UNTRUSTED_ALERT, 30)])
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env={"RELEASE_BLOCKER_UNTRUSTED_HOLD_SECS": "0086400"})
	assert proc.returncode == 0, proc.stderr
	assert "lookup=untrusted_parse" not in proc.stdout
	assert [r["blocker_reason"] for r in _reports(final)] == ["cycle_held_untrusted_marker"]


def test_ansi_coloured_prior_log_still_counts_toward_the_streak() -> None:
	first = _prior_tick(701, 11, 24)
	second = _prior_tick(700, 10, 48)
	log_id = str(700 + 9000)
	second[2][log_id] = "2026-11-02T00:30:01.1234567Z \x1b[36;1mPROMOTE_CYCLE_SKIPPED reason=gate_busy active_runs=1\x1b[0m\n"
	state = _streak_state(first, second)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env=GATE_BUSY_ENV)
	assert proc.returncode == 0, proc.stderr
	assert [r["blocker_reason"] for r in _reports(final)] == ["cycle_gate_unavailable"]


def test_failed_baseline_search_never_reports_cycle_stale() -> None:
	# guard_unavailable before guard 4's marker read must not fall back to the
	# oldest-commit clock alone (it would report a stale cycle falsely).
	state = {**_stale_state(commit_hours=200, marker_hours=1), "baseline_search_error": True}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env={"GH_RETRY_MAX_ATTEMPTS": "1"})
	assert proc.returncode == 0, proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=guard_unavailable" in proc.stdout
	assert not final.get("heal_dispatches")
	assert "RELEASE_BLOCKER_REPORTED" not in proc.stdout


def _diverged_stable_state(marker_hours: float) -> dict:
	state = {**_stale_state(commit_hours=200, marker_hours=marker_hours), "stable_branch_sha": STABLE_BRANCH_OTHER}
	state["compares"][STABLE_BRANCH_OTHER] = {"status": "diverged", "total_commits": 0, "files": []}
	return state


def test_diverged_stable_branch_still_reports_cycle_stale() -> None:
	# base_not_ancestor on heads/stable skips before guard 4 on every tick; the
	# reporter reads the baseline marker itself, so the clock is still the
	# later of the marker (80h) and the oldest unreleased commit (200h).
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), _diverged_stable_state(marker_hours=80))
	assert proc.returncode == 0, proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=base_not_ancestor" in proc.stdout and "ref=heads/stable" in proc.stdout
	reports = _reports(final)
	assert [r["blocker_reason"] for r in reports] == ["cycle_stale"]
	assert "skip_reason=base_not_ancestor" in reports[0]["blocker_evidence"]
	assert "baseline_marker_at=none" not in reports[0]["blocker_evidence"]
	assert 79 * 3600 <= reports[0]["blocker_age_secs"] <= 81 * 3600


def test_diverged_stable_branch_with_recent_marker_does_not_report() -> None:
	# A recent cycle marker keeps a stable-diverged tick (hotfix before
	# sync-to-main) from reporting on the oldest-commit clock alone.
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), _diverged_stable_state(marker_hours=1))
	assert proc.returncode == 0, proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=base_not_ancestor" in proc.stdout
	assert not final.get("heal_dispatches")
	assert "RELEASE_BLOCKER_REPORTED" not in proc.stdout


# --- Runner-wait check and poller retry (issue #10037) ---

PROMOTE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "promote-main-to-stable.yml"
RETRY_TITLE = "Promote main to stable [cycle-retry]"
MARKER_STEP = "Record runner-wait skip for the poller retry"


def _rw_minutes_ago(minutes: float) -> str:
	return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rw_recent_gate_only(hours_ago: float = 2) -> list:
	# The newest gate-only run is younger than the 24 h window: bound open.
	return [{"id": 450, "status": "completed", "conclusion": "success", "head_branch": "main", "head_sha": "6" * 40,
		"display_title": "Test & Mark Stable Release [cycle:600]", "created_at": _rw_minutes_ago(hours_ago * 60)}]


def _rw_queued(run_id: int, minutes_ago: float) -> dict:
	return {"id": run_id, "status": "queued", "created_at": _rw_minutes_ago(minutes_ago)}


def _rw_state(**overrides) -> dict:
	state = {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_SUCCESS,
		"gate_idle_sequence": [_rw_recent_gate_only()]}
	state.update(overrides)
	return state


def test_runner_wait_long_skips_before_the_smoke_gate_and_the_freeze() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, env_out = _run(Path(tmp), _rw_state(window_runs=[_rw_queued(1, 70)]))
		assert not env_out.exists()
	assert proc.returncode == 0, proc.stderr + proc.stdout
	assert "PROMOTE_CYCLE_SKIPPED reason=runner_wait_long oldest_queued_min=70 max=30 last_run=450 last_age_hours=2 window_hours=24" in proc.stdout
	assert "outcome=skipped:runner_wait_long" in final["github_output"]
	assert not final.get("dispatches")
	assert not final.get("tag_objects_created") and not final.get("ref_creates")
	assert "PROMOTE_CYCLE_PIN outcome=frozen" not in proc.stdout
	assert len(final["window_reads"]) == 1


def test_cycle_stale_evidence_carries_the_runner_wait_gate_run() -> None:
	# Issue #10992: a runner_wait_long skip with main ahead and a stale clock
	# reports cycle_stale with the masked skip detail and the gate run id.
	state = _rw_state(window_runs=[_rw_queued(1, 70)], compares={TAG_COMMIT: _stale_compare(200)})
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stderr + proc.stdout
	assert "PROMOTE_CYCLE_SKIPPED reason=runner_wait_long" in proc.stdout
	reports = _reports(final)
	assert [r["blocker_reason"] for r in reports] == ["cycle_stale"]
	lines = reports[0]["blocker_evidence"].splitlines()
	assert lines[0] == "reason=cycle_stale"
	assert "skip_reason=runner_wait_long" in lines
	assert "gate_run=450 gate_run_key=last_run" in lines
	assert any(line.startswith("skip_detail=oldest_queued_min=70_max=30_last_run=450") for line in lines), lines


def test_runner_wait_held_run_replay_runs_the_cycle() -> None:
	# Issue #10181 replay: a CI push run held 70 minutes by its concurrency
	# group (no jobs) and a run whose queued job has waited 28 minutes, limit
	# 30. The run age (70) is not a runner wait, so the cycle runs.
	state = _rw_state(window_runs=[_rw_queued(1, 70), _rw_queued(11, 40)],
		window_jobs={"1": [], "11": [{"id": 5, "status": "queued", "created_at": _rw_minutes_ago(28)}]})
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env={"RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES": "30"})
	assert proc.returncode == 0, proc.stderr + proc.stdout
	assert "runner_wait_long" not in proc.stdout
	# Both runs are older than the limit, so both are read, oldest first.
	assert "PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=clear max=30 calls=3" in proc.stdout
	assert [r.split("/actions/runs/")[1].split("/")[0] for r in final["window_jobs_reads"]] == ["1", "11"]
	assert [d[0] for d in final["dispatches"]] == ["test-and-mark-stable.yml"]


def test_runner_wait_short_runs_the_cycle() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), _rw_state(window_runs=[_rw_queued(1, 5)]))
	assert proc.returncode == 0, proc.stderr + proc.stdout
	assert "PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=clear max=30 calls=1" in proc.stdout
	assert [d[0] for d in final["dispatches"]] == ["test-and-mark-stable.yml"]


def test_runner_wait_only_wedged_runs_queued_runs_the_cycle() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), _rw_state(window_runs=[_rw_queued(1, 30 * 60)]))
	assert "PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=clear" in proc.stdout
	assert [d[0] for d in final["dispatches"]] == ["test-and-mark-stable.yml"]


def test_runner_wait_read_failure_runs_the_cycle_with_a_warning() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), _rw_state(window_error=True), env={"GH_RETRY_MAX_ATTEMPTS": "1"})
	assert "::warning::PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=read_failed" in proc.stdout
	assert [d[0] for d in final["dispatches"]] == ["test-and-mark-stable.yml"]


def test_runner_wait_jobs_read_failure_runs_the_cycle_with_a_warning() -> None:
	# Issue #10181: the run listing succeeds but the candidate's jobs read
	# fails, so the check answers read_failed and the cycle does not skip.
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), _rw_state(window_runs=[_rw_queued(1, 70)], window_jobs_error=True), env={"GH_RETRY_MAX_ATTEMPTS": "1"})
	assert proc.returncode == 0, proc.stderr + proc.stdout
	assert "::warning::PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=read_failed calls=2" in proc.stdout
	assert "runner_wait_long" not in proc.stdout
	assert len(final["window_jobs_reads"]) == 1
	assert [d[0] for d in final["dispatches"]] == ["test-and-mark-stable.yml"]


def test_runner_wait_limit_zero_makes_no_read() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), _rw_state(window_runs=[_rw_queued(1, 70)]), env={"RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES": "0"})
	assert "PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=disabled" in proc.stdout
	assert not final.get("window_reads")
	assert [d[0] for d in final["dispatches"]] == ["test-and-mark-stable.yml"]


def test_runner_wait_bound_reached_runs_the_cycle_without_a_read() -> None:
	for idle, last in (([[]], "none"), ([_rw_recent_gate_only(hours_ago=30)], "450")):
		with tempfile.TemporaryDirectory() as tmp:
			proc, final, _ = _run(Path(tmp), _rw_state(window_runs=[_rw_queued(1, 500)], gate_idle_sequence=idle))
		assert f"PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=bound_reached last_run={last}" in proc.stdout, idle
		assert not final.get("window_reads")
		assert [d[0] for d in final["dispatches"]] == ["test-and-mark-stable.yml"]


# --- Runner-wait bound skips gates cancelled for a runner wait (issue #10987) ---

def _rw_gate(run_id: int, hours_ago: float, conclusion: str = "cancelled") -> dict:
	return {"id": run_id, "status": "completed", "conclusion": conclusion, "head_branch": "main", "head_sha": "6" * 40,
		"display_title": f"Test & Mark Stable Release [cycle:{run_id + 100}]", "created_at": _rw_minutes_ago(hours_ago * 60)}


def _rw_watch_cancelled_jobs(job_id: int) -> dict:
	# A gate job cancelled in a watch step (gate_cancel_cause reads its log).
	return {"jobs": [{"id": job_id, "name": "e2e-alt-model-test", "status": "completed", "conclusion": "cancelled",
		"steps": [{"name": "Checkout", "conclusion": "success"}, {"name": ALT_MODEL_STEP, "conclusion": "cancelled"}]}]}


def _rw_gate_wait_log(gate: int) -> str:
	return "2026-12-10T13:06:54.2Z \x1b[36m" + GATE_WAIT_LINE.format(gate=gate) + "\x1b[0m\r\n"


def _rw_bound_run(idle: list, rw_gate_jobs: dict, job_logs: dict, self_run_jobs: dict | None = None, window_runs: list | None = None) -> tuple:
	state = _rw_state(window_runs=window_runs if window_runs is not None else [_rw_queued(1, 500)], gate_idle_sequence=[idle],
		rw_gate_jobs=rw_gate_jobs, job_logs=job_logs, self_run_jobs=self_run_jobs or {})
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env={"GH_RETRY_MAX_ATTEMPTS": "1"})
	assert proc.returncode == 0, proc.stderr + proc.stdout
	assert "PROMOTE_CYCLE_FAILED" not in proc.stdout
	return proc, final


def _rw_read_ids(final: dict) -> list:
	return sorted({p.split("/actions/runs/")[1].split("/")[0] for p in final.get("rw_jobs_reads", [])})


def test_runner_wait_bound_skips_a_gate_self_cancel() -> None:
	proc, final = _rw_bound_run([_rw_gate(452, 1), _rw_gate(450, 30, "success")],
		{"452": _rw_watch_cancelled_jobs(71)}, {"71": _rw_gate_wait_log(452)})
	assert "PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=bound_reached last_run=450 last_age_hours=30 window_hours=24 skipped_self_cancels=1" in proc.stdout
	assert not final.get("window_reads")
	assert final["log_reads"] == ["repos/owner/repo/actions/jobs/71/logs"]
	assert [d[0] for d in final["dispatches"]] == ["test-and-mark-stable.yml"]


def test_runner_wait_bound_skips_consecutive_self_cancels() -> None:
	# Two runner-wait cancels, then an older gate past the window.
	proc, final = _rw_bound_run([_rw_gate(452, 1), _rw_gate(451, 3), _rw_gate(450, 30, "success")],
		{"452": _rw_watch_cancelled_jobs(71), "451": _rw_watch_cancelled_jobs(81)},
		{"71": _rw_gate_wait_log(452), "81": _rw_gate_wait_log(451)})
	assert "PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=bound_reached last_run=450 last_age_hours=30 window_hours=24 skipped_self_cancels=2" in proc.stdout
	assert not final.get("window_reads")
	assert [d[0] for d in final["dispatches"]] == ["test-and-mark-stable.yml"]
	# Only runner-wait cancels: no gate is left, so the bound is reached.
	proc, final = _rw_bound_run([_rw_gate(452, 1), _rw_gate(451, 3)],
		{"452": _rw_watch_cancelled_jobs(71), "451": _rw_watch_cancelled_jobs(81)},
		{"71": _rw_gate_wait_log(452), "81": _rw_gate_wait_log(451)})
	assert "PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=bound_reached last_run=none last_age_hours=unknown window_hours=24 skipped_self_cancels=2" in proc.stdout
	assert not final.get("window_reads")
	assert [d[0] for d in final["dispatches"]] == ["test-and-mark-stable.yml"]
	# Four runner-wait cancels: at most 3 are read, the 4th counts.
	gates = [_rw_gate(455, 1), _rw_gate(454, 2), _rw_gate(453, 4), _rw_gate(452, 7)]
	jobs = {str(g["id"]): _rw_watch_cancelled_jobs(g["id"] - 380) for g in gates}
	logs = {str(g["id"] - 380): _rw_gate_wait_log(g["id"]) for g in gates}
	proc, final = _rw_bound_run(gates, jobs, logs)
	assert _rw_read_ids(final) == ["453", "454", "455"]
	assert "PROMOTE_CYCLE_SKIPPED reason=runner_wait_long oldest_queued_min=500 max=30 last_run=452 last_age_hours=7 window_hours=24 skipped_self_cancels=3" in proc.stdout
	assert not final.get("dispatches")


def test_runner_wait_bound_skips_a_cycle_cancelled_gate_before_the_cause_read() -> None:
	rw_only_jobs = {"jobs": [
		{"id": 71, "name": "e2e-smoke-test", "status": "completed", "conclusion": "failure",
			"steps": [{"name": "Checkout", "conclusion": "success"}, {"name": "RUNNER_WAIT_ONLY: e2e review run got no runner", "conclusion": "failure"}]},
		{"id": 72, "name": "e2e-alt-model-test", "status": "completed", "conclusion": "cancelled",
			"steps": [{"name": ALT_MODEL_STEP, "conclusion": "cancelled"}]},
	]}
	proc, final = _rw_bound_run([_rw_gate(452, 1), _rw_gate(450, 30, "success")], {"452": rw_only_jobs}, {})
	assert "PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=bound_reached last_run=450 last_age_hours=30 window_hours=24 skipped_self_cancels=1" in proc.stdout
	assert not final.get("log_reads")
	assert len(final["rw_jobs_reads"]) == 1
	assert [d[0] for d in final["dispatches"]] == ["test-and-mark-stable.yml"]


def test_runner_wait_bound_counts_a_cancel_with_cause_other() -> None:
	proc, final = _rw_bound_run([_rw_gate(452, 1), _rw_gate(450, 30, "success")],
		{"452": _rw_watch_cancelled_jobs(71)}, {"71": "2026-12-10T13:06:54Z an operator cancelled this run\n"})
	assert "PROMOTE_CYCLE_SKIPPED reason=runner_wait_long oldest_queued_min=500 max=30 last_run=452 last_age_hours=1 window_hours=24 skipped_self_cancels=0" in proc.stdout
	assert final["log_reads"] == ["repos/owner/repo/actions/jobs/71/logs"]
	assert not final.get("dispatches")


def test_runner_wait_bound_counts_a_cancel_when_the_cause_read_fails() -> None:
	proc, final = _rw_bound_run([_rw_gate(452, 1), _rw_gate(450, 30, "success")], {"452": "error"}, {})
	assert "PROMOTE_CYCLE_SKIPPED reason=runner_wait_long oldest_queued_min=500 max=30 last_run=452 last_age_hours=1 window_hours=24 skipped_self_cancels=0" in proc.stdout
	# The pre-check's jobs read failed once; the cause read does not repeat it.
	assert len(final["rw_jobs_reads"]) == 1
	assert not final.get("log_reads")
	assert not final.get("dispatches")


def test_runner_wait_bound_counts_a_cancel_when_the_job_log_read_fails() -> None:
	# The gate jobs read succeeds with no runner-wait evidence, so the
	# pre-check decides nothing and gate_cancel_cause runs; its job-log read
	# fails, the cause is unknown, and the run still counts. The second case
	# also fails the cycle-run marker read ([cycle:552]): still counted.
	for rw_marker_read_fails in (False, True):
		rw_gate_jobs = {"452": _rw_no_evidence_jobs(71)}
		if rw_marker_read_fails:
			rw_gate_jobs["552"] = "error"
		state = _rw_state(window_runs=[_rw_queued(1, 500)], gate_idle_sequence=[[_rw_gate(452, 1), _rw_gate(450, 30, "success")]],
			rw_gate_jobs=rw_gate_jobs, job_logs_error=True)
		with tempfile.TemporaryDirectory() as tmp:
			proc, final, _ = _run(Path(tmp), state, env={"GH_RETRY_MAX_ATTEMPTS": "1"})
		assert proc.returncode == 0, proc.stderr + proc.stdout
		assert "PROMOTE_CYCLE_FAILED" not in proc.stdout
		assert "PROMOTE_CYCLE_SKIPPED reason=runner_wait_long oldest_queued_min=500 max=30 last_run=452 last_age_hours=1 window_hours=24 skipped_self_cancels=0" in proc.stdout
		assert final["log_reads"] == ["repos/owner/repo/actions/jobs/71/logs"]
		gate_reads = [p for p in final["rw_jobs_reads"] if "/actions/runs/452/" in p]
		marker_reads = [p for p in final["rw_jobs_reads"] if "/actions/runs/552/" in p]
		# Pre-check and cause read each read the gate jobs once.
		assert len(gate_reads) == 2
		assert len(marker_reads) == (1 if rw_marker_read_fails else 0)
		# A successful marker read falls to the stub's generic jobs route.
		assert ("repos/owner/repo/actions/runs/552/jobs?per_page=100" in final.get("jobs_reads", [])) is (not rw_marker_read_fails)
		assert not final.get("dispatches")


def _rw_no_evidence_jobs(job_id: int) -> dict:
	# A gate the cycle cancelled while its job sat in a watched-run wait step:
	# once cancelled, its jobs show no runner-wait evidence and no gate line.
	return {"jobs": [{"id": job_id, "name": "e2e-smoke-test", "status": "completed", "conclusion": "cancelled",
		"steps": [{"name": "Checkout", "conclusion": "success"}, {"name": "Phase 4: Wait for review & autofix to complete", "conclusion": "cancelled"}]}]}


def test_runner_wait_bound_skips_a_gate_whose_cycle_recorded_the_cancel_marker() -> None:
	# The gate's [cycle:552] run skipped smoke_gate_cancelled cause=runner_wait
	# (its marker step succeeded): the gate is skipped with one cycle-run read
	# and no gate jobs or log read.
	proc, final = _rw_bound_run([_rw_gate(452, 1), _rw_gate(450, 30, "success")],
		{"452": _rw_no_evidence_jobs(71)}, {"71": "2026-12-10T13:06:54Z nothing here\n"}, self_run_jobs={"552": _cancel_marker_jobs()})
	assert "PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=bound_reached last_run=450 last_age_hours=30 window_hours=24 skipped_self_cancels=1" in proc.stdout
	assert final["self_jobs_reads"] == ["repos/owner/repo/actions/runs/552/jobs?per_page=100"]
	assert not final.get("rw_jobs_reads")
	assert not final.get("log_reads")
	assert [d[0] for d in final["dispatches"]] == ["test-and-mark-stable.yml"]


def test_runner_wait_bound_counts_a_gate_whose_cycle_has_no_cancel_marker() -> None:
	# Same gate, but its cycle run's marker step was skipped (a cancel by a
	# person or another run): the gate is read and counted as before.
	no_marker = {"jobs": [{"id": 1, "name": "cycle", "steps": [{"name": "Run the promote cycle", "conclusion": "success"},
		{"name": GATE_CANCEL_MARKER_STEP, "conclusion": "skipped"}]}]}
	proc, final = _rw_bound_run([_rw_gate(452, 1), _rw_gate(450, 30, "success")],
		{"452": _rw_no_evidence_jobs(71)}, {"71": "2026-12-10T13:06:54Z nothing here\n"}, self_run_jobs={"552": no_marker})
	assert "PROMOTE_CYCLE_SKIPPED reason=runner_wait_long oldest_queued_min=500 max=30 last_run=452 last_age_hours=1 window_hours=24 skipped_self_cancels=0" in proc.stdout
	assert final["self_jobs_reads"] == ["repos/owner/repo/actions/runs/552/jobs?per_page=100"]
	assert final["log_reads"] == ["repos/owner/repo/actions/jobs/71/logs"]
	assert not final.get("dispatches")


def test_runner_wait_clear_line_carries_the_skip_count() -> None:
	# One runner-wait cancel skipped, then a gate inside the window and a short
	# queue: the clear line still shows the skip.
	proc, final = _rw_bound_run([_rw_gate(452, 1), _rw_gate(450, 3, "success")],
		{}, {}, self_run_jobs={"552": _cancel_marker_jobs()}, window_runs=[_rw_queued(1, 5)])
	assert "PROMOTE_CYCLE_RUNNER_WAIT_CHECK outcome=clear max=30 calls=1 skipped_self_cancels=1" in proc.stdout
	assert [d[0] for d in final["dispatches"]] == ["test-and-mark-stable.yml"]


def test_failed_retry_runs_spend_the_attempt_budget() -> None:
	runs = [
		{"id": 2, "status": "completed", "event": "schedule", "conclusion": "failure", "head_sha": TIP, "created_at": "2026-09-16T00:00:00Z"},
		{"id": 5, "status": "completed", "event": "workflow_dispatch", "display_title": RETRY_TITLE, "conclusion": "failure", "head_sha": TIP, "created_at": "2026-09-17T00:00:00Z"},
		{"id": 6, "status": "completed", "event": "workflow_dispatch", "display_title": RETRY_TITLE, "conclusion": "timed_out", "head_sha": TIP, "created_at": "2026-09-18T00:00:00Z"},
		# A failed promotion (target_sha) run is not a cycle run.
		{"id": 7, "status": "completed", "event": "workflow_dispatch", "display_title": "Promote main to stable", "conclusion": "failure", "head_sha": TIP, "created_at": "2026-09-18T06:00:00Z"},
	]
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"self_runs": runs, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}})
	assert f"PROMOTE_CYCLE_SKIPPED reason=no_code_changes_since_failed_run base={TIP} head={TIP} attempts=3 max=3" in proc.stdout
	assert not final.get("dispatches")


def _retry_run(**overrides) -> dict:
	run = {"id": 880, "status": "completed", "conclusion": "success", "event": "schedule", "head_sha": TIP,
		"display_title": "Promote main to stable", "created_at": _rw_minutes_ago(130), "updated_at": _rw_minutes_ago(120)}
	run.update(overrides)
	return run


def _marker_jobs(conclusion: str = "success") -> dict:
	return {"jobs": [{"id": 1, "name": "cycle", "steps": [{"name": "Run the promote cycle", "conclusion": "success"},
		{"name": MARKER_STEP, "conclusion": conclusion}]}]}


def _retry_check(state: dict, env: dict | None = None):
	run_env = {"PROMOTE_CYCLE_RETRY_CHECK_ONLY": "true", "GH_RETRY_MAX_ATTEMPTS": "1"}
	run_env.update(env or {})
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env=run_env)
	assert proc.returncode == 0, proc.stderr + proc.stdout
	return proc, final


def test_retry_check_dispatches_once_after_a_runner_wait_skip() -> None:
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": {"880": _marker_jobs()}})
	assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=880 age_min=120" in proc.stdout
	assert final["dispatches"] == [["promote-main-to-stable.yml", "--repo", "owner/repo", "--ref", "main", "-f", "cycle_retry=true"]]
	# Check-only: none of the cycle's guards ran.
	assert "PROMOTE_CYCLE_SKIPPED" not in proc.stdout
	api_paths = [c for c in final["calls"] if c[:1] == ["api"]]
	# Runs listing, marker jobs read, current runner-wait read.
	assert len(api_paths) == 3, api_paths
	assert len(final["window_reads"]) == 1


def test_retry_check_holds_while_the_runner_wait_is_still_long() -> None:
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": {"880": _marker_jobs()}, "window_runs": [_rw_queued(1, 70)]})
	assert "PROMOTE_CYCLE_RETRY outcome=wait_long after_run=880 oldest_queued_min=70 max=30" in proc.stdout
	assert not final.get("dispatches")


def test_retry_check_dispatches_when_the_runner_wait_read_fails() -> None:
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": {"880": _marker_jobs()}, "window_error": True})
	assert "::warning::PROMOTE_CYCLE_RETRY wait_check=read_failed after_run=880" in proc.stdout
	assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=880" in proc.stdout
	assert len(final["dispatches"]) == 1


def test_retry_check_newest_retry_run_is_the_candidate() -> None:
	runs = [_retry_run(id=870, created_at=_rw_minutes_ago(400), updated_at=_rw_minutes_ago(390)),
		_retry_run(id=881, event="workflow_dispatch", display_title=RETRY_TITLE)]
	proc, final = _retry_check({"self_runs": runs, "self_run_jobs": {"881": _marker_jobs()}})
	assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=881" in proc.stdout


def test_retry_check_skips_without_dispatching() -> None:
	cases = [
		({"self_runs": [_retry_run()]}, {"PROMOTE_CYCLE_ENABLED": "false"}, "PROMOTE_CYCLE_RETRY outcome=disabled reason=cycle_disabled"),
		({"self_runs": [_retry_run()]}, {"RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES": "0"}, "PROMOTE_CYCLE_RETRY outcome=disabled reason=runner_wait_check_off"),
		({"self_runs_error": True}, {}, "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=runs"),
		({"self_runs": [_retry_run(), _retry_run(id=881, status="in_progress", conclusion=None)]}, {}, "PROMOTE_CYCLE_RETRY outcome=cycle_active active_runs=1"),
		({"self_runs": []}, {}, "PROMOTE_CYCLE_RETRY outcome=no_cycle_run"),
		({"self_runs": [_retry_run(conclusion="failure")]}, {}, "PROMOTE_CYCLE_RETRY outcome=not_runner_wait run=880 conclusion=failure"),
		({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(20))], "self_run_jobs": {"880": _marker_jobs()}}, {}, "PROMOTE_CYCLE_RETRY outcome=not_due run=880 age_min=20"),
		({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(25 * 60))], "self_run_jobs": {"880": _marker_jobs()}}, {}, "PROMOTE_CYCLE_RETRY outcome=stale run=880"),
		({"self_runs": [_retry_run()], "self_run_jobs": {"880": _marker_jobs(conclusion="skipped")}}, {}, "PROMOTE_CYCLE_RETRY outcome=not_runner_wait run=880"),
		# A target_sha promotion is not a cycle run.
		({"self_runs": [_retry_run(event="workflow_dispatch")], "self_run_jobs": {"880": _marker_jobs()}}, {}, "PROMOTE_CYCLE_RETRY outcome=no_cycle_run"),
	]
	for state, env, expected in cases:
		proc, final = _retry_check(state, env)
		assert expected in proc.stdout, (expected, proc.stdout)
		assert not final.get("dispatches"), expected


def test_retry_check_dispatch_failure_still_exits_zero() -> None:
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": {"880": _marker_jobs()}, "workflow_run_error": True})
	assert "::warning::PROMOTE_CYCLE_RETRY outcome=dispatch_failed after_run=880" in proc.stdout
	# One attempt only: a retried dispatch is not idempotent.
	assert len([c for c in final["calls"] if c[:2] == ["workflow", "run"]]) == 1


GATE_CANCEL_MARKER_STEP = "Record runner-wait gate cancel for the poller retry"


def _cancel_marker_jobs() -> dict:
	return {"jobs": [{"id": 1, "name": "cycle", "steps": [{"name": "Run the promote cycle", "conclusion": "success"},
		{"name": MARKER_STEP, "conclusion": "skipped"}, {"name": GATE_CANCEL_MARKER_STEP, "conclusion": "success"}]}]}


def test_retry_check_dispatches_after_a_gate_runner_wait_cancel() -> None:
	# Replay of 2026-11-28: the cycle skipped smoke_gate_cancelled
	# cause=runner_wait 2 h ago and the runner wait is clear now.
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": {"880": _cancel_marker_jobs()}})
	assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=880 age_min=120 reason=gate_runner_wait_cancel\n" in proc.stdout
	assert final["dispatches"] == [["promote-main-to-stable.yml", "--repo", "owner/repo", "--ref", "main", "-f", "cycle_retry=true"]]
	assert "PROMOTE_CYCLE_SKIPPED" not in proc.stdout
	# The same reads as a runner_wait_long retry: runs listing, jobs, runner wait.
	api_paths = [c for c in final["calls"] if c[:1] == ["api"]]
	assert len(api_paths) == 3, api_paths
	# Hourly limit: a cancel skip younger than 60 minutes is not due.
	proc, final = _retry_check({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(30))], "self_run_jobs": {"880": _cancel_marker_jobs()}})
	assert "PROMOTE_CYCLE_RETRY outcome=not_due run=880 age_min=30" in proc.stdout
	assert not final.get("dispatches")
	# A long runner wait holds it, as for runner_wait_long.
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": {"880": _cancel_marker_jobs()}, "window_runs": [_rw_queued(1, 70)]})
	assert "PROMOTE_CYCLE_RETRY outcome=wait_long after_run=880 oldest_queued_min=70 max=30 reason=gate_runner_wait_cancel\n" in proc.stdout
	assert not final.get("dispatches")
	# The runner_wait_long path keeps its lines byte for byte.
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": {"880": _marker_jobs()}})
	assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=880 age_min=120\n" in proc.stdout


def test_retry_check_ignores_a_foreign_gate_cancel() -> None:
	# A gate cancelled by a person or another run: the cycle wrote cause=other,
	# so neither marker step ran.
	jobs = {"jobs": [{"id": 1, "name": "cycle", "steps": [{"name": "Run the promote cycle", "conclusion": "success"},
		{"name": MARKER_STEP, "conclusion": "skipped"}, {"name": GATE_CANCEL_MARKER_STEP, "conclusion": "skipped"}]}]}
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": {"880": jobs}})
	assert "PROMOTE_CYCLE_RETRY outcome=not_runner_wait run=880\n" in proc.stdout
	assert not final.get("dispatches")
	assert not final.get("window_reads")


def test_retry_check_gate_cancel_cap_per_tip() -> None:
	def retry(run_id: int, minutes_ago: float, head: str = TIP) -> dict:
		return _retry_run(id=run_id, event="workflow_dispatch", display_title=RETRY_TITLE, head_sha=head,
			created_at=_rw_minutes_ago(minutes_ago + 10), updated_at=_rw_minutes_ago(minutes_ago))
	three_on_tip = [_retry_run(id=870, created_at=_rw_minutes_ago(500), updated_at=_rw_minutes_ago(490)),
		retry(881, 400), retry(882, 250), retry(883, 120)]
	proc, final = _retry_check({"self_runs": three_on_tip, "self_run_jobs": {"883": _cancel_marker_jobs()}})
	assert f"PROMOTE_CYCLE_RETRY outcome=cap_reached reason=gate_runner_wait_cancel after_run=883 head={TIP[:12]} retries=3 max=3\n" in proc.stdout
	assert not final.get("dispatches")
	assert not final.get("window_reads")
	# A higher cap lets the fourth one through.
	proc, final = _retry_check({"self_runs": three_on_tip, "self_run_jobs": {"883": _cancel_marker_jobs()}}, {"PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX": "4"})
	assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=883 age_min=120 reason=gate_runner_wait_cancel" in proc.stdout
	assert len(final["dispatches"]) == 1
	# Retries older than 24 h on other tips do not count.
	other = "8" * 40
	mixed = [retry(880, 30 * 60, head=other), retry(881, 26 * 60, head=other), retry(882, 250), retry(883, 120)]
	proc, final = _retry_check({"self_runs": mixed, "self_run_jobs": {"883": _cancel_marker_jobs()}})
	assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=883 age_min=120 reason=gate_runner_wait_cancel" in proc.stdout
	assert len(final["dispatches"]) == 1
	# Per tip: retries on the same tip count at any age, so a main that stays
	# put for days is not retried 3 more times every 24 h.
	same_tip = [retry(880, 30 * 60), retry(881, 26 * 60), retry(882, 250), retry(883, 120)]
	proc, final = _retry_check({"self_runs": same_tip, "self_run_jobs": {"883": _cancel_marker_jobs()}})
	assert f"PROMOTE_CYCLE_RETRY outcome=cap_reached reason=gate_runner_wait_cancel after_run=883 head={TIP[:12]} retries=4 max=3\n" in proc.stdout
	assert not final.get("dispatches")
	# Retries on other tips count: each retry runs on main's tip at dispatch,
	# so a moving main must not restart the count.
	moving = [retry(881, 400, head="7" * 40), retry(882, 250, head=other), retry(883, 120)]
	proc, final = _retry_check({"self_runs": moving, "self_run_jobs": {"883": _cancel_marker_jobs()}})
	assert f"PROMOTE_CYCLE_RETRY outcome=cap_reached reason=gate_runner_wait_cancel after_run=883 head={TIP[:12]} retries=3 max=3\n" in proc.stdout
	assert not final.get("dispatches")
	# The cap applies only to the gate-cancel path, not to runner_wait_long.
	proc, final = _retry_check({"self_runs": three_on_tip, "self_run_jobs": {"883": _marker_jobs()}})
	assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=883 age_min=120\n" in proc.stdout
	# A bad cap warns and uses 3.
	proc, final = _retry_check({"self_runs": three_on_tip, "self_run_jobs": {"883": _cancel_marker_jobs()}}, {"PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX": "0"})
	assert "::warning::PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX must be an integer from 1 to 99; using 3." in proc.stdout
	assert "outcome=cap_reached" in proc.stdout and "max=3" in proc.stdout
	# The head_sha only labels the cap line; an unusable one does not block.
	proc, final = _retry_check({"self_runs": [_retry_run(head_sha="bad")], "self_run_jobs": {"880": _cancel_marker_jobs()}})
	assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=880 age_min=120 reason=gate_runner_wait_cancel" in proc.stdout
	assert len(final["dispatches"]) == 1


# --- Same-day retry once the forward-merge PR lands (issue #10886) ---

FORWARD_MERGE_MARKER_STEP = "Record forward-merge-pending skip for the poller retry"


def _forward_merge_marker_jobs() -> dict:
	return {"jobs": [{"id": 1, "name": "cycle", "steps": [{"name": "Run the promote cycle", "conclusion": "success"},
		{"name": MARKER_STEP, "conclusion": "skipped"}, {"name": GATE_CANCEL_MARKER_STEP, "conclusion": "skipped"},
		{"name": FORWARD_MERGE_MARKER_STEP, "conclusion": "success"}]}]}


def _compare_calls(final: dict) -> list:
	return [c for c in final.get("calls", []) if c[:1] == ["api"] and "/compare/" in c[1]]


def test_retry_check_dispatches_after_the_forward_merge_lands() -> None:
	# Replay of 2026-12-08: the 00:21Z cycle skipped base_not_ancestor on
	# heads/stable; the forward-merge PR merged since, so stable is behind main.
	for status in ("behind", "identical"):
		proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": {"880": _forward_merge_marker_jobs()},
			"stable_branch_sha": STABLE_BRANCH_OTHER,
			"compares": {f"main...{STABLE_BRANCH_OTHER}": {"status": status, "total_commits": 0, "files": []}}})
		assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=880 age_min=120 reason=forward_merge_landed\n" in proc.stdout, proc.stdout
		assert final["dispatches"] == [["promote-main-to-stable.yml", "--repo", "owner/repo", "--ref", "main", "-f", "cycle_retry=true"]]
		assert "PROMOTE_CYCLE_SKIPPED" not in proc.stdout
		# The compare head is the heads/stable tip SHA, never the bare name
		# (which is also the release tag).
		compares = _compare_calls(final)
		assert len(compares) == 1 and compares[0][1] == f"repos/owner/repo/compare/main...{STABLE_BRANCH_OTHER}", compares
		# Runs listing, jobs read, branch ref read, compare, runner-wait read.
		api_paths = [c for c in final["calls"] if c[:1] == ["api"]]
		assert len(api_paths) == 5, api_paths
		assert any(c[1] == "repos/owner/repo/git/ref/heads/stable" for c in api_paths), api_paths


def test_retry_check_forward_merge_holds_without_dispatching() -> None:
	jobs = {"880": _forward_merge_marker_jobs()}
	behind = {"main": {"status": "behind", "total_commits": 0, "files": []}}
	# The forward-merge PR has not merged yet.
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": jobs, "compares": {"main": {"status": "diverged", "total_commits": 1, "files": []}}})
	assert "PROMOTE_CYCLE_RETRY outcome=forward_merge_pending run=880 status=diverged\n" in proc.stdout
	assert not final.get("dispatches")
	assert not final.get("window_reads")
	# The incident's state: the stable TAG is behind main while the heads/stable
	# branch still holds the commit main lacks. Only the branch counts.
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": jobs, "stable_branch_sha": STABLE_BRANCH_OTHER,
		"compares": {"main...stable": {"status": "behind", "total_commits": 0, "files": []},
			f"main...{STABLE_BRANCH_OTHER}": {"status": "diverged", "total_commits": 1, "files": []}}})
	assert "PROMOTE_CYCLE_RETRY outcome=forward_merge_pending run=880 status=diverged\n" in proc.stdout, proc.stdout
	assert not final.get("dispatches")
	# A failed branch ref read fails closed and spends no compare read.
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": jobs, "stable_branch_error": True, "compares": behind})
	assert "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=branch run=880 reason=forward_merge_landed\n" in proc.stdout, proc.stdout
	assert not final.get("dispatches")
	assert not _compare_calls(final)
	# An unexpected status is matched exactly, so it never counts as behind.
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": jobs, "compares": {"main": {"status": "behind2", "total_commits": 0, "files": []}}})
	assert "PROMOTE_CYCLE_RETRY outcome=forward_merge_pending run=880 status=unexpected\n" in proc.stdout, proc.stdout
	assert not final.get("dispatches")
	# A failed compare read fails closed.
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": jobs, "compares": {"main": "api_error"}})
	assert "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=compare run=880 reason=forward_merge_landed\n" in proc.stdout
	assert not final.get("dispatches")
	# The switch off restores today's line and reads no compare.
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": jobs, "compares": behind},
		{"PROMOTE_CYCLE_FORWARD_MERGE_RETRY_ENABLED": "false"})
	assert "PROMOTE_CYCLE_RETRY outcome=not_runner_wait run=880\n" in proc.stdout
	assert not final.get("dispatches")
	assert not _compare_calls(final)
	# Younger than 60 minutes.
	proc, final = _retry_check({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(30))], "self_run_jobs": jobs, "compares": behind})
	assert "PROMOTE_CYCLE_RETRY outcome=not_due run=880 age_min=30" in proc.stdout
	assert not final.get("dispatches")
	# Another cycle run is active.
	proc, final = _retry_check({"self_runs": [_retry_run(), _retry_run(id=881, status="in_progress", conclusion=None)], "self_run_jobs": jobs, "compares": behind})
	assert "PROMOTE_CYCLE_RETRY outcome=cycle_active active_runs=1" in proc.stdout
	assert not final.get("dispatches")
	# The shared 24 h cap is checked before the compare read.
	def retry(run_id: int, minutes_ago: float) -> dict:
		return _retry_run(id=run_id, event="workflow_dispatch", display_title=RETRY_TITLE,
			created_at=_rw_minutes_ago(minutes_ago + 10), updated_at=_rw_minutes_ago(minutes_ago))
	three = [_retry_run(id=870, created_at=_rw_minutes_ago(500), updated_at=_rw_minutes_ago(490)),
		retry(881, 400), retry(882, 250), retry(883, 120)]
	proc, final = _retry_check({"self_runs": three, "self_run_jobs": {"883": _forward_merge_marker_jobs()}, "compares": behind})
	assert f"PROMOTE_CYCLE_RETRY outcome=cap_reached reason=forward_merge_landed after_run=883 head={TIP[:12]} retries=3 max=3\n" in proc.stdout
	assert not final.get("dispatches")
	assert not _compare_calls(final)
	# A long runner wait holds it.
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": jobs, "compares": behind, "window_runs": [_rw_queued(1, 70)]})
	assert "PROMOTE_CYCLE_RETRY outcome=wait_long after_run=880 oldest_queued_min=70 max=30 reason=forward_merge_landed\n" in proc.stdout
	assert not final.get("dispatches")


def test_stable_branch_divergence_emits_the_forward_merge_output() -> None:
	state = {
		"stable_branch_sha": STABLE_BRANCH_OTHER,
		"compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), STABLE_BRANCH_OTHER: {"status": "diverged", "total_commits": 0, "files": []}},
		"gate_runs_sequence": GATE_SUCCESS,
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "ref=heads/stable" in proc.stdout
	assert "stable_branch_diverged=true\n" in final["github_output"]
	assert "outcome=skipped:base_not_ancestor\n" in final["github_output"]
	# The release tag main lacks is the same case one guard earlier: right after
	# a release the tag is the stable branch tip, so the tag compare skips first.
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"], status="diverged")}})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert f"PROMOTE_CYCLE_SKIPPED reason=base_not_ancestor base={TAG_COMMIT} head={TIP} status=diverged" in proc.stdout
	assert "stable_branch_diverged=true\n" in final["github_output"]
	# The failed-head base_not_ancestor skip is not a forward-merge case.
	failed_head = "4" * 40
	runs = [{"id": 2, "status": "completed", "event": "schedule", "conclusion": "failure", "head_sha": failed_head, "created_at": "2026-09-18T00:00:00Z"}]
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"self_runs": runs, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"]), failed_head: _compare([], status="diverged")}})
	assert "PROMOTE_CYCLE_SKIPPED reason=base_not_ancestor" in proc.stdout
	assert "outcome=skipped:base_not_ancestor\n" in final["github_output"]
	assert "stable_branch_diverged" not in final["github_output"]


def test_promote_workflow_wires_the_forward_merge_marker() -> None:
	text = PROMOTE_WORKFLOW.read_text(encoding="utf-8")
	cancel = text.index(f"      - name: {GATE_CANCEL_MARKER_STEP}\n")
	forward = text.index(f"      - name: {FORWARD_MERGE_MARKER_STEP}\n")
	assert cancel < forward < text.index("  promote:\n")
	block = text[forward:forward + 400]
	assert "        if: steps.cycle.outputs.outcome == 'skipped:base_not_ancestor' && steps.cycle.outputs.stable_branch_diverged == 'true'\n" in block
	assert 'run: echo "PROMOTE_CYCLE_RETRY_MARKER cause=forward_merge_pending run=${GITHUB_RUN_ID}"' in block
	script = SCRIPT.read_text(encoding="utf-8")
	assert f'PROMOTE_CYCLE_FORWARD_MERGE_MARKER_STEP="{FORWARD_MERGE_MARKER_STEP}"' in script
	assert 'PROMOTE_CYCLE_FORWARD_MERGE_RETRY_ENABLED="${PROMOTE_CYCLE_FORWARD_MERGE_RETRY_ENABLED:-true}"' in script
	assert "emit_output stable_branch_diverged true\n" in script


def test_promote_workflow_wires_the_gate_cancel_marker() -> None:
	text = PROMOTE_WORKFLOW.read_text(encoding="utf-8")
	marker = text.index(f"      - name: {MARKER_STEP}\n")
	cancel = text.index(f"      - name: {GATE_CANCEL_MARKER_STEP}\n")
	assert marker < cancel < text.index("  promote:\n")
	block = text[cancel:cancel + 400]
	assert "        if: steps.cycle.outputs.outcome == 'skipped:smoke_gate_cancelled' && steps.cycle.outputs.gate_cancel_cause == 'runner_wait'\n" in block
	assert 'run: echo "PROMOTE_CYCLE_RETRY_MARKER cause=gate_runner_wait_cancel run=${GITHUB_RUN_ID}"' in block
	script = SCRIPT.read_text(encoding="utf-8")
	assert f'PROMOTE_CYCLE_GATE_CANCEL_MARKER_STEP="{GATE_CANCEL_MARKER_STEP}"' in script
	assert 'PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX="${PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX:-3}"' in script


# --- Gate-busy skip of a [cycle-retry] run (issue #11072) ---

GATE_BUSY_MARKER_STEP = "Record gate-busy retry skip for the poller retry"


def _busy_marker_jobs(conclusion: str = "success") -> dict:
	return {"jobs": [{"id": 1, "name": "cycle", "steps": [{"name": "Run the promote cycle", "conclusion": "success"},
		{"name": MARKER_STEP, "conclusion": "skipped"}, {"name": GATE_CANCEL_MARKER_STEP, "conclusion": "skipped"},
		{"name": GATE_BUSY_MARKER_STEP, "conclusion": conclusion}]}]}


def _busy_retry_run(**overrides) -> dict:
	run = _retry_run(event="workflow_dispatch", display_title=RETRY_TITLE)
	run.update(overrides)
	return run


def test_retry_check_dispatches_after_a_gate_busy_retry_skip() -> None:
	# Replay of 2026-12-10: the [cycle-retry] run 48551953228 waited the idle
	# window, skipped gate_busy, and the next try was the 00:00 UTC schedule.
	proc, final = _retry_check({"self_runs": [_busy_retry_run()], "self_run_jobs": {"880": _busy_marker_jobs()}})
	assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=880 age_min=120 reason=gate_busy_retry\n" in proc.stdout
	assert final["dispatches"] == [["promote-main-to-stable.yml", "--repo", "owner/repo", "--ref", "main", "-f", "cycle_retry=true"]]
	assert "PROMOTE_CYCLE_SKIPPED" not in proc.stdout
	# Runs listing, jobs, runner wait: the busy marker adds no call.
	api_paths = [c for c in final["calls"] if c[:1] == ["api"]]
	assert len(api_paths) == 3, api_paths
	# Hourly limit.
	proc, final = _retry_check({"self_runs": [_busy_retry_run(updated_at=_rw_minutes_ago(30))], "self_run_jobs": {"880": _busy_marker_jobs()}})
	assert "PROMOTE_CYCLE_RETRY outcome=not_due run=880 age_min=30" in proc.stdout
	assert not final.get("dispatches")
	# A long runner wait holds it.
	proc, final = _retry_check({"self_runs": [_busy_retry_run()], "self_run_jobs": {"880": _busy_marker_jobs()}, "window_runs": [_rw_queued(1, 70)]})
	assert "PROMOTE_CYCLE_RETRY outcome=wait_long after_run=880 oldest_queued_min=70 max=30 reason=gate_busy_retry\n" in proc.stdout
	assert not final.get("dispatches")
	# The daily schedule owns a skip 24 h or older.
	proc, final = _retry_check({"self_runs": [_busy_retry_run(updated_at=_rw_minutes_ago(1440))], "self_run_jobs": {"880": _busy_marker_jobs()}})
	assert "PROMOTE_CYCLE_RETRY outcome=stale run=880" in proc.stdout
	assert not final.get("dispatches")
	# A skipped busy marker step is not a retry.
	proc, final = _retry_check({"self_runs": [_busy_retry_run()], "self_run_jobs": {"880": _busy_marker_jobs(conclusion="skipped")}})
	assert "PROMOTE_CYCLE_RETRY outcome=not_runner_wait run=880\n" in proc.stdout
	assert not final.get("dispatches")


def test_retry_check_gate_busy_retry_cap_reached() -> None:
	def retry(run_id: int, minutes_ago: float) -> dict:
		return _busy_retry_run(id=run_id, created_at=_rw_minutes_ago(minutes_ago + 10), updated_at=_rw_minutes_ago(minutes_ago))
	three = [_retry_run(id=870, created_at=_rw_minutes_ago(500), updated_at=_rw_minutes_ago(490)),
		retry(881, 400), retry(882, 250), retry(883, 120)]
	proc, final = _retry_check({"self_runs": three, "self_run_jobs": {"883": _busy_marker_jobs()}})
	assert f"PROMOTE_CYCLE_RETRY outcome=cap_reached reason=gate_busy_retry after_run=883 head={TIP[:12]} retries=3 max=3\n" in proc.stdout
	assert not final.get("dispatches")
	assert not final.get("window_reads")
	# The shared cap: a higher PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX lets it through.
	proc, final = _retry_check({"self_runs": three, "self_run_jobs": {"883": _busy_marker_jobs()}}, {"PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX": "4"})
	assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=883 age_min=120 reason=gate_busy_retry\n" in proc.stdout
	assert len(final["dispatches"]) == 1


def test_retry_check_ignores_a_scheduled_gate_busy_skip() -> None:
	# A scheduled gate_busy skip writes no marker: the new step's if: needs a
	# retry run, so all three marker steps are skipped.
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": {"880": _busy_marker_jobs(conclusion="skipped")}})
	assert "PROMOTE_CYCLE_RETRY outcome=not_runner_wait run=880\n" in proc.stdout
	assert not final.get("dispatches")
	assert not final.get("window_reads")


def test_promote_workflow_wires_the_gate_busy_retry_marker() -> None:
	text = PROMOTE_WORKFLOW.read_text(encoding="utf-8")
	cycle = text.index("      - name: Run the promote cycle\n")
	marker = text.index(f"      - name: {MARKER_STEP}\n")
	cancel = text.index(f"      - name: {GATE_CANCEL_MARKER_STEP}\n")
	busy = text.index(f"      - name: {GATE_BUSY_MARKER_STEP}\n")
	assert cycle < marker < cancel < busy < text.index("  promote:\n")
	# Promote-cycle P2 appends its marker steps after this one, so the block
	# ends at the next step (or the promote job).
	block = text[busy:min(text.index("\n      - name: ", busy + 1), text.index("  promote:\n"))]
	if_line = "        if: steps.cycle.outputs.outcome == 'skipped:gate_busy' && github.event_name == 'workflow_dispatch' && inputs.cycle_retry == true\n"
	assert if_line in block
	cond = [line for line in block.splitlines() if line.startswith("        if: ")]
	assert len(cond) == 1
	assert "'skipped:gate_busy'" in cond[0] and "inputs.cycle_retry == true" in cond[0]
	assert "schedule" not in cond[0]
	assert '        run: echo "PROMOTE_CYCLE_RETRY_MARKER cause=gate_busy_retry run=${GITHUB_RUN_ID}"\n' in block
	script = SCRIPT.read_text(encoding="utf-8")
	assert f'PROMOTE_CYCLE_GATE_BUSY_MARKER_STEP="{GATE_BUSY_MARKER_STEP}"' in script


def test_promote_workflow_routes_the_cycle_retry() -> None:
	text = PROMOTE_WORKFLOW.read_text(encoding="utf-8")
	# Issue #11043 put the [cycle-finish] title and routing in front.
	# Issue #11980: an infra retry adds ` [infra]` to the retry title.
	assert "|| inputs.cycle_retry && (inputs.cycle_retry_reason == 'infra' && 'Promote main to stable [cycle-retry] [infra]' || 'Promote main to stable [cycle-retry]') || 'Promote main to stable' }}" in text
	assert "      cycle_retry:\n" in text and "        type: boolean\n        default: false\n      cycle_finish_gate_run:" in text
	assert "    if: github.event_name == 'schedule' || (github.event_name == 'workflow_dispatch' && inputs.cycle_retry == true) ||" in text
	assert "    if: github.event_name == 'workflow_dispatch' && inputs.cycle_retry != true && inputs.cycle_finish_gate_run == ''\n" in text
	marker = text.index(f"      - name: {MARKER_STEP}\n")
	assert text.index("      - name: Run the promote cycle\n") < marker < text.index("  promote:\n")
	assert "        if: steps.cycle.outputs.outcome == 'skipped:runner_wait_long'\n" in text[marker:marker + 300]
	assert "RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES: ${{ vars.RELEASE_GATE_MAX_RUNNER_WAIT_MINUTES || '30' }}" in text
	assert "AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS: ${{ vars.AUTO_RELEASE_STABLE_QUEUE_BACKOFF_HOURS || '24' }}" in text
	script = SCRIPT.read_text(encoding="utf-8")
	assert f'PROMOTE_CYCLE_RETRY_MARKER_STEP="{MARKER_STEP}"' in script
	assert f'PROMOTE_CYCLE_RETRY_TITLE="{RETRY_TITLE}"' in script


# --- Gate wait expiry (issue #10924) ---

GATE_STILL_RUNNING = [[], [{"id": 502, "status": "in_progress", "conclusion": None, "head_branch": "main", "display_title": "Test & Mark Stable Release [cycle:777]", "created_at": "2026-09-19T00:00:01Z"}]]


def _gate_expiry_run(_env: dict[str, str] | None = None, **state):
	base = {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_STILL_RUNNING}
	base.update(state)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, env_out = _run(Path(tmp), base, env={"PROMOTE_CYCLE_GATE_WAIT_SECS": "3", "GH_RETRY_MAX_ATTEMPTS": "1", **(_env or {})})
		assert not env_out.exists()
	return proc, final


def _rw_marker_job(job_id: int, conclusion: str | None = "failure", extra_steps: list | None = None) -> dict:
	steps = [{"name": "Phase 4: Wait for review & autofix to complete", "conclusion": "success"},
		{"name": "RUNNER_WAIT_ONLY: review run got no runner", "conclusion": "failure"}]
	return {"id": job_id, "name": "e2e-smoke-test", "status": "completed", "conclusion": conclusion, "steps": steps + (extra_steps or [])}


def test_gate_wait_default_is_20700_and_cycle_job_fits_360_minutes() -> None:
	text = SCRIPT.read_text(encoding="utf-8")
	assert 'PROMOTE_CYCLE_GATE_WAIT_SECS="${PROMOTE_CYCLE_GATE_WAIT_SECS:-20700}"' in text
	assert 'PROMOTE_CYCLE_GATE_WAIT_HORIZON_SECS="${PROMOTE_CYCLE_GATE_WAIT_HORIZON_SECS:-20700}"' in text
	workflow = (REPO_ROOT / ".github" / "workflows" / "promote-main-to-stable.yml").read_text(encoding="utf-8")
	cycle = workflow.split("\n  cycle:\n", 1)[1].split("\n  promote:\n", 1)[0]
	assert "    timeout-minutes: 360\n" in cycle
	assert "PROMOTE_CYCLE_GATE_WAIT_SECS: ${{ vars.PROMOTE_CYCLE_GATE_WAIT_SECS || '20700' }}" in cycle
	assert "PROMOTE_CYCLE_GATE_IDLE_WAIT_SECS: ${{ vars.PROMOTE_CYCLE_GATE_IDLE_WAIT_SECS || '1800' }}" in cycle
	# The horizon plus a minute of setup stays under the job cap.
	assert 20700 + 60 < 360 * 60


def test_gate_wait_runner_wait_prefix_matches_the_gate_stop_check() -> None:
	watcher = (REPO_ROOT / "scripts" / "dispatch_and_watch_workflow_run.sh").read_text(encoding="utf-8")
	theirs = re.search(r'^DISPATCH_WATCH_RUNNER_WAIT_STEP_PREFIX="([^"]+)"$', watcher, re.M)
	ours = re.search(r'^PROMOTE_CYCLE_RUNNER_WAIT_STEP_PREFIX="([^"]+)"$', SCRIPT.read_text(encoding="utf-8"), re.M)
	assert theirs is not None and ours is not None
	assert ours.group(1) == theirs.group(1)


QUEUED_GATE_JOB = {"id": 74, "name": "e2e-smoke-test", "status": "queued", "conclusion": None, "runner_name": None, "steps": []}
IGNORED_FAILED_JOB = {"id": 75, "name": "workflow-log-analysis-test", "status": "completed", "conclusion": "failure",
	"steps": [{"name": "Run the analysis", "conclusion": "failure"}]}


def test_gate_wait_expiry_cancels_a_gate_without_real_failure() -> None:
	# Runner-wait evidence: a job queued without a runner, or a job failed only
	# by RUNNER_WAIT_ONLY: steps. A failed job the gate's own runner-wait stop
	# ignores (DISPATCH_WATCH_STOP_IGNORE_JOBS default) is not a real failure.
	for jobs in ({"jobs": [QUEUED_GATE_JOB]}, {"jobs": [_rw_marker_job(70), {"id": 71, "name": "source", "conclusion": "success", "steps": []}]},
			{"jobs": [QUEUED_GATE_JOB, IGNORED_FAILED_JOB]}):
		proc, final = _gate_expiry_run(gate_jobs=jobs, gate_cancel_ok=True)
		assert proc.returncode == 0, proc.stderr + proc.stdout
		assert re.search(r"^PROMOTE_CYCLE_GATE_WAIT_EXPIRED run=502 outcome=cancel_requested waited_secs=\d+$", proc.stdout, re.M), proc.stdout
		assert "PROMOTE_CYCLE_SKIPPED reason=smoke_gate_cancelled run=502 cause=runner_wait\n" in proc.stdout
		assert "PROMOTE_CYCLE_FAILED" not in proc.stdout
		assert "gate_cancel_cause=runner_wait\n" in final["github_output"]
		assert "outcome=skipped:smoke_gate_cancelled" in final["github_output"]
		assert final["gate_cancels"] == ["repos/owner/repo/actions/runs/502/cancel"]


def test_gate_wait_expiry_with_a_real_failure_still_fails() -> None:
	genuine = _rw_marker_job(70, extra_steps=[{"name": "Phase 5: Orchestrator script integration test", "conclusion": "failure"}])
	timed_out = _rw_marker_job(70, conclusion="timed_out")
	for jobs in ({"jobs": [genuine]}, {"jobs": [timed_out]}, {"jobs": [{"id": 72, "name": "validate", "conclusion": "failure", "steps": []}]}):
		proc, final = _gate_expiry_run(gate_jobs=jobs, gate_cancel_ok=True)
		assert proc.returncode == 1, proc.stdout
		assert "PROMOTE_CYCLE_GATE_WAIT_EXPIRED run=502 outcome=real_failure_present" in proc.stdout
		assert "PROMOTE_CYCLE_FAILED reason=smoke_gate_timeout run=502 still running after" in proc.stdout
		assert "detail=real_failure_present" in proc.stdout
		assert "gate_cancels" not in final


def test_gate_wait_expiry_without_runner_wait_evidence_still_fails() -> None:
	# A slow gate (no job queued without a runner, no RUNNER_WAIT_ONLY: job) is
	# not cancelled as a runner wait.
	running = {"id": 76, "name": "e2e-smoke-test", "status": "in_progress", "conclusion": None, "runner_name": "GitHub Actions 3", "steps": []}
	for jobs in ({"jobs": []}, {"jobs": [running]}, {"jobs": [running, IGNORED_FAILED_JOB]}):
		proc, final = _gate_expiry_run(gate_jobs=jobs, gate_cancel_ok=True)
		assert proc.returncode == 1, proc.stdout
		assert "PROMOTE_CYCLE_GATE_WAIT_EXPIRED run=502 outcome=no_runner_wait_evidence" in proc.stdout
		assert "detail=no_runner_wait_evidence" in proc.stdout
		assert "gate_cancels" not in final


def test_gate_wait_expiry_refused_cancel_uses_a_completed_gate_result() -> None:
	completed = {"id": 502, "status": "completed", "conclusion": "failure", "head_sha": TIP}
	proc, final = _gate_expiry_run(gate_jobs={"jobs": [QUEUED_GATE_JOB]}, gate_run_get=completed)
	assert proc.returncode == 1, proc.stdout
	assert re.search(r"^PROMOTE_CYCLE_GATE_WAIT_EXPIRED run=502 outcome=completed_meanwhile waited_secs=\d+ conclusion=failure$", proc.stdout, re.M), proc.stdout
	assert "PROMOTE_CYCLE_FAILED reason=smoke_gate_failed run=502 conclusion=failure" in proc.stdout
	assert "smoke_gate_timeout" not in proc.stdout
	assert len(final["gate_cancels"]) == 2


def test_gate_wait_expiry_fails_closed_on_unreadable_jobs_or_failed_cancel() -> None:
	proc, final = _gate_expiry_run(gate_jobs_error=True, gate_cancel_ok=True)
	assert proc.returncode == 1
	assert "outcome=jobs_unreadable" in proc.stdout
	assert "PROMOTE_CYCLE_FAILED reason=smoke_gate_timeout" in proc.stdout
	assert "gate_cancels" not in final
	proc, final = _gate_expiry_run(gate_jobs={"jobs": [QUEUED_GATE_JOB]})
	assert proc.returncode == 1
	assert "PROMOTE_CYCLE_GATE_WAIT_EXPIRED run=502 outcome=cancel_failed" in proc.stdout
	assert "detail=cancel_failed" in proc.stdout
	# One retry: the cancel is idempotent.
	assert len(final["gate_cancels"]) == 2
	assert "gate_cancel_cause" not in final["github_output"]


def test_gate_wait_horizon_clamps_the_deadline() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_STILL_RUNNING},
			env={"PROMOTE_CYCLE_GATE_WAIT_SECS": "600", "PROMOTE_CYCLE_GATE_WAIT_HORIZON_SECS": "3", "GH_RETRY_MAX_ATTEMPTS": "1"})
	assert proc.returncode == 1
	assert "Gate wait clamped to the 3s horizon from script start" in proc.stdout
	# A slow setup can leave no time to see the run; either way the clamp ends the wait.
	assert "PROMOTE_CYCLE_FAILED reason=smoke_gate_timeout" in proc.stdout
	with tempfile.TemporaryDirectory() as tmp:
		proc, _, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}}, env={"PROMOTE_CYCLE_GATE_WAIT_HORIZON_SECS": "0"})
	assert proc.returncode == 1
	assert "PROMOTE_CYCLE_GATE_WAIT_HORIZON_SECS must be a positive integer" in proc.stdout


WAITING_GATE_JOB = {"id": 77, "name": "e2e-smoke-test", "status": "in_progress", "conclusion": None, "runner_name": "GitHub Actions 5",
	"steps": [{"name": "Phase 3b: Wait for PR creation (implement phase)", "status": "completed", "conclusion": "success"},
		{"name": "Phase 4: Wait for review & autofix to complete", "status": "in_progress", "conclusion": None}]}


def test_gate_wait_expiry_counts_a_watched_run_wait_while_runs_are_queued() -> None:
	# Issue #10924 review: a gate stretched by its watched runs' runner wait
	# shows e2e-smoke-test in_progress (runner assigned) in a "Wait for" step.
	# With runs queued in the repository since the gate dispatch that is
	# runner-wait evidence; a run queued before the dispatch is not counted.
	# The gate wait here lasts seconds, so no run can be both newer than the
	# dispatch and older than the default minimum queue age: the age check
	# is turned off (0) for this case and covered by the test below.
	queued = [{"id": 900, "status": "queued", "created_at": _rw_minutes_ago(-30)},
		{"id": 899, "status": "queued", "created_at": _rw_minutes_ago(120)}]
	proc, final = _gate_expiry_run(_env={"PROMOTE_CYCLE_GATE_REPO_QUEUED_MIN_AGE_SECS": "0"},
		gate_jobs={"jobs": [WAITING_GATE_JOB]}, gate_cancel_ok=True, window_runs=queued)
	assert proc.returncode == 0, proc.stderr + proc.stdout
	assert "has 1 job(s) in a watched-run wait step and the repository has 1 queued run(s)" in proc.stdout
	assert any(a.startswith("created=>=") for read in final["window_reads"] for a in read), final["window_reads"]
	assert re.search(r"^PROMOTE_CYCLE_GATE_WAIT_EXPIRED run=502 outcome=cancel_requested waited_secs=\d+$", proc.stdout, re.M), proc.stdout
	assert "PROMOTE_CYCLE_SKIPPED reason=smoke_gate_cancelled run=502 cause=runner_wait\n" in proc.stdout
	assert final["gate_cancels"] == ["repos/owner/repo/actions/runs/502/cancel"]


def test_gate_wait_expiry_watched_run_wait_without_queued_runs_still_fails() -> None:
	# No queued run in the repository, only runs queued before the gate
	# dispatch (a wedged or unrelated older run), or an unreadable queue is no
	# evidence: the gate is slow, not runner-starved (fail closed).
	stale = [{"id": 901, "status": "queued", "created_at": _rw_minutes_ago(120)},
		{"id": 902, "status": "queued", "created_at": _rw_minutes_ago(60 * 48)}]
	for extra in ({"window_runs": []}, {"window_runs": stale}, {"window_error": True}):
		proc, final = _gate_expiry_run(gate_jobs={"jobs": [WAITING_GATE_JOB]}, gate_cancel_ok=True, **extra)
		assert proc.returncode == 1, proc.stdout
		assert "PROMOTE_CYCLE_GATE_WAIT_EXPIRED run=502 outcome=no_runner_wait_evidence" in proc.stdout
		assert "gate_cancels" not in final


def test_gate_wait_expiry_ignores_a_run_queued_only_for_a_moment() -> None:
	# Issue #10924 review: a run queued since the dispatch but for less than
	# PROMOTE_CYCLE_GATE_REPO_QUEUED_MIN_AGE_SECS (default 300) is no evidence,
	# so a slow gate in a busy repository still fails as smoke_gate_timeout.
	just_queued = [{"id": 903, "status": "queued", "created_at": _rw_minutes_ago(-1)}]
	for env in (None, {"PROMOTE_CYCLE_GATE_REPO_QUEUED_MIN_AGE_SECS": "not-a-number"}):
		proc, final = _gate_expiry_run(_env=env, gate_jobs={"jobs": [WAITING_GATE_JOB]}, gate_cancel_ok=True, window_runs=just_queued)
		assert proc.returncode == 1, proc.stdout
		assert "PROMOTE_CYCLE_GATE_WAIT_EXPIRED run=502 outcome=no_runner_wait_evidence" in proc.stdout
		assert "detail=no_runner_wait_evidence" in proc.stdout
		assert "gate_cancels" not in final


def test_gate_wait_expiry_refused_cancel_ignores_a_reread_without_head_sha() -> None:
	completed = {"id": 502, "status": "completed", "conclusion": "success"}
	proc, final = _gate_expiry_run(gate_jobs={"jobs": [QUEUED_GATE_JOB]}, gate_run_get=completed)
	assert proc.returncode == 1, proc.stdout
	assert "outcome=completed_meanwhile" not in proc.stdout
	assert "PROMOTE_CYCLE_GATE_WAIT_EXPIRED run=502 outcome=cancel_failed" in proc.stdout
	assert "detail=cancel_failed" in proc.stdout


# --- Promote-cycle P2: event-driven cycle start (Refs #11258) ---

IN_FLIGHT_MARKER_STEP = "Record cycle-in-flight skip for the poller retry"
DISPATCH_MARKER_STEP = "Record cycle dispatch for the poller retry"
GATE_FAILED_MARKER_STEP = "Record smoke-gate failure for the poller retry"
RETRY_DISPATCH = [["promote-main-to-stable.yml", "--repo", "owner/repo", "--ref", "main", "-f", "cycle_retry=true"]]


def _event_marker_jobs(step: str) -> dict:
	return {"jobs": [{"id": 1, "name": "cycle", "steps": [{"name": "Run the promote cycle", "conclusion": "success"},
		{"name": MARKER_STEP, "conclusion": "skipped"}, {"name": step, "conclusion": "success"}]}]}


def _issues_calls(final: dict) -> list:
	return [c for c in final.get("calls", []) if c[:1] == ["api"] and "/issues?" in c[1]]


def _api_calls(final: dict) -> list:
	return [c for c in final.get("calls", []) if c[:1] == ["api"]]


def _failed_run(**overrides) -> dict:
	return _retry_run(conclusion="failure", **overrides)


def test_retry_check_cycle_ended_after_cycle_in_flight_skip_dispatches_once() -> None:
	proc, final = _retry_check({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(20))],
		"self_run_jobs": {"880": _event_marker_jobs(IN_FLIGHT_MARKER_STEP)}})
	assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=880 " in proc.stdout, proc.stdout
	assert " reason=cycle_ended\n" in proc.stdout
	assert final["dispatches"] == RETRY_DISPATCH
	issues = _issues_calls(final)
	assert len(issues) == 1, issues
	assert "labels=ai%3Acomprehensive-test-pending" in issues[0][1] and "state=open" in issues[0][1]
	# Runs listing, jobs read, labelled-issues read, orchestrator-runs read,
	# runner-wait read.
	assert len(_api_calls(final)) == 5, _api_calls(final)
	assert len(final.get("orchestrate_runs_reads", [])) == 1
	assert not _compare_calls(final)


def test_retry_check_cycle_ended_after_dispatch_waits_ten_minutes() -> None:
	jobs = {"880": _event_marker_jobs(DISPATCH_MARKER_STEP)}
	proc, final = _retry_check({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(5))], "self_run_jobs": jobs})
	assert "PROMOTE_CYCLE_RETRY outcome=not_due run=880 age_min=" in proc.stdout, proc.stdout
	assert not final.get("dispatches")
	# The floor is checked once the marker is known: no issues or runs read.
	assert not _issues_calls(final)
	assert not final.get("orchestrate_runs_reads")
	proc, final = _retry_check({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(15))], "self_run_jobs": jobs})
	assert " reason=cycle_ended\n" in proc.stdout and "outcome=dispatched after_run=880" in proc.stdout, proc.stdout
	assert final["dispatches"] == RETRY_DISPATCH
	assert len(final.get("orchestrate_runs_reads", [])) == 1


def test_retry_check_cycle_ended_after_dispatch_waits_for_the_orchestrator_run() -> None:
	# The dispatched project's tracking issue exists only after its
	# orchestrator run decomposed the doc: a queued or running run holds it.
	jobs = {"880": _event_marker_jobs(DISPATCH_MARKER_STEP)}
	# The cycle run started 130 minutes ago (_retry_run created_at).
	for status in ("queued", "in_progress"):
		proc, final = _retry_check({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(20))], "self_run_jobs": jobs,
			"orchestrate_runs": [{"id": 5, "status": status, "created_at": _rw_minutes_ago(25)}]})
		assert "PROMOTE_CYCLE_RETRY outcome=cycle_open run=880 open=0 reason=cycle_ended detail=orchestrate_in_flight active_runs=1\n" in proc.stdout, proc.stdout
		assert not final.get("dispatches")
	# A run created after the cycle run ended (the verifying project's run,
	# which the poller dispatches later) also holds it.
	proc, final = _retry_check({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(20))], "self_run_jobs": jobs,
		"orchestrate_runs": [{"id": 6, "status": "in_progress", "created_at": _rw_minutes_ago(15)}]})
	assert "PROMOTE_CYCLE_RETRY outcome=cycle_open run=880 open=0 reason=cycle_ended detail=orchestrate_in_flight active_runs=1\n" in proc.stdout, proc.stdout
	assert not final.get("dispatches")
	assert any("per_page=100" in r for r in final.get("orchestrate_runs_reads", []))
	# The read is scoped to runs created since the cycle run started.
	assert all("&created=>=" in r for r in final.get("orchestrate_runs_reads", []))
	# An unrelated orchestrator run started before that cycle run does not.
	proc, final = _retry_check({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(20))], "self_run_jobs": jobs,
		"orchestrate_runs": [{"id": 7, "status": "queued", "created_at": _rw_minutes_ago(200)}]})
	assert final["dispatches"] == RETRY_DISPATCH, proc.stdout
	assert len(final.get("orchestrate_runs_reads", [])) == 1
	proc, final = _retry_check({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(20))], "self_run_jobs": jobs, "orchestrate_runs_error": True})
	assert "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=orchestrate_runs run=880 reason=cycle_ended\n" in proc.stdout, proc.stdout
	assert not final.get("dispatches")
	# A completed orchestrator run does not hold it.
	proc, final = _retry_check({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(20))], "self_run_jobs": jobs,
		"orchestrate_runs": [{"id": 5, "status": "completed", "conclusion": "success", "created_at": _rw_minutes_ago(30)}]})
	assert final["dispatches"] == RETRY_DISPATCH, proc.stdout
	# The cycle-in-flight marker is held too: the poller dispatches the
	# verifying run and removes the label in one tick after that skip.
	proc, final = _retry_check({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(20))], "self_run_jobs": {"880": _event_marker_jobs(IN_FLIGHT_MARKER_STEP)},
		"orchestrate_runs": [{"id": 5, "status": "in_progress", "created_at": _rw_minutes_ago(15)}]})
	assert "PROMOTE_CYCLE_RETRY outcome=cycle_open run=880 open=0 reason=cycle_ended detail=orchestrate_in_flight active_runs=1\n" in proc.stdout, proc.stdout
	assert not final.get("dispatches")
	assert len(final.get("orchestrate_runs_reads", [])) == 1


def test_retry_check_cycle_ended_held_by_a_verifying_dispatch_this_tick() -> None:
	# The poller's earlier step dispatched the verifying run and removed the
	# label in this job; the run may not be listed yet, so the sentinel holds.
	jobs = {"880": _event_marker_jobs(IN_FLIGHT_MARKER_STEP)}
	with tempfile.TemporaryDirectory() as tmp:
		marker = Path(tmp) / "verifying-dispatched"
		marker.write_text("tracking_issue=192\n", encoding="utf-8")
		proc, final = _retry_check({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(20))], "self_run_jobs": jobs},
			{"PROMOTE_CYCLE_VERIFYING_DISPATCH_MARKER_FILE": str(marker)})
		assert "PROMOTE_CYCLE_RETRY outcome=cycle_open run=880 open=0 reason=cycle_ended detail=verifying_dispatched\n" in proc.stdout, proc.stdout
		assert not final.get("dispatches")
		assert not _issues_calls(final)
		assert not final.get("orchestrate_runs_reads")
		# A path with no file (nothing dispatched this tick) changes nothing.
		proc, final = _retry_check({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(20))], "self_run_jobs": jobs},
			{"PROMOTE_CYCLE_VERIFYING_DISPATCH_MARKER_FILE": str(Path(tmp) / "absent")})
		assert final["dispatches"] == RETRY_DISPATCH, proc.stdout


def test_retry_check_in_flight_and_gate_failed_have_no_age_floor() -> None:
	proc, final = _retry_check({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(3))],
		"self_run_jobs": {"880": _event_marker_jobs(IN_FLIGHT_MARKER_STEP)}})
	assert " reason=cycle_ended\n" in proc.stdout and "outcome=dispatched after_run=880" in proc.stdout, proc.stdout
	proc, final = _retry_check({"self_runs": [_failed_run(updated_at=_rw_minutes_ago(3))],
		"self_run_jobs": {"880": _event_marker_jobs(GATE_FAILED_MARKER_STEP)}, "compares": {TIP: _compare(["scripts/x.sh"])}})
	assert " reason=gate_failed_main_moved\n" in proc.stdout and "outcome=dispatched after_run=880" in proc.stdout, proc.stdout
	assert final["dispatches"] == RETRY_DISPATCH


def test_retry_check_cycle_ended_blocked_by_open_labelled_issue() -> None:
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": {"880": _event_marker_jobs(IN_FLIGHT_MARKER_STEP)},
		"in_flight": [42]})
	assert "PROMOTE_CYCLE_RETRY outcome=cycle_open run=880 open=1 reason=cycle_ended\n" in proc.stdout, proc.stdout
	assert not final.get("dispatches")
	assert not final.get("window_reads")


def test_retry_check_gate_failed_main_moved_dispatches_once() -> None:
	proc, final = _retry_check({"self_runs": [_failed_run()], "self_run_jobs": {"880": _event_marker_jobs(GATE_FAILED_MARKER_STEP)},
		"compares": {TIP: _compare(["scripts/x.sh"])}})
	assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=880 age_min=120 reason=gate_failed_main_moved\n" in proc.stdout, proc.stdout
	assert final["dispatches"] == RETRY_DISPATCH
	compares = _compare_calls(final)
	assert len(compares) == 1 and compares[0][1] == f"repos/owner/repo/compare/{TIP}...main", compares
	assert not _issues_calls(final)
	# A failed run without the marker keeps today's line.
	proc, final = _retry_check({"self_runs": [_failed_run()], "self_run_jobs": {"880": _marker_jobs("skipped")}})
	assert "PROMOTE_CYCLE_RETRY outcome=not_runner_wait run=880 conclusion=failure\n" in proc.stdout, proc.stdout
	assert not final.get("dispatches")
	assert not _compare_calls(final)


def test_retry_check_gate_failed_finish_run_compares_from_the_start_run_head() -> None:
	# Async gate: the failed [cycle-finish] run is dispatched on main as it is
	# at finish time (FINISH_HEAD). A fix that landed while the gate ran is
	# between the start run's head (the tested TIP) and FINISH_HEAD, so the
	# compare must start at TIP, not at the finish run's head.
	finish_head = "2" * 40
	start = _retry_run(id=870, created_at=_rw_minutes_ago(300), updated_at=_rw_minutes_ago(290))
	finish = _failed_run(id=880, event="workflow_dispatch", head_sha=finish_head,
		display_title="Promote main to stable [cycle-finish] [gate:500]")
	proc, final = _retry_check({"self_runs": [start, finish], "self_run_jobs": {"880": _event_marker_jobs(GATE_FAILED_MARKER_STEP)},
		"compares": {TIP: _compare(["scripts/x.sh"]), finish_head: _compare(["docs/a.md"])}})
	assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=880 " in proc.stdout, proc.stdout
	assert " reason=gate_failed_main_moved\n" in proc.stdout
	compares = _compare_calls(final)
	assert len(compares) == 1 and compares[0][1] == f"repos/owner/repo/compare/{TIP}...main", compares


def test_retry_check_gate_failed_non_code_change_does_not_dispatch() -> None:
	jobs = {"880": _event_marker_jobs(GATE_FAILED_MARKER_STEP)}
	for entry in (_compare(["docs/a.md", "analysis/b.md"]), {"status": "identical", "total_commits": 0, "files": []}):
		proc, final = _retry_check({"self_runs": [_failed_run()], "self_run_jobs": jobs, "compares": {TIP: entry}})
		assert "PROMOTE_CYCLE_RETRY outcome=no_code_change run=880 reason=gate_failed_main_moved\n" in proc.stdout, proc.stdout
		assert not final.get("dispatches")
		assert not final.get("window_reads")


def test_retry_check_event_start_cap_reached() -> None:
	def retry(run_id: int, minutes_ago: float, **extra) -> dict:
		return _retry_run(id=run_id, event="workflow_dispatch", display_title=RETRY_TITLE,
			created_at=_rw_minutes_ago(minutes_ago + 10), updated_at=_rw_minutes_ago(minutes_ago), **extra)
	for reason, step, newest in (("cycle_ended", IN_FLIGHT_MARKER_STEP, {}),
			("gate_failed_main_moved", GATE_FAILED_MARKER_STEP, {"conclusion": "failure"})):
		runs = [_retry_run(id=870, created_at=_rw_minutes_ago(500), updated_at=_rw_minutes_ago(490)),
			retry(881, 400), retry(882, 250), retry(883, 120, **newest)]
		proc, final = _retry_check({"self_runs": runs, "self_run_jobs": {"883": _event_marker_jobs(step)}})
		assert f"PROMOTE_CYCLE_RETRY outcome=cap_reached reason={reason} after_run=883 head={TIP[:12]} retries=3 max=3\n" in proc.stdout, proc.stdout
		assert not final.get("dispatches")
		assert not _issues_calls(final)
		assert not _compare_calls(final)


def test_retry_check_event_start_read_failures_dispatch_nothing() -> None:
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": {"880": _event_marker_jobs(IN_FLIGHT_MARKER_STEP)},
		"issues_error": True})
	assert "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=issues run=880 reason=cycle_ended\n" in proc.stdout, proc.stdout
	assert not final.get("dispatches")
	proc, final = _retry_check({"self_runs": [_failed_run()], "self_run_jobs": {"880": _event_marker_jobs(GATE_FAILED_MARKER_STEP)},
		"compares": {TIP: "api_error"}})
	assert "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=compare run=880 reason=gate_failed_main_moved\n" in proc.stdout, proc.stdout
	assert not final.get("dispatches")
	# A failed jobs read dispatches nothing either.
	proc, final = _retry_check({"self_runs": [_failed_run()], "gate_jobs_error": True})
	assert "PROMOTE_CYCLE_RETRY outcome=read_failed lookup=jobs run=880\n" in proc.stdout, proc.stdout
	assert not final.get("dispatches")


def test_retry_check_event_start_switch_off_keeps_todays_behaviour() -> None:
	off = {"PROMOTE_CYCLE_EVENT_START_ENABLED": "false"}
	proc, final = _retry_check({"self_runs": [_failed_run()], "self_run_jobs": {"880": _event_marker_jobs(GATE_FAILED_MARKER_STEP)}}, off)
	assert "PROMOTE_CYCLE_RETRY outcome=not_runner_wait run=880 conclusion=failure\n" in proc.stdout, proc.stdout
	assert len(_api_calls(final)) == 1
	assert not final.get("dispatches")
	jobs = {"880": _event_marker_jobs(IN_FLIGHT_MARKER_STEP)}
	proc, final = _retry_check({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(30))], "self_run_jobs": jobs}, off)
	assert "PROMOTE_CYCLE_RETRY outcome=not_due run=880 age_min=30" in proc.stdout, proc.stdout
	assert not final.get("self_jobs_reads")
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": jobs}, off)
	assert "PROMOTE_CYCLE_RETRY outcome=not_runner_wait run=880\n" in proc.stdout, proc.stdout
	assert not _issues_calls(final)
	assert not final.get("dispatches")


def test_retry_check_event_start_keeps_the_legacy_hour_floor() -> None:
	# With the switch on, a runner_wait_long skip still waits 60 minutes.
	proc, final = _retry_check({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(30))], "self_run_jobs": {"880": _marker_jobs()}})
	assert "PROMOTE_CYCLE_RETRY outcome=not_due run=880 age_min=30" in proc.stdout, proc.stdout
	assert not final.get("dispatches")


def test_promote_workflow_wires_the_event_start_markers() -> None:
	text = PROMOTE_WORKFLOW.read_text(encoding="utf-8")
	busy = text.index(f"      - name: {GATE_BUSY_MARKER_STEP}\n")
	promote = text.index("  promote:\n")
	expected = (
		(IN_FLIGHT_MARKER_STEP, "        if: steps.cycle.outputs.outcome == 'skipped:cycle_in_flight' && steps.cycle.outputs.event_start == 'true'\n", "cycle_in_flight"),
		(DISPATCH_MARKER_STEP, "        if: steps.cycle.outputs.outcome == 'dispatched' && steps.cycle.outputs.event_start == 'true'\n", "cycle_dispatched"),
		(GATE_FAILED_MARKER_STEP, "        if: failure() && steps.cycle.outputs.outcome == 'failed:smoke_gate_failed' && steps.cycle.outputs.event_start == 'true'\n", "smoke_gate_failed"),
	)
	last = busy
	for name, if_line, cause in expected:
		start = text.index(f"      - name: {name}\n")
		assert last < start < promote
		last = start
		block = text[start:start + 400]
		assert if_line in block
		assert f'        run: echo "PROMOTE_CYCLE_RETRY_MARKER cause={cause} run=${{GITHUB_RUN_ID}}"\n' in block
	assert "          PROMOTE_CYCLE_EVENT_START_ENABLED: ${{ vars.PROMOTE_CYCLE_EVENT_START_ENABLED || 'true' }}\n" in text[:busy]
	script = SCRIPT.read_text(encoding="utf-8")
	assert f'PROMOTE_CYCLE_IN_FLIGHT_MARKER_STEP="{IN_FLIGHT_MARKER_STEP}"' in script
	assert f'PROMOTE_CYCLE_DISPATCH_MARKER_STEP="{DISPATCH_MARKER_STEP}"' in script
	assert f'PROMOTE_CYCLE_GATE_FAILED_MARKER_STEP="{GATE_FAILED_MARKER_STEP}"' in script
	assert 'PROMOTE_CYCLE_EVENT_START_ENABLED="${PROMOTE_CYCLE_EVENT_START_ENABLED:-true}"' in script


def test_cycle_emits_the_event_start_output() -> None:
	for value, expected in (("true", "event_start=true\n"), ("false", "event_start=false\n")):
		with tempfile.TemporaryDirectory() as tmp:
			proc, final, _ = _run(Path(tmp), {}, env={"PROMOTE_CYCLE_ENABLED": "false", "PROMOTE_CYCLE_EVENT_START_ENABLED": value})
		assert "PROMOTE_CYCLE_SKIPPED reason=disabled" in proc.stdout, proc.stdout
		assert expected in final["github_output"]



# --- Asynchronous smoke gate (issue #11043) -----------------------------------

ASYNC_ENV = {"PROMOTE_CYCLE_ASYNC_GATE_ENABLED": "true"}
ASYNC_GATE_TITLE = "Test & Mark Stable Release [cycle:777]"
ASYNC_START_RUN = 777
ASYNC_GATE_RUN = 500


def _async_iso(hours_ago: float) -> str:
	return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _async_epoch(hours_ago: float) -> int:
	return int((datetime.now(timezone.utc) - timedelta(hours=hours_ago)).timestamp())


def _finish_title(gate: int = ASYNC_GATE_RUN) -> str:
	return f"Promote main to stable [cycle-finish] [gate:{gate}]"


def _async_start_run(**overrides) -> dict:
	run = {"id": ASYNC_START_RUN, "run_number": 20, "status": "completed", "conclusion": "success", "event": "schedule", "head_sha": TIP,
		"display_title": "Promote main to stable", "created_at": _async_iso(3.1), "updated_at": _async_iso(3)}
	run.update(overrides)
	return run


def _async_gate(**overrides) -> dict:
	run = {"id": ASYNC_GATE_RUN, "status": "completed", "conclusion": "success", "event": "workflow_dispatch", "head_branch": "main", "head_sha": TIP,
		"path": ".github/workflows/test-and-mark-stable.yml", "display_title": ASYNC_GATE_TITLE, "created_at": _async_iso(2.9), "updated_at": _async_iso(1)}
	run.update(overrides)
	return run


def _async_state_doc(**overrides) -> dict:
	doc = {"schema": "promote_cycle_state.v1", "cycle_run_id": str(ASYNC_START_RUN), "cycle_baseline_sha": TIP, "main_tip": TIP, "pin_mode": "false",
		"pin_candidate_sha": "", "gate_ref": "main", "gate_dispatched_at": _async_epoch(2.9) - 5, "gate_dispatched_at_iso": ""}
	doc.update(overrides)
	return doc


def _finish_check(state: dict, env: dict | None = None):
	run_env = {"PROMOTE_CYCLE_FINISH_CHECK_ONLY": "true", "GH_RETRY_MAX_ATTEMPTS": "1"}
	run_env.update(env or {})
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env=run_env)
	assert proc.returncode == 0, proc.stderr + proc.stdout
	return proc, final


def _finish_phase_state(gate: dict | None = None, **extra) -> dict:
	state = {
		"gate_run_get": gate or _async_gate(),
		"self_runs": [_async_start_run(), {"id": 900, "status": "in_progress", "conclusion": None, "event": "workflow_dispatch", "head_sha": TIP,
			"display_title": _finish_title(), "created_at": _async_iso(0.1), "updated_at": _async_iso(0.1)}],
		"download_state": _async_state_doc(),
	}
	state.update(extra)
	return state


def _finish_phase(state: dict, env: dict | None = None, script: Path = SCRIPT):
	run_env = {"PROMOTE_CYCLE_FINISH_GATE_RUN": str(ASYNC_GATE_RUN), "GITHUB_RUN_ID": "900", "GH_RETRY_MAX_ATTEMPTS": "1"}
	run_env.update(env or {})
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, env_out = _run(Path(tmp), state, env=run_env, script=script)
		env_lines = env_out.read_text(encoding="utf-8").splitlines() if env_out.exists() else None
	return proc, final, env_lines


def test_async_start_dispatches_gate_writes_state_and_keeps_freeze() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		state_dir = Path(tmp) / "cycle-state"
		proc, final, env_out = _pinned_run(Path(tmp), {}, env={**ASYNC_ENV, "PROMOTE_CYCLE_STATE_DIR": str(state_dir)})
		assert not env_out.exists(), "the start run must not dispatch the proving run"
		state_file = state_dir / "promote-cycle-state.json"
		doc = json.loads(state_file.read_text(encoding="utf-8"))
		mode = stat.S_IMODE(state_file.stat().st_mode)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert final["dispatches"] == [["test-and-mark-stable.yml", "--repo", "owner/repo", "--ref", "promote-candidate", "-f", "gate_only=true", "-f", "gate_cycle_id=777"]]
	assert f"PROMOTE_CYCLE_GATE_STARTED cycle_run=777 gate_ref=promote-candidate baseline={TIP} pinned=true\n" in proc.stdout
	assert "outcome=gate_started\n" in final["github_output"]
	assert f"baseline_sha={TIP}\n" in final["github_output"] and "pinned=true\n" in final["github_output"]
	assert f"candidate_sha={TIP}\n" in final["github_output"]
	# The freeze tag stays for the finish run: no DELETE from the EXIT trap.
	assert final.get("tag_deletes", 0) == 0
	assert final["ref_creates"], "the cycle froze the candidate"
	# No wait loop: only the before-dispatch listing of the gate runs.
	assert final.get("gate_tick", 0) == 1
	assert "Smoke gate run:" not in proc.stdout and "PROMOTE_CYCLE_DISPATCHED" not in proc.stdout
	# Guard 2b read the gate listing once.
	assert len(final["async_gate_reads"]) == 1
	assert doc["schema"] == "promote_cycle_state.v1"
	assert doc["cycle_run_id"] == "777"
	assert doc["cycle_baseline_sha"] == TIP and doc["main_tip"] == TIP
	assert doc["pin_mode"] == "true" and doc["pin_candidate_sha"] == TIP
	assert doc["gate_ref"] == "promote-candidate"
	assert isinstance(doc["gate_dispatched_at"], int) and doc["gate_dispatched_at"] > 0
	assert mode == 0o600


def test_async_start_falls_back_to_the_in_job_wait_when_the_state_cannot_be_written() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		blocker = Path(tmp) / "not-a-dir"
		blocker.write_text("x", encoding="utf-8")
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_SUCCESS},
			env={**ASYNC_ENV, "PROMOTE_CYCLE_STATE_DIR": str(blocker / "state")})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "::warning::Could not write promote-cycle-state.json for the finish run" in proc.stdout
	assert "PROMOTE_CYCLE_GATE_STARTED" not in proc.stdout
	assert f"PROMOTE_CYCLE_DISPATCHED doc=analysis/workflow-optimization-2026-08-30.md baseline={TIP} smoke={TIP}" in proc.stdout
	assert "outcome=dispatched" in final["github_output"]


def test_async_switch_off_keeps_in_job_wait() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		state_dir = Path(tmp) / "cycle-state"
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_SUCCESS},
			env={"PROMOTE_CYCLE_ASYNC_GATE_ENABLED": "false", "PROMOTE_CYCLE_STATE_DIR": str(state_dir)})
		assert not state_dir.exists()
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "Smoke gate passed on " + TIP + " (run 500)" in proc.stdout
	assert f"PROMOTE_CYCLE_DISPATCHED doc=analysis/workflow-optimization-2026-08-30.md baseline={TIP} smoke={TIP}" in proc.stdout
	assert "PROMOTE_CYCLE_GATE_STARTED" not in proc.stdout
	assert "gate_in_flight" not in proc.stdout
	# Guard 2b still runs with the switch off (one gate listing, no started gate).
	assert len(final["async_gate_reads"]) == 1
	assert "outcome=dispatched" in final["github_output"]


def test_switch_off_still_holds_a_started_gate() -> None:
	# The switch went off while an asynchronous cycle's gate runs or waits for
	# its finish run: the tick must not freeze or dispatch a second gate.
	base = {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "pin_branch": "protected"}
	off = {"PROMOTE_CYCLE_ASYNC_GATE_ENABLED": "false"}
	live = _async_gate(id=600, status="in_progress", conclusion=None, display_title="Test & Mark Stable Release [cycle:776]", updated_at=_async_iso(0.5))
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {**base, "async_gate_runs": [live]}, env=off)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=gate_in_flight run=600\n" in proc.stdout
	assert not final.get("dispatches") and not final.get("ref_creates") and not final.get("tag_deletes")
	done = _async_gate(id=600, display_title="Test & Mark Stable Release [cycle:776]", updated_at=_async_iso(0.5))
	start = _async_start_run(id=776, updated_at=_async_iso(2))
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {**base, "async_gate_runs": [done], "self_runs": [start],
			"artifacts": [{"name": "promote-cycle-state", "expired": False}]}, env=off)
	assert "PROMOTE_CYCLE_SKIPPED reason=gate_in_flight run=600 pending=finish\n" in proc.stdout
	assert not final.get("dispatches") and not final.get("tag_deletes")


def test_scheduled_tick_skips_gate_in_flight() -> None:
	base = {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "pin_branch": "protected"}
	live = _async_gate(id=600, status="in_progress", conclusion=None, display_title="Test & Mark Stable Release [cycle:776]", updated_at=_async_iso(0.5))
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {**base, "async_gate_runs": [live]}, env=ASYNC_ENV)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=gate_in_flight run=600\n" in proc.stdout
	assert "outcome=skipped:gate_in_flight" in final["github_output"]
	assert not final.get("dispatches") and not final.get("ref_creates") and not final.get("tag_deletes")
	assert "RELEASE_BLOCKER_" not in proc.stdout
	# Completed, but its asynchronous start has no finish run yet.
	done = _async_gate(id=600, display_title="Test & Mark Stable Release [cycle:776]", updated_at=_async_iso(0.5))
	start = _async_start_run(id=776, updated_at=_async_iso(2))
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {**base, "async_gate_runs": [done], "self_runs": [start],
			"artifacts": [{"name": "promote-cycle-state", "expired": False}]}, env=ASYNC_ENV)
	assert "PROMOTE_CYCLE_SKIPPED reason=gate_in_flight run=600 pending=finish\n" in proc.stdout
	assert not final.get("dispatches")
	assert final["artifact_reads"] == ["repos/owner/repo/actions/runs/776/artifacts?name=promote-cycle-state"]
	# A failed artifact read keeps the hold (fail closed).
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {**base, "async_gate_runs": [done], "self_runs": [start], "artifacts_error": True},
			env={**ASYNC_ENV, "GH_RETRY_MAX_ATTEMPTS": "1"})
	assert "PROMOTE_CYCLE_SKIPPED reason=gate_in_flight run=600 pending=finish\n" in proc.stdout
	assert not final.get("dispatches")
	# No state artifact on the start run (an in-job wait whose gate cancel was
	# finalised after the run ended): no finish run can come, so no hold.
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {**base, "async_gate_runs": [done], "self_runs": [start]},
			env={**ASYNC_ENV, "PROMOTE_CYCLE_STATE_DIR": str(Path(tmp) / "s")})
	assert "gate_in_flight" not in proc.stdout
	assert "Gate run 600 has no promote-cycle-state artifact on run 776" in proc.stdout
	assert "PROMOTE_CYCLE_GATE_STARTED cycle_run=777" in proc.stdout
	# A finish run exists: the tick runs a new cycle.
	finish = {"id": 790, "status": "completed", "conclusion": "success", "event": "workflow_dispatch", "head_sha": TIP,
		"display_title": _finish_title(600), "created_at": _async_iso(0.4), "updated_at": _async_iso(0.3)}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {**base, "async_gate_runs": [done], "self_runs": [start, finish]},
			env={**ASYNC_ENV, "PROMOTE_CYCLE_STATE_DIR": str(Path(tmp) / "s")})
	assert "gate_in_flight" not in proc.stdout
	assert "PROMOTE_CYCLE_GATE_STARTED cycle_run=777" in proc.stdout
	# An in-job cycle (its start ended after the gate) holds nothing.
	with tempfile.TemporaryDirectory() as tmp:
		proc, _, _ = _run(Path(tmp), {**base, "async_gate_runs": [done], "self_runs": [_async_start_run(id=776, updated_at=_async_iso(0.2))]},
			env={**ASYNC_ENV, "PROMOTE_CYCLE_STATE_DIR": str(Path(tmp) / "s")})
	assert "gate_in_flight" not in proc.stdout
	# A failed listing fails closed.
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {**base, "async_gate_error": True}, env={**ASYNC_ENV, "GH_RETRY_MAX_ATTEMPTS": "1"})
	assert "PROMOTE_CYCLE_SKIPPED reason=guard_unavailable lookup=workflow-runs:test-and-mark-stable.yml" in proc.stdout
	assert not final.get("dispatches")


def test_async_finish_check_dispatches_once_for_completed_gate() -> None:
	state = {"self_runs": [_async_start_run()], "async_gate_runs": [_async_gate()], "artifacts": [{"name": "promote-cycle-state", "expired": False}]}
	proc, final = _finish_check(state)
	assert "PROMOTE_CYCLE_FINISH outcome=dispatched gate_run=500 cycle_run=777\n" in proc.stdout
	assert final["dispatches"] == [["promote-main-to-stable.yml", "--repo", "owner/repo", "--ref", "main", "-f", "cycle_finish_gate_run=500"]]
	assert "PROMOTE_CYCLE_SKIPPED" not in proc.stdout
	api_paths = [c for c in final["calls"] if c[:1] == ["api"]]
	# Runs listing, gate listing, artifacts read.
	assert len(api_paths) == 3, api_paths
	assert final["artifact_reads"] == ["repos/owner/repo/actions/runs/777/artifacts?name=promote-cycle-state"]
	# The next tick sees the finish run (any status) and dispatches nothing.
	queued_finish = {"id": 901, "status": "queued", "conclusion": None, "event": "workflow_dispatch", "head_sha": TIP,
		"display_title": _finish_title(), "created_at": _async_iso(0.01), "updated_at": _async_iso(0.01)}
	proc, final = _finish_check({**state, "self_runs": [_async_start_run(), queued_finish]})
	assert "PROMOTE_CYCLE_FINISH outcome=already_finished gate_run=500 cycle_run=777\n" in proc.stdout
	assert not final.get("dispatches") and not final.get("artifact_reads")
	# A running gate is not due.
	proc, final = _finish_check({**state, "async_gate_runs": [_async_gate(status="in_progress", conclusion=None)]})
	assert "PROMOTE_CYCLE_FINISH outcome=not_due gate_run=500 cycle_run=777 status=in_progress" in proc.stdout
	assert not final.get("dispatches")
	# An in-job cycle (its start ended after the gate) needs no finish.
	proc, final = _finish_check({**state, "self_runs": [_async_start_run(updated_at=_async_iso(0.5))]})
	assert "PROMOTE_CYCLE_FINISH outcome=none gate_run=500 cycle_run=777 detail=in_job\n" in proc.stdout
	assert not final.get("dispatches")
	# No state artifact (the switch was off, or it expired).
	proc, final = _finish_check({**state, "artifacts": [{"name": "promote-cycle-state", "expired": True}]})
	assert "PROMOTE_CYCLE_FINISH outcome=none gate_run=500 cycle_run=777 detail=state_missing\n" in proc.stdout
	assert not final.get("dispatches")
	# No cycle gate at all.
	proc, final = _finish_check({**state, "async_gate_runs": [_async_gate(display_title="Test & Mark Stable Release")]})
	assert "PROMOTE_CYCLE_FINISH outcome=none gate_run=none cycle_run=none\n" in proc.stdout
	# Failed reads.
	proc, _ = _finish_check({**state, "self_runs_error": True})
	assert "PROMOTE_CYCLE_FINISH outcome=read_failed gate_run=none cycle_run=none lookup=runs\n" in proc.stdout
	proc, _ = _finish_check({**state, "async_gate_error": True})
	assert "PROMOTE_CYCLE_FINISH outcome=read_failed gate_run=none cycle_run=none lookup=gate_runs\n" in proc.stdout
	# A failed dispatch warns and exits 0.
	proc, final = _finish_check({**state, "workflow_run_error": True})
	assert "::warning::PROMOTE_CYCLE_FINISH outcome=dispatch_failed gate_run=500 cycle_run=777" in proc.stdout
	# Disabled: no call at all.
	proc, final = _finish_check(state, {"PROMOTE_CYCLE_ENABLED": "false"})
	assert "PROMOTE_CYCLE_FINISH outcome=disabled gate_run=none cycle_run=none\n" in proc.stdout
	assert final.get("calls", []) == []


def test_async_finish_check_gate_overdue_dispatches_timeout_finish() -> None:
	stuck = _async_gate(status="in_progress", conclusion=None, created_at=_async_iso(25), updated_at=_async_iso(24.9))
	state = {"self_runs": [_async_start_run(created_at=_async_iso(25.2), updated_at=_async_iso(25.1))], "async_gate_runs": [stuck],
		"artifacts": [{"name": "promote-cycle-state", "expired": False}]}
	proc, final = _finish_check(state)
	assert "PROMOTE_CYCLE_FINISH outcome=gate_overdue gate_run=500 cycle_run=777\n" in proc.stdout
	assert final["dispatches"] == [["promote-main-to-stable.yml", "--repo", "owner/repo", "--ref", "main", "-f", "cycle_finish_gate_run=500"]]
	assert not final.get("gate_cancels")
	# A larger bound keeps it not due.
	proc, final = _finish_check(state, {"PROMOTE_CYCLE_GATE_MAX_HOURS": "48"})
	assert "PROMOTE_CYCLE_FINISH outcome=not_due gate_run=500" in proc.stdout
	assert not final.get("dispatches")
	# A bad bound warns and uses 24.
	proc, final = _finish_check(state, {"PROMOTE_CYCLE_GATE_MAX_HOURS": "024"})
	assert "::warning::PROMOTE_CYCLE_GATE_MAX_HOURS must be an integer from 1 to 160 (the promote-cycle-state artifact is kept 7 days); using 24." in proc.stdout
	assert "PROMOTE_CYCLE_FINISH outcome=gate_overdue gate_run=500" in proc.stdout
	# Too close to the 7-day artifact retention: warns and uses 24.
	proc, final = _finish_check(state, {"PROMOTE_CYCLE_GATE_MAX_HOURS": "161"})
	assert "::warning::PROMOTE_CYCLE_GATE_MAX_HOURS must be an integer from 1 to 160" in proc.stdout
	assert "PROMOTE_CYCLE_FINISH outcome=gate_overdue gate_run=500" in proc.stdout
	proc, final = _finish_check(state, {"PROMOTE_CYCLE_GATE_MAX_HOURS": "160"})
	assert "::warning::PROMOTE_CYCLE_GATE_MAX_HOURS" not in proc.stdout
	assert "PROMOTE_CYCLE_FINISH outcome=not_due gate_run=500" in proc.stdout


def test_async_finish_check_fast_gate_before_start_ended_uses_the_artifact() -> None:
	# A gate that failed at once (startup_failure) completed before its
	# asynchronous start run finished its upload and teardown.
	fast = _async_gate(conclusion="startup_failure", created_at=_async_iso(0.3), updated_at=_async_iso(0.29))
	start = _async_start_run(updated_at=_async_iso(0.28))
	state = {"self_runs": [start], "async_gate_runs": [fast], "artifacts": [{"name": "promote-cycle-state", "expired": False}]}
	proc, final = _finish_check(state)
	assert "PROMOTE_CYCLE_FINISH outcome=dispatched gate_run=500 cycle_run=777\n" in proc.stdout
	assert final["dispatches"] == [["promote-main-to-stable.yml", "--repo", "owner/repo", "--ref", "main", "-f", "cycle_finish_gate_run=500"]]
	# The same timing without a state artifact is an in-job cycle.
	proc, final = _finish_check({**state, "artifacts": []})
	assert "PROMOTE_CYCLE_FINISH outcome=none gate_run=500 cycle_run=777 detail=in_job\n" in proc.stdout
	assert not final.get("dispatches")
	# A poller delayed for hours (start run ended 3 h ago) still reads the
	# artifact and finishes the cycle, inside PROMOTE_CYCLE_GATE_MAX_HOURS.
	delayed = {**state, "self_runs": [_async_start_run(updated_at=_async_iso(2.98))],
		"async_gate_runs": [_async_gate(conclusion="startup_failure", created_at=_async_iso(3.0), updated_at=_async_iso(2.99))]}
	proc, final = _finish_check(delayed)
	assert "PROMOTE_CYCLE_FINISH outcome=dispatched gate_run=500 cycle_run=777\n" in proc.stdout
	assert final["artifact_reads"] == ["repos/owner/repo/actions/runs/777/artifacts?name=promote-cycle-state"]
	# Past the max-hours window the artifact read stops (bounded reads).
	old = {**state, "self_runs": [_async_start_run(created_at=_async_iso(25.2), updated_at=_async_iso(24.98))],
		"async_gate_runs": [_async_gate(conclusion="startup_failure", created_at=_async_iso(25.0), updated_at=_async_iso(24.99))]}
	proc, final = _finish_check(old)
	assert "PROMOTE_CYCLE_FINISH outcome=none gate_run=500 cycle_run=777 detail=in_job\n" in proc.stdout
	assert not final.get("dispatches") and not final.get("artifact_reads")
	# Guard 2b holds a scheduled tick for the same fast gate.
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "pin_branch": "protected", **state}, env=ASYNC_ENV)
	assert "PROMOTE_CYCLE_SKIPPED reason=gate_in_flight run=500 pending=finish\n" in proc.stdout
	assert not final.get("dispatches")


def test_async_finish_phase_success_dispatches_proving_run() -> None:
	proc, final, env_lines = _finish_phase(_finish_phase_state())
	assert proc.returncode == 0, proc.stdout + proc.stderr
	# The same lines and outputs as the in-job test
	# test_full_cycle_runs_smoke_gate_then_dispatches_proving_run.
	assert "Smoke gate passed on " + TIP + " (run 500)" in proc.stdout
	assert f"PROMOTE_CYCLE_DISPATCHED doc=analysis/workflow-optimization-2026-08-30.md baseline={TIP} smoke={TIP} pinned=false" in proc.stdout
	assert "APPLY_ANALYSIS_ROLE=proving" in env_lines
	assert f"APPLY_ANALYSIS_CYCLE_BASELINE_SHA={TIP}" in env_lines
	assert f"APPLY_ANALYSIS_SMOKE_SHA={TIP}" in env_lines
	assert "outcome=dispatched" in final["github_output"]
	assert "smoke_run_id=500" in final["github_output"]
	assert f"baseline_sha={TIP}" in final["github_output"]
	# Promote-cycle P2: the finish run gates the dispatch marker step too.
	assert "event_start=true\n" in final["github_output"]
	# No second gate and no wait loop.
	assert not final.get("dispatches")
	assert not final.get("gate_tick")
	assert final["downloads"][0][:5] == ["777", "--repo", "owner/repo", "--name", "promote-cycle-state"]
	assert final["gate_run_gets"] == ["repos/owner/repo/actions/runs/500"]


def test_async_finish_phase_runner_wait_cancel_sets_retry_marker_output() -> None:
	logs = {"61": "2026-11-28T13:06:54.2Z " + GATE_WAIT_LINE.format(gate=500) + "\n"}
	state = _finish_phase_state(gate=_async_gate(conclusion="cancelled"), gate_jobs=_cancelled_gate_jobs(), job_logs=logs)
	proc, final, env_lines = _finish_phase(state)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert env_lines is None
	assert "PROMOTE_CYCLE_SKIPPED reason=smoke_gate_cancelled run=500 cause=runner_wait\n" in proc.stdout
	assert "gate_cancel_cause=runner_wait\n" in final["github_output"]
	assert "outcome=skipped:smoke_gate_cancelled" in final["github_output"]
	# The poller's retry check reads the finish run as the newest cycle run.
	start = _retry_run(created_at=_rw_minutes_ago(300), updated_at=_rw_minutes_ago(290))
	finish = _retry_run(id=900, event="workflow_dispatch", display_title=_finish_title())
	proc, final = _retry_check({"self_runs": [start, finish], "self_run_jobs": {"900": _cancel_marker_jobs()}})
	assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=900 age_min=120 reason=gate_runner_wait_cancel\n" in proc.stdout
	assert final["dispatches"] == [["promote-main-to-stable.yml", "--repo", "owner/repo", "--ref", "main", "-f", "cycle_retry=true"]]


def test_async_finish_phase_failed_gate_fails_the_cycle() -> None:
	proc, final, env_lines = _finish_phase(_finish_phase_state(gate=_async_gate(conclusion="failure")))
	assert proc.returncode == 1
	assert env_lines is None
	assert "PROMOTE_CYCLE_FAILED reason=smoke_gate_failed run=500 conclusion=failure" in proc.stdout
	assert "outcome=failed:smoke_gate_failed" in final["github_output"]
	# Promote-cycle P2: the smoke-gate-failure marker step needs event_start.
	assert "event_start=true\n" in final["github_output"]
	_proc, off, _env = _finish_phase(_finish_phase_state(gate=_async_gate(conclusion="failure")), {"PROMOTE_CYCLE_EVENT_START_ENABLED": "false"})
	assert "event_start=false\n" in off["github_output"]


def test_async_finish_phase_existing_proving_dispatch_is_already_finished() -> None:
	proc, final, env_lines = _finish_phase(_finish_phase_state(last_cycle_issue=42, last_cycle_baseline=TIP))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert env_lines is None
	assert "PROMOTE_CYCLE_FINISH outcome=already_finished gate_run=500 cycle_run=777\n" in proc.stdout
	assert "outcome=already_finished" in final["github_output"]
	assert "PROMOTE_CYCLE_DISPATCHED" not in proc.stdout
	# An earlier successful finish run of the same gate: no download either.
	done = {"id": 899, "status": "completed", "conclusion": "success", "event": "workflow_dispatch", "head_sha": TIP,
		"display_title": _finish_title(), "created_at": _async_iso(0.5), "updated_at": _async_iso(0.4)}
	state = _finish_phase_state()
	state["self_runs"].append(done)
	proc, final, env_lines = _finish_phase(state)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "PROMOTE_CYCLE_FINISH outcome=already_finished gate_run=500 cycle_run=777\n" in proc.stdout
	assert env_lines is None and not final.get("downloads")


def test_async_finish_phase_rejects_untrusted_state() -> None:
	# The gate ran on another branch than the state names.
	proc, _, env_lines = _finish_phase(_finish_phase_state(gate=_async_gate(head_branch="promote-candidate")))
	assert proc.returncode == 1 and env_lines is None
	assert "PROMOTE_CYCLE_FAILED reason=finish_state_mismatch field=gate_head_branch" in proc.stdout
	# A gate title that names no cycle run.
	proc, _, _ = _finish_phase(_finish_phase_state(gate=_async_gate(display_title="Test & Mark Stable Release")))
	assert proc.returncode == 1
	assert "PROMOTE_CYCLE_FAILED reason=finish_state_unavailable lookup=gate_run run=500" in proc.stdout
	# A state that names another start run.
	proc, _, _ = _finish_phase(_finish_phase_state(download_state=_async_state_doc(cycle_run_id="776")))
	assert "PROMOTE_CYCLE_FAILED reason=finish_state_mismatch field=cycle_run_id" in proc.stdout
	# A gate created long before the state's dispatch time.
	proc, _, _ = _finish_phase(_finish_phase_state(download_state=_async_state_doc(gate_dispatched_at=_async_epoch(1))))
	assert "PROMOTE_CYCLE_FAILED reason=finish_state_mismatch field=gate_created_at" in proc.stdout
	# A gate created hours after the state's dispatch time.
	proc, _, _ = _finish_phase(_finish_phase_state(download_state=_async_state_doc(gate_dispatched_at=_async_epoch(5))))
	assert "PROMOTE_CYCLE_FAILED reason=finish_state_mismatch field=gate_created_at" in proc.stdout
	# The start run is not in the listing.
	state = _finish_phase_state()
	state["self_runs"] = state["self_runs"][1:]
	proc, _, _ = _finish_phase(state)
	assert "PROMOTE_CYCLE_FAILED reason=finish_state_unavailable lookup=start_run run=777" in proc.stdout
	# No artifact.
	state = _finish_phase_state()
	del state["download_state"]
	proc, _, _ = _finish_phase(state)
	assert "PROMOTE_CYCLE_FAILED reason=finish_state_unavailable lookup=artifact run=777" in proc.stdout
	# A non-numeric input.
	proc, final, _ = _finish_phase(_finish_phase_state(), {"PROMOTE_CYCLE_FINISH_GATE_RUN": "5;rm"})
	assert proc.returncode == 1
	assert "PROMOTE_CYCLE_FAILED reason=finish_input_invalid cycle_finish_gate_run=5rm" in proc.stdout
	assert final.get("calls", []) == []


def test_async_finish_phase_pinned_overdue_gate_times_out_and_releases_the_freeze() -> None:
	pinned_doc = _async_state_doc(pin_mode="true", pin_candidate_sha=TIP, gate_ref="promote-candidate", gate_dispatched_at=_async_epoch(25) - 5)
	stuck = _async_gate(status="in_progress", conclusion=None, head_branch="promote-candidate", created_at=_async_iso(25), updated_at=_async_iso(24))
	state = _finish_phase_state(gate=stuck, download_state=pinned_doc, pin_tag_exists=True, tag_commit=TIP)
	proc, final, env_lines = _finish_phase(state)
	assert proc.returncode == 1
	assert env_lines is None
	assert "PROMOTE_CYCLE_FINISH outcome=gate_overdue gate_run=500 cycle_run=777\n" in proc.stdout
	assert re.search(r"PROMOTE_CYCLE_FAILED reason=smoke_gate_timeout run=500 still running after \d+s detail=gate_overdue", proc.stdout), proc.stdout
	assert final.get("tag_deletes", 0) == 1
	assert not final.get("gate_cancels")
	# The same pinned cycle whose gate passed dispatches and keeps the tag.
	state = _finish_phase_state(gate=_async_gate(head_branch="promote-candidate"), download_state=_async_state_doc(pin_mode="true", pin_candidate_sha=TIP, gate_ref="promote-candidate"), pin_tag_exists=True, tag_commit=TIP)
	proc, final, env_lines = _finish_phase(state)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert f"PROMOTE_CYCLE_DISPATCHED doc=analysis/workflow-optimization-2026-08-30.md baseline={TIP} smoke={TIP} pinned=true" in proc.stdout
	assert "APPLY_ANALYSIS_PINNED=true" in env_lines
	assert final.get("tag_deletes", 0) == 0
	# A tag frozen on another candidate is never deleted by this finish run.
	state = _finish_phase_state(gate=stuck, download_state=pinned_doc, pin_tag_exists=True, tag_commit=TAG_COMMIT)
	proc, final, _ = _finish_phase(state)
	assert proc.returncode == 1
	assert "does not point at this cycle's candidate" in proc.stdout
	assert final.get("tag_deletes", 0) == 0


def test_streak_follows_an_async_tick_to_its_finish_run() -> None:
	tick = {"id": 701, "run_number": 11, "status": "completed", "event": "schedule", "conclusion": "success", "head_sha": TIP, "created_at": _hours_ago(24)}
	finish = {"id": 702, "run_number": 12, "status": "completed", "event": "workflow_dispatch", "conclusion": "success", "head_sha": TIP,
		"display_title": _finish_title(550), "created_at": _hours_ago(20)}
	older, older_jobs, older_log = _prior_tick(700, 10, 48)
	state = _streak_state((older, older_jobs, older_log))
	state["self_runs"] += [tick, finish]
	state["self_run_jobs"].update({"701": {"jobs": [{"id": 9701, "name": "cycle"}]}, "702": {"jobs": [{"id": 9702, "name": "cycle"}]}})
	state["job_logs"].update({
		"9701": f"2026-11-02T00:30:01.1Z PROMOTE_CYCLE_GATE_STARTED cycle_run=701 gate_ref=main baseline={TIP} pinned=false\n",
		"9702": "2026-11-02T04:30:01.1Z PROMOTE_CYCLE_SKIPPED reason=smoke_gate_cancelled run=550 cause=runner_wait\n",
	})
	state["async_gate_runs"] = [_async_gate(id=550, display_title="Test & Mark Stable Release [cycle:701]")]
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env=GATE_BUSY_ENV)
	assert proc.returncode == 0, proc.stderr
	assert "PROMOTE_CYCLE_SKIPPED reason=gate_busy" in proc.stdout
	assert "RELEASE_BLOCKER_REPORTED reason=cycle_gate_unavailable" in proc.stdout, proc.stdout
	evidence = _reports(final)[0]["blocker_evidence"].splitlines()
	assert any("actions/runs/701 reason=smoke_gate_cancelled" in line for line in evidence)
	assert any("actions/runs/700 reason=gate_busy" in line for line in evidence)
	assert len(final["async_gate_reads"]) == 1
	# Without the finish run the streak is broken (fail open).
	state["self_runs"] = [r for r in state["self_runs"] if r["id"] != 702]
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env=GATE_BUSY_ENV)
	assert "RELEASE_BLOCKER_REPORT_SKIPPED reason=streak_broken blocker=cycle_gate_unavailable run=701" in proc.stdout
	assert not final.get("heal_dispatches")


def test_failed_finish_run_spends_an_attempt() -> None:
	runs = [
		{"id": 9, "status": "completed", "event": "workflow_dispatch", "display_title": _finish_title(501), "conclusion": "failure", "head_sha": TIP, "created_at": "2026-09-18T09:00:00Z"},
		{"id": 8, "status": "completed", "event": "workflow_dispatch", "display_title": _finish_title(500), "conclusion": "failure", "head_sha": TIP, "created_at": "2026-09-18T08:00:00Z"},
		{"id": 7, "status": "completed", "event": "schedule", "conclusion": "failure", "head_sha": TIP, "created_at": "2026-09-18T06:00:00Z"},
	]
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"self_runs": runs, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}})
	assert f"PROMOTE_CYCLE_SKIPPED reason=no_code_changes_since_failed_run base={TIP} head={TIP} attempts=3 max=3" in proc.stdout
	assert not final.get("dispatches")


def test_failed_finish_run_is_keyed_on_its_gate_head() -> None:
	# The finish runs were dispatched on a newer main; their gates tested TIP,
	# so the attempts land on TIP, not on the finish runs' own heads.
	newer = "c" * 40
	runs = [
		{"id": 9, "status": "completed", "event": "workflow_dispatch", "display_title": _finish_title(501), "conclusion": "failure", "head_sha": newer, "created_at": "2026-09-18T09:00:00Z"},
		{"id": 8, "status": "completed", "event": "workflow_dispatch", "display_title": _finish_title(500), "conclusion": "failure", "head_sha": newer, "created_at": "2026-09-18T08:00:00Z"},
		{"id": 7, "status": "completed", "event": "schedule", "conclusion": "failure", "head_sha": TIP, "created_at": "2026-09-18T06:00:00Z"},
	]
	gates = [_async_gate(id=501, display_title="Test & Mark Stable Release [cycle:6]"), _async_gate(id=500, display_title="Test & Mark Stable Release [cycle:5]")]
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"self_runs": runs, "async_gate_runs": gates, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}})
	assert f"PROMOTE_CYCLE_SKIPPED reason=no_code_changes_since_failed_run base={TIP} head={TIP} attempts=3 max=3" in proc.stdout
	assert len(final["async_gate_reads"]) == 1
	assert not final.get("dispatches")


def test_promote_workflow_routes_the_cycle_finish() -> None:
	import yaml

	text = PROMOTE_WORKFLOW.read_text(encoding="utf-8")
	wf = yaml.safe_load(text)
	# Issue #11980: an infra retry adds ` [infra]` to the retry title.
	assert wf["run-name"] == "${{ inputs.cycle_finish_gate_run != '' && format('Promote main to stable [cycle-finish] [gate:{0}]', inputs.cycle_finish_gate_run) || inputs.cycle_retry && (inputs.cycle_retry_reason == 'infra' && 'Promote main to stable [cycle-retry] [infra]' || 'Promote main to stable [cycle-retry]') || 'Promote main to stable' }}"
	finish_input = wf["on"]["workflow_dispatch"]["inputs"]["cycle_finish_gate_run"]
	assert finish_input["type"] == "string" and finish_input["default"] == "" and finish_input["required"] is False
	cycle = wf["jobs"]["cycle"]
	assert cycle["if"].endswith(" || (github.event_name == 'workflow_dispatch' && inputs.cycle_finish_gate_run != '')")
	assert cycle["concurrency"] == {"group": "promote-cycle-${{ inputs.cycle_finish_gate_run || github.run_id }}", "cancel-in-progress": False}
	assert cycle["timeout-minutes"] == 360
	assert wf["jobs"]["promote"]["if"].endswith(" && inputs.cycle_finish_gate_run == ''")
	run_step = next(s for s in cycle["steps"] if s.get("id") == "cycle")
	assert run_step["name"] == "Run the promote cycle"
	assert run_step["env"]["PROMOTE_CYCLE_ASYNC_GATE_ENABLED"] == "${{ vars.PROMOTE_CYCLE_ASYNC_GATE_ENABLED || 'true' }}"
	assert run_step["env"]["PROMOTE_CYCLE_GATE_MAX_HOURS"] == "${{ vars.PROMOTE_CYCLE_GATE_MAX_HOURS || '24' }}"
	assert run_step["env"]["PROMOTE_CYCLE_FINISH_GATE_RUN"] == "${{ inputs.cycle_finish_gate_run || '' }}"
	assert run_step["env"]["PROMOTE_CYCLE_STATE_DIR"] == "${{ runner.temp }}/promote-cycle-state"
	# The input never reaches a run: body through an expression.
	for step in cycle["steps"]:
		assert "inputs.cycle_finish_gate_run" not in str(step.get("run", ""))
	names = [s.get("name") for s in cycle["steps"]]
	upload = next(s for s in cycle["steps"] if s.get("name") == "Upload the promote cycle state for the finish run")
	assert names.index("Run the promote cycle") < names.index(upload["name"]) < names.index(MARKER_STEP) < names.index(GATE_CANCEL_MARKER_STEP)
	assert upload["if"] == "steps.cycle.outputs.outcome == 'gate_started'"
	assert upload["uses"] == "actions/upload-artifact@v7"
	assert upload["with"] == {"name": "promote-cycle-state", "path": "${{ runner.temp }}/promote-cycle-state", "if-no-files-found": "error", "retention-days": 7}
	script = SCRIPT.read_text(encoding="utf-8")
	assert 'PROMOTE_CYCLE_FINISH_TITLE_PREFIX="Promote main to stable [cycle-finish]"' in script
	assert 'PROMOTE_CYCLE_STATE_ARTIFACT="promote-cycle-state"' in script
	assert 'PROMOTE_CYCLE_ASYNC_GATE_ENABLED="${PROMOTE_CYCLE_ASYNC_GATE_ENABLED:-true}"' in script
	assert 'PROMOTE_CYCLE_GATE_MAX_HOURS="${PROMOTE_CYCLE_GATE_MAX_HOURS:-24}"' in script
	assert 'PROMOTE_CYCLE_FINISH_CHECK_ONLY="${PROMOTE_CYCLE_FINISH_CHECK_ONLY:-false}"' in script


# --- Stall release in the hold guard (#11400) --------------------------------

STALLED_42 = "APPLY_ANALYSIS_STALL_CHECK outcome=ok stalled=42 active=none idle_secs=42:90000 stall_hours=24"


def _stall_run(tmp: Path, state: dict, env: dict[str, str] | None = None):
	log = tmp / "stall_check_calls.txt"
	run_env = {"STUB_STALL_CHECK_LOG": str(log)}
	run_env.update(env or {})
	proc, final, env_out = _run(tmp, state, env=run_env)
	calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
	return proc, final, calls


def test_stalled_unlatched_issue_is_released_without_a_guard_alert() -> None:
	state = {"in_flight": [42], "in_flight_labels": {"42": ["ai:orchestrator-tracking", "ai:comprehensive-test-pending"]}, "gate_runs_sequence": GATE_SUCCESS}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, calls = _stall_run(Path(tmp), state, env={**TG_ENV, "STUB_STALL_CHECK_LINE": STALLED_42})
	assert proc.returncode == 0, proc.stderr
	assert calls == ["42"]
	assert re.search(r"^PROMOTE_CYCLE_HOLD_RELEASED tracking_issue=42 reason=in_flight_stalled latch_age_secs=90000 max_hours=24$", proc.stdout, re.MULTILINE), proc.stdout
	assert "has made no progress for 25h (stall limit 24h)" in proc.stdout
	assert "reason=cycle_in_flight" not in proc.stdout
	assert "PROMOTE_CYCLE_DISPATCHED" in proc.stdout
	# The dispatcher sends the single WARNING when it dispatches; the guard does not.
	assert final["tg_posts"] == []
	assert _graphql_calls(final) == 0
	assert "PROMOTE_CYCLE_PIN outcome=frozen" not in proc.stdout


def test_active_unlatched_issue_keeps_holding() -> None:
	state = {"in_flight": [42], "in_flight_labels": {"42": ["ai:orchestrator-tracking"]}}
	line = "APPLY_ANALYSIS_STALL_CHECK outcome=ok stalled=none active=42 idle_secs=42:7200 stall_hours=24"
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, calls = _stall_run(Path(tmp), state, env={"STUB_STALL_CHECK_LINE": line})
	assert calls == ["42"]
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42" in proc.stdout
	assert "PROMOTE_CYCLE_HOLD_RELEASED" not in proc.stdout
	assert not final.get("dispatches")


def test_failed_or_missing_stall_check_keeps_holding() -> None:
	for line, outcome in (("APPLY_ANALYSIS_STALL_CHECK outcome=failed reason=stall_check_failed", "failed"), ("", "missing"), ("APPLY_ANALYSIS_STALL_CHECK outcome=disabled stall_hours=0", "disabled")):
		state = {"in_flight": [42], "in_flight_labels": {"42": []}}
		with tempfile.TemporaryDirectory() as tmp:
			proc, final, calls = _stall_run(Path(tmp), state, env={"STUB_STALL_CHECK_LINE": line})
		assert calls == ["42"], line
		assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42" in proc.stdout, line
		assert f"stall check unavailable ({outcome}); keeping tracking issues 42 holding." in proc.stderr, line
		assert "PROMOTE_CYCLE_HOLD_RELEASED" not in proc.stdout


def test_two_listed_issues_reach_the_project_cap_without_a_stall_check() -> None:
	state = {"in_flight": [42, 43], "in_flight_labels": {"42": [], "43": []}}
	with tempfile.TemporaryDirectory() as tmp:
		proc, _final, calls = _stall_run(Path(tmp), state, env={"STUB_STALL_CHECK_LINE": STALLED_42})
	assert calls == []
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42,43\n" in proc.stdout


def test_every_issue_latch_released_at_the_cap_skips_with_projects_at_cap() -> None:
	state = {
		"in_flight": [42, 43],
		"in_flight_labels": {"42": ["ai:blocked"], "43": ["ai:blocked"]},
		"latch_events": {"42": [{"label": "ai:blocked", "createdAt": _hours_ago(30)}], "43": [{"label": "ai:blocked", "createdAt": _hours_ago(30)}]},
	}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, calls = _stall_run(Path(tmp), state)
	assert calls == []
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42,43 projects_at_cap=2/2" in proc.stdout
	assert not final.get("dispatches")


def test_freeze_tag_keeps_a_stalled_issue_holding() -> None:
	state = {"in_flight": [42], "in_flight_labels": {"42": []}, "pin_tag_exists": True}
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, calls = _stall_run(Path(tmp), state, env={"STUB_STALL_CHECK_LINE": STALLED_42})
	assert calls == ["42"]
	assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42 tag=promote-cycle-frozen" in proc.stdout
	assert "PROMOTE_CYCLE_HOLD_RELEASED" not in proc.stdout
	assert not final.get("dispatches")


def test_stall_release_off_makes_no_stall_check() -> None:
	for env in ({"PROMOTE_CYCLE_HOLD_RELEASE_ENABLED": "false"}, {"APPLY_ANALYSIS_STALL_HOURS": "0"}):
		state = {"in_flight": [42], "in_flight_labels": {"42": []}}
		with tempfile.TemporaryDirectory() as tmp:
			proc, _final, calls = _stall_run(Path(tmp), state, env={**env, "STUB_STALL_CHECK_LINE": STALLED_42})
		assert calls == [], env
		assert "PROMOTE_CYCLE_SKIPPED reason=cycle_in_flight tracking_issues=42" in proc.stdout, env
		assert "PROMOTE_CYCLE_HOLD_RELEASED" not in proc.stdout


def test_invalid_stall_settings_fall_back_with_a_warning() -> None:
	state = {"in_flight": [42], "in_flight_labels": {"42": []}}
	with tempfile.TemporaryDirectory() as tmp:
		proc, _final, calls = _stall_run(Path(tmp), state, env={"APPLY_ANALYSIS_STALL_HOURS": "x", "APPLY_ANALYSIS_MAX_PROJECTS": "0"})
	assert "::warning::APPLY_ANALYSIS_STALL_HOURS must be an integer from 0 to 999999; using 24." in proc.stdout
	assert "::warning::APPLY_ANALYSIS_MAX_PROJECTS must be a positive integer; using 2." in proc.stdout
	assert calls == ["42"]


# Issue #11758: PROMOTE_CYCLE_PENDING_FIXES, a log-only line after
# PROMOTE_CYCLE_GATE_STARTED counting changelog.d fragments marked fixed.
PENDING_FIXES_FIXED = "<!-- changelog: fixed -->\n- body\n"


def _pending_fixes_fn() -> str:
	text = SCRIPT.read_text(encoding="utf-8")
	start = text.index("promote_cycle_pending_fixes_line()\n{")
	end = text.index("\n}\n", start) + 3
	return text[start:end]


def _pending_fixes_call(directory: str) -> subprocess.CompletedProcess[str]:
	body = "set -euo pipefail\n" + _pending_fixes_fn() + '\npromote_cycle_pending_fixes_line "$1"; echo rc=$?\n'
	return subprocess.run(["bash", "-c", body, "_", directory], capture_output=True, text=True, check=False)


def test_pending_fixes_line_counts_fixed_fragments_and_lists_numeric_refs() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		frag = Path(tmp) / "changelog.d"
		frag.mkdir()
		for name in ("11620-a.md", "11536-b.md", "11536-c.md", "9-d.md", "wfopt-x.md"):
			(frag / name).write_text(PENDING_FIXES_FIXED, encoding="utf-8")
		(frag / "200-e.md").write_text("<!-- changelog: added -->\n- body\n", encoding="utf-8")
		(frag / "300-f.md").write_text("- no marker\n", encoding="utf-8")
		(frag / "400-g.md").write_text("# title\n<!-- changelog: fixed -->\n", encoding="utf-8")
		(frag / "500-h.txt").write_text(PENDING_FIXES_FIXED, encoding="utf-8")
		(frag / "notes.txt").write_text("notes\n", encoding="utf-8")
		# Same parsing as AUTO_RELEASE_PENDING_FIXES: CRLF counts, a prefix
		# without "-" counts but is not listed, leading zeros are dropped.
		(frag / "077-crlf.md").write_bytes(b"<!-- changelog: fixed -->\r\n- body\r\n")
		(frag / "88abc.md").write_text(PENDING_FIXES_FIXED, encoding="utf-8")
		proc = _pending_fixes_call(str(frag))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert proc.stdout == "PROMOTE_CYCLE_PENDING_FIXES count=7 refs=#9,#77,#11536,#11620\nrc=0\n"


def test_pending_fixes_line_caps_refs_at_twenty() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		frag = Path(tmp) / "changelog.d"
		frag.mkdir()
		for number in range(1, 26):
			(frag / f"{number}-fix.md").write_text(PENDING_FIXES_FIXED, encoding="utf-8")
		proc = _pending_fixes_call(str(frag))
		empty = Path(tmp) / "empty"
		empty.mkdir()
		(empty / "100-added.md").write_text("<!-- changelog: added -->\n", encoding="utf-8")
		proc_empty = _pending_fixes_call(str(empty))
	expected_refs = ",".join(f"#{n}" for n in range(1, 21)) + ",+more"
	assert proc.stdout == f"PROMOTE_CYCLE_PENDING_FIXES count=25 refs={expected_refs}\nrc=0\n"
	assert proc_empty.stdout == "PROMOTE_CYCLE_PENDING_FIXES count=0 refs=none\nrc=0\n"


def test_pending_fixes_line_unknown_when_directory_unreadable() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		missing = _pending_fixes_call(str(Path(tmp) / "missing"))
		plain = Path(tmp) / "plain-file"
		plain.write_text(PENDING_FIXES_FIXED, encoding="utf-8")
		not_dir = _pending_fixes_call(str(plain))
		locked_out = None
		if os.geteuid() != 0:
			locked = Path(tmp) / "locked"
			locked.mkdir()
			(locked / "1-fix.md").write_text(PENDING_FIXES_FIXED, encoding="utf-8")
			locked.chmod(0)
			try:
				locked_out = _pending_fixes_call(str(locked))
			finally:
				locked.chmod(0o755)
	for proc in (missing, not_dir, locked_out):
		if proc is None:
			continue
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert proc.stdout == "PROMOTE_CYCLE_PENDING_FIXES count=unknown refs=none\nrc=0\n"


def test_pending_fixes_line_printed_once_after_gate_started() -> None:
	assert "#   PROMOTE_CYCLE_PENDING_FIXES count=" in SCRIPT.read_text(encoding="utf-8")
	with tempfile.TemporaryDirectory() as tmp:
		frag = Path(tmp) / "repo" / "changelog.d"
		frag.mkdir(parents=True)
		(frag / "11620-tg.md").write_text(PENDING_FIXES_FIXED, encoding="utf-8")
		(frag / "11536-validate.md").write_text(PENDING_FIXES_FIXED, encoding="utf-8")
		(frag / "wfopt-new.md").write_text("<!-- changelog: added -->\n", encoding="utf-8")
		state_dir = Path(tmp) / "cycle-state"
		proc, final, env_out = _pinned_run(Path(tmp), {}, env={**ASYNC_ENV, "PROMOTE_CYCLE_STATE_DIR": str(state_dir)})
		assert not env_out.exists(), "the start run must not dispatch the proving run"
	assert proc.returncode == 0, proc.stdout + proc.stderr
	lines = proc.stdout.splitlines()
	pending = [i for i, line in enumerate(lines) if line.startswith("PROMOTE_CYCLE_PENDING_FIXES")]
	started = [i for i, line in enumerate(lines) if line.startswith("PROMOTE_CYCLE_GATE_STARTED")]
	assert len(pending) == 1 and len(started) == 1
	assert pending[0] > started[0]
	assert lines[pending[0]] == "PROMOTE_CYCLE_PENDING_FIXES count=2 refs=#11536,#11620"
	assert final["dispatches"] == [["test-and-mark-stable.yml", "--repo", "owner/repo", "--ref", "promote-candidate", "-f", "gate_only=true", "-f", "gate_cycle_id=777"]]
	assert "outcome=gate_started\n" in final["github_output"]
	assert final.get("tag_deletes", 0) == 0
	# The in-job wait path (async off) never prints the line.
	with tempfile.TemporaryDirectory() as tmp:
		proc_sync, final_sync, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_SUCCESS})
	assert proc_sync.returncode == 0, proc_sync.stdout + proc_sync.stderr
	assert "PROMOTE_CYCLE_PENDING_FIXES" not in proc_sync.stdout
	assert "outcome=dispatched" in final_sync["github_output"]


# Issue #11907: PROMOTE_CYCLE_STABLE_LAG, a log-only line printed once guard 3
# finds code changes since the stable tag, from the tag compare it already
# read. STUB_CANDIDATES=1 ends the tick right after guard 3 (insufficient_docs).
STABLE_LAG_FAST_ENV = {"STUB_CANDIDATES": "1"}
STABLE_LAG_FALLBACK_WARNING = "::warning::PROMOTE_STABLE_LAG_WARN_HOURS must be a positive integer of at most 6 digits; using 72."


def _stable_lag_compare(total_commits: int | None = None, committer_hours: float | None = None, author_hours: float | None = None) -> dict:
	entry: dict = {"status": "ahead", "files": [{"filename": "scripts/x.sh"}]}
	if total_commits is not None:
		entry["total_commits"] = total_commits
	commit: dict = {}
	if committer_hours is not None:
		commit["committer"] = {"date": _hours_ago(committer_hours)}
	if author_hours is not None:
		commit["author"] = {"date": _hours_ago(author_hours)}
	if commit:
		entry["base_commit"] = {"sha": TAG_COMMIT, "commit": commit}
	return entry


def _stable_lag_run(entry, env: dict[str, str] | None = None, **state):
	run_env = dict(STABLE_LAG_FAST_ENV)
	run_env.update(env or {})
	base = {"compares": {TAG_COMMIT: entry}}
	base.update(state)
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), base, env=run_env)
	return proc, final


def _stable_lag_lines(proc) -> list[str]:
	return [line for line in proc.stdout.splitlines() if line.startswith("PROMOTE_CYCLE_STABLE_LAG")]


def _stable_lag_warnings(proc) -> list[str]:
	return [line for line in proc.stdout.splitlines() if line.startswith("::warning::Stable (")]


def test_stable_lag_line_reports_commits_and_age() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), {"compares": {TAG_COMMIT: _stable_lag_compare(360, committer_hours=100)}, "gate_runs_sequence": GATE_SUCCESS})
	assert proc.returncode == 0, proc.stdout + proc.stderr
	lines = _stable_lag_lines(proc)
	assert len(lines) == 1, proc.stdout
	assert lines[0] in (
		f"PROMOTE_CYCLE_STABLE_LAG stable={TAG_COMMIT[:7]} commits_behind=360 age_h=99",
		f"PROMOTE_CYCLE_STABLE_LAG stable={TAG_COMMIT[:7]} commits_behind=360 age_h=100",
	)
	age = lines[0].rsplit("age_h=", 1)[1]
	assert _stable_lag_warnings(proc) == [f"::warning::Stable ({TAG_COMMIT[:7]}) is {age}h behind main (360 commits); promotion is the fix path for consumer-side failures."]
	# The truncated-payload path (>= 250 commits) still continues the cycle.
	assert "compare payload truncated" in proc.stdout
	assert "outcome=dispatched" in final["github_output"]
	# Author-date fallback when the base commit has no committer date.
	proc_author, _ = _stable_lag_run(_stable_lag_compare(12, author_hours=50))
	assert proc_author.returncode == 0, proc_author.stdout + proc_author.stderr
	author_lines = _stable_lag_lines(proc_author)
	assert author_lines in (
		[f"PROMOTE_CYCLE_STABLE_LAG stable={TAG_COMMIT[:7]} commits_behind=12 age_h=49"],
		[f"PROMOTE_CYCLE_STABLE_LAG stable={TAG_COMMIT[:7]} commits_behind=12 age_h=50"],
	)
	assert _stable_lag_warnings(proc_author) == []


def test_stable_lag_line_unknown_when_fields_missing() -> None:
	proc, _ = _stable_lag_run(_stable_lag_compare())
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert _stable_lag_lines(proc) == [f"PROMOTE_CYCLE_STABLE_LAG stable={TAG_COMMIT[:7]} commits_behind=unknown age_h=unknown"]
	assert _stable_lag_warnings(proc) == []
	# An unparsable date and a non-numeric total_commits also log unknown.
	bad = _stable_lag_compare()
	bad["total_commits"] = "lots"
	bad["base_commit"] = {"commit": {"committer": {"date": "not-a-date"}}}
	proc_bad, _ = _stable_lag_run(bad)
	assert proc_bad.returncode == 0, proc_bad.stdout + proc_bad.stderr
	assert _stable_lag_lines(proc_bad) == [f"PROMOTE_CYCLE_STABLE_LAG stable={TAG_COMMIT[:7]} commits_behind=unknown age_h=unknown"]
	assert _stable_lag_warnings(proc_bad) == []


def test_stable_lag_warning_only_above_threshold() -> None:
	proc_default, _ = _stable_lag_run(_stable_lag_compare(5, committer_hours=10.5))
	assert len(_stable_lag_lines(proc_default)) == 1, proc_default.stdout
	assert _stable_lag_warnings(proc_default) == []
	proc_low, _ = _stable_lag_run(_stable_lag_compare(5, committer_hours=10.5), env={"PROMOTE_STABLE_LAG_WARN_HOURS": "5"})
	assert len(_stable_lag_warnings(proc_low)) == 1, proc_low.stdout
	assert "(5 commits); promotion is the fix path for consumer-side failures." in _stable_lag_warnings(proc_low)[0]
	proc_high, _ = _stable_lag_run(_stable_lag_compare(5, committer_hours=10.5), env={"PROMOTE_STABLE_LAG_WARN_HOURS": "20"})
	assert len(_stable_lag_lines(proc_high)) == 1, proc_high.stdout
	assert _stable_lag_warnings(proc_high) == []
	for proc in (proc_default, proc_low, proc_high):
		assert STABLE_LAG_FALLBACK_WARNING not in proc.stdout


def test_stable_lag_invalid_threshold_falls_back_to_72() -> None:
	for bad in ("abc", "0", "1;rm -rf /", "1234567"):
		proc_warn, _ = _stable_lag_run(_stable_lag_compare(3, committer_hours=80.5), env={"PROMOTE_STABLE_LAG_WARN_HOURS": bad})
		assert proc_warn.returncode == 0, proc_warn.stdout + proc_warn.stderr
		assert STABLE_LAG_FALLBACK_WARNING in proc_warn.stdout, bad
		assert len(_stable_lag_warnings(proc_warn)) == 1, (bad, proc_warn.stdout)
		proc_quiet, _ = _stable_lag_run(_stable_lag_compare(3, committer_hours=60.5), env={"PROMOTE_STABLE_LAG_WARN_HOURS": bad})
		assert STABLE_LAG_FALLBACK_WARNING in proc_quiet.stdout, bad
		assert len(_stable_lag_lines(proc_quiet)) == 1, proc_quiet.stdout
		assert _stable_lag_warnings(proc_quiet) == [], bad


def test_stable_lag_line_absent_without_code_change() -> None:
	base_commit = {"commit": {"committer": {"date": _hours_ago(200)}}}
	identical = {"status": "identical", "total_commits": 0, "files": [], "base_commit": base_commit}
	behind = {"status": "behind", "total_commits": 0, "files": [], "base_commit": base_commit}
	readme_only = {"status": "ahead", "total_commits": 4, "files": [{"filename": "docs/a.md"}], "base_commit": base_commit}
	for entry in (identical, behind, readme_only):
		proc, _ = _stable_lag_run(entry)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "PROMOTE_CYCLE_STABLE_LAG" not in proc.stdout, entry["status"]
		assert _stable_lag_warnings(proc) == []
		assert "PROMOTE_CYCLE_SKIPPED" in proc.stdout


def test_stable_lag_line_makes_no_extra_api_call() -> None:
	proc, final = _stable_lag_run(_stable_lag_compare(360, committer_hours=100))
	assert len(_stable_lag_lines(proc)) == 1, proc.stdout
	api_calls = [c for c in final["calls"] if c[:1] == ["api"]]
	assert _compare_bases(final).count(TAG_COMMIT) == 1
	assert not any("/commits/" in c[1] for c in api_calls)
	proc_plain, final_plain = _stable_lag_run({"status": "ahead", "total_commits": 360, "files": [{"filename": "scripts/x.sh"}]})
	assert len(_stable_lag_lines(proc_plain)) == 1, proc_plain.stdout
	assert len(api_calls) == len([c for c in final_plain["calls"] if c[:1] == ["api"]])


def test_promote_workflow_passes_stable_lag_warn_hours() -> None:
	text = PROMOTE_WORKFLOW.read_text(encoding="utf-8")
	assert "          PROMOTE_STABLE_LAG_WARN_HOURS: ${{ vars.PROMOTE_STABLE_LAG_WARN_HOURS || '72' }}\n" in text


# --- Smoke gate cancelled by a job time limit (issue #11869) ------------------

GATE_TIMEOUT_MARKER_STEP = "Record smoke-gate timeout cancel for the poller retry"
TIMEOUT_ANNOTATION = {"path": ".github", "annotation_level": "failure", "title": "",
	"message": "The job running on runner GitHub Actions 1000012 has exceeded the maximum execution time of 45 minutes."}
CANCELED_ANNOTATION = {"path": ".github", "annotation_level": "failure", "title": "", "message": "The operation was canceled."}


def _timeout_gate_jobs() -> dict:
	# Job 61 hit its own time limit in a non-watch step; its check run id comes
	# from check_run_url. Job 62 was cancelled in a watch step (log read).
	jobs = _cancelled_gate_jobs("Run tests")
	jobs["jobs"][1]["check_run_url"] = "https://api.github.com/repos/owner/repo/check-runs/9061"
	return jobs


def test_cancelled_gate_records_job_timeout_cause() -> None:
	proc, final = _cancel_cause_run(gate_jobs=_timeout_gate_jobs(), job_logs={"62": "2026-12-23T13:06:54Z nothing here\n"},
		check_run_annotations={"9061": [CANCELED_ANNOTATION, TIMEOUT_ANNOTATION]})
	assert "PROMOTE_CYCLE_SKIPPED reason=smoke_gate_cancelled run=500 cause=job_timeout\n" in proc.stdout, proc.stdout
	assert "gate_cancel_cause=job_timeout\n" in final["github_output"]
	# It stops at the first match; annotation text is never logged.
	assert final["annotation_reads"] == ["repos/owner/repo/check-runs/9061/annotations?per_page=100"]
	assert "exceeded the maximum execution time" not in proc.stdout
	# Without check_run_url the job id is the check-run id.
	proc, final = _cancel_cause_run(gate_jobs=_cancelled_gate_jobs("Run tests"), check_run_annotations={"62": [TIMEOUT_ANNOTATION]})
	assert "cause=job_timeout\n" in proc.stdout, proc.stdout
	assert final["annotation_reads"] == ["repos/owner/repo/check-runs/61/annotations?per_page=100",
		"repos/owner/repo/check-runs/62/annotations?per_page=100"]


def test_cancelled_gate_without_timeout_annotation_stays_other() -> None:
	proc, final = _cancel_cause_run(gate_jobs=_timeout_gate_jobs(), check_run_annotations={"9061": [CANCELED_ANNOTATION]})
	assert "PROMOTE_CYCLE_SKIPPED reason=smoke_gate_cancelled run=500 cause=other\n" in proc.stdout, proc.stdout
	assert "gate_cancel_cause=other\n" in final["github_output"]
	assert len(final["annotation_reads"]) == 2
	# A warning-level annotation with the timeout text does not count.
	warning = dict(TIMEOUT_ANNOTATION, annotation_level="warning")
	proc, _ = _cancel_cause_run(gate_jobs=_timeout_gate_jobs(), check_run_annotations={"9061": [warning]})
	assert "cause=other\n" in proc.stdout, proc.stdout
	# More than 6 cancelled jobs with no match in the first 6: other, 6 reads.
	jobs = {"jobs": [{"id": 80 + i, "name": f"unit-{i}", "conclusion": "cancelled",
		"steps": [{"name": "Run tests", "conclusion": "cancelled"}]} for i in range(8)]}
	proc, final = _cancel_cause_run(gate_jobs=jobs, check_run_annotations={"87": [TIMEOUT_ANNOTATION]})
	assert "cause=other\n" in proc.stdout, proc.stdout
	assert len(final["annotation_reads"]) == 6


def test_cancelled_gate_annotation_read_failure_is_unknown() -> None:
	proc, final = _cancel_cause_run(gate_jobs=_timeout_gate_jobs(), annotations_error=True)
	assert "PROMOTE_CYCLE_SKIPPED reason=smoke_gate_cancelled run=500 cause=unknown\n" in proc.stdout, proc.stdout
	assert "gate_cancel_cause=unknown\n" in final["github_output"]
	# A response that is not an array is a failed read too.
	proc, _ = _cancel_cause_run(gate_jobs=_timeout_gate_jobs(), check_run_annotations={"9061": {"message": "x"}, "62": []})
	assert "cause=unknown\n" in proc.stdout, proc.stdout
	# A failed log read keeps unknown and reads no annotations.
	proc, final = _cancel_cause_run(gate_jobs=_timeout_gate_jobs(), job_logs_error=True,
		check_run_annotations={"9061": [TIMEOUT_ANNOTATION]})
	assert "cause=unknown\n" in proc.stdout, proc.stdout
	assert not final.get("annotation_reads")


def test_cancelled_gate_runner_wait_keeps_priority_over_job_timeout() -> None:
	logs = {"61": "2026-11-28T13:06:54.2Z " + GATE_WAIT_LINE.format(gate=500) + "\n"}
	proc, final = _cancel_cause_run(gate_jobs=_cancelled_gate_jobs(), job_logs=logs,
		check_run_annotations={"61": [TIMEOUT_ANNOTATION], "62": [TIMEOUT_ANNOTATION]})
	assert "PROMOTE_CYCLE_SKIPPED reason=smoke_gate_cancelled run=500 cause=runner_wait\n" in proc.stdout, proc.stdout
	assert not final.get("annotation_reads")


INFRA_RETRY_TITLE = "Promote main to stable [cycle-retry] [infra]"
GATE_INFRA_MARKER_STEP = "Record smoke-gate infra failure for the poller retry"
RETRY_DISPATCH_INFRA = [["promote-main-to-stable.yml", "--repo", "owner/repo", "--ref", "main", "-f", "cycle_retry=true", "-f", "cycle_retry_reason=infra"]]


def test_retry_check_gate_timeout_infra_dispatches_once() -> None:
	# Issue #11980: a gate cancelled by a job time limit is an infrastructure
	# fault: retried without a move on main, after the 60-minute floor.
	jobs = {"880": _event_marker_jobs(GATE_TIMEOUT_MARKER_STEP)}
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": jobs, "compares": {TIP: _compare(["docs/a.md"])}})
	assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=880 age_min=120 reason=gate_timeout_infra\n" in proc.stdout, proc.stdout
	assert final["dispatches"] == RETRY_DISPATCH_INFRA
	assert not _compare_calls(final)
	assert not _issues_calls(final)
	# The 60-minute floor applies.
	proc, final = _retry_check({"self_runs": [_retry_run(updated_at=_rw_minutes_ago(3))], "self_run_jobs": jobs})
	assert "PROMOTE_CYCLE_RETRY outcome=not_due run=880 age_min=3\n" in proc.stdout, proc.stdout
	assert not final.get("dispatches")
	# A [cycle-finish] run is retried the same way, with no compare.
	finish_head = "2" * 40
	start = _retry_run(id=870, created_at=_rw_minutes_ago(300), updated_at=_rw_minutes_ago(290))
	finish = _retry_run(id=880, event="workflow_dispatch", head_sha=finish_head,
		display_title="Promote main to stable [cycle-finish] [gate:500]")
	proc, final = _retry_check({"self_runs": [start, finish], "self_run_jobs": jobs})
	assert " reason=gate_timeout_infra\n" in proc.stdout and "outcome=dispatched after_run=880" in proc.stdout, proc.stdout
	assert not _compare_calls(final)
	# A gate cancelled by a person (no marker) is never retried.
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": {"880": _marker_jobs("skipped")}})
	assert "PROMOTE_CYCLE_RETRY outcome=not_runner_wait run=880\n" in proc.stdout, proc.stdout
	assert not final.get("dispatches")


def test_retry_check_gate_timeout_switch_off_never_reads_the_marker() -> None:
	jobs = {"880": _event_marker_jobs(GATE_TIMEOUT_MARKER_STEP)}
	proc, final = _retry_check({"self_runs": [_retry_run()], "self_run_jobs": jobs, "compares": {TIP: _compare(["scripts/x.sh"])}},
		{"PROMOTE_CYCLE_EVENT_START_ENABLED": "false"})
	assert "PROMOTE_CYCLE_RETRY outcome=not_runner_wait run=880\n" in proc.stdout, proc.stdout
	assert not final.get("dispatches")
	assert not _compare_calls(final)


def _infra_retry(run_id: int, minutes_ago: float, title: str = INFRA_RETRY_TITLE) -> dict:
	return _retry_run(id=run_id, event="workflow_dispatch", display_title=title,
		created_at=_rw_minutes_ago(minutes_ago + 10), updated_at=_rw_minutes_ago(minutes_ago))


def test_retry_check_infra_cap_counts_only_infra_retries() -> None:
	base = _retry_run(id=870, created_at=_rw_minutes_ago(500), updated_at=_rw_minutes_ago(490))
	runs = [base, _infra_retry(881, 400), _infra_retry(882, 250), _infra_retry(883, 120)]
	proc, final = _retry_check({"self_runs": runs, "self_run_jobs": {"883": _event_marker_jobs(GATE_TIMEOUT_MARKER_STEP)}})
	assert f"PROMOTE_CYCLE_RETRY outcome=cap_reached reason=gate_timeout_infra after_run=883 head={TIP[:12]} retries=3 max=3\n" in proc.stdout, proc.stdout
	assert not final.get("dispatches")
	# PROMOTE_CYCLE_INFRA_RETRY_MAX raises the infra cap only.
	proc, final = _retry_check({"self_runs": runs, "self_run_jobs": {"883": _event_marker_jobs(GATE_TIMEOUT_MARKER_STEP)}},
		{"PROMOTE_CYCLE_INFRA_RETRY_MAX": "4", "PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX": "1"})
	assert "outcome=dispatched after_run=883" in proc.stdout and " reason=gate_timeout_infra\n" in proc.stdout, proc.stdout
	assert final["dispatches"] == RETRY_DISPATCH_INFRA
	# Plain [cycle-retry] runs do not use the infra budget...
	runs = [base, _infra_retry(881, 400, RETRY_TITLE), _infra_retry(882, 250, RETRY_TITLE), _infra_retry(883, 120)]
	proc, final = _retry_check({"self_runs": runs, "self_run_jobs": {"883": _event_marker_jobs(GATE_TIMEOUT_MARKER_STEP)}})
	assert "outcome=dispatched after_run=883" in proc.stdout, proc.stdout
	# ...and infra retries do not use the gate-cancel budget.
	runs = [base, _infra_retry(881, 400), _infra_retry(882, 250), _infra_retry(883, 120, RETRY_TITLE)]
	proc, final = _retry_check({"self_runs": runs, "self_run_jobs": {"883": _event_marker_jobs("Record runner-wait gate cancel for the poller retry")}},
		{"PROMOTE_CYCLE_GATE_CANCEL_RETRY_MAX": "2"})
	assert "outcome=dispatched after_run=883" in proc.stdout and " reason=gate_runner_wait_cancel\n" in proc.stdout, proc.stdout
	assert final["dispatches"] == RETRY_DISPATCH
	# An invalid cap warns and uses 3.
	runs = [base, _infra_retry(881, 400), _infra_retry(882, 250), _infra_retry(883, 120)]
	proc, final = _retry_check({"self_runs": runs, "self_run_jobs": {"883": _event_marker_jobs(GATE_TIMEOUT_MARKER_STEP)}},
		{"PROMOTE_CYCLE_INFRA_RETRY_MAX": "0"})
	assert "::warning::PROMOTE_CYCLE_INFRA_RETRY_MAX must be an integer from 1 to 99; using 3." in proc.stdout + proc.stderr
	assert "outcome=cap_reached reason=gate_timeout_infra" in proc.stdout and " max=3\n" in proc.stdout, proc.stdout


def _infra_failed_jobs() -> dict:
	jobs = _event_marker_jobs(GATE_FAILED_MARKER_STEP)
	jobs["jobs"][0]["steps"].append({"name": GATE_INFRA_MARKER_STEP, "conclusion": "success"})
	return jobs


def test_retry_check_gate_failed_infra_dispatches_without_a_compare() -> None:
	proc, final = _retry_check({"self_runs": [_failed_run()], "self_run_jobs": {"880": _infra_failed_jobs()}})
	assert "PROMOTE_CYCLE_RETRY outcome=dispatched after_run=880 age_min=120 reason=gate_failed_infra\n" in proc.stdout, proc.stdout
	assert final["dispatches"] == RETRY_DISPATCH_INFRA
	assert not _compare_calls(final)
	# The 60-minute floor applies to the infra reason, not to gate_failed_main_moved.
	proc, final = _retry_check({"self_runs": [_failed_run(updated_at=_rw_minutes_ago(5))], "self_run_jobs": {"880": _infra_failed_jobs()}})
	assert "PROMOTE_CYCLE_RETRY outcome=not_due run=880 age_min=5\n" in proc.stdout, proc.stdout
	assert not final.get("dispatches")
	# The newest-run selection recognises an infra retry run.
	infra_run = _failed_run(event="workflow_dispatch", display_title=INFRA_RETRY_TITLE)
	proc, final = _retry_check({"self_runs": [infra_run], "self_run_jobs": {"880": _infra_failed_jobs()}})
	assert " reason=gate_failed_infra\n" in proc.stdout and "outcome=dispatched after_run=880" in proc.stdout, proc.stdout


def test_promote_workflow_wires_the_gate_timeout_marker() -> None:
	text = PROMOTE_WORKFLOW.read_text(encoding="utf-8")
	failed = text.index(f"      - name: {GATE_FAILED_MARKER_STEP}\n")
	start = text.index(f"      - name: {GATE_TIMEOUT_MARKER_STEP}\n")
	promote = text.index("  promote:\n")
	assert failed < start < promote
	block = text[start:start + 400]
	assert ("        if: steps.cycle.outputs.outcome == 'skipped:smoke_gate_cancelled' && steps.cycle.outputs.gate_cancel_cause == 'job_timeout'"
		" && steps.cycle.outputs.event_start == 'true'\n") in block
	assert '        run: echo "PROMOTE_CYCLE_RETRY_MARKER cause=gate_timeout run=${GITHUB_RUN_ID}"\n' in block
	script = SCRIPT.read_text(encoding="utf-8")
	assert f'PROMOTE_CYCLE_GATE_TIMEOUT_MARKER_STEP="{GATE_TIMEOUT_MARKER_STEP}"' in script


def test_promote_workflow_wires_the_gate_infra_marker_and_retry_title() -> None:
	text = PROMOTE_WORKFLOW.read_text(encoding="utf-8")
	failed = text.index(f"      - name: {GATE_FAILED_MARKER_STEP}\n")
	infra = text.index(f"      - name: {GATE_INFRA_MARKER_STEP}\n")
	promote = text.index("  promote:\n")
	assert failed < infra < promote
	block = text[infra:infra + 400]
	assert ("        if: failure() && steps.cycle.outputs.outcome == 'failed:smoke_gate_failed' && steps.cycle.outputs.gate_failure_cause == 'infra'"
		" && steps.cycle.outputs.event_start == 'true'\n") in block
	assert '        run: echo "PROMOTE_CYCLE_RETRY_MARKER cause=smoke_gate_infra run=${GITHUB_RUN_ID}"\n' in block
	assert "inputs.cycle_retry && (inputs.cycle_retry_reason == 'infra' && 'Promote main to stable [cycle-retry] [infra]' || 'Promote main to stable [cycle-retry]')" in text
	assert "      cycle_retry_reason:\n" in text
	script = SCRIPT.read_text(encoding="utf-8")
	assert f'PROMOTE_CYCLE_GATE_INFRA_MARKER_STEP="{GATE_INFRA_MARKER_STEP}"' in script
	assert 'PROMOTE_CYCLE_INFRA_RETRY_TITLE="${PROMOTE_CYCLE_RETRY_TITLE} [infra]"' in script


# --- Smoke-gate failure cause (issue #11980) -----------------------------------

RATE_LIMIT_LINE = "GH_API_RETRY outcome=gave_up kind=rest bucket=core status={status} attempt=5/5 wait_secs=0 endpoint=repos/x"


def _infra_gate_jobs(*job_ids: int) -> dict:
	return {"jobs": [{"id": job_id, "name": f"e2e-{job_id}", "conclusion": "failure",
		"steps": [{"name": "Wait for implement", "conclusion": "failure"}]} for job_id in job_ids]}


def _gate_failure_run(gate_jobs: dict, env: dict | None = None, **extra):
	state = {"compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_FAILURE, "gate_jobs": gate_jobs}
	state.update(extra)
	run_env = {"GH_RETRY_MAX_ATTEMPTS": "1"}
	run_env.update(env or {})
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), state, env=run_env)
	assert proc.returncode == 1, proc.stdout + proc.stderr
	return proc, final


def test_gate_failure_with_a_cancelled_helper_run_is_infra() -> None:
	logs = {"71": "2026-12-23T10:00:00.1Z \x1b[31m::error::Implement run #51346213521 concluded cancelled\x1b[0m\r\n"}
	proc, final = _gate_failure_run(_infra_gate_jobs(71), job_logs=logs)
	assert "PROMOTE_CYCLE_FAILED reason=smoke_gate_failed run=501 conclusion=failure failed_job=e2e-71 failed_step=Wait_for_implement cause=infra\n" in proc.stdout, proc.stdout
	assert "gate_failure_cause=infra\n" in final["github_output"]
	# One shared jobs read for the location and the cause.
	assert final["jobs_reads"] == ["repos/owner/repo/actions/runs/501/jobs?per_page=100"]
	assert final["log_reads"] == ["repos/owner/repo/actions/jobs/71/logs"]
	# `concluded cancelled_x` is not the helper line.
	proc, _ = _gate_failure_run(_infra_gate_jobs(71), job_logs={"71": "x run #5 concluded cancelledly\n"})
	assert "cause=other\n" in proc.stdout, proc.stdout


def test_gate_failure_with_a_rate_limited_child_run_is_infra() -> None:
	gate_log = ("2026-12-23T10:00:00Z  \u21b3 Watching Implement run 51346213521: https://github.com/owner/repo/actions/runs/51346213521\n"
		"2026-12-23T10:00:01Z Watching https://github.com/other/repo/actions/runs/777\n"
		"2026-12-23T10:30:00Z Implement FAILED (implement_failed)\n")
	for status in ("403", "429"):
		logs = {"71": gate_log, "91": "2026-12-23T10:20:00Z " + RATE_LIMIT_LINE.format(status=status) + "\n"}
		child_jobs = {"51346213521": {"jobs": [{"id": 90, "conclusion": "success"}, {"id": 91, "conclusion": "failure"}]}}
		proc, final = _gate_failure_run(_infra_gate_jobs(71), job_logs=logs, rw_gate_jobs=child_jobs)
		assert "cause=infra\n" in proc.stdout, (status, proc.stdout)
		assert final["rw_jobs_reads"] == ["repos/owner/repo/actions/runs/51346213521/jobs?per_page=100"]
		assert final["log_reads"] == ["repos/owner/repo/actions/jobs/71/logs", "repos/owner/repo/actions/jobs/91/logs"]
	# A 404 give-up or another bucket is not a rate limit.
	logs = {"71": gate_log, "91": RATE_LIMIT_LINE.format(status="404") + "\n" + RATE_LIMIT_LINE.format(status="403").replace("bucket=core", "bucket=graphql") + "\n"}
	proc, _ = _gate_failure_run(_infra_gate_jobs(71), job_logs=logs, rw_gate_jobs={"51346213521": {"jobs": [{"id": 91, "conclusion": "failure"}]}})
	assert "cause=other\n" in proc.stdout, proc.stdout


def test_gate_failure_unrelated_or_mixed_is_other() -> None:
	proc, final = _gate_failure_run(_infra_gate_jobs(71), job_logs={"71": "AssertionError: boom\n"})
	assert "cause=other\n" in proc.stdout, proc.stdout
	assert "gate_failure_cause=other\n" in final["github_output"]
	# One infra job next to a real failure is never infra.
	logs = {"71": "::error::Implement run #5 concluded cancelled\n", "72": "AssertionError: boom\n"}
	proc, final = _gate_failure_run(_infra_gate_jobs(71, 72), job_logs=logs)
	assert "cause=other\n" in proc.stdout, proc.stdout
	# More than 3 failed jobs: other, without reading a log.
	proc, final = _gate_failure_run(_infra_gate_jobs(71, 72, 73, 74), job_logs={})
	assert "cause=other\n" in proc.stdout, proc.stdout
	assert not final.get("log_reads")


def test_gate_failure_read_failure_is_unknown() -> None:
	proc, final = _gate_failure_run(_infra_gate_jobs(71), job_logs_error=True)
	assert "cause=unknown\n" in proc.stdout, proc.stdout
	assert "gate_failure_cause=unknown\n" in final["github_output"]
	# A failed child jobs read is unknown too.
	logs = {"71": "see https://github.com/owner/repo/actions/runs/123456\n"}
	proc, _ = _gate_failure_run(_infra_gate_jobs(71), job_logs=logs, rw_gate_jobs={"123456": "error"})
	assert "cause=unknown\n" in proc.stdout, proc.stdout



def test_infra_retry_run_is_exempt_from_the_per_tip_budget() -> None:
	# Issue #11980: an infra retry (PROMOTE_CYCLE_INFRA_RETRY_RUN=true) retries
	# the tested tip on purpose; the poller caps it with
	# PROMOTE_CYCLE_INFRA_RETRY_MAX, so the per-tip budget does not stop it.
	runs = [
		{"id": 2, "status": "completed", "event": "schedule", "conclusion": "failure", "head_sha": TIP, "created_at": "2026-09-16T00:00:00Z"},
		{"id": 3, "status": "completed", "event": "workflow_dispatch", "display_title": INFRA_RETRY_TITLE, "conclusion": "failure", "head_sha": TIP, "created_at": "2026-09-17T00:00:00Z"},
		{"id": 4, "status": "completed", "event": "workflow_dispatch", "display_title": INFRA_RETRY_TITLE, "conclusion": "failure", "head_sha": TIP, "created_at": "2026-09-18T00:00:00Z"},
	]
	state = {"self_runs": runs, "compares": {TAG_COMMIT: _compare(["scripts/x.sh"])}, "gate_runs_sequence": GATE_SUCCESS}
	with tempfile.TemporaryDirectory() as tmp:
		proc, _, _ = _run(Path(tmp), state, env={"PROMOTE_CYCLE_INFRA_RETRY_RUN": "true"})
	assert "no_code_changes_since_failed_run" not in proc.stdout, proc.stdout
	assert f"Infra retry on {TIP}: 3 failed attempt(s) since the last code change reach the budget 3" in proc.stdout, proc.stdout
	# Any other run on the same tip still stops at the budget.
	with tempfile.TemporaryDirectory() as tmp:
		proc, final, _ = _run(Path(tmp), dict(state))
	assert f"PROMOTE_CYCLE_SKIPPED reason=no_code_changes_since_failed_run base={TIP} head={TIP} attempts=3 max=3" in proc.stdout, proc.stdout
	assert not final.get("dispatches")


def test_promote_workflow_wires_the_infra_retry_run_flag() -> None:
	text = PROMOTE_WORKFLOW.read_text(encoding="utf-8")
	assert ("          PROMOTE_CYCLE_INFRA_RETRY_RUN: ${{ (github.event_name == 'workflow_dispatch' && inputs.cycle_retry == true"
		" && inputs.cycle_retry_reason == 'infra') && 'true' || 'false' }}\n") in text
	assert 'git fetch --no-tags origin "${TARGET_SHA_INPUT}" >/dev/null 2>&1 || true' in text


# Issue #12640: the promote job checks out only `stable` (depth 1000000,
# fetch-tags) and fetches only refs/heads/main; the steps after the checkout
# must still validate, fast-forward and resolve the version in that clone,
# also for a target_sha that lives only on a scratch branch.
PROMOTE_REQUESTED_REF_STEPS = (
	"Fetch latest main",
	"Validate stable is fast-forwardable to main",
	"Fast-forward stable to main",
	"Resolve version (compute next minor if not provided)",
)


def _promote_requested_ref_env(**extra: str) -> dict[str, str]:
	env = {key: value for key, value in os.environ.items() if key not in {"BASH_ENV", "ENV"} and not key.startswith("BASH_FUNC_")}
	env.update({
		"GIT_CONFIG_GLOBAL": os.devnull,
		"GIT_CONFIG_NOSYSTEM": "1",
		"GIT_AUTHOR_NAME": "t",
		"GIT_AUTHOR_EMAIL": "t@example.invalid",
		"GIT_COMMITTER_NAME": "t",
		"GIT_COMMITTER_EMAIL": "t@example.invalid",
		"GIT_TERMINAL_PROMPT": "0",
	})
	env.update(extra)
	return env


def _promote_requested_ref_scenario(root: Path, use_scratch_target: bool) -> None:
	import yaml

	steps = {
		step.get("name"): step
		for step in yaml.safe_load(PROMOTE_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["promote"]["steps"]
	}
	bodies = {name: steps[name]["run"] for name in PROMOTE_REQUESTED_REF_STEPS}
	for name, body in bodies.items():
		assert "${{" not in body, f"{name}: the body must take inputs through env only"
	env = _promote_requested_ref_env()

	def git(cwd: Path, *args: str) -> str:
		return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True, env=env).stdout.strip()

	src = root / "src"
	src.mkdir()
	git(src, "-c", "init.defaultBranch=main", "init", "-q")
	(src / "f.txt").write_text("a\n", encoding="utf-8")
	git(src, "add", "-A")
	git(src, "commit", "-q", "-m", "a")
	git(src, "tag", "-a", "v1.4.0", "-m", "v1.4.0")
	git(src, "branch", "stable")
	for content in ("b", "c"):
		(src / "f.txt").write_text(f"{content}\n", encoding="utf-8")
		git(src, "commit", "-q", "-am", content)
	main_tip = git(src, "rev-parse", "HEAD")
	main_parent = git(src, "rev-parse", "HEAD^")
	# A merge of two main commits that lives only on a scratch branch.
	scratch = git(src, "commit-tree", f"{main_tip}^{{tree}}", "-p", main_tip, "-p", main_parent, "-m", "scratch merge")
	git(src, "branch", "promote-stable-merge-x-y", scratch)
	# An unrelated branch whose tag the collision check must still see.
	git(src, "checkout", "-q", "--orphan", "ai-memory")
	(src / "memory.txt").write_text("memory\n", encoding="utf-8")
	git(src, "add", "-A")
	git(src, "commit", "-q", "-m", "unrelated")
	git(src, "tag", "-a", "v1.5.0", "-m", "elsewhere")
	git(src, "checkout", "-q", "main")
	bare = root / "remote.git"
	subprocess.run(["git", "clone", "-q", "--bare", str(src), str(bare)], check=True, capture_output=True, env=env)
	git(bare, "config", "uploadpack.allowAnySHA1InWant", "true")
	remote_url = bare.resolve().as_uri()

	# What actions/checkout does with ref: stable, fetch-depth: 1000000,
	# fetch-tags: true.
	clone = root / "clone"
	clone.mkdir()
	git(clone, "-c", "init.defaultBranch=main", "init", "-q")
	git(clone, "remote", "add", "origin", remote_url)
	git(clone, "fetch", "-q", "--depth=1000000", "origin", "+refs/heads/stable:refs/remotes/origin/stable")
	git(clone, "checkout", "-q", "-B", "stable", "refs/remotes/origin/stable")

	target = scratch if use_scratch_target else main_tip
	step_env = {
		"TARGET_SHA_INPUT": scratch if use_scratch_target else "",
		"PROMOTE_STABLE_PUSH_TRANSIENT_RETRY_ENABLED": "true",
		"STABLE_PUSH_DEPLOY_KEY": "",
		"STABLE_PUSH_REPOSITORY": "owner/repo",
		"INPUT_VERSION": "",
		"RUNNER_TEMP": str(root),
	}
	outputs: dict[str, str] = {}
	for name in PROMOTE_REQUESTED_REF_STEPS:
		output_file = root / f"output-{len(outputs)}"
		output_file.write_text("", encoding="utf-8")
		body_file = root / "step.sh"
		body_file.write_text(bodies[name], encoding="utf-8")
		proc = subprocess.run(
			["bash", "-e", str(body_file)], cwd=clone, capture_output=True, text=True,
			env=_promote_requested_ref_env(**step_env, GITHUB_OUTPUT=str(output_file)),
		)
		assert proc.returncode == 0, f"{name}:\n{proc.stdout}\n{proc.stderr}"
		outputs[name] = output_file.read_text(encoding="utf-8")
		if name == "Fetch latest main":
			assert git(clone, "branch", "-r").split() == ["origin/main", "origin/stable"], "only main is fetched"
		if name == "Fast-forward stable to main" and use_scratch_target:
			assert f"Pinned promotion target {scratch} is a clean merge" in proc.stdout, proc.stdout
		if name.startswith("Resolve version"):
			assert "Tag v1.5.0 already exists" in proc.stdout, proc.stdout

	assert "moved=true" in outputs["Fast-forward stable to main"]
	assert f"sha={target}" in outputs["Fast-forward stable to main"]
	assert git(bare, "rev-parse", "refs/heads/stable") == target
	assert "version=v1.6.0" in outputs["Resolve version (compute next minor if not provided)"]
	remote_branches = git(clone, "branch", "-r").split()
	assert "origin/ai-memory" not in remote_branches and "origin/promote-stable-merge-x-y" not in remote_branches
	assert git(clone, "rev-parse", "--is-shallow-repository") == "false"


def test_promote_job_steps_run_in_a_requested_ref_only_clone() -> None:
	for use_scratch_target in (False, True):
		with tempfile.TemporaryDirectory() as tmp:
			_promote_requested_ref_scenario(Path(tmp), use_scratch_target)
