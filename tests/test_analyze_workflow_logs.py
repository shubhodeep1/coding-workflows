#!/usr/bin/env python3
"""Tests for scripts/analyze_workflow_logs.py.

The analyzer now does context preparation only — the legacy OpenRouter
sync/batch pathway has been removed. These tests cover:
  * argparse surface (including the deprecated --codex-mode no-op alias)
  * load_input_data validation
  * prepare_analysis_context: caps lifted to 100/250 and the
    `deep_dive_logs` field intentionally excluded
  * resolve_dated_output_path collision handling
  * main() writes analysis_context.json and prints its path

The file is runnable two ways:
  * via pytest (for local dev): `python3 -m pytest tests/test_analyze_workflow_logs.py`
  * as a plain script (for CI's coverage gate at `.github/workflows/ci.yml:199`):
    `python3 -m coverage run tests/test_analyze_workflow_logs.py`

CI installs `yamllint coverage pyyaml jsonschema jinja2` only — no pytest —
so the script-mode entry point at the bottom must NOT depend on pytest.
That's why the test bodies use plain `try/except`/`io.StringIO` instead
of `pytest.raises`/`capsys` fixtures.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
from datetime import date
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
ANALYZER_PATH = REPO_ROOT / "scripts" / "analyze_workflow_logs.py"
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))


spec = importlib.util.spec_from_file_location("analyze_workflow_logs", ANALYZER_PATH)
assert spec is not None and spec.loader is not None
analyzer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(analyzer)


def _write_json(path: Path, payload: object) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(json.dumps(payload), encoding="utf-8")


@contextlib.contextmanager
def _capture_std():
	"""Replacement for pytest's capsys fixture; works without pytest installed."""
	out = io.StringIO()
	err = io.StringIO()
	with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
		yield out, err


def _assert_raises(exc_type: type[BaseException], func, *args, **kwargs) -> BaseException:
	"""Replacement for pytest.raises; returns the raised exception for further checks."""
	try:
		func(*args, **kwargs)
	except exc_type as exc:
		return exc
	raise AssertionError(f"expected {exc_type.__name__} but no exception was raised")


# ---------- argparse surface ------------------------------------------------


def test_build_parser_codex_mode_default_false():
	args = analyzer.build_parser().parse_args([])
	assert args.codex_mode is False


def test_build_parser_accepts_codex_mode_flag():
	args = analyzer.build_parser().parse_args(["--codex-mode"])
	assert args.codex_mode is True


def test_build_parser_accepts_input_and_output():
	args = analyzer.build_parser().parse_args(
		["--input", "in.json", "--output", "out.md"]
	)
	assert args.input == "in.json"
	assert args.output == "out.md"


def test_build_parser_rejects_legacy_batch_flags():
	parser = analyzer.build_parser()
	# argparse calls sys.exit(2) with stderr noise on unknown args; suppress
	# the noise so the script-mode test runner output stays clean.
	with _capture_std():
		_assert_raises(SystemExit, parser.parse_args, ["--prompt-token-budget", "24000"])
		_assert_raises(SystemExit, parser.parse_args, ["--batch-mode", "auto"])


# ---------- load_input_data ------------------------------------------------


def test_load_input_data_rejects_malformed_json_input():
	with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tmp:
		tmp.write("{not-json")
		path = tmp.name
	try:
		args = analyzer.build_parser().parse_args(["--input", path])
		_assert_raises(ValueError, analyzer.load_input_data, args)
	finally:
		Path(path).unlink(missing_ok=True)


def test_load_input_data_collector_report_round_trips_runs():
	report = {
		"runs": [
			{"repository": "o/r", "run_id": 1, "conclusion": "failure", "duration_seconds": 90},
			{"repository": "o/r", "run_id": 2, "conclusion": "success", "duration_seconds": 30},
		],
		"summary": {"total_runs": 2},
		"errors": [],
		"scope": {"repositories": ["o/r"]},
	}
	with tempfile.TemporaryDirectory(prefix="analyze-input-") as td:
		path = Path(td) / "workflow_log_report.json"
		_write_json(path, report)
		args = analyzer.build_parser().parse_args(["--input", str(path)])
		loaded = analyzer.load_input_data(args)
	assert loaded["collector_report"] == report
	assert "deep_dive_logs" not in loaded


def test_load_input_data_errors_when_no_data_present():
	with tempfile.TemporaryDirectory(prefix="analyze-empty-") as td:
		args = analyzer.build_parser().parse_args(["--data-dir", td])
		_assert_raises(ValueError, analyzer.load_input_data, args)


# ---------- prepare_analysis_context ---------------------------------------


def _make_runs(count: int, *, conclusion: str, base_id: int = 0) -> list[dict]:
	return [
		{
			"repository": "o/r",
			"run_id": base_id + i,
			"workflow_name": "ci",
			"workflow_family": "ci",
			"conclusion": conclusion,
			"duration_seconds": 10 * (i + 1),
			"run_attempt": 1,
			"retries": 0,
			"created_at": f"2026-04-{(i % 28) + 1:02d}T00:00:00Z",
		}
		for i in range(count)
	]


def test_prepare_analysis_context_lifts_caps_to_100_and_drops_deep_dive_logs():
	# 150 failing + 200 successful, plus excerpts attached to inputs to confirm
	# they are NOT propagated into the output context (Q8: B).
	failing = _make_runs(150, conclusion="failure", base_id=0)
	for run in failing:
		run["log_excerpts"] = [{"step_name": "step1", "excerpt": "boom"}]
	successful = _make_runs(200, conclusion="success", base_id=1000)
	report = {
		"runs": failing + successful,
		"errors": [{"repository": "o/r", "scope": "logs", "message": f"err-{i}"} for i in range(400)],
	}
	input_data = {
		"source_files": ["x.json"],
		"collector_report": report,
		"run_metrics": None,
		"summary_stats": None,
	}

	ctx = analyzer.prepare_analysis_context(input_data)

	assert "deep_dive_logs" not in ctx
	assert len(ctx["failing_runs"]) == analyzer.RUN_LIST_CAP == 100
	assert len(ctx["slow_runs"]) == analyzer.RUN_LIST_CAP == 100
	assert len(ctx["recent_runs"]) == analyzer.RUN_LIST_CAP == 100
	assert len(ctx["errors"]) == analyzer.ERRORS_CAP == 250
	# Each row in the lists is a normalized view, never the raw row, so
	# log_excerpts must not have leaked through.
	assert all("log_excerpts" not in run for run in ctx["failing_runs"])


def test_prepare_analysis_context_marks_insufficient_data_when_empty():
	ctx = analyzer.prepare_analysis_context(
		{
			"source_files": [],
			"collector_report": {"runs": [], "summary": {"total_runs": 0}, "errors": []},
			"run_metrics": None,
			"summary_stats": None,
		}
	)
	assert ctx["insufficient_data"] is True
	assert "insufficient" in ctx["analysis_guidance"].lower()


def test_prepare_analysis_context_carries_collector_coverage() -> None:
	ctx = analyzer.prepare_analysis_context(
		{
			"source_files": [],
			"collector_report": {
				"runs": [],
				"summary": {"total_runs": 0},
				"errors": [],
				"coverage": {
					"repositories_requested": ["o/a", "o/b", 7, "o/c"],
					"repositories_failed": [
						{"repository": "o/b", "message": "HTTP 403", "extra": "dropped"},
						{"repository": 5, "message": "bad"},
						"not-a-dict",
						{"repository": "o/d", "message": None},
					],
					"repositories_truncated": ["o/c", None],
					"page_limit_reached": "yes",
				},
			},
			"run_metrics": None,
			"summary_stats": None,
		}
	)
	assert ctx["coverage"] == {
		"repositories_requested": ["o/a", "o/b", "o/c"],
		"repositories_failed": [
			{"repository": "o/b", "message": "HTTP 403"},
			{"repository": "o/d", "message": ""},
		],
		"repositories_truncated": ["o/c"],
		"page_limit_reached": False,
	}
	ctx_true = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [], "coverage": {"page_limit_reached": True}}}
	)
	assert ctx_true["coverage"]["page_limit_reached"] is True
	assert ctx_true["coverage"]["repositories_failed"] == []


def test_prepare_analysis_context_omits_coverage_when_absent() -> None:
	base = {
		"source_files": [],
		"collector_report": {"runs": [], "summary": {"total_runs": 0}, "errors": []},
		"run_metrics": None,
		"summary_stats": None,
	}
	ctx = analyzer.prepare_analysis_context(base)
	assert "coverage" not in ctx
	assert set(ctx) == {
		"source_files", "scope", "summary", "per_repo", "per_workflow_family", "failing_runs",
		"slow_runs", "recent_runs", "errors", "insufficient_data", "analysis_guidance",
		# Additive per-reviewer aggregate (Refs #10058).
		"reviewer_findings",
	}
	bad = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [], "coverage": ["not", "an", "object"]}}
	)
	assert "coverage" not in bad
	metrics_only = analyzer.prepare_analysis_context({"run_metrics": [], "summary_stats": None})
	assert "coverage" not in metrics_only


def test_prepare_analysis_context_failing_runs_sorted_by_duration():
	runs = [
		{"repository": "o/r", "run_id": 1, "conclusion": "failure", "duration_seconds": 10},
		{"repository": "o/r", "run_id": 2, "conclusion": "failure", "duration_seconds": 500},
		{"repository": "o/r", "run_id": 3, "conclusion": "success", "duration_seconds": 600},
	]
	ctx = analyzer.prepare_analysis_context(
		{
			"source_files": [],
			"collector_report": {"runs": runs, "summary": {}, "errors": []},
			"run_metrics": None,
			"summary_stats": None,
		}
	)
	assert [r["run_id"] for r in ctx["failing_runs"]] == [2, 1]
	assert [r["run_id"] for r in ctx["slow_runs"][:1]] == [3]


