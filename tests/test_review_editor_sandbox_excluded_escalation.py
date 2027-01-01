"""Sandbox-excluded escalation in the "Post editor summary comment" step (#8321).

PR #8250 was re-reviewed 29 times on unchanged heads: the editor declined its
only fix as "sandbox-excluded path" and the run ended as a success, so the
gate's identical-failure cap never counted it. The step now ends the posted
editor summary with a review-autofix-failure:v1 marker for the non-retryable
reason review_editor_sandbox_path_excluded when the editor changed nothing and
declined at least one finding for that reason. These tests run the real step
script with a fake ``gh`` function that captures the posted body.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
STEP_SCRIPT = REPO_ROOT / "scripts" / "review_autofix_step_post_editor_summary.sh"
HEAL_PY = REPO_ROOT / "scripts" / "workflow_failure_heal.py"
REASON = "review_editor_sandbox_path_excluded"
HEAD = "c" * 40
OTHER_HEAD = "d" * 40
SUPPORT = "e" * 40
PIPELINE_LOGIN = "workflow-pat-user"

# Sourced by the step as ${SUPPORT_SCRIPTS_DIR}/gh_helpers.sh. A shell
# function rather than an executable on PATH, so the stub still works when the
# temp directory is mounted noexec (the pre-push test container).
FAKE_GH = """# Records the -f body= value of each call; never touches the network.
gh() {
  local prev="" arg
  for arg in "$@"; do
    if [ "${prev}" = "-f" ] && [ "${arg#body=}" != "${arg}" ]; then
      printf '%s' "${arg#body=}" > "${FAKE_GH_BODY_FILE}"
    fi
    prev="${arg}"
  done
  return 0
}
gh_retry() { "$@"; }
"""


def _summary(*, status: str = "not-edited", changes: str = "- none", ignored: str = "", comment_audit: str = "- none") -> str:
	return (
		f"Changes made:\n{changes}\n\n"
		f"Change status:\n- {status}\n\n"
		"Already satisfied (suggested but already present):\n- none\n\n"
		f"Ignored suggestions (with short reason):\n{ignored or '- none'}\n\n"
		"Reviewer files processed:\n- previous_reviews/review_1.md — checksum abc — used\n\n"
		"Review file issue audit:\n- previous_reviews/review_1.md — total issues listed: 1; issues applied: 0; issues already applied: 0; issues ignored: 1\n\n"
		f"PR comment audit:\n{comment_audit}\n\n"
		"Regression fingerprint:\n- none\n\n"
		"Runtime failure path:\n- none\n"
	)


# Shaped like the last editor summary on PR #8250: the CI failure is in a
# .claude/docs/ reference file the sandbox did not admit.
PR_8250_SUMMARY = _summary(
	ignored=(
		"- CI failure in tests/test_no_session_automation.py points at .claude/docs/s25-session-automation.md; "
		"that file is not in the editor workspace — \"sandbox-excluded path\".\r\n"
		"- Reviewer style nit on wording in README.md — out of scope (stylistic)"
	),
)


# The commit step writes "- none" when it committed nothing (review_commit_changes.sh).
def _run_step(tmp_path: Path, summary: str, *, committed: str | None = "- none\n", heal_py: Path | None = HEAL_PY, head: str = HEAD, extra_env: dict[str, str] | None = None, review_issues: str | None = None, ledger_status: str | None = None) -> tuple[subprocess.CompletedProcess[str], str, str]:
	support_dir = tmp_path / "support"
	support_dir.mkdir(exist_ok=True)
	(support_dir / "gh_helpers.sh").write_text(FAKE_GH, encoding="utf-8")
	runtime_dir = tmp_path / "runtime"
	runtime_dir.mkdir(exist_ok=True)
	if review_issues is not None:
		(runtime_dir / "review_issues.txt").write_text(review_issues, encoding="utf-8")
	if ledger_status is not None:
		(runtime_dir / "ledger_status.txt").write_text(ledger_status, encoding="utf-8")
	summary_file = tmp_path / "editor_summary.txt"
	summary_file.write_text(summary, encoding="utf-8")
	committed_file = tmp_path / "committed_files.txt"
	if committed is not None:
		committed_file.write_text(committed, encoding="utf-8")
	github_env = tmp_path / "github_env"
	github_env.write_text("", encoding="utf-8")
	body_file = tmp_path / "posted_body.txt"
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"HOME": str(tmp_path),
		"PYTHONDONTWRITEBYTECODE": "1",
		"FAKE_GH_BODY_FILE": str(body_file),
		"SUPPORT_SCRIPTS_DIR": str(support_dir),
		"RUNTIME_DIR": str(runtime_dir),
		"EDITOR_SUMMARY_FILE": str(summary_file),
		"COMMITTED_FILES_FILE": str(committed_file),
		"PR_EDITOR_COMMENT_FILE": str(tmp_path / "pr_editor_comment.txt"),
		"GITHUB_ENV": str(github_env),
		"PR_NUMBER": "8250",
		"AUTOFIX_STEP_REPOSITORY": "owner/repo",
		"AUTOFIX_STEP_SERVER_URL": "https://github.com",
		"AUTOFIX_STEP_RUN_ID": "4242",
		"GITHUB_RUN_ID": "4242",
		"AUTOFIX_FAILURE_HEAD_SHA": head,
		"REVIEW_SUPPORT_SHA": SUPPORT,
	}
	if heal_py is not None:
		env["AUTOFIX_FAILURE_HEAL_PY"] = str(heal_py)
	if extra_env:
		env.update(extra_env)
	result = subprocess.run(["bash", str(STEP_SCRIPT)], capture_output=True, text=True, env=env, timeout=120)
	body = body_file.read_text(encoding="utf-8") if body_file.exists() else ""
	return result, body, github_env.read_text(encoding="utf-8")


def _escalation_lines(output: str) -> list[str]:
	return [line for line in output.splitlines() if line.startswith("AUTOFIX_SANDBOX_EXCLUDED_ESCALATION ")]


def _count(tmp_path: Path, body: str, head: str) -> dict[str, str]:
	comments = tmp_path / "comments.json"
	comments.write_text(json.dumps([{"id": 1, "author_login": PIPELINE_LOGIN, "body": body}]), encoding="utf-8")
	result = subprocess.run(
		["python3", str(HEAL_PY), "autofix-identical-failure-count", "--comments-json", str(comments), "--head-sha", head, "--author-login", PIPELINE_LOGIN, "--support-sha", SUPPORT],
		capture_output=True, text=True, check=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
	)
	return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)


def test_not_edited_run_with_sandbox_excluded_bullet_ends_with_marker(tmp_path: Path) -> None:
	summary = _summary(ignored="- .claude/docs/s25-x.md needs an edit — sandbox-excluded path")
	result, body, github_env = _run_step(tmp_path, summary)
	assert result.returncode == 0, result.stderr + result.stdout
	last_line = body.rstrip().splitlines()[-1]
	assert last_line.startswith("<!-- review-autofix-failure:v1 ")
	assert f"head={HEAD}" in last_line and f"reason={REASON}" in last_line and f"support={SUPPORT}" in last_line and "run=4242" in last_line
	assert body.startswith("AI autofix editor summary")
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=1 outcome=marker stale=0"]
	# The step neither fails the run nor sets a failure reason for later steps.
	assert "AUTOFIX_FAILURE_REASON" not in github_env
	assert "EDITOR_SUMMARY_POSTED=true" in github_env


@pytest.mark.parametrize(
	"summary, committed",
	[
		# The editor edited files.
		(_summary(status="edited", changes="- scripts/x.py: fixed", ignored="- .claude/docs/a.md — sandbox-excluded path"), ""),
		# Only other ignore reasons.
		(_summary(ignored="- README.md nit — out of scope (stylistic)\n- tests/x.py — already satisfied"), ""),
		# Something was committed even though the editor said not-edited.
		(_summary(ignored="- .claude/docs/a.md — sandbox-excluded path"), "- scripts/x.py\n"),
		# A committed path that merely starts with "none " is not the "- none" sentinel.
		(_summary(ignored="- .claude/docs/a.md — sandbox-excluded path"), "- none notes.md\n"),
		# No committed-files evidence at all: unknown, so no marker.
		(_summary(ignored="- .claude/docs/a.md — sandbox-excluded path"), None),
		# The reason appears only under PR comment audit.
		(_summary(comment_audit="- entry 1 by bot — .claude/docs/a.md — ignored — sandbox-excluded path"), ""),
		# The reason is mentioned mid-bullet, not as the bullet's reason.
		(_summary(ignored="- sandbox-excluded path was considered but the finding is out of scope"), ""),
	],
)
def test_no_marker_outside_the_sandbox_excluded_not_edited_case(tmp_path: Path, summary: str, committed: str) -> None:
	result, body, github_env = _run_step(tmp_path, summary, committed=committed)
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == []
	assert "AUTOFIX_FAILURE_REASON" not in github_env


@pytest.mark.parametrize("committed", ["", "- none\n", "- none (edits withheld for safety: write_guard)\n", "- commit skipped (branch is not writable from this workflow)\n"])
def test_placeholder_committed_files_count_as_nothing_committed(tmp_path: Path, committed: str) -> None:
	summary = _summary(ignored="- .claude/docs/a.md — sandbox-excluded path")
	result, body, _ = _run_step(tmp_path, summary, committed=committed)
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=1 outcome=marker stale=0"]


def test_did_commit_true_writes_no_marker_even_with_placeholder_text(tmp_path: Path) -> None:
	"""A committed root file named "none" prints as "- none"; DID_COMMIT=true still wins."""
	summary = _summary(ignored="- .claude/docs/a.md — sandbox-excluded path")
	result, body, _ = _run_step(tmp_path, summary, committed="- none\n", extra_env={"DID_COMMIT": "true"})
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == []


def test_missing_helper_logs_marker_unavailable_and_still_posts(tmp_path: Path) -> None:
	summary = _summary(ignored="- .claude/docs/a.md — sandbox-excluded path")
	result, body, _ = _run_step(tmp_path, summary, heal_py=tmp_path / "absent_helper.py")
	assert result.returncode == 0, result.stderr + result.stdout
	assert body.startswith("AI autofix editor summary") and "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=1 outcome=marker_unavailable reason=helper_missing stale=0"]


def test_invalid_head_logs_unknown_and_writes_no_marker(tmp_path: Path) -> None:
	summary = _summary(ignored="- .claude/docs/a.md — sandbox-excluded path")
	result, body, _ = _run_step(tmp_path, summary, head="not-a-sha")
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == ["AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head=unknown findings=1 outcome=marker_unavailable reason=no_marker stale=0"]


def test_pr_8250_shaped_summary_trips_the_cap_on_the_next_dispatch(tmp_path: Path) -> None:
	"""Regression: the posted body alone makes the gate's count non-retryable."""
	result, body, _ = _run_step(tmp_path, PR_8250_SUMMARY)
	assert result.returncode == 0, result.stderr + result.stdout
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=1 outcome=marker stale=0"]
	counted = _count(tmp_path, body, HEAD)
	assert counted["count"] == "1" and counted["reason"] == REASON and counted["non_retryable"] == "true"
	# A new push (another head) resets the cap.
	reset = _count(tmp_path, body, OTHER_HEAD)
	assert reset["count"] == "0" and reset["non_retryable"] == "false"


