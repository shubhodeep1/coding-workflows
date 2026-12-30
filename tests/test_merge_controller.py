#!/usr/bin/env python3
"""Merge queue controller, Phase 1 shadow (issue #12240; Refs #12239).

Covers scripts/merge_controller.py (`decide` is pure: one fixture per
decision-table row and per final-CI value, the attempt limit, a wait turning
into a hold, untrusted creators, shell characters as data, replay fixtures)
and the shadow tick wired into scripts/review_merge_train.sh `_mt_release`
(run against tests/merge_lease_fake_gh.py, including the no-write test).
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
HELPER = REPO_ROOT / "scripts" / "merge_controller.py"
TRAIN = REPO_ROOT / "scripts" / "review_merge_train.sh"
FAKE = REPO_ROOT / "tests" / "merge_lease_fake_gh.py"

_spec = importlib.util.spec_from_file_location("merge_controller_under_test", HELPER)
mc = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(mc)

LOGIN = "pipeline-bot"
REPO = "owner/repo"
NOW = 1_800_000_000
CFG = {"max_attempts": 2, "stall_hours": 6, "stuck_run_hours": 24}


def _sha(n: int) -> str:
	return f"{n:040d}"


def _iso(epoch: int) -> str:
	return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _status(context: str, state: str = "success", login: str = LOGIN, age: int = 600, sid: int = 1) -> dict:
	return {"id": sid, "context": context, "state": state, "created_at": _iso(NOW - age), "creator": {"login": login}}


def _run(rid: int, status: str = "completed", conclusion: str | None = "success", title: str = "CI [pr:8]", age: int = 900) -> dict:
	return {"id": rid, "status": status, "conclusion": conclusion, "display_title": title, "created_at": _iso(NOW - age)}


def _pr(n: int = 8, **over) -> dict:
	"""An approved, mergeable, final-CI-passed PR with every fact known."""
	pr = {"pr": n, "head": _sha(n), "base": "main", "state": "open", "draft": False, "head_repo": REPO, "title_skip": False,
		"labels": [], "mergeable": "MERGEABLE", "files": ["a.py"], "linked_not_planned": False, "review_running": False,
		"statuses": [_status("ai-review/head-gate"), _status("ci/final", login="github-actions", sid=2)],
		"final_ci_runs": [_run(100 + n)], "base_moved_overlap": False}
	pr.update(over)
	return pr


def _ctx(**over) -> dict:
	ctx = {"hold_labels": ["ai:needs-human", "ai:review-blocked"], "release_gate": "idle",
		"priority_lane": {"on": False, "defer": []}, "lease": {"max_holders": 2, "holders": []},
		"live_copy": {"enabled": True, "repo_applies": True, "cache": {}}, "active_dispatched": []}
	ctx.update(over)
	return ctx


def _snap(prs: list[dict], ctx: dict | None = None) -> dict:
	return {"schema": mc.SNAPSHOT_SCHEMA, "repo": REPO, "default_branch": "main", "login": LOGIN, "prs": prs,
		"context": ctx if ctx is not None else _ctx()}


def _decide(prs: list[dict], ctx: dict | None = None, record: str = "", cfg: dict | None = None) -> list[dict]:
	rows, _lines = mc.decide_all(_snap(prs, ctx), mc.parse_record(record), NOW, cfg or CFG)
	return rows


def _one(pr: dict, ctx: dict | None = None, record: str = "") -> tuple[str, str]:
	rows = _decide([pr], ctx, record)
	assert len(rows) == 1, rows
	return rows[0]["decision"], rows[0]["reason"]


class DecisionTableRows(unittest.TestCase):
	def test_row1_unknown_fact_waits(self) -> None:
		self.assertEqual(_one(_pr(labels=None)), ("wait", "facts_unreadable"))
		self.assertEqual(_one(_pr(mergeable="UNKNOWN")), ("wait", "facts_unreadable"))
		self.assertEqual(_one(_pr(final_ci_runs=None, statuses=[_status("ai-review/head-gate")])), ("wait", "facts_unreadable"))
		self.assertEqual(_one(_pr(), _ctx(lease=None)), ("wait", "facts_unreadable"))

	def test_row2_hold_label(self) -> None:
		self.assertEqual(_one(_pr(labels=["AI:Needs-Human"])), ("hold", "label:ai:needs-human"))

	def test_row3_source_issue_not_planned(self) -> None:
		self.assertEqual(_one(_pr(linked_not_planned=True)), ("hold", "source_issue_not_planned"))

	def test_row4_live_copy(self) -> None:
		ctx = _ctx(live_copy={"enabled": True, "repo_applies": True, "cache": {f"8:{_sha(8)}": "held"}})
		self.assertEqual(_one(_pr(), ctx), ("hold", "live_copy"))
		# A hold-rule path with no cached verdict is a named hold, not a stall.
		self.assertEqual(_one(_pr(files=["workflow-templates/.claude/x.md"])), ("hold", "live_copy:unverified"))
		self.assertEqual(_one(_pr(files=[".claude/commands/x.md"])), ("hold", "live_copy:unverified"))
		# The hold's own anchored rule: other `.claude/` paths never count.
		self.assertEqual(_one(_pr(files=["tests/fixtures/.claude/x.md"])), ("merge", "ready"))
		self.assertEqual(_one(_pr(files="*")), ("wait", "facts_unreadable"))
		# The unverified hold replaces only `merge ready`: earlier rows still win.
		gate = [_status("ai-review/head-gate")]
		tmpl = ["workflow-templates/.claude/x.md"]
		self.assertEqual(_one(_pr(files=tmpl, statuses=gate, final_ci_runs=[])), ("dispatch_final_ci", "missing"))
		self.assertEqual(_one(_pr(files=tmpl, mergeable="CONFLICTING")), ("dispatch_review", "conflict"))
		self.assertEqual(_one(_pr(files=tmpl), _ctx(release_gate="active")), ("wait", "release_gate"))
		off = _ctx(live_copy={"enabled": False, "repo_applies": True, "cache": {}})
		self.assertEqual(_one(_pr(files=["workflow-templates/.claude/x.md"]), off), ("merge", "ready"))

	def test_row5_review_running(self) -> None:
		self.assertEqual(_one(_pr(review_running=True)), ("wait", "review_running"))

	def test_row6_conflict(self) -> None:
		self.assertEqual(_one(_pr(mergeable="CONFLICTING")), ("dispatch_review", "conflict"))

	def test_row7_final_ci_running(self) -> None:
		rows = _decide([_pr(statuses=[_status("ai-review/head-gate")], final_ci_runs=[_run(7, status="in_progress", conclusion=None)])])
		self.assertEqual((rows[0]["decision"], rows[0]["reason"], rows[0]["waits_on"]), ("wait", "final_ci_running", [7]))

	def test_row8_passed_unposted(self) -> None:
		self.assertEqual(_one(_pr(statuses=[_status("ai-review/head-gate")])), ("dispatch_final_ci", "unposted"))

	def test_row9_missing_cancelled_partial(self) -> None:
		gate = [_status("ai-review/head-gate")]
		self.assertEqual(_one(_pr(statuses=gate, final_ci_runs=[])), ("dispatch_final_ci", "missing"))
		self.assertEqual(_one(_pr(statuses=gate, final_ci_runs=[_run(1, conclusion="cancelled")])), ("dispatch_final_ci", "cancelled"))
		delta = [_run(1, conclusion="failure", title="CI [pr:8] [delta]")]
		self.assertEqual(_one(_pr(statuses=gate, final_ci_runs=delta)), ("dispatch_final_ci", "partial_failed"))

	def test_row10_failed_infra(self) -> None:
		pr = _pr(statuses=[_status("ai-review/head-gate")], final_ci_runs=[_run(55, conclusion="failure")], newest_full_failed_verdict="shutdown")
		rows = _decide([pr])
		self.assertEqual((rows[0]["decision"], rows[0]["reason"], rows[0]["waits_on"]), ("dispatch_final_ci", "infra", [55]))

	def test_row11_failed(self) -> None:
		pr = _pr(statuses=[_status("ai-review/head-gate")], final_ci_runs=[_run(55, conclusion="failure")], newest_full_failed_verdict="genuine")
		self.assertEqual(_one(pr), ("dispatch_review", "final_ci_failed"))

	def test_row12_sync_base(self) -> None:
		self.assertEqual(_one(_pr(base_moved_overlap=True)), ("sync_base", "base_moved"))
		self.assertEqual(_one(_pr(base_moved_overlap=None)), ("wait", "facts_unreadable"))

	def test_row13_slot(self) -> None:
		full = _ctx(lease={"max_holders": 2, "holders": [{"pr": 6, "paths": ["z.py"]}, {"pr": 5, "paths": ["y.py"]}]})
		rows = _decide([_pr()], full)
		self.assertEqual((rows[0]["decision"], rows[0]["reason"], rows[0]["waits_on"]), ("wait", "slot:5,6", [5, 6]))
		shared = _ctx(lease={"max_holders": 2, "holders": [{"pr": 5, "paths": ["a.py"]}]})
		self.assertEqual(_one(_pr(), shared), ("wait", "slot:5"))
		star = _ctx(lease={"max_holders": 2, "holders": [{"pr": 5, "paths": "*"}]})
		self.assertEqual(_one(_pr(), star), ("wait", "slot:5"))
		many = _ctx(lease={"max_holders": 999, "holders": [{"pr": 1000000000 + n, "paths": "*"} for n in range(30)]})
		rows = _decide([_pr()], many)
		self.assertEqual(rows[0]["decision"], "wait")
		self.assertTrue(rows[0]["reason"].endswith(",more"), rows[0]["reason"])
		self.assertEqual(len(rows[0]["waits_on"]), 30)
		own = _ctx(lease={"max_holders": 1, "holders": [{"pr": 8, "paths": ["a.py"]}]})
		self.assertEqual(_one(_pr(), own), ("merge", "ready"))

	def test_row14_release_gate_and_priority_lane(self) -> None:
		self.assertEqual(_one(_pr(), _ctx(release_gate="active")), ("wait", "release_gate"))
		self.assertEqual(_one(_pr(), _ctx(release_gate="unknown")), ("wait", "facts_unreadable"))
		self.assertEqual(_one(_pr(), _ctx(priority_lane={"on": True, "defer": [8]})), ("wait", "priority_lane"))
		self.assertEqual(_one(_pr(), _ctx(priority_lane={"on": False, "defer": [8]})), ("merge", "ready"))

	def test_row15_merge(self) -> None:
		rows = _decide([_pr()])
		self.assertEqual(rows[0]["decision"], "merge")
		self.assertEqual(tuple(rows[0]), mc.OUTPUT_KEYS)
		self.assertEqual(rows[0]["final_ci"], "passed")

	def test_lazy_facts_lower_row_wins(self) -> None:
		# A hold label decides before the unknown final CI is ever needed.
		self.assertEqual(_one(_pr(labels=["ai:review-blocked"], final_ci_runs=None, mergeable=None)), ("hold", "label:ai:review-blocked"))


class FinalCiStates(unittest.TestCase):
	def _state(self, **over) -> str:
		pr = _pr(statuses=[_status("ai-review/head-gate")], **over)
		return mc.final_ci_state(pr, NOW, 24)[0]

	def test_each_value(self) -> None:
		self.assertEqual(mc.final_ci_state(_pr(), NOW, 24)[0], "passed")
		self.assertEqual(self._state(final_ci_runs=[_run(1, status="queued", conclusion=None)]), "running")
		self.assertEqual(self._state(final_ci_runs=[_run(1)]), "passed_unposted")
		self.assertEqual(self._state(final_ci_runs=[_run(1, conclusion="failure")], newest_full_failed_verdict="checkout_fetch"), "failed_infra")
		self.assertEqual(self._state(final_ci_runs=[_run(1, conclusion="failure")], newest_full_failed_verdict="genuine"), "failed")
		self.assertEqual(self._state(final_ci_runs=[_run(1, conclusion="failure", title="CI [pr:8] [sync-quick]")]), "partial_failed")
		self.assertEqual(self._state(final_ci_runs=[_run(1, conclusion="cancelled")]), "cancelled")
		self.assertEqual(self._state(final_ci_runs=[]), "missing")
		self.assertEqual(self._state(final_ci_runs=None), "unknown")
		self.assertEqual(self._state(final_ci_runs=[_run(1, conclusion="failure")], newest_full_failed_verdict="unverified"), "unknown")

	def test_stuck_run_is_not_running(self) -> None:
		stuck = [_run(1, status="queued", conclusion=None, age=25 * 3600)]
		self.assertEqual(self._state(final_ci_runs=stuck), "cancelled")

	def test_untrusted_ci_final_is_not_passed(self) -> None:
		pr = _pr(statuses=[_status("ai-review/head-gate"), _status("ci/final", login="mallory", sid=3)], final_ci_runs=[])
		self.assertEqual(mc.final_ci_state(pr, NOW, 24)[0], "missing")


class ReviewRunning(unittest.TestCase):
	def _running(self, status: str, age: int) -> bool | None:
		run = {"status": status, "path": ".github/workflows/review_autofix.yml", "head_sha": _sha(8), "created_at": _iso(NOW - age),
			"display_title": "review"}
		return mc._review_running({"pr": 8, "head": _sha(8)}, [run], "ci.yml", [], NOW, 24)

	def test_stuck_cutoff_applies_to_every_unfinished_status(self) -> None:
		self.assertTrue(self._running("in_progress", 3600))
		self.assertFalse(self._running("in_progress", 25 * 3600))
		self.assertFalse(self._running("queued", 25 * 3600))


class OwnershipAndTrust(unittest.TestCase):
	def test_untrusted_head_gate_is_not_approved(self) -> None:
		self.assertEqual(_decide([_pr(statuses=[_status("ai-review/head-gate", login="mallory")])]), [])

	def test_newer_untrusted_success_overrides(self) -> None:
		statuses = [_status("ai-review/head-gate", age=900, sid=1), _status("ai-review/head-gate", login="mallory", age=60, sid=2)]
		self.assertEqual(_decide([_pr(statuses=statuses)]), [])

	def test_newest_failure_is_not_approved(self) -> None:
		statuses = [_status("ai-review/head-gate", age=900, sid=1), _status("ai-review/head-gate", state="failure", age=60, sid=2)]
		self.assertEqual(_decide([_pr(statuses=statuses)]), [])

	def test_judge_merge_pending_fallback(self) -> None:
		pending = [_status("ai-review/head-gate", state="pending"), _status("ai-review/judge-merge-pending", sid=2)]
		self.assertEqual(len(_decide([_pr(statuses=pending, final_ci_runs=[])])), 1)
		absent = [_status("ai-review/judge-merge-pending", login="mallory")]
		self.assertEqual(_decide([_pr(statuses=absent)]), [])

	def test_not_owned_prs_give_no_line(self) -> None:
		for over in ({"draft": True}, {"head_repo": "fork/repo"}, {"base": "stable"}, {"title_skip": True}, {"state": "closed"}):
			with self.subTest(over=over):
				self.assertEqual(_decide([_pr(**over)]), [])

	def test_statuses_unreadable_reports_candidate(self) -> None:
		self.assertEqual(_one(_pr(statuses=None)), ("wait", "facts_unreadable"))

	def test_shell_characters_are_data(self) -> None:
		evil = "$(touch /tmp/mc-pwned) `id`"
		self.assertEqual(_one(_pr(labels=[evil]), _ctx(hold_labels=[evil])), ("hold", "label:redacted"))
		self.assertEqual(_one(_pr(labels=[evil])), ("merge", "ready"))


class AttemptsAndStall(unittest.TestCase):
	def _record(self, *lines: str) -> str:
		return "\n".join(["merge-controller v1", f"tick={NOW - 60}", *lines]) + "\n"

	def test_attempt_limit(self) -> None:
		gate = [_status("ai-review/head-gate")]
		record = self._record(f"attempt=8 {_sha(8)} dispatch_final_ci 2 4242")
		rows = _decide([_pr(statuses=gate, final_ci_runs=[])], record=record)
		self.assertEqual((rows[0]["decision"], rows[0]["reason"]), ("hold", "attempts_exhausted:dispatch_final_ci:run=4242"))
		self.assertEqual(rows[0]["waits_on"], [4242])
		self.assertEqual(rows[0]["attempts"], {"dispatch_final_ci": 2})
		rows = _decide([_pr(statuses=gate, final_ci_runs=[])], record=record, cfg={**CFG, "max_attempts": 3})
		self.assertEqual(rows[0]["decision"], "dispatch_final_ci")

	def test_new_head_resets_counts(self) -> None:
		record = self._record(f"attempt=8 {_sha(99)} dispatch_final_ci 2 4242")
		rows = _decide([_pr(statuses=[_status("ai-review/head-gate")], final_ci_runs=[])], record=record)
		self.assertEqual((rows[0]["decision"], rows[0]["attempts"]), ("dispatch_final_ci", {}))

	def test_wait_turns_into_hold(self) -> None:
		running = [_run(7, status="in_progress", conclusion=None)]
		pr = _pr(statuses=[_status("ai-review/head-gate")], final_ci_runs=running)
		fresh = _decide([pr], record=self._record(f"since=8 {_sha(8)} wait final_ci_running {NOW - 3600}"))
		self.assertEqual((fresh[0]["decision"], fresh[0]["since"]), ("wait", NOW - 3600))
		old = NOW - 7 * 3600
		rows, lines = mc.decide_all(_snap([pr]), mc.parse_record(self._record(f"since=8 {_sha(8)} wait final_ci_running {old}")), NOW, CFG)
		self.assertEqual((rows[0]["decision"], rows[0]["reason"], rows[0]["since"]), ("hold", "stalled:final_ci_running", old))
		# The record keeps the wait's key, so the hold is stable next tick.
		self.assertEqual(lines, [f"since=8 {_sha(8)} wait final_ci_running {old}"])

	def test_changed_reason_restarts_since(self) -> None:
		rows = _decide([_pr()], record=self._record(f"since=8 {_sha(8)} wait final_ci_running {NOW - 9999}"))
		self.assertEqual(rows[0]["since"], NOW)


class ReplayFixtures(unittest.TestCase):
	"""Each replay must end in an action or a named hold, never a silent stall."""

	def test_acceptance_unmet_on_approved_head(self) -> None:
		# #12143 / #12119: ai:acceptance-unmet is advisory and never holds.
		self.assertEqual(_one(_pr(labels=["ai:acceptance-unmet"])), ("merge", "ready"))

	def test_issue_12222_loop(self) -> None:
		# Assumed shape of #12222's loop: the same head had its final CI
		# re-dispatched again and again; the attempt limit names the hold.
		gate = [_status("ai-review/head-gate")]
		record = "merge-controller v1\n" + f"attempt=8 {_sha(8)} dispatch_final_ci 2 777\n"
		self.assertEqual(_one(_pr(statuses=gate, final_ci_runs=[_run(777, conclusion="cancelled")]), record=record),
			("hold", "attempts_exhausted:dispatch_final_ci:run=777"))

	def test_cancelled_final_ci(self) -> None:
		self.assertEqual(_one(_pr(statuses=[_status("ai-review/head-gate")], final_ci_runs=[_run(1, conclusion="cancelled")])),
			("dispatch_final_ci", "cancelled"))

	def test_only_failed_delta_run(self) -> None:
		runs = [_run(1, conclusion="failure", title="CI [pr:8] [delta]")]
		self.assertEqual(_one(_pr(statuses=[_status("ai-review/head-gate")], final_ci_runs=runs)), ("dispatch_final_ci", "partial_failed"))

	def test_finished_run_without_ci_final(self) -> None:
		self.assertEqual(_one(_pr(statuses=[_status("ai-review/head-gate")], final_ci_runs=[_run(1)])), ("dispatch_final_ci", "unposted"))


class DecideCli(unittest.TestCase):
	def setUp(self) -> None:
		self.dir = Path(tempfile.mkdtemp(prefix="merge_controller_"))
		self.addCleanup(shutil.rmtree, self.dir, True)

	def _cli(self, snap: object, record: str = "", now: str = str(NOW), env: dict | None = None) -> subprocess.CompletedProcess:
		snap_path = self.dir / "snap.json"
		snap_path.write_text(snap if isinstance(snap, str) else json.dumps(snap))
		record_path = self.dir / "record.txt"
		record_path.write_text(record)
		run_env = {k: v for k, v in os.environ.items() if not k.startswith("MERGE_CONTROLLER_")}
		run_env.update(env or {})
		return subprocess.run([sys.executable, "-I", "-B", str(HELPER), "decide", "--snapshot", str(snap_path), "--record",
			str(record_path), "--now", now, "--record-out", str(self.dir / "next.txt")], capture_output=True, text=True, env=run_env, timeout=60)

	def test_shadow_record_stores_only_tick_and_since(self) -> None:
		# Issue #12240 work item 6: the shadow record keeps only `since` and
		# the tick time; earlier `attempt=` lines are not carried forward.
		record = (f"merge-controller v1\ntick=1\nattempt=8 {_sha(8)} dispatch_final_ci 1 42\n"
			f"attempt=9 {_sha(99)} merge 1 -\n")
		res = self._cli(_snap([_pr()]), record)
		self.assertEqual(res.returncode, 0, res.stderr)
		lines = (self.dir / "next.txt").read_text().splitlines()
		self.assertEqual(lines[:2], ["merge-controller v1", f"tick={NOW}"])
		self.assertTrue(all(line.startswith("since=") for line in lines[2:]), lines)
		self.assertEqual(mc.parse_record("\n".join(lines))["attempts"], {})

	def test_output_lines_and_record(self) -> None:
		res = self._cli(_snap([_pr(9), _pr(8)]))
		self.assertEqual(res.returncode, 0, res.stderr)
		rows = [json.loads(line) for line in res.stdout.splitlines()]
		self.assertEqual([r["pr"] for r in rows], [8, 9])
		self.assertTrue(all(list(r) == list(mc.OUTPUT_KEYS) for r in rows))
		self.assertEqual((self.dir / "next.txt").read_text().splitlines()[:2], ["merge-controller v1", f"tick={NOW}"])

	def test_invalid_input_exits_2_silently(self) -> None:
		bad = [("{not json", "", str(NOW)), (json.dumps({"schema": "other"}), "", str(NOW)), (_snap([_pr()]), "", "soon"),
			(_snap([_pr()]), "merge-lease v1\n", str(NOW)), (_snap([{**_pr(), "head": "zz"}]), "", str(NOW))]
		for snap, record, now in bad:
			with self.subTest(record=record, now=now):
				res = self._cli(snap, record, now)
				self.assertEqual((res.returncode, res.stdout), (2, ""))

	def test_settings_clamped(self) -> None:
		record = f"merge-controller v1\nattempt=8 {_sha(8)} dispatch_final_ci 2 5\n"
		snap = _snap([_pr(statuses=[_status("ai-review/head-gate")], final_ci_runs=[])])
		for value in ("9", "0", "abc", ""):
			with self.subTest(value=value):
				res = self._cli(snap, record, env={"MERGE_CONTROLLER_MAX_ATTEMPTS": value})
				self.assertEqual(json.loads(res.stdout)["decision"], "hold")
		res = self._cli(snap, record, env={"MERGE_CONTROLLER_MAX_ATTEMPTS": "5"})
		self.assertEqual(json.loads(res.stdout)["decision"], "dispatch_final_ci")
		with unittest.mock.patch.dict(os.environ, {"MERGE_CONTROLLER_STALL_HOURS": "49", "MERGE_CONTROLLER_STUCK_RUN_HOURS": "0"}):
			self.assertEqual(mc.settings(), {"max_attempts": 2, "stall_hours": 6, "stuck_run_hours": 24})


# ---------------------------------------------------------------- shell tick

def _graphql_node(n: int, labels: list[str] | None = None, gate_login: str = LOGIN, ci_final: bool = True) -> dict:
	contexts = [{"id": f"S{n}", "context": "ai-review/head-gate", "state": "SUCCESS", "createdAt": _iso(NOW), "creator": {"login": gate_login}}]
	if ci_final:
		contexts.append({"id": f"C{n}", "context": "ci/final", "state": "SUCCESS", "createdAt": _iso(NOW), "creator": {"login": "github-actions"}})
	return {"number": n, "headRefOid": _sha(n), "mergeable": "MERGEABLE", "labels": {"nodes": [{"name": x} for x in (labels or [])]},
		"files": {"totalCount": 1, "nodes": [{"path": f"f{n}.py"}]}, "closingIssuesReferences": {"nodes": []},
		"commits": {"nodes": [{"commit": {"oid": _sha(n), "status": {"contexts": contexts}}}]}}


def _pull(n: int, title: str = "AI implementation", labels: list[str] | None = None) -> dict:
	return {"number": n, "title": title, "draft": False, "base": {"ref": "main"}, "created_at": "2026-12-27T00:00:00Z",
		"updated_at": "2026-12-27T00:00:00Z", "head": {"ref": f"ai/issue-{n}", "sha": _sha(n), "repo": {"full_name": REPO}}}


class ShadowTick(unittest.TestCase):
	MARKER = "headRefOid mergeable labels(first:50)"

	def setUp(self) -> None:
		if shutil.which("jq") is None:
			self.skipTest("jq binary not available in test environment")
		self.dir = Path(tempfile.mkdtemp(prefix="merge_controller_tick_"))
		self.addCleanup(shutil.rmtree, self.dir, True)
		bindir = self.dir / "bin"
		bindir.mkdir()
		gh = bindir / "gh"
		gh.write_text(f"#!/usr/bin/env bash\nexec python3 {str(FAKE)!r} \"$@\"\n")
		gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
		self.state_path = self.dir / "state.json"
		self.log_path = self.dir / "gh.log"
		self.env = {"PATH": f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}", "HOME": str(self.dir),
			"PYTHONDONTWRITEBYTECODE": "1", "FAKE_GH_STATE": str(self.state_path), "FAKE_GH_LOG": str(self.log_path),
			"GITHUB_REPOSITORY": REPO, "PR_CHECKS_REPOSITORY": REPO, "GH_RETRY_MAX_ATTEMPTS": "1", "TMPDIR": str(self.dir),
			"SUPPORT_SCRIPTS_DIR": str(REPO_ROOT / "scripts"), "REVIEW_FINAL_CI_WORKFLOW": "ci.yml",
			"MERGE_CONTROLLER_MODE": "shadow", "TG_BOT_SECRET": "", "FINAL_CI_MERGE_RESUME_ENABLED": "false"}

	def _state(self, pulls: list[dict], nodes: dict, **extra) -> dict:
		state = {"user": LOGIN, "default_branch": "main", "pulls": pulls, "refs": {}, "commits": {}, "active_runs": [],
			"graphql_by_marker": {self.MARKER: {"data": {"repository": nodes}}}, "wf_runs_list": [],
			"compare": {"ahead_by": 0, "files": []}}
		state.update(extra)
		return state

	def _tick(self, state: dict, env: dict | None = None, ticks: int = 1) -> tuple[subprocess.CompletedProcess, list[str]]:
		self.state_path.write_text(json.dumps(state))
		self.log_path.write_text("")
		run_env = dict(self.env)
		run_env.update(env or {})
		for key in [k for k, v in run_env.items() if v is None]:
			run_env.pop(key)
		res = None
		for _ in range(ticks):
			res = subprocess.run(["bash", str(TRAIN), "release"], env=run_env, capture_output=True, text=True, timeout=180)
		return res, self.log_path.read_text().splitlines()

	@property
	def fake_state(self) -> dict:
		return json.loads(self.state_path.read_text())

	def _lines(self, out: str, prefix: str) -> list[str]:
		return [line for line in out.splitlines() if line.startswith(prefix + " ")]

	def test_logs_one_decision_per_approved_pr(self) -> None:
		state = self._state([_pull(8), _pull(9), _pull(10)],
			{"pr_8": _graphql_node(8), "pr_9": _graphql_node(9, gate_login="mallory"), "pr_10": _graphql_node(10, ci_final=False)})
		res, _calls = self._tick(state)
		self.assertEqual(res.returncode, 0, res.stderr)
		decisions = [line for line in self._lines(res.stdout, "MERGE_CONTROLLER") if " pr=" in line]
		self.assertEqual(len(decisions), 2, res.stdout)
		self.assertIn(f"MERGE_CONTROLLER pr=8 head={_sha(8)} base=main mode=shadow decision=merge reason=ready final_ci=passed", decisions[0])
		self.assertIn("pr=10 ", decisions[1])
		self.assertIn("decision=dispatch_final_ci reason=missing", decisions[1])
		compares = self._lines(res.stdout, "MERGE_CONTROLLER_COMPARE")
		self.assertEqual(len(compares), 2)
		# The lease tick was skipped as idle and the controller still ran.
		self.assertIn("lease_tick=skipped_idle", res.stdout)
		self.assertIn(f"MERGE_CONTROLLER_COMPARE pr=8 head={_sha(8)} controller=merge:ready queue=idle_skip", compares[0])
		self.assertIn("MERGE_CONTROLLER outcome=decided mode=shadow owned=2 decisions=2 record=written", res.stdout)
		self.assertNotIn("reason=internal_error", res.stdout)
		self.assertEqual(list(self.dir.glob("merge-controller.*")), [])
		record = self.fake_state["commits"][self.fake_state["refs"]["refs/merge-controller/main"]]["message"]
		self.assertTrue(record.startswith("merge-controller v1\ntick="))
		self.assertIn(f"since=8 {_sha(8)} merge ready ", record)

	def test_shadow_tick_makes_no_writes_but_the_record(self) -> None:
		evil = "$(touch mc-pwned) `touch mc-pwned2`"
		state = self._state([_pull(8, title=evil), _pull(9)], {"pr_8": _graphql_node(8, labels=[evil]), "pr_9": _graphql_node(9)})
		res, calls = self._tick(state, ticks=2)
		self.assertEqual(res.returncode, 0, res.stderr)
		self.assertFalse((self.dir / "mc-pwned").exists() or (REPO_ROOT / "mc-pwned").exists())
		self.assertIn("record=written", res.stdout)
		for call in calls:
			with self.subTest(call=call):
				self.assertFalse(call.startswith("gh workflow run") or call.startswith("gh pr "), call)
				self.assertNotIn("mutation", call)
				method = re.search(r"-X (POST|PATCH|PUT|DELETE)\b", call)
				if method:
					self.assertRegex(call, r"repos/owner/repo/git/(commits|refs)")
		self.assertNotIn("dispatched", self.fake_state)
		self.assertNotIn("merged", self.fake_state)
		self.assertEqual(self.fake_state.get("labels", {}), {})

	def test_no_approved_pr_skips_listing_and_record(self) -> None:
		state = self._state([_pull(8)], {"pr_8": _graphql_node(8, gate_login="mallory")})
		res, calls = self._tick(state)
		self.assertEqual(res.returncode, 0, res.stderr)
		self.assertIn("MERGE_CONTROLLER outcome=decided mode=shadow owned=0 decisions=0 record=skipped", res.stdout)
		self.assertNotIn("reason=internal_error", res.stdout)
		self.assertFalse(any("merge-controller" in c or "actions/runs" in c for c in calls), calls)

	def test_off_mode_makes_no_controller_calls(self) -> None:
		state = self._state([_pull(8)], {"pr_8": _graphql_node(8)})
		res, calls = self._tick(state, env={"MERGE_CONTROLLER_MODE": None})
		self.assertEqual(res.returncode, 0, res.stderr)
		self.assertIn("MERGE_CONTROLLER outcome=disabled mode=off", res.stdout)
		self.assertFalse(any("merge-controller" in c or self.MARKER in c or "actions/workflows/ci.yml" in c for c in calls), calls)
		res, _calls = self._tick(state, env={"MERGE_CONTROLLER_MODE": "bogus"})
		self.assertIn("MERGE_CONTROLLER outcome=disabled mode=off", res.stdout)

	def test_on_without_act_script_runs_as_shadow(self) -> None:
		# Issue #12389 ships scripts/merge_controller_act.sh, so the staged copy
		# without it is built here (the rollout case: a ref that lacks it).
		support = self.dir / "support_no_act"
		support.mkdir()
		for name in ("gh_helpers.sh", "pr_checks_lib.sh", "label_helpers.sh", "merge_controller.py"):
			shutil.copy(REPO_ROOT / "scripts" / name, support / name)
		train = support / "review_merge_train.sh"
		shutil.copy(TRAIN, train)
		self.state_path.write_text(json.dumps(self._state([_pull(8)], {"pr_8": _graphql_node(8)})))
		self.log_path.write_text("")
		run_env = {**self.env, "SUPPORT_SCRIPTS_DIR": str(support), "MERGE_CONTROLLER_MODE": "on"}
		res = subprocess.run(["bash", str(train), "release"], env=run_env, capture_output=True, text=True, timeout=180)
		self.assertIn("MERGE_CONTROLLER outcome=act_unavailable mode=on", res.stdout)
		self.assertIn("mode=shadow decision=merge", res.stdout)
		self.assertNotIn("MERGE_CONTROLLER_ACT", res.stdout)

	def test_record_conflict(self) -> None:
		old, peer = "a" * 40, "b" * 40
		state = self._state([_pull(8)], {"pr_8": _graphql_node(8)},
			refs={"refs/merge-controller/main": old},
			commits={old: {"message": "merge-controller v1\ntick=1\n", "tree": "f" * 40, "parents": []},
				peer: {"message": "merge-controller v1\ntick=2\n", "tree": "f" * 40, "parents": []}},
			move_ref_on_patch={"refs/merge-controller/main": peer})
		res, _calls = self._tick(state)
		self.assertEqual(res.returncode, 0, res.stderr)
		self.assertIn("MERGE_CONTROLLER outcome=record_conflict base=main", res.stdout)
		self.assertIn("record=conflict", res.stdout)
		self.assertEqual(self.fake_state["refs"]["refs/merge-controller/main"], peer)

	def test_graphql_failure_is_facts_unreadable(self) -> None:
		state = self._state([_pull(8)], {"pr_8": _graphql_node(8)}, fail=[self.MARKER])
		res, _calls = self._tick(state)
		self.assertEqual(res.returncode, 0, res.stderr)
		self.assertIn("decision=wait reason=facts_unreadable", res.stdout)

	def test_helper_missing_logs_and_continues(self) -> None:
		support = self.dir / "support"
		support.mkdir()
		for name in ("gh_helpers.sh", "pr_checks_lib.sh", "label_helpers.sh"):
			shutil.copy(REPO_ROOT / "scripts" / name, support / name)
		train = support / "review_merge_train.sh"
		shutil.copy(TRAIN, train)
		self.state_path.write_text(json.dumps(self._state([_pull(8)], {"pr_8": _graphql_node(8)})))
		run_env = {**self.env, "SUPPORT_SCRIPTS_DIR": str(support)}
		res = subprocess.run(["bash", str(train), "release"], env=run_env, capture_output=True, text=True, timeout=180)
		self.assertEqual(res.returncode, 0, res.stderr)
		self.assertIn("MERGE_CONTROLLER outcome=skipped reason=helper_missing", res.stdout)
		self.assertIn("MERGE_TRAIN_RELEASE_SUMMARY", res.stdout)

	def test_mode_default_depends_on_repository(self) -> None:
		script = TRAIN.read_text()
		lib = self.dir / "train_lib.sh"
		lib.write_text(script[:script.index('case "${MT_SUBCOMMAND}" in\n\tgate) _mt_gate ;;')])
		for repo, expected in (("shubhodeep1/coding-workflows", "shadow"), ("Shubhodeep1/Coding-Workflows", "shadow"), ("other/repo", "off")):
			with self.subTest(repo=repo):
				env = {k: v for k, v in self.env.items() if k != "MERGE_CONTROLLER_MODE"}
				env["GITHUB_REPOSITORY"] = repo
				res = subprocess.run(["bash", "-c", f"source {str(lib)!r}\nset +e\n_mc_mode; echo MODE=$_MC_MODE"], env=env,
					capture_output=True, text=True, timeout=60)
				self.assertIn(f"MODE={expected}", res.stdout)



if __name__ == "__main__":
	unittest.main()
