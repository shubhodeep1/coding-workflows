#!/usr/bin/env python3
"""Merge queue controller, Phase 3: act and stand-down (issue #12389; Refs #12239).

Covers scripts/merge_controller_act.sh (_mc_act_run: one claim, then exactly
one existing function per decision; the race between two ticks; hold
comments and Telegram), _mc_owns in scripts/pr_checks_lib.sh (every reason
to return 1), and the stand-down at each actor in mode `on` next to the
unchanged behaviour in `shadow`. Runs against tests/merge_lease_fake_gh.py.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_merge_controller as tmc  # noqa: E402
import test_merge_lease_ready_grant as rg  # noqa: E402
from test_merge_lease import WAIT, _gates_ok, _Harness, _p2_jsonl, _pull  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
ACT = SCRIPTS / "merge_controller_act.sh"
LIB = SCRIPTS / "pr_checks_lib.sh"
SWEEP = SCRIPTS / "review_final_ci_sweep.sh"
FAILED = SCRIPTS / "review_final_ci_failed.sh"
POLL = SCRIPTS / "orchestrate_poll_process.sh"
AUTO = SCRIPTS / "review_enable_auto_merge.sh"
TRAIN = SCRIPTS / "review_merge_train.sh"
MC_REF = "refs/merge-controller/main"
ON = {"MERGE_CONTROLLER_MODE": "on"}
SHADOW = {"MERGE_CONTROLLER_MODE": "shadow"}


def _sha(n: int) -> str:
	return f"{n:040d}"


def _mc_record(*entries: str, tick: int | None = None, act: bool = True) -> str:
	# act=True: the `act=on` marker only the act step's claims write; without
	# it (a shadow or fallback write) _mc_owns grants no ownership.
	head = ["merge-controller v1", f"tick={int(time.time()) if tick is None else tick}"] + (["act=on"] if act else [])
	return "\n".join([*head, *entries]) + "\n"


def _since(pr: int, decision: str = "merge", reason: str = "ready", since: int | None = None) -> str:
	return f"since={pr} {_sha(pr)} {decision} {reason} {int(time.time()) if since is None else since}"


def _seed_mc(st: dict, record: str, sha: str = "d" * 40) -> dict:
	st.setdefault("commits", {})[sha] = {"message": record, "tree": "f" * 40, "parents": []}
	st.setdefault("refs", {})[MC_REF] = sha
	return st


def _writes(h: _Harness) -> list[str]:
	"""Mutating calls outside the controller's own record."""
	out = []
	for line in h.log_path.read_text().splitlines():
		if line.startswith("gh workflow run") or line.startswith("gh pr "):
			out.append(line)
		elif re.search(r"-X (POST|PATCH|PUT|DELETE)\b", line) and "/git/" not in line:
			out.append(line)
	return out


def _calls(h: _Harness) -> list[str]:
	return h.log_path.read_text().splitlines()


# ---------------------------------------------------------------- _mc_owns

