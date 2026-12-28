#!/usr/bin/env python3
"""Behaviour of the Claude account-pool review-panel slot (run_pool_reviewer).

An anthropic/claude-* REVIEWER_MODELS entry runs on the Claude account pool in
a read-only prepare-ephemeral review sandbox: Opus first, one retry on
REVIEWER_POOL_FALLBACK_MODEL (Sonnet) when the Opus run does not succeed, and
status skipped_pool when the pool itself is unavailable. The harness extracts
the real functions from scripts/review_run_reviewers.sh and replaces the
sandbox helper with a fake that records its calls.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

# Moved review_autofix.yml step bodies live in scripts/review_autofix_step_*.sh
# (#10166); read the workflow with them inlined again.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from review_autofix_step_scripts import expanded_review_autofix_text  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parent.parent
REVIEWERS = REPO_ROOT / "scripts" / "review_run_reviewers.sh"
SANDBOX = REPO_ROOT / "scripts" / "review_untrusted_sandbox.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "review_autofix.yml"
SLOT = "anthropic/claude-opus-5.5"
SAFE = "anthropic_claude-opus-5_5"

FAKE_SANDBOX = textwrap.dedent("""\
	#!/usr/bin/env bash
	# Fake review_untrusted_sandbox.sh: records calls, behaves per FAKE_* env.
	set -u
	printf '%s\\n' "$*" >> "${FAKE_CALLS}"
	case "$1" in
		prepare-ephemeral)
			[ -z "${FAKE_PREPARE_STDERR:-}" ] || printf '%s\\n' "${FAKE_PREPARE_STDERR}" >&2
			[ "${FAKE_PREPARE_RC:-0}" -eq 0 ] || exit "${FAKE_PREPARE_RC}"
			root="$(mktemp -d)"; printf '%s\\n' "${root}"; exit 0 ;;
		cleanup) exit 0 ;;
		run)
			out="$3"; model="$4"
			case "${model}" in
				claude-opus-5-5) rc="${FAKE_PRIMARY_RC:-0}"; body="${FAKE_PRIMARY_OUT:-}"; reason="${FAKE_PRIMARY_REASON:-}" ;;
				*) rc="${FAKE_FALLBACK_RC:-0}"; body="${FAKE_FALLBACK_OUT:-}"; reason="${FAKE_FALLBACK_REASON:-}" ;;
			esac
			echo "CLAUDE_POOL run role=$8 account=TEST outcome=fake reason=fake exit_code=${rc}" >&2
			[ -z "${reason}" ] || echo "AI_ENGINE_FALLBACK role=$8 reason=${reason}" >&2
			[ -z "${body}" ] || printf '%s\\n' "${body}" > "${out}"
			exit "${rc}" ;;
	esac
	exit 2
	""")

FINDINGS = "File: src/app.py\nProblem: wrong operator\nSEVERITY: HIGH"


def _pool_functions() -> str:
	text = REVIEWERS.read_text(encoding="utf-8")
	block = text.split("# ── Claude account-pool review-panel slot (engine role PANEL_REVIEWER) ──\n", 1)[1].split("# ── Two-pass reviewer architecture", 1)[0]
	helpers = []
	for name in ("reviewer_output_has_explicit_none", "reviewer_output_has_findings", "reviewer_isolation_limit_line"):
		body = text.split(f"{name}() {{", 1)[1].split("\n}\n", 1)[0]
		helpers.append(f"{name}() {{{body}\n}}\n")
	return "".join(helpers) + block


def _run(tmp_path: Path, **env: str) -> dict[str, object]:
	support = tmp_path / "support"
	support.mkdir()
	(support / "review_untrusted_sandbox.sh").write_text(FAKE_SANDBOX, encoding="utf-8")
	reviews = tmp_path / "reviews"
	reviews.mkdir()
	prompt = tmp_path / "prompt.txt"
	prompt.write_text("review this\n", encoding="utf-8")
	calls = tmp_path / "calls.txt"
	health = tmp_path / "health.txt"
	script = _pool_functions() + textwrap.dedent("""\
		prepare_reviewer_prompt_for_model() { printf '%s\\n' "$2"; }
		reviewer_base_reasoning_effort() { printf '%s\\n' "${1:-xhigh}"; }
		reviewer_log_slot_state() { printf 'REVIEWER_SLOT_STATE: slot=%s fallback_model_used=%s\\n' "$2" "$7" | tee -a "$1"; }
		codex_run_budget_remaining_secs() { printf '%s\\n' "${FAKE_BUDGET:-5000}"; }
		reviewer_record_health_outcome() { printf '%s %s %s\\n' "$1" "$2" "$4" >> "${FAKE_HEALTH}"; }
		run_pool_reviewer "$SLOT" "$SAFE" review "$PROMPT" xhigh
		""")
	proc = subprocess.run(
		["bash", "-c", "set -euo pipefail\n" + script],
		env={
			**os.environ,
			"SUPPORT_SCRIPTS_DIR": str(support),
			"PREVIOUS_REVIEWS_DIR": str(reviews),
			"RUNNER_TEMP": str(tmp_path),
			"GITHUB_WORKSPACE": str(tmp_path),
			"WORKSPACE_PATH": "",
			"PR_NUMBER": "991234",
			"SLOT": SLOT,
			"SAFE": SAFE,
			"PROMPT": str(prompt),
			"FAKE_CALLS": str(calls),
			"FAKE_HEALTH": str(health),
			"AI_ENGINE_RESOLVED_PANEL_REVIEWER": "claude",
			**env,
		},
		capture_output=True,
		text=True,
		check=True,
	)
	call_lines = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
	return {
		"status": (reviews / f"status_review_{SAFE}.txt").read_text(encoding="utf-8").strip(),
		"output": (reviews / f"review_{SAFE}.txt").read_text(encoding="utf-8") if (reviews / f"review_{SAFE}.txt").exists() else "",
		"log": (reviews / f"review_{SAFE}.log").read_text(encoding="utf-8"),
		"runs": [line.split()[3] for line in call_lines if line.startswith("run ")],
		"run_lines": [line for line in call_lines if line.startswith("run ")],
		"prepares": [line for line in call_lines if line.startswith("prepare-ephemeral")],
		"cleanups": [line for line in call_lines if line.startswith("cleanup")],
		"health": health.read_text(encoding="utf-8").splitlines() if health.exists() else [],
		"stderr": proc.stderr,
	}


def test_opus_success_uses_one_read_only_pool_run(tmp_path: Path) -> None:
	result = _run(tmp_path, FAKE_PRIMARY_OUT=FINDINGS)
	assert result["status"] == "success"
	assert "Problem: wrong operator" in result["output"]
	assert result["runs"] == ["claude-opus-5-5"]
	assert result["prepares"] == ["prepare-ephemeral claude"]
	assert len(result["cleanups"]) == 1
	# Read-only PANEL_REVIEWER role, reviewer reasoning as the effort hint.
	assert result["run_lines"][0].endswith("claude-opus-5-5 xhigh /dev/null claude PANEL_REVIEWER read")
	assert "REVIEWER_POOL: slot=anthropic/claude-opus-5.5 pass=review status=success model=claude-opus-5-5 attempts=1" in result["log"]
	assert "fallback_model_used=false" in result["log"]
	# Sandbox telemetry reaches the job log, not only the per-slot log.
	assert "CLAUDE_POOL run role=PANEL_REVIEWER" in result["stderr"]


def test_explicit_none_counts_as_success(tmp_path: Path) -> None:
	result = _run(tmp_path, FAKE_PRIMARY_OUT="NONE")
	assert result["status"] == "success"
	assert result["runs"] == ["claude-opus-5-5"]


@pytest.mark.parametrize(
	"primary_env",
	[
		{"FAKE_PRIMARY_RC": "1"},  # crash, refusal or classify failure
		{"FAKE_PRIMARY_RC": "124"},  # wall-clock timeout
		{"FAKE_PRIMARY_RC": "0", "FAKE_PRIMARY_OUT": "I could not finish the review."},  # malformed output
		{"FAKE_PRIMARY_RC": "75", "FAKE_PRIMARY_REASON": "all_accounts_failed"},  # usage limit on every account
		{"FAKE_PRIMARY_RC": "75", "FAKE_PRIMARY_REASON": "all_usage_limit"},  # capacity reason (capacity-only policy)
		{"FAKE_PRIMARY_RC": "76", "FAKE_PRIMARY_REASON": "all_accounts_failed"},  # refused, but per-model
	],
)
def test_failed_opus_run_retries_on_sonnet_in_the_pool(tmp_path: Path, primary_env: dict[str, str]) -> None:
	result = _run(tmp_path, FAKE_FALLBACK_OUT=FINDINGS, **primary_env)
	assert result["status"] == "success"
	assert result["runs"] == ["claude-opus-5-5", "claude-sonnet-5-5"]
	assert len(result["prepares"]) == 1
	assert "status=success model=claude-sonnet-5-5 attempts=2" in result["log"]
	assert "fallback_model_used=true" in result["log"]


def test_fallback_model_is_configurable(tmp_path: Path) -> None:
	result = _run(tmp_path, FAKE_PRIMARY_RC="1", FAKE_FALLBACK_OUT=FINDINGS, REVIEWER_POOL_FALLBACK_MODEL="claude-haiku-6")
	assert result["runs"] == ["claude-opus-5-5", "claude-haiku-6"]


def test_sonnet_slot_reviews_on_sonnet_in_the_pool(tmp_path: Path) -> None:
	# The panel's second Claude seat (anthropic/claude-sonnet-5.5) takes its
	# model from the slug, on the same read-only pool path as the Opus seat.
	result = _run(tmp_path, SLOT="anthropic/claude-sonnet-5.5", FAKE_FALLBACK_OUT=FINDINGS)
	assert result["status"] == "success"
	assert result["runs"] == ["claude-sonnet-5-5"]
	assert result["run_lines"][0].endswith("claude-sonnet-5-5 xhigh /dev/null claude PANEL_REVIEWER read")
	assert "REVIEWER_POOL: slot=anthropic/claude-sonnet-5.5 pass=review status=success model=claude-sonnet-5-5 attempts=1" in result["log"]


def test_failed_sonnet_slot_is_not_retried_on_itself(tmp_path: Path) -> None:
	# Its slot model equals REVIEWER_POOL_FALLBACK_MODEL, so there is no retry.
	result = _run(tmp_path, SLOT="anthropic/claude-sonnet-5.5", FAKE_FALLBACK_RC="1")
	assert result["status"] == "failed"
	assert result["runs"] == ["claude-sonnet-5-5"]
	assert len(result["prepares"]) == 1


def test_panel_lists_both_claude_pool_seats() -> None:
	# Sonnet joins Opus as a second Claude pool seat (four-seat panel trial).
	smoke = (REPO_ROOT / ".github" / "workflows" / "opencode-live-smoke.yml").read_text(encoding="utf-8")
	# Sonnet is last so the positional risk-tier lite pair stays Opus + GLM and
	# a pool outage cannot skip both of its seats.
	assert "  REVIEWER_MODELS: |\n    anthropic/claude-opus-5.5\n    z-ai/glm-5.3-flash\n    openai/gpt-6-luna\n    anthropic/claude-sonnet-5.5\n" in WORKFLOW.read_text(encoding="utf-8")
	assert "      REVIEWER_MODELS: |\n        anthropic/claude-opus-5.5\n        z-ai/glm-5.3-flash\n        openai/gpt-6-luna\n        anthropic/claude-sonnet-5.5\n" in smoke


@pytest.mark.parametrize("rc", ["75", "76"])
@pytest.mark.parametrize("reason", ["no_credential", "sandbox_not_prepared", "policy_unavailable", "support_missing", "isolation_unavailable"])
def test_pool_wide_outage_skips_the_slot_without_the_fallback_model(tmp_path: Path, reason: str, rc: str) -> None:
	# Exit 76 is a fallback the capacity-only AI_ENGINE_FALLBACK_POLICY refused;
	# the slot has no codex path, so it is read like 75.
	result = _run(tmp_path, FAKE_PRIMARY_RC=rc, FAKE_PRIMARY_REASON=reason, FAKE_FALLBACK_OUT=FINDINGS)
	assert result["status"] == "skipped_pool"
	assert result["runs"] == ["claude-opus-5-5"]
	assert f"AI_ENGINE_FALLBACK role=PANEL_REVIEWER reason={reason} action=skip" in result["log"]
	assert len(result["cleanups"]) == 1


def test_unavailable_without_a_reason_line_is_pool_wide(tmp_path: Path) -> None:
	# Exit 75 with no AI_ENGINE_FALLBACK line must not kill the worker under
	# `set -euo pipefail`; it is treated as a pool-wide outage.
	result = _run(tmp_path, FAKE_PRIMARY_RC="75", FAKE_FALLBACK_OUT=FINDINGS)
	assert result["status"] == "skipped_pool"
	assert result["runs"] == ["claude-opus-5-5"]
	assert "reason=claude_unavailable action=skip" in result["log"]


def test_sandbox_prepare_failure_skips_the_slot(tmp_path: Path) -> None:
	result = _run(tmp_path, FAKE_PREPARE_RC="1", FAKE_PRIMARY_OUT=FINDINGS)
	assert result["status"] == "skipped_pool"
	assert result["runs"] == []
	assert "reason=sandbox_prepare_failed action=skip" in result["log"]
	assert result["cleanups"] == []


LIMIT_LINE = "REVIEW_ISOLATION_LIMIT action=snapshot reason=size_limit limit=bytes files=4100/5000 bytes=268435460/268435456"


def test_sandbox_prepare_limit_line_reaches_job_log(tmp_path: Path) -> None:
	# Issue #11779: the snapshot limit and counts reach the job log (stderr),
	# next to the unchanged sandbox_prepare_failed skip line.
	result = _run(tmp_path, FAKE_PREPARE_RC="1", FAKE_PREPARE_STDERR=LIMIT_LINE, FAKE_PRIMARY_OUT=FINDINGS)
	assert result["status"] == "skipped_pool"
	assert result["runs"] == []
	stderr = result["stderr"]
	assert LIMIT_LINE in stderr.splitlines()
	assert "AI_ENGINE_FALLBACK role=PANEL_REVIEWER reason=sandbox_prepare_failed action=skip" in stderr
	assert stderr.index(LIMIT_LINE) < stderr.index("reason=sandbox_prepare_failed action=skip")


@pytest.mark.parametrize("forged", [
	LIMIT_LINE + " path=src/secret_name.py",
	"::error::" + LIMIT_LINE,
	"REVIEW_ISOLATION_LIMIT action=transfer reason=size_limit limit=bytes files=1/5000 bytes=6/0",
	"REVIEW_ISOLATION_LIMIT action=snapshot reason=size_limit limit=bytes files=1/5000 bytes=1234567890123/0",
])
def test_sandbox_prepare_malformed_limit_line_is_not_relayed(tmp_path: Path, forged: str) -> None:
	result = _run(tmp_path, FAKE_PREPARE_RC="1", FAKE_PREPARE_STDERR=forged, FAKE_PRIMARY_OUT=FINDINGS)
	assert result["status"] == "skipped_pool"
	assert "REVIEW_ISOLATION_LIMIT" not in result["stderr"]
	assert "reason=sandbox_prepare_failed action=skip" in result["stderr"]


def test_limit_line_lookup_reads_only_bytes_after_the_offset(tmp_path: Path) -> None:
	text = REVIEWERS.read_text(encoding="utf-8")
	body = text.split("reviewer_isolation_limit_line() {", 1)[1].split("\n}\n", 1)[0]
	function_src = f"reviewer_isolation_limit_line() {{{body}\n}}\n"
	log = tmp_path / "side.log"
	earlier = LIMIT_LINE + "\n"
	log.write_text(earlier + "prepare failed\n", encoding="utf-8")
	offset = len(earlier.encode("utf-8"))

	def lookup(file_offset: int) -> str:
		return subprocess.run(
			["bash", "-c", function_src + 'reviewer_isolation_limit_line "$1" "$2"', "harness", str(log), str(file_offset)],
			capture_output=True, text=True, check=True,
		).stdout

	assert lookup(0) == LIMIT_LINE + "\n"
	assert lookup(offset) == ""


def test_codex_engine_skips_the_slot_without_preparing(tmp_path: Path) -> None:
	result = _run(tmp_path, AI_ENGINE_RESOLVED_PANEL_REVIEWER="codex", FAKE_PRIMARY_OUT=FINDINGS)
	assert result["status"] == "skipped_pool"
	assert result["prepares"] == []
	assert result["runs"] == []
	assert "reason=engine_codex action=skip" in result["log"]


def test_both_models_failing_marks_the_slot_failed(tmp_path: Path) -> None:
	result = _run(tmp_path, FAKE_PRIMARY_RC="1", FAKE_FALLBACK_RC="1")
	assert result["status"] == "failed"
	assert result["runs"] == ["claude-opus-5-5", "claude-sonnet-5-5"]
	assert "failed on the Claude account pool after 2 attempt(s)" in result["output"]


@pytest.mark.parametrize("reason", ["all_accounts_failed", "all_usage_limit"])
def test_every_account_exhausted_on_both_models_skips_the_slot(tmp_path: Path, reason: str) -> None:
	# all_accounts_failed also covers every account rejecting its token. The fallback
	# is still tried (usage limits can be per model), but when it finds the
	# pool exhausted too the slot is skipped_pool, so the sole-reviewer rescue
	# can run, and the circuit breaker records nothing.
	result = _run(tmp_path, FAKE_PRIMARY_RC="75", FAKE_PRIMARY_REASON=reason, FAKE_FALLBACK_RC="75", FAKE_FALLBACK_REASON=reason)
	assert result["status"] == "skipped_pool"
	assert result["runs"] == ["claude-opus-5-5", "claude-sonnet-5-5"]
	assert f"AI_ENGINE_FALLBACK role=PANEL_REVIEWER reason={reason} action=skip" in result["log"]
	assert result["health"] == []


def test_pool_outcomes_feed_the_circuit_breaker(tmp_path: Path) -> None:
	for name in ("ok", "failed", "pool", "codex"):
		(tmp_path / name).mkdir()
	assert _run(tmp_path / "ok", FAKE_PRIMARY_OUT=FINDINGS)["health"] == [f"{SLOT} primary_success "]
	failed = _run(tmp_path / "failed", FAKE_PRIMARY_RC="1", FAKE_FALLBACK_RC="1")
	assert failed["health"] == [f"{SLOT} retryable_failure pool_exit_1"]
	# Skips are not slot failures and must not open the circuit.
	assert _run(tmp_path / "pool", FAKE_PRIMARY_RC="75", FAKE_PRIMARY_REASON="no_credential")["health"] == []
	assert _run(tmp_path / "codex", AI_ENGINE_RESOLVED_PANEL_REVIEWER="codex")["health"] == []


def test_fallback_success_counts_as_a_slot_failure(tmp_path: Path) -> None:
	# Like run_reviewer: a fallback success after a failed Opus run must not
	# reset the slot's consecutive failure count.
	result = _run(tmp_path, FAKE_PRIMARY_RC="1", FAKE_FALLBACK_OUT=FINDINGS)
	assert result["status"] == "success"
	assert result["health"] == [f"{SLOT} retryable_failure pool_exit_1"]


def test_budget_and_pr_closed_skips_record_no_health(tmp_path: Path) -> None:
	(tmp_path / "budget").mkdir()
	(tmp_path / "closed").mkdir()
	budget = _run(tmp_path / "budget", FAKE_BUDGET="200", FAKE_PRIMARY_OUT=FINDINGS)
	assert budget["status"] == "skipped_budget"
	assert budget["health"] == []
	pr_number = f"99{os.getpid()}"
	sentinel = Path(f"/tmp/pr_closed_sentinel_{pr_number}")
	sentinel.write_text("closed\n", encoding="utf-8")
	try:
		closed = _run(tmp_path / "closed", PR_NUMBER=pr_number, FAKE_PRIMARY_OUT=FINDINGS)
	finally:
		sentinel.unlink()
	assert closed["status"] == "pr_closed"
	assert closed["runs"] == []
	assert closed["health"] == []


def test_low_run_budget_skips_before_any_pool_run(tmp_path: Path) -> None:
	result = _run(tmp_path, FAKE_BUDGET="200", FAKE_PRIMARY_OUT=FINDINGS)
	assert result["status"] == "skipped_budget"
	assert result["runs"] == []
	assert len(result["cleanups"]) == 1


def test_pool_slot_contract_in_scripts_and_workflow() -> None:
	reviewers = REVIEWERS.read_text(encoding="utf-8")
	sandbox = SANDBOX.read_text(encoding="utf-8")
	# The "Resolve AI engine" body lives in a step script (#10166); read it inlined.
	workflow = expanded_review_autofix_text()
	# Dispatch: anthropic/claude-* slots never reach the OpenRouter runner.
	assert 'if reviewer_is_pool_slot "${model}"; then\n      run_pool_reviewer' in reviewers
	assert "pr_closed|skipped_unmapped|skipped_open|skipped_pool)" in reviewers
	assert "skipped_unmapped|skipped_open|skipped_pool)\n        review_skip_only_statuses" in reviewers
	# The sandbox only admits PANEL_REVIEWER read-only.
	# The role list also carries this project's SUMMARISER, BEHAVIOURAL_SMOKE
	# and JUDGE_INTERIM roles; PANEL_REVIEWER must stay admitted.
	assert "|JUDGE_INTERIM|PANEL_REVIEWER) ;; *) exit 2 ;; esac" in sandbox
	assert "|JUDGE_INTERIM|PANEL_REVIEWER)\n\t\t[ \"${claude_access}\" = read ] || exit 2 ;;" in sandbox
	# The workflow resolves the role (so the CLI and pool credential install)
	# and exposes the fallback model with a default.
	assert "ai_engine_for_role PANEL_REVIEWER" in workflow
	assert 'echo "AI_ENGINE_RESOLVED_PANEL_REVIEWER=${panel_engine}" >> "$GITHUB_ENV"' in workflow
	assert "AI_ENGINE_PANEL_REVIEWER: ${{ vars.AI_ENGINE_PANEL_REVIEWER || '' }}" in workflow
	assert "REVIEWER_POOL_FALLBACK_MODEL: ${{ vars.REVIEWER_POOL_FALLBACK_MODEL || 'claude-sonnet-5-5' }}" in workflow


def _run_sole_reviewer_pass(tmp_path: Path, sole_model: str, sole_status: str, roster: str) -> dict[str, object]:
	text = REVIEWERS.read_text(encoding="utf-8")
	pass_function = text.split("run_reviewer_pass() {", 1)[1].split("# Wrap a consolidated pass-1 ledger", 1)[0]
	script = "run_reviewer_pass() {" + pass_function + textwrap.dedent("""\
		get_active_reviewer_models_text() { cat "$REVIEWER_ACTIVE_MODELS_FILE"; }
		reviewer_write_model_list_file() { printf '%s\\n' "${@:2}" > "$1"; }
		reviewer_resume_should_reuse_success_slot() { return 1; }
		reviewer_circuit_breaker_enabled() { return 1; }
		reviewer_run_sole_luna_alternate() { :; }
		emit_run_budget_gate_note() { :; }
		codex_run_budget_phase_may_start() { return 0; }
		reviewer_request_partial_finalize() { :; }
		normalize_reviewer_model_list() { printf '%s\\n' "$1" | tr ',' '\\n'; }
		reviewer_is_pool_slot() { case "$1" in anthropic/claude-*) return 0 ;; esac; return 1; }
		run_pool_reviewer() {
			printf 'pool %s\\n' "$1" >> "$CALLS_FILE"
			printf '%s\\n' "$SOLE_STATUS" > "$PREVIOUS_REVIEWS_DIR/status_$3_$2.txt"
		}
		run_reviewer() {
			printf 'openrouter %s\\n' "$1" >> "$CALLS_FILE"
			if [ "$1" = "$SOLE_MODEL" ]; then
				printf '%s\\n' "$SOLE_STATUS" > "$PREVIOUS_REVIEWS_DIR/status_$3_$2.txt"
			else
				printf 'success\\n' > "$PREVIOUS_REVIEWS_DIR/status_$3_$2.txt"
			fi
		}
		result="$(run_reviewer_pass review "$PROMPT_FILE" high)"
		printf 'RESULT=%s\\nACTIVE=%s\\n' "$result" "$(cat "$REVIEWER_ACTIVE_MODELS_FILE")"
		""")
	active = tmp_path / "active.txt"
	active.write_text(sole_model + "\n", encoding="utf-8")
	prompt = tmp_path / "prompt.txt"
	prompt.write_text("review\n", encoding="utf-8")
	calls = tmp_path / "calls.txt"
	proc = subprocess.run(
		["bash", "-c", "set -euo pipefail\n" + script],
		env={
			**os.environ,
			"PREVIOUS_REVIEWS_DIR": str(tmp_path),
			"REVIEWER_ACTIVE_MODELS_FILE": str(active),
			"PROMPT_FILE": str(prompt),
			"CALLS_FILE": str(calls),
			"SOLE_MODEL": sole_model,
			"SOLE_STATUS": sole_status,
			"REVIEWER_MODELS": roster,
			"PR_NUMBER": "6438",
		},
		capture_output=True,
		text=True,
		check=True,
	)
	return {
		"calls": calls.read_text(encoding="utf-8").splitlines() if calls.exists() else [],
		"stdout": proc.stdout,
		"stderr": proc.stderr,
	}


ROSTER = "anthropic/claude-opus-5.5,z-ai/glm-5.3-flash,openai/gpt-6-luna"


def test_sole_pool_slot_skipped_is_rescued_by_gpt(tmp_path: Path) -> None:
	result = _run_sole_reviewer_pass(tmp_path, SLOT, "skipped_pool", ROSTER)
	assert result["calls"] == [f"pool {SLOT}", "openrouter openai/gpt-6-luna"]
	assert "RESULT=1" in result["stdout"]
	assert "ACTIVE=openai/gpt-6-luna" in result["stdout"]
	assert f"Sole reviewer {SLOT} was skipped, failed on the Claude account pool, or exceeded its context window" in result["stderr"]


@pytest.mark.parametrize("sole_model", ["z-ai/glm-5.3-flash", "mistralai/mistral-small-2603"])
def test_any_skipped_sole_openrouter_slot_is_rescued(tmp_path: Path, sole_model: str) -> None:
	result = _run_sole_reviewer_pass(tmp_path, sole_model, "skipped_unmapped", ROSTER)
	assert result["calls"] == [f"openrouter {sole_model}", "openrouter openai/gpt-6-luna"]
	assert "RESULT=1" in result["stdout"]


@pytest.mark.parametrize("sole_model", [SLOT, "anthropic/claude-sonnet-5.5"])
def test_failed_sole_pool_slot_is_rescued_by_gpt(tmp_path: Path, sole_model: str) -> None:
	# The Sonnet seat has no in-pool retry (its model is the pool fallback), so
	# one failed attempt as the sole lite reviewer must not end the review.
	result = _run_sole_reviewer_pass(tmp_path, sole_model, "failed", ROSTER)
	assert result["calls"] == [f"pool {sole_model}", "openrouter openai/gpt-6-luna"]
	assert "RESULT=1" in result["stdout"]
	assert "ACTIVE=openai/gpt-6-luna" in result["stdout"]
	assert "(status=failed)" in result["stderr"]


def test_failed_sole_openrouter_slot_without_overflow_is_not_rescued(tmp_path: Path) -> None:
	result = _run_sole_reviewer_pass(tmp_path, "z-ai/glm-5.3-flash", "failed", ROSTER)
	assert result["calls"] == ["openrouter z-ai/glm-5.3-flash"]
	assert "RESULT=0" in result["stdout"]


def test_sole_gpt_slot_is_not_rescued_by_itself(tmp_path: Path) -> None:
	result = _run_sole_reviewer_pass(tmp_path, "openai/gpt-6-luna", "skipped_unmapped", ROSTER)
	assert result["calls"] == ["openrouter openai/gpt-6-luna"]
	assert "RESULT=0" in result["stdout"]


def test_pool_skip_does_not_count_as_a_hard_failure(tmp_path: Path) -> None:
	# Without gpt-6-luna on the roster there is no rescue; the skipped pool
	# slot is fail-open like skipped_unmapped (no "not counted as success" warning).
	result = _run_sole_reviewer_pass(tmp_path, SLOT, "skipped_pool", "z-ai/glm-5.3-flash,anthropic/claude-opus-5.5")
	assert result["calls"] == [f"pool {SLOT}"]
	assert "RESULT=0" in result["stdout"]
	assert "not counted as success" not in result["stderr"]


@pytest.mark.parametrize(("role", "expected", "absent"), [
	("PANEL_REVIEWER", "no codex fallback", "running codex"),
	("REVIEW_EDITOR", "running codex", "no codex fallback"),
])
def test_fallback_alert_names_the_panel_slot_action(tmp_path: Path, role: str, expected: str, absent: str) -> None:
	# ai_engine_fallback's Telegram alert must not claim codex runs for the
	# Claude review-panel slot, which has no codex path. Only a capacity
	# reason sends the alert under the default fallback policy; other
	# reasons are refused (AI_ENGINE_FALLBACK_REFUSED) without one.
	sent = tmp_path / "sent.txt"
	script = textwrap.dedent(f"""\
		tg_send_msg() {{ printf '%s\\n' "$1" >> "{sent}"; }}
		source "{REPO_ROOT / 'scripts' / 'ai_engine.sh'}"
		ai_engine_fallback {role} all_usage_limit
		""")
	subprocess.run(["bash", "-c", script], env={**os.environ, "RUNNER_TEMP": str(tmp_path), "AI_ENGINE_FALLBACK_POLICY": "always"}, capture_output=True, text=True, check=True)
	message = sent.read_text(encoding="utf-8")
	assert expected in message
	assert absent not in message


def test_rejected_attempt_output_is_kept_for_diagnosis(tmp_path: Path) -> None:
	"""Q65: PR #7104's pass-2 Sonnet answer was rejected as malformed_output
	and the attempt file was deleted with the pool runtime dir, so nothing
	showed what it returned. A rejected attempt now keeps its output (capped)
	next to the per-reviewer log, outside the <prefix>_*.txt reviewer globs."""
	result = _run(tmp_path, FAKE_PRIMARY_OUT="No findings in this diff.", FAKE_FALLBACK_RC="1")
	assert result["status"] == "failed"
	reviews = tmp_path / "reviews"
	kept = reviews / f"rejected_review_{SAFE}_attempt1.txt"
	assert kept.read_text(encoding="utf-8") == "No findings in this diff.\n"
	# The crashed fallback attempt wrote nothing, so no file but a bytes=0 line.
	assert not (reviews / f"rejected_review_{SAFE}_attempt2.txt").exists()
	assert f"REVIEWER_POOL_REJECTED_OUTPUT slot={SLOT} pass=review attempt=1 model=claude-opus-5-5 bytes=26 reason=malformed_output kept_bytes=26 truncated=false" in result["log"]
	assert f"REVIEWER_POOL_REJECTED_OUTPUT slot={SLOT} pass=review attempt=2 model=claude-sonnet-5-5 bytes=0 reason=exit_1 kept_bytes=0 truncated=false" in result["log"]
	# The summariser reads only <prefix>_*.txt; the kept file never matches.
	assert not any(path.name.startswith(("review_", "pass1_")) and "rejected" in path.name for path in reviews.iterdir())
	workflow = WORKFLOW.read_text(encoding="utf-8")
	assert "${{ env.PREVIOUS_REVIEWS_DIR }}/rejected_*.txt" in workflow
	staging = (REPO_ROOT / "scripts" / "review_autofix_step_stage_codex_logs.sh").read_text(encoding="utf-8")
	assert '"${PREVIOUS_REVIEWS_DIR}"/rejected_*.txt' in staging


def test_successful_attempt_keeps_no_rejected_file(tmp_path: Path) -> None:
	result = _run(tmp_path, FAKE_PRIMARY_OUT=FINDINGS)
	assert result["status"] == "success"
	assert not list((tmp_path / "reviews").glob("rejected_*"))
	assert "REVIEWER_POOL_REJECTED_OUTPUT" not in result["log"]


def test_sandbox_crash_logs_the_cli_result_text(tmp_path: Path) -> None:
	"""Q65: a Claude run that ends with a result event but exit 1 (an API
	error the CLI reports as a result) logged only `outcome=crashed
	reason=result_success`. The sandbox now logs the result text."""
	sandbox = SANDBOX.read_text(encoding="utf-8")
	# Anchor on the outcome case and its `*)` arm, not on how the other arms
	# are grouped: `usage_limit` and `auth_failed` may share one arm or have
	# their own (#7162), and either layout must keep this test meaningful.
	outcome_case = sandbox.split('\t\tcase "${outcome}" in\n', 1)
	assert len(outcome_case) == 2, 'case "${outcome}" in not found in review_untrusted_sandbox.sh'
	outcome_block = outcome_case[1].split("\t\tesac\n", 1)[0]
	wildcard = outcome_block.split("\t\t\t*)\n", 1)
	assert len(wildcard) == 2, "the *) arm of the outcome case was not found"
	# Usage limits and rejected tokens still rotate to the next account
	# instead of logging a crash.
	assert "usage_limit" in wildcard[0] and "auth_failed" in wildcard[0]
	assert "continue" in wildcard[0]
	branch = wildcard[1]
	assert '_ai_engine_py extract --transcript "${root}/transcript.jsonl" --out "${root}/crash_result.txt"' in branch
	assert "CLAUDE_POOL crash_detail role=${claude_role} account=${account} exit_code=${run_rc} result=" in branch
	assert "head -c 400" in branch and "tr -cd '[:print:]'" in branch
	# The engine's extract returns the text of an error result too.
	transcript = tmp_path / "transcript.jsonl"
	transcript.write_text(
		'{"type":"result","subtype":"success","is_error":true,"result":"API Error: 400 example\\nsecond line"}\n',
		encoding="utf-8",
	)
	out = tmp_path / "crash_result.txt"
	subprocess.run(
		["python3", str(REPO_ROOT / "scripts" / "claude_engine.py"), "extract", "--transcript", str(transcript), "--out", str(out)],
		check=True, capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
	)
	assert out.read_text(encoding="utf-8") == "API Error: 400 example\nsecond line"
