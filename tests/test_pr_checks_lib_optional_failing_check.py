#!/usr/bin/env python3
"""Review auto-merge withholds a head with a failed optional check (issue #11281).

shubhodeep1/tele-funtoken-msg-scoring PR #6627: the base had no branch
protection, so the required set was the built-in default, `ruff-exception-gate`
(not in that set) had failed on the head, and `_pr_wait_for_required_checks`
logged `outcome=ok`. `gh pr merge --auto` then merged at once and the red check
landed on main.

These tests pin the opt-in fix in scripts/pr_checks_lib.sh:

* with `PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER=true` on the call and the
  required set from the built-in default, a check name whose newest run on the
  head completed with failure / timed_out / cancelled / action_required gives
  `outcome=blocked reason=failing_check check=<name>` and rc 1;
* success / neutral / skipped runs, a superseded failure, the caller's own run
  and `review / ` check-runs give `ok`;
* a protected base, an operator-set required set, and callers that do not opt
  in keep today's result;
* no extra API call, and `_pr_required_check_names_for_base` prints what it
  printed before.

`sleep`, `gh_retry` and `_safe_gh_jq` are stubbed; no network.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LIB = REPO_ROOT / "scripts" / "pr_checks_lib.sh"
ENABLE_AUTO_MERGE = REPO_ROOT / "scripts" / "review_enable_auto_merge.sh"
HEAD = "a" * 40
OTHER_RUN_URL = "https://github.com/owner/repo/actions/runs/999/job/1"
SELF_RUN_URL = "https://github.com/owner/repo/actions/runs/4242/job/7"
OTHER_WORKFLOW_RUN_URL = "https://github.com/owner/repo/actions/runs/1000/job/2"
PROTECTION = json.dumps({"required_status_checks": {"contexts": ["CI"]}})


def _run(rid: int, name: str, status: str, conclusion: str | None, *, url: str = OTHER_RUN_URL,
		started_at: str = "2026-12-14T09:00:00Z") -> dict:
	return {"id": rid, "name": name, "status": status, "conclusion": conclusion,
		"details_url": url, "started_at": started_at, "head_sha": HEAD}


def _listing(*runs: dict) -> str:
	"""--paginate --slurp shape."""
	return json.dumps([{"check_runs": list(runs)}])


GREEN_REQUIRED = (
	_run(1, "CI", "completed", "success"),
	_run(2, "lint", "completed", "success"),
)
TFMS_RED = _listing(*GREEN_REQUIRED, _run(3, "ruff-exception-gate", "completed", "failure"))


def _require_jq() -> None:
	if shutil.which("jq") is None:
		raise unittest.SkipTest("jq binary not available in test environment")


def _wait(check_runs: str, *, opt_in: bool = True, protection: str = "",
		env: dict[str, str] | None = None, workflow_runs: str = '{"workflow_runs":[]}',
		single_runs: dict[int, dict] | None = None) -> tuple[int, str, str, list[str]]:
	"""One zero-minute wait; returns (rc, outcome, output, call log)."""
	_require_jq()
	tmp = Path(tempfile.mkdtemp(prefix="pr_optional_failing_"))
	(tmp / "check_runs.json").write_text(check_runs, encoding="utf-8")
	(tmp / "workflow_runs.json").write_text(workflow_runs, encoding="utf-8")
	for run_id, run_json in (single_runs or {}).items():
		(tmp / f"run_{run_id}.json").write_text(json.dumps(run_json), encoding="utf-8")
	call_log = tmp / "calls.log"
	prefix = "PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER=true " if opt_in else ""
	script = f"""
