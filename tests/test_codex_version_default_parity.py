#!/usr/bin/env python3
"""Keep every workflow ``CODEX_VERSION`` default equal to the isolated image's.

BUG-003 of the 2027-01-02 workflow log analysis: two workflow env entries
(``workflow-log-analysis.yml`` ``collect-logs`` and the ``Run plan audit``
step in ``orchestrate_poll.yml``) still defaulted ``CODEX_VERSION`` to
``v0.114.0`` while every other workflow and the ``ARG CODEX_VERSION=``
default in ``scripts/codex_isolated_exec.sh`` used ``v0.171.0``. This test
reads every ``vars.CODEX_VERSION || '<ver>'`` fallback in
``.github/workflows/*.yml`` (env entries, ``CLARIFY_CODEX_VERSION``,
``codex_version:`` inputs and ``key: codex-...`` cache keys) and fails with
the file and line of each default that differs from the image's ARG.

Refs #12927
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = ROOT / ".github" / "workflows"
ISOLATED_EXEC = ROOT / "scripts" / "codex_isolated_exec.sh"

_ARG_RE = re.compile(r"^ARG CODEX_VERSION=(\S+)\s*$", re.MULTILINE)
_DEFAULT_RE = re.compile(r"""vars\.CODEX_VERSION\s*\|\|\s*['"]([^'"]*)['"]""")


def _dockerfile_codex_default() -> str:
	matches = _ARG_RE.findall(ISOLATED_EXEC.read_text(encoding="utf-8"))
	assert len(matches) == 1, (
		f"expected exactly one 'ARG CODEX_VERSION=' in {ISOLATED_EXEC.relative_to(ROOT)}, "
		f"found {len(matches)}: {matches!r}"
	)
	return matches[0]


def _workflow_default_entries() -> list[tuple[str, int, str, str]]:
	entries: list[tuple[str, int, str, str]] = []
	for path in sorted(WORKFLOWS_DIR.glob("*.yml")):
		rel = path.relative_to(ROOT).as_posix()
		for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
			for match in _DEFAULT_RE.finditer(line):
				entries.append((rel, lineno, match.group(1), line))
	return entries


def _workflow_defaults() -> list[tuple[str, int, str]]:
	return [(rel, lineno, value) for rel, lineno, value, _line in _workflow_default_entries()]


def test_workflow_codex_version_defaults_match_isolated_image() -> None:
	expected = _dockerfile_codex_default()
	mismatches = [
		f"{rel}:{lineno}: {value!r} != {expected!r}"
		for rel, lineno, value in _workflow_defaults()
		if value != expected
	]
	assert not mismatches, (
		"workflow CODEX_VERSION defaults differ from 'ARG CODEX_VERSION=' in "
		"scripts/codex_isolated_exec.sh:\n" + "\n".join(mismatches)
	)


def test_workflow_codex_version_defaults_are_found() -> None:
	entries = _workflow_default_entries()
	assert entries, "no 'vars.CODEX_VERSION || ...' defaults found in .github/workflows/*.yml"
	shapes = {
		"codex_version:": re.compile(r"^\s*codex_version:"),
		"CLARIFY_CODEX_VERSION:": re.compile(r"^\s*CLARIFY_CODEX_VERSION:"),
		"key: codex-": re.compile(r"^\s*key:\s*codex-"),
		"CODEX_VERSION:": re.compile(r"^\s*CODEX_VERSION:"),
	}
	missing = [
		name
		for name, pattern in shapes.items()
		if not any(pattern.search(line) for _rel, _lineno, _value, line in entries)
	]
	assert not missing, f"parser matched no default of these shapes: {missing!r}"
