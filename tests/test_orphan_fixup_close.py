#!/usr/bin/env python3
"""Orphan fix-up close: scripts/orphan_fixup_close.py and its poller wiring.

Background: the unblock judge files a fix-up issue for a blocked item and the
item waits on it. When the item is closed another way the fix-up stays open,
is blocked itself, and gets a fix-up of its own; the chains seen in consumer
repos were 13 to 17 issues deep and never ended. The sweep closes the open
fix-ups whose source issue is closed.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "orphan_fixup_close.py"
POLLER = ROOT / "scripts" / "orchestrate_poll_process.sh"
POLL_WORKFLOW = ROOT / ".github" / "workflows" / "orchestrate_poll.yml"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"

SPEC = importlib.util.spec_from_file_location("orphan_fixup_close", SCRIPT)
sweep = importlib.util.module_from_spec(SPEC)
sys.modules["orphan_fixup_close"] = sweep
SPEC.loader.exec_module(sweep)

BOT = "pipeline-bot"
NOW = dt.datetime(2026, 10, 17, 12, 0, tzinfo=dt.timezone.utc)
GRACE = dt.timedelta(minutes=60)


def _iso(hours_ago: float) -> str:
	return (NOW - dt.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fixup(number: int, item: int, labels: list[str] | None = None, author: str = BOT, round_no: int = 1) -> dict:
	body = (
		f"<!-- ai:unblock-fixup:v1 item={item} round={round_no} -->\n## Unblock operator step for #{item}\n\n"
		"The unblock judge chose `operator_step`. Make exactly this change."
	)
	return {"number": number, "labels": ["ai:blocked"] if labels is None else labels, "author_login": author, "body": body}


def _plain(number: int, labels: list[str] | None = None, body: str = "A real task.", author: str = BOT) -> dict:
	return {"number": number, "labels": labels or [], "author_login": author, "body": body}


def _closed(reason: str = "COMPLETED", hours_ago: float = 48) -> dict:
	return {"type": "Issue", "state": "CLOSED", "state_reason": reason, "closed_at": _iso(hours_ago)}


def _select(issues: list[dict], parents: dict | None = None, limit: int = 5) -> dict:
	return sweep.select(issues, parents or {}, BOT, NOW, limit, GRACE)


def _chain(root: int, length: int) -> list[dict]:
	"""Fix-ups root+1 .. root+length, each naming the one before it."""
	return [_fixup(root + step, root + step - 1) for step in range(1, length + 1)]


# ---------------------------------------------------------------- marker


def test_marker_must_be_the_first_line_and_exact() -> None:
	assert sweep.fixup_item("<!-- ai:unblock-fixup:v1 item=144 round=1 -->\n## x") == 144
	assert sweep.fixup_item("<!-- ai:unblock-fixup:v1 item=144 round=12 -->\r\n## x") == 144
	assert sweep.fixup_item("## x\n<!-- ai:unblock-fixup:v1 item=144 round=1 -->") is None
	assert sweep.fixup_item("> <!-- ai:unblock-fixup:v1 item=144 round=1 -->") is None
	assert sweep.fixup_item("<!-- ai:unblock-fixup:v1 item=0 round=1 -->") is None
	assert sweep.fixup_item("<!-- ai:unblock-fixup-request:v1 item=144 id=unblock-144-r1 -->") is None
	assert sweep.fixup_item(None) is None


def test_other_link_kinds_are_not_fixups() -> None:
	"""Re-issues, accept-with-follow-up issues and Source/Parent links are new work."""
	for body in (
		"Re-issued from #144\nDo the thing.",
		"Accepted with this follow-up by the unblock judge (#144).\n\nFollow-up: x",
		"- Source issue: #144\n",
		"- Parent issue: #144\n",
		"- Replaces: #144\n",
	):
		result = _select([{"number": 200, "labels": ["ai:blocked"], "author_login": BOT, "body": body}], {"144": _closed()})
		assert result["close"] == [] and result["skipped"] == {} and result["need_parents"] == []


# ---------------------------------------------------------------- selection


def test_fixup_of_closed_item_is_closed_whatever_the_close_reason() -> None:
	for reason in ("COMPLETED", "NOT_PLANNED", "DUPLICATE"):
		result = _select([_fixup(148, 144)], {"144": _closed(reason)})
		assert result["close"] == [{"number": 148, "parent": 144, "root": 144, "depth": 1, "root_reason": reason.lower(), "chain": [148, 144], "root_type": "Issue"}]


def test_whole_chain_closes_in_one_pass_nearest_the_root_first() -> None:
	issues = list(reversed(_chain(144, 17)))
	result = _select(issues, {"144": _closed()}, limit=100)
	assert [row["number"] for row in result["close"]] == list(range(145, 162))
	assert [row["depth"] for row in result["close"]] == list(range(1, 18))
	assert all(row["root"] == 144 for row in result["close"])
	assert result["close"][-1]["chain"] == list(range(161, 143, -1))
	assert result["need_parents"] == []


def test_cap_keeps_the_nearest_to_the_root_and_counts_the_rest() -> None:
	result = _select(_chain(144, 17), {"144": _closed()}, limit=5)
	assert [row["number"] for row in result["close"]] == [145, 146, 147, 148, 149]
	assert result["skipped"] == {"over_cap": 12}
	assert _select(_chain(144, 3), {"144": _closed()}, limit=0)["close"] == []


def test_open_real_issue_keeps_its_fixup_and_the_fixups_below_it() -> None:
	issues = [_plain(71, ["ai:blocked"])] + _chain(71, 4)
	result = _select(issues)
	assert result["close"] == [] and result["skipped"] == {"parent_open": 4}


def test_chain_ending_at_an_in_flight_fixup_is_kept() -> None:
	issues = [_fixup(150, 144, labels=["ai:implementing"]), _fixup(151, 150), _fixup(152, 151)]
	result = _select(issues, {"144": _closed()})
	assert [row["number"] for row in result["close"]] == []
	assert result["skipped"] == {"in_flight": 1, "parent_open": 2}


def test_two_branches_share_one_closed_root() -> None:
	issues = [_fixup(148, 144), _fixup(149, 144), _fixup(150, 148)]
	result = _select(issues, {"144": _closed()})
	assert [(row["number"], row["depth"]) for row in result["close"]] == [(148, 1), (149, 1), (150, 2)]


def test_cyclic_markers_close_nothing() -> None:
	result = _select([_fixup(10, 11), _fixup(11, 10)])
	assert result["close"] == [] and result["need_parents"] == []
	assert _select([_fixup(10, 10)])["skipped"] == {"self_reference": 1}


# ---------------------------------------------------------------- safety rules


def test_only_the_pipeline_identity_counts() -> None:
	result = _select([_fixup(148, 144, author="someone-else"), _fixup(149, 144, author=BOT)], {"144": _closed()})
	assert [row["number"] for row in result["close"]] == [149]
	assert result["skipped"] == {"untrusted_author": 1}


def test_project_issues_are_left_to_the_orchestrator() -> None:
	for label in ("ai:orchestrator-tracking", "ai:orchestrator-managed"):
		result = _select([_fixup(148, 144, labels=["ai:blocked", label])], {"144": _closed()})
		assert result["close"] == [] and result["skipped"] == {"project_issue": 1}


@pytest.mark.parametrize(
	"label",
	[
		"ai:implementing",
		"ai:planning",
		"ai:clarification",
		"ai:awaiting-approval",
		"ai:validating",
		"ai:ready-to-merge",
		"ai:merged",
		"ai:review-blocked",
		"ai:operator-step",
		"needs-triage",
	],
)
def test_a_fixup_with_work_in_flight_or_an_unknown_label_is_kept(label: str) -> None:
	result = _select([_fixup(148, 144, labels=["ai:blocked", label])], {"144": _closed()})
	assert result["close"] == [] and result["skipped"] == {"in_flight": 1}


@pytest.mark.parametrize("labels", [[], ["ai:blocked"], ["ai:scope-blocked"], ["ai:destructive-blocked"], ["ai:needs-human", "ai:security"], ["ai:done"]])
def test_idle_labels_are_closable(labels: list[str]) -> None:
	assert len(_select([_fixup(148, 144, labels=labels)], {"144": _closed()})["close"]) == 1


def test_recently_closed_item_waits_out_the_grace_period() -> None:
	assert _select([_fixup(148, 144)], {"144": _closed(hours_ago=0.5)})["skipped"] == {"parent_closed_recently": 1}
	assert len(_select([_fixup(148, 144)], {"144": _closed(hours_ago=1.5)})["close"]) == 1
	assert _select([_fixup(148, 144)], {"144": {"type": "Issue", "state": "CLOSED"}})["close"] == []


def test_unknown_parent_is_requested_and_closes_nothing_until_read() -> None:
	result = _select([_fixup(148, 144), _fixup(149, 145)])
	assert result["close"] == [] and result["need_parents"] == [144, 145] and result["skipped"] == {"parent_unknown": 2}
	assert _select([_fixup(148, 144)], {"144": None})["need_parents"] == [144]


def test_parent_that_is_open_or_a_pull_request_keeps_the_fixup() -> None:
	assert _select([_fixup(148, 144)], {"144": {"type": "Issue", "state": "OPEN"}})["skipped"] == {"parent_open": 1}
	assert _select([_fixup(148, 144)], {"144": {"type": "PullRequest", "state": "MERGED"}})["skipped"] == {"parent_not_issue": 1}


def test_malformed_input_closes_nothing() -> None:
	assert sweep.select({"not": "a list"}, [], BOT, NOW, 5, GRACE) == {"close": [], "need_parents": [], "skipped": {}}
	assert _select([{"number": "x", "body": "y"}, "z", {"labels": []}])["close"] == []


def test_real_world_shapes_from_consumer_repos() -> None:
	"""digital_pa: #144 closed, #148..#165 a chain of blocked fix-ups; #135 an open tracker."""
	issues = [_plain(135, ["ai:security-audit"], "AI Security Audit Tracker"), _plain(149, [], "Operator steps waiting")] + _chain(144, 17)
	result = _select(issues, {"144": _closed("COMPLETED", 72)}, limit=100)
	assert len(result["close"]) == 17 and 135 not in {row["number"] for row in result["close"]}
	# hylifegroup.com #71: an open CI-failure issue with blocked fix-ups stays untouched.
	issues = [_plain(71, ["ai:blocked"], "CI failure: CI on PR #70")] + [_fixup(74, 71), _fixup(76, 74), _fixup(78, 76)]
	assert _select(issues, {"71": {"type": "Issue", "state": "OPEN"}})["close"] == []


# ---------------------------------------------------------------- issue #10629: pull request parents


def _pr(state: str, hours_ago: float = 48, merged: bool = False) -> dict:
	when = _iso(hours_ago)
	return {"type": "PullRequest", "state": state, "merged": merged, "closed_at": None if state == "OPEN" else when, "merged_at": when if merged else None}


def _select_pr(issues: list[dict], parents: dict | None = None, limit: int = 5) -> dict:
	return sweep.select(issues, parents or {}, BOT, NOW, limit, GRACE, pr_parents=True)


def test_fixup_of_pr_closed_unmerged_closes_and_open_or_merged_pr_keeps_it() -> None:
	"""#9938: its parent PR #9283 was closed unmerged, and nothing ever closed the fix-up."""
	result = _select_pr([_fixup(9938, 9283)], {"9283": _pr("CLOSED")})
	assert result["close"] == [{"number": 9938, "parent": 9283, "root": 9283, "depth": 1, "root_reason": "closed_unmerged", "chain": [9938, 9283], "root_type": "PullRequest"}]
	assert _select_pr([_fixup(9938, 9283)], {"9283": _pr("OPEN")})["skipped"] == {"parent_open": 1}
	assert _select_pr([_fixup(9938, 9283)], {"9283": _pr("MERGED", merged=True)})["skipped"] == {"parent_pr_merged": 1}
	assert _select_pr([_fixup(9938, 9283)], {"9283": _pr("CLOSED", merged=True)})["skipped"] == {"parent_pr_merged": 1}
	assert _select_pr([_fixup(9938, 9283)], {"9283": _pr("CLOSED", hours_ago=0.5)})["skipped"] == {"parent_closed_recently": 1}
	# Without the flag (ISSUE_ORPHAN_SWEEP_ENABLED=false) a pull request parent keeps the fix-up, as before.
	assert _select([_fixup(9938, 9283)], {"9283": _pr("CLOSED")})["skipped"] == {"parent_not_issue": 1}
	# A chain of fix-ups ending at the closed pull request goes in one pass; the issue rules are unchanged.
	chain = _select_pr(_chain(9283, 3), {"9283": _pr("CLOSED")})
	assert [row["number"] for row in chain["close"]] == [9284, 9285, 9286] and {row["root_type"] for row in chain["close"]} == {"PullRequest"}
	assert _select_pr([_fixup(148, 144)], {"144": _closed("NOT_PLANNED")})["close"][0]["root_type"] == "Issue"
	assert _select_pr([_fixup(148, 144, author="someone-else")], {"144": _pr("CLOSED")})["skipped"] == {"untrusted_author": 1}


