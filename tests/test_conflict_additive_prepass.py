#!/usr/bin/env python3
"""Deterministic additive pre-pass in the conflict-resolver prepare step (#11513).

Background
==========

Integration conflicts where both sides only appended (a README paragraph or
row, new tests at the end of a test file) spent the integration resolver's
attempt budget, and the projects stayed stuck until a person merged by hand
(project 11258, project 10453 / PR 10511). ``scripts/review_conflict_prepare.sh``
now resolves those hunks on the trusted runner before the model: a strict
prefix extension keeps the longer side, a hunk with an empty base keeps the
default branch's lines then the PR's. Any other hunk leaves the whole file
unmerged, so the model path is unchanged. When a test file was resolved and
nothing else is left, the shared pre-push test gate runs; a PR-caused failure
restores the test file to unmerged. These tests run the live shell regions of
the prepare script against real conflicted ``git merge --no-commit`` scratch
repositories, with a stubbed gate step.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PREPARE = REPO_ROOT / "scripts" / "review_conflict_prepare.sh"

PROJECT_BRANCH = "orchestrator/project-576"
PR_BRANCH = "ai/issue-615"
MARK = "<" * 41

STUB_GATE = """#!/usr/bin/env bash
case "$1" in
  mode) echo "${STUB_GATE_MODE:-repair}" ;;
  gate)
    shift
    while [ $# -gt 0 ]; do
      case "$1" in
        --worktree) printf '%s\\n' "$2" > "${STUB_GATE_LOG}" ;;
      esac
      shift
    done
    git diff --name-only HEAD >> "${STUB_GATE_LOG}" 2>/dev/null || true
    echo "${STUB_GATE_STATUS:-pass 0 0}"
    ;;
esac
"""


def _prepare_text() -> str:
	return PREPARE.read_text(encoding="utf-8")


def _union_region(text: str) -> str:
	start = text.index('MANIFEST_UNION_PATH=".ai/.workspace_source_manifest.txt"')
	end = text.index("# When the allowlist is empty there is nothing for Codex to", start)
	region = text[start:end]
	assert "# >>> additive pre-pass (issue #11513)" in region and "# <<< additive pre-pass" in region
	return region


def _fallthrough_region(text: str) -> str:
	start = text.index('_det_commit_label="${_det_commit_label:-Manifest union-merge}"\n')
	end = text.index("# The stderr file is no longer needed past this point", start)
	return text[start:end]


def _fingerprint_and_deferred_block(text: str) -> str:
	start = text.index("# Fingerprint-violation expansion of the resolver working set.")
	end = text.index('CONFLICT_RESOLVER_SEMBLE_QUERY_FILE="${CONFLICT_RESOLVER_SEMBLE_QUERY_FILE:-', start)
	return text[start:end]


def _env() -> dict[str, str]:
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "BASH_ENV"}
	for name in ("CONFLICT_ADDITIVE_PREPASS_ENABLED", "CONFLICT_GITLEAKSIGNORE_UNION_ENABLED", "CONFLICT_MANIFEST_UNION_ENABLED",
			"TARGET_BRANCH", "HEAD_REF", "PR_NUMBER", "STUB_GATE_STATUS", "STUB_GATE_MODE"):
		env.pop(name, None)
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	return env


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
	return subprocess.run(["git", *args], cwd=repo, env=_env(), check=check, text=True, capture_output=True)


def _write(repo: Path, rel: str, text: str, executable: bool = False) -> None:
	path = repo / rel
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")
	if executable:
		path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _make_conflict(repo: Path, files: dict[str, tuple[str | None, str, str]], *, head: str = PR_BRANCH, executable: bool = False) -> None:
	"""Leave ``repo`` on ``head`` mid-merge of ``main``; files maps path -> (base, ours, theirs)."""
	_git(repo, "init", "-q", "-b", "main")
	_git(repo, "config", "user.name", "t")
	_git(repo, "config", "user.email", "t@t")
	_git(repo, "config", "core.fileMode", "true")
	_write(repo, "other.txt", "base\n")
	for rel, (base, _ours, _theirs) in files.items():
		if base is not None:
			_write(repo, rel, base, executable)
	_git(repo, "add", "-A")
	_git(repo, "commit", "-qm", "base")
	_git(repo, "checkout", "-q", "-b", head)
	for rel, (_base, ours, _theirs) in files.items():
		_write(repo, rel, ours, executable)
	_git(repo, "add", "-A")
	_git(repo, "commit", "-qm", "ours")
	_git(repo, "checkout", "-q", "main")
	for rel, (_base, _ours, theirs) in files.items():
		_write(repo, rel, theirs, executable)
	_git(repo, "add", "-A")
	_git(repo, "commit", "-qm", "theirs")
	_git(repo, "checkout", "-q", head)
	merge = _git(repo, "merge", "--no-commit", "--no-ff", "main", check=False)
	assert merge.returncode != 0, "fixture must produce a conflicted merge"
	for rel in files:
		assert _git(repo, "ls-files", "-u", "--", rel).stdout.strip(), f"{rel} must be unmerged"


def _run(repo: Path, tmp: Path, *, head: str = PR_BRANCH, switch: str | None = None, gate_status: str = "pass 0 0",
		gate_mode: str = "repair") -> tuple[subprocess.CompletedProcess[str], Path]:
	runtime_dir = tmp / "runtime"
	runtime_dir.mkdir()
	github_env = tmp / "github.env"
	stash = tmp / "stash"
	stash.mkdir()
	stub_dir = tmp / "support"
	stub_dir.mkdir()
	(stub_dir / "review_autofix_step_prepush_test_gate.sh").write_text(STUB_GATE, encoding="utf-8")
	allowlist = runtime_dir / "resolver_unmerged_allowlist.txt"
	fp_file = runtime_dir / "integration_fingerprints.json"
	fp_file.write_text(json.dumps({
		"1500": {"issue": 1500, "pr": 1501, "must_contain": [{"file": "other.txt", "regex": "^base$"}], "must_not_contain": []},
	}), encoding="utf-8")
	text = _prepare_text()
	integration = head.startswith("orchestrator/project-")
	script = f"""set -euo pipefail