# PR #9453 (run 43377281263) and PR #9390 (run 43388708424): the editor
# declined no fix as "sandbox-excluded path"; an indented sub-bullet explaining
# a sandbox-only test failure merely ended with those words, and the heal intake
# then labelled both PRs ai:needs-human.
PR_9453_IGNORED = (
	"- TASK_GAP_DEFERRED: the request to move the slowest steps. This is deferred on purpose:\n"
	"  - The approved plan chose to move no step.\n"
	"- The pre-push gate's failures in `tests/test_changelog_fragment_contract.py` were not acted on:\n"
	"  - Both paths are absent here because the sandbox leaves out dot-files (\"sandbox-excluded path\").\n"
	"  - The PR does not touch either path."
)
PR_9390_IGNORED = (
	"- CONSOLIDATOR_OVERRIDDEN: iss_58723a20442b362c — neither failure comes from this PR:\n"
	"  - `test_label_contract_and_helper_have_scope_blocked` fails with `FileNotFoundError` on `.github/ai/label_contract.v1.json`, a sandbox-excluded path.\n"
	"\t- A tab-indented sub-bullet ending the same way, a sandbox-excluded path."
)


@pytest.mark.parametrize("ignored", [PR_9453_IGNORED, PR_9390_IGNORED])
def test_nested_sub_bullet_mentioning_the_reason_writes_no_marker(tmp_path: Path, ignored: str) -> None:
	result, body, github_env = _run_step(tmp_path, _summary(ignored=ignored))
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == []
	assert "AUTOFIX_FAILURE_REASON" not in github_env


