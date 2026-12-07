#!/usr/bin/env python3
"""tests/conftest.py pins GH_RATE_LIMIT_BREAKER_FILE per test (issue #10510).

Without the pin, a breaker line one test wrote to the shared
/tmp/.gh_rate_limit_circuit_breaker skipped optional gh calls in later tests.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BREAKER = "/tmp/.gh_rate_limit_circuit_breaker"


def _gh_api_retry():
	scripts = str(REPO_ROOT / "scripts")
	if scripts not in sys.path:
		sys.path.insert(0, scripts)
	import gh_api_retry
	return gh_api_retry


def _default_breaker_bytes():
	path = Path(DEFAULT_BREAKER)
	try:
		return path.read_bytes()
	except OSError:
		return None


def test_breaker_file_is_pinned_per_test(tmp_path_factory):
	value = os.environ["GH_RATE_LIMIT_BREAKER_FILE"]
	assert value and value != DEFAULT_BREAKER
	base = Path(tmp_path_factory.getbasetemp()).resolve()
	assert Path(value).resolve().is_relative_to(base)
	assert not Path(value).exists()


def test_tripping_the_breaker_writes_only_the_pinned_file():
	module = _gh_api_retry()
	pinned = Path(os.environ["GH_RATE_LIMIT_BREAKER_FILE"])
	before = _default_breaker_bytes()
	module.trip_breaker("core", 9999999999)
	assert pinned.read_text(encoding="utf-8") == "core 9999999999\n"
	assert module.breaker_active("core")
	assert _default_breaker_bytes() == before


def test_a_later_test_does_not_see_an_earlier_breaker_line():
	# Checks only this test's own breaker file: the autouse fixture gives it a
	# fresh one with no active line. Run in file order after the test above,
	# which trips the breaker, it also shows that line does not carry over.
	assert not _gh_api_retry().breaker_active("core")
