#!/usr/bin/env python3
"""Tests for the shared PR check-runs merge gate (scripts/pr_checks_lib.sh).

scripts/pr_checks_lib.sh hosts `_pr_checks_completed` and
`_pr_required_check_names_for_base`, the single gate shared by
scripts/orchestrate_poll_process.sh (the orchestrator's merge gates) and
scripts/review_rb_judge.sh (the review-blocked judge's merge_with_followup
gate). Before this library, the two gates carried independent copies and
drifted: the orchestrator filtered to required checks while the rb_judge
blocked on ANY failing check-run. That asymmetry deadlocked the
review-blocked-judge merge whenever a non-required / environmental check
(e.g. CodeQL when code scanning is disabled at the repo level) was
permanently red — the judge approved, the stricter gate refused, the issue
stayed ai:review-blocked, and stall recovery re-fired forever.

These tests pin the required-checks behaviour (the deadlock fix), the
self-run exclusion in BOTH filter branches, the reason side-channel, and the
drift guard that keeps the library default identical to the orchestrator's
ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
LIB = REPO_ROOT / "scripts" / "pr_checks_lib.sh"
POLLER = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"


def _page(check_runs: list[dict]) -> str:
	"""Production --paginate --slurp shape: an array of page objects."""
	return json.dumps([{"check_runs": check_runs}])


def _run(
	body: str,
	*,
	runs_json: str = "{}",
	prot_json: str = "",
	pr_json: str = "{}",
	jq_fail_uri_encode: bool = False,
	env: dict[str, str] | None = None,
	statuses_json: str = "{}",
	statuses_fail: bool = False,
	calls_log: str = "",
	user_json: str = "{}",
):
	if shutil.which("jq") is None:
		raise unittest.SkipTest("jq binary not available in test environment")
	# Stub gh_retry/_safe_gh_jq so the gate reads fixtures instead of hitting
	# the network. The router keys off the API path the helper requests.
	jq_wrapper = ""
	if jq_fail_uri_encode:
		jq_wrapper = """
jq() {
  if [ "$#" -ge 2 ] && [ "$1" = "-sRr" ] && [ "$2" = "@uri" ]; then
    return 127
  fi
  command jq "$@"
}
"""
	preamble = f"""
set -uo pipefail
{jq_wrapper}
gh_retry() {{ "$@"; }}
_safe_gh_jq() {{
  if [ -n "${{GH_CALLS_LOG:-}}" ]; then printf '%s\n' "$*" >> "${{GH_CALLS_LOG}}"; fi
  case "$*" in
    *"/statuses"*)
      if [ "${{STATUSES_FAIL:-0}}" = "1" ]; then return 1; fi
      printf '%s' "${{STATUSES_JSON}}"
      ;;
    *"/protection"*)
      if [ -n "${{PROT_EXPECT_PATH:-}}" ] && [ "$*" != "${{PROT_EXPECT_PATH}}" ]; then
        printf '%s' ''
      else
        printf '%s' "${{PROT_JSON}}"
      fi
      ;;
    *"/check-runs"*) printf '%s' "${{RUNS_JSON}}" ;;
    *"/pulls/"*) printf '%s' "${{PR_JSON}}" ;;
    user) printf '%s' "${{USER_JSON:-}}" ;;
    *) printf '%s' '{{}}' ;;
  esac
}}
source {str(LIB)!r}
"""
	full_env = {
		"PATH": __import__("os").environ.get("PATH", "/usr/bin:/bin"),
		"PYTHONDONTWRITEBYTECODE": "1",
		"RUNS_JSON": runs_json,
		"PROT_JSON": prot_json,
		"PR_JSON": pr_json,
		"STATUSES_JSON": statuses_json,
		"STATUSES_FAIL": "1" if statuses_fail else "0",
		"GH_CALLS_LOG": calls_log,
		"USER_JSON": user_json,
	}
	if env:
		full_env.update(env)
	return subprocess.run(
		["bash", "-c", preamble + body],
		env=full_env,
		capture_output=True,
		text=True,
		timeout=60,
	)


def _gate(
	*,
	runs_json: str,
	args: str,
	prot_json: str = "",
	pr_json: str = "{}",
	jq_fail_uri_encode: bool = False,
	env: dict[str, str] | None = None,
) -> tuple[int, str]:
	"""Run _pr_checks_completed and return (rc, PR_CHECKS_LAST_REASON)."""
	body = (
		f'_pr_checks_completed {args} >/dev/null 2>&1; rc=$?; '
		'printf "%s\\n" "${rc}:${PR_CHECKS_LAST_REASON}"'
	)
	res = _run(
		body,
		runs_json=runs_json,
		prot_json=prot_json,
		pr_json=pr_json,
		jq_fail_uri_encode=jq_fail_uri_encode,
		env=env,
	)
	assert res.returncode == 0, res.stderr
	rc_str, _, reason = res.stdout.strip().partition(":")
	return int(rc_str), reason


REPO_ENV = {"PR_CHECKS_REPOSITORY": "owner/repo"}


# ---------------------------------------------------------------------------
# The deadlock fix: required-filter lets non-required failures through.
# ---------------------------------------------------------------------------


def test_non_required_failing_check_does_not_block() -> None:
	"""A FAILED non-required/advisory check (e.g. CodeQL with code scanning
	disabled) must NOT block when a base ref is passed (required filter).
	This is the core deadlock fix."""
	runs = _page([
		{"name": "CI", "status": "completed", "conclusion": "success"},
		{"name": "Security CodeQL JS-TS", "status": "completed", "conclusion": "failure"},
	])
	rc, reason = _gate(runs_json=runs, args='5 "abc1234" "main"', env=REPO_ENV)
	assert rc == 0 and reason == "ok", (rc, reason)


def test_failed_copilot_review_does_not_block_callers_without_a_base_ref() -> None:
	"""The poller's ready-to-merge loop omits BASE_REF, so any failed check
	blocks. A failed Copilot review kept #12790 and #12779 open; every other
	failure, a running Copilot review and an operator's explicit "*" still block."""
	def gate(*extra: dict, args: str = '5 "abc1234"', env: dict[str, str] | None = None) -> tuple[int, str]:
		runs = [{"name": "lint", "status": "completed", "conclusion": "success"}, *extra]
		return _gate(runs_json=_page(runs), args=args, env={**REPO_ENV, **(env or {})})

	copilot = {"name": "copilot-pull-request-reviewer", "status": "completed", "conclusion": "failure"}
	assert gate(copilot) == (0, "ok")
	assert gate(copilot, {"name": "ruff-exception-gate", "status": "completed", "conclusion": "failure"}) == (1, "blocking")
	assert gate({**copilot, "name": "copilot-pull-request-reviewer-tests"}) == (1, "blocking")
	assert gate({**copilot, "status": "in_progress", "conclusion": None}) == (1, "blocking")
	assert gate(copilot, args='5 "abc1234" "main"', env={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "*"}) == (1, "blocking")
	# The resolver's fail-closed `legacy` "*" for a slash ref no encoder can
	# encode passes a base ref, so a failed Copilot review still blocks there.
	res = _run('python3() { return 127; }; _pr_checks_completed 5 "abc1234" "release/v1" >/dev/null 2>&1; '
		'echo "$?:${PR_CHECKS_LAST_REASON}"', runs_json=_page([copilot]), jq_fail_uri_encode=True, env=REPO_ENV)
	assert res.returncode == 0 and res.stdout.strip() == "1:blocking", (res.stdout, res.stderr)


def test_required_failing_check_blocks() -> None:
	"""A FAILED required check still blocks under the required filter."""
	runs = _page([{"name": "CI", "status": "completed", "conclusion": "failure"}])
	rc, reason = _gate(runs_json=runs, args='5 "abc1234" "main"', env=REPO_ENV)
	assert rc == 1 and reason == "blocking", (rc, reason)


def test_default_required_set_blocks_failing_ci_aggregate_job() -> None:
	"""The built-in default must name the real CI check-run. The CI workflow
	reports its jobs (`lint` is the aggregate that requires every other job to
	succeed), never a check-run called `CI`, so a failing `lint` with every
	other listed check green has to block under the default set (PR #6643
	merged red on 2026-10-09 because it did not)."""
	runs = _page([
		{"name": "lint", "status": "completed", "conclusion": "failure"},
		{"name": "static-checks", "status": "completed", "conclusion": "success"},
		{"name": "Integration PR readiness check", "status": "completed", "conclusion": "success"},
		{"name": "review / gate", "status": "completed", "conclusion": "success"},
	])
	rc, reason = _gate(runs_json=runs, args='5 "abc1234" "main"', env=REPO_ENV)
	assert rc == 1 and reason == "blocking", (rc, reason)


def test_pending_check_always_blocks_even_if_not_required() -> None:
	"""Pending check-runs always block (an in-flight workflow must not race
	the merge), regardless of whether they are in the required set."""
	runs = _page([{"name": "Optional", "status": "in_progress", "conclusion": None}])
	rc, reason = _gate(runs_json=runs, args='5 "abc1234" "main"', env=REPO_ENV)
	assert rc == 1 and reason == "blocking", (rc, reason)


def test_legacy_two_arg_mode_blocks_on_any_failure() -> None:
	"""Omitting the base ref (2-arg call) preserves the legacy
	block-on-ANY-failure behaviour for backward compatibility."""
	runs = _page([
		{"name": "CI", "status": "completed", "conclusion": "success"},
		{"name": "Security CodeQL JS-TS", "status": "completed", "conclusion": "failure"},
	])
	rc, reason = _gate(runs_json=runs, args='5 "abc1234"', env=REPO_ENV)
	assert rc == 1 and reason == "blocking", (rc, reason)


# ---------------------------------------------------------------------------
# Cancelled conclusions block; only the newest run per name counts.
# ---------------------------------------------------------------------------


CI_REQUIRED_ENV = {**REPO_ENV, "ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI"}