def test_top_level_declined_finding_still_counts_beside_nested_explanations(tmp_path: Path) -> None:
	ignored = PR_9453_IGNORED + "\n- .claude/docs/s25-x.md needs an edit — sandbox-excluded path\n  - explanation, a sandbox-excluded path"
	result, body, _ = _run_step(tmp_path, _summary(ignored=ignored))
	assert result.returncode == 0, result.stderr + result.stdout
	assert body.rstrip().splitlines()[-1].startswith("<!-- review-autofix-failure:v1 ")
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=1 outcome=marker stale=0"]


def test_prompt_pins_the_reason_string_the_detector_reads() -> None:
	prompt = (REPO_ROOT / "scripts" / "review_apply_fixes.sh").read_text(encoding="utf-8")
	assert 'with the reason "sandbox-excluded path"' in prompt
	assert 'with reason "sandbox-excluded path"' in prompt
	step = STEP_SCRIPT.read_text(encoding="utf-8")
	assert "sandbox-excluded path$" in step and "--failure-reason review_editor_sandbox_path_excluded" in step


# --- .gitleaksignore fingerprint suggestion (#9659) -------------------------

GITLEAKS_SUMMARY = _summary(ignored="- CI gitleaks generic-api-key on docs/plan.md needs a .gitleaksignore entry — sandbox-excluded path")


def _git_env() -> dict[str, str]:
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
	env.update({"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_NOSYSTEM": "1", "HOME": os.environ.get("HOME", "/tmp")})
	return env


def _git(repo: Path, *args: str) -> str:
	return subprocess.run(["git", *args], cwd=repo, env=_git_env(), check=True, text=True, capture_output=True).stdout.strip()


def _gitleaks_repo(tmp_path: Path) -> tuple[Path, str, str, str]:
	"""Return (repo, leak_commit, head_commit, unrelated_commit)."""
	repo = tmp_path / "workspace"
	repo.mkdir()
	_git(repo, "init", "-q", "-b", "main")
	(repo / "docs").mkdir()
	(repo / "docs" / "plan.md").write_text("api_key = example\n", encoding="utf-8")
	_git(repo, "add", "-A")
	_git(repo, "commit", "-qm", "leak")
	leak = _git(repo, "rev-parse", "HEAD")
	_git(repo, "checkout", "-q", "-b", "side")
	(repo / "side.txt").write_text("x\n", encoding="utf-8")
	_git(repo, "add", "-A")
	_git(repo, "commit", "-qm", "side")
	unrelated = _git(repo, "rev-parse", "HEAD")
	_git(repo, "checkout", "-q", "main")
	(repo / "more.txt").write_text("y\n", encoding="utf-8")
	_git(repo, "add", "-A")
	_git(repo, "commit", "-qm", "head")
	head = _git(repo, "rev-parse", "HEAD")
	return repo, leak, head, unrelated


def _context(tmp_path: Path, log_lines: list[str], *, summary_line: str = "") -> Path:
	tail = "\n".join(log_lines) + "\n"
	text = (
		"PR check-runs context\n\n"
		"failed[0].name: gitleaks\n"
		f"failed[0].summary: {summary_line}\n"
		f"failed[0].log_tail ({len(tail)} chars):\n"
		f"{tail}\n"
		"incomplete[0].name: slow\n"
		"incomplete[0].status: queued\n"
	)
	path = tmp_path / "pr_check_runs_context.txt"
	path.write_text(text, encoding="utf-8")
	return path


def _suggestion_lines(output: str) -> list[str]:
	return [line for line in output.splitlines() if line.startswith("REVIEW_EDITOR_GITLEAKS_SUGGESTION ")]


def _fenced(body: str) -> list[str]:
	start = body.index("```text\n") + len("```text\n")
	end = body.index("\n```", start)
	return body[start:end].splitlines()


def test_gitleaks_fingerprints_are_suggested_ahead_of_the_marker(tmp_path: Path) -> None:
	repo, leak, head, _unrelated = _gitleaks_repo(tmp_path)
	fp = f"{leak}:docs/plan.md:generic-api-key:1"
	context = _context(tmp_path, [
		"2026-11-17T10:00:00.1234567Z Finding:     api_key = example",
		f"2026-11-17T10:00:00.1234567Z \x1b[1;31mFingerprint:\x1b[0m {fp}",
		f"Fingerprint: {fp}",
	])
	result, body, _ = _run_step(tmp_path, GITLEAKS_SUMMARY, head=head, extra_env={"GITHUB_WORKSPACE": str(repo), "PR_CHECK_RUNS_CONTEXT_FILE": str(context)})
	assert result.returncode == 0, result.stderr + result.stdout
	assert _suggestion_lines(result.stdout) == ["REVIEW_EDITOR_GITLEAKS_SUGGESTION pr=8250 outcome=suggested count=1 missing=0"]
	assert _fenced(body) == [fp]
	assert "the autofix editor never writes" in body and "a human or the main-branch pipeline must decide" in body
	# The #8321 marker stays the last line, and the fingerprint is never logged.
	assert body.rstrip().splitlines()[-1].startswith("<!-- review-autofix-failure:v1 ")
	assert body.index("```text") < body.index("<!-- review-autofix-failure:v1 ")
	assert fp not in result.stdout and fp not in result.stderr


def test_gitleaks_suggestion_is_capped_at_ten(tmp_path: Path) -> None:
	repo, leak, head, _unrelated = _gitleaks_repo(tmp_path)
	fps = [f"{leak}:docs/plan.md:generic-api-key:{n}" for n in range(1, 13)]
	context = _context(tmp_path, [f"Fingerprint: {fp}" for fp in fps])
	result, body, _ = _run_step(tmp_path, GITLEAKS_SUMMARY, head=head, extra_env={"GITHUB_WORKSPACE": str(repo), "PR_CHECK_RUNS_CONTEXT_FILE": str(context)})
	assert result.returncode == 0, result.stderr + result.stdout
	assert _suggestion_lines(result.stdout) == ["REVIEW_EDITOR_GITLEAKS_SUGGESTION pr=8250 outcome=suggested count=10 missing=0"]
	assert _fenced(body) == fps[:10]


