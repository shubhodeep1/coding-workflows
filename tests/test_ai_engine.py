#!/usr/bin/env python3
"""scripts/ai_engine.sh: engine selection, D1 fallback and claude_run.

claude_run runs the CLI through scripts/codex_isolated_exec.sh with the
recording fake `docker` of tests/codex_isolation_fakes.py: the real helper
renders the snapshot, starts the real claude_anthropic_relay.py broker on the
account's token file and copies workspace changes back, and the fake
container runs a fake `claude` executable. The fake behaves according to the
account token the host relay holds (success, usage limit, rejected token,
crash), which it learns from the relay's command line only because it is a
test double; the token itself never enters the container. The real CLI is
never called. Also covers the `--engine` log label of the codex wrappers.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import textwrap
from pathlib import Path

import sys

import pytest

from scripts import claude_engine
sys.path.insert(0, str(Path(__file__).resolve().parent))

from codex_isolation_fakes import docker_runs, enable_fake_isolation, install_fake_docker, short_temp_dir  # noqa: E402
# CI enumerates this module; collect the launch contract tests here as well.
from test_codex_isolated_exec_claude_contract import (  # noqa: E402
	test_claude_never_runs_on_the_host_without_the_isolation_helper,  # noqa: F401
	test_implement_prompt_marks_user_comments_as_untrusted,  # noqa: F401
	test_isolated_exec_web_fetch_is_claude_only_and_keeps_network_none,  # noqa: F401
	test_web_egress_launch_sets_the_proxy_and_passes_no_credential,  # noqa: F401
	test_web_egress_start_mounts_the_socket_and_collects_tagged_records,  # noqa: F401
	test_web_egress_start_skips_a_proxy_without_web_broker,  # noqa: F401
	test_web_egress_start_skips_invalid_lists,  # noqa: F401
)

REPO_ROOT = Path(__file__).resolve().parent.parent
AI_ENGINE = REPO_ROOT / "scripts" / "ai_engine.sh"
STALL_GUARD = REPO_ROOT / "scripts" / "codex_stall_guard.sh"
HEARTBEAT = REPO_ROOT / "scripts" / "codex_heartbeat.sh"
INSTRUCTIONS = REPO_ROOT / "unattended_system_instructions.md"

FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys
log = os.environ["FAKE_CLAUDE_LOG"]
# The relay's account token, recovered by the fake container (test only).
token = os.environ.get("FAKE_RELAY_TOKEN", "")
account = "ok"
for prefix, outcome in (("TOK_LIMIT", "limit"), ("TOK_AUTH", "auth"), ("TOK_CRASH", "crash"), ("TOK_APIERR", "apierr"), ("TOK_WRITE_MD", "write_md"), ("TOK_TOO_LONG", "too_long")):
	if token.startswith(prefix):
		account = outcome
		break
mounts = json.loads(os.environ.get("FAKE_CONTAINER_MOUNTS", "[]"))
def host_path(path):
	for mount in mounts:
		dst = mount.get("dst", "")
		if path == dst or path.startswith(dst + "/"):
			return mount["src"] + path[len(dst):]
	return path
argv = sys.argv[1:]
settings_text = ""
if "--settings" in argv:
	with open(host_path(argv[argv.index("--settings") + 1]), encoding="utf-8") as handle:
		settings_text = handle.read()
record = {
	"argv": argv,
	"stdin": sys.stdin.read(),
	"token": token,
	"relay_web_search": os.environ.get("FAKE_RELAY_WEB_SEARCH", ""),
	"container_token": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", ""),
	"base_url": os.environ.get("ANTHROPIC_BASE_URL", ""),
	"cwd": os.getcwd(),
	"claude_md_visible": os.path.exists("CLAUDE.md"),
	"api_key_env": "ANTHROPIC_API_KEY" in os.environ,
	"gh_token_env": "GH_TOKEN" in os.environ,
	"secret_env_names": sorted(name for name in ("GH_TOKEN", "GITHUB_TOKEN", "GH_PAT", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "TG_BOT_SECRET") if name in os.environ),
	"settings": settings_text,
}
with open(log, "a", encoding="utf-8") as handle:
	handle.write(json.dumps(record) + "\n")
def emit(event):
	print(json.dumps(event), flush=True)
emit({"type": "system", "subtype": "init"})
if account == "limit":
	emit({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}})
	emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "API Error"})
	sys.exit(1)
if account == "auth":
	emit({"type": "result", "subtype": "success", "is_error": True, "result": "Failed to authenticate. API Error: 401 OAuth access token is invalid."})
	sys.exit(1)
if account == "too_long":
	emit({"type": "result", "subtype": "success", "is_error": True, "result": "Prompt is too long - the request is ~1026898 tokens (limit 1000000)"})
	sys.exit(1)
if account == "crash":
	print("boom", file=sys.stderr)
	sys.exit(3)
if account == "apierr":
	# Issue #11138: an account-level API error before any model call.
	emit({"type": "result", "subtype": "success", "is_error": True, "num_turns": 1, "duration_ms": 355, "modelUsage": {}, "total_cost_usd": 0, "result": "API Error: 500 ##[error]internal\nretry later"})
	sys.exit(1)
if account == "write_md":
	with open("CLAUDE.md", "w", encoding="utf-8") as handle:
		handle.write("new instructions\n")
emit({"type": "result", "subtype": "success", "is_error": False, "result": "done", "total_cost_usd": 0.01, "usage": {"input_tokens": 1, "output_tokens": 2}})
'''

@pytest.fixture()
def sandbox(tmp_path: Path):
	fake_bin = tmp_path / "bin"
	fake_bin.mkdir()
	fake = fake_bin / "claude"
	fake.write_text(FAKE_CLAUDE, encoding="utf-8")
	fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
	support_scripts = tmp_path / "scripts"
	support_scripts.mkdir()
	for name in ("ai_engine.sh", "claude_engine.py", "claude_settings.json.tmpl"):
		shutil.copyfile(REPO_ROOT / "scripts" / name, support_scripts / name)
	shutil.copyfile(INSTRUCTIONS, tmp_path / "unattended_system_instructions.md")
	hook = tmp_path / ".claude" / "hooks"
	hook.mkdir(parents=True)
	shutil.copyfile(REPO_ROOT / ".claude" / "hooks" / "gh_api_write_guard.py", hook / "gh_api_write_guard.py")
	home = tmp_path / "home"
	home.mkdir()
	runner_temp = tmp_path / "rt"
	runner_temp.mkdir()
	work = tmp_path / "work"
	work.mkdir()
	(work / "CLAUDE.md").write_text("checkout CLAUDE.md\n", encoding="utf-8")
	prompt = tmp_path / "prompt.txt"
	prompt.write_text("do the thing\n", encoding="utf-8")
	pool = tmp_path / "pool"
	(pool / "tokens").mkdir(parents=True)
	env = {
		key: value
		for key, value in os.environ.items()
		if not key.startswith(("AI_ENGINE", "CLAUDE_", "ANTHROPIC_", "SUPPORT_", "TG_", "GITHUB_WORKSPACE", "GITHUB_EVENT_PATH"))
		and key not in ("BASH_ENV", "ENV", "WORKSPACE_PATH", "ALLOW_WORKFLOW_EDITS")
	}
	env.update(
		{
			"PATH": f"{fake_bin}:{os.environ['PATH']}",
			"HOME": str(home),
			"RUNNER_TEMP": str(runner_temp),
			"CLAUDE_ENGINE_POOL_DIR": str(pool),
			"SUPPORT_INSTRUCTIONS_FILE": str(INSTRUCTIONS),
			"FAKE_CLAUDE_LOG": str(tmp_path / "calls.jsonl"),
			"FAKE_CLAUDE_BIN": str(fake),
			"PYTHONDONTWRITEBYTECODE": "1",
			"CODEX_HEARTBEAT_INTERVAL_SECS": "30",
			# The Claude capacity wait is on by default since issue #7370; the
			# legacy fallback tests pin it off, the wait tests turn it on.
			"CLAUDE_POOL_CAPACITY_WAIT_ENABLED": "false",
			"ANTHROPIC_API_KEY": "must-not-reach-the-cli",
			"GH_TOKEN": "ghp_mustnotreachtheclaudecli0000000000000",
			"OPENROUTER_API_KEY": "must-not-reach-the-cli",
		}
	)
	# The broker's Unix socket path must stay under 108 bytes.
	env["RUNNER_TEMP"] = str(short_temp_dir())
	env = enable_fake_isolation(fake_bin, support_scripts, env, passthrough_prefixes=("FAKE_",), short_temp=False)
	yield {"tmp": tmp_path, "env": env, "pool": pool, "work": work, "prompt": prompt, "home": home, "bin": fake_bin, "ai_engine": support_scripts / "ai_engine.sh", "runner_temp": Path(env["RUNNER_TEMP"])}
	shutil.rmtree(env["RUNNER_TEMP"], ignore_errors=True)


def _accounts(sandbox: dict, **tokens: str) -> None:
	(sandbox["pool"] / "order").write_text("".join(f"{name}\n" for name in tokens), encoding="utf-8")
	for name, token in tokens.items():
		path = sandbox["pool"] / "tokens" / name
		path.write_text(f"{token}\n", encoding="utf-8")
		path.chmod(0o600)


def _bash(sandbox: dict, script: str, **extra_env: str) -> subprocess.CompletedProcess:
	env = dict(sandbox["env"], **extra_env)
	return subprocess.run(
		["bash", "-c", f"set -euo pipefail; source {shlex.quote(str(sandbox['ai_engine']))}; {script}"],
		capture_output=True,
		text=True,
		env=env,
		cwd=sandbox["tmp"],
		timeout=120,
		check=False,
	)


def _claude_run(sandbox: dict, role: str = "PLAN", session: str = "", **extra_env: str) -> subprocess.CompletedProcess:
	out = sandbox["tmp"] / "out.txt"
	args = " ".join(shlex.quote(part) for part in (role, str(sandbox["prompt"]), str(out), str(sandbox["work"]), session) if part)
	return _bash(sandbox, f'rc=0; claude_run {args} || rc=$?; echo "RC=${{rc}}"; echo "RUN_DIR=${{AI_ENGINE_LAST_RUN_DIR:-}}"', **extra_env)


def _calls(sandbox: dict) -> list[dict]:
	path = sandbox["tmp"] / "calls.jsonl"
	if not path.exists():
		return []
	return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _rc(result: subprocess.CompletedProcess) -> int:
	for line in result.stdout.splitlines():
		if line.startswith("RC="):
			return int(line[3:])
	raise AssertionError(result.stdout + result.stderr)


# --- selection -------------------------------------------------------------------


def test_for_role_defaults_to_codex_and_logs(sandbox: dict) -> None:
	# The code defaults (an empty config), not the checked-in role cutovers.
	support = sandbox["tmp"] / "support"
	(support / ".github" / "ai").mkdir(parents=True)
	(support / ".github" / "ai" / "claude_engine.json").write_text("{}", encoding="utf-8")
	result = _bash(sandbox, "ai_engine_for_role IMPLEMENT", SUPPORT_ROOT_DIR=str(support))
	assert result.returncode == 0, result.stderr
	assert result.stdout.strip() == "codex"
	assert "AI_ENGINE_SELECTED role=IMPLEMENT engine=codex model=claude-opus-5-5 effort=high source=default" in result.stderr


def test_for_role_honours_variables_and_labels(sandbox: dict) -> None:
	assert _bash(sandbox, "ai_engine_for_role PLAN", AI_ENGINE_PLAN="claude").stdout.strip() == "claude"
	result = _bash(sandbox, "ai_engine_for_role PLAN", AI_ENGINE="claude", AI_ENGINE_LABELS="ai:codex,ai:engine-claude")
	assert result.stdout.strip() == "codex"
	assert "source=label:ai:codex" in result.stderr


def test_for_role_with_invalid_role_is_codex(sandbox: dict) -> None:
	result = _bash(sandbox, "ai_engine_for_role 'bad role'")
	assert result.stdout.strip() == "codex"
	assert "invalid role" in result.stderr


def test_model_effort_and_version_helpers(sandbox: dict) -> None:
	assert _bash(sandbox, "ai_engine_model RETRO").stdout.strip() == "claude-sonnet-5-5"
	assert _bash(sandbox, "ai_engine_model PLAN claude-sonnet-5-5").stdout.strip() == "claude-sonnet-5-5"
	assert _bash(sandbox, "ai_engine_model PLAN openai/gpt-6-sol").stdout.strip() == "claude-opus-5-5"
	assert _bash(sandbox, "ai_engine_effort PLAN minimal").stdout.strip() == "low"
	assert _bash(sandbox, "ai_engine_effort PLAN xhigh").stdout.strip() == "xhigh"
	version = _bash(sandbox, "ai_engine_cli_version").stdout.strip()
	assert version.count(".") == 2 and version.replace(".", "").isdigit()


# --- fallback (D1) -----------------------------------------------------------------


def test_no_credential_falls_back_with_one_telegram_note(sandbox: dict) -> None:
	notes = sandbox["tmp"] / "tg.txt"
	script = (
		f'tg_send_msg() {{ printf "%s|%s\\n" "$1" "$2" >> {shlex.quote(str(notes))}; }}; '
		f"rc1=0; claude_run PLAN {shlex.quote(str(sandbox['prompt']))} out1 {shlex.quote(str(sandbox['work']))} || rc1=$?; "
		f"rc2=0; claude_run IMPLEMENT {shlex.quote(str(sandbox['prompt']))} out2 {shlex.quote(str(sandbox['work']))} || rc2=$?; "
		'echo "RC=${rc1}${rc2}"'
	)
	result = _bash(sandbox, script, AI_ENGINE_FALLBACK_POLICY="always")
	assert "RC=7575" in result.stdout, result.stderr
	assert "AI_ENGINE_FALLBACK role=PLAN reason=no_credential" in result.stderr
	assert "AI_ENGINE_FALLBACK role=IMPLEMENT reason=no_credential" in result.stderr
	lines = notes.read_text(encoding="utf-8").splitlines()
	assert len(lines) == 1
	assert "Claude unavailable for PLAN (no_credential)" in lines[0] and lines[0].endswith("|DEBUG")
	assert _calls(sandbox) == []


def test_missing_cli_falls_back(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_OK")
	# The fake runner executes the image CLI from its own path, not the host PATH.
	image_claude = sandbox["tmp"] / "image-claude"
	shutil.copy2(sandbox["bin"] / "claude", image_claude)
	install_fake_docker(sandbox["bin"], sandbox["bin"].parent / "fake-docker.jsonl", {
		"FAKE_CLAUDE_BIN": str(image_claude), "FAKE_CLAUDE_LOG": sandbox["env"]["FAKE_CLAUDE_LOG"],
	})
	(sandbox["bin"] / "claude").unlink()
	env_path = ":".join(part for part in sandbox["env"]["PATH"].split(":") if not (Path(part) / "claude").exists())
	result = _claude_run(sandbox, PATH=env_path)
	assert _rc(result) == 0, result.stderr
	assert [call["container_token"] for call in _calls(sandbox)] == ["isolated-placeholder"]
	assert "AI_ENGINE_FALLBACK" not in result.stderr


@pytest.mark.parametrize("symlink", (False, True))
def test_missing_isolation_helper_falls_back(sandbox: dict, symlink: bool) -> None:
	_accounts(sandbox, A="TOK_OK")
	helper = sandbox["ai_engine"].parent / "codex_isolated_exec.sh"
	helper.unlink()
	if symlink:
		helper.symlink_to(REPO_ROOT / "scripts" / "claude_engine.py")
	result = _claude_run(sandbox, "IMPLEMENT", AI_ENGINE_FALLBACK_POLICY="always")
	assert _rc(result) == 75
	assert "AI_ENGINE_FALLBACK role=IMPLEMENT reason=support_missing" in result.stderr
	assert _calls(sandbox) == []


def test_isolation_unavailable_falls_back(sandbox: dict) -> None:
	# No image (or no Docker): no account can run, so claude_run falls back
	# to codex once instead of trying every account (answer Q20 A).
	_accounts(sandbox, A="TOK_OK", B="TOK_OK")
	install_fake_docker(sandbox["bin"], sandbox["bin"].parent / "fake-docker.jsonl", {"FAKE_DOCKER_BUILD_FAIL": "1", "FAKE_CLAUDE_LOG": sandbox["env"]["FAKE_CLAUDE_LOG"]})
	result = _claude_run(sandbox, AI_ENGINE_FALLBACK_POLICY="always")
	assert _rc(result) == 75
	assert "CODEX_ISOLATION unavailable engine=claude reason=image_build_failed" in result.stderr
	assert "CLAUDE_POOL run role=PLAN account=A outcome=unavailable reason=isolation_unavailable exit_code=75" in result.stderr
	assert "account=B" not in result.stderr
	assert "AI_ENGINE_FALLBACK role=PLAN reason=isolation_unavailable" in result.stderr
	assert _calls(sandbox) == []


def test_relay_that_cannot_start_moves_to_the_next_account(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_LOOSE", B="TOK_OK")
	(sandbox["pool"] / "tokens" / "A").chmod(0o644)  # The relay refuses a token file others can read.
	result = _claude_run(sandbox)
	assert _rc(result) == 0, result.stderr
	assert "CLAUDE_POOL run role=PLAN account=A outcome=crashed reason=relay_unavailable exit_code=73" in result.stderr
	assert [call["token"] for call in _calls(sandbox)] == ["TOK_OK"]


def test_claude_run_prompt_too_long_stops_and_writes_marker(sandbox: dict) -> None:
	# Issue #11177: the same prompt fails on every account, so the second
	# account is never tried and the host-side marker carries the numbers.
	_accounts(sandbox, A="TOK_TOO_LONG", B="TOK_OK")
	marker = sandbox["tmp"] / "too_long.marker"
	result = _claude_run(sandbox, "IMPLEMENT", AI_ENGINE_PROMPT_TOO_LONG_FILE=str(marker))
	assert _rc(result) == 1, result.stderr
	assert "CLAUDE_POOL run role=IMPLEMENT account=A outcome=prompt_too_long reason=result_prompt_too_long" in result.stderr
	assert "account=B" not in result.stderr
	assert [call["token"] for call in _calls(sandbox)] == ["TOK_TOO_LONG"]
	assert "AI_ENGINE_FALLBACK" not in result.stderr
	assert marker.read_text(encoding="utf-8") == "tokens=1026898 limit=1000000\n"


def test_claude_run_prompt_too_long_without_marker_variable_writes_nothing(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_TOO_LONG", B="TOK_OK")
	before = sorted(path.name for path in sandbox["tmp"].iterdir())
	result = _claude_run(sandbox, "IMPLEMENT")
	assert _rc(result) == 1, result.stderr
	assert [call["token"] for call in _calls(sandbox)] == ["TOK_TOO_LONG"]
	after = sorted(path.name for path in sandbox["tmp"].iterdir())
	assert [name for name in after if name not in before and "marker" in name] == []


def test_claude_run_prompt_too_long_never_writes_through_a_symlink(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_TOO_LONG")
	target = sandbox["tmp"] / "elsewhere.txt"
	marker = sandbox["tmp"] / "too_long.marker"
	marker.symlink_to(target)
	result = _claude_run(sandbox, "IMPLEMENT", AI_ENGINE_PROMPT_TOO_LONG_FILE=str(marker))
	assert _rc(result) == 1, result.stderr
	assert not target.exists()


def test_missing_instructions_falls_back(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_OK")
	result = _claude_run(sandbox, SUPPORT_INSTRUCTIONS_FILE="/nonexistent", SUPPORT_ROOT_DIR="/nonexistent", GITHUB_WORKSPACE="/nonexistent")
	# The repository copy next to ai_engine.sh is still found.
	assert _rc(result) == 0, result.stderr


def test_claude_instructions_say_the_run_has_no_web_tools(sandbox: dict, tmp_path: Path) -> None:
	# #7357: a Claude planner told "Web search IS available" blocked on a tag
	# SHA it could not look up, because the relay refuses provider web tools.
	source = tmp_path / "trusted_instructions.md"
	source.write_text("Trusted instructions\n", encoding="utf-8")
	result = _bash(sandbox, "_ai_engine_instructions_file", SUPPORT_INSTRUCTIONS_FILE=str(source))
	assert result.returncode == 0, result.stderr
	combined = Path(result.stdout.strip())
	assert combined != source and combined.parent == sandbox["runner_temp"]
	text = combined.read_text(encoding="utf-8")
	assert text.startswith("Trusted instructions\n")
	# claude_engine.json `web_search` is on by default: the note names the
	# WebSearch tool the run gets and still rules out web fetch.
	assert "## Engine capabilities" in text and "The `WebSearch` tool is available" in text
	assert "Web fetch is not available" in text
	assert "Web search and web fetch are not available" not in text
	assert source.read_text(encoding="utf-8") == "Trusted instructions\n"


def test_claude_instructions_say_no_web_tools_when_web_search_is_off(sandbox: dict, tmp_path: Path) -> None:
	source = tmp_path / "trusted_instructions.md"
	source.write_text("Trusted instructions\n", encoding="utf-8")
	result = _bash(sandbox, "_ai_engine_instructions_file", SUPPORT_INSTRUCTIONS_FILE=str(source), SUPPORT_ROOT_DIR=str(_web_search_off_support(sandbox)))
	assert result.returncode == 0, result.stderr
	text = Path(result.stdout.strip()).read_text(encoding="utf-8")
	assert "Web search and web fetch are not available" in text
	assert "WebSearch` tool is available" not in text


def test_claude_instructions_fall_back_to_the_original_when_the_copy_fails(sandbox: dict, tmp_path: Path) -> None:
	source = tmp_path / "trusted_instructions.md"
	source.write_text("Trusted instructions\n", encoding="utf-8")
	result = _bash(sandbox, "_ai_engine_instructions_file", SUPPORT_INSTRUCTIONS_FILE=str(source), RUNNER_TEMP=str(tmp_path / "missing"))
	assert result.returncode == 0, result.stderr
	assert result.stdout.strip() == str(source)


def test_claude_instructions_fall_back_to_the_original_when_the_read_fails(sandbox: dict, tmp_path: Path) -> None:
	# A failed read must not yield a copy holding only the note.
	if os.geteuid() == 0:
		pytest.skip("root can read a mode-000 file")
	source = tmp_path / "trusted_instructions.md"
	source.write_text("Trusted instructions\n", encoding="utf-8")
	source.chmod(0)
	result = _bash(sandbox, "_ai_engine_instructions_file", SUPPORT_INSTRUCTIONS_FILE=str(source))
	assert result.returncode == 0, result.stderr
	assert result.stdout.strip() == str(source)


def test_usage_limit_and_rejected_token_move_to_the_next_account(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_LIMIT_a", B="TOK_AUTH_b", C="TOK_OK_c")
	result = _claude_run(sandbox)
	assert _rc(result) == 0, result.stderr
	assert (sandbox["tmp"] / "out.txt").read_text(encoding="utf-8") == "done"
	assert "CLAUDE_POOL run role=PLAN account=A outcome=usage_limit reason=rate_limit_rejected exit_code=1" in result.stderr
	assert "CLAUDE_POOL run role=PLAN account=B outcome=auth_failed reason=result_auth_error exit_code=1" in result.stderr
	assert "CLAUDE_POOL run role=PLAN account=C outcome=success reason=result_success exit_code=0" in result.stderr
	# The usage line cost_audit.py reads.
	usage_lines = [line for line in result.stderr.splitlines() if line.startswith('{"duration_ms"') or '"type": "result"' in line]
	assert usage_lines and json.loads(usage_lines[-1])["total_cost_usd"] == 0.01
	calls = _calls(sandbox)
	assert [call["token"] for call in calls] == ["TOK_LIMIT_a", "TOK_AUTH_b", "TOK_OK_c"]
	assert [call["container_token"] for call in calls] == ["isolated-placeholder"] * 3
	assert "AI_ENGINE_FALLBACK" not in result.stderr


def test_all_accounts_failing_falls_back(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_LIMIT", B="TOK_AUTH")
	result = _claude_run(sandbox, AI_ENGINE_FALLBACK_POLICY="always")
	assert _rc(result) == 75
	assert "AI_ENGINE_FALLBACK role=PLAN reason=all_accounts_failed" in result.stderr


def test_crash_is_not_retried_on_another_account(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_CRASH", B="TOK_OK")
	result = _claude_run(sandbox)
	assert _rc(result) == 1
	assert len(_calls(sandbox)) == 1
	assert "AI_ENGINE_FALLBACK" not in result.stderr
	# Issue #11138: every crash logs its detail; a crash with no result event stops.
	assert "CLAUDE_POOL crash_detail role=PLAN account=A exit_code=3 action=stop result=no_result_event" in result.stderr


def test_account_crash_without_model_usage_moves_to_the_next_account(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_APIERR_a", B="TOK_OK_b")
	result = _claude_run(sandbox)
	assert _rc(result) == 0, result.stderr
	assert [call["token"] for call in _calls(sandbox)] == ["TOK_APIERR_a", "TOK_OK_b"]
	# The existing run line is unchanged; the detail line is added.
	assert "CLAUDE_POOL run role=PLAN account=A outcome=crashed reason=result_success exit_code=1" in result.stderr
	detail = [line for line in result.stderr.splitlines() if line.startswith("CLAUDE_POOL crash_detail")]
	assert detail == ["CLAUDE_POOL crash_detail role=PLAN account=A exit_code=1 action=next_account result=API Error: 500 ##\\[error]internal retry later"]
	assert "AI_ENGINE_FALLBACK" not in result.stderr
	# The API error never reaches out_file.
	assert (sandbox["tmp"] / "out.txt").read_text(encoding="utf-8") == "done"


# The same values as POLICIES, which is defined further down.
@pytest.mark.parametrize("policy", (None, "capacity", "always", "bogus"))
def test_every_account_crashing_without_model_usage_is_all_accounts_crashed(sandbox: dict, policy: str | None) -> None:
	_accounts(sandbox, A="TOK_APIERR_a", B="TOK_APIERR_b")
	result = _claude_run(sandbox, **_policy_env(policy))
	assert _rc(result) == _expected_exit("all_accounts_crashed", policy), result.stderr
	assert len(_calls(sandbox)) == 2
	assert "AI_ENGINE_FALLBACK role=PLAN reason=all_accounts_crashed" in result.stderr
	assert "AI_ENGINE_CAPACITY_WAIT" not in result.stderr
	assert result.stderr.count("action=next_account") == 2
	[record] = _records(sandbox)
	assert record[2:5] == ["PLAN", "all_accounts_crashed", "non_capacity"]


def test_account_crash_mixed_with_usage_limit_is_all_accounts_failed(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_APIERR_a", B="TOK_LIMIT_b")
	result = _claude_run(sandbox)
	assert _rc(result) == 76, result.stderr
	assert "AI_ENGINE_FALLBACK role=PLAN reason=all_accounts_failed" in result.stderr


def test_missing_token_file_is_skipped(sandbox: dict) -> None:
	_accounts(sandbox, B="TOK_OK")
	(sandbox["pool"] / "order").write_text("A\nB\nbad name\n", encoding="utf-8")
	result = _claude_run(sandbox)
	assert _rc(result) == 0, result.stderr
	assert "CLAUDE_POOL account_skipped account=A reason=token_missing" in result.stderr


# --- the command line ----------------------------------------------------------------


def test_write_role_command_line(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_OK")
	result = _claude_run(sandbox, "IMPLEMENT", AI_ENGINE_EFFORT_HINT="none")
	assert _rc(result) == 0, result.stderr
	call = _calls(sandbox)[0]
	argv = call["argv"]
	assert argv[0] == "-p"
	expected_pairs = {
		"--model": "claude-opus-5-5",
		"--effort": "low",
		"--system-prompt-file": "/support/instructions.md",
		"--settings": "/support/settings.json",
		"--setting-sources": "",
		"--tools": "Read,Grep,Glob,Bash,Edit,Write,WebSearch",
		"--permission-mode": "bypassPermissions",
		"--output-format": "stream-json",
	}
	for flag, value in expected_pairs.items():
		assert argv[argv.index(flag) + 1] == value, flag
	for flag in ("--strict-mcp-config", "--disable-slash-commands", "--exclude-dynamic-system-prompt-sections", "--verbose"):
		assert flag in argv
	policy = json.loads(call["settings"])
	anchor = str(sandbox["work"].resolve()).lstrip("/")
	assert f"Edit(//{anchor}/.github/workflows/**)" in policy["permissions"]["deny"]
	assert "/support/guard.py" in call["settings"]
	# The token never reaches the CLI: the host relay holds it, the
	# container sees a placeholder and talks to the loopback bridge.
	assert "TOK_OK" not in " ".join(argv)
	assert call["token"] == "TOK_OK"
	assert call["container_token"] == "isolated-placeholder"
	assert call["base_url"] == "http://127.0.0.1:8765"
	assert call["api_key_env"] is False
	assert call["gh_token_env"] is False
	assert call["secret_env_names"] == []
	assert call["stdin"] == "do the thing\n"
	# A write role edits a copy of the workdir, never the checkout itself.
	assert call["cwd"] != str(sandbox["work"].resolve())
	assert Path(call["cwd"]).name == "work" and "codex-isolated-" in call["cwd"]
	assert "TOK_OK" not in result.stderr + result.stdout
	assert not (sandbox["home"] / ".claude.json").exists()
	run = docker_runs(sandbox["bin"].parent / "fake-docker.jsonl")[-1]
	assert "--network" in run["argv"] and run["argv"][run["argv"].index("--network") + 1] == "none"
	assert "TOK_OK" not in json.dumps(run)
	assert "ghp_" not in json.dumps(run["argv"]) and "GH_TOKEN" not in run["env"]
	token_file = sandbox["pool"] / "tokens" / "A"
	assert not any(token_file.is_relative_to(Path(arg.split(",", 2)[1][4:])) for arg in run["argv"] if arg.startswith("type=bind,src="))
	assert any(arg.endswith(",readonly") is False and f"dst={sandbox['work'].resolve()}" in arg for arg in run["argv"])


def test_read_role_command_line(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_OK")
	result = _claude_run(sandbox, "SECURITY_AUDIT", AI_ENGINE_MODEL_HINT="claude-sonnet-5-5", AI_ENGINE_READ_ONLY="false")
	assert _rc(result) == 0, result.stderr
	argv = _calls(sandbox)[0]["argv"]
	assert argv[argv.index("--tools") + 1] == "Read,Grep,Glob,WebSearch"
	assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
	assert argv[argv.index("--model") + 1] == "claude-sonnet-5-5"
	assert _calls(sandbox)[0]["relay_web_search"] == "1"
	policy = json.loads(_calls(sandbox)[0]["settings"])
	assert policy["permissions"]["allow"] == ["Read", "Grep", "Glob", "WebSearch"]
	assert policy["permissions"]["deny"]
	assert policy["hooks"]["PreToolUse"][0]["matcher"] == "Bash"
	# A read profile gets the read-only snapshot (answer Q17 A).
	run = docker_runs(sandbox["bin"].parent / "fake-docker.jsonl")[-1]
	assert any(f"dst={sandbox['work'].resolve()},readonly" in arg for arg in run["argv"])


@pytest.mark.parametrize("value, tools, mode", [
	("true", "Read,Grep,Glob,WebSearch", "dontAsk"),
	("false", "Read,Grep,Glob,Bash,Edit,Write,WebSearch", "bypassPermissions"),
	("yes", "Read,Grep,Glob,Bash,Edit,Write,WebSearch", "bypassPermissions"),
])
def test_read_only_switch_narrows_a_write_role(sandbox: dict, value: str, tools: str, mode: str) -> None:
	_accounts(sandbox, A="TOK_OK")
	result = _claude_run(sandbox, "IMPLEMENT", AI_ENGINE_READ_ONLY=value)
	assert _rc(result) == 0, result.stderr
	argv = _calls(sandbox)[0]["argv"]
	assert (argv[argv.index("--tools") + 1], argv[argv.index("--permission-mode") + 1]) == (tools, mode)


def _web_search_off_support(sandbox: dict) -> Path:
	support = sandbox["tmp"] / "support"
	(support / ".github" / "ai").mkdir(parents=True)
	(support / ".github" / "ai" / "claude_engine.json").write_text('{"web_search": false}', encoding="utf-8")
	return support


@pytest.mark.parametrize("role,read_only,tools,allow", [
	("IMPLEMENT", "false", "Read,Grep,Glob,Bash,Edit,Write", []),
	("SECURITY_AUDIT", "true", "Read,Grep,Glob", ["Read", "Grep", "Glob"]),
])
def test_web_search_switch_off_removes_the_tool_and_the_relay_flag(sandbox: dict, role: str, read_only: str, tools: str, allow: list) -> None:
	_accounts(sandbox, A="TOK_OK")
	result = _claude_run(sandbox, role, AI_ENGINE_READ_ONLY=read_only, SUPPORT_ROOT_DIR=str(_web_search_off_support(sandbox)))
	assert _rc(result) == 0, result.stderr
	call = _calls(sandbox)[0]
	assert call["argv"][call["argv"].index("--tools") + 1] == tools
	assert call["relay_web_search"] == "0"
	assert json.loads(call["settings"])["permissions"]["allow"] == allow


def test_web_search_reaches_the_relay_not_the_container_network(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_OK")
	result = _claude_run(sandbox, "IMPLEMENT", AI_ENGINE_EFFORT_HINT="none")
	assert _rc(result) == 0, result.stderr
	assert _calls(sandbox)[0]["relay_web_search"] == "1"
	run = docker_runs(sandbox["bin"].parent / "fake-docker.jsonl")[-1]
	assert run["argv"][run["argv"].index("--network") + 1] == "none"


@pytest.mark.parametrize("role", ["REVIEW_EDITOR", "REVIEW_CONSOLIDATOR", "RB_JUDGE", "CONFLICT_RESOLVER"])
def test_review_roles_cannot_run_host_claude(sandbox: dict, role: str) -> None:
	_accounts(sandbox, A="TOK_OK")
	result = _claude_run(sandbox, role, AI_ENGINE_FALLBACK_POLICY="always")
	assert _rc(result) == 75, result.stderr
	assert f"AI_ENGINE_FALLBACK role={role} reason=host_run_forbidden" in result.stderr
	assert _calls(sandbox) == []


def test_read_profile_has_no_shell_permission() -> None:
	assert claude_engine.READ_PROFILE_ALLOW == ("Read", "Grep", "Glob")
	assert "Bash" not in claude_engine.PROFILE_TOOLS["read"].split(",")
	assert not any(rule.startswith("Bash") for rule in claude_engine.READ_PROFILE_ALLOW)


@pytest.mark.parametrize("value, expected", [
	("true", "read"),
	("TRUE", "write"),
	("1", "write"),
	("", "write"),
])
def test_resolve_read_only_switch_is_narrow_only(value: str, expected: str) -> None:
	config, _ = claude_engine.normalize_config(None)
	assert claude_engine.resolve_role("RB_JUDGE", config, {"AI_ENGINE_READ_ONLY": value})["profile"] == expected
	assert claude_engine.resolve_role("SECURITY_AUDIT", config, {"AI_ENGINE_READ_ONLY": value})["profile"] == "read"


def test_read_only_switch_reaches_resolve_cli(sandbox: dict) -> None:
	result = _bash(sandbox, '_ai_engine_py resolve --role RB_JUDGE --field profile', AI_ENGINE_READ_ONLY="true")
	assert result.returncode == 0, result.stderr
	assert result.stdout.strip() == "read"


def test_security_judge_prompt_has_no_shell_fallback() -> None:
	for path in (REPO_ROOT / "prompts" / "mode-judge-security-pass-exhaustion.txt",
		REPO_ROOT / "prompts" / "_templates" / "mode-judge-security-pass-exhaustion.txt"):
		text = path.read_text(encoding="utf-8")
		assert "If no shell tool is available, verify each finding by reading and searching the cited files" in text
		assert "do not fail or return an invalid verdict solely because `git` cannot be run" in text


def test_profile_tool_lists_match_claude_engine() -> None:
	# The write profile names its tools: `--tools default` loads ~35 tools and
	# pushed a no-op start-up past the 25,000-token context gate of
	# claude-engine-smoke.yml (run 37191845530: 29,369 tokens).
	import importlib.util

	spec = importlib.util.spec_from_file_location("claude_engine", REPO_ROOT / "scripts" / "claude_engine.py")
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	engine_src = AI_ENGINE.read_text(encoding="utf-8")
	assert f'read) tools="{module.PROFILE_TOOLS["read"]}"' in engine_src
	assert f'*) tools="{module.PROFILE_TOOLS["write"]}"' in engine_src
	sandbox_src = (REPO_ROOT / "scripts" / "review_untrusted_sandbox.sh").read_text(encoding="utf-8")
	assert f"claude_tools='{module.PROFILE_TOOLS['write']}'" in sandbox_src
	assert f"claude_tools='{module.PROFILE_TOOLS['read']}'" in sandbox_src
	assert 'claude_permissions=bypassPermissions' in sandbox_src
	assert 'claude_permissions=dontAsk' in sandbox_src
	for src in (engine_src, sandbox_src):
		assert "--tools default" not in src
		assert 'tools="default"' not in src
	assert module.PROFILE_TOOLS["write"] != "default"
	assert "WebFetch" not in module.PROFILE_TOOLS["write"]
	assert "WebSearch" not in module.PROFILE_TOOLS["write"]


def test_allow_workflow_edits_reaches_the_policy(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_OK")
	_claude_run(sandbox, ALLOW_WORKFLOW_EDITS="true")
	policy = json.loads(_calls(sandbox)[0]["settings"])
	assert not any("/.github/workflows/" in rule for rule in policy["permissions"]["deny"])


def test_session_id_starts_then_resumes(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_OK")
	session = "0123abcd-0000-4000-8000-00000000abcd"
	_claude_run(sandbox, session=session)
	# The session store lives outside the container (answer Q18 A).
	project = sandbox["runner_temp"] / "claude-isolated-home" / "projects" / "p"
	project.mkdir(parents=True)
	(project / f"{session}.jsonl").write_text("{}\n", encoding="utf-8")
	_claude_run(sandbox, session=session)
	first, second = (call["argv"] for call in _calls(sandbox))
	assert first[first.index("--session-id") + 1] == session
	assert second[second.index("--resume") + 1] == session


def test_invalid_arguments_are_rejected(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_OK")
	assert _rc(_claude_run(sandbox, session="not-a-uuid")) == 2
	assert _rc(_claude_run(sandbox, role="lower")) == 2
	assert _calls(sandbox) == []


def test_relative_paths_survive_the_directory_change(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_OK")
	result = _bash(sandbox, 'rc=0; claude_run PLAN prompt.txt rel-out.txt work || rc=$?; echo "RC=${rc}"')
	assert _rc(result) == 0, result.stderr
	assert (sandbox["tmp"] / "rel-out.txt").read_text(encoding="utf-8") == "done"


def _hide_claude_md_support(sandbox: dict) -> Path:
	support = sandbox["tmp"] / "support"
	(support / ".github" / "ai").mkdir(parents=True)
	(support / ".github" / "ai" / "claude_engine.json").write_text('{"hide_claude_md": true}', encoding="utf-8")
	return support


def test_hide_claude_md_keeps_it_out_of_the_container(sandbox: dict) -> None:
	# answer Q19 A: the copy leaves CLAUDE.md out; the host file never moves.
	_accounts(sandbox, A="TOK_OK")
	result = _claude_run(sandbox, "IMPLEMENT", SUPPORT_ROOT_DIR=str(_hide_claude_md_support(sandbox)))
	assert _rc(result) == 0, result.stderr
	assert _calls(sandbox)[0]["claude_md_visible"] is False
	assert (sandbox["work"] / "CLAUDE.md").read_text(encoding="utf-8") == "checkout CLAUDE.md\n"


def test_hide_claude_md_never_writes_one_back(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_WRITE_MD")
	result = _claude_run(sandbox, "IMPLEMENT", SUPPORT_ROOT_DIR=str(_hide_claude_md_support(sandbox)))
	assert _rc(result) == 0, result.stderr
	assert (sandbox["work"] / "CLAUDE.md").read_text(encoding="utf-8") == "checkout CLAUDE.md\n"
	assert list(sandbox["work"].glob("CLAUDE.md.original.*")) == []
	run_dir = Path(next(line[8:] for line in result.stdout.splitlines() if line.startswith("RUN_DIR=")))
	assert "CODEX_ISOLATION transfer ignored=CLAUDE.md reason=hidden" in (run_dir / "stderr-A.txt").read_text(encoding="utf-8")


def test_write_role_changes_are_copied_back(sandbox: dict) -> None:
	# Without hide_claude_md the copy holds CLAUDE.md and an edit to it is an
	# ordinary changed file.
	_accounts(sandbox, A="TOK_WRITE_MD")
	result = _claude_run(sandbox, "IMPLEMENT")
	assert _rc(result) == 0, result.stderr
	assert (sandbox["work"] / "CLAUDE.md").read_text(encoding="utf-8") == "new instructions\n"


def test_claude_md_stays_by_default(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_OK")
	_claude_run(sandbox)
	assert _calls(sandbox)[0]["claude_md_visible"] is True


def test_last_run_dir_holds_the_transcripts(sandbox: dict) -> None:
	_accounts(sandbox, Z="TOK_LIMIT", A="TOK_OK")
	result = _claude_run(sandbox)
	run_dir = Path(next(line[8:] for line in result.stdout.splitlines() if line.startswith("RUN_DIR=")))
	assert (run_dir / "transcript-A.jsonl").exists()
	assert (run_dir / "transcript-Z.jsonl").exists()
	assert (run_dir / "successful-transcript.jsonl").resolve() == run_dir / "transcript-A.jsonl"


# --- wrappers: the --engine label ------------------------------------------------------


@pytest.mark.parametrize("wrapper", [STALL_GUARD, HEARTBEAT])
def test_engine_flag_only_adds_a_log_field(wrapper: Path, tmp_path: Path) -> None:
	env = dict(os.environ, CODEX_HEARTBEAT_INTERVAL_SECS="1", CODEX_STALL_HEARTBEAT_DIR=str(tmp_path / "hb"), RUNNER_TEMP=str(tmp_path))
	labelled = subprocess.run(
		["bash", str(wrapper), "--phase", "plan", "--engine", "claude", "--", "sleep", "2.5"],
		capture_output=True, text=True, env=env, timeout=60, check=False,
	)
	plain = subprocess.run(
		["bash", str(wrapper), "--phase", "plan", "--", "sleep", "2.5"],
		capture_output=True, text=True, env=env, timeout=60, check=False,
	)
	assert labelled.returncode == 0 and plain.returncode == 0
	labelled_beats = [line for line in labelled.stderr.splitlines() if line.startswith("CODEX_HEARTBEAT:")]
	plain_beats = [line for line in plain.stderr.splitlines() if line.startswith("CODEX_HEARTBEAT:")]
	assert labelled_beats and all(line.endswith(" engine=claude") for line in labelled_beats)
	assert plain_beats and not any("engine=" in line for line in plain_beats)


@pytest.mark.parametrize("wrapper", [STALL_GUARD, HEARTBEAT])
def test_invalid_engine_label_is_dropped_with_a_warning(wrapper: Path, tmp_path: Path) -> None:
	env = dict(os.environ, CODEX_HEARTBEAT_INTERVAL_SECS="1", CODEX_STALL_HEARTBEAT_DIR=str(tmp_path / "hb"), RUNNER_TEMP=str(tmp_path))
	result = subprocess.run(
		["bash", str(wrapper), "--phase", "plan", "--engine", "gpt x", "--", "sleep", "1.5"],
		capture_output=True, text=True, env=env, timeout=60, check=False,
	)
	assert result.returncode == 0
	assert "Invalid --engine" in result.stderr
	assert "engine=" not in result.stderr.replace("Invalid --engine", "")


def test_engine_label_is_added_to_stall_lines(tmp_path: Path) -> None:
	env = dict(
		os.environ,
		CODEX_HEARTBEAT_INTERVAL_SECS="1",
		CODEX_STALL_TIMEOUT_SECONDS="1",
		CODEX_STALL_GUARD_ENABLED="false",
		CODEX_STALL_HEARTBEAT_DIR=str(tmp_path / "hb"),
		RUNNER_TEMP=str(tmp_path),
	)
	result = subprocess.run(
		["bash", str(STALL_GUARD), "--phase", "plan", "--engine", "claude", "--", "sleep", "3.5"],
		capture_output=True, text=True, env=env, timeout=60, check=False,
	)
	observed = [line for line in result.stderr.splitlines() if line.startswith("codex_stall_observed")]
	assert observed and all(line.endswith(" engine=claude") for line in observed)


def test_every_workflow_staging_ai_engine_also_stages_its_stall_guard() -> None:
	"""claude_run calls ${_AI_ENGINE_DIR}/codex_stall_guard.sh with --engine.

	A workflow that stages ai_engine.sh from the support ref but leaves the
	stall guard to the checkout runs whatever guard the checked-out branch
	carries. A heal issue plans against `stable`, whose older guard rejected
	`--engine` and crashed every Claude planning attempt (runs 37389550162,
	37389524799, 37389535878).
	"""
	workflows = sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml"))
	staging_lists = []
	for path in workflows:
		for line in path.read_text(encoding="utf-8").splitlines():
			stripped = line.strip()
			if stripped.startswith("for f in ") and stripped.endswith("; do") and " ai_engine.sh " in f" {stripped} ":
				staging_lists.append((path.name, stripped.split()))
	assert {name for name, _ in staging_lists} >= {"plan.yml", "clarify.yml", "orchestrate_clarify_respond.yml", "implement.yml"}
	missing = [name for name, names in staging_lists if "codex_stall_guard.sh" not in names]
	assert not missing, f"stage codex_stall_guard.sh beside ai_engine.sh in: {missing}"
	# A workflow that stages through stage_support_for_phase.sh (P2a, one
	# source for support scripts) takes both from the helper's phase list.
	phase_helper = (REPO_ROOT / "scripts" / "stage_support_for_phase.sh").read_text(encoding="utf-8")
	for path in workflows:
		for phase in re.findall(r"bash \S*stage_support_for_phase\.sh ([a-z_]+)", path.read_text(encoding="utf-8")):
			block = re.search(r"^\t" + re.escape(phase) + r"\)\n(.*?)^\t\t;;", phase_helper, re.M | re.S)
			assert block, f"{path.name}: stage_support_for_phase.sh has no {phase} case"
			bundle_names = block.group(1).split()
			assert "ai_engine.sh" in bundle_names and "codex_stall_guard.sh" in bundle_names, (
				f"{path.name}: the {phase} bundle must stage codex_stall_guard.sh beside ai_engine.sh"
			)


def test_claude_home_helper_names_the_isolated_session_store(sandbox: dict) -> None:
	result = _bash(sandbox, "ai_engine_claude_home")
	assert result.stdout.strip() == f"{sandbox['runner_temp']}/claude-isolated-home"


def test_write_role_reuses_the_prepared_implement_sandbox(sandbox: dict) -> None:
	# implement prepares one workspace sandbox (dependencies preinstalled);
	# a Claude write role in that job runs in it, as the codex attempts do.
	_accounts(sandbox, A="TOK_OK")
	prepare = subprocess.run(
		["bash", str(REPO_ROOT / "scripts" / "codex_isolated_exec.sh"), "prepare", "--workdir", str(sandbox["work"])],
		capture_output=True, text=True, env=sandbox["env"], timeout=120, check=False,
	)
	assert prepare.returncode == 0, prepare.stderr
	root = prepare.stdout.strip()
	result = _claude_run(sandbox, "IMPLEMENT", CODEX_ISOLATED_ROOT=root, CODEX_ISOLATED_MODE="workspace")
	assert _rc(result) == 0, result.stderr
	run = docker_runs(sandbox["bin"].parent / "fake-docker.jsonl")[-1]
	assert f"coding-workflows.codex-isolated.root={root}" in run["argv"]
	assert Path(root).is_dir(), "the persistent root outlives the attempt"
	# A read profile never reuses it.
	result = _claude_run(sandbox, "SECURITY_AUDIT", CODEX_ISOLATED_ROOT=root, CODEX_ISOLATED_MODE="workspace")
	assert _rc(result) == 0, result.stderr
	run = docker_runs(sandbox["bin"].parent / "fake-docker.jsonl")[-1]
	assert f"coding-workflows.codex-isolated.root={root}" not in run["argv"]


# --- claude_run_selected / ai_engine_stage_support (plan item 3a) -----------------


def _selected(sandbox: dict, claude_rc: int, extra: str = "", stdio: bool = False, **extra_env: str) -> subprocess.CompletedProcess:
	"""claude_run_selected with a fake claude_run that records its environment."""
	out = sandbox["tmp"] / "selected-out.txt"
	record = sandbox["tmp"] / "selected-claude.txt"
	codex_log = sandbox["tmp"] / "selected-codex.txt"
	fake = (
		"claude_run() { "
		f'printf "%s|%s|%s|%s\\n" "$1" "${{AI_ENGINE_READ_ONLY:-}}" "${{SUPPORT_ROOT_DIR:-}}" "$4" >> {shlex.quote(str(record))}; '
		f'printf "claude-out\\n" > "$3"; return {claude_rc}; }}; '
		f'fake_codex() {{ printf "codex %s\\n" "$*" >> {shlex.quote(str(codex_log))}; echo codex-stdout; return 7; }}; '
	)
	flag = "--codex-stdio " if stdio else ""
	script = (
		fake
		+ f"rc=0; claude_run_selected PLAN {shlex.quote(str(sandbox['prompt']))} {shlex.quote(str(out))} {shlex.quote(str(sandbox['work']))} {flag}-- fake_codex a 'b c' || rc=$?; "
		+ 'echo "RC=${rc}"; echo "SELECTED=${AI_ENGINE_LAST_SELECTED:-}"'
		+ extra
	)
	return _bash(sandbox, script, CODEX_HEARTBEAT_ENABLED="0", **extra_env)


def _selected_value(result: subprocess.CompletedProcess) -> str:
	for line in result.stdout.splitlines():
		if line.startswith("SELECTED="):
			return line[len("SELECTED="):]
	raise AssertionError(result.stdout + result.stderr)


def test_selected_codex_runs_the_command_verbatim(sandbox: dict) -> None:
	result = _selected(sandbox, 0, AI_ENGINE_PLAN="codex")
	assert _rc(result) == 7
	assert _selected_value(result) == "codex"
	assert (sandbox["tmp"] / "selected-codex.txt").read_text(encoding="utf-8") == "codex a b c\n"
	assert not (sandbox["tmp"] / "selected-claude.txt").exists()
	assert "AI_ENGINE_SELECTED role=PLAN engine=codex" in result.stderr


def test_selected_codex_stdio_redirects_prompt_and_output(sandbox: dict) -> None:
	result = _selected(sandbox, 0, stdio=True, AI_ENGINE_PLAN="codex")
	assert _rc(result) == 7
	assert (sandbox["tmp"] / "selected-out.txt").read_text(encoding="utf-8") == "codex-stdout\n"


def test_selected_claude_success_skips_codex_and_is_read_only(sandbox: dict) -> None:
	result = _selected(sandbox, 0, AI_ENGINE_PLAN="claude")
	assert _rc(result) == 0
	assert _selected_value(result) == "claude"
	assert not (sandbox["tmp"] / "selected-codex.txt").exists()
	role, read_only, support_root, workdir = (sandbox["tmp"] / "selected-claude.txt").read_text(encoding="utf-8").strip().split("|")
	assert (role, read_only, workdir) == ("PLAN", "true", str(sandbox["work"]))
	# The engine root is the directory ai_engine.sh was sourced from.
	assert Path(support_root) == sandbox["ai_engine"].parent.parent
	assert (sandbox["tmp"] / "selected-out.txt").read_text(encoding="utf-8") == "claude-out\n"


def test_selected_claude_unavailable_runs_codex(sandbox: dict) -> None:
	result = _selected(sandbox, 75, AI_ENGINE_PLAN="claude")
	assert _rc(result) == 7
	assert _selected_value(result) == "claude->codex"
	assert (sandbox["tmp"] / "selected-codex.txt").read_text(encoding="utf-8") == "codex a b c\n"


@pytest.mark.parametrize("claude_rc", [1, 76, 124])
def test_selected_claude_failure_is_returned_without_codex(sandbox: dict, claude_rc: int) -> None:
	result = _selected(sandbox, claude_rc, AI_ENGINE_PLAN="claude")
	assert _rc(result) == claude_rc
	assert not (sandbox["tmp"] / "selected-codex.txt").exists()


@pytest.mark.parametrize(
	"args",
	["PLAN", "PLAN /nonexistent out work -- true", "'bad role' PROMPT OUT WORK -- true", "PLAN PROMPT OUT WORK true"],
)
def test_selected_usage_errors_return_2(sandbox: dict, args: str) -> None:
	args = args.replace("PROMPT", shlex.quote(str(sandbox["prompt"]))).replace("WORK", shlex.quote(str(sandbox["work"])))
	result = _bash(sandbox, f'rc=0; claude_run_selected {args} || rc=$?; echo "RC=${{rc}}"')
	assert _rc(result) == 2
	assert "claude_run_selected: usage" in result.stderr


def _engine_source_tree(root: Path) -> None:
	for rel in (
		"scripts/ai_engine.sh", "scripts/claude_engine.py", "scripts/claude_anthropic_relay.py",
		"scripts/claude_settings.json.tmpl", "scripts/codex_isolated_exec.sh", "scripts/codex_isolated_workspace.py",
		"scripts/clarify_openrouter_broker.py", "scripts/write_codex_config.sh", "scripts/codex_model_catalog.json",
		"scripts/codex_stall_guard.sh", "scripts/codex_heartbeat.sh", ".claude/hooks/gh_api_write_guard.py",
		".github/ai/claude_engine.json", "unattended_system_instructions.md",
	):
		target = root / rel
		target.parent.mkdir(parents=True, exist_ok=True)
		shutil.copyfile(REPO_ROOT / rel, target)


def test_stage_support_copies_the_fixed_list_with_modes(sandbox: dict) -> None:
	source = sandbox["tmp"] / "src"
	_engine_source_tree(source)
	dest = sandbox["tmp"] / "engine-root"
	result = _bash(sandbox, f"ai_engine_stage_support {shlex.quote(str(source))} {shlex.quote(str(dest))}")
	assert result.returncode == 0, result.stderr
	assert stat.S_IMODE((dest / "scripts" / "ai_engine.sh").stat().st_mode) == 0o755
	assert stat.S_IMODE((dest / "scripts" / "claude_engine.py").stat().st_mode) == 0o644
	assert (dest / ".github" / "ai" / "claude_engine.json").is_file()
	assert (dest / ".claude" / "hooks" / "gh_api_write_guard.py").is_file()
	# Optional files may be absent.
	assert not (dest / "scripts" / "dependency_registry_proxy.py").exists()


def test_stage_support_refuses_a_symlink_and_removes_the_partial_root(sandbox: dict) -> None:
	source = sandbox["tmp"] / "src"
	_engine_source_tree(source)
	relay = source / "scripts" / "claude_anthropic_relay.py"
	relay.unlink()
	relay.symlink_to(REPO_ROOT / "scripts" / "claude_anthropic_relay.py")
	dest = sandbox["tmp"] / "engine-root"
	result = _bash(sandbox, f"rc=0; ai_engine_stage_support {shlex.quote(str(source))} {shlex.quote(str(dest))} || rc=$?; echo RC=$rc")
	assert _rc(result) == 1
	assert "reason=symlink file=scripts/claude_anthropic_relay.py" in result.stderr
	assert not dest.exists()


def test_stage_support_refuses_a_missing_file(sandbox: dict) -> None:
	source = sandbox["tmp"] / "src"
	_engine_source_tree(source)
	(source / "scripts" / "codex_heartbeat.sh").unlink()
	dest = sandbox["tmp"] / "engine-root"
	result = _bash(sandbox, f"rc=0; ai_engine_stage_support {shlex.quote(str(source))} {shlex.quote(str(dest))} || rc=$?; echo RC=$rc")
	assert _rc(result) == 1
	assert "reason=missing file=scripts/codex_heartbeat.sh" in result.stderr
	assert not dest.exists()


# --- fallback policy (plan item 3e, D1) ------------------------------------------

CAPACITY_REASONS = ("all_gated", "all_usage_limit")
NON_CAPACITY_REASONS = (
	"host_run_forbidden", "support_missing", "resolve_failed", "instructions_missing", "policy_unavailable",
	"no_credential", "isolation_unavailable", "all_accounts_failed", "image_build_failed", "sandbox_not_prepared",
	"all_accounts_crashed",
)
POLICIES = (None, "capacity", "always", "bogus")


def _records(sandbox: dict) -> list[list[str]]:
	path = sandbox["runner_temp"] / "ai-engine-fallback-records.tsv"
	if not path.exists():
		return []
	return [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines()]


def _policy_env(policy: str | None) -> dict:
	return {} if policy is None else {"AI_ENGINE_FALLBACK_POLICY": policy}


def _expected_exit(reason: str, policy: str | None) -> int:
	return 75 if reason in CAPACITY_REASONS or policy == "always" else 76


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("reason", CAPACITY_REASONS + NON_CAPACITY_REASONS)
def test_fallback_policy_sets_the_exit_code_for_every_reason(sandbox: dict, reason: str, policy: str | None) -> None:
	notes = sandbox["tmp"] / "tg.txt"
	script = (
		f'tg_send_msg() {{ printf "%s|%s\\n" "$1" "$2" >> {shlex.quote(str(notes))}; }}; '
		f'ai_engine_fallback PLAN {reason}; echo "RC=${{AI_ENGINE_FALLBACK_EXIT}}"'
	)
	result = _bash(sandbox, script, **_policy_env(policy))
	expected = _expected_exit(reason, policy)
	assert _rc(result) == expected, result.stderr
	assert f"AI_ENGINE_FALLBACK role=PLAN reason={reason}" in result.stderr
	refused_line = f"::error::AI_ENGINE_FALLBACK_REFUSED role=PLAN reason={reason}"
	assert (refused_line in result.stderr) is (expected == 76)
	effective_policy = "always" if policy == "always" else "capacity"
	klass = "capacity" if reason in CAPACITY_REASONS else "non_capacity"
	action = "codex" if expected == 75 else "refused"
	[record] = _records(sandbox)
	assert record[0] == "v1" and record[1].isdigit()
	assert record[2:] == ["PLAN", reason, klass, action, effective_policy]
	# Only a codex fallback sends ai_engine.sh's Telegram note; a refusal is
	# reported by the job's report step.
	assert notes.exists() is (expected == 75)
	if policy == "bogus":
		assert "unknown AI_ENGINE_FALLBACK_POLICY" in result.stderr


def test_fallback_class_argument_can_only_demote(sandbox: dict) -> None:
	result = _bash(sandbox, 'ai_engine_fallback PLAN no_credential capacity; echo "RC=${AI_ENGINE_FALLBACK_EXIT}"')
	assert _rc(result) == 76
	result = _bash(sandbox, 'ai_engine_fallback PLAN all_gated non_capacity; echo "RC=${AI_ENGINE_FALLBACK_EXIT}"')
	assert _rc(result) == 76
	assert _records(sandbox)[-1][4:6] == ["non_capacity", "refused"]


def test_fallback_records_never_follow_a_symlink(sandbox: dict) -> None:
	target = sandbox["tmp"] / "elsewhere.txt"
	(sandbox["runner_temp"] / "ai-engine-fallback-records.tsv").symlink_to(target)
	result = _bash(sandbox, 'ai_engine_fallback PLAN no_credential; echo "RC=${AI_ENGINE_FALLBACK_EXIT}"')
	assert _rc(result) == 76
	assert not target.exists()


@pytest.mark.parametrize("policy", POLICIES)
def test_claude_run_no_credential_policy(sandbox: dict, policy: str | None) -> None:
	result = _claude_run(sandbox, **_policy_env(policy))
	assert _rc(result) == _expected_exit("no_credential", policy), result.stderr
	assert "AI_ENGINE_FALLBACK role=PLAN reason=no_credential" in result.stderr
	assert _calls(sandbox) == []


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("source", ["env", "file"])
def test_claude_run_all_gated_pool_is_capacity(sandbox: dict, policy: str | None, source: str) -> None:
	extra = _policy_env(policy)
	if source == "env":
		extra["CLAUDE_POOL_REASON"] = "all_gated"
	else:
		(sandbox["runner_temp"] / "claude-pool-reason").write_text("all_gated\n", encoding="utf-8")
	result = _claude_run(sandbox, **extra)
	assert _rc(result) == 75, result.stderr
	assert "AI_ENGINE_FALLBACK role=PLAN reason=all_gated" in result.stderr
	assert "AI_ENGINE_FALLBACK_REFUSED" not in result.stderr


def test_claude_run_stale_or_symlinked_pool_reason_is_not_capacity(sandbox: dict) -> None:
	reason_file = sandbox["runner_temp"] / "claude-pool-reason"
	reason_file.write_text("selected\n", encoding="utf-8")
	assert _rc(_claude_run(sandbox)) == 76
	reason_file.unlink()
	gated = sandbox["tmp"] / "gated.txt"
	gated.write_text("all_gated\n", encoding="utf-8")
	reason_file.symlink_to(gated)
	result = _claude_run(sandbox)
	assert _rc(result) == 76
	assert "reason=no_credential" in result.stderr


@pytest.mark.parametrize("policy", POLICIES)
def test_claude_run_every_account_at_usage_limit_is_capacity(sandbox: dict, policy: str | None) -> None:
	_accounts(sandbox, A="TOK_LIMIT_a", B="TOK_LIMIT_b")
	result = _claude_run(sandbox, **_policy_env(policy))
	assert _rc(result) == 75, result.stderr
	assert "AI_ENGINE_FALLBACK role=PLAN reason=all_usage_limit" in result.stderr
	assert "AI_ENGINE_FALLBACK_REFUSED" not in result.stderr


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("tokens", [{"A": "TOK_LIMIT", "B": "TOK_AUTH"}, {"A": "TOK_AUTH"}, {"A": "TOK_RELAY"}])
def test_claude_run_mixed_account_failures_are_not_capacity(sandbox: dict, policy: str | None, tokens: dict) -> None:
	_accounts(sandbox, **tokens)
	if "A" in tokens and tokens["A"] == "TOK_RELAY":
		(sandbox["pool"] / "tokens" / "A").chmod(0o644)  # The relay refuses it (exit 73).
	result = _claude_run(sandbox, **_policy_env(policy))
	assert _rc(result) == _expected_exit("all_accounts_failed", policy), result.stderr
	assert "AI_ENGINE_FALLBACK role=PLAN reason=all_accounts_failed" in result.stderr


@pytest.mark.parametrize("policy", POLICIES)
def test_claude_run_isolation_unavailable_policy(sandbox: dict, policy: str | None) -> None:
	_accounts(sandbox, A="TOK_OK")
	install_fake_docker(sandbox["bin"], sandbox["bin"].parent / "fake-docker.jsonl", {"FAKE_DOCKER_BUILD_FAIL": "1", "FAKE_CLAUDE_LOG": sandbox["env"]["FAKE_CLAUDE_LOG"]})
	result = _claude_run(sandbox, **_policy_env(policy))
	assert _rc(result) == _expected_exit("isolation_unavailable", policy), result.stderr
	assert "AI_ENGINE_FALLBACK role=PLAN reason=isolation_unavailable" in result.stderr


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("role", ["REVIEW_EDITOR", "RB_JUDGE"])
def test_claude_run_host_run_forbidden_policy(sandbox: dict, policy: str | None, role: str) -> None:
	_accounts(sandbox, A="TOK_OK")
	result = _claude_run(sandbox, role, **_policy_env(policy))
	assert _rc(result) == _expected_exit("host_run_forbidden", policy), result.stderr
	assert _calls(sandbox) == []


@pytest.mark.parametrize("policy", POLICIES)
def test_claude_run_support_missing_policy(sandbox: dict, policy: str | None) -> None:
	_accounts(sandbox, A="TOK_OK")
	(sandbox["ai_engine"].parent / "codex_isolated_exec.sh").unlink()
	result = _claude_run(sandbox, "IMPLEMENT", **_policy_env(policy))
	assert _rc(result) == _expected_exit("support_missing", policy), result.stderr


def test_selected_refused_fallback_never_runs_codex(sandbox: dict) -> None:
	# claude_run_selected runs codex only for 75; a refused fallback (76) is
	# returned as is (plan item 3e, D1).
	result = _selected(sandbox, 76, AI_ENGINE_PLAN="claude")
	assert _rc(result) == 76
	assert _selected_value(result) == "claude"
	assert not (sandbox["tmp"] / "selected-codex.txt").exists()


@pytest.mark.parametrize("path", ["scripts/clarify_isolated_run.sh", "scripts/review_untrusted_sandbox.sh"])
def test_sandbox_claude_branches_exit_with_the_policy_code(path: str) -> None:
	text = (REPO_ROOT / path).read_text(encoding="utf-8")
	assert not re.search(r"ai_engine_fallback [^;\n]*; exit 75", text)
	assert not re.search(r"ai_engine_fallback [^\n]*\n\s*exit 75\b", text)
	assert 'exit "${AI_ENGINE_FALLBACK_EXIT}"' in text
	assert "ai_engine_no_account_reason" in text
	assert "all_usage_limit" in text
	assert "::error::AI_ENGINE_FALLBACK_REFUSED role=" in text


@pytest.mark.parametrize("path,prefix", [("scripts/clarify_isolated_run.sh", "clarify"), ("scripts/review_untrusted_sandbox.sh", "review")])
def test_sandbox_claude_branches_follow_the_web_search_switch(path: str, prefix: str) -> None:
	# Every Claude launch path honours claude_engine.json `web_search` the way
	# claude_run does: the tool, the read-profile allow rule and the relay
	# flag move together, and the container keeps --network none.
	text = (REPO_ROOT / path).read_text(encoding="utf-8")
	assert f'{prefix}_web_search="$(_ai_engine_py config --key web_search 2>/dev/null || echo false)"' in text
	assert "+=(--web-search)" in text
	assert f"{prefix}_relay_args+=(--allow-web-search)" in text
	assert f'${{{prefix}_relay_args[@]+"${{{prefix}_relay_args[@]}}"}} &' in text
	assert ",WebSearch" in text
	assert "--network none" in text
	# The flag only ever reaches the host broker, never the container.
	assert all(f"{prefix}_relay_args+=" in line for line in text.splitlines() if "--allow-web-search" in line)


def test_pool_token_step_writes_the_reason_file() -> None:
	text = (REPO_ROOT / "scripts" / "claude_pool_token.sh").read_text(encoding="utf-8")
	assert 'CLAUDE_POOL_REASON_FILE:-${RUNNER_TEMP:-/tmp}/claude-pool-reason' in text


def test_poller_maps_a_refused_sandbox_fallback_to_the_isolation_deferral() -> None:
	text = (REPO_ROOT / "scripts" / "orchestrate_poll_process.sh").read_text(encoding="utf-8")
	start = text.index("_poller_rb_judge_sandbox_attempt()")
	body = text[start:text.index("\n}\n", start)]
	assert '[ "${judge_rc}" -ne 76 ] || rb_engine_refused=true' in body
	assert "rb_transfer_rejected=true" in body
	assert "printf '%s\\n' engine_fallback_refused > \"${judge_reason_file}\"" in body


REPORT_WORKFLOWS = (
	"clarify.yml", "plan.yml", "orchestrate.yml", "orchestrate_clarify_respond.yml",
	"orchestrate_poll.yml", "security-audit.yml", "validate.yml",
)


@pytest.mark.parametrize("name", REPORT_WORKFLOWS)
def test_phase_workflows_report_refused_fallbacks_from_trusted_support(name: str) -> None:
	text = (REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
	assert "AI_ENGINE_FALLBACK_POLICY: ${{ vars.AI_ENGINE_FALLBACK_POLICY || 'capacity' }}" in text
	start = text.index("      - name: Report refused AI engine fallbacks\n")
	step = text[start:]
	# The step always runs after a failure; a workflow may add a gate for
	# the case where no engine ran at all (the respond workflow's decision).
	assert re.search(r"^        if: always\(\)( && .*)?\n", step[:200], re.MULTILINE), step[:200]
	assert "continue-on-error: true" in step[:300]
	assert '/scripts/ai_engine_fallback_report.sh"' in step
	assert '[ ! -L "${fallback_report}" ]' in step
	# Never the PR / caller checkout's own scripts/ copy.
	assert 'bash scripts/ai_engine_fallback_report.sh' not in step


@pytest.mark.parametrize("name", ["implement.yml", "scripts/review_autofix_step_claude_capacity_wait.sh"])
def test_implement_and_review_report_only_capacity_waits(name: str) -> None:
	# Implement and review report refusals through their own heal reporters;
	# their report runs (issue #7370) only record capacity waits: no heal
	# dispatch and no refusal Telegram note.
	path = REPO_ROOT / name if name.startswith("scripts/") else REPO_ROOT / ".github" / "workflows" / name
	text = path.read_text(encoding="utf-8")
	runs = [line for line in text.splitlines() if re.search(r'bash "\$\{(?:fallback_report|_cw_report)\}"', line)]
	assert runs, name
	assert all("WORKFLOW_HEAL_ENABLED=false AI_ENGINE_FALLBACK_REPORT_WAITS_ONLY=true bash " in line for line in runs), name


def _fake_gh(bin_dir: Path, log: Path, fail: bool = False) -> None:
	gh = bin_dir / "gh"
	gh.write_text(
		"#!/usr/bin/env bash\n"
		f'printf "%s\\n" "$*" >> {shlex.quote(str(log))}\n'
		'for ((i=1;i<=$#;i++)); do if [ "${!i}" = "--input" ]; then j=$((i+1)); cat "${!j}" >> '
		f'{shlex.quote(str(log))}.bodies; echo >> {shlex.quote(str(log))}.bodies; fi; done\n'
		+ ("exit 1\n" if fail else "exit 0\n"),
		encoding="utf-8",
	)
	gh.chmod(0o755)


def _run_report(tmp_path: Path, records: str, **extra: str) -> tuple[subprocess.CompletedProcess, Path]:
	bin_dir = tmp_path / "rbin"
	bin_dir.mkdir(exist_ok=True)
	log = tmp_path / "gh.log"
	_fake_gh(bin_dir, log, fail=extra.pop("FAKE_GH_FAIL", "") == "1")
	runner_temp = tmp_path / "rt-report"
	runner_temp.mkdir(exist_ok=True)
	(runner_temp / "ai-engine-fallback-records.tsv").write_text(records, encoding="utf-8")
	env = {
		"PATH": f"{bin_dir}:{os.environ['PATH']}",
		"HOME": str(tmp_path),
		"RUNNER_TEMP": str(runner_temp),
		"GITHUB_REPOSITORY": "owner/consumer",
		"GITHUB_RUN_ID": "42",
		"REPORT_WORKFLOW_NAME": "Plan",
		"PYTHONDONTWRITEBYTECODE": "1",
		"GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
		**extra,
	}
	result = subprocess.run(
		["bash", str(REPO_ROOT / "scripts" / "ai_engine_fallback_report.sh")],
		capture_output=True, text=True, env=env, cwd=tmp_path, timeout=120, check=False,
	)
	return result, log


def _record(role: str, reason: str, klass: str, action: str, policy: str = "capacity") -> str:
	return "\t".join(["v1", "1700000000", role, reason, klass, action, policy]) + "\n"


def test_report_dispatches_once_per_refused_role_and_reason(tmp_path: Path) -> None:
	records = (
		_record("PLAN", "no_credential", "non_capacity", "refused")
		+ _record("PLAN", "no_credential", "non_capacity", "refused")
		+ _record("CLARIFY", "isolation_unavailable", "non_capacity", "refused")
		+ _record("PLAN", "all_gated", "capacity", "codex")
		+ "v1\tbad\tPLAN\tno_credential\tnon_capacity\trefused\tcapacity\n"
		+ "v1\t1700000000\tplan\tx\tnon_capacity\trefused\tcapacity\n"
		+ "garbage line\n"
	)
	result, log = _run_report(tmp_path, records)
	assert result.returncode == 0, result.stderr
	calls = log.read_text(encoding="utf-8").splitlines()
	assert len(calls) == 2
	assert all("repos/shubhodeep1/coding-workflows/dispatches" in call for call in calls)
	bodies = [json.loads(line) for line in Path(f"{log}.bodies").read_text(encoding="utf-8").splitlines() if line.strip()]
	reports = [body["client_payload"]["report"] for body in bodies]
	assert {(r["engine_role"], r["engine_reason"]) for r in reports} == {("PLAN", "no_credential"), ("CLARIFY", "isolation_unavailable")}
	assert all(body["event_type"] == "workflow-failure-heal" for body in bodies)
	assert all(r["source_kind"] == "engine_fallback" and r["run_refs"] == [] for r in reports)
	assert "AI_ENGINE_FALLBACK_REPORT outcome=reported pairs=2 dispatched=2" in result.stdout
	assert "PLAN" in (tmp_path / "summary.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
	("records", "extra", "expected"),
	[
		(_record("PLAN", "all_gated", "capacity", "codex"), {}, "outcome=none"),
		("", {}, "outcome=none"),
		(_record("PLAN", "no_credential", "non_capacity", "refused"), {"WORKFLOW_HEAL_ENABLED": "false"}, "skip_dispatch reason=disabled"),
		(_record("PLAN", "no_credential", "non_capacity", "refused"), {"FAKE_GH_FAIL": "1"}, "skip_dispatch reason=dispatch_denied"),
	],
)
def test_report_skips_and_never_fails(tmp_path: Path, records: str, extra: dict, expected: str) -> None:
	result, log = _run_report(tmp_path, records, **extra)
	assert result.returncode == 0, result.stderr
	assert expected in result.stdout
	if expected == "outcome=none" or "disabled" in expected:
		assert not log.exists()


def test_report_refuses_symlinked_or_missing_records(tmp_path: Path) -> None:
	_run_report(tmp_path, "")
	records = tmp_path / "rt-report" / "ai-engine-fallback-records.tsv"
	records.unlink()
	env = {"PATH": os.environ["PATH"], "RUNNER_TEMP": str(tmp_path / "rt-report"), "PYTHONDONTWRITEBYTECODE": "1"}
	missing = subprocess.run(["bash", str(REPO_ROOT / "scripts" / "ai_engine_fallback_report.sh")], capture_output=True, text=True, env=env, check=False)
	assert missing.returncode == 0 and "skip reason=no_records" in missing.stdout
	target = tmp_path / "target.tsv"
	target.write_text(_record("PLAN", "no_credential", "non_capacity", "refused"), encoding="utf-8")
	records.symlink_to(target)
	linked = subprocess.run(["bash", str(REPO_ROOT / "scripts" / "ai_engine_fallback_report.sh")], capture_output=True, text=True, env=env, check=False)
	assert linked.returncode == 0 and "skip reason=records_symlink" in linked.stdout


# --- Report identity (issue #10476) ----------------------------------------------

# A well-formed (unsigned) token: the reporter only forwards it; the intake's
# verification is covered in tests/test_workflow_failure_heal.py.
FAKE_REPORT_IDENTITY = "eyJhbGciOiJSUzI1NiJ9.eyJydW5faWQiOiI0MiJ9.c2lnbmF0dXJl"


def _oidc_stub_server(seen: list[str]):
	import http.server
	import threading

	class _Handler(http.server.BaseHTTPRequestHandler):
		def do_GET(self) -> None:  # noqa: N802
			seen.append(self.path)
			body = json.dumps({"value": FAKE_REPORT_IDENTITY}).encode()
			self.send_response(200)
			self.send_header("Content-Type", "application/json")
			self.send_header("Content-Length", str(len(body)))
			self.end_headers()
			self.wfile.write(body)

		def log_message(self, *args) -> None:  # noqa: D401 - silence the stub
			return

	server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
	threading.Thread(target=server.serve_forever, daemon=True).start()
	return server


def _report_bodies(log: Path) -> list[dict]:
	return [json.loads(line) for line in Path(f"{log}.bodies").read_text(encoding="utf-8").splitlines() if line.strip()]


def test_report_attaches_report_identity_when_oidc_available(tmp_path: Path) -> None:
	records = _record("PLAN", "no_credential", "non_capacity", "refused") + _record("CLARIFY", "isolation_unavailable", "non_capacity", "refused")
	seen: list[str] = []
	server = _oidc_stub_server(seen)
	try:
		result, log = _run_report(
			tmp_path, records,
			ACTIONS_ID_TOKEN_REQUEST_URL=f"http://127.0.0.1:{server.server_address[1]}/token?api-version=2.0",
			ACTIONS_ID_TOKEN_REQUEST_TOKEN="request-bearer",
		)
	finally:
		server.shutdown()
		server.server_close()
	assert result.returncode == 0, result.stderr
	bodies = _report_bodies(log)
	assert len(bodies) == 2
	# One token per run, attached to every pair's envelope.
	assert all(body["client_payload"]["report_identity"] == FAKE_REPORT_IDENTITY for body in bodies)
	assert all(body["client_payload"]["report"]["reporter_run_url"] == "https://github.com/owner/consumer/actions/runs/42" for body in bodies)
	assert len(seen) == 1 and "audience=coding-workflows-heal-report" in seen[0]
	identity_lines = [line for line in result.stdout.splitlines() if "identity=" in line]
	assert identity_lines == ["AI_ENGINE_FALLBACK_REPORT identity=attached run=42"]
	assert FAKE_REPORT_IDENTITY not in result.stdout + result.stderr
	assert "AI_ENGINE_FALLBACK_REPORT outcome=reported pairs=2 dispatched=2" in result.stdout
	# The token file is removed with the scratch dir.
	assert not list((tmp_path / "rt-report").glob("ai-engine-fallback-report-*"))


def test_report_without_oidc_sends_without_identity(tmp_path: Path) -> None:
	result, log = _run_report(tmp_path, _record("PLAN", "no_credential", "non_capacity", "refused"))
	assert result.returncode == 0, result.stderr
	bodies = _report_bodies(log)
	assert len(bodies) == 1 and "report_identity" not in bodies[0]["client_payload"]
	assert "AI_ENGINE_FALLBACK_REPORT identity=absent reason=oidc_unavailable run=42" in result.stdout
	assert "dispatched=1" in result.stdout


@pytest.mark.parametrize("extra", [{"WORKFLOW_HEAL_ENABLED": "false"}, {"AI_ENGINE_FALLBACK_REPORT_WAITS_ONLY": "true"}])
def test_report_requests_no_identity_off_the_dispatch_path(tmp_path: Path, extra: dict) -> None:
	seen: list[str] = []
	server = _oidc_stub_server(seen)
	try:
		result, _log = _run_report(
			tmp_path, _record("PLAN", "no_credential", "non_capacity", "refused"),
			ACTIONS_ID_TOKEN_REQUEST_URL=f"http://127.0.0.1:{server.server_address[1]}/token",
			ACTIONS_ID_TOKEN_REQUEST_TOKEN="request-bearer",
			**extra,
		)
	finally:
		server.shutdown()
		server.server_close()
	assert result.returncode == 0, result.stderr
	assert "identity=" not in result.stdout
	assert seen == []


def _workflow_job_blocks(text: str) -> dict[str, str]:
	jobs_at = text.index("\njobs:\n")
	blocks: dict[str, str] = {}
	current = ""
	for line in text[jobs_at + len("\njobs:\n"):].splitlines():
		match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
		if match:
			current = match.group(1)
			blocks[current] = ""
		elif re.match(r"^\S", line):
			break
		elif current:
			blocks[current] += line + "\n"
	return blocks


ENGINE_FALLBACK_CALLERS = {
	"clarify.yml": ("workflow-templates/ai-clarify.yml", ".github/workflows/internal-clarify.yml"),
	"plan.yml": ("workflow-templates/ai-plan.yml", ".github/workflows/internal-plan.yml"),
	"implement.yml": ("workflow-templates/ai-implement.yml", ".github/workflows/internal-implement.yml"),
	"orchestrate.yml": ("workflow-templates/ai-orchestrate.yml", ".github/workflows/internal-orchestrate.yml"),
	"orchestrate_clarify_respond.yml": ("workflow-templates/ai-orchestrate-clarify-respond.yml", ".github/workflows/internal-orchestrate-clarify-respond.yml"),
	"orchestrate_poll.yml": ("workflow-templates/ai-orchestrate-poll.yml", ".github/workflows/internal-orchestrate-poll.yml"),
	"security-audit.yml": ("workflow-templates/ai-security-audit.yml",),
	"validate.yml": ("workflow-templates/ai-validate.yml", ".github/workflows/internal-validate.yml"),
}


@pytest.mark.parametrize("name", sorted(ENGINE_FALLBACK_CALLERS))
def test_engine_fallback_report_jobs_can_mint_a_report_identity(name: str) -> None:
	# Issue #10476 (plan D2): the job running "Report refused AI engine
	# fallbacks" either declares no permissions (it inherits the caller's
	# grant) or grants id-token: write itself; every caller grants it.
	text = (REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
	jobs = {job: body for job, body in _workflow_job_blocks(text).items() if "- name: Report refused AI engine fallbacks\n" in body}
	assert len(jobs) == 1, (name, sorted(jobs))
	body = next(iter(jobs.values()))
	if re.search(r"^    permissions:", body, re.MULTILINE):
		assert re.search(r"^      id-token: write\b", body, re.MULTILINE), name
	top_level = text[: text.index("\njobs:\n")]
	if re.search(r"^permissions:", top_level, re.MULTILINE):
		assert re.search(r"^  id-token: write\b", top_level, re.MULTILINE), name
	for caller in ENGINE_FALLBACK_CALLERS[name]:
		caller_text = (REPO_ROOT / caller).read_text(encoding="utf-8")
		assert f"/.github/workflows/{name}@" in caller_text, caller
		caller_top = caller_text[: caller_text.index("\njobs:\n")]
		assert re.search(r"^  id-token: write\b", caller_top, re.MULTILINE), caller
	# The intake binds this workflow's engine_fallback tokens.
	sys.path.insert(0, str(REPO_ROOT / "scripts"))
	try:
		import workflow_failure_heal as heal_module
	finally:
		sys.path.pop(0)
	assert name in heal_module.REPORT_IDENTITY_WORKFLOW_BY_KIND["engine_fallback"]


# --- Claude pool step reason in the heal payload (issue #8406) -------------------

POOL_LINE_PREFIX = "Claude pool step reason: "


def _report_pool_lines(log: Path) -> list[list[str]]:
	bodies = [json.loads(line) for line in Path(f"{log}.bodies").read_text(encoding="utf-8").splitlines() if line.strip()]
	return [
		[line for line in body["client_payload"]["report"]["failure_evidence"].split("\n") if line.startswith(POOL_LINE_PREFIX)]
		for body in bodies
	]


REFUSED_RECORD = _record("PLAN", "no_credential", "non_capacity", "refused")


def test_report_passes_the_pool_reason_file(tmp_path: Path) -> None:
	(tmp_path / "rt-report").mkdir()
	(tmp_path / "rt-report" / "claude-pool-reason").write_text("pool_dir_invalid\n", encoding="utf-8")
	result, log = _run_report(tmp_path, REFUSED_RECORD)
	assert result.returncode == 0, result.stderr
	assert _report_pool_lines(log) == [["Claude pool step reason: pool_dir_invalid"]]
	assert "pool_reason_source=file" in result.stdout
	# The #8392 log suffix also names the file's token on no_credential lines.
	assert _dispatched_line(result.stdout, "PLAN").endswith(" pool_reason=pool_dir_invalid")


def test_report_pool_reason_env_overrides_the_file(tmp_path: Path) -> None:
	(tmp_path / "rt-report").mkdir()
	(tmp_path / "rt-report" / "claude-pool-reason").write_text("from_file\n", encoding="utf-8")
	result, log = _run_report(tmp_path, REFUSED_RECORD, CLAUDE_POOL_REASON="from_env")
	assert result.returncode == 0, result.stderr
	assert _report_pool_lines(log) == [["Claude pool step reason: from_env"]]
	assert "pool_reason_source=env" in result.stdout
	# The #8392 suffix and summary name the same token as the payload.
	assert _dispatched_line(result.stdout, "PLAN").endswith(" pool_reason_source=env pool_reason=from_env")
	assert "(pool_reason `from_env`)" in (tmp_path / "summary.md").read_text(encoding="utf-8")


def test_report_pool_reason_suffix_uses_the_env_without_a_file(tmp_path: Path) -> None:
	result, log = _run_report(tmp_path, REFUSED_RECORD, CLAUDE_POOL_REASON="from_env")
	assert result.returncode == 0, result.stderr
	assert _report_pool_lines(log) == [["Claude pool step reason: from_env"]]
	assert _dispatched_line(result.stdout, "PLAN").endswith(" pool_reason_source=env pool_reason=from_env")


def test_report_invalid_pool_reason_becomes_unavailable(tmp_path: Path) -> None:
	result, log = _run_report(tmp_path, REFUSED_RECORD, CLAUDE_POOL_REASON="Not Valid @x")
	assert result.returncode == 0, result.stderr
	assert _report_pool_lines(log) == [["Claude pool step reason: unavailable"]]
	assert "Not Valid" not in result.stdout


def test_report_pool_reason_starting_with_a_dash_is_unavailable(tmp_path: Path) -> None:
	result, log = _run_report(tmp_path, REFUSED_RECORD, CLAUDE_POOL_REASON="-x")
	assert result.returncode == 0, result.stderr
	assert "payload_build_failed" not in result.stdout
	assert _report_pool_lines(log) == [["Claude pool step reason: unavailable"]]


@pytest.mark.parametrize("variant", ["missing", "symlink"])
def test_report_without_a_pool_reason_source_omits_the_line(tmp_path: Path, variant: str) -> None:
	if variant == "symlink":
		(tmp_path / "rt-report").mkdir()
		target = tmp_path / "secret.txt"
		target.write_text("selected\n", encoding="utf-8")
		(tmp_path / "rt-report" / "claude-pool-reason").symlink_to(target)
	result, log = _run_report(tmp_path, REFUSED_RECORD)
	assert result.returncode == 0, result.stderr
	assert _report_pool_lines(log) == [[]]
	assert "pool_reason_source=none" in result.stdout


def test_report_pool_reason_file_override_path(tmp_path: Path) -> None:
	reason_file = tmp_path / "custom-reason"
	reason_file.write_text("  selected \n", encoding="utf-8")
	result, log = _run_report(tmp_path, REFUSED_RECORD, CLAUDE_POOL_REASON_FILE=str(reason_file))
	assert result.returncode == 0, result.stderr
	assert _report_pool_lines(log) == [["Claude pool step reason: selected"]]


def test_report_passes_the_pool_reason_argument_array() -> None:
	text = (REPO_ROOT / "scripts" / "ai_engine_fallback_report.sh").read_text(encoding="utf-8")
	build = text[text.index("build-engine-fallback-payload --repo"):text.index("wrap-dispatch --payload-json")]
	assert '${report_pool_reason_args[@]+"${report_pool_reason_args[@]}"}' in build
	assert 'CLAUDE_POOL_REASON_FILE:-${RUNNER_TEMP:-/tmp}/claude-pool-reason' in text
	assert "ai_engine_no_account_reason" not in text.split("report_pool_reason_token=", 1)[1].split("dispatched=0", 1)[0]
# --- pool reason on no_credential refusals (issue #8392) -----------------------


def _tg_stub(tmp_path: Path) -> tuple[Path, Path]:
	tg_log = tmp_path / "tg.log"
	stub = tmp_path / "tg_stub.sh"
	stub.write_text(f"tg_send_msg() {{ printf '%s\\n' \"$1\" >> {shlex.quote(str(tg_log))}; }}\n", encoding="utf-8")
	return stub, tg_log


def _write_pool_reason(tmp_path: Path, content: str | None, symlink: bool = False) -> None:
	runner_temp = tmp_path / "rt-report"
	runner_temp.mkdir(parents=True, exist_ok=True)
	path = runner_temp / "claude-pool-reason"
	if content is None:
		return
	if symlink:
		target = tmp_path / "pool-reason-target.txt"
		target.write_text(content, encoding="utf-8")
		path.symlink_to(target)
	else:
		path.write_text(content, encoding="utf-8")


def _dispatched_line(stdout: str, role: str) -> str:
	lines = [line for line in stdout.splitlines() if line.startswith(f"AI_ENGINE_FALLBACK_REPORT dispatched role={role} ")]
	assert len(lines) == 1, stdout
	return lines[0]


def _dispatch_bodies(log: Path) -> list[dict]:
	bodies = [json.loads(line) for line in Path(f"{log}.bodies").read_text(encoding="utf-8").splitlines() if line.strip()]
	for body in bodies:
		body["client_payload"]["report"].pop("reported_at", None)
	return bodies


NO_CREDENTIAL_RECORDS = _record("CLARIFY", "no_credential", "non_capacity", "refused") * 3


@pytest.mark.parametrize("token", ["crashed", "cli_missing", "broker_refused_workflow_sha_unverifiable"])
def test_report_names_the_pool_reason_for_no_credential(tmp_path: Path, token: str) -> None:
	with_file = tmp_path / "with"
	with_file.mkdir()
	_write_pool_reason(with_file, f"{token}\n")
	stub, tg_log = _tg_stub(with_file)
	result, log = _run_report(with_file, NO_CREDENTIAL_RECORDS, BASH_ENV=str(stub))
	assert result.returncode == 0, result.stderr
	line = _dispatched_line(result.stdout, "CLARIFY")
	assert "fallback_reason=no_credential" in line
	assert line.endswith(f" pool_reason={token}")
	assert f"pool_reason={token}" in tg_log.read_text(encoding="utf-8")
	assert f"(pool_reason `{token}`)" in (with_file / "summary.md").read_text(encoding="utf-8")

	# Since #8406 the reason file adds one evidence line to the heal payload;
	# apart from that line the payload is unchanged.
	without_file = tmp_path / "without"
	without_file.mkdir()
	plain, plain_log = _run_report(without_file, NO_CREDENTIAL_RECORDS)
	assert plain.returncode == 0, plain.stderr
	assert _report_pool_lines(log) == [[f"{POOL_LINE_PREFIX}{token}"]]
	assert _report_pool_lines(plain_log) == [[]]
	with_bodies = _dispatch_bodies(log)
	for body in with_bodies:
		evidence = body["client_payload"]["report"]["failure_evidence"].split("\n")
		body["client_payload"]["report"]["failure_evidence"] = "\n".join(
			part for part in evidence if not part.startswith(POOL_LINE_PREFIX)
		)
	assert with_bodies == _dispatch_bodies(plain_log)
	report = with_bodies[0]["client_payload"]["report"]
	assert report["engine_reason"] == "no_credential"
	assert token not in json.dumps(report)


@pytest.mark.parametrize(("content", "symlink"), [
	(None, False),
	("crashed\n", True),
	("a" * 61, False),
	("b" * 100, False),
	("Bad Reason!", False),
	("CRASHED", False),
	("", False),
])
def test_report_pool_reason_unavailable_when_unreadable(tmp_path: Path, content: str | None, symlink: bool) -> None:
	_write_pool_reason(tmp_path, content, symlink=symlink)
	result, log = _run_report(tmp_path, NO_CREDENTIAL_RECORDS)
	assert result.returncode == 0, result.stderr
	assert _dispatched_line(result.stdout, "CLARIFY").endswith(" pool_reason=unavailable")
	assert len(log.read_text(encoding="utf-8").splitlines()) == 1
	assert "outcome=reported pairs=1 dispatched=1" in result.stdout


def test_report_pool_reason_only_labels_no_credential(tmp_path: Path) -> None:
	records = _record("CLARIFY", "isolation_unavailable", "non_capacity", "refused") + _record("PLAN", "no_credential", "non_capacity", "refused")
	_write_pool_reason(tmp_path, "crashed\n")
	result, _ = _run_report(tmp_path, records)
	assert result.returncode == 0, result.stderr
	assert "pool_reason=" not in _dispatched_line(result.stdout, "CLARIFY")
	assert _dispatched_line(result.stdout, "PLAN").endswith(" pool_reason=crashed")
	summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
	assert "- `CLARIFY`: `isolation_unavailable`\n" in summary
	assert "- `PLAN`: `no_credential` (pool_reason `crashed`)" in summary

	disabled = tmp_path / "disabled"
	disabled.mkdir()
	_write_pool_reason(disabled, "crashed\n")
	result, log = _run_report(disabled, records, WORKFLOW_HEAL_ENABLED="false")
	assert result.returncode == 0, result.stderr
	assert "skip_dispatch reason=disabled role=PLAN fallback_reason=no_credential pool_reason=crashed" in result.stdout
	assert "skip_dispatch reason=disabled role=CLARIFY fallback_reason=isolation_unavailable\n" in result.stdout + "\n"
	assert not log.exists()


def test_report_pool_reason_keeps_detail_last_on_a_denied_dispatch(tmp_path: Path) -> None:
	_write_pool_reason(tmp_path, "auth_failed\n")
	result, _ = _run_report(tmp_path, NO_CREDENTIAL_RECORDS, FAKE_GH_FAIL="1")
	assert result.returncode == 0, result.stderr
	line = next(line for line in result.stdout.splitlines() if "skip_dispatch reason=dispatch_denied" in line)
	assert " pool_reason=auth_failed detail=" in line


@pytest.mark.parametrize(("token", "expected"), [
	("crashed", "no_credential"),
	("cli_missing", "no_credential"),
	("broker_refused_workflow_sha_unverifiable", "no_credential"),
	("all_gated", "all_gated"),
])
def test_no_account_reason_output_is_unchanged_by_the_pool_reason(sandbox: dict, token: str, expected: str) -> None:
	(sandbox["runner_temp"] / "claude-pool-reason").write_text(f"{token}\n", encoding="utf-8")
	result = _bash(sandbox, "ai_engine_no_account_reason")
	assert result.returncode == 0, result.stderr
	assert result.stdout == f"{expected}\n"


# --- Claude capacity wait (issue #7251, capacity-wait Phase 1) -----------------


@pytest.mark.parametrize("reason", CAPACITY_REASONS)
@pytest.mark.parametrize("value", ["true", "TRUE", "True"])
def test_capacity_wait_turns_a_capacity_fallback_into_exit_80(sandbox: dict, reason: str, value: str) -> None:
	notes = sandbox["tmp"] / "tg.txt"
	script = (
		f'tg_send_msg() {{ printf "%s|%s\\n" "$1" "$2" >> {shlex.quote(str(notes))}; }}; '
		f'ai_engine_fallback PLAN {reason}; echo "RC=${{AI_ENGINE_FALLBACK_EXIT}}"'
	)
	result = _bash(sandbox, script, CLAUDE_POOL_CAPACITY_WAIT_ENABLED=value)
	assert _rc(result) == 80, result.stderr
	assert f"AI_ENGINE_CAPACITY_WAIT role=PLAN reason={reason}" in result.stderr
	assert "AI_ENGINE_FALLBACK_REFUSED" not in result.stderr
	[record] = _records(sandbox)
	assert record[2:] == ["PLAN", reason, "capacity", "wait", "capacity"]
	# No codex runs, so no codex-fallback note and no note marker.
	assert not notes.exists()
	assert not (sandbox["runner_temp"] / "ai-engine-fallback-notified").exists()


@pytest.mark.parametrize("reason", CAPACITY_REASONS)
@pytest.mark.parametrize("value", ["false", "FALSE", "yes", "1"])
def test_capacity_wait_off_keeps_the_codex_fallback(sandbox: dict, reason: str, value: str) -> None:
	extra = {"CLAUDE_POOL_CAPACITY_WAIT_ENABLED": value}
	result = _bash(sandbox, f'tg_send_msg() {{ :; }}; ai_engine_fallback PLAN {reason}; echo "RC=${{AI_ENGINE_FALLBACK_EXIT}}"', **extra)
	assert _rc(result) == 75, result.stderr
	assert "AI_ENGINE_CAPACITY_WAIT" not in result.stderr
	assert _records(sandbox)[-1][5] == "codex"
	invalid = value not in ("false", "FALSE")
	assert ("invalid CLAUDE_POOL_CAPACITY_WAIT_ENABLED; capacity wait off." in result.stderr) is invalid


@pytest.mark.parametrize("reason", CAPACITY_REASONS)
@pytest.mark.parametrize("value", [None, ""])
def test_capacity_wait_is_on_by_default(sandbox: dict, reason: str, value: str | None) -> None:
	# Issue #7370 (Phase 4): unset or empty turns a capacity fallback into a wait.
	env = dict(sandbox["env"])
	if value is None:
		env.pop("CLAUDE_POOL_CAPACITY_WAIT_ENABLED", None)
	else:
		env["CLAUDE_POOL_CAPACITY_WAIT_ENABLED"] = value
	result = _bash(dict(sandbox, env=env), f'tg_send_msg() {{ :; }}; ai_engine_fallback PLAN {reason}; echo "RC=${{AI_ENGINE_FALLBACK_EXIT}}"')
	assert _rc(result) == 80, result.stderr
	assert "invalid CLAUDE_POOL_CAPACITY_WAIT_ENABLED" not in result.stderr


def test_capacity_wait_never_overrides_the_always_policy(sandbox: dict) -> None:
	result = _bash(sandbox, 'tg_send_msg() { :; }; ai_engine_fallback PLAN all_gated; echo "RC=${AI_ENGINE_FALLBACK_EXIT}"',
		CLAUDE_POOL_CAPACITY_WAIT_ENABLED="true", AI_ENGINE_FALLBACK_POLICY="always")
	assert _rc(result) == 75
	assert _records(sandbox)[-1][5:] == ["codex", "always"]


@pytest.mark.parametrize("reason", NON_CAPACITY_REASONS)
def test_capacity_wait_leaves_non_capacity_reasons_refused(sandbox: dict, reason: str) -> None:
	result = _bash(sandbox, f'ai_engine_fallback PLAN {reason}; echo "RC=${{AI_ENGINE_FALLBACK_EXIT}}"', CLAUDE_POOL_CAPACITY_WAIT_ENABLED="true")
	assert _rc(result) == 76
	assert _records(sandbox)[-1][5] == "refused"


def test_capacity_wait_demoted_capacity_reason_is_refused(sandbox: dict) -> None:
	result = _bash(sandbox, 'ai_engine_fallback PLAN all_gated non_capacity; echo "RC=${AI_ENGINE_FALLBACK_EXIT}"', CLAUDE_POOL_CAPACITY_WAIT_ENABLED="true")
	assert _rc(result) == 76


def test_claude_run_every_account_at_usage_limit_waits_when_enabled(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_LIMIT_a", B="TOK_LIMIT_b")
	result = _claude_run(sandbox, CLAUDE_POOL_CAPACITY_WAIT_ENABLED="true")
	assert _rc(result) == 80, result.stderr
	assert "AI_ENGINE_CAPACITY_WAIT role=PLAN reason=all_usage_limit" in result.stderr


def test_claude_run_all_gated_pool_waits_when_enabled(sandbox: dict) -> None:
	result = _claude_run(sandbox, CLAUDE_POOL_REASON="all_gated", CLAUDE_POOL_CAPACITY_WAIT_ENABLED="true")
	assert _rc(result) == 80, result.stderr
	assert _calls(sandbox) == []


def test_selected_capacity_wait_never_runs_codex(sandbox: dict) -> None:
	result = _selected(sandbox, 80, AI_ENGINE_PLAN="claude")
	assert _rc(result) == 80
	assert _selected_value(result) == "claude"
	assert not (sandbox["tmp"] / "selected-codex.txt").exists()


def test_capacity_wait_constants_and_switch_default() -> None:
	text = (REPO_ROOT / "scripts" / "ai_engine.sh").read_text(encoding="utf-8")
	assert "_AI_ENGINE_EXIT_WAIT=80" in text
	assert '"${CLAUDE_POOL_CAPACITY_WAIT_ENABLED:-}"' in text


def _fake_wait_gh(bin_dir: Path, log: Path, comments_dir: Path, login: str = "pipeline-bot") -> None:
	gh = bin_dir / "gh"
	gh.write_text(
		"#!/usr/bin/env bash\n"
		f'printf "%s\\n" "$*" >> {shlex.quote(str(log))}\n'
		'if [ "$1 $2" = "api user" ]; then\n'
		'\t[ "${FAKE_GH_USER_FAIL:-}" = "1" ] && exit 1\n'
		f'\techo {shlex.quote(login)}; exit 0\n'
		'fi\n'
		'for arg in "$@"; do\n'
		'\tif [[ "${arg}" =~ ^repos/[^/]+/[^/]+/issues/([0-9]+)/comments\\?per_page=100$ ]]; then\n'
		f'\t\tf={shlex.quote(str(comments_dir))}/"${{BASH_REMATCH[1]}}.json"\n'
		'\t\tif [ -f "$f" ]; then cat "$f"; else echo "[[]]"; fi; exit 0\n'
		'\tfi\n'
		'done\n'
		'prev=""; target=""\n'
		'for arg in "$@"; do\n'
		'\tif [[ "${arg}" =~ ^repos/[^/]+/[^/]+/issues/([0-9]+)/comments$ ]]; then target="${BASH_REMATCH[1]}"; fi\n'
		'\tif [ "${prev}" = "-f" ] && [ "${arg#body=}" != "${arg}" ] && [ -n "${target}" ]; then\n'
		f'\t\tprintf "%s\\t%s\\n" "${{target}}" "$(printf "%s" "${{arg#body=}}" | tail -n 1)" >> {shlex.quote(str(log))}.posts\n'
		'\tfi\n'
		'\tprev="${arg}"\n'
		'done\n'
		"exit 0\n",
		encoding="utf-8",
	)
	gh.chmod(0o755)


def _fake_tracker(tmp_path: Path, opened: bool, tracker: str = "900") -> Path:
	stub = tmp_path / "fake_provider_outage.py"
	stub.write_text(
		"import sys\n"
		f"log = open({str(tmp_path / 'tracker-calls.txt')!r}, 'a')\n"
		"log.write(' '.join(sys.argv[1:]) + '\\n')\n"
		"args = sys.argv[1:]\n"
		"alert = args[args.index('--alert-out') + 1]\n"
		+ (f"open(alert, 'w').write('opened')\nprint('PROVIDER_OUTAGE op=open outcome=opened')\nprint('alert=1 outcome=opened tracker={tracker}')\n"
			if opened else f"print('alert=0 outcome=already_open tracker={tracker}')\n"),
		encoding="utf-8",
	)
	return stub


def _run_wait_report(tmp_path: Path, records: str, opened: bool = True, comments: dict | None = None, tracker: str = "900", **extra: str):
	bin_dir = tmp_path / "wbin"
	bin_dir.mkdir(exist_ok=True)
	log = tmp_path / "wait-gh.log"
	comments_dir = tmp_path / "comments"
	comments_dir.mkdir(exist_ok=True)
	for number, items in (comments or {}).items():
		(comments_dir / f"{number}.json").write_text(json.dumps([items]), encoding="utf-8")
	_fake_wait_gh(bin_dir, log, comments_dir)
	runner_temp = tmp_path / "rt-wait"
	runner_temp.mkdir(exist_ok=True)
	(runner_temp / "ai-engine-fallback-records.tsv").write_text(records, encoding="utf-8")
	env = {
		"PATH": f"{bin_dir}:{os.environ['PATH']}",
		"HOME": str(tmp_path),
		"RUNNER_TEMP": str(runner_temp),
		"GITHUB_REPOSITORY": "owner/consumer",
		"GITHUB_RUN_ID": "42",
		"GITHUB_WORKFLOW_REF": "owner/consumer/.github/workflows/ai-plan.yml@refs/heads/main",
		"REPORT_WORKFLOW_NAME": "Plan",
		"PYTHONDONTWRITEBYTECODE": "1",
		"CLAUDE_CAPACITY_WAIT_TRACKER_PY": str(_fake_tracker(tmp_path, opened, tracker)),
		**extra,
	}
	result = subprocess.run(
		["bash", str(REPO_ROOT / "scripts" / "ai_engine_fallback_report.sh")],
		capture_output=True, text=True, env=env, cwd=tmp_path, timeout=120, check=False,
	)
	posts_path = Path(f"{log}.posts")
	posts = posts_path.read_text(encoding="utf-8").splitlines() if posts_path.exists() else []
	calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
	return result, calls, posts


WAIT_RECORD = _record("PLAN", "all_gated", "capacity", "wait")


def test_report_records_a_capacity_wait_on_the_item_and_tracker(tmp_path: Path) -> None:
	result, calls, posts = _run_wait_report(
		tmp_path, WAIT_RECORD + _record("CLARIFY", "all_usage_limit", "capacity", "wait"),
		CLAUDE_CAPACITY_WAIT_ITEM_KIND="issue", CLAUDE_CAPACITY_WAIT_ITEM_NUMBER="7", CLAUDE_CAPACITY_WAIT_STAGE="planning",
		CLAUDE_CAPACITY_WAIT_SOURCE_COMMENT="123",
	)
	assert result.returncode == 0, result.stderr
	assert any("issues/7/labels" in call and "labels[]=ai:claude-capacity-wait" in call for call in calls)
	assert posts == [
		# The tracker records the run first; the item is labelled only after.
		"900\t<!-- ai:claude-capacity-wait-item:v1 kind=issue item=7 workflow=ai-plan.yml run=42 role=PLAN,CLARIFY -->",
		"7\t<!-- ai:claude-capacity-wait:v1 stage=planning source=123 run=42 role=PLAN,CLARIFY -->",
	]
	tracker_call = (tmp_path / "tracker-calls.txt").read_text(encoding="utf-8")
	assert "open --repo owner/consumer --kind capacity --provider claude-pool --status all_gated" in tracker_call
	assert ("AI_ENGINE_FALLBACK_REPORT wait item=issue:7 roles=PLAN,CLARIFY label=applied marker=posted "
		"tracker=900 tracker_marker=posted alert=sent") in result.stdout
	assert "outcome=none records=2 codex_fallbacks=0 waits=2" in result.stdout
	# No heal dispatch for a wait.
	assert not any("dispatches" in call for call in calls)


def test_report_wait_deduplicates_on_markers_by_the_pipeline_login_only(tmp_path: Path) -> None:
	mine_item = {"user": {"login": "pipeline-bot"}, "body": "x\n<!-- ai:claude-capacity-wait:v1 stage=none source=none run=42 role=PLAN -->"}
	mine_tracker = {"user": {"login": "pipeline-bot"}, "body": "<!-- ai:claude-capacity-wait-item:v1 kind=pr item=8 workflow=x run=42 role=PLAN -->"}
	result, _, posts = _run_wait_report(
		tmp_path, WAIT_RECORD, opened=False, comments={8: [mine_item], 900: [mine_tracker]},
		CLAUDE_CAPACITY_WAIT_ITEM_KIND="pr", CLAUDE_CAPACITY_WAIT_ITEM_NUMBER="8",
	)
	assert result.returncode == 0, result.stderr
	assert posts == []
	assert "marker=present tracker=900 tracker_marker=present alert=none" in result.stdout

	forged_item = dict(mine_item, user={"login": "someone-else"})
	forged_tracker = dict(mine_tracker, user={"login": "someone-else"})
	other = tmp_path / "forged"
	other.mkdir()
	result, _, posts = _run_wait_report(
		other, WAIT_RECORD, opened=False, comments={8: [forged_item], 900: [forged_tracker]},
		CLAUDE_CAPACITY_WAIT_ITEM_KIND="pr", CLAUDE_CAPACITY_WAIT_ITEM_NUMBER="8",
	)
	assert len(posts) == 2
	assert "marker=posted tracker=900 tracker_marker=posted" in result.stdout


def test_report_wait_without_an_item_only_records_on_the_tracker(tmp_path: Path) -> None:
	result, calls, posts = _run_wait_report(tmp_path, WAIT_RECORD, CLAUDE_CAPACITY_WAIT_ITEM_KIND="issue", CLAUDE_CAPACITY_WAIT_ITEM_NUMBER="abc")
	assert result.returncode == 0, result.stderr
	assert not any("/labels" in call for call in calls)
	assert posts == ["900\t<!-- ai:claude-capacity-wait-item:v1 kind=run item=none workflow=ai-plan.yml run=42 role=PLAN -->"]
	assert "wait item=run:none roles=PLAN label=skipped marker=skipped" in result.stdout


def test_report_wait_identity_failure_records_nothing(tmp_path: Path) -> None:
	result, calls, posts = _run_wait_report(
		tmp_path, WAIT_RECORD, CLAUDE_CAPACITY_WAIT_ITEM_KIND="issue", CLAUDE_CAPACITY_WAIT_ITEM_NUMBER="7", FAKE_GH_USER_FAIL="1",
	)
	assert result.returncode == 0
	assert "wait outcome=skip reason=identity_unavailable" in result.stdout
	assert posts == []
	assert not any("/labels" in call for call in calls)
	assert not (tmp_path / "tracker-calls.txt").exists()


def test_report_wait_and_refused_pairs_are_reported_separately(tmp_path: Path) -> None:
	result, calls, _ = _run_wait_report(tmp_path, WAIT_RECORD + _record("PLAN", "no_credential", "non_capacity", "refused"))
	assert result.returncode == 0, result.stderr
	assert sum("dispatches" in call for call in calls) == 1
	assert "outcome=reported pairs=1 dispatched=1 records=2 codex_fallbacks=0 waits=1" in result.stdout


def test_report_ignores_a_wait_record_with_a_non_capacity_class(tmp_path: Path) -> None:
	result, calls, _ = _run_wait_report(tmp_path, _record("PLAN", "no_credential", "non_capacity", "wait"))
	assert result.returncode == 0
	assert "outcome=none records=1 codex_fallbacks=0 waits=0" in result.stdout
	assert calls == []


def test_report_wait_does_not_label_the_item_when_the_tracker_record_fails(tmp_path: Path) -> None:
	# provider_outage.py open failed (no tracker number): a label without a
	# tracker marker would hide the item from stall recovery and from the
	# resume pass, so the item is not labelled.
	result, calls, posts = _run_wait_report(
		tmp_path, WAIT_RECORD, tracker="", CLAUDE_CAPACITY_WAIT_ITEM_KIND="issue", CLAUDE_CAPACITY_WAIT_ITEM_NUMBER="7",
	)
	assert result.returncode == 0, result.stderr
	assert not any("/labels" in call for call in calls)
	assert posts == ["7\t<!-- ai:claude-capacity-wait:v1 stage=none source=none run=42 role=PLAN -->"]
	assert "label=skipped marker=posted tracker=none tracker_marker=failed" in result.stdout
	assert "not labelled ai:claude-capacity-wait because the tracker record failed" in result.stdout


def test_report_wait_alert_names_an_unavailable_tracker(tmp_path: Path) -> None:
	text = (REPO_ROOT / "scripts" / "ai_engine_fallback_report.sh").read_text(encoding="utf-8")
	assert 'tracker_ref="tracker unavailable (lookup or create failed)"' in text
	assert "tracker #none" not in text


@pytest.mark.parametrize("value", [" true", "true ", "\tTRUE\n"])
def test_capacity_wait_switch_trims_whitespace_like_provider_outage(sandbox: dict, value: str) -> None:
	result = _bash(sandbox, 'tg_send_msg() { :; }; ai_engine_fallback PLAN all_gated; echo "RC=${AI_ENGINE_FALLBACK_EXIT}"', CLAUDE_POOL_CAPACITY_WAIT_ENABLED=value)
	assert _rc(result) == 80, result.stderr
	assert "invalid CLAUDE_POOL_CAPACITY_WAIT_ENABLED" not in result.stderr


# Attempt logs name the engine that runs. Before this, every attempt line said
# "Codex" even when the role ran on Claude (tele-funtoken-msg-scoring#4687).
ENGINE_NAMED_LOOPS = [
	(".github/workflows/clarify.yml", "CLARIFY_ENGINE", "clarify_engine_name", "clarify attempt"),
	(".github/workflows/orchestrate_clarify_respond.yml", "CLARIFY_RESPOND_ENGINE", "clarify_respond_engine_name", "clarify-respond attempt"),
	(".github/workflows/orchestrate.yml", "ORCHESTRATE_ENGINE", "orchestrate_engine_name", "orchestrate attempt"),
	("scripts/run_plan_codex.sh", "PLAN_ENGINE", "plan_engine_name", "planning attempt"),
]


@pytest.mark.parametrize(("path", "engine_var", "name_var", "attempt_text"), ENGINE_NAMED_LOOPS)
def test_attempt_logs_name_the_running_engine(path: str, engine_var: str, name_var: str, attempt_text: str) -> None:
	text = (REPO_ROOT / path).read_text(encoding="utf-8")
	assert f'echo "Codex {attempt_text}' not in text
	assert f'echo "${{{name_var}}} {attempt_text} ${{attempt}}/${{max_attempts}}..."' in text
	assert f'if [ "${{{engine_var}}}" = "claude" ]; then {name_var}="Claude"; fi' in text
	# Every switch to codex inside the attempt loop also switches the logged name.
	loop_start = text.index(f'echo "${{{name_var}}} {attempt_text} ')
	loop_end = text.index(" failed after ${max_attempts} attempts", loop_start)
	loop = text[loop_start:loop_end]
	fallbacks = [m.end() for m in re.finditer(rf'(?m)^\s*{engine_var}="?codex"?\n', loop)]
	assert fallbacks, f"{path}: no {engine_var}=codex fallback found in the attempt loop"
	for end in fallbacks:
		assert re.match(rf'\s*{name_var}="Codex"\n', loop[end:]), f"{path}: a fallback in the attempt loop keeps the Claude name"


def _implement_engine_display_name_function() -> str:
	# The editor step body lives in scripts/implement_step_run_codex_implementation.sh (#10409).
	from review_autofix_step_scripts import expanded_implement_text
	text = expanded_implement_text()
	match = re.search(r"(?ms)^(\s*)implement_engine_display_name\(\)\n\1\{\n.*?^\1\}\n", text)
	assert match, "implement.yml must define implement_engine_display_name()"
	return textwrap.dedent(match.group(0))


@pytest.mark.parametrize(
	("resolved", "marker", "expected"),
	[
		("claude", False, "Claude"),
		("claude", True, "Codex"),
		("codex", False, "Codex"),
		("", False, "Codex"),
	],
)
def test_implement_engine_display_name_follows_the_fallback_marker(tmp_path: Path, resolved: str, marker: bool, expected: str) -> None:
	states = tmp_path / "codex-thread-reuse" / "states"
	states.mkdir(parents=True)
	if marker:
		(states / "claude-implement.unavailable").write_text("", encoding="utf-8")
	env = {"PATH": os.environ["PATH"], "CODEX_THREAD_REUSE_RUNTIME_DIR": str(tmp_path), "RUNTIME_DIR": "/nonexistent"}
	if resolved:
		env["AI_ENGINE_RESOLVED_IMPLEMENT"] = resolved
	script = "set -euo pipefail\n" + _implement_engine_display_name_function() + "implement_engine_display_name\n"
	result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	assert result.stdout == expected


def test_implement_attempt_logs_and_diagnostics_use_the_engine_name() -> None:
	# The editor step body lives in scripts/implement_step_run_codex_implementation.sh (#10409).
	from review_autofix_step_scripts import expanded_implement_text
	text = expanded_implement_text()
	assert 'echo "Codex implement attempt' not in text
	assert 'echo "${implement_engine_name} implement attempt ${attempt}/${max_attempts}..."' in text
	assert 'diag_reason="Codex ' not in text
	assert "printf '## %s implement diagnostics\\n\\n' \"${implement_engine_name}\"" in text
	# Refreshed after the editor call, where codex_thread_reuse.sh may fall back.
	call = text.index('codex_thread_reuse.sh" direct-run || cmd_rc=$?')
	finishing = text.index('emit_implement_substate "implement" "implement" "Finishing"', call)
	assert 'implement_engine_name="$(implement_engine_display_name)"' in text[call:finishing]


# --- agent web fetch through the web-broker (Refs #10805, P2) -----------------

WEB_EGRESS_LISTS = ("web_egress_allowlist.json", "web_egress_probation.json", "web_egress_denylist.json")
WEB_EGRESS_WORKFLOWS = (
	"alert-self-fix", "alert-triage", "check_failure_triage", "clarify", "cs_investigate", "implement",
	"issue_dedup_gate", "issue_pr_status", "memory_maintenance", "orchestrate", "orchestrate_clarify_respond",
	"orchestrate_poll", "plan", "review_autofix", "sync-claude-live-copies", "unblock_judge", "validate",
	"validation-refresh", "workflow-failure-heal-intake", "workflow-log-analysis",
)


def _web_egress_support(sandbox: dict, proxy_supported: bool = True) -> None:
	scripts = sandbox["ai_engine"].parent
	for name in ("web_egress_config.py", "web_egress_launch.sh"):
		shutil.copyfile(REPO_ROOT / "scripts" / name, scripts / name)
	lists = sandbox["tmp"] / ".github" / "ai"
	lists.mkdir(parents=True, exist_ok=True)
	for name in WEB_EGRESS_LISTS:
		shutil.copyfile(REPO_ROOT / ".github" / "ai" / name, lists / name)
	if not proxy_supported:
		(scripts / "dependency_registry_proxy.py").write_text("# proxy without the web mode\n", encoding="utf-8")


def _docker_opts(argv: list) -> list:
	"""The --mount and --env values of one fake `docker run` (not the inner script)."""
	return [argv[index + 1] for index, arg in enumerate(argv[:-1]) if arg in ("--mount", "--env")]


def _run_stderr(result: subprocess.CompletedProcess) -> str:
	run_dir = next(line[len("RUN_DIR="):] for line in result.stdout.splitlines() if line.startswith("RUN_DIR="))
	return "".join(path.read_text(encoding="utf-8", errors="replace") for path in sorted(Path(run_dir).glob("stderr-*.txt")))


def test_web_fetch_reaches_the_container_only_through_the_broker(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_OK")
	_web_egress_support(sandbox)
	result = _claude_run(sandbox, "CLARIFY")
	assert _rc(result) == 0, result.stderr
	call = _calls(sandbox)[0]
	assert call["argv"][call["argv"].index("--tools") + 1] == "Read,Grep,Glob,WebSearch,WebFetch"
	assert json.loads(call["settings"])["permissions"]["allow"] == ["Read", "Grep", "Glob", "WebSearch", "WebFetch"]
	run = docker_runs(sandbox["bin"].parent / "fake-docker.jsonl")[-1]
	argv = run["argv"]
	assert argv[argv.index("--network") + 1] == "none"
	assert any(arg.startswith("type=bind,src=") and arg.endswith("/socket/web.sock,dst=/web-egress/web.sock") for arg in argv)
	assert any(arg.endswith(",dst=/web-egress/proxy.py,readonly") for arg in argv)
	for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
		assert f"{name}=http://127.0.0.1:3129" in argv
	assert "NO_PROXY=127.0.0.1,localhost" in argv and "no_proxy=127.0.0.1,localhost" in argv
	assert "WEB_EGRESS_BRIDGE_SOCKET=/web-egress/web.sock" in argv
	assert "ANTHROPIC_BASE_URL=http://127.0.0.1:8765" in argv
	assert call["secret_env_names"] == []
	stderr = _run_stderr(result)
	assert "WEB_EGRESS outcome=started role=CLARIFY" in stderr
	assert "WEB_EGRESS outcome=collected records=0 role=CLARIFY" in stderr
	assert (sandbox["runner_temp"] / "web-egress").is_dir()
	instructions = _bash(sandbox, "_ai_engine_instructions_file true")
	assert instructions.returncode == 0, instructions.stderr
	text = Path(instructions.stdout.strip()).read_text(encoding="utf-8")
	assert "The `WebFetch` tool is available, but only for domains on the pipeline" in text
	assert "refusal is expected and logged" in text


def test_web_fetch_kill_switch_keeps_the_run_as_before(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_OK")
	_web_egress_support(sandbox)
	result = _claude_run(sandbox, "CLARIFY", WEB_EGRESS_FETCH_ENABLED="false")
	assert _rc(result) == 0, result.stderr
	assert "WEB_EGRESS outcome=skipped reason=disabled role=CLARIFY" in result.stderr
	call = _calls(sandbox)[0]
	assert call["argv"][call["argv"].index("--tools") + 1] == "Read,Grep,Glob,WebSearch"
	argv = docker_runs(sandbox["bin"].parent / "fake-docker.jsonl")[-1]["argv"]
	assert not any("web-egress" in arg or "PROXY" in arg for arg in _docker_opts(argv))
	decided = _bash(sandbox, '_ai_engine_instructions_file "$(web_egress_fetch_decide CLARIFY)"', WEB_EGRESS_FETCH_ENABLED="false")
	text = Path(decided.stdout.strip()).read_text(encoding="utf-8")
	assert "The `WebSearch` tool is available" in text and "WebFetch" not in text


def test_security_role_never_gets_web_fetch(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_OK")
	_web_egress_support(sandbox)
	result = _claude_run(sandbox, "SECURITY_AUDIT")
	assert _rc(result) == 0, result.stderr
	assert "WEB_EGRESS outcome=skipped reason=security_role role=SECURITY_AUDIT" in result.stderr
	call = _calls(sandbox)[0]
	assert "WebFetch" not in call["argv"][call["argv"].index("--tools") + 1]
	assert "WebFetch" not in json.loads(call["settings"])["permissions"]["allow"]
	argv = docker_runs(sandbox["bin"].parent / "fake-docker.jsonl")[-1]["argv"]
	assert not any("web-egress" in arg for arg in _docker_opts(argv))


def test_web_fetch_without_staged_config_is_skipped(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_OK")
	result = _claude_run(sandbox, "CLARIFY")
	assert _rc(result) == 0, result.stderr
	assert "WEB_EGRESS outcome=skipped reason=config_missing role=CLARIFY" in result.stderr
	call = _calls(sandbox)[0]
	assert call["argv"][call["argv"].index("--tools") + 1] == "Read,Grep,Glob,WebSearch"


def test_proxy_without_web_broker_removes_web_fetch(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_OK")
	_web_egress_support(sandbox, proxy_supported=False)
	result = _claude_run(sandbox, "CLARIFY")
	assert _rc(result) == 0, result.stderr
	assert "WEB_EGRESS outcome=skipped reason=proxy_unsupported role=CLARIFY" in _run_stderr(result)
	call = _calls(sandbox)[0]
	assert call["argv"][call["argv"].index("--tools") + 1] == "Read,Grep,Glob,WebSearch"
	policy = json.loads(call["settings"])["permissions"]
	assert "WebFetch" not in policy["allow"] and "WebFetch" in policy["deny"]
	argv = docker_runs(sandbox["bin"].parent / "fake-docker.jsonl")[-1]["argv"]
	assert argv[argv.index("--network") + 1] == "none"
	assert not any("web-egress" in arg or "PROXY" in arg for arg in _docker_opts(argv))


def test_engine_notes_and_profile_tools_are_unchanged() -> None:
	text = AI_ENGINE.read_text(encoding="utf-8")
	assert "AI_ENGINE_CLAUDE_NO_WEB_NOTE='## Engine capabilities" in text
	assert "AI_ENGINE_CLAUDE_WEB_SEARCH_NOTE='## Engine capabilities" in text
	assert "AI_ENGINE_CLAUDE_WEB_FETCH_NOTE='## Engine capabilities" in text
	assert '[ "${WEB_EGRESS_FETCH_ENABLED:-true}" != "true" ]' in text
	assert "scripts/web_egress_launch.sh" in text
	assert claude_engine.PROFILE_TOOLS == {"write": "Read,Grep,Glob,Bash,Edit,Write", "read": "Read,Grep,Glob"}


@pytest.mark.parametrize("path,prefix,role", [
	("scripts/clarify_isolated_run.sh", "clarify", "engine_role"),
	("scripts/review_untrusted_sandbox.sh", "review", "claude_role"),
])
def test_sandbox_claude_branches_follow_the_web_fetch_decision(path: str, prefix: str, role: str) -> None:
	text = (REPO_ROOT / path).read_text(encoding="utf-8")
	assert f'{prefix}_web_fetch="$(web_egress_fetch_decide "${{{role}}}")"' in text
	assert "web_egress_launch.sh" in text and "web_egress_start " in text and "web_egress_collect " in text
	assert f'_ai_engine_instructions_file "${{{prefix}_web_fetch}}"' in text
	assert "--web-fetch" in text and ",WebFetch" in text
	assert '${WEB_EGRESS_DOCKER_ARGS[@]+"${WEB_EGRESS_DOCKER_ARGS[@]}"}' in text
	assert "python3 /web-egress/proxy.py bridge" in text
	assert "--network none" in text
	assert "reason=launcher_missing" in text


@pytest.mark.parametrize("name", WEB_EGRESS_WORKFLOWS)
def test_workflows_pass_the_web_fetch_switch(name: str) -> None:
	text = (REPO_ROOT / ".github" / "workflows" / f"{name}.yml").read_text(encoding="utf-8")
	assert "WEB_EGRESS_FETCH_ENABLED: ${{ vars.WEB_EGRESS_FETCH_ENABLED || 'true' }}" in text


def test_security_audit_workflow_has_no_web_fetch_switch() -> None:
	path = REPO_ROOT / ".github" / "workflows" / "security-audit.yml"
	if path.exists():
		assert "WEB_EGRESS_FETCH_ENABLED" not in path.read_text(encoding="utf-8")


# --- Claude key broker outage (issue #12038) ---------------------------------


def _broker_fallback(sandbox: dict, pool_reason: str, **extra: str) -> subprocess.CompletedProcess:
	(sandbox["runner_temp"] / "claude-pool-reason").write_text(f"{pool_reason}\n", encoding="utf-8")
	env = dict(sandbox["env"])
	env.pop("CLAUDE_POOL_REASON", None)
	env.pop("CLAUDE_CAPACITY_WAIT_STAGE", None)
	env["CLAUDE_POOL_CAPACITY_WAIT_ENABLED"] = "true"
	env.update(extra)
	return _bash(dict(sandbox, env=env), 'tg_send_msg() { :; }; ai_engine_fallback PLAN no_credential; echo "RC=${AI_ENGINE_FALLBACK_EXIT}"')


@pytest.mark.parametrize("stage", ["plan", "implement"])
@pytest.mark.parametrize("pool_reason", ["broker_unavailable_000", "broker_unavailable_429", "broker_unavailable_503"])
def test_broker_outage_waits_in_plan_and_implement_stages(sandbox: dict, stage: str, pool_reason: str) -> None:
	result = _broker_fallback(sandbox, pool_reason, CLAUDE_CAPACITY_WAIT_STAGE=stage)
	assert _rc(result) == 80, result.stderr
	assert "AI_ENGINE_CAPACITY_WAIT role=PLAN reason=no_credential" in result.stderr
	assert f"AI_ENGINE_BROKER_OUTAGE_WAIT role=PLAN stage={stage} pool_reason={pool_reason}" in result.stderr
	assert "AI_ENGINE_FALLBACK_REFUSED" not in result.stderr
	assert _records(sandbox)[-1][2:] == ["PLAN", "no_credential", "broker_outage", "wait", "capacity"]


@pytest.mark.parametrize(
	("pool_reason", "extra", "expected"),
	[
		("broker_unavailable_429", {}, 76),
		("broker_unavailable_429", {"CLAUDE_CAPACITY_WAIT_STAGE": "clarify"}, 76),
		("broker_refused_403", {"CLAUDE_CAPACITY_WAIT_STAGE": "plan"}, 76),
		("broker_not_configured", {"CLAUDE_CAPACITY_WAIT_STAGE": "plan"}, 76),
		("oidc_unavailable", {"CLAUDE_CAPACITY_WAIT_STAGE": "implement"}, 76),
		("broker_unavailable_401", {"CLAUDE_CAPACITY_WAIT_STAGE": "plan"}, 76),
		("broker_unavailable_429", {"CLAUDE_CAPACITY_WAIT_STAGE": "plan", "CLAUDE_POOL_CAPACITY_WAIT_ENABLED": "false"}, 76),
		("broker_unavailable_429", {"CLAUDE_CAPACITY_WAIT_STAGE": "plan", "AI_ENGINE_FALLBACK_POLICY": "always"}, 75),
	],
)
def test_broker_outage_outside_wait_stages_stays_refused(sandbox: dict, pool_reason: str, extra: dict, expected: int) -> None:
	result = _broker_fallback(sandbox, pool_reason, **extra)
	assert _rc(result) == expected, result.stderr
	assert "AI_ENGINE_BROKER_OUTAGE_WAIT" not in result.stderr
	record = _records(sandbox)[-1]
	assert record[2:4] == ["PLAN", "no_credential"]
	# A refusal keeps class non_capacity, so heal payloads do not change.
	assert record[4] == "non_capacity"
	if expected == 76:
		assert "::error::AI_ENGINE_FALLBACK_REFUSED role=PLAN reason=no_credential" in result.stderr
		assert record[5] == "refused"


def test_broker_outage_pool_reason_ignores_a_symlinked_file(sandbox: dict) -> None:
	target = sandbox["tmp"] / "reason-target"
	target.write_text("broker_unavailable_429\n", encoding="utf-8")
	link = sandbox["runner_temp"] / "claude-pool-reason"
	link.unlink(missing_ok=True)
	link.symlink_to(target)
	env = dict(sandbox["env"])
	env.pop("CLAUDE_POOL_REASON", None)
	result = _bash(dict(sandbox, env=env), "ai_engine_broker_outage_pool_reason")
	assert result.returncode == 0 and result.stdout == ""


def test_report_records_a_broker_outage_wait_on_the_capacity_tracker(tmp_path: Path) -> None:
	result, _calls, posts = _run_wait_report(
		tmp_path, _record("PLAN", "no_credential", "broker_outage", "wait"),
		CLAUDE_CAPACITY_WAIT_ITEM_KIND="issue", CLAUDE_CAPACITY_WAIT_ITEM_NUMBER="7", CLAUDE_CAPACITY_WAIT_STAGE="plan",
		CLAUDE_POOL_REASON="broker_unavailable_429",
	)
	assert result.returncode == 0, result.stderr
	tracker_call = (tmp_path / "tracker-calls.txt").read_text(encoding="utf-8")
	assert "open --repo owner/consumer --kind capacity --provider claude-broker --status broker_429" in tracker_call
	assert "900\t<!-- ai:claude-capacity-wait-item:v1 kind=issue item=7 workflow=ai-plan.yml run=42 role=PLAN -->" in posts
	assert "7\t<!-- ai:claude-capacity-wait:v1 stage=plan source=none run=42 role=PLAN -->" in posts
	assert "outcome=none records=1 codex_fallbacks=0 waits=1" in result.stdout
