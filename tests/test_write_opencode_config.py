#!/usr/bin/env python3
"""Contract tests for the role-scoped OpenCode configuration writer."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
WRITER = REPO_ROOT / "scripts" / "write_opencode_config.sh"
SANDBOX = REPO_ROOT / "scripts" / "review_untrusted_sandbox.sh"
REVIEWERS = REPO_ROOT / "scripts" / "review_run_reviewers.sh"
MODEL_SLUG = "vendor/model-test"


def _fixture_files(root: Path) -> tuple[Path, Path]:
	catalog = root / "catalog.json"
	models = root / "models.json"
	catalog.write_text(
		json.dumps({"models": [{"slug": MODEL_SLUG, "context_window": 123456}]}),
		encoding="utf-8",
	)
	models.write_text(
		json.dumps(
			{
				"openrouter": {
					"models": {MODEL_SLUG: {"limit": {"context": 999999, "output": 65432}}}
				}
			}
		),
		encoding="utf-8",
	)
	return catalog, models


def _run(
	root: Path,
	role: str = "reviewer",
	serena: str = "off",
	model: str = MODEL_SLUG,
	extra_env: dict[str, str] | None = None,
	web_fetch: str | None = None,
	config_name: str = "config.json",
) -> tuple[subprocess.CompletedProcess[str], Path]:
	catalog, models = _fixture_files(root)
	config = root / config_name
	env = os.environ.copy()
	env.update(
		{
			"OPENCODE_MODEL_CATALOG_PATH": str(catalog),
			"OPENCODE_MODELS_PATH": str(models),
		}
	)
	if extra_env:
		env.update(extra_env)
	args = [
		"bash",
		str(WRITER),
		"--role",
		role,
		"--model",
		model,
		"--project-path",
		str(root),
		"--config-path",
		str(config),
		"--serena",
		serena,
	]
	if web_fetch is not None:
		args += ["--web-fetch", web_fetch]
	result = subprocess.run(
		args,
		env=env,
		text=True,
		capture_output=True,
		check=False,
	)
	return result, config


def test_reviewer_configuration_is_read_only_and_model_pinned() -> None:
	with tempfile.TemporaryDirectory() as directory:
		result, config_path = _run(Path(directory))
		assert result.returncode == 0, result.stderr
		config = json.loads(config_path.read_text(encoding="utf-8"))
		qualified = f"openrouter/{MODEL_SLUG}"
		assert config["model"] == qualified
		assert config["small_model"] == qualified
		assert config["default_agent"] == "reviewer"
		assert config["autoupdate"] is False
		assert config["share"] == "disabled"
		assert config["provider"]["openrouter"]["npm"] == "@openrouter/ai-sdk-provider"
		assert config["provider"]["openrouter"]["options"] == {
			"apiKey": "{env:OPENROUTER_API_KEY}",
			"baseURL": "https://openrouter.ai/api/v1",
		}
		limits = config["provider"]["openrouter"]["models"][MODEL_SLUG]["limit"]
		assert limits == {"context": 123456, "output": 65432}
		variants = config["provider"]["openrouter"]["models"][MODEL_SLUG]["variants"]
		assert variants == {
			effort: {"reasoning": {"effort": effort}}
			for effort in ("none", "low", "medium", "high", "xhigh")
		}
		permission = config["agent"]["reviewer"]["permission"]
		assert permission["edit"] == "deny"
		assert permission["bash"] == "deny"
		assert permission["read"] == "allow"
		assert permission["task"] == "deny"
		assert permission["webfetch"] == "deny"
		tools = config["agent"]["reviewer"]["tools"]
		assert tools["bash"] is False
		assert tools["edit"] is False
		assert tools["apply_patch"] is False
		assert tools["task"] is False
		assert "mcp" not in config


def test_writer_configuration_allows_the_full_tool_surface() -> None:
	with tempfile.TemporaryDirectory() as directory:
		result, config_path = _run(Path(directory), role="writer")
		assert result.returncode == 0, result.stderr
		config = json.loads(config_path.read_text(encoding="utf-8"))
		assert config["permission"] == "allow"
		assert config["agent"]["writer"]["permission"] == "allow"
		assert all(config["tools"].values())
		assert all(config["agent"]["writer"]["tools"].values())


def test_serena_configuration_uses_the_resolved_local_binary() -> None:
	with tempfile.TemporaryDirectory() as directory:
		root = Path(directory)
		bin_dir = root / "bin"
		bin_dir.mkdir()
		serena = bin_dir / "serena"
		serena.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
		serena.chmod(0o755)
		result, config_path = _run(
			root,
			serena="on",
			extra_env={"PATH": f"{bin_dir}:{os.environ['PATH']}"},
		)
		assert result.returncode == 0, result.stderr
		server = json.loads(config_path.read_text(encoding="utf-8"))["mcp"]["serena"]
		assert server["type"] == "local"
		assert server["cwd"] == str(root)
		assert server["command"] == [
			str(serena),
			"start-mcp-server",
			"--context=codex",
			"--project-from-cwd",
			"--transport",
			"stdio",
		]


def test_serena_configuration_rejects_a_non_executable_binary() -> None:
	with tempfile.TemporaryDirectory() as directory:
		root = Path(directory)
		bin_dir = root / "bin"
		bin_dir.mkdir()
		serena = bin_dir / "serena"
		serena.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
		serena.chmod(0o644)
		result, _ = _run(
			root,
			serena="on",
			extra_env={"PATH": f"{bin_dir}:{os.environ['PATH']}"},
		)
		assert result.returncode == 2
		assert "requires an executable serena binary" in result.stderr


def test_invalid_inputs_and_metadata_fail_with_annotations() -> None:
	with tempfile.TemporaryDirectory() as directory:
		root = Path(directory)
		result, _ = _run(root, role="reader")
		assert result.returncode == 2
		assert "::error::" in result.stderr and "invalid --role" in result.stderr

		result, _ = _run(root, model="missing/model")
		assert result.returncode != 0
		assert "missing or duplicated" in result.stderr

		catalog, models = _fixture_files(root)
		models.write_text("not json", encoding="utf-8")
		config = root / "malformed.json"
		result = subprocess.run(
			[
				"bash",
				str(WRITER),
				"--role",
				"reviewer",
				"--model",
				MODEL_SLUG,
				"--project-path",
				str(root),
				"--config-path",
				str(config),
				"--serena",
				"off",
			],
			env={
				**os.environ,
				"OPENCODE_MODEL_CATALOG_PATH": str(catalog),
				"OPENCODE_MODELS_PATH": str(models),
			},
			text=True,
			capture_output=True,
			check=False,
		)
		assert result.returncode != 0
		assert "invalid models.dev cache" in result.stderr


def test_failed_render_preserves_an_existing_configuration() -> None:
	with tempfile.TemporaryDirectory() as directory:
		root = Path(directory)
		catalog, models = _fixture_files(root)
		models.write_text(json.dumps({"openrouter": {"models": {}}}), encoding="utf-8")
		config = root / "config.json"
		original = '{"preserve": true}\n'
		config.write_text(original, encoding="utf-8")
		result = subprocess.run(
			[
				"bash",
				str(WRITER),
				"--role",
				"reviewer",
				"--model",
				MODEL_SLUG,
				"--project-path",
				str(root),
				"--config-path",
				str(config),
				"--serena",
				"off",
			],
			env={
				**os.environ,
				"OPENCODE_MODEL_CATALOG_PATH": str(catalog),
				"OPENCODE_MODELS_PATH": str(models),
			},
			text=True,
			capture_output=True,
			check=False,
		)
		assert result.returncode != 0
		assert config.read_text(encoding="utf-8") == original


TODAYS_REVIEWER_PERMISSION = {
	"read": "allow",
	"glob": "allow",
	"grep": "allow",
	"list": "allow",
	"bash": "deny",
	"lsp": "allow",
	"todowrite": "allow",
	"skill": "allow",
	"edit": "deny",
	"task": "deny",
	"webfetch": "deny",
	"websearch": "deny",
	"question": "deny",
}
TODAYS_REVIEWER_TOOLS = {
	"read": True,
	"glob": True,
	"grep": True,
	"list": True,
	"bash": False,
	"lsp": True,
	"todowrite": True,
	"skill": True,
	"edit": False,
	"write": False,
	"patch": False,
	"apply_patch": False,
	"task": False,
	"webfetch": False,
	"websearch": False,
	"question": False,
}


def test_web_fetch_on_flips_only_reviewer_webfetch() -> None:
	with tempfile.TemporaryDirectory() as directory:
		root = Path(directory)
		result_off, off_path = _run(root, web_fetch="off", config_name="off.json")
		assert result_off.returncode == 0, result_off.stderr
		result_on, on_path = _run(root, web_fetch="on", config_name="on.json")
		assert result_on.returncode == 0, result_on.stderr
		off = json.loads(off_path.read_text(encoding="utf-8"))
		on = json.loads(on_path.read_text(encoding="utf-8"))
		for holder_off, holder_on in ((off, on), (off["agent"]["reviewer"], on["agent"]["reviewer"])):
			expected_permission = dict(holder_off["permission"], webfetch="allow")
			expected_tools = dict(holder_off["tools"], webfetch=True)
			assert holder_on["permission"] == expected_permission
			assert holder_on["tools"] == expected_tools
			assert holder_on["permission"]["websearch"] == "deny"
			assert holder_on["tools"]["websearch"] is False
		on_rest = {key: value for key, value in on.items() if key not in {"permission", "tools", "agent"}}
		off_rest = {key: value for key, value in off.items() if key not in {"permission", "tools", "agent"}}
		assert on_rest == off_rest


def test_web_fetch_default_off_matches_todays_reviewer_maps() -> None:
	with tempfile.TemporaryDirectory() as directory:
		root = Path(directory)
		result_default, default_path = _run(root, config_name="default.json")
		assert result_default.returncode == 0, result_default.stderr
		result_off, off_path = _run(root, web_fetch="off", config_name="off.json")
		assert result_off.returncode == 0, result_off.stderr
		assert default_path.read_bytes() == off_path.read_bytes()
		config = json.loads(default_path.read_text(encoding="utf-8"))
		for holder in (config, config["agent"]["reviewer"]):
			assert holder["permission"] == TODAYS_REVIEWER_PERMISSION
			assert list(holder["tools"]) == sorted(TODAYS_REVIEWER_TOOLS)
			assert holder["tools"] == TODAYS_REVIEWER_TOOLS


def test_web_fetch_on_leaves_writer_config_unchanged() -> None:
	with tempfile.TemporaryDirectory() as directory:
		root = Path(directory)
		result_off, off_path = _run(root, role="writer", web_fetch="off", config_name="off.json")
		assert result_off.returncode == 0, result_off.stderr
		result_on, on_path = _run(root, role="writer", web_fetch="on", config_name="on.json")
		assert result_on.returncode == 0, result_on.stderr
		result_default, default_path = _run(root, role="writer", config_name="default.json")
		assert result_default.returncode == 0, result_default.stderr
		assert on_path.read_bytes() == off_path.read_bytes() == default_path.read_bytes()


def test_web_fetch_rejects_invalid_value() -> None:
	with tempfile.TemporaryDirectory() as directory:
		root = Path(directory)
		config = root / "config.json"
		original = '{"preserve": true}\n'
		config.write_text(original, encoding="utf-8")
		result, _ = _run(root, web_fetch="maybe")
		assert result.returncode == 2
		assert "::error::" in result.stderr and "invalid --web-fetch" in result.stderr
		assert config.read_text(encoding="utf-8") == original


def test_review_sandbox_opencode_web_egress_contract() -> None:
	sandbox = SANDBOX.read_text(encoding="utf-8")
	# The OpenCode path starts after the ChatGPT branch's final `exit 0` + `fi`.
	opencode_start = sandbox.index('[[ "${model}" =~ ^[a-zA-Z0-9._:+-]+/')
	opencode = sandbox[opencode_start:]
	assert 'web-fetch-allowed --role "${claude_role}"' in opencode
	assert 'WEB_EGRESS_FETCH_ENABLED:-true' in opencode
	assert 'source "${support}/web_egress_launch.sh"' in opencode
	assert 'web_egress_start "${claude_role}" "${support}" "${root}/web-egress" "${root}/socket/web.sock"' in opencode
	assert '"${review_opencode_web_fetch_flag}" <<\'PY\'' in opencode
	finish = opencode[opencode.index("finish()\n{"):]
	finish = finish[: finish.index("\n}\n")]
	assert 'web_egress_collect "${container}"' in finish
	docker_run = opencode[opencode.index('docker run --rm --name "${container}"'):]
	docker_run = docker_run[: docker_run.index("opencode run --dir /source")]
	assert "--network none" in docker_run
	assert "--read-only" in docker_run
	assert "--cap-drop ALL" in docker_run
	assert "OPENROUTER_API_KEY=isolated-placeholder" in docker_run
	assert '${WEB_EGRESS_DOCKER_ARGS[@]+"${WEB_EGRESS_DOCKER_ARGS[@]}"}' in docker_run
	assert "proxy.py bridge" in docker_run and "reason=bridge_unavailable role=${REVIEW_WEB_EGRESS_ROLE:-unknown}" in docker_run
	assert '--env "REVIEW_WEB_EGRESS_ROLE=${claude_role}"' in docker_run
	# A dead in-container bridge falls back to fetch-off: no proxy and a
	# webfetch-denied config copy on the tmpfs.
	bridge_failed = docker_run[docker_run.index("reason=bridge_unavailable"):]
	assert "unset HTTPS_PROXY https_proxy HTTP_PROXY http_proxy" in bridge_failed
	assert '"webfetch", "deny"' in bridge_failed and "/tmp/opencode-config.json" in bridge_failed
	launch = opencode[opencode.index("OPENCODE_CONFIG=/config.json"):]
	assert 'export OPENCODE_CONFIG="${web_egress_config_override}"' in launch[: launch.index("opencode run --dir /source")]
	reviewers = REVIEWERS.read_text(encoding="utf-8")
	assert not re.search(r"--web-fetch\s+on", reviewers)
	assert "reason=unsandboxed_host_run role=PANEL_REVIEWER" in reviewers


def main() -> int:
	tests = [value for key, value in sorted(globals().items()) if key.startswith("test_") and callable(value)]
	for test in tests:
		test()
	print(f"{len(tests)} passed")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