def test_missing_commits_after_the_cap_are_still_counted(tmp_path: Path) -> None:
	repo, leak, head, _unrelated = _gitleaks_repo(tmp_path)
	fps = [f"{leak}:docs/plan.md:generic-api-key:{n}" for n in range(1, 13)]
	absent = [f"{'f' * 40}:docs/a.md:generic-api-key:1", f"{'e' * 40}:docs/b.md:generic-api-key:2"]
	context = _context(tmp_path, [f"Fingerprint: {fp}" for fp in fps + absent])
	result, body, _ = _run_step(tmp_path, GITLEAKS_SUMMARY, head=head, extra_env={"GITHUB_WORKSPACE": str(repo), "PR_CHECK_RUNS_CONTEXT_FILE": str(context)})
	assert result.returncode == 0, result.stderr + result.stdout
	assert _suggestion_lines(result.stdout) == ["REVIEW_EDITOR_GITLEAKS_SUGGESTION pr=8250 outcome=suggested count=10 missing=2"]
	assert _fenced(body) == fps[:10]


def test_untrusted_and_unreachable_gitleaks_lines_are_dropped(tmp_path: Path) -> None:
	repo, leak, head, unrelated = _gitleaks_repo(tmp_path)
	good = f"{leak}:docs/plan.md:generic-api-key:1"
	context = _context(tmp_path, [
		f"::error::Fingerprint: {leak}:docs/a.md:generic-api-key:1",
		f"Fingerprint: ::error::{leak}:docs/a.md:generic-api-key:1",
		f"Fingerprint: {leak}:docs/`x`.md:generic-api-key:1",
		f"Fingerprint: {leak}:docs/<x>.md:generic-api-key:1",
		f"Fingerprint: {leak}:docs/a.md:generic api key:1",
		f"Fingerprint: {leak.upper()}:docs/a.md:generic-api-key:1",
		f"Fingerprint: {leak}:docs/a.md:generic-api-key:1 trailing",
		f"Fingerprint: {unrelated}:side.txt:generic-api-key:1",
		f"Fingerprint: {'f' * 40}:docs/a.md:generic-api-key:1",
		f"Fingerprint: {good}",
	], summary_line=f"Fingerprint: {leak}:docs/summary.md:generic-api-key:1")
	result, body, _ = _run_step(tmp_path, GITLEAKS_SUMMARY, head=head, extra_env={"GITHUB_WORKSPACE": str(repo), "PR_CHECK_RUNS_CONTEXT_FILE": str(context)})
	assert result.returncode == 0, result.stderr + result.stdout
	assert _suggestion_lines(result.stdout) == ["REVIEW_EDITOR_GITLEAKS_SUGGESTION pr=8250 outcome=suggested count=1 missing=1"]
	assert _fenced(body) == [good]


def test_no_gitleaks_output_suggests_nothing(tmp_path: Path) -> None:
	repo, _leak, head, _unrelated = _gitleaks_repo(tmp_path)
	context = _context(tmp_path, ["5 passed, 1 failed", "Error: process completed with exit code 1."])
	result, body, _ = _run_step(tmp_path, GITLEAKS_SUMMARY, head=head, extra_env={"GITHUB_WORKSPACE": str(repo), "PR_CHECK_RUNS_CONTEXT_FILE": str(context)})
	assert result.returncode == 0, result.stderr + result.stdout
	assert _suggestion_lines(result.stdout) == ["REVIEW_EDITOR_GITLEAKS_SUGGESTION pr=8250 outcome=none count=0 missing=0"]
	assert "```text" not in body
	# The escalation itself is unchanged.
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={head} findings=1 outcome=marker stale=0"]
	assert body.rstrip().splitlines()[-1].startswith("<!-- review-autofix-failure:v1 ")


def test_missing_context_file_or_invalid_head_suggests_nothing(tmp_path: Path) -> None:
	result, body, _ = _run_step(tmp_path, GITLEAKS_SUMMARY, head="not-a-sha", extra_env={"PR_CHECK_RUNS_CONTEXT_FILE": str(tmp_path / "absent.txt")})
	assert result.returncode == 0, result.stderr + result.stdout
	assert _suggestion_lines(result.stdout) == ["REVIEW_EDITOR_GITLEAKS_SUGGESTION pr=8250 outcome=none count=0 missing=0"]
	assert "```text" not in body


def test_finding_that_does_not_name_gitleaksignore_logs_nothing(tmp_path: Path) -> None:
	repo, leak, head, _unrelated = _gitleaks_repo(tmp_path)
	context = _context(tmp_path, [f"Fingerprint: {leak}:docs/plan.md:generic-api-key:1"])
	result, body, _ = _run_step(tmp_path, PR_8250_SUMMARY, head=head, extra_env={"GITHUB_WORKSPACE": str(repo), "PR_CHECK_RUNS_CONTEXT_FILE": str(context)})
	assert result.returncode == 0, result.stderr + result.stdout
	assert _suggestion_lines(result.stdout) == []
	assert "```text" not in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={head} findings=1 outcome=marker stale=0"]


# Issue #10386: the commit step withheld a template edit whose live .claude/
# twin the sandbox cannot follow. The summary lists it and ends with the
# review_editor_sandbox_path_excluded marker on the head the next dispatch
# reviews, so the cap orders the fix-up in the same round.
TWIN_TEMPLATE = "workflow-templates/.claude/hooks/prepush_affected_tests.py"
TWIN_WITHHELD_LINE = "- none (edits withheld for safety: claude_twin_parity)\n"


def _twin_lines(output: str) -> list[str]:
	return [line for line in output.splitlines() if line.startswith("REVIEW_CLAUDE_TWIN_PARITY ")]


def _run_twin(tmp_path: Path, summary: str, *, committed: str, extra_env: dict[str, str]) -> tuple[subprocess.CompletedProcess[str], str, str]:
	runtime_dir = tmp_path / "runtime"
	runtime_dir.mkdir(exist_ok=True)
	(runtime_dir / "review_claude_twin_withheld.txt").write_text(TWIN_TEMPLATE + "\n", encoding="utf-8")
	return _run_step(tmp_path, summary, committed=committed, extra_env={"REVIEW_CLAUDE_TWIN_WITHHELD_COUNT": "1", **extra_env})


def test_twin_withheld_with_other_edits_marks_the_committed_head(tmp_path: Path) -> None:
	summary = _summary(status="edited", changes="- updated README.md and the hook template")
	result, body, _ = _run_twin(tmp_path, summary, committed="- README.md\n", extra_env={"DID_COMMIT": "true", "REVIEW_CLAUDE_TWIN_COMMITTED_HEAD": OTHER_HEAD})
	assert result.returncode == 0, result.stderr + result.stdout
	assert "Withheld template edits (live twin cannot follow from the review sandbox):" in body
	assert f"- `{TWIN_TEMPLATE}` → `.claude/hooks/prepush_affected_tests.py`" in body
	last_line = body.rstrip().splitlines()[-1]
	assert last_line.startswith("<!-- review-autofix-failure:v1 ") and f"head={OTHER_HEAD}" in last_line and f"reason={REASON}" in last_line
	assert body.count("review-autofix-failure:v1") == 1
	assert "review-autofix-clean:v1" not in body
	assert _twin_lines(result.stdout) == [f"REVIEW_CLAUDE_TWIN_PARITY phase=summary pr=8250 head={OTHER_HEAD} withheld=1 listed=1 outcome=marker"]
	counted = _count(tmp_path, body, OTHER_HEAD)
	assert counted["count"] == "1" and counted["reason"] == REASON and counted["non_retryable"] == "true"


