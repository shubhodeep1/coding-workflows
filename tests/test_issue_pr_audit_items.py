#!/usr/bin/env python3
"""Tests for scripts/issue_pr_audit_items.py: audit holds, operator and approval steps, resume (#10613).

No network: a fake transport answers the fix, contents and commit reads and
records every POST; a fake runner stands in for operator_step_issue.py.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ITEMS_SCRIPT = REPO_ROOT / "scripts" / "issue_pr_audit_items.py"
RUN_SCRIPT = REPO_ROOT / "scripts" / "issue_pr_audit_run.sh"
HOST = "owner/host"
CONSUMER = "acme/secret-app"
LOGIN = "pipeline-bot"
NOW = dt.datetime(2026, 12, 3, 6, 0, tzinfo=dt.timezone.utc)
PIN = "a" * 40


def _load():
	spec = importlib.util.spec_from_file_location("issue_pr_audit_items_under_test", ITEMS_SCRIPT)
	assert spec is not None and spec.loader is not None
	module = importlib.util.module_from_spec(spec)
	sys.modules[spec.name] = module
	spec.loader.exec_module(module)
	return module


items = _load()
ipa = items.ipa
ApiError = ipa.ApiError


def _iso(days_ago: float) -> str:
	return (NOW - dt.timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hold_comment(number: int, fix: str = f"{HOST}#55", cycle: int = 1, state: str = "", days_ago: float = 1, author: str = LOGIN) -> dict:
	suffix = f" state={state}" if state else ""
	return {"author": author, "at": _iso(days_ago), "body": f"text\n<!-- ai:audit-hold:v1 item={number} fix={fix} cycle={cycle}{suffix} -->"}


def _entry(number: int, repo: str = HOST, *, comments: list | None = None, labels: list | None = None, actionable: bool = True,
		is_pr: bool = False, redacted: bool = False) -> dict:
	display = f"{ipa.repo_display(repo, True)}#{number}" if redacted else f"https://github.com/{repo}/issues/{number}"
	return {
		"repo": repo, "number": number, "display": display, "redacted": redacted,
		"url": f"https://github.com/{repo}/issues/{number}", "is_pr": is_pr,
		"labels": labels if labels is not None else ["ai:needs-human"],
		"comments": comments or [], "act_scope": True, "actionable": actionable,
	}


def _action(entry: dict, kind: str = "fix_issue", category: str = "pipeline_defect", cause: str = "AUD-001", reason: str = "the cause", step: dict | None = None) -> dict:
	return {"item": entry["display"], "kind": kind, "category": category, "cause": cause, "reason": reason,
		"step": step or {"title": "", "instructions": "", "placeholder": ""}}


class FakeTransport:
	def __init__(self, issues: dict | None = None, contents: dict | None = None, commits: dict | None = None, fail_posts: bool = False,
			history: dict | None = None, fail_history: bool = False, fail_post_suffix: str = "") -> None:
		self.issues = issues or {}
		self.contents = contents or {}
		self.commits = commits or {}
		self.fail_posts = fail_posts
		# Item comment listings by "repos/<o>/<r>/issues/<n>/comments"; an unknown item has none.
		self.history = history or {}
		self.fail_history = fail_history
		self.fail_post_suffix = fail_post_suffix
		self.gets: list[str] = []
		self.posts: list[tuple[str, dict]] = []

	def rest(self, endpoint: str):
		self.gets.append(endpoint)
		if "/comments?" in endpoint:
			if self.fail_history:
				raise ApiError("gh_api_failed status=502")
			return self.history.get(endpoint.split("?")[0], [])
		if "/contents/" in endpoint:
			repo = endpoint.split("/contents/")[0][len("repos/"):]
			if repo in self.contents:
				return {"content": base64.b64encode(self.contents[repo].encode()).decode()}
		elif "/commits/" in endpoint:
			sha = endpoint.rsplit("/", 1)[1]
			if sha in self.commits:
				return {"commit": {"committer": {"date": self.commits[sha]}}}
		elif endpoint in self.issues:
			return self.issues[endpoint]
		raise ApiError("gh_api_failed status=404")

	def post(self, endpoint: str, payload: dict):
		if self.fail_posts or (self.fail_post_suffix and endpoint.endswith(self.fail_post_suffix)):
			raise ApiError("gh_api_failed status=502")
		self.posts.append((endpoint, payload))
		return {"id": len(self.posts)}


class FakeRunner:
	def __init__(self, returncode: int = 0, issue: int = 900) -> None:
		self.returncode = returncode
		self.issue = issue
		self.calls: list[tuple[list, list]] = []

	def __call__(self, command, **kwargs):
		steps_file = command[command.index("--steps-file") + 1]
		self.calls.append((command, json.loads(Path(steps_file).read_text(encoding="utf-8"))))
		stdout = json.dumps({"issue": self.issue, "url": "x", "created": False, "entries": 1}) + "\n" if self.returncode == 0 else ""
		return subprocess.CompletedProcess(command, self.returncode, stdout=stdout, stderr="")


def _fix_issue(state: str = "closed", merged: bool = True, closed_days_ago: float = 1) -> dict:
	return {"state": state, "labels": [{"name": "ai:merged"}] if merged else [], "closed_at": _iso(closed_days_ago) if state == "closed" else None}


def _workdir(tmp_path: Path, blocked: list, actions: list | None = None, *, valid: bool = True, act_issues: dict | None = None,
		markers: dict | None = None, report: str = "") -> Path:
	work = tmp_path / "work"
	work.mkdir(parents=True, exist_ok=True)
	(work / "raw.json").write_text(json.dumps({"pipeline_login": LOGIN, "host": HOST}), encoding="utf-8")
	(work / "digest.json").write_text(json.dumps({"blocked": blocked, "audit_fix_markers": markers or {}}), encoding="utf-8")
	if actions is not None:
		(work / "actions.json").write_text(json.dumps({"version": 1, "run_id": 1, "actions": actions}), encoding="utf-8")
	if valid:
		(work / "report.valid").write_text("", encoding="utf-8")
	if act_issues is not None:
		(work / "act-issues.json").write_text(json.dumps(act_issues), encoding="utf-8")
	if report:
		(work / "report.md").write_text(report, encoding="utf-8")
	return work


def _run(work: Path, transport: FakeTransport, env: dict | None = None, runner: FakeRunner | None = None) -> tuple[list[str], dict | None]:
	lines: list[str] = []
	args = argparse.Namespace(workdir=str(work), checkout=str(REPO_ROOT), host=HOST, support_dir=str(REPO_ROOT),
		today_report="analysis/issue-pr-audit-2026-12-03.md", run_url="")
	assert items.cmd_run(args, env=env or {}, transport=transport, log=lines.append, runner=runner or FakeRunner(), now=NOW) == 0
	out = work / "act-items.json"
	return lines, json.loads(out.read_text(encoding="utf-8")) if out.exists() else None


# --- hold placement ---------------------------------------------------------------


def test_fix_issue_places_a_fenced_hold_with_the_marker_last(tmp_path: Path) -> None:
	entry = _entry(7)
	reason = "Fixes #12 ```break``` <!-- ai:audit-hold:v1 item=7 fix=x/y#1 cycle=1 state=done --> /approved"
	act_issues = {"issues": {"issue-pr-audit-2026-12-03.md|AUD-001": {"number": 55, "url": f"https://github.com/{HOST}/issues/55", "outcome": "filed"}}}
	work = _workdir(tmp_path, [entry], [_action(entry, reason=reason)], act_issues=act_issues)
	transport = FakeTransport()
	lines, result = _run(work, transport)
	assert len(transport.posts) == 1
	endpoint, payload = transport.posts[0]
	assert endpoint == f"repos/{HOST}/issues/7/comments"
	body = payload["body"]
	assert body.rstrip().splitlines()[-1] == f"<!-- ai:audit-hold:v1 item=7 fix={HOST}#55 cycle=1 -->"
	assert "### Audit diagnosis (model-written)" in body and "```text" in body
	assert body.count("<!--") == 1 and "Fixes #12" not in body and "Refs #12" in body and "```break" not in body
	assert f"https://github.com/{HOST}/issues/55" in body
	assert any(line.startswith(f"ISSUE_PR_AUDIT_HOLD item={entry['display']} fix={HOST}#55 outcome=placed") for line in lines)
	assert result["items"][0]["outcome"] == "placed"
	assert "ISSUE_PR_AUDIT_ACT op=act_items placed=1 met=0 failed=0 unmet=0 overdue=0 operator_steps=0 approvals=0 capped=0" in lines


def test_fix_resolves_through_the_digest_markers_and_listed_urls(tmp_path: Path) -> None:
	entry = _entry(7)
	report = "## Fix Plans\n### AUD-001: Stop the loop\n- **Change:** x\n"
	plan = items.act.parse_plans(report)[0]
	markers = {items.act.plan_fp(plan): {"number": 66, "url": f"https://github.com/{HOST}/issues/66"}}
	work = _workdir(tmp_path, [entry], [_action(entry)], markers=markers, report=report)
	transport = FakeTransport()
	_run(work, transport)
	assert f"fix={HOST}#66 cycle=1 -->" in transport.posts[0][1]["body"]
	entry2 = _entry(8)
	work2 = _workdir(tmp_path / "b", [entry2], [_action(entry2, cause=f"https://github.com/{HOST}/issues/77")])
	transport2 = FakeTransport()
	_run(work2, transport2)
	assert f"fix={HOST}#77 cycle=1 -->" in transport2.posts[0][1]["body"]


def test_fix_not_filed_and_out_of_scope_post_nothing(tmp_path: Path) -> None:
	entry = _entry(7)
	work = _workdir(tmp_path, [entry], [_action(entry)])
	transport = FakeTransport()
	lines, result = _run(work, transport)
	assert transport.posts == [] and result["items"][0]["reason"] == "fix_not_filed"
	assert any("outcome=skipped reason=fix_not_filed" in line for line in lines)
	work2 = _workdir(tmp_path / "b", [entry], [_action(entry, cause="https://github.com/other/repo/issues/5")])
	transport2 = FakeTransport()
	lines2, _ = _run(work2, transport2)
	assert transport2.posts == [] and any("reason=fix_out_of_scope" in line for line in lines2)


def test_fix_that_is_the_item_itself_places_no_hold(tmp_path: Path) -> None:
	entry = _entry(7)
	for name, cause in (("a", f"https://github.com/{HOST}/issues/7"), ("b", f"https://github.com/{HOST.upper()}/issues/7")):
		work = _workdir(tmp_path / name, [entry], [_action(entry, cause=cause)])
		transport = FakeTransport()
		lines, result = _run(work, transport)
		assert transport.posts == [], cause
		assert result["items"][0]["outcome"] == "skipped"
		assert result["items"][0]["reason"] == "fix_is_item", cause
		assert any("outcome=skipped reason=fix_is_item" in line for line in lines), cause


class _FileStubTransport:
	"""Answers ``act.file_issues``: the label exists and every create is issue #88."""

	def __init__(self) -> None:
		self.created: list[dict] = []

	def rest(self, endpoint: str):
		if "/labels/" in endpoint:
			return {"name": ipa.AUDIT_FIX_LABEL}
		raise ApiError("gh_api_failed status=404")

	def graphql(self, query: str):
		return {"data": {"repository": {}}}

	def post(self, endpoint: str, payload: dict):
		self.created.append(payload)
		return {"number": 88, "html_url": f"https://github.com/{HOST}/issues/88"}


