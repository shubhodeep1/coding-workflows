#!/usr/bin/env python3
"""Tests for scripts/issue_pr_audit_act.py: file ai:audit-fix issues (#10602).

No network: module tests use a fake transport; the CLI and the shell wrapper
run against a fake `gh` on PATH that logs its calls and keeps created issues
in a JSON file.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
ACT_SCRIPT = REPO_ROOT / "scripts" / "issue_pr_audit_act.py"
RUN_SCRIPT = REPO_ROOT / "scripts" / "issue_pr_audit_run.sh"
HOST = "owner/host"
LOGIN = "pipeline-bot"
RUN_URL = "https://github.com/owner/host/actions/runs/123"


def _load():
	spec = importlib.util.spec_from_file_location("issue_pr_audit_act_under_test", ACT_SCRIPT)
	assert spec is not None and spec.loader is not None
	module = importlib.util.module_from_spec(spec)
	sys.modules[spec.name] = module
	spec.loader.exec_module(module)
	return module


act = _load()
ipa = act.ipa
ApiError = ipa.ApiError


def _report(titles: list[str], tracking: dict[int, str] | None = None, evidence: str = "none") -> str:
	lines = ["<!-- issue-pr-audit: window_start=x -->", "# Issue/PR audit", "", "## Summary", "none", "", "## Fix Plans"]
	for index, title in enumerate(titles, 1):
		lines += [
			f"### AUD-{index:03d}: {title}",
			"- **Root cause:** a cause",
			f"- **Evidence:** {evidence}",
			"  - nested evidence line",
			"- **Change:** a change",
			f"**Existing tracking:** {(tracking or {}).get(index, 'none')}",
			"",
		]
	lines += ["## Observations", "none", ""]
	return "\n".join(lines)


def _row(number: int, title: str, fp: str = "", author: str = LOGIN, state: str = "open") -> dict:
	body = f"<!-- ai:audit-fix:v1 fp={fp} report=2026-11-29 aud=AUD-001 -->\nbody" if fp else "body"
	return {"number": number, "html_url": f"https://github.com/{HOST}/issues/{number}", "title": title, "body": body, "state": state, "user": {"login": author}}


class FakeTransport:
	def __init__(self, rows: list[dict] | None = None, fail_list: bool = False, label_status: str = "", fail_posts: tuple[int, ...] = (), land_on_fail: bool = False) -> None:
		self.rows = list(rows or [])
		self.fail_list = fail_list
		self.label_status = label_status
		self.fail_posts = fail_posts
		self.land_on_fail = land_on_fail
		self.calls: list[tuple[str, str]] = []
		self.created: list[dict] = []
		self.counts = {"rest": 0, "graphql": 0, "failed": 0}
		# #12595: the delivered check; a payload dict, an ApiError to raise, or None (no data).
		self.graphql_payload: object = {"data": {"repository": {}}}
		self.graphql_queries: list[str] = []

	def graphql(self, query: str):
		self.graphql_queries.append(query)
		if isinstance(self.graphql_payload, Exception):
			raise self.graphql_payload
		return self.graphql_payload

	def rest(self, endpoint: str):
		self.calls.append(("GET", endpoint))
		if "/labels/" in endpoint:
			if self.label_status:
				raise ApiError(f"gh_api_failed status={self.label_status}")
			return {"name": "ai:audit-fix"}
		if "/issues?" in endpoint:
			if self.fail_list:
				raise ApiError("gh_api_failed status=502")
			return list(reversed(self.rows)) if endpoint.endswith("page=1") else []
		raise ApiError("gh_api_failed status=404")

	def _store(self, payload: dict) -> dict:
		number = 1000 + len(self.rows)
		fp = re.match(r"<!-- ai:audit-fix:v1 fp=([0-9a-f]{12}) ", payload["body"]).group(1)
		row = _row(number, payload["title"], fp)
		row["body"] = payload["body"]
		self.rows.append(row)
		self.created.append(payload)
		return row

	def post(self, endpoint: str, payload: dict):
		self.calls.append(("POST", endpoint))
		if endpoint.endswith("/labels"):
			return {"name": payload["name"]}
		attempt = sum(1 for call in self.calls if call == ("POST", endpoint))
		if attempt in self.fail_posts:
			if self.land_on_fail:
				self._store(payload)
			raise ApiError("gh_api_failed status=502")
		return self._store(payload)


def _sources(tmp_path: Path, reports: dict[str, str], processed: set[str] | None = None) -> list[dict]:
	(tmp_path / "analysis").mkdir(exist_ok=True)
	out = []
	for name, text in reports.items():
		path = tmp_path / "analysis" / name
		path.write_text(text, encoding="utf-8")
		out.append({"name": name, "path": path, "processed": name in (processed or set())})
	return out


def _file(transport, sources, digest=None, cap=10, logs=None, max_open=0, today_name="", max_report_age_days=0):
	return act.file_issues(transport, sources, digest if digest is not None else {"audit_fix_listing_ok": True, "audit_fix_markers": {}}, host=HOST, login=LOGIN, run_url=RUN_URL, cap=cap, log=(logs.append if logs is not None else (lambda line: None)), max_open=max_open, today_name=today_name, max_report_age_days=max_report_age_days)


# --- parsing -------------------------------------------------------------------------


def test_parse_plans_reads_both_field_shapes_and_only_fix_plans() -> None:
	text = _report(["First plan", "Second plan"], tracking={2: "https://github.com/o/r/issues/7 (open)"})
	text = "### AUD-900: not under Fix Plans\n" + text + "\n## Fix Plans extra\n"
	plans = act.parse_plans(text)
	assert [plan["aud"] for plan in plans] == ["AUD-001", "AUD-002"]
	assert plans[0]["title"] == "First plan"
	assert plans[0]["fields"]["root cause"] == "a cause"
	assert "nested evidence line" in plans[0]["fields"]["evidence"]
	assert act.plan_tracking_url(plans[0]) == ""
	assert act.plan_tracking_url(plans[1]) == "https://github.com/o/r/issues/7"


def test_parse_plans_keeps_the_first_of_a_repeated_aud() -> None:
	text = "## Fix Plans\n### AUD-001: one\n**Change:** a\n### AUD-001: two\n**Change:** b\n"
	plans = act.parse_plans(text)
	assert len(plans) == 1 and plans[0]["title"] == "one"


def test_existing_report_files_parse() -> None:
	reports = sorted((REPO_ROOT / "analysis").glob("issue-pr-audit-*.md"))
	if not reports:
		pytest.skip("no committed audit report")
	for path in reports:
		plans = act.parse_plans(path.read_text(encoding="utf-8"))
		assert plans, path.name
		assert all(plan["aud"].startswith("AUD-") and plan["fields"] for plan in plans), path.name


# --- filing ----------------------------------------------------------------------------


def test_twelve_plans_file_ten_then_two_newest_report_first(tmp_path: Path) -> None:
	"""#11929: the newest report is filed first; the older one finishes on the next run."""
	old = [f"old plan {index}" for index in range(7)]
	new = [f"new plan {index}" for index in range(5)]
	# report_sources hands file_issues the reports newest first.
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-30.md": _report(new), "issue-pr-audit-2026-11-29.md": _report(old)})
	transport = FakeTransport()
	first = _file(transport, sources, digest={"audit_fix_listing_ok": False})
	assert first["counts"]["filed"] == 10 and first["counts"]["capped"] == 2
	assert [payload["title"] for payload in transport.created] == [f"Audit fix: {title}" for title in new + old[:5]]
	assert first["complete_reports"] == ["issue-pr-audit-2026-11-30.md"]
	for payload in transport.created:
		assert payload["labels"] == ["ai:audit-fix", "ai:engine-claude"]
	# Next run: the filed report is in filed_reports (state), the listing has the issues.
	state = ipa.state_update({"version": 1, "repos": {}, "blocked": {}, "last_tg_date": ""}, {}, "2026-12-03", act_result=first)
	assert state["filed_reports"] == ["issue-pr-audit-2026-11-30.md"]
	remaining = [source for source in sources if source["name"] not in state["filed_reports"]]
	second = _file(transport, remaining, digest={"audit_fix_listing_ok": False})
	assert second["counts"] == {"filed": 2, "exists": 5, "tracked": 0, "capped": 0, "failed": 0, "delivered": 0, "expired": 0}
	assert second["complete_reports"] == ["issue-pr-audit-2026-11-29.md"]
	third = _file(transport, sources, digest={"audit_fix_listing_ok": False})
	assert third["counts"]["filed"] == 0 and third["counts"]["exists"] == 12
	assert len(transport.created) == 12


def test_tracking_url_and_processed_report_count_as_tracked(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {
		"issue-pr-audit-2026-11-29.md": _report(["queued plan"]),
		"issue-pr-audit-2026-11-30.md": _report(["tracked plan", "new plan"], tracking={1: "https://github.com/owner/host/pull/55"}),
	}, processed={"issue-pr-audit-2026-11-29.md"})
	transport = FakeTransport()
	logs: list[str] = []
	result = _file(transport, sources, logs=logs)
	assert result["counts"]["tracked"] == 2 and result["counts"]["filed"] == 1
	assert result["issues"]["issue-pr-audit-2026-11-30.md|AUD-001"]["url"] == "https://github.com/owner/host/pull/55"
	assert [payload["title"] for payload in transport.created] == ["Audit fix: new plan"]
	assert set(result["complete_reports"]) == {"issue-pr-audit-2026-11-29.md", "issue-pr-audit-2026-11-30.md"}
	assert any("op=file_issue report=issue-pr-audit-2026-11-30.md aud=AUD-001" in line and "outcome=tracked" in line for line in logs)
	assert all("tracked plan" not in line and "new plan" not in line for line in logs)


