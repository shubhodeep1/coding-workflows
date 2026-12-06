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
			payload["env_overrides"] = dict(SAMPLE_OVERRIDES)
			_write_yaml(manifest_path, payload)

			result = _run_renderer(manifest_path, output_root)
			assert result.returncode == 0, f"{family}: renderer failed: {result.stderr}"
			environment = _app_environment(output_root)
			for key, value in SAMPLE_OVERRIDES.items():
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
