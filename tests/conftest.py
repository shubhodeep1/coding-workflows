"""Session-wide pytest fixtures for the coding-workflows test suite.

Repo-pinning git environment isolation
--------------------------------------
The implement / review_autofix / validate workflows export ``GIT_DIR`` and
``GIT_WORK_TREE`` into ``$GITHUB_ENV`` ("Activate workspace shell context")
so every later step shares the source checkout's object store and a detached
per-issue work tree. Anything launched from those steps inherits the pair,
including the codex editor and every ``pytest`` it runs while validating its
own change.

Git resolves its repository from those variables *before* it looks at
``cwd``, so a test that builds a scratch repository under ``tmp_path`` with
``git init`` / ``git add -A`` / ``git commit`` and only sets ``cwd`` is
silently rebound to the real checkout: ``git init`` re-initialises the real
repository, ``git add -A`` stages the entire live work tree (including the
support scripts the staging step installed over the branch's tracked
files), and ``git commit`` lands on the real branch with the test's
throwaway identity.

That is exactly how commit ``37c72a5`` ("base", author
``test <test@example.invalid>``) reached PR #4093 during implement run for
issue #4092: ``tests/test_assemble_changelog.py`` copies ``os.environ`` for
its git helper, the copy carried the workflow's ``GIT_DIR`` /
``GIT_WORK_TREE``, and the resulting commit reverted 1,654 lines across 32
files, including eight runtime helpers (``scripts/codex_helpers.sh`` lost
``model_provider_broker_start``), so every later review round died with
``model_provider_broker_start: command not found`` (review run
34982425230).

Several tests already strip these variables one by one. This fixture makes
the guarantee suite-wide: the repo-pinning variables are removed from
``os.environ`` for the whole session, so every git subprocess a test spawns
resolves its repository from ``cwd`` (or from variables the test sets
itself). Tests that deliberately exercise ``GIT_DIR`` handling keep working
because they set the variables inside the test body.

Staged-support ledger isolation
-------------------------------
The same implement workflow exports the self-repo staged-support ledger
paths into ``$GITHUB_ENV`` ("Stage workflow support files"):
``STAGED_SUPPORT_LEDGER``, ``STAGED_SUPPORT_BASE_DIR``,
``STAGED_SUPPORT_EDITOR_HEAD_LEDGER`` and ``IMPLEMENT_STAGED_SUPPORT_RUN_DIR``.
``scripts/implement_staged_support_workspace.sh`` and
``scripts/implement_commit_changes.sh`` read ``STAGED_SUPPORT_EDITOR_HEAD_LEDGER``
from the environment before falling back to a path next to the ledger, so a
test that runs either helper against a scratch runtime directory but builds its
environment from ``os.environ`` appends its fixture paths to the *workflow's*
editor-head ledger instead of its own.

That is how implement runs 35614385686, 35628923735, 35642366131 and
35656715219 (issues #4227 / #4242, project #4139) failed: the editor ran
``tests/test_implement_post_codex_recovery.py`` to validate its change, the
round-trip test appended ``scripts/helper.sh`` to
``/tmp/codex-implement-<run>/staged_support_editor_head.txt``, and the
workflow's post-editor ``reinstall`` then died with
``IMPLEMENT_STAGED_SUPPORT_BASE_MISSING path=scripts/helper.sh`` after the
editor had already produced a complete change set. The stall poller retried
and re-issued the same failing run four times. The variables are stripped
here for the same reason as the git ones: a helper under test must only see
the runtime paths the test itself sets.

Runner step variable
--------------------
GitHub sets ``GITHUB_ACTION`` to the id of the step that is running
(``__run_56`` for an unnamed ``run:`` step), so its value differs between
steps, jobs and a local run. PR #10572 names the step from it in the gh call
counter it adds, and that PR's test, which expected ``top=unknown:1``, passed
locally but failed final CI on system-Python shards 18 and 31 because the
runner's value leaked in. The session fixture strips it, so a test only sees
a step id it sets itself.

``GITHUB_RUN_NUMBER`` is stripped the same way. The poller rotates its capped
work windows by it, so a test that expects the first window passed locally
and failed in every final CI run (PR #12363).

Runner command files
--------------------
``GITHUB_PATH`` and ``GITHUB_ENV`` name the runner's command files: a line a
process appends there changes ``PATH`` or the environment of every later step
of the job. ``gh_call_counter_install`` and the comment-signing shim append
their shim directory to ``GITHUB_PATH``, so a test that ran them with the
runner's value appended its private ``tmp_path`` directory to the CI job's
``PATH``. In CI run 48923888257 (issue #11182)
``test_pat_budget_snapshot_and_window_change`` did that in one step of
system-Python shard 31, and five ``tests/test_comment_signature.py`` tests in
the next step of the same job then found a fake ``gh`` first on their
``PATH`` and failed; ``test_python_helpers_put_the_shim_on_path`` leaked the
same way. That red main also held PR #10808's final CI. The session fixture
strips both variables, so a test only writes to command files it sets itself,
and drops any ``/gh_call_counter.`` entry already on ``PATH``, so a counter
directory inherited from an earlier step cannot shadow a test's fake ``gh``.

Step output file
----------------
``GITHUB_OUTPUT`` names the runner's step-output file. Review scripts append
``key=value`` lines to it under ``set -u`` (``scripts/review_rb_judge.sh``
writes ``judge_handled=`` / ``judge_skip_reason=`` there). A test that copies
``os.environ`` into a subprocess then either wrote into the CI step's real
outputs or, in a local run where the variable is unset, failed with
``GITHUB_OUTPUT: unbound variable``: six review-blocked judge prompt tests
(``tests/test_review_rereview_and_approval_rubric.py``,
``tests/test_review_surface_prompt_hardening.py``) failed locally and in the
pre-push test gate that way (PR #11423). The function-scoped fixture at the
end of this file points the variable at a private per-test file, so every
test has a writable step-output file of its own. A test that sets or deletes
the variable itself still wins.

Rate-limit breaker isolation
----------------------------
``scripts/gh_api_retry.py`` and ``scripts/gh_helpers.sh`` keep the GitHub
rate-limit circuit breaker in ``GH_RATE_LIMIT_BREAKER_FILE``, which defaults
to the shared ``/tmp/.gh_rate_limit_circuit_breaker``. A test that trips the
breaker without setting its own path leaves a future entry there, and every
later ``optional`` read in the same runner is then skipped. That is how
``test_acceptance_fetch_reads_the_newest_trusted_plan_comment`` failed in
shard 8/32 of nightly run 46795432538 (issue #10517). The function-scoped
fixture at the end of this file points the variable at a private per-test
file (issue #10510), so a breaker line never outlives its test.
"""

