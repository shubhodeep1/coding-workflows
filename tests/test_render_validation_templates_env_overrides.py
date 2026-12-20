#!/usr/bin/env python3
"""env_overrides rendering tests for scripts/render_validation_templates.py (issue #10750).

Every validation family must deliver `.ai/validate.yml` env_overrides into
services.app.environment of the rendered docker-compose.test.yml, and the
renderer must refuse (not silently drop) overrides a family does not render.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest


# The renderer under test needs PyYAML, jinja2 and jsonschema. CI installs all
# three (`pip install ... pyyaml jsonschema jinja2 pytest` in ci.yml); the
# credential-free pre-push gate container has none of them. Skip per test (not
# at import time) so pytest still collects the tests and reports them as
# skipped instead of exiting 5, the same pattern as
# test_render_validation_templates_shell_quoting.py.
def _require_render_deps():
	"""Skip (per test) when the renderer's runtime dependencies are not installed."""
	pytest.importorskip("jsonschema", reason="jsonschema is required to run the renderer CLI")
	pytest.importorskip("jinja2", reason="jinja2 is required to render templates")
	yaml_module = pytest.importorskip("yaml", reason="PyYAML is required to run the renderer CLI")
	# Reduced checkouts (the pre-push gate container) can lack the template tree;
	# skip there instead of failing with FileNotFoundError. CI has the tree.
	if not (TEMPLATES_ROOT / "_shared").is_dir():
		pytest.skip(f"validation-harness templates not present at {TEMPLATES_ROOT}")
	return yaml_module


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "render_validation_templates.py"
SCHEMA_PATH = REPO_ROOT / "scripts" / "templates" / "slot_manifest.schema.json"
TEMPLATES_ROOT = REPO_ROOT / "workflow-templates" / "validation-harness"

SAMPLE_OVERRIDES = {
	"VALIDATION_OVERRIDE_PLAIN": "1",
	"VALIDATION_OVERRIDE_BLANK": "",
	"VALIDATION_OVERRIDE_SPECIAL": 'a"b\\c $HOME ${X}\nnext',
}


def _write_yaml(path: Path, payload: dict) -> None:
	yaml = _require_render_deps()
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")


def _manifest_payload(manifest_type: str) -> dict:
	payload = {
		"type": manifest_type,
		"entry": "app.py",
		"port": 8000,
		"slots": {
			"project_name": "demo-project",
			"canary_tools": ["curl", "jq", "python3"],
			"tap_plan": 2,
		},
	}
	if manifest_type == "python-mongo-repo-checks":
		payload["custom_tests"] = ["python3 tests/test_render_validation_templates.py"]
	if manifest_type == "node-runtime":
		payload["entry"] = "package.json"
		payload["custom_tests"] = ["npm test"]
		payload["skip_tests"] = []
		payload["slots"]["canary_tools"] = ["bash", "node", "npm", "npx", "jq"]
	if manifest_type == "node-hardhat-solidity":
		payload["entry"] = "hardhat.config.ts"
		payload["slots"]["canary_tools"] = ["node", "npm", "npx", "forge"]
	return payload


def _run_renderer(
	manifest_path: Path,
	output_root: Path,
	*,
	schema_path: Path = SCHEMA_PATH,
	templates_root: Path = TEMPLATES_ROOT,
) -> subprocess.CompletedProcess[str]:
	env = os.environ.copy()
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	return subprocess.run(
		[
			"python3",
			str(SCRIPT_PATH),
			"--manifest",
			str(manifest_path),
			"--schema",
			str(schema_path),
			"--templates-root",
			str(templates_root),
			"--output-root",
			str(output_root),
		],
		text=True,
		capture_output=True,
		env=env,
	)


def _directory_file_map(root: Path) -> dict[str, str]:
	return {
		path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
		for path in sorted(root.rglob("*"))
		if path.is_file()
	}


def _registry_families() -> list[str]:
	spec = importlib.util.spec_from_file_location("render_validation_templates_env_overrides_mod", SCRIPT_PATH)
	assert spec is not None and spec.loader is not None
	module = importlib.util.module_from_spec(spec)
	# @dataclass resolves string annotations through sys.modules[cls.__module__].
	sys.modules[spec.name] = module
	spec.loader.exec_module(module)
	return sorted(module.FAMILY_REGISTRY.keys())


def _app_environment(output_root: Path) -> dict:
	yaml = _require_render_deps()
	compose = yaml.safe_load((output_root / "docker-compose.test.yml").read_text(encoding="utf-8"))
	environment = compose["services"]["app"].get("environment")
	assert isinstance(environment, dict), f"app environment is not a mapping: {environment!r}"
	return environment


def test_every_registry_family_renders_env_overrides_into_app_environment() -> None:
	_require_render_deps()
	families = _registry_families()
	template_dirs = sorted(
		path.name for path in TEMPLATES_ROOT.iterdir() if path.is_dir() and path.name != "_shared"
	)
	assert families == template_dirs, f"FAMILY_REGISTRY {families} != template dirs {template_dirs}"
	for family in families:
		with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
			temp_root = Path(td)
			manifest_path = temp_root / "validate.yml"
			output_root = temp_root / "out"
			payload = _manifest_payload(family)
			family_overrides = dict(SAMPLE_OVERRIDES)
			if family == "python-mongo-repo-checks":
				# This family writes overrides byte-exact into validate.env and refuses
				# line breaks there (issue #10793).
				family_overrides["VALIDATION_OVERRIDE_SPECIAL"] = family_overrides[
					"VALIDATION_OVERRIDE_SPECIAL"
				].replace("\n", " ")
			payload["env_overrides"] = family_overrides
			_write_yaml(manifest_path, payload)

			result = _run_renderer(manifest_path, output_root)
			assert result.returncode == 0, f"{family}: renderer failed: {result.stderr}"
			environment = _app_environment(output_root)
			for key, value in family_overrides.items():
				assert key in environment, f"{family}: {key} missing from app environment"
				assert environment[key] == value.replace("$", "$$"), (
					f"{family}: {key} rendered as {environment[key]!r}"
				)


def test_builtin_key_override_replaces_default_without_duplicate() -> None:
	_require_render_deps()
	cases = {
		"python-mongo-repo-checks": {
			"MONGO_URL": "mongodb://override-host:27017/agent_db_test",
			"APP_SERVICE": "worker",
		},
		"python-mongo-flask": {
			"MONGO_URL": "mongodb://override-host:27017/agent_db_test",
		},
	}
	for family, overrides in cases.items():
		with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
			temp_root = Path(td)
			manifest_path = temp_root / "validate.yml"
			output_root = temp_root / "out"
			payload = _manifest_payload(family)
			payload["env_overrides"] = dict(overrides)
			_write_yaml(manifest_path, payload)

			result = _run_renderer(manifest_path, output_root)
			assert result.returncode == 0, f"{family}: renderer failed: {result.stderr}"
			compose_text = (output_root / "docker-compose.test.yml").read_text(encoding="utf-8")
			for key, value in overrides.items():
				lines = [line for line in compose_text.splitlines() if line.strip().startswith(f"{key}:")]
				assert len(lines) == 1, f"{family}: expected one {key} line, got {lines}"
				assert "${" + key + ":-" not in compose_text, f"{family}: built-in {key} default still rendered"
				assert _app_environment(output_root)[key] == value
			if family == "python-mongo-repo-checks":
				# The driver keeps targeting the rendered `app` service (issue #10793).
				env_text = (output_root / "validate.env").read_text(encoding="utf-8")
				assert _parse_validate_env(env_text)["APP_SERVICE"] == "app"
				assert [line for line in env_text.splitlines() if line.startswith("APP_SERVICE=")] == [
					'APP_SERVICE="app"'
				]