def test_fix_issue_for_a_self_tracked_plan_holds_on_the_filed_issue(tmp_path: Path) -> None:
	"""#12669: a plan whose Existing tracking names its own evidence item is filed, and the hold names the new issue."""
	entry = _entry(7)
	item_url = f"https://github.com/{HOST}/issues/7"
	report = "\n".join([
		"## Fix Plans",
		"### AUD-001: Stop the combined gate",
		f"- **Evidence:** {item_url}",
		"- **Change:** x",
		f"- **Existing tracking:** {item_url} covers only scoping the gate",
		"",
	])
	today = "issue-pr-audit-2026-12-03.md"
	report_path = tmp_path / "plan-report.md"
	report_path.write_text(report, encoding="utf-8")
	stub = _FileStubTransport()
	filed = items.act.file_issues(stub, [{"name": today, "path": report_path, "processed": False}],
		{"audit_fix_listing_ok": True, "audit_fix_markers": {}}, host=HOST, login=LOGIN, run_url="", cap=10,
		log=lambda line: None, today_name=today)
	row = filed["issues"][f"{today}|AUD-001"]
	assert row["outcome"] == "filed" and row["number"] == 88 and len(stub.created) == 1
	act_issues = {"issues": filed["issues"], "complete_reports": filed["complete_reports"]}
	work = _workdir(tmp_path, [entry], [_action(entry, cause="AUD-001")], act_issues=act_issues, report=report)
	transport = FakeTransport()
	lines, result = _run(work, transport)
	assert len(transport.posts) == 1
	endpoint, payload = transport.posts[0]
	assert endpoint == f"repos/{HOST}/issues/7/comments"
	assert payload["body"].rstrip().splitlines()[-1] == f"<!-- ai:audit-hold:v1 item=7 fix={HOST}#88 cycle=1 -->"
	assert result["items"][0]["outcome"] == "placed"
	assert not any("reason=fix_is_item" in line for line in lines)


