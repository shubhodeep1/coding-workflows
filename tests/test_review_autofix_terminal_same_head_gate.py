"""Contract + behaviour tests for the review gate's terminal same-head skip.

PR #4077 (head ``0d30bc69``) reached the terminal same-head partial-finalize
state (``resume_state=no_progress``, ``resume_should_continue=false``) at
2026-09-12T15:55Z. The review_autofix_sweep cron then re-dispatched the PR
every 30 minutes for the next 12.5 hours (~25 runs, e.g. 34703936345), each
one restoring the cached terminal state and exiting neutral after ~6 minutes
of runner setup. The ``Evaluate review gate`` step now reads the newest
``<!-- REVIEW_AUTOFIX_PARTIAL_V1 -->`` marker for the PR's current head and
skips a ``workflow_dispatch`` run when that marker is terminal.

These tests pin:
  1. the wiring in ``.github/workflows/review_autofix.yml`` (env defaults,
     the head_sha ride-along on the existing /pulls fetch, the bypasses,
     the stable log prefixes);
  2. the decision logic of the embedded Python parser, executed directly
     against marker fixtures.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from review_autofix_step_scripts import expanded_review_autofix_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
README = REPO_ROOT / "README.md"

HEAD = "0d30bc69a97515971054c8a867cdef4cb5bf6003"
OTHER_HEAD = "a3d0b5d9facbab7ba4c51ccf78dfe0cfd0236ebf"
BOT_LOGIN = "codex"
MARKER_AUTHOR_LOGIN = "workflow-pat-user"


def _workflow_text() -> str:
	# The gate body lives in scripts/review_autofix_step_evaluate_gate.sh.
	return expanded_review_autofix_text()


def _gate_block() -> str:
	lines = _workflow_text().splitlines()
	needle = "- name: Evaluate review gate"
	for idx, line in enumerate(lines):
		if line.strip() != needle:
			continue
		step_indent = len(line) - len(line.lstrip(" "))
		end = len(lines)
		for j in range(idx + 1, len(lines)):
			candidate = lines[j]
			if candidate.strip().startswith("- name:"):
				indent = len(candidate) - len(candidate.lstrip(" "))
				if indent == step_indent:
					end = j
					break
		return "\n".join(lines[idx:end])
	raise AssertionError("Evaluate review gate step not found")


def _terminal_parser_script() -> str:
	gate_lines = _gate_block().splitlines()
	start_idx = -1
	for idx, line in enumerate(gate_lines):
		if "terminal_decision=" in line and "python3 - <<'PY'" in line:
			start_idx = idx + 1
			break
	if start_idx < 0:
		raise AssertionError("terminal same-head parser heredoc not found in the gate step")
	body: list[str] = []
	for line in gate_lines[start_idx:]:
		if line.strip() == "PY":
			return textwrap.dedent("\n".join(body))
		body.append(line)
	raise AssertionError("terminal same-head parser heredoc missing its PY terminator")


def _marker(head_sha: str, *, resume_state: str, resume_round: int, should_continue: bool, limit: int = 3) -> str:
	continue_text = "true" if should_continue else "false"
	return textwrap.dedent(
		f"""\
		<!-- REVIEW_AUTOFIX_PARTIAL_V1 -->
		**AI review/autofix partial finalize**

		Same-head resume stops here because {resume_state.replace('_', ' ')}.

		- Resume state: {resume_state}
		- Head SHA: {head_sha}

		```text
		partial_finalize=true
		reason=recoverable_failure
		phase=editor
		completed_scope=reviewers,consolidator,parser,ledger
		incomplete_scope=editor
		validated_edits_committed=false
		edits_pushed=false
		validation_tail_can_complete=true
		edits_withheld_for_safety=false
		withheld_reason=none
		head_sha={head_sha}
		base_ref=main
		resume_round={resume_round}
		resume_round_limit={limit}
		resume_state={resume_state}
		resume_should_continue={continue_text}
		```
		"""
	)


def _run_parser(comments: list[dict[str, object]], head_sha: str, final_ci_comments: list[dict[str, object]] | None = None) -> dict[str, str]:
	env = dict(os.environ)
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	env.pop("FINAL_CI_FAILED_MARKER_COMMENTS_JSON", None)
	if final_ci_comments is not None:
		env["FINAL_CI_FAILED_MARKER_COMMENTS_JSON"] = json.dumps(final_ci_comments)
		env["GATE_PR_NUMBER"] = "4077"
	env["PARTIAL_MARKER_COMMENTS_JSON"] = json.dumps([{"author_login": MARKER_AUTHOR_LOGIN, **comment} for comment in comments])
	env["GATE_HEAD_SHA"] = head_sha
	env["GATE_BASE_REF"] = "main"
	env["GATE_BOT_LOGIN"] = BOT_LOGIN
	env["GATE_MARKER_AUTHOR_LOGIN"] = MARKER_AUTHOR_LOGIN
	result = subprocess.run(
		[sys.executable, "-"],
		input=_terminal_parser_script(),
		env=env,
		text=True,
		capture_output=True,
		check=True,
	)
	decision: dict[str, str] = {}
	for line in result.stdout.splitlines():
		key, sep, value = line.partition("=")
		if sep:
			decision[key] = value
	return decision


# ---------------------------------------------------------------------------
# Wiring contract
# ---------------------------------------------------------------------------


def test_gate_declares_terminal_same_head_env_with_defaults() -> None:
	gate = _gate_block()
	assert "AUTOFIX_SKIP_TERMINAL_SAME_HEAD: ${{ vars.AUTOFIX_SKIP_TERMINAL_SAME_HEAD }}" in gate
	# CLAUDE.md §4: the shell default is `true`; the var only ever turns it off.
	assert '[ "${AUTOFIX_SKIP_TERMINAL_SAME_HEAD:-true}" != "false" ]' in gate
	# Same expression as the retrigger_guard step so a stall-poller
	# force_rb_judge dispatch is never swallowed here.
	force_rb_judge_expression = "FORCE_RB_JUDGE: ${{ (inputs.force_rb_judge || github.event.inputs.force_rb_judge == 'true') && 'true' || 'false' }}"
	assert gate.count(force_rb_judge_expression) == 1
	assert _workflow_text().count(force_rb_judge_expression) == 2
	assert '[ "${FORCE_RB_JUDGE:-false}" != "true" ]' in gate


def test_gate_head_sha_rides_on_existing_pulls_fetch() -> None:
	gate = _gate_block()
	# The terminal skip reuses the initial projection. A second read occurs
	# only before posting a head-bound intentional-skip notice: that head may
	# have moved since the original gate fetch (issue #4985).
	# The first read goes through the classified retry helper (issue #6634).
	assert gate.count('gh api "repos/${REPOSITORY}/pulls/${PR_NUMBER}"') == 1
	assert gate.count('_pr_gate="$(gh_api_retry "repos/${REPOSITORY}/pulls/${PR_NUMBER}"') == 1
	assert 'skip_notice_live_head="$(gh api "repos/${REPOSITORY}/pulls/${PR_NUMBER}" --jq' in gate
	assert 'head_sha: (.head.sha // "")' in gate
	assert """pr_head_sha_gate="$(printf '%s' "${_pr_gate}" | jq -r '.head_sha // ""' 2>/dev/null || echo "")\"""" in gate
	assert 'pr_head_sha_gate=""' in gate


