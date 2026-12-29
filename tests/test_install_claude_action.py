#!/usr/bin/env python3
""".github/actions/install-claude: config_path resolution.

implement.yml's "Activate workspace shell context" step sets BASH_ENV to a
file that cds every later bash step into the materialized WORKSPACE_PATH copy,
and that copy has no .codex-workflow-src. The action's bash step read the
relative config_path from that cwd, missed it, and every IMPLEMENT run fell
back to codex with `AI_ENGINE_FALLBACK reason=cli_missing`. These tests run
the action's install step with a fake npm and claude under the same BASH_ENV
and check that a relative config_path is read from GITHUB_WORKSPACE.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
ACTION = REPO_ROOT / ".github" / "actions" / "install-claude" / "action.yml"
CONFIG_RELATIVE = ".codex-workflow-src/.github/ai/claude_engine.json"
VERSION = "9.8.7"

FAKE_NPM = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "${FAKE_NPM_LOG}"
"""

FAKE_CLAUDE = f"""#!/usr/bin/env bash
echo "{VERSION} (Claude Code)"
"""


def _install_step_script() -> str:
	data = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
	for step in data["runs"]["steps"]:
		if step.get("id") == "install":
			return step["run"]
	raise AssertionError("install-claude has no step with id: install")


def _run(tmp_path: Path, config_input: str) -> subprocess.CompletedProcess[str]:
	workspace = tmp_path / "work"
	config = workspace / CONFIG_RELATIVE
	config.parent.mkdir(parents=True)
	config.write_text(f'{{"cli_version": "{VERSION}"}}\n', encoding="utf-8")

	# The materialized copy implement.yml cds into: no .codex-workflow-src.
	materialized = tmp_path / "materialized"
	materialized.mkdir()
	bash_env = tmp_path / "workspace-shell.env"
	bash_env.write_text(f'cd "{materialized}"\n', encoding="utf-8")

	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	for name, body in (("npm", FAKE_NPM), ("claude", FAKE_CLAUDE)):
		path = bin_dir / name
		path.write_text(body, encoding="utf-8")
		path.chmod(0o755)

	script = tmp_path / "install.sh"
	script.write_text(_install_step_script(), encoding="utf-8")
	output = tmp_path / "github_output"
	output.touch()
	env = {key: value for key, value in os.environ.items() if key not in ("BASH_ENV", "ENV", "WORKSPACE_PATH")}
	env.update({
		"PATH": f"{bin_dir}:{env.get('PATH', '/usr/bin:/bin')}",
		"BASH_ENV": str(bash_env),
		"GITHUB_WORKSPACE": str(workspace),
		"GITHUB_OUTPUT": str(output),
		"CLAUDE_VERSION_INPUT": "",
		"CLAUDE_ENGINE_CONFIG_PATH": config_input,
		"FAKE_NPM_LOG": str(tmp_path / "npm.log"),
	})
	return subprocess.run(["bash", str(script)], cwd=workspace, env=env, capture_output=True, text=True, check=False)


def test_relative_config_path_resolves_against_github_workspace_under_bash_env(tmp_path):
	result = _run(tmp_path, CONFIG_RELATIVE)
	assert result.returncode == 0, result.stderr
	assert f"@anthropic-ai/claude-code@{VERSION}" in (tmp_path / "npm.log").read_text(encoding="utf-8")
	assert f"version={VERSION}" in (tmp_path / "github_output").read_text(encoding="utf-8")


def test_absolute_config_path_is_used_unchanged(tmp_path):
	result = _run(tmp_path, str(tmp_path / "work" / CONFIG_RELATIVE))
	assert result.returncode == 0, result.stderr
	assert f"version={VERSION}" in (tmp_path / "github_output").read_text(encoding="utf-8")


def test_missing_config_still_fails_with_the_resolved_path(tmp_path):
	result = _run(tmp_path, ".codex-workflow-src/.github/ai/absent.json")
	assert result.returncode == 2
	assert f"{tmp_path / 'work'}/.codex-workflow-src/.github/ai/absent.json is missing" in result.stderr
	assert not (tmp_path / "npm.log").exists()


def test_implement_passes_the_engine_config_to_both_claude_actions():
	workflow = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "implement.yml").read_text(encoding="utf-8"))
	steps = workflow["jobs"]["implement"]["steps"]
	names = [step.get("name") for step in steps]
	activate = names.index("Activate workspace shell context")
	for name, uses in (
		("Install Claude Code CLI", "./.codex-workflow-src/.github/actions/install-claude"),
		("Resolve Claude credential", "./.codex-workflow-src/.github/actions/claude-pool-token"),
	):
		step = steps[names.index(name)]
		assert names.index(name) > activate, f"{name} runs before BASH_ENV is set; this test no longer covers it"
		assert step["uses"] == uses
		assert step["with"]["config_path"] == CONFIG_RELATIVE