def test_an_open_hold_on_the_item_itself_is_ended_without_a_read(tmp_path: Path) -> None:
	entry = _entry(7, comments=[_hold_comment(7, fix=f"{HOST}#7")], actionable=False)
	work = _workdir(tmp_path, [entry])
	transport = FakeTransport(issues={f"repos/{HOST}/issues/7": _fix_issue(state="open", merged=False)})
	lines, result = _run(work, transport)
	assert transport.gets == []
	assert len(transport.posts) == 1
	endpoint, payload = transport.posts[0]
	assert endpoint == f"repos/{HOST}/issues/7/comments"
	assert payload["body"].rstrip().endswith(f"fix={HOST}#7 cycle=1 state=expired -->")
	assert result["items"][0]["outcome"] == "failed" and result["items"][0]["reason"] == "fix_is_item"
	assert any("outcome=failed reason=fix_is_item" in line for line in lines)


def test_an_open_hold_gives_exists_and_no_second_hold(tmp_path: Path) -> None:
	entry = _entry(7, comments=[_hold_comment(7)], actionable=False)
	work = _workdir(tmp_path, [entry], [_action(entry, cause=f"https://github.com/{HOST}/issues/55")])
	transport = FakeTransport({f"repos/{HOST}/issues/55": _fix_issue(state="open")})
	lines, result = _run(work, transport)
	assert transport.posts == []
	assert [row["outcome"] for row in result["items"]] == ["unmet", "exists"]


# --- resume ------------------------------------------------------------------------


def test_resume_same_repository_met_failed_unmet(tmp_path: Path) -> None:
	met = _entry(1, comments=[_hold_comment(1, fix=f"{HOST}#51")], labels=[])
	failed = _entry(2, comments=[_hold_comment(2, fix=f"{HOST}#52")])
	unmet = _entry(3, comments=[_hold_comment(3, fix=f"{HOST}#53")])
	transport = FakeTransport({
		f"repos/{HOST}/issues/51": _fix_issue(),
		f"repos/{HOST}/issues/52": _fix_issue(merged=False),
		f"repos/{HOST}/issues/53": _fix_issue(state="open"),
	})
	lines, result = _run(_workdir(tmp_path, [met, failed, unmet]), transport)
	bodies = {endpoint: payload for endpoint, payload in transport.posts}
	met_body = bodies[f"repos/{HOST}/issues/1/comments"]["body"]
	assert met_body.startswith(f"Fix https://github.com/{HOST}/issues/51 merged. The unblock judge takes this item again with a fresh set of rounds (audit cycle 1 of 2).")
	assert met_body.rstrip().endswith(f"<!-- ai:audit-hold:v1 item=1 fix={HOST}#51 cycle=1 state=done -->")
	assert bodies[f"repos/{HOST}/issues/1/labels"] == {"labels": ["ai:blocked"]}
	assert bodies[f"repos/{HOST}/issues/2/comments"]["body"].rstrip().endswith(f"fix={HOST}#52 cycle=1 state=expired -->")
	assert f"repos/{HOST}/issues/2/labels" not in bodies and f"repos/{HOST}/issues/3/comments" not in bodies
	assert [row["outcome"] for row in result["items"]] == ["met", "failed", "unmet"]
	assert "ISSUE_PR_AUDIT_ACT outcome=skipped reason=no_actions" in lines


def test_block_label_added_only_when_none_is_present(tmp_path: Path) -> None:
	pr = _entry(4, comments=[_hold_comment(4, fix=f"{HOST}#51")], labels=[], is_pr=True)
	labelled = _entry(5, comments=[_hold_comment(5, fix=f"{HOST}#51")], labels=["ai:needs-human"])
	transport = FakeTransport({f"repos/{HOST}/issues/51": _fix_issue()})
	_run(_workdir(tmp_path, [pr, labelled]), transport)
	labels = [(endpoint, payload) for endpoint, payload in transport.posts if endpoint.endswith("/labels")]
	assert labels == [(f"repos/{HOST}/issues/4/labels", {"labels": ["ai:review-blocked"]})]
	bodies = dict(transport.posts)
	# ai:review-blocked goes to the review-blocked judge, so the PR text says so.
	assert "The review-blocked judge takes this pull request again" in bodies[f"repos/{HOST}/issues/4/comments"]["body"]
	assert "The unblock judge takes this item again" in bodies[f"repos/{HOST}/issues/5/comments"]["body"]
	# The label is posted before the state=done comment.
	assert [endpoint for endpoint, _ in transport.posts][:2] == [f"repos/{HOST}/issues/4/labels", f"repos/{HOST}/issues/4/comments"]
	# One read per distinct fix.
	assert transport.gets.count(f"repos/{HOST}/issues/51") == 1


