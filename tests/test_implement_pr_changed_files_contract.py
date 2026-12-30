"""Contract tests for implement.yml "Collect PR metadata and changed files" (#12633).

Covers BUG-003: the head-ref read goes through gh_retry, the changed-file list
comes from the paginated REST pulls/{n}/files read (gh's `files` field can stop
at 100 entries), and the `git show` fallback still runs when that read fails.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from review_autofix_step_scripts import expanded_implement_text  # noqa: E402

STEP_NAME = "Collect PR metadata and changed files"
PAGINATED_READ = (
	'gh_retry gh api --paginate "repos/${GITHUB_REPOSITORY}/pulls/${PR_NUMBER}/files?per_page=100"'
)
HEAD_REF_READ = 'gh_retry gh pr view "${PR_NUMBER}" --repo "${GITHUB_REPOSITORY}" --json headRefName'
GIT_FALLBACK_GUARD = 'if [ ! -s "${CHANGED_FILES_FILE}" ]'
HELPER_SOURCE = 'source "${IMPLEMENT_STAGED_SUPPORT_RUN_DIR:-scripts}/gh_helpers.sh"'
HELPER_FALLBACK = "type gh_retry &>/dev/null || gh_retry()"


def _step_block(step_name: str) -> list[str]:
	lines = expanded_implement_text().splitlines()
	needle = f"- name: {step_name}"
	for idx, line in enumerate(lines):
		if line.strip() != needle:
			continue
		step_indent = len(line) - len(line.lstrip(" "))
		end = len(lines)
		for j in range(idx + 1, len(lines)):
			candidate = lines[j]
			if candidate.strip().startswith("- name:"):
				indent = len(candidate) - len(candidate.lstrip(" "))
				if indent == step_indent:
					end = j
					break
		return lines[idx:end]
	raise AssertionError(f"Step not found in workflow: {step_name}")


def _extract_run_script(step_name: str) -> str:
	block = _step_block(step_name)
	run_idx = -1
	run_indent = 0
	for i, line in enumerate(block):
		if line.strip() == "run: |":
			run_idx = i
			run_indent = len(line) - len(line.lstrip(" "))
			break
	if run_idx == -1:
		raise AssertionError(f"Step has no run block: {step_name}")

	script_lines: list[str] = []
	for line in block[run_idx + 1 :]:
		if line.strip() == "":
			script_lines.append("")
			continue
		indent = len(line) - len(line.lstrip(" "))
		if indent <= run_indent:
			break
		prefix = " " * (run_indent + 2)
		if line.startswith(prefix):
			script_lines.append(line[len(prefix) :])
		else:
			script_lines.append(line.lstrip())
	return "\n".join(script_lines) + "\n"


def _run_body() -> str:
	return _extract_run_script(STEP_NAME)


def test_files_read_uses_gh_retry_paginate() -> None:
	body = _run_body()
	assert PAGINATED_READ in body
	assert "--jq '.[].filename'" in body


def test_paginated_read_goes_through_temp_file() -> None:
	body = _run_body()
	read_line = next(line for line in body.splitlines() if PAGINATED_READ in line)
	assert '> "${_pr_files_tmp}"' in read_line
	assert 'mv "${_pr_files_tmp}" "${CHANGED_FILES_FILE}"' in body
	assert 'rm -f "${_pr_files_tmp}"' in body


def test_head_ref_read_uses_gh_retry() -> None:
	body = _run_body()
	assert HEAD_REF_READ in body
	code = "\n".join(line for line in body.splitlines() if not line.lstrip().startswith("#"))
	assert "--json headRefName,files" not in code
	assert ".files[].path" not in code


def test_git_fallback_still_present() -> None:
	body = _run_body()
	assert GIT_FALLBACK_GUARD in body
	assert "git show --name-only --pretty=''" in body
	assert body.index(PAGINATED_READ) < body.index(GIT_FALLBACK_GUARD)


def test_helper_sourced_with_fallback() -> None:
	body = _run_body()
	assert HELPER_SOURCE in body
	assert HELPER_FALLBACK in body
	first_use = min(body.index(HEAD_REF_READ), body.index(PAGINATED_READ))
	assert body.index(HELPER_SOURCE) < first_use
	assert body.index(HELPER_FALLBACK) < first_use


def test_section14_comment_present() -> None:
	lines = _run_body().splitlines()
	read_idx = next(i for i, line in enumerate(lines) if PAGINATED_READ in line)
	comment_idx = [
		i for i, line in enumerate(lines[:read_idx]) if line.lstrip().startswith("#") and "§14" in line
	]
	assert comment_idx, "expected a §14 comment above the paginated files read"


def test_step_keys_unchanged() -> None:
	block = "\n".join(_step_block(STEP_NAME))
	assert "id: pr_metadata" in block
	assert (
		"if: env.SKIP_IMPLEMENT != 'true' && steps.commit_changes.outputs.did_commit == 'true'"
		" && steps.create_pr.outputs.pr_url != ''"
	) in block
	for key in ("GH_TOKEN:", "AI_COMMENT_SIGNING_SECRET:", "AI_COMMENT_JOB_TOKEN:"):
		assert key in block
	body = _run_body()
	assert "jq -cn" in body
	for key in (
		"changed_files:",
		"branch:",
		"pr_number:",
		"pr_url:",
		"issue_number:",
		"issue_url:",
		"run_id:",
		"run_attempt:",
	):
		assert key in body


def test_no_inline_repo_expression_in_gh_calls() -> None:
	for line in _run_body().splitlines():
		if "gh pr view" in line or "gh api" in line:
			assert "${{" not in line, line
