#!/usr/bin/env python3
"""Contract tests for the IMPLEMENT_COMMIT_RESULT line (issue #11327).

`scripts/implement_commit_changes.sh` prints one
`IMPLEMENT_COMMIT_RESULT outcome=<ok|refused> exit_code=<n> guard=<class>`
line from its `on_step_exit` trap. Every explicit `exit 1` after the trap is
installed sets `IMPLEMENT_COMMIT_GUARD=<class>` first; the pre-trap heal-scope
refusal emits no line by design.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "implement_commit_changes.sh"

EXPECTED_GUARDS = {
	"unsafe_fetched_manifest",
	"staged_support_ledger_missing",
	"staged_support_base_missing",
	"staged_support_ledger_invalid",
	"staged_support_rebase",
	"github_support_dir_staged",
	"canonical_source_delete",
	"bulk_delete",
	"automation_path",
	"heal_scope_empty",
	"files_touched_scope",
	"heal_scope_guard_error",
	"remediation_no_code",
	"scope_lock_label",
}

# Existing ::error:: texts that must stay byte-for-byte unchanged.
PINNED_ERROR_LITERALS = [
	"[ -s \"${HEAL_SCOPE_FILE}\" ] || { echo '::error::Verified heal scope missing; refusing commit.' >&2; exit 1; }",
	'echo "::error::Refusing to continue: fetched-manifest contains unsafe cleanup path(s)."',
	'echo "::error::IMPLEMENT_STAGED_SUPPORT_LEDGER_MISSING path=${staged_support_ledger:-<unset>}; refusing to commit without the staged-support inventory."',
	'echo "::error::IMPLEMENT_STAGED_SUPPORT_BASE_MISSING path=${staged_support_base_dir:-<unset>}; refusing to commit without the installed-content baseline."',
	'echo "::error::IMPLEMENT_STAGED_SUPPORT_LEDGER_INVALID path=${staged_support_path} reason=unsafe_path"',
	'echo "Error: .github/prompts or .github/scripts is staged"',
	'echo "::error::Refusing to commit: ${total_deletions} staged deletion(s) include canonical workflow-source files and ALLOW_WORKFLOW_EDITS is not \'true\'."',
	'echo "::error::Refusing to commit: ${total_deletions} staged deletions exceeds ${threshold_label}=${effective_threshold} (non-md deletions=${non_md_count}) and ALLOW_BULK_DELETE is not \'true\'."',
	'echo "::error::Automation-path grant denied ${automation_count} staged path(s)."',
	"echo '::error::Verified heal scope is empty; refusing scope check.' >&2",
	'echo "::error::Refusing to commit: ${scope_count} staged path(s) fall outside the issue\'s files_touched allowlist and ALLOW_OUT_OF_SCOPE_FILES is not \'true\'."',
	'echo "::error::Heal scope guard failed with exit ${scope_rc}; refusing scope check." >&2',
	'echo "::error::Refusing to commit: issue #${ISSUE_NUMBER:-} is an auto-heal remediation and all ${remediation_count} staged path(s) are docs, tests, fragments or DB contracts. A remediation must change code."',
	'echo "::error::Rolling back local commit: ${scope_count} committed path(s) fall outside active ai:scope:${ISSUE_SCOPE_LOCK_GLOB}."',
]

RESULT_RE = re.compile(r"^IMPLEMENT_COMMIT_RESULT outcome=(ok|refused) exit_code=(\d+) guard=([a-z0-9_]+)$", re.MULTILINE)


def _lines() -> list[str]:
	return SCRIPT.read_text(encoding="utf-8").splitlines()


def _trap_index(lines: list[str]) -> int:
	return lines.index("trap on_step_exit EXIT")


def test_guard_default_declared_once_before_trap() -> None:
	lines = _lines()
	defaults = [i for i, line in enumerate(lines) if line == 'IMPLEMENT_COMMIT_GUARD="none"']
	assert len(defaults) == 1
	assert defaults[0] < _trap_index(lines)


def test_every_post_trap_exit_1_is_preceded_by_guard() -> None:
	lines = _lines()
	trap_idx = _trap_index(lines)
	guards: list[str] = []
	exits = 0
	for idx in range(trap_idx + 1, len(lines)):
		if lines[idx].strip() != "exit 1":
			continue
		exits += 1
		prev = idx - 1
		while prev > trap_idx and (not lines[prev].strip() or lines[prev].strip().startswith("#")):
			prev -= 1
		match = re.fullmatch(r"\s*IMPLEMENT_COMMIT_GUARD=([a-z0-9_]+)", lines[prev])
		assert match, f"exit 1 at line {idx + 1} lacks a preceding guard assignment: {lines[prev]!r}"
		guards.append(match.group(1))
	assert exits == 14
	assert set(guards) == EXPECTED_GUARDS
	assert len(guards) == len(set(guards))


def test_no_other_explicit_nonzero_exit_after_trap_without_guard() -> None:
	lines = _lines()
	for idx in range(_trap_index(lines) + 1, len(lines)):
		match = re.search(r"\bexit ([1-9][0-9]*)\b", lines[idx])
		if match and not lines[idx].lstrip().startswith("#"):
			assert lines[idx].strip() == "exit 1", lines[idx]


def test_on_step_exit_emits_result_line_after_set_plus_e() -> None:
	text = SCRIPT.read_text(encoding="utf-8")
	match = re.search(r"^on_step_exit\(\) \{\n(.*?)^\}\n", text, re.MULTILINE | re.DOTALL)
	assert match
	body = match.group(1)
	set_idx = body.index("  set +e\n")
	echo_idx = body.index(
		'echo "IMPLEMENT_COMMIT_RESULT outcome=${commit_result_outcome} exit_code=${exit_code} guard=${commit_result_guard}" || true'
	)
	assert set_idx < echo_idx < body.index("exec 2>&3 || true")
	assert "[^abcdefghijklmnopqrstuvwxyz0123456789_]" in body
	assert 'commit_result_guard="unhandled"' in body
	assert body.rstrip().splitlines()[-1].strip() == 'exit "${exit_code}"'


def test_pinned_error_texts_unchanged() -> None:
	text = SCRIPT.read_text(encoding="utf-8")
	for literal in PINNED_ERROR_LITERALS:
		assert literal in text, literal


def test_guard_name_assigned_only_in_commit_script() -> None:
	for path in (REPO_ROOT / "scripts").rglob("*"):
		if not path.is_file() or path == SCRIPT:
			continue
		try:
			content = path.read_text(encoding="utf-8")
		except (UnicodeDecodeError, OSError):
			continue
		assert "IMPLEMENT_COMMIT_GUARD=" not in content, str(path)


def _isolated_env(extra: dict[str, str], cwd: Path) -> dict[str, str]:
	env = os.environ.copy()
	for key in ("BASH_ENV", "ENV", "WORKSPACE_PATH", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
		env.pop(key, None)
	for key in list(env):
		if key.startswith("IMPLEMENT_COMMIT_") or key in ("HEAL_ROUTE", "HEAL_SCOPE_FILE", "FETCHED_MANIFEST", "STAGED_SUPPORT_LEDGER", "STAGED_SUPPORT_BASE_DIR"):
			env.pop(key, None)
	env.update(extra)
	env["PWD"] = str(cwd)
	env.pop("OLDPWD", None)
	return env


def _git(cmd: list[str], cwd: Path) -> None:
	subprocess.run(cmd, cwd=str(cwd), env=_isolated_env({}, cwd), check=True, capture_output=True, text=True)


def _repo_with_script(tmp_path: Path) -> Path:
	repo = tmp_path / "repo"
	repo.mkdir()
	_git(["git", "init"], repo)
	_git(["git", "config", "user.name", "tests"], repo)
	_git(["git", "config", "user.email", "tests@example.com"], repo)
	(repo / "README.md").write_text("test\n", encoding="utf-8")
	(repo / "scripts").mkdir()
	shutil.copy2(SCRIPT, repo / "scripts" / "implement_commit_changes.sh")
	_git(["git", "add", "README.md", "scripts/implement_commit_changes.sh"], repo)
	_git(["git", "commit", "-m", "init"], repo)
	return repo


def _run(repo: Path, tmp_path: Path, extra: dict[str, str]) -> subprocess.CompletedProcess[str]:
	runtime_dir = tmp_path / "runtime"
	runtime_dir.mkdir(exist_ok=True)
	base = {
		"GITHUB_OUTPUT": str(tmp_path / "github_output.txt"),
		"GITHUB_REPOSITORY": "owner/repo",
		"ISSUE_NUMBER": "11327",
		"RUNTIME_DIR": str(runtime_dir),
		"SERENA_PROJECT_BOOTSTRAP_HASH": "",
		"SERENA_PROJECT_PREEXISTED": "false",
		"TMPDIR": str(runtime_dir),
		# A spoofed inherited value must be overwritten by the script.
		"IMPLEMENT_COMMIT_GUARD": "evil\n::error::x",
	}
	base.update(extra)
	return subprocess.run(
		["bash", "scripts/implement_commit_changes.sh"],
		cwd=str(repo),
		env=_isolated_env(base, repo),
		text=True,
		capture_output=True,
		timeout=60,
		check=False,
	)


def test_refusal_reports_guard_class() -> None:
	with tempfile.TemporaryDirectory(prefix="test_commit_result_refused_") as td:
		tmp_path = Path(td)
		repo = _repo_with_script(tmp_path)
		manifest = tmp_path / "fetched_manifest.txt"
		manifest.write_text("../outside.txt\n", encoding="utf-8")
		proc = _run(repo, tmp_path, {"FETCHED_MANIFEST": str(manifest)})
		assert proc.returncode == 1, proc.stdout + proc.stderr
		assert RESULT_RE.findall(proc.stdout) == [("refused", "1", "unsafe_fetched_manifest")], proc.stdout
		assert "::error::x" not in proc.stdout


def test_clean_worktree_reports_ok() -> None:
	with tempfile.TemporaryDirectory(prefix="test_commit_result_ok_") as td:
		tmp_path = Path(td)
		repo = _repo_with_script(tmp_path)
		proc = _run(repo, tmp_path, {})
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert RESULT_RE.findall(proc.stdout) == [("ok", "0", "none")], proc.stdout
		assert "did_commit=false" in (tmp_path / "github_output.txt").read_text(encoding="utf-8")


def test_set_e_failure_reports_unhandled() -> None:
	with tempfile.TemporaryDirectory(prefix="test_commit_result_unhandled_") as td:
		tmp_path = Path(td)
		repo = _repo_with_script(tmp_path)
		proc = _run(repo, tmp_path, {"GITHUB_OUTPUT": str(tmp_path / "missing-dir" / "out.txt")})
		assert proc.returncode != 0, proc.stdout + proc.stderr
		results = RESULT_RE.findall(proc.stdout)
		assert results == [("refused", str(proc.returncode), "unhandled")], proc.stdout


def test_pre_trap_heal_scope_refusal_emits_no_line() -> None:
	with tempfile.TemporaryDirectory(prefix="test_commit_result_heal_") as td:
		tmp_path = Path(td)
		repo = _repo_with_script(tmp_path)
		proc = _run(repo, tmp_path, {"HEAL_ROUTE": "true", "HEAL_SCOPE_FILE": str(tmp_path / "missing-scope.txt")})
		assert proc.returncode == 1, proc.stdout + proc.stderr
		assert "IMPLEMENT_COMMIT_RESULT" not in proc.stdout
		assert "Verified heal scope missing; refusing commit." in proc.stderr