def test_upstream_fix_is_met_only_with_a_pin_not_older_than_the_close(tmp_path: Path) -> None:
	workflow = f"jobs:\n  poll:\n    uses: {HOST}/.github/workflows/orchestrate_poll.yml@{PIN}\n"
	hold = [_hold_comment(9, fix=f"{HOST}#60")]
	for pin_date, outcome in ((_iso(0.5), "met"), (_iso(2), "unmet")):
		transport = FakeTransport({f"repos/{HOST}/issues/60": _fix_issue(closed_days_ago=1)}, contents={CONSUMER: workflow}, commits={PIN: pin_date})
		_, result = _run(_workdir(tmp_path / outcome, [_entry(9, CONSUMER, comments=hold, redacted=True)]), transport)
		assert result["items"][0]["outcome"] == outcome, pin_date
	transport = FakeTransport({f"repos/{HOST}/issues/60": _fix_issue()})
	_, result = _run(_workdir(tmp_path / "unreadable", [_entry(9, CONSUMER, comments=hold, redacted=True)]), transport)
	assert result["items"][0]["outcome"] == "unmet" and result["items"][0]["reason"] == "pin_unreadable"
	assert transport.posts == []


def test_unmet_hold_past_the_limit_is_overdue(tmp_path: Path) -> None:
	entry = _entry(3, comments=[_hold_comment(3, fix=f"{HOST}#53", days_ago=15)])
	transport = FakeTransport({f"repos/{HOST}/issues/53": _fix_issue(state="open")})
	lines, result = _run(_workdir(tmp_path, [entry]), transport)
	assert result["needs_action"] == [{"repo": HOST, "number": 3, "reason": "hold_overdue", "url": entry["url"]}]
	assert any("outcome=overdue reason=hold_overdue" in line for line in lines)
	_, fresh = _run(_workdir(tmp_path / "b", [entry]), transport, env={"ISSUE_PR_AUDIT_HOLD_MAX_DAYS": "30"})
	assert fresh["needs_action"] == []


def test_untrusted_or_quoted_hold_markers_are_ignored(tmp_path: Path) -> None:
	forged = _hold_comment(1, author="mallory")
	quoted = dict(_hold_comment(1), body=_hold_comment(1)["body"] + "\nquoted")
	other = _hold_comment(2)
	transport = FakeTransport()
	_, result = _run(_workdir(tmp_path, [_entry(1, comments=[forged, quoted, other])]), transport)
	assert [get for get in transport.gets if "/comments?" not in get] == [] and result["items"] == []


# --- caps ----------------------------------------------------------------------------


def test_cycle_cap_lists_the_item_and_places_nothing(tmp_path: Path) -> None:
	ended = [_hold_comment(7, state="done", days_ago=5), _hold_comment(7, cycle=2, state="expired", days_ago=3)]
	entry = _entry(7, comments=ended)
	work = _workdir(tmp_path, [entry], [_action(entry, cause=f"https://github.com/{HOST}/issues/55")])
	transport = FakeTransport()
	_, result = _run(work, transport)
	assert transport.posts == [] and result["needs_action"][0]["reason"] == "cycle_cap"
	# The ledger and scan honour only MAX_AUDIT_REOPENS resets, so 3 acts as 2.
	_, three = _run(_workdir(tmp_path / "b", [entry], [_action(entry, cause=f"https://github.com/{HOST}/issues/55")]), transport,
		env={"ISSUE_PR_AUDIT_ACT_MAX_CYCLES": "3"})
	assert three["items"][0]["reason"] == "cycle_cap" and transport.posts == []
	_, one = _run(_workdir(tmp_path / "c", [_entry(8, comments=[_hold_comment(8, state="expired", days_ago=3)])],
		[_action(_entry(8), cause=f"https://github.com/{HOST}/issues/55")]), transport, env={"ISSUE_PR_AUDIT_ACT_MAX_CYCLES": "1"})
	assert one["items"][0]["reason"] == "cycle_cap"


def test_unstick_cap_counts_resumes(tmp_path: Path) -> None:
	met = _entry(1, comments=[_hold_comment(1, fix=f"{HOST}#51")])
	fresh = _entry(2)
	work = _workdir(tmp_path, [met, fresh], [_action(fresh, cause=f"https://github.com/{HOST}/issues/55")])
	transport = FakeTransport({f"repos/{HOST}/issues/51": _fix_issue()})
	lines, result = _run(work, transport, env={"ISSUE_PR_AUDIT_ACT_MAX_UNSTICKS": "1"})
	assert [row["outcome"] for row in result["items"]] == ["met", "skipped"] and result["items"][1]["reason"] == "cap"
	assert all(not endpoint.startswith(f"repos/{HOST}/issues/2/") for endpoint, _ in transport.posts)
	assert any("capped=1" in line for line in lines if "op=act_items" in line)
	_, zero = _run(_workdir(tmp_path / "b", [met]), FakeTransport({f"repos/{HOST}/issues/51": _fix_issue()}), env={"ISSUE_PR_AUDIT_ACT_MAX_UNSTICKS": "0"})
	assert zero["items"][0]["reason"] == "cap"


def test_fix_reads_stop_at_the_read_cap(tmp_path: Path) -> None:
	blocked = [_entry(n, comments=[_hold_comment(n, fix=f"{HOST}#{100 + n}")]) for n in range(1, 23)]
	transport = FakeTransport({f"repos/{HOST}/issues/{100 + n}": _fix_issue(state="open") for n in range(1, 23)})
	_, result = _run(_workdir(tmp_path, blocked), transport)
	assert len([get for get in transport.gets if "/issues/" in get]) == items.FIX_READ_MAX
	assert [row["reason"] for row in result["items"]].count("read_cap") == 2


# --- operator and approval steps ------------------------------------------------------