def test_cancelled_required_check_blocks() -> None:
	"""A cancelled required check is a settled failure: it blocks and does
	not count as pending, so the auto-merge wait refuses instead of
	waiting."""
	runs = _page([{"id": 1, "name": "CI", "status": "completed", "conclusion": "cancelled"}])
	rc, reason = _gate(runs_json=runs, args='5 "abc1234" "main"', env=CI_REQUIRED_ENV)
	assert rc == 1 and reason == "blocking", (rc, reason)
	res = _run(
		'_pr_checks_completed 5 "abc1234" "main" >/dev/null 2>&1; '
		'printf "%s\\n" "${PR_CHECKS_LAST_PENDING}"',
		runs_json=runs,
		env=CI_REQUIRED_ENV,
	)
	assert res.returncode == 0, res.stderr
	assert res.stdout.strip() == "0", res.stdout


def test_cancelled_non_required_check_does_not_block_in_required_mode() -> None:
	runs = _page([
		{"id": 1, "name": "CI", "status": "completed", "conclusion": "success"},
		{"id": 2, "name": "Copilot", "status": "completed", "conclusion": "cancelled"},
	])
	rc, reason = _gate(runs_json=runs, args='5 "abc1234" "main"', env=CI_REQUIRED_ENV)
	assert rc == 0 and reason == "ok", (rc, reason)


def test_cancelled_run_superseded_by_newer_success_does_not_block() -> None:
	"""A re-run creates a new check-run with the same name; the cancelled,
	superseded run must not block, whatever the array order."""
	older = {"id": 1, "name": "CI", "status": "completed", "conclusion": "cancelled"}
	newer = {"id": 2, "name": "CI", "status": "completed", "conclusion": "success"}
	for order in ([older, newer], [newer, older]):
		rc, reason = _gate(runs_json=_page(order), args='5 "abc1234" "main"', env=CI_REQUIRED_ENV)
		assert rc == 0 and reason == "ok", (order, rc, reason)


def test_newer_cancelled_run_after_success_blocks() -> None:
	older = {"id": 1, "name": "CI", "status": "completed", "conclusion": "success"}
	newer = {"id": 2, "name": "CI", "status": "completed", "conclusion": "cancelled"}
	for order in ([older, newer], [newer, older]):
		rc, reason = _gate(runs_json=_page(order), args='5 "abc1234" "main"', env=CI_REQUIRED_ENV)
		assert rc == 1 and reason == "blocking", (order, rc, reason)


def test_failed_run_is_not_hidden_by_newer_same_name_success() -> None:
	"""Check-runs carry no workflow identity, and this repo has several jobs
	named `lint`. A newer same-name success (possibly another workflow's)
	supersedes only a cancellation, never a failure."""
	runs = _page([
		{"id": 1, "name": "CI", "status": "completed", "conclusion": "failure"},
		{"id": 2, "name": "CI", "status": "completed", "conclusion": "success"},
	])
	rc, reason = _gate(runs_json=runs, args='5 "abc1234" "main"', env=CI_REQUIRED_ENV)
	assert rc == 1 and reason == "blocking", (rc, reason)
	rc, reason = _gate(runs_json=runs, args='5 "abc1234"', env=REPO_ENV)
	assert rc == 1 and reason == "blocking", (rc, reason)


def test_running_run_is_not_hidden_by_newer_same_name_success() -> None:
	"""A still-running run blocks and counts as pending even when a newer
	same-name run already succeeded, so the wait keeps polling."""
	runs = _page([
		{"id": 1, "name": "CI", "status": "in_progress", "conclusion": None},
		{"id": 2, "name": "CI", "status": "completed", "conclusion": "success"},
	])
	rc, reason = _gate(runs_json=runs, args='5 "abc1234" "main"', env=CI_REQUIRED_ENV)
	assert rc == 1 and reason == "blocking", (rc, reason)
	res = _run(
		'_pr_checks_completed 5 "abc1234" "main" >/dev/null 2>&1; '
		'printf "%s\\n" "${PR_CHECKS_LAST_PENDING}"',
		runs_json=runs,
		env=CI_REQUIRED_ENV,
	)
	assert res.returncode == 0, res.stderr
	assert res.stdout.strip() == "1", res.stdout


def test_cancelled_check_blocks_in_star_mode() -> None:
	runs = _page([
		{"id": 1, "name": "CI", "status": "completed", "conclusion": "success"},
		{"id": 2, "name": "advisory", "status": "completed", "conclusion": "cancelled"},
	])
	rc, reason = _gate(
		runs_json=runs,
		args='5 "abc1234" "main"',
		env={**REPO_ENV, "ORCH_FINAL_MERGE_REQUIRED_CHECKS": "*"},
	)
	assert rc == 1 and reason == "blocking", (rc, reason)
	rc, reason = _gate(runs_json=runs, args='5 "abc1234"', env=REPO_ENV)
	assert rc == 1 and reason == "blocking", (rc, reason)


def test_timed_out_and_action_required_required_checks_block() -> None:
	for conclusion in ("timed_out", "action_required", "startup_failure"):
		runs = _page([{"id": 1, "name": "CI", "status": "completed", "conclusion": conclusion}])
		rc, reason = _gate(runs_json=runs, args='5 "abc1234" "main"', env=CI_REQUIRED_ENV)
		assert rc == 1 and reason == "blocking", (conclusion, rc, reason)


def test_self_run_newest_hides_older_same_name_cancelled() -> None:
	"""Dedupe runs before the self-run exclusion: when the caller's own job
	is the newest run of its name, an older cancelled attempt of the same
	job does not resurface."""
	runs = _page([
		{
			"id": 1,
			"name": "review / codex-agent",
			"status": "completed",
			"conclusion": "cancelled",
			"details_url": "https://github.com/owner/repo/actions/runs/111/job/1",
		},
		{
			"id": 2,
			"name": "review / codex-agent",
			"status": "in_progress",
			"conclusion": None,
			"details_url": "https://github.com/owner/repo/actions/runs/999/job/9",
		},
	])
	rc, reason = _gate(
		runs_json=runs,
		args='5 "abc1234" "main"',
		env={**REPO_ENV, "ORCH_FINAL_MERGE_REQUIRED_CHECKS": "*", "PR_CHECKS_SELF_RUN_ID": "999"},
	)
	assert rc == 0 and reason == "ok", (rc, reason)


def test_legacy_object_shape_is_deduped() -> None:
	"""The legacy single-object check-runs shape gets the same dedupe."""
	runs = json.dumps({"check_runs": [
		{"id": 1, "name": "CI", "status": "completed", "conclusion": "cancelled"},
		{"id": 2, "name": "CI", "status": "completed", "conclusion": "success"},
	]})
	rc, reason = _gate(runs_json=runs, args='5 "abc1234"', env=REPO_ENV)
	assert rc == 0 and reason == "ok", (rc, reason)


def _lint_run(run_id: str, conclusion: str, check_id: int) -> dict:
	return {
		"id": check_id,
		"name": "lint",
		"status": "completed",
		"conclusion": conclusion,
		"details_url": f"https://github.com/o/r/actions/runs/{run_id}/job/{check_id}",
	}


LINT_REQUIRED_ENV = {
	"PR_CHECKS_REPOSITORY": "shubhodeep1/coding-workflows",
	"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "lint",
}


def test_cancelled_ci_check_not_superseded_by_other_workflow_same_name() -> None:
	"""The CI check name (`lint` here) is shared, on branches that predate
	the fold into pr-checks.yml, with the plan-archival lint and the
	PR-body lint, which re-run on
	PR body edits. A newer
	`lint` from another Actions run must not hide a cancelled CI `lint`,
	in either filter mode, when the runs are not bound to CI run ids."""
	runs = _page([_lint_run("555", "cancelled", 1), _lint_run("777", "success", 2)])
	rc, reason = _gate(runs_json=runs, args='5 "abc1234" "main"', env=LINT_REQUIRED_ENV)
	assert rc == 1 and reason == "blocking", (rc, reason)
	rc, reason = _gate(runs_json=runs, args='5 "abc1234"', env=LINT_REQUIRED_ENV)
	assert rc == 1 and reason == "blocking", (rc, reason)


def test_failed_pr_body_lint_blocks_under_the_default_required_set() -> None:
	"""pr-checks.yml's job is `pr-body-lint`, the name the PR-body lint job
	had in lint-pr-body-auto-close.yml before the fold (earlier it was `lint`,
	and blocked only through that shared name). A failed run must still
	block with the built-in default set; a passing one must not."""
	ci_lint_ok = _lint_run("555", "success", 1)
	pr_body_lint_failed = {"id": 2, "name": "pr-body-lint", "status": "completed", "conclusion": "failure",
		"details_url": "https://github.com/o/r/actions/runs/777/job/2"}
	rc, reason = _gate(runs_json=_page([ci_lint_ok, pr_body_lint_failed]), args='5 "abc1234" "main"', env=REPO_ENV)
	assert rc == 1 and reason == "blocking", (rc, reason)
	rc, reason = _gate(runs_json=_page([ci_lint_ok, {**pr_body_lint_failed, "conclusion": "success"}]), args='5 "abc1234" "main"', env=REPO_ENV)
	assert rc == 0 and reason == "ok", (rc, reason)


def test_cancelled_ci_check_superseded_by_rerun_of_same_actions_run() -> None:
	"""Re-running the cancelled job keeps the Actions run id, so the newer
	attempt supersedes the cancellation."""
	runs = _page([_lint_run("555", "cancelled", 1), _lint_run("555", "success", 2)])
	rc, reason = _gate(runs_json=runs, args='5 "abc1234" "main"', env=LINT_REQUIRED_ENV)
	assert rc == 0 and reason == "ok", (rc, reason)


def test_cancelled_ci_check_superseded_by_newer_bound_ci_run_only() -> None:
	"""With PR_CHECKS_CI_RUN_IDS a newer bound CI run supersedes a bound
	cancelled run; an unbound newer run still does not."""
	runs = _page([_lint_run("555", "cancelled", 1), _lint_run("556", "success", 2)])
	rc, reason = _gate(runs_json=runs, args='5 "abc1234" "main"',
		env={**LINT_REQUIRED_ENV, "PR_CHECKS_CI_RUN_IDS": "555,556"})
	assert rc == 0 and reason == "ok", (rc, reason)
	rc, reason = _gate(runs_json=runs, args='5 "abc1234" "main"',
		env={**LINT_REQUIRED_ENV, "PR_CHECKS_CI_RUN_IDS": "555"})
	assert rc == 1 and reason == "blocking", (rc, reason)


