#!/usr/bin/env python3
"""Focused parser coverage for Semble telemetry in scripts/cost_audit.py."""
from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
PHASE_H_CONTEXT_BUDGET_OVERFLOW_FIXTURE = (
	REPO_ROOT / "scripts" / "fixtures" / "cloudflare-learnings" / "phase-h-context-budget-overflow.txt"
)

import cost_audit  # noqa: E402
from cost_audit import (  # noqa: E402
	RUN_COST_TELEMETRY_FIELDS,
	aggregate_run_cost_telemetry,
	compute_cache_hit_rate_coverage,
	compute_cache_hit_rate_usage_available,
	build_context_budget_warning,
	build_context_budget_warn_line_for_file,
	build_run_cost_telemetry,
	parse_log,
	sanitize_semble_fallback_reasons,
	sanitize_semble_fallback_targets,
	sanitize_semble_bootstrap_failed_stages,
	sanitize_semble_bootstrap_install_details,
)
from openrouter_prompt_cache import format_openrouter_usage_line  # noqa: E402
import analyze_soft_errors  # noqa: E402
import summarize_unselected_runs  # noqa: E402


class _TelemetryFakeOpenRouterResponse:
	def __init__(self, payload: dict) -> None:
		self.payload = payload

	def __enter__(self):
		return self

	def __exit__(self, _exc_type, _exc, _traceback) -> bool:
		return False

	def read(self) -> bytes:
		return json.dumps(self.payload).encode("utf-8")


def test_semble_bootstrap_contribution_and_run_echo_filter() -> None:
	log = "\n".join([
		"SEMBLE_BOOTSTRAP mode=lazy state=ready install_ms=10 index_ms=20 run=123-2",
		"SEMBLE_QUERY target=judge chunks=2 bytes=80 ms=3 sources=2 static_dup_bytes=45 run=123-2",
		"SEMBLE_QUERY target=overflow chunks=2 bytes=40 ms=3 run=123-1",
	])
	parsed = parse_log(log, run_key="123-2")
	assert parsed["semble_query_calls"] == 1
	assert parsed["semble_echo_lines_dropped"] == 1
	assert parsed["semble_bootstraps"] == 1
	assert parsed["semble_bootstraps_unused"] == 0
	assert parsed["semble_bootstrap_ms_total"] == 30
	assert parsed["semble_sources_total"] == 2
	assert parsed["semble_static_dup_bytes_total"] == 45
	assert parse_log("SEMBLE_BOOTSTRAP mode=eager state=failed install_ms=0 index_ms=9")["semble_bootstraps_unused"] == 1
	assert parse_log("SEMBLE_BOOTSTRAP mode=eager state=ready install_ms=x index_ms=9")["semble_bootstraps"] == 0


def test_format_openrouter_usage_line_preserves_complete_usage_contract() -> None:
	line = format_openrouter_usage_line(
		{
			"prompt_tokens": 100,
			"completion_tokens": 25,
			"total_tokens": 125,
			"cache_creation_input_tokens": 30,
			"cache_read_input_tokens": 40,
		},
		model="openai/gpt-6-luna",
		phase="workflow-log-analysis",
		call_label="summarize-unselected-run",
		cache_enabled=True,
		cache_breakpoint_enabled=None,
		cache_breakpoint_fallback_retry=None,
	)

	assert line == (
		"INFO: openrouter usage phase=workflow-log-analysis "
		"call=summarize-unselected-run model=openai/gpt-6-luna "
		"cache_enabled=true cache_breakpoint_enabled=na "
		"cache_breakpoint_fallback_retry=na prompt_tokens=100 "
		"completion_tokens=25 total_tokens=125 "
		"cache_creation_input_tokens=30 cache_read_input_tokens=40"
	)
	parsed = parse_log(line)
	assert parsed["or_calls"] == 1
	assert parsed["or_prompt_tokens"] == 100
	assert parsed["or_completion_tokens"] == 25
	assert parsed["or_total_tokens"] == 125
	assert parsed["or_cache_write_tokens"] == 30
	assert parsed["or_cache_read_tokens"] == 40
	assert parsed["or_usage_available_calls"] == 1
	assert parsed["or_usage_unavailable_calls"] == 0


def test_format_openrouter_usage_line_normalizes_nested_cache_usage() -> None:
	line = format_openrouter_usage_line(
		{
			"prompt_tokens": 80,
			"completion_tokens": 20,
			"total_tokens": 100,
			"prompt_tokens_details": {"cache_write_tokens": 31},
			"input_token_details": {"cache_read": 41},
		},
		model="openai/gpt-6-luna",
		phase="release-gate",
		call_label="soft-error-analyzer",
		cache_enabled=False,
		cache_breakpoint_enabled=None,
		cache_breakpoint_fallback_retry=None,
	)

	parsed = parse_log(line)
	assert parsed["or_calls"] == 1
	assert parsed["or_cache_write_tokens"] == 31
	assert parsed["or_cache_read_tokens"] == 41


def test_format_openrouter_usage_line_uses_na_for_missing_usage() -> None:
	line = format_openrouter_usage_line(
		None,
		model="openai/gpt-6-luna",
		phase="release-gate",
		call_label="soft-error-analyzer",
		cache_enabled=True,
		cache_breakpoint_enabled=None,
		cache_breakpoint_fallback_retry=None,
	)

	assert line.endswith(
		"prompt_tokens=na completion_tokens=na total_tokens=na "
		"cache_creation_input_tokens=na cache_read_input_tokens=na"
	)
	assert parse_log(line)["or_calls"] == 1
	assert parse_log(line)["or_usage_available_calls"] == 0
	assert parse_log(line)["or_usage_unavailable_calls"] == 1


def test_direct_openrouter_callers_preserve_output_and_emit_safe_usage() -> None:
	summary_payload = {
		"model": "provider/summary-model",
		"choices": [{"message": {"content": "  summary response  "}}],
		"usage": {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14},
	}
	summary_stderr = io.StringIO()
	summary_client = summarize_unselected_runs.OpenRouterSummarizer(
		"secret-summary-key",
		model="requested/summary-model",
		base_url="https://example.invalid",
		timeout_seconds=1,
		max_output_tokens=50,
	)
	with patch.object(
		summarize_unselected_runs.urllib.request,
		"urlopen",
		return_value=_TelemetryFakeOpenRouterResponse(summary_payload),
	), contextlib.redirect_stderr(summary_stderr):
		summary_result = summary_client.summarize(
			{"repository": "owner/repo", "run_id": 7}, "sensitive prompt text"
		)

	assert summary_result == ("summary response", 14)
	summary_line = summary_stderr.getvalue().strip()
	assert summary_line.count("INFO: openrouter usage ") == 1
	assert "model=provider/summary-model" in summary_line
	assert "secret-summary-key" not in summary_line
	assert "sensitive prompt text" not in summary_line
	assert "summary response" not in summary_line

	analyzer_payload = {
		"choices": [{"message": {"content": "analyzer response"}}],
		"usage": {
			"prompt_tokens": 21,
			"completion_tokens": 4,
			"total_tokens": 25,
			"prompt_tokens_details": {"cached_tokens": 8},
		},
	}
	analyzer_stderr = io.StringIO()
	with patch.object(
		analyze_soft_errors.urllib.request,
		"urlopen",
		return_value=_TelemetryFakeOpenRouterResponse(analyzer_payload),
	), contextlib.redirect_stderr(analyzer_stderr):
		analyzer_result = analyze_soft_errors.call_openrouter(
			[{"role": "user", "content": "private analyzer prompt"}],
			model="requested/analyzer-model",
			reasoning="medium",
			api_key="secret-analyzer-key",
		)

	assert analyzer_result == "analyzer response"
	analyzer_line = analyzer_stderr.getvalue().strip()
	assert analyzer_line.count("INFO: openrouter usage ") == 1
	assert "model=requested/analyzer-model" in analyzer_line
	assert "cache_read_input_tokens=8" in analyzer_line
	assert "secret-analyzer-key" not in analyzer_line
	assert "private analyzer prompt" not in analyzer_line
	assert "analyzer response" not in analyzer_line


def test_direct_openrouter_callers_emit_usage_for_empty_content() -> None:
	empty_payload = {
		"choices": [{"message": {"content": ""}}],
		"usage": {"prompt_tokens": 1, "completion_tokens": 0, "total_tokens": 1},
	}
	summary_stderr = io.StringIO()
	summary_client = summarize_unselected_runs.OpenRouterSummarizer(
		"unused-key",
		model="requested/summary-model",
		base_url="https://example.invalid",
		timeout_seconds=1,
		max_output_tokens=50,
	)
	with patch.object(
		summarize_unselected_runs.urllib.request,
		"urlopen",
		return_value=_TelemetryFakeOpenRouterResponse(empty_payload),
	), contextlib.redirect_stderr(summary_stderr):
		try:
			summary_client.summarize({}, "logs")
		except RuntimeError as exc:
			assert str(exc) == "chat/completions empty content"
		else:
			raise AssertionError("empty summary content must retain its existing error")
	assert summary_stderr.getvalue().count("INFO: openrouter usage ") == 1
	summary_usage = parse_log(summary_stderr.getvalue())
	assert summary_usage["or_calls"] == 1
	assert summary_usage["or_prompt_tokens"] == 1
	assert summary_usage["or_total_tokens"] == 1

	analyzer_stderr = io.StringIO()
	with patch.object(
		analyze_soft_errors.urllib.request,
		"urlopen",
		return_value=_TelemetryFakeOpenRouterResponse(empty_payload),
	), contextlib.redirect_stderr(analyzer_stderr):
		result = analyze_soft_errors.call_openrouter(
			[],
			model="requested/analyzer-model",
			reasoning="medium",
			api_key="unused-key",
		)
	assert result == ""
	assert analyzer_stderr.getvalue().count("INFO: openrouter usage ") == 1
	analyzer_usage = parse_log(analyzer_stderr.getvalue())
	assert analyzer_usage["or_calls"] == 1
	assert analyzer_usage["or_prompt_tokens"] == 1
	assert analyzer_usage["or_total_tokens"] == 1


