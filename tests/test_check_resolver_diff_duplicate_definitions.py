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
	# File new on both sides: no parent copy, so no exemption.
	repo, work = _setup(tmp_path / "new")
	_merge(repo, "new.py", base=None, ours=PY_OURS, theirs=PY_THEIRS)
	_git(repo, "rm", "-q", "--cached", "new.py")
	result = _check(repo, work, "new.py", PY_OURS + "\n\ndef g():\n\treturn 2\n")
	assert result.returncode == 1
	assert "file=new.py names=g parents=head,merge_head" in result.stderr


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
	assert 0 < text.index(line) - provenance < 400


def test_script_default_lives_in_script() -> None:
	text = CHECK_DIFF.read_text(encoding="utf-8")
	assert '"${RESOLVER_DUPLICATE_DEFINITION_CHECK_ENABLED:-true}"' in text