def test_cancelled_ci_check_not_superseded_when_bound_ids_empty() -> None:
	"""An empty PR_CHECKS_CI_RUN_IDS binds nothing: a newer `lint` from a
	different Actions run must not replace a cancelled CI `lint`."""
	runs = _page([_lint_run("555", "cancelled", 1), _lint_run("777", "success", 2)])
	rc, reason = _gate(runs_json=runs, args='5 "abc1234" "main"',
		env={**LINT_REQUIRED_ENV, "PR_CHECKS_CI_RUN_IDS": ""})
	assert rc == 1 and reason == "blocking", (rc, reason)


def test_non_ci_names_keep_cross_run_supersession() -> None:
	"""Names other than the CI check (a new review run's `review / gate`)
	still supersede a cancelled run from an earlier Actions run."""
	runs = _page([
		{**_lint_run("555", "cancelled", 1), "name": "review / gate"},
		{**_lint_run("777", "success", 2), "name": "review / gate"},
	])
	rc, reason = _gate(runs_json=runs, args='5 "abc1234" "main"',
		env={**LINT_REQUIRED_ENV, "ORCH_FINAL_MERGE_REQUIRED_CHECKS": "review / gate"})
	assert rc == 0 and reason == "ok", (rc, reason)


def test_rb_judge_jq_mirror_matches_library_defs() -> None:
	"""The runtime jq mirror in test_review_rb_judge_self_run_exclusion.py
	must carry the library's supersession defs verbatim."""
	import re

	lib_text = LIB.read_text(encoding="utf-8")
	m = re.search(r"\nPR_CHECKS_JQ_SUPERSEDE_DEFS='\n(.*?)\n'\n", lib_text, re.S)
	assert m, "pr_checks_lib.sh must define PR_CHECKS_JQ_SUPERSEDE_DEFS"
	mirror = (REPO_ROOT / "tests" / "test_review_rb_judge_self_run_exclusion.py").read_text(encoding="utf-8")
	assert m.group(1) in mirror


_ACCEPT_EXPR = (
	'.conclusion != "success" and .conclusion != "neutral" and .conclusion != "skipped" '
	'and (.conclusion != "cancelled" or (._superseded | not))'
)


def test_restore_7126_cancelled_not_in_accept_set() -> None:
	"""Static guard (no jq needed), project #7126: a sync or conflict
	resolution once dropped the #7127 hunks silently. Both gate filters in
	_pr_checks_completed must share PR_CHECKS_JQ_SUPERSEDE_DEFS and accept a
	cancelled check-run only when a newer run superseded it."""
	import re

	lib_text = LIB.read_text(encoding="utf-8")
	assert re.search(r"\nPR_CHECKS_JQ_SUPERSEDE_DEFS='\n.*def _mark_superseded:", lib_text, re.S), (
		"PR_CHECKS_JQ_SUPERSEDE_DEFS with _mark_superseded is missing from pr_checks_lib.sh"
	)
	start = lib_text.index("\n_pr_checks_completed()\n")
	end = lib_text.index("\n}\n", start)
	body = lib_text[start:end]
	assert body.count('"${PR_CHECKS_JQ_SUPERSEDE_DEFS}"') == 2, body.count('"${PR_CHECKS_JQ_SUPERSEDE_DEFS}"')
	assert body.count("_mark_superseded") == 2
	assert body.count(_ACCEPT_EXPR) == 2, "each gate filter must accept cancelled only when superseded"
	code = "\n".join(line for line in body.splitlines() if not line.lstrip().startswith("#"))
	assert '.conclusion == "cancelled"' not in code
	assert 'and .conclusion != "cancelled" and' not in code
	assert not re.search(r'\[[^\]]*"success"[^\]]*"cancelled"[^\]]*\]', code), "cancelled must not be in an accepted list"


# ---------------------------------------------------------------------------
# Sentinels + branch-protection precedence.
# ---------------------------------------------------------------------------


def test_allow_all_empty_sentinel_passes() -> None:
	runs = _page([{"name": "CI", "status": "completed", "conclusion": "failure"}])
	rc, reason = _gate(
		runs_json=runs,
		args='5 "abc1234" "main"',
		env={**REPO_ENV, "ORCH_FINAL_MERGE_REQUIRED_CHECKS": ""},
	)
	assert rc == 0 and reason == "allow_all", (rc, reason)


def test_star_sentinel_blocks_on_any_failure() -> None:
	runs = _page([{"name": "advisory", "status": "completed", "conclusion": "failure"}])
	rc, reason = _gate(
		runs_json=runs,
		args='5 "abc1234" "main"',
		env={**REPO_ENV, "ORCH_FINAL_MERGE_REQUIRED_CHECKS": "*"},
	)
	assert rc == 1 and reason == "blocking", (rc, reason)


def test_branch_protection_contexts_take_precedence() -> None:
	"""When the base ref is protected, its required_status_checks.contexts
	define the required set (server-side truth)."""
	runs = _page([{"name": "tests/integration", "status": "completed", "conclusion": "failure"}])
	prot = json.dumps({"required_status_checks": {"contexts": ["CI", "tests/integration"]}})
	rc, reason = _gate(runs_json=runs, args='5 "abc1234" "main"', prot_json=prot, env=REPO_ENV)
	assert rc == 1 and reason == "blocking", (rc, reason)


def test_branch_protection_lookup_url_encodes_slash_base_ref() -> None:
	"""Slash-containing base refs must be URL-encoded for the protection
	lookup or GitHub returns 404 and the gate falls back to defaults."""
	runs = _page([{"name": "deploy-check", "status": "completed", "conclusion": "failure"}])
	prot = json.dumps({"required_status_checks": {"contexts": ["deploy-check"]}})
	rc, reason = _gate(
		runs_json=runs,
		args='5 "abc1234" "release/v1"',
		prot_json=prot,
		env={
			**REPO_ENV,
			"PROT_EXPECT_PATH": "repos/owner/repo/branches/release%2Fv1/protection",
		},
	)
	assert rc == 1 and reason == "blocking", (rc, reason)


def test_branch_protection_lookup_falls_back_to_python_encoder() -> None:
	"""If the jq @uri helper is unavailable, the slash-containing base ref
	must still be URL-encoded before the protection lookup."""
	runs = _page([{"name": "deploy-check", "status": "completed", "conclusion": "failure"}])
	prot = json.dumps({"required_status_checks": {"contexts": ["deploy-check"]}})
	rc, reason = _gate(
		runs_json=runs,
		args='5 "abc1234" "release/v1"',
		prot_json=prot,
		jq_fail_uri_encode=True,
		env={
			**REPO_ENV,
			"PROT_EXPECT_PATH": "repos/owner/repo/branches/release%2Fv1/protection",
		},
	)
	assert rc == 1 and reason == "blocking", (rc, reason)


# ---------------------------------------------------------------------------
# Self-run exclusion in the required-set branch (needed by review_rb_judge.sh).
# ---------------------------------------------------------------------------


def test_self_run_excluded_in_required_filter() -> None:
	"""The rb_judge's own still-in_progress host job (a check-run on the
	polled SHA) must be excluded when PR_CHECKS_SELF_RUN_ID is set, even
	under the required filter — otherwise the gate self-deadlocks."""
	runs = _page([
		{
			"name": "review / codex-agent",
			"status": "in_progress",
			"conclusion": None,
			"details_url": "https://github.com/owner/repo/actions/runs/999/job/9",
		},
	])
	rc, reason = _gate(
		runs_json=runs,
		args='5 "abc1234" "main"',
		env={**REPO_ENV, "PR_CHECKS_SELF_RUN_ID": "999"},
	)
	assert rc == 0 and reason == "ok", (rc, reason)


def test_self_run_exclusion_is_narrow() -> None:
	"""Only the matching self-run is excluded; a second genuine pending
	check on the same SHA still blocks."""
	runs = _page([
		{
			"name": "review / codex-agent",
			"status": "in_progress",
			"conclusion": None,
			"details_url": "https://github.com/owner/repo/actions/runs/999/job/9",
		},
		{
			"name": "CI",
			"status": "in_progress",
			"conclusion": None,
			"details_url": "https://github.com/owner/repo/actions/runs/111/job/1",
		},
	])
	rc, reason = _gate(
		runs_json=runs,
		args='5 "abc1234" "main"',
		env={**REPO_ENV, "PR_CHECKS_SELF_RUN_ID": "999"},
	)
	assert rc == 1 and reason == "blocking", (rc, reason)


# ---------------------------------------------------------------------------
# API-error fail-closed + reason side-channel.
# ---------------------------------------------------------------------------


def test_api_error_fails_closed_with_query_failed_reason() -> None:
	"""An empty-object '{}' check-runs payload (API error fallback) matches
	neither jq branch and must fail closed with reason=query_failed."""
	rc, reason = _gate(runs_json="{}", args='5 "abc1234" "main"', env=REPO_ENV)
	assert rc == 1 and reason == "query_failed", (rc, reason)


def test_unresolved_head_sha_reason() -> None:
	"""When the head SHA cannot be resolved (PR JSON has none), the gate
	fails closed with reason=unresolved_head_sha."""
	# No head_sha arg → helper fetches PR JSON, which lacks .head.sha.
	rc, reason = _gate(runs_json="{}", args='5 "" "main"', pr_json="{}", env=REPO_ENV)
	assert rc == 1 and reason == "unresolved_head_sha", (rc, reason)


def test_reason_side_channel_survives_env_prefixed_call() -> None:
	"""review_rb_judge.sh calls the helper with inline env overrides
	(PR_CHECKS_REPOSITORY=... PR_CHECKS_SELF_RUN_ID=... _pr_checks_completed).
	The side-channel reason must still be readable afterward in the same shell."""
	res = _run(
		'PR_CHECKS_REPOSITORY="owner/repo" PR_CHECKS_SELF_RUN_ID="999" '
		'_pr_checks_completed 5 "abc1234" "main" >/dev/null 2>&1; '
		'printf "%s\\n" "${PR_CHECKS_LAST_REASON}"',
		runs_json=_page([{"name": "CI", "status": "completed", "conclusion": "failure"}]),
	)
	assert res.returncode == 0, res.stderr
	assert res.stdout.strip() == "blocking", res.stdout


