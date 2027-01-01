#!/usr/bin/env python3
"""Merge-base freshness gate (scripts/pr_checks_lib.sh, operator decision Q35: A).

PR #6741 merged on 2026-10-09 with check-runs from the previous day; #6549
had meanwhile changed the code its new tests exercised, and `main` CI went
red. The gate re-validates a green PR only when the base gained commits that
touch a file the PR also touches: it requests GitHub's update-branch merge
(which fires `synchronize`, so CI and review run on the combined tree) and
tells the caller to skip the merge this round. Every other case (base
unchanged, base commits on other files, gate disabled, API failure) lets the
merge proceed as before.

These tests source the shipped library with stubbed `gh_retry`/`_safe_gh_jq`
transports, the same pattern as tests/test_pr_checks_lib_required_filter.py.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
# The gate's run: body may live in a review_autofix_step_*.sh script (§24);
# read the workflow with those bodies inlined again.
from review_autofix_step_scripts import expanded_review_autofix_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
LIB = REPO_ROOT / "scripts" / "pr_checks_lib.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"
POLLER = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
ENABLE_AUTO_MERGE = REPO_ROOT / "scripts" / "review_enable_auto_merge.sh"
RB_JUDGE = REPO_ROOT / "scripts" / "review_rb_judge.sh"

HEAD = "a" * 40


def _compare(ahead_by: int, files: list[str], commits: list[str] | None = None) -> str:
	payload: dict = {"ahead_by": ahead_by, "behind_by": 3, "files": [{"filename": f} for f in files]}
	if commits is not None:
		payload["commits"] = [{"sha": sha} for sha in commits]
	return json.dumps(payload)


def _pr_files(files: list[str]) -> str:
	# Production `--paginate --slurp` shape: an array of pages, each an array.
	return json.dumps([[{"filename": f} for f in files]])


def _run(body: str, *, compare_json: str = "", pr_files_json: str = "{}", pr_json: str = "{}",
		update_rc: int = 0, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
	if shutil.which("jq") is None:
		raise unittest.SkipTest("jq binary not available in test environment")
	preamble = f"""
set -uo pipefail
gh_retry() {{ "$@"; }}
_safe_gh_jq() {{
  printf '%s\\n' "$*" >> "${{CALL_LOG}}"
  case "$*" in
    *"/update-branch"*) return "${{UPDATE_RC}}" ;;
    *"/compare/"*) [ -n "${{COMPARE_JSON}}" ] || return 1; printf '%s' "${{COMPARE_JSON}}" ;;
    *"/files"*) printf '%s' "${{PR_FILES_JSON}}" ;;
    *"/actions/workflows/test-and-mark-stable.yml/runs"*) [ -n "${{GATE_RUNS_JSON}}" ] || return 1; printf '%s' "${{GATE_RUNS_JSON}}" ;;
    *"/pulls/"*) printf '%s' "${{PR_JSON}}" ;;
    *) printf '%s' '{{}}' ;;
  esac
}}
source {str(LIB)!r}
"""
	call_log = Path(os.environ.get("TMPDIR", "/tmp")) / f"pr_base_freshness_calls_{os.getpid()}.log"
	if call_log.exists():
		call_log.unlink()
	full_env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"PYTHONDONTWRITEBYTECODE": "1",
		"PR_CHECKS_REPOSITORY": "owner/repo",
		"COMPARE_JSON": compare_json,
		"PR_FILES_JSON": pr_files_json,
		"PR_JSON": pr_json,
		"UPDATE_RC": str(update_rc),
		"CALL_LOG": str(call_log),
		# Release-gate merge hold (issue #10344): no gate run by default.
		"GATE_RUNS_JSON": json.dumps({"workflow_runs": []}),
		# Keep the post-update head poll to one short read in tests.
		"MERGE_BASE_SYNC_HEAD_POLL_ATTEMPTS": "1",
		"MERGE_BASE_SYNC_HEAD_POLL_SECONDS": "1",
	}
	if env:
		full_env.update(env)
	res = subprocess.run(["bash", "-c", preamble + body], env=full_env, capture_output=True, text=True, timeout=60)
	res.calls = call_log.read_text().splitlines() if call_log.exists() else []  # type: ignore[attr-defined]
	return res


def _gate(**kw) -> tuple[int, str, list[str]]:
	args = kw.pop("args", f"7 {HEAD} main")
	body = f'_pr_base_fresh_for_merge {args}; rc=$?; printf "%s\\n" "rc=${{rc}}"'
	res = _run(body, **kw)
	assert res.returncode == 0, res.stderr
	rc = int([line for line in res.stdout.splitlines() if line.startswith("rc=")][-1][3:])
	return rc, res.stdout + res.stderr, res.calls  # type: ignore[attr-defined]


class FreshnessOutcomes(unittest.TestCase):
	def test_base_unchanged_is_fresh_and_merges(self) -> None:
		rc, out, calls = _gate(compare_json=_compare(0, []), pr_files_json=_pr_files(["a.py"]))
		self.assertEqual(rc, 0)
		self.assertIn("outcome=fresh", out)
		# Issue #10612: the `.claude` live-copy hold adds no read either: it is
		# exempt outside CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY.
		self.assertFalse(any("/files" in c for c in calls), "no PR-files read when the base did not move")
		self.assertFalse(any("/update-branch" in c for c in calls))

	def test_base_commits_on_other_files_are_clean_and_merge(self) -> None:
		rc, out, calls = _gate(compare_json=_compare(2, ["docs/x.md", "scripts/other.sh"]),
			pr_files_json=_pr_files(["scripts/mine.sh", "tests/test_mine.py"]))
		self.assertEqual(rc, 0)
		self.assertIn("outcome=clean", out)
		self.assertIn("behind_by=2", out)
		self.assertFalse(any("/update-branch" in c for c in calls))

	def test_overlap_requests_branch_update_and_defers(self) -> None:
		"""The #6741 shape: the base changed a file the PR also changes."""
		rc, out, calls = _gate(compare_json=_compare(5, ["scripts/orchestrate_poll_process.sh", "tests/test_orchestrate_poll_process.py"]),
			pr_files_json=_pr_files(["tests/test_orchestrate_poll_process.py"]))
		self.assertEqual(rc, 1)
		self.assertIn("outcome=overlap", out)
		self.assertIn("overlap=tests/test_orchestrate_poll_process.py", out)
		self.assertIn("MERGE_BASE_SYNC pr=7 head_sha=" + HEAD + " action=update_branch outcome=accepted", out)
		update_calls = [c for c in calls if "/update-branch" in c]
		self.assertEqual(len(update_calls), 1)
		self.assertIn(f"expected_head_sha={HEAD}", update_calls[0])
		self.assertIn("-X PUT", update_calls[0])

	def test_rename_counts_under_both_names(self) -> None:
		compare = json.dumps({"ahead_by": 1, "files": [{"filename": "new/name.py", "previous_filename": "old/name.py"}]})
		rc, out, _ = _gate(compare_json=compare, pr_files_json=_pr_files(["old/name.py"]))
		self.assertEqual(rc, 1)
		self.assertIn("overlap=old/name.py", out)

	def test_failed_branch_update_still_defers(self) -> None:
		rc, out, _ = _gate(compare_json=_compare(1, ["a.py"]), pr_files_json=_pr_files(["a.py"]), update_rc=1)
		self.assertEqual(rc, 1)
		self.assertIn("action=update_branch outcome=failed", out)

	def test_truncated_base_diff_counts_as_overlap(self) -> None:
		rc, out, calls = _gate(compare_json=_compare(40, [f"f{i}.py" for i in range(300)]), pr_files_json=_pr_files(["zzz.py"]))
		self.assertEqual(rc, 1)
		self.assertIn("reason=base_diff_truncated", out)
		# Issue #10612: the `.claude` live-copy hold adds no read either: it is
		# exempt outside CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY.
		self.assertFalse(any("/files" in c for c in calls), "no PR-files read when the base diff is already too large to prove anything")

	# Security-pass finding merge-freshness-unknown-proceeds: an unverifiable
	# freshness result defers the merge (no branch update is requested).
	def test_api_failure_is_unknown_and_defers(self) -> None:
		rc, out, calls = _gate(compare_json="")
		self.assertEqual(rc, 1)
		self.assertIn("outcome=unknown reason=compare_failed action=defer", out)
		self.assertIn("::warning::", out)
		self.assertFalse(any("/update-branch" in c for c in calls))

	def test_pr_files_failure_is_unknown_and_defers(self) -> None:
		rc, out, calls = _gate(compare_json=_compare(1, ["a.py"]), pr_files_json="{}")
		self.assertEqual(rc, 1)
		self.assertIn("reason=pr_files_failed action=defer", out)
		self.assertFalse(any("/update-branch" in c for c in calls))

	def test_head_and_base_are_resolved_from_the_pr_when_omitted(self) -> None:
		pr_json = json.dumps({"head": {"sha": HEAD}, "base": {"ref": "release/v1"}})
		rc, out, calls = _gate(args='7 "" ""', pr_json=pr_json, compare_json=_compare(1, ["a.py"]), pr_files_json=_pr_files(["a.py"]))
		self.assertEqual(rc, 1)
		self.assertTrue(any(c.endswith("repos/owner/repo/pulls/7") for c in calls))
		self.assertTrue(any(f"/compare/{HEAD}...release/v1" in c for c in calls))

	def test_unresolvable_head_is_unknown_and_defers(self) -> None:
		rc, out, calls = _gate(args='7 "" ""', pr_json="{}")
		self.assertEqual(rc, 1)
		self.assertIn("reason=unresolved_head_or_base action=defer", out)
		self.assertFalse(any("/compare/" in c for c in calls))
		self.assertFalse(any("/update-branch" in c for c in calls))


class Switch(unittest.TestCase):
	def test_disabled_values_skip_every_read(self) -> None:
		for value in ("false", "0", "off", "no", "FALSE"):
			with self.subTest(value=value):
				rc, out, calls = _gate(compare_json=_compare(1, ["a.py"]), pr_files_json=_pr_files(["a.py"]),
					env={"MERGE_BASE_FRESHNESS_ENABLED": value})
				self.assertEqual(rc, 0)
				self.assertIn("outcome=disabled", out)
				self.assertEqual(calls, [])

	def test_enabled_spellings(self) -> None:
		for value in ("true", "1", "yes", "on", "TRUE"):
			with self.subTest(value=value):
				rc, out, _ = _gate(compare_json=_compare(1, ["a.py"]), pr_files_json=_pr_files(["a.py"]),
					env={"MERGE_BASE_FRESHNESS_ENABLED": value})
				self.assertEqual(rc, 1)

	def test_unset_defaults_to_enabled(self) -> None:
		rc, _, _ = _gate(compare_json=_compare(1, ["a.py"]), pr_files_json=_pr_files(["a.py"]))
		self.assertEqual(rc, 1)


class Wiring(unittest.TestCase):
	"""Every merge path consults the gate before it enables or performs a merge."""

	def test_review_enable_auto_merge_defers_on_overlap(self) -> None:
		text = ENABLE_AUTO_MERGE.read_text(encoding="utf-8")
		self.assertIn('source "${SCRIPT_DIR}/pr_checks_lib.sh"', text)
		gate_at = text.index('_pr_base_fresh_for_merge "${PR_NUMBER}" "${INITIAL_HEAD_SHA}" "${_orch_pr_base_ref}"')
		squash_at = text.index('--squash --auto --match-head-commit "${INITIAL_HEAD_SHA}"')
		merge_commit_at = text.index('--merge --auto --match-head-commit "${INITIAL_HEAD_SHA}"')
		self.assertLess(gate_at, merge_commit_at)
		self.assertLess(gate_at, squash_at)
		self.assertIn("action=defer reason=$(base_freshness_defer_reason)", text)
		self.assertIn('echo "base_moved_overlap"', text)
		self.assertIn('echo "base_freshness_unknown"', text)

	def test_review_rb_judge_gates_both_merge_sites(self) -> None:
		text = RB_JUDGE.read_text(encoding="utf-8")
		# Merge-lease Phase 4 (#10198): the gated call carries the inline caller
		# flag and falls back to _pr_base_sync_inline_merge on the update head.
		self.assertEqual(text.count('if ! { PR_CHECKS_REPOSITORY="${REPOSITORY}" PR_BASE_SYNC_INLINE_CALLER=true _pr_base_fresh_for_merge "${PR_NUMBER}" "${RB_JUDGED_HEAD_SHA}" "${PR_BASE_REF:-}" || { type _pr_base_sync_inline_merge >/dev/null 2>&1 && '), 2)
		# The transient-retry helper (#8524) repeats the head-bound merge call
		# before the case block; it only runs after a gated site failed, so
		# count the merge sites in the case block only.
		case_text = text[text.index("# END rb-judge merge error capture (#7659)") :]
		sites = case_text.split('"${RB_MERGE_METHOD_FLAG:---squash}" --auto --match-head-commit "${RB_JUDGED_HEAD_SHA}"')[:-1]
		self.assertEqual(len(sites), 2)
		# 1600: the merge-lease `lease_wait` branch (2026-11-17) sits between
		# the post-wait gate and the merge call. 2000: the #9939 blocked-merge
		# guard comment and RB_SYNC_MERGE_DEFERRED reset sit there too. 2400:
		# the open-PR guard branch (#10260) sits there as well.
		for site in sites:
			self.assertIn("_pr_base_fresh_for_merge", site[-2400:])
		# Each call to the retry helper follows its site's gate.
		retry_calls = list(re.finditer(r"\|\| rb_judge_merge_retry_transient (?:auto|direct) (?:merge|terminal|sync); then", case_text))
		self.assertEqual(len(retry_calls), 3)
		# 3400: the security follow-up guard branch (#9671) sits between the
		# sync site's freshness gate and its merge call.
		# The #9939 blocked-merge guard and its deferral branch sit there too
		# (3756 chars with both); 4000 covers the two together.
		# 4200: the #9987 `lease_wait` branch (judge-decision mark) sits there too.
		# 4600: all three together (4357 chars).
		# 5200: the merge-lease Phase 4 inline-merge fallback (#10198) lengthens
		# the gated line itself by about 400 chars.
		# 6400: the open-PR guard branch (#10260) sits between the sync
		# site's freshness gate and its merge call (about 900 chars).
		for call in retry_calls:
			self.assertIn("_pr_base_fresh_for_merge", case_text[max(0, call.start() - 6400):call.start()])
		# merge_with_followup's synchronous merge is gated too.
		self.assertIn('_pr_base_fresh_for_merge "${PR_NUMBER}" "${RB_JUDGED_HEAD_SHA}" "${PR_BASE_REF}" || { type _pr_base_sync_inline_merge', text)

	def test_poller_gates_its_direct_merge_sites(self) -> None:
		text = POLLER.read_text(encoding="utf-8")
		self.assertIn('_pr_base_fresh_for_merge "${PW_PR}" "${_pw_head_sha}"', text)
		self.assertIn('_pr_base_fresh_for_merge "${merge_pr}"', text)
		self.assertIn('_pr_base_fresh_for_merge "${RB_PR}" "${_rb_merge_sha}" "${_rb_merge_base}"', text)
		# Review-blocked force-merge, no-fix and merge_with_followup paths.
		self.assertIn('_pr_base_fresh_for_merge "${RB_PR}" "${_rb_fm_sha}" "${_rb_fm_base}"', text)
		self.assertIn('_pr_base_fresh_for_merge "${RB_PR}" "${_rb_nofix_sha}" "${_rb_nofix_base}"', text)
		self.assertIn('_pr_base_fresh_for_merge "${RB_PR}" "${_rb_mwf_sha}" "${_rb_mwf_base}"', text)
		self.assertIn("type _pr_base_fresh_for_merge >/dev/null 2>&1", text)

	def test_deterministic_skip_merge_job_gates_both_auto_merge_calls(self) -> None:
		text = expanded_review_autofix_text()
		job = text.split("  deterministic-skip-merge:", 1)[1].split("\n  claude-fixer-auto-merge:", 1)[0]
		self.assertIn("path: .codex-freshness-src", job)
		self.assertIn("scripts/pr_checks_lib.sh", job)
		self.assertIn('[ "$(git -C .codex-freshness-src rev-parse HEAD 2>/dev/null)" = "${REVIEW_SUPPORT_SHA:-}" ]', job)
		# Issue #12869: both calls wait and read again after an `unknown` read.
		self.assertEqual(job.count('if ! PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS="${DET_SKIP_FRESHNESS_UNKNOWN_RETRY_DELAYS}" PR_BASE_SYNC_INLINE_CALLER=true _pr_base_fresh_for_merge "${PR_NUMBER}" "${PR_HEAD_SHA}" "" && ! { type _pr_base_sync_inline_merge >/dev/null 2>&1 && '), 2)
		self.assertIn("MERGE_BASE_FRESHNESS_ENABLED: ${{ vars.MERGE_BASE_FRESHNESS_ENABLED || 'true' }}", job)

	def test_codex_agent_auto_merge_step_passes_the_variable(self) -> None:
		text = WORKFLOW.read_text(encoding="utf-8")
		step = text.split("- name: Enable auto-merge on PR", 1)[1].split("- name: ", 1)[0]
		self.assertIn("MERGE_BASE_FRESHNESS_ENABLED: ${{ vars.MERGE_BASE_FRESHNESS_ENABLED || 'true' }}", step)


