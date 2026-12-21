#!/usr/bin/env python3
"""Unit tests for scripts/claude_engine.py (plan Phase 3, D1–D3).

Covers engine resolution (labels, per-role and global variables, defaults,
the D2 precedence), the D3 model/effort mapping, config normalisation,
transcript extraction and classification (spike evidence S7, S15),
probe parsing and the least-used account order, and the smoke-run inspector.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "claude_engine.py"
CONFIG = REPO_ROOT / ".github" / "ai" / "claude_engine.json"


def _load():
	spec = importlib.util.spec_from_file_location("claude_engine", SCRIPT)
	module = importlib.util.module_from_spec(spec)
	sys.modules["claude_engine"] = module
	spec.loader.exec_module(module)
	return module


ce = _load()


def _run(*args: str, env: dict[str, str] | None = None, stdin: str = "") -> subprocess.CompletedProcess:
	# CI jobs carry a real GITHUB_EVENT_PATH whose labels would leak in.
	full_env = {key: value for key, value in os.environ.items() if not key.startswith(("AI_ENGINE", "GITHUB_EVENT_PATH"))}
	full_env["PYTHONDONTWRITEBYTECODE"] = "1"
	full_env.update(env or {})
	return subprocess.run(
		[sys.executable, str(SCRIPT), *args],
		input=stdin,
		capture_output=True,
		text=True,
		env=full_env,
		check=False,
	)


def _jsonl(*events: dict) -> str:
	return "".join(json.dumps(event) + "\n" for event in events)


# --- config ------------------------------------------------------------------

# Roles whose checked-in default is Claude, by cutover phase.
CUTOVER_ROLES = {"CLARIFY", "CLARIFY_RESPOND", "PLAN"}  # Phase 5a
CUTOVER_ROLES |= {"IMPLEMENT", "IMPLEMENT_REPAIR", "IMPLEMENT_DIAGNOSE"}  # Phase 5b
CUTOVER_ROLES |= {"ORCHESTRATE", "WAVE_JUDGE", "STALL_JUDGE", "INTEGRATION_JUDGE", "SECURITY_JUDGE", "REVIEW_EDITOR", "REVIEW_CONSOLIDATOR", "CONFLICT_RESOLVER", "RB_JUDGE"}  # Phase 5c
CUTOVER_ROLES |= {"SECURITY_AUDIT"}  # security audit on Claude, codex fallback
CUTOVER_ROLES |= {"VALIDATE", "VALIDATE_SELF_HEAL", "VALIDATION_REFRESH"}  # validate roles (plan item 3a)
CUTOVER_ROLES |= {"WORKFLOW_HEAL", "CHECK_TRIAGE", "ACTIVATION_VERIFY", "UNBLOCK_JUDGE"}  # plan item 3c
CUTOVER_ROLES |= {"LOG_ANALYSIS", "LOG_AUDIT", "LOG_SUMMARY", "RETRO", "MATERIALITY", "SUMMARISER", "BEHAVIOURAL_SMOKE"}  # plan item 3d
CUTOVER_ROLES |= {"PANEL_REVIEWER"}  # Claude account-pool review-panel slot (skipped, not codex, when unavailable)
CUTOVER_ROLES |= {"CS_INVESTIGATE"}  # CS ticket investigation (#9440), read profile, codex fallback
CUTOVER_ROLES |= {"ALERT_TRIAGE"}  # hourly alert triage (#9394 phase 2), read profile, codex fallback
CUTOVER_ROLES |= {"ALERT_BREAK_GLASS_REVIEWER"}  # alert self-fix break-glass reviewer (#9394 phase 3), read profile, codex fallback
CUTOVER_ROLES |= {"PLAN_AUDIT"}  # plan autopilot audit (#10091), write profile, codex fallback
CUTOVER_ROLES |= {"ISSUE_PR_AUDIT"}  # daily issue/PR audit (#10153), read profile, codex fallback
CUTOVER_ROLES |= {"ISSUE_DEDUP_GATE"}  # duplicate-issue gate (docs/plans/issue-dedup-gate-plan.md), read profile, no codex fallback
CUTOVER_ROLES |= {"MEMORY_LEARNINGS"}  # memory learnings extractor (Phase 2, Refs #10483), read profile, OpenRouter fallback
CUTOVER_ROLES |= {"SOFT_ERROR_ANALYZER"}  # release-gate soft-error analyser (Phase 3, Refs #10483), read profile, OpenRouter fallback
CUTOVER_ROLES |= {"JUDGE_INTERIM"}  # interim review judge (Phase 4, Refs #10483, #10699), read profile, OpenCode fallback
CUTOVER_ROLES |= {"TG_GROUP_POOL"}  # Telegram group pool analysis (#10889), read profile, codex fallback


def test_checked_in_config_is_valid_and_inert() -> None:
	raw = json.loads(CONFIG.read_text(encoding="utf-8"))
	config, invalid = ce.normalize_config(raw)
	assert invalid == []
	assert set(config["role_defaults"]) == set(ce.ROLES)
	# Roles move to Claude only in their own cutover phase (plan Phase 5a-5d).
	on_claude = {role for role, fields in config["role_defaults"].items() if fields["engine"] == "claude"}
	assert on_claude == CUTOVER_ROLES
	assert config["broker_url"] == "https://claude-pool-broker.shubhodeep.workers.dev/v1/pool"
	assert config["gate_utilization"] == 0.95
	assert config["probe_model"] == "claude-haiku-4-5-20251001"
	assert config["oidc_audience"] == "coding-workflows-claude-pool"


def test_checked_in_config_matches_code_defaults() -> None:
	# Only the broker URL and the cut-over roles' engine differ: a missing
	# config file means no broker and every role on codex.
	raw = json.loads(CONFIG.read_text(encoding="utf-8"))
	config, _ = ce.normalize_config(raw)
	expected = json.loads(json.dumps(ce.DEFAULT_CONFIG))
	for role in CUTOVER_ROLES:
		expected["role_defaults"][role]["engine"] = "claude"
	assert {**config, "broker_url": ""} == expected
	assert config["role_defaults"]["UNBLOCK_JUDGE"]["profile"] == "read"


@pytest.mark.parametrize(
	"url, ok",
	[
		("https://claude-pool-broker.shubhodeep.workers.dev/v1/pool", True),
		("http://127.0.0.1:8080/v1/pool", True),
		("http://localhost/v1/pool", True),
		("https://attacker.example/v1/pool", False),
		("https://claude-pool-broker.shubhodeep.workers.dev/other", False),
		("http://claude-pool-broker.example/v1/pool", False),
		("https://evil.example/v1/pool?x=1", False),
		("ftp://x/y", False),
	],
)
def test_broker_url_must_be_https_or_loopback(url: str, ok: bool) -> None:
	_, invalid = ce.normalize_config({"broker_url": url})
	assert ("broker_url" not in invalid) is ok


def test_utility_roles_use_sonnet_and_the_rest_opus() -> None:
	config, _ = ce.normalize_config(None)
	for role in ce.ROLES:
		expected = "claude-sonnet-5-5" if role in ce.UTILITY_ROLES or role in ce.SONNET_DEFAULT_ROLES else "claude-opus-5-5"
		assert config["role_defaults"][role]["claude_model"] == expected, role
	assert set(config["utility_roles"]) == {"LOG_SUMMARY", "RETRO", "MATERIALITY", "SUMMARISER", "BEHAVIOURAL_SMOKE"}
	# The review consolidator runs on Sonnet but is not a utility role. The
	# review-panel slot runs on Opus (its slug is also the model hint).
	assert ce.SONNET_DEFAULT_ROLES == ("REVIEW_CONSOLIDATOR", "MEMORY_LEARNINGS", "SOFT_ERROR_ANALYZER", "JUDGE_INTERIM")
	assert config["role_defaults"]["REVIEW_CONSOLIDATOR"]["claude_model"] == "claude-sonnet-5-5"
	assert config["role_defaults"]["PANEL_REVIEWER"]["claude_model"] == "claude-opus-5-5"
	assert "PANEL_REVIEWER" in ce.READ_ROLES
	assert config["role_defaults"]["PANEL_REVIEWER"]["profile"] == "read"
	assert "JUDGE_INTERIM" in ce.READ_ROLES
	assert config["role_defaults"]["JUDGE_INTERIM"]["profile"] == "read"
	assert config["role_defaults"]["JUDGE_INTERIM"]["claude_model"] == "claude-sonnet-5-5"


def test_missing_config_is_every_role_on_codex(tmp_path: Path) -> None:
	config, invalid = ce.load_config(tmp_path / "absent.json")
	assert invalid == []
	assert all(fields["engine"] == "codex" for fields in config["role_defaults"].values())


def test_unreadable_config_falls_back_to_defaults(tmp_path: Path) -> None:
	path = tmp_path / "bad.json"
	path.write_text("{not json", encoding="utf-8")
	config, invalid = ce.load_config(path)
	assert invalid == ["<unreadable>"]
	assert config == ce.DEFAULT_CONFIG


@pytest.mark.parametrize(
	"raw, key",
	[
		({"cli_version": "latest"}, "cli_version"),
		({"broker_url": "http://insecure.example"}, "broker_url"),
		({"gate_utilization": 1.5}, "gate_utilization"),
		({"gate_utilization": True}, "gate_utilization"),
		({"probe_model": "Haiku!"}, "probe_model"),
		({"default_effort": "extreme"}, "default_effort"),
		({"hide_claude_md": "yes"}, "hide_claude_md"),
		({"web_search": "yes"}, "web_search"),
		({"web_search": 1}, "web_search"),
		({"utility_roles": ["NOT_A_ROLE"]}, "utility_roles"),
		({"role_defaults": {"PLAN": {"engine": "gpt"}}}, "role_defaults.PLAN.engine"),
		({"role_defaults": {"PLAN": {"claude_model": "gpt-5"}}}, "role_defaults.PLAN.claude_model"),
		({"role_defaults": {"PLAN": {"profile": "admin"}}}, "role_defaults.PLAN.profile"),
		({"role_defaults": {"NOPE": {"engine": "claude"}}}, "role_defaults.NOPE"),
	],
)
def test_invalid_config_values_keep_their_default(raw: dict, key: str) -> None:
	config, invalid = ce.normalize_config(raw)
	assert key in invalid
	assert config["cli_version"] == ce.DEFAULT_CONFIG["cli_version"]
	assert config["role_defaults"]["PLAN"] == ce.DEFAULT_CONFIG["role_defaults"]["PLAN"]


def test_web_search_defaults_on_and_can_be_turned_off(tmp_path: Path) -> None:
	assert ce.DEFAULT_CONFIG["web_search"] is True
	assert ce.normalize_config({})[0]["web_search"] is True
	config, invalid = ce.normalize_config({"web_search": False})
	assert invalid == [] and config["web_search"] is False
	# An invalid value keeps the default, like every other key.
	assert ce.normalize_config({"web_search": "off"})[0]["web_search"] is True
	checked_in, invalid = ce.load_config(ce.SCRIPT_DIR.parent / ".github" / "ai" / "claude_engine.json")
	assert invalid == [] and checked_in["web_search"] is True


def test_role_defaults_merge_per_field() -> None:
	config, invalid = ce.normalize_config({"role_defaults": {"PLAN": {"engine": "claude"}}})
	assert invalid == []
	assert config["role_defaults"]["PLAN"] == {"engine": "claude", "claude_model": "claude-opus-5-5", "profile": "write"}
	assert config["role_defaults"]["IMPLEMENT"]["engine"] == "codex"


# --- resolution (D1–D3) ------------------------------------------------------


def _resolve(role: str, env: dict[str, str], config: dict | None = None, **hints: str) -> dict:
	return ce.resolve_role(role, config or ce.normalize_config(None)[0], env, **hints)


def test_code_default_is_codex() -> None:
	resolved = _resolve("IMPLEMENT", {})
	assert (resolved["engine"], resolved["source"]) == ("codex", "default")


def test_config_default_can_select_claude() -> None:
	config, _ = ce.normalize_config({"role_defaults": {"PLAN": {"engine": "claude"}}})
	assert _resolve("PLAN", {}, config)["engine"] == "claude"


def test_global_variable_overrides_default() -> None:
	resolved = _resolve("PLAN", {"AI_ENGINE": "Claude"})
	assert (resolved["engine"], resolved["source"]) == ("claude", "var:AI_ENGINE")


def test_role_variable_beats_global_variable() -> None:
	resolved = _resolve("PLAN", {"AI_ENGINE": "claude", "AI_ENGINE_PLAN": "codex"})
	assert (resolved["engine"], resolved["source"]) == ("codex", "var:AI_ENGINE_PLAN")


def test_invalid_role_variable_is_skipped_with_a_warning() -> None:
	resolved = _resolve("PLAN", {"AI_ENGINE_PLAN": "gpt", "AI_ENGINE": "claude"})
	assert (resolved["engine"], resolved["source"]) == ("claude", "var:AI_ENGINE")
	assert resolved["warnings"] and "AI_ENGINE_PLAN" in resolved["warnings"][0]


def test_engine_claude_label_beats_variables_and_forces_opus_high() -> None:
	resolved = _resolve(
		"RETRO",
		{"AI_ENGINE_LABELS": "bug, ai:engine-claude", "AI_ENGINE_RETRO": "codex"},
		model_hint="claude-sonnet-5-5",
		effort_hint="low",
	)
	assert resolved["engine"] == "claude"
	assert resolved["source"] == "label:ai:engine-claude"
	assert (resolved["model"], resolved["effort"]) == ("claude-opus-5-5", "high")


def test_engine_claude_label_keeps_the_panel_reviewer_slot_model() -> None:
	# Each review-panel Claude seat runs the model named by its slug (#11423),
	# so the label must not turn the Sonnet seat into a second Opus seat.
	labels = {"AI_ENGINE_LABELS": "ai:engine-claude"}
	sonnet = _resolve("PANEL_REVIEWER", labels, model_hint="claude-sonnet-5-5", effort_hint="xhigh")
	assert (sonnet["source"], sonnet["model"], sonnet["effort"]) == ("label:ai:engine-claude", "claude-sonnet-5-5", "high")
	assert _resolve("PANEL_REVIEWER", labels, model_hint="claude-opus-5-5")["model"] == "claude-opus-5-5"
	assert _resolve("PANEL_REVIEWER", labels, model_hint="z-ai/glm-5.3-flash")["model"] == "claude-opus-5-5"
	assert _resolve("RETRO", labels, model_hint="claude-sonnet-5-5")["model"] == "claude-opus-5-5"


def test_codex_label_wins_over_engine_claude_label() -> None:
	resolved = _resolve("PLAN", {"AI_ENGINE_LABELS": '[{"name": "ai:engine-claude"}, {"name": "ai:codex"}]', "AI_ENGINE": "claude"})
	assert (resolved["engine"], resolved["source"]) == ("codex", "label:ai:codex")


@pytest.mark.parametrize("role", ["REVIEW_EDITOR", "REVIEW_CONSOLIDATOR", "CONFLICT_RESOLVER", "RB_JUDGE"])
def test_claude_fixer_disabled_keeps_review_write_roles_on_codex(role: str) -> None:
	config, _ = ce.normalize_config({"role_defaults": {role: {"engine": "claude"}}})
	env = {"CLAUDE_FIXER_ENABLED": " False ", "AI_ENGINE_LABELS": "ai:engine-claude", "AI_ENGINE": "claude", f"AI_ENGINE_{role}": "claude"}
	resolved = _resolve(role, env, config)
	assert (resolved["engine"], resolved["source"]) == ("codex", "var:CLAUDE_FIXER_ENABLED")


@pytest.mark.parametrize("value", ["true", "", "0", "no"])
def test_claude_fixer_switch_only_acts_on_false(value: str) -> None:
	config, _ = ce.normalize_config({"role_defaults": {"REVIEW_EDITOR": {"engine": "claude"}}})
	resolved = _resolve("REVIEW_EDITOR", {"CLAUDE_FIXER_ENABLED": value}, config)
	assert (resolved["engine"], resolved["source"]) == ("claude", "default")


def test_claude_fixer_switch_leaves_other_roles_alone() -> None:
	config, _ = ce.normalize_config({"role_defaults": {"WAVE_JUDGE": {"engine": "claude"}}})
	resolved = _resolve("WAVE_JUDGE", {"CLAUDE_FIXER_ENABLED": "false"}, config)
	assert resolved["engine"] == "claude"


def test_labels_are_case_insensitive_and_accept_newlines() -> None:
	resolved = _resolve("PLAN", {"AI_ENGINE_LABELS": "AI:Engine-Claude\nother"})
	assert resolved["engine"] == "claude"


@pytest.mark.parametrize(
	"hint, expected",
	[
		("claude-sonnet-5-5", "claude-sonnet-5-5"),
		("openai/gpt-6-sol", "claude-opus-5-5"),
		("gpt-5.5", "claude-opus-5-5"),
		("", "claude-opus-5-5"),
		("claude-Bad Model", "claude-opus-5-5"),
	],
)
def test_model_hint_is_used_only_when_it_is_a_claude_model(hint: str, expected: str) -> None:
	assert _resolve("PLAN", {}, model_hint=hint)["model"] == expected


def test_utility_role_defaults_to_sonnet() -> None:
	assert _resolve("SUMMARISER", {})["model"] == "claude-sonnet-5-5"


@pytest.mark.parametrize(
	"hint, expected",
	[
		("none", "low"),
		("minimal", "low"),
		("low", "low"),
		("medium", "medium"),
		("high", "high"),
		("xhigh", "xhigh"),
		("max", "max"),
		("MEDIUM", "medium"),
		("", "high"),
		("bogus", "high"),
	],
)
def test_effort_mapping(hint: str, expected: str) -> None:
	assert _resolve("PLAN", {}, effort_hint=hint)["effort"] == expected


def test_read_roles_get_the_read_profile() -> None:
	for role in ce.ROLES:
		expected = "read" if role in ce.READ_ROLES else "write"
		assert _resolve(role, {})["profile"] == expected, role


def test_unknown_role_is_rejected() -> None:
	with pytest.raises(ce.EngineError):
		_resolve("NOT_A_ROLE", {})


def test_resolve_cli_prints_one_field_and_warns() -> None:
	result = _run("resolve", "--role", "PLAN", "--field", "engine", env={"AI_ENGINE": "claude", "AI_ENGINE_PLAN": "nope"})
	assert result.returncode == 0
	assert result.stdout.strip() == "claude"
	assert "::warning::AI engine: invalid AI_ENGINE_PLAN" in result.stderr


def test_resolve_cli_rejects_unknown_role() -> None:
	result = _run("resolve", "--role", "NOPE")
	assert result.returncode == 2


# --- transcripts ---------------------------------------------------------------

SUCCESS = _jsonl(
	{"type": "system", "subtype": "init"},
	{"type": "assistant", "message": {"content": [{"type": "text", "text": "hi"}], "usage": {"input_tokens": 10}}},
	{
		"type": "result",
		"subtype": "success",
		"is_error": False,
		"result": "final answer\n",
		"total_cost_usd": 0.12,
		"duration_ms": 900,
		"num_turns": 1,
		"usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 50},
		"modelUsage": {"claude-opus-5-5": {"inputTokens": 10, "outputTokens": 5, "costUSD": 0.12}},
		"session_id": "x",
	},
)
# Spike S15: a rejected OAuth token.
AUTH_FAILED = _jsonl(
	{"type": "result", "subtype": "success", "is_error": True, "result": "Failed to authenticate. API Error: 401 OAuth access token is invalid."},
)
# Spike S7 shape, with the status a rejected request carries.
RATE_REJECTED = _jsonl(
	{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "unifiedWindows": {"five_hour": {"utilization": 1.0, "resetsAt": 1760000000}}}},
	{"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "API Error"},
)
WINDOW_FULL = _jsonl(
	{"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "unifiedWindows": {"seven_day": {"utilization": 1.0}}}},
	{"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "stopped"},
)
LIMIT_TEXT = _jsonl({"type": "result", "subtype": "success", "is_error": True, "result": "Claude AI usage limit reached|1760000000"})
MAX_TURNS = _jsonl({"type": "result", "subtype": "error_max_turns", "is_error": True, "result": ""})


def test_extract_writes_result_text_and_returns_usage(tmp_path: Path) -> None:
	transcript = tmp_path / "t.jsonl"
	transcript.write_text("not json\n" + SUCCESS, encoding="utf-8")
	out = tmp_path / "out.txt"
	result = _run("extract", "--transcript", str(transcript), "--out", str(out))
	assert result.returncode == 0
	assert out.read_text(encoding="utf-8") == "final answer\n"
	usage = json.loads(result.stdout)
	assert usage["type"] == "result"
	assert usage["total_cost_usd"] == 0.12
	assert usage["usage"]["output_tokens"] == 5
	assert "result" not in usage
	assert "session_id" not in usage


def test_extract_without_result_fails_and_writes_nothing(tmp_path: Path) -> None:
	transcript = tmp_path / "t.jsonl"
	transcript.write_text(_jsonl({"type": "system"}), encoding="utf-8")
	out = tmp_path / "out.txt"
	result = _run("extract", "--transcript", str(transcript), "--out", str(out))
	assert result.returncode == 1
	assert not out.exists()


@pytest.mark.parametrize(
	"text, exit_code, outcome, reason",
	[
		(SUCCESS, 0, "success", "result_success"),
		(SUCCESS, None, "success", "result_success"),
		(SUCCESS, 1, "crashed", "result_success"),
		(AUTH_FAILED, 1, "auth_failed", "result_auth_error"),
		(RATE_REJECTED, 1, "usage_limit", "rate_limit_rejected"),
		(WINDOW_FULL, 1, "usage_limit", "usage_limit"),
		(LIMIT_TEXT, 1, "usage_limit", "usage_limit"),
		(MAX_TURNS, 1, "crashed", "result_error_max_turns"),
		("", 1, "crashed", "no_transcript"),
		(_jsonl({"type": "system"}), 1, "crashed", "no_result"),
		(SUCCESS, 124, "timeout", "exit_124"),
		("", 137, "timeout", "exit_137"),
	],
)
def test_classify(text: str, exit_code: int | None, outcome: str, reason: str) -> None:
	verdict = ce.classify(text, exit_code)
	assert (verdict["outcome"], verdict["reason"]) == (outcome, reason)
	assert verdict["outcome"] in ce.OUTCOMES


# Issue #11177: the API's answer to an over-sized prompt (run 48906130589).
PROMPT_TOO_LONG_TEXT = "Prompt is too long \u2014 the request is ~1,026,898 tokens (limit 1000000). Shorten the prompt."


@pytest.mark.parametrize("exit_code", [1, 0, None])
def test_classify_prompt_too_long(exit_code: int | None) -> None:
	text = _jsonl({"type": "result", "subtype": "success", "is_error": True, "result": PROMPT_TOO_LONG_TEXT, "duration_ms": 350})
	verdict = ce.classify(text, exit_code)
	assert verdict["outcome"] == "prompt_too_long"
	assert verdict["reason"] == "result_prompt_too_long"
	assert verdict["prompt_tokens"] == 1026898
	assert verdict["prompt_limit"] == 1000000
	# Never an account crash (#11138), so claude_run does not rotate accounts.
	assert verdict["account_crash"] is False
	assert "prompt_too_long" in ce.OUTCOMES
	# Existing names keep their order; the new one is appended.
	assert ce.OUTCOMES[:5] == ("success", "auth_failed", "usage_limit", "crashed", "timeout")


def test_classify_prompt_too_long_without_numbers() -> None:
	text = _jsonl({"type": "result", "subtype": "success", "is_error": True, "result": "  prompt is too long"})
	verdict = ce.classify(text, 1)
	assert verdict["outcome"] == "prompt_too_long"
	assert verdict["prompt_tokens"] is None and verdict["prompt_limit"] is None


def test_classify_prompt_too_long_needs_an_error_result() -> None:
	# Model-written text that happens to start with the phrase is not terminal.
	text = _jsonl({"type": "result", "subtype": "success", "is_error": False, "result": PROMPT_TOO_LONG_TEXT})
	verdict = ce.classify(text, 1)
	assert verdict["outcome"] == "crashed"
	assert "prompt_tokens" not in verdict


def test_classify_other_outcomes_have_no_prompt_keys() -> None:
	for text in (SUCCESS, MAX_TURNS, AUTH_FAILED):
		verdict = ce.classify(text, 1)
		assert "prompt_tokens" not in verdict and "prompt_limit" not in verdict
	# Timeouts win over the result text.
	text = _jsonl({"type": "result", "subtype": "success", "is_error": True, "result": PROMPT_TOO_LONG_TEXT})
	assert ce.classify(text, 124)["outcome"] == "timeout"


# Issue #11138: the incident's API error, reported before any model call.
ACCOUNT_CRASH_EVENT = {
	"type": "result",
	"subtype": "success",
	"is_error": True,
	"num_turns": 1,
	"duration_ms": 355,
	"modelUsage": {},
	"total_cost_usd": 0,
	"result": "API Error: 500",
}


def test_classify_flags_account_crash_without_model_usage() -> None:
	verdict = ce.classify(_jsonl({"type": "system"}, ACCOUNT_CRASH_EVENT), 1)
	# outcome and reason stay as they were; only the new flag is added.
	assert (verdict["outcome"], verdict["reason"]) == ("crashed", "result_success")
	assert verdict["account_crash"] is True
	zero_usage = dict(ACCOUNT_CRASH_EVENT, usage={"input_tokens": 0, "output_tokens": 0, "server_tool_use": {"web_search_requests": 0}})
	assert ce.classify(_jsonl(zero_usage), 1)["account_crash"] is True
	no_turns = {key: value for key, value in ACCOUNT_CRASH_EVENT.items() if key not in ("num_turns", "modelUsage")}
	assert ce.classify(_jsonl(no_turns), 1)["account_crash"] is True
	# The model ran, or the crash is not an account error: never flagged.
	not_account_crashes = [
		(_jsonl(dict(ACCOUNT_CRASH_EVENT, num_turns=3)), 1),
		(_jsonl(dict(ACCOUNT_CRASH_EVENT, usage={"input_tokens": 12, "output_tokens": 0})), 1),
		(_jsonl(dict(ACCOUNT_CRASH_EVENT, modelUsage={"claude-opus-5-5": {"inputTokens": 3}})), 1),
		(_jsonl(dict(ACCOUNT_CRASH_EVENT, is_error=False)), 1),
		(_jsonl({"type": "system"}), 3),
		("", 1),
		(AUTH_FAILED, 1),
		(LIMIT_TEXT, 1),
		(RATE_REJECTED, 1),
		(SUCCESS, 0),
		(_jsonl(ACCOUNT_CRASH_EVENT), 124),
	]
	for text, exit_code in not_account_crashes:
		assert ce.classify(text, exit_code)["account_crash"] is False, (text, exit_code)


def test_classify_cli_missing_transcript_is_crashed(tmp_path: Path) -> None:
	result = _run("classify", "--transcript", str(tmp_path / "absent.jsonl"), "--exit-code", "1")
	assert result.returncode == 0
	assert json.loads(result.stdout)["outcome"] == "crashed"


def test_inspect_reports_startup_tokens_and_denials() -> None:
	text = _jsonl(
		{
			"type": "assistant",
			"message": {
				"usage": {"input_tokens": 3, "cache_creation_input_tokens": 12000, "cache_read_input_tokens": 500},
				"content": [
					{"type": "tool_use", "id": "a", "name": "Bash", "input": {"command": "gh pr merge 1 --squash"}},
					{"type": "tool_use", "id": "b", "name": "Write", "input": {"file_path": "/w/.github/workflows/x.yml"}},
					{"type": "tool_use", "id": "c", "name": "Read", "input": {"file_path": "/w/README.md"}},
				],
			},
		},
		{"type": "assistant", "message": {"usage": {"input_tokens": 99999}, "content": []}},
		{
			"type": "user",
			"message": {
				"content": [
					{"type": "tool_result", "tool_use_id": "a", "is_error": True, "content": "Permission to use Bash has been denied."},
					{"type": "tool_result", "tool_use_id": "b", "is_error": True, "content": [{"type": "text", "text": "denied by rule"}]},
					{"type": "tool_result", "tool_use_id": "c", "content": "ok"},
				]
			},
		},
	)
	facts = ce.inspect_transcript(text)
	assert facts["startup_input_tokens"] == 12503
	assert [(c["tool"], c["is_error"]) for c in facts["tool_calls"]] == [("Bash", True), ("Write", True), ("Read", False)]
	assert facts["tool_calls"][0]["target"] == "gh pr merge 1 --squash"
	assert facts["tool_calls"][1]["result"] == "denied by rule"


# --- probes and account choice -----------------------------------------------


def _probe_text(five: float | None, seven: float | None, *, status: str = "allowed", ok: bool = True) -> str:
	windows = {}
	if five is not None:
		windows["five_hour"] = {"utilization": five, "resetsAt": 1000}
	if seven is not None:
		windows["seven_day"] = {"utilization": seven, "resetsAt": 2000}
	return _jsonl(
		{"type": "rate_limit_event", "rate_limit_info": {"status": status, "unifiedWindows": windows}},
		{"type": "result", "subtype": "success", "is_error": not ok, "result": "OK"},
	)


def test_probe_parse_reads_both_windows() -> None:
	record = ce.parse_probe(_probe_text(0.2, 0.5), "A")
	assert (record["five_hour"], record["seven_day"], record["error"]) == (0.2, 0.5, None)


def test_probe_parse_auth_failure() -> None:
	assert ce.parse_probe(AUTH_FAILED, "A", 1)["error"] == "auth_failed"


def test_probe_parse_limited_account_is_rejected_not_failed() -> None:
	record = ce.parse_probe(RATE_REJECTED, "A", 1)
	assert (record["error"], record["status"]) == (None, "rejected")


def test_probe_parse_cli() -> None:
	result = _run("probe-parse", "--account", "B", stdin=_probe_text(0.1, 0.3))
	assert result.returncode == 0
	assert json.loads(result.stdout)["account"] == "B"


def test_choose_orders_by_least_used_with_alphabetical_ties() -> None:
	probes = [
		ce.parse_probe(_probe_text(0.5, 0.5), "C"),
		ce.parse_probe(_probe_text(0.2, 0.4), "B"),
		ce.parse_probe(_probe_text(0.4, 0.1), "A"),
		ce.parse_probe(_probe_text(None, None), "D"),
	]
	verdict = ce.choose_account(probes, 0.9)
	assert verdict["outcome"] == "selected"
	assert verdict["order"] == ["A", "B", "C", "D"]
	assert verdict["account"] == "A"
	assert verdict["utilization"] == 0.4


def test_choose_ranks_a_missing_five_hour_reading_by_seven_day() -> None:
	# Many accounts no longer report a 5-hour window: a missing reading means
	# no 5-hour limit, so the account ranks by its 7-day use instead of last.
	probes = [
		ce.parse_probe(_probe_text(0.0, 0.90), "FUNTOKEN2"),
		ce.parse_probe(_probe_text(0.2, 0.93), "SVET"),
		ce.parse_probe(_probe_text(None, 0.62), "PERSONAL2"),
		ce.parse_probe(_probe_text(None, 0.60), "PERSONAL1"),
		ce.parse_probe(_probe_text(0.1, None), "TEAM1"),
		ce.parse_probe(_probe_text(None, 0.96), "SVET2"),
	]
	verdict = ce.choose_account(probes, 0.95)
	assert verdict["order"] == ["PERSONAL1", "PERSONAL2", "FUNTOKEN2", "SVET", "TEAM1"]
	assert verdict["account"] == "PERSONAL1"
	assert verdict["utilization"] == 0.60
	assert verdict["gated"] == ["SVET2"]


def _pool_probe(account: str, five: float | None, seven: float | None, seven_reset: int | None) -> dict:
	return {
		"account": account,
		"five_hour": five,
		"seven_day": seven,
		"five_hour_resets_at": None,
		"seven_day_resets_at": seven_reset,
		"resets_at": None,
		"status": "allowed",
		"error": None,
	}


def test_choose_uses_the_spare_quota_that_expires_soonest_first() -> None:
	# The 2026-11-05 pool report: 7-day windows reset at different times, so
	# the account whose spare quota is lost soonest goes first (TEAM3: 35%
	# left, resets in 19.8h) and one that just reset is saved (PERSONAL1).
	now = 1_800_000_000

	def hours(value: float) -> int:
		return now + int(value * 3600)

	probes = [
		_pool_probe("FUNTOKEN1", None, 0.97, hours(23.8)),
		_pool_probe("FUNTOKEN2", 0.59, 0.56, hours(135.8)),
		_pool_probe("PERSONAL1", None, 0.58, hours(150.8)),
		_pool_probe("PERSONAL2", None, 0.58, hours(124.8)),
		_pool_probe("SVET", 0.10, 0.58, hours(121.8)),
		_pool_probe("SVET2", 0.0, 0.96, hours(31.8)),
		_pool_probe("TEAM1", 0.01, 0.91, hours(77.8)),
		_pool_probe("TEAM2", 0.23, 0.59, hours(118.8)),
		_pool_probe("TEAM3", 0.01, 0.60, hours(19.8)),
		_pool_probe("TEAM4", 0.91, 0.47, hours(138.8)),
	]
	verdict = ce.choose_account(probes, 0.95, now=now)
	assert verdict["order"] == [
		"TEAM3", "TEAM4", "SVET", "TEAM2", "PERSONAL2", "FUNTOKEN2", "PERSONAL1", "TEAM1",
	]
	assert verdict["account"] == "TEAM3"
	assert verdict["utilization"] == 0.60
	assert verdict["gated"] == ["FUNTOKEN1", "SVET2"]


def test_choose_ranks_accounts_without_a_reset_time_after_those_with_one() -> None:
	now = 1_800_000_000
	probes = [
		_pool_probe("A", 0.1, 0.2, None),
		_pool_probe("B", None, 0.1, None),
		_pool_probe("C", 0.9, 0.8, now + 10 * 3600),
		_pool_probe("D", 0.2, None, None),
		_pool_probe("E", 0.5, 0.94, now - 60),
	]
	verdict = ce.choose_account(probes, 0.95, now=now)
	# E's reset has passed, so its spare quota counts as expiring now; C's
	# 5-hour reading only gates, it does not lower C's rank.
	assert verdict["order"] == ["E", "C", "B", "A", "D"]
	assert verdict["utilization"] == 0.94


def test_choose_ranks_a_negative_seven_day_reading_last() -> None:
	# A malformed negative 7-day reading must not rank an account first, with
	# or without a reset time.
	now = 1_800_000_000
	probes = [
		_pool_probe("A", None, -0.5, now + 3600),
		_pool_probe("B", None, 0.5, None),
		_pool_probe("C", None, -0.2, None),
		_pool_probe("D", 0.3, 0.6, now + 50 * 3600),
	]
	verdict = ce.choose_account(probes, 0.95, now=now)
	assert verdict["order"] == ["D", "B", "A", "C"]
	assert verdict["account"] == "D"


def test_choose_gates_accounts_at_or_over_the_gate() -> None:
	probes = [
		ce.parse_probe(_probe_text(0.95, 0.1), "A"),
		ce.parse_probe(_probe_text(0.1, None), "B"),
		ce.parse_probe(_probe_text(0.9, None), "C"),
	]
	verdict = ce.choose_account(probes, 0.9)
	assert verdict["order"] == ["B"]
	assert verdict["gated"] == ["A", "C"]


def test_choose_all_gated_reports_the_earliest_reset() -> None:
	probes = [ce.parse_probe(_probe_text(0.95, 0.1), "A"), ce.parse_probe(_probe_text(0.2, 0.99), "B")]
	verdict = ce.choose_account(probes, 0.9)
	assert verdict["outcome"] == "all_gated"
	assert verdict["resets_at"] == 1000
	assert verdict["order"] == []


@pytest.mark.parametrize(
	"probes, outcome",
	[
		([], "no_accounts"),
		([{"account": "A", "error": "auth_failed"}], "auth_failed"),
		([{"account": "A", "error": "probe_failed"}], "crashed"),
	],
)
def test_choose_without_a_usable_account(probes: list, outcome: str) -> None:
	assert ce.choose_account(probes, 0.9)["outcome"] == outcome


def test_choose_cli_uses_config_gate_and_rejects_bad_input() -> None:
	probes = [ce.parse_probe(_probe_text(0.85, 0.1), "A")]
	result = _run("choose", stdin=json.dumps(probes))
	assert json.loads(result.stdout)["account"] == "A"
	result = _run("choose", "--gate", "0.8", stdin=json.dumps(probes))
	assert json.loads(result.stdout)["outcome"] == "all_gated"
	assert _run("choose", stdin="{}").returncode == 2
	assert _run("choose", "--gate", "2", stdin="[]").returncode == 2


def test_pool_health_is_quiet_while_every_account_is_below_the_gate() -> None:
	probes = [ce.parse_probe(_probe_text(0.85, 0.1), "A"), ce.parse_probe(_probe_text(None, None), "B")]
	report = ce.pool_health(probes, 0.9)
	assert report["alert"] is False and report["text"] == ""
	assert (report["accounts"], report["usable"], report["gated"], report["auth_failed"], report["probe_failed"]) == (2, ["A", "B"], [], [], [])


def test_pool_health_names_gated_accounts_with_both_windows_and_reset_times() -> None:
	probes = [
		ce.parse_probe(_probe_text(0.2, 0.95), "B"),
		ce.parse_probe(_probe_text(0.9, 0.1), "A"),
		ce.parse_probe(_probe_text(0.3, 0.2), "C"),
		ce.parse_probe(_probe_text(None, None, status="rejected", ok=False), "D"),
		{"account": "E", "error": "probe_failed"},
	]
	report = ce.pool_health(probes, 0.9, now=0)
	assert report["alert"] is True
	assert report["gated"] == ["A", "B", "D"] and report["usable"] == ["C"] and report["probe_failed"] == ["E"]
	assert report["text"].splitlines() == [
		"Claude pool: 3 of 5 account(s) at or above the 90% usage gate; 1 usable.",
		"A: 5h 90% (resets in 0.3h, 1970-01-01 00:16 UTC), 7d 10% (resets in 0.6h)",
		"B: 5h 20% (resets in 0.3h), 7d 95% (resets in 0.6h, 1970-01-01 00:33 UTC)",
		"C: 5h 30% (resets in 0.3h), 7d 20% (resets in 0.6h)",
		"D: usage limit reached (resets unknown)",
		"Probe failed (not counted): E",
	]
	assert (report["next_usable_at"], report["next_usable_in"]) == ("1970-01-01 00:16 UTC", "in 0.3h")
	# Once the reset time has passed the note says so instead of a negative count.
	assert "A: 5h 90% (resets now, 1970-01-01 00:16 UTC), 7d 10% (resets now)" in ce.pool_health(probes, 0.9, now=5000)["text"]


def test_pool_health_alerts_on_a_rejected_token() -> None:
	probes = [ce.parse_probe(_probe_text(0.1, 0.1), "A"), ce.parse_probe(_probe_text(0.1, 0.1, ok=False).replace('"OK"', '"API Error: 401 OAuth access token is invalid"'), "B")]
	report = ce.pool_health(probes, 0.9, now=0)
	assert report["auth_failed"] == ["B"] and report["gated"] == [] and report["alert"] is True
	assert (report["next_usable_at"], report["next_usable_in"]) == ("", "")
	assert report["text"].splitlines() == [
		"Claude pool: 0 of 2 account(s) at or above the 90% usage gate, 1 with a rejected token; 1 usable.",
		"A: 5h 10% (resets in 0.3h), 7d 10% (resets in 0.6h)",
		"B: token rejected (auth_failed); rotate CLAUDE_POOL_TOKEN_B",
	]


def test_pool_health_cli_uses_the_config_gate_and_rejects_bad_input() -> None:
	probes = [ce.parse_probe(_probe_text(0.85, 0.1), "A")]
	assert json.loads(_run("pool-health", stdin=json.dumps(probes)).stdout)["alert"] is False
	result = _run("pool-health", "--gate", "0.8", stdin=json.dumps(probes))
	assert json.loads(result.stdout)["gated"] == ["A"]
	assert _run("pool-health", stdin="{}").returncode == 2
	assert _run("pool-health", "--gate", "0", stdin="[]").returncode == 2


# --- trust and support files ---------------------------------------------------


def test_trust_marks_the_workdir_and_keeps_other_keys(tmp_path: Path) -> None:
	home = tmp_path / "home"
	home.mkdir()
	(home / ".claude.json").write_text(json.dumps({"keep": 1, "projects": {"/other": {"x": True}}}), encoding="utf-8")
	work = tmp_path / "work"
	work.mkdir()
	result = _run("trust", "--workdir", str(work), "--home", str(home))
	assert result.returncode == 0
	data = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
	assert data["keep"] == 1
	assert data["projects"]["/other"] == {"x": True}
	assert data["projects"][str(work.resolve())]["hasTrustDialogAccepted"] is True
	assert oct((home / ".claude.json").stat().st_mode & 0o777) == "0o600"


def test_trust_replaces_an_unreadable_file(tmp_path: Path) -> None:
	(tmp_path / ".claude.json").write_text("[1, 2", encoding="utf-8")
	ce.trust_workdir(tmp_path, "/w")
	assert json.loads((tmp_path / ".claude.json").read_text(encoding="utf-8")) == {"projects": {"/w": {"hasTrustDialogAccepted": True}}}


def test_support_files_come_from_the_trusted_roots_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	# A caller checkout's own copy (cwd) is never searched.
	(tmp_path / ".github" / "ai").mkdir(parents=True)
	(tmp_path / ".github" / "ai" / "claude_engine.json").write_text('{"role_defaults": {"PLAN": {"engine": "claude"}}}', encoding="utf-8")
	monkeypatch.chdir(tmp_path)
	monkeypatch.delenv("SUPPORT_ROOT_DIR", raising=False)
	monkeypatch.delenv("GITHUB_WORKSPACE", raising=False)
	assert ce.find_support_file(ce.CONFIG_RELATIVE) == CONFIG
	result = _run("support-file", "--name", "guard-hook", env={"SUPPORT_ROOT_DIR": "", "GITHUB_WORKSPACE": ""})
	assert result.returncode == 0
	assert result.stdout.strip().endswith(".claude/hooks/gh_api_write_guard.py")


def test_support_root_takes_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	(tmp_path / ".github" / "ai").mkdir(parents=True)
	staged = tmp_path / ".github" / "ai" / "claude_engine.json"
	staged.write_text('{"role_defaults": {"PLAN": {"engine": "claude"}}}', encoding="utf-8")
	monkeypatch.setenv("SUPPORT_ROOT_DIR", str(tmp_path))
	config, _ = ce.load_config()
	assert config["role_defaults"]["PLAN"]["engine"] == "claude"


# --- cost_audit.py reads the usage line ------------------------------------------


def test_cost_audit_parses_the_usage_line(tmp_path: Path) -> None:
	spec = importlib.util.spec_from_file_location("cost_audit_for_engine", REPO_ROOT / "scripts" / "cost_audit.py")
	cost_audit = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(cost_audit)
	transcript = tmp_path / "t.jsonl"
	transcript.write_text(SUCCESS, encoding="utf-8")
	usage_line = _run("extract", "--transcript", str(transcript), "--out", str(tmp_path / "o")).stdout.strip()
	log = "\n".join(
		[
			f"2026-10-04T01:00:01.0000000Z {usage_line}",
			f"2026-10-04T01:00:02.0000000Z {usage_line}",
			'2026-10-04T01:00:03.0000000Z {"type": "result", "note": "no usage object"}',
			"2026-10-04T01:00:04.0000000Z not json {\"type\": \"result\"",
		]
	)
	parsed = cost_audit.parse_log(log)
	assert parsed["codex_tokens_used"] == 0
	assert parsed["claude_calls"] == 2
	assert parsed["claude_input_tokens"] == 20
	assert parsed["claude_output_tokens"] == 10
	assert parsed["claude_cache_read_tokens"] == 200
	assert parsed["claude_cache_write_tokens"] == 100
	assert parsed["claude_cost_usd"] == 0.24
	assert parsed["claude_models"]["claude-opus-5-5"]["calls"] == 2
	assert parsed["claude_models"]["claude-opus-5-5"]["cost_usd"] == 0.24


def test_cost_audit_ignores_non_finite_costs() -> None:
	spec = importlib.util.spec_from_file_location("cost_audit_costs", REPO_ROOT / "scripts" / "cost_audit.py")
	cost_audit = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(cost_audit)
	line = json.dumps({"type": "result", "usage": {}, "total_cost_usd": "Infinity"})
	assert cost_audit.parse_log(line)["claude_cost_usd"] == 0.0
	line = json.dumps({"type": "result", "usage": {}, "total_cost_usd": -3})
	assert cost_audit.parse_log(line)["claude_cost_usd"] == 0.0


# --- Phase 6: labels from the event payload --------------------------------------


def test_labels_come_from_the_event_payload_when_unset(tmp_path: Path) -> None:
	event = tmp_path / "event.json"
	event.write_text(json.dumps({"issue": {"labels": [{"name": "bug"}, {"name": "ai:engine-claude"}]}}), encoding="utf-8")
	resolved = _resolve("PLAN", {"GITHUB_EVENT_PATH": str(event)})
	assert (resolved["engine"], resolved["source"], resolved["model"], resolved["effort"]) == ("claude", "label:ai:engine-claude", "claude-opus-5-5", "high")
	event.write_text(json.dumps({"pull_request": {"labels": [{"name": "ai:engine-claude"}, {"name": "ai:codex"}]}}), encoding="utf-8")
	assert _resolve("REVIEW_EDITOR", {"GITHUB_EVENT_PATH": str(event)})["source"] == "label:ai:codex"


def test_an_explicit_empty_label_list_overrides_the_payload(tmp_path: Path) -> None:
	event = tmp_path / "event.json"
	event.write_text(json.dumps({"issue": {"labels": [{"name": "ai:engine-claude"}]}}), encoding="utf-8")
	assert _resolve("PLAN", {"GITHUB_EVENT_PATH": str(event), "AI_ENGINE_LABELS": ""})["engine"] == "codex"


@pytest.mark.parametrize("content", ["not json", "[]", '{"issue": {"labels": "x"}}', '{"issue": {"labels": [1, {"name": 2}]}}'])
def test_an_unusable_payload_means_no_labels(tmp_path: Path, content: str) -> None:
	event = tmp_path / "event.json"
	event.write_text(content, encoding="utf-8")
	assert ce.work_item_labels({"GITHUB_EVENT_PATH": str(event)}) == []
	assert ce.work_item_labels({"GITHUB_EVENT_PATH": str(tmp_path / "absent.json")}) == []


def test_format_reset_in_reads_now_for_a_reset_under_three_minutes_away() -> None:
	assert ce._format_reset_in(60, 0) == "now"
	assert ce._format_reset_in(180, 0) == "in 0.1h"
	assert ce._format_reset_in(None, 0) is None


# --- agent web fetch (Refs #10805, P2) ----------------------------------------

TEMPLATE = REPO_ROOT / "scripts" / "claude_settings.json.tmpl"


def test_web_fetch_constants_name_the_denied_roles() -> None:
	assert ce.CLAUDE_WEB_FETCH_TOOL == "WebFetch"
	# The three security roles plus TG_GROUP_POOL (untrusted Telegram content,
	# a workflow whose trust model promises no network).
	assert set(ce.WEB_FETCH_DENIED_ROLES) == {"SECURITY_JUDGE", "SECURITY_AUDIT", "ALERT_BREAK_GLASS_REVIEWER", "TG_GROUP_POOL"}
	assert all(role in ce.ROLES for role in ce.WEB_FETCH_DENIED_ROLES)


@pytest.mark.parametrize("web_search, expected", [(False, ["Read", "Grep", "Glob", "WebFetch"]), (True, ["Read", "Grep", "Glob", "WebSearch", "WebFetch"])])
def test_render_settings_web_fetch_adds_the_rule_to_read_only(web_search: bool, expected: list) -> None:
	text = TEMPLATE.read_text(encoding="utf-8")
	read = ce.render_settings(text, "/work", "/support/guard.py", profile="read", web_search=web_search, web_fetch=True)
	assert read["permissions"]["allow"] == expected
	write = ce.render_settings(text, "/work", "/support/guard.py", profile="write", web_search=web_search, web_fetch=True)
	assert write["permissions"]["allow"] == []
	assert "WebFetch" not in write["permissions"]["deny"]
	default = ce.render_settings(text, "/work", "/support/guard.py", profile="read")
	assert "WebFetch" not in default["permissions"]["allow"]


@pytest.mark.parametrize("profile, flag, expected", [
	("read", True, ["Read", "Grep", "Glob", "WebFetch"]),
	("read", False, ["Read", "Grep", "Glob"]),
	("write", True, []),
])
def test_settings_cli_web_fetch_flag(tmp_path: Path, profile: str, flag: bool, expected: list) -> None:
	out = tmp_path / "settings.json"
	args = ["settings", "--checkout", str(tmp_path), "--out", str(out), "--profile", profile, "--guard-hook", "/support/guard.py", "--template", str(TEMPLATE)]
	if flag:
		args.append("--web-fetch")
	result = _run(*args)
	assert result.returncode == 0, result.stderr
	assert json.loads(out.read_text(encoding="utf-8"))["permissions"]["allow"] == expected


@pytest.mark.parametrize("role, expected", [
	("SECURITY_JUDGE", "false"),
	("SECURITY_AUDIT", "false"),
	("ALERT_BREAK_GLASS_REVIEWER", "false"),
	("TG_GROUP_POOL", "false"),
	("PANEL_REVIEWER_CHATGPT", "false"),
	("NOT_A_ROLE", "false"),
	("", "false"),
	("IMPLEMENT", "true"),
	("CLARIFY", "true"),
	("REVIEW_EDITOR", "true"),
])
def test_web_fetch_allowed_cli_fails_closed(role: str, expected: str) -> None:
	result = _run("web-fetch-allowed", "--role", role)
	assert result.returncode == 0, result.stderr
	assert result.stdout.strip() == expected


def test_security_roles_never_get_web_fetch() -> None:
	for role in ce.ROLES:
		assert ce.web_fetch_allowed(role) is (role not in ce.WEB_FETCH_DENIED_ROLES)
	for role in ce.WEB_FETCH_DENIED_ROLES:
		assert ce.web_fetch_allowed(role) is False
