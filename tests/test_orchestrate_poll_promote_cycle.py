#!/usr/bin/env python3
"""Promote-cycle hooks in the orchestrator poller (README 12f).

A PROVING run's completion dispatches the VERIFYING run; a VERIFYING run's
ready-to-merge point promotes the pinned commit and holds its own final
merge until the release finishes. Driven through the real poller with the
mocked `gh` from test_orchestrate_poll_process.py.
"""

from __future__ import annotations

import stat
import tempfile
from pathlib import Path

from tests.test_orchestrate_poll_process import _base_state, _run_poller

PROMOTE_SHA = "a" * 40
SMOKE_SHA = "b" * 40
BASELINE_SHA = "c" * 40
PROVING_MERGE_SHA = "d" * 40
HUMAN_SHA = "e" * 40
BOT_SHA = "f" * 40
FINAL_PR_HEAD_SHA = "9" * 40
# The stable BRANCH tip (heads/stable), compared with promote_sha before the
# promotion is dispatched (#7888).
STABLE_BRANCH_SHA = "3" * 40

LABEL = "ai:comprehensive-test-pending"


def _marker(role: str, **extra: str) -> str:
	lines = [
		"<!-- apply-analysis-source-doc -->",
		"## Apply-analysis dispatch",
		"",
		"apply-analysis-source-doc: analysis/workflow-optimization-2026-09-01.md",
		f"apply-analysis-role: {role}",
	]
	for key, value in extra.items():
		lines.append(f"apply-analysis-{key.replace('_', '-')}: {value}")
	lines.append("")
	lines.append("Dispatched by the promote cycle.")
	return "\n".join(lines)


def _trusted(marker: str) -> dict:
	"""The orchestrator posts the marker with GH_PAT, i.e. as the repository owner."""
	return {"body": marker, "author_association": "OWNER", "user": {"login": "shubhodeep1"}}


def _untrusted(marker: str) -> dict:
	return {"body": marker, "author_association": "CONTRIBUTOR", "user": {"login": "drive-by"}}


def _open_final_pr(number: int = 360) -> dict:
	return {
		"number": number,
		"state": "open",
		"baseRefName": "main",
		"headRefName": "orchestrator/project-192",
		# The final merge is bound to a resolved 40-hex head (#6991,
		# poller-merge-unbound-to-checked-head); the harness default
		# `mocksha<N>` is refused before the promotion gate runs.
		"headSha": FINAL_PR_HEAD_SHA,
		"mergeable": True,
		"mergeable_state": "clean",
	}


def _stub_dispatcher(tmp: Path, *, outcome: str = "dispatched") -> tuple[Path, Path]:
	env_out = tmp / "dispatcher_env.txt"
	script = tmp / "dispatcher_stub.sh"
	if outcome == "dispatched":
		body = 'echo "APPLY_ANALYSIS_DISPATCHED doc=analysis/workflow-optimization-2026-09-03.md role=${APPLY_ANALYSIS_ROLE}"\n'
	else:
		body = 'echo "APPLY_ANALYSIS_SKIPPED reason=no_docs"\n'
	script.write_text(
		"#!/usr/bin/env bash\nset -euo pipefail\nenv | grep -E '^(APPLY_ANALYSIS_|GITHUB_REF_NAME|GITHUB_SHA)' | sort > \"" + str(env_out) + "\"\n" + body,
		encoding="utf-8",
	)
	script.chmod(script.stat().st_mode | stat.S_IEXEC)
	return script, env_out


def _assert_completion_cleanup_hit_curl_shim(result: dict) -> None:
	"""The completion path's tg_cleanup_msgs request went to the curl shim, never the network."""
	cleanup_calls = [line for line in result["curl_calls"] if "api.github.com/repos/owner/repo/issues/192/comments" in line]
	assert cleanup_calls, result["curl_calls"]
	assert not any("test-token" in line for line in result["curl_calls"])


def _project_state() -> dict:
	state = _base_state(status="in_progress")
	state["integration_branch"] = "orchestrator/project-192"
	return state


def test_proving_run_completion_dispatches_verifying_run() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		stub, env_out = _stub_dispatcher(Path(tmp))
		result = _run_poller(
			state=_project_state(),
			enable_validation="false",
			max_validate_cycles="3",
			tracking_labels=[LABEL],
			tracking_comments=[_trusted(_marker("proving", cycle_baseline_sha=BASELINE_SHA, smoke_sha=SMOKE_SHA))],
			issue_labels={10: ["ai:merged"]},
			prs=[dict(_open_final_pr(), merge_commit_sha=PROVING_MERGE_SHA)],
			existing_branches=["main", "orchestrator/project-192"],
			branch_ref_shas={"main": PROMOTE_SHA},
			env_overrides={"APPLY_ANALYSIS_DISPATCHER": str(stub)},
		)
		assert result["latest_state"]["status"] == "complete"
		callback = result["latest_state"]["comprehensive_release_callback"]
		assert callback["handled"] is True
		assert callback["role"] == "proving"
		assert callback["verification"].startswith("DISPATCHED doc=analysis/workflow-optimization-2026-09-03.md")
		assert result["release_dispatches"] == []
		assert LABEL not in result["tracking_labels"]
		env_lines = env_out.read_text(encoding="utf-8").splitlines()
		assert "APPLY_ANALYSIS_ROLE=verifying" in env_lines
		assert f"APPLY_ANALYSIS_PROMOTE_SHA={PROMOTE_SHA}" in env_lines
		assert f"APPLY_ANALYSIS_SMOKE_SHA={SMOKE_SHA}" in env_lines
		assert f"APPLY_ANALYSIS_CYCLE_BASELINE_SHA={BASELINE_SHA}" in env_lines
		exclude = [line for line in env_lines if line.startswith("APPLY_ANALYSIS_IN_FLIGHT_EXCLUDE_ISSUE=")]
		assert len(exclude) == 1 and exclude[0].split("=", 1)[1].isdigit()
		assert "COMPREHENSIVE_VERIFICATION_DISPATCHED" in result["stdout"]
		_assert_completion_cleanup_hit_curl_shim(result)


def test_proving_run_completion_reports_when_verifying_run_cannot_be_dispatched() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		stub, _ = _stub_dispatcher(Path(tmp), outcome="skipped")
		result = _run_poller(
			state=_project_state(),
			enable_validation="false",
			max_validate_cycles="3",
			tracking_labels=[LABEL],
			tracking_comments=[_trusted(_marker("proving", cycle_baseline_sha=BASELINE_SHA, smoke_sha=SMOKE_SHA))],
			issue_labels={10: ["ai:merged"]},
			prs=[_open_final_pr()],
			existing_branches=["main", "orchestrator/project-192"],
			branch_ref_shas={"main": PROMOTE_SHA},
			env_overrides={"APPLY_ANALYSIS_DISPATCHER": str(stub)},
		)
		assert result["latest_state"]["status"] == "complete"
		assert result["latest_state"]["comprehensive_release_callback"]["verification"] == "SKIPPED reason=no_docs"
		assert result["release_dispatches"] == []
		assert "COMPREHENSIVE_VERIFICATION_NOT_DISPATCHED" in result["stdout"]
		_assert_completion_cleanup_hit_curl_shim(result)


def test_proving_run_retries_when_default_branch_ref_is_unavailable() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		stub, env_out = _stub_dispatcher(Path(tmp))
		result = _run_poller(
			state=_project_state(),
			enable_validation="false",
			max_validate_cycles="3",
			tracking_labels=[LABEL],
			tracking_comments=[_trusted(_marker("proving", cycle_baseline_sha=BASELINE_SHA, smoke_sha=SMOKE_SHA))],
			issue_labels={10: ["ai:merged"]},
			prs=[_open_final_pr()],
			existing_branches=["main", "orchestrator/project-192"],
			env_overrides={"APPLY_ANALYSIS_DISPATCHER": str(stub)},
		)
		assert not env_out.exists()
	callback = result["latest_state"].get("comprehensive_release_callback", {})
	assert callback.get("handled") is not True
	assert callback.get("verification_retries") == 1
	assert LABEL in result["tracking_labels"]
	assert "COMPREHENSIVE_VERIFICATION_NOT_DISPATCHED" in result["stdout"]
	assert "RETRY reason=default_branch_unavailable" in result["stdout"]


def _verifying_run(state: dict, *, compare_commits: list[dict], commit_files: dict | None = None, runs_by_file: dict | None = None, prs: list[dict] | None = None, tag_commit: str = "9" * 40, untrusted_marker: bool = False, env_overrides: dict | None = None, compare_status_by_range: dict | None = None, extra_store: dict | None = None, stable_branch_sha: str = STABLE_BRANCH_SHA, stable_status: str = "ahead", capture_telegram_calls: bool = False):
	extra = {"compare_commits_detail": compare_commits, "tag_refs": {"stable": {"type": "tag", "sha": "8" * 40}}, "tag_objects": {"8" * 40: tag_commit}}
	if commit_files:
		extra["commit_files"] = commit_files
	ranges = {f"{stable_branch_sha}...{PROMOTE_SHA}": stable_status}
	ranges.update(compare_status_by_range or {})
	extra["compare_status_by_range"] = ranges
	if extra_store:
		extra.update(extra_store)
	if runs_by_file:
		extra["workflow_runs_by_file"] = runs_by_file
	return _run_poller(
		state=state,
		enable_validation="false",
		max_validate_cycles="3",
		tracking_labels=[LABEL],
		tracking_comments=[
			(untrusted_marker and _untrusted or _trusted)(
				_marker(
					"verifying",
					cycle_baseline_sha=BASELINE_SHA,
					smoke_sha=SMOKE_SHA,
					promote_sha=PROMOTE_SHA,
					proving_merge_sha=PROVING_MERGE_SHA,
				)
			)
		],
		issue_labels={10: ["ai:merged"]},
		prs=prs or [_open_final_pr()],
		existing_branches=["main", "orchestrator/project-192", "stable"],
		branch_ref_shas={"stable": stable_branch_sha},
		mock_store_extra=extra,
		env_overrides=env_overrides,
		capture_telegram_calls=capture_telegram_calls,
	)


def _commit(sha: str, message: str, author: str, committer: str = "web-flow") -> dict:
	return {"sha": sha, "commit": {"message": message}, "author": {"login": author}, "committer": {"login": committer}, "parents": [{"sha": "p"}]}


def test_verifying_ready_to_merge_promotes_pinned_sha_and_holds_merge() -> None:
	commits = [
		_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1"),
		_commit(BOT_SHA, "chore: update validation self-test status", "github-actions[bot]", "github-actions[bot]"),
		_commit("1" * 40, "Merge pull request #401 from shubhodeep1/auto/forward-merge-stable-123-1", "shubhodeep1"),
	]
	result = _verifying_run(
		_project_state(),
		compare_commits=commits,
		commit_files={BOT_SHA: ["analysis/validation-selftest-status.json", "docs/notes.md"]},
		prs=[_open_final_pr(), {"number": 401, "state": "closed", "merged": True, "merged_at": "2026-09-18T00:00:00Z", "baseRefName": "main", "headRefName": "auto/forward-merge-stable-123-1", "merge_commit_sha": "1" * 40}],
	)
	promotion = result["latest_state"]["comprehensive_promotion"]
	assert promotion["status"] == "dispatched", promotion
	assert promotion["promote_sha"] == PROMOTE_SHA
	assert result["latest_state"]["final_merge_status"] != "merged"
	assert result["latest_state"]["status"] != "complete"
	assert len(result["release_dispatches"]) == 1
	dispatch = result["release_dispatches"][0]
	assert dispatch["workflow"] == "promote-main-to-stable.yml"
	assert dispatch["ref"] == "main"
	assert dispatch["target_sha"] == PROMOTE_SHA
	assert dispatch["skip_e2e"] == "false"
	assert "COMPREHENSIVE_PROMOTION_DISPATCHED" in result["stdout"]
	assert "held by the promote cycle" in result["stdout"]


