#!/usr/bin/env python3
"""Classifier tests for scripts/plan_superseded_merged_pr.py (issue #7216).

Fake issue fetchers and fake `gh` reads only; no network. The #7185 regression
is a re-issue (no labels, pipeline author) of check-failure triage issue
#6977 for PR #6976, which merged with CI green on its final head.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import files_touched_scope_guard as ftsg  # noqa: E402
import plan_superseded_merged_pr as psm  # noqa: E402

REPO = "acme/widgets"
PIPELINE = "pipeline-bot"
HEAD_SHA = "a" * 40
HEAD_BRANCH = "ai/issue-6969"


def triage_body(pr: int = 6976, *, repo: str = REPO, marker_pr: int | None = None, check_run_id: str | None = None,
	check: str = "CI") -> str:
	lines = [
		"<!-- check-failure-triage:fp=" + "0" * 64 + " -->",
		"<!-- check-failure-triage:gen=1 -->",
		"<!-- check-failure-triage:root=0 -->",
		f"<!-- check-failure-triage:pr={marker_pr or pr} -->",
		"",
		"## Automated CI failure triage (generation 1 of max 3)",
		"",
		f"- **Repository:** `{repo}`",
		f"- **Pull request:** https://github.com/{repo}/pull/{pr} (`{HEAD_BRANCH}`)",
		f"- **Failing check:** `{check}` (conclusion: `failure`)",
	]
	if check_run_id:
		lines.append(f"- **Check run id:** `{check_run_id}`")
		lines.append(f"- **Check details:** https://github.com/{repo}/runs/{check_run_id}")
	else:
		lines.append(f"- **Check details:** https://github.com/{repo}/actions/runs/123/job/9")
	lines += [f"- **Head SHA:** `{'b' * 40}`", "", "---", "", "Diagnosis prose. Re-issued from #1", "", "---"]
	return "\n".join(lines)


def issue(number: int, body: str, *, author: str = PIPELINE, association: str = "NONE", labels=()) -> dict:
	return {"number": number, "body": body, "user": {"login": author}, "author_association": association,
		"labels": [{"name": name} for name in labels], "title": "Re-issue of #6977: CI on PR #6976"}


TRIAGE_6977 = issue(6977, triage_body(), author="owner-human", association="OWNER", labels=("ai:check-triage",))
REISSUE_7185 = issue(7185, "Re-issued by the unblock judge from #6977.\n\nSpecification: fix CI on `ai/issue-6969`.\n\nWhy: it failed.")


class FakeGh:
	def __init__(self, *, pr=None, workflow_run=None, check_runs=None, run_meta=None):
		self.calls: list[list[str]] = []
		self.pr = pr if pr is not None else merged_pr()
		self.workflow_run = workflow_run if workflow_run is not None else {"status": "completed", "conclusion": "success"}
		self.check_runs = check_runs
		self.run_meta = run_meta if run_meta is not None else {"workflow_id": 77, "repository": {"full_name": REPO}}

	def __call__(self, args):
		self.calls.append(list(args))
		path = next(arg for arg in args if arg.startswith("repos/"))
		if "/pulls/" in path:
			return self.pr
		if "/check-runs" in path:
			return self.check_runs
		if "/actions/workflows/" in path:
			return {"workflow_runs": [self.workflow_run] if self.workflow_run else []}
		if "/actions/runs/" in path:
			return self.run_meta
		raise AssertionError(path)


def merged_pr(*, merged=True, state="closed", head_repo=REPO) -> dict:
	return {"merged_at": "2026-10-10T00:00:00Z" if merged else None, "state": state,
		"head": {"sha": HEAD_SHA, "ref": HEAD_BRANCH, "repo": {"full_name": head_repo} if head_repo else None},
		"base": {"ref": "main"}}


def fetcher(issues: dict):
	reads: list[int] = []

	def fetch(number):
		reads.append(number)
		return issues.get(number)

	fetch.reads = reads
	return fetch


def test_7185_regression_reissue_of_merged_green_pr_is_superseded():
	gh = FakeGh()
	result = psm.classify(REISSUE_7185, REPO, PIPELINE, fetcher({6977: TRIAGE_6977}), gh)
	assert result["outcome"] == "superseded", result
	assert result["source_issue"] == 6977
	assert result["pr"] == 6976
	assert result["base_ref"] == "main"
	assert result["final_head_sha"] == HEAD_SHA
	assert HEAD_BRANCH not in result["comment_body"]
	assert f"<!-- ai:plan-superseded:v1 pr=6976 head={HEAD_SHA} -->" in result["comment_body"]
	assert "Reopening the issue does not undo this" in result["comment_body"]
	assert "first set the repository variable `PLAN_SUPERSEDED_MERGED_PR_CHECK_ENABLED` to `false`" in result["comment_body"]
	# Workflow-run triage: resolve the workflow from the details run, then the head's newest run.
	assert any("actions/runs/123" in " ".join(call) for call in gh.calls)
	assert any(f"actions/workflows/77/runs?head_sha={HEAD_SHA}" in " ".join(call) for call in gh.calls)


def test_7216_followup_shape_is_not_a_candidate_and_makes_no_calls():
	body = "Accepted with this follow-up by the unblock judge (#7185).\n\nFollow-up: make planning detect merged PRs."
	gh = FakeGh()
	fetch = fetcher({7185: REISSUE_7185, 6977: TRIAGE_6977})
	result = psm.classify(issue(7216, body), REPO, PIPELINE, fetch, gh)
	assert (result["outcome"], result["reason"]) == ("plan", "not_candidate")
	assert gh.calls == [] and fetch.reads == []


def test_review_blocked_followup_naming_its_pr_is_not_a_candidate():
	# #12544: a merge_with_followup footer of a PR with no linked issue names
	# the PR in `- Parent issue: #<PR>`. Parent lines are never followed, so the
	# pull request is skipped with no reads.
	body = ("Follow-up: wire deriveX.\n\n---\n**Merge-with-followup metadata**\n"
		"- Source PR: #6976 (review-blocked judge merged with deferred gap tracked here)\n"
		"- Parent issue: #6976\n- Type: review-blocked-followup\n")
	gh = FakeGh()
	fetch = fetcher({6977: TRIAGE_6977})
	result = psm.classify(issue(7300, body), REPO, PIPELINE, fetch, gh)
	assert (result["outcome"], result["reason"]) == ("plan", "not_candidate")
	assert gh.calls == [] and fetch.reads == []
	# The old footer with an empty parent line still plans as usual, with no reads.
	old = body.replace("- Parent issue: #6976\n", "- Parent issue: \n")
	result = psm.classify(issue(7300, old), REPO, PIPELINE, fetch, gh)
	assert (result["outcome"], result["reason"]) == ("plan", "origin_unverified")
	assert gh.calls == [] and fetch.reads == []


def test_direct_triage_issue_is_superseded():
	result = psm.classify(TRIAGE_6977, REPO, PIPELINE, fetcher({}), FakeGh())
	assert result["outcome"] == "superseded"
	assert result["source_issue"] == 6977


@pytest.mark.parametrize("pr, reason", [
	(merged_pr(merged=False, state="open"), "pr_open"),
	(merged_pr(merged=False, state="closed"), "pr_closed_unmerged"),
	(merged_pr(head_repo="evil/fork"), "fork_head"),
	(merged_pr(head_repo=None), "fork_head"),
])
def test_pr_states_that_plan_as_usual(pr, reason):
	result = psm.classify(REISSUE_7185, REPO, PIPELINE, fetcher({6977: TRIAGE_6977}), FakeGh(pr=pr))
	assert (result["outcome"], result["reason"]) == ("plan", reason)


def test_pr_read_failure_plans_as_usual():
	gh = FakeGh()
	gh.pr = None
	result = psm.classify(REISSUE_7185, REPO, PIPELINE, fetcher({6977: TRIAGE_6977}), gh)
	assert (result["outcome"], result["reason"]) == ("plan", "pr_read_failed")


@pytest.mark.parametrize("run, expected", [
	({"status": "completed", "conclusion": "failure"}, "failed"),
	({"status": "in_progress", "conclusion": None}, "pending"),
])
def test_merged_but_check_not_passed(run, expected):
	result = psm.classify(REISSUE_7185, REPO, PIPELINE, fetcher({6977: TRIAGE_6977}), FakeGh(workflow_run=run))
	assert result["outcome"] == "merged_check_not_passed"
	assert result["check_result"] == expected
	assert result["head_ref"] == HEAD_BRANCH
	assert "plan against main" in result["facts"]
	assert HEAD_BRANCH not in result["facts"]


@pytest.mark.parametrize("gh_kwargs", [
	{"workflow_run": {}},
	{"run_meta": {"workflow_id": 77, "repository": {"full_name": "other/repo"}}},
	{"run_meta": {"workflow_id": "77", "repository": {"full_name": REPO}}},
])
def test_unknown_check_result_plans_as_usual(gh_kwargs):
	result = psm.classify(REISSUE_7185, REPO, PIPELINE, fetcher({6977: TRIAGE_6977}), FakeGh(**gh_kwargs))
	assert (result["outcome"], result["reason"]) == ("plan", "check_unknown")


@pytest.mark.parametrize("payload, expected", [
	({"total_count": 2, "check_runs": [{"status": "completed", "conclusion": "success"}] * 2}, "success"),
	({"total_count": 2, "check_runs": [{"status": "completed", "conclusion": "success"},
		{"status": "completed", "conclusion": "failure"}]}, "failed"),
	({"total_count": 3, "check_runs": [{"status": "completed", "conclusion": "success"}]}, "unknown"),
	({"total_count": 0, "check_runs": []}, "unknown"),
	({"total_count": 1, "check_runs": [{"status": "queued"}]}, "pending"),
	(None, "unknown"),
])
def test_check_run_triage_predicate(payload, expected):
	source = triage_body(check_run_id="555", check="lint")
	triage = issue(6977, source, author="owner-human", association="OWNER", labels=("ai:check-triage",))
	gh = FakeGh(check_runs=payload)
	result = psm.classify(triage, REPO, PIPELINE, fetcher({}), gh)
	assert result["check_result"] == expected
	call = gh.calls[-1]
	assert call[:3] == ["-X", "GET", f"repos/{REPO}/commits/{HEAD_SHA}/check-runs"]
	assert "check_name=lint" in call and "filter=latest" in call


def test_lineage_depth_exceeded_plans_as_usual():
	chain = {}
	for number in range(100, 100 + ftsg.ORIGIN_MAX_DEPTH + 1):
		chain[number] = issue(number, f"**⚠️ Re-issued from #{number + 1}** — stalled.")
	start = issue(99, "Re-issued by the unblock judge from #100.")
	result = psm.classify(start, REPO, PIPELINE, fetcher(chain), FakeGh())
	assert (result["outcome"], result["reason"]) == ("plan", "origin_unverified")


def test_issue_read_cap_plans_as_usual():
	refs = "\n".join(f"Re-issued from #{n}" for n in range(200, 200 + ftsg.ORIGIN_MAX_ISSUES + 1))
	issues = {n: TRIAGE_6977 for n in range(200, 210)}
	result = psm.classify(issue(99, refs), REPO, PIPELINE, fetcher(issues), FakeGh())
	assert (result["outcome"], result["reason"]) == ("plan", "origin_unverified")


def test_untrusted_source_author_plans_as_usual():
	outsider = dict(TRIAGE_6977, user={"login": "outsider"}, author_association="CONTRIBUTOR")
	result = psm.classify(REISSUE_7185, REPO, PIPELINE, fetcher({6977: outsider}), FakeGh())
	assert (result["outcome"], result["reason"]) == ("plan", "untrusted_origin")


def test_untrusted_direct_triage_issue_is_not_a_source():
	outsider = dict(TRIAGE_6977, user={"login": "outsider"}, author_association="NONE")
	gh = FakeGh()
	result = psm.classify(outsider, REPO, PIPELINE, fetcher({}), gh)
	assert result["outcome"] == "plan" and gh.calls == []


def test_human_authored_reissue_line_is_not_walked():
	human = issue(7300, "Re-issued from #6977", author="owner-human", association="OWNER")
	fetch = fetcher({6977: TRIAGE_6977})
	result = psm.classify(human, REPO, PIPELINE, fetch, FakeGh())
	assert (result["outcome"], result["reason"]) == ("plan", "no_source")
	assert fetch.reads == []


def test_failed_issue_read_plans_as_usual():
	result = psm.classify(REISSUE_7185, REPO, PIPELINE, fetcher({}), FakeGh())
	assert (result["outcome"], result["reason"]) == ("plan", "origin_unverified")


@pytest.mark.parametrize("body", [
	triage_body(marker_pr=1234),
	triage_body(repo="other/repo"),
	triage_body().replace("- **Pull request:**", "- **PR:**"),
])
def test_malformed_triage_header_is_not_a_source(body):
	triage = issue(6977, body, author="owner-human", association="OWNER", labels=("ai:check-triage",))
	result = psm.classify(REISSUE_7185, REPO, PIPELINE, fetcher({6977: triage}), FakeGh())
	assert result["outcome"] == "plan"
	assert result["reason"] == "mixed_lineage"


def test_header_after_rule_is_ignored():
	body = triage_body().replace("- **Pull request:**", "- **PR:**") + "\n- **Pull request:** https://github.com/acme/widgets/pull/6976 (`x`)"
	triage = issue(6977, body, author="owner-human", association="OWNER", labels=("ai:check-triage",))
	assert psm.parse_triage_source(triage, REPO, PIPELINE) is None


def test_two_different_triage_sources_are_ambiguous():
	other = issue(6990, triage_body(pr=6991), author="owner-human", association="OWNER", labels=("ai:check-triage",))
	start = issue(7400, "Re-issued by the unblock judge from #6977.\n- Replaces: #6990")
	result = psm.classify(start, REPO, PIPELINE, fetcher({6977: TRIAGE_6977, 6990: other}), FakeGh())
	assert (result["outcome"], result["reason"]) == ("plan", "ambiguous_source")


def test_branch_ending_at_non_triage_issue_is_mixed():
	human = issue(6000, "Please fix the widget.", author="owner-human", association="OWNER")
	start = issue(7401, "Re-issued by the unblock judge from #6000.\nRe-issued from #6977")
	result = psm.classify(start, REPO, PIPELINE, fetcher({6000: human, 6977: TRIAGE_6977}), FakeGh())
	assert (result["outcome"], result["reason"]) == ("plan", "mixed_lineage")


def test_reference_inside_prose_is_not_followed():
	start = issue(7402, "Some text. Re-issued from #6977 in passing.")
	gh = FakeGh()
	result = psm.classify(start, REPO, PIPELINE, fetcher({6977: TRIAGE_6977}), gh)
	assert result["outcome"] == "plan"
	assert gh.calls == []


def test_security_issue_is_not_walked():
	start = issue(7403, REISSUE_7185["body"], labels=("ai:security",))
	result = psm.classify(start, REPO, PIPELINE, fetcher({6977: TRIAGE_6977}), FakeGh())
	assert (result["outcome"], result["reason"]) == ("plan", "no_source")


def test_stall_reissue_chain_reaches_triage_source():
	stall = issue(7000, REISSUE_7185["body"] + "\n\n---\n\n**⚠️ Re-issued from #7185** — stalled.")
	result = psm.classify(stall, REPO, PIPELINE, fetcher({7185: REISSUE_7185, 6977: TRIAGE_6977}), FakeGh())
	assert result["outcome"] == "superseded"
	assert result["issues_read"] == [6977, 7185] or set(result["issues_read"]) == {6977, 7185}


def test_missing_pipeline_login_plans_as_usual():
	result = psm.classify(REISSUE_7185, REPO, "", fetcher({6977: TRIAGE_6977}), FakeGh())
	assert (result["outcome"], result["reason"]) == ("plan", "identity_unavailable")


def test_reissue_patterns_track_the_scope_guard_definitions():
	sources = {pattern.pattern for pattern in ftsg.ORIGIN_REFERENCE_PATTERNS}
	assert len(psm.REISSUE_REFERENCE_PATTERNS) == 3
	for pattern in psm.REISSUE_REFERENCE_PATTERNS:
		assert pattern.pattern in sources
	texts = " ".join(pattern.pattern for pattern in psm.REISSUE_REFERENCE_PATTERNS)
	assert "Accepted with this follow-up" not in texts and "Parent issue" not in texts


def test_comment_text_is_sanitised():
	body = triage_body(check="CI @team <b>")
	triage = issue(6977, body, author="owner-human", association="OWNER", labels=("ai:check-triage",))
	result = psm.classify(triage, REPO, PIPELINE, fetcher({}), FakeGh())
	assert "@team" not in result["comment_body"] and "<b>" not in result["comment_body"]


def test_cli_writes_json_and_rejects_bad_repo(tmp_path):
	meta = tmp_path / "meta.json"
	meta.write_text(json.dumps(issue(7216, "Accepted with this follow-up by the unblock judge (#7185).")))
	out = tmp_path / "out.json"
	script = REPO_ROOT / "scripts" / "plan_superseded_merged_pr.py"
	env = {"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
	proc = subprocess.run([sys.executable, "-I", "-B", str(script), "classify", "--issue-meta-file", str(meta),
		"--repo", REPO, "--pipeline-login", PIPELINE, "--out", str(out)], capture_output=True, text=True, env=env)
	assert proc.returncode == 0, proc.stderr
	assert json.loads(out.read_text())["reason"] == "not_candidate"
	assert "PLAN_SUPERSEDED_MERGED_PR classify outcome=plan reason=not_candidate" in proc.stderr
	bad = subprocess.run([sys.executable, "-I", "-B", str(script), "classify", "--issue-meta-file", str(meta),
		"--repo", "not a repo", "--out", str(out)], capture_output=True, text=True, env=env)
	assert bad.returncode == 2


# ---------------------------------------------------------------------------
# Issue #11134: `not-planned`, an answered "build nothing" decision.
# Plain loops rather than pytest.mark.parametrize for the new cases.

NP_QUESTIONS = "\n".join([
	"### Clarification needed",
	"",
	"**Q1:** Should this issue re-deliver Phase 5a?",
	"- **A** — Keep the decision. Build nothing here and close this issue as not planned (RECOMMENDED)",
	"- **B** — Re-deliver Phase 5a from the design doc",
	"- **C** — Close this issue as not planned and open a new one",
	"",
	"**Q2:** Which branch?",
	"- **A** — main (RECOMMENDED)",
	"- **B** — develop",
	"",
	"<!-- ai:clarification-questions -->",
])
NP_AUTO_ANSWER = (
	"/answer [auto-answered-by-orchestrator]\n\nAuto-answered by the orchestrator clarify-respond workflow.\n\n"
	"DECISIONS:\nQ1: A\nQ2: A\n\nRATIONALE:\nQ1: The owner already decided.\nQ2: main.\n"
)
NP_OUTPUT = "\n".join([
	"PLAN_OUTCOME: not_planned question=Q1 option=A reason=Phase 5 superseded by an owner decision of 2026-12-08",
	"PLAN_SELF_CHECK: BLOCKER: answered decision is to build nothing; close as not planned",
	"STATUS: NOT_CLEAR",
])


def np_comment(body: str, *, ts: str, author: str = PIPELINE, association: str = "OWNER", cid: int = 1) -> dict:
	return {"id": cid, "body": body, "created_at": ts, "user": {"login": author}, "author_association": association,
		"html_url": f"https://github.com/{REPO}/issues/6428#issuecomment-{cid}"}


def np_thread(answer: str = NP_AUTO_ANSWER, *, answer_author: str = PIPELINE, answer_association: str = "OWNER",
	questions_author: str = PIPELINE, questions_association: str = "OWNER") -> list[dict]:
	return [
		np_comment(NP_QUESTIONS, ts="2026-12-10T10:00:00Z", author=questions_author, association=questions_association, cid=11),
		np_comment(answer, ts="2026-12-10T11:00:00Z", author=answer_author, association=answer_association, cid=12),
	]


def np_meta(*, state: str = "open", labels=("ai:planning", "ai:orchestrator-managed")) -> dict:
	return {"number": 6428, "state": state, "labels": [{"name": name} for name in labels]}


def test_not_planned_auto_answer_picking_recommended_closes():
	result = psm.not_planned_decision(NP_OUTPUT, np_thread(), np_meta(), PIPELINE, REPO)
	assert result["outcome"] == "not_planned", result
	assert (result["question"], result["option"], result["answer_source"]) == ("Q1", "A", "auto")
	assert "Build nothing here" in result["option_text"]
	body = result["comment_body"]
	assert body.rstrip().splitlines()[-1] == "<!-- ai:plan-not-planned:v1 question=Q1 option=A -->"
	assert "Phase 5 superseded by an owner decision" in body
	assert "Should this issue re-deliver Phase 5a?" in body
	assert "RECOMMENDED option" in body
	assert f"https://github.com/{REPO}/issues/6428#issuecomment-12" in body


def test_not_planned_auto_answer_picking_non_recommended_is_refused():
	answer = NP_AUTO_ANSWER.replace("Q1: A\n", "Q1: C\n", 1)
	output = NP_OUTPUT.replace("option=A", "option=C")
	result = psm.not_planned_decision(output, np_thread(answer), np_meta(), PIPELINE, REPO)
	assert (result["outcome"], result["reason"]) == ("plan", "auto_not_recommended")


def test_not_planned_human_answer_may_pick_any_option():
	for answer in ("/answer Q1: C, Q2: A", "/answer\n\nQ1: C\nQ2: A\n"):
		output = NP_OUTPUT.replace("option=A", "option=C")
		result = psm.not_planned_decision(output, np_thread(answer), np_meta(), PIPELINE, REPO)
		assert result["outcome"] == "not_planned", (answer, result)
		assert result["answer_source"] == "human"
		assert "a person" in result["comment_body"]


def test_not_planned_refusals_fail_closed():
	other_answer = NP_AUTO_ANSWER.replace("Q1: A\n", "Q1: B\n", 1)
	cases = [
		("pick_mismatch", NP_OUTPUT, np_thread(other_answer), np_meta(), PIPELINE),
		("no_marker", "STATUS: NOT_CLEAR", np_thread(), np_meta(), PIPELINE),
		("marker_invalid", NP_OUTPUT + "\n" + NP_OUTPUT.splitlines()[0], np_thread(), np_meta(), PIPELINE),
		("marker_invalid", "PLAN_OUTCOME: not_planned question=Q1 option=AB reason=x", np_thread(), np_meta(), PIPELINE),
		("marker_invalid", "PLAN_OUTCOME: superseded", np_thread(), np_meta(), PIPELINE),
		("untrusted_answer", NP_OUTPUT, np_thread(answer_author="outsider", answer_association="CONTRIBUTOR"), np_meta(), PIPELINE),
		("no_questions", NP_OUTPUT, np_thread(questions_author="outsider", questions_association="NONE"), np_meta(), PIPELINE),
		("tracking_issue", NP_OUTPUT, np_thread(), np_meta(labels=("ai:orchestrator-tracking",)), PIPELINE),
		("terminal_label", NP_OUTPUT, np_thread(), np_meta(labels=("ai:closed",)), PIPELINE),
		("issue_not_open", NP_OUTPUT, np_thread(), np_meta(state="closed"), PIPELINE),
		("issue_not_open", NP_OUTPUT, np_thread(), None, PIPELINE),
		("identity_unavailable", NP_OUTPUT, np_thread(), np_meta(), ""),
		("no_answer", NP_OUTPUT, np_thread()[:1], np_meta(), PIPELINE),
		("option_missing", NP_OUTPUT.replace("option=A", "option=D"),
			np_thread(NP_AUTO_ANSWER.replace("Q1: A\n", "Q1: D\n", 1)), np_meta(), PIPELINE),
		# Q2's RECOMMENDED option A says nothing about building nothing.
		("option_not_no_work", NP_OUTPUT.replace("question=Q1", "question=Q2"), np_thread(), np_meta(), PIPELINE),
	]
	for reason, output, thread, meta, login in cases:
		result = psm.not_planned_decision(output, thread, meta, login, REPO)
		assert (result["outcome"], result["reason"]) == ("plan", reason), (reason, result)
		assert "comment_body" not in result


def test_not_planned_uses_the_latest_answer_and_questions_before_it():
	later = np_comment("/answer Q1: B", ts="2026-12-10T12:00:00Z", cid=13)
	result = psm.not_planned_decision(NP_OUTPUT, np_thread() + [later], np_meta(), PIPELINE, REPO)
	assert (result["outcome"], result["reason"]) == ("plan", "pick_mismatch")
	# Questions posted after the answer are not used.
	thread = list(reversed(np_thread()))
	thread[1] = dict(thread[1], created_at="2026-12-10T12:00:00Z")
	result = psm.not_planned_decision(NP_OUTPUT, thread, np_meta(), PIPELINE, REPO)
	assert (result["outcome"], result["reason"]) == ("plan", "no_questions")


def test_not_planned_comment_text_is_sanitised():
	output = NP_OUTPUT.replace("reason=Phase 5", "reason=`rm` @team <b>Phase\x07 5")
	result = psm.not_planned_decision(output, np_thread(), np_meta(), PIPELINE, REPO)
	assert result["outcome"] == "not_planned"
	reason_line = next(line for line in result["comment_body"].splitlines() if line.startswith("- Reason:"))
	for bad in ("`", "@", "<", ">", "\x07"):
		assert bad not in reason_line
	# A foreign answer URL is never shown.
	thread = np_thread()
	thread[1]["html_url"] = "https://evil.example/issues/1#issuecomment-1"
	result = psm.not_planned_decision(NP_OUTPUT, thread, np_meta(), PIPELINE, REPO)
	assert "evil.example" not in result["comment_body"]


def test_not_planned_cli_reads_paginated_comments(tmp_path):
	output = tmp_path / "output.txt"
	output.write_text(NP_OUTPUT)
	comments = tmp_path / "comments.json"
	thread = np_thread()
	comments.write_text(json.dumps(thread[:1]) + "\n" + json.dumps(thread[1:]))
	meta = tmp_path / "meta.json"
	meta.write_text(json.dumps(np_meta()))
	out = tmp_path / "out.json"
	script = REPO_ROOT / "scripts" / "plan_superseded_merged_pr.py"
	env = {"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
	proc = subprocess.run([sys.executable, "-I", "-B", str(script), "not-planned", "--output-file", str(output),
		"--comments-file", str(comments), "--issue-meta-file", str(meta), "--repo", REPO,
		"--pipeline-login", PIPELINE, "--out", str(out)], capture_output=True, text=True, env=env)
	assert proc.returncode == 0, proc.stderr
	assert json.loads(out.read_text())["outcome"] == "not_planned"
	assert "PLAN_SUPERSEDED_MERGED_PR not-planned outcome=not_planned reason=- question=Q1 option=A source=auto" in proc.stderr


def test_not_planned_option_text_needs_a_bounded_positive_no_work_phrase():
	# Review of #11134: substring matches ("no workaround", "is not planned")
	# and negated forms never count as a no-work option.
	for option_text, expected in (
		("Add retry; no workaround exists", "plan"),
		("Use the existing workflow, no workers needed", "plan"),
		("Implement now; a v2 redesign is not planned", "plan"),
		("Do not close this as not planned; implement the requested fix", "plan"),
		("Implement the fix in X and do nothing else", "plan"),
		("Build nothing more than the retry wrapper", "plan"),
		("Build nothing except the retry wrapper", "plan"),
		("Build nothing but the retry wrapper", "plan"),
		("Do nothing besides adding the flag", "plan"),
		("Implement nothing apart from the guard", "plan"),
		("No work beyond the retry wrapper", "plan"),
		("Build nothing except the retry wrapper, and close this issue as not planned", "plan"),
		("Build nothing here except the guard", "plan"),
		# The close branch must not accept an option that also asks for work.
		("Close this issue as not planned and implement the retry wrapper", "plan"),
		("Close this issue as not planned, then add a follow-up check", "plan"),
		("Implement the retry wrapper and close this issue as not planned", "plan"),
		# Unlisted verbs, "re-" forms and doubled consonants are work too.
		("Close this issue as not planned and update the retry wrapper", "plan"),
		("Migrate the poller and close this issue as not planned", "plan"),
		("Close this issue as not planned, then rewrite the parser", "plan"),
		("Close this issue as not planned after shipping the guard", "plan"),
		("Close this issue as not planned and remove the old step", "plan"),
		("Close this issue as not planned and port the helper", "plan"),
		("Close this issue as not planned; the report already covers it", "not_planned"),
		("Close this issue as not planned and open a new one", "not_planned"),
		("Already delivered by PR 123; close this issue as not planned", "not_planned"),
		("Keep it. Build nothing and close this issue as not planned", "not_planned"),
		("No work needed; close this issue as not planned", "not_planned"),
		("Do nothing.", "not_planned"),
	):
		questions = NP_QUESTIONS.replace(
			"Keep the decision. Build nothing here and close this issue as not planned", option_text, 1)
		thread = np_thread()
		thread[0] = dict(thread[0], body=questions)
		result = psm.not_planned_decision(NP_OUTPUT, thread, np_meta(), PIPELINE, REPO)
		assert result["outcome"] == expected, (option_text, result)
		if expected == "plan":
			assert result["reason"] == "option_not_no_work", (option_text, result)


def test_not_planned_accepts_the_clarify_prompt_no_work_sentence():
	# Issue #11930: the clarify prompt tells the model to start a no-work
	# option with this exact sentence and a past-tense reason. The option
	# texts of #11916, #11920 and #11922 stay refused, and a reason that uses
	# a work word as a noun ("with no code change") is refused too.
	for option_text, expected in (
		("Build nothing; close this issue as not planned. Already delivered by #10454.", "not_planned"),
		("Build nothing; close this issue as not planned. Already fixed by AUD-004 / #10722.", "not_planned"),
		("Change nothing. Keep #10564's design as it is.", "plan"),
		("Nothing. Close it as already done by #10454, with no code change.", "plan"),
		("Nothing more: close the issue as already fixed by AUD-004 / #10722, with no code change.", "plan"),
		("Build nothing; close this issue as not planned. Already delivered by #10454, with no code change.", "plan"),
	):
		questions = NP_QUESTIONS.replace(
			"Keep the decision. Build nothing here and close this issue as not planned", option_text, 1)
		assert option_text in questions
		thread = np_thread()
		thread[0] = dict(thread[0], body=questions)
		result = psm.not_planned_decision(NP_OUTPUT, thread, np_meta(), PIPELINE, REPO)
		assert result["outcome"] == expected, (option_text, result)
		if expected == "plan":
			assert result["reason"] == "option_not_no_work", (option_text, result)
		else:
			assert result["option_text"].startswith("Build nothing; close this issue as not planned."), result


def test_not_planned_reports_the_answer_id_and_refuses_without_one():
	result = psm.not_planned_decision(NP_OUTPUT, np_thread(), np_meta(), PIPELINE, REPO)
	assert result["answer_id"] == "12"
	assert result["answer_digest"] == hashlib.sha256(NP_AUTO_ANSWER.encode("utf-8")).hexdigest()
	thread = np_thread()
	thread[1] = {key: value for key, value in thread[1].items() if key != "id"}
	result = psm.not_planned_decision(NP_OUTPUT, thread, np_meta(), PIPELINE, REPO)
	assert (result["outcome"], result["reason"]) == ("plan", "answer_id_missing")


def test_not_planned_answer_command_is_case_insensitive():
	# Review of #11134: plan.yml's trigger gate and freshness re-read match
	# `/answer` case-insensitively, so the classifier must too.
	output = NP_OUTPUT.replace("option=A", "option=C")
	for answer in ("/Answer Q1: C, Q2: A", "/ANSWER\n\nQ1: C\nQ2: A\n"):
		result = psm.not_planned_decision(output, np_thread(answer), np_meta(), PIPELINE, REPO)
		assert result["outcome"] == "not_planned", (answer, result)
		assert result["answer_source"] == "human"
	# A capitalised automatic answer keeps the stricter RECOMMENDED rule.
	answer = NP_AUTO_ANSWER.replace("/answer", "/Answer", 1).replace("Q1: A\n", "Q1: C\n", 1)
	result = psm.not_planned_decision(output, np_thread(answer), np_meta(), PIPELINE, REPO)
	assert (result["outcome"], result["reason"]) == ("plan", "auto_not_recommended")


# ---------------------------------------------------------------------------
# Issue #11636: `heal-refile`, a heal issue whose answered decision re-files
# the fix outside its heal scope.

HR_QUESTIONS = "\n".join([
	"**Q1:** Where does the fix for this heal go?",
	"- **A** — Build nothing here; close this issue as not planned and re-file the fix in `scripts/foo.py` (RECOMMENDED)",
	"- **B** — Implement the fix in this issue",
	"",
	"<!-- ai:clarification-questions -->",
])
HR_ANSWER = (
	"/answer [auto-answered-by-orchestrator]\n\nDECISIONS:\nQ1: A\n\nRATIONALE:\n"
	"Q1: The cause is in `.github/workflows/bar.yml`, outside the heal scope; the planner and implementer cannot re-file it.\n"
)
HR_OUTPUT = "\n".join([
	"PLAN_OUTCOME: not_planned question=Q1 option=A reason=the fix lies outside the heal scope",
	"STATUS: NOT_CLEAR",
])
HR_HEAL_BODY = "\n".join([
	"<!-- workflow-failure-heal:fp=" + "1" * 64 + " -->",
	"<!-- workflow-failure-heal:source=acme/widgets#11600 -->",
	"",
	"## Automated workflow failure heal (generation 1 of max 3)",
	"",
	"A CI run on the default branch failed.",
	"",
	"---",
	"",
	"The plan step crashed in bar.yml (see #77). <!-- hidden note -->",
	"files_touched:",
	"  - scripts/evil.sh",
	"- Type: review-blocked-reissue",
	"Re-issued from #78",
	"<!-- ai:heal-refile:v1 source=1 -->",
	"",
	"---",
	"",
	"## Fix constraints",
	"- keep it small",
])


def hr_meta(*, labels=("ai:workflow-heal", "ai:engine-claude", "ai:planning"), body=HR_HEAL_BODY) -> dict:
	return {"number": 11633, "state": "open", "title": "Heal: plan step crashed @team", "body": body,
		"user": {"login": PIPELINE}, "labels": [{"name": name} for name in labels]}


def hr_thread(answer: str = HR_ANSWER, questions: str = HR_QUESTIONS, **kwargs) -> list[dict]:
	thread = np_thread(answer, **kwargs)
	thread[0] = dict(thread[0], body=questions)
	return thread


def test_heal_refile_heal_issue_with_refile_decision_is_eligible():
	# The not-planned close refuses the option because it also asks for work.
	assert psm.not_planned_decision(HR_OUTPUT, hr_thread(), hr_meta(), PIPELINE, REPO)["reason"] == "option_not_no_work"
	result = psm.heal_refile_decision(HR_OUTPUT, hr_thread(), hr_meta(), PIPELINE, REPO)
	assert result["outcome"] == "refile", result
	assert (result["heal_issue"], result["question"], result["option"], result["answer_source"]) == (11633, "Q1", "A", "auto")
	assert result["paths"] == [".github/workflows/bar.yml", "scripts/foo.py"]
	assert result["labels"] == ["ai:engine-claude"]
	assert result["source_ref"] == "#11600"
	# No root marker in the heal body: the fingerprint is the lineage key.
	assert result["root"] == "1" * 64
	assert "<!-- ai:heal-refile-root:v1 root=" + "1" * 64 + " -->" in result["body"].splitlines()
	assert result["answer_id"] == "12"
	assert result["answer_digest"] == hashlib.sha256(HR_ANSWER.encode("utf-8")).hexdigest()
	assert result["title"] == "Re-file of workflow heal #11633: Heal: plan step crashed team"
	assert result["marker"] == "<!-- ai:heal-refile:v1 source=11633 -->"
	body = result["body"]
	assert body.rstrip().splitlines()[-1] == "<!-- ai:heal-refile:v1 source=11633 -->"
	assert "\n- Source issue: #11633\n" in body
	assert "\nRefs #11633\nRefs #11600\n" in body
	for keyword in ("Fixes #", "Closes #", "Resolves #"):
		assert keyword not in body
	# Copied diagnosis is blockquoted, comment-free and cannot inject scope or origin lines.
	assert "> The plan step crashed in bar.yml" in body
	assert "hidden note" not in body and "Fix constraints" not in body
	assert ftsg.extract_files_touched(body) == [
		".github/workflows/bar.yml", "scripts/foo.py", "tests/**", "changelog.d/*", "agents.d/*"]
	assert ftsg.origin_references(body) == ([11633], False)
	assert body.count("ai:heal-refile:v1") == 1
	assert "Definition of fixed" in body and "outside the heal scope" in body


def test_heal_refile_skips_non_heal_and_untrusted():
	def run(**kwargs):
		meta = kwargs.pop("meta", hr_meta())
		thread = kwargs.pop("thread", hr_thread())
		output = kwargs.pop("output", HR_OUTPUT)
		return psm.heal_refile_decision(output, thread, meta, PIPELINE, REPO)

	assert run(meta=hr_meta(labels=("ai:planning",)))["reason"] == "not_heal_issue"
	untrusted = hr_thread(answer_author="outsider", answer_association="CONTRIBUTOR")
	assert run(thread=untrusted)["reason"] == "not_refile_shape:untrusted_answer"
	assert run(output="STATUS: NOT_CLEAR")["reason"] == "not_refile_shape:no_marker"
	# An option that genuinely builds nothing is the not-planned close, not a re-file.
	plain = hr_thread(questions=HR_QUESTIONS.replace(
		"Build nothing here; close this issue as not planned and re-file the fix in `scripts/foo.py`",
		"Build nothing here and close this issue as not planned"))
	assert run(thread=plain)["reason"] == "not_refile_shape:not_planned"
	assert run(meta=hr_meta(labels=("ai:workflow-heal", "ai:orchestrator-managed")))["reason"] == "integration_heal"
	tracked = HR_HEAL_BODY.replace("\n## Automated", "- **Tracking issue:** #500\n\n## Automated", 1)
	assert run(meta=hr_meta(body=tracked))["reason"] == "integration_heal"
	implement = HR_QUESTIONS.replace(
		"Build nothing here; close this issue as not planned and re-file the fix in `scripts/foo.py`",
		"Implement the fix in `a.py`")
	assert run(thread=hr_thread(questions=implement))["reason"] == "option_not_close"
	no_paths_questions = HR_QUESTIONS.replace(" in `scripts/foo.py`", " elsewhere")
	no_paths_answer = HR_ANSWER.replace("`.github/workflows/bar.yml`", "another workflow")
	assert run(thread=hr_thread(no_paths_answer, questions=no_paths_questions))["reason"] == "no_paths"
	many = " ".join(f"`scripts/f{n}.py`" for n in range(psm.HEAL_REFILE_MAX_PATHS + 1))
	assert run(thread=hr_thread(HR_ANSWER.replace("`.github/workflows/bar.yml`", many)))["reason"] == "too_many_paths"
	no_id = hr_thread()
	no_id[1] = {key: value for key, value in no_id[1].items() if key != "id"}
	assert run(thread=no_id)["reason"] == "answer_id_missing"
	for result in (run(meta=hr_meta(labels=("ai:planning",))), run(thread=untrusted)):
		assert result["outcome"] == "skip" and result["body"] == ""


def test_heal_refile_diagnosis_ignores_rules_inside_fenced_evidence():
	body = HR_HEAL_BODY.replace("A CI run on the default branch failed.",
		"A CI run on the default branch failed.\n\n```\nkey: 1\n---\nkey: 2\n```", 1)
	diagnosis = psm.heal_refile_diagnosis(body)
	assert "> The plan step crashed in bar.yml" in diagnosis
	assert "key: 2" not in diagnosis and "Fix constraints" not in diagnosis
	tilde = HR_HEAL_BODY.replace("A CI run on the default branch failed.",
		"A CI run on the default branch failed.\n\n~~~\nkey: 1\n---\nkey: 2\n~~~", 1)
	tilde_diagnosis = psm.heal_refile_diagnosis(tilde)
	assert "> The plan step crashed in bar.yml" in tilde_diagnosis and "key: 2" not in tilde_diagnosis


def test_heal_refile_root_reads_only_the_leading_header():
	copied = "<!-- workflow-failure-heal:root=" + "b" * 64 + " -->"
	body = HR_HEAL_BODY.replace("<!-- workflow-failure-heal:fp=" + "1" * 64 + " -->\n", "", 1)
	body = body.replace("The plan step crashed", copied + " The plan step crashed", 1)
	assert psm._heal_refile_root(body) == ""
	assert psm._heal_refile_root(HR_HEAL_BODY) == "1" * 64


def test_heal_refile_does_not_change_not_planned_results():
	for output, thread in ((HR_OUTPUT, hr_thread()), (NP_OUTPUT, np_thread()), (NP_OUTPUT, np_thread()[:1])):
		context: dict = {}
		plain = psm.not_planned_decision(output, thread, np_meta(), PIPELINE, REPO)
		with_context = psm.not_planned_decision(output, thread, np_meta(), PIPELINE, REPO, context=context)
		assert plain == with_context


def test_heal_refile_cli_writes_json(tmp_path):
	output = tmp_path / "output.txt"
	output.write_text(HR_OUTPUT)
	comments = tmp_path / "comments.json"
	comments.write_text(json.dumps(hr_thread()))
	meta = tmp_path / "meta.json"
	meta.write_text(json.dumps(hr_meta()))
	out = tmp_path / "out.json"
	script = REPO_ROOT / "scripts" / "plan_superseded_merged_pr.py"
	env = {"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
	proc = subprocess.run([sys.executable, "-I", "-B", str(script), "heal-refile", "--output-file", str(output),
		"--comments-file", str(comments), "--issue-meta-file", str(meta), "--repo", REPO,
		"--pipeline-login", PIPELINE, "--out", str(out)], capture_output=True, text=True, env=env)
	assert proc.returncode == 0, proc.stderr
	assert json.loads(out.read_text())["outcome"] == "refile"
	assert "PLAN_SUPERSEDED_MERGED_PR heal-refile outcome=refile reason=- paths=2" in proc.stderr


# ---------------------------------------------------------------------------
# Issue #12543: a heal decision of "build nothing" is not re-filed as new work.
# The 12541 questions comment no longer exists; option A is rebuilt from the
# text kept in #12542, and the rationale from the sentence the issue quotes.

NW_OPTION = (
	"Build nothing; close this issue as not planned. The watchdog escalated as designed: stall recovery "
	"re-issued the stalled issue with a `- Replaces: #12530` footer, the documented path for "
	"`.github/workflows/ci.yml` (`analysis/issue-pr-audit-2026-12-09.md:161`)."
)
NW_QUESTIONS = "\n".join([
	"**Q1:** What should this heal issue lead to?",
	f"- **A** — {NW_OPTION} (RECOMMENDED)",
	"- **B** — Add a footer check to `scripts/stall_recovery.sh`",
	"",
	"**Q2:** Which branch?",
	"- **A** — main (RECOMMENDED)",
	"",
	"<!-- ai:clarification-questions -->",
])
NW_ANSWER = (
	"/answer [auto-answered-by-orchestrator]\n\nDECISIONS:\nQ1: A\nQ2: A\n\nRATIONALE:\n"
	"Q1: The watchdog escalated as designed; the failing run in `.github/workflows/ci.yml` is recorded in "
	"`analysis/issue-pr-audit-2026-12-09.md:161`. The plan for this heal issue is no code change.\nQ2: main.\n"
)
NW_OUTPUT = "\n".join([
	"PLAN_OUTCOME: not_planned question=Q1 option=A reason=the watchdog escalated as designed",
	"STATUS: NOT_CLEAR",
])


def nw_meta(**kwargs) -> dict:
	return dict(hr_meta(**kwargs), number=12541)


def nw_thread(option: str = NW_OPTION, answer: str = NW_ANSWER) -> list[dict]:
	return hr_thread(answer, questions=NW_QUESTIONS.replace(NW_OPTION, option, 1))


def test_heal_refile_12541_no_work_decision_is_not_refiled():
	result = psm.not_planned_decision(NW_OUTPUT, nw_thread(), nw_meta(), PIPELINE, REPO)
	assert result["outcome"] == "not_planned", result
	assert result["answer_source"] == "auto"
	assert result["comment_body"].rstrip().splitlines()[-1] == "<!-- ai:plan-not-planned:v1 question=Q1 option=A -->"
	refile = psm.heal_refile_decision(NW_OUTPUT, nw_thread(), nw_meta(), PIPELINE, REPO)
	assert (refile["outcome"], refile["reason"]) == ("skip", "not_refile_shape:not_planned")
	# An instruction sentence keeps the refusal, and heal-refile still does not re-file.
	extra = nw_thread(NW_OPTION + " Then add a footer check.")
	result = psm.not_planned_decision(NW_OUTPUT, extra, nw_meta(), PIPELINE, REPO)
	assert (result["outcome"], result["reason"]) == ("plan", "option_not_no_work")
	refile = psm.heal_refile_decision(NW_OUTPUT, extra, nw_meta(), PIPELINE, REPO)
	assert (refile["outcome"], refile["reason"]) == ("skip", "decision_no_work")
	# Without the heal label nothing changes.
	result = psm.not_planned_decision(NW_OUTPUT, nw_thread(), np_meta(), PIPELINE, REPO)
	assert (result["outcome"], result["reason"]) == ("plan", "option_not_no_work")
	# An orchestrator-managed heal issue keeps the refusal too.
	managed = nw_meta(labels=("ai:workflow-heal", "ai:orchestrator-managed"))
	result = psm.not_planned_decision(NW_OUTPUT, nw_thread(), managed, PIPELINE, REPO)
	assert (result["outcome"], result["reason"]) == ("plan", "option_not_no_work")


def test_heal_refile_needs_a_refile_statement():
	option = "Build nothing here; close this issue as not planned. The fix belongs in `scripts/foo.py`."
	questions = HR_QUESTIONS.replace(
		"Build nothing here; close this issue as not planned and re-file the fix in `scripts/foo.py`", option)
	plain_answer = HR_ANSWER.replace(
		", outside the heal scope; the planner and implementer cannot re-file it", "")
	thread = hr_thread(plain_answer, questions=questions)
	assert psm.not_planned_decision(HR_OUTPUT, thread, hr_meta(), PIPELINE, REPO)["reason"] == "option_not_no_work"
	result = psm.heal_refile_decision(HR_OUTPUT, thread, hr_meta(), PIPELINE, REPO)
	assert (result["outcome"], result["reason"]) == ("skip", "no_refile_statement")
	# The #11633 form: outside-scope wording in the rationale only ...
	result = psm.heal_refile_decision(HR_OUTPUT, hr_thread(questions=questions), hr_meta(), PIPELINE, REPO)
	assert result["outcome"] == "refile", result
	assert result["paths"] == [".github/workflows/bar.yml", "scripts/foo.py"]
	# ... or in the question only.
	scoped_question = questions.replace("Where does the fix for this heal go?",
		"Where does the fix for this heal go? It lies outside the heal scope.")
	result = psm.heal_refile_decision(HR_OUTPUT, hr_thread(plain_answer, questions=scoped_question), hr_meta(),
		PIPELINE, REPO)
	assert result["outcome"] == "refile", result


def test_heal_refile_evidence_paths_never_become_scope():
	answer = HR_ANSWER.replace("`.github/workflows/bar.yml`",
		"`scripts/a.py` (analysis/issue-pr-audit-2026-12-09.md:161), `.github/workflows/bar.yml` and "
		"`analysis/issue-pr-audit-2026-12-09.md:161`")
	result = psm.heal_refile_decision(HR_OUTPUT, hr_thread(answer), hr_meta(), PIPELINE, REPO)
	assert result["outcome"] == "refile", result
	assert result["paths"] == [".github/workflows/bar.yml", "scripts/foo.py"]
	assert not any(path.startswith("analysis/") for path in result["paths"])
	assert psm._heal_refile_scope_paths(["`analysis/x.md` and `scripts/b.py`"]) == ["scripts/b.py"]
	# A path also named once without a citation stays.
	assert psm._heal_refile_scope_paths([
		"`scripts/a.py` (analysis/issue-pr-audit-2026-12-09.md:161); fix `scripts/a.py`"]) == ["scripts/a.py"]


def test_not_planned_heal_no_work_sentence_closes_only_when_safe():
	for option, expected in (
		("Close this issue as not planned and implement the footer check", "option_not_no_work"),
		("Build nothing; close this issue as not planned. You should add the footer check.", "option_not_no_work"),
		("Build nothing; close this issue as not planned. Fix #12541 later.", "option_not_no_work"),
		("Build nothing; close this issue as not planned. The guard for #12541 is a later fix.", "option_not_no_work"),
		("Build nothing; close this issue as not planned. Close it and add a check.", "option_not_no_work"),
		("Build nothing; close this issue as not planned and re-file the fix.", "option_not_no_work"),
		("Build nothing; close this issue as not planned. The watchdog already replaces the stalled run.", ""),
	):
		result = psm.not_planned_decision(NW_OUTPUT, nw_thread(option), nw_meta(), PIPELINE, REPO)
		if expected:
			assert (result["outcome"], result["reason"]) == ("plan", expected), (option, result)
		else:
			assert result["outcome"] == "not_planned", (option, result)
	# The rationale must say no work.
	answer = NW_ANSWER.replace(" The plan for this heal issue is no code change.", "").replace(
		"The watchdog escalated as designed", "The watchdog fired")
	result = psm.not_planned_decision(NW_OUTPUT, nw_thread(answer=answer), nw_meta(), PIPELINE, REPO)
	assert (result["outcome"], result["reason"]) == ("plan", "option_not_no_work")
	negated = NW_ANSWER.replace("The watchdog escalated as designed", "The watchdog fired").replace(
		"is no code change", "is not no code change")
	result = psm.not_planned_decision(NW_OUTPUT, nw_thread(answer=negated), nw_meta(), PIPELINE, REPO)
	assert (result["outcome"], result["reason"]) == ("plan", "option_not_no_work")
	# An automatic answer must still pick the RECOMMENDED option.
	questions = NW_QUESTIONS.replace(" (RECOMMENDED)", "", 1)
	thread = hr_thread(NW_ANSWER, questions=questions)
	result = psm.not_planned_decision(NW_OUTPUT, thread, nw_meta(), PIPELINE, REPO)
	assert (result["outcome"], result["reason"]) == ("plan", "auto_not_recommended")


def test_heal_no_work_rationale_must_be_explicit_and_not_ask_for_work():
	# No RATIONALE entry: the picked-option fallback never counts as a no-work rationale.
	bare = "/answer [auto-answered-by-orchestrator]\n\nDECISIONS:\nQ1: A\nQ2: A\n"
	result = psm.not_planned_decision(NW_OUTPUT, nw_thread(answer=bare), nw_meta(), PIPELINE, REPO)
	assert (result["outcome"], result["reason"]) == ("plan", "option_not_no_work")
	refile = psm.heal_refile_decision(NW_OUTPUT, nw_thread(answer=bare), nw_meta(), PIPELINE, REPO)
	assert (refile["outcome"], refile["reason"]) == ("skip", "no_refile_statement")
	# A rationale that also asks for work does not say plainly that nothing is built.
	asks = NW_ANSWER.replace(" The plan for this heal issue is no code change.", "").replace(
		"The watchdog escalated as designed;", "The watchdog escalated as designed, but we must add a footer check;")
	result = psm.not_planned_decision(NW_OUTPUT, nw_thread(answer=asks), nw_meta(), PIPELINE, REPO)
	assert (result["outcome"], result["reason"]) == ("plan", "option_not_no_work")


def test_heal_outside_scope_wording_wins_over_no_work_rationale():
	option = "Build nothing here; close this issue as not planned. The fix belongs in `scripts/foo.py`."
	questions = HR_QUESTIONS.replace(
		"Build nothing here; close this issue as not planned and re-file the fix in `scripts/foo.py`", option)
	answer = HR_ANSWER.replace("Q1: The cause is in", "Q1: No code change in this heal. The cause is in")
	thread = hr_thread(answer, questions=questions)
	assert psm.not_planned_decision(HR_OUTPUT, thread, hr_meta(), PIPELINE, REPO)["reason"] == "option_not_no_work"
	result = psm.heal_refile_decision(HR_OUTPUT, thread, hr_meta(), PIPELINE, REPO)
	assert result["outcome"] == "refile", result
	assert result["paths"] == [".github/workflows/bar.yml", "scripts/foo.py"]


def test_heal_no_work_rationale_clause_and_obligation_requests_fail_closed():
	base = NW_ANSWER.replace(" The plan for this heal issue is no code change.", "")
	for replacement in (
		"The watchdog escalated as designed; add a guard;",
		"The watchdog escalated as designed; we should file a new issue to harden the footer check;",
		"The watchdog escalated as designed; open a follow-up issue for the footer;",
		"The watchdog escalated as designed: add a guard;",
		"The watchdog escalated as designed, add a guard;",
		"The watchdog escalated as designed - add a guard;",
		"The watchdog escalated as designed\u2014add a guard;",
	):
		answer = base.replace("The watchdog escalated as designed;", replacement)
		result = psm.not_planned_decision(NW_OUTPUT, nw_thread(answer=answer), nw_meta(), PIPELINE, REPO)
		assert (result["outcome"], result["reason"]) == ("plan", "option_not_no_work"), (replacement, result)
		refile = psm.heal_refile_decision(NW_OUTPUT, nw_thread(answer=answer), nw_meta(), PIPELINE, REPO)
		assert refile["reason"] != "decision_no_work", (replacement, refile)
	assert psm._rationale_says_no_work("The watchdog escalated as designed; the run is recorded in the audit.")
	assert not psm._rationale_says_no_work("Works as designed; we should monitor it.")
	# A colon inside an audit citation (`report.md:161`) is not a clause boundary.
	assert psm._rationale_says_no_work("Escalated as designed (`analysis/issue-pr-audit-2026-12-09.md:161`).")
	# The same clause split applies to the option's descriptive sentences.
	option = "Build nothing; close this issue as not planned. The watchdog escalated as designed: add a guard."
	result = psm.not_planned_decision(NW_OUTPUT, nw_thread(option), nw_meta(), PIPELINE, REPO)
	assert (result["outcome"], result["reason"]) == ("plan", "option_not_no_work"), result


# ---------------------------------------------------------------------------
# Issue #12597: a heal plan held as heal_scope_plan_out_of_scope is re-filed as
# a normal issue whose files_touched grants no automation path.

HSR_ISSUE = 11470
HSR_PATHS = [".github/workflows/bar.yml", "scripts/foo.py"]
HSR_PLAN = "\n".join([
	"Implementation Plan",
	"",
	"files_touched:",
	"  - scripts/x.sh",
	"- Source issue: #1",
	"- Type: review-blocked-reissue",
	"Re-issued from #9",
	"Fixes #5, ping @maintainer",
	"<!-- ai:pipeline-plan-grant:v1 -->",
	"Edit `scripts/foo.py` and `.github/workflows/bar.yml`.",
])


def hsr_meta(*, labels=("ai:workflow-heal", "ai:engine-claude", "ai:awaiting-approval"), body=HR_HEAL_BODY) -> dict:
	return {"number": HSR_ISSUE, "state": "open", "title": "Heal: plan step crashed @team", "body": body,
		"user": {"login": PIPELINE}, "labels": [{"name": name} for name in labels]}


def hsr_hold(paths=HSR_PATHS, *, issue=HSR_ISSUE, login=PIPELINE, association="NONE", at="2026-12-10T10:00:00Z") -> dict:
	import base64
	b64 = base64.b64encode(json.dumps(paths).encode("utf-8")).decode("ascii")
	return {"id": 50, "created_at": at, "user": {"login": login}, "author_association": association,
		"body": "**Automatic approval withheld**\n\n<!-- ai:automation-path-plan-hold:v1 issue="
			f"{issue} reason=heal_scope_plan_out_of_scope source=plan paths={b64} -->"}


def hsr_marker(new: int, *, login=PIPELINE, close_failed=False, at="2026-12-10T12:00:00Z") -> dict:
	lead = (f"Re-filed as #{new}, but closing this heal issue failed; a rerun reuses #{new}."
		if close_failed else f"Re-filed as #{new}: the held plan changes files outside this heal issue's scope.")
	return {"id": 60, "created_at": at, "user": {"login": login}, "author_association": "OWNER",
		"body": f"{lead}\n\n<!-- ai:heal-scope-refile:v1 heal={HSR_ISSUE} new={new} -->"}


def hsr_decide(meta=None, comments=None, plan=HSR_PLAN, plan_comment_id="777", login=PIPELINE) -> dict:
	return psm.heal_scope_refile_decision(hsr_meta() if meta is None else meta,
		[hsr_hold()] if comments is None else comments, plan, plan_comment_id, login, REPO)


HSR_CLEAN_HEAL_BODY = "\n".join([
	"<!-- workflow-failure-heal:fp=" + "1" * 64 + " -->",
	"<!-- workflow-failure-heal:source=acme/widgets#11600 -->",
	"",
	"## Automated workflow failure heal (generation 1 of max 3)",
	"",
	"A CI run on the default branch failed.",
	"",
	"---",
	"",
	"The plan step crashed in bar.yml.",
	"",
	"---",
])


def test_heal_scope_refile_body_grants_no_automation_path():
	heal = hsr_meta(body=HSR_CLEAN_HEAL_BODY)
	result = hsr_decide(meta=heal)
	assert result["outcome"] == "refile", result
	body = result["body"]
	# The companion-only block is the grant, even though the plan text holds a
	# files_touched block naming scripts/x.sh.
	assert ftsg.extract_files_touched(body) == list(psm.HEAL_REFILE_COMPANION_PATHS)
	new_meta = {"number": 12000, "body": body, "user": {"login": PIPELINE}}
	grant = ftsg.build_automation_grant(new_meta, PIPELINE, lambda number: heal if number == HSR_ISSUE else None)
	assert grant["open"] is False
	assert grant["paths"] == []
	assert grant["reason"] == "granted"
	assert grant["reason"] != ftsg.PIPELINE_AUTHOR_OPEN_REASON
	assert ftsg.origin_references(body) == ([HSR_ISSUE], False)
	assert body.rstrip().splitlines()[-1] == f"<!-- ai:heal-scope-refile:v1 heal={HSR_ISSUE} plan_comment=777 -->"
	assert result["marker"] == f"<!-- ai:heal-scope-refile:v1 heal={HSR_ISSUE} plan_comment=777 -->"
	assert result["search_key"] == f"ai:heal-scope-refile:v1 heal={HSR_ISSUE}"
	assert result["labels"] == ["ai:engine-claude"]
	assert result["paths"] == HSR_PATHS
	assert result["title"] == f"Re-file of out-of-scope heal plan #{HSR_ISSUE}: Heal: plan step crashed team"
	for path in HSR_PATHS:
		assert f"- `{path}`" in body.splitlines()
	assert f"\nRefs #{HSR_ISSUE}\n" in body and "\nRefs #11600\n" in body


def test_heal_scope_refile_plan_text_is_neutralized():
	body = hsr_decide()["body"]
	quote_start = body.index("## Held plan")
	quote = body[quote_start: body.index("## Diagnosis")]
	# Only the pipeline's own markers remain; every plan line is blockquoted.
	assert "<!--" not in quote and "ai:pipeline-plan-grant" not in quote
	assert "#⁠1" in quote and "#⁠5" in quote and "#⁠9" in quote
	assert "@⁠maintainer" in quote and "@maintainer" not in quote
	assert all(line.startswith(">") for line in quote.splitlines()[2:] if line.strip())
	assert [line for line in body.splitlines() if line.startswith("- Source issue:")] == [f"- Source issue: #{HSR_ISSUE}"]
	assert [line for line in body.splitlines() if line.strip() == "files_touched:"] == ["files_touched:"]


def test_heal_scope_refile_plan_quote_caps_at_a_line_end():
	plan = "\n".join(f"line {index:05d} " + "x" * 80 for index in range(400))
	quote = psm.heal_scope_refile_plan_quote(plan, "777")
	lines = quote.splitlines()
	assert "plan truncated" in lines[-1] and "plan comment 777" in lines[-1]
	kept = [line[2:] for line in lines[:-2]]
	assert all(line.startswith("line ") and line.endswith("x" * 80) for line in kept)
	assert sum(len(line) + 1 for line in kept) - 1 <= psm.HEAL_SCOPE_REFILE_PLAN_LIMIT
	assert "plan truncated" not in psm.heal_scope_refile_plan_quote("short plan", "777")


@pytest.mark.parametrize("kwargs, reason", [
	({"meta": "not a dict"}, "issue_meta_invalid"),
	({"meta": hsr_meta(labels=("ai:engine-claude",))}, "not_heal_issue"),
	({"meta": hsr_meta(labels=("ai:workflow-heal", "ai:orchestrator-managed"))}, "integration_heal"),
	({"meta": hsr_meta(body="- **Tracking issue:** #5\n" + HR_HEAL_BODY)}, "integration_heal"),
	({"login": "bad login"}, "identity_unavailable"),
	({"plan_comment_id": ""}, "plan_comment_missing"),
	({"plan_comment_id": "12x"}, "plan_comment_missing"),
	({"plan": "   \n"}, "plan_text_missing"),
])
def test_heal_scope_refile_skips(kwargs, reason):
	result = hsr_decide(**kwargs)
	assert result["outcome"] == "skip"
	assert result["reason"] == reason
	assert result["body"] == ""


def test_heal_scope_refile_decision_existing_marker_files_nothing():
	result = hsr_decide(comments=[hsr_hold(), hsr_marker(11700)])
	assert result["outcome"] == "exists"
	assert result["new_issue"] == "11700" and result["existing"] == "explained"
	assert result["body"] == "" and result["title"] == ""
	# Only the close-failure note: reuse #M, the explanation is still owed.
	result = hsr_decide(comments=[hsr_hold(), hsr_marker(11700, close_failed=True)])
	assert result["outcome"] == "exists" and result["existing"] == "close_failed"
	# A forged marker from another author does not count.
	result = hsr_decide(comments=[hsr_hold(), hsr_marker(11700, login="mallory")])
	assert result["outcome"] == "refile"
	assert result["root_reused"] == ""
	# A close-failure note after an earlier-generation reuse keeps that fact.
	reused = dict(hsr_marker(11700, close_failed=True))
	reused["body"] = reused["body"].replace("<!-- ai:heal-scope-refile:v1",
		"<!-- ai:heal-scope-refile-root-reused:v1 new=11700 -->\n<!-- ai:heal-scope-refile:v1")
	result = hsr_decide(comments=[hsr_hold(), reused])
	assert (result["existing"], result["root_reused"]) == ("close_failed", "true")
	# A marker for another heal issue does not count either.
	other = dict(hsr_marker(11700), body="x\n\n<!-- ai:heal-scope-refile:v1 heal=1 new=11700 -->")
	assert hsr_decide(comments=[hsr_hold(), other])["outcome"] == "refile"


def test_heal_scope_refile_paths_come_from_the_newest_trusted_hold():
	older = hsr_hold(["scripts/old.py"], at="2026-12-09T10:00:00Z")
	newer = hsr_hold(["scripts/new.py", "bad`path"], at="2026-12-10T10:00:00Z")
	untrusted = hsr_hold(["scripts/evil.py"], login="mallory", at="2026-12-11T10:00:00Z")
	wrong_issue = hsr_hold(["scripts/other.py"], issue=1, at="2026-12-12T10:00:00Z")
	result = hsr_decide(comments=[older, newer, untrusted, wrong_issue])
	assert result["paths"] == ["scripts/new.py", "bad`path"]
	assert "- `scripts/new.py`" in result["body"].splitlines()
	assert "- `badpath`" in result["body"].splitlines()
	assert "scripts/evil.py" not in result["body"]
	# A trusted association counts too; no hold marker gives no paths, not a skip.
	member = hsr_hold(["scripts/member.py"], login="someone", association="MEMBER")
	assert hsr_decide(comments=[member])["paths"] == ["scripts/member.py"]
	result = hsr_decide(comments=[])
	assert result["outcome"] == "refile" and result["paths"] == []
	assert "_(unavailable)_" in result["body"]


def test_heal_scope_refile_root_marker_from_the_heal_header():
	body = "<!-- workflow-failure-heal:root=" + "b" * 64 + " -->\n" + HR_HEAL_BODY
	result = hsr_decide(meta=hsr_meta(body=body))
	assert result["root"] == "b" * 64
	assert "<!-- ai:heal-scope-refile-root:v1 root=" + "b" * 64 + " -->" in result["body"].splitlines()
	copy = result["root_comment"]
	assert copy.rstrip().splitlines()[-1] == f"<!-- ai:heal-scope-refile-plan:v1 heal={HSR_ISSUE} plan_comment=777 -->"
	assert "@maintainer" not in copy and "> Edit `scripts/foo.py`" in copy


def test_heal_scope_refile_cli_writes_json(tmp_path):
	meta = tmp_path / "meta.json"
	meta.write_text(json.dumps(hsr_meta()))
	comments = tmp_path / "comments.json"
	# Paginated output: two JSON arrays back to back.
	comments.write_text(json.dumps([]) + "\n" + json.dumps([hsr_hold()]))
	plan = tmp_path / "plan.txt"
	plan.write_text(HSR_PLAN)
	out = tmp_path / "out.json"
	script = REPO_ROOT / "scripts" / "plan_superseded_merged_pr.py"
	env = {"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
	args = [sys.executable, "-I", "-B", str(script), "heal-scope-refile", "--issue-meta-file", str(meta),
		"--comments-file", str(comments), "--plan-file", str(plan), "--plan-comment-id", "777", "--repo", REPO,
		"--pipeline-login", PIPELINE, "--out", str(out)]
	proc = subprocess.run(args, capture_output=True, text=True, env=env)
	assert proc.returncode == 0, proc.stderr
	assert json.loads(out.read_text())["outcome"] == "refile"
	assert "PLAN_SUPERSEDED_MERGED_PR heal-scope-refile outcome=refile reason=- paths=2" in proc.stderr
	missing = list(args)
	missing[missing.index(str(plan))] = str(tmp_path / "absent.txt")
	proc = subprocess.run(missing, capture_output=True, text=True, env=env)
	assert proc.returncode == 1
