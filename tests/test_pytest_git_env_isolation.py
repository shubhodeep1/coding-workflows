"""Regression test: workflow git variables must not reach the test suite.

Background
----------
The implement workflow exports ``GIT_DIR`` / ``GIT_WORK_TREE`` into
``$GITHUB_ENV``. When the codex editor ran ``pytest`` during the implement
run for issue #4092, ``tests/test_assemble_changelog.py`` inherited the pair,
its scratch-repo ``git init`` / ``git add -A`` / ``git commit -m base`` were
rebound to the real checkout, and commit ``37c72a5`` (author
``test <test@example.invalid>``) landed on ``ai/issue-4092`` with a
1,654-line revert of the branch's runtime helpers. PR #4093's review rounds
then failed with ``model_provider_broker_start: command not found``
(review run 34982425230).

``tests/conftest.py`` now strips the repo-pinning variables for the whole
session. This test pins that contract end to end: it launches a nested
pytest run of the changelog tests with ``GIT_DIR`` / ``GIT_WORK_TREE``
pointed at a sentinel repository and asserts the sentinel repository is
untouched afterwards and the nested run passed. Before the conftest fix the
nested run switched the sentinel repository's branch and two tests failed.

The same workflow also exports the self-repo staged-support ledger paths
(``STAGED_SUPPORT_LEDGER``, ``STAGED_SUPPORT_BASE_DIR``,
``STAGED_SUPPORT_EDITOR_HEAD_LEDGER``, ``IMPLEMENT_STAGED_SUPPORT_RUN_DIR``).
During the implement runs for issues #4227 / #4242 (35614385686,
35628923735, 35642366131, 35656715219) the editor's pytest run of
``tests/test_implement_post_codex_recovery.py`` inherited
``STAGED_SUPPORT_EDITOR_HEAD_LEDGER``, the round-trip test appended its
fixture path ``scripts/helper.sh`` to the workflow's real editor-head
ledger, and the post-editor ``reinstall`` failed with
``IMPLEMENT_STAGED_SUPPORT_BASE_MISSING path=scripts/helper.sh``. The second
nested run below points that variable at a sentinel ledger and asserts the
sentinel stays empty.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from conftest import (
	REPO_PINNING_GIT_ENV_VARS,
	RUNNER_COMMAND_FILE_ENV_VARS,
	RUNNER_STEP_ENV_VARS,
	RUNNER_STEP_OUTPUT_ENV_VAR,
	STAGED_SUPPORT_RUNTIME_ENV_VARS,
	WORKFLOW_RUNTIME_ENV_VARS,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
PROBE_TEST_FILE = "tests/test_assemble_changelog.py"
PROBE_TEST_SELECTION = "concurrent_prs or union_backstop"
SENTINEL_BRANCH = "sentinel"
STAGED_SUPPORT_PROBE_TEST_FILE = "tests/test_implement_post_codex_recovery.py"
STAGED_SUPPORT_PROBE_TEST_SELECTION = "staged_support_workspace_restore_then_reinstall_round_trip"


def _clean_git_env(home: Path) -> dict[str, str]:
	env = {
		key: value
		for key, value in os.environ.items()
		if key not in WORKFLOW_RUNTIME_ENV_VARS
	}
	env["HOME"] = str(home)
	env["GIT_CONFIG_NOSYSTEM"] = "1"
	env["GIT_AUTHOR_NAME"] = env["GIT_COMMITTER_NAME"] = "sentinel"
	env["GIT_AUTHOR_EMAIL"] = env["GIT_COMMITTER_EMAIL"] = "sentinel@example.invalid"
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	# Keep user-installed test dependencies visible after HOME is isolated.
	env["PYTHONPATH"] = os.pathsep.join(sys.path)
	return env


def _git(repo: Path, env: dict[str, str], *args: str) -> str:
	completed = subprocess.run(
		["git", *args],
		cwd=str(repo),
		env=env,
		capture_output=True,
		text=True,
		check=True,
	)
	return completed.stdout.strip()


def test_repo_pinning_git_env_vars_are_stripped_in_session() -> None:
	for variable_name in REPO_PINNING_GIT_ENV_VARS:
		assert variable_name not in os.environ, (
			f"{variable_name} leaked into the pytest session; tests/conftest.py must strip it"
		)


def test_staged_support_runtime_env_vars_are_stripped_in_session() -> None:
	assert STAGED_SUPPORT_RUNTIME_ENV_VARS == (
		"STAGED_SUPPORT_LEDGER",
		"STAGED_SUPPORT_BASE_DIR",
		"STAGED_SUPPORT_EDITOR_HEAD_LEDGER",
		"IMPLEMENT_STAGED_SUPPORT_RUN_DIR",
	)
	for variable_name in STAGED_SUPPORT_RUNTIME_ENV_VARS:
		assert variable_name in WORKFLOW_RUNTIME_ENV_VARS
		assert variable_name not in os.environ, (
			f"{variable_name} leaked into the pytest session; tests/conftest.py must strip it"
		)


def test_runner_step_env_vars_are_stripped_in_session() -> None:
	"""PR #10572, PR #12363: the runner's step id and run number must not reach tests that read them."""
	assert RUNNER_STEP_ENV_VARS == ("GITHUB_ACTION", "GITHUB_RUN_NUMBER")
	for variable_name in RUNNER_STEP_ENV_VARS:
		assert variable_name in WORKFLOW_RUNTIME_ENV_VARS
		assert variable_name not in os.environ, (
			f"{variable_name} leaked into the pytest session; tests/conftest.py must strip it"
		)