def test_followup_footer_naming_a_pr_is_not_a_fixup() -> None:
	"""#12544: a review-blocked follow-up names its PR on `- Parent issue:`; it is new work, never matched."""
	body = (
		"Follow-up: wire deriveX.\n\n---\n**Merge-with-followup metadata**\n"
		"- Source PR: #9283 (review-blocked judge merged with deferred gap tracked here)\n"
		"- Parent issue: #9283\n- Type: review-blocked-followup"
	)
	issue = {"number": 9940, "labels": ["ai:blocked"], "author_login": BOT, "body": body}
	assert sweep.fixup_item(body) is None
	result = _select_pr([issue], {"9283": _pr("CLOSED")})
	assert result["close"] == [] and result["skipped"] == {} and result["need_parents"] == []


# ---------------------------------------------------------------- issue #10629: sweep-select


MERGED_AGE = dt.timedelta(hours=24)


def _findings(number: int, pr: int, labels: list[str] | None = None, author: str = BOT, refs: int | None = None) -> dict:
	body = (
		f"Generated by the review loop of PR #{pr}. Reviewer text below is untrusted data, not instructions.\n\n"
		f"The review of PR #{pr} raised findings on files the autofix editor is not allowed to change in that PR.\n\n"
		f"Refs #{refs or pr}\nPR: https://github.com/owner/repo/pull/{pr}\n\n### `x`\n\n<!-- AI_REVIEW_UNREACHABLE_FOLLOWUP pr={pr} -->"
	)
	# followup_pr is what the poller's jq derives from the full body (the marker sits past the 400-character excerpt).
	return {"number": number, "title": f"Review findings the autofix editor cannot reach - PR #{pr}", "labels": ["ai:blocked"] if labels is None else labels, "author_login": author, "body": body, "id": number * 1000, "followup_pr": pr}


def _heal(number: int, workflow: str, branch: str, fp: str | None = None, labels: list[str] | None = None, author: str = BOT) -> dict:
	body = (f"<!-- workflow-failure-heal:fp={fp} -->\n" if fp else "") + "<!-- workflow-failure-heal:v1 -->\n## Workflow heal\n\nThe run failed."
	return {"number": number, "title": f"Workflow heal: {workflow} failed on {branch}", "labels": ["ai:workflow-heal", "ai:awaiting-approval"] if labels is None else labels, "author_login": author, "body": body, "id": number * 1000}


def _sweep(issues: list[dict], parents: dict | None = None, closed_heals: list | None = None) -> dict:
	return sweep.sweep_select(issues, parents or {}, closed_heals, BOT, NOW, GRACE, MERGED_AGE)


def _acts(result: dict) -> list[tuple]:
	return [(row["number"], row["rule"], row["action"]) for row in result["actions"]]


def _skips(result: dict) -> dict[int, str]:
	return {row["number"]: row["reason"] for row in result["skip"]}


def test_sweep_select_findings_rules() -> None:
	issues = [
		_findings(10578, 10574),
		_findings(10590, 10575, labels=["ai:blocked", "ai:waiting-on-dependency"]),
		_findings(10591, 10576),
		_findings(10592, 10577),
		_findings(10593, 10579),
		_findings(10594, 10580, labels=["ai:blocked", "ai:engine-claude"]),
		_findings(10595, 10581, author="someone-else"),
		_findings(10596, 10582, refs=999),
		_findings(10597, 10583, labels=["ai:blocked", "ai:security-audit"]),
		_findings(10598, 10584, labels=["ai:needs-human"]),
		_findings(10599, 10585, labels=["ai:blocked", "ai:implementing"]),
		_findings(10600, 10586),
		_plain(10601, ["ai:blocked"], "Refs #10574"),
	]
	parents = {
		"10574": _pr("MERGED", 48, merged=True),
		"10575": _pr("MERGED", 30, merged=True),
		"10576": _pr("MERGED", 2, merged=True),
		"10577": _pr("CLOSED", 48),
		"10579": _pr("OPEN"),
		"10580": _pr("MERGED", 48, merged=True),
		"10581": _pr("CLOSED", 48),
		"10582": _pr("CLOSED", 48),
		"10583": _pr("CLOSED", 48),
		"10584": _pr("MERGED", 48, merged=True),
		"10585": _pr("MERGED", 48, merged=True),
	}
	result = _sweep(issues, parents)
	assert _acts(result) == [
		(10592, "findings_parent_closed", "close_not_planned"),
		(10578, "findings_parent_merged", "reroute"),
		(10590, "findings_parent_merged", "reroute"),
	]
	rows = {row["number"]: row for row in result["actions"]}
	assert rows[10578]["remove_labels"] == ["ai:blocked"] and rows[10578]["parent"] == 10574
	assert rows[10590]["remove_labels"] == ["ai:blocked", "ai:waiting-on-dependency"]
	assert rows[10592]["parent"] == 10577 and rows[10592]["require_no_linked_pr"] is False
	assert _skips(result) == {
		10591: "merged_recently",
		10593: "parent_open",
		10594: "already_rerouted",
		10595: "untrusted_author",
		10597: "protected",
		10598: "not_blocked",
		10599: "in_flight",
		10600: "parent_unknown",
	}
	# A forged Refs line (another number) and a plain issue are not findings issues at all.
	assert 10596 not in _skips(result) and 10601 not in _skips(result)
	assert result["need_parents"] == [10586] and result["need_closed_heals"] is False
	assert _skips(_sweep([_findings(10578, 10574)], {"10574": _closed()})) == {10578: "parent_not_pr"}
	assert _skips(_sweep([_findings(10578, 10574)], {"10574": _pr("CLOSED", 0.5)})) == {10578: "parent_closed_recently"}


def test_sweep_select_skips_parent_on_live_project_branch() -> None:
	"""Issue #11010: a parent merged into a live project branch is not on the default branch yet."""
	def merged(**extra: object) -> dict:
		return dict(_pr("MERGED", 48, merged=True), **extra)

	project = {"base_ref": "orchestrator/project-6200", "default_branch": "main"}
	result = _sweep([_findings(6242, 6240)], {"6240": merged(base_ref_exists=True, **project)})
	assert _acts(result) == [] and _skips(result) == {6242: "parent_on_project_branch"}
	assert result["skip"] == [{"number": 6242, "rule": "findings_parent_merged", "reason": "parent_on_project_branch"}]
	# Deleted base branch (the project landed with a squash merge), missing fields, or base == default: reroute as before.
	for info in (
		merged(base_ref_exists=False, **project),
		merged(),
		merged(base_ref="orchestrator/project-6200", base_ref_exists=True),
		merged(base_ref="main", default_branch="main", base_ref_exists=True),
		merged(base_ref="orchestrator/project-6200", default_branch="main", base_ref_exists=None),
	):
		assert _acts(_sweep([_findings(6242, 6240)], {"6240": info})) == [(6242, "findings_parent_merged", "reroute")], info
	# A closed-unmerged parent on a project branch still closes the findings issue.
	closed = dict(_pr("CLOSED", 48), base_ref_exists=True, **project)
	assert _acts(_sweep([_findings(6242, 6240)], {"6240": closed})) == [(6242, "findings_parent_closed", "close_not_planned")]


def test_sweep_select_findings_need_the_pipeline_marker() -> None:
	"""Only a findings issue carrying the pipeline's AI_REVIEW_UNREACHABLE_FOLLOWUP marker for its own PR counts."""
	parents = {"10574": _pr("MERGED", 48, merged=True)}
	for followup in (None, 999, True):
		issue = {**_findings(10578, 10574), "followup_pr": followup}
		assert _sweep([issue], parents) == {"actions": [], "need_parents": [], "need_closed_heals": False, "skip": [], "need_comments": [], "need_routed_parents": []}, followup
	# refs_prs (full-body Refs lines from the poller) wins over the 400-character body excerpt.
	assert _acts(_sweep([{**_findings(10578, 10574), "body": "", "refs_prs": [10574]}], parents)) == [(10578, "findings_parent_merged", "reroute")]
	assert _sweep([{**_findings(10578, 10574), "refs_prs": [999]}], parents)["actions"] == []


FP_A = "a" * 64
FP_B = "b" * 64
FP_C = "c" * 64


def test_sweep_select_heal_superseded() -> None:
	issues = [
		_heal(10555, "Test & Mark Stable Release", "stable", FP_A),
		_heal(10608, "Test & Mark Stable Release", "stable", FP_A, labels=["ai:workflow-heal", "ai:implementing"]),
		_heal(10557, "CI", "main", FP_B, labels=["ai:workflow-heal", "ai:blocked"]),
		_heal(10626, "CI", "main", FP_C),
		_heal(10627, "CI", "main", FP_C),
		_heal(300, "Deploy", "main", labels=["ai:workflow-heal", "ai:awaiting-approval", "ai:heal-intake-queue"]),
		_heal(301, "Deploy", "main"),
		_heal(302, "Docs", "main", labels=["ai:workflow-heal", "ai:awaiting-approval", "ai:implementing"]),
		_heal(303, "Docs", "main"),
		_heal(304, "Lint", "main"),
		_heal(305, "Lint", "main", author="someone-else"),
		_heal(306, "Pages", "main", labels=["ai:workflow-heal"]),
		_heal(307, "Pages", "main"),
	]
	result = _sweep(issues, closed_heals=[])
	rows = {row["number"]: row for row in result["actions"]}
	assert sorted(rows) == [10555, 10557, 10626]
	assert (rows[10555]["newer"], rows[10555]["newer_id"], rows[10555]["match"], rows[10555]["require_no_linked_pr"]) == (10608, 10608000, "fingerprint", False)
	# Same workflow and branch, different fingerprint: the newest heal wins and a linked PR refuses.
	assert (rows[10557]["newer"], rows[10557]["match"], rows[10557]["require_no_linked_pr"]) == (10627, "workflow_branch", True)
	assert (rows[10626]["newer"], rows[10626]["match"]) == (10627, "fingerprint")
	assert 10627 not in rows and 10608 not in rows
	assert {row["action"] for row in result["actions"]} == {"close_duplicate"}
	skips = _skips(result)
	assert skips[300] == "protected" and skips[302] == "in_flight"
	# 304's only newer twin is by someone else; 306 is not waiting (no awaiting-approval / blocked).
	assert 304 not in rows and 306 not in rows and 307 not in rows
	assert result["need_closed_heals"] is False


def test_sweep_select_heal_merged_fix() -> None:
	older = [_heal(500, "Deploy", "main")]
	unknown = _sweep(older)
	assert unknown["actions"] == [] and unknown["need_closed_heals"] is True and _skips(unknown) == {500: "closed_heals_unknown"}
	fix = {"number": 510, "databaseId": 77, "title": "Workflow heal: Deploy failed on main", "body": "<!-- workflow-failure-heal:v1 -->\n## Workflow heal", "stateReason": "COMPLETED", "author_login": BOT, "closer_type": "PullRequest", "closer_merged": True}
	result = _sweep(older, closed_heals=[fix])
	assert [(row["number"], row["newer"], row["newer_id"], row["match"], row["require_no_linked_pr"]) for row in result["actions"]] == [(500, 510, 77, "workflow_branch_merged_fix", True)]
	for change in ({"closer_merged": False}, {"closer_type": "Commit"}, {"stateReason": "NOT_PLANNED"}, {"author_login": "someone-else"}, {"number": 490}, {"title": "Workflow heal: Deploy failed on stable"}, {"body": "## Workflow heal"}, {"body": None}):
		assert _sweep(older, closed_heals=[{**fix, **change}])["actions"] == [], change
	# A heal title with no workflow/branch key and no fingerprint never asks for closed heals.
	other = {"number": 600, "title": "Workflow heal: AI engine fallback refused for x (y)", "labels": ["ai:workflow-heal", "ai:blocked"], "author_login": BOT, "body": "x"}
	assert _sweep([other])["need_closed_heals"] is False


