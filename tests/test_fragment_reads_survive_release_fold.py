"""Tests must keep passing after the release fold deletes agents.d/ and changelog.d/ fragments.

At release, ``scripts/assemble_agents.py assemble`` and
``scripts/assemble_changelog.py assemble`` fold every pending fragment into
``agents.md`` / ``CHANGELOG.md`` and delete the fragment files. A test that
opens a real fragment by name then fails with FileNotFoundError on ``stable``
and on ``main`` after the forward-merge (v1.47.8: stable CI red on eight such
tests). Such a test must read through ``tests/agents_doc.py``
(``fragment_or_agents_text`` / ``changelog_fragment_or_text``), which falls back
to the folded file once the fragment is gone.

This guard is static: it flags a test file that names a fragment which exists in
the repo today but never mentions either fallback helper. Synthetic fragment
names that only live in a temporary repo are not flagged, because no such file
exists here.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = REPO_ROOT / "tests"
FALLBACK_HELPERS = ("fragment_or_agents_text", "changelog_fragment_or_text")
_FRAGMENT_REF = re.compile(
	r"""(?P<dir>agents\.d|changelog\.d)(?:/|["']\s*/\s*["'])(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*\.md)"""
)


def _existing_fragment_refs(text: str) -> set[str]:
	refs = set()
	for match in _FRAGMENT_REF.finditer(text):
		name = match.group("name")
		if name.lower() == "readme.md":
			continue
		rel = f"{match.group('dir')}/{name}"
		if (REPO_ROOT / rel).is_file():
			refs.add(rel)
	return refs


def _offenders() -> dict[str, list[str]]:
	offenders = {}
	for path in sorted(TESTS_DIR.rglob("*.py")):
		if path.name == Path(__file__).name:
			continue
		text = path.read_text(encoding="utf-8", errors="replace")
		refs = _existing_fragment_refs(text)
		if refs and not any(helper in text for helper in FALLBACK_HELPERS):
			offenders[str(path.relative_to(REPO_ROOT))] = sorted(refs)
	return offenders


def test_fragment_reads_use_fold_safe_helper():
	offenders = _offenders()
	assert not offenders, (
		"These tests read agents.d/ or changelog.d/ fragments that the release fold deletes. "
		"Read them through tests/agents_doc.py fragment_or_agents_text / changelog_fragment_or_text "
		f"(documents_section for section markers): {offenders}"
	)


def test_pattern_matches_both_reference_shapes(tmp_path):
	shapes = [
		'REPO_ROOT / "agents.d" / "10385-pr-head-desync.md"',
		'ROOT / "changelog.d/10385-pr-head-desync.md"',
	]
	found = {m.group("dir") + "/" + m.group("name") for shape in shapes for m in _FRAGMENT_REF.finditer(shape)}
	assert found == {"agents.d/10385-pr-head-desync.md", "changelog.d/10385-pr-head-desync.md"}
