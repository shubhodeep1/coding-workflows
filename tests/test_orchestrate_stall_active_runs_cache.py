#!/usr/bin/env python3
"""Stall-recovery actions-runs self-run check (issue #9520).

The main scenarios (TTL hit, ETag 304, live with/without the self run, failed
refetch, escalation hold, call-site ordering) live in
tests/test_orchestrator_concurrency_caps.py because that file already runs in
ci.yml. This file is the acceptance target named by the issue: it reuses that
file's extract-and-run helpers and adds the cases not covered there.

Runnable under pytest or directly as `python3 tests/<this file>.py`.
"""

from __future__ import annotations

import json
import sys
import tempfile
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_orchestrator_concurrency_caps as caps  # noqa: E402


def test_forced_refetch_live_blob_still_missing_self_run_warns_and_is_used() -> None:
	r, gh_log = caps._stall_arc_drive(caps.STALL_ARC_SELF_CHECK_TWICE, {
		"GITHUB_RUN_ID": str(caps.STALL_ARC_SELF_RUN_ID),
		"CACHE_JSON": caps._stall_arc_cache_json([caps.STALL_ARC_OTHER_RUN], age_seconds=10),
		"GH_MODE_1": "live_noself",
	})
	gh_calls = [line for line in gh_log.splitlines() if line.startswith("GH ")]
	assert len(gh_calls) == 1, gh_log
	assert "ACTIONS_RUNS_SOURCE source=ttl_hit forced_live=false" in r.stderr, r.stderr
	assert "ACTIONS_RUNS_SOURCE source=live forced_live=true total=1 in_progress=1 queued=0 completed=0 self_run=absent" in r.stderr, r.stderr
	assert ("::warning::ACTIONS_RUNS_SELF_CHECK result=refetched source=live prior_source=ttl_hit "
		f"run_id={caps.STALL_ARC_SELF_RUN_ID} reason=self_run_missing self_run=absent") in r.stdout, r.stdout
	assert r.stdout.count("ACTIONS_RUNS_SELF_CHECK") == 1, r.stdout
	assert "UNVERIFIABLE=false" in r.stdout
	assert "SOURCE=live" in r.stdout
	assert "FORCE=false" in r.stdout


def test_forced_refetch_with_self_run_present_is_not_a_warning() -> None:
	r, _gh_log = caps._stall_arc_drive(caps.STALL_ARC_SELF_CHECK_TWICE, {
		"GITHUB_RUN_ID": str(caps.STALL_ARC_SELF_RUN_ID),
		"CACHE_JSON": caps._stall_arc_cache_json([caps.STALL_ARC_OTHER_RUN], age_seconds=10),
		"GH_MODE_1": "live",
	})
	assert "ACTIONS_RUNS_SELF_CHECK result=refetched source=live" in r.stdout, r.stdout
	assert "self_run=present" in r.stdout, r.stdout
	assert "::warning::ACTIONS_RUNS_SELF_CHECK" not in r.stdout, r.stdout


def test_etag_304_then_failed_refetch_marks_active_set_unverifiable() -> None:
	r, gh_log = caps._stall_arc_drive(caps.STALL_ARC_SELF_CHECK_TWICE, {
		"GITHUB_RUN_ID": str(caps.STALL_ARC_SELF_RUN_ID),
		"CACHE_JSON": caps._stall_arc_cache_json([caps.STALL_ARC_OTHER_RUN], age_seconds=3600),
		"GH_MODE_1": "304",
		"GH_MODE_2": "fail",
	})
	gh_calls = [line for line in gh_log.splitlines() if line.startswith("GH ")]
	assert len(gh_calls) == 2, gh_log
	assert "If-None-Match" in gh_calls[0], gh_calls[0]
	assert "If-None-Match" not in gh_calls[1], gh_calls[1]
	assert "ACTIONS_RUNS_SOURCE source=etag_304 forced_live=false" in r.stderr, r.stderr
	assert "ACTIONS_RUNS_SOURCE source=fallback forced_live=true" in r.stderr, r.stderr
	assert ("::warning::ACTIONS_RUNS_SELF_CHECK result=unverifiable source=fallback "
		f"prior_source=etag_304 run_id={caps.STALL_ARC_SELF_RUN_ID} reason=refetch_failed") in r.stdout, r.stdout
	assert "UNVERIFIABLE=true" in r.stdout
	assert "FORCE=false" in r.stdout