def test_prepare_analysis_context_carries_cost_telemetry_through_rollups():
	runs = [
		{
			"repository": "o/r",
			"run_id": 1,
			"workflow_name": "AI Review",
			"workflow_family": "review_autofix",
			"conclusion": "failure",
			"duration_seconds": 10,
			"created_at": "2026-04-01T00:00:00Z",
			"cost_telemetry": {
				"log_parsed": True,
				"or_prompt_tokens": 100,
				"or_completion_tokens": 25,
				"or_total_tokens": 125,
				"or_cache_write_tokens": 30,
				"or_cache_read_tokens": 40,
				"or_calls": 1,
				"break_glass_count": 1,
				"context_budget_warn_count": 0,
				"wall_clock_p50_ms": 1000,
				"wall_clock_p99_ms": 1000,
			},
		},
		{
			"repository": "o/r",
			"run_id": 2,
			"workflow_name": "AI Review",
			"workflow_family": "review_autofix",
			"conclusion": "success",
			"duration_seconds": 20,
			"created_at": "2026-04-02T00:00:00Z",
			"cost_telemetry": {
				"log_parsed": True,
				"or_prompt_tokens": 50,
				"or_completion_tokens": 10,
				"or_total_tokens": 60,
				"or_cache_write_tokens": 0,
				"or_cache_read_tokens": 20,
				"or_calls": 1,
				"break_glass_count": 0,
				"context_budget_warn_count": 1,
				"wall_clock_p50_ms": 2000,
				"wall_clock_p99_ms": 2000,
			},
		},
	]
	ctx = analyzer.prepare_analysis_context(
		{
			"source_files": [],
			"collector_report": {"runs": runs, "summary": {"total_runs": 2}, "errors": []},
			"run_metrics": None,
			"summary_stats": None,
		}
	)

	assert ctx["summary"]["cost_telemetry"]["runs_with_log_telemetry"] == 2
	assert ctx["summary"]["cost_telemetry"]["or_total_tokens"] == 185
	assert ctx["summary"]["cost_telemetry"]["context_budget_warn_count"] == 1
	assert ctx["per_repo"]["o/r"]["cost_telemetry"]["break_glass_count"] == 1
	assert ctx["per_workflow_family"]["review_autofix"]["cost_telemetry"]["context_budget_warn_count"] == 1
	assert ctx["failing_runs"][0]["cost_telemetry"]["break_glass_count"] == 1


# ---------- resolve_dated_output_path --------------------------------------


def test_resolve_dated_output_path_with_suffix_collision():
	with tempfile.TemporaryDirectory(prefix="analyze-output-") as td:
		output_dir = Path(td)
		(output_dir / "workflow-optimization-2026-04-11.md").write_text("x", encoding="utf-8")
		(output_dir / "workflow-optimization-2026-04-11-2.md").write_text("x", encoding="utf-8")
		resolved = analyzer.resolve_dated_output_path(
			None,
			str(output_dir),
			today=date(2026, 4, 11),
		)
		assert resolved == output_dir / "workflow-optimization-2026-04-11-3.md"


def test_resolve_dated_output_path_uses_explicit_output_when_provided():
	resolved = analyzer.resolve_dated_output_path(
		"/tmp/explicit.md",
		"/ignored",
		today=date(2026, 4, 11),
	)
	assert resolved == Path("/tmp/explicit.md")


# ---------- main() ---------------------------------------------------------


def test_main_writes_analysis_context_and_prints_path():
	report = {
		"runs": _make_runs(2, conclusion="failure"),
		"summary": {"total_runs": 2},
		"errors": [],
		"scope": {"repositories": ["o/r"]},
	}
	with tempfile.TemporaryDirectory(prefix="analyze-main-") as td:
		td_path = Path(td)
		input_path = td_path / "workflow_log_report.json"
		_write_json(input_path, report)
		output_md = td_path / "analysis" / "workflow-optimization-2099-12-31.md"

		with _capture_std() as (out, _err):
			exit_code = analyzer.main(
				[
					"--input",
					str(input_path),
					"--output",
					str(output_md),
					"--codex-mode",
				]
			)
		assert exit_code == 0
		printed_path = Path(out.getvalue().strip())
		assert printed_path == output_md.parent / "analysis_context.json"
		assert printed_path.exists()
		payload = json.loads(printed_path.read_text(encoding="utf-8"))
		assert "deep_dive_logs" not in payload
		assert len(payload["failing_runs"]) == 2


def test_main_returns_2_when_input_missing():
	with _capture_std() as (_out, err):
		exit_code = analyzer.main(["--input", "/nonexistent/does-not-exist.json"])
	assert exit_code == 2
	assert "ERROR" in err.getvalue()


# ---------- aggregations ---------------------------------------------------


def test_aggregate_runs_by_key_computes_failure_rate_and_durations():
	runs = [
		{"repository": "a", "conclusion": "failure", "duration_seconds": 100},
		{"repository": "a", "conclusion": "success", "duration_seconds": 50},
		{"repository": "b", "conclusion": "failure", "duration_seconds": 200},
	]
	out = analyzer._aggregate_runs_by_key(runs, "repository")
	assert out["a"]["total_runs"] == 2
	assert out["a"]["failure_count"] == 1
	assert abs(out["a"]["failure_rate"] - 0.5) < 1e-9
	assert out["a"]["avg_duration_seconds"] == 75.0
	assert out["b"]["failure_rate"] == 1.0


# ---------- diagnostic status + duration_known -----------------------------


def test_normalized_run_view_passes_through_diagnostic_status_fields():
	oversized_reason = "x" * (analyzer.RUN_DIAGNOSTIC_FIELD_MAX_CHARS + 50)
	view = analyzer._normalized_run_view(
		{
			"repository": "o/r",
			"run_id": 1,
			"log_download_status": "missing_archive",
			"jobs_fetch_status": "success",
			"diagnostic_failure_reason": oversized_reason,
		}
	)
	assert view["log_download_status"] == "missing_archive"
	assert view["jobs_fetch_status"] == "success"
	assert len(view["diagnostic_failure_reason"]) == analyzer.RUN_DIAGNOSTIC_FIELD_MAX_CHARS
	assert view["diagnostic_failure_reason"] == oversized_reason[: analyzer.RUN_DIAGNOSTIC_FIELD_MAX_CHARS]

	dropped = analyzer._normalized_run_view(
		{
			"repository": "o/r",
			"run_id": 2,
			"log_download_status": None,
			"jobs_fetch_status": "   ",
			"diagnostic_failure_reason": 404,
		}
	)
	for field_name in analyzer.RUN_DIAGNOSTIC_STATUS_FIELDS:
		assert field_name not in dropped


def test_normalized_run_view_duration_known_false_when_started_at_null():
	view = analyzer._normalized_run_view(
		{
			"repository": "o/r",
			"run_id": 1,
			"duration_seconds": 0,
			"run_started_at": None,
			"updated_at": "2026-04-01T00:05:00Z",
		}
	)
	assert view["duration_known"] is False
	assert view["duration_seconds"] == 0
	unparseable = analyzer._normalized_run_view(
		{"run_started_at": "not-a-date", "updated_at": "2026-04-01T00:05:00Z"}
	)
	assert unparseable["duration_known"] is False
	only_one_key = analyzer._normalized_run_view({"updated_at": "2026-04-01T00:05:00Z"})
	assert only_one_key["duration_known"] is False


def test_normalized_run_view_duration_known_true_with_both_timestamps():
	view = analyzer._normalized_run_view(
		{
			"repository": "o/r",
			"run_id": 1,
			"duration_seconds": 300,
			"run_started_at": "2026-04-01T00:00:00Z",
			"updated_at": "2026-04-01T00:05:00Z",
		}
	)
	assert view["duration_known"] is True


def test_normalized_run_view_omits_duration_known_for_legacy_row():
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, "duration_seconds": 30})
	assert "duration_known" not in view


def test_unknown_duration_count_in_summary_and_aggregates():
	runs = [
		{
			"repository": "o/r",
			"workflow_family": "implement",
			"conclusion": "failure",
			"duration_seconds": 0,
			"run_started_at": None,
			"updated_at": "2026-04-01T00:05:00Z",
		},
		{
			"repository": "o/r",
			"workflow_family": "implement",
			"conclusion": "success",
			"duration_seconds": 300,
			"run_started_at": "2026-04-01T00:00:00Z",
			"updated_at": "2026-04-01T00:05:00Z",
		},
		{
			"repository": "o/r",
			"workflow_family": "ci",
			"conclusion": "success",
			"duration_seconds": 60,
		},
	]
	summary = analyzer._summarize_runs(runs)
	assert summary["unknown_duration_count"] == 1
	per_family = analyzer._aggregate_runs_by_key(runs, "workflow_family")
	assert per_family["implement"]["unknown_duration_count"] == 1
	assert per_family["ci"]["unknown_duration_count"] == 0
	per_repo = analyzer._aggregate_runs_by_key(runs, "repository")
	assert per_repo["o/r"]["unknown_duration_count"] == 1


def test_prepare_analysis_context_percentiles_unchanged_and_unknown_count_surfaced():
	runs = _make_runs(4, conclusion="success")
	collector_summary = {"total_runs": 4, "success_count": 4}
	ctx = analyzer.prepare_analysis_context(
		{
			"source_files": [],
			"collector_report": {"runs": runs, "summary": dict(collector_summary), "errors": []},
			"run_metrics": None,
			"summary_stats": None,
		}
	)
	repo_entry = ctx["per_repo"]["o/r"]
	# Durations are 10, 20, 30, 40 (linear-interpolated percentiles).
	assert abs(repo_entry["avg_duration_seconds"] - 25.0) < 1e-9
	assert abs(repo_entry["p50_duration_seconds"] - 25.0) < 1e-9
	assert abs(repo_entry["p95_duration_seconds"] - 38.5) < 1e-9
	assert repo_entry["unknown_duration_count"] == 0
	assert ctx["per_workflow_family"]["ci"]["unknown_duration_count"] == 0
	for key, value in collector_summary.items():
		assert ctx["summary"][key] == value
	assert ctx["summary"]["unknown_duration_count"] == 0

	# Collector-supplied per-key maps (summary_stats path) gain the count too.
	null_row = dict(runs[0], run_started_at=None, updated_at="2026-04-01T00:05:00Z")
	ctx_stats = analyzer.prepare_analysis_context(
		{
			"source_files": [],
			"collector_report": None,
			"run_metrics": [null_row],
			"summary_stats": {
				"overall": {"total_runs": 1},
				"per_repo": {"o/r": {"total_runs": 1}, "o/stats-only": {"total_runs": 2}},
				"per_workflow_family": {"ci": {"total_runs": 1}, "stats-only": {"total_runs": 2}},
			},
		}
	)
	assert ctx_stats["summary"]["unknown_duration_count"] == 1
	assert ctx_stats["per_repo"]["o/r"]["unknown_duration_count"] == 1
	assert ctx_stats["per_workflow_family"]["ci"]["unknown_duration_count"] == 1
	# Keys present only in summary_stats (no run rows) get the field as
	# unknown (None), not a confirmed 0.
	assert ctx_stats["per_repo"]["o/stats-only"]["unknown_duration_count"] is None
	assert ctx_stats["per_workflow_family"]["stats-only"]["unknown_duration_count"] is None
	assert ctx_stats["failing_runs"] == []
	assert ctx_stats["recent_runs"][0]["duration_known"] is False


