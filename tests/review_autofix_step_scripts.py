#!/usr/bin/env python3
"""Inline the step bodies that review_autofix.yml sources from scripts/.

GitHub refuses to start runs for a workflow file over 512,000 bytes: the
push that crosses the limit gets a zero-job "workflow file issue" run named
after the file path. To keep ``.github/workflows/review_autofix.yml`` under
that limit, the largest ``run:`` bodies live in
``scripts/review_autofix_step_*.sh``. Each of those steps keeps its
``name:``, ``if:``, ``env:`` and ``continue-on-error:`` in the workflow and
its ``run:`` block is a short wrapper that resolves the script (staged
support bundle, then the verified ``.codex-workflow-src/scripts``) and
``source``s it in the step shell.

Contract tests that grep or execute those step bodies read the workflow
through :func:`expanded_review_autofix_text`, which swaps each wrapper back
for the script body at the original indentation. The result is the workflow
as it read before the move, so the tests keep checking the exact code that
runs.

Steps in the ``gate`` job run before support staging, so their wrapper
cannot use ``SUPPORT_SCRIPTS_DIR`` or ``.codex-workflow-src``. Those scripts
are listed in :data:`REVIEW_AUTOFIX_GATE_JOB_STEP_SCRIPTS`; their wrapper
resolves only the SHA-verified ``.codex-head-gate-src`` sparse checkout and
requires ``HEAD_GATE_HELPER_VERIFIED=true``.

Steps in the ``deterministic-skip-merge`` job also run without support
staging. Their scripts are listed in
:data:`REVIEW_AUTOFIX_SKIP_MERGE_JOB_STEP_SCRIPTS`; their wrapper resolves only
the ``.codex-freshness-src`` sparse checkout and requires its HEAD to equal
``REVIEW_SUPPORT_SHA`` (#8333).

Steps in the ``post-merge-validate-dispatch`` and ``fingerprint-cap-block``
jobs have no support bundle either, but those jobs check out and verify their
own ``.codex-workflow-src``. Their scripts are listed in
:data:`REVIEW_AUTOFIX_SUPPORT_CHECKOUT_JOB_STEP_SCRIPTS`; their wrapper
resolves only that checkout and requires its HEAD to equal
``WORKFLOW_SUPPORT_REF`` (#10166).

``.github/workflows/test-and-mark-stable.yml`` uses the same approach for its
largest ``e2e-smoke-test`` step bodies (#7991; Phase 3c joined them in #10344,
Phase 3b and 6 in #10410): ``scripts/stable_e2e_step_*.sh`` are read from a ``github.sha``-pinned sparse checkout, copied to
``RUNNER_TEMP`` and ``source``d once ``STABLE_E2E_STEP_SCRIPTS_VERIFIED=true``.
:func:`expanded_test_and_mark_stable_text` inlines them again for tests.

``.github/workflows/implement.yml`` moves the "Preflight destructive-commit
guard" and "Attempt post-Codex syntax repair" step bodies into
``scripts/implement_step_*.sh`` (#9678). Both steps run after the isolated
editor's writes are copied back into the workspace, so their wrapper sources
the script only from the trusted pre-editor copy in
``IMPLEMENT_STAGED_SUPPORT_RUN_DIR`` and fails closed when it is missing; it
never falls back to ``scripts/`` or ``.codex-workflow-src``. The steps are
listed in :data:`IMPLEMENT_STEP_SCRIPTS` and
:func:`expanded_implement_text` inlines them again for tests. The editor step
"Run Codex implementation" uses the same wrapper (#10409); it sources its body
from the trusted copy before the editor writes anything.
"""

from __future__ import annotations

import re
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
REVIEW_AUTOFIX_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"
REVIEW_AUTOFIX_STEP_SCRIPTS_DIR = REPO_ROOT / "scripts"
TEST_AND_MARK_STABLE_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "test-and-mark-stable.yml"
IMPLEMENT_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "implement.yml"

