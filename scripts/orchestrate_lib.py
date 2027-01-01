#!/usr/bin/env python3
"""Orchestrator library: DAG management, wave computation, issue tracking, and judge helpers."""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

try:
	import yaml
except Exception:  # pragma: no cover - fail-open dependency guard
	yaml = None


class OrchestrateError(ValueError):
	"""Raised when orchestrator data is invalid."""


class IntegrationBranchMissingError(OrchestrateError):
	"""Raised when integration metadata points to a missing branch ref."""


class ReconstructionUnsafeError(OrchestrateError):
	"""Raised when rebuilding orchestrator state from the tracking body would
	rewind or duplicate already-completed work.

	Reconstruction resets ``current_wave`` to 1 and re-creates GitHub issues
	for any local id missing from the discovered issue map.  When the tracking
	body marks a sub-issue complete (``[x]``) but that issue cannot be mapped
	to its existing GitHub issue, a from-scratch rebuild would spawn a
	duplicate of finished work (the project #3627 failure mode), so the rebuild
	must be refused and retried on a later poll cycle instead."""


INTEGRATION_BRANCH_LINE_RE = re.compile(
	r"^\s*(?:-\s*)?(?:\*\*Integration branch:\*\*|Integration branch:)\s*`?\s*([^`\n]+?)\s*`?\s*$",
	re.MULTILINE,
)
# "Target branch:" is an accepted alias of "Integration branch:" for
# human-authored issues that name the branch they must be planned and
# implemented against. Issue #4075 used
# ``**Target branch:** `orchestrator/project-3965` (integration branch ...)``,
# which INTEGRATION_BRANCH_LINE_RE does not recognise, so planning checked
# out main and the planner blocked with "integration branch mismatch". The
# backticked form may carry trailing prose after the closing backtick; the
# plain form is a single whitespace-free token. The canonical line always
# wins when both are present (see extract_integration_branch). Keep in sync
# with the alias pattern in scripts/resolve_integration_ref.sh.
TARGET_BRANCH_LINE_RE = re.compile(
	r"^\s*(?:-\s*)?(?:\*\*Target branch:\*\*|Target branch:)\s*(?:`\s*([^`\n]+?)\s*`(?:\s.*)?|([^`\s]+))\s*$",
	re.MULTILINE,
)
TRACKING_ISSUE_LINE_RE = re.compile(
	r"^\s*(?:-\s*)?(?:\*\*Tracking issue:\*\*|Tracking issue:)\s*#(\d+)\s*$",
	re.MULTILINE,
)
TRACKING_BODY_ISSUE_LINE_RE = re.compile(
	r"^(?P<prefix>\s*-\s*)\[(?P<checkbox>[ xX])\](?P<suffix>\s*\*\*(?P<id>[^*\n]+)\*\*:.*)$"
)
TRACKING_BODY_WAVE_HEADING_RE = re.compile(r"^### Wave (?P<wave>\d+)\s*$")
TRACKING_BODY_CHECKED_STATUSES: set[str] = {"merged", "closed", "skipped"}
# Issue #12774: optional top-level ``activation_gates`` in the decomposition.
# Human-only steps (secrets, repo vars, external accounts, DO/CF/DNS changes,
# manual QA, @stable release) are listed on the tracking issue as a plain
# list, never as checkboxes, because lint-plan-archival.yml requires every
# tracking checkbox ticked before archival and gates are done only after
# completion (at /deploy-activate). Limits mirror
# .github/ai/orchestrate_schema.v1.json (checked by a test).
ACTIVATION_GATES_MAX_ITEMS = 50
ACTIVATION_GATE_FIELD_MAX_LENGTHS: dict[str, int] = {"action": 500, "kind": 32, "name": 128}
ACTIVATION_GATES_HEADING = "### Activation gates (human \u2014 performed at /deploy-activate)"
# Documented ``kind`` values. An out-of-set kind is coerced to "other" (not
# rejected: validation runs after the decomposer retry loop), so model text
# such as "Integration branch" cannot start a gate line that
# INTEGRATION_BRANCH_LINE_RE would read as the integration-branch line.
ACTIVATION_GATE_KINDS: frozenset[str] = frozenset({
	"secret", "repo-var", "env-var", "external-account", "do-mutation",
	"cf-mutation", "dns", "manual-qa", "stable-release", "other",
})


