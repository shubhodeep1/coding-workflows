"""Regression tests for #12213 (incident #11616): a retry of implement clears a
stale `ai:implementation-failed` label without risking the phase change.

The implement steps "Validate approval phase label" (retry start) and "Mark
issue done after implementation PR" (success) are extracted from the workflow
and run under bash with a `gh` stub that logs every call.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
IMPLEMENT_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "implement.yml"
LABEL_HELPERS = REPO_ROOT / "scripts" / "label_helpers.sh"
START_STEP = "Validate approval phase label"
DONE_STEP = "Mark issue done after implementation PR"
ISSUE = "12213"
FAILED = "ai:implementation-failed"
START_EDIT = f"issue edit {ISSUE} --repo owner/repo --add-label ai:implementing --remove-label ai:awaiting-approval"
START_EDIT_WITH_CLEAR = f"{START_EDIT} --remove-label {FAILED}"
DONE_EDIT = f"issue edit {ISSUE} --repo owner/repo --add-label ai:done --remove-label ai:implementing"
CLEAR_EDIT = f"issue edit {ISSUE} --repo owner/repo --remove-label {FAILED}"
COMPLETION_COMMENT = f"api repos/owner/repo/issues/{ISSUE}/comments -f body=<!-- ai:implementation-completed -->"

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required")

_GH_STUB = r'''#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
with open(os.environ["MOCK_GH_LOG"], "a", encoding="utf-8") as fh:
	fh.write(" ".join(args) + "\n")
if args[:2] == ["label", "create"]:
	sys.exit(0)
if args[:2] == ["issue", "edit"]:
	if os.environ.get("MOCK_FAILED_LABEL_EDIT_FAIL") == "1" and "ai:implementation-failed" in args:
		sys.stderr.write("could not remove label: 'ai:implementation-failed' not found\n")
		sys.exit(1)
	sys.exit(0)
if args and args[0] == "api":
	endpoint = next((a for a in args[1:] if a.startswith("repos/")), "")
	if endpoint.endswith("/comments"):
		sys.exit(0)
	if endpoint.startswith("repos/owner/repo/issues/"):
		sys.stdout.write(os.environ["MOCK_ISSUE_JSON"])
		sys.exit(0)
sys.stderr.write("gh-stub: unsupported invocation: %r\n" % (args,))
sys.exit(2)
'''

_OK_HELPER = 'print(\'{"status":"ok"}\')\n'


def _step(name: str) -> dict:
	doc = yaml.safe_load(IMPLEMENT_WORKFLOW.read_text(encoding="utf-8"))
	for job in doc["jobs"].values():
		for step in job.get("steps", []):
			if step.get("name") == name:
				return step
	raise AssertionError(f"step not found: {name}")


def _render(script: str) -> str:
	rendered = re.sub(r"\$\{\{\s*github\.repository\s*\}\}", "owner/repo", script)
	assert "${{" not in rendered, rendered
	return rendered


def _issue(labels: list[str]) -> dict:
	return {"number": int(ISSUE), "state": "open", "labels": [{"name": n} for n in labels]}


class _Run:
	def __init__(self, proc: subprocess.CompletedProcess, tmp: Path) -> None:
		self.out = proc.stdout + proc.stderr
		self.calls = [line for line in (tmp / "gh_log").read_text(encoding="utf-8").splitlines() if line]
		self.github_env = (tmp / "github_env").read_text(encoding="utf-8")

	@property
	def edits(self) -> list[str]:
		return [c for c in self.calls if c.startswith("issue edit")]


def _run(
	tmp: Path,
	step_name: str,
	*,
	labels: list[str],
	snapshot: str | None = "issue",
	fail_failed_label_edit: bool = False,
) -> _Run:
	bin_dir = tmp / "bin"
	bin_dir.mkdir()
	gh = bin_dir / "gh"
	gh.write_text(_GH_STUB, encoding="utf-8")
	gh.chmod(0o755)
	# Trusted runtime copies: dependency helpers answer "ok"; no gh_helpers.sh,
	# so gh_retry is the plain pass-through (no retry sleeps).
	staged = tmp / "staged"
	staged.mkdir()
	for helper in ("security_dependency.py", "pr_dependency.py"):
		(staged / helper).write_text(_OK_HELPER, encoding="utf-8")
	support = tmp / "support"
	support.mkdir()
	shutil.copy(LABEL_HELPERS, support / "label_helpers.sh")
	for name in ("gh_log", "github_env"):
		(tmp / name).write_text("", encoding="utf-8")
	meta = tmp / "issue_meta.json"
	if snapshot == "issue":
		meta.write_text(json.dumps(_issue(labels)) + "\n", encoding="utf-8")
	elif snapshot is not None:
		meta.write_text(snapshot, encoding="utf-8")
	env = os.environ.copy()
	env.update(
		{
			"PYTHONDONTWRITEBYTECODE": "1",
			"PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
			"ISSUE_NUMBER": ISSUE,
			"ISSUE_META_FILE": str(meta),
			"IMPLEMENT_STAGED_SUPPORT_RUN_DIR": str(staged),
			"SUPPORT_SCRIPTS_DIR": str(support),
			"APPROVAL_COMMENT_ID": "777",
			"GITHUB_ENV": str(tmp / "github_env"),
			"GH_TOKEN": "test-token",
			"MOCK_GH_LOG": str(tmp / "gh_log"),
			"MOCK_ISSUE_JSON": json.dumps(_issue(labels)),
		}
	)
	env.pop("GH_API_RETRY_HELPERS", None)
	env.pop("MOCK_FAILED_LABEL_EDIT_FAIL", None)
	if fail_failed_label_edit:
		env["MOCK_FAILED_LABEL_EDIT_FAIL"] = "1"
	script = tmp / "step.sh"
	script.write_text(_render(_step(step_name)["run"]), encoding="utf-8")
	proc = subprocess.run(["bash", str(script)], cwd=str(tmp), env=env, capture_output=True, text=True, timeout=60)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	return _Run(proc, tmp)


# --- Retry start: "Validate approval phase label" ---------------------------


def test_retry_start_clears_failed_label_in_the_phase_edit(tmp_path: Path) -> None:
	result = _run(tmp_path, START_STEP, labels=["ai:awaiting-approval", FAILED])
	assert "SKIP_IMPLEMENT=true" not in result.github_env, result.out
	assert result.edits == [START_EDIT_WITH_CLEAR], result.calls
	assert "RESTORE_AWAITING_APPROVAL_ON_SKIP=true" in result.github_env
	assert "::warning::" not in result.out


def test_retry_start_without_failed_label_keeps_todays_command(tmp_path: Path) -> None:
	result = _run(tmp_path, START_STEP, labels=["ai:awaiting-approval"])
	assert result.edits == [START_EDIT], result.calls
	assert FAILED not in "\n".join(result.calls)
	assert "RESTORE_AWAITING_APPROVAL_ON_SKIP=true" in result.github_env


def test_retry_start_failed_clear_keeps_phase_change(tmp_path: Path) -> None:
	result = _run(tmp_path, START_STEP, labels=["ai:awaiting-approval", FAILED], fail_failed_label_edit=True)
	assert result.edits == [START_EDIT_WITH_CLEAR, START_EDIT], result.calls
	assert f"Could not clear {FAILED} on issue #{ISSUE} at retry start" in result.out
	assert "RESTORE_AWAITING_APPROVAL_ON_SKIP=true" in result.github_env


def test_retry_start_skip_paths_make_no_edit(tmp_path: Path) -> None:
	result = _run(tmp_path, START_STEP, labels=["ai:done", FAILED])
	assert "SKIP_IMPLEMENT=true" in result.github_env
	assert result.edits == [], result.calls


# --- Success: "Mark issue done after implementation PR" ---------------------


def test_done_with_failed_label_in_snapshot_clears_it_separately(tmp_path: Path) -> None:
	result = _run(tmp_path, DONE_STEP, labels=["ai:implementing", FAILED])
	assert result.edits == [DONE_EDIT, CLEAR_EDIT], result.calls
	assert COMPLETION_COMMENT in result.calls
	assert "::warning::" not in result.out


def test_done_without_failed_label_keeps_todays_calls(tmp_path: Path) -> None:
	result = _run(tmp_path, DONE_STEP, labels=["ai:implementing"])
	assert result.edits == [DONE_EDIT], result.calls
	assert FAILED not in "\n".join(result.calls)
	assert COMPLETION_COMMENT in result.calls


def test_done_failed_clear_keeps_done_and_completion_marker(tmp_path: Path) -> None:
	result = _run(tmp_path, DONE_STEP, labels=["ai:implementing", FAILED], fail_failed_label_edit=True)
	assert result.edits == [DONE_EDIT, CLEAR_EDIT], result.calls
	assert result.calls.index(COMPLETION_COMMENT) > result.calls.index(CLEAR_EDIT)
	assert f"Could not clear {FAILED} on issue #{ISSUE} after the implementation PR" in result.out


@pytest.mark.parametrize("snapshot", [None, "", "{not json"], ids=["missing", "empty", "unparseable"])
def test_done_without_usable_snapshot_still_clears(tmp_path: Path, snapshot: str | None) -> None:
	result = _run(tmp_path, DONE_STEP, labels=["ai:implementing"], snapshot=snapshot)
	assert result.edits == [DONE_EDIT, CLEAR_EDIT], result.calls
	assert COMPLETION_COMMENT in result.calls


def test_failure_label_add_paths_are_unchanged() -> None:
	# The paths that add the label stay, so a second failure starts a new
	# watchdog episode with its own `labeled` event.
	text = IMPLEMENT_WORKFLOW.read_text(encoding="utf-8")
	assert "--add-label 'ai:implementation-failed'" in text or '--add-label "ai:implementation-failed"' in text
