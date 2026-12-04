#!/usr/bin/env python3
"""The poller's close sweep closes a stale review-blocked reissue source (#10381).

`_close_sweep_reissued_ai_closed` (scripts/orchestrate_poll_process.sh) is read
from the shipped script and run with a stubbed `gh`. An open issue carrying
ai:closed whose trusted review-blocked replacement exists is closed as
"not planned"; one with an open linked PR, an active run, an in-flight phase
label, a wave label, ai:merged, a forged or missing replacement is skipped.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
POLLER = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
REPO = "o/r"


def _function(name: str) -> str:
	text = POLLER.read_text(encoding="utf-8")
	start = text.index(f"\n{name}() {{\n") + 1
	end = text.index("\n}\n", start) + 3
	return text[start:end]


def _issue(number: int, labels: list[str]) -> dict:
	return {"number": number, "labels": [{"name": name} for name in labels], "author": {"login": "pipeline-bot"}}


def _xref_issue(number: int, replaces: int, *, association: str = "OWNER", repo: str = REPO) -> dict:
	body = (
		"Refined guidance.\n\n---\n"
		f"- Replaces: #{replaces} (PR #900 closed — approach rework)\n"
		"- Type: review-blocked-reissue\n"
	)
	return {
		"event": "cross-referenced",
		"source": {
			"type": "issue",
			"issue": {
				"number": number,
				"state": "open",
				"body": body,
				"author_association": association,
				"repository_url": f"https://api.github.com/repos/{repo}",
			},
		},
	}


def _xref_pr(number: int, state: str) -> dict:
	return {
		"event": "cross-referenced",
		"source": {
			"type": "issue",
			"issue": {
				"number": number,
				"state": state,
				"body": "",
				"author_association": "OWNER",
				"repository_url": f"https://api.github.com/repos/{REPO}",
				"pull_request": {"url": f"https://api.github.com/repos/{REPO}/pulls/{number}"},
			},
		},
	}


def _run(
	issues: list[dict],
	timelines: dict[int, list[dict]],
	*,
	active: str | None = "",
	switch: str | None = None,
	list_fail: bool = False,
	close_rc: int = 0,
	extra_env: dict[str, str] | None = None,
	prelude: str = "",
) -> tuple[str, list[str]]:
	assert shutil.which("jq") is not None, "jq is required for the sweep test"
	with tempfile.TemporaryDirectory(prefix="test_close_sweep_reissued_") as td:
		tmp = Path(td)
		(tmp / "list.json").write_text(json.dumps(issues), encoding="utf-8")
		tl_dir = tmp / "tl"
		tl_dir.mkdir()
		for number, events in timelines.items():
			(tl_dir / f"{number}.json").write_text(json.dumps(events), encoding="utf-8")
		calls = tmp / "calls.log"
		calls.write_text("", encoding="utf-8")
		script = (
			"set -euo pipefail\n"
			'gh() {\n'
			'  printf \'%s\\n\' "$*" >> "${CALLS}"\n'
			'  case "$1 ${2:-}" in\n'
			'    "issue list") [ "${LIST_FAIL}" = "1" ] && return 1; cat "${LIST_FILE}" ;;\n'
			'    "issue close") return "${CLOSE_RC}" ;;\n'
			'    api*) local p="${*: -1}"; p="${p%%/timeline*}"; local n="${p##*/}";\n'
			'          [ -f "${TL_DIR}/${n}.json" ] || return 1; cat "${TL_DIR}/${n}.json" ;;\n'
			'  esac\n'
			'}\n'
			'gh_retry() { "$@"; }\n'
			'gh_retry_to_file() { local out="$1"; shift; if "$@" > "${out}"; then return 0; fi; : > "${out}"; return 1; }\n'
			'issue_has_active_workflow() { [[ " ${ACTIVE_WORKFLOW_ISSUES} " == *" $1 "* ]]; }\n'
			+ prelude
			+ _function("_close_sweep_reissued_ai_closed")
			+ "\n_close_sweep_reissued_ai_closed\n"
		)
		env = {
			"PATH": os.environ["PATH"],
			"GITHUB_REPOSITORY": REPO,
			"RUNTIME_DIR": str(tmp),
			"CALLS": str(calls),
			"LIST_FILE": str(tmp / "list.json"),
			"TL_DIR": str(tl_dir),
			"LIST_FAIL": "1" if list_fail else "0",
			"CLOSE_RC": str(close_rc),
		}
		if active is not None:
			env["ACTIVE_WORKFLOW_ISSUES"] = active
		if switch is not None:
			env["CLOSE_SWEEP_REISSUED_AI_CLOSED_ENABLED"] = switch
		if extra_env:
			env.update(extra_env)
		result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=True)
		return result.stdout, calls.read_text(encoding="utf-8").splitlines()


def _closes(calls: list[str]) -> list[str]:
	return [c for c in calls if c.startswith("issue close ")]


def _timeline_reads(calls: list[str]) -> list[str]:
	return [c for c in calls if c.startswith("api ")]


def test_stale_ai_closed_issue_with_trusted_replacement_is_closed() -> None:
	out, calls = _run([_issue(10, ["ai:closed"])], {10: [_xref_pr(9, "closed"), _xref_issue(20, 10)]})
	closes = _closes(calls)
	assert len(closes) == 1, calls
	assert closes[0].startswith("issue close 10 --repo o/r --reason not planned --comment ")
	assert "Refs #20" in closes[0]
	assert "CLOSE_MERGED_SWEEP issue=10 origin=reissued_ai_closed replacement=20 status=closed reason=reissued_replacement" in out
	assert "CLOSE_MERGED_SWEEP origin=reissued_ai_closed closed=1 skipped=0" in out
	assert not re.search(r"(?i)\b(close[sd]?|fix(e[sd])?|resolve[sd]?)\s*:?\s*#\d+", closes[0])


def test_skips_held_issues_and_reads_timeline_only_when_needed() -> None:
	issues = [
		_issue(11, ["ai:closed"]),
		_issue(12, ["ai:closed"]),
		_issue(13, ["ai:closed", "ai:implementing"]),
		_issue(14, ["ai:closed", "ai:orchestrator-managed"]),
		_issue(15, ["ai:closed"]),
		_issue(16, ["ai:closed"]),
		_issue(17, ["ai:closed", "ai:merged"]),
		_issue(18, ["ai:closed"]),
		_issue(19, ["ai:closed"]),
	]
	timelines = {
		11: [_xref_pr(30, "open"), _xref_issue(31, 11)],
		12: [_xref_issue(32, 12)],
		13: [_xref_issue(33, 13)],
		14: [_xref_issue(34, 14)],
		15: [_xref_issue(35, 15, association="NONE")],
		16: [],
		17: [_xref_issue(37, 17)],
		18: [_xref_issue(38, 180), _xref_issue(39, 18, repo="other/repo")],
	}
	out, calls = _run(issues, timelines, active="12")
	assert _closes(calls) == [], calls
	for expected in (
		"issue=11 origin=reissued_ai_closed status=skip reason=open_linked_pr pr=30",
		"issue=12 origin=reissued_ai_closed status=skip reason=run_active",
		"issue=13 origin=reissued_ai_closed status=skip reason=phase_active",
		"issue=14 origin=reissued_ai_closed status=skip reason=wave_issue",
		"issue=15 origin=reissued_ai_closed status=skip reason=no_replacement",
		"issue=16 origin=reissued_ai_closed status=skip reason=no_replacement",
		"issue=17 origin=reissued_ai_closed status=skip reason=merged_label",
		"issue=18 origin=reissued_ai_closed status=skip reason=no_replacement",
		"issue=19 origin=reissued_ai_closed status=skip reason=timeline_unreadable",
	):
		assert f"CLOSE_MERGED_SWEEP {expected}" in out, out
	reads = " ".join(_timeline_reads(calls))
	for held in ("/12/", "/13/", "/14/", "/17/"):
		assert held not in reads
	assert "CLOSE_MERGED_SWEEP origin=reissued_ai_closed closed=0 skipped=9" in out


def test_unverified_run_list_holds_the_close() -> None:
	for extra in ({"STALL_ACTIVE_SET_UNVERIFIABLE": "true"}, {"_ACTIONS_RUNS_BLOB_SOURCE": "fallback"}):
		out, calls = _run([_issue(10, ["ai:closed"])], {10: [_xref_issue(20, 10)]}, extra_env=extra)
		assert _closes(calls) == [], extra
		assert _timeline_reads(calls) == [], extra
		assert "CLOSE_MERGED_SWEEP issue=10 origin=reissued_ai_closed status=skip reason=run_unverifiable" in out, out


def test_lazy_active_set_build_keeps_unverifiable_state_in_parent_shell() -> None:
	"""With ACTIVE_WORKFLOW_ISSUES unset the sweep builds it in `$(...)`; the
	actions-runs source must be primed in the parent shell first, so a
	fallback blob still holds the close (review finding on PR #10381)."""
	prelude = (
		"_ensure_actions_runs_blob_has_self_run() { _ACTIONS_RUNS_BLOB_SOURCE=fallback; }\n"
		"build_active_issue_set() { _ACTIONS_RUNS_BLOB_SOURCE=fallback; printf ''; }\n"
	)
	out, calls = _run([_issue(10, ["ai:closed"])], {10: [_xref_issue(20, 10)]}, active=None, prelude=prelude)
	assert _closes(calls) == [], calls
	assert _timeline_reads(calls) == [], calls
	assert "CLOSE_MERGED_SWEEP issue=10 origin=reissued_ai_closed status=skip reason=run_unverifiable" in out, out


def test_close_failure_warns_and_does_not_abort() -> None:
	out, calls = _run([_issue(10, ["ai:closed"])], {10: [_xref_issue(20, 10)]}, close_rc=1)
	assert len(_closes(calls)) == 1
	assert "::warning::CLOSE_MERGED_SWEEP issue=10 origin=reissued_ai_closed replacement=20 status=skip reason=close_failed" in out


def test_switch_off_makes_no_call() -> None:
	out, calls = _run([_issue(10, ["ai:closed"])], {10: [_xref_issue(20, 10)]}, switch="FALSE")
	assert calls == []
	assert "CLOSE_MERGED_SWEEP origin=reissued_ai_closed outcome=skip reason=disabled" in out


def test_list_failure_fails_open() -> None:
	out, calls = _run([], {}, list_fail=True)
	assert _closes(calls) == []
	assert "CLOSE_MERGED_SWEEP origin=reissued_ai_closed outcome=skip reason=list_failed" in out


def test_call_site_runs_after_triage_only_kill_switch_and_before_lists() -> None:
	body = _function("close_merged_issues_sweep")
	call = body.index("_close_sweep_reissued_ai_closed || true")
	assert body.index('echo "CLOSE_MERGED_SWEEP outcome=skip reason=triage_only_disabled"') < call
	assert call < body.index('--label "ai:merged"')
	assert call < body.index('--label "ai:check-triage"')
	assert call < body.index('if [ "${count}" -eq 0 ]; then')


def test_preset_active_set_still_runs_self_check_and_rebuilds() -> None:
	"""ACTIVE_WORKFLOW_ISSUES already built from a cached (ttl_hit) blob without
	the self-run check (PERSIST_BUDGET path): the sweep still runs the check in
	the parent shell, so an unverifiable refetch holds the close, and a refetch
	that shows an active run rebuilds the set (review finding on PR #10381)."""
	held_prelude = (
		"_ensure_actions_runs_blob_has_self_run() { _ACTIONS_RUNS_SELF_CHECK_DONE=true; STALL_ACTIVE_SET_UNVERIFIABLE=true; }\n"
		"build_active_issue_set() { printf ''; }\n"
	)
	out, calls = _run(
		[_issue(10, ["ai:closed"])],
		{10: [_xref_issue(20, 10)]},
		active="",
		prelude=held_prelude,
		extra_env={"_ACTIONS_RUNS_BLOB_SOURCE": "ttl_hit"},
	)
	assert _closes(calls) == [], calls
	assert "CLOSE_MERGED_SWEEP issue=10 origin=reissued_ai_closed status=skip reason=run_unverifiable" in out, out
	rebuild_prelude = (
		"_ensure_actions_runs_blob_has_self_run() { _ACTIONS_RUNS_SELF_CHECK_DONE=true; _ACTIONS_RUNS_BLOB_SOURCE=live; }\n"
		"build_active_issue_set() { printf '10'; }\n"
	)
	out, calls = _run(
		[_issue(10, ["ai:closed"])],
		{10: [_xref_issue(20, 10)]},
		active="",
		prelude=rebuild_prelude,
		extra_env={"_ACTIONS_RUNS_BLOB_SOURCE": "ttl_hit"},
	)
	assert _closes(calls) == [], calls
	assert "CLOSE_MERGED_SWEEP issue=10 origin=reissued_ai_closed status=skip reason=run_active" in out, out
	done_prelude = (
		"_ensure_actions_runs_blob_has_self_run() { echo SELF_CHECK_CALLED; }\n"
		"build_active_issue_set() { echo REBUILT; }\n"
	)
	out, calls = _run(
		[_issue(10, ["ai:closed"])],
		{10: [_xref_issue(20, 10)]},
		active="",
		prelude=done_prelude,
		extra_env={"_ACTIONS_RUNS_SELF_CHECK_DONE": "true", "_ACTIONS_RUNS_BLOB_SOURCE": "live"},
	)
	assert "SELF_CHECK_CALLED" not in out
	assert len(_closes(calls)) == 1, calls
