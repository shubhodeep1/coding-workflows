"""Regression tests for #10935 (incident #10910): a trusted human `/approved`
on an issue with no phase label restores `ai:awaiting-approval` and continues.

The implement "Precheck approval phase label" step is extracted from the
workflow and run under bash with a `gh` stub. Every case that does not
qualify keeps today's `wrong_phase` skip; an issue with no phase label also
logs a `gate=no_phase_restore` skip line naming the reason.
"""

from __future__ import annotations

import hashlib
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
LABEL_HELPERS = REPO_ROOT / "scripts" / "label_helpers.sh"
PRECHECK_STEP = "Precheck approval phase label"
APPROVAL_AT = "2026-12-08T08:54:13Z"
WRONG_PHASE_LINE = "AI_PHASE_GATE_V1 phase=implement gate=phase_precheck reason=wrong_phase outcome=skip issue=10910"
CONTINUE_LINE = (
	"AI_PHASE_GATE_V1 phase=implement gate=no_phase_restore reason=trusted_plan "
	"outcome=continue issue=10910 comment_id=777"
)
STOP_LABELS = (
	"ai:scope-blocked",
	"ai:destructive-blocked",
	"ai:needs-human",
	"ai:blocked",
	"ai:orchestrator-tracking",
	"ai:claude-capacity-wait",
	"ai:merge-lease-wait",
	# Plan-split source issue: an orchestrator project already owns the plan.
	"ai:split-to-project",
)

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required")

_GH_STUB = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["MOCK_GH_LOG"], "a", encoding="utf-8") as fh:
	fh.write(" ".join(args) + "\n")
if not args or args[0] != "api":
	sys.stderr.write("gh-stub: unsupported invocation: %r\n" % (args,))
	sys.exit(2)
endpoint = next((a for a in args[1:] if a.startswith("repos/")), "")
if endpoint.endswith("/labels"):
	if os.environ.get("MOCK_LABEL_POST_FAIL") == "1":
		sys.stderr.write("gh: Server Error (HTTP 500)\n")
		sys.exit(1)
	sys.stdout.write(os.environ["MOCK_LABEL_POST_RESP"])
	sys.exit(0)
if "/labels/" in endpoint and "DELETE" in args:
	if os.environ.get("MOCK_LABEL_DELETE_FAIL") == "1":
		sys.stderr.write("gh: Server Error (HTTP 500)\n")
		sys.exit(1)
	sys.stdout.write("[]")
	sys.exit(0)
if "/comments" in endpoint:
	if os.environ.get("MOCK_COMMENTS_FAIL") == "1":
		sys.stderr.write("gh: Server Error (HTTP 502)\n")
		sys.exit(1)
	sys.stdout.write(os.environ["MOCK_COMMENTS_JSON"])
	sys.exit(0)
if endpoint.startswith("repos/owner/repo/issues/"):
	sys.stdout.write(os.environ["MOCK_ISSUE_JSON"])
	sys.exit(0)