def test_soft_error_analyzer_rejects_malformed_choice_shapes() -> None:
	for malformed_choice in (None, "unexpected", {"message": None}):
		payload = {"choices": [malformed_choice]}
		with patch.object(
			analyze_soft_errors.urllib.request,
			"urlopen",
			return_value=_TelemetryFakeOpenRouterResponse(payload),
		):
			try:
				analyze_soft_errors.call_openrouter(
					[], model="test/model", reasoning="medium", api_key="unused-key"
				)
			except RuntimeError as exc:
				assert "malformed" in str(exc)
			else:
				raise AssertionError("malformed choices must produce a clear error")


def test_parse_log_counts_semble_query_bytes_and_fallbacks_by_target() -> None:
	log = """
SEMBLE_QUERY target=overflow file=src/big.py chunks=20 bytes=1200 ms=5
SEMBLE_QUERY chunks=6 bytes=321 target=reviewer-context ms=7
SEMBLE_FALLBACK reason=timeout target=reviewer-context ms=5000
SEMBLE_FALLBACK target=overflow reason=exit=7 raw failure from semble ms=11
"""

	parsed = parse_log(log)

	assert parsed["semble_query_calls"] == 2
	assert parsed["semble_query_bytes"] == 1521
	assert parsed["semble_fallbacks"] == 2
	assert parsed["semble_contract_test_fallbacks"] == 0
	assert parsed["semble_runtime_fallbacks"] == 2
	assert parsed["semble_targets"] == {
		"overflow": {"query_calls": 1, "bytes": 1200, "fallbacks": 1, "runtime_fallbacks": 1},
		"reviewer-context": {"query_calls": 1, "bytes": 321, "fallbacks": 1, "runtime_fallbacks": 1},
	}


def test_parse_log_preserves_codex_and_openrouter_counts_with_semble_present() -> None:
	log = """
tokens used
12,345
INFO: openrouter usage phase=review call=pass1 model=openai/gpt-5.4 cache_enabled=true cache_breakpoint_enabled=false cache_breakpoint_fallback_retry=false prompt_tokens=100 completion_tokens=25 total_tokens=125 cache_creation_input_tokens=30 cache_read_input_tokens=40
SEMBLE_QUERY target=judge chunks=4 bytes=88 ms=3
SEMBLE_FALLBACK target=judge reason=index-unavailable ms=1
"""

	parsed = parse_log(log)

	assert parsed["codex_tokens_used"] == 12345
	assert parsed["codex_calls"] == 1
	assert parsed["or_prompt_tokens"] == 100
	assert parsed["or_completion_tokens"] == 25
	assert parsed["or_total_tokens"] == 125
	assert parsed["or_cache_write_tokens"] == 30
	assert parsed["or_cache_read_tokens"] == 40
	assert parsed["or_calls"] == 1
	assert parsed["or_phases"] == {
		"review": {
			"prompt_tokens": 100,
			"completion_tokens": 25,
			"total_tokens": 125,
			"calls": 1,
		}
	}
	assert parsed["semble_targets"] == {
		"judge": {"query_calls": 1, "bytes": 88, "fallbacks": 1, "runtime_fallbacks": 1}
	}


def test_parse_log_accepts_runtime_openrouter_usage_placeholders() -> None:
	log = """
INFO: openrouter usage phase=review call=review model=openai/gpt-5.4 cache_enabled=true cache_breakpoint_enabled=na cache_breakpoint_fallback_retry=na prompt_tokens=na completion_tokens=na total_tokens=na cache_creation_input_tokens=na cache_read_input_tokens=na
"""

	parsed = parse_log(log)

	assert parsed["or_calls"] == 1
	assert parsed["or_total_tokens"] == 0
	assert parsed["or_usage_available_calls"] == 0
	assert parsed["or_usage_unavailable_calls"] == 1
	assert parsed["cache_hit_rate"] is None
	assert parsed["or_phases"] == {
		"review": {
			"prompt_tokens": 0,
			"completion_tokens": 0,
			"total_tokens": 0,
			"calls": 1,
		}
	}


def test_parse_log_accepts_comma_formatted_openrouter_usage_counts() -> None:
	log = """
INFO: openrouter usage phase=review call=review model=openai/gpt-5.4 cache_enabled=true cache_breakpoint_enabled=na cache_breakpoint_fallback_retry=na prompt_tokens=100,000 completion_tokens=25,000 total_tokens=125,000 cache_creation_input_tokens=30,000 cache_read_input_tokens=40,000
"""

	parsed = parse_log(log)

	assert parsed["or_prompt_tokens"] == 100000
	assert parsed["or_completion_tokens"] == 25000
	assert parsed["or_total_tokens"] == 125000
	assert parsed["or_cache_write_tokens"] == 30000
	assert parsed["or_cache_read_tokens"] == 40000
	assert parsed["or_usage_available_calls"] == 1
	assert parsed["or_usage_unavailable_calls"] == 0
	assert parsed["or_phases"] == {
		"review": {
			"prompt_tokens": 100000,
			"completion_tokens": 25000,
			"total_tokens": 125000,
			"calls": 1,
		}
	}


def test_parse_log_splits_contract_test_semble_fallbacks_from_runtime() -> None:
	log = """
SEMBLE_FALLBACK target=reviewer-context reason=timeout context=contract-test ms=5000
SEMBLE_FALLBACK target=overflow reason=exit=7 raw failure from semble ms=11
"""

	parsed = parse_log(log)

	assert parsed["semble_fallbacks"] == 2
	assert parsed["semble_contract_test_fallbacks"] == 1
	assert parsed["semble_runtime_fallbacks"] == 1
	assert parsed["semble_targets"] == {
		"overflow": {"fallbacks": 1, "runtime_fallbacks": 1},
		"reviewer-context": {"fallbacks": 1, "contract_test_fallbacks": 1},
	}
	assert parsed["semble_fallback_reasons"] == {"contract-test": 1, "unknown": 1}
	assert parsed["semble_fallbacks_excluding_disabled"] == 1


def test_parse_log_excludes_contract_test_semble_fallbacks_from_real_outages() -> None:
	assert cost_audit.FALLBACK_REASON_CLASS_RE.fullmatch(cost_audit.SEMBLE_CONTRACT_TEST_REASON_CLASS)
	assert len(cost_audit.SEMBLE_CONTRACT_TEST_REASON_CLASS) <= cost_audit.FALLBACK_REASON_MAX_LEN
	log = "\n".join([
		"SEMBLE_FALLBACK target=reviewer-context reason=timeout context=contract-test ms=5000",
		"SEMBLE_FALLBACK target=reviewer-context reason=exit=7 raw failure context=contract-test",
		"SEMBLE_FALLBACK target=judge reason=disabled context=contract-test",
		"SEMBLE_FALLBACK target=overflow reason=timeout ms=5000",
		"SEMBLE_FALLBACK target=validate reason=binary-unavailable cause=disabled sources=0",
		"SEMBLE_FALLBACK target=judge reason=disabled",
		"SEMBLE_FALLBACK target=overflow reason=lazy-bootstrap-failed ms=1",
	])

	parsed = parse_log(log)

	assert parsed["semble_fallbacks_excluding_disabled"] == 2
	assert parsed["semble_fallback_reasons"] == {
		"contract-test": 3,
		"timeout": 1,
		"binary-unavailable": 1,
		"disabled": 1,
		"lazy-bootstrap-failed": 1,
	}
	assert sum(parsed["semble_fallback_reasons"].values()) == parsed["semble_fallbacks"] == 7
	assert parsed["semble_contract_test_fallbacks"] == 3
	assert parsed["semble_runtime_fallbacks"] == 4
	assert parsed["semble_targets"] == {
		"reviewer-context": {"fallbacks": 2, "contract_test_fallbacks": 2},
		"judge": {"fallbacks": 2, "contract_test_fallbacks": 1, "runtime_fallbacks": 1},
		"overflow": {"fallbacks": 2, "runtime_fallbacks": 2},
		"validate": {"fallbacks": 1, "runtime_fallbacks": 1},
	}


def test_parse_log_ignores_partial_or_malformed_semble_lines() -> None:
	log = """
SEMBLE_QUERY target=overflow chunks=6 ms=7
SEMBLE_QUERY bytes=17 ms=1
SEMBLE_QUERY target=overflow chunks=six bytes=17 ms=1
SEMBLE_QUERY 0
report says SEMBLE_QUERY traffic increased
SEMBLE_FALLBACK reason=timeout ms=5000
SEMBLE_FALLBACK target=conflict-resolver reason=exit=9 stderr tail with spaces ms=19
SEMBLE_FALLBACK 0
report says SEMBLE_FALLBACK traffic increased
"""

	parsed = parse_log(log)

	assert parsed["semble_query_calls"] == 0
	assert parsed["semble_query_bytes"] == 0
	assert parsed["semble_fallbacks"] == 1
	assert parsed["semble_contract_test_fallbacks"] == 0
	assert parsed["semble_runtime_fallbacks"] == 1
	assert parsed["semble_targets"] == {
		"conflict-resolver": {"fallbacks": 1, "runtime_fallbacks": 1},
	}