def test_source_line_reports_unknown_self_run_for_unparseable_blob() -> None:
	# A blob that cannot be parsed must not be reported as `self_run=absent`
	# (a confirmed absence from a valid listing); it matches its `?` counts.
	body = r'''
	_ACTIONS_RUNS_BLOB_SOURCE=fallback
	_ACTIONS_RUNS_BLOB_CACHE='not json'
	_emit_actions_runs_source_line
	_ACTIONS_RUNS_BLOB_CACHE='{"workflow_runs":[]}'
	_emit_actions_runs_source_line
	'''
	r, gh_log = caps._stall_arc_drive(body, {"GITHUB_RUN_ID": str(caps.STALL_ARC_SELF_RUN_ID)})
	assert "GH " not in gh_log, gh_log
	assert ("ACTIONS_RUNS_SOURCE source=fallback forced_live=false total=? in_progress=? queued=? "
		"completed=? self_run=unknown") in r.stderr, r.stderr
	assert ("ACTIONS_RUNS_SOURCE source=fallback forced_live=false total=0 in_progress=0 queued=0 "
		"completed=0 self_run=absent") in r.stderr, r.stderr


def _run_judge_streak_block(stored: int | None, unverifiable: str, running: str = "false") -> tuple[str, dict]:
	"""Run invoke_stall_judge's escalate-streak block (verbatim from the poller)
	for a judge escalate_human verdict; return (effective_action, state)."""
	text = caps.STALL_ARC_POLLER_TEXT
	start = text.index("  local _judge_escalate_streak=0\n")
	end = text.index('  STALL_JUDGE_TARGET_PR="$(echo', start)
	block = text[start:end]
	with tempfile.TemporaryDirectory(prefix="stall-streak-") as td:
		tmp = Path(td)
		state = {} if stored is None else {"judge_escalate_streak": {"42": stored}}
		(tmp / "state.json").write_text(json.dumps(state), encoding="utf-8")
		script = (
			"set -euo pipefail\n"
			'normalize_stall_recovery_action() { echo "retrigger_review"; }\n'
			"run_block() {\n"
			"  local _judge_state_file_ready=true _judge_state_file=state.json\n"
			"  local judge_action=escalate_human issue_num=42 _judge_force_escalate=false\n"
			"  local phase=ai:done recovery_count=1\n"
			"  local _sj_review_waiting_for_runner=false\n"
			f"  local _sj_review_running_for_head={running}\n"
			"  local _sj_final_ci_hold=false\n"
			+ block
			+ '  echo "EFFECTIVE=${effective_action}"\n'
			"}\n"
			"MAX_JUDGE_REPLAY=2\n"
			f"STALL_ACTIVE_SET_UNVERIFIABLE={unverifiable}\n"
			"run_block\n"
		)
		r = caps._stall_arc_run_bash(script, cwd=tmp)
		assert r.returncode == 0, f"stdout={r.stdout}\nstderr={r.stderr}"
		effective = next(line.split("=", 1)[1] for line in r.stdout.splitlines() if line.startswith("EFFECTIVE="))
		return effective, json.loads((tmp / "state.json").read_text(encoding="utf-8"))


def test_unverifiable_tick_at_streak_cap_keeps_escalate_human_for_the_hold() -> None:
	# The backstop must still produce escalate_human so execute_stall_recovery_action
	# holds it (STALL_SKIP reason=active_set_unverifiable) instead of dispatching
	# the ladder action (retrigger_review) on an unverifiable tick.
	effective, state = _run_judge_streak_block(stored=1, unverifiable="true")
	assert effective == "escalate_human", effective
	assert state == {"judge_escalate_streak": {"42": 1}}, state


def test_unverifiable_tick_below_cap_does_not_count_toward_streak() -> None:
	effective, state = _run_judge_streak_block(stored=None, unverifiable="true")
	assert effective == "retrigger_review", effective
	assert state == {}, state