def test_renderer_refuses_env_overrides_family_does_not_render() -> None:
	_require_render_deps()
	secret_value = "super-secret-override-value"
	with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
		temp_root = Path(td)
		templates_copy = temp_root / "templates"
		shutil.copytree(TEMPLATES_ROOT, templates_copy)
		# A family compose template with no env_overrides handling at all.
		(templates_copy / "python-repo-checks" / "docker-compose.test.yml.j2").write_text(
			"services:\n"
			"  app:\n"
			"    init: true\n"
			"    build:\n"
			"      context: ..\n"
			"      dockerfile: {{ output_root_name }}/Dockerfile.app\n"
			"    working_dir: /workspace\n"
			'    command: ["/bin/sh", "-c", "sleep infinity"]\n',
			encoding="utf-8",
		)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		payload = _manifest_payload("python-repo-checks")
		payload["env_overrides"] = {"DRY_RUN_FLAG": secret_value}
		_write_yaml(manifest_path, payload)

		result = _run_renderer(manifest_path, output_root, templates_root=templates_copy)
		assert result.returncode == 1, result.stdout + result.stderr
		assert "env_overrides" in result.stderr, result.stderr
		assert "DRY_RUN_FLAG" in result.stderr, result.stderr
		assert secret_value not in result.stderr
		assert secret_value not in result.stdout
		assert not output_root.exists() or not any(path.is_file() for path in output_root.rglob("*")), (
			"refused render must not write output files"
		)


def test_renderer_rejects_unsafe_env_override_keys_even_with_permissive_schema() -> None:
	_require_render_deps()
	with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
		temp_root = Path(td)
		schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
		schema["properties"]["env_overrides"] = {"type": "object"}
		permissive_schema = temp_root / "schema.json"
		permissive_schema.write_text(json.dumps(schema), encoding="utf-8")

		bad_cases = [
			({"A: x\n    privileged: true": "v"}, "env_overrides"),
			({"VALID_KEY": 1}, "/env_overrides/VALID_KEY"),
		]
		for index, (overrides, expected) in enumerate(bad_cases):
			manifest_path = temp_root / f"validate-{index}.yml"
			output_root = temp_root / f"out-{index}"
			payload = _manifest_payload("python-repo-checks")
			payload["env_overrides"] = overrides
			_write_yaml(manifest_path, payload)

			result = _run_renderer(manifest_path, output_root, schema_path=permissive_schema)
			assert result.returncode == 1, f"case {index}: {result.stdout}{result.stderr}"
			assert "Manifest safety check failed" in result.stderr, result.stderr
			assert expected in result.stderr, result.stderr
			assert "privileged" not in result.stderr
			assert not output_root.exists(), f"case {index}: output written"


def test_empty_env_overrides_output_matches_no_overrides() -> None:
	_require_render_deps()
	for family in _registry_families():
		with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
			temp_root = Path(td)
			plain_manifest = temp_root / "plain.yml"
			empty_manifest = temp_root / "empty.yml"
			payload = _manifest_payload(family)
			_write_yaml(plain_manifest, payload)
			payload_empty = _manifest_payload(family)
			payload_empty["env_overrides"] = {}
			_write_yaml(empty_manifest, payload_empty)

			plain_out = temp_root / "plain" / "out"
			empty_out = temp_root / "empty" / "out"
			first = _run_renderer(plain_manifest, plain_out)
			second = _run_renderer(empty_manifest, empty_out)
			assert first.returncode == 0, f"{family}: {first.stderr}"
			assert second.returncode == 0, f"{family}: {second.stderr}"
			assert _directory_file_map(plain_out) == _directory_file_map(empty_out), family


def test_yaml_boolean_word_keys_are_not_falsely_refused() -> None:
	_require_render_deps()
	# Valid env var names that only YAML 1.1 reads as bool when unquoted; docker
	# compose (YAML 1.2 core schema) keeps them as strings.
	overrides = {"ON": "1", "no": "0", "Yes": "x", "off": "y", "Y": "", "n": "z"}
	for family in ("python-mongo-repo-checks", "python-mongo-flask", "python-repo-checks"):
		with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
			temp_root = Path(td)
			manifest_path = temp_root / "validate.yml"
			output_root = temp_root / "out"
			payload = _manifest_payload(family)
			payload["env_overrides"] = dict(overrides)
			_write_yaml(manifest_path, payload)

			result = _run_renderer(manifest_path, output_root)
			assert result.returncode == 0, f"{family}: renderer failed: {result.stderr}"
			assert (output_root / "docker-compose.test.yml").is_file(), family


def test_yaml12_bool_null_word_keys_are_refused() -> None:
	_require_render_deps()
	# Unquoted, these keys resolve to bool/null under docker compose's YAML 1.2
	# core schema, so the variable would not reach the container under its name.
	secret_value = "super-secret-bool-key-value"
	for family in ("python-mongo-repo-checks", "python-mongo-flask", "python-repo-checks"):
		for key in ("TRUE", "False", "null", "NULL"):
			with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
				temp_root = Path(td)
				manifest_path = temp_root / "validate.yml"
				output_root = temp_root / "out"
				payload = _manifest_payload(family)
				payload["env_overrides"] = {key: secret_value, "PLAIN_OK": "1"}
				_write_yaml(manifest_path, payload)

				result = _run_renderer(manifest_path, output_root)
				assert result.returncode == 1, f"{family}/{key}: {result.stdout}{result.stderr}"
				assert "env_overrides" in result.stderr, result.stderr
				assert key in result.stderr, result.stderr
				assert secret_value not in result.stderr
				assert secret_value not in result.stdout
				assert not output_root.exists(), f"{family}/{key}: output written"