def test_verifying_hold_releases_after_successful_release_run() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	first = _verifying_run(_project_state(), compare_commits=commits)
	assert first["latest_state"]["comprehensive_promotion"]["status"] == "dispatched"
	assert first["latest_state"]["comprehensive_promotion"]["tag_before"] == "9" * 40
	# A concurrent unrelated release run on stable is NOT enough: the tag has not moved.
	runs = {
		"test-and-mark-stable.yml": [
			{"id": 2, "event": "workflow_dispatch", "status": "completed", "conclusion": "success", "head_branch": "stable", "created_at": "2099-01-01T00:10:00Z"}
		],
	}
	still = _verifying_run(first["latest_state"], compare_commits=commits, runs_by_file=runs, prs=first["prs"])
	assert still["latest_state"]["comprehensive_promotion"]["status"] == "dispatched"
	assert still["latest_state"]["final_merge_status"] != "merged"
	# The stable tag now points at a descendant of promote_sha: promoted.
	second = _verifying_run(still["latest_state"], compare_commits=commits, prs=first["prs"], tag_commit="7" * 40)
	assert second["latest_state"]["comprehensive_promotion"]["status"] == "promoted"
	assert second["latest_state"]["final_merge_status"] == "merged"
	assert second["latest_state"]["status"] == "complete"
	assert second["release_dispatches"] == []
	assert second["latest_state"]["comprehensive_release_callback"]["role"] == "verifying"
	assert "COMPREHENSIVE_PROMOTION_DONE" in second["stdout"]


def test_verifying_hold_releases_and_marks_failed_when_release_run_fails() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	first = _verifying_run(_project_state(), compare_commits=commits)
	runs = {
		"promote-main-to-stable.yml": [
			{"id": 1, "event": "workflow_dispatch", "status": "completed", "conclusion": "failure", "head_branch": "main", "created_at": "2099-01-01T00:00:00Z"}
		],
	}
	second = _verifying_run(first["latest_state"], compare_commits=commits, runs_by_file=runs, prs=first["prs"])
	assert second["latest_state"]["comprehensive_promotion"]["status"] == "failed"
	assert second["latest_state"]["final_merge_status"] == "merged"
	assert "COMPREHENSIVE_PROMOTION_FAILED" in second["stdout"]


def test_verifying_defers_promotion_when_untested_commit_landed() -> None:
	commits = [
		_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1"),
		_commit(HUMAN_SHA, "review_autofix: bind auto-merge to head (#4110)", "shubhodeep1"),
	]
	result = _verifying_run(_project_state(), compare_commits=commits)
	promotion = result["latest_state"]["comprehensive_promotion"]
	assert promotion["status"] == "deferred"
	assert promotion["untested_count"] == 1
	assert result["release_dispatches"] == []
	assert result["latest_state"]["final_merge_status"] == "merged"
	assert result["latest_state"]["status"] == "complete"
	assert "COMPREHENSIVE_PROMOTION_DEFERRED" in result["stdout"]


def test_bot_commit_touching_code_counts_as_untested() -> None:
	commits = [
		_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1"),
		_commit(BOT_SHA, "chore: tweak", "github-actions[bot]", "github-actions[bot]"),
	]
	result = _verifying_run(_project_state(), compare_commits=commits, commit_files={BOT_SHA: ["analysis/report.md", ".claude/commands/x.md"]})
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "deferred"
	assert result["release_dispatches"] == []


def test_bot_commit_touching_shipped_claude_command_counts_as_untested() -> None:
	# workflow-templates/.claude/ is what consumers receive on the @stable sync,
	# so its markdown commands are code, like the root .claude/ tree.
	commits = [
		_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1"),
		_commit(BOT_SHA, "chore: tweak", "github-actions[bot]", "github-actions[bot]"),
	]
	result = _verifying_run(_project_state(), compare_commits=commits, commit_files={BOT_SHA: ["analysis/report.md", "workflow-templates/.claude/commands/investigate-issue.md"]})
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "deferred"
	assert result["release_dispatches"] == []


def test_legacy_label_without_marker_keeps_release_callback() -> None:
	result = _run_poller(
		state=_project_state(),
		enable_validation="false",
		max_validate_cycles="3",
		tracking_labels=[LABEL],
		issue_labels={10: ["ai:merged"]},
		prs=[_open_final_pr()],
		existing_branches=["main", "orchestrator/project-192"],
	)
	assert result["latest_state"]["status"] == "complete"
	assert len(result["release_dispatches"]) == 1
	assert result["release_dispatches"][0]["workflow"] == "promote-main-to-stable.yml"
	assert "target_sha" not in result["release_dispatches"][0]


def test_forward_merge_subject_without_matching_pr_counts_as_untested() -> None:
	commits = [
		_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1"),
		_commit(HUMAN_SHA, "Merge pull request #402 from shubhodeep1/auto/forward-merge-stable-999-1", "shubhodeep1"),
	]
	# PR 402 exists but is an ordinary feature branch: the subject is spoofed.
	spoof = {"number": 402, "state": "closed", "merged": True, "baseRefName": "main", "headRefName": "feature/not-a-forward-merge", "merge_commit_sha": HUMAN_SHA}
	result = _verifying_run(_project_state(), compare_commits=commits, prs=[_open_final_pr(), spoof])
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "deferred"
	assert result["release_dispatches"] == []


def test_diverged_promotion_candidate_is_deferred_even_with_no_listed_commits() -> None:
	# A reset or rewritten main lists no forward commits, which must not read
	# as "nothing untested": the candidate does not descend from smoke_sha.
	result = _verifying_run(_project_state(), compare_commits=[], compare_status_by_range={f"{SMOKE_SHA}...{PROMOTE_SHA}": "diverged"})
	promotion = result["latest_state"]["comprehensive_promotion"]
	assert promotion["status"] == "deferred"
	assert promotion["untested_count"] == 1
	assert "compare status diverged" in (result["stdout"] + result["stderr"]) or "COMPREHENSIVE_PROMOTION_DEFERRED" in result["stdout"]
	assert result["release_dispatches"] == []
	assert result["latest_state"]["final_merge_status"] == "merged"


def test_bot_commit_with_a_truncated_file_list_is_untested() -> None:
	# The commits endpoint caps `files` at 300 per page; a page that large
	# cannot prove the commit touched only non-code paths.
	commits = [
		_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1"),
		_commit(BOT_SHA, "chore: sync ai-memory", "github-actions[bot]"),
	]
	result = _verifying_run(_project_state(), compare_commits=commits, commit_files={BOT_SHA: [f"ai-memory/{i}.md" for i in range(300)]})
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "deferred"
	assert result["release_dispatches"] == []


def test_stable_tag_lookup_failure_holds_instead_of_recording_no_tag() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	result = _verifying_run(_project_state(), compare_commits=commits, extra_store={"tag_ref_lookup_error": True})
	assert "COMPREHENSIVE_PROMOTION_HOLD" in result["stdout"]
	assert "reason=stable_tag_lookup_unavailable" in result["stdout"]
	assert result["release_dispatches"] == []
	assert result["latest_state"]["final_merge_status"] != "merged"
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "pending"
	assert isinstance(result["latest_state"]["comprehensive_promotion"]["gate_started_at"], int)


def test_untrusted_marker_never_promotes_or_dispatches() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	result = _verifying_run(_project_state(), compare_commits=commits, untrusted_marker=True)
	assert "comprehensive_promotion" not in result["latest_state"]
	assert result["release_dispatches"] == []
	assert result["latest_state"]["status"] == "complete"
	callback = result["latest_state"]["comprehensive_release_callback"]
	assert callback["role"] == "untrusted"
	assert callback.get("handled") is not True
	assert callback["untrusted_marker_alerted"] is True
	# The cycle stays human-gated: the label is kept so no new cycle starts.
	assert LABEL in result["tracking_labels"]
	assert "COMPREHENSIVE_MARKER_UNTRUSTED" in result["stdout"]
	assert "alerted=false" in result["stdout"]
	# A later tick neither re-alerts nor consumes the label.
	second = _verifying_run(result["latest_state"], compare_commits=commits, untrusted_marker=True)
	assert "alerted=true" in second["stdout"]
	assert LABEL in second["tracking_labels"]
	assert second["release_dispatches"] == []
	assert second["latest_state"]["comprehensive_release_callback"].get("handled") is not True


def test_release_workflow_override_cannot_pin_and_fails_closed() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	result = _verifying_run(
		_project_state(),
		compare_commits=commits,
		env_overrides={"COMPREHENSIVE_RELEASE_WORKFLOW_FILE": "test-and-mark-stable.yml", "COMPREHENSIVE_RELEASE_WORKFLOW_REF": "stable"},
	)
	promotion = result["latest_state"]["comprehensive_promotion"]
	assert promotion["status"] == "failed"
	assert "cannot" in promotion["reason"] or "requires" in promotion["reason"]
	assert result["release_dispatches"] == []
	assert result["latest_state"]["final_merge_status"] == "merged"


def test_transient_verifying_dispatch_outcome_is_retried_then_bounded() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		stub = Path(tmp) / "dispatcher_stub.sh"
		stub.write_text("#!/usr/bin/env bash\necho 'APPLY_ANALYSIS_SKIPPED reason=orchestrate_run_in_flight workflow=internal-orchestrate.yml'\n", encoding="utf-8")
		stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
		common = dict(
			enable_validation="false",
			max_validate_cycles="3",
			tracking_labels=[LABEL],
			tracking_comments=[_trusted(_marker("proving", cycle_baseline_sha=BASELINE_SHA, smoke_sha=SMOKE_SHA))],
			issue_labels={10: ["ai:merged"]},
			prs=[_open_final_pr()],
			existing_branches=["main", "orchestrator/project-192"],
			branch_ref_shas={"main": PROMOTE_SHA},
		)
		first = _run_poller(state=_project_state(), env_overrides={"APPLY_ANALYSIS_DISPATCHER": str(stub), "COMPREHENSIVE_VERIFICATION_RETRY_MAX": "1"}, **common)
		assert first["latest_state"]["comprehensive_release_callback"].get("handled") is not True
		assert first["latest_state"]["comprehensive_release_callback"]["verification_retries"] == 1
		assert LABEL in first["tracking_labels"]
		assert "retry=1/1" in first["stdout"]
		second = _run_poller(state=first["latest_state"], env_overrides={"APPLY_ANALYSIS_DISPATCHER": str(stub), "COMPREHENSIVE_VERIFICATION_RETRY_MAX": "1"}, **dict(common, tracking_labels=first["tracking_labels"], prs=first["prs"]))
		callback = second["latest_state"]["comprehensive_release_callback"]
		assert callback["handled"] is True
		assert callback["verification"].startswith("SKIPPED reason=orchestrate_run_in_flight")
		assert "retries_exhausted=1" in callback["verification"]
		assert LABEL not in second["tracking_labels"]


# --- docs-only commits by any author (#7662) ---------------------------------