def test_gate_terminal_skip_is_dispatch_only_and_has_bypasses() -> None:
	gate = _gate_block()
	# GitHub documents the called workflow's github context as the caller's
	# context, so wrapper workflow_dispatch runs retain this event name.
	assert '[ "${EVENT_NAME}" = "workflow_dispatch" ]' in gate
	assert "reusable workflow retains its caller's `github` context" in gate
	# force-review marker + label bypass, mirroring the deterministic skip.
	assert 'AUTOFIX_GATE_TERMINAL_SAME_HEAD_OVERRIDE pr=${PR_NUMBER} head_sha=${pr_head_sha_gate:-unknown} reason=force_review_marker' in gate
	# Conflicted / unknown mergeability keeps the PR on codex-agent.
	assert 'elif [ "${pr_mergeable}" != "true" ]; then' in gate
	assert "reason=mergeable_not_true" in gate
	assert "reason=head_sha_unavailable" in gate
	# Only marker comments reach the parser.
	assert 'select((.body // "") | contains("<!-- REVIEW_AUTOFIX_PARTIAL_V1 -->"))' in gate
	assert 'author_login: (.user.login // "")' in gate
	assert 'GATE_BOT_LOGIN="${AUTOFIX_BOT_LOGIN:-codex}"' in gate
	assert 'GATE_MARKER_AUTHOR_LOGIN="${terminal_marker_author_login}"' in gate
	assert "gh api user --jq '.login // \"\"'" in gate
	assert 'gh api --paginate -X GET "repos/${REPOSITORY}/issues/${PR_NUMBER}/comments"' in gate
	# Fail-open paths are logged with stable prefixes.
	assert "AUTOFIX_GATE_TERMINAL_SAME_HEAD_QUERY_FAILED pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} reason=marker_author_unavailable" in gate
	assert "AUTOFIX_GATE_TERMINAL_SAME_HEAD_QUERY_FAILED pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} reason=api_error" in gate
	assert "AUTOFIX_GATE_TERMINAL_SAME_HEAD_QUERY_FAILED pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} reason=parse_error" in gate
	# The skip decision itself.
	assert 'SKIP_REASON="terminal_same_head"' in gate
	assert "AUTOFIX_GATE_SKIP reason=terminal_same_head pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} resume_state=${terminal_resume_state}" in gate
	assert "AUTOFIX_GATE_NO_SKIP_TERMINAL_SAME_HEAD pr=${PR_NUMBER} head_sha=${pr_head_sha_gate}" in gate


