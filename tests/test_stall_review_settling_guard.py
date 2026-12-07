#!/usr/bin/env python3
"""Tests for the standalone retrigger_review settling guard (issue #10503).

Incident (2026-12-01, PR #10462 / issue #10459): the standalone stall ladder
re-dispatched a review for a PR whose review had just passed on head
``4077c727`` and whose single-issue security audit was queued. The extra review
pushed a one-sentence documentation edit and the new head threw the clean audit
away.

``_stall_review_settling_reason`` (scripts/orchestrate_poll_process.sh) now
reports, for the PR's current head:

* ``security_pass_pending audit_run|marker_fresh``: the newest trusted
  ``ai:single-issue-security-pass:v1`` marker is ``status=pending`` for the head
  and a live ``Security Audit (PR #<n>)`` run is in the cached runs blob, or the
  marker is younger than ``STALL_SECURITY_PASS_WAIT_MAX_MINUTES``;
* ``recent_review_success cached|branch_run|pr_named_run``: a review run bound
  to the head succeeded inside ``STALL_RECENT_REVIEW_GRACE_MINUTES``.

The helper is pure (no API calls). These tests extract it with awk, as
``test_retrigger_inflight_direct_fallback.py`` does, and drive it with
controlled inputs and a ``gh`` stub that records every call.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import textwrap
from datetime import datetime, timedelta, timezone
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
POLLER_SCRIPT = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
GH_HELPERS = REPO_ROOT / "scripts" / "gh_helpers.sh"

HEAD = "4077c727" + "a" * 32
OLD_HEAD = "1660f7c2" + "b" * 32
PR = 10462
ISSUE = 10459
HEAD_REF = "ai/issue-10459"
PIPELINE_LOGIN = "pipeline-bot"
REPO = "owner/repo"


def _iso(minutes_ago: float) -> str:
	return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _marker(status: str = "pending", head: str = HEAD, minutes_ago: float = 10, login: str = PIPELINE_LOGIN, cycle: int = 1) -> dict:
	return {"login": login, "created_at": _iso(minutes_ago), "status": status, "head": head, "cycle": cycle}


def _linked(markers: list | None = None, available: bool = True, number: int = PR, head_sha: str = HEAD, pushed_minutes_ago: float | None = 60) -> dict:
	return {
		"number": number,
		"state": "OPEN",
		"merged": False,
		"head_ref": HEAD_REF,
		"head_sha": head_sha,
		"headPushedAt": _iso(pushed_minutes_ago) if pushed_minutes_ago is not None else None,
		"security_pass_markers_available": available,
		"security_pass_markers": markers if markers is not None else [],
	}


def _audit_run(status: str = "queued", head_branch: str | None = "main", path: str = ".github/workflows/security-audit.yml", title: str | None = None, event: str = "workflow_dispatch", created_minutes_ago: float = 5) -> dict:
	return {
		"id": 46744055778,
		"name": "Security Audit",
		"path": path,
		"display_title": title if title is not None else f"Security Audit (PR #{PR})",
		"event": event,
		"status": status,
		"conclusion": None,
		"head_branch": head_branch,
		"head_sha": "c" * 40,
		"created_at": _iso(created_minutes_ago),
		"updated_at": _iso(created_minutes_ago),
	}


def _cached_review_run(updated_minutes_ago: float = 5, head_sha: str = HEAD, conclusion: str = "success", status: str = "completed") -> dict:
	return {
		"id": 46728849757,
		"name": "Internal: AI Review & Autofix",
		"path": ".github/workflows/internal-review.yml",
		"display_title": "AI implementation for issue #10459",
		"event": "pull_request",
		"status": status,
		"conclusion": conclusion,
		"head_branch": HEAD_REF,
		"head_sha": head_sha,
		"created_at": _iso(updated_minutes_ago + 30),
		"updated_at": _iso(updated_minutes_ago),
	}


def _cached_pr_named_run(created_minutes_ago: float = 20, updated_minutes_ago: float = 5) -> dict:
	return {
		"id": 46746706787,
		"name": "Internal: AI Review & Autofix",
		"path": ".github/workflows/internal-review.yml",
		"display_title": f"Internal: AI Review & Autofix [pr:{PR}]",
		"event": "workflow_dispatch",
		"status": "completed",
		"conclusion": "success",
		"head_branch": "main",
		"head_sha": "d" * 40,
		"created_at": _iso(created_minutes_ago),
		"updated_at": _iso(updated_minutes_ago),
	}


def _stash_branch_run(updated_minutes_ago: float = 5, head_sha: str = HEAD) -> dict:
	return {
		"databaseId": 501,
		"status": "completed",
		"conclusion": "success",
		"name": "AI implementation for issue #10459",
		"workflowName": "Internal: AI Review & Autofix",
		"headSha": head_sha,
		"headBranch": HEAD_REF,
		"event": "pull_request",
		"startedAt": _iso(updated_minutes_ago + 20),
		"createdAt": _iso(updated_minutes_ago + 20),
		"updatedAt": _iso(updated_minutes_ago),
	}


def _stash_pr_named_run(created_minutes_ago: float = 20, updated_minutes_ago: float = 5) -> dict:
	return {
		"databaseId": 502,
		"event": "workflow_dispatch",
		"status": "completed",
		"conclusion": "success",
		"displayTitle": f"Internal: AI Review & Autofix [pr:{PR}]",
		"createdAt": _iso(created_minutes_ago),
		"startedAt": _iso(created_minutes_ago),
		"updatedAt": _iso(updated_minutes_ago),
		"headBranch": "main",
		"path": ".github/workflows/internal-review.yml",
	}


_EXTRACT_FN = r"""
extract_fn() {
	local fn="$1" src="$2"
	awk -v fn="${fn}" '
		BEGIN { in_fn=0 }
		$0 ~ "^"fn"\\(\\)" { in_fn=1 }
		in_fn { print }
		in_fn && /^\}$/ { exit }
	' "${src}"
}
"""

_STUBS = r"""
gh() { printf '%s\n' "$*" >> "${GH_CALL_LOG}"; printf ''; return 0; }
gh_retry() { "$@"; }
unblock_trusted_login() {
	printf 'unblock_trusted_login\n' >> "${GH_CALL_LOG}"
	UNBLOCK_TRUSTED_LOGIN_STATE="resolved"
	return 0
}
"""


def _run_bash(script: str, cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
	full_env = os.environ.copy()
	for key in ("BASH_ENV", "ENV", "STALL_SECURITY_PASS_WAIT_MAX_MINUTES", "STALL_RECENT_REVIEW_GRACE_MINUTES",
	            "UNBLOCK_TRUSTED_LOGIN", "UNBLOCK_TRUSTED_LOGIN_STATE", "ZOMBIE_RUN_MAX_QUEUED_HOURS"):
		full_env.pop(key, None)
	full_env["PYTHONDONTWRITEBYTECODE"] = "1"
	full_env["GITHUB_REPOSITORY"] = REPO
	if env:
		full_env.update(env)
	return subprocess.run(["bash", "-c", script], cwd=cwd, env=full_env, capture_output=True, text=True)


def _bootstrap(tmp: Path, functions: list[tuple[str, Path]]) -> None:
	lines = ["set -euo pipefail", _EXTRACT_FN, ": > helpers.sh"]
	for fn, src in functions:
		lines.append(f"extract_fn '{fn}' '{src}' >> helpers.sh")
	r = _run_bash("\n".join(lines), cwd=tmp)
	assert r.returncode == 0, f"extraction failed: {r.stderr}"
	body = (tmp / "helpers.sh").read_text(encoding="utf-8")
	for fn, _src in functions:
		assert f"{fn}()" in body, f"missing {fn} in helpers.sh"


_HELPER_FUNCTIONS = [
	("_stall_review_settling_reason", POLLER_SCRIPT),
	("_pr_named_review_trust_jq_def", POLLER_SCRIPT),
	("_standalone_state_trusted_login", POLLER_SCRIPT),
	("zombie_queued_cutoff_epoch", GH_HELPERS),
	("zombie_queued_jq_def", GH_HELPERS),
]


def _reason(
	linked: dict | None = None,
	blob_runs: list | None = None,
	stash: dict | str | None = None,
	login: str = PIPELINE_LOGIN,
	env: dict[str, str] | None = None,
	head_sha: str = HEAD,
	raw_linked: str | None = None,
	raw_blob: str | None = None,
) -> tuple[str, str, list[str]]:
	"""Run the helper; return (stdout, stderr, recorded gh/login calls)."""
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp, _HELPER_FUNCTIONS)
		(tmp / "linked.json").write_text(raw_linked if raw_linked is not None else json.dumps(linked), encoding="utf-8")
		(tmp / "blob.json").write_text(
			raw_blob if raw_blob is not None else json.dumps({"workflow_runs": blob_runs or []}), encoding="utf-8"
		)
		stash_arg = ""
		if stash is not None:
			(tmp / "stash.json").write_text(stash if isinstance(stash, str) else json.dumps(stash), encoding="utf-8")
			stash_arg = str(tmp / "stash.json")
		call_log = tmp / "gh_calls.log"
		call_log.write_text("", encoding="utf-8")
		full_env = {"GH_CALL_LOG": str(call_log)}
		if login:
			full_env["UNBLOCK_TRUSTED_LOGIN"] = login
			full_env["UNBLOCK_TRUSTED_LOGIN_STATE"] = "resolved"
		else:
			full_env["UNBLOCK_TRUSTED_LOGIN_STATE"] = "resolved"
		if env:
			full_env.update(env)
		script = textwrap.dedent(f"""
		set -euo pipefail
		{_STUBS}
		source helpers.sh
		_stall_review_settling_reason '{ISSUE}' '{PR}' '{head_sha}' '{HEAD_REF}' "$(cat linked.json)" "$(cat blob.json)" '{stash_arg}' 'main' "$(date +%s)"
		""")
		r = _run_bash(script, cwd=tmp, env=full_env)
		assert r.returncode == 0, f"helper exited {r.returncode}: {r.stderr}"
		calls = [line for line in call_log.read_text(encoding="utf-8").splitlines() if line.strip()]
		return r.stdout.strip(), r.stderr, calls


# ---------------------------------------------------------------------------
# Guard A: security_pass_pending
# ---------------------------------------------------------------------------

def test_pending_marker_with_queued_audit_run_skips():
	out, _err, calls = _reason(_linked([_marker()]), [_audit_run("queued")])
	assert out == "security_pass_pending audit_run"
	assert calls == [], f"the guard must make no API call: {calls}"


def test_pending_marker_with_in_progress_audit_run_and_null_branch_skips():
	out, _err, _calls = _reason(_linked([_marker(minutes_ago=400)]), [_audit_run("in_progress", head_branch=None)])
	assert out == "security_pass_pending audit_run"


def test_consumer_audit_run_skips_past_marker_bound():
	# Consumer repos dispatch ai-security-audit.yml titled "AI Security Audit (PR #<n>)".
	run = _audit_run("queued", path=".github/workflows/ai-security-audit.yml", title=f"AI Security Audit (PR #{PR})")
	out, _err, calls = _reason(_linked([_marker(minutes_ago=400)]), [run])
	assert out == "security_pass_pending audit_run"
	assert calls == []


def test_mismatched_audit_path_and_title_pair_does_not_count():
	marker = [_marker(minutes_ago=400)]
	for run in (
		_audit_run("queued", path=".github/workflows/ai-security-audit.yml"),
		_audit_run("queued", title=f"AI Security Audit (PR #{PR})"),
	):
		out, _err, _calls = _reason(_linked(marker), [run])
		assert out == "", f"run must not count: {run}"


def test_fresh_pending_marker_without_run_skips_as_marker_fresh():
	out, _err, _calls = _reason(_linked([_marker(minutes_ago=30)]), [])
	assert out == "security_pass_pending marker_fresh"


def test_pending_marker_past_bound_without_run_acts():
	out, _err, _calls = _reason(_linked([_marker(minutes_ago=200)]), [])
	assert out == ""


def test_marker_for_older_head_acts():
	out, _err, _calls = _reason(_linked([_marker(head=OLD_HEAD)]), [_audit_run("queued")])
	assert out == ""


def test_untrusted_marker_is_ignored():
	out, _err, _calls = _reason(_linked([_marker(login="mallory")]), [_audit_run("queued")])
	assert out == ""


def test_empty_trusted_login_trusts_no_marker():
	out, _err, _calls = _reason(_linked([_marker(login="")]), [_audit_run("queued")], login="")
	assert out == ""


def test_newest_trusted_marker_clean_acts():
	markers = [_marker("pending", minutes_ago=40), _marker("clean", minutes_ago=10)]
	out, _err, _calls = _reason(_linked(markers), [_audit_run("queued")])
	assert out == ""


def test_newer_untrusted_marker_does_not_mask_trusted_pending():
	markers = [_marker("pending", minutes_ago=40), _marker("clean", minutes_ago=5, login="mallory")]
	out, _err, _calls = _reason(_linked(markers), [_audit_run("queued")])
	assert out == "security_pass_pending audit_run"


def test_audit_run_provenance_is_checked():
	marker = [_marker(minutes_ago=400)]
	for run in (
		_audit_run("queued", head_branch="attacker-branch"),
		_audit_run("queued", path=".github/workflows/other.yml"),
		_audit_run("queued", title="Security Audit (PR #1)"),
		_audit_run("queued", event="push"),
		_audit_run("completed"),
	):
		out, _err, _calls = _reason(_linked(marker), [run])
		assert out == "", f"run must not count: {run}"


def test_wedged_queued_audit_run_is_not_live():
	run = _audit_run("queued", created_minutes_ago=60 * 30)
	out, _err, _calls = _reason(_linked([_marker(minutes_ago=400)]), [run])
	assert out == ""


def test_markers_unavailable_fails_open():
	out, _err, _calls = _reason(_linked([_marker()], available=False), [_audit_run("queued")])
	assert out == ""


def test_retargeted_pr_fails_open():
	out, _err, _calls = _reason(_linked([_marker()], number=PR + 1), [_audit_run("queued")])
	assert out == ""


def test_security_wait_zero_turns_guard_a_off():
	out, _err, _calls = _reason(
		_linked([_marker()]), [_audit_run("queued")], env={"STALL_SECURITY_PASS_WAIT_MAX_MINUTES": "0"}
	)
	assert out == ""


def test_invalid_security_wait_warns_and_uses_default():
	out, err, _calls = _reason(
		_linked([_marker(minutes_ago=30)]), [], env={"STALL_SECURITY_PASS_WAIT_MAX_MINUTES": "soon"}
	)
	assert out == "security_pass_pending marker_fresh"
	assert "::warning::STALL_SECURITY_PASS_WAIT_MAX_MINUTES is not a non-negative integer; using 180." in err


# ---------------------------------------------------------------------------
# Guard B: recent_review_success
# ---------------------------------------------------------------------------

def test_recent_branch_run_success_in_stash_skips():
	out, _err, calls = _reason(_linked(), [], stash={"branch": [_stash_branch_run(5)], "pr_named": None})
	assert out == "recent_review_success branch_run"
	assert calls == []


def test_branch_run_success_outside_grace_acts():
	out, _err, _calls = _reason(_linked(), [], stash={"branch": [_stash_branch_run(45)], "pr_named": None})
	assert out == ""


def test_branch_run_success_on_moved_head_acts():
	out, _err, _calls = _reason(_linked(), [], stash={"branch": [_stash_branch_run(5, head_sha=OLD_HEAD)], "pr_named": None})
	assert out == ""


def test_failed_review_run_does_not_count():
	run = _stash_branch_run(5)
	run["conclusion"] = "failure"
	out, _err, _calls = _reason(_linked(), [], stash={"branch": [run], "pr_named": None})
	assert out == ""


def test_pr_named_success_after_head_push_skips():
	out, _err, _calls = _reason(
		_linked(pushed_minutes_ago=60), [], stash={"branch": [], "pr_named": [_stash_pr_named_run(20, 5)]}
	)
	assert out == "recent_review_success pr_named_run"


def test_pr_named_success_before_head_push_acts():
	out, _err, _calls = _reason(
		_linked(pushed_minutes_ago=10), [], stash={"branch": [], "pr_named": [_stash_pr_named_run(20, 5)]}
	)
	assert out == ""


def test_pr_named_success_without_head_push_time_acts():
	out, _err, _calls = _reason(
		_linked(pushed_minutes_ago=None), [], stash={"branch": [], "pr_named": [_stash_pr_named_run(20, 5)]}
	)
	assert out == ""


def test_pr_named_success_with_linked_pr_on_other_head_acts():
	out, _err, _calls = _reason(
		_linked(head_sha=OLD_HEAD), [], stash={"branch": [], "pr_named": [_stash_pr_named_run(20, 5)]}
	)
	assert out == ""


def test_cached_blob_branch_run_success_skips():
	out, _err, _calls = _reason(_linked(), [_cached_review_run(5)])
	assert out == "recent_review_success cached"


def test_cached_blob_pr_named_run_success_skips():
	out, _err, _calls = _reason(_linked(pushed_minutes_ago=60), [_cached_pr_named_run(20, 5)])
	assert out == "recent_review_success cached"


def test_cached_blob_run_outside_window_or_other_head_acts():
	out, _err, _calls = _reason(_linked(), [_cached_review_run(45), _cached_review_run(5, head_sha=OLD_HEAD)])
	assert out == ""


def test_grace_zero_turns_guard_b_off():
	out, _err, _calls = _reason(
		_linked(), [_cached_review_run(5)], env={"STALL_RECENT_REVIEW_GRACE_MINUTES": "0"}
	)
	assert out == ""


def test_invalid_grace_warns_and_uses_default():
	out, err, _calls = _reason(_linked(), [_cached_review_run(5)], env={"STALL_RECENT_REVIEW_GRACE_MINUTES": "-1"})
	assert out == "recent_review_success cached"
	assert "::warning::STALL_RECENT_REVIEW_GRACE_MINUTES is not a non-negative integer; using 30." in err


def test_guard_a_is_checked_before_guard_b():
	out, _err, _calls = _reason(_linked([_marker()]), [_audit_run("queued"), _cached_review_run(5)])
	assert out == "security_pass_pending audit_run"


# ---------------------------------------------------------------------------
# Fail open
# ---------------------------------------------------------------------------

def test_malformed_inputs_fail_open():
	out, _err, _calls = _reason(raw_linked="not json", raw_blob="{broken", stash="also broken")
	assert out == ""


def test_malformed_blob_does_not_hide_stash():
	out, _err, _calls = _reason(_linked(), raw_blob="{broken", stash={"branch": [_stash_branch_run(5)], "pr_named": None})
	assert out == "recent_review_success branch_run"


def test_invalid_head_sha_fails_open():
	out, _err, _calls = _reason(_linked([_marker()]), [_audit_run("queued")], head_sha="unknown")
	assert out == ""


def test_null_linked_pr_and_no_runs_fail_open():
	out, _err, calls = _reason(None, [])
	assert out == ""
	assert calls == []


# ---------------------------------------------------------------------------
# Candidate-details GraphQL projection (the marker source)
# ---------------------------------------------------------------------------

def _graphql_projection(pr_comments) -> tuple[dict, str]:
	pr_source = {
		"__typename": "PullRequest",
		"number": PR,
		"state": "OPEN",
		"merged": False,
		"isDraft": False,
		"title": "AI implementation for issue #10459",
		"labels": {"nodes": []},
		"repository": {"nameWithOwner": REPO},
		"mergedAt": None,
		"headRefName": HEAD_REF,
		"baseRefName": "main",
		"headRefOid": HEAD,
		"mergeable": "MERGEABLE",
		"mergeStateStatus": "CLEAN",
		"mergeCommit": None,
		"commits": {"nodes": [{"commit": {"pushedDate": None, "committedDate": "2026-12-01T21:00:00Z"}}]},
	}
	if pr_comments is not None:
		pr_source["comments"] = {"nodes": pr_comments}
	response = {"data": {"repository": {"i0": {
		"number": ISSUE,
		"title": "t",
		"state": "OPEN",
		"stateReason": None,
		"createdAt": "2026-12-01T10:00:00Z",
		"body": "b",
		"author": {"login": "someone"},
		"authorAssociation": "OWNER",
		"lastEditedAt": None,
		"labels": {"nodes": [{"name": "ai:done"}], "pageInfo": {"hasNextPage": False}},
		"comments": {"nodes": []},
		"timelineItems": {"pageInfo": {"hasPreviousPage": False}, "nodes": [{"willCloseTarget": True, "source": pr_source}]},
	}}}}
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		_bootstrap(tmp, [("_fetch_candidate_issue_details_graphql", POLLER_SCRIPT)])
		(tmp / "resp.json").write_text(json.dumps(response), encoding="utf-8")
		script = textwrap.dedent(f"""
		set -euo pipefail
		gh_retry() {{ "$@"; }}
		gh() {{ printf '%s\\n' "$*" >> query.log; cat resp.json; }}
		source helpers.sh
		_fetch_candidate_issue_details_graphql '[{ISSUE}]'
		""")
		r = _run_bash(script, cwd=tmp)
		assert r.returncode == 0, r.stderr
		query = (tmp / "query.log").read_text(encoding="utf-8")
		return json.loads(r.stdout), query


def test_graphql_query_requests_pr_comments_in_same_batch():
	_out, query = _graphql_projection([])
	assert query.count("graphql") == 1, "one batched request, no per-PR call"
	assert "comments(last: 20) { nodes { body createdAt url author { login } } }" in query


def test_graphql_projection_parses_markers_and_drops_other_comments():
	comments = [
		{"body": "Nice change", "createdAt": "2026-12-01T20:00:00Z", "url": "u1", "author": {"login": PIPELINE_LOGIN}},
		{
			"body": f"Single-issue security pass started.\r\n\r\n<!-- ai:single-issue-security-pass:v1 status=pending head={HEAD} cycle=1 -->\r\n",
			"createdAt": "2026-12-01T21:00:00Z",
			"url": "u2",
			"author": {"login": PIPELINE_LOGIN},
		},
		{
			# Marker not on the last non-empty line: ignored.
			"body": f"<!-- ai:single-issue-security-pass:v1 status=clean head={HEAD} cycle=1 -->\ntrailing text",
			"createdAt": "2026-12-01T21:10:00Z",
			"url": "u3",
			"author": {"login": "mallory"},
		},
		{
			# Short head: ignored.
			"body": "<!-- ai:single-issue-security-pass:v1 status=clean head=abc cycle=1 -->",
			"createdAt": "2026-12-01T21:20:00Z",
			"url": "u4",
			"author": {"login": "mallory"},
		},
	]
	out, _query = _graphql_projection(comments)
	linked = out[str(ISSUE)]["linked_pr"]
	assert linked["security_pass_markers_available"] is True
	assert linked["security_pass_markers"] == [
		{"login": PIPELINE_LOGIN, "created_at": "2026-12-01T21:00:00Z", "status": "pending", "head": HEAD, "cycle": 1}
	]
	# Existing keys are unchanged.
	assert linked["number"] == PR and linked["head_sha"] == HEAD and linked["head_ref"] == HEAD_REF
	assert "body" not in json.dumps(linked["security_pass_markers"])


def test_graphql_projection_missing_comments_marks_markers_unavailable():
	out, _query = _graphql_projection(None)
	linked = out[str(ISSUE)]["linked_pr"]
	assert linked["security_pass_markers_available"] is False
	assert linked["security_pass_markers"] == []


# ---------------------------------------------------------------------------
# Standalone arm wiring (source contract)
# ---------------------------------------------------------------------------

def _standalone_retrigger_arm() -> str:
	source = POLLER_SCRIPT.read_text(encoding="utf-8")
	start = source.index("run_standalone_stall_recovery() {")
	arm = source.index("      retrigger_review)\n", start)
	end = source.index("      attempt_merge)\n", arm)
	return source[arm:end]


def test_standalone_arm_logs_settling_skip_and_dispatches_nothing():
	arm = _standalone_retrigger_arm()
	assert (
		'echo "STALL_SKIP issue=${issue_num} reason=${_std_rtr_skip_reason} pr=${pr_num} '
		'head=${_std_rtr_settling_head} detail=${_std_rtr_skip_detail} phase=${phase} '
		'action=none requested_action=retrigger_review"'
	) in arm
	assert 'STALL_RECOVERY_EFFECTIVE_ACTION="retrigger_review_skipped_settling"' in arm
	settling = arm.index('elif [ -n "${_std_rtr_settling}" ]; then')
	dispatch = arm.index('_dispatch_review_for_conflicts "${pr_num}" "${head_ref}"')
	assert settling < dispatch, "the settling skip must be decided before the dispatch-first branch"
	# The settling skip is not reported as a failed push.
	assert '!= "retrigger_review_skipped_settling"' in arm


def test_standalone_arm_passes_stash_only_to_its_own_direct_check():
	arm = _standalone_retrigger_arm()
	assert '_STALL_DI_RUNS_STASH_FILE="${_std_rtr_runs_stash_file}" _direct_inflight_review_run_on_branch "${head_ref}" "${pr_num}"' in arm
	assert "_stall_review_settling_reason " in arm
	source = POLLER_SCRIPT.read_text(encoding="utf-8")
	# The managed executor keeps its direct check without the stash.
	assert source.count("_STALL_DI_RUNS_STASH_FILE=") == 1


def main() -> int:
	test_funcs = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
	passed = 0
	failed = 0
	for func in test_funcs:
		try:
			func()
			print(f"  PASS  {func.__name__}")
			passed += 1
		except Exception as e:  # noqa: BLE001
			print(f"  FAIL  {func.__name__}: {e}")
			failed += 1
	print(f"\n{passed} passed, {failed} failed, {passed + failed} total")
	return 1 if failed > 0 else 0


if __name__ == "__main__":
	raise SystemExit(main())
