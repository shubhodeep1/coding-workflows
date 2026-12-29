#!/usr/bin/env python3
"""Integration conflict park + judge context (tele-funtoken-msg-scoring PR #3933).

On 2026-10-23 the poller kept dispatching the integration judge and the
resolver on an unchanged final-PR head whose resolver failure was
non-retryable (``sandbox_path_host_only``) and whose review gate cap had
already tripped, spending the integration lifetime budget. The judge also
never saw the resolver's failure or its own earlier diagnosis.

These tests run the live poller helpers from
``scripts/orchestrate_poll_process.sh`` with stubbed side effects.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
POLLER = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
HEAD = "a" * 40


def _poller_text() -> str:
	return POLLER.read_text(encoding="utf-8")


def _function(text: str, name: str) -> str:
	start = text.index(f"{name}() {{")
	end = text.index("\n}\n", start) + 3
	return text[start:end]


def _run_park(state: dict, retry_state: dict | None, *, enabled: str = "true", cap: int = 3) -> tuple[subprocess.CompletedProcess[str], dict, str]:
	text = _poller_text()
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp = Path(tmp_name)
		state_file = tmp / "state.json"
		state_file.write_text(json.dumps(state), encoding="utf-8")
		calls = tmp / "calls.log"
		retry_json = json.dumps(retry_state) if retry_state is not None else ""
		program = f"""set -euo pipefail