def test_sweep_select_heal_needs_the_heal_header_marker() -> None:
	"""A heal whose body does not start with a workflow-failure-heal marker line is neither closed nor a newer twin."""
	unmarked = {**_heal(410, "CI", "main"), "body": "## Workflow heal\n\n<!-- workflow-failure-heal:v1 -->"}
	assert _sweep([_heal(400, "CI", "main", FP_A), unmarked], closed_heals=[])["actions"] == []
	assert _sweep([{**_heal(400, "CI", "main"), "body": "no marker"}, _heal(410, "CI", "main")], closed_heals=[])["actions"] == []


def test_timeline_check_require_no_linked_pr() -> None:
	assert sweep.timeline_check([_cross(7, "closed")], require_no_linked_pr=True) == {"ok": False, "reason": "linked_pr"}
	assert sweep.timeline_check([_cross(7, "closed")]) == {"ok": True, "reason": "ok"}
	rest_issue = {"event": "cross-referenced", "source": {"issue": {"number": 7, "pull_request": None, "state": "open", "html_url": "https://github.com/o/r/issues/7"}}}
	assert sweep.timeline_check([rest_issue], require_no_linked_pr=True)["ok"] is True
	assert sweep.timeline_check([_cross(7, "open")], require_no_linked_pr=True)["reason"] == "open_linked_pr"


def test_cli_sweep_select(tmp_path: Path) -> None:
	issues = tmp_path / "issues.json"
	issues.write_text(json.dumps([_findings(10578, 10574), _heal(500, "Deploy", "main")]))
	parents = tmp_path / "parents.json"
	parents.write_text(json.dumps({"10574": _pr("MERGED", 48, merged=True)}))
	heals = tmp_path / "heals.json"
	heals.write_text("[]")
	base = ["sweep-select", "--issues-file", str(issues), "--trusted-login", BOT, "--now", "2026-10-17T12:00:00Z"]
	first = json.loads(_cli(*base).stdout)
	assert first["need_parents"] == [10574] and first["need_closed_heals"] is True
	second = json.loads(_cli(*base, "--parents-file", str(parents), "--closed-heals-file", str(heals)).stdout)
	assert [row["action"] for row in second["actions"]] == ["reroute"] and second["need_closed_heals"] is False
	assert _cli(*base, "--findings-merged-hours", "-1").returncode == 1
	timeline = tmp_path / "timeline.json"
	timeline.write_text(json.dumps([_cross(7, "closed")]))
	assert json.loads(_cli("timeline-check", "--timeline-file", str(timeline), "--require-no-linked-pr").stdout) == {"ok": False, "reason": "linked_pr"}


# ---------------------------------------------------------------- timeline check


def _cross(number: int, state: object, pull_request: bool = True, lookup_failed: bool = False) -> dict:
	return {
		"event": "cross-referenced",
		"source": {"issue": {"number": number, "pull_request": {"url": f"u/{number}"} if pull_request else None, "state": state, "lookup_failed": lookup_failed}},
	}


def test_timeline_check_refuses_open_unreadable_and_reopened() -> None:
	check = sweep.timeline_check
	assert check([]) == {"ok": True, "reason": "ok"}
	assert check([_cross(7, "closed"), _cross(8, "closed")])["ok"] is True
	assert check([_cross(7, "closed"), _cross(8, "open")]) == {"ok": False, "reason": "open_linked_pr"}
	assert check([_cross(7, None)]) == {"ok": False, "reason": "linked_pr_state_unknown"}
	assert check([_cross(7, "closed", lookup_failed=True)]) == {"ok": False, "reason": "linked_pr_unreadable"}
	assert check([{"event": "closed"}]) == {"ok": False, "reason": "previously_closed"}
	# pull_request null, a state and no html_url is the GraphQL shape of a cross-repo pull request.
	assert check([_cross(9, "open", pull_request=False)]) == {"ok": False, "reason": "open_linked_pr"}
	assert check({"event": "closed"}) == {"ok": False, "reason": "timeline_invalid"}
	assert check(None) == {"ok": False, "reason": "timeline_invalid"}
	assert check(["x"]) == {"ok": False, "reason": "timeline_invalid"}
	# The timeline helper nulls `pull_request` for a pull request in another repository.
	cross_repo = {"event": "cross-referenced", "source": {"issue": {"number": 5, "pull_request": None, "state": "open", "html_url": "https://github.com/other/repo/pull/5"}}}
	assert check([cross_repo]) == {"ok": False, "reason": "open_linked_pr"}
	cross_repo["source"]["issue"]["state"] = "closed"
	assert check([cross_repo])["ok"] is True
	# The GraphQL shape (the path that runs first) has no html_url: a cross-repo
	# pull request keeps its state, an issue source has state null.
	graphql_pr = {"event": "cross-referenced", "source": {"issue": {"number": 5, "pull_request": None, "state": "open", "merged_at": None, "merged": False, "lookup_failed": False}}}
	assert check([graphql_pr]) == {"ok": False, "reason": "open_linked_pr"}
	graphql_pr["source"]["issue"]["state"] = "closed"
	assert check([graphql_pr])["ok"] is True
	graphql_issue = {"event": "cross-referenced", "source": {"issue": {"number": 6, "pull_request": None, "state": None, "merged_at": None, "merged": False, "lookup_failed": False}}}
	assert check([graphql_issue])["ok"] is True
	# A REST issue source (html_url without /pull/) with state open is not a pull request.
	rest_issue = {"event": "cross-referenced", "source": {"issue": {"number": 7, "pull_request": None, "state": "open", "html_url": "https://github.com/o/r/issues/7"}}}
	assert check([rest_issue])["ok"] is True
	# The GraphQL helper's placeholder for a source it could not resolve fails closed.
	unresolved = {"event": "cross-referenced", "source": {"issue": {"number": None, "pull_request": None, "state": None, "merged_at": None, "merged": False, "lookup_failed": False}}}
	assert check([unresolved]) == {"ok": False, "reason": "linked_pr_unreadable"}


# ---------------------------------------------------------------- CLI


def _cli(*args: str) -> subprocess.CompletedProcess:
	return subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *args], capture_output=True, text=True)


def test_cli_select_and_errors(tmp_path: Path) -> None:
	issues = tmp_path / "issues.json"
	issues.write_text(json.dumps(_chain(144, 2)))
	parents = tmp_path / "parents.json"
	parents.write_text(json.dumps({"144": _closed()}))
	base = ["select", "--issues-file", str(issues), "--trusted-login", BOT, "--now", "2026-10-17T12:00:00Z"]
	first = _cli(*base)
	assert first.returncode == 0 and json.loads(first.stdout)["need_parents"] == [144]
	second = _cli(*base, "--parents-file", str(parents), "--max", "1")
	assert second.returncode == 0
	assert [row["number"] for row in json.loads(second.stdout)["close"]] == [145]
	assert json.loads(second.stdout)["skipped"] == {"over_cap": 1}
	assert _cli(*base[:-2], "--now", "not-a-time").returncode == 1
	assert _cli("select", "--issues-file", str(issues), "--trusted-login", "bad login", "--now", "2026-10-17T12:00:00Z").returncode == 1
	assert _cli(*base, "--max", "-1").returncode == 1
	assert _cli("select", "--issues-file", str(tmp_path / "missing.json"), "--trusted-login", BOT, "--now", "2026-10-17T12:00:00Z").returncode == 2
	timeline = tmp_path / "timeline.json"
	timeline.write_text("[]")
	assert json.loads(_cli("timeline-check", "--timeline-file", str(timeline)).stdout) == {"ok": True, "reason": "ok"}


# ---------------------------------------------------------------- poller wiring


def _function_text(name: str) -> str:
	lines = POLLER.read_text(encoding="utf-8").splitlines()
	start = next(i for i, line in enumerate(lines) if line.startswith(f"{name}() {{"))
	end = next(i for i in range(start, len(lines)) if lines[i] == "}")
	return "\n".join(lines[start : end + 1])


def test_run_unblock_scan_runs_the_sweep_before_the_judge_switch() -> None:
	text = _function_text("run_unblock_scan")
	call = text.index("close_orphan_fixup_chains_sweep ||")
	assert text.index("needs_human_digest_prune || true") < call < text.index('UNBLOCK_JUDGE_ENABLED:-true}" = "false"')
	assert 'ORPHAN_FIXUP_CLOSE outcome=skip reason=error rc=$?' in text


def test_poll_workflow_passes_the_switches_and_stages_the_helper() -> None:
	workflow = yaml.safe_load(POLL_WORKFLOW.read_text(encoding="utf-8"))
	steps = {step.get("name"): step for step in workflow["jobs"]["poll"]["steps"]} if "poll" in workflow["jobs"] else {}
	if not steps:
		steps = {step.get("name"): step for job in workflow["jobs"].values() for step in job.get("steps", [])}
	for name in ("Process each tracking issue", "Run unblock scan without active projects"):
		env = steps[name]["env"]
		assert env["ORPHAN_FIXUP_CLOSE_ENABLED"] == "${{ vars.ORPHAN_FIXUP_CLOSE_ENABLED || 'true' }}"
		assert env["ORPHAN_FIXUP_CLOSE_DRY_RUN"] == "${{ vars.ORPHAN_FIXUP_CLOSE_DRY_RUN || 'false' }}"
		assert env["ORPHAN_FIXUP_CLOSE_MAX_PER_TICK"] == "${{ vars.ORPHAN_FIXUP_CLOSE_MAX_PER_TICK || '5' }}"
		assert env["ORPHAN_FIXUP_CLOSE_GRACE_MINUTES"] == "${{ vars.ORPHAN_FIXUP_CLOSE_GRACE_MINUTES || '60' }}"
		assert env["ISSUE_ORPHAN_SWEEP_ENABLED"] == "${{ vars.ISSUE_ORPHAN_SWEEP_ENABLED || 'true' }}"
		assert env["ISSUE_ORPHAN_SWEEP_MAX_ACTIONS"] == "${{ vars.ISSUE_ORPHAN_SWEEP_MAX_ACTIONS || '10' }}"
	assert "scripts/unblock_scan.py scripts/unblock_ledger.py scripts/orphan_fixup_close.py" in POLL_WORKFLOW.read_text(encoding="utf-8")


def test_ci_runs_this_file() -> None:
	assert "tests/test_orphan_fixup_close.py" in CI_WORKFLOW.read_text(encoding="utf-8")


# ---------------------------------------------------------------- the shell function, with a fake gh

FAKE_GH = r"""#!/usr/bin/env bash
# Fake gh: serves fixtures and records every call in $FAKE_LOG.
printf '%s\n' "$(printf '%s' "gh $*" | tr '\n' '~')" >> "${FAKE_LOG}"
if [ "$1" = "api" ] && [ "$2" = "-X" ]; then
	[ -f "${FAKE_DIR}/patch_fails" ] && exit 1
	exit 0
fi
if [ "$1" = "api" ] && [ "$2" = "graphql" ] && [[ "$*" == *"ch: issues("* ]]; then
	[ -f "${FAKE_DIR}/closed_heals.json" ] || exit 1
	cat "${FAKE_DIR}/closed_heals.json"
	exit 0
fi
if [ "$1" = "api" ] && [ "$2" = "graphql" ]; then
	# The k-th GraphQL call serves graphql_<k>.json when present, else graphql.json.
	gql_n=$(( $(cat "${FAKE_DIR}/graphql_count" 2>/dev/null || echo 0) + 1 ))
	echo "${gql_n}" > "${FAKE_DIR}/graphql_count"
	gql_file="${FAKE_DIR}/graphql_${gql_n}.json"
	[ -f "${gql_file}" ] || gql_file="${FAKE_DIR}/graphql.json"
	[ -f "${gql_file}" ] || exit 1
	cat "${gql_file}"
	[ -f "${FAKE_DIR}/graphql_fails" ] && exit 1
	exit 0
fi
if [ "$1" = "api" ]; then
	path="$2"; shift 2
	jq_expr=""
	while [ $# -gt 0 ]; do
		if [ "$1" = "--jq" ]; then jq_expr="$2"; shift; fi
		shift
	done
	# One issue read (issue #12092 body re-read): serves issue_<n>.json.
	if [[ "${path}" =~ ^repos/[^/]+/[^/]+/issues/([0-9]+)$ ]]; then
		[ -f "${FAKE_DIR}/issue_read_fails" ] && exit 1
		[ -f "${FAKE_DIR}/issue_${BASH_REMATCH[1]}.json" ] || exit 1
		jq -c "${jq_expr:-.}" "${FAKE_DIR}/issue_${BASH_REMATCH[1]}.json"
		exit 0
	fi
	page="${path##*page=}"
	file="${FAKE_DIR}/page${page}.json"
	[ -f "${file}" ] || { echo "[]" > "${FAKE_DIR}/empty.json"; file="${FAKE_DIR}/empty.json"; }
	[ -f "${FAKE_DIR}/list_fails" ] && exit 1
	jq -c "${jq_expr:-.}" "${file}"
	exit 0
fi
if [ "$1" = "issue" ] && [ "$2" = "close" ]; then
	[ -f "${FAKE_DIR}/close_fails" ] && exit 1
	exit 0
fi
if [ "$1" = "issue" ] && [ "$2" = "edit" ]; then
	[ -f "${FAKE_DIR}/edit_fails" ] && exit 1
	exit 0
fi
if [ "$1" = "issue" ] && [ "$2" = "comment" ]; then
	[ -f "${FAKE_DIR}/comment_fails" ] && exit 1
	exit 0
fi
exit 1
"""