# Step name -> script under scripts/, and whether a missing script fails the
# step ("error") or skips it ("warning"). The always() steps fail open
# because they also run after support staging itself failed.
REVIEW_AUTOFIX_STEP_SCRIPTS: dict[str, tuple[str, str]] = {
	"Pre-review deterministic merge-topology gate": ("review_autofix_step_merge_topology_gate.sh", "error"),
	"Detect editor-claimed-but-uncommitted changes": ("review_autofix_step_editor_uncommitted_changes.sh", "error"),
	"Detect merge conflicts": ("review_autofix_step_detect_merge_conflicts.sh", "error"),
	"Post partial finalize comment and persist runtime marker": ("review_autofix_step_partial_finalize.sh", "warning"),
	"Append review pipeline iteration summary": ("review_autofix_step_iteration_summary.sh", "warning"),
	"Re-trigger review via workflow_dispatch": ("review_autofix_step_post_commit_retrigger.sh", "error"),
	"Re-dispatch review on editor-changes-lost": ("review_autofix_step_changes_lost_redispatch.sh", "error"),
	"Count autofix iterations": ("review_autofix_step_count_iterations.sh", "error"),
	"Assemble failure evidence": ("review_autofix_step_assemble_failure_evidence.sh", "warning"),
	"Record model-provider outage": ("review_autofix_step_provider_outage_record.sh", "warning"),
	"Mark linked issues review-blocked (workflow failure)": ("review_autofix_step_mark_review_blocked_workflow_failure.sh", "error"),
	"Mark linked issues review-blocked (autofix exhaustion)": ("review_autofix_step_mark_review_blocked_exhaustion.sh", "error"),
	"Post review-blocked comment on PR (workflow failure)": ("review_autofix_step_failure_comment.sh", "error"),
	"Record Claude pool capacity": ("review_autofix_step_claude_pool_capacity.sh", "warning"),
	"Defer review on Claude capacity": ("review_autofix_step_claude_capacity_wait.sh", "error"),
	"Record Claude capacity wait": ("review_autofix_step_claude_capacity_wait.sh", "warning"),
	"Apply fixes with editor model": ("review_autofix_step_apply_fixes_editor.sh", "error"),
	"Restore same-head partial resume state": ("review_autofix_step_restore_partial_resume.sh", "error"),
	"Generate diff context": ("review_autofix_step_generate_diff_context.sh", "error"),
	"Preflight: Verify required files before reviewer invocation": ("review_autofix_step_preflight_required_files.sh", "error"),
	"Decide partial-finalize validation/push safety": ("review_autofix_step_partial_finalize_safety.sh", "error"),
	"Validate editor no-op disposition": ("review_autofix_step_editor_noop_disposition.sh", "error"),
	"Telegram editor-noop-suspicious warning": ("review_autofix_step_editor_noop_suspicious_warning.sh", "error"),
	"Stage codex logs for upload (failure or empty-editor)": ("review_autofix_step_stage_codex_logs.sh", "warning"),
	"Initialize runtime workspace": ("review_autofix_step_init_runtime_workspace.sh", "error"),
	"Post review-blocked comment on PR (autofix exhaustion)": ("review_autofix_step_post_review_blocked_comment.sh", "error"),
	"Post editor summary comment": ("review_autofix_step_post_editor_summary.sh", "error"),
	"Mark linked issues ready to merge": ("review_autofix_step_mark_ready_to_merge.sh", "error"),
	"Pre-merge .claude live-copy check": ("review_autofix_step_claude_live_premerge_check.sh", "error"),
	"Detect smoke test and tune LLM settings": ("review_autofix_step_detect_smoke_test.sh", "error"),
	"Evaluate review gate": ("review_autofix_step_evaluate_gate.sh", "error"),
	"Pre-push affected-test gate": ("review_autofix_step_prepush_test_gate.sh", "error"),
	"Integration post-sync test repair": ("review_autofix_step_prepush_test_gate.sh", "error"),
	"Single-issue security pass (deterministic skip)": ("review_autofix_step_deterministic_skip_security_pass.sh", "error"),
	"Checkout PR head branch": ("review_autofix_step_checkout_pr_head_branch.sh", "error"),
	"Telegram review-blocked judge decision": ("review_autofix_step_telegram_rb_judge_decision.sh", "error"),
	"Push all pending commits": ("review_autofix_step_push_pending_commits.sh", "error"),
	"Pre-assemble static context (cacheable across runs)": ("review_autofix_step_static_context.sh", "error"),
	"Resolve AI engine": ("review_autofix_step_resolve_ai_engine.sh", "error"),
	"Dispatch standalone validate for orchestrator short-circuit issues": ("review_autofix_step_post_merge_validate_dispatch.sh", "error"),
	"Apply identical-failure cap outcome": ("review_autofix_step_fingerprint_cap_block.sh", "error"),
	# #11460: moved to keep the workflow 50,000+ bytes under the 430,000-byte ceiling.
	"Mark PR review-skipped, mark linked issues ready-to-merge, enable auto-merge": ("review_autofix_step_deterministic_skip_merge.sh", "error"),
	# #12447: moved to keep the workflow 50,000+ bytes under the 430,000-byte ceiling.
	"Telegram editor-changes-lost warning": ("review_autofix_step_editor_changes_lost_warning.sh", "error"),
	"Run Codex resolver, validate, stage, commit": ("review_autofix_step_conflict_resolver_commit.sh", "error"),
	"Post AI Materiality Advisory comment": ("review_autofix_step_materiality_advisory.sh", "warning"),
	"Review-blocked judge decision": ("review_autofix_step_rb_judge_decision.sh", "error"),
	"Show review sandbox prepare-failure evidence (failure only)": ("review_autofix_step_sandbox_prepare_evidence.sh", "error"),
	"Record reviewer consensus candidate in memory (fail-open)": ("review_autofix_step_record_reviewer_consensus.sh", "error"),
	"Detect review-blocked break-glass override": ("review_autofix_step_detect_break_glass.sh", "error"),
	"Retrieve reviewer memory context (fail-open)": ("review_autofix_step_reviewer_memory_context.sh", "error"),
	"Cache linked issues references": ("review_autofix_step_cache_linked_issues.sh", "warning"),
	"Mark outage-caused review-blocked labels (autofix exhaustion)": ("review_autofix_step_mark_outage_review_blocked.sh", "error"),
	"Collect local slop-scan findings": ("review_autofix_step_slop_scan_findings.sh", "error"),
	"Stage review-issue ledger for cache save": ("review_autofix_step_stage_ledger_cache_save.sh", "warning"),
	"Stage review-issue ledger for partial finalize cache save": ("review_autofix_step_stage_ledger_partial_cache_save.sh", "warning"),
}