class FreshnessTruncatedPrFiles(unittest.TestCase):
	def test_capped_pr_file_list_counts_as_overlap(self) -> None:
		rc, out, _ = _gate(compare_json=_compare(1, ["base_only.py"]), pr_files_json=_pr_files([f"p{i}.py" for i in range(3000)]))
		self.assertEqual(rc, 1)
		self.assertIn("reason=pr_files_truncated", out)


# ---------------------------------------------------------------------------
# Required-checks wait before `gh pr merge --auto` (same library).
# ---------------------------------------------------------------------------

def _runs(*entries: tuple[str, str, str]) -> str:
	"""Production --paginate --slurp shape: an array of page objects."""
	return json.dumps([{"check_runs": [
		{"name": name, "status": status, "conclusion": conclusion or None, "details_url": "https://github.com/o/r/actions/runs/999/job/1"}
		for name, status, conclusion in entries
	]}])


def _wait(runs_sequence: list[str], *, max_minutes: str = "1", poll: str = "1", env: dict[str, str] | None = None,
		ci_runs_sequence: list[str] | None = None, base: str = "main") -> tuple[int, str]:
	"""Each check-runs read returns the next fixture; the last one repeats.

	ci_runs_sequence does the same for the actions/runs?head_sha= read.
	"""
	if shutil.which("jq") is None:
		raise unittest.SkipTest("jq binary not available in test environment")
	seq_file = Path(os.environ.get("TMPDIR", "/tmp")) / f"pr_checks_wait_seq_{os.getpid()}.json"
	seq_file.write_text(json.dumps(runs_sequence), encoding="utf-8")
	counter = Path(os.environ.get("TMPDIR", "/tmp")) / f"pr_checks_wait_n_{os.getpid()}"
	counter.write_text("0", encoding="utf-8")
	ci_seq_file = Path(os.environ.get("TMPDIR", "/tmp")) / f"pr_checks_wait_ci_seq_{os.getpid()}.json"
	ci_seq_file.write_text(json.dumps(ci_runs_sequence or [json.dumps({"workflow_runs": []})]), encoding="utf-8")
	ci_counter = Path(os.environ.get("TMPDIR", "/tmp")) / f"pr_checks_wait_ci_n_{os.getpid()}"
	ci_counter.write_text("0", encoding="utf-8")
	preamble = f"""
set -uo pipefail
gh_retry() {{ "$@"; }}
_safe_gh_jq() {{
  case "$*" in
    *"/protection"*) printf '%s' '' ;;
    *"/check-runs"*)
      n="$(cat "{counter}")"; printf '%s' "$((n + 1))" > "{counter}"
      jq -r --argjson n "${{n}}" '.[ ([$n, (length - 1)] | min) ]' "{seq_file}" ;;
    *"/actions/runs?head_sha="*)
      n="$(cat "{ci_counter}")"; printf '%s' "$((n + 1))" > "{ci_counter}"
      jq -r --argjson n "${{n}}" '.[ ([$n, (length - 1)] | min) ]' "{ci_seq_file}" ;;
    *) printf '%s' '{{}}' ;;
  esac
}}
source {str(LIB)!r}
_pr_wait_for_required_checks 7 {HEAD} {shlex.quote(base)} {max_minutes}; rc=$?
printf 'rc=%s outcome=%s\\n' "${{rc}}" "${{PR_CHECKS_WAIT_OUTCOME}}"
"""
	full_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PR_CHECKS_REPOSITORY": "owner/repo",
		"AUTO_MERGE_CHECKS_POLL_SECONDS": poll, "GITHUB_RUN_ID": "4242", "PYTHONDONTWRITEBYTECODE": "1",
		# Back-off off (cap = base): these fixtures pin per-poll timing;
		# tests/test_pr_checks_lib_wait_backoff.py covers the back-off (#9926).
		"AUTO_MERGE_CHECKS_POLL_MAX_SECONDS": poll}
	full_env.update(env or {})
	res = subprocess.run(["bash", "-c", preamble], env=full_env, capture_output=True, text=True, timeout=120)
	assert res.returncode == 0, res.stderr
	last = [line for line in res.stdout.splitlines() if line.startswith("rc=")][-1]
	return int(last.split()[0][3:]), res.stdout


def _ci_runs(*entries: tuple) -> str:
	"""actions/runs?head_sha= shape: workflow name, status, run id[, conclusion]."""
	return json.dumps({"workflow_runs": [
		{"name": e[0], "status": e[1], "id": e[2], "conclusion": e[3] if len(e) > 3 else None} for e in entries
	]})


GREEN = _runs(("CI", "completed", "success"), ("lint", "completed", "success"), ("review / gate", "completed", "success"))
RED = _runs(("CI", "completed", "failure"), ("lint", "completed", "success"), ("review / gate", "completed", "success"))
RUNNING = _runs(("CI", "in_progress", ""), ("lint", "completed", "success"), ("review / gate", "completed", "success"))
EMPTY = json.dumps([{"check_runs": []}])
RUNNING_SELF_ONLY = json.dumps([{"check_runs": [
	{"name": "CI", "status": "completed", "conclusion": "success", "details_url": "https://github.com/o/r/actions/runs/999/job/1"},
	{"name": "review / codex-agent", "status": "in_progress", "conclusion": None, "details_url": "https://github.com/o/r/actions/runs/4242/job/7"},
]}])