# ---------------------------------------------------------------------------
# Required-names resolution helper.
# ---------------------------------------------------------------------------


def test_required_names_uses_env_default_when_unset() -> None:
	res = _run(
		'unset ORCH_FINAL_MERGE_REQUIRED_CHECKS; '
		'_pr_required_check_names_for_base ""',
		env=REPO_ENV,
	)
	assert res.returncode == 0, res.stderr
	assert res.stdout.strip() == (
		"CI,lint,Integration PR readiness check,"
		"Lint plan-archival completeness,"
		"Lint PR body for auto-close keywords against orchestrator-tracking issues,"
		"pr-body-lint,"
		"review / gate,"
		"quick / static-checks"
	)


def test_required_names_preserves_explicit_empty_allow_all() -> None:
	res = _run(
		'_pr_required_check_names_for_base ""',
		env={**REPO_ENV, "ORCH_FINAL_MERGE_REQUIRED_CHECKS": ""},
	)
	assert res.returncode == 0, res.stderr
	assert res.stdout.strip() == ""


# ---------------------------------------------------------------------------
# Drift guard: library default == orchestrator default.
# ---------------------------------------------------------------------------


def test_library_default_matches_orchestrator_default() -> None:
	"""scripts/pr_checks_lib.sh and scripts/orchestrate_poll_process.sh must
	declare the SAME ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT string. The
	poller keeps a redundant assignment as a fail-safe (so a sourcing
	failure can never reach the empty-string allow-all sentinel); this test
	pins the two literals equal so they cannot drift."""
	import re

	lib_text = LIB.read_text(encoding="utf-8")
	poller_text = POLLER.read_text(encoding="utf-8")
	lib_m = re.search(
		r'ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT:=([^}]*)\}', lib_text
	)
	poller_m = re.search(
		r'ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT="([^"]*)"', poller_text
	)
	assert lib_m, "pr_checks_lib.sh must declare ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT via :="
	assert poller_m, "orchestrate_poll_process.sh must keep its DEFAULT assignment as a fail-safe"
	assert lib_m.group(1) == poller_m.group(1), (
		"ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT drifted between "
		"pr_checks_lib.sh and orchestrate_poll_process.sh:\n"
		f"  lib   : {lib_m.group(1)!r}\n"
		f"  poller: {poller_m.group(1)!r}"
	)
	# Issue #11919: the unblock judge's inline fallback is a third copy.
	unblock_text = (REPO_ROOT / "scripts" / "unblock_judge.sh").read_text(encoding="utf-8")
	unblock_m = re.search(
		r'ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT:-([^}]*)\}', unblock_text
	)
	assert unblock_m, "unblock_judge.sh must keep its inline ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT fallback"
	assert unblock_m.group(1) == lib_m.group(1), (
		"ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT drifted between "
		"pr_checks_lib.sh and unblock_judge.sh:\n"
		f"  lib    : {lib_m.group(1)!r}\n"
		f"  unblock: {unblock_m.group(1)!r}"
	)


# ---------------------------------------------------------------------------
# Issue #11919: the CI quick check-run `quick / static-checks` is in the
# default required set, so a red quick check blocks on an unprotected base
# even while the full `lint` aggregate has not run yet.
# ---------------------------------------------------------------------------


def _quick_runs(quick_conclusion: str) -> str:
	return _page([
		{"id": 1, "name": "quick / static-checks", "status": "completed", "conclusion": quick_conclusion,
			"details_url": "https://github.com/owner/repo/actions/runs/801/job/1"},
		{"id": 2, "name": "Integration PR readiness check", "status": "completed", "conclusion": "success"},
		{"id": 3, "name": "review / gate", "status": "completed", "conclusion": "success",
			"details_url": "https://github.com/owner/repo/actions/runs/802/job/3"},
		{"id": 4, "name": "pr-body-lint", "status": "completed", "conclusion": "success",
			"details_url": "https://github.com/owner/repo/actions/runs/803/job/4"},
	])


def test_default_required_set_blocks_failing_quick_static_checks() -> None:
	"""An unprotected base (no branch protection) with a failed CI quick
	check and no `lint` run yet must block under the default set (#10085
	merged red because it did not)."""
	args = '5 "abc1234" "orchestrator/project-42"'
	rc, reason = _gate(runs_json=_quick_runs("failure"), args=args, env=REPO_ENV)
	assert rc == 1 and reason == "blocking", (rc, reason)
	rc, reason = _gate(runs_json=_quick_runs("success"), args=args, env=REPO_ENV)
	assert rc == 0 and reason == "ok", (rc, reason)


def test_protected_base_ignores_failing_quick_static_checks() -> None:
	"""Classic branch protection contexts still win: a protected base that
	requires only `lint` is unchanged by the new default member."""
	runs = _page([
		{"id": 1, "name": "lint", "status": "completed", "conclusion": "success"},
		{"id": 2, "name": "quick / static-checks", "status": "completed", "conclusion": "failure"},
	])
	prot = json.dumps({"required_status_checks": {"contexts": ["lint"]}})
	rc, reason = _gate(runs_json=runs, args='5 "abc1234" "main"', prot_json=prot, env=REPO_ENV)
	assert rc == 0 and reason == "ok", (rc, reason)


def test_superseded_cancelled_quick_static_checks_does_not_block() -> None:
	runs = _page([
		{"id": 1, "name": "quick / static-checks", "status": "completed", "conclusion": "cancelled"},
		{"id": 2, "name": "quick / static-checks", "status": "completed", "conclusion": "success"},
	])
	rc, reason = _gate(runs_json=runs, args='5 "abc1234" "orchestrator/project-42"', env=REPO_ENV)
	assert rc == 0 and reason == "ok", (rc, reason)


def test_quick_static_checks_default_name_matches_ci_pr_quick() -> None:
	"""The default names the check-run the workflows really produce:
	`<ci_pr_quick.yml caller job id> / static-checks`, with no `name:` on
	the ci.yml job. Renaming either reopens the #11919 gap."""
	import re

	import yaml

	workflows = REPO_ROOT / ".github" / "workflows"
	quick = yaml.safe_load((workflows / "ci_pr_quick.yml").read_text(encoding="utf-8"))
	ci = yaml.safe_load((workflows / "ci.yml").read_text(encoding="utf-8"))
	callers = [job_id for job_id, job in (quick.get("jobs") or {}).items()
		if isinstance(job, dict) and job.get("uses") == "./.github/workflows/ci.yml"]
	assert len(callers) == 1, callers
	# A display name on the caller job replaces its id in the check-run name.
	caller_job = quick["jobs"][callers[0]]
	assert "name" not in caller_job, caller_job.get("name")
	static_job = ci["jobs"]["static-checks"]
	assert "name" not in static_job, static_job.get("name")
	# A matrix would suffix the check-run name with its leg values.
	assert "strategy" not in static_job, static_job.get("strategy")
	# A matrix on the reusable-workflow caller suffixes its part too.
	assert "strategy" not in caller_job, caller_job.get("strategy")
	lib_m = re.search(
		r'ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT:=([^}]*)\}', LIB.read_text(encoding="utf-8")
	)
	assert lib_m
	names = [n.strip() for n in lib_m.group(1).split(",")]
	assert f"{callers[0]} / static-checks" in names, names


def test_orchestrator_rb_gates_pass_base_ref() -> None:
	"""All four orchestrator review-blocked merge gates must call
	_pr_checks_completed with a 3rd (base-ref) argument so they use the
	required-checks filter — not the legacy block-on-any-failure 2-arg
	form that deadlocks on a permanently-red non-required check."""
	import re

	poller_text = POLLER.read_text(encoding="utf-8")
	# 2-arg RB gate calls (PR + sha, no base ref) must NOT exist anymore.
	two_arg = re.findall(
		r'_pr_checks_completed "\$\{RB_PR\}" "\$\{_rb_[a-z]+_sha\}"(?!\s+")',
		poller_text,
	)
	assert not two_arg, (
		"orchestrate_poll_process.sh still has 2-arg review-blocked "
		f"_pr_checks_completed calls (legacy all-checks mode): {two_arg}. "
		"Every RB gate must pass the base ref so the required-checks filter "
		"applies."
	)
	# Exactly the four RB gates pass a base ref.
	three_arg = re.findall(
		r'_pr_checks_completed "\$\{RB_PR\}" "\$\{_rb_[a-z]+_sha\}" "\$\{_rb_[a-z]+_base\}"',
		poller_text,
	)
	assert len(three_arg) == 4, (
		"expected exactly 4 review-blocked merge gates passing a base ref "
		f"(merge / force-merge / no-fix / merge_with_followup); found "
		f"{len(three_arg)}: {three_arg}"
	)


# ---------------------------------------------------------------------------
# Issue #6963: the configured CI check side channel. _pr_checks_completed
# records PR_CHECKS_LAST_CI_NAME / PR_CHECKS_LAST_CI_STATE from the listing
# it already fetched; its return value and reason do not change.
# ---------------------------------------------------------------------------

THIS_REPO_ENV = {"PR_CHECKS_REPOSITORY": "shubhodeep1/coding-workflows"}


def _ci_side_channel(runs_json: str, env: dict[str, str], args: str = '5 "abc1234" "main"') -> tuple[str, str, str]:
	body = (
		f'_pr_checks_completed {args} >/dev/null 2>&1; rc=$?; '
		'printf "%s|%s|%s|%s\\n" "${rc}:${PR_CHECKS_LAST_REASON}" "${PR_CHECKS_LAST_CI_NAME}" "${PR_CHECKS_LAST_CI_STATE}" "end"'
	)
	res = _run(body, runs_json=runs_json, env=env)
	assert res.returncode == 0, res.stderr
	gate, name, state, _ = res.stdout.strip().split("|")
	return gate, name, state


def _ci_run(name: str, status: str, conclusion: str | None, run_id: str = "999") -> dict:
	return {"name": name, "status": status, "conclusion": conclusion, "head_sha": "abc1234",
		"details_url": f"https://github.com/o/r/actions/runs/{run_id}/job/1"}


