#!/usr/bin/env python3
"""Prepare aggregated workflow telemetry context for the Codex analysis pass.

Reads `workflow_log_report.json` produced by `scripts/collect_workflow_logs.py`,
computes per-repo / per-workflow-family aggregates plus capped quick-index
lists of failing/slow/recent runs, and writes `analysis_context.json` beside
the resolved output markdown path: when `--output <report.md>` is provided,
the JSON lands at `dirname(<report.md>)/analysis_context.json`; otherwise the
markdown path is derived from `--output-dir` (default `analysis/`) and the
JSON sits in that directory. The Codex pass in
`.github/workflows/workflow-log-analysis.yml` then consumes that JSON as a
quick index; full untruncated logs are read by Codex directly from the
`workflow-log-output` artifact (see `--log-output-dir` in the collector).
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

try:
	from cost_audit import (
		aggregate_run_cost_telemetry,
		sanitize_semble_fallback_reasons,
		sanitize_semble_fallback_targets,
		sanitize_semble_bootstrap_failed_stages,
		sanitize_semble_bootstrap_install_details,
	)
except ModuleNotFoundError:
	from scripts.cost_audit import (
		aggregate_run_cost_telemetry,
		sanitize_semble_fallback_reasons,
		sanitize_semble_fallback_targets,
		sanitize_semble_bootstrap_failed_stages,
		sanitize_semble_bootstrap_install_details,
	)

DEFAULT_OUTPUT_DIR = "analysis"
DEFAULT_INPUT_FILE = "workflow_log_report.json"

# Quick-index list caps. Codex reads the full per-run logs from the
# workflow-log-output artifact, so these only need to be wide enough to give
# the model a per-run summary index.
RUN_LIST_CAP = 100
ERRORS_CAP = 250

# Bound for the collector's per-run diagnostic status strings copied into each
# normalized run view. Matches the collector's own
# DIAGNOSTIC_FAILURE_REASON_MAX_CHARS (512) so values it already bounded pass
# through unchanged; anything longer is truncated before it reaches the
# Codex prompt context.
RUN_DIAGNOSTIC_FIELD_MAX_CHARS = 512
# Mirrors SLOWEST_STEP_NAME_MAX_CHARS in scripts/collect_workflow_logs.py
# (parity test in tests/test_analyze_workflow_logs.py; wfopt-2026-12-24 S1).
SLOWEST_STEP_NAME_MAX_CHARS = 256
# Mirrors CLAUDE_COST_BY_STEP_MAX_STEPS in scripts/collect_workflow_logs.py
# (parity test in tests/test_analyze_workflow_logs.py;
# workflow-optimization-2026-12-30 C1, Refs #12635).
CLAUDE_COST_BY_STEP_MAX_STEPS = 5
# Per-reviewer finding counts parsed by the collector from REVIEWER_FINDINGS
# lines (Refs #10058). Names keep the collector's character set.
REVIEWER_FINDINGS_NAME_RE = re.compile(r"^[A-Za-z0-9_./:-]{1,160}$")
# workflow-optimization-2026-12-22 R4: mirror the collector's
# ROOT_FAILURE_CLASS_RE and CI_FAILING_TEST_PATH_RE (always used with
# fullmatch). A parity test in tests/test_analyze_workflow_logs.py keeps the
# pattern strings equal; the analyzer re-validates because collector_report
# may be a hand-edited or stale file.
ROOT_FAILURE_CLASS_VIEW_RE = re.compile(r"[a-z0-9_]{1,64}")
FAILING_TEST_PATH_VIEW_RE = re.compile(r"tests/[A-Za-z0-9_/]{1,120}\.py")
# workflow-optimization-2026-12-24 R4 (Refs #11982): mirrors the collector's
# CI_FAILING_TEST_CASE_RE (always used with fullmatch; same parity test).
FAILING_TEST_CASE_VIEW_RE = re.compile(r"[A-Za-z0-9_]{1,120}")
REVIEWER_FINDINGS_MAX_PER_RUN = 64
REVIEWER_FINDINGS_COUNT_KEYS = ("raised", "lone", "lone_rejected", "lone_accepted", "shared")
# Mirrors RESOLVER_TERMINAL_MAX_PER_RUN in scripts/collect_workflow_logs.py.
# Not imported: there is no circular import, but importing the collector would
# load that large module and its ai_memory_lib / cost_audit imports at analyzer
# startup just for one integer. A parity test in
# tests/test_analyze_workflow_logs.py keeps the two values equal (Refs #11161).
RESOLVER_TERMINAL_MAX_PER_RUN = 16
# Mirrors ENGINE_ATTEMPTS_MAX_KEYS in scripts/collect_workflow_logs.py (same
# reason as above; parity test in tests/test_analyze_workflow_logs.py,
# Refs #11324).
ENGINE_ATTEMPTS_MAX_KEYS = 16
# Mirrors IMPLEMENT_COMMIT_EXIT_CODE_MAX in scripts/collect_workflow_logs.py
# (same reason as above; parity test in tests/test_analyze_workflow_logs.py,
# Refs #11324).
IMPLEMENT_COMMIT_EXIT_CODE_MAX = 255
# Mirror AUTO_MERGE_WAIT_WAITED_S_MAX, MERGE_DETECT_RESULT_RC_MAX and
# MERGE_DETECT_RESULT_LINE_MAX in scripts/collect_workflow_logs.py (same
# reason as above; parity test in tests/test_analyze_workflow_logs.py,
# Refs #12628).
AUTO_MERGE_WAIT_WAITED_S_MAX = 86400
MERGE_DETECT_RESULT_RC_MAX = 255
MERGE_DETECT_RESULT_LINE_MAX = 100000
# Mirror HEAL_PROMPT_BYTES_MAX and HEAL_PROMPT_RUNS_MAX in
# scripts/collect_workflow_logs.py (same reason as above; parity test in
# tests/test_analyze_workflow_logs.py, workflow-optimization-2026-12-23-3 C1,
# Refs #11898).
HEAL_PROMPT_BYTES_MAX = 999_999_999_999
HEAL_PROMPT_RUNS_MAX = 9999
# Mirrors PREPUSH_GATE_TIMING_SECS_MAX in scripts/collect_workflow_logs.py
# (same reason as above; parity test in tests/test_analyze_workflow_logs.py,
# Refs #12731).
PREPUSH_GATE_TIMING_SECS_MAX = 86400
# Mirrors VALIDATION_DURATIONS_PHASE_MAX_KEYS in scripts/collect_workflow_logs.py
# (same reason as above; parity test in tests/test_analyze_workflow_logs.py,
# Refs #12583).
VALIDATION_DURATIONS_PHASE_MAX_KEYS = 16
# Mirror VALIDATION_DURATIONS_SECS_MAX, VALIDATION_DURATIONS_PCT_MAX and
# VALIDATION_DURATIONS_PHASE_NAME in scripts/collect_workflow_logs.py.
VALIDATION_DURATIONS_SECS_MAX = 10**7
VALIDATION_DURATIONS_PCT_MAX = 10**4
VALIDATION_DURATIONS_PHASE_NAME = re.compile(r"[a-z_]{1,40}")
RUN_DIAGNOSTIC_STATUS_FIELDS = (
	"log_download_status",
	"jobs_fetch_status",
	"diagnostic_failure_reason",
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


def _to_int(value: Any, default: int = 0) -> int:
	try:
		return int(value)
	except (TypeError, ValueError):
		return default


def _run_duration_known(run: dict[str, Any]) -> bool | None:
	"""Return whether a run row's duration is backed by real timestamps.

	* None  -> the row carries neither `run_started_at` nor `updated_at`
	(legacy run_metrics.json shape); callers omit `duration_known`.
	* True  -> both are non-empty strings that parse as ISO-8601.
	* False -> otherwise (missing, null, empty, non-string or unparseable).
	The collector sets `duration_seconds = 0` whenever either timestamp
	fails to parse, so an unparseable value counts as unknown too.
	"""
	if "run_started_at" not in run and "updated_at" not in run:
		return None
	for key in ("run_started_at", "updated_at"):
		value = run.get(key)
		if not isinstance(value, str) or not value.strip():
			return False
		if _parse_iso8601(value) is None:
			return False
	return True


def _percentile(values: list[int], pct: int) -> float:
	if not values:
		return 0.0
	sorted_values = sorted(values)
	if len(sorted_values) == 1:
		return float(sorted_values[0])
	rank = max(0.0, min(1.0, pct / 100.0)) * (len(sorted_values) - 1)
	lower = int(rank)
	upper = min(lower + 1, len(sorted_values) - 1)
	weight = rank - lower
	return float(sorted_values[lower] * (1.0 - weight) + sorted_values[upper] * weight)


def _load_json_file(path: Path) -> Any:
	try:
		return json.loads(path.read_text(encoding="utf-8"))
	except FileNotFoundError as exc:
		raise ValueError(f"input file not found: {path}") from exc
	except UnicodeDecodeError as exc:
		raise ValueError(f"invalid UTF-8 in {path}: {exc}") from exc
	except OSError as exc:
		raise ValueError(f"unable to read input file {path}: {exc}") from exc
	except json.JSONDecodeError as exc:
		raise ValueError(f"invalid JSON in {path}: {exc}") from exc


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(
		description="Prepare workflow telemetry context for the Codex log analysis pass."
	)
	input_group = parser.add_mutually_exclusive_group(required=False)
	input_group.add_argument(
		"--input",
		help="Path to input JSON payload (collector report or combined analysis bundle).",
	)
	input_group.add_argument(
		"--data-dir",
		default=".",
		help="Directory containing workflow_log_report.json or run_metrics.json + summary_stats.json.",
	)
	output_group = parser.add_mutually_exclusive_group(required=False)
	output_group.add_argument(
		"--output",
		help="Exact output markdown path. If omitted, a dated filename is generated.",
	)
	output_group.add_argument(
		"--output-dir",
		default=DEFAULT_OUTPUT_DIR,
		help="Output directory used to derive the analysis_context.json sibling path.",
	)
	# `--codex-mode` is retained as a no-op alias for backward compatibility
	# with callers that still pass it; the analyzer always emits
	# `analysis_context.json` for the Codex pass to consume.
	parser.add_argument(
		"--codex-mode",
		action="store_true",
		help="Deprecated no-op flag; analyzer always emits analysis_context.json.",
	)
	return parser


def load_input_data(args: argparse.Namespace) -> dict[str, Any]:
	source_files: list[str] = []
	collector_report: dict[str, Any] | None = None
	run_metrics: list[dict[str, Any]] | None = None
	summary_stats: dict[str, Any] | None = None

	if args.input:
		payload_path = Path(args.input)
		raw = _load_json_file(payload_path)
		source_files.append(str(payload_path))
		if isinstance(raw, dict) and isinstance(raw.get("runs"), list):
			collector_report = raw
		elif isinstance(raw, dict):
			run_metrics_value = raw.get("run_metrics")
			if isinstance(run_metrics_value, list):
				run_metrics = [item for item in run_metrics_value if isinstance(item, dict)]
			summary_value = raw.get("summary_stats")
			if isinstance(summary_value, dict):
				summary_stats = summary_value
		elif isinstance(raw, list):
			run_metrics = [item for item in raw if isinstance(item, dict)]
		else:
			raise ValueError("unsupported input payload type; expected JSON object or array")
	else:
		data_dir = Path(args.data_dir)
		if not data_dir.exists() or not data_dir.is_dir():
			raise ValueError(f"data directory not found: {data_dir}")

		collector_path = data_dir / DEFAULT_INPUT_FILE
		if collector_path.exists():
			raw_collector = _load_json_file(collector_path)
			if not isinstance(raw_collector, dict):
				raise ValueError(f"expected JSON object in {collector_path}")
			collector_report = raw_collector
			source_files.append(str(collector_path))

		run_metrics_path = data_dir / "run_metrics.json"
		if run_metrics_path.exists():
			raw_run_metrics = _load_json_file(run_metrics_path)
			if not isinstance(raw_run_metrics, list):
				raise ValueError(f"expected JSON array in {run_metrics_path}")
			run_metrics = [item for item in raw_run_metrics if isinstance(item, dict)]
			source_files.append(str(run_metrics_path))

		summary_path = data_dir / "summary_stats.json"
		if summary_path.exists():
			raw_summary = _load_json_file(summary_path)
			if not isinstance(raw_summary, dict):
				raise ValueError(f"expected JSON object in {summary_path}")
			summary_stats = raw_summary
			source_files.append(str(summary_path))

	if collector_report is None and run_metrics is None and summary_stats is None:
		raise ValueError(
			"no input data found; provide --input or --data-dir with workflow_log_report.json "
			"or run_metrics.json + summary_stats.json"
		)

	return {
		"source_files": source_files,
		"collector_report": collector_report,
		"run_metrics": run_metrics,
		"summary_stats": summary_stats,
	}


def _normalized_run_view(run: dict[str, Any]) -> dict[str, Any]:
	view: dict[str, Any] = {
		"repository": run.get("repository"),
		"run_id": run.get("run_id") or run.get("id"),
		"workflow_name": run.get("workflow_name") or run.get("workflow"),
		"workflow_family": run.get("workflow_family") or run.get("phase") or "unknown",
		"conclusion": run.get("conclusion") or "unknown",
		"duration_seconds": _to_int(run.get("duration_seconds"), 0),
		"run_attempt": _to_int(run.get("run_attempt"), 1),
		"retries": _to_int(run.get("retries"), 0),
		"created_at": run.get("created_at"),
		"failure_point": run.get("failure_point") or {},
	}
	# workflow-optimization-2026-12-22 R4: pass the collector's
	# failure_point.failing_test and root_failure_class through only when
	# they still match the collector's allowlists.
	failure_point = run.get("failure_point")
	if isinstance(failure_point, dict):
		failure_point_view = dict(failure_point)
		if "failing_test" in failure_point_view:
			failing_test = failure_point_view["failing_test"]
			if not (isinstance(failing_test, str) and FAILING_TEST_PATH_VIEW_RE.fullmatch(failing_test)):
				failure_point_view.pop("failing_test")
		# workflow-optimization-2026-12-24 R4 (Refs #11982): the same
		# validate-or-drop rule for failure_point.failing_test_case.
		if "failing_test_case" in failure_point_view:
			failing_test_case = failure_point_view["failing_test_case"]
			if not (isinstance(failing_test_case, str) and FAILING_TEST_CASE_VIEW_RE.fullmatch(failing_test_case)):
				failure_point_view.pop("failing_test_case")
		view["failure_point"] = failure_point_view
	root_failure_class = run.get("root_failure_class")
	if isinstance(root_failure_class, str) and ROOT_FAILURE_CLASS_VIEW_RE.fullmatch(root_failure_class):
		view["root_failure_class"] = root_failure_class
	# `log_summary` is populated by scripts/summarize_unselected_runs.py for
	# runs outside the collector's deep-dive top-15. Carry it through so the
	# Codex analysis pass can cite signals from coverage-widened runs.
	log_summary = run.get("log_summary")
	if isinstance(log_summary, str) and log_summary.strip():
		view["log_summary"] = log_summary
	cost_telemetry = run.get("cost_telemetry")
	if isinstance(cost_telemetry, dict) and cost_telemetry:
		cost_telemetry_view = dict(cost_telemetry)
		# Cached collector rows are untrusted (_cached_cost_telemetry in
		# scripts/collect_workflow_logs.py copies them as they are), so the
		# per-reason fallback counts are re-sanitized; an empty result is dropped.
		# serena_fallback_reasons has the same shape and origin, so the same
		# key/count rules apply to it. semble_fallback_causes (per-cause counts
		# of runtime binary-unavailable Semble fallbacks) has the same shape and
		# origin too.
		for reason_map_key in ("semble_fallback_reasons", "serena_fallback_reasons", "semble_fallback_causes"):
			if reason_map_key not in cost_telemetry_view:
				continue
			sanitized_semble_reasons = sanitize_semble_fallback_reasons(
				cost_telemetry_view[reason_map_key]
			)
			if sanitized_semble_reasons:
				cost_telemetry_view[reason_map_key] = sanitized_semble_reasons
			else:
				cost_telemetry_view.pop(reason_map_key, None)
		# semble_fallback_targets ({target: runtime fallback count}) comes from
		# the same untrusted cached rows; re-sanitize it with the target-slug
		# rules and drop it when nothing valid is left.
		if "semble_fallback_targets" in cost_telemetry_view:
			sanitized_semble_targets = sanitize_semble_fallback_targets(
				cost_telemetry_view["semble_fallback_targets"]
			)
			if sanitized_semble_targets:
				cost_telemetry_view["semble_fallback_targets"] = sanitized_semble_targets
			else:
				cost_telemetry_view.pop("semble_fallback_targets", None)
		# semble_bootstrap_failed_stages ({stage: lazy-bootstrap failure count})
		# comes from the same untrusted cached rows; keep only allowlisted stage
		# tokens and drop it when nothing valid is left.
		if "semble_bootstrap_failed_stages" in cost_telemetry_view:
			sanitized_semble_failed_stages = sanitize_semble_bootstrap_failed_stages(
				cost_telemetry_view["semble_bootstrap_failed_stages"]
			)
			if sanitized_semble_failed_stages:
				cost_telemetry_view["semble_bootstrap_failed_stages"] = sanitized_semble_failed_stages
			else:
				cost_telemetry_view.pop("semble_bootstrap_failed_stages", None)
		# semble_bootstrap_install_details ({install_detail token: count}) comes
		# from the same untrusted cached rows; keep only allowlisted tokens and
		# drop it when nothing valid is left.
		if "semble_bootstrap_install_details" in cost_telemetry_view:
			sanitized_semble_install_details = sanitize_semble_bootstrap_install_details(
				cost_telemetry_view["semble_bootstrap_install_details"]
			)
			if sanitized_semble_install_details:
				cost_telemetry_view["semble_bootstrap_install_details"] = sanitized_semble_install_details
			else:
				cost_telemetry_view.pop("semble_bootstrap_install_details", None)
		view["cost_telemetry"] = cost_telemetry_view
	reviewer_findings = run.get("reviewer_findings")
	if isinstance(reviewer_findings, list) and reviewer_findings:
		view["reviewer_findings"] = [
			dict(entry) for entry in reviewer_findings[:REVIEWER_FINDINGS_MAX_PER_RUN] if isinstance(entry, dict)
		]
	# R2/M1 in analysis/workflow-optimization-2026-12-11.md (Refs #11161): the
	# collector already sanitizes and bounds both keys
	# (_sanitized_resolver_terminal_entry, _copy_ai_memory); pass them through
	# so resolver exit_class / fp_tier and AI memory telemetry reach the report.
	resolver_terminal = run.get("resolver_terminal")
	if isinstance(resolver_terminal, list) and resolver_terminal:
		# Keep the key out when no entry is a dict (malformed input).
		resolver_terminal_entries = [
			dict(entry) for entry in resolver_terminal[:RESOLVER_TERMINAL_MAX_PER_RUN] if isinstance(entry, dict)
		]
		if resolver_terminal_entries:
			view["resolver_terminal"] = resolver_terminal_entries
	ai_memory_summary = run.get("ai_memory")
	if isinstance(ai_memory_summary, dict) and ai_memory_summary:
		view["ai_memory"] = dict(ai_memory_summary)
	# Refs #11197: the collector rebuilds validation_summary from allowlisted
	# tokens only (_sanitized_validation_summary); pass a fresh copy through,
	# keeping only the collector's five keys so a hand-edited or stale
	# collector_report cannot carry extra free text into the view.
	validation_summary = run.get("validation_summary")
	if isinstance(validation_summary, dict) and validation_summary:
		validation_summary_view = {
			key: validation_summary[key]
			for key in ("status", "raw_status", "cycle", "self_heal_attempt", "fix_issues")
			if key in validation_summary
		}
		if validation_summary_view:
			view["validation_summary"] = validation_summary_view
	# S1 in analysis/workflow-optimization-2026-12-23.md (Refs #12583): the
	# collector rebuilds validation_durations from allowlisted tokens and
	# bounded ints (_sanitized_validation_durations); pass a fresh copy through
	# holding only phase_secs ([a-z_]{1,40} -> int, bool rejected, at most
	# VALIDATION_DURATIONS_PHASE_MAX_KEYS entries), total_secs, deadline_secs
	# and deadline_used_pct (real ints within the collector's bounds), so a hand-edited or stale
	# collector_report cannot carry other values or keys into the view.
	validation_durations = run.get("validation_durations")
	if isinstance(validation_durations, dict) and validation_durations:
		validation_durations_view: dict[str, Any] = {}
		phase_secs = validation_durations.get("phase_secs")
		if isinstance(phase_secs, dict) and phase_secs:
			phase_secs_pairs = [
				(phase_name, phase_seconds) for phase_name, phase_seconds in phase_secs.items()
				if isinstance(phase_name, str) and VALIDATION_DURATIONS_PHASE_NAME.fullmatch(phase_name)
				and type(phase_seconds) is int and 0 <= phase_seconds <= VALIDATION_DURATIONS_SECS_MAX
			]
			if phase_secs_pairs:
				validation_durations_view["phase_secs"] = dict(
					phase_secs_pairs[:VALIDATION_DURATIONS_PHASE_MAX_KEYS]
				)
		for duration_key in ("total_secs", "deadline_secs", "deadline_used_pct"):
			duration_value = validation_durations.get(duration_key)
			duration_upper = VALIDATION_DURATIONS_PCT_MAX if duration_key == "deadline_used_pct" else VALIDATION_DURATIONS_SECS_MAX
			if type(duration_value) is int and 0 <= duration_value <= duration_upper:
				validation_durations_view[duration_key] = duration_value
		if validation_durations_view:
			view["validation_durations"] = validation_durations_view
	# R2 in analysis/workflow-optimization-2026-12-14.md (Refs #11324): the
	# collector rebuilds engine_attempts from allowlisted tokens
	# (_sanitized_engine_attempts); pass a fresh copy through holding only
	# the claude/reviewer maps, each capped at ENGINE_ATTEMPTS_MAX_KEYS.
	engine_attempts = run.get("engine_attempts")
	if isinstance(engine_attempts, dict) and engine_attempts:
		engine_attempts_view: dict[str, dict[str, Any]] = {}
		for map_name in ("claude", "reviewer"):
			attempt_counts = engine_attempts.get(map_name)
			if isinstance(attempt_counts, dict) and attempt_counts:
				# Keep only str keys with real int (non-bool) counts, so a
				# hand-edited collector_report cannot pass other values.
				typed_counts = [
					(count_key, count) for count_key, count in attempt_counts.items()
					if isinstance(count_key, str) and type(count) is int
				]
				if typed_counts:
					engine_attempts_view[map_name] = dict(typed_counts[:ENGINE_ATTEMPTS_MAX_KEYS])
		# R5 in workflow-optimization-2026-12-23-3 (Refs #11898): the
		# collector's reviewer_memory_limit_models map ({model: count} for
		# memory_limit reviewer attempts). Keys must fullmatch the collector's
		# ENGINE_ATTEMPTS_REVIEWER_MEMORY_LIMIT_MODEL_KEY_RE (parity test in
		# tests/test_analyze_workflow_logs.py) and counts must be real ints.
		memory_limit_model_counts = engine_attempts.get("reviewer_memory_limit_models")
		if isinstance(memory_limit_model_counts, dict) and memory_limit_model_counts:
			memory_limit_model_pairs = [
				(memory_limit_model_key, memory_limit_count)
				for memory_limit_model_key, memory_limit_count in memory_limit_model_counts.items()
				if isinstance(memory_limit_model_key, str)
				and re.fullmatch(r"[A-Za-z0-9._/:-]{1,200}", memory_limit_model_key)
				and type(memory_limit_count) is int
			]
			if memory_limit_model_pairs:
				engine_attempts_view["reviewer_memory_limit_models"] = dict(
					memory_limit_model_pairs[:ENGINE_ATTEMPTS_MAX_KEYS]
				)
		# workflow-optimization-2026-12-30 S2 (Refs #12631): the collector's
		# capacity_wait ({ROLE:outcome[:reason]: count}) and broker_outage_wait
		# ({ROLE:stage:pool_reason: count}) maps. Keys must fullmatch the
		# collector's ENGINE_ATTEMPTS_CAPACITY_WAIT_KEY_RE /
		# ENGINE_ATTEMPTS_BROKER_OUTAGE_WAIT_KEY_RE (parity test in
		# tests/test_analyze_workflow_logs.py) and counts must be real ints.
		for wait_map_name, wait_key_pattern in (
			("capacity_wait", r"[A-Z][A-Z0-9_]{0,63}:[a-z_]{1,32}(?::[a-z0-9_]{1,64})?"),
			("broker_outage_wait", r"[A-Z][A-Z0-9_]{0,63}:[a-z_]{1,32}:[a-z0-9_]{1,64}"),
		):
			wait_counts = engine_attempts.get(wait_map_name)
			if isinstance(wait_counts, dict) and wait_counts:
				wait_pairs = [
					(wait_key, wait_count) for wait_key, wait_count in wait_counts.items()
					if isinstance(wait_key, str) and re.fullmatch(wait_key_pattern, wait_key)
					and type(wait_count) is int
				]
				if wait_pairs:
					engine_attempts_view[wait_map_name] = dict(wait_pairs[:ENGINE_ATTEMPTS_MAX_KEYS])
		if engine_attempts_view:
			view["engine_attempts"] = engine_attempts_view
	# R4 in analysis/workflow-optimization-2026-12-14.md (Refs #11324): the
	# collector rebuilds implement_commit from allowlisted tokens
	# (_sanitized_implement_commit); pass a fresh copy through holding only
	# outcome ("ok"/"refused"), guard ([a-z0-9_]{1,64}, the collector's token
	# allowlist) and exit_code (real int, not bool), so a hand-edited
	# collector_report cannot carry other values or keys.
	implement_commit = run.get("implement_commit")
	if isinstance(implement_commit, dict) and implement_commit:
		implement_commit_view: dict[str, Any] = {}
		commit_outcome = implement_commit.get("outcome")
		if isinstance(commit_outcome, str) and commit_outcome in ("ok", "refused"):
			implement_commit_view["outcome"] = commit_outcome
		commit_guard = implement_commit.get("guard")
		if isinstance(commit_guard, str) and re.fullmatch(r"[a-z0-9_]{1,64}", commit_guard):
			implement_commit_view["guard"] = commit_guard
		commit_exit_code = implement_commit.get("exit_code")
		if type(commit_exit_code) is int and 0 <= commit_exit_code <= IMPLEMENT_COMMIT_EXIT_CODE_MAX:
			implement_commit_view["exit_code"] = commit_exit_code
		if implement_commit_view:
			view["implement_commit"] = implement_commit_view
	# workflow-optimization-2026-12-30 S1/R1 (Refs #12628): the collector
	# rebuilds auto_merge_wait and merge_detect_result from allowlisted tokens
	# (_sanitized_auto_merge_wait / _sanitized_merge_detect_result). Rebuild a
	# fresh copy field by field with the same token pattern and int bounds;
	# invalid fields are left out and an empty result drops the view key.
	auto_merge_wait = run.get("auto_merge_wait")
	if isinstance(auto_merge_wait, dict) and auto_merge_wait:
		auto_merge_wait_view: dict[str, Any] = {}
		for wait_token_field in ("outcome", "reason", "ci_state"):
			wait_token_value = auto_merge_wait.get(wait_token_field)
			if isinstance(wait_token_value, str) and re.fullmatch(r"[a-z_]{1,32}", wait_token_value):
				auto_merge_wait_view[wait_token_field] = wait_token_value
		waited_s_value = auto_merge_wait.get("waited_s")
		if type(waited_s_value) is int and 0 <= waited_s_value <= AUTO_MERGE_WAIT_WAITED_S_MAX:
			auto_merge_wait_view["waited_s"] = waited_s_value
		if auto_merge_wait_view:
			view["auto_merge_wait"] = auto_merge_wait_view
	merge_detect_result = run.get("merge_detect_result")
	if isinstance(merge_detect_result, dict) and merge_detect_result:
		merge_detect_view: dict[str, Any] = {}
		detect_outcome = merge_detect_result.get("outcome")
		if isinstance(detect_outcome, str) and re.fullmatch(r"[a-z_]{1,32}", detect_outcome):
			merge_detect_view["outcome"] = detect_outcome
		detect_rc = merge_detect_result.get("rc")
		if type(detect_rc) is int and 0 <= detect_rc <= MERGE_DETECT_RESULT_RC_MAX:
			merge_detect_view["rc"] = detect_rc
		detect_line = merge_detect_result.get("line")
		if type(detect_line) is int and 1 <= detect_line <= MERGE_DETECT_RESULT_LINE_MAX:
			merge_detect_view["line"] = detect_line
		if merge_detect_view:
			view["merge_detect_result"] = merge_detect_view
	# wfopt-2026-12-24 S1: the collector builds slowest_step from the jobs
	# payload (_slowest_step_from_jobs). Cached rows are untrusted, so pass a
	# fresh copy through only when job/step are non-empty capped strings and
	# seconds is a real non-negative int (not bool); otherwise drop it.
	slowest_step = run.get("slowest_step")
	if isinstance(slowest_step, dict):
		slowest_job = slowest_step.get("job")
		slowest_step_name = slowest_step.get("step")
		slowest_seconds = slowest_step.get("seconds")
		if (
			isinstance(slowest_job, str)
			and 0 < len(slowest_job) <= SLOWEST_STEP_NAME_MAX_CHARS
			and isinstance(slowest_step_name, str)
			and 0 < len(slowest_step_name) <= SLOWEST_STEP_NAME_MAX_CHARS
			# The collector's sanitizer never emits control characters, `=` or
			# `;`, so a cached name carrying any of them was tampered with.
			and slowest_job.isprintable()
			and slowest_step_name.isprintable()
			and not any(ch in slowest_job or ch in slowest_step_name for ch in "=;")
			and type(slowest_seconds) is int
			and slowest_seconds >= 0
		):
			view["slowest_step"] = {
				"job": slowest_job,
				"step": slowest_step_name,
				"seconds": slowest_seconds,
			}
	# workflow-optimization-2026-12-30 S2 (Refs #12631): the collector's
	# slowest_step_unattributed_s (slowest step seconds minus the Claude
	# duration). Kept only as a real non-negative int next to a valid
	# slowest_step, and never above that step's own seconds (the collector
	# computes max(0, seconds - claude), so a larger value was not its own).
	unattributed_seconds = run.get("slowest_step_unattributed_s")
	if (
		"slowest_step" in view
		and type(unattributed_seconds) is int
		and 0 <= unattributed_seconds <= view["slowest_step"]["seconds"]
	):
		view["slowest_step_unattributed_s"] = unattributed_seconds
	# workflow-optimization-2026-12-30 C1 (Refs #12635): the collector's
	# claude_cost_by_step map ({step: {claude_cost_usd, claude_num_turns,
	# claude_duration_ms}}, top CLAUDE_COST_BY_STEP_MAX_STEPS by cost). Cached
	# rows are untrusted, so rebuild a fresh copy: names pass the same test as
	# the slowest_step view, cost is a finite non-negative int/float (not
	# bool), counts are non-negative ints (not bool), other keys are dropped,
	# and entries are re-sorted by (-cost, name) and capped.
	claude_cost_by_step = run.get("claude_cost_by_step")
	if isinstance(claude_cost_by_step, dict) and claude_cost_by_step:
		cost_by_step_entries: list[tuple[str, dict[str, Any]]] = []
		for cost_step_name, cost_step_totals in claude_cost_by_step.items():
			if not (
				isinstance(cost_step_name, str)
				and 0 < len(cost_step_name) <= SLOWEST_STEP_NAME_MAX_CHARS
				and cost_step_name.isprintable()
				and "=" not in cost_step_name
				and ";" not in cost_step_name
				and isinstance(cost_step_totals, dict)
			):
				continue
			step_cost = cost_step_totals.get("claude_cost_usd")
			step_turns = cost_step_totals.get("claude_num_turns")
			step_duration_ms = cost_step_totals.get("claude_duration_ms")
			# Bound the value before math.isfinite: an oversized int (e.g. 10**400)
			# would raise OverflowError there instead of being dropped.
			if type(step_cost) not in (int, float) or not 0 <= step_cost <= 1e9 or not math.isfinite(step_cost):
				continue
			if type(step_turns) is not int or step_turns < 0:
				continue
			if type(step_duration_ms) is not int or step_duration_ms < 0:
				continue
			cost_by_step_entries.append(
				(
					cost_step_name,
					{
						"claude_cost_usd": step_cost,
						"claude_num_turns": step_turns,
						"claude_duration_ms": step_duration_ms,
					},
				)
			)
		cost_by_step_entries.sort(key=lambda item: (-item[1]["claude_cost_usd"], item[0]))
		if cost_by_step_entries:
			view["claude_cost_by_step"] = dict(cost_by_step_entries[:CLAUDE_COST_BY_STEP_MAX_STEPS])
	# C1 in analysis/workflow-optimization-2026-12-23-3.md (Refs #11898): the
	# collector rebuilds heal_prompt from allowlisted tokens
	# (_sanitized_heal_prompt); pass a fresh copy through holding only
	# prompt_bytes / logs_bytes (real int in 0..HEAL_PROMPT_BYTES_MAX or the
	# literal "unknown"), runs (same, 0..HEAL_PROMPT_RUNS_MAX) and kind
	# ([a-z0-9_-]{1,64}, the collector's token allowlist), so a hand-edited
	# collector_report cannot carry other values or keys.
	heal_prompt = run.get("heal_prompt")
	if isinstance(heal_prompt, dict) and heal_prompt:
		heal_prompt_view: dict[str, Any] = {}
		for heal_field, heal_max in (
			("prompt_bytes", HEAL_PROMPT_BYTES_MAX),
			("logs_bytes", HEAL_PROMPT_BYTES_MAX),
			("runs", HEAL_PROMPT_RUNS_MAX),
		):
			heal_field_value = heal_prompt.get(heal_field)
			if type(heal_field_value) is int and 0 <= heal_field_value <= heal_max:
				heal_prompt_view[heal_field] = heal_field_value
			elif isinstance(heal_field_value, str) and heal_field_value == "unknown":
				heal_prompt_view[heal_field] = "unknown"
		heal_kind = heal_prompt.get("kind")
		if isinstance(heal_kind, str) and re.fullmatch(r"[a-z0-9_-]{1,64}", heal_kind):
			heal_prompt_view["kind"] = heal_kind
		if heal_prompt_view:
			view["heal_prompt"] = heal_prompt_view
	# Refs #12731: the collector's flat pre-push gate timing fields
	# (_sanitized_prepush_gate_timing). Cached rows are untrusted, so each int
	# field passes only as a real int (not bool) in
	# 0..PREPUSH_GATE_TIMING_SECS_MAX, and prepush_hit_timeout only as a real
	# bool next to a valid prepush_timeout_secs.
	for prepush_timing_field in (
		"prepush_elapsed_secs",
		"prepush_run1_secs",
		"prepush_repair_secs",
		"prepush_run2_secs",
		"prepush_timeout_secs",
	):
		prepush_timing_value = run.get(prepush_timing_field)
		if type(prepush_timing_value) is int and 0 <= prepush_timing_value <= PREPUSH_GATE_TIMING_SECS_MAX:
			view[prepush_timing_field] = prepush_timing_value
	prepush_hit_timeout = run.get("prepush_hit_timeout")
	if type(prepush_hit_timeout) is bool and "prepush_timeout_secs" in view:
		# A stored True passes only when the int fields support it.
		prepush_timeout_limit = view["prepush_timeout_secs"]
		view["prepush_hit_timeout"] = prepush_hit_timeout and prepush_timeout_limit > 0 and (
			view.get("prepush_run1_secs", -1) >= prepush_timeout_limit
			or view.get("prepush_run2_secs", -1) >= prepush_timeout_limit
		)
	# Additive diagnostic fields so the analysis can tell a missing/404 log
	# archive or an unknown duration apart from a genuine 0s run.
	for field_name in RUN_DIAGNOSTIC_STATUS_FIELDS:
		field_value = run.get(field_name)
		if isinstance(field_value, str) and field_value.strip():
			view[field_name] = field_value[:RUN_DIAGNOSTIC_FIELD_MAX_CHARS]
	duration_known = _run_duration_known(run)
	if duration_known is not None:
		view["duration_known"] = duration_known
	return view


def _summarize_runs(runs: list[dict[str, Any]]) -> dict[str, Any]:
	durations = [_to_int(run.get("duration_seconds"), 0) for run in runs]
	success_count = sum(1 for run in runs if (run.get("conclusion") or "").lower() == "success")
	failure_count = sum(1 for run in runs if (run.get("conclusion") or "").lower() == "failure")
	cancelled_count = sum(1 for run in runs if (run.get("conclusion") or "").lower() == "cancelled")
	other_count = sum(
		1
		for run in runs
		if (run.get("conclusion") or "").lower() not in {"success", "failure", "cancelled"}
	)
	avg_duration = float(sum(durations) / len(durations)) if durations else 0.0
	return {
		"total_runs": len(runs),
		"success_count": success_count,
		"failure_count": failure_count,
		"cancelled_count": cancelled_count,
		"other_count": other_count,
		"avg_duration_seconds": avg_duration,
		"p50_duration_seconds": _percentile(durations, 50),
		"p95_duration_seconds": _percentile(durations, 95),
		"cost_telemetry": aggregate_run_cost_telemetry(runs),
		"unknown_duration_count": sum(1 for run in runs if _run_duration_known(run) is False),
	}


def _aggregate_runs_by_key(runs: list[dict[str, Any]], key_name: str) -> dict[str, dict[str, Any]]:
	agg: dict[str, dict[str, Any]] = {}
	for run in runs:
		key_value = str(run.get(key_name) or "unknown")
		entry = agg.setdefault(
			key_value,
			{
				"total_runs": 0,
				"success_count": 0,
				"failure_count": 0,
				"cancelled_count": 0,
				"other_count": 0,
				"unknown_duration_count": 0,
				"durations": [],
				"rows": [],
			},
		)
		entry["total_runs"] += 1
		conclusion = (run.get("conclusion") or "").lower()
		if conclusion == "success":
			entry["success_count"] += 1
		elif conclusion == "failure":
			entry["failure_count"] += 1
		elif conclusion == "cancelled":
			entry["cancelled_count"] += 1
		else:
			entry["other_count"] += 1
		if _run_duration_known(run) is False:
			entry["unknown_duration_count"] += 1
		entry["durations"].append(_to_int(run.get("duration_seconds"), 0))
		entry["rows"].append(run)

	result: dict[str, dict[str, Any]] = {}
	for key_value, entry in agg.items():
		durations = [int(v) for v in entry.pop("durations") if isinstance(v, int)]
		rows = [item for item in entry.pop("rows") if isinstance(item, dict)]
		total_runs = max(1, _to_int(entry.get("total_runs"), 1))
		entry["avg_duration_seconds"] = float(sum(durations) / len(durations)) if durations else 0.0
		entry["p50_duration_seconds"] = _percentile(durations, 50)
		entry["p95_duration_seconds"] = _percentile(durations, 95)
		entry["failure_rate"] = float(entry.get("failure_count", 0) / total_runs)
		entry["cost_telemetry"] = aggregate_run_cost_telemetry(rows)
		result[key_value] = entry
	return result


def aggregate_reviewer_findings(runs: list[dict[str, Any]]) -> dict[str, Any]:
	"""Sum the collector's per-run REVIEWER_FINDINGS entries per reviewer.

	Output: review_runs (workflow_family review_autofix), runs_with_lines,
	unavailable_runs, unavailable_lines and reviewers (sorted by name, each
	{reviewer, runs, raised, lone, lone_rejected, lone_accepted, shared}).
	Counts are clamped to >= 0; unavailable lines add no reviewer counts.
	Only review_autofix runs contribute, so a matching line echoed by any
	other trusted workflow cannot add to the totals.
	"""
	review_runs = 0
	runs_with_lines = 0
	unavailable_runs = 0
	unavailable_lines = 0
	per_reviewer: dict[str, dict[str, Any]] = {}
	for run in runs:
		if str(run.get("workflow_family") or "") != "review_autofix":
			continue
		review_runs += 1
		entries = run.get("reviewer_findings")
		if not isinstance(entries, list):
			continue
		valid = [
			entry
			for entry in entries[:REVIEWER_FINDINGS_MAX_PER_RUN]
			if isinstance(entry, dict)
			and isinstance(entry.get("reviewer"), str)
			and REVIEWER_FINDINGS_NAME_RE.match(entry["reviewer"])
			and entry.get("outcome") in ("counted", "unavailable")
		]
		if not valid:
			continue
		runs_with_lines += 1
		run_unavailable = False
		counted_in_run: set[str] = set()
		for entry in valid:
			if entry["outcome"] == "unavailable":
				unavailable_lines += 1
				run_unavailable = True
				continue
			name = entry["reviewer"]
			totals = per_reviewer.setdefault(
				name,
				{"reviewer": name, "runs": 0, **dict.fromkeys(REVIEWER_FINDINGS_COUNT_KEYS, 0)},
			)
			if name not in counted_in_run:
				counted_in_run.add(name)
				totals["runs"] += 1
			for key in REVIEWER_FINDINGS_COUNT_KEYS:
				totals[key] += max(0, _to_int(entry.get(key), 0))
		if run_unavailable:
			unavailable_runs += 1
	return {
		"review_runs": review_runs,
		"runs_with_lines": runs_with_lines,
		"unavailable_runs": unavailable_runs,
		"unavailable_lines": unavailable_lines,
		"reviewers": [per_reviewer[name] for name in sorted(per_reviewer)],
	}


def _normalize_collector_coverage(raw: dict[str, Any]) -> dict[str, Any]:
	"""Normalize the collector's optional `coverage` object (P3).

	Lists keep only their non-empty string items (other items are dropped,
	not converted); failed entries keep only string `repository` and
	`message`; `page_limit_reached` is a bool.
	"""
	def _str_list(value: Any) -> list[str]:
		if not isinstance(value, list):
			return []
		return [str(item) for item in value if isinstance(item, str) and item]

	failed: list[dict[str, str]] = []
	raw_failed = raw.get("repositories_failed")
	if isinstance(raw_failed, list):
		for item in raw_failed:
			if not isinstance(item, dict):
				continue
			repository = item.get("repository")
			if not isinstance(repository, str) or not repository:
				continue
			message = item.get("message")
			failed.append(
				{
					"repository": repository,
					"message": message if isinstance(message, str) else "",
				}
			)
	return {
		"repositories_requested": _str_list(raw.get("repositories_requested")),
		"repositories_failed": failed,
		"repositories_truncated": _str_list(raw.get("repositories_truncated")),
		"page_limit_reached": raw.get("page_limit_reached") is True,
	}


def prepare_analysis_context(input_data: dict[str, Any]) -> dict[str, Any]:
	collector_report = input_data.get("collector_report")
	run_metrics = input_data.get("run_metrics")
	summary_stats = input_data.get("summary_stats")

	runs: list[dict[str, Any]] = []
	scope: dict[str, Any] = {}
	errors: list[dict[str, Any]] = []
	summary: dict[str, Any] = {}
	coverage: dict[str, Any] | None = None

	if isinstance(collector_report, dict):
		raw_coverage = collector_report.get("coverage")
		if isinstance(raw_coverage, dict):
			coverage = _normalize_collector_coverage(raw_coverage)
		raw_runs = collector_report.get("runs")
		if isinstance(raw_runs, list):
			runs = [item for item in raw_runs if isinstance(item, dict)]
		raw_scope = collector_report.get("scope")
		if isinstance(raw_scope, dict):
			scope = raw_scope
		raw_summary = collector_report.get("summary")
		if isinstance(raw_summary, dict):
			summary = raw_summary
		raw_errors = collector_report.get("errors")
		if isinstance(raw_errors, list):
			errors = [item for item in raw_errors if isinstance(item, dict)]

	if not runs and isinstance(run_metrics, list):
		runs = [item for item in run_metrics if isinstance(item, dict)]

	if not summary:
		overall = None
		if isinstance(summary_stats, dict):
			overall_value = summary_stats.get("overall")
			if isinstance(overall_value, dict):
				overall = overall_value
		if isinstance(overall, dict):
			summary = overall
		else:
			summary = _summarize_runs(runs)
			if not runs:
				# _summarize_runs reports 0 for an empty list; with no run
				# rows the count is unknown, as on the summary_stats path.
				summary["unknown_duration_count"] = None
	summary = dict(summary)
	summary["cost_telemetry"] = aggregate_run_cost_telemetry(runs)
	# Collector-supplied summaries never pass through _summarize_runs, so add
	# the count here; setdefault never overwrites an existing value. With no
	# run rows there is nothing to check, so the count is unknown (None).
	summary.setdefault(
		"unknown_duration_count",
		sum(1 for run in runs if _run_duration_known(run) is False) if runs else None,
	)

	per_repo: dict[str, dict[str, Any]] = {}
	per_workflow_family: dict[str, dict[str, Any]] = {}
	if isinstance(summary_stats, dict):
		candidate_per_repo = summary_stats.get("per_repo")
		if isinstance(candidate_per_repo, dict):
			per_repo = {
				str(key): value
				for key, value in candidate_per_repo.items()
				if isinstance(value, dict)
			}
		candidate_per_family = summary_stats.get("per_workflow_family") or summary_stats.get("per_phase")
		if isinstance(candidate_per_family, dict):
			per_workflow_family = {
				str(key): value
				for key, value in candidate_per_family.items()
				if isinstance(value, dict)
			}

	if not per_repo:
		per_repo = _aggregate_runs_by_key(runs, "repository")
	else:
		computed_per_repo = _aggregate_runs_by_key(runs, "repository")
		for key, value in computed_per_repo.items():
			entry = per_repo.setdefault(key, {})
			if isinstance(entry, dict):
				entry["cost_telemetry"] = value.get("cost_telemetry")
				entry.setdefault("unknown_duration_count", value.get("unknown_duration_count", 0))
		# summary_stats-only keys have no run rows to check, so their count is
		# unknown (None -> JSON null), never a confirmed 0.
		for entry in per_repo.values():
			if isinstance(entry, dict):
				entry.setdefault("unknown_duration_count", None)
	if not per_workflow_family:
		per_workflow_family = _aggregate_runs_by_key(runs, "workflow_family")
	else:
		computed_per_family = _aggregate_runs_by_key(runs, "workflow_family")
		for key, value in computed_per_family.items():
			entry = per_workflow_family.setdefault(key, {})
			if isinstance(entry, dict):
				entry["cost_telemetry"] = value.get("cost_telemetry")
				entry.setdefault("unknown_duration_count", value.get("unknown_duration_count", 0))
		for entry in per_workflow_family.values():
			if isinstance(entry, dict):
				entry.setdefault("unknown_duration_count", None)

	normalized_runs = [_normalized_run_view(run) for run in runs]
	failing_runs = [
		run for run in normalized_runs if (run.get("conclusion") or "").lower() == "failure"
	]
	failing_runs.sort(key=lambda item: item.get("duration_seconds") or 0, reverse=True)

	slow_runs = list(normalized_runs)
	slow_runs.sort(key=lambda item: item.get("duration_seconds") or 0, reverse=True)

	recent_runs = list(normalized_runs)
	recent_runs.sort(
		key=lambda item: _parse_iso8601(item.get("created_at") or "") or datetime.min.replace(tzinfo=timezone.utc),
		reverse=True,
	)

	total_runs = _to_int(summary.get("total_runs"), len(runs))
	insufficient_data = total_runs <= 0

	# `deep_dive_logs` is intentionally omitted from this payload — full
	# untruncated step logs are exported by the collector under
	# `--log-output-dir` and shipped via the `workflow-log-output` artifact
	# for Codex to read directly.
	context: dict[str, Any] = {
		"source_files": input_data.get("source_files") or [],
		"scope": scope,
		"summary": summary,
		"per_repo": per_repo,
		"per_workflow_family": per_workflow_family,
		"failing_runs": failing_runs[:RUN_LIST_CAP],
		"slow_runs": slow_runs[:RUN_LIST_CAP],
		"recent_runs": recent_runs[:RUN_LIST_CAP],
		"errors": errors[:ERRORS_CAP],
		"reviewer_findings": aggregate_reviewer_findings(runs),
		"insufficient_data": insufficient_data,
		"analysis_guidance": (
			"No workflow runs were available in the selected window. "
			"Explain that data is insufficient and list concrete next collection steps."
			if insufficient_data
			else ""
		),
	}
	# Additive (P3): present only when the collector supplied coverage, so
	# older reports and the run_metrics/summary_stats paths are unchanged.
	if coverage is not None:
		context["coverage"] = coverage
	return context


def resolve_dated_output_path(
	output_path: str | None,
	output_dir: str,
	*,
	today: date | None = None,
) -> Path:
	if output_path:
		return Path(output_path)

	resolved_today = today or datetime.now(timezone.utc).date()
	base_name = f"workflow-optimization-{resolved_today.isoformat()}"
	base_path = Path(output_dir) / f"{base_name}.md"
	if not base_path.exists():
		return base_path

	suffix = 2
	while True:
		candidate = Path(output_dir) / f"{base_name}-{suffix}.md"
		if not candidate.exists():
			return candidate
		suffix += 1


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	tmp_path = path.with_suffix(path.suffix + ".tmp")
	tmp_path.write_text(
		json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
		encoding="utf-8",
	)
	tmp_path.replace(path)


def main(argv: list[str] | None = None) -> int:
	parser = build_parser()
	args = parser.parse_args(argv)

	try:
		input_data = load_input_data(args)
	except ValueError as exc:
		print(f"ERROR: {exc}", file=sys.stderr)
		return 2

	analysis_context = prepare_analysis_context(input_data)

	context_output_base = resolve_dated_output_path(args.output, args.output_dir)
	context_path = context_output_base.parent / "analysis_context.json"
	try:
		_write_json_atomic(context_path, analysis_context)
	except OSError as exc:
		print(f"ERROR: failed to write analysis context {context_path}: {exc}", file=sys.stderr)
		return 1

	print(str(context_path))
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
