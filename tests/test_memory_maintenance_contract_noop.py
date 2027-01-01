#!/usr/bin/env python3
"""Contract checks for memory-maintenance extraction and Codex no-op semantics."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import memory_maintenance_extract_learnings as extractor


REPO_ROOT = Path(__file__).resolve().parent.parent
WF_PATH = REPO_ROOT / ".github" / "workflows" / "memory_maintenance.yml"
RELEASE_WF_PATH = REPO_ROOT / ".github" / "workflows" / "test-and-mark-stable.yml"


def _workflow_text() -> str:
	return WF_PATH.read_text(encoding="utf-8")


def _job_timeout_minutes(job: dict[str, Any]) -> int:
	# A plain integer on every run (issue #11767 kept it one):
	# tests/test_cw_do_overflow_contract.py reads it with int(), and the
	# release-gate hierarchy below allows at most 24.
	value = job["timeout-minutes"]
	assert isinstance(value, int), value
	return value


def test_job_timeout_is_a_plain_integer() -> None:
	job = yaml.safe_load(_workflow_text())["jobs"]["memory_maintenance"]
	assert _job_timeout_minutes(job) == 20


def test_memory_maintenance_declares_codex_contract_noop() -> None:
	wf = _workflow_text()
	assert "batch_noop" in wf
	assert "codex_contract_noop" in wf
	assert "no_codex_execution_path" in wf


def test_extraction_workflow_is_automatic_short_and_fail_open() -> None:
	wf = _workflow_text()
	yaml.safe_load(wf)
	step_start = wf.index("      - name: Extract repository learnings (fail-open)")
	step_end = wf.index("      - name: Run memory compaction", step_start)
	extraction_step = wf[step_start:step_end]

	extractor_call = 'python3 "${learnings_support_scripts}/memory_maintenance_extract_learnings.py"'
	assert "continue-on-error: true" in extraction_step
	assert extractor_call in extraction_step
	assert "python3 - <<" not in extraction_step
	disabled_notice_index = extraction_step.index("Repository learnings extraction disabled")
	helper_index = extraction_step.index(extractor_call)
	assert disabled_notice_index < helper_index
	assert "exit 0" in extraction_step[disabled_notice_index:helper_index]
	assert f"{extractor.MODEL_EXTRACTION_FAILURE_EXIT})" in extraction_step
	assert "Repository learnings model extraction failed; continuing without extraction" in extraction_step


def test_extraction_step_has_step_timeout() -> None:
	memory_workflow = yaml.safe_load(_workflow_text())
	job = memory_workflow["jobs"]["memory_maintenance"]
	extraction_steps = [
		step
		for step in job["steps"]
		if step.get("name") == "Extract repository learnings (fail-open)"
	]
	assert len(extraction_steps) == 1
	extraction_step = extraction_steps[0]
	assert extraction_step["timeout-minutes"] == 10
	assert extraction_step["continue-on-error"] is True
	assert _job_timeout_minutes(job) == 20


def test_checkout_repository_is_shallow() -> None:
	# Run 51375065883: fetch-depth: 0 fetched every ref (~11,700) in 814 s and
	# the job was cancelled at its 20-minute limit. No step reads history;
	# scripts/ai_memory.py makes its own clone from the origin URL.
	job = yaml.safe_load(_workflow_text())["jobs"]["memory_maintenance"]
	checkout_steps = [
		step
		for step in job["steps"]
		if step.get("name") == "Checkout repository"
	]
	assert len(checkout_steps) == 1
	checkout_with = checkout_steps[0]["with"]
	assert checkout_with["fetch-depth"] == 1
	assert checkout_with["ref"] == "${{ steps.promote_candidate_ref.outputs.ref }}"
	assert checkout_with["token"] == "${{ secrets.GH_PAT }}"


def test_memory_steps_forward_single_branch_clone_switch() -> None:
	# The off switch is read from os.environ, so both memory-writing steps map
	# the repository variable; an empty value keeps the fast path on (#8295).
	job = yaml.safe_load(_workflow_text())["jobs"]["memory_maintenance"]
	steps = {step.get("name"): step for step in job["steps"]}
	for name in ("Extract repository learnings (fail-open)", "Run memory compaction"):
		assert steps[name]["env"]["AI_MEMORY_SINGLE_BRANCH_CLONE_ENABLED"] == (
			"${{ vars.AI_MEMORY_SINGLE_BRANCH_CLONE_ENABLED || '' }}"
		)


def test_extraction_step_timeout_leaves_room_for_compaction() -> None:
	# Run 40752760153: the fail-open extraction step had no step cap, ran into
	# the 20-minute job timeout, and the whole job was cancelled.
	memory_workflow = yaml.safe_load(_workflow_text())
	job = memory_workflow["jobs"]["memory_maintenance"]
	step_names = [step.get("name") for step in job["steps"]]
	extraction_index = step_names.index("Extract repository learnings (fail-open)")
	compaction_index = step_names.index("Run memory compaction")
	extraction_step = job["steps"][extraction_index]

	assert extraction_index < compaction_index
	assert extraction_step["continue-on-error"] is True
	step_timeout_minutes = extraction_step["timeout-minutes"]
	assert isinstance(step_timeout_minutes, int)
	assert step_timeout_minutes < _job_timeout_minutes(job)
	assert _job_timeout_minutes(job) - step_timeout_minutes >= 8


def test_memory_maintenance_timeout_hierarchy() -> None:
	memory_workflow = yaml.safe_load(_workflow_text())
	release_workflow = yaml.safe_load(RELEASE_WF_PATH.read_text(encoding="utf-8"))
	child_timeout_minutes = _job_timeout_minutes(memory_workflow["jobs"]["memory_maintenance"])
	orphan_job = release_workflow["jobs"]["orphan-workflows-test"]
	dispatch_steps = [
		step
		for step in orphan_job["steps"]
		if step.get("id") == "dispatch_memory_maintenance"
	]
	assert len(dispatch_steps) == 1
	dispatch_step = dispatch_steps[0]
	registration_timeout_match = re.search(
		r"--registration-timeout-secs\s+(\d+)", dispatch_step["run"]
	)
	assert registration_timeout_match is not None
	registration_timeout_seconds = int(registration_timeout_match.group(1))
	watcher_timeout_match = re.search(
		r"--completion-timeout-secs\s+(\d+)", dispatch_step["run"]
	)
	assert watcher_timeout_match is not None
	watcher_timeout_seconds = int(watcher_timeout_match.group(1))
	dispatch_timeout_minutes = dispatch_step["timeout-minutes"]
	orphan_timeout_minutes = orphan_job["timeout-minutes"]

	assert child_timeout_minutes >= 20
	assert registration_timeout_seconds + child_timeout_minutes * 60 < watcher_timeout_seconds
	assert watcher_timeout_seconds < dispatch_timeout_minutes * 60
	assert dispatch_timeout_minutes < orphan_timeout_minutes


def test_empty_source_writes_empty_artifacts_without_render_or_request(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	source_output = tmp_path / "source.json"
	learning_output = tmp_path / "learnings.json"
	monkeypatch.setattr(
		extractor,
		"discover_merged_learnings",
		lambda _repository_root: {"source_refs": [], "items": []},
	)

	def unexpected_call(*_args: Any, **_kwargs: Any) -> None:
		raise AssertionError("empty source must not render a prompt or call OpenRouter")

	monkeypatch.setattr(extractor, "render_extraction_prompt", unexpected_call)
	monkeypatch.setattr(extractor, "request_extracted_learnings", unexpected_call)

	extractor.run_extraction(tmp_path, source_output, learning_output)

	assert json.loads(source_output.read_text(encoding="utf-8")) == {
		"source_refs": [],
		"items": [],
	}
	assert json.loads(learning_output.read_text(encoding="utf-8")) == []


class _FakeResponse:
	def __init__(self, payload: dict[str, Any]) -> None:
		self.payload = payload

	def __enter__(self) -> _FakeResponse:
		return self

	def __exit__(self, *_args: Any) -> None:
		return None

	def read(self) -> bytes:
		return json.dumps(self.payload).encode("utf-8")


def _write_json(path: Path, payload: Any) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(json.dumps(payload), encoding="utf-8")


def _build_memory_checkout(tmp_path: Path) -> Path:
	branch_dir = tmp_path / "memory-checkout"
	memory_root = branch_dir / "ai-memory"
	for issue_number in range(1, 14):
		_write_json(
			memory_root / "global" / "canonical" / f"active-{issue_number}.json",
			{
				"category": "task_summaries",
				"status": "active",
				"lineage": {"issue_number": issue_number},
				"summary": f"Active summary {issue_number}",
				"details": f"details-{issue_number}-" + ("x" * 1600),
				"confidence": 0.8,
				"record_id": f"active-{issue_number}",
				"timestamps": {"created_at": f"2026-08-{issue_number:02d}T00:00:00Z"},
			},
		)
		_write_json(
			memory_root / "tasks" / f"issue-{issue_number}" / "lineage" / "task_lineage.v1.json",
			{
				"state": "merged",
				"issue_number": issue_number,
				"issue_url": f"https://example.test/issues/{issue_number}",
				"prs": [
					{
						"pr_number": 100 + issue_number,
						"url": f"https://example.test/pulls/{100 + issue_number}",
					}
				],
				"runs": [{"run_id": f"run-{issue_number}-{index}"} for index in range(1, 5)],
				"updated_at": f"2026-08-{issue_number:02d}T12:00:00Z",
			},
		)

	_write_json(
		memory_root / "tasks" / "issue-13" / "candidates" / "newer.json",
		{
			"category": "task_summaries",
			"status": "candidate",
			"scope": {"issue_number": 13},
			"summary": "Candidate must not replace active",
			"details": "candidate details",
			"confidence": 0.99,
			"record_id": "candidate-13",
			"timestamps": {"created_at": "2099-01-01T00:00:00Z"},
		},
	)
	return branch_dir


def test_success_preserves_discovery_request_normalization_and_telemetry(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	branch_dir = _build_memory_checkout(tmp_path)
	monkeypatch.setattr(
		extractor.ai_memory_lib,
		"read_memory_root_from_branch",
		lambda *_args, **_kwargs: branch_dir,
	)
	monkeypatch.setattr(
		extractor.ai_memory_lib,
		"resolve_memory_root_dir",
		lambda checkout_path, root_relative: checkout_path / root_relative,
	)

	render_calls: list[dict[str, Any]] = []

	def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
		render_calls.append({"command": command, **kwargs})
		return subprocess.CompletedProcess(command, 0, stdout="rendered prompt", stderr="")

	monkeypatch.setattr(extractor.subprocess, "run", fake_run)
	model_items = [
		{
			"summary": "  alpha\n beta  " if index == 0 else f"summary-{index}" + ("s" * 600),
			"details": f"details-{index}" + ("d" * 12050),
			"confidence": [0.2, 0.999, 0.876, 0.7, 0.8, 0.9][index],
		}
		for index in range(6)
	]
	response_payload = {
		"model": "provider/response-model",
		"usage": {"prompt_tokens": 123, "completion_tokens": 45, "total_tokens": 168},
		"choices": [{"message": {"content": json.dumps(model_items)}}],
	}
	request_calls: list[dict[str, Any]] = []

	def fake_urlopen(request: urllib.request.Request, *, timeout: int) -> _FakeResponse:
		request_calls.append({"request": request, "timeout": timeout})
		return _FakeResponse(response_payload)

	monkeypatch.setattr(extractor.urllib.request, "urlopen", fake_urlopen)
	usage_calls: list[dict[str, Any]] = []
	assert callable(extractor.openrouter_prompt_cache.format_openrouter_usage_line)

	def fake_usage_formatter(usage: dict[str, Any], **kwargs: Any) -> str:
		usage_calls.append({"usage": usage, **kwargs})
		return (
			"INFO: openrouter usage phase=memory-maintenance "
			"call=extract-repository-learnings model=provider/response-model"
		)

	monkeypatch.setattr(
		extractor.openrouter_prompt_cache,
		"format_openrouter_usage_line",
		fake_usage_formatter,
		raising=False,
	)
	monkeypatch.setattr(extractor.openrouter_prompt_cache, "is_cache_disabled", lambda: False)
	monkeypatch.setenv("OPENROUTER_API_KEY", "super-secret-api-key")

	source_output = tmp_path / "source.json"
	learning_output = tmp_path / "learnings.json"
	extractor.run_extraction(tmp_path, source_output, learning_output)

	source_payload = json.loads(source_output.read_text(encoding="utf-8"))
	assert [item["issue_number"] for item in source_payload["items"]] == list(range(13, 1, -1))
	assert source_payload["items"][0]["task_summary"] == "Active summary 13"
	assert len(source_payload["items"][0]["task_details"]) == 1500
	assert source_payload["items"][0]["source_run_ids"] == ["run-13-2", "run-13-3", "run-13-4"]
	assert source_payload["source_refs"] == [
		ref
		for issue_number in range(13, 8, -1)
		for ref in (
			f"https://example.test/issues/{issue_number}",
			f"https://example.test/pulls/{100 + issue_number}",
		)
	]
	assert not branch_dir.exists()

	assert len(render_calls) == 1
	extractor_checkout = Path(extractor.__file__).resolve().parent.parent
	assert render_calls[0]["command"] == [
		"bash",
		str(extractor_checkout / "scripts" / "render_prompt.sh"),
		str(extractor_checkout / "prompts" / "mode-extract-learnings.txt"),
	]
	assert Path(render_calls[0]["cwd"]) == extractor_checkout
	assert json.loads(render_calls[0]["env"]["LEARNINGS_SOURCE_JSON"]) == source_payload["items"]
	assert len(request_calls) == 1
	request_call = request_calls[0]
	request_body = json.loads(request_call["request"].data.decode("utf-8"))
	assert request_call["timeout"] == 120
	assert request_call["request"].full_url == extractor.OPENROUTER_URL
	assert request_call["request"].method == "POST"
	assert request_call["request"].get_header("Authorization") == "Bearer super-secret-api-key"
	assert request_call["request"].get_header("Content-type") == "application/json"
	assert request_body == {
		"model": "openai/gpt-6-luna",
		"messages": [{"role": "user", "content": "rendered prompt"}],
		"temperature": 0.0,
		"max_tokens": 1200,
	}

	learnings = json.loads(learning_output.read_text(encoding="utf-8"))
	assert len(learnings) == 5
	assert learnings[0] == {
		"summary": "alpha beta",
		"details": ("details-0" + ("d" * 12050))[:12000],
		"confidence": 0.6,
	}
	assert len(learnings[1]["summary"]) == 500
	assert learnings[1]["confidence"] == 0.95
	assert learnings[2]["confidence"] == 0.88
	assert usage_calls == [
		{
			"usage": response_payload["usage"],
			"model": "provider/response-model",
			"phase": "memory-maintenance",
			"call_label": "extract-repository-learnings",
			"cache_enabled": True,
			"cache_breakpoint_enabled": None,
			"cache_breakpoint_fallback_retry": None,
		}
	]
	stderr = capsys.readouterr().err
	assert stderr.count("INFO: openrouter usage") == 1
	assert "super-secret-api-key" not in stderr
	assert "rendered prompt" not in stderr


def test_render_uses_extractor_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	# Issue #12828: a caller checkout's prompts/ and scripts/ never reach the renderer.
	caller_root = tmp_path / "caller"
	(caller_root / "prompts").mkdir(parents=True)
	(caller_root / "prompts" / "mode-extract-learnings.txt").write_text("DECOY PROMPT\n", encoding="utf-8")
	render_calls: list[dict[str, Any]] = []

	def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
		render_calls.append({"command": command, **kwargs})
		return subprocess.CompletedProcess(command, 0, stdout="rendered prompt", stderr="")

	monkeypatch.setattr(extractor.subprocess, "run", fake_run)

	assert extractor.render_extraction_prompt(caller_root, [{"id": 1}]) == "rendered prompt"

	extractor_checkout = Path(extractor.__file__).resolve().parent.parent
	assert extractor_checkout != caller_root.resolve()
	assert len(render_calls) == 1
	command = render_calls[0]["command"]
	assert command == [
		"bash",
		str(extractor_checkout / "scripts" / "render_prompt.sh"),
		str(extractor_checkout / "prompts" / "mode-extract-learnings.txt"),
	]
	assert Path(render_calls[0]["cwd"]) == extractor_checkout
	assert all(str(caller_root) not in part for part in command)
	assert Path(command[1]).is_file()
	assert Path(command[2]).is_file()


def _configure_nonempty_extraction(
	monkeypatch: pytest.MonkeyPatch,
	response_payload: dict[str, Any] | None,
) -> None:
	monkeypatch.setattr(
		extractor,
		"discover_merged_learnings",
		lambda _repository_root: {"source_refs": ["https://example.test/issues/1"], "items": [{"id": 1}]},
	)
	monkeypatch.setattr(extractor, "render_extraction_prompt", lambda *_args: "sensitive prompt")
	monkeypatch.setattr(
		extractor.openrouter_prompt_cache,
		"format_openrouter_usage_line",
		lambda *_args, **_kwargs: "INFO: openrouter usage safe-line",
		raising=False,
	)
	monkeypatch.setattr(extractor.openrouter_prompt_cache, "is_cache_disabled", lambda: False)
	monkeypatch.setenv("OPENROUTER_API_KEY", "sensitive-key")
	if response_payload is not None:
		monkeypatch.setattr(
			extractor.urllib.request,
			"urlopen",
			lambda *_args, **_kwargs: _FakeResponse(response_payload),
		)


def test_malformed_model_output_is_classified_without_leaking_content(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	_configure_nonempty_extraction(
		monkeypatch,
		{
			"usage": {"total_tokens": 3},
			"choices": [{"message": {"content": "malformed-sensitive-model-output"}}],
		},
	)
	learning_output = tmp_path / "learnings.json"
	monkeypatch.setattr(extractor, "resolve_repo_root", lambda: tmp_path)
	monkeypatch.setattr(
		sys,
		"argv",
		[
			"memory_maintenance_extract_learnings.py",
			"--source-output",
			str(tmp_path / "source.json"),
			"--learning-output",
			str(learning_output),
		],
	)

	assert extractor.main() == extractor.MODEL_EXTRACTION_FAILURE_EXIT

	assert json.loads(learning_output.read_text(encoding="utf-8")) == []
	stderr = capsys.readouterr().err
	assert stderr.count("INFO: openrouter usage") == 1
	assert "model_extraction_failed" in stderr
	assert "malformed-sensitive-model-output" not in stderr
	assert "sensitive-key" not in stderr


@pytest.mark.parametrize(
	"malformed_choice",
	[None, "unexpected", {"message": None}],
)
def test_malformed_choice_shape_has_specific_error(
	malformed_choice: Any,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	_configure_nonempty_extraction(
		monkeypatch,
		{"choices": [malformed_choice]},
	)
	with pytest.raises(ValueError, match="must be an object"):
		extractor.request_extracted_learnings("sensitive prompt")


def test_request_failure_is_classified_without_promotion_ready_output(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	_configure_nonempty_extraction(monkeypatch, None)

	def fail_request(*_args: Any, **_kwargs: Any) -> None:
		raise urllib.error.URLError("sensitive-request-failure")

	monkeypatch.setattr(extractor.urllib.request, "urlopen", fail_request)
	learning_output = tmp_path / "learnings.json"
	monkeypatch.setattr(extractor, "resolve_repo_root", lambda: tmp_path)
	monkeypatch.setattr(
		sys,
		"argv",
		[
			"memory_maintenance_extract_learnings.py",
			"--source-output",
			str(tmp_path / "source.json"),
			"--learning-output",
			str(learning_output),
		],
	)

	assert extractor.main() == extractor.MODEL_EXTRACTION_FAILURE_EXIT

	assert json.loads(learning_output.read_text(encoding="utf-8")) == []
	stderr = capsys.readouterr().err
	assert "model_extraction_failed" in stderr
	assert "sensitive-request-failure" not in stderr
	assert "sensitive-key" not in stderr


def test_main_repo_root_reads_caller_memory_and_renders_from_script_root(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	# Issue #12826: --repo-root picks the memory repository only; the prompt
	# still renders from the extractor's own (trusted) repository.
	script_root = tmp_path / "script-root"
	script_root.mkdir()
	caller_root = tmp_path / "caller-root"
	caller_root.mkdir()
	discovery_roots: list[Path] = []
	render_roots: list[Path] = []

	def fake_discover(repository_root: Path) -> dict[str, Any]:
		discovery_roots.append(repository_root)
		return {"source_refs": ["https://example.test/issues/1"], "items": [{"id": 1}]}

	def fake_render(repository_root: Path, _source_items: list[dict[str, Any]]) -> str:
		render_roots.append(repository_root)
		return "rendered prompt"

	monkeypatch.setattr(extractor, "resolve_repo_root", lambda: script_root)
	monkeypatch.setattr(extractor, "discover_merged_learnings", fake_discover)
	monkeypatch.setattr(extractor, "render_extraction_prompt", fake_render)
	monkeypatch.delenv("AI_ENGINE_RESOLVED_MEMORY_LEARNINGS", raising=False)
	monkeypatch.setattr(
		extractor,
		"request_extracted_learnings",
		lambda _prompt: [{"summary": "s", "details": "d", "confidence": 0.8}],
	)

	def run_main(extra_args: list[str]) -> int:
		monkeypatch.setattr(
			sys,
			"argv",
			[
				"memory_maintenance_extract_learnings.py",
				"--source-output",
				str(tmp_path / "source.json"),
				"--learning-output",
				str(tmp_path / "learnings.json"),
				*extra_args,
			],
		)
		return extractor.main()

	assert run_main(["--repo-root", str(caller_root)]) == 0
	assert discovery_roots == [caller_root.resolve()]
	assert render_roots == [script_root]
	assert json.loads((tmp_path / "learnings.json").read_text(encoding="utf-8")) == [
		{"summary": "s", "details": "d", "confidence": 0.8}
	]

	discovery_roots.clear()
	render_roots.clear()
	assert run_main([]) == 0
	assert discovery_roots == [script_root]
	assert render_roots == [script_root]

	discovery_roots.clear()
	render_roots.clear()
	capsys.readouterr()
	assert run_main(["--repo-root", str(tmp_path / "absent")]) == extractor.DISCOVERY_FAILURE_EXIT == 10
	assert discovery_roots == []
	assert render_roots == []
	assert "memory_maintenance_extract_learnings: repo_root_invalid" in capsys.readouterr().err


# --- Single-branch memory clone (#8287 / #8295) ---------------------------
# These live here (not in a new test file) because this file is already run by
# .github/workflows/ci.yml and the fix-up scope does not include ci.yml, which
# tests/test_ci_wires_every_test_file.py would require for a new file.

_FAKE_ORIGIN_URL = "https://x-access-token:sekrit-token@example.test/owner/repo"
_MEMORY_BRANCH = "ai-memory"
_FETCH_ARGS = [
	"fetch",
	"--no-tags",
	"origin",
	f"refs/heads/{_MEMORY_BRANCH}:refs/remotes/origin/{_MEMORY_BRANCH}",
]
_CHECKOUT_TRACKING_ARGS = ["checkout", "-B", _MEMORY_BRANCH, f"refs/remotes/origin/{_MEMORY_BRANCH}"]


def _install_fake_git(
	monkeypatch: pytest.MonkeyPatch,
	*,
	single_branch_returncode: int = 0,
	single_branch_stderr: str = "",
	ls_remote_stdout: str = "",
) -> list[dict[str, Any]]:
	memory_lib = extractor.ai_memory_lib
	calls: list[dict[str, Any]] = []
	monkeypatch.setattr(memory_lib, "_resolve_origin_url", lambda _repo_root: _FAKE_ORIGIN_URL)

	def fake_run_git(
		cwd: Path,
		args: list[str],
		check: bool = True,
		**_kwargs: Any,
	) -> subprocess.CompletedProcess[str]:
		calls.append({"cwd": cwd, "args": list(args), "check": check})
		if args[:1] == ["clone"] and "--depth" in args:
			return subprocess.CompletedProcess(
				["git", *args], single_branch_returncode, stdout="", stderr=single_branch_stderr
			)
		if args[:1] == ["ls-remote"]:
			return subprocess.CompletedProcess(["git", *args], 0, stdout=ls_remote_stdout, stderr="")
		return subprocess.CompletedProcess(["git", *args], 0, stdout="", stderr="")

	monkeypatch.setattr(memory_lib, "_run_git", fake_run_git)
	return calls


def _legacy_call_args(clone_dir: str, *, branch_exists: bool) -> list[list[str]]:
	sequence = [
		["clone", "--no-tags", "--quiet", _FAKE_ORIGIN_URL, clone_dir],
		["ls-remote", "--heads", "origin", _MEMORY_BRANCH],
	]
	if branch_exists:
		sequence += [_FETCH_ARGS, _CHECKOUT_TRACKING_ARGS]
	else:
		sequence += [["checkout", "-B", _MEMORY_BRANCH]]
	return sequence


def _probe_args() -> list[str]:
	return ["ls-remote", "--heads", _FAKE_ORIGIN_URL, _MEMORY_BRANCH]


def _shallow_clone_args(clone_dir: str) -> list[str]:
	return [
		"clone",
		"--no-tags",
		"--quiet",
		"--single-branch",
		"--depth",
		"1",
		"--branch",
		_MEMORY_BRANCH,
		_FAKE_ORIGIN_URL,
		clone_dir,
	]


@pytest.mark.parametrize("flag_value", [None, "", "  ", "true", "TRUE", "1", "on"])
def test_single_branch_clone_used_when_flag_on(
	flag_value: str | None,
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	# With the switch on (the default) the write clone is the #8287 depth-1
	# single-branch clone of the memory branch, unchanged from main.
	if flag_value is None:
		monkeypatch.delenv("AI_MEMORY_SINGLE_BRANCH_CLONE_ENABLED", raising=False)
	else:
		monkeypatch.setenv("AI_MEMORY_SINGLE_BRANCH_CLONE_ENABLED", flag_value)
	calls = _install_fake_git(monkeypatch, ls_remote_stdout=f"deadbeef\trefs/heads/{_MEMORY_BRANCH}\n")

	clone_dir = extractor.ai_memory_lib._clone_for_memory_branch(tmp_path, _MEMORY_BRANCH)
	try:
		assert [call["args"] for call in calls] == [
			_probe_args(),
			_shallow_clone_args(str(clone_dir)),
			_CHECKOUT_TRACKING_ARGS,
		]
		assert calls[0]["check"] is False
		assert calls[1]["check"] is False
		assert calls[0]["cwd"] == clone_dir.parent
		assert calls[1]["cwd"] == clone_dir.parent
		assert calls[2]["cwd"] == clone_dir
		assert clone_dir.is_dir()
		assert capsys.readouterr().err == ""
	finally:
		shutil.rmtree(clone_dir, ignore_errors=True)


@pytest.mark.parametrize("branch_on_remote", [True, False])
def test_single_branch_clone_failure_falls_back_to_full_clone(
	branch_on_remote: bool,
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	# A memory branch that does not exist yet skips the shallow clone; a
	# shallow clone that fails falls back to the full clone in a fresh dir.
	monkeypatch.delenv("AI_MEMORY_SINGLE_BRANCH_CLONE_ENABLED", raising=False)
	monkeypatch.delenv("AI_MEMORY_CLONE_DIAGNOSTICS", raising=False)
	ls_remote_stdout = f"deadbeef\trefs/heads/{_MEMORY_BRANCH}\n" if branch_on_remote else ""
	# A non-transient shallow-clone failure: a transient one (403, 429,
	# network) now raises for the read retry instead (issue #10052).
	calls = _install_fake_git(
		monkeypatch,
		single_branch_returncode=128,
		single_branch_stderr="fatal: dumb http transport does not support shallow capabilities\n",
		ls_remote_stdout=ls_remote_stdout,
	)

	clone_dir = extractor.ai_memory_lib._clone_for_memory_branch(tmp_path, _MEMORY_BRANCH)
	try:
		call_args = [call["args"] for call in calls]
		assert call_args[0] == _probe_args()
		if branch_on_remote:
			first_dir = Path(call_args[1][-1])
			assert call_args[1] == _shallow_clone_args(str(first_dir))
			assert first_dir != clone_dir
			assert not first_dir.exists()
			rest = call_args[2:]
		else:
			assert not any("--depth" in args for args in call_args)
			rest = call_args[1:]
		assert rest == _legacy_call_args(str(clone_dir), branch_exists=branch_on_remote)
		assert clone_dir.is_dir()
		# Fallback diagnostics stay off by default: fail-open embedders
		# require an empty stderr.
		assert capsys.readouterr().err == ""
	finally:
		shutil.rmtree(clone_dir, ignore_errors=True)


@pytest.mark.parametrize("flag_value", ["false", "FALSE", "0", "off"])
@pytest.mark.parametrize("branch_exists", [True, False])
def test_flag_off_runs_legacy_full_clone_exactly(
	flag_value: str,
	branch_exists: bool,
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	monkeypatch.setenv("AI_MEMORY_SINGLE_BRANCH_CLONE_ENABLED", flag_value)
	ls_remote_stdout = f"deadbeef\trefs/heads/{_MEMORY_BRANCH}\n" if branch_exists else ""
	calls = _install_fake_git(monkeypatch, ls_remote_stdout=ls_remote_stdout)

	clone_dir = extractor.ai_memory_lib._clone_for_memory_branch(tmp_path, _MEMORY_BRANCH)
	try:
		assert [call["args"] for call in calls] == _legacy_call_args(str(clone_dir), branch_exists=branch_exists)
		assert not any("--single-branch" in call["args"] for call in calls)
		assert "::warning::" not in capsys.readouterr().err
	finally:
		shutil.rmtree(clone_dir, ignore_errors=True)


def test_invalid_flag_value_disables_single_branch_clone_with_warning(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	monkeypatch.setenv("AI_MEMORY_SINGLE_BRANCH_CLONE_ENABLED", "bogus" + ("x" * 200))
	calls = _install_fake_git(monkeypatch)

	clone_dir = extractor.ai_memory_lib._clone_for_memory_branch(tmp_path, _MEMORY_BRANCH)
	try:
		assert [call["args"] for call in calls] == _legacy_call_args(str(clone_dir), branch_exists=False)
		captured = capsys.readouterr()
		warning_lines = [line for line in captured.err.splitlines() if line.startswith("::warning::")]
		assert len(warning_lines) == 1
		assert "AI_MEMORY_SINGLE_BRANCH_CLONE_ENABLED=bogus" in warning_lines[0]
		assert "single-branch memory clone disabled" in warning_lines[0]
		assert "x" * 65 not in warning_lines[0]
		assert captured.out == ""
	finally:
		shutil.rmtree(clone_dir, ignore_errors=True)



# --- Compaction from the trusted support checkout (#12777) -----------------

_COMPACTION_STEP = "Run memory compaction"
_EXTRACT_STEP = "Extract repository learnings (fail-open)"
_TEST_REPOSITORY = "owner/consumer"
_TEST_SERVER_URL = "https://github.example.test"
_TEST_RUN_ID = "424242"
_TEST_RUN_URL = f"{_TEST_SERVER_URL}/{_TEST_REPOSITORY}/actions/runs/{_TEST_RUN_ID}"

_STUB_AI_MEMORY = """import json, os, sys
with open(os.environ["STUB_COMPACT_LOG"], "w", encoding="utf-8") as handle:
	json.dump({"argv": sys.argv[1:], "cwd": os.getcwd(), "tg_secret": "TG_BOT_SECRET" in os.environ}, handle)