class McOwns(unittest.TestCase):
	def _owns(self, st: dict, env: dict | None = None, args: str = f"main owner/repo - - 8 {_sha(8)}", lib: Path = LIB,
			twice: bool = False) -> tuple[_Harness, str]:
		h = _Harness(st)
		call = f"_mc_owns {args}; echo RC=$? DEC=${{_MC_OWNS_DECISION}} HOLD=${{_MC_OWNS_HOLD}}"
		body = (call + "\n" + call) if twice else call
		if lib != LIB:
			body = body.replace("_mc_owns", "_mc_owns", 1)
			res = subprocess.run(["bash", "-c", f"set -uo pipefail\ngh_retry() {{ \"$@\"; }}\n_safe_gh_jq() {{ gh api \"$@\"; }}\nsource {str(lib)!r}\n{body}"],
				env={**h.env, **(env or {})}, capture_output=True, text=True, timeout=120)
		else:
			res = h.lib(body, env)
		return h, res.stdout + res.stderr

	def test_owned_head(self) -> None:
		_h, out = self._owns(_seed_mc({}, _mc_record(_since(8))), ON)
		self.assertIn("RC=0 DEC=merge HOLD=", out)

	def test_hold_and_long_wait_set_hold(self) -> None:
		_h, out = self._owns(_seed_mc({}, _mc_record(_since(8, "hold", "label:ai:needs-human"))), ON)
		self.assertIn("RC=0 DEC=hold HOLD=true", out)
		_h, out = self._owns(_seed_mc({}, _mc_record(_since(8, "wait", "review_running", since=int(time.time()) - 7 * 3600))), ON)
		self.assertIn("RC=0 DEC=wait HOLD=true", out)

	def test_mode_shadow_and_off_make_no_call(self) -> None:
		for env in (SHADOW, {"MERGE_CONTROLLER_MODE": "off"}, {"MERGE_CONTROLLER_MODE": ""}):
			with self.subTest(env=env):
				h, out = self._owns(_seed_mc({}, _mc_record(_since(8))), env)
				self.assertIn("RC=1", out)
				self.assertFalse(any("merge-controller" in c for c in _calls(h)))

	def test_missing_helper_files(self) -> None:
		for missing in ("merge_controller.py", "merge_controller_act.sh"):
			with self.subTest(missing=missing):
				d = Path(_Harness({}).dir) / "support"
				d.mkdir()
				for name in ("pr_checks_lib.sh", "merge_controller.py", "merge_controller_act.sh"):
					if name != missing:
						shutil.copy(SCRIPTS / name, d / name)
				h, out = self._owns(_seed_mc({}, _mc_record(_since(8))), ON, lib=d / "pr_checks_lib.sh")
				self.assertIn("RC=1", out)
				self.assertFalse(any("merge-controller" in c for c in _calls(h)))

	def test_record_without_act_marker_is_not_owned(self) -> None:
		# Issue #12389: a shadow write, or the mode-`on` act_unavailable
		# fallback write of record-next.txt, has a fresh tick= and since= but
		# no act=on line, so the old actors keep acting.
		_h, out = self._owns(_seed_mc({}, _mc_record(_since(8), act=False)), ON)
		self.assertIn("RC=1", out)

	def test_stale_or_future_tick(self) -> None:
		for tick in (int(time.time()) - 3700, int(time.time()) + 900):
			with self.subTest(tick=tick):
				_h, out = self._owns(_seed_mc({}, _mc_record(_since(8), tick=tick)), ON)
				self.assertIn("RC=1", out)

	def test_failed_read_is_cached(self) -> None:
		h, out = self._owns(_seed_mc({"fail": ["matching-refs/merge-controller"]}, _mc_record(_since(8))), ON, twice=True)
		self.assertEqual(out.count("RC=1"), 2, out)
		self.assertEqual(sum("matching-refs/merge-controller" in c for c in _calls(h)), 1)

	def test_other_refusals(self) -> None:
		st = _seed_mc({}, _mc_record(_since(8), _since(9, "wait", "facts_unreadable"), _since(10, "hold", "live_copy:unverified"),
			_since(11, "hold", "live_copy")))
		cases = {
			"facts_unreadable": f"main owner/repo - - 9 {_sha(9)}",
			# No cached live-copy verdict: handed back so the lease path runs the check.
			"live_copy_unverified": f"main owner/repo - - 10 {_sha(10)}",
			# A confirmed live-copy hold is handed back too, so the lease path keeps the verdict fresh.
			"live_copy_confirmed": f"main owner/repo - - 11 {_sha(11)}",
			"no_entry": f"main owner/repo - - 7 {_sha(7)}",
			"other_head": f"main owner/repo - - 8 {_sha(1)}",
			"head_repo": f"main fork/repo - - 8 {_sha(8)}",
			"gate": f"main owner/repo pending - 8 {_sha(8)}",
			"creator_unknown": f"main owner/repo success mallory 8 {_sha(8)}",
			"no_pr": "main owner/repo success -",
			"absent_record": f"stable owner/repo - - 8 {_sha(8)}",
		}
		for name, args in cases.items():
			with self.subTest(case=name):
				_h, out = self._owns(st, ON, args=args)
				self.assertIn("RC=1", out)
		_h, out = self._owns(st, {**ON, "MT_AUTOMATION_LOGIN": "pipeline-bot"}, args=f"main OWNER/Repo success pipeline-bot 8 {_sha(8)}")
		self.assertIn("RC=0", out)


# ---------------------------------------------------------------- act step

STUBS = r'''
source "$ACT_SCRIPT"
_pr_ensure_final_ci() { echo "CALL ensure $2 $3 $4 force=${PR_FINAL_CI_FORCE_REASON:-}"; PR_FINAL_CI_OUTCOME="${STUB_FCI:-dispatched}"; }
_mt_dispatch_review() { echo "CALL review $1 $2"; }
_pr_base_fresh_for_merge() { echo "CALL sync $1 $2 $3"; PR_BASE_FRESHNESS_OUTCOME=overlap; PR_BASE_FRESH_UPDATE_OUTCOME="${STUB_UPDATE:-accepted}"; return 1; }
_merge_lease_gate() { echo "CALL gate $1 $2 $3 $4"; MERGE_LEASE_REASON=holder_shares_paths; return "${STUB_GATE_RC:-0}"; }
_mt_merge_lease_grant_merge() { echo "CALL grant $(jq -r .number <<< "$1") $2"; return 0; }
_mt_upsert_comment() { [ -z "${STUB_UPSERT_EXIT:-}" ] || exit 0; echo "CALL upsert $1"; printf '%s' "$3" > "$T/body.txt"; return "${STUB_UPSERT_RC:-0}"; }
_mt_find_marker_comment_id() { echo 55; }
_mt_replace_comment() { echo "CALL replace $1"; }
'''


