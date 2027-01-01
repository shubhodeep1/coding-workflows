#!/usr/bin/env python3
"""issue_pr_status.yml keeps a partially delivered issue open (issue #7657).

Runs the shipped "Update linked issue labels when PR closes" step body with a
fake `gh` and the real support scripts. A merged PR bound to its issue by the
#7160 rules whose body carries the partial-delivery marker must not close the
issue or finalize its lineage; it posts the remaining items, returns the issue
to ai:clarification and restarts clarify. Every other PR closes as before.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "issue_pr_status.yml"
STEP_NAME = "Update linked issue labels when PR closes"
SUPPORT_SCRIPTS = ("gh_helpers.sh", "label_helpers.sh", "partial_delivery.py", "orchestrate_lib.py")
HEAD_SHA = "a" * 40
ISSUE = 4639
PR = 4646

sys.path.insert(0, str(REPO_ROOT / "scripts"))

FAKE_GH = r'''#!/usr/bin/env python3
import json
import os
import re
import sys

args = sys.argv[1:]
with open(os.environ["GH_LOG"], "a", encoding="utf-8") as log:
    entry = {"args": args}
    for i, arg in enumerate(args):
        if arg in ("-F", "-f") and i + 1 < len(args) and args[i + 1].startswith("body="):
            value = args[i + 1][len("body="):]
            if value.startswith("@"):
                value = open(value[1:], encoding="utf-8").read()
            entry["body"] = value
        # Record any request body sent on stdin (`--input -`).
        if arg == "--input" and i + 1 < len(args) and args[i + 1] == "-":
            entry["stdin"] = sys.stdin.read()
    log.write(json.dumps(entry) + "\n")

joined = " ".join(args)
if args[:2] == ["api", "user"]:
    if os.environ.get("FAKE_USER_FAIL") == "1":
        sys.exit(1)
    print(os.environ.get("FAKE_LOGIN", "pipeline-bot"))
elif args[:2] == ["api", "graphql"]:
    if "closingIssuesReferences" in joined:
        closing = os.environ.get("FAKE_CLOSING_JSON")
        print(closing if closing else json.dumps({"data": {"repository": {"pullRequest": {"closingIssuesReferences": {"nodes": []}}}}}))
    else:
        if os.environ.get("FAKE_ISSUES_GRAPHQL_FAIL") == "1":
            sys.exit(1)
        print(os.environ["FAKE_ISSUES_JSON"])
elif len(args) > 1 and args[0] == "api" and re.fullmatch(r"repos/[^/]+/[^/]+/issues/[0-9]+", args[1]):
    # REST classification fallback; the fake does not apply --jq, so the
    # fixture is the already-filtered object.
    print(os.environ.get("FAKE_ISSUE_REST_JSON", "{}"))
elif args[:2] == ["issue", "reopen"]:
    if os.environ.get("FAKE_REOPEN_FAIL") == "1":
        sys.exit(1)
elif args[:1] == ["issue"]:
    pass
elif "/git/ref/heads/" in joined:
    sha = os.environ.get("FAKE_REF_SHA", "")
    if not sha:
        print("gh: Not Found (HTTP 404)", file=sys.stderr)
        sys.exit(1)
    print(sha)
elif "-X" in args and "DELETE" in args:
    pass
elif "/comments" in joined and "POST" in args:
    print("900" if "--jq" in args else "{}")
elif "/comments" in joined:
    print(os.environ.get("FAKE_COMMENTS_JSONL", ""), end="")
elif "/labels" in joined and "--paginate" in args:
    print("" if "--jq" in args else "[]")
else:
    print("{}")
'''


def _run_script() -> str:
	lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
	start = next(i for i, line in enumerate(lines) if line.strip() == f"- name: {STEP_NAME}")
	run_idx = next(i for i in range(start, len(lines)) if lines[i].strip() == "run: |")
	indent = len(lines[run_idx]) - len(lines[run_idx].lstrip()) + 2
	body = []
	for line in lines[run_idx + 1:]:
		if line.strip() and len(line) - len(line.lstrip()) < indent:
			break
		body.append(line[indent:])
	return "\n".join(body) + "\n"


MERGED_AT = "2026-12-05T09:40:36Z"
_UNSET = object()


def _issues_json(managed: bool = False, *, state=_UNSET, closed_at=_UNSET, close_nodes=_UNSET, labels=None) -> str:
	if labels is not None:
		labels = [{"name": name} for name in labels]
	else:
		labels = [{"name": "ai:orchestrator-managed"}] if managed else [{"name": "ai:ready-to-merge"}]
	body = "<!-- ai:activation-fix:v1 source=pr-4637 -->\nImplement the guest homepage and the member homepage.\n"
	node = {"number": ISSUE, "labels": {"nodes": labels}, "body": body}
	if state is not _UNSET:
		node["state"] = state
	if closed_at is not _UNSET:
		node["closedAt"] = closed_at
	if close_nodes is not _UNSET:
		node["timelineItems"] = {"nodes": close_nodes}
	return json.dumps({"data": {"repository": {"i0": node}}})


def _closed_issues_json(actor: str | None = "pipeline-bot", closed_at: str = "2026-12-05T09:41:25Z", managed: bool = False, *, labels=None) -> str:
	nodes = [{"actor": ({"login": actor} if actor is not None else None), "createdAt": closed_at}]
	return _issues_json(managed, state="CLOSED", closed_at=closed_at, close_nodes=nodes, labels=labels)


def _partial_body() -> str:
	import partial_delivery

	# Same first line implement.yml writes: the issue URL with no closing keyword.
	return f"Automated implementation. Refs https://github.com/o/r/issues/{ISSUE}\n" + partial_delivery.pr_section(["Implement the member homepage (Phase 2)."], ISSUE)


def _run(*, body: str, env_overrides: dict | None = None, managed: bool = False, script_overrides: dict | None = None) -> dict:
	assert shutil.which("jq") is not None, "jq is required to run the issue_pr_status step"
	with tempfile.TemporaryDirectory() as td:
		tmp = Path(td)
		(tmp / "scripts").mkdir()
		for name in SUPPORT_SCRIPTS:
			shutil.copyfile(REPO_ROOT / "scripts" / name, tmp / "scripts" / name)
		for name, text in (script_overrides or {}).items():
			(tmp / "scripts" / name).write_text(text, encoding="utf-8")
		bin_dir = tmp / "bin"
		bin_dir.mkdir()
		(bin_dir / "gh").write_text(FAKE_GH, encoding="utf-8")
		(bin_dir / "gh").chmod(0o755)
		gh_log = tmp / "gh.log"
		gh_log.write_text("", encoding="utf-8")
		github_env = tmp / "github_env"
		github_env.write_text("", encoding="utf-8")
		(tmp / "step.sh").write_text(_run_script(), encoding="utf-8")
		env = {
			"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
			"HOME": str(tmp),
			"GH_LOG": str(gh_log),
			"GITHUB_ENV": str(github_env),
			"GH_TOKEN": "t",
			"GH_RETRY_MAX_ATTEMPTS": "1",
			"REPOSITORY": "o/r",
			"GITHUB_REPOSITORY": "o/r",
			"PR_NUMBER": str(PR),
			"PR_HEAD_REF": f"ai/issue-{ISSUE}",
			"PR_BASE_REF": "main",
			"PR_DEFAULT_BRANCH": "main",
			"PR_MERGED": "true",
			"PR_TITLE": f"AI implementation for issue #{ISSUE}",
			"PR_BODY": body,
			"PR_HEAD_REPO": "o/r",
			"PR_AUTHOR_LOGIN": "pipeline-bot",
			"PR_HEAD_SHA": HEAD_SHA,
			"FINAL_LABEL": "ai:merged",
			"FAKE_ISSUES_JSON": _issues_json(managed),
			"FAKE_REF_SHA": HEAD_SHA,
			"PR_MERGED_AT": MERGED_AT,
			"PYTHONDONTWRITEBYTECODE": "1",
		}
		env.update(env_overrides or {})
		result = subprocess.run(["bash", str(tmp / "step.sh")], cwd=str(tmp), env=env, capture_output=True, text=True, timeout=120)
		assert result.returncode == 0, result.stdout + result.stderr
		calls = [json.loads(line) for line in gh_log.read_text(encoding="utf-8").splitlines() if line.strip()]
		return {"stdout": result.stdout, "calls": calls, "github_env": github_env.read_text(encoding="utf-8")}


def _closed(run: dict) -> bool:
	return any(call["args"][:2] == ["issue", "close"] for call in run["calls"])


def _posted_bodies(run: dict) -> list[str]:
	return [call["body"] for call in run["calls"] if "body" in call and "/comments" in " ".join(call["args"])]


def _set_clarification(run: dict) -> bool:
	return any(
		"labels" in " ".join(c["args"]) and "ai:clarification" in (" ".join(c["args"]) + c.get("stdin", ""))
		for c in run["calls"]
	)


def _reopened(run: dict) -> bool:
	return any(call["args"][:2] == ["issue", "reopen"] for call in run["calls"])


def _lineage(run: dict) -> str:
	text = run["github_env"]
	start = text.index("LINEAGE_FINALIZE_ISSUE_NUMBERS<<EOF\n") + len("LINEAGE_FINALIZE_ISSUE_NUMBERS<<EOF\n")
	return text[start:text.index("EOF", start)].strip()


def test_partial_activation_fix_delivery_keeps_the_issue_open() -> None:
	# The #4639 regression: Phase 1 merged, Phase 2 must stay tracked.
	run = _run(body=_partial_body())
	assert not _closed(run), run["stdout"]
	assert _lineage(run) == ""
	assert f"LINKED_ISSUE_NUMBERS<<EOF\n{ISSUE}\n" in run["github_env"]
	bodies = _posted_bodies(run)
	assert any("> - Implement the member homepage (Phase 2)." in b and b.rstrip().endswith(f"issue={ISSUE} pr={PR} -->") for b in bodies)
	assert f"/reclarify\n<!-- ai:partial-delivery-restart:{ISSUE} -->" in bodies
	assert any(
		"labels" in " ".join(c["args"]) and "ai:clarification" in (" ".join(c["args"]) + c.get("stdin", ""))
		for c in run["calls"]
	)
	assert not any("ai:merged" in " ".join(c["args"]) for c in run["calls"])
	assert any("DELETE" in c["args"] and f"git/refs/heads/ai/issue-{ISSUE}" in " ".join(c["args"]) for c in run["calls"])
	assert "PARTIAL_DELIVERY mode=merge pr=4646 issue=4639 outcome=kept_open reason=deferred_scope comment=posted restart=posted branch=deleted" in run["stdout"]
	# No state in the classification data: the previous flow, plus a trace (#12100).
	assert f"PARTIAL_DELIVERY mode=merge pr={PR} issue={ISSUE} outcome=reopen_skipped reason=close_meta_unavailable" in run["stdout"]
	assert not _reopened(run)
	assert "reason=parse_" not in run["stdout"]


def test_full_delivery_still_closes_the_issue() -> None:
	run = _run(body=f"Automated implementation. Closes https://github.com/o/r/issues/{ISSUE}\n")
	assert _closed(run)
	assert _lineage(run) == str(ISSUE)
	assert not any("partial-delivery" in b for b in _posted_bodies(run))
	# A full delivery never restarts clarification.
	assert not any(b.startswith("/reclarify") for b in _posted_bodies(run))
	assert not _set_clarification(run)
	assert not _reopened(run)
	# A closed issue fully delivered is closed as before and never reopened (#12100).
	closed = _run(
		body=f"Automated implementation. Closes https://github.com/o/r/issues/{ISSUE}\n",
		env_overrides={"FAKE_ISSUES_JSON": _closed_issues_json()},
	)
	assert _closed(closed)
	assert not _reopened(closed)
	assert _lineage(closed) == str(ISSUE)
	assert "marker_absent" not in closed["stdout"]


def test_unbound_or_disabled_partial_marker_still_closes() -> None:
	for overrides in (
		{"PR_HEAD_REPO": "fork/r"},
		{"PR_AUTHOR_LOGIN": "maintainer"},
		{"PR_HEAD_REF": f"ai/issue-{ISSUE}-x"},
		{"PR_HEAD_REF": "feature/x", "PR_BODY": _partial_body() + f"\nCloses https://github.com/o/r/issues/{ISSUE}\n"},
		{"PARTIAL_DELIVERY_TRACKING_ENABLED": "false"},
	):
		run = _run(body=overrides.pop("PR_BODY", _partial_body()), env_overrides=overrides)
		assert _closed(run), (overrides, run["stdout"])
		assert not any(b.startswith("/reclarify") for b in _posted_bodies(run)), overrides
		# The same PR against an issue already closed by the pipeline is not reopened (#12100).
		closed_body = _partial_body()
		closed_overrides = dict(overrides, FAKE_ISSUES_JSON=_closed_issues_json())
		if closed_overrides.get("PR_HEAD_REF") == "feature/x":
			closed_body += f"\nCloses https://github.com/o/r/issues/{ISSUE}\n"
		closed_run = _run(body=closed_body, env_overrides=closed_overrides)
		assert _closed(closed_run), (overrides, closed_run["stdout"])
		assert not _reopened(closed_run), overrides
		assert "outcome=reopened" not in closed_run["stdout"]
	managed = _run(body=_partial_body(), managed=True)
	assert _closed(managed)


def test_unavailable_identity_keeps_the_issue_open() -> None:
	# A failed /user read cannot verify the binding; the issue stays open
	# (like reason=helper_missing and the close sweep's defer) and nothing is posted.
	run = _run(body=_partial_body(), env_overrides={"FAKE_USER_FAIL": "1"})
	assert not _closed(run), run["stdout"]
	assert _lineage(run) == ""
	assert _posted_bodies(run) == []
	assert _set_clarification(run)
	assert not any("ai:merged" in " ".join(c["args"]) for c in run["calls"])
	assert f"PARTIAL_DELIVERY mode=merge pr={PR} issue={ISSUE} outcome=kept_open reason=identity_unavailable" in run["stdout"]


def test_rerun_with_markers_present_posts_nothing_new() -> None:
	comments = "\n".join(json.dumps(c) for c in (
		{"id": 100, "login": "pipeline-bot", "body": f"x\n<!-- ai:partial-delivery-remaining:v1 issue={ISSUE} pr={PR} -->"},
		{"id": 101, "login": "pipeline-bot", "body": f"/reclarify\n<!-- ai:partial-delivery-restart:{ISSUE} -->"},
	)) + "\n"
	run = _run(body=_partial_body(), env_overrides={"FAKE_COMMENTS_JSONL": comments})
	assert not _closed(run)
	assert _posted_bodies(run) == []
	assert "comment=present restart=present" in run["stdout"]


def test_moved_branch_is_kept() -> None:
	run = _run(body=_partial_body(), env_overrides={"FAKE_REF_SHA": "b" * 40})
	assert not any("DELETE" in c["args"] for c in run["calls"])
	assert "branch=kept" in run["stdout"]


def test_activation_fix_merge_skip_is_unchanged() -> None:
	# The recursion guard still recognises a merge that closes or refers to an
	# activation-fix issue, whether it delivered all or part of it; since issue
	# #11312 such a merge is graded but opens no new fix issue.
	script = (REPO_ROOT / "scripts" / "activation_verify.sh").read_text(encoding="utf-8")
	assert "outcome=fix_merge_operator_only reason=activation_fix_merge" in script
	workflow = WORKFLOW.read_text(encoding="utf-8")
	assert 'fetch_from_ref_or_local "scripts/partial_delivery.py"' in workflow
	assert "PR_HEAD_SHA: ${{ github.event.pull_request.head.sha || '' }}" in workflow


def test_closed_by_pipeline_within_window_is_reopened() -> None:
	# The #10660 shape: the issue was closed 49 s after the merge by the
	# pipeline login before this step read it (#12100).
	for actor in ("pipeline-bot", "Pipeline-Bot"):
		run = _run(body=_partial_body(), env_overrides={"FAKE_ISSUES_JSON": _closed_issues_json(actor=actor)})
		out = run["stdout"]
		assert _reopened(run), (actor, out)
		assert not _closed(run), out
		assert _lineage(run) == ""
		assert _set_clarification(run)
		assert not any("ai:merged" in " ".join(c["args"]) for c in run["calls"])
		bodies = _posted_bodies(run)
		assert any(b.rstrip().endswith(f"issue={ISSUE} pr={PR} -->") for b in bodies)
		assert f"/reclarify\n<!-- ai:partial-delivery-restart:{ISSUE} -->" in bodies
		reopened_line = f"PARTIAL_DELIVERY mode=merge pr={PR} issue={ISSUE} outcome=reopened"
		kept_line = f"PARTIAL_DELIVERY mode=merge pr={PR} issue={ISSUE} outcome=kept_open reason=deferred_scope comment=posted restart=posted"
		assert reopened_line in out and kept_line in out
		assert out.index(reopened_line) < out.index(kept_line)
		reopen_idx = next(i for i, c in enumerate(run["calls"]) if c["args"][:2] == ["issue", "reopen"])
		first_comment_idx = next(i for i, c in enumerate(run["calls"]) if "body" in c)
		assert reopen_idx < first_comment_idx


def test_closed_issue_outside_guard_is_not_reopened() -> None:
	rest_closed = json.dumps({"labels": ["ai:merged"], "body": "", "author": "pipeline-bot", "state": "closed"})
	cases = (
		({"FAKE_ISSUES_JSON": _closed_issues_json(actor="maintainer")}, "closed_by_other"),
		({"FAKE_ISSUES_JSON": _closed_issues_json(closed_at="2026-12-05T09:50:37Z")}, "closed_after_window"),
		({"FAKE_ISSUES_JSON": _closed_issues_json(closed_at="2026-12-05T09:40:26Z")}, "closed_before_merge"),
		({"FAKE_ISSUES_JSON": _issues_json(state="CLOSED", closed_at="2026-12-05T09:41:25Z", close_nodes=[])}, "close_meta_unavailable"),
		({"FAKE_ISSUES_JSON": _closed_issues_json(actor=None)}, "close_meta_unavailable"),
		({"FAKE_ISSUES_JSON": _closed_issues_json(), "PR_MERGED_AT": ""}, "merge_time_unavailable"),
		({"FAKE_ISSUES_GRAPHQL_FAIL": "1", "FAKE_ISSUE_REST_JSON": rest_closed}, "close_meta_unavailable"),
	)
	for overrides, reason in cases:
		run = _run(body=_partial_body(), env_overrides=overrides)
		out = run["stdout"]
		assert f"PARTIAL_DELIVERY mode=merge pr={PR} issue={ISSUE} outcome=kept_closed reason={reason}" in out, (reason, out)
		has_warning = f"::warning::PR #{PR} partially delivered issue #{ISSUE}, which is closed, and the reopen guard" in out
		assert has_warning == reason.endswith("_unavailable"), (reason, out)
		assert not _reopened(run), reason
		assert not _closed(run), reason
		assert _posted_bodies(run) == [], reason
		assert not _set_clarification(run), reason
		assert not any("ai:merged" in " ".join(c["args"]) for c in run["calls"]), reason
		assert not any("DELETE" in c["args"] for c in run["calls"]), reason
		assert _lineage(run) == "", reason


def test_closed_workflow_heal_issue_is_not_reopened() -> None:
	# Issue #12210: a closed ai:workflow-heal issue is never reopened (#8808),
	# even when the pipeline closed it inside the window.
	for labels in (["ai:workflow-heal", "ai:ready-to-merge"], ["AI:Workflow-Heal"]):
		run = _run(body=_partial_body(), env_overrides={"FAKE_ISSUES_JSON": _closed_issues_json(labels=labels)})
		out = run["stdout"]
		assert f"PARTIAL_DELIVERY mode=merge pr={PR} issue={ISSUE} outcome=kept_closed reason=workflow_heal" in out, (labels, out)
		assert "which is closed, and the reopen guard" not in out, labels
		assert not _reopened(run), labels
		assert not _closed(run), labels
		assert _posted_bodies(run) == [], labels
		assert not _set_clarification(run), labels
		assert not any("ai:merged" in " ".join(c["args"]) for c in run["calls"]), labels
		assert not any("DELETE" in c["args"] for c in run["calls"]), labels
		assert _lineage(run) == "", labels


def test_rest_fallback_keeps_cached_close_meta() -> None:
	# The closing-issues query cached full close data but returned errors, and
	# the classification batch failed: the REST fallback (state only) must not
	# blank the cached closer, so the issue is still reopened (#12100).
	node = json.loads(_closed_issues_json())["data"]["repository"]["i0"]
	closing = json.dumps({"data": {"repository": {"pullRequest": {"closingIssuesReferences": {"nodes": [node]}}}}, "errors": [{"message": "partial"}]})
	rest_state_only = json.dumps({"labels": ["ai:ready-to-merge"], "body": "", "author": "pipeline-bot", "state": "CLOSED"})
	run = _run(body=_partial_body(), env_overrides={"FAKE_CLOSING_JSON": closing, "FAKE_ISSUES_GRAPHQL_FAIL": "1", "FAKE_ISSUE_REST_JSON": rest_state_only})
	assert _reopened(run), run["stdout"]
	assert f"PARTIAL_DELIVERY mode=merge pr={PR} issue={ISSUE} outcome=reopened" in run["stdout"]
	assert not _closed(run)
	# REST-only close data (closed_at, closed_by.login) is passed through.
	rest_full = json.dumps({"labels": ["ai:ready-to-merge"], "body": "", "author": "pipeline-bot", "state": "CLOSED", "closed_at": "2026-12-05T09:41:25Z", "closer": "pipeline-bot"})
	rest_run = _run(body=_partial_body(), env_overrides={"FAKE_ISSUES_GRAPHQL_FAIL": "1", "FAKE_ISSUE_REST_JSON": rest_full})
	assert _reopened(rest_run), rest_run["stdout"]
	assert not _closed(rest_run)


def test_reopen_failure_keeps_closed() -> None:
	run = _run(body=_partial_body(), env_overrides={"FAKE_ISSUES_JSON": _closed_issues_json(), "FAKE_REOPEN_FAIL": "1"})
	out = run["stdout"]
	assert _reopened(run)
	assert f"PARTIAL_DELIVERY mode=merge pr={PR} issue={ISSUE} outcome=kept_closed reason=reopen_failed" in out
	assert f"::warning::PR #{PR} partially delivered issue #{ISSUE}" in out
	assert _posted_bodies(run) == []
	assert not _closed(run)
	assert not _set_clarification(run)


def test_open_issue_unchanged() -> None:
	run = _run(body=_partial_body(), env_overrides={"FAKE_ISSUES_JSON": _issues_json(state="OPEN", closed_at=None, close_nodes=[])})
	out = run["stdout"]
	assert not _reopened(run)
	assert "reopen_skipped" not in out
	assert "outcome=kept_open reason=deferred_scope comment=posted restart=posted" in out
	assert not _closed(run)


PR_10661_SHAPED_BODY = (
	f"Automated implementation. Refs https://github.com/o/r/issues/{ISSUE}\n"
	"\n"
	f"<!-- ai:partial-delivery:v1 issue={ISSUE} -->\n"
	"### Deferred scope (not delivered by this PR)\n"
	"\n"
	"- Wire the remaining alert path into the poller.\n"
	"\n"
	"## Pre-push test gate\n"
	"\n"
	"Ran 12 affected tests; all passed.\n"
)


def test_pr_10661_shaped_body_parses_partial() -> None:
	import partial_delivery

	parsed = partial_delivery.parse_pr_body(PR_10661_SHAPED_BODY, ISSUE)
	assert parsed["status"] == "partial", parsed
	assert parsed["items"] == ["Wire the remaining alert path into the poller."]
	run = _run(body=PR_10661_SHAPED_BODY, env_overrides={"FAKE_ISSUES_JSON": _issues_json(state="OPEN")})
	assert not _closed(run), run["stdout"]
	assert not _reopened(run)
	assert "outcome=kept_open reason=deferred_scope" in run["stdout"]
	assert _lineage(run) == ""


def test_near_miss_marker_logs_marker_absent() -> None:
	section = "### Deferred scope (not delivered by this PR)\n\n- Implement the member homepage (Phase 2).\n"
	head = f"Automated implementation. Refs https://github.com/o/r/issues/{ISSUE}\n\n"
	for marker in (
		f"<!--  ai:partial-delivery:v1  issue={ISSUE} -->",
		f"  <!-- ai:partial-delivery:v1 issue={ISSUE} -->",
	):
		run = _run(body=head + marker + "\n" + section)
		assert f"PARTIAL_DELIVERY mode=merge pr={PR} issue={ISSUE} outcome=skip reason=marker_absent" in run["stdout"], marker
		assert _closed(run), marker
		assert not _reopened(run)
	plain = _run(body=head + section)
	assert "marker_absent" not in plain["stdout"]
	assert _closed(plain)


def _assert_kept_open_on_parse(run: dict, reason: str) -> None:
	out = run["stdout"]
	assert not _closed(run), (reason, out)
	assert _lineage(run) == "", reason
	assert _set_clarification(run), reason
	assert not any("ai:merged" in " ".join(c["args"]) for c in run["calls"]), reason
	assert _posted_bodies(run) == [], reason
	assert not _reopened(run), reason
	assert not any("DELETE" in c["args"] for c in run["calls"]), reason
	assert f"::warning::PR #{PR} marks issue #{ISSUE} as partially delivered but its deferred-scope section could not be read ({reason})" in out, out
	assert f"PARTIAL_DELIVERY mode=merge pr={PR} issue={ISSUE} outcome=kept_open reason=parse_{reason} label=" in out, out
	assert "reason=not_partial" not in out


def test_marker_with_malformed_section_keeps_issue_open() -> None:
	# Issue #12364: the exact marker matched and the binding passed, but the
	# deferred section cannot be parsed; the issue stays open in clarification.
	head = f"Automated implementation. Refs https://github.com/o/r/issues/{ISSUE}\n\n<!-- ai:partial-delivery:v1 issue={ISSUE} -->\n"
	cases = (
		(head + "The member homepage is left for later.\n", "section_missing"),
		(head + "### Deferred scope (not delivered by this PR)\n\n", "section_empty"),
	)
	for body, reason in cases:
		_assert_kept_open_on_parse(_run(body=body), reason)


def test_unparseable_helper_reason_logs_parse_unknown() -> None:
	# A helper reason outside [a-z_]{1,40}, or no usable output, becomes
	# parse_unknown; no helper text reaches the log (#12364).
	stubs = (
		'import json\nprint(json.dumps({"status": "full", "reason": "Bad Reason!"}))\n',
		"import sys\nsys.exit(3)\n",
		'print("not json")\n',
	)
	for stub in stubs:
		run = _run(body=_partial_body(), script_overrides={"partial_delivery.py": stub})
		_assert_kept_open_on_parse(run, "unknown")
		assert "Bad Reason" not in run["stdout"]


_MALFORMED_BODY = f"Automated implementation. Refs https://github.com/o/r/issues/{ISSUE}\n\n<!-- ai:partial-delivery:v1 issue={ISSUE} -->\nThe member homepage is left for later.\n"


def test_malformed_section_on_pipeline_closed_issue_is_reopened() -> None:
	# The #12100 reopen guard also covers a parse disagreement: an issue the
	# pipeline closed 49 s after the merge is reopened and kept open (#12364 review).
	run = _run(body=_MALFORMED_BODY, env_overrides={"FAKE_ISSUES_JSON": _closed_issues_json()})
	out = run["stdout"]
	assert _reopened(run), out
	assert not _closed(run), out
	assert _set_clarification(run), out
	assert _lineage(run) == ""
	assert _posted_bodies(run) == []
	assert not any("ai:merged" in " ".join(c["args"]) for c in run["calls"])
	reopened_line = f"PARTIAL_DELIVERY mode=merge pr={PR} issue={ISSUE} outcome=reopened reason=parse_section_missing"
	kept_line = f"PARTIAL_DELIVERY mode=merge pr={PR} issue={ISSUE} outcome=kept_open reason=parse_section_missing label="
	assert reopened_line in out and kept_line in out, out
	assert out.index(reopened_line) < out.index(kept_line)
	assert "outcome=kept_closed" not in out


def test_malformed_section_on_closed_issue_logs_kept_closed() -> None:
	# A closed issue that fails the reopen guard gets no phase label and no
	# kept_open claim; the operator is told to reopen it, except for a
	# workflow-heal issue, which stays closed by policy (#12364 review).
	cases = (
		({"FAKE_ISSUES_JSON": _closed_issues_json(actor="maintainer")}, "closed_by_other", True),
		({"FAKE_ISSUES_JSON": _closed_issues_json(closed_at="2026-12-05T09:50:37Z")}, "closed_after_window", True),
		({"FAKE_ISSUES_JSON": _closed_issues_json(labels=["ai:workflow-heal"])}, "workflow_heal", False),
		({"FAKE_ISSUES_JSON": _closed_issues_json(), "FAKE_REOPEN_FAIL": "1"}, "reopen_failed", True),
	)
	for overrides, guard, hint in cases:
		run = _run(body=_MALFORMED_BODY, env_overrides=overrides)
		out = run["stdout"]
		assert not _closed(run), (guard, out)
		assert _reopened(run) == (guard == "reopen_failed"), (guard, out)
		assert not _set_clarification(run), (guard, out)
		assert _lineage(run) == "", guard
		assert _posted_bodies(run) == [], guard
		assert (f"Reopen issue #{ISSUE} and post /reclarify" in out) == hint, (guard, out)
		assert f"PARTIAL_DELIVERY mode=merge pr={PR} issue={ISSUE} outcome=kept_closed reason=parse_section_missing guard={guard}" in out, (guard, out)
		assert "outcome=kept_open" not in out, guard
		assert "outcome=reopened" not in out, guard


def test_no_marker_closes_as_before() -> None:
	run = _run(body=f"Automated implementation. Closes https://github.com/o/r/issues/{ISSUE}\n")
	assert _closed(run)
	assert _lineage(run) == str(ISSUE)
	assert "PARTIAL_DELIVERY" not in run["stdout"]
	assert not _set_clarification(run)


def test_foreign_head_with_marker_still_closes() -> None:
	# The #7160 binding exits keep closing after #12364.
	run = _run(body=_partial_body(), env_overrides={"PR_HEAD_REPO": "fork/r"})
	assert _closed(run), run["stdout"]
	assert f"PARTIAL_DELIVERY mode=merge pr={PR} issue={ISSUE} outcome=skip reason=foreign_head" in run["stdout"]
	assert "reason=parse_" not in run["stdout"]
	assert not _set_clarification(run)


def test_reopen_decision_unit() -> None:
	import partial_delivery

	decide = partial_delivery.reopen_decision
	merged = "2026-12-05T09:40:36Z"
	login = "pipeline-bot"
	assert decide("OPEN", "", "", merged, login) == {"decision": "open", "reason": "open"}
	assert decide("", "", "", merged, login)["decision"] == "unknown"
	assert decide("MERGED", "", "", merged, login)["reason"] == "close_meta_unavailable"
	assert decide("CLOSED", "2026-12-05T09:41:25Z", "", merged, login)["reason"] == "close_meta_unavailable"
	assert decide("CLOSED", "", login, merged, login)["reason"] == "close_meta_unavailable"
	assert decide("CLOSED", "2026-12-05T09:41:25", login, merged, login)["reason"] == "close_meta_unavailable"
	assert decide("CLOSED", "not-a-time", login, merged, login)["reason"] == "close_meta_unavailable"
	assert decide("CLOSED", "2026-12-05T09:41:25Z", login, merged, "")["reason"] == "identity_unavailable"
	assert decide("CLOSED", "2026-12-05T09:41:25Z", login, "", login)["reason"] == "merge_time_unavailable"
	assert decide("CLOSED", "2026-12-05T09:41:25Z", login, "2026-12-05T09:40:36", login)["reason"] == "merge_time_unavailable"
	assert decide("CLOSED", "2026-12-05T09:41:25Z", "maintainer", merged, login)["reason"] == "closed_by_other"
	assert decide("CLOSED", "2026-12-05T09:40:35Z", login, merged, login)["reason"] == "closed_before_merge"
	assert decide("CLOSED", "2026-12-05T09:50:37Z", login, merged, login)["reason"] == "closed_after_window"
	assert decide("CLOSED", "2026-12-05T09:50:36Z", login, merged, login) == {"decision": "reopen", "reason": "pipeline_close_in_window"}
	assert decide("CLOSED", "2026-12-05T09:40:36Z", "PIPELINE-BOT", merged, login)["decision"] == "reopen"
	# An offset timestamp is compared in UTC.
	assert decide("CLOSED", "2026-12-05T10:41:25+01:00", login, merged, login)["decision"] == "reopen"
	# Issue #12210: a closed ai:workflow-heal issue is never reopened.
	in_window = ("CLOSED", "2026-12-05T09:41:25Z", login, merged, login)
	assert decide(*in_window, labels_json='["ai:workflow-heal"]') == {"decision": "keep_closed", "reason": "workflow_heal"}
	assert decide(*in_window, labels_json='[" AI:Workflow-Heal "]')["reason"] == "workflow_heal"
	assert decide("CLOSED", "2026-12-05T09:41:25Z", "maintainer", merged, login, labels_json='["ai:workflow-heal"]')["reason"] == "workflow_heal"
	for bad in ("null", "{}", "not json", "[1]", ""):
		assert decide(*in_window, labels_json=bad) == {"decision": "keep_closed", "reason": "labels_unavailable"}, bad
	assert decide(*in_window, labels_json='["ai:ready-to-merge"]')["decision"] == "reopen"
	assert decide(*in_window, labels_json="[]")["decision"] == "reopen"
	assert decide(*in_window)["decision"] == "reopen"
	assert decide("OPEN", "", "", merged, login, labels_json='["ai:workflow-heal"]')["decision"] == "open"
	result = subprocess.run(
		[sys.executable, "-I", "-B", str(REPO_ROOT / "scripts" / "partial_delivery.py"), "reopen-decision",
			"--state", "CLOSED", "--closed-at=2026-12-05T09:41:25Z", "--closer=pipeline-bot",
			f"--merged-at={merged}", "--pipeline-login=pipeline-bot", "--window-seconds", "600"],
		capture_output=True, text=True, timeout=30,
	)
	assert result.returncode == 0, result.stderr
	assert json.loads(result.stdout) == {"decision": "reopen", "reason": "pipeline_close_in_window"}
	heal = subprocess.run(
		[sys.executable, "-I", "-B", str(REPO_ROOT / "scripts" / "partial_delivery.py"), "reopen-decision",
			"--state", "CLOSED", "--closed-at=2026-12-05T09:41:25Z", "--closer=pipeline-bot",
			f"--merged-at={merged}", "--pipeline-login=pipeline-bot", "--window-seconds", "600",
			'--labels-json=["ai:workflow-heal"]'],
		capture_output=True, text=True, timeout=30,
	)
	assert heal.returncode == 0, heal.stderr
	assert json.loads(heal.stdout) == {"decision": "keep_closed", "reason": "workflow_heal"}


def test_close_meta_wiring_contract() -> None:
	text = WORKFLOW.read_text(encoding="utf-8")
	assert "state closedAt timelineItems(itemTypes: [CLOSED_EVENT], last: 1) { nodes { ... on ClosedEvent { actor { login } createdAt } } }" in text
	assert "PR_MERGED_AT: ${{ github.event.pull_request.merged_at || '' }}" in _step_block()
	assert 'gh_retry gh issue reopen "${issue}" -R "${REPOSITORY}"' in text
	# Issue #12210: the cached labels reach the reopen guard.
	assert """close_labels="$(printf '%s' "${ISSUE_TRIAGE_META_JSON}" | jq -c --arg n "${issue}" '.[$n].labels // null' 2>/dev/null || echo 'null')""" in text
	assert '"--labels-json=${close_labels}"' in text
	assert "close_meta_unavailable|merge_time_unavailable|identity_unavailable|labels_unavailable)" in text


def _step_block() -> str:
	lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
	start = next(i for i, line in enumerate(lines) if line.strip() == f"- name: {STEP_NAME}")
	end = next(i for i in range(start, len(lines)) if lines[i].strip() == "run: |")
	return "\n".join(lines[start:end])


def main() -> int:
	tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
	for test in tests:
		test()
	print(f"OK: {len(tests)} issue_pr_status partial-delivery tests passed")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
