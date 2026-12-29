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
the same file covers nothing; a bare mention of a real fragment in a comment, a
docstring or a message is itself a reference and is flagged, so name a synthetic
or folded fragment there instead. Every name inside the helper argument is
followed (``REPO_ROOT / FRAGMENT``, ``Path(FRAGMENT)``, ``self.FRAGMENT``), but
only to the assignment that Python would resolve it to: the enclosing function
that binds it, else module level (``self.X`` / ``cls.X`` go to the enclosing
class), so a same-named local in another test is not covered. A parameter or a
for/with/walrus target stops the lookup from falling through to an outer scope
(an ordinary assignment to that name in the same scope is still followed), a
comprehension target binds only inside its comprehension, an attribute is
followed only on a ``self`` / ``cls`` receiver, and ``PATHS["a"]`` /
``PATHS[-1]`` covers only the literal entry under that constant key; a chained
``ROWS[0][0]`` is resolved one level at a time, and a level that cannot be resolved
covers nothing. A name passed to
the helper is trusted for all its uses in that scope; a second, direct read of
that same name is not detected.
Synthetic fragment names that only live in a temporary repo are not flagged,
because no such file exists here, and neither is a reference rooted directly
at a ``tmp``-named path (``tmp_path / "agents.d" / ...``,
``tmp_path.joinpath("agents.d", ...)``, ``os.path.join(tmp, "agents.d", ...)``)
written on one line with the fragment directory. A synthetic name that collides
with a real fragment under any other root, or a tmp-rooted expression wrapped
across lines, is still flagged; rename it or keep it on one line.
A mention that ends a sentence (a fragment path followed by a period and then
whitespace or the end of the text) counts as a reference too.
Names held in a variable cannot be resolved statically and are not checked.
A test file that does not parse counts as reading every fragment it names.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = REPO_ROOT / "tests"
# Each fragment directory needs the helper that falls back to its own folded file.
_HELPER_FOR_DIR = {"agents.d": "fragment_or_agents_text", "changelog.d": "changelog_fragment_or_text"}
# Separators: "agents.d/x.md", "agents.d" / "x.md", Path("agents.d") / "x.md",
# joinpath("agents.d", "x.md"), os.path.join(..., "agents.d", "x.md") and the
# chained (ROOT / "agents.d").joinpath("x.md") / Path("agents.d").joinpath("x.md").
_FRAGMENT_REF = re.compile(
	r"""(?P<dir>agents\.d|changelog\.d)(?:/|["']\s*\)?\s*[/,]\s*["']|["']\s*\)\s*\.\s*joinpath\(\s*["'])"""
	# The lookaheads keep "x.md.bak" / "x.mdx" / "x.md.." from matching as the fragment "x.md";
	# a period that ends a sentence ("x.md." before whitespace or the end of the text) is accepted.
	r"""(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*\.md)(?![A-Za-z0-9_-])(?!\.(?!\s|\Z))"""
)
# A reference rooted directly at a tmp-named path never reads the checkout.
# The comma form counts only as the first argument of a join call, so a plain
# call such as copy_fixture(tmp_path, "agents.d/<real>.md") is still checked.
_TMP_ROOT = re.compile(
	r"""(?:\b\w*tmp\w*\s*(?:/|\.joinpath\()|\b(?:join|joinpath|Path)\(\s*\w*tmp\w*\s*,)\s*["']?$""", re.IGNORECASE
)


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


# Nodes that open a new name scope; a class body is skipped when a nested function resolves a bare name.
_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
# Comprehensions keep their targets local (Python 3), but a walrus inside one binds in the enclosing scope.
_COMPREHENSION_SCOPES = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
# Receivers whose attributes resolve to the enclosing class (self.X / cls.X); any other receiver is unknown.
_CLASS_RECEIVERS = ("self", "cls")


def _subscript_entries(value: ast.AST, key: ast.AST) -> list[ast.AST]:
	"""The entries of a literal container that a constant subscript selects; none when that cannot be told."""
	# ast keeps a negative literal index such as FRAGS[-1] as UnaryOp(USub, Constant(1)).
	if (
		isinstance(key, ast.UnaryOp)
		and isinstance(key.op, ast.USub)
		and isinstance(key.operand, ast.Constant)
		and type(key.operand.value) is int
	):
		key = ast.Constant(-key.operand.value)
	if not isinstance(key, ast.Constant):
		return []
	if isinstance(value, ast.Dict):
		return [entry for k, entry in zip(value.keys, value.values) if isinstance(k, ast.Constant) and k.value == key.value]
	if isinstance(value, (ast.List, ast.Tuple)) and type(key.value) is int and not any(isinstance(e, ast.Starred) for e in value.elts):
		if -len(value.elts) <= key.value < len(value.elts):
			return [value.elts[key.value]]
	return []