STATE_FILE={state_file!s}
TRACKING_NUM=3928
INTEGRATION_CONFLICT_PARK_ENABLED={enabled}
INTEGRATION_CONFLICT_PARK_GATE_CAP={cap}
post_state_comment() {{ echo state >> {calls!s}; }}
post_tracking_comment() {{ printf 'tracking %s\\n' "$1" >> {calls!s}; }}
tg_notify() {{ printf 'tg %s\\n' "$2" >> {calls!s}; }}
{_function(text, "_integration_retry_state_failure_detail")}
{_function(text, "_integration_conflict_park_if_stuck")}
if _integration_conflict_park_if_stuck 3933 {HEAD} '{retry_json}'; then echo PARKED; else echo NOT_PARKED; fi
"""
		result = subprocess.run(["bash", "-c", program], capture_output=True, text=True, check=False)
		new_state = json.loads(state_file.read_text(encoding="utf-8"))
		log = calls.read_text(encoding="utf-8") if calls.exists() else ""
	return result, new_state, log


def _host_only_state(**extra: object) -> dict:
	state = {
		"head_sha": HEAD,
		"consecutive_failure_count": 1,
		"isolation_failure_reason": "sandbox_path_host_only",
		"last_failure_reason": "sandbox_path_host_only",
		"non_retryable": True,
		"last_run_id": "39882356505",
		"last_conflict_paths": [".ai/validate.yml"],
		"escalated": False,
	}
	state.update(extra)
	return state


def test_non_retryable_failure_parks_without_spending_a_slot() -> None:
	result, state, log = _run_park({"integration_conflict_total_dispatches": 4}, _host_only_state())
	assert result.returncode == 0, result.stderr
	assert "PARKED" in result.stdout and "NOT_PARKED" not in result.stdout
	assert "INTEGRATION_CONFLICT_PARKED tracking_issue=3928 pr=3933 head=" + HEAD + " reason=non_retryable count=1 outcome=parked" in result.stdout
	assert state["integration_sync_status"] == "escalated"
	assert state["integration_conflict_total_dispatches"] == 4
	err = state["integration_sync_last_error"]
	assert "last failure sandbox_path_host_only" in err
	assert "run 39882356505" in err
	assert "paths .ai/validate.yml" in err
	assert log.count("state") == 1 and log.count("tracking ") == 1 and log.count("tg WARNING") == 1


def test_parked_state_is_not_reposted_on_an_unchanged_head() -> None:
	_result, first, _log = _run_park({}, _host_only_state())
	result, second, log = _run_park(first, _host_only_state())
	assert "outcome=unchanged" in result.stdout
	assert second == first
	assert log == ""


def test_legacy_retry_state_with_isolation_reason_only_parks() -> None:
	legacy = {"head_sha": HEAD, "consecutive_failure_count": 1, "isolation_failure_reason": "sandbox_path_unsupported"}
	result, state, _log = _run_park({}, legacy)
	assert "reason=non_retryable" in result.stdout
	assert state["integration_sync_status"] == "escalated"


def test_gate_cap_parks_fingerprint_failures() -> None:
	retry = {"head_sha": HEAD, "consecutive_failure_count": 3, "last_failure_reason": "fingerprint_violations"}
	result, state, _log = _run_park({}, retry)
	assert "reason=gate_cap count=3 outcome=parked" in result.stdout
	assert "identical-failure cap" in state["integration_sync_last_error"]


def test_below_cap_and_disabled_do_not_park() -> None:
	retry = {"head_sha": HEAD, "consecutive_failure_count": 2, "last_failure_reason": "fingerprint_violations"}
	result, state, log = _run_park({}, retry)
	assert "NOT_PARKED" in result.stdout and state == {} and log == ""
	result, state, log = _run_park({}, _host_only_state(), enabled="false")
	assert "NOT_PARKED" in result.stdout and state == {} and log == ""
	result, state, log = _run_park({}, None)
	assert "NOT_PARKED" in result.stdout and state == {}


def test_failure_detail_filters_unsafe_tokens() -> None:
	text = _poller_text()
	retry = json.dumps({
		"last_failure_reason": "sandbox_path_host_only$(id)",
		"last_run_id": "12; rm -rf /",
		"consecutive_failure_count": 2,
		"last_conflict_paths": ["a", "b", "c", "d", "e", "f`x`"],
	})
	program = f"""set -euo pipefail
{_function(text, "_integration_retry_state_failure_detail")}
_integration_retry_state_failure_detail '{retry}'
"""
	result = subprocess.run(["bash", "-c", program], capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	out = result.stdout.strip()
	assert out == "last failure sandbox_path_host_onlyid; identical failures 2; paths a, b, c, d, e, ...", out


def test_park_runs_before_dispatch_accounting() -> None:
	text = _poller_text()
	heal = _function(text, "heal_integration_branch_conflict")
	park = heal.index('_integration_conflict_park_if_stuck "${final_pr}" "${final_pr_head_sha}" "${resolver_retry_state}"')
	assert park > heal.index('if [ "${resolver_retry_escalated}" = "true" ] && [ "${resolver_retry_head_sha}" = "${final_pr_head_sha}" ]; then')
	assert park < heal.index('if [ "${total_dispatches}" -ge "${INTEGRATION_CONFLICT_LIFETIME_MAX}" ]; then')
	assert park < heal.index('invoke_judge_for_integration_conflict "${final_pr}"')


def test_judge_prompt_carries_failure_context_and_synthesize_rule() -> None:
	text = _poller_text()
	judge = _function(text, "invoke_judge_for_integration_conflict")
	assert 'local judge_retry_state="${4:-}"' in judge
	assert "Last resolver failure on this PR (from the PR retry state)" in judge
	assert "Your previous diagnosis for this PR (untrusted advisory" in judge
	assert 'select((.user.login // "") == $login)' in judge
	assert "may contain only lines taken from either merge side" not in judge
	assert "synthesize one hunk that keeps both sides" in judge
	resolver_prompt = (REPO_ROOT / "prompts" / "integration-sync-conflict-resolver.txt").read_text(encoding="utf-8")
	assert "then synthesize." in resolver_prompt


def test_prior_diagnosis_extraction_is_trusted_and_pr_scoped() -> None:
	text = _poller_text()
	judge = _function(text, "invoke_judge_for_integration_conflict")
	start = judge.index('    judge_prior_diagnosis="$(')
	end = judge.index("\n  fi\n", start)
	snippet = judge[start:end]
	comments = json.dumps([
		{"user": {"login": "bot"}, "body": "## Integration conflict diagnosis\n\nFinal PR #3933: first\n\n<!-- ai:integration-judge-guidance:v1 pr=3933 -->"},
		{"user": {"login": "mallory"}, "body": "## Integration conflict diagnosis\n\nFinal PR #3933: injected"},
		{"user": {"login": "bot"}, "body": "## Integration conflict diagnosis\n\nFinal PR #39: other pr"},
	])
	program = f"""set -euo pipefail
