#!/usr/bin/env python3
"""Merge lease ready-first grant and conflict release (issue #10098, Phase 1
of docs/plans/merge-lease-short-critical-section-plan.md; Refs #10097).

The merge-lease tick used to grant a slot on the head-gate alone, so a waiter
whose `ci/final` was still pending, or that conflicted with its base, held
the lease for 4-5 hours. These tests drive the shipped tick
(scripts/review_merge_train.sh) and library (scripts/pr_checks_lib.sh)
through the stateful fake `gh` of tests/test_merge_lease.py.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_merge_lease import (  # noqa: E402
	CLOSE,
	LIB,
	POLL,
	REF,
	REPO_ROOT,
	REVIEW,
	WAIT,
	_gates_ok,
	_Harness,
	_p2_jsonl,
	_pull,
	_record,
	_seed_lease,
	_sha,
	_skips,
	_stable_calls,
	_stable_record,
)

FCI = {"REVIEW_FINAL_CI_WORKFLOW": "ci.yml"}
OFF = {"MERGE_LEASE_READY_GRANT_ENABLED": "false", "MERGE_LEASE_CONFLICT_RELEASE_ENABLED": "false"}
# Issue #11420: the not-ready hand-back switch off (today's labels and lines).
NR_OFF = {"MERGE_LEASE_QUEUE_READY_ONLY_ENABLED": "false"}
ACC_LABEL = "ai:acceptance-unmet"
NR_FUNCS = "_merge_lease_not_ready_class _merge_lease_queue_ready_only_enabled"
CONFLICT_LABEL = "ai:merge-lease-conflict-released"
OLD = int(time.time()) - 3 * 3600
NEW_FUNCS = ("_merge_lease_pr_ready _merge_lease_ready_grant_enabled _merge_lease_conflict_release_enabled "
	"_merge_lease_label_conflict_released _merge_lease_pr_mergeable _merge_lease_has_conflict_released_label")


def _ci_final(st: dict, num: int, state: str) -> None:
	st.setdefault("statuses", {}).setdefault(_sha(num), []).insert(0,
		{"context": "ci/final", "state": state, "creator": {"login": "github-actions[bot]"}})


def _free(pulls: list[dict], waiting: list[int], *, updated: int | None = None) -> dict:
	st = {"pulls": pulls, "labels": {str(n): [WAIT] for n in waiting}, "files": {str(p["number"]): [f"f{p['number']}.py"] for p in pulls}}
	_seed_lease(st, _record(3, state="released", paths="", updated=updated))
	return st


def _held(holder: dict, waiters: list[dict], *, holder_labels: list[str] | None = None) -> dict:
	now = int(time.time())
	st = {"pulls": [holder, *waiters], "labels": {str(holder["number"]): list(holder_labels or [])},
		"files": {str(p["number"]): [f"f{p['number']}.py"] for p in [holder, *waiters]}}
	for w in waiters:
		st["labels"][str(w["number"])] = [WAIT]
	_seed_lease(st, _record(holder["number"], acquired=now, updated=now))
	_gates_ok(st, holder["number"], *[w["number"] for w in waiters])
	return st


def _tick(st: dict, env: dict[str, str] | None = None, prelude: str = "") -> tuple[_Harness, str]:
	h = _Harness(st)
	res = h.train_fn(f'{prelude}\n_mt_merge_lease_tick "${{PRS_JSONL}}" ""',
		{"PRS_JSONL": _p2_jsonl(st.get("pulls", []), st.get("labels", {})), **(env or {})})
	return h, res.stdout + res.stderr


def _ci_dispatches(h: _Harness) -> list[list[str]]:
	return [d for d in h.state.get("dispatched", []) if "ci.yml" in d]


def _lease_lines(out: str) -> list[str]:
	"""MERGE_LEASE* lines with hold times and epoch timestamps normalized."""
	return [re.sub(r"=\d{9,}\b", "=N", re.sub(r"\b(held_s|hold_s)=\d+", r"\1=N", ln)) for ln in out.splitlines() if ln.startswith("MERGE_LEASE")]


class ReadyGrantTick(unittest.TestCase):
	def test_ready_waiter_is_granted(self) -> None:
		st = _free([dict(_pull(5), mergeable=True, mergeable_state="clean")], [5])
		_gates_ok(st, 5)
		_ci_final(st, 5, "success")
		h, out = _tick(st, FCI)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted reason=first_in_queue", out)
		self.assertIn("pr=5", h.record())
		self.assertIn("gh api repos/owner/repo/pulls/5", h.calls)

	def test_waiter_on_a_base_without_a_lease_record_is_granted(self) -> None:
		# coding-workflows#12937: the waiter was labelled before its project
		# branch had a lease ref, and the tick listed only existing refs.
		for env in (FCI, {**FCI, "MERGE_LEASE_MAX_HOLDERS": "3"}):
			st = _free([dict(_pull(5), mergeable=True, mergeable_state="clean")], [5])
			st.pop("refs")
			_gates_ok(st, 5)
			_ci_final(st, 5, "success")
			h, out = _tick(st, env)
			self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted reason=first_in_queue", out, env)
			self.assertIn("pr=5", h.record(), env)
			self.assertNotIn(WAIT, h.state["labels"]["5"], env)

	def test_not_ready_waiter_on_a_base_without_a_lease_record_keeps_waiting(self) -> None:
		# A missing record is not a long-idle one: no ready_fallback grant.
		for env in (FCI, {**FCI, "MERGE_LEASE_MAX_HOLDERS": "3"}):
			st = _free([_pull(5)], [5])
			st.pop("refs")
			_gates_ok(st, 5)
			_ci_final(st, 5, "pending")
			h, out = _tick(st, env)
			self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=final_ci_pending", out, env)
			self.assertNotIn("outcome=granted", out, env)
			self.assertIn(WAIT, h.state["labels"]["5"], env)
			# The empty released record is created once, so its `updated=`
			# starts the idle clock ready_fallback reads on later ticks.
			self.assertIn("MERGE_LEASE base=main mode=tick outcome=seeded reason=recordless_waiter", out, env)
			self.assertIn(REF, h.state.get("refs", {}), env)
			self.assertIn("state=released", h.record(), env)

	def test_failed_seed_on_a_base_without_a_lease_record_grants_nothing(self) -> None:
		st = _free([dict(_pull(5), mergeable=True, mergeable_state="clean")], [5])
		st.pop("refs")
		_gates_ok(st, 5)
		_ci_final(st, 5, "success")
		st["fail"] = ["git/refs"]
		h, out = _tick(st, FCI)
		self.assertIn("MERGE_LEASE base=main mode=tick outcome=unavailable reason=read_failed", out)
		self.assertNotIn("outcome=granted", out)
		self.assertIn(WAIT, h.state["labels"]["5"])

	def test_base_without_record_and_without_waiter_is_not_visited(self) -> None:
		st = _free([_pull(5)], [])
		st.pop("refs")
		h, out = _tick(st, FCI)
		self.assertNotIn("base=main", out)
		self.assertFalse(any("-X POST repos/owner/repo/git/refs" in c for c in h.calls), h.calls)

	def test_final_ci_pending_waiter_is_skipped_and_keeps_label(self) -> None:
		st = _free([_pull(5), _pull(6)], [5, 6])
		_gates_ok(st, 5, 6)
		_ci_final(st, 5, "pending")
		_ci_final(st, 6, "success")
		h, out = _tick(st, FCI)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=final_ci_pending\n", out)
		self.assertIn("MERGE_LEASE pr=6 base=main mode=tick outcome=granted reason=first_in_queue", out)
		self.assertIn(WAIT, h.state["labels"]["5"], "a waiter that is not ready keeps its label")
		self.assertEqual(_skips(h.record()), [])
		self.assertIn("pr=6", h.record())
		self.assertNotIn("gh api repos/owner/repo/pulls/5", h.calls, "no mergeability read after final_ci_pending")
		self.assertEqual(_ci_dispatches(h), [], "a pending ci/final proves a run exists")

	def test_unmergeable_waiter_is_skipped(self) -> None:
		for fields in ({"mergeable": False, "mergeable_state": "dirty"}, {"mergeable": None, "mergeable_state": "dirty"}):
			st = _free([dict(_pull(5), **fields), _pull(6)], [5, 6])
			_gates_ok(st, 5, 6)
			_ci_final(st, 5, "success")
			_ci_final(st, 6, "success")
			h, out = _tick(st, FCI)
			self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=not_mergeable\n", out, fields)
			self.assertIn("pr=6 base=main mode=tick outcome=granted", out, fields)
			# Issue #11420: a conflicting waiter is handed back to review.
			self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=handed_back reason=conflict route=conflict_resolve\n", out, fields)
			self.assertNotIn(WAIT, h.state["labels"]["5"])
			self.assertEqual(_skips(h.record()), [])
			# Switch off: it keeps its label, as before.
			h, out = _tick(st, {**FCI, **NR_OFF})
			self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=not_mergeable\n", out, fields)
			self.assertNotIn("handed_back", out, fields)
			self.assertIn(WAIT, h.state["labels"]["5"])

	def test_null_mergeable_passes(self) -> None:
		st = _free([dict(_pull(5), mergeable=None, mergeable_state="unknown")], [5])
		_gates_ok(st, 5)
		h, out = _tick(st)
		self.assertIn("pr=5 base=main mode=tick outcome=granted reason=first_in_queue", out)

	def test_final_ci_disabled_grants_mergeable_waiter(self) -> None:
		st = _free([dict(_pull(5), mergeable=True, mergeable_state="clean")], [5])
		_gates_ok(st, 5)
		h, out = _tick(st)
		self.assertIn("pr=5 base=main mode=tick outcome=granted reason=first_in_queue", out)
		self.assertNotIn("final_ci_pending", out)

	def test_pull_read_failure_grants(self) -> None:
		st = _free([_pull(5)], [5])
		_gates_ok(st, 5)
		_ci_final(st, 5, "success")
		st["pull_fail"] = [5]
		h, out = _tick(st, FCI)
		self.assertIn("pr=5 base=main mode=tick outcome=granted reason=first_in_queue", out)

	def test_no_ready_waiter_past_idle_grants_ready_fallback(self) -> None:
		st = _free([_pull(5), dict(_pull(6), mergeable=False)], [5, 6], updated=OLD)
		_gates_ok(st, 5, 6)
		_ci_final(st, 5, "pending")
		_ci_final(st, 6, "success")
		h, out = _tick(st, FCI)
		self.assertIn("pr=5 base=main mode=tick outcome=skipped reason=final_ci_pending\n", out)
		self.assertIn("pr=6 base=main mode=tick outcome=skipped reason=not_mergeable\n", out)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted reason=ready_fallback", out)
		self.assertIn("pr=5", h.record())
		# Issue #11420: the conflicting waiter is handed back, never the fallback.
		self.assertIn("pr=6 base=main mode=tick outcome=handed_back reason=conflict route=conflict_resolve\n", out)
		self.assertNotIn(WAIT, h.state["labels"]["6"])
		h, out = _tick(st, {**FCI, **NR_OFF})
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted reason=ready_fallback", out)
		self.assertIn(WAIT, h.state["labels"]["6"])

	def test_free_slot_not_yet_idle_grants_nothing(self) -> None:
		st = _free([_pull(5)], [5])
		_gates_ok(st, 5)
		_ci_final(st, 5, "pending")
		h, out = _tick(st, FCI)
		self.assertIn("outcome=no_waiter reason=no_eligible_waiter", out)
		self.assertNotIn("ready_fallback", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)
		self.assertIn(WAIT, h.state["labels"]["5"])

	def test_absent_final_ci_dispatches_once_per_base(self) -> None:
		st = _free([_pull(5), _pull(6)], [5, 6])
		_gates_ok(st, 5, 6)
		h, out = _tick(st, FCI)
		self.assertIn("pr=5 base=main mode=tick outcome=skipped reason=final_ci_pending", out)
		self.assertIn("pr=6 base=main mode=tick outcome=skipped reason=final_ci_pending", out)
		dispatches = _ci_dispatches(h)
		self.assertEqual(len(dispatches), 1, dispatches)
		self.assertIn("pr_number=5", dispatches[0])
		# A head with any final-CI run (here a completed one) gets no dispatch.
		st = _free([_pull(5)], [5])
		_gates_ok(st, 5)
		st["wf_runs"] = {_sha(5): [{"id": 70, "path": ".github/workflows/ci.yml", "head_sha": _sha(5),
			"status": "completed", "conclusion": "success", "display_title": "CI"}]}
		h, out = _tick(st, FCI)
		self.assertIn("reason=final_ci_pending", out)
		self.assertEqual(_ci_dispatches(h), [])

	def test_not_ready_waiter_keeps_the_skip_held_waiter_labelled(self) -> None:
		# D4 hands a skip-held waiter back to the sweep only when no other
		# waiter is left; a not-ready waiter keeps its label, so D4 waits.
		for env in (FCI, {**FCI, "MERGE_LEASE_MAX_HOLDERS": "2"}):
			st = {"pulls": [_pull(5), _pull(6)], "labels": {"5": [WAIT], "6": [WAIT]}, "files": {"5": ["f5.py"], "6": ["f6.py"]}}
			_seed_lease(st, _record(3, state="released", paths="", skips=[f"5:{_sha(5)}:revoked_draft"]))
			_gates_ok(st, 5, 6)
			_ci_final(st, 6, "pending")
			h, out = _tick(st, env)
			self.assertIn("pr=6 base=main mode=tick outcome=skipped reason=final_ci_pending\n", out, env)
			self.assertNotIn("outcome=granted", out, env)
			self.assertIn(WAIT, h.state["labels"]["5"], env)
			self.assertIn(WAIT, h.state["labels"]["6"], env)

	def test_fork_head_is_never_dispatched(self) -> None:
		fork = _pull(5)
		fork["head"] = dict(fork["head"], repo={"full_name": "someone/fork"})
		st = _free([fork], [5])
		_gates_ok(st, 5)
		h, out = _tick(st, FCI)
		self.assertIn("reason=final_ci_pending", out)
		self.assertEqual(_ci_dispatches(h), [])

	def test_multi_holder_pending_waiter_is_skipped(self) -> None:
		st = _free([_pull(5), _pull(6)], [5, 6])
		_gates_ok(st, 5, 6)
		_ci_final(st, 5, "pending")
		_ci_final(st, 6, "success")
		h, out = _tick(st, {**FCI, "MERGE_LEASE_MAX_HOLDERS": "2"})
		self.assertIn("pr=5 base=main mode=tick outcome=skipped reason=final_ci_pending\n", out)
		self.assertRegex(out, r"pr=6 base=main mode=tick outcome=granted reason=first_in_queue")
		self.assertIn(WAIT, h.state["labels"]["5"])
		self.assertIn("pr=6", h.record())

	def test_multi_holder_ready_fallback(self) -> None:
		st = _free([_pull(5)], [5], updated=OLD)
		_gates_ok(st, 5)
		_ci_final(st, 5, "pending")
		h, out = _tick(st, {**FCI, "MERGE_LEASE_MAX_HOLDERS": "2"})
		self.assertIn("pr=5 base=main mode=tick outcome=skipped reason=final_ci_pending\n", out)
		self.assertIn("pr=5 base=main mode=tick outcome=granted reason=ready_fallback", out)
		self.assertIn("pr=5", h.record())
		# Not idle yet: nothing granted.
		st = _free([_pull(5)], [5])
		_gates_ok(st, 5)
		_ci_final(st, 5, "pending")
		h, out = _tick(st, {**FCI, "MERGE_LEASE_MAX_HOLDERS": "2"})
		self.assertNotIn("ready_fallback", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)


# Release-gate hold of the lease's own full final CI (issue #10266). Module
# level so the plan's acceptance target `path::name` resolves under pytest.
def _gate_cache(minutes_ago: float = 10, status: str = "in_progress") -> str:
	created = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - minutes_ago * 60))
	return json.dumps([{"id": 46140903455, "status": status, "event": "workflow_dispatch", "head_branch": "main",
		"head_sha": "c" * 40, "display_title": "Test & Mark Stable Release [cycle:1]",
		"path": ".github/workflows/test-and-mark-stable.yml", "created_at": created}])


def _ready_final_ci_call(prelude: str, env: dict[str, str] | None = None, active_runs: list[dict] | None = None) -> tuple[_Harness, str]:
	st = _free([_pull(5)], [5])
	_gates_ok(st, 5)
	if active_runs is not None:
		st["active_runs"] = active_runs
	h = _Harness(st)
	body = (f'{prelude}\nMERGE_LEASE_FINAL_CI_STATE=absent\n'
		f'_mt_merge_lease_ready_final_ci 5 "{_sha(5)}" ai/issue-5 owner/repo; '
		'echo "rc=$? held=${MT_LEASE_FINAL_CI_GATE_HELD} outcome=${PR_FINAL_CI_OUTCOME:-}"')
	res = h.train_fn(body, {**FCI, "GATE_CACHE": _gate_cache(), **(env or {})})
	return h, res.stdout + res.stderr


def test_ready_final_ci_passes_tick_run_cache_for_gate_hold() -> None:
	# An "ok" cache with an active gate: deferred, rc 1, nothing dispatched.
	h, out = _ready_final_ci_call('_MT_LEASE_RUNS_STATE=ok; _MT_LEASE_RUNS_JSON="${GATE_CACHE}"')
	assert "rc=1 held=1 outcome=deferred" in out, out
	assert f"RELEASE_GATE_FINAL_CI_HOLD outcome=deferred pr=5 head={_sha(5)} gate_run=46140903455 gate_age_min=10 max=300" in out, out
	assert "reason=release_gate_active" in out
	assert _ci_dispatches(h) == []
	held_api = [c for c in h.calls if c.startswith("gh api")]
	# A cache that is not "ok" is never read or filled (issue #10266: no added
	# API call per tick): runs_unread, dispatch as before, the same reads.
	gate_run = json.loads(_gate_cache())[0]
	for prelude in ('_MT_LEASE_RUNS_STATE=failed; _MT_LEASE_RUNS_JSON="${GATE_CACHE}"', '_MT_LEASE_RUNS_STATE=""; _MT_LEASE_RUNS_JSON=""'):
		h2, out2 = _ready_final_ci_call(prelude, active_runs=[gate_run])
		assert f"RELEASE_GATE_FINAL_CI_HOLD outcome=runs_unread pr=5 head={_sha(5)}" in out2, prelude
		assert "rc=0 held=0 outcome=dispatched" in out2, prelude
		assert len(_ci_dispatches(h2)) == 1, prelude
		assert [c for c in h2.calls if c.startswith("gh api")] == held_api, prelude
		assert not any("actions/runs?status=" in c for c in h2.calls), h2.calls
	# With the hold off (0) no hold line is logged at all.
	h7, out7 = _ready_final_ci_call('_MT_LEASE_RUNS_STATE=""; _MT_LEASE_RUNS_JSON=""', {"RELEASE_GATE_FINAL_CI_HOLD_MAX_MINUTES": "0"}, active_runs=[gate_run])
	assert "rc=0 held=0 outcome=dispatched" in out7
	assert "RELEASE_GATE_FINAL_CI_HOLD" not in out7, out7
	assert not any("actions/runs?status=" in c for c in h7.calls), h7.calls
	# An "ok" cache without an active gate dispatches unchanged, with no hold line.
	h3, out3 = _ready_final_ci_call('_MT_LEASE_RUNS_STATE=ok; _MT_LEASE_RUNS_JSON="[]"')
	assert "rc=0 held=0 outcome=dispatched" in out3
	assert "RELEASE_GATE_FINAL_CI_HOLD" not in out3
	assert len(_ci_dispatches(h3)) == 1
	# The gate past the bound dispatches.
	h4, out4 = _ready_final_ci_call('_MT_LEASE_RUNS_STATE=ok; _MT_LEASE_RUNS_JSON="${GATE_CACHE}"', {"RELEASE_GATE_FINAL_CI_HOLD_MAX_MINUTES": "5"})
	assert "RELEASE_GATE_FINAL_CI_HOLD outcome=bound_reached" in out4
	assert "rc=0 held=0 outcome=dispatched" in out4


def test_seeded_tick_gate_hold_tries_no_later_waiter() -> None:
	st = _free([_pull(5), _pull(6)], [5, 6])
	_gates_ok(st, 5, 6)
	prelude = '_MT_LEASE_RUNS_SEEDED=1; _MT_LEASE_RUNS_STATE=ok; _MT_LEASE_RUNS_JSON="${GATE_CACHE}"'
	h, out = _tick(st, {**FCI, "GATE_CACHE": _gate_cache()}, prelude=prelude)
	assert "pr=5 base=main mode=tick outcome=skipped reason=final_ci_pending" in out
	assert "pr=6 base=main mode=tick outcome=skipped reason=final_ci_pending" in out
	assert out.count("RELEASE_GATE_FINAL_CI_HOLD outcome=deferred") == 1, out
	assert _ci_dispatches(h) == []
	# The second waiter's final-CI runs are not read once the gate held the first.
	assert not any(f"head_sha={_sha(6)}" in c and "ci.yml/runs" in c for c in h.calls), h.calls
	assert WAIT in h.state["labels"]["5"]
	# With no gate in the seeded cache the tick dispatches once, as before.
	st = _free([_pull(5), _pull(6)], [5, 6])
	_gates_ok(st, 5, 6)
	h, out = _tick(st, {**FCI, "GATE_CACHE": "[]"}, prelude=prelude)
	assert "RELEASE_GATE_FINAL_CI_HOLD" not in out
	assert len(_ci_dispatches(h)) == 1


def test_unseeded_free_lease_tick_makes_no_listing_for_the_hold() -> None:
	# Free lease, empty merge-train queue: nothing seeded the cache, and the
	# hold adds no listing (issue #10266 acceptance), so it fails open.
	st = _free([_pull(5), _pull(6)], [5, 6])
	_gates_ok(st, 5, 6)
	st["active_runs"] = json.loads(_gate_cache())
	h, out = _tick(st, FCI)
	assert out.count("RELEASE_GATE_FINAL_CI_HOLD outcome=runs_unread") == 1, out
	assert "outcome=deferred" not in out
	assert len(_ci_dispatches(h)) == 1
	assert not any("actions/runs?status=" in c for c in h.calls), h.calls


def test_healthy_holder_tick_gate_hold_without_tick_listing() -> None:
	# Issue #10339: a healthy (fresh) holder makes no active-runs listing, so
	# the tick has no cache to read and the hold fails open (runs_unread).
	# Only a cache seeded in this tick is trusted; a stale, unseeded
	# MT_INFLIGHT_RUNS_ALL_JSON is ignored, and no listing is added.
	env = {**FCI, "MERGE_LEASE_MAX_HOLDERS": "2", "GATE_CACHE": _gate_cache()}
	for prelude in ("", '_MT_LEASE_RUNS_STATE=""; MT_INFLIGHT_RUNS_ALL_JSON="${GATE_CACHE}"'):
		st = _held(_pull(4), [_pull(5)])
		st["active_runs"] = json.loads(_gate_cache())
		h, out = _tick(st, env, prelude=prelude)
		assert "pr=5 base=main mode=tick outcome=skipped reason=final_ci_pending" in out, (prelude, out)
		assert out.count("RELEASE_GATE_FINAL_CI_HOLD outcome=runs_unread") == 1, (prelude, out)
		assert "outcome=deferred" not in out, (prelude, out)
		assert len(_ci_dispatches(h)) == 1, prelude
		assert not any("actions/runs?status=" in c for c in h.calls), (prelude, h.calls)
	# A cache the release pass seeded in this tick holds the dispatch.
	st = _held(_pull(4), [_pull(5)])
	st["active_runs"] = json.loads(_gate_cache())
	prelude = '_MT_LEASE_RUNS_SEEDED=1; _MT_LEASE_RUNS_STATE=ok; _MT_LEASE_RUNS_JSON="${GATE_CACHE}"'
	h, out = _tick(st, env, prelude=prelude)
	assert out.count("RELEASE_GATE_FINAL_CI_HOLD outcome=deferred") == 1, out
	assert _ci_dispatches(h) == []
	assert WAIT in h.state["labels"]["5"]
	assert "pr=4" in h.record()


# Issue #11420: a waiter that is not ready for a reason the lease cannot wait
# out loses ai:merge-lease-wait and goes back to the path that fixes it.
MULTI = {"MERGE_LEASE_MAX_HOLDERS": "2"}


def _wf_run(num: int, status: str, conclusion: str | None = None) -> dict:
	"""A ci.yml run on PR <num>'s head (served by the workflow runs listing)."""
	return {"id": 900 + num, "name": "CI", "display_title": f"CI [pr:{num}]", "status": status, "conclusion": conclusion,
		"event": "workflow_dispatch", "path": f".github/workflows/ci.yml@refs/heads/ai/issue-{num}", "head_sha": _sha(num), "run_attempt": 1}