def test_verified_tick_counts_escalate_streak() -> None:
	effective, state = _run_judge_streak_block(stored=1, unverifiable="false")
	assert effective == "escalate_human", effective
	assert state == {"judge_escalate_streak": {"42": 2}}, state


def test_review_running_tick_does_not_count_escalate_streak() -> None:
	# Issue #12366: a tick on which a review of the linked PR's head is in
	# progress is held, so it must not move the stored streak.
	effective, state = _run_judge_streak_block(stored=None, unverifiable="false", running="true")
	assert effective == "retrigger_review", effective
	assert state == {}, state
	effective, state = _run_judge_streak_block(stored=1, unverifiable="false", running="true")
	assert effective == "escalate_human", effective
	assert state == {"judge_escalate_streak": {"42": 1}}, state


def _run_judge_effective_label(effective: str, unverifiable: str, running_hold: str = "false") -> str:
	"""Run invoke_stall_judge's human-facing effective-label block (verbatim)."""
	text = caps.STALL_ARC_POLLER_TEXT
	start = text.index('  local _judge_effective_label="${effective_action}"\n')
	end = text.index("  local judge_comment\n", start)
	block = text[start:end]
	assert "STALL_ACTIVE_SET_UNVERIFIABLE" in block and block.count("local _judge_effective_label") == 1, block
	with tempfile.TemporaryDirectory(prefix="stall-label-") as td:
		script = (
			"set -euo pipefail\n"
			"run_block() {\n"
			f"  local effective_action={effective}\n"
			"  local _sj_review_runner_hold=false\n"
			f"  local _sj_review_running_hold={running_hold}\n"
			"  local _sj_final_ci_runner_hold=false\n"
			+ block
			+ '  echo "LABEL=${_judge_effective_label}"\n'
			"}\n"
			f"STALL_ACTIVE_SET_UNVERIFIABLE={unverifiable}\n"
			"run_block\n"
		)
		r = caps._stall_arc_run_bash(script, cwd=Path(td))
		assert r.returncode == 0, f"stdout={r.stdout}\nstderr={r.stderr}"
		return next(line.split("=", 1)[1] for line in r.stdout.splitlines() if line.startswith("LABEL="))


def test_held_escalation_is_labelled_in_judge_comment_and_notify() -> None:
	# The comment and Telegram line must not report an escalation that
	# execute_stall_recovery_action holds on an unverifiable tick.
	assert _run_judge_effective_label("escalate_human", "true") == "escalate_human (held: active_set_unverifiable)"
	assert _run_judge_effective_label("escalate_human", "false") == "escalate_human"
	assert _run_judge_effective_label("retrigger_review", "true") == "retrigger_review"
	# Issue #12366: the running-review hold is named alone or alongside others.
	assert _run_judge_effective_label("escalate_human", "false", "true") == "escalate_human (held: review_running_for_head)"
	assert (_run_judge_effective_label("escalate_human", "true", "true")
		== "escalate_human (held: active_set_unverifiable, review_running_for_head)")
	text = caps.STALL_ARC_POLLER_TEXT
	assert "**Decision (effective):** ${_judge_effective_label}" in text
	assert "effective=${_judge_effective_label}." in text


# ---------------------------------------------------------------------------
# Issue #11947: full-size run rows. One real row is about 13 KB, so the 20
# completed rows alone are over Linux's 128 KiB single-argument limit
# (MAX_ARG_STRLEN); joining them with `jq --argjson` left the shared list
# empty on every tick while it was still recorded as source=live.
# ---------------------------------------------------------------------------

ARG_STRLEN_LIMIT = 128 * 1024
KEPT_KEYS = (
	"id", "name", "display_title", "path", "event", "status", "conclusion", "created_at", "updated_at",
	"run_started_at", "run_attempt", "run_number", "workflow_id", "head_branch", "head_sha", "html_url",
	"pull_requests", "_poller_queued_total", "_poller_queued_total_at",
)
SELF_FULL_ID = caps.STALL_ARC_SELF_RUN_ID