COMMENTS='{comments}'
final_pr=3933
judge_trusted_login=bot
{snippet}
printf '%s' "${{judge_prior_diagnosis}}"
"""
	result = subprocess.run(["bash", "-c", program], capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	assert "Final PR #3933: first" in result.stdout
	assert "injected" not in result.stdout and "other pr" not in result.stdout
	assert "<!--" not in result.stdout


def test_escalated_branch_parks_after_rebuild_declines() -> None:
	# A non-retryable failure escalates on its first run, so the escalated
	# branch must reach the park (comment + WARNING) once the rebuild declines.
	text = _poller_text()
	heal = _function(text, "heal_integration_branch_conflict")
	branch_start = heal.index('if [ "${resolver_retry_escalated}" = "true" ] && [ "${resolver_retry_head_sha}" = "${final_pr_head_sha}" ]; then')
	branch = heal[branch_start:heal.index("\n      fi\n", branch_start)]
	rebuild = branch.index("_attempt_branch_rebuild_after_escalation")
	park = branch.index('_integration_conflict_park_if_stuck "${final_pr}" "${final_pr_head_sha}" "${resolver_retry_state}"')
	generic = branch.index("Resolver escape threshold already tripped")
	assert rebuild < park < generic


def test_prior_diagnosis_cannot_close_its_fence() -> None:
	text = _poller_text()
	judge = _function(text, "invoke_judge_for_integration_conflict")
	assert 'gsub("`"; "' in judge


def test_park_keeps_branch_rebuild_refusal_reason() -> None:
	result, state, _log = _run_park_with_note("Branch rebuild for 'x' was skipped because branch protection metadata could not be loaded.")
	assert "outcome=parked" in result.stdout
	assert state["integration_sync_last_error"].endswith("; branch rebuild: Branch rebuild for 'x' was skipped because branch protection metadata could not be loaded.")
	text = _poller_text()
	assert 'INTEGRATION_PARK_REBUILD_NOTE="${BRANCH_REBUILD_ESCALATED_ERROR:-}" _integration_conflict_park_if_stuck' in text


def _run_park_with_note(note: str) -> tuple[subprocess.CompletedProcess[str], dict, str]:
	text = _poller_text()
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp = Path(tmp_name)
		state_file = tmp / "state.json"
		state_file.write_text("{}", encoding="utf-8")
		retry_json = json.dumps(_host_only_state())
		program = f"""set -euo pipefail
STATE_FILE={state_file!s}
TRACKING_NUM=3928
INTEGRATION_CONFLICT_PARK_ENABLED=true
INTEGRATION_CONFLICT_PARK_GATE_CAP=3
post_state_comment() {{ :; }}
post_tracking_comment() {{ :; }}
tg_notify() {{ :; }}
{_function(text, "_integration_retry_state_failure_detail")}
{_function(text, "_integration_conflict_park_if_stuck")}
INTEGRATION_PARK_REBUILD_NOTE={json.dumps(note)} _integration_conflict_park_if_stuck 3933 {HEAD} '{retry_json}'
"""
		result = subprocess.run(["bash", "-c", program], capture_output=True, text=True, check=False)
		new_state = json.loads(state_file.read_text(encoding="utf-8"))
	return result, new_state, ""


def test_failed_state_write_skips_notifications() -> None:
	# A failed jq/mv write must not post the tracking comment or WARNING,
	# or the same park would be announced again on every tick.
	text = _poller_text()
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp = Path(tmp_name)
		state_file = tmp / "missing" / "state.json"
		calls = tmp / "calls.log"
		retry_json = json.dumps(_host_only_state())
		program = f"""set -euo pipefail