set -uo pipefail
gh_retry() {{ "$@"; }}
_fixture() {{
  case "$*" in
    *"/protection"*) [ -n "${{PROTECTION_JSON}}" ] || return 1; printf '%s' "${{PROTECTION_JSON}}" ;;
    *"/check-runs"*) cat "${{SEQ_DIR}}/check_runs.json" ;;
    *"/actions/runs?head_sha="*) cat "${{SEQ_DIR}}/workflow_runs.json" ;;
    *"/actions/runs/"*) cat "${{SEQ_DIR}}/run_${{*##*/}}.json" 2>/dev/null || return 1 ;;
    *"/statuses"*) printf '%s' '[]' ;;
    user) printf '%s' '{{"login":"workflow-bot"}}' ;;
    *) printf '%s' '{{}}' ;;
  esac
}}
_safe_gh_jq() {{ printf 'SAFE %s\\n' "$*" >> "${{CALL_LOG}}"; _fixture "$@"; }}
source {shlex.quote(str(LIB))}
sleep() {{ printf 'SLEEP %s\\n' "$1" >> "${{CALL_LOG}}"; }}
{prefix}_pr_wait_for_required_checks 7 {HEAD} main 0; rc=$?
printf 'WAIT rc=%s outcome=%s\\n' "${{rc}}" "${{PR_CHECKS_WAIT_OUTCOME}}"
printf 'OPTIN_AFTER=%s\\n' "${{PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER:-unset}}"
"""
	full_env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"PYTHONDONTWRITEBYTECODE": "1",
		"PR_CHECKS_REPOSITORY": "owner/repo",
		"GITHUB_RUN_ID": "4242",
		"SEQ_DIR": str(tmp),
		"CALL_LOG": str(call_log),
		"PROTECTION_JSON": protection,
	}
	full_env.update(env or {})
	try:
		res = subprocess.run(["bash", "-c", script], env=full_env, capture_output=True, text=True, timeout=120, check=False)
		calls = call_log.read_text(encoding="utf-8").splitlines() if call_log.exists() else []
	finally:
		shutil.rmtree(tmp, ignore_errors=True)
	assert res.returncode == 0, res.stderr
	rc, outcome = -1, ""
	for line in res.stdout.splitlines():
		if line.startswith("WAIT "):
			fields = dict(part.split("=", 1) for part in line[5:].split())
			rc, outcome = int(fields["rc"]), fields["outcome"]
	return rc, outcome, res.stdout + res.stderr, calls


def _checks_line(out: str) -> str:
	lines = [ln for ln in out.splitlines() if ln.startswith("AUTOFIX_AUTO_MERGE_CHECKS ")]
	assert len(lines) == 1, out
	return lines[0]


def _ci_run(run_id: int, conclusion: str, **changes: object) -> dict:
	return {"id": run_id, "name": "CI [pr:7] [delta]", "event": "workflow_dispatch", "status": "completed",
		"conclusion": conclusion, "head_sha": HEAD, "created_at": "2026-12-25T11:01:00Z",
		"updated_at": "2026-12-25T11:03:00Z", **changes}


class UnlistedCancelledCiRun(unittest.TestCase):
	"""PRs #11998 / #12007: the runs listing omits a cancelled CI run whose
	failed `lint` is still on the head, next to a newer green CI run."""

	ENV = {"AUTO_MERGE_REQUIRED_CI_CHECK": "lint"}
	CHECKS = _listing(
		_run(10, "lint", "completed", "failure", url="https://github.com/owner/repo/actions/runs/555/job/10"),
		_run(11, "tests", "completed", "cancelled", url="https://github.com/owner/repo/actions/runs/555/job/11"),
		_run(20, "lint", "completed", "success", url="https://github.com/owner/repo/actions/runs/556/job/20"),
		_run(21, "tests", "completed", "success", url="https://github.com/owner/repo/actions/runs/556/job/21"),
	)
	LISTED = json.dumps({"workflow_runs": [_ci_run(556, "success")]})

	def _case(self, old_run: dict | None, **kwargs: object) -> tuple[int, str, str, list[str]]:
		args = {"env": self.ENV, "workflow_runs": self.LISTED,
			"single_runs": {555: old_run} if old_run else {}, **kwargs}
		return _wait(self.CHECKS, **args)

	def test_unlisted_cancelled_run_is_superseded_by_the_green_run(self) -> None:
		rc, outcome, out, calls = self._case(_ci_run(555, "cancelled"))
		self.assertEqual((rc, outcome), (0, "ok"), out)
		self.assertIn(f"AUTOFIX_CI_RUN_ADOPTED head_sha={HEAD} run=555 reason=cancelled_unlisted", out)
		self.assertEqual(len([c for c in calls if c.endswith("/actions/runs/555")]), 1, calls)

	def test_other_unlisted_runs_keep_blocking(self) -> None:
		for label, old_run in {
			"unreadable": None,
			"really failed": _ci_run(555, "failure"),
			"other workflow": _ci_run(555, "cancelled", name="PR checks", event="pull_request"),
			"other head": _ci_run(555, "cancelled", head_sha="b" * 40),
			"other run": _ci_run(777, "cancelled"),
			"still running": _ci_run(555, "cancelled", status="in_progress"),
		}.items():
			with self.subTest(label):
				rc, outcome, out, _ = self._case(old_run)
				self.assertEqual((rc, outcome), (1, "failed"), out)
				self.assertNotIn("AUTOFIX_CI_RUN_ADOPTED", out)

	def test_newer_cancelled_run_does_not_pass_the_head(self) -> None:
		checks = _listing(
			_run(20, "lint", "completed", "success", url="https://github.com/owner/repo/actions/runs/556/job/20"),
			_run(30, "lint", "completed", "failure", url="https://github.com/owner/repo/actions/runs/557/job/30"),
		)
		rc, outcome, out, _ = _wait(checks, env=self.ENV, workflow_runs=self.LISTED,
			single_runs={557: _ci_run(557, "cancelled")})
		self.assertEqual((rc, outcome), (1, "failed"), out)

	def test_listed_run_needs_no_extra_read(self) -> None:
		listed = json.dumps({"workflow_runs": [_ci_run(556, "success"), _ci_run(555, "cancelled")]})
		rc, outcome, out, calls = self._case(None, workflow_runs=listed)
		self.assertEqual((rc, outcome), (0, "ok"), out)
		self.assertFalse([c for c in calls if "/actions/runs/" in c], calls)


class OptedInDefaultSource(unittest.TestCase):
	def test_failed_check_outside_the_required_set_blocks(self) -> None:
		rc, outcome, out, _ = _wait(TFMS_RED)
		self.assertEqual((rc, outcome), (1, "blocked"), out)
		line = _checks_line(out)
		self.assertIn("outcome=blocked", line)
		self.assertIn("pending=0 reason=failing_check check=ruff-exception-gate ci_check=", line)
		self.assertRegex(line, r" ci_state=\S+$")

	def test_all_green_head_is_ok(self) -> None:
		rc, outcome, out, _ = _wait(_listing(*GREEN_REQUIRED, _run(3, "ruff-exception-gate", "completed", "success")))
		self.assertEqual((rc, outcome), (0, "ok"), out)
		self.assertNotIn("reason=failing_check", out)

	def test_skipped_and_neutral_runs_are_ok(self) -> None:
		rc, outcome, out, _ = _wait(_listing(
			*GREEN_REQUIRED,
			_run(3, "optional-skip", "completed", "skipped"),
			_run(4, "optional-neutral", "completed", "neutral"),
		))
		self.assertEqual((rc, outcome), (0, "ok"), out)

	def test_other_blocking_conclusions_block(self) -> None:
		for conclusion in ("timed_out", "cancelled", "action_required"):
			with self.subTest(conclusion=conclusion):
				rc, outcome, out, _ = _wait(_listing(*GREEN_REQUIRED, _run(3, "codeql", "completed", conclusion)))
				self.assertEqual((rc, outcome), (1, "blocked"), out)
				self.assertIn("reason=failing_check check=codeql ", _checks_line(out))

	def test_newer_success_of_the_same_name_supersedes_a_failure(self) -> None:
		rc, outcome, out, _ = _wait(_listing(
			*GREEN_REQUIRED,
			_run(3, "ruff-exception-gate", "completed", "failure"),
			_run(9, "ruff-exception-gate", "completed", "success", started_at="2026-12-14T09:30:00Z"),
		))
		self.assertEqual((rc, outcome), (0, "ok"), out)

	def test_newer_success_from_another_workflow_does_not_hide_a_failure(self) -> None:
		# A check-run carries no workflow identity; a same-name success of
		# another Actions run must not supersede the failure (blocking contract).
		rc, outcome, out, _ = _wait(_listing(
			*GREEN_REQUIRED,
			_run(3, "ruff-exception-gate", "completed", "failure"),
			_run(9, "ruff-exception-gate", "completed", "success", url=OTHER_WORKFLOW_RUN_URL,
				started_at="2026-12-14T09:30:00Z"),
		))
		self.assertEqual((rc, outcome), (1, "blocked"), out)
		self.assertIn(" check=ruff-exception-gate ", _checks_line(out))

	def test_cancelled_run_superseded_by_a_newer_run_of_another_workflow_is_ok(self) -> None:
		rc, outcome, out, _ = _wait(_listing(
			*GREEN_REQUIRED,
			_run(3, "ruff-exception-gate", "completed", "cancelled"),
			_run(9, "ruff-exception-gate", "completed", "success", url=OTHER_WORKFLOW_RUN_URL,
				started_at="2026-12-14T09:30:00Z"),
		))
		self.assertEqual((rc, outcome), (0, "ok"), out)

	def test_newer_success_in_a_later_bound_ci_run_supersedes_a_failure(self) -> None:
		# #9839 shape: CI run 999 failed `tests (1)`, CI run 1000 on the same
		# head passed it; both are bound CI runs, so the failure is superseded.
		run_1000 = "https://github.com/owner/repo/actions/runs/1000/job/3"
		rc, outcome, out, _ = _wait(_listing(
			_run(1, "CI", "completed", "success", url=run_1000),
			_run(2, "lint", "completed", "success", url=run_1000, started_at="2026-12-14T09:30:00Z"),
			_run(3, "tests (1)", "completed", "failure"),
			_run(9, "tests (1)", "completed", "success", url=run_1000, started_at="2026-12-14T09:30:00Z"),
		), env={"AUTO_MERGE_REQUIRED_CI_CHECK": "lint"}, workflow_runs=json.dumps({"workflow_runs": [
			{"name": "CI", "status": "completed", "conclusion": "failure", "id": 999},
			{"name": "CI", "status": "completed", "conclusion": "success", "id": 1000},
		]}))
		self.assertEqual((rc, outcome), (0, "ok"), out)

	def test_running_rerun_does_not_hide_a_failure(self) -> None:
		# The pending re-run keeps the wait from returning ok (and the scan
		# never lets a running run supersede the older failure either).
		rc, outcome, out, _ = _wait(_listing(
			*GREEN_REQUIRED,
			_run(3, "ruff-exception-gate", "completed", "failure"),
			_run(9, "ruff-exception-gate", "in_progress", None, started_at="2026-12-14T09:30:00Z"),
		))
		self.assertEqual(rc, 1, out)
		self.assertNotEqual(outcome, "ok", out)

	def test_newer_failure_of_the_same_name_still_blocks(self) -> None:
		rc, outcome, out, _ = _wait(_listing(
			*GREEN_REQUIRED,
			_run(3, "ruff-exception-gate", "completed", "success"),
			_run(9, "ruff-exception-gate", "completed", "failure", started_at="2026-12-14T09:30:00Z"),
		))
		self.assertEqual((rc, outcome), (1, "blocked"), out)

	def test_the_callers_own_run_is_ignored(self) -> None:
		rc, outcome, out, _ = _wait(_listing(
			*GREEN_REQUIRED,
			_run(3, "review / enable-auto-merge", "completed", "failure", url=SELF_RUN_URL),
			_run(4, "self-step", "completed", "cancelled", url=SELF_RUN_URL),
		))
		self.assertEqual((rc, outcome), (0, "ok"), out)

	def test_review_check_runs_from_another_run_are_ignored(self) -> None:
		rc, outcome, out, _ = _wait(_listing(*GREEN_REQUIRED, _run(3, "review / codex-agent", "completed", "failure")))
		self.assertEqual((rc, outcome), (0, "ok"), out)

	def test_a_failed_copilot_review_does_not_withhold_the_merge(self) -> None:
		copilot = _run(3, "copilot-pull-request-reviewer", "completed", "failure")
		rc, outcome, out, _ = _wait(_listing(*GREEN_REQUIRED, copilot))
		self.assertEqual((rc, outcome), (0, "ok"), out)
		# Only that exact name, and it hides no other failed check.
		for name in ("ruff-exception-gate", "copilot-pull-request-reviewer-tests"):
			with self.subTest(name):
				rc, outcome, out, _ = _wait(_listing(*GREEN_REQUIRED, copilot, _run(4, name, "completed", "failure")))
				self.assertEqual((rc, outcome), (1, "blocked"), out)
				self.assertIn(f" check={name} ", _checks_line(out))
				self.assertIn("(+0 more)", out)

	def test_unsafe_check_name_is_logged_cleaned_as_one_token(self) -> None:
		rc, outcome, out, _ = _wait(_listing(*GREEN_REQUIRED, _run(3, "bad name\n::error::x", "completed", "failure")))
		self.assertEqual((rc, outcome), (1, "blocked"), out)
		line = _checks_line(out)
		self.assertIn(" check=bad_name___error__x ci_check=", line)
		self.assertNotIn("::error::x", out)

	def test_first_name_in_sort_order_is_reported(self) -> None:
		rc, outcome, out, _ = _wait(_listing(
			*GREEN_REQUIRED,
			_run(3, "zeta", "completed", "failure"),
			_run(4, "alpha", "completed", "timed_out"),
		))
		self.assertEqual((rc, outcome), (1, "blocked"), out)
		self.assertIn(" check=alpha ", _checks_line(out))
		self.assertIn("'alpha' (+1 more)", out)

	def test_the_opt_in_does_not_leak_past_the_call(self) -> None:
		_, _, out, _ = _wait(TFMS_RED)
		self.assertIn("OPTIN_AFTER=unset", out)


class UnchangedOutsideTheOptIn(unittest.TestCase):
	def test_protected_base_keeps_todays_result(self) -> None:
		rc, outcome, out, _ = _wait(TFMS_RED, protection=PROTECTION)
		self.assertEqual((rc, outcome), (0, "ok"), out)

	def test_operator_required_set_keeps_todays_result(self) -> None:
		rc, outcome, out, _ = _wait(TFMS_RED, env={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI"})
		self.assertEqual((rc, outcome), (0, "ok"), out)

	def test_explicit_allow_all_keeps_todays_result(self) -> None:
		rc, outcome, out, _ = _wait(TFMS_RED, env={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": ""})
		self.assertEqual((rc, outcome), (0, "allow_all"), out)

	def test_caller_without_the_opt_in_keeps_todays_result(self) -> None:
		rc, outcome, out, _ = _wait(TFMS_RED, opt_in=False)
		self.assertEqual((rc, outcome), (0, "ok"), out)
		self.assertNotIn("reason=failing_check", out)

	def test_required_failure_still_reports_failed(self) -> None:
		rc, outcome, out, _ = _wait(_listing(
			_run(1, "CI", "completed", "failure"),
			_run(2, "lint", "completed", "success"),
			_run(3, "ruff-exception-gate", "completed", "failure"),
		))
		self.assertEqual((rc, outcome), (1, "failed"), out)

	def test_opt_in_makes_no_extra_api_call(self) -> None:
		_, _, _, opted = _wait(TFMS_RED)
		_, _, _, plain = _wait(TFMS_RED, opt_in=False)
		self.assertEqual(opted, plain)
		self.assertEqual(len([c for c in opted if "/check-runs" in c]), 1, opted)
		self.assertEqual(len([c for c in opted if "/protection" in c]), 1, opted)


class ResolverOutputUnchanged(unittest.TestCase):
	def _resolve(self, fn: str, *, protection: str = "", env: dict[str, str] | None = None) -> str:
		_require_jq()
		script = f"""
