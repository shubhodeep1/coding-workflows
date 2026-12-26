#!/usr/bin/env python3
"""Contract tests for scripts/release_ci_gate.sh (Refs #6532, re-issued from #6775).

Both stable release workflows run the gate on the exact commit they release
before any changelog push or tag write. The gate must pass only when the
newest github-actions `lint` check-run of a `.github/workflows/ci.yml` run
for that SHA completed with `success`, and fail closed on everything else.

These tests drive the real script with a fake ``gh`` on PATH that serves
synthetic fixtures (no real repositories, SHAs or tokens) and records every
call. The stubbed-gh cases in scripts/ci_release_ci_gate_stub_cases.sh, run by
ci.yml's "Release CI gate tests" step, also check
that both release jobs call the gate in the right order; this file covers
the gate's own decisions.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "release_ci_gate.sh"

SHA = "a" * 40
OTHER_SHA = "b" * 40
TOKEN_SENTINEL = "ghp_TESTSENTINEL0000"
CI_RUN = {"head_sha": SHA, "path": ".github/workflows/ci.yml", "check_suite_id": 100}
ACTIVE_RUN = dict(CI_RUN, id=555, status="in_progress", conclusion=None)

FAKE_GH = r"""#!/usr/bin/env bash
set -euo pipefail
fx="${RCG_TEST_FIXTURE_DIR:?}"
printf '%s\n' "$*" >> "${fx}/calls.log"
if [ -f "${fx}/fail" ]; then
  echo "stub gh: forced failure" >&2
  exit 1
fi
case "$*" in
  *actions/workflows/ci.yml/runs*) cat "${fx}/runs.json" ;;
  *"/compare/"*)
    # Superseded read (issue #11519): compare.txt stands in for `--jq .status`.
    if [ -f "${fx}/compare.txt" ]; then
      cat "${fx}/compare.txt"
    else
      echo "stub gh: no compare fixture" >&2
      exit 1
    fi
    ;;
  *"check-runs?filter=all"*)
    # Failed-jobs read (issue #11405): no check_name, never bumps the poll counter.
    if [ -f "${fx}/fail_all_checks" ]; then
      echo "stub gh: forced all-check-runs failure" >&2
      exit 1
    fi
    if [ -f "${fx}/all_checks.json" ]; then
      cat "${fx}/all_checks.json"
    else
      cat "${fx}/checks.json"
    fi
    ;;
  *check-runs*)
    if [ -f "${fx}/fail_checks" ]; then
      echo "stub gh: forced check-runs failure" >&2
      exit 1
    fi
    # Zero-based poll index: poll N (1-based) reads checks.<N-1>.json, else checks.json.
    n=0
    if [ -f "${fx}/counter" ]; then n="$(cat "${fx}/counter")"; fi
    echo "$((n + 1))" > "${fx}/counter"
    if [ -f "${fx}/checks.${n}.json" ]; then
      cat "${fx}/checks.${n}.json"
    else
      cat "${fx}/checks.json"
    fi
    ;;
  *) echo "stub gh: unexpected call: $*" >&2; exit 1 ;;