def test_operator_step_upserts_and_posts_a_done_marker(tmp_path: Path) -> None:
	entry = _entry(7, comments=[_hold_comment(7, state="expired", days_ago=3)])
	step = {"title": "Set the API key", "instructions": "Add the secret FOO_UNSET_OPERATOR_STEP.", "placeholder": "FOO_UNSET_OPERATOR_STEP"}
	work = _workdir(tmp_path, [entry], [_action(entry, kind="operator_step", category="operator_action", cause="", step=step)])
	transport = FakeTransport()
	runner = FakeRunner()
	lines, result = _run(work, transport, runner=runner)
	command, steps = runner.calls[0]
	assert command[:4] == ["python3", "-I", "-B", str(REPO_ROOT / "scripts" / "operator_step_issue.py")]
	assert command[4:12] == ["upsert", "--repo", HOST, "--key", "audit-7", "--source", "Audit of #7", "--steps-file"]
	assert steps == [{"title": "Set the API key", "instructions": "Add the secret FOO_UNSET_OPERATOR_STEP.", "dormant_until": "FOO_UNSET_OPERATOR_STEP"}]
	body = transport.posts[0][1]["body"]
	assert f"https://github.com/{HOST}/issues/900" in body
	assert "Continue this item with the code that needs this step switched off behind `FOO_UNSET_OPERATOR_STEP`." in body
	assert body.rstrip().endswith("<!-- ai:audit-hold:v1 item=7 fix=operator-step cycle=2 state=done -->")
	assert result["needs_action"] == [{"repo": HOST, "number": 7, "reason": "operator_step", "url": f"https://github.com/{HOST}/issues/900"}]
	assert any(line.startswith(f"ISSUE_PR_AUDIT_ACT op=operator_step item={entry['display']} outcome=upserted") for line in lines)


def test_failed_upsert_posts_no_marker(tmp_path: Path) -> None:
	entry = _entry(7)
	step = {"title": "Set it", "instructions": "Do it.", "placeholder": ""}
	work = _workdir(tmp_path, [entry], [_action(entry, kind="operator_step", category="operator_action", cause="", step=step)])
	transport = FakeTransport()
	lines, result = _run(work, transport, runner=FakeRunner(returncode=1))
	assert transport.posts == [] and result["items"][0]["outcome"] == "failed"
	assert any("op=operator_step" in line and "outcome=failed" in line for line in lines)


def test_approval_step_text_per_gate_label(tmp_path: Path) -> None:
	guard = {"author": LOGIN, "at": _iso(1), "body": "\n".join([
		"🚨 **Destructive-commit guard rejected this implementation run.**", "", "Deleted:", "", "```", "a.py", "```", "",
		"If these deletions are legitimate, set `ALLOW_BULK_DELETE=true` and redispatch.",
	])}
	cases = (
		(["ai:awaiting-approval"], [], "comment `/approved` on it after review"),
		(["ai:scope-blocked"], [], "comment `/approved` on it after review"),
		(["ai:destructive-blocked"], [guard], "If these deletions are legitimate, set `ALLOW_BULK_DELETE=true` and redispatch."),
		(["ai:destructive-blocked"], [], items.APPROVAL_FALLBACK),
	)
	for index, (labels, comments, expected) in enumerate(cases):
		entry = _entry(7, labels=labels, comments=comments)
		work = _workdir(tmp_path / str(index), [entry], [_action(entry, kind="approval_step", category="safety_gate", cause="")])
		transport = FakeTransport()
		runner = FakeRunner()
		_, result = _run(work, transport, runner=runner)
		command, steps = runner.calls[0]
		assert command[command.index("--key") + 1] == "approve-7"
		assert steps[0]["title"] == "Review the stop on #7 and approve or reject it"
		assert expected in steps[0]["instructions"], labels
		assert transport.posts == []
		assert result["needs_action"][0]["reason"] == "approval"


def test_report_only_product_decision_is_listed(tmp_path: Path) -> None:
	decision = _entry(7)
	other = _entry(8)
	work = _workdir(tmp_path, [decision, other], [
		_action(decision, kind="report_only", category="product_decision", cause=""),
		_action(other, kind="report_only", category="in_progress", cause=""),
	])
	transport = FakeTransport()
	_, result = _run(work, transport)
	assert transport.posts == [] and [row["reason"] for row in result["needs_action"]] == ["decision"]


# --- switches, inputs and redaction --------------------------------------------------


def test_disabled_makes_no_call_and_writes_nothing(tmp_path: Path) -> None:
	entry = _entry(1, comments=[_hold_comment(1, fix=f"{HOST}#51")])
	work = _workdir(tmp_path, [entry], [_action(entry)])
	for value in ("false", "disabled", "0"):
		transport = FakeTransport()
		lines, result = _run(work, transport, env={"ISSUE_PR_AUDIT_ACT_ENABLED": value})
		assert lines == ["ISSUE_PR_AUDIT_ACT outcome=skipped reason=disabled"] and transport.gets == [] and result is None


def test_no_actions_still_resumes_and_invalid_report_applies_nothing(tmp_path: Path) -> None:
	held = _entry(1, comments=[_hold_comment(1, fix=f"{HOST}#51")])
	fresh = _entry(2)
	transport = FakeTransport({f"repos/{HOST}/issues/51": _fix_issue()})
	lines, result = _run(_workdir(tmp_path, [held, fresh], [_action(fresh, cause=f"https://github.com/{HOST}/issues/55")], valid=False), transport)
	assert "ISSUE_PR_AUDIT_ACT outcome=skipped reason=no_actions" in lines
	assert [row["outcome"] for row in result["items"]] == ["met"]
	assert all("/issues/2/" not in endpoint for endpoint, _ in transport.posts)


def test_missing_digest_or_login_fails_closed(tmp_path: Path) -> None:
	work = tmp_path / "w"
	work.mkdir()
	lines, result = _run(work, FakeTransport())
	assert lines == ["ISSUE_PR_AUDIT_ACT outcome=skipped reason=no_digest"] and result is None
	work = _workdir(tmp_path, [])
	(work / "raw.json").write_text("{}", encoding="utf-8")
	lines, _ = _run(work, FakeTransport())
	assert lines == ["ISSUE_PR_AUDIT_ACT outcome=skipped reason=login_unknown"]


def test_redacted_names_never_reach_the_log(tmp_path: Path) -> None:
	hold = _hold_comment(9, fix=f"{CONSUMER}#61")
	held = _entry(9, CONSUMER, comments=[hold], redacted=True)
	step = {"title": "Set it", "instructions": "Do it.", "placeholder": ""}
	fresh = _entry(10, CONSUMER, redacted=True)
	work = _workdir(tmp_path, [held, fresh], [_action(fresh, kind="operator_step", category="operator_action", cause="", step=step)])
	transport = FakeTransport({f"repos/{CONSUMER}/issues/61": _fix_issue()})
	lines, result = _run(work, transport)
	text = "\n".join(lines)
	assert "secret-app" not in text and "acme" not in text
	assert "private:" in text
	assert result["items"][0]["outcome"] == "met" and result["items"][0]["repo"] == CONSUMER


