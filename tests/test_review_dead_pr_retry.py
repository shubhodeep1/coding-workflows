#!/usr/bin/env python3
"""Dead-review retry for PRs no pipeline issue links to (issue #10739).

A PR opened outside the pipeline whose review run died on runner
infrastructure kept ai-review/head-gate=pending forever once the single
runner-lost rerun (#10458) was used up (tele-funtoken-msg-scoring #5990,
binance-blessings #827). These tests drive:

- the poller's real open-PR GraphQL batch, _review_dead_pr_retry_decide and
  run_review_dead_pr_retry_pass with a fake `gh`, a fake dispatch helper and
  fake scripts/ci_cancelled_rerun.py / scripts/operator_step_issue.py;
- scripts/ci_cancelled_rerun.py review-dead-pr (review_dead_pr_process) and
  the classify_infra_crash keyword flags with a fake `gh api`.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agents_doc import changelog_fragment_or_text, documents_section, fragment_or_agents_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
POLLER = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
HELPER_PATH = REPO_ROOT / "scripts" / "ci_cancelled_rerun.py"
AGENTS_FRAGMENT = REPO_ROOT / "agents.d" / "10739-review-dead-pr-retry.md"
CHANGELOG_FRAGMENT = REPO_ROOT / "changelog.d" / "10739-review-dead-pr-retry.md"

SPEC = importlib.util.spec_from_file_location("ci_cancelled_rerun_dead_pr", HELPER_PATH)
assert SPEC is not None and SPEC.loader is not None
HELPER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HELPER)

LOGIN = "pipeline-bot"
HEAD_A = "a" * 40
HEAD_B = "b" * 40
GATE_RUN = 77
BATCH_START = "declare -A _STANDALONE_CLEAN_PRS=()"
BATCH_END = "for (( sidx=0; sidx<STANDALONE_COUNT; sidx++ )); do"
MARKER_TAG = "ai:dead-review-retry:v1"


def _require_jq() -> None:
	if shutil.which("jq") is None:
		raise unittest.SkipTest("jq binary not available in test environment")


def _iso(epoch: float) -> str:
	return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _bash_function(script: str, signature: str) -> str:
	start = script.index(signature)
	end = script.index("\n}\n", start) + 3
	return script[start:end]


# ---------------------------------------------------------------------------
# Poller pass
# ---------------------------------------------------------------------------

def _row(number: int, head: str = HEAD_A, cross: bool | None = False, owner: str | None = "o", draft: bool = False) -> dict:
	row = {"number": number, "headRefName": f"fix/{number}", "headRefOid": head, "baseRefName": "main", "isDraft": draft}
	if cross is not None:
		row["isCrossRepository"] = cross
	if owner is not None:
		row["headRepositoryOwner"] = {"login": owner}
	return row


def _node(number: int, comments: list[tuple[str, str]] = (), head: str = HEAD_A, labels: tuple[str, ...] = (),
		closing: tuple[tuple[int, tuple[str, ...]], ...] = (), gate_state: str | None = "PENDING",
		gate_age: float = 5 * 3600, gate_url: str | None = None, status_oid: str | None = None, draft: bool = False,
		partial: bool = False, title: str = "Fix things", gate_creator: str | None = LOGIN, body: str = "",
		closing_state: dict[int, tuple[str, str | None]] | None = None, judge: tuple[str, str] | None = None) -> dict:
	status = None
	if gate_state is not None:
		status = {"context": {"state": gate_state, "createdAt": _iso(time.time() - gate_age),
			"targetUrl": gate_url if gate_url is not None else f"https://github.com/o/r/actions/runs/{GATE_RUN}",
			"creator": {"login": gate_creator} if gate_creator is not None else None}}
	if judge is not None:
		# Issue #11960: the ai-review/judge-merge-pending status (state, creator).
		status = (status or {"context": None}) | {"judgeMerge": {"state": judge[0], "description": "judge approved merge", "creator": {"login": judge[1]}}}
	closing_state = closing_state or {}
	return {
		"number": number, "state": "OPEN", "title": title, "body": body, "headRefName": f"fix/{number}", "headRefOid": head, "isDraft": draft,
		"mergeStateStatus": "BLOCKED", "updatedAt": _iso(time.time()),
		"labels": {"nodes": [{"name": name} for name in labels]},
		"closingIssuesReferences": {"totalCount": len(closing),
			"nodes": [{"number": n, "labels": {"nodes": [{"name": x} for x in names]}}
				| ({"state": closing_state[n][0], "stateReason": closing_state[n][1]} if n in closing_state else {})
				for n, names in closing]},
		"comments": {"pageInfo": {"hasPreviousPage": partial},
			"nodes": [{"body": body, "databaseId": i + 1, "author": {"login": author}} for i, (author, body) in enumerate(comments)]},
		"commits": {"nodes": [{"commit": {"oid": status_oid or head, "status": status}}]},
	}


def _dead(head: str = HEAD_A, n: int = 1, at: float | None = None, extra: str = "") -> str:
	at_text = f" at={int(at if at is not None else time.time() - 3 * 3600)}"
	return f"Dead-review retry: dispatched.\n\n<!-- {MARKER_TAG} head={head} n={n}{at_text} run=9{extra} -->"


FAKE_HELPER = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
vals = dict(zip(args[1::2], args[2::2]))
seen = os.environ["FAKE_HELPER_SEEN"]
with open(seen, "w", encoding="utf-8") as fh:
	json.dump({"argv": args, "candidates": json.load(open(vals["--candidates"], encoding="utf-8")),
		"skip_file": os.environ.get("REVIEW_RUNNER_LOST_SKIP_PRS_FILE", ""),
		"after": os.environ.get("REVIEW_DEAD_PR_RETRY_AFTER_MINUTES", "")}, fh)
with open(vals["--out"], "w", encoding="utf-8") as fh:
	fh.write(os.environ.get("FAKE_HELPER_OUT", "[]"))
sys.exit(int(os.environ.get("FAKE_HELPER_RC", "0")))
'''

FAKE_OPERATOR_STEP = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
steps = json.load(open(args[args.index("--steps-file") + 1], encoding="utf-8"))
with open(os.environ["FAKE_OPSTEP_LOG"], "a", encoding="utf-8") as fh:
	fh.write(json.dumps({"args": args, "steps": steps}) + "\n")
with open(os.environ["EVENTS"], "a", encoding="utf-8") as fh:
	fh.write("opstep\n")
sys.exit(int(os.environ.get("FAKE_OPSTEP_RC", "0")))
'''


def _run_pass(rows: list[dict], nodes: list[dict], helper_out: object = (), helper_rc: int = 0, helper_raw: str | None = None,
		dispatch_rc: dict[int, int] | None = None, fail_label: bool = False, fail_comment: bool = False,
		fail_graphql: bool = False, dump_map: bool = False, with_helper: bool = True, opstep_rc: int = 0,
		enabled: str | None = None, with_opstep: bool = True, pre_pass: str = "", report_pass: bool = False) -> dict:
	_require_jq()
	script = POLLER.read_text(encoding="utf-8")
	batch = script[script.index(BATCH_START):script.index(BATCH_END)]
	constants = "\n".join(re.findall(r"^(?:ISSUELESS_REVIEW_RETRY_[A-Z_]+=(?:'[^'\n]*'|\"[^\"\n]*\")|REVIEW_DEAD_PR_RETRY_(?:MAX_PER_CYCLE|MAX_CANDIDATES|MAX_CLASSIFIED)=[0-9]+|REVIEW_DEAD_PR_RETRY_MARKER_TAG=\"[^\"\n]*\"|REVIEW_CLOSED_ISSUE_PR_MARKER_TAG=\"[^\"\n]*\"|REVIEW_CLOSED_ISSUE_PR_MAX_PER_CYCLE=[0-9]+)$", script, re.MULTILINE))
	functions = (_bash_function(script, "_review_dead_pr_retry_decide() {")
		+ _bash_function(script, "run_review_dead_pr_retry_pass() {"))
	if report_pass:
		functions += (_bash_function(script, "_review_closed_issue_pr_report_decide() {")
			+ _bash_function(script, "run_review_closed_issue_pr_report_pass() {"))
	dispatch_rc = dispatch_rc or {}
	with tempfile.TemporaryDirectory() as tmp:
		tmp_path = Path(tmp)
		(tmp_path / "scripts").mkdir()
		if with_helper:
			helper = tmp_path / "scripts" / "ci_cancelled_rerun.py"
			helper.write_text(FAKE_HELPER, encoding="utf-8")
		if with_opstep:
			opstep = tmp_path / "scripts" / "operator_step_issue.py"
			opstep.write_text(FAKE_OPERATOR_STEP, encoding="utf-8")
		prs_file = tmp_path / "prs.json"
		prs_file.write_text(json.dumps(rows), encoding="utf-8")
		graphql_file = tmp_path / "graphql.json"
		graphql_file.write_text(json.dumps({"data": {"repository": {f"p{n['number']}": n for n in nodes}}}), encoding="utf-8")
		events = tmp_path / "events.log"
		post_dir = tmp_path / "posts"
		post_dir.mkdir()
		seen = tmp_path / "seen.json"
		opstep_log = tmp_path / "opstep.log"
		cases = "".join(f"{n}) return {rc} ;; " for n, rc in dispatch_rc.items())
		lines = [
			"set -euo pipefail",
			"GITHUB_REPOSITORY=o/r",
			constants,
			"REVIEW_DEAD_PR_RETRY_AFTER_MINUTES=60",
			"REVIEW_DEAD_PR_MAX_RETRIES=3",
			f"REVIEW_DEAD_PR_RETRY_ENABLED={shlex.quote(enabled)}" if enabled is not None else ":",
			"STANDALONE_CONFLICT_ATTEMPTS_MARKER='<!-- ai:standalone-conflict-attempts:v1 '",
			f"STANDALONE_PRS=\"$(cat {shlex.quote(str(prs_file))})\"",
			"STANDALONE_COUNT=\"$(printf '%s' \"${STANDALONE_PRS}\" | jq 'length')\"",
			"_conflict_sweep_list_failed=false",
			"_CONFLICT_DISPATCH_TRACKER=/tmp/tracker-file",
			f"GRAPHQL_FILE={shlex.quote(str(graphql_file))}",
			f"EVENTS={shlex.quote(str(events))}",
			"export EVENTS",
			f"POST_DIR={shlex.quote(str(post_dir))}",
			"gh() {",
			f"  if [ \"${{2:-}}\" = graphql ]; then [ {1 if fail_graphql else 0} = 0 ] || return 1; cat \"${{GRAPHQL_FILE}}\"; return 0; fi",
			f"  if [ {1 if fail_label else 0} = 1 ] && [[ \"${{2:-}}\" == */labels ]]; then return 1; fi",
			f"  if [ {1 if fail_comment else 0} = 1 ] && [[ \"${{2:-}}\" == */comments ]]; then return 1; fi",
			"  local prev='' arg n",
			"  n=\"$(ls \"${POST_DIR}\" | wc -l | tr -d ' ')\"",
			"  for arg in \"$@\"; do",
			"    if [ \"${prev}\" = -f ]; then printf '%s' \"${arg}\" > \"${POST_DIR}/${n}.field\"; fi",
			"    prev=\"${arg}\"",
			"  done",
			"  printf '%s\\n' \"$2\" > \"${POST_DIR}/${n}.path\"",
			"  printf 'post %s\\n' \"$2\" >> \"${EVENTS}\"",
			"  case \"$*\" in *'--jq .id'*) printf '9001\\n' ;; esac",
			"  return 0",
			"}",
			"gh_retry() { \"$@\"; }",
			"UNBLOCK_TRUSTED_LOGIN=''",
			f"unblock_trusted_login() {{ UNBLOCK_TRUSTED_LOGIN={shlex.quote(LOGIN)}; printf '%s' \"${{UNBLOCK_TRUSTED_LOGIN}}\"; }}",
			f"_dispatch_review_for_conflicts() {{ printf 'dispatch %s %s\\n' \"$1\" \"$2\" >> \"${{EVENTS}}\"; case \"$1\" in {cases}esac; return 0; }}",
			"GITHUB_RUN_ID=4242",
			"_gh_url() { printf 'https://github.com/o/r/%s' \"$1\"; }",
			"tg_send_msg() { printf 'tg %s\\n' \"$2\" >> \"${EVENTS}\"; printf '%s\\n---\\n' \"$1\" >> \"${POST_DIR}/../tg.log\"; return 0; }",
			batch,
			functions,
		]
		if dump_map:
			lines.append('for _k in "${!_STANDALONE_ISSUELESS_RETRY_STATE[@]}"; do printf "ENTRY %s %s\\n" "${_k}" "${_STANDALONE_ISSUELESS_RETRY_STATE[${_k}]}"; done')
		if pre_pass:
			lines.append(pre_pass)
		lines.append('run_review_dead_pr_retry_pass || echo "REVIEW_DEAD_PR_RETRY pr=none head=none attempt=0 outcome=skipped reason=error rc=$?"')
		if report_pass:
			lines.append('run_review_closed_issue_pr_report_pass || echo "REVIEW_CLOSED_ISSUE_PR pr=none head=none outcome=skipped reason=error rc=$?"')
		lines.append('echo "SLICE_DONE"')
		harness = tmp_path / "harness.sh"
		harness.write_text("\n".join(lines) + "\n", encoding="utf-8")
		env = {k: v for k, v in os.environ.items() if not k.startswith(("AI_COMMENT_", "REVIEW_DEAD_PR_"))}
		env.update({
			"FAKE_HELPER_SEEN": str(seen), "FAKE_HELPER_RC": str(helper_rc), "FAKE_OPSTEP_LOG": str(opstep_log),
			"FAKE_OPSTEP_RC": str(opstep_rc),
			"FAKE_HELPER_OUT": helper_raw if helper_raw is not None else json.dumps(list(helper_out)),
			"PYTHONDONTWRITEBYTECODE": "1",
		})
		result = subprocess.run(["bash", str(harness)], capture_output=True, text=True, timeout=120, cwd=tmp, env=env)
		posts = []
		for path_file in sorted(post_dir.glob("*.path"), key=lambda p: int(p.stem)):
			field = post_dir / f"{path_file.stem}.field"
			posts.append((path_file.read_text(encoding="utf-8").strip(), field.read_text(encoding="utf-8") if field.exists() else ""))
		entries = {}
		for line in result.stdout.splitlines():
			if line.startswith("ENTRY "):
				_, num, payload = line.split(" ", 2)
				entries[int(num)] = json.loads(payload)
		assert result.returncode == 0, result.stderr
		assert "SLICE_DONE" in result.stdout, result.stderr
		return {
			"stdout": result.stdout,
			"lines": [line for line in result.stdout.splitlines() if line.startswith("REVIEW_DEAD_PR_RETRY ")],
			"report_lines": [line for line in result.stdout.splitlines() if line.startswith("REVIEW_CLOSED_ISSUE_PR ")],
			"tg": (tmp_path / "tg.log").read_text(encoding="utf-8") if (tmp_path / "tg.log").exists() else "",
			"events": events.read_text(encoding="utf-8").splitlines() if events.exists() else [],
			"posts": posts,
			"seen": json.loads(seen.read_text(encoding="utf-8")) if seen.exists() else None,
			"opsteps": [json.loads(x) for x in opstep_log.read_text(encoding="utf-8").splitlines()] if opstep_log.exists() else [],
			"entries": entries,
		}


def _out(pr: int, action: str, reason: str, head: str = HEAD_A, run: int | None = 501) -> dict:
	return {"pr": pr, "head": head, "run": run, "action": action, "reason": reason}


def test_entry_carries_gate_status_and_dead_markers_only_when_present() -> None:
	nodes = [
		_node(1, [(LOGIN, _dead(n=2, extra=" verdict=not_infra")), ("x", "hi")]),
		_node(2, status_oid=HEAD_B),
		_node(3, gate_url="https://github.com/evil/r/actions/runs/5"),
	]
	run = _run_pass([_row(1), _row(2), _row(3)], nodes, dump_map=True)
	entry = run["entries"][1]
	assert entry["gate_status"]["state"] == "PENDING" and entry["gate_status"]["run"] == str(GATE_RUN)
	assert entry["gate_status"]["creator"] == LOGIN and entry["skip_ai_title"] is False
	assert entry["comments"][0]["dead"] == {"head": HEAD_A, "n": "2", "at": entry["comments"][0]["dead"]["at"],
		"verdict": "not_infra", "capped": "", "run": "9", "void": ""}
	assert entry["comments_partial"] is False
	assert entry["comments"][1] == {"a": "x", "fail": None, "retry": None}
	# A status of another commit is not the head gate; a foreign run URL is no anchor.
	assert "gate_status" not in run["entries"][2]
	assert run["entries"][3]["gate_status"]["run"] == ""


def test_infra_dead_review_without_linked_issue_is_redispatched_marker_first() -> None:
	run = _run_pass([_row(5990)], [_node(5990)], helper_out=[_out(5990, "dispatch", "runner_lost")])
	assert run["seen"]["candidates"] == [{"pr": 5990, "head": HEAD_A, "gate_created_at": run["seen"]["candidates"][0]["gate_created_at"],
		"gate_run": GATE_RUN, "recorded_run": None, "recorded_at": None, "attempts": 0, "max_retries": 3}]
	assert run["seen"]["argv"][:3] == ["review-dead-pr", "--repo", "o/r"]
	assert run["seen"]["skip_file"] == "/tmp/tracker-file" and run["seen"]["after"] == "60"
	assert run["events"] == ["post repos/o/r/issues/5990/comments", "dispatch 5990 fix/5990"]
	path, body = run["posts"][0]
	assert re.search(rf"\n<!-- {MARKER_TAG} head={HEAD_A} n=1 at=[1-9][0-9]{{9}} run=501 -->\Z", body)
	assert run["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=5990 head={HEAD_A} attempt=1 outcome=dispatched reason=runner_lost"]


def test_review_failed_on_findings_is_recorded_not_redispatched() -> None:
	run = _run_pass([_row(7)], [_node(7)], helper_out=[_out(7, "record", "not_infra")])
	assert not any(e.startswith("dispatch") for e in run["events"])
	assert len(run["posts"]) == 1
	assert re.search(rf"<!-- {MARKER_TAG} head={HEAD_A} n=0 at=[1-9][0-9]{{9}} run=501 verdict=not_infra -->\Z", run["posts"][0][1])
	assert run["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=7 head={HEAD_A} attempt=0 outcome=skipped reason=not_infra marker=written"]
	# The recorded verdict is bound to its run: the helper is told the run and
	# skips the head while that run is still the newest (no write here).
	again = _run_pass([_row(7)], [_node(7, [(LOGIN, run["posts"][0][1])])],
		helper_out=[_out(7, "skip", "not_infra_recorded")])
	assert again["seen"]["candidates"][0]["recorded_run"] == 501 and again["posts"] == []
	# The verdict time goes along, so a later re-run attempt of that run is judged again.
	assert isinstance(again["seen"]["candidates"][0]["recorded_at"], int)
	# The steady-state skip is not logged on every tick.
	assert again["lines"] == []
	# Another pipeline re-dispatch marker for the head drops the recorded run.
	retry = f"x\n\n<!-- issueless-review-retry:v1 head={HEAD_A} support={'c' * 40} -->"
	reopened = _run_pass([_row(7)], [_node(7, [(LOGIN, run["posts"][0][1]), (LOGIN, retry)])], helper_out=[])
	assert reopened["seen"] is not None and reopened["seen"]["candidates"][0]["recorded_run"] is None


def test_cap_adds_needs_human_operator_step_and_capped_marker() -> None:
	comments = [(LOGIN, _dead(n=k)) for k in (1, 2, 3)]
	run = _run_pass([_row(827)], [_node(827, comments)], helper_out=[_out(827, "capped", "cap_reached")])
	assert run["seen"]["candidates"][0]["attempts"] == 3
	assert run["events"] == ["opstep", "post repos/o/r/issues/827/labels", "post repos/o/r/issues/827/comments"]
	assert run["posts"][0][1] == "labels[]=ai:needs-human"
	assert run["posts"][1][1].endswith(f"<!-- {MARKER_TAG} head={HEAD_A} n=3 capped=1 -->")
	(step,) = run["opsteps"]
	args = step["args"]
	assert args[0] == "upsert" and args[args.index("--key") + 1] == "dead-review-pr-827"
	assert args[args.index("--source") + 1] == f"PR #827 head {HEAD_A[:12]}"
	assert step["steps"][0]["title"] == "Review for PR #827 keeps dying on runner infrastructure"
	assert run["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=827 head={HEAD_A} attempt=3 outcome=capped reason=cap_reached marker=written"]
	# Label failure: no capped marker, so the next tick retries (the upsert is keyed).
	failed = _run_pass([_row(827)], [_node(827, comments)], helper_out=[_out(827, "capped", "cap_reached")], fail_label=True)
	assert failed["events"] == ["opstep"]
	assert failed["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=827 head={HEAD_A} attempt=3 outcome=capped reason=label_failed"]
	# Operator-step failure: neither label nor marker, so the next tick retries the step.
	step_failed = _run_pass([_row(827)], [_node(827, comments)], helper_out=[_out(827, "capped", "cap_reached")], opstep_rc=2)
	assert step_failed["events"] == ["opstep"] and step_failed["posts"] == []
	assert step_failed["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=827 head={HEAD_A} attempt=3 outcome=capped reason=operator_step_failed rc=2"]
	# Exit 3: the entry was posted (only the tracker re-check failed).
	posted = _run_pass([_row(827)], [_node(827, comments)], helper_out=[_out(827, "capped", "cap_reached")], opstep_rc=3)
	assert posted["lines"][-1].endswith("outcome=capped reason=cap_reached marker=written")
	# Missing operator-step helper: label-only escalation, and the comment says so.
	no_helper = _run_pass([_row(827)], [_node(827, comments)], helper_out=[_out(827, "capped", "cap_reached")], with_opstep=False)
	assert no_helper["events"] == ["post repos/o/r/issues/827/labels", "post repos/o/r/issues/827/comments"]
	assert "no operator step could be written" in no_helper["posts"][1][1]
	assert "an operator step was written" not in no_helper["posts"][1][1]
	# A gate older than the helper's window with no visible run proves nothing
	# (a finished review also leaves it pending): no write, no log line.
	old = _run_pass([_row(827)], [_node(827)], helper_out=[_out(827, "skip", "outside_window", run=None)])
	assert old["events"] == [] and old["posts"] == [] and old["lines"] == []
	# Once capped, the head is skipped (the label also excludes it).
	done = _run_pass([_row(827)], [_node(827, comments + [(LOGIN, run["posts"][1][1])])])
	assert done["seen"] is None and done["lines"][0].endswith("reason=already_capped")


def test_changed_head_resets_the_count() -> None:
	comments = [(LOGIN, _dead(head=HEAD_B, n=k)) for k in (1, 2, 3)] + [(LOGIN, _dead(head=HEAD_B, n=3, extra=" capped=1"))]
	run = _run_pass([_row(5961)], [_node(5961, comments)], helper_out=[_out(5961, "dispatch", "memory_limit")])
	assert run["seen"]["candidates"][0]["attempts"] == 0
	assert run["events"][-1] == "dispatch 5961 fix/5961"
	assert run["lines"][-1].endswith("attempt=1 outcome=dispatched reason=memory_limit")


def test_untrusted_markers_do_not_count() -> None:
	comments = [("someone", _dead(n=3, extra=" capped=1")), ("someone", _dead(n=9))]
	run = _run_pass([_row(4)], [_node(4, comments)], helper_out=[])
	assert run["seen"]["candidates"][0]["attempts"] == 0


def test_failed_reads_fail_open_without_writes() -> None:
	for kwargs in ({"helper_rc": 3}, {"helper_raw": "not json"}, {"helper_raw": "{}"}):
		run = _run_pass([_row(1)], [_node(1)], **kwargs)
		assert run["events"] == [], kwargs
		assert run["lines"][-1].startswith("REVIEW_DEAD_PR_RETRY pr=none head=none attempt=0 outcome=skipped reason=helper_error"), kwargs
	prefetch = _run_pass([_row(1)], [_node(1)], fail_graphql=True)
	assert prefetch["events"] == [] and prefetch["seen"] is None
	assert prefetch["lines"] == ["REVIEW_DEAD_PR_RETRY pr=none head=none attempt=0 outcome=skipped reason=prefetch_unavailable"]
	missing = _run_pass([_row(1)], [_node(1)], with_helper=False)
	assert missing["events"] == []
	assert missing["lines"] == ["REVIEW_DEAD_PR_RETRY pr=none head=none attempt=0 outcome=skipped reason=helper_missing"]
	marker = _run_pass([_row(1)], [_node(1)], helper_out=[_out(1, "dispatch", "runner_lost")], fail_comment=True)
	assert not any(e.startswith("dispatch") for e in marker["events"])
	assert marker["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=1 head={HEAD_A} attempt=1 outcome=skipped reason=marker_write_failed"]


def test_local_filters_skip_without_helper_call() -> None:
	rows = [_row(1), _row(2, cross=True), _row(3), _row(4), _row(5), _row(6), _row(7), _row(8, owner="other")]
	nodes = [
		_node(1, closing=((9, ("ai:done",)),)),
		_node(2),
		_node(3, draft=True),
		_node(4, labels=("ai:needs-human",)),
		_node(5, gate_age=600),
		_node(6, gate_state="SUCCESS"),
		_node(7, gate_state=None),
		_node(8),
	]
	run = _run_pass(rows, nodes)
	assert run["seen"] is None and run["events"] == []
	reasons = {int(re.search(r"pr=([0-9]+)", line)[1]): re.search(r"reason=(\S+)", line)[1] for line in run["lines"]}
	assert reasons == {1: "linked_pipeline_issue", 2: "fork_or_unknown_head", 3: "draft", 4: "excluded_label", 8: "fork_or_unknown_head"}
	# A linked issue that is not on the stall ladder does not block the pass.
	unlinked = _run_pass([_row(1)], [_node(1, closing=((9, ("bug",)),))], helper_out=[])
	assert unlinked["seen"]["candidates"][0]["pr"] == 1
	# A recent dispatch marker makes the head too recent (silent).
	recent = _run_pass([_row(1)], [_node(1, [(LOGIN, _dead(n=1, at=time.time() - 60))])])
	assert recent["seen"] is None and recent["lines"] == []


def test_cycle_cap_and_foreign_helper_output() -> None:
	rows = [_row(n) for n in range(1, 8)]
	nodes = [_node(n) for n in range(1, 8)]
	run = _run_pass(rows, nodes, helper_out=[_out(n, "dispatch", "runner_lost") for n in range(1, 8)])
	assert sum(e.startswith("dispatch") for e in run["events"]) == 5
	assert sum("reason=cycle_cap" in line for line in run["lines"]) == 2
	forged = _run_pass([_row(1), _row(2)], [_node(1), _node(2)], helper_out=[
		_out(3, "dispatch", "runner_lost"), _out(1, "dispatch", "runner_lost", head=HEAD_B),
		_out(2, "dispatch", "runner_lost; rm"), {"pr": "2", "head": HEAD_A, "action": "dispatch", "reason": "x"}])
	# Nothing is written; an item for a sent PR with no run id is only logged.
	assert forged["events"] == []
	assert forged["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=2 head={HEAD_A} attempt=0 outcome=skipped reason=invalid_helper_output"]


def test_dispatch_outcomes() -> None:
	run = _run_pass([_row(1), _row(2)], [_node(1), _node(2)], helper_out=[_out(1, "dispatch", "runner_lost"), _out(2, "dispatch", "runner_lost")],
		dispatch_rc={1: 2, 2: 1})
	assert run["lines"][0].endswith("attempt=1 outcome=skipped reason=in_flight void=written")
	assert run["lines"][1].endswith("attempt=1 outcome=skipped reason=dispatch_failed void=written")
	# The attempt marker is edited (no new comment) to carry void=1.
	voids = [body for path, body in run["posts"] if path == "repos/o/r/issues/comments/9001"]
	assert len(voids) == 2 and all(re.search(r" void=1 -->\Z", body) for body in voids)


def test_voided_markers_and_partial_comments_and_switch() -> None:
	# A voided attempt is not counted.
	run = _run_pass([_row(1)], [_node(1, [(LOGIN, _dead(n=1, extra=" void=1"))])], helper_out=[])
	assert run["seen"]["candidates"][0]["attempts"] == 0
	# A partial comment list with no visible marker is sent one below the cap:
	# the first proven infrastructure death gets one (final) re-dispatch, whose
	# marker (n = the cap) is then the newest comment, so the count stays bounded.
	partial = _run_pass([_row(1)], [_node(1, partial=True)], helper_out=[_out(1, "dispatch", "runner_lost")])
	assert partial["seen"]["candidates"][0]["attempts"] == 2
	assert partial["events"] == ["post repos/o/r/issues/1/comments", "dispatch 1 fix/1"]
	assert re.search(rf"<!-- {MARKER_TAG} head={HEAD_A} n=3 at=[1-9][0-9]{{9}} run=501 -->\Z", partial["posts"][0][1])
	assert partial["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=1 head={HEAD_A} attempt=3 outcome=dispatched reason=runner_lost"]
	# An escalation of such a head names the truncated list.
	capped = _run_pass([_row(1)], [_node(1, partial=True)], helper_out=[_out(1, "capped", "cap_reached")])
	assert capped["events"] == ["opstep", "post repos/o/r/issues/1/labels", "post repos/o/r/issues/1/comments"]
	assert capped["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=1 head={HEAD_A} attempt=2 outcome=capped reason=comments_truncated marker=written"]
	# The kill switch writes and reads nothing.
	off = _run_pass([_row(1)], [_node(1)], helper_out=[_out(1, "dispatch", "runner_lost")], enabled="FALSE")
	assert off["seen"] is None and off["events"] == []
	assert off["lines"] == ["REVIEW_DEAD_PR_RETRY pr=none head=none attempt=0 outcome=skipped reason=disabled"]


def test_pass_wiring_and_alias_field() -> None:
	script = POLLER.read_text(encoding="utf-8")
	alias_line = next(line for line in script.splitlines() if 'p${_standalone_num}: pullRequest(number: ${_standalone_num})' in line)
	assert ('commits(last: 1) { nodes { commit { oid status { context(name: \\"ai-review/head-gate\\") { state createdAt targetUrl creator { login } } '
		'judgeMerge: context(name: \\"ai-review/judge-merge-pending\\") { state description creator { login } } } } } } }') in alias_line
	# Issue #11960: both aliases of a PR request the closing issues' state (identical selections).
	closing = "closingIssuesReferences(first: 10) { totalCount nodes { number state stateReason labels(first: 30) { nodes { name } } } }"
	assert sum(closing in line for line in script.splitlines() if 'p${_standalone_num}: pullRequest(number: ${_standalone_num})' in line) == 2
	assert "{ number state title headRefName headRefOid isDraft" in alias_line
	gate_lib = (REPO_ROOT / "scripts" / "review_head_gate.sh").read_text(encoding="utf-8")
	assert 'REVIEW_HEAD_GATE_CONTEXT="ai-review/head-gate"' in gate_lib
	requeue = script.index('\nrun_review_gate_rate_limit_requeue_pass || echo "REVIEW_GATE_RATE_LIMIT_REQUEUE outcome=skipped reason=error rc=$?"\n')
	call = script.index('\nrun_review_dead_pr_retry_pass || echo "REVIEW_DEAD_PR_RETRY pr=none head=none attempt=0 outcome=skipped reason=error rc=$?"\n')
	restore = script.rindex("\n_standalone_sweep_alert_level_restore")
	assert requeue < call < restore
	assert script.count("\nrun_review_dead_pr_retry_pass ") == 1
	report = script.index('\nrun_review_closed_issue_pr_report_pass || echo "REVIEW_CLOSED_ISSUE_PR pr=none head=none outcome=skipped reason=error rc=$?"\n')
	assert call < report < restore
	assert script.count("\nrun_review_closed_issue_pr_report_pass ") == 1
	report_body = _bash_function(script, "run_review_closed_issue_pr_report_pass() {")
	for line in re.findall(r'echo "(REVIEW_CLOSED_ISSUE_PR [^"]*)"', report_body):
		assert re.match(r"REVIEW_CLOSED_ISSUE_PR (pr=none head=none|\$\{log_line\}) outcome=(reported|already_reported|skipped|\$\{decision\}) reason=", line), line
	assert 'log_line="pr=${pr} head=${head} issues=${issues}"' in report_body
	# The report never merges, relabels, reopens or closes.
	for forbidden in ("/merge", "/labels", "state=closed", "state=open", "gh pr merge", "gh issue"):
		assert forbidden not in report_body, forbidden
	body = _bash_function(script, "run_review_dead_pr_retry_pass() {")
	assert '_dispatch_review_for_conflicts "${pr}" "${head_ref}"' in body
	assert "retrigger_review" not in body
	assert "timeout 300 python3 scripts/ci_cancelled_rerun.py review-dead-pr" in body
	for line in re.findall(r'echo "(REVIEW_DEAD_PR_RETRY [^"]*)"', body):
		assert re.match(r"REVIEW_DEAD_PR_RETRY pr=\S+ head=\S+ attempt=\S+ outcome=(dispatched|capped|skipped) reason=", line), line
	assert re.search(r'^REVIEW_DEAD_PR_RETRY_AFTER_MINUTES="\$\{REVIEW_DEAD_PR_RETRY_AFTER_MINUTES:-60\}"$', script, re.MULTILINE)
	assert re.search(r'^REVIEW_DEAD_PR_MAX_RETRIES="\$\{REVIEW_DEAD_PR_MAX_RETRIES:-3\}"$', script, re.MULTILINE)
	assert re.search(r"^REVIEW_DEAD_PR_RETRY_MAX_PER_CYCLE=5$", script, re.MULTILINE)
	cap = re.search(r"^REVIEW_DEAD_PR_RETRY_MAX_CANDIDATES=([0-9]+)$", script, re.MULTILINE)
	assert cap and int(cap[1]) == HELPER.REVIEW_DEAD_PR_MAX_CANDIDATES
	classified = re.search(r"^REVIEW_DEAD_PR_RETRY_MAX_CLASSIFIED=([0-9]+)$", script, re.MULTILINE)
	assert classified and int(classified[1]) == HELPER.MAX_FAILURE_CLASSIFICATIONS_PER_TICK


def test_fragments() -> None:
	# Fold-aware: a release fold deletes the fragments after writing them into
	# agents.md / CHANGELOG.md, so read through the shared helpers.
	agents = fragment_or_agents_text(AGENTS_FRAGMENT)
	assert documents_section(agents, "Workflow architecture")
	assert documents_section(agents, "Stable log prefixes (contractual)")
	assert "- `REVIEW_DEAD_PR_RETRY`" in agents
	assert "\nLOG_PREFIX.name=REVIEW_DEAD_PR_RETRY\n" in agents + "\n"
	changelog = changelog_fragment_or_text(CHANGELOG_FRAGMENT)
	if CHANGELOG_FRAGMENT.is_file():
		assert changelog.startswith("<!-- changelog: added -->")
	assert "Refs #10739." in changelog


# ---------------------------------------------------------------------------
# Helper: review-dead-pr
# ---------------------------------------------------------------------------

REPO = "o/r"
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
SHUTDOWN = "The runner has received a shutdown signal. This can happen when the runner service is stopped, or a manually started runner is canceled."


def _ts(delta_hours: float) -> str:
	return (NOW - timedelta(hours=delta_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def review_run(run_id: int, pr: int, head: str = HEAD_A, conclusion: str | None = "failure", status: str = "completed",
		created_hours: float = 50, updated_hours: float = 49, event: str = "pull_request", attempt: int = 1) -> dict:
	run = {"id": run_id, "status": status, "conclusion": conclusion, "event": event, "head_sha": head if event == "pull_request" else "c" * 40,
		"head_branch": f"fix/{pr}" if event == "pull_request" else "main", "run_attempt": attempt,
		"created_at": _ts(created_hours), "updated_at": _ts(updated_hours)}
	if event == "pull_request":
		run["pull_requests"] = [{"number": pr, "head": {"sha": head}}]
		run["display_title"] = "some title"
	else:
		run["pull_requests"] = []
		run["display_title"] = f"AI Review [pr:{pr}]"
	return run


def job(job_id: int, conclusion: str = "failure", steps: list | None = None) -> dict:
	return {"id": job_id, "name": "review", "status": "completed", "conclusion": conclusion,
		"check_run_url": f"https://api.github.com/repos/{REPO}/check-runs/{job_id}", "steps": steps if steps is not None else []}


def note(message: str) -> dict:
	return {"message": message, "annotation_level": "failure"}


class FakeGh:
	def __init__(self, runs=(), jobs=None, annotations=None, total=None, listing_error=False, log_missing=False):
		self.log_missing = log_missing
		self.runs = list(runs)
		self.jobs = jobs or {}
		self.annotations = annotations or {}
		self.total = total
		self.listing_error = listing_error
		self.calls = []

	@staticmethod
	def answer(argv, stdout="", returncode=0, stderr=""):
		return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr=stderr)

	def __call__(self, argv, **_kwargs):
		self.calls.append(list(argv))
		endpoint = next(part for part in argv if part.startswith("repos/"))
		listing = re.fullmatch(rf"repos/{REPO}/actions/workflows/([^/]+)/runs", endpoint)
		if listing:
			if listing[1] != "ai-review.yml":
				return self.answer(argv, returncode=1, stderr="gh: Not Found (HTTP 404)")
			if self.listing_error:
				return self.answer(argv, returncode=1, stderr="gh: Server Error (HTTP 502)")
			page = int(next(part[len("page="):] for part in argv if part.startswith("page=")))
			return self.answer(argv, json.dumps({"total_count": self.total if self.total is not None else len(self.runs),
				"workflow_runs": self.runs[(page - 1) * 100: page * 100]}))
		jobs = re.fullmatch(rf"repos/{REPO}/actions/runs/([0-9]+)/attempts/([0-9]+)/jobs", endpoint)
		if jobs:
			items = self.jobs.get(int(jobs[1]), [job(int(jobs[1]) * 10)])
			return self.answer(argv, json.dumps({"total_count": len(items), "jobs": items}))
		notes = re.fullmatch(rf"repos/{REPO}/check-runs/([0-9]+)/annotations", endpoint)
		if notes:
			return self.answer(argv, json.dumps(self.annotations.get(int(notes[1]), [note(SHUTDOWN), note("The operation was canceled.")])))
		if re.fullmatch(rf"repos/{REPO}/actions/jobs/[0-9]+/logs", endpoint):
			if self.log_missing:
				return subprocess.CompletedProcess(argv, 1, stdout=None, stderr=b"gh: Not Found (HTTP 404)")
			# A panel exit reads the job log; this one has no memory-cap line.
			_kwargs["stdout"].write(b"2026-12-01T10:00:00Z All reviewers failed.\n")
			return subprocess.CompletedProcess(argv, 0, stdout=None, stderr=b"")
		raise AssertionError(f"unexpected call {argv}")

	def writes(self):
		return [call for call in self.calls if "POST" in call or "PATCH" in call]


def candidate(pr: int, head: str = HEAD_A, attempts: int = 0, max_retries: int = 3, gate_run: int | None = None,
		gate_hours: float = 50.5, recorded_run: int | None = None, recorded_at: int | None = None) -> dict:
	return {"pr": pr, "head": head, "gate_created_at": _ts(gate_hours), "gate_run": gate_run,
		"recorded_run": recorded_run, "recorded_at": recorded_at, "attempts": attempts, "max_retries": max_retries}


def process(fake: FakeGh, candidates: list, env: dict | None = None) -> list[dict]:
	environment = {"REVIEW_RUNNER_LOST_SKIP_PRS_FILE": "", "REVIEW_RUNNER_LOST_DEFAULT_BRANCH": "main",
		"REVIEW_DEAD_PR_RETRY_AFTER_MINUTES": "60"}
	environment.update(env or {})
	with mock.patch.object(HELPER.subprocess, "run", side_effect=fake), mock.patch.dict(os.environ, environment):
		return HELPER.review_dead_pr_process(REPO, candidates, now=NOW)


def _single(results: list[dict]) -> tuple[str, str]:
	(item,) = results
	return item["action"], item["reason"]


def test_helper_runner_lost_and_memory_limit_dispatch() -> None:
	fake = FakeGh([review_run(11, 5990)])
	results = process(fake, [candidate(5990, gate_run=11)])
	assert results == [{"pr": 5990, "head": HEAD_A, "run": 11, "action": "dispatch", "reason": "runner_lost"}]
	assert fake.writes() == []
	fake = FakeGh([review_run(12, 1)], annotations={120: [note("reviewer failure_class=memory_limit"), note("Process completed with exit code 137.")]})
	assert _single(process(fake, [candidate(1)])) == ("dispatch", "memory_limit")


def test_helper_findings_failure_is_not_infra() -> None:
	fake = FakeGh([review_run(13, 1)], annotations={130: [note("Process completed with exit code 1.")]})
	assert _single(process(fake, [candidate(1)])) == ("record", "not_infra")
	# A newest run that succeeded is a finished review, not a dead one: no write.
	fake = FakeGh([review_run(13, 1), review_run(14, 1, conclusion="success", created_hours=40, updated_hours=39)])
	assert _single(process(fake, [candidate(1)])) == ("skip", "review_finished")
	# A skipped run is ignored; the older dead run is the newest relevant one.
	fake = FakeGh([review_run(13, 1), review_run(14, 1, conclusion="skipped", created_hours=40, updated_hours=39)])
	assert process(fake, [candidate(1)])[0]["run"] == 13


def test_helper_in_flight_too_recent_and_no_run() -> None:
	fake = FakeGh([review_run(13, 1, status="in_progress", conclusion=None)])
	assert _single(process(fake, [candidate(1)])) == ("skip", "in_flight")
	fake = FakeGh([review_run(13, 1, updated_hours=0.5)])
	assert _single(process(fake, [candidate(1)])) == ("skip", "too_recent")
	fake = FakeGh([review_run(13, 1, head=HEAD_B)])
	assert _single(process(fake, [candidate(1)])) == ("skip", "no_failed_review_run")
	# A gate older than the listing window with no visible run proves nothing
	# (a review that finished normally also leaves the gate pending): it is
	# skipped quietly (outside_window) and nothing is written.
	fake = FakeGh([])
	assert _single(process(fake, [candidate(1, gate_hours=200)])) == ("skip", "outside_window")
	# Even with earlier dispatches on the head: a later review may have finished normally.
	assert _single(process(FakeGh([]), [candidate(1, gate_hours=200, attempts=2)])) == ("skip", "outside_window")
	listing = next(call for call in fake.calls if "ai-review.yml" in " ".join(call))
	assert f"created=>={(NOW - timedelta(hours=168)).strftime('%Y-%m-%dT%H:%M:%SZ')}" in listing
	# A dispatched run created after the gate counts for the head.
	fake = FakeGh([review_run(13, 1), review_run(15, 1, event="workflow_dispatch", created_hours=30, updated_hours=29)])
	assert process(fake, [candidate(1)])[0]["run"] == 15


def test_helper_listing_truncated_and_unavailable() -> None:
	others = [review_run(1000 + i, 99, created_hours=1 + i / 1000) for i in range(1000)]
	fake = FakeGh(others, total=5000)
	assert _single(process(fake, [candidate(1)])) == ("skip", "listing_truncated")
	fake = FakeGh(listing_error=True)
	assert _single(process(fake, [candidate(1)])) == ("skip", "listing_unavailable")
	# A visible run that is the oldest one a truncated listing returned may hide
	# a newer run: no decision.
	fake = FakeGh(others[:999] + [review_run(13, 1)], total=5000)
	assert _single(process(fake, [candidate(1)])) == ("skip", "listing_truncated")
	# Candidates beyond the helper's cap still get a decision.
	results = process(FakeGh(listing_error=True), [candidate(n) for n in range(1, 22)])
	assert [r["reason"] for r in results].count("candidate_cap") == 1 and results[0]["pr"] == 21


def test_helper_recorded_verdict_is_bound_to_its_run() -> None:
	fake = FakeGh([review_run(13, 1)])
	assert _single(process(fake, [candidate(1, recorded_run=13)])) == ("skip", "not_infra_recorded")
	assert not any("/jobs" in " ".join(call) for call in fake.calls)
	# A newer run on the same head is judged again.
	fake = FakeGh([review_run(12, 1, created_hours=60, updated_hours=59), review_run(13, 1)])
	assert _single(process(fake, [candidate(1, recorded_run=12)])) == ("dispatch", "runner_lost")
	# Same run, verdict written after it ended: still skipped.
	fake = FakeGh([review_run(13, 1)])
	after_end = int((NOW - timedelta(hours=48)).timestamp())
	assert _single(process(fake, [candidate(1, recorded_run=13, recorded_at=after_end)])) == ("skip", "not_infra_recorded")
	# A re-run attempt keeps the run id but ends after the verdict: judged again.
	fake = FakeGh([review_run(13, 1, attempt=2)])
	before_end = int((NOW - timedelta(hours=50)).timestamp())
	assert _single(process(fake, [candidate(1, recorded_run=13, recorded_at=before_end)])) == ("dispatch", "runner_lost")


def test_helper_dispatched_this_tick(tmp_path: Path) -> None:
	tracker = tmp_path / "tracker"
	tracker.write_text("rb-judge:4\n1\n", encoding="utf-8")
	fake = FakeGh([review_run(13, 1)])
	assert _single(process(fake, [candidate(1)], env={"REVIEW_RUNNER_LOST_SKIP_PRS_FILE": str(tracker)})) == ("skip", "dispatched_this_tick")


def test_helper_cancelled_run_with_shutdown_jobs_dispatches() -> None:
	fake = FakeGh([review_run(16, 1, conclusion="cancelled")], jobs={16: [job(160, conclusion="cancelled")]})
	assert _single(process(fake, [candidate(1)])) == ("dispatch", "runner_lost")
	manual = FakeGh([review_run(16, 1, conclusion="cancelled")], jobs={16: [job(160, conclusion="cancelled")]},
		annotations={160: [note("The run was canceled by @someone.")]})
	assert _single(process(manual, [candidate(1)])) == ("record", "not_infra")


def test_helper_cap_and_classification_limit() -> None:
	fake = FakeGh([review_run(11, 1)])
	assert _single(process(fake, [candidate(1, attempts=3, max_retries=3)])) == ("capped", "cap_reached")
	runs = [review_run(20 + n, n) for n in range(1, 8)]
	fake = FakeGh(runs)
	results = process(fake, [candidate(n) for n in range(1, 8)])
	assert [r["action"] for r in results].count("dispatch") == 5
	assert [r["reason"] for r in results].count("tick_cap") == 2
	assert sum(1 for call in fake.calls if call[-1].endswith("/jobs") or any("/jobs" in p for p in call)) == 5


def test_helper_invalid_candidates() -> None:
	fake = FakeGh([review_run(11, 1)])
	results = process(fake, [{"pr": 2, "head": "zz"}, candidate(1, head=HEAD_A.upper()), "x"])
	assert [r["reason"] for r in results] == ["invalid_candidate"] * 3
	assert results[0]["pr"] == 2 and fake.calls == []


def test_helper_cli_writes_out_file(tmp_path: Path) -> None:
	cands = tmp_path / "c.json"
	out = tmp_path / "o.json"
	cands.write_text(json.dumps([candidate(1)]), encoding="utf-8")
	fake = FakeGh(listing_error=True)
	with mock.patch.object(HELPER.subprocess, "run", side_effect=fake), \
			mock.patch.dict(os.environ, {"REVIEW_RUNNER_LOST_SKIP_PRS_FILE": "", "REVIEW_RUNNER_LOST_DEFAULT_BRANCH": "main"}):
		assert HELPER.review_dead_pr_cli(["--repo", REPO, "--candidates", str(cands), "--out", str(out)]) == 0
	assert json.loads(out.read_text(encoding="utf-8"))[0]["reason"] == "listing_unavailable"
	stdout = io.StringIO()
	with contextlib.redirect_stdout(stdout):
		assert HELPER.review_dead_pr_cli(["--repo", "bad repo", "--candidates", str(cands), "--out", str(out)]) == 0
	assert json.loads(out.read_text(encoding="utf-8")) == [] and stdout.getvalue() == ""


def test_classify_infra_crash_defaults_unchanged_and_new_classes() -> None:
	cancelled = FakeGh(jobs={5: [job(50, conclusion="cancelled")]})
	with mock.patch.object(HELPER.subprocess, "run", side_effect=cancelled):
		assert HELPER.classify_infra_crash(REPO, 5) == "clean"
		assert HELPER.classify_infra_crash(REPO, 5, include_cancelled_jobs=True) == "runner_lost"
	checkout_steps = [{"name": "Set up job", "conclusion": "success"}, {"name": "Checkout repository", "conclusion": "failure"},
		{"name": "Run review", "conclusion": "skipped"}, {"name": "Complete job", "conclusion": "success"}]
	fetch = FakeGh(jobs={6: [job(60, steps=checkout_steps)]},
		annotations={60: [note("RPC failed; HTTP 408 curl 22 The requested URL returned error: 408"), note("The process '/usr/bin/git' failed with exit code 128")]})
	with mock.patch.object(HELPER.subprocess, "run", side_effect=fetch):
		assert HELPER.classify_infra_crash(REPO, 6) == "genuine"
		assert HELPER.classify_infra_crash(REPO, 6, job_infra_classes=True) == "checkout_fetch"
	resolve = FakeGh(jobs={7: [job(70, steps=[])]},
		annotations={70: [note("Unable to resolve action `actions/checkout@v4`, unable to find version `v4`")]})
	with mock.patch.object(HELPER.subprocess, "run", side_effect=resolve):
		assert HELPER.classify_infra_crash(REPO, 7) == "genuine"
		assert HELPER.classify_infra_crash(REPO, 7, job_infra_classes=True) == "action_resolution"


def test_owner_hold_and_untrusted_gate_creator_skip() -> None:
	held = _run_pass([_row(1)], [_node(1, title="[skip ai] wip")], helper_out=[_out(1, "dispatch", "runner_lost")])
	assert held["seen"] is None and held["events"] == []
	assert held["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=1 head={HEAD_A} attempt=0 outcome=skipped reason=owner_hold"]
	# A pending gate another identity posted is no gate: no candidate, no write.
	foreign = _run_pass([_row(1), _row(2)], [_node(1, gate_creator="someone"), _node(2, gate_creator=None)],
		helper_out=[_out(1, "dispatch", "runner_lost")])
	assert foreign["seen"] is None and foreign["events"] == [] and foreign["lines"] == []
	# The creator is compared case-insensitively.
	upper = _run_pass([_row(1)], [_node(1, gate_creator=LOGIN.upper())], helper_out=[])
	assert upper["seen"]["candidates"][0]["pr"] == 1


def test_partial_comments_with_visible_marker_keep_their_retries() -> None:
	run = _run_pass([_row(1)], [_node(1, [(LOGIN, _dead(n=1))], partial=True)], helper_out=[_out(1, "dispatch", "runner_lost")])
	assert run["seen"]["candidates"][0]["attempts"] == 1
	assert run["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=1 head={HEAD_A} attempt=2 outcome=dispatched reason=runner_lost"]


def test_head_moved_by_conflict_sweep_is_skipped() -> None:
	run = _run_pass([_row(1)], [_node(1)], helper_out=[_out(1, "dispatch", "runner_lost")],
		pre_pass='_STANDALONE_DEAD_REVIEW_HEAD_MOVED[1]=1')
	assert run["seen"] is None and run["events"] == []
	assert run["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=1 head={HEAD_A} attempt=0 outcome=skipped reason=head_moved"]


def test_escalations_share_the_per_tick_budget() -> None:
	rows = [_row(n) for n in range(1, 8)]
	nodes = [_node(n, [(LOGIN, _dead(n=k)) for k in (1, 2, 3)]) for n in range(1, 8)]
	run = _run_pass(rows, nodes, helper_out=[_out(n, "capped", "cap_reached") for n in range(1, 8)])
	assert len(run["opsteps"]) == 5
	assert sum("reason=cycle_cap" in line for line in run["lines"]) == 2
	mixed = _run_pass(rows, nodes, helper_out=[_out(1, "capped", "cap_reached")] + [_out(n, "dispatch", "runner_lost") for n in range(2, 8)])
	assert len(mixed["opsteps"]) == 1 and sum(e.startswith("dispatch") for e in mixed["events"]) == 4


def test_helper_expired_job_log_is_escalated_once_not_recorded() -> None:
	signal = {120: [note("Process completed with exit code 137.")]}
	# A missing log is no proof either way and no later tick can judge it: the
	# head is escalated once (never re-dispatched, never recorded as not_infra).
	fake = FakeGh([review_run(12, 1)], annotations=signal, log_missing=True)
	assert _single(process(fake, [candidate(1)])) == ("capped", "log_expired")
	# Other callers keep the old meaning of a missing log.
	gone = FakeGh(jobs={12: [job(120)]}, annotations=signal, log_missing=True)
	with mock.patch.object(HELPER.subprocess, "run", side_effect=gone):
		assert HELPER.classify_infra_crash(REPO, 12, read_logs=True) == "genuine"
		assert HELPER.classify_infra_crash(REPO, 12, read_logs=True, missing_log_unverified=True) == "log_missing"


def test_expired_log_escalation_wording_and_terminal_marker() -> None:
	run = _run_pass([_row(820)], [_node(820)], helper_out=[_out(820, "capped", "log_expired")])
	assert run["events"] == ["opstep", "post repos/o/r/issues/820/labels", "post repos/o/r/issues/820/comments"]
	assert run["opsteps"][0]["steps"][0]["title"] == "Review for PR #820 died and its job log has expired"
	assert "job log has expired" in run["posts"][1][1]
	assert run["posts"][1][1].endswith(f"<!-- {MARKER_TAG} head={HEAD_A} n=0 capped=1 -->")
	assert run["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=820 head={HEAD_A} attempt=0 outcome=capped reason=log_expired marker=written"]


def test_failed_escalation_writes_do_not_use_the_tick_budget() -> None:
	rows = [_row(n) for n in range(1, 8)]
	nodes = [_node(n, [(LOGIN, _dead(n=k)) for k in (1, 2, 3)]) for n in range(1, 8)]
	run = _run_pass(rows, nodes, helper_out=[_out(n, "capped", "cap_reached") for n in range(1, 8)], fail_label=True)
	assert len(run["opsteps"]) == 7
	assert not any("reason=cycle_cap" in line for line in run["lines"])
	assert sum("reason=label_failed" in line for line in run["lines"]) == 7


def test_body_skip_ai_line_is_an_owner_hold() -> None:
	held = _run_pass([_row(1)], [_node(1, body="Some text\n[skip ai]\nmore")], helper_out=[_out(1, "dispatch", "runner_lost")])
	assert held["seen"] is None and held["events"] == []
	assert held["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=1 head={HEAD_A} attempt=0 outcome=skipped reason=owner_hold"]
	# A marker inside a code fence, or inline in prose, is no hold.
	for body in ("```\n[skip ai]\n```", "see [skip ai] here"):
		free = _run_pass([_row(1)], [_node(1, body=body)], helper_out=[])
		assert free["seen"]["candidates"][0]["pr"] == 1, body


def test_dead_review_comments_do_not_hide_the_issueless_failure_marker() -> None:
	_require_jq()
	script = POLLER.read_text(encoding="utf-8")
	constants = "\n".join(re.findall(r"^ISSUELESS_REVIEW_RETRY_[A-Z_]+=(?:'[^'\n]*'|\"[^\"\n]*\")$", script, re.MULTILINE))
	function = _bash_function(script, "_issueless_review_retry_decide() {")
	support = "c" * 40
	entry = {"oid": HEAD_A, "cross": "false", "owner": "o", "draft": False, "linked_pipeline": False,
		"closing_total": 0, "closing_seen": 0, "labels": [], "updated_at": _iso(time.time()),
		"comments": [
			{"a": LOGIN, "fail": {"head": HEAD_A, "reason": "reviewers_failed", "support": support, "fp": ""}, "retry": None},
			{"a": LOGIN, "fail": None, "retry": None,
				"dead": {"head": HEAD_A, "n": "0", "at": "1700000000", "verdict": "not_infra", "capped": "", "run": "5", "void": ""}},
		]}
	harness = "\n".join(["set -euo pipefail", "GITHUB_REPOSITORY=o/r", constants, function,
		f"_issueless_review_retry_decide {shlex.quote(json.dumps(entry))} {LOGIN} \"$1\" ok {int(time.time())} 0"])
	for pinned, expected in ((support, "waiting_for_release"), ("d" * 40, "eligible")):
		result = subprocess.run(["bash", "-c", harness, "harness", pinned], capture_output=True, text=True, timeout=60)
		assert result.returncode == 0, result.stderr
		assert result.stdout.strip() == f"{expected}||{HEAD_A}|{support}", result.stdout


def test_dead_review_comments_do_not_suppress_the_rate_limit_requeue() -> None:
	# A dead-review verdict (or void / capped) marker posted after a gate
	# rate-limit marker is bookkeeping, not a later review: the requeue stays eligible.
	_require_jq()
	script = POLLER.read_text(encoding="utf-8")
	constants = "\n".join(re.findall(r"^(?:ISSUELESS_REVIEW_RETRY_[A-Z_]+=(?:'[^'\n]*'|\"[^\"\n]*\")|RATE_LIMIT_REQUEUE_(?:GRACE_SECS|MAX_ATTEMPTS)=[0-9]+)$", script, re.MULTILINE))
	function = _bash_function(script, "_review_gate_rate_limit_requeue_decide() {")
	now = int(time.time())
	gate = {"a": "github-actions", "fail": None, "retry": None, "gate": {"head": HEAD_A, "reset": str(now - 600), "run": "55"}}
	dead = {"a": LOGIN, "fail": None, "retry": None,
		"dead": {"head": HEAD_A, "n": "0", "at": str(now - 60), "verdict": "not_infra", "capped": "", "run": "55", "void": ""}}
	plain = {"a": LOGIN, "fail": None, "retry": None}
	base = {"oid": HEAD_A, "cross": "false", "owner": "o", "draft": False, "labels": []}
	harness = "\n".join(["set -euo pipefail", "GITHUB_REPOSITORY=o/r", constants, function,
		'_review_gate_rate_limit_requeue_decide "$1" ' + LOGIN + f" {now}"])
	for comments, expected in (([gate, dead], "eligible|"), ([gate, plain], "skipped|later_review|")):
		entry = json.dumps(dict(base, comments=comments))
		result = subprocess.run(["bash", "-c", harness, "harness", entry], capture_output=True, text=True, timeout=60)
		assert result.returncode == 0, result.stderr
		assert result.stdout.startswith(expected), result.stdout


def test_closing_issue_enrolled_by_ladder_marker_is_skipped() -> None:
	# The closing issue has no pipeline label but the stall ladder enrolled it by marker.
	run = _run_pass([_row(1)], [_node(1, closing=((9, ("bug",)),))], helper_out=[_out(1, "dispatch", "runner_lost")],
		pre_pass="_STANDALONE_LADDER_MARKER_ISSUES_JSON='[9]'")
	assert run["seen"] is None and run["events"] == []
	assert run["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=1 head={HEAD_A} attempt=0 outcome=skipped reason=linked_pipeline_issue"]
	other = _run_pass([_row(1)], [_node(1, closing=((9, ("bug",)),))], helper_out=[],
		pre_pass="_STANDALONE_LADDER_MARKER_ISSUES_JSON='[10]'")
	assert other["seen"]["candidates"][0]["pr"] == 1


def test_helper_expired_log_of_exit_one_only_job_is_not_escalated() -> None:
	# Only the panel's generic exit 1: a missing log proves nothing about an
	# infrastructure death, so the run keeps the old genuine verdict (recorded).
	fake = FakeGh([review_run(12, 1)], annotations={120: [note("Process completed with exit code 1.")]}, log_missing=True)
	assert _single(process(fake, [candidate(1)])) == ("record", "not_infra")


def test_classify_keeps_proven_job_class_when_a_later_log_is_missing() -> None:
	checkout_steps = [{"name": "Set up job", "conclusion": "success"}, {"name": "Checkout repository", "conclusion": "failure"},
		{"name": "Run review", "conclusion": "skipped"}, {"name": "Complete job", "conclusion": "success"}]
	fake = FakeGh(jobs={8: [job(80, steps=checkout_steps), job(81)]},
		annotations={80: [note("RPC failed; HTTP 408 curl 22 The requested URL returned error: 408"), note("The process '/usr/bin/git' failed with exit code 128")],
			81: [note("Process completed with exit code 137.")]}, log_missing=True)
	with mock.patch.object(HELPER.subprocess, "run", side_effect=fake):
		assert HELPER.classify_infra_crash(REPO, 8, read_logs=True, job_infra_classes=True, missing_log_unverified=True) == "checkout_fetch"


def test_classify_keeps_proven_memory_limit_when_another_log_is_missing() -> None:
	# Job 82 is proven a memory-cap kill by its annotation; job 83 has only a
	# signal exit and its log is gone. The proven class wins (a fresh dispatch),
	# like a proven checkout_fetch does, instead of an attempt-0 escalation.
	fake = FakeGh(jobs={11: [job(82), job(83)]},
		annotations={82: [note("reviewer failure_class=memory_limit"), note("Process completed with exit code 137.")],
			83: [note("Process completed with exit code 137.")]}, log_missing=True)
	with mock.patch.object(HELPER.subprocess, "run", side_effect=fake):
		assert HELPER.classify_infra_crash(REPO, 11, read_logs=True, job_infra_classes=True, missing_log_unverified=True) == "memory_limit"
	reversed_order = FakeGh(jobs={11: [job(83), job(82)]},
		annotations={82: [note("reviewer failure_class=memory_limit")], 83: [note("Process completed with exit code 137.")]}, log_missing=True)
	with mock.patch.object(HELPER.subprocess, "run", side_effect=reversed_order):
		assert HELPER.classify_infra_crash(REPO, 11, read_logs=True, job_infra_classes=True, missing_log_unverified=True) == "memory_limit"


def test_classify_judges_jobs_after_a_missing_log() -> None:
	# A proven checkout_fetch job, then a signal-exit job whose log is gone, then
	# a job that failed for a real reason: the run is genuine, never infra.
	checkout_steps = [{"name": "Set up job", "conclusion": "success"}, {"name": "Checkout repository", "conclusion": "failure"},
		{"name": "Run review", "conclusion": "skipped"}, {"name": "Complete job", "conclusion": "success"}]
	fake = FakeGh(jobs={9: [job(90, steps=checkout_steps), job(91), job(92)]},
		annotations={90: [note("RPC failed; HTTP 408 curl 22 The requested URL returned error: 408"), note("The process '/usr/bin/git' failed with exit code 128")],
			91: [note("Process completed with exit code 137.")], 92: [note("Tests failed: 3 assertions")]}, log_missing=True)
	with mock.patch.object(HELPER.subprocess, "run", side_effect=fake):
		assert HELPER.classify_infra_crash(REPO, 9, read_logs=True, job_infra_classes=True, missing_log_unverified=True) == "genuine"
	# The missing-log job first, a genuine job after it: still genuine.
	fake = FakeGh(jobs={10: [job(100), job(101)]},
		annotations={100: [note("Process completed with exit code 137.")], 101: [note("Tests failed: 3 assertions")]}, log_missing=True)
	with mock.patch.object(HELPER.subprocess, "run", side_effect=fake):
		assert HELPER.classify_infra_crash(REPO, 10, read_logs=True, job_infra_classes=True, missing_log_unverified=True) == "genuine"


_FALLBACK_FAKES = """
_fetch_standalone_marker_issues_graphql() { printf '%s' '{"state":[{"number":9}],"clarify":[]}'; }
_fetch_candidate_issue_details_graphql() { printf '%s' "${FAKE_DETAILS}"; }
"""


def _details(author: str, association: str = "NONE", body: str = "<!-- AI_STANDALONE_STALL_STATE_V1 {} -->") -> str:
	return json.dumps({"9": {"comments_available": True,
		"comments": [{"id": 1, "body": body, "author_association": association, "user": {"login": author}}]}})


def test_fallback_marker_hits_count_only_from_trusted_authors() -> None:
	# An untrusted commenter's marker enrolls nothing in the ladder (#10337), so
	# the dead-review pass must not yield to it.
	untrusted = _run_pass([_row(1)], [_node(1, closing=((9, ("bug",)),))], helper_out=[],
		pre_pass=_FALLBACK_FAKES + f"FAKE_DETAILS={shlex.quote(_details('someone'))}")
	assert untrusted["seen"] is not None and untrusted["seen"]["candidates"][0]["pr"] == 1
	trusted = _run_pass([_row(1)], [_node(1, closing=((9, ("bug",)),))], helper_out=[],
		pre_pass=_FALLBACK_FAKES + f"FAKE_DETAILS={shlex.quote(_details(LOGIN))}")
	assert trusted["seen"] is None
	assert trusted["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=1 head={HEAD_A} attempt=0 outcome=skipped reason=linked_pipeline_issue"]
	# A clarification marker from a collaborator is trusted, as in the ladder.
	clarify = _run_pass([_row(1)], [_node(1, closing=((9, ("bug",)),))], helper_out=[],
		pre_pass=_FALLBACK_FAKES + "FAKE_DETAILS=" + shlex.quote(_details("someone", "COLLABORATOR", "<!-- ai:clarification-questions -->")))
	assert clarify["seen"] is None
	# A failed details read leaves the hit unproven: only the PR closing it is
	# skipped this tick (it may be ladder-owned); another PR still proceeds.
	failed = _run_pass([_row(1), _row(2)], [_node(1, closing=((9, ("bug",)),)), _node(2, closing=((10, ("bug",)),))],
		helper_out=[], pre_pass=_FALLBACK_FAKES + "FAKE_DETAILS='{}'")
	assert [c["pr"] for c in failed["seen"]["candidates"]] == [2]
	assert f"REVIEW_DEAD_PR_RETRY pr=1 head={HEAD_A} attempt=0 outcome=skipped reason=linked_pipeline_issue" in failed["lines"]
	empty = _run_pass([_row(1)], [_node(1, closing=((9, ("bug",)),))], helper_out=[],
		pre_pass=_FALLBACK_FAKES + "FAKE_DETAILS=''")
	assert empty["seen"] is None


def test_fallback_lookup_runs_only_for_pending_gate_prs() -> None:
	# A PR without a pending gate can never be a candidate: its closing issues
	# are neither searched nor read.
	fakes = """