RUNTIME_DIR={runtime_dir!s}
GITHUB_ENV={github_env!s}
RESOLVE_STASH={stash!s}
_merge_stderr_file="$(mktemp)"
_merge_exit=1
IS_WORKFLOW_SOURCE_REPO=true
HEAD_REF={head}
TARGET_BRANCH={head}
BASE_BRANCH=main
PR_NUMBER=585
SUPPORT_SCRIPTS_DIR={stub_dir!s}
RESOLVER_ALLOWLIST_FILE={allowlist!s}
RESOLVER_FINGERPRINT_ONLY_PATHS_FILE={runtime_dir / "resolver_fingerprint_only_paths.txt"!s}
git diff --name-only --diff-filter=U | sort -u > "${{RESOLVER_ALLOWLIST_FILE}}"
_resolver_allowlist_count="$(wc -l < "${{RESOLVER_ALLOWLIST_FILE}}" | tr -d '[:space:]')"
_ff_defer_commit=false
_ghm_resolved=false
_ghm_resolved_paths=""
_ghm_defer_commit=false
GUARD_HOOK_LIVE_PATH=.claude/hooks/session-start.sh
_ai_resolved=false
_ai_defer_commit=false
{_union_region(text)}
{_fallthrough_region(text)}
CONFLICTED_FILES_RAW="$(git diff --name-only --diff-filter=U 2>/dev/null || true)"
IS_INTEGRATION_SYNC={"true" if integration else "false"}
INTEGRATION_FINGERPRINTS_FILE={fp_file!s}
SUPPORT_SCRIPTS_DIR={REPO_ROOT / "scripts"!s}
{_fingerprint_and_deferred_block(text)}
echo "AP_RESOLVED=${{_ap_resolved}}"
echo "REGION_FELL_THROUGH"
"""
	env = _env()
	env["STUB_GATE_LOG"] = str(tmp / "gate.log")
	env["STUB_GATE_STATUS"] = gate_status
	env["STUB_GATE_MODE"] = gate_mode
	# The prepare script's bare `mktemp`/`mktemp -d` honour TMPDIR; keep them in
	# the test's scratch dir so a full shared /tmp (ENOSPC on write) cannot turn
	# every staged file into reason=unreadable.
	scratch_tmpdir = tmp / "tmpdir"
	scratch_tmpdir.mkdir(exist_ok=True)
	env["TMPDIR"] = str(scratch_tmpdir)
	if switch is not None:
		env["CONFLICT_ADDITIVE_PREPASS_ENABLED"] = switch
	result = subprocess.run(["bash", "-c", script], cwd=repo, env=env, text=True, capture_output=True)
	return result, runtime_dir


def _lines(out: str) -> list[str]:
	return [line for line in out.splitlines() if line.startswith("CONFLICT_RESOLVER_ADDITIVE_PREPASS ")]


def _unmerged(repo: Path, rel: str) -> bool:
	return bool(_git(repo, "ls-files", "-u", "--", rel).stdout.strip())


TEST_BASE = "def test_a():\n\tassert True\n"
TEST_OURS = TEST_BASE + "\n\ndef test_ours():\n\tassert 1\n"
TEST_THEIRS = TEST_BASE + "\n\ndef test_theirs():\n\tassert 2\n"
README_BASE = "# Title\n\nIntro line.\n\nTail paragraph.\n"
README_OURS = "# Title\n\nIntro line. More detail.\n\nTail paragraph.\n"
README_THEIRS = "# Title\n\nIntro line. More detail. Even more.\n\nTail paragraph.\n"


@pytest.fixture()
def scratch(tmp_path: Path) -> tuple[Path, Path]:
	repo = tmp_path / "repo"
	repo.mkdir()
	return repo, tmp_path


def test_both_sides_append_to_a_test_file_keeps_both_base_branch_first(scratch) -> None:
	repo, tmp = scratch
	_make_conflict(repo, {"tests/test_feature.py": (TEST_BASE, TEST_OURS, TEST_THEIRS)})
	result, _ = _run(repo, tmp)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert _lines(out) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=merged reason=additive files=tests/test_feature.py remaining=0 tests=pass word_hunks=0"]
	assert "REGION_FELL_THROUGH" not in out
	merged = _git(repo, "show", "HEAD:tests/test_feature.py").stdout
	assert merged == TEST_BASE + "\n\ndef test_theirs():\n\tassert 2\n" + "\n\ndef test_ours():\n\tassert 1\n"
	assert len(_git(repo, "log", "-1", "--format=%P").stdout.split()) == 2, "must be a two-parent merge commit"
	assert "CONFLICT_RESOLVED=true" in (tmp / "github.env").read_text(encoding="utf-8")
	# The gate saw the merged worktree.
	gate_log = (tmp / "gate.log").read_text(encoding="utf-8").splitlines()
	assert Path(gate_log[0]).resolve() == repo.resolve()
	assert "tests/test_feature.py" in gate_log


def test_readme_strict_prefix_keeps_the_longer_side(scratch) -> None:
	repo, tmp = scratch
	_make_conflict(repo, {"README.md": (README_BASE, README_OURS, README_THEIRS)})
	result, _ = _run(repo, tmp)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert _lines(out) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=merged reason=additive files=README.md remaining=0 tests=none word_hunks=0"]
	assert _git(repo, "show", "HEAD:README.md").stdout == README_THEIRS
	assert not (tmp / "gate.log").exists(), "a document-only merge runs no test gate"


def test_readme_rows_added_on_both_sides_are_both_kept(scratch) -> None:
	repo, tmp = scratch
	base = "| a | 1 |\n"
	_make_conflict(repo, {"docs/table.md": (base, base + "| ours | 2 |\n", base + "| theirs | 3 |\n")})
	result, _ = _run(repo, tmp)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _git(repo, "show", "HEAD:docs/table.md").stdout == base + "| theirs | 3 |\n| ours | 2 |\n"


def test_prefix_shape_that_deletes_base_text_is_not_additive(scratch) -> None:
	repo, tmp = scratch
	base = "# T\n\nIntro line words.\n"
	_make_conflict(repo, {"README.md": (base, "# T\n\nIntro\n", "# T\n\nIntro line words and more.\n")})
	result, runtime_dir = _run(repo, tmp)
	out = result.stdout + result.stderr
	assert _lines(out) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=skip reason=not_additive files=none remaining=1 tests=none word_hunks=0"]
	assert _unmerged(repo, "README.md")
	assert "README.md" in (runtime_dir / "resolver_unmerged_allowlist.txt").read_text(encoding="utf-8").splitlines()


def test_word_extension_without_boundary_is_not_additive(scratch) -> None:
	repo, tmp = scratch
	_make_conflict(repo, {"README.md": ("# T\n", "# T\nValue 1\n", "# T\nValue 10\n")})
	result, _ = _run(repo, tmp)
	out = result.stdout + result.stderr
	# Base is empty in the hunk, so both lines are kept (never the longer one alone).
	assert result.returncode == 0, out
	assert _git(repo, "show", "HEAD:README.md").stdout == "# T\nValue 10\nValue 1\n"


def test_word_extension_without_boundary_over_a_non_empty_base_is_not_additive(scratch) -> None:
	repo, tmp = scratch
	_make_conflict(repo, {"README.md": ("# T\nValue\n", "# T\nValue 1\n", "# T\nValue 10\n")})
	result, _ = _run(repo, tmp)
	out = result.stdout + result.stderr
	assert _lines(out) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=skip reason=not_additive files=none remaining=1 tests=none word_hunks=0"]
	assert _unmerged(repo, "README.md")


@pytest.mark.parametrize(("ours", "theirs"), [
	# Both sides appended the same line, then a different one.
	("# T\n| shared |\n| ours |\n", "# T\n| shared |\n| theirs |\n"),
	# A prefix extension refused only by the blank-line rule.
	("# T\nA\n", "# T\nA\n\nB\n"),
	# Different first lines, then a shared later line.
	("# T\ny\ns\n", "# T\nx\ns\n"),
])
def test_append_hunks_that_would_repeat_a_shared_line_go_to_the_model(scratch, ours: str, theirs: str) -> None:
	repo, tmp = scratch
	_make_conflict(repo, {"README.md": ("# T\n", ours, theirs)})
	result, _ = _run(repo, tmp)
	out = result.stdout + result.stderr
	assert _lines(out) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=skip reason=not_additive files=none remaining=1 tests=none word_hunks=0"]
	assert _unmerged(repo, "README.md")


def test_add_add_file_is_left_to_the_model(scratch) -> None:
	repo, tmp = scratch
	_make_conflict(repo, {"tests/test_new.py": (None, "import os\n\ndef test_ours():\n\tassert 1\n", "import os\n\ndef test_theirs():\n\tassert 2\n")})
	stages = sorted({line.split()[2] for line in _git(repo, "ls-files", "-u", "-s", "--", "tests/test_new.py").stdout.splitlines()})
	assert stages == ["2", "3"]
	result, _ = _run(repo, tmp)
	out = result.stdout + result.stderr
	assert _lines(out) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=skip reason=stage_shape files=none remaining=1 tests=none word_hunks=0"]
	assert _unmerged(repo, "tests/test_new.py")


def test_non_additive_same_line_edit_goes_to_the_model_unchanged(scratch) -> None:
	repo, tmp = scratch
	_make_conflict(repo, {"README.md": ("Value one.\n", "Value two.\n", "Value three.\n")})
	result, runtime_dir = _run(repo, tmp)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert _lines(out) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=skip reason=not_additive files=none remaining=1 tests=none word_hunks=0"]
	assert "REGION_FELL_THROUGH" in out and "AP_RESOLVED=false" in out
	assert _unmerged(repo, "README.md")
	assert (runtime_dir / "resolver_unmerged_allowlist.txt").read_text(encoding="utf-8").splitlines() == ["README.md"]
	# The worktree still holds the conflict for the model.
	assert "<<<<<<<" in (repo / "README.md").read_text(encoding="utf-8")


def test_mixed_set_is_partial_with_only_the_readme_staged(scratch) -> None:
	repo, tmp = scratch
	_make_conflict(repo, {
		"README.md": (README_BASE, README_OURS, README_THEIRS),
		"scripts/run.sh": ("echo base\n", "echo ours\n", "echo theirs\n"),
	})
	result, runtime_dir = _run(repo, tmp)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert _lines(out) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=partial reason=additive files=README.md remaining=1 tests=none word_hunks=0"]
	assert not _unmerged(repo, "README.md") and _unmerged(repo, "scripts/run.sh")
	assert _git(repo, "show", ":0:README.md").stdout == README_THEIRS
	assert (runtime_dir / "resolver_unmerged_allowlist.txt").read_text(encoding="utf-8").splitlines() == ["scripts/run.sh"]
	assert "REGION_FELL_THROUGH" in out and not (tmp / "gate.log").exists()


@pytest.mark.parametrize(("status", "mode", "state"), [("fail 1 0", "repair", "fail"), ("unverified 0 0", "repair", "unverified"), ("pass 0 0", "off", "unverified")])
def test_gate_refusal_restores_the_test_file_to_unmerged(scratch, status: str, mode: str, state: str) -> None:
	repo, tmp = scratch
	_make_conflict(repo, {
		"README.md": (README_BASE, README_OURS, README_THEIRS),
		"tests/test_feature.py": (TEST_BASE, TEST_OURS, TEST_THEIRS),
	})
	result, runtime_dir = _run(repo, tmp, gate_status=status, gate_mode=mode)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert _lines(out) == [f"CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=reverted reason=tests_{state} files=README.md remaining=1 tests={state} word_hunks=0"]
	assert _unmerged(repo, "tests/test_feature.py") and not _unmerged(repo, "README.md")
	assert (runtime_dir / "resolver_unmerged_allowlist.txt").read_text(encoding="utf-8").splitlines() == ["tests/test_feature.py"]
	assert "<<<<<<<" in (repo / "tests/test_feature.py").read_text(encoding="utf-8")
	assert "REGION_FELL_THROUGH" in out


def test_gate_fail_with_only_inherited_failures_keeps_the_resolution(scratch) -> None:
	repo, tmp = scratch
	_make_conflict(repo, {"tests/test_feature.py": (TEST_BASE, TEST_OURS, TEST_THEIRS)})
	result, _ = _run(repo, tmp, gate_status="fail 0 3")
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert "outcome=merged" in _lines(out)[0] and "tests=pass" in _lines(out)[0]


@pytest.mark.parametrize(("switch", "reason"), [("false", "disabled"), ("FALSE", "disabled"), ("maybe", "switch_invalid")])
def test_switch_off_skips_the_pre_pass(scratch, switch: str, reason: str) -> None:
	repo, tmp = scratch
	_make_conflict(repo, {"README.md": (README_BASE, README_OURS, README_THEIRS)})
	result, _ = _run(repo, tmp, switch=switch)
	out = result.stdout + result.stderr
	assert _lines(out) == [f"CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=skip reason={reason} files=none remaining=1 tests=none word_hunks=0"]
	assert _unmerged(repo, "README.md")
	assert ("::warning::Additive pre-pass" in out) is (reason == "switch_invalid")


def test_marker_collision_is_skipped(scratch) -> None:
	repo, tmp = scratch
	base = f"# T\n{MARK} quoted\n"
	_make_conflict(repo, {"README.md": (base, base + "ours\n", base + "theirs\n")})
	result, _ = _run(repo, tmp)
	assert "outcome=skip reason=marker_collision" in _lines(result.stdout + result.stderr)[0]
	assert _unmerged(repo, "README.md")


def test_non_regular_mode_is_skipped(scratch) -> None:
	repo, tmp = scratch
	_make_conflict(repo, {"README.md": (README_BASE, README_OURS, README_THEIRS)}, executable=True)
	assert "100755" in _git(repo, "ls-files", "-u", "--", "README.md").stdout
	result, _ = _run(repo, tmp)
	assert "outcome=skip reason=not_regular" in _lines(result.stdout + result.stderr)[0]
	assert _unmerged(repo, "README.md")


@pytest.mark.parametrize("rel", [".github/workflows/notes.md", "agents.d/1-x.md", "changelog.d/1-x.md", "prompts/sub/notes.txt", "prompts/notes.json", "agents.md", ".notes.md", "src/feature.py"])
def test_ineligible_paths_are_left_to_the_model(scratch, rel: str) -> None:
	repo, tmp = scratch
	_make_conflict(repo, {rel: ("base\n", "base\nours\n", "base\ntheirs\n")})
	result, _ = _run(repo, tmp)
	assert _lines(result.stdout + result.stderr) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=skip reason=no_eligible files=none remaining=1 tests=none word_hunks=0"]
	assert _unmerged(repo, rel)


def test_integration_branch_defers_the_commit_to_the_fingerprint_check(scratch) -> None:
	repo, tmp = scratch
	_make_conflict(repo, {"README.md": (README_BASE, README_OURS, README_THEIRS)}, head=PROJECT_BRANCH)
	result, _ = _run(repo, tmp, head=PROJECT_BRANCH)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert "Additive pre-pass: integration-sync branch; deferring the merge commit" in out
	assert "Additive pre-pass: integration fingerprints verified on the merged tree" in out
	assert "REGION_FELL_THROUGH" not in out
	assert _git(repo, "log", "-1", "--format=%s").stdout.strip() == "[ai-merge-resolve] resolve merge conflicts"
	assert _git(repo, "show", "HEAD:README.md").stdout == README_THEIRS


def test_prepare_wires_the_switch_and_the_deferral() -> None:
	text = _prepare_text()
	assert '[ "${_ap_resolved:-false}" != "true" ]' in _fallthrough_region(text)
	assert '_det_commit_scope="additive-prepass-only"' in text
	assert '"${_det_commit_scope:-}" = "additive-prepass-only"' in _fingerprint_and_deferred_block(text)
	workflow = (REPO_ROOT / ".github" / "workflows" / "review_autofix.yml").read_text(encoding="utf-8")
	assert "CONFLICT_ADDITIVE_PREPASS_ENABLED: ${{ vars.CONFLICT_ADDITIVE_PREPASS_ENABLED || 'true' }}" in workflow


# --- Changed-line word merge (issue #12884) ---------------------------------

def _words(count: int = 400) -> list[str]:
	return [f"word{i}" for i in range(count)]


def _doc(words: list[str], nl: str = "\n") -> str:
	return f"# Title{nl}{nl}" + " ".join(words) + f"{nl}{nl}Tail paragraph.{nl}"


def _with(words: list[str], edits: dict[int, str]) -> list[str]:
	"""Replace word i by edits[i] (an empty string deletes it)."""
	return [edits.get(i, w) for i, w in enumerate(words) if edits.get(i, w) != ""]


def test_issue_12770_long_line_in_a_document_is_word_merged(scratch) -> None:
	repo, tmp = scratch
	base = _words()
	ours = _with(base, {50: "word50 and the PR clause"})
	theirs = _with(base, {350: "word350 plus the main clause"})
	assert len(" ".join(base)) > 3000
	_make_conflict(repo, {"docs/x.md": (_doc(base), _doc(ours), _doc(theirs))})
	result, runtime_dir = _run(repo, tmp)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert _lines(out) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=merged reason=additive files=docs/x.md remaining=0 tests=none word_hunks=1"]
	merged = _git(repo, "show", "HEAD:docs/x.md").stdout
	assert merged == _doc(_with(base, {50: "word50 and the PR clause", 350: "word350 plus the main clause"}))
	assert merged.count("the PR clause") == 1 and merged.count("the main clause") == 1
	assert len(_git(repo, "log", "-1", "--format=%P").stdout.split()) == 2


@pytest.mark.parametrize("size,merged", [(1048576 + 4096, True), (8388608, False)], ids=["over_1_mib", "over_8_mib"])
def test_pr_12901_document_size_limit(scratch, size: int, merged: bool) -> None:
	# The repository README passed 1 MiB, so the word merge skipped every
	# README conflict with reason=not_text and the resolver stacked the lines.
	repo, tmp = scratch
	base = _words()
	filler = "\n" + ("filler line\n" * (size // 12 + 1))
	ours = _with(base, {50: "word50 and the PR clause"})
	theirs = _with(base, {350: "word350 plus the main clause"})
	_make_conflict(repo, {"README.md": (_doc(base) + filler, _doc(ours) + filler, _doc(theirs) + filler)})
	result, _runtime_dir = _run(repo, tmp)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	if not merged:
		assert _lines(out) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=skip reason=not_text files=none remaining=1 tests=none word_hunks=0"]
		assert _unmerged(repo, "README.md")
		return
	assert _lines(out) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=merged reason=additive files=README.md remaining=0 tests=none word_hunks=1"]
	expected = _doc(_with(base, {50: "word50 and the PR clause", 350: "word350 plus the main clause"})) + filler
	assert _git(repo, "show", "HEAD:README.md").stdout == expected


def test_issue_12770_long_line_in_prompt_and_template_is_word_merged(scratch) -> None:
	repo, tmp = scratch
	base = _words()
	ours = _with(base, {50: "word50 and the PR clause"})
	theirs = _with(base, {350: "word350 plus the main clause"})
	triple = (_doc(base), _doc(ours), _doc(theirs))
	_make_conflict(repo, {"prompts/mode-x.txt": triple, "prompts/_templates/mode-x.txt": triple})
	result, _ = _run(repo, tmp)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert _lines(out) == [
		"CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=merged reason=additive files=prompts/_templates/mode-x.txt,prompts/mode-x.txt remaining=0 tests=none word_hunks=2"
	]
	expected = _doc(_with(base, {50: "word50 and the PR clause", 350: "word350 plus the main clause"}))
	assert _git(repo, "show", "HEAD:prompts/mode-x.txt").stdout == expected
	assert _git(repo, "show", "HEAD:prompts/_templates/mode-x.txt").stdout == expected


@pytest.mark.parametrize(("ours_edit", "theirs_edit"), [
	({10: "X"}, {10: "Y"}),  # overlap
	({10: "X"}, {11: "Y"}),  # touching
	({10: "X"}, {12: "Y"}),  # one word apart
	({10: "X"}, {13: "Y"}),  # two words apart
	({10: "word10 inserted"}, {10: "word10 other"}),  # both insert at the same point
])
def test_close_or_overlapping_edits_go_to_the_model(scratch, ours_edit: dict[int, str], theirs_edit: dict[int, str]) -> None:
	repo, tmp = scratch
	base = _words(60)
	_make_conflict(repo, {"README.md": (_doc(base), _doc(_with(base, ours_edit)), _doc(_with(base, theirs_edit)))})
	result, _ = _run(repo, tmp)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert _lines(out) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=skip reason=not_additive files=none remaining=1 tests=none word_hunks=0"]
	assert _unmerged(repo, "README.md")
	assert "<<<<<<<" in (repo / "README.md").read_text(encoding="utf-8")


def test_one_sided_edit_near_a_shared_edit_goes_to_the_model(scratch) -> None:
	repo, tmp = scratch
	base = _words(60)
	ours = _with(base, {10: "OURS", 12: "SHARED"})
	theirs = _with(base, {12: "SHARED", 40: "THEIRS"})
	_make_conflict(repo, {"README.md": (_doc(base), _doc(ours), _doc(theirs))})
	result, _ = _run(repo, tmp)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert _lines(out) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=skip reason=not_additive files=none remaining=1 tests=none word_hunks=0"]
	assert _unmerged(repo, "README.md")


def test_three_words_apart_is_merged(scratch) -> None:
	repo, tmp = scratch
	base = _words(60)
	_make_conflict(repo, {"README.md": (_doc(base), _doc(_with(base, {10: "X"})), _doc(_with(base, {14: "Y"})))})
	result, _ = _run(repo, tmp)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _git(repo, "show", "HEAD:README.md").stdout == _doc(_with(base, {10: "X", 14: "Y"}))


def test_deleted_words_stay_deleted(scratch) -> None:
	repo, tmp = scratch
	base = _words(60)
	_make_conflict(repo, {"README.md": (_doc(base), _doc(_with(base, {5: "", 6: ""})), _doc(_with(base, {30: "THEIRS"})))})
	result, _ = _run(repo, tmp)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	merged = _git(repo, "show", "HEAD:README.md").stdout
	assert merged == _doc(_with(base, {5: "", 6: "", 30: "THEIRS"}))
	assert "word5 " not in merged and "word6 " not in merged


def test_same_insert_on_both_sides_is_kept_once(scratch) -> None:
	repo, tmp = scratch
	base = _words(60)
	ours = _with(base, {5: "word5 shared", 30: "OURS"})
	theirs = _with(base, {5: "word5 shared", 45: "THEIRS"})
	_make_conflict(repo, {"README.md": (_doc(base), _doc(ours), _doc(theirs))})
	result, _ = _run(repo, tmp)
	assert result.returncode == 0, result.stdout + result.stderr
	merged = _git(repo, "show", "HEAD:README.md").stdout
	assert merged == _doc(_with(base, {5: "word5 shared", 30: "OURS", 45: "THEIRS"}))
	assert merged.count("shared") == 1


def test_changed_line_count_goes_to_the_model(scratch) -> None:
	repo, tmp = scratch
	base = "# T\n\nalpha beta gamma delta epsilon zeta\neta theta iota kappa lambda mu\n"
	ours = "# T\n\nalpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu\n"
	theirs = "# T\n\nalpha beta gamma delta epsilon zeta\neta theta iota kappa lambda MU\n"
	_make_conflict(repo, {"README.md": (base, ours, theirs)})
	result, _ = _run(repo, tmp)
	assert _lines(result.stdout + result.stderr) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=skip reason=not_additive files=none remaining=1 tests=none word_hunks=0"]
	assert _unmerged(repo, "README.md")


def test_windows_line_ends_and_white_space_edits_are_kept(scratch) -> None:
	repo, tmp = scratch
	base = _words(60)
	base_text = _doc(base, "\r\n")
	ours_text = base_text.replace("word10 word11", "word10  word11")
	theirs_text = _doc(_with(base, {40: "THEIRS"}), "\r\n")
	_make_conflict(repo, {"README.md": (base_text, ours_text, theirs_text)})
	result, _ = _run(repo, tmp)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert "word_hunks=1" in _lines(out)[0]
	merged = subprocess.run(["git", "show", "HEAD:README.md"], cwd=repo, env=_env(), check=True, capture_output=True).stdout
	assert merged == theirs_text.replace("word10 word11", "word10  word11").encode("utf-8")
	assert merged.count(b"\r\n") == base_text.count("\r\n")


def test_one_mergeable_and_one_overlapping_hunk_leaves_the_file_unmerged(scratch) -> None:
	repo, tmp = scratch
	first, second = _words(60), [f"other{i}" for i in range(60)]
	def doc(a, b):
		return "# T\n\n" + " ".join(a) + "\n\nMiddle.\n\nMore.\n\nText.\n\n" + " ".join(b) + "\n"
	_make_conflict(repo, {"README.md": (
		doc(first, second),
		doc(_with(first, {5: "OURS"}), _with(second, {20: "OURS"})),
		doc(_with(first, {40: "THEIRS"}), _with(second, {20: "THEIRS"})),
	)})
	result, _ = _run(repo, tmp)
	assert _lines(result.stdout + result.stderr) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=skip reason=not_additive files=none remaining=1 tests=none word_hunks=0"]
	assert _unmerged(repo, "README.md")


def test_prompt_append_only_conflict_goes_to_the_model(scratch) -> None:
	repo, tmp = scratch
	_make_conflict(repo, {"prompts/notes.txt": ("base\n", "base\nours\n", "base\ntheirs\n")})
	result, _ = _run(repo, tmp)
	assert _lines(result.stdout + result.stderr) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=skip reason=not_additive files=none remaining=1 tests=none word_hunks=0"]
	assert _unmerged(repo, "prompts/notes.txt")


def test_prompt_twin_left_over_restores_both_to_unmerged(scratch) -> None:
	repo, tmp = scratch
	base = _words(60)
	mergeable = (_doc(base), _doc(_with(base, {5: "OURS"})), _doc(_with(base, {40: "THEIRS"})))
	overlapping = (_doc(base), _doc(_with(base, {5: "OURS"})), _doc(_with(base, {5: "THEIRS"})))
	_make_conflict(repo, {"prompts/mode-x.txt": mergeable, "prompts/_templates/mode-x.txt": overlapping})
	result, runtime_dir = _run(repo, tmp)
	out = result.stdout + result.stderr
	assert result.returncode == 0, out
	assert "Additive pre-pass: prompts/mode-x.txt restored to unmerged; its twin prompts/_templates/mode-x.txt is left to the model." in out
	assert _lines(out) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=skip reason=not_additive files=none remaining=2 tests=none word_hunks=0"]
	assert _unmerged(repo, "prompts/mode-x.txt") and _unmerged(repo, "prompts/_templates/mode-x.txt")
	assert (runtime_dir / "resolver_unmerged_allowlist.txt").read_text(encoding="utf-8").splitlines() == [
		"prompts/_templates/mode-x.txt", "prompts/mode-x.txt",
	]
	assert "<<<<<<<" in (repo / "prompts/mode-x.txt").read_text(encoding="utf-8")
	assert "REGION_FELL_THROUGH" in out


def test_switch_off_skips_the_word_merge(scratch) -> None:
	repo, tmp = scratch
	base = _words()
	_make_conflict(repo, {"docs/x.md": (_doc(base), _doc(_with(base, {50: "OURS"})), _doc(_with(base, {350: "THEIRS"})))})
	result, _ = _run(repo, tmp, switch="false")
	assert _lines(result.stdout + result.stderr) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=skip reason=disabled files=none remaining=1 tests=none word_hunks=0"]
	assert _unmerged(repo, "docs/x.md")


def test_test_files_never_get_the_word_merge(scratch) -> None:
	repo, tmp = scratch
	base = "def test_a():\n\tassert " + " and ".join(f"v{i}" for i in range(30)) + "\n"
	_make_conflict(repo, {"tests/test_feature.py": (base, base.replace("v2 ", "w2 "), base.replace("v25 ", "w25 "))})
	result, _ = _run(repo, tmp)
	assert _lines(result.stdout + result.stderr) == ["CONFLICT_RESOLVER_ADDITIVE_PREPASS pr=585 outcome=skip reason=not_additive files=none remaining=1 tests=none word_hunks=0"]
	assert _unmerged(repo, "tests/test_feature.py")
