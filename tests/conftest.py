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

Rate-limit breaker file isolation
---------------------------------
``scripts/gh_api_retry.py`` and ``scripts/gh_helpers.sh`` keep the GitHub
rate-limit circuit breaker in one file, ``GH_RATE_LIMIT_BREAKER_FILE``, which
defaults to ``/tmp/.gh_rate_limit_circuit_breaker`` for the whole machine.
While that file holds a future reset for a bucket, every *optional* API call
is skipped. A test that simulates a rate limit without naming its own
breaker file therefore switches off the optional calls of every later test
in the same CI job, until the simulated reset passes.

That is how ``tests/test_review_prepush_test_gate.py::
test_acceptance_fetch_reads_the_newest_trusted_plan_comment`` failed with
``assert 'none' == 'valid'`` in CI run 46626326329 (``tests-system-python
(5)``, 2026-12-01) and again in run 46788698933 (``tests-system-python (8)``,
2026-12-02) while passing 18 of 18 times alone: its plan fetch goes through
``gh_api_retry.call(..., optional=True)``, and with a breaker window open the
fetch is skipped and the step writes ``state: none``. Writing
``core <future epoch>`` to the breaker file reproduces the failure exactly.
The first failure left project #10290's final PR (#10295) red with nothing
re-running it (issue #10501).

The fixture below gives every test its own breaker file, so a window one
test opens cannot reach another. A test that sets the variable itself, in
``os.environ`` or in the environment it builds for a subprocess, keeps its
own value.
"""

from __future__ import annotations

import itertools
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

# The rate-limit circuit breaker file (scripts/gh_api_retry.py,
# scripts/gh_helpers.sh). Unset, both fall back to one machine-wide file.
GH_RATE_LIMIT_BREAKER_ENV_VAR = "GH_RATE_LIMIT_BREAKER_FILE"
_gh_rate_limit_breaker_sequence = itertools.count(1)

# Every workflow-runtime variable the session fixture strips.
WORKFLOW_RUNTIME_ENV_VARS = REPO_PINNING_GIT_ENV_VARS + STAGED_SUPPORT_RUNTIME_ENV_VARS + COMMENT_SIGNING_ENV_VARS


@pytest.fixture(autouse=True, scope="session")
def _isolate_repo_pinning_git_environment():
	"""Strip workflow-runtime variables for the whole test session.

	Covers the repo-pinning git variables, the staged-support ledger
	paths and the signed-comment shim (variables and its PATH entry). Runs once before the first test and restores the original values
	after the last one, so a caller that launched pytest with the variables
	set (the unattended workflows) gets its environment back unchanged.
	"""
	saved_values = {}
	for variable_name in WORKFLOW_RUNTIME_ENV_VARS:
		if variable_name in os.environ:
			saved_values[variable_name] = os.environ.pop(variable_name)
	path_entries = os.environ.get("PATH", "").split(os.pathsep)
	kept_entries = [entry for entry in path_entries if "/ai_comment_sig_shim." not in entry]
	if kept_entries != path_entries:
		saved_values["PATH"] = os.environ["PATH"]
		os.environ["PATH"] = os.pathsep.join(kept_entries)
	try:
		yield
	finally:
		for variable_name, variable_value in saved_values.items():
			os.environ[variable_name] = variable_value


@pytest.fixture(scope="session")
def _gh_rate_limit_breaker_directory(tmp_path_factory):
	"""One directory per session that holds the per-test breaker files."""
	return tmp_path_factory.mktemp("gh_rate_limit_breaker")


@pytest.fixture(autouse=True)
def _isolate_gh_rate_limit_breaker_file(_gh_rate_limit_breaker_directory):
	"""Point the rate-limit breaker at a file only this test uses.

	The file is not created here: a path that does not exist reads as "no
	breaker window". The previous value is restored after the test, so a
	caller that launched pytest with the variable set gets it back.
	"""
	breaker_previous_value = os.environ.get(GH_RATE_LIMIT_BREAKER_ENV_VAR)
	breaker_file_for_test = _gh_rate_limit_breaker_directory / f"breaker_{next(_gh_rate_limit_breaker_sequence)}"
	os.environ[GH_RATE_LIMIT_BREAKER_ENV_VAR] = str(breaker_file_for_test)
	try:
		yield
	finally:
		if breaker_previous_value is None:
			os.environ.pop(GH_RATE_LIMIT_BREAKER_ENV_VAR, None)
		else:
			os.environ[GH_RATE_LIMIT_BREAKER_ENV_VAR] = breaker_previous_value