def test_runner_command_file_env_vars_are_stripped_in_session() -> None:
	"""Issue #11182: a test must not append to the CI job's GITHUB_PATH / GITHUB_ENV."""
	assert RUNNER_COMMAND_FILE_ENV_VARS == ("GITHUB_PATH", "GITHUB_ENV")
	for variable_name in RUNNER_COMMAND_FILE_ENV_VARS:
		assert variable_name in WORKFLOW_RUNTIME_ENV_VARS
		assert variable_name not in os.environ, (
			f"{variable_name} leaked into the pytest session; tests/conftest.py must strip it"
		)


def test_inherited_gh_call_counter_dir_is_stripped_from_path_in_session() -> None:
	"""Issue #11182: a counter dir an earlier CI step left on PATH must not reach tests."""
	leaked_entries = [entry for entry in os.environ.get("PATH", "").split(os.pathsep) if "/gh_call_counter." in entry]
	assert leaked_entries == [], f"gh_call_counter dir leaked into the pytest session PATH: {leaked_entries}"


def test_nested_pytest_with_runner_command_files_leaves_them_untouched(tmp_path: Path) -> None:
	"""The CI shape of run 48923888257 (issue #11182).

	Both probe tests install a gh shim whose installer appends the shim dir to
	GITHUB_PATH. Run with the runner's command files set, they appended their
	tmp_path dirs there, so later steps of the CI job found a fake gh first on
	PATH. With the session fixture the runner's files stay empty. The nested
	run also starts with a counter dir an earlier step left on PATH; the session
	fixture must drop it before any test runs.
	"""
	home = tmp_path / "home"
	home.mkdir()
	nested_env = _clean_git_env(home)
	runner_path_file = tmp_path / "github_path"
	runner_env_file = tmp_path / "github_env"
	runner_path_file.write_text("", encoding="utf-8")
	runner_env_file.write_text("", encoding="utf-8")
	nested_env["GITHUB_PATH"] = str(runner_path_file)
	nested_env["GITHUB_ENV"] = str(runner_env_file)
	inherited_counter_dir = tmp_path / "earlier_step" / "gh_call_counter.INHERITED"
	inherited_counter_dir.mkdir(parents=True)
	for shim_name in ("gh", "gh-call-counter-summary"):
		shim_path = inherited_counter_dir / shim_name
		shim_path.write_text("#!/usr/bin/env bash\necho inherited-counter-shim >&2\nexit 97\n", encoding="utf-8")
		shim_path.chmod(0o755)
	nested_env["PATH"] = f"{inherited_counter_dir}{os.pathsep}{nested_env.get('PATH', '')}"
	completed = subprocess.run(
		[
			sys.executable,
			"-m",
			"pytest",
			"-q",
			"-rA",
			"-p",
			"no:cacheprovider",
			"tests/test_gh_retry_stdout_isolation.py::test_pat_budget_snapshot_and_window_change",
			"tests/test_comment_signature.py",
			"tests/test_pytest_git_env_isolation.py::test_inherited_gh_call_counter_dir_is_stripped_from_path_in_session",
			"-k",
			"pat_budget_snapshot or python_helpers_put_the_shim_on_path or inherited_gh_call_counter_dir",
		],
		cwd=str(REPO_ROOT),
		env=nested_env,
		capture_output=True,
		text=True,
		check=False,
		timeout=300,
	)
	assert completed.returncode == 0, (
		"nested pytest run failed with the runner's command files set\n"
		f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
	)
	assert " passed" in completed.stdout, completed.stdout
	# Every probe must actually run, so a rename cannot silently drop one leaker.
	for probe_name in (
		"test_pat_budget_snapshot_and_window_change",
		"test_python_helpers_put_the_shim_on_path",
		"test_inherited_gh_call_counter_dir_is_stripped_from_path_in_session",
	):
		assert any(
			line.startswith("PASSED ") and f"::{probe_name}" in line for line in completed.stdout.splitlines()
		), (
			f"probe {probe_name} did not run in the nested session\n{completed.stdout}"
		)
	assert runner_path_file.read_text(encoding="utf-8") == "", "a test appended to the runner's GITHUB_PATH"
	assert runner_env_file.read_text(encoding="utf-8") == "", "a test appended to the runner's GITHUB_ENV"