def test_gate_terminal_skip_runs_after_self_trigger_skip_and_before_deterministic_skip() -> None:
	gate = _gate_block()
	self_trigger = gate.index('SKIP_REASON="self_triggered_autofix"')
	terminal = gate.index('SKIP_REASON="terminal_same_head"')
	deterministic = gate.index("# Deterministic pre-review skip (last gate check):")
	assert self_trigger < terminal < deterministic


def test_readme_documents_terminal_same_head_skip() -> None:
	readme = README.read_text(encoding="utf-8")
	assert "| `AUTOFIX_SKIP_TERMINAL_SAME_HEAD` | No | `true` | review_autofix |" in readme
	assert "AUTOFIX_GATE_SKIP reason=terminal_same_head" in readme
	assert "AUTOFIX_GATE_TERMINAL_SAME_HEAD_QUERY_FAILED" in readme
	ci_workflow = CI_WORKFLOW.read_text(encoding="utf-8")
	assert "python3 -m pytest -q -p no:cacheprovider tests/test_review_autofix_terminal_same_head_gate.py" in ci_workflow


# ---------------------------------------------------------------------------
# Parser behaviour
# ---------------------------------------------------------------------------


def test_parser_marks_newest_terminal_marker_for_current_head() -> None:
	assert MARKER_AUTHOR_LOGIN != BOT_LOGIN
	comments = [
		{"id": 1, "created_at": "2026-09-12T15:24:58Z", "body": _marker(HEAD, resume_state="in_progress", resume_round=2, should_continue=True)},
		{"id": 2, "created_at": "2026-09-12T15:55:33Z", "body": _marker(HEAD, resume_state="no_progress", resume_round=3, should_continue=False)},
	]
	decision = _run_parser(comments, HEAD)
	assert decision["terminal"] == "true"
	assert decision["matching_markers"] == "2"
	assert decision["resume_state"] == "no_progress"
	assert decision["resume_round"] == "3"
	assert decision["resume_round_limit"] == "3"
	assert decision["marker_comment_id"] == "2"
	assert decision["untrusted_markers"] == "0"


def test_parser_does_not_skip_current_head_for_legacy_or_other_base_markers() -> None:
	bound_marker = _marker(HEAD, resume_state="no_progress", resume_round=3, should_continue=False)
	comments = [
		{"id": 1, "body": bound_marker.replace("base_ref=main\n", "")},
		{"id": 2, "body": bound_marker.replace("base_ref=main", "base_ref=stack/a")},
	]
	decision = _run_parser(comments, HEAD)
	assert decision["terminal"] == "false"
	assert decision["matching_markers"] == "0"


def test_parser_ignores_markers_for_other_heads() -> None:
	comments = [
		{"id": 7, "created_at": "2026-09-12T11:42:29Z", "body": _marker(OTHER_HEAD, resume_state="round_budget_exhausted", resume_round=3, should_continue=False)},
	]
	decision = _run_parser(comments, HEAD)
	assert decision["terminal"] == "false"
	assert decision["matching_markers"] == "0"
	assert decision["marker_comment_id"] == "unknown"


def test_parser_newest_marker_wins_even_when_older_one_was_terminal() -> None:
	# A later round that is allowed to continue (for example after the
	# operator raised REVIEW_MAX_RESUME_ROUNDS) must reopen the head.
	comments = [
		{"id": 3, "created_at": "2026-09-12T15:55:33Z", "body": _marker(HEAD, resume_state="round_budget_exhausted", resume_round=3, should_continue=False)},
		{"id": 4, "created_at": "2026-09-12T16:30:00Z", "body": _marker(HEAD, resume_state="in_progress", resume_round=4, should_continue=True, limit=5)},
	]
	decision = _run_parser(comments, HEAD)
	assert decision["terminal"] == "false"
	assert decision["matching_markers"] == "2"
	assert decision["resume_round"] == "4"


def test_parser_ignores_newer_markers_from_untrusted_authors() -> None:
	trusted_resumable = {"id": 12, "created_at": "2026-09-12T15:55:33Z", "body": _marker(HEAD, resume_state="in_progress", resume_round=2, should_continue=True)}
	untrusted_terminal = {"id": 13, "created_at": "2026-09-12T16:00:00Z", "author_login": BOT_LOGIN, "body": _marker(HEAD, resume_state="no_progress", resume_round=3, should_continue=False)}
	decision = _run_parser([trusted_resumable, untrusted_terminal], HEAD)
	assert decision["terminal"] == "false"
	assert decision["matching_markers"] == "1"
	assert decision["untrusted_markers"] == "1"
	assert decision["commit_bot_markers"] == "1"
	assert decision["marker_comment_id"] == "12"

	trusted_terminal = {"id": 14, "created_at": "2026-09-12T16:05:00Z", "body": _marker(HEAD, resume_state="no_progress", resume_round=3, should_continue=False)}
	untrusted_resumable = {"id": 15, "created_at": "2026-09-12T16:10:00Z", "author_login": "mallory", "body": _marker(HEAD, resume_state="in_progress", resume_round=4, should_continue=True, limit=5)}
	decision = _run_parser([trusted_terminal, untrusted_resumable], HEAD)
	assert decision["terminal"] == "true"
	assert decision["matching_markers"] == "1"
	assert decision["untrusted_markers"] == "1"
	assert decision["commit_bot_markers"] == "0"
	assert decision["marker_comment_id"] == "14"


