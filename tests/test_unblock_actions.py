#!/usr/bin/env python3
"""Self-hosted runtime fix-up routing in scripts/unblock_actions.py (#10973).

In the pipeline's own repository a fix-up for a stuck project (its tracking
issue or its final PR) that changes only runtime code must land on the
default branch the poller runs from, not the project's integration branch.
Every other fix-up keeps today's routing (#9938, #10383, #10877).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
ACTIONS = ROOT / "scripts" / "unblock_actions.py"
# A module name of its own, so tests/test_unblock_judge.py's
# sys.modules["unblock_actions"] entry is never replaced.
ASPEC = importlib.util.spec_from_file_location("unblock_actions_self_hosted_10973", ACTIONS)
actions = importlib.util.module_from_spec(ASPEC)
sys.modules["unblock_actions_self_hosted_10973"] = actions
ASPEC.loader.exec_module(actions)

SELF_REPO = "shubhodeep1/coding-workflows"
CONSUMER_REPO = "acme/app"
FP = "0123456789ab"
RUNTIME_ONLY = "Reset the dispatch counter in `scripts/orchestrate_poll_process.sh` and forward it from .github/workflows/orchestrate_poll.yml."
ROUTED_FACTS = {"pr_state": "open", "pr_default_branch": "main", "pr_head_protected": False}
TARGET_LINE = "UNBLOCK_FIXUP_TARGET item=7 fixup=unblock-7-r1 target=main reason=self_hosted_runtime"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
	for name in (
		"SUPPORT_DIR",
		"TARGET_DIR",
		"UNBLOCK_JUDGE_TARGET_REPO_GUARD_ENABLED",
		"UNBLOCK_FIXUP_HEAD_ROUTING_ENABLED",
		"UNBLOCK_DESCOPE_FOLLOWUP_ENABLED",
	):
		monkeypatch.delenv(name, raising=False)


def _ctx(kind: str = "project", stop: str = "project-failed", repo: str = SELF_REPO, **extra) -> dict:
	labels = ["ai:orchestrator-tracking"] if kind == "project" else [f"ai:{stop}"]
	raw = {"repo": repo, "kind": kind, "item": 7, "stop": stop, "labels": labels, "tracking": None, "has_plan": False, "linked_issue": None, "title": "T"}
	if kind == "pr":
		raw.update(pr_trusted=True, pr_author="alice", pr_head_repo=repo, pr_head_sha="a" * 40)
	raw.update(extra)
	return actions._context(raw)


def _verdict(name: str, instructions: str = RUNTIME_ONLY, **extra) -> dict:
	base = {"verdict": name, "reason": "because", "item": 7, "stop": "project-failed", "fingerprint": FP, "round": 1, "instructions": instructions}
	if name == "operator_step":
		base.update(placeholder="NIGHTLY_TOKEN_UNSET_OPERATOR_STEP", operator_instructions="set it")
	base.update(extra)
	return base


def _final_pr(repo: str = SELF_REPO, **extra) -> dict:
	facts = dict(ROUTED_FACTS, pr_head_ref="orchestrator/project-9", needs_human_digest=True)
	facts.update(extra)
	return _ctx("pr", "blocked", repo=repo, **facts)


@pytest.mark.parametrize("name", ["descope", "operator_step"])
def test_self_hosted_tracking_runtime_fixup_routes_to_main(name: str, capsys: pytest.CaptureFixture) -> None:
	ctx = _ctx()
	ops = actions.plan(_verdict(name), ctx)
	created = [op for op in ops if op["op"] == "create_issue"]
	assert len(created) == 1 and created[0] is ops[0]
	assert created[0]["wait_on"] == 7 and created[0]["labels"] == []
	assert created[0]["body"].startswith("<!-- ai:unblock-fixup:v1 item=7 round=1 -->")
	assert "Integration branch" not in created[0]["body"]
	# No project-wave request comment on the tracking issue.
	assert not [op for op in ops if op["op"] == "comment"]
	assert TARGET_LINE in capsys.readouterr().err


@pytest.mark.parametrize("name", ["descope", "operator_step"])
def test_self_hosted_final_pr_runtime_fixup_routes_to_main(name: str, capsys: pytest.CaptureFixture) -> None:
	ctx = _final_pr()
	verdict = _verdict(name)
	# The head rule itself is unchanged (#10383).
	assert actions.fixup_head_route(ctx, {}) == {"route": "refuse", "reason": "head_is_project_branch"}
	routed = actions.fixup_route_result(verdict, ctx, {})
	assert routed == {"route": "none", "reason": "self_hosted_runtime", "verdict": verdict}
	ops = actions.plan(verdict, ctx)
	assert not [op for op in ops if op["op"] == "needs_human"]
	created = [op for op in ops if op["op"] == "create_issue"]
	assert len(created) == 1 and created[0]["wait_on"] == 7
	assert "Integration branch" not in created[0]["body"]
	assert "orchestrator/project-9" not in created[0]["body"]
	assert TARGET_LINE in capsys.readouterr().err


def test_closed_final_pr_is_still_parked() -> None:
	ctx = _final_pr(pr_state="closed")
	verdict = _verdict("descope")
	assert actions.fixup_route_result(verdict, ctx, {})["verdict"]["verdict"] == "close"
	assert actions.plan(verdict, ctx) == [{"op": "needs_human", "issue": 7, "kind": "pr", "stop": "blocked", "reason": "fixup_head_unroutable"}]


@pytest.mark.parametrize(
	"instructions",
	[
		"Fix scripts/orchestrate_poll_process.sh and src/feature.py.",
		"Fix scripts/orchestrate_poll_process.sh and add tests/test_x.py.",
		"Narrow the fix to the failing step.",
		"Fix scripts/orchestrate_poll_process.sh and src/config.",
		" ".join(f"scripts/s{index}.sh" for index in range(actions.HARNESS_MAX_PATH_TOKENS + 1)),
		"Fix scripts/orchestrate_poll_process.sh and scripts/../src/feature.py.",
		"Fix scripts/orchestrate_poll_process.sh and /src/config.",
		"Fix scripts/orchestrate_poll_process.sh and add a regression under tests/",
	],
	ids=["feature_file", "test_file", "no_paths", "extensionless_slash", "truncated", "dotdot_traversal", "absolute_extensionless", "trailing_slash_dir"],
)
def test_self_hosted_mixed_paths_keep_project_wave(instructions: str, capsys: pytest.CaptureFixture) -> None:
	ctx = _ctx()
	verdict = _verdict("descope", instructions)
	assert actions._self_hosted_runtime_fixup(verdict, ctx) is False
	ops = actions.plan(verdict, ctx)
	assert ops[0]["op"] == "comment" and ops[0]["issue"] == 7
	assert ops[0]["body"].startswith("<!-- ai:unblock-fixup-request:v1 item=7 id=unblock-7-r1 -->")
	assert not [op for op in ops if op["op"] == "create_issue" and op.get("wait_on")]
	assert "UNBLOCK_FIXUP_TARGET" not in capsys.readouterr().err


def test_consumer_repo_runtime_fixup_keeps_project_wave(capsys: pytest.CaptureFixture) -> None:
	ctx = _ctx(repo=CONSUMER_REPO)
	ops = actions.plan(_verdict("descope"), ctx)
	assert ops[0]["op"] == "comment" and ops[0]["issue"] == 7
	assert ops[0]["body"].startswith("<!-- ai:unblock-fixup-request:v1 item=7 id=unblock-7-r1 -->")
	# The consumer final PR is still refused and parked (#10383).
	pr = _final_pr(repo=CONSUMER_REPO)
	verdict = _verdict("descope")
	routed = actions.fixup_route_result(verdict, pr, {})
	assert routed["route"] == "refuse" and routed["reason"] == "head_is_project_branch"
	assert routed["verdict"]["verdict"] == "close" and routed["verdict"]["terminal_reason"] == "fixup_head_unroutable"
	assert actions.plan(verdict, pr) == [{"op": "needs_human", "issue": 7, "kind": "pr", "stop": "blocked", "reason": "fixup_head_unroutable"}]
	assert "UNBLOCK_FIXUP_TARGET" not in capsys.readouterr().err


@pytest.mark.parametrize(
	("kind", "extra"),
	[
		("issue", {"labels": ["ai:blocked", "ai:check-triage"]}),
		("issue", {"labels": ["ai:blocked", "ai:check-triage"], "tracking": 9}),
		("issue", {"labels": ["ai:blocked"], "tracking": 9}),
		("pr", {"labels": ["ai:blocked"], "tracking": 9, "pr_head_ref": "ai/issue-12", **ROUTED_FACTS}),
		("pr", {"labels": ["ai:blocked"], "pr_head_ref": "ai/issue-12", **ROUTED_FACTS}),
	],
	ids=["check_triage_standalone", "check_triage_managed", "child_issue", "child_pr", "standalone_pr"],
)
def test_check_triage_issue_fixup_keeps_routing(kind: str, extra: dict, capsys: pytest.CaptureFixture) -> None:
	verdict = _verdict("descope", stop="blocked")
	self_ctx = _ctx(kind, "blocked", repo=SELF_REPO, **extra)
	consumer_ctx = _ctx(kind, "blocked", repo=CONSUMER_REPO, **extra)
	assert actions._self_hosted_runtime_fixup(verdict, self_ctx) is False
	self_ops = actions.plan(verdict, self_ctx)
	consumer_ops = actions.plan(verdict, consumer_ctx)

	def _normalized(ops: list[dict]) -> list[dict]:
		# A PR's provenance line names the repository; nothing else may differ.
		return [{key: (value.replace(SELF_REPO, CONSUMER_REPO) if isinstance(value, str) else value) for key, value in op.items()} for op in ops]

	assert _normalized(self_ops) == _normalized(consumer_ops)
	assert "UNBLOCK_FIXUP_TARGET" not in capsys.readouterr().err


def test_security_issue_gets_no_self_hosted_route() -> None:
	ctx = _ctx("issue", "blocked", labels=["ai:blocked", "ai:security"], tracking=9)
	assert actions._self_hosted_runtime_fixup(_verdict("descope"), ctx) is False


@pytest.mark.parametrize("name", ["retry_budget", "reissue", "accept_with_followup", "close"])
def test_other_verdicts_get_no_self_hosted_route(name: str) -> None:
	assert actions._self_hosted_runtime_fixup(_verdict(name), _ctx()) is False


@pytest.mark.parametrize(
	"instructions",
	[
		RUNTIME_ONLY + " Reset it when `/judge_resume --reset-recovery` is posted.",
		RUNTIME_ONLY + " See shubhodeep1/coding-workflows#10453.",
		"Reset the counter in scripts/orchestrate_poll_process.sh when `/judge_resume --reset-recovery` is posted (shubhodeep1/coding-workflows#10453).",
		RUNTIME_ONLY + " Then post **/judge_resume** --reset-recovery.",
		RUNTIME_ONLY + " See **shubhodeep1/coding-workflows#10453**.",
		RUNTIME_ONLY + " Then post /revalidate.",
	],
	ids=["slash_command", "same_repo_reference", "both", "bold_command", "bold_same_repo_reference", "revalidate_command"],
)
def test_slash_command_and_same_repo_reference_keep_main_route(instructions: str, capsys: pytest.CaptureFixture) -> None:
	verdict = _verdict("descope", instructions)
	assert actions._self_hosted_runtime_fixup(verdict, _ctx()) is True
	ops = actions.plan(verdict, _ctx())
	assert ops[0]["op"] == "create_issue" and ops[0]["wait_on"] == 7
	assert TARGET_LINE in capsys.readouterr().err


@pytest.mark.parametrize(
	"instructions",
	[
		RUNTIME_ONLY + " Also see acme/app#3.",
		RUNTIME_ONLY + " Also touch /src/config/x.",
		RUNTIME_ONLY + " Also touch /src too.",
		RUNTIME_ONLY + " Also touch **/src** too.",
	],
	ids=["other_repo_reference", "multi_segment_absolute", "single_segment_absolute", "bold_single_segment_absolute"],
)
def test_other_slash_tokens_still_keep_project_wave(instructions: str) -> None:
	assert actions._self_hosted_runtime_fixup(_verdict("descope", instructions), _ctx()) is False


def test_prompts_path_counts_as_runtime() -> None:
	verdict = _verdict("descope", "Tighten prompts/mode-plan.txt and scripts/a.py")
	assert actions._self_hosted_runtime_fixup(verdict, _ctx()) is True


# Issue #11203: a project failed on the integration lifetime cap whose final PR
# still conflicts gets an operator step without any placeholder; the judge's
# pr_mergeable hold, not a repository variable, ends the wait.
CAP_FILES = ["src/app.py", "scripts/stage_support_for_phase.sh", ".github/workflows/validation-refresh.yml"]


def test_integration_cap_step_ops_have_no_placeholder() -> None:
	ops = actions.integration_cap_step_ops(_ctx(repo=CONSUMER_REPO), 60, "orchestrator/project-7", "main", CAP_FILES)
	assert [op["op"] for op in ops] == ["operator_step", "telegram"]
	step_op, warning = ops
	assert step_op["key"] == "unblock-7" and step_op["source"] == "Unblock judge, #7"
	assert len(step_op["steps"]) == 1
	step = step_op["steps"][0]
	assert "dormant_until" not in step
	assert step["title"] == "Merge `main` into `orchestrator/project-7` for #7"
	for name in CAP_FILES:
		assert name in step["instructions"]
	assert "git fetch origin && git checkout orchestrator/project-7 && git merge origin/main" in step["instructions"]
	assert "git push origin orchestrator/project-7" in step["instructions"]
	assert "`/judge_resume --reset-recovery`) once pull request #60 is mergeable." in step["instructions"]
	assert "_UNSET_OPERATOR_STEP" not in json.dumps(ops)
	assert warning["level"] == "WARNING"
	assert warning["text"] == "Integration merge needed for #7: final PR #60 conflicts with main (3 file(s)); held until it is mergeable"


def test_integration_cap_step_sanitises_and_caps_files() -> None:
	unsafe = ["@org/team", "pkg/@scope/x.js", "`x`", "x\n/approved", "-rf", "a/../b", "./a", "a//b", "", 5, "src/app.py", "src/app.py"]
	many = [f"pkg/f{index}.py" for index in range(25)]
	ops = actions.integration_cap_step_ops(_ctx(repo=CONSUMER_REPO), 60, "orchestrator/project-7", "main", unsafe + many)
	text = ops[0]["steps"][0]["instructions"]
	for bad in ("@org", "@scope", "`x`", "/approved", "-rf", "a/../b", "./a", "a//b"):
		assert bad not in text, bad
	assert text.count("src/app.py") == 1
	# 26 safe names: 20 shown, 6 more.
	assert "and 6 more" in text and "pkg/f18.py" in text and "pkg/f19.py" not in text
	assert "(26 file(s))" in ops[1]["text"]
	assert actions.integration_cap_files(unsafe) == ["src/app.py"]
	assert actions.integration_cap_files("not a list") == []
	empty = actions.integration_cap_step_ops(_ctx(repo=CONSUMER_REPO), 60, "orchestrator/project-7", "main", [])
	assert "the conflicting files could not be listed" in empty[0]["steps"][0]["instructions"]


@pytest.mark.parametrize(
	("kwargs", "message"),
	[
		({"pr": 0}, "--pr"),
		({"integration_branch": "-x"}, "--integration-branch"),
		({"integration_branch": "a..b"}, "--integration-branch"),
		({"default_branch": "main lock"}, "--default-branch"),
	],
)
def test_integration_cap_step_refuses_bad_input(kwargs: dict, message: str) -> None:
	args = {"pr": 60, "integration_branch": "orchestrator/project-7", "default_branch": "main"}
	args.update(kwargs)
	with pytest.raises(actions.UsageError, match=message):
		actions.integration_cap_step_ops(_ctx(repo=CONSUMER_REPO), args["pr"], args["integration_branch"], args["default_branch"], [])
	with pytest.raises(actions.UsageError, match="only for a project"):
		actions.integration_cap_step_ops(_ctx("issue", "blocked", repo=CONSUMER_REPO), 60, "orchestrator/project-7", "main", [])


def test_pr_mergeable_hold_description() -> None:
	assert actions.hold_description("pr_mergeable", "60") == "pull request #60 mergeable into its base branch"


def test_integration_cap_step_cli(tmp_path: Path) -> None:
	raw = {"repo": CONSUMER_REPO, "kind": "project", "item": 7, "stop": "project-failed", "labels": ["ai:orchestrator-tracking"],
		"tracking": None, "has_plan": False, "linked_issue": None, "title": "T"}
	context = tmp_path / "context.json"
	context.write_text(json.dumps(raw), encoding="utf-8")
	files = tmp_path / "files.json"
	files.write_text(json.dumps(CAP_FILES), encoding="utf-8")
	base = ["integration-cap-step", "--context-file", str(context), "--pr", "60", "--integration-branch", "orchestrator/project-7", "--default-branch", "main"]
	ops = actions.run(base + ["--files-file", str(files)])["ops"]
	assert ops == actions.integration_cap_step_ops(actions._context(raw), 60, "orchestrator/project-7", "main", CAP_FILES)
	# A missing or unreadable files file is "could not be listed", never a failure.
	ops = actions.run(base + ["--files-file", str(tmp_path / "missing.json")])["ops"]
	assert "could not be listed" in ops[0]["steps"][0]["instructions"]
	# The hold follow-up for a project posts the existing resume command.
	followup = actions.run(["hold-followup", "--context-file", str(context), "--kind", "pr_mergeable", "--ref", "60"])["ops"]
	assert followup == [{"op": "comment", "issue": 7, "body": "/judge_resume --reset-recovery"}]