def _queue_line(out: str) -> str:
	lines = [ln for ln in out.splitlines() if ln.startswith("MERGE_LEASE_QUEUE ")]
	assert len(lines) == 1, out
	return lines[0]


class NotReadyHandBack(unittest.TestCase):
	def test_failed_final_ci_waiter_is_handed_back(self) -> None:
		for state in ("failure", "error"):
			for env in ({}, MULTI):
				st = _free([_pull(5), _pull(6)], [5, 6])
				_gates_ok(st, 5, 6)
				_ci_final(st, 5, state)
				_ci_final(st, 6, "success")
				h, out = _tick(st, {**FCI, **env})
				ctx = (state, env, out)
				self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=final_ci_pending\n", out, ctx)
				self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=handed_back reason=final_ci_failed route=final_ci_repair\n", out, ctx)
				self.assertRegex(out, r"pr=6 base=main mode=tick outcome=granted reason=first_in_queue", ctx)
				self.assertNotIn(WAIT, h.state["labels"]["5"], ctx)
				self.assertEqual(_ci_dispatches(h), [], ctx)
				self.assertTrue(_queue_line(out).endswith(" not_ready=1"), ctx)
				self.assertNotRegex(_queue_line(out), r"order=[^ ]*\b5\b", ctx)
				self.assertEqual(_skips(h.record()), [], ctx)

	def test_acceptance_unmet_approved_waiter_gets_final_ci_and_keeps_its_place(self) -> None:
		# Issue #11779: ai:acceptance-unmet is advisory. A labelled waiter whose
		# head gate is confirmed (review approved this head) and that has no
		# ci/final gets the base's final-CI dispatch and keeps its queue place.
		for env in ({}, MULTI):
			st = _free([_pull(5), _pull(6)], [5, 6])
			st["labels"]["5"] = [WAIT, ACC_LABEL]
			_gates_ok(st, 5, 6)
			h, out = _tick(st, {**FCI, **env})
			dispatches = _ci_dispatches(h)
			self.assertEqual(len(dispatches), 1, (env, dispatches))
			self.assertIn("pr_number=5", dispatches[0], env)
			self.assertIn(WAIT, h.state["labels"]["5"], (env, out))
			self.assertIn(ACC_LABEL, h.state["labels"]["5"], env)
			self.assertNotIn("pr=5 base=main mode=tick outcome=handed_back", out, env)
			self.assertNotIn("reason=acceptance_unmet", out, env)
			# The later waiter's runs were not read (one dispatch per tick).
			self.assertIn(WAIT, h.state["labels"]["6"], (env, out))

	def test_acceptance_unmet_waiter_is_handed_back_by_its_real_reason(self) -> None:
		for env in ({}, MULTI):
			conflict = _free([dict(_pull(5), mergeable=False, mergeable_state="dirty"), _pull(6)], [5, 6])
			conflict["labels"]["5"] = [WAIT, ACC_LABEL]
			_gates_ok(conflict, 5, 6)
			_ci_final(conflict, 5, "success")
			_ci_final(conflict, 6, "success")
			failed = _free([_pull(5), _pull(6)], [5, 6])
			failed["labels"]["5"] = [WAIT, ACC_LABEL]
			_gates_ok(failed, 5, 6)
			_ci_final(failed, 5, "failure")
			_ci_final(failed, 6, "success")
			for st, line in ((conflict, "reason=conflict route=conflict_resolve"),
					(failed, "reason=final_ci_failed route=final_ci_repair")):
				h, out = _tick(st, {**FCI, **env})
				self.assertIn(f"MERGE_LEASE pr=5 base=main mode=tick outcome=handed_back {line}\n", out, (env, line))
				self.assertNotIn("reason=acceptance_unmet", out, (env, line))
				self.assertNotIn(WAIT, h.state["labels"]["5"], (env, line))
				self.assertIn(ACC_LABEL, h.state["labels"]["5"], (env, line))
				self.assertRegex(out, r"pr=6 base=main mode=tick outcome=granted reason=first_in_queue")

	def test_conflicting_waiter_is_handed_back(self) -> None:
		for env in ({}, MULTI):
			st = _free([dict(_pull(5), mergeable=False, mergeable_state="dirty"), _pull(6)], [5, 6])
			_gates_ok(st, 5, 6)
			_ci_final(st, 5, "success")
			_ci_final(st, 6, "success")
			h, out = _tick(st, {**FCI, **env})
			self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=not_mergeable\n", out, env)
			self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=handed_back reason=conflict route=conflict_resolve\n", out, env)
			self.assertRegex(out, r"pr=6 base=main mode=tick outcome=granted reason=first_in_queue")
			self.assertNotIn(WAIT, h.state["labels"]["5"], env)
			self.assertTrue(_queue_line(out).endswith(" not_ready=1"), (env, out))

	def test_missing_final_ci_waiters_past_the_dispatch_are_handed_back(self) -> None:
		# A waiter with an absent ci/final is handed back only when its own runs
		# listing shows the lease will not start its final CI. ci/final stays
		# absent while a run is in flight, so an in-flight run or a listing the
		# tick did not read keeps the label.
		for env in ({}, MULTI):
			st = _free([_pull(5), _pull(6)], [5, 6])
			_gates_ok(st, 5, 6)
			h, out = _tick(st, {**FCI, **env})
			dispatches = _ci_dispatches(h)
			self.assertEqual(len(dispatches), 1, (env, dispatches))
			self.assertIn("pr_number=5", dispatches[0], env)
			# The dispatched waiter now has a final-CI run: a real wait.
			self.assertIn(WAIT, h.state["labels"]["5"], env)
			# The later waiter's runs were not read (one dispatch per tick).
			self.assertIn(WAIT, h.state["labels"]["6"], (env, out))
			self.assertNotIn("handed_back", out, env)
			self.assertNotIn("not_ready=", out, env)
			# Next tick: the run dispatched for 5 is in flight (ci/final still
			# absent), so 5 keeps its label and 6 gets the dispatch.
			st = _free([_pull(5), _pull(6)], [5, 6])
			_gates_ok(st, 5, 6)
			st["wf_runs"] = {_sha(5): [_wf_run(5, "in_progress")]}
			h, out = _tick(st, {**FCI, **env})
			self.assertIn(WAIT, h.state["labels"]["5"], (env, out))
			self.assertNotIn("handed_back", out, env)
			dispatches = _ci_dispatches(h)
			self.assertEqual(len(dispatches), 1, (env, dispatches))
			self.assertIn("pr_number=6", dispatches[0], env)
			# A failed runs read keeps the label too.
			st = _free([_pull(5), _pull(6)], [5, 6])
			_gates_ok(st, 5, 6)
			st["fail"] = [f"head_sha={_sha(5)}"]
			h, out = _tick(st, {**FCI, **env})
			self.assertIn(WAIT, h.state["labels"]["5"], (env, out))
			self.assertNotIn("pr=5 base=main mode=tick outcome=handed_back", out, env)
			# Issue #12119: one or two cancelled runs (`dispatch only_unfinished`)
			# get a new final-CI run from the tick, and 5 keeps its label.
			st = _free([_pull(5), _pull(6)], [5, 6])
			_gates_ok(st, 5, 6)
			st["wf_runs"] = {_sha(5): [_wf_run(5, "completed", "cancelled")]}
			h, out = _tick(st, {**FCI, **env})
			self.assertIn(WAIT, h.state["labels"]["5"], (env, out))
			self.assertNotIn("handed_back", out, env)
			dispatches = _ci_dispatches(h)
			self.assertEqual(len(dispatches), 1, (env, dispatches))
			self.assertIn("pr_number=5", dispatches[0], env)
			# From the third cancelled run the lease does not start one: the
			# final-CI sweep dispatches those, so 5 is handed back and 6 still
			# gets the dispatch.
			st = _free([_pull(5), _pull(6)], [5, 6])
			_gates_ok(st, 5, 6)
			st["wf_runs"] = {_sha(5): [dict(_wf_run(5, "completed", "cancelled"), id=950 + i) for i in range(3)]}
			h, out = _tick(st, {**FCI, **env})
			self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=handed_back reason=final_ci_missing route=final_ci_sweep\n", out, env)
			self.assertNotIn(WAIT, h.state["labels"]["5"], env)
			self.assertTrue(_queue_line(out).endswith(" not_ready=1"), (env, out))
			dispatches = _ci_dispatches(h)
			self.assertEqual(len(dispatches), 1, (env, dispatches))
			self.assertIn("pr_number=6", dispatches[0], env)
			# A failed label DELETE is not reported as a hand-back.
			st["fail"] = ["issues/5/labels/ai%3Amerge-lease-wait"]
			h, out = _tick(st, {**FCI, **env})
			self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=handback_failed reason=final_ci_missing route=final_ci_sweep\n", out, env)
			self.assertNotIn("outcome=handed_back", out, env)
			self.assertNotIn("not_ready=", out, env)
			self.assertIn(WAIT, h.state["labels"]["5"], env)
			# A fork head with absent ci/final keeps its only route (the idle fallback).
			fork = _pull(5)
			fork["head"] = dict(fork["head"], repo={"full_name": "someone/fork"})
			st = _free([fork, _pull(6)], [5, 6])
			_gates_ok(st, 5, 6)
			h, out = _tick(st, {**FCI, **env})
			self.assertIn(WAIT, h.state["labels"]["5"], env)
			self.assertNotIn("pr=5 base=main mode=tick outcome=handed_back", out, env)
			self.assertIn(WAIT, h.state["labels"]["6"], (env, out))
			self.assertEqual(len(_ci_dispatches(h)), 1, env)
			# A release gate holding the dispatch keeps every absent waiter labelled.
			st = _free([_pull(5), _pull(6)], [5, 6])
			_gates_ok(st, 5, 6)
			prelude = '_MT_LEASE_RUNS_SEEDED=1; _MT_LEASE_RUNS_STATE=ok; _MT_LEASE_RUNS_JSON="${GATE_CACHE}"'
			h, out = _tick(st, {**FCI, **env, "GATE_CACHE": _gate_cache()}, prelude=prelude)
			self.assertIn("RELEASE_GATE_FINAL_CI_HOLD outcome=deferred", out, env)
			self.assertNotIn("handed_back", out, env)
			self.assertNotIn("not_ready=", out, env)
			self.assertIn(WAIT, h.state["labels"]["5"], env)
			self.assertIn(WAIT, h.state["labels"]["6"], env)
			self.assertEqual(_ci_dispatches(h), [], env)

	def test_handback_treats_a_label_already_gone_as_handed_back(self) -> None:
		# A 404 on the DELETE (the label was removed concurrently) is the
		# hand-back's end state; any other DELETE failure is handback_failed.
		for err, rc, outcome in (("gh: Label does not exist (HTTP 404)", 0, "handed_back"),
				("gh: Server Error (HTTP 502)", 1, "handback_failed")):
			h = _Harness({})
			stub = f'_safe_gh_jq() {{ echo "{err}" >&2; return 1; }}'
			res = h.train_fn(f'{stub}\n_mt_merge_lease_not_ready_handback 5 main conflict; echo "rc=$?"')
			out = res.stdout + res.stderr
			self.assertIn(f"MERGE_LEASE pr=5 base=main mode=tick outcome={outcome} reason=conflict route=conflict_resolve\n", out, err)
			self.assertIn(f"rc={rc}\n", out, err)

	def test_pending_waiter_keeps_its_label(self) -> None:
		for env in ({}, MULTI):
			st = _free([_pull(5), _pull(6)], [5, 6])
			_gates_ok(st, 5, 6)
			_ci_final(st, 5, "pending")
			_ci_final(st, 6, "success")
			h, out = _tick(st, {**FCI, **env})
			self.assertIn("pr=5 base=main mode=tick outcome=skipped reason=final_ci_pending\n", out, env)
			self.assertNotIn("handed_back", out, env)
			self.assertNotIn("not_ready=", out, env)
			self.assertIn(WAIT, h.state["labels"]["5"], env)
			self.assertRegex(out, r"pr=6 base=main mode=tick outcome=granted reason=first_in_queue")

	def test_ready_waiter_with_acceptance_label_is_still_granted(self) -> None:
		# Grant rules are unchanged: only a waiter found not ready is classified.
		for env in ({}, MULTI):
			st = _free([dict(_pull(5), mergeable=True, mergeable_state="clean")], [5])
			st["labels"]["5"] = [WAIT, ACC_LABEL]
			_gates_ok(st, 5)
			_ci_final(st, 5, "success")
			h, out = _tick(st, {**FCI, **env})
			self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted reason=first_in_queue", out, env)
			self.assertNotIn("handed_back", out, env)
			self.assertIn("pr=5", h.record())

	def test_switch_off_keeps_todays_lines_and_labels(self) -> None:
		def scenarios() -> list[dict]:
			failed = _free([_pull(5), _pull(6)], [5, 6])
			_gates_ok(failed, 5, 6)
			_ci_final(failed, 5, "failure")
			_ci_final(failed, 6, "success")
			conflict = _free([dict(_pull(5), mergeable=False), _pull(6)], [5, 6])
			_gates_ok(conflict, 5, 6)
			_ci_final(conflict, 5, "success")
			_ci_final(conflict, 6, "success")
			absent = _free([_pull(5), _pull(6)], [5, 6])
			_gates_ok(absent, 5, 6)
			acceptance = _free([_pull(5), _pull(6)], [5, 6])
			acceptance["labels"]["5"] = [WAIT, ACC_LABEL]
			_gates_ok(acceptance, 5, 6)
			return [failed, conflict, absent, acceptance]
		for value in ("false", "FALSE", " False "):
			for env in ({}, MULTI):
				for idx, st in enumerate(scenarios()):
					off, out_off = _tick(st, {**FCI, **env, "MERGE_LEASE_QUEUE_READY_ONLY_ENABLED": value})
					today, out_today = _tick(st, {**FCI, **env}, prelude=f"unset -f {NR_FUNCS}")
					ctx = (value, env, idx)
					self.assertEqual(_lease_lines(out_off), _lease_lines(out_today), ctx)
					self.assertEqual(off.state["labels"], today.state["labels"], ctx)
					self.assertEqual(_ci_dispatches(off), _ci_dispatches(today), ctx)
					self.assertNotIn("handed_back", out_off, ctx)
					self.assertNotIn("not_ready=", out_off, ctx)
					granted = set(re.findall(r"MERGE_LEASE pr=(\d+) base=main mode=tick outcome=granted", out_off))
					for pr in ("5", "6"):
						if pr not in granted:
							self.assertIn(WAIT, off.state["labels"][pr], ctx)