class RequiredChecksWait(unittest.TestCase):
	def test_green_required_set_returns_immediately(self) -> None:
		rc, out = _wait([GREEN])
		self.assertEqual(rc, 0)
		self.assertIn("outcome=ok waited_s=0", out)

	def test_settled_failure_refuses_without_waiting(self) -> None:
		rc, out = _wait([RED])
		self.assertEqual(rc, 1)
		self.assertIn("outcome=failed waited_s=0 pending=0", out)

	def test_pending_then_green_waits_and_proceeds(self) -> None:
		rc, out = _wait([RUNNING, RUNNING, GREEN])
		self.assertEqual(rc, 0)
		self.assertIn("still running; waiting 1s", out)
		self.assertIn("outcome=ok waited_s=2", out)

	def test_pending_then_failure_refuses(self) -> None:
		rc, out = _wait([RUNNING, RED])
		self.assertEqual(rc, 1)
		self.assertIn("outcome=failed waited_s=1", out)

	def test_budget_exhausted_times_out(self) -> None:
		rc, out = _wait([RUNNING], max_minutes="0")
		self.assertEqual(rc, 1)
		self.assertIn("outcome=timeout waited_s=0 pending=1", out)

	def test_own_run_never_counts_as_pending(self) -> None:
		rc, out = _wait([RUNNING_SELF_ONLY])
		self.assertEqual(rc, 0)
		self.assertIn("outcome=ok", out)

	def test_query_failure_refuses_once_the_budget_is_spent(self) -> None:
		rc, out = _wait(["{}"], max_minutes="0")
		self.assertEqual(rc, 1)
		self.assertIn("outcome=query_failed", out)

	def test_transient_query_failure_is_retried(self) -> None:
		rc, out = _wait(["{}", GREEN])
		self.assertEqual(rc, 0)
		self.assertIn("outcome=ok waited_s=1", out)

	def test_no_registered_check_runs_waits_for_ci_to_register(self) -> None:
		"""A fresh push with no check-runs yet must not read as green."""
		rc, out = _wait([EMPTY, RUNNING, RED])
		self.assertEqual(rc, 1)
		self.assertIn("no check-runs registered", out)
		self.assertIn("outcome=failed waited_s=2", out)

	def test_no_check_runs_at_all_proceeds_after_the_grace(self) -> None:
		rc, out = _wait([EMPTY])
		self.assertEqual(rc, 0)
		self.assertIn("outcome=ok waited_s=2", out)

	def test_queued_ci_run_keeps_waiting_until_it_completes(self) -> None:
		"""A fast check already passed but CI's run is still queued: do not read the head as green."""
		queued = _ci_runs(("CI", "queued", 101))
		done = _ci_runs(("CI", "completed", 101))
		rc, out = _wait([GREEN], ci_runs_sequence=[queued, queued, done])
		self.assertEqual(rc, 0, out)
		self.assertIn("1 CI workflow run(s) on", out)
		self.assertIn("outcome=ok", out)

	def test_ci_run_that_never_completes_times_out(self) -> None:
		rc, out = _wait([GREEN], max_minutes="0", ci_runs_sequence=[_ci_runs(("CI", "in_progress", 101))])
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=timeout", out)
		self.assertIn("reason=ci_run_pending", out)

	def test_unlisted_workflows_and_the_own_run_do_not_wait(self) -> None:
		runs = _ci_runs(("Security audit", "in_progress", 101), ("CI", "in_progress", 4242))
		rc, out = _wait([GREEN], ci_runs_sequence=[runs])
		self.assertEqual(rc, 0, out)
		self.assertNotIn("CI workflow run(s)", out)

	def test_wait_workflows_can_be_disabled_or_renamed(self) -> None:
		runs = _ci_runs(("Build", "queued", 101))
		rc, out = _wait([GREEN], ci_runs_sequence=[runs], env={"AUTO_MERGE_WAIT_WORKFLOWS": "none"})
		self.assertEqual(rc, 0, out)
		rc, out = _wait([GREEN], max_minutes="0", ci_runs_sequence=[runs], env={"AUTO_MERGE_WAIT_WORKFLOWS": "Build, CI"})
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=ci_run_pending", out)

	def test_wait_workflow_names_match_case_insensitively(self) -> None:
		runs = _ci_runs(("CI", "queued", 101))
		rc, out = _wait([GREEN], max_minutes="0", ci_runs_sequence=[runs], env={"AUTO_MERGE_WAIT_WORKFLOWS": "ci"})
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=ci_run_pending", out)

	def test_ci_run_cancelled_before_its_jobs_refuses(self) -> None:
		"""A queued CI run cancelled before any job started leaves no check-runs: not green."""
		runs = _ci_runs(("CI", "completed", 101, "cancelled"))
		rc, out = _wait([GREEN], ci_runs_sequence=[runs])
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=failed", out)
		self.assertIn("reason=ci_run_cancelled", out)

	def test_cancelled_run_superseded_by_a_finished_run_proceeds(self) -> None:
		runs = _ci_runs(("CI", "completed", 101, "cancelled"), ("CI", "completed", 102, "success"))
		rc, out = _wait([GREEN], ci_runs_sequence=[runs])
		self.assertEqual(rc, 0, out)

	def test_failed_runs_read_falls_back_to_the_check_runs(self) -> None:
		rc, out = _wait([GREEN], ci_runs_sequence=["not json"])
		self.assertEqual(rc, 0, out)

	def test_allow_all_sentinel_proceeds(self) -> None:
		rc, out = _wait([RED], env={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": ""})
		self.assertEqual(rc, 0)
		self.assertIn("outcome=allow_all", out)


THIS_REPO = {"PR_CHECKS_REPOSITORY": "shubhodeep1/coding-workflows"}
NO_LINT = _runs(("CI", "completed", "success"), ("review / gate", "completed", "success"))
LINT_RUNNING = _runs(("CI", "completed", "success"), ("lint", "in_progress", ""), ("review / gate", "completed", "success"))
CI_DONE = [json.dumps({"workflow_runs": [{"name": "CI", "status": "completed", "conclusion": "success", "id": 999}]})]
LINT_SELF_ONLY = json.dumps([{"check_runs": [
	{"name": "CI", "status": "completed", "conclusion": "success", "details_url": "https://github.com/o/r/actions/runs/999/job/1"},
	{"name": "lint", "status": "completed", "conclusion": "success", "details_url": "https://github.com/o/r/actions/runs/4242/job/7"},
]}])


class RequiredCiCheckWait(unittest.TestCase):
	"""Issue #6963: the configured CI check must exist on the head and succeed."""

	def test_empty_listing_never_authorizes_when_ci_check_is_required(self) -> None:
		rc, out = _wait([EMPTY], max_minutes="0", env=THIS_REPO, ci_runs_sequence=CI_DONE)
		self.assertEqual(rc, 1)
		self.assertIn("outcome=timeout", out)
		self.assertIn("ci_check=lint ci_state=absent", out)
		self.assertNotIn("outcome=ok", out)

	def test_missing_ci_check_is_waited_for_even_when_other_checks_are_green(self) -> None:
		rc, out = _wait([NO_LINT, GREEN], env=THIS_REPO, ci_runs_sequence=CI_DONE)
		self.assertEqual(rc, 0)
		self.assertIn("required CI check 'lint' is absent", out)
		self.assertIn("outcome=ok waited_s=1", out)

	def test_old_review_gate_success_alone_does_not_authorize(self) -> None:
		only_gate = _runs(("review / gate", "completed", "success"))
		rc, out = _wait([only_gate], max_minutes="0", env=THIS_REPO, ci_runs_sequence=CI_DONE)
		self.assertEqual(rc, 1)
		self.assertIn("ci_state=absent", out)

	def test_pending_then_success_proceeds(self) -> None:
		rc, out = _wait([LINT_RUNNING, GREEN], env=THIS_REPO, ci_runs_sequence=CI_DONE)
		self.assertEqual(rc, 0)
		self.assertIn("outcome=ok waited_s=1", out)
		self.assertIn("ci_check=lint ci_state=success", out)

	def test_unsuccessful_ci_conclusions_refuse(self) -> None:
		for conclusion in ("failure", "skipped", "neutral", "cancelled"):
			with self.subTest(conclusion=conclusion):
				runs = _runs(("CI", "completed", "success"), ("lint", "completed", conclusion))
				rc, out = _wait([runs], env=THIS_REPO, ci_runs_sequence=CI_DONE)
				self.assertEqual(rc, 1)
				self.assertIn("ci_check=lint ci_state=failure", out)
				self.assertIn("outcome=failed", out)

	def test_a_failing_duplicate_outranks_a_success(self) -> None:
		runs = _runs(("lint", "completed", "success"), ("lint", "completed", "failure"))
		rc, out = _wait([runs], env={**THIS_REPO, "ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI"}, ci_runs_sequence=CI_DONE)
		self.assertEqual(rc, 1)
		self.assertIn("outcome=failed", out)

	def test_own_run_never_satisfies_the_ci_check(self) -> None:
		rc, out = _wait([LINT_SELF_ONLY], max_minutes="0", env=THIS_REPO, ci_runs_sequence=CI_DONE)
		self.assertEqual(rc, 1)
		self.assertIn("ci_state=absent", out)

	def test_allow_all_still_waits_for_the_ci_check(self) -> None:
		rc, out = _wait([NO_LINT], max_minutes="0", env={**THIS_REPO, "ORCH_FINAL_MERGE_REQUIRED_CHECKS": ""}, ci_runs_sequence=CI_DONE)
		self.assertEqual(rc, 1)
		self.assertIn("outcome=timeout", out)

	def test_none_restores_the_legacy_grace(self) -> None:
		rc, out = _wait([EMPTY], env={**THIS_REPO, "AUTO_MERGE_REQUIRED_CI_CHECK": "none"})
		self.assertEqual(rc, 0)
		self.assertIn("outcome=ok waited_s=2", out)
		self.assertIn("ci_check=none ci_state=disabled", out)

	def test_consumer_default_keeps_the_legacy_behaviour(self) -> None:
		rc, out = _wait([NO_LINT])
		self.assertEqual(rc, 0)
		self.assertIn("outcome=ok waited_s=0 pending=0 ci_check=none", out)

	def test_custom_check_name_with_spaces(self) -> None:
		rc, out = _wait([NO_LINT], env={"AUTO_MERGE_REQUIRED_CI_CHECK": "review / gate"}, ci_runs_sequence=CI_DONE)
		self.assertEqual(rc, 0)
		self.assertIn("ci_state=success", out)

	def test_same_named_check_from_another_workflow_does_not_count(self) -> None:
		"""Another workflow can have a job named `lint` (the plan-archival and PR-body
		lints did until they were folded into pr-checks.yml); only a CI run's `lint` counts."""
		other = json.dumps([{"check_runs": [
			{"name": "lint", "status": "completed", "conclusion": "success", "details_url": "https://github.com/o/r/actions/runs/555/job/1"},
		]}])
		rc, out = _wait([other], max_minutes="0", env=THIS_REPO, ci_runs_sequence=CI_DONE)
		self.assertEqual(rc, 1, out)
		self.assertIn("ci_state=absent", out)
		rc, out = _wait([other], max_minutes="0", env={**THIS_REPO, "ORCH_FINAL_MERGE_REQUIRED_CHECKS": ""}, ci_runs_sequence=CI_DONE)
		self.assertEqual(rc, 1, out)
		self.assertIn("ci_state=absent", out)

	def test_routed_fix_pr_waits_for_its_own_ci_lint(self) -> None:
		"""Issue #7283: a fix PR routed to a failing PR's head branch (base
		ai/issue-<n>) gets its own CI run, and its merge waits for `lint`."""
		routed = "ai/issue-6564"
		rc, out = _wait([EMPTY], max_minutes="0", env=THIS_REPO, ci_runs_sequence=CI_DONE, base=routed)
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=timeout", out)
		self.assertIn("ci_check=lint ci_state=absent", out)
		rc, out = _wait([LINT_RUNNING, GREEN], env=THIS_REPO, ci_runs_sequence=CI_DONE, base=routed)
		self.assertEqual(rc, 0, out)
		self.assertIn("ci_check=lint ci_state=success", out)
		failed = _runs(("CI", "completed", "success"), ("lint", "completed", "failure"))
		rc, out = _wait([failed], env=THIS_REPO, ci_runs_sequence=CI_DONE, base=routed)
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=failed", out)

	def test_unreadable_runs_listing_never_trusts_a_success(self) -> None:
		rc, out = _wait([GREEN], max_minutes="0", env=THIS_REPO, ci_runs_sequence=["not json"])
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=timeout", out)
		self.assertIn("ci_state=unknown", out)

	def test_invalid_name_in_a_consumer_never_authorizes(self) -> None:
		rc, out = _wait([GREEN], max_minutes="0", env={"AUTO_MERGE_REQUIRED_CI_CHECK": "lint,test"}, ci_runs_sequence=CI_DONE)
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=timeout", out)
		self.assertIn("ci_check=__invalid__ ci_state=unknown", out)

	def test_wait_workflows_none_matches_by_name_only(self) -> None:
		rc, out = _wait([GREEN], env={**THIS_REPO, "AUTO_MERGE_WAIT_WORKFLOWS": "none"})
		self.assertEqual(rc, 0, out)
		self.assertIn("ci_state=success", out)


def _named_ci_runs(*entries: tuple) -> str:
	"""actions/runs?head_sha= shape with events: run name, event, status, run id[, conclusion]."""
	return json.dumps({"workflow_runs": [
		{"name": e[0], "event": e[1], "status": e[2], "id": e[3], "conclusion": e[4] if len(e) > 4 else None} for e in entries
	]})


class FinalCiRunBinding(unittest.TestCase):
	"""A final CI run is a workflow_dispatch run named `CI [pr:<n>]` (its
	run name), never `CI`. Its `lint` must still bind, or the wait times out
	with ci_state=absent on every head whose only CI run is the final one."""

	def test_the_final_runs_lint_binds(self) -> None:
		for name in ("CI [pr:7]", "CI [pr:7] [sync-quick]", "CI [pr:12345] [docs-only]"):
			with self.subTest(name=name):
				runs = _named_ci_runs((name, "workflow_dispatch", "completed", 999, "success"))
				rc, out = _wait([GREEN], env=THIS_REPO, ci_runs_sequence=[runs])
				self.assertEqual(rc, 0, out)
				self.assertIn("ci_check=lint ci_state=success", out)

	def test_the_real_9617_listing_binds_the_final_run(self) -> None:
		"""PR #9617 (2026-11-17): a `CI quick` pull_request run and the final
		run were the only runs; the wait timed out with ci_state=absent."""
		runs = _named_ci_runs(
			("CI [pr:9617]", "workflow_dispatch", "completed", 999, "success"),
			("CI quick", "pull_request", "completed", 555, "success"),
		)
		rc, out = _wait([GREEN], env=THIS_REPO, ci_runs_sequence=[runs])
		self.assertEqual(rc, 0, out)
		self.assertIn("ci_state=success", out)

	def test_names_that_only_look_like_a_final_run_do_not_bind(self) -> None:
		for name, event in (
			("CI [pr:7]", "pull_request"),
			("CI [pr:7]", "push"),
			("CI quick", "workflow_dispatch"),
			("CI [pr:7] [sync quick]", "workflow_dispatch"),
			("CI [pr:07]", "workflow_dispatch"),
			("Build [pr:7]", "workflow_dispatch"),
			("CI [pr:7] [a] [b]", "workflow_dispatch"),
		):
			with self.subTest(name=name, event=event):
				runs = _named_ci_runs((name, event, "completed", 999, "success"))
				rc, out = _wait([GREEN], max_minutes="0", env=THIS_REPO, ci_runs_sequence=[runs])
				self.assertEqual(rc, 1, out)
				self.assertIn("ci_state=absent", out)

	def test_a_queued_final_run_is_waited_for(self) -> None:
		runs = _named_ci_runs(("CI [pr:7]", "workflow_dispatch", "queued", 999))
		rc, out = _wait([GREEN], max_minutes="0", env=THIS_REPO, ci_runs_sequence=[runs])
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=ci_run_pending", out)

	def test_a_cancelled_final_run_with_a_newer_full_run_is_not_unrun(self) -> None:
		runs = _named_ci_runs(
			("CI [pr:7] [sync-quick]", "workflow_dispatch", "completed", 998, "cancelled"),
			("CI [pr:7]", "workflow_dispatch", "completed", 999, "success"),
		)
		rc, out = _wait([GREEN], env=THIS_REPO, ci_runs_sequence=[runs])
		self.assertEqual(rc, 0, out)
		self.assertNotIn("ci_run_cancelled", out)

	def test_only_cancelled_final_runs_still_refuse(self) -> None:
		runs = _named_ci_runs(("CI [pr:7]", "workflow_dispatch", "completed", 999, "cancelled"))
		rc, out = _wait([GREEN], env=THIS_REPO, ci_runs_sequence=[runs])
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=ci_run_cancelled", out)

	def test_a_renamed_wait_workflow_binds_its_own_final_runs(self) -> None:
		runs = _named_ci_runs(("Build [pr:7]", "workflow_dispatch", "completed", 999, "success"))
		rc, out = _wait([GREEN], env={**THIS_REPO, "AUTO_MERGE_WAIT_WORKFLOWS": "Build"}, ci_runs_sequence=[runs])
		self.assertEqual(rc, 0, out)
		self.assertIn("ci_state=success", out)


class RequiredChecksWiring(unittest.TestCase):
	def test_required_ci_check_variable_reaches_every_auto_merge_path(self) -> None:
		line = "AUTO_MERGE_REQUIRED_CI_CHECK: ${{ vars.AUTO_MERGE_REQUIRED_CI_CHECK || '' }}"
		text = WORKFLOW.read_text(encoding="utf-8")
		job = text.split("  deterministic-skip-merge:", 1)[1].split("\n  claude-fixer-auto-merge:", 1)[0]
		self.assertIn(line, job)
		step = text.split("- name: Enable auto-merge on PR", 1)[1].split("- name: ", 1)[0]
		self.assertIn(line, step)
		judge = text.split("JUDGE_REASONING_EFFORT: ${{ vars.THINKING_LEVEL_REVIEW_BLOCKED_JUDGE", 1)[1][:1500]
		self.assertIn(line, judge)

	def test_deterministic_skip_merge_passes_the_pr_base_to_the_wait(self) -> None:
		"""The `lint` default is scoped by base ref; an empty base would require it on bases CI never runs on."""
		text = expanded_review_autofix_text()
		job = text.split("  deterministic-skip-merge:", 1)[1].split("\n  claude-fixer-auto-merge:", 1)[0]
		self.assertIn("PR_BASE_REF: ${{ needs.gate.outputs.retargeted_base_ref }}", job)
		self.assertEqual(job.count('_pr_wait_for_required_checks "${PR_NUMBER}" "${PR_HEAD_SHA}" "${PR_BASE_REF:-}"'), 2)
		self.assertNotIn('_pr_wait_for_required_checks "${PR_NUMBER}" "${PR_HEAD_SHA}" ""', job)

	def test_review_enable_auto_merge_waits_before_both_tails(self) -> None:
		text = ENABLE_AUTO_MERGE.read_text(encoding="utf-8")
		wait_at = text.index('_pr_wait_for_required_checks "${PR_NUMBER}" "${INITIAL_HEAD_SHA}" "${_orch_pr_base_ref}"')
		self.assertLess(wait_at, text.index('--merge --auto --match-head-commit "${INITIAL_HEAD_SHA}"'))
		self.assertLess(wait_at, text.index('--squash --auto --match-head-commit "${INITIAL_HEAD_SHA}"'))
		self.assertIn("reason=required_checks_${PR_CHECKS_WAIT_OUTCOME:-unknown}", text)

	def test_deterministic_skip_merge_waits_before_both_auto_merge_calls(self) -> None:
		text = expanded_review_autofix_text()
		job = text.split("  deterministic-skip-merge:", 1)[1].split("\n  claude-fixer-auto-merge:", 1)[0]
		self.assertEqual(job.count('elif ! _pr_wait_for_required_checks "${PR_NUMBER}" "${PR_HEAD_SHA}" "${PR_BASE_REF:-}"; then'), 2)
		self.assertIn("AUTO_MERGE_CHECKS_WAIT_MINUTES: ${{ vars.AUTO_MERGE_CHECKS_WAIT_MINUTES || '45' }}", job)
		self.assertIn("AUTO_MERGE_WAIT_WORKFLOWS: ${{ vars.AUTO_MERGE_WAIT_WORKFLOWS || 'CI' }}", job)
		# Back-off cap and per-poll read token (#9926).
		self.assertIn("AUTO_MERGE_CHECKS_POLL_MAX_SECONDS: ${{ vars.AUTO_MERGE_CHECKS_POLL_MAX_SECONDS || '180' }}", job)
		self.assertEqual(job.count("GH_READ_TOKEN: ${{ vars.GH_READ_TOKEN_ENABLED != 'false' && github.token || '' }}"), 1)
		self.assertEqual(job.count("GH_READ_TOKEN:"), 1)

	def test_codex_agent_auto_merge_step_passes_the_wait_variables(self) -> None:
		text = WORKFLOW.read_text(encoding="utf-8")
		step = text.split("- name: Enable auto-merge on PR", 1)[1].split("- name: ", 1)[0]
		self.assertIn("AUTO_MERGE_CHECKS_WAIT_MINUTES: ${{ vars.AUTO_MERGE_CHECKS_WAIT_MINUTES || '45' }}", step)
		self.assertIn("AUTO_MERGE_CHECKS_POLL_SECONDS: ${{ vars.AUTO_MERGE_CHECKS_POLL_SECONDS || '60' }}", step)
		self.assertIn("AUTO_MERGE_WAIT_WORKFLOWS: ${{ vars.AUTO_MERGE_WAIT_WORKFLOWS || 'CI' }}", step)
		self.assertIn("AUTO_MERGE_CHECKS_POLL_MAX_SECONDS: ${{ vars.AUTO_MERGE_CHECKS_POLL_MAX_SECONDS || '180' }}", step)
		self.assertEqual(step.count("GH_READ_TOKEN: ${{ vars.GH_READ_TOKEN_ENABLED != 'false' && github.token || '' }}"), 1)
		self.assertEqual(step.count("GH_READ_TOKEN:"), 1)

	def test_freshness_is_rechecked_after_a_wait_on_every_auto_merge_path(self) -> None:
		job = expanded_review_autofix_text().split("  deterministic-skip-merge:", 1)[1].split("\n  claude-fixer-auto-merge:", 1)[0]
		self.assertEqual(job.count('elif [ "${PR_CHECKS_WAIT_WAITED_S:-0}" -gt 0 ] 2>/dev/null && ! PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS="${DET_SKIP_FRESHNESS_UNKNOWN_RETRY_DELAYS}" _pr_base_fresh_for_merge "${PR_NUMBER}" "${PR_HEAD_SHA}" ""; then'), 2)
		judge = RB_JUDGE.read_text(encoding="utf-8")
		self.assertEqual(judge.count('elif [ "${PR_CHECKS_WAIT_WAITED_S:-0}" -gt 0 ] 2>/dev/null \\\n          && ! PR_CHECKS_REPOSITORY="${REPOSITORY}" _pr_base_fresh_for_merge'), 2)

	def test_review_blocked_judge_step_passes_the_wait_variables(self) -> None:
		text = WORKFLOW.read_text(encoding="utf-8")
		step = text.split("JUDGE_REASONING_EFFORT: ${{ vars.THINKING_LEVEL_REVIEW_BLOCKED_JUDGE", 1)[1][:1500]
		self.assertIn("AUTO_MERGE_CHECKS_WAIT_MINUTES: ${{ vars.AUTO_MERGE_CHECKS_WAIT_MINUTES || '45' }}", step)
		self.assertIn("AUTO_MERGE_CHECKS_POLL_SECONDS: ${{ vars.AUTO_MERGE_CHECKS_POLL_SECONDS || '60' }}", step)
		self.assertIn("AUTO_MERGE_WAIT_WORKFLOWS: ${{ vars.AUTO_MERGE_WAIT_WORKFLOWS || 'CI' }}", step)
		self.assertIn("AUTO_MERGE_CHECKS_POLL_MAX_SECONDS: ${{ vars.AUTO_MERGE_CHECKS_POLL_MAX_SECONDS || '180' }}", step)
		judge_step = text.split("- name: Review-blocked judge decision", 1)[1].split("\n      - name: ", 1)[0]
		self.assertEqual(judge_step.count("GH_READ_TOKEN: ${{ vars.GH_READ_TOKEN_ENABLED != 'false' && github.token || '' }}"), 1)
		self.assertEqual(judge_step.count("GH_READ_TOKEN:"), 1)

	def test_review_rb_judge_waits_before_both_auto_merge_calls(self) -> None:
		text = RB_JUDGE.read_text(encoding="utf-8")
		# FINAL_CI_MERGE_RESUME_ENABLED=false: the judge posts its head-gate
		# success only after the wait, so a final-CI pending mark could never
		# resume (tests/test_merge_lease.py).
		self.assertEqual(text.count('elif ! PR_CHECKS_REPOSITORY="${REPOSITORY}" FINAL_CI_MERGE_RESUME_ENABLED=false _pr_wait_for_required_checks "${PR_NUMBER}" "${RB_JUDGED_HEAD_SHA}" "${PR_BASE_REF:-}"; then'), 2)

	def test_missing_library_fails_the_wait_closed(self) -> None:
		for path in (ENABLE_AUTO_MERGE, RB_JUDGE, WORKFLOW):
			with self.subTest(path=path.name):
				# #11460: the workflow's stub lives in a step script; read it inlined.
				text = expanded_review_autofix_text() if path == WORKFLOW else path.read_text(encoding="utf-8")
				stub = text.split("_pr_wait_for_required_checks()", 1)[1][:400]
				self.assertIn("return 1", stub)

	def test_review_enable_auto_merge_rechecks_freshness_after_a_wait(self) -> None:
		text = ENABLE_AUTO_MERGE.read_text(encoding="utf-8")
		wait_at = text.index('_pr_wait_for_required_checks "${PR_NUMBER}" "${INITIAL_HEAD_SHA}" "${_orch_pr_base_ref}"')
		recheck_at = text.index('[ "${PR_CHECKS_WAIT_WAITED_S:-0}" -gt 0 ]')
		self.assertLess(wait_at, recheck_at)
		self.assertLess(recheck_at, text.index('--squash --auto --match-head-commit "${INITIAL_HEAD_SHA}"'))


# ---------------------------------------------------------------------------
# Head-bound poller merges (security-pass finding
# poller-merge-unbound-to-checked-head).
# ---------------------------------------------------------------------------

def _poller_function(name: str) -> str:
	text = POLLER.read_text(encoding="utf-8")
	start = text.index(f"\n{name}()\n") + 1
	end = text.index("\n}\n", start) + 3
	return text[start:end]


def _merge_bound(args: str, *, auto_rc: int = 0, sync_rc: int = 0, guard_rc: int | None = 0) -> tuple[int, str, list[str]]:
	log = Path(os.environ.get("TMPDIR", "/tmp")) / f"orch_merge_bound_{os.getpid()}.log"
	if log.exists():
		log.unlink()
	# #9939 blocked-merge guard (scripts/pr_checks_lib.sh): stubbed with a
	# fixed return code; guard_rc=None leaves it undefined (library missing).
	guard_stub = ""
	if guard_rc is not None:
		guard_stub = f'_pr_sync_merge_blocked_guard() {{ printf "guard %s\\n" "$*" >> "${{CALL_LOG}}"; return {guard_rc}; }}'
	script = f"""
set -uo pipefail
gh_retry() {{ "$@"; }}
gh() {{
  printf '%s\\n' "$*" >> "${{CALL_LOG}}"
  case "$*" in
    *" --auto "*) return "${{AUTO_RC}}" ;;
    *) return "${{SYNC_RC}}" ;;
  esac
}}
{guard_stub}
{_poller_function("_orch_squash_merge_bound")}
_orch_squash_merge_bound {args}; rc=$?
printf 'rc=%s outcome=%s\\n' "${{rc}}" "${{ORCH_MERGE_BOUND_OUTCOME}}"
"""
	env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GITHUB_REPOSITORY": "owner/repo", "CALL_LOG": str(log),
		"AUTO_RC": str(auto_rc), "SYNC_RC": str(sync_rc)}
	res = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60)
	assert res.returncode == 0, res.stderr
	rc = int([line for line in res.stdout.splitlines() if line.startswith("rc=")][-1].split()[0][3:])
	calls = log.read_text().splitlines() if log.exists() else []
	return rc, res.stdout, calls


