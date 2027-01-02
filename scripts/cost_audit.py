#!/usr/bin/env python3
"""cost_audit.py — Per-workflow LLM token-spend audit from GitHub Actions logs.

Pulls the last N runs per workflow via `gh`, fetches each run's log, and
aggregates token usage per workflow. Four patterns are recognised:

  1. Codex CLI ("tokens used\\n<N>") — emitted by clarify, plan, implement,
     validate, orchestrate*, orchestrate_clarify_respond.
  2. OpenRouter structured line ("INFO: openrouter usage ... prompt_tokens=N
     completion_tokens=N total_tokens=N cache_creation_input_tokens=N
     cache_read_input_tokens=N") — emitted by review_autofix via
     scripts/review_run_reviewers.sh.
  3. Semble telemetry (`SEMBLE_QUERY ... bytes=N` and
     `SEMBLE_FALLBACK ...`) — emitted by Semble-backed prompt-context
     helpers, with optional additive `context=contract-test` markers
     for fixture-only fallbacks.
  4. Serena / generic MCP telemetry (`SERENA_QUERY`, `SERENA_FALLBACK`,
     `SERENA_PROBE`, plus `<NAME>_QUERY|FALLBACK|PROBE` for other MCP
     servers).
  5. Claude Code CLI stream-json `result` events (`{"type":"result", ...,
     "total_cost_usd": N, "usage": {...}, "modelUsage": {...}}`) — the usage
     line `scripts/ai_engine.sh` `claude_run` prints for each Claude run.

Output: stdout markdown table + per-run JSON file.

Requires only `gh` (authenticated) and Python 3.8+. The repo does NOT need to
be cloned locally; everything is fetched through the GitHub API.

Usage:
    python3 cost_audit.py [--repo OWNER/REPO] [--limit N] \\
        [--workflows w1.yml,w2.yml] [--since YYYY-MM-DD] [--json out.json]
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from functools import lru_cache
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_WORKFLOWS = [
    "clarify.yml",
    "plan.yml",
    "implement.yml",
    "validate.yml",
    "review_autofix.yml",
    "orchestrate.yml",
    "orchestrate_poll.yml",
    "orchestrate_clarify_respond.yml",
]

# Codex CLI usage, line-anchored. Two forms count (case-insensitive):
#   1. a line that is exactly "tokens used", followed by a line that is only
#      the number ("tokens used\n12,345");
#   2. a single line "tokens used 12,345" with nothing else on it.
# Each line may start with an optional UTF-8 BOM, the `<job>\t<step>\t` fields
# `gh run view --log` adds, ANSI SGR escapes and a GitHub Actions timestamp.
# The old unanchored pattern also matched "tokens used" inside prompt and
# diff text echoed into logs, which inflated the collector total to 7.945M
# Codex tokens (analysis/workflow-optimization-2026-09-22.md).
_CODEX_USAGE_ANSI_RE_SRC = r"(?:\x1b\[[0-9;]*m)*"
_CODEX_USAGE_LINE_PREFIX_RE_SRC = (
    r"^\ufeff?(?:[^\t\n]*\t[^\t\n]*\t)?"
    + _CODEX_USAGE_ANSI_RE_SRC
    + r"(?:\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z[ \t]+)?"
    + _CODEX_USAGE_ANSI_RE_SRC
)
_CODEX_USAGE_LINE_END_RE_SRC = r"[ \t]*" + _CODEX_USAGE_ANSI_RE_SRC + r"[ \t]*\r?$"
CODEX_TOKENS_RE = re.compile(
    _CODEX_USAGE_LINE_PREFIX_RE_SRC
    + r"tokens[ \t]+used"
    + r"(?:[ \t]*" + _CODEX_USAGE_ANSI_RE_SRC + r"[ \t]*\r?\n"
    + _CODEX_USAGE_LINE_PREFIX_RE_SRC
    + r"|[ \t]+)"
    + r"([0-9][0-9,]*)"
    + _CODEX_USAGE_LINE_END_RE_SRC,
    re.IGNORECASE | re.MULTILINE,
)
# The "tokens used" header line alone (or the single-line form). The workflow
# log collector uses it as a structured-line key, so a parent step's copy of
# a child step's usage header is dropped and its orphaned number line no
# longer matches CODEX_TOKENS_RE.
CODEX_TOKENS_HEADER_RE = re.compile(
    _CODEX_USAGE_LINE_PREFIX_RE_SRC
    + r"tokens[ \t]+used(?:[ \t]+[0-9][0-9,]*)?"
    + _CODEX_USAGE_LINE_END_RE_SRC,
    re.IGNORECASE | re.MULTILINE,
)

# OpenRouter structured usage line — strict field order matches the producers
# in scripts/review_run_reviewers.sh and direct HTTP callers using
# scripts/openrouter_prompt_cache.py. Numeric fields tolerate the producers'
# fail-open placeholders when a value is unavailable.
_NUM = r"(?:[0-9][0-9,]*|na|null|none|-|\?)"
OPENROUTER_RE = re.compile(
    r"INFO:\s*openrouter\s+usage\s+"
    r"phase=(?P<phase>\S+)\s+"
    r"call=(?P<call>\S+)\s+"
    r"model=(?P<model>\S+)\s+"
    r"cache_enabled=\S+\s+"
    r"cache_breakpoint_enabled=\S+\s+"
    r"cache_breakpoint_fallback_retry=\S+\s+"
    r"prompt_tokens=(?P<pt>" + _NUM + r")\s+"
    r"completion_tokens=(?P<ct>" + _NUM + r")\s+"
    r"total_tokens=(?P<tt>" + _NUM + r")\s+"
    r"cache_creation_input_tokens=(?P<cw>" + _NUM + r")\s+"
    r"cache_read_input_tokens=(?P<cr>" + _NUM + r")"
    r"(?:\s+usage_available=(?P<available>true|false))?",
    re.IGNORECASE,
)

# Claude Code CLI stream-json `result` event (pattern 5). The JSON object
# starts at the first `{` of the line, after the Actions timestamp.
CLAUDE_RESULT_MARKER_RE = re.compile(r'"type"\s*:\s*"result"')
CLAUDE_USAGE_FIELDS = (
    ("input_tokens", "claude_input_tokens"),
    ("output_tokens", "claude_output_tokens"),
    ("cache_creation_input_tokens", "claude_cache_write_tokens"),
    ("cache_read_input_tokens", "claude_cache_read_tokens"),
)
CLAUDE_COUNT_KEYS = (
    "claude_calls",
    "claude_input_tokens",
    "claude_output_tokens",
    "claude_cache_write_tokens",
    "claude_cache_read_tokens",
    "claude_num_turns",
    "claude_duration_ms",
)


def parse_claude_result_line(line: str) -> Optional[dict[str, Any]]:
    """The stream-json `result` event on one log line, or None.

    Only a JSON object whose `type` is `result` and that carries a `usage`
    object counts; any other JSON (or text) on the line is ignored.
    """
    if not CLAUDE_RESULT_MARKER_RE.search(line):
        return None
    start = line.find("{")
    if start < 0:
        return None
    try:
        event = json.loads(line[start:])
    except ValueError:
        return None
    if not isinstance(event, dict) or event.get("type") != "result":
        return None
    if not isinstance(event.get("usage"), dict):
        return None
    return event


def _claude_cost(value: Any) -> float:
    """A non-negative, finite USD cost; anything else counts as 0."""
    cost = _to_float(value, 0.0)
    return cost if cost == cost and 0.0 <= cost < float("inf") else 0.0


def _claude_count(value: Any) -> int:
    """A non-negative integer count from a stream-json `result` event.

    Missing, non-numeric and negative values count as 0. `json.loads` accepts
    `Infinity`, and `int(float("inf"))` raises OverflowError (which `_to_int`
    does not catch), so that also counts as 0 instead of crashing the parser.
    """
    try:
        return max(_to_int(value, 0), 0)
    except OverflowError:
        return 0


SEMBLE_QUERY_RE = re.compile(r"(?:^|\s)SEMBLE_QUERY(?:\s|$)")
SEMBLE_FALLBACK_RE = re.compile(r"(?:^|\s)SEMBLE_FALLBACK(?:\s|$)")
SEMBLE_BOOTSTRAP_RE = re.compile(r"(?:^|\s)SEMBLE_BOOTSTRAP(?:\s|$)")
SERENA_QUERY_RE = re.compile(r"(?:^|\s)SERENA_QUERY(?:\s|$)")
SERENA_FALLBACK_RE = re.compile(r"(?:^|\s)SERENA_FALLBACK(?:\s|$)")
SERENA_PROBE_RE = re.compile(r"(?:^|\s)SERENA_PROBE(?:\s|$)")
MCP_QUERY_GENERIC_RE = re.compile(
    r"(?:^|\s)(?P<server>[A-Z][A-Z0-9_]*)_QUERY(?:\s|$)"
)
MCP_FALLBACK_GENERIC_RE = re.compile(
    r"(?:^|\s)(?P<server>[A-Z][A-Z0-9_]*)_FALLBACK(?:\s|$)"
)
MCP_PROBE_GENERIC_RE = re.compile(
    r"(?:^|\s)(?P<server>[A-Z][A-Z0-9_]*)_PROBE(?:\s|$)"
)

KNOWN_MCP_SERVERS = frozenset({"SEMBLE", "SERENA"})
# Fallback reason bucketing (SEMBLE_FALLBACK / SERENA_FALLBACK `reason=`).
# The value is cut at the first whitespace by _extract_log_field, kept only
# when every character is in [A-Za-z0-9_.-] (otherwise "unknown"; so
# `reason=exit=7 <stderr>` buckets as "unknown"), and truncated to 32
# characters. Each reason dict holds at most FALLBACK_REASON_KEY_CAP keys,
# "other" included, so hostile log text cannot grow the report.
FALLBACK_REASON_CLASS_RE = re.compile(r"[A-Za-z0-9_.-]+")
# Fixed reason class for SEMBLE_FALLBACK lines tagged context=contract-test
# (synthetic CI events). It fully matches FALLBACK_REASON_CLASS_RE and is 13
# characters, under FALLBACK_REASON_MAX_LEN, so no substitute token is needed.
SEMBLE_CONTRACT_TEST_REASON_CLASS = "contract-test"
FALLBACK_REASON_MAX_LEN = 32
FALLBACK_REASON_KEY_CAP = 32
FALLBACK_REASON_OVERFLOW_KEY = "other"
FALLBACK_REASON_UNKNOWN = "unknown"
# Upper bound for one reason's count in a sanitized semble_fallback_reasons map
# (sanitize_semble_fallback_reasons); larger counts are lowered to this value.
SEMBLE_FALLBACK_REASON_COUNT_MAX = 1_000_000
# Key allowlist for the per-run semble_fallback_targets map
# (sanitize_semble_fallback_targets). The parser reads `target=` with
# _extract_log_field (any non-space token) and uses "unknown" when the field
# is missing. scripts/semble_helpers.sh builds targets with
# _semble_target_slug() (lowercase; anything outside a-z0-9 becomes `-`;
# leading and trailing `-` trimmed, runs of `-` collapsed) or uses the fixed
# values `semble` and `invalid`, e.g. `implement-repair-context`,
# `implement-diagnose-context`.
# All of those fit this pattern; anything else (paths, shell text, uppercase,
# doubled or trailing `-` such as `a--b` or `a-`) is dropped.
SEMBLE_FALLBACK_TARGET_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
SEMBLE_FALLBACK_TARGET_MAX_LEN = 64
# Closed `stage=` token set that semble_ensure_ready (scripts/semble_helpers.sh)
# appends to its lazy-bootstrap failure lines (SEMBLE_BOOTSTRAP state=failed and
# SEMBLE_FALLBACK reason=lazy-bootstrap-failed). Any other parsed value counts
# as SEMBLE_BOOTSTRAP_FAILED_STAGE_UNKNOWN; lines with no `stage=` are skipped.
SEMBLE_BOOTSTRAP_FAILED_STAGE_UNKNOWN = "unknown"
SEMBLE_BOOTSTRAP_FAILED_STAGES = frozenset({
    "lock_timeout",
    "install_missing",
    "deadline",
    "install_timeout",
    "install_failed",
    "install_unavailable",
    "build_missing",
    "build_failed",
    "index_empty",
    "wrapper_missing",
    "state_write_failed",
    SEMBLE_BOOTSTRAP_FAILED_STAGE_UNKNOWN,
})
# Closed `install_detail=` token set that semble_ensure_ready appends after
# `stage=install_unavailable` on its SEMBLE_BOOTSTRAP state=failed line. It
# names why scripts/install_semble.sh wrote `unavailable` (second line of
# SEMBLE_INSTALL_RESULT_FILE). Any other parsed value counts as
# SEMBLE_BOOTSTRAP_INSTALL_DETAIL_OTHER; lines with no field are skipped.
SEMBLE_BOOTSTRAP_INSTALL_DETAIL_OTHER = "other"
SEMBLE_BOOTSTRAP_INSTALL_DETAILS = frozenset({
    "neutral_cwd",
    "python_missing",
    "mktemp_failed",
    "pip_failed",
    "pin_mismatch",
    SEMBLE_BOOTSTRAP_INSTALL_DETAIL_OTHER,
})
# Line-start anchor for the BREAK_GLASS / CONTEXT_BUDGET_WARN markers: the
# marker must be the first token of the line, after only an optional UTF-8 BOM,
# an optional `<job>\t<step>\t` prefix (the two tab-separated fields
# `gh run view --log` puts on every line, which main() feeds to parse_log) and
# an optional GitHub Actions log timestamp. Every emitter prints the bare
# marker at column 0 with a plain printf (the four
# emit_context_budget_warn_for_prompt functions in review_apply_fixes.sh,
# review_rb_judge.sh, review_consolidate.sh and review_run_reviewers.sh, via
# format_context_budget_warn_line; BREAK_GLASS from review_rb_judge.sh), so no
# other prefix is accepted. Quoted copies inside reports, summaries or stderr
# tails therefore no longer count as fresh events. Callers match single lines,
# so no re.MULTILINE is needed.
_TELEMETRY_LINE_PREFIX_RE_SRC = (
    r"^\ufeff?(?:[^\t\n]*\t[^\t\n]*\t)?(?:\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\s+)?"
)
BREAK_GLASS_RE = re.compile(_TELEMETRY_LINE_PREFIX_RE_SRC + r"BREAK_GLASS:(?:\s|$)")
CONTEXT_BUDGET_WARN_RE = re.compile(
    _TELEMETRY_LINE_PREFIX_RE_SRC
    + r"CONTEXT_BUDGET_WARN:\s+"
    r"phase=(?P<phase>\S+)\s+"
    r"prompt_tokens=(?P<prompt_tokens>\d+)\s+"
    r"model_context_window=(?P<model_context_window>\d+)\s+"
    r"ratio=(?P<ratio>\d+(?:\.\d+)?)\s+"
    r"threshold=(?P<threshold>\d+)(?:\s|$)"
)
DEFAULT_CONTEXT_BUDGET_WARN_RATIO = 0.7
DEFAULT_MODEL_CATALOG_PATH = Path(__file__).resolve().with_name("codex_model_catalog.json")
RUN_COST_TELEMETRY_FIELDS = (
    "codex_tokens_used",
    "codex_calls",
    "or_prompt_tokens",
    "or_completion_tokens",
    "or_total_tokens",
    "or_cache_write_tokens",
    "or_cache_read_tokens",
    "or_calls",
    "or_usage_available_calls",
    "or_usage_unavailable_calls",
    "semble_query_calls",
    "semble_query_bytes",
    "semble_fallbacks",
    "semble_contract_test_fallbacks",
    "semble_runtime_fallbacks",
    "semble_fallbacks_excluding_disabled",
    "semble_bootstraps",
    "semble_bootstraps_failed",
    "semble_bootstraps_unused",
    "semble_bootstrap_ms_total",
    "semble_sources_total",
    "semble_static_dup_bytes_total",
    "semble_echo_lines_dropped",
    "serena_query_calls",
    "serena_query_response_bytes",
    "serena_query_tool_calls",
    "serena_query_ms",
    "serena_fallbacks",
    "serena_fallbacks_excluding_disabled",
    "serena_probe_ok",
    "serena_probe_failed",
    "serena_probe_skipped",
    "break_glass_count",
    "context_budget_warn_count",
    # Inserted before wall_clock_p99_ms: tests pin the order of every entry
    # from wall_clock_p99_ms to the end of this tuple.
    "claude_num_turns",
    "claude_duration_ms",
    # {reason_class: count} maps (copied, never aliased; see
    # build_run_cost_telemetry). Not in AGGREGATABLE_COST_FIELDS: the
    # aggregate merges them key by key via _merge_fallback_reason_map.
    # semble_fallback_causes is the same kind of map: per-cause counts of
    # runtime `reason=binary-unavailable` Semble fallbacks (the `cause=` field).
    "semble_fallback_reasons",
    "serena_fallback_reasons",
    "semble_fallback_causes",
    # semble_fallback_targets: {target: count} map of runtime Semble fallbacks
    # per call-site target (sanitize_semble_fallback_targets). Not in
    # AGGREGATABLE_COST_FIELDS and not in FALLBACK_REASON_MAP_FIELDS: the
    # per-workflow semble_targets aggregate already covers targets.
    "semble_fallback_targets",
    # semble_bootstrap_failed_stages: {stage: count} map of runtime Semble lazy
    # bootstrap failures per `stage=` token
    # (sanitize_semble_bootstrap_failed_stages). Not in AGGREGATABLE_COST_FIELDS
    # and not in FALLBACK_REASON_MAP_FIELDS, like semble_fallback_targets.
    "semble_bootstrap_failed_stages",
    # semble_bootstrap_install_details: {token: count} map of runtime Semble
    # lazy bootstrap `stage=install_unavailable` failures per `install_detail=`
    # token (sanitize_semble_bootstrap_install_details). Not in
    # AGGREGATABLE_COST_FIELDS and not in FALLBACK_REASON_MAP_FIELDS, like
    # semble_bootstrap_failed_stages.
    "semble_bootstrap_install_details",
    "cache_hit_rate",
    "claude_cache_hit_rate",
    "wall_clock_p50_ms",
    "wall_clock_p99_ms",
    "claude_calls",
    "claude_input_tokens",
    "claude_output_tokens",
    "claude_cache_write_tokens",
    "claude_cache_read_tokens",
    "claude_cost_usd",
    "or_usage_available_prompt_tokens",
    "or_usage_available_cache_write_tokens",
    "or_usage_available_cache_read_tokens",
    "cache_hit_rate_usage_available",
    "cache_hit_rate_coverage",
)
AGGREGATABLE_COST_FIELDS = (
    "codex_tokens_used",
    "codex_calls",
    "or_prompt_tokens",
    "or_completion_tokens",
    "or_total_tokens",
    "or_cache_write_tokens",
    "or_cache_read_tokens",
    "or_calls",
    "or_usage_available_calls",
    "or_usage_unavailable_calls",
    "semble_query_calls",
    "semble_query_bytes",
    "semble_fallbacks",
    "semble_contract_test_fallbacks",
    "semble_runtime_fallbacks",
    "semble_bootstraps",
    "semble_bootstraps_failed",
    "semble_bootstraps_unused",
    "semble_bootstrap_ms_total",
    "semble_sources_total",
    "semble_static_dup_bytes_total",
    "semble_echo_lines_dropped",
    "serena_query_calls",
    "serena_query_response_bytes",
    "serena_query_tool_calls",
    "serena_query_ms",
    "serena_fallbacks",
    "serena_probe_ok",
    "serena_probe_failed",
    "serena_probe_skipped",
    "break_glass_count",
    "context_budget_warn_count",
    "claude_calls",
    "claude_input_tokens",
    "claude_output_tokens",
    "claude_cache_write_tokens",
    "claude_cache_read_tokens",
    "or_usage_available_prompt_tokens",
    "or_usage_available_cache_write_tokens",
    "or_usage_available_cache_read_tokens",
    "claude_num_turns",
    "claude_duration_ms",
    "semble_fallbacks_excluding_disabled",
    "serena_fallbacks_excluding_disabled",
)
# Fallback reason maps carried in run rows and merged key by key into the
# aggregate (never summed through the _to_int loop above).
FALLBACK_REASON_MAP_FIELDS = (
    "semble_fallback_reasons",
    "serena_fallback_reasons",
    "semble_fallback_causes",
)


def _extract_log_field(line: str, field: str) -> Optional[str]:
    m = re.search(rf"(?:^|\s){re.escape(field)}=([^\s]+)", line)
    return m.group(1) if m else None


def _is_valid_mcp_numeric_field(line: str, field: str) -> bool:
    value = _extract_log_field(line, field)
    return value is not None and re.fullmatch(r"[0-9]+", value) is not None


def _validated_mcp_telemetry_event(line: str) -> Optional[tuple[str, str]]:
    """Return the canonical MCP server/event pair, or None for malformed text."""
    if SEMBLE_BOOTSTRAP_RE.search(line):
        if (_extract_log_field(line, "mode") in ("lazy", "eager")
                and _extract_log_field(line, "state") in ("ready", "failed")
                and _is_valid_mcp_numeric_field(line, "install_ms")
                and _is_valid_mcp_numeric_field(line, "index_ms")):
            return ("SEMBLE", "bootstrap")
        return None
    if SEMBLE_QUERY_RE.search(line):
        if (
            _extract_log_field(line, "target")
            and _is_valid_mcp_numeric_field(line, "chunks")
            and _is_valid_mcp_numeric_field(line, "bytes")
            and _is_valid_mcp_numeric_field(line, "ms")
        ):
            return ("SEMBLE", "query")
        return None
    if SEMBLE_FALLBACK_RE.search(line):
        if _extract_log_field(line, "target") and _extract_log_field(line, "reason"):
            return ("SEMBLE", "fallback")
        return None
    if SERENA_QUERY_RE.search(line):
        if (
            _extract_log_field(line, "target")
            and _extract_log_field(line, "tool")
            and _is_valid_mcp_numeric_field(line, "calls")
            and _is_valid_mcp_numeric_field(line, "response_bytes")
            and _is_valid_mcp_numeric_field(line, "ms")
        ):
            return ("SERENA", "query")
        return None
    if SERENA_FALLBACK_RE.search(line):
        if _extract_log_field(line, "target") and _extract_log_field(line, "reason"):
            return ("SERENA", "fallback")
        return None
    if SERENA_PROBE_RE.search(line):
        result = (_extract_log_field(line, "result") or "").lower()
        if _extract_log_field(line, "target") and result in ("ok", "failed", "skipped"):
            return ("SERENA", "probe")
        return None

    for regex, kind in (
        (MCP_QUERY_GENERIC_RE, "query"),
        (MCP_FALLBACK_GENERIC_RE, "fallback"),
        (MCP_PROBE_GENERIC_RE, "probe"),
    ):
        match = regex.search(line)
        if not match:
            continue
        server = match.group("server")
        if server in KNOWN_MCP_SERVERS:
            return None
        if not _extract_log_field(line, "target"):
            return None
        if kind == "query":
            generic_bytes_value = _extract_log_field(line, "bytes")
            generic_response_bytes_value = _extract_log_field(line, "response_bytes")
            if generic_bytes_value is None and generic_response_bytes_value is None:
                return None
            if generic_bytes_value is not None and not _is_valid_mcp_numeric_field(
                line, "bytes"
            ):
                return None
            if generic_response_bytes_value is not None and not _is_valid_mcp_numeric_field(
                line, "response_bytes"
            ):
                return None
        elif kind == "fallback":
            if not _extract_log_field(line, "reason"):
                return None
        else:
            result = (_extract_log_field(line, "result") or "").lower()
            if result not in ("ok", "failed", "skipped"):
                return None
        return (server, kind)
    return None


# Public alias for cross-module collectors; keep the underscored name for compatibility.
validated_mcp_telemetry_event = _validated_mcp_telemetry_event


def _fallback_reason_class(line: str) -> str:
    """Bounded reason class of a validated *_FALLBACK line ("unknown" if invalid)."""
    raw = _extract_log_field(line, "reason")
    if not raw or FALLBACK_REASON_CLASS_RE.fullmatch(raw) is None:
        return FALLBACK_REASON_UNKNOWN
    return raw[:FALLBACK_REASON_MAX_LEN]


def _semble_fallback_cause_class(line: str) -> Optional[str]:
    """Bounded `cause=` class of a SEMBLE_FALLBACK line, or None when absent.

    Same rules as _fallback_reason_class (charset FALLBACK_REASON_CLASS_RE,
    cut to FALLBACK_REASON_MAX_LEN, otherwise "unknown"), except that a
    missing (or empty) `cause=` field returns None so the caller adds nothing.
    """
    raw = _extract_log_field(line, "cause")
    if not raw:
        return None
    if FALLBACK_REASON_CLASS_RE.fullmatch(raw) is None:
        return FALLBACK_REASON_UNKNOWN
    return raw[:FALLBACK_REASON_MAX_LEN]


def _bump_fallback_reason(bucket: Dict[str, int], reason_class: str, count: int = 1) -> None:
    """Add `count` to `bucket[reason_class]`, spilling new keys into "other" at the cap.

    The bucket never holds more than FALLBACK_REASON_KEY_CAP keys, the
    overflow key included.
    """
    named_keys = sum(1 for key in bucket if key != FALLBACK_REASON_OVERFLOW_KEY)
    if reason_class in bucket or named_keys < FALLBACK_REASON_KEY_CAP - 1:
        bucket[reason_class] = bucket.get(reason_class, 0) + count
    else:
        bucket[FALLBACK_REASON_OVERFLOW_KEY] = bucket.get(FALLBACK_REASON_OVERFLOW_KEY, 0) + count


def sanitize_semble_fallback_reasons(value: Any) -> dict[str, int]:
    """A bounded copy of a semble_fallback_reasons map, or {} for non-dicts.

    Reason names are an open, bounded set (_fallback_reason_class passes any
    `reason=` value made of [A-Za-z0-9_.-], cut to FALLBACK_REASON_MAX_LEN),
    so the allowed keys are defined by those same rules rather than a fixed
    list: a key is kept only when it is a str that fully matches
    FALLBACK_REASON_CLASS_RE and is at most FALLBACK_REASON_MAX_LEN long
    ("unknown" and "other" included). Values must be non-negative ints (bool
    excluded) and are lowered to SEMBLE_FALLBACK_REASON_COUNT_MAX. At most
    FALLBACK_REASON_KEY_CAP keys are kept, in input order. The input is never
    modified.
    """
    if not isinstance(value, dict):
        return {}
    sanitized: dict[str, int] = {}
    for key, count in value.items():
        if len(sanitized) >= FALLBACK_REASON_KEY_CAP:
            break
        if not isinstance(key, str) or len(key) > FALLBACK_REASON_MAX_LEN:
            continue
        if FALLBACK_REASON_CLASS_RE.fullmatch(key) is None:
            continue
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            continue
        sanitized[key] = min(count, SEMBLE_FALLBACK_REASON_COUNT_MAX)
    return sanitized


def sanitize_semble_fallback_targets(value: Any) -> dict[str, int]:
    """A bounded copy of a semble_fallback_targets map, or {} for non-dicts.

    A key is kept only when it is a str of at most
    SEMBLE_FALLBACK_TARGET_MAX_LEN characters that fully matches
    SEMBLE_FALLBACK_TARGET_RE (the slug shape of Semble call-site targets).
    Values must be ints greater than 0 (bool excluded; zero entries are
    omitted) and are lowered to the per-count cap
    SEMBLE_FALLBACK_REASON_COUNT_MAX. At most FALLBACK_REASON_KEY_CAP keys
    are kept, in input order; later entries are dropped (no "other" bucket).
    The input is never modified.
    """
    if not isinstance(value, dict):
        return {}
    sanitized: dict[str, int] = {}
    for key, count in value.items():
        if len(sanitized) >= FALLBACK_REASON_KEY_CAP:
            break
        if not isinstance(key, str) or len(key) > SEMBLE_FALLBACK_TARGET_MAX_LEN:
            continue
        if SEMBLE_FALLBACK_TARGET_RE.fullmatch(key) is None:
            continue
        if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
            continue
        sanitized[key] = min(count, SEMBLE_FALLBACK_REASON_COUNT_MAX)
    return sanitized


def sanitize_semble_bootstrap_failed_stages(value: Any) -> dict[str, int]:
    """A bounded copy of a semble_bootstrap_failed_stages map, or {} for non-dicts.

    A key is kept only when it is a str in SEMBLE_BOOTSTRAP_FAILED_STAGES.
    Values must be ints greater than 0 (bool excluded; zero entries are
    omitted) and are lowered to SEMBLE_FALLBACK_REASON_COUNT_MAX. Input order
    is kept, so at most len(SEMBLE_BOOTSTRAP_FAILED_STAGES) keys remain. The
    input is never modified.
    """
    if not isinstance(value, dict):
        return {}
    sanitized: dict[str, int] = {}
    for key, count in value.items():
        if not isinstance(key, str) or key not in SEMBLE_BOOTSTRAP_FAILED_STAGES:
            continue
        if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
            continue
        sanitized[key] = min(count, SEMBLE_FALLBACK_REASON_COUNT_MAX)
    return sanitized


def sanitize_semble_bootstrap_install_details(value: Any) -> dict[str, int]:
    """A bounded copy of a semble_bootstrap_install_details map, or {} for non-dicts.

    A key is kept only when it is a str in SEMBLE_BOOTSTRAP_INSTALL_DETAILS.
    Values must be ints greater than 0 (bool excluded; zero entries are
    omitted) and are lowered to SEMBLE_FALLBACK_REASON_COUNT_MAX. Input order
    is kept, so at most len(SEMBLE_BOOTSTRAP_INSTALL_DETAILS) keys remain. The
    input is never modified.
    """
    if not isinstance(value, dict):
        return {}
    sanitized: dict[str, int] = {}
    for key, count in value.items():
        if not isinstance(key, str) or key not in SEMBLE_BOOTSTRAP_INSTALL_DETAILS:
            continue
        if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
            continue
        sanitized[key] = min(count, SEMBLE_FALLBACK_REASON_COUNT_MAX)
    return sanitized


def _semble_bootstrap_install_detail_class(line: str) -> Optional[str]:
    """Allowlisted `install_detail=` token of a bootstrap failure line, or None.

    None unless the line's `stage=` is install_unavailable and it carries an
    `install_detail=` field (older refs omit it); any value outside
    SEMBLE_BOOTSTRAP_INSTALL_DETAILS becomes SEMBLE_BOOTSTRAP_INSTALL_DETAIL_OTHER.
    """
    if _extract_log_field(line, "stage") != "install_unavailable":
        return None
    raw = _extract_log_field(line, "install_detail")
    if raw is None:
        return None
    if raw in SEMBLE_BOOTSTRAP_INSTALL_DETAILS:
        return raw
    return SEMBLE_BOOTSTRAP_INSTALL_DETAIL_OTHER


def _semble_bootstrap_failed_stage_class(line: str) -> Optional[str]:
    """Allowlisted `stage=` token of a Semble bootstrap failure line, or None.

    None when the line has no `stage=` field (older refs, the builder's own
    SEMBLE_BOOTSTRAP line); any value outside SEMBLE_BOOTSTRAP_FAILED_STAGES
    becomes SEMBLE_BOOTSTRAP_FAILED_STAGE_UNKNOWN.
    """
    raw = _extract_log_field(line, "stage")
    if raw is None:
        return None
    if raw in SEMBLE_BOOTSTRAP_FAILED_STAGES:
        return raw
    return SEMBLE_BOOTSTRAP_FAILED_STAGE_UNKNOWN


def _merge_fallback_reason_map(bucket: Dict[str, int], value: Any) -> None:
    """Merge an untrusted {reason_class: count} map into `bucket`.

    Cached run rows are untrusted: a non-dict value (or a missing key) adds
    nothing, non-str keys and keys outside FALLBACK_REASON_CLASS_RE are
    skipped, kept keys are cut to FALLBACK_REASON_MAX_LEN (the same rules
    _fallback_reason_class applies), and only non-negative, non-bool ints
    are added. Merging goes through _bump_fallback_reason, so `bucket` keeps
    the FALLBACK_REASON_KEY_CAP limit and spills new keys into "other".
    """
    if not isinstance(value, dict):
        return
    for reason_key, reason_count in value.items():
        if not isinstance(reason_key, str) or FALLBACK_REASON_CLASS_RE.fullmatch(reason_key) is None:
            continue
        reason_key = reason_key[:FALLBACK_REASON_MAX_LEN]
        if not isinstance(reason_count, int) or isinstance(reason_count, bool) or reason_count < 0:
            continue
        _bump_fallback_reason(bucket, reason_key, reason_count)


def _normalize_log_label(value: str | None) -> str:
    if value is None:
        return ""
    return re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")


def _is_contract_test_semble_line(line: str) -> bool:
    return _normalize_log_label(_extract_log_field(line, "context")) == "contract-test"


def _to_int(value: Any, default: int = 0) -> int:
    try:
        if isinstance(value, str):
            value = value.strip().replace(",", "")
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _parse_iso8601(value: str | None) -> datetime | None:
    if not value:
        return None
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _duration_ms_from_run(run: dict[str, Any]) -> Optional[int]:
    started_at = _parse_iso8601(run.get("startedAt") or run.get("started_at"))
    updated_at = _parse_iso8601(run.get("updatedAt") or run.get("updated_at"))
    if started_at and updated_at:
        return max(int((updated_at - started_at).total_seconds() * 1000), 0)
    return None


def _percentile(values: list[int], pct: int) -> Optional[float]:
    if not values:
        return None
    sorted_values = sorted(values)
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    rank = max(0.0, min(1.0, pct / 100.0)) * (len(sorted_values) - 1)
    lower = int(rank)
    upper = min(lower + 1, len(sorted_values) - 1)
    weight = rank - lower
    return float(sorted_values[lower] * (1.0 - weight) + sorted_values[upper] * weight)


def _percentile_int(values: list[int], pct: int) -> Optional[int]:
    value = _percentile(values, pct)
    if value is None:
        return None
    return int(round(value))


def _format_ratio(value: float) -> str:
    formatted = f"{value:.4f}".rstrip("0").rstrip(".")
    return formatted or "0"


def estimate_prompt_tokens_from_bytes(prompt_bytes: int) -> int:
    prompt_bytes = max(_to_int(prompt_bytes, 0), 0)
    return (prompt_bytes + 3) // 4


def compute_cache_hit_rate(values: dict[str, Any]) -> Optional[float]:
    if _to_int(values.get("or_usage_unavailable_calls"), 0) > 0:
        return None
    prompt_tokens = _to_int(values.get("or_prompt_tokens"), 0)
    cache_write_tokens = _to_int(values.get("or_cache_write_tokens"), 0)
    cache_read_tokens = _to_int(values.get("or_cache_read_tokens"), 0)
    denominator = prompt_tokens + cache_write_tokens + cache_read_tokens
    if denominator <= 0:
        return None
    ratio = cache_read_tokens / denominator
    ratio = max(0.0, min(1.0, ratio))
    return round(ratio, 6)


def compute_cache_hit_rate_usage_available(values: dict[str, Any]) -> Optional[float]:
    """Token-ratio cache hit rate over the usage-available OpenRouter calls.

    Unlike `cache_hit_rate` (which stays None whenever any OpenRouter call
    reported no usage), this rate is computed even when some calls had no
    usage. It reads the `or_usage_available_*_tokens` totals, which only
    calls counted in `or_usage_available_calls` add to, so a partial-usage
    line (`usage_available=false` with some numeric fields) does not skew
    it and it covers the same calls as `cache_hit_rate_coverage`.
    Returns None when the token denominator is 0.
    """
    prompt_tokens = _to_int(values.get("or_usage_available_prompt_tokens"), 0)
    cache_write_tokens = _to_int(values.get("or_usage_available_cache_write_tokens"), 0)
    cache_read_tokens = _to_int(values.get("or_usage_available_cache_read_tokens"), 0)
    denominator = prompt_tokens + cache_write_tokens + cache_read_tokens
    if denominator <= 0:
        return None
    ratio = cache_read_tokens / denominator
    ratio = max(0.0, min(1.0, ratio))
    return round(ratio, 6)


def compute_cache_hit_rate_coverage(values: dict[str, Any]) -> Optional[float]:
    """Share of OpenRouter calls that reported usage, or None with no calls."""
    available_calls = max(_to_int(values.get("or_usage_available_calls"), 0), 0)
    unavailable_calls = max(_to_int(values.get("or_usage_unavailable_calls"), 0), 0)
    total_calls = available_calls + unavailable_calls
    if total_calls <= 0:
        return None
    ratio = available_calls / total_calls
    ratio = max(0.0, min(1.0, ratio))
    return round(ratio, 6)


def compute_claude_cache_hit_rate(values: dict[str, Any]) -> Optional[float]:
    """Token-ratio cache hit rate over Claude stream-json `result` usage.

    read / (claude_input_tokens + claude_cache_write_tokens + read), clamped
    to [0, 1] and rounded to 6 places; None when the denominator is 0. This
    covers Claude only; `cache_hit_rate` stays OpenRouter-only.
    """
    input_tokens = _to_int(values.get("claude_input_tokens"), 0)
    cache_write_tokens = _to_int(values.get("claude_cache_write_tokens"), 0)
    cache_read_tokens = _to_int(values.get("claude_cache_read_tokens"), 0)
    denominator = input_tokens + cache_write_tokens + cache_read_tokens
    if denominator <= 0:
        return None
    ratio = cache_read_tokens / denominator
    ratio = max(0.0, min(1.0, ratio))
    return round(ratio, 6)


@lru_cache(maxsize=4)
def _load_model_catalog(catalog_path: str) -> dict[str, dict[str, Any]]:
    path = Path(catalog_path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}

    models = payload.get("models") if isinstance(payload, dict) else payload
    if not isinstance(models, list):
        return {}

    indexed: dict[str, dict[str, Any]] = {}
    for entry in models:
        if not isinstance(entry, dict):
            continue
        slug = entry.get("slug")
        if isinstance(slug, str) and slug:
            indexed[slug] = entry
    return indexed


def get_model_context_window(model: str, catalog_path: str | None = None) -> Optional[int]:
    if not model:
        return None
    resolved_catalog = str(Path(catalog_path) if catalog_path else DEFAULT_MODEL_CATALOG_PATH)
    entry = _load_model_catalog(resolved_catalog).get(model)
    if not isinstance(entry, dict):
        return None
    context_window = _to_int(entry.get("context_window"), 0)
    return context_window if context_window > 0 else None


def _phase_override_keys(phase: str) -> list[str]:
    normalized_phase = re.sub(r"[^A-Za-z0-9]+", "_", phase.strip().upper()).strip("_")
    keys = []
    if normalized_phase:
        keys.append(f"MAX_PROMPT_TOKENS_FOR_{normalized_phase}")
    keys.append("MAX_PROMPT_TOKENS_FOR_PHASE")
    return keys


def resolve_context_budget_warn_threshold(
    phase: str,
    model_context_window: int,
    *,
    env: dict[str, str] | None = None,
    ratio: float | None = None,
) -> tuple[int, float]:
    env_map = env if env is not None else dict(os.environ)  # type: ignore[name-defined]
    ratio_value = ratio
    if ratio_value is None:
        ratio_value = _to_float(
            env_map.get("CONTEXT_BUDGET_WARN_RATIO", str(DEFAULT_CONTEXT_BUDGET_WARN_RATIO)),
            DEFAULT_CONTEXT_BUDGET_WARN_RATIO,
        )
    if ratio_value <= 0:
        ratio_value = DEFAULT_CONTEXT_BUDGET_WARN_RATIO

    for key in _phase_override_keys(phase):
        override_raw = env_map.get(key)
        override_value = _to_int(override_raw, 0)
        if override_value > 0:
            return override_value, ratio_value

    return max(int(model_context_window * ratio_value), 1), ratio_value


def build_context_budget_warning(
    *,
    phase: str,
    prompt_tokens: int,
    model: str,
    catalog_path: str | None = None,
    env: dict[str, str] | None = None,
    ratio: float | None = None,
) -> dict[str, Any] | None:
    if not phase or prompt_tokens <= 0 or not model:
        return None

    model_context_window = get_model_context_window(model, catalog_path=catalog_path)
    if model_context_window is None:
        return None

    threshold, _configured_ratio = resolve_context_budget_warn_threshold(
        phase,
        model_context_window,
        env=env,
        ratio=ratio,
    )
    if prompt_tokens <= threshold:
        return None

    actual_ratio = prompt_tokens / model_context_window
    return {
        "phase": phase,
        "prompt_tokens": prompt_tokens,
        "model_context_window": model_context_window,
        "ratio": round(actual_ratio, 6),
        "threshold": threshold,
    }


def format_context_budget_warn_line(warning: dict[str, Any] | None) -> str | None:
    if not isinstance(warning, dict):
        return None
    return (
        "CONTEXT_BUDGET_WARN: "
        f"phase={warning['phase']} "
        f"prompt_tokens={warning['prompt_tokens']} "
        f"model_context_window={warning['model_context_window']} "
        f"ratio={_format_ratio(_to_float(warning.get('ratio'), 0.0))} "
        f"threshold={warning['threshold']}"
    )


def build_context_budget_warn_line_for_file(
    *,
    phase: str,
    prompt_path: str | Path,
    model: str,
    catalog_path: str | None = None,
    env: dict[str, str] | None = None,
    ratio: float | None = None,
) -> str | None:
    try:
        prompt_bytes = Path(prompt_path).stat().st_size
    except OSError:
        return None

    warning = build_context_budget_warning(
        phase=phase,
        prompt_tokens=estimate_prompt_tokens_from_bytes(prompt_bytes),
        model=model,
        catalog_path=catalog_path,
        env=env,
        ratio=ratio,
    )
    return format_context_budget_warn_line(warning)


def build_run_cost_telemetry(log: str, *, fallback_wall_clock_ms: int | None = None, run_key: str | None = None) -> dict[str, Any]:
    parsed = parse_log(log, fallback_wall_clock_ms=fallback_wall_clock_ms, run_key=run_key)
    telemetry = {field: parsed[field] for field in RUN_COST_TELEMETRY_FIELDS}
    for reason_map_field in FALLBACK_REASON_MAP_FIELDS:
        # Copy so the row shares no state with parse_log's output.
        telemetry[reason_map_field] = dict(parsed[reason_map_field])
    telemetry["semble_fallback_reasons"] = sanitize_semble_fallback_reasons(
        parsed["semble_fallback_reasons"]
    )
    # Same key/count rules as the reason map (cached rows are untrusted).
    telemetry["semble_fallback_causes"] = sanitize_semble_fallback_reasons(
        parsed["semble_fallback_causes"]
    )
    # Per-run runtime fallback counts by call-site target; overwriting the key
    # keeps its place in the row.
    telemetry["semble_fallback_targets"] = sanitize_semble_fallback_targets(
        parsed["semble_fallback_targets"]
    )
    telemetry["semble_bootstrap_failed_stages"] = sanitize_semble_bootstrap_failed_stages(
        parsed["semble_bootstrap_failed_stages"]
    )
    telemetry["semble_bootstrap_install_details"] = sanitize_semble_bootstrap_install_details(
        parsed["semble_bootstrap_install_details"]
    )
    telemetry["log_parsed"] = True
    return telemetry


def aggregate_run_cost_telemetry(runs: list[dict[str, Any]]) -> dict[str, Any]:
    aggregate = {
        "runs_with_log_telemetry": 0,
        "wall_clock_sample_count": 0,
        "cache_hit_rate": None,
        "claude_cache_hit_rate": None,
        "cache_hit_rate_usage_available": None,
        "cache_hit_rate_coverage": None,
        "wall_clock_p50_ms": None,
        "wall_clock_p99_ms": None,
        "wall_clock_samples_ms": [],
    }
    for field in AGGREGATABLE_COST_FIELDS:
        aggregate[field] = 0
    # claude_cost_usd is a float; _to_int would truncate it, so it is summed
    # separately and re-sanitised with _claude_cost (non-negative, finite).
    aggregate["claude_cost_usd"] = 0.0
    # Fresh dicts that only receive int additions, so they never alias rows.
    for reason_map_field in FALLBACK_REASON_MAP_FIELDS:
        aggregate[reason_map_field] = {}

    for run in runs:
        telemetry = run.get("cost_telemetry")
        if not isinstance(telemetry, dict) or telemetry.get("log_parsed") is not True:
            continue
        aggregate["runs_with_log_telemetry"] += 1
        for reason_map_field in FALLBACK_REASON_MAP_FIELDS:
            _merge_fallback_reason_map(aggregate[reason_map_field], telemetry.get(reason_map_field))
        for field in AGGREGATABLE_COST_FIELDS:
            aggregate[field] += _to_int(telemetry.get(field), 0)
        if (
            "or_usage_available_prompt_tokens" not in telemetry
            and _to_int(telemetry.get("or_usage_unavailable_calls"), 0) == 0
        ):
            # Telemetry written before the usage-available split: with no
            # usage-less calls its strict totals are the usage-available totals.
            aggregate["or_usage_available_prompt_tokens"] += _to_int(telemetry.get("or_prompt_tokens"), 0)
            aggregate["or_usage_available_cache_write_tokens"] += _to_int(telemetry.get("or_cache_write_tokens"), 0)
            aggregate["or_usage_available_cache_read_tokens"] += _to_int(telemetry.get("or_cache_read_tokens"), 0)
        for fallback_server in ("semble", "serena"):
            # Telemetry written before the reason split did not tell disabled
            # fallbacks apart: count all of its fallbacks as not disabled.
            if f"{fallback_server}_fallbacks_excluding_disabled" not in telemetry:
                aggregate[f"{fallback_server}_fallbacks_excluding_disabled"] += _to_int(
                    telemetry.get(f"{fallback_server}_fallbacks"), 0
                )
        aggregate["claude_cost_usd"] += _claude_cost(telemetry.get("claude_cost_usd"))
        sample_ms = _to_int(telemetry.get("wall_clock_p99_ms"), 0)
        if sample_ms <= 0:
            sample_ms = _to_int(telemetry.get("wall_clock_p50_ms"), 0)
        if sample_ms > 0:
            aggregate["wall_clock_samples_ms"].append(sample_ms)

    aggregate["claude_cost_usd"] = round(aggregate["claude_cost_usd"], 6)
    aggregate["cache_hit_rate"] = compute_cache_hit_rate(aggregate)
    aggregate["cache_hit_rate_usage_available"] = compute_cache_hit_rate_usage_available(aggregate)
    aggregate["cache_hit_rate_coverage"] = compute_cache_hit_rate_coverage(aggregate)
    aggregate["claude_cache_hit_rate"] = compute_claude_cache_hit_rate(aggregate)
    aggregate["wall_clock_sample_count"] = len(aggregate["wall_clock_samples_ms"])
    aggregate["wall_clock_p50_ms"] = _percentile_int(aggregate["wall_clock_samples_ms"], 50)
    aggregate["wall_clock_p99_ms"] = _percentile_int(aggregate["wall_clock_samples_ms"], 99)
    aggregate.pop("wall_clock_samples_ms", None)
    return aggregate


def gh(args: List[str]) -> Optional[str]:
    """Run gh and return stdout, or None on failure (stderr to our stderr)."""
    try:
        r = subprocess.run(
            ["gh", *args], capture_output=True, text=True, check=True
        )
        return r.stdout
    except FileNotFoundError:
        sys.stderr.write("ERROR: `gh` not found in PATH. Install GitHub CLI.\n")
        sys.exit(2)
    except subprocess.CalledProcessError as e:
        sys.stderr.write(
            f"  gh failed ({' '.join(args)[:80]}...): "
            f"{(e.stderr or '').strip()[:200]}\n"
        )
        return None


def list_runs(repo: str, workflow: str, limit: int, since: Optional[str]) -> List[dict]:
    out = gh([
        "run", "list",
        "-R", repo,
        "--workflow", workflow,
        "--limit", str(limit),
        "--json",
        "databaseId,attempt,workflowName,createdAt,startedAt,updatedAt,conclusion,event,headBranch,status",
    ])
    if not out:
        return []
    runs = json.loads(out)
    if since:
        runs = [r for r in runs if r.get("createdAt", "") >= since]
    return runs


def parse_log(log: str, *, fallback_wall_clock_ms: int | None = None, run_key: str | None = None) -> dict:
    """Return aggregated token counts and per-call breakdown for one run."""
    out = {
        "codex_tokens_used": 0,
        "codex_calls": 0,
        "claude_calls": 0,
        "claude_input_tokens": 0,
        "claude_output_tokens": 0,
        "claude_cache_write_tokens": 0,
        "claude_cache_read_tokens": 0,
        "claude_num_turns": 0,
        "claude_duration_ms": 0,
        "claude_cost_usd": 0.0,
        "claude_models": defaultdict(lambda: defaultdict(float)),
        "or_prompt_tokens": 0,
        "or_completion_tokens": 0,
        "or_total_tokens": 0,
        "or_cache_write_tokens": 0,
        "or_cache_read_tokens": 0,
        "or_calls": 0,
        "or_usage_available_calls": 0,
        "or_usage_unavailable_calls": 0,
        "or_usage_available_prompt_tokens": 0,
        "or_usage_available_cache_write_tokens": 0,
        "or_usage_available_cache_read_tokens": 0,
        "or_phases": defaultdict(lambda: defaultdict(int)),
        "semble_query_calls": 0,
        "semble_query_bytes": 0,
        "semble_fallbacks": 0,
        "semble_contract_test_fallbacks": 0,
        "semble_runtime_fallbacks": 0,
        "semble_bootstraps": 0,
        "semble_bootstraps_failed": 0,
        "semble_bootstraps_unused": 0,
        "semble_bootstrap_ms_total": 0,
        "semble_sources_total": 0,
        "semble_static_dup_bytes_total": 0,
        "semble_echo_lines_dropped": 0,
        "semble_targets": defaultdict(lambda: defaultdict(int)),
        "semble_fallbacks_excluding_disabled": 0,
        "semble_fallback_reasons": defaultdict(int),
        "semble_fallback_causes": defaultdict(int),
        "serena_query_calls": 0,
        "serena_query_response_bytes": 0,
        "serena_query_tool_calls": 0,
        "serena_query_ms": 0,
        "serena_fallbacks": 0,
        "serena_probe_ok": 0,
        "serena_probe_failed": 0,
        "serena_probe_skipped": 0,
        "serena_targets": defaultdict(lambda: defaultdict(int)),
        "serena_tools": defaultdict(lambda: defaultdict(int)),
        "serena_fallbacks_excluding_disabled": 0,
        "serena_fallback_reasons": defaultdict(int),
        "other_mcp": defaultdict(lambda: defaultdict(int)),
        "break_glass_count": 0,
        "context_budget_warn_count": 0,
        "cache_hit_rate": None,
        "claude_cache_hit_rate": None,
        "cache_hit_rate_usage_available": None,
        "cache_hit_rate_coverage": None,
        "wall_clock_p50_ms": None,
        "wall_clock_p99_ms": None,
    }
    wall_clock_samples_ms: list[int] = []
    # Staged Semble lazy-bootstrap failures, counted per source and merged per
    # stage with max() below: each failure emits at most one staged
    # SEMBLE_BOOTSTRAP line and exactly one staged SEMBLE_FALLBACK line.
    bootstrap_failed_stage_counts: Dict[str, int] = defaultdict(int)
    fallback_failed_stage_counts: Dict[str, int] = defaultdict(int)
    # `install_detail=` tokens of staged install_unavailable failures. Only the
    # SEMBLE_BOOTSTRAP line carries the field, so no max() merge is needed.
    bootstrap_install_detail_counts: Dict[str, int] = defaultdict(int)

    for m in CODEX_TOKENS_RE.finditer(log):
        try:
            out["codex_tokens_used"] += int(m.group(1).replace(",", ""))
            out["codex_calls"] += 1
        except ValueError:
            continue

    for m in OPENROUTER_RE.finditer(log):
        pt = _to_int(m.group("pt"))
        ct = _to_int(m.group("ct"))
        tt = _to_int(m.group("tt"))
        cw = _to_int(m.group("cw"))
        cr = _to_int(m.group("cr"))
        out["or_prompt_tokens"] += pt
        out["or_completion_tokens"] += ct
        out["or_total_tokens"] += tt
        out["or_cache_write_tokens"] += cw
        out["or_cache_read_tokens"] += cr
        out["or_calls"] += 1
        explicit_availability = (m.group("available") or "").lower()
        usage_values = (m.group("pt"), m.group("ct"), m.group("tt"), m.group("cw"), m.group("cr"))
        usage_available = explicit_availability != "false" and all(
            re.fullmatch(r"[0-9][0-9,]*", value) for value in usage_values
        )
        availability_field = (
            "or_usage_available_calls" if usage_available else "or_usage_unavailable_calls"
        )
        out[availability_field] += 1
        if usage_available:
            out["or_usage_available_prompt_tokens"] += pt
            out["or_usage_available_cache_write_tokens"] += cw
            out["or_usage_available_cache_read_tokens"] += cr
        phase = m.group("phase")
        out["or_phases"][phase]["prompt_tokens"] += pt
        out["or_phases"][phase]["completion_tokens"] += ct
        out["or_phases"][phase]["total_tokens"] += tt
        out["or_phases"][phase]["calls"] += 1

    for line in log.splitlines():
        if run_key and (SEMBLE_QUERY_RE.search(line) or SEMBLE_FALLBACK_RE.search(line) or SEMBLE_BOOTSTRAP_RE.search(line) or SERENA_QUERY_RE.search(line) or SERENA_FALLBACK_RE.search(line) or SERENA_PROBE_RE.search(line)):
            line_run = _extract_log_field(line, "run")
            if line_run is not None and line_run != run_key:
                out["semble_echo_lines_dropped"] += 1
                continue
        claude_event = parse_claude_result_line(line)
        if claude_event is not None:
            usage = claude_event["usage"]
            out["claude_calls"] += 1
            for field, key in CLAUDE_USAGE_FIELDS:
                out[key] += _to_int(usage.get(field), 0)
            out["claude_num_turns"] += _claude_count(claude_event.get("num_turns"))
            out["claude_duration_ms"] += _claude_count(claude_event.get("duration_ms"))
            out["claude_cost_usd"] += _claude_cost(claude_event.get("total_cost_usd"))
            model_usage = claude_event.get("modelUsage")
            if isinstance(model_usage, dict):
                for model, vals in model_usage.items():
                    if not isinstance(vals, dict):
                        continue
                    bucket = out["claude_models"][str(model)]
                    bucket["calls"] += 1
                    bucket["input_tokens"] += _to_int(vals.get("inputTokens"), 0)
                    bucket["output_tokens"] += _to_int(vals.get("outputTokens"), 0)
                    bucket["cache_read_tokens"] += _to_int(vals.get("cacheReadInputTokens"), 0)
                    bucket["cache_write_tokens"] += _to_int(vals.get("cacheCreationInputTokens"), 0)
                    bucket["cost_usd"] += _claude_cost(vals.get("costUSD"))
            continue

        if BREAK_GLASS_RE.search(line):
            out["break_glass_count"] += 1

        if CONTEXT_BUDGET_WARN_RE.search(line):
            out["context_budget_warn_count"] += 1

        validated_mcp_event = validated_mcp_telemetry_event(line)
        if validated_mcp_event == ("SEMBLE", "query"):
            target = _extract_log_field(line, "target") or "unknown"
            logged_bytes = _to_int(_extract_log_field(line, "bytes") or "0")
            out["semble_query_calls"] += 1
            out["semble_query_bytes"] += logged_bytes
            out["semble_sources_total"] += _to_int(_extract_log_field(line, "sources") or "0")
            out["semble_static_dup_bytes_total"] += _to_int(_extract_log_field(line, "static_dup_bytes") or "0")
            out["semble_targets"][target]["query_calls"] += 1
            out["semble_targets"][target]["bytes"] += logged_bytes
        elif validated_mcp_event == ("SEMBLE", "bootstrap"):
            out["semble_bootstraps"] += 1
            out["semble_bootstraps_failed"] += int(_extract_log_field(line, "state") == "failed")
            if _extract_log_field(line, "state") == "failed" and not _is_contract_test_semble_line(line):
                bootstrap_stage_class = _semble_bootstrap_failed_stage_class(line)
                if bootstrap_stage_class is not None:
                    bootstrap_failed_stage_counts[bootstrap_stage_class] += 1
                bootstrap_install_detail_class = _semble_bootstrap_install_detail_class(line)
                if bootstrap_install_detail_class is not None:
                    bootstrap_install_detail_counts[bootstrap_install_detail_class] += 1
            out["semble_bootstrap_ms_total"] += _to_int(_extract_log_field(line, "install_ms") or "0") + _to_int(_extract_log_field(line, "index_ms") or "0")
        elif validated_mcp_event == ("SEMBLE", "fallback"):
            target = _extract_log_field(line, "target") or "unknown"
            out["semble_fallbacks"] += 1
            out["semble_targets"][target]["fallbacks"] += 1
            semble_is_contract_test = _is_contract_test_semble_line(line)
            if semble_is_contract_test:
                out["semble_contract_test_fallbacks"] += 1
                out["semble_targets"][target]["contract_test_fallbacks"] += 1
            else:
                out["semble_runtime_fallbacks"] += 1
                out["semble_targets"][target]["runtime_fallbacks"] += 1
            # semble_fallbacks_excluding_disabled counts only runtime
            # (non-contract-test), non-disabled fallbacks; field names and types
            # are unchanged (§10), only the counting semantics. Contract-test
            # lines are bucketed under the fixed reason class "contract-test"
            # instead of their parsed reason, so the reason-map total still
            # equals semble_fallbacks and real reasons are not polluted.
            if semble_is_contract_test:
                _bump_fallback_reason(out["semble_fallback_reasons"], SEMBLE_CONTRACT_TEST_REASON_CLASS)
            else:
                semble_reason_class = _fallback_reason_class(line)
                _bump_fallback_reason(out["semble_fallback_reasons"], semble_reason_class)
                if semble_reason_class == "lazy-bootstrap-failed":
                    fallback_stage_class = _semble_bootstrap_failed_stage_class(line)
                    if fallback_stage_class is not None:
                        fallback_failed_stage_counts[fallback_stage_class] += 1
                # semble_query_block reports a switched-off Semble as
                # `reason=binary-unavailable cause=disabled` (scripts/semble_helpers.sh,
                # issue #11163), so the additive cause= field also marks it disabled.
                if semble_reason_class != "disabled" and _extract_log_field(line, "cause") != "disabled":
                    out["semble_fallbacks_excluding_disabled"] += 1
                # Per-cause counts for runtime binary-unavailable fallbacks
                # (scripts/semble_helpers.sh emits `cause=`). Additive map;
                # semble_fallback_reasons keys keep their meaning (§10).
                # Contract-test lines take the branch above and never count.
                if semble_reason_class == "binary-unavailable":
                    semble_cause_class = _semble_fallback_cause_class(line)
                    if semble_cause_class is not None:
                        _bump_fallback_reason(out["semble_fallback_causes"], semble_cause_class)
        elif validated_mcp_event == ("SERENA", "query"):
            target = _extract_log_field(line, "target") or "unknown"
            tool = _extract_log_field(line, "tool") or "unknown"
            response_bytes = _to_int(_extract_log_field(line, "response_bytes") or "0")
            tool_calls = _to_int(_extract_log_field(line, "calls") or "0")
            ms = _to_int(_extract_log_field(line, "ms") or "0")
            out["serena_query_calls"] += 1
            out["serena_query_response_bytes"] += response_bytes
            out["serena_query_tool_calls"] += tool_calls
            out["serena_query_ms"] += ms
            out["serena_targets"][target]["query_calls"] += 1
            out["serena_targets"][target]["response_bytes"] += response_bytes
            out["serena_targets"][target]["tool_calls"] += tool_calls
            out["serena_targets"][target]["ms"] += ms
            out["serena_tools"][tool]["calls"] += tool_calls
            out["serena_tools"][tool]["response_bytes"] += response_bytes
            out["serena_tools"][tool]["ms"] += ms
        elif validated_mcp_event == ("SERENA", "fallback"):
            target = _extract_log_field(line, "target") or "unknown"
            out["serena_fallbacks"] += 1
            out["serena_targets"][target]["fallbacks"] += 1
            serena_reason_class = _fallback_reason_class(line)
            _bump_fallback_reason(out["serena_fallback_reasons"], serena_reason_class)
            if serena_reason_class != "disabled":
                out["serena_fallbacks_excluding_disabled"] += 1
        elif validated_mcp_event == ("SERENA", "probe"):
            target = _extract_log_field(line, "target") or "unknown"
            result = (_extract_log_field(line, "result") or "").lower()
            if result not in ("ok", "failed", "skipped"):
                continue
            out[f"serena_probe_{result}"] += 1
            out["serena_targets"][target][f"probe_{result}"] += 1
        elif validated_mcp_event is not None:
            server, kind = validated_mcp_event
            if kind == "query":
                out["other_mcp"][server]["query_calls"] += 1
                bytes_value = _extract_log_field(line, "bytes")
                if bytes_value is not None:
                    out["other_mcp"][server]["query_bytes"] += _to_int(bytes_value)
                response_bytes = _extract_log_field(line, "response_bytes")
                if response_bytes is not None:
                    out["other_mcp"][server]["query_response_bytes"] += _to_int(
                        response_bytes
                    )
            elif kind == "fallback":
                out["other_mcp"][server]["fallbacks"] += 1
            else:
                result = (_extract_log_field(line, "result") or "").lower()
                if result not in ("ok", "failed", "skipped"):
                    continue
                out["other_mcp"][server][f"probe_{result}"] += 1

    if fallback_wall_clock_ms and fallback_wall_clock_ms > 0:
        wall_clock_samples_ms.append(fallback_wall_clock_ms)

    if out["semble_query_calls"] == 0:
        out["semble_bootstraps_unused"] = out["semble_bootstraps"]
    out["cache_hit_rate"] = compute_cache_hit_rate(out)
    out["cache_hit_rate_usage_available"] = compute_cache_hit_rate_usage_available(out)
    out["cache_hit_rate_coverage"] = compute_cache_hit_rate_coverage(out)
    out["claude_cache_hit_rate"] = compute_claude_cache_hit_rate(out)
    out["wall_clock_p50_ms"] = _percentile_int(wall_clock_samples_ms, 50)
    out["wall_clock_p99_ms"] = _percentile_int(wall_clock_samples_ms, 99)

    out["or_phases"] = {p: dict(v) for p, v in out["or_phases"].items()}
    out["claude_cost_usd"] = round(out["claude_cost_usd"], 6)
    out["claude_models"] = {m: dict(v) for m, v in out["claude_models"].items()}
    out["semble_targets"] = {p: dict(v) for p, v in out["semble_targets"].items()}
    # Runtime only: contract-test fallbacks are synthetic CI noise and are
    # already split out into contract_test_fallbacks. Zero entries are omitted.
    out["semble_fallback_targets"] = {
        t: v.get("runtime_fallbacks", 0)
        for t, v in out["semble_targets"].items()
        if v.get("runtime_fallbacks", 0) > 0
    }
    # Runtime only (contract-test lines are skipped above); zero entries omitted.
    out["semble_bootstrap_failed_stages"] = {}
    for failed_stage in list(bootstrap_failed_stage_counts) + list(fallback_failed_stage_counts):
        failed_stage_count = max(
            bootstrap_failed_stage_counts.get(failed_stage, 0),
            fallback_failed_stage_counts.get(failed_stage, 0),
        )
        if failed_stage_count > 0:
            out["semble_bootstrap_failed_stages"][failed_stage] = failed_stage_count
    # Runtime only, like semble_bootstrap_failed_stages; zero entries omitted.
    out["semble_bootstrap_install_details"] = {
        install_detail: install_detail_count
        for install_detail, install_detail_count in bootstrap_install_detail_counts.items()
        if install_detail_count > 0
    }
    out["serena_targets"] = {p: dict(v) for p, v in out["serena_targets"].items()}
    out["serena_tools"] = {p: dict(v) for p, v in out["serena_tools"].items()}
    out["semble_fallback_reasons"] = dict(out["semble_fallback_reasons"])
    out["semble_fallback_causes"] = dict(out["semble_fallback_causes"])
    out["serena_fallback_reasons"] = dict(out["serena_fallback_reasons"])
    out["other_mcp"] = {s: dict(v) for s, v in out["other_mcp"].items()}
    return out


def fmt(n: int) -> str:
    return f"{n:,}" if n else "-"


def fmt_rate(value: float | None) -> str:
    if value is None:
        return "N/A"
    return f"{value:.1%}"


def fmt_ms(value: int | None) -> str:
    if value is None:
        return "N/A"
    return f"{value:,}"


def fmt_cache_tokens(value: int, unavailable_calls: int) -> str:
    if unavailable_calls > 0:
        return "N/A"
    return fmt(value)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--repo", default="shubhodeep1/coding-workflows",
                    help="owner/repo (default: %(default)s)")
    ap.add_argument("--limit", type=int, default=5,
                    help="runs per workflow (default: 5; logs are big — start small)")
    ap.add_argument("--workflows", default=",".join(DEFAULT_WORKFLOWS),
                    help="comma-separated workflow files (default: all AI workflows)")
    ap.add_argument("--since", help="ISO date YYYY-MM-DD; skip runs older than this")
    ap.add_argument("--json", default="cost_audit_report.json",
                    help="output JSON path (default: %(default)s)")
    args = ap.parse_args()

    workflows = [w.strip() for w in args.workflows.split(",") if w.strip()]
    per_wf: Dict[str, dict] = {}
    per_run: List[dict] = []

    for wf in workflows:
        sys.stderr.write(f"\n=== {wf} ===\n")
        runs = list_runs(args.repo, wf, args.limit, args.since)
        sys.stderr.write(f"  {len(runs)} run(s)\n")

        agg = {
            "run_count": len(runs),
            "runs_with_data": 0,
            "codex_tokens_used": 0,
            "codex_calls": 0,
            "claude_calls": 0,
            "claude_input_tokens": 0,
            "claude_output_tokens": 0,
            "claude_cache_write_tokens": 0,
            "claude_cache_read_tokens": 0,
            "claude_num_turns": 0,
            "claude_duration_ms": 0,
            "claude_cost_usd": 0.0,
            "claude_models": defaultdict(lambda: defaultdict(float)),
            "or_prompt_tokens": 0,
            "or_completion_tokens": 0,
            "or_total_tokens": 0,
            "or_cache_write_tokens": 0,
            "or_cache_read_tokens": 0,
            "or_calls": 0,
            "or_usage_available_calls": 0,
            "or_usage_unavailable_calls": 0,
            "or_usage_available_prompt_tokens": 0,
            "or_usage_available_cache_write_tokens": 0,
            "or_usage_available_cache_read_tokens": 0,
            "or_phases": defaultdict(lambda: defaultdict(int)),
            "semble_query_calls": 0,
            "semble_query_bytes": 0,
            "semble_fallbacks": 0,
            "semble_contract_test_fallbacks": 0,
            "semble_runtime_fallbacks": 0,
            "semble_bootstraps": 0,
            "semble_bootstraps_failed": 0,
            "semble_bootstraps_unused": 0,
            "semble_bootstrap_ms_total": 0,
            "semble_sources_total": 0,
            "semble_static_dup_bytes_total": 0,
            "semble_echo_lines_dropped": 0,
            "semble_targets": defaultdict(lambda: defaultdict(int)),
            "semble_fallbacks_excluding_disabled": 0,
            "semble_fallback_reasons": defaultdict(int),
            "semble_fallback_causes": defaultdict(int),
            "serena_query_calls": 0,
            "serena_query_response_bytes": 0,
            "serena_query_tool_calls": 0,
            "serena_query_ms": 0,
            "serena_fallbacks": 0,
            "serena_probe_ok": 0,
            "serena_probe_failed": 0,
            "serena_probe_skipped": 0,
            "serena_targets": defaultdict(lambda: defaultdict(int)),
            "serena_tools": defaultdict(lambda: defaultdict(int)),
            "serena_fallbacks_excluding_disabled": 0,
            "serena_fallback_reasons": defaultdict(int),
            "other_mcp": defaultdict(lambda: defaultdict(int)),
            "break_glass_count": 0,
            "context_budget_warn_count": 0,
            "cache_hit_rate": None,
            "claude_cache_hit_rate": None,
            "cache_hit_rate_usage_available": None,
            "cache_hit_rate_coverage": None,
            "wall_clock_p50_ms": None,
            "wall_clock_p99_ms": None,
            "wall_clock_samples_ms": [],
        }

        for i, r in enumerate(runs, 1):
            rid = r["databaseId"]
            sys.stderr.write(
                f"  [{i}/{len(runs)}] run {rid} {r.get('createdAt','')[:19]} "
                f"{r.get('conclusion') or r.get('status','?')} ... "
            )
            sys.stderr.flush()
            log = gh(["run", "view", str(rid), "-R", args.repo, "--log"])
            if log is None:
                sys.stderr.write("skip (log unavailable)\n")
                continue
            fallback_wall_clock_ms = _duration_ms_from_run(r)
            attempt = r.get("attempt")
            run_key = f"{rid}-{attempt}" if type(attempt) is int and attempt > 0 else None
            parsed = parse_log(log, fallback_wall_clock_ms=fallback_wall_clock_ms, run_key=run_key)
            if (
                parsed["codex_tokens_used"]
                or parsed["claude_calls"]
                or parsed["or_calls"]
                or parsed["semble_query_calls"]
                or parsed["semble_fallbacks"]
                or parsed["semble_bootstraps"]
                or parsed["serena_query_calls"]
                or parsed["serena_fallbacks"]
                or parsed["serena_probe_ok"]
                or parsed["serena_probe_failed"]
                or parsed["serena_probe_skipped"]
                or parsed["break_glass_count"]
                or parsed["context_budget_warn_count"]
                or parsed["other_mcp"]
            ):
                agg["runs_with_data"] += 1
            if fallback_wall_clock_ms and fallback_wall_clock_ms > 0:
                agg["wall_clock_samples_ms"].append(fallback_wall_clock_ms)
            for k in ("codex_tokens_used", "codex_calls", "or_prompt_tokens",
                      "or_completion_tokens", "or_total_tokens",
                      "or_cache_write_tokens", "or_cache_read_tokens",
                      "or_calls", "or_usage_available_calls",
                      "or_usage_unavailable_calls", "semble_query_calls",
                      "semble_query_bytes", "semble_fallbacks",
                      "semble_contract_test_fallbacks", "semble_runtime_fallbacks",
                      "semble_bootstraps", "semble_bootstraps_failed", "semble_bootstraps_unused",
                      "semble_bootstrap_ms_total", "semble_sources_total",
                      "semble_static_dup_bytes_total", "semble_echo_lines_dropped",
                      "serena_query_calls", "serena_query_response_bytes",
                      "serena_query_tool_calls", "serena_query_ms",
                      "serena_fallbacks", "serena_probe_ok",
                      "serena_probe_failed", "serena_probe_skipped",
                      "break_glass_count", "context_budget_warn_count",
                      "or_usage_available_prompt_tokens",
                      "or_usage_available_cache_write_tokens",
                      "or_usage_available_cache_read_tokens",
                      "semble_fallbacks_excluding_disabled",
                      "serena_fallbacks_excluding_disabled"):
                agg[k] += parsed[k]
            for k in CLAUDE_COUNT_KEYS:
                agg[k] += parsed[k]
            agg["claude_cost_usd"] += parsed["claude_cost_usd"]
            for model, vals in parsed["claude_models"].items():
                for k, v in vals.items():
                    agg["claude_models"][model][k] += v
            for phase, vals in parsed["or_phases"].items():
                for k, v in vals.items():
                    agg["or_phases"][phase][k] += v
            for target, vals in parsed["semble_targets"].items():
                for k, v in vals.items():
                    agg["semble_targets"][target][k] += v
            for target, vals in parsed["serena_targets"].items():
                for k, v in vals.items():
                    agg["serena_targets"][target][k] += v
            for tool, vals in parsed["serena_tools"].items():
                for k, v in vals.items():
                    agg["serena_tools"][tool][k] += v
            for reason_key, reason_count in parsed["semble_fallback_reasons"].items():
                _bump_fallback_reason(agg["semble_fallback_reasons"], reason_key, reason_count)
            for reason_key, reason_count in parsed["serena_fallback_reasons"].items():
                _bump_fallback_reason(agg["serena_fallback_reasons"], reason_key, reason_count)
            for cause_key, cause_count in parsed["semble_fallback_causes"].items():
                _bump_fallback_reason(agg["semble_fallback_causes"], cause_key, cause_count)
            for server, vals in parsed["other_mcp"].items():
                for k, v in vals.items():
                    agg["other_mcp"][server][k] += v
            per_run.append({
                "workflow": wf,
                "run_id": rid,
                "created_at": r.get("createdAt"),
                "started_at": r.get("startedAt"),
                "updated_at": r.get("updatedAt"),
                "conclusion": r.get("conclusion"),
                "head_branch": r.get("headBranch"),
                **{k: parsed[k] for k in (
                    "codex_tokens_used", "codex_calls", "or_prompt_tokens",
                    "or_completion_tokens", "or_total_tokens",
                    "or_cache_write_tokens", "or_cache_read_tokens", "or_calls",
                    "or_usage_available_calls", "or_usage_unavailable_calls",
                    "semble_query_calls", "semble_query_bytes", "semble_fallbacks",
                    "semble_contract_test_fallbacks", "semble_runtime_fallbacks",
                    "semble_bootstraps", "semble_bootstraps_failed", "semble_bootstraps_unused",
                    "semble_bootstrap_ms_total", "semble_sources_total",
                    "semble_static_dup_bytes_total", "semble_echo_lines_dropped",
                    "serena_query_calls", "serena_query_response_bytes",
                    "serena_query_tool_calls", "serena_query_ms",
                    "serena_fallbacks", "serena_probe_ok",
                    "serena_probe_failed", "serena_probe_skipped",
                    "break_glass_count", "context_budget_warn_count",
                    "cache_hit_rate", "wall_clock_p50_ms", "wall_clock_p99_ms",
                    "claude_cache_hit_rate",
                    "cache_hit_rate_usage_available", "cache_hit_rate_coverage",
                    "or_usage_available_prompt_tokens",
                    "or_usage_available_cache_write_tokens",
                    "or_usage_available_cache_read_tokens",
                    "semble_fallbacks_excluding_disabled",
                    "serena_fallbacks_excluding_disabled",
                )},
                **{k: parsed[k] for k in CLAUDE_COUNT_KEYS},
                "claude_cost_usd": parsed["claude_cost_usd"],
                "claude_models": parsed["claude_models"],
                "semble_targets": parsed["semble_targets"],
                "serena_targets": parsed["serena_targets"],
                "serena_tools": parsed["serena_tools"],
                "semble_fallback_reasons": parsed["semble_fallback_reasons"],
                "serena_fallback_reasons": parsed["serena_fallback_reasons"],
                "semble_fallback_causes": parsed["semble_fallback_causes"],
                "semble_bootstrap_failed_stages": parsed["semble_bootstrap_failed_stages"],
                "semble_bootstrap_install_details": parsed["semble_bootstrap_install_details"],
                "other_mcp": parsed["other_mcp"],
            })
            sys.stderr.write(
                f"codex={fmt(parsed['codex_tokens_used'])} "
                f"or_total={fmt(parsed['or_total_tokens'])} "
                f"or_calls={parsed['or_calls']} "
                f"semble_bytes={fmt(parsed['semble_query_bytes'])} "
                f"semble_fallbacks={fmt(parsed['semble_fallbacks'])} "
                f"semble_contract_test={fmt(parsed['semble_contract_test_fallbacks'])} "
                f"serena_calls={fmt(parsed['serena_query_calls'])} "
                f"serena_fallbacks={fmt(parsed['serena_fallbacks'])} "
                f"serena_probe_failed={fmt(parsed['serena_probe_failed'])} "
                f"cache_hit={fmt_rate(parsed['cache_hit_rate'])} "
                f"wall_p99_ms={fmt_ms(parsed['wall_clock_p99_ms'])} "
                f"break_glass={fmt(parsed['break_glass_count'])} "
                f"context_warn={fmt(parsed['context_budget_warn_count'])} "
                f"other_mcp={len(parsed['other_mcp'])} "
                f"cache_hit_usage_available={fmt_rate(parsed['cache_hit_rate_usage_available'])} "
                f"cache_hit_coverage={fmt_rate(parsed['cache_hit_rate_coverage'])}\n"
            )

        agg["cache_hit_rate"] = compute_cache_hit_rate(agg)
        agg["cache_hit_rate_usage_available"] = compute_cache_hit_rate_usage_available(agg)
        agg["cache_hit_rate_coverage"] = compute_cache_hit_rate_coverage(agg)
        agg["claude_cache_hit_rate"] = compute_claude_cache_hit_rate(agg)
        agg["wall_clock_p50_ms"] = _percentile_int(agg["wall_clock_samples_ms"], 50)
        agg["wall_clock_p99_ms"] = _percentile_int(agg["wall_clock_samples_ms"], 99)
        agg.pop("wall_clock_samples_ms", None)
        agg["or_phases"] = {p: dict(v) for p, v in agg["or_phases"].items()}
        agg["claude_cost_usd"] = round(agg["claude_cost_usd"], 6)
        agg["claude_models"] = {m: dict(v) for m, v in agg["claude_models"].items()}
        agg["semble_targets"] = {p: dict(v) for p, v in agg["semble_targets"].items()}
        agg["serena_targets"] = {p: dict(v) for p, v in agg["serena_targets"].items()}
        agg["serena_tools"] = {p: dict(v) for p, v in agg["serena_tools"].items()}
        agg["semble_fallback_reasons"] = dict(agg["semble_fallback_reasons"])
        agg["serena_fallback_reasons"] = dict(agg["serena_fallback_reasons"])
        agg["semble_fallback_causes"] = dict(agg["semble_fallback_causes"])
        agg["other_mcp"] = {s: dict(v) for s, v in agg["other_mcp"].items()}
        per_wf[wf] = agg

    # Markdown summary on stdout
    print("\n# Cost audit summary\n")
    print(f"- Repo: `{args.repo}`")
    print(f"- Window: last {args.limit} run(s) per workflow"
          + (f" since {args.since}" if args.since else ""))
    print()
    print("| Workflow | runs | with_data | codex_tokens | codex_calls | "
          "or_prompt | or_completion | or_total | or_cache_write | "
          "or_cache_read | or_calls | cache_hit_rate | wall_clock_p50_ms | "
          "usage_available | usage_unavailable | wall_clock_p99_ms | break_glass | context_budget_warn | "
          "cache_hit_rate_usage_available | cache_hit_rate_coverage | claude_cache_hit_rate |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for wf, a in per_wf.items():
        print(
            f"| {wf} | {a['run_count']} | {a['runs_with_data']} | "
            f"{fmt(a['codex_tokens_used'])} | {fmt(a['codex_calls'])} | "
            f"{fmt(a['or_prompt_tokens'])} | {fmt(a['or_completion_tokens'])} | "
            f"{fmt(a['or_total_tokens'])} | {fmt(a['or_cache_write_tokens'])} | "
            f"{fmt_cache_tokens(a['or_cache_read_tokens'], a['or_usage_unavailable_calls'])} | "
            f"{fmt(a['or_calls'])} | "
            f"{fmt_rate(a['cache_hit_rate'])} | {fmt_ms(a['wall_clock_p50_ms'])} | "
            f"{fmt(a['or_usage_available_calls'])} | {fmt(a['or_usage_unavailable_calls'])} | "
            f"{fmt_ms(a['wall_clock_p99_ms'])} | {fmt(a['break_glass_count'])} | "
            f"{fmt(a['context_budget_warn_count'])} | "
            f"{fmt_rate(a['cache_hit_rate_usage_available'])} | "
            f"{fmt_rate(a['cache_hit_rate_coverage'])} | "
            f"{fmt_rate(a['claude_cache_hit_rate'])} |"
        )

    claude_workflows = [wf for wf, a in per_wf.items() if a["claude_calls"]]
    if claude_workflows:
        print("\n## Claude engine usage\n")
        print("| Workflow | claude_calls | input | output | cache_write | cache_read | cost_usd |")
        print("|---|---:|---:|---:|---:|---:|---:|")
        for wf in claude_workflows:
            a = per_wf[wf]
            print(
                f"| {wf} | {fmt(a['claude_calls'])} | {fmt(a['claude_input_tokens'])} | "
                f"{fmt(a['claude_output_tokens'])} | {fmt(a['claude_cache_write_tokens'])} | "
                f"{fmt(a['claude_cache_read_tokens'])} | {a['claude_cost_usd']:.4f} |"
            )
        print()

    # OpenRouter phase breakdown (review_autofix only emits phases)
    or_workflows = [wf for wf, a in per_wf.items() if a["or_phases"]]
    if or_workflows:
        print("\n## OpenRouter phase breakdown\n")
        for wf in or_workflows:
            print(f"### {wf}\n")
            print("| phase | calls | prompt | completion | total |")
            print("|---|---:|---:|---:|---:|")
            phases = per_wf[wf]["or_phases"]
            for phase in sorted(phases, key=lambda p: -phases[p].get("total_tokens", 0)):
                v = phases[phase]
                print(f"| {phase} | {fmt(v.get('calls', 0))} | "
                      f"{fmt(v.get('prompt_tokens', 0))} | "
                      f"{fmt(v.get('completion_tokens', 0))} | "
                      f"{fmt(v.get('total_tokens', 0))} |")
            print()

    semble_workflows = [
        wf for wf, a in per_wf.items()
        if a["semble_query_calls"] or a["semble_fallbacks"] or a["semble_bootstraps"]
    ]
    if semble_workflows:
        print("\n## Semble telemetry breakdown\n")
        print("| Workflow | query_calls | logged_bytes | fallbacks | contract_test_fallbacks | runtime_fallbacks |")
        print("|---|---:|---:|---:|---:|---:|")
        for wf in semble_workflows:
            a = per_wf[wf]
            print(
                f"| {wf} | {fmt(a['semble_query_calls'])} | "
                f"{fmt(a['semble_query_bytes'])} | {fmt(a['semble_fallbacks'])} | "
                f"{fmt(a['semble_contract_test_fallbacks'])} | {fmt(a['semble_runtime_fallbacks'])} |"
            )

        # Per-cause counts of runtime binary-unavailable fallbacks. Keys are
        # limited to [A-Za-z0-9_.-], so they are safe in Markdown; nothing is
        # printed when a workflow has no causes.
        semble_cause_lines = []
        for wf in semble_workflows:
            causes = per_wf[wf]["semble_fallback_causes"]
            if not causes:
                continue
            ordered_causes = sorted(causes, key=lambda c: (-causes[c], c))
            semble_cause_lines.append(
                f"- `{wf}` binary-unavailable causes: "
                + ", ".join(f"{c}={causes[c]}" for c in ordered_causes)
            )
        if semble_cause_lines:
            print()
            for cause_line in semble_cause_lines:
                print(cause_line)

        print("\n| Workflow | bootstraps | failed | unused | bootstrap_ms | sources | static_dup_bytes | echo_lines_dropped |")
        print("|---|---:|---:|---:|---:|---:|---:|---:|")
        for wf in semble_workflows:
            a = per_wf[wf]
            print(f"| {wf} | {fmt(a['semble_bootstraps'])} | {fmt(a['semble_bootstraps_failed'])} | "
                  f"{fmt(a['semble_bootstraps_unused'])} | {fmt(a['semble_bootstrap_ms_total'])} | "
                  f"{fmt(a['semble_sources_total'])} | {fmt(a['semble_static_dup_bytes_total'])} | "
                  f"{fmt(a['semble_echo_lines_dropped'])} |")

        print()
        for wf in semble_workflows:
            targets = per_wf[wf]["semble_targets"]
            if not targets:
                continue
            print(f"### {wf}\n")
            print("| target | query_calls | logged_bytes | fallbacks | contract_test_fallbacks | runtime_fallbacks |")
            print("|---|---:|---:|---:|---:|---:|")
            ordered_targets = sorted(
                targets,
                key=lambda t: (
                    -targets[t].get("bytes", 0),
                    -targets[t].get("query_calls", 0),
                    -targets[t].get("fallbacks", 0),
                    t,
                ),
            )
            for target in ordered_targets:
                vals = targets[target]
                print(
                    f"| {target} | {fmt(vals.get('query_calls', 0))} | "
                    f"{fmt(vals.get('bytes', 0))} | "
                    f"{fmt(vals.get('fallbacks', 0))} | "
                    f"{fmt(vals.get('contract_test_fallbacks', 0))} | "
                    f"{fmt(vals.get('runtime_fallbacks', 0))} |"
                )
            print()

    serena_workflows = [
        wf for wf, a in per_wf.items()
        if (
            a["serena_query_calls"]
            or a["serena_fallbacks"]
            or a["serena_probe_ok"]
            or a["serena_probe_failed"]
            or a["serena_probe_skipped"]
        )
    ]
    if serena_workflows:
        print("\n## Serena telemetry breakdown\n")
        print("| Workflow | query_calls | response_bytes | tool_calls | ms | "
              "fallbacks | probe_ok | probe_failed | probe_skipped |")
        print("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
        for wf in serena_workflows:
            a = per_wf[wf]
            print(
                f"| {wf} | {fmt(a['serena_query_calls'])} | "
                f"{fmt(a['serena_query_response_bytes'])} | "
                f"{fmt(a['serena_query_tool_calls'])} | "
                f"{fmt(a['serena_query_ms'])} | "
                f"{fmt(a['serena_fallbacks'])} | "
                f"{fmt(a['serena_probe_ok'])} | "
                f"{fmt(a['serena_probe_failed'])} | "
                f"{fmt(a['serena_probe_skipped'])} |"
            )

        print()
        for wf in serena_workflows:
            targets = per_wf[wf]["serena_targets"]
            tools = per_wf[wf]["serena_tools"]
            print(f"### {wf}\n")
            print("| target | query_calls | response_bytes | tool_calls | ms | fallbacks | "
                  "probe_ok | probe_failed | probe_skipped |")
            print("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
            ordered_targets = sorted(
                targets,
                key=lambda t: (
                    -targets[t].get("response_bytes", 0),
                    -targets[t].get("query_calls", 0),
                    t,
                ),
            )
            for target in ordered_targets:
                vals = targets[target]
                print(
                    f"| {target} | {fmt(vals.get('query_calls', 0))} | "
                    f"{fmt(vals.get('response_bytes', 0))} | "
                    f"{fmt(vals.get('tool_calls', 0))} | "
                    f"{fmt(vals.get('ms', 0))} | "
                    f"{fmt(vals.get('fallbacks', 0))} | "
                    f"{fmt(vals.get('probe_ok', 0))} | "
                    f"{fmt(vals.get('probe_failed', 0))} | "
                    f"{fmt(vals.get('probe_skipped', 0))} |"
                )

            if tools:
                print()
                print("#### tools\n")
                print("| tool | calls | response_bytes | ms |")
                print("|---|---:|---:|---:|")
                ordered_tools = sorted(
                    tools,
                    key=lambda t: (
                        -tools[t].get("response_bytes", 0),
                        -tools[t].get("calls", 0),
                        t,
                    ),
                )
                for tool in ordered_tools:
                    vals = tools[tool]
                    print(
                        f"| {tool} | {fmt(vals.get('calls', 0))} | "
                        f"{fmt(vals.get('response_bytes', 0))} | "
                        f"{fmt(vals.get('ms', 0))} |"
                    )
            print()

    other_mcp_workflows = [wf for wf, a in per_wf.items() if a["other_mcp"]]
    if other_mcp_workflows:
        print("\n## Other MCP servers observed\n")
        print("| Workflow | Server | query_calls | query_bytes | query_response_bytes | "
              "fallbacks | probe_ok | probe_failed | probe_skipped |")
        print("|---|---|---:|---:|---:|---:|---:|---:|---:|")
        for wf in other_mcp_workflows:
            servers = per_wf[wf]["other_mcp"]
            ordered_servers = sorted(
                servers,
                key=lambda s: (
                    -servers[s].get("query_response_bytes", 0),
                    -servers[s].get("query_bytes", 0),
                    -servers[s].get("query_calls", 0),
                    s,
                ),
            )
            for server in ordered_servers:
                vals = servers[server]
                print(
                    f"| {wf} | {server} | {fmt(vals.get('query_calls', 0))} | "
                    f"{fmt(vals.get('query_bytes', 0))} | "
                    f"{fmt(vals.get('query_response_bytes', 0))} | "
                    f"{fmt(vals.get('fallbacks', 0))} | "
                    f"{fmt(vals.get('probe_ok', 0))} | "
                    f"{fmt(vals.get('probe_failed', 0))} | "
                    f"{fmt(vals.get('probe_skipped', 0))} |"
                )

    payload = {
        "repo": args.repo,
        "limit": args.limit,
        "since": args.since,
        "per_workflow": per_wf,
        "per_run": per_run,
    }
    with open(args.json, "w") as f:
        json.dump(payload, f, indent=2, default=str)
    sys.stderr.write(f"\nWrote per-run JSON to {args.json}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
