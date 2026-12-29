#!/usr/bin/env python3
"""Merge-conflict hand-over in scripts/review_rb_judge.sh (issue #11754).

On the mergeable=false skip path the review-blocked judge hands a PR whose
conflict resolver stopped (no progress / attempts exhausted) on the judged
head to the unblock judge: one ai:merge-conflict-handover:v1 comment on the
PR and ai:needs-human on the linked issues. Anything missing, untrusted or
for another head changes nothing, and judge_skip_reason stays merge_conflict.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
JUDGE = ROOT / "scripts" / "review_rb_judge.sh"
HEAD = "cd" * 20
OTHER = "ef" * 20
FUNCTIONS = ("rb_judge_merge_conflict_scan", "rb_judge_merge_conflict_field", "rb_judge_merge_conflict_handover")


def _src() -> str:
	return JUDGE.read_text(encoding="utf-8")


def _function(name: str) -> str:
	match = re.search(rf"^{re.escape(name)}\(\)\n\{{\n.*?^\}}\n", _src(), re.M | re.S)
	assert match, f"function {name} not found"
	return match.group(0)


def _stop(head: str = HEAD, kind: str = "no_progress", pr: int = 12) -> str:
	return f"**AI review/autofix failed**\n\n<!-- ai:resolver-stop:v1 pr={pr} head={head} kind={kind} -->\n\n<!-- review-autofix-failure:v1 x -->"


def _comment(body: str, author: object = "github-actions") -> dict:
	return {"author": {"login": author} if isinstance(author, str) else author, "body": body}


def _run(tmp_path: Path, comments: list, *, issues: str = "31\n", login: str = "", post_fails: bool = False,
		user_login: str = "pipeline-bot", **env: str) -> dict:
	if shutil.which("bash") is None or shutil.which("python3") is None:
		pytest.skip("bash and python3 are required")
	log = tmp_path / "calls.jsonl"
	output = tmp_path / "github_output"
	output.write_text("", encoding="utf-8")
	program = "set -euo pipefail\n" + "".join(_function(name) for name in FUNCTIONS)
	program += f'''
_rec() {{ python3 -c 'import json,sys; print(json.dumps(sys.argv[1:]))' "$@" >> "{log}"; }}
rb_judge_post_issue_comment() {{ _rec post "$@"; [ "${{POST_FAILS:-false}}" != "true" ]; }}
gh() {{ _rec gh "$@"; if [ "$1 $2" = "api user" ]; then echo "${{USER_LOGIN}}"; fi; if [ "$1 $2" = "issue edit" ] && [ "${{LABEL_FAILS:-}}" = "$3" ]; then return 1; fi; }}
gh_retry() {{ "$@"; }}
rb_judge_merge_conflict_handover
echo "judge_skip_reason=merge_conflict" >> "$GITHUB_OUTPUT"
'''
	script = tmp_path / "run.sh"
	script.write_text(program, encoding="utf-8")
	run_env = {k: v for k, v in os.environ.items() if not k.startswith("RB_JUDGE_")}
	run_env.update(PR_NUMBER="12", RB_JUDGED_HEAD_SHA=HEAD, PR_COMMENTS=json.dumps(comments), ISSUE_NUMBERS=issues,
		REPOSITORY="o/r", PR_BASE_REF="main", GITHUB_OUTPUT=str(output), RB_JUDGE_RED_CHECK_PIPELINE_LOGIN=login,
		POST_FAILS="true" if post_fails else "false", USER_LOGIN=user_login, PYTHONDONTWRITEBYTECODE="1")
	run_env.update(env)
	result = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=run_env)
	assert result.returncode == 0, result.stderr
	calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
	lines = [line for line in result.stdout.splitlines() if line.startswith("RB_JUDGE_MERGE_CONFLICT_HANDOVER ")]
	assert len(lines) == 1, result.stdout
	return {"calls": calls, "log": lines[0], "output": output.read_text(encoding="utf-8"), "stdout": result.stdout}


def _posts(run: dict) -> list[str]:
	return [call[-1] for call in run["calls"] if call[0] == "post"]


def _labels(run: dict) -> list[str]:
	return [call[3] for call in run["calls"] if call[:3] == ["gh", "issue", "edit"] and "--add-label" in call]


def test_trusted_stop_marker_hands_over_once(tmp_path: Path) -> None:
	run = _run(tmp_path, [_comment(_stop())], issues="31\n32\n")
	posts = _posts(run)
	assert len(posts) == 1
	assert posts[0].startswith("body=") and posts[0].rstrip().endswith(
		f"<!-- ai:merge-conflict-handover:v1 pr=12 head={HEAD} base=main kind=no_progress -->")
	assert _labels(run) == ["31", "32"]
	assert all(call[call.index("--add-label") + 1] == "ai:needs-human" for call in run["calls"] if "--add-label" in call)
	assert run["log"] == f"RB_JUDGE_MERGE_CONFLICT_HANDOVER pr=12 head={HEAD} kind=no_progress outcome=handed_over reason=none"
	assert "merge_conflict_handover=true\n" in run["output"]
	# The skip reason downstream steps read is unchanged.
	assert run["output"].endswith("judge_skip_reason=merge_conflict\n")
	# Nothing is closed or merged.
	assert not [call for call in run["calls"] if "close" in call or "merge" in call or "-X" in call]


def test_no_linked_issue_labels_the_pr_and_bot_rest_author_counts(tmp_path: Path) -> None:
	run = _run(tmp_path, [_comment(_stop(kind="exhausted"), "github-actions[bot]")], issues="", PR_BASE_REF="bad..ref")
	assert _labels(run) == ["12"]
	assert "base=unknown kind=exhausted -->" in _posts(run)[0]


def test_pipeline_login_marker_is_trusted_after_one_user_read(tmp_path: Path) -> None:
	run = _run(tmp_path, [_comment(_stop(), "pipeline-bot")])
	assert "outcome=handed_over" in run["log"]
	assert [call for call in run["calls"] if call[:3] == ["gh", "api", "user"]] != []


@pytest.mark.parametrize(
	"case,comments,reason",
	[
		("missing", [], "no_resolver_state"),
		("other_pr", [_comment(_stop(pr=13))], "no_resolver_state"),
		("head_mismatch", [_comment(_stop(head=OTHER))], "head_mismatch"),
		("untrusted", [_comment(_stop(), "mallory")], "untrusted"),
		("bad_kind", [_comment(_stop().replace("kind=no_progress", "kind=scope"))], "no_resolver_state"),
	],
)
def test_missing_untrusted_or_other_head_changes_nothing(tmp_path: Path, case: str, comments: list, reason: str) -> None:
	run = _run(tmp_path, comments)
	assert _posts(run) == [] and _labels(run) == [], case
	assert f"outcome=skipped reason={reason}" in run["log"], case
	assert "merge_conflict_handover=false\n" in run["output"], case
	assert run["output"].endswith("judge_skip_reason=merge_conflict\n"), case


def test_existing_handover_is_not_posted_again(tmp_path: Path) -> None:
	posted = f"Handed over.\n\n<!-- ai:merge-conflict-handover:v1 pr=12 head={HEAD} base=main kind=no_progress -->"
	run = _run(tmp_path, [_comment(_stop()), _comment(posted, "pipeline-bot")], login="pipeline-bot")
	assert _posts(run) == [] and _labels(run) == []
	assert "outcome=already_posted" in run["log"]
	# A copy from another author does not count as posted.
	(tmp_path / "x").mkdir()
	run = _run(tmp_path / "x", [_comment(_stop()), _comment(posted, "mallory")], login="pipeline-bot")
	assert "outcome=handed_over" in run["log"] and len(_posts(run)) == 1


def test_post_failure_is_not_recorded_as_handed_over(tmp_path: Path) -> None:
	# Labels go first; a failed post leaves no marker, so the next pass retries.
	run = _run(tmp_path, [_comment(_stop())], post_fails=True)
	assert len(_posts(run)) == 1 and _labels(run) == ["31"]
	assert "outcome=skipped reason=post_failed" in run["log"]
	assert "merge_conflict_handover=false\n" in run["output"]


@pytest.mark.parametrize("issues,failing", [("31\n32\n", "32"), ("", "12")], ids=["linked_issue", "pr_fallback"])
def test_label_failure_posts_no_marker_so_the_next_pass_retries(tmp_path: Path, issues: str, failing: str) -> None:
	run = _run(tmp_path, [_comment(_stop())], issues=issues, LABEL_FAILS=failing)
	assert _posts(run) == []
	assert "outcome=skipped reason=label_failed" in run["log"]
	assert "merge_conflict_handover=false\n" in run["output"]
	assert run["output"].endswith("judge_skip_reason=merge_conflict\n")
	# The next pass (still no hand-over marker) writes the labels and posts.
	(tmp_path / "retry").mkdir()
	again = _run(tmp_path / "retry", [_comment(_stop())], issues=issues)
	assert "outcome=handed_over" in again["log"] and len(_posts(again)) == 1


@pytest.mark.parametrize("value", ["false", " FALSE "])
def test_switch_off_changes_nothing(tmp_path: Path, value: str) -> None:
	run = _run(tmp_path, [_comment(_stop())], RB_JUDGE_MERGE_CONFLICT_HANDOVER_ENABLED=value)
	assert run["calls"] == []
	assert "outcome=skipped reason=disabled" in run["log"]


def test_handover_runs_only_on_the_merge_conflict_skip_path() -> None:
	src = _src()
	skip = 'echo "judge_skip_reason=merge_conflict" >> "$GITHUB_OUTPUT"\n'
	assert src.count(skip) == 1
	after = src[src.index(skip) + len(skip):]
	assert re.match(r"\s*# Issue #11754[^\n]*\n\s*rb_judge_merge_conflict_handover \|\| true\n", after)
	assert src.count("rb_judge_merge_conflict_handover || true") == 1
	body = _function("rb_judge_merge_conflict_handover")
	assert "gh pr close" not in body and "state=closed" not in body and "gh pr merge" not in body


def test_judge_step_forwards_merge_conflict_handover_switch() -> None:
	# #12253: the #11754 hand-over switch must reach the review-blocked judge from a repository variable.
	import yaml

	workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "review_autofix.yml").read_text(encoding="utf-8"))
	steps = {step["name"]: step for step in workflow["jobs"]["codex-agent"]["steps"] if "name" in step}
	env = steps["Review-blocked judge decision"]["env"]
	assert env["RB_JUDGE_MERGE_CONFLICT_HANDOVER_ENABLED"] == "${{ vars.RB_JUDGE_MERGE_CONFLICT_HANDOVER_ENABLED || 'true' }}"