def test_context_budget_warn_fixture_generates_and_parses_review_telemetry() -> None:
	assert PHASE_H_CONTEXT_BUDGET_OVERFLOW_FIXTURE.exists()

	warn_line = build_context_budget_warn_line_for_file(
		phase="consolidator",
		prompt_path=PHASE_H_CONTEXT_BUDGET_OVERFLOW_FIXTURE,
		model="openai/gpt-5.4",
	)

	assert warn_line is not None
	assert warn_line.startswith("CONTEXT_BUDGET_WARN: phase=consolidator ")
	assert "model_context_window=272000" in warn_line
	assert "threshold=190400" in warn_line

	log = "\n".join(
		[
			"tokens used\n12,345",
			"INFO: openrouter usage phase=review call=pass1 model=openai/gpt-5.4 cache_enabled=true cache_breakpoint_enabled=false cache_breakpoint_fallback_retry=false prompt_tokens=100 completion_tokens=25 total_tokens=125 cache_creation_input_tokens=30 cache_read_input_tokens=40",
			"BREAK_GLASS: phase=editor reason=manual-override",
			warn_line,
		]
	)

	parsed = parse_log(log, fallback_wall_clock_ms=3210)
	assert parsed["codex_tokens_used"] == 12345
	assert parsed["break_glass_count"] == 1
	assert parsed["context_budget_warn_count"] == 1
	assert parsed["cache_hit_rate"] == 0.235294
	assert parsed["wall_clock_p50_ms"] == 3210
	assert parsed["wall_clock_p99_ms"] == 3210

	telemetry = build_run_cost_telemetry(log, fallback_wall_clock_ms=3210)
	assert telemetry["log_parsed"] is True
	assert telemetry["break_glass_count"] == 1
	assert telemetry["context_budget_warn_count"] == 1

	aggregate = aggregate_run_cost_telemetry([{"cost_telemetry": telemetry}])
	assert aggregate["runs_with_log_telemetry"] == 1
	assert aggregate["break_glass_count"] == 1
	assert aggregate["context_budget_warn_count"] == 1
	assert aggregate["wall_clock_p50_ms"] == 3210
	assert aggregate["wall_clock_p99_ms"] == 3210

	mixed_telemetry = build_run_cost_telemetry(
		log
		+ "\nINFO: openrouter usage phase=review call=pass2 model=openai/gpt-5.4 "
		"cache_enabled=true cache_breakpoint_enabled=na cache_breakpoint_fallback_retry=na "
		"prompt_tokens=na completion_tokens=na total_tokens=na "
		"cache_creation_input_tokens=na cache_read_input_tokens=na usage_available=false"
	)
	assert mixed_telemetry["or_usage_available_calls"] == 1
	assert mixed_telemetry["or_usage_unavailable_calls"] == 1
	assert mixed_telemetry["cache_hit_rate"] is None
	mixed_aggregate = aggregate_run_cost_telemetry([{"cost_telemetry": mixed_telemetry}])
	assert mixed_aggregate["cache_hit_rate"] is None

	override = build_context_budget_warning(
		phase="review",
		prompt_tokens=200,
		model="openai/gpt-5.4",
		env={"MAX_PROMPT_TOKENS_FOR_PHASE": "128"},
	)
	assert override is not None
	assert override["threshold"] == 128


def test_parse_log_ignores_codex_tokens_used_mid_sentence() -> None:
	log = "\n".join([
		"Diff: the summary says tokens used 123 here",
		"> tokens used",
		"456 extra",
		"tokens used: see below 42",
		"tokens used 7,000 total",
	])
	parsed = parse_log(log)
	assert parsed["codex_tokens_used"] == 0
	assert parsed["codex_calls"] == 0


def test_parse_log_counts_timestamped_codex_two_line_form_once() -> None:
	plain = (
		"2026-09-22T00:00:00.0000000Z tokens used\n"
		"2026-09-22T00:00:00.0000001Z 12,345\n"
	)
	parsed = parse_log(plain)
	assert parsed["codex_tokens_used"] == 12345
	assert parsed["codex_calls"] == 1

	colored = (
		"2026-09-22T00:00:00.0000000Z \x1b[35m\x1b[3mtokens used\x1b[0m\r\n"
		"2026-09-22T00:00:00.0000001Z 12,345\r\n"
	)
	parsed = parse_log(colored)
	assert parsed["codex_tokens_used"] == 12345
	assert parsed["codex_calls"] == 1

	single = parse_log("tokens used 7,000")
	assert single["codex_tokens_used"] == 7000
	assert single["codex_calls"] == 1


def _claude_result_log_line(cost, input_tokens, output_tokens, cache_write, cache_read) -> str:
	event = {
		"type": "result",
		"subtype": "success",
		"total_cost_usd": cost,
		"usage": {
			"input_tokens": input_tokens,
			"output_tokens": output_tokens,
			"cache_creation_input_tokens": cache_write,
			"cache_read_input_tokens": cache_read,
		},
	}
	return "2026-11-29T00:00:00.0000000Z " + json.dumps(event)


_CLAUDE_TELEMETRY_KEYS = (
	"claude_calls",
	"claude_input_tokens",
	"claude_output_tokens",
	"claude_cache_write_tokens",
	"claude_cache_read_tokens",
	"claude_cost_usd",
)


def test_build_run_cost_telemetry_carries_claude_fields() -> None:
	log = "tokens used\n12,345\n" + _claude_result_log_line(0.0123, 10, 20, 30, 40)
	telemetry = build_run_cost_telemetry(log)

	assert telemetry["log_parsed"] is True
	assert telemetry["claude_calls"] == 1
	assert telemetry["claude_input_tokens"] == 10
	assert telemetry["claude_output_tokens"] == 20
	assert telemetry["claude_cache_write_tokens"] == 30
	assert telemetry["claude_cache_read_tokens"] == 40
	assert isinstance(telemetry["claude_cost_usd"], float)
	assert telemetry["claude_cost_usd"] == 0.0123
	assert telemetry["codex_tokens_used"] == 12345

	keys = list(telemetry)
	assert keys[0] == "codex_tokens_used"
	p99_index = keys.index("wall_clock_p99_ms")
	assert keys[p99_index + 1:p99_index + 1 + len(_CLAUDE_TELEMETRY_KEYS)] == list(_CLAUDE_TELEMETRY_KEYS)


def test_aggregate_run_cost_telemetry_sums_claude_fields() -> None:
	first = build_run_cost_telemetry(_claude_result_log_line(0.0123, 10, 20, 30, 40))
	second = build_run_cost_telemetry(_claude_result_log_line(0.0045, 1, 2, 3, 4))
	poisoned_infinite = dict(second, claude_cost_usd="Infinity")
	poisoned_negative = dict(second, claude_cost_usd=-1)

	aggregate = aggregate_run_cost_telemetry([
		{"cost_telemetry": first},
		{"cost_telemetry": second},
	])
	assert aggregate["runs_with_log_telemetry"] == 2
	assert aggregate["claude_calls"] == 2
	assert aggregate["claude_input_tokens"] == 11
	assert aggregate["claude_output_tokens"] == 22
	assert aggregate["claude_cache_write_tokens"] == 33
	assert aggregate["claude_cache_read_tokens"] == 44
	assert isinstance(aggregate["claude_cost_usd"], float)
	assert aggregate["claude_cost_usd"] == 0.0168

	with_poison = aggregate_run_cost_telemetry([
		{"cost_telemetry": first},
		{"cost_telemetry": poisoned_infinite},
		{"cost_telemetry": poisoned_negative},
	])
	assert with_poison["claude_calls"] == 3
	assert with_poison["claude_cost_usd"] == 0.0123


def test_run_cost_telemetry_without_claude_events_is_zero() -> None:
	telemetry = build_run_cost_telemetry("tokens used\n12,345")
	for key in _CLAUDE_TELEMETRY_KEYS[:-1]:
		assert telemetry[key] == 0
	assert isinstance(telemetry["claude_cost_usd"], float)
	assert telemetry["claude_cost_usd"] == 0.0

	aggregate = aggregate_run_cost_telemetry([{"cost_telemetry": telemetry}])
	for key in _CLAUDE_TELEMETRY_KEYS[:-1]:
		assert aggregate[key] == 0
	assert isinstance(aggregate["claude_cost_usd"], float)
	assert aggregate["claude_cost_usd"] == 0.0
	assert aggregate["cache_hit_rate"] is None

	legacy = aggregate_run_cost_telemetry([{"cost_telemetry": {"log_parsed": True, "codex_tokens_used": 5}}])
	assert legacy["claude_calls"] == 0
	assert legacy["claude_cost_usd"] == 0.0


_CACHE_COVERAGE_AVAILABLE_LINE = (
	"INFO: openrouter usage phase=review call=pass1 model=openai/gpt-5.4 "
	"cache_enabled=true cache_breakpoint_enabled=false cache_breakpoint_fallback_retry=false "
	"prompt_tokens=100 completion_tokens=25 total_tokens=125 "
	"cache_creation_input_tokens=30 cache_read_input_tokens=40"
)
_CACHE_COVERAGE_UNAVAILABLE_LINE = (
	"INFO: openrouter usage phase=review call=pass2 model=openai/gpt-5.4 "
	"cache_enabled=true cache_breakpoint_enabled=na cache_breakpoint_fallback_retry=na "
	"prompt_tokens=na completion_tokens=na total_tokens=na "
	"cache_creation_input_tokens=na cache_read_input_tokens=na usage_available=false"
)