class ActStep(unittest.TestCase):
	def _run(self, decisions: list[dict], prev: str = "", st: dict | None = None, env: dict | None = None,
			body: str = '_mc_act_run "$T" main; echo STATE=$_MC_ACT_RECORD_STATE') -> tuple[_Harness, str]:
		st = dict(st or {})
		st.setdefault("user", "pipeline-bot")
		h = _Harness(st)
		t = h.dir / "tick"
		t.mkdir()
		now = int(time.time())
		(t / "decisions.jsonl").write_text("".join(json.dumps({"pr": d["pr"], "head": _sha(d["pr"]), "base": "main",
			"decision": d["decision"], "reason": d["reason"], "waits_on": d.get("waits_on", []), "final_ci": "passed",
			"since": now, "attempts": {}}) + "\n" for d in decisions))
		(t / "record-next.txt").write_text(_mc_record(*[_since(d["pr"], d["decision"], d["reason"], now) for d in decisions], tick=now))
		(t / "record.txt").write_text(prev)
		(t / "prs.jsonl").write_text("".join(json.dumps({"number": d["pr"], "head": f"ai/issue-{d['pr']}", "head_repo": "owner/repo",
			"head_sha": _sha(d["pr"]), "base": "main", "draft": False, "labels": [], "title": "t"}) + "\n" for d in decisions))
		prelude = 'if [ -n "${SEED_SHA:-}" ]; then _MC_RECORD_SHA="${SEED_SHA}"; _MC_RECORD_TREE=' + "f" * 40 + "; fi\n"
		res = h.train_fn(STUBS + prelude + body, {"T": str(t), "ACT_SCRIPT": str(ACT), **ON, **(env or {})})
		return h, res.stdout + res.stderr

	def _record(self, h: _Harness) -> str:
		state = h.state
		return state["commits"][state["refs"][MC_REF]]["message"]

	def test_each_decision_makes_exactly_its_action(self) -> None:
		cases = [
			({"pr": 6, "decision": "dispatch_review", "reason": "conflict"}, [f"CALL review 6 {_sha(6)}"]),
			({"pr": 8, "decision": "dispatch_final_ci", "reason": "unposted"}, [f"CALL ensure 8 {_sha(8)} ai/issue-8 force=unposted"]),
			({"pr": 9, "decision": "dispatch_final_ci", "reason": "missing"}, [f"CALL ensure 9 {_sha(9)} ai/issue-9 force="]),
			({"pr": 10, "decision": "dispatch_final_ci", "reason": "infra", "waits_on": [77]}, [f"CALL ensure 10 {_sha(10)} ai/issue-10 force=infra"]),
			({"pr": 11, "decision": "dispatch_review", "reason": "final_ci_failed", "waits_on": [78]}, [f"CALL review 11 {_sha(11)}"]),
			({"pr": 12, "decision": "sync_base", "reason": "base_moved"}, [f"CALL sync 12 {_sha(12)} main"]),
			({"pr": 15, "decision": "merge", "reason": "ready"}, [f"CALL gate 15 main {_sha(15)} merge", "CALL grant 15 main"]),
		]
		for decision, expected in cases:
			with self.subTest(decision=decision):
				h, out = self._run([decision])
				calls = [ln for ln in out.splitlines() if ln.startswith("CALL ")]
				self.assertEqual(calls, expected, out)
				self.assertIn(f"MERGE_CONTROLLER_ACT pr={decision['pr']} head={_sha(decision['pr'])} action={decision['decision']} outcome=done", out)
				run = str(decision["waits_on"][0]) if decision.get("waits_on") and decision["decision"].startswith("dispatch") else "-"
				self.assertIn(f"attempt={decision['pr']} {_sha(decision['pr'])} {decision['decision']} 1 {run}", self._record(h))
				self.assertIn("STATE=written", out)

	def test_wait_makes_no_action(self) -> None:
		_h, out = self._run([{"pr": 7, "decision": "wait", "reason": "final_ci_running"}])
		self.assertNotIn("CALL ", out)
		self.assertNotIn("MERGE_CONTROLLER_ACT", out)

	def test_refused_counts_as_attempt(self) -> None:
		prev = _mc_record(_since(15), f"attempt=15 {_sha(15)} merge 1 -")
		h, out = self._run([{"pr": 15, "decision": "merge", "reason": "ready"}], prev=prev, env={"STUB_GATE_RC": "1"})
		self.assertIn("outcome=refused reason=lease_holder_shares_paths", out)
		self.assertNotIn("CALL grant", out)
		self.assertIn(f"attempt=15 {_sha(15)} merge 2 -", self._record(h))
		_h, out = self._run([{"pr": 9, "decision": "dispatch_final_ci", "reason": "missing"}], env={"STUB_FCI": "exists"})
		self.assertIn("outcome=refused reason=final_ci_exists", out)

	def test_new_head_resets_attempts(self) -> None:
		prev = _mc_record(f"attempt=15 {_sha(1)} merge 2 -")
		h, _out = self._run([{"pr": 15, "decision": "merge", "reason": "ready"}], prev=prev)
		self.assertIn(f"attempt=15 {_sha(15)} merge 1 -", self._record(h))
		self.assertNotIn(_sha(1), self._record(h))

	def test_two_ticks_same_record_only_one_acts(self) -> None:
		old = "a" * 40
		st = _seed_mc({}, _mc_record(tick=1), sha=old)
		body = ('_mc_act_run "$T" main; echo FIRST=$_MC_ACT_RECORD_STATE\n'
			'_MC_RECORD_SHA="${SEED_SHA}"; _MC_RECORD_TREE=' + "f" * 40 + '\n'
			'_mc_act_run "$T" main; echo SECOND=$_MC_ACT_RECORD_STATE')
		_h, out = self._run([{"pr": 6, "decision": "dispatch_review", "reason": "conflict"}], st=st, env={"SEED_SHA": old}, body=body)
		self.assertEqual(len([ln for ln in out.splitlines() if ln.startswith("CALL review")]), 1, out)
		self.assertIn("FIRST=written", out)
		self.assertIn("SECOND=conflict", out)
		self.assertIn("MERGE_CONTROLLER outcome=claim_lost base=main", out)

	def _tg(self, h_dir: Path) -> tuple[Path, Path]:
		helper = h_dir / "tg.sh"
		log = h_dir / "tg.log"
		helper.write_text('tg_send_msg() { printf "TG %s %s\\n" "$2" "$1" >> "$TGLOG"; }\n'
			'_tg_should_send() { case "${ALERT_MSG_LEVEL:-WARNING}" in SILENT) return 1 ;; WARNING) [ "$1" != INFO ] ;; *) return 0 ;; esac; }\n')
		return helper, log

	def test_hold_comment_and_alert_once_per_reason(self) -> None:
		tmp = Path(_Harness({}).dir)
		helper, log = self._tg(tmp)
		env = {"MERGE_TRAIN_TG_HELPERS": str(helper), "TGLOG": str(log), "TG_BOT_SECRET": "x", "TG_CHAT_ID": "1"}
		hold = {"pr": 8, "decision": "hold", "reason": "attempts_exhausted:merge:run=4242"}
		h, out = self._run([hold], env=env)
		self.assertIn("CALL upsert 8", out)
		body = (h.dir / "tick" / "body.txt").read_text()
		self.assertTrue(body.startswith("<!-- ai:merge-controller:v1 -->"))
		self.assertIn("attempts_exhausted:merge:run=4242", body)
		self.assertIn("https://github.com/owner/repo/actions/runs/4242", body)
		self.assertIn("a maintainer", body)
		self.assertIn(f"hold=8 {_sha(8)} attempts_exhausted:merge:run=4242", self._record(h))
		self.assertEqual(log.read_text().splitlines()[0].split()[1], "WARNING")
		# The same hold next tick: no second comment or alert.
		_h, out = self._run([hold], prev=self._record(h), env=env)
		self.assertNotIn("CALL upsert", out)
		self.assertEqual(len(log.read_text().splitlines()), 1)
		# INFO for automation; respected by ALERT_MSG_LEVEL.
		stalled = {"pr": 9, "decision": "hold", "reason": "stalled:review_running"}
		self._run([stalled], env=env)
		self.assertEqual(len(log.read_text().splitlines()), 1)
		self._run([stalled], env={**env, "ALERT_MSG_LEVEL": "INFO"})
		self.assertIn("TG INFO", log.read_text())
		self._run([{"pr": 10, "decision": "hold", "reason": "label:ai:needs-human"}], env={**env, "ALERT_MSG_LEVEL": "SILENT"})
		self.assertNotIn("#10", log.read_text())

	def test_leaving_hold_clears_comment(self) -> None:
		prev = _mc_record(f"hold=8 {_sha(8)} label:ai:needs-human")
		h, out = self._run([{"pr": 8, "decision": "merge", "reason": "ready"}], prev=prev)
		self.assertIn("CALL replace 55", out)
		self.assertNotIn("hold=8", self._record(h))

	def test_sync_base_failed_update_is_not_done(self) -> None:
		_h, out = self._run([{"pr": 12, "decision": "sync_base", "reason": "base_moved"}], env={"STUB_UPDATE": "failed"})
		self.assertIn(f"MERGE_CONTROLLER_ACT pr=12 head={_sha(12)} action=sync_base outcome=failed reason=freshness_update_failed", out)

	def test_force_reason_does_not_leak_to_later_decision(self) -> None:
		_h, out = self._run([{"pr": 8, "decision": "dispatch_final_ci", "reason": "unposted"},
			{"pr": 9, "decision": "dispatch_final_ci", "reason": "missing"}])
		calls = [ln for ln in out.splitlines() if ln.startswith("CALL ensure")]
		self.assertEqual(calls, [f"CALL ensure 8 {_sha(8)} ai/issue-8 force=unposted", f"CALL ensure 9 {_sha(9)} ai/issue-9 force="], out)

	def test_failed_hold_comment_is_retried_next_tick(self) -> None:
		hold = {"pr": 8, "decision": "hold", "reason": "label:ai:needs-human"}
		h, out = self._run([hold], env={"STUB_UPSERT_RC": "1"})
		self.assertIn("comment=failed", out)
		self.assertNotIn("hold=8", self._record(h))
		_h, out = self._run([hold], prev=self._record(h))
		self.assertIn("CALL upsert 8", out)

	def test_failing_comment_sends_one_alert_only(self) -> None:
		# Telegram goes out only after the comment lands, so a comment write
		# that keeps failing sends no alert per tick; once it lands, one alert.
		tmp = Path(_Harness({}).dir)
		helper, log = self._tg(tmp)
		env = {"MERGE_TRAIN_TG_HELPERS": str(helper), "TGLOG": str(log), "TG_BOT_SECRET": "x", "TG_CHAT_ID": "1"}
		hold = {"pr": 8, "decision": "hold", "reason": "label:ai:needs-human"}
		h, out = self._run([hold], env={**env, "STUB_UPSERT_RC": "1"})
		self.assertIn("comment=failed", out)
		h, out = self._run([hold], prev=self._record(h), env={**env, "STUB_UPSERT_RC": "1"})
		self.assertIn("comment=failed", out)
		self.assertFalse(log.exists() and log.read_text().strip(), "no alert while the comment fails")
		h, out = self._run([hold], prev=self._record(h), env=env)
		self.assertIn("comment=written", out)
		_h, out = self._run([hold], prev=self._record(h), env=env)
		self.assertNotIn("CALL upsert", out)
		self.assertEqual(len(log.read_text().splitlines()), 1, log.read_text())

	def test_failed_comment_keeps_previous_hold_line(self) -> None:
		# A hold moved to a new head whose comment write fails keeps the PR's
		# previous hold= line, so no second alert for the same reason follows
		# and the comment can still be cleared when the hold ends.
		tmp = Path(_Harness({}).dir)
		helper, log = self._tg(tmp)
		env = {"MERGE_TRAIN_TG_HELPERS": str(helper), "TGLOG": str(log), "TG_BOT_SECRET": "x", "TG_CHAT_ID": "1"}
		prev = _mc_record(f"hold=8 {_sha(1)} label:ai:needs-human")
		hold = {"pr": 8, "decision": "hold", "reason": "label:ai:needs-human"}
		h, _out = self._run([hold], prev=prev, env={**env, "STUB_UPSERT_RC": "1"})
		self.assertIn(f"hold=8 {_sha(1)} label:ai:needs-human", self._record(h))
		h, out = self._run([hold], prev=self._record(h), env=env)
		self.assertIn("CALL upsert 8", out)
		self.assertFalse(log.exists() and log.read_text().strip(), "no second alert for the same reason")
		_h, out = self._run([{"pr": 8, "decision": "merge", "reason": "ready"}],
			prev=_mc_record(f"hold=8 {_sha(1)} label:ai:needs-human"))
		self.assertIn("CALL replace 55", out)

	def test_interrupted_pass_retries_new_hold_comment(self) -> None:
		# The tick claim records no hold= line for a hold entered this tick, so
		# a pass that dies before its comment lands posts it on the next tick.
		hold = {"pr": 8, "decision": "hold", "reason": "label:ai:needs-human"}
		h, out = self._run([hold], env={"STUB_UPSERT_EXIT": "1"})
		self.assertNotIn("CALL upsert", out)
		self.assertNotIn("hold=8", self._record(h))
		h, out = self._run([hold], prev=self._record(h))
		self.assertIn("CALL upsert 8", out)
		self.assertIn(f"hold=8 {_sha(8)} label:ai:needs-human", self._record(h))

	def test_live_copy_unverified_hold_is_info(self) -> None:
		res = subprocess.run(["bash", "-c", f"source {str(ACT)!r}\n_mc_act_who live_copy:unverified; echo; _mc_act_who live_copy"],
			capture_output=True, text=True, timeout=60)
		lines = res.stdout.splitlines()
		self.assertTrue(lines[0].startswith("INFO\tautomation"), lines)
		self.assertTrue(lines[1].startswith("WARNING\ta maintainer"), lines)

	def test_new_head_refreshes_comment_without_second_alert(self) -> None:
		tmp = Path(_Harness({}).dir)
		helper, log = self._tg(tmp)
		env = {"MERGE_TRAIN_TG_HELPERS": str(helper), "TGLOG": str(log), "TG_BOT_SECRET": "x", "TG_CHAT_ID": "1"}
		prev = _mc_record(f"hold=8 {_sha(1)} label:ai:needs-human")
		h, out = self._run([{"pr": 8, "decision": "hold", "reason": "label:ai:needs-human"}], prev=prev, env=env)
		self.assertIn("CALL upsert 8", out)
		self.assertIn(f"- Head: `{_sha(8)}`", (h.dir / "tick" / "body.txt").read_text())
		self.assertFalse(log.exists() and log.read_text().strip(), "no second Telegram message for the same reason")

	def test_compose_cap_keeps_attempt_and_hold_lines(self) -> None:
		h = _Harness({})
		nxt = h.dir / "next.txt"
		nxt.write_text(_mc_record(*[_since(n) for n in range(1, 201)], tick=5))
		res = subprocess.run(["bash", "-c", f"set -euo pipefail\nsource {str(ACT)!r}\n"
			f"_mc_act_compose {str(nxt)!r} 'attempt=7 {_sha(7)} merge 1 -' 'hold=9 {_sha(9)} label:x'"],
			capture_output=True, text=True, timeout=60)
		lines = res.stdout.splitlines()
		self.assertEqual(len(lines), 200, res.stderr)
		self.assertEqual(lines[:3], ["merge-controller v1", "tick=5", "act=on"])
		self.assertEqual(lines.count("act=on"), 1)
		self.assertIn(f"attempt=7 {_sha(7)} merge 1 -", lines)
		self.assertIn(f"hold=9 {_sha(9)} label:x", lines)

	def test_untrusted_tokens_never_reach_actions(self) -> None:
		bad = {"pr": 8, "decision": "merge", "reason": "$(touch pwned)"}
		_h, out = self._run([bad])
		self.assertNotIn("CALL ", out)
		self.assertFalse((REPO_ROOT / "pwned").exists())