def test_ci_side_channel_defaults_to_lint_only_in_this_repo() -> None:
	runs = _page([_ci_run("lint", "completed", "success")])
	gate, name, state = _ci_side_channel(runs, THIS_REPO_ENV)
	assert (gate, name, state) == ("0:ok", "lint", "success"), (gate, name, state)
	gate, name, state = _ci_side_channel(runs, {"PR_CHECKS_REPOSITORY": "SHUBHODEEP1/Coding-Workflows"})
	assert name == "lint" and state == "success", (name, state)
	gate, name, state = _ci_side_channel(runs, REPO_ENV)
	assert (gate, name, state) == ("0:ok", "none", "disabled"), (gate, name, state)


def test_ci_side_channel_does_not_change_the_gate_result() -> None:
	runs = _page([_ci_run("CI", "completed", "success"), _ci_run("review / gate", "completed", "success")])
	gate, name, state = _ci_side_channel(runs, THIS_REPO_ENV)
	assert gate == "0:ok" and name == "lint" and state == "absent", (gate, name, state)


def test_ci_side_channel_aggregates_every_matching_run() -> None:
	cases = [
		([_ci_run("lint", "completed", "success"), _ci_run("lint", "completed", "failure")], "failure"),
		([_ci_run("lint", "completed", "success"), _ci_run("lint", "in_progress", None)], "pending"),
		([_ci_run("lint", "completed", "skipped")], "failure"),
		([_ci_run("lint", "completed", "neutral")], "failure"),
		([_ci_run("lint", "completed", "cancelled")], "failure"),
		([_ci_run("lint", "completed", "success", run_id="4242")], "absent"),
		([{**_ci_run("lint", "completed", "success"), "head_sha": "fff0000"}], "absent"),
	]
	for runs, expected in cases:
		_, _, state = _ci_side_channel(_page(runs), {**THIS_REPO_ENV, "PR_CHECKS_SELF_RUN_ID": "4242"})
		assert state == expected, (runs, state, expected)


def test_ci_side_channel_rerun_supersedes_cancelled_only_when_bound() -> None:
	"""Bound to CI run ids, a successful re-run supersedes a cancelled run so
	the auto-merge wait agrees with the gate. Name-only matching keeps every
	run (fail closed)."""
	cancelled = {**_ci_run("lint", "completed", "cancelled", run_id="555"), "id": 1}
	rerun = {**_ci_run("lint", "completed", "success", run_id="556"), "id": 2}
	bound = {**THIS_REPO_ENV, "PR_CHECKS_CI_RUN_IDS": "555,556"}
	gate, _, state = _ci_side_channel(_page([cancelled, rerun]), bound)
	assert gate == "0:ok" and state == "success", (gate, state)
	_, _, state = _ci_side_channel(_page([rerun, cancelled]), bound)
	assert state == "success", state
	_, _, state = _ci_side_channel(_page([cancelled, rerun]), THIS_REPO_ENV)
	assert state == "failure", state


# PR #9839: `lint` failed at 17:15 (an aggregate of a cancelled
# `orchestrate-poll (3)`) and a later CI run passed at 18:01 on the same head,
# yet every merge attempt read `ci_state=failure`. A completed failure is
# superseded only by a newer completed success, both bound to the CI workflow.
_FAILED = {**_ci_run("lint", "completed", "failure", run_id="555"), "id": 1}
_PASSED_LATER = {**_ci_run("lint", "completed", "success", run_id="556"), "id": 2}
_BOUND = {**THIS_REPO_ENV, "PR_CHECKS_CI_RUN_IDS": "555,556"}


def test_bound_failure_superseded_by_newer_bound_success() -> None:
	# (a) failure, then a later bound success on the same head -> success.
	for order in ([_FAILED, _PASSED_LATER], [_PASSED_LATER, _FAILED]):
		gate, _, state = _ci_side_channel(_page(order), _BOUND)
		assert gate == "0:ok" and state == "success", (order, gate, state)


def test_bound_success_followed_by_newer_failure_still_fails() -> None:
	# (b) success, then a later failure -> failure.
	older_ok = {**_ci_run("lint", "completed", "success", run_id="555"), "id": 1}
	newer_fail = {**_ci_run("lint", "completed", "failure", run_id="556"), "id": 2}
	gate, _, state = _ci_side_channel(_page([older_ok, newer_fail]), _BOUND)
	assert gate == "1:blocking" and state == "failure", (gate, state)


def test_failure_is_not_superseded_without_binding() -> None:
	# (c) name-only (unbound) matching stays fail closed, and a success from a
	# run outside the bound ids hides nothing.
	gate, _, state = _ci_side_channel(_page([_FAILED, _PASSED_LATER]), THIS_REPO_ENV)
	assert gate == "1:blocking" and state == "failure", (gate, state)
	only_failed_bound = {**THIS_REPO_ENV, "PR_CHECKS_CI_RUN_IDS": "555"}
	gate, _, state = _ci_side_channel(_page([_FAILED, _PASSED_LATER]), only_failed_bound)
	assert gate == "1:blocking" and state == "failure", (gate, state)


def test_bound_failure_not_superseded_by_running_or_failed_rerun() -> None:
	running = {**_ci_run("lint", "in_progress", None, run_id="556"), "id": 2}
	gate, _, state = _ci_side_channel(_page([_FAILED, running]), _BOUND)
	assert gate == "1:blocking" and state == "failure", (gate, state)
	failed_again = {**_ci_run("lint", "completed", "failure", run_id="556"), "id": 2}
	gate, _, state = _ci_side_channel(_page([_FAILED, failed_again]), _BOUND)
	assert gate == "1:blocking" and state == "failure", (gate, state)
	# Without a strict order (equal or missing ids) nothing is superseded.
	tied_fail = {**_ci_run("lint", "completed", "failure", run_id="555")}
	tied_ok = {**_ci_run("lint", "completed", "success", run_id="556")}
	gate, _, state = _ci_side_channel(_page([tied_ok, tied_fail]), _BOUND)
	assert gate == "1:blocking" and state == "failure", (gate, state)
	# A still-running older run is not hidden by a newer success.
	older_running = {**_ci_run("lint", "in_progress", None, run_id="555"), "id": 1}
	_, _, state = _ci_side_channel(_page([older_running, _PASSED_LATER]), _BOUND)
	assert state == "pending", state


def test_cancelled_supersession_unchanged_by_bound_success_rule() -> None:
	# (d) a cancelled run superseded by a newer bound run, as before.
	cancelled = {**_ci_run("lint", "completed", "cancelled", run_id="555"), "id": 1}
	gate, _, state = _ci_side_channel(_page([cancelled, _PASSED_LATER]), _BOUND)
	assert gate == "0:ok" and state == "success", (gate, state)
	newer_cancelled = {**_ci_run("lint", "completed", "cancelled", run_id="556"), "id": 2}
	older_ok = {**_ci_run("lint", "completed", "success", run_id="555"), "id": 1}
	gate, _, state = _ci_side_channel(_page([older_ok, newer_cancelled]), _BOUND)
	assert gate == "1:blocking" and state == "failure", (gate, state)


def test_bound_success_rule_is_limited_to_the_ci_check_name() -> None:
	# Another required name keeps its rule: a failure is never hidden. The
	# environment is this repository, so the configured CI check name really
	# resolves to `lint` (not `none`) and the new rule is active for it.
	failed = {"id": 1, "name": "CI", "status": "completed", "conclusion": "failure",
		"details_url": "https://github.com/o/r/actions/runs/555/job/1"}
	passed = {"id": 2, "name": "CI", "status": "completed", "conclusion": "success",
		"details_url": "https://github.com/o/r/actions/runs/556/job/1"}
	env = {**_BOUND, "ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI,lint"}
	# Control: the same shape under the CI check name is superseded.
	gate, name, state = _ci_side_channel(_page([_FAILED, _PASSED_LATER]), env)
	assert (gate, name, state) == ("0:ok", "lint", "success"), (gate, name, state)
	# Another required name with the same bound shape still blocks.
	gate, name, _ = _ci_side_channel(_page([_FAILED, _PASSED_LATER, failed, passed]), env)
	assert gate == "1:blocking" and name == "lint", (gate, name)


def test_bound_success_rule_applies_in_star_mode() -> None:
	# The `*` (legacy fail-closed-on-any-failure) branch's _is_pending drops a
	# failed CI `lint` that a newer bound CI run passed, as the required-filter
	# branch does. The allow-all sentinel is the empty string, not `*`.
	star = {**_BOUND, "ORCH_FINAL_MERGE_REQUIRED_CHECKS": "*"}
	gate, _, state = _ci_side_channel(_page([_FAILED, _PASSED_LATER]), star)
	assert gate == "0:ok" and state == "success", (gate, state)
	# Unbound, or a failure newer than the success, keeps blocking.
	unbound_star = {**THIS_REPO_ENV, "ORCH_FINAL_MERGE_REQUIRED_CHECKS": "*"}
	gate, _, _ = _ci_side_channel(_page([_FAILED, _PASSED_LATER]), unbound_star)
	assert gate == "1:blocking", gate
	older_ok = {**_ci_run("lint", "completed", "success", run_id="555"), "id": 1}
	newer_fail = {**_ci_run("lint", "completed", "failure", run_id="556"), "id": 2}
	gate, _, _ = _ci_side_channel(_page([older_ok, newer_fail]), star)
	assert gate == "1:blocking", gate
	# Another check name in `*` mode is never hidden by a newer success.
	other_failed = {**_ci_run("CI", "completed", "failure", run_id="555"), "id": 3}
	other_passed = {**_ci_run("CI", "completed", "success", run_id="556"), "id": 4}
	gate, _, _ = _ci_side_channel(_page([other_failed, other_passed]), star)
	assert gate == "1:blocking", gate


def test_ci_side_channel_counts_only_bound_runs_when_ids_are_given() -> None:
	runs = _page([_ci_run("lint", "completed", "success", run_id="555")])
	_, _, state = _ci_side_channel(runs, {**THIS_REPO_ENV, "PR_CHECKS_CI_RUN_IDS": "999"})
	assert state == "absent", state
	_, _, state = _ci_side_channel(runs, {**THIS_REPO_ENV, "PR_CHECKS_CI_RUN_IDS": "999,555"})
	assert state == "success", state
	_, _, state = _ci_side_channel(runs, {**THIS_REPO_ENV, "PR_CHECKS_CI_RUN_IDS": ""})
	assert state == "absent", state