def _helper_read_spans(text: str) -> dict[str, list[tuple[tuple[int, int], tuple[int, int]]]]:
	"""Per helper, the source spans its fragment_path argument covers: inline or through a name assigned to it."""
	try:
		tree = ast.parse(text)
	except SyntaxError:
		return {}
	spans: dict[str, list[tuple[tuple[int, int], tuple[int, int]]]] = {}

	def _add(helper: str, node: ast.AST) -> None:
		spans.setdefault(helper, []).append(((node.lineno, node.col_offset), (node.end_lineno, node.end_col_offset)))

	parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}

	def _scope_chain(node: ast.AST) -> list[ast.AST]:
		"""Enclosing scope nodes, innermost first, ending with the module."""
		chain = []
		cur = parents.get(node)
		while cur is not None:
			if isinstance(cur, _SCOPE_NODES + _COMPREHENSION_SCOPES):
				chain.append(cur)
			cur = parents.get(cur)
		return chain + [tree]

	# (scope node, name) -> assigned values. A Name target binds in its own scope; an
	# attribute target (self.X = ...) binds X on the enclosing class, like a class-body X.
	bindings: dict[tuple[ast.AST, str], list[ast.AST]] = {}
	for node in ast.walk(tree):
		# Parameters and for/with/walrus/comprehension targets bind a name with no tracked value, so
		# the lookup stops in that scope instead of falling through to a same-named outer assignment.
		if isinstance(node, ast.arg) or (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)):
			target_chain = _scope_chain(node)
			if isinstance(parents.get(node), ast.NamedExpr):
				target_chain = [scope for scope in target_chain if not isinstance(scope, _COMPREHENSION_SCOPES)]
			bindings.setdefault((target_chain[0], node.arg if isinstance(node, ast.arg) else node.id), [])
			continue
		if isinstance(node, ast.Assign):
			targets, value = node.targets, node.value
		elif isinstance(node, ast.AnnAssign) and node.value is not None:
			targets, value = [node.target], node.value
		else:
			continue
		chain = _scope_chain(node)
		for target in targets:
			if isinstance(target, ast.Name):
				bindings.setdefault((chain[0], target.id), []).append(value)
			elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id in _CLASS_RECEIVERS:
				owner = next((scope for scope in chain if isinstance(scope, ast.ClassDef)), None)
				if owner is not None:
					bindings.setdefault((owner, target.attr), []).append(value)

	for node in ast.walk(tree):
		if not isinstance(node, ast.Call) or _call_name(node) not in _HELPER_FOR_DIR.values():
			continue
		helper = _call_name(node)
		chain = _scope_chain(node)
		# Python resolves a bare name in the innermost scope, then enclosing functions, then
		# the module; an enclosing class body is visible only when it is the innermost scope.
		name_scopes = chain[:1] + [scope for scope in chain[1:] if not isinstance(scope, ast.ClassDef)]
		owner = next((scope for scope in chain if isinstance(scope, ast.ClassDef)), None)
		args = node.args[:1] or [kw.value for kw in node.keywords if kw.arg == "fragment_path"]
		for arg in args:
			_add(helper, arg)
			for sub in ast.walk(arg):
				if isinstance(sub, ast.Name):
					scope = next((scope for scope in name_scopes if (scope, sub.id) in bindings), None)
					values = bindings.get((scope, sub.id), []) if scope is not None else []
				elif (
					isinstance(sub, ast.Attribute)
					and owner is not None
					and isinstance(sub.value, ast.Name)
					and sub.value.id in _CLASS_RECEIVERS
				):
					values = bindings.get((owner, sub.attr), [])
				else:
					continue
				# PATHS["a"] covers only the entry it selects, never the sibling entries of the literal.
				# A chained ROWS[0][0] is resolved one level at a time; a level that cannot be
				# resolved selects nothing, so from there on the chain covers nothing.
				subscript_cur = sub
				container = parents.get(subscript_cur)
				while isinstance(container, ast.Subscript) and container.value is subscript_cur:
					values = [entry for value in values for entry in _subscript_entries(value, container.slice)]
					subscript_cur = container
					container = parents.get(subscript_cur)
				for value in values:
					_add(helper, value)
	return spans


