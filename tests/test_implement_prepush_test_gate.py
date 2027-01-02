#!/usr/bin/env python3
"""Tests for the implement pre-push affected-test gate (issue #8190, plan P3).

scripts/implement_step_prepush_test_gate.sh runs the real container wrapper
(scripts/prepush_test_gate_run.sh) and the real gate module, with a fake
`docker` that hands back queued result files, a fake isolated editor
(codex_thread_reuse.sh) and a fake codex_isolated_exec.sh in a temporary
trusted run dir.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
STEP_SCRIPT = REPO_ROOT / "scripts" / "implement_step_prepush_test_gate.sh"
WRAPPER = REPO_ROOT / "scripts" / "prepush_test_gate_run.sh"
MODULE = REPO_ROOT / "workflow-templates" / ".claude" / "hooks" / "prepush_affected_tests.py"
TEMPLATE = REPO_ROOT / "prompts" / "mode-implement-repair-tests.txt"
IMPLEMENT_YML = REPO_ROOT / ".github" / "workflows" / "implement.yml"
Q8_SENTENCE = "Change an existing test's expected value only when the issue or approved\n  plan names that behaviour change; otherwise fix the code."
IMAGE = "sha256:" + "a" * 64

FAKE_DOCKER = r'''#!/usr/bin/env bash
printf '%s\n' "$*" >> "__WORK__/docker.log"
if [ "$1" = run ]; then
	results=""
	for arg in "$@"; do
		case "$arg" in
			type=bind,src=*,dst=/results) results="${arg#type=bind,src=}"; results="${results%,dst=/results}" ;;
		esac
	done
	n=$(( $(cat "__WORK__/queue/count" 2>/dev/null || echo 0) + 1 ))
	echo "$n" > "__WORK__/queue/count"
	src="__WORK__/queue/$n.json"
	[ -f "$src" ] || src="__WORK__/queue/last.json"
	cp "$src" "$results/result.json"
	printf '## Pre-push test gate\n<!-- ai:forged -->\nCloses #1\n' > "$results/summary.md"
fi
exit 0
'''

FAKE_ISOLATED_EXEC = r'''#!/usr/bin/env bash
case "$1" in
	image) echo "__IMAGE__" ;;
	prepare) echo "__WORK__/sandbox" ;;
esac
exit 0
'''

FAKE_EDITOR = r'''#!/usr/bin/env bash
echo call >> "__WORK__/editor.log"
cp "${CODEX_THREAD_REUSE_PROMPT_FILE}" "__WORK__/editor_prompt.txt"
env > "__WORK__/editor_env.txt"
if [ -f "__WORK__/edit.sh" ]; then bash "__WORK__/edit.sh"; fi
exit "${FAKE_EDITOR_RC:-0}"
'''


def _git(cwd: Path, *args: str) -> str:
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
	return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()


def _result(status: str, failures: list | None = None, inherited: list | None = None) -> dict:
	return {"schema": "prepush_test_gate.v1", "status": status, "ran": ["tests/test_a.py"], "failures": failures or [],
		"inherited": inherited or [], "unverified": [], "changed_assertions": [], "selected": 1, "elapsed_secs": 1}


FAIL = _result("fail", failures=[{"test": f"tests/test_a.py#{n}", "file": "tests/test_a.py", "names": ["test_x"],
	"tail": "x" * 30000 + "\n::error::boom\nAssertionError: 1 != 2\n"} for n in range(3)])
PASS = _result("pass")
INHERITED = _result("pass", inherited=[{"test": "tests/test_a.py", "file": "tests/test_a.py", "names": ["test_x"]}])


def _setup(tmp_path: Path, queue: list[dict], with_module: bool = True) -> tuple[Path, dict[str, str]]:
	work = tmp_path / "work"
	(work / "queue").mkdir(parents=True)
	(work / "sandbox").mkdir()
	for index, payload in enumerate(queue, start=1):
		(work / "queue" / f"{index}.json").write_text(json.dumps(payload), encoding="utf-8")
	(work / "queue" / "last.json").write_text(json.dumps(queue[-1]), encoding="utf-8")
	repo = tmp_path / "repo"
	(repo / "lib").mkdir(parents=True)
	(repo / "tests").mkdir()
	(repo / "lib" / "a.py").write_text("X = 1\n", encoding="utf-8")
	(repo / "tests" / "test_a.py").write_text("# covers lib/a.py\nfrom lib import a\n", encoding="utf-8")
	(repo / "other.txt").write_text("keep\n", encoding="utf-8")
	_git(repo, "init", "-q")
	_git(repo, "-c", "user.email=t@example.invalid", "-c", "user.name=t", "add", "-A")
	_git(repo, "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", "base")
	(repo / "lib" / "a.py").write_text("X = 2\n", encoding="utf-8")
	run_dir = tmp_path / "runtime" / "staged_support_run" / "scripts"
	run_dir.mkdir(parents=True)
	(run_dir.parent / "prompts").mkdir()
	shutil.copy2(WRAPPER, run_dir / "prepush_test_gate_run.sh")
	shutil.copy2(REPO_ROOT / "scripts" / "review_untrusted_workspace.py", run_dir / "review_untrusted_workspace.py")
	shutil.copy2(REPO_ROOT / "scripts" / "targeted_file_context.py", run_dir / "targeted_file_context.py")
	shutil.copy2(REPO_ROOT / "scripts" / "files_touched_scope_guard.py", run_dir / "files_touched_scope_guard.py")
	shutil.copy2(TEMPLATE, run_dir.parent / "prompts" / "mode-implement-repair-tests.txt")
	if with_module:
		shutil.copy2(MODULE, run_dir / "prepush_affected_tests.py")
	for name, text in (("codex_isolated_exec.sh", FAKE_ISOLATED_EXEC), ("codex_thread_reuse.sh", FAKE_EDITOR),
			("validate_changed_files_syntax.sh", "#!/usr/bin/env bash\nexit \"${FAKE_SYNTAX_RC:-0}\"\n"),
			("workspace_safety_check.sh", "#!/usr/bin/env bash\nexit 0\n")):
		path = run_dir / name
		path.write_text(text.replace("__WORK__", str(work)).replace("__IMAGE__", IMAGE), encoding="utf-8")
		path.chmod(0o755)
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	docker = bin_dir / "docker"
	docker.write_text(FAKE_DOCKER.replace("__WORK__", str(work)), encoding="utf-8")
	docker.chmod(0o755)
	env = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "GIT_", "PREPUSH_", "STAGED_SUPPORT", "CODEX_"))}
	# Issue #11298: P1 and P3 default on now; these fixtures start from both
	# off, and the tests that exercise them set them to true.
	env.update({"PERSIST_JOURNAL_ENABLED": "false", "PERSIST_REPAIR_LOOP_ENABLED": "false"})
	env.update({
		"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
		"RUNTIME_DIR": str(tmp_path / "runtime"),
		"RUNNER_TEMP": str(tmp_path),
		"TMPDIR": str(tmp_path),
		"IMPLEMENT_STAGED_SUPPORT_RUN_DIR": str(run_dir),
		"CODEX_ISOLATED_IMPLEMENT_ROOT": str(work / "sandbox"),
		"GITHUB_WORKSPACE": str(repo),
		"MODEL_EDITOR": "openai/test-model",
		# Pin the scope-guard switches to their production defaults so an exported developer
		# shell value cannot change the expected-files scope split (Refs #9775).
		"ENFORCE_FILES_TOUCHED": "true",
		"ALLOW_OUT_OF_SCOPE_FILES": "false",
	})
	return repo, env


def _run_step(repo: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
	script = f'set -euo pipefail\nsource "{STEP_SCRIPT}"\necho STEP_RETURNED\n'
	return subprocess.run(["bash", "-c", script], cwd=repo, env=env, capture_output=True, text=True, timeout=180)


def _work(tmp_path: Path) -> Path:
	return tmp_path / "work"


def _docker_runs(tmp_path: Path) -> int:
	log = _work(tmp_path) / "docker.log"
	return sum(1 for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run ")) if log.exists() else 0


def _editor_calls(tmp_path: Path) -> int:
	log = _work(tmp_path) / "editor.log"
	return len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0


def _summary(tmp_path: Path) -> Path:
	return tmp_path / "runtime" / "prepush_test_gate_summary.md"


def test_pass_runs_no_repair_and_writes_a_summary(tmp_path):
	repo, env = _setup(tmp_path, [PASS])
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert _docker_runs(tmp_path) == 1
	assert _editor_calls(tmp_path) == 0
	text = _summary(tmp_path).read_text(encoding="utf-8")
	assert text.startswith("## Pre-push test gate")
	assert "Status: **pass**" in text and "Repair turn: not needed" in text
	assert "outcome=pass" in proc.stderr


def test_pr_caused_failure_gets_exactly_one_repair_turn(tmp_path):
	repo, env = _setup(tmp_path, [FAIL, PASS])
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert _editor_calls(tmp_path) == 1
	assert _docker_runs(tmp_path) == 2
	prompt = (_work(tmp_path) / "editor_prompt.txt").read_text(encoding="utf-8")
	assert "=== CAPTURED TEST FAILURES (UNTRUSTED) ===" in prompt
	assert Q8_SENTENCE in prompt
	assert "Never delete, skip or xfail a test." in prompt
	assert "=== EFFECTIVE REPAIR ALLOW-LIST ===" in prompt
	allow = prompt.split("=== EFFECTIVE REPAIR ALLOW-LIST ===", 1)[1].split("===", 1)[0]
	assert "lib/a.py" in allow and "tests/test_a.py" in allow
	failures = prompt.split("=== CAPTURED TEST FAILURES (UNTRUSTED) ===", 1)[1].split("=== CHANGED FILES ===", 1)[0]
	assert not any(line.startswith("::") for line in failures.splitlines())
	assert " ::error::boom" in failures
	assert len(failures.encode("utf-8")) < 17 * 1024
	assert "(truncated at 16 KiB)" in failures
	editor_env = (_work(tmp_path) / "editor_env.txt").read_text(encoding="utf-8")
	assert "CODEX_THREAD_REUSE_STATE_KEY=implement-repair-tests" in editor_env
	assert "CODEX_ISOLATED_MODE=workspace" in editor_env
	assert "IMPLEMENT_STAGED_SUPPORT_RUN_DIR=" not in editor_env
	text = _summary(tmp_path).read_text(encoding="utf-8")
	assert "Repair turn: ran" in text and "Status before the repair turn: **fail**" in text


def test_inherited_only_failures_get_no_repair(tmp_path):
	repo, env = _setup(tmp_path, [INHERITED])
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert _editor_calls(tmp_path) == 0
	assert "Inherited failures" in _summary(tmp_path).read_text(encoding="utf-8")


def test_report_mode_records_failures_without_repair(tmp_path):
	repo, env = _setup(tmp_path, [FAIL])
	env["PREPUSH_TEST_GATE_MODE"] = "report"
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert _editor_calls(tmp_path) == 0
	text = _summary(tmp_path).read_text(encoding="utf-8")
	assert "Status: **fail**" in text and "not run (report mode)" in text


def test_mode_off_runs_nothing(tmp_path):
	repo, env = _setup(tmp_path, [FAIL])
	env["PREPUSH_TEST_GATE_MODE"] = "off"
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert _docker_runs(tmp_path) == 0 and _editor_calls(tmp_path) == 0
	assert not _summary(tmp_path).exists()
	assert "reason=mode_off" in proc.stderr


def test_unknown_mode_logs_and_acts_as_repair(tmp_path):
	repo, env = _setup(tmp_path, [FAIL, PASS])
	env["PREPUSH_TEST_GATE_MODE"] = "bogus"
	proc = _run_step(repo, env)
	assert "outcome=mode_invalid" in proc.stderr
	assert _editor_calls(tmp_path) == 1


def test_module_absent_skips(tmp_path):
	repo, env = _setup(tmp_path, [PASS], with_module=False)
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert "outcome=skipped reason=module_absent" in proc.stderr
	assert _docker_runs(tmp_path) == 0
	assert not _summary(tmp_path).exists()


def test_stray_edits_outside_the_allow_list_are_rolled_back(tmp_path):
	repo, env = _setup(tmp_path, [FAIL, PASS])
	(_work(tmp_path) / "edit.sh").write_text("echo stray > stray.txt\necho changed > other.txt\necho 'X = 3' > lib/a.py\n", encoding="utf-8")
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert not (repo / "stray.txt").exists()
	assert (repo / "other.txt").read_text(encoding="utf-8") == "keep\n"
	assert (repo / "lib" / "a.py").read_text(encoding="utf-8") == "X = 3\n"
	assert "reason=stray_edits_rolled_back" in proc.stderr


def test_repair_that_breaks_syntax_is_reverted(tmp_path):
	repo, env = _setup(tmp_path, [FAIL, FAIL])
	(_work(tmp_path) / "edit.sh").write_text("echo 'X = (' > lib/a.py\n", encoding="utf-8")
	env["FAKE_SYNTAX_RC"] = "1"
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert (repo / "lib" / "a.py").read_text(encoding="utf-8") == "X = 2\n"
	assert "outcome=repair_reverted reason=syntax" in proc.stderr
	assert _editor_calls(tmp_path) == 1
	# The reverted tree is the one run 1 already tested: no second gate run.
	assert _docker_runs(tmp_path) == 1


def test_failed_editor_turn_reverts_its_in_allow_list_edits(tmp_path):
	repo, env = _setup(tmp_path, [FAIL, PASS])
	(_work(tmp_path) / "edit.sh").write_text("echo 'X = (' > lib/a.py\necho new > tests/test_new.py\n", encoding="utf-8")
	env["FAKE_EDITOR_RC"] = "1"
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert (repo / "lib" / "a.py").read_text(encoding="utf-8") == "X = 2\n"
	assert not (repo / "tests" / "test_new.py").exists()
	assert "outcome=repair_skipped reason=editor_rc_1" in proc.stderr
	assert _docker_runs(tmp_path) == 1


def test_allow_list_is_narrowed_to_the_issue_files_touched_scope(tmp_path):
	repo, env = _setup(tmp_path, [FAIL, PASS])
	body = tmp_path / "issue_body.txt"
	body.write_text("Fix.\n\nfiles_touched:\n  - lib/a.py\n", encoding="utf-8")
	env["ISSUE_BODY_FILE"] = str(body)
	(_work(tmp_path) / "edit.sh").write_text("echo '# edited' >> tests/test_a.py\n", encoding="utf-8")
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	prompt = (_work(tmp_path) / "editor_prompt.txt").read_text(encoding="utf-8")
	allow = prompt.split("=== EFFECTIVE REPAIR ALLOW-LIST ===", 1)[1].split("===", 1)[0]
	assert "lib/a.py" in allow and "tests/test_a.py" not in allow
	assert "reason=allow_list_narrowed" in proc.stderr
	assert "# edited" not in (repo / "tests" / "test_a.py").read_text(encoding="utf-8")


def test_automation_paths_need_the_commit_time_grant(tmp_path):
	repo, env = _setup(tmp_path, [FAIL, PASS])
	(repo / "scripts").mkdir()
	(repo / "scripts" / "helper.sh").write_text("echo hi\n", encoding="utf-8")
	_git(repo, "-c", "user.email=t@example.invalid", "-c", "user.name=t", "add", "-A")
	_git(repo, "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", "helper")
	(repo / "lib" / "a.py").write_text("X = 3\n", encoding="utf-8")
	failing = dict(FAIL, failures=[dict(FAIL["failures"][0], file="scripts/helper.sh")])
	(_work(tmp_path) / "queue" / "1.json").write_text(json.dumps(failing), encoding="utf-8")
	body = tmp_path / "issue_body.txt"
	body.write_text("Fix.\n\nfiles_touched:\n  - lib/a.py\n  - scripts/helper.sh\n", encoding="utf-8")
	env.update({"ISSUE_BODY_FILE": str(body), "ISSUE_NUMBER": "5", "ALLOW_WORKFLOW_EDITS": "false"})
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	prompt = (_work(tmp_path) / "editor_prompt.txt").read_text(encoding="utf-8")
	allow = prompt.split("=== EFFECTIVE REPAIR ALLOW-LIST ===", 1)[1].split("===", 1)[0]
	assert "lib/a.py" in allow and "scripts/helper.sh" not in allow


def test_repair_turn_is_time_bounded(tmp_path):
	repo, env = _setup(tmp_path, [FAIL, PASS])
	_run_step(repo, env)
	editor_env = (_work(tmp_path) / "editor_env.txt").read_text(encoding="utf-8")
	match = re.search(r"^CODEX_THREAD_REUSE_TIMEOUT_SECS=(\d+)$", editor_env, re.M)
	assert match and 300 <= int(match.group(1)) <= 3300


def test_summary_lists_the_tests_run(tmp_path):
	repo, env = _setup(tmp_path, [PASS])
	_run_step(repo, env)
	text = _summary(tmp_path).read_text(encoding="utf-8")
	assert "### Tests and checks run" in text and "- `tests/test_a.py`" in text


def test_nested_node_modules_are_mounted_into_the_gate_container(tmp_path):
	repo, env = _setup(tmp_path, [PASS])
	(_work(tmp_path) / "sandbox" / "work" / "tools" / "app" / "node_modules").mkdir(parents=True)
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	log = (_work(tmp_path) / "docker.log").read_text(encoding="utf-8")
	assert "dst=/source/tools/app/node_modules,readonly" in log
	assert "dst=/baseline/tools/app/node_modules,readonly" in log


def test_nested_node_modules_with_spaces_are_mounted(tmp_path):
	repo, env = _setup(tmp_path, [PASS])
	(_work(tmp_path) / "sandbox" / "work" / "tools" / "my app" / "node_modules").mkdir(parents=True)
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	log = (_work(tmp_path) / "docker.log").read_text(encoding="utf-8")
	assert "dst=/source/tools/my app/node_modules,readonly" in log


def test_timeout_above_the_step_budget_is_clamped(tmp_path):
	repo, env = _setup(tmp_path, [PASS])
	env["PREPUSH_TEST_GATE_TIMEOUT_MINUTES"] = "300"
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert "name=PREPUSH_TEST_GATE_TIMEOUT_MINUTES clamped=53" in proc.stderr
	log = (_work(tmp_path) / "docker.log").read_text(encoding="utf-8")
	# The step budget clamp may lower it further by the setup time already used.
	match = re.search(r"--timeout-minutes (\d+) ", log)
	assert match and 1 <= int(match.group(1)) <= 53, log
	budget = re.search(r"timeout_clamped=(\d+)", proc.stderr)
	if budget:
		assert int(match.group(1)) == int(budget.group(1))


def test_step_budget_fit_reserves_the_gate_wall(tmp_path):
	# The wrapper's wall is timeout + 240 s and the step reserves timeout + 300 s
	# (issue #11785), so a 53-minute timeout no longer fits the 55-minute budget:
	# the fit lowers it to at most (3300 - 300) / 60 = 50 minutes.
	repo, env = _setup(tmp_path, [PASS])
	env["PREPUSH_TEST_GATE_TIMEOUT_MINUTES"] = "53"
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert "clamped=53" not in proc.stderr
	log = (_work(tmp_path) / "docker.log").read_text(encoding="utf-8")
	match = re.search(r"--timeout-minutes (\d+) ", log)
	assert match and 1 <= int(match.group(1)) <= 50, log
	budget = re.search(r"outcome=warning reason=step_budget timeout_clamped=(\d+)", proc.stderr)
	assert budget and int(budget.group(1)) == int(match.group(1)), proc.stderr
	# The final line reports the clamped per-run timeout (wfopt-2026-12-31-2).
	assert _implement_timing(_final_gate_line(proc))["timeout_secs"] == int(budget.group(1)) * 60
	# The repair-turn reservation uses the same wall.
	text = (REPO_ROOT / "scripts" / "implement_step_prepush_test_gate.sh").read_text(encoding="utf-8")
	assert text.count("run_wall=$(( gate_timeout * 60 + 300 ))") == 2
	assert "gate_started) - 300) / 60" in text and "* 60 + 120" not in text


def test_zero_padded_timeout_is_read_as_decimal(tmp_path):
	repo, env = _setup(tmp_path, [FAIL, PASS])
	env["PREPUSH_TEST_GATE_TIMEOUT_MINUTES"] = "08"
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	log = (_work(tmp_path) / "docker.log").read_text(encoding="utf-8")
	assert "--timeout-minutes 8 " in log
	assert "value too great for base" not in proc.stderr
	assert _editor_calls(tmp_path) == 1


def test_node_prep_root_is_mounted_into_the_gate_container(tmp_path):
	repo, env = _setup(tmp_path, [PASS])
	(_work(tmp_path) / "sandbox" / "work" / "node_modules").mkdir(parents=True)
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	log = (_work(tmp_path) / "docker.log").read_text(encoding="utf-8")
	assert "dst=/source/node_modules,readonly" in log and "dst=/baseline/node_modules,readonly" in log


def test_summary_lists_changed_assertions_without_their_source_text(tmp_path):
	result = dict(PASS, changed_assertions=[{"file": "tests/test_a.py", "kind": "removed_or_modified", "line": "assert SECRET_TEXT == 1"}])
	repo, env = _setup(tmp_path, [result])
	_run_step(repo, env)
	text = _summary(tmp_path).read_text(encoding="utf-8")
	assert "### Changed pre-existing assertions" in text and "tests/test_a.py" in text
	assert "SECRET_TEXT" not in text


def test_forged_container_summary_never_reaches_the_pr_body_summary(tmp_path):
	repo, env = _setup(tmp_path, [PASS])
	_run_step(repo, env)
	text = _summary(tmp_path).read_text(encoding="utf-8")
	assert "<!-- ai:forged" not in text and "Closes #1" not in text


def test_step_returns_zero_when_runtime_dir_is_missing(tmp_path):
	repo, env = _setup(tmp_path, [PASS])
	env["RUNTIME_DIR"] = str(tmp_path / "does-not-exist")
	proc = _run_step(repo, env)
	assert proc.returncode == 0 and "STEP_RETURNED" in proc.stdout


def _plan(tmp_path: Path) -> Path:
	plan = tmp_path / "plan.txt"
	plan.write_text("## Files likely to change\n- `lib/a.py`\n\n## Functions or modules to implement\n- nothing\n", encoding="utf-8")
	return plan


def test_expected_files_section_for_a_standalone_issue(tmp_path):
	repo, env = _setup(tmp_path, [PASS])
	body = tmp_path / "body.txt"
	body.write_text("Fix a thing.\n", encoding="utf-8")
	proc = subprocess.run(["bash", str(STEP_SCRIPT), "expected-files", str(_plan(tmp_path)), str(body)], cwd=repo, env=env,
		capture_output=True, text=True, timeout=60)
	assert proc.returncode == 0
	assert "EXPECTED FILES (ADVISORY)" in proc.stdout
	assert "- tests/test_a.py" in proc.stdout
	assert "files_touched" not in proc.stdout


def test_expected_files_is_silent_for_orchestrator_children_and_mode_off(tmp_path):
	repo, env = _setup(tmp_path, [PASS])
	body = tmp_path / "body.txt"
	body.write_text("Fix.\n\n---\n**Orchestrator metadata** (do not edit)\n", encoding="utf-8")
	proc = subprocess.run(["bash", str(STEP_SCRIPT), "expected-files", str(_plan(tmp_path)), str(body)], cwd=repo, env=env,
		capture_output=True, text=True, timeout=60)
	assert proc.returncode == 0 and proc.stdout == ""
	body.write_text("Fix.\n", encoding="utf-8")
	env["PREPUSH_TEST_GATE_MODE"] = "off"
	proc = subprocess.run(["bash", str(STEP_SCRIPT), "expected-files", str(_plan(tmp_path)), str(body)], cwd=repo, env=env,
		capture_output=True, text=True, timeout=60)
	assert proc.returncode == 0 and proc.stdout == ""


# --- expected-files scope split (Refs #9775) ----------------------------------------

EXPECTED_TODAY = ("EXPECTED FILES (ADVISORY)\n"
	"Tests and registries the pre-push gate expects this change to affect. This is not a scope.\n")
OUT_OF_SCOPE_HEADING = "OUT-OF-SCOPE EXPECTED FILES (DO NOT EDIT)"


def _expected_files(tmp_path: Path, env: dict[str, str], repo: Path, body_text: str) -> subprocess.CompletedProcess:
	body = tmp_path / "body.txt"
	body.write_text(body_text, encoding="utf-8")
	return subprocess.run(["bash", str(STEP_SCRIPT), "expected-files", str(_plan(tmp_path)), str(body)], cwd=repo, env=env,
		capture_output=True, text=True, timeout=60)


def test_expected_files_moves_out_of_scope_paths_to_a_do_not_edit_section(tmp_path):
	repo, env = _setup(tmp_path, [PASS])
	proc = _expected_files(tmp_path, env, repo, "Fix.\n\nfiles_touched:\n  - lib/a.py\n")
	assert proc.returncode == 0
	assert OUT_OF_SCOPE_HEADING in proc.stdout, proc.stdout + proc.stderr
	before, after = proc.stdout.split(OUT_OF_SCOPE_HEADING, 1)
	assert "- tests/test_a.py" in after and "- tests/test_a.py" not in before
	assert "do not edit them" in after and "in your summary" in after
	assert "reason=expected_files_out_of_scope count=1" in proc.stderr
	assert "reason=expected_files_out_of_scope" not in proc.stdout


def test_expected_files_unchanged_without_a_files_touched_list(tmp_path):
	repo, env = _setup(tmp_path, [PASS])
	proc = _expected_files(tmp_path, env, repo, "Fix a thing.\n")
	assert proc.returncode == 0
	assert proc.stdout.startswith(EXPECTED_TODAY)
	assert "- tests/test_a.py\n" in proc.stdout and proc.stdout.endswith("\n\n")
	assert "OUT-OF-SCOPE" not in proc.stdout


@pytest.mark.parametrize("case", ["guard_missing", "enforce_off", "allow_out_of_scope"])
def test_expected_files_fails_open_when_the_scope_guard_is_missing_or_off(tmp_path, case):
	repo, env = _setup(tmp_path, [PASS])
	if case == "guard_missing":
		(Path(env["IMPLEMENT_STAGED_SUPPORT_RUN_DIR"]) / "files_touched_scope_guard.py").unlink()
	elif case == "enforce_off":
		env["ENFORCE_FILES_TOUCHED"] = "false"
	else:
		env["ALLOW_OUT_OF_SCOPE_FILES"] = "true"
	proc = _expected_files(tmp_path, env, repo, "Fix.\n\nfiles_touched:\n  - lib/a.py\n")
	assert proc.returncode == 0
	assert proc.stdout.startswith(EXPECTED_TODAY)
	assert "- tests/test_a.py" in proc.stdout
	assert "OUT-OF-SCOPE" not in proc.stdout


# --- workflow wiring ------------------------------------------------------------

def _steps(text: str) -> list[tuple[str, str]]:
	"""(name, block) for each top-level job step in implement.yml."""
	parts = re.split(r"(?m)^      - name: ", text)
	steps = []
	for part in parts[1:]:
		name, _, rest = part.partition("\n")
		steps.append((name.strip(), rest))
	return steps


def test_step_sits_between_syntax_enforcement_and_commit():
	steps = _steps(IMPLEMENT_YML.read_text(encoding="utf-8"))
	names = [name for name, _ in steps]
	index = names.index("Pre-push affected-test gate")
	assert names[index - 1] == "Enforce syntax validation outcome"
	assert names[index + 1] == "Commit changes"
	block = steps[index][1]
	assert "        if: env.SKIP_IMPLEMENT != 'true' && env.HEAL_ROUTE != 'true'\n" in block
	assert "        continue-on-error: true\n" in block
	for line in (
		"PREPUSH_TEST_GATE_MODE: ${{ vars.PREPUSH_TEST_GATE_MODE || 'repair' }}",
		"PREPUSH_TEST_GATE_TIMEOUT_MINUTES: ${{ vars.PREPUSH_TEST_GATE_TIMEOUT_MINUTES || '15' }}",
		"PREPUSH_TEST_GATE_LARGE_FILE_TESTS: ${{ vars.PREPUSH_TEST_GATE_LARGE_FILE_TESTS || '50' }}",
		"PREPUSH_TEST_GATE_SHARDS: ${{ vars.PREPUSH_TEST_GATE_SHARDS || '4' }}",
		"PREPUSH_HEAD_RERUN_ENABLED: ${{ vars.PREPUSH_HEAD_RERUN_ENABLED || 'true' }}",
	):
		assert line in block
	run_body = block.split("        run: |\n", 1)[1]
	assert "${{" not in run_body
	assert "implement_step_prepush_test_gate.sh" in run_body and "source " in run_body


def test_pr_body_appends_the_summary_before_the_auto_close_lint():
	steps = dict(_steps(IMPLEMENT_YML.read_text(encoding="utf-8")))
	block = next(body for name, body in steps.items() if name.startswith("Pre-flight — lint PR title/body"))
	assert block.index("prepush_test_gate_summary.md") < block.index("lint_pr_body_auto_close.py")
	assert block.index("prepush_test_gate_summary.md") < block.index('cat "${PR_BODY_FILE}" >> "${PR_LINT_FILE}"')


def test_prompts_carry_the_expected_files_sentence():
	sentence = "Update the tests and registries listed under Expected files together"
	# The inline prompt lives in scripts/implement_step_run_codex_implementation.sh (#10409).
	sys.path.insert(0, str(Path(__file__).resolve().parent))
	from review_autofix_step_scripts import expanded_implement_text
	assert sentence in expanded_implement_text()
	for path in (REPO_ROOT / "prompts" / "mode-implement.txt", REPO_ROOT / "prompts" / "_templates" / "mode-implement.txt"):
		assert sentence in path.read_text(encoding="utf-8")


def test_step_script_is_executable_ascii_and_defaults_its_variables():
	text = STEP_SCRIPT.read_text(encoding="utf-8")
	assert os.access(STEP_SCRIPT, os.X_OK)
	assert text.isascii()
	for default in ('PREPUSH_TEST_GATE_MODE:-repair', 'PREPUSH_TEST_GATE_TIMEOUT_MINUTES:-15',
			'PREPUSH_TEST_GATE_LARGE_FILE_TESTS:-50', 'PREPUSH_TEST_GATE_SHARDS:-4'):
		assert default in text
	assert "api.github.com" not in text and "gh api" not in text


# --- attempt journal (issue #8428, P1) ----------------------------------------------

def _journal_prompt(tmp_path: Path, persist: str | None) -> str:
	repo, env = _setup(tmp_path, [FAIL, PASS])
	prompts = Path(env["IMPLEMENT_STAGED_SUPPORT_RUN_DIR"]).parent / "prompts"
	shutil.copy2(REPO_ROOT / "prompts" / "mode-persist-journal-rules.txt", prompts / "mode-persist-journal-rules.txt")
	(tmp_path / "runtime" / "attempt_journal.txt").write_text(
		"=== BEGIN UNTRUSTED ATTEMPT JOURNAL (host-recorded; note fields are model text) ===\nrow\n=== END UNTRUSTED ATTEMPT JOURNAL ===\n",
		encoding="utf-8")
	env.pop("PERSIST_JOURNAL_ENABLED", None)
	if persist is not None:
		env["PERSIST_JOURNAL_ENABLED"] = persist
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	return (_work(tmp_path) / "editor_prompt.txt").read_text(encoding="utf-8")


def test_journal_on_repair_prompt_shows_implement_deletions_and_rules(tmp_path):
	prompt = _journal_prompt(tmp_path, "true")
	block = prompt.split("\n=== EDITOR DELETIONS THIS ROUND ===\n", 1)[1].split("\n=== END EDITOR DELETIONS THIS ROUND ===\n", 1)[0]
	assert "UNTRUSTED_DATA: (file) lib/a.py" in block and "UNTRUSTED_DATA: -X = 1" in block
	assert "=== BEGIN UNTRUSTED ATTEMPT JOURNAL" in prompt
	assert "=== ATTEMPT JOURNAL REPAIR RULES ===" in prompt


def test_journal_off_repair_prompt_is_byte_identical(tmp_path):
	unset = _journal_prompt(tmp_path / "a", "FALSE")
	off = _journal_prompt(tmp_path / "b", "false")
	assert unset == off
	assert "EDITOR DELETIONS" not in unset and "ATTEMPT JOURNAL" not in unset


def test_journal_rules_prompt_is_staged_and_the_helper_is_staged():
	text = IMPLEMENT_YML.read_text(encoding="utf-8")
	assert "prompts/mode-persist-journal-rules.txt:prompts" in text
	assert "PERSIST_JOURNAL_ENABLED: ${{ vars.PERSIST_JOURNAL_ENABLED || 'true' }}" in text
	steps = dict(_steps(text))
	block = steps["Record attempt journal entry (implement)"]
	assert "        continue-on-error: true\n" in block
	assert "if: always() && env.PERSIST_JOURNAL_ENABLED == 'true'" in block
	assert "--stage implement" in block and "prepush_gate/run2/result.json" in block
	names = [name for name, _ in _steps(text)]
	# #10872 puts the base-missing hand-off between them; the journal reads
	# its outcome, so the hand-off must run first.
	create = names.index("Create Pull Request")
	assert names.index("Hand off issue whose PR base branch disappeared") == create + 1
	assert names.index("Record attempt journal entry (implement)") == create + 2


# --- Repair loop (issue #8427, P3) -------------------------------------------


def _fail_n(count: int) -> dict:
	return _result("fail", failures=[{"test": f"tests/test_a.py#{n}", "file": "tests/test_a.py", "names": ["test_x"],
		"tail": "AssertionError\n"} for n in range(count)])


def _loop_env(env: dict[str, str], **extra: str) -> dict[str, str]:
	env = dict(env)
	env["PERSIST_REPAIR_LOOP_ENABLED"] = "true"
	env.update(extra)
	return env


def _loop_line(proc: subprocess.CompletedProcess) -> str:
	lines = [line for line in proc.stderr.splitlines() if line.startswith("PERSIST repair_loop outcome=") and " turns=" in line]
	assert len(lines) == 1, proc.stderr
	return lines[0]


def test_loop_repairs_while_the_failure_count_drops(tmp_path):
	repo, env = _setup(tmp_path, [_fail_n(3), _fail_n(1), PASS])
	proc = _run_step(repo, _loop_env(env))
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert _editor_calls(tmp_path) == 2
	assert _docker_runs(tmp_path) == 3
	assert all((tmp_path / "runtime" / "prepush_gate" / f"run{n}" / "result.json").is_file() for n in (1, 2, 3))
	text = _summary(tmp_path).read_text(encoding="utf-8")
	assert "Repair turn: ran x2" in text and "Status: **pass**" in text
	assert _loop_line(proc) == "PERSIST repair_loop outcome=pass turns=2 stop=clean acceptance=none"


def test_loop_stops_without_progress(tmp_path):
	repo, env = _setup(tmp_path, [_fail_n(3), _fail_n(3)])
	proc = _run_step(repo, _loop_env(env))
	assert _editor_calls(tmp_path) == 1 and _docker_runs(tmp_path) == 2
	assert "stop=no_progress" in _loop_line(proc)
	assert "Repair turn: ran x1" in _summary(tmp_path).read_text(encoding="utf-8")


def test_loop_honours_the_turn_cap(tmp_path):
	repo, env = _setup(tmp_path, [_fail_n(5), _fail_n(4), _fail_n(3), _fail_n(2)])
	proc = _run_step(repo, _loop_env(env, PERSIST_REPAIR_MAX_TURNS="2"))
	assert _editor_calls(tmp_path) == 2 and _docker_runs(tmp_path) == 3
	assert "turns=2 stop=max_turns" in _loop_line(proc)


def test_loop_turn_cap_falls_back_to_three_for_bad_values(tmp_path):
	repo, env = _setup(tmp_path, [_fail_n(5), _fail_n(4), _fail_n(3), _fail_n(2)])
	proc = _run_step(repo, _loop_env(env, PERSIST_REPAIR_MAX_TURNS="many"))
	assert _editor_calls(tmp_path) == 3 and _docker_runs(tmp_path) == 4
	assert "turns=3 stop=max_turns" in _loop_line(proc)


def test_loop_ends_on_a_reverted_repair(tmp_path):
	repo, env = _setup(tmp_path, [_fail_n(3), PASS])
	proc = _run_step(repo, _loop_env(env, FAKE_SYNTAX_RC="1"))
	assert _editor_calls(tmp_path) == 1 and _docker_runs(tmp_path) == 1
	assert "turns=0 stop=reverted" in _loop_line(proc)
	assert "Repair turn: reverted (syntax)" in _summary(tmp_path).read_text(encoding="utf-8")


def test_loop_stops_when_the_step_budget_cannot_fit_a_turn(tmp_path):
	repo, env = _setup(tmp_path, [_fail_n(3), PASS])
	proc = _run_step(repo, _loop_env(env, PREPUSH_TEST_GATE_TIMEOUT_MINUTES="53"))
	assert _editor_calls(tmp_path) == 0 and _docker_runs(tmp_path) == 1
	assert "turns=0 stop=budget" in _loop_line(proc)
	assert "Repair turn: skipped (step time budget)" in _summary(tmp_path).read_text(encoding="utf-8")


def _stage_acceptance(env: dict[str, str], tmp_path: Path, red_on_base: bool = True) -> None:
	import sys
	sys.path.insert(0, str(REPO_ROOT / "scripts"))
	import acceptance_check
	run_dir = Path(env["IMPLEMENT_STAGED_SUPPORT_RUN_DIR"])
	for name in ("acceptance_check.py", "partial_delivery.py", "targeted_file_context.py"):
		shutil.copy2(REPO_ROOT / "scripts" / name, run_dir / name)
	obj = {"schema": "acceptance.v1", "state": "valid", "source": "plan", "errors": [], "checks": [],
		"tests": [{"path": "tests/test_a.py", "name": "test_x", "red_on_base": red_on_base}],
		"post_merge": None, "post_merge_none": "library change only"}
	plan = tmp_path / "plan.txt"
	plan.write_text("Implementation Plan\n\n" + acceptance_check.marker_line(obj) + "\n<!-- ai:plan-proposal:v1 -->\n", encoding="utf-8")
	env["PLAN_FILE"] = str(plan)


def test_red_on_base_target_passing_on_base_is_unmet_but_drives_no_repair(tmp_path):
	# The merge-base result cannot change by editing head, so no repair turn.
	unmet = dict(PASS, acceptance={"tests/test_a.py::test_x": {"head": "pass", "base": "pass"}})
	repo, env = _setup(tmp_path, [unmet, PASS])
	env = _loop_env(env)
	_stage_acceptance(env, tmp_path)
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert _editor_calls(tmp_path) == 0 and _docker_runs(tmp_path) == 1
	assert _loop_line(proc) == "PERSIST repair_loop outcome=pass turns=0 stop=clean acceptance=unmet"
	scored = json.loads((tmp_path / "runtime" / "acceptance_result.json").read_text(encoding="utf-8"))
	assert scored["state"] == "unmet" and scored["extra_unmet"] == 0


def test_unmet_done_check_target_drives_a_repair(tmp_path):
	unmet = dict(PASS, acceptance={"tests/test_a.py::test_x": {"head": "fail", "base": "not_run"}})
	met = dict(PASS, acceptance={"tests/test_a.py::test_x": {"head": "pass", "base": "fail"}})
	repo, env = _setup(tmp_path, [unmet, met])
	env = _loop_env(env)
	_stage_acceptance(env, tmp_path)
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	first_run = next(line for line in (_work(tmp_path) / "docker.log").read_text(encoding="utf-8").splitlines() if line.startswith("run "))
	assert "dst=/inputs,readonly" in first_run
	assert "--tests-file /inputs/tests.txt" in first_run and "--expect-baseline-fail-file /inputs/baseline_fail.txt" in first_run
	assert _editor_calls(tmp_path) == 1 and _docker_runs(tmp_path) == 2
	prompt = (_work(tmp_path) / "editor_prompt.txt").read_text(encoding="utf-8")
	block = prompt.split("=== BEGIN UNTRUSTED DONE-CHECK STATUS (host-computed; targets are plan text) ===", 1)[1]
	block = block.split("=== END UNTRUSTED DONE-CHECK STATUS ===", 1)[0]
	assert block.strip() == "UNTRUSTED_DATA: tests/test_a.py::test_x: unmet"
	assert "fix the change, not the test" in prompt
	assert _loop_line(proc) == "PERSIST repair_loop outcome=pass turns=1 stop=met acceptance=met"
	scored = json.loads((tmp_path / "runtime" / "acceptance_result.json").read_text(encoding="utf-8"))
	assert scored["state"] == "met"


def test_loop_off_keeps_the_docker_argv_and_writes_no_done_check_files(tmp_path):
	repo, env = _setup(tmp_path, [_fail_n(3), _fail_n(1)])
	_stage_acceptance(env, tmp_path)
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	# /inputs carries the diff file on every run (issue #11785); no done-check file.
	docker = (_work(tmp_path) / "docker.log").read_text(encoding="utf-8")
	assert "/inputs/tests.txt" not in docker and "/inputs/baseline_fail.txt" not in docker and "--tests-file" not in docker
	assert _editor_calls(tmp_path) == 1 and _docker_runs(tmp_path) == 2
	assert "PERSIST repair_loop" not in proc.stderr
	assert not (tmp_path / "runtime" / "acceptance_result.json").exists()
	assert not (tmp_path / "runtime" / "prepush_gate" / "tests.txt").exists()
	assert "Repair turn: ran\n" in _summary(tmp_path).read_text(encoding="utf-8")


def test_workflows_default_the_repair_loop_switches_off():
	for path in (IMPLEMENT_YML, REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"):
		text = path.read_text(encoding="utf-8")
		assert "  PERSIST_REPAIR_LOOP_ENABLED: ${{ vars.PERSIST_REPAIR_LOOP_ENABLED || 'true' }}\n" in text
		assert "  PERSIST_REPAIR_MAX_TURNS: ${{ vars.PERSIST_REPAIR_MAX_TURNS || '3' }}\n" in text
	script = STEP_SCRIPT.read_text(encoding="utf-8")
	assert '"${PERSIST_REPAIR_LOOP_ENABLED:-true}"' in script and '"${PERSIST_REPAIR_MAX_TURNS:-3}"' in script


# #9775: the inline implement prompt files_touched-scope cases live in
# tests/test_implement_inline_prompt_files_touched_scope.py and are collected
# here, since CI already runs this file and ci.yml was outside that issue's
# file grant. A name clash would hide a test, so it fails loudly.
def _collect_inline_prompt_files_touched_scope_cases() -> None:
	import importlib.util

	spec = importlib.util.spec_from_file_location(
		"implement_inline_prompt_files_touched_scope_cases",
		Path(__file__).resolve().parent / "test_implement_inline_prompt_files_touched_scope.py",
	)
	cases = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(cases)
	collected = 0
	for case_name in dir(cases):
		if case_name.startswith("test_") and callable(getattr(cases, case_name)):
			assert case_name not in globals(), case_name
			globals()[case_name] = getattr(cases, case_name)
			collected += 1
	# A renamed or emptied cases module must fail loudly, not collect nothing.
	assert collected >= 5, f"only {collected} inline prompt files_touched scope cases collected"


_collect_inline_prompt_files_touched_scope_cases()


def test_summary_shows_baseline_first_failure_for_inherited_files(tmp_path):
	# Issue #10249: the PR body says why each inherited file fails on the
	# merge-base; a first_failure that is not a string is dropped.
	result = _result("pass", inherited=[
		{"test": "tests/test_a.py", "file": "tests/test_a.py", "names": ["test_x"], "first_failure": "ModuleNotFoundError: No module named 'yaml'"},
		{"test": "tests/test_b.py", "file": "tests/test_b.py", "names": ["test_y"], "first_failure": ["not", "a", "string"]},
	])
	repo, env = _setup(tmp_path, [result])
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	text = _summary(tmp_path).read_text(encoding="utf-8")
	assert "- `tests/test_a.py`: `test_x` (merge-base: `ModuleNotFoundError: No module named 'yaml'`)" in text
	assert "- `tests/test_b.py`: `test_y`\n" in text


# --- issue #11935: selected / ran / not_run on the final line -----------------

# wfopt-2026-12-31-2: five integer timing keys close the final line.
IMPLEMENT_TIMING_TAIL = r" elapsed_secs=\d+ run1_secs=\d+ repair_secs=\d+ run2_secs=\d+ timeout_secs=\d+$"

def _final_gate_line(proc: subprocess.CompletedProcess) -> str:
	final = [line for line in proc.stderr.splitlines() if line.startswith("PREPUSH_TEST_GATE phase=implement outcome=") and " initial=" in line]
	assert len(final) == 1, proc.stderr
	return final[0]


def test_final_line_appends_selected_ran_and_not_run(tmp_path):
	result = dict(_result("unverified"), selected=5, not_run=3, unfinished_ranks=[2, 0, 0, 9, True, "1"])
	repo, env = _setup(tmp_path, [result])
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	line = _final_gate_line(proc)
	# The existing fields keep their order; the counts come after all of them.
	assert line.startswith("PREPUSH_TEST_GATE phase=implement outcome=unverified initial=unverified failures=0 inherited=0 mode=repair repair=")
	assert re.search(r" selected=5 ran=1 not_run=3" + IMPLEMENT_TIMING_TAIL, line), line
	text = _summary(tmp_path).read_text(encoding="utf-8")
	assert "- Not started (budget spent): 3" in text
	assert "- Ranks not finished: 0 (changed in this round), 2 (other selected tests)" in text


@pytest.mark.parametrize("forged", ["7", True, -1, None])
def test_final_line_reports_unknown_for_a_missing_or_forged_not_run(tmp_path, forged):
	result = dict(_result("pass"))
	if forged is not None:
		result["not_run"] = forged
	repo, env = _setup(tmp_path, [result])
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert re.search(r" selected=1 ran=1 not_run=unknown" + IMPLEMENT_TIMING_TAIL, _final_gate_line(proc))
	text = _summary(tmp_path).read_text(encoding="utf-8")
	assert "Not started" not in text and "Ranks not finished" not in text


# --- wfopt-2026-12-31-2: timing keys on the final line ------------------------

IMPLEMENT_TIMING_KEYS = ("elapsed_secs", "run1_secs", "repair_secs", "run2_secs", "timeout_secs")


def _implement_timing(line: str) -> dict[str, int]:
	"""The five timing keys, which must be the last tokens, right after not_run=."""
	tokens = line.split(" ")
	assert tokens[-6].startswith("not_run="), line
	tail = [token.split("=", 1) for token in tokens[-5:]]
	assert [key for key, _ in tail] == list(IMPLEMENT_TIMING_KEYS), line
	assert all(re.fullmatch(r"\d+", value) for _, value in tail), line
	return {key: int(value) for key, value in tail}


def test_implement_final_line_times_run1_repair_and_run2(tmp_path):
	repo, env = _setup(tmp_path, [FAIL, PASS])
	env["PREPUSH_TEST_GATE_TIMEOUT_MINUTES"] = "7"
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert _editor_calls(tmp_path) == 1 and _docker_runs(tmp_path) == 2
	line = _final_gate_line(proc)
	assert line.startswith("PREPUSH_TEST_GATE phase=implement outcome=pass initial=fail failures=0 inherited=0 mode=repair repair=ran")
	timing = _implement_timing(line)
	assert timing["timeout_secs"] == 420
	assert timing["elapsed_secs"] >= timing["run1_secs"] + timing["repair_secs"] + timing["run2_secs"]


def test_implement_final_line_reports_zero_for_unmeasured_parts(tmp_path):
	repo, env = _setup(tmp_path, [PASS])
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	timing = _implement_timing(_final_gate_line(proc))
	assert timing["repair_secs"] == 0 and timing["run2_secs"] == 0
	assert timing["timeout_secs"] == 15 * 60


def test_implement_final_line_carries_timing_with_the_repair_loop_on(tmp_path):
	repo, env = _setup(tmp_path, [_fail_n(3), _fail_n(1), PASS])
	proc = _run_step(repo, _loop_env(env))
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert _editor_calls(tmp_path) == 2 and _docker_runs(tmp_path) == 3
	timing = _implement_timing(_final_gate_line(proc))
	assert timing["elapsed_secs"] >= timing["run1_secs"] + timing["repair_secs"] + timing["run2_secs"]


# --- issue #12875: remediation no-code precheck -------------------------------

REMEDIATION_BODY = "<!-- auto-heal-remediation:v1 -->\nFix the alert.\n"
REMEDIATION_SKIP = "outcome=skipped reason=remediation_no_code_pending"


def _remediation_env(tmp_path: Path, env: dict[str, str], body: str | None = REMEDIATION_BODY, **extra: str) -> dict[str, str]:
	env = dict(env)
	env.update({"REMEDIATION_NO_CODE_GUARD_ENABLED": "true", "PRIOR_PR_BASELINE_BRANCH": "", "HEAL_ROUTE": "false"})
	issue_body = tmp_path / "remediation_body.txt"
	if body is not None:
		issue_body.write_text(body, encoding="utf-8")
	env["ISSUE_BODY_FILE"] = str(issue_body)
	env.update(extra)
	return env


def _docs_only_change(repo: Path) -> None:
	"""Revert the fixture's lib/a.py edit and leave a docs-only change."""
	_git(repo, "checkout", "--", "lib/a.py")
	(repo / "docs").mkdir(exist_ok=True)
	(repo / "docs" / "notes.md").write_text("notes\n", encoding="utf-8")