# Gate-job step scripts -> the verified checkout directory their wrapper reads.
# The gate job runs before support staging, so these are loaded only from the
# SHA-pinned head-gate sparse checkout, never from SUPPORT_SCRIPTS_DIR,
# .codex-workflow-src or a PR-head copy.
REVIEW_AUTOFIX_GATE_JOB_STEP_SCRIPTS: dict[str, str] = {
	"review_autofix_step_evaluate_gate.sh": ".codex-head-gate-src",
}
# Not a moved step body, so in neither registry: the gate step "Report
# fingerprint-cap skip as neutral check" (#10754) sources
# review_autofix_step_fingerprint_cap_check_run.sh from the same verified
# .codex-head-gate-src checkout but fails open (warning, exit 0) when it is
# missing, so it is not a REQUIRED_BOOTSTRAP_SCRIPTS entry and the head-gate
# verify step does not require it. tests/test_review_fingerprint_cap_check_run.py
# pins that step.

# deterministic-skip-merge step scripts -> the verified checkout directory
# their wrapper reads (#8333). That job runs no support staging, so these are
# loaded only from the SHA-pinned .codex-freshness-src sparse checkout, never
# from SUPPORT_SCRIPTS_DIR or the PR-head checkout.
REVIEW_AUTOFIX_SKIP_MERGE_JOB_STEP_SCRIPTS: dict[str, str] = {
	"review_autofix_step_deterministic_skip_security_pass.sh": ".codex-freshness-src",
	"review_autofix_step_deterministic_skip_merge.sh": ".codex-freshness-src",
}

