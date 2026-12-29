"""Base-red optional check person hold in the orchestrator poller (issue #12284).

fun-token-multi-chain PR #1187 passed review, but its optional
`Dependency Audit Gate (solana)` check stayed red, as it already was on
`main`. The #11281 gate (unchanged) withheld auto-merge, and the PR sat with
no hold, no alert and no owner. These tests run the real pass from
scripts/orchestrate_poll_process.sh with stubbed GitHub, Telegram and
needs-human helpers: the pass posts the evidence, parks the PR for a person
and alerts, once per head, and never merges.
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
BASE_OID = "c" * 40
AUDIT = "Dependency Audit Gate (solana)"
LINT = "Lint docs"

BLOCK_START = 'STALL_BASE_RED_CHECK_MARKER_TAG="ai:base-red-check:v1"'
BLOCK_END = 'run_stall_base_red_check_pass || echo "STALL_BASE_RED_CHECK pr=none head=none outcome=skip reason=error rc=$?"'

LOG_RE = re.compile(
	r"^STALL_BASE_RED_CHECK pr=(?P<pr>[0-9]+|none) head=(?P<head>[0-9a-f]{40}|none) "
	r"outcome=(?P<outcome>judge|skip) reason=(?P<reason>[a-z_]+)(?P<extra>.*)$"
)


def _require_jq() -> None:
	if shutil.which("jq") is None:
		pytest.skip("jq binary not available in test environment")


def _row(number: int, *, head: str = HEAD_A, armed: bool = False, draft: bool = False, cross: bool = False) -> dict:
	return {
		"number": number,
		"headRefName": f"feature/{number}",
		"headRefOid": head,
		"baseRefName": "main",
		"isDraft": draft,
		"isCrossRepository": cross,
		"headRepositoryOwner": {"login": "o"},
		"autoMergeRequest": {"enabledAt": "2026-12-27T10:00:00Z"} if armed else None,
	}


def _run_url(run_id: int) -> str:
	return f"https://github.com/o/r/actions/runs/{run_id}/job/{run_id + 1}"


def _pr_node(
	number: int,
	*,
	head: str = HEAD_A,
	rollup_oid: str | None = None,
	base: str = "main",
	gate: str | None = "SUCCESS",
	gate_creator: str = LOGIN,
	failing: tuple[str, ...] = (AUDIT,),
	required: bool = False,
	pending: tuple[str, ...] = (),
	labels: tuple[str, ...] = (),
	files: tuple[str, ...] = ("contracts/evm/Token.sol", "docs/notes.md"),
	files_total: int | None = None,
	contexts_total: int | None = None,
	details_url: str | None = None,
	state: str = "OPEN",
) -> dict:
	contexts: list[dict] = [
		{"__typename": "CheckRun", "name": "CI", "status": "COMPLETED", "conclusion": "SUCCESS", "completedAt": "2026-12-27T15:00:00Z", "detailsUrl": _run_url(900), "isRequired": True},
	]
	if gate is not None:
		contexts.append({"__typename": "StatusContext", "context": "ai-review/head-gate", "state": gate, "createdAt": "2026-12-27T15:20:00Z", "targetUrl": "", "creator": {"login": gate_creator}, "isRequired": False})
	for idx, name in enumerate(failing):
		contexts.append({
			"__typename": "CheckRun", "name": name, "status": "COMPLETED", "conclusion": "FAILURE",
			"completedAt": "2026-12-27T15:10:00Z",
			"detailsUrl": details_url if details_url is not None else _run_url(1000 + number * 10 + idx),
			"isRequired": required,
		})
	for name in pending:
		contexts.append({"__typename": "CheckRun", "name": name, "status": "IN_PROGRESS", "conclusion": None, "completedAt": None, "detailsUrl": _run_url(950), "isRequired": False})
	return {
		"number": number,
		"state": state,
		"isDraft": False,
		"headRefOid": head,
		"baseRefName": base,
		"labels": {"totalCount": len(labels), "nodes": [{"name": name} for name in labels]},
		"files": {"totalCount": len(files) if files_total is None else files_total, "nodes": [{"path": path} for path in files]},
		"commits": {"nodes": [{"commit": {"oid": rollup_oid or head, "statusCheckRollup": {"contexts": {
			"totalCount": len(contexts) if contexts_total is None else contexts_total,
			"nodes": contexts,
		}}}}]},
	}


def _base_node(states: dict[str, str], *, oid: str = BASE_OID) -> dict:
	nodes = []
	for idx, (name, state) in enumerate(states.items()):
		if state == "missing":
			continue
		entry = {"__typename": "CheckRun", "name": name, "status": "COMPLETED", "completedAt": "2026-12-27T09:00:00Z", "detailsUrl": _run_url(5000 + idx)}
		if state == "red":
			entry["conclusion"] = "FAILURE"
		elif state == "green":
			entry["conclusion"] = "SUCCESS"
		elif state == "pending":
			entry["status"] = "IN_PROGRESS"
			entry["conclusion"] = None
		nodes.append(entry)
	return {"target": {"oid": oid, "statusCheckRollup": {"contexts": {"totalCount": len(nodes), "nodes": nodes}}}}


def _marker_comment(head: str = HEAD_A, author: str = LOGIN, held: str = "1") -> dict:
	return {"id": 77, "user": {"login": author}, "body": f"Evidence.\n\n<!-- ai:base-red-check:v1 head={head} held={held} -->"}


def _run_pass(
	rows: list[dict],
	nodes: list[dict],
	*,
	base: dict | None = None,
	env: dict | None = None,
	graphql_ok: bool = True,
	base_ok: bool = True,
	comments: list[dict] | None = None,
	comments_ok: bool = True,
	marker_rc: int = 0,
	park_rc: int = 0,
	delete_rc: int = 0,
	patch_rc: int = 0,
	tg_ok: bool = True,
	labels: tuple[str, ...] = (),
	login: str = LOGIN,
	list_failed: bool = False,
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
		base_payload = {"data": {"repository": {"b0": base if base is not None else _base_node({AUDIT: "red"})}}}
		(tmp_path / "base.json").write_text(json.dumps(base_payload), encoding="utf-8")
		(tmp_path / "comments.json").write_text(json.dumps(comments or []), encoding="utf-8")
		calls = tmp_path / "calls"
		calls.mkdir()
		(tmp_path / "scripts").mkdir()
		(tmp_path / "scripts" / "operator_step_issue.py").write_text(
			"import json, os, sys\n"
			"with open(os.environ['PARK_LOG'], 'a', encoding='utf-8') as handle:\n"
			"    handle.write(json.dumps(sys.argv[1:]) + '\\n')\n"
			"sys.exit(int(os.environ.get('PARK_RC', '0')))\n",
			encoding="utf-8",
		)
		lines = [
			"set -euo pipefail",
			"GITHUB_REPOSITORY=o/r",
			f"STANDALONE_PRS=\"$(cat {shlex.quote(str(tmp_path / 'prs.json'))})\"",
			f"_conflict_sweep_list_failed={'true' if list_failed else 'false'}",
			f"GRAPHQL_FILE={shlex.quote(str(tmp_path / 'graphql.json'))}",
			f"BASE_FILE={shlex.quote(str(tmp_path / 'base.json'))}",
			f"COMMENTS_FILE={shlex.quote(str(tmp_path / 'comments.json'))}",
			f"GRAPHQL_OK={'1' if graphql_ok else '0'}",
			f"BASE_OK={'1' if base_ok else '0'}",
			f"COMMENTS_OK={'1' if comments_ok else '0'}",
			f"CALL_DIR={shlex.quote(str(calls))}",
			f"MARKER_RC={marker_rc}",
			f"DELETE_RC={delete_rc}",
			f"PATCH_RC={patch_rc}",
			f"TG_OK={'1' if tg_ok else '0'}",
			f"TG_LOG={shlex.quote(str(tmp_path / 'tg.log'))}",
			f"export PARK_LOG={shlex.quote(str(tmp_path / 'park.log'))}",
			f"export PARK_RC={park_rc}",
			f"LABELS_OUT={shlex.quote(json.dumps([{'name': name} for name in labels]))}",
			"gh() {",
			"  local n",
			"  n=\"$(ls \"${CALL_DIR}\" | wc -l | tr -d ' ')\"",
			"  printf '%s\\0' \"$@\" > \"${CALL_DIR}/${n}.args\"",
			"  if [ \"${2:-}\" = graphql ]; then",
			"    case \"${*: -1}\" in",
			"      *'ref(qualifiedName'*) [ \"${BASE_OK}\" = 1 ] || return 1; cat \"${BASE_FILE}\"; return 0 ;;",
			"    esac",
			"    [ \"${GRAPHQL_OK}\" = 1 ] || return 1; cat \"${GRAPHQL_FILE}\"; return 0",
			"  fi",
			"  case \"${2:-}\" in",
			"    *'/comments?per_page=100') [ \"${COMMENTS_OK}\" = 1 ] || return 1; cat \"${COMMENTS_FILE}\"; return 0 ;;",
			"    */labels*) printf '%s' \"${LABELS_OUT}\"; return 0 ;;",
			"    */issues/comments/*) case \" $* \" in *' DELETE '*) return \"${DELETE_RC}\" ;; *' PATCH '*) return \"${PATCH_RC}\" ;; esac; return 0 ;;",
			"    */comments) [ \"${MARKER_RC}\" = 0 ] || return \"${MARKER_RC}\"; printf '{\"id\": 555, \"html_url\": \"https://github.com/%s#issuecomment-555\"}' \"${2#repos/}\" | sed 's#/issues/\\([0-9]*\\)/comments#/pull/\\1#'; return 0 ;;",
			"  esac",
			"  return 0",
			"}",
			"gh_retry() { \"$@\"; }",
			"UNBLOCK_TRUSTED_LOGIN=''",
			f"unblock_trusted_login() {{ UNBLOCK_TRUSTED_LOGIN={shlex.quote(login)}; printf '%s' \"${{UNBLOCK_TRUSTED_LOGIN}}\"; }}",
			"tg_send_msg() { printf '%s\\t%s\\n' \"${2:-}\" \"${1//$'\\n'/ }\" >> \"${TG_LOG}\"; [ \"${TG_OK}\" = 1 ] || return 1; echo 4242; }",
		]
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
	logs = []
	for line in out:
		if line.startswith("STALL_BASE_RED_CHECK "):
			match = LOG_RE.match(line)
			assert match, line
			logs.append(match.groupdict())
	graphql = [call for call in gh_calls if call[1] == "graphql"]
	return {
		"stdout": result.stdout,
		"logs": logs,
		"per_pr": [entry for entry in logs if entry["pr"] != "none"],
		"calls": gh_calls,
		"pr_batches": [call for call in graphql if "ref(qualifiedName" not in call[-1]],
		"base_reads": [call for call in graphql if "ref(qualifiedName" in call[-1]],
		"posts": [call for call in gh_calls if call[1].endswith("/comments") and any(arg.startswith("body=") for arg in call)],
		"deletes": [call for call in gh_calls if "DELETE" in call],
		"patches": [call for call in gh_calls if "PATCH" in call],
		"tg": tg,
		"parks": parks,
	}


def _body(call: list[str]) -> str:
	return next(arg[len("body="):] for arg in call if arg.startswith("body="))


def _no_merge_calls(run: dict) -> None:
	for call in run["calls"]:
		joined = " ".join(call)
		assert "/merge" not in joined, call
		assert "update-branch" not in joined, call
		assert "pr merge" not in joined, call


# ── Hand-off ─────────────────────────────────────────────────────────────


def test_red_on_pr_and_base_hands_off_to_a_person_once() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187)])
	assert run["per_pr"] == [{
		"pr": "1187", "head": HEAD_A, "outcome": "judge", "reason": "none",
		"extra": " checks=1 park=ok send=ok retry=false",
	}]
	assert len(run["posts"]) == 1
	post = run["posts"][0]
	assert post[1] == "repos/o/r/issues/1187/comments"
	assert f"<!-- ai:base-red-check:v1 head={HEAD_A} held=1 -->" in _body(post)
	assert len(run["parks"]) == 1
	park = run["parks"][0]
	assert park[:2] == ["needs-human", "park"]
	assert park[park.index("--stop") + 1] == "base-red-check"
	assert park[park.index("--item") + 1] == "1187"
	assert park[park.index("--kind") + 1] == "pr"
	assert park[park.index("--trusted-login") + 1] == LOGIN
	assert park[park.index("--link") + 1] == "https://github.com/o/r/pull/1187#issuecomment-555"
	assert park[park.index("--reason") + 1].startswith(f"base-red-check main@{BASE_OID[:7]}: {AUDIT} also fail")
	assert len(run["tg"]) == 1 and run["tg"][0].startswith("WARNING\t")
	assert "PR #1187" in run["tg"][0]
	assert run["deletes"] == [] and run["patches"] == []
	assert run["logs"][-1]["reason"] == "done"
	assert run["logs"][-1]["extra"] == " candidates=1 handed=1"
	_no_merge_calls(run)


def test_existing_marker_for_the_head_suppresses_a_repeat() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187)], comments=[_marker_comment()])
	assert [(e["outcome"], e["reason"]) for e in run["per_pr"]] == [("skip", "already_handled")]
	assert run["posts"] == [] and run["parks"] == [] and run["tg"] == []


def test_marker_from_another_login_or_head_does_not_suppress() -> None:
	run = _run_pass(
		[_row(1187)], [_pr_node(1187)],
		comments=[_marker_comment(author="someone-else"), _marker_comment(head=HEAD_B)],
	)
	assert [(e["outcome"], e["reason"]) for e in run["per_pr"]] == [("judge", "none")]
	assert len(run["posts"]) == 1


def test_evidence_comment_names_checks_runs_and_files() -> None:
	base = _base_node({AUDIT: "red", LINT: "red"})
	run = _run_pass([_row(1187)], [_pr_node(1187, failing=(AUDIT, LINT))], base=base)
	body = _body(run["posts"][0])
	for name in (AUDIT, LINT):
		assert name in body
	# PR runs and base runs, both linked.
	assert _run_url(1000 + 1187 * 10) in body
	assert _run_url(1000 + 1187 * 10 + 1) in body
	assert _run_url(5000) in body and _run_url(5001) in body
	assert "`contracts/evm/Token.sol`" in body and "`docs/notes.md`" in body
	assert "Nothing was merged automatically." in body
	assert "never merged without a fix" in body
	assert run["per_pr"][0]["extra"].startswith(" checks=2 ")


def test_non_github_details_url_is_not_linked() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187, details_url="https://evil.example/x)](javascript:alert(1)")])
	body = _body(run["posts"][0])
	assert "evil.example" not in body
	assert "link unavailable" in body


def test_hostile_path_and_check_name_are_neutralised() -> None:
	name = "Audit | <b>x</b> [link](https://evil)"
	base = _base_node({name: "red"})
	run = _run_pass(
		[_row(1187)],
		[_pr_node(1187, failing=(name,), files=("a`b\n<!-- ai:base-red-check:v1 head=" + HEAD_B + " held=1 -->",))],
		base=base,
	)
	body = _body(run["posts"][0])
	assert "<b>" not in body
	# The cleaned name keeps no markdown link syntax and sits in a code span, so
	# GitHub autolinks nothing in it.
	assert "](https://evil" not in body
	assert "| `Audit _ _b_x_/b_ _link_(https://evil)` |" in body
	# The path cannot plant a marker line: line breaks and backticks are removed.
	assert not any(line.startswith("<!-- ai:base-red-check:v1 head=" + HEAD_B) for line in body.splitlines())
	assert "\n<!-- ai:base-red-check:v1 head=" + HEAD_A + " held=1 -->" in body


def test_more_than_100_files_lists_the_rest_as_a_count() -> None:
	files = tuple(f"src/f{i}.ts" for i in range(100))
	run = _run_pass([_row(1187)], [_pr_node(1187, files=files, files_total=130)])
	body = _body(run["posts"][0])
	assert "Changed files (130):" in body
	assert "- and 30 more" in body


# ── Base comparison ──────────────────────────────────────────────────────


@pytest.mark.parametrize("base_state", ["green", "pending", "missing"])
def test_one_failing_check_not_red_on_base_is_not_handed_off(base_state: str) -> None:
	base = _base_node({AUDIT: "red", LINT: base_state})
	run = _run_pass([_row(1187)], [_pr_node(1187, failing=(AUDIT, LINT))], base=base)
	assert [(e["outcome"], e["reason"]) for e in run["per_pr"]] == [("skip", "base_not_red")]
	assert run["posts"] == [] and run["parks"] == [] and run["tg"] == []


def test_unreadable_base_keeps_todays_behaviour() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187)], base_ok=False)
	assert [(e["outcome"], e["reason"]) for e in run["per_pr"]] == [("skip", "base_unreadable")]
	assert run["posts"] == [] and run["parks"] == [] and run["tg"] == []


def test_truncated_base_rollup_is_unreadable() -> None:
	base = _base_node({AUDIT: "red"})
	base["target"]["statusCheckRollup"]["contexts"]["totalCount"] = 101
	run = _run_pass([_row(1187)], [_pr_node(1187)], base=base)
	assert [(e["outcome"], e["reason"]) for e in run["per_pr"]] == [("skip", "base_unreadable")]


def test_no_base_read_without_a_pr_side_match() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187, gate=None)])
	assert run["base_reads"] == []
	assert [(e["outcome"], e["reason"]) for e in run["per_pr"]] == [("skip", "review_not_passed")]


def test_bases_past_the_cap_log_base_cap_and_rotate() -> None:
	rows = [_row(n) for n in range(1, 12)]
	nodes = [_pr_node(n, base=f"rel/b{n}") for n in range(1, 12)]
	# The CI runner sets its own GITHUB_RUN_NUMBER, which rotates the window.
	run = _run_pass(rows, nodes, env={"GITHUB_RUN_NUMBER": "0"})
	assert len(run["base_reads"]) == 1
	assert run["base_reads"][0][-1].count("ref(qualifiedName") == 10
	reasons = {e["pr"]: (e["outcome"], e["reason"]) for e in run["per_pr"]}
	assert reasons["11"] == ("skip", "base_cap")
	assert reasons["1"] == ("judge", "none")
	# The next tick's window starts at the base left out.
	run = _run_pass(rows, nodes, env={"GITHUB_RUN_NUMBER": "1"})
	assert 'b0: ref(qualifiedName: "refs/heads/rel/b11")' in run["base_reads"][0][-1]
	reasons = {e["pr"]: (e["outcome"], e["reason"]) for e in run["per_pr"]}
	assert reasons["11"] == ("judge", "none")
	assert reasons["10"] == ("skip", "base_cap")


def test_one_base_read_for_two_matches_on_the_same_base() -> None:
	run = _run_pass([_row(1187), _row(1188)], [_pr_node(1187), _pr_node(1188)])
	assert len(run["base_reads"]) == 1
	query = run["base_reads"][0][-1]
	assert query.count("ref(qualifiedName") == 1
	assert 'b0: ref(qualifiedName: "refs/heads/main")' in query
	assert sorted(e["pr"] for e in run["per_pr"] if e["outcome"] == "judge") == ["1187", "1188"]


# ── Today's behaviour ────────────────────────────────────────────────────


@pytest.mark.parametrize(
	("node", "reason"),
	[
		(_pr_node(1187, required=True), "required_check_failing"),
		(_pr_node(1187, gate=None), "review_not_passed"),
		(_pr_node(1187, gate="FAILURE"), "review_not_passed"),
		(_pr_node(1187, gate="PENDING"), "review_not_passed"),
		(_pr_node(1187, gate_creator="intruder"), "review_not_passed"),
		(_pr_node(1187, head=HEAD_B), "head_moved"),
		(_pr_node(1187, pending=("Slow job",)), "checks_pending"),
		(_pr_node(1187, contexts_total=150), "checks_unverified"),
		(_pr_node(1187, labels=("ai:needs-human",)), "already_held"),
	],
)
def test_ineligible_states_are_not_handed_off(node: dict, reason: str) -> None:
	run = _run_pass([_row(1187)], [node])
	assert [(e["outcome"], e["reason"]) for e in run["per_pr"]] == [("skip", reason)]
	assert run["posts"] == [] and run["parks"] == [] and run["tg"] == []
	_no_merge_calls(run)


def test_pr_without_failing_checks_logs_nothing() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187, failing=())])
	assert run["per_pr"] == []
	assert run["base_reads"] == []


@pytest.mark.parametrize("value", ["false", "0", "no", "OFF"])
def test_switch_off_makes_no_call(value: str) -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187)], env={"STALL_BASE_RED_CHECK_JUDGE_ENABLED": value})
	assert run["logs"] == [{"pr": "none", "head": "none", "outcome": "skip", "reason": "disabled", "extra": ""}]
	assert run["calls"] == []


def test_armed_draft_and_fork_prs_are_not_candidates() -> None:
	rows = [_row(1, armed=True), _row(2, draft=True), _row(3, cross=True)]
	run = _run_pass(rows, [_pr_node(1), _pr_node(2), _pr_node(3)])
	assert run["calls"] == []
	assert run["logs"][-1]["extra"] == " candidates=0 handed=0"


def test_failed_pr_batch_and_prefetch_failure_skip() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187)], graphql_ok=False)
	assert run["posts"] == [] and run["parks"] == []
	assert any(e["reason"] == "prefetch_unavailable" and "batch_offset=0" in e["extra"] for e in run["logs"])
	run = _run_pass([_row(1187)], [_pr_node(1187)], list_failed=True)
	assert run["calls"] == []
	assert run["logs"][0]["reason"] == "prefetch_unavailable"


def test_missing_identity_stops_before_any_read() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187)], login="")
	assert run["calls"] == []
	assert run["logs"][0]["reason"] == "identity_unavailable"


def test_unreadable_comments_skip_without_writing() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187)], comments_ok=False)
	assert [(e["outcome"], e["reason"]) for e in run["per_pr"]] == [("skip", "comments_unavailable")]
	assert run["posts"] == [] and run["parks"] == []


def test_failed_marker_write_skips_park_and_alert() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187)], marker_rc=1)
	assert [(e["outcome"], e["reason"]) for e in run["per_pr"]] == [("skip", "marker_write_failed")]
	assert run["parks"] == [] and run["tg"] == []


# ── Delivery and rollback ────────────────────────────────────────────────


def test_park_and_send_failing_without_label_deletes_the_claim() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187)], park_rc=1, tg_ok=False)
	assert len(run["deletes"]) == 1
	assert run["deletes"][0][1] == "repos/o/r/issues/comments/555"
	entry = run["per_pr"][0]
	assert entry["outcome"] == "judge" and entry["reason"] == "send_failed"
	assert "park=failed send=failed retry=true" in entry["extra"]
	assert run["logs"][-1]["extra"] == " candidates=1 handed=0"


def test_failed_park_with_label_present_keeps_the_claim() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187)], park_rc=1, tg_ok=False, labels=("ai:needs-human",))
	assert run["deletes"] == []
	assert "retry=false" in run["per_pr"][0]["extra"]


def test_failed_park_with_telegram_ok_keeps_the_claim() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187)], park_rc=1)
	assert run["deletes"] == []
	entry = run["per_pr"][0]
	assert entry["reason"] == "park_failed" and "park=failed send=ok" in entry["extra"]
	# The marker is rewritten to held=0 so later ticks retry only the park.
	assert entry["extra"].endswith(" park_pending=true")
	assert len(run["patches"]) == 1
	patch = run["patches"][0]
	assert patch[1] == "repos/o/r/issues/comments/555"
	assert f"<!-- ai:base-red-check:v1 head={HEAD_A} held=0 -->" in _body(patch)
	assert "held=1" not in _body(patch)


def test_held_0_marker_retries_only_the_park() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187)], comments=[_marker_comment(held="0")])
	assert run["posts"] == [] and run["tg"] == []
	assert len(run["parks"]) == 1
	park = run["parks"][0]
	assert park[park.index("--link") + 1] == "https://github.com/o/r/pull/1187#issuecomment-77"
	assert len(run["patches"]) == 1
	assert run["patches"][0][1] == "repos/o/r/issues/comments/77"
	assert f"head={HEAD_A} held=1 -->" in _body(run["patches"][0])
	assert run["per_pr"] == [{
		"pr": "1187", "head": HEAD_A, "outcome": "judge", "reason": "park_retry",
		"extra": " checks=1 park=ok send=skipped marker=held1",
	}]


def test_held_0_marker_with_park_failing_again_keeps_the_marker() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187)], comments=[_marker_comment(held="0")], park_rc=1)
	assert run["posts"] == [] and run["tg"] == [] and run["patches"] == []
	assert run["per_pr"][0]["extra"] == " checks=1 park=failed send=skipped marker=kept"


def test_held_0_marker_rewrite_failing_posts_a_separate_marker() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187)], comments=[_marker_comment(held="0")], patch_rc=1)
	assert len(run["parks"]) == 1 and run["tg"] == []
	assert len(run["patches"]) == 1
	assert len(run["posts"]) == 1
	post = run["posts"][0]
	assert post[1] == "repos/o/r/issues/1187/comments"
	assert _body(post).endswith(f"\n<!-- ai:base-red-check:v1 head={HEAD_A} held=1 -->")
	assert run["per_pr"][0]["extra"] == " checks=1 park=ok send=skipped marker=posted1"
	# The posted marker counts as handled on the next tick.
	later = _run_pass(
		[_row(1187)], [_pr_node(1187)],
		comments=[_marker_comment(held="0"), {"id": 78, "user": {"login": LOGIN}, "body": _body(post)}],
	)
	assert [(e["outcome"], e["reason"]) for e in later["per_pr"]] == [("skip", "already_handled")]
	assert later["parks"] == [] and later["posts"] == []


def test_failed_delete_drops_the_marker_instead() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187)], park_rc=1, tg_ok=False, delete_rc=1)
	assert len(run["deletes"]) == 1
	assert len(run["patches"]) == 1
	assert "ai:base-red-check" not in _body(run["patches"][0])
	assert "retry=true" in run["per_pr"][0]["extra"]


def test_digest_off_marks_held_2_and_skips_park() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187)], env={"NEEDS_HUMAN_DIGEST_ENABLED": "false"})
	assert run["parks"] == []
	assert f"head={HEAD_A} held=2 -->" in _body(run["posts"][0])
	assert "park=disabled send=ok" in run["per_pr"][0]["extra"]


# ── Wiring ───────────────────────────────────────────────────────────────


def test_pr_batch_query_reads_rollup_review_files_and_labels() -> None:
	run = _run_pass([_row(1187)], [_pr_node(1187)])
	assert len(run["pr_batches"]) == 1
	query = run["pr_batches"][0][-1]
	for fragment in (
		'repository(owner: "o", name: "r")',
		"p1187: pullRequest(number: 1187)",
		"headRefOid baseRefName",
		"labels(first: 30) { totalCount nodes { name } }",
		"files(first: 100) { totalCount nodes { path } }",
		"creator { login } isRequired(pullRequestNumber: 1187)",
		"detailsUrl url isRequired(pullRequestNumber: 1187)",
	):
		assert fragment in query


def test_block_never_calls_a_merge_endpoint() -> None:
	script = POLLER_SCRIPT.read_text(encoding="utf-8")
	block = script[script.index(BLOCK_START):script.index(BLOCK_END)]
	assert "/merge" not in block
	assert "update-branch" not in block
	assert "pr merge" not in block


def test_pass_runs_in_the_sweep_tail_after_the_stuck_automerge_pass() -> None:
	script = POLLER_SCRIPT.read_text(encoding="utf-8")
	automerge = script.index('run_automerge_stall_pass || echo "AUTOMERGE_STALL_SCAN')
	ours = script.index(BLOCK_END)
	dedup = script.index('issue_dedup_gate_pending_tick || echo "ISSUE_DEDUP_GATE')
	assert automerge < script.index(BLOCK_START) < ours < dedup


def test_workflow_passes_the_switch_wherever_the_stall_alert_switch_goes() -> None:
	workflow = yaml.safe_load(POLL_WORKFLOW.read_text(encoding="utf-8"))
	seen = 0
	for job in workflow["jobs"].values():
		for step in job.get("steps", []):
			env = step.get("env") or {}
			if "AUTOMERGE_STALL_ALERT_ENABLED" in env:
				seen += 1
				assert env.get("STALL_BASE_RED_CHECK_JUDGE_ENABLED") == "${{ vars.STALL_BASE_RED_CHECK_JUDGE_ENABLED || 'true' }}", step.get("name")
	assert seen >= 3


def test_script_defaults_the_switch_to_true() -> None:
	script = POLLER_SCRIPT.read_text(encoding="utf-8")
	assert '"${STALL_BASE_RED_CHECK_JUDGE_ENABLED:-true}"' in script


def test_log_prefix_is_registered() -> None:
	assert "LOG_PREFIX.name=STALL_BASE_RED_CHECK" in agents_text()