@pytest.mark.parametrize("loop", ["false", "true"])
def test_remediation_no_code_pending_skips_the_gate(tmp_path, loop):
	repo, env = _setup(tmp_path, [FAIL])
	_docs_only_change(repo)
	proc = _run_step(repo, _remediation_env(tmp_path, env, PERSIST_REPAIR_LOOP_ENABLED=loop))
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert "PREPUSH_TEST_GATE phase=implement " + REMEDIATION_SKIP in proc.stderr, proc.stderr
	assert _docker_runs(tmp_path) == 0 and _editor_calls(tmp_path) == 0
	assert not _summary(tmp_path).exists()
	assert "remediation_precheck_fail_open" not in proc.stderr


@pytest.mark.parametrize("body", [REMEDIATION_BODY, "Fix a thing.\n"])
def test_remediation_precheck_runs_the_gate_when_the_guard_allows(tmp_path, body):
	# The fixture's lib/a.py change is code (or the body is no remediation): exit 0.
	repo, env = _setup(tmp_path, [PASS])
	proc = _run_step(repo, _remediation_env(tmp_path, env, body))
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert REMEDIATION_SKIP not in proc.stderr and "remediation_precheck_fail_open" not in proc.stderr
	assert _docker_runs(tmp_path) == 1


@pytest.mark.parametrize("case", ["helper_exit", "helper_missing", "body_missing"])
def test_remediation_precheck_fails_open(tmp_path, case):
	repo, env = _setup(tmp_path, [PASS])
	_docs_only_change(repo)
	guard = Path(env["IMPLEMENT_STAGED_SUPPORT_RUN_DIR"]) / "files_touched_scope_guard.py"
	if case == "helper_exit":
		guard.write_text("import sys\nsys.exit(3)\n", encoding="utf-8")
	elif case == "helper_missing":
		guard.unlink()
	proc = _run_step(repo, _remediation_env(tmp_path, env, None if case == "body_missing" else REMEDIATION_BODY))
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert REMEDIATION_SKIP not in proc.stderr
	assert _docker_runs(tmp_path) == 1
	if case == "helper_exit":
		assert "outcome=info reason=remediation_precheck_fail_open detail=helper_exit_3" in proc.stderr
	elif case == "helper_missing":
		assert "outcome=info reason=remediation_precheck_fail_open detail=helper_missing" in proc.stderr
	else:
		assert "remediation_precheck_fail_open" not in proc.stderr


