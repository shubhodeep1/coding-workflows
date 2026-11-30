#!/usr/bin/env python3
"""Contract tests for the resolver provenance park (issue #10387).

A provenance failure the combined-resolution rule cannot accept parks the
pull request after one run: scripts/review_conflict_resolve.sh writes the
non-retryable AUTOFIX_FAILURE_REASON=conflict_resolver_provenance_rejected
(so the review gate's identical-failure cap stops the head on its first
trusted marker and the next run calls no model) and posts one comment naming
each rejected region. A combined-resolution head commits only after a passing
pre-push gate and a fresh provenance check.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
RESOLVE_SCRIPT = REPO_ROOT / "scripts" / "review_conflict_resolve.sh"
GATE_STEP = REPO_ROOT / "scripts" / "review_autofix_step_evaluate_gate.sh"
HEAL = REPO_ROOT / "scripts" / "workflow_failure_heal.py"
REASON = "conflict_resolver_provenance_rejected"
MARKER_RE = re.compile(r"^<!-- ai:resolver-provenance-rejected:v1 pr=(\d+) head=([0-9a-f]{40}) base=([0-9a-f]{40}) -->$")

FAKE_GH = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "${FAKE_GH_LOG}"
for arg in "$@"; do
  case "${arg}" in
    body=@*) cp -- "${arg#body=@}" "${FAKE_GH_BODY}" ;;
  esac
done
[ "${FAKE_GH_FAIL:-0}" = "1" ] && exit 1
echo '{"id": 1}'
"""


def _src() -> str:
	return RESOLVE_SCRIPT.read_text(encoding="utf-8")


def _function(name: str) -> str:
	match = re.search(rf"^{re.escape(name)}\(\)\n\{{\n.*?\n\}}\n", _src(), re.M | re.S)
	assert match, f"function {name} not found"
	return match.group(0)


def _env(tmp: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
	env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_") and key not in ("BASH_ENV", "ENV")}
	bin_dir = tmp / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text(FAKE_GH, encoding="utf-8")
	gh.chmod(0o755)
	env.update({
		"PATH": f"{bin_dir}:{os.environ['PATH']}",
		"FAKE_GH_LOG": str(tmp / "gh.log"),
		"FAKE_GH_BODY": str(tmp / "gh_body.md"),
		"GIT_CONFIG_GLOBAL": os.devnull,
		"GIT_CONFIG_NOSYSTEM": "1",
		"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
		"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
		"PYTHONDONTWRITEBYTECODE": "1",
		"GITHUB_ENV": str(tmp / "github_env"),
		"GITHUB_REPOSITORY": "o/r",
		"PR_NUMBER": "42",
		"RUNTIME_DIR": str(tmp / "runtime"),
	})
	(tmp / "runtime").mkdir(exist_ok=True)
	(tmp / "github_env").write_text("", encoding="utf-8")
	env.update(extra or {})
	return env


def _git(repo: Path, env: dict[str, str], *args: str, check: bool = True) -> str:
	return subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=check).stdout.strip()


def _merging_repo(tmp: Path, env: dict[str, str]) -> tuple[Path, str, str]:
	if shutil.which("git") is None:
		pytest.skip("git not available")
	repo = tmp / "repo"
	repo.mkdir()
	_git(repo, env, "init", "-q", "-b", "main")
	(repo / "f.txt").write_text("base\n", encoding="utf-8")
	_git(repo, env, "add", "f.txt")
	_git(repo, env, "commit", "-q", "-m", "base")
	_git(repo, env, "checkout", "-q", "-b", "theirs")
	(repo / "f.txt").write_text("theirs\n", encoding="utf-8")
	_git(repo, env, "commit", "-q", "-am", "theirs")
	base = _git(repo, env, "rev-parse", "HEAD")
	_git(repo, env, "checkout", "-q", "main")
	(repo / "f.txt").write_text("ours\n", encoding="utf-8")
	_git(repo, env, "commit", "-q", "-am", "ours")
	head = _git(repo, env, "rev-parse", "HEAD")
	_git(repo, env, "merge", "-q", "--no-edit", "theirs", check=False)
	return repo, head, base