def _cache_coverage_log(available: int, unavailable: int) -> str:
	lines = [_CACHE_COVERAGE_AVAILABLE_LINE] * available
	lines += [_CACHE_COVERAGE_UNAVAILABLE_LINE] * unavailable
	return "\n".join(lines)


def test_cache_hit_rate_usage_available_survives_one_unavailable_call() -> None:
	log = _cache_coverage_log(84, 1)
	parsed = parse_log(log)
	telemetry = build_run_cost_telemetry(log)
	aggregate = aggregate_run_cost_telemetry([{"cost_telemetry": telemetry}])
	expected_coverage = round(84 / 85, 6)
	for values in (parsed, telemetry, aggregate):
		assert values["cache_hit_rate"] is None
		assert values["cache_hit_rate_usage_available"] == 0.235294
		assert values["cache_hit_rate_usage_available"] == compute_cache_hit_rate_usage_available(values)
		assert values["cache_hit_rate_coverage"] == expected_coverage
		assert values["cache_hit_rate_coverage"] == 0.988235
	assert list(RUN_COST_TELEMETRY_FIELDS[-2:]) == [
		"cache_hit_rate_usage_available",
		"cache_hit_rate_coverage",
	]
	assert list(RUN_COST_TELEMETRY_FIELDS[-5:-2]) == [
		"or_usage_available_prompt_tokens",
		"or_usage_available_cache_write_tokens",
		"or_usage_available_cache_read_tokens",
	]
	assert RUN_COST_TELEMETRY_FIELDS[-6] == "claude_cost_usd"


def test_cache_hit_rate_usage_available_matches_strict_rate_when_all_available() -> None:
	log = _cache_coverage_log(3, 0)
	telemetry = build_run_cost_telemetry(log)
	assert telemetry["cache_hit_rate"] == 0.235294
	assert telemetry["cache_hit_rate_usage_available"] == telemetry["cache_hit_rate"]
	assert telemetry["cache_hit_rate_coverage"] == 1.0

	other = build_run_cost_telemetry(_cache_coverage_log(2, 0))
	aggregate = aggregate_run_cost_telemetry([
		{"cost_telemetry": telemetry},
		{"cost_telemetry": other},
	])
	assert aggregate["cache_hit_rate"] == 0.235294
	assert aggregate["cache_hit_rate_usage_available"] == aggregate["cache_hit_rate"]
	assert aggregate["cache_hit_rate_coverage"] == 1.0


def test_cache_hit_rate_new_fields_none_without_openrouter_calls() -> None:
	telemetry = build_run_cost_telemetry("tokens used\n12,345")
	assert telemetry["cache_hit_rate_usage_available"] is None
	assert telemetry["cache_hit_rate_coverage"] is None
	aggregate = aggregate_run_cost_telemetry([{"cost_telemetry": telemetry}])
	assert aggregate["cache_hit_rate_usage_available"] is None
	assert aggregate["cache_hit_rate_coverage"] is None

	legacy = aggregate_run_cost_telemetry([{"cost_telemetry": {"log_parsed": True, "codex_tokens_used": 5}}])
	assert legacy["cache_hit_rate_usage_available"] is None
	assert legacy["cache_hit_rate_coverage"] is None
	assert compute_cache_hit_rate_usage_available({}) is None
	assert compute_cache_hit_rate_coverage({}) is None


_CACHE_COVERAGE_PARTIAL_LINE = (
	"INFO: openrouter usage phase=review call=pass3 model=openai/gpt-5.4 "
	"cache_enabled=true cache_breakpoint_enabled=na cache_breakpoint_fallback_retry=na "
	"prompt_tokens=na completion_tokens=na total_tokens=na "
	"cache_creation_input_tokens=na cache_read_input_tokens=1000 "
	"usage_available=false usage_missing_reason=incomplete_fields"
)


def test_cache_hit_rate_usage_available_ignores_partial_usage_tokens() -> None:
	log = _cache_coverage_log(2, 0) + "\n" + _CACHE_COVERAGE_PARTIAL_LINE
	parsed = parse_log(log)
	telemetry = build_run_cost_telemetry(log)
	aggregate = aggregate_run_cost_telemetry([{"cost_telemetry": telemetry}])
	for values in (parsed, telemetry, aggregate):
		# The partial line still counts in the legacy totals...
		assert values["or_cache_read_tokens"] == 1080
		# ...but not in the usage-available totals the new rate reads.
		assert values["or_usage_available_cache_read_tokens"] == 80
		assert values["cache_hit_rate"] is None
		assert values["cache_hit_rate_usage_available"] == 0.235294
		assert values["cache_hit_rate_coverage"] == round(2 / 3, 6)


def test_cache_hit_rate_usage_available_legacy_telemetry_without_split() -> None:
	legacy = {
		"log_parsed": True,
		"or_prompt_tokens": 100,
		"or_cache_write_tokens": 30,
		"or_cache_read_tokens": 40,
		"or_usage_available_calls": 1,
		"or_usage_unavailable_calls": 0,
	}
	aggregate = aggregate_run_cost_telemetry([{"cost_telemetry": legacy}])
	assert aggregate["cache_hit_rate"] == 0.235294
	assert aggregate["cache_hit_rate_usage_available"] == aggregate["cache_hit_rate"]

	legacy_unavailable = dict(legacy, or_usage_unavailable_calls=1)
	aggregate = aggregate_run_cost_telemetry([{"cost_telemetry": legacy_unavailable}])
	assert aggregate["cache_hit_rate_usage_available"] is None
	assert aggregate["cache_hit_rate_coverage"] == 0.5


def test_cost_audit_main_json_emits_usage_available_cache_fields() -> None:
	import tempfile

	log = _cache_coverage_log(84, 1)
	run = {
		"databaseId": 101,
		"attempt": 1,
		"createdAt": "2026-11-30T00:00:00Z",
		"startedAt": "2026-11-30T00:00:00Z",
		"updatedAt": "2026-11-30T00:01:00Z",
		"conclusion": "success",
		"headBranch": "main",
		"status": "completed",
	}
	with tempfile.TemporaryDirectory() as tmp_dir:
		out_path = Path(tmp_dir) / "report.json"
		argv = ["cost_audit.py", "--workflows", "x.yml", "--json", str(out_path)]
		with patch.object(cost_audit, "list_runs", return_value=[run]), \
			patch.object(cost_audit, "gh", return_value=log), \
			patch.object(sys, "argv", argv), \
			contextlib.redirect_stdout(io.StringIO()) as stdout, \
			contextlib.redirect_stderr(io.StringIO()) as stderr:
			assert cost_audit.main() == 0
		payload = json.loads(out_path.read_text(encoding="utf-8"))

	summary = stdout.getvalue()
	assert "| cache_hit_rate_usage_available | cache_hit_rate_coverage |" in summary
	assert "| 23.5% | 98.8% |" in summary
	assert "cache_hit_usage_available=23.5% cache_hit_coverage=98.8%" in stderr.getvalue()

	per_workflow = payload["per_workflow"]["x.yml"]
	per_run = payload["per_run"][0]
	for values in (per_workflow, per_run):
		assert values["cache_hit_rate"] is None
		assert values["cache_hit_rate_usage_available"] == 0.235294
		assert values["cache_hit_rate_coverage"] == 0.988235


_FALLBACK_REASON_LONG = "a" * 40


def test_parse_log_buckets_semble_fallback_reasons() -> None:
	log = "\n".join([
		"SEMBLE_FALLBACK target=overflow reason=timeout ms=5000",
		"SEMBLE_FALLBACK target=overflow reason=lazy-bootstrap-failed ms=1",
		"SEMBLE_FALLBACK target=judge reason=disabled",
		"SEMBLE_FALLBACK target=judge reason=exit=1 some stderr tail",
		"SEMBLE_FALLBACK target=judge reason=$(bad)",
		f"SEMBLE_FALLBACK target=judge reason={_FALLBACK_REASON_LONG}",
	])

	parsed = parse_log(log)

	assert parsed["semble_fallback_reasons"] == {
		"timeout": 1,
		"lazy-bootstrap-failed": 1,
		"disabled": 1,
		"unknown": 2,
		_FALLBACK_REASON_LONG[:32]: 1,
	}
	assert isinstance(parsed["semble_fallback_reasons"], dict)
	assert parsed["semble_fallbacks_excluding_disabled"] == 5
	# Existing counters keep their meaning: disabled still counts as a fallback.
	assert parsed["semble_fallbacks"] == 6
	assert parsed["semble_runtime_fallbacks"] == 6
	assert parsed["semble_targets"] == {
		"overflow": {"fallbacks": 2, "runtime_fallbacks": 2},
		"judge": {"fallbacks": 4, "runtime_fallbacks": 4},
	}
	assert parse_log("tokens used\n1")["semble_fallback_reasons"] == {}
	assert parse_log("tokens used\n1")["semble_fallbacks_excluding_disabled"] == 0


def test_parse_log_semble_cause_disabled_is_excluded() -> None:
	# scripts/semble_helpers.sh emits a switched-off Semble as
	# reason=binary-unavailable cause=disabled (issue #11163).
	log = "\n".join([
		"SEMBLE_FALLBACK target=validate reason=binary-unavailable cause=disabled sources=0",
		"SEMBLE_FALLBACK target=validate reason=binary-unavailable cause=eager_not_ready sources=0",
		"SEMBLE_FALLBACK target=validate reason=binary-unavailable cause=prior_bootstrap_failed sources=0",
		"SEMBLE_FALLBACK target=validate reason=binary-unavailable sources=0",
	])

	parsed = parse_log(log)

	assert parsed["semble_fallbacks"] == 4
	assert parsed["semble_fallback_reasons"] == {"binary-unavailable": 4}
	assert parsed["semble_fallbacks_excluding_disabled"] == 3
	# The missing-cause line adds nothing to the per-cause map.
	assert parsed["semble_fallback_causes"] == {
		"disabled": 1,
		"eager_not_ready": 1,
		"prior_bootstrap_failed": 1,
	}


