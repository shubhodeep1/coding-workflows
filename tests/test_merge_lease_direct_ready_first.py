#!/usr/bin/env python3
"""Ready-first on the direct merge-lease acquire (issue #10317, change 1;
Refs #10097, Refs #10098).

The ready-first rule of #10098 only applied to a waiter the tick grants. A PR
that found the slot free took it directly from _pr_base_fresh_for_merge's
overlap branch, so its approved head had no green full final CI run and the
update head's final CI fell back to the full suite
(reason=approved_head_not_full_green) while the PR held the slot: PR #10247
held the lease for 2 hours (review run 46214302418). Now that path passes
`ready_first`: a head with a green head gate and no `ci/final` success gets
its final CI dispatched and waits labelled, without a slot.

These tests drive the shipped library (scripts/pr_checks_lib.sh) through the
stateful fake `gh` of tests/test_merge_lease.py.
"""

from __future__ import annotations

import re
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_merge_lease import (  # noqa: E402
	HEAD,
	LIB,
	MAXH,
	REF,
	WAIT,
	_head_gate,
	_Harness,
	_holders,
	_multi_record,
	_pull,
	_record,
	_row,
	_seed_lease,
)

FCI = {"REVIEW_FINAL_CI_WORKFLOW": "ci.yml"}
WAIT_LINE = "MERGE_LEASE pr=5 base=main mode=update outcome=wait reason=final_ci_pending"


def _ci_final(st: dict, state: str, sha: str = HEAD) -> None:
	st.setdefault("statuses", {}).setdefault(sha, []).insert(0,
		{"context": "ci/final", "state": state, "creator": {"login": "github-actions[bot]"}})


def _free(*, pulls: list[dict] | None = None, gate: str | None = "success", final: str | None = None) -> dict:
	st = {"pulls": pulls or [_pull(5)], "files": {"5": ["f5.py"]}}
	if gate is not None:
		_head_gate(st, HEAD, gate)
	if final is not None:
		_ci_final(st, final)
	return st


def _run(st: dict, *, arg: str = "ready_first", mode: str = "update", env: dict[str, str] | None = None,
		base_paths: str = "shared.py", side_channel: bool = True, stub: str = "") -> tuple[_Harness, int, str]:
	h = _Harness(st)
	prelude = stub
	if side_channel:
		prelude += (f"PR_BASE_FRESHNESS_HEAD_SHA={HEAD}\nPR_BASE_FRESHNESS_BASE_REF=main\n"
			f"PR_BASE_FRESHNESS_BASE_PATHS=$'{base_paths}'\nPR_BASE_FRESHNESS_OUTCOME=overlap\n")
	res = h.lib(f'{prelude}_merge_lease_gate 5 main {HEAD} {mode} {arg}; rc=$?; '
		'echo "rc=$rc outcome=$MERGE_LEASE_OUTCOME reason=$MERGE_LEASE_REASON blocker=$MERGE_LEASE_BLOCKER final=${MERGE_LEASE_FINAL_CI_STATE:-}"',
		{**FCI, **(env or {})})
	assert res.returncode == 0, res.stderr
	line = [ln for ln in res.stdout.splitlines() if ln.startswith("rc=")][-1]
	return h, int(line.split()[0][3:]), res.stdout + res.stderr


def _ci_dispatches(h: _Harness) -> list[list[str]]:
	return [d for d in h.state.get("dispatched", []) if "ci.yml" in d]


def _statuses_reads(h: _Harness) -> list[str]:
	return [c for c in h.calls if f"commits/{HEAD}/statuses" in c]


