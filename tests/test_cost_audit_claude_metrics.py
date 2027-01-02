#!/usr/bin/env python3
"""Claude turn/duration counters and Claude cache hit rate in scripts/cost_audit.py."""
from __future__ import annotations

import json
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import cost_audit  # noqa: E402
from cost_audit import (  # noqa: E402
	CLAUDE_COUNT_KEYS,
	RUN_COST_TELEMETRY_FIELDS,
	aggregate_run_cost_telemetry,
	build_run_cost_telemetry,
	compute_cache_hit_rate,
	compute_claude_cache_hit_rate,
	parse_log,
)


def _claude_result_line(
	*,
	input_tokens: int = 10,
	output_tokens: int = 20,
	cache_write: int = 30,
	cache_read: int = 40,
	extra: dict | None = None,
	raw_suffix: str = "",
) -> str:
	event = {
		"type": "result",
		"subtype": "success",
		"total_cost_usd": 0.01,
		"usage": {
			"input_tokens": input_tokens,
			"output_tokens": output_tokens,
			"cache_creation_input_tokens": cache_write,
			"cache_read_input_tokens": cache_read,
		},
	}
	if extra:
		event.update(extra)
	text = json.dumps(event)
	if raw_suffix:
		text = text[:-1] + raw_suffix + "}"
	return "2026-12-11T00:00:00.0000000Z " + text


def _openrouter_line(pt: int, ct: int, tt: int, cw: int, cr: int) -> str:
	return (
		"INFO: openrouter usage phase=review call=r1 model=m cache_enabled=true "
		"cache_breakpoint_enabled=true cache_breakpoint_fallback_retry=false "
		f"prompt_tokens={pt} completion_tokens={ct} total_tokens={tt} "
		f"cache_creation_input_tokens={cw} cache_read_input_tokens={cr}"
	)


def _two_line_log() -> str:
	return "\n".join([
		_claude_result_line(extra={"num_turns": 3, "duration_ms": 1000}),
		_claude_result_line(extra={"num_turns": 5, "duration_ms": 2500}),
	])


def test_num_turns_and_duration_summed_in_parse_log():
	parsed = parse_log(_two_line_log())
	assert parsed["claude_calls"] == 2
	assert parsed["claude_num_turns"] == 8
	assert parsed["claude_duration_ms"] == 3500


def test_num_turns_and_duration_in_run_telemetry_and_aggregate():
	telemetry = build_run_cost_telemetry(_two_line_log())
	assert telemetry["claude_num_turns"] == 8
	assert telemetry["claude_duration_ms"] == 3500
	aggregate = aggregate_run_cost_telemetry([
		{"cost_telemetry": telemetry},
		{"cost_telemetry": dict(telemetry)},
	])
	assert aggregate["claude_num_turns"] == 16
	assert aggregate["claude_duration_ms"] == 7000


def test_missing_turns_and_duration_count_as_zero():
	parsed = parse_log(_claude_result_line())
	assert parsed["claude_calls"] == 1
	assert parsed["claude_num_turns"] == 0
	assert parsed["claude_duration_ms"] == 0


def test_negative_non_numeric_and_infinite_values_count_as_zero():
	log = "\n".join([
		_claude_result_line(extra={"num_turns": -4, "duration_ms": "abc"}),
		_claude_result_line(raw_suffix=', "num_turns": Infinity, "duration_ms": NaN'),
		_claude_result_line(extra={"num_turns": 2, "duration_ms": 700}),
	])
	parsed = parse_log(log)
	assert parsed["claude_calls"] == 3
	assert parsed["claude_num_turns"] == 2
	assert parsed["claude_duration_ms"] == 700


def test_old_telemetry_without_new_keys_aggregates_as_zero():
	telemetry = build_run_cost_telemetry(_claude_result_line())
	telemetry.pop("claude_num_turns")
	telemetry.pop("claude_duration_ms")
	aggregate = aggregate_run_cost_telemetry([{"cost_telemetry": telemetry}])
	assert aggregate["claude_num_turns"] == 0
	assert aggregate["claude_duration_ms"] == 0
	assert aggregate["claude_cache_hit_rate"] == round(40 / (10 + 30 + 40), 6)