def test_twin_withheld_with_nothing_committed_marks_the_reviewed_head(tmp_path: Path) -> None:
	summary = _summary(status="edited", changes="- updated the hook template")
	result, body, _ = _run_twin(tmp_path, summary, committed=TWIN_WITHHELD_LINE, extra_env={})
	assert result.returncode == 0, result.stderr + result.stdout
	assert f"- `{TWIN_TEMPLATE}`" in body
	last_line = body.rstrip().splitlines()[-1]
	assert f"head={HEAD}" in last_line and f"reason={REASON}" in last_line
	assert _twin_lines(result.stdout) == [f"REVIEW_CLAUDE_TWIN_PARITY phase=summary pr=8250 head={HEAD} withheld=1 listed=1 outcome=marker"]
	counted = _count(tmp_path, body, HEAD)
	assert counted["non_retryable"] == "true"


def test_twin_withheld_beside_8321_marker_writes_one_marker(tmp_path: Path) -> None:
	summary = _summary(ignored="- .claude/docs/s25-x.md needs an edit — sandbox-excluded path")
	result, body, _ = _run_twin(tmp_path, summary, committed=TWIN_WITHHELD_LINE, extra_env={})
	assert result.returncode == 0, result.stderr + result.stdout
	assert body.count("review-autofix-failure:v1") == 1
	assert "review-autofix-clean:v1" not in body
	assert f"- `{TWIN_TEMPLATE}`" in body
	assert _twin_lines(result.stdout) == [f"REVIEW_CLAUDE_TWIN_PARITY phase=summary pr=8250 head={HEAD} withheld=1 listed=1 outcome=already_marked"]


def test_twin_withheld_without_helper_still_lists_paths(tmp_path: Path) -> None:
	runtime_dir = tmp_path / "runtime"
	runtime_dir.mkdir(exist_ok=True)
	(runtime_dir / "review_claude_twin_withheld.txt").write_text(TWIN_TEMPLATE + "\n../escape\n", encoding="utf-8")
	summary = _summary(status="edited", changes="- updated the hook template")
	result, body, _ = _run_step(tmp_path, summary, committed=TWIN_WITHHELD_LINE, heal_py=None, extra_env={"REVIEW_CLAUDE_TWIN_WITHHELD_COUNT": "2"})
	assert result.returncode == 0, result.stderr + result.stdout
	assert f"- `{TWIN_TEMPLATE}`" in body and "escape" not in body
	assert "- ... and 1 more withheld path(s) not listed" in body
	assert "review-autofix-failure:v1" not in body
	assert _twin_lines(result.stdout) == [f"REVIEW_CLAUDE_TWIN_PARITY phase=summary pr=8250 head={HEAD} withheld=2 listed=1 outcome=marker_unavailable"]


def test_no_twin_section_without_withheld_count(tmp_path: Path) -> None:
	runtime_dir = tmp_path / "runtime"
	runtime_dir.mkdir(exist_ok=True)
	(runtime_dir / "review_claude_twin_withheld.txt").write_text(TWIN_TEMPLATE + "\n", encoding="utf-8")
	result, body, _ = _run_step(tmp_path, _summary(status="edited", changes="- updated README.md"), committed="- README.md\n", extra_env={"DID_COMMIT": "true"})
	assert result.returncode == 0, result.stderr + result.stdout
	assert "Withheld template edits" not in body and _twin_lines(result.stdout) == []


def test_twin_withheld_count_without_list_file_still_marks(tmp_path: Path) -> None:
	"""The marker follows REVIEW_CLAUDE_TWIN_WITHHELD_COUNT, not the display filters."""
	summary = _summary(status="edited", changes="- updated the hook template")
	result, body, _ = _run_step(tmp_path, summary, committed=TWIN_WITHHELD_LINE, extra_env={"REVIEW_CLAUDE_TWIN_WITHHELD_COUNT": "1"})
	assert result.returncode == 0, result.stderr + result.stdout
	assert "Withheld template edits" in body and "- ... and 1 more withheld path(s) not listed" in body
	last_line = body.rstrip().splitlines()[-1]
	assert f"head={HEAD}" in last_line and f"reason={REASON}" in last_line
	assert "review-autofix-clean:v1" not in body
	assert _twin_lines(result.stdout) == [f"REVIEW_CLAUDE_TWIN_PARITY phase=summary pr=8250 head={HEAD} withheld=1 listed=0 outcome=marker"]


# Issue #12205: the commit step mirrored a template edit the implementation
# commit brought in, so the editor's "sandbox-excluded path" declines for that
# live copy are fixed in the same round. Only other declined findings still
# write the marker, on the mirror commit's head.
MIRRORED_LIVE = ".claude/hooks/pr_merge_status_guard.py"
MIRRORED_DECLINES = (
	f"- {MIRRORED_LIVE} is not identical to its template — sandbox-excluded path\n"
	f"- Sync `workflow-templates/{MIRRORED_LIVE}` to the live copy `{MIRRORED_LIVE}`. — sandbox-excluded path"
)


def _run_mirrored(tmp_path: Path, ignored: str, *, committed: str = f"- {MIRRORED_LIVE}\n") -> tuple[subprocess.CompletedProcess[str], str, str]:
	runtime_dir = tmp_path / "runtime"
	runtime_dir.mkdir(exist_ok=True)
	(runtime_dir / "review_claude_twin_mirrored.txt").write_text(MIRRORED_LIVE + "\n", encoding="utf-8")
	return _run_step(
		tmp_path, _summary(ignored=ignored), committed=committed,
		extra_env={"DID_COMMIT": "true", "REVIEW_CLAUDE_TWIN_MIRRORED_COUNT": "1", "REVIEW_CLAUDE_TWIN_COMMITTED_HEAD": OTHER_HEAD},
	)