def test_bool_null_word_key_error_also_names_other_missing_keys() -> None:
	_require_render_deps()
	secret_value = "super-secret-co-missing-value"
	with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
		temp_root = Path(td)
		templates_copy = temp_root / "templates"
		shutil.copytree(TEMPLATES_ROOT, templates_copy)
		compose_template = templates_copy / "python-repo-checks" / "docker-compose.test.yml.j2"
		original = compose_template.read_text(encoding="utf-8")
		loop_line = "{%- for key, value in env_overrides | dictsort %}"
		assert loop_line in original, "python-repo-checks compose template no longer has the override loop"
		# Drop one override so it is missing alongside the bool-word key.
		compose_template.write_text(
			original.replace(loop_line, "{%- for key, value in env_overrides | dictsort if key != 'DROP_ME' %}"),
			encoding="utf-8",
		)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		payload = _manifest_payload("python-repo-checks")
		payload["env_overrides"] = {"TRUE": secret_value, "DROP_ME": secret_value, "PLAIN_OK": "1"}
		_write_yaml(manifest_path, payload)

		result = _run_renderer(manifest_path, output_root, templates_root=templates_copy)
		assert result.returncode == 1, result.stdout + result.stderr
		assert "TRUE" in result.stderr, result.stderr
		assert "DROP_ME" in result.stderr, result.stderr
		assert "PLAIN_OK" not in result.stderr, result.stderr
		assert secret_value not in result.stderr
		assert secret_value not in result.stdout
		assert not output_root.exists(), "refused render must not write output files"


def test_renderer_rejects_control_characters_in_env_override_values() -> None:
	_require_render_deps()
	secret_prefix = "super-secret-ctrl-value"
	for index, bad_char in enumerate(("\x07", "\x00", "\x1b", "\x7f", "\x80", "\x85", "\x9b", "\x9f", "\u2028", "\u2029")):
		with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
			temp_root = Path(td)
			manifest_path = temp_root / "validate.yml"
			output_root = temp_root / "out"
			payload = _manifest_payload("python-repo-checks")
			payload["env_overrides"] = {"CTRL_VALUE": f"{secret_prefix}{bad_char}end", "TAB_OK": "a\tb"}
			_write_yaml(manifest_path, payload)

			result = _run_renderer(manifest_path, output_root)
			assert result.returncode == 1, f"case {index}: {result.stdout}{result.stderr}"
			assert "Manifest safety check failed" in result.stderr, result.stderr
			assert "/env_overrides/CTRL_VALUE contains control characters" in result.stderr, result.stderr
			assert secret_prefix not in result.stderr
			assert secret_prefix not in result.stdout
			assert not output_root.exists(), f"case {index}: output written"



def _validate_env_escaped(value: str) -> str:
	"""The node families' validate.env escaping (validate.env.j2 override loop)."""
	return (
		value.replace("\\", "\\\\")
		.replace('"', '\\"')
		.replace("$", "\\$")
		.replace("`", "\\`")
		.replace("\r", "\\r")
		.replace("\n", "\\n")
	)


def _parse_validate_env(text: str) -> dict[str, str]:
	"""Parse validate.env the way validate_driver.sh load_env_file does (last wins)."""
	assignments: dict[str, str] = {}
	for line in text.split("\n"):
		trimmed = line.rstrip("\r").lstrip()
		if not trimmed or trimmed.startswith("#"):
			continue
		key, sep, value = trimmed.partition("=")
		assert sep, f"unparseable validate.env line: {line!r}"
		if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
			value = value[1:-1]
		assignments[key] = value
	return assignments


def test_repo_checks_validate_env_carries_env_overrides() -> None:
	_require_render_deps()
	overrides = {
		"HEALTH_TIMEOUT_SECONDS": "600",
		"APP_URL": "http://app:8000/health",
		"VALIDATION_CUSTOM_KEY": 'a"b $HOME `x` c\\d',
	}
	with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		payload = _manifest_payload("python-mongo-repo-checks")
		payload["env_overrides"] = dict(overrides)
		_write_yaml(manifest_path, payload)

		result = _run_renderer(manifest_path, output_root)
		assert result.returncode == 0, f"renderer failed: {result.stderr}"
		env_text = (output_root / "validate.env").read_text(encoding="utf-8")
		assert "\n\n" not in env_text and not env_text.startswith("\n"), repr(env_text)
		parsed = _parse_validate_env(env_text)
		for key, value in overrides.items():
			lines = [line for line in env_text.splitlines() if line.startswith(f"{key}=")]
			assert len(lines) == 1, f"expected one {key} line, got {lines}"
			assert parsed[key] == value, f"{key} rendered as {parsed[key]!r}"
		assert 'HEALTH_TIMEOUT_SECONDS="120"' not in env_text
		assert 'APP_URL=""' not in env_text
		# Built-in keys that are not overridden keep their defaults.
		assert parsed["TAIL_LINES"] == "60"
		assert parsed["APP_SERVICE"] == "app"


def test_flask_port_override_drives_ports_healthcheck_and_app_url() -> None:
	yaml = _require_render_deps()
	cases = [
		{"FLASK_RUN_PORT": "9000"},
		{"APP_PORT": "9000"},
		{"FLASK_RUN_PORT": "9000", "APP_PORT": "9000"},
	]
	for index, overrides in enumerate(cases):
		with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
			temp_root = Path(td)
			manifest_path = temp_root / "validate.yml"
			output_root = temp_root / "out"
			payload = _manifest_payload("python-mongo-flask")
			payload["env_overrides"] = dict(overrides)
			_write_yaml(manifest_path, payload)

			result = _run_renderer(manifest_path, output_root)
			assert result.returncode == 0, f"case {index}: renderer failed: {result.stderr}"
			compose = yaml.safe_load((output_root / "docker-compose.test.yml").read_text(encoding="utf-8"))
			app = compose["services"]["app"]
			assert app["ports"] == ["9000:9000"], f"case {index}: {app['ports']!r}"
			healthcheck = " ".join(app["healthcheck"]["test"])
			assert "127.0.0.1:9000/health" in healthcheck, f"case {index}: {healthcheck}"
			assert "8000" not in healthcheck, f"case {index}: {healthcheck}"
			environment = app["environment"]
			assert environment["FLASK_RUN_PORT"] == "9000", f"case {index}"
			assert environment["APP_PORT"] == "9000", f"case {index}"
			assert environment["APP_URL"] == "http://127.0.0.1:9000/health", f"case {index}"
			# The host-side probes default APP_PORT to the same resolved port, so the
			# smoke and graceful-shutdown tests hit the published port.
			for script in ("11_http_smoke.sh", "30_graceful_shutdown.sh"):
				script_text = (output_root / "tests" / script).read_text(encoding="utf-8")
				assert "_default_app_port=9000\n" in script_text, f"case {index}: {script}"
				assert "_default_app_port=8000" not in script_text, f"case {index}: {script}"