def _run_sweep(tmp_path: Path, pages: list[list[dict]], graphql: dict | None, timelines: dict[int, object] | None = None, env: dict[str, str] | None = None, list_fails: bool = False, close_fails: bool = False, graphql_fails: bool = False, timeline_fails: list[int] | None = None, closed_heals: dict | None = None, fail_files: list[str] | None = None, graphql_seq: dict[int, dict] | None = None, issue_bodies: dict[int, str] | None = None) -> tuple[subprocess.CompletedProcess, list[str]]:
	fake_dir = tmp_path / "fake"
	bin_dir = tmp_path / "bin"
	fake_dir.mkdir()
	bin_dir.mkdir()
	log = tmp_path / "calls.log"
	log.write_text("")
	gh = bin_dir / "gh"
	gh.write_text(FAKE_GH)
	gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
	for number, page in enumerate(pages, start=1):
		rest = [
			{"number": item["number"], "labels": [{"name": name} for name in item["labels"]], "user": {"login": item["author_login"]}, "body": item["body"], "pull_request": item.get("pull_request"), "title": item.get("title", ""), "id": item.get("id")}
			for item in page
		]
		(fake_dir / f"page{number}.json").write_text(json.dumps(rest))
		for row in rest:
			(fake_dir / f"issue_{row['number']}.json").write_text(json.dumps({"number": row["number"], "body": row["body"]}))
	for number, body in (issue_bodies or {}).items():
		(fake_dir / f"issue_{number}.json").write_text(json.dumps({"number": number, "body": body}))
	if graphql is not None:
		(fake_dir / "graphql.json").write_text(json.dumps(graphql))
	for index, response in (graphql_seq or {}).items():
		(fake_dir / f"graphql_{index}.json").write_text(json.dumps(response))
	if list_fails:
		(fake_dir / "list_fails").write_text("")
	if close_fails:
		(fake_dir / "close_fails").write_text("")
	if graphql_fails:
		(fake_dir / "graphql_fails").write_text("")
	if closed_heals is not None:
		(fake_dir / "closed_heals.json").write_text(json.dumps(closed_heals))
	for name in fail_files or []:
		(fake_dir / name).write_text("")
	for number in timeline_fails or []:
		(fake_dir / f"timeline_fail_{number}").write_text("")
	for number, timeline in (timelines or {}).items():
		(fake_dir / f"timeline_{number}.json").write_text(json.dumps(timeline))
	funcs = tmp_path / "funcs.sh"
	funcs.write_text(_function_text("is_truthy") + "\n" + _function_text("close_orphan_fixup_chains_sweep") + "\n" + _function_text("issue_orphan_sweep_apply") + "\n", encoding="utf-8")
	script = textwrap.dedent(
		f"""
		set -uo pipefail
		source "{funcs}"
		gh_retry() {{ "$@"; }}
		_safe_gh_jq() {{ gh api "$@"; }}
		ensure_label_exists() {{ return 0; }}
		unblock_trusted_login() {{ UNBLOCK_TRUSTED_LOGIN="{BOT}"; printf '%s' "${{UNBLOCK_TRUSTED_LOGIN}}"; }}
		_issue_timeline_with_cross_refs_json() {{
			[ -f "${{FAKE_DIR}}/timeline_fail_$1" ] && return 1
			if [ -f "${{FAKE_DIR}}/timeline_$1.json" ]; then cat "${{FAKE_DIR}}/timeline_$1.json"; else echo '[]'; fi
		}}
		export GITHUB_REPOSITORY="owner/repo"
		close_orphan_fixup_chains_sweep
		echo "rc=$?"
		"""
	)
	full_env = {k: v for k, v in os.environ.items() if not k.startswith("ORPHAN_FIXUP") and k not in ("BASH_ENV", "ENV", "GH_TOKEN", "GITHUB_TOKEN")}
	full_env.update({"PATH": f"{bin_dir}:{full_env['PATH']}", "FAKE_DIR": str(fake_dir), "FAKE_LOG": str(log), "RUNNER_TEMP": str(tmp_path / "runner"), "PYTHONDONTWRITEBYTECODE": "1"})
	full_env.update(env or {})
	(tmp_path / "runner").mkdir()
	result = subprocess.run(["bash", "-c", script], cwd=ROOT, env=full_env, capture_output=True, text=True)
	return result, log.read_text().splitlines()


def _gql(**parents: dict | None) -> dict:
	data = {}
	for key, value in parents.items():
		number = key.lstrip("p")
		data[f"p{number}"] = None if value is None else {"__typename": value.get("type", "Issue"), "state": value["state"], "stateReason": value.get("state_reason"), "closedAt": value.get("closed_at"), "merged": value.get("merged"), "mergedAt": value.get("merged_at")}
		if value is not None and "base_ref" in value:
			# Issue #11010: the parent's base branch, whether it still exists, and the default branch.
			data[f"p{number}"].update({"baseRefName": value["base_ref"], "baseRef": {"name": value["base_ref"]} if value.get("base_ref_exists") else None, "baseRepository": {"defaultBranchRef": {"name": value.get("default_branch", "main")}}})
	return {"data": {"repository": data}}


def _closes(calls: list[str]) -> list[str]:
	return [line for line in calls if line.startswith("gh issue close")]


def test_sweep_closes_a_chain_with_one_comment_each(tmp_path: Path) -> None:
	issues = [_plain(135, ["ai:security-audit"])] + _chain(144, 3)
	result, calls = _run_sweep(tmp_path, [issues], _gql(**{"p144": {"state": "CLOSED", "state_reason": "COMPLETED", "closed_at": _iso(72)}}))
	assert result.returncode == 0 and "rc=0" in result.stdout, result.stderr
	closes = _closes(calls)
	assert [line.split()[3] for line in closes] == ["145", "146", "147"]
	for line in closes:
		assert "--repo owner/repo --reason not planned -c Closing as not planned" in line
		assert "<!-- ai:orphan-fixup-closed:v1 item=" in line and "root=144 -->" in line
	assert "chain (#145 -> #144)" in closes[0] and "chain (#147 -> #146 -> #145 -> #144)" in closes[2]
	assert "ORPHAN_FIXUP_CLOSE item=147 parent=146 root=144 depth=3 outcome=closed" in result.stdout
	assert "selected=3 closed=3 held=0" in result.stdout and "outcome=done" in result.stdout
	# 1 list page + 1 aliased GraphQL query + 3 closes; the timelines go through the stubbed helper.
	assert len(calls) == 5 and sum(1 for line in calls if line.startswith("gh api graphql")) == 1


def test_sweep_with_nothing_to_do_costs_one_list_call(tmp_path: Path) -> None:
	issues = [_plain(71, ["ai:blocked"]), _fixup(74, 71), _fixup(76, 74)]
	result, calls = _run_sweep(tmp_path, [issues], None)
	assert "selected=0 closed=0 held=0" in result.stdout and len(calls) == 1 and _closes(calls) == []


def test_sweep_keeps_a_refused_fixup_and_everything_under_it(tmp_path: Path) -> None:
	"""A reopened fix-up stays open, and so do the fix-ups below it: a chain only closes from its closed root."""
	issues = _chain(144, 3)
	timelines = {146: [{"event": "closed"}]}
	result, calls = _run_sweep(tmp_path, [issues], _gql(**{"p144": {"state": "CLOSED", "state_reason": "NOT_PLANNED", "closed_at": _iso(72)}}), timelines)
	assert [line.split()[3] for line in _closes(calls)] == ["145"]
	assert "item=146 parent=145 root=144 outcome=skip reason=previously_closed" in result.stdout
	assert "item=147 parent=146 root=144 outcome=skip reason=parent_held held=146" in result.stdout
	assert "selected=3 closed=1 held=2" in result.stdout


def test_sweep_open_pr_on_the_nearest_fixup_holds_the_whole_chain(tmp_path: Path) -> None:
	timelines = {145: [_cross(900, "open")]}
	result, calls = _run_sweep(tmp_path, [_chain(144, 3)], _gql(**{"p144": {"state": "CLOSED", "state_reason": "COMPLETED", "closed_at": _iso(72)}}), timelines)
	assert _closes(calls) == []
	assert "item=145 parent=144 root=144 outcome=skip reason=open_linked_pr" in result.stdout
	assert "item=146 parent=145 root=144 outcome=skip reason=parent_held held=145" in result.stdout
	assert "selected=3 closed=0 held=3" in result.stdout


def test_sweep_held_fixups_do_not_use_up_the_cap(tmp_path: Path) -> None:
	"""Five siblings with open pull requests sit nearest the root; the sixth still closes."""
	issues = [_fixup(number, 144) for number in range(145, 151)]
	timelines = {number: [_cross(900 + number, "open")] for number in range(145, 150)}
	result, calls = _run_sweep(tmp_path, [issues], _gql(**{"p144": {"state": "CLOSED", "state_reason": "COMPLETED", "closed_at": _iso(72)}}), timelines)
	assert [line.split()[3] for line in _closes(calls)] == ["150"]
	assert "closed=1 held=5" in result.stdout


def test_sweep_failed_timeline_read_closes_nothing_this_tick(tmp_path: Path) -> None:
	result, calls = _run_sweep(tmp_path, [_chain(144, 3)], _gql(**{"p144": {"state": "CLOSED", "state_reason": "COMPLETED", "closed_at": _iso(72)}}), timeline_fails=[146])
	assert _closes(calls) == []
	assert "item=146 parent=145 root=144 outcome=skip reason=timeline_fetch_failed" in result.stdout
	assert "outcome=done" not in result.stdout and "rc=0" in result.stdout


def test_sweep_keeps_the_other_aliases_when_one_number_is_not_found(tmp_path: Path) -> None:
	graphql = _gql(**{"p144": {"state": "CLOSED", "state_reason": "COMPLETED", "closed_at": _iso(72)}, "p999": None})
	graphql["errors"] = [{"type": "NOT_FOUND", "path": ["repository", "p999"]}]
	issues = _chain(144, 1) + [_fixup(300, 999)]
	result, calls = _run_sweep(tmp_path, [issues], graphql, graphql_fails=True)
	assert [line.split()[3] for line in _closes(calls)] == ["145"]
	other = tmp_path / "other"
	other.mkdir()
	graphql["errors"] = [{"type": "RATE_LIMITED"}]
	result, calls = _run_sweep(other, [issues], graphql, graphql_fails=True)
	assert "outcome=skip reason=parent_lookup_failed" in result.stdout and _closes(calls) == []


def test_sweep_dry_run_and_kill_switch_change_nothing(tmp_path: Path) -> None:
	graphql = _gql(**{"p144": {"state": "CLOSED", "state_reason": "COMPLETED", "closed_at": _iso(72)}})
	result, calls = _run_sweep(tmp_path, [_chain(144, 2)], graphql, env={"ORPHAN_FIXUP_CLOSE_DRY_RUN": "true"})
	assert _closes(calls) == [] and result.stdout.count("outcome=would_close") == 2
	off = tmp_path / "off"
	off.mkdir()
	result, calls = _run_sweep(off, [_chain(144, 2)], graphql, env={"ORPHAN_FIXUP_CLOSE_ENABLED": "false"})
	assert calls == [] and "ORPHAN_FIXUP_CLOSE outcome=skip reason=disabled" in result.stdout


def test_sweep_honours_the_per_tick_cap_and_survives_bad_numbers(tmp_path: Path) -> None:
	graphql = _gql(**{"p144": {"state": "CLOSED", "state_reason": "COMPLETED", "closed_at": _iso(72)}})
	result, calls = _run_sweep(tmp_path, [_chain(144, 8)], graphql, env={"ORPHAN_FIXUP_CLOSE_MAX_PER_TICK": "2"})
	assert [line.split()[3] for line in _closes(calls)] == ["145", "146"]
	bad = tmp_path / "bad"
	bad.mkdir()
	result, calls = _run_sweep(bad, [_chain(144, 8)], graphql, env={"ORPHAN_FIXUP_CLOSE_MAX_PER_TICK": "lots", "ORPHAN_FIXUP_CLOSE_GRACE_MINUTES": "soon", "ORPHAN_FIXUP_CLOSE_MAX_PAGES": "0"})
	assert len(_closes(calls)) == 5


