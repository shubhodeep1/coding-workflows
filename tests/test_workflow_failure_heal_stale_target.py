"""Stale per-target heal retirement (issue #11369).

The heal intake counted every open ai:workflow-heal issue against
max_open_issues, so heal issues for already merged or closed targets that had
gone quiet made it skip new reports (#11285's report, 2026-12-16). Before the
budget check the intake now closes (not_planned) an open, pipeline-authored
heal issue scoped to one issue or PR (header `source=<repo>#<N>`) whose target
is closed or merged and whose newest occurrence is older than
HEAL_STALE_TARGET_QUIET_HOURS (default 72).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_workflow_failure_heal as base  # noqa: E402

heal = base.heal
SELF_REPO = base.SELF_REPO
CONSUMER_REPO = base.CONSUMER_REPO
LOGIN = "workflow-bot"
NOW = datetime(2026, 12, 16, 5, 0, tzinfo=timezone.utc)
FP_OTHER = "a" * 64


def _ts(value: datetime) -> str:
	return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _per_target_heal(number: int, target: int, *, created: datetime, author: str = LOGIN, fp: str | None = None,
		repo: str = SELF_REPO, target_repo: str = CONSUMER_REPO, title: str | None = None, extra_markers: str = "",
		labels: list[str] | None = None, source: str | None = None, state: str = "open") -> dict:
	fp = fp or f"{number:064x}"
	body = (
		f"<!-- {heal.MARKER_PREFIX}fp={fp} -->\n"
		f"<!-- {heal.MARKER_PREFIX}gen=1 -->\n"
		f"<!-- {heal.MARKER_PREFIX}root={fp} -->\n"
		f"<!-- {heal.MARKER_PREFIX}source={source or f'{target_repo}#{target}'} -->\n"
		f"{extra_markers}"
		"\nAI Review & Autofix failed.\n"
	)
	return {
		"number": number,
		"state": state,
		"state_reason": None,
		"title": title or f"Workflow failure: AI Review & Autofix on {target_repo}#{target}",
		"body": body,
		"author": author,
		"created_at": _ts(created),
		"closed_at": None,
		"html_url": f"https://github.com/{repo}/issues/{number}",
		"pull_request": False,
		"labels": labels if labels is not None else [heal.HEAL_LABEL],
		"repository": repo,
	}


def _counter_comment(last: datetime, first: datetime | None = None) -> dict:
	first = first or last - timedelta(days=1)
	body = (
		f"{heal.OCCURRENCE_MARKER_LINE}\n"
		f"<!-- {heal.MARKER_PREFIX}occurrence-count:v1 count=2 first={_ts(first)} last={_ts(last)} -->\n"
		f"<!-- {heal.MARKER_PREFIX}occurrence-entry:v1 n=2 at={_ts(last)} -->\nrepeat\n"
	)
	# Posted when the counter was first written; edited in place since.
	return {"createdAt": _ts(first), "body": body}


def _legacy_occurrence(at: datetime) -> dict:
	return {"createdAt": _ts(at), "body": f"{heal.OCCURRENCE_MARKER_LINE}\nAnother occurrence.\n"}


def _heal_node(*, state: str = "OPEN", labels: list[str] | None = None, comments: list[dict] | None = None, open_prs: int = 0) -> dict:
	return {
		"issue": {
			"state": state,
			"labels": {"nodes": [{"name": name} for name in (labels or [heal.HEAL_LABEL])]},
			"comments": {"nodes": comments or []},
		},
		"pullRequests": {"totalCount": open_prs},
	}


def _target_node(typename: str, state: str) -> dict:
	node: dict = {"__typename": typename, "state": state, "closedAt": None if state == "OPEN" else "2026-12-01T00:00:00Z"}
	if typename == "PullRequest":
		node["mergedAt"] = "2026-12-01T00:00:00Z" if state == "MERGED" else None
	return {"issueOrPullRequest": node}


def _candidates(issues: list[dict], **kwargs) -> dict:
	kwargs.setdefault("pipeline_login", LOGIN)
	kwargs.setdefault("now", NOW)
	return heal.retire_stale_target_candidates(issues, **kwargs)


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def test_closed_and_merged_targets_quiet_past_threshold_are_retired() -> None:
	issues = [
		_per_target_heal(10, 986, created=NOW - timedelta(days=9)),
		_per_target_heal(11, 10808, created=NOW - timedelta(days=8), target_repo=SELF_REPO),
	]
	found = _candidates(issues)
	assert found["status"] == "candidates"
	assert [(c["repo"], c["number"], c["target_repo"], c["target_number"]) for c in found["candidates"]] == [
		(SELF_REPO, 10, CONSUMER_REPO, 986), (SELF_REPO, 11, SELF_REPO, 10808),
	]
	doc = {"data": {
		"h0": _heal_node(comments=[_counter_comment(NOW - timedelta(days=5))]),
		"t0": _target_node("Issue", "CLOSED"),
		"h1": _heal_node(comments=[_legacy_occurrence(NOW - timedelta(days=4))]),
		"t1": _target_node("PullRequest", "MERGED"),
	}}
	decision = heal.retire_stale_target_decide(found["candidates"], doc, now=NOW, quiet_hours=72)
	assert decision["kept"] == []
	assert decision["retire"] == [
		{"repo": SELF_REPO, "number": 10, "target": f"{CONSUMER_REPO}#986", "target_state": "closed", "last_occurrence": _ts(NOW - timedelta(days=5))},
		{"repo": SELF_REPO, "number": 11, "target": f"{SELF_REPO}#10808", "target_state": "merged", "last_occurrence": _ts(NOW - timedelta(days=4))},
	]
	comment = heal.retire_stale_target_comment(decision["retire"][1], 72)
	assert f"`{SELF_REPO}#10808`" in comment and "is merged" in comment
	assert f"<!-- {heal.STALE_TARGET_RETIRE_MARKER_TAG} target={SELF_REPO}#10808 last={_ts(NOW - timedelta(days=4))} -->" in comment


def test_open_target_is_kept() -> None:
	found = _candidates([_per_target_heal(10, 986, created=NOW - timedelta(days=9))])
	doc = {"data": {"h0": _heal_node(), "t0": _target_node("PullRequest", "OPEN")}}
	decision = heal.retire_stale_target_decide(found["candidates"], doc, now=NOW, quiet_hours=72)
	assert decision == {"retire": [], "kept": [{"repo": SELF_REPO, "number": 10, "reason": "target_open"}]}


def test_recent_occurrence_is_kept_from_any_author() -> None:
	found = _candidates([_per_target_heal(10, 986, created=NOW - timedelta(days=9)), _per_target_heal(11, 987, created=NOW - timedelta(days=8))])
	# The counter's last= is recent even though the comment was created long ago.
	recent_counter = _counter_comment(NOW - timedelta(hours=10), first=NOW - timedelta(days=8))
	# A legacy occurrence by a different login (job-token bot) still counts.
	other_author = dict(_legacy_occurrence(NOW - timedelta(hours=20)), author={"login": "github-actions[bot]"})
	doc = {"data": {
		"h0": _heal_node(comments=[recent_counter]), "t0": _target_node("Issue", "CLOSED"),
		"h1": _heal_node(comments=[other_author]), "t1": _target_node("Issue", "CLOSED"),
	}}
	decision = heal.retire_stale_target_decide(found["candidates"], doc, now=NOW, quiet_hours=72)
	assert decision["retire"] == []
	assert [k["reason"] for k in decision["kept"]] == ["recent_occurrence", "recent_occurrence"]


def test_recently_created_issue_is_not_a_candidate() -> None:
	found = _candidates([_per_target_heal(10, 986, created=NOW - timedelta(hours=30))])
	assert found["status"] == "none" and found["reason"] == "no_candidates"


def _red_main_line(key: str) -> str:
	return f"<!-- {heal.MARKER_PREFIX}{heal.HEAL_RED_MAIN_GROUP_MARKER_KEY}={key} -->"


def test_red_main_release_blocker_and_run_sources_are_never_candidates() -> None:
	key = "e" * 64
	# Header markers are the leading lines, so the red-main line goes right after `source=`.
	red_main = _per_target_heal(10, 986, created=NOW - timedelta(days=9), extra_markers=_red_main_line(key) + "\n")
	assert heal.parse_red_main_group_marker(red_main["body"]) == key
	blocker = _per_target_heal(11, 987, created=NOW - timedelta(days=9), title="Release blocker: stable gate is red")
	run_source = _per_target_heal(12, 988, created=NOW - timedelta(days=9), source=f"{SELF_REPO}#run")
	for issue in (red_main, blocker, run_source):
		found = _candidates([issue], exclude_red_main_group="")
		assert found["status"] == "none" and found["candidates"] == [] and found["unfiltered"] == 0, issue["number"]
	# Control: the same issue without the excluding property is a candidate.
	assert _candidates([_per_target_heal(13, 989, created=NOW - timedelta(days=9))])["status"] == "candidates"


def test_implementing_label_and_open_impl_pr_are_kept() -> None:
	labelled = _per_target_heal(10, 986, created=NOW - timedelta(days=9), labels=[heal.HEAL_LABEL, "ai:implementing"])
	assert _candidates([labelled])["candidates"] == []
	found = _candidates([_per_target_heal(11, 987, created=NOW - timedelta(days=9)), _per_target_heal(12, 988, created=NOW - timedelta(days=8))])
	doc = {"data": {
		"h0": _heal_node(labels=[heal.HEAL_LABEL, "ai:implementing"]), "t0": _target_node("Issue", "CLOSED"),
		"h1": _heal_node(open_prs=1), "t1": _target_node("Issue", "CLOSED"),
	}}
	decision = heal.retire_stale_target_decide(found["candidates"], doc, now=NOW, quiet_hours=72)
	assert [k["reason"] for k in decision["kept"]] == ["implementing", "open_impl_pr"]
	assert decision["retire"] == []


def test_non_pipeline_author_is_excluded() -> None:
	found = _candidates([_per_target_heal(10, 986, created=NOW - timedelta(days=9), author="someone-else")])
	assert found["candidates"] == [] and found["unfiltered"] == 1
	no_login = _candidates([_per_target_heal(10, 986, created=NOW - timedelta(days=9))], pipeline_login="")
	assert no_login["reason"] == "identity_unavailable" and no_login["unfiltered"] == 1


def test_current_report_keys_exclude_issue() -> None:
	issue = _per_target_heal(10, 986, created=NOW - timedelta(days=9), fp=FP_OTHER, extra_markers=f"<!-- {heal.MARKER_PREFIX}cause=c0ffee -->\n")
	assert _candidates([issue])["status"] == "candidates"
	assert _candidates([issue], exclude_fp=FP_OTHER)["candidates"] == []
	assert _candidates([issue], exclude_source=f"{CONSUMER_REPO}#986")["candidates"] == []
	assert _candidates([issue], exclude_cause="c0ffee")["candidates"] == []


def test_report_own_issue_is_never_a_candidate() -> None:
	issue = _per_target_heal(10, 986, created=NOW - timedelta(days=9))
	assert _candidates([issue])["status"] == "candidates"
	assert _candidates([issue], exclude_issue=f"{SELF_REPO.upper()}#10")["candidates"] == []
	assert _candidates([issue], exclude_issue=f"{SELF_REPO}#11")["status"] == "candidates"


def test_port_and_validation_heals_are_never_candidates() -> None:
	created = NOW - timedelta(days=9)
	port_title = _per_target_heal(10, 900, created=created, target_repo=SELF_REPO, title="[port to main] Workflow heal: x")
	port_body = _per_target_heal(11, 901, created=created, target_repo=SELF_REPO)
	port_body["body"] += "\n- **Ported from heal:** #901\n"
	validation_title = _per_target_heal(12, 986, created=created, title="Workflow heal: runtime validation harness failure (run/boot_failed)")
	validation_body = _per_target_heal(13, 987, created=created)
	validation_body["body"] += "\n- **Validation stage:** `run`\n"
	for issue in (port_title, port_body, validation_title, validation_body):
		found = _candidates([issue])
		assert found["candidates"] == [] and found["unfiltered"] == 0, issue["number"]


def test_quiet_hours_zero_disables_sweep() -> None:
	issue = _per_target_heal(10, 986, created=NOW - timedelta(days=9))
	assert _candidates([issue], quiet_hours=0) == {"status": "none", "reason": "disabled", "candidates": [], "unfiltered": 0}
	assert heal._retire_stale_target_quiet_hours("0") == 0
	assert heal._retire_stale_target_quiet_hours("abc") == 72
	assert heal._retire_stale_target_quiet_hours("") == 72
	assert heal._retire_stale_target_quiet_hours("-5") == 72


def test_query_drops_invalid_values_and_has_no_unvalidated_text() -> None:
	candidates = [
		{"repo": SELF_REPO, "number": 10, "created_at": "2026-12-01T00:00:00Z", "target_repo": CONSUMER_REPO, "target_number": 986},
		{"repo": 'evil") { x } #', "number": 11, "created_at": "", "target_repo": CONSUMER_REPO, "target_number": 1},
		{"repo": SELF_REPO, "number": "12 } y", "created_at": "", "target_repo": CONSUMER_REPO, "target_number": 1},
		{"repo": SELF_REPO, "number": 13, "created_at": "", "target_repo": "a/b\"", "target_number": 1},
		{"repo": SELF_REPO, "number": 14, "created_at": "", "target_repo": CONSUMER_REPO, "target_number": 0},
		# Same target as the first: one shared target alias.
		{"repo": SELF_REPO, "number": 15, "created_at": "2026-12-01T00:00:00Z", "target_repo": CONSUMER_REPO, "target_number": 986},
	]
	query = heal.retire_stale_target_query(candidates)
	assert query.startswith("query HealStaleTargetRetire { ")
	assert "evil" not in query and "} y" not in query and 'b\\"' not in query
	assert query.count("h0: repository(") == 1 and query.count("h1: repository(") == 1 and "h2:" not in query
	assert query.count("t0: repository(") == 1 and "t1:" not in query
	assert 'headRefName: "ai/issue-10"' in query and 'headRefName: "ai/issue-15"' in query
	assert heal.retire_stale_target_query([]) == ""


def test_partial_graphql_data_keeps_only_affected_candidates() -> None:
	found = _candidates([_per_target_heal(10, 986, created=NOW - timedelta(days=9)), _per_target_heal(11, 987, created=NOW - timedelta(days=8)), _per_target_heal(12, 988, created=NOW - timedelta(days=7))])
	doc = {
		"data": {"h0": _heal_node(), "t0": _target_node("Issue", "CLOSED"), "h1": None, "t1": _target_node("Issue", "CLOSED"), "h2": _heal_node(), "t2": None},
		"errors": [{"message": "Could not resolve to a Repository"}],
	}
	decision = heal.retire_stale_target_decide(found["candidates"], doc, now=NOW, quiet_hours=72)
	assert [entry["number"] for entry in decision["retire"]] == [10]
	assert decision["kept"] == [{"repo": SELF_REPO, "number": 11, "reason": "unreadable"}, {"repo": SELF_REPO, "number": 12, "reason": "target_unreadable"}]
	closed_heal = heal.retire_stale_target_decide(found["candidates"][:1], {"data": {"h0": _heal_node(state="CLOSED"), "t0": _target_node("Issue", "CLOSED")}}, now=NOW)
	assert closed_heal["kept"][0]["reason"] == "already_closed"
	assert heal.retire_stale_target_decide(found["candidates"], None, now=NOW)["retire"] == []


def test_cli_stages_always_exit_zero(tmp_path: Path) -> None:
	script = base.SCRIPTS_DIR / "workflow_failure_heal.py"
	issues = tmp_path / "issues.json"
	issues.write_text(json.dumps([_per_target_heal(10, 986, created=NOW - timedelta(days=9))]), encoding="utf-8")
	env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")

	def run(*args: str) -> subprocess.CompletedProcess[str]:
		return subprocess.run([sys.executable, str(script), "stale-target-retire", *args], capture_output=True, text=True, env=env, check=False)

	cand = run("--stage", "candidates", "--issues-json", str(issues), "--pipeline-login", LOGIN, "--now", _ts(NOW))
	assert cand.returncode == 0 and json.loads(cand.stdout)["status"] == "candidates"
	cand_file = tmp_path / "cand.json"
	cand_file.write_text(cand.stdout, encoding="utf-8")
	query = run("--stage", "query", "--candidates-json", str(cand_file))
	assert query.returncode == 0 and query.stdout.startswith("query HealStaleTargetRetire")
	missing = run("--stage", "decide", "--candidates-json", str(cand_file), "--graphql-json", str(tmp_path / "missing.json"))
	assert missing.returncode == 0 and json.loads(missing.stdout)["retire"] == []
	assert run("--stage", "candidates", "--issues-json", str(tmp_path / "missing.json")).returncode == 0
	assert run("--stage", "comment", "--entry-json", str(tmp_path / "missing.json")).stdout == ""


# ---------------------------------------------------------------------------
# Intake integration (stub gh)
# ---------------------------------------------------------------------------


def _intake_fixture() -> tuple[list[dict], dict]:
	now = datetime.now(timezone.utc).replace(microsecond=0)
	stale = [
		_per_target_heal(201, 986, created=now - timedelta(days=12)),
		_per_target_heal(202, 10808, created=now - timedelta(days=11), target_repo=SELF_REPO),
		_per_target_heal(203, 11089, created=now - timedelta(days=10), target_repo=SELF_REPO),
	]
	others = [base._heal_issue(100 + i, state="open", fp=f"{i + 1:064x}") for i in range(7)]
	for issue in others:
		issue.update({"title": f"Workflow failure #{issue['number']}", "author": LOGIN, "labels": [heal.HEAL_LABEL]})
	response = {"data": {
		"h0": _heal_node(comments=[_counter_comment(now - timedelta(days=9))]), "t0": _target_node("Issue", "CLOSED"),
		"h1": _heal_node(comments=[_legacy_occurrence(now - timedelta(days=5))]), "t1": _target_node("PullRequest", "MERGED"),
		"h2": _heal_node(), "t2": _target_node("PullRequest", "MERGED"),
	}}
	return stale + others, response


def test_intake_retires_stale_target_heals_and_files_new_report() -> None:
	heal_issues, response = _intake_fixture()
	state = base._intake_state(heal_issues=heal_issues, graphql_response=response)
	result, state_after, _ = base._run_intake(base._consumer_payload(), state, diagnosis=base.DIAG_WORKFLOW_DEFECT)
	assert result.returncode == 0, result.stderr + result.stdout
	assert "skip reason=budget_exhausted" not in result.stdout
	assert len(state_after.get("graphql_queries", [])) == 1
	patched = state_after.get("issues_patched", [])
	assert [p["path"] for p in patched] == [f"repos/{SELF_REPO}/issues/{n}" for n in (201, 202, 203)]
	for entry in patched:
		assert entry["fields"] == ["state=closed", "state_reason=not_planned"]
	retire_comments = [c for c in state_after.get("comments_posted", []) if heal.STALE_TARGET_RETIRE_MARKER_TAG in c["body"]]
	assert sorted(c["path"] for c in retire_comments) == [f"repos/{SELF_REPO}/issues/{n}/comments" for n in (201, 202, 203)]
	for number, target in ((201, f"{CONSUMER_REPO}#986"), (202, f"{SELF_REPO}#10808"), (203, f"{SELF_REPO}#11089")):
		assert f"WORKFLOW_HEAL_STALE_RETIRED issue={number} target={target} last_occurrence=" in result.stdout
	assert "WORKFLOW_HEAL stale_target_sweep outcome=retired reason=target_closed_quiet candidates=3 retired=3 kept=0" in result.stdout
	# The new report is filed (composed; the test harness keeps the scope guard off).
	assert "composed_issue" in state_after or state_after.get("issues_created")


def test_intake_graphql_failure_keeps_budget_outcome() -> None:
	heal_issues, _response = _intake_fixture()
	state = base._intake_state(heal_issues=heal_issues)
	result, state_after, _ = base._run_intake(base._consumer_payload(), state, diagnosis=base.DIAG_WORKFLOW_DEFECT)
	assert result.returncode == 0, result.stderr + result.stdout
	assert "WORKFLOW_HEAL stale_target_sweep outcome=skipped reason=graphql_failed candidates=3" in result.stdout
	assert "skip reason=budget_exhausted detail=max_open_issues" in result.stdout
	assert "issues_patched" not in state_after


def test_intake_uses_partial_graphql_data_on_nonzero_exit() -> None:
	heal_issues, response = _intake_fixture()
	response["data"]["h2"] = None
	response["errors"] = [{"message": "Could not resolve to an Issue"}]
	state = base._intake_state(heal_issues=heal_issues, graphql_response=response, graphql_exit_nonzero=True)
	result, state_after, _ = base._run_intake(base._consumer_payload(), state, diagnosis=base.DIAG_WORKFLOW_DEFECT)
	assert result.returncode == 0, result.stderr + result.stdout
	assert len(state_after.get("graphql_queries", [])) == 1
	assert [p["path"] for p in state_after.get("issues_patched", [])] == [f"repos/{SELF_REPO}/issues/{n}" for n in (201, 202)]
	assert "WORKFLOW_HEAL stale_target_sweep outcome=retired reason=target_closed_quiet candidates=3 retired=2 kept=1" in result.stdout


def test_intake_without_candidates_makes_no_graphql_call() -> None:
	many_open = [base._heal_issue(100 + i, state="open", fp=f"{i:064x}") for i in range(10)]
	result, state_after, _ = base._run_intake(base._consumer_payload(), base._intake_state(heal_issues=many_open), diagnosis=base.DIAG_WORKFLOW_DEFECT)
	assert result.returncode == 0
	assert "WORKFLOW_HEAL stale_target_sweep outcome=none" in result.stdout
	assert "graphql_queries" not in state_after
	assert "skip reason=budget_exhausted detail=max_open_issues" in result.stdout


def test_intake_quiet_hours_zero_turns_sweep_off() -> None:
	heal_issues, response = _intake_fixture()
	state = base._intake_state(heal_issues=heal_issues, graphql_response=response)
	result, state_after, _ = base._run_intake(base._consumer_payload(), state, diagnosis=base.DIAG_WORKFLOW_DEFECT, extra_env={"HEAL_STALE_TARGET_QUIET_HOURS": "0"})
	assert result.returncode == 0, result.stderr + result.stdout
	assert "WORKFLOW_HEAL stale_target_sweep outcome=disabled" in result.stdout
	assert "graphql_queries" not in state_after and "issues_patched" not in state_after
	assert "skip reason=budget_exhausted detail=max_open_issues" in result.stdout


def test_workflow_passes_quiet_hours_with_default() -> None:
	text = base.INTAKE_WORKFLOW.read_text(encoding="utf-8")
	# Both jobs that run the intake (intake, recovery-scan) carry it.
	assert text.count("HEAL_STALE_TARGET_QUIET_HOURS: ${{ vars.HEAL_STALE_TARGET_QUIET_HOURS || '72' }}") == 2
	intake = (base.SCRIPTS_DIR / "workflow_failure_heal_intake.sh").read_text(encoding="utf-8")
	assert '_positive_or_default "${HEAL_STALE_TARGET_QUIET_HOURS:-}" 72' in intake
	# The sweep runs before the main budget decision.
	assert intake.index('_heal_retire_stale_targets "${ISSUES_FILE}"') < intake.index('python3 "${HEAL_PY}" budget "${BUDGET_ARGS[@]}" > "${DECISION_FILE}"')