def test_flask_rejects_invalid_or_conflicting_port_overrides() -> None:
	_require_render_deps()
	cases = [
		({"FLASK_RUN_PORT": "8000; id"}, ["FLASK_RUN_PORT"], "8000; id"),
		({"FLASK_RUN_PORT": "0"}, ["FLASK_RUN_PORT"], None),
		({"FLASK_RUN_PORT": "08000"}, ["FLASK_RUN_PORT"], "08000"),
		({"APP_PORT": "70000"}, ["APP_PORT"], "70000"),
		({"APP_PORT": "9\"1"}, ["APP_PORT"], '9"1'),
		({"FLASK_RUN_PORT": "9123", "APP_PORT": "9456"}, ["FLASK_RUN_PORT", "APP_PORT"], "9456"),
	]
	for index, (overrides, keys, secret) in enumerate(cases):
		with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
			temp_root = Path(td)
			manifest_path = temp_root / "validate.yml"
			output_root = temp_root / "out"
			payload = _manifest_payload("python-mongo-flask")
			payload["env_overrides"] = dict(overrides)
			_write_yaml(manifest_path, payload)

			result = _run_renderer(manifest_path, output_root)
			assert result.returncode == 1, f"case {index}: {result.stdout}{result.stderr}"
			assert "Manifest safety check failed" in result.stderr, result.stderr
			for key in keys:
				assert f"/env_overrides/{key}" in result.stderr, result.stderr
			if secret is not None:
				assert secret not in result.stderr
				assert secret not in result.stdout
			assert not output_root.exists(), f"case {index}: output written"


def test_renderer_refuses_env_overrides_missing_from_validate_env() -> None:
	_require_render_deps()
	secret_value = "super-secret-validate-env-value"
	with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
		temp_root = Path(td)
		templates_copy = temp_root / "templates"
		shutil.copytree(TEMPLATES_ROOT, templates_copy)
		env_template = templates_copy / "python-mongo-repo-checks" / "validate.env.j2"
		original = env_template.read_text(encoding="utf-8")
		loop_start = original.find("{% for key, value in env_overrides | dictsort")
		loop_end_tag = "{% endfor -%}"
		loop_end = original.find(loop_end_tag)
		assert loop_start != -1 and loop_end > loop_start, "validate.env.j2 no longer has the override loop"
		env_template.write_text(
			original[:loop_start] + original[loop_end + len(loop_end_tag):],
			encoding="utf-8",
		)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		payload = _manifest_payload("python-mongo-repo-checks")
		payload["env_overrides"] = {"DRY_RUN_FLAG": secret_value}
		_write_yaml(manifest_path, payload)

		result = _run_renderer(manifest_path, output_root, templates_root=templates_copy)
		assert result.returncode == 1, result.stdout + result.stderr
		assert "env_overrides" in result.stderr, result.stderr
		assert "validate.env" in result.stderr, result.stderr
		assert "DRY_RUN_FLAG" in result.stderr, result.stderr
		assert secret_value not in result.stderr
		assert secret_value not in result.stdout
		assert not output_root.exists() or not any(path.is_file() for path in output_root.rglob("*")), (
			"refused render must not write output files"
		)


def _load_renderer_module():
	spec = importlib.util.spec_from_file_location("render_validation_templates_env_overrides_unit_mod", SCRIPT_PATH)
	assert spec is not None and spec.loader is not None
	module = importlib.util.module_from_spec(spec)
	# @dataclass resolves string annotations through sys.modules[cls.__module__].
	sys.modules[spec.name] = module
	spec.loader.exec_module(module)
	return module


def test_flask_render_context_port_follows_port_override() -> None:
	module = _load_renderer_module()
	family = module.FAMILY_REGISTRY["python-mongo-flask"]
	base = {"type": "python-mongo-flask", "port": 8000, "slots": {}}
	assert module.build_render_context(dict(base), family)["port"] == 8000
	for overrides in ({"FLASK_RUN_PORT": "9000"}, {"APP_PORT": "9000"}):
		manifest = dict(base, env_overrides=dict(overrides))
		context = module.build_render_context(manifest, family)
		assert context["port"] == 9000 and context["manifest"]["port"] == 9000, overrides
		assert manifest["port"] == 8000, "caller manifest must keep its original port"
	repo_checks = module.FAMILY_REGISTRY["python-mongo-repo-checks"]
	other = dict(base, type="python-mongo-repo-checks", env_overrides={"APP_PORT": "9000"})
	assert module.build_render_context(other, repo_checks)["port"] == 8000


def test_validate_env_verifier_refuses_unparseable_line_and_missing_required_file() -> None:
	module = _load_renderer_module()
	family = module.FAMILY_REGISTRY["python-mongo-repo-checks"]
	secret_value = "super-secret-unparseable-line"
	env_file = module.RenderedFile(
		output_rel_path=Path("validate.env"),
		content=f'KEY="v"\n{secret_value}\n',
	)
	with pytest.raises(module.EnvOverridesNotRenderedError) as excinfo:
		module._verify_env_overrides_in_validate_env({"KEY": "v"}, family, [env_file])
	assert "line 2" in str(excinfo.value) and secret_value not in str(excinfo.value)
	with pytest.raises(module.EnvOverridesNotRenderedError) as excinfo:
		module._verify_env_overrides_in_validate_env(
			{"KEY": "v"}, family, [], {"app": {"env_file": ["validate.env"]}}
		)
	assert "validate.env" in str(excinfo.value)
	# A family whose compose names no validate.env (python-mongo-flask) is fine.
	module._verify_env_overrides_in_validate_env(
		{"KEY": "v"}, module.FAMILY_REGISTRY["python-mongo-flask"], [], {"app": {"environment": {"KEY": "v"}}}
	)
	# A nested config/validate.env is not the driver's root validate.env.
	module._verify_env_overrides_in_validate_env(
		{"KEY": "v"}, family, [], {"app": {"env_file": ["config/validate.env"]}}
	)
	with pytest.raises(module.EnvOverridesNotRenderedError):
		module._verify_env_overrides_in_validate_env(
			{"KEY": "v"}, family, [], {"app": {"env_file": [{"path": "./validate.env"}]}}
		)


def test_validate_env_verifier_refuses_driver_reserved_keys() -> None:
	module = _load_renderer_module()
	family = module.FAMILY_REGISTRY["python-mongo-repo-checks"]
	secret_value = "super-secret-reserved-key-value"
	for key in ("PATH", "DOCKER_HOST", "LD_PRELOAD", "UID", "SHELLOPTS"):
		env_file = module.RenderedFile(
			output_rel_path=Path("validate.env"),
			content=f'{key}="{secret_value}"\nOTHER="1"\n',
		)
		with pytest.raises(module.ManifestSafetyError) as excinfo:
			module._verify_env_overrides_in_validate_env({key: secret_value, "OTHER": "1"}, family, [env_file])
		message = str(excinfo.value)
		assert f"/env_overrides/{key}" in message and "OTHER" not in message, message
		assert secret_value not in message
	# Without a rendered validate.env the override stays container-only.
	module._verify_env_overrides_in_validate_env(
		{"PATH": secret_value}, module.FAMILY_REGISTRY["python-mongo-flask"], [], {"app": {}}
	)