PIPELINE_CONTEXT_FILES = [
	"unattended_system_instructions.md",
	"README.md",
	"agents.md",
	"AGENTS.md",
	"ai_pipeline.md",
	"codex.md",
	"probably_unnecessary_but_read_if_stuck.md",
	"agents.d/123-x.md",
]


def _status_with(commit: dict, files: list[str] | None, env_overrides: dict | None = None) -> dict:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1"), commit]
	commit_files = {commit["sha"]: files} if files is not None else None
	return _verifying_run(_project_state(), compare_commits=commits, commit_files=commit_files, env_overrides=env_overrides)


def test_human_docs_only_commit_does_not_defer() -> None:
	result = _status_with(
		_commit(HUMAN_SHA, "docs: plan for synced-file security findings heal intake (#7603)", "shubhodeep1"),
		["docs/plans/synced-file-security-findings-heal-intake-plan.md"],
	)
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "dispatched"
	assert len(result["release_dispatches"]) == 1


def test_human_commit_mixing_docs_and_code_defers() -> None:
	result = _status_with(_commit(HUMAN_SHA, "feat: x (#1)", "shubhodeep1"), ["docs/x.md", "scripts/x.sh"])
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "deferred"
	assert result["release_dispatches"] == []


def test_pipeline_instruction_files_count_as_code() -> None:
	for path in PIPELINE_CONTEXT_FILES:
		result = _status_with(_commit(HUMAN_SHA, "docs: tweak (#1)", "shubhodeep1"), ["docs/x.md", path])
		assert result["latest_state"]["comprehensive_promotion"]["status"] == "deferred", path
		assert result["release_dispatches"] == [], path
	result = _status_with(_commit(BOT_SHA, "chore: fold agents", "github-actions[bot]", "github-actions[bot]"), ["agents.md"])
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "deferred"


def test_bot_changelog_only_commit_still_exempt() -> None:
	result = _status_with(_commit(BOT_SHA, "chore: fold changelog", "github-actions[bot]", "github-actions[bot]"), ["CHANGELOG.md", "changelog.d/7662-x.md"])
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "dispatched"


def test_human_commit_with_no_listed_files_is_untested() -> None:
	result = _status_with(_commit(HUMAN_SHA, "docs: empty (#1)", "shubhodeep1"), None)
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "deferred"


def test_merge_commit_with_docs_only_files_is_untested() -> None:
	merge = _commit(HUMAN_SHA, "Merge branch 'feature'", "shubhodeep1")
	merge["parents"] = [{"sha": "p1"}, {"sha": "p2"}]
	result = _status_with(merge, ["docs/x.md"])
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "deferred"
	assert result["release_dispatches"] == []


def test_bot_logins_var_no_longer_gates_docs_only() -> None:
	result = _status_with(
		_commit(BOT_SHA, "chore: update notes", "github-actions[bot]", "github-actions[bot]"),
		["docs/notes.md"],
		env_overrides={"COMPREHENSIVE_CYCLE_BOT_LOGINS": ""},
	)
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "dispatched"


# --- pinned promote cycle (phase 3) -------------------------------------------

PIN_TAG = "promote-cycle-frozen"
PIN_TAG_OBJECT = "6" * 40
MOVED_TIP = "4" * 40


def _pinned_verifying_run(
	state: dict,
	*,
	compare_commits: list[dict] | None = None,
	branch_tip: str = PROMOTE_SHA,
	pin_tag_commit: str | None = PROMOTE_SHA,
	runs_by_file: dict | None = None,
	prs: list[dict] | None = None,
	tag_commit: str = "9" * 40,
	env_overrides: dict | None = None,
	marker_shas: dict | None = None,
	stable_branch_sha: str = STABLE_BRANCH_SHA,
	stable_status: str = "ahead",
	extra_store: dict | None = None,
):
	tag_refs = {"stable": {"type": "tag", "sha": "8" * 40}}
	tag_objects = {"8" * 40: tag_commit}
	if pin_tag_commit is not None:
		tag_refs[PIN_TAG] = {"type": "tag", "sha": PIN_TAG_OBJECT}
		tag_objects[PIN_TAG_OBJECT] = pin_tag_commit
	extra = {"compare_commits_detail": compare_commits or [], "tag_refs": tag_refs, "tag_objects": tag_objects}
	extra["compare_status_by_range"] = {f"{stable_branch_sha}...{PROMOTE_SHA}": stable_status}
	if runs_by_file:
		extra["workflow_runs_by_file"] = runs_by_file
	if extra_store:
		extra.update(extra_store)
	shas = marker_shas if marker_shas is not None else {
		"cycle_baseline_sha": PROMOTE_SHA,
		"smoke_sha": PROMOTE_SHA,
		"promote_sha": PROMOTE_SHA,
		"proving_merge_sha": PROVING_MERGE_SHA,
	}
	return _run_poller(
		state=state,
		enable_validation="false",
		max_validate_cycles="3",
		tracking_labels=[LABEL],
		tracking_comments=[_trusted(_marker("verifying", pinned="true", **shas))],
		issue_labels={10: ["ai:merged"]},
		prs=prs or [_open_final_pr()],
		existing_branches=["main", "orchestrator/project-192", "promote-candidate", "stable"],
		branch_ref_shas={"promote-candidate": branch_tip, "stable": stable_branch_sha},
		mock_store_extra=extra,
		env_overrides=env_overrides,
		# Issue #11614: the pinned tests assert only promote-cycle results.
		skip_idle_sweeps=True,
	)


def test_pinned_gate_dispatches_despite_unproven_commits_on_main() -> None:
	# A human code commit landed on main between the freeze and the promotion;
	# the pinned candidate is still the commit the smoke gate tested.
	commits = [_commit(HUMAN_SHA, "feat: landed mid-cycle (#9)", "shubhodeep1")]
	result = _pinned_verifying_run(_project_state(), compare_commits=commits)
	promotion = result["latest_state"]["comprehensive_promotion"]
	assert promotion["status"] == "dispatched", promotion
	assert len(result["release_dispatches"]) == 1
	assert result["release_dispatches"][0]["target_sha"] == PROMOTE_SHA
	assert "COMPREHENSIVE_PROMOTION_DEFERRED" not in result["stdout"]
	assert result.get("deleted_tags", []) == []
	assert not any(f"compare/{PROMOTE_SHA}..." in str(call) for call in result["api_calls"])


def test_pinned_gate_releases_when_branch_moved() -> None:
	result = _pinned_verifying_run(_project_state(), branch_tip=MOVED_TIP)
	promotion = result["latest_state"]["comprehensive_promotion"]
	assert promotion["status"] == "deferred"
	assert promotion["reason"] == "pin_released"
	assert promotion["branch_tip"] == MOVED_TIP
	assert result["release_dispatches"] == []
	assert "COMPREHENSIVE_PROMOTION_PIN_RELEASED tracking_issue=" in result["stdout"]
	assert f"branch_tip={MOVED_TIP}" in result["stdout"]
	assert result.get("deleted_tags") == [PIN_TAG]
	assert result["latest_state"]["final_merge_status"] == "merged"


def test_pinned_gate_releases_when_tag_is_missing() -> None:
	result = _pinned_verifying_run(_project_state(), pin_tag_commit=None)
	assert result["latest_state"]["comprehensive_promotion"]["reason"] == "pin_released"
	assert result["release_dispatches"] == []


def test_pin_switch_off_abandons_the_promotion() -> None:
	result = _pinned_verifying_run(_project_state(), env_overrides={"PROMOTE_CYCLE_PIN_ENABLED": "false"})
	promotion = result["latest_state"]["comprehensive_promotion"]
	assert promotion["status"] == "deferred"
	assert promotion["detail"] == "pin_disabled"
	assert result["release_dispatches"] == []
	assert result.get("deleted_tags") == [PIN_TAG]


def test_pinned_tag_is_released_when_promoted() -> None:
	first = _pinned_verifying_run(_project_state())
	assert first["latest_state"]["comprehensive_promotion"]["status"] == "dispatched"
	second = _pinned_verifying_run(first["latest_state"], prs=first["prs"], tag_commit="7" * 40)
	assert second["latest_state"]["comprehensive_promotion"]["status"] == "promoted"
	assert second.get("deleted_tags") == [PIN_TAG]
	assert "tag=deleted" in second["stdout"]


def test_pinned_tag_is_released_when_release_fails() -> None:
	first = _pinned_verifying_run(_project_state())
	runs = {"promote-main-to-stable.yml": [{"id": 1, "event": "workflow_dispatch", "status": "completed", "conclusion": "failure", "head_branch": "main", "created_at": "2099-01-01T00:00:00Z"}]}
	second = _pinned_verifying_run(first["latest_state"], prs=first["prs"], runs_by_file=runs)
	assert second["latest_state"]["comprehensive_promotion"]["status"] == "failed"
	assert second.get("deleted_tags") == [PIN_TAG]


def test_pinned_tag_is_released_on_hold_timeout() -> None:
	first = _pinned_verifying_run(_project_state())
	state = first["latest_state"]
	state["comprehensive_promotion"]["dispatched_at"] = 1
	second = _pinned_verifying_run(state, prs=first["prs"])
	assert second["latest_state"]["comprehensive_promotion"]["reason"] == "hold cap reached before the release finished"
	assert second.get("deleted_tags") == [PIN_TAG]


def test_pinned_tag_is_released_when_marker_lacks_shas() -> None:
	result = _pinned_verifying_run(_project_state(), marker_shas={"proving_merge_sha": PROVING_MERGE_SHA})
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "skipped"
	assert result.get("deleted_tags") == [PIN_TAG]


def test_pinned_tag_is_released_when_release_workflow_cannot_pin() -> None:
	result = _pinned_verifying_run(_project_state(), env_overrides={"COMPREHENSIVE_RELEASE_WORKFLOW_FILE": "test-and-mark-stable.yml"})
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "failed"
	assert result.get("deleted_tags") == [PIN_TAG]


def test_unpinned_marker_never_touches_the_freeze_tag() -> None:
	commits = [
		_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1"),
		_commit(HUMAN_SHA, "feat: x (#1)", "shubhodeep1"),
	]
	result = _verifying_run(_project_state(), compare_commits=commits)
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "deferred"
	assert "COMPREHENSIVE_PROMOTION_DEFERRED" in result["stdout"]
	assert "COMPREHENSIVE_PROMOTION_PIN_RELEASED" not in result["stdout"]
	assert result.get("deleted_tags", []) == []


def test_pinned_proving_completion_dispatches_verifying_run_on_the_candidate() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		stub, env_out = _stub_dispatcher(Path(tmp))
		result = _run_poller(
			state=_project_state(),
			enable_validation="false",
			max_validate_cycles="3",
			tracking_labels=[LABEL],
			tracking_comments=[_trusted(_marker("proving", cycle_baseline_sha=SMOKE_SHA, smoke_sha=SMOKE_SHA, pinned="true"))],
			issue_labels={10: ["ai:merged"]},
			prs=[dict(_open_final_pr(), merge_commit_sha=PROVING_MERGE_SHA)],
			existing_branches=["main", "orchestrator/project-192"],
			branch_ref_shas={"main": PROMOTE_SHA},
			# A live pinned cycle holds the freeze tag on its candidate; without
			# it the promote-cycle P2 early end would end the cycle first.
			mock_store_extra={"tag_refs": {PIN_TAG: {"type": "tag", "sha": PIN_TAG_OBJECT}}, "tag_objects": {PIN_TAG_OBJECT: SMOKE_SHA}},
			env_overrides={"APPLY_ANALYSIS_DISPATCHER": str(stub), "PROMOTE_CYCLE_VERIFYING_DISPATCH_MARKER_FILE": str(Path(tmp) / "verifying-dispatched")},
		)
		env_lines = env_out.read_text(encoding="utf-8").splitlines()
		# Promote-cycle P2: the dispatch is recorded for the same job's retry step.
		assert (Path(tmp) / "verifying-dispatched").read_text(encoding="utf-8") == "tracking_issue=192\n"
	assert result["latest_state"]["comprehensive_release_callback"]["role"] == "proving"
	assert f"APPLY_ANALYSIS_PROMOTE_SHA={SMOKE_SHA}" in env_lines
	assert "APPLY_ANALYSIS_PINNED=true" in env_lines
	assert f"GITHUB_SHA={PROMOTE_SHA}" in env_lines