def test_parse_log_caps_semble_fallback_reason_keys() -> None:
	log = "\n".join(
		f"SEMBLE_FALLBACK target=overflow reason=reason-{i:02d}" for i in range(40)
	)

	reasons = parse_log(log)["semble_fallback_reasons"]

	assert len(reasons) == cost_audit.FALLBACK_REASON_KEY_CAP == 32
	assert reasons["other"] == 9
	assert sum(reasons.values()) == 40
	assert "reason-00" in reasons and "reason-30" in reasons
	assert "reason-31" not in reasons


def test_cost_audit_main_json_aggregates_fallback_reasons_across_runs() -> None:
	import tempfile

	first_log = "\n".join([
		"SEMBLE_FALLBACK target=overflow reason=timeout",
		"SEMBLE_FALLBACK target=overflow reason=disabled",
		"SERENA_FALLBACK target=validate reason=disabled",
	])
	second_log = "\n".join([
		"SEMBLE_FALLBACK target=overflow reason=timeout",
		"SEMBLE_FALLBACK target=overflow reason=exit=9 stderr tail",
		"SERENA_FALLBACK target=validate reason=setup-failure",
		"SERENA_FALLBACK target=validate reason=disabled",
	])
	runs = [
		{
			"databaseId": run_id,
			"attempt": 1,
			"createdAt": "2026-12-11T00:00:00Z",
			"startedAt": "2026-12-11T00:00:00Z",
			"updatedAt": "2026-12-11T00:01:00Z",
			"conclusion": "success",
			"headBranch": "main",
			"status": "completed",
		}
		for run_id in (201, 202)
	]
	with tempfile.TemporaryDirectory() as tmp_dir:
		out_path = Path(tmp_dir) / "report.json"
		argv = ["cost_audit.py", "--workflows", "x.yml", "--json", str(out_path)]
		with patch.object(cost_audit, "list_runs", return_value=runs), \
			patch.object(cost_audit, "gh", side_effect=[first_log, second_log]), \
			patch.object(sys, "argv", argv), \
			contextlib.redirect_stdout(io.StringIO()), \
			contextlib.redirect_stderr(io.StringIO()):
			assert cost_audit.main() == 0
		payload = json.loads(out_path.read_text(encoding="utf-8"))

	per_workflow = payload["per_workflow"]["x.yml"]
	assert per_workflow["semble_fallback_reasons"] == {"timeout": 2, "disabled": 1, "unknown": 1}
	assert per_workflow["serena_fallback_reasons"] == {"disabled": 2, "setup-failure": 1}
	assert per_workflow["semble_fallbacks"] == 4
	assert per_workflow["semble_fallbacks_excluding_disabled"] == 3
	assert per_workflow["serena_fallbacks"] == 3
	assert per_workflow["serena_fallbacks_excluding_disabled"] == 1

	first_run, second_run = payload["per_run"]
	assert first_run["semble_fallback_reasons"] == {"timeout": 1, "disabled": 1}
	assert first_run["serena_fallback_reasons"] == {"disabled": 1}
	assert first_run["semble_fallbacks_excluding_disabled"] == 1
	assert first_run["serena_fallbacks_excluding_disabled"] == 0
	assert second_run["semble_fallback_reasons"] == {"timeout": 1, "unknown": 1}
	assert second_run["serena_fallback_reasons"] == {"setup-failure": 1, "disabled": 1}
	assert second_run["semble_fallbacks_excluding_disabled"] == 2
	assert second_run["serena_fallbacks_excluding_disabled"] == 1


def test_main_fallback_reason_merge_keeps_key_cap_across_runs() -> None:
	bucket: dict = {}
	for i in range(40):
		cost_audit._bump_fallback_reason(bucket, f"reason-{i:02d}", 2)
	assert len(bucket) == 32
	assert bucket["other"] == 18
	assert sum(bucket.values()) == 80


# ---------- semble_fallback_reasons on run rows (Refs #11742) --------------


def test_run_cost_telemetry_carries_semble_fallback_reasons() -> None:
	log = "\n".join([
		"SEMBLE_FALLBACK target=implement-context reason=timeout ms=5000",
		"SEMBLE_FALLBACK target=implement-context reason=timeout ms=5000",
		"SEMBLE_FALLBACK target=implement-context reason=binary-unavailable ms=1",
		"SEMBLE_FALLBACK target=implement-context reason=exit=1 tail ms=3",
	])
	telemetry = build_run_cost_telemetry(log)
	assert telemetry["semble_runtime_fallbacks"] == 4
	assert telemetry["semble_fallback_reasons"] == {"timeout": 2, "binary-unavailable": 1, "unknown": 1}
	assert telemetry["log_parsed"] is True
	# The tuple is unchanged and still leads the telemetry dict in order.
	assert list(telemetry)[:len(RUN_COST_TELEMETRY_FIELDS)] == list(RUN_COST_TELEMETRY_FIELDS)
	assert list(RUN_COST_TELEMETRY_FIELDS[-2:]) == ["cache_hit_rate_usage_available", "cache_hit_rate_coverage"]
	assert RUN_COST_TELEMETRY_FIELDS[-6] == "claude_cost_usd"
	aggregate = aggregate_run_cost_telemetry([{"cost_telemetry": telemetry}])
	assert aggregate["semble_fallbacks"] == 4
	assert json.loads(json.dumps(telemetry))["semble_fallback_reasons"] == telemetry["semble_fallback_reasons"]

	quiet = build_run_cost_telemetry("tokens used\n12,345")
	assert quiet["semble_fallback_reasons"] == {}


def test_sanitize_semble_fallback_reasons_drops_forged_entries() -> None:
	forged = {
		"timeout": 2,
		"$(bad)": 1,
		"a b": 1,
		"x" * 33: 1,
		"x" * 32: 3,
		7: 1,
		"negative": -1,
		"float": 1.5,
		"string": "3",
		"true": True,
		"false": False,
		"none": None,
		"line\nbreak": 1,
		"huge": 10**12,
		"unknown": 0,
		"other": 4,
	}
	snapshot = dict(forged)
	result = sanitize_semble_fallback_reasons(forged)
	assert result == {
		"timeout": 2,
		"x" * 32: 3,
		"huge": cost_audit.SEMBLE_FALLBACK_REASON_COUNT_MAX,
		"unknown": 0,
		"other": 4,
	}
	assert forged == snapshot
	assert result is not forged
	for bad in (None, [], ["timeout"], "timeout=1", 5, True):
		assert sanitize_semble_fallback_reasons(bad) == {}
	valid = {"timeout": 1}
	copied = sanitize_semble_fallback_reasons(valid)
	assert copied == valid and copied is not valid


def test_sanitize_semble_fallback_reasons_caps_keys() -> None:
	many = {f"reason-{index:02d}": index for index in range(40)}
	result = sanitize_semble_fallback_reasons(many)
	assert len(result) == cost_audit.FALLBACK_REASON_KEY_CAP
	assert list(result) == list(many)[:cost_audit.FALLBACK_REASON_KEY_CAP]


def test_build_run_cost_telemetry_carries_fallback_reason_maps() -> None:
	log = (
		"SEMBLE_FALLBACK target=implement reason=timeout\n"
		"SEMBLE_FALLBACK target=implement reason=timeout\n"
		"SERENA_FALLBACK target=implement reason=disabled\n"
	)
	parsed = parse_log(log)
	telemetry = build_run_cost_telemetry(log)
	assert telemetry["semble_fallback_reasons"] == {"timeout": 2}
	assert telemetry["serena_fallback_reasons"] == {"disabled": 1}
	assert telemetry["semble_fallback_reasons"] == parsed["semble_fallback_reasons"]
	assert telemetry["serena_fallback_reasons"] == parsed["serena_fallback_reasons"]

	# The row holds copies, not parse_log's objects.
	with patch.object(cost_audit, "parse_log", return_value=parsed):
		patched = build_run_cost_telemetry(log)
	assert patched["semble_fallback_reasons"] is not parsed["semble_fallback_reasons"]
	assert patched["serena_fallback_reasons"] is not parsed["serena_fallback_reasons"]
	patched["semble_fallback_reasons"]["timeout"] = 99
	assert parsed["semble_fallback_reasons"] == {"timeout": 2}

	empty = build_run_cost_telemetry("tokens used\n12,345\n")
	assert empty["semble_fallback_reasons"] == {}
	assert empty["serena_fallback_reasons"] == {}


