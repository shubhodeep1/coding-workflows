#!/usr/bin/env python3
"""Extract repository learnings for the memory-maintenance workflow."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

try:
	import ai_memory_lib
	import openrouter_prompt_cache
	from repo_root import repo_root as resolve_repo_root
except ModuleNotFoundError:
	from scripts import ai_memory_lib, openrouter_prompt_cache
	from scripts.repo_root import repo_root as resolve_repo_root


REQUESTED_MODEL = "openai/gpt-6-luna"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
DISCOVERY_FAILURE_EXIT = 10
PROMPT_RENDER_FAILURE_EXIT = 11
MODEL_EXTRACTION_FAILURE_EXIT = 12
# The checkout this script lives in (#12828). The extraction prompt is always
# rendered from here, never from the caller repository passed as --repo-root,
# so a consumer checkout cannot supply render_prompt.sh or the prompt file.
_EXTRACTOR_CHECKOUT_ROOT = Path(__file__).resolve().parent.parent

# Claude engine path (Phase 2 of docs/plans/claude-pool-capacity-tiers-remaining-callers-plan.md).
# AI_ENGINE_RESOLVED_MEMORY_LEARNINGS=claude runs the model through the
# isolated claude_run of the trusted scripts/ai_engine.sh in
# MEMORY_LEARNINGS_SUPPORT_DIR; any other value (default empty) keeps the
# OpenRouter call unchanged.
CLAUDE_ROLE = "MEMORY_LEARNINGS"
# The budget also covers the isolated sandbox's first-use image pull or build
# (codex_isolated_exec.sh build_image); memory_maintenance.yml has no warm-up
# step, and the 10-minute extract step cap leaves room for it.
CLAUDE_RUN_TIMEOUT_SECONDS = 300
CLAUDE_EXIT_FALLBACK = 75
CLAUDE_EXIT_REFUSED = 76
CLAUDE_REFUSED_REASON = "claude_refused"
CLAUDE_FAILED_REASON = "claude_failed"
CLAUDE_SYSTEM_TEXT = (
	"You extract repository learnings. Reply with only the JSON array the task asks for. Use no tools."
)
# claude_run needs none of these; they never reach its process.
_CLAUDE_ENV_DROP = (
	"CODEX_ISOLATED_ROOT",
	"CODEX_ISOLATED_MODE",
	"GH_TOKEN",
	"GITHUB_TOKEN",
	"OPENROUTER_API_KEY",
	"TG_BOT_SECRET",
	"TG_CHAT_ID",
	"TG_ADMIN_CHAT_ID",
)
_CLAUDE_RUN_SCRIPT = 'source "$1/ai_engine.sh" && claude_run MEMORY_LEARNINGS "$2" "$3" "$4"'


class DiscoveryFailure(RuntimeError):
	"""Merged-summary discovery or source-output writing failed."""


class PromptRenderFailure(RuntimeError):
	"""The existing prompt renderer could not prepare the request."""


class ModelExtractionFailure(RuntimeError):
	"""The OpenRouter request, response, or normalized output failed."""


def _load_json(path: Path) -> dict[str, Any] | None:
	try:
		payload = json.loads(path.read_text(encoding="utf-8"))
	except (OSError, ValueError, json.JSONDecodeError):
		return None
	return payload if isinstance(payload, dict) else None


def _issue_number_for_record(record: dict[str, Any]) -> int | None:
	lineage = record.get("lineage") or {}
	scope = record.get("scope") or {}
	raw_issue_number = lineage.get("issue_number")
	if raw_issue_number is None:
		raw_issue_number = scope.get("issue_number")
	try:
		return int(raw_issue_number)
	except (TypeError, ValueError):
		return None


def discover_merged_learnings(repository_root: Path) -> dict[str, Any]:
	"""Return the bounded merged-task source payload used by the prompt."""
	branch_dir: Path | None = None
	try:
		branch_dir = ai_memory_lib.read_memory_root_from_branch(
			repository_root,
			memory_branch=os.getenv("AI_MEMORY_BRANCH", "ai-memory"),
			memory_root_relative=os.getenv("AI_MEMORY_ROOT", "ai-memory"),
		)
		memory_root = ai_memory_lib.resolve_memory_root_dir(
			branch_dir,
			os.getenv("AI_MEMORY_ROOT", "ai-memory"),
		)

		task_summary_records_by_issue: dict[int, dict[str, Any]] = {}

		def consider_record(record: dict[str, Any]) -> None:
			if str(record.get("category") or "").strip().lower() != "task_summaries":
				return
			status = str(record.get("status") or "").strip().lower()
			if status not in {"active", "candidate", "promoted"}:
				return
			issue_number = _issue_number_for_record(record)
			if issue_number is None:
				return
			summary = str(record.get("summary") or "").strip()
			details = str(record.get("details") or "").strip()
			if not summary or not details:
				return
			timestamps = record.get("timestamps") or {}
			sort_key = (
				1 if status == "active" else 0,
				str(timestamps.get("promoted_at") or timestamps.get("created_at") or ""),
				float(record.get("confidence") or 0.0),
				str(record.get("record_id") or ""),
			)
			candidate = {
				"record_id": str(record.get("record_id") or ""),
				"summary": summary,
				"details": details[:1500],
				"confidence": float(record.get("confidence") or 0.0),
				"sort_key": sort_key,
			}
			existing = task_summary_records_by_issue.get(issue_number)
			if existing is None or candidate["sort_key"] > existing["sort_key"]:
				task_summary_records_by_issue[issue_number] = candidate

		canonical_dir = memory_root / "global" / "canonical"
		for record_path in sorted(canonical_dir.rglob("*.json")):
			payload = _load_json(record_path)
			if payload is not None:
				consider_record(payload)

		for record_path in sorted((memory_root / "tasks").glob("issue-*/candidates/*.json")):
			payload = _load_json(record_path)
			if payload is not None:
				consider_record(payload)

		merged_items: list[dict[str, Any]] = []
		# The reusable workflow still runs on the existing monthly scheduler.
		# Until cadence changes, sample a bounded set of recent merged tasks
		# instead of assuming a 24h-only extraction window.
		for lineage_path in sorted((memory_root / "tasks").glob("issue-*/lineage/task_lineage.v1.json")):
			lineage = _load_json(lineage_path)
			if not isinstance(lineage, dict) or lineage.get("state") != "merged":
				continue
			try:
				issue_number = int(lineage.get("issue_number"))
			except (TypeError, ValueError):
				continue
			summary_record = task_summary_records_by_issue.get(issue_number)
			if summary_record is None:
				continue

			prs = lineage.get("prs") or []
			pr_entry = prs[-1] if prs else {}
			run_ids: list[str] = []
			for run_entry in lineage.get("runs") or []:
				run_id = str((run_entry or {}).get("run_id") or "").strip()
				if run_id:
					run_ids.append(run_id)

			merged_items.append(
				{
					"issue_number": issue_number,
					"issue_url": str(lineage.get("issue_url") or ""),
					"pr_number": pr_entry.get("pr_number"),
					"pr_url": str(pr_entry.get("url") or ""),
					"merged_at": str(lineage.get("updated_at") or ""),
					"task_summary": summary_record["summary"],
					"task_details": summary_record["details"],
					"task_confidence": summary_record["confidence"],
					"source_record_id": summary_record["record_id"],
					"source_run_ids": run_ids[-3:],
				}
			)

		merged_items.sort(
			key=lambda item: (str(item.get("merged_at") or ""), int(item.get("issue_number") or 0)),
			reverse=True,
		)
		merged_items = merged_items[:12]

		source_refs: list[str] = []
		for item in merged_items:
			for ref in (item.get("issue_url"), item.get("pr_url")):
				if isinstance(ref, str) and ref and ref not in source_refs:
					source_refs.append(ref)

		return {
			"source_refs": source_refs[:10],
			"items": merged_items,
		}
	finally:
		if branch_dir is not None:
			shutil.rmtree(branch_dir, ignore_errors=True)


def render_extraction_prompt(repository_root: Path, source_items: list[dict[str, Any]]) -> str:
	"""Render the existing extraction prompt with the discovered source items.

	``render_prompt.sh`` and ``mode-extract-learnings.txt`` come from the
	extractor's own checkout, and the renderer runs with that checkout as its
	working directory, because ``render_prompt.py`` reads contract and
	reference files from ``Path.cwd()``. ``repository_root`` is not read: it
	is kept for call compatibility, and discovery uses its own argument
	(#12828).
	"""
	render_environment = os.environ.copy()
	render_environment["LEARNINGS_SOURCE_JSON"] = json.dumps(
		source_items,
		ensure_ascii=False,
		separators=(",", ":"),
	)
	render_script_path = _EXTRACTOR_CHECKOUT_ROOT / "scripts" / "render_prompt.sh"
	extraction_prompt_path = _EXTRACTOR_CHECKOUT_ROOT / "prompts" / "mode-extract-learnings.txt"
	for required_render_path in (render_script_path, extraction_prompt_path):
		if required_render_path.is_symlink() or not required_render_path.is_file():
			raise PromptRenderFailure("prompt render failed: extractor checkout incomplete")
	result = subprocess.run(
		[
			"bash",
			str(render_script_path),
			str(extraction_prompt_path),
		],
		cwd=_EXTRACTOR_CHECKOUT_ROOT,
		env=render_environment,
		text=True,
		capture_output=True,
		check=False,
	)
	if result.returncode != 0:
		render_error_tail = " ".join((result.stderr or "").split())[-2000:]
		if render_error_tail:
			raise PromptRenderFailure(f"prompt render failed: {render_error_tail}")
		raise PromptRenderFailure("prompt render failed")
	return result.stdout


def _strip_code_fences(text: str) -> str:
	stripped = text.strip()
	if not stripped.startswith("```"):
		return stripped
	lines = [line for line in stripped.splitlines() if not line.strip().startswith("```")]
	return "\n".join(lines).strip()


def normalize_model_output(content: str) -> list[dict[str, object]]:
	"""Normalize the model response to the existing bounded learning shape."""
	parsed = json.loads(_strip_code_fences(content) or "[]")
	if not isinstance(parsed, list):
		raise ValueError("repository learnings extractor response must be a JSON array")

	normalized: list[dict[str, object]] = []
	for item in parsed:
		if not isinstance(item, dict):
			continue
		summary = " ".join(str(item.get("summary") or "").split()).strip()
		details = str(item.get("details") or "").strip()
		try:
			confidence = float(item.get("confidence"))
		except (TypeError, ValueError):
			continue
		if not summary or not details:
			continue
		normalized.append(
			{
				"summary": summary[:500],
				"details": details[:12000],
				"confidence": round(max(0.6, min(confidence, 0.95)), 2),
			}
		)
		if len(normalized) >= 5:
			break
	return normalized


def request_extracted_learnings(prompt: str) -> list[dict[str, object]]:
	"""Call OpenRouter, emit safe usage telemetry, and normalize its content."""
	openrouter_api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
	if not openrouter_api_key:
		raise ModelExtractionFailure("OPENROUTER_API_KEY is required")
	request_payload = json.dumps(
		{
			"model": REQUESTED_MODEL,
			"messages": [{"role": "user", "content": prompt}],
			"temperature": 0.0,
			"max_tokens": 1200,
		}
	).encode("utf-8")
	request = urllib.request.Request(
		OPENROUTER_URL,
		data=request_payload,
		headers={
			"Authorization": f"Bearer {openrouter_api_key}",
			"Content-Type": "application/json",
		},
		method="POST",
	)

	with urllib.request.urlopen(request, timeout=120) as response:
		raw_response = json.loads(response.read().decode("utf-8"))
	if not isinstance(raw_response, dict):
		raise ValueError("repository learnings extractor response must be a JSON object")

	response_model = raw_response.get("model")
	if not isinstance(response_model, str) or not response_model.strip():
		response_model = REQUESTED_MODEL
	usage_formatter = getattr(openrouter_prompt_cache, "format_openrouter_usage_line", None)
	if not callable(usage_formatter):
		raise RuntimeError("format_openrouter_usage_line is unavailable")
	print(
		usage_formatter(
			raw_response.get("usage"),
			model=response_model,
			phase="memory-maintenance",
			call_label="extract-repository-learnings",
			cache_enabled=not openrouter_prompt_cache.is_cache_disabled(),
			cache_breakpoint_enabled=None,
			cache_breakpoint_fallback_retry=None,
		),
		file=sys.stderr,
	)

	choices = raw_response.get("choices")
	if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
		raise ValueError("repository learnings extractor choices[0] must be an object")
	message = choices[0].get("message")
	if not isinstance(message, dict):
		raise ValueError("repository learnings extractor choice message must be an object")
	content = str(message.get("content") or "")
	return normalize_model_output(content)


def _print_claude_usage(outcome: str, exit_label: str) -> None:
	"""One usage line for the Claude path; never prompt or output content."""
	print(
		"INFO: claude usage phase=memory-maintenance call_label=extract-repository-learnings "
		f"engine=claude outcome={outcome} exit={exit_label}",
		file=sys.stderr,
	)


def request_extracted_learnings_claude(prompt: str, support_dir: str) -> list[dict[str, object]]:
	"""Run the extraction prompt through the isolated ``claude_run``.

	Exit 0 parses the reply with ``normalize_model_output``; exit 75 (Claude
	unavailable) runs the unchanged OpenRouter call; exit 76 raises
	``claude_refused``; any other exit or a timeout raises ``claude_failed``.
	A support dir that is not absolute or is a symlink, or whose
	``ai_engine.sh`` is a symlink or not a regular file, fails closed as
	``claude_failed``.
	"""
	support_path = Path(support_dir) if support_dir else None
	engine_script = support_path / "ai_engine.sh" if support_path is not None else None
	if (
		support_path is None
		or not support_path.is_absolute()
		or support_path.is_symlink()
		or engine_script is None
		or engine_script.is_symlink()
		or not engine_script.is_file()
	):
		_print_claude_usage(CLAUDE_FAILED_REASON, "support_missing")
		raise ModelExtractionFailure(CLAUDE_FAILED_REASON)

	with tempfile.TemporaryDirectory(prefix="memory-learnings-claude-") as tmp:
		tmp_path = Path(tmp)
		prompt_path = tmp_path / "prompt.md"
		prompt_path.write_text(
			"## System\n\n" + CLAUDE_SYSTEM_TEXT + "\n\n## Task\n\n" + prompt + "\n",
			encoding="utf-8",
		)
		workdir = tmp_path / "workdir"
		workdir.mkdir()
		output_path = tmp_path / "output.txt"
		child_env = {key: value for key, value in os.environ.items() if key not in _CLAUDE_ENV_DROP}
		command = [
			"timeout",
			"--kill-after=30s",
			str(CLAUDE_RUN_TIMEOUT_SECONDS),
			"env",
			"-u",
			"CODEX_ISOLATED_ROOT",
			"-u",
			"CODEX_ISOLATED_MODE",
			"bash",
			"-c",
			_CLAUDE_RUN_SCRIPT,
			"memory-learnings-claude",
			str(support_path),
			str(prompt_path),
			str(output_path),
			str(workdir),
		]
		try:
			result = subprocess.run(
				command,
				env=child_env,
				stdin=subprocess.DEVNULL,
				timeout=CLAUDE_RUN_TIMEOUT_SECONDS + 45,
				check=False,
			)
		except subprocess.TimeoutExpired as exc:
			_print_claude_usage(CLAUDE_FAILED_REASON, "timeout")
			raise ModelExtractionFailure(CLAUDE_FAILED_REASON) from exc
		except OSError as exc:
			_print_claude_usage(CLAUDE_FAILED_REASON, "spawn_failed")
			raise ModelExtractionFailure(CLAUDE_FAILED_REASON) from exc

		exit_code = result.returncode
		if exit_code == 0:
			try:
				learnings = normalize_model_output(output_path.read_text(encoding="utf-8"))
			except (OSError, ValueError) as exc:
				_print_claude_usage(CLAUDE_FAILED_REASON, "0")
				raise ModelExtractionFailure(CLAUDE_FAILED_REASON) from exc
			_print_claude_usage("ok", "0")
			return learnings
		if exit_code == CLAUDE_EXIT_FALLBACK:
			_print_claude_usage("fallback", str(exit_code))
			return request_extracted_learnings(prompt)
		if exit_code == CLAUDE_EXIT_REFUSED:
			_print_claude_usage(CLAUDE_REFUSED_REASON, str(exit_code))
			raise ModelExtractionFailure(CLAUDE_REFUSED_REASON)
		_print_claude_usage(CLAUDE_FAILED_REASON, str(exit_code))
		raise ModelExtractionFailure(CLAUDE_FAILED_REASON)


def _resolved_engine() -> str:
	"""``claude`` only for AI_ENGINE_RESOLVED_MEMORY_LEARNINGS=claude; else ``codex``."""
	value = os.environ.get("AI_ENGINE_RESOLVED_MEMORY_LEARNINGS", "").strip().lower()
	return "claude" if value == "claude" else "codex"


def _write_json(path: Path, payload: Any, *, sort_keys: bool = False) -> None:
	path.write_text(
		json.dumps(payload, ensure_ascii=True, sort_keys=sort_keys),
		encoding="utf-8",
	)


def run_extraction(
	repository_root: Path,
	source_output: Path,
	learning_output: Path,
	*,
	prompt_root: Path | None = None,
) -> None:
	"""Run all extraction stages, raising a stage-specific failure on error.

	``repository_root`` is the repository whose memory branch is read.
	``prompt_root`` is kept for call compatibility and has no effect: the
	prompt always renders from this script's own checkout
	(``_EXTRACTOR_CHECKOUT_ROOT``, #12828), so a consumer checkout passed as
	``repository_root`` (issue #12826) never supplies the renderer or the
	prompt file.
	"""
	try:
		_write_json(source_output, {"source_refs": [], "items": []}, sort_keys=True)
		_write_json(learning_output, [])
		source_payload = discover_merged_learnings(repository_root)
		_write_json(source_output, source_payload, sort_keys=True)
	except Exception as exc:
		raise DiscoveryFailure("source discovery failed") from exc

	source_items = source_payload.get("items") or []
	if not source_items:
		return

	try:
		prompt = render_extraction_prompt(prompt_root or repository_root, source_items)
	except PromptRenderFailure:
		raise
	except Exception as exc:
		raise PromptRenderFailure("prompt render failed") from exc

	try:
		if _resolved_engine() == "claude":
			normalized_learnings = request_extracted_learnings_claude(
				prompt,
				os.environ.get("MEMORY_LEARNINGS_SUPPORT_DIR", ""),
			)
		else:
			normalized_learnings = request_extracted_learnings(prompt)
		_write_json(learning_output, normalized_learnings)
	except Exception as exc:
		raise ModelExtractionFailure("model extraction failed") from exc


def main() -> int:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--source-output", required=True, type=Path)
	parser.add_argument("--learning-output", required=True, type=Path)
	# Optional caller repository (issue #12826): memory is read from this
	# checkout's origin. Omitted, it is this script's own repository (today's
	# behaviour). The prompt always renders from this script's repository.
	parser.add_argument("--repo-root", type=Path, default=None)
	args = parser.parse_args()

	try:
		script_repository_root = resolve_repo_root()
		memory_repository_root = script_repository_root
		if args.repo_root is not None:
			try:
				caller_repository_root = args.repo_root.resolve()
			except (OSError, RuntimeError):
				caller_repository_root = None
			if caller_repository_root is None or not caller_repository_root.is_dir():
				print("memory_maintenance_extract_learnings: repo_root_invalid", file=sys.stderr)
				return DISCOVERY_FAILURE_EXIT
			memory_repository_root = caller_repository_root
		run_extraction(
			memory_repository_root,
			args.source_output,
			args.learning_output,
			prompt_root=script_repository_root,
		)
	except DiscoveryFailure:
		print("memory_maintenance_extract_learnings: source_discovery_failed", file=sys.stderr)
		return DISCOVERY_FAILURE_EXIT
	except PromptRenderFailure as exc:
		prompt_render_detail = str(exc)
		if prompt_render_detail and prompt_render_detail != "prompt render failed":
			print(
				f"memory_maintenance_extract_learnings: prompt_render_failed: {prompt_render_detail}",
				file=sys.stderr,
			)
		else:
			print("memory_maintenance_extract_learnings: prompt_render_failed", file=sys.stderr)
		return PROMPT_RENDER_FAILURE_EXIT
	except ModelExtractionFailure as exc:
		print("memory_maintenance_extract_learnings: model_extraction_failed", file=sys.stderr)
		claude_cause = exc.__cause__
		if isinstance(claude_cause, ModelExtractionFailure) and str(claude_cause) in (
			CLAUDE_REFUSED_REASON,
			CLAUDE_FAILED_REASON,
		):
			print(f"memory_maintenance_extract_learnings: {claude_cause}", file=sys.stderr)
		return MODEL_EXTRACTION_FAILURE_EXIT
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