def test_pinned_proving_completion_releases_tag_when_verifying_not_dispatched() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		stub, _ = _stub_dispatcher(Path(tmp), outcome="skipped")
		result = _run_poller(
			state=_project_state(),
			enable_validation="false",
			max_validate_cycles="3",
			tracking_labels=[LABEL],
			tracking_comments=[_trusted(_marker("proving", cycle_baseline_sha=SMOKE_SHA, smoke_sha=SMOKE_SHA, pinned="true"))],
			issue_labels={10: ["ai:merged"]},
			prs=[_open_final_pr()],
			existing_branches=["main", "orchestrator/project-192"],
			branch_ref_shas={"main": PROMOTE_SHA},
			mock_store_extra={"tag_refs": {PIN_TAG: {"type": "tag", "sha": PIN_TAG_OBJECT}}},
			env_overrides={"APPLY_ANALYSIS_DISPATCHER": str(stub)},
		)
	assert "COMPREHENSIVE_VERIFICATION_NOT_DISPATCHED" in result["stdout"]
	assert result.get("deleted_tags") == [PIN_TAG]
	assert "tag=deleted" in result["stdout"]


def test_unpinned_proving_not_dispatched_leaves_the_freeze_tag_alone() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		stub, _ = _stub_dispatcher(Path(tmp), outcome="skipped")
		result = _run_poller(
			state=_project_state(),
			enable_validation="false",
			max_validate_cycles="3",
			tracking_labels=[LABEL],
			tracking_comments=[_trusted(_marker("proving", cycle_baseline_sha=BASELINE_SHA, smoke_sha=SMOKE_SHA))],
			issue_labels={10: ["ai:merged"]},
			prs=[_open_final_pr()],
			existing_branches=["main", "orchestrator/project-192"],
			branch_ref_shas={"main": PROMOTE_SHA},
			env_overrides={"APPLY_ANALYSIS_DISPATCHER": str(stub)},
		)
	assert "COMPREHENSIVE_VERIFICATION_NOT_DISPATCHED" in result["stdout"]
	assert result.get("deleted_tags", []) == []


# --- stable branch must be an ancestor of promote_sha (#7888) -----------------

def _stable_compare_calls(result: dict) -> list[str]:
	return [str(call) for call in result["api_calls"] if f"compare/{STABLE_BRANCH_SHA}..." in str(call) or f"compare/{PROMOTE_SHA}...{PROMOTE_SHA}" in str(call)]


def test_stable_branch_ahead_dispatches_the_promotion() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	result = _verifying_run(_project_state(), compare_commits=commits, stable_status="ahead")
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "dispatched"
	assert len(result["release_dispatches"]) == 1
	assert any(str(call).endswith("git/ref/heads/stable") for call in result["api_calls"])
	assert len(_stable_compare_calls(result)) == 1


def test_stable_branch_identical_dispatches_without_a_compare() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	result = _verifying_run(_project_state(), compare_commits=commits, stable_branch_sha=PROMOTE_SHA)
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "dispatched"
	assert len(result["release_dispatches"]) == 1
	assert not any(f"compare/{PROMOTE_SHA}...{PROMOTE_SHA}" in str(call) for call in result["api_calls"])


def test_stable_branch_behind_or_diverged_abandons_without_dispatch() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	for status in ("behind", "diverged"):
		result = _verifying_run(_project_state(), compare_commits=commits, stable_status=status)
		promotion = result["latest_state"]["comprehensive_promotion"]
		assert promotion["status"] == "deferred", (status, promotion)
		assert promotion["reason"] == "stable_not_ancestor"
		assert promotion["stable_sha"] == STABLE_BRANCH_SHA
		assert promotion["compare_status"] == status
		assert result["release_dispatches"] == []
		assert "COMPREHENSIVE_PROMOTION_DEFERRED tracking_issue=" in result["stdout"]
		assert f"reason=stable_not_ancestor stable_sha={STABLE_BRANCH_SHA} promote_sha={PROMOTE_SHA} status={status}" in result["stdout"]
		assert result["latest_state"]["final_merge_status"] == "merged"
		assert result.get("deleted_tags", []) == []


def test_stable_branch_read_failure_holds_the_merge() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	result = _verifying_run(_project_state(), compare_commits=commits, extra_store={"fail_branch_ref_after": {"stable": 0}})
	assert "COMPREHENSIVE_PROMOTION_HOLD" in result["stdout"]
	assert "reason=stable_branch_compare_unavailable" in result["stdout"]
	assert result["release_dispatches"] == []
	assert result["latest_state"]["final_merge_status"] != "merged"
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "pending"


def test_pinned_stable_branch_diverged_abandons_and_releases_the_freeze() -> None:
	result = _pinned_verifying_run(_project_state(), stable_status="diverged")
	promotion = result["latest_state"]["comprehensive_promotion"]
	assert promotion["status"] == "deferred"
	assert promotion["reason"] == "stable_not_ancestor"
	assert result["release_dispatches"] == []
	assert result.get("deleted_tags") == [PIN_TAG]


def test_pinned_stable_branch_ahead_dispatches() -> None:
	result = _pinned_verifying_run(_project_state(), stable_status="ahead")
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "dispatched"
	assert len(result["release_dispatches"]) == 1
	assert result.get("deleted_tags", []) == []


def test_stable_branch_unrecognised_compare_status_holds_the_merge() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	result = _verifying_run(_project_state(), compare_commits=commits, stable_status="unexpected")
	assert "reason=stable_branch_compare_unavailable" in result["stdout"]
	assert result["release_dispatches"] == []
	assert result["latest_state"]["final_merge_status"] != "merged"
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "pending"


def test_stable_branch_at_smoke_sha_reuses_the_smoke_compare() -> None:
	# smoke_sha...promote_sha already returned ahead, so a stable branch at
	# smoke_sha is a proven ancestor and needs no second compare (#7888).
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	result = _verifying_run(_project_state(), compare_commits=commits, stable_branch_sha=SMOKE_SHA)
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "dispatched"
	assert len(result["release_dispatches"]) == 1
	smoke_compares = [str(call) for call in result["api_calls"] if f"compare/{SMOKE_SHA}...{PROMOTE_SHA}" in str(call)]
	assert len(smoke_compares) == 1, smoke_compares


# --- release-blocker heal reports from the poller (Refs #8291) -----------------

RB_ENV = {
	"GITHUB_WORKFLOW_REF": "owner/repo/.github/workflows/internal-orchestrate-poll.yml@refs/heads/main",
	"GITHUB_WORKFLOW": "Internal: AI Orchestrate Poller",
	"GITHUB_RUN_ID": "123",
	"GITHUB_RUN_ATTEMPT": "1",
}
NOT_PINNABLE_ENV = {"COMPREHENSIVE_RELEASE_WORKFLOW_FILE": "test-and-mark-stable.yml"}


def _only_heal_report(result: dict, reason: str) -> dict:
	assert len(result["heal_dispatches"]) == 1, (result["heal_dispatches"], result["stdout"])
	envelope = result["heal_dispatches"][0]
	assert envelope["event_type"]
	report = envelope["client_payload"]["report"]
	assert report["source_kind"] == "release_blocker"
	assert report["source_repo"] == "owner/repo"
	assert report["blocker_reason"] == reason
	assert report["head_branch"] == "main"
	assert report["workflow_name"] == RB_ENV["GITHUB_WORKFLOW"]
	assert report["reporter_run"]["run_id"] == "123"
	assert report["run_refs"] == []
	assert report["blocker_evidence"].splitlines()[0] == f"reason={reason}"
	assert "tracking_issue=" in report["blocker_evidence"]
	assert f"RELEASE_BLOCKER_REPORTED reason={reason} " in result["stdout"]
	assert "test-token" not in report["blocker_evidence"]
	return report


def test_release_workflow_not_pinnable_reports_release_blocker_once() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	result = _verifying_run(_project_state(), compare_commits=commits, env_overrides={**RB_ENV, **NOT_PINNABLE_ENV})
	report = _only_heal_report(result, "promotion_failed:release_workflow_not_pinnable")
	assert report["head_sha"] == PROMOTE_SHA
	assert "workflow=test-and-mark-stable.yml" in report["blocker_evidence"]
	promotion = result["latest_state"]["comprehensive_promotion"]
	assert promotion["status"] == "failed"
	assert promotion["release_blocker_reported"] is True
	assert result["release_dispatches"] == []
	assert result["latest_state"]["final_merge_status"] == "merged"


def test_release_blocker_report_kill_switch_sends_nothing() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	result = _verifying_run(_project_state(), compare_commits=commits, env_overrides={**RB_ENV, **NOT_PINNABLE_ENV, "RELEASE_BLOCKER_HEAL_ENABLED": "false"})
	assert result["heal_dispatches"] == []
	assert "RELEASE_BLOCKER_REPORT_SKIPPED reason=disabled blocker=promotion_failed:release_workflow_not_pinnable" in result["stdout"]
	assert "release_blocker_reported" not in result["latest_state"]["comprehensive_promotion"]
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "failed"


def test_release_blocker_report_needs_the_registered_producer() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	foreign = {**RB_ENV, "GITHUB_WORKFLOW_REF": "consumer/repo/.github/workflows/internal-orchestrate-poll.yml@refs/heads/main"}
	for env in ({k: v for k, v in RB_ENV.items() if k != "GITHUB_WORKFLOW_REF"}, foreign, {**RB_ENV, "GITHUB_WORKFLOW_REF": "owner/repo/.github/workflows/orchestrate_poll.yml@refs/heads/main"}):
		result = _verifying_run(_project_state(), compare_commits=commits, env_overrides={**env, **NOT_PINNABLE_ENV})
		assert result["heal_dispatches"] == [], env
		assert "RELEASE_BLOCKER_REPORT_SKIPPED reason=disabled blocker=promotion_failed:release_workflow_not_pinnable detail=producer_unregistered" in result["stdout"], env
		assert result["latest_state"]["comprehensive_promotion"]["status"] == "failed"


def test_release_blocker_dispatch_denied_warns_and_keeps_existing_alerts() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	result = _verifying_run(
		_project_state(),
		compare_commits=commits,
		env_overrides={**RB_ENV, **NOT_PINNABLE_ENV},
		extra_store={"fail_heal_dispatch": True},
		capture_telegram_calls=True,
	)
	assert result["heal_dispatches"] == []
	assert "RELEASE_BLOCKER_REPORT_SKIPPED reason=dispatch_denied blocker=promotion_failed:release_workflow_not_pinnable" in result["stdout"]
	assert "RELEASE_BLOCKER_REPORTED" not in result["stdout"]
	levels = [(n["level"], n["message"]) for n in result["telegram_notifications"]]
	assert any(level == "WARNING" and "Release blocker report could not be dispatched (dispatch_denied)" in msg for level, msg in levels), levels
	assert any(level == "CRITICAL" and "cannot pin target_sha" in msg for level, msg in levels), levels
	promotion = result["latest_state"]["comprehensive_promotion"]
	assert promotion["status"] == "failed"
	assert promotion["release_blocker_reported"] is True
	assert result["release_dispatches"] == []
	assert result["latest_state"]["final_merge_status"] == "merged"