# The fake ai_memory and the gh / _safe_gh_jq stubs read files, not env vars:
# a full-size list in one env string would hit the same 128 KiB limit.
FULL_FAKE_AI_MEMORY = r'''
import os, shutil, sys
args = sys.argv[1:]
if args[:2] == ["actions-runs-cache", "get"]:
	print(open("cache.json", encoding="utf-8").read() if os.path.exists("cache.json") else "{}")
elif args[:2] == ["actions-runs-cache", "put"]:
	with open("put.log", "a", encoding="utf-8") as fh:
		fh.write(" ".join(args) + "\n")
	shutil.copy(args[args.index("--runs-file") + 1], "put.json")
	print("{}")
'''

FULL_STUBS = r'''
_memory_enabled() { return 0; }
gh_retry() { "$@"; }
_safe_gh_jq() {
	echo "SAFE $*" >> gh.log
	case "$1" in
		*status=queued*) cat queued.json ;;
		*status=completed*) cat completed.json ;;
		*) printf '%s' '[]' ;;
	esac
}
gh() {
	local n
	n="$(( $(grep -c '^GH ' gh.log 2>/dev/null || true) + 1 ))"
	echo "GH $*" >> gh.log
	local mode_var="GH_MODE_${n}"
	local mode="${!mode_var:-fail}"
	case "${mode}" in
		304) printf 'HTTP/2.0 304 Not Modified\r\netag: "e2"\r\n\r\n' ;;
		live) printf 'HTTP/2.0 200 OK\r\netag: "e3"\r\n\r\n'; cat live.json ;;
		*) echo "boom" >&2; return 1 ;;
	esac
}
'''

FULL_BODY = r'''
_load_actions_runs_cached >/dev/null
_ensure_actions_runs_blob_has_self_run
printf 'SOURCE=%s\n' "${_ACTIONS_RUNS_BLOB_SOURCE}"
printf 'UNVERIFIABLE=%s\n' "${STALL_ACTIVE_SET_UNVERIFIABLE}"
printf 'QUEUED_TOTAL=%s\n' "${ACTIONS_QUEUED_TOTAL}"
_load_actions_runs_cached > blob.json
'''


def _iso_ago(seconds: int) -> str:
	return caps._stall_arc_iso(seconds)


def _full_row(run_id: int, status: str, *, name: str = "Review & Autofix",
		path: str = ".github/workflows/review_autofix.yml", event: str = "pull_request",
		conclusion: str | None = None, prs: tuple[int, ...] = (), age_seconds: int = 300) -> dict:
	"""A run row shaped like the REST listing, padded to about 13 KB."""
	return {
		"id": run_id,
		"name": name,
		"node_id": "WFR_" + "n" * 20,
		"head_branch": f"ai/issue-{run_id}",
		"head_sha": "a" * 40,
		"path": path,
		"display_title": f"{name} title {run_id}",
		"run_number": run_id % 1000,
		"event": event,
		"status": status,
		"conclusion": conclusion,
		"workflow_id": 77,
		"url": f"https://api.github.com/repos/owner/repo/actions/runs/{run_id}",
		"html_url": f"https://github.com/owner/repo/actions/runs/{run_id}",
		"pull_requests": [{"url": "https://api.github.com/x", "id": 9, "number": n,
			"head": {"ref": "x", "sha": "b" * 40}, "base": {"ref": "main", "sha": "c" * 40}} for n in prs],
		"created_at": _iso_ago(age_seconds),
		"updated_at": _iso_ago(max(age_seconds - 60, 0)),
		"actor": {"login": "someone", "avatar_url": "https://avatars.example/" + "u" * 200},
		"run_attempt": 1,
		"run_started_at": _iso_ago(age_seconds),
		"head_commit": {"id": "a" * 40, "message": "m" * 3500, "author": {"name": "x", "email": "x@example.com"}},
		"repository": {"full_name": "owner/repo", "description": "r" * 4200},
		"head_repository": {"full_name": "owner/repo", "description": "h" * 4200},
	}


def _self_row() -> dict:
	return _full_row(SELF_FULL_ID, "in_progress", name="Internal: AI Orchestrate Poll",
		path=".github/workflows/internal-orchestrate-poll.yml", event="schedule")


