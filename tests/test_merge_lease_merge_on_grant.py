#!/usr/bin/env python3
"""Merge on grant and revoked_idle requeue (issue #11331; Refs #11263).

A merge-lease grant used to dispatch ai-review.yml to do the merge. On an
unchanged, already-approved head that review run takes the
`clean_same_head` deterministic skip and never merges, so the holder idled
until `revoked_idle merged=false`, and with no wait label nothing put it back
in the queue (tele-funtoken-msg-scoring PRs #6674, #6678, #6698).

These tests drive the shipped tick (scripts/review_merge_train.sh) and
library (scripts/pr_checks_lib.sh) through the stateful fake `gh` of
tests/test_merge_lease.py.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_merge_lease import (  # noqa: E402
	OLD,
	TRAIN,
	WAIT,
	_gates_ok,
	_Harness,
	_head_gate,
	_judge_status,
	_p2_jsonl,
	_p2_tick,
	_pull,
	_record,
	_seed_lease,
	_sha,
	_skips,
)

FRESH = {"status": "ahead", "ahead_by": 1, "behind_by": 0}
GRAPHQL = {"data": {"repository": {"pullRequest": {"closingIssuesReferences": {"nodes": [{"number": 50}]}}}}}


def _free(waiting: list[int], **extra: object) -> dict:
	st = {"pulls": [_pull(n) for n in waiting], "labels": {str(n): [WAIT] for n in waiting},
		"files": {str(n): [f"f{n}.py"] for n in waiting}, "compare": FRESH, "graphql": GRAPHQL}
	_seed_lease(st, _record(3, state="released", paths=""))
	st.update(extra)
	return st


def _review_dispatches(h: _Harness) -> list[list[str]]:
	return [d for d in h.state.get("dispatched", []) if "ai-review.yml" in d]


def _lease_lines(out: str) -> list[str]:
	return [ln for ln in out.splitlines() if ln.startswith("MERGE_LEASE ")]


class MergeOnGrant(unittest.TestCase):
	def _assert_merged(self, h: _Harness, out: str, pr: int, holders: str = "") -> None:
		merged = h.state.get("merged", [])
		self.assertEqual(len(merged), 1, (out, h.calls))
		for flag in ("--squash", "--auto", "--match-head-commit", _sha(pr), str(pr)):
			self.assertIn(flag, merged[0])
		self.assertEqual(_review_dispatches(h), [], "an approved green head is merged, never re-reviewed")
		lines = _lease_lines(out)
		granted = [i for i, ln in enumerate(lines) if f"pr={pr} base=main mode=tick outcome=granted reason=first_in_queue" in ln]
		merged_on = [i for i, ln in enumerate(lines)
			if ln == f"MERGE_LEASE pr={pr} base=main mode=tick outcome=merged_on_grant reason=head_approved_green method=squash head={_sha(pr)}"]
		self.assertEqual(len(granted), 1, lines)
		self.assertEqual(len(merged_on), 1, lines)
		self.assertLess(granted[0], merged_on[0], "the granted line keeps its place before merged_on_grant")
		self.assertIn(holders, lines[granted[0]])
		self.assertNotIn("MERGE_TRAIN_DISPATCHED", out)
		self.assertIn("ai:ready-to-merge", h.state["labels"].get("50", []))
		self.assertNotIn(WAIT, h.state["labels"][str(pr)])
		self.assertIn(f"pr={pr}", h.record(), "the merged PR keeps the slot until the tick sees it closed")

	def test_approved_green_head_without_named_ci_merges_on_grant(self) -> None:
		# The TFMS case: no named CI check (ci_state=disabled), automation
		# head gate success on the head.
		st = _free([5])
		_gates_ok(st, 5)
		h, out = _p2_tick(st)
		self._assert_merged(h, out, 5)

	def test_multi_holder_tick_merges_on_grant(self) -> None:
		st = _free([5])
		_gates_ok(st, 5)
		h, out = _p2_tick(st, env={"MERGE_LEASE_MAX_HOLDERS": "2"})
		self._assert_merged(h, out, 5, holders=" holders=1")

	def test_switches_off_dispatch_as_before(self) -> None:
		for env in ({"ENABLE_AUTO_MERGE": "false"}, {"MERGE_LEASE_READY_GRANT_ENABLED": "false"},
				{"ENABLE_AUTO_MERGE": "false", "MERGE_LEASE_MAX_HOLDERS": "2"}):
			st = _free([5])
			_gates_ok(st, 5)
			h, out = _p2_tick(st, env=env)
			self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=merge_on_grant_skipped reason=disabled\n", out, env)
			self.assertIn("pr=5 base=main mode=tick outcome=granted reason=first_in_queue", out, env)
			self.assertNotIn("merged", h.state, env)
			self.assertEqual(len(_review_dispatches(h)), 1, env)

	def test_refused_merge_call_falls_back_to_the_dispatch(self) -> None:
		st = _free([5], fail=["pr merge"])
		_gates_ok(st, 5)
		h, out = _p2_tick(st)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=merge_on_grant_skipped reason=merge_call_failed\n", out)
		self.assertNotIn("outcome=merged_on_grant", out)
		self.assertEqual(len(_review_dispatches(h)), 1)
		self.assertIn("pr=5 base=main mode=tick outcome=granted reason=first_in_queue", out)

	def test_stale_base_falls_back_to_the_dispatch(self) -> None:
		st = _free([5])
		del st["compare"]
		_gates_ok(st, 5)
		h, out = _p2_tick(st)
		self.assertRegex(out, r"MERGE_LEASE pr=5 base=main mode=tick outcome=merge_on_grant_skipped reason=base_\w+\n")
		self.assertNotIn("merged", h.state)
		self.assertEqual(len(_review_dispatches(h)), 1)

	def test_named_ci_still_pending_falls_back_to_the_dispatch(self) -> None:
		prelude = "_pr_wait_for_required_checks() { PR_CHECKS_WAIT_OUTCOME=ok; PR_CHECKS_LAST_CI_STATE=pending; return 0; }\n"
		st = _free([5])
		_gates_ok(st, 5)
		h = _Harness(st)
		res = h.train_fn(prelude + '_mt_merge_lease_tick "${PRS_JSONL}" ""', {"PRS_JSONL": _p2_jsonl(st["pulls"], st["labels"])})
		out = res.stdout + res.stderr
		self.assertIn("outcome=merge_on_grant_skipped reason=ci_pending\n", out)
		self.assertNotIn("merged", h.state)

	def test_judge_decision_grant_never_merges(self) -> None:
		st = _free([5])
		_head_gate(st, _sha(5), "pending")
		_judge_status(st, _sha(5))
		h, out = _p2_tick(st)
		self.assertIn("gate=judge_decision", out)
		self.assertNotIn("merge_on_grant", out)
		self.assertNotIn("merged", h.state)


class MergeOnGrantHelpers(unittest.TestCase):
	"""The gates of _mt_merge_on_grant and _mt_merge_lease_head_approved_green,
	called directly (the tick's eligibility check never grants these rows)."""

	def _run(self, st: dict, body: str, env: dict[str, str] | None = None) -> tuple[_Harness, str]:
		h = _Harness(st)
		res = h.train_fn(body, env)
		return h, res.stdout + res.stderr

	def _row(self, pr: int = 5, **fields: object) -> str:
		row = json.loads(_p2_jsonl([_pull(pr)], {}))
		row.update(fields)
		return json.dumps(row)

	def test_head_gate_from_another_login_is_not_approved(self) -> None:
		for login in ("someone-else", None):
			st = _free([5])
			if login:
				_head_gate(st, _sha(5), "success", login)
			_, out = self._run(st, f'_mt_merge_lease_head_approved_green 5 {_sha(5)} main; echo "rc=$? reason=${{_MT_HEAD_READY_REASON}}"')
			self.assertIn("rc=1 reason=not_approved", out, login)

	def test_unreadable_statuses_fail_closed(self) -> None:
		st = _free([5], fail=[f"commits/{_sha(5)}/statuses"])
		_gates_ok(st, 5)
		_, out = self._run(st, f'_mt_merge_lease_head_approved_green 5 {_sha(5)} main; echo "rc=$? reason=${{_MT_HEAD_READY_REASON}}"')
		self.assertIn("rc=1 reason=statuses_unavailable", out)

	def test_red_required_checks_are_not_green(self) -> None:
		# The tick's grant eligibility already skips a red head, so the
		# helper is called directly; the call sets the #11281 gate opt-in.
		prelude = ('_pr_wait_for_required_checks() { echo "OPT_IN=${PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER:-} FCI=[${REVIEW_FINAL_CI_WORKFLOW:-}] ARGS=$*"; '
			"PR_CHECKS_WAIT_OUTCOME=failed; PR_CHECKS_LAST_CI_STATE=failure; return 1; }\n")
		st = _free([5])
		_gates_ok(st, 5)
		_, out = self._run(st, prelude + f'_mt_merge_lease_head_approved_green 5 {_sha(5)} main; echo "rc=$? reason=${{_MT_HEAD_READY_REASON}}"',
			{"REVIEW_FINAL_CI_WORKFLOW": "ci.yml"})
		self.assertIn(f"OPT_IN=true FCI=[] ARGS=5 {_sha(5)} main 0", out)
		self.assertIn("rc=1 reason=checks_failed", out)

	def test_approved_green_head_passes(self) -> None:
		st = _free([5])
		_gates_ok(st, 5)
		_, out = self._run(st, f'_mt_merge_lease_head_approved_green 5 {_sha(5)} main; echo "rc=$? reason=${{_MT_HEAD_READY_REASON}}"')
		self.assertIn("rc=0 reason=approved_green", out)

	def test_block_labels_fork_draft_and_integration_heads_never_merge(self) -> None:
		cases = [
			(self._row(labels=["ai:needs-human"]), "blocked_by_ai:needs-human"),
			(self._row(labels=["AI:Needs-Human"]), "blocked_by_ai:needs-human"),
			(self._row(labels=["ai:merge-queued"]), "blocked_by_ai:merge-queued"),
			(self._row(labels=["ai:security-pass-failed"]), "blocked_by_ai:security-pass-failed"),
			(self._row(labels=["e2e-smoke-test"]), "blocked_by_e2e-smoke-test"),
			(self._row(head_repo="attacker/repo"), "not_eligible"),
			(self._row(draft=True), "not_eligible"),
			(self._row(head="orchestrator/project-1"), "not_eligible"),
			(self._row(head_sha="deadbeef"), "not_eligible"),
		]
		for row, reason in cases:
			st = _free([5])
			_gates_ok(st, 5)
			h, out = self._run(st, '_mt_merge_on_grant "${ROW}" main; echo "rc=$? reason=${_MT_MERGE_ON_GRANT_REASON}"', {"ROW": row})
			self.assertIn(f"rc=1 reason={reason}", out, row)
			self.assertNotIn("merged", h.state, row)

	def test_integration_base_or_invalid_pattern_never_merges(self) -> None:
		# A sub-issue PR into an integration branch stays with the main
		# ready-to-merge loop; an invalid pattern fails closed.
		for base, env in (("orchestrator/project-12", {}), ("main", {"ORCH_INTEGRATION_BRANCH_PATTERN": "(["})):
			st = _free([5])
			_gates_ok(st, 5)
			h, out = self._run(st, f'_mt_merge_on_grant "${{ROW}}" {base}; echo "rc=$? reason=${{_MT_MERGE_ON_GRANT_REASON}}"',
				{"ROW": self._row(), **env})
			self.assertIn("rc=1 reason=not_eligible", out, (base, env))
			self.assertNotIn("merged", h.state, (base, env))

	def test_forward_merge_head_uses_a_merge_commit_and_honours_its_switch(self) -> None:
		row = self._row(head="auto/forward-merge-stable-1-1")
		st = _free([5])
		_gates_ok(st, 5)
		h, out = self._run(st, '_mt_merge_on_grant "${ROW}" main; echo "rc=$? reason=${_MT_MERGE_ON_GRANT_REASON} method=${_MT_MERGE_ON_GRANT_METHOD}"', {"ROW": row})
		self.assertIn("rc=0 reason=head_approved_green method=merge", out)
		self.assertIn("--merge", h.state["merged"][0])
		self.assertNotIn("--squash", h.state["merged"][0])
		st = _free([5])
		_gates_ok(st, 5)
		h, out = self._run(st, '_mt_merge_on_grant "${ROW}" main; echo "rc=$? reason=${_MT_MERGE_ON_GRANT_REASON}"',
			{"ROW": row, "FORWARD_MERGE_FALLBACK_AUTO_MERGE": "false"})
		self.assertIn("rc=1 reason=forward_merge_auto_merge_disabled", out)
		self.assertNotIn("merged", h.state)

	def test_block_label_added_after_the_listing_stops_the_merge(self) -> None:
		# The row (tick listing) has no labels; the live read has a hold.
		st = _free([5])
		st["labels"]["5"] = ["ai:needs-human"]
		_gates_ok(st, 5)
		h, out = self._run(st, '_mt_merge_on_grant "${ROW}" main; echo "rc=$? reason=${_MT_MERGE_ON_GRANT_REASON}"', {"ROW": self._row()})
		self.assertIn("rc=1 reason=blocked_by_ai:needs-human", out)
		self.assertNotIn("merged", h.state)

	def test_unreadable_live_labels_refuse(self) -> None:
		st = _free([5], fail=["5/labels?per_page"])
		_gates_ok(st, 5)
		h, out = self._run(st, '_mt_merge_on_grant "${ROW}" main; echo "rc=$? reason=${_MT_MERGE_ON_GRANT_REASON}"', {"ROW": self._row()})
		self.assertIn("rc=1 reason=labels_unavailable", out)
		self.assertNotIn("merged", h.state)

	def test_closed_pr_never_merges(self) -> None:
		st = _free([5], closed=[5])
		_gates_ok(st, 5)
		h, out = self._run(st, '_mt_merge_on_grant "${ROW}" main; echo "rc=$? reason=${_MT_MERGE_ON_GRANT_REASON}"', {"ROW": self._row()})
		self.assertRegex(out, r"rc=1 reason=pr_\w+")
		self.assertNotIn("merged", h.state)


class RevokedIdleRequeue(unittest.TestCase):
	def _idle_holder(self, **extra: object) -> dict:
		st = {"pulls": [_pull(4)], "labels": {"4": []}, "files": {"4": ["f4.py"]}}
		_seed_lease(st, _record(4, updated=OLD, acquired=OLD))
		_gates_ok(st, 4)
		st.update(extra)
		return st

	def test_approved_green_idle_holder_is_requeued(self) -> None:
		for env in ({}, {"MERGE_LEASE_MAX_HOLDERS": "2"}):
			h, out = _p2_tick(self._idle_holder(), env=env)
			self.assertIn("outcome=released reason=revoked_idle", out, env)
			self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=requeued reason=revoked_idle_approved_green\n", out, env)
			self.assertIn(WAIT, h.state["labels"]["4"], env)
			# The soft skip entry stays, so the next grant reaches it once.
			self.assertEqual(_skips(h.record()), [f"4:{_sha(4)}:revoked_idle"], env)
			self.assertNotIn("merged", h.state, env)

	def test_red_idle_holder_is_not_requeued(self) -> None:
		prelude = "_mt_merge_lease_head_approved_green() { _MT_HEAD_READY_REASON=checks_failed; return 1; }\n"
		st = self._idle_holder()
		h = _Harness(st)
		res = h.train_fn(prelude + '_mt_merge_lease_tick "${PRS_JSONL}" ""', {"PRS_JSONL": _p2_jsonl(st["pulls"], st["labels"])})
		out = res.stdout + res.stderr
		self.assertIn("outcome=released reason=revoked_idle", out)
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=requeue_skipped reason=checks_failed\n", out)
		self.assertNotIn(WAIT, h.state["labels"]["4"])

	def test_hard_release_token_is_not_requeued(self) -> None:
		# A head that already used its un-park is skip-held for good; the
		# wait label would only hide it from the review sweep.
		st = self._idle_holder()
		row = _p2_jsonl(st["pulls"], st["labels"])
		for token in ("revoked_idle_unparked", "unparked_green_spent"):
			h = _Harness(dict(st))
			res = h.train_fn(f'_mt_merge_lease_requeue_released 4 {_sha(4)} main "${{ROW}}" {token}', {"ROW": row})
			out = res.stdout + res.stderr
			self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=requeue_skipped reason=skip_hard\n", out, token)
			self.assertNotIn(WAIT, h.state["labels"]["4"], token)

	def test_auto_merge_off_is_not_requeued(self) -> None:
		h, out = _p2_tick(self._idle_holder(), env={"ENABLE_AUTO_MERGE": "false"})
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=requeue_skipped reason=disabled\n", out)
		self.assertNotIn(WAIT, h.state["labels"]["4"])


class Wiring(unittest.TestCase):
	def test_both_grant_sites_try_the_merge_before_the_dispatch(self) -> None:
		text = TRAIN.read_text()
		self.assertEqual(text.count("_mt_merge_lease_grant_merge \"$(jq -c --argjson n"), 2)
		self.assertEqual(text.count("_mt_merge_lease_requeue_released \""), 2)
		self.assertNotIn("MERGE_LEASE_MERGE_ON_GRANT_ENABLED", text, "no new env var (issue #11331 section 18.E)")


if __name__ == "__main__":
	unittest.main()