def test_ci_side_channel_is_unknown_on_api_failure_and_set_on_allow_all() -> None:
	_, _, state = _ci_side_channel("{}", THIS_REPO_ENV)
	assert state == "unknown", state
	gate, _, state = _ci_side_channel(_page([_ci_run("lint", "completed", "success")]),
		{**THIS_REPO_ENV, "ORCH_FINAL_MERGE_REQUIRED_CHECKS": ""})
	assert gate == "0:allow_all" and state == "success", (gate, state)


def test_ci_check_name_resolution() -> None:
	cases = [
		({**REPO_ENV, "AUTO_MERGE_REQUIRED_CI_CHECK": "  build  "}, "build"),
		({**THIS_REPO_ENV, "AUTO_MERGE_REQUIRED_CI_CHECK": "NONE"}, "none"),
		({**THIS_REPO_ENV, "AUTO_MERGE_REQUIRED_CI_CHECK": ""}, "lint"),
		({**THIS_REPO_ENV, "AUTO_MERGE_REQUIRED_CI_CHECK": "review / gate"}, "review / gate"),
		({**THIS_REPO_ENV, "AUTO_MERGE_REQUIRED_CI_CHECK": "a,b"}, "lint"),
		({**THIS_REPO_ENV, "AUTO_MERGE_REQUIRED_CI_CHECK": "li\nnt"}, "lint"),
		({**REPO_ENV, "AUTO_MERGE_REQUIRED_CI_CHECK": "x" * 101}, "__invalid__"),
		({**REPO_ENV, "AUTO_MERGE_REQUIRED_CI_CHECK": "lint,test"}, "__invalid__"),
	]
	for env, expected in cases:
		res = _run('printf "%s\\n" "$(_pr_auto_merge_required_ci_check_name)"', env=env)
		assert res.returncode == 0, res.stderr
		assert res.stdout.strip() == expected, (env.get("AUTO_MERGE_REQUIRED_CI_CHECK"), res.stdout)
		if expected != "none" and env.get("AUTO_MERGE_REQUIRED_CI_CHECK", "").strip() not in ("", expected):
			assert "::warning::AUTO_MERGE_REQUIRED_CI_CHECK" in res.stderr, res.stderr


def test_invalid_ci_check_name_in_a_consumer_fails_closed() -> None:
	"""A malformed explicit value must not silently drop the requirement."""
	runs = _page([_ci_run("lint,test", "completed", "success")])
	gate, name, state = _ci_side_channel(runs, {**REPO_ENV, "AUTO_MERGE_REQUIRED_CI_CHECK": "lint,test"})
	assert (gate, name, state) == ("0:ok", "__invalid__", "unknown"), (gate, name, state)


def test_ci_check_default_applies_only_to_bases_ci_runs_on() -> None:
	"""ci.yml's pull_request trigger covers every base since issue #7283, so in
	this repo the `lint` default applies to every base, including a fix PR
	routed to a failing PR's ai/issue-* head. Consumers stay off."""
	cases = [
		(THIS_REPO_ENV, "", "lint"),
		(THIS_REPO_ENV, "main", "lint"),
		(THIS_REPO_ENV, "stable", "lint"),
		(THIS_REPO_ENV, "orchestrator/project-42", "lint"),
		(THIS_REPO_ENV, "ai/issue-9", "lint"),
		(THIS_REPO_ENV, "release/v1", "lint"),
		({**THIS_REPO_ENV, "AUTO_MERGE_REQUIRED_CI_CHECK": "none"}, "ai/issue-9", "none"),
		({**THIS_REPO_ENV, "AUTO_MERGE_REQUIRED_CI_CHECK": "lint"}, "ai/issue-9", "lint"),
		(REPO_ENV, "main", "none"),
	]
	for env, base, expected in cases:
		res = _run(f'printf "%s\\n" "$(_pr_auto_merge_required_ci_check_name {base!r})"', env=env)
		assert res.returncode == 0, res.stderr
		assert res.stdout.strip() == expected, (env.get("AUTO_MERGE_REQUIRED_CI_CHECK"), base, res.stdout)
	gate, name, state = _ci_side_channel(_page([_ci_run("CI", "completed", "success")]), THIS_REPO_ENV,
		args='5 "abc1234" "ai/issue-9"')
	# No `lint` check-run in the listing: the side channel names the required
	# check and reports it absent; the gate result itself is unchanged.
	assert (gate, name, state) == ("0:ok", "lint", "absent"), (gate, name, state)


# ---------------------------------------------------------------------------
# Review-gate supersede (issue #9212): a newer `ai-review/head-gate` success
# for the exact head SHA drops the newest failed `review / gate` check-run.
# ---------------------------------------------------------------------------


SUP_SHA = "295a8507" + "0" * 32
SUP_OTHER_SHA = "1" * 40
SUP_ARGS = f'9168 "{SUP_SHA}" "main"'
SUP_LOGIN = "pipeline-bot"


def _sup_gate_run(conclusion: str = "failure", *, check_id: int = 7001,
		completed_at: str = "2026-11-09T01:38:05Z", run_id: str = "42736609134") -> dict:
	return {
		"id": check_id,
		"name": "review / gate",
		"status": "completed",
		"conclusion": conclusion,
		"started_at": "2026-11-09T01:38:02Z",
		"completed_at": completed_at,
		"details_url": f"https://github.com/owner/repo/actions/runs/{run_id}/job/1",
	}


def _sup_green_runs() -> list[dict]:
	return [
		{"id": 6001, "name": "lint", "status": "completed", "conclusion": "success",
			"details_url": "https://github.com/owner/repo/actions/runs/500/job/2"},
	]


def _sup_status(state: str = "success", *, created_at: str = "2026-11-10T00:02:41Z",
		sha: str = SUP_SHA, status_id: int = 1, context: str = "ai-review/head-gate",
		creator: str = SUP_LOGIN) -> dict:
	return {
		"id": status_id,
		"creator": {"login": creator},
		"url": f"https://api.github.com/repos/owner/repo/statuses/{sha}",
		"state": state,
		"context": context,
		"created_at": created_at,
		"updated_at": created_at,
	}


def _sup(
	runs: list[dict],
	statuses: list[dict] | None = None,
	*,
	args: str = SUP_ARGS,
	statuses_fail: bool = False,
	env: dict[str, str] | None = None,
	user_json: str = json.dumps({"login": SUP_LOGIN}),
) -> tuple[int, str, list[str], list[str]]:
	"""Run the gate with stdout discarded (as _pr_wait_for_required_checks
	does) and return (rc, reason, PR_CHECKS_GATE_SUPERSEDED lines, gh calls)."""
	import tempfile

	with tempfile.TemporaryDirectory() as tmp:
		calls_log = str(Path(tmp) / "calls.log")
		Path(calls_log).write_text("")
		body = (
			f'_pr_checks_completed {args} >/dev/null; rc=$?; '
			'printf "RESULT=%s\\n" "${rc}:${PR_CHECKS_LAST_REASON}" >&2'
		)
		res = _run(
			body,
			runs_json=_page(runs),
			statuses_json=json.dumps(statuses if statuses is not None else []),
			statuses_fail=statuses_fail,
			calls_log=calls_log,
			user_json=user_json,
			env={**REPO_ENV, **(env or {})},
		)
		calls = Path(calls_log).read_text().splitlines()
	assert res.returncode == 0, res.stderr
	result = [ln for ln in res.stderr.splitlines() if ln.startswith("RESULT=")]
	assert len(result) == 1, res.stderr
	rc_str, _, reason = result[0][len("RESULT="):].partition(":")
	lines = [ln for ln in res.stderr.splitlines() if ln.startswith("PR_CHECKS_GATE_SUPERSEDED ")]
	return int(rc_str), reason, lines, calls


def _status_calls(calls: list[str]) -> list[str]:
	return [c for c in calls if "/statuses" in c]


def test_review_gate_failure_superseded_by_newer_head_gate_status() -> None:
	rc, reason, lines, calls = _sup(_sup_green_runs() + [_sup_gate_run()], [_sup_status()])
	assert (rc, reason) == (0, "ok"), (rc, reason, lines)
	assert len(lines) == 1, lines
	line = lines[0]
	assert "outcome=superseded" in line, line
	assert f"pr=9168 head={SUP_SHA} failed_run=42736609134 check_run=7001" in line, line
	assert "status_created_at=2026-11-10T00:02:41Z" in line, line
	status_calls = _status_calls(calls)
	assert status_calls == [f"repos/owner/repo/commits/{SUP_SHA}/statuses?per_page=100"], calls


def test_review_gate_supersede_pr_9168_regression() -> None:
	"""PR #9168: the first review run's gate failed at 01:38 on a rate limit;
	re-dispatched runs posted ai-review/head-gate=success at 00:02 the next
	day. Before #9212 the merge was refused forever."""
	runs = [
		{"id": 6001, "name": "lint", "status": "completed", "conclusion": "success",
			"details_url": "https://github.com/owner/repo/actions/runs/42736600000/job/2"},
		{"id": 6002, "name": "Lint PR body for auto-close keywords against orchestrator-tracking issues",
			"status": "completed", "conclusion": "success"},
		_sup_gate_run(),
	]
	statuses = [
		_sup_status(created_at="2026-11-10T00:02:41Z", status_id=3),
		{**_sup_status("pending", created_at="2026-11-09T23:31:00Z", status_id=2)},
		{**_sup_status("success", created_at="2026-11-09T00:10:00Z", status_id=4, context="other/ctx")},
	]
	rc, reason, lines, _ = _sup(runs, statuses)
	assert (rc, reason) == (0, "ok"), (rc, reason, lines)
	assert len(lines) == 1 and "outcome=superseded" in lines[0], lines
	# Default required set: the 2-arg legacy "*" mode is covered separately.


def test_review_gate_failed_without_head_gate_status_blocks() -> None:
	rc, reason, lines, _ = _sup(_sup_green_runs() + [_sup_gate_run()], [])
	assert (rc, reason) == (1, "blocking"), (rc, reason)
	assert len(lines) == 1 and "outcome=skip reason=no_head_gate_status" in lines[0], lines