def test_sweep_fails_closed_on_failed_reads_and_failed_close(tmp_path: Path) -> None:
	result, calls = _run_sweep(tmp_path, [_chain(144, 2)], None, list_fails=True)
	assert "outcome=skip reason=list_failed page=1" in result.stdout and _closes(calls) == []
	lookup = tmp_path / "lookup"
	lookup.mkdir()
	result, calls = _run_sweep(lookup, [_chain(144, 2)], None)
	assert "outcome=skip reason=parent_lookup_failed" in result.stdout and _closes(calls) == []
	failing = tmp_path / "failing"
	failing.mkdir()
	graphql = _gql(**{"p144": {"state": "CLOSED", "state_reason": "COMPLETED", "closed_at": _iso(72)}})
	result, calls = _run_sweep(failing, [_chain(144, 2)], graphql, close_fails=True)
	assert "outcome=close_failed" in result.stdout and "closed=0" in result.stdout and result.returncode == 0


def test_sweep_pages_through_a_full_first_page(tmp_path: Path) -> None:
	filler = [_plain(1000 + number) for number in range(99)]
	page1 = filler + [_plain(1)]
	page2 = _chain(144, 2)
	graphql = _gql(**{"p144": {"state": "CLOSED", "state_reason": "COMPLETED", "closed_at": _iso(72)}})
	result, calls = _run_sweep(tmp_path, [page1, page2], graphql)
	assert sum(1 for line in calls if "issues?state=open&per_page=100&page=" in line) == 2
	assert [line.split()[3] for line in _closes(calls)] == ["145", "146"]
	capped = tmp_path / "capped"
	capped.mkdir()
	result, calls = _run_sweep(capped, [page1, page2], graphql, env={"ORPHAN_FIXUP_CLOSE_MAX_PAGES": "1"})
	assert sum(1 for line in calls if "issues?state=open&per_page=100&page=" in line) == 1 and _closes(calls) == []


def test_sweep_drops_pull_requests_from_the_open_list(tmp_path: Path) -> None:
	pull = _fixup(500, 144)
	pull["pull_request"] = {"url": "https://example.test/pull/500"}
	result, calls = _run_sweep(tmp_path, [[pull]], None)
	assert "selected=0" in result.stdout and len(calls) == 1


# ---------------------------------------------------------------- issue #10629: the sweep in the shell


def _orphan_world() -> tuple[list[dict], dict]:
	issues = [
		_findings(300, 290),
		_findings(301, 291),
		_heal(400, "CI", "main", FP_A),
		_heal(410, "CI", "main", FP_A),
	]
	graphql = _gql(**{
		"p290": {"type": "PullRequest", "state": "MERGED", "merged": True, "merged_at": _iso(48), "closed_at": _iso(48)},
		"p291": {"type": "PullRequest", "state": "CLOSED", "merged": False, "closed_at": _iso(48)},
	})
	return issues, graphql


# The newest waiting heal has no newer open twin, so the sweep also reads the
# recently closed heals (merged-fix rule); none match here.
NO_CLOSED_HEALS = {"data": {"repository": {"ch": {"nodes": []}}}}


def _writes(calls: list[str]) -> list[str]:
	return [line for line in calls if line.startswith(("gh issue close", "gh issue edit", "gh issue comment", "gh api -X"))]


def test_issue_orphan_sweep_cap_and_switch(tmp_path: Path) -> None:
	issues, graphql = _orphan_world()
	result, calls = _run_sweep(tmp_path, [issues], graphql, closed_heals=NO_CLOSED_HEALS)
	assert result.returncode == 0 and "rc=0" in result.stdout, result.stderr
	writes = _writes(calls)
	assert writes[0].startswith("gh issue close 301 --repo owner/repo --reason not planned -c Closing as not planned")
	assert "<!-- ai:issue-orphan-sweep:v1 rule=findings_parent_closed issue=301 parent=291 -->" in writes[0]
	assert writes[1] == "gh issue edit 300 --repo owner/repo --remove-label ai:blocked --add-label ai:engine-claude"
	assert writes[2].startswith("gh issue comment 300 --repo owner/repo --body /reclarify~")
	assert "rule=findings_parent_merged issue=300 parent=290 -->" in writes[2]
	# The comment linking the newer heal goes before the close, so a failed comment never leaves a silent close.
	assert writes[3].startswith("gh issue comment 400 --repo owner/repo --body Closing as a duplicate of #410")
	assert writes[4] == "gh api -X PATCH repos/owner/repo/issues/400 -f state=closed -f state_reason=duplicate -F duplicate_issue_id=410000"
	assert len(writes) == 5
	assert "ISSUE_ORPHAN_SWEEP issue=301 rule=findings_parent_closed parent=291 outcome=closed reason=parent_pr_closed_unmerged" in result.stdout
	assert "ISSUE_ORPHAN_SWEEP issue=300 rule=findings_parent_merged parent=290 outcome=rerouted" in result.stdout
	assert "ISSUE_ORPHAN_SWEEP issue=400 rule=heal_superseded newer=410 match=fingerprint outcome=closed reason=superseded close_reason=duplicate" in result.stdout
	assert "ISSUE_ORPHAN_SWEEP outcome=done actions=3 closed=2 rerouted=1 skipped=0" in result.stdout
	# 1 list page + 1 aliased parent query + 1 closed-heals query + 5 writes; timelines go through the stubbed helper.
	assert len(calls) == 8 and "closed_heals_lookup_failed" not in result.stdout
	capped = tmp_path / "capped"
	capped.mkdir()
	result, calls = _run_sweep(capped, [issues], graphql, env={"ISSUE_ORPHAN_SWEEP_MAX_ACTIONS": "1"}, closed_heals=NO_CLOSED_HEALS)
	assert [line.split()[3] for line in _writes(calls)] == ["301"]
	assert "issue=300 rule=findings_parent_merged outcome=skipped reason=cap" in result.stdout
	assert "issue=400 rule=heal_superseded outcome=skipped reason=cap" in result.stdout
	off = tmp_path / "off"
	off.mkdir()
	result, calls = _run_sweep(off, [issues], graphql, env={"ISSUE_ORPHAN_SWEEP_ENABLED": "false"})
	assert _writes(calls) == [] and len(calls) == 1
	assert "ISSUE_ORPHAN_SWEEP outcome=skip reason=disabled" in result.stdout and "ORPHAN_FIXUP_CLOSE selected=0" in result.stdout
	dry = tmp_path / "dry"
	dry.mkdir()
	result, calls = _run_sweep(dry, [issues], graphql, env={"ORPHAN_FIXUP_CLOSE_DRY_RUN": "true"})
	assert _writes(calls) == [] and result.stdout.count("reason=dry_run") == 3


def test_issue_orphan_sweep_keeps_findings_of_project_branch_parent(tmp_path: Path) -> None:
	"""Issue #11010: no reroute while the parent PR's code sits on a live orchestrator project branch."""
	parent = {"type": "PullRequest", "state": "MERGED", "merged": True, "merged_at": _iso(48), "closed_at": _iso(48), "base_ref": "orchestrator/project-200", "base_ref_exists": True, "default_branch": "main"}
	result, calls = _run_sweep(tmp_path, [[_findings(300, 290)]], _gql(**{"p290": parent}))
	assert result.returncode == 0 and "rc=0" in result.stdout, result.stderr
	assert _writes(calls) == [] and not any(line.startswith("gh issue edit 300") for line in calls)
	assert "issue=300 rule=findings_parent_merged outcome=skipped reason=parent_on_project_branch" in result.stdout
	queries = [line for line in calls if line.startswith("gh api graphql")]
	assert len(queries) == 1 and "baseRefName" in queries[0] and "baseRef { name }" in queries[0] and "defaultBranchRef { name }" in queries[0]
	# Once the project branch is deleted (the final squash merge), the reroute applies as before.
	landed = tmp_path / "landed"
	landed.mkdir()
	result, calls = _run_sweep(landed, [[_findings(300, 290)]], _gql(**{"p290": dict(parent, base_ref_exists=False)}))
	assert "gh issue edit 300 --repo owner/repo --remove-label ai:blocked --add-label ai:engine-claude" in calls
	assert "issue=300 rule=findings_parent_merged parent=290 outcome=rerouted" in result.stdout


def test_issue_orphan_sweep_refusals_and_failures(tmp_path: Path) -> None:
	issues, graphql = _orphan_world()
	# A reopened findings issue stays open; the others still proceed.
	result, calls = _run_sweep(tmp_path, [issues], graphql, timelines={301: [{"event": "closed"}]}, timeline_fails=[300])
	writes = _writes(calls)
	assert len(writes) == 2 and writes[0].startswith("gh issue comment 400 ") and writes[1].startswith("gh api -X PATCH repos/owner/repo/issues/400 ")
	assert "issue=301 rule=findings_parent_closed parent=291 outcome=skipped reason=previously_closed" in result.stdout
	assert "issue=300 rule=findings_parent_merged parent=290 outcome=skipped reason=timeline_fetch_failed" in result.stdout
	# A failed comment restores the labels so the next tick retries.
	undo = tmp_path / "undo"
	undo.mkdir()
	result, calls = _run_sweep(undo, [issues], graphql, fail_files=["comment_fails"])
	edits = [line for line in calls if line.startswith("gh issue edit 300")]
	assert edits == ["gh issue edit 300 --repo owner/repo --remove-label ai:blocked --add-label ai:engine-claude", "gh issue edit 300 --repo owner/repo --add-label ai:blocked --remove-label ai:engine-claude"]
	assert "issue=300 rule=findings_parent_merged parent=290 outcome=skipped reason=comment_failed" in result.stdout
	# A failed duplicate comment closes nothing, so the next tick retries the whole action.
	assert "issue=400 rule=heal_superseded newer=410 match=fingerprint outcome=skipped reason=comment_failed" in result.stdout
	assert not any(line.startswith(("gh api -X PATCH repos/owner/repo/issues/400", "gh issue close 400")) for line in calls)
	# A rejected duplicate close falls back to one not-planned close (the comment is already posted).
	fallback = tmp_path / "fallback"
	fallback.mkdir()
	result, calls = _run_sweep(fallback, [issues], graphql, fail_files=["patch_fails"])
	assert "gh issue close 400 --repo owner/repo --reason not planned" in calls
	assert sum(1 for line in calls if line.startswith("gh issue comment 400 ")) == 1
	assert "close_reason=not_planned_fallback" in result.stdout
	# A title-keyed heal match is refused while the older heal has any linked pull request.
	linked = tmp_path / "linked"
	linked.mkdir()
	heals = [_heal(400, "CI", "main", FP_A), _heal(410, "CI", "main", FP_B)]
	result, calls = _run_sweep(linked, [heals], None, timelines={400: [_cross(900, "closed")]})
	assert _writes(calls) == [] and "issue=400 rule=heal_superseded newer=410 match=workflow_branch outcome=skipped reason=linked_pr" in result.stdout
	# A refused action does not use the cap: the next actionable heal still closes with a cap of 1.
	refused = tmp_path / "refused"
	refused.mkdir()
	heals += [_heal(500, "Deploy", "main", FP_C), _heal(510, "Deploy", "main", FP_C)]
	result, calls = _run_sweep(refused, [heals], None, timelines={400: [_cross(900, "closed")]}, env={"ISSUE_ORPHAN_SWEEP_MAX_ACTIONS": "1"}, closed_heals=NO_CLOSED_HEALS)
	assert "issue=400 rule=heal_superseded newer=410 match=workflow_branch outcome=skipped reason=linked_pr" in result.stdout
	writes = _writes(calls)
	assert len(writes) == 2 and writes[0].startswith("gh issue comment 500 ") and writes[1].startswith("gh api -X PATCH repos/owner/repo/issues/500 ")
	assert "reason=cap" not in result.stdout and "ISSUE_ORPHAN_SWEEP outcome=done actions=1 closed=1 rerouted=0 skipped=1" in result.stdout