def test_mirror_only_commit_with_only_mirrored_declines_writes_no_marker(tmp_path: Path) -> None:
	result, body, github_env = _run_mirrored(tmp_path, MIRRORED_DECLINES)
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	# A commit still gets a normal new review: no clean same-head marker either.
	assert "review-autofix-clean:v1" not in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={OTHER_HEAD} findings=0 mirrored_covered=2 outcome=suppressed_mirrored"]
	assert "AUTOFIX_FAILURE_REASON" not in github_env


def test_mirror_only_commit_with_another_declined_path_still_marks(tmp_path: Path) -> None:
	ignored = MIRRORED_DECLINES + "\n- .gitleaksignore needs a fingerprint — sandbox-excluded path"
	result, body, _ = _run_mirrored(tmp_path, ignored)
	assert result.returncode == 0, result.stderr + result.stdout
	last_line = body.rstrip().splitlines()[-1]
	assert last_line.startswith("<!-- review-autofix-failure:v1 ")
	assert f"head={OTHER_HEAD}" in last_line and f"reason={REASON}" in last_line
	assert body.count("review-autofix-failure:v1") == 1
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={OTHER_HEAD} findings=1 outcome=marker stale=0"]
	counted = _count(tmp_path, body, OTHER_HEAD)
	assert counted["count"] == "1" and counted["reason"] == REASON and counted["non_retryable"] == "true"


def test_mirror_only_commit_with_template_line_still_counts_as_mirror_only(tmp_path: Path) -> None:
	committed = f"- {MIRRORED_LIVE}\n- workflow-templates/{MIRRORED_LIVE}\n"
	result, body, _ = _run_mirrored(tmp_path, "- .claude/docs/other.md needs an edit — sandbox-excluded path", committed=committed)
	assert result.returncode == 0, result.stderr + result.stdout
	assert f"head={OTHER_HEAD}" in body.rstrip().splitlines()[-1]
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={OTHER_HEAD} findings=1 outcome=marker stale=0"]


def test_commit_with_an_editor_path_beside_the_mirror_writes_no_marker(tmp_path: Path) -> None:
	ignored = MIRRORED_DECLINES + "\n- .gitleaksignore needs a fingerprint — sandbox-excluded path"
	result, body, _ = _run_mirrored(tmp_path, ignored, committed=f"- {MIRRORED_LIVE}\n- README.md\n")
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == []


def test_bullet_naming_a_mirrored_and_an_unmirrored_claude_path_still_counts(tmp_path: Path) -> None:
	ignored = f"- {MIRRORED_LIVE} and .claude/hooks/other_guard.py both differ — sandbox-excluded path"
	result, body, _ = _run_mirrored(tmp_path, ignored)
	assert result.returncode == 0, result.stderr + result.stdout
	assert f"reason={REASON}" in body.rstrip().splitlines()[-1]
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={OTHER_HEAD} findings=1 outcome=marker stale=0"]


def test_unreadable_mirrored_list_covers_nothing(tmp_path: Path) -> None:
	"""Without the list file a mirror commit is an ordinary commit (today: no marker)."""
	result, body, _ = _run_step(
		tmp_path, _summary(ignored=MIRRORED_DECLINES), committed=f"- {MIRRORED_LIVE}\n",
		extra_env={"DID_COMMIT": "true", "REVIEW_CLAUDE_TWIN_MIRRORED_COUNT": "1", "REVIEW_CLAUDE_TWIN_COMMITTED_HEAD": OTHER_HEAD},
	)
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == []


# --- Stale bullets (#12218) -------------------------------------------------
# PR #12177 (run 52006960415): all reviewers had zero findings and the
# consensus ledger was empty, yet the editor listed two old accepted-residual
# ledger entries as sandbox-excluded declines. Only a bullet that declines a
# finding open in this run (review_issues.txt / ledger_status.txt) counts.

STALE_ID_A = "iss_17fbbcb852db59a4"
STALE_ID_B = "iss_0a1b2c3d4e5f6789"
PR_12177_SUMMARY = _summary(
	ignored=(
		f"- CONSOLIDATOR_OVERRIDDEN: {STALE_ID_A} — this was the live-copy parity note on .claude/hooks/x.py, marked accepted-residual. "
		"Commit 0f176fa already closed it, and the path is not in this workspace (sandbox-excluded path).\n"
		f"- CONSOLIDATOR_OVERRIDDEN: {STALE_ID_B} — the .claude/docs/y.md wording note, marked accepted-residual. "
		"Already fixed on the branch, and the path is not in this workspace (sandbox-excluded path)."
	),
)
BASE = "b" * 40


def _ledger(*rows: tuple[str, str]) -> str:
	return "".join(f"{issue_id}\t{status}\t1\tscripts/x.sh:1\tCORRECTNESS\tnone\n" for issue_id, status in rows)


def _issue_block(header: str, block_id: str, *, extra: str = "") -> str:
	return (
		f"=== {header} {block_id} ===\nFILE: .claude/docs/x.md\nLINES: 1\nLENS: CORRECTNESS\nSEVERITY: medium\n{extra}"
		f"=== END {header} {block_id} ===\n"
	)


def test_pr_12177_stale_residual_bullets_write_no_marker(tmp_path: Path) -> None:
	result, body, github_env = _run_step(
		tmp_path, PR_12177_SUMMARY, review_issues="",
		ledger_status=_ledger((STALE_ID_B, "accepted-residual"), (STALE_ID_A, "accepted-residual")),
		extra_env={"AUTOFIX_CLEAN_MARKER_BASE_SHA": BASE},
	)
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=0 outcome=no_open_finding stale=2"]
	# Nothing is declined, so the clean same-head marker (#8952) lands.
	assert body.rstrip().splitlines()[-1].startswith(f"<!-- review-autofix-clean:v1 head={HEAD} base={BASE} ")
	assert "AUTOFIX_FAILURE_REASON" not in github_env


def test_stale_bullet_with_open_ledger_id_still_marks(tmp_path: Path) -> None:
	result, body, _ = _run_step(
		tmp_path, PR_12177_SUMMARY, review_issues="",
		ledger_status=_ledger((STALE_ID_A, "PERSISTING"), (STALE_ID_B, "accepted-residual")),
	)
	assert result.returncode == 0, result.stderr + result.stdout
	assert body.rstrip().splitlines()[-1].startswith("<!-- review-autofix-failure:v1 ")
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=1 outcome=marker stale=1"]


def test_fixed_ledger_rows_are_stale(tmp_path: Path) -> None:
	result, body, _ = _run_step(tmp_path, PR_12177_SUMMARY, review_issues="", ledger_status=_ledger((STALE_ID_A, "FIXED"), (STALE_ID_B, "accepted-residual")))
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=0 outcome=no_open_finding stale=2"]