def test_remediation_precheck_uses_the_verified_support_checkout_guard(tmp_path):
	repo, env = _setup(tmp_path, [PASS])
	_docs_only_change(repo)
	(Path(env["IMPLEMENT_STAGED_SUPPORT_RUN_DIR"]) / "files_touched_scope_guard.py").unlink()
	support = repo / ".codex-workflow-src" / "scripts"
	support.mkdir(parents=True)
	shutil.copy2(REPO_ROOT / "scripts" / "files_touched_scope_guard.py", support / "files_touched_scope_guard.py")
	(repo / ".git" / "info" / "exclude").write_text(".codex-workflow-src/\n", encoding="utf-8")
	proc = _run_step(repo, _remediation_env(tmp_path, env))
	assert REMEDIATION_SKIP in proc.stderr, proc.stderr
	assert (tmp_path / "runtime" / "prepush_gate_support" / "files_touched_scope_guard.py").is_file()
	assert _docker_runs(tmp_path) == 0


def test_remediation_precheck_never_uses_the_pr_checkout_guard(tmp_path):
	repo, env = _setup(tmp_path, [PASS])
	_docs_only_change(repo)
	(Path(env["IMPLEMENT_STAGED_SUPPORT_RUN_DIR"]) / "files_touched_scope_guard.py").unlink()
	(repo / "scripts").mkdir()
	(repo / "scripts" / "files_touched_scope_guard.py").write_text("import sys\nsys.exit(40)\n", encoding="utf-8")
	proc = _run_step(repo, _remediation_env(tmp_path, env))
	assert REMEDIATION_SKIP not in proc.stderr
	assert "detail=helper_missing" in proc.stderr
	assert _docker_runs(tmp_path) == 1