def test_aggregate_run_cost_telemetry_sums_fallback_reason_maps() -> None:
	for name in ("semble_fallback_reasons", "serena_fallback_reasons"):
		assert name in RUN_COST_TELEMETRY_FIELDS
		assert name not in cost_audit.AGGREGATABLE_COST_FIELDS

	first = build_run_cost_telemetry(
		"SEMBLE_FALLBACK target=implement reason=timeout\n"
		"SEMBLE_FALLBACK target=implement reason=disabled\n"
		"SERENA_FALLBACK target=implement reason=disabled\n"
	)
	second = build_run_cost_telemetry(
		"SEMBLE_FALLBACK target=implement reason=timeout\n"
		"SERENA_FALLBACK target=implement reason=setup-failure\n"
	)
	legacy = {"log_parsed": True, "semble_fallbacks": 3}
	wrong_types = {
		"log_parsed": True,
		"semble_fallback_reasons": ["timeout", 5],
		"serena_fallback_reasons": "disabled",
	}
	malformed_entries = {
		"log_parsed": True,
		"semble_fallback_reasons": {
			1: 5,
			"bool-value": True,
			"negative": -4,
			"string-count": "3",
			"float-count": 2.0,
			"none-count": None,
		},
		"serena_fallback_reasons": {"disabled": 2, "negative": -1},
	}
	first_snapshot = json.loads(json.dumps(first))
	aggregate = aggregate_run_cost_telemetry([
		{"cost_telemetry": first},
		{"cost_telemetry": second},
		{"cost_telemetry": legacy},
		{"cost_telemetry": wrong_types},
		{"cost_telemetry": malformed_entries},
	])
	assert aggregate["runs_with_log_telemetry"] == 5
	assert aggregate["semble_fallback_reasons"] == {"timeout": 2, "disabled": 1}
	assert aggregate["serena_fallback_reasons"] == {"disabled": 3, "setup-failure": 1}

	# The aggregate shares no state with the input rows.
	aggregate["semble_fallback_reasons"]["timeout"] = 1000
	aggregate["serena_fallback_reasons"].clear()
	assert json.loads(json.dumps(first)) == first_snapshot
	assert malformed_entries["serena_fallback_reasons"] == {"disabled": 2, "negative": -1}

	# Keys follow parse_log's reason-class rules: outside the charset is
	# skipped, longer than FALLBACK_REASON_MAX_LEN is truncated.
	long_key = "x" * (cost_audit.FALLBACK_REASON_MAX_LEN + 8)
	key_rules = aggregate_run_cost_telemetry([
		{
			"cost_telemetry": {
				"log_parsed": True,
				"semble_fallback_reasons": {
					"bad\nkey": 1,
					"": 1,
					"has space": 1,
					long_key: 2,
					"timeout": 1,
				},
			}
		}
	])["semble_fallback_reasons"]
	assert key_rules == {long_key[:cost_audit.FALLBACK_REASON_MAX_LEN]: 2, "timeout": 1}

	# 40 distinct keys cap at 32, overflow spills into "other", totals kept.
	wide_rows = [
		{
			"cost_telemetry": {
				"log_parsed": True,
				"semble_fallback_reasons": {f"reason-{i:02d}": 1 for i in range(start, start + 20)},
			}
		}
		for start in (0, 20)
	]
	capped = aggregate_run_cost_telemetry(wide_rows)["semble_fallback_reasons"]
	assert len(capped) == 32
	assert capped["other"] == 9
	assert sum(capped.values()) == 40

	empty = aggregate_run_cost_telemetry([])
	assert empty["semble_fallback_reasons"] == {}
	assert empty["serena_fallback_reasons"] == {}


# ---------- semble_fallback_causes (Refs #11898) ---------------------------


def test_parse_log_counts_semble_binary_unavailable_causes() -> None:
	long_cause = "c" * 40
	log = "\n".join([
		"SEMBLE_FALLBACK target=implement reason=binary-unavailable cause=eager_not_ready sources=0",
		"SEMBLE_FALLBACK target=implement reason=binary-unavailable cause=eager_not_ready sources=0",
		"SEMBLE_FALLBACK target=implement reason=binary-unavailable cause=prior_bootstrap_failed",
		"SEMBLE_FALLBACK target=implement reason=binary-unavailable cause=disabled",
		"SEMBLE_FALLBACK target=implement reason=binary-unavailable cause=$(bad)",
		f"SEMBLE_FALLBACK target=implement reason=binary-unavailable cause={long_cause}",
		"SEMBLE_FALLBACK target=implement reason=binary-unavailable sources=0",
		"SEMBLE_FALLBACK target=implement reason=binary-unavailable cause= sources=0",
		"SEMBLE_FALLBACK target=implement context=contract-test reason=binary-unavailable cause=eager_not_ready",
		"SEMBLE_FALLBACK target=implement reason=timeout cause=eager_not_ready",
	])

	parsed = parse_log(log)

	assert parsed["semble_fallback_causes"] == {
		"eager_not_ready": 2,
		"prior_bootstrap_failed": 1,
		"disabled": 1,
		"unknown": 1,
		long_cause[:32]: 1,
	}
	assert isinstance(parsed["semble_fallback_causes"], dict)
	# The reason map keeps plain reason keys only.
	assert parsed["semble_fallback_reasons"] == {
		"binary-unavailable": 8,
		"contract-test": 1,
		"timeout": 1,
	}
	assert not any(":" in key for key in parsed["semble_fallback_reasons"])
	assert parsed["semble_fallbacks"] == 10
	assert parsed["semble_fallbacks_excluding_disabled"] == 8
	assert parse_log("tokens used\n1")["semble_fallback_causes"] == {}


def test_parse_log_caps_semble_fallback_cause_keys() -> None:
	log = "\n".join(
		f"SEMBLE_FALLBACK target=overflow reason=binary-unavailable cause=cause-{i:02d}" for i in range(40)
	)

	causes = parse_log(log)["semble_fallback_causes"]

	assert len(causes) == cost_audit.FALLBACK_REASON_KEY_CAP == 32
	assert causes["other"] == 9
	assert sum(causes.values()) == 40
	assert "cause-00" in causes and "cause-30" in causes
	assert "cause-31" not in causes


def test_cost_audit_main_json_aggregates_fallback_causes_across_runs() -> None:
	import tempfile

	first_log = "\n".join([
		"SEMBLE_FALLBACK target=implement reason=binary-unavailable cause=eager_not_ready",
		"SEMBLE_FALLBACK target=implement reason=binary-unavailable cause=disabled",
		"SEMBLE_FALLBACK target=implement reason=timeout cause=eager_not_ready",
	])
	second_log = "\n".join([
		"SEMBLE_FALLBACK target=implement reason=binary-unavailable cause=eager_not_ready",
		"SEMBLE_FALLBACK target=implement reason=binary-unavailable cause=prior_bootstrap_failed",
		"SEMBLE_FALLBACK target=implement context=contract-test reason=binary-unavailable cause=disabled",
	])
	runs = [
		{
			"databaseId": run_id,
			"attempt": 1,
			"createdAt": "2026-12-11T00:00:00Z",
			"startedAt": "2026-12-11T00:00:00Z",
			"updatedAt": "2026-12-11T00:01:00Z",
			"conclusion": "success",
			"headBranch": "main",
			"status": "completed",
		}
		for run_id in (301, 302)
	]
	stdout = io.StringIO()
	with tempfile.TemporaryDirectory() as tmp_dir:
		out_path = Path(tmp_dir) / "report.json"
		argv = ["cost_audit.py", "--workflows", "x.yml", "--json", str(out_path)]
		with patch.object(cost_audit, "list_runs", return_value=runs), \
			patch.object(cost_audit, "gh", side_effect=[first_log, second_log]), \
			patch.object(sys, "argv", argv), \
			contextlib.redirect_stdout(stdout), \
			contextlib.redirect_stderr(io.StringIO()):
			assert cost_audit.main() == 0
		payload = json.loads(out_path.read_text(encoding="utf-8"))

	per_workflow = payload["per_workflow"]["x.yml"]
	assert per_workflow["semble_fallback_causes"] == {
		"eager_not_ready": 2,
		"disabled": 1,
		"prior_bootstrap_failed": 1,
	}
	assert per_workflow["semble_fallback_reasons"] == {
		"binary-unavailable": 4,
		"timeout": 1,
		"contract-test": 1,
	}
	first_run, second_run = payload["per_run"]
	assert first_run["semble_fallback_causes"] == {"eager_not_ready": 1, "disabled": 1}
	assert second_run["semble_fallback_causes"] == {"eager_not_ready": 1, "prior_bootstrap_failed": 1}
	assert (
		"- `x.yml` binary-unavailable causes: eager_not_ready=2, disabled=1, prior_bootstrap_failed=1"
		in stdout.getvalue()
	)


def test_cost_audit_main_prints_no_cause_line_without_causes() -> None:
	import tempfile

	runs = [{"databaseId": 401, "attempt": 1, "createdAt": "2026-12-11T00:00:00Z"}]
	stdout = io.StringIO()
	with tempfile.TemporaryDirectory() as tmp_dir:
		out_path = Path(tmp_dir) / "report.json"
		argv = ["cost_audit.py", "--workflows", "x.yml", "--json", str(out_path)]
		with patch.object(cost_audit, "list_runs", return_value=runs), \
			patch.object(cost_audit, "gh", side_effect=["SEMBLE_FALLBACK target=t reason=timeout"]), \
			patch.object(sys, "argv", argv), \
			contextlib.redirect_stdout(stdout), \
			contextlib.redirect_stderr(io.StringIO()):
			assert cost_audit.main() == 0
		payload = json.loads(out_path.read_text(encoding="utf-8"))
	assert payload["per_workflow"]["x.yml"]["semble_fallback_causes"] == {}
	assert "binary-unavailable causes" not in stdout.getvalue()


