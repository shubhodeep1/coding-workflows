"""Duplicate top-level definitions left by the conflict resolver (#10422).

PR #9442: both sides of a merge added `_base_deletion_superseding_commit` to
`scripts/verify_integration_fingerprints.py`, and the resolution kept both
copies. The file compiled, ruff's F811 stayed silent (the first copy was used
before the second), and the later copy silently replaced the earlier one.
`scripts/check_resolver_diff.sh` invariant 2 now rejects a duplicate the
resolution introduced, and ignores one already present on a merge parent.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess

REPO_ROOT = Path(__file__).resolve().parent.parent
CHECK_DIFF = REPO_ROOT / "scripts" / "check_resolver_diff.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"
SWITCH = "RESOLVER_DUPLICATE_DEFINITION_CHECK_ENABLED"


def _env(**extra: str) -> dict[str, str]:
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "BASH_ENV" and k != SWITCH}
	env.update(extra)
	return env


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
	return subprocess.run(["git", *args], cwd=repo, env=_env(), check=check, text=True, capture_output=True)


def _write(repo: Path, rel: str, text: str) -> None:
	path = repo / rel
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")


def _merge(repo: Path, rel: str, *, base: str | None, ours: str, theirs: str, merge: bool = True) -> None:
	"""HEAD is `feat` (ours); `main` (theirs) is merged with --no-commit."""
	_git(repo, "init", "-q", "-b", "main")
	_git(repo, "config", "user.name", "t")
	_git(repo, "config", "user.email", "t@t")
	_write(repo, "README.txt", "base\n")
	if base is not None:
		_write(repo, rel, base)
	_git(repo, "add", "-A")
	_git(repo, "commit", "-qm", "base")
	_git(repo, "checkout", "-q", "-b", "feat")
	_write(repo, rel, ours)
	_git(repo, "add", "-A")
	_git(repo, "commit", "-qm", "ours")
	_git(repo, "checkout", "-q", "main")
	_write(repo, rel, theirs)
	_git(repo, "add", "-A")
	_git(repo, "commit", "-qm", "theirs")
	_git(repo, "checkout", "-q", "feat")
	if merge:
		_git(repo, "merge", "--no-commit", "--no-ff", "main", check=False)
		assert _git(repo, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0


def _check(repo: Path, tmp: Path, rel: str, resolved: str, **env: str) -> subprocess.CompletedProcess[str]:
	_write(repo, rel, resolved)
	_git(repo, "add", "--", rel)
	conflicted = tmp / "conflicted.txt"
	touched = tmp / "touched.txt"
	conflicted.write_text(rel + "\n", encoding="utf-8")
	touched.write_text(rel + "\n", encoding="utf-8")
	return subprocess.run(
		[
			"bash",
			str(CHECK_DIFF),
			"--conflicted-set",
			str(conflicted),
			"--touched-set",
			str(touched),
			"--repo-root",
			str(repo),
		],
		env=_env(**env),
		text=True,
		capture_output=True,
	)


def _setup(tmp_path: Path) -> tuple[Path, Path]:
	repo = tmp_path / "repo"
	repo.mkdir(parents=True)
	work = tmp_path / "work"
	work.mkdir(parents=True)
	return repo, work


PY_BASE = "def f():\n\treturn 0\n"
PY_OURS = "def f():\n\treturn 0\n\n\ndef g():\n\treturn 1\n"
PY_THEIRS = "def f():\n\treturn 0\n\n\ndef g():\n\treturn 2\n"


def test_python_duplicate_top_level_def_is_rejected(tmp_path: Path) -> None:
	repo, work = _setup(tmp_path)
	_merge(repo, "pkg/mod.py", base=PY_BASE, ours=PY_OURS, theirs=PY_THEIRS)
	resolved = (
		PY_OURS
		+ "\n\ndef g():\n\treturn 2\n"
		+ "\n\nasync def a():\n\treturn 1\n\n\nasync def a():\n\treturn 2\n"
		+ "\n\nclass C:\n\tpass\n\n\nclass C:\n\tpass\n"
	)
	result = _check(repo, work, "pkg/mod.py", resolved)
	assert result.returncode == 1, result.stdout + result.stderr
	assert (
		"RESOLVER_DUPLICATE_DEFINITION reason=duplicate_definition file=pkg/mod.py names=g,a,C parents=head,merge_head"
		in result.stderr
	)
	assert "::error::Conflict resolver left duplicate top-level definition(s) in pkg/mod.py: g,a,C." in result.stderr
	assert "::error::1 touched file(s) define a top-level name twice. Aborting." in result.stderr
	assert "check_resolver_diff: OK" not in result.stdout


SH_BASE = "#!/usr/bin/env bash\nbase()\n{\n\ttrue\n}\n"
SH_OURS = SH_BASE + "one() {\n\techo ours\n}\n"
SH_THEIRS = SH_BASE + "one() {\n\techo theirs\n}\n"


def test_shell_duplicate_function_is_rejected(tmp_path: Path) -> None:
	repo, work = _setup(tmp_path)
	_merge(repo, "scripts/x.sh", base=SH_BASE, ours=SH_OURS, theirs=SH_THEIRS)
	resolved = (
		SH_OURS
		+ "one() {\n\techo theirs\n}\n"
		+ "function two {\n\ttrue\n}\n"
		+ "function two() {\n\ttrue\n}\n"
		+ "three ()\n{\n\ttrue\n}\n"
		+ "three()\n{\n\ttrue\n}\n"
		+ "base_x() { true; }\n"
	)
	result = _check(repo, work, "scripts/x.sh", resolved)
	assert result.returncode == 1, result.stdout + result.stderr
	assert "reason=duplicate_definition file=scripts/x.sh names=one,two,three parents=head,merge_head" in result.stderr
	assert "check_resolver_diff: OK" not in result.stdout


def test_issue_9442_shape_used_before_redefinition_is_rejected(tmp_path: Path) -> None:
	"""Both sides add the supersede rule; the first copy is used before the second (F811 blind spot)."""
	repo, work = _setup(tmp_path)
	rel = "scripts/verify_integration_fingerprints.py"
	base = "import os\n\n\ndef main():\n\treturn 0\n"
	project = (
		"import os\n\n_SUPERSEDE_ENV = 'A'\n\n\ndef _base_deletion_supersede_enabled():\n\treturn True\n\n\n"
		"def _base_deletion_superseding_commit(path):\n\treturn 'project'\n\n\n"
		"def main():\n\treturn _base_deletion_superseding_commit('x')\n"
	)
	upstream = (
		"import os\n\n_SUPERSEDE_ENV = 'B'\n\n\ndef _base_deletion_supersede_enabled():\n\treturn False\n\n\n"
		"def _base_deletion_superseding_commit(path):\n\treturn 'main'\n\n\n"
		"def main():\n\treturn 0\n"
	)
	_merge(repo, rel, base=base, ours=project, theirs=upstream)
	resolved = (
		"import os\n\n_SUPERSEDE_ENV = 'B'\n\n\ndef _base_deletion_supersede_enabled():\n\treturn False\n\n\n"
		"def _base_deletion_superseding_commit(path):\n\treturn 'main'\n\n\n"
		"USED = _base_deletion_superseding_commit('y')\n\n\n"
		"def _base_deletion_supersede_enabled():\n\treturn True\n\n\n"
		"def _base_deletion_superseding_commit(path):\n\treturn 'project'\n\n\n"
		"def main():\n\treturn _base_deletion_superseding_commit('x')\n"
	)
	result = _check(repo, work, rel, resolved)
	assert result.returncode == 1, result.stdout + result.stderr
	assert (
		f"file={rel} names=_base_deletion_supersede_enabled,_base_deletion_superseding_commit" in result.stderr
	)


def test_duplicate_present_on_merge_parent_passes(tmp_path: Path) -> None:
	dup = "def h():\n\treturn 1\n\n\ndef h():\n\treturn 2\n"
	# Duplicate already on HEAD.
	repo, work = _setup(tmp_path / "head")
	_merge(repo, "m.py", base=PY_BASE, ours=PY_BASE + "\n\n" + dup, theirs=PY_BASE + "\n\nX = 1\n")
	result = _check(repo, work, "m.py", PY_BASE + "\n\n" + dup + "\n\nX = 1\n")
	assert result.returncode == 0, result.stdout + result.stderr
	assert "check_resolver_diff: OK" in result.stdout
	assert "RESOLVER_DUPLICATE_DEFINITION" not in result.stderr
	# Duplicate only on MERGE_HEAD.
	repo, work = _setup(tmp_path / "merge_head")
	_merge(repo, "m.py", base=PY_BASE, ours=PY_BASE + "\n\nX = 1\n", theirs=PY_BASE + "\n\n" + dup)
	result = _check(repo, work, "m.py", PY_BASE + "\n\n" + dup + "\n\nX = 1\n")
	assert result.returncode == 0, result.stdout + result.stderr
	assert "check_resolver_diff: OK" in result.stdout


def test_nested_and_method_names_pass(tmp_path: Path) -> None:
	repo, work = _setup(tmp_path)
	_merge(repo, "n.py", base=PY_BASE, ours=PY_OURS, theirs=PY_THEIRS)
	resolved = (
		"def f():\n\tdef inner():\n\t\treturn 1\n\treturn inner()\n\n\n"
		"def g():\n\tdef inner():\n\t\treturn 2\n\treturn inner()\n\n\n"
		"class A:\n\tdef run(self):\n\t\treturn 1\n\n\n"
		"class B:\n\tdef run(self):\n\t\treturn 2\n\n\n"
		"try:\n\tfrom json import loads\nexcept ImportError:\n\tdef loads(x):\n\t\treturn x\n"
		"if True:\n\tdef loads(x):\n\t\treturn x\n"
	)
	result = _check(repo, work, "n.py", resolved)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "check_resolver_diff: OK" in result.stdout


def test_off_switch_skips_only_duplicate_check(tmp_path: Path) -> None:
	repo, work = _setup(tmp_path / "off")
	_merge(repo, "pkg/mod.py", base=PY_BASE, ours=PY_OURS, theirs=PY_THEIRS)
	result = _check(repo, work, "pkg/mod.py", PY_OURS + "\n\ndef g():\n\treturn 2\n", **{SWITCH: "FALSE"})
	assert result.returncode == 0, result.stdout + result.stderr
	assert "RESOLVER_DUPLICATE_DEFINITION outcome=disabled" in result.stdout
	assert "check_resolver_diff: OK" in result.stdout
	# A syntax error still fails with the switch off.
	repo, work = _setup(tmp_path / "off_syntax")
	_merge(repo, "pkg/mod.py", base=PY_BASE, ours=PY_OURS, theirs=PY_THEIRS)
	result = _check(repo, work, "pkg/mod.py", "def g(:\n", **{SWITCH: "false"})
	assert result.returncode == 1
	assert "py_compile failed for pkg/mod.py" in result.stderr
	# An unrecognised value keeps the check on.
	repo, work = _setup(tmp_path / "typo")
	_merge(repo, "pkg/mod.py", base=PY_BASE, ours=PY_OURS, theirs=PY_THEIRS)
	result = _check(repo, work, "pkg/mod.py", PY_OURS + "\n\ndef g():\n\treturn 2\n", **{SWITCH: "flase"})
	assert result.returncode == 1
	assert "::warning::" in result.stderr
	assert "reason=duplicate_definition file=pkg/mod.py names=g" in result.stderr


def test_unparseable_file_fails_through_existing_syntax_check(tmp_path: Path) -> None:
	repo, work = _setup(tmp_path / "py")
	_merge(repo, "pkg/mod.py", base=PY_BASE, ours=PY_OURS, theirs=PY_THEIRS)
	result = _check(repo, work, "pkg/mod.py", PY_OURS + "\n\ndef g(:\n")
	assert result.returncode == 1
	assert "::error::py_compile failed for pkg/mod.py" in result.stderr
	assert "Traceback (most recent call last)" not in result.stderr.split("py_compile failed")[1]
	assert "RESOLVER_DUPLICATE_DEFINITION" not in result.stderr
	repo, work = _setup(tmp_path / "sh")
	_merge(repo, "scripts/x.sh", base=SH_BASE, ours=SH_OURS, theirs=SH_THEIRS)
	result = _check(repo, work, "scripts/x.sh", SH_OURS + "one() {\n\tif true; then\n}\n")
	assert result.returncode == 1
	assert "::error::bash -n failed for scripts/x.sh" in result.stderr
	assert "RESOLVER_DUPLICATE_DEFINITION" not in result.stderr


def test_no_merge_head_uses_head_only(tmp_path: Path) -> None:
	repo, work = _setup(tmp_path / "nomerge")
	_merge(repo, "pkg/mod.py", base=PY_BASE, ours=PY_OURS, theirs=PY_THEIRS, merge=False)
	result = _check(repo, work, "pkg/mod.py", PY_OURS + "\n\ndef g():\n\treturn 2\n")
	assert result.returncode == 1
	assert "file=pkg/mod.py names=g parents=head" in result.stderr
	# Add/add file: both parent copies are readable and neither has the duplicate.
	repo, work = _setup(tmp_path / "new")
	_merge(repo, "new.py", base=None, ours=PY_OURS, theirs=PY_THEIRS)
	_git(repo, "rm", "-q", "--cached", "new.py")
	result = _check(repo, work, "new.py", PY_OURS + "\n\ndef g():\n\treturn 2\n")
	assert result.returncode == 1
	assert "file=new.py names=g parents=head,merge_head" in result.stderr


def test_unreadable_or_unparseable_parent_gives_no_exemption(tmp_path: Path) -> None:
	dup = "def h():\n\treturn 1\n\n\ndef h():\n\treturn 2\n"
	# No MERGE_HEAD and the file is not on HEAD: no parent copy at all.
	repo, work = _setup(tmp_path / "none")
	_merge(repo, "pkg/mod.py", base=PY_BASE, ours=PY_OURS, theirs=PY_THEIRS, merge=False)
	result = _check(repo, work, "fresh.py", PY_BASE + "\n\n" + dup)
	assert result.returncode == 1, result.stdout + result.stderr
	assert "file=fresh.py names=h parents=none" in result.stderr
	# The HEAD copy defines h twice but does not parse: no exemption.
	repo, work = _setup(tmp_path / "broken")
	_merge(repo, "p.py", base=PY_BASE, ours=PY_BASE + "\n\n" + dup + "\n\ndef broken(:\n", theirs=PY_BASE + "\n\nX = 1\n", merge=False)
	result = _check(repo, work, "p.py", PY_BASE + "\n\n" + dup)
	assert result.returncode == 1, result.stdout + result.stderr
	assert "file=p.py names=h parents=head" in result.stderr


HEREDOC_FOO = "cat <<'EOF'\nfoo() {\n\ttrue\n}\nfoo() {\n\ttrue\n}\nEOF\n"


def test_shell_heredoc_bodies_are_not_definitions(tmp_path: Path) -> None:
	repo, work = _setup(tmp_path / "resolved")
	_merge(repo, "scripts/x.sh", base=SH_BASE, ours=SH_OURS, theirs=SH_THEIRS)
	resolved = (
		SH_OURS
		+ HEREDOC_FOO
		+ "cat <<-END >/dev/null; cat <<\"TWO\"\n\tone() {\n\tEND\none() {\nTWO\n"
	)
	result = _check(repo, work, "scripts/x.sh", resolved)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "check_resolver_diff: OK" in result.stdout
	# A heredoc opened after a multi-line quote closes is still skipped.
	repo, work = _setup(tmp_path / "after_quote")
	_merge(repo, "scripts/x.sh", base=SH_BASE, ours=SH_OURS, theirs=SH_THEIRS)
	resolved = SH_OURS + "msg=\"a\nb\" ; " + HEREDOC_FOO
	result = _check(repo, work, "scripts/x.sh", resolved)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "check_resolver_diff: OK" in result.stdout
	# Heredoc lines in a parent copy do not exempt a real new duplicate.
	repo, work = _setup(tmp_path / "parent")
	_merge(
		repo,
		"scripts/x.sh",
		base=SH_BASE,
		ours=SH_BASE + HEREDOC_FOO,
		theirs=SH_BASE + "foo() {\n\techo theirs\n}\n",
	)
	resolved = SH_BASE + HEREDOC_FOO + "foo() {\n\techo ours\n}\n" + "foo() {\n\techo theirs\n}\n"
	result = _check(repo, work, "scripts/x.sh", resolved)
	assert result.returncode == 1, result.stdout + result.stderr
	assert "file=scripts/x.sh names=foo parents=head,merge_head" in result.stderr
	# A `<<` that opens no heredoc (arithmetic shift) still counts what follows.
	repo, work = _setup(tmp_path / "shift")
	_merge(repo, "scripts/x.sh", base=SH_BASE, ours=SH_OURS, theirs=SH_THEIRS)
	resolved = SH_OURS + "x=$((1<<n))\n" + "one() {\n\techo theirs\n}\n"
	result = _check(repo, work, "scripts/x.sh", resolved)
	assert result.returncode == 1, result.stdout + result.stderr
	assert "file=scripts/x.sh names=one parents=head,merge_head" in result.stderr


def test_false_heredoc_opener_closed_by_real_heredoc_is_rejected(tmp_path: Path) -> None:
	"""A `<<EOF` in arithmetic or quotes opens no heredoc, even when a later real one closes on EOF."""
	real = "cat <<EOF\nhello\nEOF\n"
	dup = "one() {\n\techo theirs\n}\n"
	for label, opener in (
		("arith", "EOF=0\nx=$((1<<EOF))\n"),
		("quoted", "grep -q '<<EOF' f || true\n"),
		("comment_after_operator", "true;# <<EOF\n"),
		("comment_after_and", "true&&# <<EOF\n"),
		("nested_arith", "a=1\nEOF=0\nx=$(( ((a)+(1<<EOF)) ))\n"),
		("nested_arith_group", "EOF=0\ny=$(( ((1)) + (2<<EOF) ))\n"),
		("deep_arith", "EOF=0\nz=$(( (((1)+((2)))<<EOF) ))\n"),
		("multiline_double_quote", 'x="text\n<<EOF\n"\n'),
		("multiline_single_quote", "y='a\ncat <<EOF\n'\n"),
		("multiline_quote_line_continuation", 'z="a\\\n<<EOF b\\" c\n"\n'),
	):
		repo, work = _setup(tmp_path / label)
		_merge(repo, "scripts/x.sh", base=SH_BASE, ours=SH_OURS, theirs=SH_THEIRS)
		resolved = SH_OURS + opener + dup + real
		result = _check(repo, work, "scripts/x.sh", resolved)
		assert result.returncode == 1, label + result.stdout + result.stderr
		assert "reason=duplicate_definition file=scripts/x.sh names=one parents=head,merge_head" in result.stderr


def test_overload_and_register_functions_pass(tmp_path: Path) -> None:
	repo, work = _setup(tmp_path)
	_merge(repo, "n.py", base=PY_BASE, ours=PY_OURS, theirs=PY_THEIRS)
	resolved = (
		"import functools\nimport typing\nfrom typing import overload\n\n\n"
		"@functools.singledispatch\ndef f(x):\n\treturn x\n\n\n"
		"@f.register\ndef _(x: int):\n\treturn 1\n\n\n"
		"@f.register(str)\ndef _(x):\n\treturn 2\n\n\n"
		"@overload\ndef k(x: int) -> int: ...\n\n\n"
		"@typing.overload\ndef k(x: str) -> str: ...\n\n\n"
		"def k(x):\n\treturn x\n"
	)
	result = _check(repo, work, "n.py", resolved)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "check_resolver_diff: OK" in result.stdout
	# Another decorator does not exempt a duplicate.
	repo, work = _setup(tmp_path / "other")
	_merge(repo, "n.py", base=PY_BASE, ours=PY_OURS, theirs=PY_THEIRS)
	resolved = PY_OURS + "\n\n@functools.cache\ndef g():\n\treturn 2\n"
	result = _check(repo, work, "n.py", "import functools\n\n\n" + resolved)
	assert result.returncode == 1, result.stdout + result.stderr
	assert "file=n.py names=g" in result.stderr
	# Registrars other than singledispatch (`atexit.register`, a registry
	# object's `register`, `app.overload`) do not exempt a duplicate.
	repo, work = _setup(tmp_path / "registrars")
	_merge(repo, "n.py", base=PY_BASE, ours=PY_OURS, theirs=PY_THEIRS)
	resolved = (
		"import atexit\n\nregistry = object()\napp = object()\n\n\n"
		"@atexit.register\ndef cleanup():\n\treturn 1\n\n\n"
		"@atexit.register\ndef cleanup():\n\treturn 2\n\n\n"
		"@registry.register\ndef hook():\n\treturn 1\n\n\n"
		"@registry.register('x')\ndef hook():\n\treturn 2\n\n\n"
		"@app.overload\ndef view():\n\treturn 1\n\n\n"
		"@app.overload\ndef view():\n\treturn 2\n"
	)
	result = _check(repo, work, "n.py", resolved)
	assert result.returncode == 1, result.stdout + result.stderr
	assert "file=n.py names=cleanup,hook,view" in result.stderr
	# An imported singledispatch function (`from ... import f`) still exempts.
	repo, work = _setup(tmp_path / "imported")
	_merge(repo, "n.py", base=PY_BASE, ours=PY_OURS, theirs=PY_THEIRS)
	resolved = (
		"from pkg.dispatch import render\n\n\n"
		"@render.register\ndef _(x: int):\n\treturn 1\n\n\n"
		"@render.register\ndef _(x: str):\n\treturn 2\n"
	)
	result = _check(repo, work, "n.py", resolved)
	assert result.returncode == 0, result.stdout + result.stderr


def test_aliased_singledispatch_and_overload_pass(tmp_path: Path) -> None:
	repo, work = _setup(tmp_path)
	_merge(repo, "n.py", base=PY_BASE, ours=PY_OURS, theirs=PY_THEIRS)
	resolved = (
		"import typing as t\nfrom functools import singledispatch as dispatch\n"
		"from typing import overload as ov\n\n\n"
		"@dispatch\ndef convert(x):\n\treturn x\n\n\n"
		"@convert.register\ndef _(x: int):\n\treturn 1\n\n\n"
		"@convert.register\ndef _(x: str):\n\treturn 2\n\n\n"
		"render = dispatch(convert)\n\n\n"
		"@render.register\ndef _(x: bytes):\n\treturn 3\n\n\n"
		"@t.overload\ndef k(x: int) -> int: ...\n\n\n"
		"@ov\ndef k(x: str) -> str: ...\n\n\n"
		"def k(x):\n\treturn x\n"
	)
	result = _check(repo, work, "n.py", resolved)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "check_resolver_diff: OK" in result.stdout


def test_clean_resolution_output_unchanged(tmp_path: Path) -> None:
	repo, work = _setup(tmp_path)
	_merge(repo, "pkg/mod.py", base=PY_BASE, ours=PY_OURS, theirs=PY_THEIRS)
	result = _check(repo, work, "pkg/mod.py", PY_OURS)
	assert result.returncode == 0, result.stdout + result.stderr
	assert result.stdout == "check_resolver_diff: touched=1 conflicted=1\ncheck_resolver_diff: OK\n"
	assert result.stderr == ""


def test_review_autofix_resolver_step_wires_switch() -> None:
	text = WORKFLOW.read_text(encoding="utf-8")
	line = f"          {SWITCH}: ${{{{ vars.{SWITCH} || 'true' }}}}\n"
	assert text.count(line) == 1
	provenance = text.index("RESOLVER_PROVENANCE_CHECK_ENABLED: ${{ vars.RESOLVER_PROVENANCE_CHECK_ENABLED")
	assert 0 < text.index(line) - provenance < 600


def test_script_default_lives_in_script() -> None:
	text = CHECK_DIFF.read_text(encoding="utf-8")
	assert '"${RESOLVER_DUPLICATE_DEFINITION_CHECK_ENABLED:-true}"' in text


# --- Stacked near-copy long lines (#12884) ----------------------------------

_LONG_WORDS = [f"word{i}" for i in range(60)]
LONG_BASE = " ".join(_LONG_WORDS)
LONG_OURS = LONG_BASE.replace("word10 ", "word10 and the PR clause ")
LONG_THEIRS = LONG_BASE.replace("word50 ", "word50 plus the main clause ")
LONG_BOTH = LONG_OURS.replace("word50 ", "word50 plus the main clause ")


def _doc(*lines: str) -> str:
	return "# Title\n\n" + "\n".join(lines) + "\n\nTail.\n"


def test_stacked_near_copy_lines_are_rejected(tmp_path: Path) -> None:
	assert len(LONG_BASE) >= 200
	repo, work = _setup(tmp_path)
	_merge(repo, "docs/x.md", base=_doc(LONG_BASE), ours=_doc(LONG_OURS), theirs=_doc(LONG_THEIRS))
	result = _check(repo, work, "docs/x.md", _doc(LONG_OURS, LONG_THEIRS))
	assert result.returncode == 1, result.stdout + result.stderr
	assert "RESOLVER_STACKED_LINE reason=stacked_line file=docs/x.md line=3" in result.stderr
	assert "::error::Conflict resolver stacked two near-identical long lines in docs/x.md (line 3)" in result.stderr
	assert "check_resolver_diff: OK" not in result.stdout


def test_stacked_lines_with_blank_lines_between_and_prompt_files_are_rejected(tmp_path: Path) -> None:
	for rel in ("prompts/mode-x.txt", "prompts/_templates/mode-x.txt", "README.md"):
		repo, work = _setup(tmp_path / rel.replace("/", "_"))
		_merge(repo, rel, base=_doc(LONG_BASE), ours=_doc(LONG_OURS), theirs=_doc(LONG_THEIRS))
		result = _check(repo, work, rel, _doc(LONG_THEIRS, "", "  ", LONG_OURS))
		assert result.returncode == 1, rel + result.stdout + result.stderr
		assert f"RESOLVER_STACKED_LINE reason=stacked_line file={rel} line=3" in result.stderr


def test_one_merged_line_passes(tmp_path: Path) -> None:
	repo, work = _setup(tmp_path)
	_merge(repo, "prompts/mode-x.txt", base=_doc(LONG_BASE), ours=_doc(LONG_OURS), theirs=_doc(LONG_THEIRS))
	result = _check(repo, work, "prompts/mode-x.txt", _doc(LONG_BOTH))
	assert result.returncode == 0, result.stdout + result.stderr
	assert result.stdout == "check_resolver_diff: touched=1 conflicted=1\ncheck_resolver_diff: OK\n"
	assert result.stderr == ""


def test_stacked_pair_already_in_a_parent_passes(tmp_path: Path) -> None:
	repo, work = _setup(tmp_path)
	pair = _doc(LONG_OURS, LONG_THEIRS)
	_merge(repo, "docs/x.md", base=_doc(LONG_BASE), ours=pair, theirs=_doc(LONG_BASE) + "More.\n")
	result = _check(repo, work, "docs/x.md", pair + "More.\n")
	assert result.returncode == 0, result.stdout + result.stderr
	assert "RESOLVER_STACKED_LINE" not in result.stderr


def test_long_different_lines_and_short_near_copies_pass(tmp_path: Path) -> None:
	other = " ".join(f"other{i}" for i in range(60))
	repo, work = _setup(tmp_path / "different")
	_merge(repo, "docs/x.md", base=_doc(LONG_BASE), ours=_doc(LONG_OURS), theirs=_doc(LONG_THEIRS))
	result = _check(repo, work, "docs/x.md", _doc(LONG_BOTH, other))
	assert result.returncode == 0, result.stdout + result.stderr
	short_a, short_b = "alpha beta gamma delta clause one", "alpha beta gamma delta clause two"
	repo, work = _setup(tmp_path / "short")
	_merge(repo, "docs/x.md", base=_doc("alpha beta gamma delta"), ours=_doc(short_a), theirs=_doc(short_b))
	result = _check(repo, work, "docs/x.md", _doc(short_a, short_b))
	assert result.returncode == 0, result.stdout + result.stderr
	# Separated by a non-blank line: not stacked.
	repo, work = _setup(tmp_path / "separated")
	_merge(repo, "docs/x.md", base=_doc(LONG_BASE), ours=_doc(LONG_OURS), theirs=_doc(LONG_THEIRS))
	result = _check(repo, work, "docs/x.md", _doc(LONG_OURS, "Between.", LONG_THEIRS))
	assert result.returncode == 0, result.stdout + result.stderr


def test_stacked_lines_outside_docs_and_prompts_are_not_scanned(tmp_path: Path) -> None:
	for rel in ("pkg/notes.py", ".github/notes.md", "prompts/sub/x.txt", "agents.md"):
		repo, work = _setup(tmp_path / rel.replace("/", "_"))
		def body(*lines):
			return "X = 1\n" + "".join(f"# {line}\n" for line in lines)
		_merge(repo, rel, base=body(LONG_BASE), ours=body(LONG_OURS), theirs=body(LONG_THEIRS))
		result = _check(repo, work, rel, body(LONG_OURS, LONG_THEIRS))
		assert result.returncode == 0, rel + result.stdout + result.stderr
		assert "RESOLVER_STACKED_LINE" not in result.stderr


def _check_bytes(repo: Path, work: Path, rel: str, data: bytes) -> subprocess.CompletedProcess[str]:
	(repo / rel).write_bytes(data)
	_git(repo, "add", "--", rel)
	conflicted = work / "conflicted.txt"
	touched = work / "touched.txt"
	conflicted.write_text(rel + "\n", encoding="utf-8")
	touched.write_text(rel + "\n", encoding="utf-8")
	return subprocess.run(
		["bash", str(CHECK_DIFF), "--conflicted-set", str(conflicted), "--touched-set", str(touched), "--repo-root", str(repo)],
		env=_env(), text=True, capture_output=True,
	)


def test_stacked_check_scans_non_utf8_documents(tmp_path: Path) -> None:
	# Bytes that are not UTF-8 do not reject the file by themselves...
	repo, work = _setup(tmp_path / "clean")
	_merge(repo, "docs/x.md", base=_doc(LONG_BASE), ours=_doc(LONG_OURS), theirs=_doc(LONG_THEIRS))
	result = _check_bytes(repo, work, "docs/x.md", b"# T\n\xff\xfe latin-1 text\n")
	assert result.returncode == 0, result.stdout + result.stderr
	assert "RESOLVER_STACKED_LINE" not in result.stderr
	# ...and stacked near copies in such a file are still found.
	repo, work = _setup(tmp_path / "stacked")
	_merge(repo, "docs/x.md", base=_doc(LONG_BASE), ours=_doc(LONG_OURS), theirs=_doc(LONG_THEIRS))
	data = b"# T\n\xff\n" + LONG_OURS.encode() + b"\n" + LONG_THEIRS.encode() + b"\n"
	result = _check_bytes(repo, work, "docs/x.md", data)
	assert result.returncode == 1, result.stdout + result.stderr
	assert "RESOLVER_STACKED_LINE reason=stacked_line file=docs/x.md line=3" in result.stderr


def test_exact_copy_stacked_on_a_single_parent_copy_is_rejected(tmp_path: Path) -> None:
	repo, work = _setup(tmp_path)
	_merge(repo, "docs/x.md", base=_doc(LONG_BASE), ours=_doc(LONG_OURS), theirs=_doc(LONG_THEIRS))
	result = _check(repo, work, "docs/x.md", _doc(LONG_OURS, LONG_OURS))
	assert result.returncode == 1, result.stdout + result.stderr
	assert "RESOLVER_STACKED_LINE reason=stacked_line file=docs/x.md line=3" in result.stderr


def _check_sets(repo: Path, work: Path, conflicted: list[str], touched: list[str], *extra: str) -> subprocess.CompletedProcess[str]:
	conflicted_file = work / "conflicted.txt"
	touched_file = work / "touched.txt"
	conflicted_file.write_text("".join(f"{rel}\n" for rel in conflicted), encoding="utf-8")
	touched_file.write_text("".join(f"{rel}\n" for rel in touched), encoding="utf-8")
	return subprocess.run(
		["bash", str(CHECK_DIFF), *extra, "--conflicted-set", str(conflicted_file), "--touched-set", str(touched_file), "--repo-root", str(repo)],
		env=_env(), text=True, capture_output=True,
	)


def test_stacked_lines_only_mode_runs_only_stacked_check(tmp_path: Path) -> None:
	"""Issue #12912: the resolver loop runs 2c alone so a stacked pair is retried."""
	repo, work = _setup(tmp_path / "stacked")
	_merge(repo, "docs/x.md", base=_doc(LONG_BASE), ours=_doc(LONG_OURS), theirs=_doc(LONG_THEIRS))
	_write(repo, "docs/x.md", _doc(LONG_OURS, LONG_THEIRS))
	default = _check_sets(repo, work, ["docs/x.md"], ["docs/x.md"])
	only = _check_sets(repo, work, ["docs/x.md"], ["docs/x.md"], "--stacked-lines-only")
	assert only.returncode == 1, only.stdout + only.stderr
	assert default.returncode == 1
	# Same verdict lines as the default run's invariant 2c.
	assert only.stderr == default.stderr
	assert "RESOLVER_STACKED_LINE reason=stacked_line file=docs/x.md line=3" in only.stderr
	assert "::error::1 touched file(s) hold stacked near-identical long lines. Aborting." in only.stderr
	assert "check_resolver_diff: OK" not in only.stdout
	# A broken .sh and a touched path outside the conflicted set fail the
	# default run but not the stacked-only mode.
	repo, work = _setup(tmp_path / "other")
	_merge(repo, "scripts/x.sh", base=SH_BASE, ours=SH_OURS, theirs=SH_THEIRS)
	_write(repo, "scripts/x.sh", SH_OURS + "one() {\n\tif true; then\n}\n")
	_write(repo, "docs/y.md", _doc(LONG_BOTH))
	default = _check_sets(repo, work, ["scripts/x.sh"], ["docs/y.md", "scripts/x.sh"])
	assert default.returncode == 1
	assert "edited files outside the conflicted set" in default.stderr
	only = _check_sets(repo, work, ["scripts/x.sh"], ["docs/y.md", "scripts/x.sh"], "--stacked-lines-only")
	assert only.returncode == 0, only.stdout + only.stderr
	assert "RESOLVER_STACKED_LINE" not in only.stderr
	assert "bash -n failed" not in only.stderr
	# One merged line passes in both modes.
	repo, work = _setup(tmp_path / "merged")
	_merge(repo, "docs/x.md", base=_doc(LONG_BASE), ours=_doc(LONG_OURS), theirs=_doc(LONG_THEIRS))
	_write(repo, "docs/x.md", _doc(LONG_BOTH))
	assert _check_sets(repo, work, ["docs/x.md"], ["docs/x.md"], "--stacked-lines-only").returncode == 0
	assert _check_sets(repo, work, ["docs/x.md"], ["docs/x.md"]).returncode == 0