def test_parser_head_match_is_case_insensitive_and_requires_partial_marker() -> None:
	comments = [
		{"id": 5, "created_at": "2026-09-12T15:55:33Z", "body": _marker(HEAD.upper(), resume_state="no_progress", resume_round=3, should_continue=False)},
		# Comment text that merely mentions the head but has no fenced block.
		{"id": 6, "created_at": "2026-09-12T16:00:00Z", "body": f"head_sha={HEAD}\nresume_should_continue=false"},
	]
	decision = _run_parser(comments, HEAD)
	assert decision["terminal"] == "true"
	assert decision["matching_markers"] == "1"
	assert decision["marker_comment_id"] == "5"


def test_parser_fails_open_on_garbage_input() -> None:
	env = dict(os.environ)
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	env["PARTIAL_MARKER_COMMENTS_JSON"] = "not json at all"
	env["GATE_HEAD_SHA"] = HEAD
	env["GATE_BOT_LOGIN"] = BOT_LOGIN
	env["GATE_MARKER_AUTHOR_LOGIN"] = MARKER_AUTHOR_LOGIN
	result = subprocess.run([sys.executable, "-"], input=_terminal_parser_script(), env=env, text=True, capture_output=True, check=False)
	assert result.returncode != 0
	assert result.stdout == ""
	assert "reason=parse_error" in _gate_block()

	# An empty head SHA can never match a marker.
	decision = _run_parser(
		[{"id": 9, "created_at": "2026-09-12T15:55:33Z", "body": _marker("", resume_state="no_progress", resume_round=3, should_continue=False)}],
		"",
	)
	assert decision["terminal"] == "false"


def test_parser_sanitises_values_for_log_lines() -> None:
	body = _marker(HEAD, resume_state="no_progress", resume_round=3, should_continue=False).replace(
		"resume_state=no_progress", "resume_state=no progress; rm -rf $HOME"
	)
	decision = _run_parser([{"id": 11, "created_at": "2026-09-12T15:55:33Z", "body": body}], HEAD)
	assert decision["terminal"] == "true"
	assert decision["resume_state"] == "noprogressrm-rfHOME"


# The clean same-head skip cases (issue #8952) live in
# tests/test_review_autofix_clean_same_head_gate.py and are collected here,
# since CI already runs this file and ci.yml was outside that issue's file
# grant. A name clash would hide a test, so it fails loudly.
def _collect_clean_same_head_cases() -> None:
	spec = importlib.util.spec_from_file_location(
		"review_autofix_clean_same_head_gate_cases",
		Path(__file__).resolve().parent / "test_review_autofix_clean_same_head_gate.py",
	)
	cases = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(cases)
	collected = 0
	for case_name in dir(cases):
		if case_name.startswith("test_") and callable(getattr(cases, case_name)):
			assert case_name not in globals(), case_name
			globals()[case_name] = getattr(cases, case_name)
			collected += 1
	# A renamed or emptied cases module must fail loudly, not collect nothing.
	assert collected >= 15, f"only {collected} clean same-head cases collected"


_collect_clean_same_head_cases()


# ---------------------------------------------------------------------------
# Final-CI hand-back re-arms one review (final-ci-failure-ci-fix plan, Phase 1)
# ---------------------------------------------------------------------------

TERMINAL_TIME = "2026-09-12T15:55:33Z"


def _terminal_comments() -> list[dict[str, object]]:
	return [{"id": 2, "created_at": TERMINAL_TIME, "body": _marker(HEAD, resume_state="no_progress", resume_round=3, should_continue=False)}]


def _final_ci(created_at: str, *, author: str = "github-actions[bot]", author_type: str = "Bot", head: str = HEAD, pr: str = "4077") -> dict[str, object]:
	return {"id": 9, "author_login": author, "author_type": author_type, "created_at": created_at,
		"body": f"**The final CI run failed.**\n\n<!-- ai:final-ci-failed:v1 pr={pr} head={head} -->"}


def test_parser_final_ci_failed_marker_after_terminal_marker_rearms() -> None:
	for created_at in (TERMINAL_TIME, "2026-09-12T16:30:00Z"):
		for author, author_type in (("github-actions[bot]", "Bot"), (MARKER_AUTHOR_LOGIN, "User")):
			decision = _run_parser(_terminal_comments(), HEAD, [_final_ci(created_at, author=author, author_type=author_type)])
			assert decision["terminal"] == "false" and decision["final_ci_failed"] == "true", (created_at, author)