# Step scripts of jobs that run without the staged support bundle but check
# out and verify their own .codex-workflow-src at review_support_sha
# ("Verify workflow support source" exports WORKFLOW_SUPPORT_REF) -> job id
# (#10166). The wrapper reads only that checkout, re-checks its HEAD against
# WORKFLOW_SUPPORT_REF and fails closed; it has no SUPPORT_SCRIPTS_DIR path.
REVIEW_AUTOFIX_SUPPORT_CHECKOUT_JOB_STEP_SCRIPTS: dict[str, str] = {
	"review_autofix_step_post_merge_validate_dispatch.sh": "post-merge-validate-dispatch",
	"review_autofix_step_fingerprint_cap_block.sh": "fingerprint-cap-block",
}

# test-and-mark-stable.yml step name -> script under scripts/. A missing or
# unverified script always fails the step.
TEST_AND_MARK_STABLE_STEP_SCRIPTS: dict[str, str] = {
	"Phase 2: Wait for plan to complete": "stable_e2e_step_wait_plan.sh",
	"Phase 4: Wait for review & autofix to complete": "stable_e2e_step_wait_review.sh",
	"Phase 4b: Verify editor restored canary (pytest + retry)": "stable_e2e_step_verify_bait_removed.sh",
	"Deep verify: inspect all workflow run steps": "stable_e2e_step_deep_verify.sh",
	"Phase 7: Close PR and verify cancel_on_pr_close fires": "stable_e2e_step_verify_cancel_on_close.sh",
	# #10410: moved to keep the workflow 50,000+ bytes under the 430,000-byte ceiling.
	"Phase 3b: Wait for PR creation (implement phase)": "stable_e2e_step_wait_implement.sh",
	# Issue #10344: moved to keep the workflow under the 430,000-byte headroom check.
	"Phase 3c: Inject editor bait commit on PR branch": "stable_e2e_step_inject_bait.sh",
	# #10410: moved with Phase 3b.
	"Phase 6: Simulate review-blocked and verify poller handles it": "stable_e2e_step_review_blocked_sim.sh",
	# #11167: moved to keep the workflow 50,000+ bytes under the 430,000-byte
	# ceiling. "Validate prerequisites" names several jobs' steps; this
	# registry covers only the e2e-smoke-test job's one.
	"Validate prerequisites": "stable_e2e_step_validate_prerequisites.sh",
	"Phase 0a: Hot orchestrate-poll regression guard": "stable_e2e_step_hot_poller_guard.sh",
	"Create E2E test issue": "stable_e2e_step_create_issue.sh",
	"Phase 1: Wait for clarify to complete": "stable_e2e_step_wait_clarify.sh",
	"Phase 5: Orchestrator script integration test": "stable_e2e_step_orchestrator_scripts.sh",
	# #11167: the merges from main grew the workflow again, so Phase 4d moved too.
	"Phase 4d: Review-timeout run inventory": "stable_e2e_step_review_timeout_inventory.sh",
}

# test-and-mark-stable.yml step scripts of jobs other than e2e-smoke-test:
# step name -> (job id, script under scripts/) (#11600). Each such job has its
# own "Checkout release-gate step scripts" / "Verify release-gate step scripts"
# pair pinned to github.sha that lists only that job's scripts; the wrapper is
# the same fail-closed STABLE_E2E_STEP_SCRIPT one, so
# expanded_test_and_mark_stable_text() inlines these bodies too.
TEST_AND_MARK_STABLE_JOB_STEP_SCRIPTS: dict[str, tuple[str, str]] = {
	"Wait for clarify to flag for clarification": ("clarify-rejects-unsolvable-test", "stable_e2e_step_clarify_rejects_wait.sh"),
}

