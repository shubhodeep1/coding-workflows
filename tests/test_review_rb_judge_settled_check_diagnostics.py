"""Settled failed required checks on a refused ``merge_with_followup`` (issue #10368, from #10137).

When the review-blocked judge approves ``merge_with_followup`` but required
check-runs on the head have already failed (nothing pending), the PR comment
used to say the checks were "in flight" and stall recovery kept re-firing the
judge. ``scripts/review_rb_judge.sh`` now runs
``rb_judge_settled_check_diagnostics`` right after the fallback
``judge_skip_reason=blocking_check_runs`` write only (never on the
``rb_judge_route_red_checks`` path): it writes step outputs naming the failed
checks and reruns a cancelled or timed-out Actions run once per head and run
id (at most 3 per head, trusted markers only).

The behavioural tests run the ``rb-judge settled-check diagnostics (#10137)``
block extracted from the script with a fake ``gh`` on PATH.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agents_doc import documents_section, fragment_or_agents_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "review_rb_judge.sh"
COMMENT_STEP = REPO_ROOT / "scripts" / "review_autofix_step_post_review_blocked_comment.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"
README = REPO_ROOT / "README.md"
AGENTS_FRAGMENT = REPO_ROOT / "agents.d" / "10368-rb-judge-settled-check-diagnostics.md"
BEGIN = "# BEGIN rb-judge settled-check diagnostics (#10137)"
END = "# END rb-judge settled-check diagnostics (#10137)"
CALL = "rb_judge_settled_check_diagnostics || true"
FALLBACK_WRITE = 'echo "judge_skip_reason=blocking_check_runs" >> "$GITHUB_OUTPUT"'

JUDGED = "a" * 40
OTHER = "b" * 40

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required by the judge script")

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as log:
	log.write(json.dumps(args) + "\n")
if args[:2] == ["api", "user"]:
	print(os.environ.get("FAKE_GH_LOGIN", "workflow-pat-user"))
	sys.exit(0)
if any(a.endswith("/rerun-failed-jobs") for a in args):
	sys.exit(1 if os.environ.get("FAKE_GH_RERUN_FAIL") == "1" else 0)
if len(args) > 1 and args[0] == "api" and args[1].endswith("/comments"):
	for i, a in enumerate(args):
		if a == "-f" and i + 1 < len(args) and args[i + 1].startswith("body="):
			with open(os.environ["FAKE_POSTS"], "a") as posts:
				posts.write(args[i + 1][5:] + "\n===END===\n")
	sys.exit(0)
sys.exit(0)
'''

STUBS = r'''
gh_retry() { "$@"; }
rb_judge_post_issue_comment()
{
  local prev="" arg
  [ "${FAKE_POST_FAIL:-0}" = "1" ] && return 1
  for arg in "$@"; do
    if [ "${prev}" = "-f" ] && [ "${arg#body=}" != "${arg}" ]; then
      printf '%s\n===END===\n' "${arg#body=}" >> "${FAKE_POSTS}"
    fi
    prev="${arg}"
  done
  return 0
}
'''


def _block() -> str:
	text = SCRIPT.read_text(encoding="utf-8")
	start = text.index(BEGIN)
	end = text.index(END, start) + len(END)
	return text[start:end]


def _marker(run: str, head: str = JUDGED, author: str = "github-actions[bot]", pr: str = "42") -> dict:
	return {"author": author, "body": f"rerun\n\n<!-- ai:rb-judge-settled-rerun:v1 pr={pr} head={head} run={run} -->"}


def _run(tmp_path: Path, *, names: str = "", run_ids: str = "", pending: str = "0", comments: list | None = None,
		**env_overrides: str) -> dict:
	run_dir = tmp_path / f"run{len(list(tmp_path.glob('run*')))}"
	run_dir.mkdir()
	bin_dir = run_dir / "bin"
	bin_dir.mkdir()
	(bin_dir / "gh").write_text(FAKE_GH, encoding="utf-8")
	(bin_dir / "gh").chmod(0o755)
	paths = {name: run_dir / name for name in ("gh_calls.log", "posts.txt", "github_output")}
	for path in paths.values():
		path.write_text("", encoding="utf-8")
	env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", PYTHONDONTWRITEBYTECODE="1", RUNTIME_DIR=str(run_dir),
		REPOSITORY="o/r", PR_NUMBER="42", GITHUB_RUN_ID="999", RB_JUDGED_HEAD_SHA=JUDGED,
		PR_COMMENTS=json.dumps(comments or []), RB_JUDGE_COMMENTS_INCOMPLETE="false",
		PR_CHECKS_LAST_PENDING=pending, PR_CHECKS_LAST_BLOCKING_NAMES=names, PR_CHECKS_LAST_BLOCKING_RUN_IDS=run_ids,
		GITHUB_OUTPUT=str(paths["github_output"]), FAKE_GH_LOG=str(paths["gh_calls.log"]), FAKE_POSTS=str(paths["posts.txt"]))
	for key in ("RB_JUDGE_SETTLED_CHECK_DIAGNOSTICS_ENABLED", "RB_JUDGE_RED_CHECK_PIPELINE_LOGIN"):
		env.pop(key, None)
	env.update(env_overrides)
	script = "set -euo pipefail\n" + STUBS + _block() + "\nrb_judge_settled_check_diagnostics || exit 7\necho DONE\n"
	result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=120, check=False)
	posts = [post.strip("\n") for post in paths["posts.txt"].read_text(encoding="utf-8").split("===END===") if post.strip()]
	calls = [json.loads(line) for line in paths["gh_calls.log"].read_text(encoding="utf-8").splitlines() if line]
	output_lines = paths["github_output"].read_text(encoding="utf-8").splitlines()
	assert result.returncode == 0 and "DONE" in result.stdout, result.stdout + result.stderr
	logs = [line for line in result.stdout.splitlines() if line.startswith("RB_JUDGE_SETTLED_CHECKS ")]
	return {"result": result, "posts": posts, "calls": calls, "output_lines": output_lines,
		"outputs": dict(line.split("=", 1) for line in output_lines if "=" in line), "logs": logs}


def _reruns(run: dict) -> list[list[str]]:
	return [call for call in run["calls"] if any(a.endswith("/rerun-failed-jobs") for a in call)]


# ---------------------------------------------------------------------------
# Behaviour
# ---------------------------------------------------------------------------


def test_pending_checks_leave_no_output_and_no_log(tmp_path: Path) -> None:
	run = _run(tmp_path, names="CI:in_progress", run_ids="700:in_progress", pending="1")
	assert run["output_lines"] == [] and run["logs"] == [] and run["calls"] == [], run


def test_settled_failure_writes_outputs_and_logs_diagnosed(tmp_path: Path) -> None:
	run = _run(tmp_path, names="lint:failure\nreview / gate:failure", run_ids="700:failure\n701:failure")
	assert run["outputs"]["judge_blocking_checks_settled"] == "true"
	assert run["outputs"]["judge_blocking_check_names"] == "lint; review / gate"
	assert run["logs"] == [f"RB_JUDGE_SETTLED_CHECKS pr=42 head={JUDGED[:7]} settled=true names=2 run=- action=diagnosed reason=settled_failure"]
	assert run["posts"] == [] and _reruns(run) == []
	assert "judge_skip_reason" not in run["outputs"]


def test_names_unavailable(tmp_path: Path) -> None:
	run = _run(tmp_path)
	assert run["outputs"] == {"judge_blocking_checks_settled": "true", "judge_blocking_check_names": ""}
	assert run["logs"][0].endswith("names=0 run=- action=diagnosed reason=names_unavailable"), run["logs"]


def test_unresolved_head_logs_and_writes_nothing(tmp_path: Path) -> None:
	run = _run(tmp_path, names="lint:failure", RB_JUDGED_HEAD_SHA="abc")
	assert run["output_lines"] == []
	assert run["logs"] == ["RB_JUDGE_SETTLED_CHECKS pr=42 head=abc settled=true names=0 run=- action=diagnosed reason=unresolved_head"]


def test_hostile_name_cannot_add_a_github_output_key(tmp_path: Path) -> None:
	names = "lint`x`\njudge_skip_reason=merged:failure\n" + "".join(f"c{i}:failure\n" for i in range(12)) + ("z" * 300) + ":failure"
	run = _run(tmp_path, names=names)
	keys = [line.split("=", 1)[0] for line in run["output_lines"]]
	assert keys == ["judge_blocking_checks_settled", "judge_blocking_check_names"], run["output_lines"]
	value = run["outputs"]["judge_blocking_check_names"]
	assert "`" not in value and len(value) <= 500
	assert value.startswith("lint x; judge_skip_reason=merged; c0"), value
	assert value.count("; ") == 9, value
	assert "names=10 " in run["logs"][0]


def test_cancelled_run_is_rerun_once_after_the_marker(tmp_path: Path) -> None:
	run = _run(tmp_path, names="lint:cancelled", run_ids="700:cancelled")
	assert len(run["posts"]) == 1
	assert run["posts"][0].endswith(f"<!-- ai:rb-judge-settled-rerun:v1 pr=42 head={JUDGED} run=700 -->")
	assert _reruns(run) == [["api", "-X", "POST", "repos/o/r/actions/runs/700/rerun-failed-jobs"]]
	assert run["logs"][-1].endswith("run=700 action=rerun_requested reason=cancelled_or_timed_out"), run["logs"]
	assert "judge_skip_reason" not in run["outputs"]


def test_timed_out_runs_share_one_request_per_run_id(tmp_path: Path) -> None:
	run = _run(tmp_path, names="a:timed_out\nb:cancelled\nc:timed_out", run_ids="700:timed_out\n700:cancelled\n701:timed_out")
	assert sorted(call[3] for call in _reruns(run)) == ["repos/o/r/actions/runs/700/rerun-failed-jobs", "repos/o/r/actions/runs/701/rerun-failed-jobs"]
	assert len(run["posts"]) == 2


def test_mixed_conclusions_do_not_rerun(tmp_path: Path) -> None:
	run = _run(tmp_path, names="a:cancelled\nb:failure", run_ids="700:cancelled\n701:failure")
	assert _reruns(run) == [] and run["posts"] == []
	assert len(run["logs"]) == 1


def test_trusted_marker_for_the_head_and_run_skips(tmp_path: Path) -> None:
	run = _run(tmp_path, names="lint:cancelled", run_ids="700:cancelled", comments=[_marker("700", author="github-actions")])
	assert _reruns(run) == [] and run["posts"] == []
	assert run["logs"][-1].endswith("run=700 action=rerun_skipped reason=already_requested"), run["logs"]


def test_marker_for_another_head_does_not_count(tmp_path: Path) -> None:
	run = _run(tmp_path, names="lint:cancelled", run_ids="700:cancelled", comments=[_marker("700", head=OTHER)])
	assert len(_reruns(run)) == 1


def test_forged_marker_is_ignored_after_the_login_check(tmp_path: Path) -> None:
	run = _run(tmp_path, names="lint:cancelled", run_ids="700:cancelled", comments=[_marker("700", author="mallory")])
	assert ["api", "user", "--jq", '.login // ""'] in run["calls"]
	assert len(_reruns(run)) == 1
	run = _run(tmp_path, names="lint:cancelled", run_ids="700:cancelled", comments=[_marker("700", author="workflow-pat-user")])
	assert _reruns(run) == []
	assert run["logs"][-1].endswith("reason=already_requested"), run["logs"]


def test_three_trusted_markers_cap_the_reruns(tmp_path: Path) -> None:
	comments = [_marker(r) for r in ("1", "2", "3")]
	run = _run(tmp_path, names="lint:cancelled", run_ids="700:cancelled", comments=comments)
	assert _reruns(run) == [] and run["posts"] == []
	assert run["logs"][-1].endswith("run=700 action=rerun_skipped reason=rerun_capped"), run["logs"]
	# Markers posted earlier in the same run count toward the cap too.
	run = _run(tmp_path, names="a:cancelled\nb:cancelled\nc:cancelled", run_ids="700:cancelled\n701:cancelled\n702:cancelled",
		comments=[_marker("1"), _marker("2")])
	assert [call[3] for call in _reruns(run)] == ["repos/o/r/actions/runs/700/rerun-failed-jobs"]
	assert run["logs"][-1].endswith("run=702 action=rerun_skipped reason=rerun_capped"), run["logs"]


def test_self_run_non_actions_and_incomplete_comments_skip(tmp_path: Path) -> None:
	run = _run(tmp_path, names="lint:cancelled", run_ids="999:cancelled")
	assert _reruns(run) == [] and run["logs"][-1].endswith("run=999 action=rerun_skipped reason=self_run")
	run = _run(tmp_path, names="a:cancelled\nb:cancelled", run_ids="700:cancelled\nnone:cancelled")
	assert _reruns(run) == [] and run["logs"][-1].endswith("run=- action=rerun_skipped reason=non_actions_check")
	run = _run(tmp_path, names="lint:cancelled", run_ids="700:cancelled", RB_JUDGE_COMMENTS_INCOMPLETE="true")
	assert _reruns(run) == [] and run["logs"][-1].endswith("run=700 action=rerun_skipped reason=comments_unreadable")
	assert run["outputs"]["judge_blocking_checks_settled"] == "true"


def test_failed_marker_post_skips_the_rerun(tmp_path: Path) -> None:
	run = _run(tmp_path, names="lint:cancelled", run_ids="700:cancelled", FAKE_POST_FAIL="1")
	assert _reruns(run) == []
	assert run["logs"][-1].endswith("run=700 action=rerun_skipped reason=post_failed")


def test_failed_rerun_warns_and_logs(tmp_path: Path) -> None:
	run = _run(tmp_path, names="lint:cancelled", run_ids="700:cancelled", FAKE_GH_RERUN_FAIL="1")
	assert len(_reruns(run)) == 1 and len(run["posts"]) == 1
	assert run["logs"][-1].endswith("run=700 action=rerun_failed reason=cancelled_or_timed_out")
	assert "::warning::" in run["result"].stdout


@pytest.mark.parametrize("value,on,warns", [("false", False, False), ("FALSE", False, False), ("", True, False),
	("True", True, False), ("maybe", False, True)])
def test_switch(tmp_path: Path, value: str, on: bool, warns: bool) -> None:
	run = _run(tmp_path, names="lint:failure", RB_JUDGE_SETTLED_CHECK_DIAGNOSTICS_ENABLED=value)
	assert bool(run["output_lines"]) is on, run
	assert ("RB_JUDGE_SETTLED_CHECK_DIAGNOSTICS_ENABLED has an unrecognised value" in run["result"].stderr) is warns


def test_switch_unset_is_on(tmp_path: Path) -> None:
	run = _run(tmp_path, names="lint:failure")
	assert run["outputs"]["judge_blocking_checks_settled"] == "true"


# ---------------------------------------------------------------------------
# Call site: only after the fallback blocking_check_runs write
# ---------------------------------------------------------------------------


def _mwf_refusal() -> str:
	text = SCRIPT.read_text(encoding="utf-8")
	start = text.index('blocking) _checks_reason="blocking_check_runs" ;;')
	return text[start:text.index('elif [ "${ENABLE_AUTO_MERGE}" = "true" ]', start)]


def test_call_is_once_directly_after_the_fallback_write() -> None:
	text = SCRIPT.read_text(encoding="utf-8")
	calls = [m.start() for m in re.finditer(r"^\s*rb_judge_settled_check_diagnostics\b(?!\(\)).*$", text, re.M)]
	assert len(calls) == 1, calls
	lines = text.splitlines()
	idx = [i for i, line in enumerate(lines) if line.strip() == CALL]
	assert len(idx) == 1
	assert lines[idx[0] - 1].strip() == FALLBACK_WRITE
	block = _mwf_refusal()
	else_branch = block[block.index('if [ -n "${_rb_mwf_red_status}" ]; then'):]
	red_branch = else_branch[:else_branch.index("              else\n")]
	assert CALL not in red_branch
	assert CALL in else_branch[else_branch.index("              else\n"):]


def test_call_is_absent_from_the_routing_and_merge_paths() -> None:
	text = SCRIPT.read_text(encoding="utf-8")
	route = text[text.index("rb_judge_route_red_checks()\n"):]
	route = route[:route.index("\n}\n")]
	assert "rb_judge_settled_check_diagnostics" not in route
	routing = _mwf_refusal()
	routing = routing[:routing.index('if [ -n "${_rb_mwf_red_status}" ]; then')]
	assert "rb_judge_settled_check_diagnostics" not in routing
	assert text.count("rb_judge_settled_check_diagnostics") == text[:text.index(END)].count("rb_judge_settled_check_diagnostics") + 1


def test_red_check_routing_is_unchanged() -> None:
	# Issue #12886: rb_judge_mwf_red_ready holds the predicate (after the wait
	# only outcome=failed; after the single read, nothing pending).
	expected = """              if [ "${_rb_mwf_red_ready}" = "true" ] && [ "$(rb_judge_red_check_switch 2>/dev/null)" = "true" ]; then
                RB_MERGE_STATUS="checks_failed"
                rb_judge_route_red_checks merge_with_followup || true
                case "${RB_MERGE_STATUS}" in
                  final_ci_repair_requested|final_ci_handover|final_ci_handover_posted|base_synced) _rb_mwf_red_status="${RB_MERGE_STATUS}" ;;
                esac
              fi
              if [ -n "${_rb_mwf_red_status}" ]; then
                echo "::warning::PR #${PR_NUMBER} has failed required check-run(s) for SHA ${RB_JUDGED_HEAD_SHA:0:7} — refusing merge_with_followup (${_rb_mwf_red_status}). Leaving linked issues in ai:review-blocked."
                echo "judge_skip_reason=${_rb_mwf_red_status}" >> "$GITHUB_OUTPUT"
              else
