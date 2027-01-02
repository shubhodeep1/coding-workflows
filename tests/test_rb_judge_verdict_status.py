#!/usr/bin/env python3
"""The review-blocked judge's head-bound deferral status records the base
(issue #9991, re-issued as #10243).

`_pr_judge_merge_pending_mark` (scripts/pr_checks_lib.sh, #9987) posts
`ai-review/judge-merge-pending` when the judge decides to merge but waits for
the merge lease. Stall recovery re-ran the judge on such heads again and again
(#9573 x21 on 2026-11-23). With the decision-time base in the description,
stall recovery re-runs it only when the base moved under the PR's files.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
LIB = REPO_ROOT / "scripts" / "pr_checks_lib.sh"
JUDGE = REPO_ROOT / "scripts" / "review_rb_judge.sh"
HEAD = "a" * 40
BASE = "b" * 40

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required")


def _lib(tmp_path: Path, body: str, env: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess, list[str]]:
	log = tmp_path / "calls.log"
	script = f"""
gh_retry() {{ "$@"; }}
_safe_gh_jq() {{ printf '%s\\n' "$*" >> {str(log)!r}; printf '{{}}'; }}
source {str(LIB)!r}
set +e
{body}
"""
	full_env = {"PATH": os.environ["PATH"], "PR_CHECKS_REPOSITORY": "o/r", **(env or {})}
	result = subprocess.run(["bash", "-c", script], env=full_env, capture_output=True, text=True, check=False)
	calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
	return result, calls


def test_base_sha_is_appended_to_the_description(tmp_path: Path) -> None:
	result, calls = _lib(tmp_path, f"_pr_judge_merge_pending_mark 7 {HEAD} merge {BASE}; echo rc=$?")
	assert "rc=0" in result.stdout, result.stderr
	assert f"JUDGE_MERGE_PENDING pr=7 head={HEAD} decision=merge outcome=marked reason=lease_wait" in result.stdout
	assert len(calls) == 1
	description = f"Review-blocked judge decided merge; waiting for the merge lease; base={BASE}"
	assert f"description={description} " in calls[0] + " "
	assert f"repos/o/r/statuses/{HEAD}" in calls[0]


@pytest.mark.parametrize("decision", ["merge", "merge_with_followup", "terminal"])
def test_description_stays_under_the_github_limit(tmp_path: Path, decision: str) -> None:
	result, calls = _lib(tmp_path, f"_pr_judge_merge_pending_mark 7 {HEAD} {decision} {BASE}")
	assert len(calls) == 1, result.stderr
	description = calls[0].split("description=", 1)[1].split(" -f ", 1)[0].strip()
	assert description.endswith(f"; base={BASE}")
	assert len(description) <= 140


@pytest.mark.parametrize("base", ["", "not-a-sha", "B" * 40, "b" * 39])
def test_missing_or_invalid_base_keeps_the_old_text(tmp_path: Path, base: str) -> None:
	result, calls = _lib(tmp_path, f"_pr_judge_merge_pending_mark 7 {HEAD} merge '{base}'")
	assert len(calls) == 1, result.stderr
	assert "description=Review-blocked judge decided merge; waiting for the merge lease" in calls[0]
	assert "base=" not in calls[0]


def test_judge_passes_the_freshness_base_tip() -> None:
	text = JUDGE.read_text(encoding="utf-8")
	start = text.index("# BEGIN rb-judge judge-decision lease mark (#9987)")
	end = text.index("# END rb-judge judge-decision lease mark (#9987)")
	block = text[start:end]
	assert '_pr_judge_merge_pending_mark "${PR_NUMBER}" "${RB_JUDGED_HEAD_SHA:-}" "${1:-}" "${PR_BASE_FRESHNESS_BASE_SHA:-}"' in block


def test_judge_mark_end_to_end_records_the_base(tmp_path: Path) -> None:
	text = JUDGE.read_text(encoding="utf-8")
	start = text.index("# BEGIN rb-judge judge-decision lease mark (#9987)")
	end = text.index("# END rb-judge judge-decision lease mark (#9987)")
	block_file = tmp_path / "block.sh"
	block_file.write_text(text[start:end], encoding="utf-8")
	body = f"source {str(block_file)!r}; rb_judge_mark_merge_pending merge; rb_judge_mark_merge_pending merge"
	env = {"PR_BASE_FRESHNESS_OUTCOME": "lease_wait", "PR_BASE_FRESHNESS_BASE_SHA": BASE, "REPOSITORY": "o/r",
		"PR_NUMBER": "7", "RB_JUDGED_HEAD_SHA": HEAD}
	result, calls = _lib(tmp_path, body, env)
	assert len(calls) == 1, result.stdout + result.stderr
	assert f"; base={BASE}" in calls[0]


# ---------------------------------------------------------------------------
# Issue #11092: a timed-out checks wait with final CI not green leaves a
# head-bound `waiting for final CI` mark, so the sweep dispatches final CI
# instead of re-running the judge until the review round cap labels the PR.


@pytest.mark.parametrize("decision", ["merge", "merge_with_followup", "terminal"])
def test_final_ci_kind_description_and_log(tmp_path: Path, decision: str) -> None:
	result, calls = _lib(tmp_path, f"_pr_judge_merge_pending_mark 7 {HEAD} {decision} {BASE} final_ci; echo out=$PR_JUDGE_MERGE_PENDING_OUTCOME")
	assert len(calls) == 1, result.stderr
	description = calls[0].split("description=", 1)[1].split(" -f ", 1)[0].strip()
	assert description == f"Review-blocked judge decided {decision}; waiting for final CI; base={BASE}"
	assert len(description) <= 140
	assert f"JUDGE_MERGE_PENDING pr=7 head={HEAD} decision={decision} outcome=marked reason=final_ci_wait" in result.stdout
	assert "out=marked" in result.stdout


def test_four_argument_call_keeps_the_lease_text_and_sets_the_outcome(tmp_path: Path) -> None:
	result, calls = _lib(tmp_path, f"_pr_judge_merge_pending_mark 7 {HEAD} merge {BASE}; echo out=$PR_JUDGE_MERGE_PENDING_OUTCOME")
	assert len(calls) == 1, result.stderr
	assert "waiting for the merge lease" in calls[0]
	assert "reason=lease_wait" in result.stdout and "out=marked" in result.stdout


@pytest.mark.parametrize("body, outcome", [
	(f"_pr_judge_merge_pending_mark 7 {'x' * 40} merge '' final_ci", "skipped"),
	(f"MERGE_LEASE_REVOKE_ENABLED=false; _pr_judge_merge_pending_mark 7 {HEAD} merge '' final_ci", "disabled"),
])
def test_final_ci_kind_outcome_without_a_post(tmp_path: Path, body: str, outcome: str) -> None:
	result, calls = _lib(tmp_path, body + "; echo out=$PR_JUDGE_MERGE_PENDING_OUTCOME")
	assert calls == [], result.stdout
	assert f"out={outcome}" in result.stdout


def _final_ci_wait_block(tmp_path: Path) -> Path:
	text = JUDGE.read_text(encoding="utf-8")
	start = text.index("# BEGIN rb-judge final-CI wait mark (#11092)")
	end = text.index("# END rb-judge final-CI wait mark (#11092)")
	block_file = tmp_path / "final_ci_wait.sh"
	block_file.write_text(text[start:end], encoding="utf-8")
	return block_file


WAIT_ENV = {"RB_MERGE_STATUS": "checks_not_ready", "PR_CHECKS_WAIT_OUTCOME": "timeout", "PR_CHECKS_LAST_CI_NAME": "lint",
	"PR_CHECKS_LAST_CI_STATE": "absent", "REPOSITORY": "o/r", "PR_NUMBER": "7", "RB_JUDGED_HEAD_SHA": HEAD,
	"PR_BASE_FRESHNESS_BASE_SHA": BASE, "PR_FINAL_CI_HEAD_REF_FALLBACK": "ai/issue-7"}


@pytest.mark.parametrize("final_ci, reason", [
	({"PR_FINAL_CI_OUTCOME": "dispatch_failed", "PR_FINAL_CI_REASON": ""}, "final_ci_dispatch_failed"),
	({"PR_FINAL_CI_OUTCOME": "deferred", "PR_FINAL_CI_REASON": "ci_wiring_behind"}, "final_ci_wiring_behind"),
	({"PR_FINAL_CI_OUTCOME": "deferred", "PR_FINAL_CI_REASON": "release_gate_active"}, "final_ci_release_gate"),
	({"PR_FINAL_CI_OUTCOME": "dispatched", "PR_FINAL_CI_REASON": "no_run"}, "checks_wait_timeout"),
	({}, "checks_wait_timeout"),
])
def test_timed_out_wait_marks_the_judged_head_once(tmp_path: Path, final_ci: dict, reason: str) -> None:
	block = _final_ci_wait_block(tmp_path)
	body = f"source {str(block)!r}; rb_judge_mark_final_ci_wait merge; rb_judge_mark_final_ci_wait merge"
	result, calls = _lib(tmp_path, body, {**WAIT_ENV, **final_ci})
	assert len(calls) == 1, result.stdout + result.stderr
	assert f"repos/o/r/statuses/{HEAD}" in calls[0]
	assert f"description=Review-blocked judge decided merge; waiting for final CI; base={BASE}" in calls[0]
	assert f"RB_JUDGE_MERGE_WAIT pr=7 head={HEAD} reason={reason} source=judge outcome=marked" in result.stdout


@pytest.mark.parametrize("override", [
	{"PR_CHECKS_WAIT_OUTCOME": "failed"},
	{"RB_MERGE_STATUS": "checks_failed"},
	{"PR_CHECKS_LAST_CI_STATE": "success"},
	{"PR_CHECKS_LAST_CI_STATE": "failure"},
	{"PR_CHECKS_LAST_CI_STATE": "disabled"},
	{"PR_CHECKS_LAST_CI_NAME": "none"},
	{"RB_JUDGED_HEAD_SHA": "abc"},
	{"RB_JUDGE_MERGE_PENDING_MARKED": "true"},
	# Not a branch of the repository (fork head, or unread PR): final CI can
	# never be dispatched, so the mark would park the PR past the round cap.
	{"PR_FINAL_CI_HEAD_REF_FALLBACK": ""},
	{"PR_FINAL_CI_OUTCOME": "dispatch_failed", "PR_FINAL_CI_REASON": "fork_head"},
	{"PR_FINAL_CI_OUTCOME": "dispatch_failed", "PR_FINAL_CI_REASON": "dispatch_refused"},
])
def test_no_mark_unless_the_wait_timed_out_on_a_missing_ci(tmp_path: Path, override: dict) -> None:
	block = _final_ci_wait_block(tmp_path)
	result, calls = _lib(tmp_path, f"source {str(block)!r}; rb_judge_mark_final_ci_wait merge; echo rc=$?", {**WAIT_ENV, **override})
	assert calls == [], result.stdout
	assert "rc=0" in result.stdout
	assert "RB_JUDGE_MERGE_WAIT" not in result.stdout


def test_failed_mark_post_is_logged(tmp_path: Path) -> None:
	block = _final_ci_wait_block(tmp_path)
	body = (f"source {str(block)!r}; _safe_gh_jq() {{ return 1; }}; rb_judge_mark_final_ci_wait terminal")
	result, _ = _lib(tmp_path, body, WAIT_ENV)
	assert f"RB_JUDGE_MERGE_WAIT pr=7 head={HEAD} reason=checks_wait_timeout source=judge outcome=failed" in result.stdout


@pytest.mark.parametrize("pr_json, expected", [
	('{"head": {"ref": "ai/issue-7", "repo": {"full_name": "o/r"}}}', "ai/issue-7"),
	('{"head": {"ref": "main", "repo": {"full_name": "someone/fork"}}}', ""),
	('{"head": {"ref": "ai/issue-7", "repo": null}}', ""),
	# Same-repository refs _pr_ensure_final_ci would reject: no fallback, so
	# no final-CI wait mark that would park the PR past the round cap.
	('{"head": {"ref": "fix/a+b", "repo": {"full_name": "o/r"}}}', ""),
	('{"head": {"ref": "a/../b", "repo": {"full_name": "o/r"}}}', ""),
	('{"head": {"ref": "-x", "repo": {"full_name": "o/r"}}}', ""),
	("{}", ""),
	("not json", ""),
])
def test_head_ref_fallback_reads_only_a_same_repo_head(tmp_path: Path, pr_json: str, expected: str) -> None:
	block = _final_ci_wait_block(tmp_path)
	result, calls = _lib(tmp_path, f"source {str(block)!r}; printf '[%s]\\n' \"$(rb_judge_head_ref_fallback {pr_json!r})\"",
		{"REPOSITORY": "o/r"})
	assert f"[{expected}]" in result.stdout, result.stderr
	assert calls == []


def test_both_wait_sites_mark_and_set_the_head_ref_fallback() -> None:
	text = JUDGE.read_text(encoding="utf-8")
	for kind, read in (("merge", "_pr_json"), ("terminal", "_rb_terminal_pr_json")):
		assert f'PR_FINAL_CI_HEAD_REF_FALLBACK="$(rb_judge_head_ref_fallback "${{{read}:-}}")"' in text
		wait = text.index(f'          rb_judge_mark_final_ci_wait {kind} || true')
		before = text[:wait]
		assert before.rindex('RB_MERGE_STATUS="checks_not_ready"') > before.rindex("_pr_wait_for_required_checks")
		assert text.index(f"rb_judge_route_red_checks {kind} || true", wait) > wait
	# The waits keep FINAL_CI_MERGE_RESUME_ENABLED=false (gates first): the two
	# `merge` waits plus the merge_with_followup wait (issue #12886).
	assert text.count('FINAL_CI_MERGE_RESUME_ENABLED=false _pr_wait_for_required_checks') == 3
