#!/usr/bin/env python3
"""Required-checks wait: absent-CI hand-off (workflow-optimization-2027-01-01 S1/R1).

`_pr_wait_for_required_checks` (scripts/pr_checks_lib.sh) used to poll for its
whole budget when no CI check was bound to the head (run 53033397604: 2,751 s,
`outcome=timeout ci_state=absent waited_s=2700`). It now stops early with the
same timeout contract and the same final-CI-merge-pending mark once the named
CI check has stayed absent, with nothing pending, for
AUTO_MERGE_CHECKS_ABSENT_HANDOFF_MINUTES (default 15, 0 = off), and the two
generic timeout lines name their reason.

`sleep` is stubbed (logged, no real time passes), as are `gh_retry` and
`_safe_gh_jq`. The harness is a trimmed copy of the one in
tests/test_pr_checks_lib_wait_backoff.py so the two files stay independent.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LIB = REPO_ROOT / "scripts" / "pr_checks_lib.sh"
COLLECTOR = REPO_ROOT / "scripts" / "collect_workflow_logs.py"
HEAD = "a" * 40


def _check_runs(*entries: tuple) -> str:
	"""--paginate --slurp shape; entry = (id, name, status, conclusion)."""
	return json.dumps([{"check_runs": [
		{"id": e[0], "name": e[1], "status": e[2], "conclusion": e[3] or None,
			"details_url": "https://github.com/o/r/actions/runs/999/job/1"} for e in entries
	]}])


def _ci_runs(*entries: tuple) -> str:
	"""entry = (name, status, id[, conclusion])."""
	return json.dumps({"workflow_runs": [
		{"name": e[0], "status": e[1], "id": e[2], "conclusion": e[3] if len(e) > 3 else None,
			"run_attempt": 1} for e in entries
	]})


PROTECTION = json.dumps({"required_status_checks": {"contexts": ["CI"]}})
# `lint` (the named CI check) is not on the head at all.
LINT_ABSENT = _check_runs((1, "CI", "completed", "success"))
# A required check-run is still running and `lint` is absent.
CI_RUNNING_LINT_ABSENT = _check_runs((1, "CI", "in_progress", ""))
# `lint` exists and is still running.
LINT_RUNNING = _check_runs((1, "CI", "completed", "success"), (2, "lint", "in_progress", ""))
NO_RUNS = json.dumps({"workflow_runs": []})
CI_DONE = _ci_runs(("CI", "completed", 999, "success"))


def _wait(*, check_runs: list[str], ci_runs: list[str] | None = None, max_minutes: str = "10",
		poll: str = "60", handoff: str | None = None,
		env: dict[str, str] | None = None) -> tuple[list[tuple[int, str]], list[str], str]:
	"""Run one wait; returns ([(rc, outcome)], call log, output)."""
	if shutil.which("jq") is None:
		raise unittest.SkipTest("jq binary not available in test environment")
	tmp = Path(tempfile.mkdtemp(prefix="pr_wait_absent_handoff_"))
	try:
		for name, seq in (("check_runs", check_runs), ("ci_runs", ci_runs or [NO_RUNS])):
			(tmp / f"{name}.json").write_text(json.dumps(seq), encoding="utf-8")
		call_log = tmp / "calls.log"
		script = f"""