# Issue #12119: a waiter whose every final-CI run was cancelled (its summary
# `lint` check red) keeps its label and gets one new final-CI run from the
# tick, at most for 2 cancelled runs per head. Module level so the plan's
# acceptance targets `path::name` resolve under pytest.
CXL_ENV = {**FCI, "ORCH_FINAL_MERGE_REQUIRED_CHECKS": "lint", "AUTO_MERGE_REQUIRED_CI_CHECK": "lint"}


def _cxl_runs(num: int, count: int) -> list[dict]:
	return [{"id": 51931686656 + num * 10 + i, "name": "CI", "display_title": f"CI [pr:{num}] [delta]", "status": "completed",
		"conclusion": "cancelled", "event": "workflow_dispatch", "path": f".github/workflows/ci.yml@refs/heads/ai/issue-{num}",
		"head_sha": _sha(num), "run_attempt": 1} for i in range(count)]


def _cxl_seed(st: dict, num: int, count: int) -> None:
	runs = _cxl_runs(num, count)
	st.setdefault("runs", {})[_sha(num)] = runs
	st.setdefault("wf_runs", {})[_sha(num)] = runs
	newest = runs[-1]["id"]
	url = f"https://github.com/owner/repo/actions/runs/{newest}/job/"
	st.setdefault("check_runs", {})[_sha(num)] = [
		{"id": 1, "name": "tests-system-python (31)", "status": "completed", "conclusion": "cancelled", "details_url": url + "1"},
		{"id": 2, "name": "budget-watch", "status": "completed", "conclusion": "cancelled", "details_url": url + "2"},
		{"id": 3, "name": "final-ci-failed", "status": "completed", "conclusion": "cancelled", "details_url": url + "3"},
		{"id": 4, "name": "lint", "status": "completed", "conclusion": "failure", "details_url": url + "4"}]