def tracking_body_sync_hash(body: str) -> str:
	"""Return the stable hash used to cache live tracking-body sync state."""
	return hashlib.sha256(body.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------

def validate_decomposition(data: dict[str, Any]) -> dict[str, Any]:
	"""Validate decomposer output against orchestrate_decomposition.v1 rules."""
	if not isinstance(data, dict):
		raise OrchestrateError("Decomposition must be a JSON object")

	sv = data.get("schema_version")
	if sv not in (None, "orchestrate_decomposition.v1"):
		raise OrchestrateError(f"Unsupported schema_version: {sv!r}")

	data = dict(data)
	data["schema_version"] = "orchestrate_decomposition.v1"

	title = data.get("project_title", "")
	if not isinstance(title, str) or not title.strip():
		raise OrchestrateError("project_title is required")

	summary = data.get("project_summary", "")
	if not isinstance(summary, str) or not summary.strip():
		raise OrchestrateError("project_summary is required")

	issues = data.get("issues")
	if not isinstance(issues, list) or len(issues) < 1:
		raise OrchestrateError("issues must be a non-empty array")

	issue_ids: set[str] = set()
	for idx, issue in enumerate(issues):
		if not isinstance(issue, dict):
			raise OrchestrateError(f"issues[{idx}] must be an object")
		iid = issue.get("id", "")
		if not isinstance(iid, str) or not iid.strip():
			raise OrchestrateError(f"issues[{idx}].id is required")
		if iid in issue_ids:
			raise OrchestrateError(f"Duplicate issue id: {iid!r}")
		issue_ids.add(iid)

		for field in ("title", "body"):
			val = issue.get(field, "")
			if not isinstance(val, str) or not val.strip():
				raise OrchestrateError(f"issues[{idx}].{field} is required")

		priority = issue.get("priority")
		if not isinstance(priority, int) or priority < 1 or priority > 10:
			raise OrchestrateError(f"issues[{idx}].priority must be 1-10, got {priority!r}")

		# files_touched is optional. When present, it must be an array of
		# non-empty repository-relative path strings with at most 50 entries.
		# Duplicates within a single issue are dropped silently (the partition
		# guard treats them as a set).
		ft_raw = issue.get("files_touched", None)
		if ft_raw is None:
			# Normalize missing key to empty list so downstream code can treat
			# it uniformly without re-checking for absence.
			issue["files_touched"] = []
		else:
			if not isinstance(ft_raw, list):
				raise OrchestrateError(f"issues[{idx}].files_touched must be an array if present")
			if len(ft_raw) > 50:
				raise OrchestrateError(
					f"issues[{idx}].files_touched has {len(ft_raw)} entries (max 50)"
				)
			cleaned: list[str] = []
			seen: set[str] = set()
			for fidx, raw_path in enumerate(ft_raw):
				if not isinstance(raw_path, str):
					raise OrchestrateError(
						f"issues[{idx}].files_touched[{fidx}] must be a string"
					)
				p = raw_path.strip()
				if not p:
					raise OrchestrateError(
						f"issues[{idx}].files_touched[{fidx}] must not be empty"
					)
				if len(p) > 512:
					raise OrchestrateError(
						f"issues[{idx}].files_touched[{fidx}] exceeds 512 chars"
					)
				# Normalize to forward slashes and strip leading "./".
				p = p.replace("\\", "/")
				while p.startswith("./"):
					p = p[2:]
				if p in seen:
					continue
				seen.add(p)
				cleaned.append(p)
			issue["files_touched"] = cleaned

	edges = data.get("dependency_edges", [])
	if not isinstance(edges, list):
		raise OrchestrateError("dependency_edges must be an array")

	for idx, edge in enumerate(edges):
		if not isinstance(edge, dict):
			raise OrchestrateError(f"dependency_edges[{idx}] must be an object")
		for field in ("from", "to"):
			val = edge.get(field, "")
			if not isinstance(val, str) or val not in issue_ids:
				raise OrchestrateError(
					f"dependency_edges[{idx}].{field} references unknown issue id: {val!r}"
				)
		if edge["from"] == edge["to"]:
			raise OrchestrateError(f"dependency_edges[{idx}]: self-dependency on {edge['from']!r}")

	# Cycle detection
	_detect_cycles(issue_ids, edges)

	# activation_gates is optional (issue #12774). An absent key adds nothing,
	# so validated output stays identical for existing decompositions; a
	# present key (including null) must be a valid list.
	if "activation_gates" in data:
		data["activation_gates"] = _normalize_activation_gates(data["activation_gates"])

	return data


def _collapse_activation_gate_text(value: str) -> str:
	"""Collapse all whitespace (including newlines) so a gate value is one line."""
	return " ".join(value.split())


def _normalize_activation_gates(raw: Any) -> list[dict[str, str]]:
	"""Validate and normalize the optional ``activation_gates`` list.

	Raises OrchestrateError for a non-list, too many entries, a non-object
	entry, unknown keys, or a missing / non-string / empty / over-long
	``action``, ``kind`` or ``name``. A ``kind`` outside
	ACTIVATION_GATE_KINDS is replaced with ``other`` rather than rejected.
	"""
	if not isinstance(raw, list):
		raise OrchestrateError("activation_gates must be an array if present")
	if len(raw) > ACTIVATION_GATES_MAX_ITEMS:
		raise OrchestrateError(
			f"activation_gates has {len(raw)} entries (max {ACTIVATION_GATES_MAX_ITEMS})"
		)
	allowed_keys = set(ACTIVATION_GATE_FIELD_MAX_LENGTHS)
	normalized: list[dict[str, str]] = []
	for gidx, gate in enumerate(raw):
		if not isinstance(gate, dict):
			raise OrchestrateError(f"activation_gates[{gidx}] must be an object")
		unknown = sorted(str(key) for key in gate if key not in allowed_keys)
		if unknown:
			raise OrchestrateError(
				f"activation_gates[{gidx}] has unknown key(s): {', '.join(unknown)}"
			)
		entry: dict[str, str] = {}
		for field in ("action", "kind", "name"):
			val = gate.get(field)
			if not isinstance(val, str):
				raise OrchestrateError(f"activation_gates[{gidx}].{field} is required")
			collapsed = _collapse_activation_gate_text(val)
			if not collapsed:
				raise OrchestrateError(f"activation_gates[{gidx}].{field} is required")
			max_len = ACTIVATION_GATE_FIELD_MAX_LENGTHS[field]
			if len(collapsed) > max_len:
				raise OrchestrateError(
					f"activation_gates[{gidx}].{field} exceeds {max_len} chars"
				)
			entry[field] = collapsed
		if entry["kind"] not in ACTIVATION_GATE_KINDS:
			entry["kind"] = "other"
		normalized.append(entry)
	return normalized


def _render_activation_gate_text(value: Any) -> str:
	"""One-line gate text for the tracking body with markdown brackets escaped.

	Escaping ``[``/``]`` keeps model-written gate text from forming a
	``- [ ]`` checkbox row that lint-plan-archival's CHECKBOX_RE,
	TRACKING_BODY_ISSUE_LINE_RE or parse_tracking_body would read as a
	real sub-issue row. GitHub renders ``\\[`` as ``[``. Escaping ``#``
	keeps gate text from containing the ``### Dependencies`` substring that
	parse_tracking_body splits on.
	"""
	text = _collapse_activation_gate_text(str(value if value is not None else ""))
	return text.replace("[", "\\[").replace("]", "\\]").replace("#", "\\#")


def _detect_cycles(issue_ids: set[str], edges: list[dict[str, str]]) -> None:
	"""Detect cycles in the dependency graph using DFS."""
	adjacency: dict[str, list[str]] = {iid: [] for iid in issue_ids}
	for edge in edges:
		adjacency[edge["from"]].append(edge["to"])

	WHITE, GRAY, BLACK = 0, 1, 2
	color: dict[str, int] = {iid: WHITE for iid in issue_ids}

	def dfs(node: str) -> None:
		color[node] = GRAY
		for neighbor in adjacency[node]:
			if color[neighbor] == GRAY:
				raise OrchestrateError(f"Dependency cycle detected involving {node!r} -> {neighbor!r}")
			if color[neighbor] == WHITE:
				dfs(neighbor)
		color[node] = BLACK

	for iid in issue_ids:
		if color[iid] == WHITE:
			dfs(iid)


# ---------------------------------------------------------------------------
# Hot-file registry loader
# ---------------------------------------------------------------------------

DEFAULT_HOT_FILES_PATH = ".github/ai/hot_files.json"

DEFAULT_CONCURRENCY_CAPS_PATH = ".github/ai/concurrency_caps.yml"
SUPPORTED_CONCURRENCY_CAP_STATES: tuple[str, ...] = (
	"ai:clarification",
	"ai:planning",
	"ai:implementing",
	"ai:validating",
	"ai:review-blocked",
)
_SUPPORTED_CONCURRENCY_CAP_STATES_SET: frozenset[str] = frozenset(SUPPORTED_CONCURRENCY_CAP_STATES)
_WORKFLOW_RUN_STATE_BY_PATH: dict[str, str] = {
	"clarify.yml": "ai:clarification",
	"internal-clarify.yml": "ai:clarification",
	"plan.yml": "ai:planning",
	"internal-plan.yml": "ai:planning",
	"implement.yml": "ai:implementing",
	"internal-implement.yml": "ai:implementing",
	"validate.yml": "ai:validating",
	"internal-validate.yml": "ai:validating",
	"review_rb_judge_dispatch.yml": "ai:review-blocked",
}
_WORKFLOW_RUN_STATE_NAME_PREFIXES: tuple[tuple[str, str], ...] = (
	("internal: ai clarify", "ai:clarification"),
	("ai clarify", "ai:clarification"),
	("internal: ai plan", "ai:planning"),
	("ai plan", "ai:planning"),
	("internal: ai implement", "ai:implementing"),
	("ai implement", "ai:implementing"),
	("internal: ai validate", "ai:validating"),
	("ai validate", "ai:validating"),
	("internal: review-blocked judge dispatch", "ai:review-blocked"),
	("ai review-blocked judge dispatch", "ai:review-blocked"),
)


def _disabled_concurrency_caps(
	target: Path,
	*,
	status: str,
	error: str = "",
) -> dict[str, Any]:
	return {
		"enabled": False,
		"status": status,
		"error": error,
		"source_path": str(target),
		"global_max_concurrent": None,
		"max_concurrent_by_state": {},
		"supported_states": list(SUPPORTED_CONCURRENCY_CAP_STATES),
	}


def _normalize_concurrency_cap_state(raw_state: Any) -> str | None:
	if not isinstance(raw_state, str):
		return None
	normalized = raw_state.strip().lower()
	if normalized in _SUPPORTED_CONCURRENCY_CAP_STATES_SET:
		return normalized
	return None


def _normalize_concurrency_cap_value(raw_value: Any, *, field_name: str) -> int | None:
	if raw_value is None:
		return None
	if isinstance(raw_value, bool):
		raise OrchestrateError(f"{field_name} must be an integer")
	if isinstance(raw_value, float):
		if not raw_value.is_integer():
			raise OrchestrateError(f"{field_name} must be an integer")
		raw_value = int(raw_value)
	if not isinstance(raw_value, int):
		raise OrchestrateError(f"{field_name} must be an integer")
	if raw_value < -1:
		raise OrchestrateError(f"{field_name} must be >= -1")
	if raw_value == -1:
		return None
	return raw_value


def _parse_minimal_concurrency_cap_scalar(
	raw_value: str,
	*,
	field_name: str,
	path: Path,
	line_number: int,
) -> int | float | None:
	if raw_value in {"", "null", "~"}:
		return None
	if re.fullmatch(r"-?[0-9]+", raw_value):
		return int(raw_value)
	if re.fullmatch(r"-?[0-9]+\.0+", raw_value):
		return float(raw_value)
	raise OrchestrateError(
		f"Unsupported scalar for {field_name} at {path}:{line_number}; install PyYAML for richer caps syntax"
	)


def _parse_minimal_concurrency_caps_yaml(text: str, path: Path) -> dict[str, Any]:
	stripped = text.strip()
	if not stripped:
		return {}
	if stripped.startswith("{"):
		try:
			loaded = json.loads(stripped)
		except json.JSONDecodeError as exc:
			raise OrchestrateError(
				f"Invalid JSON-formatted caps file '{path}' at line {exc.lineno}, column {exc.colno}: {exc.msg}"
			) from exc
		if not isinstance(loaded, dict):
			raise OrchestrateError("caps file must be a YAML mapping")
		return loaded

	data: dict[str, Any] = {}
	lines = text.splitlines()
	index = 0
	while index < len(lines):
		raw_line = lines[index]
		line_number = index + 1
		stripped_line = raw_line.strip()
		if not stripped_line or stripped_line.startswith("#"):
			index += 1
			continue
		if raw_line.startswith((" ", "\t")):
			raise OrchestrateError(
				f"Unsupported indentation at {path}:{line_number}; install PyYAML for richer caps syntax"
			)
		key, separator, remainder = raw_line.partition(":")
		if separator != ":":
			raise OrchestrateError(f"Invalid caps line at {path}:{line_number}: {raw_line!r}")
		key = key.strip()
		remainder = remainder.strip()
		if key == "global_max_concurrent":
			data[key] = _parse_minimal_concurrency_cap_scalar(
				remainder,
				field_name=key,
				path=path,
				line_number=line_number,
			)
			index += 1
			continue
		if key != "max_concurrent_by_state":
			raise OrchestrateError(
				f"Unknown concurrency-caps key '{key}' in '{path}'; supported keys: ['global_max_concurrent', 'max_concurrent_by_state']"
			)
		if remainder:
			if remainder == "{}":
				data[key] = {}
				index += 1
				continue
			raise OrchestrateError(
				f"Unsupported inline mapping syntax for {key} at {path}:{line_number}; install PyYAML for richer caps syntax"
			)

		mapping: dict[str, int | float | None] = {}
		index += 1
		while index < len(lines):
			child_raw = lines[index]
			child_line_number = index + 1
			child_stripped = child_raw.strip()
			if not child_stripped or child_stripped.startswith("#"):
				index += 1
				continue
			if not child_raw.startswith("  "):
				break
			if child_raw.startswith("   ") or child_raw.startswith("  \t"):
				raise OrchestrateError(
					f"Unsupported indentation at {path}:{child_line_number}; install PyYAML for richer caps syntax"
				)
			child_payload = child_raw[2:]
			child_key, child_separator, child_remainder = child_payload.rpartition(":")
			if child_separator != ":":
				raise OrchestrateError(
					f"Expected key/value mapping under max_concurrent_by_state at {path}:{child_line_number}"
				)
			child_key = child_key.strip()
			mapping[child_key] = _parse_minimal_concurrency_cap_scalar(
				child_remainder.strip(),
				field_name=f"max_concurrent_by_state.{child_key}",
				path=path,
				line_number=child_line_number,
			)
			index += 1
		data[key] = mapping

	return data


def load_concurrency_caps(path: str | Path | None = None) -> dict[str, Any]:
	"""Load the optional per-state workflow concurrency caps.

	The config is fail-open by contract: missing, empty, malformed, unreadable,
	or semantically invalid files disable caps instead of raising.
	"""
	target = Path(path) if path else Path(DEFAULT_CONCURRENCY_CAPS_PATH)
	try:
		raw_text = target.read_text(encoding="utf-8")
	except FileNotFoundError:
		return _disabled_concurrency_caps(target, status="missing")
	except (PermissionError, OSError) as exc:
		return _disabled_concurrency_caps(target, status="unreadable", error=str(exc))

	if not raw_text.strip():
		return _disabled_concurrency_caps(target, status="empty")

	try:
		if yaml is None:
			data = _parse_minimal_concurrency_caps_yaml(raw_text, target)
		else:
			data = yaml.safe_load(raw_text)
	except OrchestrateError as exc:
		return _disabled_concurrency_caps(target, status="yaml_unavailable", error=str(exc))
	except Exception as exc:
		return _disabled_concurrency_caps(target, status="malformed", error=str(exc))

	if data is None:
		return _disabled_concurrency_caps(target, status="empty")
	if not isinstance(data, dict):
		return _disabled_concurrency_caps(target, status="invalid", error="caps file must be a YAML mapping")

	try:
		global_cap = _normalize_concurrency_cap_value(
			data.get("global_max_concurrent", None),
			field_name="global_max_concurrent",
		)
		raw_state_caps = data.get("max_concurrent_by_state", {})
		if raw_state_caps is None:
			raw_state_caps = {}
		if not isinstance(raw_state_caps, dict):
			raise OrchestrateError("max_concurrent_by_state must be a mapping")

		normalized_state_caps: dict[str, int] = {}
		for raw_state, raw_limit in raw_state_caps.items():
			state = _normalize_concurrency_cap_state(raw_state)
			if state is None:
				raise OrchestrateError(f"unsupported concurrency-cap state: {raw_state!r}")
			limit = _normalize_concurrency_cap_value(raw_limit, field_name=f"max_concurrent_by_state.{state}")
			if limit is not None:
				normalized_state_caps[state] = limit
	except OrchestrateError as exc:
		return _disabled_concurrency_caps(target, status="invalid", error=str(exc))

	enabled = global_cap is not None or bool(normalized_state_caps)
	status = "enabled" if enabled else "disabled"
	return {
		"enabled": enabled,
		"status": status,
		"error": "",
		"source_path": str(target),
		"global_max_concurrent": global_cap,
		"max_concurrent_by_state": normalized_state_caps,
		"supported_states": list(SUPPORTED_CONCURRENCY_CAP_STATES),
	}


def classify_workflow_run_target_state(run: dict[str, Any]) -> str | None:
	"""Map a workflow run payload to the orchestrator phase it directly drives."""
	if not isinstance(run, dict):
		return None

	workflow_path = str(run.get("path") or "").strip().replace("\\", "/")
	while workflow_path.startswith("./"):
		workflow_path = workflow_path[2:]
	for suffix, state in _WORKFLOW_RUN_STATE_BY_PATH.items():
		if workflow_path == suffix or workflow_path.endswith(f"/{suffix}"):
			return state

	workflow_name = " ".join(str(run.get("name") or "").strip().casefold().split())
	for prefix, state in _WORKFLOW_RUN_STATE_NAME_PREFIXES:
		if workflow_name.startswith(prefix):
			return state
	return None


def _workflow_run_counts_toward_concurrency(
	run: dict[str, Any],
	state: str,
	*,
	now_ts: int,
	threshold_minutes: int,
	implementing_threshold_minutes: int | None,
) -> bool:
	status = str(run.get("status") or "").strip().lower()
	if status not in {"in_progress", "queued"}:
		return False

	start_epoch = _parse_iso8601_to_epoch(run.get("run_started_at"))
	if start_epoch is None:
		start_epoch = _parse_iso8601_to_epoch(run.get("created_at"))
	if start_epoch is None:
		return False

	effective_minutes = threshold_minutes
	if state == "ai:implementing" and implementing_threshold_minutes is not None:
		effective_minutes = implementing_threshold_minutes
	if effective_minutes < 1:
		effective_minutes = 120

	return (now_ts - start_epoch) < (effective_minutes * 60)


def build_concurrency_snapshot(
	actions_runs_payload: Any,
	*,
	caps: dict[str, Any] | None = None,
	caps_path: str | Path | None = None,
	threshold_minutes: int = 120,
	implementing_threshold_minutes: int | None = None,
	now_ts: int | None = None,
) -> dict[str, Any]:
	"""Build one cycle-local count map from the shared Actions runs snapshot."""
	caps_doc = dict(caps) if caps is not None else load_concurrency_caps(caps_path)
	counts = {state: 0 for state in SUPPORTED_CONCURRENCY_CAP_STATES}
	global_running = 0

	runs = actions_runs_payload.get("workflow_runs") if isinstance(actions_runs_payload, dict) else None
	if not isinstance(runs, list):
		runs = []

	try:
		effective_now_ts = int(now_ts) if now_ts is not None else int(time.time())
	except (TypeError, ValueError):
		effective_now_ts = int(time.time())
	if not isinstance(threshold_minutes, int) or threshold_minutes < 1:
		threshold_minutes = 120
	if implementing_threshold_minutes is not None and (
		not isinstance(implementing_threshold_minutes, int) or implementing_threshold_minutes < 1
	):
		implementing_threshold_minutes = None
	# Issue #9473: a queued run older than ZOMBIE_RUN_MAX_QUEUED_HOURS is
	# wedged (zero jobs, cannot be cancelled) and never takes a cap slot, even
	# when the threshold above is configured past 24 hours. Read once per call.
	zombie_hours = zombie_run_max_queued_hours()

	for run in runs:
		if not isinstance(run, dict):
			continue
		state = classify_workflow_run_target_state(run)
		if state is None:
			continue
		if not _workflow_run_counts_toward_concurrency(
			run,
			state,
			now_ts=effective_now_ts,
			threshold_minutes=threshold_minutes,
			implementing_threshold_minutes=implementing_threshold_minutes,
		):
			continue
		if is_wedged_queued_run(run, effective_now_ts, zombie_hours):
			log_zombie_run_ignored(run, "concurrency_snapshot", effective_now_ts)
			continue
		counts[state] += 1
		global_running += 1

	return {
		**caps_doc,
		"running_by_state": counts,
		"global_running": global_running,
	}


def load_hot_files(path: str | Path | None = None) -> set[str]:
	"""Load the hot-file registry used by the partition guard.

	Consumer repositories opt into hot-file partitioning by committing a JSON
	file at ``.github/ai/hot_files.json`` with the shape:

		{"hot_files": ["path/one", "path/two", ...]}

	If the file is absent, malformed, or unreadable, the hot-file set is
	empty and the partition guard falls back to straight pairwise overlap
	detection without the multi-sibling-per-hot-file rule. This keeps new
	consumer repos working out of the box with no config.
	"""
	target = Path(path) if path else Path(DEFAULT_HOT_FILES_PATH)
	try:
		with target.open("r", encoding="utf-8") as f:
			data = json.load(f)
	except (FileNotFoundError, PermissionError, OSError):
		return set()
	except json.JSONDecodeError:
		return set()

	raw_list = data.get("hot_files") if isinstance(data, dict) else None
	if not isinstance(raw_list, list):
		return set()

	cleaned: set[str] = set()
	for item in raw_list:
		if not isinstance(item, str):
			continue
		p = item.strip().replace("\\", "/")
		while p.startswith("./"):
			p = p[2:]
		if p:
			cleaned.add(p)
	return cleaned


# ---------------------------------------------------------------------------
# Effective hot-file resolution (committed seed + learned telemetry)
# ---------------------------------------------------------------------------

DEFAULT_TELEMETRY_WINDOW_DAYS = 90
DEFAULT_TELEMETRY_MIN_EVENTS = 3
DEFAULT_TELEMETRY_MIN_PROJECTS = 2


def compute_effective_hot_files(
	committed_hot_files: set[str],
	telemetry_jsonl_path: str | Path | None = None,
	window_days: int = DEFAULT_TELEMETRY_WINDOW_DAYS,
	min_events: int = DEFAULT_TELEMETRY_MIN_EVENTS,
	min_distinct_projects: int = DEFAULT_TELEMETRY_MIN_PROJECTS,
	now_ts: int | None = None,
) -> tuple[set[str], dict[str, Any]]:
	"""Compose the *effective* hot-file set from two sources:

	1. **Committed seed** — optional per-consumer-repo JSON at
		``.github/ai/hot_files.json`` (already loaded via
		:func:`load_hot_files`). This is a human override, NOT required.
	2. **Learned telemetry** — an append-only JSONL at
		``ai-memory/orchestrator/merge_conflicts.jsonl`` on the
		``ai-memory`` branch, written by the poller every time
		:func:`probe_sibling_merge_conflicts` in
		``orchestrate_poll_process.sh`` detects a real byte-level
		conflict. Records have the shape::

			{"ts": <epoch>, "project": "<tracking_issue>", "pr_a": "<num>",
			"pr_b": "<num>", "paths": ["path/a", "path/b", ...]}

	Promotion rule (Option D from the design thread): a path is
	"learned hot" when it appears in at least ``min_events`` distinct
	conflict events across at least ``min_distinct_projects`` distinct
	orchestrator projects within the last ``window_days``. The window
	naturally handles stale demotion — files with zero recent events
	drop out of the learned set on the next run without any persistent
	state needed.

	Returns ``(effective_set, audit)`` where ``audit`` is a
	JSON-serialisable dict so the orchestrate.yml partition-guard step
	can log which files were promoted and why.
	"""
	now_ts = now_ts if now_ts is not None else int(time.time())
	audit: dict[str, Any] = {
		"committed_seed_count": len(committed_hot_files),
		"telemetry_events_total": 0,
		"telemetry_events_in_window": 0,
		"window_days": window_days,
		"min_events": min_events,
		"min_distinct_projects": min_distinct_projects,
		"learned_count": 0,
		"learned_files": [],
		"telemetry_source": None,
	}
	effective = set(committed_hot_files)

	if not telemetry_jsonl_path:
		return effective, audit

	p = Path(telemetry_jsonl_path)
	audit["telemetry_source"] = str(p)
	try:
		if not p.exists() or p.stat().st_size == 0:
			return effective, audit
	except OSError:
		return effective, audit

	window_start = now_ts - (window_days * 86400)

	# path -> {"events": int, "projects": set[str]}
	tallies: dict[str, dict[str, Any]] = {}
	try:
		with p.open("r", encoding="utf-8") as f:
			for raw_line in f:
				line = raw_line.strip()
				if not line:
					continue
				try:
					rec = json.loads(line)
				except json.JSONDecodeError:
					continue
				if not isinstance(rec, dict):
					continue
				audit["telemetry_events_total"] += 1
				ts = rec.get("ts")
				try:
					ts_int = int(ts)
				except (TypeError, ValueError):
					continue
				if ts_int < window_start:
					continue
				audit["telemetry_events_in_window"] += 1
				project = str(rec.get("project", "") or "").strip()
				raw_paths = rec.get("paths")
				if not isinstance(raw_paths, list):
					continue
				for raw_path in raw_paths:
					if not isinstance(raw_path, str):
						continue
					path = raw_path.strip().replace("\\", "/")
					while path.startswith("./"):
						path = path[2:]
					if not path:
						continue
					entry = tallies.setdefault(path, {"events": 0, "projects": set()})
					entry["events"] += 1
					if project:
						entry["projects"].add(project)
	except OSError:
		return effective, audit

	learned_records: list[dict[str, Any]] = []
	for path, t in tallies.items():
		if t["events"] >= min_events and len(t["projects"]) >= min_distinct_projects:
			effective.add(path)
			learned_records.append({
				"path": path,
				"events": t["events"],
				"distinct_projects": len(t["projects"]),
			})

	# Sort learned records for stable audit logs
	learned_records.sort(key=lambda r: (-r["events"], r["path"]))
	audit["learned_count"] = len(learned_records)
	audit["learned_files"] = learned_records
	return effective, audit


# ---------------------------------------------------------------------------
# Partition guard: detect and auto-serialize sibling file-touch overlaps
# ---------------------------------------------------------------------------

def _parallel_groups_from_edges(
	issues_by_id: dict[str, dict[str, Any]],
	edges: list[dict[str, str]],
) -> list[list[str]]:
	"""Return the topological wave grouping (list of lists of issue IDs).

	This is the pure-ordering helper used by the partition guard. It mirrors
	the logic of :func:`compute_waves` but returns IDs only and skips issue
	object materialisation so we can run it repeatedly during auto-serialize
	without mutating state.
	"""
	in_degree: dict[str, int] = {iid: 0 for iid in issues_by_id}
	dependents: dict[str, list[str]] = {iid: [] for iid in issues_by_id}
	for edge in edges:
		if edge["to"] in in_degree:
			in_degree[edge["to"]] += 1
		if edge["from"] in dependents:
			dependents[edge["from"]].append(edge["to"])

	remaining = set(issues_by_id.keys())
	groups: list[list[str]] = []
	while remaining:
		ready = sorted(
			[iid for iid in remaining if in_degree[iid] == 0],
			key=lambda iid: (issues_by_id[iid].get("priority", 10), iid),
		)
		if not ready:
			raise OrchestrateError(
				f"Cannot compute wave grouping; remaining issues have unmet deps: {remaining}"
			)
		groups.append(ready)
		for iid in ready:
			remaining.discard(iid)
			for dep in dependents[iid]:
				if dep in in_degree:
					in_degree[dep] -= 1
	return groups


def trusted_prepush_augmented_paths(data: dict[str, Any]) -> dict[str, set[str]]:
	"""Return the augmented-only paths per issue that the partition guard may ignore.

	``data["prepush_augmented_paths"]`` (``PREPUSH_AUGMENTED_PATHS_KEY``) is
	written by :func:`augment_files_touched`, but it travels inside
	model-written decomposition JSON, so it is untrusted. An issue gets an
	entry only when its marker value is a list of strings that are all in
	that issue's ``files_touched`` and do not cover all of them (at least
	one planned path remains, the ``marker_ignored`` rule of
	``augment_files_touched``). Any other shape gives the issue no entry, so
	its overlaps count as before. ``data`` is never mutated (issue #8244).
	"""
	raw = data.get(PREPUSH_AUGMENTED_PATHS_KEY) if isinstance(data, dict) else None
	if not isinstance(raw, dict):
		return {}
	trusted: dict[str, set[str]] = {}
	for issue in data.get("issues", []) or []:
		if not isinstance(issue, dict):
			continue
		issue_id = issue.get("id")
		if not isinstance(issue_id, str) or issue_id not in raw:
			continue
		entry = raw.get(issue_id)
		if not isinstance(entry, list) or not entry:
			continue
		if not all(isinstance(p, str) for p in entry):
			continue
		touched_raw = issue.get("files_touched", []) or []
		if not isinstance(touched_raw, list):
			continue
		touched = {p for p in touched_raw if isinstance(p, str)}
		entry_set = set(entry)
		if not entry_set <= touched:
			continue
		if not (touched - entry_set):
			continue
		trusted[issue_id] = entry_set
	return trusted


def validate_wave_file_partition(
	wave_ids: list[str],
	issues_by_id: dict[str, dict[str, Any]],
	hot_files: set[str] | None = None,
	augmented_paths: dict[str, set[str]] | None = None,
) -> list[dict[str, Any]]:
	"""Detect sibling file-touch overlaps within a single wave.

	Returns a list of overlap records, each:

		{
			"type": "pair" | "hot_file",
			"issue_a": <id>,
			"issue_b": <id>,
			"files": [<overlapping paths>],
		}

	- ``pair`` overlaps: any two siblings that share at least one
		``files_touched`` entry. The caller should serialize them.
	- ``hot_file`` overlaps: any two siblings that both touch the same hot
		file (even if it's their ONLY overlap). Deliberately reported
		separately from pair overlaps so the caller can treat them with a
		different policy if desired; at present they are serialized the same
		way.
	- ``unknown_scope`` overlaps: a sibling whose ``files_touched`` list is
		empty is paired with EVERY other sibling in the wave (``files`` is
		``[]``). An empty list means the planner could not, or chose not to,
		predict the files, so the guard has nothing to prove the siblings
		are disjoint; the only safe assumption is that they collide.
		Project binance-blessings#249 omitted ``files_touched`` on three
		phases that all edit twap_router.py and README.md, explicitly to run
		them in parallel; every sibling merge then conflicted the remaining
		PRs and the late resolver ran O(n^2) times. Serializing unknown
		scope closes that bypass. Two unknown-scope siblings are also paired
		with each other.

	``augmented_paths`` (from :func:`trusted_prepush_augmented_paths`) maps
	an issue id to the paths the pre-push gate added to its files_touched.
	A shared path listed for BOTH issues of a pair was planned by neither,
	so it does not count as an overlap (issue #8244: a shared affected test
	serialized two independent siblings). A path at least one of the two
	issues planned counts as before, hot-file handling included. The
	``unknown_scope`` check still looks at the raw lists.

	A wave with a single issue never yields overlaps.
	"""
	hot = hot_files or set()
	augmented = augmented_paths or {}
	overlaps: list[dict[str, Any]] = []

	# Build {issue_id: set(paths)} once.
	files_for: dict[str, set[str]] = {}
	for iid in wave_ids:
		raw = issues_by_id.get(iid, {}).get("files_touched", []) or []
		files_for[iid] = set(raw)

	seen_pairs: set[tuple[str, str]] = set()
	for i, iid_a in enumerate(wave_ids):
		fa = files_for[iid_a]
		for iid_b in wave_ids[i + 1:]:
			fb = files_for[iid_b]
			if not fa or not fb:
				pair_key = (iid_a, iid_b)
				if pair_key in seen_pairs:
					continue
				seen_pairs.add(pair_key)
				overlaps.append({
					"type": "unknown_scope",
					"issue_a": iid_a,
					"issue_b": iid_b,
					"files": [],
				})
				continue
			shared = fa & fb
			augmented_both = augmented.get(iid_a, set()) & augmented.get(iid_b, set())
			common = sorted(shared - augmented_both)
			if not common:
				continue
			pair_key = (iid_a, iid_b)
			if pair_key in seen_pairs:
				continue
			seen_pairs.add(pair_key)

			hot_common = [p for p in common if p in hot]
			if hot_common:
				overlaps.append({
					"type": "hot_file",
					"issue_a": iid_a,
					"issue_b": iid_b,
					"files": hot_common,
				})
			# Also report the non-hot overlap for the same pair so callers
			# can distinguish "hot-file-only" overlap from mixed overlap.
			non_hot = [p for p in common if p not in hot]
			if non_hot:
				overlaps.append({
					"type": "pair",
					"issue_a": iid_a,
					"issue_b": iid_b,
					"files": non_hot,
				})
	return overlaps


def auto_serialize_file_overlaps(
	data: dict[str, Any],
	hot_files: set[str] | None = None,
	max_rounds: int = 50,
) -> list[dict[str, Any]]:
	"""Inject synthetic dependency_edges that resolve sibling file overlaps.

	Mutates ``data["dependency_edges"]`` in place, appending one edge per
	resolved overlap, and records a machine-readable audit trail in
	``data["partition_serializations"]`` so the orchestrate.yml step can log
	the rewrites to the tracking issue.

	The injected edge orders the lower-priority (higher numeric priority)
	sibling AFTER the higher-priority one. On priority tie, the issue with
	the lexicographically smaller ID wins first-wave placement.

	If adding an edge would introduce a cycle, the function raises
	OrchestrateError — the decomposition is fundamentally inconsistent and a
	human must re-plan.

	``max_rounds`` caps the auto-serialize loop to avoid pathological cases
	where every round keeps producing new overlaps. In practice one or two
	rounds suffice because each edge strictly reduces the set of parallel
	siblings that can still collide.

	Returns the audit trail (list of serialization records).
	"""
	hot = hot_files or set()
	issues_by_id: dict[str, dict[str, Any]] = {i["id"]: i for i in data["issues"]}
	edges: list[dict[str, str]] = list(data.get("dependency_edges", []) or [])
	serializations: list[dict[str, Any]] = []
	# Overlaps on paths only the pre-push gate added never serialize (#8244).
	augmented = trusted_prepush_augmented_paths(data)

	def _edge_exists(frm: str, to: str) -> bool:
		for e in edges:
			if e.get("from") == frm and e.get("to") == to:
				return True
		return False

	def _pick_winner(iid_a: str, iid_b: str) -> tuple[str, str]:
		"""Return (winner, loser) — winner runs first, loser depends on winner."""
		pa = issues_by_id[iid_a].get("priority", 10)
		pb = issues_by_id[iid_b].get("priority", 10)
		if pa < pb:
			return iid_a, iid_b
		if pb < pa:
			return iid_b, iid_a
		# Priority tie: stable by lexicographic id
		return (iid_a, iid_b) if iid_a < iid_b else (iid_b, iid_a)

	for round_idx in range(max_rounds):
		groups = _parallel_groups_from_edges(issues_by_id, edges)
		any_new = False
		for group_idx, wave_ids in enumerate(groups):
			overlaps = validate_wave_file_partition(wave_ids, issues_by_id, hot, augmented_paths=augmented)
			if not overlaps:
				continue
			for record in overlaps:
				winner, loser = _pick_winner(record["issue_a"], record["issue_b"])
				if _edge_exists(winner, loser):
					continue  # already serialized by a previous round
				# Prevent cycles: test with the candidate edge applied.
				test_edges = edges + [{"from": winner, "to": loser}]
				try:
					_detect_cycles(set(issues_by_id.keys()), test_edges)
				except OrchestrateError as exc:
					raise OrchestrateError(
						"auto_serialize_file_overlaps: injecting dependency "
						f"{winner!r} -> {loser!r} to resolve overlap "
						f"{record['files']!r} would create a cycle: {exc}. "
						"The decomposition is inconsistent — re-plan required."
					)
				edges.append({"from": winner, "to": loser})
				serializations.append({
					"round": round_idx + 1,
					"wave_index": group_idx,
					"overlap_type": record["type"],
					"winner": winner,
					"loser": loser,
					"files": record["files"],
				})
				any_new = True
		if not any_new:
			break
	else:
		# max_rounds exhausted without stabilising
		raise OrchestrateError(
			f"auto_serialize_file_overlaps did not converge within {max_rounds} rounds; "
			"decomposition has structurally tangled file ownership — re-plan required."
		)

	data["dependency_edges"] = edges
	data["partition_serializations"] = serializations
	return serializations


# ---------------------------------------------------------------------------
# Wave computation
# ---------------------------------------------------------------------------

def compute_waves(
	data: dict[str, Any],
	hot_files: set[str] | None = None,
	auto_serialize: bool = True,
) -> list[list[dict[str, Any]]]:
	"""Compute execution waves from the dependency DAG.

	Returns a list of waves. Each wave is a list of issue objects that can
	run in parallel. Within each wave, issues are sorted by priority (ascending).

	When ``auto_serialize`` is true (default), any pair of siblings in the
	same wave that share ``files_touched`` entries is resolved by injecting a
	synthetic dependency edge, pushing the lower-priority sibling into a
	later wave. The audit trail is recorded on ``data["partition_serializations"]``.

	``hot_files`` is an optional set of repository-relative paths that are
	considered "hot" — they are flagged separately from regular pair overlaps
	so the orchestrate.yml log step can highlight them, but they are
	serialized identically. When ``None``, the function calls
	:func:`load_hot_files` with the default registry path.
	"""
	if auto_serialize:
		effective_hot = hot_files if hot_files is not None else load_hot_files()
		auto_serialize_file_overlaps(data, effective_hot)

	issues_by_id: dict[str, dict[str, Any]] = {i["id"]: i for i in data["issues"]}
	edges = data.get("dependency_edges", [])

	# Build in-degree map
	in_degree: dict[str, int] = {iid: 0 for iid in issues_by_id}
	dependents: dict[str, list[str]] = {iid: [] for iid in issues_by_id}
	for edge in edges:
		in_degree[edge["to"]] += 1
		dependents[edge["from"]].append(edge["to"])

	waves: list[list[dict[str, Any]]] = []
	remaining = set(issues_by_id.keys())

	while remaining:
		# Current wave: all issues with in_degree == 0
		wave_ids = sorted(
			[iid for iid in remaining if in_degree[iid] == 0],
			key=lambda iid: issues_by_id[iid]["priority"],
		)
		if not wave_ids:
			# Should not happen after cycle detection, but guard anyway
			raise OrchestrateError(f"Cannot compute next wave; remaining issues have unmet deps: {remaining}")

		waves.append([issues_by_id[iid] for iid in wave_ids])

		for iid in wave_ids:
			remaining.discard(iid)
			for dep in dependents[iid]:
				in_degree[dep] -= 1

	return waves


# ---------------------------------------------------------------------------
# State tracking (stored as JSON comment on the tracking issue)
# ---------------------------------------------------------------------------

def build_tracking_state(
	data: dict[str, Any],
	waves: list[list[dict[str, Any]]],
	issue_number_map: dict[str, int],
	integration_branch: str = "",
) -> dict[str, Any]:
	"""Build the orchestrator tracking state object.

	Args:
		data: Validated decomposition.
		waves: Computed wave list.
		issue_number_map: Map of local issue id -> GitHub issue number.
			Only Wave 1 issues need to be present; later waves are
			created on demand by the poller (deferred creation).

	Returns:
		Tracking state dict suitable for JSON serialisation.
	"""
	now_ts = int(time.time())

	wave_list = []
	for wave_idx, wave in enumerate(waves):
		wave_issues = []
		for issue in wave:
			gh_num = issue_number_map.get(issue["id"])
			entry: dict[str, Any] = {
				"id": issue["id"],
				"github_issue": gh_num,
				"status": "pending" if gh_num is not None else "not_created",
			}
			# Persist the file-partition manifest onto each wave entry so the
			# poller-side merge-tree probe can consult it without re-parsing
			# issue bodies. Empty list is persisted explicitly to distinguish
			# "known empty / unknown scope" from "missing".
			entry["files_touched"] = list(issue.get("files_touched", []) or [])
			# Seed stall-tracking fields for issues that already exist
			if gh_num is not None:
				entry["last_seen_phase"] = ""
				entry["status_since_ts"] = now_ts
				entry["stall_recovery_count"] = 0
			wave_issues.append(entry)
		wave_list.append({
			"wave": wave_idx + 1,
			"issues": wave_issues,
		})

	# Store full issue definitions for deferred creation by the poller.
	# Only issues NOT in issue_number_map need to be stored.
	pending_issue_defs: dict[str, dict[str, Any]] = {}
	for issue in data["issues"]:
		if issue["id"] not in issue_number_map:
			pending_issue_defs[issue["id"]] = {
				"title": issue["title"],
				"body": issue["body"],
				"priority": issue["priority"],
				"files_touched": list(issue.get("files_touched", []) or []),
			}

	# Snapshot the tracking issue body at project creation time. The
	# judge prompt reads this snapshot instead of re-fetching the live
	# tracking issue body on every poll tick so (a) the body is
	# guaranteed byte-stable for provider-side prompt-prefix caching,
	# (b) one GH API call per judge tick is eliminated. The tracking
	# body *snapshot* is immutable by contract even though the live
	# GitHub issue body may later be re-rendered from state to reconcile
	# checkbox rows. Validate and clarify-respond continue to read the
	# live body for their own narrower purposes.
	project_body_snapshot = build_tracking_issue_body(
		data, waves, integration_branch=integration_branch
	)

	return {
		"schema_version": "orchestrate_state.v1",
		"project_title": data["project_title"],
		"project_body_snapshot": project_body_snapshot,
		"tracking_body_sync_hash": tracking_body_sync_hash(project_body_snapshot),
		"tracking_body_last_readiness_refresh_hash": tracking_body_sync_hash(project_body_snapshot),
		"total_issues": len(data["issues"]),
		"total_waves": len(waves),
		"current_wave": 1,
		"judge_cycle": 0,
		"judge_stall_cycles": 0,
		"recovery_count": 0,
		"recovery_attempted": False,
		"review_blocked_retries": {},
		"security_pass_cycle": 0,
		"security_pass_status": "pending",
		"security_pass_active_fix_issues": [],
		"security_pass_head_sha": "",
		"status": "in_progress",
		"waves": wave_list,
		"dependency_edges": data.get("dependency_edges", []),
		"issue_number_map": issue_number_map,
		"pending_issue_defs": pending_issue_defs,
		"integration_branch": integration_branch,
		"final_merge_strategy": "squash",
		"final_merge_pr": None,
		"final_merge_status": "pending",
		# Self-healing telemetry for main <-> integration branch divergence.
		# Populated at runtime by the poller; initialised here so that state
		# schema consumers can rely on their presence without migration logic.
		"integration_sync_status": "clean",
		"integration_sync_last_error": "",
		"integration_conflict_dispatch_count": 0,
		"integration_conflict_dispatch_ts": 0,
		"integration_conflict_unresolved_ticks": 0,
	}


def build_tracking_issue_body(
	data: dict[str, Any],
	waves: list[list[dict[str, Any]]],
	integration_branch: str = "",
) -> str:
	"""Build the markdown body for the project tracking issue."""
	lines: list[str] = []
	lines.append(f"## Project: {data['project_title']}")
	lines.append("")
	lines.append(data["project_summary"])
	lines.append("")
	lines.append("---")
	lines.append("")
	lines.append(f"**Total issues:** {len(data['issues'])} | **Waves:** {len(waves)}")
	if integration_branch:
		lines.append(f"**Integration branch:** `{integration_branch}`")
	lines.append("")

	for wave_idx, wave in enumerate(waves):
		lines.append(f"### Wave {wave_idx + 1}")
		lines.append("")
		for issue in wave:
			lines.append(f"- [ ] **{issue['id']}**: {issue['title']} (priority {issue['priority']})")
		lines.append("")

	# Issue #12774: plain list (no checkboxes) of human activation gates.
	# Absent or empty adds no line, so the body stays byte-identical.
	activation_gates = data.get("activation_gates") or []
	if isinstance(activation_gates, list) and activation_gates:
		lines.append(ACTIVATION_GATES_HEADING)
		lines.append("")
		for gate in activation_gates:
			if not isinstance(gate, dict):
				continue
			# Coerce here too: orchestrate.yml passes unvalidated data to
			# build_tracking_state, so the snapshot must match the live body.
			raw_gate_kind = _collapse_activation_gate_text(str(gate.get("kind") or ""))
			gate_kind = _render_activation_gate_text(raw_gate_kind if raw_gate_kind in ACTIVATION_GATE_KINDS else "other")
			gate_name = _render_activation_gate_text(gate.get("name"))
			gate_action = _render_activation_gate_text(gate.get("action"))
			lines.append(f"- {gate_kind}: {gate_name} \u2014 {gate_action}")
		lines.append("")

	if data.get("dependency_edges"):
		lines.append("### Dependencies")
		lines.append("")
		for edge in data["dependency_edges"]:
			lines.append(f"- `{edge['from']}` -> `{edge['to']}`")
		lines.append("")

	lines.append("---")
	lines.append("*This issue is managed by the AI orchestrator. Do not edit manually.*")
	lines.append("`ai:orchestrator-tracking`")
	return "\n".join(lines)


def render_tracking_issue_body_from_state(
	state: dict[str, Any],
	template_body: str | None = None,
) -> str:
	"""Render the live tracking issue body from orchestrator state.

	The cached ``project_body_snapshot`` remains the canonical immutable
	template for judge prompt caching. The live GitHub issue body may be
	re-rendered from state so completed sub-issue rows flip from ``[ ]`` to
	``[x]`` without losing the original summary/dependencies/footer text.
	"""
	body_template = template_body if template_body is not None else str(state.get("project_body_snapshot", "") or "")
	if not body_template.strip():
		raise OrchestrateError("Tracking issue body template is required to render live body state")

	issue_status_by_id: dict[str, str] = {}
	issues_by_wave: dict[int, list[dict[str, Any]]] = {}
	issue_id_order: list[str] = []
	for wave in state.get("waves", []) or []:
		if not isinstance(wave, dict):
			continue
		wave_num = wave.get("wave")
		if not isinstance(wave_num, int):
			continue
		wave_issues: list[dict[str, Any]] = []
		for issue in wave.get("issues", []) or []:
			if not isinstance(issue, dict):
				continue
			issue_id = str(issue.get("id", "") or "").strip()
			if not issue_id:
				continue
			payload = {
				"id": issue_id,
				"status": str(issue.get("status", "") or ""),
				"github_issue": issue.get("github_issue"),
				"wave": wave_num,
			}
			issue_status_by_id[issue_id] = payload["status"]
			issue_id_order.append(issue_id)
			wave_issues.append(payload)
		issues_by_wave[wave_num] = wave_issues

	if not issue_status_by_id:
		raise OrchestrateError("Tracking state contains no issue rows to reconcile")

	def _synthesized_issue_line(issue: dict[str, Any], prefix: str) -> str:
		checkbox = "x" if issue["status"] in TRACKING_BODY_CHECKED_STATUSES else " "
		gh_num = issue.get("github_issue")
		if isinstance(gh_num, int) or (isinstance(gh_num, str) and gh_num.isdigit()):
			suffix = f" **{issue['id']}**: #{gh_num}"
		else:
			suffix = f" **{issue['id']}**: pending creation"
		return f"{prefix}[{checkbox}]{suffix}"

	lines = body_template.splitlines()
	section_starts = [idx for idx, line in enumerate(lines) if line.startswith("### ")]
	section_end_by_start = {
		start: (section_starts[pos + 1] if pos + 1 < len(section_starts) else len(lines))
		for pos, start in enumerate(section_starts)
	}
	wave_sections: list[tuple[int, int]] = []
	for idx, line in enumerate(lines):
		match = TRACKING_BODY_WAVE_HEADING_RE.match(line)
		if match is None:
			continue
		wave_sections.append((idx, int(match.group("wave"))))

	rendered_lines: list[str] = []
	matched_ids: set[str] = set()
	duplicate_ids: set[str] = set()
	saw_issue_row = False
	seen_wave_numbers: set[int] = set()
	cursor = 0
	for start_idx, wave_num in wave_sections:
		end_idx = section_end_by_start.get(start_idx, len(lines))
		rendered_lines.extend(lines[cursor:start_idx])
		block_lines = lines[start_idx:end_idx]
		block_output: list[str] = []
		expected_issues = issues_by_wave.get(wave_num, [])
		expected_ids = {issue["id"] for issue in expected_issues}
		matched_in_wave: set[str] = set()
		insertion_prefix = "- "
		last_issue_output_idx: int | None = None
		seen_wave_numbers.add(wave_num)

		for line in block_lines:
			match = TRACKING_BODY_ISSUE_LINE_RE.match(line)
			if match is None:
				block_output.append(line)
				continue

			saw_issue_row = True
			issue_id = match.group("id").strip()
			if expected_ids:
				insertion_prefix = match.group("prefix") or insertion_prefix
			if issue_id not in expected_ids:
				block_output.append(line)
				last_issue_output_idx = len(block_output) - 1
				continue

			if issue_id in matched_ids:
				duplicate_ids.add(issue_id)
			matched_ids.add(issue_id)
			matched_in_wave.add(issue_id)

			checkbox = "x" if issue_status_by_id[issue_id] in TRACKING_BODY_CHECKED_STATUSES else " "
			block_output.append(f"{match.group('prefix')}[{checkbox}]{match.group('suffix')}")
			last_issue_output_idx = len(block_output) - 1

		missing_in_wave = [issue for issue in expected_issues if issue["id"] not in matched_in_wave]
		if missing_in_wave:
			if last_issue_output_idx is not None:
				insert_at = last_issue_output_idx + 1
			else:
				insert_at = 1
				while insert_at < len(block_output) and block_output[insert_at].strip() == "":
					insert_at += 1
			inserted_lines = [_synthesized_issue_line(issue, insertion_prefix) for issue in missing_in_wave]
			block_output[insert_at:insert_at] = inserted_lines
			matched_ids.update(issue["id"] for issue in missing_in_wave)

		rendered_lines.extend(block_output)
		cursor = end_idx

	rendered_lines.extend(lines[cursor:])

	if duplicate_ids:
		dups = ", ".join(sorted(duplicate_ids))
		raise OrchestrateError(f"Tracking issue body template repeats local issue id(s): {dups}")

	missing_wave_numbers = sorted(wave_num for wave_num, issues in issues_by_wave.items() if issues and wave_num not in seen_wave_numbers)
	if missing_wave_numbers:
		preview = ", ".join(str(wave_num) for wave_num in missing_wave_numbers[:10])
		raise OrchestrateError(
			"Tracking issue body template is missing wave heading(s): "
			f"{preview}"
		)

	missing_ids = [issue_id for issue_id in issue_id_order if issue_id not in matched_ids]
	if missing_ids:
		preview = ", ".join(missing_ids[:10])
		if len(missing_ids) > 10:
			preview += f", ... +{len(missing_ids) - 10} more"
		if saw_issue_row or wave_sections:
			raise OrchestrateError(
				"Tracking issue body template is missing local issue id(s): "
				f"{preview}"
			)
		raise OrchestrateError(
			"Tracking issue body template does not contain parseable sub-issue rows; "
			f"missing ids: {preview}"
		)

	security_pass_status = str(state.get("security_pass_status", "pending") or "pending")
	security_pass_cycle = state.get("security_pass_cycle", 0)
	if not isinstance(security_pass_cycle, int) or isinstance(security_pass_cycle, bool) or security_pass_cycle < 0:
		security_pass_cycle = 0
	security_pass_head_sha = str(state.get("security_pass_head_sha", "") or "")
	security_pass_active_fix_issues = state.get("security_pass_active_fix_issues", [])
	if not isinstance(security_pass_active_fix_issues, list):
		security_pass_active_fix_issues = []
	security_pass_visible = (
		str(state.get("status", "") or "") in {"security-pass", "security-pass-fixing"}
		or security_pass_status != "pending"
		or security_pass_cycle > 0
		or bool(security_pass_head_sha)
		or bool(security_pass_active_fix_issues)
	)
	security_pass_fix_display = ", ".join(
		f"#{issue_number}"
		for issue_number in security_pass_active_fix_issues
		if isinstance(issue_number, int) and not isinstance(issue_number, bool) and issue_number > 0
	) or "none"
	security_pass_waived_count = _security_pass_waived_count(state)
	security_pass_block = "\n".join(
		[
			"<!-- orchestrator:security-pass -->",
			"### Security pass",
			f"- Status: `{security_pass_status}`",
			f"- Completed fix cycles: {security_pass_cycle}",
			f"- Audited integration SHA: `{security_pass_head_sha or 'none'}`",
			f"- Active fix issue: {security_pass_fix_display}",
			*([f"- Waived findings: {security_pass_waived_count}"] if security_pass_waived_count else []),
			"<!-- /orchestrator:security-pass -->",
		]
	)
	rendered = "\n".join(rendered_lines)
	rendered = re.sub(
		r"\n*<!-- orchestrator:security-pass -->.*?<!-- /orchestrator:security-pass -->\n*",
		"\n",
		rendered,
		flags=re.DOTALL,
	).rstrip()
	if security_pass_visible:
		footer_marker = "\n---\n*This issue is managed by the AI orchestrator. Do not edit manually.*"
		if footer_marker in rendered:
			rendered = rendered.replace(footer_marker, f"\n\n{security_pass_block}{footer_marker}", 1)
		else:
			rendered = f"{rendered}\n\n{security_pass_block}"
	if body_template.endswith("\n"):
		rendered += "\n"
	return rendered


def _security_pass_waived_count(state: dict[str, Any]) -> int:
	"""Count the accepted (waived) security-pass findings recorded in state.

	Rendered as a `- Waived findings: N` row only when non-zero, so bodies of
	projects that never waived anything are byte-identical to before.
	"""
	waived = state.get("security_pass_waived_findings", [])
	if not isinstance(waived, list):
		return 0
	return sum(
		1
		for row in waived
		if isinstance(row, dict) and isinstance(row.get("finding_id"), str) and row.get("finding_id")
	)


def format_wave_status_comment(state: dict[str, Any], wave_idx: int) -> str:
	"""Format a status comment for a completed wave."""
	wave = state["waves"][wave_idx]
	lines: list[str] = []
	lines.append(f"## Wave {wave['wave']} Status")
	lines.append("")
	for issue in wave["issues"]:
		gh_num = issue.get("github_issue", "?")
		status = issue.get("status", "unknown")
		marker = "x" if status == "merged" else " "
		lines.append(f"- [{marker}] #{gh_num} — `{issue['id']}` — {status}")
	lines.append("")
	security_pass_status = str(state.get("security_pass_status", "pending") or "pending")
	security_pass_cycle = state.get("security_pass_cycle", 0)
	security_pass_head_sha = str(state.get("security_pass_head_sha", "") or "")
	security_pass_active_fix_issues = state.get("security_pass_active_fix_issues", [])
	if not isinstance(security_pass_cycle, int) or isinstance(security_pass_cycle, bool) or security_pass_cycle < 0:
		security_pass_cycle = 0
	if not isinstance(security_pass_active_fix_issues, list):
		security_pass_active_fix_issues = []
	security_pass_visible = (
		str(state.get("status", "") or "") in {"security-pass", "security-pass-fixing"}
		or security_pass_status != "pending"
		or security_pass_cycle > 0
		or bool(security_pass_head_sha)
		or bool(security_pass_active_fix_issues)
	)
	security_pass_fix_display = ", ".join(
		f"#{issue_number}"
		for issue_number in security_pass_active_fix_issues
		if isinstance(issue_number, int) and not isinstance(issue_number, bool) and issue_number > 0
	) or "none"
	if security_pass_visible:
		lines.append("### Security pass")
		lines.append(f"- Status: `{security_pass_status}`")
		lines.append(f"- Completed fix cycles: {security_pass_cycle}")
		lines.append(f"- Audited integration SHA: `{security_pass_head_sha or 'none'}`")
		lines.append(f"- Active fix issue: {security_pass_fix_display}")
		security_pass_waived_count = _security_pass_waived_count(state)
		if security_pass_waived_count:
			lines.append(f"- Waived findings: {security_pass_waived_count}")
		lines.append("")
	return "\n".join(lines)


# ---------------------------------------------------------------------------
# Stall detection and self-healing
# ---------------------------------------------------------------------------

# Label priority order — first match wins when determining the current phase.
PHASE_LABELS_PRIORITY: list[str] = [
	"ai:merged",
	"ai:closed",
	"ai:needs-human",
	"ai:claude-capacity-wait",
	# Plan split to an orchestrator project (Q151/Q152): the project owns the
	# work and the poller closes the source issue when it completes.
	"ai:split-to-project",
	"ai:blocked",
	# Dependency wait (stuck-states P8 / confine plan Phase 4a): the item waits
	# on a PR, issue or release. Human latches (ai:needs-human, ai:blocked)
	# outrank it; it outranks every failure and stage label.
	"ai:waiting-on-dependency",
	"ai:clarify-failed",
	"ai:clarify-respond-failed",
	"ai:plan-failed",
	"ai:implement-diagnose-failed",
	"ai:review-autofix-failed",
	"ai:validate-failed",
	"ai:integration-judge-failed",
	"ai:log-analysis-failed",
	"ai:memory-maintenance-failed",
	"ai:security-pass-failed",
	"ai:security-pass-fixing",
	"ai:security-pass",
	"ai:ready-to-merge",
	"ai:review-blocked",
	"ai:implementation-failed",
	"ai:validated",
	"ai:validation-failed",
	"ai:validation-fixing",
	"ai:validation-recovery",
	"ai:validating",
	"ai:done",
	"ai:implementing",
	"ai:awaiting-approval",
	"ai:planning",
	"ai:clarification",
]

TERMINAL_PHASES: set[str] = {
	"ai:merged",
	"ai:closed",
	"ai:validated",
	"ai:validation-failed",
	"ai:clarify-failed",
	"ai:clarify-respond-failed",
	"ai:plan-failed",
	"ai:implement-diagnose-failed",
	"ai:review-autofix-failed",
	"ai:validate-failed",
	"ai:integration-judge-failed",
	"ai:log-analysis-failed",
	"ai:memory-maintenance-failed",
	"ai:security-pass-failed",
}
VALIDATION_DISPATCH_BLOCKING_TERMINAL_PHASES: set[str] = TERMINAL_PHASES - {"ai:closed"}
VALIDATION_DISPATCH_BLOCKING_FAILURE_LABELS: set[str] = (
	VALIDATION_DISPATCH_BLOCKING_TERMINAL_PHASES - {"ai:merged", "ai:validated"}
) | {"ai:implementation-failed"}
TERMINAL_WAVE_STATUSES: set[str] = {"merged", "closed", "skipped", "not_created"}
BLOCKER_TERMINAL_WAVE_STATUSES: set[str] = {"merged", "closed", "skipped", "not_created"}

# Phases already handled by dedicated logic in the poller — stall detector
# should not double-act on these.
#
# ai:review-blocked was previously in this set, but the review/autofix
# workflow's dedicated handler (review_rb_judge.sh) only runs inline at
# the end of a review_autofix.yml run — it has no standalone trigger.
# When the dedicated handler goes silent (e.g. the empty-editor failure
# mode that stamps ai:review-blocked on linked issues without ever
# running the judge), the phase has no autonomous escape.  The stall
# detector therefore now covers ai:review-blocked too: its ladder
# dispatches review_rb_judge_dispatch.yml (which runs review_autofix.yml
# with force_rb_judge=true) past the per-phase stall threshold.  See
# STALL_RECOVERY_ACTIONS["ai:review-blocked"] below.
DEDICATED_HANDLER_PHASES: set[str] = {
	"ai:needs-human",
	# Claude pool capacity wait (issue #7251): the hourly resume pass owns it.
	"ai:claude-capacity-wait",
	# Plan split source issue (Q152): close_plan_split_source_if_needed owns it.
	"ai:split-to-project",
	"ai:blocked",
	# Dependency wait (stuck-states P8): the dependency-wait resume scan owns
	# it, so detect_stalls and the failure-fingerprint breaker skip it.
	"ai:waiting-on-dependency",
	"ai:implementation-failed",
	"ai:validating",
	"ai:validation-fixing",
	"ai:security-pass",
	"ai:security-pass-fixing",
}

# Human-gated latch labels that implement.yml refuses to redispatch on
# (its "Validate approval phase label" step exits with
# ``AI_PHASE_GATE_V1 ... reason=destructive_blocked|scope_blocked
# outcome=skip`` while the issue keeps ai:awaiting-approval).  They are
# not phase labels — determine_phase() ignores them — so the stall
# detector used to see a plain ai:awaiting-approval stall and post
# ``/approved`` (auto_approve, then retrigger_implement via the stall
# judge) once per poll cycle, each round a no-op implement run plus a
# codex stall-judge run plus Telegram alerts, until the recovery budget
# closed the issue and the judge regenerated it under a fresh number
# (issue #3906 on shubhodeep1/tele-funtoken-msg-scoring, 2026-09-01).
# The guard that latches ai:destructive-blocked / ai:scope-blocked
# already posted the human-facing comment and CRITICAL alert, so stall recovery must pause exactly like
# it does for ai:needs-human until a human removes the latch.
# ai:workflow-heal-escalated (issue #9248) is latched too: the workflow
# failure heal intake sets it when a heal issue's own clarify / plan /
# implement run fails the way the issue was filed for, or when the heal
# lineage cap is hit, and post-merge verification
# (workflow_failure_heal_verify.sh) sets it when a heal fix did not hold
# for the second time.  Retrying such an issue only re-runs the failing
# phase and adds another occurrence, so stall recovery pauses until a
# human removes the label.  Appended last so first-match results for
# the existing labels do not change.
STALL_RECOVERY_LATCH_LABELS: tuple[str, ...] = (
	"ai:destructive-blocked",
	"ai:scope-blocked",
	"ai:workflow-heal-escalated",
)


# Issue #11770: only the repository owner's own /approved starts
# implementation for an issue carrying this label; automation never approves
# its plan. A gate label, not a phase and not a stall latch: stall recovery
# skips it only at ai:awaiting-approval (detect_stalls), so review and CI
# recovery after an owner approval keep working.
OWNER_APPROVAL_REQUIRED_LABEL = "ai:owner-approval-required"


def stall_recovery_latch_label(labels: Any) -> str | None:
	"""Return the first STALL_RECOVERY_LATCH_LABELS entry present in *labels*.

	*labels* is normally the issue's label-name list, but the argument is
	typed ``Any`` on purpose: label payloads come from GitHub API JSON and
	the poller's caches, so ``None`` or a non-list value must fail open
	to ``None`` (no latch, stall recovery may act) instead of raising.
	"""
	if not isinstance(labels, (list, tuple, set, frozenset)):
		return None
	for latch_label in STALL_RECOVERY_LATCH_LABELS:
		if latch_label in labels:
			return latch_label
	return None


# Heal `already-fixed` release waits (#10835). Copied from
# scripts/dependency_wait_resume.py (WAIT_MARKER_RE / RESUME_MARKER_RE /
# HEAL_PARK_SOURCE), not imported: that helper runs as ``python3 -I``.
# A parity test keeps the copies aligned.
HEAL_RELEASE_WAIT_MARKER_RE = re.compile(r"<!--\s*AI_DEPENDENCY_WAIT_V1\s+(\{[^<>]{1,1000}\})\s*-->")
HEAL_RELEASE_WAIT_RESUMED_RE = re.compile(
	r"<!--\s*AI_DEPENDENCY_WAIT_RESUMED_V1 issue=([0-9]{1,10}) target=(\S{1,200}) since=(\S{1,64}) outcome=(answer|reclarify|approved)\s*-->"
)
HEAL_RELEASE_WAIT_SOURCE = "heal_already_fixed"
HEAL_RELEASE_WAIT_HEADING = "Waiting on release: fix `"
HEAL_RELEASE_WAIT_DISABLED_TOKEN = "AI_DEPENDENCY_WAIT_DISABLED_V1"
# A later /approved or /answer (the park and escalation comments' manual
# hand-off), or a /reclarify (a person sent the item back to clarification),
# ends the wait as far as stall recovery is concerned. It counts only when it
# opens the comment at character zero, as the wrappers' startsWith triggers
# require (used with .match, no leading whitespace, any letter case, so a plan
# comment's "To proceed reply: /approved" footer never does) and comes from
# the trusted login or an OWNER/MEMBER/COLLABORATOR.
HEAL_RELEASE_WAIT_MANUAL_RE = re.compile(r"/(?:approved|answer|reclarify)\b", re.IGNORECASE)
HEAL_RELEASE_WAIT_TRUSTED_ASSOCIATIONS = frozenset(("OWNER", "MEMBER", "COLLABORATOR"))
HEAL_RELEASE_WAIT_MAX_AGE_DAYS = 7


def _heal_release_comment_author(comment: dict[str, Any]) -> str:
	for key in ("user", "author"):
		author = comment.get(key)
		if isinstance(author, dict) and isinstance(author.get("login"), str):
			return author["login"]
	return ""


def _heal_release_comment_association(comment: dict[str, Any]) -> str:
	"""REST ``author_association`` or GraphQL ``authorAssociation``; empty when absent."""
	value = comment.get("author_association") or comment.get("authorAssociation") or ""
	return value.upper() if isinstance(value, str) else ""


def _heal_release_max_age_days() -> int:
	raw = os.environ.get("DEPENDENCY_WAIT_ESCALATE_DAYS", str(HEAL_RELEASE_WAIT_MAX_AGE_DAYS)).strip()
	if not re.fullmatch(r"[0-9]{1,4}", raw) or not 1 <= int(raw) <= 9999:
		return HEAL_RELEASE_WAIT_MAX_AGE_DAYS
	return int(raw)


def heal_release_wait_pending(comments: Any, trusted_login: Any, now: datetime | None = None, max_age_days: int | None = None) -> bool:
	"""True when the newest trusted wait marker is a pending heal fix wait.

	See ``heal_release_wait_pending_marker`` for the rules.
	"""
	return heal_release_wait_pending_marker(comments, trusted_login, now, max_age_days) is not None


def heal_release_wait_pending_marker(comments: Any, trusted_login: Any, now: datetime | None = None, max_age_days: int | None = None) -> dict[str, Any] | None:
	"""Payload of the newest trusted wait marker when it is a pending heal fix wait, else None.

	Stall recovery's backstop for an item whose ``AI_DEPENDENCY_WAIT_V1``
	heal fix marker posted but whose ``ai:waiting-on-dependency`` label add
	failed: the re-approve ladder must not run while the consumer's wrapper
	pin still lacks the fix. Accepts REST (``user.login``) and GraphQL
	(``author.login``) comment shapes, in posting order. A marker counts only
	from *trusted_login* and only in a comment that starts with the park
	heading. The wait ends (None) on a later trusted
	``AI_DEPENDENCY_WAIT_RESUMED_V1`` with the same ``since``, a later trusted
	``AI_DEPENDENCY_WAIT_DISABLED_V1`` (switch-off), a later comment that opens
	with ``/approved`` or ``/answer`` from the trusted login or an
	OWNER/MEMBER/COLLABORATOR (manual hand-off), or once ``since`` is older than
	``DEPENDENCY_WAIT_ESCALATE_DAYS`` (default 7), so the skip is bounded.
	Malformed input returns None.
	"""
	if not isinstance(comments, list) or not isinstance(trusted_login, str) or not trusted_login:
		return None
	login = trusted_login.lower()
	now = now or datetime.now(timezone.utc)
	days = max_age_days if isinstance(max_age_days, int) and max_age_days > 0 else _heal_release_max_age_days()
	entries = [
		(
			comment.get("body"),
			_heal_release_comment_author(comment).lower() == login,
			_heal_release_comment_association(comment) in HEAL_RELEASE_WAIT_TRUSTED_ASSOCIATIONS,
		)
		for comment in comments
		if isinstance(comment, dict) and isinstance(comment.get("body"), str)
	]
	for index in range(len(entries) - 1, -1, -1):
		body, trusted, _collaborator = entries[index]
		if not trusted or "AI_DEPENDENCY_WAIT_V1" not in body:
			continue
		matches = HEAL_RELEASE_WAIT_MARKER_RE.findall(body)
		if not matches:
			return None
		try:
			payload = json.loads(matches[-1])
		except ValueError:
			return None
		if isinstance(payload, dict) and payload.get("kind") == "release" and "fix_sha" in payload \
			and not body.startswith(HEAL_RELEASE_WAIT_HEADING):
			# A fix marker quoted inside another pipeline comment is not a wait.
			continue
		if not isinstance(payload, dict) or payload.get("kind") != "release" or payload.get("source") != HEAL_RELEASE_WAIT_SOURCE:
			return None
		fix_sha = payload.get("fix_sha")
		since = payload.get("since")
		if not isinstance(fix_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", fix_sha) or not isinstance(since, str) or not since:
			return None
		try:
			since_dt = datetime.fromisoformat(since.replace("Z", "+00:00"))
		except ValueError:
			return None
		if since_dt.tzinfo is None or (now - since_dt).total_seconds() > days * 86400:
			return None
		if since_dt > now or payload.get("phase") not in HEAL_RELEASE_WAIT_STRIP_LABELS:
			# Same rejections as dependency_wait_resume._validate_fix_wait, so a
			# relabel never hands the scan a marker it reports as invalid.
			return None
		for later, later_trusted, later_collaborator in entries[index + 1:]:
			if (later_trusted or later_collaborator) and HEAL_RELEASE_WAIT_MANUAL_RE.match(later):
				return None
			if not later_trusted:
				continue
			if HEAL_RELEASE_WAIT_DISABLED_TOKEN in later:
				return None
			for match in HEAL_RELEASE_WAIT_RESUMED_RE.finditer(later):
				if match.group(3) == since:
					return None
		return payload
	return None


HEAL_RELEASE_WAIT_LABEL = "ai:waiting-on-dependency"
# Issue #11134: marker label the plan stage adds when it closes an issue as not
# planned from an answered "build nothing" clarification decision.
NOT_PLANNED_DECISION_LABEL = "ai:not-planned-decision"
# Copy of scripts/dependency_wait_resume.py HEAL_PARK_STRIP_LABELS (parity
# test): the stage labels a heal park takes off so a queued /approved cannot
# run implement on the old wrapper pin.
HEAL_RELEASE_WAIT_STRIP_LABELS: dict[str, tuple[str, ...]] = {
	"implement": ("ai:awaiting-approval", "ai:implementing", "ai:implementation-failed"),
	"plan": ("ai:planning", "ai:plan-failed", "ai:clarification"),
}


def heal_release_wait_relabel_plan(events: Any, trusted_login: Any, marker: Any, labels: Any) -> tuple[str, list[str]]:
	"""What stall recovery's #10835 backstop does for a pending heal fix wait without its label.

	Returns ``("released", [])`` when the trusted login applied
	``ai:waiting-on-dependency`` at or after the marker's ``since`` and the
	newest event for that label is its removal (the park succeeded and the
	label was later removed on purpose, for example by the park comment's
	manual hand-off: the backstop must not put it back), or when the live
	labels hold another phase's stage label and none of the marker's phase
	(the item moved on, as ``park_release_fix``'s ``phase_mismatch``),
	``("unreadable", [])`` when *events* or *marker* is malformed, otherwise
	``("relabel", [stage labels to remove])``: the park's label add failed, so
	the backstop finishes it the way ``_repair_half_park`` does. *events* is
	the REST ``issues/<n>/events`` list, flat or ``--slurp`` pages; an event
	without a parseable ``created_at`` never counts as a release (same rule as
	``_repair_half_park``). *labels* are the issue's current label names.
	"""
	if not isinstance(trusted_login, str) or not trusted_login or not isinstance(marker, dict):
		return "unreadable", []
	since = marker.get("since")
	try:
		since_dt = datetime.fromisoformat(since.replace("Z", "+00:00")) if isinstance(since, str) else None
	except ValueError:
		since_dt = None
	if since_dt is None or since_dt.tzinfo is None or not isinstance(events, list):
		return "unreadable", []
	flat: list[Any] = []
	for item in events:
		if isinstance(item, list):
			flat.extend(item)
		else:
			flat.append(item)
	login = trusted_login.lower()
	# Released only when the trusted login applied the wait label at or after
	# since AND the newest wait-label event is a removal. A bare add means the
	# park finished after the poller's label snapshot: the label is on, so
	# relabel (an idempotent add) rather than letting the ladder run.
	trusted_add_seen = False
	last_wait_event = ""
	for event in flat:
		if not isinstance(event, dict) or event.get("event") not in ("labeled", "unlabeled"):
			continue
		label = event.get("label")
		if not isinstance(label, dict) or label.get("name") != HEAL_RELEASE_WAIT_LABEL:
			continue
		last_wait_event = event["event"]
		if last_wait_event != "labeled":
			continue
		actor = event.get("actor")
		if not isinstance(actor, dict) or not isinstance(actor.get("login"), str) or actor["login"].lower() != login:
			continue
		created = event.get("created_at")
		try:
			created_dt = datetime.fromisoformat(created.replace("Z", "+00:00")) if isinstance(created, str) else None
		except ValueError:
			created_dt = None
		if created_dt is not None and created_dt.tzinfo is not None and created_dt >= since_dt:
			trusted_add_seen = True
	if trusted_add_seen and last_wait_event == "unlabeled":
		return "released", []
	names = set()
	for label in labels if isinstance(labels, list) else []:
		name = label.get("name") if isinstance(label, dict) else label
		if isinstance(name, str):
			names.add(name)
	phase = marker.get("phase") if isinstance(marker.get("phase"), str) else ""
	strip = HEAL_RELEASE_WAIT_STRIP_LABELS.get(phase, ())
	other_stage = {name for other, group in HEAL_RELEASE_WAIT_STRIP_LABELS.items() if other != phase for name in group}
	if names & other_stage and not names & set(strip):
		# The item moved to another phase since the park (for example a
		# /reclarify): the wait is over, as park_release_fix's phase_mismatch.
		return "released", []
	return "relabel", [name for name in strip if name in names]


# Escalating recovery actions per detected phase.
# The poller indexes into this list using the per-issue stall_recovery_count.
# If recovery_count exceeds the list length, the last entry is repeated.
# After MAX_STALL_RECOVERIES_PER_ISSUE total attempts the poller skips the
# issue (adds ai:closed) so the wave can advance and the judge handles it.
# Per-phase stall thresholds (minutes).  Phases not listed here fall back to
# the global --threshold-minutes value passed on the CLI.
DEFAULT_PHASE_STALL_THRESHOLDS: dict[str, int] = {
	"no_labels": 60,
	"ai:clarification": 60,
	"ai:planning": 60,
	"ai:awaiting-approval": 60,
	"ai:implementing": 120,
	"ai:done": 120,
	"ai:ready-to-merge": 60,
	# ai:review-blocked: matches ai:done (120 min) so an in-flight
	# review_autofix run that legitimately takes a long time to reach
	# the inline rb_judge step does not get double-dispatched by the
	# stall loop's dispatch_rb_judge action.
	"ai:review-blocked": 120,
}

RUN_STALL_JUDGE_ACTION = "run_stall_judge"

STALL_RECOVERY_ACTIONS: dict[str, list[str]] = {
	"no_labels": [
		"retrigger_pipeline",
		"retrigger_pipeline",
		"escalate_human",
	],
	"ai:clarification": [
		"auto_respond_clarify",
		"auto_respond_clarify",
		"escalate_human",
	],
	"ai:planning": [
		"retrigger_plan",
		"retrigger_plan",
		"escalate_human",
	],
	"ai:awaiting-approval": [
		"auto_approve",
		"auto_approve",
		"escalate_human",
	],
	"ai:implementing": [
		"retrigger_implement",
		"retrigger_implement",
		"escalate_human",
	],
	"ai:done": [
		"retrigger_review",
		"retrigger_review",
		"escalate_human",
	],
	"ai:ready-to-merge": [
		"attempt_merge",
		"attempt_merge",
		"escalate_human",
	],
	"ai:validating": [
		"retrigger_validate",
		"retrigger_validate",
		"escalate_human",
	],
	# ai:review-blocked recovery: the dispatch_rb_judge action triggers
	# review_rb_judge_dispatch.yml via workflow_dispatch, which runs
	# review_autofix.yml with force_rb_judge=true — i.e. the dedicated
	# review-blocked judge (scripts/review_rb_judge.sh) decides the next
	# step (merge, fix, or close_and_reissue).  The two dispatch_rb_judge
	# rungs mirror the two-retry allowance used elsewhere; escalate_human
	# is the terminal fallback when ENABLE_STALL_HUMAN_TERMINALIZATION=true.
	"ai:review-blocked": [
		"dispatch_rb_judge",
		"dispatch_rb_judge",
		"escalate_human",
	],
}

VALID_STALL_RECOVERY_ACTIONS: set[str] = {
	action
	for ladder in STALL_RECOVERY_ACTIONS.values()
	for action in ladder
}
VALID_STALL_RECOVERY_ACTIONS.update({
	"close_and_reissue",
	"resolve_merge_conflict",
	"retrigger_validate",
})

STALL_RECOVERY_ACTION_PRIORITY: dict[str, int] = {
	"retrigger_pipeline": 10,
	"auto_respond_clarify": 20,
	"retrigger_plan": 30,
	"auto_approve": 40,
	"retrigger_implement": 50,
	"retrigger_review": 60,
	"resolve_merge_conflict": 65,
	"dispatch_rb_judge": 68,
	"retrigger_validate": 70,
	"attempt_merge": 80,
	"close_and_reissue": 90,
	"escalate_human": 100,
}

PHASE_FAILURE_MARKER_RE = re.compile(
	r"<!--\s*AI_PHASE_FAILURE_V1\s*\n(.*?)\nAI_PHASE_FAILURE_V1\s*-->",
	re.DOTALL,
)

PHASE_FAILURE_PHASE_TO_PHASE_LABEL: dict[str, str] = {
	"clarify": "ai:clarification",
	"clarify-respond": "ai:clarification",
	"plan": "ai:planning",
	"implement": "ai:implementing",
	"review-autofix": "ai:done",
	"validate": "ai:validating",
	"integration-judge": "ai:ready-to-merge",
	"log-analysis": "ai:validation-fixing",
	"memory-maintenance": "ai:validation-fixing",
}

PHASE_FAILURE_PHASE_TO_FAILURE_LABEL: dict[str, str] = {
	"clarify": "ai:clarify-failed",
	"clarify-respond": "ai:clarify-respond-failed",
	"plan": "ai:plan-failed",
	"implement": "ai:implement-diagnose-failed",
	"review-autofix": "ai:review-autofix-failed",
	"validate": "ai:validate-failed",
	"integration-judge": "ai:integration-judge-failed",
	"log-analysis": "ai:log-analysis-failed",
	"memory-maintenance": "ai:memory-maintenance-failed",
}


def _stable_int(value: Any, default: int = 0) -> int:
	try:
		return int(value)
	except (TypeError, ValueError):
		return default


def parse_phase_failure_markers(comments: list[dict[str, Any]]) -> list[dict[str, Any]]:
	"""Extract and normalize every AI_PHASE_FAILURE_V1 marker from comments."""
	markers: list[dict[str, Any]] = []
	for comment in comments:
		if not isinstance(comment, dict):
			continue
		body = comment.get("body")
		if not isinstance(body, str) or "AI_PHASE_FAILURE_V1" not in body:
			continue
		created_at_raw = comment.get("created_at")
		if not isinstance(created_at_raw, str) or not created_at_raw.strip():
			created_at_raw = comment.get("createdAt")
		created_at = created_at_raw.strip() if isinstance(created_at_raw, str) else ""
		comment_id = _stable_int(comment.get("id"), 0)
		for match in PHASE_FAILURE_MARKER_RE.finditer(body):
			raw_payload = (match.group(1) or "").strip()
			if not raw_payload:
				continue
			try:
				payload = json.loads(raw_payload)
			except ValueError:
				continue
			if not isinstance(payload, dict):
				continue
			recommended_action_raw = payload.get("recommended_resume_action", "")
			phase_raw = payload.get("phase", "")
			run_id_raw = payload.get("workflow_run_id", "")
			ts_raw = payload.get("timestamp", "")
			recommended_action = recommended_action_raw.strip() if isinstance(recommended_action_raw, str) else ""
			phase = phase_raw.strip() if isinstance(phase_raw, str) else ""
			run_id = run_id_raw.strip() if isinstance(run_id_raw, str) else ""
			marker_ts = ts_raw.strip() if isinstance(ts_raw, str) else ""
			markers.append(
				{
					"comment_id": comment_id,
					"created_at": created_at,
					"timestamp": marker_ts or created_at,
					"phase": phase,
					"recommended_resume_action": recommended_action,
					"workflow_run_id": run_id,
					"workflow_run_url": payload.get("workflow_run_url"),
					"payload": payload,
				}
			)
	markers.sort(
		key=lambda item: (
			str(item.get("timestamp", "") or item.get("created_at", "") or ""),
			_stable_int(item.get("comment_id"), 0),
		),
		reverse=True,
	)
	return markers


def _phase_failure_markers_to_evidence(markers: list[dict[str, Any]]) -> list[dict[str, Any]]:
	evidence: list[dict[str, Any]] = []
	for marker in markers:
		action = marker.get("recommended_resume_action")
		if not isinstance(action, str) or action not in STALL_RECOVERY_ACTION_PRIORITY:
			continue
		evidence.append(
			{
				"action": action,
				"source": "phase_failure_marker",
				"phase": marker.get("phase", ""),
				"workflow_run_id": marker.get("workflow_run_id", ""),
				"timestamp": marker.get("timestamp", "") or marker.get("created_at", ""),
				"comment_id": _stable_int(marker.get("comment_id"), 0),
				"marker": marker,
			}
		)
	return evidence


def _linked_pr_base_ref(linked_pr: dict[str, Any]) -> str:
	"""The linked PR's base branch from a cache (base_ref / baseRefName) or REST (.base.ref) shape."""
	for key in ("base_ref", "baseRefName"):
		value = linked_pr.get(key)
		if isinstance(value, str) and value.strip():
			return value.strip()
	base = linked_pr.get("base")
	if isinstance(base, dict) and isinstance(base.get("ref"), str):
		return base["ref"].strip()
	return ""


def _linked_pr_evidence(
	linked_pr: dict[str, Any] | None,
	*,
	default_branch: str | None = None,
	declared_branch: str | None = None,
	is_managed: bool = False,
) -> dict[str, Any] | None:
	"""Evidence action implied by the linked PR's state.

	Issue #9481: when ``default_branch`` is given and the PR's base is known, a
	merged PR implies ``attempt_merge`` only when it merged into the default
	branch, the declared integration branch, or (managed issues without a
	declared branch) an ``orchestrator/project-*`` branch. Any other base
	returns None so the judge's decision stands. A missing base or no
	``default_branch`` keeps the legacy behaviour.
	"""
	if not isinstance(linked_pr, dict):
		return None
	if bool(linked_pr.get("merged")):
		base_ref = _linked_pr_base_ref(linked_pr) if default_branch else ""
		if base_ref and not (
			base_ref == default_branch
			or (declared_branch and base_ref == declared_branch)
			or (is_managed and not declared_branch and base_ref.startswith("orchestrator/project-"))
		):
			return None
		return {
			"action": "attempt_merge",
			"source": "linked_pr_state",
			"timestamp": str(linked_pr.get("headPushedAt") or ""),
			"comment_id": 0,
		}
	state_raw = linked_pr.get("state")
	state = state_raw.strip().lower() if isinstance(state_raw, str) else ""
	if state == "open":
		return {
			"action": "retrigger_review",
			"source": "linked_pr_state",
			"timestamp": str(linked_pr.get("headPushedAt") or ""),
			"comment_id": 0,
		}
	return None


def _comment_is_newer_than_marker(comment: dict[str, Any], marker: dict[str, Any]) -> bool:
	comment_created_raw = comment.get("created_at")
	if not isinstance(comment_created_raw, str) or not comment_created_raw.strip():
		comment_created_raw = comment.get("createdAt")
	comment_created = comment_created_raw.strip() if isinstance(comment_created_raw, str) else ""
	comment_id = _stable_int(comment.get("id"), 0)
	marker_ts = str(marker.get("timestamp", "") or marker.get("created_at", "") or "")
	marker_id = _stable_int(marker.get("comment_id"), 0)
	return (comment_created, comment_id) > (marker_ts, marker_id)


def evaluate_phase_failure_resume(
	*,
	candidate_action: str,
	current_phase: str,
	labels: list[str],
	comments: list[dict[str, Any]],
	linked_pr: dict[str, Any] | None,
	processed_workflow_run_ids: list[str] | set[str] | None = None,
	default_branch: str | None = None,
	declared_branch: str | None = None,
	is_managed: bool = False,
) -> dict[str, Any]:
	"""Evaluate whether a phase-failure marker can safely resume a retrigger action."""
	markers = parse_phase_failure_markers(comments)
	if not markers:
		return {
			"marker_found": False,
			"ok": True,
			"reason": "no_phase_failure_marker",
			"selected_marker": None,
			"selected_evidence_source": "none",
			"selected_action": "",
			"discarded_markers": [],
		}

	evidence = _phase_failure_markers_to_evidence(markers)
	pr_evidence = _linked_pr_evidence(
		linked_pr, default_branch=default_branch, declared_branch=declared_branch, is_managed=is_managed,
	)
	if pr_evidence is not None:
		evidence.append(pr_evidence)

	selection = choose_most_advanced_conclusive_evidence(evidence)
	selected = selection.get("selected")
	discarded_raw = selection.get("discarded", [])
	discarded_markers: list[dict[str, Any]] = []
	for item in discarded_raw:
		if isinstance(item, dict) and item.get("source") == "phase_failure_marker":
			marker = item.get("marker")
			if isinstance(marker, dict):
				discarded_markers.append(marker)
	selected_source = "none"
	selected_action = ""
	if isinstance(selected, dict):
		selected_source = str(selected.get("source", "") or "none")
		action_raw = selected.get("action", "")
		if isinstance(action_raw, str):
			selected_action = action_raw

	if not isinstance(selected, dict) or selected_source != "phase_failure_marker":
		return {
			"marker_found": True,
			"ok": False,
			"reason": "newer_conclusive_non_marker_evidence",
			"selected_marker": None,
			"selected_evidence_source": selected_source,
			"selected_action": selected_action,
			"discarded_markers": discarded_markers,
		}

	selected_marker = selected.get("marker")
	if not isinstance(selected_marker, dict):
		return {
			"marker_found": True,
			"ok": False,
			"reason": "selected_marker_unavailable",
			"selected_marker": None,
			"selected_evidence_source": selected_source,
			"selected_action": selected_action,
			"discarded_markers": discarded_markers,
		}

	selected_run_id_raw = selected_marker.get("workflow_run_id", "")
	selected_run_id = selected_run_id_raw.strip() if isinstance(selected_run_id_raw, str) else ""
	if selected_run_id:
		processed = {item for item in (processed_workflow_run_ids or []) if isinstance(item, str)}
		if selected_run_id in processed:
			return {
				"marker_found": True,
				"ok": False,
				"reason": "workflow_run_id_already_processed",
				"selected_marker": selected_marker,
				"selected_evidence_source": selected_source,
				"selected_action": selected_action,
				"discarded_markers": discarded_markers,
			}

	marker_action_raw = selected_marker.get("recommended_resume_action", "")
	marker_action = marker_action_raw.strip() if isinstance(marker_action_raw, str) else ""
	if marker_action and marker_action != candidate_action:
		return {
			"marker_found": True,
			"ok": False,
			"reason": "recommended_action_mismatch",
			"selected_marker": selected_marker,
			"selected_evidence_source": selected_source,
			"selected_action": marker_action,
			"discarded_markers": discarded_markers,
		}

	marker_phase_raw = selected_marker.get("phase", "")
	marker_phase = marker_phase_raw.strip() if isinstance(marker_phase_raw, str) else ""
	expected_phase_label = PHASE_FAILURE_PHASE_TO_PHASE_LABEL.get(marker_phase)
	expected_failure_label = PHASE_FAILURE_PHASE_TO_FAILURE_LABEL.get(marker_phase)
	if expected_phase_label:
		label_set = {label for label in labels if isinstance(label, str)}
		if expected_phase_label not in label_set and (not expected_failure_label or expected_failure_label not in label_set):
			return {
				"marker_found": True,
				"ok": False,
				"reason": "label_phase_mismatch",
				"selected_marker": selected_marker,
				"selected_evidence_source": selected_source,
				"selected_action": marker_action,
				"discarded_markers": discarded_markers,
			}

	if candidate_action == "auto_respond_clarify":
		for comment in comments:
			if not isinstance(comment, dict) or not _comment_is_newer_than_marker(comment, selected_marker):
				continue
			body = comment.get("body", "")
			if isinstance(body, str) and re.search(r"^\s*/answer(\s|$)", body, flags=re.MULTILINE):
				return {
					"marker_found": True,
					"ok": False,
					"reason": "clarify_answers_present",
					"selected_marker": selected_marker,
					"selected_evidence_source": selected_source,
					"selected_action": marker_action,
					"discarded_markers": discarded_markers,
				}

	if candidate_action == "retrigger_plan":
		for comment in comments:
			if not isinstance(comment, dict) or not _comment_is_newer_than_marker(comment, selected_marker):
				continue
			body = comment.get("body", "")
			if not isinstance(body, str):
				continue
			if re.search(r"^\s*/approved(\s|$)", body, flags=re.MULTILINE) or "Implementation Plan" in body:
				return {
					"marker_found": True,
					"ok": False,
					"reason": "plan_already_approved",
					"selected_marker": selected_marker,
					"selected_evidence_source": selected_source,
					"selected_action": marker_action,
					"discarded_markers": discarded_markers,
				}

	if candidate_action == "retrigger_implement":
		if isinstance(linked_pr, dict) and _stable_int(linked_pr.get("number"), 0) > 0:
			return {
				"marker_found": True,
				"ok": False,
				"reason": "linked_pr_already_exists",
				"selected_marker": selected_marker,
				"selected_evidence_source": selected_source,
				"selected_action": marker_action,
				"discarded_markers": discarded_markers,
			}

	if candidate_action == "retrigger_review":
		state_raw = (linked_pr or {}).get("state") if isinstance(linked_pr, dict) else None
		state = state_raw.strip().lower() if isinstance(state_raw, str) else ""
		if state != "open":
			return {
				"marker_found": True,
				"ok": False,
				"reason": "linked_pr_not_open",
				"selected_marker": selected_marker,
				"selected_evidence_source": selected_source,
				"selected_action": marker_action,
				"discarded_markers": discarded_markers,
			}

	if candidate_action == "retrigger_validate":
		for comment in comments:
			if not isinstance(comment, dict) or not _comment_is_newer_than_marker(comment, selected_marker):
				continue
			body = comment.get("body", "")
			if not isinstance(body, str):
				continue
			if "## 🧪 Runtime validation dispatched" in body or "## ✅ Runtime validation complete" in body:
				return {
					"marker_found": True,
					"ok": False,
					"reason": "validation_already_dispatched",
					"selected_marker": selected_marker,
					"selected_evidence_source": selected_source,
					"selected_action": marker_action,
					"discarded_markers": discarded_markers,
				}

	return {
		"marker_found": True,
		"ok": True,
		"reason": "actionable_phase_failure_marker",
		"selected_marker": selected_marker,
		"selected_evidence_source": selected_source,
		"selected_action": marker_action,
		"discarded_markers": discarded_markers,
	}


def resolve_label_repair_evidence(
	*,
	labels: list[str],
	comments: list[dict[str, Any]],
	linked_pr: dict[str, Any] | None,
	default_branch: str | None = None,
	declared_branch: str | None = None,
	is_managed: bool = False,
) -> dict[str, Any]:
	"""Resolve authoritative label evidence and stale-marker audit details."""
	markers = parse_phase_failure_markers(comments)
	evidence = _phase_failure_markers_to_evidence(markers)
	pr_evidence = _linked_pr_evidence(
		linked_pr, default_branch=default_branch, declared_branch=declared_branch, is_managed=is_managed,
	)
	if pr_evidence is not None:
		evidence.append(pr_evidence)
	current_phase = determine_phase(labels)
	if current_phase != "no_labels":
		phase_ladder = STALL_RECOVERY_ACTIONS.get(current_phase, [])
		if current_phase in TERMINAL_PHASES:
			phase_action = "escalate_human"
		elif phase_ladder:
			phase_action = phase_ladder[0]
		else:
			phase_action = "retrigger_pipeline"
		evidence.append(
			{
				"action": phase_action,
				"source": "current_labels",
				"phase": current_phase,
				"timestamp": "",
				"comment_id": 0,
			}
		)

	selection = choose_most_advanced_conclusive_evidence(evidence)
	selected = selection.get("selected")
	discarded_raw = selection.get("discarded", [])
	discarded_markers: list[dict[str, Any]] = []
	for item in discarded_raw:
		if isinstance(item, dict) and item.get("source") == "phase_failure_marker":
			marker = item.get("marker")
			if isinstance(marker, dict):
				discarded_markers.append(marker)

	authoritative_phase = current_phase if current_phase != "no_labels" else ""
	selected_source = "none"
	selected_action = ""
	if isinstance(selected, dict):
		selected_source = str(selected.get("source", "") or "none")
		action_raw = selected.get("action", "")
		if isinstance(action_raw, str):
			selected_action = action_raw
		if selected_source == "linked_pr_state":
			if bool((linked_pr or {}).get("merged")):
				authoritative_phase = "ai:merged"
			else:
				authoritative_phase = "ai:done" if current_phase in {"ai:done", "ai:ready-to-merge"} else "ai:implementing"
		elif selected_source == "phase_failure_marker":
			marker = selected.get("marker")
			if isinstance(marker, dict):
				marker_phase = marker.get("phase", "")
				if isinstance(marker_phase, str):
					authoritative_phase = PHASE_FAILURE_PHASE_TO_PHASE_LABEL.get(marker_phase, authoritative_phase)
		elif selected_source == "current_labels":
			phase_raw = selected.get("phase", "")
			if isinstance(phase_raw, str) and phase_raw:
				authoritative_phase = phase_raw
		if selected_source == "phase_failure_marker" and current_phase in TERMINAL_PHASES:
			authoritative_phase = current_phase

	return {
		"authoritative_phase": authoritative_phase,
		"selected_evidence_source": selected_source,
		"selected_action": selected_action,
		"discarded_markers": discarded_markers,
	}


def choose_most_advanced_conclusive_evidence(
	evidence_items: list[dict[str, Any]],
) -> dict[str, Any]:
	"""Select the most advanced conclusive evidence item and list stale ones.

	Evidence items should include at least an ``action`` key and may optionally
	include ``timestamp`` and ``comment_id`` for deterministic tie-breaking.
	Items with unknown actions or ``conclusive == False`` are treated as stale.
	"""
	candidates: list[dict[str, Any]] = []
	discarded: list[dict[str, Any]] = []

	for raw_item in evidence_items:
		if not isinstance(raw_item, dict):
			continue
		item = dict(raw_item)
		action = item.get("action")
		conclusive = bool(item.get("conclusive", True))
		if not isinstance(action, str) or action not in STALL_RECOVERY_ACTION_PRIORITY or not conclusive:
			discarded.append(item)
			continue
		candidates.append(item)

	def _sort_key(item: dict[str, Any]) -> tuple[int, str, int]:
		action = str(item.get("action", ""))
		rank = STALL_RECOVERY_ACTION_PRIORITY.get(action, -1)
		ts = str(item.get("timestamp", "") or "")
		raw_comment_id = item.get("comment_id", 0)
		try:
			comment_id = int(raw_comment_id)
		except (TypeError, ValueError):
			comment_id = 0
		return rank, ts, comment_id

	selected: dict[str, Any] | None = None
	if candidates:
		selected = max(candidates, key=_sort_key)
		selected_id = id(selected)
		for item in candidates:
			if id(item) != selected_id:
				discarded.append(item)

	discarded_sorted = sorted(
		discarded,
		key=lambda item: (
			str(item.get("timestamp", "") or ""),
			_stable_int(item.get("comment_id"), 0),
		),
		reverse=True,
	)

	return {
		"selected": selected,
		"discarded": discarded_sorted,
	}


def _nearest_non_human_stall_action(actions: list[str], start_idx: int) -> str | None:
	"""Return the nearest prior non-human action, if any."""
	if not actions:
		return None
	start = min(start_idx, len(actions) - 1)
	for idx in range(start, -1, -1):
		action = actions[idx]
		if isinstance(action, str) and action and action != "escalate_human":
			return action
	return None


def _phase_specific_max_recoveries(
	phase: str,
	max_recoveries: int,
	max_recoveries_by_phase: dict[str, int] | None,
) -> int:
	"""Return the effective recovery cap for ``phase``.

	Per-phase caps allow operators to keep the global cap (default 5) tight
	for cheap recovery actions (auto_respond_clarify, retrigger_plan) while
	exempting expensive phases — e.g. ``ai:done``, where each "recovery" is
	a fresh review-autofix run that itself takes ≥10 min, so a uniform 5×
	cap can hard-close a PR after ~25 minutes of cron ticks even when the
	autofix loop is making real progress.
	"""
	if not isinstance(max_recoveries_by_phase, dict):
		return max_recoveries
	override = max_recoveries_by_phase.get(phase)
	if not isinstance(override, int) or override < 1:
		return max_recoveries
	return override


def resolve_stall_recovery_action(
	phase: str,
	recovery_count: int,
	max_recoveries: int = 5,
	enable_stall_human_terminalization: bool = False,
	actions_by_phase: dict[str, list[str]] | None = None,
	fallback_action: str = "retrigger_pipeline",
	max_recoveries_by_phase: dict[str, int] | None = None,
	phase_attempts_count: int = 0,
) -> str:
	"""Resolve the declarative stall recovery action for a phase/recovery count.

	``phase_attempts_count`` is a sibling counter to ``recovery_count`` that
	survives phase oscillation (see :func:`update_issue_timestamps`, which
	zeroes ``stall_recovery_count`` on phase change but leaves
	``phase_attempts`` untouched).  When an autofix run flaps a label
	transiently — e.g. ai:review-blocked -> ai:done -> ai:review-blocked —
	the per-recovery counter restarts at 0 each time, so the ladder would
	otherwise run forever.  Capping on either counter bounds the lifetime
	work done for one phase.
	"""
	effective_max = _phase_specific_max_recoveries(
		phase, max_recoveries, max_recoveries_by_phase
	)
	if recovery_count >= effective_max:
		return "skip"
	if phase_attempts_count >= effective_max:
		return "skip"

	recovery_idx = max(recovery_count, 0)
	ladders = actions_by_phase if actions_by_phase is not None else STALL_RECOVERY_ACTIONS
	actions = ladders.get(phase, [fallback_action])
	if not isinstance(actions, list) or not actions:
		return fallback_action

	action_idx = min(recovery_idx, len(actions) - 1)
	action = actions[action_idx]
	if not isinstance(action, str) or not action:
		return fallback_action

	if action == "escalate_human" and not enable_stall_human_terminalization:
		prior_non_human = _nearest_non_human_stall_action(actions, action_idx - 1)
		if prior_non_human:
			return prior_non_human
		return fallback_action
	return action


def resolve_effective_stall_recovery_action(
	phase: str,
	recovery_count: int,
	candidate_action: str | None,
	max_recoveries: int = 5,
	enable_stall_human_terminalization: bool = False,
	max_recoveries_by_phase: dict[str, int] | None = None,
	phase_attempts_count: int = 0,
) -> str:
	"""Normalize a candidate action (e.g. stall judge output) into a safe action."""
	fallback_action = resolve_stall_recovery_action(
		phase,
		recovery_count,
		max_recoveries=max_recoveries,
		enable_stall_human_terminalization=enable_stall_human_terminalization,
		max_recoveries_by_phase=max_recoveries_by_phase,
		phase_attempts_count=phase_attempts_count,
	)

	if not isinstance(candidate_action, str) or not candidate_action:
		return fallback_action
	if candidate_action not in VALID_STALL_RECOVERY_ACTIONS:
		return fallback_action
	if candidate_action == "escalate_human" and not enable_stall_human_terminalization:
		return fallback_action
	return candidate_action


def determine_phase(labels: list[str]) -> str:
	"""Determine the current pipeline phase from issue labels.

	Returns the highest-priority matching label or ``"no_labels"`` when no
	AI pipeline label is present.
	"""
	for phase in PHASE_LABELS_PRIORITY:
		if phase in labels:
			return phase
	return "no_labels"


def reconcile_wave_issue_status(
	issue: dict[str, Any],
	labels: list[str],
	issue_state: str | None = None,
	pr_state: str | None = None,
	pr_merged: bool | None = None,
) -> tuple[str, str]:
	"""Reconcile a wave issue status from labels + GitHub truth signals.

	Precedence:
	1) Stored terminal state never regresses.
	2) Linked PR merged signal.
	3) Explicit terminal labels.
	4) Issue closed/open state.
	5) Non-terminal phase labels.
	6) Default in_progress.

	Returns:
		(status, source) where:
		- status is the reconciled wave issue status string
		- source identifies which signal decided the status
	"""
	stored_status = str(issue.get("status", "")).strip()
	if stored_status in TERMINAL_WAVE_STATUSES:
		return stored_status, "stored_terminal"

	raw_gh_num = issue.get("github_issue")
	if raw_gh_num is None:
		return "not_created", "no_github_issue"

	if pr_merged is True:
		return "merged", "linked_pr_merged"
	if "ai:merged" in labels:
		return "merged", "label_ai_merged"
	if issue_state == "closed":
		return "closed", "issue_closed"
	if "ai:closed" in labels:
		return "closed", "label_ai_closed"
	if "ai:implementation-failed" in labels:
		return "implementation-failed", "label_ai_implementation_failed"
	if "ai:review-blocked" in labels:
		return "review-blocked", "label_ai_review_blocked"
	if "ai:ready-to-merge" in labels:
		return "ready-to-merge", "label_ai_ready_to_merge"
	if "ai:done" in labels:
		return "done", "label_ai_done"
	if determine_phase(labels) in TERMINAL_PHASES:
		return "closed", "label_terminal_phase"
	return "in_progress", "default_in_progress"


def is_terminal_wave_issue_status(status: str | None) -> bool:
	"""Return whether a wave issue status is terminal for dependency gating."""
	return str(status or "").strip() in BLOCKER_TERMINAL_WAVE_STATUSES


def is_terminal_wave_issue(
	issue: dict[str, Any],
	labels: list[str],
	issue_state: str | None = None,
	pr_state: str | None = None,
	pr_merged: bool | None = None,
) -> tuple[bool, str, str]:
	"""Return blocker-terminality using the shared reconciliation model.

	The returned tuple is ``(terminal, status, source)`` where ``status`` and
	``source`` come from :func:`reconcile_wave_issue_status`.
	"""
	status, source = reconcile_wave_issue_status(
		issue,
		labels,
		issue_state=issue_state,
		pr_state=pr_state,
		pr_merged=pr_merged,
	)
	terminal = is_terminal_wave_issue_status(status)
	if status == "not_created" and source == "no_github_issue":
		terminal = False
	return terminal, status, source


def _task_state_files_enabled() -> bool:
	return os.environ.get("ORCH_TASK_FILES_ENABLED", "").strip().lower() == "true"


def _log_task_state_write_fail(issue_id: Any, reason: str) -> None:
	issue_token = str(issue_id or "unknown")
	reason_token = " ".join(str(reason).split()) or "unknown"
	print(f"TASK_STATE_WRITE_FAIL {issue_token} {reason_token}", file=sys.stderr)


def _unblock_dependents_accepts_completed_issue_payload(unblock_dependents: Any) -> bool:
	try:
		parameters = inspect.signature(unblock_dependents).parameters
	except (TypeError, ValueError):
		return False
	# Only pass the Phase C payload when the callable explicitly advertises it.
	# Opaque or wrapper callables stay on the legacy path rather than relying on
	# exception-text matching or assuming that **kwargs are forwarded safely.
	return "completed_issue_payload" in parameters


def _maybe_unblock_task_state_dependents(wave_id: Any, issue: dict[str, Any]) -> None:
	if not _task_state_files_enabled():
		return
	resolved_status = issue.get("_task_state_resolved_status")
	if str(resolved_status or "").strip() not in TRACKING_BODY_CHECKED_STATUSES:
		return

	completed_issue_id = issue.get("id")
	if completed_issue_id in (None, ""):
		return

	try:
		import task_state as task_state_module
	except Exception as exc:
		_log_task_state_write_fail(completed_issue_id, f"import_failed:{exc}")
		return

	try:
		unblock_dependents = task_state_module.unblock_dependents
		if _unblock_dependents_accepts_completed_issue_payload(unblock_dependents):
			unblock_dependents(
				wave_id,
				completed_issue_id,
				completed_issue_payload=issue,
			)
		else:
			unblock_dependents(wave_id, completed_issue_id)
	except Exception as exc:
		_log_task_state_write_fail(completed_issue_id, f"unblock_failed:{exc}")


# Phases whose stall clock is re-anchored to
# `max(status_since_ts, headPushedAt_epoch)` when a linked-PR push
# timestamp is available.  Currently only `ai:done` per Q2=A on the
# review-consumer-repo-issue-7IQNj investigation: during a multi-cycle
# review_autofix loop the phase stays `ai:done` while commits/reviewer
# runs land every 35-45 min, so `status_since_ts`-only elapsed grows
# monotonically past the 120-min threshold and the detector fires every
# cycle.  Other phases keep the legacy `status_since_ts`-only anchor.
_PHASES_WITH_PUSH_REANCHOR: frozenset[str] = frozenset({"ai:done"})


def _parse_iso8601_to_epoch(iso_str: Any) -> int | None:
	"""Parse an ISO 8601 timestamp into Unix epoch seconds.

	Returns None on empty input, wrong type, or any parse error.
	Tolerates the trailing 'Z' UTC suffix and microseconds (both are
	emitted by GitHub's GraphQL `pushedDate` / `committedDate` fields).
	Naive datetimes are interpreted as UTC, matching GitHub's contract.
	"""
	if not isinstance(iso_str, str) or not iso_str:
		return None
	try:
		s = iso_str
		if s.endswith("Z"):
			s = s[:-1] + "+00:00"
		dt = datetime.fromisoformat(s)
		if dt.tzinfo is None:
			dt = dt.replace(tzinfo=timezone.utc)
		return int(dt.timestamp())
	except (ValueError, TypeError, OverflowError, OSError):
		return None


# Wedged queued workflow runs (issue #9473). Python twin of
# zombie_queued_cutoff_epoch / zombie_queued_jq_def in scripts/gh_helpers.sh:
# a run is wedged when its status is "queued" and its created_at is at least
# ZOMBIE_RUN_MAX_QUEUED_HOURS (default 24; 0 or invalid disables) old.
# GitHub refuses to cancel or delete such zero-job runs, so guards ignore them
# instead. A missing or unparseable created_at keeps the run active.
_ZOMBIE_RUN_MAX_QUEUED_HOURS_RE = re.compile(r"^[0-9]{1,5}$")
_ZOMBIE_RUN_IGNORED_SEEN: set[tuple[str, str]] = set()


def zombie_run_max_queued_hours(env: Any = None) -> int:
	"""Return ZOMBIE_RUN_MAX_QUEUED_HOURS (default 24); 0 means disabled.

	A value that is not a whole number of hours warns on stderr and
	returns 0 (filter disabled), matching the Bash helper.
	"""
	source = os.environ if env is None else env
	raw = source.get("ZOMBIE_RUN_MAX_QUEUED_HOURS", "")
	raw = "" if raw is None else str(raw)
	if raw == "":
		return 24
	if not _ZOMBIE_RUN_MAX_QUEUED_HOURS_RE.match(raw):
		print(
			"::warning::ZOMBIE_RUN_MAX_QUEUED_HOURS is not a whole number of hours; wedged-queued filter disabled",
			file=sys.stderr,
		)
		return 0
	return int(raw, 10)


def _zombie_run_created_epoch(run: Any) -> int | None:
	if not isinstance(run, dict):
		return None
	created = run.get("created_at")
	if created is None:
		created = run.get("createdAt")
	# Same parse rule as the jq twin (fromdateiso8601): only Z-suffixed UTC
	# values parse; offset or naive timestamps keep the run active.
	if not isinstance(created, str) or not created.endswith("Z"):
		return None
	return _parse_iso8601_to_epoch(created)


def is_wedged_queued_run(run: Any, now_epoch: int, max_hours: int) -> bool:
	"""True when ``run`` is a queued run older than ``max_hours`` hours."""
	if not isinstance(run, dict):
		return False
	if not isinstance(max_hours, int) or isinstance(max_hours, bool) or max_hours <= 0:
		return False
	if not isinstance(now_epoch, int) or isinstance(now_epoch, bool) or now_epoch <= 0:
		return False
	status = run.get("status")
	if not isinstance(status, str) or status.lower() != "queued":
		return False
	created = _zombie_run_created_epoch(run)
	if created is None:
		return False
	return created <= now_epoch - max_hours * 3600


def _zombie_log_token(value: Any, allowed: str) -> str:
	text = "-" if value is None or value == "" else str(value)
	return re.sub(f"[^{allowed}]", "_", text)


def log_zombie_run_ignored(run: Any, guard: str, now_epoch: int, *, stream: Any = None) -> None:
	"""Emit one ZOMBIE_RUN_IGNORED line per (guard, run id) per process."""
	if not isinstance(run, dict):
		return
	run_id = run.get("id")
	if run_id is None:
		run_id = run.get("databaseId")
	run_token = _zombie_log_token(run_id, "A-Za-z0-9_.-")
	guard_token = _zombie_log_token(guard, "A-Za-z0-9_.-")
	key = (guard_token, run_token)
	if key in _ZOMBIE_RUN_IGNORED_SEEN:
		return
	_ZOMBIE_RUN_IGNORED_SEEN.add(key)
	workflow = run.get("path") or run.get("workflowName") or run.get("name")
	workflow_token = _zombie_log_token(workflow, "A-Za-z0-9_./@-")
	created = _zombie_run_created_epoch(run)
	age = "-" if created is None or now_epoch <= 0 else str(max(0, (now_epoch - created) // 3600))
	print(
		f"ZOMBIE_RUN_IGNORED run={run_token} workflow={workflow_token} age_h={age} guard={guard_token}",
		file=stream if stream is not None else sys.stderr,
	)


def detect_stalls(
	state: dict[str, Any],
	issue_labels: dict[str, list[str]],
	threshold_minutes: int,
	now_ts: int,
	max_recoveries: int = 5,
	phase_thresholds: dict[str, int] | None = None,
	stall_judge_trigger_count: int = 2,
	enable_stall_judge: bool = True,
	enable_stall_human_terminalization: bool = False,
	max_recoveries_by_phase: dict[str, int] | None = None,
	head_pushed_at: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
	"""Detect stalled issues in the current wave.

	An issue is stalled when its phase has not changed for longer than
	the phase-specific threshold (or the fallback *threshold_minutes*)
	and the phase is non-terminal and not already handled by a dedicated
	poller handler (review-blocked, impl-failed).

	*phase_thresholds* maps phase labels to per-phase thresholds in
	minutes.  Phases not present in the dict fall back to
	*threshold_minutes*.

	When *enable_stall_judge* is true and *stall_judge_trigger_count* is
	reached (but still below *max_recoveries*), recovery action is
	overridden to RUN_STALL_JUDGE_ACTION for non-dedicated phases.

	*head_pushed_at* maps stringified GitHub issue numbers to the linked
	PR's most recent head push timestamp (ISO 8601).  For phases listed
	in `_PHASES_WITH_PUSH_REANCHOR` the stall clock is re-anchored to
	`max(status_since_ts, head_pushed_at_epoch)` so an in-flight
	review/autofix loop (which leaves the phase label unchanged across
	cycles) is not repeatedly flagged as stalled.  Missing, null, or
	unparseable timestamps fall back to the legacy `status_since_ts`
	anchor (fail-open).  Future-dated timestamps are clamped at
	*now_ts*, so a skewed future timestamp is treated as fresh until
	wall-clock time reaches that timestamp, after which stall detection
	resumes.

	Returns a list of dicts, each containing:
		id, github_issue, phase, recovery_action,
		stall_duration_minutes, stall_recovery_count
	"""
	current_wave_idx = state.get("current_wave", 1) - 1
	waves = state.get("waves", [])
	if current_wave_idx < 0 or current_wave_idx >= len(waves):
		return []

	effective_thresholds = dict(DEFAULT_PHASE_STALL_THRESHOLDS)
	if phase_thresholds:
		effective_thresholds.update(phase_thresholds)

	wave = waves[current_wave_idx]
	stalled: list[dict[str, Any]] = []

	for issue in wave["issues"]:
		gh_num = issue.get("github_issue")
		if not gh_num:
			continue

		cur_status = issue.get("status", "pending")
		if cur_status in ("merged", "closed", "skipped", "not_created"):
			continue

		labels = issue_labels.get(str(gh_num), [])
		if "ai:needs-human" in labels:
			continue
		if stall_recovery_latch_label(labels) is not None:
			# Human-gated latch (any STALL_RECOVERY_LATCH_LABELS entry):
			# the latch holds until a human removes it, so any recovery
			# action here is a guaranteed no-op (or failing) loop.
			# detect_stall_latched_issues() reports these for logging.
			continue
		phase = determine_phase(labels)
		if phase == "ai:awaiting-approval" and OWNER_APPROVAL_REQUIRED_LABEL in labels:
			# Issue #11770: every recovery action here posts an automated
			# /approved (or runs a stall judge that would), so a plan waiting
			# for the owner's own approval is never reported as stalled.
			continue

		if phase in TERMINAL_PHASES:
			continue
		if phase in DEDICATED_HANDLER_PHASES:
			continue

		status_since = issue.get("status_since_ts", 0)
		if status_since <= 0:
			# First observation — will be initialised this cycle
			continue

		phase_threshold = effective_thresholds.get(phase, threshold_minutes)
		threshold_secs = phase_threshold * 60

		effective_anchor = status_since
		if head_pushed_at and phase in _PHASES_WITH_PUSH_REANCHOR:
			raw_pushed = head_pushed_at.get(str(gh_num))
			pushed_epoch = _parse_iso8601_to_epoch(raw_pushed)
			if pushed_epoch is not None:
				pushed_epoch = min(pushed_epoch, now_ts)
				effective_anchor = max(status_since, pushed_epoch)

		elapsed = now_ts - effective_anchor
		if elapsed < threshold_secs:
			continue

		raw_recovery_count = issue.get("stall_recovery_count", 0)
		try:
			recovery_count = int(raw_recovery_count or 0)
		except (TypeError, ValueError):
			recovery_count = 0
		recovery_count = max(0, recovery_count)

		raw_phase_attempts = issue.get("phase_attempts", {})
		if isinstance(raw_phase_attempts, dict):
			try:
				phase_attempts_count = int(raw_phase_attempts.get(phase, 0) or 0)
			except (TypeError, ValueError):
				phase_attempts_count = 0
		else:
			phase_attempts_count = 0
		phase_attempts_count = max(0, phase_attempts_count)
		effective_max = _phase_specific_max_recoveries(
			phase, max_recoveries, max_recoveries_by_phase
		)

		# Determine recovery action
		if recovery_count >= effective_max:
			action = "skip"
		elif phase_attempts_count >= effective_max:
			action = "skip"
		elif enable_stall_judge and stall_judge_trigger_count >= 1 and recovery_count >= stall_judge_trigger_count:
			action = RUN_STALL_JUDGE_ACTION
		else:
			action = resolve_stall_recovery_action(
				phase,
				recovery_count,
				max_recoveries=max_recoveries,
				enable_stall_human_terminalization=enable_stall_human_terminalization,
				max_recoveries_by_phase=max_recoveries_by_phase,
				phase_attempts_count=phase_attempts_count,
			)

		stalled.append({
			"id": issue["id"],
			"github_issue": gh_num,
			"phase": phase,
			"recovery_action": action,
			"stall_duration_minutes": int(elapsed / 60),
			"stall_recovery_count": recovery_count,
			"phase_attempts_count": phase_attempts_count,
		})

	return stalled


def detect_stall_latched_issues(
	state: dict[str, Any],
	issue_labels: dict[str, list[str]],
) -> list[dict[str, Any]]:
	"""List current-wave issues that detect_stalls() skips for a latch label.

	Companion to :func:`detect_stalls` so the poller can emit one
	``STALL_SKIP ... reason=human_gated_latch`` line per skipped issue
	without changing detect_stalls' return shape.  Only non-terminal wave
	issues carrying a STALL_RECOVERY_LATCH_LABELS entry are returned; no
	threshold or recovery-count logic applies because the skip is
	unconditional while the latch is present.

	Returns a list of dicts: id, github_issue, phase, latch_label.
	"""
	current_wave_idx = state.get("current_wave", 1) - 1
	waves = state.get("waves", [])
	if current_wave_idx < 0 or current_wave_idx >= len(waves):
		return []

	latched: list[dict[str, Any]] = []
	for issue in waves[current_wave_idx].get("issues", []):
		gh_num = issue.get("github_issue")
		if not gh_num:
			continue
		if issue.get("status", "pending") in TERMINAL_WAVE_STATUSES:
			continue
		labels = issue_labels.get(str(gh_num), [])
		latch_label = stall_recovery_latch_label(labels)
		if latch_label is None:
			continue
		latched.append({
			"id": issue.get("id"),
			"github_issue": gh_num,
			"phase": determine_phase(labels),
			"latch_label": latch_label,
		})
	return latched


def update_issue_timestamps(
	state: dict[str, Any],
	issue_labels: dict[str, list[str]],
	now_ts: int,
) -> dict[str, Any]:
	"""Update status-tracking timestamps for every issue in the current wave.

	When an issue's detected phase differs from its ``last_seen_phase`` the
	``status_since_ts`` is reset to *now_ts* and the per-issue
	``stall_recovery_count`` is zeroed (phase advanced, so the issue is no
	longer stalled).

	Mutates *state* in-place and returns it for convenience.
	"""
	current_wave_idx = state.get("current_wave", 1) - 1
	waves = state.get("waves", [])
	if current_wave_idx >= len(waves):
		return state

	wave = waves[current_wave_idx]
	for issue in wave["issues"]:
		gh_num = issue.get("github_issue")
		if not gh_num:
			continue

		labels = issue_labels.get(str(gh_num), [])
		phase = determine_phase(labels)

		last_phase = issue.get("last_seen_phase", "")
		if phase != last_phase:
			issue["last_seen_phase"] = phase
			issue["status_since_ts"] = now_ts
			if last_phase:
				# Phase genuinely advanced — reset stall counter
				issue["stall_recovery_count"] = 0
		elif "status_since_ts" not in issue:
			# First observation — seed the timestamp
			issue["status_since_ts"] = now_ts

	return state


def increment_stall_recovery(
	state: dict[str, Any],
	issue_id: str,
	phase: str | None = None,
) -> dict[str, Any]:
	"""Increment the stall recovery counter for *issue_id* in the current wave.

	Also resets ``status_since_ts`` to now so the threshold restarts.
	When *phase* is supplied, additionally bumps a phase-scoped lifetime
	counter at ``issue["phase_attempts"][phase]``.  Unlike
	``stall_recovery_count``, which :func:`update_issue_timestamps` zeroes
	on phase change, ``phase_attempts`` is never reset by phase oscillation,
	so it caps re-issue loops where an autofix run transiently flips a
	label (e.g. ai:review-blocked -> ai:done -> ai:review-blocked).
	Mutates *state* in-place.
	"""
	current_wave_idx = state.get("current_wave", 1) - 1
	waves = state.get("waves", [])
	if current_wave_idx >= len(waves):
		return state

	now_ts = int(time.time())
	for issue in waves[current_wave_idx]["issues"]:
		if issue.get("id") == issue_id:
			raw_recovery_count = issue.get("stall_recovery_count", 0)
			try:
				recovery_count = int(raw_recovery_count or 0)
			except (TypeError, ValueError):
				print(f"::warning::Malformed stall_recovery_count for issue {issue.get('id')}; resetting to 0", file=sys.stderr)
				recovery_count = 0
			issue["stall_recovery_count"] = max(0, recovery_count) + 1
			issue["status_since_ts"] = now_ts
			if phase:
				raw_phase_attempts = issue.get("phase_attempts")
				if not isinstance(raw_phase_attempts, dict):
					raw_phase_attempts = {}
					issue["phase_attempts"] = raw_phase_attempts
				try:
					prev_phase_count = int(raw_phase_attempts.get(phase, 0) or 0)
				except (TypeError, ValueError):
					print(f"::warning::Malformed phase_attempts[{phase}] for issue {issue.get('id')}; resetting to 0", file=sys.stderr)
					prev_phase_count = 0
				raw_phase_attempts[phase] = max(0, prev_phase_count) + 1
			break

	return state


def increment_impl_noop_count(
	state: dict[str, Any],
	issue_id: str,
) -> dict[str, Any]:
	"""Increment the implementation no-op counter for *issue_id*.

	Tracks consecutive cycles where implementation produced no repository
	changes (ai:implementation-failed or stall-recovery retriggers that
	result in no-ops).  Used to cap re-issue loops when the code already
	exists on the default branch.

	Mutates *state* in-place.
	"""
	current_wave_idx = state.get("current_wave", 1) - 1
	waves = state.get("waves", [])
	if current_wave_idx >= len(waves):
		return state

	for issue in waves[current_wave_idx]["issues"]:
		if issue.get("id") == issue_id:
			try:
				current_value = int(issue.get("impl_noop_count", 0))
			except (TypeError, ValueError):
				current_value = 0
			issue["impl_noop_count"] = current_value + 1
			break

	return state


def get_impl_noop_count(
	state: dict[str, Any],
	issue_id: str,
) -> int:
	"""Return the current implementation no-op counter for *issue_id*."""
	current_wave_idx = state.get("current_wave", 1) - 1
	waves = state.get("waves", [])
	if current_wave_idx >= len(waves):
		return 0

	for issue in waves[current_wave_idx]["issues"]:
		if issue.get("id") == issue_id:
			try:
				return int(issue.get("impl_noop_count", 0))
			except (TypeError, ValueError):
				return 0

	return 0


# ---------------------------------------------------------------------------
# State reconstruction (recovery from missing initial state)
# ---------------------------------------------------------------------------

def extract_integration_branch(body: str) -> str:
	"""Extract integration-branch metadata from markdown body text.

	The canonical ``Integration branch:`` line wins; ``Target branch:`` is
	accepted as an alias when no canonical line is present
	(TARGET_BRANCH_LINE_RE).
	"""
	if not body:
		return ""
	match = INTEGRATION_BRANCH_LINE_RE.search(body)
	if match:
		return match.group(1).strip()
	alias_match = TARGET_BRANCH_LINE_RE.search(body)
	if not alias_match:
		return ""
	return (alias_match.group(1) or alias_match.group(2) or "").strip()


# Issue #8955: the failing-PR marker scripts/check_failure_triage.sh writes
# into an ai:check-triage issue body. Must stay identical to
# check_triage_resolution.PR_MARKER_RE (a test compares the two patterns);
# copied rather than imported because issue_pr_status.yml stages only this
# module, and check_triage_resolution imports workflow_failure_heal.
CHECK_TRIAGE_PR_MARKER_RE = re.compile(r"^ {0,3}<!-- check-failure-triage:pr=([1-9][0-9]{0,9}) -->\s*$")
CHECK_TRIAGE_LABEL_NAME = "ai:check-triage"


def _check_triage_lines_outside_fences(body: str) -> list[str]:
	"""Body lines outside code fences.

	Copy of check_triage_resolution._lines_outside_fences (a test compares
	the two), so a marker quoted inside a fence is not counted.
	"""
	fence: str | None = None
	kept: list[str] = []
	for line in body.split("\n"):
		match = re.match(r" {0,3}(`{3,}|~{3,})", line)
		if fence is None:
			if match:
				fence = match.group(1)
				continue
			kept.append(line)
		elif match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence) and not line[match.end():].strip():
			fence = None
	return kept


def check_triage_target_branch(
	issue_body: Any,
	labels: Any,
	author_login: Any,
	pipeline_login: Any,
) -> int | None:
	"""Return the failing PR number an ai:check-triage issue names, or None.

	Issue #8955: a check-triage fix PR merges into the head branch of the PR
	whose check failed, not into the default branch. Callers
	(issue_pr_status.yml and close_merged_issues_sweep) count a merge into
	that PR's head branch as completion with reason ``check_triage_pr_branch``.

	Trust rules (all must hold, otherwise None):
	- ``labels`` contains ``ai:check-triage`` (strings or ``{"name": ...}``
	objects; anything else is ignored);
	- ``author_login`` and ``pipeline_login`` are non-empty and equal,
	case-insensitively (the issue was written by the pipeline login);
	- the body has exactly one ``<!-- check-failure-triage:pr=<N> -->`` line
	outside code fences (CHECK_TRIAGE_PR_MARKER_RE, fence rule shared with
	check_triage_resolution); zero or several markers return None.

	API budget: this function makes no API calls. Callers make at most one
	``GET pulls/<N>`` per issue, only after the existing target-branch rules
	have rejected the merge, and compare the API's ``head.ref`` (never issue
	text) with the merged PR's base, requiring a same-repository head.
	"""
	if not isinstance(labels, list):
		return None
	label_names: set[str] = set()
	for entry in labels:
		if isinstance(entry, str):
			label_names.add(entry)
		elif isinstance(entry, dict) and isinstance(entry.get("name"), str):
			label_names.add(entry["name"])
	if CHECK_TRIAGE_LABEL_NAME not in label_names:
		return None
	if not isinstance(author_login, str) or not isinstance(pipeline_login, str):
		return None
	author = author_login.strip()
	pipeline = pipeline_login.strip()
	if not author or not pipeline or author.lower() != pipeline.lower():
		return None
	if not isinstance(issue_body, str) or not issue_body:
		return None
	markers = [
		match.group(1)
		for match in (CHECK_TRIAGE_PR_MARKER_RE.match(line.rstrip("\r")) for line in _check_triage_lines_outside_fences(issue_body))
		if match
	]
	if len(markers) != 1:
		return None
	return int(markers[0])


def extract_tracking_issue_number(body: str) -> int | None:
	"""Extract the first tracking-issue number from markdown body text."""
	if not body:
		return None
	match = TRACKING_ISSUE_LINE_RE.search(body)
	if not match:
		return None
	return int(match.group(1))


def _gh_api_json(endpoint: str) -> dict[str, Any]:
	env = os.environ.copy()
	token = env.get("GH_TOKEN", "")
	if token and not env.get("GITHUB_TOKEN"):
		env["GITHUB_TOKEN"] = token

	try:
		proc = subprocess.run(
			["gh", "api", endpoint],
			check=False,
			capture_output=True,
			text=True,
			env=env,
		)
	except OSError as exc:
		raise OrchestrateError(f"gh api failed for {endpoint}: {exc}") from exc
	if proc.returncode != 0:
		error_text = (proc.stderr or proc.stdout).strip()
		raise OrchestrateError(f"gh api failed for {endpoint}: {error_text}")

	try:
		payload = json.loads(proc.stdout or "{}")
	except json.JSONDecodeError as exc:
		raise OrchestrateError(f"Invalid JSON from gh api ({endpoint}): {exc}") from exc
	if not isinstance(payload, dict):
		raise OrchestrateError(f"Expected JSON object from gh api ({endpoint})")
	return payload


def _gh_ref_exists(repo: str, ref_name: str) -> bool:
	encoded_ref = quote(ref_name, safe="")
	endpoint = f"repos/{repo}/git/ref/heads/{encoded_ref}"
	env = os.environ.copy()
	token = env.get("GH_TOKEN", "")
	if token and not env.get("GITHUB_TOKEN"):
		env["GITHUB_TOKEN"] = token

	try:
		proc = subprocess.run(
			["gh", "api", endpoint],
			check=False,
			capture_output=True,
			text=True,
			env=env,
		)
	except OSError as exc:
		raise OrchestrateError(f"gh api failed while checking branch ref {ref_name!r}: {exc}") from exc
	if proc.returncode == 0:
		return True

	error_text = (proc.stderr or proc.stdout).strip()
	if "404" in error_text or "Not Found" in error_text:
		return False

	raise OrchestrateError(f"gh api failed while checking branch ref {ref_name!r}: {error_text}")


def resolve_integration_ref(repo: str, issue: int) -> str:
	"""Resolve integration branch from child issue, falling back to tracking issue."""
	repo_name = (repo or "").strip()
	if not repo_name:
		raise OrchestrateError("REPO (or GITHUB_REPOSITORY) is required")

	child_payload = _gh_api_json(f"repos/{repo_name}/issues/{issue}")
	child_body = str(child_payload.get("body", "") or "")
	child_branch = extract_integration_branch(child_body)
	if child_branch:
		if not _gh_ref_exists(repo_name, child_branch):
			raise IntegrationBranchMissingError(
				f"Integration branch {child_branch!r} declared in child issue #{issue} does not exist"
			)
		return child_branch

	tracking_issue = extract_tracking_issue_number(child_body)
	if tracking_issue is None:
		return ""

	tracking_payload = _gh_api_json(f"repos/{repo_name}/issues/{tracking_issue}")
	tracking_body = str(tracking_payload.get("body", "") or "")
	tracking_branch = extract_integration_branch(tracking_body)
	if not tracking_branch:
		return ""
	if not _gh_ref_exists(repo_name, tracking_branch):
		raise IntegrationBranchMissingError(
			f"Integration branch {tracking_branch!r} declared in tracking issue #{tracking_issue} does not exist"
		)
	return tracking_branch

def parse_tracking_body(body: str) -> dict[str, Any]:
	"""Parse a tracking issue markdown body to extract wave structure.

	Returns a dict with keys:
		project_title, waves (list of lists of {id, title, priority, completed}),
		dependency_edges (list of {from, to}), integration_branch.
	"""
	result: dict[str, Any] = {
		"project_title": "",
		"waves": [],
		"dependency_edges": [],
		"integration_branch": "",
	}

	title_match = re.search(r"^## Project:\s*(.+)$", body, re.MULTILINE)
	if title_match:
		result["project_title"] = title_match.group(1).strip()

	result["integration_branch"] = extract_integration_branch(body)

	# Split on wave headers and parse each section
	wave_sections = re.split(r"### Wave \d+", body)
	for section in wave_sections[1:]:  # skip preamble before Wave 1
		issues: list[dict[str, Any]] = []
		for match in re.finditer(
			r"-\s*\[(?P<mark>[ xX])\]\s*\*\*(?P<id>[^*]+)\*\*:\s*(?P<title>.+?)\s*\(priority\s+(?P<priority>\d+)\)",
			section,
		):
			issues.append({
				"id": match.group("id").strip(),
				"title": match.group("title").strip(),
				"priority": int(match.group("priority")),
				# Whether the tracking body marks this sub-issue complete
				# ([x] or [X]).  rebuild_tracking_state consults this to refuse a
				# destructive from-scratch rebuild of a project that already
				# has finished work it cannot map (see ReconstructionUnsafeError).
				"completed": match.group("mark").strip().lower() == "x",
			})
		if issues:
			result["waves"].append(issues)

	# Parse dependency edges from the ### Dependencies section
	dep_parts = body.split("### Dependencies")
	if len(dep_parts) > 1:
		# Only parse until the next --- or ### to avoid false matches
		dep_section = re.split(r"\n---|\n###", dep_parts[1])[0]
		for match in re.finditer(r"`([^`]+)`\s*->\s*`([^`]+)`", dep_section):
			result["dependency_edges"].append({
				"from": match.group(1).strip(),
				"to": match.group(2).strip(),
			})

	return result


def rebuild_tracking_state(
	body: str,
	issue_number_map: dict[str, int],
	tracking_issue: int,
) -> dict[str, Any]:
	"""Rebuild orchestrator state from a tracking issue body and discovered issues.

	Used when the orchestrate.yml workflow created issues but failed before
	posting the initial state comment.  The poller calls this to recover
	automatically instead of leaving the project stuck.

	Args:
		body: Markdown body of the tracking issue.
		issue_number_map: Map of local_id -> GitHub issue number, built by
			searching for child issues that reference the tracking issue.
		tracking_issue: The tracking issue number.

	Returns:
		Reconstructed state dict suitable for JSON serialisation.
	"""
	parsed = parse_tracking_body(body)
	now_ts = int(time.time())

	# Defense-in-depth against the project #3627 failure mode.  If the tracking
	# body marks a sub-issue complete ([x]) but the discovered issue map does
	# not contain it, a from-scratch rebuild would reset current_wave to 1 and
	# re-create that finished issue as a duplicate — spawning a fresh
	# clarify/plan/implement/review run for already-merged work.  We cannot
	# faithfully represent a completed issue we are unable to map, so refuse the
	# rebuild rather than rewind.  The caller skips this tracking issue and
	# retries on the next poll cycle, by which point the state comment (or the
	# child-issue search that feeds issue_number_map) is usually readable again.
	#
	# The genuine recovery case reconstruction exists for — a project whose
	# issues were created but crashed before the first state comment was posted
	# — has no completed sub-issues yet (every checkbox is still [ ]), so it is
	# unaffected by this guard.
	unmapped_completed = sorted(
		issue["id"]
		for wave_issues in parsed["waves"]
		for issue in wave_issues
		if issue.get("completed") and issue["id"] not in issue_number_map
	)
	if unmapped_completed:
		raise ReconstructionUnsafeError(
			f"refusing to reconstruct state for tracking issue #{tracking_issue}: "
			f"the tracking body marks {len(unmapped_completed)} completed "
			f"sub-issue(s) absent from the discovered issue map "
			f"({', '.join(unmapped_completed)}); a from-scratch rebuild would "
			"rewind current_wave and duplicate finished work"
		)

	all_ids: set[str] = set()
	wave_list: list[dict[str, Any]] = []
	for wave_idx, wave_issues in enumerate(parsed["waves"]):
		entries: list[dict[str, Any]] = []
		for issue in wave_issues:
			all_ids.add(issue["id"])
			gh_num = issue_number_map.get(issue["id"])
			entry: dict[str, Any] = {
				"id": issue["id"],
				"github_issue": gh_num,
				"status": "pending" if gh_num is not None else "not_created",
			}
			if gh_num is not None:
				entry["last_seen_phase"] = ""
				entry["status_since_ts"] = now_ts
				entry["stall_recovery_count"] = 0
			entries.append(entry)
		wave_list.append({
			"wave": wave_idx + 1,
			"issues": entries,
		})

	total_issues = sum(len(w) for w in parsed["waves"])

	# Build pending_issue_defs for issues not yet created.
	# We reconstruct a minimal body from the title since the original
	# decomposition body is unavailable.  The clarify/plan phases will
	# fill in details from the repo context.
	pending_issue_defs: dict[str, dict[str, Any]] = {}
	for wave_issues in parsed["waves"]:
		for issue in wave_issues:
			if issue["id"] not in issue_number_map:
				pending_issue_defs[issue["id"]] = {
					"title": issue["title"],
					"body": (
						f"Implement: {issue['title']}\n\n"
						f"This issue is part of the project tracked in #{tracking_issue}.\n"
						f"See the tracking issue for full project context and dependency information."
					),
					"priority": issue["priority"],
				}

	return {
		"schema_version": "orchestrate_state.v1",
		"project_title": parsed["project_title"],
		# In the recovery path the body we were given *is* the current
		# tracking body, so snapshot it directly for subsequent judge
		# ticks (same semantics as build_tracking_state above).
		"project_body_snapshot": body,
		"tracking_body_sync_hash": tracking_body_sync_hash(body),
		"tracking_body_last_readiness_refresh_hash": tracking_body_sync_hash(body),
		"total_issues": total_issues,
		"total_waves": len(parsed["waves"]),
		"current_wave": 1,
		"judge_cycle": 0,
		"judge_stall_cycles": 0,
		"recovery_count": 0,
		"recovery_attempted": False,
		"review_blocked_retries": {},
		"security_pass_cycle": 0,
		"security_pass_status": "pending",
		"security_pass_active_fix_issues": [],
		"security_pass_head_sha": "",
		"status": "in_progress",
		"waves": wave_list,
		"dependency_edges": parsed["dependency_edges"],
		"issue_number_map": {k: v for k, v in issue_number_map.items()},
		"pending_issue_defs": pending_issue_defs,
		"integration_branch": parsed.get("integration_branch", ""),
		"final_merge_strategy": "squash",
		"final_merge_pr": None,
		"final_merge_status": "pending",
		"integration_sync_status": "clean",
		"integration_sync_last_error": "",
		"integration_conflict_dispatch_count": 0,
		"integration_conflict_dispatch_ts": 0,
		"integration_conflict_unresolved_ticks": 0,
		"tracking_issue": tracking_issue,
		"state_rebuilt": True,
	}


# ---------------------------------------------------------------------------
# CLI commands
# ---------------------------------------------------------------------------

def _print_json(payload: dict[str, Any] | list[Any]) -> None:
	print(json.dumps(payload, ensure_ascii=True, sort_keys=False, indent=2))


# ---------------------------------------------------------------------------
# Lessons learned: causes recorded as they happen, turned into
# lessons_learned_record.v1 payloads when the project completes.
# ---------------------------------------------------------------------------

LESSON_EVENT_KINDS = ("judge_fixup", "validation_fix", "security_finding", "stall_recovery")
LESSON_EVENTS_MAX = 20
LESSON_EVENT_TEXT_MAX_CHARS = 400
LESSON_EVENT_FILES_MAX = 10
COMPLETION_LESSON_TEXT_MAX_CHARS = 4000
COMPLETION_LESSON_FILE_TAGS_MAX = 20

_COMPLETION_LESSON_FRAMING: dict[str, tuple[str, str]] = {
	"judge_fixup": (
		"the wave judge filed fix-up issues because merged work missed the project spec",
		"State these requirements explicitly in plans and issue bodies for similar work.",
	),
	"validation_fix": (
		"runtime validation needed fixes before it passed",
		"Cover these behaviours with tests or validation checks up front in similar work.",
	),
	"security_finding": (
		"the security pass reported findings that needed fixes",
		"Build these protections into plans that touch the same files.",
	),
	"stall_recovery": (
		"issues stalled and needed automated recovery",
		"Similar work may need smaller, more explicit issues for these phases.",
	),
}


def _positive_int_or_none(value: Any) -> int | None:
	try:
		parsed = int(value)
	except (TypeError, ValueError):
		return None
	return parsed if parsed > 0 else None


def normalize_lesson_event(event: Any) -> dict[str, Any] | None:
	"""Return a bounded, well-formed lesson event, or None when unusable.

	Shape: ``{"kind", "text", "issues", "files", "cycle", "at"}``. ``kind`` must
	be one of LESSON_EVENT_KINDS and ``text`` non-empty; text is whitespace-
	collapsed and cut to LESSON_EVENT_TEXT_MAX_CHARS, files to
	LESSON_EVENT_FILES_MAX unique repo-relative paths.
	"""
	if not isinstance(event, dict):
		return None
	kind = str(event.get("kind") or "").strip()
	if kind not in LESSON_EVENT_KINDS:
		return None
	text = " ".join(str(event.get("text") or "").split())[:LESSON_EVENT_TEXT_MAX_CHARS]
	if not text:
		return None
	issues: list[int] = []
	for raw in event.get("issues") or []:
		number = _positive_int_or_none(raw)
		if number is not None and number not in issues:
			issues.append(number)
	files: list[str] = []
	for raw in event.get("files") or []:
		path = str(raw or "").strip()
		while path.startswith("./"):
			path = path[2:]
		if not path or path.startswith("/") or ".." in path.split("/") or path in files:
			continue
		files.append(path)
		if len(files) >= LESSON_EVENT_FILES_MAX:
			break
	return {
		"kind": kind,
		"text": text,
		"issues": issues,
		"files": files,
		"cycle": _positive_int_or_none(event.get("cycle")),
		"at": _positive_int_or_none(event.get("at")) or int(time.time()),
	}


def append_lesson_event(state: dict[str, Any], event: Any) -> dict[str, Any]:
	"""Append *event* to ``state["lesson_events"]``, keeping the newest LESSON_EVENTS_MAX.

	An event with the same kind, text, and issues as one already recorded is
	not appended again (a re-run tick must not double-count). Mutates and
	returns *state*. Raises ValueError for an unusable event.
	"""
	normalized = normalize_lesson_event(event)
	if normalized is None:
		raise ValueError("lesson event needs a known kind and non-empty text")
	existing = [item for item in (state.get("lesson_events") or []) if isinstance(item, dict)]
	for item in existing:
		if (item.get("kind"), item.get("text"), item.get("issues")) == (
			normalized["kind"],
			normalized["text"],
			normalized["issues"],
		):
			state["lesson_events"] = existing[-LESSON_EVENTS_MAX:]
			return state
	existing.append(normalized)
	state["lesson_events"] = existing[-LESSON_EVENTS_MAX:]
	return state


def _completion_lesson_record_id(tracking_issue: int, source: str, text: str) -> str:
	digest = hashlib.sha256(f"{tracking_issue}\n{source}\n{text}".encode("utf-8")).hexdigest()
	return f"lesson-orchestrator-{tracking_issue}-{source.replace('_', '-')}-{digest[:16]}"


def _completion_lesson(tracking_issue: int, source: str, text: str, files: list[str]) -> dict[str, Any]:
	text = text[:COMPLETION_LESSON_TEXT_MAX_CHARS]
	tags = [f"source:{source}", f"project:{tracking_issue}"]
	for path in files[:COMPLETION_LESSON_FILE_TAGS_MAX]:
		tag = f"file:{path}"
		if tag not in tags:
			tags.append(tag)
	return {
		"record_id": _completion_lesson_record_id(tracking_issue, source, text),
		"lesson_kind": "project_retrospective",
		"lesson_text": text,
		"tags": tags,
	}


def _int_field(state: dict[str, Any], key: str) -> int:
	try:
		return max(0, int(state.get(key) or 0))
	except (TypeError, ValueError):
		return 0


def build_completion_lessons(state: dict[str, Any], tracking_issue: int) -> list[dict[str, Any]]:
	"""Turn a completed project's recorded causes and counters into lessons.

	One lesson per event kind present in ``lesson_events`` (its causes, the
	issues involved, and the files as ``file:`` tags), plus one ``summary``
	lesson for counters no event explains: judge recovery attempts, judge
	stall cycles, review-blocked retries, and validation / security cycles
	beyond the first when no matching event was recorded. A project with no
	events and no such counters yields no lessons. Deterministic: the same
	state always gives the same lessons and record ids.
	"""
	title = " ".join(str(state.get("project_title") or "Orchestrator project").split())
	prefix = f'Orchestrator project "{title}" (#{tracking_issue})'
	events = [e for e in (normalize_lesson_event(item) for item in (state.get("lesson_events") or [])) if e]
	lessons: list[dict[str, Any]] = []

	for kind in LESSON_EVENT_KINDS:
		kind_events = [event for event in events if event["kind"] == kind]
		if not kind_events:
			continue
		what, guidance = _COMPLETION_LESSON_FRAMING[kind]
		causes: list[str] = []
		files: list[str] = []
		for event in kind_events:
			refs = ", ".join(f"#{number}" for number in event["issues"])
			causes.append(f"{event['text']}{f' ({refs})' if refs else ''}")
			for path in event["files"]:
				if path not in files:
					files.append(path)
		text = f"{prefix}: {what} ({len(kind_events)} time(s)). Causes: {'; '.join(causes)}. {guidance}"
		lessons.append(_completion_lesson(tracking_issue, kind, text, files))

	kinds_seen = {event["kind"] for event in events}
	counts: list[str] = []
	recovery_count = _int_field(state, "recovery_count")
	if recovery_count:
		counts.append(f"{recovery_count} judge recovery attempt(s) (revert and re-plan)")
	judge_stall_cycles = _int_field(state, "judge_stall_cycles")
	if judge_stall_cycles:
		counts.append(f"{judge_stall_cycles} judge stall cycle(s)")
	review_blocked = state.get("review_blocked_retries")
	review_blocked_total = 0
	if isinstance(review_blocked, dict):
		for value in review_blocked.values():
			review_blocked_total += _positive_int_or_none(value) or 0
	if review_blocked_total:
		counts.append(f"{review_blocked_total} review-blocked retry(ies)")
	validation_cycles = max(_int_field(state, "validation_completed_cycle"), _int_field(state, "validation_cycle"))
	if validation_cycles > 1 and "validation_fix" not in kinds_seen:
		counts.append(f"{validation_cycles} runtime validation cycles")
	security_cycles = _int_field(state, "security_pass_cycle")
	if security_cycles > 1 and "security_finding" not in kinds_seen:
		counts.append(f"{security_cycles} security audit cycles")
	if counts:
		text = f"{prefix} completed only after {', '.join(counts)}. Similar projects may need smaller waves or more explicit issue specs."
		lessons.append(_completion_lesson(tracking_issue, "summary", text, []))
	return lessons


def cmd_append_lesson_event(args: argparse.Namespace) -> int:
	state_path = Path(args.state_file)
	state = json.loads(state_path.read_text(encoding="utf-8"))
	append_lesson_event(state, json.loads(args.event_json))
	# Write-then-rename so a failure never leaves a truncated state file.
	tmp_path = state_path.with_name(f"{state_path.name}.lesson-event.tmp")
	tmp_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
	os.replace(tmp_path, state_path)
	return 0


def cmd_completion_lessons(args: argparse.Namespace) -> int:
	state = json.loads(Path(args.state_file).read_text(encoding="utf-8"))
	tracking_issue = _positive_int_or_none(args.tracking_issue)
	if tracking_issue is None:
		raise ValueError("--tracking-issue must be a positive integer")
	_print_json({"lessons": build_completion_lessons(state, tracking_issue)})
	return 0


def cmd_validate(args: argparse.Namespace) -> int:
	path = Path(args.input_file).resolve()
	with path.open("r", encoding="utf-8") as f:
		data = json.load(f)
	data = validate_decomposition(data)
	_print_json({"ok": True, "issues": len(data["issues"]), "edges": len(data.get("dependency_edges", []))})
	return 0


def _resolve_hot_files_from_args(args: argparse.Namespace) -> tuple[set[str], dict[str, Any]]:
	"""Shared helper for CLI commands that need the effective hot-file set.

	Composes the committed seed (optional) with the learned-telemetry
	compute from the ai-memory JSONL (optional). Either source may be
	missing — both missing means an empty effective set, which is a
	valid state: the planner guard still detects pairwise file-touch
	overlaps and the poller probe still catches byte-level conflicts.
	"""
	committed = load_hot_files(getattr(args, "hot_files_path", None) or None)
	telemetry_path = getattr(args, "conflict_telemetry_jsonl", None) or None
	window_days = int(getattr(args, "telemetry_window_days", DEFAULT_TELEMETRY_WINDOW_DAYS) or DEFAULT_TELEMETRY_WINDOW_DAYS)
	min_events = int(getattr(args, "telemetry_min_events", DEFAULT_TELEMETRY_MIN_EVENTS) or DEFAULT_TELEMETRY_MIN_EVENTS)
	min_projects = int(getattr(args, "telemetry_min_projects", DEFAULT_TELEMETRY_MIN_PROJECTS) or DEFAULT_TELEMETRY_MIN_PROJECTS)
	effective, audit = compute_effective_hot_files(
		committed_hot_files=committed,
		telemetry_jsonl_path=telemetry_path,
		window_days=window_days,
		min_events=min_events,
		min_distinct_projects=min_projects,
	)
	return effective, audit


def cmd_compute_waves(args: argparse.Namespace) -> int:
	path = Path(args.input_file).resolve()
	with path.open("r", encoding="utf-8") as f:
		data = json.load(f)
	data = validate_decomposition(data)
	hot_files, hot_files_audit = _resolve_hot_files_from_args(args)
	waves = compute_waves(data, hot_files=hot_files)
	output = []
	for wave_idx, wave in enumerate(waves):
		output.append({
			"wave": wave_idx + 1,
			"issues": [
				{
					"id": i["id"],
					"title": i["title"],
					"priority": i["priority"],
					"files_touched": list(i.get("files_touched", []) or []),
				}
				for i in wave
			],
		})
	_print_json({
		"ok": True,
		"total_waves": len(waves),
		"waves": output,
		"hot_files": sorted(hot_files),
		"hot_files_audit": hot_files_audit,
		"partition_serializations": data.get("partition_serializations", []),
	})
	# Also write the (possibly serialized) decomposition back to disk so
	# downstream steps (tracking issue creation, Wave 1 dispatch) consume
	# the post-serialization edge set, not the raw decomposer output.
	if getattr(args, "write_back", False):
		with path.open("w", encoding="utf-8") as f:
			json.dump(data, f, ensure_ascii=True, indent=2)
	return 0


def cmd_check_partition(args: argparse.Namespace) -> int:
	"""Probe a decomposition for file-partition overlaps without mutating it.

	Emits a machine-readable report of overlaps detected in each wave and a
	dry-run audit trail of edges that ``auto_serialize_file_overlaps`` would
	inject. Used by the orchestrate.yml partition-guard step to log the
	rewrite plan to the tracking issue before the destructive compute-waves
	call runs with ``--write-back``.
	"""
	path = Path(args.input_file).resolve()
	with path.open("r", encoding="utf-8") as f:
		data = json.load(f)
	data = validate_decomposition(data)
	hot_files, hot_files_audit = _resolve_hot_files_from_args(args)

	# Dry-run pass: compute waves WITHOUT auto-serialize to see what the raw
	# decomposer produced, and then report overlaps per wave.
	raw_waves = compute_waves(dict(data, dependency_edges=list(data.get("dependency_edges", []))), hot_files=hot_files, auto_serialize=False)
	issues_by_id = {i["id"]: i for i in data["issues"]}

	wave_reports: list[dict[str, Any]] = []
	total_overlaps = 0
	# Same augmented-only rule as auto_serialize_file_overlaps (issue #8244),
	# so the reported counts match the edges actually injected.
	augmented = trusted_prepush_augmented_paths(data)
	augmented_only_overlaps_ignored = 0
	for wave_idx, wave in enumerate(raw_waves):
		ids = [i["id"] for i in wave]
		overlaps = validate_wave_file_partition(ids, issues_by_id, hot_files, augmented_paths=augmented)
		if augmented:
			unfiltered_pairs = {
				(o["issue_a"], o["issue_b"])
				for o in validate_wave_file_partition(ids, issues_by_id, hot_files)
			}
			kept_pairs = {(o["issue_a"], o["issue_b"]) for o in overlaps}
			augmented_only_overlaps_ignored += len(unfiltered_pairs - kept_pairs)
		total_overlaps += len(overlaps)
		wave_reports.append({
			"wave": wave_idx + 1,
			"issue_count": len(ids),
			"overlap_count": len(overlaps),
			"overlaps": overlaps,
		})

	# Dry-run serialize against a clone so we can report the planned rewrites.
	clone = json.loads(json.dumps(data))
	try:
		planned = auto_serialize_file_overlaps(clone, hot_files)
	except OrchestrateError as exc:
		_print_json({
			"ok": False,
			"error": str(exc),
			"total_overlaps": total_overlaps,
			"augmented_only_overlaps_ignored": augmented_only_overlaps_ignored,
			"wave_reports": wave_reports,
			"hot_files_audit": hot_files_audit,
		})
		return 3

	_print_json({
		"ok": True,
		"hot_files": sorted(hot_files),
		"hot_files_audit": hot_files_audit,
		"total_overlaps": total_overlaps,
		"augmented_only_overlaps_ignored": augmented_only_overlaps_ignored,
		"wave_reports": wave_reports,
		"planned_serializations": planned,
	})
	return 0


def cmd_build_tracking_body(args: argparse.Namespace) -> int:
	path = Path(args.input_file).resolve()
	with path.open("r", encoding="utf-8") as f:
		data = json.load(f)
	data = validate_decomposition(data)
	waves = compute_waves(data)
	body = build_tracking_issue_body(data, waves, integration_branch=(args.integration_branch or ""))
	print(body)
	return 0


def cmd_render_tracking_body(args: argparse.Namespace) -> int:
	path = Path(args.state_file).resolve()
	with path.open("r", encoding="utf-8") as f:
		state = json.load(f)

	template_body: str | None = None
	if getattr(args, "template_body_file", None):
		template_path = Path(args.template_body_file).resolve()
		with template_path.open("r", encoding="utf-8") as f:
			template_body = f.read()

	body = render_tracking_issue_body_from_state(state, template_body=template_body)
	sys.stdout.write(body)
	return 0


def cmd_next_wave(args: argparse.Namespace) -> int:
	"""Given the current tracking state, output the next wave's issue numbers to dispatch."""
	path = Path(args.state_file).resolve()
	with path.open("r", encoding="utf-8") as f:
		state = json.load(f)

	current_wave_idx = state.get("current_wave", 1) - 1
	waves = state.get("waves", [])

	if current_wave_idx >= len(waves):
		_print_json({"ok": True, "action": "complete", "issues": []})
		return 0

	wave = waves[current_wave_idx]
	pending_issues = [
		i for i in wave["issues"]
		if i.get("status") in ("pending", None)
	]

	_print_json({
		"ok": True,
		"action": "dispatch",
		"wave": current_wave_idx + 1,
		"issues": [
			{"id": i["id"], "github_issue": i.get("github_issue")}
			for i in pending_issues
		],
	})
	return 0


def cmd_check_wave_status(args: argparse.Namespace) -> int:
	"""Check if all issues in the current wave are merged/closed."""
	path = Path(args.state_file).resolve()
	with path.open("r", encoding="utf-8") as f:
		state = json.load(f)

	labels_json = args.labels_json
	if not labels_json:
		_print_json({"ok": False, "error": "labels_json is required"})
		return 1

	issue_labels: dict[str, list[str]] = json.loads(labels_json)
	if not isinstance(issue_labels, dict) or any(not isinstance(v, list) for v in issue_labels.values()):
		_print_json({"ok": False, "error": "labels_json must be an object mapping issue numbers to label arrays"})
		return 1

	issue_states: dict[str, str] = {}
	if getattr(args, "issue_states_json", None):
		issue_states_raw = json.loads(args.issue_states_json)
		if not isinstance(issue_states_raw, dict):
			_print_json({"ok": False, "error": "issue_states_json must be an object mapping issue numbers to issue states"})
			return 1
		for key, value in issue_states_raw.items():
			if value in ("open", "closed"):
				issue_states[str(key)] = str(value)

	# Issue #10059: optional close reasons (GitHub Issue.stateReason, lowercased)
	# used only to tell a wave item "closed as already delivered" apart from a
	# real loss of work. A missing reason fails closed (the item stays blocking).
	issue_state_reasons: dict[str, str] = {}
	if getattr(args, "issue_state_reasons_json", None):
		try:
			issue_state_reasons_raw = json.loads(args.issue_state_reasons_json)
		except json.JSONDecodeError:
			_print_json({"ok": False, "error": "issue_state_reasons_json must be valid JSON"})
			return 1
		if not isinstance(issue_state_reasons_raw, dict):
			_print_json({"ok": False, "error": "issue_state_reasons_json must be an object mapping issue numbers to issue state reasons"})
			return 1
		for key, value in issue_state_reasons_raw.items():
			if isinstance(value, str):
				issue_state_reasons[str(key)] = value.strip().lower()

	pr_states: dict[str, dict[str, Any]] = {}
	if getattr(args, "pr_states_json", None):
		pr_states_raw = json.loads(args.pr_states_json)
		if not isinstance(pr_states_raw, dict):
			_print_json({"ok": False, "error": "pr_states_json must be an object mapping issue numbers to linked PR state objects"})
			return 1
		for key, value in pr_states_raw.items():
			if isinstance(value, dict):
				pr_states[str(key)] = value

	current_wave_idx = state.get("current_wave", 1) - 1
	waves = state.get("waves", [])

	if current_wave_idx >= len(waves):
		_print_json({"ok": True, "wave_complete": True, "project_complete": True})
		return 0

	wave = waves[current_wave_idx]
	wave_id = wave.get("wave", current_wave_idx + 1)
	all_merged = True
	any_failed = False
	# Issue #10059: true only when at least one closed / implementation-failed
	# item is NOT "closed as already delivered". The completion comment and the
	# completion alert read this; every other gate keeps reading any_failed.
	any_failed_blocking = False
	validation_dispatch_safe_despite_failures = True
	any_review_blocked = False
	statuses: list[dict[str, Any]] = []

	any_not_created = False

	for issue in wave["issues"]:
		raw_gh_num = issue.get("github_issue")  # int or None (JSON null)

		if raw_gh_num is None:
			status = "not_created"
			source = "no_github_issue"
			any_not_created = True
			all_merged = False
			statuses.append({"id": issue["id"], "github_issue": raw_gh_num, "status": status, "decision_source": source, "closed_as_delivered": False, "closed_as_not_planned_decision": False})
			continue

		gh_num_str = str(raw_gh_num)
		labels = issue_labels.get(gh_num_str, [])
		issue_state = issue_states.get(gh_num_str)
		pr_entry = pr_states.get(gh_num_str, {})
		pr_state = pr_entry.get("state") if isinstance(pr_entry, dict) else None
		pr_merged = pr_entry.get("merged") if isinstance(pr_entry, dict) else None
		if isinstance(pr_merged, str):
			pr_merged = pr_merged.lower() == "true"
		elif not isinstance(pr_merged, bool):
			pr_merged = None
		issue_state_for_status = issue_state if issue_state in ("open", "closed") else None

		status, source = reconcile_wave_issue_status(
			issue=issue,
			labels=labels,
			issue_state=issue_state_for_status,
			pr_state=pr_state if pr_state in ("open", "closed") else None,
			pr_merged=pr_merged,
		)
		stored_status = issue.get("status")
		if (
			not is_terminal_wave_issue_status(stored_status)
			and is_terminal_wave_issue_status(status)
		):
			task_state_issue = dict(issue)
			task_state_issue["_task_state_resolved_status"] = status
			_maybe_unblock_task_state_dependents(wave_id, task_state_issue)
		if status == "review-blocked":
			any_review_blocked = True
		has_blocking_failure_label = any(
			label in VALIDATION_DISPATCH_BLOCKING_FAILURE_LABELS
			for label in labels
		)
		closed_as_delivered = (
			status == "closed"
			and issue_state_for_status == "closed"
			and issue_state_reasons.get(gh_num_str) == "completed"
			and "ai:closed" in labels
			and not has_blocking_failure_label
		)
		# Issue #11134: the plan stage closed this item as not planned from an
		# answered "build nothing" clarification decision and marked it with
		# NOT_PLANNED_DECISION_LABEL. Like closed_as_delivered, it only clears
		# any_failed_blocking; every other not_planned close stays blocking.
		closed_as_not_planned_decision = (
			status == "closed"
			and issue_state_for_status == "closed"
			and issue_state_reasons.get(gh_num_str) == "not_planned"
			and "ai:closed" in labels
			and NOT_PLANNED_DECISION_LABEL in labels
			and not has_blocking_failure_label
		)
		if status in ("closed", "implementation-failed"):
			any_failed = True
			if not closed_as_delivered and not closed_as_not_planned_decision:
				any_failed_blocking = True
			failure_is_safe_for_validation_dispatch = (
				status == "closed"
				and (issue_state_for_status == "closed" or "ai:closed" in labels)
				and not has_blocking_failure_label
			)
			if not failure_is_safe_for_validation_dispatch:
				validation_dispatch_safe_despite_failures = False
		if status not in ("merged", "closed", "skipped"):
			all_merged = False
		if status == "not_created":
			any_not_created = True

		statuses.append({
			"id": issue["id"],
			"github_issue": raw_gh_num,
			"status": status,
			"decision_source": source,
			"closed_as_delivered": closed_as_delivered,
			"closed_as_not_planned_decision": closed_as_not_planned_decision,
		})

	# Gate project_complete on the default branch containing the integration
	# branch tip. The shell caller computes ahead_by via the GitHub compare
	# API and passes it in as --integration-ahead-by. A value of "0" means
	# default contains the integration tip (project is genuinely complete).
	# Any non-"0" value (including "" from a fail-closed compare API error)
	# forces project_complete=False, so the orchestrator does not declare
	# completion while wave PRs remain stranded on the integration branch.
	# See shubhodeep1/binance-blessings#135 for the regression case this gate
	# prevents.
	integration_ahead_by_value = getattr(args, "integration_ahead_by", "0")
	integration_ahead_by_raw = "" if integration_ahead_by_value is None else str(integration_ahead_by_value).strip()
	integration_contained_in_default = integration_ahead_by_raw == "0"

	project_complete = (
		all_merged
		and (current_wave_idx + 1 >= len(waves))
		and integration_contained_in_default
	)

	_print_json({
		"ok": True,
		"wave": current_wave_idx + 1,
		"wave_complete": all_merged,
		"any_failed": any_failed,
		"any_failed_blocking": any_failed_blocking,
		"validation_dispatch_safe_despite_failures": any_failed and validation_dispatch_safe_despite_failures,
		"any_review_blocked": any_review_blocked,
		"any_not_created": any_not_created,
		"project_complete": project_complete,
		"integration_ahead_by": integration_ahead_by_raw,
		"integration_contained_in_default": integration_contained_in_default,
		"issues": statuses,
	})
	return 0


def cmd_rebuild_state(args: argparse.Namespace) -> int:
	"""Rebuild state from tracking issue body + discovered issue map."""
	body_path = Path(args.body_file).resolve()
	with body_path.open("r", encoding="utf-8") as f:
		body = f.read()

	issue_map_raw: dict[str, Any] = json.loads(args.issue_map_json)
	issue_map = {k: int(v) for k, v in issue_map_raw.items()}
	tracking_issue = int(args.tracking_issue)

	state = rebuild_tracking_state(body, issue_map, tracking_issue)
	_print_json(state)
	return 0


def cmd_print_integration_ref(args: argparse.Namespace) -> int:
	"""Resolve and print integration branch metadata for a child issue."""
	repo = (args.repo or os.getenv("REPO") or os.getenv("GITHUB_REPOSITORY") or "").strip()
	issue = int(args.print_integration_ref)
	try:
		ref = resolve_integration_ref(repo=repo, issue=issue)
	except IntegrationBranchMissingError as exc:
		print(f"::error::{exc}", file=sys.stderr)
		raise
	print(ref)
	return 0


def cmd_extract_integration_branch(args: argparse.Namespace) -> int:
	"""Print the integration branch an issue body declares, or nothing.

	Reads the issue body from stdin and applies extract_integration_branch
	(canonical ``Integration branch:`` line first, ``Target branch:`` alias
	otherwise). Issue #6631: close_merged_issues_sweep and
	issue_pr_status.yml use it to decide whether a merged PR's base is the
	issue's own target branch, so the parser stays in one place.
	"""
	del args
	body = sys.stdin.read()
	branch = extract_integration_branch(body)
	if branch:
		print(branch)
	return 0


# Failure-signature breaker (stuck-states P3b). Plan/clarify failure
# handlers (P3a) append one AI_FAILURE_FINGERPRINT_V1 marker to their failure
# comment; the poller trips a phase-failure label once the same (phase, fp)
# repeats STALL_FINGERPRINT_REPEAT_MAX times in a row, so a failing plan that
# flips the issue back to ai:clarification cannot loop forever. Only comments
# authored by the pipeline's own verified login count, and the newest trusted
# AI_FAILURE_FINGERPRINT_BREAKER_V1 comment (the breaker's own trip comment)
# is the consumption point: markers at or before it never count again.
FAILURE_FINGERPRINT_MARKER_PREFIX = "<!-- AI_FAILURE_FINGERPRINT_V1 "
FAILURE_FINGERPRINT_MARKER_RE = re.compile(
	r"<!-- AI_FAILURE_FINGERPRINT_V1 phase=([a-z][a-z0-9-]{0,31}) fp=([0-9a-f]{12}) run=([1-9][0-9]{0,19}) -->"
)
FAILURE_FINGERPRINT_BREAKER_MARKER = "AI_FAILURE_FINGERPRINT_BREAKER_V1"
FAILURE_FINGERPRINT_PHASE_LABELS: dict[str, str] = {
	"plan": "ai:plan-failed",
	"clarify": "ai:clarify-failed",
}
FAILURE_FINGERPRINT_DEFAULT_LABEL = "ai:needs-human"
FAILURE_FINGERPRINT_RECENT_MAX = 5


def failure_fingerprint_label_for_phase(phase: str) -> str:
	"""Map a fingerprint phase to the label the breaker applies."""
	return FAILURE_FINGERPRINT_PHASE_LABELS.get(phase, FAILURE_FINGERPRINT_DEFAULT_LABEL)


def evaluate_failure_fingerprint_breaker(
	comments: Any,
	trusted_login: Any,
	repeat_max: Any,
	comments_complete: bool,
) -> dict[str, Any]:
	"""Decide whether the failure-signature breaker trips. No I/O.

	Returns ``{"decision": ...}`` where decision is one of ``trip``,
	``needs_full_history``, ``none`` or ``identity_unavailable``. Any
	uncertainty resolves to "no trip" so the legacy stall ladder keeps
	running (fail closed toward the existing behaviour).
	"""
	login = trusted_login.strip() if isinstance(trusted_login, str) else ""
	if not login:
		return {"decision": "identity_unavailable"}
	if isinstance(repeat_max, bool):
		raise ValueError("repeat_max must be an integer")
	repeat = int(repeat_max)
	if repeat < 2:
		raise ValueError(f"repeat_max must be >= 2, got {repeat}")
	if not isinstance(comments, list):
		raise ValueError("comments must be a JSON array")

	trusted: list[tuple[str, int, str]] = []
	for comment in comments:
		if not isinstance(comment, dict):
			continue
		user = comment.get("user")
		author = user.get("login") if isinstance(user, dict) else None
		if not isinstance(author, str) or author != login:
			continue
		comment_id = comment.get("id")
		if isinstance(comment_id, bool) or not isinstance(comment_id, int) or comment_id <= 0:
			continue
		body = comment.get("body")
		if not isinstance(body, str):
			continue
		created_at = comment.get("created_at")
		trusted.append((created_at if isinstance(created_at, str) else "", comment_id, body))
	trusted.sort(key=lambda item: (item[0], item[1]))

	window_start = 0
	breaker_token = "<!-- " + FAILURE_FINGERPRINT_BREAKER_MARKER + " "
	for idx, (_created_at, _comment_id, body) in enumerate(trusted):
		if breaker_token in body:
			window_start = idx + 1

	markers: list[dict[str, Any]] = []
	seen_runs: set[str] = set()
	for _created_at, comment_id, body in trusted[window_start:]:
		# Exactly one marker per comment; zero is "not a marker", more than
		# one is malformed and skipped.
		if body.count(FAILURE_FINGERPRINT_MARKER_PREFIX) != 1:
			continue
		match = FAILURE_FINGERPRINT_MARKER_RE.search(body)
		if match is None:
			continue
		phase, fingerprint, run_id = match.group(1), match.group(2), match.group(3)
		if run_id in seen_runs:
			# A re-run of the same workflow run is never counted twice.
			continue
		seen_runs.add(run_id)
		markers.append({"phase": phase, "fp": fingerprint, "run": run_id, "id": comment_id})

	recent = markers[-FAILURE_FINGERPRINT_RECENT_MAX:]
	streak = 0
	if markers:
		tail_key = (markers[-1]["phase"], markers[-1]["fp"])
		for marker in reversed(markers):
			if (marker["phase"], marker["fp"]) != tail_key:
				break
			streak += 1

	if streak >= repeat:
		tail = markers[-streak:]
		phase = tail[-1]["phase"]
		return {
			"decision": "trip",
			"phase": phase,
			"fp": tail[-1]["fp"],
			"runs": [marker["run"] for marker in tail],
			"label": failure_fingerprint_label_for_phase(phase),
			"tail_comment_id": tail[-1]["id"],
			"streak": streak,
			"recent": recent,
		}
	if (
		not comments_complete
		and streak >= 1
		and window_start == 0
		and streak == len(markers)
	):
		# The streak reaches the oldest comment in a truncated window, so
		# older history could extend it (or hold a breaker comment).
		return {"decision": "needs_full_history", "streak": streak, "recent": recent}
	return {"decision": "none", "streak": streak, "recent": recent}


def cmd_failure_fingerprint_breaker(args: argparse.Namespace) -> int:
	"""Print the breaker decision as one JSON line; always exits 0."""
	try:
		with open(args.comments_file, "r", encoding="utf-8") as handle:
			comments = json.load(handle)
		complete_raw = str(args.comments_complete).strip().lower()
		if complete_raw not in ("true", "false"):
			raise ValueError("comments_complete must be true or false")
		result = evaluate_failure_fingerprint_breaker(
			comments,
			args.trusted_login,
			args.repeat_max,
			complete_raw == "true",
		)
	except (OSError, ValueError, TypeError):
		result = {"decision": "unavailable"}
	print(json.dumps(result, separators=(",", ":"), sort_keys=True))
	return 0


def cmd_check_triage_target_pr(args: argparse.Namespace) -> int:
	"""Print the failing PR number an ai:check-triage issue names, or nothing.

	Issue #8955. Reads the issue body from stdin and applies
	check_triage_target_branch with ``--labels-json``, ``--author`` and
	``--pipeline-login``. Always exits 0; malformed ``--labels-json`` prints
	nothing so callers fail closed. Makes no API calls.
	"""
	body = sys.stdin.read()
	try:
		labels = json.loads(args.labels_json or "[]")
	except (TypeError, ValueError):
		return 0
	pr_number = check_triage_target_branch(body, labels, args.author or "", args.pipeline_login or "")
	if pr_number is not None:
		print(pr_number)
	return 0


def cmd_check_stalls(args: argparse.Namespace) -> int:
	"""Detect stalled issues and return recommended recovery actions."""
	path = Path(args.state_file).resolve()
	with path.open("r", encoding="utf-8") as f:
		state = json.load(f)

	issue_labels: dict[str, list[str]] = json.loads(args.labels_json)
	now_ts = int(args.now_ts) if args.now_ts else int(time.time())
	threshold = int(args.threshold_minutes)
	max_recoveries = int(args.max_recoveries)
	stall_judge_trigger_count = int(getattr(args, "stall_judge_trigger_count", 2))
	if stall_judge_trigger_count < 1:
		raise OrchestrateError(f"stall_judge_trigger_count must be a positive integer, got {stall_judge_trigger_count!r}")
	enable_stall_judge_raw = getattr(args, "enable_stall_judge", "true")
	if isinstance(enable_stall_judge_raw, bool):
		enable_stall_judge = enable_stall_judge_raw
	else:
		enable_stall_judge = str(enable_stall_judge_raw).lower() == "true"
	enable_stall_human_terminalization_raw = getattr(args, "enable_stall_human_terminalization", "false")
	if isinstance(enable_stall_human_terminalization_raw, bool):
		enable_stall_human_terminalization = enable_stall_human_terminalization_raw
	else:
		enable_stall_human_terminalization = str(enable_stall_human_terminalization_raw).lower() == "true"

	phase_thresholds: dict[str, int] | None = None
	if args.phase_thresholds_json:
		phase_thresholds = {
			k: int(v) for k, v in json.loads(args.phase_thresholds_json).items()
		}
	max_recoveries_by_phase: dict[str, int] | None = None
	if getattr(args, "max_recoveries_by_phase_json", None):
		max_recoveries_by_phase = {
			k: int(v) for k, v in json.loads(args.max_recoveries_by_phase_json).items()
		}

	head_pushed_at: dict[str, str] | None = None
	if getattr(args, "head_pushed_at_json", None):
		try:
			raw = json.loads(args.head_pushed_at_json)
		except (TypeError, ValueError, json.JSONDecodeError):
			raw = None
		if isinstance(raw, dict):
			head_pushed_at = {
				str(k): v
				for k, v in raw.items()
				if isinstance(v, str) and v
			}

	stalls = detect_stalls(
		state, issue_labels, threshold, now_ts, max_recoveries,
		phase_thresholds=phase_thresholds,
		stall_judge_trigger_count=stall_judge_trigger_count,
		enable_stall_judge=enable_stall_judge,
		enable_stall_human_terminalization=enable_stall_human_terminalization,
		max_recoveries_by_phase=max_recoveries_by_phase,
		head_pushed_at=head_pushed_at,
	)
	latched = detect_stall_latched_issues(state, issue_labels)
	_print_json({"ok": True, "stalls": stalls, "count": len(stalls), "latched": latched})
	return 0


def cmd_update_timestamps(args: argparse.Namespace) -> int:
	"""Update issue phase timestamps in the state file (mutates file)."""
	path = Path(args.state_file).resolve()
	with path.open("r", encoding="utf-8") as f:
		state = json.load(f)

	issue_labels: dict[str, list[str]] = json.loads(args.labels_json)
	now_ts = int(args.now_ts) if args.now_ts else int(time.time())

	state = update_issue_timestamps(state, issue_labels, now_ts)

	with path.open("w", encoding="utf-8") as f:
		json.dump(state, f, indent=2)

	_print_json({"ok": True})
	return 0


def cmd_concurrency_caps(args: argparse.Namespace) -> int:
	actions_runs_payload: dict[str, Any] = {"workflow_runs": []}
	actions_runs_file = getattr(args, "actions_runs_file", "-") or "-"
	try:
		if actions_runs_file == "-":
			raw_payload = sys.stdin.read()
		else:
			raw_payload = Path(actions_runs_file).read_text(encoding="utf-8")
	except (FileNotFoundError, PermissionError, OSError):
		raw_payload = ""

	if raw_payload.strip():
		try:
			parsed_payload = json.loads(raw_payload)
			if isinstance(parsed_payload, dict):
				actions_runs_payload = parsed_payload
		except json.JSONDecodeError:
			pass

	snapshot = build_concurrency_snapshot(
		actions_runs_payload,
		caps_path=args.caps_path,
		threshold_minutes=args.threshold_minutes,
		implementing_threshold_minutes=args.implementing_threshold_minutes,
		now_ts=args.now_ts,
	)
	print(json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")))
	return 0


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Retired host-only conflict classifier (issue #6680)
# ---------------------------------------------------------------------------
#
# Stall recovery uses this to recognise a PR conflict the sandboxed conflict
# resolver can never merge: a conflicted path the sandbox keeps on the host
# (``review_untrusted_workspace.allowed()`` refuses it) that is listed in the
# trusted ``workflow-templates/retired_files.txt`` manifest and no longer
# exists on the PR base. Such a PR is closed and re-issued against the
# current base instead of re-dispatching a resolver that fails closed with
# ``sandbox_path_host_only``. Anything else, including any doubt, keeps the
# existing resolver dispatch (which still fails closed).

RETIRED_CONFLICT_PATH_RE = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9._/-]{0,199}")
RETIRED_CONFLICT_SHA256_RE = re.compile(r"[0-9a-f]{64}")
RETIRED_CONFLICT_MAX_LISTED = 50


def _retired_conflict_result(decision: str, reason: str, retired: Any = (), blocking: Any = (), other: Any = ()) -> dict[str, Any]:
	return {
		"decision": decision,
		"reason": reason,
		"retired_paths": sorted(retired)[:RETIRED_CONFLICT_MAX_LISTED],
		"blocking_paths": sorted(blocking)[:RETIRED_CONFLICT_MAX_LISTED],
		"other_paths": sorted(other)[:RETIRED_CONFLICT_MAX_LISTED],
	}


def _retired_conflict_path_ok(path: str) -> bool:
	return bool(RETIRED_CONFLICT_PATH_RE.fullmatch(path)) and ".." not in path.split("/") and "//" not in path and ".." not in path


def parse_retired_files_manifest(manifest_text: str) -> set[str] | None:
	"""Return the retired paths, or None when any entry is malformed.

	Same format the ``Remove retired upstream files`` step of
	``update_workflows.yml`` reads: ``#`` comment lines and blank lines are
	skipped; other lines are ``<path> <sha256> [<sha256> ...]``.
	"""
	paths: set[str] = set()
	for raw_line in manifest_text.splitlines():
		line = raw_line.strip()
		if not line or line.startswith("#"):
			continue
		tokens = line.split()
		if len(tokens) < 2 or not _retired_conflict_path_ok(tokens[0]):
			return None
		if not all(RETIRED_CONFLICT_SHA256_RE.fullmatch(token) for token in tokens[1:]):
			return None
		paths.add(tokens[0])
	return paths


def classify_retired_host_only_conflicts(conflict_paths: Any, manifest_text: str, base_present_paths: Any, is_sandbox_allowed: Any) -> dict[str, Any]:
	"""Decide whether a conflicted PR should be closed and re-issued.

	``decision`` is ``reissue`` only when at least one conflicted host-only
	path is retired and absent from the base, and every host-only path is.
	``no_match`` keeps the existing resolver dispatch; ``unavailable`` means
	the inputs could not be trusted (fail closed to the existing path).
	"""
	paths = [str(path) for path in (conflict_paths or [])]
	paths = [path for path in paths if path != ""]
	if not paths:
		return _retired_conflict_result("unavailable", "no_conflict_paths")
	if any(not _retired_conflict_path_ok(path) for path in paths):
		return _retired_conflict_result("unavailable", "unsafe_path")
	retired = parse_retired_files_manifest(manifest_text or "")
	if retired is None:
		return _retired_conflict_result("unavailable", "manifest_malformed")
	base_present = {str(path) for path in (base_present_paths or [])}
	unique_paths = set(paths)
	host_only: set[str] = set()
	for path in unique_paths:
		try:
			if not is_sandbox_allowed(path):
				host_only.add(path)
		except Exception:  # noqa: BLE001 - any policy error fails closed
			return _retired_conflict_result("unavailable", "policy_error")
	other = unique_paths - host_only
	retired_absent = {path for path in host_only if path in retired and path not in base_present}
	blocking = host_only - retired_absent
	if not host_only:
		return _retired_conflict_result("no_match", "no_host_only", other=other)
	if blocking:
		retired_on_base = {path for path in blocking if path in retired}
		reason = "retired_present_on_base" if retired_on_base == blocking else "host_only_not_retired"
		return _retired_conflict_result("no_match", reason, retired_absent, blocking, other)
	return _retired_conflict_result("reissue", "retired_host_only_absent_from_base", retired_absent, (), other)


def _retired_conflict_trusted_dir(path: Path) -> bool:
	return not path.is_symlink() and path.is_dir()


def _retired_conflict_read_lines(path: str) -> list[str] | None:
	try:
		return Path(path).read_text(encoding="utf-8").splitlines()
	except (OSError, UnicodeDecodeError):
		return None


def cmd_retired_conflict_check(args: argparse.Namespace) -> int:
	"""Print the classifier decision as JSON; always exits 0."""

	def _emit(result: dict[str, Any]) -> int:
		print(json.dumps(result, sort_keys=True))
		return 0

	support = Path(args.support_dir)
	templates = support / "workflow-templates"
	manifest = templates / "retired_files.txt"
	scripts_dir = support / "scripts"
	module_path = scripts_dir / "review_untrusted_workspace.py"
	try:
		if not (_retired_conflict_trusted_dir(support) and _retired_conflict_trusted_dir(templates) and _retired_conflict_trusted_dir(scripts_dir)):
			return _emit(_retired_conflict_result("unavailable", "support_untrusted"))
		if manifest.is_symlink() or not manifest.is_file() or module_path.is_symlink() or not module_path.is_file():
			return _emit(_retired_conflict_result("unavailable", "support_untrusted"))
		manifest_text = manifest.read_text(encoding="utf-8")
	except (OSError, UnicodeDecodeError):
		return _emit(_retired_conflict_result("unavailable", "support_untrusted"))
	try:
		import importlib.util

		spec = importlib.util.spec_from_file_location("_retired_conflict_review_untrusted_workspace", module_path)
		if spec is None or spec.loader is None:
			raise ImportError("no loader")
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		policy = getattr(module, "allowed")
		if not callable(policy):
			raise ImportError("allowed not callable")
	except Exception:  # noqa: BLE001 - any import failure fails closed
		return _emit(_retired_conflict_result("unavailable", "policy_unavailable"))
	conflict_lines = _retired_conflict_read_lines(args.conflict_paths_file)
	base_lines = _retired_conflict_read_lines(args.base_present_file)
	if conflict_lines is None or base_lines is None:
		return _emit(_retired_conflict_result("unavailable", "input_unreadable"))
	return _emit(classify_retired_host_only_conflicts(conflict_lines, manifest_text, base_lines, policy))


# ---------------------------------------------------------------------------
# Unrouted replies on blocked issues (issue #6630)
# ---------------------------------------------------------------------------
# The poller's sweep-only tick flags an open ai:blocked issue whose newest
# trusted human comment never resumed the pipeline: a /reclarify the intake
# skipped, a resume command (/answer, /approved) whose run never moved the
# issue on, or an answer posted without any command. Classification goes by
# comment content, never by login: automation and the operator can share the
# GH_PAT account. Issue #11041: a resume command gets reason command_unrouted
# and its `command` field names it, so the poller's advice names the command it
# saw; the poller also skips an issue whose `[issue:<n>]` run is still queued.

UNROUTED_TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
UNROUTED_ROUTED_LABELS = frozenset({"ai:clarification", "ai:planning", "ai:awaiting-approval", "ai:implementing"})
UNROUTED_BLOCK_LABEL = "ai:blocked"
_UNROUTED_AUTOMATION_MARKER_RE = re.compile(r"<!--\s*(?:ai:|ai_|orchestrator_)", re.IGNORECASE)
# Other pipeline markers: helpers post comments under their own names
# (tg_cleanup / tg_phase from tg_helpers.sh, workflow-failure-heal:occurrence,
# ...) and versioned NAME_V1 blocks. These are never a human reply, but unlike
# the markers above they do not show that a reply was handled, so they only
# disqualify the comment as the human candidate. Missing them let a bare
# `<!-- tg_cleanup:N -->`, posted a second after the block, pass as a human
# reply and page the operator.
_UNROUTED_PIPELINE_MARKER_RE = re.compile(
	r"<!--\s*(?:ai-|tg_cleanup:|tg_phase:|gh_rl_ts:|status:"
	r"|workflow-failure-heal:|check-failure-triage:|claude-branch-review:"
	r"|review-autofix-failure|security-pass-|re-security-pass-dedup|revalidate-dedup"
	r"|merge-train|validation-failure-fingerprint|force-merge-bypass"
	r"|[a-z][a-z0-9_]*_v[0-9]+\b)",
	re.IGNORECASE,
)
# The attribution footer every Claude Code session puts on its GitHub posts.
# Those sessions post under the owner's account, so author and association
# look human. A footer comment is a status note, not an answer (#8287: a
# "fixed in #8309, close once it merges" note was flagged and told the
# operator to /reclarify). One that opens with a slash command still counts,
# so a session's own unrouted command stays visible.
_UNROUTED_CLAUDE_CODE_FOOTER_RE = re.compile(
	r"Generated (?:by|with) \[Claude Code\]\(https://claude\.(?:ai|com)/[^)\s]*\)",
	re.IGNORECASE,
)
# A reply has visible text; a body that is only HTML comments is bookkeeping.
_UNROUTED_HTML_COMMENT_RE = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)
# Openings of automation comments that predate their markers (or never carry
# one). Lower-case; compared against the left-stripped, lower-cased body.
_UNROUTED_AUTOMATION_PREFIXES = (
	"/answer [auto-",
	"/reclarify [auto-",
	"/approved [auto-",
	"clarification blocked:",
	"planning blocked:",
	"implementation blocked:",
	"autonomous resolution not possible",
	"clarification loop guard escalation",
	"clarification required",
	"implementation plan",
	"the task appears clear.",
	"ai clarification workflow",
	"ai planning workflow",
	"ai implementation workflow",
)
# Openings of the unblock judge's unmarked status notes
# (scripts/unblock_actions.py). They are posted under the owner's account a
# second after the judge's verdict comment, so they look like a human reply to
# the block (fun-token-multi-chain#821: the "belongs in the harness" note paged
# the operator twice). They only disqualify the comment as the human
# candidate; they do not show that an earlier reply was handled.
_UNROUTED_PIPELINE_PREFIXES = (
	"the unblock judge found this work belongs in",
	"the unblock judge has no verdicts left",
	"next attempt, per the unblock judge:",
	"unblock judge could not act on",
	# The bare "this ... stays open" openings are common prose, so these keep
	# the judge-specific words that follow them.
	"this security finding stays open: its finding marker",
	"this security finding stays open; it is tracked here until",
	"this security finding stays open and blocked: the unblock judge",
	"this pull request stays open: its linked issue's security finding marker",
	"superseded: owning pr #",
)


def is_reclarify_command_body(body: Any) -> bool:
	"""Mirror clarify.yml's jobs.clarify.if: /reclarify on the first line, or on
	a later line of a comment with no automation marker and no plan trailer.
	Case-insensitive like GitHub's startsWith/contains."""
	text = (body if isinstance(body, str) else "").lower()
	if text.startswith("/reclarify"):
		return True
	return (
		"\n/reclarify" in ("\n" + text)
		and "<!-- ai:" not in text
		and "to restart clarification reply:" not in text
	)


# Resume commands the pipeline accepts on a blocked issue (issue #11041).
# Lower-case; matched at the very start of the body like the wrappers'
# startsWith(github.event.comment.body, '/answer') (case-insensitive there
# too). The `/answer [auto-` and `/approved [auto-` automation openings are
# excluded earlier as non-human, so they never reach this check.
UNROUTED_RESUME_COMMANDS = ("/answer", "/approved")


def _unrouted_resume_command(body: Any) -> str:
	"""Return the resume command the body starts with, or ""."""
	text = (body if isinstance(body, str) else "").lower()
	for command in UNROUTED_RESUME_COMMANDS:
		if text.startswith(command):
			return command
	return ""


def _is_unrouted_automation_body(body: Any) -> bool:
	text = body if isinstance(body, str) else ""
	if _UNROUTED_AUTOMATION_MARKER_RE.search(text):
		return True
	return text.lstrip().lower().startswith(_UNROUTED_AUTOMATION_PREFIXES)


def _is_unrouted_non_human_body(body: Any, *, footer_is_status: bool = True) -> bool:
	# footer_is_status=False (issue #11016, plan late-comment guard) counts a
	# Claude Code footer comment as a human note; the default keeps the
	# unrouted-reply behaviour (#8287) unchanged.
	if _is_unrouted_automation_body(body):
		return True
	text = body if isinstance(body, str) else ""
	if _UNROUTED_PIPELINE_MARKER_RE.search(text):
		return True
	if text.lstrip().lower().startswith(_UNROUTED_PIPELINE_PREFIXES):
		return True
	if (footer_is_status and _UNROUTED_CLAUDE_CODE_FOOTER_RE.search(text) and not text.lstrip().startswith("/")
			and not is_reclarify_command_body(text)):
		return True
	return not _UNROUTED_HTML_COMMENT_RE.sub("", text).strip()


def _parse_github_ts(value: Any) -> datetime | None:
	if not isinstance(value, str) or not value:
		return None
	try:
		parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError:
		return None
	if parsed.tzinfo is None:
		parsed = parsed.replace(tzinfo=timezone.utc)
	return parsed.astimezone(timezone.utc)


def _nodes(container: Any) -> list:
	if isinstance(container, dict):
		nodes = container.get("nodes")
		return [node for node in nodes if isinstance(node, dict)] if isinstance(nodes, list) else []
	if isinstance(container, list):
		return [node for node in container if isinstance(node, dict)]
	return []


def classify_unrouted_blocked_issues(
	details: Any,
	now: datetime,
	grace_minutes: int = 15,
	max_age_hours: int = 168,
) -> list[dict[str, Any]]:
	"""Return the blocked issues whose newest trusted human comment was never routed.

	`details` maps (or lists) GraphQL issue objects carrying `number`,
	`labels.nodes[].name`, `comments.nodes[]` (databaseId, body, createdAt,
	authorAssociation, author{login,__typename}) and `timelineItems.nodes[]`
	LabeledEvents (createdAt, label{name}). Pure: no I/O.
	"""
	if now.tzinfo is None:
		now = now.replace(tzinfo=timezone.utc)
	grace_seconds = max(0, int(grace_minutes)) * 60
	max_age_seconds = max(1, int(max_age_hours)) * 3600
	issues = list(details.values()) if isinstance(details, dict) else details if isinstance(details, list) else []
	flagged: list[dict[str, Any]] = []
	for issue in issues:
		if not isinstance(issue, dict):
			continue
		number = issue.get("number")
		if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
			continue
		labels = {node.get("name") for node in _nodes(issue.get("labels"))}
		if UNROUTED_BLOCK_LABEL not in labels:
			continue
		comments = []
		for comment in _nodes(issue.get("comments")):
			created = _parse_github_ts(comment.get("createdAt"))
			if created is not None:
				comments.append((created, comment))
		comments.sort(key=lambda item: item[0])
		human = None
		for created, comment in comments:
			author = comment.get("author") if isinstance(comment.get("author"), dict) else {}
			if (
				comment.get("authorAssociation") in UNROUTED_TRUSTED_ASSOCIATIONS
				and author.get("__typename") == "User"
				and not _is_unrouted_non_human_body(comment.get("body"))
			):
				human = (created, comment)
		if human is None:
			continue
		human_ts, human_comment = human
		comment_id = human_comment.get("databaseId")
		if not isinstance(comment_id, int) or isinstance(comment_id, bool) or comment_id <= 0:
			continue
		age_seconds = (now - human_ts).total_seconds()
		if age_seconds < grace_seconds or age_seconds > max_age_seconds:
			continue
		# Any later automation comment (clarify output, a replay, or this
		# detector's own marker) means the reply was handled or already flagged.
		if any(created > human_ts and _is_unrouted_automation_body(comment.get("body")) for created, comment in comments):
			continue
		label_events = []
		for event in _nodes(issue.get("timelineItems")):
			label = event.get("label") if isinstance(event.get("label"), dict) else {}
			created = _parse_github_ts(event.get("createdAt"))
			if created is not None:
				label_events.append((created, label.get("name")))
		# The reply must answer the current block, not precede it.
		blocked_at = [created for created, name in label_events if name == UNROUTED_BLOCK_LABEL]
		if blocked_at and human_ts <= max(blocked_at):
			continue
		if any(created > human_ts and name in UNROUTED_ROUTED_LABELS for created, name in label_events):
			continue
		human_body = human_comment.get("body")
		# `command` is never empty ("none" without a command): the poller
		# reads the fields as TSV, where an empty field would shift the next.
		# A leading resume command wins over a later-line /reclarify, so the
		# advice names the command the reply starts with.
		command = _unrouted_resume_command(human_body)
		if command:
			reason = "command_unrouted"
		elif is_reclarify_command_body(human_body):
			reason, command = "command_unrouted", "/reclarify"
		else:
			reason, command = "no_command", "none"
		flagged.append({
			"issue": number,
			"comment_id": comment_id,
			"reason": reason,
			"age_minutes": int(age_seconds // 60),
			"command": command,
			"created_at": human_ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
		})
	flagged.sort(key=lambda item: item["issue"])
	return flagged


def cmd_unrouted_blocked_comments(args: argparse.Namespace) -> int:
	details = json.loads(sys.stdin.read() or "{}")
	now = _parse_github_ts(args.now) if args.now else datetime.now(timezone.utc)
	if now is None:
		raise ValueError(f"invalid --now timestamp: {args.now!r}")
	print(json.dumps(classify_unrouted_blocked_issues(details, now, args.grace_minutes, args.max_age_hours)))
	return 0


# ---------------------------------------------------------------------------
# Plan late-comment guard (issue #11016)
# ---------------------------------------------------------------------------
# A plan run reads the issue comments once ("Fetch issue comments" in
# plan.yml). A trusted human comment posted after that read never reached the
# plan, so plan.yml's auto-approval replans instead of approving, and
# implement.yml shows such comments ahead of the plan. Classification reuses
# the unrouted-reply rules above: pipeline comments share the owner's account
# (GH_PAT), so only content tells them apart.

PLAN_LATE_COMMENTS_SCHEMA = "plan_late_comments.v1"
PLAN_LATE_COMMENT_REPLAN_MARKER = "<!-- ai:plan-late-comment-replan:v1 "
# A pipeline command on the first non-whitespace text is never a late design
# note. Only the slash commands the pipelines recognise count, so an owner note
# that opens with a path ("/api/v2/scores ...") is still a design note.
_PLAN_LATE_COMMAND_RE = re.compile(
	r"\A\s*/(?:answer|approved|reclarify|clarify-now|re-security-pass|security-pass-waive)(?![A-Za-z0-9_-])",
	re.IGNORECASE,
)


def _plan_late_comment_id(comment: dict) -> int | None:
	comment_id = comment.get("id")
	if isinstance(comment_id, bool) or not isinstance(comment_id, int) or comment_id <= 0:
		return None
	return comment_id


def _plan_late_trusted_user(comment: dict) -> bool:
	user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
	return user.get("type") == "User" and comment.get("author_association") in UNROUTED_TRUSTED_ASSOCIATIONS


def plan_late_human_comments(
	comments: Any,
	*,
	snapshot_ids: Any = None,
	after: datetime | None = None,
) -> list[dict[str, Any]]:
	"""Return the trusted human comments a plan run did not see, oldest first.

	`comments` is a REST issue-comment array (id, body, created_at,
	author_association, user{login,type}). With `snapshot_ids` a comment is
	late when its id is not in that set; otherwise when its created_at is
	after `after`. Pure: no I/O.
	"""
	if snapshot_ids is None and after is None:
		raise ValueError("plan_late_human_comments needs snapshot_ids or after")
	if after is not None and after.tzinfo is None:
		after = after.replace(tzinfo=timezone.utc)
	known = None if snapshot_ids is None else set(snapshot_ids)
	late: list[tuple[datetime, int, dict[str, Any]]] = []
	floor = datetime.min.replace(tzinfo=timezone.utc)
	for comment in comments if isinstance(comments, list) else []:
		if not isinstance(comment, dict):
			continue
		comment_id = _plan_late_comment_id(comment)
		if comment_id is None or not _plan_late_trusted_user(comment):
			continue
		body = comment.get("body") if isinstance(comment.get("body"), str) else ""
		# A later-line /reclarify restarts clarification through clarify.yml
		# (is_reclarify_command_body mirrors its trigger), so it never replans.
		if (_PLAN_LATE_COMMAND_RE.match(body) or is_reclarify_command_body(body)
				or _is_unrouted_non_human_body(body, footer_is_status=False)):
			continue
		created = _parse_github_ts(comment.get("created_at"))
		if known is not None:
			if comment_id in known:
				continue
		elif created is None or created <= after:
			continue
		late.append((created or floor, comment_id, comment))
	late.sort(key=lambda item: (item[0], item[1]))
	return [comment for _created, _id, comment in late]


def count_late_comment_replans(comments: Any) -> int:
	"""Count trusted comments carrying the late-comment replan marker."""
	count = 0
	for comment in comments if isinstance(comments, list) else []:
		if not isinstance(comment, dict) or not _plan_late_trusted_user(comment):
			continue
		body = comment.get("body") if isinstance(comment.get("body"), str) else ""
		if PLAN_LATE_COMMENT_REPLAN_MARKER in body:
			count += 1
	return count


def _plan_late_load_comment_array(text: str, source: str) -> list:
	try:
		data = json.loads(text)
	except json.JSONDecodeError as exc:
		raise ValueError(f"{source} is not JSON: {exc}") from exc
	if not isinstance(data, list):
		raise ValueError(f"{source} is not a JSON array")
	# A --paginate listing that was not joined is one array per page.
	flat: list = []
	for item in data:
		if isinstance(item, list):
			flat.extend(item)
		else:
			flat.append(item)
	return flat


def cmd_plan_late_comments(args: argparse.Namespace) -> int:
	comments = _plan_late_load_comment_array(sys.stdin.read(), "stdin")
	snapshot_ids = None
	after = None
	if args.snapshot_comments:
		try:
			snapshot_text = Path(args.snapshot_comments).read_text(encoding="utf-8")
		except (OSError, UnicodeDecodeError) as exc:
			raise ValueError(f"cannot read --snapshot-comments: {exc}") from exc
		snapshot = _plan_late_load_comment_array(snapshot_text, "--snapshot-comments")
		snapshot_ids = {
			comment_id
			for comment_id in (_plan_late_comment_id(item) for item in snapshot if isinstance(item, dict))
			if comment_id is not None
		}
	else:
		after = _parse_github_ts(args.after)
		if after is None:
			raise ValueError(f"invalid --after timestamp: {args.after!r}")
	late = plan_late_human_comments(comments, snapshot_ids=snapshot_ids, after=after)
	result = {
		"schema": PLAN_LATE_COMMENTS_SCHEMA,
		"late_count": len(late),
		"prior_replans": count_late_comment_replans(comments),
		"late": [
			{
				"id": comment.get("id"),
				"login": (comment.get("user") or {}).get("login") if isinstance(comment.get("user"), dict) else None,
				"created_at": comment.get("created_at"),
				"body": comment.get("body") if isinstance(comment.get("body"), str) else "",
			}
			for comment in late
		],
	}
	print(json.dumps(result))
	return 0


# ---------------------------------------------------------------------------
# Owner-only approval (issue #11770).
#
# implement.yml calls ``owner-approval-check`` for an issue labelled
# ai:owner-approval-required. Pipeline comments posted with GH_PAT carry the
# owner's login and the OWNER association, so automation is recognised only
# by its markers, ``[auto-`` openings and the poller's ``_Orchestrator`` /
# ``_Standalone stall recovery`` footer lines. A bare ``/approved`` with none
# of those, posted under the owner's account (a helper, a Claude Code session,
# anyone holding the PAT), cannot be told apart from the owner typing it.

# IGNORECASE: implement.yml's startsWith trigger ignores letter case.
_OWNER_APPROVAL_COMMAND_RE = re.compile(r"\A/approved(?:\s|$)", re.IGNORECASE)
_OWNER_APPROVAL_AUTOMATION_LINE_RE = re.compile(
	r"^_(?:Orchestrator\b|Standalone stall recovery\b)", re.MULTILINE
)
_OWNER_APPROVAL_PLAN_MARKER = "<!-- ai:plan-proposal:v1 -->"


def is_owner_typed_approval(comment: Any) -> bool:
	"""True when *comment* is an ``/approved`` the repository owner typed.

	Requires a User author with association OWNER, a body that starts with
	``/approved`` (like implement.yml's startsWith), no automation marker or
	opening (_is_unrouted_non_human_body with footer_is_status=False, so a
	Claude Code attribution footer alone does not disqualify it), and no
	poller footer line. Pure: no I/O.
	"""
	if not isinstance(comment, dict):
		return False
	user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
	if user.get("type") != "User" or comment.get("author_association") != "OWNER":
		return False
	body = comment.get("body") if isinstance(comment.get("body"), str) else ""
	if not _OWNER_APPROVAL_COMMAND_RE.match(body):
		return False
	if _is_unrouted_non_human_body(body, footer_is_status=False):
		return False
	if _OWNER_APPROVAL_AUTOMATION_LINE_RE.search(body.replace("\r", "")):
		return False
	return True


def _owner_approval_trusted_plan(comment: dict) -> bool:
	user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
	login = user.get("login") if isinstance(user.get("login"), str) else ""
	trusted = login.endswith("[bot]") or comment.get("author_association") in UNROUTED_TRUSTED_ASSOCIATIONS
	if not trusted:
		return False
	body = comment.get("body") if isinstance(comment.get("body"), str) else ""
	return any(line.strip() == _OWNER_APPROVAL_PLAN_MARKER for line in body.replace("\r", "").split("\n"))


def _owner_approval_event_key(comment: dict) -> tuple:
	created = _parse_github_ts(comment.get("created_at"))
	stamp = created.timestamp() if created is not None else float("-inf")
	comment_id = _plan_late_comment_id(comment) or 0
	return (stamp, comment_id)


def owner_approval_verdict(comments: Any, approval_comment_id: Any) -> dict[str, str]:
	"""Decide whether the ``/approved`` comment *approval_comment_id* may start
	implementation on an ai:owner-approval-required issue. Pure: no I/O.

	allow owner_comment: the triggering comment is owner-typed.
	allow owner_approved_plan: an owner-typed /approved was posted after the
		newest trusted plan comment and no later than the triggering comment
		(a stall retrigger or a dependency resume finishing the owner's
		approval).
	deny  approval_comment_missing | no_plan_comment | automation_approval.
	"""
	items = [item for item in comments if isinstance(item, dict)] if isinstance(comments, list) else []
	try:
		wanted = int(str(approval_comment_id).strip())
	except (TypeError, ValueError):
		wanted = 0
	approval = None
	if wanted > 0:
		for item in items:
			if _plan_late_comment_id(item) == wanted:
				approval = item
				break
	if approval is None:
		return {"decision": "deny", "reason": "approval_comment_missing"}
	if is_owner_typed_approval(approval):
		return {"decision": "allow", "reason": "owner_comment"}
	approval_key = _owner_approval_event_key(approval)
	plans = [item for item in items if _owner_approval_trusted_plan(item) and _owner_approval_event_key(item) < approval_key]
	if not plans:
		return {"decision": "deny", "reason": "no_plan_comment"}
	plan_key = max(_owner_approval_event_key(item) for item in plans)
	for item in items:
		key = _owner_approval_event_key(item)
		if plan_key < key <= approval_key and is_owner_typed_approval(item):
			return {"decision": "allow", "reason": "owner_approved_plan"}
	return {"decision": "deny", "reason": "automation_approval"}


def cmd_owner_approval_check(args: argparse.Namespace) -> int:
	comments = _plan_late_load_comment_array(sys.stdin.read(), "stdin")
	print(json.dumps(owner_approval_verdict(comments, args.comment_id)))
	return 0


# ---------------------------------------------------------------------------
# Pre-push affected-test gate, phase P2 (issue #8189): orchestrator scoping.
#
# ``augment-files-touched`` runs the trusted gate module's ``select
# --paths-file`` on each issue's planned files_touched and appends the
# affected tests and companion registries, so the partition guard and the
# child issue body see them. ``render-expected-files`` renders the advisory
# "Expected files" section of a child issue body. The section is advisory
# only: its heading never contains the allowlist key and its entries are
# backticked bullets, so scripts/files_touched_scope_guard.py still finds no
# allowlist block in it (plan D5, Q18).
# ---------------------------------------------------------------------------

PREPUSH_AUGMENT_MAX_FILES_TOUCHED = 50
PREPUSH_AUGMENT_DEFAULT_TIMEOUT_SECS = 60
# Top-level decomposition key recording the paths augmentation added per
# issue (like partition_serializations, a key the poller does not read).
PREPUSH_AUGMENTED_PATHS_KEY = "prepush_augmented_paths"
_EXPECTED_FILE_FORBIDDEN_RE = re.compile(r"[\s`<>\\\x00-\x1f\x7f-\x9f]")
EXPECTED_FILES_SECTION_HEADER = (
	"**Expected files** (advisory, from the decomposition; includes the tests and\n"
	"registries this change affects. Update them in the same change.)"
)


def _expected_file_entry_ok(path: Any) -> bool:
	"""Return True for a repository-relative path that is safe to render in a code span."""
	if not isinstance(path, str) or not 1 <= len(path) <= 300:
		return False
	if _EXPECTED_FILE_FORBIDDEN_RE.search(path):
		return False
	if path.startswith("/"):
		return False
	parts = path.split("/")
	if any(part == ".." for part in parts):
		return False
	if parts[0].lower() == ".git":
		return False
	return True


def render_expected_files_section(paths: Any) -> str:
	"""Render the advisory "Expected files" section; empty string when nothing is left."""
	if not isinstance(paths, list):
		return ""
	kept: list[str] = []
	seen: set[str] = set()
	for path in paths:
		if not _expected_file_entry_ok(path) or path in seen:
			continue
		seen.add(path)
		kept.append(path)
	if not kept:
		return ""
	return EXPECTED_FILES_SECTION_HEADER + "\n" + "\n".join(f"- `{path}`" for path in kept)


def cmd_render_expected_files(args: argparse.Namespace) -> int:
	"""Print the "Expected files" section for a JSON array of paths; never fails."""
	try:
		source = args.paths_json_file
		if source == "-":
			raw = sys.stdin.read()
		else:
			raw = Path(source).read_text(encoding="utf-8")
		section = render_expected_files_section(json.loads(raw))
		if section:
			sys.stdout.write(section + "\n")
	except Exception:  # noqa: BLE001 - advisory renderer, fail open to no section
		return 0
	return 0


def _prepush_augment_log_id(issue_id: Any) -> str:
	return re.sub(r"[^A-Za-z0-9._-]", "_", str(issue_id))[:80] or "unknown"


def _prepush_augment_log(message: str) -> None:
	print(f"PREPUSH_TEST_GATE phase=augment {message}", file=sys.stderr)


def _prepush_select_planned_paths(
	module: Path,
	repo_root: Path,
	paths: list[str],
	timeout_secs: int,
) -> tuple[list[str] | None, str]:
	"""Run the gate module's ``select --paths-file`` and return its candidate paths.

	Candidates are ``affected_tests[].path`` first, then ``companion_files``,
	in module order, so the 50-entry cap keeps the affected tests. Returns ``(None, reason)`` on any failure.
	"""
	import tempfile

	with tempfile.TemporaryDirectory(prefix="prepush-augment-") as tmp:
		paths_file = Path(tmp) / "paths.txt"
		out_file = Path(tmp) / "select.json"
		lines = [p for p in paths if "\n" not in p and "\r" not in p]
		paths_file.write_text("".join(f"{p}\n" for p in lines), encoding="utf-8")
		env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG") if key in os.environ}
		env["PYTHONDONTWRITEBYTECODE"] = "1"
		cmd = [
			sys.executable, "-I", "-B", str(module), "select",
			"--repo-root", str(repo_root),
			"--paths-file", str(paths_file),
			"--out", str(out_file),
		]
		try:
			proc = subprocess.run(
				cmd,
				cwd=str(repo_root),
				env=env,
				stdin=subprocess.DEVNULL,
				capture_output=True,
				timeout=timeout_secs,
				check=False,
			)
		except subprocess.TimeoutExpired:
			return None, "timeout"
		except OSError:
			return None, "module_error"
		if proc.returncode != 0:
			return None, "module_failed"
		if not out_file.is_file():
			return None, "output_missing"
		try:
			payload = json.loads(out_file.read_text(encoding="utf-8"))
		except (OSError, ValueError):
			return None, "malformed_json"
	if not isinstance(payload, dict):
		return None, "malformed_json"
	# The module always emits both keys; a response missing one is incomplete.
	if "companion_files" not in payload or "affected_tests" not in payload:
		return None, "malformed_json"
	companions = payload.get("companion_files", [])
	affected = payload.get("affected_tests", [])
	if not isinstance(companions, list) or not isinstance(affected, list):
		return None, "malformed_json"
	candidates: list[str] = []
	for entry in affected:
		if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
			return None, "malformed_json"
		candidates.append(entry["path"])
	for entry in companions:
		if not isinstance(entry, str):
			return None, "malformed_json"
		candidates.append(entry)
	return candidates, ""


def _prepush_write_json_atomic(path: Path, data: Any) -> None:
	import tempfile

	fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
	try:
		with os.fdopen(fd, "w", encoding="utf-8") as handle:
			json.dump(data, handle, ensure_ascii=True, indent=2)
			handle.flush()
			os.fsync(handle.fileno())
		os.chmod(tmp_name, 0o644)
		os.replace(tmp_name, str(path))
	except BaseException:
		try:
			os.unlink(tmp_name)
		except OSError:
			pass
		raise


def augment_files_touched(
	data: dict[str, Any],
	module: Path,
	repo_root: Path,
	timeout_secs: int = PREPUSH_AUGMENT_DEFAULT_TIMEOUT_SECS,
) -> dict[str, int]:
	"""Append affected tests and companions to each issue's files_touched, in place.

	``data`` must already have passed ``validate_decomposition``. An issue with
	an empty files_touched list stays empty. Never exceeds
	PREPUSH_AUGMENT_MAX_FILES_TOUCHED entries per issue.
	"""
	totals = {"issues": 0, "added": 0, "truncated": 0, "skipped": 0}
	# Paths an earlier run added, keyed by issue id. Only the planned paths
	# (files_touched minus these) go to the module, so a second run selects
	# the same candidates, finds them present and adds nothing; feeding the
	# added tests back in would expand the scope transitively.
	recorded_raw = data.get(PREPUSH_AUGMENTED_PATHS_KEY)
	recorded: dict[str, list[str]] = {}
	if isinstance(recorded_raw, dict):
		for key, value in recorded_raw.items():
			if isinstance(key, str) and isinstance(value, list):
				recorded[key] = [v for v in value if isinstance(v, str)]
	recorded_initial = {key: list(value) for key, value in recorded.items()}
	for issue in data.get("issues", []):
		totals["issues"] += 1
		issue_id = str(issue.get("id", ""))
		log_id = _prepush_augment_log_id(issue_id)
		existing = list(issue.get("files_touched", []) or [])
		if not existing:
			# Nothing was planned, so nothing could have been added: drop any
			# model-supplied marker entry instead of writing it back.
			recorded.pop(issue_id, None)
			_prepush_augment_log(f"issue={log_id} added=0 truncated=0")
			continue
		previously_added = set(recorded.get(issue_id, [])) & set(existing)
		planned = [p for p in existing if p not in previously_added]
		# The marker arrives inside model-written JSON, so it is trusted only
		# when it is consistent with what this code would have recorded: some
		# planned path remains, and every recorded path is still selected from
		# the remaining planned paths. Otherwise the whole list is planned.
		marker_ignored = bool(previously_added) and not planned
		candidates: list[str] | None = None
		reason = ""
		if not marker_ignored:
			candidates, reason = _prepush_select_planned_paths(module, repo_root, planned, timeout_secs)
			if candidates is not None and previously_added and not previously_added.issubset(candidates):
				marker_ignored = True
		if marker_ignored:
			_prepush_augment_log(f"issue={log_id} outcome=marker_ignored")
			previously_added = set()
			recorded.pop(issue_id, None)
			planned = list(existing)
			candidates, reason = _prepush_select_planned_paths(module, repo_root, planned, timeout_secs)
		if candidates is None:
			# A timeout is a no-op for this issue only; later issues still run.
			# Restore a marker entry the ignored-marker branch dropped, so a
			# failed selection leaves this issue's marker unchanged.
			if issue_id in recorded_initial:
				recorded[issue_id] = recorded_initial[issue_id]
			totals["skipped"] += 1
			_prepush_augment_log(f"issue={log_id} outcome=skipped reason={reason}")
			continue
		present = set(existing)
		new_paths: list[str] = []
		for candidate in candidates:
			if candidate in present or not _expected_file_entry_ok(candidate):
				continue
			present.add(candidate)
			new_paths.append(candidate)
		room = max(0, PREPUSH_AUGMENT_MAX_FILES_TOUCHED - len(existing))
		added = new_paths[:room]
		truncated = len(new_paths) - len(added)
		if added:
			issue["files_touched"] = existing + added
			recorded[issue_id] = [p for p in existing if p in previously_added] + added
		totals["added"] += len(added)
		totals["truncated"] += truncated
		_prepush_augment_log(f"issue={log_id} added={len(added)} truncated={truncated}")
	# Write the marker back when paths were added, or when dropping ignored or
	# empty-issue entries changed it, so model-supplied junk is not kept.
	# A raw marker the parser had to filter (non-dict, non-list values,
	# non-string entries) is cleaned only when some issue did not fail, so a
	# run where every selection failed leaves the file unchanged.
	marker_malformed = recorded_raw is not None and recorded_raw != recorded_initial
	totals["marker_changed"] = 0
	if (
		totals["added"] > 0
		or recorded != recorded_initial
		or (marker_malformed and totals["skipped"] < totals["issues"])
	):
		totals["marker_changed"] = 1
		if recorded:
			data[PREPUSH_AUGMENTED_PATHS_KEY] = recorded
		else:
			data.pop(PREPUSH_AUGMENTED_PATHS_KEY, None)
	return totals


def cmd_augment_files_touched(args: argparse.Namespace) -> int:
	"""Fail-open CLI for augment_files_touched; always exits 0."""
	import copy

	summary: dict[str, Any] = {"ok": True, "issues": 0, "added": 0, "truncated": 0, "skipped": 0, "written": False}
	try:
		module = Path(args.gate_module)
		if module.is_symlink() or not module.is_file():
			_prepush_augment_log("outcome=skipped reason=module_absent")
			_print_json(summary)
			return 0
		path = Path(args.decomposition)
		try:
			with path.open("r", encoding="utf-8") as handle:
				raw = json.load(handle)
		except (OSError, ValueError):
			raw = None
		if not isinstance(raw, dict):
			_prepush_augment_log("outcome=skipped reason=decomposition_unreadable")
			_print_json(summary)
			return 0
		try:
			data = validate_decomposition(raw)
		except OrchestrateError:
			_prepush_augment_log("outcome=skipped reason=decomposition_invalid")
			_print_json(summary)
			return 0
		timeout_secs = int(getattr(args, "timeout_secs", PREPUSH_AUGMENT_DEFAULT_TIMEOUT_SECS) or PREPUSH_AUGMENT_DEFAULT_TIMEOUT_SECS)
		timeout_secs = min(300, max(5, timeout_secs))
		repo_root = Path(args.repo_root).resolve()
		totals = augment_files_touched(data, module.resolve(), repo_root, timeout_secs)
		summary.update(totals)
		try:
			validate_decomposition(copy.deepcopy(data))
		except OrchestrateError:
			_prepush_augment_log("outcome=skipped reason=post_validate_failed")
			summary.update({"issues": 0, "added": 0, "truncated": 0, "skipped": 0, "marker_changed": 0})
			_print_json(summary)
			return 0
		if (totals["added"] > 0 or totals.get("marker_changed")) and getattr(args, "write_back", False):
			try:
				_prepush_write_json_atomic(path, data)
				summary["written"] = True
			except OSError:
				_prepush_augment_log("outcome=skipped reason=write_failed")
	except Exception as exc:  # noqa: BLE001 - the augmentation must never fail the step
		_prepush_augment_log(f"outcome=skipped reason=internal_error error={type(exc).__name__}")
	_print_json(summary)
	return 0


# ---------------------------------------------------------------------------
# Issue #11135: plan items closed as not planned or marked superseded.
#
# The project judge compares the plan's wave schedule with the integration
# branch and re-filed items an owner had dropped on purpose (TFMS #6428 and
# #6429). `judge-skip-items` builds the set of items the judge must not report;
# `judge-filter-skipped` drops judge `new_issues` entries that name one of
# them. Both are fail-open: on any error they skip / drop nothing.
# ---------------------------------------------------------------------------
# Plan item ids: every schema-legal id (.github/ai/orchestrate_schema.v1.json
# allows 1-64 chars) is kept, so a short-id item closed as not planned is still
# skipped by its wave issue number.
JUDGE_SKIP_ITEM_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
# Text matching (superseded fallback, finding filter) only for ids of 3+ chars
# that contain a digit or a separator: plain words such as `tests`, `docs` or
# `migration` would match ordinary prose. Such ids still match by marker / #N.
JUDGE_SKIP_TEXT_ID_RE = re.compile(r"^(?=.{3,80}$)(?=.*[0-9._-])[A-Za-z0-9][A-Za-z0-9._-]*$")
# An id that directly follows one of these on its line is named as the
# replacement ("Superseded by p6-new-flow", "scope moves to p7-promo-v2",
# "see p7-promo-v2"), not as the dropped item.
JUDGE_SKIP_REPLACEMENT_CUE_RE = re.compile(
	r"(?:\bby|\bin\s+favou?r\s+of|\breplaced\s+with|->|\u2192"
	r"|\bmove[sd]?\s+(?:in)?to|\b(?:folded|merged|absorbed)\s+into|\bnow\s+(?:part\s+of|in)"
	r"|\bcontinues?\s+(?:in|as)|\breplacement(?:\s+is)?:?"
	# A negated "do not use <id>" / "never see <id>" names the dropped item.
	r"|(?<!not\s)(?<!n't\s)(?<!n\u2019t\s)(?<!never\s)\b(?:see|use))[\s`*_\"'(\[]*$",
	re.IGNORECASE,
)
# A nested subsection of a superseded section whose own heading or first
# non-empty line says it is kept ("### Phase 5c (kept)") is left out of it.
# A bare imperative "keep" is not a marker ("Keep the old table for audit").
JUDGE_SKIP_KEPT_RE = re.compile(
	r"\b(?:kept|retained|unaffected|not\s+superseded"
	r"|still\s+(?:planned|live|in\s+scope)|remains?\s+(?:planned|live|in\s+scope))\b",
	re.IGNORECASE,
)
# Negated forms ("(not kept)", "no longer retained", "won't be kept", "not
# going to be kept") are removed before JUDGE_SKIP_KEPT_RE is applied, so they
# stay superseded.
JUDGE_SKIP_KEPT_NEGATED_RE = re.compile(
	r"(?:\bnot|\bno\s+longer|\bnever|n't|n\u2019t)\s+(?:(?:going|planned|meant|expected)\s+to\s+)?"
	r"(?:be(?:ing)?\s+|been\s+)?(?:kept|retained)\b",
	re.IGNORECASE,
)
# A finding whose TITLE names a skipped item is a re-filing when the title asks
# for the work ("Implement p5a-promo-bandit", "Add promo bandit (#11)"), unless
# the title is about cleaning up the item's leftovers (JUDGE_SKIP_TITLE_CLEANUP_CUE_RE).
JUDGE_SKIP_TITLE_DELIVERY_CUE_RE = re.compile(
	r"\b(?:implement(?:s|ed|ing|ation)?|deliver(?:s|ed|y|ing)?|ship(?:s|ped|ping)?|build(?:s|ing)?"
	r"|add(?:s|ed|ing)?|complete[sd]?|completing|finish(?:es|ed|ing)?|restore[sd]?|restoring)\b",
	re.IGNORECASE,
)
JUDGE_SKIP_TITLE_CLEANUP_CUE_RE = re.compile(
	r"\b(?:remove[sd]?|removing|removal|delete[sd]?|deleting|drop(?:s|ped|ping)?|clean(?:s|ed|ing|up)?"
	r"|revert(?:s|ed|ing)?|dead|leftovers?|unused|regressions?|stale)\b",
	re.IGNORECASE,
)
# A title that reports a defect ("CI build fails on <id> stub", "Add a guard
# to keep <id> disabled", "Fix crash in handler shipped by #11") is not a
# re-filing even when it carries a delivery verb: the filter keeps it.
JUDGE_SKIP_TITLE_DEFECT_CUE_RE = re.compile(
	r"\b(?:fix(?:es|ed|ing)?|fail(?:s|ed|ing|ures?)?|broken|break(?:s|ing|age)?|bugs?|buggy|errors?"
	r"|crash(?:es|ed|ing)?|guard(?:s|ed|ing)?|disabl(?:e|es|ed|ing)|exceptions?|panics?)\b",
	re.IGNORECASE,
)
# An id directly followed by "instead" ("use p7-promo-v2 instead") is the
# replacement too.
JUDGE_SKIP_REPLACEMENT_TRAIL_RE = re.compile(r"^[\s`*_\"')\]]*instead\b", re.IGNORECASE)
# A judge finding whose body (not title) names a skipped item is dropped only
# when it also reads as a re-delivery request; a finding that merely cites the
# item for context (cleanup of its leftovers, an unrelated bug) is kept.
JUDGE_SKIP_REDELIVERY_CUE_RE = re.compile(
	r"re-?deliver|\bundelivered\b|\bnever\s+(?:been\s+)?(?:delivered|implemented|shipped)"
	r"|\bnot\s+(?:been\s+|yet\s+)?(?:delivered|implemented|shipped)\b|\bnone\s+of\s+(?:its|the(?:ir)?)\s+code"
	r"|(?:missing|absent)\s+from\s+the\s+integration\s+branch|\bnot\s+(?:present\s+)?on\s+the\s+integration\s+branch"
	r"|\bscheduled\s+(?:as|in|for)\s+wave|\bre-?implement",
	re.IGNORECASE,
)
JUDGE_SKIP_GIT_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
JUDGE_SKIP_FINDING_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
JUDGE_SKIP_MARKER_RE = re.compile(
	r"<!--\s*orchestrator-item:\s*id=([A-Za-z0-9._-]+)\s+status=(superseded|do-not-implement)\s*-->",
	re.IGNORECASE,
)
JUDGE_SKIP_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
JUDGE_SKIP_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
JUDGE_SKIP_LEAD_STRIP_RE = re.compile(r"^[#>*_\s]+")
JUDGE_SKIP_SUPERSEDED_RE = re.compile(r"^(?:superseded|do not implement)", re.IGNORECASE)
JUDGE_SKIP_PATH_LINE_RE = re.compile(r"^\s*(?:[-*]\s+)?path\s*:\s*(.+?)\s*$", re.IGNORECASE)
# Same plan-path rule as scripts/orchestrate_plan_reference.py (#10461).
JUDGE_SKIP_PLAN_PATH_RE = re.compile(r"^docs/[A-Za-z0-9._/-]+\.md$")
JUDGE_SKIP_MAX_PLAN_DOCS = 3
JUDGE_SKIP_MAX_DOC_BYTES = 200 * 1024
JUDGE_SKIP_REASON_NOT_PLANNED = "closed_not_planned"
JUDGE_SKIP_REASON_SUPERSEDED = "superseded"


def _judge_skip_log(message: str) -> None:
	print(f"JUDGE_SKIP_NOT_PLANNED_LOOKUP {message}", file=sys.stderr)


def _judge_skip_token_re(item_id: str) -> re.Pattern[str]:
	return re.compile(r"(?<![A-Za-z0-9_-])" + re.escape(item_id) + r"(?![A-Za-z0-9_-])", re.IGNORECASE)


def _judge_skip_issue_number(value: Any) -> int | None:
	if isinstance(value, bool):
		return None
	if isinstance(value, int) and value > 0:
		return value
	if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,9}", value.strip()):
		return int(value.strip())
	return None


def judge_skip_known_items(state: Any) -> dict[str, int | None]:
	"""Map every valid plan item id to its wave issue number (or None)."""
	known: dict[str, int | None] = {}
	if not isinstance(state, dict):
		return known
	waves = state.get("waves")
	for wave in waves if isinstance(waves, list) else []:
		issues = wave.get("issues") if isinstance(wave, dict) else None
		for issue in issues if isinstance(issues, list) else []:
			if not isinstance(issue, dict):
				continue
			item_id = issue.get("id")
			if not isinstance(item_id, str) or not JUDGE_SKIP_ITEM_ID_RE.match(item_id):
				continue
			number = _judge_skip_issue_number(issue.get("github_issue"))
			if known.get(item_id) is None:
				known[item_id] = number
	pending = state.get("pending_issue_defs")
	for item_id in pending.keys() if isinstance(pending, dict) else []:
		if isinstance(item_id, str) and JUDGE_SKIP_ITEM_ID_RE.match(item_id) and item_id not in known:
			known[item_id] = None
	return known


def _judge_skip_unfenced_lines(text: str) -> list[str]:
	"""Drop fenced code blocks (``` / ~~~) so documented examples never count."""
	lines: list[str] = []
	fence: str | None = None
	for line in text.splitlines():
		match = JUDGE_SKIP_FENCE_RE.match(line)
		if fence is not None:
			if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence):
				fence = None
			continue
		if match:
			fence = match.group(1)
			continue
		lines.append(line)
	return lines


def _judge_skip_named_as_dropped(item_id: str, section: str) -> bool:
	"""True when the section names item_id other than as a replacement."""
	for match in _judge_skip_token_re(item_id).finditer(section):
		line_start = section.rfind("\n", 0, match.start()) + 1
		if JUDGE_SKIP_REPLACEMENT_CUE_RE.search(section[line_start:match.start()]):
			continue
		if JUDGE_SKIP_REPLACEMENT_TRAIL_RE.match(section[match.end():]):
			continue
		return True
	return False


def _judge_skip_is_kept_text(text: str) -> bool:
	return bool(JUDGE_SKIP_KEPT_RE.search(JUDGE_SKIP_KEPT_NEGATED_RE.sub(" ", text or "")))


def _judge_skip_is_superseded_text(text: str) -> bool:
	return bool(JUDGE_SKIP_SUPERSEDED_RE.match(JUDGE_SKIP_LEAD_STRIP_RE.sub("", text or "")))


def judge_skip_superseded_ids(text: str, known_ids: list[str]) -> set[str]:
	"""Return the known ids a plan doc marks superseded / do-not-implement.

	A structured `<!-- orchestrator-item: id=<id> status=superseded|do-not-implement -->`
	marker applies to its id. Fallback: a section (heading through the next
	heading of the same or higher level, so its nested subsections count)
	whose heading text or first non-empty line starts with "Superseded" /
	"Do not implement" applies to every known id the section names as a whole
	token, except an id named as the replacement ("by <id>", "in favour of
	<id>", "moves to <id>", "<id> instead") and ids too generic for text
	matching (JUDGE_SKIP_TEXT_ID_RE). A nested subsection whose own heading or
	first non-empty line says it is kept (JUDGE_SKIP_KEPT_RE, for example
	"### Phase 5c (kept)"; not when negated, "(not kept)") is left out of the
	superseded section. In a document with a single level-1 heading (its
	title), that heading's first-body-line cue covers only its own text up to
	the next heading, not the whole document.
	Fenced code is ignored.
	"""
	found: set[str] = set()
	if not isinstance(text, str) or not text or not known_ids:
		return found
	lower_known = {item_id.lower(): item_id for item_id in known_ids}
	lines = _judge_skip_unfenced_lines(text)
	for match in JUDGE_SKIP_MARKER_RE.finditer("\n".join(lines)):
		item_id = lower_known.get(match.group(1).lower())
		if item_id is not None:
			found.add(item_id)
	headings: list[tuple[int, int, str]] = []
	for index, line in enumerate(lines):
		match = JUDGE_SKIP_HEADING_RE.match(line)
		if match:
			heading_text = re.sub(r"[ \t]+#+[ \t]*$", "", match.group(2) or "").strip()
			headings.append((index, len(match.group(1)), heading_text))
	def _section_end(pos: int) -> int:
		# Next heading of the same or higher level (nested subsections included).
		for next_start, next_level, _ in headings[pos + 1:]:
			if next_level <= headings[pos][1]:
				return next_start
		return len(lines)

	def _first_body_line(pos: int) -> str:
		own_end = headings[pos + 1][0] if pos + 1 < len(headings) else len(lines)
		for line in lines[headings[pos][0] + 1:own_end]:
			if line.strip():
				return line
		return ""

	single_h1 = sum(1 for _, level, _ in headings if level == 1) == 1
	for pos, (start, _level, heading_text) in enumerate(headings):
		heading_cue = _judge_skip_is_superseded_text(heading_text)
		if not heading_cue and not _judge_skip_is_superseded_text(_first_body_line(pos)):
			continue
		end = _section_end(pos)
		if not heading_cue and headings[pos][1] == 1 and single_h1:
			# A document title's intro line ("Superseded sections are marked
			# inline below.") reaches only up to the next heading, not the
			# whole document; a "# Superseded: ..." title itself still does.
			# A doc with several H1s uses them for phases: a phase's first-line
			# cue still covers its nested "##" sub-phases.
			end = headings[pos + 1][0] if pos + 1 < len(headings) else len(lines)
		included = [True] * (end - start)
		for sub_pos in range(pos + 1, len(headings)):
			sub_start = headings[sub_pos][0]
			if sub_start >= end:
				break
			sub_heading = headings[sub_pos][2]
			if _judge_skip_is_kept_text(sub_heading) or _judge_skip_is_kept_text(_first_body_line(sub_pos)):
				for index in range(sub_start, min(_section_end(sub_pos), end)):
					included[index - start] = False
		section = "\n".join(line for offset, line in enumerate(lines[start:end]) if included[offset])
		for item_id in known_ids:
			if JUDGE_SKIP_TEXT_ID_RE.match(item_id) and _judge_skip_named_as_dropped(item_id, section):
				found.add(item_id)
	return found


def _judge_skip_read_plan_doc(checkout: str, path: str) -> tuple[str | None, str]:
	"""Read <checkout>/<path>: regular, non-symlink file of at most 200 KiB."""
	if (
		not JUDGE_SKIP_PLAN_PATH_RE.match(path)
		or "//" in path
		or any(segment in ("", ".", "..") for segment in path.split("/"))
	):
		return None, "invalid_path"
	try:
		root = os.path.realpath(checkout)
		target = os.path.join(root, path)
		real = os.path.realpath(target)
	except (OSError, ValueError):
		return None, "missing"
	if real != os.path.normpath(target) or not real.startswith(root + os.sep):
		return None, "symlink"
	if not os.path.isfile(real):
		return None, "missing"
	try:
		if os.path.getsize(real) > JUDGE_SKIP_MAX_DOC_BYTES:
			return None, "too_large"
		with open(real, "rb") as handle:
			data = handle.read(JUDGE_SKIP_MAX_DOC_BYTES + 1)
	except OSError:
		return None, "read_failed"
	if len(data) > JUDGE_SKIP_MAX_DOC_BYTES:
		return None, "too_large"
	return data.decode("utf-8", errors="replace"), ""


def _judge_skip_read_plan_doc_at_ref(checkout: str, ref: str, path: str) -> tuple[str | None, str]:
	"""Read <path> at git <ref> in <checkout>: a regular blob of at most 200 KiB.

	Used so superseded markers come from an owner-controlled ref (the default
	branch), never from the integration-branch working tree agent PRs write to.
	"""
	if (
		not JUDGE_SKIP_PLAN_PATH_RE.match(path)
		or "//" in path
		or any(segment in ("", ".", "..") for segment in path.split("/"))
	):
		return None, "invalid_path"
	if not JUDGE_SKIP_GIT_REF_RE.match(ref) or ".." in ref:
		return None, "invalid_ref"
	git_base = ["git", "-C", checkout]
	try:
		listing = subprocess.run(
			git_base + ["ls-tree", "-z", ref, "--", path],
			capture_output=True, timeout=30, check=False,
		)
		if listing.returncode != 0:
			return None, "read_failed"
		entry = listing.stdout.split(b"\0", 1)[0]
		if not entry:
			return None, "missing"
		meta, _, name = entry.partition(b"\t")
		parts = meta.split()
		if name.decode("utf-8", errors="replace") != path or len(parts) != 3:
			return None, "missing"
		mode, obj_type, oid = (part.decode("ascii", errors="replace") for part in parts)
		if mode == "120000":
			return None, "symlink"
		if obj_type != "blob" or not re.fullmatch(r"[0-9a-f]{40,64}", oid):
			return None, "missing"
		size = subprocess.run(
			git_base + ["cat-file", "-s", oid], capture_output=True, timeout=30, check=False,
		)
		size_text = size.stdout.decode("ascii", errors="replace").strip()
		if size.returncode != 0 or not size_text.isdigit():
			return None, "read_failed"
		if int(size_text) > JUDGE_SKIP_MAX_DOC_BYTES:
			return None, "too_large"
		blob = subprocess.run(
			git_base + ["cat-file", "blob", oid], capture_output=True, timeout=30, check=False,
		)
	except (OSError, subprocess.SubprocessError, ValueError):
		return None, "read_failed"
	if blob.returncode != 0:
		return None, "read_failed"
	if len(blob.stdout) > JUDGE_SKIP_MAX_DOC_BYTES:
		return None, "too_large"
	return blob.stdout.decode("utf-8", errors="replace"), ""


def judge_skip_plan_paths(text: str) -> list[str]:
	"""`Path:` lines naming plan docs, de-duplicated, at most 3 (#10461 rule)."""
	paths: list[str] = []
	for line in _judge_skip_unfenced_lines(text or ""):
		match = JUDGE_SKIP_PATH_LINE_RE.match(line)
		if not match:
			continue
		value = match.group(1).strip().strip("`'\"").strip()
		if value and value not in paths:
			paths.append(value)
	return paths[:JUDGE_SKIP_MAX_PLAN_DOCS]


def judge_skip_items(state: Any, state_reasons: Any, docs: list[str]) -> list[dict[str, Any]]:
	known = judge_skip_known_items(state)
	reasons: dict[str, str] = {}
	if isinstance(state_reasons, dict):
		for key, value in state_reasons.items():
			if isinstance(key, str) and isinstance(value, str):
				reasons[key.strip()] = value.strip().lower()
	skipped: dict[str, str] = {}
	for item_id, number in known.items():
		if number is not None and reasons.get(str(number)) == "not_planned":
			skipped[item_id] = JUDGE_SKIP_REASON_NOT_PLANNED
	known_ids = sorted(known)
	for text in docs:
		for item_id in judge_skip_superseded_ids(text, known_ids):
			skipped.setdefault(item_id, JUDGE_SKIP_REASON_SUPERSEDED)
	return [
		{"id": item_id, "wave_issue": known[item_id], "reason": skipped[item_id]}
		for item_id in sorted(skipped)
	]


def cmd_judge_skip_items(args: argparse.Namespace) -> int:
	"""Print the JSON skip set; never raises (prints [] on bad input)."""
	try:
		with open(args.state_file, "r", encoding="utf-8") as handle:
			state = json.load(handle)
		try:
			state_reasons = json.loads(args.state_reasons_json or "{}")
		except ValueError:
			_judge_skip_log("outcome=partial reason=state_reasons_unparseable")
			state_reasons = {}
		docs: list[str] = []
		for doc_file in args.doc_file or []:
			try:
				with open(doc_file, "r", encoding="utf-8", errors="replace") as handle:
					docs.append(handle.read(JUDGE_SKIP_MAX_DOC_BYTES + 1)[:JUDGE_SKIP_MAX_DOC_BYTES])
			except OSError:
				_judge_skip_log("outcome=doc_skipped reason=doc_file_unreadable")
		if args.plan_checkout:
			plan_paths: list[str] = []
			for text in list(docs):
				for path in judge_skip_plan_paths(text):
					if path not in plan_paths:
						plan_paths.append(path)
			for path in plan_paths[:JUDGE_SKIP_MAX_PLAN_DOCS]:
				if args.plan_ref:
					text, reason = _judge_skip_read_plan_doc_at_ref(args.plan_checkout, args.plan_ref, path)
				else:
					text, reason = _judge_skip_read_plan_doc(args.plan_checkout, path)
				if text is None:
					safe_path = path if JUDGE_SKIP_PLAN_PATH_RE.match(path) else "<invalid>"
					_judge_skip_log(f"outcome=doc_skipped reason={reason} path={safe_path}")
					continue
				docs.append(text)
		result = judge_skip_items(state, state_reasons, docs)
	except Exception as exc:  # noqa: BLE001 - fail open: no skips
		_judge_skip_log(f"outcome=failed reason={type(exc).__name__}")
		result = []
	print(json.dumps(result, ensure_ascii=True))
	return 0


def judge_filter_skipped(judge_json: Any, skip_items: Any) -> tuple[Any, list[dict[str, Any]]]:
	"""Drop judge new_issues entries that re-file a skipped item.

	A finding is dropped when its title or body names a skipped id or its wave
	issue (`#N`) and the finding reads as a re-delivery request
	(JUDGE_SKIP_REDELIVERY_CUE_RE), or when its title names one and asks for
	the work with a plain delivery verb ("Implement <id>") without being a
	cleanup or defect title (JUDGE_SKIP_TITLE_DELIVERY_CUE_RE /
	JUDGE_SKIP_TITLE_CLEANUP_CUE_RE / JUDGE_SKIP_TITLE_DEFECT_CUE_RE). When every finding of a `failed` verdict
	is dropped, nothing is to be reverted and `ci_status` is not `fail`, the
	status becomes
	`in_progress`, so the failure fingerprint / recovery budget are not charged
	for findings the host discarded.
	"""
	dropped: list[dict[str, Any]] = []
	if not isinstance(judge_json, dict) or not isinstance(skip_items, list):
		return judge_json, dropped
	new_issues = judge_json.get("new_issues")
	if not isinstance(new_issues, list):
		return judge_json, dropped
	matchers: list[tuple[str, int | None, list[re.Pattern[str]]]] = []
	for item in skip_items:
		if not isinstance(item, dict):
			continue
		item_id = item.get("id")
		if not isinstance(item_id, str) or not JUDGE_SKIP_ITEM_ID_RE.match(item_id):
			continue
		number = _judge_skip_issue_number(item.get("wave_issue"))
		patterns = [_judge_skip_token_re(item_id)] if JUDGE_SKIP_TEXT_ID_RE.match(item_id) else []
		if number is not None:
			patterns.append(re.compile(r"(?<![A-Za-z0-9/])#" + str(number) + r"(?![0-9])"))
		matchers.append((item_id, number, patterns))
	if not matchers:
		return judge_json, dropped
	kept: list[Any] = []
	for entry in new_issues:
		if not isinstance(entry, dict):
			kept.append(entry)
			continue
		title = entry.get("title") if isinstance(entry.get("title"), str) else ""
		body = entry.get("body") if isinstance(entry.get("body"), str) else ""
		# Only a re-delivery request is dropped: a cleanup / regression finding
		# about a skipped item's leftovers ("Remove dead p5a-promo-bandit flag")
		# is kept. A body match needs a re-delivery cue; a title match also
		# accepts a plain delivery verb in a title that is not about cleanup
		# ("Implement p5a-promo-bandit"), so the filter does not hinge on wording.
		# A cleanup or defect title is kept even when its body explains the
		# leftover with "never implemented" / "not implemented", unless the
		# title itself asks for re-delivery ("Re-implement <id>: stub errors").
		if (
			JUDGE_SKIP_TITLE_CLEANUP_CUE_RE.search(title) or JUDGE_SKIP_TITLE_DEFECT_CUE_RE.search(title)
		) and not JUDGE_SKIP_REDELIVERY_CUE_RE.search(title):
			kept.append(entry)
			continue
		body_cue = bool(JUDGE_SKIP_REDELIVERY_CUE_RE.search(f"{title}\n{body}"))
		title_cue = body_cue or bool(
			JUDGE_SKIP_TITLE_DELIVERY_CUE_RE.search(title)
			and not JUDGE_SKIP_TITLE_CLEANUP_CUE_RE.search(title)
			and not JUDGE_SKIP_TITLE_DEFECT_CUE_RE.search(title)
		)
		if not title_cue:
			kept.append(entry)
			continue
		hit = None
		for item_id, number, patterns in matchers:
			if any(pattern.search(title) or (body_cue and pattern.search(body)) for pattern in patterns):
				hit = (item_id, number)
				break
		if hit is None:
			kept.append(entry)
			continue
		finding_id = entry.get("id")
		if not isinstance(finding_id, str) or not JUDGE_SKIP_FINDING_ID_RE.match(finding_id):
			finding_id = "<invalid>"
		dropped.append({"item": hit[0], "wave_issue": hit[1], "finding_id": finding_id})
	if dropped:
		judge_json = dict(judge_json)
		judge_json["new_issues"] = kept
		reverts = judge_json.get("issues_to_revert")
		# A red CI result is an independent reason to fail: keep `failed`.
		if (
			not kept
			and judge_json.get("status") == "failed"
			and judge_json.get("ci_status") != "fail"
			and (reverts is None or (isinstance(reverts, list) and not reverts))
		):
			judge_json["status"] = "in_progress"
	return judge_json, dropped


def cmd_judge_filter_skipped(args: argparse.Namespace) -> int:
	"""Filter judge JSON from stdin; on any error return it unchanged."""
	judge_json: Any = None
	try:
		judge_json = json.loads(sys.stdin.read())
		skip_items = json.loads(args.skip_json or "[]")
		filtered, dropped = judge_filter_skipped(judge_json, skip_items)
	except Exception as exc:  # noqa: BLE001 - fail open: drop nothing
		print(f"JUDGE_SKIP_NOT_PLANNED_LOOKUP outcome=filter_failed reason={type(exc).__name__}", file=sys.stderr)
		filtered, dropped = judge_json, []
	print(json.dumps({"judge_json": filtered, "dropped": dropped}, ensure_ascii=True))
	return 0


# ---------------------------------------------------------------------------
# Plan drift watch and plan security gate (issue #10944).
#
# A plan can change on its plan branch after the orchestrator copied it into
# wave issues (project #10895: the security fix #10913 landed after wave 1 was
# filed). orchestrate.yml records the referenced plans' blob SHAs in
# `state.plan_refs` (build_plan_refs); the poller re-reads the blob SHA once
# per project per tick and, when it changed, uses the pure helpers below:
#
#   plan_section_diff       which `##`/`###` sections changed, and whether the
#                           change affects implementation
#   plan_drift_actions      what to do for each wave entry
#   plan_drift_hold_status  whether a held issue was re-planned against the
#                           new plan (trusted sync stamp) or released
#   plan_security_link      which trusted high/critical security-audit
#                           findings name a dispatched plan PR / branch
#   plan_security_gate      whether the project-to-main merge must wait
#
# All helpers are pure (no GitHub call) and fail safe: unparsable plan text
# counts as affecting implementation, and the gate holds on open findings.
# ---------------------------------------------------------------------------

PLAN_DRIFT_IMPL_HEADINGS: tuple[str, ...] = (
	"approach",
	"implementation steps",
	"files & modules",
	"tests",
	"constraints",
)
PLAN_DRIFT_EXCERPT_CAP = 20000
PLAN_DRIFT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
PLAN_DRIFT_PRE_IMPL_LABELS: tuple[str, ...] = ("ai:clarification", "ai:planning", "ai:awaiting-approval", "ai:blocked")
PLAN_DRIFT_POST_IMPL_LABELS: tuple[str, ...] = ("ai:implementing", "ai:done", "ai:ready-to-merge")
PLAN_DRIFT_SKIP_STATUSES: frozenset[str] = frozenset({"closed", "skipped"})
_PLAN_HEADING_RE = re.compile(r"^(#{2,3})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_PLAN_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_PLAN_HEADING_PREFIX_RE = re.compile(r"^[\s\d.)(:\-]+")
_PLAN_PROPOSAL_LINE = "<!-- ai:plan-proposal:v1 -->"
PLAN_SECURITY_SEVERITY_RANK: dict[str, int] = {"info": 0, "informational": 0, "low": 1, "medium": 2, "moderate": 2, "high": 3, "critical": 4}
_PLAN_SECURITY_PR_LINE_RE = re.compile(r"^\s*-\s*Pull request:\s*#([0-9]+)\s*$", re.MULTILINE)
_PLAN_SECURITY_BRANCH_LINE_RE = re.compile(r"^\s*-\s*Integration branch:\s*`([^`\n]+)`\s*$", re.MULTILINE)
_PLAN_SECURITY_SEVERITY_RE = re.compile(r"^\s*-\s*Severity:\s*`([A-Za-z]+)`", re.MULTILINE)


def _plan_sections(text: Any) -> list[tuple[str, str]] | None:
	"""Split plan markdown on `##`/`###` headings (outside code fences).

	Returns [(heading, raw_body)] in document order, duplicate headings
	suffixed ` (2)`, ` (3)`...; None when the text has no heading at all.
	"""
	if not isinstance(text, str):
		return None
	sections: list[tuple[str, list[str]]] = []
	in_fence = False
	current: list[str] | None = None
	for line in text.splitlines():
		if _PLAN_FENCE_RE.match(line):
			in_fence = not in_fence
		match = None if in_fence else _PLAN_HEADING_RE.match(line)
		if match:
			current = []
			sections.append((match.group(2).strip(), current))
			continue
		if current is not None:
			current.append(line)
	if not sections:
		return None
	seen: dict[str, int] = {}
	result: list[tuple[str, str]] = []
	for heading, body in sections:
		count = seen.get(heading, 0) + 1
		seen[heading] = count
		key = heading if count == 1 else f"{heading} ({count})"
		result.append((key, "\n".join(body).strip("\n")))
	return result


def _plan_heading_affects_impl(heading: str) -> bool:
	cleaned = _PLAN_HEADING_PREFIX_RE.sub("", heading).strip().lower()
	return any(cleaned.startswith(prefix) for prefix in PLAN_DRIFT_IMPL_HEADINGS)


def _plan_normalise(body: str) -> str:
	return " ".join(body.split())


def plan_section_diff(old_text: Any, new_text: Any, *, open_security_finding: bool = False) -> dict[str, Any]:
	"""Compare two plan texts section by section.

	`affects_impl` is true when a changed, added or removed section heading
	starts (case-insensitive, after numbering) with one of
	PLAN_DRIFT_IMPL_HEADINGS (reason `sections`); when a linked high/critical
	security finding is open (reason `security_finding_open`, issue #10944
	Q2); or when either text has no heading (reason `unparsed`, fail safe).
	Otherwise the change is `cosmetic`.
	"""
	old_sections = _plan_sections(old_text)
	new_sections = _plan_sections(new_text)
	if old_sections is None or new_sections is None:
		excerpt = new_text if isinstance(new_text, str) else ""
		return {
			"changed_sections": [],
			"affects_impl": True,
			"reason": "unparsed",
			"impl_excerpt": excerpt[:PLAN_DRIFT_EXCERPT_CAP],
		}
	old_map = dict(old_sections)
	new_map = dict(new_sections)
	changed: list[str] = []
	for heading, body in new_sections:
		if heading not in old_map or _plan_normalise(old_map[heading]) != _plan_normalise(body):
			changed.append(heading)
	for heading, _body in old_sections:
		if heading not in new_map:
			changed.append(heading)
	impl = [heading for heading in changed if _plan_heading_affects_impl(heading)]
	if impl:
		reason = "sections"
		excerpt_headings = impl
	elif open_security_finding:
		reason = "security_finding_open"
		excerpt_headings = changed
	else:
		reason = "cosmetic"
		excerpt_headings = []
	parts: list[str] = []
	for heading in excerpt_headings:
		body = new_map.get(heading)
		parts.append(f"### {heading}\n{body if body is not None else '(section removed)'}")
	excerpt = "\n\n".join(parts)
	return {
		"changed_sections": changed,
		"affects_impl": reason != "cosmetic",
		"reason": reason,
		"impl_excerpt": excerpt[:PLAN_DRIFT_EXCERPT_CAP],
	}


def _plan_issue_labels(phase_info: Any) -> list[str]:
	if isinstance(phase_info, dict):
		labels = phase_info.get("labels")
		if isinstance(labels, list):
			return [str(label) for label in labels if isinstance(label, str)]
	return []


def _plan_issue_open_pr(phase_info: Any) -> bool:
	if not isinstance(phase_info, dict):
		return False
	open_pr = phase_info.get("open_pr")
	return bool(open_pr) and open_pr != "unknown"


def plan_drift_actions(
	state: dict[str, Any],
	plan_ref_idx: int,
	new_sha: str,
	diff_result: dict[str, Any],
	issue_phases: dict[str, Any],
) -> dict[str, Any]:
	"""Return the per-wave-entry actions for one plan change (pure).

	Action kinds: `patch_pending_body` (issue not created yet),
	`comment_hold` / `comment_only` (unmerged issue), `replan` (issue at
	ai:awaiting-approval with an implementation-affecting change),
	`fixup_after_merge` (implementation already started or PR open),
	`fixup_now` (wave merged). Entries whose `plan_drift_sha` already equals
	`new_sha` are skipped, so the same change never acts twice.
	"""
	if not isinstance(new_sha, str) or not PLAN_DRIFT_SHA_RE.match(new_sha):
		raise ValueError("new_sha must be a 40-hex blob SHA")
	affects = bool((diff_result or {}).get("affects_impl"))
	phases = issue_phases if isinstance(issue_phases, dict) else {}
	actions: list[dict[str, Any]] = []
	for wave_idx, wave in enumerate(state.get("waves") or []):
		if not isinstance(wave, dict):
			continue
		for entry in wave.get("issues") or []:
			if not isinstance(entry, dict):
				continue
			local_id = str(entry.get("id") or "")
			if not local_id or entry.get("plan_drift_sha") == new_sha:
				continue
			status = str(entry.get("status") or "")
			gh_num = entry.get("github_issue")
			if status in PLAN_DRIFT_SKIP_STATUSES:
				continue
			base = {"wave": wave_idx, "id": local_id, "issue": gh_num if isinstance(gh_num, int) else None, "plan_ref_idx": plan_ref_idx}
			if status == "not_created" or not isinstance(gh_num, int):
				actions.append({**base, "kinds": ["patch_pending_body"], "hold": False})
				continue
			if status == "merged":
				if affects:
					actions.append({**base, "kinds": ["fixup_now"], "hold": False})
				continue
			info = phases.get(str(gh_num))
			labels = _plan_issue_labels(info)
			post_impl = _plan_issue_open_pr(info) or any(label in labels for label in PLAN_DRIFT_POST_IMPL_LABELS)
			if post_impl:
				kinds = ["comment_only"] + (["fixup_after_merge"] if affects else [])
				actions.append({**base, "kinds": kinds, "hold": False, "post_impl": True})
				continue
			# An entry still held for an earlier change (plan_drift_sha set and
			# not yet synced) stays held even when this change is cosmetic, so
			# the hold moves to the new SHA instead of being dropped while the
			# older hold marker still blocks auto-approval.
			prior_drift = entry.get("plan_drift_sha")
			still_held = bool(prior_drift) and prior_drift != entry.get("plan_synced_sha")
			if affects or still_held:
				kinds = ["comment_hold"]
				if "ai:awaiting-approval" in labels:
					kinds.append("replan")
				actions.append({**base, "kinds": kinds, "hold": True})
			else:
				actions.append({**base, "kinds": ["comment_only"], "hold": False})
	return {"new_sha": new_sha, "affects_impl": affects, "actions": actions}


def _plan_comment_fields(comment: Any) -> tuple[str, str, int, str] | None:
	if not isinstance(comment, dict):
		return None
	user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
	author = comment.get("author") if isinstance(comment.get("author"), dict) else {}
	login = user.get("login") or author.get("login") or comment.get("author_login") or ""
	created = comment.get("created_at") or comment.get("createdAt") or ""
	raw_id = comment.get("id") if comment.get("id") is not None else comment.get("databaseId")
	comment_id = raw_id if isinstance(raw_id, int) and not isinstance(raw_id, bool) else 0
	body = comment.get("body") if isinstance(comment.get("body"), str) else ""
	return str(login), str(created), comment_id, body


def plan_drift_hold_status(comments: Any, trusted_login: str, sha: str = "") -> dict[str, Any]:
	"""Decide whether a wave issue is held by a plan drift (pure).

	Only comments by `trusted_login` count. The hold comes from the newest
	trusted `ai:plan-drift:v1 ... plan_sha=<sha> hold=true` marker (with an
	empty `sha`, the newest trusted hold marker of any SHA). It is lifted by a
	trusted plan comment newer than that marker carrying both the plan-proposal
	marker and `<!-- ai:plan-sync:v1 plan_sha=<sha> -->`, or by a trusted
	`ai:plan-drift-release:v1` marker for the SHA. `stale_plan` flags a newer
	trusted plan comment without the matching stamp (planning raced the drift).
	"""
	result = {"held": False, "synced": False, "release": False, "stale_plan": False, "sha": "", "reason": "no_marker"}
	if not trusted_login or not isinstance(comments, list):
		return result
	if sha and not PLAN_DRIFT_SHA_RE.match(sha):
		return result
	trusted: list[tuple[str, int, str]] = []
	for comment in comments:
		fields = _plan_comment_fields(comment)
		if fields is None or fields[0] != trusted_login:
			continue
		trusted.append((fields[1], fields[2], fields[3]))
	trusted.sort(key=lambda item: (item[0], item[1]))
	sha_pattern = re.escape(sha) if sha else "[0-9a-f]{40}"
	marker_re = re.compile(r"<!-- ai:plan-drift:v1 tracking=[0-9]+ issue=[0-9]+ plan_sha=(" + sha_pattern + r") hold=true -->")
	marker_pos = -1
	marker_sha = ""
	for pos, (_created, _cid, body) in enumerate(trusted):
		match = marker_re.search(body)
		if match:
			marker_pos = pos
			marker_sha = match.group(1)
	if marker_pos < 0:
		return result
	result.update({"held": True, "sha": marker_sha, "reason": "held"})
	release_line = f"plan_sha={marker_sha} -->"
	sync_line = f"<!-- ai:plan-sync:v1 plan_sha={marker_sha} -->"
	for _created, _cid, body in trusted[marker_pos + 1:]:
		lines = [line.strip() for line in body.splitlines()]
		if any(line.startswith("<!-- ai:plan-drift-release:v1 ") and line.endswith(release_line) for line in lines):
			result.update({"held": False, "release": True, "reason": "released"})
			return result
		if _PLAN_PROPOSAL_LINE in lines:
			if sync_line in lines:
				result.update({"held": False, "synced": True, "stale_plan": False, "reason": "synced"})
				return result
			result.update({"stale_plan": True, "reason": "stale_plan"})
	return result


def _plan_ts(value: Any) -> int:
	parsed = _parse_github_ts(value)
	return int(parsed.timestamp()) if parsed is not None else 0


def plan_security_link(findings: Any, plan_refs: Any, trusted_login: str) -> list[dict[str, Any]]:
	"""Return the trusted high/critical findings that name a plan ref (pure).

	A finding counts only when it is an issue (not a PR) authored by
	`trusted_login`, its body starts with `<!-- ai:security-finding:`, it
	names `- Pull request: #<plan pr>` or `- Integration branch: `<plan
	branch>``, and its highest `- Severity:` is high or critical.
	"""
	if not trusted_login or not isinstance(findings, list) or not isinstance(plan_refs, list):
		return []
	prs = {ref.get("pr") for ref in plan_refs if isinstance(ref, dict) and isinstance(ref.get("pr"), int)}
	branches = {ref.get("branch") for ref in plan_refs if isinstance(ref, dict) and isinstance(ref.get("branch"), str) and ref.get("branch") and ref.get("source") != "default"}
	linked: list[dict[str, Any]] = []
	seen: set[int] = set()
	for item in findings:
		if not isinstance(item, dict) or "pull_request" in item:
			continue
		number = item.get("number")
		if not isinstance(number, int) or isinstance(number, bool) or number in seen:
			continue
		user = item.get("user") if isinstance(item.get("user"), dict) else {}
		if user.get("login") != trusted_login:
			continue
		body = item.get("body") if isinstance(item.get("body"), str) else ""
		if not body.startswith("<!-- ai:security-finding:"):
			continue
		pr_hit = any(int(match) in prs for match in _PLAN_SECURITY_PR_LINE_RE.findall(body))
		branch_hit = any(match.strip() in branches for match in _PLAN_SECURITY_BRANCH_LINE_RE.findall(body))
		if not (pr_hit or branch_hit):
			continue
		severities = [value.lower() for value in _PLAN_SECURITY_SEVERITY_RE.findall(body)]
		ranked = [value for value in severities if value in PLAN_SECURITY_SEVERITY_RANK]
		if not ranked:
			continue
		top = max(ranked, key=lambda value: PLAN_SECURITY_SEVERITY_RANK[value])
		if PLAN_SECURITY_SEVERITY_RANK[top] < PLAN_SECURITY_SEVERITY_RANK["high"]:
			continue
		seen.add(number)
		linked.append({
			"issue": number,
			"severity": top,
			"created_ts": _plan_ts(item.get("created_at")),
			"state": "closed" if str(item.get("state") or "").lower() == "closed" else "open",
			"closed_ts": _plan_ts(item.get("closed_at")) if item.get("closed_at") else 0,
		})
	linked.sort(key=lambda entry: entry["issue"])
	return linked


def _plan_wave_status_by_issue(state: dict[str, Any]) -> dict[int, str]:
	statuses: dict[int, str] = {}
	for wave in state.get("waves") or []:
		if not isinstance(wave, dict):
			continue
		for entry in wave.get("issues") or []:
			if isinstance(entry, dict) and isinstance(entry.get("github_issue"), int):
				statuses[entry["github_issue"]] = str(entry.get("status") or "")
	return statuses


def plan_security_gate(state: dict[str, Any]) -> dict[str, Any]:
	"""Decide whether the project-to-main merge waits on a plan finding (pure).

	Holds while a linked finding is open (`finding_open`), and while any
	issue of a plan-drift event detected at or after a linked finding was
	filed (re-plan, fix-up, or fix-up still waiting on its wave PR) has not
	merged (`fix_not_merged`, issue #10944 Q2).
	"""
	# The poller's OPEN findings listing filled every page it reads, so a linked
	# open finding may be missing from plan_security_findings: hold (fail closed).
	if state.get("plan_security_findings_truncated") is True:
		return {"hold": True, "reason": "findings_truncated", "blocking": ["findings_truncated"]}
	findings = [f for f in (state.get("plan_security_findings") or []) if isinstance(f, dict) and isinstance(f.get("issue"), int)]
	if not findings:
		return {"hold": False, "reason": "no_findings", "blocking": []}
	open_findings = sorted(f["issue"] for f in findings if f.get("state") != "closed")
	if open_findings:
		return {"hold": True, "reason": "finding_open", "blocking": [f"finding#{n}" for n in open_findings]}
	earliest = min(int(f.get("created_ts") or 0) for f in findings)
	statuses = _plan_wave_status_by_issue(state)
	blocking: list[str] = []
	for event in state.get("plan_drift_events") or []:
		if not isinstance(event, dict) or int(event.get("detected_ts") or 0) < earliest:
			continue
		for key in ("replanned_issues", "fixup_issues"):
			for number in event.get(key) or []:
				# closed/skipped are terminal (as in PLAN_DRIFT_SKIP_STATUSES and
				# the deferred fix-up sweep): an issue closed unmerged was a
				# deliberate decision and must not hold the merge forever.
				if isinstance(number, int) and statuses.get(number) not in ("merged", *PLAN_DRIFT_SKIP_STATUSES):
					blocking.append(f"issue#{number}")
		for pending in event.get("fixup_after_merge") or []:
			if isinstance(pending, dict) and isinstance(pending.get("orig_issue"), int):
				blocking.append(f"pending-fixup#{pending['orig_issue']}")
	blocking = sorted(set(blocking))
	if blocking:
		return {"hold": True, "reason": "fix_not_merged", "blocking": blocking}
	return {"hold": False, "reason": "clear", "blocking": []}


def build_plan_refs(meta: Any, default_branch: str, now_ts: int | None = None) -> list[dict[str, Any]]:
	"""Turn `orchestrate_plan_reference.py --meta-out` entries into `state.plan_refs`.

	Invalid entries are dropped; a non-list input yields [] (project not watched).
	"""
	if not isinstance(meta, list):
		return []
	ts = int(time.time()) if now_ts is None else int(now_ts)
	refs: list[dict[str, Any]] = []
	for item in meta[:3]:
		if not isinstance(item, dict):
			continue
		sha = item.get("blob_sha")
		path = item.get("path")
		if not isinstance(sha, str) or not PLAN_DRIFT_SHA_RE.match(sha) or not isinstance(path, str) or not path:
			continue
		pr = item.get("pr")
		refs.append({
			"path": path,
			"branch": item.get("branch") if isinstance(item.get("branch"), str) else "",
			"pr": pr if isinstance(pr, int) and not isinstance(pr, bool) else None,
			"source": item.get("source") if item.get("source") in ("default", "branch", "pr_head") else "default",
			"baseline_blob_sha": sha,
			"last_seen_blob_sha": sha,
			"last_seen_head_oid": "",
			"default_branch": default_branch or "",
			"recorded_ts": ts,
		})
	return refs


def _plan_read_json_arg(value: str) -> Any:
	if value == "-":
		return json.loads(sys.stdin.read() or "null")
	with open(value, encoding="utf-8") as handle:
		return json.load(handle)


def _plan_read_text_arg(value: str) -> str:
	with open(value, encoding="utf-8", errors="replace") as handle:
		return handle.read()


def cmd_plan_section_diff(args: argparse.Namespace) -> int:
	result = plan_section_diff(
		_plan_read_text_arg(args.old_file),
		_plan_read_text_arg(args.new_file),
		open_security_finding=bool(args.open_security_finding),
	)
	print(json.dumps(result))
	return 0


def cmd_plan_drift_actions(args: argparse.Namespace) -> int:
	state = _plan_read_json_arg(args.state)
	diff_result = _plan_read_json_arg(args.diff_json)
	phases = _plan_read_json_arg(args.phases_json) if args.phases_json else {}
	if not isinstance(state, dict):
		raise ValueError("state must be a JSON object")
	print(json.dumps(plan_drift_actions(state, args.plan_ref_idx, args.new_sha, diff_result or {}, phases or {})))
	return 0


def cmd_plan_drift_hold_status(args: argparse.Namespace) -> int:
	print(json.dumps(plan_drift_hold_status(_plan_read_json_arg(args.comments), args.trusted_login, args.sha)))
	return 0


def cmd_plan_security_link(args: argparse.Namespace) -> int:
	findings = _plan_read_json_arg(args.findings)
	state = _plan_read_json_arg(args.state)
	refs = state.get("plan_refs") if isinstance(state, dict) else []
	print(json.dumps(plan_security_link(findings, refs or [], args.trusted_login)))
	return 0


def cmd_plan_security_gate(args: argparse.Namespace) -> int:
	state = _plan_read_json_arg(args.state)
	if not isinstance(state, dict):
		raise ValueError("state must be a JSON object")
	print(json.dumps(plan_security_gate(state)))
	return 0


def build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(description="Orchestrator helper utilities")
	parser.add_argument(
		"--print-integration-ref",
		dest="print_integration_ref",
		help="Resolve integration branch for child issue number",
	)
	parser.add_argument(
		"--repo",
		default="",
		help="GitHub repository owner/name (defaults to REPO or GITHUB_REPOSITORY)",
	)
	subparsers = parser.add_subparsers(dest="command")

	p_validate = subparsers.add_parser("validate", help="Validate decomposition JSON")
	p_validate.add_argument("--input-file", required=True)
	p_validate.set_defaults(func=cmd_validate)

	def _add_hot_file_args(sp: argparse.ArgumentParser) -> None:
		sp.add_argument("--hot-files-path", default=None, help="Path to committed hot_files.json seed (optional; default: .github/ai/hot_files.json in CWD; absent file => empty seed). Consumer repos do NOT need to create this file; the effective hot-file set is learned from telemetry if --conflict-telemetry-jsonl is supplied.")
		sp.add_argument("--conflict-telemetry-jsonl", default=None, help="Path to merge_conflicts.jsonl extracted from the ai-memory branch (one JSON record per line with fields ts, project, pr_a, pr_b, paths). When provided, paths meeting --telemetry-min-events and --telemetry-min-projects thresholds within --telemetry-window-days are promoted to the effective hot-file set automatically. Absent file or empty JSONL degrades cleanly to the committed seed (which may also be empty).")
		sp.add_argument("--telemetry-window-days", type=int, default=DEFAULT_TELEMETRY_WINDOW_DAYS, help=f"Lookback window for telemetry-learned hot files in days (default: {DEFAULT_TELEMETRY_WINDOW_DAYS}). Events older than this drop out automatically, providing implicit demotion without persistent state.")
		sp.add_argument("--telemetry-min-events", type=int, default=DEFAULT_TELEMETRY_MIN_EVENTS, help=f"Minimum distinct conflict events within the window before a path is promoted (default: {DEFAULT_TELEMETRY_MIN_EVENTS}).")
		sp.add_argument("--telemetry-min-projects", type=int, default=DEFAULT_TELEMETRY_MIN_PROJECTS, help=f"Minimum distinct orchestrator projects within the window before a path is promoted (default: {DEFAULT_TELEMETRY_MIN_PROJECTS}). Prevents a single runaway project from skewing the learned set.")

	p_waves = subparsers.add_parser("compute-waves", help="Compute execution waves from decomposition")
	p_waves.add_argument("--input-file", required=True)
	_add_hot_file_args(p_waves)
	p_waves.add_argument("--write-back", action="store_true", help="Write the serialized decomposition (with injected dependency_edges) back to --input-file")
	p_waves.set_defaults(func=cmd_compute_waves)

	p_partition = subparsers.add_parser("check-partition", help="Dry-run partition check for sibling file-touch overlaps")
	p_partition.add_argument("--input-file", required=True)
	_add_hot_file_args(p_partition)
	p_partition.set_defaults(func=cmd_check_partition)

	p_body = subparsers.add_parser("build-tracking-body", help="Build tracking issue markdown body")
	p_body.add_argument("--input-file", required=True)
	p_body.add_argument("--integration-branch", default="", help="Optional integration branch name")
	p_body.set_defaults(func=cmd_build_tracking_body)

	p_render = subparsers.add_parser("render-tracking-body", help="Render the live tracking issue body from orchestrator state")
	p_render.add_argument("--state-file", required=True)
	p_render.add_argument(
		"--template-body-file",
		default=None,
		help="Optional body template path. Defaults to .project_body_snapshot in the state file.",
	)
	p_render.set_defaults(func=cmd_render_tracking_body)

	p_next = subparsers.add_parser("next-wave", help="Get next wave to dispatch")
	p_next.add_argument("--state-file", required=True)
	p_next.set_defaults(func=cmd_next_wave)

	p_check = subparsers.add_parser("check-wave-status", help="Check current wave completion")
	p_check.add_argument("--state-file", required=True)
	p_check.add_argument("--labels-json", required=True, help='JSON: {"issue_num": ["label1", ...]}')
	p_check.add_argument("--issue-states-json", default=None, help='Optional JSON: {"issue_num": "open|closed", ...}')
	p_check.add_argument("--pr-states-json", default=None, help='Optional JSON: {"issue_num": {"state":"open|closed","merged":bool}, ...}')
	p_check.add_argument("--issue-state-reasons-json", default=None, help='Optional JSON: {"issue_num": "completed|not_planned|reopened|duplicate", ...}')
	p_check.add_argument(
		"--integration-ahead-by",
		default="0",
		help=(
			"Optional integer 'ahead_by' count of the integration branch vs the "
			"default branch (from GitHub's compare API). Default '0' = the "
			"default branch contains the integration tip (project is genuinely "
			"complete). Any non-'0' value (including the empty string, which "
			"callers should pass to fail closed on a compare API error) forces "
			"project_complete=False so the orchestrator does not declare "
			"completion while wave PRs remain stranded on the integration "
			"branch. See shubhodeep1/binance-blessings#135 for the regression "
			"this gate prevents."
		),
	)
	p_check.set_defaults(func=cmd_check_wave_status)

	p_rebuild = subparsers.add_parser("rebuild-state", help="Rebuild state from tracking body + issue map")
	p_rebuild.add_argument("--body-file", required=True, help="Path to tracking issue body text file")
	p_rebuild.add_argument("--issue-map-json", required=True, help='JSON: {"local_id": github_number, ...}')
	p_rebuild.add_argument("--tracking-issue", required=True, help="Tracking issue number")
	p_rebuild.set_defaults(func=cmd_rebuild_state)

	p_stalls = subparsers.add_parser("check-stalls", help="Detect stalled issues in current wave")
	p_stalls.add_argument("--state-file", required=True)
	p_stalls.add_argument("--labels-json", required=True, help='JSON: {"issue_num": ["label1", ...]}')
	p_stalls.add_argument("--threshold-minutes", required=True, help="Fallback stall threshold in minutes (used when a phase has no specific override)")
	p_stalls.add_argument("--phase-thresholds-json", default=None, help='Optional JSON: {"ai:clarification": 60, "ai:implementing": 120, ...}. Per-phase overrides.')
	p_stalls.add_argument("--max-recoveries", default="5", help="Max recovery attempts per issue")
	p_stalls.add_argument("--max-recoveries-by-phase-json", default=None, help='Optional JSON: {"ai:done": 99, ...}. Per-phase recovery-cap overrides.')
	p_stalls.add_argument("--stall-judge-trigger-count", default="2", help="Recovery-count threshold to switch stall recovery to run_stall_judge")
	p_stalls.add_argument("--enable-stall-judge", default="true", choices=("true", "false"), help="Enable/disable stall judge escalation action")
	p_stalls.add_argument(
		"--enable-stall-human-terminalization",
		"--allow-human-terminalization",
		default="false",
		choices=("true", "false"),
		help="Allow terminal escalate_human actions in the stall recovery ladder",
	)
	p_stalls.add_argument("--now-ts", default=None, help="Current epoch seconds (default: now)")
	p_stalls.add_argument(
		"--head-pushed-at-json",
		default=None,
		help=(
			'Optional JSON: {"<issue_num>": "<ISO 8601 push timestamp>", ...} '
			"mapping wave issues to the linked PR's most recent head push "
			"time.  For phases that opt in (currently only ai:done), the "
			"stall clock is re-anchored to max(status_since_ts, "
			"headPushedAt_epoch), so a multi-cycle review_autofix loop "
			"(which leaves the phase label unchanged across cycles) is "
			"not repeatedly flagged as stalled.  Missing, null, or "
			"unparseable entries fail open to the legacy status_since_ts "
			"anchor.  Future-dated timestamps are clamped at --now-ts, "
			"so a fixed future timestamp stays fresh only until wall-clock "
			"time reaches it."
		),
	)
	p_stalls.set_defaults(func=cmd_check_stalls)

	p_ffb = subparsers.add_parser(
		"failure-fingerprint-breaker",
		help="Evaluate the poller failure-signature breaker over an issue's comments",
	)
	p_ffb.add_argument("--comments-file", required=True, help="Path to a JSON array of issue comments")
	p_ffb.add_argument("--trusted-login", default="", help="Pipeline login whose comments are trusted")
	p_ffb.add_argument("--repeat-max", default="2", help="Identical consecutive fingerprints needed to trip (>= 2)")
	p_ffb.add_argument("--comments-complete", default="false", help="true when the comments list is the full history")
	p_ffb.set_defaults(func=cmd_failure_fingerprint_breaker)

	p_ts = subparsers.add_parser("update-timestamps", help="Update issue phase timestamps in state")
	p_ts.add_argument("--state-file", required=True)
	p_ts.add_argument("--labels-json", required=True, help='JSON: {"issue_num": ["label1", ...]}')
	p_ts.add_argument("--now-ts", default=None, help="Current epoch seconds (default: now)")
	p_ts.set_defaults(func=cmd_update_timestamps)

	p_caps = subparsers.add_parser("concurrency-caps", help="Load optional phase concurrency caps and count active workflow runs")
	p_caps.add_argument("--caps-path", default=DEFAULT_CONCURRENCY_CAPS_PATH)
	p_caps.add_argument("--actions-runs-file", default="-", help="Actions runs JSON file path (default: stdin)")
	p_caps.add_argument("--threshold-minutes", type=int, default=120)
	p_caps.add_argument("--implementing-threshold-minutes", type=int, default=None)
	p_caps.add_argument("--now-ts", type=int, default=None)
	p_caps.set_defaults(func=cmd_concurrency_caps)

	p_lesson = subparsers.add_parser("append-lesson-event", help="Record a lesson event (cause) in orchestrator state, in place")
	p_lesson.add_argument("--state-file", required=True)
	p_lesson.add_argument("--event-json", required=True)
	p_lesson.set_defaults(func=cmd_append_lesson_event)

	p_completion_lessons = subparsers.add_parser("completion-lessons", help="Print the lessons a completed project yields")
	p_completion_lessons.add_argument("--state-file", required=True)
	p_completion_lessons.add_argument("--tracking-issue", required=True)
	p_completion_lessons.set_defaults(func=cmd_completion_lessons)

	p_retired = subparsers.add_parser("retired-conflict-check", help="Classify a PR conflict on retired host-only files (stall recovery reissue)")
	p_retired.add_argument("--support-dir", required=True)
	p_retired.add_argument("--conflict-paths-file", required=True)
	p_retired.add_argument("--base-present-file", required=True)
	p_retired.set_defaults(func=cmd_retired_conflict_check)

	p_extract_branch = subparsers.add_parser(
		"extract-integration-branch",
		help="Print the integration branch declared in an issue body read from stdin",
	)
	p_extract_branch.set_defaults(func=cmd_extract_integration_branch)

	p_triage_target = subparsers.add_parser(
		"check-triage-target-pr",
		help="Print the failing PR number a pipeline-authored ai:check-triage issue body (stdin) names",
	)
	p_triage_target.add_argument("--labels-json", default="[]")
	p_triage_target.add_argument("--author", default="")
	p_triage_target.add_argument("--pipeline-login", default="")
	p_triage_target.set_defaults(func=cmd_check_triage_target_pr)

	p_unrouted = subparsers.add_parser("unrouted-blocked-comments", help="Flag blocked issues whose newest trusted human reply was never routed (JSON on stdin)")
	p_unrouted.add_argument("--grace-minutes", type=int, default=15)
	p_unrouted.add_argument("--max-age-hours", type=int, default=168)
	p_unrouted.add_argument("--now", default="")
	p_unrouted.set_defaults(func=cmd_unrouted_blocked_comments)

	p_late = subparsers.add_parser("plan-late-comments", help="List trusted human comments posted after a plan's comment read (REST comment array on stdin)")
	p_late_source = p_late.add_mutually_exclusive_group(required=True)
	p_late_source.add_argument("--snapshot-comments", default="", help="Comment array the plan run read; comments missing from it are late")
	p_late_source.add_argument("--after", default="", help="ISO timestamp; comments created after it are late")
	p_late.set_defaults(func=cmd_plan_late_comments)

	p_owner_approval = subparsers.add_parser("owner-approval-check", help="Whether an /approved comment may start implementation on an ai:owner-approval-required issue (REST comment array on stdin; JSON on stdout)")
	p_owner_approval.add_argument("--comment-id", required=True, help="Id of the /approved comment that triggered implement")
	p_owner_approval.set_defaults(func=cmd_owner_approval_check)

	p_augment = subparsers.add_parser("augment-files-touched", help="Append affected tests and companions from the pre-push gate module to each issue's files_touched (fail-open)")
	p_augment.add_argument("--decomposition", required=True)
	p_augment.add_argument("--repo-root", default=".")
	p_augment.add_argument("--gate-module", required=True)
	p_augment.add_argument("--timeout-secs", type=int, default=PREPUSH_AUGMENT_DEFAULT_TIMEOUT_SECS)
	p_augment.add_argument("--write-back", action="store_true", help="Atomically write the augmented decomposition back to --decomposition")
	p_augment.set_defaults(func=cmd_augment_files_touched)

	p_expected = subparsers.add_parser("render-expected-files", help="Render the advisory Expected files section for a JSON array of paths ('-' reads stdin)")
	p_expected.add_argument("--paths-json-file", required=True)
	p_expected.set_defaults(func=cmd_render_expected_files)

	# Issue #11135: judge skip of plan items closed as not planned / superseded.
	p_judge_skip = subparsers.add_parser("judge-skip-items", help="Print the plan items the project judge must not report (closed as not planned or superseded); fail-open")
	p_judge_skip.add_argument("--state-file", required=True)
	p_judge_skip.add_argument("--state-reasons-json", default="{}", help='{"<issue>": "<lowercased stateReason>"}')
	p_judge_skip.add_argument("--doc-file", action="append", default=[], help="Project body / plan doc to scan (repeatable)")
	p_judge_skip.add_argument("--plan-checkout", default="", help="Checkout root; `Path: docs/*.md` references in the doc files are read from it (max 3)")
	p_judge_skip.add_argument("--plan-ref", default="", help="Read the referenced plan docs from this git ref in --plan-checkout (e.g. the default branch) instead of the working tree")
	p_judge_skip.set_defaults(func=cmd_judge_skip_items)

	p_judge_filter = subparsers.add_parser("judge-filter-skipped", help="Drop judge new_issues naming a skipped plan item (judge JSON on stdin); fail-open")
	p_judge_filter.add_argument("--skip-json", default="[]")
	p_judge_filter.set_defaults(func=cmd_judge_filter_skipped)

	# Plan drift watch / plan security gate (issue #10944).
	p_psd = subparsers.add_parser("plan-section-diff", help="Compare two plan texts by ##/### section (JSON on stdout)")
	p_psd.add_argument("--old-file", required=True)
	p_psd.add_argument("--new-file", required=True)
	p_psd.add_argument("--open-security-finding", action="store_true")
	p_psd.set_defaults(func=cmd_plan_section_diff)

	p_pda = subparsers.add_parser("plan-drift-actions", help="Per-wave-entry actions for one plan change (JSON on stdout)")
	p_pda.add_argument("--state", required=True, help="State JSON file ('-' reads stdin)")
	p_pda.add_argument("--diff-json", required=True, help="plan-section-diff output file")
	p_pda.add_argument("--phases-json", default="", help="{issue: {labels, open_pr}} file")
	p_pda.add_argument("--plan-ref-idx", type=int, default=0)
	p_pda.add_argument("--new-sha", required=True)
	p_pda.set_defaults(func=cmd_plan_drift_actions)

	p_pdh = subparsers.add_parser("plan-drift-hold-status", help="Plan drift hold status of one issue from its comments (JSON on stdout)")
	p_pdh.add_argument("--comments", required=True, help="Comments JSON file ('-' reads stdin)")
	p_pdh.add_argument("--trusted-login", required=True)
	p_pdh.add_argument("--sha", default="")
	p_pdh.set_defaults(func=cmd_plan_drift_hold_status)

	p_psl = subparsers.add_parser("plan-security-link", help="Trusted high/critical findings naming a plan ref (JSON on stdout)")
	p_psl.add_argument("--findings", required=True, help="REST issues JSON file ('-' reads stdin)")
	p_psl.add_argument("--state", required=True)
	p_psl.add_argument("--trusted-login", required=True)
	p_psl.set_defaults(func=cmd_plan_security_link)

	p_psg = subparsers.add_parser("plan-security-gate", help="Whether the final merge waits on a plan security finding (JSON on stdout)")
	p_psg.add_argument("--state", required=True, help="State JSON file ('-' reads stdin)")
	p_psg.set_defaults(func=cmd_plan_security_gate)

	return parser


def main(argv: list[str] | None = None) -> int:
	parser = build_parser()
	args = parser.parse_args(argv)
	if args.print_integration_ref and getattr(args, "command", None):
		parser.error("--print-integration-ref cannot be combined with a subcommand")
	if args.print_integration_ref:
		try:
			return int(cmd_print_integration_ref(args))
		except IntegrationBranchMissingError:
			return 1
		except (OrchestrateError, ValueError, json.JSONDecodeError) as exc:
			print(f"ORCHESTRATE_ERROR: {exc}", file=sys.stderr)
			return 2
	if not hasattr(args, "func"):
		parser.error("a command is required unless --print-integration-ref is used")

	try:
		return int(args.func(args))
	except (OrchestrateError, ValueError, json.JSONDecodeError) as exc:
		print(f"ORCHESTRATE_ERROR: {exc}", file=sys.stderr)
		return 2


if __name__ == "__main__":
	raise SystemExit(main())