def test_parser_final_ci_failed_marker_that_cannot_rearm() -> None:
	for comment in (
		_final_ci("2026-09-12T15:00:00Z"),
		_final_ci("2026-09-12T16:30:00Z", author="mallory"),
		_final_ci("2026-09-12T16:30:00Z", author_type="User"),
		_final_ci("2026-09-12T16:30:00Z", head=OTHER_HEAD),
		_final_ci("2026-09-12T16:30:00Z", pr="1"),
	):
		decision = _run_parser(_terminal_comments(), HEAD, [comment])
		assert decision["terminal"] == "true" and decision["final_ci_failed"] == "false", comment
	assert _run_parser(_terminal_comments(), HEAD)["final_ci_failed"] == "false"


def test_gate_logs_the_final_ci_failed_reason() -> None:
	gate = _gate_block()
	assert 'FINAL_CI_FAILED_MARKER_COMMENTS_JSON="${terminal_final_ci_comments_json}" GATE_PR_NUMBER="${PR_NUMBER}"' in gate
	assert 'terminal_no_skip_reason=" reason=final_ci_failed"' in gate
	assert "marker_author_login=${terminal_marker_author_login}${terminal_no_skip_reason}\"" in gate


def test_parser_final_ci_re_arm_stops_after_a_later_pipeline_failure_comment() -> None:
	final = _final_ci("2026-09-12T16:30:00Z")
	later_failure = {"id": 11, "author_login": MARKER_AUTHOR_LOGIN, "author_type": "User", "created_at": "2026-09-12T17:00:00Z",
		"body": "**AI review/autofix failed**\n<!-- review-autofix-failure:v1 head=x -->"}
	decision = _run_parser(_terminal_comments(), HEAD, [final, later_failure])
	assert decision["terminal"] == "true" and decision["final_ci_failed"] == "false"
	# An older failure comment, or one from another author, does not stop it.
	for other in (dict(later_failure, created_at="2026-09-12T16:00:00Z"), dict(later_failure, author_login="mallory")):
		decision = _run_parser(_terminal_comments(), HEAD, [final, other])
		assert decision["terminal"] == "false" and decision["final_ci_failed"] == "true", other


# ---------------------------------------------------------------------------
# Stall-recovery retrigger re-arms one review (issue #11457)
# ---------------------------------------------------------------------------


def _stall_marker(created_at: str, *, author: str = MARKER_AUTHOR_LOGIN, author_type: str = "User", head: str = HEAD, pr: str = "4077", comment_id: int = 21) -> dict[str, object]:
	return {"id": comment_id, "author_login": author, "author_type": author_type, "created_at": created_at,
		"body": f"Stall recovery re-armed one review for this head (issue #4000).\n<!-- ai:stall-retrigger-review:v1 pr={pr} head={head} -->"}


def test_parser_stall_retrigger_marker_after_terminal_marker_rearms() -> None:
	for created_at in (TERMINAL_TIME, "2026-09-12T16:30:00Z"):
		decision = _run_parser(_terminal_comments(), HEAD, [_stall_marker(created_at)])
		assert decision["terminal"] == "false", created_at
		assert decision["stall_retrigger"] == "true", created_at
		assert decision["final_ci_failed"] == "false", created_at
	# Author match is case-insensitive, like the partial-marker trust check.
	decision = _run_parser(_terminal_comments(), HEAD, [_stall_marker("2026-09-12T16:30:00Z", author=MARKER_AUTHOR_LOGIN.upper())])
	assert decision["terminal"] == "false" and decision["stall_retrigger"] == "true"


def test_parser_stall_retrigger_marker_that_cannot_rearm() -> None:
	assert _run_parser(_terminal_comments(), HEAD)["stall_retrigger"] == "false"
	assert _run_parser(_terminal_comments(), HEAD, [])["terminal"] == "true"
	for comment in (
		_stall_marker("2026-09-12T15:00:00Z"),
		_stall_marker("2026-09-12T16:30:00Z", author="mallory"),
		# Only the pipeline login is trusted for the stall marker (plan D1).
		_stall_marker("2026-09-12T16:30:00Z", author="github-actions[bot]", author_type="Bot"),
		_stall_marker("2026-09-12T16:30:00Z", author=BOT_LOGIN),
		_stall_marker("2026-09-12T16:30:00Z", head=OTHER_HEAD),
		_stall_marker("2026-09-12T16:30:00Z", pr="1"),
		dict(_stall_marker("2026-09-12T16:30:00Z"), body=_stall_marker("x")["body"] + "\ntrailing footer"),
	):
		decision = _run_parser(_terminal_comments(), HEAD, [comment])
		assert decision["terminal"] == "true" and decision["stall_retrigger"] == "false", comment