def _cxl_free(nums: list[int], count: int) -> dict:
	st = _free([_pull(n) for n in nums], nums)
	_gates_ok(st, *nums)
	for n in nums:
		_cxl_seed(st, n, count)
	return st


def test_cancelled_final_ci_waiter_gets_one_final_ci_start() -> None:
	for env in ({}, MULTI):
		for count in (1, 2):
			ctx = (env, count)
			h, out = _tick(_cxl_free([5], count), {**CXL_ENV, **env})
			assert "MERGE_LEASE pr=5 base=main mode=tick outcome=held reason=final_ci_cancelled\n" in out, (ctx, out)
			assert "pr=5 base=main mode=tick outcome=skipped reason=final_ci_pending" in out, (ctx, out)
			assert "reason=final_ci_failed" not in out, (ctx, out)
			assert "pr=5 base=main mode=tick outcome=handed_back" not in out, (ctx, out)
			assert "pr=5 base=main mode=tick outcome=granted" not in out, (ctx, out)
			dispatches = _ci_dispatches(h)
			assert len(dispatches) == 1, (ctx, dispatches)
			assert "pr_number=5" in dispatches[0], (ctx, dispatches)
			assert WAIT in h.state["labels"]["5"], (ctx, out)
		# One start per base per tick: the second cancelled-only waiter waits.
		h, out = _tick(_cxl_free([5, 6], 1), {**CXL_ENV, **env})
		dispatches = _ci_dispatches(h)
		assert len(dispatches) == 1, (env, dispatches)
		assert "pr_number=5" in dispatches[0], (env, dispatches)
		assert WAIT in h.state["labels"]["5"], (env, out)
		assert WAIT in h.state["labels"]["6"], (env, out)