class OnTick(unittest.TestCase):
	"""The shipped release tick in mode `on`, end to end."""

	def setUp(self) -> None:
		self.t = tmc.ShadowTick(methodName="test_logs_one_decision_per_approved_pr")
		self.t.setUp()
		self.addCleanup(shutil.rmtree, self.t.dir, True)

	def test_on_tick_acts_once_and_records_the_attempt(self) -> None:
		state = self.t._state([tmc._pull(10)], {"pr_10": tmc._graphql_node(10, ci_final=False)})
		res, _calls = self.t._tick(state, env=ON)
		self.assertEqual(res.returncode, 0, res.stderr)
		self.assertIn("mode=on decision=dispatch_final_ci reason=missing", res.stdout)
		acts = [ln for ln in res.stdout.splitlines() if ln.startswith("MERGE_CONTROLLER_ACT ")]
		self.assertEqual(len(acts), 1, res.stdout)
		self.assertIn(f"pr=10 head={tmc._sha(10)} action=dispatch_final_ci", acts[0])
		state = self.t.fake_state
		record = state["commits"][state["refs"][MC_REF]]["message"]
		self.assertIn(f"attempt=10 {tmc._sha(10)} dispatch_final_ci 1 -", record)
		self.assertIn("act=on", record.splitlines())
		self.assertNotIn("reason=internal_error", res.stdout)

	def test_shadow_tick_never_acts(self) -> None:
		state = self.t._state([tmc._pull(10)], {"pr_10": tmc._graphql_node(10, ci_final=False)})
		res, _calls = self.t._tick(state, env=SHADOW)
		self.assertNotIn("MERGE_CONTROLLER_ACT", res.stdout)
		self.assertNotIn("dispatched", self.t.fake_state)
		state = self.t.fake_state
		self.assertNotIn("act=on", state["commits"][state["refs"][MC_REF]]["message"].splitlines())