_fetch_standalone_marker_issues_graphql() { printf 'search\\n' >> "${EVENTS}"; printf '%s' '{"state":[{"number":9}],"clarify":[]}'; }
_fetch_candidate_issue_details_graphql() { printf 'details\\n' >> "${EVENTS}"; printf '%s' '{}'; }
"""
	run = _run_pass([_row(1)], [_node(1, closing=((9, ("bug",)),), gate_state="SUCCESS")], pre_pass=fakes)
	assert run["events"] == [] and run["seen"] is None
	pending = _run_pass([_row(1)], [_node(1, closing=((9, ("bug",)),))], helper_out=[], pre_pass=fakes)
	assert pending["events"][:2] == ["search", "details"]


def test_ladder_shares_only_trusted_marker_enrollments() -> None:
	script = POLLER.read_text(encoding="utf-8")
	start = script.index("run_standalone_stall_recovery() {")
	body = script[start:script.index("\n}\n", start)]
	assert "_STANDALONE_LADDER_MARKER_ISSUES_JSON='[]'" in body
	share = body.index('if [ "${has_marker}" -gt 0 ] && [[ "${issue_num}" =~ ^[1-9][0-9]*$ ]]; then')
	assert body.index("reason=untrusted_enrollment_marker") < share


REVIEW_CHECKOUT_STEPS = [{"name": "Set up job", "conclusion": "success"},
	{"name": "Record GH_PAT budget at codex-agent start", "conclusion": "success"},
	{"name": "Show disk usage (pre free-disk-space)", "conclusion": "success"},
	{"name": "Free disk space", "conclusion": "success"},
	{"name": "Show disk usage (post free-disk-space)", "conclusion": "success"},
	{"name": "Checkout repo", "conclusion": "failure"},
	{"name": "Capture runtime context", "conclusion": "success"},
	{"name": "Run reviewer models", "conclusion": "skipped"},
	{"name": "Remove slop-scan runtime artifact", "conclusion": "success"},
	{"name": "Log token usage", "conclusion": "success"},
	{"name": "Record GH_PAT budget at codex-agent end", "conclusion": "success"},
	{"name": "Post Checkout repo", "conclusion": "success"},
	{"name": "Complete job", "conclusion": "success"}]
FETCH_NOTES = [note("RPC failed; HTTP 408 curl 22 The requested URL returned error: 408"),
	note("The process '/usr/bin/git' failed with exit code 128")]


def test_review_job_checkout_fetch_failure_is_infra() -> None:
	# The review wrapper's job runs disk preparation before a step named
	# "Checkout repo" (.github/workflows/review_autofix.yml); a transient fetch
	# failure there is checkout_fetch, so the head is re-dispatched.
	fake = FakeGh([review_run(12, 1)], jobs={12: [job(120, steps=REVIEW_CHECKOUT_STEPS)]}, annotations={120: FETCH_NOTES})
	assert _single(process(fake, [candidate(1)])) == ("dispatch", "checkout_fetch")
	# The ci.yml predicate is unchanged: the review layout does not match it.
	assert HELPER.job_failed_at_checkout(job(120, steps=REVIEW_CHECKOUT_STEPS)) is False
	# An unknown step before the checkout fails closed.
	odd = [{"name": "Run something else", "conclusion": "success"}] + REVIEW_CHECKOUT_STEPS
	assert HELPER.job_failed_at_review_checkout(job(121, steps=odd)) is False
	# A failure after the checkout is not a checkout failure.
	later = [dict(step, conclusion="success") if step["name"] == "Checkout repo" else step for step in REVIEW_CHECKOUT_STEPS]
	later[7] = {"name": "Run reviewer models", "conclusion": "failure"}
	assert HELPER.job_failed_at_review_checkout(job(122, steps=later)) is False
	# A bookkeeping step that runs with failure() and fails after the checkout
	# adds a generic exit-code annotation; the fetch evidence still decides.
	alert = REVIEW_CHECKOUT_STEPS[:-2] + [{"name": "Telegram failure", "conclusion": "failure"}] + REVIEW_CHECKOUT_STEPS[-2:]
	fake = FakeGh([review_run(12, 1)], jobs={12: [job(123, steps=alert)]},
		annotations={123: FETCH_NOTES + [note("Process completed with exit code 1.")]})
	assert _single(process(fake, [candidate(1)])) == ("dispatch", "checkout_fetch")
	# Without fetch evidence the generic annotation alone proves nothing.
	assert HELPER.review_checkout_fetch_annotations([note("Process completed with exit code 1.")]) is False


def test_classify_keeps_proven_runner_loss_when_another_log_is_missing() -> None:
	# Job 84 is proven lost by a runner shutdown; job 85 has only a signal exit
	# and its log is gone. The proven runner loss wins (a fresh dispatch).
	for order in ((84, 85), (85, 84)):
		fake = FakeGh(jobs={12: [job(n) for n in order]},
			annotations={84: [note(SHUTDOWN), note("The operation was canceled.")],
				85: [note("Process completed with exit code 137.")]}, log_missing=True)
		with mock.patch.object(HELPER.subprocess, "run", side_effect=fake):
			assert HELPER.classify_infra_crash(REPO, 12, read_logs=True, job_infra_classes=True, missing_log_unverified=True) == "runner_lost"


def test_runner_lost_rerun_is_recorded_in_the_cycle_tracker(tmp_path: Path) -> None:
	tracker = tmp_path / "tracker"
	tracker.write_text("rb-judge:4\n", encoding="utf-8")
	with mock.patch.dict(os.environ, {"REVIEW_RUNNER_LOST_SKIP_PRS_FILE": str(tracker)}):
		HELPER.review_runner_lost_record_rerun(5990)
		assert HELPER.review_runner_lost_skip_prs() == {5990}
	# Unset or missing file: nothing is written and nothing fails.
	with mock.patch.dict(os.environ, {"REVIEW_RUNNER_LOST_SKIP_PRS_FILE": str(tmp_path / "missing")}):
		HELPER.review_runner_lost_record_rerun(1)
	assert not (tmp_path / "missing").exists()
	source = HELPER_PATH.read_text(encoding="utf-8")
	start = source.index("def review_runner_lost_process(")
	body = source[start:source.index("\ndef ", start + 1)]
	assert '"rerun", "runner_lost")\n\t\t\treview_runner_lost_record_rerun(number)' in body


def test_ladder_holds_unreadable_marker_hits_for_the_dead_review_pass() -> None:
	_require_jq()
	script = POLLER.read_text(encoding="utf-8")
	start = script.index("run_standalone_stall_recovery() {")
	body = script[start:script.index("\n}\n", start)]
	block = body.index('    if [ "${_standalone_staged_support_cache_available}" = "false" ]')
	# The hold is decided before (independently of) the label branch, so a
	# labelled issue whose comments could not be read is held too.
	# #10796 appends the watchdog-enrollment exemption to that condition.
	assert block < body.index('if [ "${has_pipeline_label}" -eq 0 ] && [ "${has_marker}" -eq 0 ]')
	snippet = body[block:body.index("\n    fi\n", block) + 7]
	assert "has_pipeline_label" not in snippet
	for cache, issue, expected in (("false", "9", "[9]"), ("true", "9", "[]"), ("false", "10", "[]")):
		harness = "\n".join(["set -euo pipefail", f"_standalone_staged_support_cache_available={cache}",
			f"issue_num={issue}", "has_pipeline_label=1", "marker_issues='[{\"number\":9}]'",
			"_STANDALONE_LADDER_MARKER_ISSUES_JSON='[]'", snippet, 'printf "%s" "${_STANDALONE_LADDER_MARKER_ISSUES_JSON}"'])
		result = subprocess.run(["bash", "-c", harness], capture_output=True, text=True, timeout=60)
		assert result.returncode == 0, result.stderr
		assert json.loads(result.stdout) == json.loads(expected), (cache, issue, result.stdout)


_LINKED_FAKES = """
_fetch_candidate_issue_details_graphql() { printf 'details %s\\n' "$1" >> "${EVENTS}"; printf '%s' "${FAKE_DETAILS}"; }
"""


def _linked_details(labels: tuple[str, ...] = (), state: str = "open", number: int = 42) -> str:
	return json.dumps({str(number): {"state": state, "labels": list(labels), "labels_complete": True,
		"comments_available": True, "comments": []}})


def test_ladder_linked_head_ref_and_implements_reference_are_skipped() -> None:
	# The ladder also links a PR to issue N by head ref ai/issue-<n> or an
	# explicit `Implements #N`; neither is a closing reference. The PR yields
	# only when issue N is on the ladder (an open issue with a pipeline label).
	row, node = _row(1), _node(1)
	row["headRefName"] = node["headRefName"] = "ai/issue-42"
	enrolled = _LINKED_FAKES + f"FAKE_DETAILS={shlex.quote(_linked_details(('ai:done',)))}"
	run = _run_pass([row], [node], helper_out=[_out(1, "dispatch", "runner_lost")], pre_pass=enrolled)
	assert run["seen"] is None and run["events"] == ["details [42]"]
	assert run["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=1 head={HEAD_A} attempt=0 outcome=skipped reason=linked_pipeline_issue"]
	impl = _run_pass([_row(1)], [_node(1, body="Implements #42 for the blocked item.")], helper_out=[_out(1, "dispatch", "runner_lost")],
		pre_pass=enrolled)
	assert impl["seen"] is None
	assert impl["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=1 head={HEAD_A} attempt=0 outcome=skipped reason=linked_pipeline_issue"]
	# The same-repository forms of the reference count too.
	for body in ("Implements o/r#42", "implements https://github.com/o/r/issues/42."):
		held = _run_pass([_row(1)], [_node(1, body=body)], helper_out=[], pre_pass=enrolled)
		assert held["seen"] is None, body
	# A plain "Refs #42", an "implementsX" word or another repository is no link.
	for body in ("Refs #42", "reimplements #42", "Implements other/repo#42", "Implements https://github.com/x/y/issues/42"):
		free = _run_pass([_row(1)], [_node(1, body=body)], helper_out=[], pre_pass=enrolled)
		assert free["seen"]["candidates"][0]["pr"] == 1, body
		assert not any(e.startswith("details") for e in free["events"]), body


def test_ladder_link_to_an_issue_the_ladder_does_not_follow_stays_eligible() -> None:
	# An ordinary issue (no pipeline label, no marker) or a closed one is not on
	# the ladder, so a PR that implements it is recovered by this pass.
	for details in (_linked_details(), _linked_details(("bug",)), _linked_details(("ai:done",), state="closed")):
		fakes = _LINKED_FAKES + f"FAKE_DETAILS={shlex.quote(details)}"
		run = _run_pass([_row(1)], [_node(1, body="Implements #42")], helper_out=[_out(1, "dispatch", "runner_lost")], pre_pass=fakes)
		assert run["seen"]["candidates"][0]["pr"] == 1, details
		assert run["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=1 head={HEAD_A} attempt=1 outcome=dispatched reason=runner_lost"], details
	# A trusted enrollment marker puts the issue on the ladder.
	marker = json.dumps({"42": {"state": "open", "labels": [], "labels_complete": True, "comments_available": True,
		"comments": [{"id": 1, "body": "<!-- AI_STANDALONE_STALL_STATE_V1 {} -->", "author_association": "NONE", "user": {"login": LOGIN}}]}})
	held = _run_pass([_row(1)], [_node(1, body="Implements #42")], helper_out=[], pre_pass=_LINKED_FAKES + f"FAKE_DETAILS={shlex.quote(marker)}")
	assert held["seen"] is None
	# An unreadable issue holds only the PR referencing it; another PR proceeds.
	failed = _run_pass([_row(1), _row(2)], [_node(1, body="Implements #42"), _node(2, body="Implements #43")], helper_out=[],
		pre_pass=_LINKED_FAKES + f"FAKE_DETAILS={shlex.quote(_linked_details(number=43))}")
	assert [c["pr"] for c in failed["seen"]["candidates"]] == [2]
	# Without the details helper every referencing PR is held (unproven).
	nohelper = _run_pass([_row(1)], [_node(1, body="Implements #42")], helper_out=[])
	assert nohelper["seen"] is None


def test_fallback_lookup_skips_prs_with_an_excluded_label() -> None:
	fakes = """