gh_retry() {{ "$@"; }}
_safe_gh_jq() {{ case "$*" in *"/protection"*) [ -n "${{PROTECTION_JSON}}" ] || return 1; printf '%s' "${{PROTECTION_JSON}}" ;; *) return 1 ;; esac; }}
source {shlex.quote(str(LIB))}
{fn} main
"""
		full_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PR_CHECKS_REPOSITORY": "owner/repo",
			"PROTECTION_JSON": protection}
		full_env.update(env or {})
		res = subprocess.run(["bash", "-c", script], env=full_env, capture_output=True, text=True, timeout=60, check=False)
		self.assertEqual(res.returncode, 0, res.stderr)
		return res.stdout

	def test_names_for_base_prints_the_csv_only(self) -> None:
		default = self._resolve('printf "%s" "${ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT}"; echo; :')
		cases = (
			({"protection": PROTECTION}, "CI\n"),
			({"env": {"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI, lint"}}, "CI, lint\n"),
			({"env": {"ORCH_FINAL_MERGE_REQUIRED_CHECKS": ""}}, "\n"),
			({}, default.splitlines()[0] + "\n"),
		)
		for kwargs, expected in cases:
			with self.subTest(**{k: str(v) for k, v in kwargs.items()}):
				self.assertEqual(self._resolve("_pr_required_check_names_for_base", **kwargs), expected)

	def test_source_is_reported(self) -> None:
		fn = "_pr_required_check_names_and_source_for_base"
		self.assertEqual(self._resolve(fn, protection=PROTECTION), "protection\tCI\n")
		self.assertEqual(self._resolve(fn, env={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": ""}), "env\t\n")
		self.assertTrue(self._resolve(fn).startswith("default\t"))


class CallerOptsIn(unittest.TestCase):
	def test_review_enable_auto_merge_opts_in_on_its_wait(self) -> None:
		text = ENABLE_AUTO_MERGE.read_text(encoding="utf-8")
		self.assertIn(
			'&& ! PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER=true _pr_wait_for_required_checks "${PR_NUMBER}" "${INITIAL_HEAD_SHA}" "${_orch_pr_base_ref}"; then',
			text,
		)
		# The post-wait inline merge's Step 4 wait binds the merged head, so it
		# opts in too.
		self.assertIn(
			'&& PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER=true _pr_base_sync_inline_merge "${GITHUB_REPOSITORY}" "${PR_NUMBER}" "${INITIAL_HEAD_SHA}"',
			text,
		)
		self.assertEqual(text.count("PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER=true"), 4)  # 2 comments + 2 calls
		self.assertIn("reason=required_checks_${PR_CHECKS_WAIT_OUTCOME:-unknown}", text)

	def test_no_other_script_opts_in(self) -> None:
		for path in (REPO_ROOT / "scripts").iterdir():
			if path.is_file() and path.name not in ("review_enable_auto_merge.sh", "review_merge_train.sh", "pr_checks_lib.sh"):
				with self.subTest(path=path.name):
					self.assertNotIn("PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER=true", path.read_text(encoding="utf-8", errors="replace"))
		# Issue #11511: the dynamic assignment form is pinned too; only the
		# merge-train tick opts in that way, for open-guard retry markers.
		for path in (REPO_ROOT / "scripts").iterdir():
			if path.is_file() and path.name != "review_merge_train.sh":
				with self.subTest(path=path.name, form="dynamic"):
					self.assertNotIn('PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER="$', path.read_text(encoding="utf-8", errors="replace"))
		train = (REPO_ROOT / "scripts" / "review_merge_train.sh").read_text(encoding="utf-8")
		self.assertEqual(train.count('PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER="$'), 1)
		self.assertIn('PR_CHECKS_OPTIONAL_FAILURE_GATE_CALLER="${resume_og_retry}" PR_CHECKS_REPOSITORY="${MT_REPO}"', train)


if __name__ == "__main__":
	unittest.main()