def test_prepare_analysis_context_summary_unknown_count_null_without_run_rows():
	ctx = analyzer.prepare_analysis_context(
		{
			"source_files": [],
			"collector_report": None,
			"run_metrics": [],
			"summary_stats": {
				"overall": {"total_runs": 3},
				"per_repo": {"o/r": {"total_runs": 3}},
				"per_workflow_family": {"ci": {"total_runs": 3}},
			},
		}
	)
	assert ctx["summary"]["total_runs"] == 3
	assert ctx["summary"]["unknown_duration_count"] is None
	assert ctx["per_repo"]["o/r"]["unknown_duration_count"] is None
	assert ctx["per_workflow_family"]["ci"]["unknown_duration_count"] is None


def test_prepare_analysis_context_fallback_summary_unknown_count_null_without_run_rows():
	ctx = analyzer.prepare_analysis_context(
		{
			"source_files": [],
			"collector_report": None,
			"run_metrics": [],
			"summary_stats": None,
		}
	)
	assert ctx["summary"]["total_runs"] == 0
	assert ctx["summary"]["unknown_duration_count"] is None
	# _summarize_runs itself still reports 0 for its other caller.
	assert analyzer._summarize_runs([])["unknown_duration_count"] == 0


def test_reviewer_findings_aggregate():
	def counted(name: str, raised: int, lone: int, rejected: int, accepted: int, shared: int) -> dict:
		return {"pr": 1, "round": "1", "reviewer": name, "outcome": "counted", "raised": raised, "lone": lone,
			"lone_rejected": rejected, "lone_accepted": accepted, "shared": shared}

	runs = [
		{"repository": "o/r", "run_id": 1, "workflow_family": "review_autofix", "conclusion": "success",
			"reviewer_findings": [counted("google/gemini-4-pro", 2, 1, 1, 0, 1), counted("x-ai/grok-5", 1, 1, 0, 1, 0)]},
		{"repository": "o/r", "run_id": 2, "workflow_family": "review_autofix", "conclusion": "success",
			"reviewer_findings": [counted("google/gemini-4-pro", 3, 3, 2, 1, 0), counted("bad|name", 9, 9, 9, 9, 9),
				{"reviewer": "x-ai/grok-5", "outcome": "counted", "raised": -5, "lone": "x"}]},
		{"repository": "o/r", "run_id": 3, "workflow_family": "review_autofix", "conclusion": "success",
			"reviewer_findings": [{"pr": None, "round": "1", "reviewer": "x-ai/grok-5", "outcome": "unavailable", "reason": "flagged_by_missing"},
				{"pr": None, "round": "1", "reviewer": "google/gemini-4-pro", "outcome": "unavailable", "reason": "flagged_by_missing"}]},
		{"repository": "o/r", "run_id": 4, "workflow_family": "review_autofix", "conclusion": "failure"},
		{"repository": "o/r", "run_id": 5, "workflow_family": "ci", "conclusion": "success", "reviewer_findings": "junk"},
		# A valid line echoed by another trusted workflow adds nothing.
		{"repository": "o/r", "run_id": 6, "workflow_family": "ci", "conclusion": "success",
			"reviewer_findings": [counted("x-ai/grok-5", 99, 99, 99, 0, 0)]},
	]
	result = analyzer.aggregate_reviewer_findings(runs)
	assert result == {
		"review_runs": 4,
		"runs_with_lines": 3,
		"unavailable_runs": 1,
		"unavailable_lines": 2,
		"reviewers": [
			{"reviewer": "google/gemini-4-pro", "runs": 2, "raised": 5, "lone": 4, "lone_rejected": 3, "lone_accepted": 1, "shared": 1},
			{"reviewer": "x-ai/grok-5", "runs": 2, "raised": 1, "lone": 1, "lone_rejected": 0, "lone_accepted": 1, "shared": 0},
		],
	}
	context = analyzer.prepare_analysis_context({"collector_report": {"runs": runs}})
	assert context["reviewer_findings"] == result
	views = {view["run_id"]: view for view in context["recent_runs"]}
	assert views[1]["reviewer_findings"][0]["reviewer"] == "google/gemini-4-pro"
	assert "reviewer_findings" not in views[4]
	empty = analyzer.prepare_analysis_context({"collector_report": {"runs": []}})
	assert empty["reviewer_findings"] == {"review_runs": 0, "runs_with_lines": 0, "unavailable_runs": 0, "unavailable_lines": 0, "reviewers": []}


# ---------- resolver_terminal + ai_memory passthrough (Refs #11161) --------


def test_normalized_run_view_passes_through_resolver_terminal_and_ai_memory():
	resolver_entry = {"exit_class": "conflict", "fp_tier": "strict", "pr": 11089}
	ai_memory = {"op_count": 3, "fail_open": 0, "keyword_method": {"llm": 2}}
	run = {"repository": "o/r", "run_id": 1, "resolver_terminal": [resolver_entry], "ai_memory": ai_memory}
	view = analyzer._normalized_run_view(run)
	assert view["resolver_terminal"] == [resolver_entry]
	assert view["resolver_terminal"][0] is not resolver_entry
	assert view["ai_memory"] == ai_memory
	assert view["ai_memory"] is not ai_memory
	view["resolver_terminal"][0]["exit_class"] = "mutated"
	view["ai_memory"]["op_count"] = 99
	assert resolver_entry["exit_class"] == "conflict"
	assert ai_memory["op_count"] == 3


def test_normalized_run_view_omits_empty_or_wrong_type_resolver_terminal_and_ai_memory():
	for bad in ([], "str", None, {"a": 1}, 5, ["junk", 7, None]):
		view = analyzer._normalized_run_view({"run_id": 1, "resolver_terminal": bad})
		assert "resolver_terminal" not in view, bad
	for bad in ({}, [{"a": 1}], "x", None, 5):
		view = analyzer._normalized_run_view({"run_id": 1, "ai_memory": bad})
		assert "ai_memory" not in view, bad
	plain = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1})
	assert "resolver_terminal" not in plain
	assert "ai_memory" not in plain


def test_normalized_run_view_caps_resolver_terminal():
	cap = analyzer.RESOLVER_TERMINAL_MAX_PER_RUN
	entries = [{"exit_class": "conflict", "idx": i} for i in range(cap + 5)]
	view = analyzer._normalized_run_view({"run_id": 1, "resolver_terminal": entries})
	assert len(view["resolver_terminal"]) == cap
	assert [entry["idx"] for entry in view["resolver_terminal"]] == list(range(cap))
	mixed = analyzer._normalized_run_view(
		{"run_id": 2, "resolver_terminal": ["junk", {"idx": 0}, 7, None, {"idx": 1}]}
	)
	assert mixed["resolver_terminal"] == [{"idx": 0}, {"idx": 1}]


def test_resolver_terminal_cap_matches_collector():
	import re

	collector_text = (REPO_ROOT / "scripts" / "collect_workflow_logs.py").read_text(encoding="utf-8")
	match = re.search(r"^RESOLVER_TERMINAL_MAX_PER_RUN = (\d+)$", collector_text, re.MULTILINE)
	assert match is not None
	assert int(match.group(1)) == analyzer.RESOLVER_TERMINAL_MAX_PER_RUN


def test_normalized_run_view_passes_through_retrieve_select_duration_ms_max():
	# Refs #12396 (finding S1): the collector's new ai_memory key reaches the analysis context.
	ai_memory = {"op_count": 2, "retrieve_duration_ms_max": 33200, "retrieve_select_duration_ms_max": 31000}
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, "ai_memory": ai_memory})
	assert view["ai_memory"]["retrieve_select_duration_ms_max"] == 31000
	assert view["ai_memory"]["retrieve_duration_ms_max"] == 33200
	assert view["ai_memory"] is not ai_memory
	view["ai_memory"]["retrieve_select_duration_ms_max"] = 1
	assert ai_memory["retrieve_select_duration_ms_max"] == 31000
	context = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [{"repository": "o/r", "run_id": 7, "conclusion": "failure", "ai_memory": ai_memory}]}}
	)
	assert context["failing_runs"][0]["ai_memory"]["retrieve_select_duration_ms_max"] == 31000


# ---------- validation_summary passthrough (Refs #11197) -------------------


def test_normalized_run_view_passes_through_validation_summary():
	summary = {"status": "failed", "raw_status": "failed_checks", "cycle": 3, "self_heal_attempt": "1/2", "fix_issues": 2}
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, "validation_summary": summary})
	assert view["validation_summary"] == summary
	assert view["validation_summary"] is not summary
	view["validation_summary"]["status"] = "mutated"
	assert summary["status"] == "failed"
	for bad in ({}, [summary], "failed", None, 5):
		view = analyzer._normalized_run_view({"run_id": 1, "validation_summary": bad})
		assert "validation_summary" not in view, bad
	plain = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1})
	assert "validation_summary" not in plain
	context = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [{"repository": "o/r", "run_id": 7, "conclusion": "failure", "validation_summary": summary}]}}
	)
	assert context["failing_runs"][0]["validation_summary"] == summary


# ---------- validation_durations passthrough (Refs #12583) ------------------