STATE_FILE={state_file!s}
TRACKING_NUM=3928
INTEGRATION_CONFLICT_PARK_ENABLED=true
INTEGRATION_CONFLICT_PARK_GATE_CAP=3
post_state_comment() {{ echo state >> {calls!s}; }}
post_tracking_comment() {{ echo tracking >> {calls!s}; }}
tg_notify() {{ echo tg >> {calls!s}; }}
{_function(text, "_integration_retry_state_failure_detail")}
{_function(text, "_integration_conflict_park_if_stuck")}
if _integration_conflict_park_if_stuck 3933 {HEAD} '{retry_json}'; then echo PARKED; else echo NOT_PARKED; fi
"""
		result = subprocess.run(["bash", "-c", program], capture_output=True, text=True, check=False)
		assert result.returncode == 0, result.stderr
		assert "outcome=write_failed" in result.stdout
		assert "PARKED" in result.stdout and "NOT_PARKED" not in result.stdout
		assert not calls.exists()


# --- Refs #11872 plan D2: supersede approval bound to the final-PR head ---

BASE = "c" * 40
NEW_HEAD = "b" * 40


def _supersede_state(**extra: object) -> dict:
	state = {
		"integration_judge_supersede_pending": {
			"pr": 3933,
			"head": HEAD,
			"base": "d" * 40,
			"issues": [10],
			"superseded_by": {"10": "#55"},
			"files": [],
			"resolution_guidance": "Keep both <sides> & merge.",
			"comment_id": 100,
			"recorded_at": "2026-12-28T00:00:00Z",
		},
		"waves": [{"issues": [{"github_issue": 10, "status": "merged"}]}],
		"merged_issue_fingerprints": {"10": {"must_contain": [{"file": "a.py", "text": "x"}]}},
		"integration_conflict_unresolved_ticks": 4,
		"integration_conflict_total_dispatches": 2,
	}
	state.update(extra)
	return state


def _approval_comment(comment_id: int, login: str, association: str, sha: str = HEAD, user_type: str = "User") -> dict:
	return {
		"id": comment_id,
		"user": {"login": login, "type": user_type},
		"author_association": association,
		"body": f"  /approve-supersede {sha.upper()}\n",
	}


def _run_approval(
	state: dict,
	*,
	labels: list | None = None,
	comments: list | None = None,
	current_head: str = HEAD,
	dispatch_rc: int = 0,
	comments_fetch_ok: bool = True,
	post_ok: bool = True,
) -> tuple[subprocess.CompletedProcess[str], dict, str, str]:
	text = _poller_text()
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp = Path(tmp_name)
		state_file = tmp / "state.json"
		state_file.write_text(json.dumps(state), encoding="utf-8")
		calls = tmp / "calls.log"
		bodies = tmp / "bodies.log"
		labels_file = tmp / "labels.json"
		labels_file.write_text(json.dumps(labels or []), encoding="utf-8")
		comments_file = tmp / "comments.json"
		comments_file.write_text(json.dumps(comments or []), encoding="utf-8")
		program = f"""set -uo pipefail
