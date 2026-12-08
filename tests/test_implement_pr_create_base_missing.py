"""Regression tests for #10872: the implement "Create Pull Request" step hands
the issue off when its PR base branch disappeared during the run.

A CI-triage route sets the PR base to the failing PR's head branch when the
run starts. If that branch is deleted before `gh pr create` runs, GitHub
answers `Base ref must be a branch`. The step must confirm the base is gone
(one branch read, 404 only), write `base_missing` outputs and exit 0, and the
next step must label the issue `ai:blocked` and post the marker comment.
Every other outcome keeps the fail-closed exit 1.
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
CREATE_STEP = "Create Pull Request"
HANDOFF_STEP = "Hand off issue whose PR base branch disappeared"

BASE_MISSING_STDERR = (
	"pull request create failed: GraphQL: Head sha can't be blank, Base sha "
	"can't be blank, No commits between ai/issue-1017 and ai/issue-1022, "
	"Base ref must be a branch (createPullRequest)\n"
)

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required")

_GH_STUB = r'''#!/usr/bin/env python3
import os, sys, subprocess
args = sys.argv[1:]
log = os.environ["MOCK_GH_LOG"]
with open(log, "a", encoding="utf-8") as fh:
	fh.write(" ".join(args) + "\n")

def jq_filter():
	for i, a in enumerate(args):
		if a == "--jq" and i + 1 < len(args):
			return args[i + 1]
	return None

if args[:2] == ["pr", "create"]:
	counter = os.environ["MOCK_PR_CREATE_COUNTER"]
	try:
		calls = int(open(counter, encoding="utf-8").read().strip() or "0")
	except FileNotFoundError:
		calls = 0
	calls += 1
	open(counter, "w", encoding="utf-8").write(str(calls))
	fail_times = int(os.environ.get("MOCK_PR_CREATE_FAIL_TIMES", "999"))
	if calls > fail_times:
		sys.stdout.write("https://github.com/owner/repo/pull/555\n")
		sys.exit(0)
	sys.stderr.write(os.environ.get("MOCK_PR_CREATE_STDERR", ""))
	sys.exit(1)

if args[:2] == ["issue", "edit"]:
	with open(os.environ["MOCK_ISSUE_EDIT_LOG"], "a", encoding="utf-8") as fh:
		fh.write(" ".join(args) + "\n")
	sys.exit(int(os.environ.get("MOCK_ISSUE_EDIT_EXIT", "0")))

if args[:2] == ["label", "create"]:
	sys.exit(0)

if args and args[0] == "api":
	endpoint = next((a for a in args[1:] if not a.startswith("-")), "")
	if "/branches/" in endpoint:
		# MOCK_REF_MODE is a comma list consumed one entry per branch read
		# (the last entry repeats), e.g. "200,404" = present at preflight,
		# gone after the create failed.
		modes = os.environ.get("MOCK_REF_MODE", "404").split(",")
		seq = os.environ["MOCK_REF_COUNTER"]
		try:
			reads = int(open(seq, encoding="utf-8").read().strip() or "0")
		except FileNotFoundError:
			reads = 0
		open(seq, "w", encoding="utf-8").write(str(reads + 1))
		mode = modes[min(reads, len(modes) - 1)].strip()
		if mode == "404":
			sys.stderr.write("gh: Not Found (HTTP 404)\n")
			sys.exit(1)
		if mode == "500":
			sys.stderr.write("gh: Server Error (HTTP 500)\n")
			sys.exit(1)
		# 200 echoes the requested name; "renamed" mimics the followed
		# rename redirect, which answers with the new branch name.
		if mode == "renamed":
			sys.stdout.write("renamed/branch\n")
		else:
			from urllib.parse import unquote
			sys.stdout.write(unquote(endpoint.split("/branches/", 1)[1]) + "\n")
		sys.exit(0)
	if "/pulls" in endpoint:
		canned = os.environ.get("MOCK_PULLS_JSON", "[]")
		f = jq_filter()
		if f is None:
			sys.stdout.write(canned)
			sys.exit(0)
		proc = subprocess.run(["jq", "-r", f], input=canned, capture_output=True, text=True)
		sys.stdout.write(proc.stdout)
		sys.stderr.write(proc.stderr)
		sys.exit(proc.returncode)
	if endpoint.endswith("/timeline"):
		sys.exit(0)
	if endpoint.endswith("/comments"):
		body = ""
		for i, a in enumerate(args):
			if a == "-f" and i + 1 < len(args) and args[i + 1].startswith("body="):
				body = args[i + 1][len("body="):]
		with open(os.environ["MOCK_COMMENT_LOG"], "a", encoding="utf-8") as fh:
			fh.write(body + "\n---\n")
		sys.exit(0)

sys.stderr.write("gh-stub: unsupported invocation: %r\n" % (args,))
sys.exit(2)
'''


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


def _setup(tmp: Path, **env_over: str) -> dict:
	bin_dir = tmp / "bin"
	bin_dir.mkdir()
	gh = bin_dir / "gh"
	gh.write_text(_GH_STUB, encoding="utf-8")
	gh.chmod(0o755)
	sleep = bin_dir / "sleep"
	sleep.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
	sleep.chmod(0o755)
	runtime = tmp / "runtime"
	(runtime / "pr-body-lint").mkdir(parents=True)
	(runtime / "pr-body-lint" / "title.txt").write_text("AI implementation for issue #1022\n", encoding="utf-8")
	(runtime / "pr-body-lint" / "body.txt").write_text("Automated implementation.\n", encoding="utf-8")
	(tmp / "github_output").write_text("", encoding="utf-8")
	for name in ("gh_log", "issue_edit_log", "comment_log"):
		(tmp / name).write_text("", encoding="utf-8")
	env = os.environ.copy()
	env.update(
		{
			"PYTHONDONTWRITEBYTECODE": "1",
			"PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
			"ISSUE_NUMBER": "1022",
			"ISSUE_URL": "https://github.com/owner/repo/issues/1022",
			"TARGET_BRANCH": "ai/issue-1022",
			"PR_BASE_BRANCH": "ai/issue-1017",
			"IMPLEMENT_PR_CREATE_DEFAULT_BRANCH": "main",
			"IS_SMOKE_TEST": "false",
			"RUNTIME_DIR": str(runtime),
			"GITHUB_OUTPUT": str(tmp / "github_output"),
			"GITHUB_REPOSITORY": "owner/repo",
			"GITHUB_RUN_ID": "47889182647",
			"REPO_SLUG": "owner/repo",
			"GH_TOKEN": "test-token",
			"IMPLEMENT_STAGED_SUPPORT_RUN_DIR": str(tmp / "no-support"),
			"MOCK_GH_LOG": str(tmp / "gh_log"),
			"MOCK_ISSUE_EDIT_LOG": str(tmp / "issue_edit_log"),
			"MOCK_COMMENT_LOG": str(tmp / "comment_log"),
			"MOCK_PR_CREATE_COUNTER": str(tmp / "pr_create_calls"),
			"MOCK_REF_COUNTER": str(tmp / "ref_reads"),
			"MOCK_PR_CREATE_STDERR": BASE_MISSING_STDERR,
			"MOCK_REF_MODE": "404",
			"MOCK_PULLS_JSON": "[]",
		}
	)
	for key in ("TG_BOT_SECRET", "TG_CHAT_ID", "PERSIST_REPAIR_LOOP_ENABLED", "ISSUE_META_FILE"):
		env.pop(key, None)
	env.update(env_over)
	return env


def _run(tmp: Path, step_name: str, env: dict) -> subprocess.CompletedProcess:
	script = tmp / f"{step_name.split()[0].lower()}.sh"
	script.write_text(_render(_step(step_name)["run"]), encoding="utf-8")
	return subprocess.run(
		["bash", str(script)], cwd=str(tmp), env=env, capture_output=True, text=True, timeout=60
	)


def _calls(tmp: Path) -> int:
	path = tmp / "pr_create_calls"
	return int(path.read_text(encoding="utf-8")) if path.exists() else 0


def _ref_reads(tmp: Path) -> int:
	return sum("/branches/" in line for line in (tmp / "gh_log").read_text(encoding="utf-8").splitlines())


def test_base_missing_at_preflight_hands_off_without_create(tmp_path: Path) -> None:
	env = _setup(tmp_path)
	proc = _run(tmp_path, CREATE_STEP, env)
	out = (tmp_path / "github_output").read_text(encoding="utf-8")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "base_missing=true" in out
	assert "base_missing_ref=ai/issue-1017" in out
	assert "pr_url=" not in out
	assert _calls(tmp_path) == 0
	assert _ref_reads(tmp_path) == 1
	assert "stage=preflight" in proc.stdout
	assert "ai%2Fissue-1017" in (tmp_path / "gh_log").read_text(encoding="utf-8")
	assert "outcome=handoff reason=base_missing" in proc.stdout

	env["BASE_MISSING_REF"] = "ai/issue-1017"
	handoff = _run(tmp_path, HANDOFF_STEP, env)
	assert handoff.returncode == 0, handoff.stdout + handoff.stderr
	edit = (tmp_path / "issue_edit_log").read_text(encoding="utf-8")
	assert "--add-label ai:blocked" in edit
	assert "--remove-label ai:implementing" in edit
	assert "--remove-label ai:awaiting-approval" in edit
	comment = (tmp_path / "comment_log").read_text(encoding="utf-8")
	assert "<!-- ai:implement-base-missing:v1 base=ai/issue-1017 run=47889182647 -->" in comment
	assert "gate=pr_base_missing outcome=handed_off" in handoff.stdout


def test_base_deleted_after_preflight_hands_off(tmp_path: Path) -> None:
	env = _setup(tmp_path, MOCK_REF_MODE="200,404")
	proc = _run(tmp_path, CREATE_STEP, env)
	out = (tmp_path / "github_output").read_text(encoding="utf-8")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "base_missing=true" in out
	assert "pr_url=" not in out
	assert _calls(tmp_path) == 1
	assert _ref_reads(tmp_path) == 2
	assert "outcome=handoff reason=base_missing stage=create_failed" in proc.stdout

	env["BASE_MISSING_REF"] = "ai/issue-1017"
	handoff = _run(tmp_path, HANDOFF_STEP, env)
	assert handoff.returncode == 0, handoff.stdout + handoff.stderr
	assert "--add-label ai:blocked" in (tmp_path / "issue_edit_log").read_text(encoding="utf-8")
	comment = (tmp_path / "comment_log").read_text(encoding="utf-8")
	assert "<!-- ai:implement-base-missing:v1 base=ai/issue-1017 run=47889182647 -->" in comment
	assert "gate=pr_base_missing outcome=handed_off" in handoff.stdout
	# The hand-off never retries the create.
	assert _calls(tmp_path) == 1


@pytest.mark.parametrize("mode", ["200", "500"])
def test_base_present_or_unreadable_fails_closed(tmp_path: Path, mode: str) -> None:
	env = _setup(tmp_path, MOCK_REF_MODE=mode)
	proc = _run(tmp_path, CREATE_STEP, env)
	out = (tmp_path / "github_output").read_text(encoding="utf-8")
	assert proc.returncode == 1
	assert "base_missing" not in out
	assert "outcome=give_up reason=no_existing_pr" in proc.stdout
	assert _calls(tmp_path) == 1
	# One preflight read (fail-open on 500) plus one after the create failed.
	assert _ref_reads(tmp_path) == 2


@pytest.mark.parametrize(
	"overrides",
	[
		{"PR_BASE_BRANCH": "main"},
		{"IMPLEMENT_PR_CREATE_DEFAULT_BRANCH": ""},
		{"PR_BASE_BRANCH": "a b"},
		{"PR_BASE_BRANCH": "x..y"},
	],
)
def test_no_ref_read_when_preconditions_fail(tmp_path: Path, overrides: dict) -> None:
	env = _setup(tmp_path, **overrides)
	proc = _run(tmp_path, CREATE_STEP, env)
	assert proc.returncode == 1
	assert "base_missing" not in (tmp_path / "github_output").read_text(encoding="utf-8")
	assert _ref_reads(tmp_path) == 0


def test_transient_error_still_retries(tmp_path: Path) -> None:
	env = _setup(
		tmp_path,
		MOCK_PR_CREATE_STDERR="gh: Bad Gateway (HTTP 502)\n",
		MOCK_PR_CREATE_FAIL_TIMES="1",
		MOCK_REF_MODE="200",
	)
	proc = _run(tmp_path, CREATE_STEP, env)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "pr_url=https://github.com/owner/repo/pull/555" in (tmp_path / "github_output").read_text(encoding="utf-8")
	assert _calls(tmp_path) == 2
	assert _ref_reads(tmp_path) == 1


def test_existing_head_pr_is_still_reused(tmp_path: Path) -> None:
	pulls = [
		{
			"number": 777,
			"html_url": "https://github.com/owner/repo/pull/777",
			"head": {"ref": "ai/issue-1022", "repo": {"owner": {"login": "owner"}}},
			"body": "",
		}
	]
	env = _setup(tmp_path, MOCK_PULLS_JSON=json.dumps(pulls), MOCK_REF_MODE="200")
	proc = _run(tmp_path, CREATE_STEP, env)
	out = (tmp_path / "github_output").read_text(encoding="utf-8")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "pr_url=https://github.com/owner/repo/pull/777" in out
	assert "base_missing" not in out
	assert _ref_reads(tmp_path) == 1


def test_plus_base_is_read_and_handed_off(tmp_path: Path) -> None:
	env = _setup(tmp_path, PR_BASE_BRANCH="release/v1+hotfix")
	proc = _run(tmp_path, CREATE_STEP, env)
	out = (tmp_path / "github_output").read_text(encoding="utf-8")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "base_missing_ref=release/v1+hotfix" in out
	assert "branches/release%2Fv1%2Bhotfix" in (tmp_path / "gh_log").read_text(encoding="utf-8")
	assert _calls(tmp_path) == 0

	env["BASE_MISSING_REF"] = "release/v1+hotfix"
	handoff = _run(tmp_path, HANDOFF_STEP, env)
	assert handoff.returncode == 0, handoff.stdout + handoff.stderr
	comment = (tmp_path / "comment_log").read_text(encoding="utf-8")
	assert "<!-- ai:implement-base-missing:v1 base=release/v1+hotfix run=47889182647 -->" in comment


def test_renamed_base_is_handed_off(tmp_path: Path) -> None:
	env = _setup(tmp_path, MOCK_REF_MODE="200,renamed")
	proc = _run(tmp_path, CREATE_STEP, env)
	out = (tmp_path / "github_output").read_text(encoding="utf-8")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "base_missing=true" in out
	assert "base_missing_ref=ai/issue-1017" in out
	assert "outcome=handoff reason=base_renamed stage=create_failed" in proc.stdout
	assert _calls(tmp_path) == 1
	assert _ref_reads(tmp_path) == 2


def test_handoff_label_failure_fails_without_comment(tmp_path: Path) -> None:
	env = _setup(tmp_path, MOCK_ISSUE_EDIT_EXIT="1", BASE_MISSING_REF="ai/issue-1017")
	proc = _run(tmp_path, HANDOFF_STEP, env)
	assert proc.returncode == 1
	assert (tmp_path / "comment_log").read_text(encoding="utf-8") == ""


def test_static_contract() -> None:
	create = _step(CREATE_STEP)
	assert "IMPLEMENT_PR_CREATE_DEFAULT_BRANCH" in create["env"]
	handoff = _step(HANDOFF_STEP)
	assert "steps.create_pr.outputs.base_missing == 'true'" in handoff["if"]
	assert "${{" not in handoff["run"]
	assert handoff["env"]["BASE_MISSING_REF"] == "${{ steps.create_pr.outputs.base_missing_ref }}"
	journal = _step("Record attempt journal entry (implement)")
	assert journal["env"]["PR_BASE_MISSING"] == "${{ steps.create_pr.outputs.base_missing }}"
	assert journal["env"]["PR_BASE_MISSING_HANDOFF_OUTCOME"] == "${{ steps.pr_base_missing_handoff.outcome }}"


@pytest.mark.parametrize(
	("base_missing", "handoff_outcome", "expected"),
	[("true", "success", "blocked"), ("true", "failure", "fail"), ("", "skipped", "ok")],
)
def test_journal_outcome_for_base_missing(tmp_path: Path, base_missing: str, handoff_outcome: str, expected: str) -> None:
	support = tmp_path / "support"
	support.mkdir()
	(support / "attempt_journal.py").write_text(
		"import sys\nargs = sys.argv[1:]\nprint('JOURNAL_OUTCOME=' + args[args.index('--outcome') + 1])\n",
		encoding="utf-8",
	)
	(tmp_path / "runtime").mkdir()
	env = os.environ.copy()
	env.update(
		{
			"PYTHONDONTWRITEBYTECODE": "1",
			"RUNTIME_DIR": str(tmp_path / "runtime"),
			"IMPLEMENT_STAGED_SUPPORT_RUN_DIR": str(support),
			"GITHUB_REPOSITORY": "owner/repo",
			"ISSUE_NUMBER": "1022",
			"PR_OUTCOME": "success",
			"DID_COMMIT": "false",
			"PR_BASE_MISSING": base_missing,
			"PR_BASE_MISSING_HANDOFF_OUTCOME": handoff_outcome,
		}
	)
	script = tmp_path / "journal.sh"
	script.write_text(_step("Record attempt journal entry (implement)")["run"], encoding="utf-8")
	proc = subprocess.run(["bash", str(script)], cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=60)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert f"JOURNAL_OUTCOME={expected}" in proc.stdout