def test_tracking_field_starting_with_none_files_the_plan(tmp_path: Path) -> None:
	"""#12669: `none. <url> (closed)`, a bare `None`, and a bulleted, backticked or emphasised `none` name no tracker."""
	closed = f"https://github.com/{HOST}/issues/12467 (closed)"
	text = _report(["closed tracker plan", "bare none plan", "bulleted none plan", "backticked none plan", "emphasised none plan"], tracking={
		1: f"none. {closed} covered only part of it",
		2: "None",
		3: f"\n  - none. {closed}",
		4: f"`none`. {closed}",
		5: f"**none**. {closed}",
	})
	plans = act.parse_plans(text)
	assert plans[2]["fields"]["existing tracking"].startswith("- none.")
	assert [act.plan_tracking_url(plan) for plan in plans] == ["", "", "", "", ""]
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-30.md": text})
	transport = FakeTransport()
	result = _file(transport, sources)
	assert result["counts"]["filed"] == 5 and result["counts"]["tracked"] == 0
	assert [payload["title"] for payload in transport.created] == [
		"Audit fix: closed tracker plan", "Audit fix: bare none plan", "Audit fix: bulleted none plan",
		"Audit fix: backticked none plan", "Audit fix: emphasised none plan",
	]
	assert result["complete_reports"] == ["issue-pr-audit-2026-11-30.md"]


def test_tracking_url_also_in_evidence_files_the_plan(tmp_path: Path) -> None:
	"""#12669: the evidence item is not its own tracker, in any case or as /pull/; a later real tracker still counts."""
	evidence = f"https://github.com/{HOST}/issues/12281 is blocked"
	text = _report(["upper case self", "pull self", "self then tracker"], tracking={
		1: f"https://github.com/{HOST.upper()}/issues/12281 covers only scoping the gate",
		2: f"https://github.com/{HOST}/pull/12281",
		3: f"https://github.com/{HOST}/issues/12281 (blocked item), fixed by https://github.com/{HOST}/pull/77 (open)",
	}, evidence=evidence)
	plans = act.parse_plans(text)
	assert [act.plan_tracking_url(plan) for plan in plans] == ["", "", f"https://github.com/{HOST}/pull/77"]
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-30.md": text})
	transport = FakeTransport()
	result = _file(transport, sources)
	rows = result["issues"]
	assert rows["issue-pr-audit-2026-11-30.md|AUD-001"]["outcome"] == "filed"
	assert rows["issue-pr-audit-2026-11-30.md|AUD-002"]["outcome"] == "filed"
	for key in ("issue-pr-audit-2026-11-30.md|AUD-001", "issue-pr-audit-2026-11-30.md|AUD-002"):
		assert rows[key]["url"].startswith(f"https://github.com/{HOST}/issues/1")
		assert not rows[key]["url"].endswith("/12281")
	assert rows["issue-pr-audit-2026-11-30.md|AUD-003"] == {"number": None, "url": f"https://github.com/{HOST}/pull/77", "fp": act.plan_fp(plans[2]), "outcome": "tracked"}
	assert result["counts"]["filed"] == 2 and result["counts"]["tracked"] == 1


def test_prompts_say_a_tracking_url_stops_filing() -> None:
	"""#12669: the audit model is told that a URL under Existing tracking stops filing."""
	for rel in ("prompts/_templates/mode-issue-pr-audit.txt", "prompts/mode-issue-pr-audit.txt"):
		text = (REPO_ROOT / rel).read_text(encoding="utf-8")
		assert "a URL there stops the plan from being filed" in text, rel
		assert "Otherwise write `none`" in text, rel