sys.exit(int(os.environ.get("STUB_COMPACT_RC", "0")))
"""

# Mimics tg_helpers.sh's cwd-relative gh_helpers.sh fallback.
_STUB_TG_OK = """[ -f scripts/gh_helpers.sh ] && source scripts/gh_helpers.sh
tg_send_msg()
{
	printf '%s|%s\\n' "$1" "$2" >> "${STUB_TG_LOG}"
	return 0
}
"""

_STUB_TG_FAILING = """tg_send_msg()
{
	printf '%s|%s\\n' "$1" "$2" >> "${STUB_TG_LOG}"
	return 1
}
"""

_STUB_TG_BROKEN_SOURCE = "return 7\n"


def _steps_by_name() -> dict[str, dict[str, Any]]:
	job = yaml.safe_load(_workflow_text())["jobs"]["memory_maintenance"]
	return {step.get("name"): step for step in job["steps"]}


def _isolated_git_env(home: Path) -> dict[str, str]:
	return {
		"PATH": "/usr/local/bin:/usr/bin:/bin",
		"HOME": str(home),
		"GIT_CONFIG_GLOBAL": "/dev/null",
		"GIT_CONFIG_NOSYSTEM": "1",
		"GIT_AUTHOR_NAME": "test",
		"GIT_AUTHOR_EMAIL": "test@example.test",
		"GIT_COMMITTER_NAME": "test",
		"GIT_COMMITTER_EMAIL": "test@example.test",
	}


def _build_compaction_workspace(
	tmp_path: Path,
	*,
	layout: str = "ok",
	tg_stub: str = _STUB_TG_OK,
) -> tuple[Path, str]:
	"""A caller checkout without scripts/ai_memory.py and a git support checkout.

	Returns the workspace and the support checkout's HEAD ("" when absent).
	"""
	workspace = tmp_path / "workspace"
	workspace.mkdir()
	(workspace / "README.md").write_text("consumer\n", encoding="utf-8")
	if layout == "missing":
		return workspace, ""
	support = workspace / ".codex-workflow-src"
	scripts_dir = support / "scripts"
	scripts_dir.mkdir(parents=True)
	if layout == "symlink":
		real = tmp_path / "real_ai_memory.py"
		real.write_text(_STUB_AI_MEMORY, encoding="utf-8")
		(scripts_dir / "ai_memory.py").symlink_to(real)
	else:
		(scripts_dir / "ai_memory.py").write_text(_STUB_AI_MEMORY, encoding="utf-8")
	(scripts_dir / "tg_helpers.sh").write_text(tg_stub, encoding="utf-8")
	git_env = _isolated_git_env(tmp_path)
	for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "support"]):
		subprocess.run(["git", *args], cwd=support, env=git_env, check=True, capture_output=True)
	head = subprocess.run(
		["git", "rev-parse", "HEAD"], cwd=support, env=git_env, check=True, capture_output=True, text=True
	).stdout.strip()
	return workspace, head


def _run_compaction_step(
	tmp_path: Path,
	workspace: Path,
	*,
	outcome: str,
	src_ref: str,
	compact_rc: int = 0,
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
	compact_log = tmp_path / "compact.json"
	tg_log = tmp_path / "tg.log"
	env = _isolated_git_env(tmp_path)
	env.update(
		{
			"GITHUB_WORKSPACE": str(workspace),
			"GITHUB_REPOSITORY": _TEST_REPOSITORY,
			"GITHUB_SERVER_URL": _TEST_SERVER_URL,
			"GITHUB_RUN_ID": _TEST_RUN_ID,
			"WORKFLOW_SRC_OUTCOME": outcome,
			"WORKFLOW_SRC_REF": src_ref,
			"BATCH_API_DISABLED": "false",
			"BATCH_API_PROVIDER": "auto",
			"BATCH_API_POLL_TIMEOUT_HOURS": "24",
			"PYTHONDONTWRITEBYTECODE": "1",
			"STUB_COMPACT_LOG": str(compact_log),
			"STUB_COMPACT_RC": str(compact_rc),
			"STUB_TG_LOG": str(tg_log),
			"TG_BOT_SECRET": "dummy-tg-secret",
		}
	)
	result = subprocess.run(
		["bash", "-e", "-c", _steps_by_name()[_COMPACTION_STEP]["run"]],
		cwd=workspace,
		env=env,
		capture_output=True,
		text=True,
		check=False,
	)
	return result, compact_log, tg_log


def _expected_archive_month() -> str:
	# The step's own command, not a Python calculation (same date quirk).
	return subprocess.run(
		["bash", "-c", "date -d 'last month' '+%Y-%m' 2>/dev/null || date -v-1m '+%Y-%m'"],
		check=True,
		capture_output=True,
		text=True,
	).stdout.strip()


def _tg_lines(tg_log: Path) -> list[str]:
	if not tg_log.exists():
		return []
	return tg_log.read_text(encoding="utf-8").splitlines()


def test_compaction_runs_trusted_ai_memory_from_support_checkout(tmp_path: Path) -> None:
	workspace, head = _build_compaction_workspace(tmp_path)
	assert not (workspace / "scripts" / "ai_memory.py").exists()

	result, compact_log, tg_log = _run_compaction_step(tmp_path, workspace, outcome="success", src_ref=head)

	assert result.returncode == 0, result.stdout + result.stderr
	call = json.loads(compact_log.read_text(encoding="utf-8"))
	assert call["argv"] == ["compact", "--month", _expected_archive_month(), "--prune", "true"]
	assert Path(call["cwd"]).resolve() == workspace.resolve()
	assert call["tg_secret"] is False
	assert _tg_lines(tg_log) == []
	assert "::error::" not in result.stdout + result.stderr
	assert "codex_contract_noop" in result.stdout


def test_compaction_accepts_unpinned_stable_support_ref(tmp_path: Path) -> None:
	# A consumer on @stable has no 40-hex expected SHA, like the trim step.
	workspace, _ = _build_compaction_workspace(tmp_path)
	result, compact_log, _ = _run_compaction_step(tmp_path, workspace, outcome="success", src_ref="stable")
	assert result.returncode == 0, result.stdout + result.stderr
	assert compact_log.exists()


@pytest.mark.parametrize("layout", ["missing", "symlink", "wrong_commit"])
def test_compaction_support_checkout_failures_fail_step(tmp_path: Path, layout: str) -> None:
	workspace, head = _build_compaction_workspace(tmp_path, layout="ok" if layout == "wrong_commit" else layout)
	outcome = "failure" if layout == "missing" else "success"
	src_ref = "0" * 40 if layout == "wrong_commit" else head

	result, compact_log, tg_log = _run_compaction_step(tmp_path, workspace, outcome=outcome, src_ref=src_ref)

	assert result.returncode != 0
	error_lines = [line for line in result.stdout.splitlines() if line.startswith("::error::")]
	assert len(error_lines) == 1, result.stdout
	assert _TEST_REPOSITORY in error_lines[0]
	assert _TEST_RUN_URL in error_lines[0]
	assert not compact_log.exists()
	alerts = _tg_lines(tg_log)
	if layout == "missing":
		assert "support checkout missing" in error_lines[0]
		assert alerts == []
	else:
		assert len(alerts) == 1
		assert _TEST_REPOSITORY in alerts[0]
		assert _TEST_RUN_URL in alerts[0]
		assert alerts[0].endswith("|ERROR")
		expected_reason = "script_unavailable" if layout == "symlink" else "support_commit_mismatch"
		assert f"reason={expected_reason}" in alerts[0]


@pytest.mark.parametrize(
	("tg_stub", "compact_rc", "expected_rc"),
	[
		(_STUB_TG_OK, 3, 3),
		(_STUB_TG_FAILING, 3, 3),
		(_STUB_TG_BROKEN_SOURCE, 3, 3),
		(_STUB_TG_FAILING, 0, 0),
	],
	ids=["alert_sent", "send_fails", "source_fails", "success_with_failing_helper"],
)
def test_compaction_failure_alert_does_not_change_result(
	tmp_path: Path, tg_stub: str, compact_rc: int, expected_rc: int
) -> None:
	workspace, head = _build_compaction_workspace(tmp_path, tg_stub=tg_stub)
	(workspace / "scripts").mkdir()
	(workspace / "scripts" / "gh_helpers.sh").write_text("echo CALLER_GH_HELPERS_SOURCED\n", encoding="utf-8")

	result, compact_log, tg_log = _run_compaction_step(
		tmp_path, workspace, outcome="success", src_ref=head, compact_rc=compact_rc
	)

	assert result.returncode == expected_rc, result.stdout + result.stderr
	assert compact_log.exists()
	assert "CALLER_GH_HELPERS_SOURCED" not in result.stdout + result.stderr
	alerts = _tg_lines(tg_log)
	if compact_rc == 0:
		assert alerts == []
		assert "::error::" not in result.stdout
	else:
		assert f"exit code {compact_rc}" in result.stdout
		if tg_stub == _STUB_TG_BROKEN_SOURCE:
			assert alerts == []
		else:
			assert len(alerts) == 1
			assert "reason=compact_failed" in alerts[0]
			assert _TEST_RUN_URL in alerts[0]


# Records the SUPPORT_SCRIPTS_DIR that tg_helpers.sh's first gh_helpers.sh
# lookup would use, so dropping the export from compaction_alert() fails.
_STUB_TG_RECORDS_SUPPORT_DIR = """printf 'support_scripts_dir=%s\\n' "${SUPPORT_SCRIPTS_DIR:-}" >> "${STUB_TG_LOG}"
tg_send_msg()
{
	printf '%s|%s\\n' "$1" "$2" >> "${STUB_TG_LOG}"
	return 0
}
"""


def test_compaction_alert_pins_support_scripts_dir_to_trusted_checkout(tmp_path: Path) -> None:
	workspace, head = _build_compaction_workspace(tmp_path, tg_stub=_STUB_TG_RECORDS_SUPPORT_DIR)
	result, _, tg_log = _run_compaction_step(tmp_path, workspace, outcome="success", src_ref=head, compact_rc=3)
	assert result.returncode == 3, result.stdout + result.stderr
	lines = _tg_lines(tg_log)
	assert lines[0] == f"support_scripts_dir={workspace}/.codex-workflow-src/scripts"
	assert len(lines) == 2 and "reason=compact_failed" in lines[1]


def _caller_script_refs(run_text: str) -> list[str]:
	refs: list[str] = []
	for line in run_text.splitlines():
		stripped = line.strip()
		if stripped.startswith("#"):
			continue
		for match in re.finditer(r"(?:python3?|source|bash|sh|\.)\s+(\"?)(\./)?scripts/([\w./-]+)", stripped):
			refs.append(f"scripts/{match.group(3)}")
		for match in re.finditer(r"(?<![\w/.-])\./scripts/([\w./-]+)", stripped):
			refs.append(f"scripts/{match.group(1)}")
	return refs


def test_no_step_runs_caller_only_scripts() -> None:
	steps = _steps_by_name()
	offenders: dict[str, list[str]] = {}
	for name, step in steps.items():
		run_text = step.get("run")
		if not run_text:
			continue
		refs = _caller_script_refs(run_text)
		if refs:
			offenders[name] = refs
	# Issue #12826: no step runs caller-checkout scripts; the learnings step
	# runs the trusted .codex-workflow-src copies with the caller as memory root.
	assert offenders == {}, offenders
	extract_run = steps[_EXTRACT_STEP]["run"]
	assert 'learnings_support_dir="${GITHUB_WORKSPACE}/.codex-workflow-src"' in extract_run
	assert 'learnings_support_scripts="${learnings_support_dir}/scripts"' in extract_run
	assert "--repo-root \"${GITHUB_WORKSPACE}\"" in extract_run
	source_index = extract_run.index('source "${learnings_support_scripts}/memory_helpers.sh"')
	extractor_index = extract_run.index('python3 "${learnings_support_scripts}/memory_maintenance_extract_learnings.py"')
	for reason in ("support_checkout_missing", "script_unavailable", "support_commit_mismatch"):
		assert extract_run.index(f"reason={reason}") < source_index < extractor_index
	assert "${{" not in extract_run.split("memory_record_candidate \\", 1)[0]
	extract_env = steps[_EXTRACT_STEP]["env"]
	assert extract_env["WORKFLOW_SRC_OUTCOME"] == "${{ steps.checkout_workflow_src.outcome }}"
	assert extract_env["WORKFLOW_SRC_REF"] == "${{ steps.promote_candidate_ref.outputs.workflow_src_ref }}"
	assert extract_env["SUPPORT_AI_MEMORY_DIR"] == "${{ github.workspace }}/.codex-workflow-src/ai-memory"
	resolve_run = steps["Resolve AI engine"]["run"]
	assert "[ -f scripts/memory_helpers.sh ]" not in resolve_run
	assert '[ "${WORKFLOW_SRC_OUTCOME:-}" = "success" ]' in resolve_run
	assert steps["Resolve AI engine"]["env"]["WORKFLOW_SRC_OUTCOME"] == "${{ steps.checkout_workflow_src.outcome }}"

	compaction_run = steps[_COMPACTION_STEP]["run"]
	assert '"${GITHUB_WORKSPACE}/.codex-workflow-src/scripts/ai_memory.py"' in compaction_run
	assert "python3 scripts/ai_memory.py" not in compaction_run
	assert "--repo-root" not in compaction_run
	assert "${{" not in compaction_run
	compaction_env = steps[_COMPACTION_STEP]["env"]
	assert compaction_env["WORKFLOW_SRC_OUTCOME"] == "${{ steps.checkout_workflow_src.outcome }}"
	assert compaction_env["WORKFLOW_SRC_REF"] == "${{ steps.promote_candidate_ref.outputs.workflow_src_ref }}"
	assert compaction_env["TG_BOT_SECRET"] == "${{ secrets.TG_BOT_SECRET }}"
	for key in ("id", "if", "continue-on-error"):
		assert key not in steps[_COMPACTION_STEP]


# --- Learnings extraction from the trusted support checkout (#12828) --------

_STUB_LEARNINGS_HELPERS = """memory_bootstrap()
{
	printf 'bootstrap|%s|%s\\n' "$(pwd)" "$*" >> "${STUB_HELPERS_LOG}"
}
memory_record_candidate()
{
	printf 'record|%s\\n' "$(pwd)" >> "${STUB_HELPERS_LOG}"
	printf '{"operation_result":{"record":{"record_id":"rec-1"}}}'
}
memory_promote()
{
	printf 'promote|%s|%s\\n' "$(pwd)" "$*" >> "${STUB_HELPERS_LOG}"
	printf '{"operation_result":{"promoted":["rec-1"]}}'
}
"""

_STUB_LEARNINGS_EXTRACTOR = """import json, os, sys
with open(os.environ["STUB_EXTRACTOR_LOG"], "w", encoding="utf-8") as handle:
	json.dump({"argv": sys.argv[1:], "cwd": os.getcwd()}, handle)
