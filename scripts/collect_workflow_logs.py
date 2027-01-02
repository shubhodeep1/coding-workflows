#!/usr/bin/env python3
"""Collect GitHub Actions run/job telemetry for core AI workflow families."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import time
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    from ai_memory_lib import (
        get_workflow_log_analysis_cache,
        persist_memory_operation,
        put_workflow_log_analysis_cache,
        read_memory_root_from_branch,
        resolve_memory_root_dir,
    )
except ModuleNotFoundError:
    from scripts.ai_memory_lib import (
        get_workflow_log_analysis_cache,
        persist_memory_operation,
        put_workflow_log_analysis_cache,
        read_memory_root_from_branch,
        resolve_memory_root_dir,
    )

try:
    from cost_audit import (
        BREAK_GLASS_RE,
        CODEX_TOKENS_HEADER_RE,
        CONTEXT_BUDGET_WARN_RE,
        OPENROUTER_RE,
        aggregate_run_cost_telemetry,
        build_run_cost_telemetry,
        validated_mcp_telemetry_event,
        # Claude stream-json result parser and value guards cost_audit.parse_log
        # uses for claude_cost_usd / claude_num_turns / claude_duration_ms;
        # reused per step by _claude_cost_by_step_from_full_logs (Refs #12635).
        parse_claude_result_line,
        _claude_cost,
        _claude_count,
    )
except ModuleNotFoundError:
    from scripts.cost_audit import (
        BREAK_GLASS_RE,
        CODEX_TOKENS_HEADER_RE,
        CONTEXT_BUDGET_WARN_RE,
        OPENROUTER_RE,
        aggregate_run_cost_telemetry,
        build_run_cost_telemetry,
        validated_mcp_telemetry_event,
        # Claude stream-json result parser and value guards cost_audit.parse_log
        # uses for claude_cost_usd / claude_num_turns / claude_duration_ms;
        # reused per step by _claude_cost_by_step_from_full_logs (Refs #12635).
        parse_claude_result_line,
        _claude_cost,
        _claude_count,
    )

SCHEMA_VERSION = "workflow_log_collector.v2"
LOG_EXPORT_CATEGORIES = ("errors", "slow", "recent")
LOG_EXCERPT_MAX_CHARS = 4000
SLOW_RUNS_PER_REPO = 10
# wfopt-2026-12-28 S2: default cap on extra jobs-API calls main() spends on the
# slowest successful trusted runs (0 disables). Successful runs otherwise get
# jobs_fetch_status="not_required" and carry no slowest_step / runner wait.
DEFAULT_SLOW_JOBS_MAX = 20
DEFAULT_SUCCESS_SAMPLE_RATE = 0.07
# Upper bound on the slots select_notable_runs_for_logs() reserves for sampled
# successful runs when notable runs would otherwise fill --max-log-runs.
SUCCESS_SAMPLE_MAX_RESERVE_FRACTION = 0.1
LOG_ARCHIVE_FETCH_RETRIES = 3
LOG_ARCHIVE_FETCH_BACKOFF_SECONDS = 1.0
MISSING_LOG_ARCHIVE_MARKER = "partial_data:missing_log_archive"
DIAGNOSTIC_FAILURE_REASON_MAX_CHARS = 512
# Cap for slowest_step job/step names (wfopt-2026-12-24 S1). The analyzer
# keeps an equal SLOWEST_STEP_NAME_MAX_CHARS (parity test in
# tests/test_analyze_workflow_logs.py).
SLOWEST_STEP_NAME_MAX_CHARS = 256
# Cap on claude_cost_by_step entries per run (top steps by Claude cost;
# workflow-optimization-2026-12-30 C1, Refs #12635). The analyzer keeps an
# equal CLAUDE_COST_BY_STEP_MAX_STEPS (parity test in
# tests/test_analyze_workflow_logs.py).
CLAUDE_COST_BY_STEP_MAX_STEPS = 5
# Bound for coverage.repositories_failed[].message (P3). The text is gh/API
# error output, so it is sanitized and capped before it enters the report.
COVERAGE_MESSAGE_MAX_CHARS = 300
WORKFLOW_VALIDATION_ANNOTATIONS_STATUS = "unavailable_from_existing_payloads"
RETRY_MARKERS = (
    "rate limit",
    "secondary",
    "timeout",
    "timed out",
    "connection",
    "temporarily unavailable",
    "502",
    "503",
    "504",
)
# PAT reserve floor (workflow-optimization-2027-01-01, Refs #12791). The
# collector shares its PAT with the orchestrator and pollers, so below
# COLLECTOR_GH_RESERVE_CALLS remaining core calls it skips optional fetches
# (slow-run jobs, sampled-success and export-only log downloads). The budget
# is read from GET /rate_limit, which does not count against the REST limit,
# plus the x-ratelimit headers of one core GET repos/<GITHUB_REPOSITORY> call,
# before the per-run phase and then every COLLECTOR_GH_RESERVE_REFRESH_EVERY
# counted runs/fetches. An unreadable budget keeps today's behaviour.
DEFAULT_COLLECTOR_GH_RESERVE_CALLS = 1000
COLLECTOR_GH_RESERVE_REFRESH_EVERY = 100
# A primary-limit 403 cannot succeed before the reset, so it is not retried;
# "rate limit" stays in RETRY_MARKERS for secondary-limit messages (§10).
PRIMARY_RATE_LIMIT_MARKER = "api rate limit exceeded"
JOBS_FETCH_STATUS_SKIPPED_BUDGET_RESERVE = "skipped_budget_reserve"
WORKFLOW_LOG_CACHE_SCHEMA_VERSION = "v1"
WORKFLOW_LOG_CACHE_SEEN_SET_LIMIT = 500
WORKFLOW_LOG_CACHE_CANCELLED_FAILURE_POINT_VERSION = 1
# Version marker for the one-time backfill that adds failure_point.terminal_step
# to cached failure rows whose job failed without any step concluding failure.
WORKFLOW_LOG_CACHE_TERMINAL_STEP_FAILURE_POINT_VERSION = 1
STRUCTURED_COST_TELEMETRY_PATTERNS = (
    OPENROUTER_RE,
    BREAK_GLASS_RE,
    CONTEXT_BUDGET_WARN_RE,
    CODEX_TOKENS_HEADER_RE,
)
DIAGNOSTIC_FAILURE_CONCLUSIONS = frozenset({"failure", "startup_failure"})
PAT_BUDGET_WORKFLOWS = {
    "clarify.yml": "clarify",
    "internal-clarify.yml": "clarify",
    "orchestrate_poll.yml": "orchestrate_poll",
    "internal-orchestrate-poll.yml": "orchestrate_poll",
    "review_autofix.yml": "review_autofix",
    "internal-review.yml": "review_autofix",
    "review_autofix_sweep.yml": "review_autofix_sweep",
    "workflow-failure-heal-intake.yml": "workflow-failure-heal-intake",
    "validation-improvements-intake.yml": "validation-improvements-intake",
    # Issue #9887: release-gate jobs print GH_PAT_BUDGET too.
    "test-and-mark-stable.yml": "test-and-mark-stable",
    # Issue #11106: the triage and failure-heal report jobs consumer repos run.
    "check_failure_triage.yml": "check_failure_triage",
    "internal-check-failure-triage.yml": "check_failure_triage",
    "ai-check-failure-triage.yml": "check_failure_triage",
    "workflow_failure_heal.yml": "workflow_failure_heal",
    "internal-workflow-failure-heal.yml": "workflow_failure_heal",
    "ai-workflow-failure-heal.yml": "workflow_failure_heal",
}
PAT_BUDGET_LINE = re.compile(
    r"^(?:(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z) )?"
    r"GH_PAT_BUDGET phase=end workflow=([a-z0-9_-]+) job=([a-z0-9_-]+) "
    r"remaining=(?:[0-9]+|unknown) reset=(?:[0-9]+|unknown) used_in_job=([0-9]+|unknown)"
    # Issue #9887: optional per-job gh call counter keys appended after
    # used_in_job=. Groups 1-4 keep their indices, so older lines parse as before.
    r"(?: calls_in_job=([0-9]+|unknown) paginated_in_job=([0-9]+|unknown) "
    r"calls_by_token=((?:[a-z_]+:[0-9]+)(?:,[a-z_]+:[0-9]+)*|unknown)"
    # Issue #11106: optional paginated_pages= (pages fetched by paginated
    # calls) after calls_by_token=; groups 1-7 keep their indices.
    r"(?: paginated_pages=([0-9]+|unknown))?)?$"
)
PAT_BUDGET_TOP_CONSUMERS_LIMIT = 20
PAT_BUDGET_MAX_RUN_ARCHIVES = 1500
# Review/autofix run summary (scripts/review_autofix_step_iteration_summary.sh).
# Anchored so echoed script text (structured_summary_line='...') never matches;
# the optional prefix is the GitHub Actions log timestamp.
REVIEW_AUTOFIX_RUN_SUMMARY_PREFIX = "REVIEW_AUTOFIX_RUN_SUMMARY_V1 "
REVIEW_AUTOFIX_RUN_SUMMARY_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?REVIEW_AUTOFIX_RUN_SUMMARY_V1 (\{.*\})$"
)
ROOT_FAILURE_CLASS_RE = re.compile(r"[a-z0-9_]{1,64}")
# Emitted once per run from the EXIT trap of
# scripts/implement_step_run_codex_implementation.sh (#12069):
# printf 'IMPLEMENT_RUN_RESULT outcome=%s stage=%s reason=%s attempts=%s engine=%s exit_code=%s\n'
# Anchored like REVIEW_AUTOFIX_RUN_SUMMARY_LINE so echoed script text and
# set -x traces never match; the body is space-separated key=value tokens.
IMPLEMENT_RUN_RESULT_PREFIX = "IMPLEMENT_RUN_RESULT "
IMPLEMENT_RUN_RESULT_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?IMPLEMENT_RUN_RESULT ((?:[a-z_]+=\S*)(?: [a-z_]+=\S*)*)$"
)
# workflow-optimization-2026-12-27 R3: emitted by
# scripts/implement_step_preflight_destructive_guard.sh (contract #12503)
# immediately before every failing exit:
#   IMPLEMENT_PREFLIGHT_GUARD outcome=rejected reason=<token>
# The line carries no other fields and the token set is fixed, so the parser
# accepts only that exact field set and a reason from
# IMPLEMENT_PREFLIGHT_GUARD_REASONS (tests check the set against the script).
# Anchored like IMPLEMENT_RUN_RESULT_LINE so echoed script text and set -x
# traces never match.
IMPLEMENT_PREFLIGHT_GUARD_PREFIX = "IMPLEMENT_PREFLIGHT_GUARD "
IMPLEMENT_PREFLIGHT_GUARD_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?IMPLEMENT_PREFLIGHT_GUARD ((?:[a-z_]+=\S*)(?: [a-z_]+=\S*)*)$"
)
IMPLEMENT_PREFLIGHT_GUARD_REASONS = frozenset({
    "canonical_delete",
    "bulk_delete",
    "ledger_missing",
    "base_missing",
    "ledger_invalid",
    "automation_path",
    "heal_scope_empty",
    "heal_scope_error",
    "out_of_scope",
})
IMPLEMENT_PREFLIGHT_ROOT_FAILURE_PREFIX = "implement_preflight_"
# workflow-optimization-2026-12-28 R2: updater verify outcome lines emitted by
# .github/workflows/update_workflows.yml (consumer updater):
#   ::error::UPDATER_PR_VERIFY outcome=rejected reason=<token> stage=<stage>
#     (fetch/verify rejections: release_tag_missing, release_clone_failed,
#     release_sha_mismatch, release_lookup_failed, status_post_failed, ...)
#   UPDATER_PR_VERIFY outcome=passed ...
#   UPDATER_PR_VERIFY outcome=rejected reason=verify_failed stage=final pr=... head=... auto_merge=none
#   ::error::UPDATER_PR_VERIFY outcome=merge_blocked ...
# The line pattern picks out every outcome so a later passed/merge_blocked line
# overrides an earlier rejection. It is anchored (optional Actions timestamp,
# optional ::error:: or its archived ##[error] form) so echoed script text and
# set -x traces never match, and bounded so very long lines never match.
UPDATER_PR_VERIFY_PREFIX = "UPDATER_PR_VERIFY "
UPDATER_PR_VERIFY_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?(?:::error::|##\[error\])?UPDATER_PR_VERIFY (outcome=.{0,480})$"
)
UPDATER_PR_VERIFY_REJECTED_BODY = re.compile(r"outcome=rejected reason=([a-z0-9_]{1,48})(?: .*)?")
UPDATER_VERIFY_ROOT_FAILURE_PREFIX = "updater_verify_"
# The "Mark verify failure" step always prints the generic reason=verify_failed
# line after a specific reject() line, and extract_full_logs orders steps by a
# string sort of archive names, not by execution order. The generic reason
# therefore never masks a specific rejection seen in the same run.
UPDATER_PR_VERIFY_GENERIC_REASON = "verify_failed"
# workflow-optimization-2026-12-28-2 R3: fallback root failure classes for
# promote-cycle and runner env-gap runs, read from the already downloaded logs.
# Emitted by fail_cycle in scripts/promote_main_cycle.sh:
#   PROMOTE_CYCLE_FAILED reason=<token>[ <detail>]
# The detail can hold failed_job=/failed_step= values containing spaces, so only
# the first token after reason= is captured; the rest of the line is free text.
# Anchored (optional Actions timestamp, then an optional ::error:: / ##[error]
# annotation prefix) so echoed script text and set -x traces never match.
PROMOTE_CYCLE_FAILED_PREFIX = "PROMOTE_CYCLE_FAILED reason="
PROMOTE_CYCLE_FAILED_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?(?:::error::|##\[error\])?PROMOTE_CYCLE_FAILED reason=(\S+)(?: .*)?$"
)
# Emitted by tools/runner_scaler/env_gap_check.py: the summary line
#   ENV_GAP_CHECK outcome=<gaps|error|partial|clean> gaps=... api_calls=...
# and, on stderr, ENV_GAP_CHECK outcome=error reason=no_token.
ENV_GAP_CHECK_OUTCOME_PREFIX = "ENV_GAP_CHECK outcome="
ENV_GAP_CHECK_OUTCOME_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?(?:::error::|##\[error\])?ENV_GAP_CHECK outcome=(\S+)(?: .*)?$"
)
# Outcomes that mark a failing env-gap scan; mapped to env_gap_<outcome>. They
# are only applied to runs already gated as failed or cancelled. error exits 1;
# gaps exits 2 and fails the scan step when a repository listing also failed.
# partial is left out on purpose: it exits 0, so the scan step passed and a
# failed or cancelled run that logged it failed elsewhere (labelling it would
# misattribute the cause).
ENV_GAP_ROOT_FAILURE_OUTCOMES = frozenset({"gaps", "error"})
# workflow-optimization-2026-12-22 R4: first failing test file of a failed CI
# run, read from the already downloaded logs (no new API calls). The path
# allowlist is always applied with fullmatch (anchored ^...$); the line
# patterns use search/finditer because Actions log lines start with a
# timestamp. scripts/analyze_workflow_logs.py mirrors CI_FAILING_TEST_PATH_RE.
CI_FAILING_TEST_PATH_RE = re.compile(r"tests/[A-Za-z0-9_/]{1,120}\.py")
# A FAILED line counts only at the start of a log line (after the optional
# Actions timestamp), so an echoed command or printed text mid-line is ignored.
CI_PYTEST_FAILED_LINE_RE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?FAILED\s+(tests/\S+?\.py)(?=::|\s|$)",
    re.MULTILINE,
)
# The lookbehind keeps a frame such as ".../unittests/x.py" from yielding
# "tests/x.py": the captured tests/ must start a path component.
CI_TRACEBACK_TEST_FRAME_RE = re.compile(r'File "[^"\n]*?(?<![A-Za-z0-9_.-])(tests/[A-Za-z0-9_/]+\.py)"')
# workflow-optimization-2026-12-24 R4 (Refs #11982): first failed test-case
# name from the orchestrate-poll shard summary that .github/workflows/ci.yml
# prints as `::error::orchestrate-poll shard N exit RC failed tests: a, b (+N more)`
# (the archive usually shows it as `##[error]...`). The name allowlist is
# always applied with fullmatch; scripts/analyze_workflow_logs.py mirrors
# CI_FAILING_TEST_CASE_RE. A numeric exit code is required, so the
# missing-log line (`exit none ... no log`) never matches, and the lookahead
# keeps `no FAIL lines (process failure)` from yielding `no`.
CI_FAILING_TEST_CASE_RE = re.compile(r"[A-Za-z0-9_]{1,120}")
CI_POLL_SHARD_FAILED_LINE_RE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?(?:::error::|##\[error\])?"
    r"orchestrate-poll shard [0-9]+ exit [0-9]+ failed tests: ([A-Za-z0-9_]{1,120})"
    r"(?=,|[ \t]+\(\+[0-9]+ more\)[ \t]*\r?$|[ \t]*\r?$)",
    re.MULTILINE,
)
# Per-reviewer finding counts (scripts/review_findings_record.py, Refs #10058).
# Anchored at both ends with bounded widths; the optional prefix is the GitHub
# Actions log timestamp. The ::warning:: failure line never matches.
# The unavailable form may end in optional issues=<n> empty=<n> unmatched=<n>
# counts, all three or none (Refs #10378).
REVIEWER_FINDINGS_PREFIX = "REVIEWER_FINDINGS "
REVIEWER_FINDINGS_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?REVIEWER_FINDINGS "
    r"pr=([0-9]{1,10}|unknown) round=([A-Za-z0-9_.:-]{1,64}) reviewer=([A-Za-z0-9_./:-]{1,160}) "
    r"(?:raised=([0-9]{1,7}) lone=([0-9]{1,7}) lone_rejected=([0-9]{1,7}) "
    r"lone_accepted=([0-9]{1,7}) shared=([0-9]{1,7})"
    r"|outcome=unavailable reason=([a-z_]{1,64})(?: issues=([0-9]{1,5}) empty=([0-9]{1,5}) unmatched=([0-9]{1,5}))?)$"
)
REVIEWER_FINDINGS_MAX_PER_RUN = 64
REVIEWER_FINDINGS_COUNT_KEYS = ("raised", "lone", "lone_rejected", "lone_accepted", "shared")
# Resolver exit records (scripts/review_conflict_resolve.sh
# _resolver_terminal_emit_record, Refs #10290). Anchored at both ends with
# ASCII-only, bounded widths; the optional prefix is the GitHub Actions log
# timestamp. attempt_ms accepts both `none` (current emitter) and an empty
# value. The optional tail admits later additive key=token pairs (at most 8),
# of which only RESOLVER_TERMINAL_TAIL_KEYS are stored.
RESOLVER_TERMINAL_PREFIX = "RESOLVER_TERMINAL "
RESOLVER_TERMINAL_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?RESOLVER_TERMINAL "
    r"run_id=([0-9]{1,20}|none) run_attempt=([0-9]{1,6}|none) pr=([0-9]{1,10}|none) "
    r"attempts=([0-9]{1,3}) attempt_ms=([0-9,]{0,200}|none) exit_class=([a-z_]{1,20}) "
    r"rc=([0-9]{1,3}) fp_violations=([0-9]{1,7}) markers=([0-9]{1,7}|unknown)"
    r"((?: [a-z_]{1,32}=[a-z0-9_]{1,20}){0,8})$"
)
RESOLVER_TERMINAL_TAIL_PAIR = re.compile(r" ([a-z_]{1,32})=([a-z0-9_]{1,20})")
RESOLVER_TERMINAL_MAX_PER_RUN = 16
# head and base (Refs #11680) are 12-character lowercase hex commit prefixes
# or `unknown`; they are format-checked via RESOLVER_TERMINAL_TAIL_PATTERNS
# rather than a token set.
# prov_reason (Refs #12061) is a token naming which provenance exit fired.
RESOLVER_TERMINAL_TAIL_KEYS = ("fp_tier", "integration_sync", "head", "base", "prov_reason")
# Token allowlists mirror _resolver_terminal_emit_record: a line whose
# exit_class is outside the emitter's set is dropped, and a tail value
# outside its key's set (or format) is not stored (log text is untrusted).
RESOLVER_TERMINAL_EXIT_CLASSES = frozenset(
    {"ok", "blocked", "timeout", "no_progress", "markers", "fingerprint", "scope", "commit", "provenance", "other"}
)
RESOLVER_TERMINAL_TAIL_VALUES = {
    "fp_tier": frozenset({"strict", "ratio", "count_only", "warn_only", "unknown"}),
    "integration_sync": frozenset({"true", "false"}),
    # Mirrors the emitter's prov_reason allowlist (Refs #12061).
    "prov_reason": frozenset(
        {
            "none",
            "prepush_retry",
            "prepush_fail",
            "prepush_skipped",
            "prepush_unverified",
            "reverify_failed",
            "commit_msg_failed",
            "combined_other",
            "foreign_hunks",
        }
    ),
}
_RESOLVER_TERMINAL_COMMIT_PREFIX = re.compile(r"[0-9a-f]{12}|unknown")
RESOLVER_TERMINAL_TAIL_PATTERNS = {
    "head": _RESOLVER_TERMINAL_COMMIT_PREFIX,
    "base": _RESOLVER_TERMINAL_COMMIT_PREFIX,
}
# Integer field bounds, matching the widths RESOLVER_TERMINAL_LINE accepts.
RESOLVER_TERMINAL_INT_BOUNDS = {
    "pr": 10**10 - 1,
    "attempts": 999,
    "rc": 999,
    "fp_violations": 10**7 - 1,
    "markers": 10**7 - 1,
}
# Pre-push gate detail line (scripts/review_conflict_resolve.sh
# _resolver_prepush_gate_detail_log). Anchored at both ends, ASCII-only and
# bounded; the optional prefix is the GitHub Actions log timestamp, as in
# RESOLVER_TERMINAL_LINE. The unverified_reasons value is captured loosely
# (printable ASCII, no spaces) so a bad token is dropped token by token by
# PREPUSH_UNVERIFIED_REASON_TOKEN; the reasons of the run's last valid line are
# stored as prepush_unverified_reasons on its last resolver_terminal entry.
PREPUSH_RESOLVER_DETAIL_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?PREPUSH_TEST_GATE phase=resolver_detail "
    r"status=(?:pass|fail|unverified|skipped) unverified=[0-9]{1,7} not_run=(?:[0-9]{1,12}|unknown) "
    r"selected=(?:[0-9]{1,12}|unknown) elapsed_secs=(?:[0-9]{1,12}|unknown) unverified_reasons=([!-~]{0,400})$"
)
PREPUSH_UNVERIFIED_REASON_TOKEN = re.compile(r"[a-z_]{1,64}")
PREPUSH_UNVERIFIED_REASONS_MAX = 5
# The resolver gate's two early exits that record `unverified` without running
# the gate (scripts/review_conflict_resolve.sh _resolver_prepush_test_gate,
# reason=step_budget and reason=gate_dir) print no resolver_detail line. Their
# skipped line counts as a one-reason detail line, so those parks carry
# prepush_unverified_reasons too; the run's last line of either kind wins.
PREPUSH_RESOLVER_GATE_LINE_MARKER = "PREPUSH_TEST_GATE phase=resolver"
PREPUSH_RESOLVER_UNVERIFIED_SKIP_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?PREPUSH_TEST_GATE phase=resolver "
    r"outcome=skipped reason=(step_budget|gate_dir)$"
)
# The scoped re-check's budget fallback (_resolver_prepush_gate_scope_recheck)
# also records `unverified` and removes result.json, so no resolver_detail line
# follows; its warning line counts as a detail line with the matched
# scope_selected_none or scope_inherited token plus step_budget (the line is
# printed only when the step budget cannot fit the re-run).
PREPUSH_RESOLVER_SCOPE_FALLBACK_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?PREPUSH_TEST_GATE phase=resolver "
    r"outcome=warning reason=(scope_selected_none|scope_inherited) fallback=unverified "
    r"status=(?:skipped|pass) inherited=[0-9]{1,6}$"
)
# Final pre-push gate line timing keys (#12711 / PR #12723 added them to
# scripts/review_autofix_step_prepush_test_gate.sh and
# scripts/implement_step_prepush_test_gate.sh; collector parsing Refs #12731):
# `PREPUSH_TEST_GATE phase=<p> outcome=<o> ... elapsed_secs=<n> run1_secs=<n>
# repair_secs=<n> run2_secs=<n> timeout_secs=<n>`. Anchored at both ends and
# ASCII-only; the optional prefix is the GitHub Actions log timestamp, as in
# the resolver regexes above. phase=resolver and phase=resolver_detail lines
# never match (negative lookahead). Middle tokens hold no spaces, so
# backtracking stays bounded. The five values are captured loosely so a bad
# value is dropped on its own (PREPUSH_GATE_TIMING_VALUE_RE); legacy lines
# without the keys do not match and give no fields. The run's last matching
# line decides; its values are stored as flat per-run keys
# (PREPUSH_GATE_TIMING_RUN_FIELDS).
PREPUSH_GATE_TIMING_PREFIX = "PREPUSH_TEST_GATE phase="
PREPUSH_GATE_TIMING_LINE = re.compile(
    r"^(?:[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z )?PREPUSH_TEST_GATE "
    r"phase=(?!resolver(?:_detail)? )[a-z][a-z0-9_]{0,31} outcome=[a-z_]{1,40} "
    r"(?:[!-~]{1,400} ){0,40}?elapsed_secs=([!-~]{1,32}) run1_secs=([!-~]{1,32}) "
    r"repair_secs=([!-~]{1,32}) run2_secs=([!-~]{1,32}) timeout_secs=([!-~]{1,32})$"
)
PREPUSH_GATE_TIMING_VALUE_RE = re.compile(r"[0-9]{1,12}")
# The gates' repair loop adds every re-run into run2_secs and writes
# `repair=ran_x<N>` (N turns) on the final line, so run2_secs is one run only
# when N < 2 (review_autofix_step_prepush_test_gate.sh /
# implement_step_prepush_test_gate.sh persist loops).
PREPUSH_GATE_TIMING_REPAIR_TURNS_RE = re.compile(r" repair=ran_x([0-9]{1,6})(?![0-9])")
PREPUSH_GATE_TIMING_SECS_MAX = 86400
PREPUSH_GATE_TIMING_MAX_LINE_BYTES = 4096
PREPUSH_GATE_TIMING_MAX_LINES_PER_RUN = 5000
# Same order as the PREPUSH_GATE_TIMING_LINE value groups.
PREPUSH_GATE_TIMING_INT_FIELDS = (
    "prepush_elapsed_secs",
    "prepush_run1_secs",
    "prepush_repair_secs",
    "prepush_run2_secs",
    "prepush_timeout_secs",
)
PREPUSH_GATE_TIMING_RUN_FIELDS = (*PREPUSH_GATE_TIMING_INT_FIELDS, "prepush_hit_timeout")
# Same-head prior-failure inputs of the resolver's combined gate
# (scripts/review_conflict_resolve.sh _resolver_combined_resolution_gate,
# `RESOLVER_PROVENANCE_COMBINED_PRIOR reason=<token|none> count=<int>`, printed
# only when the gate reason is prepush_unverified; Refs #12502). Anchored at
# both ends, ASCII-only and bounded; the optional prefix is the GitHub Actions
# log timestamp, as in RESOLVER_TERMINAL_LINE. The run's last valid line is
# stored as combined_prior_reason / combined_prior_count on its last
# resolver_terminal entry. The count bound has its own constant because every
# RESOLVER_TERMINAL_INT_BOUNDS key is required by the cache sanitizer.
RESOLVER_COMBINED_PRIOR_PREFIX = "RESOLVER_PROVENANCE_COMBINED_PRIOR "
RESOLVER_COMBINED_PRIOR_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?RESOLVER_PROVENANCE_COMBINED_PRIOR "
    r"reason=([a-z][a-z0-9_]{0,80}) count=([0-9]{1,7})$"
)
RESOLVER_COMBINED_PRIOR_REASON_TOKEN = re.compile(r"[a-z][a-z0-9_]{0,80}")
RESOLVER_COMBINED_PRIOR_COUNT_MAX = 10**7 - 1
# Validation failure summary lines (scripts/validate_process.sh, the three
# VALIDATION_FAILURE_SUMMARY emitters, Refs #11197). Used with .match, so it
# is anchored at the start only: the fields up to `summary=` are matched in
# order, and the free-text summary= / failure_summary= payload after them
# (which may hold spaces and untrusted text) is ignored. repository,
# tracking_issue, run_id and run_attempt are matched but never stored.
VALIDATION_SUMMARY_PREFIX = "VALIDATION_FAILURE_SUMMARY "
VALIDATION_SUMMARY_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?VALIDATION_FAILURE_SUMMARY "
    r'repository="[A-Za-z0-9_.\-/]{0,200}" tracking_issue=[^ ]{0,32} '
    r"status=([a-z_]{1,32}) raw_status=([a-z_]{1,32}) cycle=([0-9]{1,6}) "
    r"run_id=[0-9]{0,20} run_attempt=[0-9]{0,6} "
    r"self_heal_attempt=([0-9]{1,4})/([0-9]{1,4}) fix_issues=([0-9]{1,6}) summary="
)
VALIDATION_SUMMARY_INT_BOUNDS = {"cycle": 10**6 - 1, "fix_issues": 10**6 - 1}
VALIDATION_SUMMARY_TOKEN = re.compile(r"[a-z_]{1,32}")
VALIDATION_SUMMARY_ATTEMPT = re.compile(r"([0-9]{1,4})/([0-9]{1,4})")
VALIDATION_SUMMARY_KEYS = ("status", "raw_status", "cycle", "self_heal_attempt", "fix_issues")
# Per-phase validate durations (scripts/validate_process.sh, issue #11628;
# S1 in analysis/workflow-optimization-2026-12-23.md, Refs #12583). Anchored
# at both ends with the optional GitHub timestamp prefix, so `echo ...` lines
# never match. kind=repo_check lines match neither regex and are skipped.
# The attempt= number is matched but never stored: every attempt adds to the
# same phase name.
VALIDATION_DURATIONS_PREFIX = "VALIDATION_DURATION "
VALIDATION_DURATION_PHASE_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?VALIDATION_DURATION "
    r"kind=phase name=([a-z_]{1,40}) secs=([0-9]{1,7}) attempt=[0-9]{1,4}$"
)
VALIDATION_DURATION_TOTAL_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?VALIDATION_DURATION "
    r"kind=total elapsed_secs=([0-9]{1,7}) deadline_secs=([0-9]{1,7}) used_pct=([0-9]{1,4})$"
)
VALIDATION_DURATIONS_PHASE_MAX_KEYS = 16
VALIDATION_DURATIONS_SECS_MAX = 10**7
VALIDATION_DURATIONS_PCT_MAX = 10**4
VALIDATION_DURATIONS_PHASE_NAME = re.compile(r"[a-z_]{1,40}")
VALIDATION_DURATIONS_MAX_LINES_PER_RUN = 2000
# Memory telemetry lines (scripts/ai_memory.py _emit_telemetry and
# scripts/memory_helpers.sh, Refs #10290 / issue #10396). Anchored at both
# ends; the optional prefix is the GitHub Actions log timestamp, so
# `::warning::` and `echo '...'` lines never match. The JSON payload is
# untrusted: the byte cap is applied before the regex and json.loads, only
# whitelisted keys with strict types are read, and only the fixed
# keyword_method tokens below can reach the report.
AI_MEMORY_TELEMETRY_PREFIX = "AI_MEMORY_TELEMETRY: "
AI_MEMORY_TELEMETRY_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?AI_MEMORY_TELEMETRY: (\{.*\})$"
)
AI_MEMORY_TELEMETRY_MAX_LINE_BYTES = 4096
AI_MEMORY_TELEMETRY_MAX_LINES_PER_RUN = 5000
AI_MEMORY_TELEMETRY_OP_RE = re.compile(r"[a-z][a-z0-9_-]{0,63}")
AI_MEMORY_TELEMETRY_MAX_INT = 10**9
AI_MEMORY_KEYWORD_METHODS = ("llm", "plain", "none")
# miss_reason values emitted by scripts/ai_memory.py cmd_retrieve and
# scripts/ai_memory_lib.py. `enabled: false` is emitted both for the kill
# switch (miss_reason "disabled") and for retrieve read outages (the two
# reasons below), so the outages are counted apart from `disabled`.
AI_MEMORY_MISS_REASONS = ("disabled", "branch_unavailable", "git_error", "no_eligible_records")
AI_MEMORY_UNAVAILABLE_MISS_REASONS = ("branch_unavailable", "git_error")
# review/search/export in scripts/ai_memory.py report a non-missing-branch
# read failure as enabled=true, ok=true plus one of these warnings.
AI_MEMORY_READ_FAILED_WARNINGS = ("review_read_failed", "search_read_failed", "export_read_failed")
AI_MEMORY_SUMMARY_INT_KEYS = (
    "ops",
    "retrieve",
    "retrieve_hits",
    "retrieve_tokens_sum",
    "retrieve_unavailable",
    "unavailable",
    "fail_open",
    "disabled",
    "push_retries_max",
    "retrieve_duration_ms_max",
    # Max select_duration_ms over exact op=retrieve lines (issue #12396, finding S1).
    "retrieve_select_duration_ms_max",
    # Refs wfopt-2026-12-22-2 M1
    "retrieve_records_considered_sum",
    # Refs wfopt-2026-12-22-2 M1
    "retrieve_miss_no_eligible",
)
# Upper bound for a re-validated cached summary counter: a summary is a sum of
# at most AI_MEMORY_TELEMETRY_MAX_LINES_PER_RUN per-line values, each capped
# at AI_MEMORY_TELEMETRY_MAX_INT.
AI_MEMORY_SUMMARY_MAX_INT = AI_MEMORY_TELEMETRY_MAX_INT * AI_MEMORY_TELEMETRY_MAX_LINES_PER_RUN
# Fail-open breakdown maps (workflow-optimization-2026-12-14 M1, Refs #11324).
# `stderr_category` comes from the shell fail-open record wrapper in
# scripts/memory_helpers.sh; `push_retry_reasons` is the bounded list from
# scripts/ai_memory_lib.py. Tokens are allowlisted by regex (not a fixed
# enum) and each summary map keeps at most AI_MEMORY_SUMMARY_MAP_MAX_KEYS
# keys (first seen wins), so the report stays bounded. These maps are not
# integer keys and stay out of AI_MEMORY_SUMMARY_INT_KEYS.
AI_MEMORY_TELEMETRY_TOKEN_RE = re.compile(r"[a-z0-9_-]{1,64}")
AI_MEMORY_PUSH_RETRY_REASONS_MAX_ENTRIES = 16
AI_MEMORY_SUMMARY_MAP_MAX_KEYS = 8
# `fail_open_clone_details` (workflow-optimization-2026-12-30 R3, Refs #12631)
# counts the `clone_detail` category that the force-tick-get/put fail-open
# records in scripts/memory_helpers.sh carry next to stderr_category=clone_failed.
AI_MEMORY_SUMMARY_MAP_KEYS = ("fail_open_ops", "fail_open_stderr_categories", "push_retry_reasons", "fail_open_clone_details")
# Engine attempt outcomes (workflow-optimization-2026-12-14 R2, Refs #11324).
# `CLAUDE_POOL run` lines come from scripts/ai_engine.sh,
# scripts/clarify_isolated_run.sh and scripts/review_untrusted_sandbox.sh;
# exit_code= is absent on the relay_unavailable lines of the last two and
# reason= can be empty when _ai_engine_json_field returns nothing. The
# account name is matched but never captured. REVIEWER_ATTEMPT_RESULT lines
# follow reviewer_attempt_result_line in scripts/review_run_reviewers.sh;
# model and failure_class are captured as named groups (model only feeds the
# reviewer_memory_limit_models map, workflow-optimization-2026-12-23-3 R5,
# Refs #11898). Both patterns are anchored and bounded and
# used with fullmatch, so `+ echo ...` and `::warning::` lines never match.
CLAUDE_POOL_RUN_PREFIX = "CLAUDE_POOL run "
CLAUDE_POOL_RUN_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?CLAUDE_POOL run role=([A-Z_]{1,64}) "
    r"account=\S{1,128} outcome=([a-z_]{1,32}) reason=([a-z0-9_]{0,64})(?: exit_code=([0-9]{1,5}))?$"
)
REVIEWER_ATTEMPT_RESULT_PREFIX = "REVIEWER_ATTEMPT_RESULT "
REVIEWER_ATTEMPT_RESULT_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?REVIEWER_ATTEMPT_RESULT "
    r"pass=[A-Za-z0-9._/:-]{1,128} slot=[A-Za-z0-9._/:-]{1,128} attempt=[0-9]{1,6} "
    r"model=(?P<model>[A-Za-z0-9._/:-]{1,200}) exit_code=[0-9]{1,6} duration_secs=[0-9]{1,10} "
    r"wd_reason=[A-Za-z0-9._/:-]{1,128} stall_state=(?:observed|killed|none) "
    r"failure_class=(?P<failure_class>[a-z_]{1,64})(?: output_bytes=[0-9]{1,20})?"
    r"(?: [a-z_]{1,32}=[A-Za-z0-9._/:-]{0,128}){0,8}$"
)
ENGINE_ATTEMPTS_MAX_KEYS = 16
ENGINE_ATTEMPTS_MAX_LINES_PER_RUN = 5000
ENGINE_ATTEMPTS_MAX_LINE_BYTES = 1024
ENGINE_ATTEMPTS_CLAUDE_KEY_RE = re.compile(r"[A-Z_]{1,64}:[a-z_]{1,32}:[a-z0-9_]{0,64}")
ENGINE_ATTEMPTS_REVIEWER_KEY_RE = re.compile(r"[a-z_]{1,64}")
# R5 in workflow-optimization-2026-12-23-3 (Refs #11898): keys of the
# reviewer_memory_limit_models map are the model token of
# REVIEWER_ATTEMPT_RESULT lines with failure_class=memory_limit (same charset
# and length as the line's model= field). scripts/analyze_workflow_logs.py
# repeats this pattern inline; a parity test keeps them equal.
ENGINE_ATTEMPTS_REVIEWER_MEMORY_LIMIT_MODEL_KEY_RE = re.compile(r"[A-Za-z0-9._/:-]{1,200}")
ENGINE_ATTEMPTS_MAPS = ("claude", "reviewer", "reviewer_memory_limit_models", "capacity_wait", "broker_outage_wait")
# Capacity-wait lines (workflow-optimization-2026-12-30 S2, Refs #12631).
# `AI_ENGINE_CAPACITY_WAIT role= reason=` comes from scripts/ai_engine.sh (no
# outcome=; counted as outcome `wait`); the `role= outcome= [reason=]` form
# with optional trailing stage=/pr=/repo=/kept_first_report= fields comes from
# callers such as scripts/implement_step_run_codex_implementation.sh,
# scripts/review_autofix_step_claude_capacity_wait.sh (some lines carry a
# "::warning::" prefix, shown as "##[warning]" in the log archive),
# scripts/validate_process.sh and scripts/review_conflict_resolve.sh. Only
# role, outcome and reason are captured; trailing values (PR numbers, repo
# names) are matched but never kept. A line with neither outcome nor reason
# is not counted, and an invalid outcome= or reason= value makes the whole
# line not match (trailing fields never take those names). `AI_ENGINE_BROKER_OUTAGE_WAIT role= stage= pool_reason=`
# also comes from scripts/ai_engine.sh and goes into its own map. Both
# patterns are anchored, bounded and used with fullmatch, so `+ echo ...`
# xtrace lines never match. scripts/analyze_workflow_logs.py repeats the two
# key patterns inline; a parity test keeps them equal.
AI_ENGINE_CAPACITY_WAIT_PREFIX = "AI_ENGINE_CAPACITY_WAIT "
AI_ENGINE_CAPACITY_WAIT_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?(?:::warning::|##\[warning\])?AI_ENGINE_CAPACITY_WAIT "
    r"role=(?P<role>[A-Z][A-Z0-9_]{0,63})(?: outcome=(?P<outcome>[a-z_]{1,32}))?"
    r"(?: reason=(?P<reason>[a-z0-9_]{1,64}))?(?: (?!(?:outcome|reason)=)[a-z_]{1,32}=[A-Za-z0-9._/:-]{0,128}){0,6}$"
)
AI_ENGINE_BROKER_OUTAGE_WAIT_PREFIX = "AI_ENGINE_BROKER_OUTAGE_WAIT "
AI_ENGINE_BROKER_OUTAGE_WAIT_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?(?:::warning::|##\[warning\])?AI_ENGINE_BROKER_OUTAGE_WAIT "
    r"role=(?P<role>[A-Z][A-Z0-9_]{0,63}) stage=(?P<stage>[a-z_]{1,32}) pool_reason=(?P<pool_reason>[a-z0-9_]{1,64})$"
)
ENGINE_ATTEMPTS_CAPACITY_WAIT_KEY_RE = re.compile(r"[A-Z][A-Z0-9_]{0,63}:[a-z_]{1,32}(?::[a-z0-9_]{1,64})?")
ENGINE_ATTEMPTS_BROKER_OUTAGE_WAIT_KEY_RE = re.compile(r"[A-Z][A-Z0-9_]{0,63}:[a-z_]{1,32}:[a-z0-9_]{1,64}")
# Workflow families whose rows get slowest_step_unattributed_s: the slowest
# step's seconds minus the run's Claude duration (workflow-optimization-
# 2026-12-30 S2, Refs #12631). Implement only: there the Claude calls run
# inside the slowest step, so the run-wide Claude duration matches its scope.
# review_autofix is left out: its run-wide total also holds reviewer and
# editor calls of other steps and jobs while its slowest step (often "Enable
# auto-merge on PR") makes none, so the value would shrink or clamp to 0 and
# read as "no unattributed wait".
SLOWEST_STEP_UNATTRIBUTED_FAMILIES = frozenset({"implement"})
# IMPLEMENT_COMMIT_RESULT line printed by the EXIT trap of
# scripts/implement_commit_changes.sh (workflow-optimization-2026-12-14 R4,
# Refs #11324). Anchored at both ends: if the emitter later adds key=value
# pairs, those lines stop matching and the run key is omitted (fail-open).
IMPLEMENT_COMMIT_RESULT_PREFIX = "IMPLEMENT_COMMIT_RESULT "
IMPLEMENT_COMMIT_RESULT_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?IMPLEMENT_COMMIT_RESULT "
    r"outcome=(ok|refused) exit_code=([0-9]{1,3}) guard=([a-z0-9_]{1,64})$"
)
IMPLEMENT_COMMIT_GUARD_TOKEN_RE = re.compile(r"[a-z0-9_]{1,64}")
IMPLEMENT_COMMIT_OUTCOMES = frozenset({"ok", "refused"})
IMPLEMENT_COMMIT_EXIT_CODE_MAX = 255
# AUTOFIX_AUTO_MERGE_CHECKS line printed by _pr_wait_for_required_checks in
# scripts/pr_checks_lib.sh (workflow-optimization-2026-12-30 S1, Refs #12628).
# Some lines carry a "::warning::" prefix, which the downloaded log archive
# shows as "##[warning]" (both accepted, like the ##[error] siblings above).
# check= and ci_check= hold check-run
# names that may contain spaces, so they are matched but never captured; the
# greedy ci_check=.* reaches the line's real trailing ci_state=. Only outcome,
# waited_s, reason (optional) and ci_state are kept: no head SHA, PR number or
# check name enters the report.
AUTOFIX_AUTO_MERGE_CHECKS_PREFIX = "AUTOFIX_AUTO_MERGE_CHECKS "
AUTOFIX_AUTO_MERGE_CHECKS_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?(?:::warning::|##\[warning\])?AUTOFIX_AUTO_MERGE_CHECKS "
    r"pr=\S+ head_sha=\S+ outcome=([a-z_]{1,32}) waited_s=([0-9]{1,6}) pending=\S+"
    r"(?: reason=([a-z_]{1,32}))?(?: check=.*)? ci_check=.* ci_state=([a-z_]{1,32})"
    r"(?: ci_attempt=[a-z_]{1,32})?$"
)
AUTO_MERGE_WAIT_TOKEN_RE = re.compile(r"[a-z_]{1,32}")
AUTO_MERGE_WAIT_WAITED_S_MAX = 86400
# MERGE_DETECT_RESULT line printed by the ERR trap (and the explicit base-fetch
# failure path) of scripts/review_autofix_step_detect_merge_conflicts.sh
# (workflow-optimization-2026-12-30 R1, Refs #12628). Anchored at both ends.
MERGE_DETECT_RESULT_PREFIX = "MERGE_DETECT_RESULT "
MERGE_DETECT_RESULT_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?MERGE_DETECT_RESULT "
    r"outcome=([a-z_]{1,32}) rc=([0-9]{1,3}) line=([0-9]{1,6})$"
)
MERGE_DETECT_RESULT_RC_MAX = 255
MERGE_DETECT_RESULT_LINE_MAX = 100000
# workflow-optimization-2027-01-01-3 R2/C1 (Refs #12924): failure reasons that
# plan_autopilot.py and the integration-ref resolve steps log at the source.
# Head of both lines: optional Actions timestamp, then an optional
# error/warning/notice annotation (live "::x::" or archived "##[x]" form).
# Anchored at both ends and used with fullmatch on the stripped line, like
# IMPLEMENT_RUN_RESULT_LINE, so "+ echo" traces and echoed script text never
# match; bounded quantifiers keep the match linear.
FAILURE_REASON_LINE_HEAD = (
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?"
    r"(?:::error::|::warning::|::notice::|##\[error\]|##\[warning\]|##\[notice\])?"
)
# scripts/plan_autopilot.py log_line():
#   PLAN_AUTOPILOT outcome=<token> reason=<token> [stage=<token>] [k=v ...]
# The literal space after PLAN_AUTOPILOT keeps the longer prefixes
# (PLAN_AUTOPILOT_DECISION, _GUARD_HOLD, _AUTO_DECIDE, _AUDIT_SIZE,
# _PROJECT_WAIT, ...) from ever matching.
PLAN_AUTOPILOT_RESULT_PREFIX = "PLAN_AUTOPILOT outcome="
PLAN_AUTOPILOT_RESULT_LINE = re.compile(
    FAILURE_REASON_LINE_HEAD
    + r"PLAN_AUTOPILOT (outcome=\S{1,64}(?: [a-z_]{1,32}=\S{0,128}){0,16})$"
)
# Closed token sets read from the emitters (tests check them against
# scripts/plan_autopilot.py and .github/workflows/orchestrate_poll.yml).
# Any other token becomes "other".
PLAN_AUTOPILOT_OUTCOMES = frozenset({
    "skip",
    "error",
    "dispatched",
    "maintenance_pr",
    "no_change",
    "idle_all_done",
    "idle_blocked",
})
PLAN_AUTOPILOT_ERROR_OUTCOMES = frozenset({"error"})
PLAN_AUTOPILOT_STAGES = frozenset({"collect", "audit", "apply", "decisions", "dispatch"})
PLAN_AUTOPILOT_REASONS = frozenset({
    # ApplyError reasons.
    "diff_outside_allowlist",
    "diff_unparsable",
    "git_failed",
    "no_result",
    "pr_body_lint",
    "push_failed",
    "result_mismatch",
    # _audit_fail reasons (engine_rc_<rc> is matched by pattern below).
    "no_output",
    "prompt_render",
    "result_invalid",
    "timeout",
    # Other error paths.
    "read_failed",
    "write_failed",
    "dispatch_failed",
    "audit_incomplete",
    "unknown",
    # run_gate reasons, plus support_missing from orchestrate_poll.yml.
    "no_plans",
    "no_orchestrator",
    "project_open",
    "maintenance_pr_open",
    "dispatch_pending",
    "stale_checkout",
    "own_maintenance_only",
    "idle",
    "support_missing",
    # decide_outcome skip/result reasons.
    "default_branch_moved",
    "capacity_wait",
    "recommendation",
    "changes",
    "not_dispatched",
    "no_open_plans",
    "no_candidate",
    # run_dispatch skip reasons.
    "no_recommendation",
    "plan_decision_waiting",
    "recommended_plan_edited",
    "recommended_plan_in_flight",
    "recommended_plan_missing",
    "none",
})
PLAN_AUTOPILOT_ENGINE_RC_REASON_RE = re.compile(r"engine_rc_([0-9]{1,3})")
PLAN_AUTOPILOT_ENGINE_RC_MAX = 255
# INTEGRATION_REF_RESOLVE lines printed by the "Resolve integration ref" steps
# of plan.yml, clarify.yml, implement.yml, orchestrate_clarify_respond.yml and
# validate.yml, and by scripts/resolve_integration_ref.sh. reason= sits at
# different positions (or is absent), and several lines end with free text
# after ";", so reason is read from the bounded tail separately.
# INTEGRATION_REF_RESOLVE_RETRY never matches (needs " outcome=").
INTEGRATION_REF_RESOLVE_PREFIX = "INTEGRATION_REF_RESOLVE outcome="
INTEGRATION_REF_RESOLVE_LINE = re.compile(
    FAILURE_REASON_LINE_HEAD
    + r"INTEGRATION_REF_RESOLVE outcome=([^\s;]{1,64})((?:[ ;].{0,480})?)$"
)
INTEGRATION_REF_RESOLVE_REASON_RE = re.compile(r"(?:^| )reason=([^\s;]*)")
INTEGRATION_REF_OUTCOMES = frozenset({
    "resolver_unavailable",
    "rate_limited",
    "hold_failed",
    "skip",
    "held",
    "deferred",
    "api_unavailable",
    "released",
})
INTEGRATION_REF_ERROR_OUTCOMES = frozenset({
    "resolver_unavailable",
    "rate_limited",
    "hold_failed",
    "api_unavailable",
})
INTEGRATION_REF_REASONS = frozenset({
    "pin_failed",
    "script_missing",
    "stage_failed",
    "identity_unavailable",
    "comments_unavailable",
    "comment_failed",
    "label_failed",
    "label_missing",
    "label_missing_untrusted_comment",
    "rate_limited",
    "none",
})
FAILURE_REASON_OTHER_TOKEN = "other"
# Loose head of a marker line (optional Actions timestamp, optional warning
# annotation): _last_marker_match uses it to pick the LAST marker line before
# the strict pattern is applied, so a malformed last line drops the field
# instead of letting an older valid line report a stale value (Refs #12628).
MARKER_LINE_HEAD_RE = re.compile(r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?(?:::warning::|##\[warning\])?")
# WORKFLOW_HEAL prompt_bytes= line printed by
# scripts/workflow_failure_heal_intake.sh before the heal agent runs
# (emitter added in PR 11749; collector reader from
# workflow-optimization-2026-12-23-3 C1, Refs #11898). Anchored at both ends
# and used with fullmatch, so "+ echo" trace lines, "::warning::" lines and
# other WORKFLOW_HEAL lines never match; if the emitter later adds key=value
# pairs, those lines stop matching and the run key is omitted (fail-open).
HEAL_PROMPT_PREFIX = "WORKFLOW_HEAL prompt_bytes="
HEAL_PROMPT_LINE = re.compile(
    r"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z )?WORKFLOW_HEAL "
    r"prompt_bytes=([0-9]{1,12}|unknown) logs_bytes=([0-9]{1,12}|unknown) "
    r"runs=([0-9]{1,4}|unknown) kind=([a-z0-9_-]{1,64})$"
)
HEAL_PROMPT_BYTES_MAX = 999_999_999_999
HEAL_PROMPT_RUNS_MAX = 9999
HEAL_PROMPT_KIND_TOKEN_RE = re.compile(r"[a-z0-9_-]{1,64}")
HEAL_PROMPT_MAX_LINES_PER_RUN = 5000
HEAL_PROMPT_MAX_LINE_BYTES = 512
ROOT_FAILURE_CLASS_CONCLUSIONS = frozenset({"failure", "cancelled"})
# Leading GitHub Actions log timestamp, stripped only from the parent/child
# telemetry dedup key (never from emitted lines). In review run 36237495547
# the parent-job and step copies of one usage event differed by microseconds
# in this prefix, so the exact-match key missed them: 96 vs 82 OpenRouter calls
# and 10,157,867 duplicated tokens. Anchored: mid-line timestamps stay intact.
_STRUCTURED_COST_TELEMETRY_KEY_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\s+"
)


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


def _format_iso8601(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _to_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_http_response(raw_output: str) -> tuple[int, dict[str, str], str]:
    normalized = raw_output.replace("\r\n", "\n")
    if not normalized.startswith("HTTP/"):
        return 200, {}, normalized.strip()

    status_code = 200
    headers: dict[str, str] = {}
    body = ""
    remainder = normalized

    while remainder.startswith("HTTP/"):
        header_end = remainder.find("\n\n")
        if header_end == -1:
            header_block = remainder
            remainder = ""
        else:
            header_block = remainder[:header_end]
            remainder = remainder[header_end + 2 :]

        lines = [line for line in header_block.split("\n") if line.strip()]
        if lines:
            match = re.match(r"HTTP/\S+\s+(\d{3})", lines[0].strip())
            if match:
                status_code = int(match.group(1))
            parsed_headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                parsed_headers[key.strip().lower()] = value.strip()
            headers = parsed_headers

        if not remainder.startswith("HTTP/"):
            body = remainder
            break

    return status_code, headers, body.strip()


def _cache_default_payload() -> dict[str, Any]:
    return {
        "schema_version": WORKFLOW_LOG_CACHE_SCHEMA_VERSION,
        "repositories": {},
    }


def _cache_enabled() -> bool:
    enabled = str(os.getenv("AI_MEMORY_ENABLED", "true")).strip().lower()
    return enabled in {"1", "true", "yes", "on", "y"}


def _normalize_seen_set(values: Any, *, limit: int = WORKFLOW_LOG_CACHE_SEEN_SET_LIMIT) -> list[int]:
    if not isinstance(values, list):
        return []

    ordered: list[int] = []
    seen: set[int] = set()
    for value in values:
        run_id = _to_int(value, 0)
        if run_id <= 0 or run_id in seen:
            continue
        ordered.append(run_id)
        seen.add(run_id)

    if len(ordered) > limit:
        ordered = ordered[-limit:]
    return ordered


def _touch_seen_set(seen_set: list[int], run_id: int, *, limit: int = WORKFLOW_LOG_CACHE_SEEN_SET_LIMIT) -> list[int]:
    if run_id <= 0:
        return seen_set

    next_values = [item for item in seen_set if item != run_id]
    next_values.append(run_id)
    if len(next_values) > limit:
        next_values = next_values[-limit:]
    return next_values


def _normalize_runs_snapshot(values: Any) -> list[dict[str, Any]]:
    if not isinstance(values, list):
        return []
    return [dict(item) for item in values if isinstance(item, dict)]


def _cache_run_key(run_id: int, run_attempt: int) -> tuple[int, int]:
    return run_id, max(1, run_attempt)


def _run_key_from_payload(payload: dict[str, Any]) -> tuple[int, int] | None:
    run_id = _to_int(payload.get("run_id"), 0)
    if run_id <= 0:
        run_id = _to_int(payload.get("id"), 0)
    if run_id <= 0:
        return None

    run_attempt = _to_int(payload.get("run_attempt"), 1)
    return _cache_run_key(run_id, run_attempt)


def _index_cached_rows(values: Any) -> dict[tuple[int, int], dict[str, Any]]:
    indexed: dict[tuple[int, int], dict[str, Any]] = {}
    if not isinstance(values, list):
        return indexed

    for row in values:
        if not isinstance(row, dict):
            continue
        cache_key = _run_key_from_payload(row)
        if cache_key is None:
            continue
        indexed[cache_key] = dict(row)
    return indexed


def _cached_log_excerpts(row: dict[str, Any] | None) -> list[dict[str, str]] | None:
    if not isinstance(row, dict):
        return None

    values = row.get("log_excerpts")
    if not isinstance(values, list):
        return None

    excerpts: list[dict[str, str]] = []
    for item in values:
        if not isinstance(item, dict):
            continue
        excerpts.append(
            {
                "step_name": str(item.get("step_name") or ""),
                "excerpt": str(item.get("excerpt") or ""),
            }
        )
    return excerpts


def _cached_cost_telemetry(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None

    telemetry = row.get("cost_telemetry")
    if not isinstance(telemetry, dict):
        return None

    return dict(telemetry)


def _cached_reviewer_findings(row: dict[str, Any] | None) -> list[dict[str, Any]] | None:
    if not isinstance(row, dict):
        return None
    entries = row.get("reviewer_findings")
    if not isinstance(entries, list):
        return None
    return [dict(entry) for entry in entries[:REVIEWER_FINDINGS_MAX_PER_RUN] if isinstance(entry, dict)]


def _resolver_terminal_tail_value_ok(key: Any, value: Any) -> bool:
    """True when value is an allowed RESOLVER_TERMINAL tail value for key
    (token set or anchored format); False for unknown keys and non-strings."""
    if not isinstance(value, str):
        return False
    if key in RESOLVER_TERMINAL_TAIL_VALUES:
        return value in RESOLVER_TERMINAL_TAIL_VALUES[key]
    pattern = RESOLVER_TERMINAL_TAIL_PATTERNS.get(key)
    if pattern is None:
        return False
    return pattern.fullmatch(value) is not None


def _sanitized_prepush_unverified_reasons(value: Any) -> list[str]:
    """Bound a prepush_unverified_reasons value: a comma-separated string or a
    list of strings becomes a fresh list of at most
    PREPUSH_UNVERIFIED_REASONS_MAX unique tokens that fully match
    PREPUSH_UNVERIFIED_REASON_TOKEN, in order. `none`, empty values and any
    other type give []. Shared by the log parser and the cache sanitizer (log
    text and cached data are untrusted); never raises."""
    try:
        if isinstance(value, str):
            tokens: list[Any] = value.split(",")
        elif isinstance(value, list):
            tokens = value
        else:
            return []
        reasons: list[str] = []
        for token in tokens:
            if (
                isinstance(token, str)
                and token != "none"
                and PREPUSH_UNVERIFIED_REASON_TOKEN.fullmatch(token) is not None
                and token not in reasons
            ):
                reasons.append(token)
                if len(reasons) >= PREPUSH_UNVERIFIED_REASONS_MAX:
                    break
        return reasons
    except Exception:  # noqa: BLE001
        return []


def _sanitized_resolver_terminal_entry(entry: Any) -> dict[str, Any] | None:
    """Rebuild one resolver_terminal entry from allowlisted keys, bounded ints
    and allowlisted tokens; None when a required field fails (cached data is
    untrusted, like ai_memory)."""
    if not isinstance(entry, dict):
        return None
    exit_class = entry.get("exit_class")
    if not isinstance(exit_class, str) or exit_class not in RESOLVER_TERMINAL_EXIT_CLASSES:
        return None
    cleaned: dict[str, Any] = {}
    for key, upper in RESOLVER_TERMINAL_INT_BOUNDS.items():
        value = entry.get(key)
        if value is None and key in ("pr", "markers"):
            cleaned[key] = None
        elif type(value) is int and 0 <= value <= upper:
            cleaned[key] = value
        else:
            return None
    cleaned["exit_class"] = exit_class
    ordered = {key: cleaned[key] for key in ("pr", "attempts", "exit_class", "rc", "fp_violations", "markers")}
    for tail_key in RESOLVER_TERMINAL_TAIL_KEYS:
        tail_value = entry.get(tail_key)
        if _resolver_terminal_tail_value_ok(tail_key, tail_value):
            ordered[tail_key] = tail_value
    prepush_reasons = _sanitized_prepush_unverified_reasons(entry.get("prepush_unverified_reasons"))
    if prepush_reasons:
        ordered["prepush_unverified_reasons"] = prepush_reasons
    # Refs #12502: each combined-prior key is kept on its own when valid; rows
    # without the keys (older caches) pass through unchanged.
    prior_reason_value = entry.get("combined_prior_reason")
    if isinstance(prior_reason_value, str) and RESOLVER_COMBINED_PRIOR_REASON_TOKEN.fullmatch(prior_reason_value):
        ordered["combined_prior_reason"] = prior_reason_value
    prior_count_value = entry.get("combined_prior_count")
    if type(prior_count_value) is int and 0 <= prior_count_value <= RESOLVER_COMBINED_PRIOR_COUNT_MAX:
        ordered["combined_prior_count"] = prior_count_value
    return ordered


def _cached_resolver_terminal(row: dict[str, Any] | None) -> list[dict[str, Any]] | None:
    if not isinstance(row, dict):
        return None
    entries = row.get("resolver_terminal")
    if not isinstance(entries, list):
        return None
    sanitized = (_sanitized_resolver_terminal_entry(entry) for entry in entries[:RESOLVER_TERMINAL_MAX_PER_RUN])
    return [entry for entry in sanitized if entry is not None]


def _sanitized_validation_summary(value: Any) -> dict[str, Any] | None:
    """Rebuild a validation_summary dict from VALIDATION_SUMMARY_KEYS only
    (allowlisted tokens, bounded ints, an <int>/<int> attempt string); None
    when any field fails. Shared by the log parser and every cache path
    (cached data is untrusted, Refs #11197)."""
    if not isinstance(value, dict):
        return None
    cleaned: dict[str, Any] = {}
    for key in ("status", "raw_status"):
        token = value.get(key)
        if not isinstance(token, str) or VALIDATION_SUMMARY_TOKEN.fullmatch(token) is None:
            return None
        cleaned[key] = token
    for key, upper in VALIDATION_SUMMARY_INT_BOUNDS.items():
        number = value.get(key)
        if type(number) is not int or not 0 <= number <= upper:
            return None
        cleaned[key] = number
    attempt = value.get("self_heal_attempt")
    if not isinstance(attempt, str) or VALIDATION_SUMMARY_ATTEMPT.fullmatch(attempt) is None:
        return None
    cleaned["self_heal_attempt"] = attempt
    return {key: cleaned[key] for key in VALIDATION_SUMMARY_KEYS}


def _cached_validation_summary(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Re-validate a cached row's validation_summary (fresh dict or None)."""
    if not isinstance(row, dict):
        return None
    return _sanitized_validation_summary(row.get("validation_summary"))


def _sanitized_validation_durations(value: Any) -> dict[str, Any] | None:
    """Rebuild a validation_durations dict from phase_secs, total_secs,
    deadline_secs and deadline_used_pct only (Refs #12583). Each sub-field is kept or dropped on its own: phase_secs
    keeps at most VALIDATION_DURATIONS_PHASE_MAX_KEYS allowlisted names with
    int (not bool) secs in 0..VALIDATION_DURATIONS_SECS_MAX; total_secs and
    deadline_secs use the same bound; deadline_used_pct is an int in
    0..VALIDATION_DURATIONS_PCT_MAX. Returns a fresh dict, or None when no
    sub-field survives. Shared by the log parser and every cache path (cached
    data is untrusted). Never raises."""
    try:
        if not isinstance(value, dict):
            return None
        cleaned: dict[str, Any] = {}
        phase_secs = value.get("phase_secs")
        if isinstance(phase_secs, dict):
            phases: dict[str, int] = {}
            for name, secs in phase_secs.items():
                if len(phases) >= VALIDATION_DURATIONS_PHASE_MAX_KEYS:
                    break
                if not isinstance(name, str) or VALIDATION_DURATIONS_PHASE_NAME.fullmatch(name) is None:
                    continue
                if type(secs) is not int or not 0 <= secs <= VALIDATION_DURATIONS_SECS_MAX:
                    continue
                phases[name] = secs
            if phases:
                cleaned["phase_secs"] = phases
        for key, upper in (
            ("total_secs", VALIDATION_DURATIONS_SECS_MAX),
            ("deadline_secs", VALIDATION_DURATIONS_SECS_MAX),
            ("deadline_used_pct", VALIDATION_DURATIONS_PCT_MAX),
        ):
            number = value.get(key)
            if type(number) is int and 0 <= number <= upper:
                cleaned[key] = number
        return cleaned or None
    except Exception:  # noqa: BLE001
        return None


def _cached_validation_durations(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Re-validate a cached row's validation_durations (fresh dict or None)."""
    if not isinstance(row, dict):
        return None
    return _sanitized_validation_durations(row.get("validation_durations"))


def _sanitized_engine_attempts(value: Any) -> dict[str, dict[str, int]] | None:
    """Rebuild an engine_attempts dict holding only the claude/reviewer maps
    (R2, Refs #11324) and the reviewer_memory_limit_models map (R5 in
    workflow-optimization-2026-12-23-3, Refs #11898). Keys must fullmatch the map's token regex; counts must
    be ints (not bools) in 1..ENGINE_ATTEMPTS_MAX_LINES_PER_RUN. Each map keeps
    at most ENGINE_ATTEMPTS_MAX_KEYS valid keys; empty maps are dropped and
    None is returned when nothing survives. Shared by the log parser and every
    cache path (cached data is untrusted)."""
    if not isinstance(value, dict):
        return None
    key_patterns = {
        "claude": ENGINE_ATTEMPTS_CLAUDE_KEY_RE,
        "reviewer": ENGINE_ATTEMPTS_REVIEWER_KEY_RE,
        "reviewer_memory_limit_models": ENGINE_ATTEMPTS_REVIEWER_MEMORY_LIMIT_MODEL_KEY_RE,
        # Refs #12631 (workflow-optimization-2026-12-30 S2).
        "capacity_wait": ENGINE_ATTEMPTS_CAPACITY_WAIT_KEY_RE,
        "broker_outage_wait": ENGINE_ATTEMPTS_BROKER_OUTAGE_WAIT_KEY_RE,
    }
    cleaned: dict[str, dict[str, int]] = {}
    for map_name in ENGINE_ATTEMPTS_MAPS:
        counts = value.get(map_name)
        if not isinstance(counts, dict):
            continue
        pattern = key_patterns[map_name]
        kept: dict[str, int] = {}
        for key, count in counts.items():
            if len(kept) >= ENGINE_ATTEMPTS_MAX_KEYS:
                break
            if not isinstance(key, str) or pattern.fullmatch(key) is None:
                continue
            if type(count) is not int or not 1 <= count <= ENGINE_ATTEMPTS_MAX_LINES_PER_RUN:
                continue
            kept[key] = count
        if kept:
            cleaned[map_name] = kept
    return cleaned or None


def _cached_engine_attempts(row: dict[str, Any] | None) -> dict[str, dict[str, int]] | None:
    """Re-validate a cached row's engine_attempts (fresh dict or None)."""
    if not isinstance(row, dict):
        return None
    return _sanitized_engine_attempts(row.get("engine_attempts"))


def _sanitized_implement_commit(value: Any) -> dict[str, Any] | None:
    """Rebuild an implement_commit dict holding only outcome, guard and
    exit_code (R4, Refs #11324). outcome must be in IMPLEMENT_COMMIT_OUTCOMES,
    guard must fullmatch IMPLEMENT_COMMIT_GUARD_TOKEN_RE and exit_code must be
    an int (not a bool) in 0..IMPLEMENT_COMMIT_EXIT_CODE_MAX. Combinations the
    emitter cannot print are rejected: "ok" needs exit_code 0 and guard
    "none"; "refused" needs a non-zero exit_code and a guard other than
    "none". Extra keys are dropped. Returns None when any field fails. Shared
    by the log parser and every cache path (cached data is untrusted)."""
    if not isinstance(value, dict):
        return None
    outcome = value.get("outcome")
    guard = value.get("guard")
    exit_code = value.get("exit_code")
    if not isinstance(outcome, str) or outcome not in IMPLEMENT_COMMIT_OUTCOMES:
        return None
    if not isinstance(guard, str) or IMPLEMENT_COMMIT_GUARD_TOKEN_RE.fullmatch(guard) is None:
        return None
    if type(exit_code) is not int or not 0 <= exit_code <= IMPLEMENT_COMMIT_EXIT_CODE_MAX:
        return None
    if outcome == "ok" and (exit_code != 0 or guard != "none"):
        return None
    if outcome == "refused" and (exit_code == 0 or guard == "none"):
        return None
    return {"outcome": outcome, "guard": guard, "exit_code": exit_code}


def _cached_implement_commit(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Re-validate a cached row's implement_commit (fresh dict or None)."""
    if not isinstance(row, dict):
        return None
    return _sanitized_implement_commit(row.get("implement_commit"))


def _sanitized_auto_merge_wait(value: Any) -> dict[str, Any] | None:
    """Rebuild an auto_merge_wait dict holding only outcome, waited_s,
    ci_state and the optional reason (Refs #12628). outcome, ci_state and
    reason (when present) must fullmatch AUTO_MERGE_WAIT_TOKEN_RE; waited_s
    must be an int (not a bool) in 0..AUTO_MERGE_WAIT_WAITED_S_MAX. Extra keys
    are dropped. Returns None when any field fails. Shared by the log parser
    and every cache path (cached data is untrusted)."""
    if not isinstance(value, dict):
        return None
    outcome = value.get("outcome")
    waited_s = value.get("waited_s")
    ci_state = value.get("ci_state")
    if not isinstance(outcome, str) or AUTO_MERGE_WAIT_TOKEN_RE.fullmatch(outcome) is None:
        return None
    if type(waited_s) is not int or not 0 <= waited_s <= AUTO_MERGE_WAIT_WAITED_S_MAX:
        return None
    if not isinstance(ci_state, str) or AUTO_MERGE_WAIT_TOKEN_RE.fullmatch(ci_state) is None:
        return None
    result: dict[str, Any] = {"outcome": outcome, "waited_s": waited_s, "ci_state": ci_state}
    if "reason" in value:
        reason = value.get("reason")
        if not isinstance(reason, str) or AUTO_MERGE_WAIT_TOKEN_RE.fullmatch(reason) is None:
            return None
        result["reason"] = reason
    return result


def _cached_auto_merge_wait(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Re-validate a cached row's auto_merge_wait (fresh dict or None)."""
    if not isinstance(row, dict):
        return None
    return _sanitized_auto_merge_wait(row.get("auto_merge_wait"))


def _sanitized_merge_detect_result(value: Any) -> dict[str, Any] | None:
    """Rebuild a merge_detect_result dict holding only outcome, rc and line
    (Refs #12628). outcome must fullmatch AUTO_MERGE_WAIT_TOKEN_RE; rc must be
    an int (not a bool) in 0..MERGE_DETECT_RESULT_RC_MAX and line an int in
    1..MERGE_DETECT_RESULT_LINE_MAX. Extra keys are dropped. Returns None when
    any field fails."""
    if not isinstance(value, dict):
        return None
    outcome = value.get("outcome")
    rc_value = value.get("rc")
    line_value = value.get("line")
    if not isinstance(outcome, str) or AUTO_MERGE_WAIT_TOKEN_RE.fullmatch(outcome) is None:
        return None
    if type(rc_value) is not int or not 0 <= rc_value <= MERGE_DETECT_RESULT_RC_MAX:
        return None
    if type(line_value) is not int or not 1 <= line_value <= MERGE_DETECT_RESULT_LINE_MAX:
        return None
    return {"outcome": outcome, "rc": rc_value, "line": line_value}


def _cached_merge_detect_result(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Re-validate a cached row's merge_detect_result (fresh dict or None)."""
    if not isinstance(row, dict):
        return None
    return _sanitized_merge_detect_result(row.get("merge_detect_result"))


def _plan_autopilot_reason_allowed(value: Any) -> bool:
    """True for an allowlisted plan-autopilot reason, "other", or engine_rc_<0..255>."""
    if not isinstance(value, str):
        return False
    if value in PLAN_AUTOPILOT_REASONS or value == FAILURE_REASON_OTHER_TOKEN:
        return True
    engine_rc = PLAN_AUTOPILOT_ENGINE_RC_REASON_RE.fullmatch(value)
    return engine_rc is not None and int(engine_rc.group(1)) <= PLAN_AUTOPILOT_ENGINE_RC_MAX


def _sanitized_plan_autopilot(value: Any) -> dict[str, Any] | None:
    """Rebuild a plan_autopilot dict holding only outcome, reason and stage
    (Refs #12924). Each value must be in its allowlist or be "other"; stage may
    also be "none". Returns None when any field fails."""
    if not isinstance(value, dict):
        return None
    outcome = value.get("outcome")
    reason = value.get("reason")
    stage = value.get("stage")
    if not isinstance(outcome, str) or (outcome not in PLAN_AUTOPILOT_OUTCOMES and outcome != FAILURE_REASON_OTHER_TOKEN):
        return None
    if not _plan_autopilot_reason_allowed(reason):
        return None
    if not isinstance(stage, str) or (stage not in PLAN_AUTOPILOT_STAGES and stage not in ("none", FAILURE_REASON_OTHER_TOKEN)):
        return None
    return {"outcome": outcome, "reason": reason, "stage": stage}


def _cached_plan_autopilot(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Re-validate a cached row's plan_autopilot (fresh dict or None)."""
    if not isinstance(row, dict):
        return None
    return _sanitized_plan_autopilot(row.get("plan_autopilot"))


def _sanitized_integration_ref(value: Any) -> dict[str, Any] | None:
    """Rebuild an integration_ref dict holding only outcome and reason
    (Refs #12924). Each value must be in its allowlist or be "other".
    Returns None when any field fails."""
    if not isinstance(value, dict):
        return None
    outcome = value.get("outcome")
    reason = value.get("reason")
    if not isinstance(outcome, str) or (outcome not in INTEGRATION_REF_OUTCOMES and outcome != FAILURE_REASON_OTHER_TOKEN):
        return None
    if not isinstance(reason, str) or (reason not in INTEGRATION_REF_REASONS and reason != FAILURE_REASON_OTHER_TOKEN):
        return None
    return {"outcome": outcome, "reason": reason}


def _cached_integration_ref(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Re-validate a cached row's integration_ref (fresh dict or None)."""
    if not isinstance(row, dict):
        return None
    return _sanitized_integration_ref(row.get("integration_ref"))


def _heal_prompt_count_field(value: Any, maximum: int) -> int | str | None:
    """Return an int (not a bool) in 0..maximum or the literal "unknown"; else None."""
    if type(value) is int and 0 <= value <= maximum:
        return value
    if isinstance(value, str) and value == "unknown":
        return "unknown"
    return None


def _sanitized_heal_prompt(value: Any) -> dict[str, Any] | None:
    """Rebuild a heal_prompt dict holding only prompt_bytes, logs_bytes, runs
    and kind (workflow-optimization-2026-12-23-3 C1, Refs #11898).
    prompt_bytes and logs_bytes must each be an int (not a bool) in
    0..HEAL_PROMPT_BYTES_MAX or the string "unknown"; runs must be an int in
    0..HEAL_PROMPT_RUNS_MAX or "unknown"; kind must fullmatch
    HEAL_PROMPT_KIND_TOKEN_RE. Extra keys are dropped. Returns None when any
    field is missing or invalid. Shared by the log parser and every cache
    path (cached data is untrusted)."""
    if not isinstance(value, dict):
        return None
    prompt_bytes = _heal_prompt_count_field(value.get("prompt_bytes"), HEAL_PROMPT_BYTES_MAX)
    logs_bytes = _heal_prompt_count_field(value.get("logs_bytes"), HEAL_PROMPT_BYTES_MAX)
    runs = _heal_prompt_count_field(value.get("runs"), HEAL_PROMPT_RUNS_MAX)
    kind = value.get("kind")
    if prompt_bytes is None or logs_bytes is None or runs is None:
        return None
    if not isinstance(kind, str) or HEAL_PROMPT_KIND_TOKEN_RE.fullmatch(kind) is None:
        return None
    return {"prompt_bytes": prompt_bytes, "logs_bytes": logs_bytes, "runs": runs, "kind": kind}


def _cached_heal_prompt(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Re-validate a cached row's heal_prompt (fresh dict or None)."""
    if not isinstance(row, dict):
        return None
    return _sanitized_heal_prompt(row.get("heal_prompt"))


def _prepush_gate_hit_timeout(fields: dict[str, Any], run2_single_run: bool = True) -> bool | None:
    """Derive prepush_hit_timeout from sanitized timing ints (Refs #12731).

    None when prepush_timeout_secs is missing; True when it is > 0 and a
    present prepush_run1_secs (or, when run2_single_run, prepush_run2_secs)
    is >= it; else False. With the repair loop's two or more turns,
    run2_secs is the sum of the re-runs, not one run, so it is not compared
    with the per-run timeout (run2_single_run=False).
    Bash SECONDS granularity can report a run killed at the timeout as
    timeout - 1, which then reads as not timed out; the issue asks for >=.
    """
    timeout_secs = fields.get("prepush_timeout_secs")
    if type(timeout_secs) is not int:
        return None
    if timeout_secs <= 0:
        return False
    run_fields = ("prepush_run1_secs", "prepush_run2_secs") if run2_single_run else ("prepush_run1_secs",)
    for run_field in run_fields:
        run_secs = fields.get(run_field)
        if type(run_secs) is int and run_secs >= timeout_secs:
            return True
    return False


def _sanitized_prepush_gate_timing(value: Any, run2_single_run: bool | None = None) -> dict[str, Any] | None:
    """Rebuild the flat pre-push gate timing fields (Refs #12731).

    Keeps only PREPUSH_GATE_TIMING_INT_FIELDS whose value is an int (not a
    bool) in 0..PREPUSH_GATE_TIMING_SECS_MAX, and derives prepush_hit_timeout
    again. Other keys are ignored. Returns None when no int field survives.
    Shared by the log parser and every cache path (cached data is untrusted).
    The parser passes run2_single_run from the line's `repair=` token. Cache
    paths (None) cannot see that token, so run2_secs counts only when the
    stored prepush_hit_timeout is exactly True: a stored False only stops
    run2_secs from being compared (run1_secs >= timeout_secs > 0 still
    derives True, which the parser would already have written), and a stored
    True survives only when run1_secs or run2_secs is >= timeout_secs. The
    analyzer (scripts/analyze_workflow_logs.py) keeps a stored False as False,
    so the two can differ only on a hand-edited row. A hand-edited True whose run2_secs is really a summed
    multi-turn total can therefore stay True (accepted: the flag feeds only
    analysis output). The parser's own output derives to the same value again.
    """
    if not isinstance(value, dict):
        return None
    timing: dict[str, Any] = {}
    for field_name in PREPUSH_GATE_TIMING_INT_FIELDS:
        field_value = value.get(field_name)
        if type(field_value) is int and 0 <= field_value <= PREPUSH_GATE_TIMING_SECS_MAX:
            timing[field_name] = field_value
    if not timing:
        return None
    if run2_single_run is None:
        run2_single_run = value.get("prepush_hit_timeout") is True
    hit_timeout = _prepush_gate_hit_timeout(timing, run2_single_run)
    if hit_timeout is not None:
        timing["prepush_hit_timeout"] = hit_timeout
    return timing


def _cached_prepush_gate_timing(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Re-validate a cached row's flat pre-push gate timing fields (fresh dict or None)."""
    if not isinstance(row, dict):
        return None
    return _sanitized_prepush_gate_timing(row)


def _copy_prepush_gate_timing_fields(source: dict[str, Any], target: dict[str, Any]) -> None:
    """Replace target's pre-push gate timing fields with source's sanitized ones.

    Safe when source is target: the sanitized copy is taken before the pop.
    """
    sanitized_timing = _sanitized_prepush_gate_timing(source)
    for field_name in PREPUSH_GATE_TIMING_RUN_FIELDS:
        target.pop(field_name, None)
    if sanitized_timing is not None:
        target.update(sanitized_timing)


def _copy_ai_memory(summary: dict[str, Any]) -> dict[str, Any]:
    """Copy an ai_memory summary (top-level dict and nested count maps) so rows share no state."""
    copied = dict(summary)
    keyword_method = summary.get("keyword_method")
    copied["keyword_method"] = dict(keyword_method) if isinstance(keyword_method, dict) else {}
    for map_name in AI_MEMORY_SUMMARY_MAP_KEYS:
        map_value = summary.get(map_name)
        if isinstance(map_value, dict):
            copied[map_name] = dict(map_value)
        else:
            copied.pop(map_name, None)
    return copied


def _cached_ai_memory(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Re-validate a cached row's ai_memory summary (cached data is untrusted, issue #10396)."""
    if not isinstance(row, dict):
        return None
    summary = row.get("ai_memory")
    if not isinstance(summary, dict):
        return None

    def _non_negative_int(value: Any) -> int:
        if type(value) is int and 0 <= value <= AI_MEMORY_SUMMARY_MAX_INT:
            return value
        return 0

    cleaned: dict[str, Any] = {key: _non_negative_int(summary.get(key)) for key in AI_MEMORY_SUMMARY_INT_KEYS}
    # retrieve_duration_ms_max is a max of per-line values, not a sum: bound it
    # like fresh parsing does (AI_MEMORY_TELEMETRY_MAX_INT, issue #12204).
    # retrieve_select_duration_ms_max is a per-line max too (Refs #12360).
    for per_line_max_key in ("retrieve_duration_ms_max", "retrieve_select_duration_ms_max"):
        if cleaned[per_line_max_key] > AI_MEMORY_TELEMETRY_MAX_INT:
            cleaned[per_line_max_key] = 0
    keyword_method = summary.get("keyword_method")
    if not isinstance(keyword_method, dict):
        keyword_method = {}
    cleaned["keyword_method"] = {
        method: _non_negative_int(keyword_method.get(method)) for method in AI_MEMORY_KEYWORD_METHODS
    }
    # Optional fail-open breakdown maps: drop invalid pairs (not zero them),
    # since the keys are open-ended labels that would otherwise reach the report.
    for map_name in AI_MEMORY_SUMMARY_MAP_KEYS:
        raw_map = summary.get(map_name)
        if not isinstance(raw_map, dict):
            continue
        key_re = AI_MEMORY_TELEMETRY_OP_RE if map_name == "fail_open_ops" else AI_MEMORY_TELEMETRY_TOKEN_RE
        cleaned_map: dict[str, int] = {}
        for map_key, map_count in raw_map.items():
            if len(cleaned_map) >= AI_MEMORY_SUMMARY_MAP_MAX_KEYS:
                break
            if not isinstance(map_key, str) or key_re.fullmatch(map_key) is None:
                continue
            if type(map_count) is not int or not 0 <= map_count <= AI_MEMORY_SUMMARY_MAX_INT:
                continue
            cleaned_map[map_key] = map_count
        if cleaned_map:
            cleaned[map_name] = cleaned_map
    if cleaned["ops"] <= 0:
        return None
    return cleaned


def _run_snapshot_for_cache(run: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "id",
        "name",
        "path",
        "status",
        "conclusion",
        "run_attempt",
        "created_at",
        "run_started_at",
        "updated_at",
        # Origin fields (issue #6637): kept so the HTTP 304 snapshot path can
        # still classify fork-origin runs. head_repository stays the raw
        # API object, the shape _run_origin_trust reads.
        "event",
        "head_repository",
    )
    snapshot = {key: run.get(key) for key in keys}
    snapshot["_workflow_family"] = run.get("_workflow_family")
    return snapshot


def _cache_warning(scope: str, error: Exception) -> None:
    print(f"::warning::rate_limit_audit_fallback {scope}: {error}", file=sys.stderr)


def _cache_read_context(
    *,
    repo_root: Path,
    memory_branch: str,
    memory_root_relative: str,
) -> tuple[dict[str, Any], str | None, Path | None]:
    if not _cache_enabled():
        return _cache_default_payload(), None, None

    branch_dir: Path | None = None
    try:
        branch_dir = read_memory_root_from_branch(
            repo_root,
            memory_branch=memory_branch,
            memory_root_relative=memory_root_relative,
        )
        memory_root = resolve_memory_root_dir(branch_dir, memory_root_relative)
        payload = get_workflow_log_analysis_cache(memory_root)
        if not isinstance(payload, dict):
            raise RuntimeError("cache payload is not an object")
        return payload, None, branch_dir
    except Exception as exc:  # noqa: BLE001
        _cache_warning("workflow-log-analysis cache read failed", exc)
        return _cache_default_payload(), str(exc), branch_dir


def _cache_write_context(
    *,
    repo_root: Path,
    memory_branch: str,
    memory_root_relative: str,
    push_retries: int,
    payload: dict[str, Any],
) -> bool:
    if not _cache_enabled():
        return False

    try:
        def _write_operation(clone_dir: Path) -> dict[str, Any] | None:
            memory_root = resolve_memory_root_dir(clone_dir, memory_root_relative)
            if put_workflow_log_analysis_cache(memory_root, payload) is None:
                return None
            return payload

        result = persist_memory_operation(
            repo_root,
            memory_branch=memory_branch,
            memory_root_relative=memory_root_relative,
            push_retries=max(1, push_retries),
            commit_message="Update workflow log analysis cache",
            operation=_write_operation,
        )
    except Exception as exc:  # noqa: BLE001
        _cache_warning("workflow-log-analysis cache persist failed", exc)
        return False

    if result.get("operation_result") is None:
        _cache_warning(
            "workflow-log-analysis cache persist failed",
            RuntimeError("cache write operation returned no payload"),
        )
        return False

    return True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Collect workflow run logs + reliability/timing metrics into JSON"
    )
    parser.add_argument(
        "--repo",
        action="append",
        default=[],
        help="Repository in owner/repo format (repeatable). Defaults to GITHUB_REPOSITORY.",
    )
    window = parser.add_mutually_exclusive_group(required=True)
    window.add_argument(
        "--lookback-days",
        type=int,
        help="Collect runs created within the last N days.",
    )
    window.add_argument(
        "--since",
        help="Collect runs created on/after ISO-8601 timestamp.",
    )
    parser.add_argument(
        "--output",
        default="workflow_log_report.json",
        help="Output report path.",
    )
    parser.add_argument(
        "--per-page",
        type=int,
        default=100,
        help="GitHub API page size.",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=10,
        help="Maximum pages fetched per endpoint.",
    )
    parser.add_argument(
        "--max-runs",
        type=int,
        default=0,
        help="Optional cap on total runs per repository (0 = unlimited).",
    )
    parser.add_argument(
        "--max-log-runs",
        type=int,
        default=15,
        help="Optional cap on notable runs to fetch raw logs for (0 = disabled).",
    )
    parser.add_argument(
        "--success-sample-rate",
        type=float,
        default=DEFAULT_SUCCESS_SAMPLE_RATE,
        help="Fraction of successful runs to randomly sample for log analysis (default 0.07 = ~7%%).",
    )
    parser.add_argument(
        "--log-output-dir",
        default=None,
        help="Optional directory path for categorized full-log export artifacts.",
    )
    parser.add_argument(
        "--slow-jobs-max",
        type=int,
        default=DEFAULT_SLOW_JOBS_MAX,
        help="Cap on extra jobs-API calls for the slowest successful trusted runs (0 = disabled).",
    )
    parser.add_argument("--pat-budget-day", help="UTC day (YYYY-MM-DD) to rank PAT usage for.")
    parser.add_argument("--pat-budget-output", help="Markdown output for the UTC-day PAT budget ranking.")
    return parser


def gh_api_json(
    endpoint: str,
    *,
    token: str,
    retries: int = 3,
    backoff_seconds: float = 1.0,
    request_headers: dict[str, str] | None = None,
    include_response_meta: bool = False,
) -> dict[str, Any] | tuple[dict[str, Any], dict[str, Any]]:
    base_env = os.environ.copy()
    if token:
        base_env["GH_TOKEN"] = token

    cmd = [
        "gh",
        "api",
        endpoint,
        "--method",
        "GET",
        "-H",
        "Accept: application/vnd.github+json",
    ]
    if request_headers:
        for key, value in request_headers.items():
            if not key or value is None:
                continue
            cmd.extend(["-H", f"{key}: {value}"])
    if include_response_meta:
        cmd.append("--include")

    for attempt in range(1, retries + 1):
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, env=base_env, timeout=60)
        except subprocess.TimeoutExpired as exc:
            if attempt < retries:
                time.sleep(backoff_seconds * attempt)
                continue
            raise RuntimeError(f"gh api timed out for {endpoint} after {exc.timeout}s") from exc

        if proc.returncode == 0:
            status_code = 200
            response_headers: dict[str, str] = {}
            output = proc.stdout.strip()
            if include_response_meta:
                status_code, response_headers, output = _parse_http_response(proc.stdout)
            if not output:
                payload: dict[str, Any] = {}
                if include_response_meta:
                    return payload, {"status_code": status_code, "headers": response_headers}
                return payload
            try:
                parsed = json.loads(output)
            except json.JSONDecodeError as exc:
                raise RuntimeError(f"Invalid JSON from gh api ({endpoint}): {exc}") from exc
            if isinstance(parsed, dict):
                if include_response_meta:
                    return parsed, {"status_code": status_code, "headers": response_headers}
                return parsed
            raise RuntimeError(f"Expected JSON object from gh api ({endpoint})")

        stderr_text = (proc.stderr or "").strip()
        stderr_lower = stderr_text.lower()
        retryable = any(marker in stderr_lower for marker in RETRY_MARKERS) and not _is_primary_rate_limit_text(
            stderr_lower
        )
        if retryable and attempt < retries:
            time.sleep(backoff_seconds * attempt)
            continue
        raise RuntimeError(
            f"gh api failed for {endpoint} (exit={proc.returncode}): {stderr_text or proc.stdout.strip()}"
        )

    raise RuntimeError(f"gh api failed for {endpoint} after retries")


def gh_api_bytes(
    endpoint: str,
    *,
    token: str,
    retries: int = 3,
    backoff_seconds: float = 1.0,
) -> bytes:
    base_env = os.environ.copy()
    if token:
        base_env["GH_TOKEN"] = token

    cmd = [
        "gh",
        "api",
        endpoint,
        "--method",
        "GET",
        "-H",
        "Accept: application/vnd.github+json",
    ]

    for attempt in range(1, retries + 1):
        try:
            proc = subprocess.run(cmd, capture_output=True, env=base_env, timeout=300)
        except subprocess.TimeoutExpired as exc:
            if attempt < retries:
                time.sleep(backoff_seconds * attempt)
                continue
            raise RuntimeError(f"gh api timed out for {endpoint} after {exc.timeout}s") from exc

        if proc.returncode == 0:
            return proc.stdout

        stderr_text = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        stderr_lower = stderr_text.lower()
        retryable = any(marker in stderr_lower for marker in RETRY_MARKERS) and not _is_primary_rate_limit_text(
            stderr_lower
        )
        if retryable and attempt < retries:
            time.sleep(backoff_seconds * attempt)
            continue
        stdout_text = (proc.stdout or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"gh api failed for {endpoint} (exit={proc.returncode}): {stderr_text or stdout_text}"
        )

    raise RuntimeError(f"gh api failed for {endpoint} after retries")


def _is_primary_rate_limit_text(text: str) -> bool:
    """True for the primary REST limit ("API rate limit exceeded"), never for a secondary-limit message."""
    lowered = str(text or "").lower()
    # Also match "API rate limit already exceeded ..." (same primary limit).
    is_primary = PRIMARY_RATE_LIMIT_MARKER in lowered or re.search(r"api rate limit already exceeded", lowered)
    return bool(is_primary) and "secondary" not in lowered


def _collector_gh_reserve_calls() -> int:
    """COLLECTOR_GH_RESERVE_CALLS: non-negative integer, default 1000; 0 turns the floor off."""
    raw = str(os.getenv("COLLECTOR_GH_RESERVE_CALLS", "") or "").strip()
    if not re.fullmatch(r"\d+", raw):
        return DEFAULT_COLLECTOR_GH_RESERVE_CALLS
    return int(raw)


class _CollectorReserveGuard:
    """Cached view of the PAT core budget for gating optional fetches.

    Input: the collector's existing token and the reserve floor. Cost: one
    gh api rate_limit call per refresh() (free against the REST limit) plus,
    when GITHUB_REPOSITORY is set, one GET repos/<repo> header read (one core
    call; the lower remaining count wins, issue #11866; skipped when
    rate_limit is already below the reserve or
    GH_CORE_BUDGET_HEADER_READ_ENABLED=false, so remaining is then the
    rate_limit count alone); with reserve 0 there are no calls and no log line. Fail open: any read or
    parse failure caches None, so below_reserve() stays False.
    """

    def __init__(self, token: str, reserve: int) -> None:
        self.token = token
        self.reserve = max(0, int(reserve))
        self.remaining: int | None = None
        self.ticks = 0
        self.reads = 0

    def refresh(self) -> None:
        if self.reserve <= 0:
            return
        self.reads += 1
        remaining: int | None = None
        try:
            payload = gh_api_json("rate_limit", token=self.token, retries=1)
            resources = payload.get("resources") if isinstance(payload, dict) else None
            core = resources.get("core") if isinstance(resources, dict) else None
            value = core.get("remaining") if isinstance(core, dict) else None
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                remaining = value
        except Exception:  # noqa: BLE001
            remaining = None
        # /rate_limit can report a used-up core allowance as healthy
        # (agents.md, issue #11866), so the lower of it and the headers of
        # one normal REST call is used; either read alone still counts. Below
        # the reserve already, a lower count cannot change the outcome.
        header_remaining = (
            self._core_remaining_from_headers() if remaining is None or remaining >= self.reserve else None
        )
        if header_remaining is not None:
            remaining = header_remaining if remaining is None else min(remaining, header_remaining)
        self.remaining = remaining
        if remaining is None:
            outcome = "unavailable"
        elif remaining < self.reserve:
            outcome = "below_reserve"
        else:
            outcome = "ok"
        print(
            f"COLLECTOR_GH_RESERVE outcome={outcome} "
            f"remaining={remaining if remaining is not None else 'unknown'} reserve={self.reserve}",
            file=sys.stderr,
        )

    def _core_remaining_from_headers(self) -> int | None:
        """Core calls left from the x-ratelimit-* headers of GET repos/<GITHUB_REPOSITORY>.

        One core call per refresh (a refused call uses up nothing). A
        primary-limit refusal counts as 0 left. None (fail open) when
        GITHUB_REPOSITORY is unset or invalid, the headers are not the core
        resource, or the read fails otherwise.
        """
        # Same kill switch as scripts/gh_api_retry.py and scripts/gh_helpers.sh.
        if str(os.getenv("GH_CORE_BUDGET_HEADER_READ_ENABLED", "true") or "true").lower() == "false":
            return None
        repo = str(os.getenv("GITHUB_REPOSITORY", "") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            return None
        try:
            result = gh_api_json(f"repos/{repo}", token=self.token, retries=1, include_response_meta=True)
        except Exception as exc:  # noqa: BLE001
            return 0 if _is_primary_rate_limit_text(str(exc)) else None
        if not isinstance(result, tuple) or len(result) != 2 or not isinstance(result[1], dict):
            return None
        headers = result[1].get("headers")
        if not isinstance(headers, dict) or str(headers.get("x-ratelimit-resource", "")).lower() != "core":
            return None
        value = str(headers.get("x-ratelimit-remaining", "")).strip()
        return int(value) if re.fullmatch(r"[0-9]{1,9}", value) else None

    def tick(self) -> None:
        self.ticks += 1
        if self.reserve > 0 and self.ticks % COLLECTOR_GH_RESERVE_REFRESH_EVERY == 0:
            self.refresh()

    def below_reserve(self) -> bool:
        return self.reserve > 0 and self.remaining is not None and self.remaining < self.reserve


def normalize_workflow_family(workflow_name: str | None, workflow_path: str | None) -> str | None:
    normalized = re.sub(r"[^a-z0-9]+", "_", f"{workflow_name or ''} {workflow_path or ''}".lower()).strip("_")

    family_matchers: tuple[tuple[str, str], ...] = (
        ("orchestrate_clarify_respond", "orchestrate_clarify_respond"),
        ("orchestrate_poller", "orchestrate_poll"),
        ("orchestrate_poll", "orchestrate_poll"),
        ("issue_pr_status", "issue_pr_status"),
        ("cancel_runs_on_pr_close", "cancel_on_pr_close"),
        ("cancel_on_pr_close", "cancel_on_pr_close"),
        ("memory_maintenance", "memory_maintenance"),
        ("review_autofix", "review_autofix"),
        ("codex_pr_self_healing_semantic_agent", "review_autofix"),
        ("ai_review", "review_autofix"),
        ("internal_review", "review_autofix"),
        ("validate", "validate"),
        ("clarify", "clarify"),
        ("plan", "plan"),
        ("implement", "implement"),
        ("orchestrate", "orchestrate"),
    )
    for marker, family in family_matchers:
        if marker in normalized:
            return family

    # workflow-optimization-2026-11-28-2 R3: consumer tier1-* workflows are not CI; classify by stem before the "ci" substring fallback.
    # The ai-/internal- prefix is stripped first so prefixed tier1 files match too.
    if workflow_path:
        tier1_stem = re.sub(r"^(ai-|internal-)", "", Path(workflow_path).stem.lower())
        if tier1_stem.startswith("tier1-"):
            return tier1_stem.replace("-", "_")

    if "ci" in normalized:
        return "ci"
    if "workflow_log_analysis" in normalized:
        return "workflow_log_analysis"

    path = (workflow_path or "").lower()
    if path:
        stem = Path(path).stem.lower()
        stem = re.sub(r"^(ai-|internal-)", "", stem)
        stem = stem.replace("-", "_")
        if stem:
            return stem

    return "other"


def _build_runs_endpoint(
    repo: str, since_utc: datetime, per_page: int, page: int,
    workflow_file: str | None = None, until_utc: datetime | None = None,
) -> str:
    query = urlencode(
        {
            "status": "completed",
            "created": (
                f"{_format_iso8601(since_utc)}..{_format_iso8601(until_utc)}"
                if until_utc else f">={_format_iso8601(since_utc)}"
            ),
            "per_page": str(per_page),
            "page": str(page),
        }
    )
    path = f"actions/workflows/{workflow_file}/runs" if workflow_file else "actions/runs"
    return f"repos/{repo}/{path}?{query}"


def list_runs_for_repo(
    repo: str,
    *,
    since_utc: datetime,
    per_page: int,
    max_pages: int,
    max_runs: int,
    token: str,
    etag: str | None = None,
    workflow_file: str | None = None,
    until_utc: datetime | None = None,
) -> tuple[list[dict[str, Any]], bool, dict[str, Any]]:
    runs: list[dict[str, Any]] = []
    capped = False
    response_meta: dict[str, Any] = {
        "status_code": 200,
        "etag": etag,
        "not_modified": False,
        "duplicate_runs_skipped": 0,
    }
    seen_run_keys: set[tuple[int, int]] = set()

    for page in range(1, max_pages + 1):
        request_headers: dict[str, str] | None = None
        if page == 1 and etag:
            request_headers = {"If-None-Match": etag}

        payload_obj, meta = gh_api_json(
            _build_runs_endpoint(repo, since_utc, per_page, page, workflow_file, until_utc),
            token=token,
            request_headers=request_headers,
            include_response_meta=True,
        )
        payload = payload_obj if isinstance(payload_obj, dict) else {}
        status_code = _to_int(meta.get("status_code"), 200) if isinstance(meta, dict) else 200
        response_headers = (meta.get("headers") if isinstance(meta, dict) else {}) or {}
        response_meta["status_code"] = status_code
        response_meta["etag"] = response_headers.get("etag") or response_meta.get("etag")

        if page == 1 and status_code == 304:
            response_meta["not_modified"] = True
            return [], False, response_meta

        page_runs = payload.get("workflow_runs") or []
        if _to_int(payload.get("total_count"), 0) >= 1000:
            response_meta["page_limit_reached"] = True
        if not page_runs:
            break

        for run in page_runs:
            family = normalize_workflow_family(run.get("name"), run.get("path"))
            if family is None:
                continue
            # Offset pagination drift: a run created between page requests
            # shifts an earlier item onto the next page, so the same
            # (id, attempt) can come back twice. Expected, not an error; keep
            # the first copy. Runs without a positive id pass through as before.
            listed_run_id = _to_int(run.get("id"), 0)
            if listed_run_id > 0:
                run_key = _cache_run_key(listed_run_id, _to_int(run.get("run_attempt"), 1))
                if run_key in seen_run_keys:
                    response_meta["duplicate_runs_skipped"] += 1
                    continue
                seen_run_keys.add(run_key)
            run_copy = dict(run)
            run_copy["_workflow_family"] = family
            runs.append(run_copy)
            if max_runs > 0 and len(runs) >= max_runs:
                capped = True
                return runs, capped, response_meta

        if page == max_pages and len(page_runs) >= per_page:
            response_meta["page_limit_reached"] = True

    return runs, capped, response_meta


def _build_jobs_endpoint(repo: str, run_id: int, per_page: int, page: int) -> str:
    query = urlencode({"filter": "all", "per_page": str(per_page), "page": str(page)})
    return f"repos/{repo}/actions/runs/{run_id}/jobs?{query}"


def _build_logs_endpoint(repo: str, run_id: int) -> str:
    return f"repos/{repo}/actions/runs/{run_id}/logs"


def list_jobs_for_run(
    repo: str,
    run_id: int,
    *,
    per_page: int,
    max_pages: int,
    token: str,
) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    for page in range(1, max_pages + 1):
        payload = gh_api_json(
            _build_jobs_endpoint(repo, run_id, per_page, page),
            token=token,
        )
        page_jobs = payload.get("jobs") or []
        if not page_jobs:
            break
        jobs.extend(page_jobs)
    return jobs


def _extract_step_name(log_file_name: str) -> str:
    parts: list[str] = []
    for raw_part in Path(log_file_name).with_suffix("").parts:
        normalized = raw_part.replace("_", " ").strip()
        normalized = re.sub(r"^\d+\s*[- ]?\s*", "", normalized)
        if not normalized:
            continue
        if not parts and normalized.lower() == "logs":
            continue
        parts.append(normalized)
    return "/".join(parts) or log_file_name


def extract_log_excerpts(log_archive: bytes, max_chars: int = LOG_EXCERPT_MAX_CHARS) -> list[dict[str, str]]:
    excerpts: list[dict[str, str]] = []
    read_limit = max(max_chars, 1) * 4
    with zipfile.ZipFile(io.BytesIO(log_archive)) as archive:
        names = sorted(name for name in archive.namelist() if not name.endswith("/"))
        for name in names:
            with archive.open(name, "r") as log_file:
                raw = log_file.read(read_limit)
            text = raw.decode("utf-8", errors="replace")
            if not text:
                continue
            excerpts.append(
                {
                    "step_name": _extract_step_name(name),
                    "excerpt": text[:max_chars],
                }
            )
    return excerpts


def _normalize_error_text(exc: Exception) -> str:
    text = " ".join(str(exc).split()).strip()
    return text or exc.__class__.__name__


def _sanitize_diagnostic_text(value: Any) -> str:
    text = "".join(character if character.isprintable() else " " for character in str(value))
    normalized = " ".join(text.split()).replace("=", ":").replace(";", ",")
    return normalized or "unknown"


def _bound_diagnostic_reason_parts(parts: list[str]) -> str | None:
    if not parts:
        return None
    combined = "; ".join(parts)
    if len(combined) <= DIAGNOSTIC_FAILURE_REASON_MAX_CHARS:
        return combined
    separator_chars = 2 * (len(parts) - 1)
    part_limit = max(1, (DIAGNOSTIC_FAILURE_REASON_MAX_CHARS - separator_chars) // len(parts))
    return "; ".join(part[:part_limit] for part in parts)[:DIAGNOSTIC_FAILURE_REASON_MAX_CHARS]


def _set_diagnostic_failure_reason(run: dict[str, Any], scope: str, detail: Any | None) -> None:
    scope_prefix = f"{_sanitize_diagnostic_text(scope)}: "
    existing = run.get("diagnostic_failure_reason")
    parts = [part for part in str(existing or "").split("; ") if part and not part.startswith(scope_prefix)]
    if detail is not None:
        parts.append(f"{scope_prefix}{_sanitize_diagnostic_text(detail)}")
    run["diagnostic_failure_reason"] = _bound_diagnostic_reason_parts(parts)


def _normalize_job_conclusions(jobs: list[dict[str, Any]]) -> list[str]:
    conclusions: set[str] = set()
    for job in jobs:
        raw_conclusion = job.get("conclusion")
        if raw_conclusion is None:
            continue
        normalized = re.sub(r"[^a-z0-9_-]+", "_", str(raw_conclusion).strip().lower()).strip("_")
        if normalized:
            conclusions.add(normalized)
    return sorted(conclusions)


def _runner_wait_from_jobs(jobs: list[dict[str, Any]]) -> dict[str, int] | None:
    """Runner queue wait per job (started_at - created_at), from the jobs payload.

    Additive (workflow-optimization-2026-11-28-2, F1): reads only the jobs
    payload the collector already fetched, so no new GitHub API call. Each
    job's wait is clamped at 0; a job with a missing or unparsable timestamp
    is skipped. Returns None when no job yields a wait, so the caller omits
    the fields (fail open). Log-line refinement ("Waiting for a runner...")
    is intentionally not used: no verified fixture of that format exists.
    """
    waits: list[int] = []
    for job in jobs or []:
        if not isinstance(job, dict):
            continue
        raw_created = job.get("created_at")
        raw_started = job.get("started_at")
        if not isinstance(raw_created, str) or not raw_created.strip():
            continue
        if not isinstance(raw_started, str) or not raw_started.strip():
            continue
        created = _parse_iso8601(raw_created)
        started = _parse_iso8601(raw_started)
        if created is None or started is None:
            continue
        waits.append(max(0, int((started - created).total_seconds())))
    if not waits:
        return None
    return {
        "runner_wait_seconds_max": max(waits),
        "runner_wait_seconds_sum": sum(waits),
    }


def _runner_slot_seconds_from_jobs(jobs: list[dict[str, Any]]) -> dict[str, int] | None:
    """Runner slot occupancy per run (sum of completed_at - started_at over jobs).

    Additive (workflow-optimization-2026-12-11, S1): reads only the jobs
    payload the collector already fetched, so no new GitHub API call. Each
    job's slot time is clamped at 0; a job with a missing or unparsable
    ``started_at`` or ``completed_at`` is skipped. ``job_count`` counts only
    the jobs that contributed. Returns None when no job yields a value, so the
    caller omits both fields (fail open). The collector fetches the jobs
    payload for failed and cancelled runs and for a bounded sample of the
    slowest successful runs (--slow-jobs-max), so the value covers those
    runs only.
    """
    slots: list[int] = []
    for job in jobs or []:
        if not isinstance(job, dict):
            continue
        raw_started = job.get("started_at")
        raw_completed = job.get("completed_at")
        if not isinstance(raw_started, str) or not raw_started.strip():
            continue
        if not isinstance(raw_completed, str) or not raw_completed.strip():
            continue
        started = _parse_iso8601(raw_started)
        completed = _parse_iso8601(raw_completed)
        if started is None or completed is None:
            continue
        slots.append(max(0, int((completed - started).total_seconds())))
    if not slots:
        return None
    return {
        "runner_slot_seconds": sum(slots),
        "job_count": len(slots),
    }


def _step_duration_seconds(obj: Any) -> int | None:
    """Seconds between ``started_at`` and ``completed_at`` of a job or step dict.

    Additive (workflow-optimization-2026-12-14, R5): reads only the jobs
    payload the collector already fetched, so no new GitHub API call. Both
    timestamps are parsed as timezone-aware UTC via ``_parse_iso8601``.
    Returns None when ``obj`` is not a dict, when either timestamp is missing,
    empty, not a string or unparsable, or when the span is negative (unlike
    the runner-wait and slot helpers, a negative span is not clamped to 0,
    because 0 would falsely read as "failed fast").
    """
    if not isinstance(obj, dict):
        return None
    raw_started = obj.get("started_at")
    raw_completed = obj.get("completed_at")
    if not isinstance(raw_started, str) or not raw_started.strip():
        return None
    if not isinstance(raw_completed, str) or not raw_completed.strip():
        return None
    started = _parse_iso8601(raw_started)
    completed = _parse_iso8601(raw_completed)
    if started is None or completed is None:
        return None
    # Check the sign before int() truncates toward zero, so a sub-second
    # negative span (e.g. -0.8 s) returns None instead of 0.
    span_seconds = (completed - started).total_seconds()
    if span_seconds < 0:
        return None
    return int(span_seconds)


def _slowest_step_name(value: Any) -> str:
    """Sanitized, length-capped job or step name for ``slowest_step``.

    Reuses ``_sanitize_diagnostic_text`` (non-printable characters become
    spaces, whitespace collapses, ``=``/``;`` are neutralised, empty becomes
    ``unknown``). A non-string name gives ``unknown``, never ``None``.
    """
    return _sanitize_diagnostic_text(value if isinstance(value, str) else "")[:SLOWEST_STEP_NAME_MAX_CHARS]


def _slowest_step_from_jobs(jobs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The step that used the most time across every job's ``steps``.

    Additive (workflow-optimization-2026-12-24, S1): reads only the jobs
    payload the collector already fetched, so no new GitHub API call. Steps
    whose ``_step_duration_seconds`` is None (missing, unparsable or negative
    span) are skipped; on a tie the first step found wins (job order, then
    step order). Returns ``{"job", "step", "seconds"}`` with sanitized,
    capped names, or None when no step has a duration so the caller omits the
    field (fail open). The collector fetches the jobs payload for failed and
    cancelled runs and for a bounded sample of the slowest successful runs
    (--slow-jobs-max), so the value covers those runs only.
    """
    best: tuple[int, Any, Any] | None = None
    for job in jobs or []:
        if not isinstance(job, dict):
            continue
        steps = job.get("steps")
        if not isinstance(steps, list):
            continue
        for step in steps:
            if not isinstance(step, dict):
                continue
            seconds = _step_duration_seconds(step)
            if seconds is None:
                continue
            if best is None or seconds > best[0]:
                best = (seconds, job.get("name"), step.get("name"))
    if best is None:
        return None
    return {
        "job": _slowest_step_name(best[1]),
        "step": _slowest_step_name(best[2]),
        "seconds": int(best[0]),
    }


def _valid_cached_slowest_step(value: Any) -> dict[str, Any] | None:
    """Revalidate a cached ``slowest_step`` (cached rows are untrusted).

    Valid means a dict with str ``job``, str ``step`` and a non-negative,
    non-bool int ``seconds``. Returns a fresh dict holding only those keys,
    with names re-sanitized and capped, or None.
    """
    if not isinstance(value, dict):
        return None
    job_name = value.get("job")
    step_name = value.get("step")
    seconds = value.get("seconds")
    if not isinstance(job_name, str) or not isinstance(step_name, str):
        return None
    if type(seconds) is not int or seconds < 0:
        return None
    return {
        "job": _slowest_step_name(job_name),
        "step": _slowest_step_name(step_name),
        "seconds": seconds,
    }


def _ensure_run_diagnostics(run: dict[str, Any]) -> dict[str, Any]:
    normalized_conclusion = str(run.get("conclusion") or "").lower()
    if run.get("jobs_fetch_status") not in {
        "success",
        "failure",
        "not_required",
        "cached",
        JOBS_FETCH_STATUS_SKIPPED_BUDGET_RESERVE,
    }:
        run["jobs_fetch_status"] = (
            "cached" if normalized_conclusion in {"failure", "cancelled"} else "not_required"
        )
    if run.get("log_download_status") not in {
        "success",
        "missing_archive",
        "transient_failure",
        "empty_archive",
        "failure",
        "not_selected",
        "cached",
        "excluded_untrusted_origin",
        JOBS_FETCH_STATUS_SKIPPED_BUDGET_RESERVE,
    }:
        run["log_download_status"] = "not_selected"
    if not isinstance(run.get("observed_job_conclusions"), list):
        run["observed_job_conclusions"] = []
    else:
        run["observed_job_conclusions"] = sorted(
            {
                normalized
                for value in run["observed_job_conclusions"]
                if (normalized := re.sub(r"[^a-z0-9_-]+", "_", str(value).strip().lower()).strip("_"))
            }
        )
    existing_reason = run.get("diagnostic_failure_reason")
    if not isinstance(existing_reason, str):
        run["diagnostic_failure_reason"] = None
    else:
        normalized_parts = [
            _sanitize_diagnostic_text(part)
            for part in existing_reason.split("; ")
            if part.strip()
        ]
        run["diagnostic_failure_reason"] = _bound_diagnostic_reason_parts(normalized_parts)
    run["workflow_validation_annotations_status"] = WORKFLOW_VALIDATION_ANNOTATIONS_STATUS
    return run


def _run_head_repository_name(run_payload: dict[str, Any]) -> str | None:
    head_repository = run_payload.get("head_repository")
    if isinstance(head_repository, dict):
        full_name = head_repository.get("full_name")
        if isinstance(full_name, str) and full_name.strip():
            return full_name.strip()
    return None


def _run_origin_trust(run_payload: dict[str, Any], repository: str) -> str:
    """Classify a raw API run payload as trusted, fork or origin_unknown.

    Issue #6637: a fork PR controls the text in its CI logs and its own
    workflow's job/step names. Such text must never reach the log-analysis
    model. Runs without origin data whose event is a pull_request variant (or
    missing, e.g. older cache snapshots) fail closed as origin_unknown.
    """
    head_name = _run_head_repository_name(run_payload)
    if head_name is not None:
        if head_name.lower() != str(repository or "").strip().lower():
            return "fork"
        return "trusted"
    event = run_payload.get("event")
    event_text = str(event).strip() if event is not None else ""
    if not event_text or event_text.startswith("pull_request"):
        return "origin_unknown"
    return "trusted"


# Fixed family vocabulary from normalize_workflow_family. A family outside it
# is derived from the workflow file stem, which a fork PR can choose.
_FIXED_WORKFLOW_FAMILIES = frozenset({
    "orchestrate_clarify_respond", "orchestrate_poll", "issue_pr_status", "cancel_on_pr_close",
    "memory_maintenance", "review_autofix", "validate", "clarify", "plan", "implement",
    "orchestrate", "ci", "workflow_log_analysis", "other",
})


def _apply_untrusted_origin_exclusion(row: dict[str, Any]) -> bool:
    """Strip log-derived and fork-controlled text from an untrusted-origin row.

    Run metadata (conclusion, status, retries, durations, timestamps, job
    conclusions) is kept so report totals stay unchanged. The workflow name,
    workflow path and head-repository name are cleared too: a fork PR's own
    workflow file sets the first two and the fork owner names the third.
    Returns True when the row was excluded.
    """
    if row.get("origin_trust", "trusted") == "trusted":
        return False
    row["log_download_status"] = "excluded_untrusted_origin"
    for key in ("log_excerpts", "cost_telemetry", "log_summary", "log_summary_meta", "full_logs", "reviewer_findings", "resolver_terminal", "ai_memory", "validation_summary", "engine_attempts", "implement_commit", "heal_prompt", "slowest_step", "auto_merge_wait", "merge_detect_result", "validation_durations", "slowest_step_unattributed_s", "claude_cost_by_step", "plan_autopilot", "integration_ref"):
        row.pop(key, None)
    # Refs #12731: flat pre-push gate timing fields are log-derived too.
    for key in PREPUSH_GATE_TIMING_RUN_FIELDS:
        row.pop(key, None)
    row["failure_point"] = {"job_name": None, "step_name": None}
    row["workflow_name"] = None
    row["workflow_path"] = None
    row["head_repository"] = None
    row["root_failure_class"] = None
    row["symptom_step"] = None
    if row.get("workflow_family") not in _FIXED_WORKFLOW_FAMILIES:
        row["workflow_family"] = "other"
    _set_diagnostic_failure_reason(row, "logs", None)
    return True


def _stamp_run_origin(row: dict[str, Any], run_payload: dict[str, Any], repository: str) -> None:
    """Stamp origin fields from the live run payload and exclude untrusted rows."""
    row["event"] = run_payload.get("event")
    row["head_repository"] = _run_head_repository_name(run_payload)
    row["origin_trust"] = _run_origin_trust(run_payload, repository)
    if _apply_untrusted_origin_exclusion(row):
        # Only repository, run id and reason: no log text, workflow name or
        # head-repository name, which a fork author controls (the row has
        # those fields cleared by _apply_untrusted_origin_exclusion too).
        print(
            f"WORKFLOW_LOG_FORK_EXCLUDED repository={_sanitize_diagnostic_text(repository)} "
            f"run_id={_to_int(row.get('run_id'), 0)} reason={row['origin_trust']}",
            file=sys.stderr,
        )


def _sanitize_missing_log_archive_detail(detail: str) -> str:
    sanitized = _sanitize_diagnostic_text(detail)
    return sanitized[:DIAGNOSTIC_FAILURE_REASON_MAX_CHARS] or "unknown"


def _is_missing_log_archive_error(error_text: str, run_id: int) -> bool:
    normalized = error_text.lower()
    has_http_missing = any(
        marker in normalized
        for marker in (
            "http 404",
            "404 not found",
            "status code 404",
            "404 error",
            "http 410",
            "410 gone",
            "status code 410",
            "410 error",
        )
    )
    has_archive_endpoint = f"actions/runs/{run_id}/logs" in normalized
    return (has_http_missing and has_archive_endpoint) or "log archive not found" in normalized


def _normalize_log_archive_exception(repo: str, run_id: int, exc: Exception) -> Exception:
    detail = _normalize_error_text(exc)
    if _is_missing_log_archive_error(detail, run_id):
        sanitized_detail = _sanitize_missing_log_archive_detail(detail)
        wrapped = RuntimeError(
            f"{MISSING_LOG_ARCHIVE_MARKER} repository={repo} run_id={run_id} detail={sanitized_detail}"
        )
        wrapped.__cause__ = exc
        return wrapped
    return exc


def _is_retryable_log_archive_exception(exc: Exception) -> bool:
    message = _normalize_error_text(exc).lower()
    return any(marker in message for marker in RETRY_MARKERS) and not _is_primary_rate_limit_text(message)


def _append_log_error(errors: list[dict[str, str]], repository: str, run_id: int, exc: Exception) -> None:
    errors.append(
        {
            "repository": repository,
            "run_id": str(run_id),
            "scope": "logs",
            "message": _normalize_error_text(exc),
        }
    )


def _fetch_run_log_archive(
    repo: str,
    run_id: int,
    *,
    token: str,
    cache: dict[tuple[str, int], bytes | Exception] | None = None,
) -> bytes:
    identity = (repo, run_id)
    if cache is not None and identity in cache:
        cached = cache[identity]
        if isinstance(cached, Exception):
            raise cached
        return cached

    endpoint = _build_logs_endpoint(repo, run_id)
    for attempt in range(1, LOG_ARCHIVE_FETCH_RETRIES + 1):
        try:
            payload = gh_api_bytes(endpoint, token=token, retries=1)
        except Exception as exc:  # noqa: BLE001
            normalized_exc = _normalize_log_archive_exception(repo, run_id, exc)
            is_missing_archive = _normalize_error_text(normalized_exc).startswith(
                f"{MISSING_LOG_ARCHIVE_MARKER} "
            )
            if (
                not is_missing_archive
                and attempt < LOG_ARCHIVE_FETCH_RETRIES
                and _is_retryable_log_archive_exception(normalized_exc)
            ):
                time.sleep(LOG_ARCHIVE_FETCH_BACKOFF_SECONDS * attempt)
                continue
            if cache is not None:
                cache[identity] = normalized_exc
            if is_missing_archive:
                raise normalized_exc from exc
            raise

        if not payload:
            if cache is not None:
                cache[identity] = payload
            return payload
        if cache is not None:
            cache[identity] = payload
        return payload


# A failed job none of whose steps reached one of these conclusions failed
# while queued or before a runner picked it up (only skipped/null steps).
PRE_RUNNER_FAILURE_STEP_NAME = "pre_runner_failure"
# GitHub's runner-provisioning step; a failure there gets this root failure class.
RUNNER_SETUP_STEP_NAME = "Set up job"
RUNNER_SETUP_FAILED_ROOT_FAILURE_CLASS = "runner_setup_failed"
# A failed review "Detect merge conflicts" step (Refs #12628) gets this class
# when no stronger class applies. The run summary's default finalize reason
# clean_review_no_commit is weak and may be replaced.
MERGE_DETECT_STEP_NAME = "Detect merge conflicts"
MERGE_DETECT_ERROR_ROOT_FAILURE_CLASS = "merge_detect_error"
MERGE_DETECT_WEAK_ROOT_FAILURE_CLASSES = frozenset({"clean_review_no_commit"})
_PRE_RUNNER_STEP_CONCLUSIONS = frozenset(
    {"success", "failure", "cancelled", "neutral", "timed_out", "action_required", "startup_failure"}
)


def _job_never_ran_a_step(job: dict[str, Any]) -> bool:
    steps = job.get("steps")
    if not isinstance(steps, list) or not steps:
        return True
    for step in steps:
        if not isinstance(step, dict):
            continue
        if str(step.get("conclusion") or "").lower() in _PRE_RUNNER_STEP_CONCLUSIONS:
            return False
    return True


def _terminal_step_entry_of_job(job: dict[str, Any]) -> dict[str, Any] | None:
    """Return the step dict that ended the job, or None.

    Picks the last step whose conclusion is neither skipped nor success (for
    example cancelled or timed_out). Falls back to the last step that ran (a
    non-empty conclusion other than skipped). A null or empty conclusion means
    the step never ran, so it is never picked. ``_terminal_step_of_job``
    delegates here so the name and the duration always describe the same step,
    even when step names repeat.
    """
    steps = job.get("steps")
    if not isinstance(steps, list):
        return None
    terminal: dict[str, Any] | None = None
    last_ran: dict[str, Any] | None = None
    for step in steps:
        if not isinstance(step, dict):
            continue
        conclusion = str(step.get("conclusion") or "").lower()
        if not conclusion or conclusion == "skipped":
            continue
        last_ran = step
        if conclusion != "success":
            terminal = step
    if terminal is not None:
        return terminal
    return last_ran


def _terminal_step_of_job(job: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return (name, lower-cased conclusion) of the step that ended the job.

    Picks the last step whose conclusion is neither skipped nor success (for
    example cancelled or timed_out). Falls back to the last step that ran (a
    non-empty conclusion other than skipped). A null or empty conclusion means
    the step never ran, so it is never picked. Returns (None, None) when no
    step matches.
    """
    entry = _terminal_step_entry_of_job(job)
    if entry is None:
        return None, None
    name = entry.get("name")
    conclusion = str(entry.get("conclusion") or "").lower()
    return (name if isinstance(name, str) else None, conclusion)


def extract_failure_point(jobs: list[dict[str, Any]]) -> dict[str, Any]:
    # Additive (workflow-optimization-2026-12-14, R5): every return that has a
    # job also carries job_duration_seconds and step_duration_seconds (int
    # seconds, or None when a timestamp is missing, unparsable or the span is
    # negative), computed from the jobs payload already fetched. Existing keys
    # and values are unchanged; cached rows without the new keys are reused.
    for job in jobs:
        for step in job.get("steps") or []:
            if (step.get("conclusion") or "").lower() == "failure":
                return {
                    "job_name": job.get("name"),
                    "step_name": step.get("name"),
                    "job_duration_seconds": _step_duration_seconds(job),
                    "step_duration_seconds": _step_duration_seconds(step),
                }

    for job in jobs:
        if (job.get("conclusion") or "").lower() == "failure":
            if _job_never_ran_a_step(job):
                return {
                    "job_name": job.get("name"),
                    "step_name": PRE_RUNNER_FAILURE_STEP_NAME,
                    "job_duration_seconds": _step_duration_seconds(job),
                    "step_duration_seconds": None,
                }
            # Additive: the job ran steps but none concluded failure (the last
            # one was cancelled or timed out, for example). step_name stays None
            # for existing readers; terminal_step names the step that ended it.
            terminal_step, terminal_step_conclusion = _terminal_step_of_job(job)
            terminal_entry = _terminal_step_entry_of_job(job)
            return {
                "job_name": job.get("name"),
                "step_name": None,
                "terminal_step": terminal_step,
                "terminal_step_conclusion": terminal_step_conclusion,
                "job_duration_seconds": _step_duration_seconds(job),
                "step_duration_seconds": _step_duration_seconds(terminal_entry),
            }

    return {
        "job_name": None,
        "step_name": None,
    }


def _extract_cancelled_point(jobs: list[dict[str, Any]]) -> dict[str, str | None]:
    for job in jobs:
        for step in job.get("steps") or []:
            if (step.get("conclusion") or "").lower() == "cancelled":
                return {
                    "job_name": job.get("name"),
                    "step_name": step.get("name") or "cancelled_before_first_step",
                }

    for job in jobs:
        if (job.get("conclusion") or "").lower() == "cancelled":
            return {
                "job_name": job.get("name"),
                "step_name": "cancelled_before_first_step",
            }

    return {
        "job_name": None,
        "step_name": None,
    }


def _cached_row_needs_cancelled_failure_point_backfill(
    run: dict[str, Any],
    cached_row: dict[str, Any] | None,
    cancelled_jobs_seen_lookup: set[int],
    cancelled_failure_point_version: int,
) -> bool:
    run_id = _to_int(run.get("id"), 0)
    if run_id <= 0 or (run.get("conclusion") or "").lower() != "cancelled" or not isinstance(cached_row, dict):
        return False

    failure_point = cached_row.get("failure_point")
    has_failure_point = isinstance(failure_point, dict) and bool(
        failure_point.get("job_name") or failure_point.get("step_name")
    )
    if cancelled_failure_point_version < WORKFLOW_LOG_CACHE_CANCELLED_FAILURE_POINT_VERSION:
        return True
    if run_id in cancelled_jobs_seen_lookup:
        return False
    if not isinstance(failure_point, dict):
        return True
    return not has_failure_point


def _cached_row_needs_terminal_step_backfill(
    run: dict[str, Any],
    cached_row: dict[str, Any] | None,
    terminal_step_failure_point_version: int,
) -> bool:
    """True when a cached failure row predates failure_point.terminal_step.

    Only trusted-shaped rows with a job_name, step_name None and no
    terminal_step key qualify: pre-runner and real failed-step rows carry a
    step_name, and untrusted rows have job_name None.
    """
    if terminal_step_failure_point_version >= WORKFLOW_LOG_CACHE_TERMINAL_STEP_FAILURE_POINT_VERSION:
        return False
    run_id = _to_int(run.get("id"), 0)
    if run_id <= 0 or (run.get("conclusion") or "").lower() != "failure" or not isinstance(cached_row, dict):
        return False
    failure_point = cached_row.get("failure_point")
    if not isinstance(failure_point, dict):
        return False
    return (
        bool(failure_point.get("job_name"))
        and failure_point.get("step_name") is None
        and "terminal_step" not in failure_point
    )


def _carry_cached_log_fields_into_backfill_row(row: dict[str, Any], cached_row: dict[str, Any]) -> None:
    """Copy a cached row's log-derived fields into a terminal-step backfill row.

    The backfill only adds failure_point keys, so the cached log excerpts,
    telemetry and log status survive (no log archive is downloaded again).
    Cached values are re-validated the same way the cached-reuse branch does;
    _stamp_run_origin still strips them afterwards for untrusted rows.
    """
    carried_excerpts = _cached_log_excerpts(cached_row)
    carried_cost_telemetry = _cached_cost_telemetry(cached_row)
    if carried_excerpts is not None:
        row["log_excerpts"] = carried_excerpts
    if carried_cost_telemetry is not None:
        row["cost_telemetry"] = carried_cost_telemetry
    carried_reviewer_findings = _cached_reviewer_findings(cached_row)
    if carried_reviewer_findings:
        row["reviewer_findings"] = carried_reviewer_findings
    carried_resolver_terminal = _cached_resolver_terminal(cached_row)
    if carried_resolver_terminal:
        row["resolver_terminal"] = carried_resolver_terminal
    carried_ai_memory = _cached_ai_memory(cached_row)
    if carried_ai_memory is not None:
        row["ai_memory"] = _copy_ai_memory(carried_ai_memory)
    carried_validation_summary = _cached_validation_summary(cached_row)
    if carried_validation_summary is not None:
        row["validation_summary"] = carried_validation_summary
    carried_validation_durations = _cached_validation_durations(cached_row)
    if carried_validation_durations is not None:
        row["validation_durations"] = carried_validation_durations
    carried_engine_attempts = _cached_engine_attempts(cached_row)
    if carried_engine_attempts is not None:
        row["engine_attempts"] = carried_engine_attempts
    carried_claude_cost_by_step = _cached_claude_cost_by_step(cached_row)
    if carried_claude_cost_by_step is not None:
        row["claude_cost_by_step"] = carried_claude_cost_by_step
    carried_implement_commit = _cached_implement_commit(cached_row)
    if carried_implement_commit is not None:
        row["implement_commit"] = carried_implement_commit
    carried_auto_merge_wait = _cached_auto_merge_wait(cached_row)
    if carried_auto_merge_wait is not None:
        row["auto_merge_wait"] = carried_auto_merge_wait
    carried_merge_detect_result = _cached_merge_detect_result(cached_row)
    if carried_merge_detect_result is not None:
        row["merge_detect_result"] = carried_merge_detect_result
    carried_plan_autopilot = _cached_plan_autopilot(cached_row)
    if carried_plan_autopilot is not None:
        row["plan_autopilot"] = carried_plan_autopilot
    carried_integration_ref = _cached_integration_ref(cached_row)
    if carried_integration_ref is not None:
        row["integration_ref"] = carried_integration_ref
    carried_heal_prompt = _cached_heal_prompt(cached_row)
    if carried_heal_prompt is not None:
        row["heal_prompt"] = carried_heal_prompt
    carried_prepush_gate_timing = _cached_prepush_gate_timing(cached_row)
    if carried_prepush_gate_timing is not None:
        row.update(carried_prepush_gate_timing)
    row["root_failure_class"] = _root_failure_class_from_value(cached_row.get("root_failure_class"))
    # workflow-optimization-2026-12-22 R4: the logs are not downloaded again,
    # so keep a valid cached failing_test when the rebuilt failure_point still
    # names the same job and step.
    carried_failing_test = _cached_ci_failing_test(cached_row.get("failure_point"))
    rebuilt_failure_point = row.get("failure_point")
    if carried_failing_test is not None and isinstance(rebuilt_failure_point, dict):
        cached_failure_point = cached_row["failure_point"]
        if (
            rebuilt_failure_point.get("job_name") == cached_failure_point.get("job_name")
            and rebuilt_failure_point.get("step_name") == cached_failure_point.get("step_name")
        ):
            rebuilt_failure_point["failing_test"] = carried_failing_test
    # workflow-optimization-2026-12-24 R4 (Refs #11982): carry a valid cached
    # failing_test_case under the same job/step check, independently of
    # failing_test (poll unittest output usually has no pytest FAILED line).
    carried_failing_test_case = _cached_ci_failing_test_case(cached_row.get("failure_point"))
    if carried_failing_test_case is not None and isinstance(rebuilt_failure_point, dict):
        cached_case_failure_point = cached_row["failure_point"]
        if (
            rebuilt_failure_point.get("job_name") == cached_case_failure_point.get("job_name")
            and rebuilt_failure_point.get("step_name") == cached_case_failure_point.get("step_name")
        ):
            rebuilt_failure_point["failing_test_case"] = carried_failing_test_case
    if carried_excerpts is not None and carried_cost_telemetry is not None:
        row["log_download_status"] = "cached"
    elif cached_row.get("log_download_status") in {
        "missing_archive", "transient_failure", "empty_archive", "failure"
    }:
        row["log_download_status"] = cached_row["log_download_status"]
        cached_logs_reasons = [
            part
            for part in str(cached_row.get("diagnostic_failure_reason") or "").split("; ")
            if part.startswith("logs: ")
        ]
        if cached_logs_reasons:
            _set_diagnostic_failure_reason(row, "logs", cached_logs_reasons[0][len("logs: "):])


def _symptom_step_from_failure_point(failure_point: Any) -> Any:
    """Mirror step_name; fall back to terminal_step only when step_name is None."""
    if not isinstance(failure_point, dict):
        return None
    step_name = failure_point.get("step_name")
    if step_name is not None:
        return step_name
    terminal_step = failure_point.get("terminal_step")
    return terminal_step if isinstance(terminal_step, str) else None


def compute_run_metrics(
    repository: str,
    run: dict[str, Any],
    jobs: list[dict[str, Any]],
    *,
    jobs_fetch_status: str | None = None,
    diagnostic_failure_reason: Any | None = None,
) -> dict[str, Any]:
    run_attempt = max(1, _to_int(run.get("run_attempt"), 1))
    retries = max(0, run_attempt - 1)

    started_at = _parse_iso8601(run.get("run_started_at"))
    updated_at = _parse_iso8601(run.get("updated_at"))
    duration_seconds = 0
    if started_at and updated_at:
        duration_seconds = max(0, int((updated_at - started_at).total_seconds()))

    conclusion = run.get("conclusion")
    normalized_conclusion = (conclusion or "").lower()
    failure_point = {"job_name": None, "step_name": None}
    if normalized_conclusion == "failure":
        failure_point = extract_failure_point(jobs)
    elif normalized_conclusion == "cancelled":
        failure_point = _extract_cancelled_point(jobs)
        if not (failure_point.get("job_name") or failure_point.get("step_name")):
            failure_point = extract_failure_point(jobs)

    row = {
        "repository": repository,
        "run_id": run.get("id"),
        "workflow_name": run.get("name"),
        "workflow_path": run.get("path"),
        "workflow_family": run.get("_workflow_family"),
        "status": run.get("status"),
        "conclusion": conclusion,
        "run_attempt": run_attempt,
        "retries": retries,
        "created_at": run.get("created_at"),
        "run_started_at": run.get("run_started_at"),
        "updated_at": run.get("updated_at"),
        "duration_seconds": duration_seconds,
        "failure_point": failure_point,
        # Additive: the structured root cause comes from the run's own logs
        # (_apply_root_failure_class_from_full_logs); symptom_step mirrors
        # failure_point.step_name, which stays unchanged, and falls back to
        # failure_point.terminal_step only when step_name is None.
        "root_failure_class": None,
        "symptom_step": _symptom_step_from_failure_point(failure_point),
        "jobs_fetch_status": jobs_fetch_status
        or ("success" if normalized_conclusion in {"failure", "cancelled"} else "not_required"),
        "log_download_status": "not_selected",
        "diagnostic_failure_reason": None,
        "observed_job_conclusions": _normalize_job_conclusions(jobs),
        "workflow_validation_annotations_status": WORKFLOW_VALIDATION_ANNOTATIONS_STATUS,
    }
    # Additive: runner queue wait from the already-fetched jobs payload;
    # omitted entirely when no job carries usable timestamps.
    runner_wait = _runner_wait_from_jobs(jobs)
    if runner_wait is not None:
        row.update(runner_wait)
    # Additive: runner slot occupancy (job run time) from the same jobs
    # payload; omitted entirely when no job carries usable timestamps.
    runner_slots = _runner_slot_seconds_from_jobs(jobs)
    if runner_slots is not None:
        row.update(runner_slots)
    # Additive (wfopt-2026-12-24 S1): the step that used the most time, from
    # the same jobs payload. Fail open: the issue requires that the run row
    # never fails, so any error leaves the field absent (never null).
    try:
        slowest_step = _slowest_step_from_jobs(jobs)
    except Exception:
        slowest_step = None
    if slowest_step is not None:
        row["slowest_step"] = slowest_step
    if diagnostic_failure_reason is not None:
        _set_diagnostic_failure_reason(row, "jobs", diagnostic_failure_reason)
    row["event"] = run.get("event")
    row["head_repository"] = _run_head_repository_name(run)
    row["origin_trust"] = _run_origin_trust(run, repository)
    _apply_untrusted_origin_exclusion(row)
    return row


def _dedupe_errors(errors: list[dict[str, str]]) -> list[dict[str, str]]:
    deduped: list[dict[str, str]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for error in errors:
        key = (
            str(error.get("repository") or ""),
            str(error.get("run_id") or ""),
            str(error.get("scope") or ""),
            str(error.get("message") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(error)
    return deduped


def _percentile(values: list[int], percentile: int) -> float:
    if not values:
        return 0.0
    sorted_values = sorted(values)
    rank = int(math.ceil((percentile / 100.0) * len(sorted_values)))
    index = max(0, min(len(sorted_values) - 1, rank - 1))
    return float(sorted_values[index])


def _runner_wait_family_stats(runs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per-family p50/p95 of runner_wait_seconds_max over runs that carry it.

    Rows without the field (no jobs payload, or cached before the field
    existed) are left out; families with no qualifying run are omitted.
    The jobs payload is fetched for failed and cancelled runs and for a
    bounded sample of the slowest successful runs (--slow-jobs-max), so these
    percentiles describe those runs' queue wait, not the whole family's.
    """
    by_family: dict[str, list[int]] = {}
    for item in runs:
        value = item.get("runner_wait_seconds_max")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            continue
        family = str(item.get("workflow_family") or "other")
        by_family.setdefault(family, []).append(value)
    return {
        family: {
            "runs": len(values),
            "p50_runner_wait_seconds": _percentile(values, 50),
            "p95_runner_wait_seconds": _percentile(values, 95),
        }
        for family, values in sorted(by_family.items())
    }


def _runner_slots_family_stats(runs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per-family sums of runner_slot_seconds and job_count over runs that carry both.

    Rows without the fields (no jobs payload, or cached before the fields
    existed) or with a non-int, bool or negative value are left out; families
    with no qualifying run are omitted. The jobs payload is fetched for failed
    and cancelled runs and for a bounded sample of the slowest successful runs
    (--slow-jobs-max), so these sums describe those runs only.
    """
    by_family: dict[str, dict[str, int]] = {}
    for item in runs:
        slot_value = item.get("runner_slot_seconds")
        count_value = item.get("job_count")
        if isinstance(slot_value, bool) or not isinstance(slot_value, int) or slot_value < 0:
            continue
        if isinstance(count_value, bool) or not isinstance(count_value, int) or count_value < 0:
            continue
        family = str(item.get("workflow_family") or "other")
        entry = by_family.setdefault(family, {"n": 0, "slot_seconds_sum": 0, "job_count_sum": 0})
        entry["n"] += 1
        entry["slot_seconds_sum"] += slot_value
        entry["job_count_sum"] += count_value
    return {family: dict(entry) for family, entry in sorted(by_family.items())}


def build_report(
    repositories: list[str],
    runs: list[dict[str, Any]],
    errors: list[dict[str, str]],
    *,
    success_sample_rate: float = DEFAULT_SUCCESS_SAMPLE_RATE,
    coverage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    durations = [int(item.get("duration_seconds", 0)) for item in runs]
    success_count = sum(1 for item in runs if (item.get("conclusion") or "").lower() == "success")
    failure_count = sum(1 for item in runs if (item.get("conclusion") or "").lower() == "failure")
    cancelled_count = sum(1 for item in runs if (item.get("conclusion") or "").lower() == "cancelled")
    other_count = sum(
        1
        for item in runs
        if (item.get("conclusion") or "").lower() not in {"success", "failure", "cancelled"}
    )

    observed_families = sorted({str(item.get("workflow_family") or "other") for item in runs})
    avg_duration = float(sum(durations) / len(durations)) if durations else 0.0
    sampled_success_count = sum(1 for item in runs if item.get("_success_sampled"))

    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": _format_iso8601(datetime.now(timezone.utc)),
        "scope": {
            "repositories": repositories,
            "workflow_families": observed_families,
            "source": "github_actions_api",
            "success_sample_rate": success_sample_rate,
        },
        "runs": runs,
        "summary": {
            "total_runs": len(runs),
            "success_count": success_count,
            "failure_count": failure_count,
            "cancelled_count": cancelled_count,
            "other_count": other_count,
            "avg_duration_seconds": avg_duration,
            "p50_duration_seconds": _percentile(durations, 50),
            "p95_duration_seconds": _percentile(durations, 95),
            "sampled_success_runs": sampled_success_count,
            "cost_telemetry": aggregate_run_cost_telemetry(runs),
            # Additive: per-family runner queue wait (see _runner_wait_family_stats).
            "runner_wait_by_family": _runner_wait_family_stats(runs),
            # Additive: per-family runner slot occupancy (see _runner_slots_family_stats).
            "runner_slots_by_family": _runner_slots_family_stats(runs),
        },
        "errors": errors,
    }
    # Additive (P3): collection coverage is present only when main() supplies
    # it, so existing callers and readers see an unchanged report shape.
    if coverage is not None:
        report["coverage"] = coverage
    return report


def _sort_runs_by_created_desc(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        runs,
        key=lambda item: (
            _parse_iso8601(item.get("created_at")) or datetime.min.replace(tzinfo=timezone.utc),
            str(item.get("repository") or ""),
            _to_int(item.get("run_id"), _to_int(item.get("id"), 0)),
        ),
        reverse=True,
    )


def _is_jobless_zero_second_failure(run: dict[str, Any]) -> bool:
    """True when a run took 0 seconds and recorded no job.

    workflow-optimization-2026-12-22 R1: such runs (for example 0-second
    ``tier1_*`` runs that never started a job) have no downloadable log and
    return HTTP 404. Both log selectors use this as a stable secondary sort key
    so failures that actually ran come first. Pure: reads only, no I/O.
    """
    if _to_int(run.get("duration_seconds"), 0) > 0:
        return False
    failure_point = run.get("failure_point")
    if isinstance(failure_point, dict) and failure_point.get("job_name"):
        return False
    if run.get("observed_job_conclusions"):
        return False
    return True


def _failure_log_rank(run: dict[str, Any]) -> int:
    # workflow-optimization-2026-12-14 R1: sort key for the log selectors, 1 for
    # job-less 0-second runs (404 log archives) and 0 for runs that ran.
    return int(_is_jobless_zero_second_failure(run))


def _log_selection_failure_signature(run: Any) -> tuple[str, str, str]:
    # workflow-optimization-2026-12-26 R3: (repository, workflow_family, step)
    # key that select_notable_runs_for_logs uses to give each distinct failure
    # a log slot before repeats. step is failure_point.step_name, else
    # failure_point.job_name (each only when a non-empty string), else "".
    # Pure: reads only, never raises.
    if not isinstance(run, dict):
        run = {}
    failure_point = run.get("failure_point")
    if not isinstance(failure_point, dict):
        failure_point = {}
    step = ""
    step_name = failure_point.get("step_name")
    job_name = failure_point.get("job_name")
    if isinstance(step_name, str) and step_name:
        step = step_name
    elif isinstance(job_name, str) and job_name:
        step = job_name
    return (
        str(run.get("repository") or ""),
        str(run.get("workflow_family") or "other"),
        step,
    )


def _run_created_at(run: dict[str, Any]) -> datetime:
    return _parse_iso8601(run.get("created_at")) or datetime.min.replace(tzinfo=timezone.utc)


def _run_identity(run: dict[str, Any]) -> tuple[str, int]:
    return str(run.get("repository") or ""), _to_int(run.get("run_id"), 0)


def _eligible_runs_for_log_selection(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Issue #6637: untrusted-origin runs (fork PRs, unknown PR origin) never
    # feed log download, excerpts, or the categorized export. Rows without an
    # origin stamp are treated as trusted; every production row is stamped
    # in main().
    return [
        run
        for run in runs
        if isinstance(run, dict)
        and bool(run.get("repository"))
        and _to_int(run.get("run_id"), 0) > 0
        and run.get("origin_trust", "trusted") == "trusted"
        and run.get("log_download_status") != "excluded_untrusted_origin"
    ]


def _slow_run_selection_sort_key(item: dict[str, Any]) -> tuple[int, datetime, str, int]:
    # Mirrors the global slow_runs sort key in select_notable_runs_for_logs()
    # and the categorized-export selector (use with reverse=True), so the runs
    # chosen for the slow-run jobs fetch are the ones the report lists as slow.
    return (
        _to_int(item.get("duration_seconds"), 0),
        _run_created_at(item),
        str(item.get("repository") or ""),
        _to_int(item.get("run_id"), _to_int(item.get("id"), 0)),
    )


# Job-derived row keys compute_run_metrics() sets from a jobs payload. The
# slow-run jobs fetch copies only these into an existing row; a key the
# recomputed row omits is popped, as compute_run_metrics() leaves it out.
_SLOW_RUN_JOB_DERIVED_KEYS = (
    "jobs_fetch_status",
    "observed_job_conclusions",
    "runner_wait_seconds_max",
    "runner_wait_seconds_sum",
    "runner_slot_seconds",
    "job_count",
    "slowest_step",
)


def _fetch_jobs_for_slow_successful_runs(
    run_rows: list[dict[str, Any]],
    live_runs: dict[tuple[str, int, int], dict[str, Any]],
    *,
    max_count: int,
    per_page: int,
    max_pages: int,
    token: str,
    errors: list[dict[str, str]],
    reserve_guard: _CollectorReserveGuard | None = None,
) -> dict[str, int]:
    """Fetch jobs for the slowest successful trusted runs (wfopt-2026-12-28 S2).

    Input: the built run rows (changed in place) and the live run payloads
    keyed by (repository, run_id, run_attempt). Cost: one jobs page per
    chosen run, so at most max_count jobs requests; a transient error is
    retried by gh_api_json (up to 3 attempts, as on the failure path), so a
    degraded API can cost up to 3 * max_count requests. max_pages is capped
    at 1 here, so a run with per_page jobs or more (filter=all spans every
    attempt) is read from its first page only and its row gets the
    diagnostic reason "jobs: first_page_only". Candidates are trusted rows
    whose conclusion is success
    (failed and cancelled runs keep their existing fetch path) with
    jobs_fetch_status "not_required", or "failure" left by this pass in an
    earlier collection and reused from the cache (retried within the cap).
    A row reused from the cache
    with "success" is never fetched again. Fail open: an exception marks the
    row jobs_fetch_status="failure", records the jobs diagnostic reason and
    an errors entry, and never raises. Returns fetched/failed/candidates.
    With reserve_guard below the PAT reserve floor a chosen row is marked
    jobs_fetch_status="skipped_budget_reserve" without an API call; that
    value stays a candidate, so a later collection fetches it again.
    """
    counts = {"fetched": 0, "failed": 0, "candidates": 0}
    if max_count <= 0:
        return counts
    candidates: list[dict[str, Any]] = []
    for row in _eligible_runs_for_log_selection(run_rows):
        if (row.get("conclusion") or "").lower() != "success":
            continue
        if row.get("jobs_fetch_status") not in {
            "not_required",
            "failure",
            JOBS_FETCH_STATUS_SKIPPED_BUDGET_RESERVE,
        }:
            continue
        live_key = (
            str(row.get("repository")),
            _to_int(row.get("run_id"), 0),
            max(1, _to_int(row.get("run_attempt"), 1)),
        )
        if live_key not in live_runs:
            continue
        candidates.append(row)
    counts["candidates"] = len(candidates)
    # Never-tried rows rank ahead of rows a previous collection left at
    # "failure", so a persistently failing run cannot hold a slot over them.
    candidates.sort(
        key=lambda row: (row.get("jobs_fetch_status") != "failure", _slow_run_selection_sort_key(row)),
        reverse=True,
    )

    chosen: list[dict[str, Any]] = []
    chosen_identities: set[tuple[str, int]] = set()
    for row in candidates:
        if len(chosen) >= max_count:
            break
        identity = _run_identity(row)
        if identity in chosen_identities:
            continue
        chosen_identities.add(identity)
        chosen.append(row)

    for row in chosen:
        repository = str(row.get("repository"))
        run_id = _to_int(row.get("run_id"), 0)
        live_run = live_runs[(repository, run_id, max(1, _to_int(row.get("run_attempt"), 1)))]
        if reserve_guard is not None:
            # Tick first so a periodic re-read also runs on skip paths and
            # its fresh balance gates this row.
            reserve_guard.tick()
            if reserve_guard.below_reserve():
                row["jobs_fetch_status"] = JOBS_FETCH_STATUS_SKIPPED_BUDGET_RESERVE
                _set_diagnostic_failure_reason(row, "jobs", None)
                continue
        try:
            jobs = list_jobs_for_run(
                repository,
                run_id,
                per_page=per_page,
                # One jobs page per chosen run, so --slow-jobs-max bounds
                # the extra API calls (list_jobs_for_run otherwise asks for a
                # trailing empty page); gh_api_json still retries a
                # transient error, up to 3 attempts.
                max_pages=min(max_pages, 1),
                token=token,
            )
            recomputed = compute_run_metrics(repository, live_run, jobs, jobs_fetch_status="success")
        except Exception as exc:  # noqa: BLE001
            row["jobs_fetch_status"] = "failure"
            _set_diagnostic_failure_reason(row, "jobs", _normalize_error_text(exc))
            errors.append(
                {
                    "repository": repository,
                    "run_id": str(run_id),
                    "scope": "jobs",
                    "message": str(exc),
                }
            )
            counts["failed"] += 1
            continue
        for job_key in _SLOW_RUN_JOB_DERIVED_KEYS:
            if job_key in recomputed:
                row[job_key] = recomputed[job_key]
            else:
                row.pop(job_key, None)
        # A full first page may hide more jobs, so job_count, runner slot and
        # wait sums and slowest_step can be undercounted: mark the row.
        first_page_full = per_page > 0 and len(jobs) >= per_page
        _set_diagnostic_failure_reason(row, "jobs", "first_page_only" if first_page_full else None)
        counts["fetched"] += 1
    return counts


def _deterministic_seed(runs: list[dict[str, Any]]) -> str:
    """Build a deterministic seed from the collection window for reproducible sampling."""
    timestamps = sorted(run.get("created_at") or "" for run in runs if run.get("created_at"))
    seed_input = f"{timestamps[0]}:{timestamps[-1]}:{len(runs)}" if timestamps else f"empty:{len(runs)}"
    return hashlib.sha256(seed_input.encode("utf-8")).hexdigest()


def select_notable_runs_for_logs(
    runs: list[dict[str, Any]],
    max_log_runs: int,
    success_sample_rate: float = DEFAULT_SUCCESS_SAMPLE_RATE,
) -> list[dict[str, Any]]:
    if max_log_runs <= 0:
        return []

    eligible = _eligible_runs_for_log_selection(runs)
    if not eligible:
        return []

    # workflow-optimization-2026-12-22 R1: 8 of 18 job-less 0-second tier1_*
    # failures took log-download slots and all returned HTTP 404, while runs
    # that actually executed came back not_selected. Stable secondary sort:
    # failures that ran come first, recency order is kept within each class,
    # and job-less runs stay selectable for any slots left over.
    failed_runs = sorted(
        _sort_runs_by_created_desc(
            [
                run
                for run in eligible
                if (run.get("conclusion") or "").lower() in DIAGNOSTIC_FAILURE_CONCLUSIONS
            ]
        ),
        key=_failure_log_rank,
    )
    # workflow-optimization-2026-12-26 R3: one burst of identical failures took
    # every log slot (12 implement failures, one signature) while tg_group_pool,
    # security_audit, clarify and plan failures stayed not_selected. Within each
    # _failure_log_rank class, take the first run of each distinct
    # (repository, workflow_family, step) signature in the existing order, then
    # the repeats in their existing order. Job-less runs still sort last.
    seen_failure_signatures: set[tuple[int, tuple[str, str, str]]] = set()
    # Flags are kept by list position, not _run_identity: several attempts of
    # one run share (repository, run_id) and would overwrite each other.
    failure_repeat_flags: list[int] = []
    for run in failed_runs:
        signature_key = (_failure_log_rank(run), _log_selection_failure_signature(run))
        failure_repeat_flags.append(int(signature_key in seen_failure_signatures))
        seen_failure_signatures.add(signature_key)
    failed_runs = [
        failed_runs[failure_position]
        for failure_position in sorted(
            range(len(failed_runs)),
            key=lambda failure_position: (
                _failure_log_rank(failed_runs[failure_position]),
                failure_repeat_flags[failure_position],
            ),
        )
    ]
    retried_runs = _sort_runs_by_created_desc([run for run in eligible if _to_int(run.get("retries"), 0) > 0])

    runs_by_repository: dict[str, list[dict[str, Any]]] = {}
    for run in eligible:
        repository = str(run.get("repository"))
        runs_by_repository.setdefault(repository, []).append(run)

    slow_runs: list[dict[str, Any]] = []
    for repository in sorted(runs_by_repository):
        repo_runs = runs_by_repository[repository]
        repo_runs.sort(
            key=lambda item: (
                _to_int(item.get("duration_seconds"), 0),
                _run_created_at(item),
                _to_int(item.get("run_id"), _to_int(item.get("id"), 0)),
            ),
            reverse=True,
        )
        slow_runs.extend(repo_runs[:SLOW_RUNS_PER_REPO])
    slow_runs.sort(
        key=lambda item: (
            _to_int(item.get("duration_seconds"), 0),
            _run_created_at(item),
            str(item.get("repository") or ""),
            _to_int(item.get("run_id"), _to_int(item.get("id"), 0)),
        ),
        reverse=True,
    )

    notable_ordered: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for bucket in (failed_runs, retried_runs, slow_runs):
        for run in bucket:
            identity = _run_identity(run)
            if identity in seen:
                continue
            seen.add(identity)
            notable_ordered.append(run)

    # Eligible successful runs outside every notable bucket, in eligible order.
    success_runs = [
        run for run in eligible
        if (run.get("conclusion") or "").lower() == "success" and _run_identity(run) not in seen
    ]

    # Success reserve (analysis/workflow-optimization-2026-10-08.md, Executive
    # Summary #4 / Top action #2): with notable runs filling the cap first, the
    # report showed 124/1,000 runs with parsed telemetry, a 7% configured
    # success sample and 0 sampled successes, so no success baseline existed.
    # Hold back a bounded number of slots for sampled successes. With a single
    # slot (max_log_runs == 1) a failure keeps it, as before.
    success_reserve = 0
    if success_sample_rate > 0 and success_runs and max_log_runs >= 2:
        success_reserve = min(
            math.ceil(len(success_runs) * success_sample_rate),
            max(1, math.floor(max_log_runs * SUCCESS_SAMPLE_MAX_RESERVE_FRACTION)),
        )
    ordered = notable_ordered[: max_log_runs - success_reserve]
    notable_head_count = len(ordered)

    # Random sampling of successful runs for baseline visibility
    sampled_selected: list[dict[str, Any]] = []
    if success_sample_rate > 0 and success_runs and len(ordered) < max_log_runs:
        sample_count = max(1, math.ceil(len(success_runs) * success_sample_rate))
        remaining_slots = max_log_runs - len(ordered)
        sample_count = min(sample_count, remaining_slots)
        seed = _deterministic_seed(eligible)
        rng = random.Random(seed)
        sampled = rng.sample(success_runs, min(sample_count, len(success_runs)))
        sampled = _sort_runs_by_created_desc(sampled)
        for run in sampled:
            identity = _run_identity(run)
            if identity in seen:
                continue
            seen.add(identity)
            run["_success_sampled"] = True
            sampled_selected.append(run)
            if len(ordered) + len(sampled_selected) >= max_log_runs:
                break

    # Give reserve slots the sample did not use back to the remaining notable
    # runs, in bucket order (failed, retried, slow).
    free_slots = max(0, max_log_runs - notable_head_count - len(sampled_selected))
    ordered.extend(notable_ordered[notable_head_count : notable_head_count + free_slots])
    ordered.extend(sampled_selected)
    return ordered


def select_runs_for_log_export_categories(
    runs: list[dict[str, Any]],
    max_log_runs: int,
) -> dict[str, list[dict[str, Any]]]:
    categories: dict[str, list[dict[str, Any]]] = {key: [] for key in LOG_EXPORT_CATEGORIES}
    if max_log_runs <= 0:
        return categories

    eligible = _eligible_runs_for_log_selection(runs)
    if not eligible:
        return categories

    # workflow-optimization-2026-12-22 R1: job-less 0-second failures sort
    # after failures that ran (stable, recency kept within each class); they
    # still fill the category when no failure that ran is waiting.
    error_runs = sorted(
        _sort_runs_by_created_desc(
            [
                run
                for run in eligible
                if (run.get("conclusion") or "").lower() in DIAGNOSTIC_FAILURE_CONCLUSIONS
            ]
        ),
        key=_failure_log_rank,
    )

    runs_by_repository: dict[str, list[dict[str, Any]]] = {}
    for run in eligible:
        repository = str(run.get("repository"))
        runs_by_repository.setdefault(repository, []).append(run)

    slow_runs: list[dict[str, Any]] = []
    for repository in sorted(runs_by_repository):
        repo_runs = runs_by_repository[repository]
        repo_runs.sort(
            key=lambda item: (
                _to_int(item.get("duration_seconds"), 0),
                _run_created_at(item),
                _to_int(item.get("run_id"), _to_int(item.get("id"), 0)),
            ),
            reverse=True,
        )
        slow_runs.extend(repo_runs[:SLOW_RUNS_PER_REPO])
    slow_runs.sort(
        key=lambda item: (
            _to_int(item.get("duration_seconds"), 0),
            _run_created_at(item),
            str(item.get("repository") or ""),
            _to_int(item.get("run_id"), _to_int(item.get("id"), 0)),
        ),
        reverse=True,
    )

    # workflow-optimization-2026-12-22 R1: export_categorized_logs downloads the
    # union of every category, so the recent category would otherwise still send
    # the newest job-less 0-second runs (no log archive, HTTP 404) to the fetch.
    # Same stable secondary key as the error category: recency is kept within
    # each class and job-less runs still fill any slots left over.
    recent_runs = sorted(_sort_runs_by_created_desc(eligible), key=_failure_log_rank)

    categories["errors"] = error_runs[:max_log_runs]
    categories["slow"] = slow_runs[:max_log_runs]
    categories["recent"] = recent_runs[:max_log_runs]
    return categories


def extract_full_logs(log_archive: bytes) -> list[dict[str, str]]:
    full_logs: list[dict[str, str]] = []
    with zipfile.ZipFile(io.BytesIO(log_archive)) as archive:
        names = sorted(name for name in archive.namelist() if not name.endswith("/"))
        for name in names:
            with archive.open(name, "r") as log_file:
                raw = log_file.read()
            text = raw.decode("utf-8", errors="replace")
            if not text:
                continue
            full_logs.append(
                {
                    "step_name": _extract_step_name(name),
                    "content": text,
                }
            )
    return full_logs


def _classify_log_download_exception(exc: Exception) -> str:
    error_text = _normalize_error_text(exc)
    if error_text.startswith(f"{MISSING_LOG_ARCHIVE_MARKER} "):
        return "missing_archive"
    if _is_retryable_log_archive_exception(exc):
        return "transient_failure"
    # The primary limit is no longer retried, but it resets hourly, so the
    # reported status stays "transient_failure" as before (Refs #12791).
    if _is_primary_rate_limit_text(error_text):
        return "transient_failure"
    return "failure"


def _apply_log_download_exception(run: dict[str, Any], exc: Exception) -> None:
    run["log_download_status"] = _classify_log_download_exception(exc)
    _set_diagnostic_failure_reason(run, "logs", _normalize_error_text(exc))


def _extract_full_logs_with_diagnostics(
    run: dict[str, Any],
    log_archive: bytes,
) -> list[dict[str, str]]:
    if not log_archive:
        run["log_download_status"] = "empty_archive"
        _set_diagnostic_failure_reason(run, "logs", "empty_log_archive_payload")
        return []

    try:
        full_logs = extract_full_logs(log_archive)
    except Exception as exc:  # noqa: BLE001
        _apply_log_download_exception(run, exc)
        raise

    if not full_logs:
        run["log_download_status"] = "empty_archive"
        _set_diagnostic_failure_reason(run, "logs", "empty_log_archive")
        return []

    run["log_download_status"] = "success"
    _set_diagnostic_failure_reason(run, "logs", None)
    return full_logs


def build_log_excerpts_from_full_logs(
    full_logs: list[dict[str, str]],
    max_chars: int = LOG_EXCERPT_MAX_CHARS,
) -> list[dict[str, str]]:
    excerpts: list[dict[str, str]] = []
    for step in full_logs:
        text = str(step.get("content") or "")
        if not text:
            continue
        excerpts.append(
            {
                "step_name": str(step.get("step_name") or "unknown_step"),
                "excerpt": text[:max_chars],
            }
        )
    return excerpts


def _full_logs_to_text(full_logs: list[dict[str, str]]) -> str:
    parts: list[str] = []
    for step in full_logs:
        content = str(step.get("content") or "")
        if not content:
            continue
        parts.append(content)
    return "\n".join(parts)


def _foreign_mcp_telemetry_line(line: str, run_key: str | None) -> bool:
    if not run_key or not re.search(r"(?:^|\s)(?:SEMBLE|SERENA)_(?:QUERY|FALLBACK|BOOTSTRAP|PROBE)(?:\s|$)", line):
        return False
    run_match = re.search(r"(?:^|\s)run=([^\s]+)", line)
    return run_match is not None and run_match.group(1) != run_key


def _strip_structured_cost_telemetry_key_timestamp(line_text: str) -> str:
    return _STRUCTURED_COST_TELEMETRY_KEY_TIMESTAMP_RE.sub("", line_text, count=1)


def _structured_cost_telemetry_line_key(line: str, run_key: str | None = None) -> str | None:
    if not isinstance(line, str):
        return None
    line_text = line.rstrip()
    if not line_text:
        return None
    if _foreign_mcp_telemetry_line(line_text, run_key):
        return None
    if (
        validated_mcp_telemetry_event(line_text) is not None
        or any(pattern.search(line_text) for pattern in STRUCTURED_COST_TELEMETRY_PATTERNS)
    ):
        # Classify on the original text; normalize only the returned key.
        return _strip_structured_cost_telemetry_key_timestamp(line_text)
    return None


def _normalized_full_log_step(step: Any) -> dict[str, str] | None:
    if not isinstance(step, dict):
        return None
    step_name = step.get("step_name")
    content = step.get("content")
    return {
        "step_name": step_name if isinstance(step_name, str) else "",
        "content": content if isinstance(content, str) else "",
    }


def _step_name_path_parts(step_name: str) -> tuple[str, ...]:
    normalized = step_name.strip("/")
    if not normalized:
        return ()
    return tuple(part for part in normalized.split("/") if part)


def _step_name_has_descendant_match(step_name: str, candidate_step_names: set[str]) -> bool:
    current_parts = _step_name_path_parts(step_name)
    if not current_parts:
        return False

    for candidate_step_name in candidate_step_names:
        if candidate_step_name == step_name:
            continue
        candidate_parts = _step_name_path_parts(candidate_step_name)
        if len(candidate_parts) <= len(current_parts):
            continue
        if candidate_parts[: len(current_parts)] == current_parts:
            return True
    return False


def _dedupe_structured_cost_telemetry_full_logs(full_logs: list[dict[str, str]], run_key: str | None = None) -> list[dict[str, str]]:
    if not isinstance(full_logs, list):
        return []

    structured_line_step_names: dict[str, set[str]] = {}
    normalized_full_logs: list[dict[str, str]] = []
    for raw_step in full_logs:
        step = _normalized_full_log_step(raw_step)
        if step is None:
            continue
        normalized_full_logs.append(step)
        step_name = step["step_name"]
        content = step["content"]
        if not content:
            continue
        for line in content.splitlines(keepends=True):
            line_key = _structured_cost_telemetry_line_key(line, run_key)
            if line_key is None:
                continue
            structured_line_step_names.setdefault(line_key, set()).add(step_name)

    deduped_full_logs: list[dict[str, str]] = []
    for step in normalized_full_logs:
        step_name = step["step_name"]
        content = step["content"]
        if not content:
            deduped_full_logs.append(dict(step))
            continue

        filtered_lines: list[str] = []
        for line in content.splitlines(keepends=True):
            if _foreign_mcp_telemetry_line(line, run_key):
                continue
            line_key = _structured_cost_telemetry_line_key(line, run_key)
            if line_key is not None and _step_name_has_descendant_match(
                step_name,
                structured_line_step_names.get(line_key, set()),
            ):
                continue
            filtered_lines.append(line)

        step_copy = dict(step)
        step_copy["content"] = "".join(filtered_lines)
        deduped_full_logs.append(step_copy)

    return deduped_full_logs


def _cost_telemetry_text_from_full_logs(full_logs: list[dict[str, str]], run_key: str | None = None) -> str:
    return _full_logs_to_text(_dedupe_structured_cost_telemetry_full_logs(full_logs, run_key))


def _run_wall_clock_ms(run: dict[str, Any]) -> int | None:
    duration_seconds = _to_int(run.get("duration_seconds"), 0)
    if duration_seconds <= 0:
        return None
    return duration_seconds * 1000


def _apply_cost_telemetry_from_full_logs(run: dict[str, Any], full_logs: list[dict[str, str]]) -> None:
    run_id = run.get("run_id")
    run_attempt = run.get("run_attempt")
    run_key = f"{run_id}-{run_attempt}" if type(run_id) is int and run_id > 0 and type(run_attempt) is int and run_attempt > 0 else None
    telemetry = build_run_cost_telemetry(
        _cost_telemetry_text_from_full_logs(full_logs, run_key),
        fallback_wall_clock_ms=_run_wall_clock_ms(run),
        run_key=run_key,
    )
    if run_key:
        telemetry["semble_echo_lines_dropped"] += sum(
            _foreign_mcp_telemetry_line(line, run_key)
            for step in full_logs for line in str(step.get("content") or "").splitlines()
        )
    run["cost_telemetry"] = telemetry


def _root_failure_class_from_value(value: Any) -> str | None:
    """Return value only when it is a valid root failure class, else None."""
    if isinstance(value, str) and ROOT_FAILURE_CLASS_RE.fullmatch(value):
        return value
    return None


def _root_failure_class_from_full_logs(full_logs: Any) -> str | None:
    """Parse finalize_reason from the last REVIEW_AUTOFIX_RUN_SUMMARY_V1 line.

    Fails open: any missing, malformed or out-of-shape summary yields None.
    """
    try:
        if not isinstance(full_logs, list):
            return None
        last_payload: str | None = None
        for step in full_logs:
            if not isinstance(step, dict):
                continue
            content = step.get("content")
            if not isinstance(content, str) or REVIEW_AUTOFIX_RUN_SUMMARY_PREFIX not in content:
                continue
            for line in content.splitlines():
                match = REVIEW_AUTOFIX_RUN_SUMMARY_LINE.fullmatch(line.rstrip())
                if match is not None:
                    last_payload = match.group(1)
        if last_payload is None:
            return None
        parsed = json.loads(last_payload)
        if not isinstance(parsed, dict):
            return None
        return _root_failure_class_from_value(parsed.get("finalize_reason"))
    except Exception:  # noqa: BLE001
        return None


def _root_failure_class_from_implement_run_result(full_logs: Any) -> str | None:
    """Parse reason= from the last IMPLEMENT_RUN_RESULT line when outcome=failure.

    Fallback only: the REVIEW_AUTOFIX_RUN_SUMMARY_V1 parser takes precedence at
    the apply site. The last matching line across all steps decides, so a final
    success line yields None. Fails open: any missing, malformed or out-of-shape
    line (duplicate key, invalid reason token) yields None.
    """
    try:
        if not isinstance(full_logs, list):
            return None
        last_body: str | None = None
        for step in full_logs:
            if not isinstance(step, dict):
                continue
            content = step.get("content")
            if not isinstance(content, str) or IMPLEMENT_RUN_RESULT_PREFIX not in content:
                continue
            for line in content.splitlines():
                match = IMPLEMENT_RUN_RESULT_LINE.fullmatch(line.rstrip())
                if match is not None:
                    last_body = match.group(1)
        if last_body is None:
            return None
        fields: dict[str, str] = {}
        for token in last_body.split(" "):
            key, separator, value = token.partition("=")
            if not separator or not key or key in fields:
                return None
            fields[key] = value
        if fields.get("outcome") != "failure":
            return None
        return _root_failure_class_from_value(fields.get("reason"))
    except Exception:  # noqa: BLE001
        return None


def _root_failure_class_from_implement_preflight_guard(full_logs: Any) -> str | None:
    """Map the last IMPLEMENT_PREFLIGHT_GUARD line to implement_preflight_<reason>.

    Fallback only: the REVIEW_AUTOFIX_RUN_SUMMARY_V1 and IMPLEMENT_RUN_RESULT
    parsers take precedence at the apply site (the preflight guard step runs
    after the implementation step, whose successful result yields None). The
    last matching line across all steps decides. Fails open: a duplicate key,
    a missing or extra key, an outcome other than rejected, or a reason outside
    IMPLEMENT_PREFLIGHT_GUARD_REASONS yields None.
    """
    try:
        if not isinstance(full_logs, list):
            return None
        last_body: str | None = None
        for step in full_logs:
            if not isinstance(step, dict):
                continue
            content = step.get("content")
            if not isinstance(content, str) or IMPLEMENT_PREFLIGHT_GUARD_PREFIX not in content:
                continue
            for line in content.splitlines():
                match = IMPLEMENT_PREFLIGHT_GUARD_LINE.fullmatch(line.rstrip())
                if match is not None:
                    last_body = match.group(1)
        if last_body is None:
            return None
        fields: dict[str, str] = {}
        for token in last_body.split(" "):
            key, separator, value = token.partition("=")
            if not separator or not key or key in fields:
                return None
            fields[key] = value
        if set(fields) != {"outcome", "reason"}:
            return None
        if fields["outcome"] != "rejected":
            return None
        reason = fields["reason"]
        if reason not in IMPLEMENT_PREFLIGHT_GUARD_REASONS:
            return None
        return _root_failure_class_from_value(IMPLEMENT_PREFLIGHT_ROOT_FAILURE_PREFIX + reason)
    except Exception:  # noqa: BLE001
        return None


def _root_failure_class_from_updater_pr_verify(full_logs: Any) -> str | None:
    """Map the last UPDATER_PR_VERIFY line to updater_verify_<reason> when rejected.

    Fallback only: the REVIEW_AUTOFIX_RUN_SUMMARY_V1 and IMPLEMENT_RUN_RESULT
    parsers take precedence at the apply site. The last UPDATER_PR_VERIFY line of
    any outcome across all steps decides whether the run is rejected, so a final
    passed or merge_blocked line yields None. When the decisive line carries the
    generic reason=verify_failed, the last specific rejected reason seen since
    the last non-rejected line is used instead, so the result does not depend on
    the archive step order. The reason is limited to [a-z0-9_]{1,48}, so the
    class is at most 63 characters. Fails open: any missing or malformed input
    yields None.
    """
    try:
        if not isinstance(full_logs, list):
            return None
        last_body: str | None = None
        last_specific_reason: str | None = None
        for step in full_logs:
            if not isinstance(step, dict):
                continue
            content = step.get("content")
            if not isinstance(content, str) or UPDATER_PR_VERIFY_PREFIX not in content:
                continue
            for line in content.splitlines():
                match = UPDATER_PR_VERIFY_LINE.fullmatch(line.rstrip())
                if match is None:
                    continue
                last_body = match.group(1)
                if not last_body.startswith("outcome=rejected "):
                    last_specific_reason = None
                    continue
                specific = UPDATER_PR_VERIFY_REJECTED_BODY.fullmatch(last_body)
                if specific is not None and specific.group(1) != UPDATER_PR_VERIFY_GENERIC_REASON:
                    last_specific_reason = specific.group(1)
        if last_body is None:
            return None
        rejected = UPDATER_PR_VERIFY_REJECTED_BODY.fullmatch(last_body)
        if rejected is None:
            return None
        reason = rejected.group(1)
        if reason == UPDATER_PR_VERIFY_GENERIC_REASON and last_specific_reason is not None:
            reason = last_specific_reason
        return _root_failure_class_from_value(UPDATER_VERIFY_ROOT_FAILURE_PREFIX + reason)
    except Exception:  # noqa: BLE001
        return None


def _last_anchored_match_group(full_logs: list[Any], prefix: str, pattern: "re.Pattern[str]") -> str | None:
    """Return group(1) of the last line across all steps that fullmatches pattern."""
    last_value: str | None = None
    for step in full_logs:
        if not isinstance(step, dict):
            continue
        content = step.get("content")
        if not isinstance(content, str) or prefix not in content:
            continue
        for line in content.splitlines():
            match = pattern.fullmatch(line.rstrip())
            if match is not None:
                last_value = match.group(1)
    return last_value


def _root_failure_class_from_promote_cycle_failed(full_logs: Any) -> str | None:
    """Parse reason= from the last PROMOTE_CYCLE_FAILED line.

    Fallback only: the review summary and implement run result parsers take
    precedence at the apply site. Only the first token after reason= is read,
    because the detail fields (failed_job=, failed_step=) may contain spaces.
    Like the sibling parsers, the last line that fullmatches the anchored regex
    decides; marker lines that do not match (echoes, set -x traces, malformed
    lines) are skipped. Fails open: no matching line, or an invalid reason
    token on the deciding line, yields None.
    """
    try:
        if not isinstance(full_logs, list):
            return None
        reason = _last_anchored_match_group(full_logs, PROMOTE_CYCLE_FAILED_PREFIX, PROMOTE_CYCLE_FAILED_LINE)
        if reason is None:
            return None
        return _root_failure_class_from_value(reason)
    except Exception:  # noqa: BLE001
        return None


def _root_failure_class_from_env_gap_check(full_logs: Any) -> str | None:
    """Map the last ENV_GAP_CHECK outcome= line to env_gap_<outcome>.

    Fallback only, after the promote-cycle parser. Only gaps and error yield a
    class. Conservative assumption: a clean, partial (both exit 0) or unknown
    outcome means the scan itself succeeded and the run failed elsewhere, so
    labelling it would mislead; it yields None. The last line that fullmatches the anchored
    regex decides; non-matching marker lines are skipped. Fails open: no
    matching line yields None.
    """
    try:
        if not isinstance(full_logs, list):
            return None
        outcome = _last_anchored_match_group(full_logs, ENV_GAP_CHECK_OUTCOME_PREFIX, ENV_GAP_CHECK_OUTCOME_LINE)
        if outcome not in ENV_GAP_ROOT_FAILURE_OUTCOMES:
            return None
        return _root_failure_class_from_value(f"env_gap_{outcome}")
    except Exception:  # noqa: BLE001
        return None


def _symptom_step_from_row(row: dict[str, Any]) -> Any:
    failure_point = row.get("failure_point")
    if isinstance(failure_point, dict):
        return _symptom_step_from_failure_point(failure_point)
    return None


def _apply_root_failure_class_from_full_logs(run: dict[str, Any], full_logs: list[dict[str, str]]) -> None:
    root_failure_class = None
    if (
        run.get("origin_trust", "trusted") == "trusted"
        and run.get("log_download_status") != "excluded_untrusted_origin"
        and (run.get("conclusion") or "").lower() in ROOT_FAILURE_CLASS_CONCLUSIONS
    ):
        root_failure_class = _root_failure_class_from_full_logs(full_logs)
        if root_failure_class is None:
            root_failure_class = _root_failure_class_from_implement_run_result(full_logs)
        if root_failure_class is None:
            root_failure_class = _root_failure_class_from_implement_preflight_guard(full_logs)
        if root_failure_class is None:
            root_failure_class = _root_failure_class_from_updater_pr_verify(full_logs)
        if root_failure_class is None:
            root_failure_class = _root_failure_class_from_promote_cycle_failed(full_logs)
        if root_failure_class is None:
            root_failure_class = _root_failure_class_from_env_gap_check(full_logs)
        # A failed runner "Set up job" step emits no log marker (CI run 52471256480,
        # tests-system-python (4)); see analysis/workflow-optimization-2026-12-29.md
        # Reliability item 4. Failure only: a cancelled run's failure_point names the
        # cancelled step, which is not a runner setup failure.
        failure_point = run.get("failure_point")
        if (
            root_failure_class is None
            and (run.get("conclusion") or "").lower() == "failure"
            and isinstance(failure_point, dict)
            and failure_point.get("step_name") == RUNNER_SETUP_STEP_NAME
        ):
            root_failure_class = _root_failure_class_from_value(RUNNER_SETUP_FAILED_ROOT_FAILURE_CLASS)
        # Refs #12628: a failed "Detect merge conflicts" step was labelled with
        # the summary's default clean_review_no_commit. Replace only that weak
        # class (or None); any other class is stronger and wins.
        if (
            (root_failure_class is None or root_failure_class in MERGE_DETECT_WEAK_ROOT_FAILURE_CLASSES)
            and (run.get("conclusion") or "").lower() == "failure"
            and isinstance(failure_point, dict)
            and failure_point.get("step_name") == MERGE_DETECT_STEP_NAME
        ):
            root_failure_class = _root_failure_class_from_value(MERGE_DETECT_ERROR_ROOT_FAILURE_CLASS)
    run["root_failure_class"] = root_failure_class
    run["symptom_step"] = (
        _symptom_step_from_row(run) if run.get("origin_trust", "trusted") == "trusted" else None
    )


def _normalize_log_step_label(value: Any) -> str:
    """Lowercase and collapse every non-alphanumeric run to one space."""
    if not isinstance(value, str):
        return ""
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def _ci_failing_test_scan_text(full_logs: Any, failure_point: dict[str, Any]) -> str | None:
    """Return the failed step's log, else the failed job's log, else None.

    Archive labels come from _extract_step_name ("<job>/<step>" for step
    logs, "<job>" for job logs), so both sides are normalized before the
    comparison. Never falls back to scanning every log.
    """
    if not isinstance(full_logs, list):
        return None
    step_label = _normalize_log_step_label(failure_point.get("step_name"))
    job_label = _normalize_log_step_label(failure_point.get("job_name"))
    step_matches: list[tuple[str, str]] = []
    job_text: str | None = None
    for entry in full_logs:
        if not isinstance(entry, dict):
            continue
        name = entry.get("step_name")
        content = entry.get("content")
        if not isinstance(name, str) or not isinstance(content, str):
            continue
        if "/" in name:
            first, _sep, last = name.partition("/")
            last = last.rsplit("/", 1)[-1]
            if step_label and _normalize_log_step_label(last) == step_label:
                step_matches.append((_normalize_log_step_label(first), content))
        elif job_text is None and job_label and _normalize_log_step_label(name) == job_label:
            job_text = content
    if step_matches:
        for first_label, content in step_matches:
            if job_label and first_label == job_label:
                return content
    # The failed job's own log beats another job's same-named step log
    # (matrix legs share step names).
    if job_text is not None:
        return job_text
    if step_matches:
        return step_matches[0][1]
    return None


def _cached_ci_failing_test(failure_point: Any) -> str | None:
    """Return a cached failure_point["failing_test"] only when it is still valid."""
    if not isinstance(failure_point, dict):
        return None
    value = failure_point.get("failing_test")
    if isinstance(value, str) and CI_FAILING_TEST_PATH_RE.fullmatch(value):
        return value
    return None


def _cached_ci_failing_test_case(failure_point: Any) -> str | None:
    """Return a cached failure_point["failing_test_case"] only when it is still valid."""
    if not isinstance(failure_point, dict):
        return None
    value = failure_point.get("failing_test_case")
    if isinstance(value, str) and CI_FAILING_TEST_CASE_RE.fullmatch(value):
        return value
    return None


def _ci_failing_test_from_full_logs(full_logs: Any, failure_point: Any) -> str | None:
    """First pytest FAILED test file, else the last traceback tests/ frame.

    workflow-optimization-2026-12-22 R4. Only the first FAILED candidate is
    considered. Fails open: any error or no valid match yields None.
    """
    try:
        if not isinstance(failure_point, dict):
            return None
        text = _ci_failing_test_scan_text(full_logs, failure_point)
        if not text:
            return None
        failed_match = CI_PYTEST_FAILED_LINE_RE.search(text)
        if failed_match is not None and CI_FAILING_TEST_PATH_RE.fullmatch(failed_match.group(1)):
            return failed_match.group(1)
        last_frame: str | None = None
        for frame_match in CI_TRACEBACK_TEST_FRAME_RE.finditer(text):
            last_frame = frame_match.group(1)
        if last_frame is not None and CI_FAILING_TEST_PATH_RE.fullmatch(last_frame):
            return last_frame
        return None
    except Exception:  # noqa: BLE001
        return None


def _ci_failing_test_case_from_full_logs(full_logs: Any, failure_point: Any) -> str | None:
    """First test-case name from an orchestrate-poll shard summary line.

    workflow-optimization-2026-12-24 R4 (Refs #11982). Scans the same text as
    _ci_failing_test_from_full_logs. Fails open: any error or no valid match
    yields None.
    """
    try:
        if not isinstance(failure_point, dict):
            return None
        text = _ci_failing_test_scan_text(full_logs, failure_point)
        if not text:
            return None
        case_match = CI_POLL_SHARD_FAILED_LINE_RE.search(text)
        if case_match is not None and CI_FAILING_TEST_CASE_RE.fullmatch(case_match.group(1)):
            return case_match.group(1)
        return None
    except Exception:  # noqa: BLE001
        return None


def _apply_ci_failing_test_from_full_logs(run: dict[str, Any], full_logs: list[dict[str, str]]) -> None:
    """Set failure_point["failing_test"] on a trusted, failed CI run.

    workflow-optimization-2026-12-22 R4. Changes the existing failure_point
    dict in place so shallow copies of the row stay consistent. Rows that
    fail the gate are left untouched; a gated-in row without a valid match
    loses any stale value. Fails open on any error.

    workflow-optimization-2026-12-24 R4 (Refs #11982): the same gate also
    sets failure_point["failing_test_case"] from an orchestrate-poll shard
    summary line, or removes a stale value when nothing matches.
    """
    try:
        failure_point = run.get("failure_point")
        if (
            run.get("workflow_family") != "ci"
            or str(run.get("conclusion") or "").lower() != "failure"
            or run.get("origin_trust", "trusted") != "trusted"
            or run.get("log_download_status") == "excluded_untrusted_origin"
            or not isinstance(failure_point, dict)
        ):
            return
        failing_test = _ci_failing_test_from_full_logs(full_logs, failure_point)
        if failing_test is None:
            failure_point.pop("failing_test", None)
        else:
            failure_point["failing_test"] = failing_test
        failing_test_case = _ci_failing_test_case_from_full_logs(full_logs, failure_point)
        if failing_test_case is None:
            failure_point.pop("failing_test_case", None)
        else:
            failure_point["failing_test_case"] = failing_test_case
    except Exception:  # noqa: BLE001
        failure_point = run.get("failure_point") if isinstance(run, dict) else None
        if isinstance(failure_point, dict):
            failure_point.pop("failing_test", None)
            failure_point.pop("failing_test_case", None)


def _reviewer_findings_from_full_logs(full_logs: Any) -> list[dict[str, Any]]:
    """Parse REVIEWER_FINDINGS lines (Refs #10058).

    Keeps the first copy per (pr, round, reviewer), so the job-level and
    step-level copies of one line count once, and caps the result at
    REVIEWER_FINDINGS_MAX_PER_RUN entries. Fails open: any error yields [].
    """
    try:
        if not isinstance(full_logs, list):
            return []
        entries: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str]] = set()
        for step in full_logs:
            if not isinstance(step, dict):
                continue
            content = step.get("content")
            if not isinstance(content, str) or REVIEWER_FINDINGS_PREFIX not in content:
                continue
            for line in content.splitlines():
                match = REVIEWER_FINDINGS_LINE.fullmatch(line.rstrip())
                if match is None:
                    continue
                pr_text, round_text, reviewer = match.group(1), match.group(2), match.group(3)
                key = (pr_text, round_text, reviewer)
                if key in seen:
                    continue
                seen.add(key)
                entry: dict[str, Any] = {
                    "pr": int(pr_text) if pr_text != "unknown" else None,
                    "round": round_text,
                    "reviewer": reviewer,
                }
                if match.group(9) is not None:
                    entry["outcome"] = "unavailable"
                    entry["reason"] = match.group(9)
                    if match.group(10) is not None:
                        entry["issues"] = int(match.group(10))
                        entry["empty"] = int(match.group(11))
                        entry["unmatched"] = int(match.group(12))
                else:
                    entry["outcome"] = "counted"
                    for offset, count_key in enumerate(REVIEWER_FINDINGS_COUNT_KEYS):
                        entry[count_key] = int(match.group(4 + offset))
                entries.append(entry)
                if len(entries) >= REVIEWER_FINDINGS_MAX_PER_RUN:
                    return entries
        return entries
    except Exception:  # noqa: BLE001
        return []


def _apply_reviewer_findings_from_full_logs(run: dict[str, Any], full_logs: list[dict[str, str]]) -> None:
    """Set run["reviewer_findings"] for a trusted-origin run with lines; otherwise drop the key."""
    entries: list[dict[str, Any]] = []
    if (
        run.get("origin_trust", "trusted") == "trusted"
        and run.get("log_download_status") != "excluded_untrusted_origin"
    ):
        entries = _reviewer_findings_from_full_logs(full_logs)
    if entries:
        run["reviewer_findings"] = entries
    else:
        run.pop("reviewer_findings", None)


def _resolver_terminal_from_full_logs(full_logs: Any) -> list[dict[str, Any]]:
    """Parse RESOLVER_TERMINAL lines (Refs #10290).

    Keeps the first copy per tuple of all captured fields, so the job-level
    and step-level copies of one line (which differ only in the timestamp)
    count once, and caps the result at RESOLVER_TERMINAL_MAX_PER_RUN entries.
    Stores only integers and lowercase enum tokens; run_id, run_attempt and
    attempt_ms are matched but not stored. Fails open: a parse error drops
    only that line, and any other error yields [].
    """
    try:
        if not isinstance(full_logs, list):
            return []
        entries: list[dict[str, Any]] = []
        seen: set[tuple[str, ...]] = set()
        for step in full_logs:
            if not isinstance(step, dict):
                continue
            content = step.get("content")
            if not isinstance(content, str) or RESOLVER_TERMINAL_PREFIX not in content:
                continue
            for line in content.splitlines():
                match = RESOLVER_TERMINAL_LINE.fullmatch(line.rstrip())
                if match is None:
                    continue
                key = tuple(group or "" for group in match.groups())
                if key in seen:
                    continue
                try:
                    pr_text = match.group(3)
                    markers_text = match.group(9)
                    entry: dict[str, Any] = {
                        "pr": int(pr_text) if pr_text != "none" else None,
                        "attempts": int(match.group(4)),
                        "exit_class": match.group(6),
                        "rc": int(match.group(7)),
                        "fp_violations": int(match.group(8)),
                        "markers": int(markers_text) if markers_text != "unknown" else None,
                    }
                    if entry["exit_class"] not in RESOLVER_TERMINAL_EXIT_CLASSES:
                        continue
                    for tail_key, tail_value in RESOLVER_TERMINAL_TAIL_PAIR.findall(match.group(10) or ""):
                        if (
                            tail_key in RESOLVER_TERMINAL_TAIL_KEYS
                            and tail_key not in entry
                            and _resolver_terminal_tail_value_ok(tail_key, tail_value)
                        ):
                            entry[tail_key] = tail_value
                except Exception:  # noqa: BLE001
                    continue
                seen.add(key)
                entries.append(entry)
                if len(entries) >= RESOLVER_TERMINAL_MAX_PER_RUN:
                    return entries
        return entries
    except Exception:  # noqa: BLE001
        return []


def _prepush_unverified_reasons_from_full_logs(full_logs: Any) -> list[str]:
    """Return the sanitized unverified_reasons of the run's LAST valid
    PREPUSH_TEST_GATE phase=resolver_detail line, or []. An early-exit
    `phase=resolver outcome=skipped reason=step_budget|gate_dir` line counts
    as a detail line whose only reason is that token, and the scoped
    re-check's `outcome=warning reason=<scope reason> fallback=unverified`
    line counts as a detail line with `<scope reason>,step_budget`. A line that fails every pattern is ignored (an earlier valid line
    stands).
    Fails open: any error yields []."""
    try:
        if not isinstance(full_logs, list):
            return []
        last_reasons: str | None = None
        for step in full_logs:
            if not isinstance(step, dict):
                continue
            content = step.get("content")
            if not isinstance(content, str) or PREPUSH_RESOLVER_GATE_LINE_MARKER not in content:
                continue
            for line in content.splitlines():
                if PREPUSH_RESOLVER_GATE_LINE_MARKER not in line:
                    continue
                match = PREPUSH_RESOLVER_DETAIL_LINE.fullmatch(line.rstrip())
                if match is None:
                    match = PREPUSH_RESOLVER_UNVERIFIED_SKIP_LINE.fullmatch(line.rstrip())
                if match is None:
                    match = PREPUSH_RESOLVER_SCOPE_FALLBACK_LINE.fullmatch(line.rstrip())
                    if match is not None:
                        # fallback=unverified is printed only when the step budget
                        # cannot fit the re-run, so record that cause after the scope token.
                        last_reasons = match.group(1) + ",step_budget"
                        continue
                if match is not None:
                    last_reasons = match.group(1) or ""
        if last_reasons is None:
            return []
        return _sanitized_prepush_unverified_reasons(last_reasons)
    except Exception:  # noqa: BLE001
        return []


def _resolver_combined_prior_from_full_logs(full_logs: Any) -> tuple[str, int] | None:
    """Return (reason, count) from the run's LAST valid
    RESOLVER_PROVENANCE_COMBINED_PRIOR line, or None (Refs #12502). A line that
    fails RESOLVER_COMBINED_PRIOR_LINE is ignored (an earlier valid line
    stands); with several resolver attempts in one run only the last valid
    line is kept. Fails open: any error yields None."""
    try:
        if not isinstance(full_logs, list):
            return None
        last_prior: tuple[str, int] | None = None
        for step in full_logs:
            if not isinstance(step, dict):
                continue
            content = step.get("content")
            if not isinstance(content, str) or RESOLVER_COMBINED_PRIOR_PREFIX not in content:
                continue
            for line in content.splitlines():
                if RESOLVER_COMBINED_PRIOR_PREFIX not in line:
                    continue
                match = RESOLVER_COMBINED_PRIOR_LINE.fullmatch(line.rstrip())
                if match is None:
                    continue
                prior_count = int(match.group(2))
                if not 0 <= prior_count <= RESOLVER_COMBINED_PRIOR_COUNT_MAX:
                    continue
                last_prior = (match.group(1), prior_count)
        return last_prior
    except Exception:  # noqa: BLE001
        return None


def _apply_resolver_terminal_from_full_logs(run: dict[str, Any], full_logs: list[dict[str, str]]) -> None:
    """Set run["resolver_terminal"] for a trusted-origin run with lines; otherwise drop the key."""
    entries: list[dict[str, Any]] = []
    if (
        run.get("origin_trust", "trusted") == "trusted"
        and run.get("log_download_status") != "excluded_untrusted_origin"
    ):
        entries = _resolver_terminal_from_full_logs(full_logs)
        if entries:
            prepush_reasons = _prepush_unverified_reasons_from_full_logs(full_logs)
            if prepush_reasons:
                entries[-1]["prepush_unverified_reasons"] = prepush_reasons
            combined_prior = _resolver_combined_prior_from_full_logs(full_logs)
            if combined_prior is not None:
                entries[-1]["combined_prior_reason"] = combined_prior[0]
                entries[-1]["combined_prior_count"] = combined_prior[1]
    if entries:
        run["resolver_terminal"] = entries
    else:
        run.pop("resolver_terminal", None)


def _validation_summary_from_full_logs(full_logs: Any) -> dict[str, Any] | None:
    """Parse VALIDATION_FAILURE_SUMMARY lines (Refs #11197).

    Returns the last valid line's allowlisted fields (status, raw_status,
    cycle, self_heal_attempt, fix_issues) as a fresh dict, or None when no
    line is valid. repository=, summary= and failure_summary= are never
    stored. Fails open: a malformed line is skipped, and any other error
    yields None.
    """
    try:
        if not isinstance(full_logs, list):
            return None
        result: dict[str, Any] | None = None
        for step in full_logs:
            if not isinstance(step, dict):
                continue
            content = step.get("content")
            if not isinstance(content, str) or VALIDATION_SUMMARY_PREFIX not in content:
                continue
            for line in content.splitlines():
                match = VALIDATION_SUMMARY_LINE.match(line.rstrip())
                if match is None:
                    continue
                try:
                    candidate = _sanitized_validation_summary(
                        {
                            "status": match.group(1),
                            "raw_status": match.group(2),
                            "cycle": int(match.group(3)),
                            "self_heal_attempt": f"{int(match.group(4))}/{int(match.group(5))}",
                            "fix_issues": int(match.group(6)),
                        }
                    )
                except Exception:  # noqa: BLE001
                    continue
                if candidate is not None:
                    result = candidate
        return result
    except Exception:  # noqa: BLE001
        return None


def _apply_validation_summary_from_full_logs(run: dict[str, Any], full_logs: list[dict[str, str]]) -> None:
    """Set run["validation_summary"] for a trusted-origin run with a valid line; otherwise drop the key."""
    summary: dict[str, Any] | None = None
    if (
        run.get("origin_trust", "trusted") == "trusted"
        and run.get("log_download_status") != "excluded_untrusted_origin"
    ):
        summary = _validation_summary_from_full_logs(full_logs)
    if summary is not None:
        run["validation_summary"] = summary
    else:
        run.pop("validation_summary", None)


def _validation_durations_from_full_logs(full_logs: Any) -> dict[str, Any] | None:
    """Parse VALIDATION_DURATION kind=phase / kind=total lines (Refs #12583).

    Returns {"phase_secs": {name: secs summed across attempts}, "total_secs",
    "deadline_secs", "deadline_used_pct"} with each sub-field present only
    when a valid line supplied it, or None when no line is valid. phase_secs
    keeps the first VALIDATION_DURATIONS_PHASE_MAX_KEYS names seen and each
    sum is capped at VALIDATION_DURATIONS_SECS_MAX; the last valid total line
    wins. The job-level log repeats each step's lines, so a line in step X is
    skipped when the same line (timestamp stripped) also appears in a
    descendant step of X -- the rule _ai_memory_from_full_logs uses. At most
    VALIDATION_DURATIONS_MAX_LINES_PER_RUN matching lines are read in each of
    the two passes (dedup index, then parse). Fails
    open: a malformed line is skipped, and any other error yields None.
    """
    try:
        if not isinstance(full_logs, list):
            return None
        steps: list[dict[str, str]] = []
        line_step_names: dict[str, set[str]] = {}
        scanned = 0
        for raw_step in full_logs:
            if scanned >= VALIDATION_DURATIONS_MAX_LINES_PER_RUN:
                break
            step = _normalized_full_log_step(raw_step)
            if step is None or VALIDATION_DURATIONS_PREFIX not in step["content"]:
                continue
            steps.append(step)
            for line in step["content"].splitlines():
                if VALIDATION_DURATIONS_PREFIX not in line:
                    continue
                if scanned >= VALIDATION_DURATIONS_MAX_LINES_PER_RUN:
                    break
                scanned += 1
                key = _strip_structured_cost_telemetry_key_timestamp(line.rstrip())
                line_step_names.setdefault(key, set()).add(step["step_name"])

        phase_secs: dict[str, int] = {}
        totals: dict[str, int] = {}
        scanned = 0
        for step in steps:
            if scanned >= VALIDATION_DURATIONS_MAX_LINES_PER_RUN:
                break
            step_name = step["step_name"]
            for line in step["content"].splitlines():
                if VALIDATION_DURATIONS_PREFIX not in line:
                    continue
                if scanned >= VALIDATION_DURATIONS_MAX_LINES_PER_RUN:
                    break
                scanned += 1
                try:
                    line_text = line.rstrip()
                    key = _strip_structured_cost_telemetry_key_timestamp(line_text)
                    if _step_name_has_descendant_match(step_name, line_step_names.get(key, set())):
                        continue
                    phase_match = VALIDATION_DURATION_PHASE_LINE.match(line_text)
                    if phase_match is not None:
                        name = phase_match.group(1)
                        secs = int(phase_match.group(2))
                        if name in phase_secs:
                            phase_secs[name] = min(phase_secs[name] + secs, VALIDATION_DURATIONS_SECS_MAX)
                        elif len(phase_secs) < VALIDATION_DURATIONS_PHASE_MAX_KEYS:
                            phase_secs[name] = min(secs, VALIDATION_DURATIONS_SECS_MAX)
                        continue
                    total_match = VALIDATION_DURATION_TOTAL_LINE.match(line_text)
                    if total_match is not None:
                        candidate_total = {
                            "total_secs": int(total_match.group(1)),
                            "deadline_secs": int(total_match.group(2)),
                            "deadline_used_pct": int(total_match.group(3)),
                        }
                        if (
                            candidate_total["total_secs"] <= VALIDATION_DURATIONS_SECS_MAX
                            and candidate_total["deadline_secs"] <= VALIDATION_DURATIONS_SECS_MAX
                            and candidate_total["deadline_used_pct"] <= VALIDATION_DURATIONS_PCT_MAX
                        ):
                            totals = candidate_total
                except Exception:  # noqa: BLE001
                    continue
        result: dict[str, Any] = {}
        if phase_secs:
            result["phase_secs"] = phase_secs
        result.update(totals)
        return _sanitized_validation_durations(result)
    except Exception:  # noqa: BLE001
        return None


def _apply_validation_durations_from_full_logs(run: dict[str, Any], full_logs: list[dict[str, str]]) -> None:
    """Set run["validation_durations"] for a trusted-origin run with a valid line; otherwise drop the key."""
    durations: dict[str, Any] | None = None
    if (
        run.get("origin_trust", "trusted") == "trusted"
        and run.get("log_download_status") != "excluded_untrusted_origin"
    ):
        durations = _validation_durations_from_full_logs(full_logs)
    if durations is not None:
        run["validation_durations"] = durations
    else:
        run.pop("validation_durations", None)


def _ai_memory_telemetry_payload(line: str) -> dict[str, Any] | None:
    """Parse one AI_MEMORY_TELEMETRY line into whitelisted, strictly typed fields.

    Returns None for anything that is not an anchored, size-capped line whose
    JSON is an object with a valid `op`. A field that fails its type check is
    dropped, so the counter that depends on it stays 0. Never raises.
    """
    try:
        if not isinstance(line, str):
            return None
        # Measure before stripping whitespace so padding cannot evade the cap;
        # only the line terminator is excluded from the measured size.
        if len(line.rstrip("\r\n").encode("utf-8", errors="replace")) > AI_MEMORY_TELEMETRY_MAX_LINE_BYTES:
            return None
        line_text = line.rstrip()
        match = AI_MEMORY_TELEMETRY_LINE.fullmatch(line_text)
        if match is None:
            return None
        raw = json.loads(match.group(1))
        if not isinstance(raw, dict):
            return None
        op = raw.get("op")
        if not isinstance(op, str) or AI_MEMORY_TELEMETRY_OP_RE.fullmatch(op) is None:
            return None
        payload: dict[str, Any] = {"op": op}
        for key in ("ok", "enabled", "fail_open", "did_push"):
            value = raw.get(key)
            if type(value) is bool:
                payload[key] = value
        for key in (
            "records_selected",
            "estimated_tokens",
            "push_attempts",
            "duration_ms",
            "select_duration_ms",
            "records_considered",
        ):
            value = raw.get(key)
            if type(value) is int and 0 <= value <= AI_MEMORY_TELEMETRY_MAX_INT:
                payload[key] = value
        keyword_method = raw.get("keyword_method")
        if isinstance(keyword_method, str) and keyword_method in AI_MEMORY_KEYWORD_METHODS:
            payload["keyword_method"] = keyword_method
        miss_reason = raw.get("miss_reason")
        if isinstance(miss_reason, str) and miss_reason in AI_MEMORY_MISS_REASONS:
            payload["miss_reason"] = miss_reason
        # Non-retrieve ops (review, search, export, processed-command-*,
        # clarify-loop-guard in scripts/ai_memory.py) report a read outage as
        # enabled=false plus `warning`; only the outage tokens are kept.
        warning = raw.get("warning")
        if isinstance(warning, str) and (
            warning in AI_MEMORY_UNAVAILABLE_MISS_REASONS or warning in AI_MEMORY_READ_FAILED_WARNINGS
        ):
            payload["warning"] = warning
        stderr_category = raw.get("stderr_category")
        if isinstance(stderr_category, str) and AI_MEMORY_TELEMETRY_TOKEN_RE.fullmatch(stderr_category) is not None:
            payload["stderr_category"] = stderr_category
        # Refs #12631 (workflow-optimization-2026-12-30 R3): force-tick-get/put
        # clone fail-opens carry a clone_detail category.
        clone_detail = raw.get("clone_detail")
        if isinstance(clone_detail, str) and AI_MEMORY_TELEMETRY_TOKEN_RE.fullmatch(clone_detail) is not None:
            payload["clone_detail"] = clone_detail
        raw_retry_reasons = raw.get("push_retry_reasons")
        if isinstance(raw_retry_reasons, list):
            retry_reasons = [
                reason
                for reason in raw_retry_reasons[:AI_MEMORY_PUSH_RETRY_REASONS_MAX_ENTRIES]
                if isinstance(reason, str) and AI_MEMORY_TELEMETRY_TOKEN_RE.fullmatch(reason) is not None
            ]
            if retry_reasons:
                payload["push_retry_reasons"] = retry_reasons
        return payload
    except Exception:  # noqa: BLE001
        return None


def _ai_memory_bump_capped(counts: dict[str, int], key: str) -> None:
    """Increment counts[key], clamped; a new key is ignored once the map holds the cap (first seen wins)."""
    if key in counts:
        counts[key] = min(counts[key] + 1, AI_MEMORY_SUMMARY_MAX_INT)
    elif len(counts) < AI_MEMORY_SUMMARY_MAP_MAX_KEYS:
        counts[key] = 1


def _ai_memory_from_full_logs(full_logs: Any) -> dict[str, Any] | None:
    """Summarise AI_MEMORY_TELEMETRY lines for one run (issue #10396, Refs #10290).

    The job-level log repeats each step's lines, so a line in step X is
    skipped when the same line (timestamp stripped) also appears in a
    descendant step of X -- the parent/child rule cost telemetry uses. Two
    identical lines in sibling steps both count, since memory lines carry no
    unique id. At most AI_MEMORY_TELEMETRY_MAX_LINES_PER_RUN matching lines
    are read. Returns None when no line was accepted; fails open to None.
    """
    try:
        if not isinstance(full_logs, list):
            return None
        steps: list[dict[str, str]] = []
        line_step_names: dict[str, set[str]] = {}
        scanned = 0
        for raw_step in full_logs:
            if scanned >= AI_MEMORY_TELEMETRY_MAX_LINES_PER_RUN:
                break
            step = _normalized_full_log_step(raw_step)
            if step is None or AI_MEMORY_TELEMETRY_PREFIX not in step["content"]:
                continue
            steps.append(step)
            for line in step["content"].splitlines():
                if AI_MEMORY_TELEMETRY_PREFIX not in line:
                    continue
                if scanned >= AI_MEMORY_TELEMETRY_MAX_LINES_PER_RUN:
                    break
                scanned += 1
                key = _strip_structured_cost_telemetry_key_timestamp(line.rstrip())
                line_step_names.setdefault(key, set()).add(step["step_name"])

        summary: dict[str, Any] = {key: 0 for key in AI_MEMORY_SUMMARY_INT_KEYS}
        keyword_counts = {method: 0 for method in AI_MEMORY_KEYWORD_METHODS}
        fail_open_ops: dict[str, int] = {}
        fail_open_stderr_categories: dict[str, int] = {}
        push_retry_reason_counts: dict[str, int] = {}
        fail_open_clone_details: dict[str, int] = {}
        accepted = 0
        scanned = 0
        for step in steps:
            if scanned >= AI_MEMORY_TELEMETRY_MAX_LINES_PER_RUN:
                break
            step_name = step["step_name"]
            for line in step["content"].splitlines():
                if AI_MEMORY_TELEMETRY_PREFIX not in line:
                    continue
                if scanned >= AI_MEMORY_TELEMETRY_MAX_LINES_PER_RUN:
                    break
                scanned += 1
                key = _strip_structured_cost_telemetry_key_timestamp(line.rstrip())
                if _step_name_has_descendant_match(step_name, line_step_names.get(key, set())):
                    continue
                payload = _ai_memory_telemetry_payload(line)
                if payload is None:
                    continue
                accepted += 1
                summary["ops"] += 1
                if payload["op"].startswith("retrieve"):
                    summary["retrieve"] += 1
                    if payload.get("records_selected", 0) > 0:
                        summary["retrieve_hits"] += 1
                    summary["retrieve_tokens_sum"] += payload.get("estimated_tokens", 0)
                    # Refs wfopt-2026-12-22-2 M1: separate an empty store (nothing
                    # eligible) from a keyword mismatch (records considered, none
                    # selected). Older emitters without the fields count 0.
                    summary["retrieve_records_considered_sum"] += payload.get("records_considered", 0)
                    if payload.get("enabled") is not False and payload.get("miss_reason") == "no_eligible_records":
                        summary["retrieve_miss_no_eligible"] += 1
                if payload["op"] == "retrieve" and "duration_ms" in payload:
                    # Exact op match (issue #12204): shell fail-open lines also carry
                    # duration_ms under other ops and must not count toward the max.
                    summary["retrieve_duration_ms_max"] = max(
                        summary["retrieve_duration_ms_max"], payload["duration_ms"]
                    )
                if payload["op"] == "retrieve" and "select_duration_ms" in payload:
                    # Selection-only latency (Refs #12360), separable from the branch
                    # read inside duration_ms. Exact op match like issue #12204.
                    summary["retrieve_select_duration_ms_max"] = max(
                        summary["retrieve_select_duration_ms_max"], payload["select_duration_ms"]
                    )
                if payload.get("fail_open") is True:
                    summary["fail_open"] += 1
                    _ai_memory_bump_capped(fail_open_ops, payload["op"])
                    stderr_category = payload.get("stderr_category")
                    if isinstance(stderr_category, str):
                        _ai_memory_bump_capped(fail_open_stderr_categories, stderr_category)
                    clone_detail = payload.get("clone_detail")
                    if isinstance(clone_detail, str):
                        _ai_memory_bump_capped(fail_open_clone_details, clone_detail)
                for reason in payload.get("push_retry_reasons", []):
                    # Counted on every payload: retries also precede pushes that succeed.
                    _ai_memory_bump_capped(push_retry_reason_counts, reason)
                if payload.get("enabled") is False:
                    # A read outage also reports enabled=false; keep it out of
                    # `disabled`. No miss_reason (older emitters) counts as disabled.
                    # `unavailable` counts outages of every op; `retrieve_unavailable`
                    # stays the retrieve (miss_reason) subset.
                    if payload.get("miss_reason") in AI_MEMORY_UNAVAILABLE_MISS_REASONS:
                        summary["retrieve_unavailable"] += 1
                        summary["unavailable"] += 1
                    elif payload.get("warning") in AI_MEMORY_UNAVAILABLE_MISS_REASONS:
                        summary["unavailable"] += 1
                    else:
                        summary["disabled"] += 1
                elif payload.get("ok") is False and payload.get("warning") in AI_MEMORY_UNAVAILABLE_MISS_REASONS:
                    # processed-command-check/-list and clarify-loop-guard
                    # (scripts/ai_memory.py) report a git read failure as
                    # enabled=true, ok=false, warning=git_error.
                    summary["unavailable"] += 1
                elif payload.get("warning") in AI_MEMORY_READ_FAILED_WARNINGS:
                    # review/search/export read failures (enabled=true, ok=true).
                    summary["unavailable"] += 1
                method = payload.get("keyword_method")
                if method in keyword_counts:
                    keyword_counts[method] += 1
                push_attempts = payload.get("push_attempts", 0)
                if push_attempts >= 1:
                    # push_attempts counts tries (scripts/ai_memory_lib.py), so retries = attempts - 1.
                    summary["push_retries_max"] = max(summary["push_retries_max"], push_attempts - 1)
        if accepted <= 0:
            return None
        summary["keyword_method"] = keyword_counts
        # Omitted when empty so rows without this telemetry keep their existing keys.
        for map_name, map_counts in (
            ("fail_open_ops", fail_open_ops),
            ("fail_open_stderr_categories", fail_open_stderr_categories),
            ("push_retry_reasons", push_retry_reason_counts),
            ("fail_open_clone_details", fail_open_clone_details),
        ):
            if map_counts:
                summary[map_name] = dict(map_counts)
        return summary
    except Exception:  # noqa: BLE001
        return None


def _apply_ai_memory_from_full_logs(run: dict[str, Any], full_logs: list[dict[str, str]]) -> None:
    """Set run["ai_memory"] for a trusted-origin run with telemetry lines; otherwise drop the key."""
    summary: dict[str, Any] | None = None
    if (
        run.get("origin_trust", "trusted") == "trusted"
        and run.get("log_download_status") != "excluded_untrusted_origin"
    ):
        summary = _ai_memory_from_full_logs(full_logs)
    if summary is not None:
        run["ai_memory"] = summary
    else:
        run.pop("ai_memory", None)


def _engine_attempts_from_full_logs(full_logs: Any) -> dict[str, dict[str, int]] | None:
    """Count CLAUDE_POOL run and REVIEWER_ATTEMPT_RESULT lines for one run
    (workflow-optimization-2026-12-14 R2, Refs #11324).

    claude keys are "<role>:<outcome>:<reason>" (the account is never
    captured); reviewer keys are the failure_class. A reviewer line with
    failure_class=memory_limit also counts its model into
    reviewer_memory_limit_models (R5 in workflow-optimization-2026-12-23-3,
    Refs #11898), independently of the reviewer map's cap. AI_ENGINE_CAPACITY_WAIT
    lines count into capacity_wait keyed "<ROLE>:<outcome>[:<reason>]" (outcome
    `wait` when the line has none) and AI_ENGINE_BROKER_OUTAGE_WAIT lines into
    broker_outage_wait keyed "<ROLE>:<stage>:<pool_reason>"
    (workflow-optimization-2026-12-30 S2, Refs #12631). The parent/child dedup of
    _ai_memory_from_full_logs applies. At most ENGINE_ATTEMPTS_MAX_LINES_PER_RUN
    prefixed lines are read, lines over ENGINE_ATTEMPTS_MAX_LINE_BYTES or
    matching neither pattern are skipped, and a map takes no new key once it
    holds ENGINE_ATTEMPTS_MAX_KEYS (existing keys keep counting). Returns None
    when nothing matched; fails open to None.
    """
    try:
        if not isinstance(full_logs, list):
            return None
        prefixes = (
            CLAUDE_POOL_RUN_PREFIX,
            REVIEWER_ATTEMPT_RESULT_PREFIX,
            AI_ENGINE_CAPACITY_WAIT_PREFIX,
            AI_ENGINE_BROKER_OUTAGE_WAIT_PREFIX,
        )
        steps: list[dict[str, str]] = []
        line_step_names: dict[str, set[str]] = {}
        scanned = 0
        for raw_step in full_logs:
            if scanned >= ENGINE_ATTEMPTS_MAX_LINES_PER_RUN:
                break
            step = _normalized_full_log_step(raw_step)
            if step is None or not any(prefix in step["content"] for prefix in prefixes):
                continue
            steps.append(step)
            for line in step["content"].splitlines():
                if not any(prefix in line for prefix in prefixes):
                    continue
                if scanned >= ENGINE_ATTEMPTS_MAX_LINES_PER_RUN:
                    break
                scanned += 1
                key = _strip_structured_cost_telemetry_key_timestamp(line.rstrip())
                line_step_names.setdefault(key, set()).add(step["step_name"])

        counts: dict[str, dict[str, int]] = {name: {} for name in ENGINE_ATTEMPTS_MAPS}
        scanned = 0
        for step in steps:
            if scanned >= ENGINE_ATTEMPTS_MAX_LINES_PER_RUN:
                break
            step_name = step["step_name"]
            for line in step["content"].splitlines():
                if not any(prefix in line for prefix in prefixes):
                    continue
                if scanned >= ENGINE_ATTEMPTS_MAX_LINES_PER_RUN:
                    break
                scanned += 1
                line_text = line.rstrip()
                key = _strip_structured_cost_telemetry_key_timestamp(line_text)
                if _step_name_has_descendant_match(step_name, line_step_names.get(key, set())):
                    continue
                if len(line.rstrip("\r\n").encode("utf-8", errors="replace")) > ENGINE_ATTEMPTS_MAX_LINE_BYTES:
                    continue
                map_name = ""
                count_key = ""
                claude_match = CLAUDE_POOL_RUN_LINE.fullmatch(line_text)
                if claude_match is not None:
                    map_name = "claude"
                    count_key = f"{claude_match.group(1)}:{claude_match.group(2)}:{claude_match.group(3)}"
                else:
                    reviewer_match = REVIEWER_ATTEMPT_RESULT_LINE.fullmatch(line_text)
                    if reviewer_match is not None:
                        map_name = "reviewer"
                        count_key = reviewer_match.group("failure_class")
                        if count_key == "memory_limit":
                            memory_limit_model = reviewer_match.group("model")
                            memory_limit_target = counts["reviewer_memory_limit_models"]
                            if memory_limit_model in memory_limit_target:
                                memory_limit_target[memory_limit_model] += 1
                            elif len(memory_limit_target) < ENGINE_ATTEMPTS_MAX_KEYS:
                                memory_limit_target[memory_limit_model] = 1
                    else:
                        # Refs #12631 (workflow-optimization-2026-12-30 S2).
                        capacity_match = AI_ENGINE_CAPACITY_WAIT_LINE.fullmatch(line_text)
                        if capacity_match is not None:
                            capacity_outcome = capacity_match.group("outcome")
                            capacity_reason = capacity_match.group("reason")
                            if capacity_outcome is not None or capacity_reason is not None:
                                map_name = "capacity_wait"
                                count_key = f"{capacity_match.group('role')}:{capacity_outcome or 'wait'}"
                                if capacity_reason is not None:
                                    count_key += f":{capacity_reason}"
                        else:
                            broker_match = AI_ENGINE_BROKER_OUTAGE_WAIT_LINE.fullmatch(line_text)
                            if broker_match is not None:
                                map_name = "broker_outage_wait"
                                count_key = (
                                    f"{broker_match.group('role')}:{broker_match.group('stage')}"
                                    f":{broker_match.group('pool_reason')}"
                                )
                if not map_name:
                    continue
                target = counts[map_name]
                if count_key in target:
                    target[count_key] += 1
                elif len(target) < ENGINE_ATTEMPTS_MAX_KEYS:
                    target[count_key] = 1
        return _sanitized_engine_attempts(counts)
    except Exception:  # noqa: BLE001
        return None


def _slowest_step_unattributed_seconds(row: Any) -> int | None:
    """Seconds of the slowest step not covered by the run's Claude duration
    (workflow-optimization-2026-12-30 S2, Refs #12631).

    Only implement rows (SLOWEST_STEP_UNATTRIBUTED_FAMILIES)
    with a valid slowest_step and cost_telemetry holding claude_calls >= 1 and
    claude_duration_ms >= 0 (real ints, not bools) qualify; cost_audit defaults
    claude_duration_ms to 0, so a run without Claude calls is omitted. Returns
    max(0, floor((seconds * 1000 - claude_duration_ms) / 1000)) or None.
    Never raises.
    """
    try:
        if not isinstance(row, dict) or row.get("workflow_family") not in SLOWEST_STEP_UNATTRIBUTED_FAMILIES:
            return None
        slowest = _valid_cached_slowest_step(row.get("slowest_step"))
        if slowest is None:
            return None
        telemetry = row.get("cost_telemetry")
        if not isinstance(telemetry, dict):
            return None
        claude_calls = telemetry.get("claude_calls")
        claude_duration_ms = telemetry.get("claude_duration_ms")
        if type(claude_calls) is not int or claude_calls < 1:
            return None
        if type(claude_duration_ms) is not int or claude_duration_ms < 0:
            return None
        return max(0, (slowest["seconds"] * 1000 - claude_duration_ms) // 1000)
    except Exception:  # noqa: BLE001
        return None


def _apply_slowest_step_unattributed(row: dict[str, Any]) -> None:
    """Drop any carried slowest_step_unattributed_s and recompute it from the
    row's revalidated inputs, so a cached value is never trusted (Refs #12631)."""
    if not isinstance(row, dict):
        return
    row.pop("slowest_step_unattributed_s", None)
    unattributed_seconds = _slowest_step_unattributed_seconds(row)
    if unattributed_seconds is not None:
        row["slowest_step_unattributed_s"] = unattributed_seconds


def _apply_engine_attempts_from_full_logs(run: dict[str, Any], full_logs: list[dict[str, str]]) -> None:
    """Set run["engine_attempts"] for a trusted-origin run with matching lines; otherwise drop the key."""
    attempts: dict[str, dict[str, int]] | None = None
    if (
        run.get("origin_trust", "trusted") == "trusted"
        and run.get("log_download_status") != "excluded_untrusted_origin"
    ):
        attempts = _engine_attempts_from_full_logs(full_logs)
    if attempts is not None:
        run["engine_attempts"] = attempts
    else:
        run.pop("engine_attempts", None)


def _finalize_claude_cost_by_step(buckets: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]] | None:
    """Order claude_cost_by_step buckets by cost (desc, then name), keep the
    top CLAUDE_COST_BY_STEP_MAX_STEPS and round costs to 6 decimals.

    Shared by the full-log parser and the cached-row revalidation. Returns a
    fresh insertion-ordered dict, or None when there is nothing to keep.
    """
    if not buckets:
        return None
    ordered = sorted(buckets.items(), key=lambda item: (-float(item[1]["claude_cost_usd"]), item[0]))
    finalized: dict[str, dict[str, Any]] = {}
    for step_key, totals in ordered[:CLAUDE_COST_BY_STEP_MAX_STEPS]:
        finalized[step_key] = {
            "claude_cost_usd": round(float(totals["claude_cost_usd"]), 6),
            "claude_num_turns": int(totals["claude_num_turns"]),
            "claude_duration_ms": int(totals["claude_duration_ms"]),
        }
    return finalized or None


def _claude_cost_by_step_from_full_logs(full_logs: Any) -> dict[str, dict[str, Any]] | None:
    """Per-step sums of Claude stream-json result events (Refs #12635).

    Reuses cost_audit's parse_claude_result_line / _claude_cost /
    _claude_count, so the per-step numbers follow the run-level
    claude_cost_usd / claude_num_turns / claude_duration_ms rules. A result
    line present in a parent job file and a child step file (compared without
    its timestamp) is credited only to the child step, the descendant rule
    _dedupe_structured_cost_telemetry_full_logs uses. Step names go through
    the slowest_step sanitizer and cap (_slowest_step_name); names that
    sanitize to the same key are summed. Returns None when no step has a
    Claude result line.
    """
    if not isinstance(full_logs, list):
        return None
    step_events: list[tuple[str, list[tuple[str, dict[str, Any]]]]] = []
    line_key_steps: dict[str, set[str]] = {}
    for raw_step in full_logs:
        step = _normalized_full_log_step(raw_step)
        if step is None or '"result"' not in step["content"]:
            continue
        step_name = step["step_name"]
        events: list[tuple[str, dict[str, Any]]] = []
        for line in step["content"].splitlines():
            event = parse_claude_result_line(line)
            if event is None:
                continue
            line_key = _strip_structured_cost_telemetry_key_timestamp(line.rstrip())
            events.append((line_key, event))
            line_key_steps.setdefault(line_key, set()).add(step_name)
        if events:
            step_events.append((step_name, events))
    buckets: dict[str, dict[str, Any]] = {}
    for step_name, events in step_events:
        for line_key, event in events:
            if _step_name_has_descendant_match(step_name, line_key_steps.get(line_key, set())):
                continue
            bucket = buckets.setdefault(
                _slowest_step_name(step_name),
                {"claude_cost_usd": 0.0, "claude_num_turns": 0, "claude_duration_ms": 0},
            )
            event_cost = _claude_cost(event.get("total_cost_usd"))
            # Same 1e9 bound as _sanitized_claude_cost_by_step (cached path).
            bucket["claude_cost_usd"] += event_cost if event_cost <= 1e9 else 0.0
            bucket["claude_num_turns"] += _claude_count(event.get("num_turns"))
            bucket["claude_duration_ms"] += _claude_count(event.get("duration_ms"))
    return _finalize_claude_cost_by_step(buckets)


def _sanitized_claude_cost_by_step(value: Any) -> dict[str, dict[str, Any]] | None:
    """Rebuild a claude_cost_by_step map from untrusted (cached) data.

    Keys are re-sanitized with _slowest_step_name (first wins on a repeat);
    each value must be a dict whose claude_cost_usd is a finite, non-negative
    int/float (not bool) and whose claude_num_turns / claude_duration_ms are
    non-negative ints (not bool). Other keys are dropped, failing entries are
    skipped, and the result is re-capped and re-rounded. Fresh dict or None.
    """
    if not isinstance(value, dict) or not value:
        return None
    buckets: dict[str, dict[str, Any]] = {}
    for raw_step_name, totals in value.items():
        if not isinstance(raw_step_name, str) or not isinstance(totals, dict):
            continue
        cost = totals.get("claude_cost_usd")
        turns = totals.get("claude_num_turns")
        duration_ms = totals.get("claude_duration_ms")
        # Bound the value before math.isfinite / float(): an oversized JSON int
        # (e.g. 10**400) would raise OverflowError there instead of being dropped.
        if type(cost) not in (int, float) or not 0 <= cost <= 1e9 or not math.isfinite(cost):
            continue
        if type(turns) is not int or turns < 0 or type(duration_ms) is not int or duration_ms < 0:
            continue
        step_key = _slowest_step_name(raw_step_name)
        if step_key in buckets:
            continue
        buckets[step_key] = {
            "claude_cost_usd": float(cost),
            "claude_num_turns": turns,
            "claude_duration_ms": duration_ms,
        }
    return _finalize_claude_cost_by_step(buckets)


def _cached_claude_cost_by_step(row: dict[str, Any] | None) -> dict[str, dict[str, Any]] | None:
    """Re-validate a cached row's claude_cost_by_step (fresh dict or None)."""
    if not isinstance(row, dict):
        return None
    return _sanitized_claude_cost_by_step(row.get("claude_cost_by_step"))


def _apply_claude_cost_by_step_from_full_logs(run: dict[str, Any], full_logs: list[dict[str, str]]) -> None:
    """Set run["claude_cost_by_step"] for a trusted-origin run with Claude result lines; otherwise drop the key."""
    cost_by_step: dict[str, dict[str, Any]] | None = None
    if (
        run.get("origin_trust", "trusted") == "trusted"
        and run.get("log_download_status") != "excluded_untrusted_origin"
    ):
        cost_by_step = _claude_cost_by_step_from_full_logs(full_logs)
    if cost_by_step is not None:
        run["claude_cost_by_step"] = cost_by_step
    else:
        run.pop("claude_cost_by_step", None)


def _implement_commit_from_full_logs(full_logs: Any) -> dict[str, Any] | None:
    """Parse IMPLEMENT_COMMIT_RESULT lines (R4, Refs #11324).

    Returns the last valid line's {outcome, guard, exit_code} as a fresh
    dict, or None when no line is valid. Malformed lines, and lines whose
    fields disagree with the emitter's invariants, are skipped. The same line
    in the parent-job log and its step copy carries identical values, so no
    dedup is needed. Fails open: any other error yields None.
    """
    try:
        if not isinstance(full_logs, list):
            return None
        result: dict[str, Any] | None = None
        for step in full_logs:
            if not isinstance(step, dict):
                continue
            content = step.get("content")
            if not isinstance(content, str) or IMPLEMENT_COMMIT_RESULT_PREFIX not in content:
                continue
            for line in content.splitlines():
                match = IMPLEMENT_COMMIT_RESULT_LINE.fullmatch(line.rstrip())
                if match is None:
                    continue
                try:
                    candidate = _sanitized_implement_commit(
                        {
                            "outcome": match.group(1),
                            "exit_code": int(match.group(2)),
                            "guard": match.group(3),
                        }
                    )
                except Exception:  # noqa: BLE001
                    continue
                if candidate is not None:
                    result = candidate
        return result
    except Exception:  # noqa: BLE001
        return None


def _apply_implement_commit_from_full_logs(run: dict[str, Any], full_logs: list[dict[str, str]]) -> None:
    """Set run["implement_commit"] for a trusted-origin run with a valid line; otherwise drop the key."""
    commit_result: dict[str, Any] | None = None
    if (
        run.get("origin_trust", "trusted") == "trusted"
        and run.get("log_download_status") != "excluded_untrusted_origin"
    ):
        commit_result = _implement_commit_from_full_logs(full_logs)
    if commit_result is not None:
        run["implement_commit"] = commit_result
    else:
        run.pop("implement_commit", None)


def _last_marker_match(full_logs: Any, prefix: str, line_re: "re.Pattern[str]") -> "re.Match[str] | None":
    """Pick the LAST marker line across all steps (a line whose text after
    the optional timestamp and warning annotation starts with prefix) and
    return its line_re fullmatch, or None when that last line does not match
    (Refs #12628). An older valid line is never used. Steps without prefix
    are skipped quickly; echoed text such as "+ echo ..." is not a marker."""
    if not isinstance(full_logs, list):
        return None
    last_line = None
    for step in full_logs:
        if not isinstance(step, dict):
            continue
        content = step.get("content")
        if not isinstance(content, str) or prefix not in content:
            continue
        for line in content.splitlines():
            stripped = line.rstrip()
            head = MARKER_LINE_HEAD_RE.match(stripped)
            if head is not None and stripped.startswith(prefix, head.end()):
                last_line = stripped
    if last_line is None:
        return None
    return line_re.fullmatch(last_line)


def _auto_merge_wait_from_full_logs(full_logs: Any) -> dict[str, Any] | None:
    """Parse the LAST AUTOFIX_AUTO_MERGE_CHECKS line (Refs #12628).

    The last matching line decides: when its values fail validation the
    result is None, and an older valid line is never used (it would report a
    stale outcome). Fails open: any error yields None.
    """
    try:
        match = _last_marker_match(full_logs, AUTOFIX_AUTO_MERGE_CHECKS_PREFIX, AUTOFIX_AUTO_MERGE_CHECKS_LINE)
        if match is None:
            return None
        candidate: dict[str, Any] = {
            "outcome": match.group(1),
            "waited_s": int(match.group(2)),
            "ci_state": match.group(4),
        }
        if match.group(3) is not None:
            candidate["reason"] = match.group(3)
        return _sanitized_auto_merge_wait(candidate)
    except Exception:  # noqa: BLE001
        return None


def _merge_detect_result_from_full_logs(full_logs: Any) -> dict[str, Any] | None:
    """Parse the LAST MERGE_DETECT_RESULT line (Refs #12628); same rules as
    _auto_merge_wait_from_full_logs."""
    try:
        match = _last_marker_match(full_logs, MERGE_DETECT_RESULT_PREFIX, MERGE_DETECT_RESULT_LINE)
        if match is None:
            return None
        return _sanitized_merge_detect_result(
            {"outcome": match.group(1), "rc": int(match.group(2)), "line": int(match.group(3))}
        )
    except Exception:  # noqa: BLE001
        return None


def _apply_auto_merge_wait_from_full_logs(run: dict[str, Any], full_logs: list[dict[str, str]]) -> None:
    """Set run["auto_merge_wait"] for a trusted-origin run with a valid last line; otherwise drop the key."""
    wait_result: dict[str, Any] | None = None
    if (
        run.get("origin_trust", "trusted") == "trusted"
        and run.get("log_download_status") != "excluded_untrusted_origin"
    ):
        wait_result = _auto_merge_wait_from_full_logs(full_logs)
    if wait_result is not None:
        run["auto_merge_wait"] = wait_result
    else:
        run.pop("auto_merge_wait", None)


def _apply_merge_detect_result_from_full_logs(run: dict[str, Any], full_logs: list[dict[str, str]]) -> None:
    """Set run["merge_detect_result"] for a trusted-origin run with a valid last line; otherwise drop the key."""
    detect_result: dict[str, Any] | None = None
    if (
        run.get("origin_trust", "trusted") == "trusted"
        and run.get("log_download_status") != "excluded_untrusted_origin"
    ):
        detect_result = _merge_detect_result_from_full_logs(full_logs)
    if detect_result is not None:
        run["merge_detect_result"] = detect_result
    else:
        run.pop("merge_detect_result", None)


def _failure_reason_marker_lines(full_logs: Any, prefix: str, line_re: "re.Pattern[str]") -> list["re.Match[str]"]:
    """Every fullmatch of line_re, in full_logs order, over the steps whose
    content contains prefix (Refs #12924)."""
    matches: list["re.Match[str]"] = []
    if not isinstance(full_logs, list):
        return matches
    for step in full_logs:
        if not isinstance(step, dict):
            continue
        content = step.get("content")
        if not isinstance(content, str) or prefix not in content:
            continue
        for line in content.splitlines():
            match = line_re.fullmatch(line.rstrip())
            if match is not None:
                matches.append(match)
    return matches


def _plan_autopilot_from_full_logs(full_logs: Any) -> dict[str, Any] | None:
    """Parse PLAN_AUTOPILOT outcome= lines into {outcome, reason, stage}
    (Refs #12924).

    Tokens outside the allowlists become "other"; a missing reason or stage
    (or stage=none) gives "none". A line with a duplicate key or a token with
    no "=" is skipped. The last error-outcome line decides, else the last
    line. When the deciding line has no stage, the stage of the last line
    with a real stage and the same reason is used (the report step
    repeats the apply/audit error without stage=). Returns None when no line
    matched. Fails open: any error yields None.
    """
    try:
        entries: list[dict[str, str]] = []
        for match in _failure_reason_marker_lines(full_logs, PLAN_AUTOPILOT_RESULT_PREFIX, PLAN_AUTOPILOT_RESULT_LINE):
            fields: dict[str, str] = {}
            valid = True
            for token in match.group(1).split(" "):
                key, sep, value = token.partition("=")
                if not sep or key in fields:
                    valid = False
                    break
                fields[key] = value
            if not valid:
                continue
            outcome = fields.get("outcome", "")
            if outcome not in PLAN_AUTOPILOT_OUTCOMES:
                outcome = FAILURE_REASON_OTHER_TOKEN
            reason = fields.get("reason", "none")
            if not _plan_autopilot_reason_allowed(reason):
                reason = FAILURE_REASON_OTHER_TOKEN
            stage = fields.get("stage", "none")
            if stage != "none" and stage not in PLAN_AUTOPILOT_STAGES:
                stage = FAILURE_REASON_OTHER_TOKEN
            entries.append({"outcome": outcome, "reason": reason, "stage": stage})
        if not entries:
            return None
        error_entries = [entry for entry in entries if entry["outcome"] in PLAN_AUTOPILOT_ERROR_OUTCOMES]
        deciding = dict(error_entries[-1] if error_entries else entries[-1])
        if deciding["stage"] == "none":
            # Scan every line, not only error lines: cmd_collect logs
            # "outcome=skip reason=read_failed stage=collect" and the report
            # step repeats it as "outcome=error reason=read_failed" (no stage).
            for entry in reversed(entries):
                if entry["stage"] in PLAN_AUTOPILOT_STAGES and entry["reason"] == deciding["reason"]:
                    deciding["stage"] = entry["stage"]
                    break
        return _sanitized_plan_autopilot(deciding)
    except Exception:  # noqa: BLE001
        return None


def _integration_ref_from_full_logs(full_logs: Any) -> dict[str, Any] | None:
    """Parse INTEGRATION_REF_RESOLVE outcome= lines into {outcome, reason}
    (Refs #12924). Tokens outside the allowlists become "other"; a line with no
    reason= gives "none". The last error-outcome line decides (unless a later
    deferred line supersedes it), else the last line. Returns None when no line
    matched. Fails open: any error yields None."""
    try:
        entries: list[dict[str, str]] = []
        for match in _failure_reason_marker_lines(full_logs, INTEGRATION_REF_RESOLVE_PREFIX, INTEGRATION_REF_RESOLVE_LINE):
            outcome = match.group(1)
            if outcome not in INTEGRATION_REF_OUTCOMES:
                outcome = FAILURE_REASON_OTHER_TOKEN
            reason_match = INTEGRATION_REF_RESOLVE_REASON_RE.search(match.group(2))
            reason = "none" if reason_match is None else reason_match.group(1)
            if reason not in INTEGRATION_REF_REASONS:
                reason = FAILURE_REASON_OTHER_TOKEN
            entries.append({"outcome": outcome, "reason": reason})
        if not entries:
            return None
        error_positions = [index for index, entry in enumerate(entries) if entry["outcome"] in INTEGRATION_REF_ERROR_OUTCOMES]
        deciding = entries[-1]
        if error_positions:
            deciding = entries[error_positions[-1]]
            # plan.yml's exit-75 deferral replays the resolver's
            # "outcome=rate_limited what=..." line (no reason=) and then prints
            # "outcome=deferred reason=rate_limited" and exits 0: a deferred
            # line after the last error line supersedes it.
            deferred_positions = [index for index, entry in enumerate(entries) if entry["outcome"] == "deferred"]
            if deferred_positions and deferred_positions[-1] > error_positions[-1]:
                deciding = entries[deferred_positions[-1]]
        return _sanitized_integration_ref(deciding)
    except Exception:  # noqa: BLE001
        return None


def _apply_plan_autopilot_from_full_logs(run: dict[str, Any], full_logs: list[dict[str, str]]) -> None:
    """Set run["plan_autopilot"] for a trusted-origin run with a matching line; otherwise drop the key."""
    autopilot_result: dict[str, Any] | None = None
    if (
        run.get("origin_trust", "trusted") == "trusted"
        and run.get("log_download_status") != "excluded_untrusted_origin"
    ):
        autopilot_result = _plan_autopilot_from_full_logs(full_logs)
    if autopilot_result is not None:
        run["plan_autopilot"] = autopilot_result
    else:
        run.pop("plan_autopilot", None)


def _apply_integration_ref_from_full_logs(run: dict[str, Any], full_logs: list[dict[str, str]]) -> None:
    """Set run["integration_ref"] for a trusted-origin run with a matching line; otherwise drop the key."""
    integration_result: dict[str, Any] | None = None
    if (
        run.get("origin_trust", "trusted") == "trusted"
        and run.get("log_download_status") != "excluded_untrusted_origin"
    ):
        integration_result = _integration_ref_from_full_logs(full_logs)
    if integration_result is not None:
        run["integration_ref"] = integration_result
    else:
        run.pop("integration_ref", None)


def _heal_prompt_value(group: str) -> int | str:
    """Turn a matched digit group into an int; keep "unknown" as a string."""
    return "unknown" if group == "unknown" else int(group)


def _heal_prompt_from_full_logs(full_logs: Any) -> dict[str, Any] | None:
    """Parse WORKFLOW_HEAL prompt_bytes= lines (workflow-optimization-2026-12-23-3 C1).

    Returns the last valid line's {prompt_bytes, logs_bytes, runs, kind} as a
    fresh dict, or None when no line is valid. Only lines holding
    HEAL_PROMPT_PREFIX count toward HEAL_PROMPT_MAX_LINES_PER_RUN (across all
    steps); lines over HEAL_PROMPT_MAX_LINE_BYTES are skipped. The same line
    in the parent-job log and its step copy carries identical values, so no
    dedup is needed. Fails open: any other error yields None.
    """
    try:
        if not isinstance(full_logs, list):
            return None
        result: dict[str, Any] | None = None
        scanned = 0
        for step in full_logs:
            if scanned >= HEAL_PROMPT_MAX_LINES_PER_RUN:
                break
            if not isinstance(step, dict):
                continue
            content = step.get("content")
            if not isinstance(content, str) or HEAL_PROMPT_PREFIX not in content:
                continue
            for line in content.splitlines():
                if HEAL_PROMPT_PREFIX not in line:
                    continue
                if scanned >= HEAL_PROMPT_MAX_LINES_PER_RUN:
                    break
                scanned += 1
                if len(line.rstrip("\r\n").encode("utf-8", errors="replace")) > HEAL_PROMPT_MAX_LINE_BYTES:
                    continue
                match = HEAL_PROMPT_LINE.fullmatch(line.rstrip())
                if match is None:
                    continue
                try:
                    candidate = _sanitized_heal_prompt(
                        {
                            "prompt_bytes": _heal_prompt_value(match.group(1)),
                            "logs_bytes": _heal_prompt_value(match.group(2)),
                            "runs": _heal_prompt_value(match.group(3)),
                            "kind": match.group(4),
                        }
                    )
                except Exception:  # noqa: BLE001
                    continue
                if candidate is not None:
                    result = candidate
        return result
    except Exception:  # noqa: BLE001
        return None


def _apply_heal_prompt_from_full_logs(run: dict[str, Any], full_logs: list[dict[str, str]]) -> None:
    """Set run["heal_prompt"] for a trusted-origin run with a valid line; otherwise drop the key."""
    heal_prompt_result: dict[str, Any] | None = None
    if (
        run.get("origin_trust", "trusted") == "trusted"
        and run.get("log_download_status") != "excluded_untrusted_origin"
    ):
        heal_prompt_result = _heal_prompt_from_full_logs(full_logs)
    if heal_prompt_result is not None:
        run["heal_prompt"] = heal_prompt_result
    else:
        run.pop("heal_prompt", None)


def _prepush_gate_timing_from_full_logs(full_logs: Any) -> dict[str, Any] | None:
    """Parse the final pre-push gate line's timing keys (Refs #12731).

    The run's last line matching PREPUSH_GATE_TIMING_LINE decides; values of
    older lines are never merged in. Lines that do not match (resolver lines,
    legacy lines without the keys, `+ echo` traces, `::warning::` lines) are
    ignored. Each value that fullmatches PREPUSH_GATE_TIMING_VALUE_RE is kept
    as min(int, PREPUSH_GATE_TIMING_SECS_MAX); any other value drops only its
    own field. Only lines holding PREPUSH_GATE_TIMING_PREFIX count toward
    PREPUSH_GATE_TIMING_MAX_LINES_PER_RUN (across all steps); lines over
    PREPUSH_GATE_TIMING_MAX_LINE_BYTES are skipped. Returns a fresh dict of
    flat fields, or None when nothing valid is left. Fails open: any other
    error yields None.
    """
    try:
        if not isinstance(full_logs, list):
            return None
        last_match: re.Match[str] | None = None
        scanned = 0
        for step in full_logs:
            if scanned >= PREPUSH_GATE_TIMING_MAX_LINES_PER_RUN:
                break
            if not isinstance(step, dict):
                continue
            content = step.get("content")
            if not isinstance(content, str) or PREPUSH_GATE_TIMING_PREFIX not in content:
                continue
            for line in content.splitlines():
                if PREPUSH_GATE_TIMING_PREFIX not in line:
                    continue
                if scanned >= PREPUSH_GATE_TIMING_MAX_LINES_PER_RUN:
                    break
                scanned += 1
                if len(line.rstrip("\r\n").encode("utf-8", errors="replace")) > PREPUSH_GATE_TIMING_MAX_LINE_BYTES:
                    continue
                match = PREPUSH_GATE_TIMING_LINE.fullmatch(line.rstrip())
                if match is not None:
                    last_match = match
        if last_match is None:
            return None
        parsed_timing: dict[str, Any] = {}
        for group_index, field_name in enumerate(PREPUSH_GATE_TIMING_INT_FIELDS, start=1):
            raw_value = last_match.group(group_index)
            if PREPUSH_GATE_TIMING_VALUE_RE.fullmatch(raw_value) is None:
                continue
            parsed_timing[field_name] = min(int(raw_value), PREPUSH_GATE_TIMING_SECS_MAX)
        # run2_secs is one run unless the repair loop ran two or more turns.
        turns_match = PREPUSH_GATE_TIMING_REPAIR_TURNS_RE.search(last_match.string, 0, last_match.start(1))
        rerun_count = 1
        if turns_match is not None:
            # The gates count a turn before the step-budget break, so
            # `ran_x<N>;_re-run_skipped:...` summed only N - 1 re-runs.
            repair_token = last_match.string[turns_match.end():last_match.start(1)].split(" ", 1)[0]
            rerun_count = int(turns_match.group(1)) - (1 if "re-run_skipped" in repair_token else 0)
        run2_single_run = rerun_count < 2
        timing = _sanitized_prepush_gate_timing(parsed_timing, run2_single_run)
        # N summed re-runs totalling >= N * timeout_secs means at least one
        # reached the timeout, so this lower bound never gives a false True.
        if (
            timing is not None and not run2_single_run and timing.get("prepush_hit_timeout") is False
            and timing["prepush_timeout_secs"] > 0 and timing.get("prepush_run2_secs", -1) >= rerun_count * timing["prepush_timeout_secs"]
        ):
            timing["prepush_hit_timeout"] = True
        return timing
    except Exception:  # noqa: BLE001
        return None


def _apply_prepush_gate_timing_from_full_logs(run: dict[str, Any], full_logs: list[dict[str, str]]) -> None:
    """Set the flat pre-push gate timing fields for a trusted-origin run; otherwise drop them."""
    for field_name in PREPUSH_GATE_TIMING_RUN_FIELDS:
        run.pop(field_name, None)
    if (
        run.get("origin_trust", "trusted") == "trusted"
        and run.get("log_download_status") != "excluded_untrusted_origin"
    ):
        timing_result = _prepush_gate_timing_from_full_logs(full_logs)
        if timing_result is not None:
            run.update(timing_result)


def _sanitize_path_component(value: str, fallback: str) -> str:
    candidate = re.sub(r"[^a-zA-Z0-9._-]+", "_", value.strip())
    candidate = candidate.strip("._-")
    return candidate or fallback


def _repo_slug(repository: str) -> str:
    return _sanitize_path_component(repository.replace("/", "_"), "unknown_repo")


def _write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(path)


def build_pat_budget_report(
    runs: list[dict[str, Any]], day: datetime, token: str,
    archive_cache: dict[tuple[str, int], bytes | Exception] | None,
    *, incomplete_listing: bool = False,
    reserve_guard: _CollectorReserveGuard | None = None,
) -> str:
    """Rank yesterday's job-end quota deltas using the existing run listing.

    Input is one repository's completed run rows; output is a bounded Markdown
    report. Fetch at most one log archive per eligible run (up to 1500 API
    reads), reusing already-fetched archives; missing logs/partial listings
    produce a labelled partial report rather than an invented total.
    With reserve_guard below the PAT reserve floor, an archive not already
    fetched is skipped and counted as unavailable (Refs #12791).
    """
    day_end = day + timedelta(days=1)
    eligible = [
        run for run in runs
        if _to_int(run.get("run_id"), 0) > 0
        # Issue #6637: never fetch a fork-origin or unknown-origin run's archive.
        and run.get("origin_trust", "trusted") == "trusted"
        and run.get("log_download_status") != "excluded_untrusted_origin"
        and any(
            re.search(r"(?:^|/)\.github/workflows/" + re.escape(filename) + r"(?:@.*)?$", str(run.get("workflow_path") or ""))
            for filename in PAT_BUDGET_WORKFLOWS
        )
        and (end_time := _parse_iso8601(run.get("updated_at"))) is not None
        and end_time >= day
        and (start_time := _parse_iso8601(run.get("created_at"))) is not None
        and start_time < day_end
    ]
    eligible.sort(key=lambda run: (_to_int(run.get("run_id"), 0), _to_int(run.get("run_attempt"), 1)))
    totals: dict[tuple[str, str, str], list[int]] = defaultdict(lambda: [0, 0])
    # (workflow, job) -> [calls, paginated, pat, github_token, other, jobs, pages, app]
    # Issue #12529: app (read-only GitHub App token calls) is appended last so
    # indices 0-6 keep their meaning; lines without app: count 0 there.
    call_totals: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0, 0, 0, 0, 0, 0, 0])
    without_calls = 0
    missing = 0
    unmeasured = 0
    unknown = 0
    fallback_times = 0
    for run in eligible[:PAT_BUDGET_MAX_RUN_ARCHIVES]:
        repository = str(run.get("repository") or "")
        run_id = _to_int(run.get("run_id"), 0)
        filename = str(run.get("workflow_path") or "").split("@", 1)[0].rsplit("/", 1)[-1]
        identity = (repository, run_id)
        if reserve_guard is not None and (archive_cache is None or identity not in archive_cache):
            reserve_guard.tick()
            if reserve_guard.below_reserve():
                missing += 1
                continue
        try:
            archive = _fetch_run_log_archive(
                repository, run_id, token=token,
                cache=archive_cache if archive_cache is not None and identity in archive_cache else None,
            )
            # Read only budget lines, not arbitrary raw workflow output into the report.
            with zipfile.ZipFile(io.BytesIO(archive)) as log_zip:
                measured: dict[str, tuple[datetime, int | None, bool, int | None, int, dict[str, int], int]] = {}
                for member in log_zip.infolist():
                    if member.is_dir() or member.file_size > 64 * 1024 * 1024:
                        continue
                    with log_zip.open(member) as log_file:
                        for raw_line in log_file:
                            if b"GH_PAT_BUDGET phase=end" not in raw_line:
                                continue
                            match = PAT_BUDGET_LINE.fullmatch(raw_line.decode("utf-8", "replace").strip())
                            if match is None or match.group(2) != PAT_BUDGET_WORKFLOWS[filename]:
                                continue
                            timestamp = _parse_iso8601(match.group(1)) if match.group(1) else None
                            end_time = timestamp or _parse_iso8601(run.get("updated_at"))
                            if end_time is None or not day <= end_time < day_end:
                                continue
                            amount = int(match.group(4)) if match.group(4) != "unknown" else None
                            calls = int(match.group(5)) if match.group(5) not in (None, "unknown") else None
                            paginated = int(match.group(6)) if match.group(6) not in (None, "unknown") else 0
                            by_token: dict[str, int] = {}
                            if match.group(7) not in (None, "unknown"):
                                for token_part in match.group(7).split(","):
                                    token_name, token_count = token_part.split(":", 1)
                                    by_token[token_name] = by_token.get(token_name, 0) + int(token_count)
                            # Issue #11106: a line without paginated_pages= (older
                            # shim) counts one page per paginated call (lower bound).
                            pages = int(match.group(8)) if match.group(8) not in (None, "unknown") else paginated
                            measured[match.group(3)] = (end_time, amount, timestamp is None, calls, paginated, by_token, pages)
                if not measured:
                    unmeasured += 1
                for job, (end_time, amount, used_fallback, calls, paginated, by_token, pages) in measured.items():
                    if calls is None:
                        without_calls += 1
                    else:
                        call_entry = call_totals[(PAT_BUDGET_WORKFLOWS[filename], job)]
                        call_entry[0] += calls
                        call_entry[1] += paginated
                        call_entry[2] += by_token.get("pat", 0)
                        call_entry[3] += by_token.get("github_token", 0)
                        call_entry[4] += sum(
                            count for name, count in by_token.items() if name not in ("pat", "github_token", "app")
                        )
                        call_entry[5] += 1
                        call_entry[6] += pages
                        call_entry[7] += by_token.get("app", 0)
                    if amount is None:
                        unknown += 1
                        continue
                    hour = end_time.strftime("%Y-%m-%d %H:00")
                    totals[(hour, PAT_BUDGET_WORKFLOWS[filename], job)][0] += amount
                    totals[(hour, PAT_BUDGET_WORKFLOWS[filename], job)][1] += 1
                    fallback_times += int(used_fallback)
        except Exception as exc:  # noqa: BLE001
            missing += 1
            print(f"::warning::PAT budget archive unavailable for run {run_id}: {type(exc).__name__}", file=sys.stderr)

    incomplete = incomplete_listing or len(eligible) > PAT_BUDGET_MAX_RUN_ARCHIVES or missing > 0 or unmeasured > 0 or unknown > 0
    lines = [
        f"## GH_PAT budget by hour (UTC, {day:%Y-%m-%d})",
        "",
        "Job-end core quota deltas are shared-account estimates, not attributable request counts.",
        f"Coverage: {min(len(eligible), PAT_BUDGET_MAX_RUN_ARCHIVES)} of {len(eligible)} eligible runs inspected; "
        f"{missing} archives unavailable, {unmeasured} runs without job-end readings, {unknown} jobs with unknown deltas, "
        f"{fallback_times} jobs bucketed by run completion time. "
        f"{'Partial (ranking may omit consumers).' if incomplete else 'All listed runs inspected.'}",
        "",
        "| UTC hour | Rank | Workflow / job | Estimated calls | Measured jobs |",
        "| --- | ---: | --- | ---: | ---: |",
    ]
    for hour in sorted({key[0] for key in totals}):
        entries = sorted(
            ((workflow, job, totals[(hour, workflow, job)]) for h, workflow, job in totals if h == hour),
            key=lambda item: (-item[2][0], item[0], item[1]),
        )
        for rank, (workflow, job, (amount, count)) in enumerate(entries, start=1):
            lines.append(f"| {hour} | {rank} | {workflow} / {job} | {amount} | {count} |")
    if not totals:
        lines.append("| No measured job-end deltas | | | | |")
    # Issue #9887: rank jobs by their own gh invocations (calls_in_job), which,
    # unlike used_in_job, do not include concurrent jobs' usage.
    lines.extend([
        "",
        f"### Top consumers by calls_in_job (UTC {day:%Y-%m-%d})",
        "",
        "Each job's own gh invocations; a --paginate call counts once (see Paginated). "
        "Pages counts every page those calls fetched (lower bound for older lines).",
        f"Coverage: {without_calls} job-end lines without calls_in_job.",
        "",
        "| Rank | Workflow / job | gh calls | Paginated | PAT | GITHUB_TOKEN | Other | Measured jobs | Pages | App |",
        "| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    ranked_consumers = sorted(call_totals.items(), key=lambda item: (-item[1][0], item[0][0], item[0][1]))
    for rank, ((workflow, job), values) in enumerate(ranked_consumers[:PAT_BUDGET_TOP_CONSUMERS_LIMIT], start=1):
        calls, paginated, pat_calls, token_calls, other_calls, job_count, page_count, app_calls = values
        lines.append(
            f"| {rank} | {workflow} / {job} | {calls} | {paginated} | {pat_calls} | {token_calls} | {other_calls} | {job_count} | {page_count} | {app_calls} |"
        )
    if not call_totals:
        lines.append("| No jobs reported calls_in_job | | | | | | | | | |")
    return "\n".join(lines) + "\n"


def _write_run_log_bundle(
    output_dir: Path,
    category: str,
    run: dict[str, Any],
    full_logs: list[dict[str, str]] | None,
) -> None:
    repository = str(run.get("repository") or "")
    family = _sanitize_path_component(str(run.get("workflow_family") or "unknown"), "unknown")
    run_id = _sanitize_path_component(str(_to_int(run.get("run_id"), 0)), "0")

    run_dir = output_dir / category / _repo_slug(repository) / family / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    _write_json_atomic(run_dir / "metadata.json", run)

    if full_logs is None:
        return
    for index, step in enumerate(full_logs, start=1):
        step_name = _sanitize_path_component(str(step.get("step_name") or ""), f"step_{index:03d}")
        log_path = run_dir / f"step-{index:03d}-{step_name}.log"
        log_path.write_text(str(step.get("content") or ""), encoding="utf-8")


def export_categorized_logs(
    output_dir: Path,
    runs: list[dict[str, Any]],
    *,
    max_log_runs: int,
    token: str,
    errors: list[dict[str, str]],
    log_archive_cache: dict[tuple[str, int], bytes | Exception] | None = None,
    reserve_guard: _CollectorReserveGuard | None = None,
) -> None:
    categories = select_runs_for_log_export_categories(runs, max_log_runs)
    output_dir.mkdir(parents=True, exist_ok=True)
    for category in LOG_EXPORT_CATEGORIES:
        (output_dir / category).mkdir(parents=True, exist_ok=True)

    selected_runs: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for category in LOG_EXPORT_CATEGORIES:
        for run in categories[category]:
            identity = _run_identity(run)
            if identity in seen:
                continue
            seen.add(identity)
            selected_runs.append(run)

    full_logs_by_identity: dict[tuple[str, int], list[dict[str, str]]] = {}
    for run in selected_runs:
        repository = str(run.get("repository") or "")
        run_id = _to_int(run.get("run_id"), 0)
        identity = (repository, run_id)
        if not repository or run_id <= 0:
            continue
        if reserve_guard is not None and (log_archive_cache is None or identity not in log_archive_cache):
            # PAT reserve floor: only a download for a run the notable-log
            # loop did not select is optional; selected runs (for example
            # memory-cached failures) are still fetched.
            reserve_guard.tick()
            # Failed and cancelled runs keep their log fetches under the floor.
            if reserve_guard.below_reserve() and str(run.get("conclusion") or "").lower() not in (
                DIAGNOSTIC_FAILURE_CONCLUSIONS | {"cancelled"}
            ) and run.get("log_download_status") in {
                "not_selected",
                JOBS_FETCH_STATUS_SKIPPED_BUDGET_RESERVE,
            }:
                run["log_download_status"] = JOBS_FETCH_STATUS_SKIPPED_BUDGET_RESERVE
                continue
        try:
            payload = _fetch_run_log_archive(
                repository,
                run_id,
                token=token,
                cache=log_archive_cache,
            )
            full_logs = _extract_full_logs_with_diagnostics(run, payload)
            full_logs_by_identity[identity] = full_logs
            if full_logs:
                _apply_cost_telemetry_from_full_logs(run, full_logs)
                _apply_root_failure_class_from_full_logs(run, full_logs)
                _apply_ci_failing_test_from_full_logs(run, full_logs)
                _apply_reviewer_findings_from_full_logs(run, full_logs)
                _apply_resolver_terminal_from_full_logs(run, full_logs)
                _apply_ai_memory_from_full_logs(run, full_logs)
                _apply_validation_summary_from_full_logs(run, full_logs)
                _apply_validation_durations_from_full_logs(run, full_logs)
                _apply_engine_attempts_from_full_logs(run, full_logs)
                _apply_claude_cost_by_step_from_full_logs(run, full_logs)
                _apply_implement_commit_from_full_logs(run, full_logs)
                _apply_auto_merge_wait_from_full_logs(run, full_logs)
                _apply_merge_detect_result_from_full_logs(run, full_logs)
                _apply_plan_autopilot_from_full_logs(run, full_logs)
                _apply_integration_ref_from_full_logs(run, full_logs)
                _apply_heal_prompt_from_full_logs(run, full_logs)
                _apply_prepush_gate_timing_from_full_logs(run, full_logs)
        except Exception as exc:  # noqa: BLE001
            _apply_log_download_exception(run, exc)
            _append_log_error(errors, repository, run_id, exc)

    for category in LOG_EXPORT_CATEGORIES:
        for run in categories[category]:
            _write_run_log_bundle(output_dir, category, run, full_logs_by_identity.get(_run_identity(run)))


def _sync_run_rows_to_cache(
    cached_repositories: dict[str, Any],
    runs: list[dict[str, Any]],
) -> None:
    rows_by_repository: dict[str, dict[tuple[int, int], dict[str, Any]]] = {}
    for run in runs:
        repository = str(run.get("repository") or "")
        cache_key = _run_key_from_payload(run)
        if not repository or cache_key is None:
            continue
        cache_row = dict(run)
        cache_row.pop("_success_sampled", None)
        rows_by_repository.setdefault(repository, {})[cache_key] = cache_row

    for repository, current_rows in rows_by_repository.items():
        repo_cache = cached_repositories.get(repository)
        if not isinstance(repo_cache, dict):
            continue
        synced_rows: list[dict[str, Any]] = []
        synced_keys: set[tuple[int, int]] = set()
        for cached_row in _normalize_runs_snapshot(repo_cache.get("rows_snapshot")):
            cache_key = _run_key_from_payload(cached_row)
            if cache_key is not None and cache_key in current_rows:
                synced_rows.append(dict(current_rows[cache_key]))
                synced_keys.add(cache_key)
            else:
                synced_rows.append(cached_row)
        for cache_key, current_row in current_rows.items():
            if cache_key not in synced_keys:
                synced_rows.append(dict(current_row))
        repo_cache["rows_snapshot"] = synced_rows


def _resolve_since_utc(args: argparse.Namespace) -> datetime:
    if args.since:
        since_dt = _parse_iso8601(args.since)
        if since_dt is None:
            raise ValueError(f"Invalid --since value: {args.since}")
        return since_dt

    if args.lookback_days is None:
        raise ValueError("Either --since or --lookback-days is required")
    if args.lookback_days < 0:
        raise ValueError("--lookback-days must be >= 0")
    return datetime.now(timezone.utc) - timedelta(days=args.lookback_days)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    repositories = [repo.strip() for repo in args.repo if repo.strip()]
    if not repositories:
        env_repo = os.getenv("GITHUB_REPOSITORY", "").strip()
        if env_repo:
            repositories = [env_repo]
    repositories = list(dict.fromkeys(repositories))
    if not repositories:
        print("ERROR: no repositories specified; pass --repo or set GITHUB_REPOSITORY", file=sys.stderr)
        return 2

    if args.per_page <= 0 or args.max_pages <= 0 or args.max_runs < 0 or args.max_log_runs < 0:
        print(
            "ERROR: --per-page and --max-pages must be > 0; --max-runs and --max-log-runs must be >= 0",
            file=sys.stderr,
        )
        return 2
    if args.slow_jobs_max < 0:
        print("ERROR: --slow-jobs-max must be >= 0", file=sys.stderr)
        return 2

    success_sample_rate = max(0.0, min(1.0, args.success_sample_rate))

    try:
        since_utc = _resolve_since_utc(args)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if bool(args.pat_budget_day) != bool(args.pat_budget_output):
        print("ERROR: --pat-budget-day and --pat-budget-output must be specified together", file=sys.stderr)
        return 2
    pat_budget_day_utc = None
    if args.pat_budget_day:
        try:
            pat_budget_day_utc = datetime.strptime(args.pat_budget_day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            print("ERROR: --pat-budget-day must be YYYY-MM-DD", file=sys.stderr)
            return 2

    token = os.getenv("GH_TOKEN", "") or os.getenv("GITHUB_TOKEN", "")
    # PAT reserve floor (Refs #12791): same token; free /rate_limit reads plus
    # one core header read per refresh (GITHUB_REPOSITORY set).
    reserve_guard = _CollectorReserveGuard(token, _collector_gh_reserve_calls())
    repo_root = REPO_ROOT
    memory_branch = str(os.getenv("AI_MEMORY_BRANCH", "ai-memory")).strip() or "ai-memory"
    memory_root_relative = str(os.getenv("AI_MEMORY_ROOT", "ai-memory")).strip() or "ai-memory"
    # Keep the AI_MEMORY_PUSH_RETRIES default in sync with scripts/ai_memory.py
    # (raised 8 -> 16 to outlast orchestrator bursts on the shared ai-memory branch).
    push_retries = _to_int(os.getenv("AI_MEMORY_PUSH_RETRIES", "16"), 16)

    cache_payload, _cache_load_error, cache_branch_dir = _cache_read_context(
        repo_root=repo_root,
        memory_branch=memory_branch,
        memory_root_relative=memory_root_relative,
    )
    if cache_branch_dir is not None:
        shutil.rmtree(cache_branch_dir, ignore_errors=True)

    cached_repositories = cache_payload.get("repositories") if isinstance(cache_payload, dict) else {}
    if not isinstance(cached_repositories, dict):
        cached_repositories = {}

    errors: list[dict[str, str]] = []
    run_rows: list[dict[str, Any]] = []
    successful_repo_queries = 0
    log_archive_cache: dict[tuple[str, int], bytes | Exception] | None = {} if args.log_output_dir else None
    pat_budget_listing_incomplete = False
    # Collection coverage (P3): failed repos (no run listing at all) and
    # truncated repos (partial listing) stay disjoint.
    coverage_failed: list[dict[str, str]] = []
    coverage_truncated: list[str] = []
    coverage_page_limit_reached = False
    # Live run payloads by (repository, run_id, run_attempt), references only,
    # for the slow-run jobs fetch: compute_run_metrics() re-derives
    # origin_trust from the payload, so recomputing from the live payload keeps
    # the row's trust result (and its slowest_step) intact.
    slow_jobs_live_runs: dict[tuple[str, int, int], dict[str, Any]] = {}

    # First budget read, before the per-run jobs/log phase.
    reserve_guard.refresh()
    for repo in repositories:
        repo_cache = cached_repositories.get(repo) if isinstance(cached_repositories, dict) else None
        if not isinstance(repo_cache, dict):
            repo_cache = {}

        effective_since = since_utc

        jobs_seen_set = _normalize_seen_set(repo_cache.get("jobs_seen_set"))
        cancelled_jobs_seen_set = _normalize_seen_set(repo_cache.get("cancelled_jobs_seen_set"))
        cancelled_failure_point_version = _to_int(repo_cache.get("cancelled_failure_point_version"), 0)
        terminal_step_failure_point_version = _to_int(repo_cache.get("terminal_step_failure_point_version"), 0)
        logs_seen_set = _normalize_seen_set(repo_cache.get("logs_seen_set"))
        jobs_seen_lookup = set(jobs_seen_set)
        cancelled_jobs_seen_lookup = set(cancelled_jobs_seen_set)
        cached_rows_by_run_id = _index_cached_rows(repo_cache.get("rows_snapshot"))
        cached_runs_snapshot = _normalize_runs_snapshot(repo_cache.get("runs_snapshot"))
        cached_etag = repo_cache.get("runs_etag")
        if not isinstance(cached_etag, str) or not cached_etag.strip():
            cached_etag = None

        budget_repo_incomplete = False
        # Drift-duplicate skipping can leave a page-limited listing up to a
        # page short of the cap; a single page cannot drift. --max-runs is exact.
        page_cap = min(1000, args.per_page * args.max_pages)
        page_snapshot_cap = max(1, page_cap - args.per_page) if args.max_pages > 1 else page_cap
        snapshot_cap = page_snapshot_cap
        if args.max_runs > 0:
            snapshot_cap = min(snapshot_cap, args.max_runs)
        try:
            if pat_budget_day_utc is not None:
                # The unfiltered created search can hit GitHub's 1,000-run
                # ceiling in a day. Split the two-day window by day and query
                # only the PAT_BUDGET_WORKFLOWS paths; dedupe boundaries.
                budget_window_edges = (effective_since, pat_budget_day_utc, pat_budget_day_utc + timedelta(days=1))
                budget_runs_by_id: dict[int, dict[str, Any]] = {}
                budget_listing_successes = 0
                for budget_workflow_file in PAT_BUDGET_WORKFLOWS:
                    for budget_window_start, budget_window_end in zip(budget_window_edges, budget_window_edges[1:]):
                        try:
                            budget_runs, budget_capped, budget_meta = list_runs_for_repo(
                                repo, since_utc=budget_window_start, until_utc=budget_window_end,
                                workflow_file=budget_workflow_file, per_page=args.per_page,
                                max_pages=args.max_pages, max_runs=args.max_runs, token=token,
                            )
                        except Exception as exc:  # noqa: BLE001
                            if "(HTTP 404)" in str(exc):
                                # Issue #11106: a workflow file this repository
                                # does not have (the ai-* consumer wrappers in
                                # the source repo, the internal-* ones in a
                                # consumer) has no runs; not an incomplete
                                # listing. It is not a success either, so a repo
                                # where every listing 404s still fails below.
                                continue
                            pat_budget_listing_incomplete = True
                            budget_repo_incomplete = True
                            errors.append({"repository": repo, "scope": "runs", "message": str(exc)})
                            continue
                        budget_listing_successes += 1
                        if budget_capped or budget_meta.get("page_limit_reached"):
                            budget_repo_incomplete = True
                        if budget_meta.get("page_limit_reached"):
                            coverage_page_limit_reached = True
                        pat_budget_listing_incomplete |= bool(budget_capped or budget_meta.get("page_limit_reached"))
                        for budget_run in budget_runs:
                            budget_runs_by_id[_to_int(budget_run.get("id"), 0)] = budget_run
                if budget_listing_successes == 0:
                    raise RuntimeError("PAT budget run listings unavailable")
                runs = list(budget_runs_by_id.values())
                capped = False
                run_meta = {}
            else:
                runs, capped, run_meta = list_runs_for_repo(
                    repo,
                    since_utc=effective_since,
                    per_page=args.per_page,
                    max_pages=args.max_pages,
                    max_runs=args.max_runs,
                    token=token,
                    etag=cached_etag,
                )
                used_cached_runs = bool(run_meta.get("not_modified"))
                if used_cached_runs:
                    # Issue #6637: snapshots cached before the origin fields
                    # were added lack "event"; reusing them would mark every
                    # trusted run origin_unknown for as long as the ETag
                    # matches. Refetch once without the ETag instead.
                    # P3: a snapshot that is big enough to have hit --max-runs
                    # or the page limit may be a partial listing cached before
                    # truncated ETags were dropped; a 304 carries no truncation
                    # flags, so refetch it to recompute coverage.
                    snapshot_may_be_partial = len(cached_runs_snapshot) >= snapshot_cap
                    if (
                        cached_runs_snapshot
                        and not snapshot_may_be_partial
                        and all("event" in item for item in cached_runs_snapshot)
                    ):
                        runs = [dict(item) for item in cached_runs_snapshot]
                    else:
                        runs, capped, run_meta = list_runs_for_repo(
                            repo,
                            since_utc=effective_since,
                            per_page=args.per_page,
                            max_pages=args.max_pages,
                            max_runs=args.max_runs,
                            token=token,
                            etag=None,
                        )
            successful_repo_queries += 1
            pat_budget_listing_incomplete |= bool(capped or run_meta.get("page_limit_reached"))
            if run_meta.get("page_limit_reached"):
                coverage_page_limit_reached = True
            repo_truncated = bool(capped or run_meta.get("page_limit_reached"))
            if budget_repo_incomplete:
                repo_truncated = True
            if repo_truncated and repo not in coverage_truncated:
                coverage_truncated.append(repo)
            if capped:
                errors.append(
                    {
                        "repository": repo,
                        "scope": "runs",
                        "message": f"Run collection stopped after max-runs={args.max_runs}",
                    }
                )
        except Exception as exc:  # noqa: BLE001
            pat_budget_listing_incomplete = True
            errors.append(
                {
                    "repository": repo,
                    "scope": "runs",
                    "message": str(exc),
                }
            )
            coverage_failed.append(
                {
                    "repository": repo,
                    "message": _sanitize_diagnostic_text(str(exc))[:COVERAGE_MESSAGE_MAX_CHARS],
                }
            )
            continue

        collected_rows_for_repo: list[dict[str, Any]] = []
        runs_snapshot_for_repo: list[dict[str, Any]] = []
        # True when a terminal-step backfill refetch failed in this repo; the
        # version marker then stays unchanged so the next run retries only the
        # rows still lacking terminal_step (the gate skips rows that have it).
        # Retries are bounded: a row leaves rows_snapshot with its run window.
        terminal_step_backfill_fetch_failed = False

        for run in runs:
            # Counts runs toward the periodic budget re-read; required
            # failure/cancelled jobs fetches are never gated.
            reserve_guard.tick()
            run_id = _to_int(run.get("id"), 0)
            run_attempt = max(1, _to_int(run.get("run_attempt"), 1))
            cache_key = _cache_run_key(run_id, run_attempt) if run_id > 0 else None
            if run_id > 0:
                runs_snapshot_for_repo.append(_run_snapshot_for_cache(run))
                slow_jobs_live_runs[(repo, run_id, run_attempt)] = run

            reused_row = cached_rows_by_run_id.get(cache_key) if cache_key is not None else None
            needs_cancelled_backfill = _cached_row_needs_cancelled_failure_point_backfill(
                run,
                reused_row,
                cancelled_jobs_seen_lookup,
                cancelled_failure_point_version,
            )
            # Cost: one jobs call (the same list_jobs_for_run endpoint below,
            # no new kind of gh call) per cached failure row with step_name
            # None, bounded by rows_snapshot. Cached rows are backfilled rather
            # than attributing new rows only because those stale rows are the
            # unattributed failures this change targets, and the extra calls
            # are a bounded one-pass cost. Once the version marker is stored,
            # only new rows are attributed. If a refetch fails, the marker is
            # held back and the rows still lacking terminal_step are retried
            # on later runs until they succeed or leave the lookback window.
            needs_terminal_step_backfill = _cached_row_needs_terminal_step_backfill(
                run,
                reused_row,
                terminal_step_failure_point_version,
            )
            if needs_terminal_step_backfill and terminal_step_backfill_fetch_failed:
                # Per-repo breaker: after one failed backfill refetch in this
                # run, reuse the remaining stale rows as cached (no more jobs
                # calls). The held-back marker retries them on a later run.
                needs_terminal_step_backfill = False
            if (
                run_id > 0
                and run_id in jobs_seen_lookup
                and isinstance(reused_row, dict)
                and not needs_cancelled_backfill
                and not needs_terminal_step_backfill
            ):
                row_copy = _ensure_run_diagnostics(dict(reused_row))
                if (run.get("conclusion") or "").lower() in {"failure", "cancelled"}:
                    row_copy["jobs_fetch_status"] = "cached"
                # Legacy cached rows lack the additive fields; re-validate a
                # cached class so a tampered cache value can only become None.
                row_copy["root_failure_class"] = _root_failure_class_from_value(
                    row_copy.get("root_failure_class")
                )
                # A cached failing_test that fails the allowlist is dropped
                # from a copy (workflow-optimization-2026-12-22 R4); the same
                # applies to failing_test_case (workflow-optimization-2026-12-24
                # R4, Refs #11982). The shared cached dict is never changed.
                reused_failure_point = row_copy.get("failure_point")
                if isinstance(reused_failure_point, dict):
                    invalid_failure_point_keys = set()
                    if (
                        "failing_test" in reused_failure_point
                        and _cached_ci_failing_test(reused_failure_point) is None
                    ):
                        invalid_failure_point_keys.add("failing_test")
                    if (
                        "failing_test_case" in reused_failure_point
                        and _cached_ci_failing_test_case(reused_failure_point) is None
                    ):
                        invalid_failure_point_keys.add("failing_test_case")
                    if invalid_failure_point_keys:
                        row_copy["failure_point"] = {
                            key: value
                            for key, value in reused_failure_point.items()
                            if key not in invalid_failure_point_keys
                        }
                row_copy["symptom_step"] = _symptom_step_from_row(row_copy)
                # Re-validate the cached additive telemetry keys the same way
                # the cached-log path does; drop them when nothing survives.
                reused_resolver_terminal = _cached_resolver_terminal(row_copy)
                if reused_resolver_terminal:
                    row_copy["resolver_terminal"] = reused_resolver_terminal
                else:
                    row_copy.pop("resolver_terminal", None)
                reused_ai_memory = _cached_ai_memory(row_copy)
                if reused_ai_memory is not None:
                    row_copy["ai_memory"] = reused_ai_memory
                else:
                    row_copy.pop("ai_memory", None)
                reused_validation_summary = _cached_validation_summary(row_copy)
                if reused_validation_summary is not None:
                    row_copy["validation_summary"] = reused_validation_summary
                else:
                    row_copy.pop("validation_summary", None)
                reused_validation_durations = _cached_validation_durations(row_copy)
                if reused_validation_durations is not None:
                    row_copy["validation_durations"] = reused_validation_durations
                else:
                    row_copy.pop("validation_durations", None)
                reused_engine_attempts = _cached_engine_attempts(row_copy)
                if reused_engine_attempts is not None:
                    row_copy["engine_attempts"] = reused_engine_attempts
                else:
                    row_copy.pop("engine_attempts", None)
                reused_claude_cost_by_step = _cached_claude_cost_by_step(row_copy)
                if reused_claude_cost_by_step is not None:
                    row_copy["claude_cost_by_step"] = reused_claude_cost_by_step
                else:
                    row_copy.pop("claude_cost_by_step", None)
                reused_implement_commit = _cached_implement_commit(row_copy)
                if reused_implement_commit is not None:
                    row_copy["implement_commit"] = reused_implement_commit
                else:
                    row_copy.pop("implement_commit", None)
                reused_auto_merge_wait = _cached_auto_merge_wait(row_copy)
                if reused_auto_merge_wait is not None:
                    row_copy["auto_merge_wait"] = reused_auto_merge_wait
                else:
                    row_copy.pop("auto_merge_wait", None)
                reused_merge_detect_result = _cached_merge_detect_result(row_copy)
                if reused_merge_detect_result is not None:
                    row_copy["merge_detect_result"] = reused_merge_detect_result
                else:
                    row_copy.pop("merge_detect_result", None)
                reused_plan_autopilot = _cached_plan_autopilot(row_copy)
                if reused_plan_autopilot is not None:
                    row_copy["plan_autopilot"] = reused_plan_autopilot
                else:
                    row_copy.pop("plan_autopilot", None)
                reused_integration_ref = _cached_integration_ref(row_copy)
                if reused_integration_ref is not None:
                    row_copy["integration_ref"] = reused_integration_ref
                else:
                    row_copy.pop("integration_ref", None)
                reused_slowest_step = _valid_cached_slowest_step(row_copy.get("slowest_step"))
                if reused_slowest_step is not None:
                    row_copy["slowest_step"] = reused_slowest_step
                else:
                    row_copy.pop("slowest_step", None)
                reused_heal_prompt = _cached_heal_prompt(row_copy)
                if reused_heal_prompt is not None:
                    row_copy["heal_prompt"] = reused_heal_prompt
                else:
                    row_copy.pop("heal_prompt", None)
                _copy_prepush_gate_timing_fields(row_copy, row_copy)
                # Re-stamp origin from the live run, never from the cached row,
                # so a fork row cached before #6637 cannot re-emit its excerpts.
                _stamp_run_origin(row_copy, run, repo)
                cached_log_data_available = (
                    _cached_log_excerpts(row_copy) is not None
                    and _cached_cost_telemetry(row_copy) is not None
                )
                if row_copy.get("origin_trust") != "trusted":
                    # Excluded: _stamp_run_origin already stripped the log data
                    # and set log_download_status=excluded_untrusted_origin.
                    pass
                elif cached_log_data_available:
                    row_copy["log_download_status"] = "cached"
                    _set_diagnostic_failure_reason(row_copy, "logs", None)
                elif row_copy.get("log_download_status") not in {
                    "missing_archive", "transient_failure", "empty_archive", "failure"
                }:
                    row_copy["log_download_status"] = "not_selected"
                    _set_diagnostic_failure_reason(row_copy, "logs", None)
                row_copy.pop("_success_sampled", None)
                run_rows.append(row_copy)
                collected_rows_for_repo.append(dict(row_copy))
                continue

            jobs: list[dict[str, Any]] = []
            jobs_fetch_status = "not_required"
            jobs_failure_reason: str | None = None
            if run_id > 0 and (run.get("conclusion") or "").lower() in {"failure", "cancelled"}:
                try:
                    jobs = list_jobs_for_run(
                        repo,
                        run_id,
                        per_page=args.per_page,
                        max_pages=args.max_pages,
                        token=token,
                    )
                except Exception as exc:  # noqa: BLE001
                    jobs_fetch_status = "failure"
                    jobs_failure_reason = _normalize_error_text(exc)
                    errors.append(
                        {
                            "repository": repo,
                            "run_id": str(run.get("id")),
                            "scope": "jobs",
                            "message": str(exc),
                        }
                    )
                else:
                    jobs_fetch_status = "success"
                    jobs_seen_set = _touch_seen_set(jobs_seen_set, run_id)
                    jobs_seen_lookup = set(jobs_seen_set)
                    if (run.get("conclusion") or "").lower() == "cancelled":
                        cancelled_jobs_seen_set = _touch_seen_set(cancelled_jobs_seen_set, run_id)
                        cancelled_jobs_seen_lookup = set(cancelled_jobs_seen_set)

            elif run_id > 0:
                jobs_seen_set = _touch_seen_set(jobs_seen_set, run_id)
                jobs_seen_lookup = set(jobs_seen_set)

            row = compute_run_metrics(
                repo,
                run,
                jobs,
                jobs_fetch_status=jobs_fetch_status,
                diagnostic_failure_reason=jobs_failure_reason,
            )
            if (
                needs_terminal_step_backfill
                and jobs_fetch_status == "failure"
                and isinstance(reused_row, dict)
                and isinstance(reused_row.get("failure_point"), dict)
            ):
                # The backfill refetch failed: keep the cached failure_point
                # rather than wiping its job_name. _stamp_run_origin below
                # still clears it for untrusted rows.
                row["failure_point"] = dict(reused_row["failure_point"])
                if _cached_ci_failing_test(row["failure_point"]) is None:
                    row["failure_point"].pop("failing_test", None)
                if _cached_ci_failing_test_case(row["failure_point"]) is None:
                    row["failure_point"].pop("failing_test_case", None)
                row["symptom_step"] = _symptom_step_from_failure_point(row["failure_point"])
                # The failed refetch built the row from no jobs; keep the
                # cached job-derived fields (kept for untrusted rows too).
                cached_job_conclusions = reused_row.get("observed_job_conclusions")
                if isinstance(cached_job_conclusions, list):
                    row["observed_job_conclusions"] = [v for v in cached_job_conclusions if isinstance(v, str)]
                for runner_wait_key in ("runner_wait_seconds_max", "runner_wait_seconds_sum"):
                    cached_wait = reused_row.get(runner_wait_key)
                    if isinstance(cached_wait, int) and not isinstance(cached_wait, bool) and cached_wait >= 0:
                        row[runner_wait_key] = cached_wait
                for runner_slot_key in ("runner_slot_seconds", "job_count"):
                    cached_slot = reused_row.get(runner_slot_key)
                    if isinstance(cached_slot, int) and not isinstance(cached_slot, bool) and cached_slot >= 0:
                        row[runner_slot_key] = cached_slot
                cached_slowest_step = _valid_cached_slowest_step(reused_row.get("slowest_step"))
                if cached_slowest_step is not None:
                    row["slowest_step"] = cached_slowest_step
                # Hold the version marker so a later run retries this row.
                terminal_step_backfill_fetch_failed = True
            if needs_terminal_step_backfill and isinstance(reused_row, dict):
                _carry_cached_log_fields_into_backfill_row(row, reused_row)
            _stamp_run_origin(row, run, repo)
            run_rows.append(row)
            collected_rows_for_repo.append(dict(row))

        # P3: never keep the ETag of a truncated listing. A later 304 would
        # restore the partial snapshot without its truncation flags, so the
        # coverage report would show the repo as complete; refetch instead.
        # A listing at or above the page-based cap would be refetched after
        # any 304, so its ETag would only add a wasted conditional request.
        # (A listing of --max-runs runs is already capped, so truncated.)
        # A PAT-budget run stores only the instrumented-workflow subset and
        # has no ETag of its own, so no ETag describes its snapshot.
        etag_unusable = repo_truncated or pat_budget_day_utc is not None or len(runs) >= page_snapshot_cap
        repo_cache_updated = {
            "runs_etag": None
            if etag_unusable
            else (run_meta.get("etag") if isinstance(run_meta.get("etag"), str) else cached_etag),
            "runs_window_start": _format_iso8601(effective_since),
            "jobs_seen_set": jobs_seen_set,
            "cancelled_jobs_seen_set": cancelled_jobs_seen_set,
            "cancelled_failure_point_version": max(
                cancelled_failure_point_version,
                WORKFLOW_LOG_CACHE_CANCELLED_FAILURE_POINT_VERSION,
            ),
            "terminal_step_failure_point_version": max(
                terminal_step_failure_point_version,
                WORKFLOW_LOG_CACHE_TERMINAL_STEP_FAILURE_POINT_VERSION,
            ),
            "logs_seen_set": logs_seen_set,
            "last_updated": _format_iso8601(datetime.now(timezone.utc)),
            "runs_snapshot": runs_snapshot_for_repo,
            "rows_snapshot": collected_rows_for_repo,
        }
        if terminal_step_backfill_fetch_failed:
            # Hold the marker back so the next run retries the failed rows. The
            # flag is only set when the backfill gate fired, which requires the
            # stored version to be below the constant (no valid marker stored),
            # and the schema requires >= 1, so the key is omitted.
            repo_cache_updated.pop("terminal_step_failure_point_version", None)
        cached_repositories[repo] = repo_cache_updated

    cache_payload["repositories"] = cached_repositories

    # wfopt-2026-12-28 S2: bounded post-pass, at most --slow-jobs-max extra
    # jobs calls per collection. PAT-budget mode keeps its documented API cost.
    slow_jobs_counts = {"fetched": 0, "failed": 0, "candidates": 0}
    if pat_budget_day_utc is not None:
        slow_jobs_reason = "pat_budget"
    elif args.slow_jobs_max == 0:
        slow_jobs_reason = "disabled"
    else:
        slow_jobs_reason = "ok"
        slow_jobs_counts = _fetch_jobs_for_slow_successful_runs(
            run_rows,
            slow_jobs_live_runs,
            max_count=args.slow_jobs_max,
            per_page=args.per_page,
            max_pages=args.max_pages,
            token=token,
            errors=errors,
            reserve_guard=reserve_guard,
        )
    print(
        f"COLLECT_SLOW_JOBS fetched={slow_jobs_counts['fetched']} failed={slow_jobs_counts['failed']} "
        f"max={args.slow_jobs_max} candidates={slow_jobs_counts['candidates']} reason={slow_jobs_reason}",
        file=sys.stderr,
    )

    run_rows_by_identity: dict[tuple[str, int], dict[str, Any]] = {
        _run_identity(row): row
        for row in run_rows
        if _to_int(row.get("run_id"), 0) > 0 and row.get("repository")
    }

    for run in select_notable_runs_for_logs(run_rows, args.max_log_runs, success_sample_rate=success_sample_rate):
        repository = str(run.get("repository") or "")
        run_id = _to_int(run.get("run_id"), 0)
        if not repository or run_id <= 0:
            continue

        repo_cache = cached_repositories.get(repository)
        if isinstance(repo_cache, dict):
            logs_seen_set = _normalize_seen_set(repo_cache.get("logs_seen_set"))
            logs_seen_lookup = set(logs_seen_set)
            cached_rows_by_run_id = _index_cached_rows(repo_cache.get("rows_snapshot"))
            cache_key = _cache_run_key(run_id, _to_int(run.get("run_attempt"), 1))
            if run_id in logs_seen_lookup or cache_key in cached_rows_by_run_id:
                cached_row = cached_rows_by_run_id.get(cache_key)
                cached_excerpts = _cached_log_excerpts(cached_row)
                cached_cost_telemetry = _cached_cost_telemetry(cached_row)
                if cached_excerpts is not None and cached_cost_telemetry is not None:
                    cached_root_failure_class = _root_failure_class_from_value(
                        cached_row.get("root_failure_class") if isinstance(cached_row, dict) else None
                    )
                    run["log_excerpts"] = cached_excerpts
                    run["cost_telemetry"] = cached_cost_telemetry
                    run["root_failure_class"] = cached_root_failure_class
                    # Older cached rows without reviewer_findings are not
                    # fetched again (Refs #10058); they simply carry no lines.
                    # The same holds for resolver_terminal (Refs #10290)
                    # and ai_memory (issue #10396).
                    cached_reviewer_findings = _cached_reviewer_findings(cached_row)
                    if cached_reviewer_findings:
                        run["reviewer_findings"] = cached_reviewer_findings
                    cached_resolver_terminal = _cached_resolver_terminal(cached_row)
                    if cached_resolver_terminal:
                        run["resolver_terminal"] = cached_resolver_terminal
                    cached_ai_memory = _cached_ai_memory(cached_row)
                    if cached_ai_memory is not None:
                        run["ai_memory"] = _copy_ai_memory(cached_ai_memory)
                    cached_validation_summary = _cached_validation_summary(cached_row)
                    if cached_validation_summary is not None:
                        run["validation_summary"] = dict(cached_validation_summary)
                    cached_validation_durations = _cached_validation_durations(cached_row)
                    if cached_validation_durations is not None:
                        run["validation_durations"] = _sanitized_validation_durations(cached_validation_durations)
                    cached_engine_attempts = _cached_engine_attempts(cached_row)
                    if cached_engine_attempts is not None:
                        run["engine_attempts"] = _sanitized_engine_attempts(cached_engine_attempts)
                    cached_claude_cost_by_step = _cached_claude_cost_by_step(cached_row)
                    if cached_claude_cost_by_step is not None:
                        run["claude_cost_by_step"] = _sanitized_claude_cost_by_step(cached_claude_cost_by_step)
                    cached_implement_commit = _cached_implement_commit(cached_row)
                    if cached_implement_commit is not None:
                        run["implement_commit"] = dict(cached_implement_commit)
                    cached_auto_merge_wait = _cached_auto_merge_wait(cached_row)
                    if cached_auto_merge_wait is not None:
                        run["auto_merge_wait"] = dict(cached_auto_merge_wait)
                    cached_merge_detect_result = _cached_merge_detect_result(cached_row)
                    if cached_merge_detect_result is not None:
                        run["merge_detect_result"] = dict(cached_merge_detect_result)
                    cached_plan_autopilot = _cached_plan_autopilot(cached_row)
                    if cached_plan_autopilot is not None:
                        run["plan_autopilot"] = dict(cached_plan_autopilot)
                    cached_integration_ref = _cached_integration_ref(cached_row)
                    if cached_integration_ref is not None:
                        run["integration_ref"] = dict(cached_integration_ref)
                    cached_heal_prompt = _cached_heal_prompt(cached_row)
                    if cached_heal_prompt is not None:
                        run["heal_prompt"] = dict(cached_heal_prompt)
                    cached_prepush_gate_timing = _cached_prepush_gate_timing(cached_row)
                    if cached_prepush_gate_timing is not None:
                        run.update(cached_prepush_gate_timing)
                    run["log_download_status"] = "cached"
                    _set_diagnostic_failure_reason(run, "logs", None)
                    identity = (repository, run_id)
                    canonical = run_rows_by_identity.get(identity)
                    if canonical is not None:
                        canonical["log_excerpts"] = cached_excerpts
                        canonical["cost_telemetry"] = cached_cost_telemetry
                        canonical["root_failure_class"] = cached_root_failure_class
                        if cached_reviewer_findings:
                            canonical["reviewer_findings"] = [dict(entry) for entry in cached_reviewer_findings]
                        if cached_resolver_terminal:
                            canonical["resolver_terminal"] = [dict(entry) for entry in cached_resolver_terminal]
                        if cached_ai_memory is not None:
                            canonical["ai_memory"] = _copy_ai_memory(cached_ai_memory)
                        if cached_validation_summary is not None:
                            canonical["validation_summary"] = dict(cached_validation_summary)
                        if cached_validation_durations is not None:
                            canonical["validation_durations"] = _sanitized_validation_durations(cached_validation_durations)
                        if cached_engine_attempts is not None:
                            canonical["engine_attempts"] = _sanitized_engine_attempts(cached_engine_attempts)
                        if cached_claude_cost_by_step is not None:
                            canonical["claude_cost_by_step"] = _sanitized_claude_cost_by_step(cached_claude_cost_by_step)
                        if cached_implement_commit is not None:
                            canonical["implement_commit"] = dict(cached_implement_commit)
                        if cached_auto_merge_wait is not None:
                            canonical["auto_merge_wait"] = dict(cached_auto_merge_wait)
                        if cached_merge_detect_result is not None:
                            canonical["merge_detect_result"] = dict(cached_merge_detect_result)
                        if cached_plan_autopilot is not None:
                            canonical["plan_autopilot"] = dict(cached_plan_autopilot)
                        if cached_integration_ref is not None:
                            canonical["integration_ref"] = dict(cached_integration_ref)
                        if cached_heal_prompt is not None:
                            canonical["heal_prompt"] = dict(cached_heal_prompt)
                        if cached_prepush_gate_timing is not None:
                            canonical.update(cached_prepush_gate_timing)
                        canonical["log_download_status"] = "cached"
                        _set_diagnostic_failure_reason(canonical, "logs", None)
                    continue

        # Tick first so a periodic re-read's fresh balance gates this run.
        reserve_guard.tick()
        if run.get("_success_sampled"):
            if reserve_guard.below_reserve():
                # Optional sampled-success download skipped under the PAT
                # reserve floor; not added to logs_seen_set, so a later
                # collection selects and fetches it again.
                run["log_download_status"] = JOBS_FETCH_STATUS_SKIPPED_BUDGET_RESERVE
                _set_diagnostic_failure_reason(run, "logs", None)
                skipped_canonical = run_rows_by_identity.get((repository, run_id))
                if skipped_canonical is not None:
                    skipped_canonical["log_download_status"] = JOBS_FETCH_STATUS_SKIPPED_BUDGET_RESERVE
                    _set_diagnostic_failure_reason(skipped_canonical, "logs", None)
                continue
        try:
            payload = _fetch_run_log_archive(repository, run_id, token=token, cache=log_archive_cache)
            full_logs = _extract_full_logs_with_diagnostics(run, payload)
            log_excerpts = build_log_excerpts_from_full_logs(full_logs) if full_logs else []
            if full_logs:
                _apply_cost_telemetry_from_full_logs(run, full_logs)
                _apply_root_failure_class_from_full_logs(run, full_logs)
                _apply_ci_failing_test_from_full_logs(run, full_logs)
                _apply_reviewer_findings_from_full_logs(run, full_logs)
                _apply_resolver_terminal_from_full_logs(run, full_logs)
                _apply_ai_memory_from_full_logs(run, full_logs)
                _apply_validation_summary_from_full_logs(run, full_logs)
                _apply_validation_durations_from_full_logs(run, full_logs)
                _apply_engine_attempts_from_full_logs(run, full_logs)
                _apply_claude_cost_by_step_from_full_logs(run, full_logs)
                _apply_implement_commit_from_full_logs(run, full_logs)
                _apply_auto_merge_wait_from_full_logs(run, full_logs)
                _apply_merge_detect_result_from_full_logs(run, full_logs)
                _apply_plan_autopilot_from_full_logs(run, full_logs)
                _apply_integration_ref_from_full_logs(run, full_logs)
                _apply_heal_prompt_from_full_logs(run, full_logs)
                _apply_prepush_gate_timing_from_full_logs(run, full_logs)
                run["log_excerpts"] = log_excerpts
            else:
                run.pop("log_excerpts", None)
                run.pop("cost_telemetry", None)
                run.pop("reviewer_findings", None)
                run.pop("resolver_terminal", None)
                run.pop("ai_memory", None)
                run.pop("validation_summary", None)
                run.pop("validation_durations", None)
                run.pop("engine_attempts", None)
                run.pop("claude_cost_by_step", None)
                run.pop("implement_commit", None)
                run.pop("auto_merge_wait", None)
                run.pop("merge_detect_result", None)
                run.pop("plan_autopilot", None)
                run.pop("integration_ref", None)
                run.pop("heal_prompt", None)
                for prepush_timing_field in PREPUSH_GATE_TIMING_RUN_FIELDS:
                    run.pop(prepush_timing_field, None)
            identity = (repository, run_id)
            canonical = run_rows_by_identity.get(identity)
            if canonical is not None:
                canonical["log_download_status"] = run["log_download_status"]
                canonical["diagnostic_failure_reason"] = run["diagnostic_failure_reason"]
                if full_logs:
                    canonical["log_excerpts"] = log_excerpts
                else:
                    canonical.pop("log_excerpts", None)
                    canonical.pop("cost_telemetry", None)
                if "cost_telemetry" in run:
                    canonical["cost_telemetry"] = dict(run["cost_telemetry"])
                if "root_failure_class" in run:
                    canonical["root_failure_class"] = run["root_failure_class"]
                if "reviewer_findings" in run:
                    canonical["reviewer_findings"] = [dict(entry) for entry in run["reviewer_findings"]]
                else:
                    canonical.pop("reviewer_findings", None)
                if "resolver_terminal" in run:
                    canonical["resolver_terminal"] = [dict(entry) for entry in run["resolver_terminal"]]
                else:
                    canonical.pop("resolver_terminal", None)
                if "ai_memory" in run:
                    canonical["ai_memory"] = _copy_ai_memory(run["ai_memory"])
                else:
                    canonical.pop("ai_memory", None)
                if "validation_summary" in run:
                    canonical["validation_summary"] = dict(run["validation_summary"])
                else:
                    canonical.pop("validation_summary", None)
                synced_validation_durations = _sanitized_validation_durations(run.get("validation_durations"))
                if synced_validation_durations is not None:
                    canonical["validation_durations"] = synced_validation_durations
                else:
                    canonical.pop("validation_durations", None)
                if "engine_attempts" in run:
                    canonical["engine_attempts"] = _sanitized_engine_attempts(run["engine_attempts"])
                else:
                    canonical.pop("engine_attempts", None)
                synced_claude_cost_by_step = _sanitized_claude_cost_by_step(run.get("claude_cost_by_step"))
                if synced_claude_cost_by_step is not None:
                    canonical["claude_cost_by_step"] = synced_claude_cost_by_step
                else:
                    canonical.pop("claude_cost_by_step", None)
                if "implement_commit" in run:
                    canonical["implement_commit"] = dict(run["implement_commit"])
                else:
                    canonical.pop("implement_commit", None)
                for log_signal_key in ("auto_merge_wait", "merge_detect_result", "plan_autopilot", "integration_ref"):
                    if log_signal_key in run:
                        canonical[log_signal_key] = dict(run[log_signal_key])
                    else:
                        canonical.pop(log_signal_key, None)
                if "heal_prompt" in run:
                    canonical["heal_prompt"] = dict(run["heal_prompt"])
                else:
                    canonical.pop("heal_prompt", None)
                _copy_prepush_gate_timing_fields(run, canonical)

            if isinstance(repo_cache, dict) and run["log_download_status"] == "success":
                logs_seen_set = _touch_seen_set(_normalize_seen_set(repo_cache.get("logs_seen_set")), run_id)
                repo_cache["logs_seen_set"] = logs_seen_set
                rows_snapshot = _normalize_runs_snapshot(repo_cache.get("rows_snapshot"))
                updated_rows: list[dict[str, Any]] = []
                replaced = False
                for row in rows_snapshot:
                    if _cache_run_key(_to_int(row.get("run_id"), 0), _to_int(row.get("run_attempt"), 1)) == cache_key:
                        merged_row = dict(row)
                        merged_row["run_attempt"] = _to_int(run.get("run_attempt"), 1)
                        merged_row["log_excerpts"] = log_excerpts
                        if "cost_telemetry" in run:
                            merged_row["cost_telemetry"] = dict(run["cost_telemetry"])
                        merged_row["root_failure_class"] = run.get("root_failure_class")
                        if "reviewer_findings" in run:
                            merged_row["reviewer_findings"] = [dict(entry) for entry in run["reviewer_findings"]]
                        else:
                            merged_row.pop("reviewer_findings", None)
                        if "resolver_terminal" in run:
                            merged_row["resolver_terminal"] = [dict(entry) for entry in run["resolver_terminal"]]
                        else:
                            merged_row.pop("resolver_terminal", None)
                        if "ai_memory" in run:
                            merged_row["ai_memory"] = _copy_ai_memory(run["ai_memory"])
                        else:
                            merged_row.pop("ai_memory", None)
                        if "validation_summary" in run:
                            merged_row["validation_summary"] = dict(run["validation_summary"])
                        else:
                            merged_row.pop("validation_summary", None)
                        merged_validation_durations = _sanitized_validation_durations(run.get("validation_durations"))
                        if merged_validation_durations is not None:
                            merged_row["validation_durations"] = merged_validation_durations
                        else:
                            merged_row.pop("validation_durations", None)
                        if "engine_attempts" in run:
                            merged_row["engine_attempts"] = _sanitized_engine_attempts(run["engine_attempts"])
                        else:
                            merged_row.pop("engine_attempts", None)
                        merged_claude_cost_by_step = _sanitized_claude_cost_by_step(run.get("claude_cost_by_step"))
                        if merged_claude_cost_by_step is not None:
                            merged_row["claude_cost_by_step"] = merged_claude_cost_by_step
                        else:
                            merged_row.pop("claude_cost_by_step", None)
                        if "implement_commit" in run:
                            merged_row["implement_commit"] = dict(run["implement_commit"])
                        else:
                            merged_row.pop("implement_commit", None)
                        for merged_signal_key in ("auto_merge_wait", "merge_detect_result", "plan_autopilot", "integration_ref"):
                            if merged_signal_key in run:
                                merged_row[merged_signal_key] = dict(run[merged_signal_key])
                            else:
                                merged_row.pop(merged_signal_key, None)
                        if "heal_prompt" in run:
                            merged_row["heal_prompt"] = dict(run["heal_prompt"])
                        else:
                            merged_row.pop("heal_prompt", None)
                        _copy_prepush_gate_timing_fields(run, merged_row)
                        updated_rows.append(merged_row)
                        replaced = True
                    else:
                        updated_rows.append(dict(row))
                if not replaced:
                    fallback_row = dict(run)
                    fallback_row.pop("_success_sampled", None)
                    updated_rows.append(fallback_row)
                repo_cache["rows_snapshot"] = updated_rows
                repo_cache["last_updated"] = _format_iso8601(datetime.now(timezone.utc))
        except Exception as exc:  # noqa: BLE001
            _apply_log_download_exception(run, exc)
            canonical = run_rows_by_identity.get((repository, run_id))
            if canonical is not None:
                canonical["log_download_status"] = run["log_download_status"]
                canonical["diagnostic_failure_reason"] = run["diagnostic_failure_reason"]
            _append_log_error(errors, repository, run_id, exc)

    # Refs #12631: slowest_step can arrive after the log pass (slow-run jobs
    # fetch), so the unattributed seconds are recomputed once for every row.
    for unattributed_row in run_rows:
        _apply_slowest_step_unattributed(unattributed_row)
    run_rows.sort(key=lambda item: (item.get("created_at") or ""), reverse=True)
    if pat_budget_day_utc is not None:
        budget_report = build_pat_budget_report(
            run_rows, pat_budget_day_utc, token, log_archive_cache,
            incomplete_listing=pat_budget_listing_incomplete,
            reserve_guard=reserve_guard,
        )
        Path(args.pat_budget_output).write_text(budget_report, encoding="utf-8")
    if args.log_output_dir:
        try:
            export_categorized_logs(
                Path(args.log_output_dir),
                run_rows,
                max_log_runs=args.max_log_runs,
                token=token,
                errors=errors,
                log_archive_cache=log_archive_cache,
                reserve_guard=reserve_guard,
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(
                {
                    "repository": "",
                    "run_id": "",
                    "scope": "log_export",
                    "message": str(exc),
                }
            )

    _sync_run_rows_to_cache(cached_repositories, run_rows)
    _cache_write_context(
        repo_root=repo_root,
        memory_branch=memory_branch,
        memory_root_relative=memory_root_relative,
        push_retries=push_retries,
        payload=cache_payload,
    )

    errors = _dedupe_errors(errors)
    report = build_report(
        repositories,
        run_rows,
        errors,
        success_sample_rate=success_sample_rate,
        coverage={
            "repositories_requested": list(dict.fromkeys(repositories)),
            "repositories_failed": coverage_failed,
            "repositories_truncated": coverage_truncated,
            "page_limit_reached": coverage_page_limit_reached,
        },
    )
    _write_json_atomic(Path(args.output), report)
    if args.log_output_dir:
        _write_json_atomic(Path(args.log_output_dir) / "summary.json", report)

    if successful_repo_queries == 0 and errors:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
