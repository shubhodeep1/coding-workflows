"""Issue #12461: stall recovery does not judge or re-trigger review on a PR
parked by the `.claude` live-copy pre-merge hold.

Two layers:
- `_stall_pr_claude_live_copy_hold` and `_stall_pr_ai_hold_reason`, extracted
  from scripts/orchestrate_poll_process.sh and run on their own with a stubbed
  `gh_retry` (gates, trust rule, head match, per-process cache, fail open);
- behavioural scenarios through the shared `_run_poller` harness for a
  standalone `ai:done` issue whose PR carries `ai:needs-human` and the hold
  marker (no judge call, no review dispatch, no attempt counted; a marker on an
  older head resumes normal recovery).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.agents_doc import agents_text
from tests.test_orchestrate_poll_process import (
	_base_state,
	_extract_latest_standalone_state,
	_run_poller,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
PREFIX = "STALL_CLAUDE_LIVE_HOLD"
REPO = "shubhodeep1/coding-workflows"
HEAD = "a" * 40
OLD_HEAD = "b" * 40
TOKEN = "claude_live_copy_hold"


def _marker(pr: int, head: str) -> str:
	return f"<!-- ai:claude-live-copy-premerge-hold:v1 pr={pr} head={head} -->"


def _extract_function(name: str) -> str:
	text = SCRIPT.read_text(encoding="utf-8")
	match = re.search(rf"^{re.escape(name)}\(\)\s*\{{\n.*?^\}}\n", text, re.M | re.S)
	assert match, f"{name} not found in {SCRIPT}"
	return match.group(0)


def _rest_pr(**overrides) -> dict:
	pr = {
		"number": 77,
		"state": "open",
		"merged": False,
		"draft": False,
		"title": "AI implementation for issue #76",
		"head": {"sha": HEAD, "ref": "ai/issue-76"},
		"labels": [{"name": "ai:done"}, {"name": "ai:needs-human"}],
	}
	pr.update(overrides)
	return pr


def _trusted_comment(pr: int = 77, head: str = HEAD, association: str = "OWNER", login: str = "shubhodeep1") -> dict:
	return {
		"body": f"**held**\n\n{_marker(pr, head)}",
		"user": {"login": login},
		"author_association": association,
	}


def _run_helper(
	tmp_path: Path,
	payloads: list[dict],
	comments: list[dict] | None,
	*,
	repo: str = REPO,
	gate: str | None = None,
	stall_minutes: str | None = "30",
	function: str = "_stall_pr_ai_hold_reason",
) -> dict:
	"""Run `function` once per payload in one shell (one poller process)."""
	calls = tmp_path / "gh_calls.log"
	cache = tmp_path / "hold_cache"
	cache.write_text("", encoding="utf-8")
	fixture = tmp_path / "comments.json"
	if comments is not None:
		fixture.write_text(json.dumps(comments), encoding="utf-8")
	lines = [
		"set -euo pipefail",
		"gh_retry() {",
		f"  printf '%s\\n' \"$*\" >> {str(calls)!r}",
		f"  [ -f {str(fixture)!r} ] || return 1",
		f"  cat {str(fixture)!r}",
		"}",
		_extract_function("_stall_pr_claude_live_copy_hold"),
		_extract_function("_stall_pr_ai_hold_reason"),
	]
	for index, payload in enumerate(payloads):
		args = f"\"$PAYLOAD_{index}\"" + (f" {stall_minutes}" if stall_minutes is not None else "")
		lines.append(f"printf 'OUT%s=%s\\n' {index} \"$({function} {args})\"")
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"HOME": str(tmp_path),
		"GITHUB_REPOSITORY": repo,
		"_STALL_CLAUDE_LIVE_HOLD_CACHE_FILE": str(cache),
	}
	if gate is not None:
		env["CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY"] = gate
	for index, payload in enumerate(payloads):
		env[f"PAYLOAD_{index}"] = json.dumps(payload)
	proc = subprocess.run(["bash", "-c", "\n".join(lines)], capture_output=True, text=True, env=env, check=False)
	assert proc.returncode == 0, proc.stderr
	outs = {}
	for line in proc.stdout.splitlines():
		m = re.match(r"^OUT(\d+)=(.*)$", line)
		if m:
			outs[int(m.group(1))] = m.group(2)
	return {
		"outs": [outs.get(i, "") for i in range(len(payloads))],
		"stderr": proc.stderr,
		"calls": calls.read_text(encoding="utf-8").splitlines() if calls.exists() else [],
		"cache": cache.read_text(encoding="utf-8"),
	}


# --- helper level ----------------------------------------------------------------------------


def test_trusted_marker_on_current_head_holds_and_second_check_hits_cache(tmp_path):
	result = _run_helper(tmp_path, [_rest_pr(), _rest_pr()], [_trusted_comment()])
	assert result["outs"] == [TOKEN, TOKEN]
	assert len(result["calls"]) == 1
	assert "repos/shubhodeep1/coding-workflows/issues/77/comments?per_page=100" in result["calls"][0]
	assert "--paginate" in result["calls"][0]
	assert f"{PREFIX} pr=77 head={HEAD[:12]} outcome=held source=read" in result["stderr"]
	assert f"{PREFIX} pr=77 head={HEAD[:12]} outcome=held source=cache" in result["stderr"]
	assert result["cache"] == f"77 {HEAD} held\n"


def test_graphql_shaped_payloads_hold(tmp_path):
	raw_graphql = {
		"number": 77,
		"state": "OPEN",
		"merged": False,
		"isDraft": False,
		"title": "AI implementation",
		"headRefOid": HEAD,
		"labels": {"nodes": [{"name": "ai:needs-human"}]},
	}
	batched = {
		"number": 77,
		"state": "OPEN",
		"merged": False,
		"draft": False,
		"title": "AI implementation",
		"head_sha": HEAD,
		"labels": ["ai:needs-human"],
	}
	result = _run_helper(tmp_path, [raw_graphql, batched], [_trusted_comment()])
	assert result["outs"] == [TOKEN, TOKEN]


def test_bot_login_marker_holds(tmp_path):
	result = _run_helper(tmp_path, [_rest_pr()], [_trusted_comment(association="NONE", login="ai-bot[bot]")])
	assert result["outs"] == [TOKEN]


@pytest.mark.parametrize(
	"comment",
	[
		_trusted_comment(head=OLD_HEAD),
		_trusted_comment(association="NONE", login="attacker"),
		_trusted_comment(association="CONTRIBUTOR", login="drive-by"),
		_trusted_comment(pr=78),
	],
	ids=["older_head", "untrusted_none", "untrusted_contributor", "other_pr"],
)
def test_non_matching_marker_does_not_hold(tmp_path, comment):
	result = _run_helper(tmp_path, [_rest_pr()], [comment])
	assert result["outs"] == [""]
	assert f"{PREFIX} pr=77 head={HEAD[:12]} outcome=clear source=read" in result["stderr"]
	assert result["cache"] == f"77 {HEAD} clear\n"


def test_no_needs_human_label_makes_no_call(tmp_path):
	result = _run_helper(tmp_path, [_rest_pr(labels=[{"name": "ai:done"}])], [_trusted_comment()])
	assert result["outs"] == [""]
	assert result["calls"] == []
	assert PREFIX not in result["stderr"]


@pytest.mark.parametrize(
	"overrides",
	[
		{"state": "closed"},
		{"merged": True},
		{"head": {"sha": "not-a-sha"}},
		{"head": {}},
		{"number": "abc"},
	],
	ids=["closed", "merged", "bad_head", "no_head", "bad_number"],
)
def test_malformed_or_inactive_payload_makes_no_call(tmp_path, overrides):
	result = _run_helper(tmp_path, [_rest_pr(**overrides)], [_trusted_comment()])
	assert result["outs"] == [""]
	assert result["calls"] == []


def test_other_repository_makes_no_call(tmp_path):
	result = _run_helper(tmp_path, [_rest_pr()], [_trusted_comment()], repo="acme/widgets")
	assert result["outs"] == [""]
	assert result["calls"] == []


def test_gate_is_case_insensitive_and_star_matches_any_repository(tmp_path):
	upper = _run_helper(tmp_path, [_rest_pr()], [_trusted_comment()], gate="ShubhoDeep1/Coding-Workflows")
	assert upper["outs"] == [TOKEN]
	star_dir = tmp_path / "star"
	star_dir.mkdir()
	star = _run_helper(star_dir, [_rest_pr()], [_trusted_comment()], repo="acme/widgets", gate="*")
	assert star["outs"] == [TOKEN]
	assert "repos/acme/widgets/issues/77/comments" in star["calls"][0]


def test_read_failure_fails_open_and_is_not_cached(tmp_path):
	result = _run_helper(tmp_path, [_rest_pr(), _rest_pr()], None)
	assert result["outs"] == ["", ""]
	assert len(result["calls"]) == 2
	assert result["stderr"].count(f"{PREFIX} pr=77 head={HEAD[:12]} outcome=unavailable source=read") == 2
	assert result["cache"] == ""


def test_conflict_sweep_call_without_stall_minutes_is_unchanged(tmp_path):
	result = _run_helper(tmp_path, [_rest_pr()], [_trusted_comment()], stall_minutes=None)
	assert result["outs"] == [""]
	assert result["calls"] == []


def test_draft_and_skip_ai_keep_priority(tmp_path):
	result = _run_helper(
		tmp_path,
		[_rest_pr(draft=True), _rest_pr(title="[skip ai] held")],
		[_trusted_comment()],
	)
	assert result["outs"] == ["draft", "skip_ai_title"]
	assert result["calls"] == []


def test_close_linked_pr_projection_carries_head_and_holds(tmp_path):
	# close_linked_pr is the close backstop; its `pulls/<n>` --jq projection
	# must carry the head so the hold check can match the per-head marker.
	func = _extract_function("close_linked_pr")
	match = re.search(r"pulls/\$\{pr_num\}\" \\\n\s+--jq '([^']*)'", func)
	assert match, "close_linked_pr pulls/<n> --jq projection not found"
	projected = subprocess.run(
		["jq", "-c", match.group(1)],
		input=json.dumps(_rest_pr()),
		capture_output=True,
		text=True,
		check=True,
	).stdout.strip()
	payload = json.loads(projected)
	assert payload["head_sha"] == HEAD
	result = _run_helper(tmp_path, [payload], [_trusted_comment()])
	assert result["outs"] == [TOKEN]


def test_fresh_read_ignores_cached_clear_and_sees_new_marker(tmp_path):
	# close_linked_pr sets _STALL_CLAUDE_LIVE_HOLD_FRESH_READ=1: a `clear`
	# cached before the marker was posted on the same head must not let the
	# backstop close the now-held PR.
	cache = tmp_path / "hold_cache"
	fixture = tmp_path / "comments.json"
	fixture.write_text(json.dumps([_trusted_comment()]), encoding="utf-8")
	script = "\n".join([
		"set -euo pipefail",
		f"gh_retry() {{ cat {str(fixture)!r}; }}",
		_extract_function("_stall_pr_claude_live_copy_hold"),
		_extract_function("_stall_pr_ai_hold_reason"),
		"printf 'CACHED=%s\\n' \"$(_stall_pr_ai_hold_reason \"$PAYLOAD\" 30)\"",
		"printf 'FRESH=%s\\n' \"$(_STALL_CLAUDE_LIVE_HOLD_FRESH_READ=1 _stall_pr_ai_hold_reason \"$PAYLOAD\" 30)\"",
		"printf 'AFTER=%s\\n' \"$(_stall_pr_ai_hold_reason \"$PAYLOAD\" 30)\"",
	])
	cache.write_text(f"77 {HEAD} clear\n", encoding="utf-8")
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"HOME": str(tmp_path),
		"GITHUB_REPOSITORY": REPO,
		"_STALL_CLAUDE_LIVE_HOLD_CACHE_FILE": str(cache),
		"PAYLOAD": json.dumps(_rest_pr()),
	}
	proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, check=False)
	assert proc.returncode == 0, proc.stderr
	assert "CACHED=\n" in proc.stdout
	assert f"FRESH={TOKEN}\n" in proc.stdout
	assert f"AFTER={TOKEN}\n" in proc.stdout
	assert f"{PREFIX} pr=77 head={HEAD[:12]} outcome=held source=read" in proc.stderr


def test_close_linked_pr_requests_fresh_read():
	func = _extract_function("close_linked_pr")
	assert '_STALL_CLAUDE_LIVE_HOLD_FRESH_READ=1 _stall_pr_ai_hold_reason "${pr_meta_json}"' in func


def test_linked_pr_graphql_selects_and_projects_head():
	func = _extract_function("_fetch_linked_pr_status_graphql")
	assert re.search(r"number state merged isDraft title\n\s+labels\(first: 100\) \{ nodes \{ name \} \}\n\s+baseRefName\n\s+headRefOid\n", func)
	assert "head_sha: (.headRefOid // null)" in func


def test_prefix_registered_in_agents_doc():
	# Read through agents_doc so the check holds before and after the release
	# fold deletes the agents.d fragment.
	text = agents_text()
	assert f"- `{PREFIX}`" in text
	assert f"LOG_PREFIX.name={PREFIX}" in text


# --- poller level ----------------------------------------------------------------------------

POLLER_HEAD = "0000000000000000000000000000000000000419"


def _held_run(marker_head: str, recovery_count: int, **extra) -> dict:
	standalone_state_comment = (
		"<!-- AI_STANDALONE_STALL_STATE_V1\n"
		+ json.dumps({
			"schema_version": 1,
			"last_seen_phase": "ai:done",
			"status_since_ts": 1,
			"stall_recovery_count": recovery_count,
		})
		+ "\nAI_STANDALONE_STALL_STATE_V1 -->"
	)
	pr = {
		"number": 419,
		"body": "Automated implementation. Closes #504",
		"state": "open",
		"baseRefName": "main",
		"headRefName": "ai/issue-504",
		"headRefFromApi": "ai/issue-504",
		"headSha": POLLER_HEAD,
		"mergeable": True,
		"mergeable_state": "clean",
		"title": "AI implementation for issue #504",
		"labels": ["ai:needs-human"],
	}
	return _run_poller(
		state=_base_state(status="complete"),
		enable_validation="false",
		max_validate_cycles="3",
		issue_labels={10: ["ai:merged"], 504: ["ai:done"], 419: []},
		issue_comments={
			504: [standalone_state_comment],
			419: [{
				"body": f"**`.claude` live copies differ: merge held for a person**\n\n{_marker(419, marker_head)}",
				"user": {"login": "shubhodeep1"},
				"author_association": "OWNER",
			}],
		},
		issue_linked_prs={504: 419},
		mock_gh_issue_list_label_filter=True,
		prs=[pr],
		mock_git_push_success=True,
		env_overrides={"CLAUDE_LIVE_COPY_PREMERGE_HOLD_REPOSITORY": "owner/repo"},
		**extra,
	)


def _assert_held(result: dict, recovery_count: int) -> None:
	assert f"STALL_SKIP issue=504 reason=pr_ai_hold pr=419 detail={TOKEN} phase=ai:done action=none" in result["stdout"], result["stdout"]
	assert [d for d in result.get("review_dispatches", []) if str(d.get("pr_number")) == "419"] == []
	assert result.get("git_push_calls", []) == []
	standalone_state = _extract_latest_standalone_state(result["issues"]["504"]["comments"])
	assert standalone_state is not None
	assert standalone_state["stall_recovery_count"] == recovery_count
	assert standalone_state.get("phase_attempts", {}).get("ai:done", 0) == 0
	assert not any(
		"Stall Judge" in str(comment.get("body", ""))
		for comment in result["issues"]["504"]["comments"]
	)


def test_poller_held_pr_skips_stall_judge():
	result = _held_run(
		POLLER_HEAD,
		recovery_count=2,
		mock_stall_judge_json={"action": "retrigger_review", "justification": "test", "confidence": "high"},
	)
	_assert_held(result, 2)


def test_poller_held_pr_skips_ladder_retrigger_review():
	result = _held_run(POLLER_HEAD, recovery_count=0)
	_assert_held(result, 0)
	assert "STALL_REVIEW_RETRIGGER_SKIP" in result["stdout"]
	assert f"reason=pr_ai_hold detail={TOKEN}" in result["stdout"]


def test_poller_marker_on_older_head_resumes_recovery():
	result = _held_run("1" * 40, recovery_count=0)
	assert f"detail={TOKEN}" not in result["stdout"], result["stdout"]
	assert [d for d in result.get("review_dispatches", []) if str(d.get("pr_number")) == "419"] or result.get("git_push_calls"), result["stdout"]