def test_third_cancelled_final_ci_run_answers_as_today() -> None:
	for env in ({}, MULTI):
		h, out = _tick(_cxl_free([5], 3), {**CXL_ENV, **env})
		assert "MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=final_ci_failed" in out, (env, out)
		assert "final_ci_cancelled" not in out, (env, out)
		assert _ci_dispatches(h) == [], (env, h.state.get("dispatched"))
		assert WAIT not in h.state["labels"]["5"], (env, out)


def test_cancelled_final_ci_never_makes_the_waiter_ready() -> None:
	st = _cxl_free([5], 1)
	h = _Harness(st)
	body = (f'_merge_lease_pr_eligible 5 "{_sha(5)}" "" false main pipeline-bot "" "{WAIT}"; echo "elig=$?"\n'
		f'_merge_lease_pr_ready 5 "{_sha(5)}" main; '
		'echo "ready=$? reason=${MERGE_LEASE_NOT_READY_REASON:-} state=${MERGE_LEASE_FINAL_CI_STATE:-}"')
	out = h.lib(body, CXL_ENV)
	text = out.stdout + out.stderr
	assert "outcome=held reason=final_ci_cancelled" in text, text
	assert "elig=0" in text, text
	assert "ready=1 reason=final_ci_pending state=absent" in text, text
	# In the tick nothing is granted while ci/final is absent.
	for env in ({}, MULTI):
		h2, out2 = _tick(_cxl_free([5], 2), {**CXL_ENV, **env})
		assert "pr=5 base=main mode=tick outcome=granted" not in out2, (env, out2)
		assert "pr=5" not in h2.record(), (env, h2.record())


