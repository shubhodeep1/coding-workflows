#!/usr/bin/env python3
"""MEMORY_LEARNINGS on the Claude pool (Phase 2, Refs #10483).

Covers the extractor's Claude path through a fake ``claude_run`` (no docker,
no network) and the memory_maintenance.yml pool wiring.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from scripts import memory_maintenance_extract_learnings as extractor


REPO_ROOT = Path(__file__).resolve().parent.parent
WF_PATH = REPO_ROOT / ".github" / "workflows" / "memory_maintenance.yml"
WRAPPER_PATHS = (
	REPO_ROOT / ".github" / "workflows" / "internal-memory-maintenance.yml",
	REPO_ROOT / "workflow-templates" / "ai-memory-maintenance.yml",
)
EXTRACT_STEP = "Extract repository learnings (fail-open)"
RESOLVE_STEP = "Resolve MEMORY_LEARNINGS engine"

FAKE_AI_ENGINE = r"""
claude_run()
{
	{
		printf 'role=%s\n' "$1"
		printf 'prompt=%s\n' "$2"
		printf 'out=%s\n' "$3"
		printf 'workdir=%s\n' "$4"
		printf 'workdir_entries=%s\n' "$(ls -A "$4" | wc -l | tr -d ' ')"
		for name in CODEX_ISOLATED_ROOT CODEX_ISOLATED_MODE GH_TOKEN GITHUB_TOKEN OPENROUTER_API_KEY; do
			if [ -n "${!name+x}" ]; then
				printf 'env_present=%s\n' "${name}"
			fi
		done
	} > "${FAKE_CLAUDE_LOG}"
	cp "$2" "${FAKE_CLAUDE_LOG}.prompt"
	if [ -n "${FAKE_CLAUDE_SLEEP:-}" ]; then
		sleep "${FAKE_CLAUDE_SLEEP}"
	fi
	if [ -n "${FAKE_CLAUDE_OUTPUT:-}" ]; then
		printf '%s' "${FAKE_CLAUDE_OUTPUT}" > "$3"
	fi
	return "${FAKE_CLAUDE_RC:-0}"
}
"""


class _FakeResponse:
	def __init__(self, payload: dict[str, Any]) -> None:
		self.payload = payload

	def __enter__(self) -> _FakeResponse:
		return self

	def __exit__(self, *_args: Any) -> None:
		return None

	def read(self) -> bytes:
		return json.dumps(self.payload).encode("utf-8")


LEARNINGS = [{"summary": "Claude summary", "details": "Claude details", "confidence": 0.9}]
OPENROUTER_LEARNINGS = [{"summary": "OpenRouter summary", "details": "OpenRouter details", "confidence": 0.8}]


@pytest.fixture
def fake_support(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
	support = tmp_path / "support"
	support.mkdir()
	(support / "ai_engine.sh").write_text(FAKE_AI_ENGINE, encoding="utf-8")
	log = tmp_path / "claude_run.log"
	monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
	monkeypatch.setenv("CODEX_ISOLATED_ROOT", "/should/not/leak")
	monkeypatch.setenv("CODEX_ISOLATED_MODE", "1")
	monkeypatch.setenv("GH_TOKEN", "gh-secret")
	monkeypatch.setenv("OPENROUTER_API_KEY", "openrouter-secret")
	for name in ("FAKE_CLAUDE_RC", "FAKE_CLAUDE_OUTPUT", "FAKE_CLAUDE_SLEEP"):
		monkeypatch.delenv(name, raising=False)
	return {"support": support, "log": log}


def _openrouter_stub(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
	calls: list[dict[str, Any]] = []

	def fake_urlopen(request: urllib.request.Request, *, timeout: int) -> _FakeResponse:
		calls.append({"body": json.loads(request.data.decode("utf-8")), "timeout": timeout})
		return _FakeResponse(
			{
				"model": extractor.REQUESTED_MODEL,
				"usage": {"total_tokens": 3},
				"choices": [{"message": {"content": json.dumps(OPENROUTER_LEARNINGS)}}],
			}
		)

	monkeypatch.setattr(extractor.urllib.request, "urlopen", fake_urlopen)
	monkeypatch.setattr(
		extractor.openrouter_prompt_cache,
		"format_openrouter_usage_line",
		lambda *_args, **_kwargs: "INFO: openrouter usage phase=memory-maintenance safe-line",
		raising=False,
	)
	monkeypatch.setattr(extractor.openrouter_prompt_cache, "is_cache_disabled", lambda: False)
	return calls


def _run_main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, support_dir: str) -> tuple[int, Path]:
	monkeypatch.setattr(
		extractor,
		"discover_merged_learnings",
		lambda _repository_root: {"source_refs": ["https://example.test/issues/1"], "items": [{"id": 1}]},
	)
	monkeypatch.setattr(extractor, "render_extraction_prompt", lambda *_args: "sensitive prompt")
	monkeypatch.setattr(extractor, "resolve_repo_root", lambda: tmp_path)
	monkeypatch.setenv("MEMORY_LEARNINGS_SUPPORT_DIR", support_dir)
	learning_output = tmp_path / "learnings.json"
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
	return extractor.main(), learning_output


def _log(fake: dict[str, Path]) -> dict[str, list[str]]:
	entries: dict[str, list[str]] = {}
	for line in fake["log"].read_text(encoding="utf-8").splitlines():
		key, _, value = line.partition("=")
		entries.setdefault(key, []).append(value)
	return entries


def test_exit_0_parses_learnings_and_isolates_the_run(
	fake_support: dict[str, Path],
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	monkeypatch.setenv("FAKE_CLAUDE_OUTPUT", "```json\n" + json.dumps(LEARNINGS) + "\n```")
	calls = _openrouter_stub(monkeypatch)

	learnings = extractor.request_extracted_learnings_claude("rendered prompt body", str(fake_support["support"]))

	assert learnings == LEARNINGS
	assert calls == []
	log = _log(fake_support)
	assert log["role"] == ["MEMORY_LEARNINGS"]
	assert log["workdir_entries"] == ["0"]
	assert "env_present" not in log
	prompt_text = Path(str(fake_support["log"]) + ".prompt").read_text(encoding="utf-8")
	assert prompt_text.startswith("## System\n\n" + extractor.CLAUDE_SYSTEM_TEXT)
	assert prompt_text.index("## System") < prompt_text.index("## Task") < prompt_text.index("rendered prompt body")
	# The output file lives outside the (empty) workdir.
	assert not log["out"][0].startswith(log["workdir"][0] + "/")
	stderr = capsys.readouterr().err
	assert "engine=claude" in stderr
	assert "phase=memory-maintenance" in stderr
	assert "outcome=ok" in stderr
	assert "rendered prompt body" not in stderr


def test_exit_75_falls_back_to_openrouter(
	fake_support: dict[str, Path],
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	monkeypatch.setenv("FAKE_CLAUDE_RC", "75")
	calls = _openrouter_stub(monkeypatch)

	learnings = extractor.request_extracted_learnings_claude("rendered prompt body", str(fake_support["support"]))

	assert learnings == OPENROUTER_LEARNINGS
	assert len(calls) == 1
	assert calls[0]["body"]["model"] == "openai/gpt-6-luna"
	assert calls[0]["body"]["messages"] == [{"role": "user", "content": "rendered prompt body"}]
	stderr = capsys.readouterr().err
	assert "outcome=fallback" in stderr
	assert "INFO: openrouter usage" in stderr


@pytest.mark.parametrize(("rc", "reason"), [("76", "claude_refused"), ("1", "claude_failed"), ("80", "claude_failed")])
def test_refused_or_failed_run_exits_12(
	rc: str,
	reason: str,
	tmp_path: Path,
	fake_support: dict[str, Path],
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	monkeypatch.setenv("AI_ENGINE_RESOLVED_MEMORY_LEARNINGS", "claude")
	monkeypatch.setenv("FAKE_CLAUDE_RC", rc)
	monkeypatch.setenv("FAKE_CLAUDE_OUTPUT", json.dumps(LEARNINGS))
	calls = _openrouter_stub(monkeypatch)

	status, learning_output = _run_main(tmp_path, monkeypatch, str(fake_support["support"]))

	assert status == extractor.MODEL_EXTRACTION_FAILURE_EXIT == 12
	assert calls == []
	assert json.loads(learning_output.read_text(encoding="utf-8")) == []
	stderr = capsys.readouterr().err
	assert "memory_maintenance_extract_learnings: model_extraction_failed" in stderr
	assert f"memory_maintenance_extract_learnings: {reason}" in stderr
	assert "sensitive prompt" not in stderr


def test_timeout_exits_12(
	tmp_path: Path,
	fake_support: dict[str, Path],
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	monkeypatch.setenv("AI_ENGINE_RESOLVED_MEMORY_LEARNINGS", "claude")
	monkeypatch.setenv("FAKE_CLAUDE_SLEEP", "5")
	monkeypatch.setenv("FAKE_CLAUDE_OUTPUT", json.dumps(LEARNINGS))
	monkeypatch.setattr(extractor, "CLAUDE_RUN_TIMEOUT_SECONDS", 1)
	_openrouter_stub(monkeypatch)

	status, learning_output = _run_main(tmp_path, monkeypatch, str(fake_support["support"]))

	assert status == 12
	assert json.loads(learning_output.read_text(encoding="utf-8")) == []
	assert "memory_maintenance_extract_learnings: claude_failed" in capsys.readouterr().err


@pytest.mark.parametrize("layout", ["missing", "relative", "symlink", "empty"])
def test_untrusted_support_dir_fails_closed(
	layout: str,
	tmp_path: Path,
	fake_support: dict[str, Path],
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	monkeypatch.setenv("AI_ENGINE_RESOLVED_MEMORY_LEARNINGS", "claude")
	calls = _openrouter_stub(monkeypatch)
	if layout == "missing":
		support_dir = str(tmp_path / "absent")
	elif layout == "relative":
		support_dir = os.path.relpath(fake_support["support"])
	elif layout == "empty":
		support_dir = ""
	else:
		linked = tmp_path / "linked"
		linked.mkdir()
		(linked / "ai_engine.sh").symlink_to(fake_support["support"] / "ai_engine.sh")
		support_dir = str(linked)

	status, _ = _run_main(tmp_path, monkeypatch, support_dir)

	assert status == 12
	assert calls == []
	assert not fake_support["log"].exists()
	assert "memory_maintenance_extract_learnings: claude_failed" in capsys.readouterr().err


@pytest.mark.parametrize("engine", [None, "", "codex", "CLAUDEX"])
def test_codex_engine_keeps_openrouter(
	engine: str | None,
	tmp_path: Path,
	fake_support: dict[str, Path],
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	if engine is None:
		monkeypatch.delenv("AI_ENGINE_RESOLVED_MEMORY_LEARNINGS", raising=False)
	else:
		monkeypatch.setenv("AI_ENGINE_RESOLVED_MEMORY_LEARNINGS", engine)
	calls = _openrouter_stub(monkeypatch)

	status, learning_output = _run_main(tmp_path, monkeypatch, str(fake_support["support"]))

	assert status == 0
	assert len(calls) == 1
	assert not fake_support["log"].exists()
	assert json.loads(learning_output.read_text(encoding="utf-8")) == OPENROUTER_LEARNINGS


# --- workflow contract -------------------------------------------------------


def _workflow() -> dict[str, Any]:
	yaml = pytest.importorskip("yaml")
	return yaml.safe_load(WF_PATH.read_text(encoding="utf-8"))


def _step_run_text(step_name: str) -> str:
	"""The ``run:`` body of one step, read from the YAML text (no YAML parser needed)."""
	lines = WF_PATH.read_text(encoding="utf-8").splitlines()
	start = lines.index(f"      - name: {step_name}")
	body: list[str] = []
	in_run = False
	for line in lines[start + 1:]:
		if line.startswith("      - name:"):
			break
		if line == "        run: |":
			in_run = True
			continue
		if in_run:
			if line and not line.startswith("          "):
				break
			body.append(line)
	assert body, step_name
	return textwrap.dedent("\n".join(body)) + "\n"


def test_trusted_checkout_precedes_pool_steps_and_extraction() -> None:
	steps = _workflow()["jobs"]["memory_maintenance"]["steps"]
	names = [step.get("name") for step in steps]
	by_name = {step.get("name"): step for step in steps}
	checkout_repo = names.index("Checkout repository")
	trusted = names.index("Checkout workflow support source")
	resolve = names.index("Resolve AI engine")
	install = names.index("Install Claude Code CLI")
	pool = names.index("Resolve Claude credential")
	engine = names.index(RESOLVE_STEP)
	extract = names.index(EXTRACT_STEP)
	assert checkout_repo < trusted < resolve < install < pool < engine < extract
	checkout = by_name["Checkout workflow support source"]
	assert checkout["with"]["path"] == ".codex-workflow-src"
	assert checkout["with"]["repository"] == "shubhodeep1/coding-workflows"
	assert checkout["with"]["persist-credentials"] is False
	assert checkout["continue-on-error"] is True
	for name, action in (("Install Claude Code CLI", "install-claude"), ("Resolve Claude credential", "claude-pool-token")):
		step = by_name[name]
		assert step["uses"] == f"./.codex-workflow-src/.github/actions/{action}"
		assert step["continue-on-error"] is True
		assert step["if"] == "steps.ai_engine.outputs.engine == 'claude'"
		assert step["with"]["config_path"] == ".codex-workflow-src/.github/ai/claude_engine.json"


def test_reusable_workflow_requests_no_permissions() -> None:
	workflow = _workflow()
	assert "permissions" not in workflow
	assert "permissions" not in workflow["jobs"]["memory_maintenance"]


def test_wrappers_grant_id_token() -> None:
	yaml = pytest.importorskip("yaml")
	for path in WRAPPER_PATHS:
		wrapper = yaml.safe_load(path.read_text(encoding="utf-8"))
		assert wrapper["permissions"] == {"contents": "write", "id-token": "write"}, path


def test_extract_step_receives_engine_and_support_dir() -> None:
	steps = {step.get("name"): step for step in _workflow()["jobs"]["memory_maintenance"]["steps"]}
	env = steps[EXTRACT_STEP]["env"]
	assert env["AI_ENGINE_RESOLVED_MEMORY_LEARNINGS"] == "${{ steps.memory_learnings_engine.outputs.engine || '' }}"
	assert env["MEMORY_LEARNINGS_SUPPORT_DIR"] == "${{ github.workspace }}/.codex-workflow-src/scripts"
	assert env["CLAUDE_POOL_CAPACITY_WAIT_ENABLED"] == "false"
	run = steps[EXTRACT_STEP]["run"]
	assert 'if [ "${AI_ENGINE_RESOLVED_MEMORY_LEARNINGS:-}" != "claude" ] && [ -z "${OPENROUTER_API_KEY:-}" ]; then' in run


def _resolve(tmp_path: Path, selected: str, available: str, reason: str, selected_line: str = "") -> tuple[str, str]:
	output = tmp_path / "github_output"
	output.write_text("", encoding="utf-8")
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"GITHUB_OUTPUT": str(output),
		"SELECTED_ENGINE": selected,
		"SELECTED_LINE": selected_line,
		"POOL_AVAILABLE": available,
		"POOL_REASON": reason,
	}
	result = subprocess.run(
		["bash", "-c", _step_run_text(RESOLVE_STEP)],
		env=env,
		capture_output=True,
		text=True,
		check=True,
	)
	assert result.stderr == ""
	return result.stdout, output.read_text(encoding="utf-8")


@pytest.mark.parametrize("reason", ["oidc_unavailable", "broker_not_configured"])
def test_codex_reasons_resolve_to_codex_with_one_line(tmp_path: Path, reason: str) -> None:
	stdout, output = _resolve(tmp_path, "claude", "false", reason)
	assert stdout.splitlines() == [f"AI_ENGINE_SELECTED role=MEMORY_LEARNINGS engine=codex reason={reason}"]
	assert output == "engine=codex\n"


@pytest.mark.parametrize(
	("selected", "available", "reason", "expected"),
	[
		("claude", "false", "all_gated", "claude"),
		("claude", "false", "broker_refused_workflow_not_allowed", "claude"),
		("claude", "", "", "claude"),
		("claude", "true", "selected", "claude"),
		("codex", "false", "oidc_unavailable", "codex"),
		("", "", "", "codex"),
	],
)
def test_other_reasons_keep_the_selected_engine(
	tmp_path: Path, selected: str, available: str, reason: str, expected: str
) -> None:
	stdout, output = _resolve(tmp_path, selected, available, reason)
	notices = [line for line in stdout.splitlines() if line.startswith("::notice::")]
	assert [line for line in stdout.splitlines() if not line.startswith("::notice::")] == []
	# Only a claude selection whose pool step wrote no outputs gets the notice.
	pool_step_silent = selected == "claude" and available == "" and reason == ""
	assert notices == (["::notice::Claude pool step wrote no outputs; claude_run will apply the capacity policy"] if pool_step_silent else [])
	assert output == f"engine={expected}\n"


def test_oidc_unavailable_run_calls_openrouter(
	tmp_path: Path,
	fake_support: dict[str, Path],
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	_, output = _resolve(tmp_path, "claude", "false", "oidc_unavailable")
	monkeypatch.setenv("AI_ENGINE_RESOLVED_MEMORY_LEARNINGS", output.strip().split("=", 1)[1])
	calls = _openrouter_stub(monkeypatch)

	status, _ = _run_main(tmp_path, monkeypatch, str(fake_support["support"]))

	assert status == 0
	assert len(calls) == 1
	assert not fake_support["log"].exists()


def test_exit_0_with_malformed_output_logs_claude_failed(
	tmp_path: Path,
	fake_support: dict[str, Path],
	monkeypatch: pytest.MonkeyPatch,
	capsys: pytest.CaptureFixture[str],
) -> None:
	monkeypatch.setenv("AI_ENGINE_RESOLVED_MEMORY_LEARNINGS", "claude")
	monkeypatch.setenv("FAKE_CLAUDE_OUTPUT", "{\"not\": \"an array\"}")
	calls = _openrouter_stub(monkeypatch)

	status, _ = _run_main(tmp_path, monkeypatch, str(fake_support["support"]))

	assert status == 12
	assert calls == []
	stderr = capsys.readouterr().err
	assert "outcome=ok" not in stderr
	assert "outcome=claude_failed exit=0" in stderr
	assert "memory_maintenance_extract_learnings: claude_failed" in stderr


SELECTED_HELPER_LINE = "AI_ENGINE_SELECTED role=MEMORY_LEARNINGS engine=claude model=claude-sonnet-5-5 effort= source=default"


@pytest.mark.parametrize("reason", ["oidc_unavailable", "broker_not_configured"])
def test_downgrade_drops_the_helper_line(tmp_path: Path, reason: str) -> None:
	stdout, output = _resolve(tmp_path, "claude", "false", reason, SELECTED_HELPER_LINE)
	assert stdout.splitlines() == [f"AI_ENGINE_SELECTED role=MEMORY_LEARNINGS engine=codex reason={reason}"]
	assert output == "engine=codex\n"


def test_kept_engine_prints_the_helper_line_once(tmp_path: Path) -> None:
	stdout, output = _resolve(tmp_path, "claude", "true", "selected", SELECTED_HELPER_LINE)
	assert stdout.splitlines() == [SELECTED_HELPER_LINE]
	assert output == "engine=claude\n"


def _run_resolve_ai_engine(tmp_path: Path, *, trusted_scripts: bool, caller_scripts: bool) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
	workspace = tmp_path / "workspace"
	workspace.mkdir()
	helper_dir = workspace / ".codex-workflow-src" / "scripts"
	helper_dir.mkdir(parents=True)
	for scripts_dir, present in ((workspace / "scripts", caller_scripts), (helper_dir, trusted_scripts)):
		if present:
			scripts_dir.mkdir(parents=True, exist_ok=True)
			(scripts_dir / "memory_helpers.sh").write_text("", encoding="utf-8")
			(scripts_dir / "memory_maintenance_extract_learnings.py").write_text("", encoding="utf-8")
	(helper_dir / "ai_engine.sh").write_text(
		"ai_engine_for_role()\n{\n"
		"\techo '::warning::helper warning' >&2\n"
		f"\techo '{SELECTED_HELPER_LINE}' >&2\n"
		"\tprintf 'claude\\n'\n}\n",
		encoding="utf-8",
	)
	runner_temp = tmp_path / "runner_temp"
	runner_temp.mkdir()
	output = tmp_path / "github_output"
	output.write_text("", encoding="utf-8")
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"GITHUB_OUTPUT": str(output),
		"GITHUB_WORKSPACE": str(workspace),
		"RUNNER_TEMP": str(runner_temp),
		"MEMORY_LEARNINGS_EXTRACT_ENABLED": "true",
		"WORKFLOW_SRC_OUTCOME": "success",
		"WORKFLOW_SRC_REF": "",
	}
	result = subprocess.run(
		["bash", "-c", _step_run_text("Resolve AI engine")],
		cwd=workspace,
		env=env,
		capture_output=True,
		text=True,
		check=True,
	)
	return result, output, runner_temp


def test_resolve_ai_engine_holds_back_the_helper_line(tmp_path: Path) -> None:
	# Issue #12826: the trusted support copies of the learnings scripts gate
	# the engine; the caller checkout carries none (as in every consumer).
	result, output, runner_temp = _run_resolve_ai_engine(tmp_path, trusted_scripts=True, caller_scripts=False)
	assert "AI_ENGINE_SELECTED" not in result.stdout + result.stderr
	assert "::warning::helper warning" in result.stderr
	assert output.read_text(encoding="utf-8").splitlines() == ["engine=claude", f"selected_line={SELECTED_HELPER_LINE}"]
	assert list(runner_temp.iterdir()) == []


def test_resolve_ai_engine_ignores_caller_only_scripts(tmp_path: Path) -> None:
	# Caller-checkout learnings scripts no longer select an engine.
	result, output, _ = _run_resolve_ai_engine(tmp_path, trusted_scripts=False, caller_scripts=True)
	assert "::warning::helper warning" not in result.stderr
	assert output.read_text(encoding="utf-8").splitlines() == ["engine=codex", "selected_line="]


def test_resolve_ai_engine_ignores_caller_scripts(tmp_path: Path) -> None:
	# Issue #12828 acceptance: only the trusted support copies gate Claude.
	# Caller-checkout copies neither select it alone nor change the result
	# when the trusted copies are present.
	caller_only_dir = tmp_path / "caller_only"
	caller_only_dir.mkdir()
	result, output, _ = _run_resolve_ai_engine(caller_only_dir, trusted_scripts=False, caller_scripts=True)
	assert "::warning::helper warning" not in result.stderr
	assert output.read_text(encoding="utf-8").splitlines() == ["engine=codex", "selected_line="]

	both_dir = tmp_path / "both"
	both_dir.mkdir()
	_, output, _ = _run_resolve_ai_engine(both_dir, trusted_scripts=True, caller_scripts=True)
	assert output.read_text(encoding="utf-8").splitlines() == ["engine=claude", f"selected_line={SELECTED_HELPER_LINE}"]


def test_main_uses_repo_root_argument(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	# Issue #12828 acceptance: --repo-root picks the repository whose memory is
	# discovered; the prompt still renders from the extractor's own checkout,
	# so a caller's prompts/ never reaches the renderer.
	caller_root = tmp_path / "caller"
	(caller_root / "prompts").mkdir(parents=True)
	(caller_root / "prompts" / "mode-extract-learnings.txt").write_text("DECOY PROMPT\n", encoding="utf-8")
	extractor_checkout = Path(extractor.__file__).resolve().parent.parent
	discovery_roots: list[Path] = []
	render_calls: list[dict[str, Any]] = []
	prompts_seen: list[str] = []

	def fake_discover(repository_root: Path) -> dict[str, Any]:
		discovery_roots.append(repository_root)
		return {"source_refs": ["https://example.test/issues/1"], "items": [{"id": 1}]}

	def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
		render_calls.append({"command": command, **kwargs})
		return subprocess.CompletedProcess(command, 0, stdout="rendered prompt", stderr="")

	def fake_request(prompt: str) -> list[dict[str, object]]:
		prompts_seen.append(prompt)
		return [{"summary": "s", "details": "d", "confidence": 0.8}]

	monkeypatch.setattr(extractor, "resolve_repo_root", lambda: extractor_checkout)
	monkeypatch.setattr(extractor, "discover_merged_learnings", fake_discover)
	monkeypatch.setattr(extractor.subprocess, "run", fake_run)
	monkeypatch.setattr(extractor, "request_extracted_learnings", fake_request)
	monkeypatch.delenv("AI_ENGINE_RESOLVED_MEMORY_LEARNINGS", raising=False)

	def run_main(repo_root: Path) -> int:
		monkeypatch.setattr(
			sys,
			"argv",
			[
				"memory_maintenance_extract_learnings.py",
				"--source-output",
				str(tmp_path / "source.json"),
				"--learning-output",
				str(tmp_path / "learnings.json"),
				"--repo-root",
				str(repo_root),
			],
		)
		return extractor.main()

	assert run_main(caller_root) == 0
	assert discovery_roots == [caller_root.resolve()]
	assert len(render_calls) == 1
	assert render_calls[0]["command"] == [
		"bash",
		str(extractor_checkout / "scripts" / "render_prompt.sh"),
		str(extractor_checkout / "prompts" / "mode-extract-learnings.txt"),
	]
	assert Path(render_calls[0]["cwd"]) == extractor_checkout
	assert prompts_seen == ["rendered prompt"]
	assert json.loads((tmp_path / "learnings.json").read_text(encoding="utf-8")) == [
		{"summary": "s", "details": "d", "confidence": 0.8}
	]

	# A --repo-root that is not a directory stops before discovery (exit 10).
	assert run_main(tmp_path / "missing") == extractor.DISCOVERY_FAILURE_EXIT
	assert discovery_roots == [caller_root.resolve()]
	assert len(render_calls) == 1


def test_render_refuses_incomplete_extractor_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	# A checkout without the renderer or the prompt file fails with a clear
	# reason before any subprocess starts (still exit 11 through main).
	render_calls: list[list[str]] = []
	monkeypatch.setattr(extractor, "_EXTRACTOR_CHECKOUT_ROOT", tmp_path)
	monkeypatch.setattr(extractor.subprocess, "run", lambda command, **_kwargs: render_calls.append(command))
	(tmp_path / "scripts").mkdir()
	(tmp_path / "scripts" / "render_prompt.sh").write_text("", encoding="utf-8")
	with pytest.raises(extractor.PromptRenderFailure, match="extractor checkout incomplete"):
		extractor.render_extraction_prompt(tmp_path, [{"id": 1}])
	assert render_calls == []


def test_pool_steps_are_capped_inside_the_job_budget() -> None:
	job = _workflow()["jobs"]["memory_maintenance"]
	steps = {step.get("name"): step for step in job["steps"]}
	capped = 0
	for name in ("Install Claude Code CLI", "Resolve Claude credential", EXTRACT_STEP):
		minutes = steps[name]["timeout-minutes"]
		assert isinstance(minutes, int), name
		capped += minutes
	# Checkouts and "Run memory compaction" keep room inside the job cap.
	assert job["timeout-minutes"] - capped >= 4
	# A hung probe at the script's 120 s default must not use up the
	# credential step's cap before it writes available/reason.
	probe_secs = int(steps["Resolve Claude credential"]["env"]["CLAUDE_POOL_PROBE_TIMEOUT_SECS"])
	assert 0 < probe_secs and 30 + 30 + probe_secs + 10 < steps["Resolve Claude credential"]["timeout-minutes"] * 60


def test_extract_cleanup_drops_pool_tokens() -> None:
	steps = {step.get("name"): step for step in _workflow()["jobs"]["memory_maintenance"]["steps"]}
	run = steps[EXTRACT_STEP]["run"]
	assert 'rm -rf -- "${RUNNER_TEMP:-/tmp}/claude-pool/tokens" "${RUNNER_TEMP:-/tmp}/claude-pool/token"' in run



# --- extraction from the trusted support checkout (#12826) -------------------

STUB_SUPPORT_HELPERS = """memory_bootstrap()
{
	printf 'bootstrap cwd=%s\\n' "$(pwd)" >> "${STUB_EXTRACT_LOG}"
}
memory_record_candidate()
{
	return 0
}
memory_promote()
{
	return 0
}
"""

STUB_SUPPORT_EXTRACTOR = """import json, os, sys
args = sys.argv[1:]
with open(os.environ["STUB_EXTRACT_LOG"], "a", encoding="utf-8") as handle:
	handle.write(json.dumps({"script": os.path.abspath(__file__), "argv": args, "cwd": os.getcwd()}) + "\\n")
