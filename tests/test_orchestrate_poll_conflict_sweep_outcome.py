#!/usr/bin/env python3
"""Standalone conflict sweep outcome telemetry.

Poller run 36947018303 counted PR #5360 as "fixed" after update-branch
returned HTTP 422 and the review it dispatched did nothing: the legacy
CONFLICT_SWEEP_FIXED counter adds both update-branch successes and review
dispatches. The sweep now also logs one STANDALONE_CONFLICT_DISPATCH_OUTCOME
line per conflicted PR and one STANDALONE_CONFLICT_SWEEP_SUMMARY line per
tick. These tests run the real loop slice from
scripts/orchestrate_poll_process.sh with stubbed API helpers.

CI runs these cases through tests/test_alert_levels_human_only.py, which
collects them; keep the test names unique across both files.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
POLLER_SCRIPT = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"

HEAD_A = "a" * 40
HEAD_B = "b" * 40
HEAD_C = "c" * 40
HEAD_D = "d" * 40

LOOP_START = "for (( sidx=0; sidx<STANDALONE_COUNT; sidx++ )); do"
LOOP_END = 'echo "Standalone conflict sweep complete.'

OUTCOME_RE = re.compile(
	r"^STANDALONE_CONFLICT_DISPATCH_OUTCOME pr=(?P<pr>[0-9]+) head=(?P<head>[0-9a-f]{40}|unknown) "
	r"update_branch=(?P<update_branch>ok|failed|skipped_no_sha) dispatch=(?P<dispatch>ok|inflight|failed|not_attempted) "
	r"prior_attempts_same_head=(?P<prior>[0-9]+|unknown) resolution=(?P<resolution>pending|unresolved_same_head|branch_updated)$"
)
SUMMARY_RE = re.compile(
	r"^STANDALONE_CONFLICT_SWEEP_SUMMARY listed=(?P<listed>[0-9]+) prefiltered_draft=(?P<prefiltered_draft>[0-9]+) "
	r"skipped_integration=(?P<skipped_integration>[0-9]+) batch_clean=(?P<batch_clean>[0-9]+) "
	r"rest_fetched=(?P<rest_fetched>[0-9]+) api_updated=(?P<api_updated>[0-9]+) dispatched=(?P<dispatched>[0-9]+) "
	r"dispatch_inflight=(?P<dispatch_inflight>[0-9]+) dispatch_failed=(?P<dispatch_failed>[0-9]+) "
	r"unresolved_same_head=(?P<unresolved_same_head>[0-9]+) list_limit=3000 list_truncated=(?P<list_truncated>true|false) list_failed=(?P<list_failed>true|false)$"
)


def _require_jq_for_sweep_outcome() -> None:
	if shutil.which("jq") is None:
		raise unittest.SkipTest("jq binary not available in test environment")


def _bash_function(script: str, signature: str) -> str:
	start = script.index(signature)
	end = script.index("\n}\n", start) + 3
	return script[start:end]


def _sweep_section() -> str:
	script = POLLER_SCRIPT.read_text(encoding="utf-8")
	return script[script.index('echo "Standalone PR conflict sweep"'):script.index(LOOP_END)]


def _pr(number: int, head_ref: str, oid: str, *, base: str = "main", draft: bool = False) -> dict:
	return {"number": number, "headRefName": head_ref, "headRefOid": oid, "baseRefName": base, "isDraft": draft}


def _dirty(head_ref: str, sha: str, labels: list[str] | None = None) -> dict:
	return {
		"state": "open",
		"mergeable_state": "dirty",
		"head": {"ref": head_ref, "sha": sha},
		"labels": [{"name": name} for name in (labels or [])],
	}


def _run_sweep(
	prs: list[dict],
	pr_json: dict[int, dict],
	*,
	update_ok: tuple[int, ...] = (),
	dispatch_rc: dict[int, int] | None = None,
	clean: dict[int, str] | None = None,
	attempts_state: dict[int, str] | None = None,
	loaded: dict[int, str] | None = None,
	login: str | None = "bot",
	declare_maps: bool = True,
	resolver_blocked_state: dict[int, str] | None = None,
) -> dict:
	"""Run the real sweep loop slice; return stdout lines and call logs."""
	_require_jq_for_sweep_outcome()
	script = POLLER_SCRIPT.read_text(encoding="utf-8")
	loop = script[script.index(LOOP_START):script.index(LOOP_END)]
	helpers = (
		_bash_function(script, "_linked_pr_is_merge_queued()\n{")
		+ _bash_function(script, "_linked_pr_is_capacity_waiting()\n{")
		+ _bash_function(script, "_stall_pr_ai_hold_reason()\n{")
	)
	dispatch_rc = dispatch_rc or {}
	with tempfile.TemporaryDirectory() as tmp:
		tmp_path = Path(tmp)
		pr_dir = tmp_path / "prs"
		pr_dir.mkdir()
		for number, payload in pr_json.items():
			(pr_dir / f"{number}.json").write_text(json.dumps(payload), encoding="utf-8")
		gh_log = tmp_path / "gh.log"
		rest_log = tmp_path / "rest.log"
		tg_log = tmp_path / "tg.log"
		update_cases = "".join(f'*"pulls/{n}/update-branch"*) return 0 ;; ' for n in update_ok)
		dispatch_cases = "".join(f"{n}) return {rc} ;; " for n, rc in dispatch_rc.items())
		lines = [
			"set -euo pipefail",
			"GITHUB_REPOSITORY=o/r",
			f"GH_LOG={shlex.quote(str(gh_log))}",
			f"REST_LOG={shlex.quote(str(rest_log))}",
			f"TG_LOG={shlex.quote(str(tg_log))}",
			f"PR_DIR={shlex.quote(str(pr_dir))}",
			"tg_send_msg() { printf '%s\\n' \"${2:-}\" >> \"${TG_LOG}\"; printf 1; }",
			'gh_retry() { "$@"; }',
			"_gh_url() { printf 'https://github.com/o/r/%s' \"$1\"; }",
			'_safe_gh_jq() { printf \'%s\\n\' "$1" >> "${REST_LOG}"; local f="${PR_DIR}/${1##*/}.json"; if [ -f "${f}" ]; then cat "${f}"; fi; }',
			'gh() { printf \'%s\\n\' "$*" >> "${GH_LOG}"; case "$*" in ' + update_cases + "esac; return 1; }",
			'_dispatch_review_for_conflicts() { echo "DISPATCH pr=$1"; case "$1" in ' + dispatch_cases + "esac; return 1; }",
			'_standalone_conflict_count_attempt() { echo "COUNT pr=$1 head=$2 rc=$3"; }',
			"declare -A _STANDALONE_CLEAN_PRS=()",
			f"STANDALONE_PRS={shlex.quote(json.dumps(prs))}",
			f"STANDALONE_COUNT={len(prs)}",
			# Like the existing sliced harnesses, only the legacy counter is predefined.
			"CONFLICT_SWEEP_FIXED=0",
		]
		if login is not None:
			lines.append(f"UNBLOCK_TRUSTED_LOGIN={shlex.quote(login)}")
		if declare_maps:
			lines.append("declare -A _STANDALONE_CONFLICT_ATTEMPTS_STATE=()")
			lines.append("declare -A _STANDALONE_CONFLICT_STATE_LOADED=()")
			lines.append("declare -A _STANDALONE_RESOLVER_BLOCKED_STATE=()")
		for number, oid in (clean or {}).items():
			lines.append(f'_STANDALONE_CLEAN_PRS["{number}"]={shlex.quote(oid)}')
		for number, raw in (attempts_state or {}).items():
			lines.append(f'_STANDALONE_CONFLICT_ATTEMPTS_STATE["{number}"]={shlex.quote(raw)}')
		for number, value in (loaded or {}).items():
			lines.append(f'_STANDALONE_CONFLICT_STATE_LOADED["{number}"]={shlex.quote(value)}')
		for number, raw in (resolver_blocked_state or {}).items():
			lines.append(f'_STANDALONE_RESOLVER_BLOCKED_STATE["{number}"]={shlex.quote(raw)}')
		harness = tmp_path / "harness.sh"
		harness.write_text("\n".join(lines) + "\n" + helpers + loop + 'echo "FIXED=${CONFLICT_SWEEP_FIXED}"\n', encoding="utf-8")
		result = subprocess.run(["bash", str(harness)], capture_output=True, text=True, check=False)
		assert result.returncode == 0, result.stderr
		out = result.stdout.splitlines()
		outcomes = {}
		for line in out:
			if line.startswith("STANDALONE_CONFLICT_DISPATCH_OUTCOME "):
				match = OUTCOME_RE.match(line)
				assert match, line
				assert match["pr"] not in outcomes, line
				outcomes[match["pr"]] = match.groupdict()
		summaries = [line for line in out if line.startswith("STANDALONE_CONFLICT_SWEEP_SUMMARY ")]
		assert len(summaries) == 1, out
		summary = SUMMARY_RE.match(summaries[0])
		assert summary, summaries[0]
		return {
			"out": out,
			"outcomes": outcomes,
			"summary": summary.groupdict(),
			"gh": gh_log.read_text(encoding="utf-8").splitlines() if gh_log.exists() else [],
			"rest": rest_log.read_text(encoding="utf-8").splitlines() if rest_log.exists() else [],
		}


def test_sweep_outcome_update_branch_and_dispatch_outcomes():
	prs = [
		_pr(7, "ai/issue-7", HEAD_A),
		_pr(8, "ai/issue-8", HEAD_B),
		_pr(9, "ai/issue-9", HEAD_C),
		_pr(10, "ai/issue-10", HEAD_D),
	]
	pr_json = {
		7: _dirty("ai/issue-7", HEAD_A),
		8: _dirty("ai/issue-8", HEAD_B),
		9: _dirty("ai/issue-9", HEAD_C),
		10: _dirty("ai/issue-10", HEAD_D),
	}
	result = _run_sweep(prs, pr_json, update_ok=(7,), dispatch_rc={8: 0, 9: 2, 10: 1})
	outcomes = result["outcomes"]
	assert outcomes["7"] == {"pr": "7", "head": HEAD_A, "update_branch": "ok", "dispatch": "not_attempted", "prior": "unknown", "resolution": "branch_updated"}
	assert (outcomes["8"]["update_branch"], outcomes["8"]["dispatch"], outcomes["8"]["resolution"]) == ("failed", "ok", "pending")
	assert (outcomes["9"]["update_branch"], outcomes["9"]["dispatch"]) == ("failed", "inflight")
	assert (outcomes["10"]["update_branch"], outcomes["10"]["dispatch"]) == ("failed", "failed")
	assert "DISPATCH pr=7" not in result["out"]
	# Existing behaviour pinned: the legacy "Fixed" count still adds the
	# update-branch success and the ok dispatch, nothing else.
	assert "FIXED=2" in result["out"]
	# Existing attempt counting is unchanged: ok and failed dispatches count, inflight does not.
	assert f"COUNT pr=8 head={HEAD_B} rc=0" in result["out"]
	assert f"COUNT pr=10 head={HEAD_D} rc=1" in result["out"]
	assert not any(line.startswith("COUNT pr=9 ") for line in result["out"])
	summary = result["summary"]
	assert summary["listed"] == "4" and summary["rest_fetched"] == "4"
	assert (summary["api_updated"], summary["dispatched"], summary["dispatch_inflight"], summary["dispatch_failed"]) == ("1", "1", "1", "1")
	assert summary["unresolved_same_head"] == "0" and summary["list_truncated"] == "false"


def test_sweep_outcome_missing_head_sha_skips_update_branch():
	prs = [_pr(11, "ai/issue-11", HEAD_A)]
	result = _run_sweep(prs, {11: _dirty("ai/issue-11", "")}, dispatch_rc={11: 0})
	outcome = result["outcomes"]["11"]
	assert (outcome["head"], outcome["update_branch"], outcome["dispatch"]) == ("unknown", "skipped_no_sha", "ok")
	assert outcome["prior"] == "unknown" and outcome["resolution"] == "pending"
	assert not any("update-branch" in call for call in result["gh"])


def test_sweep_outcome_same_head_trusted_marker_is_unresolved():
	prs = [_pr(12, "ai/issue-12", HEAD_A)]
	result = _run_sweep(
		prs,
		{12: _dirty("ai/issue-12", HEAD_A)},
		dispatch_rc={12: 0},
		attempts_state={12: f"55|bot|{HEAD_A}|2|0"},
		loaded={12: "1"},
	)
	outcome = result["outcomes"]["12"]
	assert outcome["prior"] == "2" and outcome["resolution"] == "unresolved_same_head"
	assert result["summary"]["unresolved_same_head"] == "1"


def test_sweep_outcome_newer_untrusted_marker_does_not_shadow_trusted_one():
	prs = [_pr(13, "ai/issue-13", HEAD_A)]
	result = _run_sweep(
		prs,
		{13: _dirty("ai/issue-13", HEAD_A)},
		dispatch_rc={13: 1},
		attempts_state={13: f"60|intruder|{HEAD_A}|0|0\n55|bot|{HEAD_A}|3|1"},
		loaded={13: "1"},
	)
	assert result["outcomes"]["13"]["prior"] == "3"
	assert result["outcomes"]["13"]["resolution"] == "unresolved_same_head"


def test_sweep_outcome_partial_window_is_unknown_even_with_trusted_marker():
	# Issue #8847: partial state is reported as unknown / pending, never inferred.
	prs = [_pr(18, "ai/issue-18", HEAD_A)]
	result = _run_sweep(
		prs,
		{18: _dirty("ai/issue-18", HEAD_A)},
		dispatch_rc={18: 0},
		attempts_state={18: f"55|bot|{HEAD_A}|3|1"},
		loaded={18: "partial"},
	)
	assert (result["outcomes"]["18"]["prior"], result["outcomes"]["18"]["resolution"]) == ("unknown", "pending")
	assert result["summary"]["unresolved_same_head"] == "0"


def test_sweep_outcome_untrusted_or_other_head_markers_do_not_count():
	prs = [_pr(14, "ai/issue-14", HEAD_A), _pr(15, "ai/issue-15", HEAD_B), _pr(16, "ai/issue-16", HEAD_C)]
	pr_json = {14: _dirty("ai/issue-14", HEAD_A), 15: _dirty("ai/issue-15", HEAD_B), 16: _dirty("ai/issue-16", HEAD_C)}
	result = _run_sweep(
		prs,
		pr_json,
		dispatch_rc={14: 0, 15: 0, 16: 0},
		attempts_state={
			14: f"60|intruder|{HEAD_A}|9|0",
			15: f"61|intruder|{HEAD_B}|9|0",
			16: f"62|bot|{HEAD_A}|5|1",
		},
		loaded={14: "1", 15: "partial", 16: "1"},
	)
	outcomes = result["outcomes"]
	# Whole thread seen, no trusted marker: no earlier attempts.
	assert (outcomes["14"]["prior"], outcomes["14"]["resolution"]) == ("0", "pending")
	# Truncated window, no trusted marker: the count may have scrolled out.
	assert (outcomes["15"]["prior"], outcomes["15"]["resolution"]) == ("unknown", "pending")
	# Trusted marker for another head: the count restarts on this head.
	assert (outcomes["16"]["prior"], outcomes["16"]["resolution"]) == ("0", "pending")
	assert result["summary"]["unresolved_same_head"] == "0"


def test_sweep_outcome_state_or_login_missing_is_unknown():
	prs = [_pr(17, "ai/issue-17", HEAD_A)]
	pr_json = {17: _dirty("ai/issue-17", HEAD_A)}
	marker = {17: f"55|bot|{HEAD_A}|4|0"}
	for kwargs in (
		{"attempts_state": marker},  # state never loaded for this PR
		{"attempts_state": marker, "loaded": {17: "1"}, "login": None},  # login not resolved yet
		{"attempts_state": marker, "loaded": {17: "1"}, "login": ""},
		{"declare_maps": False, "login": None},  # maps absent, as in older sliced harnesses
	):
		result = _run_sweep(prs, pr_json, dispatch_rc={17: 0}, **kwargs)
		outcome = result["outcomes"]["17"]
		assert (outcome["prior"], outcome["resolution"]) == ("unknown", "pending"), kwargs
		assert result["summary"]["unresolved_same_head"] == "0"


def test_sweep_outcome_prefilters_are_counted_without_rest_reads():
	prs = [
		_pr(20, "claude/fix-20", HEAD_A, draft=True),
		_pr(21, "orchestrator/project-21", HEAD_B),
		_pr(22, "ai/issue-22", HEAD_C, base="orchestrator/project-99"),
		_pr(23, "ai/issue-23", HEAD_D),
		_pr(24, "ai/issue-24", HEAD_A),
		_pr(25, "ai/issue-25", HEAD_B),
	]
	pr_json = {
		20: _dirty("claude/fix-20", HEAD_A),
		24: {"state": "open", "mergeable_state": "clean", "head": {"ref": "ai/issue-24", "sha": HEAD_A}, "labels": []},
		25: _dirty("ai/issue-25", HEAD_B),
	}
	result = _run_sweep(prs, pr_json, clean={23: HEAD_D}, dispatch_rc={25: 2})
	assert result["rest"] == ["repos/o/r/pulls/24", "repos/o/r/pulls/25"]
	assert not any(call.endswith("/pulls/20") for call in result["rest"])
	assert set(result["outcomes"]) == {"25"}
	assert result["summary"] == {
		"listed": "6",
		"prefiltered_draft": "1",
		"skipped_integration": "2",
		"batch_clean": "1",
		"rest_fetched": "2",
		"api_updated": "0",
		"dispatched": "0",
		"dispatch_inflight": "1",
		"dispatch_failed": "0",
		"unresolved_same_head": "0",
		"list_truncated": "false",
		"list_failed": "false",
	}


def test_sweep_outcome_empty_list_summary():
	result = _run_sweep([], {})
	assert result["outcomes"] == {}
	assert result["summary"]["listed"] == "0"
	assert all(value == "0" for key, value in result["summary"].items() if key not in ("listed", "list_truncated", "list_failed"))
	assert result["summary"]["list_truncated"] == "false"


def _run_summary_block(standalone_count: str, list_failed: str | None = None) -> str:
	script = POLLER_SCRIPT.read_text(encoding="utf-8")
	end = script.index(LOOP_END)
	block = script[script.index('CONFLICT_SWEEP_LISTED="${STANDALONE_COUNT:-}"', script.index(LOOP_START)):end]
	body = "set -euo pipefail\n" + (f"STANDALONE_COUNT={shlex.quote(standalone_count)}\n" if standalone_count else "")
	if list_failed is not None:
		body += f"_conflict_sweep_list_failed={shlex.quote(list_failed)}\n"
	body += block
	result = subprocess.run(["bash", "-c", body], capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	return result.stdout.strip()


def test_sweep_outcome_summary_flags_truncation_at_list_limit():
	for count, listed, truncated in (("3000", "3000", "true"), ("3500", "3500", "true"), ("2999", "2999", "false"), ("", "0", "false"), ("null", "0", "false")):
		match = SUMMARY_RE.match(_run_summary_block(count))
		assert match, count
		assert (match["listed"], match["list_truncated"]) == (listed, truncated), count
		assert match["list_failed"] == "false", count


def test_sweep_outcome_summary_reports_failed_list_read():
	match = SUMMARY_RE.match(_run_summary_block("0", list_failed="true"))
	assert match
	assert (match["listed"], match["list_failed"]) == ("0", "true")
	script = POLLER_SCRIPT.read_text(encoding="utf-8")
	fetch = script[script.index('_conflict_sweep_list_failed="false"'):script.index('STANDALONE_COUNT="$(echo "${STANDALONE_PRS}" | jq')]
	assert 'if ! STANDALONE_PRS="$(gh_retry gh pr list' in fetch
	assert 'STANDALONE_PRS="[]"' in fetch and '_conflict_sweep_list_failed="true"' in fetch


def test_sweep_outcome_static_contract():
	section = _sweep_section()
	script = POLLER_SCRIPT.read_text(encoding="utf-8")
	# Legacy counter and its line are unchanged.
	assert 'echo "Standalone conflict sweep complete. Fixed: ${CONFLICT_SWEEP_FIXED}."' in script
	assert section.count("CONFLICT_SWEEP_FIXED=$(( CONFLICT_SWEEP_FIXED + 1 ))") == 2
	# The summary's list_limit mirrors the gh pr list limit.
	assert "--limit 3000" in section and "list_limit=3000" in section
	# Outcome values are sanitised: only enums, integers and a 40-hex head.
	for line in section.splitlines():
		if 'echo "STANDALONE_CONFLICT_DISPATCH_OUTCOME' in line or 'echo "STANDALONE_CONFLICT_SWEEP_SUMMARY' in line:
			assert "S_HEAD_REF" not in line and "S_HEAD}" not in line and "S_HEAD_SHA" not in line, line
	for value in re.findall(r'_conflict_sweep_update_branch="([^"]*)"', section):
		assert re.fullmatch(r"ok|failed|skipped_no_sha", value), value
	for value in re.findall(r'_conflict_sweep_dispatch="([^"]*)"', section):
		assert re.fullmatch(r"ok|inflight|failed|not_attempted", value), value
	for value in re.findall(r'_conflict_sweep_resolution="([^"]*)"', section):
		assert re.fullmatch(r"pending|unresolved_same_head|branch_updated", value), value
	# Issue #12283: the resolver-blocked skip line carries only the PR number
	# and fixed tokens.
	skip_lines = [line.strip() for line in section.splitlines() if "reason=resolver_blocked" in line and "echo" in line]
	assert skip_lines == ['echo "STANDALONE_CONFLICT_STUCK pr=${S_PR} outcome=skip reason=resolver_blocked"'], skip_lines
	# Outcome telemetry never resolves the login itself (that may call the API).
	loop = script[script.index(LOOP_START):script.index(LOOP_END)]
	code = [line for line in loop.splitlines() if not line.lstrip().startswith("#")]
	assert not any("unblock_trusted_login" in line for line in code)


# ---------------------------------------------------------------------------
# Issue #12283: the sweep skips Stage 2 for a head the resolver answered
# BLOCKED on (ai:resolver-blocked:v1 marker), and only then.
# ---------------------------------------------------------------------------

REVIEW_FAILED_LABEL = "ai:review-autofix-failed"
RB_SKIP_LINE_PREFIX = "STANDALONE_CONFLICT_STUCK pr="


def _rb_row(login: str, head: str, age_seconds: int) -> str:
	return f"{login}|{head}|{int(time.time()) - age_seconds}"


def _rb_skip_lines(result: dict) -> list[str]:
	return [line for line in result["out"] if line.startswith(RB_SKIP_LINE_PREFIX) and line.endswith("reason=resolver_blocked")]


def test_sweep_outcome_resolver_blocked_current_head_skips_dispatch():
	prs = [_pr(30, "ai/issue-30", HEAD_A)]
	result = _run_sweep(
		prs,
		{30: _dirty("ai/issue-30", HEAD_A, [REVIEW_FAILED_LABEL])},
		dispatch_rc={30: 0},
		loaded={30: "1"},
		resolver_blocked_state={30: _rb_row("bot", HEAD_A, 3600)},
	)
	assert "DISPATCH pr=30" not in result["out"]
	assert not any(line.startswith("COUNT pr=30 ") for line in result["out"])
	assert _rb_skip_lines(result) == ["STANDALONE_CONFLICT_STUCK pr=30 outcome=skip reason=resolver_blocked"]
	outcome = result["outcomes"]["30"]
	assert (outcome["update_branch"], outcome["dispatch"], outcome["resolution"]) == ("failed", "not_attempted", "pending")
	assert outcome["prior"] == "0"
	# Stage 1 still ran first.
	assert any("pulls/30/update-branch" in call for call in result["gh"])
	summary = result["summary"]
	assert (summary["dispatched"], summary["dispatch_inflight"], summary["dispatch_failed"]) == ("0", "0", "0")
	assert "FIXED=0" in result["out"]


def test_sweep_outcome_resolver_blocked_newest_trusted_marker_decides():
	# A newer marker from another author does not shadow the trusted one, and
	# only the newest trusted marker counts (an older one for this head does not).
	prs = [_pr(31, "ai/issue-31", HEAD_A), _pr(32, "ai/issue-32", HEAD_B)]
	pr_json = {31: _dirty("ai/issue-31", HEAD_A, [REVIEW_FAILED_LABEL]), 32: _dirty("ai/issue-32", HEAD_B, [REVIEW_FAILED_LABEL])}
	result = _run_sweep(
		prs,
		pr_json,
		dispatch_rc={31: 0, 32: 0},
		loaded={31: "1", 32: "1"},
		resolver_blocked_state={
			31: _rb_row("intruder", HEAD_C, 60) + "\n" + _rb_row("bot", HEAD_A, 7200),
			32: _rb_row("bot", HEAD_C, 60) + "\n" + _rb_row("bot", HEAD_B, 7200),
		},
	)
	assert "DISPATCH pr=31" not in result["out"]
	assert "DISPATCH pr=32" in result["out"]
	assert _rb_skip_lines(result) == ["STANDALONE_CONFLICT_STUCK pr=31 outcome=skip reason=resolver_blocked"]


def test_sweep_outcome_resolver_blocked_expired_or_other_head_dispatches():
	labelled = {33: _dirty("ai/issue-33", HEAD_A, [REVIEW_FAILED_LABEL])}
	prs = [_pr(33, "ai/issue-33", HEAD_A)]
	fresh = {33: _rb_row("bot", HEAD_A, 3600)}
	cases = [
		("older head", dict(pr_json=labelled, loaded={33: "1"}, resolver_blocked_state={33: _rb_row("bot", HEAD_B, 3600)})),
		("other author", dict(pr_json=labelled, loaded={33: "1"}, resolver_blocked_state={33: _rb_row("intruder", HEAD_A, 3600)})),
		("malformed row", dict(pr_json=labelled, loaded={33: "1"}, resolver_blocked_state={33: f"bot|{HEAD_A}|not-a-time"})),
		("partial window", dict(pr_json=labelled, loaded={33: "partial"}, resolver_blocked_state=fresh)),
		("state not loaded", dict(pr_json=labelled, resolver_blocked_state=fresh)),
		("empty login", dict(pr_json=labelled, loaded={33: "1"}, login="", resolver_blocked_state=fresh)),
		("unset login", dict(pr_json=labelled, loaded={33: "1"}, login=None, resolver_blocked_state=fresh)),
		("label missing", dict(pr_json={33: _dirty("ai/issue-33", HEAD_A)}, loaded={33: "1"}, resolver_blocked_state=fresh)),
		("older than 24h", dict(pr_json=labelled, loaded={33: "1"}, resolver_blocked_state={33: _rb_row("bot", HEAD_A, 86400 + 60)})),
		("no marker", dict(pr_json=labelled, loaded={33: "1"})),
		("maps undeclared", dict(pr_json=labelled, declare_maps=False)),
	]
	for name, kwargs in cases:
		pr_json = kwargs.pop("pr_json")
		result = _run_sweep(prs, pr_json, dispatch_rc={33: 0}, **kwargs)
		assert "DISPATCH pr=33" in result["out"], name
		assert f"COUNT pr=33 head={HEAD_A} rc=0" in result["out"], name
		assert _rb_skip_lines(result) == [], name
		assert result["outcomes"]["33"]["dispatch"] == "ok", name
		assert "FIXED=1" in result["out"], name


def test_sweep_outcome_resolver_blocked_update_branch_wins():
	prs = [_pr(34, "ai/issue-34", HEAD_A)]
	result = _run_sweep(
		prs,
		{34: _dirty("ai/issue-34", HEAD_A, [REVIEW_FAILED_LABEL])},
		update_ok=(34,),
		dispatch_rc={34: 0},
		loaded={34: "1"},
		resolver_blocked_state={34: _rb_row("bot", HEAD_A, 3600)},
	)
	outcome = result["outcomes"]["34"]
	assert (outcome["update_branch"], outcome["dispatch"], outcome["resolution"]) == ("ok", "not_attempted", "branch_updated")
	assert _rb_skip_lines(result) == []
	assert "DISPATCH pr=34" not in result["out"]
	assert "FIXED=1" in result["out"]


def _rb_jq_filter() -> str:
	script = POLLER_SCRIPT.read_text(encoding="utf-8")
	start = script.index("STANDALONE_RESOLVER_BLOCKED_JQ='") + len("STANDALONE_RESOLVER_BLOCKED_JQ='")
	return script[start:script.index("'", start)]


def _rb_run_jq(nodes: list[dict], num: int) -> list[str]:
	response = {"data": {"repository": {f"p{num}": {"comments": {"pageInfo": {"hasPreviousPage": False}, "nodes": nodes}}}}}
	result = subprocess.run(
		["jq", "-r", "--arg", "key", f"p{num}", "--argjson", "num", str(num), _rb_jq_filter()],
		input=json.dumps(response),
		capture_output=True,
		text=True,
		check=False,
	)
	assert result.returncode == 0, result.stderr
	return result.stdout.splitlines()


def _rb_marker(pr: str, head: str, reason: str = "semantic_conflict") -> str:
	return f"<!-- ai:resolver-blocked:v1 pr={pr} head={head} reason={reason} -->"


def test_sweep_outcome_resolver_blocked_marker_jq_contract():
	_require_jq_for_sweep_outcome()
	t1, t2 = "2026-12-27T15:16:00Z", "2026-12-27T15:45:00Z"
	e1 = int(dt.datetime(2026, 12, 27, 15, 16, tzinfo=dt.timezone.utc).timestamp())
	e2 = int(dt.datetime(2026, 12, 27, 15, 45, tzinfo=dt.timezone.utc).timestamp())

	def node(body: str, login: str = "bot", created: str | None = t1) -> dict:
		item = {"body": body, "databaseId": 1, "author": {"login": login}}
		if created is not None:
			item["createdAt"] = created
		return item

	valid = "**AI conflict resolver stopped**\n\nText.\n\n" + _rb_marker("40", HEAD_A) + "\n"
	# A valid line-of-its-own marker (also last in the body, and before CRLF).
	assert _rb_run_jq([node(valid)], 40) == [f"bot|{HEAD_A}|{e1}"]
	assert _rb_run_jq([node("x\n" + _rb_marker("40", HEAD_A))], 40) == [f"bot|{HEAD_A}|{e1}"]
	assert _rb_run_jq([node(_rb_marker("40", HEAD_A) + "\r\nmore")], 40) == [f"bot|{HEAD_A}|{e1}"]
	# Every author is kept (trust is applied in the loop); invalid logins are dropped.
	assert _rb_run_jq([node(valid, login="intruder")], 40) == [f"intruder|{HEAD_A}|{e1}"]
	assert _rb_run_jq([node(valid, login="bad login|x")], 40) == []
	# Rejected marker forms.
	for body in (
		_rb_marker("40", "unknown"),
		_rb_marker("none", HEAD_A),
		_rb_marker("41", HEAD_A),
		_rb_marker("40", HEAD_A, reason="other"),
		_rb_marker("40", HEAD_A.upper()),
		"see " + _rb_marker("40", HEAD_A),
		"  " + _rb_marker("40", HEAD_A),
		"`" + _rb_marker("40", HEAD_A) + "`",
		"no marker here",
	):
		assert _rb_run_jq([node(body)], 40) == [], body
	# createdAt missing or unparseable: no row.
	assert _rb_run_jq([node(valid, created=None)], 40) == []
	assert _rb_run_jq([node(valid, created="yesterday")], 40) == []
	# The last valid marker line in one body wins.
	both = _rb_marker("40", HEAD_B) + "\ntext\n" + _rb_marker("40", HEAD_A)
	assert _rb_run_jq([node(both)], 40) == [f"bot|{HEAD_A}|{e1}"]
	# Newest first (GraphQL returns comments oldest first).
	rows = _rb_run_jq([node(_rb_marker("40", HEAD_B)), node("plain"), node(_rb_marker("40", HEAD_A), created=t2)], 40)
	assert rows == [f"bot|{HEAD_A}|{e2}", f"bot|{HEAD_B}|{e1}"]
	# Missing or malformed comment data never fails the filter.
	assert _rb_run_jq([], 40) == []
	assert _rb_run_jq([{"body": None, "author": None, "createdAt": t1}], 40) == []

	script = POLLER_SCRIPT.read_text(encoding="utf-8")
	section = _sweep_section()
	# createdAt comes from the existing batch request (no new call).
	assert "nodes { body databaseId createdAt author { login } }" in section
	assert section.count('-f query="${_standalone_query}"') == 1
	assert '"${STANDALONE_RESOLVER_BLOCKED_JQ}"' in section
	# The login is resolved once before the loop, only when a marker-bearing PR
	# was read in full and is not batch-clean.
	guard = 'if [ "${_standalone_rb_need_login}" = "true" ]; then\n\tunblock_trusted_login >/dev/null 2>&1 || true\nfi'
	assert 'for _standalone_rb_key in "${!_STANDALONE_RESOLVER_BLOCKED_STATE[@]}"; do' in section
	assert '[ -z "${_STANDALONE_CLEAN_PRS["${_standalone_rb_key}"]:-}" ]' in section
	assert guard in section
	assert script.index(guard) < script.index(LOOP_START)
	# The skip checks the label and the 24-hour window.
	loop = script[script.index(LOOP_START):script.index(LOOP_END)]
	assert '"ai:review-autofix-failed"' in loop and "-lt 86400" in loop


def _rb_load_unblock_scan():
	path = REPO_ROOT / "scripts" / "unblock_scan.py"
	scripts_dir = str(REPO_ROOT / "scripts")
	if scripts_dir not in sys.path:
		sys.path.insert(0, scripts_dir)
	spec = importlib.util.spec_from_file_location("unblock_scan_sweep_outcome_12283", path)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def test_sweep_outcome_resolver_blocked_pr_is_unblock_judge_candidate():
	scan = _rb_load_unblock_scan()
	now = dt.datetime(2026, 12, 27, 18, 0, tzinfo=dt.timezone.utc)
	labeled_at = (now - dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
	search = [{"number": 12173, "labels": [REVIEW_FAILED_LABEL], "pull_request": True, "updated_at": labeled_at}]
	details = {"12173": {"labeled": [{"label": REVIEW_FAILED_LABEL, "created_at": labeled_at}], "comments": []}}
	result = scan.select(
		search,
		details,
		[],
		[],
		"bot",
		now,
		dt.timedelta(minutes=30),
		dt.timedelta(hours=6),
		dt.timedelta(minutes=60),
		5,
		None,
	)
	assert result["dispatch"] == [{"item": 12173, "kind": "pr"}]