def test_failed_comment_post_leaves_the_hold_open(tmp_path: Path) -> None:
	held = _entry(1, comments=[_hold_comment(1, fix=f"{HOST}#51")], labels=[])
	transport = FakeTransport({f"repos/{HOST}/issues/51": _fix_issue()}, fail_posts=True)
	_, result = _run(_workdir(tmp_path, [held]), transport)
	assert transport.posts == [] and result["items"][0]["reason"] == "label_failed"
	# The label lands first; a failed comment posts no done marker, so the next run retries.
	transport = FakeTransport({f"repos/{HOST}/issues/51": _fix_issue()}, fail_post_suffix="/comments")
	_, result = _run(_workdir(tmp_path / "b", [held]), transport)
	assert [endpoint for endpoint, _ in transport.posts] == [f"repos/{HOST}/issues/1/labels"]
	assert result["items"][0]["reason"] == "comment_failed"


def test_run_wrapper_wires_act_items() -> None:
	text = RUN_SCRIPT.read_text(encoding="utf-8")
	assert "act-items) ipa_act_items ;;" in text
	assert "collect|scrub-credentials|analyze|act-issues|act-items|deliver|telegram) ;;" in text
	body = text[text.index("ipa_act_items()"):text.index("ipa_deliver()")]
	assert 'rm -f "${IPA_WORKDIR}/act-items.json"' in body
	assert "reason=no_digest stage=act-items" in body and "reason=token_missing stage=act-items" in body
	assert '"${SCRIPT_DIR}/issue_pr_audit_items.py" run' in body and '--today-report "${today_rel}"' in body
	assert "$(ipa_next_report_rel)" in body


def test_run_wrapper_skips_without_digest(tmp_path: Path) -> None:
	env = {"PATH": "/usr/bin:/bin", "ISSUE_PR_AUDIT_WORKDIR": str(tmp_path), "GH_TOKEN": "x", "PYTHONDONTWRITEBYTECODE": "1"}
	proc = subprocess.run(["bash", str(RUN_SCRIPT), "act-items"], capture_output=True, text=True, env=env, check=False)
	assert proc.returncode == 0 and "ISSUE_PR_AUDIT_SKIPPED reason=no_digest stage=act-items" in proc.stdout
	proc = subprocess.run(["bash", str(RUN_SCRIPT), "act-items"], capture_output=True, text=True, env=dict(env, ISSUE_PR_AUDIT_ENABLED="false"), check=False)
	assert proc.returncode == 0 and "ISSUE_PR_AUDIT_SKIPPED reason=disabled stage=act-items" in proc.stdout


# --- full comment history (#10613 review) -----------------------------------------


def _rest_comment(body: str, days_ago: float, login: str = LOGIN) -> dict:
	return {"user": {"login": login}, "created_at": _iso(days_ago), "body": body}


def _filler(count: int) -> list[dict]:
	return [{"author": LOGIN, "at": _iso(0.1 * (n + 1)), "body": f"judge text {n}"} for n in range(count)]


def test_hold_outside_the_digest_window_is_resumed_from_the_history(tmp_path: Path) -> None:
	marker = f"held\n<!-- ai:audit-hold:v1 item=3 fix={HOST}#53 cycle=1 -->"
	entry = _entry(3, comments=_filler(5))
	history = {f"repos/{HOST}/issues/3/comments": [_rest_comment(marker, 20)] + [_rest_comment(c["body"], 0.5) for c in _filler(5)]}
	transport = FakeTransport({f"repos/{HOST}/issues/53": _fix_issue(state="open")}, history=history)
	lines, result = _run(_workdir(tmp_path, [entry]), transport)
	assert result["needs_action"] == [{"repo": HOST, "number": 3, "reason": "hold_overdue", "url": entry["url"]}]
	assert "ISSUE_PR_AUDIT_ACT op=history reads=1 capped=0 failed=0 pages=1" in lines
	met = FakeTransport({f"repos/{HOST}/issues/53": _fix_issue()}, history=history)
	_, done = _run(_workdir(tmp_path / "b", [entry]), met)
	assert done["items"][0]["outcome"] == "met"
	assert met.posts[-1][1]["body"].rstrip().endswith(f"<!-- ai:audit-hold:v1 item=3 fix={HOST}#53 cycle=1 state=done -->")


def test_cycle_cap_and_open_hold_count_holds_outside_the_digest_window(tmp_path: Path) -> None:
	entry = _entry(7, comments=_filler(5))
	ended = [
		_rest_comment(f"x\n<!-- ai:audit-hold:v1 item=7 fix={HOST}#55 cycle=1 state=done -->", 30),
		_rest_comment(f"x\n<!-- ai:audit-hold:v1 item=7 fix={HOST}#56 cycle=2 state=expired -->", 20),
	]
	action = [_action(entry, cause=f"https://github.com/{HOST}/issues/57")]
	transport = FakeTransport(history={f"repos/{HOST}/issues/7/comments": ended})
	_, result = _run(_workdir(tmp_path, [entry], action), transport)
	assert transport.posts == [] and result["items"][-1]["reason"] == "cycle_cap"
	open_hold = [_rest_comment(f"x\n<!-- ai:audit-hold:v1 item=7 fix={HOST}#55 cycle=1 -->", 30)]
	transport = FakeTransport({f"repos/{HOST}/issues/55": _fix_issue(state="open")}, history={f"repos/{HOST}/issues/7/comments": open_hold})
	_, result = _run(_workdir(tmp_path / "b", [entry], action), transport)
	assert transport.posts == [] and result["items"][-1]["outcome"] == "exists"
	one_ended = FakeTransport(history={f"repos/{HOST}/issues/7/comments": ended[:1]})
	_run(_workdir(tmp_path / "c", [entry], action), one_ended)
	assert one_ended.posts[-1][1]["body"].rstrip().endswith(f"fix={HOST}#57 cycle=2 -->")


