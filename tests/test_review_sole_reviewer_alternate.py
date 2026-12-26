#!/usr/bin/env python3
"""Contract: a sole openai/gpt-6-luna reviewer that fails gets one alternate (issue #11862).

Run 51382915419 (tele-funtoken-msg-scoring PR 6997): the panel was only
``openai/gpt-6-luna``. Both passes ended with the reviewer memory watchdog's
``memory_limit`` kill, "All reviewers failed." followed, and the job log named
the cause ``dominant_rc=unknown``. The existing sole-reviewer rescue in
``run_reviewer_pass`` excludes the rescue model itself, so nothing ran instead.

``run_reviewer_pass`` now runs one alternate once after a failed sole luna
slot: the failback chain's target first, else one seeded roster model that is
not an account slot, both under the health breaker. ``run_reviewer``'s
non-retryable branch also logs a detail line in the slot-exit shape the heal
evidence parses, so ``dominant_rc`` and the run summary's ``failure_class``
carry the real rc and class.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
REVIEWERS = REPO_ROOT / "scripts" / "review_run_reviewers.sh"
ITERATION_SUMMARY = REPO_ROOT / "scripts" / "review_autofix_step_iteration_summary.sh"

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import workflow_failure_heal as heal  # noqa: E402

LUNA = "openai/gpt-6-luna"
FAILBACK = "openai/gpt-5.6-luna"
ROSTER = "anthropic/claude-opus-5.5,z-ai/glm-5.3-flash,openai/gpt-6-luna,chatgpt/gpt-6,moonshotai/kimi-k2.5"
FAKE_TOKEN = "sk-or-v1-abcdef0123456789abcdef0123456789"

DETAIL_RE = (
	r"^Reviewer slot openai/gpt-6-luna \(openai/gpt-6-luna\) execution failed on attempt 1 \(exit=137\) "
	r"after non-retryable error: non_retryable_failure_class=memory_limit peak_rss_mb=6366 last_error=(?P<err>.*)$"
)

# The lines run_reviewer logs today for a memory-cap kill (run 51382915419).
MEMORY_CAP_LOG = (
	"Reviewer openai/gpt-6-luna killed — process tree RSS 6366MB reached the memory limit of 6000MB.\n"
	"Reviewer slot openai/gpt-6-luna (openai/gpt-6-luna) killed by watchdog on attempt 1 (memory limit 6000MB, exit=137); not retried.\n"
	"REVIEWER_ATTEMPT_RESULT pass=pass1 slot=openai_gpt-6-luna attempt=1 model=openai/gpt-6-luna exit_code=137 "
	"duration_secs=207 wd_reason=memory_limit stall_state=none failure_class=memory_limit output_bytes=0 peak_rss_mb=6366\n"
	"Reviewer openai/gpt-6-luna failed after non-retryable error on attempt 1.\n"
)


def _script_text() -> str:
	return REVIEWERS.read_text(encoding="utf-8")


def _extract_shell_function(text: str, name: str) -> str:
	start = text.find(f"{name}() {{\n")
	assert start != -1, f"function {name} not found"
	end = text.find("\n}\n", start)
	assert end != -1, f"function {name} has no closing brace"
	return text[start : end + 3]


def _run_sole_luna_pass(tmp_path: Path, **env: str) -> dict[str, object]:
	text = _script_text()
	pass_function = text.split("run_reviewer_pass() {", 1)[1].split("# Wrap a consolidated pass-1 ledger", 1)[0]
	rescue_function = _extract_shell_function(text, "reviewer_run_sole_luna_alternate")
	script = rescue_function + "run_reviewer_pass() {" + pass_function + textwrap.dedent("""\
		get_active_reviewer_models_text() { cat "$REVIEWER_ACTIVE_MODELS_FILE"; }
		reviewer_write_model_list_file() { printf '%s\\n' "${@:2}" > "$1"; }
		reviewer_resume_should_reuse_success_slot() { return 1; }
		reviewer_circuit_breaker_enabled() { [ "${BREAKER_ON:-1}" = "1" ]; }
		reviewer_health_dispatch_prepare() {
			REVIEWER_HEALTH_DISPATCH_EFFECTIVE_MODEL=""
			REVIEWER_HEALTH_DISPATCH_OPEN_UNTIL_EPOCH=0
			REVIEWER_HEALTH_DISPATCH_DECISION="dispatch"
			if printf ',%s,' "${SKIP_OPEN_MODELS:-}" | grep -Fq ",$1,"; then
				REVIEWER_HEALTH_DISPATCH_DECISION="skip_open"
			fi
		}
		emit_run_budget_gate_note() { :; }
		codex_run_budget_phase_may_start() { return 0; }
		reviewer_request_partial_finalize() { :; }
		normalize_reviewer_model_list() { printf '%s\\n' "$1" | tr ',' '\\n'; }
		reviewer_is_pool_slot() { case "$1" in anthropic/claude-*) return 0 ;; esac; return 1; }
		reviewer_is_chatgpt_slot() { case "$1" in chatgpt/*) return 0 ;; esac; return 1; }
		reviewer_is_account_slot() { case "$1" in anthropic/claude-*|chatgpt/*) return 0 ;; esac; return 1; }
		reviewer_failback_target_for_model() {
			[ -n "${FAILBACK_TARGET:-}" ] || return 1
			printf '%s\\n' "${FAILBACK_TARGET}"
		}
		reviewer_pick_seeded_models() {
			shift 2
			printf '%s\\n' "$@" > "$SEEDED_POOL_FILE"
			printf '%s\\n' "${1:-}"
		}
		run_reviewer() {
			printf 'openrouter %s\\n' "$1" >> "$CALLS_FILE"
			if [ "$1" = "openai/gpt-6-luna" ]; then
				printf '%s\\n' "$DETAIL_LINE" >> "$PREVIOUS_REVIEWS_DIR/$3_$2.log"
				printf '%s\\n' "${LUNA_STATUS:-failed}" > "$PREVIOUS_REVIEWS_DIR/status_$3_$2.txt"
			else
				printf '%s\\n' "${ALT_STATUS:-success}" > "$PREVIOUS_REVIEWS_DIR/status_$3_$2.txt"
			fi
		}
		result="$(run_reviewer_pass review "$PROMPT_FILE" high)"
		printf 'RESULT=%s\\nACTIVE=%s\\n' "$result" "$(cat "$REVIEWER_ACTIVE_MODELS_FILE")"
		""")
	active = tmp_path / "active.txt"
	active.write_text(LUNA + "\n", encoding="utf-8")
	prompt = tmp_path / "prompt.txt"
	prompt.write_text("review\n", encoding="utf-8")
	calls = tmp_path / "calls.txt"
	seeded_pool = tmp_path / "seeded_pool.txt"
	full_env = {
		**os.environ,
		"PREVIOUS_REVIEWS_DIR": str(tmp_path),
		"REVIEWER_ACTIVE_MODELS_FILE": str(active),
		"PROMPT_FILE": str(prompt),
		"CALLS_FILE": str(calls),
		"SEEDED_POOL_FILE": str(seeded_pool),
		"REVIEWER_MODELS": ROSTER,
		"PR_NUMBER": str(700000 + (os.getpid() % 99999)),
		"FAILBACK_TARGET": FAILBACK,
		"DETAIL_LINE": (
			"Reviewer slot openai/gpt-6-luna (openai/gpt-6-luna) execution failed on attempt 1 (exit=137) after "
			"non-retryable error: non_retryable_failure_class=memory_limit peak_rss_mb=6366 last_error=none"
		),
	}
	full_env.update(env)
	proc = subprocess.run(
		["bash", "-c", "set -euo pipefail\n" + script],
		env=full_env,
		capture_output=True,
		text=True,
		check=True,
	)
	return {
		"calls": calls.read_text(encoding="utf-8").splitlines() if calls.exists() else [],
		"seeded_pool": seeded_pool.read_text(encoding="utf-8").splitlines() if seeded_pool.exists() else None,
		"stdout": proc.stdout,
		"stderr": proc.stderr,
	}


def test_sole_luna_non_retryable_failure_runs_one_failback_alternate(tmp_path: Path) -> None:
	result = _run_sole_luna_pass(tmp_path)
	assert result["calls"] == [f"openrouter {LUNA}", f"openrouter {FAILBACK}"]
	assert "RESULT=1" in result["stdout"]
	assert f"ACTIVE={FAILBACK}" in result["stdout"]
	stderr = str(result["stderr"])
	assert f"REVIEWER_SOLE_ALTERNATE: model={FAILBACK} source=failback" in stderr
	assert (
		f"::warning::Sole reviewer {LUNA} failed after a non-retryable error (memory_limit); "
		f"running alternate reviewer {FAILBACK} once."
	) in stderr
	assert result["seeded_pool"] is None


def test_failback_skip_open_runs_next_seeded_model_once(tmp_path: Path) -> None:
	result = _run_sole_luna_pass(tmp_path, SKIP_OPEN_MODELS=FAILBACK)
	# The seeded pool leaves out luna, the refused failback model and account slots.
	assert result["seeded_pool"] == ["z-ai/glm-5.3-flash", "moonshotai/kimi-k2.5"]
	assert result["calls"] == [f"openrouter {LUNA}", "openrouter z-ai/glm-5.3-flash"]
	assert "RESULT=1" in result["stdout"]
	assert "ACTIVE=z-ai/glm-5.3-flash" in result["stdout"]
	assert "REVIEWER_SOLE_ALTERNATE: model=z-ai/glm-5.3-flash source=seeded" in str(result["stderr"])


def test_missing_failback_entry_uses_seeded_model(tmp_path: Path) -> None:
	result = _run_sole_luna_pass(tmp_path, FAILBACK_TARGET="", REVIEWER_MODELS=f"{LUNA},{FAILBACK},z-ai/glm-5.3-flash")
	assert result["seeded_pool"] == [FAILBACK, "z-ai/glm-5.3-flash"]
	assert result["calls"] == [f"openrouter {LUNA}", f"openrouter {FAILBACK}"]
	assert f"REVIEWER_SOLE_ALTERNATE: model={FAILBACK} source=seeded" in str(result["stderr"])


def test_alternate_failure_does_not_loop(tmp_path: Path) -> None:
	result = _run_sole_luna_pass(tmp_path, ALT_STATUS="failed")
	assert result["calls"] == [f"openrouter {LUNA}", f"openrouter {FAILBACK}"]
	assert "RESULT=0" in result["stdout"]
	assert f"ACTIVE={LUNA}" in result["stdout"]
	assert str(result["stderr"]).count("REVIEWER_SOLE_ALTERNATE: ") == 1


def test_alternate_budget_skip_keeps_the_hard_failure(tmp_path: Path) -> None:
	result = _run_sole_luna_pass(tmp_path, ALT_STATUS="skipped_budget")
	assert result["calls"] == [f"openrouter {LUNA}", f"openrouter {FAILBACK}"]
	assert "RESULT=0" in result["stdout"]


def test_all_candidates_skip_open_runs_nothing(tmp_path: Path) -> None:
	result = _run_sole_luna_pass(tmp_path, SKIP_OPEN_MODELS=f"{FAILBACK},z-ai/glm-5.3-flash")
	assert result["calls"] == [f"openrouter {LUNA}"]
	assert "RESULT=0" in result["stdout"]
	assert "REVIEWER_SOLE_ALTERNATE: none reason=skip_open" in str(result["stderr"])


def test_no_candidate_at_all_reports_unmapped(tmp_path: Path) -> None:
	result = _run_sole_luna_pass(tmp_path, FAILBACK_TARGET="", REVIEWER_MODELS=f"{LUNA},chatgpt/gpt-6")
	assert result["calls"] == [f"openrouter {LUNA}"]
	assert "REVIEWER_SOLE_ALTERNATE: none reason=unmapped" in str(result["stderr"])


def test_retryable_exhaustion_without_detail_line_is_not_rescued(tmp_path: Path) -> None:
	# A sole luna that ended `failed` after exhausting retryable recovery logs
	# no non-retryable detail line, so no alternate runs.
	result = _run_sole_luna_pass(tmp_path, DETAIL_LINE="Reviewer openai/gpt-6-luna failed after retryable recovery.")
	assert result["calls"] == [f"openrouter {LUNA}"]
	assert "RESULT=0" in result["stdout"]
	assert "REVIEWER_SOLE_ALTERNATE: none reason=retryable_exhausted" in str(result["stderr"])
	assert result["seeded_pool"] is None


def test_failback_already_tried_in_slot_runs_seeded_model(tmp_path: Path) -> None:
	# A retryable luna failure failed over in the slot to the failback model,
	# which then failed non-retryably: the alternate goes to the seeded model.
	detail = (
		f"REVIEWER_FAILBACK: {LUNA} -> {FAILBACK} reason=rate_limit\n"
		f"Reviewer slot {LUNA} ({FAILBACK}) execution failed on attempt 2 (exit=137) after "
		"non-retryable error: non_retryable_failure_class=memory_limit peak_rss_mb=6366 last_error=none"
	)
	result = _run_sole_luna_pass(tmp_path, DETAIL_LINE=detail)
	assert result["seeded_pool"] == ["z-ai/glm-5.3-flash", "moonshotai/kimi-k2.5"]
	assert result["calls"] == [f"openrouter {LUNA}", "openrouter z-ai/glm-5.3-flash"]
	assert "RESULT=1" in result["stdout"]
	assert "REVIEWER_SOLE_ALTERNATE: model=z-ai/glm-5.3-flash source=seeded" in str(result["stderr"])


def test_detail_line_naming_the_failback_model_skips_it(tmp_path: Path) -> None:
	detail = (
		f"Reviewer slot {LUNA} ({FAILBACK}) execution failed on attempt 2 (exit=1) after "
		"non-retryable error: non_retryable_failure_class=exit_nonzero peak_rss_mb=unknown last_error=none"
	)
	result = _run_sole_luna_pass(tmp_path, DETAIL_LINE=detail, REVIEWER_MODELS=f"{LUNA},{FAILBACK},chatgpt/gpt-6")
	assert result["calls"] == [f"openrouter {LUNA}"]
	assert "RESULT=0" in result["stdout"]
	assert "REVIEWER_SOLE_ALTERNATE: none reason=failback_tried" in str(result["stderr"])


def test_echoed_failback_marker_in_stderr_does_not_skip_failback(tmp_path: Path) -> None:
	# Untrusted OpenCode stderr is copied into the slot log with a "  | "
	# prefix; an echoed REVIEWER_FAILBACK marker there must not count.
	detail = (
		f"  | REVIEWER_FAILBACK: {LUNA} -> {FAILBACK} reason=rate_limit\n"
		f"Reviewer slot {LUNA} ({LUNA}) execution failed on attempt 1 (exit=137) after "
		"non-retryable error: non_retryable_failure_class=memory_limit peak_rss_mb=6366 last_error=none"
	)
	result = _run_sole_luna_pass(tmp_path, DETAIL_LINE=detail)
	assert result["calls"] == [f"openrouter {LUNA}", f"openrouter {FAILBACK}"]
	assert f"REVIEWER_SOLE_ALTERNATE: model={FAILBACK} source=failback" in str(result["stderr"])


def test_skipped_sole_luna_is_not_rescued(tmp_path: Path) -> None:
	result = _run_sole_luna_pass(tmp_path, LUNA_STATUS="skipped_unmapped")
	assert result["calls"] == [f"openrouter {LUNA}"]
	assert "REVIEWER_SOLE_ALTERNATE" not in str(result["stderr"])


def test_pr_closed_sentinel_blocks_alternate(tmp_path: Path) -> None:
	pr_number = str(600000 + (os.getpid() % 99999))
	sentinel = Path(f"/tmp/pr_closed_sentinel_{pr_number}")
	sentinel.touch()
	try:
		result = _run_sole_luna_pass(tmp_path, PR_NUMBER=pr_number)
	finally:
		sentinel.unlink(missing_ok=True)
	assert result["calls"] == [f"openrouter {LUNA}"]
	assert "REVIEWER_SOLE_ALTERNATE" not in str(result["stderr"])


def _detail_line_for_log(tmp_path: Path, log_text: str, rc: str, cls: str, peak: str) -> str:
	text = _script_text()
	helpers = _extract_shell_function(text, "reviewer_redact_error_text") + _extract_shell_function(
		text, "reviewer_non_retryable_detail_line"
	)
	log = tmp_path / "slot.log"
	log.write_text(log_text, encoding="utf-8")
	proc = subprocess.run(
		[
			"bash",
			"-c",
			f"set -euo pipefail\n{helpers}\nreviewer_non_retryable_detail_line \"$@\"\n",
			"x",
			LUNA,
			LUNA,
			"1",
			rc,
			cls,
			peak,
			str(log),
		],
		capture_output=True,
		text=True,
		check=False,
	)
	assert proc.returncode == 0, proc.stderr
	assert proc.stdout.count("\n") == 1, proc.stdout
	return proc.stdout.rstrip("\n")


def _summary_failure_class_fn():
	source = ITERATION_SUMMARY.read_text(encoding="utf-8")
	chunks = []
	for name in ("reviewer_stall_kill_count", "reviewer_failure_class"):
		start = source.index(f"def {name}(")
		end = source.index("\n\n\n", start)
		chunks.append(source[start:end])
	namespace: dict[str, object] = {"re": re}
	exec("\n\n\n".join(chunks), namespace)  # noqa: S102 - trusted repo source
	return namespace["reviewer_failure_class"]


def test_non_retryable_detail_feeds_dominant_rc_and_summary_class(tmp_path: Path) -> None:
	failure_class = _summary_failure_class_fn()

	# Reproduction: today's memory-cap log gives no rc and the class `unknown`.
	assert "dominant_rc=137" not in heal.reviewer_failure_evidence([MEMORY_CAP_LOG])
	assert failure_class("failed", MEMORY_CAP_LOG, "") == "unknown"

	stderr_tail = (
		"Reviewer slot openai/gpt-6-luna (openai/gpt-6-luna) OpenCode stderr on attempt 1:\n"
		f"  | Error: provider rejected request Authorization: Bearer {FAKE_TOKEN} key {FAKE_TOKEN}\x1b[0m\n"
	)
	log_text = MEMORY_CAP_LOG + stderr_tail
	detail = _detail_line_for_log(tmp_path, log_text, "137", "memory_limit", "6366")
	match = re.fullmatch(DETAIL_RE, detail)
	assert match, detail
	assert "[redacted]" in match.group("err")
	assert FAKE_TOKEN not in detail
	assert "sk-or-v1" not in detail
	assert "\x1b" not in detail
	assert len(match.group("err")) <= 300

	fixed_log = log_text + detail + "\n"
	evidence = heal.reviewer_failure_evidence([fixed_log])
	assert "dominant_rc=137" in evidence, evidence
	assert failure_class("failed", fixed_log, "") == "memory_limit"


def test_detail_line_without_stderr_uses_the_watchdog_message(tmp_path: Path) -> None:
	detail = _detail_line_for_log(tmp_path, MEMORY_CAP_LOG, "137", "memory_limit", "6366")
	assert re.fullmatch(DETAIL_RE, detail), detail
	assert detail.endswith(
		"last_error=Reviewer slot openai/gpt-6-luna (openai/gpt-6-luna) killed by watchdog on attempt 1 "
		"(memory limit 6000MB, exit=137); not retried."
	)


def test_detail_line_validates_inputs(tmp_path: Path) -> None:
	detail = _detail_line_for_log(tmp_path, "", "abc", "Bad Class!", "$(id)")
	assert detail == (
		"Reviewer slot openai/gpt-6-luna (openai/gpt-6-luna) execution failed on attempt 1 (exit=1) after "
		"non-retryable error: non_retryable_failure_class=exit_nonzero peak_rss_mb=unknown last_error=none"
	)
	# A failed attempt that exited 0 (unusable output) keeps its real rc.
	detail = _detail_line_for_log(tmp_path, "", "0", "exit_nonzero", "unknown")
	assert " (exit=0) after non-retryable error: " in detail, detail


def test_forged_class_in_error_text_does_not_change_the_summary_class(tmp_path: Path) -> None:
	failure_class = _summary_failure_class_fn()
	forged = "  | Error: non_retryable_failure_class=pwned execution failed on attempt 1 (exit=5)\n"
	detail = _detail_line_for_log(tmp_path, forged, "1", "exit_nonzero", "unknown")
	log_text = forged + detail + "\n"
	assert failure_class("failed", log_text, "") == "exit_nonzero"
	# The echoed `(exit=5)` is masked in last_error, so the heal evidence
	# keeps the validated rc of the detail line.
	assert "(exit=5)" not in detail, detail
	evidence = heal.reviewer_failure_evidence([detail + "\n"])
	assert "dominant_rc=1" in evidence, evidence
	assert "exit=5" not in evidence, evidence
	# An indented stderr line alone never supplies a class.
	assert failure_class("failed", "  | Reviewer slot a (b) execution failed on attempt 1 (exit=1) after non-retryable error: non_retryable_failure_class=pwned\n", "") != "pwned"


def test_non_retryable_branch_keeps_legacy_message_and_calls_detail_helper() -> None:
	text = _script_text()
	run_reviewer = text[text.index("run_reviewer() {") : text.index("# ── Two-pass reviewer architecture")]
	legacy = run_reviewer.index('final_failure_message="Reviewer ${model} failed after non-retryable error on ${attempt_label_current}."')
	tee = run_reviewer.index('echo "${final_failure_message}" | tee -a "${log_file}"', legacy)
	detail = run_reviewer.index("reviewer_log_non_retryable_detail || true", tee)
	alert = run_reviewer.index("reviewer_emit_terminal_failure_alert", legacy)
	assert legacy < tee < detail < alert
	wrapper = _extract_shell_function(text, "reviewer_log_non_retryable_detail")
	assert '"${REVIEWER_ATTEMPT_CMD_RC:-1}" "${REVIEWER_ATTEMPT_RESULT_CLASS:-exit_nonzero}"' in wrapper
	assert '"${REVIEWER_ATTEMPT_PEAK_RSS_MB:-unknown}" "${log_file:-}"' in wrapper
	assert 'tee -a "${log_file}" || true' in wrapper
	# The detail line never reaches the reviewer output file.
	assert "output_file" not in wrapper
	# run_reviewer_pass calls the rescue; the rescue lives outside it.
	pass_block = text[text.index("run_reviewer_pass() {") : text.index("# Wrap a consolidated pass-1 ledger")]
	assert "\n  reviewer_run_sole_luna_alternate\n" in pass_block
	assert "reviewer_run_sole_luna_alternate() {" not in pass_block


def test_wrapper_logs_detail_line_from_attempt_globals(tmp_path: Path) -> None:
	text = _script_text()
	functions = "".join(
		_extract_shell_function(text, name)
		for name in ("reviewer_redact_error_text", "reviewer_non_retryable_detail_line", "reviewer_log_non_retryable_detail")
	)
	log = tmp_path / "slot.log"
	log.write_text(MEMORY_CAP_LOG, encoding="utf-8")
	script = (
		f"set -euo pipefail\n{functions}\n"
		f'model="{LUNA}" effective_model="{LUNA}" attempt=1 log_file="{log}"\n'
		'REVIEWER_ATTEMPT_CMD_RC=137 REVIEWER_ATTEMPT_RESULT_CLASS=memory_limit REVIEWER_ATTEMPT_PEAK_RSS_MB=6366\n'
		"reviewer_log_non_retryable_detail\n"
	)
	proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
	assert proc.returncode == 0, proc.stderr
	assert re.fullmatch(DETAIL_RE, proc.stdout.rstrip("\n")), proc.stdout
	assert log.read_text(encoding="utf-8").splitlines()[-1] == proc.stdout.rstrip("\n")