esac
"""


def _check(run_id=1, status="completed", conclusion="success", head=SHA, app="github-actions", suite=100, name="lint"):
	return {
		"id": run_id,
		"name": name,
		"head_sha": head,
		"status": status,
		"conclusion": conclusion,
		"app": {"slug": app},
		"check_suite": {"id": suite},
	}


def _pages(key, items):
	return json.dumps([{key: items}])


def _write_case(root, case, runs, checks, extra=None):
	case_dir = root / case
	case_dir.mkdir(parents=True)
	(case_dir / "runs.json").write_text(
		runs if isinstance(runs, str) else _pages("workflow_runs", runs), encoding="utf-8"
	)
	(case_dir / "checks.json").write_text(
		checks if isinstance(checks, str) else _pages("check_runs", checks), encoding="utf-8"
	)
	for name, body in (extra or {}).items():
		(case_dir / name).write_text(body, encoding="utf-8")
	return case_dir


class ReleaseCiGateTest(unittest.TestCase):
	def setUp(self) -> None:
		self._tmp = tempfile.TemporaryDirectory()
		self.addCleanup(self._tmp.cleanup)
		self.root = Path(self._tmp.name)
		bin_dir = self.root / "bin"
		bin_dir.mkdir()
		gh = bin_dir / "gh"
		gh.write_text(FAKE_GH, encoding="utf-8")
		gh.chmod(0o755)
		self.fx = self.root / "fx"
		self.fx.mkdir()
		env = dict(os.environ)
		for key in ("RELEASE_CI_GATE_CHECK_NAME", "RELEASE_CI_GATE_WORKFLOW_PATH", "RELEASE_CI_GATE_RUN_WAIT_SECS"):
			env.pop(key, None)
		env.update(
			{
				"PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
				"GH_RETRY_MAX_ATTEMPTS": "1",
				"RELEASE_CI_GATE_WAIT_SECS": "0",
				"RELEASE_CI_GATE_POLL_SECS": "1",
				"RUNNER_TEMP": str(self.root),
				"PYTHONDONTWRITEBYTECODE": "1",
				"GH_TOKEN": TOKEN_SENTINEL,
			}
		)
		self.env = env

	def _case(self, case, runs=None, checks=None, extra=None):
		return _write_case(
			self.fx,
			case,
			[CI_RUN] if runs is None else runs,
			[_check()] if checks is None else checks,
			extra,
		)

	def _run(self, case, *, repo="owner/repo", sha=SHA, args=None, **env_overrides):
		env = dict(self.env)
		env["RCG_TEST_FIXTURE_DIR"] = str(self.fx / case)
		env.update(env_overrides)
		argv = ["bash", str(SCRIPT)] + (list(args) if args is not None else [repo, sha])
		proc = subprocess.run(
			argv,
			cwd=REPO_ROOT,
			env=env,
			stdout=subprocess.PIPE,
			stderr=subprocess.STDOUT,
			text=True,
			timeout=60,
		)
		return proc.returncode, proc.stdout

	def _assert_gate(self, case, want_rc, pattern, **kwargs):
		rc, out = self._run(case, **kwargs)
		flat = out.replace("\n", " ")
		msg = f"case={case} rc={rc} (want {want_rc}) pattern=/{pattern}/\n{out}"
		self.assertEqual(rc, want_rc, msg)
		self.assertRegex(flat, pattern, msg)
		return out

	def _check_reads(self, case):
		counter = self.fx / case / "counter"
		return int(counter.read_text().strip()) if counter.exists() else 0

	def test_pass(self) -> None:
		self._case("success")
		self._assert_gate(
			"success",
			0,
			rf"RELEASE_CI_GATE repo=owner/repo sha={SHA} outcome=pass reason=success "
			r"check_run_id=1 status=completed conclusion=success waited_secs=",
		)

	def test_pass_with_ref_suffix_path(self) -> None:
		self._case("ref", runs=[dict(CI_RUN, path=".github/workflows/ci.yml@refs/heads/stable")])
		self._assert_gate("ref", 0, r"outcome=pass reason=success")

	def test_missing_check_run_times_out(self) -> None:
		self._case("missing", runs=[], checks=[])
		self._assert_gate("missing", 1, r"outcome=fail reason=wait_timeout .*last_state=missing")

	def test_pending_single_check_times_out(self) -> None:
		self._case("pending", checks=[_check(status="in_progress", conclusion=None)])
		self._assert_gate(
			"pending", 1, r"outcome=fail reason=wait_timeout .*status=in_progress .*last_state=pending"
		)

	def test_pending_then_timeout_after_polling(self) -> None:
		self._case("pending_poll", checks=[_check(status="queued", conclusion=None)])
		self._assert_gate(
			"pending_poll",
			1,
			r"outcome=waiting reason=pending.*outcome=fail reason=wait_timeout .*last_state=pending",
			# 3s, not 2s: waited_secs uses whole-second `date +%s`, so a slow
			# first poll could otherwise time out before logging `waiting`.
			RELEASE_CI_GATE_WAIT_SECS="3",
		)
		self.assertGreaterEqual(self._check_reads("pending_poll"), 2)

	def test_pending_then_success(self) -> None:
		self._case(
			"pending_then_success",
			extra={"checks.0.json": _pages("check_runs", [_check(status="queued", conclusion=None)])},
		)
		self._assert_gate(
			"pending_then_success",
			0,
			r"outcome=waiting reason=pending.*outcome=pass reason=success",
			RELEASE_CI_GATE_WAIT_SECS="5",
		)

	def test_failed_conclusions_fail_at_once(self) -> None:
		for conclusion in ("failure", "cancelled", "skipped", "timed_out", "neutral"):
			with self.subTest(conclusion=conclusion):
				case = f"concl_{conclusion}"
				self._case(case, checks=[_check(conclusion=conclusion)])
				# A cancelled aggregate is reported as ci_cancelled (issue #11519).
				reason = "ci_cancelled" if conclusion == "cancelled" else f"conclusion_{conclusion}"
				# A long wait budget proves a completed failure does not poll.
				self._assert_gate(
					case,
					1,
					rf"outcome=fail reason={reason} ",
					RELEASE_CI_GATE_WAIT_SECS="30",
				)
				self.assertEqual(self._check_reads(case), 1)

	def test_wrong_sha(self) -> None:
		self._case("sha_mismatch", checks=[_check(head=OTHER_SHA)])
		self._assert_gate("sha_mismatch", 1, r"outcome=fail reason=sha_mismatch")

	def test_ci_run_for_other_sha_is_not_counted(self) -> None:
		self._case("ci_other_sha", runs=[dict(CI_RUN, head_sha=OTHER_SHA)])
		self._assert_gate("ci_other_sha", 1, r"outcome=fail reason=wait_timeout .*last_state=non_actions_app")

	def test_unrelated_same_name_check_is_not_counted(self) -> None:
		variants = {
			"other_app": ([CI_RUN], [_check(app="evil-app")]),
			"other_suite": ([CI_RUN], [_check(suite=999)]),
			"other_workflow": ([dict(CI_RUN, path=".github/workflows/lint.yml")], [_check()]),
		}
		for case, (runs, checks) in variants.items():
			with self.subTest(case=case):
				self._case(case, runs=runs, checks=checks)
				self._assert_gate(case, 1, r"outcome=fail reason=wait_timeout .*last_state=non_actions_app")

	def test_unreadable_output(self) -> None:
		variants = {
			"gh_fail": {"extra": {"fail": ""}},
			"checks_fail": {"extra": {"fail_checks": ""}},
			"malformed_json": {"checks": "not json"},
			"malformed_shape": {"checks": json.dumps({"check_runs": [_check()]})},
			"page_without_key": {"checks": json.dumps([{"total_count": 1}])},
			"non_object_item": {"checks": json.dumps([{"check_runs": ["lint"]}])},
			"malformed_runs": {"runs": "not json"},
		}
		for case, spec in variants.items():
			with self.subTest(case=case):
				self._case(case, runs=spec.get("runs"), checks=spec.get("checks"), extra=spec.get("extra"))
				self._assert_gate(case, 1, r"outcome=fail reason=api_unreadable")

	def test_newest_check_run_decides(self) -> None:
		self._case("newest_cancelled", checks=[_check(run_id=10), _check(run_id=11, conclusion="cancelled")])
		self._assert_gate("newest_cancelled", 1, r"outcome=fail reason=ci_cancelled check_run_id=11 ")
		self._case("newest_success", checks=[_check(run_id=10, conclusion="failure"), _check(run_id=11)])
		self._assert_gate("newest_success", 0, r"outcome=pass reason=success check_run_id=11 ")

	def test_invalid_input(self) -> None:
		variants = {
			"short_sha": ["owner/repo", SHA[:39]],
			"upper_sha": ["owner/repo", OTHER_SHA.upper()],
			"shell_repo": ["owner/repo;id", SHA],
			"traversal_repo": ["../..", SHA],
			"missing_arg": ["owner/repo"],
		}
		for case, args in variants.items():
			with self.subTest(case=case):
				self._case(case)
				self._assert_gate(case, 2, r"outcome=fail reason=invalid_input", args=args)
				self.assertFalse((self.fx / case / "calls.log").exists(), "gh must not be called")

	def test_invalid_wait_falls_back_with_warning(self) -> None:
		self._case("bad_wait")
		self._assert_gate(
			"bad_wait",
			0,
			r"::warning::RELEASE_CI_GATE RELEASE_CI_GATE_WAIT_SECS.*outcome=pass",
			RELEASE_CI_GATE_WAIT_SECS="abc",
		)

	def test_api_calls_are_pinned(self) -> None:
		self._case("calls")
		rc, out = self._run("calls")
		self.assertEqual(rc, 0, out)
		calls = (self.fx / "calls" / "calls.log").read_text(encoding="utf-8").splitlines()
		self.assertEqual(
			calls,
			[
				f"api --paginate --slurp repos/owner/repo/actions/workflows/ci.yml/runs?head_sha={SHA}&per_page=100",
				f"api --paginate --slurp repos/owner/repo/commits/{SHA}/check-runs?check_name=lint&filter=all&per_page=100",
			],
		)

	def test_failure_lines_are_error_annotations_and_token_never_logged(self) -> None:
		self._case("tok_fail", checks=[_check(conclusion="failure")])
		rc, fail_out = self._run("tok_fail")
		self.assertEqual(rc, 1, fail_out)
		self.assertIn("::error::RELEASE_CI_GATE ", fail_out)
		self._case("tok_pass")
		rc, pass_out = self._run("tok_pass")
		self.assertEqual(rc, 0, pass_out)
		self.assertNotIn("::error::", pass_out)
		for out in (fail_out, pass_out):
			self.assertNotIn(TOKEN_SENTINEL, out)

	def test_log_line_carries_only_sanitized_tokens(self) -> None:
		self._case("odd_conclusion", checks=[_check(conclusion="bad value;$(id)")])
		out = self._assert_gate("odd_conclusion", 1, r"outcome=fail reason=conclusion_bad_value__")
		self.assertNotIn("$(id)", out)
		self.assertIsNone(re.search(r"conclusion=[^ ]*[;$()]", out))

	# Issue #11405: a conclusion_* failure names the failed CI jobs.

	def test_conclusion_failure_names_failed_ci_jobs(self) -> None:
		runs = [CI_RUN, {"head_sha": SHA, "path": ".github/workflows/lint.yml", "check_suite_id": 200}]
		all_checks = [
			_check(run_id=1, conclusion="failure"),
			_check(run_id=2, conclusion="failure", name="tests (3)"),
			_check(run_id=3, conclusion="timed_out", name="shellcheck"),
			_check(run_id=4, conclusion="success", name="unit"),
			_check(run_id=5, conclusion="failure", suite=200, name="docs"),
			_check(run_id=6, conclusion="failure", app="evil-app", name="codeql"),
			_check(run_id=7, conclusion="failure", head=OTHER_SHA, name="stale"),
		]
		self._case(
			"named",
			runs=runs,
			checks=[_check(conclusion="failure")],
			extra={"all_checks.json": _pages("check_runs", all_checks)},
		)
		out = self._assert_gate(
			"named",
			1,
			rf"RELEASE_CI_GATE repo=owner/repo sha={SHA} outcome=fail reason=conclusion_failure "
			r"check_run_id=1 status=completed conclusion=failure waited_secs=\d+ "
			r"failed_jobs=shellcheck,tests__3_( |$)",
		)
		self.assertIn("::error::RELEASE_CI_GATE ", out)
		for absent in ("unit", "docs", "codeql", "stale", "failed_jobs_truncated"):
			self.assertNotIn(absent, out)
		self.assertEqual(self._check_reads("named"), 1)

	def test_failed_jobs_only_from_run_owning_failed_check(self) -> None:
		# A second ci.yml run for the same SHA (e.g. pushes to main and stable)
		# must not add its jobs to the line the gate's own run produced.
		second_run = {"head_sha": SHA, "path": ".github/workflows/ci.yml", "check_suite_id": 300}
		all_checks = [
			_check(run_id=1, conclusion="failure"),
			_check(run_id=2, conclusion="failure", name="tests"),
			_check(run_id=3, conclusion="failure", suite=300, name="lint"),
			_check(run_id=4, conclusion="failure", suite=300, name="other_run_job"),
		]
		self._case(
			"two_runs",
			runs=[CI_RUN, second_run],
			checks=[_check(conclusion="failure")],
			extra={"all_checks.json": _pages("check_runs", all_checks)},
		)
		out = self._assert_gate("two_runs", 1, r"check_run_id=1 .*failed_jobs=tests( |$)")
		self.assertNotIn("other_run_job", out)

	def test_failed_jobs_newest_check_run_per_job_decides(self) -> None:
		# filter=all returns every attempt: inside the owner suite the newest
		# check-run per job name decides, and a newer same-named job in another
		# ci.yml suite never hides a failed owner-suite job.
		second_run = {"head_sha": SHA, "path": ".github/workflows/ci.yml", "check_suite_id": 300}
		all_checks = [
			_check(run_id=1, conclusion="failure"),
			_check(run_id=2, conclusion="failure", name="tests"),
			_check(run_id=9, conclusion="success", suite=300, name="tests"),
			_check(run_id=3, conclusion="failure", name="rerun_ok"),
			_check(run_id=8, conclusion="success", name="rerun_ok"),
			_check(run_id=4, conclusion="success", name="rerun_bad"),
			_check(run_id=7, conclusion="cancelled", name="rerun_bad"),
		]
		self._case(
			"newest_per_job",
			runs=[CI_RUN, second_run],
			checks=[_check(conclusion="failure")],
			extra={"all_checks.json": _pages("check_runs", all_checks)},
		)
		out = self._assert_gate("newest_per_job", 1, r"check_run_id=1 .*failed_jobs=rerun_bad,tests( |$)")
		self.assertNotIn("rerun_ok", out)

	def test_failed_jobs_none_when_only_aggregate_failed(self) -> None:
		self._case("only_lint", checks=[_check(conclusion="failure")])
		self._assert_gate(
			"only_lint", 1, r"outcome=fail reason=conclusion_failure .*waited_secs=\d+ failed_jobs=none( |$)"
		)

	def test_failed_jobs_unavailable_when_extra_read_breaks(self) -> None:
		variants = {
			"all_fail": {"fail_all_checks": ""},
			"all_not_json": {"all_checks.json": "not json"},
			"all_dict": {"all_checks.json": json.dumps({"check_runs": []})},
		}
		for case, extra in variants.items():
			with self.subTest(case=case):
				self._case(case, checks=[_check(conclusion="cancelled")], extra=extra)
				# The decision and exit code are unchanged; only the extra field degrades.
				# Without a readable leg list a cancelled aggregate keeps
				# conclusion_cancelled and makes no compare call (issue #11519).
				out = self._assert_gate(
					case,
					1,
					r"outcome=fail reason=conclusion_cancelled check_run_id=1 status=completed "
					r"conclusion=cancelled waited_secs=\d+ failed_jobs=unavailable( |$)",
				)
				self.assertNotIn("superseded=", out)
				self.assertNotIn("ci_cancelled", out)
				self.assertEqual(self._compare_calls(case), [])

	def test_failed_jobs_list_is_capped(self) -> None:
		jobs = [_check(run_id=100 + i, conclusion="failure", name=f"job{i:02d}") for i in range(25)]
		self._case(
			"capped",
			checks=[_check(conclusion="failure")],
			extra={"all_checks.json": _pages("check_runs", [_check(conclusion="failure")] + jobs)},
		)
		out = self._assert_gate("capped", 1, r"failed_jobs=[^ ]+ failed_jobs_truncated=5( |$)")
		match = re.search(r"failed_jobs=([^ \n]+)", out)
		names = match.group(1).split(",")
		self.assertEqual(names, [f"job{i:02d}" for i in range(20)])

	def test_non_conclusion_paths_skip_unfiltered_read(self) -> None:
		variants = {
			"skip_success": ({}, 0),
			"skip_pending": ({"checks": [_check(status="in_progress", conclusion=None)]}, 1),
			"skip_sha_mismatch": ({"checks": [_check(head=OTHER_SHA)]}, 1),
			"skip_malformed": ({"checks": "not json"}, 1),
			"skip_missing": ({"runs": [], "checks": []}, 1),
		}
		for case, (spec, want_rc) in variants.items():
			with self.subTest(case=case):
				self._case(case, runs=spec.get("runs"), checks=spec.get("checks"))
				rc, out = self._run(case)
				self.assertEqual(rc, want_rc, out)
				self.assertNotIn("failed_jobs", out)
				calls = (self.fx / case / "calls.log").read_text(encoding="utf-8")
				self.assertNotIn("check-runs?filter=all", calls)

	def test_failure_path_api_calls_are_pinned(self) -> None:
		self._case("fail_calls", checks=[_check(conclusion="failure")])
		rc, out = self._run("fail_calls")
		self.assertEqual(rc, 1, out)
		calls = (self.fx / "fail_calls" / "calls.log").read_text(encoding="utf-8").splitlines()
		self.assertEqual(
			calls,
			[
				f"api --paginate --slurp repos/owner/repo/actions/workflows/ci.yml/runs?head_sha={SHA}&per_page=100",
				f"api --paginate --slurp repos/owner/repo/commits/{SHA}/check-runs?check_name=lint&filter=all&per_page=100",
				f"api --paginate --slurp repos/owner/repo/commits/{SHA}/check-runs?filter=all&per_page=100",
			],
		)
		self.assertNotIn(TOKEN_SENTINEL, out)

	def test_failed_job_names_are_sanitized(self) -> None:
		self._case(
			"odd_job",
			checks=[_check(conclusion="failure")],
			extra={
				"all_checks.json": _pages(
					"check_runs", [_check(conclusion="failure"), _check(run_id=2, conclusion="failure", name="bad name;$(id)")]
				)
			},
		)
		out = self._assert_gate("odd_job", 1, r"failed_jobs=bad_name___id_( |$)")
		self.assertNotIn("$(id)", out)

	# Issue #11602: keep waiting, up to a separate limit, while a ci.yml run
	# for the SHA is still queued or in progress.

	def test_active_ci_run_extends_wait_until_lint_passes(self) -> None:
		empty = _pages("check_runs", [])
		self._case(
			"active_pass",
			runs=[ACTIVE_RUN],
			extra={"checks.0.json": empty, "checks.1.json": empty},
		)
		self._assert_gate(
			"active_pass",
			0,
			r"outcome=waiting reason=missing .*ci_runs=1 ci_runs_active=1 ci_run_id=555 "
			r"ci_run_status=in_progress ci_run_conclusion=none wait_limit_secs=10.*outcome=pass reason=success",
			RELEASE_CI_GATE_WAIT_SECS="1",
			RELEASE_CI_GATE_RUN_WAIT_SECS="10",
			RELEASE_CI_GATE_POLL_SECS="1",
		)
		self.assertGreaterEqual(self._check_reads("active_pass"), 3)

	def test_active_ci_run_times_out_at_run_wait_limit(self) -> None:
		self._case("active_timeout", runs=[ACTIVE_RUN], checks=[])
		self._assert_gate(
			"active_timeout",
			1,
			r"outcome=fail reason=wait_timeout .*last_state=missing ci_runs=1 ci_runs_active=1 .*wait_limit_secs=4( |$)",
			RELEASE_CI_GATE_WAIT_SECS="1",
			# 4, not 3: elapsed time is whole seconds (`date +%s`), so a 3 s
			# limit could time out on the 3rd read on a slow runner.
			RELEASE_CI_GATE_RUN_WAIT_SECS="4",
		)
		self.assertGreaterEqual(self._check_reads("active_timeout"), 3)

	def test_no_ci_run_keeps_base_wait(self) -> None:
		self._case("no_run", runs=[], checks=[])
		self._assert_gate(
			"no_run",
			1,
			r"outcome=fail reason=wait_timeout .*last_state=missing ci_runs=0 ci_runs_active=0 ci_run_id=none "
			r"ci_run_status=none ci_run_conclusion=none wait_limit_secs=1( |$)",
			RELEASE_CI_GATE_WAIT_SECS="1",
			RELEASE_CI_GATE_RUN_WAIT_SECS="30",
		)
		self.assertLessEqual(self._check_reads("no_run"), 3)

	def test_completed_ci_run_without_lint_keeps_base_wait(self) -> None:
		done = dict(CI_RUN, id=556, status="completed", conclusion="cancelled")
		self._case("done_run", runs=[done], checks=[])
		self._assert_gate(
			"done_run",
			1,
			r"outcome=fail reason=wait_timeout .*ci_runs=1 ci_runs_active=0 ci_run_id=556 ci_run_status=completed "
			r"ci_run_conclusion=cancelled wait_limit_secs=1( |$)",
			RELEASE_CI_GATE_WAIT_SECS="1",
			RELEASE_CI_GATE_RUN_WAIT_SECS="30",
		)
		self.assertLessEqual(self._check_reads("done_run"), 3)

	def test_pending_lint_with_active_run_extends_wait(self) -> None:
		queued = _pages("check_runs", [_check(status="queued", conclusion=None)])
		self._case(
			"active_pending",
			runs=[ACTIVE_RUN],
			extra={"checks.0.json": queued, "checks.1.json": queued},
		)
		self._assert_gate(
			"active_pending",
			0,
			r"outcome=waiting reason=pending .*ci_runs_active=1 .*wait_limit_secs=10.*outcome=pass reason=success",
			RELEASE_CI_GATE_WAIT_SECS="1",
			RELEASE_CI_GATE_RUN_WAIT_SECS="10",
		)

	def test_wait_zero_disables_run_wait(self) -> None:
		self._case("zero_wait", runs=[ACTIVE_RUN], checks=[])
		self._assert_gate(
			"zero_wait",
			1,
			r"outcome=fail reason=wait_timeout .*ci_runs_active=1 .*wait_limit_secs=0( |$)",
			RELEASE_CI_GATE_WAIT_SECS="0",
			RELEASE_CI_GATE_RUN_WAIT_SECS="60",
		)
		self.assertEqual(self._check_reads("zero_wait"), 1)

	def test_run_wait_never_shortens_base_wait(self) -> None:
		self._case("short_run_wait", runs=[ACTIVE_RUN], checks=[])
		self._assert_gate(
			"short_run_wait",
			1,
			r"outcome=fail reason=wait_timeout .*wait_limit_secs=2( |$)",
			RELEASE_CI_GATE_WAIT_SECS="2",
			RELEASE_CI_GATE_RUN_WAIT_SECS="1",
		)

	def test_run_status_is_sanitized_and_unknown_status_is_not_active(self) -> None:
		odd = dict(CI_RUN, id=557, status="bad;$(id)", conclusion=None)
		self._case("odd_run", runs=[odd], checks=[])
		out = self._assert_gate(
			"odd_run",
			1,
			r"outcome=fail reason=wait_timeout .*ci_runs=1 ci_runs_active=0 ci_run_id=557 "
			r"ci_run_status=bad___id_ .*wait_limit_secs=1( |$)",
			RELEASE_CI_GATE_WAIT_SECS="1",
			RELEASE_CI_GATE_RUN_WAIT_SECS="30",
		)
		self.assertNotIn("$(id)", out)

	def test_newest_ci_run_is_described_and_any_active_run_counts(self) -> None:
		runs = [
			dict(CI_RUN, id=7, status="queued", conclusion=None),
			dict(CI_RUN, id=9, status="completed", conclusion="cancelled"),
			dict(CI_RUN, id=11, head_sha=OTHER_SHA, status="in_progress", conclusion=None),
			dict(CI_RUN, id=12, path=".github/workflows/lint.yml", status="in_progress", conclusion=None),
		]
		self._case("two_ci_runs", runs=runs, checks=[])
		self._assert_gate(
			"two_ci_runs",
			1,
			r"outcome=fail reason=wait_timeout .*ci_runs=2 ci_runs_active=1 ci_run_id=9 ci_run_status=completed "
			r"ci_run_conclusion=cancelled wait_limit_secs=3( |$)",
			RELEASE_CI_GATE_WAIT_SECS="1",
			RELEASE_CI_GATE_RUN_WAIT_SECS="3",
		)

	def test_invalid_run_wait_falls_back_with_warning(self) -> None:
		for value in ("abc", "99999"):
			with self.subTest(value=value):
				case = f"bad_run_wait_{value}"
				self._case(case, runs=[ACTIVE_RUN], checks=[])
				self._assert_gate(
					case,
					1,
					r"::warning::RELEASE_CI_GATE RELEASE_CI_GATE_RUN_WAIT_SECS.*wait_limit_secs=1( |$)",
					RELEASE_CI_GATE_WAIT_SECS="1",
					RELEASE_CI_GATE_RUN_WAIT_SECS=value,
				)


	# Issue #11519: a CI run cancelled by a newer push is reported as ci_cancelled.

	def _cancelled_legs_case(self, case, extra=None, legs=None):
		all_checks = [_check(conclusion="failure")] + (
			legs
			if legs is not None
			else [
				_check(run_id=2, conclusion="cancelled", name="tests"),
				_check(run_id=3, conclusion="cancelled", name="shellcheck"),
				_check(run_id=4, conclusion="success", name="unit"),
			]
		)
		body = dict(extra or {})
		body["all_checks.json"] = _pages("check_runs", all_checks)
		self._case(case, checks=[_check(conclusion="failure")], extra=body)

	def _compare_calls(self, case):
		calls = (self.fx / case / "calls.log").read_text(encoding="utf-8").splitlines()
		return [c for c in calls if "/compare/" in c]

	def test_failure_aggregate_with_only_cancelled_legs_is_ci_cancelled(self) -> None:
		self._cancelled_legs_case("cancelled_legs", extra={"compare.txt": "ahead\n"})
		out = self._assert_gate(
			"cancelled_legs",
			1,
			rf"::error::RELEASE_CI_GATE repo=owner/repo sha={SHA} outcome=fail reason=ci_cancelled "
			r"check_run_id=1 status=completed conclusion=failure waited_secs=\d+ "
			r"failed_jobs=shellcheck,tests superseded=true( |$)",
		)
		self.assertNotIn("conclusion_failure", out)
		self.assertEqual(
			self._compare_calls("cancelled_legs"),
			[f"api repos/owner/repo/compare/{SHA}...stable?per_page=1 --jq .status"],
		)

	def test_ci_cancelled_is_superseded_only_when_stable_is_ahead(self) -> None:
		variants = {
			"cmp_identical": {"compare.txt": "identical\n"},
			"cmp_behind": {"compare.txt": "behind\n"},
			"cmp_diverged": {"compare.txt": "diverged\n"},
			"cmp_junk": {"compare.txt": "ahead; rm -rf /\n"},
			"cmp_empty": {"compare.txt": ""},
			"cmp_missing": {},
		}
		for case, extra in variants.items():
			with self.subTest(case=case):
				self._cancelled_legs_case(case, extra=extra)
				out = self._assert_gate(
					case, 1, r"outcome=fail reason=ci_cancelled .*failed_jobs=shellcheck,tests superseded=false( |$)"
				)
				self.assertNotIn("superseded=true", out)
				self.assertNotIn("rm -rf", out)

	def test_cancelled_aggregate_is_ci_cancelled_and_superseded(self) -> None:
		self._case("agg_cancelled", checks=[_check(conclusion="cancelled")], extra={"compare.txt": "ahead"})
		self._assert_gate(
			"agg_cancelled",
			1,
			r"outcome=fail reason=ci_cancelled check_run_id=1 status=completed conclusion=cancelled "
			r"waited_secs=\d+ failed_jobs=none superseded=true( |$)",
		)

	def test_cancelled_aggregate_with_a_real_failed_leg_keeps_conclusion_cancelled(self) -> None:
		for conclusion in ("failure", "timed_out"):
			with self.subTest(conclusion=conclusion):
				case = f"agg_cancelled_red_{conclusion}"
				all_checks = [
					_check(conclusion="cancelled"),
					_check(run_id=2, conclusion="cancelled", name="tests"),
					_check(run_id=3, conclusion=conclusion, name="shellcheck"),
				]
				self._case(
					case,
					checks=[_check(conclusion="cancelled")],
					extra={"all_checks.json": _pages("check_runs", all_checks), "compare.txt": "ahead"},
				)
				out = self._assert_gate(
					case,
					1,
					r"outcome=fail reason=conclusion_cancelled .*conclusion=cancelled .*failed_jobs=shellcheck,tests( |$)",
				)
				self.assertNotIn("superseded=", out)
				self.assertNotIn("ci_cancelled", out)
				self.assertEqual(self._compare_calls(case), [])

	def test_real_failed_leg_keeps_conclusion_failure(self) -> None:
		legs = [
			_check(run_id=2, conclusion="cancelled", name="tests"),
			_check(run_id=3, conclusion="failure", name="shellcheck"),
		]
		self._cancelled_legs_case("mixed_legs", extra={"compare.txt": "ahead"}, legs=legs)
		out = self._assert_gate(
			"mixed_legs", 1, r"outcome=fail reason=conclusion_failure .*failed_jobs=shellcheck,tests( |$)"
		)
		self.assertNotIn("superseded=", out)
		self.assertNotIn("ci_cancelled", out)
		self.assertEqual(self._compare_calls("mixed_legs"), [])

	def test_unavailable_failed_jobs_keeps_conclusion_failure(self) -> None:
		self._case(
			"fail_unavailable",
			checks=[_check(conclusion="failure")],
			extra={"fail_all_checks": "", "compare.txt": "ahead"},
		)
		out = self._assert_gate(
			"fail_unavailable", 1, r"outcome=fail reason=conclusion_failure .*failed_jobs=unavailable( |$)"
		)
		self.assertNotIn("superseded=", out)
		self.assertEqual(self._compare_calls("fail_unavailable"), [])

	def test_cancelled_only_counts_legs_beyond_the_name_cap(self) -> None:
		legs = [_check(run_id=100 + i, conclusion="cancelled", name=f"job{i:02d}") for i in range(25)]
		self._cancelled_legs_case("cap_cancelled", extra={"compare.txt": "ahead"}, legs=legs)
		self._assert_gate(
			"cap_cancelled", 1, r"reason=ci_cancelled .*failed_jobs_truncated=5 superseded=true( |$)"
		)
		# One real failure past the 20 shown names still keeps conclusion_failure.
		legs_bad = legs + [_check(run_id=200, conclusion="failure", name="job99")]
		self._cancelled_legs_case("cap_mixed", extra={"compare.txt": "ahead"}, legs=legs_bad)
		out = self._assert_gate("cap_mixed", 1, r"reason=conclusion_failure .*failed_jobs_truncated=6( |$)")
		self.assertNotIn("superseded=", out)

	def test_pass_and_conclusion_failure_paths_make_no_compare_call(self) -> None:
		variants = {
			"nocmp_success": ({}, 0),
			"nocmp_failure": ({"checks": [_check(conclusion="failure")]}, 1),
			"nocmp_timed_out": ({"checks": [_check(conclusion="timed_out")]}, 1),
		}
		for case, (spec, want_rc) in variants.items():
			with self.subTest(case=case):
				self._case(case, checks=spec.get("checks"), extra={"compare.txt": "ahead"})
				rc, out = self._run(case)
				self.assertEqual(rc, want_rc, out)
				self.assertNotIn("superseded=", out)
				self.assertEqual(self._compare_calls(case), [])


if __name__ == "__main__":
	unittest.main()