# --- #11412: tool-cache repair and install-failure report ------------------

FAKE_SUDO = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "${FAKE_SUDO_LOG}"
[ "${FAKE_SUDO_FAIL:-}" = 1 ] && exit 1
[ "$1" = "-n" ] && shift
exec "$@"
"""

REPORT_STEP = "Report Claude CLI install failure"


def _action_steps() -> list[dict]:
	return yaml.safe_load(ACTION.read_text(encoding="utf-8"))["runs"]["steps"]


def _step_script(step_id: str | None = None, name: str | None = None) -> str:
	for step in _action_steps():
		if (step_id is not None and step.get("id") == step_id) or (name is not None and step.get("name") == name):
			return step["run"]
	raise AssertionError(f"install-claude has no step id={step_id!r} name={name!r}")


def _run_step(tmp_path: Path, script_text: str, extra_env: dict[str, str], sudo_fails: bool = False) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
	bin_dir = tmp_path / "sudo-bin"
	bin_dir.mkdir(exist_ok=True)
	sudo = bin_dir / "sudo"
	sudo.write_text(FAKE_SUDO, encoding="utf-8")
	sudo.chmod(0o755)
	script = tmp_path / "step.sh"
	script.write_text(script_text, encoding="utf-8")
	output = tmp_path / "github_output"
	output.write_text("", encoding="utf-8")
	sudo_log = tmp_path / "sudo.log"
	env = {key: value for key, value in os.environ.items() if key not in ("BASH_ENV", "ENV", "RUNNER_TOOL_CACHE", "TOOL_CACHE_REPAIR")}
	env.update({
		"PATH": f"{bin_dir}:{env.get('PATH', '/usr/bin:/bin')}",
		"GITHUB_OUTPUT": str(output),
		"FAKE_SUDO_LOG": str(sudo_log),
		"FAKE_SUDO_FAIL": "1" if sudo_fails else "",
	})
	env.update(extra_env)
	# GitHub runs `shell: bash` as `bash --noprofile --norc -eo pipefail`.
	result = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)], env=env, capture_output=True, text=True, check=False)
	return result, output, sudo_log


def _cli_lines(result: subprocess.CompletedProcess[str]) -> list[str]:
	return [line for line in result.stdout.splitlines() if "CLAUDE_CLI_INSTALL" in line]


def test_install_claude_step_order_and_conditions():
	steps = _action_steps()
	ids = [step.get("id") for step in steps]
	assert ids[:4] == ["tool_cache", "setup_node", "npm_cache", "install"], ids
	assert steps[-1]["name"] == REPORT_STEP and len(steps) == 5
	condition = steps[-1]["if"]
	assert condition.startswith("failure()")
	for step_id in ("setup_node", "npm_cache", "install"):
		assert f"steps.{step_id}.outcome == 'failure'" in condition
	for step in (steps[0], steps[-1]):
		assert "secrets." not in yaml.safe_dump(step.get("env") or {})
		assert "${{" not in step["run"]
		assert step["run"].rstrip().endswith("exit 0")
		assert "set +e +o pipefail" in step["run"]


def test_tool_cache_prep_repairs_missing_cache_with_sudo(tmp_path):
	cache = tmp_path / "opt" / "hostedtoolcache"
	result, output, sudo_log = _run_step(tmp_path, _step_script("tool_cache"), {"RUNNER_TOOL_CACHE": str(cache)})
	assert result.returncode == 0, result.stderr
	assert cache.is_dir() and os.access(cache, os.W_OK)
	assert "repair=repaired" in output.read_text(encoding="utf-8") and "state=missing" in output.read_text(encoding="utf-8")
	lines = _cli_lines(result)
	assert len(lines) == 1, result.stdout
	assert lines[0].startswith("CLAUDE_CLI_INSTALL outcome=tool_cache_repair repair=repaired tool_cache_state=missing tool_cache=")
	assert sudo_log.read_text(encoding="utf-8").startswith("-n install -d -o ")


def test_tool_cache_prep_reports_when_sudo_fails(tmp_path):
	cache = tmp_path / "opt" / "hostedtoolcache"
	result, output, _ = _run_step(tmp_path, _step_script("tool_cache"), {"RUNNER_TOOL_CACHE": str(cache)}, sudo_fails=True)
	assert result.returncode == 0, result.stderr
	assert not cache.exists()
	assert "repair=failed" in output.read_text(encoding="utf-8")
	lines = _cli_lines(result)
	assert len(lines) == 1 and lines[0].startswith("::warning::CLAUDE_CLI_INSTALL outcome=tool_cache_repair repair=failed tool_cache_state=missing"), result.stdout


def test_tool_cache_prep_is_silent_when_writable(tmp_path):
	cache = tmp_path / "hostedtoolcache"
	cache.mkdir()
	result, output, sudo_log = _run_step(tmp_path, _step_script("tool_cache"), {"RUNNER_TOOL_CACHE": str(cache)})
	assert result.returncode == 0, result.stderr
	assert _cli_lines(result) == []
	assert output.read_text(encoding="utf-8") == "state=writable\nrepair=none\n"
	assert not sudo_log.exists()


def test_tool_cache_prep_refuses_unsafe_paths(tmp_path):
	link_target = tmp_path / "target"
	link_target.mkdir()
	link = tmp_path / "link"
	link.symlink_to(link_target)
	link_target.chmod(0o555)
	try:
		# A child of a symlinked parent is missing (even for root), so it reaches
		# the refusal check on every uid.
		cases = ["relative/x", "/tmp/../etc/hostedtoolcache-11412", "/hostedtoolcache-11412-absent", str(link / "hostedtoolcache")]
		if os.geteuid() != 0:
			# Root can write `/` and a 0555 symlink target, so neither reaches the refusal check.
			cases.extend(["/", str(link)])
		for value in cases:
			result, output, sudo_log = _run_step(tmp_path, _step_script("tool_cache"), {"RUNNER_TOOL_CACHE": value})
			assert result.returncode == 0, (value, result.stderr)
			assert "repair=refused" in output.read_text(encoding="utf-8"), (value, output.read_text(encoding="utf-8"))
			assert not sudo_log.exists(), value
	finally:
		link_target.chmod(0o755)


def test_tool_cache_prep_repairs_unwritable_cache(tmp_path):
	if os.geteuid() == 0:
		import pytest
		pytest.skip("root can write a 0555 directory")
	cache = tmp_path / "hostedtoolcache"
	cache.mkdir()
	cache.chmod(0o555)
	try:
		result, output, _ = _run_step(tmp_path, _step_script("tool_cache"), {"RUNNER_TOOL_CACHE": str(cache)})
		assert result.returncode == 0, result.stderr
		assert os.access(cache, os.W_OK)
		lines = _cli_lines(result)
		assert len(lines) == 1 and "repair=repaired tool_cache_state=unwritable" in lines[0], result.stdout
	finally:
		cache.chmod(0o755)


def test_failed_install_logs_one_cli_install_line(tmp_path):
	writable = tmp_path / "writable"
	writable.mkdir()
	missing = tmp_path / "missing"
	script = _step_script(name=REPORT_STEP)
	cases = [
		({"SETUP_NODE_OUTCOME": "failure", "RUNNER_TOOL_CACHE": str(missing), "TOOL_CACHE_REPAIR": "failed"}, ["failed_step=setup_node", "tool_cache_state=missing", "repair=failed", f"tool_cache={missing}"]),
		({"SETUP_NODE_OUTCOME": "success", "NPM_CACHE_OUTCOME": "success", "INSTALL_OUTCOME": "failure", "RUNNER_TOOL_CACHE": str(writable), "TOOL_CACHE_REPAIR": "none"}, ["failed_step=install", "tool_cache_state=writable", "repair=none"]),
		({"NPM_CACHE_OUTCOME": "failure", "RUNNER_TOOL_CACHE": ""}, ["failed_step=npm_cache", "tool_cache_state=unset", "tool_cache=unset", "repair=none"]),
		({"INSTALL_OUTCOME": "failure", "RUNNER_TOOL_CACHE": str(writable), "TOOL_CACHE_REPAIR": "repaired x=1"}, ["repair=unknown"]),
		({"INSTALL_OUTCOME": "failure", "RUNNER_TOOL_CACHE": "/opt/$(id) a\n::error::b", "TOOL_CACHE_REPAIR": "none"}, ["tool_cache_state=missing", "tool_cache=/opt/idaerrorb"]),
	]
	for extra, expected in cases:
		result, _, sudo_log = _run_step(tmp_path, script, extra)
		assert result.returncode == 0, (extra, result.stderr)
		lines = result.stdout.splitlines()
		assert len(lines) == 1, (extra, result.stdout)
		assert lines[0].startswith("::warning::CLAUDE_CLI_INSTALL outcome=failed failed_step="), lines[0]
		for token in expected:
			assert f" {token}" in lines[0] or lines[0].endswith(token), (token, lines[0])
		assert not sudo_log.exists()
