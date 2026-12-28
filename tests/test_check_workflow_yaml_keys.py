#!/usr/bin/env python3
"""Tests of scripts/check_workflow_yaml_keys.py and of the `workflow_yaml_keys`
step of `.github/workflows/pr-checks.yml` (issue #12392).

On 2026-12-28 the merge of PR #12374 with `main` gave a checkout step of
`ci.yml` the key `timeout-minutes` twice: two additions on different lines
that git merged without a conflict. GitHub then started no job and reported
no check. The step must fail `pr-body-lint` on such a merged tree.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "check_workflow_yaml_keys.py"
PR_CHECKS_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "pr-checks.yml"
STEP_ID = "workflow_yaml_keys"
SCRIPT_REF = "scripts/check_workflow_yaml_keys.py"


def _load_module():
	spec = importlib.util.spec_from_file_location("check_workflow_yaml_keys", SCRIPT)
	module = importlib.util.module_from_spec(spec)
	sys.dont_write_bytecode = True
	# dataclasses resolves annotations through sys.modules.
	sys.modules[spec.name] = module
	spec.loader.exec_module(module)
	return module


MODULE = _load_module()


def _run_script(*paths: str) -> subprocess.CompletedProcess:
	env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
	return subprocess.run(
		[sys.executable, str(SCRIPT), "--", *paths],
		env=env, capture_output=True, text=True, timeout=60, check=False,
	)


def _write(directory: Path, name: str, text: str) -> str:
	path = directory / name
	path.write_text(text, encoding="utf-8")
	return str(path)


VALID_WORKFLOW = """\
name: CI
on:
  push:
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout
        uses: actions/checkout@v4
        timeout-minutes: 5
"""

DUPLICATE_STEP_KEY = """\
name: CI
on:
  push:
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout
        timeout-minutes: 5
        uses: actions/checkout@v4
        timeout-minutes: 15
"""


def test_valid_file_is_ok() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		path = _write(Path(tmp), "ok.yml", VALID_WORKFLOW)
		result = _run_script(path)
		assert result.returncode == 0, result.stdout + result.stderr
		assert result.stdout.strip() == f"WORKFLOW_YAML_KEYS file={path} outcome=ok key=- line=0"
		assert "::error" not in result.stdout


def test_duplicate_key_in_a_step() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		path = _write(Path(tmp), "dup.yml", DUPLICATE_STEP_KEY)
		result = _run_script(path)
		assert result.returncode == 1, result.stdout
		assert f"WORKFLOW_YAML_KEYS file={path} outcome=duplicate_key key=timeout-minutes line=11" in result.stdout
		(annotation,) = [line for line in result.stdout.splitlines() if line.startswith("::error")]
		assert annotation.startswith(f"::error file={path},line=11,title=Workflow YAML check (not the PR-body lint)::")
		assert "line 9 and line 11" in annotation
		assert "Each side can be valid on its own" in annotation
		assert "Merge the base branch into this branch and keep one of the two keys" in annotation


def test_duplicate_top_level_key() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		path = _write(Path(tmp), "top.yml", "on: push\njobs: {}\nname: x\njobs: {}\n")
		finding = MODULE.check_file(path)
		assert (finding.outcome, finding.key, finding.line, finding.first_line) == ("duplicate_key", "jobs", 4, 2)


def test_quoted_and_plain_key_are_the_same_key() -> None:
	"""GitHub reads keys as strings: `on` and `"on"` collide, and YAML 1.1
	bool coercion of `on` must not hide it (or collide with `true`)."""
	with tempfile.TemporaryDirectory() as tmp:
		path = _write(Path(tmp), "on.yml", 'on: push\n"on": pull_request\n')
		assert MODULE.check_file(path).outcome == "duplicate_key"
		path = _write(Path(tmp), "bool.yml", "on: push\ntrue: 1\n")
		assert MODULE.check_file(path).outcome == "ok"


def test_unparseable_file_reports_the_line_and_no_snippet() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		path = _write(Path(tmp), "tab.yml", "jobs:\n  build:\n\tSECRETLIKE_TEXT: 1\n")
		result = _run_script(path)
		assert result.returncode == 1
		assert f"WORKFLOW_YAML_KEYS file={path} outcome=parse_error key=- line=3" in result.stdout
		assert "SECRETLIKE_TEXT" not in result.stdout + result.stderr, "no snippet of the file is echoed"
		assert "not valid YAML" in result.stdout


def test_empty_and_multi_document_files_are_parse_errors() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		assert MODULE.check_file(_write(Path(tmp), "empty.yml", "# only a comment\n")).outcome == "parse_error"
		assert MODULE.check_file(_write(Path(tmp), "multi.yml", "a: 1\n---\nb: 2\n")).outcome == "parse_error"


def test_anchors_and_merge_keys_resolve_normally() -> None:
	text = """\