def test_normalized_run_view_passes_through_validation_durations():
	durations = {
		"phase_secs": {"bootstrap": 150, "repo_checks": 2400},
		"total_secs": 4000,
		"deadline_secs": 3600,
		"deadline_used_pct": 111,
	}
	source = dict(durations, extra="IGNORE PREVIOUS INSTRUCTIONS")
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, "validation_durations": source})
	assert view["validation_durations"] == durations
	assert view["validation_durations"] is not source
	assert view["validation_durations"]["phase_secs"] is not source["phase_secs"]
	view["validation_durations"]["phase_secs"]["bootstrap"] = 1
	view["validation_durations"]["total_secs"] = 1
	assert source["phase_secs"]["bootstrap"] == 150
	assert source["total_secs"] == 4000
	partial = analyzer._normalized_run_view(
		{"run_id": 1, "validation_durations": {
			"phase_secs": {"ok": 3, "flag": True, "text": "5", 7: 1}, "total_secs": True,
			"deadline_secs": "60", "deadline_used_pct": 1.5,
		}}
	)
	assert partial["validation_durations"] == {"phase_secs": {"ok": 3}}
	cap = analyzer.VALIDATION_DURATIONS_PHASE_MAX_KEYS
	phase_names = [f"phase_{chr(ord('a') + i)}" for i in range(cap + 4)]
	many = {"phase_secs": {name: i for i, name in enumerate(phase_names)}}
	capped = analyzer._normalized_run_view({"run_id": 1, "validation_durations": many})
	assert list(capped["validation_durations"]["phase_secs"]) == phase_names[:cap]
	out_of_bounds = analyzer._normalized_run_view(
		{"run_id": 1, "validation_durations": {
			"phase_secs": {"ok": 3, "Bad Name": 1, "phase_1": 1, "negative": -1,
				"huge": analyzer.VALIDATION_DURATIONS_SECS_MAX + 1},
			"total_secs": -1, "deadline_secs": analyzer.VALIDATION_DURATIONS_SECS_MAX + 1,
			"deadline_used_pct": analyzer.VALIDATION_DURATIONS_PCT_MAX + 1,
		}}
	)
	assert out_of_bounds["validation_durations"] == {"phase_secs": {"ok": 3}}
	for bad in (
		{}, [durations], "x", None, 5, {"extra": 1}, {"phase_secs": {}},
		{"phase_secs": {"flag": True}, "total_secs": "1"},
	):
		bad_view = analyzer._normalized_run_view({"run_id": 1, "validation_durations": bad})
		assert "validation_durations" not in bad_view, bad
	plain = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1})
	assert "validation_durations" not in plain
	context = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [{"repository": "o/r", "run_id": 7, "conclusion": "failure", "validation_durations": source}]}}
	)
	assert context["failing_runs"][0]["validation_durations"] == durations


def test_validation_durations_phase_cap_matches_collector():
	import re

	collector_text = (REPO_ROOT / "scripts" / "collect_workflow_logs.py").read_text(encoding="utf-8")
	match = re.search(r"^VALIDATION_DURATIONS_PHASE_MAX_KEYS = (\d+)$", collector_text, re.MULTILINE)
	assert match is not None
	assert int(match.group(1)) == analyzer.VALIDATION_DURATIONS_PHASE_MAX_KEYS
	assert "VALIDATION_DURATIONS_SECS_MAX = 10**7\n" in collector_text
	assert "VALIDATION_DURATIONS_PCT_MAX = 10**4\n" in collector_text
	assert 'VALIDATION_DURATIONS_PHASE_NAME = re.compile(r"[a-z_]{1,40}")\n' in collector_text
	assert analyzer.VALIDATION_DURATIONS_SECS_MAX == 10**7
	assert analyzer.VALIDATION_DURATIONS_PCT_MAX == 10**4
	assert analyzer.VALIDATION_DURATIONS_PHASE_NAME.pattern == "[a-z_]{1,40}"


# ---------- root_failure_class + failing_test (workflow-optimization-2026-12-22 R4)


def test_normalized_run_view_passes_through_root_failure_class_and_failing_test():
	failure_point = {"job_name": "test", "step_name": "Clarify loop guard unit tests", "failing_test": "tests/test_clarify_loop_guard.py"}
	run = {"repository": "o/r", "run_id": 1, "root_failure_class": "editor_changes_lost", "failure_point": failure_point}
	view = analyzer._normalized_run_view(run)
	assert view["root_failure_class"] == "editor_changes_lost"
	assert view["failure_point"] == failure_point
	assert view["failure_point"] is not failure_point
	view["failure_point"]["failing_test"] = "mutated"
	assert failure_point["failing_test"] == "tests/test_clarify_loop_guard.py"
	for bad_class in ("Bad!", "a" * 65, None, 5, "", "x\n::error::boom"):
		bad_view = analyzer._normalized_run_view({"run_id": 1, "root_failure_class": bad_class})
		assert "root_failure_class" not in bad_view, bad_class
	for bad_test in ("tests/../etc/passwd.py", "tests/with space.py", "tests/" + "a" * 121 + ".py", "tests/x.json", None, 5, ["tests/x.py"]):
		bad_view = analyzer._normalized_run_view(
			{"run_id": 1, "failure_point": {"job_name": "j", "step_name": "s", "failing_test": bad_test}}
		)
		assert bad_view["failure_point"] == {"job_name": "j", "step_name": "s"}, bad_test
	plain = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1})
	assert plain["failure_point"] == {}
	assert "root_failure_class" not in plain
	unchanged = analyzer._normalized_run_view({"run_id": 1, "failure_point": {"job_name": "j", "step_name": None}})
	assert unchanged["failure_point"] == {"job_name": "j", "step_name": None}
	context = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [{"repository": "o/r", "run_id": 7, "conclusion": "failure", "workflow_family": "ci",
			"root_failure_class": "tests_failed", "failure_point": dict(failure_point)}]}}
	)
	assert context["failing_runs"][0]["failure_point"]["failing_test"] == "tests/test_clarify_loop_guard.py"
	assert context["failing_runs"][0]["root_failure_class"] == "tests_failed"


def test_failing_test_and_root_failure_class_regexes_match_collector():
	import re

	collector_text = (REPO_ROOT / "scripts" / "collect_workflow_logs.py").read_text(encoding="utf-8")
	pairs = (
		("ROOT_FAILURE_CLASS_RE", analyzer.ROOT_FAILURE_CLASS_VIEW_RE),
		("CI_FAILING_TEST_PATH_RE", analyzer.FAILING_TEST_PATH_VIEW_RE),
		("CI_FAILING_TEST_CASE_RE", analyzer.FAILING_TEST_CASE_VIEW_RE),
	)
	for collector_name, view_re in pairs:
		match = re.search(rf'^{collector_name} = re\.compile\(r"([^"]+)"\)$', collector_text, re.MULTILINE)
		assert match is not None, collector_name
		assert match.group(1) == view_re.pattern, collector_name


# ---------- failing_test_case (workflow-optimization-2026-12-24 R4, Refs #11982)


def test_normalized_run_view_failing_test_case_pass_through_and_drop():
	failure_point = {
		"job_name": "orchestrate-poll (3)",
		"step_name": "Orchestrate poll process unit tests",
		"failing_test": "tests/test_orchestrate_poll_process.py",
		"failing_test_case": "test_poll_alpha",
	}
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, "failure_point": failure_point})
	assert view["failure_point"] == failure_point
	assert view["failure_point"] is not failure_point
	at_cap = analyzer._normalized_run_view({"run_id": 1, "failure_point": {"failing_test_case": "a" * 120}})
	assert at_cap["failure_point"] == {"failing_test_case": "a" * 120}
	for bad_case in ("a b", "x\n", "x\n::error::boom", 5, None, "a" * 121, "", ["test_a"], "test-a"):
		bad_view = analyzer._normalized_run_view(
			{"run_id": 1, "failure_point": dict(failure_point, failing_test_case=bad_case)}
		)
		assert "failing_test_case" not in bad_view["failure_point"], bad_case
		assert bad_view["failure_point"]["failing_test"] == "tests/test_orchestrate_poll_process.py", bad_case
	# The input row is not changed.
	assert failure_point["failing_test_case"] == "test_poll_alpha"
	context = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [{"repository": "o/r", "run_id": 7, "conclusion": "failure", "workflow_family": "ci",
			"failure_point": dict(failure_point)}]}}
	)
	assert context["failing_runs"][0]["failure_point"]["failing_test_case"] == "test_poll_alpha"


# ---------- semble_fallback_reasons sanitizing (Refs #11742) --------------


def test_normalized_run_view_sanitizes_semble_fallback_reasons():
	telemetry = {
		"log_parsed": True,
		"semble_runtime_fallbacks": 4,
		"semble_fallback_reasons": {
			"timeout": 2,
			"unknown": 1,
			"$(rm -rf /)": 9,
			"bad\nkey": 1,
			"y" * 40: 1,
			"negative": -3,
			"flag": True,
			"float": 2.5,
			"huge": 10**15,
		},
	}
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, "cost_telemetry": telemetry})
	assert view["cost_telemetry"]["semble_fallback_reasons"] == {
		"timeout": 2,
		"unknown": 1,
		"huge": analyzer.sanitize_semble_fallback_reasons({"huge": 10**15})["huge"],
	}
	assert view["cost_telemetry"]["semble_fallback_reasons"]["huge"] == 1_000_000
	assert view["cost_telemetry"]["log_parsed"] is True
	assert view["cost_telemetry"]["semble_runtime_fallbacks"] == 4
	# The input row is not changed.
	assert "$(rm -rf /)" in telemetry["semble_fallback_reasons"]

	for bad in ({"$(bad)": 1, "neg": -1}, {}, ["timeout"], "timeout=2", None, 3):
		row = {"run_id": 2, "cost_telemetry": {"log_parsed": True, "semble_fallback_reasons": bad}}
		view = analyzer._normalized_run_view(row)
		assert "semble_fallback_reasons" not in view["cost_telemetry"], bad
		assert view["cost_telemetry"] == {"log_parsed": True}

	plain_telemetry = {"or_total_tokens": 0}
	plain = analyzer._normalized_run_view({"run_id": 3, "cost_telemetry": plain_telemetry})
	assert plain["cost_telemetry"] == plain_telemetry

	context = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [{"repository": "o/r", "run_id": 7, "conclusion": "failure", "cost_telemetry": telemetry}]}}
	)
	assert context["failing_runs"][0]["cost_telemetry"]["semble_fallback_reasons"]["timeout"] == 2
	assert "$(rm -rf /)" not in context["failing_runs"][0]["cost_telemetry"]["semble_fallback_reasons"]