def test_remediation_precheck_runs_the_gate_when_tests_are_selected(tmp_path):
	repo, env = _setup(tmp_path, [PASS])
	_git(repo, "checkout", "--", "lib/a.py")
	(repo / "tests" / "test_a.py").write_text("# covers lib/a.py\nfrom lib import a\n# more\n", encoding="utf-8")
	proc = _run_step(repo, _remediation_env(tmp_path, env))
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert REMEDIATION_SKIP not in proc.stderr and "remediation_precheck_fail_open" not in proc.stderr
	assert _docker_runs(tmp_path) == 1


def test_remediation_precheck_runs_the_gate_when_a_rename_moves_code(tmp_path):
	# `git diff HEAD` lists only docs/a.md for the rename; the commit guard's
	# --no-renames listing sees lib/a.py (code) and allows the commit.
	repo, env = _setup(tmp_path, [PASS])
	_git(repo, "checkout", "--", "lib/a.py")
	(repo / "docs").mkdir()
	_git(repo, "mv", "lib/a.py", "docs/a.md")
	proc = _run_step(repo, _remediation_env(tmp_path, env))
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert REMEDIATION_SKIP not in proc.stderr
	assert _docker_runs(tmp_path) == 1


@pytest.mark.parametrize("extra", [{"PRIOR_PR_BASELINE_BRANCH": "ai/issue-1"}, {"REMEDIATION_NO_CODE_GUARD_ENABLED": "false"},
	{"HEAL_ROUTE": "true"}])