def test_parser_stall_retrigger_stops_after_pipeline_review_output() -> None:
	marker = _stall_marker("2026-09-12T16:30:00Z")
	for later in (
		{"id": 31, "author_login": MARKER_AUTHOR_LOGIN, "author_type": "User", "created_at": "2026-09-12T17:00:00Z",
			"body": "**AI review/autofix failed**\n<!-- review-autofix-failure:v1 head=x -->"},
		{"id": 32, "author_login": MARKER_AUTHOR_LOGIN, "author_type": "User", "created_at": "2026-09-12T17:00:00Z",
			"body": "Editor no-op suspicious for this head"},
	):
		decision = _run_parser(_terminal_comments(), HEAD, [marker, later])
		assert decision["terminal"] == "true" and decision["stall_retrigger"] == "false", later
		# The same comment before the marker, or from another author, does not stop it.
		for other in (dict(later, created_at="2026-09-12T16:00:00Z"), dict(later, author_login="mallory")):
			decision = _run_parser(_terminal_comments(), HEAD, [marker, other])
			assert decision["terminal"] == "false" and decision["stall_retrigger"] == "true", other

	# A newer terminal partial marker from the re-armed review skips again.
	newer_terminal = _terminal_comments() + [
		{"id": 40, "created_at": "2026-09-12T17:30:00Z", "body": _marker(HEAD, resume_state="no_progress", resume_round=3, should_continue=False)},
	]
	decision = _run_parser(newer_terminal, HEAD, [marker])
	assert decision["terminal"] == "true" and decision["stall_retrigger"] == "false"


def test_parser_stall_marker_does_not_disturb_final_ci_rearm() -> None:
	# The stall marker from the pipeline login is not review output for the
	# final-CI re-arm, and final_ci_failed wins when both apply.
	decision = _run_parser(_terminal_comments(), HEAD, [_final_ci("2026-09-12T16:00:00Z"), _stall_marker("2026-09-12T16:30:00Z")])
	assert decision["terminal"] == "false"
	assert decision["final_ci_failed"] == "true"
	assert decision["stall_retrigger"] == "false"


def test_gate_wires_the_stall_retrigger_marker() -> None:
	gate = _gate_block()
	assert gate.count('contains("<!-- ai:stall-retrigger-review:v1 ")') == 2
	assert 'or ($b | contains("<!-- ai:stall-retrigger-review:v1 ")) or ($b | contains("review-autofix-failure"))' in gate
	assert 'select(((.body // "") | contains("<!-- ai:stall-retrigger-review:v1 ")) or ((.body // "") | contains("<!-- ai:final-ci-failed:v1 ")) or' in gate
	assert '''terminal_stall_retrigger="$(printf '%s\\n' "${terminal_decision}" | awk -F= '$1 == "stall_retrigger" { print $2 }' | tail -n 1)"''' in gate
	assert 'terminal_no_skip_reason=" reason=stall_retrigger"' in gate
	final_ci_reason = gate.index('terminal_no_skip_reason=" reason=final_ci_failed"')
	stall_reason = gate.index('terminal_no_skip_reason=" reason=stall_retrigger"')
	assert final_ci_reason < stall_reason
	assert 'elif [ "${terminal_stall_retrigger}" = "true" ]; then' in gate


# ---------------------------------------------------------------------------
# Null mergeable re-read before the same-head checks (issue #12223)
# ---------------------------------------------------------------------------


def test_gate_mergeable_retry_runs_before_the_same_head_checks() -> None:
	gate = _gate_block()
	first_read = gate.index('_pr_gate="$(gh_api_retry "repos/${REPOSITORY}/pulls/${PR_NUMBER}"')
	retarget = gate.index('pr_base_retargeted="true"')
	retry = gate.index("# ----- Null mergeable re-read (issue #12223) -----")
	terminal = gate.index("# ----- Terminal same-head skip (workflow_dispatch only) -----")
	clean = gate.index("# ----- Clean same-head skip (issue #8952) -----")
	assert first_read < retarget < retry < terminal < clean
	block = gate[retry:terminal]
	assert "AUTOFIX_GATE_MERGEABLE_RETRY pr=${PR_NUMBER} head_sha=${pr_head_sha_gate} reads=" in block
	# A known false or a dirty state is never retried; a retarget is not either.
	assert '&& [ -z "${pr_mergeable:-}" ] && [ "${pr_mergeable_state:-}" != "dirty" ]' in block
	assert '&& [ "${pr_base_retargeted:-}" != "true" ]' in block
	assert block.count("sleep 5") == 1 and 'while [ "${gate_mergeable_retry_reads}" -lt 2 ]; do' in block
	# The re-read never fails the gate, unlike the first PR read.
	assert "exit 1" not in block
	# The existing mergeable_not_true answers stay.
	assert "reason=mergeable_not_true" in gate


# ---------------------------------------------------------------------------
# Issue #12765: a security-hold sweep dispatch re-arms one review
# ---------------------------------------------------------------------------


def _security_hold_dispatch(created_at: str, *, author: str = MARKER_AUTHOR_LOGIN, author_type: str = "User", head: str = HEAD, comment_id: int = 51) -> dict[str, object]:
	return {"id": comment_id, "author_login": author, "author_type": author_type, "created_at": created_at,
		"body": f"Scheduled a full review of this head.\n\n<!-- ai:security-hold-dispatch:v1 head={head} followup=900 tracker=0 attempt=1 -->"}