def test_release_run_failure_reports_release_blocker_once() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	first = _verifying_run(_project_state(), compare_commits=commits, env_overrides=RB_ENV)
	assert first["latest_state"]["comprehensive_promotion"]["status"] == "dispatched"
	assert first["heal_dispatches"] == []
	runs = {"promote-main-to-stable.yml": [{"id": 1, "event": "workflow_dispatch", "status": "completed", "conclusion": "failure", "head_branch": "main", "created_at": "2099-01-01T00:00:00Z"}]}
	second = _verifying_run(first["latest_state"], compare_commits=commits, runs_by_file=runs, prs=first["prs"], env_overrides=RB_ENV)
	report = _only_heal_report(second, "promotion_failed:release_failed")
	assert report["head_sha"] == PROMOTE_SHA
	assert second["latest_state"]["comprehensive_promotion"]["status"] == "failed"
	assert second["latest_state"]["comprehensive_promotion"]["release_blocker_reported"] is True
	assert "COMPREHENSIVE_PROMOTION_FAILED" in second["stdout"]


def test_hold_timeout_report_is_not_repeated_once_reported() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	first = _verifying_run(_project_state(), compare_commits=commits, env_overrides=RB_ENV)
	state = first["latest_state"]
	state["comprehensive_promotion"]["dispatched_at"] = 1
	timed_out = _verifying_run(state, compare_commits=commits, prs=first["prs"], env_overrides=RB_ENV)
	_only_heal_report(timed_out, "promotion_failed:hold_timeout")
	# A rebuilt tick carrying the persisted guard does not report again.
	state = first["latest_state"]
	state["comprehensive_promotion"]["dispatched_at"] = 1
	state["comprehensive_promotion"]["release_blocker_reported"] = True
	again = _verifying_run(state, compare_commits=commits, prs=first["prs"], env_overrides=RB_ENV)
	assert again["heal_dispatches"] == []
	assert "RELEASE_BLOCKER_REPORT_SKIPPED reason=already_reported blocker=promotion_failed:hold_timeout" in again["stdout"]
	assert again["latest_state"]["comprehensive_promotion"]["reason"] == "hold cap reached before the release finished"


def test_stable_tag_lookup_past_hold_cap_reports_release_blocker() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	state = _project_state()
	state["comprehensive_promotion"] = {"status": "pending", "gate_started_at": 1}
	result = _verifying_run(state, compare_commits=commits, extra_store={"tag_ref_lookup_error": True}, env_overrides=RB_ENV)
	report = _only_heal_report(result, "promotion_failed:stable_tag_lookup_unavailable")
	assert report["head_sha"] == PROMOTE_SHA
	assert "gate=stable_tag_lookup_unavailable" in report["blocker_evidence"]
	assert report["blocker_age_secs"] > 0
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "failed"
	assert result["release_dispatches"] == []
	assert result["latest_state"]["final_merge_status"] == "merged"


def test_verification_retries_exhausted_reports_release_blocker() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		stub = Path(tmp) / "dispatcher_stub.sh"
		stub.write_text("#!/usr/bin/env bash\necho 'APPLY_ANALYSIS_SKIPPED reason=orchestrate_run_in_flight workflow=internal-orchestrate.yml'\n", encoding="utf-8")
		stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
		env = {**RB_ENV, "APPLY_ANALYSIS_DISPATCHER": str(stub), "COMPREHENSIVE_VERIFICATION_RETRY_MAX": "1"}
		common = dict(
			enable_validation="false",
			max_validate_cycles="3",
			tracking_comments=[_trusted(_marker("proving", cycle_baseline_sha=BASELINE_SHA, smoke_sha=SMOKE_SHA))],
			issue_labels={10: ["ai:merged"]},
			existing_branches=["main", "orchestrator/project-192"],
			branch_ref_shas={"main": PROMOTE_SHA},
			env_overrides=env,
		)
		first = _run_poller(state=_project_state(), tracking_labels=[LABEL], prs=[_open_final_pr()], **common)
		assert first["heal_dispatches"] == []
		second = _run_poller(state=first["latest_state"], tracking_labels=first["tracking_labels"], prs=first["prs"], **common)
	report = _only_heal_report(second, "verification_not_dispatched")
	assert "dispatcher_outcome=SKIPPED_reason=orchestrate_run_in_flight" in report["blocker_evidence"]
	assert "retries=1" in report["blocker_evidence"]
	callback = second["latest_state"]["comprehensive_release_callback"]
	assert callback["handled"] is True
	assert callback["release_blocker_reported"] is True


def test_plain_skipped_verification_is_not_a_release_blocker() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		stub, _ = _stub_dispatcher(Path(tmp), outcome="skipped")
		result = _run_poller(
			state=_project_state(),
			enable_validation="false",
			max_validate_cycles="3",
			tracking_labels=[LABEL],
			tracking_comments=[_trusted(_marker("proving", cycle_baseline_sha=BASELINE_SHA, smoke_sha=SMOKE_SHA))],
			issue_labels={10: ["ai:merged"]},
			prs=[_open_final_pr()],
			existing_branches=["main", "orchestrator/project-192"],
			branch_ref_shas={"main": PROMOTE_SHA},
			env_overrides={**RB_ENV, "APPLY_ANALYSIS_DISPATCHER": str(stub)},
		)
	assert "COMPREHENSIVE_VERIFICATION_NOT_DISPATCHED" in result["stdout"]
	assert result["heal_dispatches"] == []
	assert "RELEASE_BLOCKER_REPORT" not in result["stdout"]


def test_untrusted_marker_reports_release_blocker_on_first_alert_only() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	first = _verifying_run(_project_state(), compare_commits=commits, untrusted_marker=True, env_overrides=RB_ENV)
	report = _only_heal_report(first, "marker_untrusted")
	assert "marker_author=drive-by" in report["blocker_evidence"]
	callback = first["latest_state"]["comprehensive_release_callback"]
	assert callback["release_blocker_reported"] is True
	assert callback.get("handled") is not True
	assert LABEL in first["tracking_labels"]
	second = _verifying_run(first["latest_state"], compare_commits=commits, untrusted_marker=True, env_overrides=RB_ENV)
	assert second["heal_dispatches"] == []
	assert "alerted=true" in second["stdout"]


# --- concurrent verifying run for pinned cycles (promote-cycle plan P1, Refs #11254) ---

SIBLING = 500
SIBLING_BRANCH = f"orchestrator/project-{SIBLING}"
DISPATCHED_DOC = "analysis/workflow-optimization-2026-09-03.md"


def _bot(marker: str) -> dict:
	"""A marker posted by github-actions[bot], the other trusted author."""
	return {"body": marker, "author_association": "NONE", "user": {"login": "github-actions[bot]"}}


def _concurrent_callback(verification: str = f"DISPATCHED doc={DISPATCHED_DOC}") -> dict:
	return {"handled": True, "status": "in_progress", "role": "proving", "mode": "concurrent", "verification": verification, "verifying_issue": None}


def _pinned_proving_marker() -> str:
	return _marker("proving", cycle_baseline_sha=SMOKE_SHA, smoke_sha=SMOKE_SHA, pinned="true")


def _concurrent_verifying_marker(promote_sha: str = SMOKE_SHA) -> str:
	return _marker("verifying", cycle_baseline_sha=SMOKE_SHA, smoke_sha=SMOKE_SHA, promote_sha=promote_sha, proving_merge_sha="", pinned="true", concurrent="true")


def _active_proving_run(tmp: Path, *, state: dict | None = None, marker: str | None = None, env: dict | None = None, outcome: str = "dispatched"):
	stub, env_out = _stub_dispatcher(tmp, outcome=outcome)
	result = _run_poller(
		state=state or _base_state(status="in_progress"),
		enable_validation="false",
		max_validate_cycles="3",
		tracking_labels=[LABEL],
		tracking_comments=[_trusted(marker or _pinned_proving_marker())],
		issue_labels={10: ["ai:implementing"]},
		existing_branches=["main"],
		branch_ref_shas={"main": PROMOTE_SHA},
		mock_store_extra={"tag_refs": {PIN_TAG: {"type": "tag", "sha": PIN_TAG_OBJECT}}, "tag_objects": {PIN_TAG_OBJECT: SMOKE_SHA}},
		env_overrides={"APPLY_ANALYSIS_DISPATCHER": str(stub), **(env or {})},
	)
	return result, env_out


def _concurrent_ready_run(
	role: str,
	state: dict,
	*,
	sibling_closed: bool = False,
	sibling_merged: bool = False,
	sibling_labels: list[str] | None = None,
	sibling_events: list[dict] | None = None,
	sibling_marker: str | None = None,
	search_items: list[dict] | None = None,
	fail_search: bool = False,
	pin_tag_commit: str = SMOKE_SHA,
	branch_tip: str = SMOKE_SHA,
	tag_commit: str = "9" * 40,
	prs: list[dict] | None = None,
	env: dict | None = None,
):
	"""One poller tick of a concurrent pinned project at its ready-to-merge point."""
	marker = _pinned_proving_marker() if role == "proving" else _concurrent_verifying_marker()
	if sibling_marker is None:
		sibling_marker = _concurrent_verifying_marker() if role == "proving" else _pinned_proving_marker()
	all_prs = list(prs or [_open_final_pr()])
	if sibling_merged and not any(p.get("headRefName") == SIBLING_BRANCH for p in all_prs):
		all_prs.append({"number": 501, "state": "closed", "merged": True, "merged_at": "2026-12-14T00:00:00Z", "baseRefName": "main", "headRefName": SIBLING_BRANCH, "merge_commit_sha": "5" * 40})
	extra = {
		"compare_commits_detail": [],
		"tag_refs": {"stable": {"type": "tag", "sha": "8" * 40}, PIN_TAG: {"type": "tag", "sha": PIN_TAG_OBJECT}},
		"tag_objects": {"8" * 40: tag_commit, PIN_TAG_OBJECT: pin_tag_commit},
		"compare_status_by_range": {f"{STABLE_BRANCH_SHA}...{SMOKE_SHA}": "ahead"},
	}
	return _run_poller(
		state=state,
		enable_validation="false",
		max_validate_cycles="3",
		tracking_labels=[LABEL],
		tracking_comments=[_trusted(marker)],
		issue_labels={10: ["ai:merged"], SIBLING: ["ai:orchestrator-tracking", *(sibling_labels or [])]},
		issue_comments={SIBLING: [sibling_marker]},
		issue_closed={SIBLING: sibling_closed},
		issue_events={SIBLING: sibling_events} if sibling_events else None,
		search_issue_items=search_items if search_items is not None else [{"number": SIBLING, "state": "closed" if sibling_closed else "open"}],
		fail_search_issues=fail_search,
		prs=all_prs,
		existing_branches=["main", "orchestrator/project-192", "promote-candidate", "stable"],
		branch_ref_shas={"main": PROMOTE_SHA, "promote-candidate": branch_tip, "stable": STABLE_BRANCH_SHA},
		mock_store_extra=extra,
		env_overrides=env,
	)