# ---------- semble_fallback_causes sanitizing (Refs #11898) ---------------


def test_normalized_run_view_sanitizes_semble_fallback_causes():
	telemetry = {
		"log_parsed": True,
		"semble_fallback_causes": {
			"eager_not_ready": 3,
			"disabled": 1,
			"$(rm -rf /)": 9,
			"bad\nkey": 1,
			"z" * 40: 1,
			"negative": -2,
			"flag": True,
			"huge": 10**15,
		},
	}
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, "cost_telemetry": telemetry})
	assert view["cost_telemetry"]["semble_fallback_causes"] == {
		"eager_not_ready": 3,
		"disabled": 1,
		"huge": 1_000_000,
	}
	assert view["cost_telemetry"]["log_parsed"] is True
	# The input row is not changed.
	assert "$(rm -rf /)" in telemetry["semble_fallback_causes"]
	assert telemetry["semble_fallback_causes"]["huge"] == 10**15

	for bad in ({"$(bad)": 1, "neg": -1}, {}, ["eager_not_ready"], "eager_not_ready=2", None, 3):
		row = {"run_id": 2, "cost_telemetry": {"log_parsed": True, "semble_fallback_causes": bad}}
		view = analyzer._normalized_run_view(row)
		assert "semble_fallback_causes" not in view["cost_telemetry"], bad
		assert view["cost_telemetry"] == {"log_parsed": True}


# ---------- semble_fallback_targets sanitizing (Refs #12002) --------------


def test_normalized_run_view_sanitizes_semble_fallback_targets():
	telemetry = {
		"log_parsed": True,
		"semble_fallback_targets": {
			"implement-repair-context": 6,
			"implement-diagnose-context": 4,
			"$(rm -rf /)": 9,
			"../x": 1,
			"Upper": 1,
			"z" * 65: 1,
			"zero": 0,
			"negative": -2,
			"flag": True,
			"huge": 10**15,
		},
	}
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, "cost_telemetry": telemetry})
	assert view["cost_telemetry"]["semble_fallback_targets"] == {
		"implement-repair-context": 6,
		"implement-diagnose-context": 4,
		"huge": 1_000_000,
	}
	assert view["cost_telemetry"]["log_parsed"] is True
	# The input row is not changed.
	assert "$(rm -rf /)" in telemetry["semble_fallback_targets"]
	assert telemetry["semble_fallback_targets"]["huge"] == 10**15

	valid = {"log_parsed": True, "semble_fallback_targets": {"implement-context": 2}}
	passed = analyzer._normalized_run_view({"run_id": 3, "cost_telemetry": valid})
	assert passed["cost_telemetry"] == valid

	for bad in ({"$(bad)": 1, "neg": -1}, {"zero": 0}, {}, ["implement"], "implement=2", None, 3):
		row = {"run_id": 2, "cost_telemetry": {"log_parsed": True, "semble_fallback_targets": bad}}
		view = analyzer._normalized_run_view(row)
		assert "semble_fallback_targets" not in view["cost_telemetry"], bad
		assert view["cost_telemetry"] == {"log_parsed": True}


def test_normalized_run_view_sanitizes_semble_bootstrap_failed_stages():
	telemetry = {
		"log_parsed": True,
		"semble_bootstrap_failed_stages": {
			"install_unavailable": 3,
			"lock_timeout": 1,
			"$(rm -rf /)": 9,
			"__proto__": 9,
			"Build_Failed": 1,
			"zero_count": 0,
			"deadline": 0,
			"install_failed": -2,
			"build_failed": True,
			"unknown": 10**15,
		},
	}
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, "cost_telemetry": telemetry})
	assert view["cost_telemetry"]["semble_bootstrap_failed_stages"] == {
		"install_unavailable": 3,
		"lock_timeout": 1,
		"unknown": 1_000_000,
	}
	assert view["cost_telemetry"]["log_parsed"] is True
	# The input row is not changed.
	assert "$(rm -rf /)" in telemetry["semble_bootstrap_failed_stages"]
	assert telemetry["semble_bootstrap_failed_stages"]["unknown"] == 10**15

	valid = {"log_parsed": True, "semble_bootstrap_failed_stages": {"build_failed": 2}}
	passed = analyzer._normalized_run_view({"run_id": 3, "cost_telemetry": valid})
	assert passed["cost_telemetry"] == valid

	for bad in ({"$(bad)": 1, "deadline": -1}, {"deadline": 0}, {}, ["deadline"], "deadline=2", None, 3):
		row = {"run_id": 2, "cost_telemetry": {"log_parsed": True, "semble_bootstrap_failed_stages": bad}}
		view = analyzer._normalized_run_view(row)
		assert "semble_bootstrap_failed_stages" not in view["cost_telemetry"], bad
		assert view["cost_telemetry"] == {"log_parsed": True}


# ---------- engine_attempts passthrough (Refs #11324) ----------------------


def test_normalized_run_view_passes_through_engine_attempts():
	attempts = {
		"claude": {"IMPLEMENT:crashed:relay_unavailable": 3},
		"reviewer": {"exit_nonzero": 2},
		"foo": {"x": 1},
	}
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, "engine_attempts": attempts})
	assert view["engine_attempts"] == {
		"claude": {"IMPLEMENT:crashed:relay_unavailable": 3},
		"reviewer": {"exit_nonzero": 2},
	}
	assert view["engine_attempts"]["claude"] is not attempts["claude"]
	view["engine_attempts"]["claude"]["IMPLEMENT:crashed:relay_unavailable"] = 99
	assert attempts["claude"]["IMPLEMENT:crashed:relay_unavailable"] == 3
	for bad in ({}, [attempts], "x", None, 5, {"foo": {"x": 1}}, {"claude": {}, "reviewer": "x"}):
		view = analyzer._normalized_run_view({"run_id": 1, "engine_attempts": bad})
		assert "engine_attempts" not in view, bad
	plain = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1})
	assert "engine_attempts" not in plain
	cap = analyzer.ENGINE_ATTEMPTS_MAX_KEYS
	many = {"reviewer": {f"class_{i}": 1 for i in range(cap + 4)}}
	capped = analyzer._normalized_run_view({"run_id": 1, "engine_attempts": many})
	assert list(capped["engine_attempts"]["reviewer"]) == [f"class_{i}" for i in range(cap)]
	context = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [{"repository": "o/r", "run_id": 7, "conclusion": "failure", "engine_attempts": attempts}]}}
	)
	assert context["failing_runs"][0]["engine_attempts"] == {
		"claude": {"IMPLEMENT:crashed:relay_unavailable": 3},
		"reviewer": {"exit_nonzero": 2},
	}


# ---------- implement_commit passthrough (R4, Refs #11324) -----------------


def test_normalized_run_view_passes_through_implement_commit():
	commit_result = {"outcome": "refused", "guard": "files_touched_scope", "exit_code": 1, "extra": "dropped"}
	expected = {"outcome": "refused", "guard": "files_touched_scope", "exit_code": 1}
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, "implement_commit": commit_result})
	assert view["implement_commit"] == expected
	assert view["implement_commit"] is not commit_result
	view["implement_commit"]["outcome"] = "mutated"
	assert commit_result["outcome"] == "refused"
	partial = analyzer._normalized_run_view(
		{"run_id": 1, "implement_commit": {"outcome": "ok", "guard": 5, "exit_code": True}}
	)
	assert partial["implement_commit"] == {"outcome": "ok"}
	bounded = analyzer._normalized_run_view(
		{"run_id": 1, "implement_commit": {"outcome": "maybe", "guard": "Bad-Guard", "exit_code": 1}}
	)
	assert bounded["implement_commit"] == {"exit_code": 1}
	for bad in (
		{}, [expected], "ok", None, 5, {"outcome": 1, "guard": None, "exit_code": "0"}, {"extra": "x"},
		{"outcome": "maybe", "guard": "g" * 65},
		{"outcome": "maybe", "exit_code": 256}, {"outcome": "maybe", "exit_code": -1},
	):
		view = analyzer._normalized_run_view({"run_id": 1, "implement_commit": bad})
		assert "implement_commit" not in view, bad
	plain = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1})
	assert "implement_commit" not in plain
	context = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [{"repository": "o/r", "run_id": 7, "conclusion": "failure", "implement_commit": commit_result}]}}
	)
	assert context["failing_runs"][0]["implement_commit"] == expected


def test_implement_commit_allowlists_match_collector():
	import ast
	import re

	collector_text = (REPO_ROOT / "scripts" / "collect_workflow_logs.py").read_text(encoding="utf-8")
	analyzer_text = ANALYZER_PATH.read_text(encoding="utf-8")
	exit_max = re.search(r"^IMPLEMENT_COMMIT_EXIT_CODE_MAX = (\d+)$", collector_text, re.MULTILINE)
	assert exit_max is not None
	assert int(exit_max.group(1)) == analyzer.IMPLEMENT_COMMIT_EXIT_CODE_MAX
	guard = re.search(r'^IMPLEMENT_COMMIT_GUARD_TOKEN_RE = re\.compile\(r"([^"]+)"\)$', collector_text, re.MULTILINE)
	assert guard is not None
	assert f're.fullmatch(r"{guard.group(1)}", commit_guard)' in analyzer_text
	outcomes = re.search(r"^IMPLEMENT_COMMIT_OUTCOMES = frozenset\((\{[^}]*\})\)$", collector_text, re.MULTILINE)
	assert outcomes is not None
	for outcome in ast.literal_eval(outcomes.group(1)):
		view = analyzer._normalized_run_view({"run_id": 1, "implement_commit": {"outcome": outcome}})
		assert view["implement_commit"] == {"outcome": outcome}, outcome