# implement.yml step name -> script under scripts/ (#9678; the editor step
# "Run Codex implementation" since #10409). The wrapper reads only the trusted
# IMPLEMENT_STAGED_SUPPORT_RUN_DIR copy; a missing or symlinked script always
# fails the step.
IMPLEMENT_STEP_SCRIPTS: dict[str, str] = {
	"Preflight destructive-commit guard": "implement_step_preflight_destructive_guard.sh",
	"Attempt post-Codex syntax repair": "implement_step_post_codex_syntax_repair.sh",
	"Run Codex implementation": "implement_step_run_codex_implementation.sh",
}

_WRAPPER_START_RE = re.compile(
	r'^(?P<indent> *)REVIEW_AUTOFIX_STEP_SCRIPT="(?:\$\{SUPPORT_SCRIPTS_DIR:-\}|\$\{GITHUB_WORKSPACE\}/\.codex-head-gate-src/scripts|\$\{GITHUB_WORKSPACE\}/\.codex-freshness-src/scripts|\$\{GITHUB_WORKSPACE\}/\.codex-workflow-src/scripts)/(?P<script>review_autofix_step_[a-z0-9_]+\.sh)"$'
)
_WRAPPER_END = 'source "${REVIEW_AUTOFIX_STEP_SCRIPT}"'
_STABLE_E2E_WRAPPER_START_RE = re.compile(
	r'^(?P<indent> *)STABLE_E2E_STEP_SCRIPT="\$\{RUNNER_TEMP\}/stable-e2e-step-scripts/(?P<script>stable_e2e_step_[a-z0-9_]+\.sh)"$'
)
_STABLE_E2E_WRAPPER_END = 'source "${STABLE_E2E_STEP_SCRIPT}"'
_IMPLEMENT_WRAPPER_START_RE = re.compile(
	r'^(?P<indent> *)IMPLEMENT_STEP_SCRIPT="\$\{IMPLEMENT_STAGED_SUPPORT_RUN_DIR:-\}/(?P<script>implement_step_[a-z0-9_]+\.sh)"$'
)
_IMPLEMENT_WRAPPER_END = 'source "${IMPLEMENT_STEP_SCRIPT}"'


def _step_script_body(path: Path) -> str:
	"""Return a step script file without its leading comment header."""
	lines = path.read_text(encoding="utf-8").split("\n")
	idx = 0
	while idx < len(lines) and lines[idx].startswith("#"):
		idx += 1
	body = "\n".join(lines[idx:])
	return body[:-1] if body.endswith("\n") else body


def review_autofix_step_script_body(script_name: str) -> str:
	"""Return a step script without its leading comment header.

	The header is the shebang plus the comment block before the first
	non-comment line; everything after it is the step body verbatim.
	"""
	return _step_script_body(REVIEW_AUTOFIX_STEP_SCRIPTS_DIR / script_name)


def _expand_step_scripts(workflow_text: str, start_re: re.Pattern[str], end_line: str) -> str:
	lines = workflow_text.split("\n")
	out: list[str] = []
	idx = 0
	while idx < len(lines):
		match = start_re.match(lines[idx])
		if not match:
			out.append(lines[idx])
			idx += 1
			continue
		indent = match.group("indent")
		end = idx
		while end < len(lines) and lines[end] != indent + end_line:
			end += 1
		if end >= len(lines):
			raise AssertionError(f"Unterminated step-script wrapper for {match.group('script')}")
		body = _step_script_body(REVIEW_AUTOFIX_STEP_SCRIPTS_DIR / match.group("script"))
		for body_line in body.split("\n"):
			out.append(indent + body_line if body_line else "")
		idx = end + 1
	return "\n".join(out)