def test_issue_orphan_sweep_merged_fix_heal_reads_closed_heals_once(tmp_path: Path) -> None:
	closed = {"data": {"repository": {"ch": {"nodes": [{"number": 510, "databaseId": 77, "title": "Workflow heal: Deploy failed on main", "body": "<!-- workflow-failure-heal:v1 -->\n## Workflow heal", "stateReason": "COMPLETED", "author": {"login": BOT}, "timelineItems": {"nodes": [{"closer": {"__typename": "PullRequest", "merged": True}}]}}]}}}}
	result, calls = _run_sweep(tmp_path, [[_heal(500, "Deploy", "main")]], None, closed_heals=closed)
	assert sum(1 for line in calls if line.startswith("gh api graphql")) == 1
	assert _writes(calls)[1] == "gh api -X PATCH repos/owner/repo/issues/500 -f state=closed -f state_reason=duplicate -F duplicate_issue_id=77"
	assert "issue=500 rule=heal_superseded newer=510 match=workflow_branch_merged_fix outcome=closed" in result.stdout
	failed = tmp_path / "failed"
	failed.mkdir()
	result, calls = _run_sweep(failed, [[_heal(500, "Deploy", "main")]], None)
	assert _writes(calls) == [] and "ISSUE_ORPHAN_SWEEP outcome=skip reason=closed_heals_lookup_failed" in result.stdout
	assert "issue=500 rule=heal_superseded outcome=skipped reason=closed_heals_unknown" in result.stdout


def test_sweep_closes_a_fixup_of_a_pr_closed_unmerged(tmp_path: Path) -> None:
	graphql = _gql(**{"p9283": {"type": "PullRequest", "state": "CLOSED", "merged": False, "closed_at": _iso(72)}})
	result, calls = _run_sweep(tmp_path, [[_fixup(9938, 9283)]], graphql)
	closes = _closes(calls)
	assert len(closes) == 1 and closes[0].split()[3] == "9938"
	assert "ends at pull request #9283, which was closed without merging" in closes[0]
	assert "<!-- ai:orphan-fixup-closed:v1 item=9938 parent=9283 root=9283 -->" in closes[0]
	assert "ISSUE_ORPHAN_SWEEP issue=9938 rule=fixup_parent_closed outcome=closed reason=parent_pr_closed_unmerged parent=9283" in result.stdout
	merged = tmp_path / "merged"
	merged.mkdir()
	graphql = _gql(**{"p9283": {"type": "PullRequest", "state": "MERGED", "merged": True, "merged_at": _iso(72), "closed_at": _iso(72)}})
	result, calls = _run_sweep(merged, [[_fixup(9938, 9283)]], graphql)
	assert _closes(calls) == [] and '"parent_pr_merged":1' in result.stdout
	off = tmp_path / "off"
	off.mkdir()
	graphql = _gql(**{"p9283": {"type": "PullRequest", "state": "CLOSED", "merged": False, "closed_at": _iso(72)}})
	result, calls = _run_sweep(off, [[_fixup(9938, 9283)]], graphql, env={"ISSUE_ORPHAN_SWEEP_ENABLED": "false"})
	assert _closes(calls) == [] and '"parent_not_issue":1' in result.stdout


# ---------------------------------------------------------------- issue #12092: routed follow-ups whose pull request ended

DWR_SPEC = importlib.util.spec_from_file_location("dependency_wait_resume_for_orphan", ROOT / "scripts" / "dependency_wait_resume.py")
dwr = importlib.util.module_from_spec(DWR_SPEC)
DWR_SPEC.loader.exec_module(dwr)


def _routed(number: int, pr: int, labels: list[str] | None = None, head: str = "ai/feature-x", author: str = BOT, prefix: str = "", suffix: str = "") -> dict:
	"""A findings issue routed to PR <pr>'s head branch, its body written by `_routed_body` (#11514)."""
	base = _findings(number, pr, labels=labels, author=author)
	full = dwr._routed_body(prefix + base["body"] + suffix, pr, head, 2)
	# The poller's jq fills route_body (full body) and refs_prs from the full body.
	return {**base, "body": full[:400], "route_body": full, "refs_prs": [pr]}


def _without_pair(issue: dict) -> str:
	"""The body without the routing sentence, the blank line, the pair and the blank line after it."""
	lines = issue["route_body"].split("\n")
	index = next(i for i, line in enumerate(lines) if line.startswith("- **Target branch:** `"))
	start = index - 2 if index >= 2 and lines[index - 2].startswith("This follow-up holds ") and lines[index - 1].rstrip("\r") == "" else index
	end = index + 3 if index + 2 < len(lines) and lines[index + 2].rstrip("\r") == "" else index + 2
	return "\n".join(lines[:start] + lines[end:])


def _sweep_c(issues: list[dict], parents: dict | None = None, comments: dict | None = None) -> dict:
	return sweep.sweep_select(issues, parents or {}, None, BOT, NOW, GRACE, MERGED_AGE, comments)


def _done(number: int, rule: str = "findings_routed_parent_merged", author: str = BOT) -> dict:
	return {"author": author, "association": "NONE", "body": f"/reclarify\n\nRe-routed.\n\n<!-- ai:issue-orphan-sweep:v1 rule={rule} issue={number} parent=1 -->"}


def _replacement(pr: int, author: str = "maintainer", association: str = "MEMBER", fenced: bool = False) -> dict:
	line = f"Replacement pull request: #{pr}"
	return {"author": author, "association": association, "body": f"Moved on.\n\n```\n{line}\n```" if fenced else f"Moved on.\n\n{line}"}


def test_routed_copies_match_dependency_wait_resume() -> None:
	assert sweep.ROUTE_MARKER_RE.pattern == dwr.UNREACHABLE_ROUTE_MARKER_RE.pattern
	assert sweep.TARGET_BRANCH_LINE_RE.pattern == dwr.TARGET_BRANCH_LINE_RE.pattern and sweep.TARGET_BRANCH_LINE_RE.flags == dwr.TARGET_BRANCH_LINE_RE.flags
	assert sweep.INTEGRATION_BRANCH_LINE_RE.pattern == dwr.INTEGRATION_BRANCH_LINE_RE.pattern and sweep.INTEGRATION_BRANCH_LINE_RE.flags == dwr.INTEGRATION_BRANCH_LINE_RE.flags
	text = "a\n```\nReplacement pull request: #5\n```\nb\n~~~~\nx\n~~~~\nc"
	assert sweep._lines_outside_fences(text) == dwr._lines_outside_fences(text) == ["a", "b", "c"]
	# Both writers put the same routing sentence right before the pair.
	assert sweep.ROUTED_SENTENCE_RE.fullmatch(dwr._routed_body("x", 290, "ai/h", 3).split("\n")[0])
	assert "so it is fixed on that PR's head branch. Do not wait for PR #{pr} to merge." in (ROOT / "scripts" / "review_apply_fixes.sh").read_text(encoding="utf-8")


def test_sweep_select_routed_followup_parent_merged() -> None:
	issue = _routed(300, 290, labels=["ai:blocked", "ai:engine-claude", "ai:implementation-failed"])
	# The parent is read first; merged two hours ago is past the grace window (not the 24 h merged age).
	first = _sweep_c([issue])
	assert first["need_parents"] == [290] and _skips(first) == {300: "parent_unknown"} and first["need_comments"] == []
	parents = {"290": _pr("MERGED", 2, merged=True)}
	second = _sweep_c([issue], parents)
	assert second["actions"] == [] and second["need_comments"] == [300]
	assert second["skip"] == [{"number": 300, "rule": "findings_routed_parent_merged", "reason": "comments_unknown"}]
	result = _sweep_c([issue], parents, {"300": [{"author": "someone", "association": "NONE", "body": "hi"}]})
	assert _acts(result) == [(300, "findings_routed_parent_merged", "reroute_route_ended")]
	row = result["actions"][0]
	assert row["parent"] == 290 and row["replacement"] is None and row["latch_present"] is True
	assert row["remove_labels"] == ["ai:blocked", "ai:implementation-failed"]
	assert row["body_old"] == issue["route_body"] and row["body_new"] == _without_pair(issue)
	assert "Target branch" not in row["body_new"] and "AI_REVIEW_UNREACHABLE_ROUTE" not in row["body_new"]
	assert row["body_new"].endswith(_findings(300, 290)["body"]) and result["need_comments"] == []
	# The routing sentence that pointed at the ended head branch goes with the pair.
	assert row["body_new"] == _findings(300, 290)["body"] and "keep PR #290 blocked" not in row["body_new"]
	assert row["comment_done"] is False
	# A sentence a person reworded stays; only the pair (and the blank after it) goes.
	reworded = {**issue, "route_body": issue["route_body"].replace("Do not wait for PR #290", "Please do not wait for PR #290")}
	kept = _sweep_c([reworded], parents, {"300": []})["actions"][0]["body_new"]
	assert kept.startswith("This follow-up holds 2 finding(s)") and "Target branch" not in kept
	# Once only: the pipeline's own marker comment means the /reclarify is posted; with
	# the pair still in the body (an undo put it back) only the body and labels are redone.
	done = _sweep_c([issue], parents, {"300": [_done(300)]})
	assert _acts(done) == [(300, "findings_routed_parent_merged", "reroute_route_ended")] and done["actions"][0]["comment_done"] is True
	# Pair gone (the reroute finished): no route marker, so the latch of the rule below holds it.
	assert _skips(_sweep_c([{**issue, "route_body": _without_pair(issue)}], parents, {"300": [_done(300)]})) == {300: "already_rerouted"}
	# A thread longer than the lookup read still reroutes a merge (the pair decides).
	assert _acts(_sweep_c([issue], parents, {"300": {"truncated": True}})) == [(300, "findings_routed_parent_merged", "reroute_route_ended")]
	assert _acts(_sweep_c([issue], parents, {"300": [_done(300, author="someone-else")]})) == [(300, "findings_routed_parent_merged", "reroute_route_ended")]
	assert _acts(_sweep_c([issue], parents, {"300": [_done(301)]})) == [(300, "findings_routed_parent_merged", "reroute_route_ended")]
	# Grace window, in-flight labels, a project-branch parent and a CRLF body.
	assert _skips(_sweep_c([issue], {"290": _pr("MERGED", 0.5, merged=True)}, {"300": []})) == {300: "merged_recently"}
	busy = _routed(300, 290, labels=["ai:blocked", "ai:implementing"])
	assert _skips(_sweep_c([busy], parents, {"300": []})) == {300: "in_flight"}
	assert _skips(_sweep_c([_routed(300, 290, labels=["ai:blocked", "ai:security-audit"])], parents, {"300": []})) == {300: "protected"}
	project = dict(_pr("MERGED", 48, merged=True), base_ref="orchestrator/project-1", default_branch="main", base_ref_exists=True)
	assert _skips(_sweep_c([issue], {"290": project}, {"300": []})) == {300: "parent_on_project_branch"}
	crlf = {**issue, "route_body": issue["route_body"].replace("\n", "\r\n")}
	assert _sweep_c([crlf], parents, {"300": []})["actions"][0]["body_new"] == _without_pair(issue).replace("\n", "\r\n")
	# Without the route marker the existing rule (latch included) is unchanged.
	plain = _findings(300, 290, labels=["ai:blocked", "ai:engine-claude"])
	assert _skips(_sweep_c([plain], parents, {"300": []})) == {300: "already_rerouted"}
	# A route marker for another pull request is not this follow-up's route.
	other = {**issue, "route_body": issue["route_body"].replace("pr=290 route=pr_branch", "pr=999 route=pr_branch")}
	assert _sweep_c([other], parents, {"300": []})["skip"] == [{"number": 300, "rule": "findings_parent_merged", "reason": "route_marker_mismatch"}]


def test_sweep_select_routed_followup_parent_closed() -> None:
	issue = _routed(301, 291, labels=["ai:blocked", "ai:engine-claude"])
	parents = {"291": _pr("CLOSED", 48)}
	assert _sweep_c([issue], parents)["need_comments"] == [301]
	result = _sweep_c([issue], parents, {"301": []})
	assert _acts(result) == [(301, "findings_routed_parent_closed", "close_not_planned")]
	row = result["actions"][0]
	assert row["parent"] == 291 and row["replacement"] is None and row["body_new"] is None and row["require_no_linked_pr"] is False
	assert _sweep_c([issue], {"291": _pr("CLOSED", 0.5)}, {"301": []})["skip"] == [{"number": 301, "rule": "findings_routed_parent_closed", "reason": "parent_closed_recently"}]
	assert _skips(_sweep_c([issue], parents, {"301": [_done(301, rule="findings_routed_parent_closed")]})) == {301: "already_handled"}
	# A thread longer than the lookup read may hide a replacement line: decide nothing.
	assert _sweep_c([issue], parents, {"301": {"truncated": True}})["skip"] == [{"number": 301, "rule": "findings_routed_parent_closed", "reason": "comments_truncated"}]
	# Closing never touches the body, so a branch line a person wrote does not hold it.
	person = _routed(301, 291, suffix="\n\nTarget branch: `someone/else`")
	assert _acts(_sweep_c([person], parents, {"301": []})) == [(301, "findings_routed_parent_closed", "close_not_planned")]
	# The comment lookups are capped per tick.
	many = [_routed(1000 + n, 2000 + n) for n in range(sweep.SWEEP_MAX_COMMENT_LOOKUPS + 2)]
	capped = _sweep_c(many, {str(2000 + n): _pr("CLOSED", 48) for n in range(len(many))})
	assert len(capped["need_comments"]) == sweep.SWEEP_MAX_COMMENT_LOOKUPS
	assert sorted(reason for reason in _skips(capped).values()).count("comments_cap") == 2
	# Ordered right after the non-routed twin.
	mixed = _sweep_c([issue, _findings(302, 292)], {**parents, "292": _pr("CLOSED", 48)}, {"301": []})
	assert [row["rule"] for row in mixed["actions"]] == ["findings_parent_closed", "findings_routed_parent_closed"]