def test_remediation_precheck_respects_baseline_and_switch(tmp_path, extra):
	repo, env = _setup(tmp_path, [PASS])
	_docs_only_change(repo)
	proc = _run_step(repo, _remediation_env(tmp_path, env, **extra))
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert REMEDIATION_SKIP not in proc.stderr and "remediation_precheck_fail_open" not in proc.stderr
	assert _docker_runs(tmp_path) == 1


def test_remediation_precheck_runs_the_gate_when_the_done_check_adds_tests(tmp_path):
	repo, env = _setup(tmp_path, [PASS])
	_docs_only_change(repo)
	env = _remediation_env(tmp_path, env, PERSIST_REPAIR_LOOP_ENABLED="true")
	_stage_acceptance(env, tmp_path)
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert REMEDIATION_SKIP not in proc.stderr
	assert _docker_runs(tmp_path) == 1


def test_gate_step_forwards_the_remediation_guard_env():
	steps = dict(_steps(IMPLEMENT_YML.read_text(encoding="utf-8")))
	gate, commit = steps["Pre-push affected-test gate"], steps["Commit changes"]
	for key in ("REMEDIATION_NO_CODE_GUARD_ENABLED", "PRIOR_PR_BASELINE_BRANCH"):
		commit_line = next(line for line in commit.splitlines() if line.startswith(f"          {key}: "))
		assert commit_line + "\n" in gate, key
	for line in ("        id: prepush_test_gate\n", "        continue-on-error: true\n", "        timeout-minutes: 60\n",
			"        if: env.SKIP_IMPLEMENT != 'true' && env.HEAL_ROUTE != 'true'\n"):
		assert line in gate
	script = STEP_SCRIPT.read_text(encoding="utf-8")
	assert '"${REMEDIATION_NO_CODE_GUARD_ENABLED:-true}"' in script and '"${PRIOR_PR_BASELINE_BRANCH:-}"' in script