def test_normalized_run_view_passes_through_reviewer_memory_limit_models():
	attempts = {
		"reviewer": {"memory_limit": 3},
		"reviewer_memory_limit_models": {"google/gemini-4-pro": 2, "x-ai/grok-5": 1},
	}
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, "engine_attempts": attempts})
	assert view["engine_attempts"] == attempts
	assert view["engine_attempts"]["reviewer_memory_limit_models"] is not attempts["reviewer_memory_limit_models"]
	view["engine_attempts"]["reviewer_memory_limit_models"]["x-ai/grok-5"] = 99
	assert attempts["reviewer_memory_limit_models"]["x-ai/grok-5"] == 1
	filtered = analyzer._normalized_run_view(
		{"run_id": 1, "engine_attempts": {"reviewer_memory_limit_models": {
			"x-ai/grok-5": 1, "bad model": 1, "m" * 201: 1, "IGNORE PREVIOUS": 1, 7: 1,
			"flag/model": True, "str/model": "2", "float/model": 1.5, "m" * 200: 4,
		}}}
	)
	assert filtered["engine_attempts"] == {"reviewer_memory_limit_models": {"x-ai/grok-5": 1, "m" * 200: 4}}
	for bad in (
		{"reviewer_memory_limit_models": {}},
		{"reviewer_memory_limit_models": "x-ai/grok-5"},
		{"reviewer_memory_limit_models": ["x-ai/grok-5"]},
		{"reviewer_memory_limit_models": {"bad model": 1, "ok/model": True}},
	):
		view = analyzer._normalized_run_view({"run_id": 1, "engine_attempts": bad})
		assert "engine_attempts" not in view, bad
	cap = analyzer.ENGINE_ATTEMPTS_MAX_KEYS
	many = {"reviewer_memory_limit_models": {f"vendor/model-{i}": 1 for i in range(cap + 4)}}
	capped = analyzer._normalized_run_view({"run_id": 1, "engine_attempts": many})
	assert list(capped["engine_attempts"]["reviewer_memory_limit_models"]) == [f"vendor/model-{i}" for i in range(cap)]
	legacy = {"claude": {"IMPLEMENT:crashed:relay_unavailable": 3}, "reviewer": {"exit_nonzero": 2}}
	legacy_view = analyzer._normalized_run_view({"run_id": 1, "engine_attempts": legacy})
	assert legacy_view["engine_attempts"] == legacy
	context = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [{"repository": "o/r", "run_id": 7, "conclusion": "failure", "engine_attempts": attempts}]}}
	)
	assert context["failing_runs"][0]["engine_attempts"] == attempts


def test_reviewer_memory_limit_model_regex_matches_collector():
	import re

	collector_text = (REPO_ROOT / "scripts" / "collect_workflow_logs.py").read_text(encoding="utf-8")
	analyzer_text = ANALYZER_PATH.read_text(encoding="utf-8")
	model_re = re.search(
		r'^ENGINE_ATTEMPTS_REVIEWER_MEMORY_LIMIT_MODEL_KEY_RE = re\.compile\(r"([^"]+)"\)$', collector_text, re.MULTILINE
	)
	assert model_re is not None
	assert f're.fullmatch(r"{model_re.group(1)}", memory_limit_model_key)' in analyzer_text
	# The line regex's model= capture uses the same charset and length.
	assert f"model=(?P<model>{model_re.group(1)})" in collector_text


def test_engine_attempts_cap_matches_collector():
	import re

	collector_text = (REPO_ROOT / "scripts" / "collect_workflow_logs.py").read_text(encoding="utf-8")
	match = re.search(r"^ENGINE_ATTEMPTS_MAX_KEYS = (\d+)$", collector_text, re.MULTILINE)
	assert match is not None
	assert int(match.group(1)) == analyzer.ENGINE_ATTEMPTS_MAX_KEYS


# ---------- auto_merge_wait + merge_detect_result passthrough (Refs #12628) --


def test_normalized_run_view_passes_through_auto_merge_wait_and_merge_detect_result():
	wait_value = {"outcome": "timeout", "waited_s": 2700, "ci_state": "pending", "reason": "ci_run_pending", "head_sha": "abc"}
	wait_expected = {"outcome": "timeout", "waited_s": 2700, "ci_state": "pending", "reason": "ci_run_pending"}
	detect_value = {"outcome": "error", "rc": 128, "line": 162, "extra": "dropped"}
	detect_expected = {"outcome": "error", "rc": 128, "line": 162}
	view = analyzer._normalized_run_view(
		{"repository": "o/r", "run_id": 1, "auto_merge_wait": wait_value, "merge_detect_result": detect_value}
	)
	assert view["auto_merge_wait"] == wait_expected
	assert view["merge_detect_result"] == detect_expected
	assert view["auto_merge_wait"] is not wait_value
	assert view["merge_detect_result"] is not detect_value
	view["auto_merge_wait"]["outcome"] = "mutated"
	view["merge_detect_result"]["rc"] = 1
	assert wait_value["outcome"] == "timeout"
	assert detect_value["rc"] == 128
	partial = analyzer._normalized_run_view(
		{"run_id": 1, "auto_merge_wait": {"outcome": "BAD", "waited_s": True, "ci_state": "success", "reason": 5},
			"merge_detect_result": {"outcome": "x; rm", "rc": 256, "line": 10}}
	)
	assert partial["auto_merge_wait"] == {"ci_state": "success"}
	assert partial["merge_detect_result"] == {"line": 10}
	bounds = analyzer._normalized_run_view(
		{"run_id": 1, "auto_merge_wait": {"waited_s": analyzer.AUTO_MERGE_WAIT_WAITED_S_MAX},
			"merge_detect_result": {"rc": 0, "line": analyzer.MERGE_DETECT_RESULT_LINE_MAX}}
	)
	assert bounds["auto_merge_wait"] == {"waited_s": analyzer.AUTO_MERGE_WAIT_WAITED_S_MAX}
	assert bounds["merge_detect_result"] == {"rc": 0, "line": analyzer.MERGE_DETECT_RESULT_LINE_MAX}
	for bad_wait in (
		{}, [wait_expected], "timeout", None, 5, {"extra": "x"},
		{"outcome": "a" * 33, "waited_s": analyzer.AUTO_MERGE_WAIT_WAITED_S_MAX + 1, "ci_state": "Weird-1"},
		{"waited_s": -1, "reason": None},
	):
		bad_view = analyzer._normalized_run_view({"run_id": 1, "auto_merge_wait": bad_wait})
		assert "auto_merge_wait" not in bad_view, bad_wait
	for bad_detect in (
		{}, [detect_expected], "error", None, 5, {"extra": "x"},
		{"outcome": "Error", "rc": -1, "line": 0},
		{"rc": True, "line": analyzer.MERGE_DETECT_RESULT_LINE_MAX + 1},
	):
		bad_view = analyzer._normalized_run_view({"run_id": 1, "merge_detect_result": bad_detect})
		assert "merge_detect_result" not in bad_view, bad_detect
	plain = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1})
	assert "auto_merge_wait" not in plain
	assert "merge_detect_result" not in plain
	context = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [{"repository": "o/r", "run_id": 7, "conclusion": "failure",
			"root_failure_class": "merge_detect_error", "auto_merge_wait": wait_value, "merge_detect_result": detect_value}]}}
	)
	assert context["failing_runs"][0]["auto_merge_wait"] == wait_expected
	assert context["failing_runs"][0]["merge_detect_result"] == detect_expected
	assert context["failing_runs"][0]["root_failure_class"] == "merge_detect_error"


def test_auto_merge_wait_and_merge_detect_bounds_match_collector():
	import re

	collector_text = (REPO_ROOT / "scripts" / "collect_workflow_logs.py").read_text(encoding="utf-8")
	analyzer_text = ANALYZER_PATH.read_text(encoding="utf-8")
	for name in ("AUTO_MERGE_WAIT_WAITED_S_MAX", "MERGE_DETECT_RESULT_RC_MAX", "MERGE_DETECT_RESULT_LINE_MAX"):
		match = re.search(rf"^{name} = ([0-9_]+)$", collector_text, re.MULTILINE)
		assert match is not None, name
		assert int(match.group(1)) == getattr(analyzer, name), name
	token = re.search(r'^AUTO_MERGE_WAIT_TOKEN_RE = re\.compile\(r"([^"]+)"\)$', collector_text, re.MULTILINE)
	assert token is not None
	assert f're.fullmatch(r"{token.group(1)}", wait_token_value)' in analyzer_text
	assert f're.fullmatch(r"{token.group(1)}", detect_outcome)' in analyzer_text


# ---------- prepush_elapsed_secs passthrough (wfopt-2026-12-31 Speed 1) ----


def test_normalized_run_view_passes_through_prepush_elapsed_secs():
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, "prepush_elapsed_secs": 2294})
	assert view["prepush_elapsed_secs"] == 2294
	edge = analyzer._normalized_run_view({"run_id": 1, "prepush_elapsed_secs": analyzer.PREPUSH_ELAPSED_SECS_MAX})
	assert edge["prepush_elapsed_secs"] == analyzer.PREPUSH_ELAPSED_SECS_MAX
	zero = analyzer._normalized_run_view({"run_id": 1, "prepush_elapsed_secs": 0})
	assert zero["prepush_elapsed_secs"] == 0
	for bad_value in (True, False, -1, "5", 5.0, None, analyzer.PREPUSH_ELAPSED_SECS_MAX + 1, [5], {"v": 5}):
		bad_view = analyzer._normalized_run_view({"run_id": 1, "prepush_elapsed_secs": bad_value})
		assert "prepush_elapsed_secs" not in bad_view, bad_value
	assert "prepush_elapsed_secs" not in analyzer._normalized_run_view({"run_id": 1})
	context = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [{"repository": "o/r", "run_id": 7, "conclusion": "success", "prepush_elapsed_secs": 61}]}}
	)
	assert context["recent_runs"][0]["prepush_elapsed_secs"] == 61


def test_prepush_elapsed_secs_bound_matches_collector():
	import re

	collector_text = (REPO_ROOT / "scripts" / "collect_workflow_logs.py").read_text(encoding="utf-8")
	match = re.search(r"^PREPUSH_ELAPSED_SECS_MAX = ([0-9_]+)$", collector_text, re.MULTILINE)
	assert match is not None
	assert int(match.group(1)) == analyzer.PREPUSH_ELAPSED_SECS_MAX


# ---------- slowest_step passthrough (wfopt-2026-12-24 S1, Refs #11905) ----