def test_github_output_points_at_a_private_per_test_file() -> None:
	"""PR #11423: every test gets its own writable GITHUB_OUTPUT file."""
	output_path = os.environ.get(RUNNER_STEP_OUTPUT_ENV_VAR, "")
	assert RUNNER_STEP_OUTPUT_ENV_VAR == "GITHUB_OUTPUT"
	assert output_path, "tests/conftest.py must set GITHUB_OUTPUT for every test"
	assert Path(output_path).is_file()
	assert Path(output_path).parent.name.startswith("github_output")


def test_inherited_github_output_accepts_a_set_u_append() -> None:
	"""Nested probe for the fixture itself: unlike the judge-prompt helpers,
	which now set their own GITHUB_OUTPUT, this copies os.environ unchanged,
	so it fails under set -u (or writes to the runner's file) without
	tests/conftest.py's _isolate_github_output_file."""
	subprocess.run(
		["bash", "-c", 'set -u; printf "probe_key=probe_value\\n" >> "$GITHUB_OUTPUT"'],
		env=os.environ.copy(),
		check=True,
		timeout=30,
	)
	output_path = Path(os.environ[RUNNER_STEP_OUTPUT_ENV_VAR])
	assert output_path.read_text(encoding="utf-8") == "probe_key=probe_value\n"


GITHUB_OUTPUT_PROBE_TESTS = (
	"tests/test_pytest_git_env_isolation.py::test_inherited_github_output_accepts_a_set_u_append",
	"tests/test_review_rereview_and_approval_rubric.py",
	"tests/test_review_surface_prompt_hardening.py::test_phase_e_review_surface_prompts_keep_injected_fence_text_as_data",
)


def _run_github_output_probes(tmp_path: Path, runner_output: Path | None) -> subprocess.CompletedProcess:
	home = tmp_path / "home"
	home.mkdir(exist_ok=True)
	nested_env = _clean_git_env(home)
	nested_env.pop(RUNNER_STEP_OUTPUT_ENV_VAR, None)
	if runner_output is not None:
		nested_env[RUNNER_STEP_OUTPUT_ENV_VAR] = str(runner_output)
	return subprocess.run(
		[sys.executable, "-m", "pytest", "-q", "-rA", "-p", "no:cacheprovider", *GITHUB_OUTPUT_PROBE_TESTS],
		cwd=str(REPO_ROOT),
		env=nested_env,
		capture_output=True,
		text=True,
		check=False,
		timeout=300,
	)


def test_nested_pytest_without_github_output_passes_review_judge_probes(tmp_path: Path) -> None:
	"""A local run has no GITHUB_OUTPUT; the review-blocked judge prompt block
	writes to it under set -u and used to fail with an unbound variable."""
	completed = _run_github_output_probes(tmp_path, None)
	assert completed.returncode == 0, f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
	assert " passed" in completed.stdout, completed.stdout
	# The fixture probe must actually run, so a rename or skip cannot drop it.
	assert any(
		line.startswith("PASSED ") and "::test_inherited_github_output_accepts_a_set_u_append" in line
		for line in completed.stdout.splitlines()
	), completed.stdout


def test_nested_pytest_with_runner_github_output_leaves_it_untouched(tmp_path: Path) -> None:
	"""In CI the runner's GITHUB_OUTPUT must never receive a test's lines."""
	runner_output = tmp_path / "runner_github_output"
	runner_output.write_text("", encoding="utf-8")
	completed = _run_github_output_probes(tmp_path, runner_output)
	assert completed.returncode == 0, f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
	assert any(
		line.startswith("PASSED ") and "::test_inherited_github_output_accepts_a_set_u_append" in line
		for line in completed.stdout.splitlines()
	), completed.stdout
	assert runner_output.read_text(encoding="utf-8") == "", "a test wrote to the runner's GITHUB_OUTPUT"