def test_residual_stub_ids_are_stale_when_ledger_is_readable(tmp_path: Path) -> None:
	stubs = "".join(
		_issue_block("RESIDUAL ISSUE", f"R{n}", extra=f"STATUS: accepted-residual\nLEDGER_ISSUE_ID: {issue_id}\n")
		for n, issue_id in ((1, STALE_ID_A), (2, STALE_ID_B))
	)
	result, body, _ = _run_step(tmp_path, PR_12177_SUMMARY, review_issues=stubs, ledger_status="")
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=0 outcome=no_open_finding stale=2"]


def test_ledger_id_without_ledger_file_keeps_todays_count(tmp_path: Path) -> None:
	result, body, _ = _run_step(tmp_path, PR_12177_SUMMARY, review_issues="")
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=2 outcome=marker stale=0"]


def test_pr_8250_declined_finding_with_open_block_still_marks(tmp_path: Path) -> None:
	result, body, _ = _run_step(tmp_path, PR_8250_SUMMARY, review_issues=_issue_block("ISSUE", "001"))
	assert result.returncode == 0, result.stderr + result.stdout
	assert body.rstrip().splitlines()[-1].startswith("<!-- review-autofix-failure:v1 ")
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=1 outcome=marker stale=0"]


def test_no_id_bullet_without_open_block_is_stale(tmp_path: Path) -> None:
	result, body, _ = _run_step(tmp_path, PR_8250_SUMMARY, review_issues=_issue_block("RESIDUAL ISSUE", "R1", extra="STATUS: accepted-residual\n"))
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=0 outcome=no_open_finding stale=1"]


def test_security_hold_block_decline_marks(tmp_path: Path) -> None:
	summary = _summary(ignored="- ISSUE 001: needs an edit to .claude/hooks/gh_api_write_guard.py — sandbox-excluded path")
	issues = _issue_block("ISSUE", "001", extra="UNREACHABLE: security-hold\n")
	result, body, _ = _run_step(tmp_path, summary, review_issues=issues, ledger_status="")
	assert result.returncode == 0, result.stderr + result.stdout
	assert body.rstrip().splitlines()[-1].startswith("<!-- review-autofix-failure:v1 ")
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=1 outcome=marker stale=0"]


def test_unreachable_stub_ledger_id_decline_marks(tmp_path: Path) -> None:
	summary = _summary(ignored="- CONSOLIDATOR_OVERRIDDEN: iss_abc123 — the hook needs an edit — sandbox-excluded path")
	issues = _issue_block("UNREACHABLE ISSUE", "U1", extra="LEDGER_ISSUE_ID: iss_abc123\n")
	result, body, _ = _run_step(tmp_path, summary, review_issues=issues, ledger_status="")
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=1 outcome=marker stale=0"]


@pytest.mark.parametrize("prefix", ["ISSUE PASSTHROUGH 002:", "ISSUE 002:", "ISSUE 2:", "CONSOLIDATOR_OVERRIDDEN: 002 —"])
def test_passthrough_block_id_decline_marks(tmp_path: Path, prefix: str) -> None:
	summary = _summary(ignored=f"- {prefix} needs .claude/docs/x.md — sandbox-excluded path")
	result, body, _ = _run_step(tmp_path, summary, review_issues=_issue_block("ISSUE PASSTHROUGH", "002"))
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=1 outcome=marker stale=0"]


def test_numeric_id_without_open_block_is_stale(tmp_path: Path) -> None:
	summary = _summary(ignored="- ISSUE 007: needs .claude/docs/x.md — sandbox-excluded path\n- ISSUE 001: needs .claude/docs/y.md — sandbox-excluded path")
	result, body, _ = _run_step(tmp_path, summary, review_issues=_issue_block("ADVISORY ISSUE", "001"))
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=1 outcome=marker stale=1"]


def test_missing_review_issues_keeps_todays_count(tmp_path: Path) -> None:
	summary = _summary(ignored="- ISSUE 007: needs .claude/docs/x.md — sandbox-excluded path")
	result, body, _ = _run_step(tmp_path, PR_12177_SUMMARY, ledger_status=_ledger((STALE_ID_A, "accepted-residual"), (STALE_ID_B, "accepted-residual")))
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=2 outcome=marker stale=0"]
	other = tmp_path / "no_ledger"
	other.mkdir()
	result, body, _ = _run_step(other, summary)
	assert result.returncode == 0, result.stderr + result.stdout
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=1 outcome=marker stale=0"]


def test_symlinked_review_issues_keeps_todays_count(tmp_path: Path) -> None:
	runtime_dir = tmp_path / "runtime"
	runtime_dir.mkdir()
	target = tmp_path / "elsewhere.txt"
	target.write_text("", encoding="utf-8")
	(runtime_dir / "review_issues.txt").symlink_to(target)
	result, body, _ = _run_step(tmp_path, PR_12177_SUMMARY, ledger_status=_ledger((STALE_ID_A, "accepted-residual"), (STALE_ID_B, "accepted-residual")))
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=2 outcome=marker stale=0"]


@pytest.mark.parametrize("prefix", ["ISSUE 001, ISSUE 003:", "**ISSUE 001**, **ISSUE 003**:", "ISSUE 001 and ISSUE 003:", "ISSUE 001, ISSUE PASSTHROUGH 003:"])
def test_multi_id_bullet_with_stale_first_id_and_open_later_id_marks(tmp_path: Path, prefix: str) -> None:
	summary = _summary(ignored=f"- {prefix} both need .claude/docs/x.md — sandbox-excluded path")
	header = "ISSUE PASSTHROUGH" if "PASSTHROUGH" in prefix else "ISSUE"
	issues = _issue_block("RESIDUAL ISSUE", "001", extra="STATUS: accepted-residual\n") + _issue_block(header, "003")
	result, body, _ = _run_step(tmp_path, summary, review_issues=issues, ledger_status="")
	assert result.returncode == 0, result.stderr + result.stdout
	assert body.rstrip().splitlines()[-1].startswith("<!-- review-autofix-failure:v1 ")
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=1 outcome=marker stale=0"]


def test_multi_id_bullet_with_every_id_stale_is_stale(tmp_path: Path) -> None:
	summary = _summary(ignored="- ISSUE 001, ISSUE 007: both need .claude/docs/x.md — sandbox-excluded path")
	issues = _issue_block("RESIDUAL ISSUE", "001", extra="STATUS: accepted-residual\n") + _issue_block("ISSUE", "003")
	result, body, _ = _run_step(tmp_path, summary, review_issues=issues, ledger_status="")
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=0 outcome=no_open_finding stale=1"]