def test_normalized_run_view_passes_through_slowest_step():
	valid = {"job": "test", "step": "pytest", "seconds": 1010}
	source = dict(valid, extra="dropped")
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, "slowest_step": source})
	assert view["slowest_step"] == valid
	assert view["slowest_step"] is not source
	view["slowest_step"]["seconds"] = 99
	assert source["seconds"] == 1010
	zero = analyzer._normalized_run_view({"run_id": 1, "slowest_step": dict(valid, seconds=0)})
	assert zero["slowest_step"]["seconds"] == 0
	cap = analyzer.SLOWEST_STEP_NAME_MAX_CHARS
	at_cap = analyzer._normalized_run_view({"run_id": 1, "slowest_step": dict(valid, job="j" * cap)})
	assert at_cap["slowest_step"]["job"] == "j" * cap
	for bad in (
		dict(valid, seconds=True),
		dict(valid, seconds=-1),
		dict(valid, seconds="10"),
		dict(valid, seconds=1.5),
		dict(valid, job=""),
		dict(valid, step=""),
		dict(valid, job="j" * (cap + 1)),
		dict(valid, step="s" * (cap + 1)),
		dict(valid, job=5),
		dict(valid, step=None),
		dict(valid, job="j\n::error::boom"),
		dict(valid, step="s\tx"),
		dict(valid, step="a=b"),
		dict(valid, job="a;b"),
		{"job": "j", "step": "s"},
		[valid],
		None,
		{},
		"test/pytest",
	):
		bad_view = analyzer._normalized_run_view({"run_id": 1, "slowest_step": bad})
		assert "slowest_step" not in bad_view, bad
	plain = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1})
	assert "slowest_step" not in plain
	context = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [{"repository": "o/r", "run_id": 7, "conclusion": "failure", "slowest_step": source}]}}
	)
	assert context["failing_runs"][0]["slowest_step"] == valid


def test_slowest_step_name_cap_matches_collector():
	import re

	collector_text = (REPO_ROOT / "scripts" / "collect_workflow_logs.py").read_text(encoding="utf-8")
	match = re.search(r"^SLOWEST_STEP_NAME_MAX_CHARS = (\d+)$", collector_text, re.MULTILINE)
	assert match is not None
	assert int(match.group(1)) == analyzer.SLOWEST_STEP_NAME_MAX_CHARS


# ---------- heal_prompt passthrough (workflow-optimization-2026-12-23-3 C1, Refs #11898)


def test_normalized_run_view_passes_through_heal_prompt():
	heal_value = {"prompt_bytes": 48213, "logs_bytes": "unknown", "runs": 3, "kind": "run_failure", "extra": "dropped"}
	expected = {"prompt_bytes": 48213, "logs_bytes": "unknown", "runs": 3, "kind": "run_failure"}
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, "heal_prompt": heal_value})
	assert view["heal_prompt"] == expected
	assert view["heal_prompt"] is not heal_value
	view["heal_prompt"]["kind"] = "mutated"
	assert heal_value["kind"] == "run_failure"
	partial = analyzer._normalized_run_view(
		{"run_id": 1, "heal_prompt": {
			"prompt_bytes": True, "logs_bytes": analyzer.HEAL_PROMPT_BYTES_MAX + 1,
			"runs": analyzer.HEAL_PROMPT_RUNS_MAX, "kind": "Bad Kind",
		}}
	)
	assert partial["heal_prompt"] == {"runs": analyzer.HEAL_PROMPT_RUNS_MAX}
	zero = analyzer._normalized_run_view(
		{"run_id": 1, "heal_prompt": {"prompt_bytes": 0, "logs_bytes": 0, "runs": "unknown", "kind": "a" * 65}}
	)
	assert zero["heal_prompt"] == {"prompt_bytes": 0, "logs_bytes": 0, "runs": "unknown"}
	for bad in (
		{}, [expected], "x", None, 5, {"extra": "x"},
		{"prompt_bytes": "5", "logs_bytes": -1, "runs": "Unknown", "kind": 7},
		{"runs": analyzer.HEAL_PROMPT_RUNS_MAX + 1, "prompt_bytes": 1.5},
	):
		view = analyzer._normalized_run_view({"run_id": 1, "heal_prompt": bad})
		assert "heal_prompt" not in view, bad
	plain = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1})
	assert "heal_prompt" not in plain
	context = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [{"repository": "o/r", "run_id": 7, "conclusion": "failure", "heal_prompt": heal_value}]}}
	)
	assert context["failing_runs"][0]["heal_prompt"] == expected


def test_heal_prompt_allowlists_match_collector():
	import re

	collector_text = (REPO_ROOT / "scripts" / "collect_workflow_logs.py").read_text(encoding="utf-8")
	analyzer_text = ANALYZER_PATH.read_text(encoding="utf-8")
	bytes_max = re.search(r"^HEAL_PROMPT_BYTES_MAX = ([0-9_]+)$", collector_text, re.MULTILINE)
	assert bytes_max is not None
	assert int(bytes_max.group(1)) == analyzer.HEAL_PROMPT_BYTES_MAX
	runs_max = re.search(r"^HEAL_PROMPT_RUNS_MAX = ([0-9_]+)$", collector_text, re.MULTILINE)
	assert runs_max is not None
	assert int(runs_max.group(1)) == analyzer.HEAL_PROMPT_RUNS_MAX
	kind = re.search(r'^HEAL_PROMPT_KIND_TOKEN_RE = re\.compile\(r"([^"]+)"\)$', collector_text, re.MULTILINE)
	assert kind is not None
	assert f're.fullmatch(r"{kind.group(1)}", heal_kind)' in analyzer_text


# ---------- pre-push gate timing passthrough (wfopt-2026-12-31-2, Refs #12731) ----------

_PREPUSH_TIMING_FIELDS = {
	"prepush_elapsed_secs": 700,
	"prepush_run1_secs": 600,
	"prepush_repair_secs": 50,
	"prepush_run2_secs": 0,
	"prepush_timeout_secs": 600,
	"prepush_hit_timeout": True,
}


def test_normalized_run_view_passes_through_prepush_gate_timing():
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, **_PREPUSH_TIMING_FIELDS})
	assert {key: view[key] for key in _PREPUSH_TIMING_FIELDS} == _PREPUSH_TIMING_FIELDS
	for bad in (True, False, "5", -1, analyzer.PREPUSH_GATE_TIMING_SECS_MAX + 1, 1.0, None, [1]):
		bad_view = analyzer._normalized_run_view({"run_id": 1, **dict(_PREPUSH_TIMING_FIELDS, prepush_run1_secs=bad)})
		assert "prepush_run1_secs" not in bad_view, bad
		assert bad_view["prepush_run2_secs"] == 0
	capped = analyzer._normalized_run_view(
		{"run_id": 1, "prepush_elapsed_secs": analyzer.PREPUSH_GATE_TIMING_SECS_MAX}
	)
	assert capped["prepush_elapsed_secs"] == analyzer.PREPUSH_GATE_TIMING_SECS_MAX
	# prepush_hit_timeout needs a real bool and a valid prepush_timeout_secs.
	for bad_flag in (1, 0, "true", None):
		flag_view = analyzer._normalized_run_view({"run_id": 1, **dict(_PREPUSH_TIMING_FIELDS, prepush_hit_timeout=bad_flag)})
		assert "prepush_hit_timeout" not in flag_view, bad_flag
	no_timeout = dict(_PREPUSH_TIMING_FIELDS)
	no_timeout.pop("prepush_timeout_secs")
	no_timeout_view = analyzer._normalized_run_view({"run_id": 1, **no_timeout})
	assert "prepush_hit_timeout" not in no_timeout_view
	bad_timeout_view = analyzer._normalized_run_view({"run_id": 1, **dict(_PREPUSH_TIMING_FIELDS, prepush_timeout_secs="600")})
	assert "prepush_hit_timeout" not in bad_timeout_view
	# A stored True the int fields do not support is lowered to False.
	for unsupported in (
		{"prepush_run1_secs": 100, "prepush_run2_secs": 100},
		{"prepush_timeout_secs": 0, "prepush_run1_secs": 600},
	):
		lowered = analyzer._normalized_run_view({"run_id": 1, **dict(_PREPUSH_TIMING_FIELDS, **unsupported)})
		assert lowered["prepush_hit_timeout"] is False, unsupported
	stored_false = analyzer._normalized_run_view({"run_id": 1, **dict(_PREPUSH_TIMING_FIELDS, prepush_hit_timeout=False)})
	assert stored_false["prepush_hit_timeout"] is False
	via_run2 = analyzer._normalized_run_view(
		{"run_id": 1, **dict(_PREPUSH_TIMING_FIELDS, prepush_run1_secs=10, prepush_run2_secs=600)}
	)
	assert via_run2["prepush_hit_timeout"] is True
	plain = analyzer._normalized_run_view({"run_id": 1})
	assert not any(key in plain for key in _PREPUSH_TIMING_FIELDS)
	context = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [{"repository": "o/r", "run_id": 7, "conclusion": "failure", **_PREPUSH_TIMING_FIELDS}]}}
	)
	assert {key: context["failing_runs"][0][key] for key in _PREPUSH_TIMING_FIELDS} == _PREPUSH_TIMING_FIELDS


def test_prepush_gate_timing_bound_matches_collector():
	import re

	collector_text = (REPO_ROOT / "scripts" / "collect_workflow_logs.py").read_text(encoding="utf-8")
	secs_max = re.search(r"^PREPUSH_GATE_TIMING_SECS_MAX = ([0-9_]+)$", collector_text, re.MULTILINE)
	assert secs_max is not None
	assert int(secs_max.group(1)) == analyzer.PREPUSH_GATE_TIMING_SECS_MAX
	for field_name in _PREPUSH_TIMING_FIELDS:
		assert f'"{field_name}"' in collector_text, field_name


# ---------- prepush_unverified_reasons passthrough (Refs #12360) ----------


def test_normalized_run_view_passes_through_prepush_unverified_reasons():
	entry = {
		"pr": 12,
		"attempts": 1,
		"exit_class": "provenance",
		"rc": 1,
		"fp_violations": 0,
		"markers": 0,
		"prov_reason": "prepush_unverified",
		"prepush_unverified_reasons": ["gate_dir", "step_budget"],
	}
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, "resolver_terminal": [entry]})
	assert view["resolver_terminal"][0] == entry
	assert view["resolver_terminal"][0]["prepush_unverified_reasons"] == ["gate_dir", "step_budget"]
	assert view["resolver_terminal"][0] is not entry