def test_review_gate_failed_head_gate_not_success_blocks() -> None:
	cases = [
		[_sup_status("pending")],
		[_sup_status("failure")],
		[_sup_status("error")],
		# An older success followed by a newer pending: the newest decides.
		[_sup_status("pending", created_at="2026-11-10T00:05:00Z", status_id=2), _sup_status(status_id=1)],
	]
	for statuses in cases:
		rc, reason, lines, _ = _sup(_sup_green_runs() + [_sup_gate_run()], statuses)
		assert (rc, reason) == (1, "blocking"), (statuses, rc, reason)
		assert len(lines) == 1 and "reason=status_not_success" in lines[0], (statuses, lines)


def test_review_gate_failed_success_not_newer_blocks() -> None:
	for created_at in ("2026-11-09T01:30:00Z", "2026-11-09T01:38:05Z"):
		rc, reason, lines, _ = _sup(_sup_green_runs() + [_sup_gate_run()], [_sup_status(created_at=created_at)])
		assert (rc, reason) == (1, "blocking"), (created_at, rc, reason)
		assert len(lines) == 1 and "reason=status_not_newer" in lines[0], (created_at, lines)


def test_review_gate_failed_success_for_other_sha_blocks() -> None:
	rc, reason, lines, _ = _sup(_sup_green_runs() + [_sup_gate_run()], [_sup_status(sha=SUP_OTHER_SHA)])
	assert (rc, reason) == (1, "blocking"), (rc, reason)
	assert len(lines) == 1 and "reason=status_sha_mismatch" in lines[0], lines


def test_review_gate_failed_unparseable_timestamp_blocks() -> None:
	rc, reason, lines, _ = _sup(_sup_green_runs() + [_sup_gate_run()], [_sup_status(created_at="yesterday")])
	assert (rc, reason) == (1, "blocking"), (rc, reason)
	assert len(lines) == 1 and "reason=unparseable_timestamp" in lines[0], lines


def test_review_gate_supersede_status_read_failed_keeps_blocking() -> None:
	rc, reason, lines, calls = _sup(_sup_green_runs() + [_sup_gate_run()], [_sup_status()], statuses_fail=True)
	assert (rc, reason) == (1, "blocking"), (rc, reason)
	assert len(lines) == 1 and "outcome=skip reason=status_read_failed" in lines[0], lines
	assert len(_status_calls(calls)) == 1, calls
	# A non-array payload is a failed read too.
	res_rc, res_reason, res_lines, _ = _sup(_sup_green_runs() + [_sup_gate_run()], None, statuses_fail=False,
		env={"STATUSES_JSON": "{}"})
	assert (res_rc, res_reason) == (1, "blocking"), (res_rc, res_reason)
	assert any("reason=status_read_failed" in ln for ln in res_lines), res_lines