def _proving_state() -> dict:
	state = _project_state()
	state["comprehensive_release_callback"] = _concurrent_callback()
	return state


def _blob(result: dict) -> str:
	import json as _json

	return _json.dumps(result, ensure_ascii=False, default=str)


def test_concurrent_verifying_dispatched_for_active_pinned_proving() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		result, env_out = _active_proving_run(Path(tmp))
		env_lines = env_out.read_text(encoding="utf-8").splitlines()
	assert "APPLY_ANALYSIS_ROLE=verifying" in env_lines
	assert "APPLY_ANALYSIS_CONCURRENT=true" in env_lines
	assert "APPLY_ANALYSIS_PINNED=true" in env_lines
	assert f"APPLY_ANALYSIS_PROMOTE_SHA={SMOKE_SHA}" in env_lines
	assert "APPLY_ANALYSIS_IN_FLIGHT_EXCLUDE_ISSUE=192" in env_lines
	callback = result["latest_state"]["comprehensive_release_callback"]
	assert callback["handled"] is True
	assert callback["role"] == "proving"
	assert callback["mode"] == "concurrent"
	assert callback["verifying_issue"] is None
	assert callback["verification"] == f"DISPATCHED doc={DISPATCHED_DOC}"
	assert f"COMPREHENSIVE_VERIFICATION_DISPATCHED tracking_issue=192 doc={DISPATCHED_DOC} mode=concurrent" in result["stdout"]
	assert "Verifying run dispatched alongside the proving run" in _blob(result)
	# The project is still active: the label stays and the freeze is kept.
	assert LABEL in result["tracking_labels"]
	assert result.get("deleted_tags", []) == []
	assert result["latest_state"]["status"] != "complete"


def test_concurrent_verifying_not_dispatched_when_unpinned() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		result, env_out = _active_proving_run(Path(tmp), marker=_marker("proving", cycle_baseline_sha=BASELINE_SHA, smoke_sha=SMOKE_SHA))
		assert not env_out.exists()
	assert "mode=concurrent" not in result["stdout"]
	assert "comprehensive_release_callback" not in result["latest_state"]
	assert "unexpected project status" not in result["stdout"] + result["stderr"]


def test_concurrent_verifying_not_dispatched_when_switch_off() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		result, env_out = _active_proving_run(Path(tmp), env={"PROMOTE_CYCLE_CONCURRENT_VERIFYING_ENABLED": "false"})
		assert not env_out.exists()
	assert "mode=concurrent" not in result["stdout"]
	assert "comprehensive_release_callback" not in result["latest_state"]
	assert LABEL in result["tracking_labels"]
	assert result.get("deleted_tags", []) == []


def test_concurrent_verifying_not_dispatched_when_callback_handled() -> None:
	state = _base_state(status="in_progress")
	state["comprehensive_release_callback"] = _concurrent_callback()
	with tempfile.TemporaryDirectory() as tmp:
		result, env_out = _active_proving_run(Path(tmp), state=state)
		assert not env_out.exists()
	assert "COMPREHENSIVE_VERIFICATION_DISPATCHED" not in result["stdout"]
	assert result["latest_state"]["comprehensive_release_callback"]["verification"] == f"DISPATCHED doc={DISPATCHED_DOC}"


def test_concurrent_terminal_skip_releases_the_freeze() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		result, _ = _active_proving_run(Path(tmp), outcome="skipped")
	callback = result["latest_state"]["comprehensive_release_callback"]
	assert callback["handled"] is True and callback["mode"] == "concurrent"
	assert callback["verification"] == "SKIPPED reason=no_docs"
	assert "COMPREHENSIVE_VERIFICATION_NOT_DISPATCHED tracking_issue=192 SKIPPED reason=no_docs mode=concurrent" in result["stdout"]
	assert result.get("deleted_tags") == [PIN_TAG]
	assert LABEL in result["tracking_labels"]


def test_concurrent_retry_outcome_is_counted_and_retried() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		stub = Path(tmp) / "retry_stub.sh"
		stub.write_text("#!/usr/bin/env bash\necho 'APPLY_ANALYSIS_SKIPPED reason=orchestrate_run_in_flight workflow=internal-orchestrate.yml'\n", encoding="utf-8")
		stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
		result, _ = _active_proving_run(Path(tmp), env={"APPLY_ANALYSIS_DISPATCHER": str(stub), "COMPREHENSIVE_VERIFICATION_RETRY_MAX": "2"})
	callback = result["latest_state"]["comprehensive_release_callback"]
	assert callback.get("handled") is not True
	assert callback["verification_retries"] == 1
	assert "retry=1/2 mode=concurrent" in result["stdout"]
	assert result.get("deleted_tags", []) == []


def test_concurrent_proving_failure_releases_the_freeze_once() -> None:
	state = _base_state(status="failed")
	state["comprehensive_release_callback"] = _concurrent_callback()
	with tempfile.TemporaryDirectory() as tmp:
		result, env_out = _active_proving_run(Path(tmp), state=state)
		assert not env_out.exists()
	assert "COMPREHENSIVE_VERIFICATION_CONCURRENT_PROVING_FAILED tracking_issue=192 status=failed" in result["stdout"]
	assert result.get("deleted_tags") == [PIN_TAG]
	assert result["latest_state"]["comprehensive_release_callback"]["failure_freeze_released"] is True


def test_concurrent_verifying_ready_first_then_proving_promotes() -> None:
	first = _concurrent_ready_run("verifying", _project_state())
	promotion = first["latest_state"]["comprehensive_promotion"]
	assert promotion["status"] == "ready_first", promotion
	assert promotion["sibling_issue"] == SIBLING
	assert "COMPREHENSIVE_PROMOTION_READY_FIRST tracking_issue=192 sibling=500" in first["stdout"]
	assert "Ready first; the sibling run promotes when it is ready" in _blob(first)
	assert first["release_dispatches"] == []
	assert first.get("deleted_tags", []) == []
	assert first["latest_state"]["final_merge_status"] == "merged"
	# The proving project reaches ready second; its sibling (the verifying run) merged.
	second = _concurrent_ready_run("proving", _proving_state(), sibling_merged=True, sibling_closed=True)
	assert second["latest_state"]["comprehensive_promotion"]["status"] == "dispatched", second["latest_state"].get("comprehensive_promotion")
	assert len(second["release_dispatches"]) == 1
	assert second["release_dispatches"][0]["target_sha"] == SMOKE_SHA
	assert second["latest_state"]["final_merge_status"] != "merged"
	assert "held by the promote cycle" in second["stdout"]
	assert second.get("deleted_tags", []) == []


def test_concurrent_proving_ready_first_then_verifying_promotes() -> None:
	first = _concurrent_ready_run("proving", _proving_state())
	promotion = first["latest_state"]["comprehensive_promotion"]
	assert promotion["status"] == "ready_first", promotion
	assert promotion["sibling_issue"] == SIBLING
	assert first["release_dispatches"] == []
	assert first.get("deleted_tags", []) == []
	assert first["latest_state"]["final_merge_status"] == "merged"
	assert first["latest_state"]["status"] == "complete"
	second = _concurrent_ready_run("verifying", _project_state(), sibling_merged=True, sibling_closed=True)
	assert second["latest_state"]["comprehensive_promotion"]["status"] == "dispatched"
	assert len(second["release_dispatches"]) == 1
	assert second["release_dispatches"][0]["target_sha"] == SMOKE_SHA
	assert second["latest_state"]["final_merge_status"] != "merged"


def test_concurrent_sibling_closed_unmerged_defers_and_releases_freeze() -> None:
	result = _concurrent_ready_run("verifying", _project_state(), sibling_closed=True)
	promotion = result["latest_state"]["comprehensive_promotion"]
	assert promotion["status"] == "deferred"
	assert promotion["reason"] == "sibling_failed"
	assert promotion["sibling_issue"] == SIBLING
	assert "COMPREHENSIVE_PROMOTION_DEFERRED tracking_issue=192 reason=sibling_failed sibling=500" in result["stdout"]
	assert result["release_dispatches"] == []
	assert result.get("deleted_tags") == [PIN_TAG]
	assert result["latest_state"]["final_merge_status"] == "merged"


def test_concurrent_ready_first_survivor_takes_sibling_failed_path() -> None:
	state = _proving_state()
	state["comprehensive_promotion"] = {"status": "ready_first", "at": 1, "sibling_issue": SIBLING}
	result = _concurrent_ready_run("proving", state, sibling_closed=True, search_items=[])
	assert result["latest_state"]["comprehensive_promotion"]["reason"] == "sibling_failed"
	assert result.get("deleted_tags") == [PIN_TAG]
	assert result["release_dispatches"] == []


def test_concurrent_sibling_needs_human_past_the_cap_fails_and_under_it_waits() -> None:
	old = [{"event": "labeled", "label": {"name": "ai:needs-human"}, "created_at": "2026-01-01T00:00:00Z"}]
	result = _concurrent_ready_run("verifying", _project_state(), sibling_labels=["ai:needs-human"], sibling_events=old)
	assert result["latest_state"]["comprehensive_promotion"]["reason"] == "sibling_failed"
	assert result.get("deleted_tags") == [PIN_TAG]
	fresh = [{"event": "labeled", "label": {"name": "ai:needs-human"}, "created_at": "2099-01-01T00:00:00Z"}]
	waiting = _concurrent_ready_run("verifying", _project_state(), sibling_labels=["ai:needs-human"], sibling_events=fresh)
	assert waiting["latest_state"]["comprehensive_promotion"]["status"] == "ready_first"
	assert waiting.get("deleted_tags", []) == []


def test_concurrent_sibling_read_failure_holds_then_hold_cap() -> None:
	first = _concurrent_ready_run("verifying", _project_state(), fail_search=True)
	assert "COMPREHENSIVE_PROMOTION_HOLD tracking_issue=192 reason=sibling_check_unavailable" in first["stdout"]
	assert first["latest_state"]["comprehensive_promotion"]["status"] == "pending"
	assert isinstance(first["latest_state"]["comprehensive_promotion"]["gate_started_at"], int)
	assert first["latest_state"]["final_merge_status"] != "merged"
	assert first["release_dispatches"] == []
	assert first.get("deleted_tags", []) == []
	state = first["latest_state"]
	state["comprehensive_promotion"]["gate_started_at"] = 1
	second = _concurrent_ready_run("verifying", state, fail_search=True, prs=first["prs"])
	assert second["latest_state"]["comprehensive_promotion"]["status"] == "failed"
	assert "COMPREHENSIVE_PROMOTION_FAILED tracking_issue=192 reason=sibling_check_unavailable" in second["stdout"]
	assert second.get("deleted_tags") == [PIN_TAG]
	assert second["latest_state"]["final_merge_status"] == "merged"


def test_concurrent_untrusted_sibling_marker_is_ignored() -> None:
	forged = _untrusted(_pinned_proving_marker())
	result = _concurrent_ready_run("verifying", _project_state(), sibling_marker=forged)
	assert "reason=sibling_check_unavailable" in result["stdout"]
	assert result["release_dispatches"] == []
	assert "sibling_issue" not in result["latest_state"]["comprehensive_promotion"]


def test_concurrent_cached_sibling_skips_search() -> None:
	state = _project_state()
	state["comprehensive_promotion"] = {"sibling_issue": SIBLING}
	result = _concurrent_ready_run("verifying", state, fail_search=True)
	assert result["latest_state"]["comprehensive_promotion"]["status"] == "ready_first"
	assert "reason=sibling_check_unavailable" not in result["stdout"]