@pytest.mark.parametrize("bullet", ["- Issue needs an edit to .claude/docs/x.md — sandbox-excluded path", "- Declined; see consolidator_overridden: guidance — sandbox-excluded path"])
def test_prose_token_uses_the_no_id_rule(tmp_path: Path, bullet: str) -> None:
	result, body, _ = _run_step(tmp_path, _summary(ignored=bullet), review_issues=_issue_block("ISSUE", "003"), ledger_status="")
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=1 outcome=marker stale=0"]
	other = tmp_path / "no_open"
	other.mkdir()
	result, body, _ = _run_step(other, _summary(ignored=bullet), review_issues="", ledger_status="")
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=0 outcome=no_open_finding stale=1"]


def test_ledger_id_absent_from_readable_ledger_is_stale(tmp_path: Path) -> None:
	result, body, _ = _run_step(tmp_path, PR_12177_SUMMARY, review_issues=_issue_block("ISSUE", "003"), ledger_status=_ledger(("iss_ffffffffffffffff", "NEW")))
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=0 outcome=no_open_finding stale=2"]


def test_prose_consolidator_word_does_not_override_stale_leading_id(tmp_path: Path) -> None:
	summary = _summary(ignored="- ISSUE 007: declined, see consolidator_overridden: guidance — sandbox-excluded path")
	result, body, _ = _run_step(tmp_path, summary, review_issues=_issue_block("ISSUE", "003"), ledger_status="")
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=0 outcome=no_open_finding stale=1"]


def test_carried_over_unreachable_ledger_row_without_open_block_is_stale(tmp_path: Path) -> None:
	"""A prior-round unreachable row gets no stub in this run, so it is not a finding of this run."""
	summary = _summary(ignored=f"- CONSOLIDATOR_OVERRIDDEN: {STALE_ID_A} — the hook needs an edit (sandbox-excluded path).")
	result, body, _ = _run_step(tmp_path, summary, review_issues="", ledger_status=_ledger((STALE_ID_A, "unreachable")))
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=0 outcome=no_open_finding stale=1"]
	other = tmp_path / "with_open_block"
	other.mkdir()
	result, body, _ = _run_step(other, summary, review_issues=_issue_block("ISSUE", "001", extra="UNREACHABLE: security-hold\n"), ledger_status=_ledger((STALE_ID_A, "unreachable")))
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=1 outcome=marker stale=0"]


def test_carried_over_unreachable_ledger_row_with_unrelated_open_block_is_stale(tmp_path: Path) -> None:
	"""An unrelated advisory block does not make a carried-over unreachable row a finding of this run."""
	summary = _summary(ignored=f"- CONSOLIDATOR_OVERRIDDEN: {STALE_ID_A} — the hook needs an edit (sandbox-excluded path).")
	result, body, _ = _run_step(tmp_path, summary, review_issues=_issue_block("ADVISORY ISSUE", "001"), ledger_status=_ledger((STALE_ID_A, "unreachable")))
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=0 outcome=no_open_finding stale=1"]
	other = tmp_path / "plain_block"
	other.mkdir()
	result, body, _ = _run_step(other, summary, review_issues=_issue_block("ISSUE", "001"), ledger_status=_ledger((STALE_ID_A, "unreachable")))
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=0 outcome=no_open_finding stale=1"]


# Issue #12798: a follow-class live copy (`.claude/commands|docs/*.md`, not in
# claude_template_divergence.json) that lags its template inside the PR follows
# after the merge; a "sandbox-excluded path" decline naming only such paths is
# covered (outcome=suppressed_follow) and writes no marker.
FOLLOW_LIVE = ".claude/commands/implement-plan-ai.md"
FOLLOW_DECLINE = f"- Sync `workflow-templates/{FOLLOW_LIVE}` to `{FOLLOW_LIVE}` — sandbox-excluded path"


def _run_follow(tmp_path: Path, ignored: str, *, follow_file: str | None = None) -> tuple[subprocess.CompletedProcess[str], str, str]:
	runtime_dir = tmp_path / "runtime"
	runtime_dir.mkdir(exist_ok=True)
	listed = runtime_dir / "review_claude_follow_paths.txt"
	listed.write_text(FOLLOW_LIVE + "\n", encoding="utf-8")
	return _run_step(
		tmp_path, _summary(ignored=ignored), committed="- none\n",
		extra_env={"REVIEW_CLAUDE_FOLLOW_PATHS_FILE": follow_file if follow_file is not None else str(listed)},
	)


def test_follow_covered_decline_writes_no_marker(tmp_path: Path) -> None:
	result, body, github_env = _run_follow(tmp_path, FOLLOW_DECLINE)
	assert result.returncode == 0, result.stderr + result.stdout
	assert "review-autofix-failure:v1" not in body
	assert _escalation_lines(result.stdout) == [
		f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=0 mirrored_covered=0 follow_covered=1 outcome=suppressed_follow"
	]
	assert "AUTOFIX_FAILURE_REASON" not in github_env


def test_follow_list_does_not_cover_another_declined_path(tmp_path: Path) -> None:
	ignored = FOLLOW_DECLINE + "\n- .claude/hooks/other_guard.py differs — sandbox-excluded path"
	result, body, _ = _run_follow(tmp_path, ignored)
	assert result.returncode == 0, result.stderr + result.stdout
	assert f"reason={REASON}" in body.rstrip().splitlines()[-1]
	assert _escalation_lines(result.stdout) == [f"AUTOFIX_SANDBOX_EXCLUDED_ESCALATION pr=8250 head={HEAD} findings=1 outcome=marker stale=0"]


def test_follow_list_outside_the_runtime_dir_covers_nothing(tmp_path: Path) -> None:
	outside = tmp_path / "elsewhere.txt"
	outside.write_text(FOLLOW_LIVE + "\n", encoding="utf-8")
	result, body, _ = _run_follow(tmp_path, FOLLOW_DECLINE, follow_file=str(outside))
	assert result.returncode == 0, result.stderr + result.stdout
	assert f"reason={REASON}" in body.rstrip().splitlines()[-1]


def test_unreadable_follow_list_covers_nothing(tmp_path: Path) -> None:
	result, body, _ = _run_follow(tmp_path, FOLLOW_DECLINE, follow_file=str(tmp_path / "runtime" / "missing.txt"))
	assert result.returncode == 0, result.stderr + result.stdout
	assert f"reason={REASON}" in body.rstrip().splitlines()[-1]