class DirectReadyFirst(unittest.TestCase):
	def test_replay_of_pr_10247_dispatches_final_ci_without_taking_the_lease(self) -> None:
		# Free slot, head gate green, no ci/final on the approved head.
		h, rc, out = _run(_free())
		self.assertEqual(rc, 1, out)
		self.assertIn(WAIT_LINE, out)
		self.assertIn("outcome=wait reason=final_ci_pending blocker= final=absent", out)
		self.assertNotIn(REF, h.state.get("refs", {}), "no lease write")
		self.assertIn(WAIT, h.state["labels"]["5"])
		dispatches = _ci_dispatches(h)
		self.assertEqual(len(dispatches), 1, out)
		self.assertIn("ai/issue-5", dispatches[0])
		self.assertIn(f"head_sha={HEAD}", dispatches[0])
		self.assertIn("MERGE_LEASE_METRIC event=wait base=main pr=5 mode=update reason=final_ci_pending", out)

	def test_ci_final_success_acquires(self) -> None:
		st = _free(final="success")
		st["labels"] = {"5": [WAIT]}
		h, rc, out = _run(st)
		self.assertEqual(rc, 0, out)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=update outcome=acquired", out)
		self.assertIn("pr=5", h.record())
		self.assertEqual(_ci_dispatches(h), [])
		self.assertNotIn(WAIT, h.state["labels"]["5"], "acquiring removes the wait label")

	def test_ci_final_pending_waits_without_a_dispatch(self) -> None:
		h, rc, out = _run(_free(final="pending"))
		self.assertEqual(rc, 1, out)
		self.assertIn(WAIT_LINE, out)
		self.assertEqual(_ci_dispatches(h), [])
		self.assertNotIn(REF, h.state.get("refs", {}))

	def test_red_ci_final_waits_without_a_dispatch(self) -> None:
		# As the tick's _merge_lease_pr_ready: a red head does not take the
		# slot (it would run the full suite on the update head while holding
		# it); the final-CI hand-back sends it to review/autofix instead.
		for final in ("failure", "error"):
			h, rc, out = _run(_free(final=final))
			self.assertEqual(rc, 1, (final, out))
			self.assertIn(WAIT_LINE, out)
			self.assertIn(f"final={final}", out)
			self.assertNotIn(REF, h.state.get("refs", {}), final)
			self.assertIn(WAIT, h.state["labels"]["5"])
			self.assertEqual(_ci_dispatches(h), [])

	def test_statuses_read_failure_acquires(self) -> None:
		st = _free()
		st["fail"] = ["/statuses"]
		h, rc, out = _run(st)
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=acquired", out)
		self.assertEqual(_ci_dispatches(h), [])

	def test_head_gate_not_success_acquires(self) -> None:
		for gate in (None, "pending", "failure"):
			h, rc, out = _run(_free(gate=gate))
			self.assertEqual(rc, 0, (gate, out))
			self.assertIn("outcome=acquired", out)
			self.assertEqual(_ci_dispatches(h), [])

	def test_switch_off_acquires_with_no_statuses_read(self) -> None:
		h, rc, out = _run(_free(), env={"MERGE_LEASE_READY_GRANT_ENABLED": "false"})
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=acquired", out)
		self.assertEqual(_statuses_reads(h), [])

	def test_final_ci_unset_acquires_with_no_statuses_read(self) -> None:
		h, rc, out = _run(_free(), env={"REVIEW_FINAL_CI_WORKFLOW": ""})
		self.assertEqual(rc, 0, out)
		self.assertEqual(_statuses_reads(h), [])

	def test_without_ready_first_nothing_changes(self) -> None:
		h, rc, out = _run(_free(), arg="")
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=acquired", out)
		self.assertEqual(_statuses_reads(h), [])

	def test_merge_mode_ignores_ready_first(self) -> None:
		h, rc, out = _run(_free(), mode="merge")
		self.assertEqual(rc, 0, out)
		self.assertIn("mode=merge outcome=proceed reason=free", out)
		self.assertEqual(_statuses_reads(h), [])

	def test_wiring_behind_head_acquires_without_a_check(self) -> None:
		h, rc, out = _run(_free(), base_paths="shared.py\\n.github/workflows/ci.yml")
		self.assertEqual(rc, 0, out)
		self.assertEqual(_statuses_reads(h), [])

	def test_unknown_base_paths_acquire_without_a_check(self) -> None:
		for kwargs in ({"base_paths": "__truncated__"}, {"base_paths": ""}, {"side_channel": False}):
			h, rc, out = _run(_free(), **kwargs)
			self.assertEqual(rc, 0, (kwargs, out))
			self.assertEqual(_statuses_reads(h), [], kwargs)

	def test_the_holder_renews_without_a_check(self) -> None:
		st = _free()
		_seed_lease(st, _record(5, acquired=int(time.time()) - 60))
		h, rc, out = _run(st)
		self.assertEqual(rc, 0, out)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=update outcome=renewed", out)
		self.assertEqual(_statuses_reads(h), [])

	def test_a_fork_head_acquires_without_a_dispatch(self) -> None:
		# No final CI can be dispatched for a fork head, so a wait could only
		# end through the tick's idle fallback: acquire as before.
		fork = _pull(5)
		fork["head"]["repo"] = {"full_name": "someone/repo"}
		h, rc, out = _run(_free(pulls=[fork]))
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=acquired", out)
		self.assertNotIn(WAIT_LINE, out)
		self.assertIn("the head branch is on a fork", out)
		self.assertEqual(_ci_dispatches(h), [])

	def test_a_failed_final_ci_dispatch_acquires(self) -> None:
		st = _free()
		st["fail"] = ["workflow run"]
		h, rc, out = _run(st)
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=dispatch_failed", out)
		self.assertIn("outcome=acquired", out)
		self.assertNotIn(WAIT_LINE, out)

	def test_a_deferred_final_ci_acquires(self) -> None:
		# The ensure call finds the CI wiring behind a base the side channel
		# did not cover (outcome=deferred): no run starts, so acquire as before.
		stub = "_pr_final_ci_wiring_behind_update() { PR_FINAL_CI_WIRING_OUTCOME=held; return 0; }\n"
		h, rc, out = _run(_free(), stub=stub)
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=deferred reason=ci_wiring_behind", out)
		self.assertIn("outcome=acquired", out)
		self.assertNotIn(WAIT_LINE, out)
		self.assertEqual(_ci_dispatches(h), [])

	def test_a_multi_holder_join_waits_for_its_final_ci(self) -> None:
		st = _free(pulls=[_pull(5), _pull(9)])
		st["files"]["9"] = ["f9.py"]
		_seed_lease(st, _multi_record([_row(9, ["f9.py"])]))
		h, rc, out = _run(st, env={MAXH: "2"})
		self.assertEqual(rc, 1, out)
		self.assertIn(WAIT_LINE, out)
		self.assertEqual(_holders(h.record()), ["9"], "no join write")
		self.assertIn(WAIT, h.state["labels"]["5"])
		self.assertEqual(len(_ci_dispatches(h)), 1)

	def test_a_multi_holder_join_with_green_final_ci_joins(self) -> None:
		st = _free(pulls=[_pull(5), _pull(9)], final="success")
		st["files"]["9"] = ["f9.py"]
		_seed_lease(st, _multi_record([_row(9, ["f9.py"])]))
		h, rc, out = _run(st, env={MAXH: "2"})
		self.assertEqual(rc, 0, out)
		self.assertEqual(_holders(h.record()), ["9", "5"])


