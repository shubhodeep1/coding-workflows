"""Stuck auto-merge pass in the orchestrator poller (issue #10791).

fun-token-multi-chain PR #909 (docs only, no linked issue, ai:review-skipped)
sat 15 days with auto-merge armed because its required
coding-workflows/workflow-integrity status failed once and nothing re-ran it
or flagged the stall. These tests run the real pass from
scripts/orchestrate_poll_process.sh with stubbed GitHub, Telegram and
needs-human helpers.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agents_doc import agents_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
POLLER_SCRIPT = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
POLL_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml"

LOGIN = "pipeline-bot"
HEAD_A = "a" * 40
HEAD_B = "b" * 40
INTEGRITY = "coding-workflows/workflow-integrity"

BLOCK_START = 'AUTOMERGE_STALL_MARKER_TAG="ai:automerge-stall:v1"'
BLOCK_END = 'run_automerge_stall_pass || echo "AUTOMERGE_STALL_SCAN outcome=skip reason=error rc=$?"'

RECOVER_RE = re.compile(
	r"^WORKFLOW_INTEGRITY_STALE_BRANCH_RECOVER pr=(?P<pr>[0-9]+) head=(?P<head>[0-9a-f]{40}) "
	r"outcome=(?P<outcome>requested|failed|skip) reason=(?P<reason>[a-z_]+)$"
)
ALERT_RE = re.compile(
	r"^AUTOMERGE_STALL_ALERT pr=(?P<pr>[0-9]+) head=(?P<head>[0-9a-f]{40}) hours=(?P<hours>-?[0-9]+) "
	r"checks=(?P<checks>\S*) outcome=(?P<outcome>alerted|send_failed|park_failed|skip) reason=(?P<reason>[a-z_]+)"
)


def _require_jq() -> None:
	if shutil.which("jq") is None:
		pytest.skip("jq binary not available in test environment")


def _iso(hours_ago: float) -> str:
	return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _marker(head: str = HEAD_A, recovered: int = 0, alerted: int = 0) -> str:
	return f"Auto-merge note.\n\n<!-- ai:automerge-stall:v1 head={head} recovered={recovered} alerted={alerted} -->"


def _row(number: int, *, head: str = HEAD_A, armed: bool = True, draft: bool = False, cross: bool = False) -> dict:
	return {
		"number": number,
		"headRefName": f"plan/{number}",
		"headRefOid": head,
		"baseRefName": "main",
		"isDraft": draft,
		"isCrossRepository": cross,
		"headRepositoryOwner": {"login": "o"},
		"autoMergeRequest": {"enabledAt": _iso(30)} if armed else None,
	}


def _node(
	number: int,
	*,
	head: str = HEAD_A,
	failing: tuple[str, ...] = (INTEGRITY,),
	failed_hours_ago: float = 30,
	armed_hours_ago: float = 30,
	required: bool = True,
	files: tuple[str, ...] = ("docs/plans/fun-solana-oft-pathway-plan.md",),
	files_total: int | None = None,
	contexts_total: int | None = None,
	cross: bool = False,
	comments: tuple[tuple[str, str], ...] = (),
	extra_contexts: tuple[dict, ...] = (),
	labels: tuple[str, ...] = ("ai:review-skipped",),
	parent: str | None = None,
) -> dict:
	contexts = [
		{"__typename": "CheckRun", "name": "Workflow Ref Pinning Gate", "conclusion": "SUCCESS", "completedAt": _iso(40), "isRequired": True},
	]
	for name in failing:
		contexts.append({"__typename": "StatusContext", "context": name, "state": "FAILURE", "createdAt": _iso(failed_hours_ago), "isRequired": required})
	contexts.extend(extra_contexts)
	return {
		"number": number,
		"state": "OPEN",
		"isCrossRepository": cross,
		"headRefOid": head,
		"autoMergeRequest": {"enabledAt": _iso(armed_hours_ago)},
		"labels": {"nodes": [{"name": name} for name in labels]},
		"files": {"totalCount": len(files) if files_total is None else files_total, "nodes": [{"path": path} for path in files]},
		"commits": {"nodes": [{"commit": {"oid": head, "parents": {"nodes": [{"oid": parent}] if parent else []}, "statusCheckRollup": {"contexts": {
			"totalCount": len(contexts) if contexts_total is None else contexts_total,
			"nodes": contexts,
		}}}}]},
		"comments": {
			"pageInfo": {"hasPreviousPage": False},
			"nodes": [{"body": body, "databaseId": 100 + idx, "author": {"login": author}} for idx, (author, body) in enumerate(comments)],
		},
	}


def _run_pass(
	rows: list[dict],
	nodes: list[dict],
	*,
	env: dict | None = None,
	graphql_ok: bool = True,
	list_failed: bool = False,
	update_rc: int = 0,
	marker_rc: int = 0,
	tg_ok: bool = True,
	park_rc: int = 0,
	login: str = LOGIN,
	labels: tuple[str, ...] = (),
	tg_configured: bool = True,
	labels_rc: int = 0,
) -> dict:
	_require_jq()
	script = POLLER_SCRIPT.read_text(encoding="utf-8")
	block = script[script.index(BLOCK_START):script.index(BLOCK_END)]
	with tempfile.TemporaryDirectory() as tmp:
		tmp_path = Path(tmp)
		(tmp_path / "prs.json").write_text(json.dumps(rows), encoding="utf-8")
		(tmp_path / "graphql.json").write_text(
			json.dumps({"data": {"repository": {f"p{node['number']}": node for node in nodes}}}),
			encoding="utf-8",
		)
		calls = tmp_path / "calls"
		calls.mkdir()
		(tmp_path / "scripts").mkdir()
		(tmp_path / "scripts" / "operator_step_issue.py").write_text(
			"import json, os, sys\n"
			"with open(os.environ['PARK_LOG'], 'a', encoding='utf-8') as handle:\n"
			"    handle.write(json.dumps(sys.argv[1:]) + '\\n')\n"
			"print(json.dumps({'parking': 'p1'}))\n"
			"sys.exit(int(os.environ.get('PARK_RC', '0')))\n",
			encoding="utf-8",
		)
		lines = [
			"set -euo pipefail",
			"GITHUB_REPOSITORY=o/r",
			f"STANDALONE_PRS=\"$(cat {shlex.quote(str(tmp_path / 'prs.json'))})\"",
			f"_conflict_sweep_list_failed={'true' if list_failed else 'false'}",
			f"GRAPHQL_FILE={shlex.quote(str(tmp_path / 'graphql.json'))}",
			f"GRAPHQL_OK={'1' if graphql_ok else '0'}",
			f"CALL_DIR={shlex.quote(str(calls))}",
			f"UPDATE_RC={update_rc}",
			f"MARKER_RC={marker_rc}",
			f"TG_OK={'1' if tg_ok else '0'}",
			f"TG_LOG={shlex.quote(str(tmp_path / 'tg.log'))}",
			f"export PARK_LOG={shlex.quote(str(tmp_path / 'park.log'))}",
			f"export PARK_RC={park_rc}",
			f"LABELS_OUT={shlex.quote(json.dumps([{'name': name} for name in labels]))}",
			f"LABELS_RC={labels_rc}",
			"gh() {",
			"  local n",
			"  n=\"$(ls \"${CALL_DIR}\" | wc -l | tr -d ' ')\"",
			"  printf '%s\\0' \"$@\" > \"${CALL_DIR}/${n}.args\"",
			"  if [ \"${2:-}\" = graphql ]; then [ \"${GRAPHQL_OK}\" = 1 ] || return 1; cat \"${GRAPHQL_FILE}\"; return 0; fi",
			"  case \"${2:-}\" in",
			"    */update-branch) return \"${UPDATE_RC}\" ;;",
			"    */labels*) [ \"${LABELS_RC}\" = 0 ] || return 1; printf '%s' \"${LABELS_OUT}\"; return 0 ;;",
			"    */comments|*/comments/*) [ \"${MARKER_RC}\" = 0 ] || return \"${MARKER_RC}\"; echo '{\"id\": 555}'; return 0 ;;",
			"  esac",
			"  return 0",
			"}",
			"gh_retry() { \"$@\"; }",
			"UNBLOCK_TRUSTED_LOGIN=''",
			f"unblock_trusted_login() {{ UNBLOCK_TRUSTED_LOGIN={shlex.quote(login)}; printf '%s' \"${{UNBLOCK_TRUSTED_LOGIN}}\"; }}",
			"tg_send_msg() { printf '%s\\t%s\\n' \"${2:-}\" \"${1//$'\\n'/ }\" >> \"${TG_LOG}\"; [ \"${TG_OK}\" = 1 ] || return 1; echo 4242; }",
			"_gh_url() { printf 'https://github.com/o/r/%s' \"$1\"; }",
		]
		if not tg_configured:
			lines.append("tg_alert_configured() { return 1; }")
		for key, value in (env or {}).items():
			lines.append(f"{key}={shlex.quote(value)}")
		lines += [block, BLOCK_END, 'echo "SLICE_DONE"']
		harness = tmp_path / "harness.sh"
		harness.write_text("\n".join(lines) + "\n", encoding="utf-8")
		result = subprocess.run(
			["bash", str(harness)],
			capture_output=True,
			text=True,
			timeout=120,
			cwd=str(tmp_path),
			env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
		)
		gh_calls = []
		for path in sorted(calls.glob("*.args"), key=lambda p: int(p.stem)):
			gh_calls.append(path.read_text(encoding="utf-8").split("\0")[:-1])
		tg = (tmp_path / "tg.log").read_text(encoding="utf-8").splitlines() if (tmp_path / "tg.log").exists() else []
		parks = [json.loads(line) for line in (tmp_path / "park.log").read_text(encoding="utf-8").splitlines()] if (tmp_path / "park.log").exists() else []
	out = result.stdout.splitlines()
	assert result.returncode == 0, result.stderr
	assert "SLICE_DONE" in out, result.stderr
	return {
		"stdout": result.stdout,
		"stderr": result.stderr,
		"recover": [RECOVER_RE.match(line).groupdict() for line in out if line.startswith("WORKFLOW_INTEGRITY_STALE_BRANCH_RECOVER ")],
		"alert": [ALERT_RE.match(line).groupdict() for line in out if line.startswith("AUTOMERGE_STALL_ALERT ")],
		"scan": [line for line in out if line.startswith("AUTOMERGE_STALL_SCAN ")],
		"calls": gh_calls,
		"writes": [call for call in gh_calls if call[1] != "graphql" and "/labels" not in call[1]],
		"label_reads": [call for call in gh_calls if "/labels" in call[1]],
		"tg": tg,
		"parks": parks,
	}


def _body(call: list[str]) -> str:
	return next(arg[len("body="):] for arg in call if arg.startswith("body="))


# ── Stale-branch recovery ────────────────────────────────────────────────


def test_automerge_stall_recovers_integrity_only_failure_without_linked_issue() -> None:
	# PR #909 shape: docs only, ai:review-skipped, no linked issue.
	run = _run_pass([_row(909)], [_node(909)])
	assert run["recover"] == [{"pr": "909", "head": HEAD_A, "outcome": "requested", "reason": "none"}]
	assert len(run["writes"]) == 2
	marker, update = run["writes"]
	assert marker[1] == "repos/o/r/issues/909/comments"
	assert f"<!-- ai:automerge-stall:v1 head={HEAD_A} recovered=1 alerted=0 -->" in _body(marker)
	assert update[1] == "repos/o/r/pulls/909/update-branch"
	assert update[2:] == ["-X", "PUT", "-f", f"expected_head_sha={HEAD_A}"]
	# Recovery ran this cycle, so the 30-hour stall does not alert yet.
	assert run["alert"] == [] and run["tg"] == [] and run["parks"] == []
	assert run["scan"] == ["AUTOMERGE_STALL_SCAN outcome=ok armed=1 recovered=1 alerted=0"]


def test_automerge_stall_graphql_batch_requests_required_rollup_and_files() -> None:
	run = _run_pass([_row(909)], [_node(909, failed_hours_ago=1)])
	graphql = [call for call in run["calls"] if call[1] == "graphql"]
	assert len(graphql) == 1
	query = graphql[0][-1]
	assert 'repository(owner: "o", name: "r")' in query
	for fragment in (
		"p909: pullRequest(number: 909)",
		"autoMergeRequest { enabledAt }",
		"files(first: 100) { totalCount nodes { path changeType } }",
		"isDraft",
		"isRequired(pullRequestNumber: 909)",
		"comments(last: 100)",
	):
		assert fragment in query


@pytest.mark.parametrize(
	("node_kwargs", "reason"),
	[
		({"files": (".github/workflows/ai-plan.yml",)}, "workflow_files_changed"),
		({"failing": ("ci/build",)}, "not_integrity_only"),
		({"failing": (INTEGRITY, "ci/build")}, "not_integrity_only"),
		({"files_total": 150}, "files_unverified"),
		({"contexts_total": 150}, "checks_unverified"),
		({"cross": True}, "fork_head"),
		({"comments": ((LOGIN, _marker(HEAD_A, recovered=1)),)}, "already_attempted"),
	],
)
def test_automerge_stall_recovery_skips(node_kwargs: dict, reason: str) -> None:
	run = _run_pass([_row(909)], [_node(909, failed_hours_ago=1, **node_kwargs)])
	assert run["recover"] == [{"pr": "909", "head": HEAD_A, "outcome": "skip", "reason": reason}]
	assert run["writes"] == []


def test_automerge_stall_recovery_disabled_switch() -> None:
	run = _run_pass([_row(909)], [_node(909, failed_hours_ago=1)], env={"WORKFLOW_INTEGRITY_STALE_BRANCH_RECOVER_ENABLED": "false"})
	assert run["recover"] == [{"pr": "909", "head": HEAD_A, "outcome": "skip", "reason": "disabled"}]
	assert run["writes"] == []


def test_automerge_stall_both_switches_off_skip_everything() -> None:
	run = _run_pass(
		[_row(909)],
		[_node(909)],
		env={"WORKFLOW_INTEGRITY_STALE_BRANCH_RECOVER_ENABLED": "false", "AUTOMERGE_STALL_ALERT_ENABLED": "false"},
	)
	assert run["scan"] == ["AUTOMERGE_STALL_SCAN outcome=skip reason=disabled"]
	assert run["calls"] == []


def test_automerge_stall_marker_write_failure_skips_update_branch() -> None:
	run = _run_pass([_row(909)], [_node(909, failed_hours_ago=1)], marker_rc=1)
	assert run["recover"] == [{"pr": "909", "head": HEAD_A, "outcome": "skip", "reason": "marker_write_failed"}]
	assert not any(call[1].endswith("/update-branch") for call in run["calls"])


def test_automerge_stall_update_rejected_is_logged() -> None:
	run = _run_pass([_row(909)], [_node(909, failed_hours_ago=1)], update_rc=1)
	assert run["recover"] == [{"pr": "909", "head": HEAD_A, "outcome": "failed", "reason": "update_rejected"}]


def test_automerge_stall_recovery_cycle_cap() -> None:
	numbers = list(range(901, 908))
	run = _run_pass([_row(n) for n in numbers], [_node(n, failed_hours_ago=1) for n in numbers])
	outcomes = [(line["pr"], line["outcome"], line["reason"]) for line in run["recover"]]
	assert outcomes == [(str(n), "requested", "none") for n in numbers[:5]] + [(str(n), "skip", "cycle_cap") for n in numbers[5:]]


def test_automerge_stall_recovery_needs_trusted_login() -> None:
	run = _run_pass([_row(909)], [_node(909, failed_hours_ago=1)], login="")
	assert run["recover"] == [{"pr": "909", "head": HEAD_A, "outcome": "skip", "reason": "identity_unavailable"}]
	assert run["writes"] == []


# ── Stuck auto-merge alert ───────────────────────────────────────────────


def test_automerge_stall_alerts_once_per_head() -> None:
	first = _run_pass([_row(909)], [_node(909, failing=("ci/build",))])
	assert len(first["alert"]) == 1
	alert = first["alert"][0]
	assert alert["outcome"] == "alerted" and alert["checks"] == "ci/build" and int(alert["hours"]) >= 24
	assert len(first["writes"]) == 1
	assert f"head={HEAD_A} recovered=0 alerted=1 -->" in _body(first["writes"][0])
	assert len(first["tg"]) == 1 and first["tg"][0].startswith("WARNING\t")
	assert "PR #909" in first["tg"][0] and "https://github.com/o/r/pull/909" in first["tg"][0]
	assert len(first["parks"]) == 1
	park = first["parks"][0]
	assert park[:2] == ["needs-human", "park"]
	assert park[park.index("--kind") + 1] == "pr"
	assert park[park.index("--stop") + 1] == "automerge-stall"
	assert park[park.index("--item") + 1] == "909"
	assert park[park.index("--trusted-login") + 1] == LOGIN
	assert first["scan"] == ["AUTOMERGE_STALL_SCAN outcome=ok armed=1 recovered=0 alerted=1"]

	# Same head with the trusted alerted marker: nothing is sent again.
	second = _run_pass([_row(909)], [_node(909, failing=("ci/build",), comments=((LOGIN, _marker(HEAD_A, alerted=1)),))])
	assert second["alert"] == [] and second["tg"] == [] and second["writes"] == []

	# A new head resets the marker and alerts again with a new marker comment;
	# the old head's alerted marker stays as the needs-human latch that
	# release_head_bound_needs_human_latches releases on the new head.
	third = _run_pass(
		[_row(909, head=HEAD_B)],
		[_node(909, head=HEAD_B, failing=("ci/build",), comments=((LOGIN, _marker(HEAD_A, alerted=1)),))],
	)
	assert [line["outcome"] for line in third["alert"]] == ["alerted"]
	assert third["writes"][0][1] == "repos/o/r/issues/909/comments"
	assert "PATCH" not in third["writes"][0]
	assert f"head={HEAD_B} recovered=0 alerted=1 -->" in _body(third["writes"][0])


def test_automerge_stall_alert_after_recovery_already_attempted() -> None:
	run = _run_pass([_row(909)], [_node(909, comments=((LOGIN, _marker(HEAD_A, recovered=1)),))])
	assert run["recover"][0]["reason"] == "already_attempted"
	assert [line["outcome"] for line in run["alert"]] == ["alerted"]
	assert f"head={HEAD_A} recovered=1 alerted=1 -->" in _body(run["writes"][0])
	# The alert always posts a new marker: its created_at binds the label, and
	# a later recovery PATCH of the same comment cannot move that time.
	assert run["writes"][0][1] == "repos/o/r/issues/909/comments"
	assert "PATCH" not in run["writes"][0]


def test_automerge_stall_alert_ignores_untrusted_marker() -> None:
	run = _run_pass([_row(909)], [_node(909, failing=("ci/build",), comments=(("someone", _marker(HEAD_A, recovered=1, alerted=1)),))])
	assert [line["outcome"] for line in run["alert"]] == ["alerted"]
	assert run["writes"][0][1] == "repos/o/r/issues/909/comments"


@pytest.mark.parametrize(
	("node_kwargs", "env"),
	[
		({"failed_hours_ago": 3, "armed_hours_ago": 30}, {}),
		({"failed_hours_ago": 30, "armed_hours_ago": 3}, {}),
		({}, {"AUTOMERGE_STALL_ALERT_HOURS": "0"}),
		({}, {"AUTOMERGE_STALL_ALERT_ENABLED": "false"}),
		({"required": False}, {}),
	],
)
def test_automerge_stall_no_alert(node_kwargs: dict, env: dict) -> None:
	run = _run_pass([_row(909)], [_node(909, failing=("ci/build",), **node_kwargs)], env=env)
	assert run["alert"] == [] and run["tg"] == [] and run["parks"] == [] and run["writes"] == []


def test_automerge_stall_newest_rerun_success_clears_failure() -> None:
	rerun = {"__typename": "StatusContext", "context": INTEGRITY, "state": "SUCCESS", "createdAt": _iso(1), "isRequired": True}
	run = _run_pass([_row(909)], [_node(909, extra_contexts=(rerun,))])
	assert run["recover"] == [] and run["alert"] == [] and run["writes"] == []


def test_automerge_stall_alert_marker_write_failure_sends_nothing() -> None:
	run = _run_pass([_row(909)], [_node(909, failing=("ci/build",))], marker_rc=1)
	assert [(line["outcome"], line["reason"]) for line in run["alert"]] == [("skip", "marker_write_failed")]
	assert run["tg"] == [] and run["parks"] == []


def test_automerge_stall_alert_send_failure_is_logged() -> None:
	run = _run_pass([_row(909)], [_node(909, failing=("ci/build",))], tg_ok=False)
	assert [line["outcome"] for line in run["alert"]] == ["send_failed"]


# ── Fail-open input handling ─────────────────────────────────────────────


def test_automerge_stall_list_failure_skips_once() -> None:
	run = _run_pass([], [], list_failed=True)
	assert run["scan"] == ["AUTOMERGE_STALL_SCAN outcome=skip reason=prefetch_unavailable"]
	assert run["calls"] == []


def test_automerge_stall_graphql_failure_skips_batch() -> None:
	run = _run_pass([_row(909)], [_node(909)], graphql_ok=False)
	assert run["scan"][0] == "AUTOMERGE_STALL_SCAN outcome=skip reason=prefetch_unavailable batch_offset=0"
	# Nothing was inspected, so the summary is not outcome=ok.
	assert run["scan"][-1] == "AUTOMERGE_STALL_SCAN outcome=skip reason=prefetch_unavailable armed=1 recovered=0 alerted=0"
	assert run["writes"] == [] and run["recover"] == [] and run["alert"] == []


def test_automerge_stall_no_armed_pr_makes_no_call() -> None:
	run = _run_pass([_row(1, armed=False), _row(2, draft=True)], [_node(1), _node(2)])
	assert run["calls"] == []
	assert run["scan"] == ["AUTOMERGE_STALL_SCAN outcome=ok armed=0 recovered=0 alerted=0"]


# ── Wiring contracts ─────────────────────────────────────────────────────


def test_automerge_stall_pass_runs_in_the_sweep_tail() -> None:
	script = POLLER_SCRIPT.read_text(encoding="utf-8")
	requeue = script.index('run_review_gate_rate_limit_requeue_pass || echo "REVIEW_GATE_RATE_LIMIT_REQUEUE')
	ours = script.index(BLOCK_END)
	dedup = script.index('issue_dedup_gate_pending_tick || echo "ISSUE_DEDUP_GATE')
	restore = script.rindex("\n_standalone_sweep_alert_level_restore\n")
	assert requeue < ours < dedup < restore
	assert script.count(BLOCK_END) == 1
	assert "--json number,headRefName,headRefOid,baseRefName,isDraft,isCrossRepository,headRepositoryOwner,autoMergeRequest \\" in script


def test_automerge_stall_switches_reach_both_poller_steps() -> None:
	steps = yaml.safe_load(POLL_WORKFLOW.read_text(encoding="utf-8"))
	all_steps = [step for job in steps["jobs"].values() for step in job.get("steps", [])]
	targets = [step for step in all_steps if step.get("name") == "Process each tracking issue" or step.get("id") == "standalone_pr_sweeps"]
	assert len(targets) == 2
	for step in targets:
		env = step["env"]
		assert env["WORKFLOW_INTEGRITY_STALE_BRANCH_RECOVER_ENABLED"] == "${{ vars.WORKFLOW_INTEGRITY_STALE_BRANCH_RECOVER_ENABLED || 'true' }}"
		assert env["AUTOMERGE_STALL_ALERT_ENABLED"] == "${{ vars.AUTOMERGE_STALL_ALERT_ENABLED || 'true' }}"
		assert env["AUTOMERGE_STALL_ALERT_HOURS"] == "${{ vars.AUTOMERGE_STALL_ALERT_HOURS || '24' }}"


def test_automerge_stall_agents_fragment_registers_prefixes() -> None:
	# Read through agents_text so the check holds before and after release
	# assembly folds (and deletes) the agents.d fragment.
	text = agents_text()
	for prefix in ("WORKFLOW_INTEGRITY_STALE_BRANCH_RECOVER", "AUTOMERGE_STALL_ALERT", "AUTOMERGE_STALL_SCAN"):
		assert f"LOG_PREFIX.name={prefix}\n" in text
		assert f"- `{prefix}`" in text


# ── Review fixes: fresh state, delivery rollback, input completeness ─────


def test_automerge_stall_skips_pr_no_longer_armed_in_fresh_read() -> None:
	node = _node(909, failed_hours_ago=1)
	node["autoMergeRequest"] = None
	drafted = _node(910, failed_hours_ago=1)
	drafted["isDraft"] = True
	run = _run_pass([_row(909), _row(910)], [node, drafted])
	assert run["recover"] == [] and run["alert"] == [] and run["writes"] == []


def test_automerge_stall_undelivered_alert_rolls_marker_back() -> None:
	run = _run_pass([_row(909)], [_node(909, failing=("ci/build",))], tg_ok=False, env={"NEEDS_HUMAN_DIGEST_ENABLED": "false"})
	assert [(line["outcome"], line["reason"]) for line in run["alert"]] == [("send_failed", "telegram")]
	assert "retry=true" in run["stdout"]
	claim, rollback = run["writes"]
	assert claim[1] == "repos/o/r/issues/909/comments"
	# The park did not run, so the claim is not a needs-human latch.
	assert f"head={HEAD_A} recovered=0 alerted=2 -->" in _body(claim)
	# The fresh claim is deleted, so retries add no comment per cycle.
	assert rollback[1:] == ["repos/o/r/issues/comments/555", "-X", "DELETE"]
	assert run["scan"] == ["AUTOMERGE_STALL_SCAN outcome=ok armed=1 recovered=0 alerted=0"]


def test_automerge_stall_missing_marker_in_truncated_comments_still_acts() -> None:
	# Skipping would repeat every cycle (the same page is read); acting
	# repeats at most once per head, because the new marker is then in view.
	node = _node(909)
	node["comments"]["pageInfo"]["hasPreviousPage"] = True
	run = _run_pass([_row(909)], [node])
	assert run["recover"] == [{"pr": "909", "head": HEAD_A, "outcome": "requested", "reason": "none"}]
	assert "comments_unverified" not in run["stdout"]


def test_automerge_stall_stale_required_check_blocks_integrity_only_recovery() -> None:
	stale = {"__typename": "CheckRun", "name": "ci/build", "conclusion": "STALE", "completedAt": _iso(30), "isRequired": True}
	run = _run_pass([_row(909)], [_node(909, extra_contexts=(stale,))])
	assert run["recover"][0]["reason"] == "not_integrity_only"
	assert [line["outcome"] for line in run["alert"]] == ["alerted"]


def test_automerge_stall_check_run_does_not_hide_failed_status_of_same_name() -> None:
	passing_run = {"__typename": "CheckRun", "name": INTEGRITY, "conclusion": "SUCCESS", "completedAt": _iso(1), "isRequired": True}
	run = _run_pass([_row(909)], [_node(909, failed_hours_ago=1, extra_contexts=(passing_run,))])
	assert run["recover"] == [{"pr": "909", "head": HEAD_A, "outcome": "requested", "reason": "none"}]


def test_automerge_stall_rename_counts_as_workflow_change() -> None:
	node = _node(909, failed_hours_ago=1)
	node["files"]["nodes"] = [{"path": "docs/moved.yml", "changeType": "RENAMED"}]
	run = _run_pass([_row(909)], [node])
	assert run["recover"] == [{"pr": "909", "head": HEAD_A, "outcome": "skip", "reason": "workflow_files_changed"}]


def test_automerge_stall_truncated_rollup_without_visible_failure_is_logged() -> None:
	node = _node(909, failing=(), contexts_total=150)
	run = _run_pass([_row(909)], [node])
	assert [(line["outcome"], line["reason"]) for line in run["alert"]] == [("skip", "checks_unverified")]
	assert run["writes"] == []


def test_automerge_stall_recovery_marker_does_not_claim_success() -> None:
	run = _run_pass([_row(909)], [_node(909, failed_hours_ago=1)])
	assert "requested an update of the branch" in _body(run["writes"][0])
	assert "updated the branch" not in _body(run["writes"][0])


def test_head_latch_release_recognises_the_alerted_marker() -> None:
	script = POLLER_SCRIPT.read_text(encoding="utf-8")
	release = script[script.index("release_head_bound_needs_human_latches() {"):]
	release = release[:release.index("\n}\n")]
	assert 'reason: "automerge_stall_head_moved"' in release
	assert release.count("claude_live_copy_premerge_cleared|automerge_stall_head_moved) pr=") == 4


# ── Review fixes, round 2 ────────────────────────────────────────────────


def test_automerge_stall_newer_optional_entry_does_not_hide_required_failure() -> None:
	optional = {"__typename": "StatusContext", "context": "ci/build", "state": "SUCCESS", "createdAt": _iso(1), "isRequired": False}
	run = _run_pass([_row(909)], [_node(909, failing=("ci/build",), extra_contexts=(optional,))])
	assert [line["outcome"] for line in run["alert"]] == ["alerted"]


def test_automerge_stall_failed_park_keeps_the_latch_marker() -> None:
	# needs-human park adds the label before its digest write, so a failed
	# park that left the label keeps alerted=1 (the label's latch) even when
	# Telegram failed too.
	run = _run_pass([_row(909)], [_node(909, failing=("ci/build",))], tg_ok=False, park_rc=1, labels=("ai:needs-human",))
	assert [line["outcome"] for line in run["alert"]] == ["send_failed"]
	assert "retry=false" in run["stdout"]
	assert len(run["label_reads"]) == 1
	assert len(run["writes"]) == 1
	assert f"head={HEAD_A} recovered=0 alerted=1 -->" in _body(run["writes"][0])


def test_automerge_stall_park_failed_before_the_label_rolls_back() -> None:
	# The park failed before the label landed and Telegram failed too: nothing
	# reached a person, so the marker rolls back and a later cycle retries.
	run = _run_pass([_row(909)], [_node(909, failing=("ci/build",))], tg_ok=False, park_rc=1)
	assert [line["outcome"] for line in run["alert"]] == ["send_failed"]
	assert "retry=true" in run["stdout"]
	claim, rollback = run["writes"]
	assert f"head={HEAD_A} recovered=0 alerted=1 -->" in _body(claim)
	assert rollback[1:] == ["repos/o/r/issues/comments/555", "-X", "DELETE"]
	assert run["scan"] == ["AUTOMERGE_STALL_SCAN outcome=ok armed=1 recovered=0 alerted=0"]


def test_automerge_stall_recovery_clock_does_not_age_an_unrelated_failure() -> None:
	# HEAD_A was recovered 30 hours ago; HEAD_B now fails ci/build, an hour
	# old. The recovery clock belongs to the integrity stall only.
	node = _node(909, head=HEAD_B, failing=("ci/build",), failed_hours_ago=1, parent=HEAD_A, comments=((LOGIN, _marker(HEAD_A, recovered=1)),))
	node["comments"]["nodes"][0]["createdAt"] = _iso(30)
	run = _run_pass([_row(909, head=HEAD_B)], [node])
	assert run["recover"] == [{"pr": "909", "head": HEAD_B, "outcome": "skip", "reason": "not_integrity_only"}]
	assert run["alert"] == [] and run["tg"] == [] and run["parks"] == [] and run["writes"] == []


def test_automerge_stall_alert_without_park_is_not_a_latch() -> None:
	run = _run_pass([_row(909)], [_node(909, failing=("ci/build",))], env={"NEEDS_HUMAN_DIGEST_ENABLED": "false"})
	assert [line["outcome"] for line in run["alert"]] == ["alerted"]
	assert f"head={HEAD_A} recovered=0 alerted=2 -->" in _body(run["writes"][0])
	assert run["parks"] == []
	# alerted=2 counts as already alerted on this head.
	again = _run_pass([_row(909)], [_node(909, failing=("ci/build",), comments=((LOGIN, _marker(HEAD_A, alerted=2)),))])
	assert again["alert"] == [] and again["writes"] == []


def test_automerge_stall_stops_recovering_once_the_alert_is_due() -> None:
	# HEAD_A was recovered 30 hours ago; the update produced HEAD_B (first
	# parent HEAD_A), which still fails integrity only. The stall clock starts
	# at the first recovery, so the alert fires instead of another update.
	node = _node(909, head=HEAD_B, failed_hours_ago=1, parent=HEAD_A, comments=((LOGIN, _marker(HEAD_A, recovered=1)),))
	node["comments"]["nodes"][0]["createdAt"] = _iso(30)
	run = _run_pass([_row(909, head=HEAD_B)], [node])
	assert run["recover"] == [{"pr": "909", "head": HEAD_B, "outcome": "skip", "reason": "alert_due"}]
	assert [line["outcome"] for line in run["alert"]] == ["alerted"]
	assert not any(call[1].endswith("/update-branch") for call in run["calls"])


def test_automerge_stall_recovers_a_new_head_before_the_alert_is_due() -> None:
	node = _node(909, head=HEAD_B, failed_hours_ago=1, armed_hours_ago=2, parent=HEAD_A, comments=((LOGIN, _marker(HEAD_A, recovered=1)),))
	node["comments"]["nodes"][0]["createdAt"] = _iso(2)
	run = _run_pass([_row(909, head=HEAD_B)], [node])
	assert run["recover"] == [{"pr": "909", "head": HEAD_B, "outcome": "requested", "reason": "none"}]


def test_automerge_stall_prefers_the_current_head_marker() -> None:
	# A -> B -> A: B's marker is newer, but A's marker still records A's state.
	comments = ((LOGIN, _marker(HEAD_A, recovered=1, alerted=1)), (LOGIN, _marker(HEAD_B)))
	run = _run_pass([_row(909)], [_node(909, comments=comments)])
	assert run["recover"][0]["reason"] == "already_attempted"
	assert run["alert"] == [] and run["writes"] == []


def test_automerge_stall_update_branch_is_one_request_per_attempt() -> None:
	script = POLLER_SCRIPT.read_text(encoding="utf-8")
	block = script[script.index(BLOCK_START):script.index(BLOCK_END)]
	assert 'GH_RETRY_MAX_ATTEMPTS=1 gh_retry gh api "repos/${repo}/pulls/${num}/update-branch"' in block


def test_head_latch_release_binds_trusted_stall_marker_on_created_at() -> None:
	script = POLLER_SCRIPT.read_text(encoding="utf-8")
	release = script[script.index("release_head_bound_needs_human_latches() {"):]
	release = release[:release.index("\n}\n")]
	assert '$stall_login != "" and ($c.user.login // "") == $stall_login' in release
	assert 'created_at: ($c.created_at // ""), login: ($c.user.login // ""), reason: "automerge_stall_head_moved"' in release
	assert "$c.updated_at" not in release
	assert 'elif [ "${hl_reason}" = "automerge_stall_head_moved" ]; then' in release
	# No printf | grep -q pipeline: pipefail turns an early match into a miss.
	assert "grep -q 'ai:automerge-stall:v1'" not in release
	assert "[[ \"${hl_comments}\" == *'ai:automerge-stall:v1'* ]]" in release
	assert release.count('test("(?:^|\\n)<!-- ai:automerge-stall:v1 head=[0-9a-f]{40} recovered=[01] alerted=1 -->") or contains(') == 3


# ── Review fixes, round 4 ────────────────────────────────────────────────


def test_automerge_stall_unconfigured_telegram_and_failed_park_rolls_back() -> None:
	# TG_BOT_SECRET is optional: with Telegram unconfigured and a park that
	# failed before the label, nobody was told, so the claim is rolled back.
	run = _run_pass([_row(909)], [_node(909, failing=("ci/build",))], tg_configured=False, park_rc=1)
	assert [line["outcome"] for line in run["alert"]] == ["park_failed"]
	assert "send=unconfigured" in run["stdout"] and "retry=true" in run["stdout"]
	assert run["tg"] == [] and len(run["label_reads"]) == 1
	claim, rollback = run["writes"]
	assert f"head={HEAD_A} recovered=0 alerted=1 -->" in _body(claim)
	assert rollback[1:] == ["repos/o/r/issues/comments/555", "-X", "DELETE"]
	assert run["scan"] == ["AUTOMERGE_STALL_SCAN outcome=ok armed=1 recovered=0 alerted=0"]


def test_automerge_stall_unconfigured_telegram_with_park_ok_keeps_the_alert() -> None:
	run = _run_pass([_row(909)], [_node(909, failing=("ci/build",))], tg_configured=False)
	assert [line["outcome"] for line in run["alert"]] == ["alerted"]
	assert "retry=false" in run["stdout"] and run["label_reads"] == []
	assert len(run["writes"]) == 1 and len(run["parks"]) == 1


def test_automerge_stall_extra_failure_does_not_postpone_a_due_integrity_alert() -> None:
	# The recovery episode ages the integrity entry even when another
	# required check fails beside it.
	node = _node(909, head=HEAD_B, failing=(INTEGRITY, "ci/build"), failed_hours_ago=1, parent=HEAD_A, comments=((LOGIN, _marker(HEAD_A, recovered=1)),))
	node["comments"]["nodes"][0]["createdAt"] = _iso(30)
	run = _run_pass([_row(909, head=HEAD_B)], [node])
	assert run["recover"][0]["reason"] == "not_integrity_only"
	assert [line["outcome"] for line in run["alert"]] == ["alerted"]
	assert int(run["alert"][0]["hours"]) >= 29


def test_automerge_stall_recovery_of_an_unrelated_head_starts_no_episode() -> None:
	# HEAD_A was recovered 30 hours ago, but HEAD_B is not the merge commit
	# update-branch made from it: a new integrity failure gets its own update.
	node = _node(909, head=HEAD_B, failed_hours_ago=1, parent="c" * 40, comments=((LOGIN, _marker(HEAD_A, recovered=1)),))
	node["comments"]["nodes"][0]["createdAt"] = _iso(30)
	run = _run_pass([_row(909, head=HEAD_B)], [node])
	assert run["recover"] == [{"pr": "909", "head": HEAD_B, "outcome": "requested", "reason": "none"}]
	assert run["alert"] == []


def test_automerge_stall_episode_clock_ignores_an_earlier_separate_episode() -> None:
	# HEAD_C was recovered 100 hours ago (an earlier episode); HEAD_A was
	# recovered 2 hours ago and produced HEAD_B. Only the chained recovery
	# ages HEAD_B, so it is recovered rather than sent to alert_due.
	head_c = "c" * 40
	comments = ((LOGIN, _marker(head_c, recovered=1)), (LOGIN, _marker(HEAD_A, recovered=1)))
	node = _node(909, head=HEAD_B, failed_hours_ago=1, armed_hours_ago=200, parent=HEAD_A, comments=comments)
	node["comments"]["nodes"][0]["createdAt"] = _iso(100)
	node["comments"]["nodes"][1]["createdAt"] = _iso(2)
	run = _run_pass([_row(909, head=HEAD_B)], [node])
	assert run["recover"] == [{"pr": "909", "head": HEAD_B, "outcome": "requested", "reason": "none"}]
	assert run["alert"] == []


def test_automerge_stall_long_check_name_list_is_capped() -> None:
	names = tuple(f"ci/matrix-leg-{idx:03d}" for idx in range(60))
	run = _run_pass([_row(909)], [_node(909, failing=names)])
	assert len(run["tg"]) == 1 and len(run["tg"][0]) < 1000


# ── Review fixes, round 5 ────────────────────────────────────────────────


def _episode_marker(head: str, since_hours_ago: float) -> str:
	since = int((datetime.now(timezone.utc) - timedelta(hours=since_hours_ago)).timestamp())
	return f"Recovery note.\n\n<!-- ai:automerge-stall-episode:v1 since={since} -->\n\n<!-- ai:automerge-stall:v1 head={head} recovered=1 alerted=0 -->"


def _since(body: str) -> int:
	match = re.search(r"<!-- ai:automerge-stall-episode:v1 since=([0-9]+) -->", body)
	assert match, body
	return int(match.group(1))


def test_automerge_stall_episode_clock_ignores_unrelated_recovery_inside_the_window() -> None:
	# HEAD_C was recovered 25 hours ago (another head, not an ancestor);
	# HEAD_A was recovered 2 hours ago and produced HEAD_B. Only the parent's
	# recovery ages HEAD_B, so it is recovered rather than sent to alert_due.
	head_c = "c" * 40
	comments = ((LOGIN, _marker(head_c, recovered=1)), (LOGIN, _marker(HEAD_A, recovered=1)))
	node = _node(909, head=HEAD_B, failed_hours_ago=1, armed_hours_ago=200, parent=HEAD_A, comments=comments)
	node["comments"]["nodes"][0]["createdAt"] = _iso(25)
	node["comments"]["nodes"][1]["createdAt"] = _iso(2)
	run = _run_pass([_row(909, head=HEAD_B)], [node])
	assert run["recover"] == [{"pr": "909", "head": HEAD_B, "outcome": "requested", "reason": "none"}]
	assert run["alert"] == []
	# The new recovery carries the parent's episode start forward.
	expected = int((datetime.now(timezone.utc) - timedelta(hours=2)).timestamp())
	assert abs(_since(_body(run["writes"][0])) - expected) < 120


def test_automerge_stall_first_recovery_starts_a_new_episode() -> None:
	run = _run_pass([_row(909)], [_node(909, failed_hours_ago=1)])
	assert abs(_since(_body(run["writes"][0])) - int(datetime.now(timezone.utc).timestamp())) < 120


def test_automerge_stall_episode_start_travels_along_the_chain() -> None:
	# HEAD_A's recovery 1 hour ago continued an episode that began 30 hours
	# ago; HEAD_B (first parent HEAD_A) is therefore due for the alert.
	node = _node(909, head=HEAD_B, failed_hours_ago=1, parent=HEAD_A, comments=((LOGIN, _episode_marker(HEAD_A, 30)),))
	node["comments"]["nodes"][0]["createdAt"] = _iso(1)
	run = _run_pass([_row(909, head=HEAD_B)], [node])
	assert run["recover"] == [{"pr": "909", "head": HEAD_B, "outcome": "skip", "reason": "alert_due"}]
	assert [line["outcome"] for line in run["alert"]] == ["alerted"]
	assert int(run["alert"][0]["hours"]) >= 29


def test_automerge_stall_unreadable_labels_flag_the_alert_for_recheck() -> None:
	run = _run_pass([_row(909)], [_node(909, failing=("ci/build",))], tg_configured=False, park_rc=1, labels_rc=1)
	assert [line["outcome"] for line in run["alert"]] == ["park_failed"]
	assert "retry=recheck" in run["stdout"]
	claim, flag = run["writes"]
	assert claim[1] == "repos/o/r/issues/909/comments"
	assert flag[1:4] == ["repos/o/r/issues/comments/555", "-X", "PATCH"]
	# The latch stays (the label may be there), flagged for a later re-check.
	assert f"head={HEAD_A} recovered=0 alerted=1 -->" in _body(flag)
	assert "<!-- ai:automerge-stall-unconfirmed:v1 -->" in _body(flag)
	assert run["scan"] == ["AUTOMERGE_STALL_SCAN outcome=ok armed=1 recovered=0 alerted=0"]


def _unconfirmed_marker() -> str:
	return f"Alert.\n\n<!-- ai:automerge-stall-unconfirmed:v1 -->\n\n<!-- ai:automerge-stall:v1 head={HEAD_A} recovered=0 alerted=1 -->"


def test_automerge_stall_unconfirmed_alert_without_label_is_sent_again() -> None:
	node = _node(909, failing=("ci/build",), comments=((LOGIN, _unconfirmed_marker()),))
	run = _run_pass([_row(909)], [node])
	assert [line["outcome"] for line in run["alert"]] == ["alerted"]
	assert run["writes"][0][1] == "repos/o/r/issues/909/comments"
	assert len(run["tg"]) == 1 and len(run["parks"]) == 1


def test_automerge_stall_unconfirmed_alert_with_label_is_confirmed() -> None:
	node = _node(909, failing=("ci/build",), labels=("ai:needs-human",), comments=((LOGIN, _unconfirmed_marker()),))
	run = _run_pass([_row(909)], [node])
	assert [(line["outcome"], line["reason"]) for line in run["alert"]] == [("skip", "delivery_confirmed")]
	assert len(run["writes"]) == 1
	confirm = run["writes"][0]
	assert confirm[1:4] == ["repos/o/r/issues/comments/100", "-X", "PATCH"]
	assert f"head={HEAD_A} recovered=0 alerted=1 -->" in _body(confirm)
	assert "automerge-stall-unconfirmed" not in _body(confirm)
	assert run["tg"] == [] and run["parks"] == []


def test_automerge_stall_rollback_delete_is_one_attempt() -> None:
	script = POLLER_SCRIPT.read_text(encoding="utf-8")
	block = script[script.index(BLOCK_START):script.index(BLOCK_END)]
	assert 'GH_RETRY_MAX_ATTEMPTS=1 gh_retry gh api "repos/${repo}/issues/comments/${alert_cid}" -X DELETE' in block