def _offenders() -> dict[str, list[str]]:
	offenders = {}
	for path in sorted(TESTS_DIR.rglob("*.py")):
		if path.resolve() == Path(__file__).resolve():
			continue
		text = path.read_text(encoding="utf-8", errors="replace")
		refs = _existing_fragment_ref_positions(text)
		if not refs:
			continue
		# Per reference, not per file: each reference must sit in the argument of a
		# real call to its own kind's helper (an import or a comment does not count).
		spans = _helper_read_spans(text)
		missing = {
			rel
			for rel, pos in refs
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
		"(documents_section for section markers). A bare mention of a real fragment in a comment, "
		f"docstring or message counts as a reference too: {offenders}"
	)


def test_pattern_matches_both_reference_shapes():
	shapes = [
		'REPO_ROOT / "agents.d" / "10385-pr-head-desync.md"',
		'ROOT / "changelog.d/10385-pr-head-desync.md"',
		'REPO_ROOT.joinpath("agents.d", "10386-a.md")',
		'Path("changelog.d") / "10386-a.md"',
		'(REPO_ROOT / "agents.d").joinpath("10387-b.md")',
		'Path("changelog.d").joinpath("10387-b.md")',
		# A longer name that only starts like a fragment is not a fragment reference.
		'ROOT / "agents.d/10388-c.md.bak"',
		'ROOT / "changelog.d" / "10388-c.mdx"',
	]
	found = {m.group("dir") + "/" + m.group("name") for shape in shapes for m in _FRAGMENT_REF.finditer(shape)}
	assert found == {
		"agents.d/10385-pr-head-desync.md",
		"changelog.d/10385-pr-head-desync.md",
		"agents.d/10386-a.md",
		"changelog.d/10386-a.md",
		"agents.d/10387-b.md",
		"changelog.d/10387-b.md",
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
	# A helper call on a local in one function does not cover a same-named local in another.
	(tests_dir / "test_scope.py").write_text(
		'def test_a():\n\tpath = ROOT / "agents.d" / "1-x.md"\n\tfragment_or_agents_text(path)\n'
		'def test_b():\n\tpath = ROOT / "agents.d" / "1-x.md"\n\tpath.read_text()\n',
		encoding="utf-8",
	)
	# Names wrapped in a larger argument (call-site join, Path(...), self.X) are followed.
	(tests_dir / "test_compound_arg.py").write_text(
		'FRAG = "agents.d/1-x.md"\nclass T:\n\tCL = "changelog.d/1-x.md"\n\tdef test(self):\n'
		"\t\tfragment_or_agents_text(ROOT / FRAG)\n\t\tchangelog_fragment_or_text(Path(self.CL))\n",
		encoding="utf-8",
	)
	(tests_dir / "test_joinpath_chain.py").write_text('(ROOT / "agents.d").joinpath("1-x.md").read_text()\n', encoding="utf-8")
	(tmp_path / "agents.d" / "2-y.md").write_text("y", encoding="utf-8")
	# A wrapper parameter named like a module constant does not cover that constant.
	(tests_dir / "test_param.py").write_text(
		'FRAG = ROOT / "agents.d" / "1-x.md"\ndef _read(FRAG):\n\treturn fragment_or_agents_text(FRAG)\nFRAG.read_text()\n',
		encoding="utf-8",
	)
	# fixture.path is not self.path.
	(tests_dir / "test_receiver.py").write_text(
		'class T:\n\tdef setup_method(self):\n\t\tself.path = ROOT / "agents.d" / "1-x.md"\n'
		"\tdef test(self, fixture):\n\t\tfragment_or_agents_text(fixture.path)\n\t\tself.path.read_text()\n",
		encoding="utf-8",
	)
	# Passing one dict entry covers only that entry, not its sibling.
	(tests_dir / "test_subscript.py").write_text(
		'PATHS = {"safe": ROOT / "agents.d" / "1-x.md", "direct": ROOT / "agents.d" / "2-y.md"}\n'
		'fragment_or_agents_text(PATHS["safe"])\nPATHS["direct"].read_text()\n',
		encoding="utf-8",
	)
	(tests_dir / "test_backup_name.py").write_text('(ROOT / "agents.d/1-x.md.bak").read_text()\n', encoding="utf-8")
	# A negative literal index selects its entry like a positive one.
	(tests_dir / "test_negative_index.py").write_text(
		'FRAGS = [ROOT / "agents.d" / "1-x.md"]\nfragment_or_agents_text(FRAGS[-1])\n', encoding="utf-8"
	)
	# A comprehension target named like a module constant does not hide that constant from the helper.
	(tests_dir / "test_comprehension.py").write_text(
		'path = ROOT / "agents.d" / "1-x.md"\ndef test():\n\tfragment_or_agents_text(path)\n'
		"\t[path.name for path in tmp_path.iterdir()]\n",
		encoding="utf-8",
	)
	monkeypatch.setattr(sys.modules[__name__], "REPO_ROOT", tmp_path)
	monkeypatch.setattr(sys.modules[__name__], "TESTS_DIR", tests_dir)
	assert _offenders() == {
		"tests/test_comment.py": ["changelog.d/1-x.md"],
		"tests/test_direct.py": ["agents.d/1-x.md"],
		"tests/test_joinpath_chain.py": ["agents.d/1-x.md"],
		"tests/test_mixed.py": ["agents.d/1-x.md"],
		"tests/test_param.py": ["agents.d/1-x.md"],
		"tests/test_receiver.py": ["agents.d/1-x.md"],
		"tests/test_scope.py": ["agents.d/1-x.md"],
		"tests/test_subscript.py": ["agents.d/2-y.md"],
		"tests/test_tmp_arg.py": ["agents.d/1-x.md"],
		"tests/test_wrong_helper.py": ["changelog.d/1-x.md"],
	}


def test_static_checks_step_runs_the_fold_guard():
	# static-checks has no `if:`, so the guard runs on quick, delta and full CI runs alike.
	workflow = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
	job = workflow["jobs"]["static-checks"]
	assert "if" not in job
	steps = [step for step in job["steps"] if step.get("name") == "agents.d fragment check and tests"]
	assert len(steps) == 1
	pytest_lines = [line for line in steps[0]["run"].splitlines() if "python3 -m pytest" in line]
	assert len(pytest_lines) == 1
	assert "tests/test_fragment_reads_survive_release_fold.py" in pytest_lines[0].split()


def test_pattern_accepts_a_mention_that_ends_a_sentence():
	accepted = ["See agents.d/10389-d.md.", "See changelog.d/10389-d.md. Next", "agents.d/10390-e.md.\nmore"]
	rejected = ["agents.d/10391-f.md.bak", "agents.d/10391-f.md..", '"agents.d/10391-f.md."']
	found = {m.group("dir") + "/" + m.group("name") for shape in accepted + rejected for m in _FRAGMENT_REF.finditer(shape)}
	assert found == {"agents.d/10389-d.md", "changelog.d/10389-d.md", "agents.d/10390-e.md"}


def test_chained_subscript_covers_only_the_selected_entry(tmp_path, monkeypatch):
	(tmp_path / "agents.d").mkdir()
	(tmp_path / "agents.d" / "1-x.md").write_text("x", encoding="utf-8")
	(tmp_path / "agents.d" / "2-y.md").write_text("y", encoding="utf-8")
	tests_dir = tmp_path / "tests"
	tests_dir.mkdir()
	(tests_dir / "test_chained.py").write_text(
		'ROWS = [[ROOT / "agents.d" / "1-x.md", ROOT / "agents.d" / "2-y.md"]]\n'
		"fragment_or_agents_text(ROWS[0][0])\nROWS[0][1].read_text()\n",
		encoding="utf-8",
	)
	# A level keyed by a name cannot be resolved, so the chain covers nothing.
	(tests_dir / "test_chained_unknown.py").write_text(
		'ROWS = [{"k": ROOT / "agents.d" / "1-x.md"}]\nfragment_or_agents_text(ROWS[0][key])\n',
		encoding="utf-8",
	)
	monkeypatch.setattr(sys.modules[__name__], "REPO_ROOT", tmp_path)
	monkeypatch.setattr(sys.modules[__name__], "TESTS_DIR", tests_dir)
	assert _offenders() == {
		"tests/test_chained.py": ["agents.d/2-y.md"],
		"tests/test_chained_unknown.py": ["agents.d/1-x.md"],
	}