def test_validate_env_verifier_reserved_set_covers_driver_paths_and_skips_env() -> None:
	module = _load_renderer_module()
	family = module.FAMILY_REGISTRY["python-mongo-repo-checks"]
	secret_value = "super-secret-driver-path-value"
	for key in ("TMPDIR", "COMPOSE_FILE", "TEST_DIR", "LOG_DIR", "COMPOSE_LOG", "LD_AUDIT", "value"):
		env_file = module.RenderedFile(
			output_rel_path=Path("validate.env"),
			content=f'{key}="{secret_value}"\n',
		)
		with pytest.raises(module.ManifestSafetyError) as excinfo:
			module._verify_env_overrides_in_validate_env({key: secret_value}, family, [env_file])
		assert f"/env_overrides/{key}" in str(excinfo.value) and secret_value not in str(excinfo.value)
	# ENV is not read by the non-interactive driver; it stays a plain override.
	env_file = module.RenderedFile(output_rel_path=Path("validate.env"), content='ENV="test"\n')
	module._verify_env_overrides_in_validate_env({"ENV": "test"}, family, [env_file])
	# An optional (required: false) env_file entry does not demand a rendered file.
	module._verify_env_overrides_in_validate_env(
		{"KEY": "v"}, family, [], {"app": {"env_file": [{"path": "validate.env", "required": False}]}}
	)


def test_validate_env_verifier_reserved_set_covers_python_and_git_hooks() -> None:
	module = _load_renderer_module()
	family = module.FAMILY_REGISTRY["python-mongo-repo-checks"]
	secret_value = "super-secret-python-git-value"
	keys = (
		"PYTHONHOME",
		"PYTHONUSERBASE",
		"GIT_DIR",
		"GIT_WORK_TREE",
		"GIT_EXEC_PATH",
		"GIT_CONFIG_GLOBAL",
		"GIT_CONFIG_NOSYSTEM",
		"GIT_CONFIG_COUNT",
		"GIT_CONFIG_KEY_0",
		"GIT_CONFIG_VALUE_0",
		"GIT_CONFIG_PARAMETERS",
	)
	for key in keys:
		env_file = module.RenderedFile(
			output_rel_path=Path("validate.env"),
			content=f'{key}="{secret_value}"\n',
		)
		with pytest.raises(module.ManifestSafetyError) as excinfo:
			module._verify_env_overrides_in_validate_env({key: secret_value}, family, [env_file])
		assert f"/env_overrides/{key}" in str(excinfo.value) and secret_value not in str(excinfo.value)
	# Ordinary Python settings stay plain overrides. PYTHONPATH adds no import path
	# beyond the repository root the driver's python3 already has first on sys.path.
	for key, value in (("PYTHONUNBUFFERED", "1"), ("PYTHONPATH", "/workspace/src")):
		env_file = module.RenderedFile(output_rel_path=Path("validate.env"), content=f'{key}="{value}"\n')
		module._verify_env_overrides_in_validate_env({key: value}, family, [env_file])


def test_validate_env_verifier_refuses_option_like_app_url() -> None:
	module = _load_renderer_module()
	family = module.FAMILY_REGISTRY["python-mongo-repo-checks"]
	env_file = module.RenderedFile(output_rel_path=Path("validate.env"), content='APP_URL="--version"\n')
	with pytest.raises(module.ManifestSafetyError) as excinfo:
		module._verify_env_overrides_in_validate_env({"APP_URL": "--version"}, family, [env_file])
	assert "/env_overrides/APP_URL" in str(excinfo.value) and "--version" not in str(excinfo.value)
	for value in ("", "http://app:8000/health"):
		env_file = module.RenderedFile(output_rel_path=Path("validate.env"), content=f'APP_URL="{value}"\n')
		module._verify_env_overrides_in_validate_env({"APP_URL": value}, family, [env_file])


def test_repo_checks_refuses_line_breaks_in_custom_and_skip_tests() -> None:
	module = _load_renderer_module()
	secret_value = "/tmp/super-secret-injected-path"
	for list_key in ("custom_tests", "skip_tests"):
		for brk in ("\n", "\r"):
			manifest = {"type": "python-mongo-repo-checks", list_key: ["ok", f"x{brk}PATH={secret_value}"]}
			with pytest.raises(module.ManifestSafetyError) as excinfo:
				module.enforce_validate_env_list_entries(manifest)
			message = str(excinfo.value)
			assert f"/{list_key}/1" in message and secret_value not in message, message
	# No env_overrides needed: the refusal does not depend on them.
	module.enforce_validate_env_list_entries({"type": "python-mongo-repo-checks", "custom_tests": ["a && b"]})
	# Other families escape or do not render these lines; they are unaffected.
	module.enforce_validate_env_list_entries({"type": "node-runtime", "custom_tests": ["a\nb"]})
	# An overridden CUSTOM_TESTS / SKIP_TESTS still refuses: the runner reads the
	# *_JSON list and would split a multi-line entry into separate checks.
	for list_key, override_key in (("custom_tests", "CUSTOM_TESTS"), ("skip_tests", "SKIP_TESTS")):
		with pytest.raises(module.ManifestSafetyError):
			module.enforce_validate_env_list_entries(
				{"type": "python-mongo-repo-checks", list_key: ["a\nb"], "env_overrides": {override_key: "a"}}
			)


def test_repo_checks_refuses_line_breaks_in_mongo_db_name_slot() -> None:
	module = _load_renderer_module()
	secret_value = "/tmp/super-secret-slot-injected-path"
	for brk in ("\n", "\r"):
		manifest = {"type": "python-mongo-repo-checks", "slots": {"mongo_db_name": f'x"{brk}PATH="{secret_value}'}}
		with pytest.raises(module.ManifestSafetyError) as excinfo:
			module.enforce_validate_env_list_entries(manifest)
		message = str(excinfo.value)
		assert "/slots/mongo_db_name" in message and secret_value not in message, message
	module.enforce_validate_env_list_entries({"type": "python-mongo-repo-checks", "slots": {"mongo_db_name": "app_db"}})
	# A MONGO_URL override drops the MONGO_URL line that would carry the slot.
	module.enforce_validate_env_list_entries(
		{
			"type": "python-mongo-repo-checks",
			"slots": {"mongo_db_name": "a\nb"},
			"env_overrides": {"MONGO_URL": "mongodb://mongo:27017/x"},
		}
	)
	# Other families are unaffected.
	module.enforce_validate_env_list_entries({"type": "python-mongo-flask", "slots": {"mongo_db_name": "a\nb"}})


def test_renderer_refuses_driver_reserved_keys_only_where_validate_env_is_rendered() -> None:
	_require_render_deps()
	secret_value = "/tmp/super-secret-reserved-path"
	for family, expected_rc in (("python-mongo-repo-checks", 1), ("python-mongo-flask", 0)):
		with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
			temp_root = Path(td)
			manifest_path = temp_root / "validate.yml"
			output_root = temp_root / "out"
			payload = _manifest_payload(family)
			payload["env_overrides"] = {"PATH": secret_value, "DOCKER_HOST": secret_value}
			_write_yaml(manifest_path, payload)

			result = _run_renderer(manifest_path, output_root)
			assert result.returncode == expected_rc, f"{family}: {result.stdout}{result.stderr}"
			if expected_rc == 1:
				assert "/env_overrides/DOCKER_HOST" in result.stderr, result.stderr
				assert "/env_overrides/PATH" in result.stderr, result.stderr
				assert secret_value not in result.stderr
				assert secret_value not in result.stdout
				assert not output_root.exists(), f"{family}: output written"