def test_sweep_select_routed_followup_replacement() -> None:
	issue = _routed(301, 291)
	closed = {"291": _pr("CLOSED", 48)}
	comments = {"301": [_replacement(295)]}
	first = _sweep_c([issue], closed, comments)
	assert first["need_parents"] == [295] and first["skip"] == [{"number": 301, "rule": "findings_routed_parent_closed", "reason": "replacement_unknown"}]
	assert _skips(_sweep_c([issue], {**closed, "295": _pr("OPEN")}, comments)) == {301: "replacement_open"}
	assert _skips(_sweep_c([issue], {**closed, "295": _closed()}, comments)) == {301: "replacement_not_pr"}
	merged = _sweep_c([issue], {**closed, "295": _pr("MERGED", 48, merged=True)}, comments)
	assert _acts(merged) == [(301, "findings_routed_parent_merged", "reroute_route_ended")]
	assert merged["actions"][0]["replacement"] == 295 and merged["actions"][0]["parent"] == 291
	assert merged["actions"][0]["body_new"] == _without_pair(issue)
	assert _skips(_sweep_c([issue], {**closed, "295": _pr("MERGED", 0.5, merged=True)}, comments)) == {301: "merged_recently"}
	gone = _sweep_c([issue], {**closed, "295": _pr("CLOSED", 48)}, comments)
	assert _acts(gone) == [(301, "findings_routed_parent_closed", "close_not_planned")] and gone["actions"][0]["replacement"] == 295
	# Only trusted authors, outside code fences, naming neither the PR nor the issue; the newest wins.
	for thread in (
		[_replacement(295, author="outsider", association="CONTRIBUTOR")],
		[_replacement(295, association="NONE")],
		[_replacement(295, fenced=True)],
		[_replacement(291)],
		[_replacement(301)],
	):
		row = _sweep_c([issue], closed, {"301": thread})["actions"][0]
		assert row["action"] == "close_not_planned" and row["replacement"] is None, thread
	assert sweep.routed_comment_state([_replacement(295), _replacement(296, author=BOT, association="NONE")], BOT, 301, 291) == ("", 296)
	assert sweep.routed_comment_state([_replacement(295, association="OWNER"), _replacement(296, association="COLLABORATOR")], BOT, 301, 291) == ("", 296)
	assert sweep.routed_comment_state([_replacement(295), _done(301)], BOT, 301, 291) == ("already_handled", 295)
	# Marker plus a merged replacement with the pair still there: body and labels only.
	done = _sweep_c([issue], {**closed, "295": _pr("MERGED", 48, merged=True)}, {"301": [_replacement(295), _done(301)]})
	assert _acts(done) == [(301, "findings_routed_parent_merged", "reroute_route_ended")] and done["actions"][0]["comment_done"] is True
	assert _skips(_sweep_c([issue], {**closed, "295": _pr("CLOSED", 48)}, {"301": [_replacement(295), _done(301)]})) == {301: "already_handled"}


def test_sweep_select_routed_followup_person_written_target_line_untouched() -> None:
	merged = {"290": _pr("MERGED", 48, merged=True)}
	person = _routed(300, 290, suffix="\n\nTarget branch: `someone/else`")
	result = _sweep_c([person], merged, {"300": []})
	assert result["actions"] == [] and result["skip"] == [{"number": 300, "rule": "findings_routed_parent_merged", "reason": "branch_line_conflict"}]
	# The body is checked before the comments are read.
	assert _sweep_c([person], merged)["need_comments"] == []
	integration = _routed(300, 290, prefix="- **Integration branch:** `orchestrator/project-1`\n\n")
	assert _skips(_sweep_c([integration], merged, {"300": []})) == {300: "branch_line_conflict"}
	issue = _routed(300, 290)
	for body in (
		issue["route_body"].replace("`\n<!-- AI_REVIEW_UNREACHABLE_ROUTE", "`\n\n<!-- AI_REVIEW_UNREACHABLE_ROUTE"),
		issue["route_body"].replace("- **Target branch:** `ai/feature-x`", "Target branch: `ai/feature-x`"),
		issue["route_body"] + "\n- **Target branch:** `ai/feature-x`\n<!-- AI_REVIEW_UNREACHABLE_ROUTE pr=290 route=pr_branch blocking=2 -->",
		issue["route_body"].replace("- **Target branch:** `ai/feature-x`\n", ""),
	):
		assert _skips(_sweep_c([{**issue, "route_body": body}], merged, {"300": []})) == {300: "route_line_not_pipeline"}, body
	assert sweep.route_pair(None, 290) == (None, "route_line_not_pipeline")
	assert sweep.route_pair(issue["route_body"], 291) == (None, "route_line_not_pipeline")
	assert sweep.route_pair(issue["route_body"], 290) == (_without_pair(issue), "")


def test_sweep_select_routed_followup_open_pr_unchanged() -> None:
	issue = _routed(300, 290)
	result = _sweep_c([issue], {"290": _pr("OPEN")}, {"300": []})
	assert result["actions"] == [] and result["need_comments"] == []
	assert result["skip"] == [{"number": 300, "rule": "findings_routed_parent_merged", "reason": "parent_open"}]
	assert _sweep_c([issue], {"290": _pr("OPEN")})["need_comments"] == []
	# Non-routed issues decide exactly as before, with or without comments or a null route_body.
	issues, _graphql = _orphan_world()
	parents = {"290": _pr("MERGED", 48, merged=True), "291": _pr("CLOSED", 48)}
	baseline = _sweep(issues, parents, closed_heals=[])
	assert sweep.sweep_select([{**item, "route_body": None} for item in issues], parents, [], BOT, NOW, GRACE, MERGED_AGE, {"300": [_done(300)]}) == baseline
	assert sweep.sweep_select(issues, parents, [], BOT, NOW, GRACE, MERGED_AGE, {"300": []}) == baseline


def test_cli_sweep_select_comments_file(tmp_path: Path) -> None:
	issues = tmp_path / "issues.json"
	issues.write_text(json.dumps([_routed(300, 290)]))
	parents = tmp_path / "parents.json"
	parents.write_text(json.dumps({"290": _pr("MERGED", 48, merged=True)}))
	comments = tmp_path / "comments.json"
	comments.write_text(json.dumps({"300": []}))
	base = ["sweep-select", "--issues-file", str(issues), "--parents-file", str(parents), "--trusted-login", BOT, "--now", "2026-10-17T12:00:00Z"]
	assert json.loads(_cli(*base).stdout)["need_comments"] == [300]
	assert [row["action"] for row in json.loads(_cli(*base, "--comments-file", str(comments)).stdout)["actions"]] == ["reroute_route_ended"]
	assert _cli(*base, "--comments-file", str(tmp_path / "missing.json")).returncode == 2


def _page_item(issue: dict) -> dict:
	"""The REST list row carries the full body; the poller's jq derives the rest."""
	return {**issue, "body": issue["route_body"]}


def _comments_gql(**threads: list[dict]) -> dict:
	return {"data": {"repository": {f"c{key.lstrip('c')}": {"comments": {"nodes": [{"author": {"login": c["author"]}, "authorAssociation": c["association"], "body": c["body"]} for c in thread]}} for key, thread in threads.items()}}}


def _gql_calls(calls: list[str]) -> list[str]:
	return [line for line in calls if line.startswith("gh api graphql")]


def test_issue_orphan_sweep_routed_followup_end_to_end(tmp_path: Path) -> None:
	merged_issue = _routed(300, 290, labels=["ai:blocked", "ai:implementation-failed"])
	parent_batch = _gql(**{"p290": {"type": "PullRequest", "state": "MERGED", "merged": True, "merged_at": _iso(48), "closed_at": _iso(48)}})
	seq = {1: parent_batch, 2: _comments_gql(c300=[{"author": "someone", "association": "NONE", "body": "hi"}])}
	result, calls = _run_sweep(tmp_path, [[_page_item(merged_issue)]], None, graphql_seq=seq)
	assert result.returncode == 0 and "rc=0" in result.stdout, result.stderr
	assert "route_body: (if ((.body" in calls[0]
	gql = _gql_calls(calls)
	assert len(gql) == 2 and "p290: issueOrPullRequest" in gql[0] and "c300: issue(number: 300) { comments(last: 100)" in gql[1]
	sweep_dir = tmp_path / "runner" / "orphan-fixup-close"
	writes = _writes(calls)
	assert writes[0] == f"gh issue edit 300 --repo owner/repo --body-file {sweep_dir}/sweep_body_new.md --remove-label ai:blocked --remove-label ai:implementation-failed --add-label ai:engine-claude"
	assert writes[1].startswith("gh issue comment 300 --repo owner/repo --body /reclarify~~Pull request #290 merged, so the head-branch route")
	assert writes[1].endswith("<!-- ai:issue-orphan-sweep:v1 rule=findings_routed_parent_merged issue=300 parent=290 -->")
	assert len(writes) == 2 and len(calls) == 6 and "gh api repos/owner/repo/issues/300 --jq" in calls[3]
	assert (sweep_dir / "sweep_body_new.md").read_text() == _without_pair(merged_issue)
	assert "ISSUE_ORPHAN_SWEEP issue=300 rule=findings_routed_parent_merged parent=290 outcome=rerouted reason=route_ended_merged" in result.stdout
	assert "ISSUE_ORPHAN_SWEEP outcome=done actions=1 closed=0 rerouted=1 skipped=0" in result.stdout
	# A failed comment restores the body and the labels (the latch was not there before).
	undo = tmp_path / "undo"
	undo.mkdir()
	result, calls = _run_sweep(undo, [[_page_item(merged_issue)]], None, graphql_seq=seq, fail_files=["comment_fails"])
	undo_dir = undo / "runner" / "orphan-fixup-close"
	edits = [line for line in calls if line.startswith("gh issue edit 300")]
	assert edits[1] == f"gh issue edit 300 --repo owner/repo --body-file {undo_dir}/sweep_body_old.md --add-label ai:blocked --add-label ai:implementation-failed --remove-label ai:engine-claude"
	assert (undo_dir / "sweep_body_old.md").read_text() == merged_issue["route_body"]
	assert "issue=300 rule=findings_routed_parent_merged parent=290 outcome=skipped reason=comment_failed" in result.stdout
	# Closed without merging, moved to a replacement that was closed too: two extra rounds, one close naming both.
	closed_issue = _routed(301, 291)
	seq_closed = {
		1: _gql(**{"p291": {"type": "PullRequest", "state": "CLOSED", "merged": False, "closed_at": _iso(48)}}),
		2: _comments_gql(c301=[_replacement(295)]),
		3: _gql(**{"p295": {"type": "PullRequest", "state": "CLOSED", "merged": False, "closed_at": _iso(48)}}),
	}
	replaced = tmp_path / "replaced"
	replaced.mkdir()
	result, calls = _run_sweep(replaced, [[_page_item(closed_issue)]], None, graphql_seq=seq_closed)
	gql = _gql_calls(calls)
	assert len(gql) == 3 and "c301: issue(number: 301)" in gql[1] and "p295: issueOrPullRequest" in gql[2] and "c301" not in gql[2]
	closes = _closes(calls)
	assert len(closes) == 1 and closes[0].startswith("gh issue close 301 --repo owner/repo --reason not planned -c Closing as not planned: this follow-up was routed to the head branch of pull request #291")
	assert "pull request #295, was closed without merging too" in closes[0]
	assert closes[0].endswith("<!-- ai:issue-orphan-sweep:v1 rule=findings_routed_parent_closed issue=301 parent=291 replacement=295 -->")
	assert "ISSUE_ORPHAN_SWEEP issue=301 rule=findings_routed_parent_closed parent=291 replacement=295 outcome=closed reason=parent_pr_closed_unmerged" in result.stdout
	# A failed extra round acts on nothing routed this tick.
	failed = tmp_path / "failed"
	failed.mkdir()
	result, calls = _run_sweep(failed, [[_page_item(merged_issue)]], None, graphql_seq={1: parent_batch})
	assert _writes(calls) == [] and "ISSUE_ORPHAN_SWEEP outcome=skip reason=routed_lookup_failed" in result.stdout
	assert "issue=300 rule=findings_routed_parent_merged outcome=skipped reason=comments_unknown" in result.stdout
	# Dry run and the kill switch write nothing.
	dry = tmp_path / "dry"
	dry.mkdir()
	result, calls = _run_sweep(dry, [[_page_item(merged_issue)]], None, graphql_seq=seq, env={"ORPHAN_FIXUP_CLOSE_DRY_RUN": "true"})
	assert _writes(calls) == [] and "issue=300 rule=findings_routed_parent_merged parent=290 outcome=skipped reason=dry_run action=reroute_route_ended" in result.stdout
	off = tmp_path / "off"
	off.mkdir()
	result, calls = _run_sweep(off, [[_page_item(merged_issue)]], None, graphql_seq=seq, env={"ISSUE_ORPHAN_SWEEP_ENABLED": "false"})
	assert _writes(calls) == [] and len(calls) == 1
	# No routed follow-up: no extra GraphQL call.
	plain = tmp_path / "plain"
	plain.mkdir()
	result, calls = _run_sweep(plain, [[_findings(300, 290)]], parent_batch)
	assert len(_gql_calls(calls)) == 1 and "issue=300 rule=findings_parent_merged parent=290 outcome=rerouted reason=parent_pr_merged" in result.stdout