_fetch_standalone_marker_issues_graphql() { printf 'search\\n' >> "${EVENTS}"; printf '%s' '{"state":[{"number":9}],"clarify":[]}'; }
_fetch_candidate_issue_details_graphql() { printf 'details\\n' >> "${EVENTS}"; printf '%s' '{}'; }
"""
	run = _run_pass([_row(1)], [_node(1, closing=((9, ("bug",)),), labels=("ai:needs-human",))], pre_pass=fakes)
	assert "search" not in run["events"] and "details" not in run["events"] and run["seen"] is None


def test_fallback_lookup_skips_prs_already_ineligible() -> None:
	fakes = """
_fetch_standalone_marker_issues_graphql() { printf 'search\\n' >> "${EVENTS}"; printf '%s' '{"state":[{"number":9}],"clarify":[]}'; }
_fetch_candidate_issue_details_graphql() { printf 'details\\n' >> "${EVENTS}"; printf '%s' '{}'; }
"""
	for row, node in ((_row(1), _node(1, closing=((9, ("ai:done",)),))), (_row(1), _node(1, closing=((9, ("bug",)),), draft=True)),
			(_row(1, cross=True), _node(1, closing=((9, ("bug",)),)))):
		run = _run_pass([row], [node], pre_pass=fakes)
		assert "search" not in run["events"] and "details" not in run["events"] and run["seen"] is None


def test_empty_helper_answer_for_sent_candidates_is_logged() -> None:
	run = _run_pass([_row(1)], [_node(1)], helper_out=[])
	assert run["seen"] is not None and run["events"] == []
	assert run["lines"] == ["REVIEW_DEAD_PR_RETRY pr=none head=none attempt=0 outcome=skipped reason=helper_error rc=0"]


def test_fallback_lookup_skips_prs_held_or_with_a_foreign_gate() -> None:
	fakes = """