class HeadBoundPollerMerge(unittest.TestCase):
	def test_unresolved_head_refuses_without_calling_gh(self) -> None:
		for args in ("7 ''", "7 abc123", "7 " + "A" * 40, "7 " + "a" * 39):
			with self.subTest(args=args):
				rc, out, calls = _merge_bound(args)
				self.assertEqual(rc, 2)
				self.assertIn("outcome=refused reason=unresolved_head_sha", out)
				self.assertEqual(calls, [])

	def test_auto_mode_binds_both_attempts(self) -> None:
		rc, out, calls = _merge_bound(f"7 {HEAD} auto", auto_rc=1, sync_rc=0)
		self.assertEqual(rc, 0)
		self.assertIn("outcome=merged", out)
		calls = [call for call in calls if not call.startswith("guard ")]
		self.assertEqual(len(calls), 2)
		for call in calls:
			self.assertIn(f"--match-head-commit {HEAD}", call)
		self.assertIn("--auto", calls[0])
		self.assertNotIn("--auto", calls[1])

	def test_blocked_guard_defers_the_direct_fallback(self) -> None:
		# #9939: the admin GH_PAT must not merge a PR GitHub reports blocked.
		for guard_rc in (1, None):
			with self.subTest(guard_rc=guard_rc):
				rc, out, calls = _merge_bound(f"7 {HEAD} auto", auto_rc=1, sync_rc=0, guard_rc=guard_rc)
				self.assertEqual(rc, 1)
				self.assertIn(f"ORCH_MERGE_HEAD_BOUND pr=7 head_sha={HEAD} mode=auto outcome=deferred", out)
				self.assertIn("outcome=deferred", out.splitlines()[-1])
				merges = [call for call in calls if not call.startswith("guard ")]
				self.assertEqual(len(merges), 1)
				self.assertIn("--auto", merges[0])
				if guard_rc is not None:
					self.assertIn("guard 7", calls)
		rc, out, calls = _merge_bound(f"7 {HEAD} sync", guard_rc=1)
		self.assertEqual(rc, 1)
		self.assertEqual([call for call in calls if not call.startswith("guard ")], [])

	def test_auto_mode_enabled_skips_direct_merge(self) -> None:
		rc, out, calls = _merge_bound(f"7 {HEAD}")
		self.assertEqual(rc, 0)
		self.assertIn("outcome=enabled", out)
		self.assertEqual(len(calls), 1)

	def test_sync_mode_and_total_failure(self) -> None:
		rc, _, calls = _merge_bound(f"7 {HEAD} sync")
		calls = [call for call in calls if not call.startswith("guard ")]
		self.assertEqual(rc, 0)
		self.assertEqual(len(calls), 1)
		self.assertNotIn("--auto", calls[0])
		rc, out, calls = _merge_bound(f"7 {HEAD}", auto_rc=1, sync_rc=1)
		calls = [call for call in calls if not call.startswith("guard ")]
		self.assertEqual(rc, 1)
		self.assertIn("outcome=failed", out)
		self.assertEqual(len(calls), 2)

	def test_every_poller_merge_is_head_bound(self) -> None:
		lines = POLLER.read_text(encoding="utf-8").splitlines()
		offenders = []
		for number, line in enumerate(lines, 1):
			code = line.strip()
			if code.startswith("#") or "gh pr merge" not in code or "--disable-auto" in code:
				continue
			# _noop_gate_failure_alert only posts a comment and a Telegram
			# message; its text can name the merge command (#7156).
			if code.startswith(("echo", "tg_send_msg", "tg_notify", "_noop_gate_failure_alert")) or code.lstrip("\"'").startswith("echo"):
				continue
			if "--match-head-commit" in code or "_rb_mwf_match_arg" in code:
				continue
			offenders.append(f"{number}: {code}")
		self.assertEqual(offenders, [])

	def test_final_merge_checks_and_merge_share_the_head(self) -> None:
		text = POLLER.read_text(encoding="utf-8")
		self.assertIn('_pr_checks_completed "${final_pr}" "${pr_head_sha}" "${default_branch}"', text)
		self.assertNotIn('_pr_checks_completed "${final_pr}" "" "${default_branch}"', text)
		self.assertIn('--squash --delete-branch --match-head-commit "${pr_head_sha}"', text)
		for site in ('_orch_squash_merge_bound "${merge_pr}" "${merge_head_sha}" auto',
				'_orch_squash_merge_bound "${PW_PR}" "${_pw_head_sha}" auto',
				'_orch_squash_merge_bound "${RTM_PR}" "${_rtm_head_sha}" auto',
				'_orch_squash_merge_bound "${RB_PR}" "${_rb_merge_sha}" auto',
				'_orch_squash_merge_bound "${RB_PR}" "${_rb_fm_sha}" auto',
				'_orch_squash_merge_bound "${RB_PR}" "${_rb_nofix_sha}" auto',
				):
			self.assertIn(site, text)
		self.assertIn('--squash --auto --match-head-commit "${N_HEAD_SHA}"', text)
		self.assertIn('_pr_checks_completed "${merge_pr}" "${merge_head_sha}"', text)
		self.assertIn('_pr_base_fresh_for_merge "${merge_pr}" "${merge_head_sha}" "${merge_base_ref}"', text)


# --- Update markers and the per-PR update cap (#7084, Q60: A) ----------------
# #6654 was updated from main four times in two hours: every update restarted
# the full review cycle, and main moved again before it finished.

SYNC_LOGIN = "workflow-bot"
BASE_TIP = "d" * 40
UPDATE_SHA = "e" * 40


def _sync_marker(sync: int, *, pr: int = 7, author: str = SYNC_LOGIN, bound: bool = False) -> dict:
	fields = f" base={BASE_TIP} merge={UPDATE_SHA}" if bound else ""
	return {"user": {"login": author}, "body": f"**Branch updated from `main` before merging** (update {sync} of at most 2).\n\n<!-- ai:merge-base-sync:v1 pr={pr} from={'c' * 40} sync={sync}{fields} -->"}


def _update_commit(parents: list[str] | None = None, *, verified: bool = True, committer: str = "web-flow") -> dict:
	return {"parents": [{"sha": s} for s in (parents if parents is not None else [HEAD, BASE_TIP])],
		"committer": {"login": committer}, "commit": {"verification": {"verified": verified}}}


def _sync_gate(comments: list[dict] | None, *, max_syncs: str | None = None, user_ok: bool = True,
		new_head: str | None = UPDATE_SHA, head_changes_at: int = 1, commit: dict | None = None,
		compare_commits: list[str] | None = None, base_status: str = "", attempts: str = "1") -> tuple[int, str, list[str]]:
	"""Overlap case with the user, comments, PR-head poll and commit reads answered from fixtures."""
	comments_json = json.dumps([comments]) if comments is not None else ""
	user_json = json.dumps({"login": SYNC_LOGIN}) if user_ok else ""
	commit_json = json.dumps(commit if commit is not None else _update_commit())
	new_head_json = json.dumps({"head": {"sha": new_head or HEAD}})
	old_head_json = json.dumps({"head": {"sha": HEAD}})
	body = f'''
sleep() {{ :; }}
rm -f "${{CALL_LOG}}.poll"
eval "base_$(declare -f _safe_gh_jq)"
_safe_gh_jq() {{
  case "$*" in
    user) printf '%s\\n' "$*" >> "${{CALL_LOG}}"; [ -n {user_json!r} ] || return 1; printf '%s' {user_json!r} ;;
    *"/issues/7/comments?per_page=100"*) printf '%s\\n' "$*" >> "${{CALL_LOG}}"; [ -n {comments_json!r} ] || return 1; printf '%s' {comments_json!r} ;;
    *"repos/owner/repo/pulls/7")
      printf '%s\\n' "$*" >> "${{CALL_LOG}}"
      # A file counter: each call runs in a command-substitution subshell.
      poll_n=$(( $(cat "${{CALL_LOG}}.poll" 2>/dev/null || echo 0) + 1 ))
      printf '%s' "${{poll_n}}" > "${{CALL_LOG}}.poll"
      if [ "${{poll_n}}" -ge {head_changes_at} ]; then printf '%s' {new_head_json!r}; else printf '%s' {old_head_json!r}; fi ;;
    *"repos/owner/repo/commits/"*) printf '%s\\n' "$*" >> "${{CALL_LOG}}"; printf '%s' {commit_json!r} ;;
    *"/compare/{BASE_TIP}...main") printf '%s\\n' "$*" >> "${{CALL_LOG}}"; printf '{{"status":"%s"}}' {base_status!r} ;;
    *) base__safe_gh_jq "$@" ;;
  esac
}}
_pr_base_fresh_for_merge 7 {HEAD} main; rc=$?; printf "%s\\n" "rc=${{rc}}"
'''
	# agents.md is in the Phase 4 soft class; pin it off so these tests keep
	# the plain path rule and never start a merge-tree probe or fetch.
	env = {"MERGE_BASE_SYNC_HEAD_POLL_ATTEMPTS": attempts, "MERGE_LEASE_SOFT_PATHS": "none"}
	if max_syncs is not None:
		env["MERGE_BASE_FRESHNESS_MAX_SYNCS"] = max_syncs
	commits = compare_commits if compare_commits is not None else ["1" * 40, BASE_TIP]
	res = _run(body, compare_json=_compare(len(commits) if compare_commits != [] else 2, ["agents.md"], commits or None),
		pr_files_json=_pr_files(["agents.md"]), env=env)
	assert res.returncode == 0, res.stderr
	rc = int([line for line in res.stdout.splitlines() if line.startswith("rc=")][-1][3:])
	return rc, res.stdout + res.stderr, res.calls  # type: ignore[attr-defined]


def _posted(calls: list[str]) -> list[str]:
	return [c for c in calls if c.startswith("-X POST repos/owner/repo/issues/7/comments")]


class FreshnessSyncCap(unittest.TestCase):
	def test_first_update_posts_a_marker_bound_to_the_update_commit(self) -> None:
		rc, out, calls = _sync_gate([])
		self.assertEqual(rc, 1)
		self.assertIn("update 1, warning threshold 2", out)
		# The comment body spans several log lines; match on the whole log.
		log = "\n".join(calls)
		self.assertEqual(len(_posted(calls)), 1)
		self.assertIn(f"<!-- ai:merge-base-sync:v1 pr=7 from={HEAD} sync=1 base={BASE_TIP} merge={UPDATE_SHA} -->", log)
		self.assertIn("**Branch updated from `main` before merging** (update 1; warning threshold 2)", log)
		self.assertIn(f"MERGE_BASE_SYNC_MARKER pr=7 head_sha={HEAD} sync=1 merge={UPDATE_SHA} outcome=posted", out)

	def test_the_head_poll_waits_for_the_update_commit(self) -> None:
		rc, out, calls = _sync_gate([], head_changes_at=3, attempts="5")
		self.assertEqual(rc, 1)
		self.assertEqual(len([c for c in calls if c.endswith("repos/owner/repo/pulls/7")]), 3)
		self.assertEqual(len(_posted(calls)), 1)

	def test_second_update_counts_only_the_workflow_logins_markers_for_this_pr(self) -> None:
		rc, out, calls = _sync_gate([_sync_marker(1), _sync_marker(1, author="someone-else"), _sync_marker(1, pr=8)])
		self.assertEqual(rc, 1)
		self.assertIn(f"<!-- ai:merge-base-sync:v1 pr=7 from={HEAD} sync=2 base={BASE_TIP} merge={UPDATE_SHA} -->", "\n".join(calls))

	def test_after_the_cap_remaining_overlap_still_updates_and_never_merges(self) -> None:
		# Security-pass finding merge-base-sync-cap-proceeds-on-overlap.
		rc, out, calls = _sync_gate([_sync_marker(1), _sync_marker(2, bound=True)])
		self.assertEqual(rc, 1)
		self.assertIn("outcome=overlap action=update reason=max_syncs_exceeded syncs=2 max=2", out)
		self.assertNotIn("action=proceed", out)
		self.assertEqual(len([c for c in calls if "/update-branch" in c]), 1)
		self.assertIn(f"sync=3 base={BASE_TIP} merge={UPDATE_SHA}", "\n".join(calls))

	def test_the_threshold_is_configurable_and_validated(self) -> None:
		rc, out, _ = _sync_gate([_sync_marker(1)], max_syncs="1")
		self.assertEqual(rc, 1)
		self.assertIn("reason=max_syncs_exceeded syncs=1 max=1", out)
		rc, out, _calls = _sync_gate([_sync_marker(1)], max_syncs="nine")
		self.assertEqual(rc, 1)
		self.assertNotIn("max_syncs_exceeded", out, "an invalid threshold falls back to 2")

	def test_threshold_zero_warns_from_the_first_update_and_reads_no_comments(self) -> None:
		rc, out, calls = _sync_gate(None, max_syncs="0", user_ok=False)
		self.assertEqual(rc, 1)
		self.assertIn("reason=max_syncs_exceeded syncs=0 max=0", out)
		self.assertFalse(any(c == "user" or "/comments?per_page" in c for c in calls))
		self.assertEqual(len([c for c in calls if "/update-branch" in c]), 1)

	def test_an_unreadable_count_updates_as_before(self) -> None:
		rc, out, calls = _sync_gate(None, user_ok=False)
		self.assertEqual(rc, 1)
		self.assertEqual(len([c for c in calls if "/update-branch" in c]), 1)
		self.assertIn("update 1, warning threshold 2", out)

	def test_unobserved_or_unverified_update_commits_get_no_marker(self) -> None:
		cases = (
			({"new_head": None}, "head_not_observed"),
			({"commit": _update_commit(["f" * 40, BASE_TIP])}, "parents_mismatch"),
			({"commit": _update_commit([HEAD])}, "parents_mismatch"),
			({"commit": _update_commit(verified=False)}, "not_github_merge"),
			({"commit": _update_commit(committer="someone")}, "not_github_merge"),
			({"commit": _update_commit([HEAD, "2" * 40])}, "base_mismatch"),
		)
		for kwargs, reason in cases:
			with self.subTest(reason=reason, kwargs=kwargs):
				rc, out, calls = _sync_gate([], **kwargs)
				self.assertEqual(rc, 1)
				self.assertIn(f"MERGE_BASE_SYNC_MARKER pr=7 head_sha={HEAD} outcome=skipped reason={reason}", out)
				self.assertEqual(_posted(calls), [])

	def test_a_truncated_commit_list_posts_no_marker(self) -> None:
		# Containment in the base would also accept a web conflict-resolver
		# merge against a newer base tip, so an unknown compared tip fails
		# safe: no head poll, no marker, the next run reviews in full.
		for status in ("ahead", "identical", "diverged", ""):
			with self.subTest(status=status):
				rc, out, calls = _sync_gate([], compare_commits=[], base_status=status)
				self.assertEqual(rc, 1)
				self.assertIn(f"MERGE_BASE_SYNC_MARKER pr=7 head_sha={HEAD} outcome=skipped reason=base_tip_unknown", out)
				self.assertFalse(any(f"/compare/{BASE_TIP}...main" in c for c in calls))
				self.assertFalse(any(c.endswith("repos/owner/repo/pulls/7") or "/commits/" in c for c in calls))
				self.assertEqual(_posted(calls), [])

	def test_the_base_tip_is_recorded_only_for_a_complete_commit_list(self) -> None:
		body = f'_pr_base_freshness 7 {HEAD} main >/dev/null; echo "tip=${{PR_BASE_FRESHNESS_BASE_SHA}}"'
		res = _run(body, compare_json=_compare(2, ["a.py"], ["1" * 40, BASE_TIP]), pr_files_json=_pr_files(["a.py"]))
		self.assertIn(f"tip={BASE_TIP}", res.stdout)
		res = _run(body, compare_json=_compare(300, ["a.py"], ["1" * 40, BASE_TIP]), pr_files_json=_pr_files(["a.py"]))
		self.assertIn("tip=\n", res.stdout + "\n")

	def test_a_failed_update_posts_no_marker(self) -> None:
		body_calls = _run(
			f'_pr_base_fresh_for_merge 7 {HEAD} main; echo "rc=$?"',
			compare_json=_compare(1, ["a.py"]), pr_files_json=_pr_files(["a.py"]), update_rc=1,
		).calls  # type: ignore[attr-defined]
		self.assertFalse(any("-X POST" in c for c in body_calls))

	def test_a_short_head_sha_gets_no_marker(self) -> None:
		res = _run('_pr_base_sync_marker_post 7 abc1234 1 2', env={})
		self.assertIn("outcome=skipped reason=short_head_sha", res.stdout)
		self.assertFalse(any("-X POST" in c for c in res.calls))  # type: ignore[attr-defined]

	def test_an_unbound_update_gets_no_marker(self) -> None:
		res = _run(f'_pr_base_sync_marker_post 7 {HEAD} 1 2', env={})
		self.assertIn("outcome=skipped reason=unbound_update", res.stdout)
		self.assertFalse(any("-X POST" in c for c in res.calls))  # type: ignore[attr-defined]

	def test_the_count_includes_legacy_and_bound_markers(self) -> None:
		comments = json.dumps([[_sync_marker(1), _sync_marker(2, bound=True), _sync_marker(3, author="x")]])
		body = f'''
eval "base_$(declare -f _safe_gh_jq)"
_safe_gh_jq() {{
  case "$*" in
    user) printf '%s' {json.dumps({"login": SYNC_LOGIN})!r} ;;
    *"/issues/7/comments"*) printf '%s' {comments!r} ;;
    *) base__safe_gh_jq "$@" ;;
  esac
}}
_pr_base_sync_count 7; echo "count=${{PR_BASE_SYNC_COUNT}}"
'''
		self.assertIn("count=2", _run(body).stdout)