def _run_park(tmp: Path, rows: str, extra: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess[str], dict[str, str], str, str]:
	env = _env(tmp, extra)
	repo, head, base = _merging_repo(tmp, env)
	rows_file = tmp / "rows.tsv"
	rows_file.write_text(rows, encoding="utf-8")
	program = _function("_resolver_provenance_park") + f"_resolver_provenance_park foreign_hunks '{rows_file}'\n"
	proc = subprocess.run(["bash", "-c", program], cwd=repo, env=env, capture_output=True, text=True, check=False)
	return proc, env, head, base


def test_park_sets_reason_and_posts_one_comment_with_marker(tmp_path):
	rows = "scripts/a.sh\t10\t14\tnew_lines_over_budget\nwe ird.txt\t3\t3\toutside_conflict\nbad\tx\t1\tbounds\n"
	proc, env, head, base = _run_park(tmp_path, rows)
	assert proc.returncode == 0, proc.stderr
	assert f"AUTOFIX_FAILURE_REASON={REASON}" in Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")
	calls = Path(env["FAKE_GH_LOG"]).read_text(encoding="utf-8").splitlines()
	assert len(calls) == 1 and calls[0].startswith("api repos/o/r/issues/42/comments -F body=@")
	body = Path(env["FAKE_GH_BODY"]).read_text(encoding="utf-8")
	lines = body.splitlines()
	match = MARKER_RE.match(lines[-1])
	assert match and match.groups() == ("42", head, base)
	assert "- `scripts/a.sh` lines 10..14: new_lines_over_budget" in lines
	# Unsafe paths are redacted; malformed rows are dropped.
	assert "- `redacted` lines 3..3: outside_conflict" in lines
	assert "we ird" not in body and "bad" not in body
	assert "Combined-resolution new-line budget: 5 per conflict block." in lines
	assert "match neither side of the conflict" in body
	assert f"RESOLVER_PROVENANCE_PARK pr=42 head={head} base={base} regions=2 comment=posted reason=foreign_hunks" in proc.stdout


def test_park_post_failure_is_logged_and_still_parks(tmp_path):
	proc, env, head, base = _run_park(tmp_path, "a.sh\t1\t2\toutside_conflict\n", {"FAKE_GH_FAIL": "1"})
	assert proc.returncode == 0
	assert f"AUTOFIX_FAILURE_REASON={REASON}" in Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")
	assert len(Path(env["FAKE_GH_LOG"]).read_text(encoding="utf-8").splitlines()) == 1
	assert "regions=1 comment=failed reason=foreign_hunks" in proc.stdout


def test_park_without_pr_number_skips_the_comment(tmp_path):
	proc, env, _head, _base = _run_park(tmp_path, "a.sh\t1\t2\toutside_conflict\n", {"PR_NUMBER": "x;y"})
	assert proc.returncode == 0
	assert not Path(env["FAKE_GH_LOG"]).exists()
	assert "RESOLVER_PROVENANCE_PARK pr=unknown" in proc.stdout and "comment=skipped reason=no_pr" in proc.stdout
	assert f"AUTOFIX_FAILURE_REASON={REASON}" in Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")