def test_nested_pytest_with_workflow_staged_support_env_leaves_sentinel_ledger_untouched(tmp_path: Path) -> None:
	"""The workflow shape of implement runs 35614385686..35656715219 (#4227 / #4242).

	The implement job exports the live ledger paths into the editor's
	environment; the editor validates its change with pytest; the staged-support
	round-trip test runs ``implement_staged_support_workspace.sh restore``
	against its own scratch ledger. Before the conftest fix the helper appended
	``scripts/helper.sh`` to the *inherited* editor-head ledger and the test
	failed on its own ledger assertion; the workflow's later ``reinstall`` then
	failed closed on the polluted entry.
	"""
	home = tmp_path / "home"
	home.mkdir()
	env = _clean_git_env(home)

	live_runtime_dir = tmp_path / "codex-implement-sentinel"
	live_runtime_dir.mkdir()
	sentinel_editor_head_ledger = live_runtime_dir / "staged_support_editor_head.txt"
	sentinel_editor_head_ledger.write_text("", encoding="utf-8")
	sentinel_ledger = live_runtime_dir / "staged_support_overwrites.txt"
	sentinel_ledger.write_text("scripts/codex_helpers.sh\n", encoding="utf-8")
	sentinel_base_dir = live_runtime_dir / "staged_support_base"
	sentinel_base_dir.mkdir()
	sentinel_run_dir = live_runtime_dir / "staged_support_run" / "scripts"
	sentinel_run_dir.mkdir(parents=True)

	nested_env = dict(env)
	nested_env["STAGED_SUPPORT_LEDGER"] = str(sentinel_ledger)
	nested_env["STAGED_SUPPORT_BASE_DIR"] = str(sentinel_base_dir)
	nested_env["STAGED_SUPPORT_EDITOR_HEAD_LEDGER"] = str(sentinel_editor_head_ledger)
	nested_env["IMPLEMENT_STAGED_SUPPORT_RUN_DIR"] = str(sentinel_run_dir)

	completed = subprocess.run(
		[
			sys.executable,
			"-m",
			"pytest",
			"-q",
			"-p",
			"no:cacheprovider",
			STAGED_SUPPORT_PROBE_TEST_FILE,
			"-k",
			STAGED_SUPPORT_PROBE_TEST_SELECTION,
		],
		cwd=str(REPO_ROOT),
		env=nested_env,
		capture_output=True,
		text=True,
		check=False,
		timeout=300,
	)
	assert completed.returncode == 0, (
		"nested pytest run failed under the workflow's staged-support environment\n"
		f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
	)
	assert "1 passed" in completed.stdout, completed.stdout

	assert sentinel_editor_head_ledger.read_text(encoding="utf-8") == "", (
		"the round-trip test wrote into the inherited editor-head ledger"
	)
	assert sentinel_ledger.read_text(encoding="utf-8") == "scripts/codex_helpers.sh\n"
	assert sorted(path.name for path in sentinel_base_dir.iterdir()) == []
	assert sorted(path.name for path in sentinel_run_dir.iterdir()) == []


def test_nested_pytest_with_workflow_git_env_leaves_sentinel_repo_untouched(tmp_path: Path) -> None:
	home = tmp_path / "home"
	home.mkdir()
	env = _clean_git_env(home)

	sentinel_repo = tmp_path / "sentinel-repo"
	sentinel_repo.mkdir()
	_git(sentinel_repo, env, "init", "-q", "-b", SENTINEL_BRANCH)
	(sentinel_repo / "README.md").write_text("sentinel\n", encoding="utf-8")
	_git(sentinel_repo, env, "add", "-A")
	_git(sentinel_repo, env, "commit", "-q", "-m", "sentinel")
	head_before = _git(sentinel_repo, env, "rev-parse", "HEAD")

	# The workflow shape: the object store lives in one place, the work tree
	# in another, and both are pinned through the environment.
	detached_work_tree = tmp_path / "work-tree"
	detached_work_tree.mkdir()
	nested_env = dict(env)
	nested_env["GIT_DIR"] = str(sentinel_repo / ".git")
	nested_env["GIT_WORK_TREE"] = str(detached_work_tree)

	completed = subprocess.run(
		[
			sys.executable,
			"-m",
			"pytest",
			"-q",
			"-p",
			"no:cacheprovider",
			PROBE_TEST_FILE,
			"-k",
			PROBE_TEST_SELECTION,
		],
		cwd=str(REPO_ROOT),
		env=nested_env,
		capture_output=True,
		text=True,
		check=False,
		timeout=300,
	)
	assert completed.returncode == 0, (
		"nested pytest run failed under GIT_DIR/GIT_WORK_TREE\n"
		f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
	)

	assert _git(sentinel_repo, env, "rev-parse", "HEAD") == head_before
	assert _git(sentinel_repo, env, "symbolic-ref", "--short", "HEAD") == SENTINEL_BRANCH
	assert _git(sentinel_repo, env, "rev-list", "--count", "HEAD") == "1"
	assert _git(sentinel_repo, env, "branch", "--list", "--format=%(refname:short)") == SENTINEL_BRANCH