_fetch_standalone_marker_issues_graphql() { printf 'search\\n' >> "${EVENTS}"; printf '%s' '{"state":[{"number":9}],"clarify":[]}'; }
_fetch_candidate_issue_details_graphql() { printf 'details\\n' >> "${EVENTS}"; printf '%s' '{}'; }
"""
	for node in (_node(1, closing=((9, ("bug",)),), title="[skip ai] wip"), _node(1, closing=((9, ("bug",)),), gate_creator="someone")):
		run = _run_pass([_row(1)], [node], pre_pass=fakes)
		assert "search" not in run["events"] and "details" not in run["events"] and run["seen"] is None


def test_review_job_support_source_checkout_and_step_script_error_are_infra() -> None:
	between = [{"name": n, "conclusion": "success"} for n in HELPER.REVIEW_SUPPORT_CHECKOUT_PREPARATION_STEPS]
	head = [dict(step, conclusion="success") if step["name"] == "Checkout repo" else step for step in REVIEW_CHECKOUT_STEPS[:6]]
	support = head + between + [{"name": "Checkout workflow support source", "conclusion": "failure"},
		{"name": "Ensure workflow support source checkout", "conclusion": "skipped"},
		{"name": "Post editor summary comment", "conclusion": "failure"}, {"name": "Complete job", "conclusion": "success"}]
	assert HELPER.job_failed_at_review_checkout(job(124, steps=support)) is True
	step_error = note("review_autofix_step_post_editor_summary.sh not found in the staged support bundle or .codex-workflow-src/scripts "
		"(SCRIPT_REF=" + "c" * 40 + "); cannot run step 'Post editor summary comment'.")
	fake = FakeGh([review_run(12, 1)], jobs={12: [job(124, steps=support)]},
		annotations={124: FETCH_NOTES + [step_error, note("Process completed with exit code 1.")]})
	assert _single(process(fake, [candidate(1)])) == ("dispatch", "checkout_fetch")
	# The first checkout's follow-on step-script error is set aside the same way.
	fake = FakeGh([review_run(12, 1)], jobs={12: [job(120, steps=REVIEW_CHECKOUT_STEPS)]}, annotations={120: FETCH_NOTES + [step_error]})
	assert _single(process(fake, [candidate(1)])) == ("dispatch", "checkout_fetch")
	# Without "Checkout repo" before it, or with an unknown earlier step, it fails closed.
	assert HELPER.job_failed_at_review_checkout(job(125, steps=[s for s in support if s["name"] != "Checkout repo"])) is False
	odd = support[:6] + [{"name": "Run reviewer models", "conclusion": "success"}] + support[6:]
	assert HELPER.job_failed_at_review_checkout(job(126, steps=odd)) is False
	# Neither set-aside annotation proves a fetch failure on its own.
	assert HELPER.review_checkout_fetch_annotations([step_error]) is False



def _with_checkout_retry(steps: list, first: str, retry: str) -> list:
	# Issue #12041: "Checkout repo" (continue-on-error) followed by its one
	# "Retry checkout repo" step.
	out = []
	for step in steps:
		if step["name"] == "Checkout repo":
			out.append({"name": "Checkout repo", "conclusion": first})
			out.append({"name": "Retry checkout repo", "conclusion": retry})
		else:
			out.append(step)
	return out


def test_review_checkout_retry_pair_is_one_logical_checkout() -> None:
	# Both attempts failed: still checkout_fetch, however the jobs API reports
	# the continue-on-error first attempt.
	for first in ("failure", "success"):
		steps = _with_checkout_retry(REVIEW_CHECKOUT_STEPS, first, "failure")
		assert HELPER.job_failed_at_review_checkout(job(130, steps=steps)) is True, first
		fake = FakeGh([review_run(13, 1)], jobs={13: [job(130, steps=steps)]}, annotations={130: FETCH_NOTES})
		assert _single(process(fake, [candidate(1)])) == ("dispatch", "checkout_fetch"), first
	# A skipped or recovered retry before a failed support-source checkout
	# still matches the support branch.
	between = [{"name": n, "conclusion": "success"} for n in HELPER.REVIEW_SUPPORT_CHECKOUT_PREPARATION_STEPS]
	for first, retry in (("success", "skipped"), ("failure", "success"), ("success", "success")):
		head = _with_checkout_retry(REVIEW_CHECKOUT_STEPS[:6], first, retry)
		support = head + between + [{"name": "Checkout workflow support source", "conclusion": "failure"},
			{"name": "Complete job", "conclusion": "success"}]
		assert HELPER.job_failed_at_review_checkout(job(131, steps=support)) is True, (first, retry)
	# A first attempt the retry recovered never turns a later reviewer failure
	# into a checkout failure.
	for first in ("failure", "success"):
		later = _with_checkout_retry(REVIEW_CHECKOUT_STEPS, first, "success")
		later = [{"name": "Run reviewer models", "conclusion": "failure"} if step["name"] == "Run reviewer models" else step
			for step in later]
		assert HELPER.job_failed_at_review_checkout(job(132, steps=later)) is False, first
	# A skipped retry after a failed first attempt keeps the first entry as is.
	skipped = _with_checkout_retry(REVIEW_CHECKOUT_STEPS, "failure", "skipped")
	assert HELPER.job_failed_at_review_checkout(job(133, steps=skipped)) is True
	# The fold leaves other layouts, and the input list, unchanged.
	assert HELPER._fold_review_checkout_retry(REVIEW_CHECKOUT_STEPS) == REVIEW_CHECKOUT_STEPS
	pair = _with_checkout_retry(REVIEW_CHECKOUT_STEPS, "failure", "success")
	snapshot = json.loads(json.dumps(pair))
	folded = HELPER._fold_review_checkout_retry(pair)
	assert pair == snapshot
	assert [step["name"] for step in folded] == [step["name"] for step in REVIEW_CHECKOUT_STEPS]
	assert folded[5] == {"name": "Checkout repo", "conclusion": "success"}
	lone = [{"name": "Retry checkout repo", "conclusion": "failure"}]
	assert HELPER._fold_review_checkout_retry(lone) == lone


def test_review_checkout_curl_transport_drop_is_checkout_fetch() -> None:
	# Issue #12041: the issue's own transport errors carry no HTTP status.
	for drop in ("RPC failed; curl 92 HTTP/2 stream 3 was not closed cleanly: CANCEL (err 8)",
			"RPC failed; curl 56 Recv failure: Connection reset by peer"):
		notes = [note(drop), note("early EOF"), note("The process '/usr/bin/git' failed with exit code 128")]
		steps = _with_checkout_retry(REVIEW_CHECKOUT_STEPS, "failure", "failure")
		fake = FakeGh([review_run(14, 1)], jobs={14: [job(140, steps=steps)]}, annotations={140: notes})
		assert _single(process(fake, [candidate(1)])) == ("dispatch", "checkout_fetch"), drop
	# early EOF and exit code 128 alone still do not qualify.
	assert HELPER.checkout_fetch_annotations([note("early EOF"),
		note("The process '/usr/bin/git' failed with exit code 128")]) is False


if __name__ == "__main__":
	raise SystemExit(pytest.main([__file__, "-q"]))


# ---------------------------------------------------------------------------
# Closed linked pipeline issue (issue #11960)
# ---------------------------------------------------------------------------

# PR #11230 linked #11227 (closed as not planned, ai:done still on it): the
# judge approved its head ten times, the merge lease refused the not-planned
# source issue, and every pass skipped the PR as linked_pipeline_issue.

CLOSED_LINK = ((11227, ("ai:done",)),)
NOT_PLANNED = {11227: ("CLOSED", "NOT_PLANNED")}
REPORT_TAG = "ai:closed-issue-pr:v1"


def test_closed_linked_issue_makes_pr_a_candidate() -> None:
	run = _run_pass([_row(11230)], [_node(11230, closing=CLOSED_LINK, closing_state=NOT_PLANNED)],
		helper_out=[_out(11230, "dispatch", "runner_lost")], dump_map=True)
	assert run["entries"][11230]["linked_pipeline"] is False and run["entries"][11230]["linked_closed"] is True
	assert [c["pr"] for c in run["seen"]["candidates"]] == [11230]
	assert run["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=11230 head={HEAD_A} attempt=1 outcome=dispatched reason=runner_lost linked_issue_closed=1"]
	# Open or missing state: skipped as today, no token.
	for state in ({11227: ("OPEN", None)}, None):
		kept = _run_pass([_row(1)], [_node(1, closing=CLOSED_LINK, closing_state=state)])
		assert kept["seen"] is None and kept["events"] == []
		assert kept["lines"] == [f"REVIEW_DEAD_PR_RETRY pr=1 head={HEAD_A} attempt=0 outcome=skipped reason=linked_pipeline_issue"], state
	# One open and one closed pipeline issue: still linked.
	mixed = _run_pass([_row(2)], [_node(2, closing=((7, ("ai:implementing",)), (11227, ("ai:done",))), closing_state={7: ("OPEN", None)} | NOT_PLANNED)])
	assert mixed["lines"][0].endswith("reason=linked_pipeline_issue") and mixed["seen"] is None
	# ai:needs-human, draft and fork PRs stay excluded (rules checked first: no token).
	rows = [_row(3), _row(4), _row(5, cross=True)]
	nodes = [_node(3, labels=("ai:needs-human",), closing=CLOSED_LINK, closing_state=NOT_PLANNED),
		_node(4, draft=True, closing=CLOSED_LINK, closing_state=NOT_PLANNED),
		_node(5, closing=CLOSED_LINK, closing_state=NOT_PLANNED)]
	excluded = _run_pass(rows, nodes)
	assert excluded["seen"] is None and excluded["events"] == []
	reasons = {int(re.search(r"pr=([0-9]+)", line)[1]): line.split("reason=", 1)[1] for line in excluded["lines"]}
	assert reasons == {3: "excluded_label", 4: "draft", 5: "fork_or_unknown_head"}


REPORT_REF = "ai/issue-11227"


def _report_row(number: int = 11230, ref: str = REPORT_REF, **kwargs) -> dict:
	# The merge lease keys on the head ref's ai/issue-<n> source issue.
	return _row(number, **kwargs) | {"headRefName": ref}


def _report_node(number: int = 11230, comments: list[tuple[str, str]] = (), head: str = HEAD_A, reason: str | None = "NOT_PLANNED",
		judge: tuple[str, str] | None = ("SUCCESS", LOGIN), ref: str = REPORT_REF, **kwargs) -> dict:
	# A judge-approved head has no pending head gate here, so the dead pass stays quiet.
	kwargs.setdefault("gate_state", None)
	return _node(number, comments, head=head, closing=CLOSED_LINK, closing_state={11227: ("CLOSED", reason)}, judge=judge, **kwargs) | {"headRefName": ref}


def _report(head: str = HEAD_A) -> str:
	return f"Closed-issue PR report.\n\n<!-- {REPORT_TAG} head={head} issues=11227 -->"


def test_closed_issue_judge_approved_head_reported_once() -> None:
	first = _run_pass([_report_row(11230)], [_report_node()], report_pass=True, dump_map=True)
	assert first["entries"][11230]["judge_merge"] == {"state": "SUCCESS", "description": "judge approved merge", "creator": LOGIN}
	assert first["events"] == ["post repos/o/r/issues/11230/comments", "tg WARNING"]
	assert first["lines"] == []
	assert first["report_lines"] == [f"REVIEW_CLOSED_ISSUE_PR pr=11230 head={HEAD_A} issues=11227 outcome=reported reason=lease_source_issue_not_planned alert=sent linked_issue_closed=1"]
	path, body = first["posts"][0]
	assert path == "repos/o/r/issues/11230/comments"
	assert body.startswith("body=") and "#11227" in body and "not planned" in body
	assert body.endswith(f"\n<!-- {REPORT_TAG} head={HEAD_A} issues=11227 -->")
	tg = first["tg"]
	assert f"PR #11230 head {HEAD_A[:12]}" in tg and "#11227 not_planned" in tg
	assert "judge approved merge; merge lease refuses a not-planned source issue (reopen the issue or close the PR)" in tg
	assert "https://github.com/o/r/pull/11230" in tg and "https://github.com/o/r/actions/runs/4242" in tg
	assert "Fix things" not in tg and "Fix things" not in body

	# Second tick: the marker is in the comments; no write, no send.
	second = _run_pass([_report_row(11230)], [_report_node(comments=[(LOGIN, body.removeprefix("body="))])], report_pass=True)
	assert second["events"] == [] and second["posts"] == []
	assert second["report_lines"] == [f"REVIEW_CLOSED_ISSUE_PR pr=11230 head={HEAD_A} issues=11227 outcome=already_reported reason=lease_source_issue_not_planned linked_issue_closed=1"]
	# A new head is reported again.
	moved = _run_pass([_report_row(11230, head=HEAD_B)], [_report_node(head=HEAD_B, comments=[(LOGIN, _report(HEAD_A))])], report_pass=True)
	assert moved["events"] == ["post repos/o/r/issues/11230/comments", "tg WARNING"]
	assert moved["report_lines"][0].startswith(f"REVIEW_CLOSED_ISSUE_PR pr=11230 head={HEAD_B} issues=11227 outcome=reported")
	# An untrusted marker does not count.
	forged = _run_pass([_report_row(11230)], [_report_node(comments=[("mallory", _report())])], report_pass=True)
	assert forged["events"] == ["post repos/o/r/issues/11230/comments", "tg WARNING"]
	# COMPLETED: the lease grants it, so the merge path owns the PR (logged, no write).
	completed = _run_pass([_report_row(11230)], [_report_node(reason="COMPLETED")], report_pass=True)
	assert completed["events"] == [] and completed["posts"] == []
	assert completed["report_lines"] == [f"REVIEW_CLOSED_ISSUE_PR pr=11230 head={HEAD_A} issues=11227 outcome=skipped reason=merge_path linked_issue_closed=1"]
	# The lease refuses only NOT_PLANNED: another closed reason is the merge path too.
	duplicate = _run_pass([_report_row(11230)], [_report_node(reason="DUPLICATE")], report_pass=True)
	assert duplicate["events"] == []
	assert duplicate["report_lines"][0].endswith("outcome=skipped reason=merge_path linked_issue_closed=1")
	# No ai/issue-<n> head ref: the lease never refuses it, so the merge path owns it.
	plain_ref = _run_pass([_report_row(11230, ref="fix/11230")], [_report_node(ref="fix/11230")], report_pass=True)
	assert plain_ref["events"] == [] and plain_ref["report_lines"][0].endswith("outcome=skipped reason=merge_path linked_issue_closed=1")
	# The head ref names another issue (state unknown here), even with a COMPLETED
	# closing issue: reported as unknown, never skipped silently.
	for reason in ("COMPLETED", "NOT_PLANNED"):
		other = _run_pass([_report_row(11230, ref="ai/issue-999")], [_report_node(reason=reason, ref="ai/issue-999")], report_pass=True)
		assert other["events"] == ["post repos/o/r/issues/11230/comments", "tg WARNING"], reason
		assert other["report_lines"][0].endswith("outcome=reported reason=lease_source_issue_unknown alert=sent linked_issue_closed=1"), reason
		assert "source issue state unknown" in other["tg"] and "refuses a not-planned" not in other["tg"], reason
	# A comment window cut at 100 without a visible marker still reports (this
	# pass is the only marker writer, so a long-history PR is never skipped silently).
	partial = _run_pass([_report_row(11230)], [_report_node(partial=True)], report_pass=True)
	assert partial["events"] == ["post repos/o/r/issues/11230/comments", "tg WARNING"]
	assert partial["report_lines"] == [f"REVIEW_CLOSED_ISSUE_PR pr=11230 head={HEAD_A} issues=11227 outcome=reported reason=lease_source_issue_not_planned alert=sent linked_issue_closed=1"]
	# The head-ref issue is a closing issue without a pipeline label: its own
	# state decides (open or completed: merge path; not planned: reported).
	for ref_state, expected in ((("OPEN", None), "outcome=skipped reason=merge_path linked_issue_closed=1"),
			(("CLOSED", "COMPLETED"), "outcome=skipped reason=merge_path linked_issue_closed=1"),
			(("CLOSED", "NOT_PLANNED"), "outcome=reported reason=lease_source_issue_not_planned alert=sent linked_issue_closed=1"),
			((None, None), "outcome=reported reason=lease_source_issue_unknown alert=sent linked_issue_closed=1")):
		states = NOT_PLANNED | ({999: ref_state} if ref_state[0] is not None else {})
		node = _node(11230, closing=CLOSED_LINK + ((999, ("bug",)),), closing_state=states, gate_state=None,
			judge=("SUCCESS", LOGIN)) | {"headRefName": "ai/issue-999"}
		unlabelled = _run_pass([_report_row(11230, ref="ai/issue-999")], [node], report_pass=True)
		assert unlabelled["report_lines"] and unlabelled["report_lines"][0].endswith(expected), (ref_state, unlabelled["report_lines"])
	# A judge status by another identity, a pending judge status or none: nothing.
	for judge in (("SUCCESS", "mallory"), ("PENDING", LOGIN), None):
		quiet = _run_pass([_report_row(11230)], [_report_node(judge=judge)], report_pass=True)
		assert quiet["events"] == [] and quiet["report_lines"] == [], judge
	# An open source issue: not released, nothing reported.
	open_issue = _run_pass([_row(11230)], [_node(11230, closing=CLOSED_LINK, closing_state={11227: ("OPEN", None)}, gate_state=None, judge=("SUCCESS", LOGIN))], report_pass=True)
	assert open_issue["events"] == [] and open_issue["report_lines"] == []
	# A failed marker write sends no alert; the next tick retries.
	failed = _run_pass([_report_row(11230)], [_report_node()], report_pass=True, fail_comment=True)
	assert failed["events"] == []
	assert failed["report_lines"] == [f"REVIEW_CLOSED_ISSUE_PR pr=11230 head={HEAD_A} issues=11227 outcome=skipped reason=marker_write_failed linked_issue_closed=1"]


def test_closed_issue_report_exclusions_and_cap() -> None:
	rows = [_report_row(1), _report_row(2, cross=True), _report_row(3, draft=True), _report_row(4)]
	nodes = [_report_node(1, labels=("ai:needs-human",)), _report_node(2), _report_node(3, draft=True), _report_node(4, title="[skip ai] hold")]
	run = _run_pass(rows, nodes, report_pass=True)
	assert run["events"] == []
	reasons = {int(re.search(r"pr=([0-9]+)", line)[1]): re.search(r"reason=(\S+)", line)[1] for line in run["report_lines"]}
	assert reasons == {1: "excluded_label", 2: "fork_or_unknown_head", 3: "draft", 4: "owner_hold"}
	capped = _run_pass([_report_row(n) for n in range(10, 17)], [_report_node(n) for n in range(10, 17)], report_pass=True)
	assert capped["events"].count("tg WARNING") == 5
	assert [line for line in capped["report_lines"] if "reason=cycle_cap" in line] == [
		f"REVIEW_CLOSED_ISSUE_PR pr={n} head={HEAD_A} issues=11227 outcome=skipped reason=cycle_cap linked_issue_closed=1" for n in (15, 16)]
	prefetch = _run_pass([_report_row(1)], [_report_node(1)], report_pass=True, fail_graphql=True)
	assert prefetch["events"] == []
	assert prefetch["report_lines"] == ["REVIEW_CLOSED_ISSUE_PR pr=none head=none outcome=skipped reason=prefetch_unavailable"]