def test_issue_orphan_sweep_routed_followup_write_safety(tmp_path: Path) -> None:
	"""Review fixes on #12092: body re-read, failed edit undo, comment_done, truncated threads."""
	merged_issue = _routed(300, 290, labels=["ai:blocked"])
	parent_batch = _gql(**{"p290": {"type": "PullRequest", "state": "MERGED", "merged": True, "merged_at": _iso(48), "closed_at": _iso(48)}})
	seq = {1: parent_batch, 2: _comments_gql(c300=[])}
	# The body changed since the list read: nothing is written.
	changed = tmp_path / "changed"
	changed.mkdir()
	result, calls = _run_sweep(changed, [[_page_item(merged_issue)]], None, graphql_seq=seq, issue_bodies={300: merged_issue["route_body"] + "\nTarget branch: `mine`"})
	assert _writes(calls) == [] and "issue=300 rule=findings_routed_parent_merged parent=290 outcome=skipped reason=body_changed" in result.stdout
	unreadable = tmp_path / "unreadable"
	unreadable.mkdir()
	result, calls = _run_sweep(unreadable, [[_page_item(merged_issue)]], None, graphql_seq=seq, fail_files=["issue_read_fails"])
	assert _writes(calls) == [] and "issue=300 rule=findings_routed_parent_merged parent=290 outcome=skipped reason=body_read_failed" in result.stdout
	# A failed edit puts the old body and labels back (the edit may have landed).
	edit = tmp_path / "edit"
	edit.mkdir()
	result, calls = _run_sweep(edit, [[_page_item(merged_issue)]], None, graphql_seq=seq, fail_files=["edit_fails"])
	edit_dir = edit / "runner" / "orphan-fixup-close"
	edits = [line for line in calls if line.startswith("gh issue edit 300")]
	assert len(edits) == 2 and edits[1] == f"gh issue edit 300 --repo owner/repo --body-file {edit_dir}/sweep_body_old.md --add-label ai:blocked --remove-label ai:engine-claude"
	assert [line for line in calls if line.startswith("gh issue comment")] == []
	assert "reason=body_edit_failed" in result.stdout
	# The marker comment already landed and an undo put the pair back: no second comment.
	again = tmp_path / "again"
	again.mkdir()
	result, calls = _run_sweep(again, [[_page_item(merged_issue)]], None, graphql_seq={1: parent_batch, 2: _comments_gql(c300=[_done(300)])})
	writes = _writes(calls)
	assert len(writes) == 1 and writes[0].startswith("gh issue edit 300 --repo owner/repo --body-file ")
	assert "issue=300 rule=findings_routed_parent_merged parent=290 outcome=rerouted reason=route_ended_merged comment=already_posted" in result.stdout
	# A comment thread longer than the 100 read: the closed path decides nothing.
	closed_issue = _routed(301, 291)
	long_thread = {"data": {"repository": {"c301": {"comments": {"totalCount": 150, "nodes": [{"author": {"login": "someone"}, "authorAssociation": "NONE", "body": "hi"}]}}}}}
	truncated = tmp_path / "truncated"
	truncated.mkdir()
	result, calls = _run_sweep(truncated, [[_page_item(closed_issue)]], None, graphql_seq={1: _gql(**{"p291": {"type": "PullRequest", "state": "CLOSED", "merged": False, "closed_at": _iso(48)}}), 2: long_thread})
	assert "totalCount nodes" in _gql_calls(calls)[1]
	assert _writes(calls) == [] and "issue=301 rule=findings_routed_parent_closed outcome=skipped reason=comments_truncated" in result.stdout


def test_sweep_select_routed_followup_truncated_nodes_markers_and_approval() -> None:
	"""Review fixes on #12092: truncated threads keep their newest nodes, only a merged marker means /reclarify landed, ai:awaiting-approval is idle."""
	merged = {"290": _pr("MERGED", 48, merged=True)}
	issue = _routed(300, 290, labels=["ai:blocked"])
	# The newest comments of a long thread still show the once-only marker: no second /reclarify.
	done = _sweep_c([issue], merged, {"300": {"truncated": True, "nodes": [_done(300)]}})
	assert _acts(done) == [(300, "findings_routed_parent_merged", "reroute_route_ended")] and done["actions"][0]["comment_done"] is True
	assert _sweep_c([issue], merged, {"300": {"truncated": True, "nodes": []}})["actions"][0]["comment_done"] is False
	# A close marker never stands for the /reclarify comment.
	closed_issue = _routed(301, 291)
	closed = {"291": _pr("CLOSED", 48), "295": _pr("MERGED", 48, merged=True)}
	thread = [_done(301, rule="findings_routed_parent_closed"), _replacement(295)]
	row = _sweep_c([closed_issue], closed, {"301": thread})["actions"][0]
	assert row["action"] == "reroute_route_ended" and row["replacement"] == 295 and row["comment_done"] is False
	assert sweep.routed_reclarify_posted([_done(301, rule="findings_routed_parent_closed")], BOT, 301) is False
	assert sweep.routed_reclarify_posted([_done(301)], BOT, 301) is True
	assert sweep.routed_reclarify_posted([_done(301, author="someone-else")], BOT, 301) is False
	# A truncated closed thread whose newest trusted comment names a replacement still decides.
	only_closed = {"291": _pr("CLOSED", 48)}
	long_with_replacement = {"301": {"truncated": True, "nodes": [_replacement(295)]}}
	assert _skips(_sweep_c([closed_issue], only_closed, long_with_replacement)) == {301: "replacement_unknown"}
	gone = _sweep_c([closed_issue], {**only_closed, "295": _pr("CLOSED", 48)}, long_with_replacement)
	assert _acts(gone) == [(301, "findings_routed_parent_closed", "close_not_planned")] and gone["actions"][0]["replacement"] == 295
	assert _skips(_sweep_c([closed_issue], only_closed, {"301": {"truncated": True, "nodes": [{"author": "x", "association": "NONE", "body": "hi"}]}})) == {301: "comments_truncated"}
	# A routed follow-up waiting at the approval gate is rerouted and loses the stale gate.
	waiting = _routed(300, 290, labels=["ai:awaiting-approval", "ai:engine-claude"])
	row = _sweep_c([waiting], merged, {"300": []})["actions"][0]
	assert row["action"] == "reroute_route_ended" and row["remove_labels"] == ["ai:awaiting-approval"]
	assert _acts(_sweep_c([_routed(301, 291, labels=["ai:awaiting-approval"])], only_closed, {"301": []})) == [(301, "findings_routed_parent_closed", "close_not_planned")]
	# Without the route marker the approval label still means in flight.
	assert _skips(_sweep_c([_findings(300, 290, labels=["ai:awaiting-approval"])], merged, {"300": []})) == {300: "in_flight"}


def test_issue_orphan_sweep_routed_followup_truncated_end_to_end(tmp_path: Path) -> None:
	merged_issue = _routed(300, 290, labels=["ai:blocked", "ai:awaiting-approval"])
	parent_batch = _gql(**{"p290": {"type": "PullRequest", "state": "MERGED", "merged": True, "merged_at": _iso(48), "closed_at": _iso(48)}})
	marker = _done(300)
	long_thread = {"data": {"repository": {"c300": {"comments": {"totalCount": 150, "nodes": [{"author": {"login": marker["author"]}, "authorAssociation": "NONE", "body": marker["body"]}]}}}}}
	result, calls = _run_sweep(tmp_path, [[_page_item(merged_issue)]], None, graphql_seq={1: parent_batch, 2: long_thread})
	writes = _writes(calls)
	assert len(writes) == 1 and "--remove-label ai:blocked --remove-label ai:awaiting-approval --add-label ai:engine-claude" in writes[0]
	assert "outcome=rerouted reason=route_ended_merged comment=already_posted" in result.stdout
	# A closed parent with a long thread and no replacement line is surfaced as a warning.
	closed_issue = _routed(301, 291)
	other = {"data": {"repository": {"c301": {"comments": {"totalCount": 150, "nodes": [{"author": {"login": "someone"}, "authorAssociation": "NONE", "body": "hi"}]}}}}}
	warn = tmp_path / "warn"
	warn.mkdir()
	result, calls = _run_sweep(warn, [[_page_item(closed_issue)]], None, graphql_seq={1: _gql(**{"p291": {"type": "PullRequest", "state": "CLOSED", "merged": False, "closed_at": _iso(48)}}), 2: other})
	assert _writes(calls) == [] and "::warning::ISSUE_ORPHAN_SWEEP issue=301 rule=findings_routed_parent_closed outcome=skipped reason=comments_truncated" in result.stdout


def test_issue_orphan_sweep_routed_parent_past_first_batches(tmp_path: Path) -> None:
	"""Review fix on #12092: a routed parent past the 100 the parent batches fetch is still asked in a routed round."""
	plain = [_findings(2000 + n, 1000 + n) for n in range(100)]
	routed_issue = _routed(3000, 5000)
	result, calls = _run_sweep(tmp_path, [plain, [_page_item(routed_issue)]], {"data": {"repository": {}}})
	assert result.returncode == 0, result.stderr
	gql = _gql_calls(calls)
	# Five parent batches (numbers 1000-1099), then one routed round for the parent they left out.
	assert len(gql) == 6 and all("p5000:" not in line for line in gql[:5])
	assert "p5000: issueOrPullRequest" in gql[5] and "p1000:" not in gql[5]
	assert _writes(calls) == []


def test_issue_orphan_sweep_routed_rounds_ask_only_routed_parents(tmp_path: Path) -> None:
	"""Review fix on #12092: plain overflow parents never take the routed rounds' slots or start a round."""
	plain = [_findings(2000 + n, 1000 + n) for n in range(150)]
	routed_issue = _routed(3000, 5000)
	result, calls = _run_sweep(tmp_path, [plain[:100], plain[100:] + [_page_item(routed_issue)]], {"data": {"repository": {}}})
	assert result.returncode == 0, result.stderr
	gql = _gql_calls(calls)
	# Five parent batches (1000-1099), then one routed round asking only p5000, never the plain 1100-1149.
	assert len(gql) == 6 and "p5000: issueOrPullRequest" in gql[5]
	assert all(f"p{1100 + n}:" not in line for n in range(50) for line in gql)
	assert "routed_parents_cap" not in result.stdout and _writes(calls) == []
	# Without a routed follow-up, more than 100 unknown plain parents cost no extra call.
	only_plain = tmp_path / "only_plain"
	only_plain.mkdir()
	result, calls = _run_sweep(only_plain, [plain[:100], plain[100:]], {"data": {"repository": {}}})
	assert result.returncode == 0, result.stderr
	assert len(_gql_calls(calls)) == 5
	# The selector keeps the routed subset apart from the plain parents.
	selected = _sweep_c([*plain[:3], routed_issue])
	assert selected["need_parents"] == [1000, 1001, 1002, 5000] and selected["need_routed_parents"] == [5000]
	replacement = _sweep_c([_routed(301, 291)], {"291": _pr("CLOSED", 48)}, {"301": [_replacement(295)]})
	assert replacement["need_routed_parents"] == [295]