def test_run_cost_telemetry_and_aggregate_carry_semble_fallback_causes() -> None:
	assert "semble_fallback_causes" in RUN_COST_TELEMETRY_FIELDS
	assert "semble_fallback_causes" in cost_audit.FALLBACK_REASON_MAP_FIELDS
	assert "semble_fallback_causes" not in cost_audit.AGGREGATABLE_COST_FIELDS

	first = build_run_cost_telemetry(
		"SEMBLE_FALLBACK target=implement reason=binary-unavailable cause=eager_not_ready\n"
		"SEMBLE_FALLBACK target=implement reason=binary-unavailable cause=disabled\n"
	)
	second = build_run_cost_telemetry(
		"SEMBLE_FALLBACK target=implement reason=binary-unavailable cause=eager_not_ready\n"
	)
	assert first["semble_fallback_causes"] == {"eager_not_ready": 1, "disabled": 1}
	assert json.loads(json.dumps(first))["semble_fallback_causes"] == first["semble_fallback_causes"]
	assert build_run_cost_telemetry("tokens used\n1")["semble_fallback_causes"] == {}

	legacy = {"log_parsed": True, "semble_fallbacks": 2}
	forged = {
		"log_parsed": True,
		"semble_fallback_causes": {"$(bad)": 3, "neg": -1, "flag": True, "eager_not_ready": 4},
	}
	wrong_type = {"log_parsed": True, "semble_fallback_causes": ["eager_not_ready", 5]}
	first_snapshot = json.loads(json.dumps(first))
	aggregate = aggregate_run_cost_telemetry([
		{"cost_telemetry": first},
		{"cost_telemetry": second},
		{"cost_telemetry": legacy},
		{"cost_telemetry": forged},
		{"cost_telemetry": wrong_type},
	])
	assert aggregate["semble_fallback_causes"] == {"eager_not_ready": 6, "disabled": 1}
	aggregate["semble_fallback_causes"].clear()
	assert json.loads(json.dumps(first)) == first_snapshot

	wide_rows = [
		{
			"cost_telemetry": {
				"log_parsed": True,
				"semble_fallback_causes": {f"cause-{i:02d}": 1 for i in range(start, start + 20)},
			}
		}
		for start in (0, 20)
	]
	capped = aggregate_run_cost_telemetry(wide_rows)["semble_fallback_causes"]
	assert len(capped) == 32
	assert capped["other"] == 9
	assert sum(capped.values()) == 40
	assert aggregate_run_cost_telemetry([])["semble_fallback_causes"] == {}


# ---------- semble_fallback_targets on run rows (Refs #12002) --------------


def test_run_cost_telemetry_carries_semble_fallback_targets() -> None:
	log = "\n".join([
		"SEMBLE_FALLBACK target=implement-repair-context reason=binary-unavailable cause=eager_not_ready",
		"SEMBLE_FALLBACK target=implement-repair-context reason=timeout ms=5000",
		"SEMBLE_FALLBACK target=implement-diagnose-context reason=binary-unavailable",
		"SEMBLE_FALLBACK target=reviewer-context reason=timeout context=contract-test ms=5000",
		"SEMBLE_QUERY target=judge chunks=2 bytes=100 ms=5",
	])
	parsed = parse_log(log)
	assert parsed["semble_fallback_targets"] == {
		"implement-repair-context": 2,
		"implement-diagnose-context": 1,
	}
	telemetry = build_run_cost_telemetry(log)
	assert telemetry["semble_fallback_targets"] == {
		"implement-repair-context": 2,
		"implement-diagnose-context": 1,
	}
	assert "reviewer-context" not in telemetry["semble_fallback_targets"]
	assert "judge" not in telemetry["semble_fallback_targets"]
	assert json.loads(json.dumps(telemetry))["semble_fallback_targets"] == telemetry["semble_fallback_targets"]

	fields = list(RUN_COST_TELEMETRY_FIELDS)
	assert "semble_fallback_targets" in fields
	assert fields.index("semble_fallback_targets") < fields.index("wall_clock_p99_ms")
	assert "semble_fallback_targets" not in cost_audit.AGGREGATABLE_COST_FIELDS
	assert "semble_fallback_targets" not in cost_audit.FALLBACK_REASON_MAP_FIELDS
	assert list(RUN_COST_TELEMETRY_FIELDS[-2:]) == ["cache_hit_rate_usage_available", "cache_hit_rate_coverage"]
	assert RUN_COST_TELEMETRY_FIELDS[-6] == "claude_cost_usd"
	assert list(telemetry)[:len(RUN_COST_TELEMETRY_FIELDS)] == list(RUN_COST_TELEMETRY_FIELDS)

	aggregate = aggregate_run_cost_telemetry([{"cost_telemetry": telemetry}])
	assert "semble_fallback_targets" not in aggregate
	assert aggregate["semble_runtime_fallbacks"] == 3

	assert build_run_cost_telemetry("tokens used\n1")["semble_fallback_targets"] == {}
	contract_only = build_run_cost_telemetry(
		"SEMBLE_FALLBACK target=reviewer-context reason=timeout context=contract-test ms=5000"
	)
	assert contract_only["semble_fallback_targets"] == {}
	# A fallback line without target= is not a valid SEMBLE_FALLBACK event, so it adds nothing.
	assert parse_log("SEMBLE_FALLBACK reason=timeout")["semble_fallback_targets"] == {}


def test_sanitize_semble_fallback_targets_drops_forged_entries() -> None:
	forged = {
		"implement-context": 2,
		"Upper": 1,
		"$(rm -rf /)": 1,
		"../x": 1,
		"a b": 1,
		"-leading": 1,
		"trailing-": 1,
		"reviewer--context": 1,
		"under_score": 1,
		"x" * 65: 1,
		"x" * 64: 3,
		7: 1,
		"negative": -1,
		"zero": 0,
		"float": 1.5,
		"string": "3",
		"flag": True,
		"none": None,
		"huge": 10**12,
		"unknown": 4,
	}
	snapshot = dict(forged)
	result = sanitize_semble_fallback_targets(forged)
	assert result == {
		"implement-context": 2,
		"x" * 64: 3,
		"huge": cost_audit.SEMBLE_FALLBACK_REASON_COUNT_MAX,
		"unknown": 4,
	}
	assert forged == snapshot
	assert result is not forged
	for bad in (None, [], ["implement"], "implement=1", 5, True):
		assert sanitize_semble_fallback_targets(bad) == {}

	many = {f"target-{index:02d}": index + 1 for index in range(40)}
	capped = sanitize_semble_fallback_targets(many)
	assert len(capped) == cost_audit.FALLBACK_REASON_KEY_CAP
	assert list(capped) == list(many)[:cost_audit.FALLBACK_REASON_KEY_CAP]



def test_parse_log_counts_semble_bootstrap_failed_stages() -> None:
	log = "\n".join([
		# Helper bootstrap line and its paired fallback carry the same stage: counted once.
		"SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=5 index_ms=0 reason=lazy-bootstrap-failed stage=install_unavailable run=9-1",
		"SEMBLE_FALLBACK target=reviewer-context reason=lazy-bootstrap-failed stage=install_unavailable run=9-1 sources=0",
		# Fallback-only lock timeout (no bootstrap line is printed for it).
		"SEMBLE_FALLBACK target=reviewer-context reason=lazy-bootstrap-failed stage=lock_timeout sources=0",
		# Builder printed its own unstaged line; the helper fallback carries the stage.
		"SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=1 index_ms=2",
		"SEMBLE_FALLBACK target=reviewer-context reason=lazy-bootstrap-failed stage=build_failed sources=0",
		# Stage token outside the allowlist becomes unknown.
		"SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=0 index_ms=0 reason=lazy-bootstrap-failed stage=$(rm",
		"SEMBLE_FALLBACK target=reviewer-context reason=lazy-bootstrap-failed stage=Weird_Stage sources=0",
		# Contract-test lines are ignored for both sources.
		"SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=0 index_ms=0 reason=lazy-bootstrap-failed stage=deadline context=contract-test",
		"SEMBLE_FALLBACK target=reviewer-context reason=lazy-bootstrap-failed stage=deadline context=contract-test",
		# A ready bootstrap line never counts, even with a stage field.
		"SEMBLE_BOOTSTRAP mode=lazy state=ready install_ms=0 index_ms=0 stage=index_empty",
		# A non-bootstrap fallback reason with a stage field never counts.
		"SEMBLE_FALLBACK target=reviewer-context reason=timeout stage=wrapper_missing ms=5000",
		# Echo line from another run is dropped by the run_key filter.
		"SEMBLE_FALLBACK target=reviewer-context reason=lazy-bootstrap-failed stage=install_missing run=8-1",
	])
	parsed = parse_log(log, run_key="9-1")
	assert parsed["semble_bootstrap_failed_stages"] == {
		"install_unavailable": 1,
		"unknown": 1,
		"lock_timeout": 1,
		"build_failed": 1,
	}
	assert parsed["semble_echo_lines_dropped"] == 1

	two_failures = "\n".join([
		"SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=0 index_ms=0 reason=lazy-bootstrap-failed stage=deadline",
		"SEMBLE_FALLBACK target=a reason=lazy-bootstrap-failed stage=deadline",
		"SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=0 index_ms=0 reason=lazy-bootstrap-failed stage=deadline",
		"SEMBLE_FALLBACK target=b reason=lazy-bootstrap-failed stage=deadline",
	])
	assert parse_log(two_failures)["semble_bootstrap_failed_stages"] == {"deadline": 2}