def test_remediation_precheck_counts_a_new_file_as_added(tmp_path):
	# A new docs file is "A" in the gate run, so rule 4 selects generate-check;
	# the precheck's selection must see the same status and run the gate.
	repo, env = _setup(tmp_path, [PASS])
	_git(repo, "checkout", "--", "lib/a.py")
	(repo / "Makefile").write_text("generate-check:\n\ttrue\n", encoding="utf-8")
	_git(repo, "add", "Makefile")
	_git(repo, "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", "make")
	_docs_only_change(repo)
	proc = _run_step(repo, _remediation_env(tmp_path, env))
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert REMEDIATION_SKIP not in proc.stderr and "remediation_precheck_fail_open" not in proc.stderr
	assert _docker_runs(tmp_path) == 1


# Post-repair margin (workflow log analysis 2027-01-02, finding S1/R2): the
# repair editor's bound also reserves PREPUSH_REPAIR_POST_MARGIN_SECS (default
# 60, 0..600) for the cleanup and syntax checks after the editor, so an editor
# that uses its whole bound no longer makes the re-run check skip the re-run.
# Default gate timeout 15 min: run_wall = 1200, old bound = 2100 - elapsed.
def _repair_editor_timeout(tmp_path: Path, env: dict[str, str], repo: Path) -> int:
	proc = _run_step(repo, env)
	assert "STEP_RETURNED" in proc.stdout, proc.stderr
	assert "value too great for base" not in proc.stderr
	assert _editor_calls(tmp_path) == 1
	editor_env = (_work(tmp_path) / "editor_env.txt").read_text(encoding="utf-8")
	match = re.search(r"^CODEX_THREAD_REUSE_TIMEOUT_SECS=(\d+)$", editor_env, re.M)
	assert match, editor_env
	return int(match.group(1))


