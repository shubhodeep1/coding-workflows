"""Clean same-head skip in the review gate (issue #8952).

A Claude pool audit (2026-11-05..07) found seven e2e smoke PRs re-reviewed
68-113 times each on unchanged heads: every round ended with "Change status:
not-edited", and no head-keyed marker recorded that the head was already
reviewed clean. The editor-summary step now ends a clean summary with a
``review-autofix-clean:v1`` marker, and the gate skips another full review of
the same head, base and review-support SHA.

These tests pin:
  1. the wiring in ``.github/workflows/review_autofix.yml`` and the two step
     scripts;
  2. the embedded Python parser, run directly against comment fixtures;
  3. the whole gate step, run with a fake ``gh`` on PATH;
  4. the marker writer, run with a fake ``gh`` shell function.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from review_autofix_step_scripts import expanded_review_autofix_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"
GATE_SCRIPT = REPO_ROOT / "scripts" / "review_autofix_step_evaluate_gate.sh"
SUMMARY_SCRIPT = REPO_ROOT / "scripts" / "review_autofix_step_post_editor_summary.sh"
README = REPO_ROOT / "README.md"
FRAGMENT = REPO_ROOT / "agents.d" / "8952-clean-same-head-skip.md"

HEAD = "1" * 40
OTHER_HEAD = "2" * 40
BASE = "3" * 40
OTHER_BASE = "4" * 40
SUPPORT = "5" * 40
OTHER_SUPPORT = "6" * 40
PIPELINE = "workflow-pat-user"
MARKER_TIME = "2026-11-06T10:00:00Z"


def _clean_marker(head: str = HEAD, base: str = BASE, support: str = SUPPORT, run: str = "777") -> str:
	return f"<!-- review-autofix-clean:v1 head={head} base={base} support={support} run={run} -->"


def _summary_comment(marker: str | None = None, *, comment_id: int = 10, author: str = PIPELINE, created_at: str = MARKER_TIME, body: str | None = None) -> dict[str, object]:
	if body is None:
		body = "AI autofix editor summary\n\nChange status:\n- not-edited\n\n" + (marker if marker is not None else _clean_marker())
	return {"id": comment_id, "author_login": author, "author_type": "User", "created_at": created_at, "body": body}


def _parser_script() -> str:
	# The heredoc lives in gate_clean_run_parser (issue #12223).
	lines = GATE_SCRIPT.read_text(encoding="utf-8").splitlines()
	for idx, line in enumerate(lines):
		if "GATE_SUPPORT_SAME_CODE_SHA=" in line and "python3 - <<'PY'" in line:
			body: list[str] = []
			for inner in lines[idx + 1:]:
				if inner.strip() == "PY":
					return textwrap.dedent("\n".join(body))
				body.append(inner)
	raise AssertionError("clean same-head parser heredoc not found")


def _run_parser(tmp_path: Path, comments: object, *, head: str = HEAD, base: str = BASE, support: str = SUPPORT,
		clean_skip: str | None = None, same_code_support: str | None = None) -> tuple[int, dict[str, str]]:
	comments_file = tmp_path / "comments.json"
	comments_file.write_text(comments if isinstance(comments, str) else json.dumps(comments), encoding="utf-8")
	env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", CLEAN_MARKER_COMMENTS_FILE=str(comments_file), GATE_HEAD_SHA=head,
		GATE_BASE_SHA=base, GATE_SUPPORT_SHA=support, GATE_PR_NUMBER="42", GATE_MARKER_AUTHOR_LOGIN=PIPELINE)
	env.pop("GATE_SECURITY_PASS_CLEAN_SKIP", None)
	if clean_skip is not None:
		env["GATE_SECURITY_PASS_CLEAN_SKIP"] = clean_skip
	env.pop("GATE_SUPPORT_SAME_CODE_SHA", None)
	if same_code_support is not None:
		env["GATE_SUPPORT_SAME_CODE_SHA"] = same_code_support
	result = subprocess.run([sys.executable, "-"], input=_parser_script(), env=env, text=True, capture_output=True, check=False)
	return result.returncode, dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------


def _step_text(text: str, name: str) -> str:
	start = text.index(f"- name: {name}\n")
	end = text.find("\n      - name: ", start + 1)
	return text[start:end if end > 0 else len(text)]


def test_workflow_wires_the_switch_base_sha_and_writer_env() -> None:
	raw = WORKFLOW.read_text(encoding="utf-8")
	gate_job = raw[raw.index("\n  gate:\n"):raw.index("\n    steps:\n", raw.index("\n  gate:\n"))]
	assert "      base_sha: ${{ steps.evaluate.outputs.base_sha }}\n" in gate_job
	evaluate = _step_text(raw, "Evaluate review gate")
	assert "          AUTOFIX_SKIP_CLEAN_SAME_HEAD: ${{ vars.AUTOFIX_SKIP_CLEAN_SAME_HEAD }}\n" in evaluate
	terminal = evaluate.index("AUTOFIX_SKIP_TERMINAL_SAME_HEAD: ${{ vars.AUTOFIX_SKIP_TERMINAL_SAME_HEAD }}")
	assert evaluate.index("AUTOFIX_SKIP_CLEAN_SAME_HEAD: ${{ vars.AUTOFIX_SKIP_CLEAN_SAME_HEAD }}") - terminal < 400
	summary = _step_text(raw, "Post editor summary comment")
	assert "          AUTOFIX_CLEAN_MARKER_BASE_SHA: ${{ needs.gate.outputs.base_sha }}\n" in summary
	# The editor summary's head and support SHAs come from the codex-agent job env.
	assert "      AUTOFIX_FAILURE_HEAD_SHA: ${{ needs.gate.outputs.head_sha }}\n" in raw
	assert len(WORKFLOW.read_bytes()) < 480_000
	# The expanded workflow (step scripts inlined) still carries the gate body.
	assert "# ----- Clean same-head skip (issue #8952) -----" in expanded_review_autofix_text()


def test_gate_script_wiring() -> None:
	text = GATE_SCRIPT.read_text(encoding="utf-8")
	assert 'base_ref: (.base.ref // ""), base_sha: (.base.sha // ""), head_repo:' in text
	assert '"${AUTOFIX_SKIP_CLEAN_SAME_HEAD:-true}" = "false"' in text
	assert 'echo "base_sha=${pr_base_sha_gate}" >> "${GITHUB_OUTPUT}"' in text
	assert 'or ($b | contains("<!-- review-autofix-clean:v1 ")) or ($b | contains("<!-- ai:single-issue-security-pass:v1 ")) or ($b | contains("<!-- ai:freshness-ci-failed:v1 ")) or ($b | contains("<!-- ai:final-ci-failed:v1 ")) or ($b | contains("<!-- ai:final-ci-repair:v1 ")) or ($b | contains("<!-- ai:final-ci-repair-request:v1 "))) |' in text
	assert 'body: "", activity_only: true}))]' in text
	# Order: terminal same-head skip, clean same-head skip, fingerprint cap.
	block_start = text.index("# ----- Clean same-head skip (issue #8952) -----")
	block_end = text.index("# ----- Identical-failure fingerprint cap -----")
	assert text.index('SKIP_REASON="terminal_same_head"') < block_start < block_end
	block = text[block_start:block_end]
	# force-review does not bypass the clean skip (issue #8952, Q8: A).
	code = "\n".join(line for line in block.splitlines() if not line.lstrip().startswith("#"))
	assert "force-review" not in code and "pr_labels" not in code and "PR_TITLE" not in code
	assert 'echo "AUTOFIX_GATE_SKIP reason=clean_same_head pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} marker_run=${clean_marker_run} marker_comment_id=${clean_marker_comment_id}${clean_support_compare_suffix}"' in block
	assert 'SKIP_REASON="clean_same_head"' in block and 'GATE_SKIP_RECORDED="true"' in block
	# The reviews read runs only for a candidate.
	reviews = block.index("/pulls/${PR_NUMBER}/reviews")
	assert block.rindex('if [ "${clean_outcome}" = "candidate" ]; then', 0, reviews) > 0
	assert code.count("/reviews") == 1
	# The retarget clears the base SHA.
	retarget = text[text.index('pr_base_retargeted="true"'):]
	assert 'pr_base_sha_gate=""' in retarget[:400]


def test_summary_script_appends_the_marker_last() -> None:
	text = SUMMARY_SCRIPT.read_text(encoding="utf-8")
	# Issue #10057 inserts the unreachable-findings section before the
	# markers, and issue #10386 the withheld twin-parity section and its
	# marker, and issue #11344 the mirrored twin section; the clean marker
	# still comes last.
	assert '-f body="$(cat "${PR_EDITOR_COMMENT_FILE}")${unreachable_summary_section}${claude_twin_mirror_section}${claude_twin_section}${sandbox_excluded_marker_suffix}${claude_twin_marker_suffix}${clean_marker_suffix}"' in text
	assert "AUTOFIX_CLEAN_MARKER_BASE_SHA:-" in text


def test_docs_register_the_switch_and_log_prefixes() -> None:
	readme = README.read_text(encoding="utf-8")
	assert re.search(r"^\| `AUTOFIX_SKIP_CLEAN_SAME_HEAD` \| No \| `true` \| review_autofix \|", readme, re.MULTILINE)
	# Read the rendered agents text so the check survives the release fold,
	# which moves the fragment into agents.md and deletes it.
	sys.path.insert(0, str(Path(__file__).resolve().parent))
	from agents_doc import agents_text

	fragment = agents_text()
	for prefix in ("AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK", "AUTOFIX_CLEAN_SAME_HEAD_MARKER"):
		assert f"LOG_PREFIX.name={prefix}" in fragment


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def test_parser_returns_candidate_for_a_matching_trusted_marker(tmp_path: Path) -> None:
	rc, decision = _run_parser(tmp_path, [_summary_comment()])
	assert rc == 0
	assert decision["decision"] == "candidate" and decision["reason"] == "none"
	assert decision["marker_run"] == "777" and decision["marker_comment_id"] == "10"
	assert decision["marker_created_at"] == MARKER_TIME and decision["matching_markers"] == "1"


def test_parser_support_none_matches_only_an_empty_support_sha(tmp_path: Path) -> None:
	comments = [_summary_comment(_clean_marker(support="none"))]
	assert _run_parser(tmp_path, comments, support="")[1]["decision"] == "candidate"
	assert _run_parser(tmp_path, comments)[1]["reason"] == "support_changed"
	assert _run_parser(tmp_path, comments, support="garbage")[1]["reason"] == "support_changed"


def test_parser_no_skip_reasons(tmp_path: Path) -> None:
	human = {"id": 11, "author_login": "alice", "author_type": "User", "created_at": "2026-11-06T11:00:00Z", "body": "", "activity_only": True}
	cases = {
		"no_marker": ([_summary_comment(_clean_marker(head=OTHER_HEAD))], {}),
		"base_moved": ([_summary_comment()], {"base": OTHER_BASE}),
		"support_changed": ([_summary_comment()], {"support": OTHER_SUPPORT}),
		"freshness_ci_failed": ([
			{"id": 5, "author_login": PIPELINE, "author_type": "User", "created_at": "2026-11-05T00:00:00Z",
				"body": f"CI failed\n<!-- ai:freshness-ci-failed:v1 pr=42 head={HEAD} -->"},
			_summary_comment()], {}),
		"newer_failure_marker": ([_summary_comment(), {"id": 12, "author_login": PIPELINE, "author_type": "User",
			"created_at": "2026-11-06T12:00:00Z", "body": "**AI review/autofix encountered a post-editor failure**"}], {}),
		"newer_human_comment": ([_summary_comment(), human], {}),
	}
	for reason, (comments, overrides) in cases.items():
		rc, decision = _run_parser(tmp_path, comments, **overrides)
		assert rc == 0, reason
		assert decision["decision"] == "no_skip" and decision["reason"] == reason, (reason, decision)


def test_parser_partial_and_failure_markers_newer_than_the_marker_rearm(tmp_path: Path) -> None:
	for body in (f"x\n<!-- review-autofix-failure:v1 head={HEAD} reason=r fp={'a' * 64} degraded=0 run=9 -->",
			f"<!-- REVIEW_AUTOFIX_PARTIAL_V1 -->\n```text\nhead_sha={HEAD}\n```"):
		comments = [_summary_comment(), {"id": 13, "author_login": PIPELINE, "author_type": "User", "created_at": "2026-11-06T13:00:00Z", "body": body}]
		assert _run_parser(tmp_path, comments)[1]["reason"] == "newer_failure_marker"
	# An older failure is superseded by the clean marker.
	comments = [{"id": 3, "author_login": PIPELINE, "author_type": "User", "created_at": "2026-11-05T00:00:00Z", "body": "**AI review/autofix failed**"}, _summary_comment()]
	assert _run_parser(tmp_path, comments)[1]["decision"] == "candidate"


def _pass_comment(status: str, *, comment_id: int = 14, created_at: str = "2026-11-06T13:00:00Z", author: str = PIPELINE,
		head: str = HEAD) -> dict[str, object]:
	return {"id": comment_id, "author_login": author, "author_type": "User", "created_at": created_at,
		"body": f"Single-issue security pass: {status}\n\n<!-- ai:single-issue-security-pass:v1 status={status} head={head} cycle=1 -->"}


def test_parser_newer_security_pass_result_rearms(tmp_path: Path) -> None:
	for status in ("clean", "failed", "findings"):
		comments = [_summary_comment(), {"id": 14, "author_login": PIPELINE, "author_type": "User", "created_at": "2026-11-06T13:00:00Z",
			"body": f"Single-issue security pass: {status}\n\n<!-- ai:single-issue-security-pass:v1 status={status} head={HEAD} cycle=1 -->"}]
		assert _run_parser(tmp_path, comments)[1]["reason"] == "newer_security_pass_result", status
		# The clean exception (issue #10516) is off unless the shell turns it on.
		assert _run_parser(tmp_path, comments, clean_skip="false")[1]["reason"] == "newer_security_pass_result", status
		assert _run_parser(tmp_path, comments)[1]["security_pass_clean"] == "false", status
	# Issue #10516: with the switch on, findings and failed still re-arm...
	for status in ("failed", "findings"):
		decision = _run_parser(tmp_path, [_summary_comment(), _pass_comment(status)], clean_skip="true")[1]
		assert decision["decision"] == "no_skip" and decision["reason"] == "newer_security_pass_result", status
		assert decision["security_pass_clean"] == "false", status
	# ...and a newer trusted clean result for this head keeps the candidate.
	decision = _run_parser(tmp_path, [_summary_comment(), _pass_comment("clean")], clean_skip="true")[1]
	assert decision["decision"] == "candidate" and decision["reason"] == "none", decision
	assert decision["security_pass_clean"] == "true"
	# A pending marker that turned clean (older pending, newer clean) still counts.
	decision = _run_parser(tmp_path, [_summary_comment(), _pass_comment("pending", comment_id=13, created_at="2026-11-06T12:00:00Z"),
		_pass_comment("clean")], clean_skip="true")[1]
	assert decision["security_pass_clean"] == "true", decision
	rearm_cases = {
		"newer_pending": [_summary_comment(), _pass_comment("clean"), _pass_comment("pending", comment_id=15, created_at="2026-11-06T14:00:00Z")],
		"clean_then_findings": [_summary_comment(), _pass_comment("clean"), _pass_comment("findings", comment_id=15, created_at="2026-11-06T14:00:00Z")],
		"findings_then_clean": [_summary_comment(), _pass_comment("findings", comment_id=13, created_at="2026-11-06T12:00:00Z"), _pass_comment("clean")],
		"failed_then_clean": [_summary_comment(), _pass_comment("failed", comment_id=13, created_at="2026-11-06T12:00:00Z"), _pass_comment("clean")],
	}
	for name, comments in rearm_cases.items():
		decision = _run_parser(tmp_path, comments, clean_skip="true")[1]
		assert decision["decision"] == "no_skip" and decision["reason"] == "newer_security_pass_result", (name, decision)
		assert decision["security_pass_clean"] == "false", name
	# An untrusted clean marker is ignored by the pass check and re-arms as a human comment.
	decision = _run_parser(tmp_path, [_summary_comment(), dict(_pass_comment("clean"), author_login="mallory")], clean_skip="true")[1]
	assert decision["reason"] == "newer_human_comment" and decision["security_pass_clean"] == "false", decision
	# A trusted clean marker for another head: plain candidate, no route.
	decision = _run_parser(tmp_path, [_summary_comment(), _pass_comment("clean", head=OTHER_HEAD)], clean_skip="true")[1]
	assert decision["decision"] == "candidate" and decision["security_pass_clean"] == "false", decision
	# A clean result older than the clean review marker: plain candidate, no route.
	decision = _run_parser(tmp_path, [_summary_comment(), _pass_comment("clean", created_at="2026-11-05T13:00:00Z")], clean_skip="true")[1]
	assert decision["decision"] == "candidate" and decision["security_pass_clean"] == "false", decision
	# Earlier and later invalidators still win over a newer clean result.
	later_failure = {"id": 16, "author_login": PIPELINE, "author_type": "User", "created_at": "2026-11-06T14:00:00Z", "body": "**AI review/autofix failed**"}
	later_human = {"id": 17, "author_login": "alice", "author_type": "User", "created_at": "2026-11-06T14:00:00Z", "body": "", "activity_only": True}
	final_ci = {"id": 18, "author_login": "github-actions[bot]", "author_type": "Bot", "created_at": "2026-11-06T14:00:00Z",
		"body": f"x\n<!-- ai:final-ci-failed:v1 pr=42 head={HEAD} -->"}
	freshness = {"id": 5, "author_login": PIPELINE, "author_type": "User", "created_at": "2026-11-05T00:00:00Z",
		"body": f"x\n<!-- ai:freshness-ci-failed:v1 pr=42 head={HEAD} -->"}
	for extra, reason in ((later_failure, "newer_failure_marker"), (later_human, "newer_human_comment"),
			(final_ci, "final_ci_failed"), (freshness, "freshness_ci_failed")):
		decision = _run_parser(tmp_path, [_summary_comment(), _pass_comment("clean"), extra], clean_skip="true")[1]
		assert decision["decision"] == "no_skip" and decision["reason"] == reason, (reason, decision)
		assert decision["security_pass_clean"] == "false", reason
	# A pending marker (posted by the same run), another head or an older result does not re-arm.
	for body, created_at in ((f"x\n<!-- ai:single-issue-security-pass:v1 status=pending head={HEAD} cycle=1 -->", "2026-11-06T13:00:00Z"),
			(f"x\n<!-- ai:single-issue-security-pass:v1 status=clean head={OTHER_HEAD} cycle=1 -->", "2026-11-06T13:00:00Z"),
			(f"x\n<!-- ai:single-issue-security-pass:v1 status=clean head={HEAD} cycle=1 -->", "2026-11-05T13:00:00Z")):
		comments = [_summary_comment(), {"id": 15, "author_login": PIPELINE, "author_type": "User", "created_at": created_at, "body": body}]
		assert _run_parser(tmp_path, comments)[1]["decision"] == "candidate", body


def test_parser_missing_comment_time_fails_open(tmp_path: Path) -> None:
	human = {"id": 16, "author_login": "alice", "author_type": "User", "body": "", "activity_only": True}
	for created_at in (None, "", "2026-11"):
		record = dict(human)
		if created_at is not None:
			record["created_at"] = created_at
		decision = _run_parser(tmp_path, [_summary_comment(), record])[1]
		assert decision["decision"] == "no_skip" and decision["reason"] == "comment_time_unavailable", created_at


def test_parser_ignores_newer_bot_and_pipeline_activity(tmp_path: Path) -> None:
	comments = [
		_summary_comment(),
		{"id": 20, "author_login": "github-actions[bot]", "author_type": "Bot", "created_at": "2026-11-06T12:00:00Z", "body": "AI review/autofix failed"},
		{"id": 21, "author_login": PIPELINE.upper(), "author_type": "User", "created_at": "2026-11-06T12:00:00Z", "body": "", "activity_only": True},
	]
	assert _run_parser(tmp_path, comments)[1]["decision"] == "candidate"


def test_parser_rejects_untrusted_malformed_and_misplaced_markers(tmp_path: Path) -> None:
	rc, decision = _run_parser(tmp_path, [_summary_comment(author="mallory")])
	assert decision["reason"] == "no_marker" and decision["untrusted_markers"] == "1"
	bad_bodies = [
		"AI autofix editor summary\n" + _clean_marker() + "\nmore text after the marker",
		"AI autofix editor summary\n" + _clean_marker(run="abc"),
		"AI autofix editor summary\n" + _clean_marker().replace("head=", "head=X"),
		"Some other comment\n" + _clean_marker(),
	]
	for body in bad_bodies:
		rc, decision = _run_parser(tmp_path, [_summary_comment(body=body)])
		assert rc == 0 and decision["decision"] == "no_skip" and decision["reason"] == "no_marker", body
		assert decision["malformed_markers"] == "1", body


def test_parser_uses_the_newest_marker_for_the_head(tmp_path: Path) -> None:
	comments = [
		_summary_comment(_clean_marker(base=OTHER_BASE, run="1"), comment_id=1, created_at="2026-11-05T00:00:00Z"),
		_summary_comment(_clean_marker(run="2"), comment_id=2, created_at="2026-11-06T00:00:00Z"),
	]
	decision = _run_parser(tmp_path, comments)[1]
	assert decision["decision"] == "candidate" and decision["marker_run"] == "2"


def test_parser_exits_2_on_garbage(tmp_path: Path) -> None:
	assert _run_parser(tmp_path, "not json")[0] == 2
	assert _run_parser(tmp_path, {"not": "a list"})[0] == 2


def _final_ci_comment(*, created_at: str, author: str = "github-actions[bot]", author_type: str = "Bot", head: str = HEAD, pr: str = "42", comment_id: int = 30) -> dict[str, object]:
	return {"id": comment_id, "author_login": author, "author_type": author_type, "created_at": created_at,
		"body": f"**The final CI run failed on head `{head[:12]}`.**\n\n<!-- ai:final-ci-failed:v1 pr={pr} head={head} -->"}


def test_parser_final_ci_failed_marker_at_or_after_the_clean_marker_rearms(tmp_path: Path) -> None:
	# Final-CI hand-back (final-ci-failure-ci-fix plan, Phase 1).
	for created_at in (MARKER_TIME, "2026-11-06T12:00:00Z"):
		for author, author_type in (("github-actions[bot]", "Bot"), (PIPELINE, "User")):
			comments = [_summary_comment(), _final_ci_comment(created_at=created_at, author=author, author_type=author_type)]
			decision = _run_parser(tmp_path, comments)[1]
			assert decision["decision"] == "no_skip" and decision["reason"] == "final_ci_failed", (created_at, author, decision)


def test_parser_final_ci_failed_marker_that_cannot_rearm(tmp_path: Path) -> None:
	cases = [
		# Older than the clean marker: a review already ran after the failure.
		_final_ci_comment(created_at="2026-11-05T00:00:00Z"),
		# Untrusted authors.
		_final_ci_comment(created_at="2026-11-06T12:00:00Z", author="mallory", author_type="Bot"),
		_final_ci_comment(created_at="2026-11-06T12:00:00Z", author="github-actions[bot]", author_type="User"),
		# Another head or PR.
		_final_ci_comment(created_at="2026-11-06T12:00:00Z", head=OTHER_HEAD),
		_final_ci_comment(created_at="2026-11-06T12:00:00Z", pr="43"),
	]
	for comment in cases:
		decision = _run_parser(tmp_path, [_summary_comment(), comment])[1]
		# A newer non-Bot comment still re-arms through newer_human_comment.
		expected = "newer_human_comment" if comment["author_type"] == "User" else "none"
		assert decision["reason"] == expected, (comment, decision)


# ---------------------------------------------------------------------------
# Whole gate step with a fake gh
# ---------------------------------------------------------------------------

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
fixture = json.load(open(os.environ["FAKE_GH_FIXTURE"]))
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as log:
	log.write(json.dumps(args) + "\n")
endpoint = next((arg for arg in args[1:] if arg.startswith("repos/") or arg == "user"), "")
jq = args[args.index("--jq") + 1] if "--jq" in args else None
def emit(value):
	if jq:
		# Like gh --jq: a string result prints raw, anything else as JSON.
		print(subprocess.run(["jq", "-r", "-c", jq], input=json.dumps(value), text=True, capture_output=True, check=True).stdout, end="")
		sys.exit(0)
	print(json.dumps(value))
	sys.exit(0)
if endpoint == "user":
	print(fixture.get("login", "workflow-pat-user"))
	sys.exit(0)
if endpoint.endswith("/pulls/42"):
	# Successive reads take pr_sequence entries (issue #12223), then pr.
	sequence = fixture.get("pr_sequence") or []
	reads = sum(1 for line in open(os.environ["FAKE_GH_LOG"]) if line.strip() and "/pulls/42\"" in line)
	if reads <= len(sequence):
		if sequence[reads - 1] == "fail":
			sys.exit(1)
		pr = dict(fixture["pr"])
		pr.update(sequence[reads - 1])
		emit(pr)
	emit(fixture["pr"])
if "/compare/" in endpoint:
	if fixture.get("compare_fail") or "compare" not in fixture:
		sys.exit(1)
	emit(fixture["compare"])
if endpoint.endswith("/issues/42/comments"):
	emit(fixture.get("comments", []))
if endpoint.endswith("/pulls/42/reviews"):
	if fixture.get("reviews_fail"):
		sys.exit(1)
	emit(fixture.get("reviews", []))
if "/commits/" in endpoint and "/check-runs" in endpoint:
	if fixture.get("check_runs_fail"):
		sys.exit(1)
	if "check_runs_pages" in fixture and jq:
		# Like gh --paginate --jq: the filter runs once per page.
		for page in fixture["check_runs_pages"]:
			print(subprocess.run(["jq", "-r", "-c", jq], input=json.dumps({"check_runs": page}), text=True, capture_output=True, check=True).stdout, end="")
		sys.exit(0)
	emit({"check_runs": fixture.get("check_runs", [])})
if "/commits/" in endpoint and "/statuses" not in endpoint and "commit" in fixture:
	emit(fixture["commit"])
if "/commits/" in endpoint and "/statuses" in endpoint:
	if fixture.get("statuses_fail"):
		sys.exit(1)
	emit(fixture.get("statuses", []))
if endpoint.endswith("/pulls/42/files"):
	emit(fixture.get("files", [{"filename": "scripts/tool.sh", "status": "modified"}]))
sys.exit(2)
'''


def _gate_fixture(**overrides: object) -> dict:
	pr = {"state": "open", "merged": False, "head": {"ref": "ai/issue-42", "sha": HEAD, "repo": {"full_name": "o/r"}},
		"base": {"ref": "main", "sha": BASE}, "updated_at": "2026-11-06T09:00:00Z", "labels": [],
		"additions": 400, "deletions": 50, "changed_files": 1, "mergeable": True, "mergeable_state": "clean",
		"title": "Test", "body": ""}
	pr.update(overrides.pop("pr", {}))
	raw_comments = [{"id": 10, "user": {"login": PIPELINE, "type": "User"}, "created_at": MARKER_TIME, "author_association": "OWNER",
		"body": "AI autofix editor summary\n\nChange status:\n- not-edited\n\n" + _clean_marker()}]
	fixture = {"pr": pr, "comments": raw_comments, "reviews": []}
	fixture.update(overrides)
	return fixture


def _run_gate(tmp_path: Path, fixture: dict, **env_overrides: str) -> tuple[subprocess.CompletedProcess, dict[str, str], list[list[str]]]:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text(FAKE_GH, encoding="utf-8")
	gh.chmod(0o755)
	# No test waits on the null-mergeable re-read: sleep only logs its argument.
	sleep_shim = bin_dir / "sleep"
	sleep_shim.write_text(f'#!/bin/sh\necho "$1" >> "{tmp_path / "sleep.log"}"\n', encoding="utf-8")
	sleep_shim.chmod(0o755)
	(tmp_path / "sleep.log").write_text("", encoding="utf-8")
	fixture_file = tmp_path / "fixture.json"
	fixture_file.write_text(json.dumps(fixture), encoding="utf-8")
	log = tmp_path / "calls.log"
	log.write_text("", encoding="utf-8")
	output_file = tmp_path / "output.txt"
	output_file.write_text("", encoding="utf-8")
	work = tmp_path / "work"
	work.mkdir(exist_ok=True)
	env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_GH_FIXTURE=str(fixture_file), FAKE_GH_LOG=str(log),
		GITHUB_OUTPUT=str(output_file), GITHUB_ENV=str(tmp_path / "github_env"), RUNNER_TEMP=str(tmp_path), REPOSITORY="o/r",
		PR_NUMBER="42", PR_IS_DRAFT="false", PR_SKIP_AI="false", PR_TITLE="Test", PR_BODY="", EVENT_NAME="workflow_dispatch",
		EVENT_ACTION="", FINGERPRINT_CAP_SUPPORT_VERIFIED="false", REVIEW_SUPPORT_SHA=SUPPORT, PYTHONDONTWRITEBYTECODE="1")
	for key in ("AUTOFIX_SKIP_CLEAN_SAME_HEAD", "AUTOFIX_SKIP_TERMINAL_SAME_HEAD", "FORCE_RB_JUDGE", "POST_SYNC_TEST_REPAIR", "GH_API_RETRY_HELPERS", "HEAD_GATE_HELPER_VERIFIED", "RETARGET_HELPER_VERIFIED"):
		env.pop(key, None)
	env.update(env_overrides)
	result = subprocess.run(["bash", str(GATE_SCRIPT)], env=env, cwd=work, capture_output=True, text=True, check=False)
	outputs = dict(line.split("=", 1) for line in output_file.read_text(encoding="utf-8").splitlines() if "=" in line)
	calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
	return result, outputs, calls


def _reviews_calls(calls: list[list[str]]) -> int:
	return sum(1 for call in calls if any(arg.endswith("/pulls/42/reviews") for arg in call))


def _check_runs_calls(calls: list[list[str]]) -> int:
	return sum(1 for call in calls if any("/check-runs" in arg for arg in call))


def test_gate_skips_a_clean_same_head(tmp_path: Path) -> None:
	result, outputs, calls = _run_gate(tmp_path, _gate_fixture())
	assert result.returncode == 0, result.stderr
	assert outputs["should_run"] == "false" and outputs["skip_reason"] == "clean_same_head"
	assert outputs["deterministic_skip"] == "false" and outputs["base_sha"] == BASE
	assert f"AUTOFIX_GATE_SKIP reason=clean_same_head pr=42 head_sha={HEAD} marker_run=777 marker_comment_id=10" in result.stdout
	assert result.stdout.count("AUTOFIX_GATE_SKIP ") == 1
	assert _reviews_calls(calls) == 1 and _check_runs_calls(calls) == 1
	assert sum(1 for call in calls if any(arg.endswith("/issues/42/comments") for arg in call)) == 1
	assert not any("POST" in call for call in calls)


def test_gate_force_review_label_does_not_bypass_an_existing_clean_marker(tmp_path: Path) -> None:
	fixture = _gate_fixture(pr={"labels": [{"name": "force-review"}]})
	result, outputs, _ = _run_gate(tmp_path, fixture)
	assert outputs["skip_reason"] == "clean_same_head", result.stdout
	fixture["comments"] = []
	result, outputs, calls = _run_gate(tmp_path, fixture)
	assert outputs["should_run"] == "true", result.stdout
	assert "AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason=no_marker" in result.stdout
	assert _reviews_calls(calls) == 0


def test_gate_runs_when_preconditions_fail(tmp_path: Path) -> None:
	cases = [
		("disabled", _gate_fixture(), {"AUTOFIX_SKIP_CLEAN_SAME_HEAD": "false"}),
		("force_rb_judge", _gate_fixture(), {"FORCE_RB_JUDGE": "true"}),
		("post_sync_test_repair", _gate_fixture(), {"POST_SYNC_TEST_REPAIR": "true"}),
		("reopened", _gate_fixture(), {"EVENT_NAME": "pull_request", "EVENT_ACTION": "reopened"}),
		("mergeable_not_true", _gate_fixture(pr={"mergeable": False, "mergeable_state": "dirty"}), {}),
		("mergeable_not_true", _gate_fixture(pr={"mergeable": None}), {}),
		("base_sha_unavailable", _gate_fixture(pr={"base": {"ref": "main"}}), {}),
	]
	for reason, fixture, env in cases:
		result, outputs, calls = _run_gate(tmp_path, fixture, **env)
		assert result.returncode == 0, result.stderr
		assert outputs["should_run"] == "true" and outputs["skip_reason"] != "clean_same_head", (reason, result.stdout)
		assert f"AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason={reason} pr=42" in result.stdout, (reason, result.stdout)
		assert _reviews_calls(calls) == 0 and _check_runs_calls(calls) == 0


def test_gate_runs_on_head_base_support_or_newer_activity(tmp_path: Path) -> None:
	human = {"id": 11, "user": {"login": "alice", "type": "User"}, "created_at": "2026-11-06T11:00:00Z", "body": "please look again"}
	cases = [
		("no_marker", _gate_fixture(pr={"head": {"ref": "ai/issue-42", "sha": OTHER_HEAD, "repo": {"full_name": "o/r"}}}), {}),
		("base_moved", _gate_fixture(pr={"base": {"ref": "main", "sha": OTHER_BASE}}), {}),
		("support_changed", _gate_fixture(), {"REVIEW_SUPPORT_SHA": OTHER_SUPPORT}),
		("newer_human_comment", _gate_fixture(), {}),
		("newer_review", _gate_fixture(reviews=[{"id": 1, "user": {"login": "alice", "type": "User"}, "submitted_at": "2026-11-06T11:00:00Z", "state": "COMMENTED"}]), {}),
	]
	cases[3][1]["comments"].append(human)
	for reason, fixture, env in cases:
		result, outputs, _ = _run_gate(tmp_path, fixture, **env)
		assert result.returncode == 0, result.stderr
		assert outputs["should_run"] == "true", (reason, result.stdout)
		assert f"AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason={reason} pr=42" in result.stdout, (reason, result.stdout)
	# Pipeline, Bot and pending reviews do not re-arm.
	fixture = _gate_fixture(reviews=[
		{"id": 2, "user": {"login": PIPELINE, "type": "User"}, "submitted_at": "2026-11-06T11:00:00Z", "state": "COMMENTED"},
		{"id": 3, "user": {"login": "x[bot]", "type": "Bot"}, "submitted_at": "2026-11-06T11:00:00Z", "state": "COMMENTED"},
		{"id": 4, "user": {"login": "alice", "type": "User"}, "state": "PENDING"},
		{"id": 5, "user": {"login": "alice", "type": "User"}, "submitted_at": "2026-11-05T11:00:00Z", "state": "APPROVED"},
	])
	assert _run_gate(tmp_path, fixture)[1]["skip_reason"] == "clean_same_head"


def test_gate_fails_open_on_lookup_errors(tmp_path: Path) -> None:
	result, outputs, _ = _run_gate(tmp_path, _gate_fixture(reviews_fail=True))
	assert outputs["should_run"] == "true"
	assert "AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=error reason=reviews_api_error pr=42" in result.stdout
	result, outputs, _ = _run_gate(tmp_path, _gate_fixture(login=""))
	assert outputs["should_run"] == "true"
	assert "AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=error reason=marker_author_unavailable pr=42" in result.stdout


def test_gate_ignores_an_untrusted_clean_marker(tmp_path: Path) -> None:
	fixture = _gate_fixture()
	fixture["comments"][0]["user"]["login"] = "mallory"
	result, outputs, calls = _run_gate(tmp_path, fixture)
	assert outputs["should_run"] == "true"
	assert "outcome=no_skip reason=no_marker" in result.stdout and "untrusted_markers=1" in result.stdout
	assert _reviews_calls(calls) == 0


def _security_pass_gate_fixture(status: str = "clean", *, author: str = PIPELINE, head: str = HEAD, **overrides: object) -> dict:
	fixture = _gate_fixture(**overrides)
	fixture["comments"].append({"id": 5, "user": {"login": author, "type": "User"}, "created_at": "2026-11-06T12:00:00Z",
		"body": f"Single-issue security pass: {status}\n\n<!-- ai:single-issue-security-pass:v1 status={status} head={head} cycle=1 -->"})
	return fixture


# Env the clean-security-pass route needs (issue #10516): the skip job can run the pass.
_CLEAN_PASS_ROUTE_ENV = {"SINGLE_ISSUE_SECURITY_PASS_ENABLED": "true", "DEFAULT_BRANCH": "main", "AUTOFIX_SKIP_RUNS_SECURITY_PASS": "true"}


def test_gate_keeps_security_pass_results_and_rearms(tmp_path: Path) -> None:
	# Switch off (or unrecognised): a clean result re-arms exactly as before #10516.
	for value in ("false", "FALSE", "maybe"):
		result, outputs, calls = _run_gate(tmp_path, _security_pass_gate_fixture(), **_CLEAN_PASS_ROUTE_ENV,
			REVIEW_SKIP_PANEL_AFTER_CLEAN_SECURITY_PASS_ENABLED=value)
		assert outputs["should_run"] == "true", (value, result.stdout)
		assert outputs["deterministic_skip"] == "false" and outputs["det_skip_security_pass"] == "false"
		line = next(line for line in result.stdout.splitlines() if line.startswith("AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK "))
		assert line == f"AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason=newer_security_pass_result pr=42 head_sha={HEAD} matching_markers=1 untrusted_markers=0 malformed_markers=0", line
		assert _reviews_calls(calls) == 0
		assert ("REVIEW_SKIP_PANEL_AFTER_CLEAN_SECURITY_PASS_ENABLED has an unrecognised value" in result.stdout) == (value == "maybe")
	# Switch on: findings and failed results still re-arm the full review.
	for status in ("findings", "failed"):
		result, outputs, calls = _run_gate(tmp_path, _security_pass_gate_fixture(status), **_CLEAN_PASS_ROUTE_ENV)
		assert outputs["should_run"] == "true" and outputs["deterministic_skip"] == "false", (status, result.stdout)
		assert f"AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason=newer_security_pass_result pr=42 head_sha={HEAD} matching_markers=1" in result.stdout
		assert "route_block=" not in result.stdout and _reviews_calls(calls) == 0


def test_gate_security_pass_clean_routes_to_the_deterministic_skip_merge(tmp_path: Path) -> None:
	# PR #10514 / #10462: the clean audit re-dispatched the review, which re-ran the panel.
	result, outputs, calls = _run_gate(tmp_path, _security_pass_gate_fixture(), **_CLEAN_PASS_ROUTE_ENV)
	assert result.returncode == 0, result.stderr
	assert outputs["should_run"] == "false" and outputs["skip_reason"] == "security_pass_clean_same_head", result.stdout
	assert outputs["deterministic_skip"] == "true" and outputs["det_skip_reason"] == "security_pass_clean_same_head"
	assert outputs["det_skip_security_pass"] == "true"
	pr_json = json.loads(outputs["det_skip_security_pass_pr_json"])
	assert pr_json["head"]["sha"] == HEAD and pr_json["base"]["ref"] == "main"
	assert (f"AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=skip reason=security_pass_clean_same_head pr=42 head_sha={HEAD} "
		"marker_run=777 marker_comment_id=10 matching_markers=1") in result.stdout
	assert f"AUTOFIX_GATE_SKIP reason=security_pass_clean_same_head pr=42 head_sha={HEAD} marker_run=777 marker_comment_id=10" in result.stdout
	assert result.stdout.count("AUTOFIX_GATE_SKIP ") == 1
	assert "AUTOFIX_GATE_DET_SKIP_SECURITY_PASS pr=42 candidate=security_pass_clean_same_head route=skip_job" in result.stdout
	assert outputs["final_ci_repair"] == "false"
	# The gate writes nothing and starts no second audit: the skip job's pass
	# reads the clean marker and returns hold=false.
	assert not any("POST" in call for call in calls)
	assert not any(call[:2] == ["workflow", "run"] for call in calls)
	assert _reviews_calls(calls) == 1


def test_gate_security_pass_clean_rearms_for_untrusted_or_other_head(tmp_path: Path) -> None:
	result, outputs, _ = _run_gate(tmp_path, _security_pass_gate_fixture(author="mallory"), **_CLEAN_PASS_ROUTE_ENV)
	assert outputs["should_run"] == "true" and outputs["deterministic_skip"] == "false", result.stdout
	assert "outcome=no_skip reason=newer_human_comment" in result.stdout
	# A trusted clean audit of another head is not this head's audit: the plain
	# clean_same_head skip (no merge route), as before #10516, once the head
	# gate is a pipeline success (issue #11104).
	fixture = _security_pass_gate_fixture(head=OTHER_HEAD)
	fixture["statuses"] = [_HEAD_GATE_SUCCESS]
	result, outputs, _ = _run_gate(tmp_path, fixture, **_CLEAN_PASS_ROUTE_ENV)
	assert outputs["skip_reason"] == "clean_same_head" and outputs["deterministic_skip"] == "false", result.stdout
	assert "security_pass_clean_same_head" not in result.stdout
	# Without that success the head has no pass result of its own: issue #11104 re-arms it.
	result, outputs, _ = _run_gate(tmp_path, _security_pass_gate_fixture(head=OTHER_HEAD), **_CLEAN_PASS_ROUTE_ENV)
	assert outputs["skip_reason"] == "security_pass_missing_same_head", result.stdout
	assert "security_pass_clean_same_head" not in result.stdout


def test_gate_security_pass_clean_keeps_the_other_invalidators(tmp_path: Path) -> None:
	extras = {
		"newer_failure_marker": {"id": 6, "user": {"login": PIPELINE, "type": "User"}, "created_at": "2026-11-06T13:00:00Z", "body": "**AI review/autofix failed**"},
		"final_ci_failed": {"id": 7, "user": {"login": "github-actions[bot]", "type": "Bot"}, "created_at": "2026-11-06T13:00:00Z",
			"body": f"x\n\n<!-- ai:final-ci-failed:v1 pr=42 head={HEAD} -->"},
		"freshness_ci_failed": {"id": 4, "user": {"login": PIPELINE, "type": "User"}, "created_at": "2026-11-05T00:00:00Z",
			"body": f"x\n<!-- ai:freshness-ci-failed:v1 pr=42 head={HEAD} -->"},
		"newer_human_comment": {"id": 8, "user": {"login": "alice", "type": "User"}, "created_at": "2026-11-06T13:00:00Z", "body": "please look again"},
	}
	for reason, extra in extras.items():
		fixture = _security_pass_gate_fixture()
		fixture["comments"].append(extra)
		result, outputs, _ = _run_gate(tmp_path, fixture, **_CLEAN_PASS_ROUTE_ENV)
		assert outputs["should_run"] == "true", (reason, result.stdout)
		assert outputs["skip_reason"] != "security_pass_clean_same_head" and outputs["deterministic_skip"] == "false", reason
		assert f"AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason={reason} pr=42" in result.stdout, (reason, result.stdout)
	fixture = _security_pass_gate_fixture(reviews=[{"id": 1, "user": {"login": "alice", "type": "User"}, "submitted_at": "2026-11-06T13:00:00Z", "state": "COMMENTED"}])
	result, outputs, _ = _run_gate(tmp_path, fixture, **_CLEAN_PASS_ROUTE_ENV)
	assert outputs["should_run"] == "true" and outputs["deterministic_skip"] == "false"
	assert "AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason=newer_review pr=42" in result.stdout


@pytest.mark.parametrize(("fixture_kwargs", "env", "block"), [
	({"pr": {"labels": [{"name": "force-review"}]}}, {}, "force_review"),
	# The clean pass dispatches with only pr_number: PR_TITLE is empty and the title comes from the PR read.
	({"pr": {"title": "Test [force-review]"}}, {"PR_TITLE": ""}, "force_review"),
	({"pr": {"mergeable_state": "dirty"}}, {}, "conflict"),
	({"pr": {"head": {"ref": "ai-sync/stable", "sha": HEAD, "repo": {"full_name": "o/r"}}}}, {}, "workflow_sync_head"),
	({}, {"SINGLE_ISSUE_SECURITY_PASS_ENABLED": "false"}, "security_pass_not_eligible"),
	({"pr": {"base": {"ref": "release", "sha": BASE}}}, {}, "security_pass_not_eligible"),
	({"pr": {"labels": [{"name": "e2e-smoke-test"}]}}, {}, "security_pass_not_eligible"),
	({}, {"AUTOFIX_SKIP_RUNS_SECURITY_PASS": "false"}, "skip_job_pass_off"),
	({"pr": {"labels": [{"name": "ai:security-pass-failed"}]}}, {}, "security_pass_failed"),
], ids=["force_review_label", "force_review_title", "conflict", "workflow_sync_head", "pass_disabled", "other_base", "smoke", "skip_job_pass_off",
	"security_pass_failed"])
def test_gate_security_pass_clean_not_routed_when_blocked(tmp_path: Path, fixture_kwargs: dict, env: dict, block: str) -> None:
	result, outputs, _ = _run_gate(tmp_path, _security_pass_gate_fixture(**fixture_kwargs), **{**_CLEAN_PASS_ROUTE_ENV, **env})
	assert outputs["should_run"] == "true", result.stdout + result.stderr
	assert outputs["skip_reason"] != "security_pass_clean_same_head"
	assert f"AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason=newer_security_pass_result pr=42 head_sha={HEAD} " in result.stdout
	assert f" route_block={block}" in result.stdout, result.stdout
	assert "outcome=skip reason=security_pass_clean_same_head" not in result.stdout


def test_security_pass_clean_switch_wiring() -> None:
	raw = WORKFLOW.read_text(encoding="utf-8")
	evaluate = _step_text(raw, "Evaluate review gate")
	assert ("          REVIEW_SKIP_PANEL_AFTER_CLEAN_SECURITY_PASS_ENABLED: "
		"${{ vars.REVIEW_SKIP_PANEL_AFTER_CLEAN_SECURITY_PASS_ENABLED || 'true' }}\n") in evaluate
	script = GATE_SCRIPT.read_text(encoding="utf-8")
	assert '"${REVIEW_SKIP_PANEL_AFTER_CLEAN_SECURITY_PASS_ENABLED:-true}"' in script
	# The route is applied after the deterministic-skip initialisation.
	init = script.index('DET_SKIP_SECURITY_PASS_REQUIRED="false"\n')
	apply = script.index('if [ "${clean_same_head_security_pass_route}" = "true" ]; then')
	assert init < apply < script.index('FORCE_REVIEW="false"', init)
	readme = README.read_text(encoding="utf-8")
	assert re.search(r"^\| `REVIEW_SKIP_PANEL_AFTER_CLEAN_SECURITY_PASS_ENABLED` \| No \| `true` \|", readme, re.MULTILINE)


def test_gate_freshness_ci_failed_marker_rearms(tmp_path: Path) -> None:
	fixture = _gate_fixture()
	fixture["comments"].append({"id": 4, "user": {"login": PIPELINE, "type": "User"}, "created_at": "2026-11-05T00:00:00Z",
		"body": f"CI failed after the update.\n<!-- ai:freshness-ci-failed:v1 pr=42 head={HEAD} -->"})
	result, outputs, _ = _run_gate(tmp_path, fixture)
	assert outputs["should_run"] == "true"
	assert "outcome=no_skip reason=freshness_ci_failed" in result.stdout


def test_gate_final_ci_failed_marker_rearms(tmp_path: Path) -> None:
	fixture = _gate_fixture()
	fixture["comments"].append({"id": 40, "user": {"login": "github-actions[bot]", "type": "Bot"}, "created_at": "2026-11-06T12:00:00Z",
		"author_association": "NONE", "body": f"**The final CI run failed on head `x`.**\n\n<!-- ai:final-ci-failed:v1 pr=42 head={HEAD} -->"})
	result, outputs, calls = _run_gate(tmp_path, fixture)
	assert outputs["should_run"] == "true", result.stdout + result.stderr
	assert "AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason=final_ci_failed pr=42" in result.stdout
	assert _reviews_calls(calls) == 0


# ---------------------------------------------------------------------------
# Marker writer
# ---------------------------------------------------------------------------

FAKE_GH_FUNC = """gh() {
  local prev="" arg
  for arg in "$@"; do
    if [ "${prev}" = "-f" ] && [ "${arg#body=}" != "${arg}" ]; then
      printf '%s' "${arg#body=}" > "${FAKE_GH_BODY_FILE}"
    fi
    prev="${arg}"
  done
  return 0
}
gh_retry() { "$@"; }
"""


def _editor_summary(status: str = "not-edited", ignored: str = "- none") -> str:
	return (
		"Changes made:\n- none\n\n"
		f"Change status:\n- {status}\n\n"
		"Already satisfied (suggested but already present):\n- none\n\n"
		f"Ignored suggestions (with short reason):\n{ignored}\n\n"
		"Reviewer files processed:\n- previous_reviews/review_1.md — used\n\n"
		"Regression fingerprint:\n- none\n\n"
		"Runtime failure path:\n- none\n"
	)


def _run_writer(tmp_path: Path, summary: str, *, committed: str = "- none\n", gh_func: str = FAKE_GH_FUNC, **env_overrides: str) -> tuple[subprocess.CompletedProcess, str]:
	support_dir = tmp_path / "support"
	support_dir.mkdir(exist_ok=True)
	(support_dir / "gh_helpers.sh").write_text(gh_func, encoding="utf-8")
	summary_file = tmp_path / "editor_summary.txt"
	summary_file.write_text(summary, encoding="utf-8")
	committed_file = tmp_path / "committed.txt"
	committed_file.write_text(committed, encoding="utf-8")
	body_file = tmp_path / "body.txt"
	if body_file.exists():
		body_file.unlink()
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1",
		"FAKE_GH_BODY_FILE": str(body_file), "SUPPORT_SCRIPTS_DIR": str(support_dir), "RUNTIME_DIR": str(tmp_path),
		"EDITOR_SUMMARY_FILE": str(summary_file), "COMMITTED_FILES_FILE": str(committed_file),
		"PR_EDITOR_COMMENT_FILE": str(tmp_path / "comment.txt"), "GITHUB_ENV": str(tmp_path / "github_env"),
		"PR_NUMBER": "42", "AUTOFIX_STEP_REPOSITORY": "o/r", "AUTOFIX_STEP_SERVER_URL": "https://github.com",
		"AUTOFIX_STEP_RUN_ID": "777", "GITHUB_RUN_ID": "777", "AUTOFIX_FAILURE_HEAD_SHA": HEAD,
		"AUTOFIX_CLEAN_MARKER_BASE_SHA": BASE, "REVIEW_SUPPORT_SHA": SUPPORT,
		"AUTOFIX_FAILURE_HEAL_PY": str(REPO_ROOT / "scripts" / "workflow_failure_heal.py"),
	}
	env.update(env_overrides)
	result = subprocess.run(["bash", str(SUMMARY_SCRIPT)], env=env, capture_output=True, text=True, timeout=120, check=False)
	return result, body_file.read_text(encoding="utf-8") if body_file.exists() else ""


def test_writer_appends_the_marker_on_a_clean_review(tmp_path: Path) -> None:
	result, body = _run_writer(tmp_path, _editor_summary())
	assert result.returncode == 0, result.stderr
	assert body.startswith("AI autofix editor summary")
	assert [line for line in body.splitlines() if line.strip()][-1] == _clean_marker()
	assert f"AUTOFIX_CLEAN_SAME_HEAD_MARKER outcome=written reason=none pr=42 head={HEAD}" in result.stdout
	# The gate parser accepts what the writer posts.
	comments = [{"id": 1, "author_login": PIPELINE, "author_type": "User", "created_at": MARKER_TIME, "body": body}]
	assert _run_parser(tmp_path, comments)[1]["decision"] == "candidate"


def test_writer_support_none_without_a_support_sha(tmp_path: Path) -> None:
	_, body = _run_writer(tmp_path, _editor_summary(), REVIEW_SUPPORT_SHA="")
	assert body.rstrip().endswith(_clean_marker(support="none"))


def test_writer_skips_the_marker_off_the_clean_path(tmp_path: Path) -> None:
	cases = [
		("not_not_edited", _editor_summary(status="edited"), {}, "- none\n"),
		("committed", _editor_summary(), {}, "- scripts/tool.sh\n"),
		("committed", _editor_summary(), {"DID_COMMIT": "true"}, "- none\n"),
		("sandbox_excluded", _editor_summary(ignored='- fix in .claude/docs/x.md — "sandbox-excluded path"'), {}, "- none\n"),
		("sandbox_excluded", _editor_summary(ignored='- fix in .claude/docs/x.md — "sandbox-excluded path"'), {"AUTOFIX_FAILURE_HEAL_PY": ""}, "- none\n"),
		("head_unavailable", _editor_summary(), {"AUTOFIX_FAILURE_HEAD_SHA": "abc"}, "- none\n"),
		("base_unavailable", _editor_summary(), {"AUTOFIX_CLEAN_MARKER_BASE_SHA": ""}, "- none\n"),
		("run_unavailable", _editor_summary(), {"AUTOFIX_STEP_RUN_ID": "x"}, "- none\n"),
	]
	for reason, summary, env, committed in cases:
		result, body = _run_writer(tmp_path, summary, committed=committed, **env)
		assert result.returncode == 0, (reason, result.stderr)
		assert "review-autofix-clean:v1" not in body, reason
		assert f"AUTOFIX_CLEAN_SAME_HEAD_MARKER outcome=not_written reason={reason} pr=42" in result.stdout, (reason, result.stdout)


def test_writer_skips_the_marker_for_the_fallback_summary(tmp_path: Path) -> None:
	result, body = _run_writer(tmp_path, "", committed="- none\n")
	assert result.returncode == 0, result.stderr
	assert "review-autofix-clean:v1" not in body
	assert "AUTOFIX_CLEAN_SAME_HEAD_MARKER outcome=not_written reason=fallback" in result.stdout


# ---------------------------------------------------------------------------
# Stale ai:review-blocked clear after a clean review (issue #9369 / #9716)
# ---------------------------------------------------------------------------

FAKE_GH_STALE_FUNC = """gh() {
  local prev="" arg
  printf '%s ' "${@//$'\\n'/ }" >> "${FAKE_GH_LOG}"
  printf '\\n' >> "${FAKE_GH_LOG}"
  for arg in "$@"; do
    if [ "${prev}" = "-f" ] && [ "${arg#body=}" != "${arg}" ]; then
      printf '%s' "${arg#body=}" > "${FAKE_GH_BODY_FILE}"
    fi
    prev="${arg}"
  done
  if [ "${1:-}" = "api" ] && [ "${2:-}" = "user" ]; then
    [ -n "${FAKE_GH_USER_LOGIN:-}" ] || return 1
    printf '%s\\n' "${FAKE_GH_USER_LOGIN}"
    return 0
  fi
  if [ "${2:-}" = "-X" ] && [ "${3:-}" = "DELETE" ]; then
    case "${FAKE_GH_DELETE_MODE:-ok}" in
      ok) return 0 ;;
      404) echo "gh: Not Found (HTTP 404)" >&2; return 1 ;;
      notfound) echo "gh: not found (AI_COMMENT_SIG shim)" >&2; return 127 ;;
      *) printf '%s\\n' "::error::gh command failed after 5 attempts: api -X DELETE" "::warning::  stderr: gh: Server Error (HTTP 500)" >&2; return 1 ;;
    esac
  fi
  return 0
}
gh_retry() { "$@"; }
"""

STALE_LINE = "REVIEW_BLOCKED_STALE_CLEAR "
DELETE_URL = "repos/o/r/issues/42/labels/ai%3Areview-blocked"


def _cap_comment(head: str = OTHER_HEAD, support: str | None = SUPPORT, *, comment_id: int = 20, author: str = PIPELINE,
		pr_label: bool = True, inline: bool = False) -> dict[str, object]:
	support_field = f" support={support}" if support else ""
	marker = f"<!-- review-autofix-failure-cap:v1 head={head} fp={'b' * 16} reason=reviewers_failed count=3{support_field} -->"
	labeled = "this pull request (no linked issue found)" if pr_label else "linked issue(s) #7"
	body = f"**AI review/autofix stopped: identical failure repeated**\n\nLabeled `ai:review-blocked`: {labeled}.\n\n"
	body += f"Quoted from an older run: {marker} (see above)" if inline else marker
	return {"id": comment_id, "user": {"login": author, "type": "User"}, "body": body}


def _run_stale_clear(tmp_path: Path, comments: list[dict[str, object]], *, labels: tuple[str, ...] = ("ai:review-blocked",),
		user_login: str = PIPELINE, delete_mode: str = "ok", **env_overrides: str) -> tuple[subprocess.CompletedProcess, list[str], list[str]]:
	payload = tmp_path / "pr_payload.json"
	payload.write_text(json.dumps({"number": 42, "labels": [{"name": name} for name in labels]}), encoding="utf-8")
	comments_file = tmp_path / "pr_issue_comments.json"
	comments_file.write_text(json.dumps(comments), encoding="utf-8")
	log = tmp_path / "gh_calls.log"
	log.write_text("", encoding="utf-8")
	env = {"PR_PAYLOAD_FILE": str(payload), "PR_ISSUE_COMMENTS_FILE": str(comments_file), "FAKE_GH_LOG": str(log),
		"FAKE_GH_USER_LOGIN": user_login, "FAKE_GH_DELETE_MODE": delete_mode}
	env.update(env_overrides)
	result, _ = _run_writer(tmp_path, _editor_summary(), gh_func=FAKE_GH_STALE_FUNC, **env)
	stale_lines = [line for line in result.stdout.splitlines() if line.startswith(STALE_LINE)]
	calls = [line for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
	return result, stale_lines, calls


def _stale_line(outcome: str, reason: str, *, cap_head: str = "none", cap_support: str = "none", clean_support: str = SUPPORT) -> str:
	return (f"{STALE_LINE}pr=42 outcome={outcome} reason={reason} cap_head={cap_head} cap_support={cap_support} "
		f"clean_head={HEAD} clean_support={clean_support}")


def _user_calls(calls: list[str]) -> int:
	return sum(1 for call in calls if call.startswith("api user "))


def _delete_calls(calls: list[str]) -> int:
	return sum(1 for call in calls if call.startswith("api -X DELETE ") and DELETE_URL in call)


def test_stale_clear_removes_label_after_head_change(tmp_path: Path) -> None:
	result, lines, calls = _run_stale_clear(tmp_path, [_cap_comment()])
	assert result.returncode == 0, result.stderr
	assert lines == [_stale_line("removed", "cap_head_mismatch", cap_head=OTHER_HEAD, cap_support=SUPPORT)], result.stdout
	assert _user_calls(calls) == 1 and _delete_calls(calls) == 1, calls
	# The clean marker still ends the posted comment.
	assert "AUTOFIX_CLEAN_SAME_HEAD_MARKER outcome=written" in result.stdout
	# A trusted author differing only in case still matches.
	_, lines, calls = _run_stale_clear(tmp_path, [_cap_comment(author=PIPELINE.upper())])
	assert lines[0].split(" ")[2] == "outcome=removed" and _delete_calls(calls) == 1


def test_stale_clear_removes_label_on_support_mismatch(tmp_path: Path) -> None:
	result, lines, calls = _run_stale_clear(tmp_path, [_cap_comment(head=HEAD, support=OTHER_SUPPORT)])
	assert result.returncode == 0, result.stderr
	assert lines == [_stale_line("removed", "cap_support_mismatch", cap_head=HEAD, cap_support=OTHER_SUPPORT)], result.stdout
	assert _user_calls(calls) == 1 and _delete_calls(calls) == 1


def test_stale_clear_removes_label_when_cap_support_missing(tmp_path: Path) -> None:
	result, lines, calls = _run_stale_clear(tmp_path, [_cap_comment(head=HEAD, support=None)])
	assert result.returncode == 0, result.stderr
	assert lines == [_stale_line("removed", "cap_support_mismatch", cap_head=HEAD)], result.stdout
	assert _delete_calls(calls) == 1
	# With no review-support SHA the clean marker says support=none: heads only.
	result, lines, calls = _run_stale_clear(tmp_path, [_cap_comment(head=HEAD, support=None)], REVIEW_SUPPORT_SHA="")
	assert lines == [_stale_line("kept", "same_head_same_support", cap_head=HEAD, clean_support="none")], result.stdout
	assert _user_calls(calls) == 0 and _delete_calls(calls) == 0


def test_stale_clear_keeps_label_same_head_same_support(tmp_path: Path) -> None:
	result, lines, calls = _run_stale_clear(tmp_path, [_cap_comment(head=HEAD, support=SUPPORT)])
	assert result.returncode == 0, result.stderr
	assert lines == [_stale_line("kept", "same_head_same_support", cap_head=HEAD, cap_support=SUPPORT)], result.stdout
	assert _user_calls(calls) == 0 and _delete_calls(calls) == 0


def test_stale_clear_keeps_label_without_cap_marker(tmp_path: Path) -> None:
	result, lines, calls = _run_stale_clear(tmp_path, [_summary_comment(comment_id=5)])
	assert result.returncode == 0, result.stderr
	assert lines == [_stale_line("kept", "no_cap_marker")], result.stdout
	assert _user_calls(calls) == 0 and _delete_calls(calls) == 0
	# A marker quoted inline, not on its own line, does not count.
	_, lines, calls = _run_stale_clear(tmp_path, [_cap_comment(inline=True)])
	assert lines == [_stale_line("kept", "no_cap_marker")]
	assert _user_calls(calls) == 0 and _delete_calls(calls) == 0


def test_stale_clear_keeps_label_for_untrusted_cap_author(tmp_path: Path) -> None:
	result, lines, calls = _run_stale_clear(tmp_path, [_cap_comment(author="intruder")])
	assert result.returncode == 0, result.stderr
	assert lines == [_stale_line("kept", "untrusted_cap_author", cap_head=OTHER_HEAD, cap_support=SUPPORT)], result.stdout
	assert _user_calls(calls) == 1 and _delete_calls(calls) == 0
	# The newest trusted marker wins: a newer marker from another author does
	# not shadow the older trusted stale one.
	_, lines, calls = _run_stale_clear(tmp_path, [_cap_comment(comment_id=20), _cap_comment(comment_id=30, author="intruder")])
	assert lines == [_stale_line("removed", "cap_head_mismatch", cap_head=OTHER_HEAD, cap_support=SUPPORT)]
	assert _user_calls(calls) == 1 and _delete_calls(calls) == 1
	# A newer stale forged marker cannot remove a label the trusted marker holds.
	_, lines, calls = _run_stale_clear(tmp_path, [_cap_comment(head=HEAD, comment_id=20), _cap_comment(comment_id=30, author="intruder")])
	assert lines == [_stale_line("kept", "same_head_same_support", cap_head=HEAD, cap_support=SUPPORT)]
	assert _user_calls(calls) == 1 and _delete_calls(calls) == 0
	# Without a trusted login nothing is removed.
	_, lines, calls = _run_stale_clear(tmp_path, [_cap_comment()], user_login="")
	assert lines[0].split(" ")[2:4] == ["outcome=kept", "reason=marker_author_unavailable"] and _delete_calls(calls) == 0


def test_stale_clear_delete_failure_logs_error_and_exits_zero(tmp_path: Path) -> None:
	result, lines, calls = _run_stale_clear(tmp_path, [_cap_comment()], delete_mode="fail")
	assert result.returncode == 0, result.stderr
	assert lines == [_stale_line("error", "delete_failed", cap_head=OTHER_HEAD, cap_support=SUPPORT)], result.stdout
	assert "::warning::Could not remove stale ai:review-blocked from PR #42: gh: Server Error (HTTP 500)" in result.stdout
	assert _delete_calls(calls) == 1
	assert "EDITOR_SUMMARY_POSTED=true" in (tmp_path / "github_env").read_text(encoding="utf-8")
	# A 404 means the label is already gone.
	result, lines, _ = _run_stale_clear(tmp_path, [_cap_comment()], delete_mode="404")
	assert result.returncode == 0 and lines == [_stale_line("removed", "cap_head_mismatch", cap_head=OTHER_HEAD, cap_support=SUPPORT)]
	# Other "not found" text without HTTP 404 is a failure, not "already gone".
	result, lines, _ = _run_stale_clear(tmp_path, [_cap_comment()], delete_mode="notfound")
	assert result.returncode == 0 and lines == [_stale_line("error", "delete_failed", cap_head=OTHER_HEAD, cap_support=SUPPORT)]


def test_stale_clear_keeps_label_when_absent_or_from_another_path(tmp_path: Path) -> None:
	result, lines, calls = _run_stale_clear(tmp_path, [_cap_comment()], labels=("bug",))
	assert result.returncode == 0, result.stderr
	assert lines == [_stale_line("kept", "label_absent")], result.stdout
	assert calls == [call for call in calls if "/comments" in call]
	# A cap that labelled linked issues did not put the label on this PR.
	_, lines, calls = _run_stale_clear(tmp_path, [_cap_comment(pr_label=False)])
	assert lines == [_stale_line("kept", "cap_not_pr_label", cap_head=OTHER_HEAD, cap_support=SUPPORT)]
	assert _user_calls(calls) == 0 and _delete_calls(calls) == 0


def test_stale_clear_runs_only_after_a_clean_marker(tmp_path: Path) -> None:
	result, lines, calls = _run_stale_clear(tmp_path, [_cap_comment()], DID_COMMIT="true")
	assert result.returncode == 0, result.stderr
	assert "AUTOFIX_CLEAN_SAME_HEAD_MARKER outcome=not_written reason=committed" in result.stdout
	assert lines == [] and _user_calls(calls) == 0 and _delete_calls(calls) == 0


def test_stale_clear_falls_back_to_one_read_without_a_snapshot(tmp_path: Path) -> None:
	result, lines, calls = _run_stale_clear(tmp_path, [_cap_comment()], PR_PAYLOAD_FILE=str(tmp_path / "missing.json"))
	assert result.returncode == 0, result.stderr
	# The stub's PR read returns no labels.
	assert lines == [_stale_line("kept", "label_absent")], result.stdout
	assert sum(1 for call in calls if call.startswith("api repos/o/r/pulls/42 ")) == 1


# ---------------------------------------------------------------------------
# Final-CI repair gate output (final-ci-failure-ci-fix plan, Phase 2)
# ---------------------------------------------------------------------------

def _repair_fixture(*extra_comments: dict, head_ref: str = "ai/issue-42", statuses: list | None = None) -> dict:
	fixture = _gate_fixture(pr={"head": {"ref": head_ref, "sha": HEAD, "repo": {"full_name": "o/r"}}})
	fixture["comments"].append({"id": 40, "user": {"login": "github-actions[bot]", "type": "Bot"}, "created_at": "2026-11-06T12:00:00Z",
		"author_association": "NONE", "body": f"**The final CI run failed.**\n\n<!-- ai:final-ci-failed:v1 pr=42 head={HEAD} -->"})
	fixture["comments"].extend(extra_comments)
	fixture["statuses"] = statuses if statuses is not None else [
		{"context": "ai-review/head-gate", "state": "success", "creator": {"login": PIPELINE}},
		{"context": "ai-review/head-gate", "state": "pending", "creator": {"login": PIPELINE}},
	]
	return fixture


def _repair_marker(source: str, comment_id: int, author: str = PIPELINE, attempt: int = 1, repair: str = "9" * 40) -> dict:
	return {"id": comment_id, "user": {"login": author, "type": "User"}, "created_at": "2026-11-06T13:00:00Z", "author_association": "OWNER",
		"body": f"**Final CI repair.**\n\n<!-- ai:final-ci-repair:v1 pr=42 from={source} repair={repair} attempt={attempt} -->"}


def _statuses_calls(calls: list[list[str]]) -> int:
	return sum(1 for call in calls if any("/statuses" in arg for arg in call))


def test_gate_selects_the_final_ci_repair(tmp_path: Path) -> None:
	result, outputs, calls = _run_gate(tmp_path, _repair_fixture())
	assert outputs["should_run"] == "true", result.stdout + result.stderr
	assert outputs["final_ci_repair"] == "true" and outputs["final_ci_repair_attempt"] == "1"
	assert f"FINAL_CI_REPAIR pr=42 head={HEAD} outcome=selected attempt=1" in result.stdout
	assert _statuses_calls(calls) == 1
	# A repair of another head counts toward the PR cap and sets the ordinal.
	result, outputs, _ = _run_gate(tmp_path, _repair_fixture(_repair_marker(OTHER_HEAD, 50)))
	assert outputs["final_ci_repair"] == "true" and outputs["final_ci_repair_attempt"] == "2"
	# An untrusted repair marker does not count.
	result, outputs, _ = _run_gate(tmp_path, _repair_fixture(_repair_marker(HEAD, 51, author="mallory")))
	assert outputs["final_ci_repair"] == "true" and outputs["final_ci_repair_attempt"] == "1"


def test_gate_final_ci_repair_caps(tmp_path: Path) -> None:
	result, outputs, calls = _run_gate(tmp_path, _repair_fixture(_repair_marker(HEAD, 50)))
	assert outputs["final_ci_repair"] == "false"
	assert f"FINAL_CI_REPAIR pr=42 head={HEAD} outcome=skipped reason=head_cap repairs=1" in result.stdout
	assert _statuses_calls(calls) == 0
	result, outputs, _ = _run_gate(tmp_path, _repair_fixture(_repair_marker(OTHER_HEAD, 50), _repair_marker(BASE, 51, attempt=2)))
	assert outputs["final_ci_repair"] == "false"
	assert "outcome=skipped reason=pr_cap repairs=2" in result.stdout


def test_gate_final_ci_repair_needs_every_condition(tmp_path: Path) -> None:
	newer_failure = {"id": 60, "user": {"login": PIPELINE, "type": "User"}, "created_at": "2026-11-06T14:00:00Z", "author_association": "OWNER",
		"body": f"**AI review/autofix failed**\n<!-- review-autofix-failure:v1 head={HEAD} reason=r fp={'a' * 64} degraded=0 run=9 -->"}
	cases = [
		(_repair_fixture(head_ref="orchestrator/project-9"), {}, "reason=orchestrator_head", 0),
		(_repair_fixture(newer_failure), {}, "reason=already_reviewed", 0),
		(_repair_fixture(statuses=[{"context": "ai-review/head-gate", "state": "pending", "creator": {"login": PIPELINE}}]), {},
			"reason=head_gate_not_success state=pending", 1),
		(_repair_fixture(statuses=[{"context": "ai-review/head-gate", "state": "success", "creator": {"login": "mallory"}}]), {},
			"reason=head_gate_not_success state=success", 1),
		(_repair_fixture(statuses=[]), {}, "reason=head_gate_not_success state=none", 1),
		(dict(_repair_fixture(), statuses_fail=True), {}, "reason=head_gate_not_success state=unreadable", 1),
		(_repair_fixture(), {"FINAL_CI_REPAIR_ENABLED": "false"}, None, 0),
		(_repair_fixture(), {"FINAL_CI_REPAIR_ENABLED": "maybe"}, "FINAL_CI_REPAIR_ENABLED has an unrecognised value", 0),
	]
	for fixture, env, expected, statuses in cases:
		result, outputs, calls = _run_gate(tmp_path, fixture, **env)
		assert outputs["should_run"] == "true", (expected, result.stdout + result.stderr)
		assert outputs["final_ci_repair"] == "false", expected
		if expected:
			assert expected in result.stdout, (expected, result.stdout)
		else:
			assert "FINAL_CI_REPAIR " not in result.stdout
		assert _statuses_calls(calls) == statuses, expected


def test_gate_without_a_final_ci_marker_makes_no_repair_read(tmp_path: Path) -> None:
	fixture = _gate_fixture()
	fixture["comments"].append({"id": 70, "user": {"login": "alice", "type": "User"}, "created_at": "2026-11-06T12:00:00Z",
		"author_association": "OWNER", "body": "please look again"})
	result, outputs, calls = _run_gate(tmp_path, fixture)
	assert outputs["should_run"] == "true"
	assert outputs["final_ci_repair"] == "false" and outputs["final_ci_repair_attempt"] == ""
	assert "FINAL_CI_REPAIR " not in result.stdout and _statuses_calls(calls) == 0


def test_gate_final_ci_repair_counts_fallbacks_per_head_only(tmp_path: Path) -> None:
	# A fallback (repair=none) on this head uses up its one attempt.
	result, outputs, _ = _run_gate(tmp_path, _repair_fixture(_repair_marker(HEAD, 50, repair="none")))
	assert outputs["final_ci_repair"] == "false" and "reason=head_cap repairs=0" in result.stdout
	# Fallbacks on other heads, and a duplicated marker, do not use up the PR's two repairs.
	result, outputs, _ = _run_gate(tmp_path, _repair_fixture(_repair_marker(OTHER_HEAD, 50, repair="none"),
		_repair_marker(BASE, 51), _repair_marker(BASE, 52)))
	assert outputs["final_ci_repair"] == "true" and outputs["final_ci_repair_attempt"] == "2", result.stdout


def test_gate_final_ci_repair_skips_infrastructure_fallbacks(tmp_path: Path) -> None:
	# Issue #12882: a killed test container (repair=infrastructure) uses up
	# neither the head's attempt nor one of the PR's two repairs.
	result, outputs, _ = _run_gate(tmp_path, _repair_fixture(_repair_marker(HEAD, 50, repair="infrastructure")))
	assert outputs["final_ci_repair"] == "true" and outputs["final_ci_repair_attempt"] == "1", result.stdout
	assert f"FINAL_CI_REPAIR pr=42 head={HEAD} outcome=selected attempt=1" in result.stdout
	# Its writer posts repair=none the second time on a head: that counts.
	result, outputs, _ = _run_gate(tmp_path, _repair_fixture(_repair_marker(HEAD, 50, repair="infrastructure"),
		_repair_marker(HEAD, 51, repair="none")))
	assert outputs["final_ci_repair"] == "false" and "reason=head_cap repairs=0" in result.stdout


def test_gate_final_ci_repair_ignores_a_provider_pause_notice(tmp_path: Path) -> None:
	pause = {"id": 61, "user": {"login": PIPELINE, "type": "User"}, "created_at": "2026-11-06T14:00:00Z", "author_association": "OWNER",
		"body": "**AI review/autofix paused — model provider unavailable**"}
	result, outputs, _ = _run_gate(tmp_path, _repair_fixture(pause))
	assert outputs["final_ci_repair"] == "true", result.stdout


# Issue #10023: a final CI attempt that turned green after the hand-back.
_HEAD_GATE_SUCCESS = {"context": "ai-review/head-gate", "state": "success", "creator": {"login": PIPELINE}}


def _ci_final(state: str, created_at: str, creator: str = "github-actions[bot]") -> dict:
	return {"context": "ci/final", "state": state, "created_at": created_at, "creator": {"login": creator}}


def test_gate_final_ci_repair_skips_a_head_whose_final_ci_turned_green(tmp_path: Path) -> None:
	# GitHub lists statuses newest first; the marker is at 2026-11-06T12:00:00Z.
	statuses = [_ci_final("success", "2026-11-06T13:00:00Z"), _HEAD_GATE_SUCCESS, _ci_final("failure", "2026-11-06T11:59:00Z")]
	result, outputs, calls = _run_gate(tmp_path, _repair_fixture(statuses=statuses))
	assert f"FINAL_CI_REPAIR pr=42 head={HEAD} outcome=skipped reason=final_ci_now_green" in result.stdout, result.stdout + result.stderr
	assert outputs["final_ci_repair"] == "false" and outputs["final_ci_repair_attempt"] == ""
	assert outputs["should_run"] == "false" and outputs["skip_reason"] == "final_ci_now_green"
	assert "outcome=selected" not in result.stdout
	# One searchable skip line per skip (issue #4985).
	assert f"AUTOFIX_GATE_SKIP reason=final_ci_now_green pr=42 head_sha={HEAD}" in result.stdout
	assert result.stdout.count("AUTOFIX_GATE_SKIP ") == 1
	assert _statuses_calls(calls) == 1


@pytest.mark.parametrize("ci_final", [
	[_ci_final("failure", "2026-11-06T13:00:00Z"), _ci_final("success", "2026-11-06T12:30:00Z")],
	[_ci_final("success", "2026-11-06T11:00:00Z")],
	[_ci_final("success", "2026-11-06T13:00:00Z", creator="mallory")],
	[_ci_final("success", "not-a-time")],
	[],
], ids=["newest_failure", "older_than_marker", "untrusted_creator", "unparseable_time", "no_ci_final"])
def test_gate_final_ci_repair_still_selected_when_final_ci_is_not_newer_green(tmp_path: Path, ci_final: list) -> None:
	result, outputs, calls = _run_gate(tmp_path, _repair_fixture(statuses=[*ci_final, _HEAD_GATE_SUCCESS]))
	assert outputs["should_run"] == "true", result.stdout + result.stderr
	assert outputs["final_ci_repair"] == "true" and outputs["final_ci_repair_attempt"] == "1"
	assert f"FINAL_CI_REPAIR pr=42 head={HEAD} outcome=selected attempt=1" in result.stdout
	assert "final_ci_now_green" not in result.stdout
	assert _statuses_calls(calls) == 1


def test_gate_final_ci_now_green_needs_a_pipeline_head_gate_success(tmp_path: Path) -> None:
	# An unapproved head keeps the full review even when ci/final is green.
	statuses = [_ci_final("success", "2026-11-06T13:00:00Z"), {"context": "ai-review/head-gate", "state": "pending", "creator": {"login": PIPELINE}}]
	result, outputs, _ = _run_gate(tmp_path, _repair_fixture(statuses=statuses))
	assert outputs["should_run"] == "true" and outputs["final_ci_repair"] == "false"
	assert "reason=head_gate_not_success state=pending" in result.stdout
	assert "final_ci_now_green" not in result.stdout


# Issue #10183: a now-green approved head goes to the deterministic-skip merge
# path instead of ending the run. Replays PR #10021: hand-back marker at
# 08:37:53, ci/final success (a re-run) at 09:15:13, head gate success.
_NOW_GREEN_MARKER_AT = "2026-11-26T08:37:53Z"
_NOW_GREEN_STATUSES = [_ci_final("success", "2026-11-26T09:15:13Z"), _HEAD_GATE_SUCCESS, _ci_final("failure", "2026-11-26T08:23:49Z")]


def _now_green_fixture(*, labels: list[str] | None = None, mergeable: object = True, mergeable_state: str = "clean") -> dict:
	fixture = _repair_fixture(statuses=list(_NOW_GREEN_STATUSES))
	for comment in fixture["comments"]:
		if comment["id"] == 40:
			comment["created_at"] = _NOW_GREEN_MARKER_AT
	fixture["pr"]["labels"] = [{"name": name} for name in (labels or [])]
	fixture["pr"]["mergeable"] = mergeable
	fixture["pr"]["mergeable_state"] = mergeable_state
	return fixture


def _now_green_old_end(outputs: dict[str, str]) -> None:
	assert outputs["should_run"] == "false" and outputs["skip_reason"] == "final_ci_now_green"
	assert outputs["deterministic_skip"] == "false" and outputs["det_skip_reason"] == ""
	assert outputs["final_ci_repair"] == "false"


def test_gate_final_ci_now_green_routes_to_the_deterministic_skip_merge(tmp_path: Path) -> None:
	result, outputs, calls = _run_gate(tmp_path, _now_green_fixture(), SINGLE_ISSUE_SECURITY_PASS_ENABLED="false")
	assert outputs["should_run"] == "false" and outputs["skip_reason"] == "final_ci_now_green", result.stdout + result.stderr
	assert outputs["deterministic_skip"] == "true" and outputs["det_skip_reason"] == "final_ci_now_green", result.stdout
	assert outputs["final_ci_repair"] == "false" and outputs["final_ci_repair_attempt"] == ""
	assert f"FINAL_CI_REPAIR pr=42 head={HEAD} outcome=skipped reason=final_ci_now_green" in result.stdout
	assert f"FINAL_CI_NOW_GREEN_MERGE pr=42 head={HEAD} outcome=routed det_skip_reason=final_ci_now_green" in result.stdout
	assert "outcome=selected" not in result.stdout
	assert result.stdout.count("AUTOFIX_GATE_SKIP ") == 1
	assert _statuses_calls(calls) == 1


@pytest.mark.parametrize("value", ["false", "FALSE", "maybe"])
def test_gate_final_ci_now_green_merge_switch_off_keeps_the_old_end(tmp_path: Path, value: str) -> None:
	result, outputs, _ = _run_gate(tmp_path, _now_green_fixture(), FINAL_CI_NOW_GREEN_MERGE_ENABLED=value)
	_now_green_old_end(outputs)
	assert f"FINAL_CI_NOW_GREEN_MERGE pr=42 head={HEAD} outcome=not_routed reason=disabled" in result.stdout, result.stdout
	assert f"FINAL_CI_REPAIR pr=42 head={HEAD} outcome=skipped reason=final_ci_now_green" in result.stdout
	warning = "FINAL_CI_NOW_GREEN_MERGE_ENABLED has an unrecognised value" in result.stdout
	assert warning == (value == "maybe")


_SECURITY_PASS_ENV = {"SINGLE_ISSUE_SECURITY_PASS_ENABLED": "true", "DEFAULT_BRANCH": "main"}


@pytest.mark.parametrize(("fixture_kwargs", "env", "reason"), [
	({"mergeable": False, "mergeable_state": "dirty"}, {}, "reason=conflict"),
	({"mergeable_state": "dirty"}, {}, "reason=conflict"),
	({"labels": ["force-review"]}, {}, "reason=force_review"),
	({}, {**_SECURITY_PASS_ENV, "AUTOFIX_SKIP_RUNS_SECURITY_PASS": "false"}, "reason=security_pass detail=skip_job_pass_off"),
	({"labels": ["ai:security-pass-failed"]}, {**_SECURITY_PASS_ENV, "AUTOFIX_SKIP_RUNS_SECURITY_PASS": "true"},
		"reason=security_pass detail=security_pass_failed"),
], ids=["conflict", "dirty_state", "force_review", "security_pass_off", "security_pass_failed"])
def test_gate_final_ci_now_green_not_routed_when_blocked(tmp_path: Path, fixture_kwargs: dict, env: dict, reason: str) -> None:
	env = {"SINGLE_ISSUE_SECURITY_PASS_ENABLED": "false", **env}
	result, outputs, _ = _run_gate(tmp_path, _now_green_fixture(**fixture_kwargs), **env)
	_now_green_old_end(outputs)
	assert f"FINAL_CI_NOW_GREEN_MERGE pr=42 head={HEAD} outcome=not_routed {reason}" in result.stdout, result.stdout + result.stderr
	assert "outcome=routed" not in result.stdout


def test_gate_final_ci_now_green_routes_with_the_skip_job_security_pass(tmp_path: Path) -> None:
	result, outputs, _ = _run_gate(tmp_path, _now_green_fixture(), **_SECURITY_PASS_ENV, AUTOFIX_SKIP_RUNS_SECURITY_PASS="true")
	assert outputs["deterministic_skip"] == "true" and outputs["det_skip_reason"] == "final_ci_now_green", result.stdout + result.stderr
	assert outputs["should_run"] == "false" and outputs["final_ci_repair"] == "false"
	assert outputs["det_skip_security_pass"] == "true"
	pr_json = json.loads(outputs["det_skip_security_pass_pr_json"])
	assert pr_json["head"]["sha"] == HEAD and pr_json["base"]["ref"] == "main"
	assert "AUTOFIX_GATE_DET_SKIP_SECURITY_PASS pr=42 candidate=final_ci_now_green route=skip_job" in result.stdout


def test_gate_final_ci_now_green_routes_a_generated_chore_without_the_security_pass(tmp_path: Path) -> None:
	# A generated chore PR carries no code to audit: like the doc-only /
	# small-diff path, the now-green route neither holds it for the pass nor
	# asks the skip job to run one.
	fixture = _now_green_fixture()
	fixture["pr"]["head"]["ref"] = "auto/workflow-log-analysis-report-123-1"
	fixture["pr"]["user"] = {"login": PIPELINE, "type": "User"}
	fixture["files"] = [{"filename": "analysis/workflow-optimization-2026-11-26.md", "status": "added"}]
	result, outputs, _ = _run_gate(tmp_path, fixture, **_SECURITY_PASS_ENV, AUTOFIX_SKIP_RUNS_SECURITY_PASS="false")
	assert "AUTOFIX_GATE_GENERATED_CHORE pr=42 kind=workflow_log_analysis_report outcome=skip_candidate" in result.stdout, result.stdout + result.stderr
	assert outputs["should_run"] == "false" and outputs["skip_reason"] == "final_ci_now_green", result.stdout
	assert outputs["deterministic_skip"] == "true" and outputs["det_skip_reason"] == "final_ci_now_green", result.stdout
	assert outputs.get("det_skip_security_pass", "false") != "true"
	assert f"FINAL_CI_NOW_GREEN_MERGE pr=42 head={HEAD} outcome=routed det_skip_reason=final_ci_now_green" in result.stdout


def test_gate_final_ci_now_green_generated_chore_skips_the_pass_with_the_skip_job_pass_on(tmp_path: Path) -> None:
	# With AUTOFIX_SKIP_RUNS_SECURITY_PASS=true the gate always writes
	# det_skip_security_pass, so this run shows the chore is not handed a pass.
	fixture = _now_green_fixture()
	fixture["pr"]["head"]["ref"] = "auto/workflow-log-analysis-report-123-1"
	fixture["pr"]["user"] = {"login": PIPELINE, "type": "User"}
	fixture["files"] = [{"filename": "analysis/workflow-optimization-2026-11-26.md", "status": "added"}]
	result, outputs, _ = _run_gate(tmp_path, fixture, **_SECURITY_PASS_ENV, AUTOFIX_SKIP_RUNS_SECURITY_PASS="true")
	assert outputs["deterministic_skip"] == "true" and outputs["det_skip_reason"] == "final_ci_now_green", result.stdout + result.stderr
	assert outputs["det_skip_security_pass"] == "false"
	assert "AUTOFIX_GATE_DET_SKIP_SECURITY_PASS" not in result.stdout


def test_gate_final_ci_now_green_generated_chore_clears_a_stale_pass_flag_from_the_freshness_path(tmp_path: Path) -> None:
	# Production path: HEAD_GATE_HELPER_VERIFIED=true lets the freshness-sync
	# fast path set DET_SKIP_SECURITY_PASS_REQUIRED before its helper fails
	# (no ai:merge-base-sync:v1 marker). The chore exemption must still hold.
	_stage_head_gate_src(tmp_path)
	fixture = _now_green_fixture()
	fixture["pr"]["head"]["ref"] = "auto/workflow-log-analysis-report-123-1"
	fixture["pr"]["user"] = {"login": PIPELINE, "type": "User"}
	fixture["files"] = [{"filename": "analysis/workflow-optimization-2026-11-26.md", "status": "added"}]
	result, outputs, _ = _run_gate(tmp_path, fixture, **_SECURITY_PASS_ENV, AUTOFIX_SKIP_RUNS_SECURITY_PASS="true",
		HEAD_GATE_HELPER_VERIFIED="true", GH_RETRY_MAX_ATTEMPTS="1")
	assert outputs["deterministic_skip"] == "true" and outputs["det_skip_reason"] == "final_ci_now_green", result.stdout + result.stderr
	assert outputs["det_skip_security_pass"] == "false", result.stdout
	assert "AUTOFIX_GATE_DET_SKIP_SECURITY_PASS " not in result.stdout


def test_gate_final_ci_now_green_keeps_the_pass_for_a_non_chore_on_the_freshness_path(tmp_path: Path) -> None:
	_stage_head_gate_src(tmp_path)
	result, outputs, _ = _run_gate(tmp_path, _now_green_fixture(), **_SECURITY_PASS_ENV, AUTOFIX_SKIP_RUNS_SECURITY_PASS="true",
		HEAD_GATE_HELPER_VERIFIED="true", GH_RETRY_MAX_ATTEMPTS="1")
	assert outputs["deterministic_skip"] == "true" and outputs["det_skip_reason"] == "final_ci_now_green", result.stdout + result.stderr
	assert outputs["det_skip_security_pass"] == "true", result.stdout


def _job_block(text: str, job: str) -> str:
	match = re.search(rf"^  {re.escape(job)}:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)", text, re.M | re.S)
	assert match, job
	return match.group(1)


def test_deterministic_skip_merge_job_accepts_final_ci_now_green() -> None:
	# #11460: the merge step's body lives in a step script; read it inlined.
	text = expanded_review_autofix_text()
	job = _job_block(text, "deterministic-skip-merge")
	job_if = re.search(r"^    if: (.+)$", job, re.M)
	assert job_if and job_if.group(1).strip() == "${{ needs.gate.outputs.deterministic_skip == 'true' && needs.gate.outputs.activation_log_fast_path != 'true' }}"  # #10489
	# No DET_SKIP_REASON allowlist: the only reason-specific branch is the
	# failed-CI redispatch for freshness_sync and forward_merge_clean heads
	# (#11599), so final_ci_now_green takes the generic freshness / lease /
	# required-checks / merge path.
	comparisons = re.findall(r'"\$\{DET_SKIP_REASON[^}]*\}"\s*!?=\s*"([^"]*)"', job)
	assert comparisons == ["freshness_sync", "forward_merge_clean"]
	assert not re.search(r"case\s+\"?\$\{?DET_SKIP_REASON", job)
	gate_job = _job_block(text, "gate")
	assert "FINAL_CI_NOW_GREEN_MERGE_ENABLED: ${{ vars.FINAL_CI_NOW_GREEN_MERGE_ENABLED || 'true' }}" in gate_job
	script = GATE_SCRIPT.read_text(encoding="utf-8")
	branch = script.split('echo "AUTOFIX_GATE_SKIP reason=final_ci_now_green ', 1)[1].split("elif", 1)[0]
	assert "gate_final_ci_now_green_merge_route || true" in branch
	assert "${FINAL_CI_NOW_GREEN_MERGE_ENABLED:-true}" in script
	registry = json.loads((REPO_ROOT / "scripts" / "stage_switches.json").read_text(encoding="utf-8"))
	entry = next(entry for entry in registry["switches"] if entry["name"] == "FINAL_CI_NOW_GREEN_MERGE_ENABLED")
	assert entry["default"] == "true"


# ---------------------------------------------------------------------------
# Final-CI repair delta review output (final-ci-failure-ci-fix plan, Phase 3)
# ---------------------------------------------------------------------------

def _delta_fixture(*, parents: list[str] | None = None, committer: str = "codex-bot", repair: str = HEAD) -> dict:
	fixture = _gate_fixture()
	fixture["comments"] = [{"id": 80, "user": {"login": PIPELINE, "type": "User"}, "created_at": "2026-11-06T13:00:00Z", "author_association": "OWNER",
		"body": f"**Final CI repair.** x\n\n<!-- ai:final-ci-repair:v1 pr=42 from={OTHER_HEAD} repair={repair} attempt=1 -->"}]
	fixture["commit"] = {"sha": HEAD, "parents": [{"sha": sha} for sha in (parents if parents is not None else [OTHER_HEAD])],
		"commit": {"committer": {"name": committer, "email": f"{committer}@users.noreply.invalid"}}}
	fixture["statuses"] = [{"context": "ai-review/head-gate", "state": "success", "creator": {"login": PIPELINE}}]
	return fixture


def _stage_head_gate_src(tmp_path: Path) -> None:
	src = tmp_path / "work" / ".codex-head-gate-src" / "scripts"
	src.mkdir(parents=True, exist_ok=True)
	for name in ("review_head_gate.sh", "gh_helpers.sh"):
		(src / name).write_text((REPO_ROOT / "scripts" / name).read_text(encoding="utf-8"), encoding="utf-8")


def _commit_calls(calls: list[list[str]]) -> int:
	return sum(1 for call in calls if any("/commits/" in arg and "/statuses" not in arg and "/check-runs" not in arg for arg in call))


def test_gate_outputs_the_delta_base_for_a_verified_repair_head(tmp_path: Path) -> None:
	_stage_head_gate_src(tmp_path)
	result, outputs, calls = _run_gate(tmp_path, _delta_fixture(), HEAD_GATE_HELPER_VERIFIED="true", GH_RETRY_MAX_ATTEMPTS="1")
	assert outputs["should_run"] == "true", result.stdout + result.stderr
	assert outputs["review_diff_base_sha"] == OTHER_HEAD, result.stdout + result.stderr
	assert f"REVIEW_HEAD_GATE mode=final_ci_repair pr=42 head={HEAD} outcome=delta reason=final_ci_repair from={OTHER_HEAD}" in result.stdout
	assert _commit_calls(calls) == 1 and _statuses_calls(calls) == 1


def test_gate_keeps_the_full_review_when_the_delta_check_fails(tmp_path: Path) -> None:
	_stage_head_gate_src(tmp_path)
	cases = [
		(_delta_fixture(parents=[OTHER_HEAD, BASE]), {"HEAD_GATE_HELPER_VERIFIED": "true"}, "reason=head_is_not_the_repair", 1),
		(_delta_fixture(committer="mallory"), {"HEAD_GATE_HELPER_VERIFIED": "true"}, "reason=committer_not_pipeline", 1),
		(_delta_fixture(repair=BASE), {"HEAD_GATE_HELPER_VERIFIED": "true"}, None, 0),
		(_delta_fixture(), {}, None, 0),
		(_delta_fixture(), {"HEAD_GATE_HELPER_VERIFIED": "true", "FINAL_CI_REPAIR_DELTA_REVIEW_ENABLED": "false"}, None, 0),
		(_delta_fixture(), {"HEAD_GATE_HELPER_VERIFIED": "true", "FINAL_CI_REPAIR_DELTA_REVIEW_ENABLED": "on"},
			"FINAL_CI_REPAIR_DELTA_REVIEW_ENABLED has an unrecognised value", 0),
	]
	for fixture, env, expected, commit_reads in cases:
		result, outputs, calls = _run_gate(tmp_path, fixture, GH_RETRY_MAX_ATTEMPTS="1", **env)
		assert outputs["should_run"] == "true", (expected, result.stdout + result.stderr)
		assert outputs["review_diff_base_sha"] == "", (expected, result.stdout)
		if expected:
			assert expected in result.stdout, (expected, result.stdout)
		assert _commit_calls(calls) == commit_reads, expected


# ---------------------------------------------------------------------------
# Red final CI routed to the repair (issue #10063)
# ---------------------------------------------------------------------------

def _hand_back_fixture(body: str, *, author: str = "github-actions[bot]", author_type: str = "Bot", head_ref: str = "ai/issue-42",
		base_ref: str = "main", statuses: list | None = None, extra: tuple = ()) -> dict:
	fixture = _gate_fixture(pr={"head": {"ref": head_ref, "sha": HEAD, "repo": {"full_name": "o/r"}}, "base": {"ref": base_ref, "sha": BASE}})
	fixture["comments"].append({"id": 90, "user": {"login": author, "type": author_type}, "created_at": "2026-11-06T12:00:00Z",
		"author_association": "NONE", "body": body})
	fixture["comments"].extend(extra)
	fixture["statuses"] = statuses if statuses is not None else [{"context": "ai-review/head-gate", "state": "success", "creator": {"login": PIPELINE}}]
	return fixture


def _request_body(head: str = HEAD, pr: str = "42") -> str:
	return f"**Final CI is red.**\n\nFailing:\n- `CI / tests`\n\n<!-- ai:final-ci-repair-request:v1 pr={pr} head={head} -->"


def _freshness_body(head: str = HEAD) -> str:
	return f"CI failed on the updated head.\n<!-- ai:freshness-ci-failed:v1 pr=42 head={head} -->"


def test_final_ci_repair_accepts_freshness_ci_failed_marker(tmp_path: Path) -> None:
	# PR #9679: a base-update head posts only the freshness marker.
	result, outputs, calls = _run_gate(tmp_path, _hand_back_fixture(_freshness_body(), author=PIPELINE, author_type="User"))
	assert outputs["should_run"] == "true", result.stdout + result.stderr
	assert outputs["final_ci_repair"] == "true" and outputs["final_ci_repair_attempt"] == "1", result.stdout
	assert f"FINAL_CI_REPAIR pr=42 head={HEAD} outcome=selected attempt=1 marker=freshness approval=head_gate" in result.stdout
	assert _statuses_calls(calls) == 1
	# The head-gate condition still applies to a freshness hand-back.
	result, outputs, _ = _run_gate(tmp_path, _hand_back_fixture(_freshness_body(), author=PIPELINE, author_type="User", statuses=[]))
	assert outputs["final_ci_repair"] == "false" and "reason=head_gate_not_success state=none" in result.stdout


def test_final_ci_repair_accepts_judge_repair_request_marker(tmp_path: Path) -> None:
	result, outputs, calls = _run_gate(tmp_path, _hand_back_fixture(_request_body(), statuses=[]))
	assert outputs["should_run"] == "true", result.stdout + result.stderr
	assert outputs["final_ci_repair"] == "true" and outputs["final_ci_repair_attempt"] == "1", result.stdout
	assert f"FINAL_CI_REPAIR pr=42 head={HEAD} outcome=selected attempt=1 marker=judge approval=judge" in result.stdout
	# The judge approved the head: no statuses read.
	assert _statuses_calls(calls) == 0
	# The dispatched run is not skipped as clean same-head.
	assert "AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason=final_ci_repair_request pr=42" in result.stdout
	# The judge posts after the round's own outputs: an older failure comment does not block it.
	older_failure = {"id": 60, "user": {"login": PIPELINE, "type": "User"}, "created_at": "2026-11-06T11:00:00Z", "author_association": "OWNER",
		"body": f"**AI review/autofix failed**\n<!-- review-autofix-failure:v1 head={HEAD} reason=r fp={'a' * 64} degraded=0 run=9 -->"}
	result, outputs, _ = _run_gate(tmp_path, _hand_back_fixture(_request_body(), extra=(older_failure,)))
	assert outputs["final_ci_repair"] == "true", result.stdout
	# The pipeline login is trusted too.
	result, outputs, _ = _run_gate(tmp_path, _hand_back_fixture(_request_body(), author=PIPELINE, author_type="User"))
	assert outputs["final_ci_repair"] == "true", result.stdout


def test_final_ci_repair_accepts_an_integration_branch_base(tmp_path: Path) -> None:
	result, outputs, _ = _run_gate(tmp_path, _hand_back_fixture(_request_body(), head_ref="claude/issue-9669", base_ref="orchestrator/project-9394"))
	assert outputs["final_ci_repair"] == "true", result.stdout
	# An orchestrator/project-* HEAD keeps post_sync_test_repair.
	result, outputs, _ = _run_gate(tmp_path, _hand_back_fixture(_request_body(), head_ref="orchestrator/project-9394"))
	assert outputs["final_ci_repair"] == "false" and "reason=orchestrator_head" in result.stdout


def test_final_ci_repair_ignores_forged_or_foreign_request_markers(tmp_path: Path) -> None:
	cases = [
		_hand_back_fixture(_request_body(), author="mallory", author_type="User"),
		_hand_back_fixture(_request_body(), author="github-actions[bot]", author_type="User"),
		_hand_back_fixture(_request_body(head=OTHER_HEAD)),
		_hand_back_fixture(_request_body(pr="43")),
		_hand_back_fixture(_freshness_body(), author="mallory", author_type="User"),
	]
	for fixture in cases:
		result, outputs, calls = _run_gate(tmp_path, fixture)
		assert outputs["final_ci_repair"] == "false", result.stdout
		assert "FINAL_CI_REPAIR " not in result.stdout and _statuses_calls(calls) == 0


def test_final_ci_repair_request_keeps_the_caps(tmp_path: Path) -> None:
	result, outputs, _ = _run_gate(tmp_path, _hand_back_fixture(_request_body(), extra=(_repair_marker(HEAD, 50, repair="none"),)))
	assert outputs["final_ci_repair"] == "false"
	assert f"FINAL_CI_REPAIR pr=42 head={HEAD} outcome=skipped reason=head_cap repairs=0" in result.stdout
	result, outputs, _ = _run_gate(tmp_path, _hand_back_fixture(_request_body(), extra=(_repair_marker(OTHER_HEAD, 50), _repair_marker(BASE, 51, attempt=2))))
	assert outputs["final_ci_repair"] == "false" and "outcome=skipped reason=pr_cap repairs=2" in result.stdout


def test_final_ci_repair_request_rearms_the_same_head_skips() -> None:
	text = GATE_SCRIPT.read_text(encoding="utf-8")
	# Terminal same-head: the jq pre-filter keeps the request and the regex accepts it.
	assert 'contains("<!-- ai:final-ci-repair-request:v1 ")) or ((((.author_login' in text
	assert '"<!-- ai:(?:final-ci-failed|final-ci-repair-request):v1 pr=" + re.escape(pr_number)' in text
	# Deterministic skip suppression.
	assert 'test("<!-- ai:(final-ci-failed|final-ci-repair-request):v1 pr=" + $pr + " head=" + $head' in text


def test_clean_parser_final_ci_repair_request_rearms(tmp_path: Path) -> None:
	request = {"id": 30, "author_login": "github-actions[bot]", "author_type": "Bot", "created_at": "2026-11-06T12:00:00Z", "body": _request_body()}
	decision = _run_parser(tmp_path, [_summary_comment(), request])[1]
	assert decision["decision"] == "no_skip" and decision["reason"] == "final_ci_repair_request", decision
	# Older than the clean marker, untrusted, or another head: no re-arm.
	for record in (dict(request, created_at="2026-11-05T00:00:00Z"), dict(request, author_login="mallory"),
			dict(request, body=_request_body(head=OTHER_HEAD))):
		decision = _run_parser(tmp_path, [_summary_comment(), record])[1]
		assert decision["decision"] == "candidate", (record, decision)


# ---------------------------------------------------------------------------
# Clean head with no security-pass result (issue #11104)
# ---------------------------------------------------------------------------

# PR #11095 (run 48693419275): the review wrote the clean marker, the pass
# held on a rate-limited read, and every later review skipped the head while
# ai-review/head-gate stayed pending.


def _pass_missing_line(outcome: str, head_gate: str, *, route_block: str | None = None) -> str:
	if outcome == "rearm":
		return (f"AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=rearm reason=security_pass_missing pr=42 head_sha={HEAD} "
			f"marker_run=777 marker_comment_id=10 head_gate={head_gate} matching_markers=1 untrusted_markers=0 malformed_markers=0")
	return (f"AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason=security_pass_missing pr=42 head_sha={HEAD} "
		f"head_gate={head_gate} matching_markers=1 untrusted_markers=0 malformed_markers=0 route_block={route_block}")


@pytest.mark.parametrize(("statuses", "head_gate"), [
	([], "none"),
	([{"context": "ai-review/head-gate", "state": "pending", "creator": {"login": PIPELINE}}], "pending"),
	([{"context": "ai-review/head-gate", "state": "success", "creator": {"login": "mallory"}}], "success"),
], ids=["no_head_gate", "pending_head_gate", "untrusted_success"])
def test_gate_security_pass_missing_rearms_to_the_deterministic_skip_merge(tmp_path: Path, statuses: list, head_gate: str) -> None:
	fixture = _gate_fixture(statuses=statuses)
	result, outputs, calls = _run_gate(tmp_path, fixture, **_CLEAN_PASS_ROUTE_ENV)
	assert result.returncode == 0, result.stderr
	assert outputs["should_run"] == "false" and outputs["skip_reason"] == "security_pass_missing_same_head", result.stdout
	assert outputs["deterministic_skip"] == "true" and outputs["det_skip_reason"] == "security_pass_missing_same_head"
	assert outputs["det_skip_security_pass"] == "true"
	pr_json = json.loads(outputs["det_skip_security_pass_pr_json"])
	assert pr_json["head"]["sha"] == HEAD and pr_json["base"]["ref"] == "main"
	assert _pass_missing_line("rearm", head_gate) in result.stdout.splitlines(), result.stdout
	assert (f"AUTOFIX_GATE_SKIP reason=security_pass_missing_same_head pr=42 head_sha={HEAD} marker_run=777 marker_comment_id=10"
		in result.stdout)
	assert result.stdout.count("AUTOFIX_GATE_SKIP ") == 1
	assert "AUTOFIX_GATE_DET_SKIP_SECURITY_PASS pr=42 candidate=security_pass_missing_same_head route=skip_job" in result.stdout
	assert _statuses_calls(calls) == 1 and _reviews_calls(calls) == 1
	assert not any("POST" in call for call in calls)
	assert not any(call[:2] == ["workflow", "run"] for call in calls)


def test_gate_security_pass_missing_fails_open_on_a_status_read_error(tmp_path: Path) -> None:
	result, outputs, calls = _run_gate(tmp_path, _gate_fixture(statuses_fail=True), **_CLEAN_PASS_ROUTE_ENV)
	assert outputs["skip_reason"] == "security_pass_missing_same_head", result.stdout
	assert _pass_missing_line("rearm", "unreadable") in result.stdout.splitlines(), result.stdout
	assert _statuses_calls(calls) == 1


def test_gate_security_pass_missing_runs_the_review_when_the_route_is_blocked(tmp_path: Path) -> None:
	fixture = _gate_fixture(pr={"labels": [{"name": "force-review"}]})
	result, outputs, calls = _run_gate(tmp_path, fixture, **_CLEAN_PASS_ROUTE_ENV)
	assert outputs["should_run"] == "true" and outputs["deterministic_skip"] == "false", result.stdout
	assert _pass_missing_line("no_skip", "none", route_block="force_review") in result.stdout.splitlines(), result.stdout
	assert "AUTOFIX_GATE_SKIP " not in result.stdout and _statuses_calls(calls) == 1
	result, outputs, _ = _run_gate(tmp_path, _gate_fixture(), **{**_CLEAN_PASS_ROUTE_ENV, "AUTOFIX_SKIP_RUNS_SECURITY_PASS": "false"})
	assert outputs["should_run"] == "true", result.stdout
	assert _pass_missing_line("no_skip", "none", route_block="skip_job_pass_off") in result.stdout.splitlines(), result.stdout


def _assert_plain_clean_skip(result: subprocess.CompletedProcess, outputs: dict[str, str]) -> None:
	assert outputs["should_run"] == "false" and outputs["skip_reason"] == "clean_same_head", result.stdout + result.stderr
	assert outputs["deterministic_skip"] == "false"
	assert f"AUTOFIX_GATE_SKIP reason=clean_same_head pr=42 head_sha={HEAD} marker_run=777 marker_comment_id=10" in result.stdout
	assert "security_pass_missing" not in result.stdout


def test_gate_security_pass_missing_keeps_the_skip_when_not_needed(tmp_path: Path) -> None:
	# (a) A newer clean pass result: the #10516 route, unchanged.
	result, outputs, calls = _run_gate(tmp_path, _security_pass_gate_fixture(), **_CLEAN_PASS_ROUTE_ENV)
	assert outputs["skip_reason"] == "security_pass_clean_same_head" and outputs["det_skip_reason"] == "security_pass_clean_same_head"
	assert "security_pass_missing" not in result.stdout and _statuses_calls(calls) == 0
	# (b) A newer pending pass marker: the audit is under way.
	result, outputs, calls = _run_gate(tmp_path, _security_pass_gate_fixture("pending"), **_CLEAN_PASS_ROUTE_ENV)
	_assert_plain_clean_skip(result, outputs)
	assert _statuses_calls(calls) == 0
	# (c) The head gate is already a pipeline success.
	result, outputs, calls = _run_gate(tmp_path, _gate_fixture(statuses=[_HEAD_GATE_SUCCESS]), **_CLEAN_PASS_ROUTE_ENV)
	_assert_plain_clean_skip(result, outputs)
	assert _statuses_calls(calls) == 1
	# Case-insensitive creator match.
	upper = {"context": "ai-review/head-gate", "state": "success", "creator": {"login": PIPELINE.upper()}}
	result, outputs, _ = _run_gate(tmp_path, _gate_fixture(statuses=[upper]), **_CLEAN_PASS_ROUTE_ENV)
	_assert_plain_clean_skip(result, outputs)
	# (d) A head that is never eligible for the pass: no read, whatever its labels.
	for fixture, env in ((_gate_fixture(), {"SINGLE_ISSUE_SECURITY_PASS_ENABLED": "false"}),
			(_gate_fixture(pr={"base": {"ref": "release", "sha": BASE}}), {}),
			(_gate_fixture(pr={"labels": [{"name": "force-review"}], "base": {"ref": "release", "sha": BASE}}), {}),
			(_gate_fixture(), {"SINGLE_ISSUE_SECURITY_PASS_ENABLED": "", "DEFAULT_BRANCH": ""}),
			# An exhausted pass never posts a marker: re-arming would re-run the review on every dispatch.
			(_gate_fixture(pr={"labels": [{"name": "ai:security-pass-failed"}]}), {}),
			(_gate_fixture(pr={"labels": [{"name": "force-review"}, {"name": "ai:security-pass-failed"}]}), {})):
		result, outputs, calls = _run_gate(tmp_path, fixture, **{**_CLEAN_PASS_ROUTE_ENV, **env})
		_assert_plain_clean_skip(result, outputs)
		assert _statuses_calls(calls) == 0
	# (e) Switch off (or unrecognised).
	for value in ("false", "FALSE", "maybe"):
		result, outputs, calls = _run_gate(tmp_path, _gate_fixture(), **_CLEAN_PASS_ROUTE_ENV,
			CLEAN_SAME_HEAD_SECURITY_PASS_REQUIRED_ENABLED=value)
		_assert_plain_clean_skip(result, outputs)
		assert _statuses_calls(calls) == 0
		warning = "CLEAN_SAME_HEAD_SECURITY_PASS_REQUIRED_ENABLED has an unrecognised value" in result.stdout
		assert warning == (value == "maybe")


def test_parser_reports_any_newer_security_pass_marker(tmp_path: Path) -> None:
	assert _run_parser(tmp_path, [_summary_comment()])[1]["security_pass_newer_any"] == "false"
	for status in ("pending", "clean", "findings", "failed"):
		decision = _run_parser(tmp_path, [_summary_comment(), _pass_comment(status)], clean_skip="false")[1]
		assert decision["security_pass_newer_any"] == "true", status
	for comment in (_pass_comment("pending", author="mallory"), _pass_comment("pending", head=OTHER_HEAD),
			_pass_comment("pending", created_at="2026-11-05T13:00:00Z")):
		assert _run_parser(tmp_path, [_summary_comment(), comment])[1]["security_pass_newer_any"] == "false", comment


def test_clean_same_head_security_pass_required_switch_wiring() -> None:
	raw = WORKFLOW.read_text(encoding="utf-8")
	evaluate = _step_text(raw, "Evaluate review gate")
	assert ("          CLEAN_SAME_HEAD_SECURITY_PASS_REQUIRED_ENABLED: "
		"${{ vars.CLEAN_SAME_HEAD_SECURITY_PASS_REQUIRED_ENABLED || 'true' }}\n") in evaluate
	assert len(WORKFLOW.read_bytes()) < 480_000
	script = GATE_SCRIPT.read_text(encoding="utf-8")
	assert '"${CLEAN_SAME_HEAD_SECURITY_PASS_REQUIRED_ENABLED:-true}"' in script
	init = script.index('DET_SKIP_SECURITY_PASS_REQUIRED="false"\n')
	apply = script.index('if [ "${clean_same_head_security_pass_missing_route}" = "true" ]; then')
	assert init < apply < script.index('FORCE_REVIEW="false"', init)
	readme = README.read_text(encoding="utf-8")
	assert re.search(r"^\| `CLEAN_SAME_HEAD_SECURITY_PASS_REQUIRED_ENABLED` \| No \| `true` \|", readme, re.MULTILINE)


# ---------------------------------------------------------------------------
# Failed non-review check on a clean same head (issue #11452)
# ---------------------------------------------------------------------------

# fun-token-multi-chain PR #1154: the review passed, CodeQL failed on the
# head, and every retrigger was skipped as clean same-head, so the editor
# never saw the finding.


def _check_run(name: str, conclusion: str | None, completed_at: str = "2026-11-06T10:30:00Z", *, run_id: int = 100,
		status: str = "completed", started_at: str = "2026-11-06T10:20:00Z") -> dict:
	return {"id": run_id, "name": name, "status": status, "conclusion": conclusion, "started_at": started_at, "completed_at": completed_at}


def test_gate_runs_review_when_a_non_review_check_failed_on_a_clean_same_head(tmp_path: Path) -> None:
	fixture = _gate_fixture(check_runs=[
		_check_run("review / gate", "success", run_id=1),
		_check_run("CI", "success", run_id=2),
		_check_run("CodeQL (javascript-typescript)", "failure", run_id=3),
	])
	result, outputs, calls = _run_gate(tmp_path, fixture)
	assert result.returncode == 0, result.stderr
	assert outputs["should_run"] == "true", result.stdout
	assert outputs.get("skip_reason", "") == "", result.stdout
	assert outputs["deterministic_skip"] == "false"
	assert (f"AUTOFIX_GATE_FAILED_HEAD_CHECK pr=42 head_sha={HEAD} name=CodeQL_(javascript-typescript) conclusion=failure "
		"completed_at=2026-11-06T10:30:00Z count=1") in result.stdout, result.stdout
	assert f"AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason=failed_head_check pr=42 head_sha={HEAD}" in result.stdout
	assert "AUTOFIX_GATE_SKIP " not in result.stdout
	assert _check_runs_calls(calls) == 1 and _reviews_calls(calls) == 1


def _assert_clean_skip_kept(result: subprocess.CompletedProcess, outputs: dict[str, str]) -> None:
	assert outputs["skip_reason"] == "clean_same_head", result.stdout + result.stderr
	assert "AUTOFIX_GATE_FAILED_HEAD_CHECK" not in result.stdout


def test_gate_failed_check_rearm_bounds_and_read_failure(tmp_path: Path) -> None:
	# A failure well before the clean marker was in that review's context: still skipped.
	result, outputs, calls = _run_gate(tmp_path, _gate_fixture(check_runs=[_check_run("CodeQL", "failure", "2026-11-06T08:59:00Z")]))
	_assert_clean_skip_kept(result, outputs)
	assert _check_runs_calls(calls) == 1
	# Inside the default 60-minute grace before the marker: re-armed.
	result, outputs, _ = _run_gate(tmp_path, _gate_fixture(check_runs=[_check_run("CodeQL", "failure", "2026-11-06T09:00:00Z")]))
	assert outputs["should_run"] == "true" and "reason=failed_head_check" in result.stdout, result.stdout
	# Cancelled, timed-out or in-progress runs need no edit: still skipped.
	for run in (_check_run("CodeQL", "cancelled"), _check_run("CodeQL", "timed_out"), _check_run("CodeQL", None, "", status="in_progress")):
		result, outputs, _ = _run_gate(tmp_path, _gate_fixture(check_runs=[run]))
		_assert_clean_skip_kept(result, outputs)
	# Review jobs are excluded.
	result, outputs, _ = _run_gate(tmp_path, _gate_fixture(check_runs=[_check_run("review / gate", "failure")]))
	_assert_clean_skip_kept(result, outputs)
	# Only the newest run per name counts.
	result, outputs, _ = _run_gate(tmp_path, _gate_fixture(check_runs=[_check_run("CI", "failure", run_id=5), _check_run("CI", "success", run_id=6)]))
	_assert_clean_skip_kept(result, outputs)
	# An unparseable completion time is ignored.
	result, outputs, _ = _run_gate(tmp_path, _gate_fixture(check_runs=[_check_run("CodeQL", "failure", "not-a-time")]))
	_assert_clean_skip_kept(result, outputs)
	# A failed read fails open toward review.
	result, outputs, _ = _run_gate(tmp_path, _gate_fixture(check_runs_fail=True))
	assert outputs["should_run"] == "true", result.stdout
	assert f"AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=error reason=check_runs_api_error pr=42 head_sha={HEAD}" in result.stdout
	# The grace window is configurable; garbage falls back to 60 minutes.
	old = _gate_fixture(check_runs=[_check_run("CodeQL", "failure", "2026-11-06T09:30:00Z")])
	result, outputs, _ = _run_gate(tmp_path, old, CLEAN_SAME_HEAD_FAILED_CHECK_GRACE_MINUTES="10")
	_assert_clean_skip_kept(result, outputs)
	for value in ("garbage", "99999", "-5"):
		result, outputs, _ = _run_gate(tmp_path, old, CLEAN_SAME_HEAD_FAILED_CHECK_GRACE_MINUTES=value)
		assert outputs["should_run"] == "true" and "reason=failed_head_check" in result.stdout, (value, result.stdout)
	# A fresh failure also blocks the clean-security-pass merge route.
	fixture = _security_pass_gate_fixture(check_runs=[_check_run("CodeQL", "failure")])
	result, outputs, _ = _run_gate(tmp_path, fixture, **_CLEAN_PASS_ROUTE_ENV)
	assert outputs["should_run"] == "true" and outputs["deterministic_skip"] == "false", result.stdout
	assert "reason=failed_head_check" in result.stdout and "security_pass_clean_same_head" not in result.stdout


def test_gate_failed_check_rearm_wiring() -> None:
	text = GATE_SCRIPT.read_text(encoding="utf-8")
	block = text[text.index("# ----- Clean same-head skip (issue #8952) -----"):text.index("# ----- Identical-failure fingerprint cap -----")]
	code = "\n".join(line for line in block.splitlines() if not line.lstrip().startswith("#"))
	assert code.count("/check-runs") == 1
	reads = code.index("/check-runs")
	assert code.index("/pulls/${PR_NUMBER}/reviews") < reads
	assert code.index('elif [ "${clean_outcome}" = "candidate" ] && [ "$(clean_field security_pass_clean)" = "true" ]; then') > reads
	assert '"${CLEAN_SAME_HEAD_FAILED_CHECK_GRACE_MINUTES:-60}"' in code


def test_parser_reports_the_previous_clean_marker_for_the_head(tmp_path: Path) -> None:
	# Issue #11452 review: the second-newest clean marker for the head bounds
	# the failed-check re-arm to one review per failure.
	comments = [_summary_comment(comment_id=8, created_at="2026-11-06T08:00:00Z"),
		_summary_comment(comment_id=9, created_at="2026-11-06T09:30:00Z"),
		_summary_comment(_clean_marker(head=OTHER_HEAD), comment_id=11, created_at="2026-11-06T09:45:00Z"),
		_summary_comment()]
	decision = _run_parser(tmp_path, comments)[1]
	assert decision["marker_created_at"] == MARKER_TIME and decision["prev_marker_created_at"] == "2026-11-06T09:30:00Z", decision
	assert _run_parser(tmp_path, [_summary_comment()])[1]["prev_marker_created_at"] == "unknown"


def _two_marker_fixture(**overrides: object) -> dict:
	fixture = _gate_fixture(**overrides)
	fixture["comments"].insert(0, {"id": 9, "user": {"login": PIPELINE, "type": "User"}, "created_at": "2026-11-06T09:30:00Z",
		"author_association": "OWNER", "body": "AI autofix editor summary\n\nChange status:\n- not-edited\n\n" + _clean_marker()})
	return fixture


def test_gate_failed_check_rearms_once_per_failure(tmp_path: Path) -> None:
	# A re-armed review that ends clean posts a newer marker; the same failure
	# (before the previous marker) must not re-arm again inside the grace window.
	result, outputs, calls = _run_gate(tmp_path, _two_marker_fixture(check_runs=[_check_run("CodeQL", "failure", "2026-11-06T09:20:00Z")]))
	_assert_clean_skip_kept(result, outputs)
	assert _check_runs_calls(calls) == 1
	# A failure after the previous marker was not seen by a completed review: re-armed.
	result, outputs, _ = _run_gate(tmp_path, _two_marker_fixture(check_runs=[_check_run("CodeQL", "failure", "2026-11-06T09:45:00Z")]))
	assert outputs["should_run"] == "true" and "reason=failed_head_check" in result.stdout, result.stdout


def test_gate_failed_check_read_is_paginated(tmp_path: Path) -> None:
	# A failure on the second page of check runs still re-arms the review.
	pages = [[_check_run(f"job-{n}", "success", run_id=n) for n in range(100)], [_check_run("CodeQL", "failure", run_id=500)]]
	result, outputs, calls = _run_gate(tmp_path, _gate_fixture(check_runs_pages=pages))
	assert outputs["should_run"] == "true" and "name=CodeQL conclusion=failure" in result.stdout, result.stdout
	call = next(call for call in calls if any("/check-runs" in arg for arg in call))
	assert "--paginate" in call
	# All pages green: the clean skip stays.
	result, outputs, _ = _run_gate(tmp_path, _gate_fixture(check_runs_pages=[[_check_run("CI", "success")], [_check_run("Lint", "success", run_id=2)]]))
	_assert_clean_skip_kept(result, outputs)


# ---------------------------------------------------------------------------
# Same review code across support SHAs and the null-mergeable re-read
# (issue #12223)
# ---------------------------------------------------------------------------

COMPARE_URL = f"repos/shubhodeep1/coding-workflows/compare/{SUPPORT}...{OTHER_SUPPORT}?per_page=1"
NON_REVIEW_PATHS = ("tests/x.py", "docs/a.md", "changelog.d/1.md", "agents.d/x.md",
	"scripts/final_ci_overflow.sh", "README.md", ".github/workflows/ci.yml")
CLEAN_COUNTS = "matching_markers=1 untrusted_markers=0 malformed_markers=0"


def _compare(*paths: str | tuple[str, str], status: str = "ahead") -> dict:
	files = []
	for path in paths:
		if isinstance(path, tuple):
			files.append({"filename": path[0], "previous_filename": path[1], "status": "renamed"})
		else:
			files.append({"filename": path, "status": "modified"})
	return {"status": status, "ahead_by": 1, "files": files}


def _compare_calls(calls: list[list[str]]) -> list[str]:
	return [arg for call in calls for arg in call if "/compare/" in arg]


def _pr_reads(calls: list[list[str]]) -> int:
	return sum(1 for call in calls if any(arg.endswith("/pulls/42") for arg in call))


def _sleeps(tmp_path: Path) -> list[str]:
	return (tmp_path / "sleep.log").read_text(encoding="utf-8").split()


def test_gate_skips_when_support_changed_only_non_review_files(tmp_path: Path) -> None:
	result, outputs, calls = _run_gate(tmp_path, _gate_fixture(compare=_compare(*NON_REVIEW_PATHS)), REVIEW_SUPPORT_SHA=OTHER_SUPPORT)
	assert result.returncode == 0, result.stderr
	assert outputs["should_run"] == "false" and outputs["skip_reason"] == "clean_same_head", result.stdout
	assert f"AUTOFIX_GATE_SKIP reason=clean_same_head pr=42 head_sha={HEAD} marker_run=777 marker_comment_id=10 support_compare=same_code\n" in result.stdout
	assert _compare_calls(calls) == [COMPARE_URL]
	# Every later invalidator still runs.
	assert _reviews_calls(calls) == 1 and _check_runs_calls(calls) == 1
	# An empty file list with status=ahead is the same review code.
	result, outputs, _ = _run_gate(tmp_path, _gate_fixture(compare=_compare()), REVIEW_SUPPORT_SHA=OTHER_SUPPORT)
	assert outputs["skip_reason"] == "clean_same_head", result.stdout


@pytest.mark.parametrize("change", [
	"prompts/mode-review.txt",
	".github/workflows/review_autofix.yml",
	".github/workflows/internal-review.yml",
	"scripts/review_run_reviewers.sh",
	"scripts/gh_helpers.sh",
	"scripts/stage_workflow_support.sh",
	"scripts/review_brand_new_step.sh",
	"scripts/brand_new_helper.sh",
	"scripts/setup_serena.sh",
	"workflow-templates/ai-review.yml",
	".github/ai/web_egress_allowlist.json",
	"unattended_system_instructions.md",
	"foo/bar.txt",
	"scripts/nested/tool.sh",
	("docs/renamed.txt", "prompts/old.txt"),
	"tests/../prompts/x.txt",
	"tests/\x01bad.py",
])
def test_gate_reviews_when_support_changed_review_code(tmp_path: Path, change: str | tuple[str, str]) -> None:
	result, outputs, calls = _run_gate(tmp_path, _gate_fixture(compare=_compare("tests/x.py", change)), REVIEW_SUPPORT_SHA=OTHER_SUPPORT)
	assert result.returncode == 0, result.stderr
	assert outputs["should_run"] == "true", result.stdout
	assert (f"AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason=support_changed pr=42 head_sha={HEAD} {CLEAN_COUNTS} "
		"support_compare=changed\n") in result.stdout, result.stdout
	assert _compare_calls(calls) == [COMPARE_URL]
	assert _reviews_calls(calls) == 0 and _check_runs_calls(calls) == 0


def test_gate_support_compare_doubt_reviews(tmp_path: Path) -> None:
	cases = [
		("error", _gate_fixture(compare_fail=True)),
		("error", _gate_fixture(compare={"status": "ahead", "files": "not-a-list"})),
		("error", _gate_fixture(compare={"status": 1, "files": []})),
		("error", _gate_fixture(compare={"status": "ahead", "ahead_by": 1})),
		("changed", _gate_fixture(compare=_compare(*[f"tests/t{i}.py" for i in range(300)]))),
		("changed", _gate_fixture(compare=_compare("tests/x.py", status="diverged"))),
		("changed", _gate_fixture(compare=_compare("tests/x.py", status="behind"))),
		("changed", _gate_fixture(compare=_compare(status="identical"))),
	]
	for token, fixture in cases:
		result, outputs, calls = _run_gate(tmp_path, fixture, REVIEW_SUPPORT_SHA=OTHER_SUPPORT)
		assert result.returncode == 0, result.stderr
		assert outputs["should_run"] == "true", (token, result.stdout)
		assert (f"outcome=no_skip reason=support_changed pr=42 head_sha={HEAD} {CLEAN_COUNTS} support_compare={token}\n") in result.stdout, (token, result.stdout)
		assert len(_compare_calls(calls)) == 1
	# support=none, a malformed or an empty current support SHA: no compare.
	none_fixture = _gate_fixture(compare=_compare("tests/x.py"))
	none_fixture["comments"][0]["body"] = "AI autofix editor summary\n\nChange status:\n- not-edited\n\n" + _clean_marker(support="none")
	for fixture, support in ((none_fixture, OTHER_SUPPORT), (_gate_fixture(compare=_compare("tests/x.py")), "not-a-sha"),
			(_gate_fixture(compare=_compare("tests/x.py")), "")):
		result, outputs, calls = _run_gate(tmp_path, fixture, REVIEW_SUPPORT_SHA=support)
		assert outputs["should_run"] == "true", (support, result.stdout)
		assert f"outcome=no_skip reason=support_changed pr=42 head_sha={HEAD} {CLEAN_COUNTS}\n" in result.stdout, (support, result.stdout)
		assert _compare_calls(calls) == [] and "support_compare=" not in result.stdout


def test_gate_same_code_support_keeps_the_later_invalidators(tmp_path: Path) -> None:
	human = {"id": 11, "user": {"login": "alice", "type": "User"}, "created_at": "2026-11-06T11:00:00Z", "body": "please look again"}
	failure = {"id": 12, "user": {"login": PIPELINE, "type": "User"}, "created_at": "2026-11-06T11:00:00Z",
		"body": "**AI review/autofix failed**\n<!-- review-autofix-failure:v1 head=x -->"}
	cases = [
		("newer_human_comment", _gate_fixture(compare=_compare("tests/x.py"))),
		("newer_failure_marker", _gate_fixture(compare=_compare("tests/x.py"))),
		("failed_head_check", _gate_fixture(compare=_compare("tests/x.py"), check_runs=[_check_run("CodeQL", "failure", run_id=3)])),
	]
	cases[0][1]["comments"].append(human)
	cases[1][1]["comments"].append(failure)
	for reason, fixture in cases:
		result, outputs, calls = _run_gate(tmp_path, fixture, REVIEW_SUPPORT_SHA=OTHER_SUPPORT)
		assert result.returncode == 0, result.stderr
		assert outputs["should_run"] == "true", (reason, result.stdout)
		assert f"AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason={reason} pr=42 head_sha={HEAD} {CLEAN_COUNTS} support_compare=same_code\n" in result.stdout, (reason, result.stdout)
		assert _compare_calls(calls) == [COMPARE_URL]


def test_gate_identical_support_makes_no_compare_call(tmp_path: Path) -> None:
	result, outputs, calls = _run_gate(tmp_path, _gate_fixture(compare=_compare("prompts/x.txt")))
	assert outputs["skip_reason"] == "clean_same_head", result.stdout
	assert _compare_calls(calls) == [] and "support_compare=" not in result.stdout


def test_parser_accepts_a_same_code_support_sha(tmp_path: Path) -> None:
	rc, decision = _run_parser(tmp_path, [_summary_comment()], support=OTHER_SUPPORT)
	assert rc == 0 and decision["decision"] == "no_skip" and decision["reason"] == "support_changed"
	assert decision["marker_support"] == SUPPORT
	rc, decision = _run_parser(tmp_path, [_summary_comment()], support=OTHER_SUPPORT, same_code_support=SUPPORT)
	assert rc == 0 and decision["decision"] == "candidate", decision
	for value in (OTHER_SUPPORT, "", "x" * 40, SUPPORT[:39], "none"):
		rc, decision = _run_parser(tmp_path, [_summary_comment()], support=OTHER_SUPPORT, same_code_support=value)
		assert decision["reason"] == "support_changed", value
	rc, decision = _run_parser(tmp_path, [_summary_comment(_clean_marker(support="none"))], support=OTHER_SUPPORT, same_code_support="none")
	assert decision["reason"] == "support_changed" and decision["marker_support"] == "none"
	rc, decision = _run_parser(tmp_path, [])
	assert decision["marker_support"] == ""


def test_gate_rereads_null_mergeable(tmp_path: Path) -> None:
	# null, then true: the clean skip applies.
	result, outputs, calls = _run_gate(tmp_path, _gate_fixture(pr_sequence=[{"mergeable": None, "mergeable_state": "unknown"}]))
	assert result.returncode == 0, result.stderr
	assert outputs["skip_reason"] == "clean_same_head", result.stdout
	assert f"AUTOFIX_GATE_MERGEABLE_RETRY pr=42 head_sha={HEAD} reads=1 mergeable=true mergeable_state=clean outcome=known" in result.stdout
	assert _pr_reads(calls) == 2 and _sleeps(tmp_path) == ["5"]
	# null three times: today's mergeable_not_true answer.
	result, outputs, calls = _run_gate(tmp_path, _gate_fixture(pr={"mergeable": None, "mergeable_state": "unknown"}))
	assert outputs["should_run"] == "true", result.stdout
	assert f"AUTOFIX_GATE_MERGEABLE_RETRY pr=42 head_sha={HEAD} reads=2 mergeable=unknown mergeable_state=unknown outcome=still_unknown" in result.stdout
	assert "AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=no_skip reason=mergeable_not_true pr=42" in result.stdout
	assert _pr_reads(calls) == 3 and _sleeps(tmp_path) == ["5", "5"]
	# false or dirty: never retried.
	for pr in ({"mergeable": False, "mergeable_state": "dirty"}, {"mergeable": None, "mergeable_state": "dirty"}):
		result, outputs, calls = _run_gate(tmp_path, _gate_fixture(pr=pr))
		assert "AUTOFIX_GATE_MERGEABLE_RETRY" not in result.stdout, pr
		assert _pr_reads(calls) == 1 and _sleeps(tmp_path) == [], pr
		assert "outcome=no_skip reason=mergeable_not_true pr=42" in result.stdout
	# The head moved, or the re-read failed: the answer stays unknown.
	moved = {"mergeable": True, "head": {"ref": "ai/issue-42", "sha": OTHER_HEAD, "repo": {"full_name": "o/r"}}}
	for second, outcome in ((moved, "head_moved"), ("fail", "read_failed")):
		result, outputs, calls = _run_gate(tmp_path, _gate_fixture(pr_sequence=[{"mergeable": None}, second]))
		assert result.returncode == 0, result.stderr
		assert f"reads=1 mergeable=unknown mergeable_state=clean outcome={outcome}" in result.stdout, result.stdout
		assert "outcome=no_skip reason=mergeable_not_true pr=42" in result.stdout
		assert outputs["should_run"] == "true"
	# No same-head check could use the value: no re-read.
	for env in ({"AUTOFIX_SKIP_CLEAN_SAME_HEAD": "false", "AUTOFIX_SKIP_TERMINAL_SAME_HEAD": "false"}, {"FORCE_RB_JUDGE": "true"},
			{"EVENT_NAME": "pull_request", "EVENT_ACTION": "synchronize"}, {"EVENT_NAME": "pull_request", "EVENT_ACTION": "opened"}):
		result, outputs, calls = _run_gate(tmp_path, _gate_fixture(pr={"mergeable": None}), **env)
		assert "AUTOFIX_GATE_MERGEABLE_RETRY" not in result.stdout, env
		assert _pr_reads(calls) == 1 and _sleeps(tmp_path) == [], env
	# A retargeted base keeps its deliberately cleared value (static: the
	# retarget helper is not staged in this harness).
	text = GATE_SCRIPT.read_text(encoding="utf-8")
	block = text[text.index("# ----- Null mergeable re-read (issue #12223) -----"):text.index("# ----- Terminal same-head skip (workflow_dispatch only) -----")]
	assert '&& [ "${pr_base_retargeted:-}" != "true" ] \\' in block


SCRIPT_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_.-])scripts/([A-Za-z0-9_.-]+\.[A-Za-z0-9]+)")
STAGED_TOKEN_RE = re.compile(r"\.codex-(?:workflow|head-gate)-src/scripts/([A-Za-z0-9_.-]+\.[A-Za-z0-9]+)")
SUPPORT_DIR_TOKEN_RE = re.compile(r"\$\{?SUPPORT_SCRIPTS_DIR\}?/([A-Za-z0-9_.-]+\.[A-Za-z0-9]+)")
# A literal `for f in a b c; do` loop whose body installs .codex-workflow-src/scripts/${f}.
STAGE_LOOP_RE = re.compile(r'^[ \t]*for f in ([^;$\n]+); do\n[ \t]*src="\.codex-workflow-src/scripts/\$\{f\}"', re.MULTILINE)


def _gate_list(name: str) -> set[str]:
	match = re.search(rf'^{name}="([^"]*)"', GATE_SCRIPT.read_text(encoding="utf-8"), re.MULTILINE)
	assert match, name
	return set(match.group(1).split())


def test_review_code_list_classifies_every_staged_script() -> None:
	review = _gate_list("gate_review_code_scripts")
	post = _gate_list("gate_post_verdict_scripts")
	assert review and post and not (review & post), sorted(review & post)
	stage = (REPO_ROOT / "scripts" / "stage_workflow_support.sh").read_text(encoding="utf-8")
	lists = re.findall(r'^(?:REQUIRED|MAIN_PRIMARY|OPTIONAL)_BOOTSTRAP_SCRIPTS="([^"]*)"', stage, re.MULTILINE)
	assert len(lists) >= 3
	names = {"stage_workflow_support.sh"}
	for value in lists:
		names |= {token for token in value.split() if not token.startswith("$")}
	loops = STAGE_LOOP_RE.findall(stage)
	assert loops, "no literal staging loop found in stage_workflow_support.sh"
	for value in loops:
		names |= set(value.split())
	workflow_text = WORKFLOW.read_text(encoding="utf-8")
	names |= set(SCRIPT_TOKEN_RE.findall(workflow_text))
	names |= set(SUPPORT_DIR_TOKEN_RE.findall(workflow_text))
	for name in sorted(review):
		path = REPO_ROOT / "scripts" / name
		if path.is_file():
			names |= set(STAGED_TOKEN_RE.findall(path.read_text(encoding="utf-8", errors="replace")))
	unclassified = sorted(names - review - post)
	assert not unclassified, f"add these to gate_review_code_scripts or gate_post_verdict_scripts: {unclassified}"
	missing = sorted(name for name in review | post if not (REPO_ROOT / "scripts" / name).is_file())
	assert not missing, missing


# ---------------------------------------------------------------------------
# Issue #12765: a security-hold sweep dispatch re-arms one review
# ---------------------------------------------------------------------------


def _security_hold_dispatch(*, created_at: str = "2026-11-06T12:00:00Z", author: str = PIPELINE, author_type: str = "User",
		head: str = HEAD, comment_id: int = 40) -> dict[str, object]:
	return {"id": comment_id, "author_login": author, "author_type": author_type, "created_at": created_at,
		"body": f"Scheduled a full review of this head.\n\n<!-- ai:security-hold-dispatch:v1 head={head} followup=900 tracker=0 attempt=1 -->"}


def test_parser_security_hold_dispatch_after_the_clean_marker_rearms(tmp_path: Path) -> None:
	for author, author_type in ((PIPELINE, "User"), ("github-actions[bot]", "Bot")):
		comments = [_summary_comment(), _security_hold_dispatch(author=author, author_type=author_type)]
		decision = _run_parser(tmp_path, comments)[1]
		assert decision["decision"] == "no_skip" and decision["reason"] == "security_hold_resume", (author, decision)


def test_parser_security_hold_dispatch_that_cannot_rearm(tmp_path: Path) -> None:
	for comment in (
		_security_hold_dispatch(created_at="2026-11-05T00:00:00Z"),
		_security_hold_dispatch(author="mallory", author_type="Bot"),
		_security_hold_dispatch(head=OTHER_HEAD, author="github-actions[bot]", author_type="Bot"),
	):
		decision = _run_parser(tmp_path, [_summary_comment(), comment])[1]
		assert decision["reason"] == "none", (comment, decision)
	# The re-armed review's editor summary (no clean marker: the hold stands)
	# ends the re-arm.
	later_summary = _summary_comment(body="AI autofix editor summary\n\nChange status:\n- not-edited\n", comment_id=50, created_at="2026-11-06T13:00:00Z")
	decision = _run_parser(tmp_path, [_summary_comment(), _security_hold_dispatch(), later_summary])[1]
	assert decision["reason"] == "none", decision