def _completed_rows(count: int = 20) -> list[dict]:
	return [_full_row(2000 + i, "completed", conclusion="success", age_seconds=3600 + i) for i in range(count)]


def _cache(runs: list[dict], age_seconds: int, etag: str = '"e1"') -> str:
	return json.dumps({"ok": True, "hit": True, "cache": {"runs": runs, "etag": etag, "fetched_at": _iso_ago(age_seconds)}})


def _full_drive(body: str, *, live: object = None, queued: object = None, completed: object = None,
		cache: str | None = None, gh_modes: tuple[str, ...] = ("live",)) -> tuple:
	"""Run the real loader + self-check on full-size rows.

	Returns (CompletedProcess, gh_log, blob dict or None, put.json dict or None).
	"""
	with tempfile.TemporaryDirectory(prefix="full-rows-") as td:
		tmp = Path(td)
		caps._stall_arc_setup(tmp)
		(tmp / "scripts" / "ai_memory.py").write_text(FULL_FAKE_AI_MEMORY, encoding="utf-8")
		for fname, value, default in (("live.json", live, {"workflow_runs": [_self_row()]}),
				("queued.json", queued, []), ("completed.json", completed, [])):
			value = default if value is None else value
			text = value if isinstance(value, str) else json.dumps(value)
			(tmp / fname).write_text(text, encoding="utf-8")
		if cache is not None:
			(tmp / "cache.json").write_text(cache, encoding="utf-8")
		env = {"ACTIONS_RUNS_CACHE_TTL_SECONDS": "300", "GITHUB_RUN_ID": str(SELF_FULL_ID)}
		for idx, mode in enumerate(gh_modes, start=1):
			env[f"GH_MODE_{idx}"] = mode
		script = "set -euo pipefail\n" + FULL_STUBS + "\nsource helpers.sh\n" + textwrap.dedent(body)
		r = caps._stall_arc_run_bash(script, cwd=tmp, env=env)
		assert r.returncode == 0, f"rc={r.returncode}\nstdout={r.stdout}\nstderr={r.stderr}"
		gh_log = (tmp / "gh.log").read_text(encoding="utf-8") if (tmp / "gh.log").exists() else ""
		blob = json.loads((tmp / "blob.json").read_text(encoding="utf-8")) if (tmp / "blob.json").exists() else None
		put = json.loads((tmp / "put.json").read_text(encoding="utf-8")) if (tmp / "put.json").exists() else None
		return r, gh_log, blob, put


def _gh_calls(gh_log: str) -> list[str]:
	return [line for line in gh_log.splitlines() if line.startswith("GH ")]


def test_full_size_completed_rows_over_arg_limit_give_live_list() -> None:
	completed = _completed_rows()
	assert len(json.dumps(completed)) > ARG_STRLEN_LIMIT
	queued = {"total_count": 3, "workflow_runs": [_full_row(3001, "queued", age_seconds=120)]}
	r, gh_log, blob, put = _full_drive(FULL_BODY, queued=queued, completed=completed)
	assert len(_gh_calls(gh_log)) == 1, gh_log
	assert ("ACTIONS_RUNS_SOURCE source=live forced_live=false total=22 in_progress=1 queued=1 completed=20 "
		"self_run=present") in r.stderr, r.stderr
	assert f"ACTIONS_RUNS_SELF_CHECK result=present source=live" in r.stdout, r.stdout
	assert "UNVERIFIABLE=false" in r.stdout
	assert "QUEUED_TOTAL=3" in r.stdout
	assert "rate_limit_audit_fallback" not in r.stderr, r.stderr
	assert [row["id"] for row in blob["workflow_runs"]] == [SELF_FULL_ID, 3001] + [2000 + i for i in range(20)]
	# The cache holds the reduced rows, far below the argument limit.
	assert put is not None and len(put["workflow_runs"]) == 22 and put["total_count"] == 22
	assert len(json.dumps(put)) < 30000
	for row in blob["workflow_runs"] + put["workflow_runs"]:
		assert set(row) <= set(KEPT_KEYS), sorted(set(row) - set(KEPT_KEYS))


