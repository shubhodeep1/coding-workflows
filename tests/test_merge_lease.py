#!/usr/bin/env python3
"""Merge lease and final-CI merge resume (scripts/pr_checks_lib.sh,
scripts/review_merge_train.sh; follow-up to #9642, answers Q1-Q5: A).

On 2026-11-17 approved PRs into `main` had been updated from `main` up to six
times without merging (#9367, #9368): every update head needed a CI run that
took 1.5-2.5 hours on the congested runner pool, and `main` moved again before
it finished. Integration children (#9603, #9597, #9545) sat with green final
CI because the merge step's 45-minute checks wait had timed out first and
nothing merged them afterwards.

These tests drive the shipped scripts through a stateful fake `gh`
(tests/merge_lease_fake_gh.py) that models refs with a fast-forward-only
PATCH, so the lease's compare-and-swap is exercised for real.
"""

from __future__ import annotations

import calendar
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LIB = REPO_ROOT / "scripts" / "pr_checks_lib.sh"
TRAIN = REPO_ROOT / "scripts" / "review_merge_train.sh"
FAKE = Path(__file__).resolve().parent / "merge_lease_fake_gh.py"
SWEEP = REPO_ROOT / ".github" / "workflows" / "review_autofix_sweep.yml"
POLL = REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml"
CLOSE = REPO_ROOT / ".github" / "workflows" / "cancel_on_pr_close.yml"
REVIEW = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"

HEAD = "a" * 40
REF = "refs/merge-lease/main"


def _pull(num: int, base: str = "main", head_ref: str | None = None, sha: str | None = None) -> dict:
	return {"number": num, "draft": False, "state": "open", "base": {"ref": base},
		"head": {"ref": head_ref or f"ai/issue-{num}", "sha": sha or f"{num:040d}", "repo": {"full_name": "owner/repo"}},
		"created_at": "2026-11-17T00:00:00Z"}


def _record(pr: int, *, state: str = "held", expires: int | None = None, paths: str = "shared.py",
		acquired: int | None = None, updated: int | None = None, skips: list[str] | None = None) -> str:
	if expires is None:
		expires = int(time.time()) + 3600
	acquired_line = "" if acquired is None else f"acquired={acquired}\n"
	skip_lines = "".join(f"skip={s}\n" for s in (skips or []))
	return (f"merge-lease v1\nstate={state}\nbase=main\npr={pr}\nhead={'b' * 40}\n"
		f"expires={expires}\n{acquired_line}updated={int(time.time()) if updated is None else updated}\n{skip_lines}paths:\n{paths}")


def _head_gate(st: dict, sha: str, state: str = "success", login: str = "pipeline-bot") -> None:
	"""Seed the newest ai-review/head-gate status on <sha> (merge-lease Phase 2:
	a waiter is granted only with a pipeline-posted success)."""
	st.setdefault("statuses", {}).setdefault(sha, []).insert(0,
		{"context": "ai-review/head-gate", "state": state, "creator": {"login": login}})


def _gates_ok(st: dict, *nums: int) -> None:
	for num in nums:
		_head_gate(st, f"{num:040d}")


def _seed_lease(state: dict, record: str, sha: str = "c" * 40) -> None:
	state.setdefault("commits", {})[sha] = {"message": record, "tree": "f" * 40, "parents": []}
	state.setdefault("refs", {})[REF] = sha


class _Harness:
	def __init__(self, state: dict) -> None:
		if shutil.which("jq") is None:
			raise unittest.SkipTest("jq binary not available in test environment")
		self.dir = Path(tempfile.mkdtemp(prefix="merge_lease_"))
		self.state_path = self.dir / "state.json"
		self.log_path = self.dir / "gh.log"
		self.state_path.write_text(json.dumps(state))
		self.log_path.write_text("")
		bindir = self.dir / "bin"
		bindir.mkdir()
		gh = bindir / "gh"
		gh.write_text(f"#!/usr/bin/env bash\nexec python3 {str(FAKE)!r} \"$@\"\n")
		gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
		self.env = {
			"PATH": f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
			"PYTHONDONTWRITEBYTECODE": "1",
			"FAKE_GH_STATE": str(self.state_path),
			"FAKE_GH_LOG": str(self.log_path),
			"PR_CHECKS_REPOSITORY": "owner/repo",
			"GITHUB_REPOSITORY": "owner/repo",
			"MERGE_BASE_SYNC_HEAD_POLL_ATTEMPTS": "1",
			"MERGE_BASE_SYNC_HEAD_POLL_SECONDS": "1",
			"GH_RETRY_MAX_ATTEMPTS": "1",
			"TMPDIR": str(self.dir),
			# Issue #10046 raised the shipped defaults to 480 / 180. The lease
			# tests were timed against 240 / 60 (OLD = now - 3h would sit exactly
			# on the new idle edge), so pin those values here instead of relying
			# on the default; a test's own env still overrides them.
			"MERGE_LEASE_TTL_MINUTES": "240",
			"MERGE_LEASE_IDLE_MINUTES": "60",
			# Issue #10124 raised the shipped MERGE_LEASE_MAX_HOLDERS default to
			# 2. The single-holder tests were written against 1 (still the
			# documented rollback), so pin it here instead of relying on the
			# default; a test's own env still overrides it, and the tests of the
			# unset default delete the key.
			"MERGE_LEASE_MAX_HOLDERS": "1",
		}

	def lib(self, body: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
		preamble = f"""
set -uo pipefail
gh_retry() {{ "$@"; }}
_safe_gh_jq() {{ local t; t="$(mktemp)"; if gh api "$@" > "$t"; then cat "$t"; rm -f "$t"; return 0; fi; rm -f "$t"; return 1; }}
source {str(LIB)!r}
"""
		env = dict(self.env)
		env.update(extra_env or {})
		return subprocess.run(["bash", "-c", preamble + body], env=env, capture_output=True, text=True, timeout=120)

	def train_fn(self, body: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
		"""Source review_merge_train.sh without its subcommand dispatch, then run body."""
		script = TRAIN.read_text()
		cut = script.index('case "${MT_SUBCOMMAND}" in\n\tgate) _mt_gate ;;')
		lib_path = self.dir / "train_lib.sh"
		lib_path.write_text(script[:cut])
		env = dict(self.env)
		env["SUPPORT_SCRIPTS_DIR"] = str(REPO_ROOT / "scripts")
		env.update(extra_env or {})
		return subprocess.run(["bash", "-c", f"source {str(lib_path)!r}\nset +e\n{body}"], env=env,
			capture_output=True, text=True, timeout=120)

	@property
	def state(self) -> dict:
		return json.loads(self.state_path.read_text())

	@property
	def calls(self) -> list[str]:
		return self.log_path.read_text().splitlines()

	def record(self) -> str:
		st = self.state
		return st["commits"][st["refs"][REF]]["message"]


def _gate(h: _Harness, pr: int, mode: str, extra_env: dict[str, str] | None = None) -> tuple[int, str]:
	res = h.lib(f'_merge_lease_gate {pr} main {HEAD} {mode}; rc=$?; echo "rc=$rc outcome=$MERGE_LEASE_OUTCOME reason=$MERGE_LEASE_REASON blocker=$MERGE_LEASE_BLOCKER"', extra_env)
	assert res.returncode == 0, res.stderr
	line = [ln for ln in res.stdout.splitlines() if ln.startswith("rc=")][-1]
	return int(line.split()[0][3:]), res.stdout + res.stderr


class LeaseGate(unittest.TestCase):
	def test_first_update_creates_the_lease_ref_with_the_holders_paths(self) -> None:
		h = _Harness({"pulls": [_pull(7)], "files": {"7": ["scripts/a.sh", "tests/test_a.py"]}})
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=acquired", out)
		rec = h.record()
		self.assertIn("state=held", rec)
		self.assertIn("pr=7", rec)
		self.assertIn(f"head={HEAD}", rec)
		self.assertTrue(rec.endswith("paths:\nscripts/a.sh\ntests/test_a.py"), rec)
		self.assertTrue(any("-X POST repos/owner/repo/git/refs" in c and f"ref={REF}" in c for c in h.calls))

	def test_update_waits_while_another_pr_holds_the_lease(self) -> None:
		st = {"pulls": [_pull(7), _pull(8)]}
		_seed_lease(st, _record(8))
		h = _Harness(st)
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=wait reason=held blocker=8", out)
		self.assertIn("ai:merge-lease-wait", h.state["labels"]["7"])
		self.assertEqual(h.state["refs"][REF], "c" * 40, "a waiter never writes the lease")

	def test_holder_renews_its_own_lease(self) -> None:
		st = {"pulls": [_pull(8)], "files": {"8": ["shared.py"]}}
		_seed_lease(st, _record(8, expires=int(time.time()) + 60))
		h = _Harness(st)
		rc, out = _gate(h, 8, "update")
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=renewed", out)
		expires = int(re.search(r"^expires=(\d+)$", h.record(), re.M).group(1))
		self.assertGreater(expires, int(time.time()) + 3600, "renewal extends to a full TTL (240 min, pinned in the harness)")
		self.assertEqual(h.state["commits"][h.state["refs"][REF]]["parents"], ["c" * 40])

	def test_holder_past_the_max_hold_stops_renewing(self) -> None:
		st = {"pulls": [_pull(8)], "files": {"8": ["shared.py"]}}
		rec = _record(8, expires=int(time.time()) + 60).replace("\nupdated=", f"\nacquired={int(time.time()) - 13 * 3600}\nupdated=")
		_seed_lease(st, rec)
		h = _Harness(st)
		rc, out = _gate(h, 8, "update")
		self.assertEqual(rc, 0, out)
		self.assertIn("reason=max_hold_reached", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40, "no renewal write")

	def test_renewal_keeps_the_first_acquisition_time(self) -> None:
		st = {"pulls": [_pull(8)], "files": {"8": ["shared.py"]}}
		first = int(time.time()) - 3600
		_seed_lease(st, _record(8).replace("\nupdated=", f"\nacquired={first}\nupdated="))
		h = _Harness(st)
		rc, out = _gate(h, 8, "update")
		self.assertEqual(rc, 0, out)
		self.assertIn(f"acquired={first}", h.record())

	def test_expired_lease_is_taken_over(self) -> None:
		st = {"pulls": [_pull(7), _pull(8)], "files": {"7": ["x.py"]}}
		_seed_lease(st, _record(8, expires=int(time.time()) - 5))
		h = _Harness(st)
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=acquired", out)
		self.assertIn("pr=7", h.record())

	def test_free_lease_goes_to_the_first_waiter_not_a_newcomer(self) -> None:
		st = {"pulls": [_pull(5), _pull(7)], "labels": {"5": ["ai:merge-lease-wait"]}}
		_seed_lease(st, _record(3, state="released", paths=""))
		h = _Harness(st)
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=queued_behind blocker=5", out)

	def test_priority_label_orders_before_a_lower_number(self) -> None:
		st = {"pulls": [_pull(5), _pull(9)], "labels": {"5": ["ai:merge-lease-wait"], "9": ["ai:merge-lease-wait", "ai:security"]}}
		_seed_lease(st, _record(3, state="released", paths=""))
		h = _Harness(st)
		rc, out = _gate(h, 5, "update")
		self.assertEqual(rc, 1, out)
		self.assertIn("blocker=9", out)

	def test_waiter_that_acquires_loses_its_wait_label(self) -> None:
		st = {"pulls": [_pull(5)], "labels": {"5": ["ai:merge-lease-wait"]}, "files": {"5": ["a"]}}
		_seed_lease(st, _record(3, state="released", paths=""))
		h = _Harness(st)
		rc, out = _gate(h, 5, "update")
		self.assertEqual(rc, 0, out)
		self.assertNotIn("ai:merge-lease-wait", h.state["labels"]["5"])

	def test_lost_compare_and_swap_re_decides_on_the_winning_record(self) -> None:
		"""Two runs read the same free record; the peer's PATCH lands first."""
		st = {"pulls": [_pull(7), _pull(8)], "files": {"7": ["a"]}}
		_seed_lease(st, _record(3, state="released", paths=""))
		winner = "d" * 40
		st["commits"][winner] = {"message": _record(8), "tree": "f" * 40, "parents": ["c" * 40]}
		st["move_ref_on_patch"] = {REF: winner}
		h = _Harness(st)
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=retry reason=lost_race", out)
		self.assertIn("reason=held blocker=8", out)
		self.assertEqual(h.state["refs"][REF], winner, "the fast-forward-only PATCH refused the loser")

	def test_merge_waits_only_when_it_shares_a_path_with_the_holder(self) -> None:
		st = {"pulls": [_pull(7), _pull(8)], "files": {"7": ["shared.py", "own.py"]}}
		_seed_lease(st, _record(8, paths="shared.py\nother.py"))
		h = _Harness(st)
		rc, out = _gate(h, 7, "merge")
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=holder_shares_paths blocker=8", out)
		st2 = {"pulls": [_pull(7), _pull(8)], "files": {"7": ["own.py"]}}
		_seed_lease(st2, _record(8, paths="shared.py"))
		h2 = _Harness(st2)
		rc2, out2 = _gate(h2, 7, "merge")
		self.assertEqual(rc2, 0, out2)
		self.assertIn("outcome=no_overlap", out2)

	def test_star_paths_block_every_merge(self) -> None:
		st = {"pulls": [_pull(7), _pull(8)], "files": {"7": ["own.py"]}}
		_seed_lease(st, _record(8, paths="*"))
		h = _Harness(st)
		rc, _ = _gate(h, 7, "merge")
		self.assertEqual(rc, 1)

	def test_unreadable_lease_fails_open(self) -> None:
		h = _Harness({"fail": ["git/matching-refs"]})
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=unavailable reason=read_failed", out)

	def test_unwritable_lease_fails_open(self) -> None:
		h = _Harness({"pulls": [_pull(7)], "fail": ["git/refs"]})
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 0, out)
		self.assertIn("reason=write_failed", out)

	def test_disabled_lease_makes_no_call(self) -> None:
		h = _Harness({})
		rc, out = _gate(h, 7, "update", {"MERGE_LEASE_ENABLED": "false"})
		self.assertEqual(rc, 0)
		self.assertIn("outcome=disabled", out)
		self.assertEqual(h.calls, [])


class FreshnessIntegration(unittest.TestCase):
	def _compare(self, files: list[str]) -> dict:
		return {"ahead_by": 2, "files": [{"filename": f} for f in files], "commits": [{"sha": "e" * 40}, {"sha": "9" * 40}]}

	def test_overlap_without_the_lease_does_not_update_the_branch(self) -> None:
		"""The #9367 shape: main moved under ci.yml, another PR holds the lease."""
		st = {"pulls": [_pull(7), _pull(8)], "files": {"7": [".github/workflows/ci.yml"]},
			"compare": self._compare([".github/workflows/ci.yml"])}
		_seed_lease(st, _record(8))
		h = _Harness(st)
		res = h.lib(f'_pr_base_fresh_for_merge 7 {HEAD} main; echo "rc=$? outcome=$PR_BASE_FRESHNESS_OUTCOME"')
		self.assertIn("rc=1 outcome=lease_wait", res.stdout, res.stdout + res.stderr)
		self.assertNotIn("updated", h.state, "no update-branch call for a waiter")

	def test_overlap_with_the_lease_updates_the_branch(self) -> None:
		st = {"pulls": [_pull(7)], "files": {"7": [".github/workflows/ci.yml"]},
			"compare": self._compare([".github/workflows/ci.yml"])}
		h = _Harness(st)
		res = h.lib(f'_pr_base_fresh_for_merge 7 {HEAD} main; echo "rc=$?"')
		self.assertIn("rc=1", res.stdout)
		self.assertEqual(h.state.get("updated"), ["7"], res.stdout + res.stderr)
		self.assertIn("pr=7", h.record())
		# The PR files were read once, by the freshness check; the lease reused them.
		self.assertEqual(sum("/pulls/7/files" in c for c in h.calls), 1, h.calls)

	def test_clean_merge_sharing_the_holders_file_waits(self) -> None:
		st = {"pulls": [_pull(7), _pull(8)], "files": {"7": ["shared.py"]}, "compare": self._compare(["unrelated.md"])}
		_seed_lease(st, _record(8, paths="shared.py"))
		h = _Harness(st)
		res = h.lib(f'_pr_base_fresh_for_merge 7 {HEAD} main; echo "rc=$? outcome=$PR_BASE_FRESHNESS_OUTCOME"')
		self.assertIn("rc=1 outcome=lease_wait", res.stdout, res.stdout + res.stderr)
		self.assertIn("action=lease_wait", res.stdout)


class FinalCiPendingMark(unittest.TestCase):
	def test_mark_posts_a_pending_status_and_the_index_label(self) -> None:
		h = _Harness({})
		res = h.lib(f"_pr_final_ci_merge_pending_mark 7 {HEAD}")
		self.assertIn("outcome=marked", res.stdout, res.stderr)
		st = h.state
		self.assertEqual(st["statuses"][HEAD][0]["context"], "ai-review/final-ci-merge-pending")
		self.assertEqual(st["statuses"][HEAD][0]["state"], "pending")
		self.assertIn("ai:final-ci-merge-pending", st["labels"]["7"])

	def test_mark_can_be_switched_off(self) -> None:
		h = _Harness({})
		res = h.lib(f"_pr_final_ci_merge_pending_mark 7 {HEAD}", {"FINAL_CI_MERGE_RESUME_ENABLED": "false"})
		self.assertIn("outcome=disabled", res.stdout)
		self.assertEqual(h.calls, [])

	def test_two_argument_mark_is_unchanged(self) -> None:
		"""Issue #11511: the default reason keeps today's description and log line."""
		h = _Harness({})
		res = h.lib(f'_pr_final_ci_merge_pending_mark 7 {HEAD}; echo "OUT=$PR_FINAL_CI_MERGE_PENDING_OUTCOME"')
		self.assertIn(f"FINAL_CI_MERGE_PENDING pr=7 head={HEAD} outcome=marked reason=checks_wait_timeout\n", res.stdout)
		self.assertIn("OUT=marked", res.stdout)
		status_call = [c for c in h.calls if f"/statuses/{HEAD}" in c][0]
		self.assertIn("description=Approved; merges when this head's final CI run passes", status_call)
		self.assertNotIn("open_guard_unavailable", status_call)

	def test_open_guard_reason_changes_description_and_log(self) -> None:
		h = _Harness({})
		res = h.lib(f"_pr_final_ci_merge_pending_mark 7 {HEAD} open_guard_unavailable")
		self.assertIn(f"FINAL_CI_MERGE_PENDING pr=7 head={HEAD} outcome=marked reason=open_guard_unavailable", res.stdout)
		status_call = [c for c in h.calls if f"/statuses/{HEAD}" in c][0]
		self.assertIn("description=Merge open-guard read failed (open_guard_unavailable); the merge-train poll tick retries the merge", status_call)
		self.assertLess(len("Merge open-guard read failed (open_guard_unavailable); the merge-train poll tick retries the merge"), 140)
		self.assertEqual(h.state["statuses"][HEAD][0]["state"], "pending")
		self.assertIn("ai:final-ci-merge-pending", h.state["labels"]["7"])

	def test_cancelled_attempt_reason_changes_description_and_log(self) -> None:
		"""Issue #11721: a cancelled final-CI attempt marks with its own token."""
		desc = "Final CI attempt cancelled (ci_attempt_cancelled); merges when a rerun on this head passes"
		h = _Harness({})
		res = h.lib(f'_pr_final_ci_merge_pending_mark 7 {HEAD} ci_attempt_cancelled; echo "OUT=$PR_FINAL_CI_MERGE_PENDING_OUTCOME"')
		self.assertIn(f"FINAL_CI_MERGE_PENDING pr=7 head={HEAD} outcome=marked reason=ci_attempt_cancelled\n", res.stdout)
		self.assertIn("OUT=marked", res.stdout)
		status_call = [c for c in h.calls if f"/statuses/{HEAD}" in c][0]
		self.assertIn(f"description={desc}", status_call)
		self.assertLess(len(desc), 140)
		self.assertEqual(h.state["statuses"][HEAD][0]["state"], "pending")
		self.assertEqual(h.state["statuses"][HEAD][0]["context"], "ai-review/final-ci-merge-pending")
		self.assertIn("ai:final-ci-merge-pending", h.state["labels"]["7"])

	def test_unknown_reason_maps_to_checks_wait_timeout(self) -> None:
		h = _Harness({})
		res = h.lib(f"_pr_final_ci_merge_pending_mark 7 {HEAD} bogus")
		self.assertIn("outcome=marked reason=checks_wait_timeout", res.stdout)
		self.assertFalse([c for c in h.calls if "open_guard_unavailable" in c])

	def test_mark_outcome_output_on_failure_and_invalid_input(self) -> None:
		h = _Harness({"fail": ["/statuses/"]})
		res = h.lib(f'_pr_final_ci_merge_pending_mark 7 {HEAD} open_guard_unavailable; echo "OUT=$PR_FINAL_CI_MERGE_PENDING_OUTCOME"')
		self.assertIn("outcome=failed reason=status_post_failed", res.stdout)
		self.assertIn("OUT=failed", res.stdout)
		h2 = _Harness({})
		res2 = h2.lib('_pr_final_ci_merge_pending_mark 7 abc open_guard_unavailable; echo "OUT=$PR_FINAL_CI_MERGE_PENDING_OUTCOME"')
		self.assertIn("OUT=skipped", res2.stdout)
		self.assertEqual(h2.calls, [])

	def test_every_timeout_exit_of_the_wait_marks_only_with_a_real_budget(self) -> None:
		text = LIB.read_text()
		start = text.index("_pr_wait_for_required_checks()\n{")
		body = text[start:text.index("\n}\n", start)]
		timeouts = re.findall(r'echo "AUTOFIX_AUTO_MERGE_CHECKS ([^\n]*outcome=timeout[^\n]*)\n\t*([^\n]*)', body)
		# A failed final CI dispatch, or a head held back because its CI wiring
		# is behind the base (issue #9993), leaves no run to wait for, so those
		# exits must not mark.
		no_run = ("reason=final_ci_dispatch_failed", "reason=final_ci_wiring_behind")
		marking = [follow for line, follow in timeouts if not any(r in line for r in no_run)]
		unmarked = [follow for line, follow in timeouts if any(r in line for r in no_run)]
		self.assertEqual(len(unmarked), 2)
		self.assertEqual(len(marking), 3)
		for follow in unmarked:
			self.assertNotIn("_pr_final_ci_merge_pending_mark", follow)
		for follow in marking:
			self.assertEqual(follow.strip(), 'if [ "${max_minutes}" -gt 0 ]; then _pr_final_ci_merge_pending_mark "${pr_number}" "${head_sha}"; fi')


class ReleaseTick(unittest.TestCase):
	def _prs_jsonl(self, pulls: list[dict], labels: dict[str, list[str]]) -> str:
		return "\n".join(json.dumps({"number": p["number"], "head": p["head"]["ref"], "head_repo": p["head"]["repo"]["full_name"],
			"head_sha": p["head"]["sha"], "base": p["base"]["ref"], "draft": False,
			"labels": labels.get(str(p["number"]), [])}) for p in pulls)

	def test_closed_holder_is_released_and_the_first_waiter_granted(self) -> None:
		pulls = [_pull(5), _pull(6)]
		labels = {"5": ["ai:merge-lease-wait"], "6": ["ai:merge-lease-wait"]}
		st = {"pulls": pulls, "labels": labels, "files": {"5": ["shared.py"]}, "closed": [4]}
		_seed_lease(st, _record(4))  # PR 4 is not open any more
		_gates_ok(st, 5, 6)
		h = _Harness(st)
		res = h.train_fn('_mt_merge_lease_tick "${PRS_JSONL}" ""', {"PRS_JSONL": self._prs_jsonl(pulls, labels)})
		out = res.stdout + res.stderr
		self.assertIn("outcome=released reason=holder_closed", out)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", out)
		rec = h.record()
		self.assertIn("pr=5", rec)
		self.assertIn("state=held", rec)
		self.assertNotIn("ai:merge-lease-wait", h.state["labels"]["5"])
		self.assertIn("ai:merge-lease-wait", h.state["labels"]["6"])
		self.assertTrue(any("pr_number=5" in " ".join(d) for d in h.state.get("dispatched", [])))

	def test_holder_missing_from_a_stale_listing_but_open_keeps_the_lease(self) -> None:
		"""The open-PR list predates the lease read; a live read decides."""
		pulls = [_pull(5)]
		labels = {"5": ["ai:merge-lease-wait"]}
		st = {"pulls": pulls + [_pull(4)], "labels": labels}
		_seed_lease(st, _record(4))
		h = _Harness(st)
		res = h.train_fn('_mt_merge_lease_tick "${PRS_JSONL}" ""', {"PRS_JSONL": self._prs_jsonl(pulls, labels)})
		self.assertIn("outcome=held reason=holder_open", res.stdout, res.stderr)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_open_unexpired_holder_keeps_the_lease(self) -> None:
		pulls = [_pull(4), _pull(5)]
		labels = {"5": ["ai:merge-lease-wait"]}
		st = {"pulls": pulls, "labels": labels}
		_seed_lease(st, _record(4))
		h = _Harness(st)
		res = h.train_fn('_mt_merge_lease_tick "${PRS_JSONL}" ""', {"PRS_JSONL": self._prs_jsonl(pulls, labels)})
		self.assertIn("outcome=held reason=holder_open", res.stdout, res.stderr)
		self.assertEqual(h.state["refs"][REF], "c" * 40)
		self.assertNotIn("dispatched", h.state)

	def _resume(self, statuses: list[dict], checks_rc: int = 0, checks_outcome: str = "ok", fresh_rc: int = 0,
			ci_state: str = "success", extra_labels: list[str] | None = None, env: dict[str, str] | None = None,
			head_ref: str | None = None, head_repo: str | None = None, fail: list[str] | None = None,
			total: int = 1, ci_cancelled: str = "") -> _Harness:
		pulls = [_pull(7, head_ref=head_ref, sha=HEAD)]
		if head_repo is not None:
			pulls[0]["head"]["repo"]["full_name"] = head_repo
		labels = {"7": ["ai:final-ci-merge-pending"] + (extra_labels or [])}
		st = {"pulls": pulls, "labels": labels, "user": "pipeline-bot", "statuses": {HEAD: statuses},
			"graphql": {"data": {"repository": {"pullRequest": {"closingIssuesReferences": {"nodes": [{"number": 70}]}}}}}}
		if fail:
			st["fail"] = fail
		h = _Harness(st)
		stubs = (f"_pr_wait_for_required_checks() {{ PR_CHECKS_WAIT_OUTCOME={checks_outcome}; PR_CHECKS_LAST_CI_STATE={ci_state}; PR_CHECKS_LAST_TOTAL={total}; PR_CHECKS_WAIT_CI_CANCELLED={ci_cancelled}; echo \"WAIT_ARGS=$*\"; echo \"OPT_GATE=${{PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER:-unset}}\"; echo \"PROBE=${{PR_CHECKS_CI_CANCELLED_PROBE:-unset}}\"; return {checks_rc}; }}\n"
			f"_pr_base_fresh_for_merge() {{ PR_BASE_FRESHNESS_OUTCOME=lease_wait; return {fresh_rc}; }}\n")
		res = h.train_fn(stubs + '_mt_final_ci_merge_resume "${PRS_JSONL}" ""', {"PRS_JSONL": self._prs_jsonl(pulls, labels), **(env or {})})
		h.out = res.stdout + res.stderr  # type: ignore[attr-defined]
		return h

	MARK = {"context": "ai-review/final-ci-merge-pending", "state": "pending", "creator": {"login": "pipeline-bot"}}
	GATE = {"context": "ai-review/head-gate", "state": "success", "creator": {"login": "Pipeline-Bot"}}

	def test_green_final_ci_enables_head_bound_auto_merge(self) -> None:
		h = self._resume([self.MARK, self.GATE])
		self.assertIn("outcome=auto_merge_enabled", h.out)  # type: ignore[attr-defined]
		self.assertIn(f"WAIT_ARGS=7 {HEAD} main 0", h.out)  # type: ignore[attr-defined]
		merged = h.state["merged"][0]
		self.assertIn("--match-head-commit", merged)
		self.assertIn(HEAD, merged)
		self.assertIn("--squash", merged)
		self.assertNotIn("--merge", merged)
		self.assertIn("outcome=auto_merge_enabled reason=final_ci_green method=squash", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("ai:final-ci-merge-pending", h.state["labels"]["7"])
		self.assertIn("ai:ready-to-merge", h.state["labels"]["70"])
		self.assertEqual(h.state["statuses"][HEAD][0]["state"], "success")

	FORWARD_MERGE_HEAD = "auto/forward-merge-stable-44903621347-1"

	def test_forward_merge_head_resumes_with_a_merge_commit(self) -> None:
		"""#9891: a forward-merge fallback PR whose checks wait timed out gets a merge commit, never a squash."""
		h = self._resume([self.MARK, self.GATE], head_ref=self.FORWARD_MERGE_HEAD)
		self.assertIn("outcome=auto_merge_enabled reason=final_ci_green method=merge", h.out)  # type: ignore[attr-defined]
		merged = h.state["merged"][0]
		for flag in ("--merge", "--auto", "--match-head-commit", HEAD):
			self.assertIn(flag, merged)
		self.assertNotIn("--squash", merged)
		self.assertNotIn("--rebase", merged)
		self.assertNotIn("ai:final-ci-merge-pending", h.state["labels"]["7"])
		self.assertEqual(h.state["statuses"][HEAD][0]["state"], "success")

	def test_forward_merge_refused_warning_names_the_method(self) -> None:
		"""#9919: the auto_merge_refused warning ends with method=, as the log registry says."""
		h = self._resume([self.MARK, self.GATE], head_ref=self.FORWARD_MERGE_HEAD, fail=["pr merge"])
		self.assertIn("outcome=failed reason=auto_merge_refused method=merge", h.out)  # type: ignore[attr-defined]
		self.assertIn("ai:final-ci-merge-pending", h.state["labels"]["7"])
		self.assertEqual(h.state["statuses"][HEAD][0]["state"], "pending")

	def test_forward_merge_head_dropped_when_fallback_auto_merge_off(self) -> None:
		for value in ("false", "False", "0"):
			h = self._resume([self.MARK, self.GATE], head_ref=self.FORWARD_MERGE_HEAD,
				env={"FORWARD_MERGE_FALLBACK_AUTO_MERGE": value})
			self.assertIn("outcome=dropped reason=forward_merge_auto_merge_disabled", h.out)  # type: ignore[attr-defined]
			self.assertNotIn("merged", h.state)
			self.assertNotIn("ai:final-ci-merge-pending", h.state["labels"]["7"])
			self.assertFalse([c for c in h.calls if "/statuses" in c], value)
		# The switch never touches an ordinary head.
		h = self._resume([self.MARK, self.GATE], env={"FORWARD_MERGE_FALLBACK_AUTO_MERGE": "false"})
		self.assertIn("method=squash", h.out)  # type: ignore[attr-defined]

	def test_forward_merge_head_respects_hold_marker_and_checks(self) -> None:
		h = self._resume([self.MARK, self.GATE], head_ref=self.FORWARD_MERGE_HEAD, extra_labels=["ai:needs-human"])
		self.assertIn("reason=blocked_by_ai:needs-human", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)
		forged = dict(self.MARK, creator={"login": "someone-else"})
		h = self._resume([forged, self.GATE], head_ref=self.FORWARD_MERGE_HEAD)
		self.assertIn("reason=no_marker_on_head", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)
		h = self._resume([self.MARK, self.GATE], head_ref=self.FORWARD_MERGE_HEAD, checks_rc=1, checks_outcome="failed")
		self.assertIn("reason=required_checks_failed", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)
		h = self._resume([self.MARK, self.GATE], head_ref=self.FORWARD_MERGE_HEAD, checks_rc=1, checks_outcome="timeout")
		self.assertIn("outcome=waiting reason=required_checks_timeout", h.out)  # type: ignore[attr-defined]
		self.assertIn("ai:final-ci-merge-pending", h.state["labels"]["7"])
		self.assertNotIn("merged", h.state)
		h = self._resume([self.MARK, self.GATE], head_ref=self.FORWARD_MERGE_HEAD, env={"ENABLE_AUTO_MERGE": "false"})
		self.assertIn("reason=auto_merge_disabled", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)

	def test_integration_and_fork_heads_stay_not_eligible(self) -> None:
		for kwargs in ({"head_ref": "orchestrator/project-1"},
				{"head_ref": self.FORWARD_MERGE_HEAD, "head_repo": "attacker/repo"},
				{"head_repo": "attacker/repo"}):
			h = self._resume([self.MARK, self.GATE], **kwargs)  # type: ignore[arg-type]
			self.assertIn("outcome=dropped reason=not_eligible", h.out, kwargs)  # type: ignore[attr-defined]
			self.assertNotIn("merged", h.state)

	def test_marker_from_another_login_authorizes_nothing(self) -> None:
		forged = dict(self.MARK, creator={"login": "someone-else"})
		h = self._resume([forged, self.GATE])
		self.assertIn("reason=no_marker_on_head", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)

	def test_head_gate_not_green_keeps_waiting(self) -> None:
		h = self._resume([self.MARK, dict(self.GATE, state="pending")])
		self.assertIn("reason=head_gate_not_success", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)
		self.assertIn("ai:final-ci-merge-pending", h.state["labels"]["7"])

	def test_ci_still_running_keeps_waiting_and_failure_drops(self) -> None:
		h = self._resume([self.MARK, self.GATE], checks_rc=1, checks_outcome="timeout")
		self.assertIn("outcome=waiting reason=required_checks_timeout", h.out)  # type: ignore[attr-defined]
		self.assertIn("ai:final-ci-merge-pending", h.state["labels"]["7"])
		h2 = self._resume([self.MARK, self.GATE], checks_rc=1, checks_outcome="failed")
		self.assertIn("reason=required_checks_failed", h2.out)  # type: ignore[attr-defined]
		self.assertNotIn("ai:final-ci-merge-pending", h2.state["labels"]["7"])
		self.assertNotIn("merged", h2.state)

	def test_auto_merge_kill_switch_drops_the_label(self) -> None:
		h = self._resume([self.MARK, self.GATE], env={"ENABLE_AUTO_MERGE": "false"})
		self.assertIn("outcome=dropped reason=auto_merge_disabled", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)
		self.assertNotIn("ai:final-ci-merge-pending", h.state["labels"]["7"])

	def test_a_hold_label_added_after_the_mark_wins(self) -> None:
		for hold in ("ai:needs-human", "ai:review-blocked", "ai:merge-queued", "ai:security-pass-failed"):
			h = self._resume([self.MARK, self.GATE], extra_labels=[hold])
			self.assertIn(f"reason=blocked_by_{hold}", h.out)  # type: ignore[attr-defined]
			self.assertNotIn("merged", h.state)

	def test_no_named_ci_success_never_resumes(self) -> None:
		"""A base with no required CI check reads "no check-runs" as green; the tick does not."""
		h = self._resume([self.MARK, self.GATE], ci_state="absent")
		self.assertIn("reason=no_named_ci_success", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)

	def test_no_named_ci_configured_hands_back_to_review(self) -> None:
		"""A base with no named CI check (ci_state=disabled) never waits forever: the label is dropped."""
		h = self._resume([self.MARK, self.GATE], ci_state="disabled")
		self.assertIn("outcome=dropped reason=no_named_ci_configured", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("reason=no_named_ci_success", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)
		self.assertNotIn("ai:final-ci-merge-pending", h.state["labels"]["7"])

	def test_lease_or_freshness_defers_the_merge(self) -> None:
		h = self._resume([self.MARK, self.GATE], fresh_rc=1)
		self.assertIn("outcome=deferred reason=lease_wait", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)

	# Issue #11511: open-guard retry markers (a review merge path's live PR read
	# failed; fun-token-multi-chain PR 1086 sat green for 9 days).
	@staticmethod
	def _og_mark(age_s: int = 600) -> dict:
		return dict(ReleaseTick.MARK, created_at=_iso(age_s),
			description="Merge open-guard read failed (open_guard_unavailable); the merge-train poll tick retries the merge")

	def test_open_guard_marker_resumes_once_the_read_succeeds(self) -> None:
		h = self._resume([self._og_mark(), self.GATE])
		self.assertIn("outcome=auto_merge_enabled reason=open_guard_retry method=squash", h.out)  # type: ignore[attr-defined]
		merged = h.state["merged"][0]
		self.assertIn("--match-head-commit", merged)
		self.assertIn(HEAD, merged)
		self.assertNotIn("ai:final-ci-merge-pending", h.state["labels"]["7"])
		self.assertIn("ai:ready-to-merge", h.state["labels"]["70"])
		self.assertEqual(h.state["statuses"][HEAD][0]["state"], "success")
		# The live open guard ran at the tick (one PR read).
		self.assertTrue([c for c in h.calls if "pulls/7" in c], h.calls)

	def test_open_guard_marker_waits_while_the_pr_stays_unreadable(self) -> None:
		h = self._resume([self._og_mark(), self.GATE], fail=["pulls/7"])
		self.assertIn("outcome=waiting reason=pr_state_unavailable", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)
		self.assertIn("ai:final-ci-merge-pending", h.state["labels"]["7"])

	def test_open_guard_marker_on_a_moved_head_drops_without_merging(self) -> None:
		# The marker sits on the old head; the PR's current head has none.
		h = self._resume([self.GATE])
		self.assertIn("outcome=dropped reason=no_marker_on_head", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)
		self.assertNotIn("ai:final-ci-merge-pending", h.state["labels"]["7"])

	def test_expired_open_guard_marker_is_dropped(self) -> None:
		h = self._resume([self._og_mark(25 * 3600), self.GATE])
		self.assertIn("::warning::FINAL_CI_MERGE_RESUME pr=7", h.out)  # type: ignore[attr-defined]
		self.assertIn("outcome=dropped reason=open_guard_retry_expired", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)
		self.assertNotIn("ai:final-ci-merge-pending", h.state["labels"]["7"])
		self.assertNotIn("WAIT_ARGS", h.out)  # type: ignore[attr-defined]
		# A longer bound keeps it; an invalid bound falls back to 24 hours.
		h2 = self._resume([self._og_mark(25 * 3600), self.GATE], env={"MERGE_OPEN_GUARD_RETRY_MAX_HOURS": "48"})
		self.assertIn("outcome=auto_merge_enabled reason=open_guard_retry", h2.out)  # type: ignore[attr-defined]
		h3 = self._resume([self._og_mark(25 * 3600), self.GATE], env={"MERGE_OPEN_GUARD_RETRY_MAX_HOURS": "abc"})
		self.assertIn("reason=open_guard_retry_expired", h3.out)  # type: ignore[attr-defined]

	def test_unparseable_created_at_is_not_expired(self) -> None:
		mark = dict(self._og_mark(), created_at="not-a-time")
		h = self._resume([mark, self.GATE])
		self.assertNotIn("open_guard_retry_expired", h.out)  # type: ignore[attr-defined]
		self.assertIn("outcome=auto_merge_enabled reason=open_guard_retry", h.out)  # type: ignore[attr-defined]

	def test_open_guard_marker_on_a_base_without_named_ci(self) -> None:
		h = self._resume([self._og_mark(), self.GATE], ci_state="disabled", total=2)
		self.assertIn("outcome=auto_merge_enabled reason=open_guard_retry", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("no_named_ci_configured", h.out)  # type: ignore[attr-defined]
		h2 = self._resume([self._og_mark(), self.GATE], ci_state="disabled", total=0)
		self.assertIn("outcome=waiting reason=no_check_runs", h2.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h2.state)
		self.assertIn("ai:final-ci-merge-pending", h2.state["labels"]["7"])

	def test_checks_timeout_marker_without_named_ci_still_drops(self) -> None:
		h = self._resume([dict(self.MARK, created_at=_iso(30 * 3600)), self.GATE], ci_state="disabled", total=2)
		self.assertIn("outcome=dropped reason=no_named_ci_configured", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("open_guard_retry", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)

	def test_open_guard_retry_opts_into_the_optional_failure_gate(self) -> None:
		# Issue #11511 review: only an open-guard retry opts into the #11281
		# gate; a checks-timeout mark keeps the old call.
		h = self._resume([self._og_mark(), self.GATE], ci_state="disabled", total=2)
		self.assertIn("OPT_GATE=true", h.out)  # type: ignore[attr-defined]
		h2 = self._resume([self.MARK, self.GATE])
		self.assertIn("OPT_GATE=false", h2.out)  # type: ignore[attr-defined]
		self.assertNotIn("OPT_GATE=true", h2.out)  # type: ignore[attr-defined]

	def test_open_guard_retry_blocked_by_a_failed_optional_check_waits(self) -> None:
		h = self._resume([self._og_mark(), self.GATE], checks_rc=1, checks_outcome="blocked", ci_state="disabled", total=2)
		self.assertIn("outcome=waiting reason=required_checks_blocked", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)
		self.assertIn("ai:final-ci-merge-pending", h.state["labels"]["7"])

	def test_open_guard_token_from_another_login_authorizes_nothing(self) -> None:
		forged = dict(self._og_mark(), creator={"login": "someone-else"})
		h = self._resume([forged, self.GATE])
		self.assertIn("reason=no_marker_on_head", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)


class CancelledAttemptResume(unittest.TestCase):
	"""Issue #11721: the poll tick merges a head whose final CI attempt was
	cancelled once a rerun on the same head passes (PR #11694, 2026-12-22)."""

	_prs_jsonl = ReleaseTick._prs_jsonl
	_resume = ReleaseTick._resume
	GATE = ReleaseTick.GATE

	@staticmethod
	def _mark(age_s: int = 600) -> dict:
		return dict(ReleaseTick.MARK, created_at=_iso(age_s),
			description="Final CI attempt cancelled (ci_attempt_cancelled); merges when a rerun on this head passes")

	def _cancelled(self, mark: dict, **kwargs) -> _Harness:
		return self._resume([mark, self.GATE], checks_rc=1, checks_outcome="failed", ci_state="failure",
			ci_cancelled="true", **kwargs)

	def test_the_probe_is_requested(self) -> None:
		h = self._resume([self._mark(), self.GATE])
		self.assertIn("PROBE=true", h.out)  # type: ignore[attr-defined]
		self.assertIn(f"WAIT_ARGS=7 {HEAD} main 0", h.out)  # type: ignore[attr-defined]

	def test_rerun_not_started_waits_and_keeps_the_label(self) -> None:
		h = self._cancelled(self._mark())
		self.assertIn(f"FINAL_CI_MERGE_RESUME pr=7 head={HEAD} outcome=waiting reason=ci_attempt_cancelled", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("required_checks_failed", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)
		self.assertIn("ai:final-ci-merge-pending", h.state["labels"]["7"])
		self.assertEqual(h.state["statuses"][HEAD][0]["state"], "pending")

	def test_a_timeout_marker_also_waits_on_a_cancelled_attempt(self) -> None:
		h = self._cancelled(dict(ReleaseTick.MARK, created_at=_iso(600)))
		self.assertIn("outcome=waiting reason=ci_attempt_cancelled", h.out)  # type: ignore[attr-defined]
		self.assertIn("ai:final-ci-merge-pending", h.state["labels"]["7"])

	def test_green_rerun_merges_at_the_same_head(self) -> None:
		h = self._resume([self._mark(), self.GATE])
		self.assertIn("outcome=auto_merge_enabled reason=final_ci_green method=squash", h.out)  # type: ignore[attr-defined]
		merged = h.state["merged"][0]
		self.assertIn("--match-head-commit", merged)
		self.assertIn(HEAD, merged)
		self.assertNotIn("ai:final-ci-merge-pending", h.state["labels"]["7"])
		self.assertEqual(h.state["statuses"][HEAD][0]["state"], "success")

	def test_real_failure_on_the_rerun_drops_the_mark(self) -> None:
		for value in ("false", ""):
			with self.subTest(cancelled=value):
				h = self._resume([self._mark(), self.GATE], checks_rc=1, checks_outcome="failed", ci_state="failure",
					ci_cancelled=value)
				self.assertIn("outcome=dropped reason=required_checks_failed", h.out)  # type: ignore[attr-defined]
				self.assertNotIn("ci_attempt_cancelled", h.out.replace("(ci_attempt_cancelled)", ""))  # type: ignore[attr-defined]
				self.assertNotIn("merged", h.state)
				self.assertNotIn("ai:final-ci-merge-pending", h.state["labels"]["7"])

	def test_unknown_probe_waits_only_on_a_cancelled_attempt_marker(self) -> None:
		h = self._resume([self._mark(), self.GATE], checks_rc=1, checks_outcome="failed", ci_state="failure",
			ci_cancelled="unknown")
		self.assertIn(f"FINAL_CI_MERGE_RESUME pr=7 head={HEAD} outcome=waiting reason=ci_attempt_cancelled ci_attempt=unknown", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)
		self.assertIn("ai:final-ci-merge-pending", h.state["labels"]["7"])
		expired = self._resume([self._mark(7 * 3600), self.GATE], checks_rc=1, checks_outcome="failed", ci_state="failure",
			ci_cancelled="unknown")
		self.assertIn("reason=ci_cancelled_rerun_expired", expired.out)  # type: ignore[attr-defined]
		self.assertNotIn("ai:final-ci-merge-pending", expired.state["labels"]["7"])
		timeout_mark = self._resume([dict(ReleaseTick.MARK, created_at=_iso(600)), self.GATE], checks_rc=1,
			checks_outcome="failed", ci_state="failure", ci_cancelled="unknown")
		self.assertIn("outcome=dropped reason=required_checks_failed", timeout_mark.out)  # type: ignore[attr-defined]
		self.assertNotIn("ai:final-ci-merge-pending", timeout_mark.state["labels"]["7"])

	def test_expired_marker_is_dropped_with_a_warning(self) -> None:
		h = self._cancelled(self._mark(7 * 3600))
		self.assertIn(f"::warning::FINAL_CI_MERGE_RESUME pr=7 head={HEAD} outcome=dropped reason=ci_cancelled_rerun_expired", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)
		self.assertNotIn("ai:final-ci-merge-pending", h.state["labels"]["7"])
		h2 = self._cancelled(self._mark(7 * 3600), env={"FINAL_CI_CANCELLED_RERUN_MAX_HOURS": "12"})
		self.assertIn("outcome=waiting reason=ci_attempt_cancelled", h2.out)  # type: ignore[attr-defined]
		self.assertIn("ai:final-ci-merge-pending", h2.state["labels"]["7"])

	def test_invalid_bound_falls_back_to_six_hours(self) -> None:
		for value in ("abc", "0", "-3", "9999999"):
			with self.subTest(value=value):
				h = self._cancelled(self._mark(7 * 3600), env={"FINAL_CI_CANCELLED_RERUN_MAX_HOURS": value})
				self.assertIn("reason=ci_cancelled_rerun_expired (marker older than 6h", h.out)  # type: ignore[attr-defined]
				h2 = self._cancelled(self._mark(5 * 3600), env={"FINAL_CI_CANCELLED_RERUN_MAX_HOURS": value})
				self.assertIn("outcome=waiting reason=ci_attempt_cancelled", h2.out)  # type: ignore[attr-defined]

	def test_unparseable_created_at_is_not_expired(self) -> None:
		h = self._cancelled(dict(self._mark(), created_at="not-a-time"))
		self.assertIn("outcome=waiting reason=ci_attempt_cancelled", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("ci_cancelled_rerun_expired", h.out)  # type: ignore[attr-defined]

	def test_a_new_head_after_the_mark_drops_without_merging(self) -> None:
		# The marker sits on the old head; the PR's current head has none.
		h = self._resume([self.GATE], checks_rc=1, checks_outcome="failed", ci_cancelled="true")
		self.assertIn("outcome=dropped reason=no_marker_on_head", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("WAIT_ARGS", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)
		self.assertNotIn("ai:final-ci-merge-pending", h.state["labels"]["7"])

	def test_a_forged_marker_authorizes_nothing(self) -> None:
		h = self._cancelled(dict(self._mark(), creator={"login": "someone-else"}))
		self.assertIn("reason=no_marker_on_head", h.out)  # type: ignore[attr-defined]
		self.assertNotIn("merged", h.state)


def _metrics(out: str) -> list[dict[str, str]]:
	"""Parse every MERGE_LEASE_METRIC line into a dict of its fields."""
	rows = []
	for line in out.splitlines():
		if line.startswith("MERGE_LEASE_METRIC "):
			rows.append(dict(field.split("=", 1) for field in line.split()[1:]))
	return rows


def _stable_record(record: str) -> str:
	"""A lease record without its clock fields, for on/off comparisons."""
	return re.sub(r"^(expires|acquired|updated)=\d+$", r"\1=N", record, flags=re.MULTILINE)


def _stable_calls(calls: list[str]) -> list[str]:
	"""The fake gh call log without clock fields (record bodies are logged) or
	the record commit SHAs that hash them; endpoints, order and count remain."""
	return [re.sub(r"\b[0-9a-f]{40}\b", "SHA", re.sub(r"(expires|acquired|updated)=\d+", r"\1=N", c)) for c in calls]


class LeaseGateMetrics(unittest.TestCase):
	"""Merge-lease parallel merges Phase 1 (Refs #9781): metrics are additive and
	never change a gate decision, return code or API call."""

	def test_acquired_emits_a_metric_and_keeps_the_lease_line_byte_for_byte(self) -> None:
		h = _Harness({"pulls": [_pull(7)], "files": {"7": ["a.py"]}})
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 0, out)
		self.assertIn("MERGE_LEASE pr=7 base=main mode=update outcome=acquired reason=ttl_s=14400 holder=7 blocker=-\n", out)
		rows = _metrics(out)
		self.assertEqual(len(rows), 1, out)
		row = rows[0]
		self.assertEqual({k: row[k] for k in ("event", "base", "pr", "mode", "reason", "holder", "hold_s", "waiters")},
			{"event": "acquired", "base": "main", "pr": "7", "mode": "update", "reason": "acquired", "holder": "7",
				"hold_s": "0", "waiters": "-"})
		self.assertRegex(row["ts"], r"^\d+$")
		self.assertNotIn("a.py", "\n".join(ln for ln in out.splitlines() if ln.startswith("MERGE_LEASE_METRIC")))

	def test_renewed_reports_the_hold_since_first_acquisition(self) -> None:
		st = {"pulls": [_pull(8)], "files": {"8": ["shared.py"]}}
		_seed_lease(st, _record(8, acquired=int(time.time()) - 600))
		h = _Harness(st)
		rc, out = _gate(h, 8, "update")
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=renewed", out)
		row = _metrics(out)[0]
		self.assertEqual((row["event"], row["reason"], row["holder"]), ("renewed", "renewed", "8"))
		self.assertGreaterEqual(int(row["hold_s"]), 600)

	def test_renewal_of_a_record_without_acquired_has_no_hold(self) -> None:
		st = {"pulls": [_pull(8)], "files": {"8": ["shared.py"]}}
		_seed_lease(st, _record(8))
		h = _Harness(st)
		_, out = _gate(h, 8, "update")
		self.assertEqual(_metrics(out)[0]["hold_s"], "-")

	def test_wait_held_and_holder_shares_paths(self) -> None:
		st = {"pulls": [_pull(7), _pull(4)], "files": {"7": ["shared.py"]}}
		_seed_lease(st, _record(4))
		h = _Harness(st)
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=wait reason=held blocker=4", out)
		row = _metrics(out)[0]
		self.assertEqual((row["event"], row["reason"], row["holder"], row["pr"], row["mode"]), ("wait", "held", "4", "7", "update"))
		st2 = {"pulls": [_pull(7), _pull(4)], "files": {"7": ["shared.py"]}}
		_seed_lease(st2, _record(4))
		h2 = _Harness(st2)
		rc2, out2 = _gate(h2, 7, "merge")
		self.assertEqual(rc2, 1, out2)
		self.assertIn("reason=holder_shares_paths blocker=4", out2)
		row2 = _metrics(out2)[0]
		self.assertEqual((row2["event"], row2["reason"], row2["mode"]), ("wait", "holder_shares_paths", "merge"))

	def test_queued_behind_and_merge_proceed(self) -> None:
		st = {"pulls": [_pull(5), _pull(7)], "labels": {"5": ["ai:merge-lease-wait"]}}
		_seed_lease(st, _record(3, state="released", paths=""))
		h = _Harness(st)
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=queued_behind blocker=5", out)
		self.assertEqual((_metrics(out)[0]["event"], _metrics(out)[0]["reason"]), ("wait", "queued_behind"))
		st2 = {"pulls": [_pull(7), _pull(8)], "files": {"7": ["own.py"]}}
		_seed_lease(st2, _record(8, paths="shared.py"))
		h2 = _Harness(st2)
		rc2, out2 = _gate(h2, 7, "merge")
		self.assertEqual(rc2, 0, out2)
		self.assertEqual((_metrics(out2)[0]["event"], _metrics(out2)[0]["reason"]), ("proceed", "no_shared_paths_with_holder"))

	def test_unavailable_read_failed_keeps_failing_open(self) -> None:
		h = _Harness({"fail": ["git/matching-refs"]})
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=unavailable reason=read_failed", out)
		self.assertEqual((_metrics(out)[0]["event"], _metrics(out)[0]["reason"]), ("unavailable", "read_failed"))

	def test_lost_race_emits_retry_then_the_final_decision(self) -> None:
		st = {"pulls": [_pull(7), _pull(8)], "files": {"7": ["a"]}}
		_seed_lease(st, _record(3, state="released", paths=""))
		winner = "d" * 40
		st["commits"][winner] = {"message": _record(8), "tree": "f" * 40, "parents": ["c" * 40]}
		st["move_ref_on_patch"] = {REF: winner}
		h = _Harness(st)
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 1, out)
		self.assertEqual([(r["event"], r["reason"]) for r in _metrics(out)], [("retry", "lost_race"), ("wait", "held")])

	def test_own_expired_hold_reacquired_is_a_new_hold(self) -> None:
		st = {"pulls": [_pull(8)], "files": {"8": ["shared.py"]}}
		_seed_lease(st, _record(8, expires=int(time.time()) - 5, acquired=int(time.time()) - 600))
		h = _Harness(st)
		rc, out = _gate(h, 8, "update")
		self.assertEqual(rc, 0, out)
		# The MERGE_LEASE line and the gate outcome are unchanged.
		self.assertIn("outcome=renewed", out)
		self.assertIn("rc=0 outcome=renewed reason=renewed", out)
		row = _metrics(out)[0]
		self.assertEqual((row["event"], row["reason"], row["hold_s"], row["holder"]), ("acquired", "acquired", "0", "8"))

	def test_invalid_input_has_no_holder_even_after_an_earlier_read(self) -> None:
		st = {"pulls": [_pull(4)]}
		_seed_lease(st, _record(4))
		h = _Harness(st)
		res = h.lib(f'_merge_lease_read main || true; _merge_lease_gate 7 "" {HEAD} update; echo "rc=$?"')
		self.assertIn("rc=0", res.stdout, res.stderr)
		row = _metrics(res.stdout)[0]
		self.assertEqual((row["event"], row["reason"], row["holder"]), ("unavailable", "invalid_input", "-"))

	def test_helper_uses_a_passed_decision_timestamp(self) -> None:
		h = _Harness({})
		res = h.lib('_merge_lease_metric granted main 5 tick first_in_queue 0 1 5 1234567890')
		self.assertEqual(_metrics(res.stdout)[0]["ts"], "1234567890")
		res = h.lib('_merge_lease_metric granted main 5 tick first_in_queue 0 1 5 "x1"')
		self.assertRegex(_metrics(res.stdout)[0]["ts"], r"^\d+$")

	def test_disabled_lease_emits_no_metric(self) -> None:
		h = _Harness({})
		_, out = _gate(h, 7, "update", {"MERGE_LEASE_ENABLED": "false"})
		self.assertEqual(_metrics(out), [])

	def _scenarios(self) -> list[tuple[dict, int, str]]:
		acquire = {"pulls": [_pull(7)], "files": {"7": ["a.py"]}}
		wait = {"pulls": [_pull(7), _pull(8)], "files": {"7": ["shared.py"]}}
		_seed_lease(wait, _record(8))
		queued = {"pulls": [_pull(5), _pull(7)], "labels": {"5": ["ai:merge-lease-wait"]}}
		_seed_lease(queued, _record(3, state="released", paths=""))
		return [(acquire, 7, "update"), (wait, 7, "update"), (wait, 7, "merge"), (queued, 7, "update")]

	def test_kill_switch_changes_nothing_but_the_metric_lines(self) -> None:
		for st, pr, mode in self._scenarios():
			on = _Harness(json.loads(json.dumps(st)))
			off = _Harness(json.loads(json.dumps(st)))
			rc_on, out_on = _gate(on, pr, mode)
			rc_off, out_off = _gate(off, pr, mode, {"MERGE_LEASE_METRICS_ENABLED": "false"})
			self.assertEqual(rc_on, rc_off)
			self.assertTrue(_metrics(out_on), out_on)
			self.assertEqual(_metrics(out_off), [])
			def strip(o: str) -> list[str]:
				return [ln for ln in o.splitlines() if not ln.startswith("MERGE_LEASE_METRIC")]
			self.assertEqual(strip(out_on), strip(out_off))
			self.assertEqual(_stable_calls(on.calls), _stable_calls(off.calls), "metrics make no GitHub call")
			self.assertEqual(on.state.get("labels"), off.state.get("labels"))
			if REF in on.state.get("refs", {}):
				self.assertEqual(_stable_record(on.record()), _stable_record(off.record()))

	def test_a_failing_metric_helper_never_changes_the_gate(self) -> None:
		for st, pr, mode in self._scenarios():
			ref = _Harness(json.loads(json.dumps(st)))
			broken = _Harness(json.loads(json.dumps(st)))
			_, out_ref = _gate(ref, pr, mode)
			res = broken.lib(f'_merge_lease_metric() {{ echo boom >&2; return 7; }}\n_merge_lease_gate {pr} main {HEAD} {mode}; rc=$?; '
				'echo "rc=$rc outcome=$MERGE_LEASE_OUTCOME reason=$MERGE_LEASE_REASON blocker=$MERGE_LEASE_BLOCKER"')
			self.assertEqual(res.returncode, 0, res.stderr)
			final_ref = [ln for ln in out_ref.splitlines() if ln.startswith("rc=")][-1]
			final_broken = [ln for ln in res.stdout.splitlines() if ln.startswith("rc=")][-1]
			self.assertEqual(final_ref, final_broken)
			self.assertEqual(_stable_calls(ref.calls), _stable_calls(broken.calls))

	def test_helper_survives_a_failing_clock_and_sanitizes_fields(self) -> None:
		h = _Harness({})
		res = h.lib('date() { return 1; }\nset -e\n_merge_lease_metric "wait x=1" "main extra=1" "7 pr=9" update "r=1" "12a" "3"; echo "rc=$?"')
		self.assertIn("rc=0", res.stdout, res.stderr)
		row = _metrics(res.stdout)[0]
		self.assertEqual(row, {"event": "-", "base": "-", "pr": "-", "mode": "update", "reason": "-", "holder": "-",
			"hold_s": "-", "waiters": "3", "ts": "-"})
		self.assertEqual(h.calls, [])


class TickMetrics(unittest.TestCase):
	_prs_jsonl = ReleaseTick._prs_jsonl

	def _tick(self, st: dict, pulls: list[dict], labels: dict[str, list[str]], prelude: str = "",
			env: dict[str, str] | None = None) -> tuple[_Harness, str]:
		h = _Harness(st)
		res = h.train_fn(prelude + '_mt_merge_lease_tick "${PRS_JSONL}" ""',
			{"PRS_JSONL": self._prs_jsonl(pulls, labels), **(env or {})})
		return h, res.stdout + res.stderr

	def test_release_of_a_closed_holder_then_grant(self) -> None:
		pulls = [_pull(5), _pull(6)]
		labels = {"5": ["ai:merge-lease-wait"], "6": ["ai:merge-lease-wait"]}
		st = {"pulls": pulls, "labels": labels, "files": {"5": ["shared.py"]}, "closed": [4]}
		_seed_lease(st, _record(4, acquired=int(time.time()) - 900))
		_gates_ok(st, 5, 6)
		h, out = self._tick(st, pulls, labels)
		rows = _metrics(out)
		self.assertEqual([r["event"] for r in rows], ["released", "granted"], out)
		released, granted = rows
		self.assertEqual((released["pr"], released["reason"], released["mode"], released["waiters"]), ("4", "holder_closed", "tick", "2"))
		self.assertGreaterEqual(int(released["hold_s"]), 900)
		self.assertEqual((granted["pr"], granted["holder"], granted["reason"], granted["waiters"], granted["hold_s"]),
			("5", "5", "first_in_queue", "2", "0"))
		self.assertIn("pr=5", h.record())
		# Phase 1 step 1.1: the release line gains held_s= and merged=, the
		# grant line queue_len= (eligible waiters, the granted PR included).
		self.assertRegex(out, r"MERGE_LEASE pr=4 base=main mode=tick outcome=released reason=holder_closed held_s=(\d+) merged=false\n")
		held = int(re.search(r"outcome=released reason=holder_closed held_s=(\d+)", out).group(1))
		self.assertGreaterEqual(held, 900)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted reason=first_in_queue queue_len=2\n", out)
		# Step 1.3: one queue line for the ref, after the grant; the holder is
		# not in the order.
		queue = [ln for ln in out.splitlines() if ln.startswith("MERGE_LEASE_QUEUE ")]
		self.assertEqual(len(queue), 1, out)
		self.assertRegex(queue[0], r"^MERGE_LEASE_QUEUE base=main holder=5 held_s=\d+ waiters=1 order=6$")

	def test_released_metric_reports_whether_the_holder_merged(self) -> None:
		"""Plan K1 (wasted-hold share): the closed-holder read also returns
		merged_at, so the released metric ends with merged=true|false; every
		other metric line and the MERGE_LEASE line are unchanged."""
		for merged in (True, False):
			with self.subTest(merged=merged):
				st = {"pulls": [_pull(5)], "closed": [4], "closed_merged": [4] if merged else []}
				_seed_lease(st, _record(4))
				h, out = self._tick(st, [_pull(5)], {})
				rows = _metrics(out)
				self.assertEqual(rows[0]["event"], "released", out)
				self.assertEqual(rows[0]["merged"], "true" if merged else "false")
				self.assertNotIn("merged", rows[1], out)
				self.assertIn(f"MERGE_LEASE pr=4 base=main mode=tick outcome=released reason=holder_closed held_s=- merged={'true' if merged else 'false'}\n", out)
				self.assertEqual(sum("pulls/4" in c for c in h.calls), 1, h.calls)
		st = {"pulls": [_pull(4)]}
		_seed_lease(st, _record(4, expires=int(time.time()) - 5))
		_, out = self._tick(st, [_pull(4)], {})
		self.assertEqual(_metrics(out)[0]["merged"], "false")

	def test_grant_timestamp_is_taken_before_unlabel_and_dispatch(self) -> None:
		pulls = [_pull(5)]
		labels = {"5": ["ai:merge-lease-wait"]}
		st = {"pulls": pulls, "labels": labels, "files": {"5": ["a"]}, "closed": [4]}
		_seed_lease(st, _record(4))
		_gates_ok(st, 5)
		# The stub records the clock as the dispatch starts, then sleeps. A grant
		# ts taken before the dispatch is <= that reading; one taken after it is
		# at least 3 s later. No bound on the (unbounded) pre-grant work.
		_, out = self._tick(st, pulls, labels,
			prelude='_mt_dispatch_review() { echo "DISPATCH_TS=$(date -u +%s)"; sleep 3; return 0; }\n')
		rows = _metrics(out)
		self.assertEqual([r["event"] for r in rows], ["released", "granted"], out)
		dispatch_ts = int(re.search(r"^DISPATCH_TS=(\d+)$", out, re.M).group(1))
		self.assertLessEqual(int(rows[1]["ts"]), dispatch_ts, out)

	def test_held_reports_queue_depth(self) -> None:
		pulls = [_pull(4), _pull(5)]
		labels = {"5": ["ai:merge-lease-wait"]}
		st = {"pulls": pulls, "labels": labels}
		_seed_lease(st, _record(4))
		h, out = self._tick(st, pulls, labels)
		row = _metrics(out)[0]
		self.assertEqual((row["event"], row["pr"], row["reason"], row["waiters"], row["hold_s"]), ("held", "4", "holder_open", "1", "-"))
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_no_waiter(self) -> None:
		pulls = [_pull(5)]
		st = {"pulls": pulls}
		_seed_lease(st, _record(3, state="released", paths=""))
		_, out = self._tick(st, pulls, {})
		row = _metrics(out)[0]
		self.assertEqual((row["event"], row["pr"], row["reason"], row["waiters"]), ("no_waiter", "-", "lease_free", "0"))
		self.assertEqual(row["holder"], "-", "a free lease has no holder, not the released record's pr")

	def test_expired_holder(self) -> None:
		pulls = [_pull(4)]
		st = {"pulls": pulls}
		_seed_lease(st, _record(4, expires=int(time.time()) - 5))
		_, out = self._tick(st, pulls, {})
		rows = _metrics(out)
		self.assertEqual((rows[0]["event"], rows[0]["reason"]), ("released", "expired"), out)
		self.assertEqual(rows[1]["event"], "no_waiter")
		self.assertEqual(rows[1]["holder"], "-")

	def test_library_without_the_metric_helper_still_releases_and_grants(self) -> None:
		pulls = [_pull(5)]
		labels = {"5": ["ai:merge-lease-wait"]}
		st = {"pulls": pulls, "labels": labels, "files": {"5": ["a"]}, "closed": [4]}
		_seed_lease(st, _record(4))
		_gates_ok(st, 5)
		h, out = self._tick(st, pulls, labels, prelude="unset -f _merge_lease_metric\n")
		self.assertEqual(_metrics(out), [])
		self.assertIn("outcome=released reason=holder_closed", out)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", out)
		self.assertIn("pr=5", h.record())

	def test_kill_switch_keeps_tick_decisions_and_calls(self) -> None:
		pulls = [_pull(5)]
		labels = {"5": ["ai:merge-lease-wait"]}
		def state() -> dict:
			st = {"pulls": [_pull(5)], "labels": {"5": ["ai:merge-lease-wait"]}, "files": {"5": ["a"]}, "closed": [4]}
			_seed_lease(st, _record(4))
			_gates_ok(st, 5)
			return st
		on, out_on = self._tick(state(), pulls, labels)
		off, out_off = self._tick(state(), pulls, labels, env={"MERGE_LEASE_METRICS_ENABLED": "false"})
		self.assertEqual(_metrics(out_off), [])
		self.assertTrue(_metrics(out_on))
		def strip(o: str) -> list[str]:
			# held_s on the MERGE_LEASE_QUEUE line is clock-derived.
			return [re.sub(r"held_s=\d+", "held_s=N", ln) for ln in o.splitlines() if not ln.startswith("MERGE_LEASE_METRIC")]
		self.assertEqual(strip(out_on), strip(out_off))
		self.assertEqual(_stable_calls(on.calls), _stable_calls(off.calls))
		self.assertEqual(_stable_record(on.record()), _stable_record(off.record()))


WAIT = "ai:merge-lease-wait"


def _sha(num: int) -> str:
	return f"{num:040d}"


def _p2_jsonl(pulls: list[dict], labels: dict[str, list[str]]) -> str:
	"""The _mt_list_open_prs shape, with the Phase 2 title field."""
	return "\n".join(json.dumps({"number": p["number"], "head": p["head"]["ref"], "head_repo": p["head"]["repo"]["full_name"],
		"head_sha": p["head"]["sha"], "base": p["base"]["ref"], "draft": p.get("draft", False),
		"labels": labels.get(str(p["number"]), []), "title": p.get("title", "")}) for p in pulls)


def _p2_tick(st: dict, labels: dict[str, list[str]] | None = None, env: dict[str, str] | None = None,
		listing: list[dict] | None = None) -> tuple[_Harness, str]:
	labels = labels if labels is not None else st.get("labels", {})
	pulls = listing if listing is not None else st.get("pulls", [])
	h = _Harness(st)
	res = h.train_fn('_mt_merge_lease_tick "${PRS_JSONL}" ""', {"PRS_JSONL": _p2_jsonl(pulls, labels), **(env or {})})
	return h, res.stdout + res.stderr


def _skips(record: str) -> list[str]:
	return re.findall(r"^skip=(\S+)$", record, re.M)


OLD = int(time.time()) - 3 * 3600


class LeaseRevocation(unittest.TestCase):
	"""Merge-lease parallel merges Phase 2 (Refs #9781): the tick revokes the
	lease from a holder that can no longer merge."""

	def _holder(self, *, draft: bool = False, title: str = "", gate: str | None = "success", gate_login: str = "pipeline-bot",
			updated: int | None = None, extra: dict | None = None) -> dict:
		holder = dict(_pull(4), draft=draft, title=title)
		st = {"pulls": [holder]}
		_seed_lease(st, _record(4, updated=updated, acquired=updated))
		if gate is not None:
			_head_gate(st, _sha(4), gate, gate_login)
		st.update(extra or {})
		return st

	def _assert_revoked(self, h: _Harness, out: str, reason: str) -> None:
		self.assertRegex(out, rf"MERGE_LEASE pr=4 base=main mode=tick outcome=released reason={reason} held_s=(\d+|-) merged=false\n")
		rec = h.record()
		self.assertIn("state=released", rec)
		# Issue #9983 G6: the entry records the release reason.
		self.assertEqual(_skips(rec), [f"4:{_sha(4)}:{reason}"])
		self.assertIn(("released", reason), [(r["event"], r["reason"]) for r in _metrics(out)])

	def test_draft_holder_is_revoked(self) -> None:
		h, out = _p2_tick(self._holder(draft=True))
		self._assert_revoked(h, out, "revoked_draft")
		self.assertNotIn("statuses", " ".join(h.calls), "draft costs no API read")

	def test_skip_ai_title_revokes_and_the_title_is_never_logged(self) -> None:
		h, out = _p2_tick(self._holder(title="[Skip AI] SECRET_TITLE_TEXT"))
		self._assert_revoked(h, out, "revoked_skip_ai")
		self.assertNotIn("SECRET_TITLE_TEXT", out)

	def test_pipeline_head_gate_failure_revokes(self) -> None:
		h, out = _p2_tick(self._holder(gate="failure"))
		self._assert_revoked(h, out, "revoked_no_head_gate")

	def test_final_ci_failure_revokes(self) -> None:
		st = self._holder(extra={"check_runs": {_sha(4): [{"id": 1, "name": "tests", "status": "completed", "conclusion": "failure"}]}})
		h, out = _p2_tick(st, env={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "tests"})
		self._assert_revoked(h, out, "revoked_final_ci_failed")

	def test_red_delta_run_handed_back_without_a_full_run_revokes(self) -> None:
		# Issue #10916: a delta run that failed only on the PR's own tests is
		# handed back to review and no full run is dispatched, so the head's
		# red `lint` with no run in flight releases the lease at once.
		runs = {_sha(4): [{"id": 13, "name": "CI", "display_title": "CI [pr:4] [delta]", "status": "completed",
			"conclusion": "failure", "event": "workflow_dispatch"}]}
		checks = {_sha(4): [{"id": 1, "name": "lint", "status": "completed", "conclusion": "failure",
			"details_url": "https://github.com/owner/repo/actions/runs/13/job/1"}]}
		h, out = _p2_tick(self._holder(extra={"runs": runs, "check_runs": checks}),
			env={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "lint"})
		self._assert_revoked(h, out, "revoked_final_ci_failed")

	def test_missing_or_foreign_head_gate_is_held_within_the_idle_window(self) -> None:
		for gate, login in ((None, ""), ("success", "someone-else"), ("pending", "pipeline-bot")):
			h, out = _p2_tick(self._holder(gate=gate, gate_login=login or "pipeline-bot"))
			self.assertIn("outcome=held reason=holder_open", out, (gate, login))
			self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_missing_or_foreign_head_gate_is_revoked_after_the_idle_window(self) -> None:
		for gate, login in ((None, ""), ("success", "someone-else")):
			h, out = _p2_tick(self._holder(gate=gate, gate_login=login or "pipeline-bot", updated=OLD))
			self._assert_revoked(h, out, "revoked_no_head_gate")

	def test_idle_holder_without_running_ci_is_revoked(self) -> None:
		h, out = _p2_tick(self._holder(updated=OLD))
		self._assert_revoked(h, out, "revoked_idle")

	def test_idle_holder_with_a_running_ci_run_is_held(self) -> None:
		runs = {_sha(4): [{"id": 11, "name": "CI", "status": "in_progress", "event": "pull_request"}]}
		h, out = _p2_tick(self._holder(updated=OLD, extra={"runs": runs}))
		# Issue #9983 D3: a hold kept past the idle time by a live run.
		self.assertIn("outcome=held reason=holder_runs_active", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	# Issue #11263: the idle test keeps a holder whose final CI just passed,
	# and counts a run completed since acquisition as activity.
	_GREEN_ENV = {"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "lint", "AUTO_MERGE_REQUIRED_CI_CHECK": "lint"}

	@staticmethod
	def _final_ci(*, age_s: int, conclusion: str = "success", lint: str | None = "success") -> dict:
		runs = {_sha(4): [{"id": 13, "name": "CI", "display_title": "CI [pr:4] [delta]", "status": "completed",
			"conclusion": conclusion, "event": "workflow_dispatch", "created_at": _iso(age_s + 3600), "updated_at": _iso(age_s)}]}
		checks = {_sha(4): [] if lint is None else [{"id": 1, "name": "lint", "status": "completed", "conclusion": lint,
			"details_url": "https://github.com/owner/repo/actions/runs/13/job/1"}]}
		return {"runs": runs, "check_runs": checks}

	def test_idle_holder_with_final_ci_green_one_minute_ago_is_held(self) -> None:
		# Issue #12846: merge on hold switched off, so the budget below pins
		# the idle test only (the merge attempt has its own gate reads).
		h, out = _p2_tick(self._holder(updated=OLD, extra=self._final_ci(age_s=60)), env={**self._GREEN_ENV, "ENABLE_AUTO_MERGE": "false"})
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_final_ci_green\n", out)
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=merge_on_hold_skipped reason=disabled\n", out)
		self.assertNotIn("revoked_idle", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)
		self.assertEqual(_skips(h.record()), [])
		self.assertIn(("held", "holder_final_ci_green"), [(r["event"], r["reason"]) for r in _metrics(out)])
		# No extra API call: one head-runs read, no active-run listing.
		self.assertEqual(_calls_with(h, "actions/runs?head_sha="), 1, h.calls)
		self.assertEqual(_calls_with(h, "actions/runs?status="), 0, h.calls)

	def test_idle_holder_with_no_run_since_acquisition_is_revoked_idle(self) -> None:
		h, out = _p2_tick(self._holder(updated=OLD), env=self._GREEN_ENV)
		self._assert_revoked(h, out, "revoked_idle")

	def test_idle_holder_whose_last_run_completed_before_acquired_is_revoked_idle(self) -> None:
		# Completed an hour before acquired= (OLD), so outside the idle window
		# too; no check-runs, so the head is not green.
		extra = self._final_ci(age_s=int(time.time()) - (OLD - 3600), lint=None)
		h, out = _p2_tick(self._holder(updated=OLD, extra=extra))
		self._assert_revoked(h, out, "revoked_idle")
		self.assertNotIn("holder_recent_run_completed", out)

	def test_idle_holder_with_a_run_completed_since_acquisition_is_held(self) -> None:
		h, out = _p2_tick(self._holder(updated=OLD, extra=self._final_ci(age_s=600, lint=None)))
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_recent_run_completed\n", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)
		self.assertIn(("held", "holder_recent_run_completed"), [(r["event"], r["reason"]) for r in _metrics(out)])

	def test_idle_holder_whose_run_completed_after_acquired_but_outside_the_idle_time_is_held(self) -> None:
		# Issue #11263 plan item 1: a run completed after updated=/acquired= is
		# activity even outside the idle time of now (the TTL and maximum hold
		# still end the hold). Acquired 3 h ago, run completed 2 h ago, no
		# check-runs, so not green.
		h, out = _p2_tick(self._holder(updated=OLD, extra=self._final_ci(age_s=2 * 3600, lint=None)))
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_recent_run_completed\n", out)
		self.assertNotIn("revoked_idle", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_idle_holder_with_a_cancelled_workflow_and_a_recent_run_is_held(self) -> None:
		# Review of #11263: the ci_run_cancelled fail-open branch of the
		# eligibility check hands the newest completed run to the idle test.
		extra = self._final_ci(age_s=600, lint=None)
		extra["runs"][_sha(4)].append({"id": 14, "name": "Other", "status": "completed", "conclusion": "cancelled",
			"event": "pull_request", "created_at": _iso(900), "updated_at": _iso(800)})
		h, out = _p2_tick(self._holder(updated=OLD, extra=extra), env={"AUTO_MERGE_WAIT_WORKFLOWS": "CI,Other"})
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_recent_run_completed\n", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_idle_holder_with_only_a_cancelled_run_since_acquisition_is_revoked_idle(self) -> None:
		h, out = _p2_tick(self._holder(updated=OLD, extra=self._final_ci(age_s=600, conclusion="cancelled", lint=None)))
		self._assert_revoked(h, out, "revoked_idle")
		self.assertNotIn("holder_recent_run_completed", out)
		self.assertNotIn("holder_final_ci_green", out)

	def test_idle_holder_with_a_red_final_ci_is_not_held_green(self) -> None:
		h, out = _p2_tick(self._holder(updated=OLD, extra=self._final_ci(age_s=60, conclusion="failure", lint="failure")),
			env=self._GREEN_ENV)
		self._assert_revoked(h, out, "revoked_final_ci_failed")

	def test_green_holder_past_its_expiry_is_still_released(self) -> None:
		st = {"pulls": [dict(_pull(4), draft=False, title="")], **self._final_ci(age_s=60)}
		_seed_lease(st, _record(4, expires=int(time.time()) - 60, updated=OLD, acquired=OLD))
		_head_gate(st, _sha(4))
		h, out = _p2_tick(st, env=self._GREEN_ENV)
		self.assertRegex(out, r"MERGE_LEASE pr=4 base=main mode=tick outcome=released reason=expired ")
		self.assertNotIn("holder_final_ci_green", out)

	def test_idle_minutes_zero_turns_the_idle_test_off(self) -> None:
		h, out = _p2_tick(self._holder(updated=OLD), env={"MERGE_LEASE_IDLE_MINUTES": "0"})
		self.assertIn("outcome=held reason=holder_open", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_idle_minutes_zero_keeps_the_no_head_gate_revocation(self) -> None:
		# 0 turns off only the idle test: a holder without a pipeline head-gate
		# is still revoked once the 180-minute grace (the fallback for 0) has
		# passed; the 4 h age keeps a clear margin past that grace (#10046).
		h, out = _p2_tick(self._holder(gate=None, updated=int(time.time()) - 4 * 3600), env={"MERGE_LEASE_IDLE_MINUTES": "0"})
		self._assert_revoked(h, out, "revoked_no_head_gate")

	def test_cancelled_ci_run_is_not_a_final_ci_failure(self) -> None:
		runs = {_sha(4): [{"id": 12, "name": "CI", "status": "completed", "conclusion": "cancelled", "event": "pull_request"}]}
		h, out = _p2_tick(self._holder(extra={"runs": runs}))
		self.assertNotIn("revoked_final_ci_failed", out)
		self.assertIn("outcome=held reason=holder_open", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_self_hosted_rerouted_final_ci_run_is_in_flight(self) -> None:
		# Issue #11421: a final CI the droplet fallback rerouted is cancelled at
		# attempt 1 and re-run (its cancelled jobs) as attempt 2 on hosted
		# runners. Neither the cancelled attempt nor the queued or running
		# attempt 2 is a final-CI failure, and the attempt-2 jobs that were
		# cancelled at attempt 1 are not failed jobs.
		cancelled = {_sha(4): [{"id": 31, "name": "CI", "display_title": "CI [pr:4]", "status": "completed",
			"conclusion": "cancelled", "event": "workflow_dispatch", "run_attempt": 1}]}
		h, out = _p2_tick(self._holder(extra={"runs": cancelled}))
		self.assertNotIn("revoked_final_ci_failed", out)
		self.assertIn("outcome=held reason=holder_open", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)
		for status in ("queued", "in_progress"):
			run = self._final_run(31, title="CI [pr:4]", status=status)
			run["run_attempt"] = 2
			jobs = [self._job("static-checks", conclusion="success"), self._job("tests-system-python (3)", status=status, conclusion=None)]
			h, out = self._early(jobs, runs=[run])
			self.assertNotIn("revoked_final_ci_failed", out, status)
			self.assertNotIn("final_ci_job_failed", out, status)
			self.assertEqual(h.state["refs"][REF], "c" * 40, status)

	def test_eligible_holder_keeps_the_lease_without_a_write(self) -> None:
		h, out = _p2_tick(self._holder())
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_open\n", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)
		self.assertFalse(any("-X PATCH" in c or "-X POST" in c for c in h.calls), h.calls)

	def test_revocation_switch_off_keeps_a_draft_holder(self) -> None:
		h, out = _p2_tick(self._holder(draft=True), env={"MERGE_LEASE_REVOKE_ENABLED": "false"})
		self.assertIn("outcome=held reason=holder_open", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)
		self.assertFalse(any("statuses" in c or "api user" in c for c in h.calls), h.calls)

	def test_unreadable_statuses_fail_open(self) -> None:
		h, out = _p2_tick(self._holder(gate=None, extra={"fail": ["/statuses"]}))
		self.assertIn("outcome=held reason=holder_open", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_unreadable_login_fails_open(self) -> None:
		h, out = _p2_tick(self._holder(gate=None, updated=OLD, extra={"fail": ["api user"]}))
		self.assertIn("reason=login_unavailable", out)
		self.assertIn("outcome=held reason=holder_open", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_unreadable_checks_fail_open(self) -> None:
		h, out = _p2_tick(self._holder(extra={"fail": ["check-runs"]}))
		self.assertIn("outcome=held reason=holder_open", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_holder_missing_from_the_listing_is_never_revoked_by_phase_2(self) -> None:
		st = self._holder(draft=True)
		h, out = _p2_tick(st, listing=[])
		self.assertIn("outcome=held reason=holder_open", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_lost_race_on_the_revoke_write_grants_nothing(self) -> None:
		st = self._holder(draft=True)
		st["pulls"].append(_pull(5))
		st["labels"] = {"5": [WAIT]}
		_gates_ok(st, 5)
		winner = "d" * 40
		st["commits"][winner] = {"message": _record(8), "tree": "f" * 40, "parents": ["c" * 40]}
		st["move_ref_on_patch"] = {REF: winner}
		h, out = _p2_tick(st)
		# As before Phase 2, the line names the record re-read after the refused PATCH.
		self.assertIn("base=main mode=tick outcome=lost_race reason=revoked_draft", out)
		self.assertNotIn("dispatched", h.state)
		self.assertEqual(h.state["refs"][REF], winner)

	def test_expired_holder_is_skipped_until_its_head_changes(self) -> None:
		st = {"pulls": [_pull(4)]}
		_seed_lease(st, _record(4, expires=int(time.time()) - 5))
		h, out = _p2_tick(st)
		self.assertIn("outcome=released reason=expired", out)
		self.assertEqual(_skips(h.record()), [f"4:{_sha(4)}:expired"])

	def test_closed_holder_gets_no_skip_entry(self) -> None:
		st = {"pulls": [_pull(5)], "closed": [4]}
		_seed_lease(st, _record(4))
		h, out = _p2_tick(st)
		self.assertIn("outcome=released reason=holder_closed", out)
		self.assertEqual(_skips(h.record()), [])

	# Issue #10963: a holder whose final-CI run is still running but already
	# holds a failed job is revoked now, not when the run concludes.
	EARLY_ENV = {"AUTO_MERGE_REQUIRED_CI_CHECK": "lint"}

	@staticmethod
	def _final_run(run_id: int = 21, *, title: str = "CI [pr:4] [delta]", status: str = "in_progress",
			conclusion: str | None = None, path: str = ".github/workflows/ci.yml@refs/heads/ai/issue-4", event: str = "workflow_dispatch") -> dict:
		return {"id": run_id, "name": "CI", "display_title": title, "status": status, "conclusion": conclusion,
			"event": event, "path": path, "head_sha": _sha(4), "run_attempt": 1}

	@staticmethod
	def _job(name: str, status: str = "completed", conclusion: str | None = "failure") -> dict:
		return {"name": name, "status": status, "conclusion": conclusion, "head_sha": _sha(4)}

	def _early(self, jobs: list[dict] | None, runs: list[dict] | None = None, *, waiter: bool = False,
			env: dict[str, str] | None = None, extra: dict | None = None) -> tuple[_Harness, str]:
		st = self._holder(extra={"runs": {_sha(4): runs if runs is not None else [self._final_run()]}, **(extra or {})})
		if jobs is not None:
			st["jobs"] = {"21": jobs}
		if waiter:
			st["pulls"].append(_pull(5))
			st["labels"] = {"5": [WAIT]}
			st["files"] = {"5": ["a"]}
			_gates_ok(st, 5)
		return _p2_tick(st, env={**self.EARLY_ENV, **(env or {})})

	@staticmethod
	def _jobs_calls(h: _Harness) -> list[str]:
		return [c for c in h.calls if "/jobs" in c]

	def _assert_held(self, h: _Harness, out: str) -> None:
		self.assertNotIn("final_ci_job_failed", out)
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_running_final_ci_with_failed_job_revokes_holder(self) -> None:
		jobs = [self._job("tests-heal-plan-and-validation"), self._job("tests-system-python (3, 8)", "queued", None),
			self._job("tests-hooks-and-orchestrator", conclusion="success")]
		h, out = self._early(jobs, waiter=True)
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=revoked reason=final_ci_job_failed run=21 "
			"job=tests-heal-plan-and-validation\n", out)
		self._assert_revoked_then_granted(h, out)
		self.assertEqual(len(self._jobs_calls(h)), 1, h.calls)
		self.assertIn("actions/runs/21/jobs?filter=latest&per_page=100", self._jobs_calls(h)[0])

	def _assert_revoked_then_granted(self, h: _Harness, out: str) -> None:
		reason = "revoked_final_ci_job_failed"
		self.assertRegex(out, rf"MERGE_LEASE pr=4 base=main mode=tick outcome=released reason={reason} held_s=(\d+|-) merged=false\n")
		self.assertIn(f"skip=4:{_sha(4)}:{reason}", h.record())
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", out)
		self.assertIn("pr=5", h.record())

	def test_running_final_ci_failed_job_without_waiter_records_hard_skip(self) -> None:
		h, out = self._early([self._job("tests-heal-plan-and-validation")])
		self._assert_revoked(h, out, "revoked_final_ci_job_failed")

	def test_running_final_ci_lint_or_final_ci_failed_only_keeps_holder(self) -> None:
		jobs = [self._job("lint"), self._job("final-ci-failed"), self._job("tests-x", "in_progress", None)]
		h, out = self._early(jobs)
		self._assert_held(h, out)
		self.assertEqual(len(self._jobs_calls(h)), 1, h.calls)

	def test_unreadable_final_ci_jobs_keep_holder(self) -> None:
		h, out = self._early([self._job("tests-heal-plan-and-validation")], extra={"fail": ["/jobs"]})
		self._assert_held(h, out)

	def test_early_job_failure_switch_off_keeps_holder(self) -> None:
		h, out = self._early([self._job("tests-heal-plan-and-validation")], env={"MERGE_LEASE_EARLY_JOB_FAILURE_RELEASE": "FALSE"})
		self._assert_held(h, out)
		self.assertEqual(self._jobs_calls(h), [])

	def test_completed_final_ci_run_makes_no_jobs_read(self) -> None:
		for conclusion in ("failure", "cancelled", "startup_failure"):
			run = self._final_run(status="completed", conclusion=conclusion)
			h, out = self._early([self._job("tests-heal-plan-and-validation")], runs=[run])
			self.assertNotIn("final_ci_job_failed", out, conclusion)
			self.assertEqual(self._jobs_calls(h), [], conclusion)

	def test_not_yet_running_final_ci_run_makes_no_jobs_read(self) -> None:
		for status in ("queued", "waiting", "requested", "pending"):
			h, out = self._early([self._job("tests-heal-plan-and-validation")], runs=[self._final_run(status=status)])
			self._assert_held(h, out)
			self.assertEqual(self._jobs_calls(h), [], status)

	def test_other_runs_make_no_jobs_read(self) -> None:
		for run in (self._final_run(title="CI [pr:4] [sync-quick]"), self._final_run(title="CI [pr:44]"),
				self._final_run(path=".github/workflows/other.yml@refs/heads/ai/issue-4"), self._final_run(event="pull_request")):
			h, out = self._early([self._job("tests-heal-plan-and-validation")], runs=[run])
			self._assert_held(h, out)
			self.assertEqual(self._jobs_calls(h), [], run)

	def test_full_final_ci_run_title_also_counts(self) -> None:
		h, out = self._early([self._job("tests-heal-plan-and-validation")], runs=[self._final_run(title="CI [pr:4]")])
		self._assert_revoked(h, out, "revoked_final_ci_job_failed")

	def test_hostile_job_name_is_logged_sanitized(self) -> None:
		h, out = self._early([self._job("x ::error::y\n::warning::z" + "a" * 120)])
		line = [ln for ln in out.splitlines() if "outcome=revoked reason=final_ci_job_failed" in ln]
		self.assertEqual(len(line), 1, out)
		job = line[0].split(" job=", 1)[1]
		self.assertRegex(job, r"^[A-Za-z0-9._-]{1,80}$")
		self.assertTrue(job.startswith("x___error__y"), job)
		self.assertNotIn("::error::", out)


class LeaseGrantEligibility(unittest.TestCase):
	"""Phase 2: the tick grants a free lease only to an eligible waiter."""

	def _free(self, pulls: list[dict], waiting: list[int]) -> dict:
		st = {"pulls": pulls, "labels": {str(n): [WAIT] for n in waiting}, "files": {str(p["number"]): ["a"] for p in pulls}}
		_seed_lease(st, _record(3, state="released", paths=""))
		return st

	def test_skip_ai_waiter_is_skipped_for_the_next_eligible_one(self) -> None:
		st = self._free([dict(_pull(5), title="WIP [skip ai]"), _pull(6)], [5, 6])
		_gates_ok(st, 5, 6)
		h, out = _p2_tick(st)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=skip_ai\n", out)
		self.assertIn("MERGE_LEASE pr=6 base=main mode=tick outcome=granted reason=first_in_queue", out)
		self.assertNotIn(WAIT, h.state["labels"]["5"], "an ineligible waiter is unlabelled")
		self.assertIn("pr=6", h.record())
		rows = [(r["event"], r["pr"], r["reason"], r["holder"]) for r in _metrics(out)]
		self.assertIn(("skipped", "5", "skip_ai", "-"), rows)
		self.assertEqual(_skips(h.record()), [], "a grant-time skip is not stored")

	def test_waiter_without_a_pipeline_head_gate_is_skipped(self) -> None:
		st = self._free([_pull(5), _pull(6)], [5, 6])
		_head_gate(st, _sha(5), "success", "someone-else")
		_gates_ok(st, 6)
		h, out = _p2_tick(st)
		self.assertIn("pr=5 base=main mode=tick outcome=skipped reason=no_head_gate", out)
		self.assertIn("pr=6", h.record())

	def test_waiter_with_failed_final_ci_is_skipped(self) -> None:
		st = self._free([_pull(5), _pull(6)], [5, 6])
		_gates_ok(st, 5, 6)
		st["check_runs"] = {_sha(5): [{"id": 1, "name": "tests", "status": "completed", "conclusion": "failure"}]}
		h, out = _p2_tick(st, env={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "tests"})
		self.assertIn("pr=5 base=main mode=tick outcome=skipped reason=final_ci_failed", out)
		self.assertIn("pr=6", h.record())

	def test_no_eligible_waiter_leaves_the_lease_free(self) -> None:
		st = self._free([_pull(5)], [5])
		h, out = _p2_tick(st)
		self.assertIn("MERGE_LEASE pr=- base=main mode=tick outcome=no_waiter reason=no_eligible_waiter\n", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)
		self.assertNotIn("dispatched", h.state)

	def test_at_most_ten_candidates_per_tick(self) -> None:
		nums = list(range(10, 22))
		st = self._free([_pull(n) for n in nums], nums)
		h, out = _p2_tick(st)
		self.assertEqual(len(re.findall(r"outcome=skipped reason=no_head_gate\n", out)), 10)
		self.assertIn(WAIT, h.state["labels"]["20"])
		self.assertIn(WAIT, h.state["labels"]["21"])

	def test_unreadable_login_grants_without_a_head_gate(self) -> None:
		st = self._free([_pull(5)], [5])
		st["fail"] = ["api user"]
		h, out = _p2_tick(st)
		self.assertIn("pr=5 base=main mode=tick outcome=granted", out)

	def test_unreadable_checks_still_grant(self) -> None:
		st = self._free([_pull(5)], [5])
		_gates_ok(st, 5)
		st["fail"] = ["check-runs"]
		h, out = _p2_tick(st)
		self.assertIn("pr=5 base=main mode=tick outcome=granted", out)

	def test_revocation_switch_off_grants_as_before(self) -> None:
		st = self._free([dict(_pull(5), title="[skip ai]")], [5])
		h, out = _p2_tick(st, env={"MERGE_LEASE_REVOKE_ENABLED": "false"})
		self.assertIn("pr=5 base=main mode=tick outcome=granted", out)
		self.assertNotIn("skip=", h.record())


JUDGE_CTX = "ai-review/judge-merge-pending"
MAXH_ENV = "MERGE_LEASE_MAX_HOLDERS"


def _judge_status(st: dict, sha: str, state: str = "success", login: str = "pipeline-bot") -> None:
	"""Seed the review-blocked judge's merge-decision status (issue #9987)."""
	st.setdefault("statuses", {}).setdefault(sha, []).insert(0,
		{"context": JUDGE_CTX, "state": state, "creator": {"login": login}})


def _dispatched_workflows(h: _Harness) -> list[str]:
	return [d[2] for d in h.state.get("dispatched", [])]


class JudgeDecisionLeaseGrant(unittest.TestCase):
	"""Issue #9987: a waiter whose head carries the pipeline's judge
	merge-decision status is eligible without head-gate success, and its grant
	dispatches the judge instead of a review run."""

	def _free(self, waiting: list[int], extra_pulls: list[dict] | None = None) -> dict:
		pulls = [_pull(n) for n in waiting] + (extra_pulls or [])
		st = {"pulls": pulls, "labels": {str(n): [WAIT] for n in waiting}, "files": {str(n): [f"f{n}.py"] for n in waiting}}
		_seed_lease(st, _record(3, state="released", paths=""))
		return st

	def test_waiter_with_a_judge_decision_status_is_granted(self) -> None:
		st = self._free([5, 6])
		_head_gate(st, _sha(5), "pending")
		_judge_status(st, _sha(5))
		_gates_ok(st, 6)
		h, out = _p2_tick(st)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted reason=first_in_queue queue_len=2 gate=judge_decision\n", out)
		self.assertNotIn("outcome=skipped", out)
		self.assertIn("pr=5", h.record())
		self.assertIn(WAIT, h.state["labels"]["6"])
		self.assertIn(("granted", "first_in_queue"), [(r["event"], r["reason"]) for r in _metrics(out)])

	def test_absent_head_gate_with_a_judge_decision_status_is_granted(self) -> None:
		st = self._free([5])
		_judge_status(st, _sha(5))
		_, out = _p2_tick(st)
		self.assertIn("pr=5 base=main mode=tick outcome=granted reason=first_in_queue queue_len=1 gate=judge_decision\n", out)

	def test_judge_decision_status_from_another_login_is_skipped(self) -> None:
		for login, sha in (("someone-else", _sha(5)), ("pipeline-bot", "e" * 40)):
			with self.subTest(login=login, sha=sha):
				st = self._free([5])
				_head_gate(st, _sha(5), "pending")
				_judge_status(st, sha, login=login)
				h, out = _p2_tick(st)
				self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=no_head_gate\n", out)
				self.assertNotIn("outcome=granted", out)
				self.assertNotIn(WAIT, h.state["labels"]["5"])
				self.assertNotIn("dispatched", h.state)

	def test_judge_decision_status_not_success_is_skipped(self) -> None:
		st = self._free([5])
		_judge_status(st, _sha(5), state="pending")
		_, out = _p2_tick(st)
		self.assertIn("pr=5 base=main mode=tick outcome=skipped reason=no_head_gate", out)

	def test_head_gate_failure_wins_over_a_judge_decision(self) -> None:
		for gate in ("failure", "error"):
			with self.subTest(gate=gate):
				st = self._free([5])
				_head_gate(st, _sha(5), gate)
				_judge_status(st, _sha(5))
				h, out = _p2_tick(st)
				self.assertIn("pr=5 base=main mode=tick outcome=skipped reason=no_head_gate", out)
				self.assertNotIn("dispatched", h.state)

	def test_pending_head_gate_without_a_judge_decision_is_skipped_as_before(self) -> None:
		st = self._free([5])
		_head_gate(st, _sha(5), "pending")
		h, out = _p2_tick(st)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=no_head_gate\n", out)
		self.assertNotIn(WAIT, h.state["labels"]["5"])

	def test_failed_final_ci_still_wins_over_a_judge_decision(self) -> None:
		st = self._free([5])
		_judge_status(st, _sha(5))
		st["check_runs"] = {_sha(5): [{"id": 1, "name": "tests", "status": "completed", "conclusion": "failure"}]}
		_, out = _p2_tick(st, env={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "tests"})
		self.assertIn("pr=5 base=main mode=tick outcome=skipped reason=final_ci_failed", out)

	def test_judge_decision_grant_dispatches_the_judge_workflow(self) -> None:
		st = self._free([5])
		_head_gate(st, _sha(5), "pending")
		_judge_status(st, _sha(5))
		h, out = _p2_tick(st)
		# A `[pr:<n>]`-titled review wrapper with force_rb_judge=true first, so
		# the #9983 holder check sees the judge run as live work.
		self.assertEqual(h.state.get("dispatched"), [["workflow", "run", "ai-review.yml", "--repo", "owner/repo", "-f", "pr_number=5", "-f", "force_rb_judge=true", "-f", "allow_workflow_edits=false"]])
		self.assertIn("MERGE_TRAIN_DISPATCHED pr=5 workflow=ai-review.yml ref=default head=ai/issue-5", out)

	def test_head_gate_grant_still_dispatches_a_review(self) -> None:
		st = self._free([5])
		_gates_ok(st, 5)
		_judge_status(st, _sha(5))
		h, out = _p2_tick(st)
		self.assertIn("pr=5 base=main mode=tick outcome=granted reason=first_in_queue queue_len=1\n", out)
		self.assertEqual(_dispatched_workflows(h), ["ai-review.yml"])

	def test_failed_judge_dispatch_falls_back_to_one_review_dispatch(self) -> None:
		st = self._free([5])
		_judge_status(st, _sha(5))
		st["fail"] = ["force_rb_judge=true"]
		h, out = _p2_tick(st)
		# No force_rb_judge wrapper: the judge-only dispatch workflow.
		self.assertEqual(h.state.get("dispatched"), [["workflow", "run", "review_rb_judge_dispatch.yml", "--repo", "owner/repo", "-f", "pr_number=5"]])
		self.assertIn("MERGE_TRAIN_DISPATCHED pr=5 workflow=review_rb_judge_dispatch.yml ref=default head=ai/issue-5", out)
		self.assertIn("pr=5 base=main mode=tick outcome=granted reason=first_in_queue queue_len=1 gate=judge_decision\n", out)
		self.assertNotIn("falling back to the review dispatch", out)

	def test_no_judge_wrapper_falls_back_to_one_plain_review_dispatch(self) -> None:
		st = self._free([5])
		_judge_status(st, _sha(5))
		st["fail"] = ["review_rb_judge_dispatch.yml", "force_rb_judge=true"]
		h, out = _p2_tick(st)
		self.assertEqual(_dispatched_workflows(h), ["ai-review.yml"])
		self.assertNotIn("force_rb_judge", " ".join(h.state["dispatched"][0]))
		self.assertIn("pr=5 base=main mode=tick outcome=granted reason=first_in_queue queue_len=1 gate=judge_decision\n", out)
		self.assertIn("falling back to the review dispatch", out)

	def test_head_gate_success_from_another_login_ignores_the_judge_decision(self) -> None:
		st = self._free([5])
		_head_gate(st, _sha(5), "success", login="someone-else")
		_judge_status(st, _sha(5))
		h, out = _p2_tick(st)
		self.assertIn("pr=5 base=main mode=tick outcome=skipped reason=no_head_gate", out)
		self.assertNotIn("dispatched", h.state)

	def test_pending_head_gate_from_another_login_ignores_the_judge_decision(self) -> None:
		for login in ("someone-else", ""):
			with self.subTest(login=login):
				st = self._free([5])
				_head_gate(st, _sha(5), "pending", login=login)
				_judge_status(st, _sha(5))
				h, out = _p2_tick(st)
				self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=no_head_gate\n", out)
				self.assertNotIn(WAIT, h.state["labels"]["5"])
				self.assertNotIn("dispatched", h.state)

	def test_revocation_off_grants_as_before_without_the_field(self) -> None:
		st = self._free([5])
		_head_gate(st, _sha(5), "pending")
		_judge_status(st, _sha(5))
		h, out = _p2_tick(st, env={"MERGE_LEASE_REVOKE_ENABLED": "false"})
		self.assertIn("pr=5 base=main mode=tick outcome=granted reason=first_in_queue queue_len=1\n", out)
		self.assertNotIn("gate=", out)
		self.assertEqual(_dispatched_workflows(h), ["ai-review.yml"])

	def test_tick_reads_are_unchanged(self) -> None:
		with_judge = self._free([5])
		_head_gate(with_judge, _sha(5), "pending")
		_judge_status(with_judge, _sha(5))
		with_gate = self._free([5])
		_gates_ok(with_gate, 5)
		# Issue #11331: merge on grant adds the approved-green, open-guard and
		# freshness reads to a head-gate grant only; it is off here so the
		# eligibility reads of both grants are compared.
		h1, _ = _p2_tick(with_judge, env={"ENABLE_AUTO_MERGE": "false"})
		h2, _ = _p2_tick(with_gate, env={"ENABLE_AUTO_MERGE": "false"})
		def reads(h: _Harness) -> list[str]:
			# Issue #10098: a confirmed head-gate waiter also gets the ready-
			# first mergeability read (pulls/<n>); a judge-decision waiter is
			# granted without it. Every other read must stay the same.
			return [c for c in _stable_calls(h.calls) if not c.startswith("gh workflow run")
				and c != "gh api repos/owner/repo/pulls/5"]
		self.assertEqual(reads(h1), reads(h2))
		self.assertEqual(sum("/statuses" in c for c in h1.calls), 1, h1.calls)

	def test_multi_holder_grant_carries_the_field_after_holders(self) -> None:
		st = {"pulls": [_pull(4), _pull(6)], "labels": {"6": [WAIT]}, "files": {"6": ["b.py"]}}
		_seed_lease(st, _record(4, paths="a.py").replace(f"head={'b' * 40}", f"head={_sha(4)}"))
		_gates_ok(st, 4)
		_head_gate(st, _sha(6), "pending")
		_judge_status(st, _sha(6))
		h, out = _p2_tick(st, env={MAXH_ENV: "2"})
		self.assertIn("MERGE_LEASE pr=6 base=main mode=tick outcome=granted reason=first_in_queue queue_len=1 holders=2 gate=judge_decision\n", out)
		self.assertIn(["workflow", "run", "ai-review.yml", "--repo", "owner/repo", "-f", "pr_number=6", "-f", "force_rb_judge=true", "-f", "allow_workflow_edits=false"], h.state["dispatched"])

	def test_multi_holder_waiter_without_a_judge_decision_is_skipped(self) -> None:
		st = {"pulls": [_pull(4), _pull(6)], "labels": {"6": [WAIT]}, "files": {"6": ["b.py"]}}
		_seed_lease(st, _record(4, paths="a.py").replace(f"head={'b' * 40}", f"head={_sha(4)}"))
		_gates_ok(st, 4)
		_head_gate(st, _sha(6), "pending")
		_judge_status(st, _sha(6), login="someone-else")
		# Issue #10571 would re-dispatch the idle, green holder 4 once; this
		# test is about waiter 6 only.
		h, out = _p2_tick(st, env={MAXH_ENV: "2", "MERGE_LEASE_HOLDER_REDISPATCH_ENABLED": "false"})
		self.assertIn("pr=6 base=main mode=tick outcome=skipped reason=no_head_gate", out)
		self.assertNotIn("dispatched", h.state)

	def test_marked_head_is_granted_end_to_end(self) -> None:
		"""The judge's mark (posted with the pipeline token) is what the tick reads."""
		st = self._free([5])
		_head_gate(st, _sha(5), "pending")
		h = _Harness(st)
		res = h.lib(f"_pr_judge_merge_pending_mark 5 {_sha(5)} merge_with_followup")
		self.assertIn(f"JUDGE_MERGE_PENDING pr=5 head={_sha(5)} decision=merge_with_followup outcome=marked reason=lease_wait", res.stdout, res.stderr)
		res = h.train_fn('_mt_merge_lease_tick "${PRS_JSONL}" ""', {"PRS_JSONL": _p2_jsonl(h.state["pulls"], h.state["labels"])})
		self.assertIn("pr=5 base=main mode=tick outcome=granted reason=first_in_queue queue_len=1 gate=judge_decision", res.stdout + res.stderr)


class JudgeMergePendingMark(unittest.TestCase):
	"""Issue #9987: _pr_judge_merge_pending_mark posts one head-bound status."""

	def test_posts_one_success_status_with_the_decision(self) -> None:
		h = _Harness({})
		res = h.lib(f"_pr_judge_merge_pending_mark 7 {HEAD} merge; echo rc=$?")
		self.assertIn("rc=0", res.stdout, res.stderr)
		self.assertIn(f"JUDGE_MERGE_PENDING pr=7 head={HEAD} decision=merge outcome=marked reason=lease_wait", res.stdout)
		self.assertEqual(h.state["statuses"][HEAD], [{"context": JUDGE_CTX, "state": "success", "creator": {"login": "pipeline-bot"}}])
		self.assertEqual(len(h.calls), 1, h.calls)
		self.assertIn("description=Review-blocked judge decided merge; waiting for the merge lease", h.calls[0])
		self.assertNotIn("target_url", h.calls[0])

	def test_target_url_only_for_a_run_url(self) -> None:
		good = "https://github.com/owner/repo/actions/runs/123"
		h = _Harness({})
		h.lib(f"_pr_judge_merge_pending_mark 7 {HEAD} terminal", {"RUN_URL": good})
		self.assertIn(f"target_url={good}", h.calls[0])
		h2 = _Harness({})
		h2.lib(f"_pr_judge_merge_pending_mark 7 {HEAD} terminal", {"RUN_URL": "https://evil.example/x"})
		self.assertNotIn("target_url", h2.calls[0])

	def test_invalid_input_posts_nothing(self) -> None:
		for args in (f"0 {HEAD} merge", "7 abc merge", f"7 {HEAD} fix", f"7 {HEAD} 'merge; x'"):
			with self.subTest(args=args):
				h = _Harness({})
				res = h.lib(f"_pr_judge_merge_pending_mark {args}; echo rc=$?")
				self.assertIn("outcome=skipped reason=invalid_input", res.stdout)
				self.assertIn("rc=0", res.stdout)
				self.assertEqual(h.calls, [])

	def test_revocation_off_posts_nothing(self) -> None:
		h = _Harness({})
		res = h.lib(f"_pr_judge_merge_pending_mark 7 {HEAD} merge", {"MERGE_LEASE_REVOKE_ENABLED": "false"})
		self.assertIn("outcome=disabled reason=switch_off", res.stdout)
		self.assertEqual(h.calls, [])

	def test_failed_post_warns_and_returns_zero(self) -> None:
		h = _Harness({"fail": ["/statuses/"]})
		res = h.lib(f"set -e; _pr_judge_merge_pending_mark 7 {HEAD} merge; echo rc=$?")
		self.assertIn("rc=0", res.stdout, res.stderr)
		self.assertIn("::warning::JUDGE_MERGE_PENDING pr=7", res.stdout)
		self.assertIn("outcome=failed reason=status_post_failed", res.stdout)

	def test_context_name_is_the_contract(self) -> None:
		self.assertIn('MERGE_LEASE_JUDGE_DECISION_CONTEXT="ai-review/judge-merge-pending"', LIB.read_text())


class LeaseSkipList(unittest.TestCase):
	"""Phase 2: a released PR is passed over until its head SHA changes."""

	def test_skipped_waiter_keeps_its_label_and_the_next_one_is_granted(self) -> None:
		# A hard entry (issues #9983/#10044: any reason but revoked_no_head_gate,
		# expired and revoked_idle).
		st = {"pulls": [_pull(5), _pull(6)], "labels": {"5": [WAIT], "6": [WAIT]}, "files": {"6": ["a"]}}
		_seed_lease(st, _record(3, state="released", paths="", skips=[f"5:{_sha(5)}:revoked_draft"]))
		_gates_ok(st, 5, 6)
		h, out = _p2_tick(st)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=skip_head_unchanged\n", out)
		self.assertIn("pr=6 base=main mode=tick outcome=granted", out)
		self.assertIn(WAIT, h.state["labels"]["5"])
		rec = h.record()
		self.assertIn("pr=6", rec)
		self.assertEqual(_skips(rec), [f"5:{_sha(5)}:revoked_draft"])
		self.assertLess(rec.index("updated="), rec.index("skip="))
		self.assertLess(rec.index("skip="), rec.index("paths:"))

	def test_lone_skip_held_waiter_is_unlabelled_not_granted(self) -> None:
		# D4: a skip entry blocks a re-grant on the same head. The sweep skips
		# labelled PRs, so a skip-held waiter left alone is unlabelled instead;
		# the update-mode gate (lone-caller rule) then decides.
		st = {"pulls": [_pull(5), _pull(6)], "labels": {"5": [WAIT], "6": [WAIT]}, "files": {"5": ["a"]}}
		_seed_lease(st, _record(3, state="released", paths="", skips=[f"5:{_sha(5)}:revoked_draft"]))
		_gates_ok(st, 5)
		_head_gate(st, _sha(6), "failure")
		h, out = _p2_tick(st)
		self.assertIn("pr=6 base=main mode=tick outcome=skipped reason=no_head_gate", out)
		self.assertNotIn("outcome=granted", out)
		self.assertIn("MERGE_LEASE pr=- base=main mode=tick outcome=no_waiter reason=no_eligible_waiter\n", out)
		self.assertNotIn(WAIT, h.state["labels"]["5"], "the skip-held waiter is handed back to the sweep")
		self.assertEqual(h.state["refs"][REF], "c" * 40, "no lease write")
		self.assertEqual(_skips(h.record()), [f"5:{_sha(5)}:revoked_draft"])
		self.assertNotIn("dispatched", h.state)

	def test_idle_holder_with_cancelled_ci_reads_the_runs_once(self) -> None:
		runs = {_sha(4): [{"id": 12, "name": "CI", "status": "completed", "conclusion": "cancelled", "event": "pull_request"}]}
		h = _Harness(LeaseRevocation()._holder(updated=OLD, extra={"runs": runs}))
		# Issue #11331: the revoked_idle requeue's own checks read is off
		# here; this test counts the revocation's reads.
		res = h.train_fn('_mt_merge_lease_tick "${PRS_JSONL}" ""', {"PRS_JSONL": _p2_jsonl(h.state["pulls"], {}), "ENABLE_AUTO_MERGE": "false"})
		self.assertIn("outcome=released reason=revoked_idle", res.stdout + res.stderr)
		# One head runs read; the active-run listing (issue #9983 G2) reads
		# actions/runs?status= pages, not the head.
		self.assertLessEqual(sum("actions/runs?head_sha=" in c for c in h.calls), 1, h.calls)

	def test_skip_clears_once_the_head_changes(self) -> None:
		new_head = "e" * 40
		st = {"pulls": [_pull(5, sha=new_head), _pull(6)], "labels": {"5": [WAIT], "6": [WAIT]}, "files": {"5": ["a"]}}
		_seed_lease(st, _record(3, state="released", paths="", skips=[f"5:{_sha(5)}"]))
		_head_gate(st, new_head)
		_gates_ok(st, 6)
		h, out = _p2_tick(st)
		self.assertNotIn("skip_head_unchanged", out)
		rec = h.record()
		self.assertIn("pr=5", rec)
		self.assertEqual(_skips(rec), [])

	def test_entries_of_closed_prs_are_pruned(self) -> None:
		st = {"pulls": [_pull(5)], "labels": {"5": [WAIT]}, "files": {"5": ["a"]}}
		_seed_lease(st, _record(3, state="released", paths="", skips=[f"9:{_sha(9)}"]))
		_gates_ok(st, 5)
		h, _ = _p2_tick(st)
		self.assertIn("pr=5", h.record())
		self.assertEqual(_skips(h.record()), [])

	def test_the_list_is_capped_at_the_newest_fifty(self) -> None:
		nums = list(range(100, 160))
		st = {"pulls": [_pull(n) for n in nums] + [_pull(5)], "labels": {"5": [WAIT]}, "files": {"5": ["a"]}}
		_seed_lease(st, _record(3, state="released", paths="", skips=[f"{n}:{_sha(n)}" for n in nums]))
		_gates_ok(st, 5)
		h, _ = _p2_tick(st)
		self.assertEqual(_skips(h.record()), [f"{n}:{_sha(n)}" for n in nums[10:]])

	def _gate_state(self, caller_sha: str, waiting: list[int], skips: list[str]) -> dict:
		pulls = [_pull(7, sha=caller_sha)] + [_pull(n) for n in waiting]
		st = {"pulls": pulls, "labels": {str(n): [WAIT] for n in waiting}, "files": {"7": ["a"]}}
		_seed_lease(st, _record(3, state="released", paths="", skips=skips))
		return st

	def test_gate_skipped_caller_waits_behind_another_waiter(self) -> None:
		h = _Harness(self._gate_state(_sha(7), [9], [f"7:{_sha(7)}"]))
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=wait reason=queued_behind blocker=9", out)

	def test_gate_caller_acquires_once_its_head_changed(self) -> None:
		h = _Harness(self._gate_state("e" * 40, [9], [f"7:{_sha(7)}"]))
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=acquired", out)

	def test_gate_skipped_caller_alone_acquires_and_drops_its_entry(self) -> None:
		h = _Harness(self._gate_state(_sha(7), [], [f"7:{_sha(7)}", f"8:{_sha(8)}"]))
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=acquired", out)
		self.assertEqual(_skips(h.record()), [f"8:{_sha(8)}"])

	def test_gate_ignores_the_list_with_revocation_off(self) -> None:
		h = _Harness(self._gate_state(_sha(7), [9], [f"7:{_sha(7)}"]))
		rc, out = _gate(h, 7, "update", {"MERGE_LEASE_REVOKE_ENABLED": "false"})
		self.assertEqual(rc, 0, out)
		self.assertNotIn("skip=", h.record())


class LeaseRecordCompat(unittest.TestCase):
	"""Phase 2 record fields are optional and old records parse as before."""

	FIELDS = ('echo "state=$MERGE_LEASE_STATE pr=$MERGE_LEASE_PR head=$MERGE_LEASE_HEAD expires=$MERGE_LEASE_EXPIRES '
		'acquired=$MERGE_LEASE_ACQUIRED updated=$MERGE_LEASE_UPDATED"; printf "PATHS<%s>\\nSKIPS<%s>\\n" "$MERGE_LEASE_PATHS" "$MERGE_LEASE_SKIPS"')

	def _read(self, record: str) -> str:
		st: dict = {}
		_seed_lease(st, record)
		res = _Harness(st).lib(f"_merge_lease_read main; echo rc=$?; {self.FIELDS}")
		self.assertIn("rc=0", res.stdout, res.stderr)
		return res.stdout

	def test_old_record_parses_with_an_empty_skip_list(self) -> None:
		out = self._read(_record(8, acquired=111, updated=222, paths="a.py\nb.py"))
		self.assertIn(f"state=held pr=8 head={'b' * 40}", out)
		self.assertIn("acquired=111 updated=222", out)
		self.assertIn("PATHS<a.py\nb.py>", out)
		self.assertIn("SKIPS<>", out)

	def test_skip_lines_leave_the_other_fields_unchanged(self) -> None:
		# One expires value for both records: _record() derives it from
		# time.time(), which can tick a second between the two reads.
		expires = int(time.time()) + 3600
		plain = self._read(_record(8, expires=expires, acquired=111, updated=222, paths="a.py\nskip=9:x"))
		with_skips = self._read(_record(8, expires=expires, acquired=111, updated=222, paths="a.py\nskip=9:x",
			skips=[f"5:{_sha(5)}", "bad", f"6:{_sha(6)}", f"5:{_sha(5)}"]))
		self.assertEqual(plain.split("SKIPS<")[0], with_skips.split("SKIPS<")[0])
		self.assertIn(f"SKIPS<6:{_sha(6)}\n5:{_sha(5)}>", with_skips)

	def _write(self, env: dict[str, str] | None = None, state: str = "released", pr: int = 4) -> str:
		h = _Harness({"pulls": []})
		res = h.lib(f'MERGE_LEASE_SHA=""; MERGE_LEASE_TREE={"f" * 40}; MERGE_LEASE_SKIPS="4:{_sha(4)}"$\'\\n\'"6:{_sha(6)}"; '
			f'_merge_lease_write main {state} {pr} {HEAD} "a.py" 5; echo rc=$?', env)
		self.assertIn("rc=0", res.stdout, res.stderr)
		return h.record()

	def test_write_with_revocation_off_is_the_old_format(self) -> None:
		rec = self._write({"MERGE_LEASE_REVOKE_ENABLED": "false"})
		self.assertRegex(rec, r"^merge-lease v1\nstate=released\nbase=main\npr=4\nhead=a{40}\nexpires=0\nacquired=5\nupdated=\d+\npaths:\n$")

	def test_previous_format_entries_round_trip_unchanged(self) -> None:
		# Issue #10044: two- and three-field entries written before the change
		# read and write back (released write) unchanged.
		skips = [f"5:{_sha(5)}", f"6:{_sha(6)}:revoked_no_head_gate", f"7:{_sha(7)}:revoked_draft", f"8:{_sha(8)}:expired"]
		out = self._read(_record(3, state="released", paths="", skips=skips))
		self.assertIn("SKIPS<" + "\n".join(skips) + ">", out)
		st: dict = {}
		_seed_lease(st, _record(3, state="released", paths="", skips=skips))
		h = _Harness(st)
		res = h.lib(f'_merge_lease_read main && _merge_lease_write main released 3 {HEAD} ""; echo rc=$?')
		self.assertIn("rc=0", res.stdout, res.stderr)
		self.assertEqual(_skips(h.record()), skips)

	def test_held_write_keeps_only_the_holder_marker_on_its_own_head(self) -> None:
		cases = (
			(f"4:{HEAD}:expired", [f"4:{HEAD}:expired_unparked"]),
			(f"4:{HEAD}:revoked_idle", [f"4:{HEAD}:revoked_idle_unparked"]),
			(f"4:{HEAD}:expired_unparked", [f"4:{HEAD}:expired_unparked"]),
			(f"4:{HEAD}:revoked_no_head_gate_unparked", [f"4:{HEAD}:expired_unparked"]),
			(f"4:{HEAD}:revoked_draft", []),
			(f"4:{HEAD}:revoked_no_head_gate", []),
			(f"4:{HEAD}", []),
		)
		for own, kept in cases:
			with self.subTest(own=own):
				h = _Harness({"pulls": []})
				res = h.lib(f'MERGE_LEASE_SHA=""; MERGE_LEASE_TREE={"f" * 40}; '
					f'MERGE_LEASE_SKIPS="4:{_sha(4)}:expired"$\'\\n\'"{own}"$\'\\n\'"6:{_sha(6)}:revoked_draft"$\'\\n\'"7:{_sha(7)}"; '
					f'_merge_lease_write main held 4 {HEAD} "a.py" 5; echo rc=$?')
				self.assertIn("rc=0", res.stdout, res.stderr)
				self.assertEqual(_skips(h.record()), [f"6:{_sha(6)}:revoked_draft", f"7:{_sha(7)}"] + kept)

	def test_write_puts_skips_before_paths_and_a_held_write_drops_its_own(self) -> None:
		self.assertEqual(_skips(self._write()), [f"4:{_sha(4)}", f"6:{_sha(6)}"])
		held = self._write(state="held", pr=4)
		self.assertEqual(_skips(held), [f"6:{_sha(6)}"])
		self.assertTrue(held.endswith(f"skip=6:{_sha(6)}\npaths:\na.py"), held)


	# Issue #10571: the optional `redispatch=` record line.

	RD_ROWS = f'"4 {_sha(4)} 9999999999 1 2"$\'\\n\'"6 {"e" * 40} 9999999999 1 2"'
	RD_MARKERS = f'MERGE_LEASE_REDISPATCHED="4:{_sha(4)}"$\'\\n\'"6:{_sha(6)}"$\'\\n\'"7:{_sha(7)}"; '

	def _rd_lib(self, body: str) -> _Harness:
		h = _Harness({"pulls": []})
		res = h.lib(f'MERGE_LEASE_SHA=""; MERGE_LEASE_TREE={"f" * 40}; MERGE_LEASE_SKIPS="9:{_sha(9)}"; ' + self.RD_MARKERS + body + "; echo rc=$?")
		self.assertIn("rc=0", res.stdout, res.stderr)
		return h

	def test_redispatch_marker_write_holders_keeps_only_live_holders(self) -> None:
		rec = self._rd_lib(f"_merge_lease_write_holders main {self.RD_ROWS}").record()
		# 6 is a holder on another row head (kept: the marker names the PR
		# head, which a freshness-sync push moves past the row head); 7 is no
		# holder (dropped).
		self.assertEqual(_redispatched(rec), [f"4:{_sha(4)}", f"6:{_sha(6)}"])
		self.assertIn(f"skip=9:{_sha(9)}\nredispatch=4:{_sha(4)}\nredispatch=6:{_sha(6)}\nholder=4 ", rec)

	def test_redispatch_marker_one_row_write_holders_keeps_the_marker(self) -> None:
		rec = self._rd_lib(f'_merge_lease_write_holders main "4 {_sha(4)} 9999999999 1 2"').record()
		self.assertEqual(_redispatched(rec), [f"4:{_sha(4)}"])
		self.assertIn(f"redispatch=4:{_sha(4)}\npaths:\n", rec)

	def test_redispatch_marker_held_write_keeps_its_own_and_released_write_drops_all(self) -> None:
		held = self._rd_lib(f'_merge_lease_write main held 4 {_sha(4)} "a.py" 5').record()
		self.assertEqual(_redispatched(held), [f"4:{_sha(4)}"])
		released = self._rd_lib(f'_merge_lease_write main released 4 {_sha(4)} "" 5').record()
		self.assertEqual(_redispatched(released), [])

	def test_redispatch_marker_read_parses_valid_lines_before_paths_only(self) -> None:
		record = _record(4, paths=f"a.py\nredispatch=8:{_sha(8)}").replace("paths:\n",
			f"redispatch=6:{_sha(6)}\nredispatch=bad\nredispatch=0:{_sha(5)}\nredispatch=6:{_sha(6)}\nredispatch=7:{_sha(7)}\nredispatch=8:waited\nredispatch=9:wait\npaths:\n", 1)
		st: dict = {}
		_seed_lease(st, record)
		res = _Harness(st).lib('_merge_lease_read main; echo rc=$?; printf "RD<%s>\\nPATHS<%s>\\n" "$MERGE_LEASE_REDISPATCHED" "$MERGE_LEASE_PATHS"')
		self.assertIn("rc=0", res.stdout, res.stderr)
		self.assertIn(f"RD<6:{_sha(6)}\n7:{_sha(7)}\n8:waited>", res.stdout)
		self.assertIn(f"PATHS<a.py\nredispatch=8:{_sha(8)}>", res.stdout)

	def test_redispatch_marker_record_without_the_line_reads_an_empty_list(self) -> None:
		st: dict = {}
		_seed_lease(st, _record(4))
		res = _Harness(st).lib('MERGE_LEASE_REDISPATCHED=stale; _merge_lease_read main; echo "rc=$? RD<$MERGE_LEASE_REDISPATCHED>"')
		self.assertIn("rc=0 RD<>", res.stdout, res.stderr)


FM = "auto/forward-merge-stable-123-1"


def _fork_pull(num: int, head_ref: str) -> dict:
	pull = _pull(num, head_ref=head_ref)
	pull["head"]["repo"] = {"full_name": "other/repo"}
	return pull


class LeaseForwardMergePriority(unittest.TestCase):
	"""Merge-lease parallel merges Phase 3 (Refs #9781): a same-repository
	forward-merge head ranks with the MERGE_TRAIN_PRIORITY_LABELS group."""

	def _free_gate(self, pulls: list[dict], waiting: list[int], extra_env: dict[str, str] | None = None,
			labels: dict[str, list[str]] | None = None) -> tuple[int, str]:
		st = {"pulls": pulls, "labels": labels or {str(n): [WAIT] for n in waiting}, "files": {"5": ["a"]}}
		_seed_lease(st, _record(3, state="released", paths=""))
		return _gate(_Harness(st), 5, "update", extra_env)

	def test_update_gate_queues_a_plain_pr_behind_a_forward_merge_waiter(self) -> None:
		rc, out = self._free_gate([_pull(5), _pull(12, head_ref=FM)], [12])
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=wait reason=queued_behind blocker=12", out)

	def test_tick_grants_a_forward_merge_waiter_before_a_lower_number(self) -> None:
		st = {"pulls": [_pull(5), _pull(12, head_ref=FM)], "labels": {"5": [WAIT], "12": [WAIT]},
			"files": {"5": ["a"], "12": ["b"]}}
		_seed_lease(st, _record(3, state="released", paths=""))
		_gates_ok(st, 5, 12)
		h, out = _p2_tick(st)
		self.assertIn("MERGE_LEASE pr=12 base=main mode=tick outcome=granted", out)
		self.assertIn("pr=12", h.record())
		self.assertIn(WAIT, h.state["labels"]["5"])

	def test_priority_label_and_forward_merge_tie_on_pr_number(self) -> None:
		# Labelled 9 against forward-merge 12: 9 first.
		st = {"pulls": [_pull(5), _pull(9), _pull(12, head_ref=FM)],
			"labels": {"9": [WAIT, "ai:security"], "12": [WAIT]}, "files": {"5": ["a"]}}
		_seed_lease(st, _record(3, state="released", paths=""))
		rc, out = _gate(_Harness(st), 5, "update")
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=queued_behind blocker=9", out)
		# Forward-merge 8 against labelled 9: 8 first.
		st2 = {"pulls": [_pull(5), _pull(8, head_ref=FM), _pull(9)],
			"labels": {"8": [WAIT], "9": [WAIT, "ai:security"]}, "files": {"5": ["a"]}}
		_seed_lease(st2, _record(3, state="released", paths=""))
		rc2, out2 = _gate(_Harness(st2), 5, "update")
		self.assertEqual(rc2, 1, out2)
		self.assertIn("reason=queued_behind blocker=8", out2)

	def test_none_restores_number_order(self) -> None:
		pulls = [_pull(5), _pull(12, head_ref=FM)]
		labels = {"5": [WAIT], "12": [WAIT]}
		for value in ("none", "", "OFF"):
			rc, out = self._free_gate([dict(p) for p in pulls], [5, 12], {"MERGE_LEASE_PRIORITY_HEAD_PREFIXES": value}, labels)
			self.assertEqual(rc, 0, (value, out))
			self.assertIn("outcome=acquired", out, value)

	def test_fork_head_with_a_forward_merge_name_gets_no_priority(self) -> None:
		rc, out = self._free_gate([_pull(5), _fork_pull(12, FM)], [5, 12])
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=acquired", out)

	def test_unknown_repository_gives_no_priority(self) -> None:
		pulls = json.dumps([dict(_pull(n, head_ref=FM if n == 12 else None), labels=[{"name": WAIT}]) for n in (5, 12)])
		h = _Harness({})
		body = '_merge_lease_queue_first "${PULLS}" ""'
		self.assertEqual(h.lib(body, {"PULLS": pulls}).stdout, "12")
		self.assertEqual(h.lib(body, {"PULLS": pulls, "PR_CHECKS_REPOSITORY": "", "GITHUB_REPOSITORY": ""}).stdout, "5")
		self.assertEqual(h.lib(body, {"PULLS": pulls, "PR_CHECKS_REPOSITORY": "OWNER/Repo"}).stdout, "12")

	def test_unchanged_order_without_a_forward_merge_waiter(self) -> None:
		rc, out = self._free_gate([_pull(5), _pull(12)], [12])
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=acquired", out)

	def _key(self, args: str, env: dict[str, str] | None = None) -> str:
		res = _Harness({}).lib(f"_merge_lease_order_key {args}", env)
		self.assertEqual(res.returncode, 0, res.stderr)
		return res.stdout

	def test_order_key_contract(self) -> None:
		self.assertEqual(self._key("5 ''"), "1000000000005")
		self.assertEqual(self._key("5 '' ''"), "1000000000005")
		self.assertEqual(self._key("5 'ai:security'"), "0000000000005")
		self.assertEqual(self._key(f"12 '' {FM}"), "0000000000012")
		self.assertEqual(self._key("12 '' ai/issue-12"), "1000000000012")
		self.assertEqual(self._key(f"12 '' {FM}", {"MERGE_LEASE_PRIORITY_HEAD_PREFIXES": " release/ , auto/forward-merge-stable- "}),
			"0000000000012")
		self.assertEqual(self._key("12 '' release/x", {"MERGE_LEASE_PRIORITY_HEAD_PREFIXES": " release/ , auto/forward-merge-stable- "}),
			"0000000000012")
		self.assertEqual(self._key("12 '' auto/forward-merge-stable-1", {"MERGE_LEASE_PRIORITY_HEAD_PREFIXES": "auto/*"}),
			"1000000000012")
		self.assertEqual(self._key(f"12 '' {FM}", {"MERGE_LEASE_PRIORITY_HEAD_PREFIXES": "none"}), "1000000000012")


class Wiring(unittest.TestCase):
	def test_lease_ttl_and_idle_defaults_agree_at_every_site(self) -> None:
		"""Issue #10046: the shipped defaults are TTL 480 and idle 180 at every
		site that defines them, so two steps of one workflow cannot disagree."""
		pattern = re.compile(r"vars\.MERGE_LEASE_(TTL|IDLE)_MINUTES \|\| '(\d+)'")
		expected = {"TTL": "480", "IDLE": "180"}
		counts: dict[tuple[str, str], int] = {}
		sites = sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")) + sorted((REPO_ROOT / "workflow-templates").glob("*.yml"))
		for path in sites:
			for match in pattern.finditer(path.read_text()):
				kind, value = match.group(1), match.group(2)
				self.assertEqual(value, expected[kind], f"{path.relative_to(REPO_ROOT)}: MERGE_LEASE_{kind}_MINUTES default {value}")
				counts[(path.name, kind)] = counts.get((path.name, kind), 0) + 1
		# Issue #10078: the three poller steps and the two sweep steps that can
		# grant or renew a lease now pass the full lease set, TTL included.
		self.assertEqual(counts, {
			(REVIEW.name, "TTL"): 3, (POLL.name, "TTL"): 4, (CLOSE.name, "TTL"): 1, (SWEEP.name, "TTL"): 2,
			(REVIEW.name, "IDLE"): 3, (POLL.name, "IDLE"): 4, (CLOSE.name, "IDLE"): 1, (SWEEP.name, "IDLE"): 2,
		})
		lib = LIB.read_text()
		for needle in ("${MERGE_LEASE_TTL_MINUTES:-480}", "lease_ttl_minutes=480",
				"${MERGE_LEASE_IDLE_MINUTES:-180}", "lease_idle_minutes=180", "elig_idle=10800"):
			self.assertIn(needle, lib)
		for stale in ("${MERGE_LEASE_TTL_MINUTES:-240}", "${MERGE_LEASE_IDLE_MINUTES:-60}",
				"lease_ttl_minutes=240", "lease_idle_minutes=60", "elig_idle=3600"):
			self.assertNotIn(stale, lib)
		readme = (REPO_ROOT / "README.md").read_text()
		self.assertRegex(readme, r"(?m)^\| `MERGE_LEASE_TTL_MINUTES` \| No \| `480` \|")
		self.assertRegex(readme, r"(?m)^\| `MERGE_LEASE_IDLE_MINUTES` \| No \| `180` \|")

	def test_lease_ttl_and_idle_helper_defaults(self) -> None:
		"""Issue #10046: unset or non-numeric values use 480 / 180 minutes, and a
		repository variable still overrides either one within its clamp."""
		h = _Harness({"pulls": []})
		def run(fn: str, var: str, value: str) -> str:
			res = h.lib(fn, {var: value})
			self.assertEqual(res.returncode, 0, res.stderr)
			return res.stdout.strip()
		# An empty value is what the `:-` expansion treats as unset.
		self.assertEqual(run("_merge_lease_ttl_seconds", "MERGE_LEASE_TTL_MINUTES", ""), "28800")
		self.assertEqual(run("_merge_lease_ttl_seconds", "MERGE_LEASE_TTL_MINUTES", "abc"), "28800")
		self.assertEqual(run("_merge_lease_ttl_seconds", "MERGE_LEASE_TTL_MINUTES", "90"), "5400")
		self.assertEqual(run("_merge_lease_idle_seconds", "MERGE_LEASE_IDLE_MINUTES", ""), "10800")
		self.assertEqual(run("_merge_lease_idle_seconds", "MERGE_LEASE_IDLE_MINUTES", "abc"), "10800")
		self.assertEqual(run("_merge_lease_idle_seconds", "MERGE_LEASE_IDLE_MINUTES", "0"), "0")
		self.assertEqual(run("_merge_lease_idle_seconds", "MERGE_LEASE_IDLE_MINUTES", "99999"), "86400")

	def test_tick_steps_get_the_hold_labels(self) -> None:
		line = f"MERGE_LEASE_HOLD_LABELS: ${{{{ vars.MERGE_LEASE_HOLD_LABELS || '{HOLD_DEFAULT}' }}}}"
		self.assertEqual(POLL.read_text().count(line), 1)
		self.assertEqual(CLOSE.read_text().count(line), 1)
		self.assertEqual(REVIEW.read_text().count("MERGE_LEASE_HOLD_LABELS"), 0)
		self.assertEqual(SWEEP.read_text().count("MERGE_LEASE_HOLD_LABELS"), 0)
		self.assertIn(f"${{MERGE_LEASE_HOLD_LABELS-{HOLD_DEFAULT}}}", LIB.read_text())
		self.assertIn("| `MERGE_LEASE_HOLD_LABELS` |", (REPO_ROOT / "README.md").read_text())

	def test_sweep_skips_lease_waiters_only_while_the_train_releases_them(self) -> None:
		text = SWEEP.read_text()
		self.assertIn("reason=merge_lease_wait", text)
		self.assertIn('if [ "${merge_train_skip_active}" = "true" ] && printf \'%s\' "${row}" | jq -e --arg l "${MERGE_LEASE_WAIT_LABEL:-ai:merge-lease-wait}"', text)
		self.assertIn("MERGE_LEASE_ENABLED: ${{ vars.MERGE_LEASE_ENABLED || 'true' }}", text)

	def test_release_steps_stage_the_library(self) -> None:
		for wf in (POLL, CLOSE):
			text = wf.read_text()
			self.assertIn("for helper in review_merge_train.sh label_helpers.sh pr_checks_lib.sh; do", text, wf.name)
			self.assertIn("MERGE_LEASE_TTL_MINUTES: ${{ vars.MERGE_LEASE_TTL_MINUTES || '480' }}", text, wf.name)

	def test_merge_paths_get_the_lease_switches(self) -> None:
		# Issue #10017: the fourth and fifth are the single-issue security pass
		# gates (codex-agent and deterministic skip), which read the lease to
		# exempt the holder from the audit throttle. Issue #11344: the sixth is
		# "Commit changes", which mirrors a `.claude/` template edit to its live
		# twin only while the lease (the path to the live-copy hold) is on.
		# Issue #12257: the seventh is "Pre-merge .claude live-copy check".
		self.assertEqual(REVIEW.read_text().count("MERGE_LEASE_ENABLED: ${{ vars.MERGE_LEASE_ENABLED || 'true' }}"), 7)

	def test_release_steps_get_the_review_paths_switches(self) -> None:
		for wf in (POLL, CLOSE):
			text = wf.read_text()
			for name in ("ENABLE_AUTO_MERGE", "AUTO_MERGE_REQUIRED_CI_CHECK", "MERGE_BASE_FRESHNESS_ENABLED",
					"MERGE_BASE_FRESHNESS_MAX_SYNCS", "ORCH_INTEGRATION_BRANCH_PATTERN", "AUTO_MERGE_WAIT_WORKFLOWS",
					"FORWARD_MERGE_FALLBACK_AUTO_MERGE"):
				self.assertIn(f"          {name}: ${{{{ vars.{name}", text, f"{wf.name}: {name}")

	def test_lease_revocation_and_priority_switches_reach_every_lease_path(self) -> None:
		"""Phase 2/3 rollback switches (Refs #9781): every workflow that passes
		MERGE_LEASE_ENABLED to the lease gate or tick also passes these, with
		defaults identical to the helper's."""
		wired = (
			"MERGE_LEASE_REVOKE_ENABLED: ${{ vars.MERGE_LEASE_REVOKE_ENABLED || 'true' }}",
			"MERGE_LEASE_IDLE_MINUTES: ${{ vars.MERGE_LEASE_IDLE_MINUTES || '180' }}",
			"MERGE_LEASE_PRIORITY_HEAD_PREFIXES: ${{ vars.MERGE_LEASE_PRIORITY_HEAD_PREFIXES || 'auto/forward-merge-stable-' }}",
		)
		review = REVIEW.read_text()
		for line in wired:
			self.assertEqual(review.count(line), 3, line)
			# The poll release step plus the three freshness-gate steps, which
			# run the update-mode lease gate (_pr_base_fresh_for_merge).
			self.assertEqual(POLL.read_text().count(line), 4, f"{POLL.name}: {line}")
			self.assertIn(line, CLOSE.read_text(), f"{CLOSE.name}: {line}")
		lib = LIB.read_text()
		for expansion in ("${MERGE_LEASE_REVOKE_ENABLED:-true}", "${MERGE_LEASE_IDLE_MINUTES:-180}",
				"${MERGE_LEASE_PRIORITY_HEAD_PREFIXES-auto/forward-merge-stable-}"):
			self.assertIn(expansion, lib)
		# The sweep's lease-writing steps pass the full lease set (issue #10078,
		# enforced by tests/test_merge_lease_env_contract.py), but it still
		# never calls the gate or tick itself.
		sweep = SWEEP.read_text()
		for fn in ("_merge_lease_gate", "_merge_lease_queue_first", "_mt_merge_lease_tick"):
			self.assertNotIn(fn, sweep)

	def test_soft_paths_switch_reaches_every_freshness_and_lease_path(self) -> None:
		"""Phase 4 (Refs #9781): the soft-class kill switch reaches every step
		that runs the freshness gate or the lease, with the helper's default."""
		line = ("MERGE_LEASE_SOFT_PATHS: ${{ vars.MERGE_LEASE_SOFT_PATHS || "
			"'README.md,agents.md,AGENTS.md,docs/INVENTORY.md,CHANGELOG.md,agents.d/,changelog.d/' }}")
		for wf, expected in ((REVIEW, 3), (POLL, 4), (CLOSE, 1), (SWEEP, 1)):
			text = wf.read_text()
			self.assertEqual(text.count(line), expected, wf.name)
			if wf is SWEEP:
				# The enumerate step carries the vars expression (issue #10078);
				# the sweep's base sync treats clean and overlap alike, so its
				# final-CI step pins the class off (no probe it cannot use).
				step = text.split("- name: Ensure the final CI run on reviewed PR heads", 1)[1].split("\n      - name: ", 1)[0]
				self.assertIn("          MERGE_LEASE_SOFT_PATHS: none\n", step)
				continue
			for segment in re.split(r"\n(?=\s*- name: |  [A-Za-z0-9_-]+:\n)", text):
				if "MERGE_BASE_FRESHNESS_ENABLED:" in segment:
					self.assertIn(line, segment, f"{wf.name}: {segment[:80]!r}")
		self.assertIn("${MERGE_LEASE_SOFT_PATHS-README.md,agents.md,AGENTS.md,docs/INVENTORY.md,CHANGELOG.md,agents.d/,changelog.d/}", LIB.read_text())

	def test_rb_judge_waits_never_mark(self) -> None:
		"""The judge posts head-gate success only after its wait, so its marker could never resume."""
		text = (REPO_ROOT / "scripts" / "review_rb_judge.sh").read_text()
		calls = re.findall(r"^.*\b_pr_wait_for_required_checks \"\$\{PR_NUMBER\}\".*$", text, re.M)
		# Two `merge` waits plus the merge_with_followup wait (issue #12886).
		self.assertEqual(len(calls), 3)
		for call in calls:
			self.assertIn("FINAL_CI_MERGE_RESUME_ENABLED=false _pr_wait_for_required_checks", call)

	def test_release_runs_both_tick_passes(self) -> None:
		text = TRAIN.read_text()
		self.assertIn('_mt_merge_lease_tick "${prs_json}" "${base_filter}" || true', text)
		self.assertIn('_mt_final_ci_merge_resume "${prs_json}" "${base_filter}" || true', text)


# --- Soft path class in merge mode (merge-lease Phase 4, Refs #9781) ---------

def _soft_git(cwd: Path, *args: str) -> str:
	env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(cwd), "GIT_CONFIG_NOSYSTEM": "1",
		"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
		"GIT_COMMITTER_EMAIL": "t@example.com"}
	return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True).stdout.strip()


def _soft_heads(conflict: bool) -> tuple[Path, str, str]:
	"""Own head edits README.md line 1; the holder head edits line 10 (or line 1
	for a conflict). Returns (repo, own_sha, holder_sha)."""
	if shutil.which("git") is None:
		raise unittest.SkipTest("git binary not available in test environment")
	repo = Path(tempfile.mkdtemp(prefix="merge_lease_soft_"))
	_soft_git(repo, "init", "-q", "-b", "main")
	(repo / "README.md").write_text("".join(f"line {i}\n" for i in range(1, 11)), encoding="utf-8")
	(repo / "shared.py").write_text("x = 1\n", encoding="utf-8")
	_soft_git(repo, "add", "-A")
	_soft_git(repo, "commit", "-q", "-m", "base")
	heads = []
	for branch, index, text in (("own", 0, "own line 1\n"), ("holder", 0 if conflict else 9, "holder line\n")):
		_soft_git(repo, "checkout", "-q", "-b", branch, "main")
		lines = (repo / "README.md").read_text(encoding="utf-8").splitlines(keepends=True)
		lines[index] = text
		(repo / "README.md").write_text("".join(lines), encoding="utf-8")
		_soft_git(repo, "commit", "-q", "-am", branch)
		heads.append(_soft_git(repo, "rev-parse", "HEAD"))
	return repo, heads[0], heads[1]


def _soft_lease_gate(conflict: bool, own_files: list[str], holder_paths: str, *, holder_head: str | None = None,
		env: dict[str, str] | None = None) -> tuple[int, str]:
	repo, own, holder = _soft_heads(conflict)
	st = {"pulls": [_pull(7), _pull(8)], "files": {"7": own_files}}
	_seed_lease(st, _record(8, paths=holder_paths).replace(f"head={'b' * 40}", f"head={holder_head or holder}"))
	h = _Harness(st)
	res = h.lib(f'cd {str(repo)!r} || exit 9\n_merge_lease_gate 7 main {own} merge; rc=$?; '
		'echo "rc=$rc outcome=$MERGE_LEASE_OUTCOME reason=$MERGE_LEASE_REASON soft=$MERGE_LEASE_SOFT_SHARED"',
		{"GIT_CONFIG_NOSYSTEM": "1", **(env or {})})
	assert res.returncode == 0, res.stderr
	line = [ln for ln in res.stdout.splitlines() if ln.startswith("rc=")][-1]
	return int(line.split()[0][3:]), res.stdout + res.stderr


class LeaseSoftPaths(unittest.TestCase):
	def test_soft_only_paths_that_merge_cleanly_pass_the_holder(self) -> None:
		rc, out = _soft_lease_gate(False, ["README.md"], "README.md")
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=no_overlap reason=soft_paths_merge_clean soft=README.md", out)
		self.assertIn("soft_paths_merge_clean", [m.get("reason") for m in _metrics(out)])

	def test_a_conflict_on_a_soft_path_waits(self) -> None:
		rc, out = _soft_lease_gate(True, ["README.md"], "README.md")
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=wait reason=holder_shares_paths", out)

	def test_a_shared_hard_path_waits(self) -> None:
		rc, out = _soft_lease_gate(False, ["README.md", "shared.py"], "README.md\nshared.py")
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=holder_shares_paths", out)

	def test_a_star_holder_record_waits_even_for_soft_only_files(self) -> None:
		rc, out = _soft_lease_gate(False, ["README.md"], "*")
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=holder_shares_paths", out)

	def test_a_short_holder_head_waits(self) -> None:
		rc, out = _soft_lease_gate(False, ["README.md"], "README.md", holder_head="abc1234")
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=holder_shares_paths", out)

	def test_class_off_keeps_todays_wait(self) -> None:
		for value in ("none", "off", ""):
			with self.subTest(value=value):
				rc, out = _soft_lease_gate(False, ["README.md"], "README.md", env={"MERGE_LEASE_SOFT_PATHS": value})
				self.assertEqual(rc, 1, out)
				self.assertIn("reason=holder_shares_paths", out)

	def test_a_soft_path_the_holder_renamed_to_a_hard_path_waits(self) -> None:
		"""merge-ort follows the holder's README.md -> scripts/x.sh rename and
		merges cleanly, but the merged scripts/x.sh matches neither head."""
		repo, own, _ = _soft_heads(False)
		_soft_git(repo, "checkout", "-q", "-b", "renamer", "main")
		(repo / "scripts").mkdir()
		_soft_git(repo, "mv", "README.md", "scripts/x.sh")
		_soft_git(repo, "commit", "-q", "-m", "rename")
		holder = _soft_git(repo, "rev-parse", "HEAD")
		st = {"pulls": [_pull(7), _pull(8)], "files": {"7": ["README.md"]}}
		_seed_lease(st, _record(8, paths="README.md\nscripts/x.sh").replace(f"head={'b' * 40}", f"head={holder}"))
		res = _Harness(st).lib(f'cd {str(repo)!r} || exit 9\n_merge_lease_gate 7 main {own} merge; rc=$?; '
			'echo "rc=$rc outcome=$MERGE_LEASE_OUTCOME reason=$MERGE_LEASE_REASON hard=$_PR_PROBE_HARD_COMBINED"',
			{"GIT_CONFIG_NOSYSTEM": "1"})
		self.assertEqual(res.returncode, 0, res.stderr)
		self.assertIn("rc=1 outcome=wait reason=holder_shares_paths hard=scripts/x.sh", res.stdout, res.stdout + res.stderr)

	def test_a_shared_path_holding_a_newline_waits(self) -> None:
		"""One real path README.md<LF>agents.d/x must not split into two soft
		fragments: with the class on, the PR's path list becomes `*`."""
		rc, out = _soft_lease_gate(False, ["README.md\nagents.d/x"], "README.md\nagents.d/x")
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=holder_shares_paths", out)
		self.assertNotIn("soft_paths_merge_clean", out)

	def test_a_non_string_file_name_fails_closed(self) -> None:
		"""A malformed files page must yield `*` (wait), not a jq error that
		the merge-mode gate would treat as pr_files_failed (fail-open)."""
		body = """_safe_gh_jq() { printf '%s' '[[{"filename":5},{"filename":"README.md"}]]'; }
_merge_lease_pr_paths 7; echo "rc=$?"
"""
		res = _Harness({}).lib(body)
		self.assertIn("*\nrc=0", res.stdout, res.stdout + res.stderr)
		off = _Harness({}).lib(body, {"MERGE_LEASE_SOFT_PATHS": "none"})
		self.assertIn("5\nREADME.md\nrc=0", off.stdout, off.stdout + off.stderr)

	def test_unshared_paths_keep_the_old_reason(self) -> None:
		rc, out = _soft_lease_gate(False, ["own.py"], "README.md")
		self.assertEqual(rc, 0, out)
		self.assertIn("reason=no_shared_paths_with_holder soft=", out)

	def test_two_argument_intersection_is_unchanged(self) -> None:
		h = _Harness({})
		body = """_merge_lease_paths_intersect "README.md" "README.md"; echo "a=$?"
_merge_lease_paths_intersect "README.md" "other.py"; echo "b=$?"
_merge_lease_paths_intersect "*" "other.py"; echo "c=$?"
_merge_lease_paths_intersect "" "other.py"; echo "d=$?"
"""
		out = h.lib(body).stdout
		for expected in ("a=0", "b=1", "c=0", "d=1"):
			self.assertIn(expected, out)



# --- Soft probe: holder's current head and base drift (issue #10664) -------

def _drift_edit(repo: Path, name: str, index: int, text: str) -> None:
	lines = (repo / name).read_text(encoding="utf-8").splitlines(keepends=True)
	lines[index] = text
	(repo / name).write_text("".join(lines), encoding="utf-8")


def _drift_repo() -> tuple[Path, dict[str, str]]:
	"""main M0 has README.md and hook.py. Holder H_old branches from M0 and
	edits README line 10 and hook.py line 1; main then moves to M1, which
	edits hook.py line 5; own O branches from M1 and edits README line 1.
	H_stale (README line 1, conflicts with O) and H_cur (README line 10)
	branch from M1. A bare `origin` holds main=M1. Returns (repo, shas)."""
	if shutil.which("git") is None:
		raise unittest.SkipTest("git binary not available in test environment")
	repo = Path(tempfile.mkdtemp(prefix="merge_lease_drift_"))
	_soft_git(repo, "init", "-q", "-b", "main")
	(repo / "README.md").write_text("".join(f"line {i}\n" for i in range(1, 11)), encoding="utf-8")
	(repo / "hook.py").write_text("".join(f"h{i} = {i}\n" for i in range(1, 7)), encoding="utf-8")
	_soft_git(repo, "add", "-A")
	_soft_git(repo, "commit", "-q", "-m", "M0")
	shas = {"M0": _soft_git(repo, "rev-parse", "HEAD")}
	_soft_git(repo, "checkout", "-q", "-b", "holder", "main")
	_drift_edit(repo, "README.md", 9, "holder line\n")
	_drift_edit(repo, "hook.py", 0, "h1 = 100\n")
	_soft_git(repo, "commit", "-q", "-am", "H_old")
	shas["H_old"] = _soft_git(repo, "rev-parse", "HEAD")
	_soft_git(repo, "checkout", "-q", "main")
	_drift_edit(repo, "hook.py", 4, "h5 = 500\n")
	_soft_git(repo, "commit", "-q", "-am", "M1")
	shas["M1"] = _soft_git(repo, "rev-parse", "HEAD")
	for branch, name, index, text in (("own", "O", 0, "own line 1\n"), ("stale", "H_stale", 0, "stale line 1\n"),
			("cur", "H_cur", 9, "current line 10\n")):
		_soft_git(repo, "checkout", "-q", "-b", branch, "main")
		_drift_edit(repo, "README.md", index, text)
		_soft_git(repo, "commit", "-q", "-am", name)
		shas[name] = _soft_git(repo, "rev-parse", "HEAD")
	_soft_git(repo, "checkout", "-q", "own")
	origin = Path(tempfile.mkdtemp(prefix="merge_lease_drift_origin_"))
	_soft_git(origin, "init", "-q", "--bare", "-b", "main")
	_soft_git(repo, "remote", "add", "origin", str(origin))
	_soft_git(repo, "push", "-q", "origin", "main")
	return repo, shas


def _drift_pull_ref(repo: Path, pr: int, sha: str) -> None:
	"""refs/pull/<pr>/head in the bare origin (as GitHub serves it)."""
	_soft_git(repo, "push", "-q", "origin", f"{sha}:refs/pull/{pr}/head")


def _drift_gate(repo: Path, own: str, row_head: str, holder_paths: list[str], own_files: list[str]) -> tuple[int, str]:
	"""Holders 8 (earlier, row head <row_head>) and 7 (own head <own>); run
	7's merge-mode gate in <repo>."""
	now = int(time.time())
	st = {"pulls": [_pull(7), _pull(8)], "files": {"7": own_files}}
	_seed_lease(st, _multi_record([(8, row_head, now + 3600, now - 60, now - 60, holder_paths),
		(7, own, now + 3600, now - 30, now - 30, ["README.md"])]))
	res = _Harness(st).lib(f'cd {str(repo)!r} || exit 9\n_merge_lease_gate 7 main {own} merge; rc=$?; '
		'echo "rc=$rc outcome=$MERGE_LEASE_OUTCOME reason=$MERGE_LEASE_REASON drift=${MERGE_LEASE_SOFT_DRIFT:-0}"',
		{"GIT_CONFIG_NOSYSTEM": "1", MAXH: "3"})
	assert res.returncode == 0, res.stderr
	line = [ln for ln in res.stdout.splitlines() if ln.startswith("rc=")][-1]
	return int(line.split()[0][3:]), res.stdout + res.stderr


def _merge_lease_lines(out: str) -> list[str]:
	return [ln for ln in out.splitlines() if ln.startswith("MERGE_LEASE ")]


class LeaseSoftBaseDrift(unittest.TestCase):
	def test_a_holder_on_an_older_base_proceeds_self_past_base_drift(self) -> None:
		"""The 2026-12-04 case (#10631 against holder #10252): the only shared
		path is README.md (soft); hook.py is combined only because main moved
		past the holder's base, and only the holder edits it."""
		repo, shas = _drift_repo()
		_drift_pull_ref(repo, 8, shas["H_old"])
		rc, out = _drift_gate(repo, shas["O"], shas["H_old"], ["README.md", "hook.py"], ["README.md"])
		self.assertEqual(rc, 0, out)
		self.assertIn("rc=0 outcome=self reason=self drift=1", out)
		lines = _merge_lease_lines(out)
		self.assertTrue(lines, out)
		self.assertRegex(lines[-1], r"mode=merge outcome=proceed reason=self .* holders=2 soft_drift=1$")

	def test_a_holder_on_an_older_base_still_waits_without_the_base_tip(self) -> None:
		"""No readable base tip: the drift filter cannot decide (fail closed)."""
		repo, shas = _drift_repo()
		_soft_git(repo, "remote", "set-url", "origin", str(repo / "missing-origin"))
		rc, out = _drift_gate(repo, shas["O"], shas["H_old"], ["README.md", "hook.py"], ["README.md"])
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=wait reason=holder_shares_paths drift=0", out)
		self.assertNotIn("soft_drift=", out)

	def test_the_probe_uses_the_holders_current_pr_head(self) -> None:
		"""The row head (acquisition) conflicts with O on README line 1; the
		holder's current head only edits line 10."""
		repo, shas = _drift_repo()
		_drift_pull_ref(repo, 8, shas["H_cur"])
		rc, out = _drift_gate(repo, shas["O"], shas["H_stale"], ["README.md"], ["README.md"])
		self.assertEqual(rc, 0, out)
		self.assertIn("rc=0 outcome=self reason=self drift=0", out)
		self.assertNotIn("soft_drift=", out)
		# The scratch ref is deleted after reading.
		self.assertEqual(_soft_git(repo, "for-each-ref", "refs/merge-lease-probe/"), "")

	def test_an_unreadable_holder_head_keeps_the_row_head_result(self) -> None:
		repo, shas = _drift_repo()
		rc, out = _drift_gate(repo, shas["O"], shas["H_stale"], ["README.md"], ["README.md"])
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=wait reason=holder_shares_paths", out)

	def test_a_soft_path_renamed_to_a_hard_path_still_waits_with_the_drift_filter(self) -> None:
		"""Single-holder merge path: the base x holder merge does not combine
		scripts/x.sh, so the rename guard keeps the wait."""
		repo, own, _ = _soft_heads(False)
		_soft_git(repo, "checkout", "-q", "-b", "renamer", "main")
		(repo / "scripts").mkdir()
		_soft_git(repo, "mv", "README.md", "scripts/x.sh")
		_soft_git(repo, "commit", "-q", "-m", "rename")
		holder = _soft_git(repo, "rev-parse", "HEAD")
		origin = Path(tempfile.mkdtemp(prefix="merge_lease_drift_origin_"))
		_soft_git(origin, "init", "-q", "--bare", "-b", "main")
		_soft_git(repo, "remote", "add", "origin", str(origin))
		_soft_git(repo, "push", "-q", "origin", "main")
		_drift_pull_ref(repo, 8, holder)
		st = {"pulls": [_pull(7), _pull(8)], "files": {"7": ["README.md"]}}
		_seed_lease(st, _record(8, paths="README.md\nscripts/x.sh").replace(f"head={'b' * 40}", f"head={holder}"))
		res = _Harness(st).lib(f'cd {str(repo)!r} || exit 9\n_merge_lease_gate 7 main {own} merge; rc=$?; '
			'echo "rc=$rc outcome=$MERGE_LEASE_OUTCOME reason=$MERGE_LEASE_REASON hard=$_PR_PROBE_HARD_COMBINED"',
			{"GIT_CONFIG_NOSYSTEM": "1"})
		self.assertEqual(res.returncode, 0, res.stderr)
		self.assertIn("rc=1 outcome=wait reason=holder_shares_paths hard=scripts/x.sh", res.stdout, res.stdout + res.stderr)
		self.assertNotIn("soft_drift=", res.stdout)

	def test_a_soft_path_renamed_to_a_hard_path_still_waits_when_main_edited_the_soft_path(self) -> None:
		"""The holder renames README.md to scripts/x.sh from M0; main M1 then
		edits README.md and the caller (from M1) edits README.md too. Both the
		own x holder and the base x holder merges combine scripts/x.sh, but the
		caller's edit lands there as well, so the rename guard keeps the wait."""
		if shutil.which("git") is None:
			raise unittest.SkipTest("git binary not available in test environment")
		repo = Path(tempfile.mkdtemp(prefix="merge_lease_drift_rename_"))
		_soft_git(repo, "init", "-q", "-b", "main")
		(repo / "README.md").write_text("".join(f"line {i}\n" for i in range(1, 11)), encoding="utf-8")
		(repo / "shared.py").write_text("x = 1\n", encoding="utf-8")
		_soft_git(repo, "add", "-A")
		_soft_git(repo, "commit", "-q", "-m", "M0")
		_soft_git(repo, "checkout", "-q", "-b", "renamer", "main")
		(repo / "scripts").mkdir()
		_soft_git(repo, "mv", "README.md", "scripts/x.sh")
		_soft_git(repo, "commit", "-q", "-m", "rename")
		holder = _soft_git(repo, "rev-parse", "HEAD")
		_soft_git(repo, "checkout", "-q", "main")
		_drift_edit(repo, "README.md", 4, "main line 5\n")
		_soft_git(repo, "commit", "-q", "-am", "M1")
		_soft_git(repo, "checkout", "-q", "-b", "own", "main")
		_drift_edit(repo, "README.md", 0, "own line 1\n")
		_soft_git(repo, "commit", "-q", "-am", "O")
		own = _soft_git(repo, "rev-parse", "HEAD")
		origin = Path(tempfile.mkdtemp(prefix="merge_lease_drift_origin_"))
		_soft_git(origin, "init", "-q", "--bare", "-b", "main")
		_soft_git(repo, "remote", "add", "origin", str(origin))
		_soft_git(repo, "push", "-q", "origin", "main")
		_drift_pull_ref(repo, 8, holder)
		st = {"pulls": [_pull(7), _pull(8)], "files": {"7": ["README.md"]}}
		_seed_lease(st, _record(8, paths="README.md\nscripts/x.sh").replace(f"head={'b' * 40}", f"head={holder}"))
		res = _Harness(st).lib(f'cd {str(repo)!r} || exit 9\n_merge_lease_gate 7 main {own} merge; rc=$?; '
			'echo "rc=$rc outcome=$MERGE_LEASE_OUTCOME reason=$MERGE_LEASE_REASON hard=$_PR_PROBE_HARD_COMBINED"',
			{"GIT_CONFIG_NOSYSTEM": "1"})
		self.assertEqual(res.returncode, 0, res.stderr)
		self.assertIn("rc=1 outcome=wait reason=holder_shares_paths hard=scripts/x.sh", res.stdout, res.stdout + res.stderr)
		self.assertNotIn("soft_drift=", res.stdout)

	def test_a_drift_path_the_own_pr_lists_is_not_dropped(self) -> None:
		repo, shas = _drift_repo()
		_drift_pull_ref(repo, 8, shas["H_old"])
		rc, out = _drift_gate(repo, shas["O"], shas["H_old"], ["README.md"], ["README.md", "hook.py"])
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=wait reason=holder_shares_paths drift=0", out)
		self.assertNotIn("soft_drift=", out)

	def test_a_later_holders_wait_line_carries_no_earlier_soft_drift(self) -> None:
		"""Holder 8 passes only through a base-drift drop; holder 9 then shares
		a hard path with 7, so 7 waits on 9 and that wait line must not report
		holder 8's soft_drift count."""
		repo, shas = _drift_repo()
		_drift_pull_ref(repo, 8, shas["H_old"])
		now = int(time.time())
		st = {"pulls": [_pull(7), _pull(8), _pull(9)], "files": {"7": ["README.md", "own.py"]}}
		_seed_lease(st, _multi_record([(8, shas["H_old"], now + 3600, now - 90, now - 90, ["README.md", "hook.py"]),
			(9, "c" * 40, now + 3600, now - 60, now - 60, ["own.py"]),
			(7, shas["O"], now + 3600, now - 30, now - 30, ["README.md"])]))
		res = _Harness(st).lib(f'cd {str(repo)!r} || exit 9\n_merge_lease_gate 7 main {shas["O"]} merge; rc=$?; '
			'echo "rc=$rc outcome=$MERGE_LEASE_OUTCOME reason=$MERGE_LEASE_REASON blocker=$MERGE_LEASE_BLOCKER drift=${MERGE_LEASE_SOFT_DRIFT:-0}"',
			{"GIT_CONFIG_NOSYSTEM": "1", MAXH: "3"})
		out = res.stdout + res.stderr
		self.assertEqual(res.returncode, 0, res.stderr)
		self.assertIn("rc=1 outcome=wait reason=holder_shares_paths blocker=9 drift=1", out)
		lines = _merge_lease_lines(out)
		self.assertTrue(lines, out)
		self.assertRegex(lines[-1], r"outcome=wait reason=holder_shares_paths .*blocker=9 holders=3$")
		self.assertNotIn("soft_drift=", out)

	def test_four_argument_intersection_fetches_nothing(self) -> None:
		"""Callers outside the merge-mode lease (update mode, merge train)
		keep the row head and the fail-closed combined-path rule."""
		repo, shas = _drift_repo()
		_drift_pull_ref(repo, 8, shas["H_cur"])
		res = _Harness({}).lib(f'cd {str(repo)!r} || exit 9\n'
			f'_merge_lease_paths_intersect "README.md" "README.md" {shas["O"]} {shas["H_stale"]}; echo "a=$?"\n'
			f'_merge_lease_paths_intersect "README.md" "README.md" {shas["O"]} {shas["H_old"]}; echo "b=$?"\n'
			'echo "cache=$( (set +u; echo "${#_MERGE_LEASE_HOLDER_HEAD_CACHE[@]}") ) drift=${MERGE_LEASE_SOFT_DRIFT:-0}"',
			{"GIT_CONFIG_NOSYSTEM": "1"})
		self.assertIn("a=0\nb=0\ncache=0 drift=0", res.stdout, res.stdout + res.stderr)


# --- Several holders per base (merge-lease Phase 5, Refs #9781) ------------

MAXH = "MERGE_LEASE_MAX_HOLDERS"


def _multi_record(rows: list[tuple[int, str, int, int, int, list[str]]], skips: list[str] | None = None) -> str:
	"""A Phase 5 record. rows: (pr, head, expires, acquired, updated, paths);
	the first row is the primary."""
	primary = rows[0]
	lines = ["merge-lease v1", "state=held", "base=main", f"pr={primary[0]}", f"head={primary[1]}",
		f"expires={max(r[2] for r in rows)}", f"acquired={primary[3]}", f"updated={primary[4]}"]
	lines += [f"skip={s}" for s in skips or []]
	lines += [f"holder={r[0]} head={r[1]} expires={r[2]} acquired={r[3]} updated={r[4]}" for r in rows]
	union: list[str] = []
	for r in rows:
		lines += [f"holder_path={r[0]} {path}" for path in r[5]]
		union += [path for path in r[5] if path not in union]
	return "\n".join(lines + ["paths:"] + union)


def _row(pr: int, paths: list[str], *, expires: int | None = None, acquired: int | None = None) -> tuple[int, str, int, int, int, list[str]]:
	now = int(time.time())
	return (pr, _sha(pr), now + 3600 if expires is None else expires, now - 60 if acquired is None else acquired, now - 60, paths)


def _v1_fields(record: str) -> dict[str, str]:
	"""Parse a record the way the pre-Phase-5 _merge_lease_read did."""
	out = {}
	for key in ("state", "pr", "head", "expires", "acquired", "updated"):
		m = re.search(rf"^{key}=(.*)$", record, re.M)
		out[key] = m.group(1) if m else ""
	out["paths"] = record.split("\npaths:\n", 1)[1] if "\npaths:\n" in record else ""
	return out


def _holders(record: str) -> list[str]:
	return re.findall(r"^holder=(\d+) ", record, re.M)


class MultiHolderLease(unittest.TestCase):
	def test_max_holders_validation(self) -> None:
		h = _Harness({})
		for raw, want, warns in (("abc", "2", True), ("0", "1", False), ("-1", "2", True), ("9", "5", False),
				("2x", "2", True), ("", "2", False), (" ", "2", False), (" 3 ", "3", False), ("1", "1", False),
				("1234", "2", True), ("2;echo x", "2", True)):
			with self.subTest(raw=raw):
				res = h.lib("_merge_lease_max_holders", {MAXH: raw})
				self.assertEqual(res.stdout.strip(), want, res.stderr)
				self.assertEqual("::warning::MERGE_LEASE_MAX_HOLDERS=" in res.stderr, warns, res.stderr)
		res = h.lib("_merge_lease_max_holders", {MAXH: "2;echo x"})
		self.assertIn("MERGE_LEASE_MAX_HOLDERS=2echox is not an integer; using 2", res.stderr)
		# Issue #10124: the shipped default is 2.
		self.assertEqual(h.lib("unset MERGE_LEASE_MAX_HOLDERS; _merge_lease_max_holders").stdout.strip(), "2")

	def test_v1_record_reads_as_one_holder(self) -> None:
		for skips in ([], [f"5:{_sha(5)}"]):
			st: dict = {}
			_seed_lease(st, _record(8, acquired=111, updated=222, paths="a.py\nb.py", skips=skips))
			res = _Harness(st).lib('_merge_lease_read main; echo "rc=$? pr=$MERGE_LEASE_PR count=$MERGE_LEASE_HOLDER_COUNT"; '
				'printf "ROWS<%s>\\nPATHS<%s>\\n" "$MERGE_LEASE_HOLDER_ROWS" "$MERGE_LEASE_HOLDER_PATHS"')
			self.assertIn("rc=0 pr=8 count=1", res.stdout, res.stderr)
			self.assertRegex(res.stdout, r"ROWS<8 b{40} \d+ 111 222>")
			self.assertIn("PATHS<8\ta.py\n8\tb.py>", res.stdout)

	def test_n1_and_n2_write_the_same_bytes_for_one_holder(self) -> None:
		for state, pr in (({"pulls": [_pull(7)], "files": {"7": ["a.py"]}}, 7), (None, 8)):
			if state is None:
				state = {"pulls": [_pull(8)], "files": {"8": ["shared.py"]}}
				_seed_lease(state, _record(8, acquired=int(time.time()) - 60))
			one = _Harness(json.loads(json.dumps(state)))
			two = _Harness(json.loads(json.dumps(state)))
			rc1, out1 = _gate(one, pr, "update")
			rc2, out2 = _gate(two, pr, "update", {MAXH: "2"})
			self.assertEqual((rc1, rc2), (0, 0), out1 + out2)
			self.assertEqual(_stable_record(one.record()), _stable_record(two.record()))
			self.assertNotIn("holders=", out1 + out2)
			self.assertEqual(_stable_calls(one.calls), _stable_calls(two.calls))

	def test_two_disjoint_prs_both_hold(self) -> None:
		st = {"pulls": [_pull(7), _pull(8)], "files": {"7": ["own.py"]}}
		_seed_lease(st, _record(8, paths="shared.py", acquired=int(time.time()) - 60).replace(f"head={'b' * 40}", f"head={_sha(8)}"))
		h = _Harness(st)
		rc, out = _gate(h, 7, "update", {MAXH: "2"})
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=acquired", out)
		self.assertIn("holders=2", out)
		rec = h.record()
		self.assertEqual(_holders(rec), ["8", "7"])
		self.assertIn("holder_path=8 shared.py\nholder_path=7 own.py\npaths:\nshared.py\nown.py", rec)
		old = _v1_fields(rec)
		self.assertEqual((old["state"], old["pr"], old["paths"]), ("held", "8", "shared.py\nown.py"))
		expires = [int(x) for x in re.findall(r"^holder=\d+ head=\S* expires=(\d+)", rec, re.M)]
		self.assertEqual(int(old["expires"]), max(expires))
		self.assertNotIn("ai:merge-lease-wait", h.state.get("labels", {}).get("7", []))

	def test_unset_default_grants_a_second_disjoint_holder(self) -> None:
		"""Issue #10124: with the variable unset, a newcomer whose paths are
		disjoint from the live holder's becomes the second holder."""
		st = {"pulls": [_pull(7), _pull(8)], "files": {"7": ["own.py"]}}
		_seed_lease(st, _record(8, paths="shared.py", acquired=int(time.time()) - 60).replace(f"head={'b' * 40}", f"head={_sha(8)}"))
		h = _Harness(st)
		del h.env[MAXH]
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=acquired", out)
		self.assertIn("holders=2", out)
		self.assertEqual(_holders(h.record()), ["8", "7"])

	def test_unset_default_overlapping_newcomer_waits(self) -> None:
		"""Issue #10124: with the variable unset, a newcomer that shares a path
		with the live holder waits on it and the record is not rewritten."""
		st = {"pulls": [_pull(7), _pull(8)], "files": {"7": ["own.py", "shared.py"]}}
		_seed_lease(st, _record(8, paths="shared.py", acquired=int(time.time()) - 60).replace(f"head={'b' * 40}", f"head={_sha(8)}"))
		h = _Harness(st)
		del h.env[MAXH]
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=wait reason=holder_shares_paths blocker=8", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_explicit_one_keeps_single_holder_lease(self) -> None:
		"""Issue #10124: MERGE_LEASE_MAX_HOLDERS=1 restores the single-holder
		lease: a disjoint newcomer waits on the holder."""
		st = {"pulls": [_pull(7), _pull(8)], "files": {"7": ["own.py"]}}
		_seed_lease(st, _record(8, paths="shared.py", acquired=int(time.time()) - 60).replace(f"head={'b' * 40}", f"head={_sha(8)}"))
		h = _Harness(st)
		del h.env[MAXH]
		rc, out = _gate(h, 7, "update", {MAXH: "1"})
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=wait reason=held blocker=8", out)
		self.assertNotIn("holders=", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_overlapping_newcomer_waits_on_the_holder_it_shares_with(self) -> None:
		st = {"pulls": [_pull(7), _pull(8), _pull(9)], "files": {"7": ["b.py"]}}
		_seed_lease(st, _multi_record([_row(8, ["a.py"]), _row(9, ["b.py"])]))
		h = _Harness(st)
		rc, out = _gate(h, 7, "update", {MAXH: "3"})
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=wait reason=holder_shares_paths blocker=9", out)
		self.assertIn("holder=8 blocker=9 holders=2\n", out)
		self.assertEqual(_metrics(out)[0]["holder"], "9")
		self.assertIn("ai:merge-lease-wait", h.state["labels"]["7"])
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_newcomer_at_the_cap_waits_held_on_the_primary(self) -> None:
		st = {"pulls": [_pull(7), _pull(8), _pull(9)], "files": {"7": ["c.py"]}}
		_seed_lease(st, _multi_record([_row(8, ["a.py"]), _row(9, ["b.py"])]))
		rc, out = _gate(_Harness(st), 7, "update", {MAXH: "2"})
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=wait reason=held blocker=8", out)

	def test_merge_mode_checks_every_holder(self) -> None:
		def run(pr: int, files: list[str]) -> tuple[int, str]:
			st = {"pulls": [_pull(7), _pull(8), _pull(9)], "files": {str(pr): files}}
			_seed_lease(st, _multi_record([_row(8, ["a.py"]), _row(9, ["b.py"])]))
			return _gate(_Harness(st), pr, "merge")
		rc, out = run(7, ["c.py"])
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=no_overlap reason=no_shared_paths_with_holder", out)
		rc, out = run(7, ["b.py"])
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=holder_shares_paths blocker=9", out)
		rc, out = run(9, ["b.py"])
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=self", out)

	def test_holder_that_grew_onto_an_earlier_holder_waits_in_merge_mode(self) -> None:
		def run(pr: int, files: dict[str, list[str]], fail: list[str] | None = None, env: dict[str, str] | None = None) -> tuple[int, str, _Harness]:
			st = {"pulls": [_pull(8), _pull(9)], "files": files}
			if fail:
				st["fail"] = fail
			_seed_lease(st, _multi_record([_row(8, ["a.py"]), _row(9, ["b.py"])]))
			h = _Harness(st)
			rc, out = _gate(h, pr, "merge", env)
			return rc, out, h
		rc, out, h = run(9, {"9": ["a.py", "b.py"]})
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=wait reason=holder_shares_paths blocker=8", out)
		self.assertEqual(_metrics(out)[0]["holder"], "8")
		# A holder is not labelled: the tick never grants a live holder and the
		# sweep skips labelled PRs, so the label would strand it.
		self.assertNotIn("ai:merge-lease-wait", h.state.get("labels", {}).get("9", []))
		# The earlier holder proceeds without a files read, so they never deadlock.
		# Issue #10612: the review path hands the gate the freshness check's
		# file list (as _pr_base_fresh_for_merge does), which the `.claude`
		# live-copy hold reuses, so the gate still reads no files.
		rc, out, h = run(8, {"8": ["a.py", "b.py"]}, env={"PR_BASE_FRESHNESS_PR_PATHS_FOR": "8", "PR_BASE_FRESHNESS_PR_PATHS": "a.py\nb.py"})
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=self", out)
		self.assertFalse(any("pulls/8/files" in c for c in h.calls), h.calls)
		# An unreadable files list fails open as before.
		rc, out, _ = run(9, {}, fail=["pulls/9/files"])
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=self", out)

	def test_renewal_keeps_the_recorded_paths_when_the_files_read_fails(self) -> None:
		st = {"pulls": [_pull(8), _pull(9)], "fail": ["pulls/9/files"]}
		_seed_lease(st, _multi_record([_row(8, ["a.py"]), _row(9, ["b.py"])]))
		h = _Harness(st)
		rc, out = _gate(h, 9, "update", {MAXH: "2"})
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=renewed", out)
		rec = h.record()
		self.assertIn("holder_path=8 a.py\nholder_path=9 b.py\npaths:\na.py\nb.py", rec)

	def test_queue_walk_passes_over_a_waiter_that_overlaps_a_holder(self) -> None:
		def run(waiter_files: list[str]) -> tuple[int, str]:
			st = {"pulls": [_pull(5), _pull(7), _pull(8)], "labels": {"5": [WAIT]}, "files": {"5": waiter_files, "7": ["c.py"]}}
			_seed_lease(st, _record(8, paths="a.py"))
			return _gate(_Harness(st), 7, "update", {MAXH: "2"})
		rc, out = run(["a.py"])
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=acquired", out)
		rc, out = run(["d.py"])
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=wait reason=queued_behind blocker=5", out)

	def test_lost_race_re_decides_on_the_winning_record(self) -> None:
		st = {"pulls": [_pull(7), _pull(8), _pull(9)], "files": {"7": ["b.py"]}}
		_seed_lease(st, _record(8, paths="a.py"))
		winner = "d" * 40
		st["commits"][winner] = {"message": _multi_record([_row(8, ["a.py"]), _row(9, ["b.py"])]), "tree": "f" * 40, "parents": ["c" * 40]}
		st["move_ref_on_patch"] = {REF: [winner]}
		h = _Harness(st)
		rc, out = _gate(h, 7, "update", {MAXH: "3"})
		self.assertEqual(rc, 1, out)
		self.assertEqual([(r["event"], r["reason"]) for r in _metrics(out)], [("retry", "lost_race"), ("wait", "holder_shares_paths")])
		self.assertIn("blocker=9", out)
		self.assertEqual(h.state["refs"][REF], winner)
		self.assertEqual(_holders(h.record()), ["8", "9"])

	def test_n1_with_a_leftover_two_holder_record(self) -> None:
		rows = [_row(8, ["a.py"]), _row(9, ["b.py"], expires=int(time.time()) + 120)]
		st = {"pulls": [_pull(7), _pull(8), _pull(9)], "files": {"7": ["c.py"], "9": ["b.py"]}}
		_seed_lease(st, _multi_record(rows))
		rc, out = _gate(_Harness(json.loads(json.dumps(st))), 7, "update")
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=wait reason=held blocker=8", out)
		h = _Harness(st)
		rc, out = _gate(h, 9, "update")
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=renewed", out)
		rec = h.record()
		self.assertIn(f"holder=8 head={_sha(8)} expires={rows[0][2]} acquired={rows[0][3]}", rec)
		nine = int(re.search(r"^holder=9 head=\S* expires=(\d+)", rec, re.M).group(1))
		self.assertGreater(nine, int(time.time()) + 3600)

	def test_expired_primary_is_replaced_by_the_oldest_acquired_holder(self) -> None:
		now = int(time.time())
		st: dict = {}
		_seed_lease(st, _multi_record([_row(8, ["a.py"], expires=now - 5), _row(9, ["b.py"], acquired=now - 100),
			_row(10, ["c.py"], acquired=now - 500)]))
		res = _Harness(st).lib('_merge_lease_read main; echo "pr=$MERGE_LEASE_PR count=$MERGE_LEASE_HOLDER_COUNT acquired=$MERGE_LEASE_ACQUIRED"; '
			'_merge_lease_is_held && echo held; _merge_lease_holder_paths 9')
		self.assertIn(f"pr=10 count=2 acquired={now - 500}\nheld\nb.py", res.stdout, res.stderr)

	def test_malformed_holder_lines_are_dropped(self) -> None:
		rec = _multi_record([_row(8, ["a.py"]), _row(9, ["b.py"])]).replace("holder=9 head=", "holder=9 hed=")
		st: dict = {}
		_seed_lease(st, rec)
		res = _Harness(st).lib('_merge_lease_read main; echo "count=$MERGE_LEASE_HOLDER_COUNT pr=$MERGE_LEASE_PR"')
		self.assertIn("count=1 pr=8", res.stdout, res.stderr)

	def test_a_path_that_could_forge_a_line_fails_closed(self) -> None:
		h = _Harness({})
		res = h.lib('_merge_lease_paths_record_form $\'a.py\\r\' 200; _merge_lease_paths_record_form "*x" 200; '
			'_merge_lease_paths_record_form "" 200; _merge_lease_paths_record_form $\'a\\nb\\nc\' 2; _merge_lease_paths_record_form "a.py" 200')
		self.assertEqual(res.stdout, "*\n*\n*\n*\na.py\n", res.stderr)


class MultiHolderTick(unittest.TestCase):
	def test_closed_secondary_is_released_and_the_primary_keeps_its_own_expiry(self) -> None:
		rows = [_row(4, ["a.py"], expires=int(time.time()) + 1800), _row(6, ["b.py"])]
		st = {"pulls": [_pull(4)], "closed": [6]}
		_seed_lease(st, _multi_record(rows))
		_gates_ok(st, 4)
		h, out = _p2_tick(st, env={MAXH: "2"})
		self.assertRegex(out, r"MERGE_LEASE pr=6 base=main mode=tick outcome=released reason=holder_closed held_s=\d+ merged=false\n")
		self.assertIn("MERGE_LEASE_QUEUE base=main holder=4 held_s=", out)
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_open holders=1\n", out)
		rec = h.record()
		self.assertEqual(_holders(rec), [])
		old = _v1_fields(rec)
		self.assertEqual((old["pr"], old["expires"], old["paths"]), ("4", str(rows[0][2]), "a.py"))

	def test_released_primary_promotes_the_oldest_acquired_holder(self) -> None:
		now = int(time.time())
		st = {"pulls": [_pull(6), _pull(7)], "closed": [4]}
		_seed_lease(st, _multi_record([_row(4, ["a.py"]), _row(6, ["b.py"], acquired=now - 100), _row(7, ["c.py"], acquired=now - 500)]))
		_gates_ok(st, 6, 7)
		h, out = _p2_tick(st, env={MAXH: "3"})
		self.assertIn("pr=4 base=main mode=tick outcome=released reason=holder_closed", out)
		rec = h.record()
		self.assertEqual(_v1_fields(rec)["pr"], "7")
		self.assertEqual(_holders(rec), ["7", "6"])
		self.assertIn("paths:\nc.py\nb.py", rec)

	def test_grants_a_disjoint_waiter_and_skips_an_overlapping_one(self) -> None:
		st = {"pulls": [_pull(4), _pull(5), _pull(6)], "labels": {"5": [WAIT], "6": [WAIT]},
			"files": {"5": ["a.py"], "6": ["b.py"]}}
		_seed_lease(st, _record(4, paths="a.py").replace(f"head={'b' * 40}", f"head={_sha(4)}"))
		_gates_ok(st, 4, 5, 6)
		h, out = _p2_tick(st, env={MAXH: "2"})
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=holder_shares_paths blocker=4\n", out)
		self.assertIn("MERGE_LEASE pr=6 base=main mode=tick outcome=granted reason=first_in_queue queue_len=2 holders=2\n", out)
		# Waiter 5 overlaps a holder and keeps its label, so it stays queued.
		self.assertRegex(out, r"MERGE_LEASE_QUEUE base=main holder=4 held_s=\S+ waiters=1 order=5\n")
		self.assertIn(WAIT, h.state["labels"]["5"])
		self.assertNotIn(WAIT, h.state["labels"]["6"])
		rec = h.record()
		self.assertEqual(_holders(rec), ["4", "6"])
		self.assertTrue(any("pr_number=6" in " ".join(d) for d in h.state.get("dispatched", [])))
		self.assertIn(("skipped", "5", "holder_shares_paths", "4"), [(r["event"], r["pr"], r["reason"], r["holder"]) for r in _metrics(out)])

	def test_revoking_one_holder_keeps_the_other(self) -> None:
		st = {"pulls": [dict(_pull(4), draft=True), _pull(6)]}
		_seed_lease(st, _multi_record([_row(4, ["a.py"]), _row(6, ["b.py"])]))
		_gates_ok(st, 6)
		h, out = _p2_tick(st, env={MAXH: "2"})
		self.assertRegex(out, r"MERGE_LEASE pr=4 base=main mode=tick outcome=released reason=revoked_draft held_s=\d+ merged=false\n")
		self.assertIn("pr=6 base=main mode=tick outcome=held reason=holder_open holders=1", out)
		rec = h.record()
		self.assertEqual(_v1_fields(rec)["pr"], "6")
		self.assertEqual(_skips(rec), [f"4:{_sha(4)}:revoked_draft"])

	def test_free_lease_with_two_slots_grants_two_disjoint_waiters(self) -> None:
		st = {"pulls": [_pull(5), _pull(6)], "labels": {"5": [WAIT], "6": [WAIT]}, "files": {"5": ["a.py"], "6": ["b.py"]}}
		_seed_lease(st, _record(3, state="released", paths=""))
		_gates_ok(st, 5, 6)
		h, out = _p2_tick(st, env={MAXH: "2"})
		self.assertIn("pr=5 base=main mode=tick outcome=granted reason=first_in_queue queue_len=2 holders=1", out)
		self.assertIn("pr=6 base=main mode=tick outcome=granted reason=first_in_queue queue_len=1 holders=2", out)
		self.assertRegex(out, r"MERGE_LEASE_QUEUE base=main holder=5 held_s=\d+ waiters=0 order=-\n")
		self.assertEqual(_holders(h.record()), ["5", "6"])

	def test_lost_race_on_a_secondary_release_stops_the_base(self) -> None:
		st = {"pulls": [_pull(4)], "closed": [6], "labels": {}}
		_seed_lease(st, _multi_record([_row(4, ["a.py"]), _row(6, ["b.py"])]))
		_gates_ok(st, 4)
		winner = "d" * 40
		st["commits"][winner] = {"message": _record(8), "tree": "f" * 40, "parents": ["c" * 40]}
		st["move_ref_on_patch"] = {REF: winner}
		h, out = _p2_tick(st, env={MAXH: "2"})
		self.assertIn("pr=6 base=main mode=tick outcome=lost_race reason=holder_closed", out)
		self.assertNotIn("dispatched", h.state)
		self.assertEqual(h.state["refs"][REF], winner)

	def test_n1_tick_keeps_the_single_holder_path(self) -> None:
		pulls = [_pull(5)]
		labels = {"5": [WAIT]}
		st = {"pulls": pulls, "labels": labels, "files": {"5": ["a"]}, "closed": [4]}
		_seed_lease(st, _record(4))
		_gates_ok(st, 5)
		_, out = _p2_tick(st)
		self.assertNotIn("holders=", out)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted reason=first_in_queue queue_len=1\n", out)


HOLD_DEFAULT = "ai:needs-human,ai:security-pass-failed,ai:review-blocked,ai:scope-blocked"


class LeaseHoldLabels(unittest.TestCase):
	"""Refs #9969: a hold label (MERGE_LEASE_HOLD_LABELS) makes a waiter or a
	holder ineligible at once, from the listing the tick already read."""

	def _free(self, hold: str = "ai:needs-human") -> dict:
		st = {"pulls": [_pull(5), _pull(6)], "labels": {"5": [WAIT, hold], "6": [WAIT]}, "files": {"5": ["a"], "6": ["b"]}}
		_seed_lease(st, _record(3, state="released", paths=""))
		_gates_ok(st, 5, 6)
		return st

	def _holder(self, hold: str = "ai:security-pass-failed") -> dict:
		st = {"pulls": [_pull(4)], "labels": {"4": [hold]}}
		_seed_lease(st, _record(4))
		_head_gate(st, _sha(4))
		return st

	def _assert_waiter_skipped(self, h: _Harness, out: str) -> None:
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=hold_label\n", out)
		self.assertIn("MERGE_LEASE pr=6 base=main mode=tick outcome=granted reason=first_in_queue", out)
		self.assertNotIn(WAIT, h.state["labels"]["5"], "a hold-labelled waiter is unlabelled")
		self.assertIn("pr=6", h.record())
		rows = [(r["event"], r["pr"], r["reason"], r["holder"]) for r in _metrics(out)]
		self.assertIn(("skipped", "5", "hold_label", "-"), rows)
		self.assertEqual(_skips(h.record()), [], "a grant-time skip is not stored")
		joined = " ".join(h.calls)
		self.assertIn(f"{_sha(6)}/statuses", joined)
		self.assertNotIn(f"{_sha(5)}/statuses", joined, "a hold label costs no API read")

	def test_hold_labelled_waiter_is_skipped_for_the_next_one(self) -> None:
		h, out = _p2_tick(self._free())
		self._assert_waiter_skipped(h, out)

	def test_hold_label_match_is_case_insensitive(self) -> None:
		h, out = _p2_tick(self._free("AI:Needs-Human"))
		self._assert_waiter_skipped(h, out)

	def test_every_default_hold_label_skips_a_waiter(self) -> None:
		for hold in HOLD_DEFAULT.split(","):
			h, out = _p2_tick(self._free(hold))
			self.assertIn("pr=5 base=main mode=tick outcome=skipped reason=hold_label\n", out, hold)

	def test_hold_labelled_holder_is_revoked(self) -> None:
		h, out = _p2_tick(self._holder())
		self.assertRegex(out, r"MERGE_LEASE pr=4 base=main mode=tick outcome=released reason=revoked_hold_label held_s=(\d+|-) merged=false\n")
		rec = h.record()
		self.assertIn("state=released", rec)
		self.assertEqual(_skips(rec), [f"4:{_sha(4)}:revoked_hold_label"])
		self.assertIn(("released", "revoked_hold_label"), [(r["event"], r["reason"]) for r in _metrics(out)])
		self.assertNotIn("statuses", " ".join(h.calls), "a hold label costs no API read")

	def test_off_switch_restores_the_old_behaviour(self) -> None:
		for value in ("none", "", " OFF ", "none,", " NONE , OFF "):
			env = {"MERGE_LEASE_HOLD_LABELS": value}
			h, out = _p2_tick(self._free(), env=env)
			self.assertIn("pr=5 base=main mode=tick outcome=granted", out, repr(value))
			self.assertNotIn("hold_label", out)
			h, out = _p2_tick(self._holder(), env=env)
			self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_open\n", out, repr(value))
			self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_custom_list_replaces_the_default(self) -> None:
		env = {"MERGE_LEASE_HOLD_LABELS": " custom:hold , "}
		h, out = _p2_tick(self._free(), env=env)
		self.assertIn("pr=5 base=main mode=tick outcome=granted", out)
		h, out = _p2_tick(self._free("custom:hold"), env=env)
		self._assert_waiter_skipped(h, out)

	def test_the_wait_label_is_never_a_hold_label(self) -> None:
		h, out = _p2_tick(self._free(), env={"MERGE_LEASE_HOLD_LABELS": f"{WAIT},AI:MERGE-LEASE-WAIT"})
		self.assertIn("pr=5 base=main mode=tick outcome=granted", out)
		self.assertNotIn("hold_label", out)

	def test_revocation_switch_off_keeps_a_hold_labelled_holder(self) -> None:
		h, out = _p2_tick(self._holder(), env={"MERGE_LEASE_REVOKE_ENABLED": "false"})
		self.assertIn("outcome=held reason=holder_open", out)
		self.assertNotIn("hold_label", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)
		self.assertFalse(any("-X PATCH" in c or "-X POST" in c for c in h.calls), h.calls)

	def test_revocation_switch_off_grants_a_hold_labelled_waiter(self) -> None:
		h, out = _p2_tick(self._free(), env={"MERGE_LEASE_REVOKE_ENABLED": "false"})
		self.assertIn("pr=5 base=main mode=tick outcome=granted", out)

	def test_no_extra_api_calls_without_a_hold_label(self) -> None:
		def free() -> dict:
			st = {"pulls": [_pull(5)], "labels": {"5": [WAIT, "other"]}, "files": {"5": ["a"]}}
			_seed_lease(st, _record(3, state="released", paths=""))
			_gates_ok(st, 5)
			return st

		def holder() -> dict:
			st = {"pulls": [_pull(4)], "labels": {"4": ["other"]}}
			_seed_lease(st, _record(4))
			_head_gate(st, _sha(4))
			return st

		for build in (free, holder):
			on, out_on = _p2_tick(build())
			off, out_off = _p2_tick(build(), env={"MERGE_LEASE_HOLD_LABELS": "none"})
			self.assertNotIn("hold_label", out_on)
			self.assertEqual(_stable_calls(on.calls), _stable_calls(off.calls), build.__name__)

	def test_multi_holder_revokes_a_hold_labelled_secondary(self) -> None:
		st = {"pulls": [_pull(4), _pull(6)], "labels": {"6": ["ai:review-blocked"]}}
		_seed_lease(st, _multi_record([_row(4, ["a.py"]), _row(6, ["b.py"])]))
		_gates_ok(st, 4, 6)
		h, out = _p2_tick(st, env={MAXH: "2"})
		self.assertRegex(out, r"MERGE_LEASE pr=6 base=main mode=tick outcome=released reason=revoked_hold_label held_s=\d+ merged=false\n")
		self.assertIn("pr=4 base=main mode=tick outcome=held reason=holder_open holders=1", out)
		self.assertEqual(_skips(h.record()), [f"6:{_sha(6)}:revoked_hold_label"])

	def test_multi_holder_skips_a_hold_labelled_waiter(self) -> None:
		st = {"pulls": [_pull(5), _pull(6)], "labels": {"5": [WAIT, "ai:scope-blocked"], "6": [WAIT]},
			"files": {"5": ["a.py"], "6": ["b.py"]}}
		_seed_lease(st, _record(3, state="released", paths=""))
		_gates_ok(st, 5, 6)
		h, out = _p2_tick(st, env={MAXH: "2"})
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=hold_label\n", out)
		self.assertIn("pr=6 base=main mode=tick outcome=granted reason=first_in_queue", out)
		self.assertNotIn(WAIT, h.state["labels"]["5"])
		self.assertEqual(_holders(h.record()) or [_v1_fields(h.record())["pr"]], ["6"])


class LeaseQueueSnapshot(unittest.TestCase):
	"""Merge-lease parallel merges Phase 1 steps 1.2-1.3 (Refs #9781): the
	queue order is exposed and logged once per lease ref, with no API call."""

	def test_queue_first_sets_the_order_and_keeps_its_output(self) -> None:
		pulls = json.dumps([dict(_pull(n, head_ref=FM if n == 12 else None), labels=[{"name": WAIT}] if n != 7 else [])
			for n in (5, 7, 9, 12)])
		body = ('first="$(_merge_lease_queue_first "${PULLS}" "")"; _merge_lease_queue_first "${PULLS}" "" "" 9 >/dev/null; '
			'echo "first=$first len=$MERGE_LEASE_QUEUE_LEN prs=$MERGE_LEASE_QUEUE_PRS order=$(_merge_lease_queue_order "${PULLS}")"')
		res = _Harness({}).lib(body, {"PULLS": pulls})
		self.assertIn("first=12 len=2 prs=12,5 order=12,5,9", res.stdout, res.stderr)
		empty = _Harness({}).lib('_merge_lease_queue_first "[]" "" >/dev/null; echo "len=$MERGE_LEASE_QUEUE_LEN prs=<$MERGE_LEASE_QUEUE_PRS> order=<$(_merge_lease_queue_order "[]")>"')
		self.assertIn("len=0 prs=<> order=<>", empty.stdout, empty.stderr)

	def test_held_tick_logs_one_queue_line_without_the_holder(self) -> None:
		pulls = [_pull(4), _pull(5), _pull(6)]
		labels = {"4": [WAIT], "5": [WAIT], "6": [WAIT]}
		st = {"pulls": pulls, "labels": labels}
		_seed_lease(st, _record(4, acquired=int(time.time()) - 120))
		_gates_ok(st, 4)
		h, out = _p2_tick(st)
		queue = [ln for ln in out.splitlines() if ln.startswith("MERGE_LEASE_QUEUE ")]
		self.assertEqual(len(queue), 1, out)
		self.assertRegex(queue[0], r"^MERGE_LEASE_QUEUE base=main holder=4 held_s=\d+ waiters=2 order=5,6$")
		self.assertFalse(any("-X PATCH" in c or "-X POST" in c for c in h.calls), h.calls)

	def test_free_lease_without_waiters_logs_an_empty_queue(self) -> None:
		st = {"pulls": [_pull(5)]}
		_seed_lease(st, _record(3, state="released", paths=""))
		_, out = _p2_tick(st)
		self.assertIn("MERGE_LEASE_QUEUE base=main holder=- held_s=- waiters=0 order=-\n", out)

	def test_ineligible_waiter_unlabelled_this_tick_leaves_the_order(self) -> None:
		st = {"pulls": [dict(_pull(5), title="[skip ai]"), _pull(6), _pull(7)], "labels": {"5": [WAIT], "6": [WAIT], "7": [WAIT]},
			"files": {"6": ["a"]}}
		_seed_lease(st, _record(3, state="released", paths=""))
		_gates_ok(st, 6, 7)
		_, out = _p2_tick(st)
		self.assertIn("MERGE_LEASE pr=6 base=main mode=tick outcome=granted reason=first_in_queue queue_len=2\n", out)
		self.assertRegex(out, r"MERGE_LEASE_QUEUE base=main holder=6 held_s=\d+ waiters=1 order=7\n")

	def test_library_without_the_queue_helper_keeps_the_old_grant_line(self) -> None:
		st = {"pulls": [_pull(5)], "labels": {"5": [WAIT]}, "files": {"5": ["a"]}, "closed": [4]}
		_seed_lease(st, _record(4))
		_gates_ok(st, 5)
		h = _Harness(st)
		res = h.train_fn('unset -f _merge_lease_queue_order\n_mt_merge_lease_tick "${PRS_JSONL}" ""',
			{"PRS_JSONL": _p2_jsonl(st["pulls"], st["labels"])})
		out = res.stdout + res.stderr
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted reason=first_in_queue\n", out)
		self.assertNotIn("MERGE_LEASE_QUEUE", out)


class MultiHolderWiring(unittest.TestCase):
	def test_max_holders_switch_reaches_every_lease_path(self) -> None:
		line = "MERGE_LEASE_MAX_HOLDERS: ${{ vars.MERGE_LEASE_MAX_HOLDERS || '2' }}"
		# Issue #10017: two of REVIEW's hits are the single-issue security pass
		# gates (codex-agent and deterministic skip), lease readers without the
		# soft-path list; they follow MERGE_LEASE_ENABLED, and only those two may.
		# Issue #12257: so does the read-only "Pre-merge .claude live-copy check".
		gate_before = "MERGE_LEASE_ENABLED: ${{ vars."
		for wf, expected, before in ((REVIEW, 6, ("MERGE_LEASE_SOFT_PATHS: ${{ vars.", gate_before)), (POLL, 4, "MERGE_LEASE_SOFT_PATHS: ${{ vars."),
				(CLOSE, 1, "MERGE_LEASE_SOFT_PATHS: ${{ vars."), (SWEEP, 2, ("MERGE_LEASE_SOFT_PATHS: ${{ vars.", "MERGE_LEASE_PRIORITY_HEAD_PREFIXES: ${{ vars."))):
			# The sweep has two lease steps (issue #10078): the enumerate step
			# ends with SOFT_PATHS, the final-CI step pins SOFT_PATHS: none after
			# MAX_HOLDERS, so its MAX_HOLDERS follows PRIORITY_HEAD_PREFIXES.
			lines = wf.read_text().splitlines()
			hits = [i for i, ln in enumerate(lines) if ln.strip() == line]
			self.assertEqual(len(hits), expected, wf.name)
			for i in hits:
				self.assertTrue(lines[i - 1].strip().startswith(before), f"{wf.name}:{i + 1}")
				self.assertEqual(len(lines[i]) - len(lines[i].lstrip()), len(lines[i - 1]) - len(lines[i - 1].lstrip()))
			if wf == REVIEW:
				self.assertEqual(sum(lines[i - 1].strip().startswith(gate_before) for i in hits), 3, wf.name)
		lib_text = LIB.read_text()
		self.assertIn("${MERGE_LEASE_MAX_HOLDERS:-2}", lib_text)
		# Issue #10124: the workflow default, the script default and the
		# non-integer fallback are one value.
		script_default = re.findall(r"\$\{MERGE_LEASE_MAX_HOLDERS:-(\d)\}", lib_text)
		fallback = re.findall(r"MERGE_LEASE_MAX_HOLDERS=\$\{lease_mh_shown\} is not an integer; using (\d)", lib_text)
		self.assertEqual(script_default, ["2"])
		self.assertEqual(fallback, ["2"])
		for wf in (REVIEW, POLL, CLOSE, SWEEP):
			wf_defaults = re.findall(r"MERGE_LEASE_MAX_HOLDERS: \$\{\{ vars\.MERGE_LEASE_MAX_HOLDERS \|\| '(\d)' \}\}", wf.read_text())
			self.assertTrue(wf_defaults, wf.name)
			self.assertEqual(set(wf_defaults), set(script_default), wf.name)



# --- Holders kept while their runs are queued (issue #9983) ---------------

def _iso(age_s: int) -> str:
	return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - age_s))


REVIEW_WF = "Internal: AI Review & Autofix"


def _dispatch_run(pr: int, *, run_id: int = 31, status: str = "queued", age_s: int = 600) -> dict:
	"""The sweep's review dispatch: runs on the default branch, titled for its PR."""
	return {"id": run_id, "name": f"{REVIEW_WF} [pr:{pr}]", "display_title": f"{REVIEW_WF} [pr:{pr}]", "status": status,
		"event": "workflow_dispatch", "head_branch": "main", "head_sha": "9" * 40,
		"path": ".github/workflows/internal-review.yml", "created_at": _iso(age_s)}


def _head_review_run(*, status: str = "queued", age_s: int = 600) -> dict:
	return {"id": 21, "name": REVIEW_WF, "status": status, "event": "pull_request", "created_at": _iso(age_s)}


def _calls_with(h: _Harness, needle: str) -> int:
	return sum(needle in c for c in h.calls)


class HolderRunsActive(unittest.TestCase):
	_holder = LeaseRevocation._holder

	def test_pending_head_gate_holder_with_a_queued_review_run_is_held(self) -> None:
		h, out = _p2_tick(self._holder(gate=None, updated=OLD, extra={"runs": {_sha(4): [_head_review_run()]}}))
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_runs_active\n", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)
		self.assertIn(("held", "holder_runs_active"), [(r["event"], r["reason"]) for r in _metrics(out)])

	def test_pending_head_gate_holder_without_runs_is_revoked(self) -> None:
		h, out = _p2_tick(self._holder(gate=None, updated=OLD))
		self.assertRegex(out, r"outcome=released reason=revoked_no_head_gate held_s=\S+ merged=false\n")
		self.assertEqual(_skips(h.record()), [f"4:{_sha(4)}:revoked_no_head_gate"])

	def test_idle_holder_with_a_queued_review_dispatch_run_is_held(self) -> None:
		h, out = _p2_tick(self._holder(updated=OLD, extra={"active_runs": [_dispatch_run(4)]}))
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_runs_active\n", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_idle_holder_without_dispatch_run_is_revoked_idle(self) -> None:
		# A dispatch for another PR, and one on a non-default branch, do not count.
		other = dict(_dispatch_run(4, run_id=32), head_branch="feature")
		h, out = _p2_tick(self._holder(updated=OLD, extra={"active_runs": [_dispatch_run(5), other]}))
		self.assertIn("outcome=released reason=revoked_idle", out)
		self.assertEqual(_skips(h.record()), [f"4:{_sha(4)}:revoked_idle"])

	def test_an_in_progress_run_on_the_head_in_the_listing_keeps_the_holder(self) -> None:
		run = {"id": 33, "name": "Deploy", "status": "in_progress", "event": "push", "head_branch": "ai/issue-4",
			"head_sha": _sha(4), "path": ".github/workflows/deploy.yml", "created_at": _iso(60)}
		h, out = _p2_tick(self._holder(updated=OLD, extra={"active_runs": [run]}))
		self.assertIn("outcome=held reason=holder_runs_active", out)

	def test_an_unreadable_listing_keeps_the_holder(self) -> None:
		h, out = _p2_tick(self._holder(updated=OLD, extra={"fail": ["actions/runs?status="]}))
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_open\n", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_wedged_queued_run_does_not_keep_the_holder(self) -> None:
		wedged = 30 * 3600
		h, out = _p2_tick(self._holder(gate=None, updated=OLD, extra={"runs": {_sha(4): [_head_review_run(age_s=wedged)]}}))
		self.assertIn("outcome=released reason=revoked_no_head_gate", out)
		h, out = _p2_tick(self._holder(updated=OLD, extra={"active_runs": [_dispatch_run(4, age_s=wedged)]}))
		self.assertIn("outcome=released reason=revoked_idle", out)
		# An in-progress run is never wedged, whatever its age.
		h, out = _p2_tick(self._holder(updated=OLD, extra={"active_runs": [_dispatch_run(4, status="in_progress", age_s=wedged)]}))
		self.assertIn("outcome=held reason=holder_runs_active", out)
		# The threshold is ZOMBIE_RUN_MAX_QUEUED_HOURS.
		h, out = _p2_tick(self._holder(gate=None, updated=OLD, extra={"runs": {_sha(4): [_head_review_run(age_s=wedged)]}}),
			env={"ZOMBIE_RUN_MAX_QUEUED_HOURS": "48"})
		self.assertIn("outcome=held reason=holder_runs_active", out)

	def test_holder_runs_active_api_budget(self) -> None:
		h, _ = _p2_tick(self._holder(gate=None, updated=OLD, extra={"runs": {_sha(4): [_head_review_run()]}}))
		self.assertEqual(_calls_with(h, "actions/runs?head_sha="), 1, h.calls)
		self.assertEqual(_calls_with(h, "actions/runs?status="), 0, h.calls)
		h, _ = _p2_tick(self._holder(updated=OLD, extra={"active_runs": [_dispatch_run(4)]}))
		self.assertEqual(_calls_with(h, "actions/runs?head_sha="), 1, h.calls)
		self.assertGreater(_calls_with(h, "actions/runs?status="), 0, h.calls)
		self.assertLessEqual(_calls_with(h, "actions/runs?status="), 10, h.calls)
		# Within the idle time no runs read and no listing.
		h, _ = _p2_tick(self._holder())
		self.assertEqual(_calls_with(h, "actions/runs?status="), 0, h.calls)

	def test_multi_holder_keeps_the_active_holder_and_lists_runs_once(self) -> None:
		now = int(time.time())
		rows = [(4, _sha(4), now + 3600, OLD, OLD, ["a.py"]), (6, _sha(6), now + 3600, OLD, OLD, ["b.py"])]
		st = {"pulls": [_pull(4), _pull(6)], "active_runs": [_dispatch_run(4)]}
		_seed_lease(st, _multi_record(rows))
		_gates_ok(st, 4, 6)
		h, out = _p2_tick(st, env={MAXH: "2"})
		self.assertIn("outcome=released reason=revoked_idle", out)
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_runs_active holders=1\n", out)
		self.assertEqual(_skips(h.record()), [f"6:{_sha(6)}:revoked_idle"])
		self.assertLessEqual(_calls_with(h, "actions/runs?status="), 10, h.calls)
		self.assertEqual(_calls_with(h, "repos/owner/repo --jq"), 1, h.calls)

	def test_multi_holder_idle_with_final_ci_green_is_held(self) -> None:
		# Issue #11263: holder 4's final CI passed a minute ago, holder 6 has
		# no run since acquisition: only 6 is revoked as idle.
		now = int(time.time())
		rows = [(4, _sha(4), now + 3600, OLD, OLD, ["a.py"]), (6, _sha(6), now + 3600, OLD, OLD, ["b.py"])]
		st = {"pulls": [_pull(4), _pull(6)], **LeaseRevocation._final_ci(age_s=60)}
		_seed_lease(st, _multi_record(rows))
		_gates_ok(st, 4, 6)
		h, out = _p2_tick(st, env={MAXH: "2", **LeaseRevocation._GREEN_ENV})
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_final_ci_green holders=1\n", out)
		self.assertIn("MERGE_LEASE pr=6 base=main mode=tick outcome=released reason=revoked_idle", out)
		self.assertEqual(_skips(h.record()), [f"6:{_sha(6)}:revoked_idle"])
		self.assertIn(("held", "holder_final_ci_green"), [(r["event"], r["reason"]) for r in _metrics(out)])

	def test_multi_holder_idle_with_a_run_completed_since_acquisition_is_held(self) -> None:
		now = int(time.time())
		rows = [(4, _sha(4), now + 3600, OLD, OLD, ["a.py"]), (6, _sha(6), now + 3600, OLD, OLD, ["b.py"])]
		st = {"pulls": [_pull(4), _pull(6)], **LeaseRevocation._final_ci(age_s=600, lint=None)}
		_seed_lease(st, _multi_record(rows))
		_gates_ok(st, 4, 6)
		h, out = _p2_tick(st, env={MAXH: "2"})
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_recent_run_completed holders=1\n", out)
		self.assertEqual(_skips(h.record()), [f"6:{_sha(6)}:revoked_idle"])

	def test_pending_head_gate_holder_with_a_queued_dispatch_review_is_held(self) -> None:
		# The sweep's review dispatch runs on the default branch, so the head
		# runs read cannot see it; the cached listing does (review of #9983).
		h, out = _p2_tick(self._holder(gate=None, updated=OLD, extra={"active_runs": [_dispatch_run(4)]}))
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_runs_active\n", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)
		self.assertEqual(_calls_with(h, "actions/runs?head_sha="), 1, h.calls)

	def test_pending_head_gate_holder_with_an_unreadable_listing_is_kept(self) -> None:
		h, out = _p2_tick(self._holder(gate=None, updated=OLD, extra={"fail": ["actions/runs?status="]}))
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_open\n", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_an_incomplete_listing_keeps_the_idle_holder(self) -> None:
		# A review dispatch without a `[pr:<n>]` title could be the holder's:
		# the listing is incomplete (unattributed_run), so the holder is kept.
		unattributed = dict(_dispatch_run(9), display_title="AI Review & Autofix", name="AI Review & Autofix",
			path=".github/workflows/review_autofix.yml")
		h, out = _p2_tick(self._holder(updated=OLD, extra={"active_runs": [unattributed]}))
		self.assertIn("reason=unattributed_run", out)
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_open\n", out)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_a_seeded_listing_is_the_ticks_only_listing_pass(self) -> None:
		st = self._holder(updated=OLD, extra={"active_runs": [_dispatch_run(4)]})
		h0, _ = _p2_tick(st)
		one_pass = _calls_with(h0, "actions/runs?status=")
		self.assertGreater(one_pass, 0, h0.calls)
		h = _Harness(st)
		res = h.train_fn('_mt_inflight_review_branches >/dev/null; _mt_lease_runs_seed $?; _MT_LEASE_RUNS_SEEDED=1\n'
			'_mt_merge_lease_tick "${PRS_JSONL}" ""', {"PRS_JSONL": _p2_jsonl(st["pulls"], {})})
		out = res.stdout + res.stderr
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_runs_active\n", out)
		self.assertEqual(_calls_with(h, "actions/runs?status="), one_pass, h.calls)

	def test_release_pass_listing_seeds_the_lease_tick(self) -> None:
		st = self._holder(updated=OLD, extra={"active_runs": [_dispatch_run(4)]})
		st["pulls"].append(_pull(5))
		st["labels"] = {"5": ["ai:merge-queued"]}
		# PR 5's dispatch fails, so this case covers the plain reuse path; a
		# holder whose review the pass just dispatched is covered in
		# test_a_review_dispatched_by_the_release_pass_keeps_the_holder.
		st["fail"] = ["workflow run"]
		h0, _ = _p2_tick(self._holder(updated=OLD, extra={"active_runs": [_dispatch_run(4)]}))
		one_pass = _calls_with(h0, "actions/runs?status=")
		h = _Harness(st)
		res = h.train_fn("_mt_release", {"MT_REPO": "owner/repo"})
		out = res.stdout + res.stderr
		# The release pass made the listing (queued PR 5) and the tick reused it.
		self.assertIn("active_listing_calls=1 ", out)
		self.assertIn("dispatch_failed=1 ", out)
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_runs_active\n", out)
		self.assertEqual(_calls_with(h, "actions/runs?status="), one_pass, h.calls)

	def test_a_review_dispatched_by_the_release_pass_keeps_the_holder(self) -> None:
		# The holder is also merge-queued: the release pass lists the runs,
		# then dispatches its review. GitHub creates the dispatched run after
		# the 204, so the run may or may not be listed yet: either way the
		# holder is kept and the tick reuses the release pass's listing (#9983).
		h0, _ = _p2_tick(self._holder(updated=OLD, extra={"active_runs": []}))
		one_pass = _calls_with(h0, "actions/runs?status=")
		self.assertGreater(one_pass, 0, h0.calls)
		for visible in (True, False):
			with self.subTest(run_visible=visible):
				st = self._holder(updated=OLD, extra={"active_runs": [], "dispatch_adds_run": visible})
				st["labels"] = {"4": ["ai:merge-queued"]}
				h = _Harness(st)
				res = h.train_fn("_mt_release", {"MT_REPO": "owner/repo"})
				out = res.stdout + res.stderr
				self.assertIn("MERGE_TRAIN_RELEASED pr=4 source=release", out)
				self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_runs_active\n", out)
				self.assertNotIn("reason=revoked_idle", out)
				self.assertEqual(h.state["refs"][REF], "c" * 40)
				self.assertEqual(_calls_with(h, "actions/runs?status="), one_pass, h.calls)

	def test_revocation_off_is_unchanged(self) -> None:
		h, out = _p2_tick(self._holder(gate=None, updated=OLD), env={"MERGE_LEASE_REVOKE_ENABLED": "false"})
		self.assertIn("outcome=held reason=holder_open", out)
		self.assertFalse(any("actions/runs" in c for c in h.calls), h.calls)


class SoftSkipEntries(unittest.TestCase):
	def _free(self, skips: list[str], head5: str | None = None) -> dict:
		st = {"pulls": [_pull(5, sha=head5), _pull(6)], "labels": {"5": [WAIT], "6": [WAIT]}, "files": {"5": ["a"], "6": ["b"]}}
		_seed_lease(st, _record(3, state="released", paths="", skips=skips))
		_gates_ok(st, 6)
		return st

	def test_no_head_gate_skip_entry_clears_once_the_head_gate_succeeds(self) -> None:
		entry = f"5:{_sha(5)}:revoked_no_head_gate"
		st = self._free([entry])
		_head_gate(st, _sha(5), "pending")
		h, out = _p2_tick(st)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=skip_head_unchanged\n", out)
		self.assertIn("pr=6 base=main mode=tick outcome=granted", out)
		self.assertIn(WAIT, h.state["labels"]["5"], "a still-pending soft waiter keeps its label")
		self.assertEqual(_skips(h.record()), [entry])
		st = self._free([entry])
		_head_gate(st, _sha(5))
		h, out = _p2_tick(st)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", out)
		self.assertNotIn("skip_head_unchanged", out)
		self.assertEqual(_skips(h.record()), [], "the new holder's own entry is dropped")

	def test_expired_and_idle_entries_unpark_once_the_head_gate_succeeds(self) -> None:
		# Issue #10044 G1/G3: expired and revoked_idle are soft; the grant logs
		# outcome=unparked and keeps the holder's entry as the hard marker (G2).
		for why in ("expired", "revoked_idle"):
			with self.subTest(why=why):
				st = self._free([f"5:{_sha(5)}:{why}"])
				_head_gate(st, _sha(5))
				h, out = _p2_tick(st)
				unparked = f"MERGE_LEASE pr=5 base=main mode=tick outcome=unparked reason=head_gate_passed_after_{why}\n"
				self.assertIn(unparked, out)
				self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted reason=first_in_queue", out)
				self.assertLess(out.index(unparked), out.index("pr=5 base=main mode=tick outcome=granted"))
				self.assertNotIn("skip_head_unchanged", out)
				rec = h.record()
				self.assertIn("pr=5", rec)
				self.assertEqual(_skips(rec), [f"5:{_sha(5)}:{why}_unparked"])
				self.assertNotIn(WAIT, h.state["labels"]["5"])

	def test_expired_and_idle_entries_with_a_pending_head_gate_stay_skip_held(self) -> None:
		for why in ("expired", "revoked_idle"):
			with self.subTest(why=why):
				entry = f"5:{_sha(5)}:{why}"
				st = self._free([entry])
				_head_gate(st, _sha(5), "pending")
				h, out = _p2_tick(st)
				self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=skip_head_unchanged\n", out)
				self.assertIn("pr=6 base=main mode=tick outcome=granted", out)
				self.assertNotIn("outcome=unparked", out)
				self.assertIn(WAIT, h.state["labels"]["5"])
				self.assertEqual(_skips(h.record()), [entry])

	def test_a_head_released_again_after_its_unpark_stays_hard(self) -> None:
		# G2 (and D3: any earlier un-park on the head counts): the release
		# keeps the `_unparked` token, so the next tick passes the PR over.
		for prev, why in (("expired", "expired"), ("revoked_idle", "revoked_idle"), ("expired", "revoked_idle"),
				("revoked_idle", "expired")):
			with self.subTest(prev=prev, why=why):
				marker = f"4:{_sha(4)}:{prev}_unparked"
				st = {"pulls": [_pull(4)]}
				if why == "expired":
					_seed_lease(st, _record(4, expires=int(time.time()) - 5, skips=[marker]))
				else:
					_seed_lease(st, _record(4, updated=OLD, acquired=OLD, skips=[marker]))
				_head_gate(st, _sha(4))
				h, out = _p2_tick(st)
				self.assertIn(f"outcome=released reason={why}", out)
				self.assertEqual(_skips(h.record()), [f"4:{_sha(4)}:{why}_unparked"])
		for why in ("expired", "revoked_idle"):
			with self.subTest(why=why, tick="next"):
				entry = f"5:{_sha(5)}:{why}_unparked"
				st = self._free([entry])
				_head_gate(st, _sha(5))
				h, out = _p2_tick(st)
				self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=skip_head_unchanged\n", out)
				self.assertIn("pr=6 base=main mode=tick outcome=granted", out)
				self.assertNotIn("outcome=unparked", out)
				self.assertIn(WAIT, h.state["labels"]["5"])
				self.assertEqual(_skips(h.record()), [entry])

	def test_a_first_release_without_a_marker_writes_the_plain_reason(self) -> None:
		st = {"pulls": [_pull(4)]}
		_seed_lease(st, _record(4, expires=int(time.time()) - 5, skips=[f"4:{'e' * 40}:expired_unparked"]))
		h, out = _p2_tick(st)
		self.assertIn("outcome=released reason=expired", out)
		self.assertEqual(_skips(h.record()), [f"4:{_sha(4)}:expired"], "a marker on an old head is pruned")

	def test_a_no_head_gate_release_keeps_the_marker_through_the_next_grant(self) -> None:
		# G2: a head-gate revocation of a marker head must not reset the
		# once-per-head budget. The release stays soft (#9983) but carries the
		# marker, the next grant keeps it, and a later expired / revoked_idle
		# release of that head is hard.
		for prev in ("expired", "revoked_idle"):
			with self.subTest(prev=prev, step="release"):
				st = {"pulls": [_pull(4)]}
				_seed_lease(st, _record(4, updated=OLD, acquired=OLD, skips=[f"4:{_sha(4)}:{prev}_unparked"]))
				h, out = _p2_tick(st)
				self.assertIn("outcome=released reason=revoked_no_head_gate", out)
				self.assertEqual(_skips(h.record()), [f"4:{_sha(4)}:revoked_no_head_gate_unparked"])
		entry = f"5:{_sha(5)}:revoked_no_head_gate_unparked"
		with self.subTest(step="pending"):
			st = self._free([entry])
			_head_gate(st, _sha(5), "pending")
			h, out = _p2_tick(st)
			self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=skip_head_unchanged\n", out)
			self.assertEqual(_skips(h.record()), [entry])
		with self.subTest(step="grant"):
			st = self._free([entry])
			_head_gate(st, _sha(5))
			h, out = _p2_tick(st)
			self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", out)
			self.assertNotIn("outcome=unparked", out)
			self.assertEqual(_skips(h.record()), [f"5:{_sha(5)}:expired_unparked"])
		for why in ("expired", "revoked_idle"):
			with self.subTest(why=why, step="re-release"):
				st = {"pulls": [_pull(4)]}
				marker = f"4:{_sha(4)}:expired_unparked"
				if why == "expired":
					_seed_lease(st, _record(4, expires=int(time.time()) - 5, skips=[marker]))
				else:
					_seed_lease(st, _record(4, updated=OLD, acquired=OLD, skips=[marker]))
				_head_gate(st, _sha(4))
				h, out = _p2_tick(st)
				self.assertIn(f"outcome=released reason={why}", out)
				self.assertEqual(_skips(h.record()), [f"4:{_sha(4)}:{why}_unparked"])

	def test_an_unparked_marker_clears_once_the_head_changes(self) -> None:
		for why in ("expired", "revoked_idle"):
			with self.subTest(why=why):
				st = self._free([f"5:{_sha(5)}:{why}_unparked"], head5="e" * 40)
				_head_gate(st, "e" * 40)
				h, out = _p2_tick(st)
				self.assertIn("pr=5 base=main mode=tick outcome=granted", out)
				self.assertNotIn("outcome=unparked", out)
				self.assertEqual(_skips(h.record()), [])

	def test_reasons_about_the_pr_itself_stay_hard(self) -> None:
		# G4: revoked_draft (and every other reason) blocks until the head changes.
		for why in ("revoked_draft", "revoked_skip_ai", "revoked_final_ci_failed"):
			with self.subTest(why=why):
				entry = f"5:{_sha(5)}:{why}"
				st = self._free([entry])
				_head_gate(st, _sha(5))
				h, out = _p2_tick(st)
				self.assertIn("pr=5 base=main mode=tick outcome=skipped reason=skip_head_unchanged", out)
				self.assertIn("pr=6 base=main mode=tick outcome=granted", out)
				self.assertNotIn("outcome=unparked", out)
				self.assertEqual(_skips(h.record()), [entry])

	def test_multi_tick_unparks_once_and_a_holder_marker_is_not_skipped(self) -> None:
		st = {"pulls": [_pull(4), _pull(5)], "labels": {"4": [WAIT], "5": [WAIT]}, "files": {"5": ["b.py"]}}
		_seed_lease(st, _multi_record([_row(4, ["a.py"])], skips=[f"4:{_sha(4)}:expired_unparked", f"5:{_sha(5)}:expired"]))
		_gates_ok(st, 4, 5)
		h, out = _p2_tick(st, env={MAXH: "2"})
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_open holders=1\n", out)
		self.assertNotIn("pr=4 base=main mode=tick outcome=skipped", out)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=unparked reason=head_gate_passed_after_expired\n", out)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted reason=first_in_queue", out)
		self.assertNotIn("outcome=released", out)
		rec = h.record()
		self.assertEqual(_holders(rec), ["4", "5"])
		self.assertEqual(_skips(rec), [f"4:{_sha(4)}:expired_unparked", f"5:{_sha(5)}:expired_unparked"])

	def test_two_field_skip_entry_is_read_as_revoked_no_head_gate(self) -> None:
		h = _Harness({})
		two, three, hard = f"5:{_sha(5)}", f"6:{_sha(6)}:revoked_no_head_gate", f"7:{_sha(7)}:revoked_draft"
		res = h.lib(f'L="{two}"$\'\\n\'"{three}"$\'\\n\'"{hard}"$\'\\n\'"8:{_sha(8)}:Bad"; '
			'printf "SOFT<%s>\\nHARD<%s>\\n" "$(_merge_lease_skips_soft "$L")" "$(_merge_lease_skips_hard "$L")"; '
			f'_merge_lease_skip_is_soft "{two}" && echo two_soft; _merge_lease_skip_is_soft "{hard}" || echo hard_not_soft')
		self.assertIn(f"SOFT<{two}\n{three}>", res.stdout, res.stderr)
		self.assertIn(f"HARD<{hard}>", res.stdout)
		self.assertIn("two_soft\nhard_not_soft", res.stdout)
		# Normalize keeps both forms; a newer reason for the same pr:head wins.
		res = h.lib(f'_merge_lease_skips_normalize "{two}"$\'\\n\'"{hard}"$\'\\n\'"5:{_sha(5)}:revoked_draft"')
		self.assertEqual(res.stdout, f"{hard}\n5:{_sha(5)}:revoked_draft\n", res.stderr)
		# In the tick a two-field entry clears once the head-gate succeeds.
		st = self._free([two])
		_head_gate(st, _sha(5))
		_, out = _p2_tick(st)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", out)

	def test_classifier_soft_and_hard_sets(self) -> None:
		# Issue #10044: expired and revoked_idle join the soft set; the
		# `_unparked` tokens and every reason about the PR itself are hard.
		h = _Harness({})
		soft = [f"1:{_sha(1)}", f"2:{_sha(2)}:revoked_no_head_gate", f"3:{_sha(3)}:expired", f"4:{_sha(4)}:revoked_idle",
			f"11:{_sha(11)}:revoked_no_head_gate_unparked"]
		hard = [f"5:{_sha(5)}:expired_unparked", f"6:{_sha(6)}:revoked_idle_unparked", f"7:{_sha(7)}:revoked_draft",
			f"8:{_sha(8)}:revoked_skip_ai", f"9:{_sha(9)}:revoked_final_ci_failed", f"10:{_sha(10)}:some_future_reason"]
		listing = "$'\\n'".join(f'"{e}"' for e in soft + hard)
		checks = "; ".join(f'_merge_lease_skip_is_soft "{e}" && echo "S {e}" || echo "H {e}"' for e in soft + hard)
		res = h.lib(f'L={listing}; printf "SOFT<%s>\\nHARD<%s>\\n" "$(_merge_lease_skips_soft "$L")" "$(_merge_lease_skips_hard "$L")"; {checks}')
		self.assertIn("SOFT<" + "\n".join(soft) + ">", res.stdout, res.stderr)
		self.assertIn("HARD<" + "\n".join(hard) + ">", res.stdout)
		for e in soft:
			self.assertIn(f"S {e}\n", res.stdout)
		for e in hard:
			self.assertIn(f"H {e}\n", res.stdout)
		# The release token: `_unparked` only when that head already used its
		# un-park, and only for expired / revoked_idle.
		res = h.lib(f'MERGE_LEASE_SKIPS="4:{_sha(4)}:expired_unparked"$\'\\n\'"5:{_sha(5)}:expired"; '
			f'for a in "4 {_sha(4)} expired" "4 {_sha(4)} revoked_idle" "4 {_sha(4)} revoked_draft" "4 {"e" * 40} expired" '
			f'"5 {_sha(5)} expired" "6 {_sha(6)} revoked_idle" "4 {_sha(4)} revoked_no_head_gate" "5 {_sha(5)} revoked_no_head_gate"; '
			'do set -- $a; echo "T $(_merge_lease_skip_release_token "$1" "$2" "$3")"; done')
		self.assertEqual([ln for ln in res.stdout.splitlines() if ln.startswith("T ")],
			["T expired_unparked", "T revoked_idle_unparked", "T revoked_draft", "T expired", "T expired", "T revoked_idle",
				"T revoked_no_head_gate_unparked", "T revoked_no_head_gate"], res.stderr)

	def test_soft_entry_with_an_unreadable_head_gate_stays_skip_held(self) -> None:
		# A failed head-gate read keeps the soft entry (#9983 G5): the
		# fail-open eligibility must not grant the waiter or drop its entry.
		entry = f"5:{_sha(5)}:revoked_no_head_gate"
		st = self._free([entry])
		_head_gate(st, _sha(5))
		st["fail"] = [f"commits/{_sha(5)}/statuses"]
		h, out = _p2_tick(st)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=skip_head_unchanged\n", out)
		self.assertIn("pr=6 base=main mode=tick outcome=granted", out)
		self.assertIn(WAIT, h.state["labels"]["5"])
		self.assertEqual(_skips(h.record()), [entry])

	def test_soft_entry_with_a_confirmed_gate_and_failed_final_ci_is_unlabelled(self) -> None:
		# The confirmed head-gate success clears the soft entry (G5); the
		# waiter's remaining ineligibility takes the normal path.
		st = self._free([f"5:{_sha(5)}:revoked_no_head_gate"])
		_head_gate(st, _sha(5))
		st["check_runs"] = {_sha(5): [{"id": 1, "name": "tests", "status": "completed", "conclusion": "failure"}]}
		h, out = _p2_tick(st, env={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "tests"})
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=final_ci_failed\n", out)
		self.assertNotIn("pr=5 base=main mode=tick outcome=skipped reason=skip_head_unchanged", out)
		self.assertNotIn(WAIT, h.state["labels"]["5"])
		self.assertIn("pr=6 base=main mode=tick outcome=granted", out)

	def test_multi_tick_soft_entry_with_a_confirmed_gate_and_failed_final_ci_is_unlabelled(self) -> None:
		st = self._free([f"5:{_sha(5)}:revoked_no_head_gate"])
		_head_gate(st, _sha(5))
		st["check_runs"] = {_sha(5): [{"id": 1, "name": "tests", "status": "completed", "conclusion": "failure"}]}
		h, out = _p2_tick(st, env={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "tests", MAXH: "2"})
		self.assertIn("pr=5 base=main mode=tick outcome=skipped reason=final_ci_failed", out)
		self.assertNotIn("pr=5 base=main mode=tick outcome=skipped reason=skip_head_unchanged", out)
		self.assertNotIn(WAIT, h.state["labels"]["5"])

	def test_three_field_entries_survive_the_prune(self) -> None:
		st = {"pulls": [_pull(5), _pull(6)], "labels": {"6": [WAIT]}, "files": {"6": ["b"]}}
		_seed_lease(st, _record(3, state="released", paths="", skips=[f"5:{_sha(5)}:revoked_idle", f"9:{_sha(9)}:expired"]))
		_gates_ok(st, 6)
		h, _ = _p2_tick(st)
		self.assertEqual(_skips(h.record()), [f"5:{_sha(5)}:revoked_idle"])

	def _gate_state(self, entry: str, gate: str | None, login: str = "pipeline-bot") -> dict:
		st = LeaseSkipList()._gate_state(_sha(7), [9], [entry])
		if gate is not None:
			_head_gate(st, _sha(7), gate, login)
		return st

	def test_gate_caller_with_cleared_no_head_gate_entry_takes_its_queue_place(self) -> None:
		for entry in (f"7:{_sha(7)}:revoked_no_head_gate", f"7:{_sha(7)}"):
			with self.subTest(entry=entry):
				h = _Harness(self._gate_state(entry, "success"))
				rc, out = _gate(h, 7, "update")
				self.assertEqual(rc, 0, out)
				self.assertIn("outcome=acquired", out)
				self.assertEqual(_skips(h.record()), [])
				self.assertEqual(_calls_with(h, "api user"), 1, h.calls)
				self.assertEqual(_calls_with(h, f"commits/{_sha(7)}/statuses"), 1, h.calls)

	def test_gate_keeps_a_soft_entry_without_a_trusted_success(self) -> None:
		for gate, login in (("pending", "pipeline-bot"), ("success", "someone-else"), (None, "")):
			with self.subTest(gate=gate, login=login):
				rc, out = _gate(_Harness(self._gate_state(f"7:{_sha(7)}:revoked_no_head_gate", gate, login or "x")), 7, "update")
				self.assertEqual(rc, 1, out)
				self.assertIn("outcome=wait reason=queued_behind blocker=9", out)

	def test_gate_caller_with_an_expired_entry_acquires_and_keeps_the_marker(self) -> None:
		# Issue #10044: the update-mode gate treats expired/revoked_idle as soft,
		# and the acquire write keeps the caller's marker on its head.
		for why in ("expired", "revoked_idle"):
			with self.subTest(why=why):
				# The caller's head (_gate passes HEAD) is its listing head.
				st = LeaseSkipList()._gate_state(HEAD, [9], [f"7:{HEAD}:{why}"])
				_head_gate(st, HEAD)
				h = _Harness(st)
				rc, out = _gate(h, 7, "update")
				self.assertEqual(rc, 0, out)
				self.assertIn("outcome=acquired", out)
				self.assertEqual(_skips(h.record()), [f"7:{HEAD}:{why}_unparked"])

	def test_gate_caller_with_an_unparked_marker_waits_behind_another_waiter(self) -> None:
		for why in ("expired", "revoked_idle"):
			with self.subTest(why=why):
				h = _Harness(self._gate_state(f"7:{_sha(7)}:{why}_unparked", "success"))
				rc, out = _gate(h, 7, "update")
				self.assertEqual(rc, 1, out)
				self.assertIn("outcome=wait reason=queued_behind blocker=9", out)
				self.assertEqual(_calls_with(h, "/statuses"), 0, h.calls)

	def test_gate_hard_entry_makes_no_extra_call(self) -> None:
		h = _Harness(self._gate_state(f"7:{_sha(7)}:revoked_draft", "success"))
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=queued_behind blocker=9", out)
		self.assertEqual(_calls_with(h, "api user"), 0, h.calls)
		self.assertEqual(_calls_with(h, "/statuses"), 0, h.calls)

	def test_revocation_off_ignores_three_field_entries(self) -> None:
		h = _Harness(self._gate_state(f"7:{_sha(7)}:revoked_idle", None))
		rc, out = _gate(h, 7, "update", {"MERGE_LEASE_REVOKE_ENABLED": "false"})
		self.assertEqual(rc, 0, out)
		self.assertNotIn("skip=", h.record())


class RunsHelpers(unittest.TestCase):
	def test_wedged_threshold_validation(self) -> None:
		h = _Harness({})
		for raw, want, warns in (("", "86400", False), ("48", "172800", False), ("abc", "86400", True), ("0", "86400", True)):
			with self.subTest(raw=raw):
				res = h.lib("_merge_lease_wedged_queued_seconds", {"ZOMBIE_RUN_MAX_QUEUED_HOURS": raw})
				self.assertEqual(res.stdout.strip(), want)
				self.assertEqual("::warning::ZOMBIE_RUN_MAX_QUEUED_HOURS" in res.stderr, warns, res.stderr)

	def test_live_count_leaves_the_other_counts_unchanged(self) -> None:
		runs = [{"id": 1, "name": "CI", "status": "queued", "event": "pull_request", "created_at": _iso(30 * 3600)},
			{"id": 2, "name": "CI", "status": "in_progress", "event": "pull_request", "created_at": _iso(30 * 3600)},
			{"id": 3, "name": "CI", "status": "queued", "event": "pull_request"}]
		h = _Harness({"runs": {HEAD: runs}})
		res = h.lib(f'_pr_head_ci_runs_pending {HEAD}; echo "p=$PR_CHECKS_RUNS_PENDING u=$PR_CHECKS_RUNS_UNRUN l=$PR_CHECKS_RUNS_PENDING_LIVE r=$PR_CHECKS_RUNS_READ"')
		self.assertIn("p=3 u=0 l=2 r=true", res.stdout, res.stderr)
		cancelled = [{"id": 4, "name": "CI", "status": "completed", "conclusion": "cancelled", "event": "pull_request"}]
		res = _Harness({"runs": {HEAD: cancelled}}).lib(f'_pr_head_ci_runs_pending {HEAD}; echo "p=$PR_CHECKS_RUNS_PENDING u=$PR_CHECKS_RUNS_UNRUN l=$PR_CHECKS_RUNS_PENDING_LIVE"')
		self.assertIn("p=0 u=1 l=0", res.stdout, res.stderr)

	def test_last_completed_epoch(self) -> None:
		# Issue #11263: newest completed run that produced a CI result; the
		# caller's own run, cancelled / skipped / startup_failure runs and a
		# malformed updated_at do not count.
		body = f'PR_CHECKS_SELF_RUN_ID=9 _pr_head_ci_runs_pending {HEAD}; echo "e=$PR_CHECKS_RUNS_LAST_COMPLETED_EPOCH r=$PR_CHECKS_RUNS_READ"'
		newest = "2026-12-14T05:31:18Z"
		runs = [{"id": 1, "name": "CI", "status": "completed", "conclusion": "success", "event": "pull_request", "updated_at": "2026-12-14T04:00:00Z"},
			{"id": 2, "name": "CI", "status": "completed", "conclusion": "failure", "event": "pull_request", "updated_at": newest},
			{"id": 3, "name": "CI", "status": "completed", "conclusion": "cancelled", "event": "pull_request", "updated_at": "2026-12-14T06:00:00Z"},
			{"id": 4, "name": "CI", "status": "completed", "conclusion": "skipped", "event": "pull_request", "updated_at": "2026-12-14T06:00:00Z"},
			{"id": 5, "name": "CI", "status": "completed", "conclusion": "startup_failure", "event": "pull_request", "updated_at": "2026-12-14T06:00:00Z"},
			{"id": 6, "name": "CI", "status": "completed", "conclusion": "success", "event": "pull_request", "updated_at": "2026-13-99T06:00:00Z"},
			{"id": 7, "name": "CI", "status": "in_progress", "event": "pull_request", "updated_at": "2026-12-14T07:00:00Z"},
			{"id": 8, "name": "Other", "status": "completed", "conclusion": "success", "event": "pull_request", "updated_at": "2026-12-14T07:00:00Z"},
			{"id": 9, "name": "CI", "status": "completed", "conclusion": "success", "event": "pull_request", "updated_at": "2026-12-14T07:00:00Z"}]
		want = int(calendar.timegm(time.strptime(newest, "%Y-%m-%dT%H:%M:%SZ")))
		res = _Harness({"runs": {HEAD: runs}}).lib(body)
		self.assertIn(f"e={want} r=true", res.stdout, res.stderr)
		for case in ([], [runs[2]], [dict(runs[1], updated_at="garbage")]):
			res = _Harness({"runs": {HEAD: case}}).lib(body)
			self.assertIn("e=0 r=true", res.stdout, res.stderr)
		res = _Harness({"runs": {HEAD: runs}, "fail": ["actions/runs?head_sha="]}).lib(body)
		self.assertIn("e=0 ", res.stdout, res.stderr)

	def test_listing_keeps_its_raw_runs_only_when_complete(self) -> None:
		run = dict(_dispatch_run(4), head_sha="7" * 40)
		h = _Harness({"active_runs": [run]})
		body = '_mt_inflight_review_branches; echo "rc=$?"; printf "ALL<%s>\\n" "${MT_INFLIGHT_RUNS_ALL_JSON}"'
		res = h.train_fn(body)
		self.assertIn("pr:4\nrc=0", res.stdout, res.stdout + res.stderr)
		raw = json.loads(re.search(r"ALL<(.*)>", res.stdout).group(1))
		self.assertTrue(raw and all(r["head_sha"] == "7" * 40 for r in raw), raw)
		res = _Harness({"active_runs": [run], "fail": ["actions/runs?status="]}).train_fn(body)
		self.assertIn("rc=1\nALL<>", res.stdout, res.stdout + res.stderr)
		self.assertIn("reason=page_failed", res.stderr)


def _issue_states(**states: tuple[str, str | None]) -> dict:
	"""A batched source-issue reply: {"i5": {"number": 5, "state": ..., "stateReason": ...}}."""
	return {"data": {"repository": {key: {"number": int(key[1:]), "state": state, "stateReason": reason}
		for key, (state, reason) in states.items()}}}


class LeaseSourceIssueGuard(unittest.TestCase):
	"""Issue #10241 (G4): the tick does not grant the lease to an orphan of an
	unblock re-issue (a waiter whose `ai/issue-<n>` issue is closed as not
	planned), from one batched GraphQL read per base."""

	def _free(self, issue5: tuple[str, str | None] = ("CLOSED", "NOT_PLANNED")) -> dict:
		st = {"pulls": [_pull(5), _pull(6)], "labels": {"5": [WAIT], "6": [WAIT]}, "files": {"5": ["a"], "6": ["b"]},
			"graphql": _issue_states(i5=issue5, i6=("OPEN", None))}
		_seed_lease(st, _record(3, state="released", paths=""))
		_gates_ok(st, 5, 6)
		return st

	@staticmethod
	def _graphql_calls(h: _Harness) -> list[str]:
		return [c for c in h.calls if "graphql" in c and "stateReason" in c]

	def test_not_planned_source_issue_skips_the_waiter(self) -> None:
		h, out = _p2_tick(self._free())
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=source_issue_not_planned\n", out)
		self.assertIn("MERGE_LEASE pr=6 base=main mode=tick outcome=granted reason=first_in_queue", out)
		self.assertNotIn(WAIT, h.state["labels"]["5"], "the orphan is unlabelled")
		self.assertIn("pr=6", h.record())
		self.assertIn(("skipped", "5", "source_issue_not_planned"), [(r["event"], r["pr"], r["reason"]) for r in _metrics(out)])
		calls = self._graphql_calls(h)
		self.assertEqual(len(calls), 1, "one batched read per base")
		self.assertIn("i5:issue(number:5)", calls[0])
		self.assertIn("i6:issue(number:6)", calls[0])
		self.assertNotIn(f"{_sha(5)}/statuses", " ".join(h.calls), "the orphan costs no eligibility read")

	def test_completed_or_open_source_issue_is_granted(self) -> None:
		for issue5 in (("CLOSED", "COMPLETED"), ("OPEN", None)):
			h, out = _p2_tick(self._free(issue5))
			self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", out, issue5)
			self.assertNotIn("source_issue_not_planned", out)

	def test_switch_off_makes_no_read_and_grants(self) -> None:
		for value in ("false", "FALSE"):
			h, out = _p2_tick(self._free(), env={"MERGE_LEASE_SOURCE_ISSUE_GUARD_ENABLED": value})
			self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", out)
			self.assertEqual(self._graphql_calls(h), [])
		# Any other value keeps the guard.
		_, out = _p2_tick(self._free(), env={"MERGE_LEASE_SOURCE_ISSUE_GUARD_ENABLED": "flase"})
		self.assertIn("reason=source_issue_not_planned", out)

	def test_revocation_switch_off_keeps_todays_grant(self) -> None:
		h, out = _p2_tick(self._free(), env={"MERGE_LEASE_REVOKE_ENABLED": "false"})
		self.assertIn("pr=5 base=main mode=tick outcome=granted", out)
		self.assertEqual(self._graphql_calls(h), [])

	def test_unreadable_reply_fails_open(self) -> None:
		st = self._free()
		st["graphql"] = {"errors": [{"message": "boom"}]}
		h, out = _p2_tick(st)
		self.assertIn("MERGE_LEASE pr=- base=main mode=tick outcome=unavailable reason=source_issue_read_failed", out)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", out)

	def test_fork_and_non_issue_heads_are_never_looked_up(self) -> None:
		fork = _pull(5)
		fork["head"]["repo"]["full_name"] = "evil/repo"
		other = _pull(6, head_ref="feature/x")
		st = {"pulls": [fork, other], "labels": {"5": [WAIT], "6": [WAIT]}, "files": {"5": ["a"], "6": ["b"]},
			"graphql": _issue_states(i5=("CLOSED", "NOT_PLANNED"))}
		_seed_lease(st, _record(3, state="released", paths=""))
		_gates_ok(st, 5, 6)
		h, out = _p2_tick(st)
		self.assertEqual(self._graphql_calls(h), [])
		self.assertNotIn("source_issue_not_planned", out)

	def test_multi_holder_tick_skips_the_orphan(self) -> None:
		st = self._free()
		h, out = _p2_tick(st, env={MAXH: "2"})
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=source_issue_not_planned\n", out)
		self.assertIn("pr=6 base=main mode=tick outcome=granted reason=first_in_queue", out)
		self.assertNotIn(WAIT, h.state["labels"]["5"])
		self.assertEqual(len(self._graphql_calls(h)), 1)

	def _orphan_gate_state(self, issue5: tuple[str, str | None] = ("CLOSED", "NOT_PLANNED")) -> dict:
		return {"pulls": [_pull(5)], "labels": {"5": [WAIT]}, "files": {"5": ["a"]}, "graphql": _issue_states(i5=issue5)}

	def test_update_gate_does_not_acquire_a_free_lease_for_an_orphan(self) -> None:
		h = _Harness(self._orphan_gate_state())
		rc, out = _gate(h, 5, "update")
		self.assertEqual(rc, 1, out)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=update outcome=skipped reason=source_issue_not_planned", out)
		self.assertIn("outcome=wait reason=source_issue_not_planned", out)
		self.assertNotIn(REF, h.state.get("refs", {}), "an orphan never writes the lease")
		self.assertNotIn(WAIT, h.state["labels"]["5"], "the orphan is unlabelled")
		calls = self._graphql_calls(h)
		self.assertEqual(len(calls), 1)
		self.assertIn("i5:issue(number:5)", calls[0])

	def test_update_gate_acquires_when_the_source_issue_is_not_an_orphan_or_unreadable(self) -> None:
		for issue5 in (("CLOSED", "COMPLETED"), ("OPEN", None)):
			h = _Harness(self._orphan_gate_state(issue5))
			rc, out = _gate(h, 5, "update")
			self.assertEqual(rc, 0, out)
			self.assertIn("outcome=acquired", out)
		st = self._orphan_gate_state()
		st["graphql"] = {"errors": [{"message": "boom"}]}
		rc, out = _gate(_Harness(st), 5, "update")
		self.assertEqual(rc, 0, out)
		self.assertIn("MERGE_LEASE pr=- base=main mode=update outcome=unavailable reason=source_issue_read_failed", out)
		rc, out = _gate(_Harness(self._orphan_gate_state()), 5, "update", {"MERGE_LEASE_SOURCE_ISSUE_GUARD_ENABLED": "false"})
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=acquired", out)

	def test_multi_holder_update_gate_does_not_join_for_an_orphan(self) -> None:
		st = {"pulls": [_pull(5), _pull(8)], "labels": {"5": [WAIT]}, "files": {"5": ["a"], "8": ["b"]},
			"graphql": _issue_states(i5=("CLOSED", "NOT_PLANNED"))}
		_seed_lease(st, _record(8, paths="b"))
		h = _Harness(st)
		rc, out = _gate(h, 5, "update", {MAXH: "2"})
		self.assertEqual(rc, 1, out)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=update outcome=skipped reason=source_issue_not_planned", out)
		self.assertNotIn("pr=5\n", h.record())

	def test_empty_reply_is_a_logged_read_failure(self) -> None:
		h = _Harness({})
		rows = json.dumps([{"number": 5, "head": "ai/issue-5", "head_repo": "owner/repo", "labels": [WAIT]}])
		res = h.lib(f"gh_retry() {{ return 1; }}; _merge_lease_not_planned_source_prs '{rows}' main; echo rc=$?")
		self.assertIn("rc=0", res.stdout)
		self.assertIn("MERGE_LEASE pr=- base=main mode=tick outcome=unavailable reason=source_issue_read_failed", res.stderr)

	def test_tick_steps_get_the_switch(self) -> None:
		line = "MERGE_LEASE_SOURCE_ISSUE_GUARD_ENABLED: ${{ vars.MERGE_LEASE_SOURCE_ISSUE_GUARD_ENABLED || 'true' }}"
		for path in (POLL, CLOSE, REVIEW):
			text = path.read_text()
			self.assertEqual(text.count(line), text.count("MERGE_LEASE_REVOKE_ENABLED:"), path.name)



RD = "MERGE_LEASE_HOLDER_REDISPATCH"
RD_ENV = "MERGE_LEASE_HOLDER_REDISPATCH_ENABLED"


def _redispatched(record: str) -> list[str]:
	return re.findall(r"^redispatch=(\S+)$", record, re.M)


def _rd_lines(out: str) -> list[str]:
	return [ln for ln in out.splitlines() if ln.startswith(RD + " ")]


def _ci_run(pr: int, *, status: str = "in_progress") -> dict:
	"""The final CI run of a PR (`CI [pr:<n>]` on the default branch)."""
	return dict(_dispatch_run(pr, run_id=77, status=status), name=f"CI [pr:{pr}]", display_title=f"CI [pr:{pr}]",
		path=".github/workflows/ci.yml")


# The release pass (_mt_release) seeds the tick's active-run listing when a
# merge-queued PR is on the base; the re-dispatch only reads that cache.
_RD_SEED = ('_rd_seed_rc=0; _mt_inflight_review_branches >/dev/null || _rd_seed_rc=$?; '
	'_mt_lease_runs_seed "${_rd_seed_rc}"; [ "${_MT_LEASE_RUNS_STATE}" != "ok" ] || _MT_LEASE_RUNS_SEEDED=1; ')


def _rd_tick(st: dict, env: dict[str, str] | None = None, listing: list[dict] | None = None) -> tuple[_Harness, str]:
	"""_p2_tick after the release pass filled the tick's run listing."""
	pulls = listing if listing is not None else st.get("pulls", [])
	h = _Harness(st)
	res = h.train_fn(_RD_SEED + '_mt_merge_lease_tick "${PRS_JSONL}" ""',
		{"PRS_JSONL": _p2_jsonl(pulls, st.get("labels", {})), **(env or {})})
	return h, res.stdout + res.stderr


class HolderRedispatch(unittest.TestCase):
	"""Issue #10571: a holder that waited on an earlier holder
	(`mode=merge outcome=wait reason=holder_shares_paths`, no wait label) is
	re-dispatched by the tick once no earlier holder blocks it, its head-gate
	is green and nothing runs for it, at most once per (PR, head) per hold.
	PR #10522 kept a slot for 1 h 32 min after its blocker #10460 merged."""

	def _blocker_left(self, *, extra: dict | None = None) -> dict:
		"""Holder 4 (primary) closed; holder 6 shares a.py with it and is green."""
		st = {"pulls": [_pull(6)], "closed": [4], "active_runs": [], **(extra or {})}
		_seed_lease(st, _multi_record([_row(4, ["a.py"]), _row(6, ["a.py"])]))
		_gates_ok(st, 6)
		return st

	def test_blocker_closed_this_tick_redispatches_the_later_holder(self) -> None:
		# The switch is left unset: the helper's default is on.
		h, out = _rd_tick(self._blocker_left(), env={MAXH: "2"})
		self.assertIn("pr=4 base=main mode=tick outcome=released reason=holder_closed", out)
		self.assertEqual(_rd_lines(out), [f"{RD} pr=6 base=main head={_sha(6)} outcome=dispatched reason=blocker_left blocker=4"])
		self.assertEqual([d for d in h.state.get("dispatched", []) if "pr_number=6" in d][0][2], "ai-review.yml")
		self.assertEqual(len(h.state["dispatched"]), 1)
		rec = h.record()
		self.assertEqual(_redispatched(rec), [f"6:{_sha(6)}"])
		self.assertEqual(_v1_fields(rec)["pr"], "6")
		# The marker line sits before `paths:` and changes no holder field.
		self.assertIn(f"redispatch=6:{_sha(6)}\npaths:\na.py", rec)

	def test_earlier_overlapping_holder_still_blocks(self) -> None:
		st = {"pulls": [_pull(4), _pull(6)], "active_runs": [_dispatch_run(4)]}
		_seed_lease(st, _multi_record([_row(4, ["a.py"]), _row(6, ["a.py"])]))
		_gates_ok(st, 4, 6)
		h, out = _rd_tick(st, env={MAXH: "2"})
		self.assertEqual(_rd_lines(out), [
			f"{RD} pr=4 base=main head={_sha(4)} outcome=skipped reason=runs_active blocker=-",
			f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=still_blocked blocker=4",
		])
		self.assertNotIn("dispatched", h.state)
		# The blocked holder is marked once per hold; a second tick writes nothing.
		self.assertEqual(_redispatched(h.record()), ["6:waited"])
		ref = h.state["refs"][REF]
		h2, out2 = _rd_tick(h.state, env={MAXH: "2"})
		self.assertIn(f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=still_blocked blocker=4", out2)
		self.assertEqual(h2.state["refs"][REF], ref)

	def test_holder_grown_onto_an_earlier_holders_paths_is_still_blocked(self) -> None:
		st = {"pulls": [_pull(4), _pull(6)], "active_runs": [_dispatch_run(4)], "files": {"6": ["b.py", "a.py"]}}
		_seed_lease(st, _multi_record([_row(4, ["a.py"]), _row(6, ["b.py"])]))
		_gates_ok(st, 4, 6)
		h, out = _rd_tick(st, env={MAXH: "2"})
		self.assertIn(f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=still_blocked blocker=4", out)
		self.assertNotIn("dispatched", h.state)

	def test_disjoint_earlier_holder_does_not_block(self) -> None:
		st = {"pulls": [_pull(4), _pull(6)], "active_runs": [_dispatch_run(4)], "files": {"6": ["b.py"]}}
		_seed_lease(st, _multi_record([_row(4, ["a.py"]), _row(6, ["b.py"])]))
		_gates_ok(st, 4, 6)
		h, out = _rd_tick(st, env={MAXH: "2"})
		self.assertIn(f"{RD} pr=6 base=main head={_sha(6)} outcome=dispatched reason=blocker_left blocker=-", out)
		self.assertTrue(any("pr_number=6" in d for d in h.state["dispatched"]))

	def test_active_review_run_skips(self) -> None:
		h, out = _rd_tick(self._blocker_left(extra={"active_runs": [_dispatch_run(6)]}), env={MAXH: "2"})
		self.assertEqual(_rd_lines(out), [f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=runs_active blocker=-"])
		self.assertNotIn("dispatched", h.state)
		self.assertEqual(_redispatched(h.record()), [])

	def test_second_tick_on_the_same_head_is_already_dispatched(self) -> None:
		h, _ = _rd_tick(self._blocker_left(), env={MAXH: "2"})
		h2, out = _rd_tick(h.state, env={MAXH: "2"}, listing=[_pull(6)])
		self.assertEqual(_rd_lines(out), [f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=already_dispatched blocker=-"])
		self.assertEqual(len(h2.state["dispatched"]), 1)
		self.assertEqual(_redispatched(h2.record()), [f"6:{_sha(6)}"])

	def test_switch_off_keeps_the_old_tick(self) -> None:
		for value in ("false", "0", "TRUE", ""):
			with self.subTest(value=value):
				h, out = _p2_tick(self._blocker_left(), env={MAXH: "2", RD_ENV: value})
				if value == "":
					# An empty value is the helper default (on).
					self.assertEqual(len(_rd_lines(out)), 1)
					continue
				self.assertNotIn(RD, out)
				self.assertNotIn("dispatched", h.state)
				self.assertEqual(_redispatched(h.record()), [])
				self.assertFalse(any("actions/runs?status=" in c for c in h.calls))

	def test_dispatch_failure_warns_keeps_the_marker_and_the_tick_goes_on(self) -> None:
		h, out = _rd_tick(self._blocker_left(extra={"fail": ["workflow run"]}), env={MAXH: "2"})
		self.assertIn(f"::warning::{RD} pr=6 base=main: review dispatch failed", out)
		self.assertIn(f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=dispatch_failed blocker=4", out)
		self.assertIn("MERGE_LEASE_QUEUE base=main holder=6", out)
		self.assertEqual(_redispatched(h.record()), [f"6:{_sha(6)}"])

	def test_lost_marker_write_does_not_dispatch(self) -> None:
		st = self._blocker_left()
		winner = "d" * 40
		st["commits"][winner] = {"message": _record(8), "tree": "f" * 40, "parents": ["c" * 40]}
		# The release write wins; the marker write loses to a peer.
		st["move_ref_on_patch"] = {REF: ["c" * 40, winner]}
		h, out = _rd_tick(st, env={MAXH: "2"})
		self.assertIn(f"::warning::{RD} pr=6 base=main: marker write lost_race", out)
		self.assertIn(f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=dispatch_failed blocker=4", out)
		self.assertNotIn("dispatched", h.state)
		self.assertEqual(h.state["refs"][REF], winner)

	def test_pending_head_gate_is_not_redispatched(self) -> None:
		st = self._blocker_left()
		_head_gate(st, _sha(6), "pending")
		h, out = _rd_tick(st, env={MAXH: "2"})
		self.assertEqual(_rd_lines(out), [f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=head_gate_not_success blocker=-"])
		self.assertNotIn("dispatched", h.state)

	def test_synced_head_is_redispatched_on_the_pr_head(self) -> None:
		"""The row head is written before a freshness-sync push, so a synced
		holder's PR head differs from its row: it is re-dispatched on the PR
		head, and the marker on that head survives later writes."""
		new = "e" * 40
		st = {"pulls": [_pull(6, sha=new)], "closed": [4], "active_runs": []}
		_seed_lease(st, _multi_record([_row(4, ["a.py"]), _row(6, ["a.py"])]))
		_head_gate(st, new)
		h, out = _rd_tick(st, env={MAXH: "2"})
		self.assertEqual(_rd_lines(out), [f"{RD} pr=6 base=main head={new} outcome=dispatched reason=blocker_left blocker=4"])
		self.assertEqual(len(h.state["dispatched"]), 1)
		self.assertEqual(_redispatched(h.record()), [f"6:{new}"])
		h2, out2 = _rd_tick(h.state, env={MAXH: "2"}, listing=[_pull(6, sha=new)])
		self.assertEqual(_rd_lines(out2), [f"{RD} pr=6 base=main head={new} outcome=skipped reason=already_dispatched blocker=-"])
		self.assertEqual(len(h2.state["dispatched"]), 1)

	def test_failed_files_read_is_not_redispatched(self) -> None:
		st = {"pulls": [_pull(4), _pull(6)], "active_runs": [_dispatch_run(4)], "fail": ["pulls/6/files"]}
		_seed_lease(st, _multi_record([_row(4, ["a.py"]), _row(6, ["b.py"])]))
		_gates_ok(st, 4, 6)
		h, out = _rd_tick(st, env={MAXH: "2"})
		self.assertIn(f"::warning::{RD} pr=6 base=main: files read failed or empty", out)
		self.assertIn(f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=still_blocked blocker=-", out)
		self.assertNotIn("dispatched", h.state)

	def test_replay_of_pr_10522(self) -> None:
		"""#10460 left in an earlier tick while #10522's final CI ran; the
		first tick after the CI is green re-dispatches it (blocker=-)."""
		st = {"pulls": [_pull(6)], "active_runs": [_ci_run(6)]}
		_seed_lease(st, _multi_record([_row(6, ["a.py"])]))
		_gates_ok(st, 6)
		h, out = _rd_tick(st, env={MAXH: "2"})
		self.assertEqual(_rd_lines(out), [f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=runs_active blocker=-"])
		self.assertNotIn("dispatched", h.state)
		later = h.state
		later["active_runs"] = []
		h2, out2 = _rd_tick(later, env={MAXH: "2"}, listing=[_pull(6)])
		self.assertEqual(_rd_lines(out2), [f"{RD} pr=6 base=main head={_sha(6)} outcome=dispatched reason=blocker_left blocker=-"])
		self.assertEqual(len(h2.state["dispatched"]), 1)

	def test_unseeded_tick_lists_once_for_a_holder_whose_blocker_left(self) -> None:
		"""No tick listing (no merge-queued PR): a holder whose blocker this
		tick released gets the tick's one listing pass, and is re-dispatched."""
		h, out = _p2_tick(self._blocker_left(), env={MAXH: "2"})
		self.assertEqual(_rd_lines(out), [f"{RD} pr=6 base=main head={_sha(6)} outcome=dispatched reason=blocker_left blocker=4"])
		self.assertEqual(len(h.state["dispatched"]), 1)
		self.assertEqual(_redispatched(h.record()), [f"6:{_sha(6)}"])

	def test_unseeded_tick_healthy_holder_makes_no_listing(self) -> None:
		"""#10266/#10339: a holder that never waited on an earlier holder gets
		no listing: unknown (runs_active), and the sweep retries."""
		st = {"pulls": [_pull(4), _pull(6)], "active_runs": [], "files": {"6": ["b.py"]}}
		_seed_lease(st, _multi_record([_row(4, ["a.py"]), _row(6, ["b.py"])]))
		_gates_ok(st, 4, 6)
		h, out = _p2_tick(st, env={MAXH: "2"})
		self.assertEqual(_rd_lines(out), [
			f"{RD} pr=4 base=main head={_sha(4)} outcome=skipped reason=runs_active blocker=-",
			f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=runs_active blocker=-",
		])
		self.assertNotIn("dispatched", h.state)
		self.assertFalse(any("actions/runs?status=" in c for c in h.calls), h.calls)
		self.assertEqual(h.state["refs"][REF], "c" * 40)

	def test_replay_of_pr_10522_without_a_tick_listing(self) -> None:
		"""The #10522 timeline with no merge-queued PR: the tick marks the
		blocked holder, the blocker leaves while its final CI (`CI [pr:6]` on
		the default branch) runs, and the first tick after that CI ends
		re-dispatches it, without the review sweep."""
		st = {"pulls": [_pull(4), _pull(6)], "active_runs": [_dispatch_run(4), _ci_run(6)]}
		_seed_lease(st, _multi_record([_row(4, ["a.py"]), _row(6, ["a.py"])]))
		_gates_ok(st, 4, 6)
		h, out = _p2_tick(st, env={MAXH: "2"})
		self.assertIn(f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=still_blocked blocker=4", out)
		self.assertEqual(_redispatched(h.record()), ["6:waited"])
		self.assertFalse(any("actions/runs?status=" in c for c in h.calls), h.calls)
		st = h.state
		st["pulls"] = [_pull(6)]
		st["closed"] = [4]
		h, out = _p2_tick(st, env={MAXH: "2"})
		self.assertIn("pr=4 base=main mode=tick outcome=released reason=holder_closed", out)
		self.assertEqual(_rd_lines(out), [f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=runs_active blocker=-"])
		self.assertNotIn("dispatched", h.state)
		self.assertEqual(_redispatched(h.record()), ["6:waited"])
		st = h.state
		st["active_runs"] = []
		h, out = _p2_tick(st, env={MAXH: "2"})
		self.assertEqual(_rd_lines(out), [f"{RD} pr=6 base=main head={_sha(6)} outcome=dispatched reason=blocker_left blocker=-"])
		self.assertEqual(len(h.state["dispatched"]), 1)
		self.assertEqual(_redispatched(h.record()), [f"6:{_sha(6)}"])
		h, out = _p2_tick(h.state, env={MAXH: "2"})
		self.assertIn(f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=already_dispatched blocker=-", out)
		self.assertEqual(len(h.state["dispatched"]), 1)

	def test_unseeded_tick_live_head_ci_skips(self) -> None:
		"""No tick listing and a live CI run on the head: runs_active."""
		live = {"id": 41, "name": "CI", "status": "in_progress", "event": "pull_request", "created_at": _iso(60)}
		h, out = _p2_tick(self._blocker_left(extra={"runs": {_sha(6): [live]}}), env={MAXH: "2"})
		self.assertEqual(_rd_lines(out), [f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=runs_active blocker=-"])
		self.assertNotIn("dispatched", h.state)
		self.assertFalse(any("actions/runs?status=" in c for c in h.calls), h.calls)

	def test_unseeded_tick_unread_head_runs_skips(self) -> None:
		"""The release pass could not read the head runs and the listing
		fails: unknown counts as active, the sweep retries (fail open)."""
		h, out = _p2_tick(self._blocker_left(extra={"fail": ["head_sha=", "actions/runs?status="]}), env={MAXH: "2"})
		self.assertEqual(_rd_lines(out), [f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=runs_active blocker=-"])
		self.assertNotIn("dispatched", h.state)
		self.assertEqual(_redispatched(h.record()), [])

	def test_unseeded_tick_default_branch_dispatch_is_not_redispatched(self) -> None:
		"""A review (the sweep's) or a final CI dispatched on the default
		branch as `[pr:6]` is invisible to the head CI read; the listing (the
		tick's own pass, or the release pass's) sees it, so the holder is not
		re-dispatched a second time."""
		for run in (_dispatch_run(6), _ci_run(6, status="queued")):
			with self.subTest(run=run["display_title"]):
				h, out = _p2_tick(self._blocker_left(extra={"active_runs": [run]}), env={MAXH: "2"})
				self.assertEqual(_rd_lines(out), [f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=runs_active blocker=-"])
				self.assertNotIn("dispatched", h.state)
				self.assertEqual(_redispatched(h.record()), [])
				h2, out2 = _rd_tick(self._blocker_left(extra={"active_runs": [run]}), env={MAXH: "2"})
				self.assertEqual(_rd_lines(out2), [f"{RD} pr=6 base=main head={_sha(6)} outcome=skipped reason=runs_active blocker=-"])
				self.assertNotIn("dispatched", h2.state)

	def test_single_holder_tick_is_untouched(self) -> None:
		st = {"pulls": [_pull(6)], "active_runs": []}
		_seed_lease(st, _record(6).replace(f"head={'b' * 40}", f"head={_sha(6)}"))
		_gates_ok(st, 6)
		h, out = _p2_tick(st)
		self.assertNotIn(RD, out)
		self.assertNotIn("dispatched", h.state)


SEC_PATCH = "@@ -0,0 +1,2 @@\n+<!-- changelog: security -->\n+- Keep consumer alerts off the public branch."


def _fragment(patch: str | None, *, name: str = "changelog.d/alert-guard.md", status: str = "added") -> dict:
	entry: dict = {"filename": name, "status": status}
	if patch is not None:
		entry["patch"] = patch
	return entry


class LeaseSecurityFragmentPriority(unittest.TestCase):
	"""Issue #10980: a PR whose diff adds or changes a changelog fragment whose
	first line is `<!-- changelog: security -->` ranks with the `ai:security`
	priority group for the merge lease, without a person adding the label."""

	COMPARE = {"ahead_by": 2, "files": [{"filename": "unrelated.md"}], "commits": [{"sha": "e" * 40}, {"sha": "9" * 40}]}

	def _state(self, files9: list, *, held: bool = False, pull9: dict | None = None, labels9: list[str] | None = None) -> dict:
		labels = {"5": [WAIT]}
		if labels9 is not None:
			labels["9"] = list(labels9)
		st = {"pulls": [_pull(5), pull9 or _pull(9)], "labels": labels, "files": {"5": ["a.py"], "9": files9},
			"compare": self.COMPARE}
		if held:
			_seed_lease(st, _record(8, paths="other.py"))
		else:
			_seed_lease(st, _record(3, state="released", paths=""))
		return st

	def _run(self, h: _Harness, pr: int = 9, extra_env: dict[str, str] | None = None, prelude: str | None = None) -> tuple[int, str]:
		if prelude is None:
			prelude = f"_pr_base_freshness {pr} {HEAD} main >/dev/null"
		res = h.lib(f'{prelude}\n_merge_lease_gate {pr} main {HEAD} update; rc=$?; '
			'echo "rc=$rc outcome=$MERGE_LEASE_OUTCOME reason=$MERGE_LEASE_REASON blocker=$MERGE_LEASE_BLOCKER"', extra_env)
		self.assertEqual(res.returncode, 0, res.stderr)
		line = [ln for ln in res.stdout.splitlines() if ln.startswith("rc=")][-1]
		return int(line.split()[0][3:]), res.stdout + res.stderr

	def _security_posts(self, h: _Harness, pr: int = 9) -> int:
		return sum(f"issues/{pr}/labels" in c and "labels[]=ai:security" in c for c in h.calls)

	def test_security_fragment_is_granted_the_free_lease_ahead_of_a_lower_waiter(self) -> None:
		h = _Harness(self._state([_fragment(SEC_PATCH), "scripts/a.sh"]))
		rc, out = self._run(h)
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=acquired", out)
		self.assertIn("pr=9", h.record())
		# The files list was read once, by the freshness check.
		self.assertEqual(sum("/pulls/9/files" in c for c in h.calls), 1, h.calls)

	def test_held_lease_wait_adds_the_security_label_once(self) -> None:
		h = _Harness(self._state([_fragment(SEC_PATCH)], held=True))
		rc, out = self._run(h)
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=wait reason=held blocker=8", out)
		self.assertIn("MERGE_LEASE_PRIORITY pr=9 source=changelog_security outcome=labelled", out)
		self.assertEqual(h.state["labels"]["9"], [WAIT, "ai:security"])
		self.assertEqual(self._security_posts(h), 1)
		# A second wait in the same process adds and logs nothing more.
		res = h.lib(f"_pr_base_freshness 9 {HEAD} main >/dev/null\n_merge_lease_gate 9 main {HEAD} update\n_merge_lease_gate 9 main {HEAD} update")
		self.assertEqual(res.stdout.count("MERGE_LEASE_PRIORITY"), 1, res.stdout)
		self.assertIn("outcome=labelled", res.stdout)
		self.assertEqual(self._security_posts(h), 2)

	def test_rerun_with_the_label_present_logs_already_and_posts_nothing(self) -> None:
		pull9 = dict(_pull(9), labels=[{"name": WAIT}, {"name": "ai:security"}])
		h = _Harness(self._state([_fragment(SEC_PATCH)], held=True, pull9=pull9, labels9=[WAIT, "ai:security"]))
		rc, out = self._run(h)
		self.assertEqual(rc, 1, out)
		self.assertIn("MERGE_LEASE_PRIORITY pr=9 source=changelog_security outcome=already", out)
		self.assertNotIn("outcome=labelled", out)
		self.assertEqual(self._security_posts(h), 0)
		self.assertEqual(h.state["labels"]["9"].count("ai:security"), 1)

	def test_queued_wait_reuses_the_listing_for_the_label_check(self) -> None:
		# 9 queues behind a priority-labelled 6; the listing row already says
		# whether 9 carries ai:security, so no pulls/9 read is made.
		st = self._state([_fragment(SEC_PATCH)])
		st["pulls"].append(_pull(6))
		st["labels"]["6"] = [WAIT, "ai:workflow-heal"]
		h = _Harness(st)
		rc, out = self._run(h)
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=queued_behind blocker=6", out)
		self.assertIn("MERGE_LEASE_PRIORITY pr=9 source=changelog_security outcome=labelled", out)
		self.assertFalse(any(c.rstrip().endswith("repos/owner/repo/pulls/9") for c in h.calls), h.calls)

	def test_other_fragments_keep_the_number_order(self) -> None:
		cases = {
			"added": [_fragment("@@ -0,0 +1,2 @@\n+<!-- changelog: added -->\n+- x")],
			"fixed": [_fragment("@@ -0,0 +1,2 @@\n+<!-- changelog: fixed -->\n+- x")],
			"no_fragment": ["scripts/a.sh"],
			"marker_on_line_two": [_fragment("@@ -0,0 +1,3 @@\n+<!-- changelog: fixed -->\n+<!-- changelog: security -->\n+- x")],
			"marker_in_code_fence": [_fragment("@@ -0,0 +1,4 @@\n+```\n+<!-- changelog: security -->\n+```\n+- x")],
			"removed": [_fragment("@@ -1,2 +0,0 @@\n-<!-- changelog: security -->\n-- x", status="removed")],
			"hunk_not_at_line_one": [_fragment("@@ -3,1 +3,2 @@\n+<!-- changelog: security -->\n+- x", status="modified")],
			"nested_path": [_fragment(SEC_PATCH, name="changelog.d/sub/x.md")],
			"not_markdown": [_fragment(SEC_PATCH, name="changelog.d/x.txt")],
			"no_patch": [_fragment(None)],
		}
		for name, files in cases.items():
			for held in (False, True):
				with self.subTest(case=name, held=held):
					h = _Harness(self._state(files, held=held))
					rc, out = self._run(h)
					self.assertEqual(rc, 1, out)
					self.assertIn("reason=held blocker=8" if held else "reason=queued_behind blocker=5", out)
					self.assertNotIn("MERGE_LEASE_PRIORITY", out)
					self.assertNotIn("ai:security", h.state["labels"].get("9", []))

	def test_files_read_failure_falls_back_to_number_order(self) -> None:
		for held in (False, True):
			with self.subTest(held=held):
				st = self._state([_fragment(SEC_PATCH)], held=held)
				st["fail"] = ["pulls/9/files"]
				h = _Harness(st)
				rc, out = self._run(h)
				self.assertEqual(rc, 1, out)
				self.assertIn("reason=held blocker=8" if held else "reason=queued_behind blocker=5", out)
				self.assertNotIn("MERGE_LEASE_PRIORITY", out)
				self.assertNotIn("ai:security", h.state["labels"].get("9", []))

	def test_cache_for_another_pr_gives_no_priority(self) -> None:
		h = _Harness(self._state([_fragment(SEC_PATCH)]))
		rc, out = self._run(h, prelude="PR_BASE_FRESHNESS_SECURITY_FRAGMENT=1; PR_BASE_FRESHNESS_SECURITY_FRAGMENT_FOR=7")
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=queued_behind blocker=5", out)

	def test_fork_head_gets_no_priority_and_no_label(self) -> None:
		fork9 = _pull(9)
		fork9["head"]["repo"] = {"full_name": "other/repo"}
		for held in (False, True):
			with self.subTest(held=held):
				h = _Harness(self._state([_fragment(SEC_PATCH)], held=held, pull9=json.loads(json.dumps(fork9))))
				rc, out = self._run(h)
				self.assertEqual(rc, 1, out)
				self.assertIn("reason=held blocker=8" if held else "reason=queued_behind blocker=5", out)
				self.assertNotIn("MERGE_LEASE_PRIORITY", out)
				self.assertEqual(self._security_posts(h), 0)

	def test_security_not_a_priority_label_turns_it_off(self) -> None:
		for value in ("ai:priority", "none", ""):
			for held in (False, True):
				with self.subTest(value=value, held=held):
					h = _Harness(self._state([_fragment(SEC_PATCH)], held=held))
					rc, out = self._run(h, extra_env={"MERGE_TRAIN_PRIORITY_LABELS": value})
					self.assertEqual(rc, 1, out)
					self.assertNotIn("MERGE_LEASE_PRIORITY", out)
					self.assertEqual(self._security_posts(h), 0)

	def test_multi_holder_gate_orders_the_security_pr_first(self) -> None:
		def state(files9: list) -> dict:
			st = self._state(files9)
			st["pulls"].append(_pull(8))
			_seed_lease(st, _record(8, paths="other.py", acquired=int(time.time()) - 60).replace(f"head={'b' * 40}", f"head={_sha(8)}"))
			return st
		h = _Harness(state([_fragment(SEC_PATCH)]))
		rc, out = self._run(h, extra_env={MAXH: "2"})
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=acquired", out)
		self.assertEqual(_holders(h.record()), ["8", "9"])
		h = _Harness(state(["scripts/a.sh"]))
		rc, out = self._run(h, extra_env={MAXH: "2"})
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=queued_behind blocker=5", out)

	def test_up_to_date_merge_mode_wait_reads_its_files_once_and_labels(self) -> None:
		# An up-to-date PR (ahead_by 0) returns from _pr_base_freshness before
		# its files read; its merge-mode wait scans the files itself, once.
		def state(files9: list) -> dict:
			st = {"pulls": [_pull(8), _pull(9)], "labels": {}, "files": {"9": files9},
				"compare": {"ahead_by": 0, "files": [], "commits": []}}
			_seed_lease(st, _record(8, paths="shared.py"))
			return st
		gate = f"_merge_lease_gate 9 main {HEAD} merge; echo \"rc=$? reason=$MERGE_LEASE_REASON\""
		h = _Harness(state([_fragment(SEC_PATCH), "shared.py"]))
		res = h.lib(f"_pr_base_freshness 9 {HEAD} main >/dev/null\n{gate}\n_pr_base_freshness 9 {HEAD} main >/dev/null\n{gate}")
		out = res.stdout + res.stderr
		self.assertEqual(res.stdout.count("rc=1 reason=holder_shares_paths"), 2, out)
		self.assertEqual(res.stdout.count("MERGE_LEASE_PRIORITY pr=9 source=changelog_security outcome=labelled"), 1, out)
		self.assertIn("ai:security", h.state["labels"]["9"])
		# One files read per merge-mode gate call, shared by the paths and the
		# security scan (no extra read for the scan).
		self.assertEqual(sum("/pulls/9/files" in c for c in h.calls), 2, h.calls)
		h = _Harness(state(["shared.py"]))
		res = h.lib(f"_pr_base_freshness 9 {HEAD} main >/dev/null\n{gate}")
		self.assertIn("rc=1 reason=holder_shares_paths", res.stdout, res.stdout + res.stderr)
		self.assertNotIn("MERGE_LEASE_PRIORITY", res.stdout)
		self.assertNotIn("ai:security", h.state["labels"].get("9", []))

	def test_up_to_date_wait_without_a_paths_read_makes_no_files_read(self) -> None:
		# A holder with unknown paths makes the merge-mode gate wait without
		# reading the PR's files; outside the review job's PR read cache the
		# wait adds no files read either (§14), so the PR keeps number order.
		st = {"pulls": [_pull(8), _pull(9)], "labels": {}, "files": {"9": [_fragment(SEC_PATCH)]},
			"compare": {"ahead_by": 0, "files": [], "commits": []}}
		_seed_lease(st, _record(8, paths="*"))
		h = _Harness(st)
		res = h.lib(f"_pr_base_freshness 9 {HEAD} main >/dev/null\n"
			f"_merge_lease_gate 9 main {HEAD} merge; echo \"rc=$? reason=$MERGE_LEASE_REASON\"")
		self.assertIn("rc=1 reason=holder_shares_paths", res.stdout, res.stdout + res.stderr)
		self.assertEqual(sum("/pulls/9/files" in c for c in h.calls), 0, h.calls)
		self.assertNotIn("MERGE_LEASE_PRIORITY", res.stdout)

	def test_failed_prefetch_does_not_repeat_the_files_read(self) -> None:
		# A failed prefetch read fails the paths read too (pr_files_failed,
		# fail open) without a second retried read: the same number of
		# /pulls/9/files calls as with the prefetch off.
		def run(labels: str) -> tuple[str, int]:
			st = {"pulls": [_pull(8), _pull(9)], "labels": {}, "files": {"9": [_fragment(SEC_PATCH)]},
				"compare": {"ahead_by": 0, "files": [], "commits": []}, "fail": ["pulls/9/files"]}
			_seed_lease(st, _record(8, paths="shared.py"))
			h = _Harness(st)
			res = h.lib(f"_pr_base_freshness 9 {HEAD} main >/dev/null\n"
				f"_merge_lease_gate 9 main {HEAD} merge; echo \"rc=$? outcome=$MERGE_LEASE_OUTCOME reason=$MERGE_LEASE_REASON\"",
				{"MERGE_TRAIN_PRIORITY_LABELS": labels})
			return res.stdout + res.stderr, sum("/pulls/9/files" in c for c in h.calls)
		out_on, reads_on = run("ai:workflow-heal,ai:security,ai:priority")
		out_off, reads_off = run("ai:priority")
		self.assertIn("rc=0 outcome=unavailable reason=pr_files_failed", out_on)
		self.assertIn("rc=0 outcome=unavailable reason=pr_files_failed", out_off)
		self.assertGreater(reads_off, 0)
		self.assertEqual(reads_on, reads_off, (out_on, out_off))
		self.assertNotIn("MERGE_LEASE_PRIORITY", out_on)

	def _scan(self, payload: str) -> str:
		# Unparseable input may make jq exit non-zero; the caller treats any
		# output but `0` / `1` as unknown, so only stdout is the contract.
		res = _Harness({}).lib('printf "%s" "$J" | _merge_lease_security_fragment_scan', {"J": payload})
		return res.stdout.strip()

	def test_scan_contract(self) -> None:
		frag = _fragment(SEC_PATCH)
		self.assertEqual(self._scan(json.dumps([[frag], [{"filename": "a.py"}]])), "1")
		self.assertEqual(self._scan(json.dumps([{"filename": "a.py"}, frag])), "1")
		self.assertEqual(self._scan(json.dumps([_fragment("@@ -0,0 +1,2 @@\n+  <!-- Changelog: SECURITY -->  \r\n+- x\r")])), "1")
		self.assertEqual(self._scan(json.dumps([_fragment("@@ -1,2 +1,2 @@ heading\n-<!-- changelog: fixed -->\n+<!-- changelog: security -->\n - x",
			status="modified")])), "1")
		self.assertEqual(self._scan(json.dumps([_fragment("@@ -1,3 +1,4 @@\n <!-- changelog: security -->\n+- more\n - x",
			status="modified")])), "1")
		self.assertEqual(self._scan(json.dumps([_fragment("@@ -0,0 +1,3 @@\n+\n+<!-- changelog: security -->\n+- x")])), "0")
		self.assertEqual(self._scan(json.dumps([_fragment("@@ -0,0 +1 @@\n+<!-- changelog: security --> trailing")])), "0")
		self.assertEqual(self._scan("[]"), "0")
		self.assertEqual(self._scan("[[]]"), "0")
		self.assertEqual(self._scan("{}"), "")
		self.assertEqual(self._scan("not json"), "")


# --- Merge-lease waiter recovery (issue #11227) ---------------------------

_WR_OLD = 25 * 3600  # older than 2 x MERGE_LEASE_MAX_HOLD_MINUTES (720) = 24h
_WR_LINE = "MERGE_LEASE_WAITER_RECOVERY"


def _wr_status(st: dict, sha: str, context: str, state: str = "success", *, login: str = "pipeline-bot",
		age_s: int = _WR_OLD) -> None:
	st.setdefault("statuses", {}).setdefault(sha, []).insert(0,
		{"context": context, "state": state, "creator": {"login": login}, "created_at": _iso(age_s)})


def _wr_lines(out: str) -> list[str]:
	return [ln for ln in out.splitlines() if ln.startswith(_WR_LINE + " ")]


class MergeLeaseWaiterRecoveryTest(unittest.TestCase):
	"""Issue #11227 (unblock operator step for #10856): a merge-lease waiter
	parked on an unchanged head gets its missing final CI dispatched once, and
	an `expired_unparked` / `revoked_idle_unparked` entry on a long-green head
	becomes soft exactly once (`waiter_recovery`, then hard
	`waiter_recovered`)."""

	ENTRY_HEAD = _sha(5)

	def _state(self, skips: list[str], *, gate: str | None = "success", gate_login: str = "pipeline-bot",
			final: str | None = "success", age_s: int = _WR_OLD, holder: bool = False) -> dict:
		st = {"pulls": [_pull(5), _pull(6)], "labels": {"5": [WAIT], "6": []}, "files": {"5": ["a"], "6": ["b"]}}
		if holder:
			_seed_lease(st, _record(5, state="held", paths="a", skips=skips))
		else:
			_seed_lease(st, _record(3, state="released", paths="", skips=skips))
		if final is not None:
			_wr_status(st, self.ENTRY_HEAD, "ci/final", final, age_s=age_s)
		if gate is not None:
			_wr_status(st, self.ENTRY_HEAD, "ai-review/head-gate", gate, login=gate_login, age_s=age_s)
		return st

	def _recover(self, h: _Harness, *, head_ref: str = "ai/issue-5", env: dict[str, str] | None = None,
			prelude: str = "", times: int = 1) -> str:
		call = f'_merge_lease_waiter_recovery 5 {self.ENTRY_HEAD} main {head_ref}; echo "rc=$?"\n'
		res = h.lib(prelude + call * times, {"REVIEW_FINAL_CI_WORKFLOW": "ci.yml", **(env or {})})
		self.assertEqual(res.returncode, 0, res.stderr)
		return res.stdout + res.stderr

	# Classification -------------------------------------------------------

	def test_waiter_recovery_is_soft_and_waiter_recovered_is_hard(self) -> None:
		soft = f"5:{self.ENTRY_HEAD}:waiter_recovery"
		hard = f"5:{self.ENTRY_HEAD}:waiter_recovered"
		h = _Harness({})
		res = h.lib(f'''
_merge_lease_skip_is_soft {soft}; echo "soft_rc=$?"
_merge_lease_skip_is_soft {hard}; echo "hard_rc=$?"
echo "HARD:$(_merge_lease_skips_hard "$(printf '%s\\n%s' {soft} {hard})" | tr '\\n' ' ')"
echo "SOFT:$(_merge_lease_skips_soft "$(printf '%s\\n%s' {soft} {hard})" | tr '\\n' ' ')"
''')
		self.assertEqual(res.returncode, 0, res.stderr)
		self.assertIn("soft_rc=0\n", res.stdout)
		self.assertIn("hard_rc=1\n", res.stdout)
		self.assertIn(f"HARD:{hard} \n", res.stdout)
		self.assertIn(f"SOFT:{soft} \n", res.stdout)
		self.assertEqual(h.calls, [])

	def test_grant_write_keeps_a_recovered_head_as_the_hard_marker(self) -> None:
		for token in ("waiter_recovery", "waiter_recovered"):
			with self.subTest(token=token):
				h = _Harness({})
				res = h.lib(f'MERGE_LEASE_SKIPS="7:{_sha(7)}:expired"$\'\\n\'"5:{self.ENTRY_HEAD}:{token}"; '
					f'_merge_lease_skip_block 5:{self.ENTRY_HEAD}; echo')
				self.assertEqual(res.returncode, 0, res.stderr)
				self.assertEqual(res.stdout.strip().splitlines(),
					[f"skip=7:{_sha(7)}:expired", f"skip=5:{self.ENTRY_HEAD}:waiter_recovered"])

	def test_release_of_a_recovered_head_stays_hard(self) -> None:
		for prev in ("waiter_recovery", "waiter_recovered"):
			# Review feedback on #11227: a hard release reason keeps the marker too.
			for why in ("expired", "revoked_idle", "revoked_no_head_gate", "revoked_final_ci_failed", "revoked_draft"):
				with self.subTest(prev=prev, why=why):
					h = _Harness({})
					res = h.lib(f'MERGE_LEASE_SKIPS="5:{self.ENTRY_HEAD}:{prev}"; '
						f'_merge_lease_skip_release_token 5 {self.ENTRY_HEAD} {why}')
					self.assertEqual(res.returncode, 0, res.stderr)
					self.assertEqual(res.stdout.strip(), "waiter_recovered")
			# A soft live-copy reason and released_conflict keep their own token
			# (documented residual, as for `unparked_green_spent`).
			for why in ("revoked_claude_live_copy_unknown", "released_conflict"):
				with self.subTest(prev=prev, why=why):
					h = _Harness({})
					res = h.lib(f'MERGE_LEASE_SKIPS="5:{self.ENTRY_HEAD}:{prev}"; '
						f'_merge_lease_skip_release_token 5 {self.ENTRY_HEAD} {why}')
					self.assertEqual(res.returncode, 0, res.stderr)
					self.assertEqual(res.stdout.strip(), why)
		# Unchanged without a recovery marker.
		h = _Harness({})
		res = h.lib(f'MERGE_LEASE_SKIPS="5:{self.ENTRY_HEAD}:expired_unparked"; _merge_lease_skip_release_token 5 {self.ENTRY_HEAD} revoked_idle')
		self.assertEqual(res.stdout.strip(), "revoked_idle_unparked")

	# Action (b): soften once ------------------------------------------------

	def test_parked_unparked_entry_on_a_long_green_head_softens_once(self) -> None:
		for old in ("expired_unparked", "revoked_idle_unparked"):
			with self.subTest(old=old):
				other = f"7:{_sha(7)}:expired"
				entry = f"5:{self.ENTRY_HEAD}:{old}"
				st = self._state([other, entry])
				h = _Harness(st)
				before = h.record()
				out = self._recover(h)
				self.assertEqual(_wr_lines(out), [f"{_WR_LINE} pr=5 head={self.ENTRY_HEAD} action=softened"])
				# Only that one line changes (a trailing newline after an empty
				# `paths:` block is not kept by the shell read; no parser reads it).
				self.assertEqual(h.record().rstrip("\n"),
					before.replace(f"skip={entry}\n", f"skip=5:{self.ENTRY_HEAD}:waiter_recovery\n").rstrip("\n"))
				self.assertEqual(_skips(h.record()), [other, f"5:{self.ENTRY_HEAD}:waiter_recovery"])
				self.assertNotIn("dispatches", "\n".join(h.calls))
				# A second call finds `waiter_recovery`, not an `_unparked` entry.
				out = self._recover(h)
				self.assertEqual(_wr_lines(out), [])

	def test_no_soften_when_any_condition_is_missing(self) -> None:
		entry = f"5:{self.ENTRY_HEAD}:expired_unparked"
		cases = {
			"too_young": (self._state([entry], age_s=3600), [entry]),
			"final_failure": (self._state([entry], final="failure"), [entry]),
			"final_pending": (self._state([entry], final="pending"), [entry]),
			"gate_failure": (self._state([entry], gate="failure"), [entry]),
			"gate_absent": (self._state([entry], gate=None), [entry]),
			"gate_other_login": (self._state([entry], gate_login="mallory"), [entry]),
			"holder": (self._state([entry], holder=True), [entry]),
		}
		for why in ("waiter_recovered", "expired", "revoked_draft"):
			e = f"5:{self.ENTRY_HEAD}:{why}"
			cases[why] = (self._state([e]), [e])
		cases["missing"] = (self._state([f"7:{_sha(7)}:expired_unparked"]), [f"7:{_sha(7)}:expired_unparked"])
		for name, (st, skips) in cases.items():
			with self.subTest(case=name):
				h = _Harness(st)
				before = h.record()
				out = self._recover(h)
				self.assertEqual(_wr_lines(out), [], out)
				self.assertEqual(h.record(), before)
				self.assertEqual(_skips(h.record()), skips)
				self.assertFalse(any("POST" in c and "git/commits" in c for c in h.calls), h.calls)

	def test_reposted_success_keeps_the_green_since_time(self) -> None:
		# Review feedback on #11227: a review or judge run that re-posts
		# `success` on the unchanged head must not restart the window; a
		# non-success status in between does.
		# An older head-gate `success` from another login does not start the
		# window of the pipeline's own success either (review feedback).
		entry = f"5:{self.ENTRY_HEAD}:expired_unparked"
		for name, interrupted in (("reposted", False), ("interrupted", True), ("foreign_older", True)):
			with self.subTest(case=name):
				st = self._state([entry], gate_login="mallory" if name == "foreign_older" else "pipeline-bot")
				if name == "interrupted":
					_wr_status(st, self.ENTRY_HEAD, "ai-review/head-gate", "failure", age_s=7200)
				_wr_status(st, self.ENTRY_HEAD, "ai-review/head-gate", "success", age_s=60)
				_wr_status(st, self.ENTRY_HEAD, "ci/final", "success", age_s=60)
				h = _Harness(st)
				out = self._recover(h)
				if interrupted:
					self.assertEqual(_wr_lines(out), [], out)
					self.assertEqual(_skips(h.record()), [entry])
				else:
					self.assertEqual(_wr_lines(out), [f"{_WR_LINE} pr=5 head={self.ENTRY_HEAD} action=softened"], out)
					self.assertEqual(_skips(h.record()), [f"5:{self.ENTRY_HEAD}:waiter_recovery"])

	def test_lost_race_and_write_failure_are_logged(self) -> None:
		entry = f"5:{self.ENTRY_HEAD}:revoked_idle_unparked"
		for rc, action in ((3, "soften_lost_race"), (1, "soften_failed")):
			with self.subTest(rc=rc):
				h = _Harness(self._state([entry]))
				out = self._recover(h, prelude=f"_merge_lease_cas_commit() {{ return {rc}; }}\n")
				self.assertEqual(_wr_lines(out), [f"{_WR_LINE} pr=5 head={self.ENTRY_HEAD} action={action}"])
				self.assertEqual(out.count("::warning::"), 1 if rc == 1 else 0, out)
				self.assertEqual(_skips(h.record()), [entry])

	def test_end_to_end_the_softened_waiter_is_granted_and_marked_recovered(self) -> None:
		entry = f"5:{self.ENTRY_HEAD}:expired_unparked"
		st = self._state([entry])
		h = _Harness(st)
		# Before the recovery the tick passes the parked waiter over.
		res = h.train_fn('_mt_merge_lease_tick "${PRS_JSONL}" ""', {"PRS_JSONL": _p2_jsonl([_pull(5)], {"5": [WAIT]})})
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=skip_head_unchanged", res.stdout + res.stderr)
		out = self._recover(h)
		self.assertIn(f"{_WR_LINE} pr=5 head={self.ENTRY_HEAD} action=softened", out)
		res = h.train_fn('_mt_merge_lease_tick "${PRS_JSONL}" ""', {"PRS_JSONL": _p2_jsonl([_pull(5)], {"5": [WAIT]})})
		tick = res.stdout + res.stderr
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", tick)
		rec = h.record()
		self.assertIn("pr=5", rec)
		self.assertEqual(_skips(rec), [f"5:{self.ENTRY_HEAD}:waiter_recovered"])
		# Never twice: the recovered head is no `_unparked` entry any more.
		self.assertEqual(_wr_lines(self._recover(h)), [])

	# Action (a): dispatch the missing final CI -----------------------------

	_ENSURE_STUB = ('_pr_ensure_final_ci() { echo "ENSURE $* no_update=${PR_FINAL_CI_WIRING_NO_UPDATE:-} wf=${REVIEW_FINAL_CI_WORKFLOW:-}"; '
		'PR_FINAL_CI_OUTCOME=dispatched; return 0; }\n')

	def test_missing_final_ci_is_dispatched_once_per_head(self) -> None:
		h = _Harness(self._state([], final=None))
		out = self._recover(h, prelude=self._ENSURE_STUB, times=2)
		self.assertEqual([ln for ln in out.splitlines() if ln.startswith("ENSURE ")],
			[f"ENSURE owner/repo 5 {self.ENTRY_HEAD} ai/issue-5 no_update=true wf=ci.yml"])
		self.assertEqual(_wr_lines(out), [f"{_WR_LINE} pr=5 head={self.ENTRY_HEAD} action=final_ci_dispatched"])
		self.assertEqual(out.count("rc=0"), 2)

	def test_no_dispatch_without_head_ref_gate_or_workflow(self) -> None:
		for name, st, kwargs in (
			("no_head_ref", self._state([], final=None), {"head_ref": "''"}),
			("gate_pending", self._state([], final=None, gate="pending"), {}),
			("no_workflow", self._state([], final=None), {"env": {"REVIEW_FINAL_CI_WORKFLOW": ""}}),
			("bad_workflow", self._state([], final=None), {"env": {"REVIEW_FINAL_CI_WORKFLOW": "../x.yml"}}),
		):
			with self.subTest(case=name):
				h = _Harness(st)
				out = self._recover(h, prelude=self._ENSURE_STUB, **kwargs)
				self.assertNotIn("ENSURE ", out)
				self.assertEqual(_wr_lines(out), [])

	def test_failed_ensure_logs_final_ci_failed(self) -> None:
		h = _Harness(self._state([], final=None))
		out = self._recover(h, prelude='_pr_ensure_final_ci() { PR_FINAL_CI_OUTCOME=""; return 1; }\n')
		self.assertEqual(_wr_lines(out), [f"{_WR_LINE} pr=5 head={self.ENTRY_HEAD} action=final_ci_failed"])
		self.assertIn("rc=0", out)

	# Off switch ---------------------------------------------------------------

	def test_flag_off_or_invalid_makes_no_call_and_no_write(self) -> None:
		entry = f"5:{self.ENTRY_HEAD}:expired_unparked"
		for value, warns in (("false", 0), ("FALSE", 0), ("bogus", 1)):
			with self.subTest(value=value):
				h = _Harness(self._state([entry]))
				before = h.record()
				out = self._recover(h, env={"MERGE_LEASE_WAITER_RECOVERY_ENABLED": value}, prelude=self._ENSURE_STUB, times=2)
				self.assertEqual(h.calls, [])
				self.assertEqual(h.record(), before)
				self.assertEqual(_wr_lines(out), [])
				self.assertEqual(out.count("::warning::MERGE_LEASE_WAITER_RECOVERY_ENABLED=<invalid>"), warns, out)
				self.assertNotIn("bogus", out, "the invalid value is never echoed")
		for value in ("", "true", " TRUE "):
			with self.subTest(value=value):
				h = _Harness({})
				res = h.lib('_merge_lease_waiter_recovery_enabled; echo "rc=$?"', {"MERGE_LEASE_WAITER_RECOVERY_ENABLED": value})
				self.assertEqual(res.stdout.strip(), "rc=0")
		h = _Harness({})
		env = {k: v for k, v in h.env.items()}
		res = subprocess.run(["bash", "-c", f'source {str(LIB)!r}; _merge_lease_waiter_recovery_enabled; echo "rc=$?"'],
			env=env, capture_output=True, text=True, timeout=60)
		self.assertEqual(res.stdout.strip().splitlines()[-1], "rc=0")


# Lease scan rotation (AUD-001 of the 2026-12-12 issue/PR audit; Refs #11209).
# The tick inspects at most 10 waiters per base and dispatches at most one
# final CI per base per tick; with the cap hit and the budget unused, one
# dispatch-only probe rotates over the waiters past the cap by
# GITHUB_RUN_NUMBER, so a waiter past the cap gets the dispatch within |R|
# ticks and grants are unchanged. MERGE_LEASE_QUEUE_STARVED names starved waiters.
_ROT_FCI = {"REVIEW_FINAL_CI_WORKFLOW": "ci.yml"}
_STARVED_RE = re.compile(r"^MERGE_LEASE_QUEUE_STARVED pr=\d+ base=main label_age_min=(\d+|unknown) "
	r"final_ci=(none|pending|success|failure|unknown) skip=[a-z_]+$")


def _rot_ci_final(st: dict, num: int, state: str) -> None:
	st.setdefault("statuses", {}).setdefault(_sha(num), []).insert(0,
		{"context": "ci/final", "state": state, "creator": {"login": "github-actions[bot]"}})


def _rot_free(pulls: list[dict]) -> dict:
	"""Free lease updated now (no idle ready_fallback); every PR waits and has a head gate."""
	st = {"pulls": pulls, "labels": {str(p["number"]): [WAIT] for p in pulls},
		"files": {str(p["number"]): [f"f{p['number']}.py"] for p in pulls}}
	_seed_lease(st, _record(3, state="released", paths="", updated=int(time.time())))
	_gates_ok(st, *[p["number"] for p in pulls])
	return st


def _rot_tick(st: dict, env: dict[str, str] | None = None, updated_at: dict[int, str] | None = None) -> tuple[_Harness, str]:
	rows = []
	for line in _p2_jsonl(st["pulls"], st["labels"]).splitlines():
		row = json.loads(line)
		if updated_at and row["number"] in updated_at:
			row["updated_at"] = updated_at[row["number"]]
		rows.append(json.dumps(row))
	h = _Harness(st)
	res = h.train_fn('_mt_merge_lease_tick "${PRS_JSONL}" ""', {"PRS_JSONL": "\n".join(rows), **_ROT_FCI, **(env or {})})
	return h, res.stdout + res.stderr


def _rot_dispatched_prs(h: _Harness) -> list[int]:
	out = []
	for d in h.state.get("dispatched", []):
		if "ci.yml" not in d:
			continue
		m = re.search(r"pr_number=(\d+)", " ".join(d))
		if m:
			out.append(int(m.group(1)))
	return out


def _rot_skipped(out: str) -> list[int]:
	return [int(m) for m in re.findall(r"^MERGE_LEASE pr=(\d+) base=main mode=tick outcome=skipped reason=final_ci_pending$", out, re.M)]


def _rot_probed(out: str) -> list[int]:
	return [int(m) for m in re.findall(r"^MERGE_LEASE pr=(\d+) base=main mode=tick outcome=skipped reason=\S+(?: blocker=\d+)? scan=rotation$", out, re.M)]


def _rot_api_calls(h: _Harness) -> int:
	return sum(1 for c in h.calls if c.split()[:2] == ["gh", "api"])


def _rot_iso(age_s: int) -> str:
	return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(time.time()) - age_s))


class LeaseScanRotation(unittest.TestCase):
	NUMS = list(range(101, 113))

	def _tail_absent(self) -> dict:
		st = _rot_free([_pull(n) for n in self.NUMS])
		for n in self.NUMS[:-1]:
			_rot_ci_final(st, n, "pending")
		return st

	def _waiter_past_cap(self, extra: dict[str, str]) -> None:
		# R = [111, 112] past the 10-candidate cap: run 1 probes 112, run 2 probes 111.
		hits = []
		for run in ("1", "2"):
			h, out = _rot_tick(self._tail_absent(), {**extra, "GITHUB_RUN_NUMBER": run})
			self.assertLessEqual(len(_rot_dispatched_prs(h)), 1, out)
			self.assertEqual(_rot_skipped(out), self.NUMS[:10], out)
			self.assertEqual(len(_rot_probed(out)), 1, out)
			hits += _rot_dispatched_prs(h)
		self.assertEqual(hits, [112], "the 12th waiter gets a final-CI dispatch within |R| = 2 ticks")
		h, out = _rot_tick(self._tail_absent(), {**extra, "GITHUB_RUN_NUMBER": "1", "MERGE_LEASE_SCAN_ROTATION_ENABLED": "false"})
		self.assertEqual(_rot_dispatched_prs(h), [], out)
		self.assertEqual(_rot_skipped(out), self.NUMS[:10], out)
		self.assertEqual(_rot_probed(out), [], out)

	def test_waiter_past_the_cap_gets_final_ci_dispatch_within_n_ticks(self) -> None:
		self._waiter_past_cap({})

	def test_multi_holder_waiter_past_the_cap_gets_final_ci_dispatch(self) -> None:
		self._waiter_past_cap({"MERGE_LEASE_MAX_HOLDERS": "2"})

	def test_probe_skip_of_ineligible_waiter_is_logged_and_dispatch_only(self) -> None:
		# Run 1 probes 112 (R = [111, 112]); 112 has no head gate. The probe logs
		# the skip with scan=rotation, dispatches nothing, keeps the wait label,
		# and the starved log does not report the probed waiter as scan_cap.
		for holders in ("1", "2"):
			st = self._tail_absent()
			st["statuses"].pop(_sha(112), None)
			h, out = _rot_tick(st, {"MERGE_LEASE_MAX_HOLDERS": holders, "GITHUB_RUN_NUMBER": "1"})
			self.assertEqual(_rot_skipped(out), self.NUMS[:10], (holders, out))
			self.assertEqual(_rot_probed(out), [112], (holders, out))
			self.assertIn("MERGE_LEASE pr=112 base=main mode=tick outcome=skipped reason=no_head_gate scan=rotation", out.splitlines(), (holders, out))
			self.assertEqual(_rot_dispatched_prs(h), [], (holders, out))
			self.assertIn(WAIT, h.state["labels"]["112"], (holders, out))
			self.assertEqual([ln for ln in out.splitlines() if ln.startswith("MERGE_LEASE_QUEUE_STARVED")], [
				"MERGE_LEASE_QUEUE_STARVED pr=111 base=main label_age_min=unknown final_ci=unknown skip=scan_cap",
			], (holders, out))

	def test_one_final_ci_dispatch_per_base_per_tick(self) -> None:
		# The scan spends the budget on 101: no probe, and the same API calls as with the switch off.
		for holders in ("1", "2"):
			counts: dict[str, int] = {}
			for switch in ("true", "false"):
				st = _rot_free([_pull(n) for n in self.NUMS])
				h, out = _rot_tick(st, {"MERGE_LEASE_MAX_HOLDERS": holders, "GITHUB_RUN_NUMBER": "1",
					"MERGE_LEASE_SCAN_ROTATION_ENABLED": switch})
				self.assertEqual(_rot_dispatched_prs(h), [101], out)
				self.assertEqual(len(_rot_skipped(out)), 10, out)
				self.assertEqual(_rot_probed(out), [], out)
				counts[switch] = _rot_api_calls(h)
			self.assertEqual(counts["true"], counts["false"], (holders, counts))

	def test_first_ready_grant_and_priority_lane_unchanged(self) -> None:
		ready = (110, 112)
		for holders in ("1", "2"):
			# 110 (position 10) and 112 (position 12) are ready; run 1 would probe
			# 112, which is never granted ahead of 110.
			pulls = [dict(_pull(n), mergeable=True, mergeable_state="clean") if n in ready else _pull(n) for n in self.NUMS]
			st = _rot_free(pulls)
			for n in self.NUMS:
				_rot_ci_final(st, n, "success" if n in ready else "pending")
			h, out = _rot_tick(st, {"MERGE_LEASE_MAX_HOLDERS": holders, "GITHUB_RUN_NUMBER": "1"})
			granted = re.findall(r"^MERGE_LEASE pr=(\d+) base=main mode=tick outcome=granted reason=(\S+)", out, re.M)
			self.assertEqual(granted, [("110", "first_in_queue")], (holders, out))
			# Ten priority heads (forward-merge prefix) order before three plain
			# waiters with lower numbers: the scan is unchanged, and the probe
			# still reaches the plain tail (R = [101, 102, 103], run 2 -> 103).
			prio = list(range(201, 211))
			pulls = [_pull(n) for n in (101, 102, 103)] + [_pull(n, head_ref=f"auto/forward-merge-stable-{n}") for n in prio]
			st = _rot_free(pulls)
			for p in pulls:
				if p["number"] != 103:
					_rot_ci_final(st, p["number"], "pending")
			h, out = _rot_tick(st, {"MERGE_LEASE_MAX_HOLDERS": holders, "GITHUB_RUN_NUMBER": "2"})
			self.assertEqual(_rot_skipped(out), prio, (holders, out))
			self.assertEqual(_rot_probed(out), [103], (holders, out))
			self.assertEqual(_rot_dispatched_prs(h), [103], (holders, out))

	def test_switch_false_restores_queue_order(self) -> None:
		for holders in ("1", "2"):
			outs = []
			for switch in ("false", "true"):
				st = _rot_free([_pull(n) for n in self.NUMS])
				for n in self.NUMS:
					_rot_ci_final(st, n, "pending")
				h, out = _rot_tick(st, {"MERGE_LEASE_MAX_HOLDERS": holders, "GITHUB_RUN_NUMBER": "2",
					"MERGE_LEASE_SCAN_ROTATION_ENABLED": switch})
				self.assertEqual(_rot_skipped(out), self.NUMS[:10], out)
				outs.append([ln for ln in out.splitlines() if ln.startswith("MERGE_LEASE pr=") and not ln.endswith(" scan=rotation")])
				if switch == "false":
					self.assertEqual(_rot_probed(out), [], out)
				else:
					# Rotation on, run 2: R = [111, 112], the probe visits 111; only 112 is starved.
					self.assertEqual(_rot_probed(out), [111], out)
					self.assertEqual([ln for ln in out.splitlines() if ln.startswith("MERGE_LEASE_QUEUE_STARVED")], [
						"MERGE_LEASE_QUEUE_STARVED pr=112 base=main label_age_min=unknown final_ci=unknown skip=scan_cap",
					], out)
			self.assertEqual(outs[0], outs[1])

	def test_queue_starved_line_format(self) -> None:
		old = _rot_iso(13 * 3600)
		for holders in ("1", "2"):
			st = _rot_free([_pull(n) for n in self.NUMS])
			for n in self.NUMS[1:]:
				_rot_ci_final(st, n, "pending")
			ages = {n: old for n in self.NUMS}
			ages[105] = _rot_iso(60)
			h, out = _rot_tick(st, {"MERGE_LEASE_MAX_HOLDERS": holders}, updated_at=ages)
			lines = [ln for ln in out.splitlines() if ln.startswith("MERGE_LEASE_QUEUE_STARVED")]
			for ln in lines:
				self.assertRegex(ln, _STARVED_RE)
			by_pr = {int(re.search(r"pr=(\d+)", ln).group(1)): ln for ln in lines}
			self.assertRegex(by_pr[101], r"^MERGE_LEASE_QUEUE_STARVED pr=101 base=main label_age_min=7[78]\d final_ci=none skip=final_ci_pending$")
			self.assertRegex(by_pr[102], r"^MERGE_LEASE_QUEUE_STARVED pr=102 base=main label_age_min=\d+ final_ci=pending skip=final_ci_pending$")
			self.assertRegex(by_pr[111], r"^MERGE_LEASE_QUEUE_STARVED pr=111 base=main label_age_min=\d+ final_ci=unknown skip=scan_cap$")
			self.assertRegex(by_pr[112], r" final_ci=unknown skip=scan_cap$")
			self.assertNotIn(105, by_pr, "a fresh waiter is not starved")
			self.assertEqual(sorted(by_pr), [n for n in self.NUMS if n != 105])
			# Without updated_at: only waiters the cap passed over, with unknown age.
			st = _rot_free([_pull(n) for n in self.NUMS])
			for n in self.NUMS:
				_rot_ci_final(st, n, "pending")
			h, out = _rot_tick(st, {"MERGE_LEASE_MAX_HOLDERS": holders})
			lines = [ln for ln in out.splitlines() if ln.startswith("MERGE_LEASE_QUEUE_STARVED")]
			self.assertEqual(lines, [
				"MERGE_LEASE_QUEUE_STARVED pr=111 base=main label_age_min=unknown final_ci=unknown skip=scan_cap",
				"MERGE_LEASE_QUEUE_STARVED pr=112 base=main label_age_min=unknown final_ci=unknown skip=scan_cap",
			], out)
		# The granted PR and a waiter unlabelled this tick (103, no head gate)
		# never get a line; waiters after the grant are not_scanned.
		pulls = [_pull(102), _pull(103), dict(_pull(104), mergeable=True, mergeable_state="clean"), _pull(105)]
		st = _rot_free(pulls)
		st["statuses"].pop(_sha(103), None)
		_rot_ci_final(st, 102, "pending")
		_rot_ci_final(st, 104, "success")
		_rot_ci_final(st, 105, "pending")
		h, out = _rot_tick(st, {"MERGE_LEASE_MAX_HOLDERS": "1"}, updated_at={n: old for n in (102, 103, 104, 105)})
		self.assertIn("pr=104 base=main mode=tick outcome=granted", out)
		self.assertIn("pr=103 base=main mode=tick outcome=skipped reason=", out)
		lines = [ln for ln in out.splitlines() if ln.startswith("MERGE_LEASE_QUEUE_STARVED")]
		for ln in lines:
			self.assertRegex(ln, _STARVED_RE)
		self.assertEqual(sorted(int(re.search(r"pr=(\d+)", ln).group(1)) for ln in lines), [102, 105], out)
		self.assertTrue(any(ln.endswith("pr=105 base=main label_age_min=" + ln.split("label_age_min=")[1].split()[0] + " final_ci=unknown skip=not_scanned") for ln in lines), out)


# Issue #11224 (Refs #11209): a parked `_unparked` head with green statuses is
# un-parked once after 2 x MERGE_LEASE_MAX_HOLD_MINUTES (default 720 minutes).
CAP_OLD = int(time.time()) - 2 * 720 * 60 - 600


def _ci_final(st: dict, sha: str, state: str = "success", login: str = "ci-bot") -> None:
	st.setdefault("statuses", {}).setdefault(sha, []).insert(0,
		{"context": "ci/final", "state": state, "creator": {"login": login}})


def _with_parked(record: str, *lines: str) -> str:
	return record.replace("\npaths:", "".join(f"\nparked_at={ln}" for ln in lines) + "\npaths:", 1)


GREEN_LOG = "MERGE_LEASE pr=5 base=main mode=tick outcome=unparked reason=green_after_cap\n"
HELD5 = "MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=skip_head_unchanged\n"


class GreenUnparkAfterCap(unittest.TestCase):
	def _free(self, entry: str, *, parked_at: int | None = CAP_OLD, updated: int | None = None,
			gate: str | None = "success", gate_login: str = "pipeline-bot", final: str | None = "success") -> dict:
		st = {"pulls": [_pull(5), _pull(6)], "labels": {"5": [WAIT], "6": [WAIT]}, "files": {"5": ["a"], "6": ["b"]}}
		rec = _record(3, state="released", paths="", skips=[entry], updated=updated)
		if parked_at is not None:
			rec = _with_parked(rec, f"5:{_sha(5)}:{parked_at}")
		_seed_lease(st, rec)
		_gates_ok(st, 6)
		if final is not None:
			_ci_final(st, _sha(5), final)
		if gate is not None:
			_head_gate(st, _sha(5), gate, gate_login)
		return st

	def test_a_green_parked_head_is_unparked_once_after_the_cap(self) -> None:
		for why in ("expired_unparked", "revoked_idle_unparked"):
			with self.subTest(why=why):
				h, out = _p2_tick(self._free(f"5:{_sha(5)}:{why}"))
				self.assertIn(GREEN_LOG, out)
				self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted reason=first_in_queue", out)
				self.assertLess(out.index(GREEN_LOG), out.index("pr=5 base=main mode=tick outcome=granted"))
				self.assertNotIn(HELD5, out)
				rec = h.record()
				self.assertIn("pr=5", rec)
				self.assertEqual(_skips(rec), [f"5:{_sha(5)}:unparked_green_spent"])
				self.assertNotIn("parked_at=", rec, "a holder's own marker carries no park time")
				self.assertNotIn(WAIT, h.state["labels"]["5"])

	def test_the_updated_time_is_the_fallback_without_a_park_time(self) -> None:
		h, out = _p2_tick(self._free(f"5:{_sha(5)}:expired_unparked", parked_at=None, updated=CAP_OLD))
		self.assertIn(GREEN_LOG, out)
		self.assertEqual(_skips(h.record()), [f"5:{_sha(5)}:unparked_green_spent"])

	def test_a_spent_head_is_never_unparked_twice(self) -> None:
		entry = f"5:{_sha(5)}:unparked_green_spent"
		h, out = _p2_tick(self._free(entry, updated=CAP_OLD))
		self.assertIn(HELD5, out)
		self.assertIn("pr=6 base=main mode=tick outcome=granted", out)
		self.assertNotIn("outcome=unparked", out)
		self.assertIn(WAIT, h.state["labels"]["5"])
		self.assertEqual(_skips(h.record()), [entry])
		self.assertEqual(_calls_with(h, f"commits/{_sha(5)}/statuses"), 0, h.calls)

	def test_a_spent_head_released_again_stays_spent(self) -> None:
		h = _Harness({})
		res = h.lib(f'MERGE_LEASE_SKIPS="4:{_sha(4)}:unparked_green_spent"; '
			f'for a in "4 {_sha(4)} expired" "4 {_sha(4)} revoked_idle" "4 {_sha(4)} revoked_no_head_gate" '
			f'"4 {_sha(4)} revoked_draft" "4 {_sha(4)} revoked_final_ci_failed" '
			f'"4 {_sha(4)} revoked_claude_live_copy_unknown" "4 {_sha(4)} released_conflict" '
			f'"4 {"e" * 40} expired" "4 {"e" * 40} revoked_draft"; '
			'do set -- $a; echo "T $(_merge_lease_skip_release_token "$1" "$2" "$3")"; done; '
			f'_merge_lease_skip_block "4:{_sha(4)}"')
		# A hard reason keeps the spent marker (hard either way); the soft
		# live-copy reason (#10612), released_conflict (read by exact name, D6)
		# and another head keep their own token.
		self.assertEqual([ln for ln in res.stdout.splitlines() if ln.startswith("T ")],
			["T unparked_green_spent", "T unparked_green_spent", "T unparked_green_spent", "T unparked_green_spent",
				"T unparked_green_spent", "T revoked_claude_live_copy_unknown", "T released_conflict", "T expired",
				"T revoked_draft"],
			res.stderr)
		self.assertIn(f"skip=4:{_sha(4)}:unparked_green_spent", res.stdout, "a grant keeps the spent marker")
		for why in ("expired", "revoked_idle"):
			with self.subTest(why=why):
				marker = f"4:{_sha(4)}:unparked_green_spent"
				st = {"pulls": [_pull(4)]}
				if why == "expired":
					_seed_lease(st, _record(4, expires=int(time.time()) - 5, skips=[marker]))
				else:
					_seed_lease(st, _record(4, updated=OLD, acquired=OLD, skips=[marker]))
				_head_gate(st, _sha(4))
				h, out = _p2_tick(st)
				self.assertIn(f"outcome=released reason={why}", out)
				rec = h.record()
				self.assertEqual(_skips(rec), [marker])
				self.assertNotIn("parked_at=", rec)

	def test_a_release_write_stamps_the_park_time(self) -> None:
		st = {"pulls": [_pull(4)]}
		_seed_lease(st, _record(4, expires=int(time.time()) - 5, skips=[f"4:{_sha(4)}:expired_unparked"]))
		_head_gate(st, _sha(4))
		before = int(time.time())
		h, out = _p2_tick(st)
		after = int(time.time())
		self.assertIn("outcome=released reason=expired", out)
		rec = h.record()
		self.assertEqual(_skips(rec), [f"4:{_sha(4)}:expired_unparked"])
		stamps = re.findall(rf"^parked_at=4:{_sha(4)}:(\d+)$", rec, re.M)
		self.assertEqual(len(stamps), 1, rec)
		self.assertTrue(before <= int(stamps[0]) <= after, rec)
		self.assertLess(rec.index("skip="), rec.index("parked_at="))
		self.assertLess(rec.index("parked_at="), rec.index("paths:"))

	def test_a_head_without_both_green_statuses_stays_hard(self) -> None:
		entry = f"5:{_sha(5)}:expired_unparked"
		cases = {
			"gate_pending": {"gate": "pending"},
			"gate_failure": {"gate": "failure"},
			"gate_other_login": {"gate_login": "someone-else"},
			"gate_absent": {"gate": None},
			"final_pending": {"final": "pending"},
			"final_failure": {"final": "failure"},
			"final_absent": {"final": None},
			"statuses_read_fails": {},
		}
		for name, kw in cases.items():
			with self.subTest(case=name):
				st = self._free(entry, **kw)
				if name == "statuses_read_fails":
					st["fail"] = [f"commits/{_sha(5)}/statuses"]
				h, out = _p2_tick(st)
				self.assertIn(HELD5, out)
				self.assertIn("pr=6 base=main mode=tick outcome=granted", out)
				self.assertNotIn("outcome=unparked", out)
				self.assertIn(WAIT, h.state["labels"]["5"])
				rec = h.record()
				self.assertEqual(_skips(rec), [entry])
				self.assertIn(f"parked_at=5:{_sha(5)}:{CAP_OLD}\n", rec, "the park time is kept")

	def test_a_head_inside_the_cap_stays_hard_with_no_statuses_read(self) -> None:
		entry = f"5:{_sha(5)}:revoked_idle_unparked"
		for name, kw in (("recent_park_time", {"parked_at": int(time.time()) - 3600, "updated": CAP_OLD}),
				("recent_updated_fallback", {"parked_at": None}),
				("future_park_time", {"parked_at": int(time.time()) + 3600, "updated": CAP_OLD})):
			with self.subTest(case=name):
				h, out = _p2_tick(self._free(entry, **kw))
				self.assertIn(HELD5, out)
				self.assertNotIn("outcome=unparked", out)
				self.assertEqual(_skips(h.record()), [entry])
				self.assertEqual(_calls_with(h, f"commits/{_sha(5)}/statuses"), 0, h.calls)

	def test_other_hard_reasons_are_unchanged(self) -> None:
		# Issue #11787: the final-CI-failed tokens clear on a green re-run
		# (FinalCiGreenUnpark), so they are no longer in this list.
		for why in ("revoked_draft", "revoked_skip_ai"):
			with self.subTest(why=why):
				entry = f"5:{_sha(5)}:{why}"
				h, out = _p2_tick(self._free(entry, parked_at=None, updated=CAP_OLD))
				self.assertIn(HELD5, out)
				self.assertIn("pr=6 base=main mode=tick outcome=granted", out)
				self.assertNotIn("outcome=unparked", out)
				rec = h.record()
				self.assertEqual(_skips(rec), [entry])
				self.assertNotIn("parked_at=", rec)
				self.assertEqual(_calls_with(h, f"commits/{_sha(5)}/statuses"), 0, h.calls)

	def test_switch_false_restores_the_hard_rule(self) -> None:
		off = {"MERGE_LEASE_GREEN_UNPARK_ENABLED": "false"}
		entry = f"5:{_sha(5)}:expired_unparked"
		h, out = _p2_tick(self._free(entry), env=off)
		self.assertIn(HELD5, out)
		self.assertNotIn("outcome=unparked", out)
		rec = h.record()
		self.assertEqual(_skips(rec), [entry])
		self.assertNotIn("parked_at=", rec)
		st = {"pulls": [_pull(4)]}
		_seed_lease(st, _record(4, expires=int(time.time()) - 5, skips=[f"4:{_sha(4)}:expired_unparked"]))
		h, out = _p2_tick(st, env=off)
		self.assertIn("outcome=released reason=expired", out)
		self.assertNotIn("parked_at=", h.record())

	def test_park_time_normalize_and_due_helpers(self) -> None:
		h = _Harness({})
		a, b = _sha(5), _sha(6)
		res = h.lib(f'_merge_lease_parked_at_normalize "5:{a}:100"$\'\\n\'"6:{b}:300"$\'\\n\'"bad"$\'\\n\'"5:{a}:x"$\'\\n\'"0:{a}:1"$\'\\n\'"5:{a}:200"')
		self.assertEqual(res.stdout, f"6:{b}:300\n5:{a}:200\n", res.stderr)
		many = "$'\\n'".join(f'"{n}:{_sha(n)}:{n}"' for n in range(1, 61))
		res = h.lib(f'_merge_lease_parked_at_normalize {many} | wc -l')
		self.assertEqual(res.stdout.strip(), "50", res.stderr)
		now = int(time.time())
		skips = "$'\\n'".join(f'"{e}"' for e in (f"5:{_sha(5)}:expired_unparked", f"6:{_sha(6)}:revoked_idle_unparked",
			f"7:{_sha(7)}:expired_unparked", f"8:{_sha(8)}:expired_unparked", f"9:{_sha(9)}:revoked_draft",
			f"10:{_sha(10)}:expired_unparked", f"10:{_sha(10)}:revoked_draft"))
		parked = "$'\\n'".join(f'"{e}"' for e in (f"5:{_sha(5)}:{CAP_OLD}", f"6:{_sha(6)}:{now + 3600}",
			f"8:{_sha(8)}:{CAP_OLD}", f"10:{_sha(10)}:{CAP_OLD}"))
		body = (f'MERGE_LEASE_SKIPS={skips}; MERGE_LEASE_PARKED_AT={parked}; MERGE_LEASE_UPDATED={CAP_OLD}; '
			'echo "D<$(_merge_lease_green_unpark_due "8,3")>"')
		res = h.lib(body)
		self.assertIn(f"D<5:{_sha(5)}\n7:{_sha(7)}>", res.stdout, res.stderr)
		res = h.lib(body, {"MERGE_LEASE_GREEN_UNPARK_ENABLED": "false"})
		self.assertIn("D<>", res.stdout, res.stderr)
		res = h.lib(body, {"MERGE_LEASE_REVOKE_ENABLED": "false"})
		self.assertIn("D<>", res.stdout, res.stderr)
		# The parked block: only `_unparked` entries of non-holders, known
		# times kept, a new entry stamped now.
		res = h.lib(f'MERGE_LEASE_PARKED_AT="5:{_sha(5)}:{CAP_OLD}"; '
			f'_merge_lease_parked_block "5:{_sha(5)}:expired_unparked"$\'\\n\'"6:{_sha(6)}:revoked_idle_unparked"$\'\\n\'"7:{_sha(7)}:revoked_draft"$\'\\n\'"8:{_sha(8)}:expired_unparked" "8:{_sha(8)}"')
		lines = res.stdout.splitlines()
		self.assertEqual(lines[0], f"parked_at=5:{_sha(5)}:{CAP_OLD}", res.stderr)
		self.assertRegex(lines[1], rf"^parked_at=6:{_sha(6)}:\d+$")
		self.assertEqual(len(lines), 2, res.stdout)

	def test_multi_tick_unparks_a_green_waiter_and_never_a_holder(self) -> None:
		def state(final: str) -> dict:
			st = {"pulls": [_pull(4), _pull(5)], "labels": {"4": [WAIT], "5": [WAIT]}, "files": {"5": ["b.py"]}}
			rec = _multi_record([_row(4, ["a.py"])], skips=[f"4:{_sha(4)}:expired_unparked", f"5:{_sha(5)}:expired_unparked"])
			_seed_lease(st, _with_parked(rec, f"4:{_sha(4)}:{CAP_OLD}", f"5:{_sha(5)}:{CAP_OLD}"))
			_gates_ok(st, 4, 5)
			_ci_final(st, _sha(5), final)
			return st
		h, out = _p2_tick(state("success"), env={MAXH: "2"})
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_open holders=1\n", out)
		self.assertNotIn("pr=4 base=main mode=tick outcome=unparked", out)
		self.assertIn(GREEN_LOG, out)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted reason=first_in_queue", out)
		self.assertLess(out.index(GREEN_LOG), out.index("pr=5 base=main mode=tick outcome=granted"))
		rec = h.record()
		self.assertEqual(_holders(rec), ["4", "5"])
		self.assertEqual(_skips(rec), [f"4:{_sha(4)}:expired_unparked", f"5:{_sha(5)}:unparked_green_spent"])
		self.assertNotIn("parked_at=", rec)
		h, out = _p2_tick(state("pending"), env={MAXH: "2"})
		self.assertIn(HELD5, out)
		self.assertNotIn("outcome=unparked", out)
		# PR 5 is the lone waiter, so D4 may hand it back to the sweep; its
		# entry stays hard.
		self.assertIn(f"5:{_sha(5)}:expired_unparked", _skips(h.record()))


# Issue #11787: a `revoked_final_ci_failed` / `revoked_final_ci_job_failed`
# entry whose head's final CI went green on the same SHA is granted at once on
# a confirmed head gate and a newest `ci/final` success; the grant write drops
# the entry and spends nothing.
FCI_LOG = "MERGE_LEASE pr=5 base=main mode=tick outcome=unparked reason=final_ci_green_after_failure\n"
FCI_TOKENS = ("revoked_final_ci_failed", "revoked_final_ci_job_failed")


def _fci_free(entry: str, *, gate: str | None = "success", gate_login: str = "pipeline-bot", final: str | None = "success") -> dict:
	st = {"pulls": [_pull(5), _pull(6)], "labels": {"5": [WAIT], "6": [WAIT]}, "files": {"5": ["a"], "6": ["b"]}}
	# Updated now: no age cap applies and no idle ready_fallback.
	_seed_lease(st, _record(3, state="released", paths="", skips=[entry]))
	_gates_ok(st, 6)
	if final is not None:
		_ci_final(st, _sha(5), final)
	if gate is not None:
		_head_gate(st, _sha(5), gate, gate_login)
	return st


class FinalCiGreenUnpark(unittest.TestCase):
	def test_a_green_rerun_on_the_failed_head_is_granted_and_the_entry_dropped(self) -> None:
		for maxh in ("1", "2"):
			for why in FCI_TOKENS:
				with self.subTest(maxh=maxh, why=why):
					h, out = _p2_tick(_fci_free(f"5:{_sha(5)}:{why}"), env={MAXH: maxh})
					self.assertIn(FCI_LOG, out)
					self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", out)
					self.assertLess(out.index(FCI_LOG), out.index("pr=5 base=main mode=tick outcome=granted"))
					self.assertNotIn(HELD5, out)
					self.assertNotIn("reason=green_after_cap", out)
					rec = h.record()
					self.assertIn("pr=5", rec)
					self.assertEqual([s for s in _skips(rec) if s.startswith("5:")], [], rec)
					self.assertNotIn("unparked_green_spent", rec)
					self.assertNotIn(WAIT, h.state["labels"]["5"])

	def test_a_head_still_red_or_unconfirmed_stays_held(self) -> None:
		entry = f"5:{_sha(5)}:revoked_final_ci_failed"
		cases = {
			"final_failure": {"final": "failure"},
			"final_pending": {"final": "pending"},
			"final_absent": {"final": None},
			"gate_pending": {"gate": "pending"},
			"gate_other_login": {"gate_login": "someone-else"},
			"gate_absent": {"gate": None},
		}
		for maxh in ("1", "2"):
			for name, kw in cases.items():
				with self.subTest(maxh=maxh, case=name):
					h, out = _p2_tick(_fci_free(entry, **kw), env={MAXH: maxh})
					self.assertIn(HELD5, out)
					self.assertNotIn("outcome=unparked", out)
					self.assertNotIn("pr=5 base=main mode=tick outcome=granted", out)
					self.assertIn(WAIT, h.state["labels"]["5"])
					self.assertIn(entry, _skips(h.record()))

	def test_a_running_final_ci_with_an_older_success_stays_held(self) -> None:
		# revoked_final_ci_job_failed is written while the run still runs, so the
		# newest ci/final can be an older success on the same head.
		live = {"id": 41, "name": "CI", "status": "in_progress", "event": "pull_request", "created_at": _iso(60)}
		for maxh in ("1", "2"):
			for why in FCI_TOKENS:
				with self.subTest(maxh=maxh, why=why):
					entry = f"5:{_sha(5)}:{why}"
					st = _fci_free(entry)
					st["runs"] = {_sha(5): [live]}
					h, out = _p2_tick(st, env={MAXH: maxh})
					self.assertNotIn("outcome=unparked", out)
					self.assertNotIn("pr=5 base=main mode=tick outcome=granted", out)
					self.assertIn(WAIT, h.state["labels"]["5"])
					self.assertIn(entry, _skips(h.record()))

	def test_an_unreadable_checks_read_stays_held(self) -> None:
		# A failed required-checks read leaves MERGE_LEASE_CI_ACTIVE=unknown, so
		# a final-CI run still running on the head cannot be ruled out.
		for maxh in ("1", "2"):
			for why in FCI_TOKENS:
				with self.subTest(maxh=maxh, why=why):
					entry = f"5:{_sha(5)}:{why}"
					st = _fci_free(entry)
					st["fail"] = ["check-runs"]
					h, out = _p2_tick(st, env={MAXH: maxh})
					self.assertNotIn("outcome=unparked", out)
					self.assertNotIn("pr=5 base=main mode=tick outcome=granted", out)
					self.assertIn(WAIT, h.state["labels"]["5"])
					self.assertIn(entry, _skips(h.record()))

	def test_an_unreadable_runs_listing_stays_held(self) -> None:
		# A failed actions/runs listing downgrades the CI success to unknown, so
		# the wait ends `timeout` with MERGE_LEASE_CI_ACTIVE=unknown: a running
		# final CI cannot be ruled out, so the entry is kept.
		for maxh in ("1", "2"):
			for why in FCI_TOKENS:
				with self.subTest(maxh=maxh, why=why):
					entry = f"5:{_sha(5)}:{why}"
					st = _fci_free(entry)
					st["fail"] = ["actions/runs?head_sha="]
					h, out = _p2_tick(st, env={MAXH: maxh})
					self.assertNotIn("outcome=unparked", out)
					self.assertNotIn("pr=5 base=main mode=tick outcome=granted", out)
					self.assertIn(WAIT, h.state["labels"]["5"])
					self.assertIn(entry, _skips(h.record()))

	def test_a_disabled_runs_listing_still_grants_a_green_head(self) -> None:
		# AUTO_MERGE_WAIT_WORKFLOWS=none/off turns the actions/runs listing off on
		# purpose (PR_CHECKS_RUNS_READ=disabled); an `ok` required-checks read
		# with nothing pending is then enough, or the entry would never clear.
		for maxh in ("1", "2"):
			for value in ("none", "off"):
				for why in FCI_TOKENS:
					with self.subTest(maxh=maxh, value=value, why=why):
						h, out = _p2_tick(_fci_free(f"5:{_sha(5)}:{why}"), env={MAXH: maxh, "AUTO_MERGE_WAIT_WORKFLOWS": value})
						self.assertIn(FCI_LOG, out)
						self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", out)
						self.assertEqual([s for s in _skips(h.record()) if s.startswith("5:")], [], h.record())
						self.assertNotIn(WAIT, h.state["labels"]["5"])

	def test_switch_false_keeps_the_hard_rule(self) -> None:
		entry = f"5:{_sha(5)}:revoked_final_ci_failed"
		for maxh in ("1", "2"):
			with self.subTest(maxh=maxh):
				h, out = _p2_tick(_fci_free(entry), env={MAXH: maxh, "MERGE_LEASE_GREEN_UNPARK_ENABLED": "false"})
				self.assertIn(HELD5, out)
				self.assertNotIn("outcome=unparked", out)
				self.assertEqual(_skips(h.record()), [entry])
				self.assertEqual(_calls_with(h, f"commits/{_sha(5)}/statuses"), 0, h.calls)

	def test_a_holder_is_never_due(self) -> None:
		st = {"pulls": [_pull(4), _pull(5)], "labels": {"4": [WAIT], "5": [WAIT]}, "files": {"5": ["b.py"]}}
		rec = _multi_record([_row(4, ["a.py"])], skips=[f"4:{_sha(4)}:revoked_final_ci_failed", f"5:{_sha(5)}:revoked_final_ci_failed"])
		_seed_lease(st, rec)
		_gates_ok(st, 4, 5)
		_ci_final(st, _sha(5), "success")
		h, out = _p2_tick(st, env={MAXH: "2"})
		self.assertIn("MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=holder_open holders=1\n", out)
		self.assertNotIn("pr=4 base=main mode=tick outcome=unparked", out)
		self.assertIn(FCI_LOG, out)
		self.assertIn("MERGE_LEASE pr=5 base=main mode=tick outcome=granted", out)
		rec = h.record()
		self.assertEqual(_holders(rec), ["4", "5"])
		self.assertNotIn(f"5:{_sha(5)}:revoked_final_ci_failed", _skips(rec))
		self.assertNotIn("unparked_green_spent", rec)

	def test_due_helper(self) -> None:
		h = _Harness({})
		skips = "$'\\n'".join(f'"{e}"' for e in (f"4:{_sha(4)}:revoked_final_ci_failed", f"5:{_sha(5)}:revoked_final_ci_failed",
			f"6:{_sha(6)}:revoked_final_ci_job_failed", f"7:{_sha(7)}:revoked_draft", f"8:{_sha(8)}:expired_unparked",
			f"9:{_sha(9)}:revoked_final_ci_failed", f"9:{_sha(9)}:revoked_draft", f"10:{_sha(10)}"))
		body = f'MERGE_LEASE_SKIPS={skips}; echo "D<$(_merge_lease_final_ci_green_due "4,3")>"'
		res = h.lib(body)
		self.assertIn(f"D<5:{_sha(5)}\n6:{_sha(6)}>", res.stdout, res.stderr)
		for off in ({"MERGE_LEASE_GREEN_UNPARK_ENABLED": "false"}, {"MERGE_LEASE_REVOKE_ENABLED": "false"}):
			with self.subTest(off=off):
				self.assertIn("D<>", h.lib(body, off).stdout)


# Issue #11787: one MERGE_LEASE_GREEN_WAIT line for a green, confirmed waiter
# that has waited for the lease past MERGE_LEASE_GREEN_WAIT_ALERT_HOURS.
_GW_BODY = """
MERGE_LEASE_ELIGIBLE_STATUSES_HEAD="${GW_STATUSES_HEAD}"
MERGE_LEASE_GATE_CONFIRMED="${GW_CONFIRMED}"
MERGE_LEASE_ELIGIBLE_STATUSES_JSON="${GW_STATUSES}"
MERGE_LEASE_SKIPS="${GW_SKIPS}"
_MT_LEASE_SCAN_SEEN=""
_mt_merge_lease_scan_note 5 final_ci_pending "${GW_FCI}"
_mt_merge_lease_starved_log main "${GW_ROWS}" "" 0 "" "" ""
"""


class GreenLeaseWaitLog(unittest.TestCase):
	def _run(self, *, green_age_h: float | None = 25, final: str = "success", confirmed: str = "true", head: str | None = None,
			skips: str | None = None, updated_age_h: float = 1, env: dict[str, str] | None = None) -> list[str]:
		status = {"context": "ci/final", "state": final, "creator": {"login": "ci-bot"}}
		if green_age_h is not None:
			status["created_at"] = _rot_iso(int(green_age_h * 3600))
		rows = [{"number": 5, "head": "ai/issue-5", "head_repo": "owner/repo", "head_sha": _sha(5), "base": "main",
			"draft": False, "labels": [WAIT], "title": "", "updated_at": _rot_iso(int(updated_age_h * 3600))}]
		h = _Harness({})
		res = h.train_fn(_GW_BODY, {
			"GW_STATUSES_HEAD": head or _sha(5), "GW_CONFIRMED": confirmed,
			"GW_STATUSES": json.dumps([status, {"context": "ci/final", "state": "failure", "created_at": _rot_iso(30 * 3600)}]),
			"GW_SKIPS": f"5:{_sha(5)}:revoked_final_ci_failed" if skips is None else skips,
			"GW_FCI": final, "GW_ROWS": json.dumps(rows), **(env or {})})
		return [ln for ln in (res.stdout + res.stderr).splitlines() if ln.startswith("MERGE_LEASE_GREEN_WAIT")]

	def test_a_green_waiter_past_the_alert_logs_one_line(self) -> None:
		self.assertEqual(self._run(),
			["MERGE_LEASE_GREEN_WAIT pr=5 base=main waited_h=25 reason=final_ci_pending skip_entry=revoked_final_ci_failed"])
		self.assertEqual(self._run(skips=""),
			["MERGE_LEASE_GREEN_WAIT pr=5 base=main waited_h=25 reason=final_ci_pending skip_entry=none"])

	def test_the_row_age_is_the_fallback_clock(self) -> None:
		lines = self._run(green_age_h=None, updated_age_h=30)
		self.assertEqual(len(lines), 1, lines)
		self.assertIn("waited_h=30 ", lines[0])

	def test_no_line_inside_the_alert_or_for_a_red_or_unconfirmed_waiter(self) -> None:
		cases = {
			"recent": {"green_age_h": 23},
			"red": {"final": "failure"},
			"pending": {"final": "pending"},
			"unconfirmed": {"confirmed": "false"},
			"other_head": {"head": _sha(6)},
			"alert_raised": {"env": {"MERGE_LEASE_GREEN_WAIT_ALERT_HOURS": "48"}},
		}
		for name, kw in cases.items():
			with self.subTest(case=name):
				self.assertEqual(self._run(**kw), [])

	def test_an_invalid_alert_value_uses_24_hours(self) -> None:
		for value in ("0", "abc", "1000", "-5"):
			with self.subTest(value=value):
				self.assertEqual(len(self._run(env={"MERGE_LEASE_GREEN_WAIT_ALERT_HOURS": value})), 1)


class LeaseUpdateQueueHoldSkip(unittest.TestCase):
	"""Issue #11342: a parked (hold-labelled) PR at the front of the queue
	never takes the lease, so in update mode it must not block every waiter
	(poller run 49651520348: PR #10814 blocked 28 waiters for days), and a
	released record's last pr= is not reported as the holder."""

	def _state(self, *, hold: str | None = "ai:needs-human", soft: bool = True, final_ci: str | None = None) -> dict:
		labels5 = [WAIT] + ([hold] if hold else [])
		st = {"pulls": [_pull(5), _pull(6), _pull(7)], "labels": {"5": labels5, "6": [WAIT]},
			"files": {"5": ["a"], "6": ["b"], "7": ["c"]}}
		skips = [f"5:{_sha(5)}:revoked_no_head_gate"] if soft else []
		_seed_lease(st, _record(3, state="released", paths="", skips=skips))
		if final_ci is not None:
			st.setdefault("statuses", {}).setdefault(_sha(5), []).insert(0,
				{"context": "ci/final", "state": final_ci, "creator": {"login": "pipeline-bot"}})
		_gates_ok(st, 5, 6)
		return st

	def test_hold_labelled_first_waiter_with_a_dropped_soft_entry_does_not_block(self) -> None:
		h = _Harness(self._state())
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 1, out)
		self.assertIn("MERGE_LEASE_QUEUE_HOLD_SKIP pr=5 label=ai:needs-human\n", out)
		self.assertIn("MERGE_LEASE pr=7 base=main mode=update outcome=wait reason=queued_behind holder=- blocker=6\n", out)
		self.assertIn("outcome=wait reason=queued_behind blocker=6", out)
		rows = [r for r in _metrics(out) if r["reason"] == "queued_behind"]
		self.assertEqual([(r["event"], r["holder"]) for r in rows], [("wait", "-")], out)
		self.assertNotIn(f"commits/{_sha(5)}/statuses", " ".join(h.calls), "a hold label costs no statuses read")

	def test_skip_ai_titled_waiter_keeps_its_soft_entry(self) -> None:
		# The tick refuses a `[skip ai]` title (skip_ai), so G5 keeps its soft
		# entry from the listing title alone, with no statuses read.
		st = self._state(hold=None)
		st["pulls"][0]["title"] = "Fix it [SKIP AI]"
		h = _Harness(st)
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=queued_behind blocker=6", out)
		self.assertNotIn(f"commits/{_sha(5)}/statuses", " ".join(h.calls))

	def test_hold_label_alone_skips_the_first_waiter(self) -> None:
		h = _Harness(self._state(soft=False))
		rc, out = _gate(h, 7, "update")
		self.assertEqual(rc, 1, out)
		self.assertIn("MERGE_LEASE_QUEUE_HOLD_SKIP pr=5 label=ai:needs-human\n", out)
		self.assertIn("reason=queued_behind blocker=6", out)

	def test_hold_label_is_matched_case_insensitively_and_logs_the_configured_name(self) -> None:
		rc, out = _gate(_Harness(self._state(hold="AI:Needs-Human", soft=False)), 7, "update")
		self.assertEqual(rc, 1, out)
		self.assertIn("MERGE_LEASE_QUEUE_HOLD_SKIP pr=5 label=ai:needs-human\n", out)
		self.assertNotIn("AI:Needs-Human", out)

	def test_off_switches_keep_the_old_blocker(self) -> None:
		for env in ({"MERGE_LEASE_HOLD_LABELS": "none"}, {"MERGE_LEASE_REVOKE_ENABLED": "false"}):
			with self.subTest(env=env):
				rc, out = _gate(_Harness(self._state()), 7, "update", env)
				self.assertEqual(rc, 1, out)
				self.assertIn("reason=queued_behind blocker=5", out)
				self.assertNotIn("MERGE_LEASE_QUEUE_HOLD_SKIP", out)

	def test_dropped_soft_entry_with_final_ci_not_green_keeps_blocking_nobody(self) -> None:
		for final_ci in (None, "pending", "failure"):
			with self.subTest(final_ci=final_ci):
				h = _Harness(self._state(hold=None, final_ci=final_ci))
				rc, out = _gate(h, 7, "update", {"REVIEW_FINAL_CI_WORKFLOW": "ci.yml"})
				self.assertEqual(rc, 1, out)
				self.assertIn("reason=queued_behind blocker=6", out)
				self.assertEqual(_calls_with(h, f"commits/{_sha(5)}/statuses"), 1, h.calls)

	def test_dropped_soft_entry_with_green_final_ci_blocks_as_before(self) -> None:
		rc, out = _gate(_Harness(self._state(hold=None, final_ci="success")), 7, "update", {"REVIEW_FINAL_CI_WORKFLOW": "ci.yml"})
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=queued_behind blocker=5", out)

	def test_final_ci_rule_is_off_without_its_switches(self) -> None:
		for env in ({"REVIEW_FINAL_CI_WORKFLOW": "ci.yml", "MERGE_LEASE_READY_GRANT_ENABLED": "false"}, {}):
			with self.subTest(env=env):
				rc, out = _gate(_Harness(self._state(hold=None, final_ci="pending")), 7, "update", env)
				self.assertEqual(rc, 1, out)
				self.assertIn("reason=queued_behind blocker=5", out)

	def test_candidate_soft_entry_keeps_the_old_rule(self) -> None:
		# The candidate's own entry is not subject to the final-CI keep rule.
		st = LeaseSkipList()._gate_state(_sha(7), [9], [f"7:{_sha(7)}:revoked_no_head_gate"])
		_head_gate(st, _sha(7))
		st["statuses"][_sha(7)].insert(0, {"context": "ci/final", "state": "pending", "creator": {"login": "pipeline-bot"}})
		rc, out = _gate(_Harness(st), 7, "update", {"REVIEW_FINAL_CI_WORKFLOW": "ci.yml"})
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=acquired", out)

	def test_tick_still_passes_the_held_waiter_over_and_grants_the_next(self) -> None:
		h, out = _p2_tick(self._state())
		self.assertRegex(out, r"MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=\w+\n")
		self.assertIn("MERGE_LEASE pr=6 base=main mode=tick outcome=granted", out)
		self.assertNotIn("MERGE_LEASE_QUEUE_HOLD_SKIP", out, "the tick never passes the ranker's hold skip")
		self.assertIn("pr=6", h.record())

	def test_queue_first_hold_skip_argument(self) -> None:
		h = _Harness({})
		pulls = json.dumps([dict(_pull(5), labels=[{"name": WAIT}, {"name": "ai:review-blocked"}]),
			dict(_pull(6), labels=[{"name": WAIT}]), dict(_pull(7), labels=[{"name": "ai:needs-human"}])])
		body = ('P="$(cat)"; a="$(_merge_lease_queue_first "$P" 7 "" "" "" 1)"; b="$(_merge_lease_queue_first "$P" 7)"; '
			'c="$(_merge_lease_queue_first "$P" 7 "" "" "" yes 2>/dev/null)"; '
			'_merge_lease_queue_first "$P" "" "" "" "" 1 >/dev/null 2>&1; printf "A<%s> B<%s> C<%s> Q<%s>\\n" "$a" "$b" "$c" "$MERGE_LEASE_QUEUE_PRS"')
		res = subprocess.run(["bash", "-c", f"""
set -uo pipefail
source {str(LIB)!r}
{body}"""], input=pulls, env=h.env, capture_output=True, text=True, timeout=120)
		self.assertIn("A<6> B<5> C<5> Q<6>", res.stdout, res.stderr)
		self.assertEqual(res.stderr.count("MERGE_LEASE_QUEUE_HOLD_SKIP pr=5 label=ai:review-blocked\n"), 1, res.stderr)
		self.assertNotIn("pr=7", res.stderr, "the candidate is never hold-skipped")

	def test_hold_label_match_prints_the_configured_label_only(self) -> None:
		h = _Harness({})
		res = h.lib('_merge_lease_hold_label_match "other"$\'\\n\'"AI:SCOPE-BLOCKED"; echo " rc=$?"; '
			'_merge_lease_hold_label_match "other"; echo " rc=$?"; '
			'_merge_lease_hold_label_match "x:y" "x:y"; echo " rc=$?"; '
			'_merge_lease_hold_label_match "ai:needs-human" ""; echo " rc=$?"')
		self.assertEqual(res.stdout.splitlines(), ["ai:scope-blocked rc=0", " rc=1", "x:y rc=0", " rc=1"], res.stderr)
		res = h.lib('_merge_lease_hold_label_match "a b"; echo " rc=$?"', {"MERGE_LEASE_HOLD_LABELS": "a b"})
		self.assertEqual(res.stdout, "a_b rc=0\n", res.stderr)

	def test_stale_holder_is_not_reported_and_the_global_is_kept(self) -> None:
		st = {"pulls": [_pull(5), _pull(7)], "labels": {"5": [WAIT]}}
		_seed_lease(st, _record(3, state="released", paths=""))
		h = _Harness(st)
		res = h.lib(f'_merge_lease_gate 7 main {HEAD} update; echo "rc=$? pr_after=$MERGE_LEASE_PR"')
		out = res.stdout + res.stderr
		self.assertIn("MERGE_LEASE pr=7 base=main mode=update outcome=wait reason=queued_behind holder=- blocker=5\n", out)
		self.assertIn("rc=1 pr_after=3", out)
		self.assertNotIn("holder=3", out)

	def test_multi_holder_queued_behind_does_not_report_a_closed_holder(self) -> None:
		# A live record whose holder PR #8 merged (absent from the open listing)
		# reports holder=-; an open holder is still named.
		for pulls, want in (([_pull(5), _pull(7)], "-"), ([_pull(5), _pull(7), _pull(8)], "8")):
			with self.subTest(want=want):
				st = {"pulls": pulls, "labels": {"5": [WAIT]}, "files": {"5": ["d.py"], "7": ["c.py"]}}
				_seed_lease(st, _record(8, paths="a.py"))
				rc, out = _gate(_Harness(st), 7, "update", {"MERGE_LEASE_MAX_HOLDERS": "2"})
				self.assertEqual(rc, 1, out)
				self.assertIn(f"MERGE_LEASE pr=7 base=main mode=update outcome=wait reason=queued_behind holder={want} blocker=5\n", out)
				rows = [r for r in _metrics(out) if r["reason"] == "queued_behind"]
				self.assertEqual([r["holder"] for r in rows], [want], out)

	def test_multi_holder_queued_behind_names_an_open_second_holder(self) -> None:
		# The primary #8 merged but its row is live; the open second holder #9
		# is reported instead of `-`.
		st = {"pulls": [_pull(5), _pull(7), _pull(9)], "labels": {"5": [WAIT]},
			"files": {"5": ["d.py"], "7": ["c.py"]}}
		_seed_lease(st, _multi_record([_row(8, ["a.py"]), _row(9, ["b.py"])]))
		rc, out = _gate(_Harness(st), 7, "update", {MAXH: "3"})
		self.assertEqual(rc, 1, out)
		self.assertIn("MERGE_LEASE pr=7 base=main mode=update outcome=wait reason=queued_behind holder=9 blocker=5 holders=2\n", out)
		rows = [r for r in _metrics(out) if r["reason"] == "queued_behind"]
		self.assertEqual([r["holder"] for r in rows], ["9"], out)

	def test_reported_holder(self) -> None:
		h = _Harness({})
		future = int(time.time()) + 3600
		listing = json.dumps([_pull(4)])
		cases = (
			(f"MERGE_LEASE_STATE=held MERGE_LEASE_EXPIRES={future} MERGE_LEASE_PR=4", "", "4"),
			(f"MERGE_LEASE_STATE=held MERGE_LEASE_EXPIRES={future} MERGE_LEASE_PR=4", listing, "4"),
			(f"MERGE_LEASE_STATE=held MERGE_LEASE_EXPIRES={future} MERGE_LEASE_PR=8", listing, "-"),
			(f"MERGE_LEASE_STATE=released MERGE_LEASE_EXPIRES={future} MERGE_LEASE_PR=4", "", "-"),
			("MERGE_LEASE_STATE=held MERGE_LEASE_EXPIRES=1 MERGE_LEASE_HOLDER_COUNT=0 MERGE_LEASE_PR=4", "", "-"),
		)
		for assigns, pulls, want in cases:
			with self.subTest(assigns=assigns, pulls=bool(pulls)):
				res = h.lib(f'{assigns}; printf "<%s>" "$(_merge_lease_reported_holder "$P")"', {"P": pulls})
				self.assertEqual(res.stdout, f"<{want}>", res.stderr)

# --- Issue #11419: the lease holds a holder through one infra re-run -------

_IR_REPO = "shubhodeep1/coding-workflows"
_IR_RUN = 41
_IR_ENV = {"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "lint", "AUTO_MERGE_REQUIRED_CI_CHECK": "lint",
	"PR_CHECKS_REPOSITORY": _IR_REPO, "GITHUB_REPOSITORY": _IR_REPO}
_IR_STUB = """import os, sys
with open(os.environ["STUB_CLASSIFY_LOG"], "a", encoding="utf-8") as fh:
	fh.write(" ".join(sys.argv[1:]) + " budget_env=" + os.environ.get("CI_BUDGET_TIMEOUT_RERUN_ENABLED", "<unset>") + "\\n")
print("CI_BUDGET_TIMEOUT_RERUN noise line")
print(os.environ.get("STUB_VERDICT", ""))
"""


def _ir_support(*, stub: bool = True) -> tuple[Path, Path]:
	"""A support dir of symlinks to scripts/, with a stub classifier (or none)."""
	root = Path(tempfile.mkdtemp(prefix="merge_lease_ir_"))
	support = root / "scripts"
	support.mkdir()
	for src in (REPO_ROOT / "scripts").iterdir():
		if src.name != "ci_cancelled_rerun.py" and src.is_file():
			(support / src.name).symlink_to(src)
	if stub:
		(support / "ci_cancelled_rerun.py").write_text(_IR_STUB, encoding="utf-8")
	log = root / "classify.log"
	log.write_text("", encoding="utf-8")
	return support, log


def _ir_state(*, attempt: int = 1, age_s: int = 600, status: str = "completed", conclusion: str | None = "failure",
		title: str = "CI [pr:4]", lint_status: str = "completed", lint: str | None = "failure", holder: bool = True) -> dict:
	st: dict = {"pulls": [dict(_pull(4), draft=False, title="")]}
	if holder:
		_seed_lease(st, _record(4))
	_head_gate(st, _sha(4))
	st["runs"] = {_sha(4): [{"id": _IR_RUN, "name": "CI", "display_title": title, "status": status,
		"conclusion": conclusion, "event": "workflow_dispatch", "path": ".github/workflows/ci.yml@refs/heads/ai/issue-4",
		"head_sha": _sha(4), "run_attempt": attempt, "created_at": _iso(age_s + 1800), "updated_at": _iso(age_s)}]}
	st["check_runs"] = {_sha(4): [{"id": 1, "name": "lint", "status": lint_status, "conclusion": lint,
		"details_url": f"https://github.com/{_IR_REPO}/actions/runs/{_IR_RUN}/job/1"}]}
	return st


def _ir_tick(st: dict, verdict: str = "shutdown", env: dict[str, str] | None = None, *,
		stub: bool = True) -> tuple[_Harness, str, list[str]]:
	support, log = _ir_support(stub=stub)
	h, out = _p2_tick(st, env={**_IR_ENV, "SUPPORT_SCRIPTS_DIR": str(support), "STUB_VERDICT": verdict,
		"STUB_CLASSIFY_LOG": str(log), **(env or {})})
	return h, out, log.read_text(encoding="utf-8").splitlines()


def _ir_assert_held(h: _Harness, out: str, holders: str = "") -> None:
	assert f"MERGE_LEASE pr=4 base=main mode=tick outcome=held reason=final_ci_infra_rerun{holders}\n" in out, out
	assert "revoked_final_ci_failed" not in out, out
	assert h.state["refs"][REF] == "c" * 40
	assert ("held", "final_ci_infra_rerun") in [(r["event"], r["reason"]) for r in _metrics(out)], out


def _ir_assert_revoked(h: _Harness, out: str) -> None:
	assert re.search(r"MERGE_LEASE pr=4 base=main mode=tick outcome=released reason=revoked_final_ci_failed ", out), out
	assert "reason=final_ci_infra_rerun" not in out, out
	assert "state=released" in h.record()


def test_infra_failure_at_attempt_one_keeps_the_holder() -> None:
	for verdict in ("shutdown", "action_resolution", "checkout_fetch", "abandoned", "budget_timeout"):
		h, out, calls = _ir_tick(_ir_state(), verdict)
		_ir_assert_held(h, out)
		assert f"MERGE_LEASE_INFRA_RERUN_HOLD pr=4 head={_sha(4)} run={_IR_RUN} outcome=hold reason={verdict}" in out, out
		# Exactly one classify-run call; the budget class (base known, switch
		# on) adds the stale-workflow arguments, as the in-run deferral does.
		assert calls == [f"classify-run --repo {_IR_REPO} --run-id {_IR_RUN} --ignore-job final-ci-failed "
			f"--stale-workflow-head {_sha(4)} --stale-workflow-base main budget_env=true"], calls
		# The lease asks for no re-run itself (the sweep owns the one re-run).
		assert not any("rerun-failed-jobs" in c for c in h.calls), h.calls


def test_infra_failure_hold_budget_class_off_drops_the_budget_verdict() -> None:
	h, out, calls = _ir_tick(_ir_state(), "shutdown", {"CI_BUDGET_TIMEOUT_RERUN_ENABLED": "false"})
	_ir_assert_held(h, out)
	assert calls == [f"classify-run --repo {_IR_REPO} --run-id {_IR_RUN} --ignore-job final-ci-failed budget_env=false"], calls
	h, out, calls = _ir_tick(_ir_state(), "budget_timeout", {"CI_BUDGET_TIMEOUT_RERUN_ENABLED": "false"})
	_ir_assert_revoked(h, out)
	assert "outcome=skip reason=verdict_budget_timeout" in out, out


def test_infra_rerun_attempt_two_failure_revokes() -> None:
	h, out, calls = _ir_tick(_ir_state(attempt=2))
	_ir_assert_revoked(h, out)
	assert "outcome=skip reason=not_attempt_one" in out, out
	assert calls == []


def test_infra_rerun_attempt_two_in_flight_is_held_without_a_classify_call() -> None:
	st = _ir_state(attempt=2, status="in_progress", conclusion=None, lint_status="in_progress", lint=None)
	h, out, calls = _ir_tick(st)
	assert "revoked_final_ci_failed" not in out, out
	assert "MERGE_LEASE pr=4 base=main mode=tick outcome=held" in out, out
	assert "MERGE_LEASE_INFRA_RERUN_HOLD pr=" not in out, out
	assert h.state["refs"][REF] == "c" * 40
	assert calls == []


def test_genuine_final_ci_failure_still_revokes() -> None:
	for verdict, reason in (("genuine", "verdict_genuine"), ("unverified", "verdict_unverified"),
			("stale_workflow_timeout", "verdict_stale_workflow_timeout"), ("", "classifier_failed"),
			("$(touch /tmp/x)", "classifier_failed")):
		h, out, calls = _ir_tick(_ir_state(), verdict)
		_ir_assert_revoked(h, out)
		assert f"MERGE_LEASE_INFRA_RERUN_HOLD pr=4 head={_sha(4)} run={_IR_RUN} outcome=skip reason={reason}\n" in out, (verdict, out)
		assert len(calls) == 1, calls


def test_infra_rerun_hold_switch_off_revokes_as_today() -> None:
	for env in ({"MERGE_LEASE_INFRA_RERUN_HOLD_ENABLED": "false"}, {"MERGE_LEASE_INFRA_RERUN_HOLD_ENABLED": "FALSE"},
			{"MERGE_LEASE_INFRA_RERUN_HOLD_ENABLED": "sometimes"}, {"CI_CANCELLED_AUTO_RERUN_ENABLED": "false"},
			{"CI_CANCELLED_AUTO_RERUN_ENABLED": ""}, {"FINAL_CI_FAILED_INFRA_RERUN_ENABLED": "false"}):
		h, out, calls = _ir_tick(_ir_state(), "shutdown", env)
		_ir_assert_revoked(h, out)
		# Today's log: no infra re-run line at all.
		assert "MERGE_LEASE_INFRA_RERUN_HOLD pr=" not in out, (env, out)
		assert calls == [], env
		if env.get("MERGE_LEASE_INFRA_RERUN_HOLD_ENABLED") == "sometimes":
			assert "::warning::MERGE_LEASE_INFRA_RERUN_HOLD_ENABLED has an unrecognised value" in out
			assert "sometimes" not in out


def test_infra_rerun_hold_ends_after_the_idle_window() -> None:
	# The harness pins MERGE_LEASE_IDLE_MINUTES=60: a run updated 2 h ago is
	# past the window, so the sweep's re-run is taken as never coming.
	h, out, calls = _ir_tick(_ir_state(age_s=2 * 3600))
	_ir_assert_revoked(h, out)
	assert "outcome=skip reason=rerun_window_passed" in out, out
	assert calls == []
	# MERGE_LEASE_IDLE_MINUTES=0 falls back to 180 minutes.
	h, out, calls = _ir_tick(_ir_state(age_s=2 * 3600), env={"MERGE_LEASE_IDLE_MINUTES": "0"})
	_ir_assert_held(h, out)
	h, out, calls = _ir_tick(_ir_state(age_s=4 * 3600), env={"MERGE_LEASE_IDLE_MINUTES": "0"})
	_ir_assert_revoked(h, out)


def test_infra_rerun_hold_other_repository_and_missing_helper_revoke() -> None:
	h, out, calls = _ir_tick(_ir_state(), env={"PR_CHECKS_REPOSITORY": "owner/repo", "GITHUB_REPOSITORY": "owner/repo"})
	_ir_assert_revoked(h, out)
	assert "MERGE_LEASE_INFRA_RERUN_HOLD pr=" not in out
	assert calls == []
	h, out, calls = _ir_tick(_ir_state(), stub=False)
	_ir_assert_revoked(h, out)
	assert f"MERGE_LEASE_INFRA_RERUN_HOLD pr=4 head={_sha(4)} run={_IR_RUN} outcome=skip reason=helper_missing" in out, out


def test_infra_rerun_hold_needs_a_failed_full_run() -> None:
	# A delta run's failure goes through the #10925 path, never this hold.
	h, out, calls = _ir_tick(_ir_state(title="CI [pr:4] [delta]"),
		env={"FINAL_CI_DELTA_FOREIGN_RERUN_ENABLED": "false"})
	_ir_assert_revoked(h, out)
	assert "MERGE_LEASE_INFRA_RERUN_HOLD pr=" not in out, out
	assert calls == []


def test_infra_rerun_hold_reads_the_newest_full_run_past_an_earlier_success() -> None:
	# The shared decision answers `exists success` for an older green
	# [sync-quick] run; the hold still reads the newest full run (the one the
	# sweep re-runs) and keeps the holder on its infra verdict.
	st = _ir_state()
	st["runs"][_sha(4)].insert(0, {"id": _IR_RUN - 1, "name": "CI", "display_title": "CI [pr:4] [sync-quick]",
		"status": "completed", "conclusion": "success", "event": "workflow_dispatch",
		"path": ".github/workflows/ci.yml@refs/heads/ai/issue-4", "head_sha": _sha(4), "run_attempt": 1,
		"created_at": _iso(7200), "updated_at": _iso(6600)})
	h, out, calls = _ir_tick(st)
	_ir_assert_held(h, out)
	assert f"MERGE_LEASE_INFRA_RERUN_HOLD pr=4 head={_sha(4)} run={_IR_RUN} outcome=hold reason=shutdown" in out, out
	assert len(calls) == 1, calls
	# A green newest full run is never held.
	st = _ir_state()
	st["runs"][_sha(4)].append({"id": _IR_RUN + 1, "name": "CI", "display_title": "CI [pr:4]",
		"status": "completed", "conclusion": "success", "event": "workflow_dispatch",
		"path": ".github/workflows/ci.yml@refs/heads/ai/issue-4", "head_sha": _sha(4), "run_attempt": 1,
		"created_at": _iso(300), "updated_at": _iso(60)})
	h, out, calls = _ir_tick(st)
	assert "reason=final_ci_infra_rerun" not in out, out
	assert calls == [], calls


def test_infra_rerun_hold_skips_when_a_newer_non_full_run_sits_on_the_head() -> None:
	# The sweep picks the head's newest run with no title filter and skips a
	# newer [sync-quick] / [delta] dispatch as not_final_ci, so it never
	# re-runs the older full run: the lease must not hold for it.
	for title in ("CI [pr:4] [sync-quick]", "CI [pr:4] [delta]"):
		for conclusion in ("success", "failure"):
			st = _ir_state()
			st["runs"][_sha(4)].append({"id": _IR_RUN + 1, "name": "CI", "display_title": title,
				"status": "completed", "conclusion": conclusion, "event": "workflow_dispatch",
				"path": ".github/workflows/ci.yml@refs/heads/ai/issue-4", "head_sha": _sha(4), "run_attempt": 1,
				"created_at": _iso(300), "updated_at": _iso(60)})
			h, out, calls = _ir_tick(st, env={"FINAL_CI_DELTA_FOREIGN_RERUN_ENABLED": "false"})
			_ir_assert_revoked(h, out)
			assert f"MERGE_LEASE_INFRA_RERUN_HOLD pr=4 head={_sha(4)} run={_IR_RUN} outcome=skip reason=newest_not_full\n" in out, (title, conclusion, out)
			assert calls == [], (title, conclusion, calls)


def test_infra_failure_waiter_is_still_skipped_as_final_ci_failed() -> None:
	support, log = _ir_support()
	h = _Harness(_ir_state(holder=False))
	res = h.lib(f'source {str(support / "pr_checks_lib.sh")!r}; _merge_lease_pr_eligible 4 {_sha(4)} "" false main pipeline-bot "" ""; '
		'echo "rc=$? reason=$MERGE_LEASE_INELIGIBLE_REASON held=$MERGE_LEASE_INFRA_RERUN_HELD"',
		{**_IR_ENV, "STUB_VERDICT": "shutdown", "STUB_CLASSIFY_LOG": str(log)})
	assert "rc=1 reason=final_ci_failed held=false" in res.stdout, res.stdout + res.stderr
	assert log.read_text(encoding="utf-8") == ""


def test_infra_rerun_hold_multi_holder_tick() -> None:
	h, out, calls = _ir_tick(_ir_state(), env={"MERGE_LEASE_MAX_HOLDERS": "2"})
	_ir_assert_held(h, out, " holders=1")
	assert len(calls) == 1, calls
	h, out, calls = _ir_tick(_ir_state(), "genuine", {"MERGE_LEASE_MAX_HOLDERS": "2"})
	assert re.search(r"MERGE_LEASE pr=4 base=main mode=tick outcome=released reason=revoked_final_ci_failed ", out), out


def _ir_case_words(body: str, marker: str) -> set[str]:
	words: set[str] = set()
	start = body.index(marker)
	for line in body[start:body.index("\tesac", start)].splitlines()[1:]:
		m = re.match(r"^\s*([a-z_|]+)\)", line)
		if m:
			words.update(m.group(1).split("|"))
	return words


def test_infra_rerun_verdict_list_matches_the_sweep_and_final_ci_failed() -> None:
	import importlib.util
	import sys as _sys
	spec = importlib.util.spec_from_file_location("ci_cancelled_rerun_11419", REPO_ROOT / "scripts" / "ci_cancelled_rerun.py")
	assert spec is not None and spec.loader is not None
	mod = importlib.util.module_from_spec(spec)
	_sys.modules[spec.name] = mod
	spec.loader.exec_module(mod)
	infra = set(mod.INFRA_VERDICTS)
	lib = LIB.read_text(encoding="utf-8")
	body = lib[lib.index("_merge_lease_final_ci_infra_rerun_hold()\n{"):]
	body = body[:body.index("\n}\n")]
	lease = _ir_case_words(body, 'case "${irh_verdict}" in')
	rfcf = (REPO_ROOT / "scripts" / "review_final_ci_failed.sh").read_text(encoding="utf-8")
	in_run = _ir_case_words(rfcf, 'case "${final_ci_infra_verdict}" in')
	assert in_run - {"stale_workflow_timeout"} == infra, (in_run, infra)
	assert lease == infra, (lease, infra)



SEED_VAR = "_MERGE_LEASE_READ_SEED_SHA"


def _base_listing_calls(h: _Harness) -> int:
	"""Per-base lease listings (`git/matching-refs/merge-lease/<base>`)."""
	return _calls_with(h, "git/matching-refs/merge-lease/")


def _tick_listing_calls(h: _Harness) -> int:
	"""The tick's one prefix listing (`git/matching-refs/merge-lease`)."""
	return sum(c.endswith("git/matching-refs/merge-lease") for c in h.calls)


def _commit_reads(h: _Harness) -> int:
	return _calls_with(h, "git/commits/")


class LeaseTickSeededRead(unittest.TestCase):
	"""wfopt-2026-12-23-3 G1: the merge-lease tick seeds each base's
	_merge_lease_read with the `object.sha` its one listing already holds
	(_MERGE_LEASE_READ_SEED_SHA, consumed on entry), so a tick over N bases
	costs 1 listing + N commit reads instead of 1 + 2N calls. Every other
	caller keeps reading fresh."""

	BASES = ("main", "release/a", "release/b")

	def _multi_base_state(self) -> dict:
		st: dict = {"pulls": [], "labels": {}}
		for i, base in enumerate(self.BASES):
			sha = f"{i + 1:x}" * 40
			st.setdefault("commits", {})[sha] = {"message": _record(4, state="released").replace("base=main", f"base={base}"),
				"tree": "f" * 40, "parents": []}
			st.setdefault("refs", {})[f"refs/merge-lease/{base}"] = sha
		return st

	def test_tick_over_n_bases_reads_one_listing_and_n_commits(self) -> None:
		for max_holders in ("1", "2"):
			with self.subTest(max_holders=max_holders):
				st = self._multi_base_state()
				h = _Harness(st)
				res = h.train_fn(f'_mt_merge_lease_tick "${{PRS_JSONL}}" ""; printf "SEED<%s>\\n" "${{{SEED_VAR}:-}}"',
					{"PRS_JSONL": _p2_jsonl([], {}), MAXH_ENV: max_holders})
				out = res.stdout + res.stderr
				self.assertNotIn("reason=read_failed", out)
				self.assertEqual(_tick_listing_calls(h), 1, h.calls)
				self.assertEqual(_base_listing_calls(h), 0, h.calls)
				self.assertEqual(_commit_reads(h), len(self.BASES), h.calls)
				for i, base in enumerate(self.BASES):
					self.assertIn(f"git/commits/{f'{i + 1:x}' * 40}", "\n".join(h.calls))
				self.assertIn("SEED<>\n", res.stdout)
				self.assertEqual(h.state["refs"], st["refs"])

	def test_seeded_read_skips_the_listing_once(self) -> None:
		st: dict = {}
		_seed_lease(st, _record(4))
		h = _Harness(st)
		res = h.lib(f'{SEED_VAR}={"c" * 40}; _merge_lease_read main; echo "rc=$? sha=$MERGE_LEASE_SHA state=$MERGE_LEASE_STATE pr=$MERGE_LEASE_PR"; '
			f'printf "SEED<%s>\\n" "${{{SEED_VAR}}}"; echo MARK >> "$FAKE_GH_LOG"; '
			'_merge_lease_read main; echo "rc2=$? sha2=$MERGE_LEASE_SHA"')
		self.assertIn(f"rc=0 sha={'c' * 40} state=held pr=4\n", res.stdout, res.stderr)
		self.assertIn("SEED<>\n", res.stdout)
		self.assertIn(f"rc2=0 sha2={'c' * 40}\n", res.stdout)
		mark = h.calls.index("MARK")
		first, second = h.calls[:mark], h.calls[mark + 1:]
		self.assertEqual(sum("matching-refs" in c for c in first), 0, first)
		self.assertEqual(sum("git/commits/" in c for c in first), 1, first)
		# The seed was consumed: the following unseeded read lists again.
		self.assertEqual(sum("git/matching-refs/merge-lease/main" in c for c in second), 1, second)
		self.assertEqual(sum("git/commits/" in c for c in second), 1, second)

	def test_invalid_seed_falls_back_to_the_per_base_listing(self) -> None:
		fields = 'echo "rc=$? sha=$MERGE_LEASE_SHA state=$MERGE_LEASE_STATE pr=$MERGE_LEASE_PR paths=$MERGE_LEASE_PATHS"'
		st: dict = {}
		_seed_lease(st, _record(4))
		baseline = _Harness(st).lib(f"_merge_lease_read main; {fields}").stdout
		self.assertIn("rc=0", baseline)
		for seed in ("zzz", "c" * 39, "C" * 40, "e" * 41, ""):
			with self.subTest(seed=seed):
				h = _Harness(st)
				res = h.lib(f'{SEED_VAR}="{seed}"; _merge_lease_read main; {fields}; printf "SEED<%s>\\n" "${{{SEED_VAR}}}"')
				self.assertIn(baseline, res.stdout, res.stderr)
				self.assertIn("SEED<>\n", res.stdout)
				self.assertEqual(_base_listing_calls(h), 1, h.calls)
		# An absent seed with no lease ref still returns 2.
		res = _Harness({}).lib('_merge_lease_read main; echo "rc=$?"')
		self.assertIn("rc=2\n", res.stdout, res.stderr)

	def test_seeded_read_of_a_missing_commit_returns_1_without_listing(self) -> None:
		st: dict = {}
		_seed_lease(st, _record(4))
		h = _Harness(st)
		res = h.lib(f'{SEED_VAR}={"9" * 40}; _merge_lease_read main; echo "rc=$?"')
		self.assertIn("rc=1\n", res.stdout, res.stderr)
		self.assertEqual(_calls_with(h, "matching-refs"), 0, h.calls)

	def test_stale_seed_fails_closed_on_write(self) -> None:
		old, new = "c" * 40, "d" * 40
		st: dict = {}
		_seed_lease(st, _record(4), sha=old)
		st["commits"][new] = {"message": _record(6), "tree": "f" * 40, "parents": [old]}
		st["refs"][REF] = new
		h = _Harness(st)
		res = h.lib(f'{SEED_VAR}={old}; _merge_lease_read main; echo "rc=$? sha=$MERGE_LEASE_SHA pr=$MERGE_LEASE_PR"; '
			f'_merge_lease_write main released 4 {HEAD} ""; echo "wrc=$?"')
		self.assertIn(f"rc=0 sha={old} pr=4\n", res.stdout, res.stderr)
		self.assertIn("wrc=3\n", res.stdout, res.stderr)
		self.assertEqual(h.state["refs"][REF], new)
		# The refused PATCH re-read unseeded (fresh listing).
		self.assertEqual(_calls_with(h, "git/matching-refs/merge-lease/main"), 1, h.calls)

	def test_only_the_tick_sets_the_seed(self) -> None:
		train = TRAIN.read_text().splitlines()
		assigns = [i for i, ln in enumerate(train) if re.search(rf"\b{SEED_VAR}=", ln)]
		self.assertEqual(len(assigns), 2, assigns)
		read = [i for i, ln in enumerate(train) if '_merge_lease_read "${tick_base}"' in ln]
		self.assertEqual(len(read), 1, read)
		self.assertEqual(assigns, [read[0] - 1, read[0] + 2])
		self.assertIn('="${tick_read_seed_sha}"', train[assigns[0]])
		self.assertTrue(train[assigns[1]].strip() == f'{SEED_VAR}=""')
		# In the library, code (non-comment) uses sit inside _merge_lease_read.
		lib = LIB.read_text()
		start = lib.index("\n_merge_lease_read()\n{\n")
		end = lib.index("\n}\n", start)
		for m in re.finditer(SEED_VAR, lib):
			line = lib[lib.rindex("\n", 0, m.start()) + 1:lib.index("\n", m.start())]
			if line.lstrip().startswith("#"):
				continue
			self.assertTrue(start < m.start() < end, line)
		# No other script mentions it, so every other caller reads fresh.
		for path in sorted((REPO_ROOT / "scripts").glob("*.sh")):
			if path in (LIB, TRAIN):
				continue
			self.assertNotIn(SEED_VAR, path.read_text(), str(path))



# Issue #12119: a waiter whose only final-CI run was cancelled (its summary
# check `lint` reports failure because other jobs did not succeed) keeps its
# queue place instead of being skipped as final_ci_failed. Fixture: the check
# runs seen on #12119's head after run 51931686656 was cancelled. Module level
# so the plan's acceptance targets `path::name` resolve under pytest.
_CXL_RUN = 51931686656
_CXL_ENV = {"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "lint", "AUTO_MERGE_REQUIRED_CI_CHECK": "lint",
	"REVIEW_FINAL_CI_WORKFLOW": "ci.yml"}
_CXL_HELD = "MERGE_LEASE pr=5 base=main mode=tick outcome=held reason=final_ci_cancelled\n"


def _cxl_run(run_id: int = _CXL_RUN, *, num: int = 5, status: str = "completed", conclusion: str | None = "cancelled",
		title: str | None = None) -> dict:
	return {"id": run_id, "name": "CI", "display_title": title or f"CI [pr:{num}] [delta]", "status": status,
		"conclusion": conclusion, "event": "workflow_dispatch", "path": f".github/workflows/ci.yml@refs/heads/ai/issue-{num}",
		"head_sha": _sha(num), "run_attempt": 1}


def _cxl_checks(run_id: int = _CXL_RUN, *, lint_run: int | None = None) -> list[dict]:
	def url(rid: int, job: int) -> str:
		return f"https://github.com/owner/repo/actions/runs/{rid}/job/{job}"
	cancelled = [(1, "tests-system-python (31)"), (2, "budget-watch"), (3, "final-ci-failed")]
	return [*({"id": i, "name": n, "status": "completed", "conclusion": "cancelled", "details_url": url(run_id, i)} for i, n in cancelled),
		{"id": 4, "name": "lint", "status": "completed", "conclusion": "failure", "details_url": url(lint_run or run_id, 4)}]


def _ci_final_starts(h: _Harness) -> list[list[str]]:
	return [d for d in h.state.get("dispatched", []) if "ci.yml" in d]


def _cxl_state(runs: list[dict], *, checks: list[dict] | None = None, num: int = 5) -> dict:
	st = {"pulls": [_pull(num)], "labels": {str(num): [WAIT]}, "files": {str(num): [f"f{num}.py"]}}
	_seed_lease(st, _record(3, state="released", paths=""))
	_gates_ok(st, num)
	st["runs"] = {_sha(num): runs}
	st["wf_runs"] = {_sha(num): runs}
	st["check_runs"] = {_sha(num): _cxl_checks() if checks is None else checks}
	return st


def test_waiter_with_only_cancelled_final_ci_stays_eligible() -> None:
	h, out = _p2_tick(_cxl_state([_cxl_run()]), env=_CXL_ENV)
	assert _CXL_HELD in out, out
	assert "reason=final_ci_failed" not in out, out
	assert WAIT in h.state["labels"]["5"], out
	# Not ready on the cancelled run: ci/final is still required.
	assert "pr=5 base=main mode=tick outcome=skipped reason=final_ci_pending" in out, out
	assert "pr=5 base=main mode=tick outcome=granted" not in out, out
	assert len(_ci_final_starts(h)) == 1, h.state.get("dispatched")
	# No read beyond the wait's own runs listing.
	assert _calls_with(h, f"actions/runs?head_sha={_sha(5)}") == 1, h.calls


def test_waiter_with_cancelled_and_failed_final_ci_is_skipped() -> None:
	runs = [_cxl_run(), _cxl_run(_CXL_RUN + 1, conclusion="failure", title="CI [pr:5]")]
	h, out = _p2_tick(_cxl_state(runs), env=_CXL_ENV)
	assert "MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=final_ci_failed" in out, out
	assert "final_ci_cancelled" not in out, out
	assert WAIT not in h.state["labels"]["5"], out


def test_waiter_with_cancelled_final_ci_and_a_run_in_flight_is_unchanged() -> None:
	for status in ("queued", "in_progress"):
		runs = [_cxl_run(), _cxl_run(_CXL_RUN + 1, status=status, conclusion=None, title="CI [pr:5]")]
		h, out = _p2_tick(_cxl_state(runs), env=_CXL_ENV)
		assert "final_ci_cancelled" not in out, (status, out)
		# Today's answer: the settled red `lint` with no check-run pending.
		assert "MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=final_ci_failed" in out, (status, out)
		assert _ci_final_starts(h) == [], (status, h.state.get("dispatched"))


def test_cancelled_waiter_with_a_foreign_failed_check_is_skipped() -> None:
	# `lint` failed in a run that is not one of the cancelled final-CI runs.
	h, out = _p2_tick(_cxl_state([_cxl_run()], checks=_cxl_checks(lint_run=777)), env=_CXL_ENV)
	assert "MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=final_ci_failed" in out, out
	assert "final_ci_cancelled" not in out, out
	# A failed check-run naming no run at all cannot be bound either.
	checks = _cxl_checks()
	checks[-1] = dict(checks[-1], details_url="")
	h, out = _p2_tick(_cxl_state([_cxl_run()], checks=checks), env=_CXL_ENV)
	assert "reason=final_ci_failed" in out, out
	assert "final_ci_cancelled" not in out, out


def test_cancelled_waiter_without_final_ci_workflow_is_skipped() -> None:
	for env in ({k: v for k, v in _CXL_ENV.items() if k != "REVIEW_FINAL_CI_WORKFLOW"},
			{**_CXL_ENV, "REVIEW_FINAL_CI_WORKFLOW": ""},
			{**_CXL_ENV, "MERGE_LEASE_READY_GRANT_ENABLED": "false"}):
		h, out = _p2_tick(_cxl_state([_cxl_run()]), env=env)
		assert "MERGE_LEASE pr=5 base=main mode=tick outcome=skipped reason=final_ci_failed" in out, (env, out)
		assert "final_ci_cancelled" not in out, (env, out)


def test_holder_with_only_cancelled_final_ci_keeps_todays_rules() -> None:
	st: dict = {"pulls": [dict(_pull(4), draft=False, title="")]}
	_seed_lease(st, _record(4))
	_head_gate(st, _sha(4))
	st["runs"] = {_sha(4): [_cxl_run(num=4)]}
	st["check_runs"] = {_sha(4): [dict(c, details_url=c["details_url"]) for c in _cxl_checks()]}
	h, out = _p2_tick(st, env=_CXL_ENV)
	assert "final_ci_cancelled" not in out, out
	assert re.search(r"MERGE_LEASE pr=4 base=main mode=tick outcome=released reason=revoked_final_ci_failed ", out), out


if __name__ == "__main__":
	unittest.main()
