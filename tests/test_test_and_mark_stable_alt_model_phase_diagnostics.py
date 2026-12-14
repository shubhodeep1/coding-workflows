#!/usr/bin/env python3
"""Alt-model release-gate diagnostics (release gate run 45567683554, Refs #10303).

In that run the alt-model wait timed out with the smoke issue still in
`ai:awaiting-approval`, and the capture step reported every phase run as
"not found": it lists the reusable clarify.yml / plan.yml / implement.yml,
which have no runs of their own in this repository (the work runs under
internal-*.yml). These tests run the shipped step bodies against shell-function
fakes and check that:

- the capture step falls back to one repo-wide run list matched on the smoke
  issue title, and fails open when that list cannot be read;
- a timed-out wait logs the state of each implement run for the issue before
  the unchanged `::error::` line and exit 1;
- watch timeouts and the #9532 rule are unchanged.

The fakes are shell functions prepended to the step script, not executables on
PATH, so the tests also run where the temp dir is mounted noexec. The moved
bodies live in scripts/test_and_mark_stable_alt_model_runs.sh, which the steps
source from the checkout, so the steps run with the repository root as cwd.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test-and-mark-stable.yml"
HELPER_REL = "scripts/test_and_mark_stable_alt_model_runs.sh"
HELPER = REPO_ROOT / HELPER_REL

CREATE_STEP = "      - name: Create alt-model smoke issue\n"
WAIT_STEP = "      - name: Wait for clarify→plan→implement (alt-model)\n"
CAPTURE_STEP = "      - name: Capture alt-model phase run ids\n"
ORPHAN_JOB = "\n  orphan-workflows-test:\n"

RUN_ID = "777"
TITLE = f"[E2E Smoke Test alt-model] update canary (run {RUN_ID})"
TITLE_LITERAL = '"[E2E Smoke Test alt-model] update canary (run ${GITHUB_RUN_ID})"'

FAKES = r"""gh() {
  local path="${2:-}"
  printf '%s\n' "${path}" >> "${FAKE_DIR}/gh.log"
  local filter=""
  if [ "${3:-}" = "--jq" ]; then filter="${4:-}"; fi
  case "${path}" in
    */actions/workflows/*/runs\?*)
      jq -r "${filter}" < "${FAKE_DIR}/wf_runs.json"
      return $?
      ;;
    */actions/runs\?*)
      case "$(cat "${FAKE_DIR}/repo_mode")" in
        fail) return 1 ;;
        error_body) printf '%s\n' '{"message": "API rate limit exceeded", "status": "403"}'; return 0 ;;
        *)
          local page="${path##*&page=}"
          if [ -f "${FAKE_DIR}/repo_fail_p${page}" ]; then return 1; fi
          if [ -f "${FAKE_DIR}/repo_runs_p${page}.json" ]; then
            cat "${FAKE_DIR}/repo_runs_p${page}.json"
          else
            cat "${FAKE_DIR}/repo_runs.json"
          fi
          return 0
          ;;
      esac
      ;;
    */comments) return 0 ;;
    */issues/*)
      printf '%s\n' "ai:awaiting-approval"
      return 0
      ;;
  esac
  return 1
}
# Defined here so the steps skip sourcing scripts/gh_helpers.sh, whose
# gh_api_retry calls `gh api -i ...` and would miss the fake's path cases.
gh_api_retry() { gh api "$@"; }
timeout() { shift; "$@"; }
sleep() { :; }
date() {
  if [ "${1:-}" = "+%s" ]; then
    local n
    n=$(cat "${FAKE_DIR}/now" 2>/dev/null || echo 1795922311)
    echo $(( n + 1000 )) > "${FAKE_DIR}/now"
    echo "${n}"
    return 0
  fi
  command date "$@"
}
"""


def _workflow() -> str:
	return WORKFLOW.read_text(encoding="utf-8")


def _helper() -> str:
	return HELPER.read_text(encoding="utf-8")


def _step_text(marker: str) -> str:
	wf = _workflow()
	start = wf.index(marker)
	end = wf.find("\n      - name:", start + len(marker))
	return wf[start:end if end != -1 else len(wf)]


def _run_body(marker: str) -> str:
	lines = _step_text(marker).splitlines()
	run_idx = next(i for i, line in enumerate(lines) if line.strip() == "run: |")
	body = []
	for line in lines[run_idx + 1:]:
		if line.strip() == "":
			body.append("")
			continue
		if not line.startswith("          "):
			# A less-indented line (e.g. the comment block above the next
			# step on main) ends the run body.
			break
		body.append(line[10:])
	return "\n".join(body) + "\n"


def _run(id_: int, conclusion, *, name="Internal: AI Implement", title=TITLE, status="completed", created="2026-11-29T01:00:00Z", event="issue_comment") -> dict:
	return {
		"id": id_,
		"name": name,
		"display_title": title,
		"status": status,
		"conclusion": conclusion,
		"event": event,
		"created_at": created,
	}


@unittest.skipIf(shutil.which("jq") is None, "jq is required")
class AltModelPhaseDiagnosticsTest(unittest.TestCase):
	def setUp(self) -> None:
		self._tmp = tempfile.TemporaryDirectory()
		self.tmp = Path(self._tmp.name)
		self.output = self.tmp / "github_output"
		self.output.write_text("", encoding="utf-8")
		(self.tmp / "wf_runs.json").write_text('{"workflow_runs": []}', encoding="utf-8")
		self._set_repo(mode="ok", runs=[])

	def tearDown(self) -> None:
		self._tmp.cleanup()

	def _set_repo(self, mode: str, runs: list[dict]) -> None:
		(self.tmp / "repo_mode").write_text(mode, encoding="utf-8")
		(self.tmp / "repo_runs.json").write_text(json.dumps({"workflow_runs": runs}), encoding="utf-8")

	def _exec(self, marker: str, cwd: Path = REPO_ROOT, **extra: str) -> subprocess.CompletedProcess:
		script = self.tmp / "step.sh"
		script.write_text(FAKES + _run_body(marker), encoding="utf-8")
		env = {
			"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
			"HOME": str(self.tmp),
			"FAKE_DIR": str(self.tmp),
			"GITHUB_OUTPUT": str(self.output),
			"GITHUB_RUN_ID": RUN_ID,
			"TEST_REPO": "owner/repo",
			"ISSUE_NUMBER": "10113",
		}
		env.update(extra)
		return subprocess.run(["bash", "-e", str(script)], cwd=str(cwd), env=env, text=True, capture_output=True, timeout=60)

	def _outputs(self) -> list[str]:
		return self.output.read_text(encoding="utf-8").splitlines()

	def _repo_reads(self) -> list[str]:
		log = self.tmp / "gh.log"
		if not log.exists():
			return []
		return [line for line in log.read_text(encoding="utf-8").splitlines() if "/actions/runs?" in line]

	# --- capture step -------------------------------------------------------

	def _capture(self, **extra: str) -> subprocess.CompletedProcess:
		env = {"PRE_CLARIFY": "100", "PRE_PLAN": "100", "PRE_IMPLEMENT": "100", "PRE_REVIEW": "100"}
		env.update(extra)
		return self._exec(CAPTURE_STEP, **env)

	def test_capture_falls_back_to_title_matched_repo_wide_runs(self) -> None:
		self._set_repo("ok", [
			_run(201, "success", name="Internal: AI Clarify", created="2026-11-29T01:01:00Z"),
			_run(202, "success", name="AI Orchestrate Clarify Respond", created="2026-11-29T01:02:00Z"),
			_run(203, "success", name="Internal: AI Plan", created="2026-11-29T01:03:00Z"),
			_run(204, None, name="Internal: AI Implement", status="queued", created="2026-11-29T01:04:00Z"),
			_run(205, "skipped", name="Internal: AI Implement", created="2026-11-29T01:05:00Z"),
			_run(206, "success", name="Internal: AI Implement", title="some other issue", created="2026-11-29T01:06:00Z"),
			_run(50, "success", name="Internal: AI Plan", created="2026-11-29T01:07:00Z"),
		])
		result = self._capture(ALT_ISSUE_CREATED_EPOCH="1795922311")
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		outputs = self._outputs()
		self.assertIn("clarify_run_id=201", outputs)
		self.assertIn("plan_run_id=203", outputs)
		self.assertIn("implement_run_id=204", outputs)
		self.assertFalse(any(line.startswith("review_autofix_run_id=") for line in outputs))
		for line in outputs:
			self.assertRegex(line, r"^[a-z_]+=[0-9]+$")
		self.assertIn("(repo-wide title match)", result.stdout)
		reads = self._repo_reads()
		self.assertEqual(len(reads), 1, reads)
		self.assertIn("&created=>2026-11-", reads[0])

	def test_capture_fails_open_when_repo_wide_list_is_unreadable(self) -> None:
		for mode in ("fail", "error_body"):
			with self.subTest(mode=mode):
				self.output.write_text("", encoding="utf-8")
				(self.tmp / "gh.log").unlink(missing_ok=True)
				self._set_repo(mode, [])
				result = self._capture(ALT_ISSUE_CREATED_EPOCH="1795922311")
				self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
				self.assertEqual(self._outputs(), [])
				self.assertNotIn('"message":', result.stdout + result.stderr)
				self.assertIn("alt-model implement run not found", result.stdout)
				self.assertEqual(len(self._repo_reads()), 1)

	def test_capture_keeps_the_empty_baseline_guard(self) -> None:
		self._set_repo("ok", [
			_run(201, "success", name="Internal: AI Clarify"),
			_run(203, "success", name="Internal: AI Plan"),
		])
		result = self._capture(PRE_CLARIFY="", PRE_PLAN="", PRE_IMPLEMENT="", PRE_REVIEW="")
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(self._outputs(), [])
		self.assertIn("alt-model clarify baseline run id unavailable", result.stdout)
		self.assertIn("alt-model plan baseline run id unavailable", result.stdout)
		self.assertEqual(self._repo_reads(), [])

	def test_capture_skips_the_fallback_without_the_creation_epoch(self) -> None:
		# A synthetic 0 baseline is no bound; without the epoch's created=>
		# filter a re-run attempt's same-titled run could be picked.
		self._set_repo("ok", [_run(204, "success")])
		result = self._capture(PRE_CLARIFY="0", PRE_PLAN="0", PRE_IMPLEMENT="0", ALT_ISSUE_CREATED_EPOCH="")
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(self._outputs(), [])
		self.assertEqual(self._repo_reads(), [])

	def test_capture_reads_later_pages_up_to_the_cap(self) -> None:
		filler = [_run(1000 + i, "success", name="Internal: AI Clarify", title="some other issue") for i in range(100)]
		(self.tmp / "repo_runs_p1.json").write_text(json.dumps({"workflow_runs": filler}), encoding="utf-8")
		(self.tmp / "repo_runs_p2.json").write_text(json.dumps({"workflow_runs": [_run(204, "success")]}), encoding="utf-8")
		result = self._capture(ALT_ISSUE_CREATED_EPOCH="1795922311")
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertIn("implement_run_id=204", self._outputs())
		reads = self._repo_reads()
		self.assertEqual(len(reads), 2, reads)
		self.assertTrue(reads[1].endswith("&page=2"), reads)

	def test_capture_reports_a_partial_repo_wide_list(self) -> None:
		filler = [_run(1000 + i, "success", name="Internal: AI Clarify", title="some other issue") for i in range(100)]
		(self.tmp / "repo_runs_p1.json").write_text(json.dumps({"workflow_runs": filler}), encoding="utf-8")
		(self.tmp / "repo_fail_p2").write_text("", encoding="utf-8")
		result = self._capture(ALT_ISSUE_CREATED_EPOCH="1795922311")
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(self._outputs(), [])
		self.assertEqual(result.stdout.count("alt-model repo-wide run list is partial (page 2 failed; matching on 100 runs)"), 1, result.stdout)
		self.assertEqual(len(self._repo_reads()), 2)

	# --- wait step timeout diagnosis ---------------------------------------

	def _wait(self, cwd: Path = REPO_ROOT, **extra: str) -> subprocess.CompletedProcess:
		# Issue #10924: the runner-wait extension (alt_model_wait_extend) is
		# off here so these tests reach the timeout diagnosis; it is covered by
		# tests/test_stable_gate_runner_wait_budgets.py.
		env = {"PRE_IMPLEMENT": "100", "ALT_ISSUE_CREATED_EPOCH": "1795922311", "ALT_MODEL_MAX_RUNNER_WAIT_SECS": "0"}
		env.update(extra)
		return self._exec(WAIT_STEP, cwd=cwd, **env)

	def _assert_timeout_failure(self, result: subprocess.CompletedProcess) -> None:
		self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
		self.assertIn("::error::Alt-model run timed out before reaching review stage", result.stdout)

	def test_wait_timeout_reports_a_queued_implement_run(self) -> None:
		self._set_repo("ok", [
			_run(301, None, status="queued"),
			_run(90, "success"),
			_run(302, "success", title="some other issue"),
		])
		result = self._wait()
		self._assert_timeout_failure(result)
		self.assertIn(
			"::warning::Alt-model implement diagnosis: run #301 status=queued conclusion=none event=issue_comment created_at=2026-11-29T01:00:00Z",
			result.stdout,
		)
		self.assertNotIn("run #90 ", result.stdout)
		self.assertNotIn("run #302 ", result.stdout)
		reads = self._repo_reads()
		self.assertEqual(len(reads), 1, reads)
		self.assertIn("&created=>2026-11-", reads[0])

	def test_wait_timeout_reports_a_skipped_implement_run(self) -> None:
		self._set_repo("ok", [_run(301, "skipped")])
		result = self._wait()
		self._assert_timeout_failure(result)
		self.assertIn("run #301 status=completed conclusion=skipped", result.stdout)

	def test_wait_timeout_reports_no_implement_run(self) -> None:
		self._set_repo("ok", [_run(301, "success", name="Internal: AI Plan")])
		result = self._wait()
		self._assert_timeout_failure(result)
		self.assertIn("::warning::Alt-model implement diagnosis: no implement run found for issue #10113 (never created, or outside the newest 1 runs read)", result.stdout)

	def test_wait_timeout_reports_a_failed_lookup(self) -> None:
		for mode in ("fail", "error_body"):
			with self.subTest(mode=mode):
				self._set_repo(mode, [])
				result = self._wait()
				self._assert_timeout_failure(result)
				self.assertIn("::warning::Alt-model implement diagnosis: run lookup failed (state unknown)", result.stdout)
				self.assertNotIn('"message":', result.stdout + result.stderr)

	def test_wait_timeout_never_echoes_hostile_run_fields(self) -> None:
		self._set_repo("ok", [_run(301, "::error::x", status="::error::x", event="a\n1 a b c d", created="::error::y\n")])
		result = self._wait()
		self._assert_timeout_failure(result)
		self.assertNotIn("::error::x", result.stdout)
		self.assertNotIn("::error::y", result.stdout)
		self.assertIn("event=invalid created_at=\n", result.stdout)
		self.assertEqual(result.stdout.count("::error::"), 1, result.stdout)
		self.assertIn("run #301 status=invalid conclusion=invalid event=invalid", result.stdout)

	def test_wait_timeout_reads_at_most_three_full_pages(self) -> None:
		filler = [_run(2000 + i, "success", name="Internal: AI Plan") for i in range(100)]
		self._set_repo("ok", filler)
		(self.tmp / "repo_runs_p3.json").write_text(json.dumps({"workflow_runs": filler + [_run(301, None, status="queued")]}), encoding="utf-8")
		result = self._wait()
		self._assert_timeout_failure(result)
		self.assertIn("run #301 status=queued", result.stdout)
		reads = self._repo_reads()
		self.assertEqual(len(reads), 3, reads)
		self.assertEqual([r.rsplit("&page=", 1)[1] for r in reads], ["1", "2", "3"])

	def test_wait_timeout_reports_a_partial_read(self) -> None:
		filler = [_run(2000 + i, "success", name="Internal: AI Plan") for i in range(100)]
		self._set_repo("ok", filler)
		(self.tmp / "repo_fail_p2").write_text("", encoding="utf-8")
		result = self._wait()
		self._assert_timeout_failure(result)
		self.assertIn(
			"::warning::Alt-model implement diagnosis: no implement run found for issue #10113 in the newest 100 runs read (partial read: page 2 failed)",
			result.stdout,
		)
		self.assertNotIn("newest 300 runs", result.stdout)
		self.assertEqual(len(self._repo_reads()), 2)

	def test_wait_timeout_reports_a_partial_read_after_a_match(self) -> None:
		filler = [_run(2000 + i, "success", name="Internal: AI Plan") for i in range(99)]
		self._set_repo("ok", filler + [_run(301, None, status="queued")])
		(self.tmp / "repo_fail_p2").write_text("", encoding="utf-8")
		result = self._wait()
		self._assert_timeout_failure(result)
		self.assertIn("run #301 status=queued", result.stdout)
		self.assertIn(
			"::warning::Alt-model implement diagnosis: runs above are from the newest 100 runs read (partial read: page 2 failed)",
			result.stdout,
		)
		self.assertNotIn("no implement run found", result.stdout)
		self.assertEqual(len(self._repo_reads()), 2)

	def test_wait_timeout_without_epoch_or_baseline_still_diagnoses(self) -> None:
		self._set_repo("ok", [_run(301, None, status="in_progress")])
		result = self._wait(PRE_IMPLEMENT="", ALT_ISSUE_CREATED_EPOCH="")
		self._assert_timeout_failure(result)
		self.assertIn("run #301 status=in_progress", result.stdout)
		self.assertNotIn("created=", self._repo_reads()[0])

	# --- static pins --------------------------------------------------------

	def test_create_step_writes_digit_only_epoch_output(self) -> None:
		body = _run_body(CREATE_STEP)
		self.assertIn("ALT_ISSUE_CREATED_EPOCH_RAW=$(( $(date +%s) - 120 ))", body)
		self.assertIn('echo "alt_issue_created_epoch=${ALT_ISSUE_CREATED_EPOCH_RAW}" >> "$GITHUB_OUTPUT"', body)
		self.assertLess(body.index("ALT_ISSUE_CREATED_EPOCH_RAW=$(("), body.index('gh api "repos/${TEST_REPO}/issues"'))

	def test_smoke_title_literal_matches_in_all_three_steps(self) -> None:
		self.assertIn(TITLE_LITERAL, _run_body(CREATE_STEP))
		# The wait and capture lookups moved to the helper, one title each.
		# Diagnosis, repo-wide match and (issue #10924) alt_model_wait_extend.
		self.assertEqual(_helper().count(TITLE_LITERAL), 3)

	def test_steps_source_the_helper_and_fail_open_without_it(self) -> None:
		guard = f"if [ -f {HELPER_REL} ] && source {HELPER_REL}; then"
		for marker in (WAIT_STEP, CAPTURE_STEP):
			with self.subTest(step=marker.strip()):
				self.assertIn(guard, _run_body(marker))
		self.assertTrue(os.access(HELPER, os.X_OK))
		self._set_repo("ok", [_run(301, None, status="queued")])
		result = self._wait(cwd=self.tmp)
		self._assert_timeout_failure(result)
		self.assertIn("::warning::Alt-model implement diagnosis: helper script missing (state unknown)", result.stdout)
		self.assertEqual(self._repo_reads(), [])
		result = self._exec(CAPTURE_STEP, cwd=self.tmp, PRE_CLARIFY="100", PRE_PLAN="100", PRE_IMPLEMENT="100", PRE_REVIEW="100", ALT_ISSUE_CREATED_EPOCH="1795922311")
		self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
		self.assertEqual(self._outputs(), [])
		self.assertEqual(self._repo_reads(), [])

	def test_wait_and_capture_steps_receive_the_new_inputs(self) -> None:
		wait = _step_text(WAIT_STEP)
		self.assertIn("PRE_IMPLEMENT: ${{ steps.create.outputs.pre_implement_run_id }}", wait)
		self.assertIn("ALT_ISSUE_CREATED_EPOCH: ${{ steps.create.outputs.alt_issue_created_epoch }}", wait)
		capture = _step_text(CAPTURE_STEP)
		self.assertIn("ALT_ISSUE_CREATED_EPOCH: ${{ steps.create.outputs.alt_issue_created_epoch }}", capture)

	def test_wait_deadline_and_failure_path_are_unchanged(self) -> None:
		body = _run_body(WAIT_STEP)
		self.assertIn("DEADLINE=$(( $(date +%s) + 4500 ))", body)
		self.assertIn("alt_model_implement_diagnosis || true", body)
		self.assertIn('echo "::error::Alt-model run timed out before reaching review stage', body)
		self.assertTrue(body.rstrip().endswith("\nexit 1"), body[-300:])
		self.assertLess(body.index("alt_model_implement_diagnosis"), body.index('echo "::error::Alt-model run timed out'))
		self.assertIn("alt_model_repo_wide_match", _run_body(CAPTURE_STEP))
		helper = _helper()
		self.assertIn('timeout 20 gh api "${ALT_DIAG_QUERY}&page=${ALT_DIAG_PAGE}"', helper)
		self.assertIn('while [ "${ALT_DIAG_PAGE}" -le 3 ]; do', helper)
		self.assertIn('timeout 20 gh api "${alt_query}&page=${alt_page}"', helper)
		self.assertIn('while [ "${alt_page}" -le 3 ]; do', helper)
		self.assertNotIn("${{", helper)

	def test_orphan_watch_timeouts_and_9532_rule_are_unchanged(self) -> None:
		wf = _workflow()
		start = wf.index(ORPHAN_JOB)
		end = re.search(r"\n  [a-z0-9-]+:\n", wf[start + len(ORPHAN_JOB):])
		job = wf[start:start + len(ORPHAN_JOB) + end.start()] if end else wf[start:]
		for secs in ("5520", "600", "2400"):
			self.assertIn(f"--completion-timeout-secs {secs} \\", job)
		self.assertGreaterEqual(job.count("Do not lengthen the watch timeouts as a fix."), 3)


if __name__ == "__main__":
	unittest.main()