def test_repair_turn_reserves_the_post_repair_margin(tmp_path):
	repo, env = _setup(tmp_path, [FAIL, PASS])
	assert 1980 <= _repair_editor_timeout(tmp_path, env, repo) <= 2040


@pytest.mark.parametrize("value", ["abc", "601", "-1", "1000", "6 0", ""])
def test_invalid_post_repair_margin_falls_back_to_default(tmp_path, value):
	repo, env = _setup(tmp_path, [FAIL, PASS])
	env["PREPUSH_REPAIR_POST_MARGIN_SECS"] = value
	assert 1980 <= _repair_editor_timeout(tmp_path, env, repo) <= 2040


def test_zero_post_repair_margin_keeps_the_old_bound(tmp_path):
	repo, env = _setup(tmp_path, [FAIL, PASS])
	env["PREPUSH_REPAIR_POST_MARGIN_SECS"] = "0"
	assert 2040 <= _repair_editor_timeout(tmp_path, env, repo) <= 2100


def test_zero_padded_post_repair_margin_is_read_as_decimal(tmp_path):
	repo, env = _setup(tmp_path, [FAIL, PASS])
	env["PREPUSH_REPAIR_POST_MARGIN_SECS"] = "080"
	assert 1960 <= _repair_editor_timeout(tmp_path, env, repo) <= 2020


def test_post_repair_margin_at_the_cap_is_honoured(tmp_path):
	repo, env = _setup(tmp_path, [FAIL, PASS])
	env["PREPUSH_REPAIR_POST_MARGIN_SECS"] = "600"
	assert 1440 <= _repair_editor_timeout(tmp_path, env, repo) <= 1500