def _run_parser_security_hold(comments: list[dict[str, object]], security_hold_comments: list[dict[str, object]]) -> dict[str, str]:
	old = os.environ.get("SECURITY_HOLD_DISPATCH_COMMENTS_JSON")
	os.environ["SECURITY_HOLD_DISPATCH_COMMENTS_JSON"] = json.dumps(security_hold_comments)
	try:
		return _run_parser(comments, HEAD)
	finally:
		if old is None:
			os.environ.pop("SECURITY_HOLD_DISPATCH_COMMENTS_JSON", None)
		else:
			os.environ["SECURITY_HOLD_DISPATCH_COMMENTS_JSON"] = old


def test_parser_security_hold_dispatch_after_terminal_marker_rearms() -> None:
	for created_at in (TERMINAL_TIME, "2026-09-12T16:30:00Z"):
		for author, author_type in ((MARKER_AUTHOR_LOGIN, "User"), ("github-actions[bot]", "Bot")):
			decision = _run_parser_security_hold(_terminal_comments(), [_security_hold_dispatch(created_at, author=author, author_type=author_type)])
			assert decision["terminal"] == "false" and decision["security_hold_resume"] == "true", (created_at, author)
			assert decision["stall_retrigger"] == "false" and decision["final_ci_failed"] == "false"


def test_parser_security_hold_dispatch_that_cannot_rearm() -> None:
	assert _run_parser(_terminal_comments(), HEAD)["security_hold_resume"] == "false"
	for comment in (
		_security_hold_dispatch("2026-09-12T15:00:00Z"),
		_security_hold_dispatch("2026-09-12T16:30:00Z", author="mallory"),
		_security_hold_dispatch("2026-09-12T16:30:00Z", author="github-actions[bot]", author_type="User"),
		_security_hold_dispatch("2026-09-12T16:30:00Z", head=OTHER_HEAD),
		dict(_security_hold_dispatch("2026-09-12T16:30:00Z"), body=_security_hold_dispatch("x")["body"] + "\ntrailing footer"),
	):
		decision = _run_parser_security_hold(_terminal_comments(), [comment])
		assert decision["terminal"] == "true" and decision["security_hold_resume"] == "false", comment
	# The re-armed review's output (an editor summary from the pipeline login) stops it.
	summary = {"id": 60, "author_login": MARKER_AUTHOR_LOGIN, "author_type": "User", "created_at": "2026-09-12T17:00:00Z",
		"body": "AI autofix editor summary\n\nChange status:\n- not-edited\n"}
	decision = _run_parser_security_hold(_terminal_comments(), [_security_hold_dispatch("2026-09-12T16:30:00Z"), summary])
	assert decision["terminal"] == "true" and decision["security_hold_resume"] == "false"


def test_gate_wires_the_security_hold_dispatch_marker() -> None:
	gate = _gate_block()
	assert 'or ($b | contains("<!-- ai:security-hold-dispatch:v1 ")) or ($b | contains("<!-- review-autofix-clean:v1 "))' in gate
	assert 'SECURITY_HOLD_DISPATCH_COMMENTS_JSON="${terminal_security_hold_comments_json}"' in gate
	assert 'terminal_no_skip_reason=" reason=security_hold_resume"' in gate
	assert '"${terminal_stall_retrigger}" "${terminal_security_hold_resume}")"' in gate
	assert gate.index('terminal_no_skip_reason=" reason=stall_retrigger"') < gate.index('terminal_no_skip_reason=" reason=security_hold_resume"')
	restore = (REPO_ROOT / "scripts" / "review_autofix_step_restore_partial_resume.sh").read_text(encoding="utf-8")
	assert '"stall_retrigger", "security_hold_resume")' in restore


def test_partial_finalize_rearm_allowlist_matches_restore_step() -> None:
	# Issue #12765: a security_hold_resume re-armed round must keep its
	# rearm_reason in the partial marker (same-head prune, no second re-arm).
	import ast
	import re as _re
	restore = (REPO_ROOT / "scripts" / "review_autofix_step_restore_partial_resume.sh").read_text(encoding="utf-8")
	finalize = (REPO_ROOT / "scripts" / "review_autofix_step_partial_finalize.sh").read_text(encoding="utf-8")
	allowed = ast.literal_eval(_re.search(r"ALLOWED_REARM_REASONS = (\([^)]*\))", restore).group(1))
	body = finalize[finalize.index("def rearm_reason(name: str) -> str:"):]
	body = body[: body.index("\n\n\n")]
	finalize_allowed = ast.literal_eval(_re.search(r"raw in (\([^)]*\))", body).group(1))
	assert set(finalize_allowed) == set(allowed)
	assert "security_hold_resume" in finalize_allowed


# ---------------------------------------------------------------------------
# Issue #12765: a security-hold resume review is never narrowed to a delta
# ---------------------------------------------------------------------------

