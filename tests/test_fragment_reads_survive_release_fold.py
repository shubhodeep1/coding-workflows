"""Tests must keep passing after the release fold deletes agents.d/ and changelog.d/ fragments.

At release, ``scripts/assemble_agents.py assemble`` and
``scripts/assemble_changelog.py assemble`` fold every pending fragment into
``agents.md`` / ``CHANGELOG.md`` and delete the fragment files. A test that
opens a real fragment by name then fails with FileNotFoundError on ``stable``
and on ``main`` after the forward-merge (v1.47.8: stable CI red on eight such
tests). Such a test must read through ``tests/agents_doc.py``
(``fragment_or_agents_text`` / ``changelog_fragment_or_text``), which falls back
to the folded file once the fragment is gone.

This guard is static and checks each reference on its own: every mention of a
fragment that exists in the repo today must sit inside the argument of a call to
the fallback helper for that fragment's kind (``fragment_or_agents_text`` for
agents.d/, ``changelog_fragment_or_text`` for changelog.d/; the agents helper
falls back to agents.md, not CHANGELOG.md), or inside the value assigned to a
name that is passed to that helper (``AGENTS_FRAGMENT = ROOT / "agents.d" / ...``
plus ``fragment_or_agents_text(AGENTS_FRAGMENT)``). Calls are found with ``ast``,
so a comment, a docstring, an import, or a helper call on another fragment in
the same file covers nothing. A name passed to the helper is trusted for all its
uses; a second, direct read of that same name is not detected.
Synthetic fragment names that only live in a temporary repo are not flagged,
because no such file exists here, and neither is a reference rooted directly
at a ``tmp``-named path (``tmp_path / "agents.d" / ...``,
``tmp_path.joinpath("agents.d", ...)``, ``os.path.join(tmp, "agents.d", ...)``)
written on one line with the fragment directory. A synthetic name that collides
with a real fragment under any other root, or a tmp-rooted expression wrapped
across lines, is still flagged; rename it or keep it on one line.
Names held in a variable cannot be resolved statically and are not checked.
A test file that does not parse counts as reading every fragment it names.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = REPO_ROOT / "tests"
# Each fragment directory needs the helper that falls back to its own folded file.
_HELPER_FOR_DIR = {"agents.d": "fragment_or_agents_text", "changelog.d": "changelog_fragment_or_text"}
# Separators: "agents.d/x.md", "agents.d" / "x.md", Path("agents.d") / "x.md",
# joinpath("agents.d", "x.md") and os.path.join(..., "agents.d", "x.md").
_FRAGMENT_REF = re.compile(
	r"""(?P<dir>agents\.d|changelog\.d)(?:/|["']\s*\)?\s*[/,]\s*["'])(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*\.md)"""
)
# A reference rooted directly at a tmp-named path never reads the checkout.
# The comma form counts only as the first argument of a join call, so a plain
# call such as copy_fixture(tmp_path, "agents.d/<real>.md") is still checked.
_TMP_ROOT = re.compile(
	r"""(?:\b\w*tmp\w*\s*(?:/|\.joinpath\()|\b(?:join|joinpath|Path)\(\s*\w*tmp\w*\s*,)\s*["']?$""", re.IGNORECASE
)


def _existing_fragment_refs(text: str) -> set[str]:
	return {rel for rel, _pos in _existing_fragment_ref_positions(text)}


def _existing_fragment_ref_positions(text: str) -> list[tuple[str, tuple[int, int]]]:
	"""Each reference to a real fragment, with its (line, UTF-8 column) position as ``ast`` counts it."""
	refs = []
	for match in _FRAGMENT_REF.finditer(text):
		name = match.group("name")
		if name.lower() == "readme.md":
			continue
		line_prefix = text[text.rfind("\n", 0, match.start()) + 1 : match.start()]
		if _TMP_ROOT.search(line_prefix):
			continue
		rel = f"{match.group('dir')}/{name}"
		if (REPO_ROOT / rel).is_file():
			refs.append((rel, (text.count("\n", 0, match.start()) + 1, len(line_prefix.encode("utf-8")))))
	return refs


def _call_name(call: ast.Call) -> str:
	if isinstance(call.func, ast.Name):
		return call.func.id
	if isinstance(call.func, ast.Attribute):
		return call.func.attr
	return ""


def _helper_read_spans(text: str) -> dict[str, list[tuple[tuple[int, int], tuple[int, int]]]]:
	"""Per helper, the source spans its fragment_path argument covers: inline or through a name assigned to it."""
	try:
		tree = ast.parse(text)
	except SyntaxError:
		return {}
	spans: dict[str, list[tuple[tuple[int, int], tuple[int, int]]]] = {}

	def _add(helper: str, node: ast.AST) -> None:
		spans.setdefault(helper, []).append(((node.lineno, node.col_offset), (node.end_lineno, node.end_col_offset)))

	passed_names = set()
	for node in ast.walk(tree):
		if not isinstance(node, ast.Call) or _call_name(node) not in _HELPER_FOR_DIR.values():
			continue
		args = node.args[:1] or [kw.value for kw in node.keywords if kw.arg == "fragment_path"]
		for arg in args:
			_add(_call_name(node), arg)
			if isinstance(arg, ast.Name):
				passed_names.add((_call_name(node), arg.id))
	for node in ast.walk(tree):
		if isinstance(node, ast.Assign):
			targets, value = node.targets, node.value
		elif isinstance(node, ast.AnnAssign) and node.value is not None:
			targets, value = [node.target], node.value
		else:
			continue
		for target in targets:
			for helper, name in passed_names:
				if isinstance(target, ast.Name) and target.id == name:
					_add(helper, value)
	return spans


def _offenders() -> dict[str, list[str]]:
	offenders = {}
	for path in sorted(TESTS_DIR.rglob("*.py")):
		if path.resolve() == Path(__file__).resolve():
			continue
		text = path.read_text(encoding="utf-8", errors="replace")
		# Per reference, not per file: each reference must sit in the argument of a
		# real call to its own kind's helper (an import or a comment does not count).
		spans = _helper_read_spans(text)
		missing = {
			rel
			for rel, pos in _existing_fragment_ref_positions(text)
			if not any(start <= pos < end for start, end in spans.get(_HELPER_FOR_DIR[rel.split("/", 1)[0]], ()))
		}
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
	(tests_dir / "test_mixed.py").write_text(
		'(ROOT / "agents.d" / "1-x.md").read_text()\nfragment_or_agents_text(ROOT / "agents.d" / "1-x.md")\n',
		encoding="utf-8",
	)
	(tests_dir / "test_comment.py").write_text(
		'# fragment_or_agents_text(\n(ROOT / "changelog.d/1-x.md").read_text()  # changelog_fragment_or_text(\n',
		encoding="utf-8",
	)
	(tests_dir / "test_constant.py").write_text(
		'FRAG = ROOT / "agents.d" / "1-x.md"\nCL = ROOT / "changelog.d" / "1-x.md"\n'
		"fragment_or_agents_text(FRAG)\nchangelog_fragment_or_text(\n\tfragment_path=CL,\n)\n",
		encoding="utf-8",
	)
	(tests_dir / "test_multiline_call.py").write_text(
		'fragment_or_agents_text(\n\tROOT\n\t/ "agents.d"\n\t/ "1-x.md"\n)\n',
		encoding="utf-8",
	)
	(tests_dir / "test_tmp_arg.py").write_text('copy_fixture(tmp_path, "agents.d/1-x.md")\n', encoding="utf-8")
	monkeypatch.setattr(sys.modules[__name__], "REPO_ROOT", tmp_path)
	monkeypatch.setattr(sys.modules[__name__], "TESTS_DIR", tests_dir)
	assert _offenders() == {
		"tests/test_comment.py": ["changelog.d/1-x.md"],
		"tests/test_direct.py": ["agents.d/1-x.md"],
		"tests/test_mixed.py": ["agents.d/1-x.md"],
		"tests/test_tmp_arg.py": ["agents.d/1-x.md"],
		"tests/test_wrong_helper.py": ["changelog.d/1-x.md"],
	}