from __future__ import annotations

import os

import pytest

# Variables that re-point git at a repository other than the one implied by
# the process working directory. Mirrors the per-test scrub lists already in
# use across tests/ (see test_pr_merge_status_guard.py,
# test_orchestrate_poll_process.py, test_detect_editor_changes_lost.py).
REPO_PINNING_GIT_ENV_VARS = (
	"GIT_DIR",
	"GIT_WORK_TREE",
	"GIT_INDEX_FILE",
	"GIT_COMMON_DIR",
	"GIT_OBJECT_DIRECTORY",
	"GIT_ALTERNATE_OBJECT_DIRECTORIES",
)

# Self-repo staged-support runtime paths that implement.yml exports into
# $GITHUB_ENV. The workspace and commit helpers prefer these over their
# ledger-relative defaults, so an inherited value points a test's helper run
# at the live workflow's ledger (see the module docstring).
STAGED_SUPPORT_RUNTIME_ENV_VARS = (
	"STAGED_SUPPORT_LEDGER",
	"STAGED_SUPPORT_BASE_DIR",
	"STAGED_SUPPORT_EDITOR_HEAD_LEDGER",
	"IMPLEMENT_STAGED_SUPPORT_RUN_DIR",
)

# Signed job-token comments (scripts/comment_signature.py): a workflow job
# with AI_COMMENT_SIGNING_SECRET set routes `gh` through a shim that rewrites
# comment calls, so a test that fakes `gh` and sources gh_helpers.sh would
# see rewritten arguments. The shim dir itself is removed from PATH below.
COMMENT_SIGNING_ENV_VARS = (
	"AI_COMMENT_SIGNING_SECRET",
	"AI_COMMENT_JOB_TOKEN",
	"AI_COMMENT_SIG_REAL_GH",
	"AI_COMMENT_SIG_PY",
	"AI_COMMENT_SIG_SHIM_DIR",
)