STATE_FILE={state_file!s}
TRACKING_NUM=3928
GITHUB_REPOSITORY=o/r
INTEGRATION_JUDGE_SUPERSEDE_ENABLED=true
UNBLOCK_TRUSTED_LOGIN=pipeline
TRACKING_LABELS="$(cat {labels_file!s})"
COMMENTS="$(cat {comments_file!s})"
COMMENTS_FETCH_OK={'true' if comments_fetch_ok else 'false'}
COMMENTS_FOR_TRACKING_NUM=3928
post_issue_comment_json() {{ echo "comment $1" >> {calls!s}; printf '%s\\n=====\\n' "$2" >> {bodies!s}; {'echo' if post_ok else 'return 1; echo'} '{{"id":1}}'; }}
gh_retry() {{ echo "gh_retry $*" >> {calls!s}; return 0; }}
ensure_label_exists() {{ :; }}
post_state_comment() {{ echo state >> {calls!s}; }}
_dispatch_review_for_conflicts() {{ echo "dispatch $1 $2" >> {calls!s}; return {dispatch_rc}; }}
git() {{ echo {BASE}; }}
{_function(text, "_integration_supersede_check_approval")}
if _integration_supersede_check_approval 3933 '{current_head}' orchestrator/project-3928 main; then echo RC0; else echo RC1; fi
"""
		result = subprocess.run(["bash", "-c", program], capture_output=True, text=True, check=False)
		new_state = json.loads(state_file.read_text(encoding="utf-8"))
		log = calls.read_text(encoding="utf-8") if calls.exists() else ""
		posted = bodies.read_text(encoding="utf-8") if bodies.exists() else ""
	return result, new_state, log, posted


def test_supersede_approval_no_signal_waits() -> None:
	state = _supersede_state()
	result, new_state, log, posted = _run_approval(state, labels=["ai:supersede-pending"])
	assert result.returncode == 0, result.stderr
	assert "RC1" in result.stdout
	assert f"INTEGRATION_SUPERSEDE_APPROVAL tracking_issue=3928 head={HEAD} outcome=waiting via=none" in result.stderr
	assert new_state == state
	assert "dispatch" not in log and posted == ""


def test_supersede_approval_by_label() -> None:
	result, new_state, log, posted = _run_approval(
		_supersede_state(), labels=["ai:supersede-pending", {"name": "ai:supersede-approved"}]
	)
	assert result.returncode == 0, result.stderr
	assert "RC0" in result.stdout
	assert f"INTEGRATION_SUPERSEDE_APPROVAL tracking_issue=3928 head={HEAD} outcome=approved via=label" in result.stderr
	assert "dispatch 3933 orchestrator/project-3928" in log
	removal = [line for line in log.splitlines() if "--remove-label" in line]
	assert len(removal) == 1
	assert "--remove-label ai:supersede-pending" in removal[0] and "--remove-label ai:supersede-approved" in removal[0]
	body = posted.split("\n=====\n")[0]
	assert body.startswith("## Integration conflict diagnosis\n")
	assert body.endswith(f"<!-- ai:integration-judge-guidance:v1 pr=3933 head={HEAD} base={BASE} -->")
	assert "Keep both &lt;sides&gt; &amp; merge." in body
	assert "#10: superseded by merged PR #55" in body
	assert new_state["superseded_issue_fingerprints"]["10"]["approved_by"] == "label"
	assert new_state["integration_conflict_total_dispatches"] == 3
	assert "integration_judge_supersede_pending" not in new_state


def test_supersede_approval_by_trusted_comment() -> None:
	comments = [_approval_comment(101, "alice", "COLLABORATOR")]
	result, new_state, log, _posted = _run_approval(_supersede_state(), labels=["ai:supersede-pending"], comments=comments)
	assert "RC0" in result.stdout, result.stderr
	assert "outcome=approved via=comment" in result.stderr
	assert "dispatch 3933" in log
	assert new_state["superseded_issue_fingerprints"]["10"]["approved_by"] == "alice"


def test_supersede_approval_untrusted_comment_ignored() -> None:
	state = _supersede_state()
	comments = [
		_approval_comment(101, "mallory", "NONE"),
		_approval_comment(102, "helper[bot]", "MEMBER", user_type="Bot"),
	]
	result, new_state, log, posted = _run_approval(state, comments=comments)
	assert "RC1" in result.stdout, result.stderr
	assert f"head={HEAD} outcome=untrusted via=comment" in result.stderr
	assert "dispatch" not in log and posted == ""
	assert new_state == state


def test_supersede_approval_wrong_sha_ignored() -> None:
	state = _supersede_state()
	result, new_state, log, _posted = _run_approval(state, comments=[_approval_comment(101, "alice", "OWNER", sha="e" * 40)])
	assert "RC1" in result.stdout, result.stderr
	assert "outcome=waiting via=comment" in result.stderr
	assert "dispatch" not in log and new_state == state
	# An approval posted before the verdict comment never counts.
	result, new_state, log, _posted = _run_approval(state, comments=[_approval_comment(100, "alice", "OWNER")])
	assert "RC1" in result.stdout
	assert "outcome=waiting via=none" in result.stderr
	assert "dispatch" not in log and new_state == state


def test_supersede_approval_stale_head_invalidates_and_asks_once() -> None:
	labels = ["ai:supersede-pending", "ai:supersede-approved"]
	result, new_state, log, posted = _run_approval(
		_supersede_state(), labels=labels, comments=[_approval_comment(101, "alice", "OWNER")], current_head=NEW_HEAD
	)
	assert "RC1" in result.stdout, result.stderr
	assert f"INTEGRATION_SUPERSEDE_APPROVAL tracking_issue=3928 head={NEW_HEAD} outcome=stale_head via=label" in result.stderr
	assert "dispatch" not in log
	assert log.count("comment 3928") == 1
	assert f"<!-- ai:supersede-reapproval:v1 head={HEAD} new_head={NEW_HEAD} -->" in posted
	assert "integration_judge_supersede_pending" not in new_state
	assert "superseded_issue_fingerprints" not in new_state
	assert "--remove-label ai:supersede-pending --remove-label ai:supersede-approved" in log
	# A second tick that already sees the pipeline's marker comment posts nothing.
	marker_comment = {
		"id": 150,
		"user": {"login": "pipeline", "type": "User"},
		"author_association": "OWNER",
		"body": posted.split("\n=====\n")[0],
	}
	result, new_state, log, posted = _run_approval(_supersede_state(), comments=[marker_comment], current_head=NEW_HEAD)
	assert "outcome=stale_head via=none" in result.stderr
	assert "comment 3928" not in log and posted == ""
	assert "integration_judge_supersede_pending" not in new_state


def test_supersede_approval_records_state_and_keeps_merged_fingerprints() -> None:
	state = _supersede_state()
	comments = [_approval_comment(101, "alice", "MEMBER")]
	_result, new_state, _log, _posted = _run_approval(state, comments=comments)
	entry = new_state["superseded_issue_fingerprints"]["10"]
	assert entry["by"] == "#55" and entry["approved_by"] == "alice"
	assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", entry["at"])
	assert new_state["merged_issue_fingerprints"] == state["merged_issue_fingerprints"]
	assert "integration_judge_supersede_pending" not in new_state
	assert new_state["integration_conflict_unresolved_ticks"] == 0
	assert new_state["integration_sync_status"] == "healing"
	# An existing entry is kept on a retried approval.
	prior = {"10": {"by": "f" * 40, "approved_by": "bob", "at": "2026-01-01T00:00:00Z"}}
	_result, new_state, _log, _posted = _run_approval(_supersede_state(superseded_issue_fingerprints=prior), comments=comments)
	assert new_state["superseded_issue_fingerprints"] == prior


def test_supersede_approval_runs_before_awaiting_gate() -> None:
	text = _poller_text()
	heal = _function(text, "heal_integration_branch_conflict")
	call = heal.index('_integration_supersede_check_approval "${final_pr}" "${final_pr_head_sha:-}" "${integration_branch}" "${default_branch}"')
	assert call < heal.index("reason=awaiting_approval")
	assert call < heal.index('if [ "${total_dispatches}" -ge "${INTEGRATION_CONFLICT_LIFETIME_MAX}" ]; then')
	assert "superseded_issue_fingerprints" in _function(text, "ensure_integration_conflict_state_fields")


def test_supersede_approval_stale_head_failures_hold_the_caller() -> None:
	labels = ["ai:supersede-pending", "ai:supersede-approved"]
	state = _supersede_state()
	# Comments not fetched this tick: keep the record, but hold the caller so
	# the judge cannot record a new verdict the leftover label would approve.
	result, new_state, log, posted = _run_approval(state, labels=labels, current_head=NEW_HEAD, comments_fetch_ok=False)
	assert "RC0" in result.stdout, result.stderr
	assert "outcome=stale_head" in result.stderr
	assert new_state == state and "dispatch" not in log and posted == ""
	# Re-approval notice not posted: same hold, record kept.
	result, new_state, log, _posted = _run_approval(state, labels=labels, current_head=NEW_HEAD, post_ok=False)
	assert "RC0" in result.stdout, result.stderr
	assert new_state == state and "dispatch" not in log and "--remove-label" not in log


def test_supersede_reapproval_marker_from_other_author_does_not_suppress_notice() -> None:
	forged = {
		"id": 150,
		"user": {"login": "mallory", "type": "User"},
		"author_association": "NONE",
		"body": f"<!-- ai:supersede-reapproval:v1 head={HEAD} new_head={NEW_HEAD} -->",
	}
	result, new_state, log, posted = _run_approval(_supersede_state(), comments=[forged], current_head=NEW_HEAD)
	assert "RC1" in result.stdout, result.stderr
	assert log.count("comment 3928") == 1 and "ai:supersede-reapproval:v1" in posted
	assert "integration_judge_supersede_pending" not in new_state


def test_supersede_approval_reuses_posted_guidance_and_bounds_length() -> None:
	comments = [_approval_comment(101, "alice", "MEMBER")]
	long_state = _supersede_state()
	long_state["integration_judge_supersede_pending"]["resolution_guidance"] = "<" * 2000
	result, _new_state, log, posted = _run_approval(long_state, comments=comments)
	assert "RC0" in result.stdout, result.stderr
	body = posted.split("\n=====\n")[0]
	assert len(body) <= 6000 and "[truncated]" in body
	assert "&lt [truncated]" not in body and "&l [truncated]" not in body
	# A retried tick that already sees the pipeline's identical guidance comment does not post it again.
	prior = {"id": 120, "user": {"login": "pipeline", "type": "User"}, "author_association": "OWNER", "body": body}
	result, new_state, log, posted = _run_approval(long_state, comments=comments + [prior])
	assert "RC0" in result.stdout, result.stderr
	assert "comment 3928" not in log and posted == ""
	assert "dispatch 3933" in log
	assert new_state["superseded_issue_fingerprints"]["10"]["approved_by"] == "alice"


def test_supersede_record_marks_preexisting_approved_label_stale() -> None:
	text = _poller_text()
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp = Path(tmp_name)
		state_file = tmp / "state.json"
		cases = (
			('["ai:supersede-approved"]', True, False),
			# An unconfirmed labels read (no tracking label) sets the flag (fail closed).
			('["other"]', True, False),
			('[]', True, False),
			('["ai:orchestrator-tracking", "other"]', False, False),
			# A flag left by an earlier verdict is cleared when the label is absent
			# and the labels read is confirmed (the tracking label is present).
			('["ai:orchestrator-tracking", "other"]', False, True),
			# A failed labels read ([] fallback) keeps the flag (fail closed).
			('[]', True, True),
			('["other"]', True, True),
		)
		for labels, expect_stale, prior_flag in cases:
			initial: dict = {"merged_issue_fingerprints": {}}
			if prior_flag:
				initial["integration_supersede_approved_label_stale"] = True
			state_file.write_text(json.dumps(initial), encoding="utf-8")
			program = f"""set -uo pipefail