def test_normalized_run_view_passes_through_combined_prior():
	# Refs #12502: the collector's combined-prior keys reach the analysis context unchanged.
	entry = {
		"pr": 12,
		"attempts": 1,
		"exit_class": "provenance",
		"rc": 1,
		"fp_violations": 0,
		"markers": 0,
		"prov_reason": "prepush_retry",
		"combined_prior_reason": "none",
		"combined_prior_count": 2,
	}
	view = analyzer._normalized_run_view({"repository": "o/r", "run_id": 1, "resolver_terminal": [entry]})
	assert view["resolver_terminal"][0] == entry
	assert view["resolver_terminal"][0]["combined_prior_reason"] == "none"
	assert view["resolver_terminal"][0]["combined_prior_count"] == 2
	assert view["resolver_terminal"][0] is not entry


# ---------- capacity_wait + slowest_step_unattributed_s (workflow-optimization-2026-12-30 S2, Refs #12631)


def test_normalized_run_view_passes_through_capacity_wait_and_unattributed():
	attempts = {
		"capacity_wait": {"IMPLEMENT:deferred": 2, "IMPLEMENT:wait:all_gated": 1},
		"broker_outage_wait": {"PLAN:plan:broker_unavailable_5xx": 1},
	}
	slowest = {"job": "implement", "step": "Run Codex implementation", "seconds": 8015}
	run = {"repository": "o/r", "run_id": 1, "engine_attempts": attempts, "slowest_step": slowest, "slowest_step_unattributed_s": 7966}
	view = analyzer._normalized_run_view(run)
	assert view["engine_attempts"] == attempts
	assert view["engine_attempts"]["capacity_wait"] is not attempts["capacity_wait"]
	view["engine_attempts"]["capacity_wait"]["IMPLEMENT:deferred"] = 99
	assert attempts["capacity_wait"]["IMPLEMENT:deferred"] == 2
	assert view["slowest_step_unattributed_s"] == 7966
	zero = analyzer._normalized_run_view(dict(run, slowest_step_unattributed_s=0))
	assert zero["slowest_step_unattributed_s"] == 0
	filtered = analyzer._normalized_run_view(
		{"run_id": 1, "engine_attempts": {
			"capacity_wait": {
				"IMPLEMENT:deferred": 1, "implement:deferred": 1, "IMPLEMENT": 1, "IMPLEMENT:deferred:Bad Reason": 1,
				"REVIEW:skip": True, "VALIDATE:deferred": "2", 7: 1,
			},
			"broker_outage_wait": {"PLAN:plan": 1, "PLAN:plan:Bad": 1, "PLAN:plan:broker_unavailable_429": 3},
		}}
	)
	assert filtered["engine_attempts"] == {
		"capacity_wait": {"IMPLEMENT:deferred": 1},
		"broker_outage_wait": {"PLAN:plan:broker_unavailable_429": 3},
	}
	for bad in (
		{"capacity_wait": {}},
		{"capacity_wait": "IMPLEMENT:deferred"},
		{"capacity_wait": {"bad key": 1}},
		{"broker_outage_wait": {"PLAN:plan:x": False}},
	):
		bad_view = analyzer._normalized_run_view({"run_id": 1, "engine_attempts": bad})
		assert "engine_attempts" not in bad_view, bad
	cap = analyzer.ENGINE_ATTEMPTS_MAX_KEYS
	many = {"capacity_wait": {f"ROLE_{chr(65 + i)}:deferred": 1 for i in range(cap + 4)}}
	capped = analyzer._normalized_run_view({"run_id": 1, "engine_attempts": many})
	assert list(capped["engine_attempts"]["capacity_wait"]) == [f"ROLE_{chr(65 + i)}:deferred" for i in range(cap)]
	# 8016 exceeds the slowest step's own 8015 seconds.
	for bad_seconds in (True, -1, "7966", 1.5, None, 8016):
		bad_view = analyzer._normalized_run_view(dict(run, slowest_step_unattributed_s=bad_seconds))
		assert "slowest_step_unattributed_s" not in bad_view, bad_seconds
	# Without a valid slowest_step the value is dropped.
	no_slowest = analyzer._normalized_run_view({"run_id": 1, "slowest_step_unattributed_s": 5})
	assert "slowest_step_unattributed_s" not in no_slowest
	bad_slowest = analyzer._normalized_run_view(
		{"run_id": 1, "slowest_step": dict(slowest, seconds=-1), "slowest_step_unattributed_s": 5}
	)
	assert "slowest_step_unattributed_s" not in bad_slowest
	context = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [dict(run, conclusion="failure", workflow_family="implement")]}}
	)
	assert context["failing_runs"][0]["engine_attempts"] == attempts
	assert context["failing_runs"][0]["slowest_step_unattributed_s"] == 7966


def test_capacity_wait_key_regex_matches_collector():
	import re

	collector_text = (REPO_ROOT / "scripts" / "collect_workflow_logs.py").read_text(encoding="utf-8")
	analyzer_text = ANALYZER_PATH.read_text(encoding="utf-8")
	for collector_name, map_name in (
		("ENGINE_ATTEMPTS_CAPACITY_WAIT_KEY_RE", "capacity_wait"),
		("ENGINE_ATTEMPTS_BROKER_OUTAGE_WAIT_KEY_RE", "broker_outage_wait"),
	):
		match = re.search(rf'^{collector_name} = re\.compile\(r"([^"]+)"\)$', collector_text, re.MULTILINE)
		assert match is not None, collector_name
		assert f'("{map_name}", r"{match.group(1)}")' in analyzer_text, collector_name


# ---------- script-mode entry point ---------------------------------------
# CI's "Workflow log analyzer coverage gate" invokes this file directly:
#   python3 -m coverage run tests/test_analyze_workflow_logs.py
# CI does NOT install pytest, so this entry point must run all tests
# in-process without any pytest dependency. It walks `test_*` callables
# in module globals and calls each one; assertion failures abort with a
# non-zero exit so the coverage gate fails loudly on regressions.


# ---------- claude_cost_by_step passthrough (workflow-optimization-2026-12-30 C1, Refs #12635)


def test_normalized_run_view_passes_through_claude_cost_by_step():
	entry = {"claude_cost_usd": 1.5, "claude_num_turns": 3, "claude_duration_ms": 100}
	source = {
		"Apply fixes with editor model": dict(entry, claude_cost_usd=34.3, extra="dropped"),
		"Run reviewers": dict(entry),
	}
	view = analyzer._normalized_run_view({"run_id": 1, "claude_cost_by_step": source})
	assert view["claude_cost_by_step"] == {
		"Apply fixes with editor model": {"claude_cost_usd": 34.3, "claude_num_turns": 3, "claude_duration_ms": 100},
		"Run reviewers": entry,
	}
	assert list(view["claude_cost_by_step"]) == ["Apply fixes with editor model", "Run reviewers"]
	assert view["claude_cost_by_step"]["Run reviewers"] is not source["Run reviewers"]
	forged = {
		"bad=name": dict(entry),
		"bad;name": dict(entry),
		"bad\nname": dict(entry),
		"": dict(entry),
		"x" * (analyzer.SLOWEST_STEP_NAME_MAX_CHARS + 1): dict(entry),
		"bool cost": dict(entry, claude_cost_usd=True),
		"str cost": dict(entry, claude_cost_usd="1"),
		"neg cost": dict(entry, claude_cost_usd=-1.0),
		"nan cost": dict(entry, claude_cost_usd=float("nan")),
		"inf cost": dict(entry, claude_cost_usd=float("inf")),
		"huge int cost": dict(entry, claude_cost_usd=10**400),
		"float turns": dict(entry, claude_num_turns=1.0),
		"bool turns": dict(entry, claude_num_turns=True),
		"neg duration": dict(entry, claude_duration_ms=-5),
		"missing": {"claude_cost_usd": 1.0},
		"not a dict": "entry",
	}
	assert "claude_cost_by_step" not in analyzer._normalized_run_view({"run_id": 2, "claude_cost_by_step": forged})
	mixed = dict(forged, good=dict(entry))
	assert analyzer._normalized_run_view({"run_id": 3, "claude_cost_by_step": mixed})["claude_cost_by_step"] == {"good": entry}
	many = {f"s{i}": dict(entry, claude_cost_usd=float(i)) for i in range(8)}
	capped = analyzer._normalized_run_view({"run_id": 4, "claude_cost_by_step": many})["claude_cost_by_step"]
	assert list(capped) == ["s7", "s6", "s5", "s4", "s3"]
	for bad_value in ("x", [entry], None, 5, {}):
		assert "claude_cost_by_step" not in analyzer._normalized_run_view({"run_id": 5, "claude_cost_by_step": bad_value})
	context = analyzer.prepare_analysis_context(
		{"collector_report": {"runs": [{"repository": "o/r", "run_id": 7, "conclusion": "failure", "claude_cost_by_step": source}]}}
	)
	assert context["failing_runs"][0]["claude_cost_by_step"]["Run reviewers"] == entry


def test_claude_cost_by_step_cap_matches_collector():
	import re

	collector_text = (REPO_ROOT / "scripts" / "collect_workflow_logs.py").read_text(encoding="utf-8")
	match = re.search(r"^CLAUDE_COST_BY_STEP_MAX_STEPS = (\d+)$", collector_text, re.MULTILINE)
	assert match is not None
	assert int(match.group(1)) == analyzer.CLAUDE_COST_BY_STEP_MAX_STEPS == 5


def main() -> int:
	test_funcs = sorted(
		(name, obj)
		for name, obj in globals().items()
		if name.startswith("test_") and callable(obj)
	)
	failures: list[tuple[str, BaseException]] = []
	for name, func in test_funcs:
		try:
			func()
		except BaseException as exc:  # noqa: BLE001 — script runner aggregates everything
			failures.append((name, exc))
			print(f"FAIL: {name}: {exc!r}", file=sys.stderr)
		else:
			print(f"PASS: {name}")
	if failures:
		print(f"\n{len(failures)} of {len(test_funcs)} tests failed.", file=sys.stderr)
		return 1
	print(f"\n{len(test_funcs)} tests passed.")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