defaults: &defaults
  timeout-minutes: 5
  runs-on: ubuntu-latest
jobs:
  a:
    <<: *defaults
    timeout-minutes: 10
  b:
    <<: [*defaults]
    runs-on: other
  c: *defaults
"""
	with tempfile.TemporaryDirectory() as tmp:
		assert MODULE.check_file(_write(Path(tmp), "merge.yml", text)).outcome == "ok"
		bad = text.replace("  runs-on: ubuntu-latest\n", "  runs-on: ubuntu-latest\n  timeout-minutes: 7\n", 1)
		finding = MODULE.check_file(_write(Path(tmp), "merge_bad.yml", bad))
		assert (finding.outcome, finding.key) == ("duplicate_key", "timeout-minutes")


def test_two_merge_keys_in_one_mapping_are_a_duplicate() -> None:
	text = "a: &a\n  x: 1\nb: &b\n  y: 2\nc:\n  <<: *a\n  <<: *b\n"
	with tempfile.TemporaryDirectory() as tmp:
		finding = MODULE.check_file(_write(Path(tmp), "two_merges.yml", text))
		assert (finding.outcome, finding.key, finding.line, finding.first_line) == ("duplicate_key", "<<", 7, 6)


def test_unsafe_tags_are_not_constructed() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		path = _write(Path(tmp), "unsafe.yml", "a: !!python/object/apply:os.system ['true']\n")
		assert MODULE.check_file(path).outcome == "parse_error"


def test_symlink_is_refused_without_reading_the_target() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		target = _write(Path(tmp), "target.yml", "TARGET_CONTENT: [\n")
		link = Path(tmp) / "link.yml"
		link.symlink_to(target)
		result = _run_script(str(link))
		assert result.returncode == 1
		assert "outcome=parse_error" in result.stdout
		assert "not a regular file" in result.stdout
		assert "TARGET_CONTENT" not in result.stdout


def test_crafted_key_cannot_start_a_workflow_command() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		path = _write(Path(tmp), "inject.yml", '"x\\n::warning::pwned": 1\n"x\\n::warning::pwned": 2\n')
		result = _run_script(path)
		assert result.returncode == 1
		lines = result.stdout.splitlines()
		assert len(lines) == 2, lines
		assert lines[0].startswith("WORKFLOW_YAML_KEYS ") and "outcome=duplicate_key" in lines[0]
		assert lines[1].startswith("::error file=")
		assert not any(line.startswith("::warning") for line in lines)


def test_every_file_is_reported() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		good = _write(Path(tmp), "a.yml", VALID_WORKFLOW)
		bad = _write(Path(tmp), "b.yml", DUPLICATE_STEP_KEY)
		good2 = _write(Path(tmp), "c.yml", VALID_WORKFLOW)
		result = _run_script(good, bad, good2)
		assert result.returncode == 1
		log_lines = [line for line in result.stdout.splitlines() if line.startswith("WORKFLOW_YAML_KEYS ")]
		assert [line.split()[1] for line in log_lines] == [f"file={good}", f"file={bad}", f"file={good2}"]


def test_no_arguments_is_a_usage_error() -> None:
	result = subprocess.run(
		[sys.executable, str(SCRIPT)], env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
		capture_output=True, text=True, timeout=60, check=False,
	)
	assert result.returncode == 2


def test_all_repository_workflow_files_pass() -> None:
	paths = sorted([
		*(REPO_ROOT / ".github" / "workflows").glob("*.yml"),
		*(REPO_ROOT / ".github" / "workflows").glob("*.yaml"),
		*(REPO_ROOT / "workflow-templates").glob("*.yml"),
	])
	assert paths
	result = _run_script(*(str(path) for path in paths))
	assert result.returncode == 0, [line for line in result.stdout.splitlines() if "outcome=ok" not in line]


# ---- The step's shell body in a temporary repository ----

def _step() -> dict:
	steps = yaml.safe_load(PR_CHECKS_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["pr-body-lint"]["steps"]
	(step,) = [step for step in steps if step.get("id") == STEP_ID]
	return step


def _git_test_env() -> dict:
	"""No inherited GIT_* variable (a hook exports GIT_DIR), a fixed identity."""
	env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
	env.update({
		"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
		"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
		"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
	})
	return env


def _git(repo_dir: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
	return subprocess.run(
		["git", *args], cwd=repo_dir, env=_git_test_env(),
		capture_output=True, text=True, timeout=60, check=check,
	)


BASE_CI = """\
name: CI
on:
  push:
