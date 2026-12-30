"""Gate operator steps (issue #10717, issue/PR audit plan Phase 5c).

`gate_operator_step_upsert` in scripts/label_helpers.sh records the human step
a safety gate or a manual-merge stop waits on as an `approve-<n>` /
`merge-<n>` entry on the ai:operator-step tracker, through
`operator_step_issue.py upsert`. These offline tests source the real helper
with a stub writer (no gh, no network), then check the five call sites and
the workflow kill-switch wiring statically.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LABEL_HELPERS = ROOT / "scripts" / "label_helpers.sh"
GUARD_HANDLER = ROOT / "scripts" / "implement_handle_guard_block.sh"
REVIEW_SCRIPT = ROOT / "scripts" / "review_autofix_step_post_review_blocked_comment.sh"
POLLER = ROOT / "scripts" / "orchestrate_poll_process.sh"
WORKFLOWS = ROOT / ".github" / "workflows"
ENV_LINE = "GATE_OPERATOR_STEP_ENABLED: ${{ vars.GATE_OPERATOR_STEP_ENABLED || 'true' }}"
LOG_RE = re.compile(
	r"^GATE_OPERATOR_STEP key=(?:(?:approve|merge)-[1-9][0-9]*|invalid) "
	r"outcome=(?:written|unchanged|disabled|failed)(?: reason=(?:invalid_args|helper_missing|mktemp_failed|steps_build_failed|upsert_rc_[0-9]+|tracker_recheck_failed))?$"
)

STUB = r'''
import json, os, sys
args = sys.argv[1:]
log = os.environ["GOS_STUB_LOG"]
steps_file = args[args.index("--steps-file") + 1]
with open(log, "a", encoding="utf-8") as handle:
	handle.write(json.dumps({
		"argv": args,
		"steps": json.load(open(steps_file, encoding="utf-8")),
		"signing": "AI_COMMENT_SIGNING_SECRET" in os.environ,
		"job_token": "AI_COMMENT_JOB_TOKEN" in os.environ,
	}) + "\n")
rc = int(os.environ.get("GOS_STUB_RC", "0"))
if rc == 3:
	print(json.dumps({"error": "tracker re-check failed: HTTP 502", "posted": True}))
	sys.exit(rc)
if rc:
	print(json.dumps({"error": "gh api repos/o/r/issues failed: HTTP 502"}))
	sys.exit(rc)
print(json.dumps({"issue": 9, "url": "u", "created": False, "entries": 1,
	"posted": os.environ.get("GOS_STUB_POSTED", "true") == "true"}))
'''


def _stage(tmp_path: Path, *, writer: str = "file") -> Path:
	support = tmp_path / "support"
	support.mkdir()
	shutil.copy(LABEL_HELPERS, support / "label_helpers.sh")
	if writer == "file":
		(support / "operator_step_issue.py").write_text(STUB, encoding="utf-8")
	elif writer == "symlink":
		real = tmp_path / "real_writer.py"
		real.write_text(STUB, encoding="utf-8")
		(support / "operator_step_issue.py").symlink_to(real)
	return support


def _run(tmp_path: Path, support: Path, call: str, env: dict[str, str] | None = None,
		strict: bool = True) -> tuple[subprocess.CompletedProcess, list[dict]]:
	log = tmp_path / "stub.log"
	run_env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"HOME": str(tmp_path),
		"RUNNER_TEMP": str(tmp_path),
		"GOS_STUB_LOG": str(log),
		"AI_COMMENT_SIGNING_SECRET": "s" * 32,
		"AI_COMMENT_JOB_TOKEN": "job",
		"SUPPORT_SCRIPTS_DIR": "",
	}
	run_env.update(env or {})
	prelude = "set -euo pipefail\n" if strict else ""
	script = prelude + f"source {str(support / 'label_helpers.sh')!r}\n" + call + "\necho rc=$?\n"
	result = subprocess.run(["bash", "-c", script], env=run_env, capture_output=True, text=True, check=False, cwd=tmp_path)
	calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
	return result, calls


def _logs(result: subprocess.CompletedProcess) -> list[str]:
	return [line for line in result.stderr.splitlines() if line.startswith("GATE_OPERATOR_STEP ")]


CALL = 'gate_operator_step_upsert o/r approve-12 "Plan hold on #12" "Approve the plan on #12" "Review #12"'


def test_written_and_unchanged(tmp_path: Path) -> None:
	support = _stage(tmp_path)
	result, calls = _run(tmp_path, support, CALL)
	assert result.returncode == 0 and "rc=0" in result.stdout
	assert _logs(result) == ["GATE_OPERATOR_STEP key=approve-12 outcome=written"]
	assert len(calls) == 1
	argv = calls[0]["argv"]
	assert argv[:7] == ["upsert", "--repo", "o/r", "--key", "approve-12", "--source", "Plan hold on #12"]
	assert calls[0]["steps"] == [{"title": "Approve the plan on #12", "instructions": "Review #12"}]
	# The writer runs without the signing env (entry by the GH_PAT login).
	assert calls[0]["signing"] is False and calls[0]["job_token"] is False
	# Never pollutes a caller's stdout capture.
	assert result.stdout.strip() == "rc=0"
	result, _ = _run(tmp_path, support, CALL, {"GOS_STUB_POSTED": "false"})
	assert _logs(result) == ["GATE_OPERATOR_STEP key=approve-12 outcome=unchanged"]


@pytest.mark.parametrize("value", ["false", "FALSE", "False"])
def test_disabled_makes_no_call(tmp_path: Path, value: str) -> None:
	support = _stage(tmp_path)
	result, calls = _run(tmp_path, support, CALL, {"GATE_OPERATOR_STEP_ENABLED": value})
	assert calls == [] and _logs(result) == ["GATE_OPERATOR_STEP key=approve-12 outcome=disabled"]
	assert "rc=0" in result.stdout


@pytest.mark.parametrize("args", [
	'"o/r" "pr-12" s t i',
	'"o/r" "approve-0" s t i',
	'"o/r" "merge-12345678901" s t i',
	'"o/r" "approve-12; rm" s t i',
	'"not a repo" "approve-12" s t i',
	'"" "merge-3" s t i',
])
def test_invalid_args_make_no_call(tmp_path: Path, args: str) -> None:
	support = _stage(tmp_path)
	result, calls = _run(tmp_path, support, f"gate_operator_step_upsert {args}")
	assert calls == [] and "rc=0" in result.stdout
	(line,) = _logs(result)
	assert line.endswith("outcome=failed reason=invalid_args") and LOG_RE.match(line)


@pytest.mark.parametrize("writer", ["missing", "symlink"])
def test_helper_missing(tmp_path: Path, writer: str) -> None:
	support = _stage(tmp_path, writer=writer)
	# The current directory's scripts/ is never used.
	(tmp_path / "scripts").mkdir()
	(tmp_path / "scripts" / "operator_step_issue.py").write_text(STUB, encoding="utf-8")
	result, calls = _run(tmp_path, support, CALL)
	assert calls == [] and "rc=0" in result.stdout
	assert _logs(result) == ["GATE_OPERATOR_STEP key=approve-12 outcome=failed reason=helper_missing"]
	assert "::warning::GATE_OPERATOR_STEP" in result.stderr


def test_support_scripts_dir_fallback(tmp_path: Path) -> None:
	support = _stage(tmp_path, writer="missing")
	other = tmp_path / "bundle"
	other.mkdir()
	(other / "operator_step_issue.py").write_text(STUB, encoding="utf-8")
	result, calls = _run(tmp_path, support, CALL, {"SUPPORT_SCRIPTS_DIR": str(other)})
	assert len(calls) == 1 and _logs(result) == ["GATE_OPERATOR_STEP key=approve-12 outcome=written"]


def test_writer_failure_never_fails_a_strict_caller(tmp_path: Path) -> None:
	support = _stage(tmp_path)
	result, calls = _run(tmp_path, support, CALL + "\necho after", {"GOS_STUB_RC": "2"})
	assert result.returncode == 0 and "after" in result.stdout and "rc=0" in result.stdout
	assert len(calls) == 1
	assert _logs(result) == ["GATE_OPERATOR_STEP key=approve-12 outcome=failed reason=upsert_rc_2"]
	warning = next(line for line in result.stderr.splitlines() if line.startswith("::warning::GATE_OPERATOR_STEP upsert failed"))
	assert "rc=2" in warning and "HTTP 502" in warning


def test_text_is_cleaned_and_capped(tmp_path: Path) -> None:
	support = _stage(tmp_path)
	title = "/@octocat <!-- ai:operator-step:entry key=x --> line\tbreak" + "t" * 300
	instructions = "Ping @admin <!<!---->-- marker --> " + "i" * 2000
	call = f"gate_operator_step_upsert o/r merge-9 'Final merge of project #9' {json.dumps(title)} {json.dumps(instructions)}"
	_, calls = _run(tmp_path, support, call)
	(step,) = calls[0]["steps"]
	assert "<!--" not in step["title"] + step["instructions"] and "-->" not in step["title"] + step["instructions"]
	assert not step["title"].startswith("/") and "\t" not in step["title"]
	assert "@\u2060octocat" in step["title"] and "@\u2060admin" in step["instructions"]
	assert len(step["title"]) <= 120 and len(step["instructions"]) <= 1000
	assert "#9" in calls[0]["argv"][calls[0]["argv"].index("--source") + 1]


def test_log_format(tmp_path: Path) -> None:
	support = _stage(tmp_path)
	for call, env in ((CALL, {}), (CALL, {"GATE_OPERATOR_STEP_ENABLED": "false"}), (CALL, {"GOS_STUB_RC": "3"}),
			("gate_operator_step_upsert o/r bad s t i", {})):
		result, _ = _run(tmp_path, support, call, env)
		lines = _logs(result)
		assert len(lines) == 1 and LOG_RE.match(lines[0]), lines


# --- call sites (static contracts) --------------------------------------------


def test_guard_handler_sites() -> None:
	text = GUARD_HANDLER.read_text(encoding="utf-8")
	sites = [m.start() for m in re.finditer(r'^\s*guard_block_operator_step "approve-\$\{ISSUE_NUMBER\}"', text, re.MULTILINE)]
	assert len(sites) == 3
	# #12370: the identity_unavailable requeue records the re-approval step
	# before the scope-block branch.
	identity_start = text.index("# Identity-unavailable requeue (#12370).")
	assert identity_start < sites[0] < text.index("# Scope-block branch.")
	assert "Automation-path guard on #${ISSUE_NUMBER}" in text[identity_start:sites[0] + 200]
	scope_exit = text.index("exit 1", text.index('if [ -n "${SVB_REASON:-}" ]; then'))
	assert text.index('if [ -n "${SVB_REASON:-}" ]; then') < sites[1] < scope_exit
	assert sites[2] > text.index("DESTRUCTIVE_BLOCK_LABEL_DESCRIPTION=") and sites[2] < text.rindex("exit 1")
	assert "Scope guard on #${ISSUE_NUMBER}" in text and "Destructive guard on #${ISSUE_NUMBER}" in text
	function = text[text.index("guard_block_operator_step()"):text.index("# Staged-support branch.")]
	# Trusted copies only: never the issue checkout's scripts/.
	assert "IMPLEMENT_STAGED_SUPPORT_RUN_DIR" in function and 'source "scripts/' not in function
	assert '"${GITHUB_WORKSPACE:-/nonexistent}/scripts"' in function
	assert "( \n" not in function and ") || true" in function


def _guard_env(tmp_path: Path, staged: Path) -> dict[str, str]:
	return {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"HOME": str(tmp_path),
		"RUNNER_TEMP": str(tmp_path),
		"GOS_STUB_LOG": str(tmp_path / "stub.log"),
		"GITHUB_REPOSITORY": "o/r",
		"GITHUB_RUN_ID": "5",
		"GITHUB_WORKSPACE": str(tmp_path),
		"ISSUE_NUMBER": "12",
		"IMPLEMENT_STAGED_SUPPORT_RUN_DIR": str(staged),
		"SVB_REASON": "out-of-scope",
		"SVB_COUNT": "1",
		"SVB_FILES": "a.txt",
		"SVB_ALLOWLIST": "b.txt",
	}


def test_guard_handler_keeps_exit_code_and_records_step(tmp_path: Path) -> None:
	runtime = tmp_path / "runtime"
	runtime.mkdir()
	shutil.copy(GUARD_HANDLER, runtime / "implement_handle_guard_block.sh")
	(runtime / "gh_helpers.sh").write_text("gh_retry() { \"$@\"; }\n", encoding="utf-8")
	staged = _stage(tmp_path)
	(staged / "gh_helpers.sh").write_text("gh_retry() { \"$@\"; }\n", encoding="utf-8")
	bindir = tmp_path / "bin"
	bindir.mkdir()
	(bindir / "gh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
	(bindir / "gh").chmod(0o755)
	env = _guard_env(tmp_path, staged)
	env["PATH"] = f"{bindir}:{env['PATH']}"
	for writer_rc in ("0", "2"):
		env["GOS_STUB_RC"] = writer_rc
		result = subprocess.run(["bash", str(runtime / "implement_handle_guard_block.sh")], env=env,
			capture_output=True, text=True, check=False, cwd=tmp_path)
		assert result.returncode == 1, result.stderr
		assert any(line.startswith("GATE_OPERATOR_STEP key=approve-12 outcome=") for line in result.stderr.splitlines())
	calls = [json.loads(line) for line in (tmp_path / "stub.log").read_text(encoding="utf-8").splitlines()]
	assert [c["argv"][4] for c in calls] == ["approve-12", "approve-12"]
	assert calls[0]["steps"][0]["title"] == "Grant or approve the out-of-scope paths of #12"


def test_guard_handler_refuses_the_checkout_scripts_dir(tmp_path: Path) -> None:
	runtime = tmp_path / "runtime"
	runtime.mkdir()
	shutil.copy(GUARD_HANDLER, runtime / "implement_handle_guard_block.sh")
	checkout_scripts = tmp_path / "scripts"
	checkout_scripts.mkdir()
	shutil.copy(LABEL_HELPERS, checkout_scripts / "label_helpers.sh")
	(checkout_scripts / "operator_step_issue.py").write_text(STUB, encoding="utf-8")
	bindir = tmp_path / "bin"
	bindir.mkdir()
	(bindir / "gh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
	(bindir / "gh").chmod(0o755)
	env = _guard_env(tmp_path, tmp_path / "absent")
	env["PATH"] = f"{bindir}:{env['PATH']}"
	env["SUPPORT_SCRIPTS_DIR"] = str(checkout_scripts)
	result = subprocess.run(["bash", str(runtime / "implement_handle_guard_block.sh")], env=env,
		capture_output=True, text=True, check=False, cwd=tmp_path)
	assert result.returncode == 1
	assert "GATE_OPERATOR_STEP key=approve-12 outcome=failed reason=helper_missing" in result.stderr
	assert not (tmp_path / "stub.log").exists()


def test_plan_hold_site_after_duplicate_return() -> None:
	text = (WORKFLOWS / "plan.yml").read_text(encoding="utf-8")
	start = text.index("          automation_path_plan_hold() {")
	end = text.index("\n          }\n", start)
	body = text[start:end]
	assert body.count("gate_operator_step_upsert") == 1
	site = body.index("gate_operator_step_upsert")
	assert body.index('if [ "${duplicate}" = "true" ]; then') < site
	assert body.index("Could not post the automation-path hold comment") < site
	assert '"approve-${ISSUE_NUMBER}"' in body[site:site + 200]
	assert 'source "${SUPPORT_SCRIPTS_DIR:-scripts}/label_helpers.sh"' in body and ") || true" in body[site:]


def test_poller_sites() -> None:
	text = POLLER.read_text(encoding="utf-8")
	assert text.count("_opp_gate_operator_step_record()") == 1
	start = text.index("_plan_auto_approval_hold_notify()\n{")
	end = text.index("\n}\n", start)
	body = text[start:end]
	assert body.count("_opp_gate_operator_step_record ") == 1
	assert body.index('if [ "${duplicate}" = "true" ]; then') < body.index("_opp_gate_operator_step_record ")
	assert '"approve-${issue_num}"' in body
	exhausted = text.index('post_tracking_comment "## ❌ Final integration merge could not complete')
	park = text.index('needs_human_park_project "final_merge_exhausted"', exhausted)
	segment = text[exhausted:park]
	assert segment.count('_opp_gate_operator_step_record "merge-${TRACKING_NUM}"') == 1
	assert text.count('_opp_gate_operator_step_record "merge-${TRACKING_NUM}"') == 1
	helper = text[text.index("_opp_gate_operator_step_record()"):start]
	assert '"${_OPP_LIB_DIR:-scripts}/label_helpers.sh"' in helper and ") || true" in helper


def test_review_site_only_for_auto_merge_disabled() -> None:
	text = REVIEW_SCRIPT.read_text(encoding="utf-8")
	assert text.count('"merge-${PR_NUMBER}"') == 1
	site = text.index('"merge-${PR_NUMBER}"')
	guard = text.rindex('if [ "${JUDGE_SKIP_REASON}" = "auto_merge_disabled" ]; then', 0, site)
	assert text.index('labels[]=ai:needs-human') < guard
	assert "REVIEW_SUPPORT_SOURCE_VERIFIED_SHA" in text[guard:site]


@pytest.mark.parametrize("workflow", ["plan.yml", "implement.yml", "review_autofix.yml", "orchestrate_poll.yml"])
def test_kill_switch_wired(workflow: str) -> None:
	text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
	assert text.count(ENV_LINE) == 1


def test_kill_switch_in_the_calling_steps() -> None:
	plan = (WORKFLOWS / "plan.yml").read_text(encoding="utf-8")
	step = plan[plan.index("      - name: Auto-approve clear plan"):]
	assert step.index(ENV_LINE) < step.index("        run: |")
	implement = (WORKFLOWS / "implement.yml").read_text(encoding="utf-8")
	step = implement[implement.index("      - name: Destructive-commit guard — label + alert on rejection"):]
	assert step.index(ENV_LINE) < step.index('bash "${RUNTIME_DIR}/implement_handle_guard_block.sh"')
	review = (WORKFLOWS / "review_autofix.yml").read_text(encoding="utf-8")
	step = review[review.index("        id: rb_blocked_comment"):]
	assert step.index(ENV_LINE) < step.index("        run: |")
	poll = (WORKFLOWS / "orchestrate_poll.yml").read_text(encoding="utf-8")
	assert poll.index("\nenv:\n") < poll.index("  " + ENV_LINE) < poll.index("\njobs:")


def test_writer_rc3_after_post_is_written(tmp_path: Path) -> None:
	# Exit 3 = entry posted, only the tracker re-check failed (#10717 review).
	support = _stage(tmp_path)
	result, calls = _run(tmp_path, support, CALL, {"GOS_STUB_RC": "3"})
	assert len(calls) == 1 and "rc=0" in result.stdout
	assert _logs(result) == ["GATE_OPERATOR_STEP key=approve-12 outcome=written reason=tracker_recheck_failed"]
	assert "upsert failed" not in result.stderr


def test_guard_handler_remediation_no_code_title() -> None:
	text = GUARD_HANDLER.read_text(encoding="utf-8")
	site = text.index('guard_block_operator_step "approve-${ISSUE_NUMBER}"', text.index("# Scope-block branch."))
	branch = text.rindex('if [ "${SVB_REASON}" = "remediation-no-code" ]; then', 0, site)
	assert 'Decide whether #${ISSUE_NUMBER} needs a code change' in text[branch:site]


def test_plan_hold_instructions_follow_the_hold_reason() -> None:
	text = (WORKFLOWS / "plan.yml").read_text(encoding="utf-8")
	start = text.index("          automation_path_plan_hold() {")
	body = text[start:text.index("\n          }\n", start)]
	site = body[body.index("local gate_op_instructions"):body.index("gate_operator_step_upsert")]
	assert "or grant the paths in `files_touched`" not in site
	assert "plan_files_outside_files_touched)" in site and "heal_scope_plan_out_of_scope)" in site
	assert "Do not edit the issue body" in site and "plan_gate_heal" in site
	poller = POLLER.read_text(encoding="utf-8")
	notify = poller[poller.index("_plan_auto_approval_hold_notify()\n{"):]
	notify = notify[:notify.index("\n}\n")]
	assert "or grant the paths in `files_touched`" not in notify
	assert '"${reason}" = "plan_files_outside_files_touched"' in notify


def _poller_helper_script() -> str:
	text = POLLER.read_text(encoding="utf-8")
	start = text.index("_opp_gate_operator_step_record()\n{")
	return text[start:text.index("\n}\n", start) + 3]


def test_poller_wrapper_refuses_missing_or_symlinked_helper(tmp_path: Path) -> None:
	lib = tmp_path / "lib"
	lib.mkdir()
	real = tmp_path / "real_label_helpers.sh"
	shutil.copy(LABEL_HELPERS, real)
	(lib / "label_helpers.sh").symlink_to(real)
	# With _OPP_LIB_DIR set, a working-directory scripts/ copy is not used.
	(tmp_path / "scripts").mkdir()
	shutil.copy(LABEL_HELPERS, tmp_path / "scripts" / "label_helpers.sh")
	(tmp_path / "scripts" / "operator_step_issue.py").write_text(STUB, encoding="utf-8")
	for lib_dir in (str(lib), str(tmp_path / "absent")):
		script = _poller_helper_script() + f"_OPP_LIB_DIR={lib_dir!r}\n" \
			+ "_opp_gate_operator_step_record merge-9 s t i\necho rc=$?\n"
		env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path), "RUNNER_TEMP": str(tmp_path),
			"GOS_STUB_LOG": str(tmp_path / "stub.log"), "GITHUB_REPOSITORY": "o/r"}
		result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False, cwd=tmp_path)
		assert "rc=0" in result.stdout
		assert _logs(result) == ["GATE_OPERATOR_STEP key=merge-9 outcome=failed reason=helper_missing"]
	assert not (tmp_path / "stub.log").exists()
	# Production path: the poller unsets _OPP_LIB_DIR at load time, so the
	# wrapper uses the staged scripts/ under the working directory.
	script = _poller_helper_script() + "unset _OPP_LIB_DIR\n_opp_gate_operator_step_record merge-9 s t i\necho rc=$?\n"
	result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False, cwd=tmp_path)
	assert "rc=0" in result.stdout
	assert _logs(result) == ["GATE_OPERATOR_STEP key=merge-9 outcome=written"]
	assert len((tmp_path / "stub.log").read_text(encoding="utf-8").splitlines()) == 1