def test_full_size_in_progress_list_alone_over_arg_limit_gives_live_list() -> None:
	in_progress = [_self_row()] + [_full_row(4000 + i, "in_progress") for i in range(10)]
	assert len(json.dumps(in_progress)) > ARG_STRLEN_LIMIT
	r, _gh_log, blob, put = _full_drive(FULL_BODY, live={"total_count": 11, "workflow_runs": in_progress})
	assert ("ACTIONS_RUNS_SOURCE source=live forced_live=false total=11 in_progress=11 queued=0 completed=0 "
		"self_run=present") in r.stderr, r.stderr
	assert "UNVERIFIABLE=false" in r.stdout
	assert len(blob["workflow_runs"]) == 11 and put is not None


def _cached_full_rows() -> list[dict]:
	return [_self_row()] + _completed_rows()


def test_full_size_cached_rows_ttl_hit_give_reduced_list() -> None:
	r, gh_log, blob, _put = _full_drive(FULL_BODY, cache=_cache(_cached_full_rows(), age_seconds=10), gh_modes=())
	assert _gh_calls(gh_log) == [], gh_log
	assert "ACTIONS_RUNS_SOURCE source=ttl_hit forced_live=false total=21 in_progress=1 queued=0 completed=20 self_run=present" in r.stderr, r.stderr
	assert "ACTIONS_RUNS_SELF_CHECK result=present source=ttl_hit" in r.stdout, r.stdout
	assert len(blob["workflow_runs"]) == 21
	assert all(set(row) <= set(KEPT_KEYS) for row in blob["workflow_runs"])


def test_full_size_cached_rows_etag_304_give_reduced_list() -> None:
	r, gh_log, blob, put = _full_drive(FULL_BODY, cache=_cache(_cached_full_rows(), age_seconds=3600), gh_modes=("304",))
	calls = _gh_calls(gh_log)
	assert len(calls) == 1 and "If-None-Match" in calls[0], gh_log
	assert "ACTIONS_RUNS_SOURCE source=etag_304 forced_live=false total=21 in_progress=1 queued=0 completed=20 self_run=present" in r.stderr, r.stderr
	assert len(blob["workflow_runs"]) == 21
	# The 304 refresh rewrites the cache with the reduced rows.
	assert put is not None and len(put["workflow_runs"]) == 21
	assert all(set(row) <= set(KEPT_KEYS) for row in put["workflow_runs"])


def test_full_size_cached_rows_fetch_unconfirmed_fallback_give_reduced_list() -> None:
	body = "_load_actions_runs_cached > blob.json\nprintf 'SOURCE=%s\\n' \"${_ACTIONS_RUNS_BLOB_SOURCE}\"\n"
	r, gh_log, blob, put = _full_drive(body, cache=_cache(_cached_full_rows(), age_seconds=3600), gh_modes=("fail",))
	assert len(_gh_calls(gh_log)) == 1, gh_log
	assert "reason=fetch_unconfirmed" in r.stderr, r.stderr
	assert "SOURCE=fallback" in r.stdout
	assert len(blob["workflow_runs"]) == 21
	assert all(set(row) <= set(KEPT_KEYS) for row in blob["workflow_runs"])
	assert put is None


def test_forced_join_failure_takes_fallback_and_is_unverifiable() -> None:
	queued = {"total_count": 7, "workflow_runs": []}
	r, gh_log, blob, put = _full_drive(FULL_BODY, queued=queued, completed="not json", gh_modes=("live", "live"))
	# First load and the self-check's single forced refetch; no further reads.
	assert len(_gh_calls(gh_log)) == 2, gh_log
	assert r.stderr.count("reason=join_failed") == 2, r.stderr
	assert ("::warning::rate_limit_audit_fallback helper=_load_actions_runs_cached reason=join_failed repo=owner/repo "
		"rc=") in r.stderr, r.stderr
	assert "rows_in_progress=1 rows_queued=0 rows_completed=? bytes=" in r.stderr, r.stderr
	assert "reason=fetch_unconfirmed" not in r.stderr, r.stderr
	assert "ACTIONS_RUNS_SOURCE source=live" not in r.stderr, r.stderr
	assert "ACTIONS_RUNS_SOURCE source=fallback forced_live=false" in r.stderr, r.stderr
	assert ("::warning::ACTIONS_RUNS_SELF_CHECK result=unverifiable source=fallback prior_source=fallback "
		f"run_id={SELF_FULL_ID} reason=refetch_failed") in r.stdout, r.stdout
	assert "UNVERIFIABLE=true" in r.stdout
	# The fresh queued read's depth is kept on the join-failure fallback.
	assert "QUEUED_TOTAL=7" in r.stdout
	assert blob == {"workflow_runs": []}
	assert put is None