def test_unreadable_history_places_nothing(tmp_path: Path) -> None:
	entry = _entry(7)
	step = {"title": "Set it", "instructions": "Do it.", "placeholder": ""}
	other = _entry(8)
	work = _workdir(tmp_path, [entry, other], [
		_action(entry, cause=f"https://github.com/{HOST}/issues/55"),
		_action(other, kind="operator_step", category="operator_action", cause="", step=step),
	])
	transport = FakeTransport(fail_history=True)
	runner = FakeRunner()
	lines, result = _run(work, transport, runner=runner)
	assert transport.posts == [] and runner.calls == []
	assert [row["reason"] for row in result["items"]] == ["history_unreadable", "history_unreadable"]
	assert any("reason=history_unreadable" in line for line in lines)


def test_failed_resume_label_posts_no_done_marker(tmp_path: Path) -> None:
	held = _entry(1, comments=[_hold_comment(1, fix=f"{HOST}#51")], labels=[])
	transport = FakeTransport({f"repos/{HOST}/issues/51": _fix_issue()}, fail_post_suffix="/labels")
	lines, result = _run(_workdir(tmp_path, [held]), transport)
	assert transport.posts == [] and result["items"][0]["reason"] == "label_failed"
	assert any("outcome=skipped reason=label_failed" in line for line in lines)


def test_failed_writes_do_not_use_up_the_unstick_cap(tmp_path: Path) -> None:
	first, second = _entry(1), _entry(2)
	work = _workdir(tmp_path, [first, second], [
		_action(first, cause=f"https://github.com/{HOST}/issues/55"),
		_action(second, cause=f"https://github.com/{HOST}/issues/56"),
	])
	_, result = _run(work, FakeTransport(fail_posts=True), env={"ISSUE_PR_AUDIT_ACT_MAX_UNSTICKS": "1"})
	assert [row["reason"] for row in result["items"]] == ["comment_failed", "comment_failed"]


def test_operator_step_never_ends_an_open_hold(tmp_path: Path) -> None:
	"""An open hold outside the digest window refuses an operator step: its state=done marker would end the hold."""
	entry = _entry(7, comments=_filler(5))
	open_hold = [_rest_comment(f"x\n<!-- ai:audit-hold:v1 item=7 fix={HOST}#55 cycle=1 -->", 3)]
	step = {"title": "Set it", "instructions": "Do it.", "placeholder": ""}
	transport = FakeTransport({f"repos/{HOST}/issues/55": _fix_issue(state="open")}, history={f"repos/{HOST}/issues/7/comments": open_hold})
	runner = FakeRunner()
	lines, result = _run(_workdir(tmp_path, [entry], [_action(entry, kind="operator_step", category="operator_action", cause="", step=step)]),
		transport, runner=runner)
	assert transport.posts == [] and runner.calls == []
	assert result["items"][-1]["reason"] == "hold_open"
	assert f"ISSUE_PR_AUDIT_ACT op=operator_step item={entry['display']} outcome=skipped reason=hold_open" in lines


def test_item_resumed_this_run_gets_no_action(tmp_path: Path) -> None:
	marker = f"held\n<!-- ai:audit-hold:v1 item=3 fix={HOST}#53 cycle=1 -->"
	entry = _entry(3, comments=_filler(5))
	history = {f"repos/{HOST}/issues/3/comments": [_rest_comment(marker, 2)]}
	transport = FakeTransport({f"repos/{HOST}/issues/53": _fix_issue()}, history=history)
	_, result = _run(_workdir(tmp_path, [entry], [_action(entry, cause=f"https://github.com/{HOST}/issues/57")]), transport)
	assert [(row["action"], row["outcome"], row["reason"]) for row in result["items"]] == [
		("resume", "met", "merged"), ("fix_issue", "skipped", "resumed")]
	assert len([endpoint for endpoint, _ in transport.posts if endpoint.endswith("/comments")]) == 1


def test_refused_actions_spend_no_history_read(tmp_path: Path) -> None:
	held = _entry(7, comments=[_hold_comment(7, state="expired", days_ago=3)])
	other = _entry(8, comments=[_hold_comment(8, state="expired", days_ago=3)])
	transport = FakeTransport()
	_, result = _run(_workdir(tmp_path, [held, other], [
		_action(held, kind="operator_step", category="operator_action", cause="", step={"title": "", "instructions": "x", "placeholder": ""}),
		_action(other, cause="AUD-009"),
	]), transport)
	assert [row["reason"] for row in result["items"]] == ["step_invalid", "fix_not_filed"]
	assert [get for get in transport.gets if "/comments?" in get] == []


def test_history_reads_share_one_page_budget(tmp_path: Path) -> None:
	long_list = [_rest_comment("filler", 1) for _ in range(100)]
	blocked = [_entry(n) for n in range(1, 6)]
	history = {f"repos/{HOST}/issues/{n}/comments": long_list for n in range(1, 6)}
	transport = FakeTransport(history=history)
	lines, _ = _run(_workdir(tmp_path, blocked), transport)
	assert len([get for get in transport.gets if "/comments?" in get]) == items.HISTORY_PAGE_BUDGET
	assert any(line.startswith("ISSUE_PR_AUDIT_ACT op=history reads=4 ") and line.endswith(f"pages={items.HISTORY_PAGE_BUDGET}") for line in lines)


def test_destructive_hint_is_read_from_the_history(tmp_path: Path) -> None:
	guard = "\U0001f6a8 **Destructive-commit guard rejected this implementation run.**\n\n```\na.py\n```\n\nSet `ALLOW_BULK_DELETE=true` and redispatch."
	entry = _entry(7, labels=["ai:destructive-blocked"], comments=_filler(5))
	transport = FakeTransport(history={f"repos/{HOST}/issues/7/comments": [_rest_comment(guard, 9)]})
	runner = FakeRunner()
	_run(_workdir(tmp_path, [entry], [_action(entry, kind="approval_step", category="safety_gate", cause="")]), transport, runner=runner)
	assert runner.calls[0][1][0]["instructions"] == "Set `ALLOW_BULK_DELETE=true` and redispatch."