def _security_hold_full_review_block() -> str:
	gate = (REPO_ROOT / "scripts" / "review_autofix_step_evaluate_gate.sh").read_text(encoding="utf-8")
	start = gate.index("# ----- Security-hold resume review runs in full (issue #12765) -----")
	end = gate.index('echo "should_run=${SHOULD_RUN}" >> "${GITHUB_OUTPUT}"', start)
	return gate[start:end]


def _run_security_hold_full_review(tmp_path: Path, comments: list[dict[str, object]], **env_overrides: str) -> subprocess.CompletedProcess[str]:
	comments_file = tmp_path / "gate_comments.json"
	comments_file.write_text(json.dumps(comments), encoding="utf-8")
	fetch_log = tmp_path / "helper_calls.log"
	preamble = (
		"set -euo pipefail\n"
		'gate_marker_fetch_state="pending"\ngate_marker_author_login=""\n'
		f'gate_marker_comments_file="{comments_file}"\n'
		"gate_fetch_marker_comments()\n{\n"
		'  gate_marker_fetch_state="ok"\n'
		f'  gate_marker_author_login="{MARKER_AUTHOR_LOGIN}"\n'
		"}\n"
	)
	# Stub the head-gate helper: it would verify a repair / resolve head.
	helper_dir = tmp_path / ".codex-head-gate-src" / "scripts"
	helper_dir.mkdir(parents=True, exist_ok=True)
	(helper_dir / "review_head_gate.sh").write_text(
		f'echo "$1" >> "{fetch_log}"\n'
		f'[ "$1" = final-ci-repair ] && echo "final_ci_repair_from={OTHER_HEAD}"\n'
		f'[ "$1" = merge-resolve ] && echo "merge_resolve_from={OTHER_HEAD}"\n'
		"exit 0\n",
		encoding="utf-8",
	)
	env = {
		**os.environ, "SHOULD_RUN": "true", "FINAL_CI_REPAIR": "false", "HEAD_GATE_HELPER_VERIFIED": "true",
		"PR_NUMBER": "42", "REPOSITORY": "o/r", "pr_head_sha_gate": HEAD, "pr_base_ref_gate": "main",
		"TERMINAL_REARM_REASON": "",
	}
	env.update(env_overrides)
	script = preamble + _security_hold_full_review_block() + 'echo "DIFF_BASE=${REVIEW_DIFF_BASE_SHA} REMERGE=${REVIEW_REMERGE_HEAD}"\n'
	return subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, check=True)


def _repair_marker() -> dict[str, object]:
	return {"id": 70, "author_login": MARKER_AUTHOR_LOGIN, "author_type": "User", "created_at": "2026-09-12T14:00:00Z",
		"body": f"x\n\n<!-- ai:final-ci-repair:v1 pr=42 from={OTHER_HEAD} repair={HEAD} attempt=1 -->"}


def test_security_hold_resume_review_skips_the_delta_and_remerge_diff(tmp_path: Path) -> None:
	# Without a dispatch marker a verified repair head keeps its delta review.
	plain = _run_security_hold_full_review(tmp_path, [_repair_marker()])
	assert f"DIFF_BASE={OTHER_HEAD} REMERGE=" in plain.stdout
	assert "op=gate_full_review" not in plain.stdout
	for author, author_type in ((MARKER_AUTHOR_LOGIN, "User"), ("github-actions[bot]", "Bot")):
		resumed = _run_security_hold_full_review(tmp_path, [_repair_marker(), _security_hold_dispatch("2026-09-12T16:30:00Z", author=author, author_type=author_type)])
		assert "DIFF_BASE= REMERGE=" in resumed.stdout, author
		assert f"UNREACHABLE_SECURITY_HOLD op=gate_full_review pr=42 head={HEAD} reason=security_hold_resume" in resumed.stdout
	# The terminal re-arm reason alone is enough.
	rearmed = _run_security_hold_full_review(tmp_path, [_repair_marker()], TERMINAL_REARM_REASON="security_hold_resume")
	assert "DIFF_BASE= REMERGE=" in rearmed.stdout


def test_security_hold_resume_that_does_not_force_a_full_review(tmp_path: Path) -> None:
	summary = {"id": 60, "author_login": MARKER_AUTHOR_LOGIN, "author_type": "User", "created_at": "2026-09-12T17:00:00Z",
		"body": "AI autofix editor summary\n\nChange status:\n- not-edited\n"}
	for comments in (
		# The resume review already ran (its editor summary follows the marker).
		[_repair_marker(), _security_hold_dispatch("2026-09-12T16:30:00Z"), summary],
		# Untrusted author, another head.
		[_repair_marker(), _security_hold_dispatch("2026-09-12T16:30:00Z", author="mallory")],
		[_repair_marker(), _security_hold_dispatch("2026-09-12T16:30:00Z", head=OTHER_HEAD)],
	):
		res = _run_security_hold_full_review(tmp_path, comments)
		assert f"DIFF_BASE={OTHER_HEAD} REMERGE=" in res.stdout, comments