def _render_repo_checks(temp_root: Path, overrides: dict, family: str = "python-mongo-repo-checks"):
	manifest_path = temp_root / "validate.yml"
	output_root = temp_root / "out"
	payload = _manifest_payload(family)
	payload["env_overrides"] = dict(overrides)
	_write_yaml(manifest_path, payload)
	return _run_renderer(manifest_path, output_root), output_root


def test_repo_checks_alternate_name_overrides_suppress_generated_defaults() -> None:
	_require_render_deps()
	cases = [
		("HEALTH_TIMEOUT", "600", "HEALTH_TIMEOUT_SECONDS"),
		("HEALTH_POLL_INTERVAL", "5", "HEALTH_POLL_INTERVAL_SECONDS"),
		("CUSTOM_TESTS", "pytest -q", "CUSTOM_TESTS_JSON"),
		("SKIP_TESTS", "slow_check", "SKIP_TESTS_JSON"),
	]
	with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
		result, output_root = _render_repo_checks(Path(td), {"UNRELATED_KEY": "1"})
		assert result.returncode == 0, result.stderr
		baseline = _parse_validate_env((output_root / "validate.env").read_text(encoding="utf-8"))
		for _alt, _value, generated in cases:
			assert generated in baseline, f"{generated} default missing without an override"
	for alt_key, value, generated in cases:
		with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
			result, output_root = _render_repo_checks(Path(td), {alt_key: value})
			assert result.returncode == 0, f"{alt_key}: {result.stderr}"
			parsed = _parse_validate_env((output_root / "validate.env").read_text(encoding="utf-8"))
			assert generated not in parsed, f"{alt_key} override still renders the {generated} default"
			assert parsed[alt_key] == value, alt_key
			# The other generated defaults are unaffected.
			for _other_alt, _other_value, other_generated in cases:
				if other_generated != generated:
					assert other_generated in parsed, f"{alt_key}: {other_generated} wrongly dropped"


def _driver_load_env_file_source() -> str:
	driver_text = (REPO_ROOT / "scripts" / "validate_driver.sh").read_text(encoding="utf-8")
	start = driver_text.index("load_env_file()\n{")
	end = driver_text.index("\n}\n", start)
	return driver_text[start : end + 3]


def test_repo_checks_validate_env_values_round_trip_through_driver_parser() -> None:
	_require_render_deps()
	if shutil.which("bash") is None:
		pytest.skip("bash is required to run validate_driver.sh load_env_file")
	overrides = {
		"RT_DQUOTE": 'say "hi"',
		"RT_DOLLAR": "$HOME ${X} $(id)",
		"RT_BACKTICK": "`id`",
		"RT_BACKSLASH": "a\\b\\c",
		"RT_SQUOTE": "it's fine",
		"RT_TAB": "a\tb",
		"RT_EMPTY": "",
		"RT_JSON": '["pytest -q", "ruff check ."]',
		"RT_QUOTED_EDGES": '"edge"',
		"RT_SPACES": "  padded  ",
	}
	with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
		temp_root = Path(td)
		result, output_root = _render_repo_checks(temp_root, overrides)
		assert result.returncode == 0, result.stderr
		keys = sorted(overrides)
		script = (
			"set -euo pipefail\n"
			+ _driver_load_env_file_source()
			+ 'load_env_file "$1"\nshift\nfor k in "$@"; do printf \'%s\\0\' "${!k}"; done\n'
		)
		proc = subprocess.run(
			["bash", "-c", script, "bash", str(output_root / "validate.env"), *keys],
			capture_output=True,
			env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
		)
		assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
		values = proc.stdout.decode("utf-8").split("\0")[:-1]
		assert dict(zip(keys, values)) == overrides


def test_repo_checks_app_service_and_home_stay_container_only() -> None:
	_require_render_deps()
	overrides = {"APP_SERVICE": "worker", "HOME": "/tmp/apphome", "PLAIN_OK": "1"}
	with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
		result, output_root = _render_repo_checks(Path(td), overrides)
		assert result.returncode == 0, result.stderr
		env_text = (output_root / "validate.env").read_text(encoding="utf-8")
		parsed = _parse_validate_env(env_text)
		assert parsed["APP_SERVICE"] == "app"
		assert len([line for line in env_text.splitlines() if line.startswith("APP_SERVICE=")]) == 1
		assert "HOME" not in parsed
		assert parsed["PLAIN_OK"] == "1"
		environment = _app_environment(output_root)
		assert environment["APP_SERVICE"] == "worker"
		assert environment["HOME"] == "/tmp/apphome"


def test_repo_checks_refuses_values_validate_env_cannot_carry() -> None:
	_require_render_deps()
	secret = "super-secret-uncarryable"
	cases = [
		f"{secret}\nPATH=/tmp/x",
		f"{secret}\rmore",
		f"it's {secret} $HOME",
		f"{secret}\\",
	]
	for index, value in enumerate(cases):
		with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
			result, output_root = _render_repo_checks(Path(td), {"BAD_VALUE": value, "PLAIN_OK": "1"})
			assert result.returncode == 1, f"case {index}: {result.stdout}{result.stderr}"
			assert "Manifest safety check failed" in result.stderr, result.stderr
			assert "/env_overrides/BAD_VALUE" in result.stderr, result.stderr
			assert "PLAIN_OK" not in result.stderr, result.stderr
			assert secret not in result.stderr
			assert secret not in result.stdout
			assert not output_root.exists(), f"case {index}: output written"
		# python-mongo-flask renders no validate.env; the same value still renders.
		with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
			result, _output_root = _render_repo_checks(Path(td), {"BAD_VALUE": value}, family="python-mongo-flask")
			assert result.returncode == 0, f"flask case {index}: {result.stderr}"


def test_validate_env_literal_branches() -> None:
	module = _load_renderer_module()
	assert module.validate_env_literal('a"b $X `y` c\\d') == "'a\"b $X `y` c\\d'"
	assert module.validate_env_literal("") == "''"
	assert module.validate_env_literal("it's") == "\"it's\""
	for bad in ("it's $X", 'it\'s "q"', "it's \\ x", "ends\\", "a\nb", "a\rb"):
		with pytest.raises(module.ManifestSafetyError) as excinfo:
			module.validate_env_literal(bad)
		assert bad not in str(excinfo.value)
	# Container-only keys are not written to validate.env, so they are not refused.
	module.enforce_validate_env_override_values(
		{"type": "python-mongo-repo-checks", "env_overrides": {"HOME": "a\nb", "APP_SERVICE": "x\\"}}
	)
	# Other families keep their own escaping and are unaffected.
	module.enforce_validate_env_override_values({"type": "node-runtime", "env_overrides": {"K": "a\nb"}})