def _run_combined_gate(tmp: Path, status: str, reverify_rc: int = 0, reverify_count: int = 1) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
	env = _env(tmp)
	repo, _head, _base = _merging_repo(tmp, env)
	runtime = Path(env["RUNTIME_DIR"])
	combined = runtime / "combined.tsv"
	combined.write_text("f.txt\t1\t2\t1\t" + json.dumps(["glue"]) + "\n", encoding="utf-8")
	program = (
		f"RESOLVER_PROVENANCE_COMBINED_FILE='{combined}'\n"
		f"RESOLVER_PROVENANCE_REJECTED_FILE='{runtime / 'rejected.tsv'}'\n"
		f"RESOLVER_COMBINED_COMMIT_MSG_FILE='{runtime / 'msg.txt'}'\n"
		f"_resolver_prepush_gate_status='{status}'\n"
		"_provenance_combined_count=1\n_provenance_combined_new_lines=1\n"
		"_verify_resolution_provenance()\n{\n  echo VERIFY_CALLED\n"
		f"  _provenance_combined_count={reverify_count}\n  return {reverify_rc}\n}}\n"
		+ _function("_resolver_provenance_park")
		+ _function("_resolver_combined_commit_message")
		+ _function("_resolver_combined_resolution_gate")
		+ "_resolver_combined_resolution_gate\n"
		+ 'echo "READY=${_resolver_combined_commit_msg_ready}"\n'
	)
	proc = subprocess.run(["bash", "-c", program], cwd=repo, env=env, capture_output=True, text=True, check=False)
	return proc, env


@pytest.mark.parametrize("status", ["fail", "skipped"])
def test_combined_head_without_a_passing_gate_parks(tmp_path, status):
	proc, env = _run_combined_gate(tmp_path, status)
	assert proc.returncode == 1
	expected = f"prepush_{status}"
	assert f"RESOLVER_PROVENANCE_COMBINED outcome=rejected regions=1 new_lines=1 reason={expected}" in proc.stdout
	assert "VERIFY_CALLED" not in proc.stdout
	github_env = Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")
	assert f"AUTOFIX_FAILURE_REASON={REASON}" in github_env and "CONFLICT_RESOLVED=false" in github_env
	body = Path(env["FAKE_GH_BODY"]).read_text(encoding="utf-8")
	assert f"- `f.txt` lines 1..2: {expected}" in body
	assert f"reason=combined_{expected}" in proc.stdout
	# The lead sentence names the gate, not foreign lines.
	assert "did not clear the pre-push test gate" in body and "match neither side" not in body


@pytest.mark.parametrize("status", ["unverified", "bogus"])
def test_combined_head_with_unverified_gate_fails_retryably_without_park(tmp_path, status):
	proc, env = _run_combined_gate(tmp_path, status)
	assert proc.returncode == 1
	assert "RESOLVER_PROVENANCE_COMBINED outcome=rejected regions=1 new_lines=1 reason=prepush_unverified" in proc.stdout
	assert "VERIFY_CALLED" not in proc.stdout
	github_env = Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")
	assert "CONFLICT_RESOLVED=false" in github_env and "AUTOFIX_FAILURE_REASON" not in github_env
	assert not Path(env["FAKE_GH_LOG"]).exists()
	assert "RESOLVER_PROVENANCE_PARK" not in proc.stdout


@pytest.mark.parametrize("rc,count", [(1, 0), (1, 1)])
def test_combined_head_failing_the_recheck_parks(tmp_path, rc, count):
	proc, _env_used = _run_combined_gate(tmp_path, "pass", reverify_rc=rc, reverify_count=count)
	assert proc.returncode == 1
	assert "VERIFY_CALLED" in proc.stdout
	assert "reason=reverify_failed" in proc.stdout


def test_combined_head_made_strict_by_the_repair_turn_takes_the_plain_commit(tmp_path):
	proc, env = _run_combined_gate(tmp_path, "pass", reverify_rc=0, reverify_count=0)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "READY=false" in proc.stdout and "reason=reverify_strict" in proc.stdout
	assert not Path(env["FAKE_GH_LOG"]).exists()
	assert "AUTOFIX_FAILURE_REASON" not in Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")


