"""Regression test: one test's rate-limit breaker window must not reach another.

Background
----------
``scripts/gh_api_retry.py`` and ``scripts/gh_helpers.sh`` share one breaker
file, ``GH_RATE_LIMIT_BREAKER_FILE``, default
``/tmp/.gh_rate_limit_circuit_breaker``. While it holds a future reset for a
bucket, optional API calls are skipped. A test that simulated a rate limit
without its own breaker file left that window open for the rest of the CI
job, and ``tests/test_review_prepush_test_gate.py::
test_acceptance_fetch_reads_the_newest_trusted_plan_comment`` then failed
with ``assert 'none' == 'valid'`` (CI runs 46626326329 and 46788698933).

``tests/conftest.py`` now gives every test its own breaker file. These tests
pin that: the variable is set to a per-test path, a window opened through
the default lookup lands in that file only, and the acceptance fetch that
failed in CI passes while an inherited breaker file holds an open window.
The last test stands in for the machine-wide default with a temporary file
named through the inherited variable; writing to the real default file would
be unsafe on shared runners, so the ``DEFAULT_BREAKER_FILE`` fallback itself
is not exercised here.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from conftest import GH_RATE_LIMIT_BREAKER_ENV_VAR

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import gh_api_retry  # noqa: E402 - sibling path must be set first

BREAKER_PROBE_TEST = (
	"tests/test_review_prepush_test_gate.py::test_acceptance_fetch_reads_the_newest_trusted_plan_comment"
)
_breaker_paths_seen: list[str] = []


def _isolated_breaker_path() -> Path:
	return Path(os.environ[GH_RATE_LIMIT_BREAKER_ENV_VAR])


def test_breaker_file_is_a_per_test_path_and_not_the_machine_default() -> None:
	breaker_path = _isolated_breaker_path()
	assert str(breaker_path) != gh_api_retry.DEFAULT_BREAKER_FILE
	assert breaker_path.parent.is_dir()
	assert not breaker_path.exists()
	_breaker_paths_seen.append(str(breaker_path))


def test_each_test_gets_its_own_breaker_file() -> None:
	breaker_path = _isolated_breaker_path()
	assert str(breaker_path) not in _breaker_paths_seen
	assert not breaker_path.exists()


def test_a_tripped_breaker_lands_in_the_isolated_file_only() -> None:
	default_path = Path(gh_api_retry.DEFAULT_BREAKER_FILE)
	default_before = default_path.read_bytes() if default_path.is_file() else None
	gh_api_retry.trip_breaker("core", int(time.time()) + 600)
	assert gh_api_retry.breaker_active("core") is True
	assert _isolated_breaker_path().read_text(encoding="utf-8").startswith("core ")
	default_after = default_path.read_bytes() if default_path.is_file() else None
	assert default_after == default_before


def test_acceptance_fetch_passes_while_the_inherited_breaker_window_is_open(tmp_path: Path) -> None:
	# A nested pytest run inherits GH_RATE_LIMIT_BREAKER_FILE pointing at a
	# file that holds an open window. This temporary file stands in for the
	# shared machine-wide default (which is not touched, to keep shared runners
	# safe): without the conftest fixture the nested test reads the window and
	# fails exactly like the CI incident.
	open_window_file = tmp_path / "inherited_breaker"
	open_window_file.write_text(f"core {int(time.time()) + 600}\n", encoding="utf-8")
	nested_env = dict(os.environ)
	# The nested session's conftest must replace this value for its tests.
	nested_env[GH_RATE_LIMIT_BREAKER_ENV_VAR] = str(open_window_file)
	nested_env["PYTHONDONTWRITEBYTECODE"] = "1"
	nested_run = subprocess.run(
		[sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", BREAKER_PROBE_TEST],
		cwd=REPO_ROOT,
		env=nested_env,
		capture_output=True,
		text=True,
		timeout=300,
		check=False,
	)
	assert nested_run.returncode == 0, nested_run.stdout[-2000:] + nested_run.stderr[-2000:]
	assert "1 passed" in nested_run.stdout
	# The nested run restored nothing into the caller's file.
	assert open_window_file.read_text(encoding="utf-8").startswith("core ")