def test_node_validate_env_verifier_keeps_escaped_form() -> None:
	module = _load_renderer_module()
	family = module.FAMILY_REGISTRY["node-runtime"]
	value = 'a"b $X'
	escaped = module.RenderedFile(
		output_rel_path=Path("validate.env"), content=f'K="{_validate_env_escaped(value)}"\nAPP_SERVICE="w"\n'
	)
	module._verify_env_overrides_in_validate_env({"K": value, "APP_SERVICE": "w"}, family, [escaped])
	raw = module.RenderedFile(output_rel_path=Path("validate.env"), content=f"K='{value}'\n")
	with pytest.raises(module.EnvOverridesNotRenderedError):
		module._verify_env_overrides_in_validate_env({"K": value}, family, [raw])
	# The byte-exact family expects the exact value and skips container-only keys.
	repo_checks = module.FAMILY_REGISTRY["python-mongo-repo-checks"]
	module._verify_env_overrides_in_validate_env(
		{"K": value, "APP_SERVICE": "w", "HOME": "/h"},
		repo_checks,
		[module.RenderedFile(output_rel_path=Path("validate.env"), content=f"APP_SERVICE=\"app\"\nK='{value}'\n")],
	)
	with pytest.raises(module.EnvOverridesNotRenderedError):
		module._verify_env_overrides_in_validate_env({"K": value}, repo_checks, [escaped])


def test_byte_exact_verifier_refuses_leaked_container_only_and_shadowing_defaults() -> None:
	module = _load_renderer_module()
	repo_checks = module.FAMILY_REGISTRY["python-mongo-repo-checks"]

	def _file(content: str):
		return [module.RenderedFile(output_rel_path=Path("validate.env"), content=content)]

	# A stale template that writes container-only overrides into validate.env.
	for overrides, content in (
		({"HOME": "/h"}, 'APP_SERVICE="app"\nHOME=\'/h\'\n'),
		({"APP_SERVICE": "worker"}, "APP_SERVICE='worker'\n"),
	):
		with pytest.raises(module.EnvOverridesNotRenderedError) as excinfo:
			module._verify_env_overrides_in_validate_env(overrides, repo_checks, _file(content))
		assert "/h" not in str(excinfo.value) and "worker" not in str(excinfo.value)
	# A generated default still shadowing an alternate-name override.
	with pytest.raises(module.EnvOverridesNotRenderedError) as excinfo:
		module._verify_env_overrides_in_validate_env(
			{"HEALTH_TIMEOUT": "600"},
			repo_checks,
			_file("HEALTH_TIMEOUT_SECONDS=\"120\"\nHEALTH_TIMEOUT='600'\n"),
		)
	assert "HEALTH_TIMEOUT_SECONDS" in str(excinfo.value)
	# Both names overridden explicitly: the manifest chose the precedence.
	module._verify_env_overrides_in_validate_env(
		{"HEALTH_TIMEOUT": "600", "HEALTH_TIMEOUT_SECONDS": "30"},
		repo_checks,
		_file("HEALTH_TIMEOUT='600'\nHEALTH_TIMEOUT_SECONDS='30'\n"),
	)
	# Node families keep their own semantics.
	node = module.FAMILY_REGISTRY["node-runtime"]
	module._verify_env_overrides_in_validate_env(
		{"HEALTH_TIMEOUT": "600"}, node, _file('HEALTH_TIMEOUT_SECONDS="120"\nHEALTH_TIMEOUT="600"\n')
	)


def test_repo_checks_refuses_json_list_override_with_escaped_newline() -> None:
	module = _load_renderer_module()
	for key in ("CUSTOM_TESTS_JSON", "SKIP_TESTS_JSON"):
		bad = json.dumps(["secret-cmd one\nsecret-cmd two"])
		assert "\n" not in bad
		with pytest.raises(module.ManifestSafetyError) as excinfo:
			module.enforce_validate_env_override_values(
				{"type": "python-mongo-repo-checks", "env_overrides": {key: bad, "PLAIN_OK": "1"}}
			)
		assert f"/env_overrides/{key}" in str(excinfo.value)
		assert "secret-cmd" not in str(excinfo.value)
		assert "PLAIN_OK" not in str(excinfo.value)
		# Single-line entries, and values that are not JSON, keep rendering.
		module.enforce_validate_env_override_values(
			{"type": "python-mongo-repo-checks", "env_overrides": {key: '["pytest -q", "ruff check ."]'}}
		)
		module.enforce_validate_env_override_values(
			{"type": "python-mongo-repo-checks", "env_overrides": {key: "not json"}}
		)
		# Other families are unaffected.
		module.enforce_validate_env_override_values({"type": "node-runtime", "env_overrides": {key: bad}})


def test_repo_checks_refuses_decoded_nul_deep_json_and_missing_app_service() -> None:
	module = _load_renderer_module()
	for key in ("CUSTOM_TESTS_JSON", "SKIP_TESTS_JSON"):
		for bad in (json.dumps(["secret-cmd one\u0000secret-cmd two"]), "[" * 100000 + "]" * 100000):
			assert "\x00" not in bad
			with pytest.raises(module.ManifestSafetyError) as excinfo:
				module.enforce_validate_env_override_values(
					{"type": "python-mongo-repo-checks", "env_overrides": {key: bad, "PLAIN_OK": "1"}}
				)
			message = str(excinfo.value)
			assert f"/env_overrides/{key}" in message and "PLAIN_OK" not in message
			assert "secret-cmd" not in message
	# A decoded object, or a list with a non-string entry, is not the list of strings
	# custom_tests / skip_tests holds; the message names nesting depth and shape.
	for key in ("CUSTOM_TESTS_JSON", "SKIP_TESTS_JSON"):
		for bad in (
			'{"secret-cmd one": 1}',
			'["pytest -q", ["secret-cmd two"]]',
			'["pytest -q", 1]',
			'"secret-cmd three"',
			"1",
			"true",
			"null",
		):
			with pytest.raises(module.ManifestSafetyError) as excinfo:
				module.enforce_validate_env_override_values(
					{"type": "python-mongo-repo-checks", "env_overrides": {key: bad, "PLAIN_OK": "1"}}
				)
			message = str(excinfo.value)
			assert f"/env_overrides/{key}" in message and "PLAIN_OK" not in message
			assert "secret-cmd" not in message
			assert "list of strings" in message and "nested too deeply" in message
	# An APP_SERVICE override with no APP_SERVICE assignment in validate.env lets an
	# inherited APP_SERVICE reach the driver; the verifier requires APP_SERVICE="app".
	repo_checks = module.FAMILY_REGISTRY["python-mongo-repo-checks"]
	with pytest.raises(module.EnvOverridesNotRenderedError) as excinfo:
		module._verify_env_overrides_in_validate_env(
			{"APP_SERVICE": "worker", "K": "v"},
			repo_checks,
			[module.RenderedFile(output_rel_path=Path("validate.env"), content="K='v'\n")],
		)
	assert "APP_SERVICE" in str(excinfo.value) and "worker" not in str(excinfo.value)