class DirectReadyFirstWiring(unittest.TestCase):
	def test_only_the_overlap_update_caller_passes_ready_first(self) -> None:
		text = LIB.read_text(encoding="utf-8")
		calls = re.findall(r'_merge_lease_gate "\$\{[a-z_]+\}" [^\n]*?(update|merge)( ready_first)?;', text)
		self.assertIn(("update", " ready_first"), calls)
		self.assertEqual(sum(1 for c in calls if c[1]), 1, calls)
		self.assertIn('"${PR_BASE_FRESHNESS_HEAD_SHA:-}" update ready_first; then', text)
		self.assertIn('_merge_lease_gate "${wiring_pr}" "${wiring_base}" "${wiring_head}" update; then', text)
		self.assertIn('"${PR_BASE_FRESHNESS_HEAD_SHA:-${head_sha:-}}" merge; then', text)

	def test_the_ensure_call_never_re_enters_the_lease_gate(self) -> None:
		text = LIB.read_text(encoding="utf-8")
		body = text[text.index("_merge_lease_direct_ready()\n{"):]
		body = body[:body.index("\n}\n")]
		self.assertIn('PR_FINAL_CI_WIRING_NO_UPDATE=true _pr_ensure_final_ci', body)
		self.assertIn('_merge_lease_ready_grant_enabled || return 0', body)


if __name__ == "__main__":
	unittest.main()