STATE_FILE={state_file!s}
TRACKING_NUM=3928
GITHUB_REPOSITORY=o/r
TRACKING_LABELS='{labels}'
post_issue_comment_json() {{ echo '{{"id":200}}'; }}
gh_retry() {{ return 0; }}
ensure_label_exists() {{ :; }}
{_function(text, "_integration_judge_record_supersede_pending")}
_integration_judge_record_supersede_pending 3933 {HEAD} {BASE} '{{"issues":[10],"superseded_by":{{"10":"#55"}}}}' '{{"resolution_guidance":"g"}}' ''
echo "RC$?"
"""
			result = subprocess.run(["bash", "-c", program], capture_output=True, text=True, check=False)
			assert "RC0" in result.stdout, result.stderr
			new_state = json.loads(state_file.read_text(encoding="utf-8"))
			assert new_state["integration_judge_supersede_pending"]["head"] == HEAD
			assert (new_state.get("integration_supersede_approved_label_stale") is True) is expect_stale


def test_supersede_approval_earlier_matching_comment_wins_over_later_wrong_sha() -> None:
	comments = [
		_approval_comment(101, "alice", "OWNER"),
		_approval_comment(102, "bob", "MEMBER", sha="e" * 40),
	]
	result, new_state, log, _posted = _run_approval(_supersede_state(), comments=comments)
	assert "RC0" in result.stdout, result.stderr
	assert "outcome=approved via=comment" in result.stderr
	assert "dispatch 3933" in log
	assert new_state["superseded_issue_fingerprints"]["10"]["approved_by"] == "alice"


def test_supersede_reapproval_notice_for_older_new_head_does_not_suppress_current() -> None:
	older = {
		"id": 150,
		"user": {"login": "pipeline", "type": "User"},
		"author_association": "OWNER",
		"body": f"<!-- ai:supersede-reapproval:v1 head={HEAD} new_head={'e' * 40} -->",
	}
	result, new_state, log, posted = _run_approval(_supersede_state(), comments=[older], current_head=NEW_HEAD)
	assert "RC1" in result.stdout, result.stderr
	assert log.count("comment 3928") == 1
	assert f"<!-- ai:supersede-reapproval:v1 head={HEAD} new_head={NEW_HEAD} -->" in posted
	assert "integration_judge_supersede_pending" not in new_state


def test_supersede_approval_failed_labels_read_keeps_stale_flag() -> None:
	# A failed labels read ([] fallback) must not clear the stale flag, so a
	# leftover approval label cannot approve on the next good read.
	state = _supersede_state(integration_supersede_approved_label_stale=True)
	result, new_state, log, posted = _run_approval(state, labels=[])
	assert "RC1" in result.stdout, result.stderr
	assert "outcome=waiting via=none" in result.stderr
	assert new_state == state and "dispatch" not in log and posted == ""
	# The next good read still sees the leftover label: it is removed as stale, not used.
	result, new_state, log, posted = _run_approval(
		state, labels=["ai:orchestrator-tracking", "ai:supersede-pending", "ai:supersede-approved"]
	)
	assert "RC1" in result.stdout, result.stderr
	assert "outcome=approved" not in result.stderr
	assert "gh_retry gh issue edit 3928 --repo o/r --remove-label ai:supersede-approved" in log
	assert "dispatch" not in log and "superseded_issue_fingerprints" not in new_state
	assert "integration_supersede_approved_label_stale" not in new_state
	# A confirmed read without the label clears the flag.
	result, new_state, _log, _posted = _run_approval(state, labels=["ai:orchestrator-tracking"])
	assert "RC1" in result.stdout, result.stderr
	assert "integration_supersede_approved_label_stale" not in new_state


def test_supersede_stale_head_void_with_unknown_labels_marks_flag() -> None:
	# The void cannot see an approval label on a failed labels read ([]), so it
	# marks the flag; a label left on the issue then approves no later verdict.
	result, new_state, log, _posted = _run_approval(_supersede_state(), labels=[], current_head=NEW_HEAD)
	assert "RC1" in result.stdout, result.stderr
	assert "integration_judge_supersede_pending" not in new_state
	assert new_state.get("integration_supersede_approved_label_stale") is True
	assert "dispatch" not in log
	# A confirmed read leaves the flag unset after the void.
	result, new_state, _log, _posted = _run_approval(
		_supersede_state(), labels=["ai:orchestrator-tracking"], current_head=NEW_HEAD
	)
	assert "RC1" in result.stdout, result.stderr
	assert "integration_supersede_approved_label_stale" not in new_state


def test_supersede_approval_unconfirmed_labels_still_removes_pending_label() -> None:
	# A failed labels read ([] fallback) hides ai:supersede-pending; the record
	# is deleted on approval, so its removal is requested anyway.
	comments = [_approval_comment(101, "alice", "OWNER")]
	result, new_state, log, _posted = _run_approval(_supersede_state(), labels=[], comments=comments)
	assert "RC0" in result.stdout, result.stderr
	assert "outcome=approved via=comment" in result.stderr
	assert "gh_retry gh issue edit 3928 --repo o/r --remove-label ai:supersede-pending" in log
	assert "integration_judge_supersede_pending" not in new_state
	# A confirmed read without the label requests no removal.
	result, _new_state, log, _posted = _run_approval(
		_supersede_state(), labels=["ai:orchestrator-tracking"], comments=comments
	)
	assert "RC0" in result.stdout, result.stderr
	assert "--remove-label" not in log


def test_supersede_approval_at_lifetime_cap_does_not_dispatch() -> None:
	comments = [_approval_comment(101, "alice", "OWNER")]
	state = _supersede_state(integration_conflict_total_dispatches=10)
	result, new_state, log, _posted = _run_approval(state, comments=comments)
	assert "RC0" in result.stdout, result.stderr
	assert "outcome=approved via=comment" in result.stderr
	assert "Lifetime dispatch cap (10) reached" in result.stderr
	assert "dispatch 3933" not in log
	assert new_state["integration_conflict_total_dispatches"] == 10
	assert new_state["superseded_issue_fingerprints"]["10"]["approved_by"] == "alice"
