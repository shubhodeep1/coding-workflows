#!/usr/bin/env python3
"""Activation verification (plan Phase 8c, port P4) and the ai:operator-step writer."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
VERIFY = ROOT / "scripts" / "activation_verify.sh"
WRITER = ROOT / "scripts" / "operator_step_issue.py"
STATUS = ROOT / ".github" / "workflows" / "issue_pr_status.yml"
POLL = ROOT / ".github" / "workflows" / "orchestrate_poll.yml"
POLLER = ROOT / "scripts" / "orchestrate_poll_process.sh"

SPEC = importlib.util.spec_from_file_location("operator_step_issue", WRITER)
writer = importlib.util.module_from_spec(SPEC)
sys.modules["operator_step_issue"] = writer
SPEC.loader.exec_module(writer)

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
state_path = os.environ["FAKE_GH_STATE"]
state = json.load(open(state_path))
args = sys.argv[1:]
state["calls"].append(args)
def done(out=""):
	json.dump(state, open(state_path, "w"))
	if out:
		print(out)
	sys.exit(0)
endpoint = next((a for a in args[1:] if a.startswith(("repos/", "search/"))), "")
fields = {}
for i, a in enumerate(args):
	if a == "-f":
		k, _, v = args[i + 1].partition("=")
		fields.setdefault(k, v)
if args[:2] == ["api", "graphql"]:
	# The named-open-issue read (issue #11800): answers `i<N>: issueOrPullRequest`
	# aliases from state["named_issues"]; a missing number is a partial error
	# (data plus `errors`, exit 1), as GitHub answers it.
	import re
	if os.environ.get("FAKE_GH_FAIL_GRAPHQL") == "1":
		json.dump(state, open(state_path, "w"))
		sys.exit(1)
	if os.environ.get("FAKE_GH_GRAPHQL_RAW") is not None:
		done(os.environ["FAKE_GH_GRAPHQL_RAW"])
	repository, errors = {}, []
	for number in re.findall(r"i([0-9]+): issueOrPullRequest", fields.get("query", "")):
		node = state.get("named_issues", {}).get(number)
		repository["i" + number] = node
		if node is None:
			errors.append({"type": "NOT_FOUND", "path": ["repository", "i" + number]})
	response = {"data": {"repository": repository}}
	if errors:
		response["errors"] = errors
	json.dump(state, open(state_path, "w"))
	print(json.dumps(response))
	sys.exit(1 if errors else 0)
if args[:3] == ["label", "create", "ai:operator-step"]:
	error = os.environ.get("FAKE_GH_LABEL_CREATE_ERROR", "")
	if not error and state.get("operator_label_exists"):
		error = "label already exists"
	if error:
		if "label already exists" in error or "already_exists" in error:
			state["operator_label_exists"] = True  # Concurrent creator won the race.
		json.dump(state, open(state_path, "w"))
		print(error, file=sys.stderr)
		sys.exit(1)
	state["operator_label_exists"] = True
	done()
if args[:2] == ["api", "rate_limit"] and os.environ.get("FAKE_GH_RATE_LIMIT_RESET_IN") is not None:
	# The core bucket read (issue #12271): "<reset epoch> <remaining>" (--jq ignored).
	if os.environ.get("FAKE_GH_FAIL_RATE_LIMIT") == "1":
		json.dump(state, open(state_path, "w"))
		sys.exit(1)
	import time
	done(f"{int(time.time()) + int(os.environ['FAKE_GH_RATE_LIMIT_RESET_IN'])} {os.environ.get('FAKE_GH_RATE_LIMIT_REMAINING', '0')}")
method = args[args.index("-X") + 1] if "-X" in args else ("POST" if "-f" in args else "GET")
if "user" in args:
	done("pipeline-bot")
if endpoint.endswith("/labels/ai%3Aoperator-step"):
	if state.get("label_missing"):
		json.dump(state, open(state_path, "w"))
		print("HTTP 404: Not Found", file=sys.stderr)
		sys.exit(1)
	done(json.dumps({"name": "ai:operator-step"}))
if endpoint == "repos/o/r/labels" and fields.get("name") == "ai:operator-step":
	state["label_missing"] = False
	done(json.dumps({"name": "ai:operator-step"}))
if "issues?labels=ai:operator-step" in endpoint:
	if os.environ.get("FAKE_GH_FAIL_OPERATOR_RECHECK") == "1" and any(str(comment.get("body", "")).startswith("<!-- ai:operator-step:entry") for comment in state["comments"]):
		# The open-tracker re-listing after the entry post fails.
		json.dump(state, open(state_path, "w"))
		sys.exit(1)
	if state.get("stale_operator_lists", 0) and state.get("created"):
		state["stale_operator_lists"] -= 1
		done("[]")
	if os.environ.get("FAKE_GH_CRLF_LIST") == "1":
		done(json.dumps([{**listed_issue, "body": listed_issue["body"].replace("\n", "\r\n")} for listed_issue in state.get("operator_issues", [])]))
	done(json.dumps(state.get("operator_issues", [])))
if endpoint.endswith("/comments?per_page=100") and method == "GET":
	if os.environ.get("FAKE_GH_FAIL_COMMENT_LIST") == "1":
		json.dump(state, open(state_path, "w"))
		sys.exit(1)
	comment_endpoint = endpoint.split("?", 1)[0]
	extra_comments = [comment for comment in json.loads(os.environ.get("FAKE_GH_EXTRA_COMMENTS", "[]")) if comment.get("endpoint") == comment_endpoint]
	done(json.dumps([[comment for comment in state["comments"] if comment["endpoint"] == comment_endpoint] + extra_comments]))
if endpoint.endswith("/files?per_page=100"):
	if os.environ.get("FAKE_GH_FAIL_FILES") == "1":
		sys.exit(1)
	done(json.dumps([[{"filename": name} for name in json.loads(os.environ.get("FAKE_GH_FILES", '["README.md"]'))]]))
if endpoint.startswith("repos/o/r/pulls?state=open"):
	if os.environ.get("FAKE_GH_FAIL_OPEN_PRS") == "1":
		sys.exit(1)
	if os.environ.get("FAKE_GH_OPEN_PRS_RAW") is not None:
		done(os.environ["FAKE_GH_OPEN_PRS_RAW"])
	done(json.dumps(state.get("open_prs", [])))
if endpoint.startswith("search/issues?") and "is%3Aopen" in endpoint:
	# The open activation-fix listing for gap dedup (issue #10640).
	if os.environ.get("FAKE_GH_FAIL_OPEN_FIX_SEARCH") == "1":
		json.dump(state, open(state_path, "w"))
		sys.exit(1)
	done(json.dumps(state.get("open_fix_search", {"total_count": 0, "items": []})))
if endpoint.startswith("search/issues?"):
	if os.environ.get("FAKE_GH_FAIL_SEARCH") == "1":
		sys.exit(1)
	done(json.dumps(state.get("fix_search", {"total_count": 0, "items": []})))
if "-X" in args and "PATCH" in args:
	issue_number = int(endpoint.rsplit("/", 1)[-1])
	if fields.get("state") == "closed":
		state["closed"].append(issue_number)
		state["operator_issues"] = [issue for issue in state["operator_issues"] if issue["number"] != issue_number]
	else:
		state["patched"] = {"endpoint": endpoint, "body": fields.get("body", "")}
		for issue in state["operator_issues"]:
			if issue["number"] == issue_number:
				issue["body"] = fields.get("body", "")
	done("{}")
if endpoint.endswith("/comments") and method == "POST":
	if os.environ.get("FAKE_GH_FAIL_VERDICT_POSTS") == "1" and fields.get("body", "").startswith("## Activation:"):
		# Only the verdict comment POST fails (never the operator-step entry).
		json.dump(state, open(state_path, "w"))
		sys.exit(1)
	if fields.get("body", "").startswith("<!-- ai:operator-step:entry") and state.get("operator_entry_post_failures", 0) < int(os.environ.get("FAKE_GH_FAIL_OPERATOR_ENTRY_POSTS", "0") or 0):
		# The first N ai:operator-step entry POSTs fail (issue #11312).
		state["operator_entry_post_failures"] = state.get("operator_entry_post_failures", 0) + 1
		json.dump(state, open(state_path, "w"))
		sys.exit(1)
	if state.get("comment_post_failures", 0) < int(os.environ.get("FAKE_GH_FAIL_COMMENT_POSTS", "0") or 0):
		state["comment_post_failures"] = state.get("comment_post_failures", 0) + 1
		json.dump(state, open(state_path, "w"))
		sys.exit(1)
	if os.environ.get("FAKE_GH_COMMENT_POST_LANDS_THEN_FAILS") == "1" and not state.get("comment_post_landed"):
		state["comment_post_landed"] = True
		state["comments"].append({"id": state.get("next_comment_id", 100), "endpoint": endpoint, "body": fields.get("body", ""), "user": {"login": "pipeline-bot"}, "author_association": "OWNER"})
		state["next_comment_id"] = state.get("next_comment_id", 100) + 1
		json.dump(state, open(state_path, "w"))
		sys.exit(1)
if endpoint.endswith("/comments"):
	comment = {"id": state.get("next_comment_id", 100), "endpoint": endpoint, "body": fields.get("body", ""), "user": {"login": "pipeline-bot"}}
	state["next_comment_id"] = comment["id"] + 1
	state["comments"].append(comment)
	done(json.dumps(comment))
if endpoint == "repos/o/r/issues" and "title" in fields:
	if os.environ.get("FAKE_GH_FAIL_CREATE") == "1":
		json.dump(state, open(state_path, "w"))  # Record the failed attempt.
		sys.exit(1)
	if os.environ.get("FAKE_GH_FIX_CREATE_LANDS_THEN_FAILS") == "1" and fields.get("title", "").startswith("Activation gaps after"):
		state["created"].append(fields)
		fix_search = state.setdefault("fix_search", {"total_count": 0, "items": []})
		fix_search["items"].append({"body": fields.get("body", ""), "author_association": "OWNER"})
		fix_search["total_count"] += 1
		json.dump(state, open(state_path, "w"))
		sys.exit(1)
	if fields.get("labels[]") == "ai:operator-step" and not state.get("operator_label_exists"):
		json.dump(state, open(state_path, "w"))
		print("label does not exist", file=sys.stderr)
		sys.exit(1)
	state["created"].append(fields)
	created = {"number": 900 + len(state["created"]), "html_url": "u"}
	if fields.get("title") == "Operator steps waiting":
		state["operator_issues"].append({**created, "body": fields.get("body", ""), "author_association": "OWNER", "user": {"login": "o"}})
	done(json.dumps(created))
if endpoint.startswith("repos/o/r/issues/"):
	issue_number = int(endpoint.rsplit("/", 1)[-1])
	for issue in state["operator_issues"]:
		if issue["number"] == issue_number:
			done(json.dumps(issue))
	done(json.dumps(state.get("linked", {})))
done("")
'''


def _setup(tmp_path: Path, **state) -> tuple[dict, Path]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text(FAKE_GH, encoding="utf-8")
	gh.chmod(0o755)
	state_file = tmp_path / "state.json"
	base = {"calls": [], "comments": [], "created": [], "closed": [], "operator_issues": [], "linked": {}, "next_comment_id": 100}
	base.update(state)
	state_file.write_text(json.dumps(base), encoding="utf-8")
	env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_GH_STATE=str(state_file), PYTHONDONTWRITEBYTECODE="1")
	for name in ("ACTIVATION_VERIFY_ENABLED", "ACTIVATION_GAP_DEDUP_ENABLED", "ACTIVATION_CROSS_REPO_ENABLED", "TG_BOT_SECRET",
			"GITHUB_RUN_ATTEMPT", "MOCK_ACTIVATION_VERIFY_RETRY_JSON"):
		env.pop(name, None)
	env["GH_RETRY_MAX_ATTEMPTS"] = "1"
	return env, state_file


def _verify(tmp_path: Path, verdict: dict | str, linked: dict | None = None, env_extra: dict | None = None, mode: str = "pr", fix_search: dict | None = None, open_prs: list | None = None, open_fix_search: dict | None = None, seed_state: dict | None = None, named_issues: dict | None = None):
	target = tmp_path / "target"
	target.mkdir(exist_ok=True)
	env, state_file = _setup(tmp_path, linked=linked or {"number": 7, "title": "t", "body": "spec", "author_association": "OWNER"},
		fix_search=fix_search or {"total_count": 0, "items": []}, open_prs=open_prs or [],
		named_issues={str(number): node for number, node in (named_issues or {}).items()},
		open_fix_search=open_fix_search or {"total_count": 0, "items": []}, **(seed_state or {}))
	env.update(
		REPOSITORY="o/r",
		PR_NUMBER="42",
		MERGE_SHA="",
		PR_TITLE="Add nightly report",
		PR_BODY="body",
		LINKED_ISSUE="7",
		TARGET_DIR=str(target),
		SUPPORT_DIR=str(ROOT),
		RUNTIME_DIR=str(tmp_path / "rt"),
		MOCK_ACTIVATION_VERIFY_JSON=verdict if isinstance(verdict, str) else json.dumps(verdict),
	)
	env.update(env_extra or {})
	result = subprocess.run(["bash", str(VERIFY), mode], capture_output=True, text=True, env=env, check=False)
	return result, json.loads(state_file.read_text(encoding="utf-8"))


DORMANT = {
	"verdict": "DORMANT",
	"trigger": "cron '0 6 * * *' from the default branch",
	"summary": "The report job is wired but its flag defaults off.",
	"gaps": [
		{"kind": "code", "title": "README lacks the new variable", "evidence": "README.md:12", "fix": "Add the NIGHTLY_REPORT_ENABLED row"},
		{"kind": "operator", "title": "Set NIGHTLY_REPORT_ENABLED", "evidence": "nightly.yml:9", "fix": "gh variable set NIGHTLY_REPORT_ENABLED --body true", "dormant_until": "NIGHTLY_REPORT_ENABLED"},
	],
}


def test_dormant_verdict_posts_marker_opens_fix_issue_and_records_operator_step(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, DORMANT)
	assert result.returncode == 0
	assert state["operator_label_exists"] is True
	label_call = next(i for i, call in enumerate(state["calls"]) if call[:3] == ["label", "create", "ai:operator-step"])
	issue_call = next(i for i, call in enumerate(state["calls"]) if call[:2] == ["api", "repos/o/r/issues"] and "-f" in call and "title=Operator steps waiting" in call)
	assert label_call < issue_call
	assert "ACTIVATION_VERIFY mode=pr item=42 verdict=DORMANT code_gaps=1 operator_gaps=1 outcome=posted" in result.stdout
	verdict_comment = state["comments"][-1]
	assert verdict_comment["endpoint"] == "repos/o/r/issues/7/comments"
	assert verdict_comment["body"].endswith("<!-- ai:activation:v1 verdict=DORMANT source=pr-42 -->")
	fix_issue = state["created"][0]
	assert fix_issue["title"] == "Activation gaps after PR #42"
	assert fix_issue["body"].startswith("<!-- ai:activation-fix:v1 source=pr-42 -->")
	operator_issue = state["created"][1]
	assert operator_issue["labels[]"] == "ai:operator-step"
	operator_entry = next(comment for comment in state["comments"] if comment["body"].startswith("<!-- ai:operator-step:entry key=pr-42 -->"))
	assert "Stays off until then: `NIGHTLY_REPORT_ENABLED`." in operator_entry["body"]


def test_live_verdict_only_posts_the_marker(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, {"verdict": "LIVE", "trigger": "push", "summary": "Runs on push.", "gaps": []})
	assert state["created"] == []
	assert state["comments"][-1]["body"].endswith("<!-- ai:activation:v1 verdict=LIVE source=pr-42 -->")


def test_operator_tracker_creates_missing_label(tmp_path: Path) -> None:
	# Core-profile consumers have no label-sync workflow.
	env, state_file = _setup(tmp_path, label_missing=True)
	steps = tmp_path / "steps.json"
	steps.write_text(json.dumps([{"title": "Set flag", "instructions": "Enable after deployment"}]), encoding="utf-8")
	result = subprocess.run(
		[sys.executable, str(WRITER), "upsert", "--repo", "o/r", "--key", "pr-1", "--source", "PR #1", "--steps-file", str(steps)],
		capture_output=True, text=True, env=env, check=False,
	)
	assert result.returncode == 0, result.stdout
	state = json.loads(state_file.read_text(encoding="utf-8"))
	assert any(call[:3] == ["label", "create", "ai:operator-step"] for call in state["calls"])
	assert state["created"][0]["labels[]"] == "ai:operator-step"


# --- issue #11312: merges that end without a verdict, and fix merges ---

FIX_LINKED = {"number": 7, "title": "t", "body": "<!-- ai:activation-fix:v1 source=pr-41 -->\r\nfix", "author_association": "OWNER"}
NO_VERDICT_ENTRY = "<!-- ai:operator-step:entry key=activation-unverified-pr-42 -->"
FIX_MERGE_NOTE = "No activation-fix issue is opened for gaps found in the merge of an activation fix; the code gaps above are recorded only here."


def _tg_support(tmp_path: Path) -> tuple[dict, Path]:
	# A SUPPORT_DIR whose tg_helpers.sh only records each send.
	support = tmp_path / "tg-support"
	(support / "scripts").mkdir(parents=True, exist_ok=True)
	for entry in (ROOT / "scripts").iterdir():
		if entry.name in ("tg_helpers.sh", "__pycache__"):
			continue
		link = support / "scripts" / entry.name
		if not link.exists():
			link.symlink_to(entry)
	if not (support / "prompts").exists():
		(support / "prompts").symlink_to(ROOT / "prompts")
	tg_log = tmp_path / "tg-sends.log"
	(support / "scripts" / "tg_helpers.sh").write_text(
		'tg_send_msg() { printf "%s|%s\\n" "$2" "$1" >> "${NO_VERDICT_TG_LOG}"; }\n', encoding="utf-8"
	)
	return {"SUPPORT_DIR": str(support), "NO_VERDICT_TG_LOG": str(tg_log), "ACTIVATION_OPERATOR_RETRY_DELAY_SECS": "0"}, tg_log


def _tg_sends(tg_log: Path) -> list:
	return [line for line in (tg_log.read_text(encoding="utf-8").splitlines() if tg_log.exists() else []) if line]


def _no_verdict_entries(state: dict, key: str = "pr-42") -> list:
	prefix = f"<!-- ai:operator-step:entry key=activation-unverified-{key} -->"
	return [comment for comment in state["comments"] if comment["body"].startswith(prefix)]


def _activation_verdicts(state: dict) -> list:
	return [comment for comment in state["comments"] if comment["body"].startswith("## Activation:")]


def test_fix_merge_records_operator_gaps_without_a_fix_issue(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, DORMANT, linked=FIX_LINKED)
	assert result.returncode == 0
	assert "ACTIVATION_VERIFY mode=pr item=42 outcome=fix_merge_operator_only reason=activation_fix_merge" in result.stdout
	assert "outcome=skip reason=activation_fix_merge" not in result.stdout
	assert any(comment["body"].startswith("<!-- ai:operator-step:entry key=pr-42 -->") for comment in state["comments"])
	assert not any(str(created.get("title", "")).startswith("Activation gaps after") for created in state["created"])
	assert not any(arg.startswith("search/issues") for call in state["calls"] for arg in call)
	verdict = _activation_verdicts(state)[-1]
	assert verdict["endpoint"] == "repos/o/r/issues/7/comments"
	assert verdict["body"].endswith("<!-- ai:activation:v1 verdict=DORMANT source=pr-42 -->")
	assert not _no_verdict_entries(state)


def test_fix_merge_code_gaps_are_listed_in_the_verdict_only(tmp_path: Path) -> None:
	env_extra, tg_log = _tg_support(tmp_path)
	verdict = dict(DORMANT, gaps=[DORMANT["gaps"][0]])
	result, state = _verify(tmp_path, verdict, linked=FIX_LINKED, env_extra=env_extra)
	assert result.returncode == 0
	assert "ACTIVATION_VERIFY mode=pr item=42 op=fix_merge_code_gaps count=1 outcome=left_in_comment" in result.stdout
	# Issue #12564: the gaps get a tracked fix-gaps entry (which may create the
	# operator-step tracker), but never an activation-fix issue.
	assert not any(str(created.get("title", "")).startswith("Activation gaps after") for created in state["created"])
	assert not any(arg.startswith("search/issues") for call in state["calls"] for arg in call)
	body = _activation_verdicts(state)[-1]["body"]
	assert "- [code] README lacks the new variable" in body
	assert FIX_MERGE_NOTE in body
	assert body.endswith("<!-- ai:activation:v1 verdict=DORMANT source=pr-42 -->")
	assert "verdict=DORMANT code_gaps=1 operator_gaps=0 outcome=posted" in result.stdout
	# Nothing implements these gaps, so the one message is a WARNING.
	sends = _tg_sends(tg_log)
	assert len(sends) == 1 and sends[0].startswith("WARNING|Activation DORMANT: o/r PR #42")


# --- issue #12564: a fix merge's code gaps get a tracked fix-gaps entry ---

FIX_GAPS_ENTRY_PREFIX = "<!-- ai:operator-step:entry key=fix-gaps-"


def _fix_gaps_entries(state: dict) -> list:
	return [comment for comment in state["comments"] if comment["body"].startswith(FIX_GAPS_ENTRY_PREFIX)]


def test_fix_merge_dormant_code_gaps_record_fix_gaps_entry(tmp_path: Path) -> None:
	env_extra, tg_log = _tg_support(tmp_path)
	verdict = dict(DORMANT, gaps=[DORMANT["gaps"][0]])
	result, state = _verify(tmp_path, verdict, linked=FIX_LINKED, env_extra=env_extra)
	assert result.returncode == 0
	assert "ACTIVATION_VERIFY mode=pr item=42 op=fix_merge_code_gaps count=1 outcome=left_in_comment" in result.stdout
	assert "ACTIVATION_VERIFY mode=pr item=42 op=fix_merge_code_gaps key=fix-gaps-pr-42 count=1 outcome=entry_recorded" in result.stdout
	verdict_comment = _activation_verdicts(state)[-1]
	assert verdict_comment["body"].endswith("<!-- ai:activation:v1 verdict=DORMANT source=pr-42 -->")
	entries = _fix_gaps_entries(state)
	assert len(entries) == 1
	entry = entries[0]["body"]
	assert entry.startswith("<!-- ai:operator-step:entry key=fix-gaps-pr-42 -->")
	assert "Decide on the code gaps left after activation-fix merge PR #42: open a fix issue, or accept them" in entry
	assert "README lacks the new variable" in entry
	assert f"https://github.com/o/r/issues/7#issuecomment-{verdict_comment['id']}" in entry
	# No source SHA, so the promote cycle never ticks it.
	assert "ai:operator-step:source-sha=" not in entry
	# The no-loop rule stays: no activation-fix issue, no fix-issue search.
	assert not any(str(created.get("title", "")).startswith("Activation gaps after") for created in state["created"])
	assert not any(arg.startswith("search/issues") for call in state["calls"] for arg in call)
	sends = _tg_sends(tg_log)
	assert len(sends) == 1 and sends[0].startswith("WARNING|Activation DORMANT: o/r PR #42")


def test_fix_merge_many_long_code_gaps_keep_verdict_link_in_entry(tmp_path: Path) -> None:
	# The writer cuts instructions at 2,000 characters; 20 titles of 200
	# characters must not push the verdict link or the tick sentence out.
	gaps = [{"kind": "code", "title": f"Gap {index:02d} " + "x" * 192, "evidence": "a.py:1", "fix": "f"} for index in range(20)]
	result, state = _verify(tmp_path, dict(DORMANT, gaps=gaps), linked=FIX_LINKED)
	assert result.returncode == 0
	assert "op=fix_merge_code_gaps key=fix-gaps-pr-42 count=20 outcome=entry_recorded" in result.stdout
	verdict_comment = _activation_verdicts(state)[-1]
	entries = _fix_gaps_entries(state)
	assert len(entries) == 1
	entry = entries[0]["body"]
	assert f"https://github.com/o/r/issues/7#issuecomment-{verdict_comment['id']}" in entry
	assert "then tick this step." in entry
	assert "Gap 00 " in entry
	assert "(list shortened; the verdict above lists every gap)" in entry


@pytest.mark.parametrize("verdict", [
	{"verdict": "LIVE", "trigger": "push", "summary": "Runs on push.", "gaps": []},
	dict(DORMANT, gaps=[DORMANT["gaps"][1]]),
], ids=["live", "operator_only"])
def test_fix_merge_without_code_gaps_writes_no_fix_gaps_entry(tmp_path: Path, verdict: dict) -> None:
	result, state = _verify(tmp_path, verdict, linked=FIX_LINKED)
	assert result.returncode == 0
	assert not _fix_gaps_entries(state)
	assert "op=fix_merge_code_gaps" not in result.stdout
	if verdict["verdict"] == "DORMANT":
		assert any(comment["body"].startswith("<!-- ai:operator-step:entry key=pr-42 -->") for comment in state["comments"])


def test_non_fix_merge_dormant_writes_no_fix_gaps_entry(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, DORMANT)
	assert result.returncode == 0
	assert any(str(created.get("title", "")).startswith("Activation gaps after") for created in state["created"])
	assert not _fix_gaps_entries(state)
	assert "op=fix_merge_code_gaps" not in result.stdout


def test_fix_merge_fix_gaps_entry_failure_still_posts_verdict(tmp_path: Path) -> None:
	env_extra, tg_log = _tg_support(tmp_path)
	env_extra["FAKE_GH_FAIL_OPERATOR_ENTRY_POSTS"] = "10"
	verdict = dict(DORMANT, gaps=[DORMANT["gaps"][0]])
	result, state = _verify(tmp_path, verdict, linked=FIX_LINKED, env_extra=env_extra)
	assert result.returncode == 0
	assert "ACTIVATION_VERIFY mode=pr item=42 op=fix_merge_code_gaps key=fix-gaps-pr-42 count=1 outcome=entry_failed" in result.stdout
	assert "::warning::Could not update the ai:operator-step issue for fix-gaps-pr-42" in result.stdout
	assert not _fix_gaps_entries(state)
	body = _activation_verdicts(state)[-1]["body"]
	assert FIX_MERGE_NOTE in body
	assert body.endswith("<!-- ai:activation:v1 verdict=DORMANT source=pr-42 -->")
	assert "verdict=DORMANT code_gaps=1 operator_gaps=0 outcome=posted" in result.stdout
	sends = _tg_sends(tg_log)
	assert len(sends) == 1 and sends[0].startswith("WARNING|Activation DORMANT: o/r PR #42")


def test_fix_merge_invalid_verdict_after_retry_records_unverified_entry(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, "not json", linked=FIX_LINKED)
	assert result.returncode == 0
	assert "outcome=fix_merge_operator_only" in result.stdout
	assert "op=model_retry reason=invalid_verdict" in result.stdout
	assert "ACTIVATION_VERIFY mode=pr item=42 op=unverified_entry key=activation-unverified-pr-42 outcome=recorded reason=invalid_verdict" in result.stdout
	assert len(_no_verdict_entries(state)) == 1
	assert not _activation_verdicts(state)
	assert not any(str(created.get("title", "")).startswith("Activation gaps after") for created in state["created"])


def test_invalid_verdict_is_retried_once_and_then_graded(tmp_path: Path) -> None:
	env_extra, tg_log = _tg_support(tmp_path)
	env_extra["MOCK_ACTIVATION_VERIFY_RETRY_JSON"] = json.dumps({"verdict": "LIVE", "trigger": "push", "summary": "Runs on push.", "gaps": []})
	result, state = _verify(tmp_path, "not json", env_extra=env_extra)
	assert result.returncode == 0
	assert result.stdout.count("op=model_retry reason=invalid_verdict") == 1
	assert "op=sandbox_fallback" not in result.stdout
	assert "reason=invalid_verdict" not in result.stdout.replace("op=model_retry reason=invalid_verdict", "")
	verdicts = _activation_verdicts(state)
	assert len(verdicts) == 1 and verdicts[0]["body"].endswith("<!-- ai:activation:v1 verdict=LIVE source=pr-42 -->")
	assert not _no_verdict_entries(state)
	sends = _tg_sends(tg_log)
	assert len(sends) == 1 and sends[0].startswith("DEBUG|Activation LIVE")


@pytest.mark.parametrize("verdict", [
	"not json",
	json.dumps({"verdict": "MAYBE"}),
	json.dumps({"verdict": "DORMANT", "gaps": [{"kind": "unknown", "title": "Unhandled gap"}]}),
])
def test_invalid_verdict_after_retry_records_unverified_entry(tmp_path: Path, verdict: str) -> None:
	env_extra, tg_log = _tg_support(tmp_path)
	result, state = _verify(tmp_path, verdict, env_extra=env_extra)
	assert result.returncode == 0
	assert result.stdout.count("op=model_retry reason=invalid_verdict") == 1
	assert "ACTIVATION_VERIFY mode=pr item=42 outcome=skip reason=invalid_verdict" in result.stdout
	assert "op=unverified_entry key=activation-unverified-pr-42 outcome=recorded reason=invalid_verdict" in result.stdout
	entries = _no_verdict_entries(state)
	assert len(entries) == 1
	assert "Re-run activation verification for PR #42" in entries[0]["body"]
	assert "ended without a verdict (reason: invalid_verdict)" in entries[0]["body"]
	assert not _activation_verdicts(state)
	assert not any(str(created.get("title", "")).startswith("Activation gaps after") for created in state["created"])
	sends = _tg_sends(tg_log)
	assert sends == ["WARNING|Activation unverified: o/r PR #42 ended without a verdict (reason=invalid_verdict); an ai:operator-step entry asks to re-run it."]


def test_project_invalid_verdict_records_unverified_project_entry(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, "not json", env_extra={"TRACKING_NUM": "77", "PROJECT_FILES_JSON": '["scripts/a.sh"]'}, mode="project")
	assert result.returncode == 0
	assert "ACTIVATION_VERIFY mode=project item=77 op=unverified_entry key=activation-unverified-project-77 outcome=recorded reason=invalid_verdict" in result.stdout
	entries = _no_verdict_entries(state, "project-77")
	assert len(entries) == 1 and "Re-run activation verification for project #77" in entries[0]["body"]


def test_unverified_entry_has_no_source_sha(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, "not json", env_extra={"MERGE_SHA": "c" * 40})
	assert result.returncode == 0
	entries = _no_verdict_entries(state)
	assert len(entries) == 1
	assert "source-sha" not in entries[0]["body"]
	script = VERIFY.read_text(encoding="utf-8")
	start = script.index("activation_record_no_verdict()\n{")
	assert "--source-sha" not in script[start:script.index("\n}\n", start)]


def test_model_retry_is_skipped_without_time_budget(tmp_path: Path) -> None:
	# The retry shares the #11310 budget (4/3 of the pass timeout); under 120 s
	# left it is skipped and the no-verdict entry is written instead.
	env_extra, tg_log = _tg_support(tmp_path)
	env_extra.update(ACTIVATION_VERIFY_TIMEOUT_SECS="60", MOCK_ACTIVATION_VERIFY_RETRY_JSON=json.dumps({"verdict": "LIVE", "trigger": "push", "summary": "Runs.", "gaps": []}))
	result, state = _verify(tmp_path, "not json", env_extra=env_extra)
	assert result.returncode == 0
	assert "ACTIVATION_VERIFY mode=pr item=42 op=model_retry outcome=skip reason=insufficient_time" in result.stdout
	assert "op=model_retry reason=invalid_verdict" not in result.stdout
	assert "op=unverified_entry key=activation-unverified-pr-42 outcome=recorded reason=invalid_verdict" in result.stdout
	assert not _activation_verdicts(state)
	assert len(_tg_sends(tg_log)) == 1


def test_model_retry_timeout_uses_the_shared_budget() -> None:
	script = VERIFY.read_text(encoding="utf-8")
	assert 'activation_run_model "${prompt_file}" "${output_file}" 2 "${activation_model_retry_budget}"' in script
	start = script.index("activation_run_model()\n{")
	body = script[start:script.index("\n}\n", start)]
	assert 'timeout "${ACTIVATION_VERIFY_TIMEOUT_SECS:-1500}"' not in body
	assert body.count('timeout "${activation_run_timeout}"') == 2


def _run_with_crash(tmp_path: Path) -> tuple:
	# Sources the script (so its main block does not run), makes the model pass
	# (called in the main shell after the guard is armed) abort on an unbound variable, then runs activation_main
	# under the same EXIT trap the main block installs.
	env_extra, tg_log = _tg_support(tmp_path)
	crash = tmp_path / "crash.sh"
	crash.write_text(
		'source "$1"\n'
		'activation_run_model() { echo "${activation_test_unbound_variable}"; }\n'
		'trap activation_no_verdict_exit_guard EXIT\n'
		'activation_main "$2"\n'
		'trap - EXIT\n',
		encoding="utf-8",
	)
	target = tmp_path / "target"
	target.mkdir(exist_ok=True)
	env, state_file = _setup(tmp_path, linked={"number": 7, "title": "t", "body": "spec", "author_association": "OWNER"},
		fix_search={"total_count": 0, "items": []}, open_prs=[], open_fix_search={"total_count": 0, "items": []})
	env.update(REPOSITORY="o/r", PR_NUMBER="42", MERGE_SHA="", PR_TITLE="t", PR_BODY="b", LINKED_ISSUE="7", TARGET_DIR=str(target),
		RUNTIME_DIR=str(tmp_path / "rt"), MOCK_ACTIVATION_VERIFY_JSON=json.dumps(DORMANT))
	env.update(env_extra)
	result = subprocess.run(["bash", str(crash), str(VERIFY), "pr"], capture_output=True, text=True, env=env, check=False)
	return result, json.loads(state_file.read_text(encoding="utf-8")), tg_log


def test_unexpected_error_records_unverified_entry(tmp_path: Path) -> None:
	result, state, tg_log = _run_with_crash(tmp_path)
	assert result.returncode != 0
	assert "ACTIVATION_VERIFY mode=pr item=42 outcome=skip reason=unexpected_error" in result.stdout
	assert "op=unverified_entry key=activation-unverified-pr-42 outcome=recorded reason=unexpected_error" in result.stdout
	assert len(_no_verdict_entries(state)) == 1
	assert not _activation_verdicts(state)
	sends = _tg_sends(tg_log)
	assert sends and sends[-1].startswith("WARNING|Activation unverified: o/r PR #42 ended without a verdict (reason=unexpected_error)")


def test_exit_guard_is_disarmed_after_a_verdict_or_a_named_skip() -> None:
	script = VERIFY.read_text(encoding="utf-8")
	assert "trap activation_no_verdict_exit_guard EXIT\n\tactivation_main \"$@\"\n\ttrap - EXIT" in script
	assert 'activation_verdict_posted="true"\n\t\tactivation_nv_guard_key=""' in script
	start = script.index("activation_record_no_verdict()\n{")
	assert 'activation_nv_guard_key=""' in script[start:script.index("\n}\n", start)]
	# Armed only after the exempt, skip-label, sync-PR and empty-diff returns.
	assert script.index('activation_nv_guard_key="${key}"') > script.index("reason=exempt_paths exempt_files=")


def test_operator_upsert_is_retried_once(tmp_path: Path) -> None:
	env_extra, tg_log = _tg_support(tmp_path)
	env_extra["FAKE_GH_FAIL_OPERATOR_ENTRY_POSTS"] = "1"
	result, state = _verify(tmp_path, DORMANT, env_extra=env_extra)
	assert result.returncode == 0
	assert result.stdout.count("ACTIVATION_VERIFY mode=pr item=42 op=operator_issue_retry") == 1
	assert "reason=operator_issue_failed" not in result.stdout
	assert any(comment["body"].startswith("<!-- ai:operator-step:entry key=pr-42 -->") for comment in state["comments"])
	body = _activation_verdicts(state)[-1]["body"]
	assert "Operator steps (the ai:operator-step issue could not be updated" not in body
	assert body.endswith("<!-- ai:activation:v1 verdict=DORMANT source=pr-42 -->")
	assert "verdict=DORMANT code_gaps=1 operator_gaps=1 outcome=posted" in result.stdout
	assert len(_tg_sends(tg_log)) == 1


def test_operator_upsert_failure_still_posts_verdict_with_steps(tmp_path: Path) -> None:
	env_extra, tg_log = _tg_support(tmp_path)
	env_extra["FAKE_GH_FAIL_OPERATOR_ENTRY_POSTS"] = "2"
	result, state = _verify(tmp_path, DORMANT, env_extra=env_extra)
	assert result.returncode == 0
	assert result.stdout.count("op=operator_issue_retry") == 1
	assert "ACTIVATION_VERIFY mode=pr item=42 op=operator_issue outcome=warn reason=operator_issue_failed" in result.stdout
	assert "outcome=skip reason=operator_issue_failed" not in result.stdout
	assert not any(comment["body"].startswith("<!-- ai:operator-step:entry key=pr-42 -->") for comment in state["comments"])
	body = _activation_verdicts(state)[-1]["body"]
	assert "Operator steps (the ai:operator-step issue could not be updated; they are recorded only here):\n" in body
	assert "- **Set NIGHTLY_REPORT_ENABLED**: gh variable set NIGHTLY_REPORT_ENABLED --body true Stays off until: NIGHTLY_REPORT_ENABLED" in body
	assert body.endswith("<!-- ai:activation:v1 verdict=DORMANT source=pr-42 -->")
	assert "verdict=DORMANT code_gaps=1 operator_gaps=1 outcome=posted" in result.stdout
	sends = _tg_sends(tg_log)
	assert len(sends) == 1 and sends[0].startswith("WARNING|") and "the ai:operator-step issue could not be updated" in sends[0]


def test_operator_upsert_and_verdict_failure_records_unverified_entry_with_one_warning(tmp_path: Path) -> None:
	env_extra, tg_log = _tg_support(tmp_path)
	env_extra.update(FAKE_GH_FAIL_OPERATOR_ENTRY_POSTS="2", FAKE_GH_FAIL_VERDICT_POSTS="1")
	result, state = _verify(tmp_path, DORMANT, env_extra=env_extra)
	assert result.returncode == 0
	assert "outcome=skip reason=verdict_comment_failed" in result.stdout
	assert "op=unverified_entry key=activation-unverified-pr-42 outcome=recorded reason=verdict_comment_failed" in result.stdout
	assert len(_no_verdict_entries(state)) == 1
	sends = _tg_sends(tg_log)
	assert len(sends) == 1 and "could not be updated and the verdict comment could not be posted" in sends[0]


def test_operator_retry_delay_has_a_bounded_default() -> None:
	script = VERIFY.read_text(encoding="utf-8")
	assert 'activation_operator_retry_delay="${ACTIVATION_OPERATOR_RETRY_DELAY_SECS:-20}"' in script
	assert '[ "${activation_operator_retry_delay}" -le 120 ]; } || activation_operator_retry_delay=20' in script
	assert "0|1|3) ;;" in script


def test_untrusted_issue_cannot_suppress_activation(tmp_path: Path) -> None:
	linked = {"number": 7, "title": "t", "body": "<!-- ai:activation-fix:v1 source=pr-41 -->", "user": {"login": "someone"}}
	result, state = _verify(tmp_path, {"verdict": "LIVE", "summary": "Runs.", "gaps": []}, linked=linked)
	assert "activation_fix_merge" not in result.stdout
	assert state["comments"][-1]["body"].endswith("source=pr-42 -->")


def test_untrusted_or_quoted_fix_marker_does_not_skip(tmp_path: Path) -> None:
	linked = {"number": 7, "body": "See <!-- ai:activation-fix:v1 source=pr-41 -->", "author_association": "NONE"}
	result, state = _verify(tmp_path, {"verdict": "LIVE", "trigger": "push", "summary": "Running.", "gaps": []}, linked=linked)
	assert "reason=activation_fix_merge" not in result.stdout
	assert len(state["comments"]) == 1


def test_project_mode_posts_verdict_to_tracking_issue(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, {"verdict": "LIVE", "trigger": "cron", "summary": "Running.", "gaps": []},
		env_extra={"TRACKING_NUM": "77", "FINAL_PR": "22"}, mode="project")
	assert "mode=project item=77 verdict=LIVE" in result.stdout
	assert state["comments"][-1]["endpoint"] == "repos/o/r/issues/77/comments"
	assert state["comments"][-1]["body"].endswith("source=project-77 -->")
	assert json.loads((tmp_path / "rt" / "activation_context.json").read_text())["changed_files"] == ["README.md"]


def test_project_without_final_pr_uses_planned_file_hints(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, {"verdict": "LIVE", "trigger": "push", "summary": "Running.", "gaps": []},
		env_extra={"TRACKING_NUM": "77", "PROJECT_FILES_JSON": '["scripts/activation_verify.sh"]'}, mode="project")
	assert "outcome=posted" in result.stdout
	assert json.loads((tmp_path / "rt" / "activation_context.json").read_text())["changed_files"] == ["scripts/activation_verify.sh"]
	assert state["comments"]


def test_project_with_unavailable_final_pr_files_does_not_guess(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, DORMANT,
		env_extra={"TRACKING_NUM": "77", "FINAL_PR": "22", "FAKE_GH_FAIL_FILES": "1"}, mode="project")
	assert "reason=files_unavailable" in result.stdout
	# Issue #11312: no verdict is guessed, but an entry asks for a re-run.
	assert not _activation_verdicts(state)
	assert "op=unverified_entry key=activation-unverified-project-77 outcome=recorded reason=files_unavailable" in result.stdout
	assert len(_no_verdict_entries(state, "project-77")) == 1


def test_failed_fix_issue_does_not_mark_verification_complete(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, DORMANT, env_extra={"FAKE_GH_FAIL_CREATE": "1"})
	assert "reason=fix_issue_failed" in result.stdout
	assert state["comments"] == []


def test_existing_fix_issue_is_reused_before_posting_missing_verdict(tmp_path: Path) -> None:
	fix_search = {"total_count": 1, "items": [{"body": "<!-- ai:activation-fix:v1 source=pr-42 -->\r\nwork", "author_association": "OWNER"}]}
	result, state = _verify(tmp_path, DORMANT, fix_search=fix_search)
	assert "outcome=fix_issue_reused" in result.stdout
	assert len(state["created"]) == 1  # Only the operator-step issue.
	assert state["comments"][-1]["body"].endswith("source=pr-42 -->")


def test_failed_fix_lookup_still_reports_unfinalized_verdict_and_operator_steps(tmp_path: Path) -> None:
	env_extra, tg_log = _tg_support(tmp_path)
	env_extra["FAKE_GH_FAIL_SEARCH"] = "1"
	result, state = _verify(tmp_path, DORMANT, env_extra=env_extra)
	assert "outcome=partial reason=fix_lookup_failed" in result.stdout
	assert len(state["created"]) == 1
	assert state["created"][0]["title"] == "Operator steps waiting"
	verdict_body = _activation_verdicts(state)[-1]["body"]
	assert "Code-gap follow-up is pending" in verdict_body
	assert verdict_body.endswith("<!-- ai:activation:v1 partial=true source=pr-42 -->")
	assert "<!-- ai:activation:v1 verdict=" not in verdict_body
	# Issue #11312: the partial verdict is not final and PR mode has no
	# automatic re-run, so a re-run entry is recorded, with one WARNING only.
	assert "op=unverified_entry key=activation-unverified-pr-42 outcome=recorded reason=fix_lookup_failed" in result.stdout
	assert "op=unverified_tick" not in result.stdout
	assert len(_no_verdict_entries(state)) == 1
	sends = _tg_sends(tg_log)
	assert len(sends) == 1 and sends[0].startswith("WARNING|Activation DORMANT: o/r PR #42")


def _only_no_verdict_entry(state: dict) -> None:
	# No verdict and no fix issue: only the operator-step tracker and its entry.
	assert not _activation_verdicts(state)
	assert [created.get("title") for created in state["created"]] == ["Operator steps waiting"]
	assert len(_no_verdict_entries(state)) == 1


def test_multi_commit_rebase_records_unverified_entry(tmp_path: Path) -> None:
	env_extra, tg_log = _tg_support(tmp_path)
	env_extra.update(FAKE_GH_FAIL_FILES="1", PR_COMMITS="2")
	result, state = _verify(tmp_path, DORMANT, env_extra=env_extra)
	assert "ACTIVATION_VERIFY mode=pr item=42 outcome=skip reason=multi_commit_rebase" in result.stdout
	assert "op=unverified_entry key=activation-unverified-pr-42 outcome=recorded reason=multi_commit_rebase" in result.stdout
	_only_no_verdict_entry(state)
	sends = _tg_sends(tg_log)
	assert len(sends) == 1 and sends[0].startswith("WARNING|Activation unverified: o/r PR #42 ended without a verdict (reason=multi_commit_rebase)")


def test_pr_file_lookup_failure_reports_failed_single_commit_diff(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, DORMANT, env_extra={"FAKE_GH_FAIL_FILES": "1", "PR_COMMITS": "1"})
	assert "reason=fallback_diff_failed" in result.stdout
	assert "op=unverified_entry key=activation-unverified-pr-42 outcome=recorded reason=fallback_diff_failed" in result.stdout
	_only_no_verdict_entry(state)


def test_pr_file_lookup_failure_cannot_grade_an_empty_diff(tmp_path: Path) -> None:
	target = tmp_path / "target"
	target.mkdir()
	subprocess.run(["git", "init", str(target)], check=True, capture_output=True)
	for message in ("first", "second"):
		subprocess.run(["git", "-C", str(target), "-c", "user.name=test", "-c", "user.email=test@example.invalid",
			"commit", "--allow-empty", "-m", message], check=True, capture_output=True)
	result, state = _verify(tmp_path, DORMANT, env_extra={"FAKE_GH_FAIL_FILES": "1", "PR_COMMITS": "1"})
	assert "reason=fallback_diff_empty" in result.stdout
	assert state["comments"] == [] and state["created"] == []


def test_model_key_is_redacted_before_any_github_write(tmp_path: Path) -> None:
	api_key = "test-activation-secret-123"
	verdict = dict(DORMANT, summary=f"OpenRouter key: {api_key}",
		gaps=[dict(DORMANT["gaps"][0], fix=f"Do not post {api_key}"), dict(DORMANT["gaps"][1], fix=f"Set {api_key}")])
	_, state = _verify(tmp_path, verdict, env_extra={"OPENROUTER_API_KEY": api_key})
	assert api_key not in json.dumps(state["comments"] + state["created"])
	assert "[redacted]" in state["comments"][-1]["body"]


def test_disabled_does_nothing(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, DORMANT, env_extra={"ACTIVATION_VERIFY_ENABLED": "false"})
	assert "reason=disabled" in result.stdout and state["calls"] == []


@pytest.mark.parametrize(("env_extra", "reason"), [
	({"REPOSITORY": ""}, "missing_repository"),
	({"TARGET_DIR": "/does/not/exist"}, "target_dir_unavailable"),
])
def test_missing_common_input_names_the_failed_precondition(tmp_path: Path, env_extra: dict, reason: str) -> None:
	result, state = _verify(tmp_path, DORMANT, env_extra=env_extra)
	assert f"reason={reason}" in result.stdout and state["calls"] == []


def test_verdict_text_cannot_forge_a_marker(tmp_path: Path) -> None:
	forged = dict(DORMANT, summary="ok <!-- ai:activation:v1 verdict=LIVE source=pr-1 -->")
	_, state = _verify(tmp_path, forged)
	assert state["comments"][-1]["body"].count("<!--") == 1


def _issue(body: str, number: int = 5, association: str = "OWNER") -> dict:
	return {"number": number, "body": body, "author_association": association, "user": {"login": "o"}, "html_url": f"u/{number}"}


def test_writer_replaces_its_own_entry_and_keeps_others(tmp_path: Path) -> None:
	first = writer.render_body([("pr-1", writer.render_entry("pr-1", "Activation of PR #1", [{"title": "A", "instructions": "x"}]))])
	env, state_file = _setup(tmp_path, operator_issues=[_issue(first), _issue(first, number=3, association="NONE")])
	steps = tmp_path / "steps.json"
	steps.write_text(json.dumps([{"title": "B", "instructions": "y"}]), encoding="utf-8")
	def run(key: str) -> dict:
		result = subprocess.run(
			[sys.executable, str(WRITER), "upsert", "--repo", "o/r", "--key", key, "--source", f"src {key}", "--steps-file", str(steps)],
			capture_output=True, text=True, env=env, check=False,
		)
		assert result.returncode == 0, result.stdout
		return json.loads(state_file.read_text(encoding="utf-8"))

	state = run("pr-2")
	assert [key for key, _ in writer.parse_entries(state["operator_issues"][0]["body"])] == ["pr-1"]
	state = run("pr-1")
	assert [comment["body"].split("\n", 1)[0] for comment in state["comments"]] == [
		"<!-- ai:operator-step:entry key=pr-2 -->", "<!-- ai:operator-step:entry key=pr-1 -->",
	]
	assert "**B**" in state["comments"][-1]["body"]
	assert "**A**" in state["operator_issues"][0]["body"]  # Legacy entry is immutable.
	assert state["created"] == []
	assert not any(call[:2] == ["label", "create"] for call in state["calls"])


def test_writer_reconciles_duplicate_trackers_without_losing_entries(tmp_path: Path) -> None:
	first = writer.render_body([("pr-1", writer.render_entry("pr-1", "one", [{"title": "A", "instructions": "x"}]))])
	second = writer.render_body([("pr-2", writer.render_entry("pr-2", "two", [{"title": "B", "instructions": "y"}]))])
	env, state_file = _setup(tmp_path, operator_issues=[_issue(first, number=5), _issue(second, number=6)])
	steps = tmp_path / "steps.json"
	steps.write_text(json.dumps([{"title": "C", "instructions": "z"}]), encoding="utf-8")
	result = subprocess.run(
		[sys.executable, str(WRITER), "upsert", "--repo", "o/r", "--key", "pr-3", "--source", "three", "--steps-file", str(steps)],
		capture_output=True, text=True, env=env, check=False,
	)
	assert result.returncode == 0, result.stdout
	state = json.loads(state_file.read_text(encoding="utf-8"))
	assert state["closed"] == []  # Do not close an issue whose legacy entries have not been migrated.
	assert [key for key, _ in writer.parse_entries(state["operator_issues"][0]["body"])] == ["pr-1"]
	assert [key for key, _ in writer.parse_entries(state["operator_issues"][1]["body"])] == ["pr-2"]
	assert state["comments"][-1]["body"].startswith("<!-- ai:operator-step:entry key=pr-3 -->")


def test_writer_upserts_against_crlf_tracker_body(tmp_path: Path) -> None:
	first_entry = writer.render_entry("pr-1", "one", [{"title": "A", "instructions": "x"}])
	first_body = writer.render_body([("pr-1", first_entry)])
	env, state_file = _setup(tmp_path, operator_issues=[_issue(first_body)])
	env["FAKE_GH_CRLF_LIST"] = "1"
	steps = tmp_path / "steps.json"
	steps.write_text(json.dumps([{"title": "B", "instructions": "y"}]), encoding="utf-8")
	result = subprocess.run(
		[sys.executable, str(WRITER), "upsert", "--repo", "o/r", "--key", "pr-2", "--source", "two", "--steps-file", str(steps)],
		capture_output=True, text=True, env=env, check=False,
	)
	state = json.loads(state_file.read_text(encoding="utf-8"))
	assert result.returncode == 0, result.stdout
	assert [key for key, _ in writer.parse_entries(state["operator_issues"][0]["body"])] == ["pr-1"]
	assert state["comments"][-1]["body"].startswith("<!-- ai:operator-step:entry key=pr-2 -->")


def test_writer_does_not_recreate_when_label_listing_lags_create(tmp_path: Path) -> None:
	env, state_file = _setup(tmp_path, stale_operator_lists=2)
	steps = tmp_path / "steps.json"
	steps.write_text(json.dumps([{"title": "A", "instructions": "x"}]), encoding="utf-8")
	result = subprocess.run(
		[sys.executable, str(WRITER), "upsert", "--repo", "o/r", "--key", "pr-7", "--source", "seven", "--steps-file", str(steps)],
		capture_output=True, text=True, env=env, check=False,
	)
	state = json.loads(state_file.read_text(encoding="utf-8"))
	assert result.returncode == 0, result.stdout
	assert len(state["created"]) == 1
	assert state["comments"][-1]["body"].startswith("<!-- ai:operator-step:entry key=pr-7 -->")


def test_writer_uses_registered_label_metadata(tmp_path: Path) -> None:
	registration = json.loads((ROOT / ".github/ai/label_contract.v1.json").read_text(encoding="utf-8"))["labels"]["ai:operator-step"]
	helpers = (ROOT / "scripts/label_helpers.sh").read_text(encoding="utf-8")
	assert registration["color"] == re.search(r'\["ai:operator-step"\]="([0-9a-f]{6})"', helpers).group(1)
	assert registration["description"] == re.search(r'\["ai:operator-step"\]="([^"]+)"', helpers[helpers.index("declare -A _AI_LABEL_DESCS="):]).group(1)
	assert len(registration["description"]) <= 100
	env, state_file = _setup(tmp_path)
	steps = tmp_path / "steps.json"
	steps.write_text('[{"title":"Set a variable"}]', encoding="utf-8")
	result = subprocess.run([sys.executable, str(WRITER), "upsert", "--repo", "o/r", "--key", "pr-7",
		"--source", "seven", "--steps-file", str(steps)], capture_output=True, text=True, env=env, check=False)
	assert result.returncode == 0, result.stdout
	label_call = next(call for call in json.loads(state_file.read_text(encoding="utf-8"))["calls"] if call[:2] == ["label", "create"])
	assert label_call == ["label", "create", "ai:operator-step", "--repo", "o/r", "--color", registration["color"],
		"--description", registration["description"]]


@pytest.mark.parametrize(("error", "preexisting", "expected_code"), [
	("", True, 0),
	("label already exists", False, 0),
	("Validation Failed: already_exists", False, 0),
	("Validation Failed", False, 2),
	("description already exists", False, 2),
	("forbidden", False, 2),
	("rate limit exceeded", False, 2),
])
def test_writer_label_create_race_or_failure(tmp_path: Path, error: str, preexisting: bool, expected_code: int) -> None:
	env, state_file = _setup(tmp_path, operator_label_exists=preexisting)
	if error:
		env["FAKE_GH_LABEL_CREATE_ERROR"] = error
	steps = tmp_path / "steps.json"
	steps.write_text('[{"title":"Set a variable"}]', encoding="utf-8")
	result = subprocess.run([sys.executable, str(WRITER), "upsert", "--repo", "o/r", "--key", "pr-7",
		"--source", "seven", "--steps-file", str(steps)], capture_output=True, text=True, env=env, check=False)
	assert result.returncode == expected_code, result.stdout
	state = json.loads(state_file.read_text(encoding="utf-8"))
	assert len(state["created"]) == (1 if expected_code == 0 else 0)
	assert sum(call[:2] == ["label", "create"] for call in state["calls"]) == 1


@pytest.mark.parametrize("registration", [
	None,
	{"labels": {"ai:operator-step": {"color": "not-hex", "description": "short"}}},
	{"labels": {"ai:operator-step": {"color": "fbca04", "description": "x" * 101}}},
])
def test_writer_fails_closed_without_valid_label_registration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registration: dict | None) -> None:
	if registration is not None:
		contract_path = tmp_path / ".github/ai/label_contract.v1.json"
		contract_path.parent.mkdir(parents=True)
		contract_path.write_text(json.dumps(registration), encoding="utf-8")
	monkeypatch.setattr(writer, "__file__", str(tmp_path / "scripts" / "operator_step_issue.py"))
	monkeypatch.setattr(writer, "_gh", lambda *args, **kwargs: pytest.fail("unexpected GitHub call"))
	with pytest.raises(writer.ApiError, match="(invalid operator-step label registration|operator-step label registration unavailable)"):
		writer._ensure_operator_label("o/r")


def test_writer_trims_oldest_entries_to_fit() -> None:
	big = "x" * 30000
	entries = [(f"pr-{n}", writer.render_entry(f"pr-{n}", "s", [{"title": "t", "instructions": big}])) for n in range(4)]
	body = writer.render_body(entries)
	assert len(body) <= writer.MAX_BODY
	assert [key for key, _ in writer.parse_entries(body)][-1] == "pr-3"


def test_writer_refuses_to_split_last_entry() -> None:
	with pytest.raises(writer.UsageError, match="entry exceeds"):
		writer.render_body([("pr-1", "x" * writer.MAX_BODY)])


def test_writer_refuses_bad_keys_and_ignores_untrusted_issues() -> None:
	with pytest.raises(writer.UsageError):
		writer.upsert("o/r", "Bad Key", "s", [{"title": "t"}])
	assert writer.find_issue([_issue(writer.MARKER, association="NONE")]) is None
	assert writer.find_issue([dict(_issue(writer.MARKER, association="NONE"), user={"login": "external[bot]"})]) is None
	assert writer.find_issue([_issue("no marker")]) is None


def test_status_workflow_wiring() -> None:
	workflow = yaml.safe_load(STATUS.read_text(encoding="utf-8"))
	job = workflow["jobs"]["activation-verify"]
	assert job["needs"] == "sync-issue-status"
	assert "github.event.pull_request.merged == true" in job["if"]
	assert "github.event.pull_request.base.ref == github.event.repository.default_branch" in job["if"]
	assert "vars.ACTIVATION_VERIFY_ENABLED != 'false'" in job["if"]
	assert job["continue-on-error"] is True
	assert workflow["jobs"]["sync-issue-status"]["outputs"]["linked_issue"] == "${{ steps.linked_issue.outputs.number }}"
	steps = {step["name"]: step for step in job["steps"]}
	assert "activation_verify.sh\" pr" in steps["Verify activation"]["run"]


@pytest.mark.parametrize(("head_ref", "label"), [
	("auto/update-workflows-9e9338339cb3", "auto/update-workflows-"),
	("ai-sync/stable", "ai-sync/stable"),
])
def test_consumer_workflow_sync_pr_is_not_verified(tmp_path: Path, head_ref: str, label: str) -> None:
	# The updater's own same-repository PRs only refresh upstream-managed wrappers.
	result, state = _verify(tmp_path, DORMANT, env_extra={"PR_HEAD_REF": head_ref, "PR_HEAD_REPOSITORY": "o/r"})
	assert result.returncode == 0
	assert f"ACTIVATION_VERIFY mode=pr item=42 outcome=skip reason=workflow_sync_pr sync_branch={label}\n" in result.stdout
	# Skipped before any GitHub call: no linked-issue read, files read, comment or issue.
	assert state["calls"] == [] and state["comments"] == [] and state["created"] == []


@pytest.mark.parametrize(("head_ref", "head_repository"), [
	("auto/update-workflows-9e9338339cb3", "attacker/r"),
	("auto/update-workflows-9e9338339cb3", ""),
	("ai-sync/stable", "attacker/r"),
	("ai-sync/stable-2", "o/r"),
	("auto/update-workflows", "o/r"),
	("feature/auto/update-workflows-9e9338339cb3", "o/r"),
	("claude/some-fix", "o/r"),
	("", "o/r"),
])
def test_only_the_updaters_own_branches_skip_verification(tmp_path: Path, head_ref: str, head_repository: str) -> None:
	result, state = _verify(tmp_path, {"verdict": "LIVE", "trigger": "push", "summary": "Runs on push.", "gaps": []},
		env_extra={"PR_HEAD_REF": head_ref, "PR_HEAD_REPOSITORY": head_repository})
	assert "reason=workflow_sync_pr" not in result.stdout
	assert state["comments"][-1]["body"].endswith("<!-- ai:activation:v1 verdict=LIVE source=pr-42 -->")


def test_sync_pr_skip_does_not_apply_to_project_mode(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, {"verdict": "LIVE", "trigger": "cron", "summary": "Running.", "gaps": []}, mode="project",
		env_extra={"TRACKING_NUM": "5", "PROJECT_TITLE": "p", "PROJECT_BODY": "b", "FINAL_PR": "", "PROJECT_FILES_JSON": '["a.txt"]',
			"PR_HEAD_REF": "ai-sync/stable", "PR_HEAD_REPOSITORY": "o/r"})
	assert "reason=workflow_sync_pr" not in result.stdout
	assert state["comments"][-1]["endpoint"] == "repos/o/r/issues/5/comments"


def test_status_workflow_skips_consumer_workflow_sync_prs() -> None:
	workflow = yaml.safe_load(STATUS.read_text(encoding="utf-8"))
	job = workflow["jobs"]["activation-verify"]
	skip = ("!(github.event.pull_request.head.repo.full_name == github.repository && "
		"(startsWith(github.event.pull_request.head.ref, 'auto/update-workflows-') || github.event.pull_request.head.ref == 'ai-sync/stable'))")
	assert skip in job["if"]
	verify_env = next(step for step in job["steps"] if step["name"] == "Verify activation")["env"]
	assert verify_env["PR_HEAD_REF"] == "${{ github.event.pull_request.head.ref }}"
	assert verify_env["PR_HEAD_REPOSITORY"] == "${{ github.event.pull_request.head.repo.full_name || '' }}"


def test_poller_runs_it_on_every_completion_path() -> None:
	text = POLLER.read_text(encoding="utf-8")
	lines = text.splitlines()
	calls = [i for i, line in enumerate(lines) if line.strip() == "emit_orchestrator_completion_lessons"]
	assert len(calls) == 4
	for i in calls:
		assert lines[i + 1].strip() == "run_project_activation_verify"
	assert 'if [ "${PROJECT_STATUS}" = "complete" ] && [ "${COMMENTS_FETCH_OK:-false}" = "true" ] &&' in text
	assert 'endswith("<!-- ai:activation:v1 partial=true source=" + $src + " -->")' in text
	assert 'TRACKING_NUM="${TRACKING_NUM}" \\' in text
	assert 'PROJECT_FILES_JSON="$(jq -c' in text
	assert '(.body // "" | sub("[[:space:]]+$"; ""))' in text
	assert 'COMMENTS_FETCH_OK:-false' in text
	assert 'activation-verify-project-${TRACKING_NUM}-XXXXXX' in text
	poll = POLL.read_text(encoding="utf-8")
	assert "for activation_asset in scripts/activation_verify.sh scripts/operator_step_issue.py scripts/activation_cross_repo.py scripts/activation_external_gates.json prompts/mode-activation-verify.txt prompts/_templates/mode-activation-verify.txt; do" in poll
	assert "ACTIVATION_VERIFY_ENABLED: ${{ vars.ACTIVATION_VERIFY_ENABLED || 'true' }}" in poll


def test_completed_project_retries_only_recent_trusted_partial_verdicts() -> None:
	if not shutil.which("jq"):
		pytest.skip("jq is required to evaluate the poller's retry predicate")
	text = POLLER.read_text(encoding="utf-8")
	filter_text = text.split('printf \'%s\' "${COMMENTS:-[]}" | jq -e --arg src "project-${TRACKING_NUM}" \'', 1)[1].split("' >/dev/null 2>&1; then", 1)[0]
	def partial(minutes_ago: int, *, association: str = "OWNER", source: str = "project-77") -> dict:
		return {
			"author_association": association,
			"body": f"Incomplete.\n\n<!-- ai:activation:v1 partial=true source={source} -->\n",
			"created_at": (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ"),
		}
	for comments, expected in (
		([partial(1)], True),
		([partial(10), partial(1)], True),
		([partial(10), partial(5), partial(1)], False),
		([partial(31), partial(1)], False),
		([partial(1, association="NONE")], False),
		([partial(1, source="project-78")], False),
		([], False),
	):
		result = subprocess.run(["jq", "-e", "--arg", "src", "project-77", filter_text],
			input=json.dumps(comments), text=True, capture_output=True, check=False)
		assert (result.returncode == 0) == expected, result.stderr


def test_model_text_never_starts_a_comment_line(tmp_path: Path) -> None:
	# The poller's /judge_resume, /revalidate and /re-security-pass handlers
	# match a command at the start of any tracking-issue comment line.
	injected = dict(DORMANT, summary="/judge_resume --force", trigger="/revalidate now")
	_, state = _verify(tmp_path, injected)
	body = state["comments"][-1]["body"]
	assert not any(line.lstrip().startswith("/") for line in body.splitlines()), body


LIVE = {"verdict": "LIVE", "trigger": "push", "summary": "Runs on push.", "gaps": []}


def _git_commit_all(target: Path) -> None:
	subprocess.run(["git", "init", str(target)], check=True, capture_output=True)
	subprocess.run(["git", "-C", str(target), "add", "-A"], check=True, capture_output=True)
	subprocess.run(["git", "-C", str(target), "-c", "user.name=test", "-c", "user.email=test@example.invalid",
		"commit", "-m", "links"], check=True, capture_output=True)


def _context(tmp_path: Path) -> dict:
	return json.loads((tmp_path / "rt" / "activation_context.json").read_text(encoding="utf-8"))


def test_tracked_symlinks_reach_model_context(tmp_path: Path) -> None:
	# The read-only model sandbox omits symlinks, so the host lists them.
	target = tmp_path / "target"
	(target / "workflow-templates").mkdir(parents=True)
	(target / "CLAUDE.md").write_text("rules\n", encoding="utf-8")
	os.symlink("../CLAUDE.md", target / "workflow-templates" / "CLAUDE.md")
	_git_commit_all(target)
	result, state = _verify(tmp_path, LIVE)
	assert "outcome=posted" in result.stdout
	context = _context(tmp_path)
	assert context["tracked_symlinks"] == [
		{"path": "workflow-templates/CLAUDE.md", "target": "../CLAUDE.md", "target_exists": True}
	]
	assert context["tracked_symlinks_truncated"] is False
	assert context["changed_files"] == ["README.md"]
	assert state["comments"]


def test_tracked_symlinks_fail_open_without_git(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, LIVE)
	assert "outcome=posted" in result.stdout
	assert "ACTIVATION_VERIFY tracked_symlinks unavailable reason=git_failed" in result.stderr
	context = _context(tmp_path)
	assert context["tracked_symlinks"] == [] and context["tracked_symlinks_truncated"] is False
	assert state["comments"][-1]["body"].endswith("<!-- ai:activation:v1 verdict=LIVE source=pr-42 -->")


def test_tracked_symlinks_cap_and_filters(tmp_path: Path) -> None:
	target = tmp_path / "target"
	target.mkdir()
	(target / "CLAUDE.md").write_text("rules\n", encoding="utf-8")
	os.symlink("bad\ntarget", target / "aa-bad")
	for n in range(201):
		os.symlink("CLAUDE.md", target / f"link-{n:03d}")
	_git_commit_all(target)
	_verify(tmp_path, LIVE)
	context = _context(tmp_path)
	links = context["tracked_symlinks"]
	assert len(links) == 200 and context["tracked_symlinks_truncated"] is True
	assert links[0] == {"path": "link-000", "target": "CLAUDE.md", "target_exists": True}
	assert all("\n" not in link["target"] and link["path"] != "aa-bad" for link in links)


def test_prompt_tells_model_snapshot_omits_symlinks() -> None:
	runtime = (ROOT / "prompts" / "mode-activation-verify.txt").read_text(encoding="utf-8")
	template = (ROOT / "prompts" / "_templates" / "mode-activation-verify.txt").read_text(encoding="utf-8")
	for text in (runtime, template):
		assert "tracked_symlinks" in text and "Never report a listed path" in text
	assert runtime.split("</compaction-rules>\n", 1)[1] == template.split("\n", 1)[1]


def test_tracked_symlinks_flag_dangling_targets(tmp_path: Path) -> None:
	target = tmp_path / "target"
	(target / "docs").mkdir(parents=True)
	(target / "docs" / "guide.md").write_text("guide\n", encoding="utf-8")
	os.symlink("docs", target / "dir-link")
	os.symlink("missing.md", target / "dangling")
	os.symlink("../outside.md", target / "escape")
	_git_commit_all(target)
	_verify(tmp_path, LIVE)
	exists = {link["path"]: link["target_exists"] for link in _context(tmp_path)["tracked_symlinks"]}
	assert exists == {"dangling": False, "dir-link": True, "escape": False}


# --- operator-step drain (plan item 4d) ---------------------------------------


def test_prompt_never_classifies_release_or_consumer_sync_as_operator_steps() -> None:
	# Stuck-states P10 (Refs #8291): never an `operator` gap; work that waits
	# for the next release is a release-pending `code` gap instead.
	rule = ("Never list promoting `main`, tagging `stable`, or the consumer sync (`AI Update Workflows` / daily wrapper sync) "
		"as an `operator` gap; the pipeline performs them (`promote-main-to-stable.yml`, `update_workflows.yml`).")
	release_rule = ("report that as one `code` gap with `dormant_until` set to `@stable contains <merge commit>`. "
		"The pipeline leaves that gap to the release and opens no issue for it.")
	for prompt in (ROOT / "prompts" / "mode-activation-verify.txt", ROOT / "prompts" / "_templates" / "mode-activation-verify.txt"):
		text = prompt.read_text(encoding="utf-8")
		assert "tag a release" not in text, prompt
		assert "a release action a person must perform" not in text, prompt
		assert "as a gap of either kind" not in text, prompt
		assert rule in text, prompt
		assert release_rule in text, prompt
		assert "Secrets, repository settings and external accounts stay `operator` gaps." in text, prompt
		assert "it is never an `operator` gap." in text, prompt
		assert "The nightly promote cycle (tagging `stable`, promoting `main`) and the consumer sync" in text, prompt
		# The verdict output contract is unchanged.
		assert '"verdict": "LIVE" | "DORMANT",' in text and '"kind": "code" | "operator",' in text, prompt


RELEASE_MERGE_SHA = "c" * 40
RELEASE_GAP = {"kind": "code", "title": "Consumers get the new wrapper", "evidence": "workflow-templates/ai-x.yml:1",
	"fix": "Nothing to change; the next release ships it.", "dormant_until": "@stable contains 1234567"}


def _normalised_verdict(tmp_path: Path) -> dict:
	return json.loads((tmp_path / "rt" / "activation_verdict.json").read_text(encoding="utf-8"))


def test_release_gap_goes_to_neither_fix_issue_nor_operator_step(tmp_path: Path) -> None:
	verdict = {"verdict": "DORMANT", "trigger": "workflow_call from consumer wrappers", "summary": "Ships with the next release.", "gaps": [RELEASE_GAP]}
	result, state = _verify(tmp_path, verdict, env_extra={"MERGE_SHA": RELEASE_MERGE_SHA})
	assert result.returncode == 0
	assert state["created"] == []
	assert not any(len(call) > 1 and call[1].startswith("search/issues?") and "is%3Aopen" not in call[1] for call in state["calls"])
	assert not any("issues?labels=ai:operator-step" in " ".join(call) for call in state["calls"])
	assert "ACTIVATION_VERIFY mode=pr item=42 op=release_pending_gaps count=1 rerouted=0 outcome=left_to_release" in result.stdout
	assert "op=in_flight_gaps" not in result.stdout
	assert "ACTIVATION_VERIFY mode=pr item=42 verdict=DORMANT code_gaps=1 operator_gaps=0 outcome=posted" in result.stdout
	body = state["comments"][-1]["body"]
	assert "- [code] Consumers get the new wrapper (ships with the next `@stable` release; the promote cycle does this)" in body
	assert body.endswith("<!-- ai:activation:v1 verdict=DORMANT source=pr-42 -->")
	gap = _normalised_verdict(tmp_path)["gaps"][0]
	# The script's own merge commit replaces the model's value.
	assert gap["dormant_until"] == f"@stable contains {RELEASE_MERGE_SHA}"
	assert gap["release_pending"] is True and gap["rerouted"] is False and gap["kind"] == "code"


def test_operator_gap_with_release_condition_is_rerouted_to_code(tmp_path: Path) -> None:
	verdict = json.loads(json.dumps(DORMANT))
	verdict["gaps"].append({"kind": "operator", "title": "Tag stable", "evidence": "promote-main-to-stable.yml",
		"fix": "Run the promote workflow", "dormant_until": "stable contains the merge", "open_pr": 91})
	result, state = _verify(tmp_path, verdict, env_extra={"MERGE_SHA": RELEASE_MERGE_SHA}, open_prs=[OPEN_PR_91])
	assert result.returncode == 0
	assert "op=release_pending_gaps count=1 rerouted=1 outcome=left_to_release" in result.stdout
	assert "op=in_flight_gaps" not in result.stdout
	assert "code_gaps=2 operator_gaps=1 outcome=posted" in result.stdout
	entry = next(comment for comment in state["comments"] if comment["body"].startswith("<!-- ai:operator-step:entry key=pr-42 -->"))
	assert "Set NIGHTLY_REPORT_ENABLED" in entry["body"] and "Tag stable" not in entry["body"]
	fix_issue = _fix_issues(state)[0]
	assert "README lacks the new variable" in fix_issue["body"] and "Tag stable" not in fix_issue["body"]
	body = state["comments"][-1]["body"]
	assert "- [code] Tag stable (ships with the next `@stable` release; the promote cycle does this)" in body
	assert "fix in progress" not in body
	gap = _normalised_verdict(tmp_path)["gaps"][2]
	assert gap["kind"] == "code" and gap["rerouted"] is True and gap["release_pending"] is True
	assert gap["open_pr"] is None and gap["dormant_until"] == f"@stable contains {RELEASE_MERGE_SHA}"


def test_release_gap_without_a_valid_merge_commit_keeps_its_condition(tmp_path: Path) -> None:
	verdict = {"verdict": "DORMANT", "trigger": "push", "summary": "s", "gaps": [RELEASE_GAP]}
	result, state = _verify(tmp_path, verdict, env_extra={"MERGE_SHA": "not-a-sha"})
	assert result.returncode == 0 and state["created"] == []
	assert _normalised_verdict(tmp_path)["gaps"][0]["dormant_until"] == "@stable contains 1234567"


def test_ordinary_gaps_are_not_release_pending(tmp_path: Path) -> None:
	result, _ = _verify(tmp_path, DORMANT, env_extra={"MERGE_SHA": RELEASE_MERGE_SHA})
	assert "op=release_pending_gaps" not in result.stdout
	assert all(gap["release_pending"] is False and gap["rerouted"] is False for gap in _normalised_verdict(tmp_path)["gaps"])


# Condition-less release-titled operator gaps follow the resolve classifier
# (_is_release_entry in scripts/operator_step_issue.py), so the "never reaches
# a person" rule does not rest on the model filling in `dormant_until` (issue #9393).
@pytest.mark.parametrize("title", ["Sync the consumer repositories with AI Update Workflows", "Promote main to stable"])
def test_operator_gap_with_release_title_and_no_condition_is_rerouted(tmp_path: Path, title: str) -> None:
	verdict = json.loads(json.dumps(DORMANT))
	verdict["gaps"].append({"kind": "operator", "title": title, "evidence": "promote-main-to-stable.yml", "fix": "Run the workflow"})
	result, state = _verify(tmp_path, verdict, env_extra={"MERGE_SHA": RELEASE_MERGE_SHA})
	assert result.returncode == 0
	assert "op=release_pending_gaps count=1 rerouted=1 outcome=left_to_release" in result.stdout
	assert "code_gaps=2 operator_gaps=1 outcome=posted" in result.stdout
	entry = next(comment for comment in state["comments"] if comment["body"].startswith("<!-- ai:operator-step:entry key=pr-42 -->"))
	assert "Set NIGHTLY_REPORT_ENABLED" in entry["body"] and title not in entry["body"]
	fix_issue = _fix_issues(state)[0]
	assert "README lacks the new variable" in fix_issue["body"] and title not in fix_issue["body"]
	body = state["comments"][-1]["body"]
	assert f"- [code] {title} (ships with the next `@stable` release; the promote cycle does this)" in body
	gap = _normalised_verdict(tmp_path)["gaps"][2]
	assert gap["kind"] == "code" and gap["rerouted"] is True and gap["release_pending"] is True
	assert gap["dormant_until"] == f"@stable contains {RELEASE_MERGE_SHA}"


@pytest.mark.parametrize("gap", [
	{"kind": "operator", "title": "Publish the DEPLOY_TOKEN secret to stable", "evidence": "deploy.yml:3", "fix": "gh secret set DEPLOY_TOKEN"},
	{"kind": "operator", "title": "Sync the DEPLOY_TOKEN secret to the stable environment", "evidence": "deploy.yml:3",
		"fix": "gh secret set DEPLOY_TOKEN --env stable", "dormant_until": "DEPLOY_TOKEN"},
])
def test_operator_gap_naming_a_secret_or_own_condition_stays_operator(tmp_path: Path, gap: dict) -> None:
	verdict = json.loads(json.dumps(DORMANT))
	verdict["gaps"].append(gap)
	result, state = _verify(tmp_path, verdict, env_extra={"MERGE_SHA": RELEASE_MERGE_SHA})
	assert result.returncode == 0
	assert "op=release_pending_gaps" not in result.stdout
	assert "code_gaps=1 operator_gaps=2 outcome=posted" in result.stdout
	entry = next(comment for comment in state["comments"] if comment["body"].startswith("<!-- ai:operator-step:entry key=pr-42 -->"))
	assert "Set NIGHTLY_REPORT_ENABLED" in entry["body"] and gap["title"] in entry["body"]
	normalised = _normalised_verdict(tmp_path)["gaps"][2]
	assert normalised["kind"] == "operator" and normalised["release_pending"] is False and normalised["rerouted"] is False
	assert normalised["dormant_until"] == gap.get("dormant_until", "")


def test_operator_tracker_recheck_failure_still_posts_the_verdict(tmp_path: Path) -> None:
	# operator_step_issue.py upsert exits 3: the entry is posted, only the
	# tracker re-check failed, so the verdict comment must still be written.
	result, state = _verify(tmp_path, DORMANT, env_extra={"FAKE_GH_FAIL_OPERATOR_RECHECK": "1"})
	assert result.returncode == 0
	assert any(comment["body"].startswith("<!-- ai:operator-step:entry key=pr-42 -->") for comment in state["comments"])
	assert "ACTIVATION_VERIFY mode=pr item=42 op=operator_issue outcome=warn reason=tracker_recheck_failed" in result.stdout
	assert "reason=operator_issue_failed" not in result.stdout
	assert state["comments"][-1]["body"].endswith("<!-- ai:activation:v1 verdict=DORMANT source=pr-42 -->")


def test_operator_tracker_recheck_failure_warns_even_when_the_verdict_post_fails(tmp_path: Path) -> None:
	# Exit 3 from upsert, then the verdict comment POST fails too: the
	# unconfirmed-tracker WARNING must be sent before the early return.
	result, state = _verify(tmp_path, DORMANT, env_extra={"FAKE_GH_FAIL_OPERATOR_RECHECK": "1", "FAKE_GH_FAIL_VERDICT_POSTS": "1"})
	assert result.returncode == 0
	assert any(comment["body"].startswith("<!-- ai:operator-step:entry key=pr-42 -->") for comment in state["comments"])
	assert "op=operator_issue outcome=warn reason=tracker_recheck_failed" in result.stdout
	assert "ACTIVATION_VERIFY mode=pr item=42 outcome=skip reason=verdict_comment_failed" in result.stdout
	script = VERIFY.read_text(encoding="utf-8")
	block = script[script.index('reason=verdict_comment_failed"'):]
	block = block[:block.index("return 0")]
	assert '"${activation_operator_unconfirmed}" = "true"' in block and '"WARNING"' in block


def test_operator_entry_records_the_merge_commit(tmp_path: Path) -> None:
	merge_sha = "c" * 40
	result, state = _verify(tmp_path, DORMANT, env_extra={"MERGE_SHA": merge_sha})
	assert result.returncode == 0
	entry = next(comment for comment in state["comments"] if comment["body"].startswith("<!-- ai:operator-step:entry key=pr-42 -->"))
	assert entry["body"].split("\n")[1] == f"<!-- ai:operator-step:source-sha={merge_sha} -->"


def test_operator_entry_without_a_valid_merge_commit_has_no_source_line(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, DORMANT, env_extra={"MERGE_SHA": "not-a-sha"})
	assert result.returncode == 0
	entry = next(comment for comment in state["comments"] if comment["body"].startswith("<!-- ai:operator-step:entry key=pr-42 -->"))
	assert "source-sha" not in entry["body"]


# Plans and raw design drops wait for an explicit order (consumer
# tele-funtoken-msg-scoring#4726): exempt-only merges file nothing.
GAME_GLOBS = "docs/plans/**,docs/game-sources/**,ft.games/templates/Game-pages/**"


@pytest.mark.parametrize(("files", "globs"), [
	(["docs/plans/onboard-a.md", "docs/plans/sub/onboard-b.md"], None),
	(["docs/plans/fixup.md"], ""),
	(["ft.games/templates/Game-pages/boxing/index.html", "ft.games/templates/Game-pages/boxing/assets/a.png"], GAME_GLOBS),
	(["docs/game-sources/boxing.js", "docs/plans/boxing-phase-4.md"], GAME_GLOBS),
	# /deploy-activate activation logs (hylifegroup.com PRs #147/#148) are
	# exempt by default: their runbook lines read as unmet operator steps.
	(["docs/deploy-activation/activation-batch-x.md"], None),
	(["docs/deploy-activation/pr-12.md", "docs/plans/a.md"], None),
	(["docs/deploy-activation/pr-12.md"], ""),
])
def test_exempt_only_pr_is_skipped_without_model_comment_or_fix_issue(tmp_path: Path, files: list, globs: str | None) -> None:
	env_extra = {"FAKE_GH_FILES": json.dumps(files)}
	if globs is not None:
		env_extra["ACTIVATION_VERIFY_EXEMPT_GLOBS"] = globs
	result, state = _verify(tmp_path, DORMANT, env_extra=env_extra)
	assert result.returncode == 0
	assert f"ACTIVATION_VERIFY mode=pr item=42 outcome=skip reason=exempt_paths exempt_files={len(files)}\n" in result.stdout
	assert state["comments"] == [] and state["created"] == []
	assert not any(call[1].startswith("search/") for call in state["calls"] if len(call) > 1)
	assert not (tmp_path / "rt" / "activation_prompt.txt").exists()


def test_custom_globs_replace_the_default(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, {"verdict": "LIVE", "trigger": "push", "summary": "Runs.", "gaps": []},
		env_extra={"FAKE_GH_FILES": '["docs/plans/a.md"]', "ACTIVATION_VERIFY_EXEMPT_GLOBS": "docs/game-sources/**"})
	assert "reason=exempt_paths" not in result.stdout
	assert state["comments"][-1]["body"].endswith("<!-- ai:activation:v1 verdict=LIVE source=pr-42 -->")
	# A set value drops the activation-log pattern as well.
	logs_dir = tmp_path / "deploy-activation-run"
	logs_dir.mkdir()
	result, state = _verify(logs_dir, {"verdict": "LIVE", "trigger": "push", "summary": "Runs.", "gaps": []},
		env_extra={"FAKE_GH_FILES": '["docs/deploy-activation/a.md"]', "ACTIVATION_VERIFY_EXEMPT_GLOBS": "docs/game-sources/**"})
	assert "reason=exempt_paths" not in result.stdout
	assert state["comments"][-1]["body"].endswith("<!-- ai:activation:v1 verdict=LIVE source=pr-42 -->")


@pytest.mark.parametrize("files", [
	["docs/plans"],
	["docs/plans.md"],
	["src/docs/plans/a.md"],
	["ft.games/templates/Game-pages-old/a.html"],
])
def test_near_miss_paths_are_not_exempt(tmp_path: Path, files: list) -> None:
	result, state = _verify(tmp_path, {"verdict": "LIVE", "trigger": "push", "summary": "Runs.", "gaps": []},
		env_extra={"FAKE_GH_FILES": json.dumps(files), "ACTIVATION_VERIFY_EXEMPT_GLOBS": GAME_GLOBS})
	assert "reason=exempt_paths" not in result.stdout
	assert _context(tmp_path)["changed_files"] == files
	assert "exempt_changed_files" not in _context(tmp_path)


@pytest.mark.parametrize("files", [
	["docs/deploy-activation"],
	["docs/deploy-activation.md"],
	["src/docs/deploy-activation/a.md"],
])
def test_near_miss_deploy_activation_paths_are_not_exempt_by_default(tmp_path: Path, files: list) -> None:
	result, state = _verify(tmp_path, {"verdict": "LIVE", "trigger": "push", "summary": "Runs.", "gaps": []},
		env_extra={"FAKE_GH_FILES": json.dumps(files)})
	assert "reason=exempt_paths" not in result.stdout
	assert _context(tmp_path)["changed_files"] == files
	assert "exempt_changed_files" not in _context(tmp_path)


def test_mixed_deploy_activation_pr_is_verified_on_its_other_files_only(tmp_path: Path) -> None:
	files = ["docs/deploy-activation/pr-1.md", "src/app.ts"]
	result, state = _verify(tmp_path, DORMANT, env_extra={"FAKE_GH_FILES": json.dumps(files)})
	assert "reason=exempt_paths" not in result.stdout
	context = _context(tmp_path)
	assert context["changed_files"] == ["src/app.ts"]
	assert context["exempt_changed_files"] == ["docs/deploy-activation/pr-1.md"]
	assert state["comments"][-1]["body"].endswith("<!-- ai:activation:v1 verdict=DORMANT source=pr-42 -->")


def test_mixed_pr_is_verified_on_its_other_files_only(tmp_path: Path) -> None:
	files = ["docs/plans/boxing.md", "ft.games/templates/Game-pages/boxing/index.html", "src/games/boxing.ts"]
	result, state = _verify(tmp_path, DORMANT, env_extra={"FAKE_GH_FILES": json.dumps(files), "ACTIVATION_VERIFY_EXEMPT_GLOBS": GAME_GLOBS})
	assert "reason=exempt_paths" not in result.stdout
	context = _context(tmp_path)
	assert context["changed_files"] == ["src/games/boxing.ts"]
	assert context["exempt_changed_files"] == ["docs/plans/boxing.md", "ft.games/templates/Game-pages/boxing/index.html"]
	assert "exempt_changed_files" in (tmp_path / "rt" / "activation_prompt.txt").read_text(encoding="utf-8")
	# The verdict and the code-gap fix issue still follow, as for any code merge.
	assert state["created"][0]["body"].startswith("<!-- ai:activation-fix:v1 source=pr-42 -->")
	assert state["comments"][-1]["body"].endswith("<!-- ai:activation:v1 verdict=DORMANT source=pr-42 -->")


def test_non_exempt_pr_is_verified_unchanged(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, DORMANT, env_extra={"FAKE_GH_FILES": '["src/app.ts", "README.md"]'})
	assert "ACTIVATION_VERIFY mode=pr item=42 verdict=DORMANT code_gaps=1 operator_gaps=1 outcome=posted" in result.stdout
	context = _context(tmp_path)
	assert context["changed_files"] == ["src/app.ts", "README.md"]
	assert "exempt_changed_files" not in context
	assert state["created"][0]["title"] == "Activation gaps after PR #42"


def test_skip_label_skips_before_any_github_call(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, DORMANT, env_extra={"PR_LABELS": '["ai:implementing", "ai:skip-activation-verify"]'})
	assert result.returncode == 0
	assert "ACTIVATION_VERIFY mode=pr item=42 outcome=skip reason=skip_label\n" in result.stdout
	assert state["calls"] == [] and state["comments"] == [] and state["created"] == []


@pytest.mark.parametrize("labels", ['["ai:skip-activation-verify-x"]', '"ai:skip-activation-verify"', "not json", "[]", ""])
def test_other_or_malformed_labels_do_not_skip(tmp_path: Path, labels: str) -> None:
	result, state = _verify(tmp_path, {"verdict": "LIVE", "trigger": "push", "summary": "Runs.", "gaps": []}, env_extra={"PR_LABELS": labels})
	assert "reason=skip_label" not in result.stdout
	assert state["comments"][-1]["body"].endswith("<!-- ai:activation:v1 verdict=LIVE source=pr-42 -->")


def test_exempt_rules_do_not_apply_to_project_mode(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, {"verdict": "LIVE", "trigger": "cron", "summary": "Running.", "gaps": []}, mode="project",
		env_extra={"TRACKING_NUM": "5", "PROJECT_TITLE": "p", "PROJECT_BODY": "b", "FINAL_PR": "", "PROJECT_FILES_JSON": '["docs/plans/a.md"]',
			"PR_LABELS": '["ai:skip-activation-verify"]'})
	assert "reason=exempt_paths" not in result.stdout and "reason=skip_label" not in result.stdout
	assert state["comments"][-1]["endpoint"] == "repos/o/r/issues/5/comments"


def test_status_workflow_wires_exempt_globs_and_skip_label() -> None:
	workflow = yaml.safe_load(STATUS.read_text(encoding="utf-8"))
	job = workflow["jobs"]["activation-verify"]
	assert "!contains(github.event.pull_request.labels.*.name, 'ai:skip-activation-verify')" in job["if"]
	verify_env = next(step for step in job["steps"] if step["name"] == "Verify activation")["env"]
	assert verify_env["PR_LABELS"] == "${{ toJSON(github.event.pull_request.labels.*.name) }}"
	assert verify_env["ACTIVATION_VERIFY_EXEMPT_GLOBS"] == "${{ vars.ACTIVATION_VERIFY_EXEMPT_GLOBS || 'docs/plans/**,docs/deploy-activation/**' }}"
	contract = json.loads((ROOT / ".github/ai/label_contract.v1.json").read_text(encoding="utf-8"))
	assert "ai:skip-activation-verify" in contract["labels"]


def test_prompt_never_turns_exempt_files_into_gaps() -> None:
	for rel in ("prompts/mode-activation-verify.txt", "prompts/_templates/mode-activation-verify.txt"):
		prompt = (ROOT / rel).read_text(encoding="utf-8")
		assert "`exempt_changed_files`" in prompt, rel
		assert "never report a gap asking to implement, build or ship them" in prompt, rel


# --- Code gaps an open pull request already fixes (tele-funtoken-msg-scoring#4992) ---

OPEN_PR_91 = {"number": 91, "title": "Add the NIGHTLY_REPORT_ENABLED row to README", "head": {"ref": "claude/readme-row", "repo": {"full_name": "o/r"}}, "draft": False, "body": "Adds the row.", "author_association": "OWNER", "user": {"login": "owner"}}


def _tagged(open_pr: object) -> dict:
	tagged = json.loads(json.dumps(DORMANT))
	tagged["gaps"][0]["open_pr"] = open_pr
	return tagged


def _fix_issues(state: dict) -> list:
	return [created for created in state["created"] if created.get("title", "").startswith("Activation gaps after")]


def test_open_prs_reach_model_context(tmp_path: Path) -> None:
	long_body = dict(OPEN_PR_91, body="x" * 4000, title="t" * 400)
	result, _ = _verify(tmp_path, LIVE, open_prs=[long_body, {"title": "no number"}])
	assert "outcome=posted" in result.stdout
	listed = _context(tmp_path)["open_pull_requests"]
	assert listed == [{"number": 91, "title": "t" * 200, "head": "claude/readme-row", "draft": False, "body": "x" * 1500}]


def test_gap_fixed_by_an_open_pr_opens_no_fix_issue(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, _tagged(91), open_prs=[OPEN_PR_91])
	assert result.returncode == 0
	assert _fix_issues(state) == []
	assert not any(call[1].startswith("search/issues?") and "is%3Aopen" not in call[1] for call in state["calls"] if len(call) > 1)
	assert "ACTIVATION_VERIFY mode=pr item=42 op=in_flight_gaps count=1 prs=91 outcome=left_to_open_prs" in result.stdout
	verdict_comment = state["comments"][-1]
	assert "- [code] README lacks the new variable (fix in progress in open PR #91)" in verdict_comment["body"]
	assert verdict_comment["body"].endswith("<!-- ai:activation:v1 verdict=DORMANT source=pr-42 -->")
	# The operator step is still recorded.
	assert any(created.get("title") == "Operator steps waiting" for created in state["created"])


@pytest.mark.parametrize("open_pr", [999, "91", 91.0, True, None])
def test_open_pr_tag_outside_the_list_is_ignored(tmp_path: Path, open_pr: object) -> None:
	result, state = _verify(tmp_path, _tagged(open_pr), open_prs=[OPEN_PR_91])
	assert "op=in_flight_gaps" not in result.stdout
	fix_issue = _fix_issues(state)[0]
	assert "README lacks the new variable" in fix_issue["body"]
	assert "fix in progress" not in state["comments"][-1]["body"]


def test_open_pr_tag_on_an_operator_gap_is_ignored(tmp_path: Path) -> None:
	tagged = json.loads(json.dumps(DORMANT))
	tagged["gaps"][1]["open_pr"] = 91
	_, state = _verify(tmp_path, tagged, open_prs=[OPEN_PR_91])
	assert "fix in progress" not in state["comments"][-1]["body"]
	assert len(_fix_issues(state)) == 1


def test_only_untagged_code_gaps_go_into_the_fix_issue(tmp_path: Path) -> None:
	mixed = json.loads(json.dumps(DORMANT))
	mixed["gaps"][0]["open_pr"] = 91
	mixed["gaps"].append({"kind": "code", "title": "Workflow input misnamed", "evidence": "nightly.yml:3", "fix": "Rename the input"})
	result, state = _verify(tmp_path, mixed, open_prs=[OPEN_PR_91])
	fix_issue = _fix_issues(state)[0]
	assert "Workflow input misnamed" in fix_issue["body"]
	assert "README lacks the new variable" not in fix_issue["body"]
	assert "op=in_flight_gaps count=1 prs=91" in result.stdout
	assert "code_gaps=2 operator_gaps=1 outcome=posted" in result.stdout


@pytest.mark.parametrize("override", [
	{"author_association": "NONE", "user": {"login": "outsider"}},
	{"head": {"ref": "claude/readme-row", "repo": {"full_name": "fork/r"}}},
	{"head": {"ref": "claude/readme-row", "repo": None}},
])
def test_untrusted_or_fork_open_prs_are_not_listed(tmp_path: Path, override: dict) -> None:
	untrusted = dict(OPEN_PR_91, **override)
	_, state = _verify(tmp_path, _tagged(91), open_prs=[untrusted])
	assert _context(tmp_path)["open_pull_requests"] == []
	assert len(_fix_issues(state)) == 1
	assert "fix in progress" not in state["comments"][-1]["body"]


def test_bot_authored_open_pr_is_listed(tmp_path: Path) -> None:
	bot_pr = dict(OPEN_PR_91, author_association="NONE", user={"login": "github-actions[bot]"})
	_verify(tmp_path, LIVE, open_prs=[bot_pr])
	assert [item["number"] for item in _context(tmp_path)["open_pull_requests"]] == [91]


def test_open_pr_lookup_failure_fails_open(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, _tagged(91), open_prs=[OPEN_PR_91], env_extra={"FAKE_GH_FAIL_OPEN_PRS": "1"})
	assert "ACTIVATION_VERIFY open_pull_requests unavailable reason=lookup_failed" in result.stderr
	assert _context(tmp_path)["open_pull_requests"] == []
	assert len(_fix_issues(state)) == 1
	assert "fix in progress" not in state["comments"][-1]["body"]


def test_open_pr_response_that_does_not_parse_fails_open(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, _tagged(91), open_prs=[OPEN_PR_91], env_extra={"FAKE_GH_OPEN_PRS_RAW": '{"message": "not a list"}'})
	assert "ACTIVATION_VERIFY open_pull_requests unavailable reason=parse_failed" in result.stderr
	assert "reason=lookup_failed" not in result.stderr
	assert _context(tmp_path)["open_pull_requests"] == []
	assert len(_fix_issues(state)) == 1
	assert "fix in progress" not in state["comments"][-1]["body"]


def test_prompt_explains_open_pr_tagging() -> None:
	for rel in ("prompts/mode-activation-verify.txt", "prompts/_templates/mode-activation-verify.txt"):
		prompt = (ROOT / rel).read_text(encoding="utf-8")
		assert "`open_pull_requests` lists this repository's open, unmerged pull requests" in prompt, rel
		assert '"open_pr": <optional, code gaps only:' in prompt, rel
		assert "when unsure, leave it out" in prompt, rel


# --- Marker-aware write reconciliation (CONSIST-001, workflow-optimization-2026-10-08) ---

LIVE_MARKER = "<!-- ai:activation:v1 verdict=LIVE source=pr-42 -->"


def _verdict_posts(state: dict) -> list:
	return [call for call in state["calls"] if len(call) > 2 and call[1] == "repos/o/r/issues/7/comments" and "-f" in call]


def _fix_creates(state: dict) -> list:
	return [call for call in state["calls"] if len(call) > 1 and call[1] == "repos/o/r/issues" and "title=Activation gaps after PR #42" in call]


def _fix_searches(state: dict) -> list:
	# The per-source fix-issue searches; the gap-dedup open-fix listing (issue #10640) is counted apart.
	return [call for call in state["calls"] if len(call) > 1 and call[1].startswith("search/issues?") and "is%3Aopen" not in call[1]]


def test_verdict_comment_ambiguous_failure_reconciles_trusted_marker(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, LIVE, env_extra={"FAKE_GH_COMMENT_POST_LANDS_THEN_FAILS": "1"})
	assert result.returncode == 0
	assert len(_verdict_posts(state)) == 1
	assert "ACTIVATION_VERIFY mode=pr item=42 outcome=verdict_comment_reconciled" in result.stdout
	assert "op=verdict_comment_retry" not in result.stdout
	assert "verdict=LIVE code_gaps=0 operator_gaps=0 outcome=posted" in result.stdout
	assert "reason=verdict_comment_failed" not in result.stdout
	assert len(state["comments"]) == 1 and state["comments"][0]["body"].endswith(LIVE_MARKER)


@pytest.mark.parametrize(("failures", "posted"), [(1, True), (2, False)])
def test_verdict_comment_failure_without_marker_retries_once(tmp_path: Path, failures: int, posted: bool) -> None:
	result, state = _verify(tmp_path, LIVE, env_extra={"FAKE_GH_FAIL_COMMENT_POSTS": str(failures)})
	assert result.returncode == 0
	assert len(_verdict_posts(state)) == 2
	assert "ACTIVATION_VERIFY mode=pr item=42 op=verdict_comment_retry" in result.stdout
	assert "verdict_comment_reconciled" not in result.stdout
	if posted:
		assert "outcome=posted" in result.stdout
		assert len(state["comments"]) == 1 and state["comments"][0]["body"].endswith(LIVE_MARKER)
	else:
		assert "ACTIVATION_VERIFY mode=pr item=42 outcome=skip reason=verdict_comment_failed" in result.stdout
		assert "Could not post the activation verdict on #7." in result.stdout
		# Issue #11312: no verdict, but an entry asks for a re-run.
		assert not _activation_verdicts(state)
		assert "op=unverified_entry key=activation-unverified-pr-42 outcome=recorded reason=verdict_comment_failed" in result.stdout


def test_verdict_comment_listing_failure_does_not_retry(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, LIVE, env_extra={"FAKE_GH_FAIL_COMMENT_POSTS": "2", "FAKE_GH_FAIL_COMMENT_LIST": "1"})
	assert result.returncode == 0
	assert len(_verdict_posts(state)) == 1
	assert "op=verdict_comment_recheck outcome=lookup_failed" in result.stdout
	assert "op=verdict_comment_retry" not in result.stdout
	assert "ACTIVATION_VERIFY mode=pr item=42 outcome=skip reason=verdict_comment_failed" in result.stdout
	assert state["comments"] == []


def test_fix_issue_create_failure_recheck_finds_marker_and_posts_verdict(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, DORMANT, env_extra={"FAKE_GH_FIX_CREATE_LANDS_THEN_FAILS": "1"})
	assert result.returncode == 0
	assert len(_fix_searches(state)) == 2
	assert len(_fix_creates(state)) == 1
	assert "ACTIVATION_VERIFY mode=pr item=42 outcome=fix_issue_reused reason=create_failed_recheck" in result.stdout
	assert "fix_issue_failed" not in result.stdout
	assert state["comments"][-1]["body"].endswith("<!-- ai:activation:v1 verdict=DORMANT source=pr-42 -->")
	assert "verdict=DORMANT code_gaps=1 operator_gaps=1 outcome=posted" in result.stdout


def test_fix_issue_create_failure_recheck_miss_never_retries_create(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, DORMANT, env_extra={"FAKE_GH_FAIL_CREATE": "1"})
	assert result.returncode == 0
	assert len(_fix_searches(state)) == 2
	assert len(_fix_creates(state)) == 1
	assert "ACTIVATION_VERIFY mode=pr item=42 outcome=skip reason=fix_issue_failed" in result.stdout
	assert "Could not open the activation-fix issue for pr-42." in result.stdout
	assert "create_failed_recheck" not in result.stdout
	assert state["comments"] == []


def test_untrusted_verdict_marker_comment_is_ignored(tmp_path: Path) -> None:
	extra = [
		{"endpoint": "repos/o/r/issues/7/comments", "body": f"Copied.\n\n{LIVE_MARKER}", "author_association": "NONE", "user": {"login": "outsider"}},
		{"endpoint": "repos/o/r/issues/7/comments", "body": f"Quoting {LIVE_MARKER} here.\n\nThanks", "author_association": "OWNER", "user": {"login": "owner"}},
	]
	result, state = _verify(tmp_path, LIVE, env_extra={"FAKE_GH_FAIL_COMMENT_POSTS": "1", "FAKE_GH_EXTRA_COMMENTS": json.dumps(extra)})
	assert result.returncode == 0
	assert len(_verdict_posts(state)) == 2
	assert "verdict_comment_reconciled" not in result.stdout
	assert "op=verdict_comment_retry" in result.stdout
	assert len(state["comments"]) == 1 and state["comments"][0]["body"].endswith(LIVE_MARKER)


def test_trusted_crlf_verdict_marker_reconciles(tmp_path: Path) -> None:
	extra = [{"endpoint": "repos/o/r/issues/7/comments", "body": f"## Activation: LIVE\r\n\r\n{LIVE_MARKER}\r\n", "user": {"login": "github-actions[bot]"}}]
	result, state = _verify(tmp_path, LIVE, env_extra={"FAKE_GH_FAIL_COMMENT_POSTS": "1", "FAKE_GH_EXTRA_COMMENTS": json.dumps(extra)})
	assert result.returncode == 0
	assert "outcome=verdict_comment_reconciled" in result.stdout
	assert len(_verdict_posts(state)) == 1 and state["comments"] == []


# --- Gap dedup: one open activation-fix issue per gap, not per merged PR (issue #10640) ---

GAP_CUTOVER = {"kind": "code", "title": "Record the opBNB cutover", "evidence": "docs/runbooks/opbnb-runbook.md:12",
	"fix": "Replace OPBNB_BASE_CUTOVER_RECORD_UNSET_OPERATOR_STEP with the cutover record"}
GAP_INPUT = {"kind": "code", "title": "Workflow input misnamed", "evidence": "nightly.yml:3", "fix": "Rename the input"}
FIX_FIRST_LINE_RE = re.compile(r"^<!-- ai:activation-fix:v1 source=(pr|project)-[0-9]+ -->$")
GAP_KEYS_LINE_RE = re.compile(r"^<!-- ai:activation-gaps:v1 keys=[tpr][0-9a-f]{12}(,[tpr][0-9a-f]{12})* -->$")
LEGACY_CUTOVER_BODY = (
	"<!-- ai:activation-fix:v1 source=pr-30 -->\n## Activation gaps\n\nActivation verification of PR #30 found these gaps that code "
	"in this repository can close. Close each one with the smallest change; do not change unrelated behaviour.\n\n"
	"- **Record the opBNB cutover**\n  Evidence: docs/runbooks/opbnb-runbook.md:12\n"
	"  Fix: Replace OPBNB_BASE_CUTOVER_RECORD_UNSET_OPERATOR_STEP with the cutover record"
)


def _gap_verdict(*gaps: dict) -> dict:
	return {"verdict": "DORMANT", "trigger": "push", "summary": "Waits on a record.", "gaps": [dict(gap) for gap in gaps]}


def _open_fix_item(number: int, issue_body: str, **override) -> dict:
	item = {"number": number, "state": "open", "body": issue_body, "author_association": "OWNER", "user": {"login": "owner"}}
	item.update(override)
	return item


def _open_fix_search(*items: dict) -> dict:
	return {"total_count": len(items), "items": list(items)}


def _open_fix_searches(state: dict) -> list:
	return [call for call in state["calls"] if len(call) > 1 and call[1].startswith("search/issues?") and "is%3Aopen" in call[1]]


def _notes(state: dict, number: int) -> list:
	return [comment for comment in state["comments"] if comment["endpoint"] == f"repos/o/r/issues/{number}/comments"]


def _first_fix_body(tmp_path: Path, *gaps: dict) -> str:
	first = tmp_path / "first"
	first.mkdir()
	_, state = _verify(first, _gap_verdict(*gaps))
	return _fix_issues(state)[0]["body"]


def test_same_gap_in_two_consecutive_prs_opens_one_issue_and_one_note(tmp_path: Path) -> None:
	first_body = _first_fix_body(tmp_path, GAP_CUTOVER)
	second = tmp_path / "second"
	second.mkdir()
	result, state = _verify(second, _gap_verdict(GAP_CUTOVER), env_extra={"PR_NUMBER": "43"},
		open_fix_search=_open_fix_search(_open_fix_item(901, first_body)))
	assert result.returncode == 0
	assert _fix_issues(state) == []
	assert _fix_searches(state) == []
	assert len(_open_fix_searches(state)) == 1
	assert "ACTIVATION_VERIFY mode=pr item=43 op=gap_dedup held=1 new=0 issue=901" in result.stdout
	assert "ACTIVATION_VERIFY mode=pr item=43 outcome=fix_issue_reused reason=gap_already_open issue=901" in result.stdout
	assert "op=gap_note issue=901 outcome=posted" in result.stdout
	notes = _notes(state, 901)
	assert len(notes) == 1
	assert notes[0]["body"] == "Also found after PR #43 (merge commit unknown):\n- Record the opBNB cutover\n\n<!-- ai:activation-gap-seen:v1 source=pr-43 -->"
	verdict_comment = state["comments"][-1]
	assert "- [code] Record the opBNB cutover (already tracked in #901)" in verdict_comment["body"]
	assert verdict_comment["body"].endswith("<!-- ai:activation:v1 verdict=DORMANT source=pr-43 -->")
	assert _context(second)["open_activation_fix_gaps"] == [{"issue": 901, "titles": ["Record the opBNB cutover"]}]


def test_held_and_new_gaps_split_between_note_and_new_issue(tmp_path: Path) -> None:
	first_body = _first_fix_body(tmp_path, GAP_CUTOVER)
	second = tmp_path / "second"
	second.mkdir()
	result, state = _verify(second, _gap_verdict(GAP_CUTOVER, GAP_INPUT), env_extra={"PR_NUMBER": "43"},
		open_fix_search=_open_fix_search(_open_fix_item(876, first_body)))
	fix_issue = _fix_issues(state)
	assert len(fix_issue) == 1
	assert fix_issue[0]["title"] == "Activation gaps after PR #43"
	body_lines = fix_issue[0]["body"].split("\n")
	assert body_lines[0] == "<!-- ai:activation-fix:v1 source=pr-43 -->"
	assert GAP_KEYS_LINE_RE.match(body_lines[1])
	assert "Workflow input misnamed" in fix_issue[0]["body"]
	assert "Record the opBNB cutover" not in fix_issue[0]["body"]
	assert len(_fix_searches(state)) == 1
	assert "ACTIVATION_VERIFY mode=pr item=43 op=gap_dedup held=1 new=1 issue=901" in result.stdout
	notes = _notes(state, 876)
	assert len(notes) == 1 and "- Record the opBNB cutover" in notes[0]["body"] and "Workflow input misnamed" not in notes[0]["body"]
	verdict_body = state["comments"][-1]["body"]
	assert "- [code] Record the opBNB cutover (already tracked in #876)" in verdict_body
	assert "- [code] Workflow input misnamed\n" in verdict_body


def test_rerun_of_same_source_posts_no_second_note(tmp_path: Path) -> None:
	earlier_note = [{"endpoint": "repos/o/r/issues/876/comments", "author_association": "OWNER", "user": {"login": "owner"},
		"body": "Also found after PR #42 (merge commit unknown):\n- Record the opBNB cutover\n\n<!-- ai:activation-gap-seen:v1 source=pr-42 -->"}]
	result, state = _verify(tmp_path, _gap_verdict(GAP_CUTOVER), env_extra={"FAKE_GH_EXTRA_COMMENTS": json.dumps(earlier_note)},
		open_fix_search=_open_fix_search(_open_fix_item(876, LEGACY_CUTOVER_BODY)))
	assert result.returncode == 0
	assert _notes(state, 876) == []
	assert "op=gap_note issue=876 outcome=already_posted" in result.stdout
	assert _fix_issues(state) == []
	assert state["comments"][-1]["body"].endswith("<!-- ai:activation:v1 verdict=DORMANT source=pr-42 -->")


def test_note_listing_failure_skips_the_note_but_posts_the_verdict(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, _gap_verdict(GAP_CUTOVER), env_extra={"FAKE_GH_FAIL_COMMENT_LIST": "1"},
		open_fix_search=_open_fix_search(_open_fix_item(876, LEGACY_CUTOVER_BODY)))
	assert "op=gap_note issue=876 outcome=lookup_failed" in result.stdout
	assert _notes(state, 876) == []
	assert "outcome=posted" in result.stdout


@pytest.mark.parametrize("override", [
	{"state": "closed"},
	{"author_association": "NONE", "user": {"login": "outsider"}},
	{"body": "Quoting " + LEGACY_CUTOVER_BODY},
	{"pull_request": {"url": "u"}},
])
def test_closed_fix_issue_does_not_hold_its_gaps(tmp_path: Path, override: dict) -> None:
	result, state = _verify(tmp_path, _gap_verdict(GAP_CUTOVER),
		open_fix_search=_open_fix_search(_open_fix_item(876, LEGACY_CUTOVER_BODY, **override)))
	fix_issue = _fix_issues(state)
	assert len(fix_issue) == 1 and "Record the opBNB cutover" in fix_issue[0]["body"]
	assert _notes(state, 876) == []
	assert "already tracked" not in state["comments"][-1]["body"]
	assert "op=gap_dedup held=0 new=1 issue=901" in result.stdout
	assert _context(tmp_path)["open_activation_fix_gaps"] == []


def test_gap_dedup_disabled_keeps_per_source_behaviour(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, _gap_verdict(GAP_CUTOVER), env_extra={"ACTIVATION_GAP_DEDUP_ENABLED": "false"},
		open_fix_search=_open_fix_search(_open_fix_item(876, LEGACY_CUTOVER_BODY)))
	assert _open_fix_searches(state) == []
	assert len(_fix_searches(state)) == 1
	fix_issue = _fix_issues(state)
	assert len(fix_issue) == 1
	assert fix_issue[0]["body"].split("\n")[:2] == ["<!-- ai:activation-fix:v1 source=pr-42 -->", "## Activation gaps"]
	assert _notes(state, 876) == []
	assert "op=gap_dedup" not in result.stdout
	assert "open_activation_fix_gaps" not in _context(tmp_path)
	assert "already tracked" not in state["comments"][-1]["body"]


def test_fix_issue_first_line_marker_unchanged_with_gap_keys(tmp_path: Path) -> None:
	body = _first_fix_body(tmp_path, GAP_CUTOVER, GAP_INPUT)
	lines = body.split("\n")
	assert lines[0] == "<!-- ai:activation-fix:v1 source=pr-42 -->"
	assert FIX_FIRST_LINE_RE.match(lines[0])
	assert GAP_KEYS_LINE_RE.match(lines[1])
	assert lines[2] == "## Activation gaps"
	# The merge of this fix issue is graded, but opens no fix issue (issue #11312).
	merge = tmp_path / "merge"
	merge.mkdir()
	result, state = _verify(merge, _gap_verdict(GAP_CUTOVER), linked={"number": 7, "title": "t", "body": body, "author_association": "OWNER"})
	assert "outcome=fix_merge_operator_only reason=activation_fix_merge" in result.stdout
	# Issue #12564: the code gaps go to a fix-gaps operator-step entry (which
	# may create the tracker), never to a new activation-fix issue.
	assert not any(str(created.get("title", "")).startswith("Activation gaps after") for created in state["created"])
	assert _activation_verdicts(state)[-1]["body"].endswith("source=pr-42 -->")


def test_legacy_fix_issue_without_keys_marker_holds_its_gaps(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, _gap_verdict(GAP_CUTOVER),
		open_fix_search=_open_fix_search(_open_fix_item(876, LEGACY_CUTOVER_BODY.replace("\n", "\r\n"))))
	assert _fix_issues(state) == []
	assert "outcome=fix_issue_reused reason=gap_already_open issue=876" in result.stdout
	assert len(_notes(state, 876)) == 1


def test_reworded_gap_naming_the_same_placeholder_is_held(tmp_path: Path) -> None:
	reworded = dict(GAP_CUTOVER, title="Write the opBNB to Base cutover record", evidence="issue-931 R6")
	result, state = _verify(tmp_path, _gap_verdict(reworded),
		open_fix_search=_open_fix_search(_open_fix_item(922, LEGACY_CUTOVER_BODY), _open_fix_item(876, LEGACY_CUTOVER_BODY.replace("pr-30", "pr-29"))))
	assert _fix_issues(state) == []
	# The oldest open copy holds the gap.
	assert "op=gap_dedup held=1 new=0 issue=876" in result.stdout
	assert len(_notes(state, 876)) == 1 and _notes(state, 922) == []


def test_open_fix_issue_from_the_same_source_is_reused_without_notes(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, _gap_verdict(GAP_CUTOVER),
		open_fix_search=_open_fix_search(_open_fix_item(876, LEGACY_CUTOVER_BODY.replace("pr-30", "pr-42"))))
	assert _fix_issues(state) == [] and _fix_searches(state) == []
	assert "ACTIVATION_VERIFY mode=pr item=42 outcome=fix_issue_reused" in result.stdout
	assert _notes(state, 876) == []
	assert "already tracked" not in state["comments"][-1]["body"]


def test_same_source_reuse_logs_new_gaps_it_does_not_add(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, _gap_verdict(GAP_CUTOVER, GAP_INPUT),
		open_fix_search=_open_fix_search(_open_fix_item(876, LEGACY_CUTOVER_BODY.replace("pr-30", "pr-42"))))
	assert _fix_issues(state) == [] and _fix_searches(state) == []
	assert "ACTIVATION_VERIFY mode=pr item=42 op=gap_dedup outcome=same_source_reused new=1 issue=876" in result.stdout


def test_same_source_reuse_keeps_gaps_another_issue_holds(tmp_path: Path) -> None:
	other_holder_body = ("<!-- ai:activation-fix:v1 source=pr-30 -->\n## Activation gaps\n\n- **Workflow input misnamed**\n"
		"  Evidence: nightly.yml:3\n  Fix: Rename the input")
	result, state = _verify(tmp_path, _gap_verdict(GAP_CUTOVER, GAP_INPUT),
		open_fix_search=_open_fix_search(_open_fix_item(870, other_holder_body), _open_fix_item(876, LEGACY_CUTOVER_BODY.replace("pr-30", "pr-42"))))
	assert _fix_issues(state) == [] and _fix_searches(state) == []
	assert "ACTIVATION_VERIFY mode=pr item=42 outcome=fix_issue_reused" in result.stdout
	assert len(_notes(state, 870)) == 1 and _notes(state, 876) == []
	verdict_body = state["comments"][-1]["body"]
	assert "- [code] Workflow input misnamed (already tracked in #870)" in verdict_body
	assert "- [code] Record the opBNB cutover\n" in verdict_body


def test_failed_new_gap_issue_logs_skipped_notes(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, _gap_verdict(GAP_CUTOVER, GAP_INPUT), env_extra={"FAKE_GH_FAIL_CREATE": "1"},
		open_fix_search=_open_fix_search(_open_fix_item(876, LEGACY_CUTOVER_BODY)))
	assert "ACTIVATION_VERIFY mode=pr item=42 outcome=skip reason=fix_issue_failed" in result.stdout
	assert "ACTIVATION_VERIFY mode=pr item=42 op=gap_note outcome=skipped reason=fix_issue_failed held=1" in result.stdout
	assert _notes(state, 876) == []


@pytest.mark.parametrize(("env_extra", "open_fix_search", "reason"), [
	({"FAKE_GH_FAIL_OPEN_FIX_SEARCH": "1"}, None, "lookup_failed"),
	({}, {"total_count": 101, "items": []}, "truncated"),
	({}, {"items": "x"}, "parse_failed"),
	({}, {"total_count": 1, "incomplete_results": True, "items": [_open_fix_item(876, LEGACY_CUTOVER_BODY)]}, "truncated"),
])
def test_open_fix_listing_failure_falls_back_to_per_source(tmp_path: Path, env_extra: dict, open_fix_search: dict | None, reason: str) -> None:
	result, state = _verify(tmp_path, _gap_verdict(GAP_CUTOVER), env_extra=env_extra, open_fix_search=open_fix_search)
	assert f"ACTIVATION_VERIFY open_activation_fix_gaps unavailable reason={reason}" in result.stderr
	assert _context(tmp_path)["open_activation_fix_gaps"] == []
	fix_issue = _fix_issues(state)
	assert len(fix_issue) == 1
	assert fix_issue[0]["body"].split("\n")[:2] == ["<!-- ai:activation-fix:v1 source=pr-42 -->", "## Activation gaps"]
	assert "op=gap_dedup" not in result.stdout


def test_shared_runbook_path_alone_does_not_hold_an_unrelated_gap(tmp_path: Path) -> None:
	# The holder issue tracks "Runbook step 7 missing" on the same runbook path.
	holder_body = ("<!-- ai:activation-fix:v1 source=pr-30 -->\n## Activation gaps\n\n- **Runbook step 7 missing**\n"
		"  Evidence: docs/runbooks/ops-runbook.md:7\n  Fix: Add step 7")
	unrelated = {"kind": "code", "title": "Runbook rollback section stale", "evidence": "docs/runbooks/ops-runbook.md:40", "fix": "Update rollback"}
	result, state = _verify(tmp_path, _gap_verdict(unrelated), open_fix_search=_open_fix_search(_open_fix_item(876, holder_body)))
	fix_issue = _fix_issues(state)
	assert len(fix_issue) == 1 and "Runbook rollback section stale" in fix_issue[0]["body"]
	assert _notes(state, 876) == []
	assert "op=gap_dedup held=0 new=1" in result.stdout
	assert "already tracked" not in state["comments"][-1]["body"]


def test_holder_beyond_the_first_fifty_open_fix_issues_still_holds_its_gap(tmp_path: Path) -> None:
	fillers = [_open_fix_item(100 + index, f"<!-- ai:activation-fix:v1 source=pr-{100 + index} -->\n## Activation gaps\n\n- **Other gap {index}**\n  Evidence: e\n  Fix: f")
		for index in range(59)]
	result, state = _verify(tmp_path, _gap_verdict(GAP_CUTOVER),
		open_fix_search=_open_fix_search(*fillers, _open_fix_item(990, LEGACY_CUTOVER_BODY)))
	assert _fix_issues(state) == []
	assert "outcome=fix_issue_reused reason=gap_already_open issue=990" in result.stdout
	assert len(_notes(state, 990)) == 1
	assert len(_context(tmp_path)["open_activation_fix_gaps"]) == 50


def test_workflows_forward_the_gap_dedup_switch() -> None:
	line = "ACTIVATION_GAP_DEDUP_ENABLED: ${{ vars.ACTIVATION_GAP_DEDUP_ENABLED || 'true' }}"
	assert STATUS.read_text(encoding="utf-8").count(line) == 1
	assert POLL.read_text(encoding="utf-8").count(line) == 2


def test_prompt_explains_open_activation_fix_gaps() -> None:
	for rel in ("prompts/mode-activation-verify.txt", "prompts/_templates/mode-activation-verify.txt"):
		prompt = (ROOT / rel).read_text(encoding="utf-8")
		assert "`open_activation_fix_gaps`, when present, lists the gaps that open activation-fix issues already track" in prompt, rel
		assert "reuse that exact title verbatim" in prompt, rel


# Issue #8685: the poller's close_completed_tracking_issue_if_ready cases live in
# tests/orchestrate_tracking_auto_close_cases.py and are collected here, since
# CI runs this file. A name clash would hide a test, so it fails loudly.
def _collect_tracking_auto_close_cases() -> None:
	spec = importlib.util.spec_from_file_location(
		"orchestrate_tracking_auto_close_cases", Path(__file__).resolve().parent / "orchestrate_tracking_auto_close_cases.py",
	)
	cases = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(cases)
	collected = 0
	for case_name in dir(cases):
		if case_name.startswith("test_"):
			assert case_name not in globals(), case_name
			globals()[case_name] = getattr(cases, case_name)
			collected += 1
	# A renamed or emptied cases module must fail loudly, not collect nothing.
	assert collected >= 10, f"only {collected} tracking auto-close cases collected"


_collect_tracking_auto_close_cases()


# --- cross-repo activation gates (issue #11183) ---------------------------------

CROSS_SHA = "d" * 40
CROSS_DEPENDENCY = {
	"caller_file": ".github/workflows/ai-tg-group-pool.yml",
	"caller_job": "pool",
	"callee": {"repo": "shubhodeep1/coding-workflows", "file": "tg_group_pool.yml", "ref": "stable",
		"present_at_ref": False, "present_on_default": True, "default_sha": CROSS_SHA, "fetch": "ok"},
	"interface": {"workflow_call": True, "inputs": [], "outputs": [], "secrets": [], "uploads": []},
	"checks": {"missing_required_inputs": ["run_id"]},
	"external_gates": [],
	"callee_operator_steps": [],
}


def _stub_support(tmp_path: Path, helper_body: str | None) -> Path:
	"""A support dir whose scripts link to the real ones, with a stub cross-repo helper."""
	support = tmp_path / "support"
	(support / "scripts").mkdir(parents=True)
	for entry in (ROOT / "scripts").iterdir():
		if entry.name != "activation_cross_repo.py":
			os.symlink(entry, support / "scripts" / entry.name)
	os.symlink(ROOT / "prompts", support / "prompts")
	if helper_body is not None:
		helper = support / "scripts" / "activation_cross_repo.py"
		helper.write_text(helper_body, encoding="utf-8")
	return support


def _stub_helper(tmp_path: Path, stdout: str, exit_code: int = 0) -> str:
	marker = tmp_path / "stub_ran"
	return (
		"import sys\n"
		f"open({str(marker)!r}, 'w').write(' '.join(sys.argv[1:]))\n"
		f"sys.stdout.write({stdout!r})\n"
		f"sys.exit({exit_code})\n"
	)


def _cross_verify(tmp_path: Path, stdout: str, verdict: dict | None = None, exit_code: int = 0, env_extra: dict | None = None):
	support = _stub_support(tmp_path, _stub_helper(tmp_path, stdout, exit_code))
	env = {"SUPPORT_DIR": str(support)}
	env.update(env_extra or {})
	return _verify(tmp_path, verdict or LIVE, env_extra=env)


def test_cross_repo_dependencies_reach_model_context(tmp_path: Path) -> None:
	stdout = json.dumps({"cross_repo_dependencies": [CROSS_DEPENDENCY], "cross_repo_dependencies_status": "ok"})
	result, state = _cross_verify(tmp_path, stdout)
	assert "outcome=posted" in result.stdout
	context = _context(tmp_path)
	assert context["cross_repo_dependencies"] == [CROSS_DEPENDENCY]
	assert context["cross_repo_dependencies_status"] == "ok"
	ran = (tmp_path / "stub_ran").read_text(encoding="utf-8")
	assert "context --repo o/r" in ran and "--max-callees 5" in ran
	assert json.loads((tmp_path / "rt" / "activation_changed_files.json").read_text(encoding="utf-8")) == ["README.md"]
	assert "cross_repo_dependencies" in (tmp_path / "rt" / "activation_prompt.txt").read_text(encoding="utf-8")


def test_cross_repo_disabled_never_runs_the_helper(tmp_path: Path) -> None:
	stdout = json.dumps({"cross_repo_dependencies": [CROSS_DEPENDENCY], "cross_repo_dependencies_status": "ok"})
	result, _state = _cross_verify(tmp_path, stdout, env_extra={"ACTIVATION_CROSS_REPO_ENABLED": "false"})
	assert "op=cross_repo outcome=skip reason=disabled" in result.stdout
	assert not (tmp_path / "stub_ran").exists()
	assert "cross_repo_dependencies" not in _context(tmp_path)


@pytest.mark.parametrize("stdout, exit_code", [
	("not json", 0),
	("", 1),
	(json.dumps({"cross_repo_dependencies": "x", "cross_repo_dependencies_status": "ok"}), 0),
	(json.dumps({"cross_repo_dependencies": [], "cross_repo_dependencies_status": "none"}), 0),
])
def test_cross_repo_failure_or_none_leaves_context_unchanged(tmp_path: Path, stdout: str, exit_code: int) -> None:
	result, state = _cross_verify(tmp_path, stdout, exit_code=exit_code)
	assert "outcome=posted" in result.stdout
	assert (tmp_path / "stub_ran").exists()
	context = _context(tmp_path)
	assert "cross_repo_dependencies" not in context and "cross_repo_dependencies_status" not in context
	assert context["changed_files"] == ["README.md"]
	if "none" not in stdout:
		assert "cross_repo_dependencies unavailable reason=helper_output_invalid" in result.stderr


def test_cross_repo_helper_missing_is_logged(tmp_path: Path) -> None:
	support = _stub_support(tmp_path, None)
	result, _state = _verify(tmp_path, LIVE, env_extra={"SUPPORT_DIR": str(support)})
	assert "op=cross_repo outcome=skip reason=helper_missing" in result.stdout
	assert "outcome=posted" in result.stdout


def test_real_helper_makes_no_call_without_cross_repo_uses(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, LIVE)
	assert "ACTIVATION_VERIFY op=cross_repo callees=0 api_calls=0 outcome=none" in result.stderr
	assert "cross_repo_dependencies" not in _context(tmp_path)
	assert not any("contents/" in " ".join(call) for call in state["calls"])


def _cross_release_gap(condition: str) -> dict:
	return {"verdict": "DORMANT", "trigger": "cron", "summary": "Waits for the callee release.", "gaps": [
		{"kind": "code", "title": "tg_group_pool.yml is not at @stable yet", "evidence": "ai-tg-group-pool.yml:7",
			"fix": "Nothing to change here.", "dormant_until": condition}]}


def test_trusted_cross_repo_release_condition_is_kept(tmp_path: Path) -> None:
	stdout = json.dumps({"cross_repo_dependencies": [CROSS_DEPENDENCY], "cross_repo_dependencies_status": "ok"})
	verdict = _cross_release_gap(f"@stable contains Shubhodeep1/Coding-Workflows@{CROSS_SHA}")
	result, state = _cross_verify(tmp_path, stdout, verdict=verdict, env_extra={"MERGE_SHA": RELEASE_MERGE_SHA})
	gap = _normalised_verdict(tmp_path)["gaps"][0]
	assert gap["release_pending"] is True and gap["kind"] == "code"
	assert gap["dormant_until"] == f"@stable contains shubhodeep1/coding-workflows@{CROSS_SHA}"
	assert gap["release_repo"] == "shubhodeep1/coding-workflows"
	assert state["created"] == []
	body = state["comments"][-1]["body"]
	assert ("- [code] tg_group_pool.yml is not at @stable yet (ships once shubhodeep1/coding-workflows `@stable` contains "
		+ CROSS_SHA[:12] + "; the promote cycle of that repository does this)") in body


@pytest.mark.parametrize("condition", [
	"@stable contains other/repo@" + "d" * 40,
	"@stable contains shubhodeep1/coding-workflows@" + "e" * 40,
	"@stable contains shubhodeep1/coding-workflows@" + "D" * 40,
])
def test_untrusted_cross_repo_release_condition_is_rewritten(tmp_path: Path, condition: str) -> None:
	stdout = json.dumps({"cross_repo_dependencies": [CROSS_DEPENDENCY], "cross_repo_dependencies_status": "ok"})
	result, state = _cross_verify(tmp_path, stdout, verdict=_cross_release_gap(condition), env_extra={"MERGE_SHA": RELEASE_MERGE_SHA})
	gap = _normalised_verdict(tmp_path)["gaps"][0]
	assert gap["dormant_until"] == f"@stable contains {RELEASE_MERGE_SHA}"
	assert gap["release_repo"] == ""
	assert "(ships with the next `@stable` release; the promote cycle does this)" in state["comments"][-1]["body"]


def test_cross_repo_release_condition_needs_a_callee_absent_at_its_ref(tmp_path: Path) -> None:
	dependency = json.loads(json.dumps(CROSS_DEPENDENCY))
	dependency["callee"]["present_at_ref"] = True
	stdout = json.dumps({"cross_repo_dependencies": [dependency], "cross_repo_dependencies_status": "ok"})
	verdict = _cross_release_gap(f"@stable contains shubhodeep1/coding-workflows@{CROSS_SHA}")
	_cross_verify(tmp_path, stdout, verdict=verdict, env_extra={"MERGE_SHA": RELEASE_MERGE_SHA})
	assert _normalised_verdict(tmp_path)["gaps"][0]["dormant_until"] == f"@stable contains {RELEASE_MERGE_SHA}"


@pytest.mark.parametrize("ref", [CROSS_SHA, "v1", "main"])
def test_cross_repo_release_condition_needs_a_stable_pin(tmp_path: Path, ref: str) -> None:
	dependency = json.loads(json.dumps(CROSS_DEPENDENCY))
	dependency["callee"]["ref"] = ref
	stdout = json.dumps({"cross_repo_dependencies": [dependency], "cross_repo_dependencies_status": "ok"})
	verdict = _cross_release_gap(f"@stable contains shubhodeep1/coding-workflows@{CROSS_SHA}")
	_result, state = _cross_verify(tmp_path, stdout, verdict=verdict, env_extra={"MERGE_SHA": RELEASE_MERGE_SHA})
	gap = _normalised_verdict(tmp_path)["gaps"][0]
	# A release never moves a SHA, tag or branch pin: a normal `code` gap (move the pin).
	assert gap["kind"] == "code" and gap["release_pending"] is False
	assert gap["dormant_until"] == ""
	assert gap["release_repo"] == ""
	assert len(state["created"]) == 1
	assert "ships with the next `@stable` release" not in state["comments"][-1]["body"]


@pytest.mark.parametrize("condition", [
	"@stable contains shubhodeep1/coding-workflows@null",
	"@stable contains shubhodeep1/coding-workflows@<default_sha>",
])
def test_cross_repo_release_condition_without_a_sha_is_a_code_gap(tmp_path: Path, condition: str) -> None:
	# A failed commits read leaves default_sha null; another repository's release
	# is never rewritten to this run's commit.
	dependency = json.loads(json.dumps(CROSS_DEPENDENCY))
	dependency["callee"]["default_sha"] = None
	stdout = json.dumps({"cross_repo_dependencies": [dependency], "cross_repo_dependencies_status": "partial"})
	_result, state = _cross_verify(tmp_path, stdout, verdict=_cross_release_gap(condition), env_extra={"MERGE_SHA": RELEASE_MERGE_SHA})
	gap = _normalised_verdict(tmp_path)["gaps"][0]
	assert gap["kind"] == "code" and gap["release_pending"] is False
	assert gap["dormant_until"] == "" and gap["release_repo"] == ""
	assert len(state["created"]) == 1
	assert "ships with the next `@stable` release" not in state["comments"][-1]["body"]


def test_prompt_explains_cross_repo_dependencies() -> None:
	template = (ROOT / "prompts" / "_templates" / "mode-activation-verify.txt").read_text(encoding="utf-8")
	rendered = (ROOT / "prompts" / "mode-activation-verify.txt").read_text(encoding="utf-8")
	for text in (template, rendered):
		assert "`cross_repo_dependencies`, when present" in text
		assert "`@stable contains <callee repo>@<default_sha>`" in text
		assert "`<repo>#<tracker> key=<key>`" in text
		assert "`unpassed_optional_secrets` is informational" in text
		assert "When `default_sha` is null, judge that callee as with `fetch` `failed`" in text
		assert "Never drop it as another repository's step" in text


def test_cross_repo_switch_is_forwarded_by_both_workflows() -> None:
	line = "ACTIVATION_CROSS_REPO_ENABLED: ${{ vars.ACTIVATION_CROSS_REPO_ENABLED || 'true' }}"
	assert POLL.read_text(encoding="utf-8").count(line) == 2
	workflow = yaml.safe_load(STATUS.read_text(encoding="utf-8"))
	steps = {step["name"]: step for step in workflow["jobs"]["activation-verify"]["steps"]}
	assert steps["Verify activation"]["env"]["ACTIVATION_CROSS_REPO_ENABLED"] == "${{ vars.ACTIVATION_CROSS_REPO_ENABLED || 'true' }}"


# Issue #11311: `activation_verify.sh unverified` records a merge the
# activation-verify job could not grade (its trusted support commit did not
# resolve) as the ai:operator-step entry activation-unverified-pr-<n>, sends
# one WARNING and always exits 0. SUPPORT_DIR is a copy of scripts/ whose
# tg_helpers.sh only records the send.
def _unverified(tmp_path: Path, env_extra: dict | None = None):
	support = tmp_path / "support"
	(support / "scripts").mkdir(parents=True, exist_ok=True)
	for entry in (ROOT / "scripts").iterdir():
		if entry.name in ("tg_helpers.sh", "__pycache__"):
			continue
		link = support / "scripts" / entry.name
		if not link.exists():
			link.symlink_to(entry)
	tg_log = tmp_path / "tg.log"
	(support / "scripts" / "tg_helpers.sh").write_text(
		'tg_send_msg() { printf "%s|%s\\n" "$2" "$1" >> "${UNVERIFIED_TG_LOG}"; }\n', encoding="utf-8"
	)
	env, state_file = _setup(tmp_path)
	env.update(
		REPOSITORY="o/r",
		PR_NUMBER="42",
		MERGE_SHA="c" * 40,
		ACTIVATION_UNVERIFIED_REASON="main_read_failed",
		SUPPORT_DIR=str(support),
		RUNTIME_DIR=str(tmp_path / "rt"),
		GITHUB_SERVER_URL="https://github.com",
		GITHUB_REPOSITORY="o/r",
		GITHUB_RUN_ID="12345",
		UNVERIFIED_TG_LOG=str(tg_log),
		PR_TITLE="must never be read",
		PR_BODY="must never be read",
	)
	env.pop("TARGET_DIR", None)
	env.update(env_extra or {})
	result = subprocess.run(["bash", str(VERIFY), "unverified"], capture_output=True, text=True, env=env, check=False)
	sends = [line for line in (tg_log.read_text(encoding="utf-8").splitlines() if tg_log.exists() else []) if line]
	return result, json.loads(state_file.read_text(encoding="utf-8")), sends


def test_unverified_mode_records_operator_step_and_warns(tmp_path: Path) -> None:
	result, state, sends = _unverified(tmp_path)
	assert result.returncode == 0, result.stderr
	entry = next(comment for comment in state["comments"] if comment["body"].startswith("<!-- ai:operator-step:entry key=activation-unverified-pr-42 -->"))
	assert "Re-run activation verification for PR #42" in entry["body"]
	assert "reason=main_read_failed" in entry["body"]
	assert "https://github.com/o/r/actions/runs/12345" in entry["body"]
	assert f"<!-- ai:operator-step:source-sha={'c' * 40} -->" in entry["body"]
	assert "must never be read" not in json.dumps(state)
	assert len(sends) == 1 and sends[0].startswith("WARNING|Activation UNVERIFIED: o/r PR #42 was not graded (reason=main_read_failed)")
	assert "Re-run: https://github.com/o/r/actions/runs/12345" in sends[0]
	assert "ACTIVATION_VERIFY mode=unverified item=42 outcome=recorded reason=main_read_failed" in result.stdout
	# No verdict comment, fix issue or model call in this mode.
	assert not any(comment["body"].startswith("## Activation:") for comment in state["comments"])
	assert not any(str(created.get("title", "")).startswith("Activation gaps after") for created in state["created"])


def test_unverified_mode_exits_zero_when_operator_issue_write_fails(tmp_path: Path) -> None:
	result, state, sends = _unverified(tmp_path, {"FAKE_GH_FAIL_COMMENT_POSTS": "99"})
	assert result.returncode == 0, result.stderr
	assert not any(comment["body"].startswith("<!-- ai:operator-step:entry key=activation-unverified-pr-42 -->") for comment in state["comments"])
	assert "::warning::Could not update the ai:operator-step issue for activation-unverified-pr-42" in result.stdout
	assert "ACTIVATION_VERIFY mode=unverified item=42 outcome=record_failed reason=main_read_failed" in result.stdout
	assert len(sends) == 1 and sends[0].startswith("WARNING|Activation UNVERIFIED: o/r PR #42")
	assert "could not be written" in sends[0]


def test_unverified_mode_rejects_invalid_input_and_normalises_the_reason(tmp_path: Path) -> None:
	result, state, sends = _unverified(tmp_path, {"PR_NUMBER": "42; rm -rf /"})
	assert result.returncode == 0
	assert "ACTIVATION_VERIFY mode=unverified outcome=skip reason=invalid_input" in result.stdout
	assert state["calls"] == [] and sends == []
	result, state, sends = _unverified(tmp_path / "second", {"ACTIVATION_UNVERIFIED_REASON": "Bad Reason!", "MERGE_SHA": "not-a-sha"})
	assert result.returncode == 0
	assert "outcome=recorded reason=unknown" in result.stdout
	entry = next(comment for comment in state["comments"] if comment["body"].startswith("<!-- ai:operator-step:entry key=activation-unverified-pr-42 -->"))
	assert "source-sha=" not in entry["body"]
	assert len(sends) == 1


def test_unverified_mode_main_unprotected_asks_to_restore_protection(tmp_path: Path) -> None:
	result, state, sends = _unverified(tmp_path, {"ACTIVATION_UNVERIFIED_REASON": "main_unprotected"})
	assert result.returncode == 0, result.stderr
	entry = next(comment for comment in state["comments"] if comment["body"].startswith("<!-- ai:operator-step:entry key=activation-unverified-pr-42 -->"))
	assert "restore its branch protection" in entry["body"]
	assert "once the GitHub API is healthy" not in entry["body"]
	assert len(sends) == 1 and "restore branch protection on main" in sends[0]


# Issue #12271: when the first unverified upsert fails while the core
# allowance is used up, the write waits for the reset (at most
# GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS; unset means no wait) and runs once more.
# A fake `sleep` records the wait instead of sleeping.
def _unverified_rate_limited(tmp_path: Path, env_extra: dict):
	tmp_path.mkdir(parents=True, exist_ok=True)
	sleep_bin = tmp_path / "fake-sleep-bin"
	sleep_bin.mkdir(exist_ok=True)
	sleep_log = tmp_path / "sleep.log"
	(sleep_bin / "sleep").write_text('#!/bin/sh\nprintf "%s\\n" "$1" >> "${FAKE_SLEEP_LOG}"\n', encoding="utf-8")
	(sleep_bin / "sleep").chmod(0o755)
	env = {
		"FAKE_GH_FAIL_OPERATOR_ENTRY_POSTS": "1",
		"FAKE_GH_RATE_LIMIT_RESET_IN": "293",
		"FAKE_GH_RATE_LIMIT_REMAINING": "0",
		"GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS": "600",
		"GH_CORE_BUDGET_HEADER_READ_ENABLED": "false",
		"FAKE_SLEEP_LOG": str(sleep_log),
		"PATH": f"{sleep_bin}:{tmp_path / 'bin'}:{os.environ['PATH']}",
	}
	env.update(env_extra)
	result, state, sends = _unverified(tmp_path, env)
	sleeps = [line for line in (sleep_log.read_text(encoding="utf-8").splitlines() if sleep_log.exists() else []) if line]
	return result, state, sends, sleeps


def test_unverified_mode_waits_for_rate_limit_reset_and_records(tmp_path: Path) -> None:
	result, state, sends, sleeps = _unverified_rate_limited(tmp_path, {})
	assert result.returncode == 0, result.stderr
	assert len(sleeps) == 1 and 296 <= int(sleeps[0]) <= 299, sleeps
	assert result.stdout.count("ACTIVATION_VERIFY mode=unverified item=42 op=rate_limit_wait wait_secs=") == 1
	assert f"op=rate_limit_wait wait_secs={sleeps[0]}" in result.stdout
	assert len([comment for comment in state["comments"] if comment["body"].startswith("<!-- ai:operator-step:entry key=activation-unverified-pr-42 -->")]) == 1
	assert "ACTIVATION_VERIFY mode=unverified item=42 outcome=recorded reason=main_read_failed" in result.stdout
	assert "::warning::Could not update" not in result.stdout
	assert len(sends) == 1 and "was recorded" in sends[0]


def test_unverified_mode_does_not_wait_past_the_cap(tmp_path: Path) -> None:
	cases = (
		("far", {"FAKE_GH_RATE_LIMIT_RESET_IN": "900"}),
		("uncapped", {"GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS": ""}),
		("nonnumeric", {"GH_RETRY_RATE_LIMIT_MAX_WAIT_SECS": "soon"}),
		("calls_left", {"FAKE_GH_RATE_LIMIT_REMAINING": "12"}),
		("past", {"FAKE_GH_RATE_LIMIT_RESET_IN": "-30"}),
		("unreadable", {"FAKE_GH_FAIL_RATE_LIMIT": "1"}),
	)
	for name, env_extra in cases:
		result, state, sends, sleeps = _unverified_rate_limited(tmp_path / name, env_extra)
		assert result.returncode == 0, (name, result.stderr)
		assert sleeps == [] and "op=rate_limit_wait" not in result.stdout, name
		assert not any(comment["body"].startswith("<!-- ai:operator-step:entry key=activation-unverified-pr-42 -->") for comment in state["comments"]), name
		assert "::warning::Could not update the ai:operator-step issue for activation-unverified-pr-42" in result.stdout, name
		assert "ACTIVATION_VERIFY mode=unverified item=42 outcome=record_failed reason=main_read_failed" in result.stdout, name
		assert len(sends) == 1 and sends[0].startswith("WARNING|Activation UNVERIFIED: o/r PR #42") and "could not be written" in sends[0], name
		if name in ("uncapped", "nonnumeric"):
			# No cap: /rate_limit is not even read.
			assert not any(call[:2] == ["api", "rate_limit"] for call in state["calls"]), name


def test_unverified_mode_is_dispatched_before_activation_main() -> None:
	script = VERIFY.read_text(encoding="utf-8")
	assert "\nactivation_record_unverified()\n{" in script
	tail = script[script.rindex('if [ "${BASH_SOURCE[0]}" = "$0" ]; then'):]
	assert tail.index('"unverified"') < tail.index('activation_main "$@"')


# --- unverified verdicts and the sandbox fallback (issue #11310) ---

UNREADABLE_DORMANT = {
	"verdict": "DORMANT",
	"trigger": "",
	"summary": "Activation could not be verified from code: the checkout's shell executor failed before any file could be read. DORMANT is a conservative, unverified call.",
	"gaps": [],
}
UNVERIFIED_ENTRY = "<!-- ai:operator-step:entry key=activation-unverified-pr-42 -->"
GRADED_LIVE = {"verdict": "LIVE", "trigger": "push", "summary": "Runs on push.", "gaps": []}


def _unverified_entries(state: dict) -> list:
	return [comment for comment in state["comments"] if comment["body"].startswith(UNVERIFIED_ENTRY)]


def test_dormant_without_gaps_is_unverified_not_posted(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, UNREADABLE_DORMANT)
	assert result.returncode == 0
	assert not any(comment["body"].endswith("verdict=DORMANT source=pr-42 -->") for comment in state["comments"])
	verdict_comment = state["comments"][-1]
	assert verdict_comment["endpoint"] == "repos/o/r/issues/7/comments"
	assert verdict_comment["body"].startswith("## Activation: UNVERIFIED")
	assert verdict_comment["body"].endswith("<!-- ai:activation:v1 partial=true source=pr-42 -->")
	assert "\nReported: Activation could not be verified from code" in verdict_comment["body"]
	entries = _unverified_entries(state)
	assert len(entries) == 1
	assert "Re-run activation verification for PR #42" in entries[0]["body"]
	# No --source-sha: the promote cycle never auto-ticks the entry.
	assert "Source commit" not in entries[0]["body"] and "source-sha" not in entries[0]["body"]
	assert not any(created.get("title", "").startswith("Activation gaps after") for created in state["created"])
	assert "verdict=UNVERIFIED model_verdict=DORMANT code_gaps=0 operator_gaps=0 outcome=unverified reason=no_gaps sandbox=unknown" in result.stdout
	assert "outcome=posted" not in result.stdout
	# The normalised verdict carries the classification.
	normalised = _normalised_verdict(tmp_path)
	assert normalised["unverified"] is True and normalised["unverified_reason"] == "no_gaps"


def test_unreadable_summary_is_unverified(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, {"verdict": "LIVE", "trigger": "push", "summary": "The sandbox could not create a namespace, so nothing was read.", "gaps": []})
	assert "outcome=unverified reason=unreadable_summary" in result.stdout
	assert "model_verdict=LIVE" in result.stdout
	assert not any(comment["body"].endswith("verdict=LIVE source=pr-42 -->") for comment in state["comments"])
	assert state["comments"][-1]["body"].endswith("partial=true source=pr-42 -->")


def test_model_flag_marks_unverified(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, dict(GRADED_LIVE, checkout_unreadable=True))
	assert "outcome=unverified reason=model_flag" in result.stdout
	assert len(_unverified_entries(state)) == 1


def test_real_grades_are_not_unverified(tmp_path: Path) -> None:
	# A graded LIVE, and a DORMANT with gaps whose summary uses generic
	# "could not be verified" wording, stay graded: the summary rule only
	# matches executor or namespace failures.
	result, state = _verify(tmp_path, GRADED_LIVE)
	assert "outcome=unverified" not in result.stdout and "op=sandbox_fallback" not in result.stdout
	assert _normalised_verdict(tmp_path)["unverified"] is False
	dormant = dict(DORMANT, summary="Whether the secret is set could not be verified from code.")
	result, state = _verify(tmp_path, dormant)
	assert "verdict=DORMANT code_gaps=1 operator_gaps=1 outcome=posted" in result.stdout
	assert state["comments"][-1]["body"].endswith("verdict=DORMANT source=pr-42 -->")
	assert not _unverified_entries(state)


def test_unverified_first_pass_retries_once_without_codex_sandbox(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, UNREADABLE_DORMANT, env_extra={"MOCK_ACTIVATION_VERIFY_RETRY_JSON": json.dumps(GRADED_LIVE)})
	assert result.stdout.count("op=sandbox_fallback") == 1
	assert "op=sandbox_fallback sandbox=unknown reason=unverified_verdict outcome=graded" in result.stdout
	assert state["comments"][-1]["body"].endswith("<!-- ai:activation:v1 verdict=LIVE source=pr-42 -->")
	assert "verdict=LIVE code_gaps=0 operator_gaps=0 outcome=posted" in result.stdout
	assert not _unverified_entries(state)
	# A retry that is still a gap-less DORMANT goes to the unverified route.
	result, state = _verify(tmp_path, UNREADABLE_DORMANT, env_extra={"MOCK_ACTIVATION_VERIFY_RETRY_JSON": json.dumps(UNREADABLE_DORMANT)})
	assert result.stdout.count("op=sandbox_fallback") == 1
	assert "op=sandbox_fallback sandbox=unknown reason=unverified_verdict outcome=unverified" in result.stdout
	assert "outcome=unverified reason=no_gaps" in result.stdout
	assert len(_unverified_entries(state)) == 1
	# Invalid retry output keeps the unverified first pass.
	result, state = _verify(tmp_path, UNREADABLE_DORMANT, env_extra={"MOCK_ACTIVATION_VERIFY_RETRY_JSON": "not json"})
	assert "outcome=invalid" in result.stdout and "outcome=unverified reason=no_gaps" in result.stdout


def test_codex_retry_command_keeps_isolated_read_only_container() -> None:
	text = VERIFY.read_text(encoding="utf-8")
	start = text.index("activation_codex_unsandboxed_retry()\n{")
	body = text[start:text.index("\n}\n", start)]
	assert 'env -u GH_TOKEN -u GITHUB_TOKEN -u TG_BOT_SECRET timeout "${activation_retry_budget_secs}"' in body
	assert 'bash "${SUPPORT_DIR}/scripts/codex_isolated_exec.sh" run --mode read-only --workdir "${TARGET_DIR}"' in body
	assert "--sandbox danger-full-access" in body
	assert "--sandbox read-only" not in body
	assert "claude_run_selected" not in body
	assert '2>"${RUNTIME_DIR}/activation_codex_retry.err"' in body
	# The first pass keeps codex's own read-only sandbox.
	assert text.count("--skip-git-repo-check --model \"${model}\" --sandbox read-only") == 2


def test_unverified_comment_post_failure_still_warns_and_records_the_entry(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, UNREADABLE_DORMANT, env_extra={"FAKE_GH_FAIL_VERDICT_POSTS": "1"})
	assert result.returncode == 0
	assert len(_unverified_entries(state)) == 1
	assert "outcome=skip reason=verdict_comment_failed comment=unverified" in result.stdout
	assert "outcome=unverified reason=no_gaps" in result.stdout


def test_unverified_route_always_warns() -> None:
	text = VERIFY.read_text(encoding="utf-8")
	start = text.index("activation_route_unverified()\n{")
	body = text[start:text.index("\n}\n", start)]
	assert '_activation_tg_send "Activation UNVERIFIED: ${REPOSITORY} ${activation_unv_label}: the verifier could not read the merged code;' in body
	assert body.count('"WARNING"') == 1 and '"DEBUG"' not in body
	assert "--source-sha" not in body


def test_sandbox_error_patterns(tmp_path: Path) -> None:
	env = dict(os.environ, RUNTIME_DIR=str(tmp_path / "rt"), SUPPORT_DIR=str(ROOT))
	def seen(text: str) -> bool:
		err = tmp_path / "codex.err"
		err.write_text(text, encoding="utf-8")
		# `$0` is not the script, so sourcing it does not run activation_main.
		return subprocess.run(["bash", "-c", 'source "$1"; activation_sandbox_error_seen "$2"', "sandbox-test", str(VERIFY), str(err)],
			env=env, check=False, capture_output=True).returncode == 0
	assert seen("bwrap: setting up uid map: Permission denied")
	assert seen("Error: failed to create user namespace: Operation not permitted")
	assert seen("unshare: unshare failed: Operation not permitted")
	assert seen("landlock ruleset could not be applied")
	assert seen("sandbox is unavailable on this host")
	assert not seen("model call finished in 12s")
	assert not seen("landlock: enabled ABI v3")
	assert not seen("")


def test_graded_rerun_ticks_unverified_entry(tmp_path: Path) -> None:
	_result, state = _verify(tmp_path, UNREADABLE_DORMANT)
	assert len(_unverified_entries(state)) == 1
	seed = {name: state[name] for name in ("comments", "created", "operator_issues", "next_comment_id")}
	seed["operator_label_exists"] = True
	merge_sha = "a" * 40
	# First attempt of a graded run: no `done` call (no extra reads per merge).
	result, after = _verify(tmp_path, GRADED_LIVE, env_extra={"MERGE_SHA": merge_sha, "GITHUB_RUN_ATTEMPT": "1"}, seed_state=json.loads(json.dumps(seed)))
	assert "op=unverified_tick" not in result.stdout
	assert not any("ai:operator-step:done" in comment["body"] for comment in after["comments"])
	# A re-run (attempt 2) that grades the merge ticks the entry.
	result, after = _verify(tmp_path, GRADED_LIVE, env_extra={"MERGE_SHA": merge_sha, "GITHUB_RUN_ATTEMPT": "2"}, seed_state=json.loads(json.dumps(seed)))
	assert "op=unverified_tick outcome=done" in result.stdout
	ticked = [comment for comment in after["comments"] if comment["body"].startswith(UNVERIFIED_ENTRY) and f"<!-- ai:operator-step:done head={merge_sha} reason=regraded -->" in comment["body"]]
	assert len(ticked) == 1
	# The tick runs after the final verdict is posted.
	verdict_index = next(i for i, comment in enumerate(after["comments"]) if comment["body"].endswith("<!-- ai:activation:v1 verdict=LIVE source=pr-42 -->"))
	assert after["comments"].index(ticked[0]) > verdict_index


def test_generic_read_wording_keeps_a_live_grade(tmp_path: Path) -> None:
	live = dict(GRADED_LIVE, summary="When the verifier could not read the checkout it now posts UNVERIFIED; this could not be verified from code before.")
	result, state = _verify(tmp_path, live)
	assert "op=sandbox_fallback" not in result.stdout and "outcome=unverified" not in result.stdout
	assert state["comments"][-1]["body"].endswith("<!-- ai:activation:v1 verdict=LIVE source=pr-42 -->")


def test_unreadable_summary_with_gaps_stays_graded(tmp_path: Path) -> None:
	# A verdict with gaps keeps its grade even when its summary describes this
	# feature in executor-failure words (a self-verification): its gaps still
	# route to a fix issue and an operator step.
	dormant = dict(DORMANT, summary="A verdict whose summary says the checkout's shell executor failed before any file could be read is now unverified.")
	result, state = _verify(tmp_path, dormant)
	assert "outcome=unverified" not in result.stdout and "op=sandbox_fallback" not in result.stdout
	assert "verdict=DORMANT code_gaps=1 operator_gaps=1 outcome=posted" in result.stdout
	assert state["comments"][-1]["body"].endswith("verdict=DORMANT source=pr-42 -->")
	assert not _unverified_entries(state)


def test_codex_retry_timeout_is_bounded_by_the_first_pass() -> None:
	text = VERIFY.read_text(encoding="utf-8")
	start = text.index("activation_codex_unsandboxed_retry()\n{")
	body = text[start:text.index("\n}\n", start)]
	assert 'activation_retry_budget_secs=$(( activation_retry_pass_secs * 4 / 3 - ( $(date +%s) - ${activation_verify_pass_start:-$(date +%s)} ) ))' in body
	assert '[ "${activation_retry_budget_secs}" -ge 120 ] || return 1' in body
	assert 'timeout "${activation_retry_budget_secs}"' in body
	main = text[text.index("activation_main()\n{"):]
	assert main.index('activation_verify_pass_start="$(date +%s)"') < main.index("MOCK_ACTIVATION_VERIFY_JSON")


def test_prompt_documents_the_checkout_unreadable_flag() -> None:
	for rel in ("prompts/mode-activation-verify.txt", "prompts/_templates/mode-activation-verify.txt"):
		text = (ROOT / rel).read_text(encoding="utf-8")
		assert '"checkout_unreadable": <optional: true only when' in text
		assert "`verdict` is `DORMANT` only with at least one gap" in text


# --- Code gaps an open issue named by the merged pull request already asks for (issue #11800) ---

NAMED_BODY = "Lasting fix for the missing test run on `main`: #70."


def _named_issue(number: int = 70, **override) -> dict:
	node = {"__typename": "Issue", "number": number, "state": "OPEN", "title": "Wire a default-branch pytest run",
		"body": "Run pytest on pushes to main.", "authorAssociation": "OWNER", "author": {"__typename": "User", "login": "owner"}}
	node.update(override)
	return node


def _issue_tagged(open_issue: object) -> dict:
	tagged = json.loads(json.dumps(DORMANT))
	tagged["gaps"][0]["open_issue"] = open_issue
	return tagged


def _graphql_calls(state: dict) -> list:
	return [call for call in state["calls"] if call[:2] == ["api", "graphql"]]


def _graphql_aliases(call: list) -> list:
	query = next(arg.partition("=")[2] for arg in call if arg.startswith("query="))
	return [int(number) for number in re.findall(r"i([0-9]+): issueOrPullRequest", query)]


def test_gap_tracked_by_named_open_issue_opens_no_fix_issue(tmp_path: Path) -> None:
	# tele-funtoken-msg-scoring #6971 named #6970; the verifier still filed #6973.
	result, state = _verify(tmp_path, _issue_tagged(70), env_extra={"PR_BODY": NAMED_BODY}, named_issues={70: _named_issue()})
	assert result.returncode == 0
	assert _fix_issues(state) == []
	assert _fix_searches(state) == []
	assert len(_graphql_calls(state)) == 1
	assert "-f" in _graphql_calls(state)[0] and "owner=o" in _graphql_calls(state)[0] and "name=r" in _graphql_calls(state)[0]
	assert "ACTIVATION_VERIFY mode=pr item=42 op=named_issues collected=1 listed=1 outcome=ok" in result.stdout
	assert "ACTIVATION_VERIFY mode=pr item=42 op=tracked_by_issue gap=0 issue=70 outcome=left_to_open_issue" in result.stdout
	assert "op=in_flight_gaps" not in result.stdout
	assert _context(tmp_path)["named_open_issues"] == [{"number": 70, "title": "Wire a default-branch pytest run", "body": "Run pytest on pushes to main."}]
	verdict_comment = state["comments"][-1]
	assert "- [code] README lacks the new variable (already tracked in #70)" in verdict_comment["body"]
	assert verdict_comment["body"].endswith("<!-- ai:activation:v1 verdict=DORMANT source=pr-42 -->")
	# The operator step is still recorded.
	assert any(created.get("title") == "Operator steps waiting" for created in state["created"])


@pytest.mark.parametrize("gap_dedup", ["true", "false"])
def test_two_gaps_one_tracked_by_named_issue_files_only_the_other(tmp_path: Path, gap_dedup: str) -> None:
	mixed = _issue_tagged(70)
	mixed["gaps"].append({"kind": "code", "title": "Workflow input misnamed", "evidence": "nightly.yml:3", "fix": "Rename the input"})
	result, state = _verify(tmp_path, mixed, env_extra={"PR_BODY": NAMED_BODY, "ACTIVATION_GAP_DEDUP_ENABLED": gap_dedup}, named_issues={70: _named_issue()})
	fix_issues = _fix_issues(state)
	assert len(fix_issues) == 1
	assert "Workflow input misnamed" in fix_issues[0]["body"]
	assert "README lacks the new variable" not in fix_issues[0]["body"]
	assert "op=tracked_by_issue gap=0 issue=70 outcome=left_to_open_issue" in result.stdout
	assert "code_gaps=2 operator_gaps=1 outcome=posted" in result.stdout
	verdict_body = state["comments"][-1]["body"]
	assert "- [code] README lacks the new variable (already tracked in #70)" in verdict_body
	assert "- [code] Workflow input misnamed\n" in verdict_body


def test_gap_dedup_split_skips_gap_tracked_by_named_issue(tmp_path: Path) -> None:
	# An open activation-fix issue that holds the same gap gets no note: the
	# named open issue tracks it.
	first_body = _first_fix_body(tmp_path, DORMANT["gaps"][0])
	second = tmp_path / "second"
	second.mkdir()
	# A second, untagged gap makes the split run.
	mixed = _issue_tagged(70)
	mixed["gaps"].append({"kind": "code", "title": "Workflow input misnamed", "evidence": "nightly.yml:3", "fix": "Rename the input"})
	result, state = _verify(second, mixed, env_extra={"PR_NUMBER": "43", "PR_BODY": NAMED_BODY},
		open_fix_search=_open_fix_search(_open_fix_item(901, first_body)), named_issues={70: _named_issue()})
	assert result.returncode == 0
	fix_issues = _fix_issues(state)
	assert len(fix_issues) == 1
	assert "Workflow input misnamed" in fix_issues[0]["body"] and "README lacks the new variable" not in fix_issues[0]["body"]
	assert "op=gap_dedup held=0 new=1" in result.stdout
	# The fake numbers the operator-step tracker 901 too, so look for gap notes only.
	assert [note for note in _notes(state, 901) if note["body"].startswith("Also found after")] == []
	assert "- [code] README lacks the new variable (already tracked in #70)" in state["comments"][-1]["body"]


@pytest.mark.parametrize(("pr_body", "node"), [
	("#70", _named_issue(state="CLOSED")),
	("#70", _named_issue(authorAssociation="NONE", author={"__typename": "User", "login": "outsider"})),
	("#70", _named_issue(authorAssociation="NONE", author=None)),
	("x/y#70", _named_issue()),
	("https://github.com/x/y/issues/70", _named_issue()),
	("#70", {"__typename": "PullRequest"}),
])
def test_named_issue_closed_untrusted_or_other_repo_is_ignored(tmp_path: Path, pr_body: str, node: dict) -> None:
	result, state = _verify(tmp_path, _issue_tagged(70), env_extra={"PR_BODY": pr_body}, named_issues={70: node})
	assert result.returncode == 0
	assert _context(tmp_path).get("named_open_issues", []) == []
	assert "op=tracked_by_issue" not in result.stdout
	fix_issues = _fix_issues(state)
	assert len(fix_issues) == 1 and "README lacks the new variable" in fix_issues[0]["body"]
	assert "already tracked" not in state["comments"][-1]["body"]
	if pr_body.startswith(("x/y", "https://")):
		assert _graphql_calls(state) == []


def test_bot_authored_named_issue_is_listed(tmp_path: Path) -> None:
	bot_issue = _named_issue(authorAssociation="NONE", author={"__typename": "Bot", "login": "github-actions"})
	_verify(tmp_path, LIVE, env_extra={"PR_BODY": NAMED_BODY}, named_issues={70: bot_issue})
	assert [item["number"] for item in _context(tmp_path)["named_open_issues"]] == [70]


@pytest.mark.parametrize("open_issue", [999, "70", 70.0, True, 7, None])
def test_open_issue_tag_outside_the_collected_list_is_ignored(tmp_path: Path, open_issue: object) -> None:
	# 7 is the PR's own linked issue: never collected.
	result, state = _verify(tmp_path, _issue_tagged(open_issue), env_extra={"PR_BODY": "Fixes #7. Lasting fix: #70."},
		named_issues={70: _named_issue(), 7: _named_issue(7)})
	assert _graphql_aliases(_graphql_calls(state)[0]) == [70]
	assert "op=tracked_by_issue" not in result.stdout
	fix_issues = _fix_issues(state)
	assert len(fix_issues) == 1 and "README lacks the new variable" in fix_issues[0]["body"]
	assert "already tracked" not in state["comments"][-1]["body"]


def test_open_pr_tag_wins_over_open_issue(tmp_path: Path) -> None:
	both = _issue_tagged(70)
	both["gaps"][0]["open_pr"] = 91
	result, state = _verify(tmp_path, both, open_prs=[OPEN_PR_91], env_extra={"PR_BODY": NAMED_BODY}, named_issues={70: _named_issue()})
	assert _fix_issues(state) == []
	assert "op=in_flight_gaps count=1 prs=91" in result.stdout
	assert "op=tracked_by_issue" not in result.stdout
	verdict_body = state["comments"][-1]["body"]
	assert "- [code] README lacks the new variable (fix in progress in open PR #91)" in verdict_body
	assert "already tracked in #70" not in verdict_body


@pytest.mark.parametrize(("env_extra", "reason"), [
	({"FAKE_GH_FAIL_GRAPHQL": "1"}, "lookup_failed"),
	({"FAKE_GH_GRAPHQL_RAW": '{"message": "not data"}'}, "parse_failed"),
])
def test_named_issue_lookup_failure_fails_open(tmp_path: Path, env_extra: dict, reason: str) -> None:
	result, state = _verify(tmp_path, _issue_tagged(70), env_extra={"PR_BODY": NAMED_BODY, **env_extra}, named_issues={70: _named_issue()})
	assert result.returncode == 0
	assert f"::warning::ACTIVATION_VERIFY named_open_issues unavailable reason={reason}" in result.stderr
	assert f"ACTIVATION_VERIFY mode=pr item=42 op=named_issues collected=1 listed=0 outcome={reason}" in result.stdout
	assert _context(tmp_path)["named_open_issues"] == []
	fix_issues = _fix_issues(state)
	assert len(fix_issues) == 1 and "README lacks the new variable" in fix_issues[0]["body"]
	assert "already tracked" not in state["comments"][-1]["body"]
	assert "outcome=posted" in result.stdout


def test_named_issue_partial_error_keeps_good_aliases(tmp_path: Path) -> None:
	# #71 does not exist: GitHub answers with data plus `errors` and gh exits 1.
	result, state = _verify(tmp_path, _issue_tagged(70), env_extra={"PR_BODY": "See #71 and " + NAMED_BODY}, named_issues={70: _named_issue()})
	assert _graphql_aliases(_graphql_calls(state)[0]) == [71, 70]
	assert "op=named_issues collected=2 listed=1 outcome=ok" in result.stdout
	assert "named_open_issues unavailable" not in result.stderr
	assert _fix_issues(state) == []
	assert "(already tracked in #70)" in state["comments"][-1]["body"]


def test_named_issue_collection_reference_forms(tmp_path: Path) -> None:
	body = ("Fixes #7. o/r#200 and https://github.com/O/R/issues/201, x/y#300, https://github.com/x/y/issues/301, "
		"&#123; a#5 #0 #12345678 #abc1 #200 again (#202) path/#203")
	_, state = _verify(tmp_path, LIVE, env_extra={"PR_TITLE": "Refs #42 and #199", "PR_BODY": body})
	assert _graphql_aliases(_graphql_calls(state)[0]) == [199, 200, 201, 202]


def test_named_issue_collection_excludes_linked_issue_and_caps_at_ten(tmp_path: Path) -> None:
	body = "Fixes #7. " + " ".join(f"#{number}" for number in range(100, 115))
	result, state = _verify(tmp_path, LIVE, env_extra={"PR_BODY": body})
	calls = _graphql_calls(state)
	assert len(calls) == 1
	assert _graphql_aliases(calls[0]) == list(range(100, 110))
	assert "op=named_issues collected=10 listed=0 outcome=ok" in result.stdout
	# Only the first 6000 body characters are scanned, as the model sees them.
	late = tmp_path / "late"
	late.mkdir()
	_, late_state = _verify(late, LIVE, env_extra={"PR_BODY": "x" * 6000 + " #70"})
	assert _graphql_calls(late_state) == []


def test_pr_naming_no_issue_makes_no_named_issue_lookup(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, DORMANT)
	assert _graphql_calls(state) == []
	assert "ACTIVATION_VERIFY mode=pr item=42 op=named_issues collected=0 listed=0 outcome=none" in result.stdout
	assert "named_open_issues" not in _context(tmp_path)
	assert len(_fix_issues(state)) == 1


def test_project_mode_makes_no_named_issue_lookup(tmp_path: Path) -> None:
	result, state = _verify(tmp_path, LIVE, mode="project",
		env_extra={"TRACKING_NUM": "5", "PROJECT_TITLE": "p #70", "PROJECT_BODY": "b #70", "FINAL_PR": "", "PROJECT_FILES_JSON": '["README.md"]', "PR_BODY": NAMED_BODY},
		named_issues={70: _named_issue()})
	assert _graphql_calls(state) == []
	assert "op=named_issues" not in result.stdout
	assert "named_open_issues" not in _context(tmp_path)


def test_prompt_explains_open_issue_tagging() -> None:
	for rel in ("prompts/mode-activation-verify.txt", "prompts/_templates/mode-activation-verify.txt"):
		prompt = (ROOT / rel).read_text(encoding="utf-8")
		assert "`named_open_issues`, when present, lists open issues of this repository that the merged pull request's title or description names" in prompt, rel
		assert '"open_issue": <optional, code gaps only:' in prompt, rel
		assert "Set `open_issue` only when the issue's title or body asks for this same change; when unsure, leave it out." in prompt, rel