args = sys.argv[1:]
source_output = args[args.index("--source-output") + 1]
learning_output = args[args.index("--learning-output") + 1]
with open(source_output, "w", encoding="utf-8") as handle:
	json.dump({"source_refs": ["https://example.test/issues/1"], "items": [{"issue_number": 1}]}, handle)
with open(learning_output, "w", encoding="utf-8") as handle:
	json.dump([{"summary": "Trusted summary", "details": "Trusted details", "confidence": 0.9}], handle)
"""

_CALLER_DECOY_HELPERS = "echo SOURCED_CALLER_HELPER\n"
_CALLER_DECOY_EXTRACTOR = "print('CALLER_EXTRACTOR_RAN')\n"


def _build_learnings_workspace(tmp_path: Path, *, layout: str = "ok", caller_decoy: bool = False) -> tuple[Path, str]:
	"""A caller checkout (no scripts/ unless decoys) and a git support checkout with stubs."""
	workspace = tmp_path / "workspace"
	workspace.mkdir()
	(workspace / "README.md").write_text("consumer\n", encoding="utf-8")
	if caller_decoy:
		(workspace / "scripts").mkdir()
		(workspace / "scripts" / "memory_helpers.sh").write_text(_CALLER_DECOY_HELPERS, encoding="utf-8")
		(workspace / "scripts" / "memory_maintenance_extract_learnings.py").write_text(
			_CALLER_DECOY_EXTRACTOR, encoding="utf-8"
		)
	if layout == "missing":
		return workspace, ""
	scripts_dir = workspace / ".codex-workflow-src" / "scripts"
	scripts_dir.mkdir(parents=True)
	for name, body, link_layout in (
		("memory_helpers.sh", _STUB_LEARNINGS_HELPERS, "symlink_helpers"),
		("memory_maintenance_extract_learnings.py", _STUB_LEARNINGS_EXTRACTOR, "symlink_extractor"),
	):
		if layout == link_layout:
			real = tmp_path / f"real_{name}"
			real.write_text(body, encoding="utf-8")
			(scripts_dir / name).symlink_to(real)
		else:
			(scripts_dir / name).write_text(body, encoding="utf-8")
	support = workspace / ".codex-workflow-src"
	git_env = _isolated_git_env(tmp_path)
	for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "support"]):
		subprocess.run(["git", *args], cwd=support, env=git_env, check=True, capture_output=True)
	head = subprocess.run(
		["git", "rev-parse", "HEAD"], cwd=support, env=git_env, check=True, capture_output=True, text=True
	).stdout.strip()
	return workspace, head


def _run_extract_step(
	tmp_path: Path, workspace: Path, *, outcome: str, src_ref: str
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
	extractor_log = tmp_path / "extractor.json"
	helpers_log = tmp_path / "helpers.log"
	runner_temp = tmp_path / "runner_temp"
	runner_temp.mkdir(exist_ok=True)
	# GitHub substitutes these expressions before the shell runs (plan D5).
	run_text = (
		_steps_by_name()[_EXTRACT_STEP]["run"]
		.replace("${{ github.run_id }}", _TEST_RUN_ID)
		.replace("${{ github.run_attempt }}", "1")
		.replace("${{ github.actor }}", "test-actor")
	)
	assert "${{" not in run_text
	env = _isolated_git_env(tmp_path)
	env.update(
		{
			"GITHUB_WORKSPACE": str(workspace),
			"GITHUB_REPOSITORY": _TEST_REPOSITORY,
			"RUNNER_TEMP": str(runner_temp),
			"WORKFLOW_SRC_OUTCOME": outcome,
			"WORKFLOW_SRC_REF": src_ref,
			"MEMORY_LEARNINGS_EXTRACT_ENABLED": "true",
			"AI_ENGINE_RESOLVED_MEMORY_LEARNINGS": "codex",
			"OPENROUTER_API_KEY": "dummy-openrouter-key",
			"PYTHONDONTWRITEBYTECODE": "1",
			"STUB_EXTRACTOR_LOG": str(extractor_log),
			"STUB_HELPERS_LOG": str(helpers_log),
		}
	)
	result = subprocess.run(
		["bash", "-e", "-c", run_text],
		cwd=workspace,
		env=env,
		capture_output=True,
		text=True,
		check=False,
	)
	return result, extractor_log, helpers_log


@pytest.mark.parametrize("caller_decoy", [False, True], ids=["no_scripts", "caller_decoy"])
def test_extract_step_runs_trusted_extractor_without_caller_scripts(tmp_path: Path, caller_decoy: bool) -> None:
	workspace, head = _build_learnings_workspace(tmp_path, caller_decoy=caller_decoy)
	if not caller_decoy:
		assert not (workspace / "scripts").exists()

	result, extractor_log, helpers_log = _run_extract_step(tmp_path, workspace, outcome="success", src_ref=head)

	combined = result.stdout + result.stderr
	assert result.returncode == 0, combined
	call = json.loads(extractor_log.read_text(encoding="utf-8"))
	argv = call["argv"]
	assert argv[argv.index("--repo-root") + 1] == str(workspace)
	assert Path(call["cwd"]).resolve() == workspace.resolve()
	helper_lines = helpers_log.read_text(encoding="utf-8").splitlines()
	assert [line.split("|", 1)[0] for line in helper_lines] == ["bootstrap", "record", "promote"]
	for line in helper_lines:
		assert Path(line.split("|")[1]).resolve() == workspace.resolve()
	assert "promoted_count=1" in combined
	assert "SOURCED_CALLER_HELPER" not in combined
	assert "CALLER_EXTRACTOR_RAN" not in combined
	assert "::warning::" not in combined


@pytest.mark.parametrize(
	("layout", "expected_reason"),
	[
		("outcome_failure", "support_checkout_missing"),
		("missing", "support_checkout_missing"),
		("symlink_extractor", "script_unavailable"),
		("symlink_helpers", "script_unavailable"),
		("commit_mismatch", "support_commit_mismatch"),
	],
)
def test_extract_step_support_checkout_failures_skip_fail_open(
	tmp_path: Path, layout: str, expected_reason: str
) -> None:
	build_layout = layout if layout in {"missing", "symlink_extractor", "symlink_helpers"} else "ok"
	workspace, head = _build_learnings_workspace(tmp_path, layout=build_layout, caller_decoy=True)
	outcome = "failure" if layout == "outcome_failure" else "success"
	src_ref = "0" * 40 if layout == "commit_mismatch" else (head or "stable")

	result, extractor_log, helpers_log = _run_extract_step(tmp_path, workspace, outcome=outcome, src_ref=src_ref)

	combined = result.stdout + result.stderr
	assert result.returncode == 0, combined
	warnings = [line for line in result.stdout.splitlines() if line.startswith("::warning::")]
	assert len(warnings) == 1, combined
	assert f"(reason={expected_reason})" in warnings[0]
	assert _TEST_REPOSITORY in warnings[0]
	assert not extractor_log.exists()
	assert not helpers_log.exists()
	assert "SOURCED_CALLER_HELPER" not in combined
	assert "CALLER_EXTRACTOR_RAN" not in combined


if __name__ == "__main__":
	test_memory_maintenance_declares_codex_contract_noop()