def test_review_gate_passed_issues_no_statuses_read() -> None:
	rc, reason, lines, calls = _sup(_sup_green_runs() + [_sup_gate_run("success")], [_sup_status()])
	assert (rc, reason) == (0, "ok"), (rc, reason)
	assert lines == [] and _status_calls(calls) == [], (lines, calls)
	# A failed gate that is not in the required set does not block today, so
	# no statuses read either.
	rc, reason, lines, calls = _sup(_sup_green_runs() + [_sup_gate_run()], [_sup_status()],
		env={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI"})
	assert (rc, reason) == (0, "ok"), (rc, reason)
	assert lines == [] and _status_calls(calls) == [], (lines, calls)


def test_review_gate_superseded_but_other_required_check_failed_blocks() -> None:
	runs = [
		{"id": 6001, "name": "lint", "status": "completed", "conclusion": "failure"},
		_sup_gate_run(),
	]
	rc, reason, lines, _ = _sup(runs, [_sup_status()])
	assert (rc, reason) == (1, "blocking"), (rc, reason)
	assert len(lines) == 1 and "outcome=superseded" in lines[0], lines


def test_review_gate_short_head_sha_skips_without_statuses_read() -> None:
	rc, reason, lines, calls = _sup(_sup_green_runs() + [_sup_gate_run()], [_sup_status()], args='9168 "abc1234" "main"')
	assert (rc, reason) == (1, "blocking"), (rc, reason)
	assert len(lines) == 1 and "reason=short_head_sha" in lines[0], lines
	assert _status_calls(calls) == [], calls


def test_review_gate_supersede_applies_in_legacy_star_mode() -> None:
	rc, reason, lines, _ = _sup(_sup_green_runs() + [_sup_gate_run()], [_sup_status()], args=f'9168 "{SUP_SHA}"')
	assert (rc, reason) == (0, "ok"), (rc, reason, lines)
	assert len(lines) == 1 and "outcome=superseded" in lines[0], lines


def test_review_gate_supersede_drops_only_newest_failed_run() -> None:
	"""An older failed gate run next to a newer failed one keeps blocking:
	only the newest run can be superseded."""
	runs = _sup_green_runs() + [
		_sup_gate_run(check_id=7000, completed_at="2026-11-09T01:00:00Z", run_id="42736600001"),
		_sup_gate_run(check_id=7001),
	]
	rc, reason, lines, _ = _sup(runs, [_sup_status()])
	assert (rc, reason) == (1, "blocking"), (rc, reason)
	assert len(lines) == 1 and "check_run=7001" in lines[0] and "outcome=superseded" in lines[0], lines


def test_review_gate_self_run_newest_is_not_evaluated() -> None:
	"""When the newest gate run is the caller's own job it is excluded
	already; no statuses read is made for it."""
	runs = _sup_green_runs() + [_sup_gate_run(run_id="999")]
	rc, reason, lines, calls = _sup(runs, [_sup_status()], env={"PR_CHECKS_SELF_RUN_ID": "999"})
	assert (rc, reason) == (0, "ok"), (rc, reason)
	assert lines == [] and _status_calls(calls) == [], (lines, calls)


def test_review_gate_success_from_other_creator_blocks() -> None:
	"""A same-context success posted by any login other than the gate
	token's own does not relax the check (status-write is not enough)."""
	rc, reason, lines, calls = _sup(_sup_green_runs() + [_sup_gate_run()], [_sup_status(creator="mallory")])
	assert (rc, reason) == (1, "blocking"), (rc, reason)
	assert len(lines) == 1 and "outcome=skip reason=untrusted_status_creator" in lines[0], lines
	assert calls.count("user") == 1, calls


def test_review_gate_creator_login_read_failure_blocks() -> None:
	for user_json in ("", "{}", json.dumps({"login": "bad login"})):
		rc, reason, lines, _ = _sup(_sup_green_runs() + [_sup_gate_run()], [_sup_status()], user_json=user_json)
		assert (rc, reason) == (1, "blocking"), (user_json, rc, reason)
		assert len(lines) == 1 and "reason=creator_check_failed" in lines[0], (user_json, lines)


def test_review_gate_no_login_read_unless_supersede_candidate() -> None:
	"""The `user` read happens only when every other condition holds."""
	rc, reason, _, calls = _sup(_sup_green_runs() + [_sup_gate_run()], [_sup_status("pending")])
	assert (rc, reason) == (1, "blocking"), (rc, reason)
	assert "user" not in calls, calls


def test_review_gate_self_login_cached_across_polls_per_token() -> None:
	"""Repeated gate calls in one shell (the _pr_wait_for_required_checks
	polls) read `user` once per token; a failed read is not cached."""
	import tempfile

	with tempfile.TemporaryDirectory() as tmp:
		calls_log = str(Path(tmp) / "calls.log")
		Path(calls_log).write_text("")
		call = f'_pr_checks_completed {SUP_ARGS} >/dev/null 2>&1; echo "R=$?:${{PR_CHECKS_LAST_REASON}}"'
		body = "; ".join([
			f"USER_JSON='{{}}' {call}",
			call,
			call,
			f"GH_TOKEN=other-token {call}",
		])
		res = _run(
			body,
			runs_json=_page(_sup_green_runs() + [_sup_gate_run()]),
			statuses_json=json.dumps([_sup_status()]),
			calls_log=calls_log,
			user_json=json.dumps({"login": SUP_LOGIN}),
			env={**REPO_ENV},
		)
		calls = Path(calls_log).read_text().splitlines()
	results = [ln for ln in res.stdout.splitlines() if ln.startswith("R=")]
	assert results == ["R=1:blocking", "R=0:ok", "R=0:ok", "R=0:ok"], (results, res.stderr)
	# Failed read (not cached), first valid read (cached), cache hit, token switch re-read.
	assert calls.count("user") == 3, calls


def test_review_gate_supersede_context_matches_head_gate_helper() -> None:
	"""The pinned supersede context must stay equal to the context
	scripts/review_head_gate.sh posts; a drift would silently bring back the
	PR #9168 stall (it fails closed with no_head_gate_status)."""
	helper = (REPO_ROOT / "scripts" / "review_head_gate.sh").read_text(encoding="utf-8")
	assert 'REVIEW_HEAD_GATE_CONTEXT="ai-review/head-gate"' in helper
	assert 'local gate_sup_status_ctx="ai-review/head-gate"' in LIB.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Issue #10137/#10368: PR_CHECKS_LAST_BLOCKING_NAMES / _RUN_IDS name the
# check-runs the blocking count selected, from the listing already fetched.
# ---------------------------------------------------------------------------


DETAIL_ENV = {"PR_CHECKS_REPOSITORY": "o/r", "GITHUB_SERVER_URL": "https://github.com"}


def _detail(runs_json: str, args: str = '5 "abc1234" "main"', env: dict[str, str] | None = None,
		prefix: str = "") -> tuple[str, list[str], list[str]]:
	body = (
		prefix
		+ f'_pr_checks_completed {args} >/dev/null 2>&1; rc=$?; '
		'printf "%s\\n" "${rc}:${PR_CHECKS_LAST_REASON}"; '
		'printf "NAMES<%s>\\n" "${PR_CHECKS_LAST_BLOCKING_NAMES}"; '
		'printf "RUNS<%s>\\n" "${PR_CHECKS_LAST_BLOCKING_RUN_IDS}"'
	)
	res = _run(body, runs_json=runs_json, env={**DETAIL_ENV, **(env or {})})
	assert res.returncode == 0, res.stderr
	out = res.stdout
	gate = out.splitlines()[0]
	names = out[out.index("NAMES<") + 6:out.index(">\nRUNS<")]
	run_ids = out[out.index("RUNS<") + 5:out.rindex(">")]
	return gate, [n for n in names.split("\n") if n], [r for r in run_ids.split("\n") if r]


def _drun(name: str, status: str, conclusion: str | None, run_id: str = "700", check_id: int = 1,
		url: str | None = None) -> dict:
	return {"id": check_id, "name": name, "status": status, "conclusion": conclusion,
		"details_url": url if url is not None else f"https://github.com/o/r/actions/runs/{run_id}/job/{check_id}"}


def test_blocking_detail_names_the_blocking_required_checks() -> None:
	runs = _page([
		_drun("CI", "completed", "failure", "701", 1),
		_drun("Security CodeQL", "completed", "failure", "702", 2),
		_drun("lint", "completed", "success", "703", 3),
	])
	gate, names, run_ids = _detail(runs)
	assert gate == "1:blocking", gate
	assert names == ["CI:failure"], names
	assert run_ids == ["701:failure"], run_ids


def test_blocking_detail_in_star_mode_lists_every_blocking_run() -> None:
	runs = _page([
		_drun("CI", "completed", "success", "701", 1),
		_drun("advisory", "completed", "timed_out", "702", 2),
		_drun("running", "in_progress", None, "703", 3),
	])
	gate, names, run_ids = _detail(runs, args='5 "abc1234"')
	assert gate == "1:blocking", gate
	assert sorted(names) == ["advisory:timed_out", "running:in_progress"], names
	assert sorted(run_ids) == ["702:timed_out", "703:in_progress"], run_ids


def test_blocking_detail_excludes_self_run_and_superseded_cancelled() -> None:
	runs = _page([
		_drun("review / codex-agent", "in_progress", None, "999", 1),
		_drun("CI", "completed", "cancelled", "701", 2),
		_drun("CI", "completed", "success", "701", 3),
		_drun("review / gate", "completed", "cancelled", "705", 4),
	])
	gate, names, run_ids = _detail(runs, env={"PR_CHECKS_SELF_RUN_ID": "999", "ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI,review / gate"})
	assert gate == "1:blocking", gate
	assert names == ["review / gate:cancelled"], names
	assert run_ids == ["705:cancelled"], run_ids


def test_blocking_detail_run_id_is_none_outside_this_repository() -> None:
	runs = _page([
		_drun("CI", "completed", "failure", check_id=1, url="https://github.com/evil/other/actions/runs/123/job/1"),
		_drun("lint", "completed", "failure", check_id=2, url="https://ci.example.com/build/9"),
		_drun("pr-body-lint", "completed", "failure", check_id=3, url="https://github.com/o/r/actions/runs/88x/job/3"),
		_drun("review / gate", "completed", "failure", "444", 4),
	])
	gate, names, run_ids = _detail(runs)
	assert gate == "1:blocking", gate
	assert len(names) == 4, names
	assert sorted(run_ids) == ["444:failure", "none:failure", "none:failure", "none:failure"], run_ids


def test_blocking_detail_strips_control_characters_from_names() -> None:
	runs = _page([_drun("CI\njudge_skip_reason=x", "completed", "failure", "701", 1)])
	_, names, _ = _detail(runs, env={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI\njudge_skip_reason=x"})
	assert names == ["CI judge_skip_reason=x:failure"], names


def test_blocking_detail_line_count_matches_the_blocking_count() -> None:
	runs = _page([
		_drun("CI", "completed", "failure", "701", 1),
		_drun("lint", "completed", "cancelled", "702", 2),
		_drun("pending-x", "queued", None, "703", 3),
		_drun("advisory", "completed", "failure", "704", 4),
	])
	res = _run(
		'_pr_checks_completed 5 "abc1234" "main"; '
		'printf "LINES=%s\\n" "$(printf "%s\\n" "${PR_CHECKS_LAST_BLOCKING_NAMES}" | grep -c .)"',
		runs_json=runs,
		env=DETAIL_ENV,
	)
	assert res.returncode == 0, res.stderr
	count = [ln for ln in res.stdout.splitlines() if "blocking required check-run(s)" in ln]
	assert count, res.stdout
	blocking = int(count[0].split(" has ")[1].split(" ")[0])
	lines = int([ln for ln in res.stdout.splitlines() if ln.startswith("LINES=")][0].split("=")[1])
	assert blocking == lines == 3, (blocking, lines)


def test_blocking_detail_leaves_out_a_failed_copilot_review_for_callers_without_a_base_ref() -> None:
	"""#12790: the legacy count drops a completed Copilot review; the detail
	lines must drop it too, so they still equal the count."""
	runs = _page([
		_drun("copilot-pull-request-reviewer", "completed", "failure", "801", 1),
		_drun("ruff-exception-gate", "completed", "failure", "802", 2),
	])
	gate, names, run_ids = _detail(runs, args='5 "abc1234"')
	assert gate == "1:blocking", gate
	assert names == ["ruff-exception-gate:failure"], names
	assert run_ids == ["802:failure"], run_ids
	# An explicit "*" with a base ref still names every failed run.
	gate, names, _ = _detail(runs, env={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "*"})
	assert gate == "1:blocking", gate
	assert sorted(names) == ["copilot-pull-request-reviewer:failure", "ruff-exception-gate:failure"], names


def test_blocking_detail_is_reset_on_entry_and_early_returns() -> None:
	stale = 'PR_CHECKS_LAST_BLOCKING_NAMES="old:failure"; PR_CHECKS_LAST_BLOCKING_RUN_IDS="1:failure"; '
	gate, names, run_ids = _detail("{}", prefix=stale)
	assert gate == "1:query_failed" and names == [] and run_ids == [], (gate, names, run_ids)
	gate, names, run_ids = _detail(_page([_drun("CI", "completed", "success")]), prefix=stale)
	assert gate == "0:ok" and names == [] and run_ids == [], (gate, names, run_ids)
	gate, names, run_ids = _detail(_page([_drun("CI", "completed", "failure")]), prefix=stale,
		env={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": ""})
	assert gate == "0:allow_all" and names == [] and run_ids == [], (gate, names, run_ids)


def test_blocking_detail_jq_failure_fails_open_without_changing_the_gate() -> None:
	runs = _page([_drun("CI", "completed", "failure", "701", 1)])
	gate, names, run_ids = _detail(runs, prefix=
		'_pr_checks_blocking_detail() { return 1; }; ')
	assert gate == "1:blocking" and names == [] and run_ids == [], (gate, names, run_ids)



# Issue #11000: PR_CHECKS_LAST_BLOCKING_JOB_IDS (additive) gives the
# review-blocked judge's base sync the job ids, from the same listing.


def _job_ids(runs_json: str, args: str = '5 "abc1234" "main"', env: dict[str, str] | None = None,
		prefix: str = "") -> tuple[str, list[str], list[str], list[str]]:
	body = (
		prefix
		+ f'_pr_checks_completed {args} >/dev/null 2>&1; rc=$?; '
		'printf "%s\\n" "${rc}:${PR_CHECKS_LAST_REASON}"; '
		'printf "NAMES<%s>\\n" "${PR_CHECKS_LAST_BLOCKING_NAMES}"; '
		'printf "RUNS<%s>\\n" "${PR_CHECKS_LAST_BLOCKING_RUN_IDS}"; '
		'printf "JOBS<%s>\\n" "${PR_CHECKS_LAST_BLOCKING_JOB_IDS}"'
	)
	res = _run(body, runs_json=runs_json, env={**DETAIL_ENV, **(env or {})})
	assert res.returncode == 0, res.stderr
	out = res.stdout

	def field(name: str, nxt: str | None) -> list[str]:
		start = out.index(f"{name}<") + len(name) + 1
		end = out.index(f">\n{nxt}<") if nxt else out.rindex(">")
		return [line for line in out[start:end].split("\n") if line]

	return out.splitlines()[0], field("NAMES", "RUNS"), field("RUNS", "JOBS"), field("JOBS", None)


def test_blocking_detail_job_ids_follow_the_names_order() -> None:
	runs = _page([
		_drun("tests (1)", "completed", "failure", "701", 11),
		_drun("CI", "completed", "failure", "701", 12),
		_drun("ext", "completed", "failure", check_id=13, url="https://ci.example.com/build/9"),
		_drun("other-repo", "completed", "failure", check_id=14, url="https://github.com/evil/other/actions/runs/1/job/99"),
		_drun("run-only", "completed", "failure", check_id=15, url="https://github.com/o/r/actions/runs/702"),
	])
	gate, names, run_ids, job_ids = _job_ids(runs, args='5 "abc1234"')
	assert gate == "1:blocking", gate
	assert len(names) == len(run_ids) == len(job_ids) == 5, (names, run_ids, job_ids)
	by_name = dict(zip([n.rsplit(":", 1)[0] for n in names], job_ids))
	assert by_name == {"tests (1)": "11:failure", "CI": "12:failure", "ext": "none:failure",
		"other-repo": "none:failure", "run-only": "none:failure"}, by_name


def test_blocking_detail_job_ids_reset_on_entry_and_early_returns() -> None:
	stale = 'PR_CHECKS_LAST_BLOCKING_JOB_IDS="9:failure"; '
	gate, _, _, job_ids = _job_ids("{}", prefix=stale)
	assert gate == "1:query_failed" and job_ids == [], (gate, job_ids)
	gate, _, _, job_ids = _job_ids(_page([_drun("CI", "completed", "success")]), prefix=stale)
	assert gate == "0:ok" and job_ids == [], (gate, job_ids)
	gate, _, _, job_ids = _job_ids(_page([_drun("CI", "completed", "failure")]), prefix=stale,
		env={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": ""})
	assert gate == "0:allow_all" and job_ids == [], (gate, job_ids)


def main() -> int:
	test_funcs = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
	passed = skipped = failed = 0
	for func in test_funcs:
		try:
			func()
			print(f"  PASS  {func.__name__}")
			passed += 1
		except unittest.SkipTest as exc:
			print(f"  SKIP  {func.__name__}: {exc}")
			skipped += 1
		except Exception as exc:  # noqa: BLE001
			print(f"  FAIL  {func.__name__}: {exc}")
			failed += 1
	print(f"\n{passed} passed, {skipped} skipped, {failed} failed")
	return 1 if failed else 0


if __name__ == "__main__":
	raise SystemExit(main())