def test_concurrent_pin_released_before_second_ready_point() -> None:
	result = _concurrent_ready_run("proving", _proving_state(), sibling_merged=True, sibling_closed=True, branch_tip=MOVED_TIP)
	promotion = result["latest_state"]["comprehensive_promotion"]
	assert promotion["status"] == "deferred"
	assert promotion["reason"] == "pin_released"
	assert result["release_dispatches"] == []
	assert result.get("deleted_tags") == [PIN_TAG]
	assert result["latest_state"]["final_merge_status"] == "merged"


def test_concurrent_proving_completion_dispatches_nothing() -> None:
	# After the ready_first merge, the handled concurrent callback dispatches nothing.
	with tempfile.TemporaryDirectory() as tmp:
		stub, env_out = _stub_dispatcher(Path(tmp))
		result = _concurrent_ready_run("proving", _proving_state(), env={"APPLY_ANALYSIS_DISPATCHER": str(stub)})
		assert not env_out.exists()
	assert result["latest_state"]["status"] == "complete"
	assert "COMPREHENSIVE_VERIFICATION_DISPATCHED" not in result["stdout"]
	assert LABEL not in result["tracking_labels"]


# --- Promote-cycle P2: early end of a released pin (Refs #11258) ---

POLL_WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "orchestrate_poll.yml"
EARLY_MARKER = "<!-- promote-cycle-pin-released-early -->"
EVENT_START_ENV_LINE = "          PROMOTE_CYCLE_EVENT_START_ENABLED: ${{ vars.PROMOTE_CYCLE_EVENT_START_ENABLED || 'true' }}\n"


def _pin_early_run(
	*,
	state: dict | None = None,
	pin_tag_commit: str | None = None,
	tag_error: bool = False,
	labels: list[str] | None = None,
	comments: list[dict] | None = None,
	env: dict | None = None,
	extra_store: dict | None = None,
):
	"""One tick of an active pinned proving project; the freeze tag is absent by default."""
	store: dict = {"tag_refs": {}, "tag_objects": {}}
	if pin_tag_commit is not None:
		store["tag_refs"] = {PIN_TAG: {"type": "tag", "sha": PIN_TAG_OBJECT}}
		store["tag_objects"] = {PIN_TAG_OBJECT: pin_tag_commit}
	if tag_error:
		store["tag_ref_lookup_error"] = True
	store.update(extra_store or {})
	with tempfile.TemporaryDirectory() as tmp:
		stub, _ = _stub_dispatcher(Path(tmp))
		return _run_poller(
			state=state or _base_state(status="in_progress"),
			enable_validation="false",
			max_validate_cycles="3",
			tracking_labels=[LABEL] if labels is None else labels,
			tracking_comments=comments or [_trusted(_pinned_proving_marker())],
			issue_labels={10: ["ai:implementing"]},
			existing_branches=["main"],
			branch_ref_shas={"main": PROMOTE_SHA},
			mock_store_extra=store,
			env_overrides={"APPLY_ANALYSIS_DISPATCHER": str(stub), **(env or {})},
		)


def _abandoned_comments(result: dict) -> list[str]:
	comments = result["issues"]["192"].get("comments", [])
	return [str(c.get("body", "")) for c in comments if isinstance(c, dict) and "Promotion abandoned" in str(c.get("body", ""))]


def _pin_tag_reads(result: dict) -> list[str]:
	return [str(c) for c in result["api_calls"] if str(c).endswith("git/ref/tags/promote-cycle-frozen")]


def test_pin_released_early_posts_one_comment_and_removes_label() -> None:
	for tag_commit, freeze in ((None, "absent"), (MOVED_TIP, "moved")):
		result = _pin_early_run(pin_tag_commit=tag_commit)
		promotion = result["latest_state"]["comprehensive_promotion"]
		assert promotion["status"] == "deferred", promotion
		assert promotion["reason"] == "pin_released"
		assert promotion["detail"] == "ended_early"
		assert promotion["promote_sha"] == SMOKE_SHA
		assert LABEL not in result["tracking_labels"]
		abandoned = _abandoned_comments(result)
		assert len(abandoned) == 1, abandoned
		assert EARLY_MARKER in abandoned[0]
		assert "reason `pin_released`" in abandoned[0]
		assert "This project continues as a normal project." in abandoned[0]
		assert f"COMPREHENSIVE_PROMOTION_PIN_RELEASED tracking_issue=192 outcome=ended_early freeze={freeze}\n" in result["stdout"]
		# The line never ends in tag=, so the crash-escape parser ignores it.
		assert "outcome=ended_early freeze=" in result["stdout"] and "outcome=ended_early tag=" not in result["stdout"]
		# The tag is never deleted here, and no verifying run is dispatched.
		assert result.get("deleted_tags", []) == []
		assert "mode=concurrent" not in result["stdout"]
		assert result["latest_state"]["status"] == "in_progress"


def test_pin_released_early_is_idempotent_across_ticks() -> None:
	# The next tick reads back the posted comment (trusted early-end marker;
	# body trimmed to the marker so _abandoned_comments counts new posts only).
	posted = [_trusted(_pinned_proving_marker()), _bot(EARLY_MARKER)]
	first = _pin_early_run()
	assert len(_abandoned_comments(first)) == 1
	second = _pin_early_run(state=first["latest_state"], labels=first["tracking_labels"], comments=posted)
	assert _abandoned_comments(second) == []
	assert "outcome=ended_early" not in second["stdout"]
	# A failed label removal is retried on the next tick without a second comment.
	failed = _pin_early_run(extra_store={"fail_issue_edit_for": [192]})
	assert failed["latest_state"]["comprehensive_promotion"]["detail"] == "ended_early"
	assert LABEL in failed["tracking_labels"]
	assert len(_abandoned_comments(failed)) == 1
	# No concurrent verifying run for a cycle that just ended early.
	assert "mode=concurrent" not in failed["stdout"]
	retry = _pin_early_run(state=failed["latest_state"], labels=[LABEL], comments=posted)
	assert LABEL not in retry["tracking_labels"]
	assert _abandoned_comments(retry) == []
	# A trusted early-end marker with lost state: state rewritten, no comment.
	marked = _pin_early_run(comments=[_trusted(_pinned_proving_marker()), _bot(EARLY_MARKER + "\n## ⏸️ Promotion abandoned")])
	assert marked["latest_state"]["comprehensive_promotion"]["detail"] == "ended_early"
	assert LABEL not in marked["tracking_labels"]
	assert len(_abandoned_comments(marked)) == 1


def test_pin_released_early_reposts_a_lost_comment() -> None:
	# The first tick ended the cycle and removed the label, but its comment
	# never landed (no trusted marker): a later tick posts it once.
	first = _pin_early_run()
	lost = _pin_early_run(state=first["latest_state"], labels=[])
	abandoned = _abandoned_comments(lost)
	assert len(abandoned) == 1, abandoned
	assert EARLY_MARKER in abandoned[0]
	assert "outcome=ended_early" not in lost["stdout"]
	# With the label still on, the retry also posts it before the removal.
	failed = _pin_early_run(extra_store={"fail_issue_edit_for": [192]})
	retry = _pin_early_run(state=failed["latest_state"], labels=[LABEL])
	assert len(_abandoned_comments(retry)) == 1
	assert LABEL not in retry["tracking_labels"]
	# Switch off: nothing is posted.
	off = _pin_early_run(state=first["latest_state"], labels=[], env={"PROMOTE_CYCLE_EVENT_START_ENABLED": "false"})
	assert _abandoned_comments(off) == []


def test_pin_released_early_skipped_when_switch_off() -> None:
	result = _pin_early_run(env={"PROMOTE_CYCLE_EVENT_START_ENABLED": "false", "PROMOTE_CYCLE_INFRA_CRASH_LIMIT": "0"})
	assert "PROMOTE_CYCLE_PIN_RELEASE_EARLY_SKIPPED reason=disabled" in result["stdout"]
	assert _pin_tag_reads(result) == []
	assert _abandoned_comments(result) == []
	assert LABEL in result["tracking_labels"]
	assert "comprehensive_promotion" not in result["latest_state"]


def test_pin_released_early_skipped_on_tag_read_failure() -> None:
	result = _pin_early_run(tag_error=True)
	assert "PROMOTE_CYCLE_PIN_RELEASE_EARLY_SKIPPED reason=tag_unavailable tracking_issue=192" in result["stdout"]
	assert _abandoned_comments(result) == []
	assert LABEL in result["tracking_labels"]
	assert "comprehensive_promotion" not in result["latest_state"]


def test_pin_released_early_noop_cases() -> None:
	# The tag still holds this cycle's candidate.
	result = _pin_early_run(pin_tag_commit=SMOKE_SHA)
	assert "outcome=ended_early" not in result["stdout"]
	assert LABEL in result["tracking_labels"]
	assert _abandoned_comments(result) == []
	# An unpinned cycle never reads the tag here.
	unpinned = _marker("proving", cycle_baseline_sha=SMOKE_SHA, smoke_sha=SMOKE_SHA)
	result = _pin_early_run(comments=[_trusted(unpinned)], env={"PROMOTE_CYCLE_INFRA_CRASH_LIMIT": "0"})
	assert _pin_tag_reads(result) == []
	assert "outcome=ended_early" not in result["stdout"]
	# A promotion already decided or in flight is never touched.
	state = _base_state(status="in_progress")
	state["comprehensive_promotion"] = {"status": "dispatched", "promote_sha": SMOKE_SHA}
	result = _pin_early_run(state=state, env={"PROMOTE_CYCLE_INFRA_CRASH_LIMIT": "0"})
	assert "outcome=ended_early" not in result["stdout"]
	assert _pin_tag_reads(result) == []
	assert LABEL in result["tracking_labels"]


def test_poll_workflow_passes_the_event_start_switch() -> None:
	text = POLL_WORKFLOW.read_text(encoding="utf-8")
	retry = text.index("      - name: Retry a promote cycle skipped for a long runner wait\n")
	block = text[retry:text.index("        run: |", retry)]
	assert EVENT_START_ENV_LINE in block
	# Both poll-process steps (next to the P1 switch) carry it too.
	assert text.count(EVENT_START_ENV_LINE) == 3
	assert text.count("PROMOTE_CYCLE_CONCURRENT_VERIFYING_ENABLED: ${{ vars.PROMOTE_CYCLE_CONCURRENT_VERIFYING_ENABLED || 'true' }}\n") == 2


def _complete_pinned_proving_run(state: dict, *, comments: list[dict] | None = None, env: dict | None = None, extra_store: dict | None = None):
	"""One tick of a pinned proving project that is already complete; the freeze tag is absent."""
	store: dict = {"tag_refs": {}, "tag_objects": {}}
	store.update(extra_store or {})
	with tempfile.TemporaryDirectory() as tmp:
		stub, env_out = _stub_dispatcher(Path(tmp))
		result = _run_poller(
			state=state,
			enable_validation="false",
			max_validate_cycles="3",
			tracking_labels=[LABEL],
			tracking_comments=comments or [_trusted(_pinned_proving_marker())],
			issue_labels={10: ["ai:merged"]},
			existing_branches=["main"],
			branch_ref_shas={"main": PROMOTE_SHA},
			mock_store_extra=store,
			env_overrides={"APPLY_ANALYSIS_DISPATCHER": str(stub), **(env or {})},
		)
		dispatched = env_out.exists()
	return result, dispatched