class LibraryMissingFallbacks(unittest.TestCase):
	"""Same defect class: unverified freshness must never authorize a merge."""

	def test_every_fallback_defers(self) -> None:
		for path in (ENABLE_AUTO_MERGE, RB_JUDGE, POLLER, WORKFLOW):
			with self.subTest(path=path.name):
				# #11460: the workflow's stub lives in a step script; read it inlined.
				text = expanded_review_autofix_text() if path == WORKFLOW else path.read_text(encoding="utf-8")
				stub = text.split("_pr_base_fresh_for_merge()", 1)[1][:600]
				# The stub's first return statement must be the fail-closed one.
				first_return = stub[stub.index("return "):][:8]
				self.assertEqual(first_return, "return 1")
				stub = stub[:stub.index("return ")]
				self.assertIn("library_unavailable", stub)
				self.assertIn('PR_BASE_FRESHNESS_OUTCOME="unknown"', stub)


class FreshnessSyncWiring(unittest.TestCase):
	def test_every_merge_path_passes_the_cap(self) -> None:
		for path in (WORKFLOW, REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml"):
			text = path.read_text(encoding="utf-8")
			self.assertEqual(
				text.count("MERGE_BASE_FRESHNESS_ENABLED: ${{ vars.MERGE_BASE_FRESHNESS_ENABLED || 'true' }}"),
				text.count("MERGE_BASE_FRESHNESS_MAX_SYNCS: ${{ vars.MERGE_BASE_FRESHNESS_MAX_SYNCS || '2' }}"),
				path.name,
			)

	def test_the_gate_routes_a_verified_update_to_deterministic_skip_merge(self) -> None:
		# The gate body lives in scripts/review_autofix_step_evaluate_gate.sh (#6972).
		text = expanded_review_autofix_text()
		self.assertIn('or ($b | contains("<!-- ai:merge-base-sync:v1 "))', text)
		self.assertIn("MERGE_BASE_SYNC_FAST_PATH_ENABLED: ${{ vars.MERGE_BASE_SYNC_FAST_PATH_ENABLED || 'true' }}", text)
		block = text.split("gate_freshness_sync_fast_path()", 1)[1].split("# Size check uses", 1)[0]
		self.assertIn('bash .codex-head-gate-src/scripts/review_head_gate.sh freshness-sync "${REPOSITORY}" "${PR_NUMBER}"', block)
		self.assertIn('[ "${HEAD_GATE_HELPER_VERIFIED:-false}" = "true" ] || return 1', block)
		# The skip job runs no conflict resolver, and it runs the single-issue
		# security pass only with AUTOFIX_SKIP_RUNS_SECURITY_PASS=true (#8333),
		# so both suppressors apply before any API call.
		fast_path = block.split("if [ \"${FORCE_REVIEW}\" = \"true\" ]; then", 1)[0]
		self.assertIn('reason=merge_conflict pr=${PR_NUMBER}', fast_path)
		self.assertIn('reason=single_issue_security_pass pr=${PR_NUMBER} candidate=freshness_sync', fast_path)
		self.assertLess(fast_path.index("reason=single_issue_security_pass"), fast_path.index("gate_fetch_marker_comments"))
		# The security-pass eligibility rule must match the doc-only /
		# small-diff skip's copy, or a drift could merge an eligible PR unaudited.
		skip_block = text.split('SECURITY_PASS_SKIP_SUPPRESSED="false"', 1)[1].split("SECURITY_PASS_SKIP_SUPPRESSED=\"true\"", 1)[0]
		for cond in ('[ "${SINGLE_ISSUE_SECURITY_PASS_ENABLED:-false}" != "false" ]',
				'&& [ -n "${DEFAULT_BRANCH:-}" ] && [ "${pr_base_ref}" = "${DEFAULT_BRANCH}" ]',
				'&& [ "${pr_head_repo}" = "${REPOSITORY}" ]',
				'&& ! [[ "${pr_head_ref}" =~ ${ORCH_INTEGRATION_BRANCH_PATTERN:-^orchestrator/project-} ]]',
				'&& [[ ",${pr_labels}," != *,e2e-smoke-test,* ]]'):
			self.assertIn(cond, fast_path)
			self.assertIn(cond, skip_block)
		# #8333: with AUTOFIX_SKIP_RUNS_SECURITY_PASS=true the skip job runs
		# the pass; a PR labelled ai:security-pass-failed stays on codex-agent.
		# Anything other than an exact `true` keeps today's suppression.
		switch_off = 'if [ "${AUTOFIX_SKIP_RUNS_SECURITY_PASS:-false}" != "true" ]; then'
		label_check = '[[ ",${pr_labels}," == *,ai:security-pass-failed,* ]]'
		for path_text, candidate in ((fast_path, "freshness_sync"), (text.split('SECURITY_PASS_SKIP_SUPPRESSED="false"', 1)[1].split("FRESHNESS_CI_FAILED_SKIP_SUPPRESSED=", 1)[0], "${candidate_skip_reason}")):
			self.assertLess(path_text.index(switch_off), path_text.index("reason=single_issue_security_pass"))
			self.assertLess(path_text.index("reason=single_issue_security_pass"), path_text.index(label_check))
			self.assertIn(f"reason=security_pass_failed pr=${{PR_NUMBER}} candidate={candidate}", path_text)
			self.assertLess(path_text.index(label_check), path_text.index('DET_SKIP_SECURITY_PASS_REQUIRED="true"'))
		self.assertIn("AUTOFIX_GATE_DET_SKIP_SECURITY_PASS pr=${PR_NUMBER} candidate=${DET_SKIP_REASON} route=skip_job", text)
		branch = block.split("elif gate_freshness_sync_fast_path; then", 1)[1]
		for line in ('DETERMINISTIC_SKIP="true"', 'DET_SKIP_REASON="freshness_sync"', 'SHOULD_RUN="false"'):
			self.assertIn(line, branch)
		# force-review still wins over the fast path.
		self.assertLess(block.index('if [ "${FORCE_REVIEW}" = "true" ]; then'), block.index("elif gate_freshness_sync_fast_path; then"))


# --- Forward-merge fast path (#11599, promote-cycle plan P4) ------------------

EVALUATE_GATE = REPO_ROOT / "scripts" / "review_autofix_step_evaluate_gate.sh"
FM_HEAD_REF = "auto/forward-merge-stable-1-1"
FM_HELPER_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "${FAKE_HELPER_LOG}"
exit "${FAKE_HELPER_RC:-0}"
"""


def _forward_merge_fn() -> str:
	text = EVALUATE_GATE.read_text(encoding="utf-8")
	start = text.index("  gate_forward_merge_fast_path()\n")
	end = text.index("\n  }\n", start) + len("\n  }\n")
	return text[start:end]


def _forward_merge_gate(**env_overrides: str) -> tuple[str, list[str]]:
	"""Run the real gate_forward_merge_fast_path with a stub helper and stub
	marker read; returns (stdout, helper argv lines)."""
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		helper = root / ".codex-head-gate-src" / "scripts" / "review_head_gate.sh"
		helper.parent.mkdir(parents=True)
		helper.write_text(FM_HELPER_STUB, encoding="utf-8")
		helper.chmod(0o755)
		helper_log = root / "helper.log"
		script = (
			"set -euo pipefail\n"
			"gate_marker_fetch_state=pending\n"
			"gate_marker_author_login=\"\"\n"
			"gate_marker_comments_file=\"${RUNNER_TEMP}/comments.json\"\n"
			"gate_fetch_marker_comments()\n{\n  gate_marker_fetch_state=\"${FAKE_MARKER_STATE:-ok}\"\n"
			"  gate_marker_author_login=workflow-bot\n  echo MARKERS_READ\n}\n"
			"DET_SKIP_SECURITY_PASS_REQUIRED=false\n"
			+ _forward_merge_fn() +
			"if gate_forward_merge_fast_path; then r=eligible; else r=not_eligible; fi\n"
			"echo \"RESULT=${r} SECURITY_PASS=${DET_SKIP_SECURITY_PASS_REQUIRED} REJECTED=${gate_forward_merge_rejected:-unset}\"\n"
		)
		env = {k: v for k, v in os.environ.items() if not k.startswith(("REVIEW_", "FAKE_", "AUTOFIX_", "SINGLE_ISSUE_"))}
		env.update({
			"RUNNER_TEMP": tmp, "FAKE_HELPER_LOG": str(helper_log), "PR_NUMBER": "42", "REPOSITORY": "o/r",
			"DEFAULT_BRANCH": "main", "HEAD_GATE_HELPER_VERIFIED": "true",
			"pr_head_ref": FM_HEAD_REF, "pr_head_repo": "o/r", "pr_base_ref": "main", "pr_base_ref_gate": "main",
			"pr_head_sha_gate": HEAD, "pr_author_login": "workflow-bot", "pr_labels": "",
			"pr_mergeable": "true", "pr_mergeable_state": "clean",
		})
		env.update(env_overrides)
		result = subprocess.run(["bash", "-c", script], cwd=tmp, env=env, capture_output=True, text=True, check=False)
		assert result.returncode == 0, result.stdout + result.stderr
		calls = helper_log.read_text(encoding="utf-8").splitlines() if helper_log.exists() else []
		return result.stdout, calls


class ForwardMergeFastPath(unittest.TestCase):
	def test_eligible_forward_merge_calls_the_helper_with_the_snapshot(self) -> None:
		out, calls = _forward_merge_gate()
		self.assertIn("RESULT=eligible SECURITY_PASS=false", out)
		self.assertEqual(len(calls), 1)
		argv = calls[0].split(" ")
		self.assertEqual(argv[:10], ["forward-merge-clean", "o/r", "42", HEAD, FM_HEAD_REF, "o/r", "main", "main",
			"workflow-bot", "workflow-bot"])
		self.assertTrue(argv[10].endswith("/comments.json"))
		self.assertEqual(len(argv), 11)

	def test_helper_not_eligible_is_not_eligible(self) -> None:
		out, calls = _forward_merge_gate(FAKE_HELPER_RC="1", SINGLE_ISSUE_SECURITY_PASS_ENABLED="true",
			AUTOFIX_SKIP_RUNS_SECURITY_PASS="true")
		self.assertEqual(len(calls), 1)
		# A failed candidate leaks no security-pass requirement.
		self.assertIn("RESULT=not_eligible SECURITY_PASS=false", out)

	def test_other_head_refs_return_silently(self) -> None:
		for ref in ("ai/issue-1", "auto/update-workflows-0123456789ab", "x/auto/forward-merge-stable-1"):
			out, calls = _forward_merge_gate(pr_head_ref=ref)
			self.assertIn("RESULT=not_eligible", out)
			self.assertNotIn("REVIEW_FORWARD_MERGE_FAST_PATH", out)
			self.assertNotIn("MARKERS_READ", out)
			self.assertEqual(calls, [])

	def test_switch(self) -> None:
		for value, on in (("true", True), ("TRUE", True), (" True ", True), ("", True), ("false", False), ("False", False),
				("off", False), ("0", False), ("yes", False)):
			out, calls = _forward_merge_gate(REVIEW_FORWARD_MERGE_FAST_PATH_ENABLED=value)
			if on:
				self.assertIn("RESULT=eligible", out, value)
			else:
				self.assertIn("RESULT=not_eligible", out, value)
				self.assertIn(f"REVIEW_FORWARD_MERGE_FAST_PATH outcome=disabled pr=42 head={HEAD}", out, value)
				self.assertNotIn("MARKERS_READ", out, value)
				self.assertEqual(calls, [], value)
		# Unset defaults to on inside the script (§8).
		out, _calls = _forward_merge_gate()
		self.assertIn("RESULT=eligible", out)

	def test_suppressors(self) -> None:
		sp_on = {"SINGLE_ISSUE_SECURITY_PASS_ENABLED": "true"}
		cases = (
			({"pr_mergeable": "false"}, "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=merge_conflict pr=42 "),
			({"pr_mergeable_state": "dirty"}, "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=merge_conflict pr=42 "),
			(sp_on, "AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=single_issue_security_pass pr=42 candidate=forward_merge_clean"),
			({**sp_on, "AUTOFIX_SKIP_RUNS_SECURITY_PASS": "true", "pr_labels": "ai:security-pass-failed"},
				"AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=security_pass_failed pr=42 candidate=forward_merge_clean"),
			({"HEAD_GATE_HELPER_VERIFIED": "false"}, "REVIEW_FORWARD_MERGE_FAST_PATH outcome=helper_unavailable pr=42"),
			({"pr_head_sha_gate": "abc"}, "REVIEW_FORWARD_MERGE_FAST_PATH outcome=head_unavailable pr=42"),
			({"FAKE_MARKER_STATE": "api_error"}, "REVIEW_FORWARD_MERGE_FAST_PATH outcome=comments_unavailable pr=42"),
		)
		for overrides, line in cases:
			out, calls = _forward_merge_gate(**overrides)
			self.assertIn("RESULT=not_eligible", out, overrides)
			self.assertIn(line, out, overrides)
			self.assertEqual(calls, [], overrides)

	def test_rejected_head_suppresses_the_size_skip_only_with_the_switch_on(self) -> None:
		# Switch on, helper rejects (e.g. tree_mismatch): the docs-only /
		# small-diff skip must not fire for this head.
		out, _calls = _forward_merge_gate(FAKE_HELPER_RC="1")
		self.assertIn("RESULT=not_eligible", out)
		self.assertIn("REJECTED=true", out)
		out, _calls = _forward_merge_gate(pr_mergeable="false")
		self.assertIn("REJECTED=true", out)
		# Eligible, switch off and other head refs leave today's path alone.
		self.assertIn("REJECTED=false", _forward_merge_gate()[0])
		self.assertIn("REJECTED=unset", _forward_merge_gate(REVIEW_FORWARD_MERGE_FAST_PATH_ENABLED="false")[0])
		self.assertIn("REJECTED=unset", _forward_merge_gate(pr_head_ref="ai/issue-1")[0])
		text = EVALUATE_GATE.read_text(encoding="utf-8")
		self.assertIn('gate_forward_merge_rejected="false"\n  gate_forward_merge_fast_path()\n', text)
		size = text[text.index("# Size check uses"):]
		final = size[size.index('FORWARD_MERGE_SKIP_SUPPRESSED="false"'):size.index('DET_SKIP_REASON="${candidate_skip_reason}"')]
		self.assertIn('[ "${gate_forward_merge_rejected:-false}" = "true" ]', final)
		self.assertIn("AUTOFIX_GATE_DET_SKIP_SUPPRESSED reason=forward_merge_not_clean pr=${PR_NUMBER} candidate=${candidate_skip_reason}", final)
		self.assertIn('&& [ "${FORWARD_MERGE_SKIP_SUPPRESSED}" != "true" ]', final)

	def test_security_pass_runs_in_the_skip_job_when_it_applies(self) -> None:
		out, calls = _forward_merge_gate(SINGLE_ISSUE_SECURITY_PASS_ENABLED="true", AUTOFIX_SKIP_RUNS_SECURITY_PASS="true")
		self.assertEqual(len(calls), 1)
		self.assertIn("RESULT=eligible SECURITY_PASS=true", out)

	def test_force_review_and_chain_order(self) -> None:
		text = expanded_review_autofix_text()
		chain = text[text.index('echo "AUTOFIX_GATE_DET_SKIP_OVERRIDE pr=${PR_NUMBER} reason=force_review_marker"'):]
		chain = chain[:chain.index("# Size check uses")]
		self.assertLess(chain.index("elif gate_freshness_sync_fast_path; then"), chain.index("elif gate_forward_merge_fast_path; then"))
		branch = re.split(r"\n\s*else\n", chain.split("elif gate_forward_merge_fast_path; then", 1)[1], maxsplit=1)[0]
		# force-review wins: its branch precedes every fast path.
		self.assertLess(text.index('if [ "${FORCE_REVIEW}" = "true" ]; then'), text.index("elif gate_forward_merge_fast_path; then"))
		for line in ('DETERMINISTIC_SKIP="true"', 'DET_SKIP_REASON="forward_merge_clean"', 'SHOULD_RUN="false"',
				'SKIP_REASON="deterministic_skip_forward_merge_clean"',
				'echo "AUTOFIX_GATE_DET_SKIP_EVAL pr=${PR_NUMBER} skip=true reason=forward_merge_clean head=${pr_head_sha_gate}"'):
			self.assertIn(line, branch)

	def test_security_pass_rule_matches_the_freshness_fast_path(self) -> None:
		fn = _forward_merge_fn()
		for cond in ('[ "${SINGLE_ISSUE_SECURITY_PASS_ENABLED:-false}" != "false" ]',
				'&& [ -n "${DEFAULT_BRANCH:-}" ] && [ "${pr_base_ref}" = "${DEFAULT_BRANCH}" ]',
				'&& [ "${pr_head_repo}" = "${REPOSITORY}" ]',
				'&& ! [[ "${pr_head_ref}" =~ ${ORCH_INTEGRATION_BRANCH_PATTERN:-^orchestrator/project-} ]]',
				'&& [[ ",${pr_labels}," != *,e2e-smoke-test,* ]]'):
			self.assertIn(cond, fn)
		self.assertLess(fn.index("forward-merge-clean"), fn.index('DET_SKIP_SECURITY_PASS_REQUIRED="true"'))
		self.assertIn('"${REVIEW_FORWARD_MERGE_FAST_PATH_ENABLED:-true}"', fn)

	def test_workflow_passes_the_switch_to_the_gate_step_once(self) -> None:
		text = WORKFLOW.read_text(encoding="utf-8")
		line = "REVIEW_FORWARD_MERGE_FAST_PATH_ENABLED: ${{ vars.REVIEW_FORWARD_MERGE_FAST_PATH_ENABLED || 'true' }}"
		self.assertEqual(text.count(line), 1)
		step = text[text.index("        id: evaluate\n"):]
		step = step[:step.index("        run: |")]
		self.assertIn(line, step)

	def test_forward_merge_clean_skip_merges_with_a_merge_commit_never_squash(self) -> None:
		text = expanded_review_autofix_text()
		job = text[text.index("\n  deterministic-skip-merge:\n"):]
		chain = job[job.index('auto_merge_summary="disabled by ENABLE_AUTO_MERGE"'):]
		fm_start = chain.index("grep -Eq '^auto/forward-merge-stable-'; then")
		squash_start = chain.index('echo "Enabling auto-merge (squash) on PR #${PR_NUMBER}..."')
		self.assertLess(fm_start, squash_start)
		fm_branch = chain[fm_start:squash_start]
		self.assertIn('gh pr merge "${PR_NUMBER}" --repo "${REPOSITORY}" --merge --auto --match-head-commit "${PR_HEAD_SHA}"', fm_branch)
		self.assertIn('if [ "${FORWARD_MERGE_FALLBACK_AUTO_MERGE}" = "true" ]; then', fm_branch)
		self.assertIn('_pr_wait_for_required_checks "${PR_NUMBER}" "${PR_HEAD_SHA}"', fm_branch)
		merge_calls = [line for line in fm_branch.splitlines() if "gh pr merge" in line]
		self.assertEqual(len(merge_calls), 1)
		self.assertNotIn("--squash", merge_calls[0])
		self.assertNotIn("--rebase", merge_calls[0])
		# The route keys on the head ref only; no skip reason can bypass it.
		self.assertNotIn("DET_SKIP_REASON", chain[:fm_start])
		# The helper requires the same head-ref prefix the merge route keys on.
		helper = (REPO_ROOT / "scripts" / "review_head_gate.sh").read_text(encoding="utf-8")
		self.assertIn("REVIEW_HEAD_GATE_FORWARD_MERGE_REF_RE='^auto/forward-merge-stable-'", helper)
		self.assertIn("[[ \"${pr_head_ref}\" =~ ^auto/forward-merge-stable- ]] || return 1", _forward_merge_fn())


# --- Soft path class (merge-lease Phase 4, Refs #9781) -----------------------
# Paths in MERGE_LEASE_SOFT_PATHS do not force an update-branch on their own:
# when every shared path is soft, a real `git merge-tree` probe of the head
# against the compared base tip decides. Any shared hard path keeps
# reason=shared_paths, and a probe that cannot decide keeps overlap.

def _soft_git(cwd: Path, *args: str) -> str:
	env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(cwd), "GIT_CONFIG_NOSYSTEM": "1",
		"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
		"GIT_COMMITTER_EMAIL": "t@example.com"}
	res = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True)
	return res.stdout.strip()


def _soft_repo(conflict: bool) -> tuple[Path, str, str]:
	"""A repo with a base commit, a PR head (README.md line 1) and a newer base
	tip (README.md line 10, or line 1 again for a conflict). Returns
	(repo, head_sha, base_tip_sha)."""
	if shutil.which("git") is None:
		raise unittest.SkipTest("git binary not available in test environment")
	root = Path(tempfile.mkdtemp(prefix="pr_soft_paths_"))
	repo = root / "work"
	repo.mkdir()
	_soft_git(repo, "init", "-q", "-b", "main")
	(repo / "README.md").write_text("".join(f"line {i}\n" for i in range(1, 11)), encoding="utf-8")
	_soft_git(repo, "add", "README.md")
	_soft_git(repo, "commit", "-q", "-m", "base")
	_soft_git(repo, "checkout", "-q", "-b", "pr")
	lines = (repo / "README.md").read_text(encoding="utf-8").splitlines(keepends=True)
	lines[0] = "pr line 1\n"
	(repo / "README.md").write_text("".join(lines), encoding="utf-8")
	_soft_git(repo, "commit", "-q", "-am", "pr")
	head = _soft_git(repo, "rev-parse", "HEAD")
	_soft_git(repo, "checkout", "-q", "main")
	lines = (repo / "README.md").read_text(encoding="utf-8").splitlines(keepends=True)
	if conflict:
		lines[0] = "base line 1\n"
	else:
		lines[9] = "base line 10\n"
	(repo / "README.md").write_text("".join(lines), encoding="utf-8")
	_soft_git(repo, "commit", "-q", "-am", "base tip")
	tip = _soft_git(repo, "rev-parse", "HEAD")
	return repo, head, tip


def _soft_gate(repo: Path | None, head: str, compare_json: str, pr_files: list[str],
		env: dict[str, str] | None = None, prelude: str = "") -> tuple[int, str, list[str]]:
	cd = f"cd {shlex.quote(str(repo))} || exit 9\n" if repo is not None else ""
	body = f'{cd}{prelude}_pr_base_fresh_for_merge 7 {head} main; rc=$?; printf "%s\\n" "rc=${{rc}}"'
	full_env = {"GIT_CONFIG_NOSYSTEM": "1"}
	full_env.update(env or {})
	res = _run(body, compare_json=compare_json, pr_files_json=_pr_files(pr_files), env=full_env)
	assert res.returncode == 0, res.stderr
	rc = int([line for line in res.stdout.splitlines() if line.startswith("rc=")][-1][3:])
	return rc, res.stdout + res.stderr, res.calls  # type: ignore[attr-defined]


class SoftPathFreshness(unittest.TestCase):
	def test_soft_only_overlap_that_merges_cleanly_is_clean(self) -> None:
		repo, head, tip = _soft_repo(conflict=False)
		rc, out, calls = _soft_gate(repo, head, _compare(1, ["README.md"], [tip]), ["README.md"])
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=clean reason=soft_paths_merge_clean", out)
		self.assertIn("action=proceed soft_overlap=README.md", out)
		self.assertFalse(any("/update-branch" in c for c in calls))

	def test_soft_only_overlap_with_a_conflict_updates_the_branch(self) -> None:
		repo, head, tip = _soft_repo(conflict=True)
		rc, out, calls = _soft_gate(repo, head, _compare(1, ["README.md"], [tip]), ["README.md"])
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=overlap reason=soft_paths_conflict", out)
		self.assertIn("overlap=README.md soft_overlap=README.md", out)
		self.assertEqual(len([c for c in calls if "/update-branch" in c]), 1)

	def test_unknown_base_tip_keeps_overlap(self) -> None:
		repo, head, tip = _soft_repo(conflict=False)
		# Two commits gained but only one listed: the base tip is not trusted.
		rc, out, calls = _soft_gate(repo, head, _compare(2, ["README.md"], [tip]), ["README.md"])
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=soft_paths_probe_unknown", out)
		self.assertEqual(len([c for c in calls if "/update-branch" in c]), 1)

	def test_a_shared_hard_path_keeps_shared_paths_without_a_probe(self) -> None:
		repo, head, tip = _soft_repo(conflict=False)
		rc, out, _ = _soft_gate(repo, head, _compare(1, ["README.md", "scripts/x.sh"], [tip]), ["README.md", "scripts/x.sh"],
			prelude="_pr_merge_tree_probe() { echo PROBE_CALLED >&2; }\n")
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=shared_paths", out)
		self.assertIn("overlap=README.md,scripts/x.sh soft_overlap=-", out)
		self.assertNotIn("PROBE_CALLED", out)

	def test_class_off_keeps_todays_rule(self) -> None:
		repo, head, tip = _soft_repo(conflict=False)
		for value in ("none", "OFF", ""):
			with self.subTest(value=value):
				rc, out, _ = _soft_gate(repo, head, _compare(1, ["README.md"], [tip]), ["README.md"],
					env={"MERGE_LEASE_SOFT_PATHS": value})
				self.assertEqual(rc, 1, out)
				self.assertIn("reason=shared_paths", out)
				self.assertIn("soft_overlap=-", out)

	def test_prefix_entries_match_literally(self) -> None:
		body = """for p in agents.d/x.md agents.dx agents.d changelog.d/a/b.md README.md docs/README.md AGENTS.md; do
  if _merge_lease_soft_path "$p"; then echo "soft:$p"; else echo "hard:$p"; fi
done"""
		out = _run(body).stdout
		for p in ("agents.d/x.md", "changelog.d/a/b.md", "README.md", "AGENTS.md"):
			self.assertIn(f"soft:{p}", out)
		for p in ("agents.dx", "agents.d", "docs/README.md"):
			self.assertIn(f"hard:{p}", out)

	def test_glob_absolute_and_dotdot_entries_are_ignored_with_a_warning(self) -> None:
		res = _run("_merge_lease_soft_entries", env={"MERGE_LEASE_SOFT_PATHS": " docs/*.md , /etc/x, a/../b, README.md ,x?,[a]"})
		self.assertEqual(res.stdout.split(), ["README.md"])
		self.assertEqual(res.stderr.count("::warning::MERGE_LEASE_SOFT_PATHS entry"), 5)

	def test_unset_uses_the_documented_default(self) -> None:
		res = _run("_merge_lease_soft_entries")
		self.assertEqual(res.stdout.split(), ["README.md", "agents.md", "AGENTS.md", "docs/INVENTORY.md", "CHANGELOG.md", "agents.d/", "changelog.d/"])

	def _origin(self, repo: Path) -> Path:
		server = repo.parent / "server"
		bare = server / "owner" / "repo.git"
		bare.parent.mkdir(parents=True)
		_soft_git(repo.parent, "clone", "-q", "--bare", str(repo), str(bare))
		_soft_git(bare, "config", "uploadpack.allowAnySHA1InWant", "true")
		_soft_git(repo, "push", "-q", str(bare), "pr:refs/heads/pr")
		return server

	def test_outside_a_checkout_the_private_repository_fetches_and_cleans_up(self) -> None:
		repo, head, tip = _soft_repo(conflict=False)
		server = self._origin(repo)
		outside = repo.parent / "outside"
		outside.mkdir()
		runner_temp = repo.parent / "runner_temp"
		runner_temp.mkdir()
		env = {"GITHUB_SERVER_URL": f"file://{server}", "RUNNER_TEMP": str(runner_temp),
			"GIT_CEILING_DIRECTORIES": str(repo.parent)}
		rc, out, _ = _soft_gate(outside, head, _compare(1, ["README.md"], [tip]), ["README.md"], env=env,
			prelude="trap 'echo PRIOR_TRAP_RAN' EXIT\n")
		self.assertEqual(rc, 0, out)
		self.assertIn("PR_MERGE_TREE_PROBE_REPO outcome=created", out)
		self.assertIn("reason=soft_paths_merge_clean", out)
		self.assertIn("PRIOR_TRAP_RAN", out, "the caller's EXIT trap is chained, not replaced")
		self.assertEqual(list(runner_temp.glob("pr-merge-tree-probe.*")), [])

	def test_an_unreachable_origin_keeps_overlap(self) -> None:
		repo, head, tip = _soft_repo(conflict=False)
		outside = repo.parent / "outside"
		outside.mkdir()
		env = {"GITHUB_SERVER_URL": f"file://{repo.parent / 'missing'}", "RUNNER_TEMP": str(repo.parent),
			"GIT_CEILING_DIRECTORIES": str(repo.parent)}
		rc, out, _ = _soft_gate(outside, head, _compare(1, ["README.md"], [tip]), ["README.md"], env=env)
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=soft_paths_probe_unknown", out)

	def test_probe_repo_slug_with_dotdot_is_rejected(self) -> None:
		runner_temp = tempfile.mkdtemp(prefix="pr_probe_slug_")
		for slug, want in (("../foo", 1), ("a/b..c", 1), ("acme/consumer", 0)):
			res = _run('_pr_probe_repo_init; echo "rc=$?"', env={"_PR_PROBE_REPO_SLUG": slug, "RUNNER_TEMP": runner_temp})
			self.assertIn(f"rc={want}", res.stdout, (slug, res.stderr))
			self.assertEqual("PR_MERGE_TREE_PROBE_REPO outcome=unavailable reason=invalid_repository" in res.stderr, want == 1, slug)
		self.assertEqual(list(Path(runner_temp).glob("pr-merge-tree-probe.*")), [])

	def _rename_repo(self, pr_renames: bool) -> tuple[Path, str, str]:
		"""One side renames README.md to scripts/x.sh; the other edits README.md
		line 10. merge-ort follows the rename and merges cleanly."""
		if shutil.which("git") is None:
			raise unittest.SkipTest("git binary not available in test environment")
		repo = Path(tempfile.mkdtemp(prefix="pr_soft_rename_")) / "work"
		repo.mkdir()
		_soft_git(repo, "init", "-q", "-b", "main")
		(repo / "README.md").write_text("".join(f"line {i}\n" for i in range(1, 11)), encoding="utf-8")
		_soft_git(repo, "add", "README.md")
		_soft_git(repo, "commit", "-q", "-m", "base")
		shas = {}
		for branch, renames in (("pr", pr_renames), ("tip", not pr_renames)):
			_soft_git(repo, "checkout", "-q", "-b", branch, "main")
			if renames:
				(repo / "scripts").mkdir()
				_soft_git(repo, "mv", "README.md", "scripts/x.sh")
				_soft_git(repo, "commit", "-q", "-m", "rename")
			else:
				lines = (repo / "README.md").read_text(encoding="utf-8").splitlines(keepends=True)
				lines[9] = "edited line 10\n"
				(repo / "README.md").write_text("".join(lines), encoding="utf-8")
				_soft_git(repo, "commit", "-q", "-am", "edit")
			shas[branch] = _soft_git(repo, "rev-parse", "HEAD")
		_soft_git(repo, "checkout", "-q", "main")
		return repo, shas["pr"], shas["tip"]

	def test_a_soft_path_renamed_to_a_hard_path_by_the_pr_keeps_overlap(self) -> None:
		repo, head, tip = self._rename_repo(pr_renames=True)
		pr_files = json.dumps([[{"filename": "scripts/x.sh", "previous_filename": "README.md"}]])
		body = f'cd {shlex.quote(str(repo))} || exit 9\n_pr_base_fresh_for_merge 7 {head} main; rc=$?; printf "%s\\n" "rc=${{rc}}"'
		res = _run(body, compare_json=_compare(1, ["README.md"], [tip]), pr_files_json=pr_files, env={"GIT_CONFIG_NOSYSTEM": "1"})
		out = res.stdout + res.stderr
		self.assertIn("rc=1", res.stdout, out)
		self.assertIn("reason=soft_paths_probe_unknown", out)
		self.assertNotIn("soft_paths_merge_clean", out)

	def test_a_soft_path_renamed_to_a_hard_path_by_the_base_keeps_overlap(self) -> None:
		repo, head, tip = self._rename_repo(pr_renames=False)
		compare = json.dumps({"ahead_by": 1, "behind_by": 3, "commits": [{"sha": tip}],
			"files": [{"filename": "scripts/x.sh", "previous_filename": "README.md"}]})
		rc, out, _ = _soft_gate(repo, head, compare, ["README.md"])
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=soft_paths_probe_unknown", out)
		self.assertNotIn("soft_paths_merge_clean", out)

	def test_a_shared_path_holding_a_comma_is_classified_whole(self) -> None:
		path = "README.md,agents.d/x"
		rc, out, _ = _soft_gate(None, HEAD, _compare(1, [path], ["c" * 40]), [path],
			prelude='_pr_merge_tree_probe() { echo PROBE_CALLED >&2; _PR_PROBE_RESULT=none; }\n')
		self.assertEqual(rc, 1, out)
		self.assertIn("reason=shared_paths", out)
		self.assertNotIn("PROBE_CALLED", out)

	def test_a_non_string_file_name_fails_closed(self) -> None:
		"""A files page holding a non-string name makes the cached PR path list
		`*` (class on) and keeps a shared non-string name out of the soft split
		("/unsafe-path" gives shared_paths with no probe). Class off: unchanged."""
		body = (f'_pr_merge_tree_probe() {{ echo PROBE_CALLED >&2; _PR_PROBE_RESULT=none; }}\n'
			f'_pr_base_freshness 7 {HEAD} main; printf "reason=%s\\n" "$PR_BASE_FRESHNESS_LAST_REASON"; '
			'printf "PATHS<%s>\\n" "$PR_BASE_FRESHNESS_PR_PATHS"')
		pr_files = json.dumps([[{"filename": 5}, {"filename": "README.md"}]])
		compare = json.dumps({"ahead_by": 1, "behind_by": 3, "commits": [{"sha": "c" * 40}],
			"files": [{"filename": 5}, {"filename": "README.md"}]})
		on = _run(body, compare_json=compare, pr_files_json=pr_files)
		self.assertIn("PATHS<*>", on.stdout, on.stdout + on.stderr)
		self.assertIn("reason=shared_paths", on.stdout, on.stdout + on.stderr)
		self.assertNotIn("PROBE_CALLED", on.stdout + on.stderr)
		off = _run(body, compare_json=compare, pr_files_json=pr_files, env={"MERGE_LEASE_SOFT_PATHS": "none"})
		self.assertIn("PATHS<5\nREADME.md>", off.stdout, off.stdout + off.stderr)

	def test_non_soft_clean_lines_end_with_an_empty_soft_overlap(self) -> None:
		rc, out, _ = _gate(compare_json=_compare(2, ["docs/x.md"]), pr_files_json=_pr_files(["scripts/mine.sh"]))
		self.assertEqual(rc, 0)
		self.assertIn("reason=no_shared_paths behind_by=2 action=proceed soft_overlap=-", out)



# --- A new test that reads a file the other side changed (issue #12385) ---
# 2026-12-28: #12317 added a test reading scripts/stage_workflow_support.sh
# and #12293 changed that script. The paths were disjoint, so #12293 merged
# on a final CI that never ran the new test and `main` went red.

TR_SCRIPT = "scripts/stage_workflow_support.sh"
TR_PATCH = '@@ -0,0 +1,2 @@\n+def test_x():\n+    p = REPO / "scripts" / "stage_workflow_support.sh"'


def _patched_compare(ahead_by: int, files: list[dict], commits: list[str] | None = None) -> str:
	payload: dict = {"ahead_by": ahead_by, "behind_by": 3, "files": files}
	if commits is not None:
		payload["commits"] = [{"sha": sha} for sha in commits]
	return json.dumps(payload)


def _patched_pr_files(files: list[dict]) -> str:
	return json.dumps([files])


def _tf(filename: str, patch: str | None = None, status: str = "modified") -> dict:
	entry: dict = {"filename": filename, "status": status}
	if patch is not None:
		entry["patch"] = patch
	return entry


class TestReadsChangedFileFreshness(unittest.TestCase):
	def test_base_test_naming_a_pr_script_is_overlap(self) -> None:
		rc, out, calls = _gate(compare_json=_patched_compare(1, [_tf("tests/test_new.py", TR_PATCH, "added")]),
			pr_files_json=_patched_pr_files([_tf(TR_SCRIPT, "@@ -1 +1 @@\n-a\n+b")]))
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=overlap reason=test_reads_changed_file", out)
		self.assertIn(f"overlap={TR_SCRIPT}", out)
		self.assertIn(f"MERGE_BASE_FRESHNESS_TEST_READS pr=7 head_sha={HEAD} outcome=matched matched={TR_SCRIPT} test_files=1 no_patch=0", out)
		self.assertEqual(len([c for c in calls if "/update-branch" in c]), 1)

	def test_pr_test_naming_a_base_script_is_overlap(self) -> None:
		rc, out, calls = _gate(compare_json=_patched_compare(1, [_tf(TR_SCRIPT, "@@ -1 +1 @@\n-a\n+b")]),
			pr_files_json=_patched_pr_files([_tf("tests/test_new.py", TR_PATCH, "added")]))
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=overlap reason=test_reads_changed_file", out)
		self.assertIn(f"overlap={TR_SCRIPT}", out)
		self.assertEqual(len([c for c in calls if "/update-branch" in c]), 1)

	def test_removed_or_context_line_only_is_clean(self) -> None:
		patch = '@@ -1,2 +1,2 @@\n p = "stage_workflow_support.sh"\n-q = "stage_workflow_support.sh"\n+q = 1'
		rc, out, calls = _gate(compare_json=_patched_compare(1, [_tf("tests/test_old.py", patch)]),
			pr_files_json=_patched_pr_files([_tf(TR_SCRIPT, "@@\n+b")]))
		self.assertEqual(rc, 0, out)
		self.assertIn("reason=no_shared_paths", out)
		self.assertIn("MERGE_BASE_FRESHNESS_TEST_READS pr=7", out)
		self.assertIn("outcome=none matched=-", out)
		self.assertFalse(any("/update-branch" in c for c in calls))

	def test_longer_name_containing_the_basename_does_not_match(self) -> None:
		patch = '@@ -0,0 +1,3 @@\n+a = "old_stage_workflow_support.sh"\n+b = "stage_workflow_support.sh.bak"\n+c = "stage_workflow_support.shx"'
		rc, out, _ = _gate(compare_json=_patched_compare(1, [_tf("tests/test_new.py", patch, "added")]),
			pr_files_json=_patched_pr_files([_tf(TR_SCRIPT, "@@\n+b")]))
		self.assertEqual(rc, 0, out)
		self.assertIn("reason=no_shared_paths", out)

	def test_only_ci_yml_named_is_clean(self) -> None:
		patch = '@@ -0,0 +1 @@\n+CI = ROOT / ".github" / "workflows" / "ci.yml"'
		rc, out, _ = _gate(compare_json=_patched_compare(1, [_tf("tests/test_new.py", patch, "added")]),
			pr_files_json=_patched_pr_files([_tf(".github/workflows/ci.yml", "@@\n+b")]))
		self.assertEqual(rc, 0, out)
		self.assertIn("reason=no_shared_paths", out)
		self.assertIn("outcome=none matched=-", out)

	def test_soft_path_named_is_clean(self) -> None:
		patch = '@@ -0,0 +1 @@\n+README = ROOT / "README.md"'
		rc, out, _ = _gate(compare_json=_patched_compare(1, [_tf("tests/test_new.py", patch, "added")]),
			pr_files_json=_patched_pr_files([_tf("README.md", "@@\n+b")]))
		self.assertEqual(rc, 0, out)
		self.assertIn("reason=no_shared_paths", out)
		self.assertIn("outcome=none matched=-", out)

	def test_missing_patch_keeps_outcome_and_logs_count(self) -> None:
		rc, out, _ = _gate(compare_json=_patched_compare(1, [_tf("tests/test_huge.py")]),
			pr_files_json=_patched_pr_files([_tf(TR_SCRIPT, "@@\n+b")]))
		self.assertEqual(rc, 0, out)
		self.assertIn("reason=no_shared_paths", out)
		self.assertIn("outcome=none matched=- test_files=1 no_patch=1", out)

	def test_disabled_switch_skips_the_scan(self) -> None:
		rc, out, calls = _gate(compare_json=_patched_compare(1, [_tf("tests/test_new.py", TR_PATCH, "added")]),
			pr_files_json=_patched_pr_files([_tf(TR_SCRIPT, "@@\n+b")]), env={"MERGE_BASE_FRESHNESS_ENABLED": "false"})
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=disabled", out)
		self.assertEqual(calls, [])
		self.assertNotIn("MERGE_BASE_FRESHNESS_TEST_READS", out)

	def test_soft_merge_clean_still_checks_test_reads(self) -> None:
		repo, head, tip = _soft_repo(conflict=False)
		compare = _patched_compare(1, [_tf("README.md", "@@\n+x"),
			_tf("tests/test_new.py", '@@ -0,0 +1 @@\n+S = ROOT / "scripts" / "mine.sh"', "added")], [tip])
		rc, out, calls = _soft_gate(repo, head, compare, ["README.md", "scripts/mine.sh"])
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=overlap reason=test_reads_changed_file", out)
		self.assertIn("overlap=scripts/mine.sh soft_overlap=README.md", out)
		self.assertEqual(len([c for c in calls if "/update-branch" in c]), 1)

	def test_no_additional_gh_calls(self) -> None:
		cases = (
			(_patched_compare(1, [_tf("tests/test_new.py", TR_PATCH, "added")]), 1),
			(_patched_compare(1, [_tf("tests/test_new.py", '@@\n+x = 1', "added")]), 0),
		)
		for compare, want_rc in cases:
			with self.subTest(want_rc=want_rc):
				rc, out, calls = _gate(compare_json=compare, pr_files_json=_patched_pr_files([_tf(TR_SCRIPT, "@@\n+b")]))
				self.assertEqual(rc, want_rc, out)
				before = calls
				for i, call in enumerate(calls):
					if "/update-branch" in call:
						before = calls[:i]
						break
				self.assertEqual(len([c for c in before if "/compare/" in c]), 1, calls)
				self.assertEqual(len([c for c in before if "/files" in c]), 1, calls)
				if want_rc == 0:
					# Same reads as a fixture with no patch text at all.
					_, _, baseline = _gate(compare_json=_compare(1, ["tests/test_new.py"]), pr_files_json=_pr_files([TR_SCRIPT]))
					self.assertEqual(calls, baseline)

	def test_direct_call_stdout_is_one_word(self) -> None:
		body = f'out="$(_pr_base_freshness 7 {HEAD} main)"; printf "OUT<%s>\\n" "${{out}}"'
		res = _run(body, compare_json=_patched_compare(1, [_tf("tests/test_new.py", TR_PATCH, "added")]),
			pr_files_json=_patched_pr_files([_tf(TR_SCRIPT, "@@\n+b")]))
		self.assertIn("OUT<overlap>", res.stdout, res.stdout + res.stderr)
		self.assertNotIn("MERGE_BASE_FRESHNESS_TEST_READS", res.stdout)
		self.assertIn("MERGE_BASE_FRESHNESS_TEST_READS pr=7", res.stderr)

	def test_test_read_overlap_dispatches_the_full_suite(self) -> None:
		# ci_sync_quick.sh recomputes the overlap as a path intersection, which
		# is empty for a test-read match, so a quick or delta run would never
		# run the test. The same green approved head and overlap without this
		# reason takes the delta arm (tests/test_ci_sync_quick_delta.py).
		import importlib.util
		spec = importlib.util.spec_from_file_location("ci_sync_quick_base_helpers_12385", Path(__file__).with_name("test_ci_sync_quick.py"))
		sq = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(sq)  # type: ignore[union-attr]
		with tempfile.TemporaryDirectory() as tmp:
			result, gh_calls, _ = sq._dispatch(Path(tmp), overlap=TR_SCRIPT, green=True,
				env={"MERGE_BASE_SYNC_DELTA_CI_ENABLED": "true", "PR_BASE_FRESHNESS_LAST_REASON": "test_reads_changed_file"})
		runs = sq._dispatches(gh_calls)
		self.assertEqual(len(runs), 1, result.stdout + result.stderr)
		self.assertFalse(any("sync_quick" in arg for arg in runs[0]), runs)
		self.assertIn("reason=test_reads_changed_file sync_quick=false", result.stdout)


# --- Release-gate merge hold (issue #10344, Refs #10303) ---
# 2026-11-29: PR #10311 merged into `stable` 93 minutes into release gate run
# 46234788999, whose release job then refused to publish (RELEASE_STALE_TIP).

STABLE_ARGS = f"7 {HEAD} stable"
GATE_PATH = ".github/workflows/test-and-mark-stable.yml"


def _gate_run(run_id: int, status: str, minutes_ago: float, *, title: str = "Test & Mark Stable Release",
		branch: str = "stable") -> dict:
	from datetime import datetime, timedelta, timezone
	created = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
	return {"id": run_id, "status": status, "conclusion": None, "head_branch": branch, "display_title": title,
		"path": GATE_PATH, "created_at": created}


def _hold_gate(runs: list[dict] | None = None, *, args: str = STABLE_ARGS, env: dict[str, str] | None = None,
		gate_runs_json: str | None = None) -> tuple[int, str, list[str]]:
	full_env = {"GATE_RUNS_JSON": gate_runs_json if gate_runs_json is not None else json.dumps({"workflow_runs": runs or []})}
	if env:
		full_env.update(env)
	return _gate(args=args, compare_json=_compare(0, []), pr_files_json=_pr_files(["a.py"]), env=full_env)


def _gate_reads(calls: list[str]) -> list[str]:
	return [c for c in calls if "/actions/workflows/test-and-mark-stable.yml/runs" in c]


class ReleaseGateMergeHold(unittest.TestCase):
	def test_stable_merge_deferred_while_release_gate_in_flight(self) -> None:
		rc, out, calls = _hold_gate([_gate_run(46234788999, "in_progress", 87)])
		self.assertEqual(rc, 1, out)
		self.assertIn(f"RELEASE_GATE_MERGE_HOLD outcome=deferred pr=7 head={HEAD} base=stable gate_run=46234788999 gate_age_min=87 max=300", out)
		self.assertIn("outcome=release_gate_hold reason=release_gate_active action=defer", out)
		reads = _gate_reads(calls)
		self.assertEqual(len(reads), 1)
		self.assertIn("branch=stable", reads[0])
		# The hold acts before any branch update or lease call.
		self.assertEqual(calls[-1], reads[0])
		self.assertFalse(any("/update-branch" in c for c in calls))
		self.assertNotIn("[merge-lease]", out)

	def test_side_channel_reports_the_hold(self) -> None:
		body = (f'_pr_base_fresh_for_merge {STABLE_ARGS}; rc=$?; '
			'printf "rc=%s outcome=%s reason=%s\\n" "${rc}" "${PR_BASE_FRESHNESS_OUTCOME}" "${PR_BASE_FRESHNESS_LAST_REASON}"')
		res = _run(body, compare_json=_compare(0, []), pr_files_json=_pr_files(["a.py"]),
			env={"GATE_RUNS_JSON": json.dumps({"workflow_runs": [_gate_run(1, "queued", 5)]})})
		self.assertEqual(res.returncode, 0, res.stderr)
		self.assertIn("rc=1 outcome=release_gate_hold reason=release_gate_active", res.stdout)

	def test_finished_gate_does_not_hold(self) -> None:
		run = _gate_run(5, "completed", 87)
		run["conclusion"] = "failure"
		rc, out, _ = _hold_gate([run])
		self.assertEqual(rc, 0, out)
		self.assertIn("RELEASE_GATE_MERGE_HOLD outcome=clear pr=7 base=stable", out)
		self.assertIn("outcome=fresh", out)

	def test_gate_past_the_bound_does_not_hold(self) -> None:
		rc, out, _ = _hold_gate([_gate_run(6, "in_progress", 301)])
		self.assertEqual(rc, 0, out)
		self.assertIn("RELEASE_GATE_MERGE_HOLD outcome=bound_reached pr=7", out)
		self.assertIn("gate_run=6 gate_age_min=301 max=300", out)
		rc, out, _ = _hold_gate([_gate_run(6, "in_progress", 50)], env={"RELEASE_GATE_MERGE_HOLD_MAX_MINUTES": "45"})
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=bound_reached", out)

	def test_gate_only_and_dry_run_gates_do_not_hold_stable_merge(self) -> None:
		for title in ("Test & Mark Stable Release [cycle:1]", "Test & Mark Stable Release [gate_only]",
				"Test & Mark Stable Release [dry_run]"):
			rc, out, _ = _hold_gate([_gate_run(8, "in_progress", 30, title=title)])
			self.assertEqual(rc, 0, (title, out))
			self.assertIn("RELEASE_GATE_MERGE_HOLD outcome=clear", out, title)
		# A gate on another branch (the promote cycle's gate on main) does not hold either.
		rc, out, _ = _hold_gate([_gate_run(9, "in_progress", 30, branch="main")])
		self.assertEqual(rc, 0, out)
		self.assertIn("RELEASE_GATE_MERGE_HOLD outcome=clear", out)

	def test_main_base_is_never_held_and_reads_no_gate_runs(self) -> None:
		rc, out, calls = _hold_gate([_gate_run(10, "in_progress", 30, branch="main")], args=f"7 {HEAD} main")
		self.assertEqual(rc, 0, out)
		self.assertNotIn("RELEASE_GATE_MERGE_HOLD", out)
		self.assertEqual(_gate_reads(calls), [])
		rc, out, calls = _hold_gate([_gate_run(10, "in_progress", 30)], args=f"7 {HEAD} main")
		self.assertEqual(rc, 0, out)
		self.assertEqual(_gate_reads(calls), [])

	def test_unreadable_listing_fails_open(self) -> None:
		for listing in ("", "not json", json.dumps({"message": "Not Found"})):
			rc, out, _ = _hold_gate(gate_runs_json=listing)
			self.assertEqual(rc, 0, (listing, out))
			self.assertIn("::warning::RELEASE_GATE_MERGE_HOLD outcome=runs_unreadable pr=7 base=stable", out)

	def test_zero_disables_and_invalid_uses_the_default(self) -> None:
		rc, out, calls = _hold_gate([_gate_run(11, "in_progress", 30)], env={"RELEASE_GATE_MERGE_HOLD_MAX_MINUTES": "0"})
		self.assertEqual(rc, 0, out)
		self.assertIn("RELEASE_GATE_MERGE_HOLD outcome=disabled pr=7 base=stable", out)
		self.assertEqual(_gate_reads(calls), [])
		rc, out, _ = _hold_gate([_gate_run(11, "in_progress", 30)], env={"RELEASE_GATE_MERGE_HOLD_MAX_MINUTES": "abc"})
		self.assertEqual(rc, 1, out)
		self.assertIn("RELEASE_GATE_MERGE_HOLD_MAX_MINUTES must be an integer from 0 to 99999; using 300.", out)
		self.assertIn("max=300", out)

	def test_hold_branch_is_configurable_and_validated(self) -> None:
		rc, out, calls = _hold_gate([_gate_run(12, "in_progress", 30, branch="release")], args=f"7 {HEAD} release",
			env={"RELEASE_GATE_MERGE_HOLD_BRANCH": "release"})
		self.assertEqual(rc, 1, out)
		self.assertIn("base=release gate_run=12", out)
		rc, out, _ = _hold_gate([_gate_run(13, "in_progress", 30)], env={"RELEASE_GATE_MERGE_HOLD_BRANCH": "../x"})
		self.assertEqual(rc, 1, out)
		self.assertIn("RELEASE_GATE_MERGE_HOLD_BRANCH must match", out)

	def test_merge_train_cache_is_reused_without_a_read(self) -> None:
		# §14: the merge-train tick's in-flight listing (_MT_LEASE_RUNS_JSON,
		# repository-wide, every run carries its own path) answers the hold.
		other = _gate_run(20, "in_progress", 10)
		other["path"] = ".github/workflows/ci.yml"
		cache = json.dumps([other, _gate_run(21, "queued", 12)])
		rc, out, calls = _hold_gate(gate_runs_json="", env={"_MT_LEASE_RUNS_STATE": "ok", "_MT_LEASE_RUNS_JSON": cache})
		self.assertEqual(rc, 1, out)
		self.assertIn("RELEASE_GATE_MERGE_HOLD outcome=deferred pr=7", out)
		self.assertIn("gate_run=21 gate_age_min=12", out)
		self.assertEqual(_gate_reads(calls), [])
		# A cached run of another workflow, or one without a path, does not hold.
		pathless = _gate_run(22, "in_progress", 10)
		del pathless["path"]
		rc, out, calls = _hold_gate(gate_runs_json="", env={"_MT_LEASE_RUNS_STATE": "ok",
			"_MT_LEASE_RUNS_JSON": json.dumps([other, pathless])})
		self.assertEqual(rc, 0, out)
		self.assertIn("RELEASE_GATE_MERGE_HOLD outcome=clear pr=7 base=stable", out)
		self.assertEqual(_gate_reads(calls), [])
		# An unfilled cache falls back to the one workflow-scoped read.
		rc, out, calls = _hold_gate([_gate_run(23, "in_progress", 10)], env={"_MT_LEASE_RUNS_STATE": "failed", "_MT_LEASE_RUNS_JSON": cache})
		self.assertEqual(rc, 1, out)
		self.assertIn("gate_run=23", out)
		self.assertEqual(len(_gate_reads(calls)), 1)

	def test_enable_auto_merge_maps_the_hold_to_its_own_reason(self) -> None:
		text = ENABLE_AUTO_MERGE.read_text(encoding="utf-8")
		start = text.index("base_freshness_defer_reason()")
		fn = text[start:text.index("\n}\n", start)]
		self.assertIn('= "release_gate_hold" ]; then', fn)
		self.assertIn('echo "release_gate_hold"', fn)



# Issue #12869 (consumer AI Review run 53176722681, PR #469): one failed read
# gave `unknown`, the deterministic-skip job deferred and ended, and nothing
# retried the green PR before the two-hour stall limit. A caller may now opt
# in (PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS) to wait and read again, and a
# failed read logs a fixed class token (MERGE_BASE_FRESHNESS_READ).
RETRY_DELAYS = "30 120 420"
_RETRY_STUBS = r"""
sleep() { echo "SLEEP $1" >> "${CALL_LOG}"; }
_seq_next() {
  local seq_name="$1" seq_list="$2" seq_n seq_idx
  local -a seq_arr=()
  seq_n="$(cat "${CALL_LOG}.${seq_name}" 2>/dev/null || echo 0)"
  seq_n=$((seq_n + 1))
  echo "${seq_n}" > "${CALL_LOG}.${seq_name}"
  IFS=, read -r -a seq_arr <<<"${seq_list}"
  seq_idx=$((seq_n - 1))
  [ "${seq_idx}" -lt "${#seq_arr[@]}" ] || seq_idx=$(( ${#seq_arr[@]} - 1 ))
  echo "${seq_arr[${seq_idx}]}"
}
_seq_fail() { [ -z "${READ_STDERR:-}" ] || printf '%s\n' "${READ_STDERR}" >&2; return "${READ_RC:-1}"; }
_safe_gh_jq() {
  printf '%s\n' "$*" >> "${CALL_LOG}"
  case "$*" in
    *"/update-branch"*) return "${UPDATE_RC}" ;;
    *"/compare/"*) if [ "$(_seq_next compare "${COMPARE_SEQ:-ok}")" = fail ]; then _seq_fail; return; fi; printf '%s' "${COMPARE_JSON}" ;;
    *"/files"*) if [ "$(_seq_next files "${FILES_SEQ:-ok}")" = fail ]; then _seq_fail; return; fi; printf '%s' "${PR_FILES_JSON}" ;;
    *"/actions/workflows/test-and-mark-stable.yml/runs"*) [ -n "${GATE_RUNS_JSON}" ] || return 1; printf '%s' "${GATE_RUNS_JSON}" ;;
    *"/pulls/"*) printf '%s' "${PR_JSON}" ;;
    *) printf '%s' '{}' ;;
  esac
}
"""


def _retry_gate(*, args: str = f"7 {HEAD} main", delays: str | None = RETRY_DELAYS, extra: str = "",
		env: dict[str, str] | None = None, **kw) -> tuple[int, str, list[str]]:
	prefix = "" if delays is None else f"PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS={shlex.quote(delays)} "
	body = _RETRY_STUBS + extra + f'\n{prefix}_pr_base_fresh_for_merge {args}; rc=$?; printf "%s\\n" "rc=${{rc}}"'
	full_env = {"READ_STDERR": "", "READ_RC": "1"}
	if env:
		full_env.update(env)
	call_log = Path(os.environ.get("TMPDIR", "/tmp")) / f"pr_base_freshness_calls_{os.getpid()}.log"
	for suffix in (".compare", ".files"):
		Path(str(call_log) + suffix).unlink(missing_ok=True)
	res = _run(body, env=full_env, **kw)
	for suffix in (".compare", ".files"):
		Path(str(call_log) + suffix).unlink(missing_ok=True)
	assert res.returncode == 0, res.stderr
	rc = int([line for line in res.stdout.splitlines() if line.startswith("rc=")][-1][3:])
	return rc, res.stdout + res.stderr, res.calls  # type: ignore[attr-defined]


def _sleeps(calls: list[str]) -> list[str]:
	return [c for c in calls if c.startswith("SLEEP ")]


class UnknownOutcomeRetry(unittest.TestCase):
	def test_unknown_then_fresh_merges_on_second_try(self) -> None:
		rc, out, calls = _retry_gate(compare_json=_compare(0, []), env={"COMPARE_SEQ": "fail,ok"})
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=fresh", out)
		self.assertEqual(_sleeps(calls), ["SLEEP 30"])
		self.assertEqual(len([c for c in calls if "/compare/" in c]), 2)
		self.assertIn("MERGE_BASE_FRESHNESS_READ pr=7 read=compare attempt=1 class=unknown", out)
		self.assertIn("checking again in 30s (attempt 2 of 4)", out)
		self.assertNotIn("outcome=unknown", out)

	def test_unknown_every_time_defers_after_last_try(self) -> None:
		rc, out, calls = _retry_gate(compare_json=_compare(0, []), env={"COMPARE_SEQ": "fail"})
		self.assertEqual(rc, 1)
		self.assertEqual(_sleeps(calls), ["SLEEP 30", "SLEEP 120", "SLEEP 420"])
		self.assertEqual(len([c for c in calls if "/compare/" in c]), 4)
		for attempt in range(1, 5):
			self.assertIn(f"MERGE_BASE_FRESHNESS_READ pr=7 read=compare attempt={attempt} class=unknown", out)
		self.assertEqual(out.count("outcome=unknown reason=compare_failed action=defer"), 1)
		self.assertIn(f"::warning::MERGE_BASE_FRESHNESS pr=7 head_sha={HEAD} base=main outcome=unknown reason=compare_failed action=defer", out)
		self.assertFalse(any("/update-branch" in c for c in calls))

	def test_no_setting_keeps_todays_single_read(self) -> None:
		rc, out, calls = _retry_gate(delays=None, compare_json=_compare(0, []), env={"COMPARE_SEQ": "fail,ok"})
		self.assertEqual(rc, 1)
		self.assertEqual(_sleeps(calls), [])
		self.assertEqual(len([c for c in calls if "/compare/" in c]), 1)
		self.assertIn("outcome=unknown reason=compare_failed action=defer", out)

	def test_pr_files_failed_then_clean(self) -> None:
		rc, out, calls = _retry_gate(compare_json=_compare(2, ["docs/x.md"]), pr_files_json=_pr_files(["a.py"]),
			env={"FILES_SEQ": "fail,ok", "READ_STDERR": "gh: Not Found (HTTP 404)"})
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=clean", out)
		self.assertEqual(_sleeps(calls), ["SLEEP 30"])
		self.assertEqual(len([c for c in calls if "/files" in c]), 2, "the second try reads the files again")
		self.assertIn("MERGE_BASE_FRESHNESS_READ pr=7 read=files attempt=1 class=http_404", out)

	def test_pr_files_failed_cached_branch_logs_cache_or_read(self) -> None:
		extra = r"""