jobs:
  tests-main-delta:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout
        uses: actions/checkout@v4
        with:
          fetch-depth: 2
      - name: Run
        run: echo hi
"""


def _merge_repo(root: Path, base_change, pr_change) -> Path:
	"""HEAD is the merge commit of `pr-branch` into `main`, as in the
	`pull_request` checkout. Both sides branch from one base commit."""
	repo_dir = root / "repo"
	(repo_dir / ".github" / "workflows").mkdir(parents=True)
	_git(repo_dir, "init", "-q", "-b", "main")
	(repo_dir / ".github" / "workflows" / "ci.yml").write_text(BASE_CI, encoding="utf-8")
	(repo_dir / ".github" / "workflows" / "other.yml").write_text(VALID_WORKFLOW, encoding="utf-8")
	(repo_dir / "README.md").write_text("readme\n", encoding="utf-8")
	_git(repo_dir, "add", "-A")
	_git(repo_dir, "commit", "-q", "-m", "base")
	_git(repo_dir, "checkout", "-q", "-b", "pr-branch")
	pr_change(repo_dir)
	_git(repo_dir, "add", "-A")
	_git(repo_dir, "commit", "-q", "--allow-empty", "-m", "pr")
	_git(repo_dir, "checkout", "-q", "main")
	base_change(repo_dir)
	_git(repo_dir, "add", "-A")
	_git(repo_dir, "commit", "-q", "--allow-empty", "-m", "base moves on")
	merge = _git(repo_dir, "merge", "-q", "--no-ff", "-m", "merge", "pr-branch", check=False)
	assert merge.returncode == 0, "the two sides merge without a conflict: " + merge.stdout + merge.stderr
	return repo_dir


def _run_step(
	repo_dir: Path, scratch: Path, script_path: str | None = None, event_head_sha: str | None = None,
) -> tuple[int, str]:
	body = _step()["run"]
	assert SCRIPT_REF in body
	body = body.replace(SCRIPT_REF, script_path or str(SCRIPT))
	env = _git_test_env()
	env["RUNNER_TEMP"] = str(scratch)
	env["WORKFLOW_YAML_HEAD_SHA"] = event_head_sha or _git(repo_dir, "rev-parse", "pr-branch").stdout.strip()
	result = subprocess.run(
		["bash", "-c", body], cwd=repo_dir, env=env, capture_output=True, text=True, timeout=120, check=False,
	)
	return result.returncode, result.stdout + result.stderr


def _edit_ci(repo_dir: Path, after: str, insert: str) -> None:
	path = repo_dir / ".github" / "workflows" / "ci.yml"
	text = path.read_text(encoding="utf-8")
	assert text.count(after) == 1
	path.write_text(text.replace(after, after + insert), encoding="utf-8")


def _no_change(repo_dir: Path) -> None:
	return None


def test_step_fails_on_conflict_free_merge_with_duplicate_timeout() -> None:
	"""The #12374 / #12312 shape: `main` adds the key after `- name:`, the
	PR adds it after `uses:`. Git merges both; the step must fail."""
	def _main_adds(repo_dir: Path) -> None:
		_edit_ci(repo_dir, "      - name: Checkout\n", "        timeout-minutes: 5\n")

	def _pr_adds(repo_dir: Path) -> None:
		_edit_ci(repo_dir, "        uses: actions/checkout@v4\n", "        timeout-minutes: 15\n")

	with tempfile.TemporaryDirectory() as tmp:
		repo_dir = _merge_repo(Path(tmp), _main_adds, _pr_adds)
		merged = (repo_dir / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
		assert merged.count("timeout-minutes") == 2
		rc, output = _run_step(repo_dir, Path(tmp))
		assert rc == 1, output
		assert "WORKFLOW_YAML_KEYS outcome=checking files=1" in output, output
		assert (
			"WORKFLOW_YAML_KEYS file=.github/workflows/ci.yml outcome=duplicate_key key=timeout-minutes line=11"
			in output
		), output
		assert "::error file=.github/workflows/ci.yml,line=11,title=Workflow YAML check (not the PR-body lint)::" in output


def test_step_passes_a_valid_workflow_change() -> None:
	def _pr_adds(repo_dir: Path) -> None:
		_edit_ci(repo_dir, "        uses: actions/checkout@v4\n", "        timeout-minutes: 15\n")

	with tempfile.TemporaryDirectory() as tmp:
		repo_dir = _merge_repo(Path(tmp), _no_change, _pr_adds)
		rc, output = _run_step(repo_dir, Path(tmp))
		assert rc == 0, output
		assert "WORKFLOW_YAML_KEYS file=.github/workflows/ci.yml outcome=ok" in output, output
		assert "other.yml" not in output, "an unchanged workflow file is not loaded"


def test_step_skips_a_pr_without_workflow_changes() -> None:
	def _pr_edits_readme(repo_dir: Path) -> None:
		(repo_dir / "README.md").write_text("changed\n", encoding="utf-8")

	with tempfile.TemporaryDirectory() as tmp:
		repo_dir = _merge_repo(Path(tmp), _no_change, _pr_edits_readme)
		# A script path that does not exist proves the script is not called.
		rc, output = _run_step(repo_dir, Path(tmp), script_path=str(Path(tmp) / "missing.py"))
		assert rc == 0, output
		assert "WORKFLOW_YAML_KEYS outcome=skipped reason=no_workflow_files files=0" in output, output


def test_step_leaves_out_deleted_and_nested_files() -> None:
	def _pr_deletes_and_nests(repo_dir: Path) -> None:
		(repo_dir / ".github" / "workflows" / "other.yml").unlink()
		nested = repo_dir / ".github" / "workflows" / "sub"
		nested.mkdir()
		(nested / "broken.yml").write_text("a: [\n", encoding="utf-8")

	with tempfile.TemporaryDirectory() as tmp:
		repo_dir = _merge_repo(Path(tmp), _no_change, _pr_deletes_and_nests)
		rc, output = _run_step(repo_dir, Path(tmp), script_path=str(Path(tmp) / "missing.py"))
		assert rc == 0, output
		assert "outcome=skipped reason=no_workflow_files" in output, output


def test_step_checks_files_changed_by_the_base_side() -> None:
	def _base_breaks_other(repo_dir: Path) -> None:
		(repo_dir / ".github" / "workflows" / "other.yml").write_text("name: x\nname: y\n", encoding="utf-8")

	def _pr_edits_readme(repo_dir: Path) -> None:
		(repo_dir / "README.md").write_text("changed\n", encoding="utf-8")

	with tempfile.TemporaryDirectory() as tmp:
		repo_dir = _merge_repo(Path(tmp), _base_breaks_other, _pr_edits_readme)
		rc, output = _run_step(repo_dir, Path(tmp))
		assert rc == 1, output
		assert "file=.github/workflows/other.yml outcome=duplicate_key key=name line=2" in output, output


def test_step_fails_closed_without_a_merge_commit() -> None:
	def _pr_adds(repo_dir: Path) -> None:
		_edit_ci(repo_dir, "        uses: actions/checkout@v4\n", "        timeout-minutes: 15\n")

	with tempfile.TemporaryDirectory() as tmp:
		repo_dir = _merge_repo(Path(tmp), _no_change, _pr_adds)
		_git(repo_dir, "checkout", "-q", "--detach", "pr-branch")
		rc, output = _run_step(repo_dir, Path(tmp))
		assert rc == 1, output
		assert "WORKFLOW_YAML_KEYS outcome=not_a_merge_commit" in output, output


def test_step_fails_closed_on_a_stale_merge_commit() -> None:
	"""The merge commit merges an older PR head than the event's: the tree
	checked would not be the current head's, so the step must not pass."""
	def _pr_adds(repo_dir: Path) -> None:
		_edit_ci(repo_dir, "        uses: actions/checkout@v4\n", "        timeout-minutes: 15\n")

	with tempfile.TemporaryDirectory() as tmp:
		repo_dir = _merge_repo(Path(tmp), _no_change, _pr_adds)
		rc, output = _run_step(repo_dir, Path(tmp), event_head_sha="0" * 40)
		assert rc == 1, output
		assert "WORKFLOW_YAML_KEYS outcome=stale_merge_commit" in output, output
		assert "outcome=ok" not in output, output


def test_step_pyyaml_fallback_is_pinned_bounded_and_fails_closed() -> None:
	body = _step()["run"]
	(pip_line,) = [line for line in body.splitlines() if "pip install" in line]
	assert "timeout 120 " in pip_line
	assert "--target" in pip_line
	assert "--only-binary=:all:" in pip_line, "never run sdist build code from the index"
	assert "'pyyaml==6.0.2'" in pip_line
	assert "reason=pyyaml_unavailable" in body
	assert "${{" not in body


def main() -> int:
	test_funcs = [value for key, value in sorted(globals().items()) if key.startswith("test_")]
	failed = 0
	for func in test_funcs:
		try:
			func()
			print(f"  PASS  {func.__name__}", flush=True)
		except Exception as exc:  # noqa: BLE001 - report every failing case
			print(f"  FAIL  {func.__name__}: {exc}", flush=True)
			failed += 1
	print(f"\n{len(test_funcs) - failed} passed, {failed} failed, {len(test_funcs)} total", flush=True)
	return 1 if failed else 0


if __name__ == "__main__":
	sys.exit(main())