"""
	assert expected in _mwf_refusal()


# ---------------------------------------------------------------------------
# Workflow wiring, comment step, docs
# ---------------------------------------------------------------------------


def _step(raw: str, step_id: str) -> str:
	start = raw.rindex("      - name:", 0, raw.index(f"        id: {step_id}\n"))
	end = raw.index("\n      - name:", start + 10)
	return raw[start:end]


def test_workflow_wires_the_switch_and_the_outputs() -> None:
	raw = WORKFLOW.read_text(encoding="utf-8")
	judge = _step(raw, "rb_judge")
	assert "RB_JUDGE_SETTLED_CHECK_DIAGNOSTICS_ENABLED: ${{ vars.RB_JUDGE_SETTLED_CHECK_DIAGNOSTICS_ENABLED || 'true' }}" in judge
	comment = _step(raw, "rb_blocked_comment")
	assert "JUDGE_BLOCKING_CHECKS_SETTLED: ${{ steps.rb_judge.outputs.judge_blocking_checks_settled }}" in comment
	assert "JUDGE_BLOCKING_CHECK_NAMES: ${{ steps.rb_judge.outputs.judge_blocking_check_names }}" in comment


def _comment(tmp_path: Path, **env_overrides: str) -> str:
	bin_dir = tmp_path / f"bin{len(list(tmp_path.glob('bin*')))}"
	bin_dir.mkdir()
	(bin_dir / "gh").write_text(FAKE_GH, encoding="utf-8")
	(bin_dir / "gh").chmod(0o755)
	posts = bin_dir / "posts.txt"
	log = bin_dir / "calls.log"
	posts.write_text("", encoding="utf-8")
	support = bin_dir / "support"
	support.mkdir()
	env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", SUPPORT_SCRIPTS_DIR=str(support), PR_NUMBER="42",
		AUTOFIX_STEP_REPOSITORY="o/r", AUTOFIX_STEP_RUN_ID="1", AUTOFIX_STEP_SERVER_URL="https://github.com",
		MAX_AUTOFIX_ITERATIONS="5", JUDGE_SKIP_REASON="blocking_check_runs", GITHUB_OUTPUT=str(bin_dir / "out"),
		FAKE_GH_LOG=str(log), FAKE_POSTS=str(posts))
	for key in ("JUDGE_BLOCKING_CHECKS_SETTLED", "JUDGE_BLOCKING_CHECK_NAMES", "AUTOFIX_ITERATION", "AUTOFIX_FAILURE_HEAD_SHA"):
		env.pop(key, None)
	env.update(env_overrides)
	result = subprocess.run(["bash", str(COMMENT_STEP)], env=env, capture_output=True, text=True, timeout=60, check=False)
	assert result.returncode == 0, result.stdout + result.stderr
	bodies = [p.strip("\n") for p in posts.read_text(encoding="utf-8").split("===END===") if p.strip()]
	assert len(bodies) == 1, bodies
	return bodies[0]


def test_comment_step_names_settled_failed_checks(tmp_path: Path) -> None:
	body = _comment(tmp_path, JUDGE_BLOCKING_CHECKS_SETTLED="true", JUDGE_BLOCKING_CHECK_NAMES="lint; review` / gate\r\n")
	assert "merge gated by failed required check-runs" in body
	assert "`lint; review / gate`" in body
	assert "in-flight" not in body
	body = _comment(tmp_path, JUDGE_BLOCKING_CHECKS_SETTLED="true", JUDGE_BLOCKING_CHECK_NAMES="")
	assert "the check names could not be read; see the PR's checks" in body


def test_comment_step_keeps_the_in_flight_text_otherwise(tmp_path: Path) -> None:
	for env in ({}, {"JUDGE_BLOCKING_CHECKS_SETTLED": "false", "JUDGE_BLOCKING_CHECK_NAMES": "lint"}):
		body = _comment(tmp_path, **env)
		assert "merge gated by in-flight check-runs" in body
		assert "failed required check-runs" not in body


def test_docs_register_the_switch_and_log_prefix() -> None:
	readme = README.read_text(encoding="utf-8")
	assert "| `RB_JUDGE_SETTLED_CHECK_DIAGNOSTICS_ENABLED` | No | `true` |" in readme
	fragment = fragment_or_agents_text(AGENTS_FRAGMENT)
	assert "LOG_PREFIX.name=RB_JUDGE_SETTLED_CHECKS" in fragment
	assert documents_section(fragment, "Stable log prefixes (contractual)")


# ---------------------------------------------------------------------------
# Issue #12299: a cancelled final CI run is not a settled failure
# ---------------------------------------------------------------------------


def test_cancelled_final_ci_run_is_not_reported_as_settled(tmp_path: Path) -> None:
	run = _run(tmp_path, names="tests (1):cancelled\nlint:failure", run_ids="700:cancelled\n700:failure",
		RB_JUDGE_RED_CHECK_RUN_CANCELLED="true")
	assert run["output_lines"] == [] and run["logs"] == [] and run["calls"] == [] and run["posts"] == [], run
	# Only the red-check routing's wait path sets the flag, and it resets it on every routing.
	text = SCRIPT.read_text(encoding="utf-8")
	route = text[text.index("rb_judge_route_red_checks()\n"):]
	route = route[:route.index("\n}\n")]
	assert route.index('RB_JUDGE_RED_CHECK_RUN_CANCELLED="false"') < route.index('RB_JUDGE_RED_CHECK_RUN_CANCELLED="true"')
	assert route.index('RB_JUDGE_RED_CHECK_RUN_CANCELLED="true"') < route.index("rb_judge_red_check_scan")
	# The merge_with_followup caller still runs the diagnostics, which skip
	# themselves while the flag is true.
	diag = text[text.index("rb_judge_settled_check_diagnostics()\n"):]
	diag = diag[:diag.index("\n}\n")]
	assert '[ "${RB_JUDGE_RED_CHECK_RUN_CANCELLED:-false}" = "true" ] && return 0' in diag
	assert diag.index("RB_JUDGE_RED_CHECK_RUN_CANCELLED") < diag.index("judge_blocking_checks_settled=true")