# ---------------------------------------------------------------- stand-down

class StandDown(unittest.TestCase):
	def _assert_modes(self, run, actor: str, pr: int, shadow_check=None) -> None:
		h, out = run(ON)
		self.assertIn(f"MERGE_CONTROLLER_STANDDOWN actor={actor} pr={pr}", out)
		self.assertEqual(_writes(h), [], out)
		h, out = run(SHADOW)
		self.assertNotIn("MERGE_CONTROLLER_STANDDOWN", out)
		if shadow_check:
			shadow_check(h, out)

	def test_lease_wait_label(self) -> None:
		def run(env):
			h = _Harness({})
			flag = "true" if env is ON else ""
			res = h.lib(f"MERGE_CONTROLLER_OWNED_SKIP_WAIT_LABEL={flag} _merge_lease_label_wait 8")
			return h, res.stdout + res.stderr
		self._assert_modes(run, "lease_wait_label", 8, lambda h, _o: self.assertTrue(any("/labels" in c for c in _writes(h))))

	def test_lease_waiter_recovery(self) -> None:
		def run(env):
			h = _Harness(_seed_mc({}, _mc_record(_since(8))))
			res = h.lib(f"_merge_lease_waiter_recovery 8 {_sha(8)} main ai/issue-8", env)
			return h, res.stdout + res.stderr
		self._assert_modes(run, "lease_waiter_recovery", 8,
			lambda h, _o: self.assertTrue(any("/statuses" in c for c in _calls(h))))

	def test_lease_deadlock_kick(self) -> None:
		pr_json = json.dumps({"labels": [{"name": WAIT}], "head": {"repo": {"full_name": "owner/repo"}}})

		def run(env):
			h = _Harness(_seed_mc({}, _mc_record(_since(8))))
			res = h.lib(f"_merge_lease_deadlock_kick 8 {_sha(8)} main ai/issue-8 base_not_fresh '{pr_json}'",
				{**env, "REVIEW_FINAL_CI_WORKFLOW": "ci.yml"})
			return h, res.stdout + res.stderr
		self._assert_modes(run, "lease_deadlock_kick", 8, lambda h, _o: self.assertTrue(any("/statuses" in c for c in _calls(h))))

	def _lease_tick(self, env: dict, multi: bool) -> tuple[_Harness, str]:
		st = rg._free([dict(_pull(5), mergeable=True, mergeable_state="clean")], [5])
		_gates_ok(st, 5)
		rg._ci_final(st, 5, "success")
		_seed_mc(st, _mc_record(_since(5)))
		h = _Harness(st)
		res = h.train_fn('_mt_merge_lease_tick "${PRS_JSONL}" ""',
			{"PRS_JSONL": _p2_jsonl(st["pulls"], st["labels"]), **env, "MERGE_LEASE_MAX_HOLDERS": "2" if multi else "1"})
		return h, res.stdout + res.stderr

	def test_lease_tick(self) -> None:
		self._assert_modes(lambda env: self._lease_tick(env, False), "lease_tick", 5)

	def test_lease_tick_multi(self) -> None:
		self._assert_modes(lambda env: self._lease_tick(env, True), "lease_tick_multi", 5)

	def test_lease_holder_redispatch(self) -> None:
		def run(env):
			h = _Harness(_seed_mc({}, _mc_record(_since(5))))
			body = ('_mt_lease_pr_runs_active() { return 1; }\n'
				'_merge_lease_holder_paths() { echo a.py; }\n'
				'_merge_lease_write_holders() { echo "CALL write $1"; return 0; }\n'
				'_mt_dispatch_review() { echo "CALL dispatch $1 $2"; return 0; }\n'
				'_MT_LEASE_RUNS_STATE=read\nMERGE_LEASE_REDISPATCHED=""\n'
				f'_mt_merge_lease_holder_redispatch main "5 {_sha(5)}" " 5 " " " "5 {_sha(5)} ai/issue-5" "" " "; echo RC=$?')
			res = h.train_fn(body, env)
			return h, res.stdout + res.stderr
		self._assert_modes(run, "lease_tick", 5, lambda _h, out: self.assertIn("CALL dispatch 5 ai/issue-5", out))
		_h, out = run(ON)
		self.assertNotIn("CALL ", out)
		self.assertIn("RC=0", out)

	def test_final_ci_merge_resume(self) -> None:
		def run(env):
			pull = _pull(8)
			st = _seed_mc({"pulls": [pull], "labels": {"8": ["ai:final-ci-merge-pending"]}}, _mc_record(_since(8)))
			h = _Harness(st)
			res = h.train_fn('_mt_final_ci_merge_resume "${PRS_JSONL}" ""', {"PRS_JSONL": _p2_jsonl([pull], st["labels"]), **env})
			return h, res.stdout + res.stderr
		self._assert_modes(run, "final_ci_merge_resume", 8)

	def _sweep(self, env: dict) -> tuple[_Harness, str]:
		st = _seed_mc({"wf_runs_list": []}, _mc_record(_since(8)))
		h = _Harness(st)
		snap = h.dir / "snap.json"
		snap.write_text(json.dumps([{"number": 8, "head_ref": "ai/issue-8", "head_sha": _sha(8), "head_repo": "owner/repo",
			"base_ref": "main", "head_gate_state": "success"}]))
		res = subprocess.run(["bash", str(SWEEP)], env={**h.env, **env, "REVIEW_FINAL_CI_WORKFLOW": "ci.yml", "REPOSITORY": "owner/repo",
			"FINAL_CI_SWEEP_PR_SNAPSHOT": str(snap), "DRY_RUN": "true", "PIPELINE_LOOP_VITALS_ENABLED": "false"},
			capture_output=True, text=True, timeout=120)
		return h, res.stdout + res.stderr

	def test_final_ci_sweep(self) -> None:
		self._assert_modes(self._sweep, "final_ci_sweep", 8,
			lambda _h, out: self.assertIn("REVIEW_FINAL_CI pr=8 head=" + _sha(8) + " outcome=dry_run", out))
		_h, out = self._sweep(ON)
		self.assertIn("checked=0", out)

	def test_final_ci_sweep_base_sync(self) -> None:
		def run(env):
			h = _Harness(_seed_mc({}, _mc_record(_since(8))))
			snap = h.dir / "snap.json"
			snap.write_text(json.dumps([{"number": 8, "head_sha": _sha(8), "head_repo": "owner/repo", "base_ref": "main"}]))
			active = h.dir / "active.txt"
			active.write_text("complete\n")
			res = h.lib(f'source {str(SWEEP)!r}\nreview_final_ci_sweep_base_sync 8 {_sha(8)} ai/issue-8 2020-01-01T00:00:00Z; echo RC=$?',
				{**env, "FINAL_CI_SWEEP_PR_SNAPSHOT": str(snap), "FINAL_CI_SWEEP_ACTIVE_REVIEW_RUNS": str(active), "REPOSITORY": "owner/repo"})
			return h, res.stdout + res.stderr
		self._assert_modes(run, "final_ci_sweep_base_sync", 8, lambda _h, out: self.assertNotIn("RC=2", out))

	def test_sweep_dispatch_row(self) -> None:
		row = json.dumps({"number": 8, "head_sha": _sha(8), "head_repo": "owner/repo", "base_ref": "main", "head_gate_state": "success"})

		def run(env, r=row):
			h = _Harness(_seed_mc({}, _mc_record(_since(8))))
			res = subprocess.run(["bash", "-c", f"source {str(ACT)!r}\nmc_standdown_row '{r}' sweep_dispatch; echo RC=$?"],
				env={**h.env, **env}, capture_output=True, text=True, timeout=120)
			return h, res.stdout + res.stderr
		self._assert_modes(run, "sweep_dispatch", 8, lambda h, out: (self.assertIn("RC=1", out), self.assertEqual(_calls(h), [])))
		_h, out = run(ON, row.replace('"success"', '"pending"'))
		self.assertIn("RC=1", out)

	def test_final_ci_failed(self) -> None:
		for actor in ("final_ci_failed_review", "final_ci_failed_full_suite"):
			def run(env, a=actor):
				h = _Harness(_seed_mc({}, _mc_record(_since(8))))
				res = subprocess.run(["bash", "-c", f"source {str(FAILED)!r}\nreview_final_ci_failed_mc_owned {a} main owner/repo; echo RC=$?"],
					env={**h.env, **env, "REPOSITORY": "owner/repo", "PR_NUMBER": "8", "PR_HEAD_SHA": _sha(8)},
					capture_output=True, text=True, timeout=120)
				return h, res.stdout + res.stderr
			with self.subTest(actor=actor):
				self._assert_modes(run, actor, 8, lambda h, out: (self.assertIn("RC=1", out), self.assertEqual(_calls(h), [])))
		text = FAILED.read_text()
		self.assertLess(text.index("marker_posted=true"), text.index("review_final_ci_failed_mc_owned final_ci_failed_review"))

	def test_standalone_merge(self) -> None:
		text = POLL.read_text()
		fn = re.search(r"^_standalone_attempt_merge_required_checks\(\)\n\{\n.*?^\}\n", text, re.S | re.M).group(0)

		def run(env):
			h = _Harness(_seed_mc({}, _mc_record(_since(8))))
			body = (f"_pr_base_fresh_for_merge() {{ echo CALL fresh; return 1; }}\n{fn}\n"
				f"_standalone_attempt_merge_required_checks 1 8 open true {_sha(8)} main ai/issue-8; echo RC=$? WHY=$STALL_MERGE_REFUSAL_REASON")
			res = h.lib(body, env)
			return h, res.stdout + res.stderr
		self._assert_modes(run, "standalone_merge", 8, lambda _h, out: self.assertIn("CALL fresh", out))
		_h, out = run(ON)
		self.assertIn("WHY=merge_controller_owned", out)
		self.assertNotIn("CALL fresh", out)

	def test_stall_judge_contract(self) -> None:
		text = POLL.read_text()
		hold = text.index('STALL_RECOVERY_EFFECTIVE_ACTION="run_stall_judge_skipped_pr_ai_hold"')
		block = text[hold:text.index('local workflows_json', hold)]
		self.assertIn("_mc_owns_enabled", block)
		self.assertIn('[ "${_MC_OWNS_HOLD:-}" != "true" ]', block)
		self.assertIn('echo "MERGE_CONTROLLER_STANDDOWN actor=stall_judge pr=${target_pr}"', block)
		self.assertIn('STALL_RECOVERY_SHOULD_INCREMENT="false"', block)
		self.assertIn('STALL_RECOVERY_EFFECTIVE_ACTION="run_stall_judge_skipped_merge_controller"', block)

	def _stall_judge(self, env: dict, decision: str = "merge", reason: str = "ready") -> tuple[_Harness, str]:
		# Runs the shipped invoke_stall_judge up to the point where the judge
		# would start (cut before `local workflows_json`), with the poller's
		# own _jq_field and stubs for the picks it makes from earlier reads.
		text = POLL.read_text()
		jq_field = re.search(r"^_jq_field\(\)\n\{\n.*?^\}\n", text, re.S | re.M).group(0)
		start = text.index("invoke_stall_judge() {\n")
		fn = text[start:text.index("  local workflows_json\n", start)] + '  echo "REACHED_JUDGE pr=${target_pr}"\n  return 0\n}\n'
		pr_json = json.dumps({"number": 8, "state": "open", "merged": False, "mergeable": True,
			"head": {"sha": _sha(8), "ref": "ai/issue-8", "repo": {"full_name": "owner/repo"}}, "base": {"ref": "main"}})
		h = _Harness(_seed_mc({}, _mc_record(_since(8, decision, reason))))
		body = ("recovery_action_for_phase() { echo run_stall_judge; }\n"
			"_stall_pr_ai_hold_reason() { echo ''; }\n"
			"_stall_judge_pick_linked_pr() { STALL_JUDGE_PICKED_PR=8; STALL_JUDGE_PICKED_SOURCE=implementation; "
			f"STALL_JUDGE_PICKED_CANDIDATES='[]'; STALL_JUDGE_PICKED_PR_JSON='{pr_json}'; }}\n"
			f"{jq_field}{fn}STATE_FILE=''\n"
			"invoke_stall_judge 7 implementing 1 300; "
			"echo RC=$? ACTION=${STALL_RECOVERY_EFFECTIVE_ACTION:-} INC=${STALL_RECOVERY_SHOULD_INCREMENT:-}")
		res = h.lib(body, env)
		return h, res.stdout + res.stderr

	def test_stall_judge(self) -> None:
		self._assert_modes(self._stall_judge, "stall_judge", 8,
			lambda _h, out: self.assertIn("REACHED_JUDGE pr=8", out))
		_h, out = self._stall_judge(ON)
		self.assertIn("RC=1 ACTION=run_stall_judge_skipped_merge_controller INC=false", out)
		self.assertNotIn("REACHED_JUDGE", out)
		# An owned PR on hold still reaches the judge.
		_h, out = self._stall_judge(ON, "hold", "label:ai:needs-human")
		self.assertNotIn("MERGE_CONTROLLER_STANDDOWN", out)
		self.assertIn("REACHED_JUDGE pr=8", out)

	def test_stall_callers_skip_owned_without_counting(self) -> None:
		# Issue #12389: both stall-merge callers treat merge_controller_owned as
		# a skip (no increment, no refusal notice, no took_action) ahead of
		# their generic refusal branch.
		text = POLL.read_text()
		for anchor, generic in (
			('elif [ "${STALL_MERGE_REFUSAL_REASON:-}" = "merge_controller_owned" ]; then',
				'_osm_reason="$(printf \'%s\' "${STALL_MERGE_REFUSAL_REASON:-unknown}"'),
			('elif [ "${merge_required_checks_on}" = "true" ] && [ "${STALL_MERGE_REFUSAL_REASON:-}" = "merge_controller_owned" ]; then',
				'elif [ "${merge_required_checks_on}" = "true" ] && [ -n "${STALL_MERGE_REFUSAL_REASON:-}" ]; then'),
		):
			with self.subTest(anchor=anchor):
				self.assertEqual(text.count(anchor), 1)
				start = text.index(anchor)
				end = text.index("elif", start + len(anchor))
				block = text[start:end]
				self.assertLess(start, text.index(generic, start))
				self.assertIn('STALL_RECOVERY_EFFECTIVE_ACTION="attempt_merge_skipped_merge_controller_owned"', block)
				self.assertNotIn("STALL_RECOVERY_SHOULD_INCREMENT", block)
				self.assertNotIn("took_action", block)
				self.assertNotIn("tg_notify", block)

	def test_every_site_is_gated_on_mode(self) -> None:
		# Off and shadow make no _mc_owns call at any merge-train site.
		train = TRAIN.read_text()
		for actor in ("lease_tick", "lease_tick_multi", "final_ci_merge_resume"):
			with self.subTest(actor=actor):
				idx = train.index(f"MERGE_CONTROLLER_STANDDOWN actor={actor} ")
				self.assertIn("_mc_owns_enabled", train[idx - 600:idx])

	def test_sweep_yaml_keeps_logic_in_script(self) -> None:
		text = (REPO_ROOT / ".github" / "workflows" / "review_autofix_sweep.yml").read_text()
		self.assertIn("source .ci-rerun-support/scripts/merge_controller_act.sh", text)
		guard = 'if type mc_standdown_row >/dev/null 2>&1 && mc_standdown_row "${row}" sweep_dispatch; then'
		self.assertEqual(text.count(guard), 1)
		self.assertLess(text.index(guard), text.index("if gh workflow run internal-review.yml"))


if __name__ == "__main__":
	unittest.main()