def test_cancelled_final_ci_waiter_is_never_the_ready_fallback() -> None:
	# Issue #12227: past the idle window, a final_ci_cancelled waiter is not
	# granted as ready_fallback, whether this tick started its final CI (5)
	# or the one start per base was already spent (6): as a holder its red
	# summary check would revoke it as final_ci_failed on the next tick.
	for env in ({}, MULTI):
		st = _free([_pull(5), _pull(6)], [5, 6], updated=OLD)
		_gates_ok(st, 5, 6)
		for n in (5, 6):
			_cxl_seed(st, n, 1)
		h, out = _tick(st, {**CXL_ENV, **env})
		assert "outcome=held reason=final_ci_cancelled" in out, (env, out)
		assert "reason=ready_fallback" not in out, (env, out)
		assert "outcome=granted" not in out, (env, out)
		assert "pr=5" not in h.record() and "pr=6" not in h.record(), (env, h.record())
		assert WAIT in h.state["labels"]["5"] and WAIT in h.state["labels"]["6"], (env, out)
		assert len(_ci_dispatches(h)) == 1, (env, h.state.get("dispatched"))


def test_cancelled_final_ci_judge_decision_waiter_is_not_granted() -> None:
	# Issue #12227: an unconfirmed (judge_decision) waiter skips the ci/final
	# readiness check in both ticks, so it keeps today's final_ci_failed.
	for env in ({}, MULTI):
		st = _free([_pull(5)], [5])
		st.setdefault("statuses", {})[_sha(5)] = [{"context": "ai-review/judge-merge-pending", "state": "success", "creator": {"login": "pipeline-bot"}}]
		_cxl_seed(st, 5, 1)
		h, out = _tick(st, {**CXL_ENV, **env})
		assert "pr=5 base=main mode=tick outcome=skipped reason=final_ci_failed" in out, (env, out)
		assert "final_ci_cancelled" not in out and "outcome=granted" not in out, (env, out)
		assert "pr=5" not in h.record(), (env, h.record())