with open(args[args.index("--source-output") + 1], "w", encoding="utf-8") as handle:
	json.dump({"source_refs": [], "items": []}, handle)
with open(args[args.index("--learning-output") + 1], "w", encoding="utf-8") as handle:
	json.dump([], handle)
"""

CALLER_HELPER_STUB = "echo SOURCED_CALLER_HELPER\n"


def _isolated_git_env(home: Path) -> dict[str, str]:
	return {
		"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
		"HOME": str(home),
		"GIT_CONFIG_GLOBAL": "/dev/null",
		"GIT_CONFIG_NOSYSTEM": "1",
		"GIT_AUTHOR_NAME": "test",
		"GIT_AUTHOR_EMAIL": "test@example.test",
		"GIT_COMMITTER_NAME": "test",
		"GIT_COMMITTER_EMAIL": "test@example.test",
	}


def _build_extract_workspace(tmp_path: Path, layout: str = "ok") -> tuple[Path, str]:
	"""A caller checkout with decoy learnings scripts and a git support checkout."""
	workspace = tmp_path / "workspace"
	(workspace / "scripts").mkdir(parents=True)
	(workspace / "scripts" / "memory_helpers.sh").write_text(CALLER_HELPER_STUB, encoding="utf-8")
	(workspace / "scripts" / "memory_maintenance_extract_learnings.py").write_text(
		"print('CALLER_EXTRACTOR_RAN')\n", encoding="utf-8"
	)
	if layout == "support_missing":
		return workspace, ""
	support = workspace / ".codex-workflow-src"
	scripts_dir = support / "scripts"
	scripts_dir.mkdir(parents=True)
	if layout == "helper_symlink":
		real = tmp_path / "real_memory_helpers.sh"
		real.write_text(STUB_SUPPORT_HELPERS, encoding="utf-8")
		(scripts_dir / "memory_helpers.sh").symlink_to(real)
	else:
		(scripts_dir / "memory_helpers.sh").write_text(STUB_SUPPORT_HELPERS, encoding="utf-8")
	if layout != "extractor_missing":
		(scripts_dir / "memory_maintenance_extract_learnings.py").write_text(STUB_SUPPORT_EXTRACTOR, encoding="utf-8")
	git_env = _isolated_git_env(tmp_path)
	for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "support"]):
		subprocess.run(["git", *args], cwd=support, env=git_env, check=True, capture_output=True)
	head = subprocess.run(
		["git", "rev-parse", "HEAD"], cwd=support, env=git_env, check=True, capture_output=True, text=True
	).stdout.strip()
	return workspace, head


def _run_extract_step(
	tmp_path: Path, workspace: Path, *, outcome: str, src_ref: str
) -> tuple[subprocess.CompletedProcess[str], Path]:
	runner_temp = tmp_path / "runner_temp"
	runner_temp.mkdir()
	extract_log = tmp_path / "extract.log"
	env = _isolated_git_env(tmp_path)
	env.update(
		{
			"GITHUB_WORKSPACE": str(workspace),
			"GITHUB_REPOSITORY": "owner/consumer",
			"RUNNER_TEMP": str(runner_temp),
			"MEMORY_LEARNINGS_EXTRACT_ENABLED": "true",
			"AI_ENGINE_RESOLVED_MEMORY_LEARNINGS": "codex",
			"OPENROUTER_API_KEY": "dummy-openrouter-key",
			"WORKFLOW_SRC_OUTCOME": outcome,
			"WORKFLOW_SRC_REF": src_ref,
			"STUB_EXTRACT_LOG": str(extract_log),
			"PYTHONDONTWRITEBYTECODE": "1",
		}
	)
	result = subprocess.run(
		["bash", "-e", "-c", _step_run_text(EXTRACT_STEP)],
		cwd=workspace,
		env=env,
		capture_output=True,
		text=True,
		check=False,
	)
	return result, extract_log


@pytest.mark.parametrize(
	("layout", "reason"),
	[
		("outcome_failure", "support_checkout_missing"),
		("support_missing", "support_checkout_missing"),
		("extractor_missing", "script_unavailable"),
		("helper_symlink", "script_unavailable"),
		("commit_mismatch", "support_commit_mismatch"),
	],
)
def test_extract_step_skips_when_support_checkout_untrusted(tmp_path: Path, layout: str, reason: str) -> None:
	workspace, head = _build_extract_workspace(
		tmp_path, layout if layout in ("support_missing", "extractor_missing", "helper_symlink") else "ok"
	)
	outcome = "failure" if layout == "outcome_failure" else "success"
	src_ref = "0" * 40 if layout == "commit_mismatch" else (head or "stable")

	result, extract_log = _run_extract_step(tmp_path, workspace, outcome=outcome, src_ref=src_ref)

	combined = result.stdout + result.stderr
	assert result.returncode == 0, combined
	warnings = [line for line in combined.splitlines() if line.startswith("::warning::")]
	assert len(warnings) == 1, combined
	assert f"reason={reason}" in warnings[0]
	assert "owner/consumer" in warnings[0]
	assert "SOURCED_CALLER_HELPER" not in combined
	assert "CALLER_EXTRACTOR_RAN" not in combined
	assert not extract_log.exists()


@pytest.mark.parametrize("src_ref_kind", ["pinned", "stable"])
def test_extract_step_runs_trusted_extractor_with_caller_repo_root(tmp_path: Path, src_ref_kind: str) -> None:
	workspace, head = _build_extract_workspace(tmp_path)
	src_ref = head if src_ref_kind == "pinned" else "stable"

	result, extract_log = _run_extract_step(tmp_path, workspace, outcome="success", src_ref=src_ref)

	combined = result.stdout + result.stderr
	assert result.returncode == 0, combined
	assert "SOURCED_CALLER_HELPER" not in combined
	assert "CALLER_EXTRACTOR_RAN" not in combined
	assert "::warning::" not in combined
	assert "No merged task summaries available" in combined
	log_lines = extract_log.read_text(encoding="utf-8").splitlines()
	assert log_lines[0] == f"bootstrap cwd={workspace}"
	call = json.loads(log_lines[1])
	assert len(log_lines) == 2
	trusted_extractor = workspace / ".codex-workflow-src" / "scripts" / "memory_maintenance_extract_learnings.py"
	assert Path(call["script"]).resolve() == trusted_extractor.resolve()
	assert call["argv"][:2] == ["--repo-root", str(workspace)]
	assert Path(call["cwd"]).resolve() == workspace.resolve()