def test_all_tracked_makes_no_api_call(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-29.md": _report(["a", "b"])}, processed={"issue-pr-audit-2026-11-29.md"})
	transport = FakeTransport()
	result = _file(transport, sources, digest={"audit_fix_listing_ok": False})
	assert result["counts"]["tracked"] == 2 and transport.calls == []


def test_digest_markers_dedupe_open_and_closed_issues(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-29.md": _report(["Open one", "Closed one", "Fresh one"])})
	markers = {
		act.ipa.title_hash(ipa.normalize_title("Open one")): {"number": 1, "url": "u1"},
		act.ipa.title_hash(ipa.normalize_title("closed  ONE!")): {"number": 2, "url": "u2"},
	}
	transport = FakeTransport()
	result = _file(transport, sources, digest={"audit_fix_listing_ok": True, "audit_fix_markers": markers})
	assert result["counts"]["exists"] == 2 and result["counts"]["filed"] == 1
	# The digest copy served the dedupe: no listing call.
	assert not any("/issues?" in endpoint for _, endpoint in transport.calls)


def test_listing_markers_trust_only_the_pipeline_author(tmp_path: Path) -> None:
	fp_open = act.plan_fp({"title": "Open one"})
	fp_closed = act.plan_fp({"title": "Closed one"})
	fp_forged = act.plan_fp({"title": "Forged one"})
	rows = [_row(1, "x", fp_open), _row(2, "y", fp_closed, state="closed"), _row(3, "z", fp_forged, author="mallory")]
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-29.md": _report(["Open one", "Closed one", "Forged one"])})
	transport = FakeTransport(rows=rows)
	result = _file(transport, sources, digest={"audit_fix_listing_ok": False})
	assert result["issues"]["issue-pr-audit-2026-11-29.md|AUD-001"]["outcome"] == "exists"
	assert result["issues"]["issue-pr-audit-2026-11-29.md|AUD-002"]["outcome"] == "exists"
	assert result["issues"]["issue-pr-audit-2026-11-29.md|AUD-003"]["outcome"] == "filed"


def test_same_title_twice_files_one_issue(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-29.md": _report(["Same title"]), "issue-pr-audit-2026-11-30.md": _report(["same   TITLE"])})
	transport = FakeTransport()
	result = _file(transport, sources)
	assert result["counts"]["filed"] == 1 and result["counts"]["exists"] == 1


def test_failed_create_is_not_retried_and_rereads_the_listing_once(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-29.md": _report(["landed", "lost", "fine"])})
	transport = FakeTransport(fail_posts=(1, 2), land_on_fail=True)
	result = _file(transport, sources)
	outcomes = [result["issues"][f"issue-pr-audit-2026-11-29.md|AUD-00{index}"]["outcome"] for index in (1, 2, 3)]
	# AUD-001 landed despite the error and the re-read found it; AUD-002 fails without a second re-read.
	assert outcomes == ["exists", "failed", "filed"]
	posts = [endpoint for method, endpoint in transport.calls if method == "POST" and endpoint.endswith("/issues")]
	assert len(posts) == 3
	assert sum(1 for method, endpoint in transport.calls if method == "GET" and "/issues?" in endpoint) == 1
	assert result["complete_reports"] == []


def test_failed_create_without_landing_is_failed(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-29.md": _report(["lost"])})
	transport = FakeTransport(fail_posts=(1,))
	result = _file(transport, sources)
	assert result["counts"]["failed"] == 1 and result["complete_reports"] == []


def test_listing_failure_files_nothing(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-29.md": _report(["a"])})
	transport = FakeTransport(fail_list=True)
	logs: list[str] = []
	assert _file(transport, sources, digest={"audit_fix_listing_ok": False}, logs=logs) is None
	assert not any(method == "POST" for method, _ in transport.calls)
	assert "ISSUE_PR_AUDIT_ACT outcome=skipped reason=listing_failed" in logs


def test_label_failure_files_nothing_and_missing_label_is_created(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-29.md": _report(["a"])})
	transport = FakeTransport(label_status="500")
	logs: list[str] = []
	assert _file(transport, sources, logs=logs) is None
	assert not any(method == "POST" for method, _ in transport.calls)
	assert "ISSUE_PR_AUDIT_ACT outcome=skipped reason=label_unavailable" in logs
	transport = FakeTransport(label_status="404")
	result = _file(transport, sources)
	assert ("POST", f"repos/{HOST}/labels") in transport.calls
	assert result["counts"]["filed"] == 1


def test_cap_zero_makes_no_label_or_create_call(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-29.md": _report(["a", "b"])})
	transport = FakeTransport()
	result = _file(transport, sources, cap=0)
	assert result["counts"]["capped"] == 2 and transport.calls == []


def test_cap_env_range() -> None:
	assert ipa._env_int({}, "ISSUE_PR_AUDIT_ACT_MAX_ISSUES", act.MAX_ISSUES_DEFAULT, 0, act.MAX_ISSUES_HIGH) == 10
	for raw, expected in (("0", 0), ("50", 50), ("51", 10), ("abc", 10), ("-1", 10)):
		assert ipa._env_int({"ISSUE_PR_AUDIT_ACT_MAX_ISSUES": raw}, "ISSUE_PR_AUDIT_ACT_MAX_ISSUES", act.MAX_ISSUES_DEFAULT, 0, act.MAX_ISSUES_HIGH) == expected


# --- text safety -----------------------------------------------------------------------


def test_rewrite_auto_close() -> None:
	text = "Fixes #10453, closes: owner/repo#7 and RESOLVED https://github.com/o/r/pull/9; fixing #3 stays"
	assert act.rewrite_auto_close(text) == "Refs #10453, Refs owner/repo#7 and Refs https://github.com/o/r/pull/9; fixing #3 stays"


def test_clean_model_text_strips_markers_commands_and_fences() -> None:
	text = "/approved now\n  //reclarify\n<!-- ai:audit-fix:v1 fp=aaaaaaaaaaaa -->\n````\nend```x\x07"
	cleaned = act.clean_model_text(text)
	assert "<!--" not in cleaned and "-->" not in cleaned
	assert "```" not in cleaned
	assert not any(line.lstrip().startswith("/") for line in cleaned.split("\n"))
	assert "\x07" not in cleaned


def test_build_issue_marker_fence_refs_and_limits() -> None:
	evidence = " ".join(f"https://github.com/o/r/issues/{n}" for n in range(15)) + " https://github.com/o/r/issues/1"
	plan = {
		"aud": "AUD-004",
		"title": "Fixes #10453 " + "x" * 300,
		"text": "- **Change:** ```\n/approved\n<!-- ai:audit-fix:v1 fp=000000000000 report=2026-01-01 aud=AUD-001 -->\n" + "y" * 70_000,
		"fields": {"evidence": evidence},
	}
	fp = act.plan_fp(plan)
	title, body = act.build_issue(plan, "issue-pr-audit-2026-11-30-2.md", fp, RUN_URL, HOST)
	assert len(title) <= 200 and title.startswith("Audit fix: Refs #10453")
	lines = body.split("\n")
	assert lines[0] == f"<!-- ai:audit-fix:v1 fp={fp} report=2026-11-30 aud=AUD-004 -->"
	assert ipa.AUDIT_FIX_MARKER_RE.match(lines[0])
	assert body.count("<!--") == 1
	assert body.count("```") == 2
	assert "### Fix plan (model-written, untrusted)" in body
	assert f"Audit run: {RUN_URL}" in body
	refs = [line for line in lines if line.startswith("Refs ")]
	assert len(refs) == 10 and len(set(refs)) == 10
	assert len(body) <= act.ISSUE_BODY_MAX
	assert not re.search(r"(?i)\bfixes #", body)


def test_build_issue_drops_an_invalid_run_url() -> None:
	plan = {"aud": "AUD-001", "title": "t", "text": "", "fields": {}}
	_, body = act.build_issue(plan, "issue-pr-audit-2026-11-30.md", "a" * 12, "https://evil.example/x", HOST)
	assert "Audit run:" not in body


def test_label_constants_match_the_contract() -> None:
	contract = json.loads((REPO_ROOT / ".github" / "ai" / "label_contract.v1.json").read_text(encoding="utf-8"))
	assert contract["labels"]["ai:audit-fix"] == {"color": act.LABEL_COLOR, "description": act.LABEL_DESCRIPTION}


# --- sources, state and purge ----------------------------------------------------------


def test_report_sources_order_filed_skip_and_today(tmp_path: Path) -> None:
	checkout = tmp_path / "checkout"
	work = tmp_path / "work"
	(checkout / "analysis").mkdir(parents=True)
	work.mkdir()
	for name in ("issue-pr-audit-2026-11-30.md", "issue-pr-audit-2026-11-29-2.md", "issue-pr-audit-2026-11-29.md", "issue-pr-audit-2026-11-28.md", "other.md"):
		(checkout / "analysis" / name).write_text("x", encoding="utf-8")
	(work / "report.md").write_text("today", encoding="utf-8")
	processing = checkout / "analysis" / "recommendation-processing-report.md"
	processing.write_text("- analysis/issue-pr-audit-2026-11-29.md: applied\n", encoding="utf-8")
	state = {"filed_reports": ["issue-pr-audit-2026-11-28.md", "bogus"]}
	sources = act.report_sources(work, checkout, "analysis/issue-pr-audit-2026-12-03.md", state, processing)
	# #11929: newest first; a same-day -N report comes before the plain name.
	assert [source["name"] for source in sources] == ["issue-pr-audit-2026-12-03.md", "issue-pr-audit-2026-11-30.md", "issue-pr-audit-2026-11-29-2.md", "issue-pr-audit-2026-11-29.md"]
	assert [source["processed"] for source in sources] == [False, False, False, True]
	assert sources[0]["path"] == work / "report.md"
	assert all(source["processed"] is False for source in act.report_sources(work, checkout, "", state, checkout / "missing.md"))


def test_state_update_merges_filed_reports_with_cap() -> None:
	base = {"version": 1, "repos": {}, "blocked": {}, "last_tg_date": "", "filed_reports": ["issue-pr-audit-2020-01-01.md"]}
	day = dt.date(2021, 1, 1)
	names = [f"issue-pr-audit-{(day + dt.timedelta(days=offset)).isoformat()}.md" for offset in range(130)]
	final = ipa.state_update(base, {}, "2026-12-03", act_result={"complete_reports": names + ["../evil.md", 5]})
	assert len(final["filed_reports"]) == ipa.FILED_REPORTS_MAX
	assert final["filed_reports"] == sorted(names)[-120:]
	assert ipa.state_update({"version": 1, "repos": {}, "blocked": {}, "last_tg_date": ""}, {}, "2026-12-03").get("filed_reports") is None


def test_classify_carries_filed_reports_and_copies_audit_fix() -> None:
	fp = "abcdefabcdef"
	raw = {
		"run_id": 1,
		"listing_start": "2026-12-03T06:00:00Z",
		"host": HOST,
		"repos": [],
		"audit_fix": ipa.audit_fix_entries([_row(5, "open fix", fp), _row(6, "closed fix", "", state="closed"), {"number": 7, "pull_request": {}}], LOGIN),
		"audit_fix_listing_ok": True,
	}
	state = {"version": 1, "repos": {}, "blocked": {}, "last_tg_date": "", "filed_reports": ["issue-pr-audit-2026-11-29.md", "x.md"]}
	digest, next_state = ipa.classify(raw, state, ipa.load_settings({}), log=lambda line: None)
	assert next_state["filed_reports"] == ["issue-pr-audit-2026-11-29.md"]
	assert digest["audit_fix_listing_ok"] is True
	assert digest["audit_fix_markers"] == {fp: {"number": 5, "url": f"https://github.com/{HOST}/issues/5"}}
	assert [entry["number"] for entry in digest["audit_fix_issues"]] == [5]
	rendered = ipa.render_model_input(digest)
	assert "### Open audit fix issues (cite instead of planning again)" in rendered
	assert "<untrusted_external_data" in rendered.split("### Open audit fix issues", 1)[1]


def test_validate_actions_accepts_an_open_audit_fix_issue() -> None:
	url = f"https://github.com/{HOST}/issues/5"
	digest = {"blocked": [{"display": "https://github.com/o/r/issues/1", "actionable": True}], "audit_fix_issues": [{"number": 5, "title": "t", "url": url}]}
	action = {"item": "https://github.com/o/r/issues/1", "kind": "fix_issue", "category": "pipeline_defect", "cause": url, "reason": "known defect"}
	valid, dropped = ipa.validate_actions([action], digest, "")
	assert dropped == 0 and valid[0]["cause"] == url


def test_purge_counts_filed_reports_as_processed(tmp_path: Path) -> None:
	(tmp_path / "analysis").mkdir()
	for name in ("issue-pr-audit-2026-10-01.md", "issue-pr-audit-2026-10-02.md", "issue-pr-audit-2026-10-03.md"):
		(tmp_path / "analysis" / name).write_text("x", encoding="utf-8")
	processing = tmp_path / "analysis" / "recommendation-processing-report.md"
	processing.write_text("- issue-pr-audit-2026-10-01.md\n", encoding="utf-8")
	kwargs = {"today": dt.date(2026, 12, 3), "retention_days": 30, "in_flight": set(), "log": lambda line: None}
	purged = ipa.purge_candidates(tmp_path, processing_report=processing, filed_reports={"issue-pr-audit-2026-10-02.md"}, **kwargs)
	assert purged == ["analysis/issue-pr-audit-2026-10-01.md", "analysis/issue-pr-audit-2026-10-02.md"]
	missing = tmp_path / "missing.md"
	assert ipa.purge_candidates(tmp_path, processing_report=missing, **kwargs) == []
	assert ipa.purge_candidates(tmp_path, processing_report=missing, filed_reports={"issue-pr-audit-2026-10-03.md"}, **kwargs) == ["analysis/issue-pr-audit-2026-10-03.md"]
	assert ipa.purge_candidates(tmp_path, today=dt.date(2026, 12, 3), retention_days=30, processing_report=processing, in_flight=None, log=lambda line: None, filed_reports={"issue-pr-audit-2026-10-02.md"}) == []


# --- CLI and wrapper against a fake gh ---------------------------------------------------


FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
base = os.environ["FAKE_GH_DIR"]
args = sys.argv[1:]
stdin = sys.stdin.read() if "--input" in args else ""
with open(os.path.join(base, "calls.log"), "a", encoding="utf-8") as handle:
	handle.write(json.dumps(args) + "\n")
store = os.path.join(base, "issues.json")
issues = json.load(open(store, encoding="utf-8")) if os.path.exists(store) else []
if args[:3] == ["api", "-X", "POST"]:
	payload = json.loads(stdin)
	if args[3].endswith("/issues"):
		number = 1000 + len(issues)
		row = {"number": number, "html_url": "https://github.com/owner/host/issues/%d" % number, "title": payload["title"],
			"body": payload["body"], "state": "open", "user": {"login": "pipeline-bot"}}
		issues.append(row)
		json.dump(issues, open(store, "w", encoding="utf-8"))
		print(json.dumps(row))
	else:
		print("{}")
	sys.exit(0)
endpoint = args[1]
if "/labels/" in endpoint:
	print(json.dumps({"name": "ai:audit-fix"}))
	sys.exit(0)
if "/issues?" in endpoint:
	page = int(endpoint.rsplit("page=", 1)[1])
	print(json.dumps(list(reversed(issues)) if page == 1 else []))
	sys.exit(0)
sys.stderr.write("gh: Not Found (HTTP 404)\n")
sys.exit(1)
'''


def _fake_env(tmp_path: Path, **extra: str) -> dict[str, str]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text(FAKE_GH, encoding="utf-8")
	gh.chmod(0o755)
	env = {key: value for key, value in os.environ.items() if not key.startswith(("ISSUE_PR_AUDIT", "GITHUB_", "GH_"))}
	env.update({"PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}", "FAKE_GH_DIR": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"})
	env.update(extra)
	return env


def _calls(tmp_path: Path) -> list[list[str]]:
	log = tmp_path / "calls.log"
	return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.is_file() else []


def _cli_setup(tmp_path: Path) -> tuple[Path, Path]:
	checkout = tmp_path / "checkout"
	work = tmp_path / "work"
	(checkout / "analysis").mkdir(parents=True)
	work.mkdir()
	(checkout / "analysis" / "issue-pr-audit-2026-11-29.md").write_text(_report([f"old plan {index}" for index in range(7)]), encoding="utf-8")
	(checkout / "analysis" / "issue-pr-audit-2026-11-30.md").write_text(_report([f"new plan {index}" for index in range(5)]), encoding="utf-8")
	(work / "digest.json").write_text(json.dumps({"audit_fix_listing_ok": False}), encoding="utf-8")
	(work / "raw.json").write_text(json.dumps({"pipeline_login": LOGIN}), encoding="utf-8")
	return checkout, work


def _cli(env: dict[str, str], checkout: Path, work: Path, today_report: str = "") -> subprocess.CompletedProcess:
	return subprocess.run(
		[sys.executable, "-B", str(ACT_SCRIPT), "file-issues", "--workdir", str(work), "--checkout", str(checkout), "--host", HOST, "--run-url", RUN_URL, "--today-report", today_report],
		env=env, capture_output=True, text=True, timeout=120,
	)


def test_cli_done_condition_ten_then_two_then_none(tmp_path: Path) -> None:
	checkout, work = _cli_setup(tmp_path)
	# The open-backlog limit is off here: this test pins the per-run cap.
	env = _fake_env(tmp_path, ISSUE_PR_AUDIT_ACT_MAX_OPEN="0")
	proc = _cli(env, checkout, work)
	assert proc.returncode == 0, proc.stderr
	assert "ISSUE_PR_AUDIT_ACT op=file_issues filed=10 exists=0 tracked=0 capped=2 failed=0" in proc.stdout
	first = json.loads((work / "act-issues.json").read_text(encoding="utf-8"))
	assert first["complete_reports"] == ["issue-pr-audit-2026-11-30.md"]
	created = json.loads((tmp_path / "issues.json").read_text(encoding="utf-8"))
	assert [row["title"] for row in created[:5]] == [f"Audit fix: new plan {index}" for index in range(5)]
	assert [row["title"] for row in created[5:10]] == [f"Audit fix: old plan {index}" for index in range(5)]
	posts = [call for call in _calls(tmp_path) if call[:3] == ["api", "-X", "POST"]]
	# The JSON body goes on stdin, never as an argument.
	assert all("--input" in call and not any("Audit fix" in arg for arg in call) for call in posts)
	state = ipa.state_update({"version": 1, "repos": {}, "blocked": {}, "last_tg_date": ""}, {}, "2026-12-03", act_result=first)
	(checkout / "analysis" / "issue_pr_audit_state.json").write_text(json.dumps(state), encoding="utf-8")
	proc = _cli(env, checkout, work)
	assert "ISSUE_PR_AUDIT_ACT op=file_issues filed=2 exists=5 tracked=0 capped=0 failed=0" in proc.stdout
	proc = _cli(env, checkout, work)
	assert "ISSUE_PR_AUDIT_ACT op=file_issues filed=0 exists=7 tracked=0 capped=0 failed=0" in proc.stdout
	assert len(json.loads((tmp_path / "issues.json").read_text(encoding="utf-8"))) == 12


def test_cli_disabled_makes_no_api_call(tmp_path: Path) -> None:
	checkout, work = _cli_setup(tmp_path)
	env = _fake_env(tmp_path, ISSUE_PR_AUDIT_ACT_ENABLED="false")
	proc = _cli(env, checkout, work)
	assert proc.returncode == 0
	assert "ISSUE_PR_AUDIT_ACT outcome=skipped reason=disabled" in proc.stdout
	assert _calls(tmp_path) == []


def test_cli_skips_without_login_or_digest(tmp_path: Path) -> None:
	checkout, work = _cli_setup(tmp_path)
	env = _fake_env(tmp_path)
	(work / "raw.json").write_text("{}", encoding="utf-8")
	assert "reason=login_unknown" in _cli(env, checkout, work).stdout
	(work / "digest.json").unlink()
	assert "reason=no_digest" in _cli(env, checkout, work).stdout
	assert _calls(tmp_path) == [] and not (work / "act-issues.json").exists()


def test_wrapper_act_issues_disabled_and_report_invalid(tmp_path: Path) -> None:
	_, work = _cli_setup(tmp_path)
	(work / "report.md").write_text(_report(["today plan"]), encoding="utf-8")
	(work / "act-issues.json").write_text("{}", encoding="utf-8")
	base = {"ISSUE_PR_AUDIT_WORKDIR": str(work), "GH_TOKEN": "x", "GITHUB_REPOSITORY": HOST, "GITHUB_RUN_ID": "1"}
	proc = subprocess.run(["bash", str(RUN_SCRIPT), "act-issues"], env=_fake_env(tmp_path, **base), capture_output=True, text=True, timeout=120)
	assert proc.returncode == 0
	assert "ISSUE_PR_AUDIT_SKIPPED reason=report_invalid stage=act-issues" in proc.stdout
	assert not (work / "act-issues.json").exists()
	(work / "report.valid").write_text("", encoding="utf-8")
	proc = subprocess.run(["bash", str(RUN_SCRIPT), "act-issues"], env=_fake_env(tmp_path, ISSUE_PR_AUDIT_ACT_ENABLED="false", **base), capture_output=True, text=True, timeout=120)
	assert proc.returncode == 0, proc.stderr
	assert "ISSUE_PR_AUDIT_ACT outcome=skipped reason=disabled" in proc.stdout
	assert _calls(tmp_path) == []
	proc = subprocess.run(["bash", str(RUN_SCRIPT), "act-issues"], env=_fake_env(tmp_path, ISSUE_PR_AUDIT_ENABLED="false", **base), capture_output=True, text=True, timeout=120)
	assert "ISSUE_PR_AUDIT_SKIPPED reason=disabled stage=act-issues" in proc.stdout


def _function_body(text: str, name: str) -> str:
	match = re.search(rf"^{name}\(\)\n\{{\n.*?^\}}\n", text, re.M | re.S)
	assert match, name
	return match.group(0)


def test_next_report_rel_agrees_with_deliver(tmp_path: Path) -> None:
	text = RUN_SCRIPT.read_text(encoding="utf-8")
	helper = _function_body(text, "ipa_next_report_rel")
	deliver = _function_body(text, "ipa_deliver")
	for line in (
		'report_rel="analysis/issue-pr-audit-${today}.md"',
		"suffix=2",
		'while [ -e "${report_rel}" ]; do',
		'report_rel="analysis/issue-pr-audit-${today}-${suffix}.md"',
		"suffix=$((suffix + 1))",
	):
		assert line in helper and line in deliver, line
	today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
	(tmp_path / "analysis").mkdir()
	script = f'REPO_ROOT="{tmp_path}"\n{helper}\nipa_next_report_rel\n'
	assert subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout.strip() == f"analysis/issue-pr-audit-{today}.md"
	(tmp_path / "analysis" / f"issue-pr-audit-{today}.md").write_text("x", encoding="utf-8")
	(tmp_path / "analysis" / f"issue-pr-audit-{today}-2.md").write_text("x", encoding="utf-8")
	assert subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout.strip() == f"analysis/issue-pr-audit-{today}-3.md"
	assert "--state \"${work}/state.json\"" in deliver


# --- review fixes: kill switch, truncated listing, in-flight and report path ------------


def test_cli_non_true_switch_values_make_no_api_call(tmp_path: Path) -> None:
	checkout, work = _cli_setup(tmp_path)
	for value in ("disabled", "skip", "fasle", "n"):
		proc = _cli(_fake_env(tmp_path, ISSUE_PR_AUDIT_ACT_ENABLED=value), checkout, work)
		assert "ISSUE_PR_AUDIT_ACT outcome=skipped reason=disabled" in proc.stdout, value
	assert _calls(tmp_path) == []


class _FullPageTransport(FakeTransport):
	def rest(self, endpoint: str):
		if "/issues?" in endpoint:
			self.calls.append(("GET", endpoint))
			return [_row(index, "t") for index in range(100)]
		return super().rest(endpoint)


def test_truncated_listing_files_nothing(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-29.md": _report(["a"])})
	transport = _FullPageTransport()
	logs: list[str] = []
	assert _file(transport, sources, digest={"audit_fix_listing_ok": False}, logs=logs) is None
	assert "ISSUE_PR_AUDIT_ACT outcome=skipped reason=listing_truncated" in logs
	assert any(line.startswith("::warning::") and "AUDIT_FIX_LIST_MAX_PAGES" in line for line in logs)
	assert "ISSUE_PR_AUDIT_ACT outcome=skipped reason=listing_failed" not in logs
	assert not any(method == "POST" for method, _ in transport.calls)
	assert sum(1 for method, endpoint in transport.calls if method == "GET" and "/issues?" in endpoint) == ipa.AUDIT_FIX_LIST_MAX_PAGES
	with pytest.raises(ApiError):
		act.list_markers(_FullPageTransport(), HOST, LOGIN)


def test_report_sources_counts_in_flight_reports_as_processed(tmp_path: Path) -> None:
	checkout = tmp_path / "checkout"
	(checkout / "analysis").mkdir(parents=True)
	for name in ("issue-pr-audit-2026-11-29.md", "issue-pr-audit-2026-11-30.md"):
		(checkout / "analysis" / name).write_text("x", encoding="utf-8")
	sources = act.report_sources(tmp_path, checkout, "", {}, checkout / "missing.md", in_flight={"analysis/issue-pr-audit-2026-11-29.md"})
	assert [(source["name"], source["processed"]) for source in sources] == [("issue-pr-audit-2026-11-30.md", False), ("issue-pr-audit-2026-11-29.md", True)]


def test_cli_in_flight_file_and_report_path(tmp_path: Path) -> None:
	checkout, work = _cli_setup(tmp_path)
	custom = checkout / "custom-processing.md"
	custom.write_text("- analysis/issue-pr-audit-2026-11-29.md: applied\n", encoding="utf-8")
	in_flight = tmp_path / "in-flight.txt"
	in_flight.write_text("analysis/issue-pr-audit-2026-11-30.md\n", encoding="utf-8")
	env = _fake_env(tmp_path, APPLY_ANALYSIS_REPORT_PATH="custom-processing.md")
	base = [sys.executable, "-B", str(ACT_SCRIPT), "file-issues", "--workdir", str(work), "--checkout", str(checkout), "--host", HOST, "--run-url", RUN_URL]
	proc = subprocess.run(base + ["--in-flight-file", str(in_flight)], env=env, capture_output=True, text=True, timeout=120)
	assert "ISSUE_PR_AUDIT_ACT op=file_issues filed=0 exists=0 tracked=12 capped=0 failed=0" in proc.stdout, proc.stdout + proc.stderr
	proc = subprocess.run(base + ["--in-flight-file", str(tmp_path / "absent.txt")], env=env, capture_output=True, text=True, timeout=120)
	assert "ISSUE_PR_AUDIT_ACT outcome=skipped reason=in_flight_unavailable" in proc.stdout
	assert _calls(tmp_path) == [] and not (work / "act-issues.json").exists()


def test_audit_fix_listing_cap_reads_ten_pages() -> None:
	assert ipa.AUDIT_FIX_LIST_MAX_PAGES == 10


def test_wrapper_surfaces_the_in_flight_failure_reason() -> None:
	body = _function_body(RUN_SCRIPT.read_text(encoding="utf-8"), "ipa_act_issues")
	assert "grep -E '^APPLY_ANALYSIS_IN_FLIGHT_DOCS ' \"${IPA_WORKDIR}/act-in-flight.err\"" in body


def test_collect_marks_a_truncated_audit_fix_listing_not_ok() -> None:
	text = (REPO_ROOT / "scripts" / "issue_pr_audit.py").read_text(encoding="utf-8")
	assert "audit_fix_ok = not audit_fix_truncated" in text


def test_render_caps_open_audit_fix_citations_but_keeps_the_full_digest() -> None:
	"""Review fix: a large open backlog must not crowd blocked items out of the model input."""
	rows = [_row(number, f"fix {number}", f"{number:012x}") for number in range(1, ipa.AUDIT_FIX_RENDER_MAX + 31)]
	raw = {"run_id": 1, "listing_start": "2026-12-03T06:00:00Z", "host": HOST, "repos": [], "audit_fix": ipa.audit_fix_entries(rows, LOGIN), "audit_fix_listing_ok": True}
	digest, _ = ipa.classify(raw, {"version": 1, "repos": {}, "blocked": {}, "last_tg_date": ""}, ipa.load_settings({}), log=lambda line: None)
	assert len(digest["audit_fix_issues"]) == ipa.AUDIT_FIX_RENDER_MAX + 30
	assert len(digest["audit_fix_markers"]) == ipa.AUDIT_FIX_RENDER_MAX + 30
	section = ipa.render_model_input(digest).split("### Open audit fix issues", 1)[1].split("\n### ", 1)[0]
	assert section.count(f"https://github.com/{HOST}/issues/") == ipa.AUDIT_FIX_RENDER_MAX
	assert "- (30 more open audit fix issues not shown)" in section


# --- #11929: newest report first and the open audit-fix backlog limit ------------------


def _checkout_reports(tmp_path: Path, reports: dict[str, str]) -> tuple[Path, Path]:
	checkout = tmp_path / "checkout"
	work = tmp_path / "work"
	(checkout / "analysis").mkdir(parents=True)
	work.mkdir()
	for name, text in reports.items():
		(checkout / "analysis" / name).write_text(text, encoding="utf-8")
	return checkout, work


def _open_digest(count: int) -> dict:
	issues = [{"number": 500 + index, "title": "t", "url": f"https://github.com/{HOST}/issues/{500 + index}"} for index in range(count)]
	return {"audit_fix_listing_ok": True, "audit_fix_markers": {}, "audit_fix_issues": issues}


def test_newest_report_filed_first_older_on_next_run(tmp_path: Path) -> None:
	checkout, work = _checkout_reports(tmp_path, {
		"issue-pr-audit-2026-11-29.md": _report(["older plan"]),
		"issue-pr-audit-2026-12-24.md": _report(["newer plan"]),
	})
	missing = checkout / "missing.md"
	transport = FakeTransport()
	sources = act.report_sources(work, checkout, "", {}, missing)
	first = _file(transport, sources, cap=1)
	assert [payload["title"] for payload in transport.created] == ["Audit fix: newer plan"]
	assert first["issues"]["issue-pr-audit-2026-12-24.md|AUD-001"]["outcome"] == "filed"
	assert first["issues"]["issue-pr-audit-2026-11-29.md|AUD-001"]["outcome"] == "capped"
	assert first["complete_reports"] == ["issue-pr-audit-2026-12-24.md"]
	state = ipa.state_update({"version": 1, "repos": {}, "blocked": {}, "last_tg_date": ""}, {}, "2026-12-25", act_result=first)
	second = _file(transport, act.report_sources(work, checkout, "", state, missing), cap=1)
	assert [payload["title"] for payload in transport.created] == ["Audit fix: newer plan", "Audit fix: older plan"]
	assert second["complete_reports"] == ["issue-pr-audit-2026-11-29.md"]


def test_same_fp_in_two_reports_files_the_newest_once(tmp_path: Path) -> None:
	checkout, work = _checkout_reports(tmp_path, {
		"issue-pr-audit-2026-11-29.md": _report(["Same title"]),
		"issue-pr-audit-2026-12-24.md": _report(["same   TITLE"]),
	})
	transport = FakeTransport()
	result = _file(transport, act.report_sources(work, checkout, "", {}, checkout / "missing.md"))
	assert len(transport.created) == 1
	assert "report=2026-12-24 aud=AUD-001" in transport.created[0]["body"].split("\n", 1)[0]
	newest = result["issues"]["issue-pr-audit-2026-12-24.md|AUD-001"]
	older = result["issues"]["issue-pr-audit-2026-11-29.md|AUD-001"]
	assert newest["outcome"] == "filed" and older["outcome"] == "exists"
	assert older["number"] == newest["number"]


def test_open_backlog_lowers_the_cap(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-29.md": _report([f"plan {index}" for index in range(5)])})
	# 10 open, limit 10: nothing filed, no label call, every plan capped.
	transport = FakeTransport()
	logs: list[str] = []
	result = _file(transport, sources, digest=_open_digest(10), logs=logs, max_open=10)
	assert result["counts"]["capped"] == 5 and result["counts"]["filed"] == 0
	assert transport.calls == []
	assert "ISSUE_PR_AUDIT_ACT op=backlog open=10 limit=10 cap=0" in logs
	assert result["complete_reports"] == []
	# 7 open: three are filed.
	transport = FakeTransport()
	logs = []
	result = _file(transport, sources, digest=_open_digest(7), logs=logs, max_open=10)
	assert result["counts"]["filed"] == 3 and result["counts"]["capped"] == 2
	assert "ISSUE_PR_AUDIT_ACT op=backlog open=7 limit=10 cap=3" in logs
	# The per-run cap still applies when it is lower.
	result = _file(FakeTransport(), sources, digest=_open_digest(7), cap=1, max_open=10)
	assert result["counts"]["filed"] == 1
	# Limit 0: today's behaviour.
	logs = []
	result = _file(FakeTransport(), sources, digest=_open_digest(10), logs=logs, max_open=0)
	assert result["counts"]["filed"] == 5
	assert "ISSUE_PR_AUDIT_ACT op=backlog open=10 limit=0 cap=10" in logs
	# Unknown count (digest markers usable, open list missing): today's cap.
	logs = []
	result = _file(FakeTransport(), sources, digest={"audit_fix_listing_ok": True, "audit_fix_markers": {}}, logs=logs, max_open=10)
	assert result["counts"]["filed"] == 5
	assert "ISSUE_PR_AUDIT_ACT op=backlog open=unknown limit=10 cap=10" in logs
	# Digest copy failed and the fallback listing fails: nothing is filed.
	logs = []
	assert _file(FakeTransport(fail_list=True), sources, digest={"audit_fix_listing_ok": False}, logs=logs, max_open=10) is None
	assert "ISSUE_PR_AUDIT_ACT outcome=skipped reason=listing_failed" in logs
	# Fallback listing: its open rows give the count.
	rows = [_row(index, f"other {index}", f"{index:012x}") for index in range(1, 9)]
	logs = []
	result = _file(FakeTransport(rows=rows), sources, digest={"audit_fix_listing_ok": False}, logs=logs, max_open=10)
	assert result["counts"]["filed"] == 2 and result["counts"]["capped"] == 3
	assert "ISSUE_PR_AUDIT_ACT op=backlog open=8 limit=10 cap=2" in logs


def test_closed_audit_fix_issue_is_not_counted_open(tmp_path: Path) -> None:
	rows = [_row(index, f"closed {index}", f"{index:012x}", state="closed") for index in range(1, 11)]
	rows += [_row(20, "open one", "0000000000aa"), _row(21, "open two", "0000000000bb")]
	markers, open_count = act._list_audit_fix(FakeTransport(rows=rows), HOST, LOGIN)
	assert open_count == 2 and len(markers) == 12
	assert act.load_markers_with_open({"audit_fix_listing_ok": False}, FakeTransport(rows=rows), HOST, LOGIN)[1] == 2
	assert act.list_markers(FakeTransport(rows=rows), HOST, LOGIN) == markers
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-29.md": _report(["new plan"])})
	logs: list[str] = []
	result = _file(FakeTransport(rows=rows), sources, digest={"audit_fix_listing_ok": False}, logs=logs, max_open=10)
	assert result["counts"]["filed"] == 1
	assert "ISSUE_PR_AUDIT_ACT op=backlog open=2 limit=10 cap=8" in logs
	# The digest copy is the open subset already; a failed listing is unknown.
	assert act.open_audit_fix_count(_open_digest(3)) == 3
	assert act.open_audit_fix_count({"audit_fix_listing_ok": False, "audit_fix_issues": [{"number": 1}]}) is None
	assert act.open_audit_fix_count({"audit_fix_listing_ok": True, "audit_fix_issues": [{"number": "x"}, "y", {"number": 4}]}) == 1


def test_max_open_env_range() -> None:
	assert ipa._env_int({}, "ISSUE_PR_AUDIT_ACT_MAX_OPEN", act.MAX_OPEN_DEFAULT, 0, act.MAX_OPEN_HIGH) == 10
	for raw, expected in (("0", 0), ("100", 100), ("101", 10), ("abc", 10), ("-1", 10)):
		assert ipa._env_int({"ISSUE_PR_AUDIT_ACT_MAX_OPEN": raw}, "ISSUE_PR_AUDIT_ACT_MAX_OPEN", act.MAX_OPEN_DEFAULT, 0, act.MAX_OPEN_HIGH) == expected


def test_cli_default_open_limit_stops_filing_at_ten_open(tmp_path: Path) -> None:
	checkout, work = _cli_setup(tmp_path)
	env = _fake_env(tmp_path)
	proc = _cli(env, checkout, work)
	assert proc.returncode == 0, proc.stderr
	assert "ISSUE_PR_AUDIT_ACT op=backlog open=0 limit=10 cap=10" in proc.stdout
	assert "ISSUE_PR_AUDIT_ACT op=file_issues filed=10 exists=0 tracked=0 capped=2 failed=0" in proc.stdout
	proc = _cli(env, checkout, work)
	assert proc.returncode == 0, proc.stderr
	assert "ISSUE_PR_AUDIT_ACT op=backlog open=10 limit=10 cap=0" in proc.stdout
	assert "ISSUE_PR_AUDIT_ACT op=file_issues filed=0 exists=10 tracked=0 capped=2 failed=0" in proc.stdout
	assert len(json.loads((tmp_path / "issues.json").read_text(encoding="utf-8"))) == 10


# --- #12595: skip plans a merged pull request has already delivered --------------------


def _pr(number: int, merged_at: str, head: str = "fix/branch", repo: str = HOST, merged: bool = True) -> dict:
	return {"__typename": "PullRequest", "number": number, "merged": merged, "mergedAt": merged_at, "headRefName": head, "repository": {"nameWithOwner": repo}}


def _xref(pr: dict, created_at: str, cross: bool = False) -> dict:
	return {"__typename": "CrossReferencedEvent", "createdAt": created_at, "isCrossRepository": cross, "source": pr}


def _delivered_payload(events_by_number: dict[int, list[dict]]) -> dict:
	repository = {f"e{number}": {"__typename": "Issue", "number": number, "issueTimelineItems": {"nodes": events}} for number, events in events_by_number.items()}
	return {"data": {"repository": repository}}


def _windowed_report(titles: list[str], evidence: str, window_end: str = "2026-11-29T06:00:00Z") -> str:
	text = _report(titles, evidence=evidence)
	return text.replace("<!-- issue-pr-audit: window_start=x -->", f"<!-- issue-pr-audit: window_start=x window_end={window_end} run=1 repos=1 -->", 1)


EVIDENCE_77 = f"https://github.com/{HOST}/issues/77"
TODAY_NAME = "analysis/issue-pr-audit-2026-12-03.md"


def test_older_plan_with_merged_referencing_pr_is_delivered(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-29.md": _windowed_report(["Fixed meanwhile"], EVIDENCE_77)})
	transport = FakeTransport()
	transport.graphql_payload = _delivered_payload({77: [_xref(_pr(90, "2026-11-30T10:00:00Z"), "2026-11-30T09:00:00Z")]})
	logs: list[str] = []
	result = _file(transport, sources, logs=logs, today_name=TODAY_NAME)
	entry = result["issues"]["issue-pr-audit-2026-11-29.md|AUD-001"]
	assert entry["outcome"] == "delivered" and entry["pr"] == 90 and entry["number"] is None and entry["url"] == ""
	assert transport.created == []
	assert not any(method == "POST" for method, _ in transport.calls)
	assert any("op=file_issue report=issue-pr-audit-2026-11-29.md aud=AUD-001" in line and line.endswith("outcome=delivered pr=90") for line in logs)
	assert "ISSUE_PR_AUDIT_ACT op=delivered_check refs=1 queries=1 outcome=ok" in logs
	assert result["counts"]["delivered"] == 1
	assert logs[-1].endswith("failed=0 delivered=1 expired=0")
	assert result["complete_reports"] == ["issue-pr-audit-2026-11-29.md"]
	assert "e77: issueOrPullRequest(number: 77)" in transport.graphql_queries[0]
	assert 'repository(owner: "owner", name: "host")' in transport.graphql_queries[0]


def test_same_day_report_files_without_delivered_query(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {
		"issue-pr-audit-2026-12-03.md": _windowed_report(["Today plan"], EVIDENCE_77, "2026-12-03T06:00:00Z"),
		"issue-pr-audit-2026-12-03-2.md": _windowed_report(["Today second plan"], EVIDENCE_77, "2026-12-03T07:00:00Z"),
	})
	transport = FakeTransport()
	transport.graphql_payload = _delivered_payload({77: [_xref(_pr(90, "2026-12-03T10:00:00Z"), "2026-12-03T09:00:00Z")]})
	logs: list[str] = []
	result = _file(transport, sources, logs=logs, today_name="analysis/issue-pr-audit-2026-12-03-2.md")
	assert transport.graphql_queries == []
	assert result["counts"]["filed"] == 2 and result["counts"]["delivered"] == 0
	assert "ISSUE_PR_AUDIT_ACT op=delivered_check refs=0 queries=0 outcome=skipped reason=no_candidates" in logs


def test_delivered_check_failure_files_as_today(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-29.md": _windowed_report(["Plan"], EVIDENCE_77)})
	for payload in (ApiError("gh_api_failed status=502"), {"errors": [{"message": "x"}]}, {"data": {"repository": {"e77": {"__typename": "Issue", "issueTimelineItems": "bad"}}}}):
		transport = FakeTransport()
		transport.graphql_payload = payload
		logs: list[str] = []
		result = _file(transport, sources, logs=logs, today_name=TODAY_NAME)
		assert "ISSUE_PR_AUDIT_ACT op=delivered_check refs=1 queries=1 outcome=failed" in logs, payload
		assert result["issues"]["issue-pr-audit-2026-11-29.md|AUD-001"]["outcome"] == "filed"
		assert len(transport.created) == 1


def test_report_complete_when_only_other_plan_is_delivered(tmp_path: Path) -> None:
	text = _windowed_report(["Already filed", "Fixed meanwhile"], EVIDENCE_77)
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-29.md": text})
	markers = {act.plan_fp({"title": "Already filed"}): {"number": 5, "url": "u5"}}
	transport = FakeTransport()
	transport.graphql_payload = _delivered_payload({77: [_xref(_pr(90, "2026-11-30T10:00:00Z"), "2026-11-30T09:00:00Z")]})
	result = _file(transport, sources, digest={"audit_fix_listing_ok": True, "audit_fix_markers": markers}, today_name=TODAY_NAME)
	assert result["issues"]["issue-pr-audit-2026-11-29.md|AUD-001"]["outcome"] == "exists"
	assert result["issues"]["issue-pr-audit-2026-11-29.md|AUD-002"]["outcome"] == "delivered"
	assert result["complete_reports"] == ["issue-pr-audit-2026-11-29.md"]
	# Only delivered plans are new: no label call, no create.
	assert transport.calls == []


def test_delivered_check_ignores_early_chore_and_cross_repo_prs(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-29.md": _windowed_report(["Still broken"], EVIDENCE_77)})
	events = [
		_xref(_pr(91, "2026-11-29T05:00:00Z"), "2026-11-29T04:00:00Z"),
		_xref(_pr(92, "2026-11-30T10:00:00Z", head="auto/issue-pr-audit-report-1-1"), "2026-11-30T09:00:00Z"),
		_xref(_pr(93, "2026-11-30T10:00:00Z", repo="other/repo"), "2026-11-30T09:00:00Z", cross=True),
		_xref(_pr(94, "2026-11-30T10:00:00Z"), "2026-11-30T11:00:00Z"),
		_xref(_pr(95, "2026-11-30T10:00:00Z", merged=False), "2026-11-30T09:00:00Z"),
		_xref(_pr(77, "2026-11-30T10:00:00Z"), "2026-11-30T09:00:00Z"),
	]
	transport = FakeTransport()
	transport.graphql_payload = _delivered_payload({77: events})
	result = _file(transport, sources, today_name=TODAY_NAME)
	assert result["issues"]["issue-pr-audit-2026-11-29.md|AUD-001"]["outcome"] == "filed"
	assert len(transport.graphql_queries) == 1


def test_delivered_check_batches_one_query_for_all_plans(tmp_path: Path) -> None:
	def evidence(number: int) -> str:
		return f"https://github.com/{HOST}/issues/{number} https://github.com/other/repo/issues/{number + 1}"
	reports = {
		"issue-pr-audit-2026-11-28.md": _windowed_report(["Plan a"], evidence(10), "2026-11-28T06:00:00Z"),
		"issue-pr-audit-2026-11-29.md": _windowed_report(["Plan b", "Plan c"], evidence(20)),
		"issue-pr-audit-2026-11-30.md": _report(["Tracked plan"], tracking={1: f"https://github.com/{HOST}/pull/1"}, evidence=evidence(30)),
		"issue-pr-audit-2026-12-01.md": _report(["Known plan"], evidence=evidence(40)),
	}
	sources = _sources(tmp_path, reports)
	markers = {act.plan_fp({"title": "Known plan"}): {"number": 5, "url": "u5"}}
	transport = FakeTransport()
	transport.graphql_payload = _delivered_payload({10: [], 20: [{"__typename": "ClosedEvent", "createdAt": "2026-11-30T10:00:05Z", "closer": _pr(99, "2026-11-30T10:00:00Z")}]})
	result = _file(transport, sources, digest={"audit_fix_listing_ok": True, "audit_fix_markers": markers}, today_name=TODAY_NAME)
	assert len(transport.graphql_queries) == 1
	query = transport.graphql_queries[0]
	assert set(re.findall(r"\be([0-9]+): issueOrPullRequest", query)) == {"10", "20"}
	assert result["issues"]["issue-pr-audit-2026-11-28.md|AUD-001"]["outcome"] == "filed"
	assert result["issues"]["issue-pr-audit-2026-11-29.md|AUD-001"]["outcome"] == "delivered"
	assert result["issues"]["issue-pr-audit-2026-11-29.md|AUD-001"]["pr"] == 99
	assert result["issues"]["issue-pr-audit-2026-11-29.md|AUD-002"]["outcome"] == "delivered"


def test_delivered_query_batches_and_caps_refs() -> None:
	transport = FakeTransport()
	logs: list[str] = []
	found = act.fetch_delivered(transport, HOST, list(range(1, 151)), log=logs.append)
	assert len(transport.graphql_queries) == 2
	assert sorted(found) == list(range(1, 101))
	assert "ISSUE_PR_AUDIT_ACT op=delivered_check refs=100 queries=2 outcome=ok" in logs


def test_report_cutoff_reads_window_end_and_falls_back() -> None:
	marker = "<!-- issue-pr-audit: window_start=a window_end=2026-11-29T06:19:07Z run=1 repos=2 -->\nbody"
	assert act._report_cutoff(marker, "issue-pr-audit-2026-11-29.md") == "2026-11-29T06:19:07Z"
	assert act._report_cutoff("<!-- issue-pr-audit: window_start=a -->", "issue-pr-audit-2026-11-29-2.md") == "2026-11-30T00:00:00Z"
	assert act._report_cutoff("# no marker\nwindow_end=2026-11-01T00:00:00Z ", "issue-pr-audit-2026-11-29.md") == "2026-11-30T00:00:00Z"
	# A window_end before the report date never moves the cutoff earlier.
	early = "<!-- issue-pr-audit: window_end=2026-11-01T00:00:00Z run=1 -->"
	assert act._report_cutoff(early, "issue-pr-audit-2026-11-29.md") == "2026-11-29T00:00:00Z"


def test_host_evidence_numbers_only_this_repository() -> None:
	plan = {"fields": {"evidence": f"https://github.com/OWNER/HOST/pull/3 https://github.com/o/r/issues/4 https://github.com/{HOST}/issues/3 https://github.com/{HOST}/issues/9"}}
	assert act._host_evidence_numbers(plan, HOST) == [3, 9]


class _NotFoundTransport(FakeTransport):
	"""Fails any query that names a number in ``bad`` (GitHub NOT_FOUND makes gh exit non-zero)."""

	def __init__(self, bad: set[int], events: dict[int, list[dict]] | None = None) -> None:
		super().__init__()
		self.bad = bad
		self.events = events or {}

	def graphql(self, query: str):
		self.graphql_queries.append(query)
		numbers = {int(n) for n in re.findall(r"\be([0-9]+): issueOrPullRequest", query)}
		if numbers & self.bad:
			raise ApiError("gh_api_failed status=unknown")
		return _delivered_payload({number: self.events.get(number, []) for number in numbers})


def test_delivered_check_isolates_unresolvable_number() -> None:
	merged = [_xref(_pr(90, "2026-11-30T10:00:00Z"), "2026-11-30T09:00:00Z")]
	transport = _NotFoundTransport({7}, {77: merged})
	logs: list[str] = []
	found = act.fetch_delivered(transport, HOST, list(range(1, 51)) + [77], log=logs.append)
	assert found is not None and 7 not in found and found[77][0]["pr"] == 90
	assert set(found) == set(range(1, 51)) - {7} | {77}
	assert len(transport.graphql_queries) <= act.DELIVERED_QUERY_MAX_READS
	assert any(line.startswith("ISSUE_PR_AUDIT_ACT op=delivered_check refs=51 ") and line.endswith("outcome=ok") for line in logs)


def test_delivered_check_stops_on_http_error() -> None:
	"""An HTTP status is a service failure, not an unresolvable number: no split."""
	transport = FakeTransport()
	transport.graphql_payload = ApiError("gh_api_failed status=502")
	logs: list[str] = []
	assert act.fetch_delivered(transport, HOST, list(range(1, 11)), log=logs.append) is None
	assert len(transport.graphql_queries) == 1
	assert "ISSUE_PR_AUDIT_ACT op=delivered_check refs=10 queries=1 outcome=failed" in logs


def test_delivered_check_two_bad_numbers_in_different_halves() -> None:
	"""Review fix: bad numbers in both halves of batch 1 neither fail the check nor starve batch 2."""
	merged = [_xref(_pr(90, "2026-11-30T10:00:00Z"), "2026-11-30T09:00:00Z")]
	transport = _NotFoundTransport({7, 40}, {77: merged, 13: merged})
	logs: list[str] = []
	found = act.fetch_delivered(transport, HOST, list(range(1, 101)), log=logs.append)
	assert found is not None and 7 not in found and 40 not in found
	assert set(range(51, 101)) <= set(found) and found[77][0]["pr"] == 90 and found[13][0]["pr"] == 90
	assert len(transport.graphql_queries) <= act.DELIVERED_QUERY_MAX_READS
	assert any(line.startswith("ISSUE_PR_AUDIT_ACT op=delivered_check refs=100 ") and line.endswith("outcome=ok") for line in logs)


def test_delivered_check_unknown_failures_stay_within_read_budget() -> None:
	transport = FakeTransport()
	transport.graphql_payload = ApiError("gh_api_failed status=unknown")
	logs: list[str] = []
	assert act.fetch_delivered(transport, HOST, list(range(1, 51)), log=logs.append) is None
	assert len(transport.graphql_queries) == act.DELIVERED_QUERY_MAX_READS
	assert f"ISSUE_PR_AUDIT_ACT op=delivered_check refs=50 queries={act.DELIVERED_QUERY_MAX_READS} outcome=failed" in logs


def test_delivered_check_stops_splitting_after_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
	"""Review fix: a slow (hung) first read is not followed by split reads."""
	monkeypatch.setattr(act, "DELIVERED_QUERY_MAX_SECONDS", -1)
	transport = FakeTransport()
	transport.graphql_payload = ApiError("gh_api_failed status=unknown")
	logs: list[str] = []
	assert act.fetch_delivered(transport, HOST, list(range(1, 51)), log=logs.append) is None
	assert len(transport.graphql_queries) == 1
	assert "ISSUE_PR_AUDIT_ACT op=delivered_check refs=50 queries=1 outcome=failed" in logs


# --- #12799: plans of old reports expire instead of being filed ------------------------


AGE_TODAY = "analysis/issue-pr-audit-2026-12-31.md"


def test_plan_from_report_older_than_limit_is_expired(tmp_path: Path) -> None:
	# #12677: report 2026-12-18, run 2026-12-31 (13 days).
	sources = _sources(tmp_path, {"issue-pr-audit-2026-12-18.md": _windowed_report(["Stale plan"], EVIDENCE_77, "2026-12-18T06:00:00Z")})
	transport = FakeTransport()
	logs: list[str] = []
	result = _file(transport, sources, logs=logs, today_name=AGE_TODAY, max_report_age_days=7)
	entry = result["issues"]["issue-pr-audit-2026-12-18.md|AUD-001"]
	assert entry["outcome"] == "expired" and entry["number"] is None and entry["url"] == ""
	assert transport.created == [] and transport.calls == [] and transport.graphql_queries == []
	assert result["complete_reports"] == ["issue-pr-audit-2026-12-18.md"]
	assert result["counts"]["expired"] == 1 and result["counts"]["filed"] == 0
	assert any("op=file_issue report=issue-pr-audit-2026-12-18.md aud=AUD-001" in line and line.endswith("outcome=expired") for line in logs)
	assert logs[-1].endswith("failed=0 delivered=0 expired=1")


def test_report_age_boundary_and_recent_plan_is_filed(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {
		"issue-pr-audit-2026-12-28.md": _report(["Three days"]),
		"issue-pr-audit-2026-12-24.md": _report(["Seven days"]),
		"issue-pr-audit-2026-12-23.md": _report(["Eight days"]),
	})
	transport = FakeTransport()
	result = _file(transport, sources, today_name=AGE_TODAY, max_report_age_days=7)
	outcomes = {key: value["outcome"] for key, value in result["issues"].items()}
	assert outcomes == {
		"issue-pr-audit-2026-12-28.md|AUD-001": "filed",
		"issue-pr-audit-2026-12-24.md|AUD-001": "filed",
		"issue-pr-audit-2026-12-23.md|AUD-001": "expired",
	}
	assert [payload["title"] for payload in transport.created] == ["Audit fix: Three days", "Audit fix: Seven days"]


def test_report_age_limit_zero_files_old_plan(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {"issue-pr-audit-2026-12-18.md": _report(["Stale plan"])})
	transport = FakeTransport()
	result = _file(transport, sources, today_name=AGE_TODAY, max_report_age_days=0)
	assert result["issues"]["issue-pr-audit-2026-12-18.md|AUD-001"]["outcome"] == "filed"
	assert len(transport.created) == 1


def test_report_age_check_off_without_a_run_report_name(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {"issue-pr-audit-2026-11-18.md": _report(["Old plan"])})
	for today_name in ("", "analysis/not-a-report.md"):
		transport = FakeTransport()
		result = _file(transport, sources, today_name=today_name, max_report_age_days=7)
		assert result["issues"]["issue-pr-audit-2026-11-18.md|AUD-001"]["outcome"] == "filed", today_name
	assert act._report_age_cutoff("", 7) == ""
	assert act._report_age_cutoff(AGE_TODAY, 0) == ""
	assert act._report_age_cutoff(AGE_TODAY, 7) == "2026-12-24"


def test_expired_plan_leaves_room_for_a_fresh_plan(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {
		"issue-pr-audit-2026-12-30.md": _report(["Fresh plan"]),
		"issue-pr-audit-2026-12-01.md": _report(["Old plan"]),
	})
	transport = FakeTransport()
	result = _file(transport, sources, cap=1, today_name=AGE_TODAY, max_report_age_days=7)
	assert result["issues"]["issue-pr-audit-2026-12-30.md|AUD-001"]["outcome"] == "filed"
	assert result["issues"]["issue-pr-audit-2026-12-01.md|AUD-001"]["outcome"] == "expired"
	assert result["counts"]["capped"] == 0
	assert set(result["complete_reports"]) == {"issue-pr-audit-2026-12-30.md", "issue-pr-audit-2026-12-01.md"}


def test_old_plan_with_a_marker_stays_exists(tmp_path: Path) -> None:
	sources = _sources(tmp_path, {"issue-pr-audit-2026-12-01.md": _report(["Already filed"])})
	markers = {act.plan_fp({"title": "Already filed"}): {"number": 5, "url": "u5"}}
	result = _file(FakeTransport(), sources, digest={"audit_fix_listing_ok": True, "audit_fix_markers": markers}, today_name=AGE_TODAY, max_report_age_days=7)
	entry = result["issues"]["issue-pr-audit-2026-12-01.md|AUD-001"]
	assert entry["outcome"] == "exists" and entry["number"] == 5


def test_max_report_age_env_range() -> None:
	name = "ISSUE_PR_AUDIT_ACT_MAX_REPORT_AGE_DAYS"
	assert act.MAX_REPORT_AGE_DAYS_DEFAULT == 7
	assert ipa._env_int({}, name, act.MAX_REPORT_AGE_DAYS_DEFAULT, 0, act.MAX_REPORT_AGE_DAYS_HIGH) == 7
	for raw, expected in (("", 7), ("abc", 7), ("-1", 7), ("366", 7), ("0", 0), ("30", 30), ("365", 365)):
		assert ipa._env_int({name: raw}, name, act.MAX_REPORT_AGE_DAYS_DEFAULT, 0, act.MAX_REPORT_AGE_DAYS_HIGH) == expected, raw


def test_cli_report_age_default_expires_old_plans(tmp_path: Path) -> None:
	checkout, work = _cli_setup(tmp_path)
	env = _fake_env(tmp_path)
	proc = _cli(env, checkout, work, today_report="analysis/issue-pr-audit-2026-12-12.md")
	assert proc.returncode == 0, proc.stderr
	assert "ISSUE_PR_AUDIT_ACT op=file_issues filed=0 exists=0 tracked=0 capped=0 failed=0 delivered=0 expired=12" in proc.stdout, proc.stdout
	result = json.loads((work / "act-issues.json").read_text(encoding="utf-8"))
	assert all(entry["outcome"] == "expired" for entry in result["issues"].values())
	assert set(result["complete_reports"]) == {"issue-pr-audit-2026-11-29.md", "issue-pr-audit-2026-11-30.md"}
	assert not any(call[:3] == ["api", "-X", "POST"] for call in _calls(tmp_path))
	# An invalid value falls back to the 7-day default; 0 turns the check off.
	proc = _cli(_fake_env(tmp_path, ISSUE_PR_AUDIT_ACT_MAX_REPORT_AGE_DAYS="abc"), checkout, work, today_report="analysis/issue-pr-audit-2026-12-12.md")
	assert "expired=12" in proc.stdout
	proc = _cli(_fake_env(tmp_path, ISSUE_PR_AUDIT_ACT_MAX_REPORT_AGE_DAYS="0", ISSUE_PR_AUDIT_ACT_MAX_OPEN="0"), checkout, work, today_report="analysis/issue-pr-audit-2026-12-12.md")
	assert "filed=10 " in proc.stdout and "expired=0" in proc.stdout