# Runner variables whose value names the running step or run, so they differ
# between steps and between CI and a local run (see the module docstring).
RUNNER_STEP_ENV_VARS = (
	"GITHUB_ACTION",
	"GITHUB_RUN_NUMBER",
)

# Runner command files: a line appended there changes PATH or the environment
# of every later step of the CI job (see the module docstring, issue #11182).
RUNNER_COMMAND_FILE_ENV_VARS = (
	"GITHUB_PATH",
	"GITHUB_ENV",
)

# Every workflow-runtime variable the session fixture strips.
WORKFLOW_RUNTIME_ENV_VARS = REPO_PINNING_GIT_ENV_VARS + STAGED_SUPPORT_RUNTIME_ENV_VARS + COMMENT_SIGNING_ENV_VARS + RUNNER_STEP_ENV_VARS + RUNNER_COMMAND_FILE_ENV_VARS


@pytest.fixture(autouse=True, scope="session")
def _isolate_repo_pinning_git_environment():
	"""Strip workflow-runtime variables for the whole test session.

	Covers the repo-pinning git variables, the staged-support ledger
	paths, the runner's step id and command files, and the signed-comment shim (variables and its PATH entry). Runs once before the first test and restores the original values
	after the last one, so a caller that launched pytest with the variables
	set (the unattended workflows) gets its environment back unchanged.
	"""
	saved_values = {}
	for variable_name in WORKFLOW_RUNTIME_ENV_VARS:
		if variable_name in os.environ:
			saved_values[variable_name] = os.environ.pop(variable_name)
	path_entries = os.environ.get("PATH", "").split(os.pathsep)
	# Issue #11182: also drop a gh_call_counter dir an earlier CI step left on
	# PATH; _gh_call_counter_refront would move it back in front of a fake gh.
	kept_entries = [
		entry
		for entry in path_entries
		if "/ai_comment_sig_shim." not in entry and "/gh_call_counter." not in entry
	]
	if kept_entries != path_entries:
		saved_values["PATH"] = os.environ["PATH"]
		os.environ["PATH"] = os.pathsep.join(kept_entries)
	try:
		yield
	finally:
		for variable_name, variable_value in saved_values.items():
			os.environ[variable_name] = variable_value


# Rate-limit circuit breaker file read by scripts/gh_api_retry.py and
# scripts/gh_helpers.sh (default /tmp/.gh_rate_limit_circuit_breaker).
GH_RATE_LIMIT_BREAKER_ENV_VAR = "GH_RATE_LIMIT_BREAKER_FILE"


@pytest.fixture(autouse=True)
def _isolate_gh_rate_limit_breaker_file(monkeypatch, tmp_path_factory):
	"""Point GH_RATE_LIMIT_BREAKER_FILE at a per-test file (issues #10510, #10517).

	The file lives in its own numbered directory, so the test's tmp_path is
	untouched, and a breaker line one test writes never reaches a later test.
	A test that sets the variable itself overrides this value. An inherited
	caller value is replaced for the test and restored by monkeypatch after it.
	"""
	breaker_dir = tmp_path_factory.mktemp("gh_breaker")
	monkeypatch.setenv(GH_RATE_LIMIT_BREAKER_ENV_VAR, str(breaker_dir / ".gh_rate_limit_breaker"))


# Runner step-output file (see "Step output file" in the module docstring).
RUNNER_STEP_OUTPUT_ENV_VAR = "GITHUB_OUTPUT"


@pytest.fixture(autouse=True)
def _isolate_github_output_file(monkeypatch, tmp_path_factory):
	"""Point GITHUB_OUTPUT at a per-test file (PR #11423).

	The file lives in its own numbered directory, so the test's tmp_path is
	untouched and the runner's real step-output file is never written. A test
	that sets or deletes the variable itself overrides this value; monkeypatch
	restores any inherited caller value after the test.
	"""
	output_dir = tmp_path_factory.mktemp("github_output")
	output_file = output_dir / "github_output.txt"
	output_file.write_text("", encoding="utf-8")
	monkeypatch.setenv(RUNNER_STEP_OUTPUT_ENV_VAR, str(output_file))