def test_pin_released_early_ends_a_complete_proving_cycle_before_its_verifying_dispatch() -> None:
	# The proving project completed while its verifying dispatch kept retrying;
	# the pin is released before the next tick: no verifying run for it.
	state = _base_state(status="complete")
	state["comprehensive_release_callback"] = {"verification_retries": 1}
	result, dispatched = _complete_pinned_proving_run(state)
	assert not dispatched
	assert "COMPREHENSIVE_VERIFICATION_DISPATCHED" not in result["stdout"]
	assert "COMPREHENSIVE_PROMOTION_PIN_RELEASED tracking_issue=192 outcome=ended_early freeze=absent\n" in result["stdout"], result["stdout"]
	assert result["latest_state"]["comprehensive_promotion"]["detail"] == "ended_early"
	assert LABEL not in result["tracking_labels"]
	assert len(_abandoned_comments(result)) == 1
	assert result.get("deleted_tags", []) == []


def test_ended_early_complete_proving_with_a_stuck_label_dispatches_no_verifying_run() -> None:
	state = _base_state(status="complete")
	state["comprehensive_promotion"] = {"status": "deferred", "reason": "pin_released", "promote_sha": SMOKE_SHA, "branch_tip": "", "detail": "ended_early"}
	posted = [_trusted(_pinned_proving_marker()), _bot(EARLY_MARKER)]
	# Switch off (the early end itself is skipped): the callback still refuses.
	result, dispatched = _complete_pinned_proving_run(state, comments=posted, env={"PROMOTE_CYCLE_EVENT_START_ENABLED": "false"})
	assert not dispatched
	assert "COMPREHENSIVE_VERIFICATION_NOT_DISPATCHED tracking_issue=192 SKIPPED reason=ended_early\n" in result["stdout"], result["stdout"]
	callback = result["latest_state"]["comprehensive_release_callback"]
	assert callback["handled"] is True
	assert callback["verification"] == "SKIPPED reason=ended_early"
	assert LABEL not in result["tracking_labels"]
	assert result.get("deleted_tags", []) == []
	assert _abandoned_comments(result) == []
	# Switch on, every label removal fails: still no verifying run.
	result, dispatched = _complete_pinned_proving_run(state, comments=posted, extra_store={"fail_issue_edit_for": [192]})
	assert not dispatched
	assert "COMPREHENSIVE_VERIFICATION_DISPATCHED" not in result["stdout"]
	assert result["latest_state"]["comprehensive_release_callback"]["verification"] == "SKIPPED reason=ended_early"
	assert result.get("deleted_tags", []) == []


# --- Stable merged into the pinned candidate (issue #11980) --------------------

MERGE_SHA = "7" * 40
MAIN_STABLE_RANGE = f"main...{STABLE_BRANCH_SHA}"


# Issue #11980: create-only scratch branch keyed on the merge pair (the
# ruleset blocks branch deletion, so a fixed name could be used only once).
SCRATCH_BRANCH = f"promote-stable-merge-{PROMOTE_SHA[:12]}-{STABLE_BRANCH_SHA[:12]}"


def _candidate_merges(result: dict) -> list:
	"""Merges into the scratch branch (the only place the stable merge is made)."""
	return [call for call in result.get("merge_calls", []) if call.get("base") == SCRATCH_BRANCH]


def _shared_branch_merges(result: dict) -> list:
	"""Merges into promote-candidate: never allowed (it must stay fast-forwardable)."""
	return [call for call in result.get("merge_calls", []) if call.get("base") == "promote-candidate"]


def _merge_response(parents: list[str] | None = None) -> dict:
	return {"sha": MERGE_SHA, "parents": [{"sha": sha} for sha in (parents or [PROMOTE_SHA, STABLE_BRANCH_SHA])]}


def _stable_merge_run(state: dict | None = None, *, extra: dict | None = None, **kwargs):
	store = {"compare_status_by_range": {f"{STABLE_BRANCH_SHA}...{PROMOTE_SHA}": "diverged", MAIN_STABLE_RANGE: "behind"}}
	store.update(extra or {})
	return _pinned_verifying_run(state or _project_state(), stable_status="diverged", extra_store=store, **kwargs)


def test_pinned_diverged_stable_on_main_is_merged_and_the_merge_promoted() -> None:
	result = _stable_merge_run(extra={"merges_response": _merge_response()})
	assert (f"COMPREHENSIVE_PROMOTION_STABLE_MERGED tracking_issue=192 candidate={PROMOTE_SHA} stable_sha={STABLE_BRANCH_SHA} merge_sha={MERGE_SHA}"
		in result["stdout"]), result["stdout"]
	assert _candidate_merges(result) == [{"base": SCRATCH_BRANCH, "head": STABLE_BRANCH_SHA}]
	assert len(result["release_dispatches"]) == 1
	assert result["release_dispatches"][0]["target_sha"] == MERGE_SHA
	state = result["latest_state"]
	assert state["comprehensive_promotion"]["status"] == "dispatched"
	assert state["comprehensive_promotion"]["promote_sha"] == MERGE_SHA
	record = state["comprehensive_promotion_stable_merge"]
	assert (record["candidate"], record["stable_sha"], record["merge_sha"]) == (PROMOTE_SHA, STABLE_BRANCH_SHA, MERGE_SHA)
	assert "COMPREHENSIVE_PROMOTION_DEFERRED" not in result["stdout"]
	assert any(f"compare/{MAIN_STABLE_RANGE}" in str(call) for call in result["api_calls"])
	# The scratch branch is created at the candidate and never deleted;
	# promote-candidate is never written.
	assert SCRATCH_BRANCH not in result.get("deleted_branches", [])
	assert {"branch": SCRATCH_BRANCH, "sha": PROMOTE_SHA} in result.get("created_branches", [])
	assert _shared_branch_merges(result) == []
	assert "promote-candidate" not in result.get("deleted_branches", [])


def test_pinned_stable_merge_refusals_abandon_the_promotion() -> None:
	cases = [
		("conflict", {"merges_error": "gh: Merge conflict (HTTP 409)"}, None),
		("merge_failed", {"merges_error": "HTTP 403: Resource not accessible"}, None),
		("parent_mismatch", {"merges_response": _merge_response([PROMOTE_SHA, MOVED_TIP])}, None),
		("stable_not_on_main", {"compare_status_by_range": {f"{STABLE_BRANCH_SHA}...{PROMOTE_SHA}": "diverged", MAIN_STABLE_RANGE: "ahead"}}, None),
		("disabled", {"merges_response": _merge_response()}, {"COMPREHENSIVE_PROMOTION_STABLE_MERGE_ENABLED": "false"}),
		("scratch_failed", {"merges_response": _merge_response(), "branch_create_race_shas": {SCRATCH_BRANCH: MOVED_TIP}}, None),
	]
	for reason, extra, env in cases:
		result = _stable_merge_run(extra=extra, env_overrides=env)
		promotion = result["latest_state"]["comprehensive_promotion"]
		assert promotion["status"] == "deferred", (reason, promotion)
		assert promotion["reason"] == "stable_not_ancestor"
		assert result["release_dispatches"] == []
		assert f"status=diverged stable_merge={reason}" in result["stdout"], (reason, result["stdout"])
		assert "COMPREHENSIVE_PROMOTION_STABLE_MERGED" not in result["stdout"]
		assert result.get("deleted_tags") == [PIN_TAG]
		# A refused or lost merge never touches the shared promote-candidate branch.
		assert _shared_branch_merges(result) == [], reason
		if reason in ("stable_not_on_main", "disabled", "scratch_failed"):
			assert _candidate_merges(result) == [], reason


def test_unpinned_diverged_stable_is_never_merged() -> None:
	commits = [_commit(PROVING_MERGE_SHA, "Apply analysis recommendations (#400)", "shubhodeep1")]
	result = _verifying_run(_project_state(), compare_commits=commits, stable_status="diverged",
		extra_store={"merges_response": _merge_response()})
	assert "status=diverged stable_merge=not_pinned" in result["stdout"], result["stdout"]
	assert _candidate_merges(result) == []
	assert not any(f"compare/{MAIN_STABLE_RANGE}" in str(call) for call in result["api_calls"])
	# A behind stable is not merged either.
	result = _pinned_verifying_run(_project_state(), stable_status="behind", extra_store={"merges_response": _merge_response()})
	assert "status=behind stable_merge=status_behind" in result["stdout"], result["stdout"]
	assert _candidate_merges(result) == []


def test_later_tick_merges_again_on_the_scratch_branch() -> None:
	# The recorded merge is persisted at once; a later pending tick (for example
	# after a stable tag lookup hold) merges again on the scratch branch, because
	# promote-candidate still holds the candidate.
	state = _project_state()
	state["comprehensive_promotion_stable_merge"] = {"candidate": PROMOTE_SHA, "stable_sha": STABLE_BRANCH_SHA, "merge_sha": MERGE_SHA, "merged_at": 1}
	result = _stable_merge_run(state, extra={"merges_response": _merge_response()})
	assert "Pinned promotion: promote-cycle-frozen and promote-candidate both hold" in result["stdout"], result["stdout"]
	assert "COMPREHENSIVE_PROMOTION_PIN_RELEASED" not in result["stdout"]
	assert _candidate_merges(result) == [{"base": SCRATCH_BRANCH, "head": STABLE_BRANCH_SHA}]
	assert len(result["release_dispatches"]) == 1
	assert result["release_dispatches"][0]["target_sha"] == MERGE_SHA
	# promote-candidate at a merge commit is not the candidate: the pin is released.
	result = _pinned_verifying_run(state, branch_tip=MERGE_SHA)
	assert "COMPREHENSIVE_PROMOTION_PIN_RELEASED" in result["stdout"]
	assert result["release_dispatches"] == []


def test_existing_scratch_branch_is_reused_only_when_safe() -> None:
	# Issue #11980: the ruleset blocks branch deletion, so the pair-keyed
	# scratch branch of an earlier tick still exists. Its earlier merge is
	# promoted without a new merge...
	result = _stable_merge_run(extra={"merges_response": _merge_response(),
		"branch_create_race_shas": {SCRATCH_BRANCH: MERGE_SHA},
		"commit_parents": {MERGE_SHA: [PROMOTE_SHA, STABLE_BRANCH_SHA]}})
	assert f"COMPREHENSIVE_PROMOTION_STABLE_MERGED tracking_issue=192 candidate={PROMOTE_SHA} stable_sha={STABLE_BRANCH_SHA} merge_sha={MERGE_SHA}" in result["stdout"], result["stdout"]
	assert _candidate_merges(result) == []
	assert len(result["release_dispatches"]) == 1
	assert result["release_dispatches"][0]["target_sha"] == MERGE_SHA
	assert SCRATCH_BRANCH not in result.get("deleted_branches", [])
	# ...and a branch still at the candidate (an earlier merge failed) is merged on again.
	result = _stable_merge_run(extra={"merges_response": _merge_response(),
		"branch_create_race_shas": {SCRATCH_BRANCH: PROMOTE_SHA}})
	assert "COMPREHENSIVE_PROMOTION_STABLE_MERGED" in result["stdout"], result["stdout"]
	assert _candidate_merges(result) == [{"base": SCRATCH_BRANCH, "head": STABLE_BRANCH_SHA}]
	assert result["release_dispatches"][0]["target_sha"] == MERGE_SHA