sys.stderr.write("gh-stub: unsupported endpoint: %r\n" % (args,))
sys.exit(2)
'''


def _step() -> dict:
	doc = yaml.safe_load(IMPLEMENT_WORKFLOW.read_text(encoding="utf-8"))
	for job in doc["jobs"].values():
		for step in job.get("steps", []):
			if step.get("name") == PRECHECK_STEP:
				return step
	raise AssertionError(f"step not found: {PRECHECK_STEP}")


def _render(script: str) -> str:
	rendered = re.sub(r"\$\{\{\s*github\.repository\s*\}\}", "owner/repo", script)
	assert "${{" not in rendered, rendered
	return rendered


def _plan_comment(**over) -> dict:
	comment = {
		"id": 100,
		"body": "Implementation Plan\n\n## Steps\n- do it\n",
		"created_at": "2026-12-08T08:00:00Z",
		"user": {"login": "github-actions[bot]", "type": "Bot"},
		"author_association": "NONE",
	}
	comment.update(over)
	return comment


def _approval_comment() -> dict:
	return {
		"id": 777,
		"body": "/approved",
		"created_at": APPROVAL_AT,
		"user": {"login": "maintainer", "type": "User"},
		"author_association": "OWNER",
	}


class _Run:
	def __init__(self, proc: subprocess.CompletedProcess, tmp: Path, runtime: Path) -> None:
		self.proc = proc
		self.out = proc.stdout + proc.stderr
		self.gh_log = (tmp / "gh_log").read_text(encoding="utf-8")
		self.github_env = (tmp / "github_env").read_text(encoding="utf-8")
		meta = runtime / "issue_meta.json"
		self.meta = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else None

	@property
	def skipped(self) -> bool:
		return "SKIP_IMPLEMENT=true" in self.github_env

	@property
	def label_posted(self) -> bool:
		return "/labels" in self.gh_log

	@property
	def comments_read(self) -> bool:
		return "/comments" in self.gh_log

	def meta_labels(self) -> list[str]:
		assert self.meta is not None
		return [label["name"] for label in self.meta.get("labels", [])]


def _run(
	tmp: Path,
	*,
	labels: list[str] | None = None,
	comments: list[dict] | None = None,
	env_over: dict[str, str] | None = None,
) -> _Run:
	labels = ["ai:engine-claude"] if labels is None else labels
	comments = [_plan_comment(), _approval_comment()] if comments is None else comments
	bin_dir = tmp / "bin"
	bin_dir.mkdir()
	gh = bin_dir / "gh"
	gh.write_text(_GH_STUB, encoding="utf-8")
	gh.chmod(0o755)
	for name in ("gh_log", "github_env"):
		(tmp / name).write_text("", encoding="utf-8")
	run_id = "10935" + str(int(hashlib.sha256(str(tmp).encode()).hexdigest()[:10], 16))
	runtime = Path(f"/tmp/codex-implement-{run_id}")
	shutil.rmtree(runtime, ignore_errors=True)
	issue = {
		"number": 10910,
		"state": "open",
		"title": "Some issue",
		"body": "Issue body\n",
		"labels": [{"name": name} for name in labels],
	}
	post_resp = [{"name": name} for name in labels + ["ai:awaiting-approval"]]
	env = os.environ.copy()
	env.update(
		{
			"PYTHONDONTWRITEBYTECODE": "1",
			"PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
			"ISSUE_NUMBER": "10910",
			"APPROVAL_COMMENT_ID": "777",
			"APPROVAL_COMMENT_CREATED_AT": APPROVAL_AT,
			"APPROVAL_COMMENT_USER_TYPE": "User",
			"APPROVAL_COMMENT_AUTHOR_ASSOCIATION": "OWNER",
			"APPROVAL_COMMENT_AUTO_APPROVED": "false",
			"IMPLEMENT_NO_PHASE_APPROVAL_RESTORE_ENABLED": "true",
			"GITHUB_RUN_ID": run_id,
			"GITHUB_ENV": str(tmp / "github_env"),
			"GH_TOKEN": "test-token",
			"MOCK_GH_LOG": str(tmp / "gh_log"),
			"MOCK_ISSUE_JSON": json.dumps(issue),
			"MOCK_COMMENTS_JSON": json.dumps(comments),
			"MOCK_LABEL_POST_RESP": json.dumps(post_resp),
		}
	)
	for key in ("GH_API_RETRY_HELPERS", "MOCK_COMMENTS_FAIL", "MOCK_LABEL_POST_FAIL", "MOCK_LABEL_DELETE_FAIL"):
		env.pop(key, None)
	env.update(env_over or {})
	script = tmp / "precheck.sh"
	script.write_text(_render(_step()["run"]), encoding="utf-8")
	try:
		proc = subprocess.run(
			["bash", str(script)], cwd=str(tmp), env=env, capture_output=True, text=True, timeout=60
		)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		return _Run(proc, tmp, runtime)
	finally:
		shutil.rmtree(runtime, ignore_errors=True)


# The skip warning names a recovery step that fits the reason: adding the
# label alone would bypass the stop-label and plan checks.
_RECOVERY_HINTS = {
	"default": "To recover, add ai:awaiting-approval and post /approved again.",
	"stop_label": "Remove the stop label first, then add ai:awaiting-approval and post /approved again.",
	"no_plan": "get a plan posted first (for example with /reclarify) instead of adding ai:awaiting-approval.",
	"untrusted_trigger": "The approval must come from an OWNER, MEMBER or COLLABORATOR",
}
_ORCHESTRATOR_OWNED_HINT = (
	"means an orchestrator project owns this issue's plan: do not remove that label or approve this issue directly"
)
# The ending depends on the label: a tracking issue is the project itself, so
# it must not be told to follow "the project's tracking issue".
_ORCHESTRATOR_OWNED_TAILS = {
	"ai:split-to-project": "; follow the project's tracking issue instead.",
	"ai:orchestrator-tracking": (
		"; this is the project's tracking issue: it is never implemented directly, and its sub-issues carry the work."
	),
}


def _assert_no_phase_skip(result: _Run, reason: str) -> None:
	assert result.skipped, result.out
	assert WRONG_PHASE_LINE in result.out
	assert (
		f"AI_PHASE_GATE_V1 phase=implement gate=no_phase_restore reason={reason} "
		"outcome=skip issue=10910 comment_id=777"
	) in result.out
	assert _RECOVERY_HINTS.get(reason, _RECOVERY_HINTS["default"]) in result.out
	assert not result.label_posted, result.gh_log


def test_trusted_no_phase_approval_with_trusted_plan_restores_and_continues(tmp_path: Path) -> None:
	result = _run(tmp_path)
	assert not result.skipped, result.out
	assert result.label_posted
	assert "-X POST repos/owner/repo/issues/10910/labels -f labels[]=ai:awaiting-approval" in result.gh_log
	assert "ai:awaiting-approval" in result.meta_labels()
	assert CONTINUE_LINE in result.out
	assert WRONG_PHASE_LINE not in result.out


def test_member_authored_plan_qualifies(tmp_path: Path) -> None:
	plan = _plan_comment(user={"login": "dev", "type": "User"}, author_association="MEMBER")
	result = _run(tmp_path, comments=[plan, _approval_comment()])
	assert not result.skipped, result.out
	assert CONTINUE_LINE in result.out


@pytest.mark.parametrize("stop_label", STOP_LABELS)
def test_stop_label_still_skips(tmp_path: Path, stop_label: str) -> None:
	result = _run(tmp_path, labels=["ai:engine-claude", stop_label])
	assert result.skipped
	assert WRONG_PHASE_LINE in result.out
	assert not result.label_posted
	assert not result.comments_read
	if stop_label in ("ai:needs-human", "ai:blocked"):
		# Both are also phase labels, so the issue is not phase-less.
		assert "gate=no_phase_restore" not in result.out
	elif stop_label in ("ai:split-to-project", "ai:orchestrator-tracking"):
		# An orchestrator project owns the plan: the hint must not tell the
		# maintainer to remove the label and approve directly.
		assert "gate=no_phase_restore reason=stop_label outcome=skip" in result.out
		assert f"{stop_label} {_ORCHESTRATOR_OWNED_HINT}{_ORCHESTRATOR_OWNED_TAILS[stop_label]}" in result.out
		for other_label, other_tail in _ORCHESTRATOR_OWNED_TAILS.items():
			if other_label != stop_label:
				assert other_tail not in result.out
		assert _RECOVERY_HINTS["stop_label"] not in result.out
		assert _RECOVERY_HINTS["default"] not in result.out
	else:
		assert "gate=no_phase_restore reason=stop_label outcome=skip" in result.out
		assert _RECOVERY_HINTS["stop_label"] in result.out
		assert _ORCHESTRATOR_OWNED_HINT not in result.out
		assert _RECOVERY_HINTS["default"] not in result.out


@pytest.mark.parametrize(
	("env_over", "reason"),
	[
		({"APPROVAL_COMMENT_AUTHOR_ASSOCIATION": "NONE"}, "untrusted_trigger"),
		({"APPROVAL_COMMENT_AUTHOR_ASSOCIATION": "CONTRIBUTOR"}, "untrusted_trigger"),
		({"APPROVAL_COMMENT_USER_TYPE": "Bot"}, "untrusted_trigger"),
		({"APPROVAL_COMMENT_AUTO_APPROVED": "true"}, "auto_approved"),
		({"APPROVAL_COMMENT_AUTO_APPROVED": ""}, "auto_approved"),
		({"IMPLEMENT_NO_PHASE_APPROVAL_RESTORE_ENABLED": "false"}, "disabled"),
	],
)
def test_untrusted_or_disabled_changes_nothing(tmp_path: Path, env_over: dict, reason: str) -> None:
	result = _run(tmp_path, env_over=env_over)
	_assert_no_phase_skip(result, reason)
	assert not result.comments_read
	assert "ai:awaiting-approval" not in result.meta_labels()


@pytest.mark.parametrize(
	"plan",
	[
		None,
		_plan_comment(created_at="2026-12-08T09:00:00Z"),
		_plan_comment(user={"login": "stranger", "type": "User"}, author_association="NONE"),
		_plan_comment(user={"login": "evil[bot]", "type": "Bot"}, author_association="NONE"),
		_plan_comment(body="Here is my Implementation Plan inline"),
	],
	ids=["missing", "after_approval", "untrusted_user", "untrusted_bot", "no_heading"],
)
def test_no_trusted_plan_skips(tmp_path: Path, plan: dict | None) -> None:
	comments = [_approval_comment()] if plan is None else [plan, _approval_comment()]
	result = _run(tmp_path, comments=comments)
	_assert_no_phase_skip(result, "no_plan")
	assert result.comments_read


def test_comments_read_failure_skips_and_keeps_cache(tmp_path: Path) -> None:
	result = _run(tmp_path, env_over={"MOCK_COMMENTS_FAIL": "1"})
	_assert_no_phase_skip(result, "comments_read_failed")
	assert result.meta_labels() == ["ai:engine-claude"]


def test_label_post_failure_skips_and_keeps_cache(tmp_path: Path) -> None:
	result = _run(tmp_path, env_over={"MOCK_LABEL_POST_FAIL": "1"})
	assert result.skipped
	assert "gate=no_phase_restore reason=label_restore_failed outcome=skip" in result.out
	assert result.label_posted
	assert result.meta_labels() == ["ai:engine-claude"]


def test_label_missing_from_post_response_skips(tmp_path: Path) -> None:
	result = _run(tmp_path, env_over={"MOCK_LABEL_POST_RESP": json.dumps([{"name": "ai:engine-claude"}])})
	assert result.skipped
	assert "gate=no_phase_restore reason=label_restore_failed outcome=skip" in result.out
	assert result.meta_labels() == ["ai:engine-claude"]


def test_stop_label_in_post_response_skips_and_keeps_cache(tmp_path: Path) -> None:
	# A stop label added after the issue read shows up only in the POST answer.
	resp = [{"name": n} for n in ("ai:engine-claude", "ai:claude-capacity-wait", "ai:awaiting-approval")]
	result = _run(tmp_path, env_over={"MOCK_LABEL_POST_RESP": json.dumps(resp)})
	assert result.skipped, result.out
	assert "gate=no_phase_restore reason=stop_label outcome=skip" in result.out
	assert _RECOVERY_HINTS["stop_label"] in result.out
	assert CONTINUE_LINE not in result.out
	assert result.label_posted
	# The label the POST just added is removed again, so the next /approved
	# cannot pass the ai:awaiting-approval check with the stop label still on.
	assert "-X DELETE repos/owner/repo/issues/10910/labels/ai%3Aawaiting-approval" in result.gh_log
	assert "could not remove the ai:awaiting-approval label" not in result.out
	assert result.meta_labels() == ["ai:engine-claude"]


def test_stop_label_in_post_response_warns_when_label_removal_fails(tmp_path: Path) -> None:
	resp = [{"name": n} for n in ("ai:engine-claude", "ai:needs-human", "ai:awaiting-approval")]
	result = _run(
		tmp_path,
		env_over={"MOCK_LABEL_POST_RESP": json.dumps(resp), "MOCK_LABEL_DELETE_FAIL": "1"},
	)
	assert result.skipped, result.out
	assert "-X DELETE repos/owner/repo/issues/10910/labels/ai%3Aawaiting-approval" in result.gh_log
	assert "could not remove the ai:awaiting-approval label" in result.out
	assert result.meta_labels() == ["ai:engine-claude"]


def test_split_to_project_in_post_response_gets_orchestrator_hint(tmp_path: Path) -> None:
	resp = [{"name": n} for n in ("ai:engine-claude", "ai:split-to-project", "ai:awaiting-approval")]
	result = _run(tmp_path, env_over={"MOCK_LABEL_POST_RESP": json.dumps(resp)})
	assert result.skipped, result.out
	assert "gate=no_phase_restore reason=stop_label outcome=skip" in result.out
	assert f"ai:split-to-project {_ORCHESTRATOR_OWNED_HINT}{_ORCHESTRATOR_OWNED_TAILS['ai:split-to-project']}" in result.out
	assert _RECOVERY_HINTS["stop_label"] not in result.out
	assert "-X DELETE repos/owner/repo/issues/10910/labels/ai%3Aawaiting-approval" in result.gh_log


def test_post_response_stop_label_undo_is_not_optional() -> None:
	# The rate-limit breaker skips --optional calls without any request, which
	# would leave ai:awaiting-approval next to the stop label.
	run = _step()["run"]
	assert '-X DELETE "repos/${{ github.repository }}/issues/${ISSUE_NUMBER}/labels/ai%3Aawaiting-approval"' in run
	assert "--optional -X DELETE" not in run


def test_other_phase_label_keeps_wrong_phase_skip(tmp_path: Path) -> None:
	result = _run(tmp_path, labels=["ai:done"])
	assert result.skipped
	assert WRONG_PHASE_LINE in result.out
	assert "gate=no_phase_restore" not in result.out
	assert not result.comments_read
	assert not result.label_posted


def test_awaiting_approval_issue_is_unchanged(tmp_path: Path) -> None:
	result = _run(tmp_path, labels=["ai:awaiting-approval"])
	assert not result.skipped
	assert "gate=no_phase_restore" not in result.out
	assert not result.comments_read
	assert not result.label_posted


def test_inline_phase_list_matches_label_helpers() -> None:
	helper = LABEL_HELPERS.read_text(encoding="utf-8")
	helper_match = re.search(r"^_AI_PHASE_LABELS='(\[.*\])'$", helper, re.MULTILINE)
	assert helper_match, "_AI_PHASE_LABELS not found in scripts/label_helpers.sh"
	run = _step()["run"]
	inline_match = re.search(r"IMPLEMENT_PRECHECK_PHASE_LABELS_JSON='(\[.*\])'", run)
	assert inline_match, "inline phase list missing from the precheck step"
	assert json.loads(inline_match.group(1)) == json.loads(helper_match.group(1))


def test_step_env_wires_trigger_fields_and_default_on_switch() -> None:
	env = _step()["env"]
	assert env["APPROVAL_COMMENT_CREATED_AT"] == "${{ github.event.comment.created_at }}"
	assert env["APPROVAL_COMMENT_USER_TYPE"] == "${{ github.event.comment.user.type }}"
	assert env["APPROVAL_COMMENT_AUTHOR_ASSOCIATION"] == "${{ github.event.comment.author_association }}"
	assert "[auto-approved-by-plan]" in env["APPROVAL_COMMENT_AUTO_APPROVED"]
	assert env["IMPLEMENT_NO_PHASE_APPROVAL_RESTORE_ENABLED"] == (
		"${{ vars.IMPLEMENT_NO_PHASE_APPROVAL_RESTORE_ENABLED || 'true' }}"
	)
	assert '"${IMPLEMENT_NO_PHASE_APPROVAL_RESTORE_ENABLED:-true}"' in _step()["run"]
