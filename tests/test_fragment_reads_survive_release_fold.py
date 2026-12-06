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
the repo today but never calls the fallback helper for that fragment's kind
(``fragment_or_agents_text`` for agents.d/, ``changelog_fragment_or_text`` for
changelog.d/; the agents helper falls back to agents.md, not CHANGELOG.md).
Synthetic fragment names that only live in a temporary repo are not flagged,
because no such file exists here, and neither is a reference rooted directly
at a ``tmp``-named path (``tmp_path / "agents.d" / ...``). A synthetic name that
collides with a real fragment under any other root is still flagged; rename it.
Names held in a variable cannot be resolved statically and are not checked.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = REPO_ROOT / "tests"
FALLBACK_HELPERS = ("fragment_or_agents_text", "changelog_fragment_or_text")
# Each fragment directory needs the helper that falls back to its own folded file.
_HELPER_FOR_DIR = {"agents.d": "fragment_or_agents_text", "changelog.d": "changelog_fragment_or_text"}
# Separators: "agents.d/x.md", "agents.d" / "x.md", Path("agents.d") / "x.md",
# joinpath("agents.d", "x.md") and os.path.join(..., "agents.d", "x.md").
_FRAGMENT_REF = re.compile(
	r"""(?P<dir>agents\.d|changelog\.d)(?:/|["']\s*\)?\s*[/,]\s*["'])(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*\.md)"""
)
# A reference rooted directly at a tmp-named path never reads the checkout.
_TMP_ROOT = re.compile(r"""\b\w*tmp\w*\s*(?:/|,|\.joinpath\()\s*["']?$""", re.IGNORECASE)


def _existing_fragment_refs(text: str) -> set[str]:
	refs = set()
	for match in _FRAGMENT_REF.finditer(text):
		name = match.group("name")
		if name.lower() == "readme.md":
			continue
		line_prefix = text[text.rfind("\n", 0, match.start()) + 1 : match.start()]
		if _TMP_ROOT.search(line_prefix):
			continue
		rel = f"{match.group('dir')}/{name}"
		if (REPO_ROOT / rel).is_file():
			refs.add(rel)
	return refs


def _offenders() -> dict[str, list[str]]:
	offenders = {}
	for path in sorted(TESTS_DIR.rglob("*.py")):
		if path.resolve() == Path(__file__).resolve():
			continue
		text = path.read_text(encoding="utf-8", errors="replace")
		# Per reference, not per file: a helper only covers its own fragment kind,
		# and it must be called (an import or a comment does not count).
		missing = [ref for ref in _existing_fragment_refs(text) if f"{_HELPER_FOR_DIR[ref.split('/', 1)[0]]}(" not in text]
		if missing:
			offenders[str(path.relative_to(REPO_ROOT))] = sorted(missing)
	return offenders


def test_fragment_reads_use_fold_safe_helper():
	offenders = _offenders()
	assert not offenders, (
		"These tests read agents.d/ or changelog.d/ fragments that the release fold deletes. "
		"Read them through tests/agents_doc.py fragment_or_agents_text / changelog_fragment_or_text "
		f"(documents_section for section markers): {offenders}"
	)


def test_pattern_matches_both_reference_shapes():
	shapes = [
		'REPO_ROOT / "agents.d" / "10385-pr-head-desync.md"',
		'ROOT / "changelog.d/10385-pr-head-desync.md"',
		'REPO_ROOT.joinpath("agents.d", "10386-a.md")',
		'Path("changelog.d") / "10386-a.md"',
	]
	found = {m.group("dir") + "/" + m.group("name") for shape in shapes for m in _FRAGMENT_REF.finditer(shape)}
	assert found == {
		"agents.d/10385-pr-head-desync.md",
		"changelog.d/10385-pr-head-desync.md",
		"agents.d/10386-a.md",
		"changelog.d/10386-a.md",
	}


def test_offenders_end_to_end(tmp_path, monkeypatch):
	(tmp_path / "agents.d").mkdir()
	(tmp_path / "agents.d" / "1-x.md").write_text("x", encoding="utf-8")
	(tmp_path / "changelog.d").mkdir()
	(tmp_path / "changelog.d" / "1-x.md").write_text("x", encoding="utf-8")
	tests_dir = tmp_path / "tests"
	tests_dir.mkdir()
	(tests_dir / "test_direct.py").write_text('(ROOT / "agents.d" / "1-x.md").read_text()\n', encoding="utf-8")
	(tests_dir / "test_safe.py").write_text('fragment_or_agents_text(ROOT / "agents.d" / "1-x.md")\n', encoding="utf-8")
	(tests_dir / "test_wrong_helper.py").write_text(
		'fragment_or_agents_text(ROOT / "agents.d/1-x.md")\nfragment_or_agents_text(ROOT / "changelog.d/1-x.md")\n',
		encoding="utf-8",
	)
	(tests_dir / "test_tmp_fixture.py").write_text('(tmp_path / "agents.d" / "1-x.md").write_text("y")\n', encoding="utf-8")
	monkeypatch.setattr(sys.modules[__name__], "REPO_ROOT", tmp_path)
	monkeypatch.setattr(sys.modules[__name__], "TESTS_DIR", tests_dir)
	assert _offenders() == {
		"tests/test_direct.py": ["agents.d/1-x.md"],
		"tests/test_wrong_helper.py": ["changelog.d/1-x.md"],
	}