def test_zero_row_live_list_is_unverifiable_and_not_cached() -> None:
	r, gh_log, blob, put = _full_drive(FULL_BODY, live={"total_count": 0, "workflow_runs": []})
	assert len(_gh_calls(gh_log)) == 1, gh_log
	assert "ACTIONS_RUNS_SOURCE source=live forced_live=false total=0" in r.stderr, r.stderr
	assert ("::warning::ACTIONS_RUNS_SELF_CHECK result=unverifiable source=live prior_source=none "
		f"run_id={SELF_FULL_ID} reason=live_empty") in r.stdout, r.stdout
	assert "UNVERIFIABLE=true" in r.stdout
	assert blob == {"workflow_runs": []}
	assert put is None


def test_forced_refetch_returning_zero_rows_is_unverifiable() -> None:
	r, gh_log, _blob, put = _full_drive(FULL_BODY, live={"workflow_runs": []},
		cache=_cache([caps.STALL_ARC_OTHER_RUN], age_seconds=10))
	assert len(_gh_calls(gh_log)) == 1, gh_log
	assert ("::warning::ACTIONS_RUNS_SELF_CHECK result=unverifiable source=live prior_source=ttl_hit "
		f"run_id={SELF_FULL_ID} reason=live_empty") in r.stdout, r.stdout
	assert "UNVERIFIABLE=true" in r.stdout
	assert put is None


def test_empty_cache_entry_is_not_trusted() -> None:
	# Inside the TTL (would have been a ttl_hit) and past it with an ETag
	# (would have sent If-None-Match): both take one unconditional live read.
	for age in (10, 3600):
		r, gh_log, blob, put = _full_drive(FULL_BODY, cache=_cache([], age_seconds=age))
		calls = _gh_calls(gh_log)
		assert len(calls) == 1, (age, gh_log)
		assert "If-None-Match" not in calls[0], (age, calls[0])
		assert "ACTIONS_RUNS_SOURCE source=live forced_live=false total=1" in r.stderr, (age, r.stderr)
		assert "source=ttl_hit" not in r.stderr and "source=etag_304" not in r.stderr, (age, r.stderr)
		assert "UNVERIFIABLE=false" in r.stdout
		assert [row["id"] for row in blob["workflow_runs"]] == [SELF_FULL_ID]
		assert put is not None


def test_every_field_a_reader_uses_survives_the_reduction() -> None:
	full = _full_row(5001, "completed", conclusion="failure", prs=(9, 10))
	sparse = {"id": 5002, "status": "completed", "name": "Sparse", "extra": {"x": 1}}
	queued = {"total_count": 4, "workflow_runs": [_full_row(5003, "queued", age_seconds=60)]}
	_r, _gh_log, blob, _put = _full_drive(FULL_BODY, queued=queued, completed=[full, sparse, "not-an-object", None])
	rows = {row["id"]: row for row in blob["workflow_runs"]}
	# Non-object rows are dropped; nothing else is.
	assert sorted(rows) == [SELF_FULL_ID, 5001, 5002, 5003]
	kept = rows[5001]
	expected_order = [key for key in full if key in KEPT_KEYS]
	assert list(kept) == expected_order, list(kept)
	for key in expected_order:
		if key != "pull_requests":
			assert kept[key] == full[key], key
	assert kept["pull_requests"] == [{"number": 9}, {"number": 10}]
	# Missing keys stay missing (no null is added); extra keys are gone.
	assert rows[5002] == {"id": 5002, "status": "completed", "name": "Sparse"}
	assert rows[5003]["_poller_queued_total"] == 4
	assert isinstance(rows[5003]["_poller_queued_total_at"], int)
	for key in ("repository", "head_repository", "head_commit", "actor", "node_id", "url"):
		assert all(key not in row for row in rows.values()), key