gh_pr_cached_read() {
  printf 'CACHED %s\n' "$*" >> "${CALL_LOG}"
  if [ "$(_seq_next files "${FILES_SEQ:-ok}")" = fail ]; then return 1; fi
  printf '%s' '[{"filename":"a.py"}]'
}
"""
		rc, out, calls = _retry_gate(compare_json=_compare(2, ["docs/x.md"]), extra=extra,
			env={"FILES_SEQ": "fail,ok", "GH_PR_READ_CACHE_JOB": "1"})
		self.assertEqual(rc, 0, out)
		self.assertIn("outcome=clean", out)
		self.assertEqual(len([c for c in calls if c.startswith("CACHED files")]), 2)
		self.assertIn("MERGE_BASE_FRESHNESS_READ pr=7 read=files attempt=1 class=cache_or_read", out)

	def test_overlap_and_lease_wait_never_wait(self) -> None:
		rc, out, calls = _retry_gate(compare_json=_compare(1, ["a.py"]), pr_files_json=_pr_files(["a.py"]))
		self.assertEqual(rc, 1)
		self.assertIn("outcome=overlap", out)
		self.assertEqual(_sleeps(calls), [])
		lease = '_merge_lease_gate() { MERGE_LEASE_REASON=held; MERGE_LEASE_BLOCKER=9; return 1; }\n'
		rc, out, calls = _retry_gate(compare_json=_compare(0, []), extra=lease)
		self.assertEqual(rc, 1)
		self.assertIn("action=lease_wait", out)
		self.assertEqual(_sleeps(calls), [])

	def test_empty_or_malformed_setting_never_waits(self) -> None:
		for value in ("", "abc", "601", "1 2 3 4 5", "010", "  ", "30\t120"):
			with self.subTest(value=value):
				rc, out, calls = _retry_gate(delays=value, compare_json=_compare(0, []), env={"COMPARE_SEQ": "fail,ok"})
				self.assertEqual(rc, 1)
				self.assertEqual(_sleeps(calls), [])
				warning = "PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS ignored (invalid value); not waiting"
				if value:
					self.assertIn(warning, out)
					if value.strip():
						self.assertNotIn(value.strip(), out.replace(warning, ""))
				else:
					self.assertNotIn(warning, out)

	def test_valid_boundaries_are_accepted(self) -> None:
		rc, out, calls = _retry_gate(delays="0 600", compare_json=_compare(0, []), env={"COMPARE_SEQ": "fail"})
		self.assertEqual(rc, 1)
		self.assertEqual(_sleeps(calls), ["SLEEP 0", "SLEEP 600"])
		self.assertNotIn("ignored (invalid value)", out)

	def test_release_gate_hold_still_wins(self) -> None:
		env = {"COMPARE_SEQ": "fail,ok", "GATE_RUNS_JSON": json.dumps({"workflow_runs": [_gate_run(1, "in_progress", 5)]})}
		rc, out, calls = _retry_gate(args=STABLE_ARGS, compare_json=_compare(0, []), env=env)
		self.assertEqual(rc, 1)
		self.assertEqual(_sleeps(calls), ["SLEEP 30"])
		self.assertIn("outcome=release_gate_hold reason=release_gate_active action=defer", out)
		reads = _gate_reads(calls)
		self.assertEqual(len(reads), 1)
		self.assertGreater(calls.index(reads[0]), max(i for i, c in enumerate(calls) if "/compare/" in c))

	def test_no_lease_call_before_last_read(self) -> None:
		lease = '_merge_lease_gate() { echo "LEASE $*" >> "${CALL_LOG}"; return 0; }\n'
		rc, out, calls = _retry_gate(compare_json=_compare(0, []), extra=lease, env={"COMPARE_SEQ": "fail,fail,ok"})
		self.assertEqual(rc, 0, out)
		lease_idx = [i for i, c in enumerate(calls) if c.startswith("LEASE ")]
		compare_idx = [i for i, c in enumerate(calls) if "/compare/" in c]
		self.assertEqual(len(compare_idx), 3)
		self.assertTrue(lease_idx)
		self.assertGreater(min(lease_idx), max(compare_idx))

	def test_read_failure_class_logged_without_response_text(self) -> None:
		secret = '{"message":"SECRET-BODY-do-not-log token=ghp_abc"}'
		cases = [
			("gh: Bad Gateway (HTTP 502)\n" + secret, "1", "http_502"),
			("gh: API rate limit exceeded for installation (HTTP 403)", "1", "rate_limited"),
			("", "75", "rate_limited"),
			("Post https://api.github.com/graphql: dial tcp: i/o timeout", "1", "network"),
			("something odd", "1", "unknown"),
		]
		for stderr, read_rc, klass in cases:
			with self.subTest(klass=klass, stderr=stderr[:20]):
				rc, out, _ = _retry_gate(delays=None, compare_json=_compare(0, []),
					env={"COMPARE_SEQ": "fail", "READ_STDERR": stderr, "READ_RC": read_rc})
				self.assertEqual(rc, 1)
				self.assertIn(f"MERGE_BASE_FRESHNESS_READ pr=7 read=compare attempt=1 class={klass}", out)
				self.assertNotIn("SECRET-BODY", out)
				self.assertNotIn("ghp_abc", out)
				self.assertNotIn("i/o timeout", out)
		# A read that succeeded with a body that does not parse.
		rc, out, _ = _retry_gate(delays=None, compare_json="not json SECRET-BODY")
		self.assertEqual(rc, 1)
		self.assertIn("MERGE_BASE_FRESHNESS_READ pr=7 read=compare attempt=1 class=parse", out)
		self.assertNotIn("SECRET-BODY", out)
		# The read log goes to stderr, so the gate's stdout stays one word.
		res = _run(_RETRY_STUBS + f"_pr_base_freshness 7 {HEAD} main", env={"COMPARE_SEQ": "fail", "READ_STDERR": "x (HTTP 500)"})
		self.assertEqual(res.stdout.strip(), "unknown")
		self.assertIn("class=http_500", res.stderr)
		for suffix in (".compare", ".files"):
			(Path(os.environ.get("TMPDIR", "/tmp")) / f"pr_base_freshness_calls_{os.getpid()}.log{suffix}").unlink(missing_ok=True)

	def test_unparsable_files_body_is_unknown_not_clean(self) -> None:
		# A files read that exits 0 with a body jq cannot parse must not read
		# as an empty overlap (clean): it is pr_files_failed, logged as parse.
		rc, out, calls = _retry_gate(delays=None, compare_json=_compare(2, ["docs/x.md"]), pr_files_json="[{not json")
		self.assertEqual(rc, 1, out)
		self.assertIn("outcome=unknown reason=pr_files_failed action=defer", out)
		self.assertNotIn("outcome=clean", out)
		self.assertIn("MERGE_BASE_FRESHNESS_READ pr=7 read=files attempt=1 class=parse", out)

	def test_only_review_job_scripts_set_retry_delays(self) -> None:
		assign = re.compile(r"(?<![A-Za-z0-9_])(export\s+)?PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS=")
		setters: dict[str, int] = {}
		for root in ("scripts", ".github/workflows", "workflow-templates"):
			base = REPO_ROOT / root
			if not base.is_dir():
				continue
			for path in sorted(base.rglob("*")):
				if not path.is_file() or path.suffix not in (".sh", ".yml", ".yaml", ".py", ""):
					continue
				try:
					text = path.read_text(encoding="utf-8")
				except (UnicodeDecodeError, OSError):
					continue
				matches = assign.findall(text)
				if matches:
					self.assertNotIn("export", "".join(matches), path)
					setters[str(path.relative_to(REPO_ROOT))] = len(matches)
		self.assertEqual(setters, {
			"scripts/review_autofix_step_deterministic_skip_merge.sh": 4,
			"scripts/review_enable_auto_merge.sh": 2,
		})
		det = (REPO_ROOT / "scripts" / "review_autofix_step_deterministic_skip_merge.sh").read_text(encoding="utf-8")
		self.assertIn('DET_SKIP_FRESHNESS_UNKNOWN_RETRY_DELAYS="30 120 420"', det)
		self.assertEqual(det.count('PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS="${DET_SKIP_FRESHNESS_UNKNOWN_RETRY_DELAYS}" '), 4)
		self.assertNotIn("the review sweep retries)", det)
		self.assertIn("stall recovery picks the PR up", det)
		eam = ENABLE_AUTO_MERGE.read_text(encoding="utf-8")
		self.assertIn('REVIEW_EAM_FRESHNESS_UNKNOWN_RETRY_DELAYS="30 120 420"', eam)
		self.assertEqual(eam.count('PR_BASE_FRESHNESS_UNKNOWN_RETRY_DELAYS="${REVIEW_EAM_FRESHNESS_UNKNOWN_RETRY_DELAYS}" '), 2)

if __name__ == "__main__":
	unittest.main()