set -uo pipefail
gh_retry() {{ "$@"; }}
_seq() {{
  local f="${{SEQ_DIR}}/$1.json" c="${{SEQ_DIR}}/$1.n" n
  n="$(cat "$c" 2>/dev/null || echo 0)"; printf '%s' "$((n + 1))" > "$c"
  jq -r --argjson n "$n" '.[ ([$n, (length - 1)] | min) ]' "$f"
}}
_fixture() {{
  case "$*" in
    *"-X POST"*) printf '%s' '{{}}' ;;
    *"/protection"*) printf '%s' "${{PROTECTION_JSON}}" ;;
    *"/check-runs"*) _seq check_runs ;;
    *"/actions/runs?head_sha="*) _seq ci_runs ;;
    *"/statuses"*) printf '%s' '[]' ;;
    user) printf '%s' '{{"login":"workflow-bot"}}' ;;
    *) printf '%s' '{{}}' ;;
  esac
}}
_safe_gh_jq() {{ printf 'SAFE %s\\n' "$*" >> "${{CALL_LOG}}"; _fixture "$@"; }}
source {str(LIB)!r}
sleep() {{ printf 'SLEEP %s\\n' "$1" >> "${{CALL_LOG}}"; }}
_pr_wait_for_required_checks 7 {HEAD} main {shlex.quote(max_minutes)}; rc=$?
printf "WAIT rc=%s outcome=%s waited=%s\\n" "${{rc}}" "${{PR_CHECKS_WAIT_OUTCOME}}" "${{PR_CHECKS_WAIT_WAITED_S}}"
"""
		full_env = {
			"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
			"PYTHONDONTWRITEBYTECODE": "1",
			"PR_CHECKS_REPOSITORY": "owner/repo",
			"GITHUB_RUN_ID": "4242",
			"AUTO_MERGE_CHECKS_POLL_SECONDS": poll,
			"AUTO_MERGE_CHECKS_POLL_MAX_SECONDS": poll,
			"AUTO_MERGE_REQUIRED_CI_CHECK": "lint",
			"SEQ_DIR": str(tmp),
			"CALL_LOG": str(call_log),
			"PROTECTION_JSON": PROTECTION,
		}
		if handoff is not None:
			full_env["AUTO_MERGE_CHECKS_ABSENT_HANDOFF_MINUTES"] = handoff
		full_env.update(env or {})
		res = subprocess.run(["bash", "-c", script], env=full_env, capture_output=True, text=True,
			timeout=300, check=False)
		assert res.returncode == 0, res.stderr
		results = []
		for line in res.stdout.splitlines():
			if line.startswith("WAIT "):
				fields = dict(part.split("=", 1) for part in line[5:].split())
				results.append((int(fields["rc"]), fields["outcome"]))
		calls = call_log.read_text().splitlines() if call_log.exists() else []
		return results, calls, res.stdout + res.stderr
	finally:
		shutil.rmtree(tmp, ignore_errors=True)


def _marks(calls: list[str]) -> list[str]:
	return [c for c in calls if " -X POST " in f" {c} " and "/statuses/" in c]


def _checks_lines(out: str) -> list[str]:
	return [line for line in out.splitlines() if line.startswith("AUTOFIX_AUTO_MERGE_CHECKS ")]


def _handoff_line(waited: int) -> str:
	return (f"AUTOFIX_AUTO_MERGE_CHECKS pr=7 head_sha={HEAD} outcome=timeout waited_s={waited} pending=0 "
		"reason=ci_absent_handoff ci_check=lint ci_state=absent")


class AbsentCiHandoff(unittest.TestCase):
	def test_handoff_fires_after_the_threshold_and_marks_the_head(self) -> None:
		results, calls, out = _wait(check_runs=[LINT_ABSENT], handoff="2", max_minutes="10")
		self.assertEqual(results, [(1, "timeout")], out)
		self.assertEqual(_checks_lines(out), [_handoff_line(120)], out)
		self.assertIn("waited=120", out)
		marks = _marks(calls)
		self.assertEqual(len(marks), 1, calls)
		self.assertIn(f"statuses/{HEAD}", marks[0])
		self.assertIn("state=pending", marks[0])
		self.assertIn(f"FINAL_CI_MERGE_PENDING pr=7 head={HEAD} outcome=marked", out)

	def test_default_threshold_is_fifteen_minutes(self) -> None:
		results, _, out = _wait(check_runs=[LINT_ABSENT], handoff=None, max_minutes="45")
		self.assertEqual(results, [(1, "timeout")], out)
		self.assertEqual(_checks_lines(out), [_handoff_line(900)], out)

	def test_invalid_value_behaves_like_fifteen(self) -> None:
		for value in ("abc", "-3", "1.5", ""):
			with self.subTest(value=value):
				results, _, out = _wait(check_runs=[LINT_ABSENT], handoff=value, max_minutes="45")
				self.assertEqual(results, [(1, "timeout")], out)
				self.assertEqual(_checks_lines(out), [_handoff_line(900)], out)

	def test_leading_zero_is_read_as_decimal(self) -> None:
		results, _, out = _wait(check_runs=[LINT_ABSENT], handoff="08", max_minutes="45")
		self.assertEqual(results, [(1, "timeout")], out)
		self.assertEqual(_checks_lines(out), [_handoff_line(480)], out)

	def test_zero_turns_the_handoff_off(self) -> None:
		results, calls, out = _wait(check_runs=[LINT_ABSENT], handoff="0", max_minutes="4")
		self.assertEqual(results, [(1, "timeout")], out)
		lines = _checks_lines(out)
		self.assertEqual(len(lines), 1, out)
		self.assertIn("outcome=timeout waited_s=240 pending=0 reason=budget_exhausted_state ci_check=lint ci_state=absent", lines[0])
		self.assertNotIn("ci_absent_handoff", out)
		self.assertEqual(len(_marks(calls)), 1, calls)

	def test_no_handoff_while_a_check_run_is_pending(self) -> None:
		results, _, out = _wait(check_runs=[CI_RUNNING_LINT_ABSENT], handoff="1", max_minutes="4")
		self.assertEqual(results, [(1, "timeout")], out)
		self.assertNotIn("ci_absent_handoff", out)
		lines = _checks_lines(out)
		self.assertEqual(len(lines), 1, out)
		self.assertIn("outcome=timeout waited_s=240 ", lines[0])
		self.assertIn(" pending=1 reason=budget_exhausted ci_check=lint ci_state=absent", lines[0])

	def test_no_handoff_while_the_ci_check_is_pending(self) -> None:
		results, _, out = _wait(check_runs=[LINT_RUNNING], ci_runs=[CI_DONE], handoff="1", max_minutes="4")
		self.assertEqual(results, [(1, "timeout")], out)
		self.assertNotIn("ci_absent_handoff", out)
		lines = _checks_lines(out)
		self.assertEqual(len(lines), 1, out)
		self.assertIn("outcome=timeout waited_s=240 ", lines[0])
		# A running `lint` makes the gate report pending check-runs, so the
		# generic bottom-of-loop timeout applies.
		self.assertIn(" pending=1 reason=budget_exhausted ci_check=lint ci_state=pending", lines[0])

	def test_no_handoff_when_the_budget_left_is_below_the_threshold(self) -> None:
		results, _, out = _wait(check_runs=[LINT_ABSENT], handoff="2", max_minutes="3")
		self.assertEqual(results, [(1, "timeout")], out)
		self.assertEqual(_checks_lines(out), [
			f"AUTOFIX_AUTO_MERGE_CHECKS pr=7 head_sha={HEAD} outcome=timeout waited_s=180 pending=0 "
			"reason=budget_exhausted_state ci_check=lint ci_state=absent",
		], out)

	def test_budget_equal_to_the_threshold_never_hands_off(self) -> None:
		results, _, out = _wait(check_runs=[LINT_ABSENT], handoff="2", max_minutes="2")
		self.assertEqual(results, [(1, "timeout")], out)
		self.assertNotIn("ci_absent_handoff", out)
		self.assertIn("waited_s=120 pending=0 reason=budget_exhausted_state", out)

	def test_zero_minute_caller_is_unchanged(self) -> None:
		results, calls, out = _wait(check_runs=[LINT_ABSENT], handoff="1", max_minutes="0")
		self.assertEqual(results, [(1, "timeout")], out)
		self.assertEqual(_checks_lines(out), [
			f"AUTOFIX_AUTO_MERGE_CHECKS pr=7 head_sha={HEAD} outcome=timeout waited_s=0 pending=0 "
			"reason=budget_exhausted_state ci_check=lint ci_state=absent",
		], out)
		self.assertEqual(_marks(calls), [])
		self.assertNotIn("FINAL_CI_MERGE_PENDING", out)

	def test_a_pending_tick_restarts_the_streak(self) -> None:
		# absent at 0 and 60, pending at 120, absent again from 180: the
		# streak restarts at 180 and reaches two minutes at 300.
		seq = [LINT_ABSENT, LINT_ABSENT, LINT_RUNNING, LINT_ABSENT]
		results, _, out = _wait(check_runs=seq, ci_runs=[CI_DONE], handoff="2", max_minutes="10")
		self.assertEqual(results, [(1, "timeout")], out)
		self.assertEqual(_checks_lines(out), [_handoff_line(300)], out)

	def test_no_handoff_without_a_readable_runs_listing(self) -> None:
		# AUTO_MERGE_WAIT_WORKFLOWS=none reads no runs listing
		# (PR_CHECKS_RUNS_READ=disabled), and an unreadable listing leaves it
		# false: a queued CI run would be invisible, so no hand-off.
		for runs_env, ci_runs in (({"AUTO_MERGE_WAIT_WORKFLOWS": "none"}, None), ({}, ["not json"])):
			with self.subTest(env=runs_env, ci_runs=ci_runs):
				results, _, out = _wait(check_runs=[LINT_ABSENT], ci_runs=ci_runs, handoff="1",
					max_minutes="3", env=runs_env)
				self.assertEqual(results, [(1, "timeout")], out)
				self.assertNotIn("ci_absent_handoff", out)


class TimeoutReasonTokens(unittest.TestCase):
	def test_timeout_lines_in_the_source_carry_their_reason(self) -> None:
		text = LIB.read_text(encoding="utf-8")
		start = text.index("_pr_wait_for_required_checks()\n{")
		body = text[start:text.index("\n}\n", start)]
		self.assertEqual(body.count(
			"outcome=timeout waited_s=${waited} pending=${PR_CHECKS_LAST_PENDING:-0} reason=budget_exhausted_state ci_check="), 1)
		self.assertEqual(body.count(
			"outcome=timeout waited_s=${waited} pending=${PR_CHECKS_LAST_PENDING:-0} reason=budget_exhausted ci_check="), 1)
		self.assertEqual(body.count("pending=0 reason=ci_absent_handoff ci_check="), 1)
		self.assertNotIn("pending=${PR_CHECKS_LAST_PENDING:-0} ci_check=${PR_CHECKS_LAST_CI_NAME:-none} ci_state=${PR_CHECKS_LAST_CI_STATE:-unknown}\"\n\t\t\tif", body)

	def test_helper_carries_its_own_default(self) -> None:
		self.assertIn('"${AUTO_MERGE_CHECKS_ABSENT_HANDOFF_MINUTES:-15}"', LIB.read_text(encoding="utf-8"))


class CollectorParsesNewLines(unittest.TestCase):
	@classmethod
	def setUpClass(cls) -> None:
		spec = importlib.util.spec_from_file_location("collect_workflow_logs_absent_handoff", COLLECTOR)
		assert spec is not None and spec.loader is not None
		module = importlib.util.module_from_spec(spec)
		sys.dont_write_bytecode = True
		spec.loader.exec_module(module)
		cls.line_re = module.AUTOFIX_AUTO_MERGE_CHECKS_LINE

	def test_every_new_reason_token_parses(self) -> None:
		for reason, state, pending in (("ci_absent_handoff", "absent", "0"),
				("budget_exhausted_state", "pending", "0"), ("budget_exhausted", "unknown", "2")):
			with self.subTest(reason=reason):
				line = (f"AUTOFIX_AUTO_MERGE_CHECKS pr=7 head_sha={HEAD} outcome=timeout waited_s=900 "
					f"pending={pending} reason={reason} ci_check=lint ci_state={state}")
				m = self.line_re.match(line)
				self.assertIsNotNone(m, line)
				assert m is not None
				self.assertEqual(m.group(1), "timeout")
				self.assertEqual(m.group(2), "900")
				self.assertEqual(m.group(3), reason)
				self.assertEqual(m.group(4), state)

	def test_lines_printed_by_the_wait_parse(self) -> None:
		for kwargs in ({"handoff": "2", "max_minutes": "10"}, {"handoff": "0", "max_minutes": "2"},
				{"handoff": "1", "max_minutes": "2", "check_runs_override": [CI_RUNNING_LINT_ABSENT]}):
			with self.subTest(**{k: str(v) for k, v in kwargs.items()}):
				check_runs = kwargs.pop("check_runs_override", [LINT_ABSENT])
				_, _, out = _wait(check_runs=check_runs, **kwargs)
				lines = _checks_lines(out)
				self.assertEqual(len(lines), 1, out)
				m = self.line_re.match(lines[0])
				self.assertIsNotNone(m, lines[0])
				assert m is not None
				self.assertIn(m.group(3), ("ci_absent_handoff", "budget_exhausted_state", "budget_exhausted"))


if __name__ == "__main__":
	unittest.main()