def test_combined_head_with_passing_gate_gets_the_commit_message(tmp_path):
	proc, env = _run_combined_gate(tmp_path, "pass")
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "READY=true" in proc.stdout
	assert "VERIFY_CALLED" in proc.stdout
	message = (Path(env["RUNTIME_DIR"]) / "msg.txt").read_text(encoding="utf-8").splitlines()
	assert message[0] == "[ai-merge-resolve] resolve merge conflicts"
	assert "- f.txt lines 1..2: 1 new line(s)" in message and "    + glue" in message
	assert message[-1] == "AI-Merge-Resolve-Combined: 1"
	assert not Path(env["FAKE_GH_LOG"]).exists()
	assert "AUTOFIX_FAILURE_REASON" not in Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")


def test_both_rejection_paths_call_the_park():
	src = _src()
	terminal = src.index('echo "::error::Conflict resolver output contains ${_provenance_hunk_count} region(s) matching neither side of the conflict; aborting [ai-merge-resolve] commit."')
	block = src[terminal:src.index("exit 1", terminal) + 6]
	assert block.index('RESOLVER_TERMINAL_EXIT_CLASS="provenance"') < block.index('_resolver_provenance_park "foreign_hunks" "${RESOLVER_PROVENANCE_REJECTED_FILE}"')
	gate = _function("_resolver_combined_resolution_gate")
	assert gate.index('_resolver_provenance_park "combined_${_cg_reason}"') < gate.rindex("exit 1")
	# The transient `unverified` exit returns before the park call.
	assert gate.index('if [ "${_cg_reason}" = "prepush_unverified" ]; then') < gate.index('_resolver_provenance_park "combined_${_cg_reason}"')
	# The park comment carries the marker and never the report body.
	park = _function("_resolver_provenance_park")
	assert "ai:resolver-provenance-rejected:v1 pr=%s head=%s base=%s" in park
	assert "RESOLVER_PROVENANCE_REPORT_FILE" not in park


def _heal_module():
	sys.path.insert(0, str(REPO_ROOT / "scripts"))
	try:
		import workflow_failure_heal as heal  # noqa: PLC0415
	finally:
		sys.path.pop(0)
	return heal


def test_second_run_on_a_parked_head_is_capped_before_any_model_call():
	"""One trusted failure marker with the park reason trips the gate's cap."""
	heal = _heal_module()
	assert REASON in heal.NON_RETRYABLE_FAILURE_REASONS
	head = "a" * 40
	fp = heal.autofix_failure_fingerprint(failure_reason=REASON, evidence_text="Resolver provenance: path=a.sh outcome=foreign_hunks hunks=1")["fp"]
	marker = heal.render_failure_marker(head, REASON, fp, False, "11")
	assert marker
	comments = [{"id": 11, "author_login": "pipeline-bot", "body": f"**AI review/autofix failed**\n\n{marker}"}]
	result = heal.count_identical_failures(comments, head_sha=head, author_login="pipeline-bot")
	assert result["count"] == 1 and result["reason"] == REASON and result["non_retryable"] is True
	forged = [{**comments[0], "author_login": "attacker"}]
	assert heal.count_identical_failures(forged, head_sha=head, author_login="pipeline-bot")["non_retryable"] is False


def test_force_rb_judge_skips_conflict_steps_on_the_park_marker():
	text = GATE_STEP.read_text(encoding="utf-8")
	branch = text.index('elif [ "${frj_marker_reason}" = "conflict_resolver_provenance_rejected" ] \\')
	body = text[branch:text.index("elif", branch + 10)]
	assert '[ "${frj_newest_reason}" = "conflict_resolver_provenance_rejected" ]' in body
	assert 'frj_skip_reason="provenance_rejected_marker"' in body and 'FORCE_RB_JUDGE_CONFLICT_SKIP="true"' in body
	# It runs after the trusted-marker count checks, before the host-only checks.
	assert text.index('frj_skip_reason="no_trusted_marker"') < branch < text.index('frj_skip_reason="reason_mismatch"')
	assert '[ "${frj_marker_reason}" != "conflict_resolver_sandbox_path_host_only" ]' in text
	assert '[ "${frj_newest_reason}" != "conflict_resolver_sandbox_path_host_only" ]' in text