def _watchdog_active_program() -> str:
	text = caps.STALL_ARC_POLLER_TEXT
	start_marker = "active_pr_nums=\"$(_load_actions_runs_cached 2>/dev/null | jq -r '"
	start = text.index(start_marker) + len(start_marker)
	end = text.index("' 2>/dev/null || true)\"", start)
	return text[start:end]


def test_watchdog_does_not_label_a_pr_whose_newer_review_is_running() -> None:
	# #11943: an older failed review and a newer review in progress; the newer
	# run must put the PR in the watchdog's active set, so the failed run is
	# never routed to add_failure_label while the review is still working.
	import datetime as dt
	import importlib.util
	import subprocess

	failed = _full_row(6001, "completed", path=".github/workflows/internal-review.yml", conclusion="failure",
		prs=(9,), age_seconds=7200)
	running = _full_row(6002, "in_progress", path=".github/workflows/review_autofix.yml", prs=(9,), age_seconds=600)
	# A review run for PR #10 queued for 25 hours is wedged and never active.
	wedged = _full_row(6003, "queued", path=".github/workflows/review_autofix.yml", prs=(10,), age_seconds=25 * 3600)
	completed = [failed] + _completed_rows(19)
	assert len(json.dumps(completed)) > ARG_STRLEN_LIMIT
	_r, _gh_log, blob, _put = _full_drive(FULL_BODY, live={"workflow_runs": [_self_row(), running]},
		queued={"total_count": 1, "workflow_runs": [wedged]}, completed=completed)
	assert 6003 in [row["id"] for row in blob["workflow_runs"]]
	jq_run = subprocess.run(["jq", "-r", _watchdog_active_program()], input=json.dumps(blob),
		capture_output=True, text=True, check=True)
	active = [int(n) for n in jq_run.stdout.split() if n.isdigit()]
	assert active == [9], jq_run.stdout

	root = Path(__file__).resolve().parent.parent
	spec = importlib.util.spec_from_file_location("pipeline_watchdog_11947", root / "scripts" / "pipeline_watchdog.py")
	wd = importlib.util.module_from_spec(spec)
	sys.modules[spec.name] = wd
	spec.loader.exec_module(wd)
	now = dt.datetime.now(dt.timezone.utc)
	created = (now - dt.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
	item = {"number": 9, "title": "Fix the thing", "labels": [], "is_pr": True, "draft": False,
		"author_login": "alice", "author_association": "OWNER", "created_at": created, "updated_at": created}
	details = {"9": {"labeled": [], "comments": [], "pr": {"head": "a" * 40, "draft": False, "cross_repo": False,
		"merge_state": "CLEAN", "auto_merge_enabled_at": None, "checks": []}}}
	wd_run = {"id": 6001, "name": "Fix the thing", "display_title": "Fix the thing", "event": "pull_request",
		"status": "completed", "conclusion": "failure", "created_at": failed["created_at"],
		"updated_at": failed["updated_at"], "head_sha": "a" * 40, "path": failed["path"], "pull_requests": [{"number": 9}]}
	# Control: with the empty list the poller had before, the PR is labelled.
	before = wd.classify([item], details, [wd_run], [], {}, "pipeline-bot", now, {})
	assert [entry["route"] for entry in before["items"]] == ["add_failure_label"], before
	after = wd.classify([item], details, [wd_run], active, {}, "pipeline-bot", now, {})
	assert after["items"] == [], after
	assert after["skipped"] == {"active_run": 1}, after


def main() -> int:
	test_funcs = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
	failed = 0
	for func in test_funcs:
		try:
			func()
			print(f"  PASS  {func.__name__}", flush=True)
		except Exception as exc:
			print(f"  FAIL  {func.__name__}: {exc}", flush=True)
			failed += 1
	print(f"\n{len(test_funcs) - failed} passed, {failed} failed, {len(test_funcs)} total", flush=True)
	return 1 if failed else 0


if __name__ == "__main__":
	raise SystemExit(main())