def expand_review_autofix_step_scripts(workflow_text: str) -> str:
	"""Replace every step-script wrapper in *workflow_text* with its body."""
	return _expand_step_scripts(workflow_text, _WRAPPER_START_RE, _WRAPPER_END)


def expanded_review_autofix_text() -> str:
	"""review_autofix.yml with each moved step body inlined again."""
	return expand_review_autofix_step_scripts(REVIEW_AUTOFIX_WORKFLOW_PATH.read_text(encoding="utf-8"))


def expand_test_and_mark_stable_step_scripts(workflow_text: str) -> str:
	"""Replace every stable_e2e_step wrapper in *workflow_text* with its body."""
	return _expand_step_scripts(workflow_text, _STABLE_E2E_WRAPPER_START_RE, _STABLE_E2E_WRAPPER_END)


def expanded_test_and_mark_stable_text() -> str:
	"""test-and-mark-stable.yml with each moved step body inlined again."""
	return expand_test_and_mark_stable_step_scripts(TEST_AND_MARK_STABLE_WORKFLOW_PATH.read_text(encoding="utf-8"))


def expand_implement_step_scripts(workflow_text: str) -> str:
	"""Replace every implement_step wrapper in *workflow_text* with its body."""
	return _expand_step_scripts(workflow_text, _IMPLEMENT_WRAPPER_START_RE, _IMPLEMENT_WRAPPER_END)


def expanded_implement_text() -> str:
	"""implement.yml with each moved step body inlined again."""
	return expand_implement_step_scripts(IMPLEMENT_WORKFLOW_PATH.read_text(encoding="utf-8"))


# --- #12414: ci.yml sourced step tails ---------------------------------------
# ci.yml stages no support bundle, so its moved bodies run from the job's own
# checkout. The seven sharding steps keep their module arrays inline (the
# wiring guard reads them) and end with `source scripts/ci_<slug>.sh`; the
# script holds the rest of the body after CI_STEP_SCRIPT_MARKER_12414.
# expanded_ci_text() splices each body back in, so the result equals ci.yml as
# it read before the move.
CI_WORKFLOW_PATH_12414 = REPO_ROOT / ".github" / "workflows" / "ci.yml"
CI_STEP_SCRIPT_MARKER_12414 = "# --- moved verbatim from ci.yml (#12414) ---"
# Anchored on both ends, so `bash -c 'source scripts/memory_helpers.sh && ...'`
# and the #11952 `bash scripts/ci_poll_shard_judge.sh` call do not match.
_CI_SOURCE_LINE_RE_12414 = re.compile(r"^(?P<indent> *)source scripts/(?P<script>ci_[a-z0-9_]+\.sh)$")


def ci_step_script_tail(script_name: str) -> str:
	"""Return the moved body of a ci.yml sourced step script (after the marker)."""
	text = (REVIEW_AUTOFIX_STEP_SCRIPTS_DIR / script_name).read_text(encoding="utf-8")
	marker_line = CI_STEP_SCRIPT_MARKER_12414 + "\n"
	if marker_line not in text:
		raise AssertionError(f"{script_name} has no {CI_STEP_SCRIPT_MARKER_12414!r} line")
	body = text.split(marker_line, 1)[1]
	return body[:-1] if body.endswith("\n") else body


def expand_ci_step_scripts(workflow_text: str) -> str:
	"""Replace every `source scripts/ci_*.sh` line in *workflow_text* with its body."""
	out: list[str] = []
	for line in workflow_text.split("\n"):
		match = _CI_SOURCE_LINE_RE_12414.match(line)
		if not match:
			out.append(line)
			continue
		indent = match.group("indent")
		for body_line in ci_step_script_tail(match.group("script")).split("\n"):
			out.append(indent + body_line if body_line else "")
	return "\n".join(out)


def expanded_ci_text() -> str:
	"""ci.yml with each sourced step tail inlined again (#12414)."""
	return expand_ci_step_scripts(CI_WORKFLOW_PATH_12414.read_text(encoding="utf-8"))
