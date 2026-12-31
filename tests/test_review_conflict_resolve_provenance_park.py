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
	# Accepts both `name()\n{` and `name() {` (the prov_reason mapper uses the latter).
	match = re.search(rf"^{re.escape(name)}\(\)[ \n]\{{\n.*?\n\}}\n", _src(), re.M | re.S)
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
		"PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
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
	# Match the listed token: the marker's hex SHAs can contain "bad".
	assert "we ird" not in body and "`bad`" not in body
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


def _run_combined_gate(
	tmp: Path, status: str, reverify_rc: int = 0, reverify_count: int = 1,
	extra: dict[str, str] | None = None, reverify_extra: str = "", first_skipped: str = "",
	result_json: object = None,
) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
	env = _env(tmp, extra)
	repo, _head, _base = _merging_repo(tmp, env)
	runtime = Path(env["RUNTIME_DIR"])
	combined = runtime / "combined.tsv"
	combined.write_text("f.txt\t1\t2\t1\t" + json.dumps(["glue"]) + "\n", encoding="utf-8")
	# Issue #12670: the gate's newest result.json (dict -> JSON, str -> raw
	# text, "missing"/"symlink" special cases); None leaves the global unset.
	result_line = ""
	if result_json is not None:
		result_path = runtime / "gate_result.json"
		if result_json == "symlink":
			target = runtime / "real_result.json"
			target.write_text(json.dumps(_budget_result()), encoding="utf-8")
			os.symlink(target, result_path)
		elif result_json != "missing":
			text = result_json if isinstance(result_json, str) else json.dumps(result_json)
			result_path.write_text(text, encoding="utf-8")
		result_line = f"_resolver_prepush_gate_result_file='{result_path}'\n"
	program = (
		result_line +
		f"RESOLVER_PROVENANCE_COMBINED_FILE='{combined}'\n"
		f"RESOLVER_PROVENANCE_REJECTED_FILE='{runtime / 'rejected.tsv'}'\n"
		f"RESOLVER_COMBINED_COMMIT_MSG_FILE='{runtime / 'msg.txt'}'\n"
		f"_resolver_prepush_gate_status='{status}'\n"
		"_provenance_combined_count=1\n_provenance_combined_new_lines=1\n"
		f"_provenance_verify_skipped_paths={len(first_skipped.splitlines())}\n"
		f"_provenance_verify_skipped_digests='{first_skipped}'\n"
		"_verify_resolution_provenance()\n{\n  echo VERIFY_CALLED \"recheck=${_provenance_recheck:-0}\"\n"
		f"  _provenance_combined_count={reverify_count}\n{reverify_extra}  return {reverify_rc}\n}}\n"
		+ _function("_resolver_provenance_park")
		+ _function("_resolver_combined_commit_message")
		+ _function("_resolver_terminal_combined_prov_reason")
		+ _function("_resolver_combined_gate_budget_only")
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


@pytest.mark.parametrize(
	"status,prior",
	[
		("unverified", {}),
		("bogus", {}),
		# A prior failure on this head with another reason does not count.
		("unverified", {"GATE_FINGERPRINT_CAP_REASON": "conflict_resolver_failed", "GATE_FINGERPRINT_CAP_COUNT": "1"}),
		("unverified", {"GATE_FINGERPRINT_CAP_REASON": "conflict_resolver_combined_unverified", "GATE_FINGERPRINT_CAP_COUNT": "0"}),
	],
)
def test_combined_head_with_unverified_gate_fails_retryably_without_park(tmp_path, status, prior):
	proc, env = _run_combined_gate(tmp_path, status, extra=prior)
	assert proc.returncode == 1
	assert "RESOLVER_PROVENANCE_COMBINED outcome=rejected regions=1 new_lines=1 reason=prepush_unverified" in proc.stdout
	assert "VERIFY_CALLED" not in proc.stdout
	github_env = Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")
	assert "CONFLICT_RESOLVED=false" in github_env
	# Retryable, but named, so the next run's gate sees it on this head.
	assert "AUTOFIX_FAILURE_REASON=conflict_resolver_combined_unverified" in github_env
	assert REASON not in github_env
	assert not Path(env["FAKE_GH_LOG"]).exists()
	assert "RESOLVER_PROVENANCE_PARK" not in proc.stdout


@pytest.mark.parametrize("status", ["unverified", "bogus"])
def test_second_unverified_gate_on_the_same_head_parks(tmp_path, status):
	prior = {"GATE_FINGERPRINT_CAP_REASON": "conflict_resolver_combined_unverified", "GATE_FINGERPRINT_CAP_COUNT": "1"}
	proc, env = _run_combined_gate(tmp_path, status, extra=prior)
	assert proc.returncode == 1
	github_env = Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")
	assert f"AUTOFIX_FAILURE_REASON={REASON}" in github_env and "CONFLICT_RESOLVED=false" in github_env
	assert "conflict_resolver_combined_unverified" not in github_env
	body = Path(env["FAKE_GH_BODY"]).read_text(encoding="utf-8")
	assert "- `f.txt` lines 1..2: prepush_unverified" in body
	assert "reason=combined_prepush_unverified" in proc.stdout


@pytest.mark.parametrize(
	"reverify_extra",
	["  _provenance_verify_failed_open=true\n", "  _provenance_verify_skipped_paths=1\n"],
	ids=["verify_failed_open", "path_newly_skipped"],
)
def test_combined_head_with_an_unchecked_recheck_parks(tmp_path, reverify_extra):
	# A re-check that returned 0 without reading the tree is not a strict tree.
	proc, env = _run_combined_gate(tmp_path, "pass", reverify_rc=0, reverify_count=0, reverify_extra=reverify_extra)
	assert proc.returncode == 1
	assert "reason=reverify_failed" in proc.stdout and "reverify_strict" not in proc.stdout
	assert f"AUTOFIX_FAILURE_REASON={REASON}" in Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")


def _budget_result(**overrides: object) -> dict:
	"""A budget-only prepush_test_gate.v1 result: two test timeouts, one pass."""
	result: dict = {
		"schema": "prepush_test_gate.v1",
		"status": "unverified",
		"ran": ["ruff", "tests/test_a.py", "tests/test_b.py", "tests/test_c.py"],
		"failures": [],
		"inherited": [],
		"unverified": [
			{"item": "tests/test_b.py", "reason": "timeout"},
			{"item": "tests/test_c.py", "reason": "timeout"},
		],
		"selected": 3,
		"not_run": 2,
		"elapsed_secs": 900.0,
		"timeout_direct": [],
	}
	result.update(overrides)
	return result


DIGEST_A = "a" * 64 + "\n"
DIGEST_B = "b" * 64 + "\n"


@pytest.mark.parametrize(
	"first,recheck_extra,count",
	[
		# The re-check still accepts a combined region but skipped one more path.
		("", "  _provenance_verify_skipped_paths=1\n", 1),
		# Same count, different path: caught by identity.
		(DIGEST_A, f"  _provenance_verify_skipped_paths=1\n  _provenance_verify_skipped_digests='{DIGEST_B}'\n", 1),
		(DIGEST_A, f"  _provenance_verify_skipped_paths=1\n  _provenance_verify_skipped_digests='{DIGEST_B}'\n", 0),
	],
	ids=["combined_left_newly_skipped", "combined_left_swapped_skip", "strict_swapped_skip"],
)
def test_combined_head_with_a_newly_skipped_path_parks(tmp_path, first, recheck_extra, count):
	proc, env = _run_combined_gate(
		tmp_path, "pass", reverify_rc=0, reverify_count=count, reverify_extra=recheck_extra, first_skipped=first,
	)
	assert proc.returncode == 1, proc.stdout + proc.stderr
	assert "reason=reverify_failed" in proc.stdout and "reverify_strict" not in proc.stdout
	assert "READY=" not in proc.stdout
	assert f"AUTOFIX_FAILURE_REASON={REASON}" in Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")


@pytest.mark.parametrize(
	"first,recheck_digests,count,ready",
	[
		(DIGEST_A, DIGEST_A, 1, "READY=true"),
		(DIGEST_A + DIGEST_B, DIGEST_A, 1, "READY=true"),
		(DIGEST_A, DIGEST_A, 0, "READY=false"),
	],
	ids=["same_skip_combined", "fewer_skips_combined", "same_skip_strict"],
)
def test_combined_head_with_the_same_or_fewer_skipped_paths_proceeds(tmp_path, first, recheck_digests, count, ready):
	skipped = len(recheck_digests.splitlines())
	extra = f"  _provenance_verify_skipped_paths={skipped}\n  _provenance_verify_skipped_digests='{recheck_digests}'\n"
	proc, env = _run_combined_gate(tmp_path, "pass", reverify_rc=0, reverify_count=count, reverify_extra=extra, first_skipped=first)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert ready in proc.stdout and "reverify_failed" not in proc.stdout
	assert "AUTOFIX_FAILURE_REASON" not in Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")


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
	# The re-check runs quiet so the accepted lines are not logged twice.
	assert "VERIFY_CALLED recheck=1" in proc.stdout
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
	assert gate.index('if [ "${_cg_reason}" = "prepush_unverified" ] \\') < gate.index('_resolver_provenance_park "combined_${_cg_reason}"')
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


def _frj_branch() -> str:
	text = GATE_STEP.read_text(encoding="utf-8")
	start = text.index('    frj_skip_reason=""\n')
	end_marker = 'echo "AUTOFIX_FORCE_RB_JUDGE_CONFLICT_SKIP pr=${PR_NUMBER}'
	end = text.index("\n", text.index(end_marker, start)) + 1
	return text[start:end]


@pytest.mark.parametrize(
	"newest,expected",
	[(REASON, "outcome=skip reason=provenance_rejected_marker"), ("provider_unavailable", "outcome=run reason=reason_mismatch")],
)
def test_force_rb_judge_branch_skips_the_resolver_on_a_parked_head(tmp_path, newest, expected):
	"""Runs the gate's force_rb_judge branch with a trusted same-head park marker.

	FORCE_RB_JUDGE_CONFLICT_SKIP=true is what keeps the resolver steps (and so
	the resolver model) from running on a stall-poller dispatch."""
	helper = tmp_path / "helper.py"
	helper.write_text(f"print('count=1')\nprint('reason={REASON}')\nprint('newest_reason={newest}')\n", encoding="utf-8")
	program = (
		"set -uo pipefail\n"
		f"PR_NUMBER=42\npr_head_sha_gate={'a' * 40}\nfingerprint_cap_helper='{helper}'\n"
		"FORCE_RB_JUDGE_CONFLICT_SKIP=false\n"
		"gate_fetch_marker_comments()\n{\n  gate_marker_fetch_state=ok\n  gate_marker_comments_file=/dev/null\n  gate_marker_author_login=bot\n}\n"
		+ _frj_branch()
		+ 'echo "SKIP=${FORCE_RB_JUDGE_CONFLICT_SKIP}"\n'
	)
	env = {key: value for key, value in os.environ.items() if key not in ("BASH_ENV", "ENV", "REVIEW_FORCE_RB_JUDGE_HOST_ONLY_SKIP_ENABLED")}
	proc = subprocess.run(["bash", "-c", program], env=env, capture_output=True, text=True, check=False)
	assert proc.returncode == 0, proc.stderr
	assert f"AUTOFIX_FORCE_RB_JUDGE_CONFLICT_SKIP pr=42 head={'a' * 40} {expected}" in proc.stdout
	assert ("SKIP=true" in proc.stdout) is (newest == REASON)
	# The resolver steps are gated on that flag.
	workflow = (REPO_ROOT / ".github" / "workflows" / "review_autofix.yml").read_text(encoding="utf-8")
	step = workflow.index("- name: Run Codex resolver, validate, stage, commit")
	cond_at = workflow.index("\n        if: ", step)
	condition = workflow[cond_at:workflow.index("\n", cond_at + 1)]
	assert "env.AUTOFIX_FORCE_RB_JUDGE_CONFLICT_SKIP != 'true'" in condition


@pytest.mark.parametrize(
	"decision,count,reason",
	[
		("count=1\nreason=conflict_resolver_combined_unverified\nnewest_reason=conflict_resolver_combined_unverified\n", "1", "conflict_resolver_combined_unverified"),
		("count=x\nreason=conflict_resolver_combined_unverified\n", "0", ""),
		("count=1\nreason=Bad;Token\n", "1", ""),
	],
	ids=["forwarded", "parse_error_keeps_defaults", "malformed_reason_dropped"],
)
def test_force_rb_judge_branch_exports_the_same_head_cap_count_and_reason(tmp_path, decision, count, reason):
	"""Issue #10387: a stall-poller dispatch bypasses the cap, but the resolver
	still needs the same-head count and reason to park a second unverified gate."""
	helper = tmp_path / "helper.py"
	helper.write_text("import sys\nsys.stdout.write(" + repr(decision) + ")\n", encoding="utf-8")
	program = (
		"set -uo pipefail\n"
		f"PR_NUMBER=42\npr_head_sha_gate={'a' * 40}\nfingerprint_cap_helper='{helper}'\n"
		"FORCE_RB_JUDGE_CONFLICT_SKIP=false\nFINGERPRINT_CAP_REASON=''\nFINGERPRINT_CAP_COUNT=0\n"
		"gate_fetch_marker_comments()\n{\n  gate_marker_fetch_state=ok\n  gate_marker_comments_file=/dev/null\n  gate_marker_author_login=bot\n}\n"
		+ _frj_branch()
		+ 'echo "CAP_COUNT=${FINGERPRINT_CAP_COUNT} CAP_REASON=${FINGERPRINT_CAP_REASON} SKIP=${FORCE_RB_JUDGE_CONFLICT_SKIP}"\n'
	)
	env = {key: value for key, value in os.environ.items() if key not in ("BASH_ENV", "ENV", "REVIEW_FORCE_RB_JUDGE_HOST_ONLY_SKIP_ENABLED")}
	proc = subprocess.run(["bash", "-c", program], env=env, capture_output=True, text=True, check=False)
	assert proc.returncode == 0, proc.stderr
	assert f"CAP_COUNT={count} CAP_REASON={reason} SKIP=false" in proc.stdout


@pytest.mark.parametrize(
	"marker,expected_skip,expected_reason",
	[
		(REASON, "true", "provenance_rejected_marker"),
		("conflict_resolver_combined_unverified", "false", "reason_mismatch"),
		("conflict_resolver_sandbox_path_host_only", "false", "disabled"),
	],
)
def test_force_rb_judge_branch_ignores_the_host_only_switch_for_10387(tmp_path, marker, expected_skip, expected_reason):
	"""Issue #10387: REVIEW_FORCE_RB_JUDGE_HOST_ONLY_SKIP_ENABLED=false turns
	off only the #6743 host-only skip; the same-head count/reason forwarding
	and the provenance-park skip still run."""
	helper = tmp_path / "helper.py"
	helper.write_text(f"print('count=1')\nprint('reason={marker}')\nprint('newest_reason={marker}')\n", encoding="utf-8")
	program = (
		"set -uo pipefail\n"
		f"PR_NUMBER=42\npr_head_sha_gate={'a' * 40}\nfingerprint_cap_helper='{helper}'\n"
		"FORCE_RB_JUDGE_CONFLICT_SKIP=false\nFINGERPRINT_CAP_REASON=''\nFINGERPRINT_CAP_COUNT=0\n"
		"gate_fetch_marker_comments()\n{\n  gate_marker_fetch_state=ok\n  gate_marker_comments_file=/dev/null\n  gate_marker_author_login=bot\n}\n"
		+ _frj_branch()
		+ 'echo "CAP_COUNT=${FINGERPRINT_CAP_COUNT} CAP_REASON=${FINGERPRINT_CAP_REASON} SKIP=${FORCE_RB_JUDGE_CONFLICT_SKIP}"\n'
	)
	env = {key: value for key, value in os.environ.items() if key not in ("BASH_ENV", "ENV")}
	env["REVIEW_FORCE_RB_JUDGE_HOST_ONLY_SKIP_ENABLED"] = "false"
	proc = subprocess.run(["bash", "-c", program], env=env, capture_output=True, text=True, check=False)
	assert proc.returncode == 0, proc.stderr
	assert f"CAP_COUNT=1 CAP_REASON={marker} SKIP={expected_skip}" in proc.stdout
	assert f"reason={expected_reason} " in proc.stdout


PRIOR_PREFIX = "RESOLVER_PROVENANCE_COMBINED_PRIOR "


@pytest.mark.parametrize(
	"status,prior,expected,parks",
	[
		("unverified", {}, "reason=none count=0", False),
		(
			"unverified",
			{"GATE_FINGERPRINT_CAP_REASON": "conflict_resolver_failed", "GATE_FINGERPRINT_CAP_COUNT": "1"},
			"reason=conflict_resolver_failed count=1", False,
		),
		(
			"unverified",
			{"GATE_FINGERPRINT_CAP_REASON": "conflict_resolver_combined_unverified", "GATE_FINGERPRINT_CAP_COUNT": "1"},
			"reason=conflict_resolver_combined_unverified count=1", True,
		),
		(
			"bogus",
			{"GATE_FINGERPRINT_CAP_REASON": "conflict_resolver_combined_unverified", "GATE_FINGERPRINT_CAP_COUNT": "1"},
			"reason=conflict_resolver_combined_unverified count=1", True,
		),
		(
			"unverified",
			{"GATE_FINGERPRINT_CAP_REASON": "bad reason;x", "GATE_FINGERPRINT_CAP_COUNT": "1"},
			"reason=none count=1", False,
		),
		(
			"unverified",
			{"GATE_FINGERPRINT_CAP_REASON": "Conflict_Resolver", "GATE_FINGERPRINT_CAP_COUNT": "0"},
			"reason=none count=0", False,
		),
		("unverified", {"GATE_FINGERPRINT_CAP_REASON": "::error::x"}, "reason=none count=0", False),
		(
			"unverified",
			{"GATE_FINGERPRINT_CAP_REASON": "conflict_resolver_combined_unverified", "GATE_FINGERPRINT_CAP_COUNT": "x"},
			"reason=conflict_resolver_combined_unverified count=0", False,
		),
	],
	ids=[
		"retry_no_prior", "retry_other_reason", "park", "park_bogus_status",
		"malformed_reason_space", "malformed_reason_upper", "malformed_reason_workflow_command",
		"non_numeric_count",
	],
)
def test_combined_unverified_gate_logs_prior_reason_and_count(tmp_path, status, prior, expected, parks):
	"""Issue #11632: the run log names the prior-failure inputs that chose retry or park."""
	proc, env = _run_combined_gate(tmp_path, status, extra=prior)
	assert proc.returncode == 1, proc.stdout + proc.stderr
	prior_lines = [line for line in proc.stdout.splitlines() if line.startswith(PRIOR_PREFIX)]
	assert prior_lines == [f"{PRIOR_PREFIX}{expected}"]
	assert "::error::x" not in prior_lines[0]
	github_env = Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")
	if parks:
		assert f"AUTOFIX_FAILURE_REASON={REASON}" in github_env
		assert "RESOLVER_PROVENANCE_PARK " in proc.stdout
	else:
		assert "AUTOFIX_FAILURE_REASON=conflict_resolver_combined_unverified" in github_env
		assert REASON not in github_env
		assert "RESOLVER_PROVENANCE_PARK" not in proc.stdout


@pytest.mark.parametrize("status", ["fail", "skipped"])
def test_combined_gate_parking_regardless_of_prior_logs_no_prior_line(tmp_path, status):
	prior = {"GATE_FINGERPRINT_CAP_REASON": "conflict_resolver_combined_unverified", "GATE_FINGERPRINT_CAP_COUNT": "1"}
	proc, _env_used = _run_combined_gate(tmp_path, status, extra=prior)
	assert proc.returncode == 1
	assert "RESOLVER_PROVENANCE_COMBINED_PRIOR" not in proc.stdout


def test_prior_line_is_logged_before_the_retry_or_park_branch():
	gate = _function("_resolver_combined_resolution_gate")
	error_at = gate.index('echo "::error::Conflict resolver combined resolution was not accepted')
	prior_at = gate.index('echo "RESOLVER_PROVENANCE_COMBINED_PRIOR reason=${_cg_prior_reason} count=${_cg_prior_count}"')
	branch_at = gate.index('if [ "${_cg_reason}" = "prepush_unverified" ] \\')
	assert error_at < prior_at < branch_at
	# The reason is allow-listed before it reaches the log.
	assert '[[ "${GATE_FINGERPRINT_CAP_REASON:-}" =~ ^[a-z][a-z0-9_]{0,80}$ ]]' in gate[error_at:prior_at]


# ---------------------------------------------------------------------------
# Budget-only unverified gate (issue #12670)
# ---------------------------------------------------------------------------

BUDGET_ACCEPTED = "RESOLVER_PROVENANCE_COMBINED outcome=accepted regions=1 new_lines=1 reason=prepush_budget_only selected=3 not_run=2"


def test_combined_budget_only_unverified_gate_is_accepted(tmp_path):
	proc, env = _run_combined_gate(tmp_path, "unverified", result_json=_budget_result())
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "READY=true" in proc.stdout
	assert "VERIFY_CALLED recheck=1" in proc.stdout
	assert proc.stdout.splitlines().count(BUDGET_ACCEPTED) == 1
	assert "prepush_unverified" not in proc.stdout
	assert "AUTOFIX_FAILURE_REASON" not in Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")
	assert not Path(env["FAKE_GH_LOG"]).exists()
	assert "RESOLVER_PROVENANCE_PARK" not in proc.stdout
	assert (Path(env["RUNTIME_DIR"]) / "msg.txt").exists()


def test_combined_budget_only_strict_recheck_logs_accepted_after_strict(tmp_path):
	proc, env = _run_combined_gate(tmp_path, "unverified", reverify_count=0, result_json=_budget_result())
	assert proc.returncode == 0, proc.stdout + proc.stderr
	lines = proc.stdout.splitlines()
	strict = lines.index("RESOLVER_PROVENANCE_COMBINED outcome=rejected regions=1 new_lines=1 reason=reverify_strict")
	assert lines[strict + 1] == BUDGET_ACCEPTED
	assert "READY=false" in proc.stdout
	assert "AUTOFIX_FAILURE_REASON" not in Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")


def test_combined_budget_only_failed_recheck_still_parks(tmp_path):
	proc, env = _run_combined_gate(tmp_path, "unverified", reverify_rc=1, result_json=_budget_result())
	assert proc.returncode == 1
	assert "reason=reverify_failed" in proc.stdout and "prepush_budget_only" not in proc.stdout
	assert f"AUTOFIX_FAILURE_REASON={REASON}" in Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")


def _with_unverified(*extra: dict) -> list[dict]:
	return [{"item": "tests/test_b.py", "reason": "timeout"}, *extra]


_REJECTED_RESULTS = {
	"timeout_direct": _budget_result(
		unverified=_with_unverified({"item": "tests/test_c.py", "reason": "timeout_direct"}),
		timeout_direct=["tests/test_c.py"],
	),
	"timeout_direct_list_only": _budget_result(timeout_direct=["tests/test_c.py"]),
	"container_rc_137": {
		"schema": "prepush_test_gate.v1", "status": "unverified", "ran": [], "failures": [], "inherited": [],
		"unverified": [{"item": "gate", "reason": "container_rc_137"}], "selected": 0, "not_run": 0,
	},
	"baseline_names_unreadable": _budget_result(
		unverified=_with_unverified({"item": "tests/test_c.py", "reason": "baseline_names_unreadable"}),
	),
	"hard_end_reached": _budget_result(unverified=_with_unverified({"item": "tests/test_c.py", "reason": "hard_end_reached"})),
	"no_test_command": _budget_result(unverified=_with_unverified({"item": "tests/test_c.py", "reason": "no_test_command"})),
	"no_test_passed": _budget_result(ran=[]),
	"ran_non_string_entry": _budget_result(ran=["tests/test_a.py", 5]),
	"only_static_passed": _budget_result(ran=["ruff", "generate-check", "tests/test_b.py"]),
	"generate_check_timed_out": _budget_result(unverified=_with_unverified({"item": "generate-check", "reason": "timeout"})),
	"ruff_timed_out": _budget_result(unverified=_with_unverified({"item": "ruff", "reason": "timeout"})),
	"ruff_inherited": _budget_result(inherited=[{"test": "ruff"}]),
	"missing_timeout_direct_key": {k: v for k, v in _budget_result().items() if k != "timeout_direct"},
	"wrong_schema": _budget_result(schema="other.v1"),
	"status_mismatch": _budget_result(status="pass"),
	"empty_unverified": _budget_result(unverified=[]),
	"failure_listed": _budget_result(failures=[{"test": "tests/test_a.py"}]),
	"missing_file": "missing",
	"symlink": "symlink",
	"invalid_json": "{not json",
	"not_a_dict": "[]",
}


@pytest.mark.parametrize("name", sorted(_REJECTED_RESULTS))
def test_combined_budget_only_rejections_keep_unverified_path(tmp_path, name):
	proc, env = _run_combined_gate(tmp_path, "unverified", result_json=_REJECTED_RESULTS[name])
	assert proc.returncode == 1
	assert "RESOLVER_PROVENANCE_COMBINED outcome=rejected regions=1 new_lines=1 reason=prepush_unverified" in proc.stdout
	assert "prepush_budget_only" not in proc.stdout
	assert "VERIFY_CALLED" not in proc.stdout
	github_env = Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")
	assert "AUTOFIX_FAILURE_REASON=conflict_resolver_combined_unverified" in github_env
	assert REASON not in github_env


def test_combined_budget_only_caused_failure_parks_as_prepush_fail(tmp_path):
	result = _budget_result(status="fail", failures=[{"test": "tests/test_a.py"}])
	proc, env = _run_combined_gate(tmp_path, "fail", result_json=result)
	assert proc.returncode == 1
	assert "reason=prepush_fail" in proc.stdout and "prepush_budget_only" not in proc.stdout
	assert f"AUTOFIX_FAILURE_REASON={REASON}" in Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")


def test_combined_budget_only_unknown_status_skips_classifier(tmp_path):
	proc, _env_used = _run_combined_gate(tmp_path, "bogus", result_json=_budget_result())
	assert proc.returncode == 1
	assert "reason=prepush_unverified" in proc.stdout and "prepush_budget_only" not in proc.stdout


@pytest.mark.parametrize("value", ["false", "FALSE", " False "])
def test_combined_budget_only_switch_off_keeps_todays_path(tmp_path, value):
	proc, env = _run_combined_gate(
		tmp_path, "unverified", extra={"RESOLVER_COMBINED_ACCEPT_BUDGET_UNVERIFIED": value}, result_json=_budget_result(),
	)
	assert proc.returncode == 1
	assert "reason=prepush_unverified" in proc.stdout and "prepush_budget_only" not in proc.stdout
	assert "::warning::" not in proc.stdout
	assert "AUTOFIX_FAILURE_REASON=conflict_resolver_combined_unverified" in Path(env["GITHUB_ENV"]).read_text(encoding="utf-8")


def test_combined_budget_only_invalid_switch_warns_and_stays_on(tmp_path):
	sentinel = "::error::sentinel_12670"
	proc, _env_used = _run_combined_gate(
		tmp_path, "unverified", extra={"RESOLVER_COMBINED_ACCEPT_BUDGET_UNVERIFIED": sentinel}, result_json=_budget_result(),
	)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "::warning::RESOLVER_COMBINED_ACCEPT_BUDGET_UNVERIFIED is neither true nor false; budget-only acceptance stays on." in proc.stdout
	assert "sentinel_12670" not in proc.stdout
	assert BUDGET_ACCEPTED in proc.stdout


def test_combined_budget_only_counts_are_sanitised(tmp_path):
	proc, _env_used = _run_combined_gate(tmp_path, "unverified", result_json=_budget_result(selected="9; x", not_run=-1))
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "reason=prepush_budget_only selected=unknown not_run=unknown" in proc.stdout


def _hook_summary_check_ids() -> set[str]:
	import ast  # noqa: PLC0415

	hook = REPO_ROOT / "workflow-templates" / ".claude" / "hooks" / "prepush_affected_tests.py"
	tree = ast.parse(hook.read_text(encoding="utf-8"))
	constants: dict[str, str] = {}
	ids = None
	for node in tree.body:
		if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
			name = node.targets[0].id
			if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
				constants[name] = node.value.value
			elif name == "SUMMARY_CHECK_IDS":
				ids = node.value
	assert isinstance(ids, (ast.Tuple, ast.List)), "SUMMARY_CHECK_IDS not found"
	out = set()
	for element in ids.elts:
		if isinstance(element, ast.Constant):
			out.add(element.value)
		else:
			assert isinstance(element, ast.Name) and element.id in constants, ast.dump(element)
			out.add(constants[element.id])
	return out


def test_budget_exempt_ids_match_hook_summary_checks():
	helper = _function("_resolver_combined_gate_budget_only")
	match = re.search(r"^BUDGET_EXEMPT_IDS = frozenset\((\(.*?\))\)$", helper, re.M)
	assert match, "BUDGET_EXEMPT_IDS not found"
	import ast  # noqa: PLC0415

	assert set(ast.literal_eval(match.group(1))) == _hook_summary_check_ids()