def test_claude_cache_hit_rate_on_known_totals():
	values = {
		"claude_input_tokens": 726,
		"claude_cache_write_tokens": 3_375_740,
		"claude_cache_read_tokens": 75_832_533,
	}
	rate = compute_claude_cache_hit_rate(values)
	expected = round(75_832_533 / (726 + 3_375_740 + 75_832_533), 6)
	assert rate == expected
	assert 0.95 <= rate <= 0.96


def test_claude_cache_hit_rate_in_run_and_aggregate_from_summed_tokens():
	first = build_run_cost_telemetry(_claude_result_line(input_tokens=10, cache_write=0, cache_read=90))
	second = build_run_cost_telemetry(_claude_result_line(input_tokens=50, cache_write=50, cache_read=0))
	assert first["claude_cache_hit_rate"] == 0.9
	assert second["claude_cache_hit_rate"] == 0.0
	aggregate = aggregate_run_cost_telemetry([
		{"cost_telemetry": first},
		{"cost_telemetry": second},
	])
	# 90 read out of 200 tokens, not the mean of the two per-run rates.
	assert aggregate["claude_cache_hit_rate"] == 0.45


def test_claude_cache_hit_rate_none_without_claude_calls():
	parsed = parse_log("tokens used\n12,345\n")
	assert parsed["claude_calls"] == 0
	assert parsed["claude_cache_hit_rate"] is None
	telemetry = build_run_cost_telemetry("tokens used\n12,345\n")
	assert telemetry["claude_cache_hit_rate"] is None
	aggregate = aggregate_run_cost_telemetry([{"cost_telemetry": telemetry}])
	assert aggregate["claude_cache_hit_rate"] is None
	assert aggregate_run_cost_telemetry([])["claude_cache_hit_rate"] is None
	assert compute_claude_cache_hit_rate({}) is None


def test_cache_hit_rate_stays_openrouter_only():
	claude_only = parse_log(_two_line_log())
	assert claude_only["cache_hit_rate"] is None
	assert claude_only["claude_cache_hit_rate"] is not None

	openrouter_only = parse_log(_openrouter_line(100, 10, 110, 30, 40))
	expected = compute_cache_hit_rate({
		"or_prompt_tokens": 100,
		"or_cache_write_tokens": 30,
		"or_cache_read_tokens": 40,
	})
	assert expected == 0.235294
	assert openrouter_only["cache_hit_rate"] == expected
	assert openrouter_only["claude_cache_hit_rate"] is None

	mixed = parse_log(_openrouter_line(100, 10, 110, 30, 40) + "\n" + _two_line_log())
	assert mixed["cache_hit_rate"] == expected


def test_new_keys_registered_without_moving_pinned_tail():
	for key in ("claude_num_turns", "claude_duration_ms"):
		assert key in CLAUDE_COUNT_KEYS
		assert key in cost_audit.AGGREGATABLE_COST_FIELDS
	fields = list(RUN_COST_TELEMETRY_FIELDS)
	tail_start = fields.index("wall_clock_p99_ms")
	for key in ("claude_num_turns", "claude_duration_ms", "claude_cache_hit_rate"):
		assert key in fields
		assert fields.index(key) < tail_start
	# Fallback reason/cause maps sit between claude_duration_ms and cache_hit_rate.
	duration_index = fields.index("claude_duration_ms")
	assert fields[duration_index:duration_index + 8] == [
		"claude_duration_ms",
		"semble_fallback_reasons",
		"serena_fallback_reasons",
		"semble_fallback_causes",
		"semble_fallback_targets",
		"semble_bootstrap_failed_stages",
		"semble_bootstrap_install_details",
		"cache_hit_rate",
	]
	for key in ("semble_fallback_reasons", "serena_fallback_reasons", "semble_fallback_causes"):
		assert fields.index(key) < tail_start
		assert key not in cost_audit.AGGREGATABLE_COST_FIELDS
	assert fields[-6:] == [
		"claude_cost_usd",
		"or_usage_available_prompt_tokens",
		"or_usage_available_cache_write_tokens",
		"or_usage_available_cache_read_tokens",
		"cache_hit_rate_usage_available",
		"cache_hit_rate_coverage",
	]
	assert len(fields) == len(set(fields))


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
	print(f"\n{passed} passed, {failed} failed")
	return 1 if failed else 0


if __name__ == "__main__":
	raise SystemExit(main())