def _render_repo_checks_lists(temp_root: Path, custom_tests: list, skip_tests: list, overrides: dict):
	manifest_path = temp_root / "validate.yml"
	output_root = temp_root / "out"
	payload = _manifest_payload("python-mongo-repo-checks")
	payload["custom_tests"] = list(custom_tests)
	payload["skip_tests"] = list(skip_tests)
	if overrides:
		payload["env_overrides"] = dict(overrides)
	_write_yaml(manifest_path, payload)
	return _run_renderer(manifest_path, output_root), output_root


def test_repo_checks_plain_list_defaults_round_trip_through_driver_parser() -> None:
	# The generated plain CUSTOM_TESTS / SKIP_TESTS defaults must read back
	# byte-exact through load_env_file: the runner runs the plain value as-is
	# when the *_JSON value is empty (issue #10871).
	_require_render_deps()
	if shutil.which("bash") is None:
		pytest.skip("bash is required to run validate_driver.sh load_env_file")
	cases = [
		(
			['echo "hi"', "printf a\\b", "echo $HOME ${X}", "echo `id`"],
			['say "hi"', "$SKIP_ME"],
		),
		(["echo it's", "true"], ["it's"]),
	]
	for index, (custom_tests, skip_tests) in enumerate(cases):
		with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
			result, output_root = _render_repo_checks_lists(Path(td), custom_tests, skip_tests, {})
			assert result.returncode == 0, f"case {index}: {result.stderr}"
			script = (
				"set -euo pipefail\n"
				+ _driver_load_env_file_source()
				+ 'load_env_file "$1"\nprintf \'%s\\0%s\\0\' "${CUSTOM_TESTS}" "${SKIP_TESTS}"\n'
			)
			proc = subprocess.run(
				["bash", "-c", script, "bash", str(output_root / "validate.env")],
				capture_output=True,
				env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
			)
			assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
			values = proc.stdout.decode("utf-8").split("\0")[:-1]
			assert values == [" && ".join(custom_tests), " ".join(skip_tests)], f"case {index}: {values!r}"


def test_repo_checks_refuses_uncarriable_plain_default_when_json_override_empty() -> None:
	_require_render_deps()
	secret = "SECRETISH_PLAIN_DEFAULT"
	uncarriable = f"sh -c 'echo \"${secret}\"'"
	cases = [
		("custom_tests", "CUSTOM_TESTS", "CUSTOM_TESTS_JSON"),
		("skip_tests", "SKIP_TESTS", "SKIP_TESTS_JSON"),
	]
	for list_key, plain_key, json_key in cases:
		custom_tests = [uncarriable] if list_key == "custom_tests" else ["pytest -q"]
		skip_tests = [uncarriable] if list_key == "skip_tests" else []
		# An empty *_JSON override makes the runner read the plain default: refuse.
		with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
			result, output_root = _render_repo_checks_lists(Path(td), custom_tests, skip_tests, {json_key: ""})
			assert result.returncode == 1, f"{list_key}: {result.stdout}{result.stderr}"
			assert "Manifest safety check failed" in result.stderr, result.stderr
			assert f"/{list_key}" in result.stderr, result.stderr
			assert f"/env_overrides/{json_key}" in result.stderr, result.stderr
			assert secret not in result.stderr
			assert secret not in result.stdout
			assert not output_root.exists(), f"{list_key}: output written"
		# Without the override the JSON default wins, so the render succeeds and the
		# unused plain default is written empty instead of altered.
		with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
			result, output_root = _render_repo_checks_lists(Path(td), custom_tests, skip_tests, {})
			assert result.returncode == 0, f"{list_key}: {result.stderr}"
			parsed = _parse_validate_env((output_root / "validate.env").read_text(encoding="utf-8"))
			assert parsed[plain_key] == "", f"{list_key}: {parsed[plain_key]!r}"
			assert secret not in parsed[plain_key]
		# An explicit plain override replaces the generated default: no refusal.
		with tempfile.TemporaryDirectory(prefix="render-env-overrides-") as td:
			result, _output_root = _render_repo_checks_lists(
				Path(td), custom_tests, skip_tests, {json_key: "", plain_key: "pytest -q"}
			)
			assert result.returncode == 0, f"{list_key}: {result.stderr}"


def test_validate_env_plain_default_branches() -> None:
	module = _load_renderer_module()
	assert module.validate_env_plain_default('echo "x" $Y `z` a\\b') == "'echo \"x\" $Y `z` a\\b'"
	assert module.validate_env_plain_default("") == "''"
	assert module.validate_env_plain_default("echo it's") == "\"echo it's\""
	for bad in ("it's $X", 'it\'s "q"', "it's \\ x", "ends\\", "a\nb", "a\rb"):
		assert module.validate_env_plain_default(bad) == "''"
	assert module.VALIDATE_ENV_PLAIN_LIST_DEFAULTS == (
		("CUSTOM_TESTS", "CUSTOM_TESTS_JSON", "custom_tests", " && "),
		("SKIP_TESTS", "SKIP_TESTS_JSON", "skip_tests", " "),
	)
	# The refusal only applies when the *_JSON override is empty and the plain key
	# is not overridden; the error names pointers, never the value.
	with pytest.raises(module.ManifestSafetyError) as excinfo:
		module.enforce_validate_env_override_values(
			{
				"type": "python-mongo-repo-checks",
				"custom_tests": ["it's $SECRETISH"],
				"env_overrides": {"CUSTOM_TESTS_JSON": ""},
			}
		)
	assert "/custom_tests" in str(excinfo.value)
	assert "SECRETISH" not in str(excinfo.value)
	module.enforce_validate_env_override_values(
		{
			"type": "python-mongo-repo-checks",
			"custom_tests": ["it's $SECRETISH"],
			"env_overrides": {"CUSTOM_TESTS_JSON": "", "CUSTOM_TESTS": "pytest -q"},
		}
	)
	module.enforce_validate_env_override_values(
		{
			"type": "python-mongo-repo-checks",
			"custom_tests": ["it's $SECRETISH"],
			"env_overrides": {"UNRELATED": "1"},
		}
	)


def main() -> int:
	tests = [func for name, func in sorted(globals().items()) if name.startswith("test_")]
	failures = 0
	for func in tests:
		name = func.__name__
		try:
			func()
			print(f"PASS {name}")
		except pytest.skip.Exception as exc:
			print(f"SKIP {name}: {exc}")
		except AssertionError as exc:
			failures += 1
			print(f"FAIL {name}: {exc}")
		except Exception as exc:  # pragma: no cover
			failures += 1
			print(f"ERROR {name}: {type(exc).__name__}: {exc}")
	return 1 if failures else 0


if __name__ == "__main__":
	raise SystemExit(main())