class ConflictRelease(unittest.TestCase):
	def test_conflicting_holder_is_released_once(self) -> None:
		st = _held(dict(_pull(4), mergeable=False, mergeable_state="dirty"), [_pull(5)])
		h, out = _tick(st)
		self.assertRegex(out, r"MERGE_LEASE pr=4 base=main mode=tick outcome=released reason=released_conflict held_s=(\d+|-) merged=false\n")
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", out)
		self.assertIn(CONFLICT_LABEL, h.state["labels"]["4"])
		rec = h.record()
		self.assertIn("pr=5", rec)
		self.assertIn(f"4:{_sha(4)}:released_conflict", _skips(rec), "a hard entry until the head changes")
		# The label makes it once per PR: the same holder carrying it keeps its slot.
		st = _held(dict(_pull(4), mergeable=False), [_pull(5)], holder_labels=[CONFLICT_LABEL])
		h, out = _tick(st)
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_open\n", out)

	def test_labelled_conflicting_holder_is_kept(self) -> None:
		st = _held(dict(_pull(4), mergeable=False), [_pull(5)], holder_labels=[CONFLICT_LABEL.upper()])
		h, out = _tick(st)
		self.assertIn("outcome=held reason=holder_open", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)
		self.assertNotIn("gh api repos/owner/repo/pulls/4", h.calls)

	def test_conflicting_holder_kept_without_ready_waiter(self) -> None:
		st = _held(dict(_pull(4), mergeable=False), [dict(_pull(5), mergeable=False)])
		h, out = _tick(st)
		self.assertIn("outcome=held reason=holder_open", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)
		self.assertNotIn(CONFLICT_LABEL, h.state["labels"]["4"])

	def test_no_waiter_makes_no_holder_read(self) -> None:
		st = _held(dict(_pull(4), mergeable=False), [])
		h, out = _tick(st)
		self.assertIn("outcome=held reason=holder_open", out)
		self.assertNotIn("gh api repos/owner/repo/pulls/4", h.calls)

	def test_label_failure_keeps_the_holder(self) -> None:
		st = _held(dict(_pull(4), mergeable=False), [_pull(5)])
		st["fail"] = ["issues/4/labels"]
		h, out = _tick(st)
		self.assertIn("outcome=label_failed reason=conflict_released_label", out)
		self.assertIn("outcome=held reason=holder_open", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_release_write_failure_removes_the_label(self) -> None:
		# The label is the one-time marker (D6): a holder whose release write
		# failed was not released, so it must not keep it.
		for env in ({}, {"MERGE_LEASE_MAX_HOLDERS": "2"}):
			st = _held(dict(_pull(4), mergeable=False), [_pull(5)])
			st["fail"] = ["git/refs/"]
			h, out = _tick(st, env)
			self.assertIn("pr=4 base=main mode=tick outcome=write_failed reason=released_conflict", out, env)
			self.assertNotIn(CONFLICT_LABEL, h.state["labels"]["4"], env)
			self.assertEqual(h.state["refs"][REF], "c" * 40, env)

	def test_lost_race_keeps_the_label_a_winner_relies_on(self) -> None:
		# rc=3: the refused write re-read the winning record. The label stays
		# only when that record shows the winner released the holder for a
		# conflict (a `4:<head>:released_conflict` skip entry; D6). A record
		# that still holds it, or that dropped it for another reason (expired,
		# revoked_idle), takes the label this tick added off again.
		conflict_skip = [f"4:{_sha(4)}:released_conflict"]
		for env in ({}, {"MERGE_LEASE_MAX_HOLDERS": "2"}):
			now = int(time.time())
			for winner_record, label_kept in ((_record(4, state="released", paths="", skips=conflict_skip), True),
					(_record(5, acquired=now, updated=now, skips=conflict_skip), True),
					(_record(4, state="released", paths="", skips=[f"4:{_sha(4)}:expired"]), False),
					# A released_conflict entry on another head than the one this
					# tick listed (the winner saw H1, this tick H2) still proves the
					# one conflict release happened, so the label stays.
					(_record(4, state="released", paths="", skips=[f"4:{'e' * 40}:released_conflict"]), True),
					(_record(4, state="released", paths="", skips=[f"4:{'e' * 40}:released_conflict", f"4:{_sha(4)}:expired"]), True),
					(_record(4, state="released", paths="", skips=[f"4:{'e' * 40}:released_conflict", f"4:{_sha(4)}:released_conflict"]), True),
					(_record(4, state="released", paths=""), False),
					(_record(5, acquired=now, updated=now), False),
					(_record(4, acquired=now, updated=now), False)):
				st = _held(dict(_pull(4), mergeable=False), [_pull(5)])
				winner = "d" * 40
				st["commits"][winner] = {"message": winner_record, "tree": "f" * 40, "parents": ["c" * 40]}
				st["move_ref_on_patch"] = {REF: winner}
				h, out = _tick(st, env)
				self.assertIn("outcome=lost_race reason=released_conflict", out, (env, winner_record))
				self.assertEqual(CONFLICT_LABEL in h.state["labels"]["4"], label_kept, (env, winner_record, out))
				self.assertNotIn("repos/owner/repo/issues/5/labels/", " ".join(h.calls), (env, winner_record))

	def test_waiter_scan_and_grant_read_each_waiter_once(self) -> None:
		# Issue #11331: merge-on-grant adds its own pre-merge open-guard read
		# of the granted PR (tests/test_merge_lease_merge_on_grant.py); it is
		# switched off here so this test keeps checking the readiness cache.
		for env in ({"ENABLE_AUTO_MERGE": "false"}, {"MERGE_LEASE_MAX_HOLDERS": "2", "ENABLE_AUTO_MERGE": "false"}):
			st = _held(dict(_pull(4), mergeable=False), [dict(_pull(5), mergeable=False), _pull(6)])
			h, out = _tick(st, env)
			self.assertIn("pr=4 base=main mode=tick outcome=released reason=released_conflict", out, env)
			self.assertIn("pr=6 base=main mode=tick outcome=granted", out, env)
			for n in (5, 6):
				self.assertEqual(h.calls.count(f"gh api repos/owner/repo/pulls/{n}"), 1, (env, n, h.calls))

	def test_multi_holder_conflicting_holder_is_released(self) -> None:
		st = _held(dict(_pull(4), mergeable=False), [_pull(5)])
		h, out = _tick(st, {"MERGE_LEASE_MAX_HOLDERS": "2"})
		self.assertIn("pr=4 base=main mode=tick outcome=released reason=released_conflict", out)
		self.assertIn(CONFLICT_LABEL, h.state["labels"]["4"])
		self.assertIn(f"4:{_sha(4)}:released_conflict", _skips(h.record()))


class SwitchesOff(unittest.TestCase):
	def _scenarios(self) -> list[tuple[dict, dict[str, str]]]:
		pending = _free([_pull(5), _pull(6)], [5, 6])
		_gates_ok(pending, 5, 6)
		_ci_final(pending, 5, "pending")
		_ci_final(pending, 6, "success")
		idle = _free([dict(_pull(5), mergeable=False)], [5], updated=OLD)
		_gates_ok(idle, 5)
		conflict = _held(dict(_pull(4), mergeable=False), [_pull(5)])
		return [(pending, FCI), (idle, FCI), (conflict, {}), (conflict, {"MERGE_LEASE_MAX_HOLDERS": "2"})]

	def test_both_switches_false_match_today(self) -> None:
		for st, env in self._scenarios():
			off, out_off = _tick(st, {**env, **OFF})
			today, out_today = _tick(st, env, prelude=f"unset -f {NEW_FUNCS}")
			self.assertEqual(_lease_lines(out_off), _lease_lines(out_today), env)
			# Multi-holder rows carry epoch times inline (holder=<pr> <head> <exp> <acq> <upd>).
			self.assertEqual(re.sub(r"\b\d{10}\b", "N", _stable_record(off.record())),
				re.sub(r"\b\d{10}\b", "N", _stable_record(today.record())), env)
			self.assertEqual(_stable_calls(off.calls), _stable_calls(today.calls), env)
			for token in ("final_ci_pending", "not_mergeable", "ready_fallback", "released_conflict"):
				self.assertNotIn(token, out_off)

	def test_only_false_turns_a_switch_off(self) -> None:
		h = _Harness({})
		body = ('for v in true TRUE 1 off "" " False "; do MERGE_LEASE_READY_GRANT_ENABLED="$v"; '
			'_merge_lease_ready_grant_enabled && echo "on:$v" || echo "off:$v"; done')
		out = h.lib(body).stdout
		self.assertEqual(out.split("\n")[:6], ["on:true", "on:TRUE", "on:1", "on:off", "on:", "off: False "])

	def test_bad_label_value_uses_the_default(self) -> None:
		h = _Harness({})
		for value in ("", "a,b", "x" * 51, "bad\nlabel"):
			out = h.lib('_merge_lease_conflict_released_label', {"MERGE_LEASE_CONFLICT_RELEASED_LABEL": value}).stdout
			self.assertEqual(out, CONFLICT_LABEL + "\n", repr(value))
		out = h.lib('_merge_lease_conflict_released_label', {"MERGE_LEASE_CONFLICT_RELEASED_LABEL": "ai:custom"}).stdout
		self.assertEqual(out, "ai:custom\n")


NEW_LINES = (
	"MERGE_LEASE_READY_GRANT_ENABLED: ${{ vars.MERGE_LEASE_READY_GRANT_ENABLED || 'true' }}",
	"MERGE_LEASE_CONFLICT_RELEASE_ENABLED: ${{ vars.MERGE_LEASE_CONFLICT_RELEASE_ENABLED || 'true' }}",
	"MERGE_LEASE_CONFLICT_RELEASED_LABEL: ${{ vars.MERGE_LEASE_CONFLICT_RELEASED_LABEL || 'ai:merge-lease-conflict-released' }}",
)


def _step_block(lines: list[str], idx: int) -> list[str]:
	start = idx
	while start > 0 and not re.match(r"^\s+- name:", lines[start]):
		start -= 1
	end = idx + 1
	while end < len(lines) and not re.match(r"^\s+- name:", lines[end]):
		end += 1
	return lines[start:end]


class Wiring(unittest.TestCase):
	def test_switch_lines_follow_every_idle_minutes_line(self) -> None:
		for path, count in ((POLL, 4), (CLOSE, 1), (REVIEW, 3)):
			lines = path.read_text().splitlines()
			idle = [i for i, ln in enumerate(lines) if re.match(r"^\s+MERGE_LEASE_IDLE_MINUTES: ", ln)]
			self.assertEqual(len(idle), count, path.name)
			for i in idle:
				indent = lines[i][: len(lines[i]) - len(lines[i].lstrip())]
				self.assertEqual(lines[i + 1:i + 4], [indent + x for x in NEW_LINES], f"{path.name}:{i + 1}")

	def test_poll_and_close_ticks_set_the_final_ci_workflow(self) -> None:
		for path in (POLL, CLOSE):
			lines = path.read_text().splitlines()
			for i, ln in enumerate(lines):
				if re.match(r"^\s+MERGE_LEASE_IDLE_MINUTES: ", ln):
					block = _step_block(lines, i)
					self.assertTrue(any(re.match(r"^\s+REVIEW_FINAL_CI_WORKFLOW: ", b) for b in block), f"{path.name}:{i + 1}")

	def test_review_has_no_step_level_final_ci_workflow(self) -> None:
		lines = [ln for ln in REVIEW.read_text().splitlines() if re.match(r"^\s+REVIEW_FINAL_CI_WORKFLOW: ", ln)]
		self.assertEqual(lines, ["  REVIEW_FINAL_CI_WORKFLOW: ${{ inputs.final_ci_workflow || '' }}"])

	def test_script_defaults_and_docs(self) -> None:
		lib = LIB.read_text()
		for default in ("${MERGE_LEASE_READY_GRANT_ENABLED:-true}", "${MERGE_LEASE_CONFLICT_RELEASE_ENABLED:-true}",
				"${MERGE_LEASE_CONFLICT_RELEASED_LABEL:-ai:merge-lease-conflict-released}"):
			self.assertIn(default, lib)
		readme = (REPO_ROOT / "README.md").read_text()
		for name in ("MERGE_LEASE_READY_GRANT_ENABLED", "MERGE_LEASE_CONFLICT_RELEASE_ENABLED", "MERGE_LEASE_CONFLICT_RELEASED_LABEL"):
			self.assertIn(f"| `{name}` | No |", readme)


# Issue #12389 (merge queue controller Phase 3, Refs #12239): the auto-merge
# fast path. A ready owned PR still merges along today's path; when the path
# would defer an owned PR it writes no merge-lease wait label and logs the
# stand-down; a PR the controller does not own is unchanged.
class ControllerFastPath(unittest.TestCase):
	AUTO = REPO_ROOT / "scripts" / "review_enable_auto_merge.sh"

	def _wait(self, flag: str) -> tuple[_Harness, str]:
		st = _held(_pull(3), [_pull(5)])
		st["labels"]["5"] = []
		st["files"]["5"] = ["shared.py"]
		h = _Harness(st)
		res = h.lib(f"MERGE_CONTROLLER_OWNED_SKIP_WAIT_LABEL={flag} _merge_lease_gate 5 main {_sha(5)} update; echo RC=$?")
		return h, res.stdout + res.stderr

	def test_owned_lease_wait_writes_no_label(self) -> None:
		h, out = self._wait("true")
		self.assertIn("RC=1", out)
		self.assertIn("MERGE_CONTROLLER_STANDDOWN actor=lease_wait_label pr=5", out)
		self.assertNotIn(WAIT, h.state.get("labels", {}).get("5", []))

	def test_not_owned_lease_wait_is_unchanged(self) -> None:
		h, out = self._wait("")
		self.assertIn("RC=1", out)
		self.assertNotIn("MERGE_CONTROLLER_STANDDOWN", out)
		self.assertIn(WAIT, h.state["labels"]["5"])

	# Runtime pairs for the shipped script: a fake gh, the real library with
	# _mc_owns stubbed as "owned" (its own checks are covered in
	# tests/test_merge_controller_act.py McOwns) and the freshness/checks
	# calls stubbed, so the real _mc_owns_enabled mode parse and the script's
	# _mc_fast_owned wiring run end to end.
	FAKE_GH = (
		"#!/usr/bin/env python3\n"
		"import os, sys\n"
		"args = sys.argv[1:]\n"
		"open(os.environ['FAKE_CALLS'], 'a').write(' '.join(args) + '\\n')\n"
		# Issue #12533: the must-fix hold lists open issues; none match here.
		"if args[:2] == ['issue', 'list']:\n"
		"\tsys.stdout.write('[]\\n')\n"
		"\tsys.exit(0)\n"
		# Issue #12765: the security hold reads the PR comments; no record here.
		"if args and args[0] == 'api' and any('/comments?per_page=100' in a for a in args) and '-X' not in args:\n"
		"\tsys.stdout.write('[[]]\\n')\n"
		"\tsys.exit(0)\n"
		"if args and args[0] == 'api' and any('/pulls/' in a for a in args) and '-X' not in args:\n"
		"\tsys.stdout.write(os.environ['FAKE_PULL'])\n"
		"sys.exit(0)\n"
	)
	SHIM = (
		'source "${REAL_PR_CHECKS_LIB}"\n'
		'_mc_owns() { echo "OWNS_CALL $*" >> "${FAKE_CALLS}"; return 0; }\n'
		'_pr_merge_open_guard() { return 0; }\n'
		'_pr_base_sync_inline_merge() { return 1; }\n'
		'_pr_base_fresh_for_merge() { echo "FRESH_CALL skip_label=${MERGE_CONTROLLER_OWNED_SKIP_WAIT_LABEL:-}" >> "${FAKE_CALLS}"; '
		'PR_BASE_FRESH_UPDATE_OUTCOME=""; if [ "${STUB_FRESH:-ok}" = lease_wait ]; then PR_BASE_FRESHNESS_OUTCOME=lease_wait; return 1; fi; '
		'PR_BASE_FRESHNESS_OUTCOME=fresh; return 0; }\n'
		'_pr_wait_for_required_checks() { PR_CHECKS_WAIT_WAITED_S=0; if [ "${STUB_WAIT:-ok}" = failed ]; then PR_CHECKS_WAIT_OUTCOME=failed; return 1; fi; '
		'PR_CHECKS_WAIT_OUTCOME=ok; return 0; }\n'
	)

	def _script(self, env: dict) -> tuple[str, list[str]]:
		tmp = Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, tmp, True)
		scripts = tmp / "scripts"
		scripts.mkdir()
		shutil.copy(self.AUTO, scripts / "review_enable_auto_merge.sh")
		shutil.copy(REPO_ROOT / "scripts" / "gh_helpers.sh", scripts / "gh_helpers.sh")
		(scripts / "pr_checks_lib.sh").write_text(self.SHIM)
		(scripts / "review_single_issue_security_pass.sh").write_text("echo SINGLE_ISSUE_SECURITY_PASS_FOLLOWUP_MERGE=allow\n")
		bin_dir = tmp / "bin"
		bin_dir.mkdir()
		(bin_dir / "gh").write_text(self.FAKE_GH)
		(bin_dir / "gh").chmod(0o755)
		calls = tmp / "calls.log"
		calls.write_text("")
		(tmp / "env").write_text("")
		pull = json.dumps({"number": 5, "state": "open", "draft": False, "body": "",
			"head": {"sha": _sha(5), "ref": "ai/issue-5", "repo": {"full_name": "owner/repo"}}, "base": {"ref": "main"}})
		run_env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "MERGE_CONTROLLER_"))}
		run_env.update({"PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_CALLS": str(calls), "FAKE_PULL": pull,
			"REAL_PR_CHECKS_LIB": str(REPO_ROOT / "scripts" / "pr_checks_lib.sh"), "GITHUB_REPOSITORY": "owner/repo",
			"PR_NUMBER": "5", "ENABLE_AUTO_MERGE": "true", "FORWARD_MERGE_FALLBACK_AUTO_MERGE": "true",
			"ORCH_INTEGRATION_BRANCH_PATTERN": "^orchestrator/project-", "INITIAL_HEAD_SHA": _sha(5),
			"GITHUB_ENV": str(tmp / "env"), "REVIEW_FINAL_CI_WORKFLOW": "", "PYTHONDONTWRITEBYTECODE": "1", **env})
		res = subprocess.run(["bash", str(scripts / "review_enable_auto_merge.sh")], cwd=tmp, env=run_env,
			capture_output=True, text=True, timeout=120)
		self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
		return res.stdout + res.stderr, calls.read_text().splitlines()

	def test_fast_path_defer_on_and_shadow(self) -> None:
		out, calls = self._script({"MERGE_CONTROLLER_MODE": "on", "STUB_FRESH": "lease_wait"})
		self.assertIn("MERGE_CONTROLLER_STANDDOWN actor=auto_merge pr=5", out)
		self.assertIn("FRESH_CALL skip_label=true", calls)
		self.assertFalse(any(c.startswith("pr merge") or "/labels" in c and "-X" in c for c in calls), calls)
		out, calls = self._script({"MERGE_CONTROLLER_MODE": "shadow", "STUB_FRESH": "lease_wait"})
		self.assertNotIn("MERGE_CONTROLLER_STANDDOWN", out)
		self.assertIn("FRESH_CALL skip_label=", calls)
		self.assertFalse(any(c.startswith("OWNS_CALL") for c in calls), "shadow makes no ownership call")

	def test_fast_path_refuse_on_and_shadow(self) -> None:
		out, calls = self._script({"MERGE_CONTROLLER_MODE": "on", "STUB_WAIT": "failed"})
		self.assertIn("action=refuse reason=required_checks_failed", out)
		self.assertIn("MERGE_CONTROLLER_STANDDOWN actor=auto_merge pr=5", out)
		self.assertFalse(any(c.startswith("pr merge") for c in calls), calls)
		out, _calls = self._script({"MERGE_CONTROLLER_MODE": "shadow", "STUB_WAIT": "failed"})
		self.assertIn("action=refuse reason=required_checks_failed", out)
		self.assertNotIn("MERGE_CONTROLLER_STANDDOWN", out)

	def test_fast_path_ready_owned_pr_still_merges(self) -> None:
		out, calls = self._script({"MERGE_CONTROLLER_MODE": "on"})
		self.assertNotIn("MERGE_CONTROLLER_STANDDOWN", out)
		self.assertTrue(any(c.startswith("OWNS_CALL main owner/repo success - 5 ") for c in calls), calls)
		self.assertIn(f"pr merge 5 --repo owner/repo --squash --auto --match-head-commit {_sha(5)}", calls)

	def test_fast_path_wiring(self) -> None:
		text = self.AUTO.read_text()
		# Ownership is computed once, before the first freshness gate.
		self.assertEqual(text.count('_mc_fast_owned="true"'), 1)
		self.assertLess(text.index('_mc_fast_owned="true"'), text.index("PR_BASE_SYNC_INLINE_CALLER=true _pr_base_fresh_for_merge"))
		# The label switch is scoped to exactly the two freshness calls.
		self.assertEqual(text.count('MERGE_CONTROLLER_OWNED_SKIP_WAIT_LABEL="${_mc_fast_skip_label}" PR_BASE_SYNC_INLINE_CALLER=true _pr_base_fresh_for_merge'), 2)
		self.assertNotIn("export MERGE_CONTROLLER_OWNED_SKIP_WAIT_LABEL", text)
		# Two defers and the required-checks refusal log the stand-down.
		self.assertEqual(text.count('[ "${_mc_fast_owned}" != "true" ] || echo "MERGE_CONTROLLER_STANDDOWN actor=auto_merge pr=${PR_NUMBER}"'), 3)
		# A ready owned PR still merges: the squash and merge-commit calls are
		# not gated on ownership and stay bound to the reviewed head.
		tail = text[text.index('echo "Enabling auto-merge (squash) on PR'):]
		self.assertNotIn("_mc_fast_owned", tail)
		self.assertIn('--squash --auto --match-head-commit "${INITIAL_HEAD_SHA}"', tail)
		# An owned PR whose state was unreadable gets no pending mark.
		guard = text[text.index("review_enable_auto_merge_open_guard()"):text.index("# Final CI at the end of review")]
		self.assertLess(guard.index('"${_mc_fast_owned:-false}" = "true"'), guard.index("_pr_final_ci_merge_pending_mark"))


if __name__ == "__main__":
	unittest.main()