def test_failed_history_listing_is_charged_the_pages_it_requested(tmp_path: Path) -> None:
	"""A listing that raised is charged the page requests it made (the failed one included), not its whole allotment."""
	blocked = [_entry(n) for n in range(1, 6)]
	transport = FakeTransport(fail_history=True)
	lines, _ = _run(_workdir(tmp_path, blocked), transport)
	requested = len([get for get in transport.gets if "/comments?" in get])
	assert requested == 5
	assert f"ISSUE_PR_AUDIT_ACT op=history reads=5 capped=0 failed=5 pages={requested}" in lines


class RetryingTransport(FakeTransport):
	"""Counts attempts like GhTransport: each failing comment listing uses three attempts."""

	def __init__(self, **kwargs) -> None:
		super().__init__(**kwargs)
		self.counts = {"rest": 0, "graphql": 0, "failed": 0}

	def rest(self, endpoint: str):
		self.counts["rest"] += 3 if "/comments?" in endpoint else 1
		return super().rest(endpoint)


def test_retried_history_pages_are_charged_every_attempt(tmp_path: Path) -> None:
	"""A page request the transport retried uses the shared page budget once per attempt (#10613 review)."""
	blocked = [_entry(n) for n in range(1, 6)]
	transport = RetryingTransport(fail_history=True)
	lines, _ = _run(_workdir(tmp_path, blocked), transport)
	assert len([get for get in transport.gets if "/comments?" in get]) == 5
	assert "ISSUE_PR_AUDIT_ACT op=history reads=5 capped=0 failed=5 pages=15" in lines


# --- plan-decision operator steps (#12895) -----------------------------------------


def _decision_body(questions: str, waiting: str = "none. The next audit applies these decisions.", marker: bool = True) -> str:
	lines = [
		"The plan autopilot could not refresh `docs/plans/x.md` without a decision.",
		"",
		f"Waiting for you: {waiting}",
		"",
		"## Questions",
		"",
		questions,
		"",
	]
	if marker:
		lines.append("<!-- ai:plan-decision:v1 plan=docs/plans/x.md -->")
	return "\n".join(lines)


def _decision_entry(number: int, body: str) -> dict:
	entry = _entry(number, labels=["ai:plan-decision"])
	entry.update({"trusted_author": True, "body": body})
	return entry


def test_operator_step_skipped_for_plan_decision_without_owner_question(tmp_path: Path) -> None:
	q2 = "Q2: Which gate? A) one B) two (RECOMMENDED)"
	waits_q2 = "Q2 (funds, trading behaviour, keys, wallets or accounts)."
	cases = (
		# Every question auto-decided: nothing waits for the owner.
		("no_wait", _decision_body(q2), {"title": "Answer plan decision Q2", "instructions": "Reply `Q2: B`."}, True),
		# The step names Q9; the whole body asks only Q2.
		("missing_qid", _decision_body(q2, waiting=waits_q2), {"title": "Answer plan decision Q9", "instructions": "Reply `Q9: A`."}, True),
		# The step names the question the body waits on: proceeds as before.
		("real_qid", _decision_body(q2, waiting=waits_q2), {"title": "Answer plan decision Q2", "instructions": "Reply `Q2: B`."}, False),
		# A cut body (no marker line) cannot prove Q9 is missing: proceeds.
		("cut_body", _decision_body(q2, waiting=waits_q2, marker=False), {"title": "Answer plan decision Q9", "instructions": "Reply `Q9: A`."}, False),
	)
	for name, body, step, skipped in cases:
		entry = _decision_entry(7, body)
		work = _workdir(tmp_path / name, [entry], [_action(entry, kind="operator_step", category="operator_action", cause="", step=dict(step, placeholder=""))])
		transport = FakeTransport()
		runner = FakeRunner()
		lines, result = _run(work, transport, runner=runner)
		row = result["items"][-1]
		if skipped:
			assert (row["outcome"], row["reason"]) == ("skipped", "no_owner_question"), name
			assert f"ISSUE_PR_AUDIT_ACT op=operator_step item={entry['display']} outcome=skipped reason=no_owner_question" in lines, name
			# No tracker write and no comment. The one comment listing is the resume
			# pass's (no hold marker in the digest window), never a second read.
			assert transport.posts == [] and runner.calls == [], name
			assert [get for get in transport.gets if "/comments?" not in get] == [], name
			assert len([get for get in transport.gets if "/comments?" in get]) <= 1, name
		else:
			assert row["reason"] != "no_owner_question", name
			assert len(runner.calls) == 1, name


def test_plan_decision_step_guard_ignores_untrusted_redacted_and_unlabelled(tmp_path: Path) -> None:
	body = _decision_body("Q2: Which gate? A) one B) two (RECOMMENDED)")
	step = {"title": "Answer plan decision Q9", "instructions": "Reply.", "placeholder": ""}
	variants = {
		"untrusted": dict(_decision_entry(7, body), trusted_author=False),
		"unlabelled": dict(_decision_entry(7, body), labels=["ai:needs-human"]),
		"pr": dict(_decision_entry(7, body), is_pr=True),
	}
	for name, entry in variants.items():
		assert items._plan_decision_no_owner_question(entry, step) is False, name
	redacted = _entry(7, CONSUMER, labels=["ai:plan-decision"], redacted=True)
	redacted.update({"trusted_author": True, "body": body})
	assert items._plan_decision_no_owner_question(redacted, step) is False
	assert items._plan_decision_no_owner_question(_decision_entry(7, body), step) is True


def test_no_wait_line_matches_the_plan_autopilot_text() -> None:
	"""#12895: the audit's copy of the decision_body line must not drift."""
	spec = importlib.util.spec_from_file_location("plan_autopilot_for_no_wait_line", REPO_ROOT / "scripts" / "plan_autopilot.py")
	assert spec is not None and spec.loader is not None
	module = importlib.util.module_from_spec(spec)
	sys.modules[spec.name] = module
	spec.loader.exec_module(module)
	body = module.decision_body("docs/plans/x.md", "Q1: A?\nA) x (RECOMMENDED)\nB) y\n", {"decided": ["Q1"], "waiting": []})
	assert ipa.PLAN_DECISION_NO_WAIT_LINE in body.splitlines()