def test_parse_log_legacy_semble_bootstrap_lines_without_stage() -> None:
	legacy = "\n".join([
		"SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=5 index_ms=0 reason=lazy-bootstrap-failed",
		"SEMBLE_FALLBACK target=reviewer-context reason=lazy-bootstrap-failed sources=0",
		"SEMBLE_FALLBACK target=reviewer-context reason=lazy-bootstrap-failed stage=",
	])
	parsed = parse_log(legacy)
	assert parsed["semble_bootstrap_failed_stages"] == {}
	assert parsed["semble_bootstraps_failed"] == 1
	assert build_run_cost_telemetry(legacy)["semble_bootstrap_failed_stages"] == {}
	assert build_run_cost_telemetry("tokens used\n1")["semble_bootstrap_failed_stages"] == {}


def test_run_cost_telemetry_carries_semble_bootstrap_failed_stages() -> None:
	log = "\n".join([
		"SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=5 index_ms=0 reason=lazy-bootstrap-failed stage=install_timeout",
		"SEMBLE_FALLBACK target=reviewer-context reason=lazy-bootstrap-failed stage=install_timeout sources=0",
	])
	telemetry = build_run_cost_telemetry(log)
	assert telemetry["semble_bootstrap_failed_stages"] == {"install_timeout": 1}
	assert json.loads(json.dumps(telemetry))["semble_bootstrap_failed_stages"] == {"install_timeout": 1}

	fields = list(RUN_COST_TELEMETRY_FIELDS)
	assert fields.index("semble_bootstrap_failed_stages") == fields.index("semble_fallback_targets") + 1
	assert fields.index("semble_bootstrap_failed_stages") < fields.index("wall_clock_p99_ms")
	assert "semble_bootstrap_failed_stages" not in cost_audit.AGGREGATABLE_COST_FIELDS
	assert "semble_bootstrap_failed_stages" not in cost_audit.FALLBACK_REASON_MAP_FIELDS
	assert RUN_COST_TELEMETRY_FIELDS[-6] == "claude_cost_usd"
	assert list(telemetry)[:len(RUN_COST_TELEMETRY_FIELDS)] == list(RUN_COST_TELEMETRY_FIELDS)

	aggregate = aggregate_run_cost_telemetry([{"cost_telemetry": telemetry}])
	assert "semble_bootstrap_failed_stages" not in aggregate
	assert aggregate["semble_bootstraps_failed"] == 1


def test_sanitize_semble_bootstrap_failed_stages_drops_forged_entries() -> None:
	forged = {
		"lock_timeout": 2,
		"$(rm -rf /)": 1,
		"__proto__": 9,
		"Lock_Timeout": 1,
		"build-failed": 1,
		7: 1,
		"install_failed": -1,
		"deadline": 0,
		"index_empty": 1.5,
		"wrapper_missing": "3",
		"build_failed": True,
		"install_missing": None,
		"state_write_failed": 10**12,
		"unknown": 4,
	}
	snapshot = dict(forged)
	result = sanitize_semble_bootstrap_failed_stages(forged)
	assert result == {
		"lock_timeout": 2,
		"state_write_failed": cost_audit.SEMBLE_FALLBACK_REASON_COUNT_MAX,
		"unknown": 4,
	}
	assert forged == snapshot
	assert result is not forged
	for bad in (None, [], ["deadline"], "deadline=1", 5, True):
		assert sanitize_semble_bootstrap_failed_stages(bad) == {}
	every_stage = {stage: 1 for stage in sorted(cost_audit.SEMBLE_BOOTSTRAP_FAILED_STAGES)}
	assert sanitize_semble_bootstrap_failed_stages(every_stage) == every_stage
	assert len(cost_audit.SEMBLE_BOOTSTRAP_FAILED_STAGES) == 12


def test_parse_log_counts_semble_bootstrap_install_details() -> None:
	log = "\n".join([
		"SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=5 index_ms=0 reason=lazy-bootstrap-failed stage=install_unavailable install_detail=pip_failed run=9-1",
		"SEMBLE_FALLBACK target=reviewer-context reason=lazy-bootstrap-failed stage=install_unavailable run=9-1 sources=0",
		"SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=5 index_ms=0 reason=lazy-bootstrap-failed stage=install_unavailable install_detail=pip_failed",
		"SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=5 index_ms=0 reason=lazy-bootstrap-failed stage=install_unavailable install_detail=pin_mismatch",
		# A value outside the allowlist becomes other.
		"SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=0 index_ms=0 reason=lazy-bootstrap-failed stage=install_unavailable install_detail=$(rm",
		# Legacy line without the field: counted as a stage, not as a detail.
		"SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=0 index_ms=0 reason=lazy-bootstrap-failed stage=install_unavailable",
		# Contract-test lines are ignored.
		"SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=0 index_ms=0 reason=lazy-bootstrap-failed stage=install_unavailable install_detail=neutral_cwd context=contract-test",
		# Ready lines, other stages and fallback lines never count a detail.
		"SEMBLE_BOOTSTRAP mode=lazy state=ready install_ms=0 index_ms=0 stage=install_unavailable install_detail=mktemp_failed",
		"SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=0 index_ms=0 reason=lazy-bootstrap-failed stage=install_failed install_detail=python_missing",
		"SEMBLE_FALLBACK target=reviewer-context reason=lazy-bootstrap-failed stage=install_unavailable install_detail=python_missing sources=0",
		# Echo line from another run is dropped by the run_key filter.
		"SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=0 index_ms=0 reason=lazy-bootstrap-failed stage=install_unavailable install_detail=neutral_cwd run=8-1",
	])
	parsed = parse_log(log, run_key="9-1")
	assert parsed["semble_bootstrap_install_details"] == {
		"pip_failed": 2,
		"pin_mismatch": 1,
		"other": 1,
	}
	# The trailing field does not change the stage= value the stage parser reads.
	assert parsed["semble_bootstrap_failed_stages"]["install_unavailable"] == 5
	assert parsed["semble_bootstrap_failed_stages"]["install_failed"] == 1
	for token in ("neutral_cwd", "python_missing", "mktemp_failed", "pip_failed", "pin_mismatch", "other"):
		line = f"SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=0 index_ms=0 reason=lazy-bootstrap-failed stage=install_unavailable install_detail={token}"
		assert parse_log(line)["semble_bootstrap_install_details"] == {token: 1}
		assert parse_log(line)["semble_bootstrap_failed_stages"] == {"install_unavailable": 1}


def test_parse_log_legacy_lines_give_empty_install_details() -> None:
	legacy = "SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=5 index_ms=0 reason=lazy-bootstrap-failed stage=install_unavailable"
	assert parse_log(legacy)["semble_bootstrap_install_details"] == {}
	assert build_run_cost_telemetry(legacy)["semble_bootstrap_install_details"] == {}
	assert build_run_cost_telemetry("tokens used\n1")["semble_bootstrap_install_details"] == {}


def test_run_cost_telemetry_carries_semble_bootstrap_install_details() -> None:
	log = "SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=5 index_ms=0 reason=lazy-bootstrap-failed stage=install_unavailable install_detail=python_missing"
	telemetry = build_run_cost_telemetry(log)
	assert telemetry["semble_bootstrap_install_details"] == {"python_missing": 1}
	assert json.loads(json.dumps(telemetry))["semble_bootstrap_install_details"] == {"python_missing": 1}

	fields = list(RUN_COST_TELEMETRY_FIELDS)
	assert fields.index("semble_bootstrap_install_details") == fields.index("semble_bootstrap_failed_stages") + 1
	assert fields.index("semble_bootstrap_install_details") < fields.index("wall_clock_p99_ms")
	assert "semble_bootstrap_install_details" not in cost_audit.AGGREGATABLE_COST_FIELDS
	assert "semble_bootstrap_install_details" not in cost_audit.FALLBACK_REASON_MAP_FIELDS
	assert RUN_COST_TELEMETRY_FIELDS[-6] == "claude_cost_usd"
	assert list(telemetry)[:len(RUN_COST_TELEMETRY_FIELDS)] == list(RUN_COST_TELEMETRY_FIELDS)

	aggregate = aggregate_run_cost_telemetry([{"cost_telemetry": telemetry}])
	assert "semble_bootstrap_install_details" not in aggregate


def test_sanitize_semble_bootstrap_install_details_drops_forged_entries() -> None:
	forged = {
		"pip_failed": 2,
		"$(rm -rf /)": 1,
		"Pip_Failed": 1,
		"pin-mismatch": 1,
		7: 1,
		"neutral_cwd": -1,
		"python_missing": 0,
		"mktemp_failed": 1.5,
		"pin_mismatch": True,
		"other": 10**12,
	}
	snapshot = dict(forged)
	result = sanitize_semble_bootstrap_install_details(forged)
	assert result == {"pip_failed": 2, "other": cost_audit.SEMBLE_FALLBACK_REASON_COUNT_MAX}
	assert forged == snapshot
	assert result is not forged
	for bad in (None, [], ["pip_failed"], "pip_failed=1", 5, True):
		assert sanitize_semble_bootstrap_install_details(bad) == {}
	every_token = {token: 1 for token in sorted(cost_audit.SEMBLE_BOOTSTRAP_INSTALL_DETAILS)}
	assert sanitize_semble_bootstrap_install_details(every_token) == every_token
	assert len(cost_audit.SEMBLE_BOOTSTRAP_INSTALL_DETAILS) == 6


def main() -> int:
	test_funcs = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
	passed = 0
	failed = 0
	for func in test_funcs:
		name = func.__name__
		try:
			func()
			print(f"  PASS  {name}")
			passed += 1
		except Exception as e:
			print(f"  FAIL  {name}: {e}")
			failed += 1
	print(f"\n{passed} passed, {failed} failed, {passed + failed} total")
	return 1 if failed > 0 else 0


if __name__ == "__main__":
	raise SystemExit(main())
