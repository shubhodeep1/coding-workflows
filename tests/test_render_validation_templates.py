#!/usr/bin/env python3
"""Unit tests for scripts/render_validation_templates.py."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "render_validation_templates.py"
SCHEMA_PATH = REPO_ROOT / "scripts" / "templates" / "slot_manifest.schema.json"
TEMPLATES_ROOT = REPO_ROOT / "workflow-templates" / "validation-harness"


def _write_yaml(path: Path, payload: dict) -> None:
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
		payload["custom_tests"] = [
			"python3 tests/test_render_validation_templates.py",
			"python3 tests/test_validation_selftest_runner.py",
		]
	if manifest_type == "node-runtime":
		payload["entry"] = "package.json"
		payload["custom_tests"] = [
			"npm test",
			"npm run lint --if-present",
		]
		payload["skip_tests"] = []
		payload["slots"]["canary_tools"] = ["bash", "node", "npm", "npx", "jq"]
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


def _run_family_marker(script: Path) -> subprocess.CompletedProcess[str]:
	# Execute the rendered marker script and let callers assert on its TAP
	# output rather than its source text, so the check holds whether the
	# template uses `echo` or `printf` (issue #6843, PR #6569 CI failure).
	return subprocess.run(
		["bash", str(script)],
		cwd=str(script.parent),
		text=True,
		capture_output=True,
		timeout=60,
		env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
	)


def _snapshot_directory(root: Path) -> tuple[list[str], str]:
	files = sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file())
	hasher = hashlib.sha256()
	for rel in files:
		payload = (root / rel).read_bytes()
		hasher.update(rel.encode("utf-8"))
		hasher.update(b"\0")
		hasher.update(payload)
		hasher.update(b"\0")
	return files, hasher.hexdigest()


def _directory_file_map(root: Path) -> dict[str, str]:
	return {
		path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
		for path in sorted(root.rglob("*"))
		if path.is_file()
	}


def test_renderer_happy_path_creates_expected_files() -> None:
	with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		_write_yaml(manifest_path, _manifest_payload("python-mongo-flask"))

		result = _run_renderer(manifest_path, output_root)
		assert result.returncode == 0, f"renderer failed: {result.stderr}"
		assert "Rendered" in result.stdout

		expected_files = [
			"Dockerfile.app",
			"Dockerfile.app.dockerignore",
			"_lib/tap_helpers.sh",
			"docker-compose.test.yml",
			"tests/00_canary.sh",
			"tests/10_family_marker.sh",
			"tests/11_http_smoke.sh",
			"tests/20_import_audit.sh",
			"tests/30_graceful_shutdown.sh",
			"tests/90_tap_report.sh",
			"tests/_lib/graceful_shutdown.py",
			"tests/_lib/http_smoke.py",
			"tests/_lib/import_audit.py",
		]
		files, _ = _snapshot_directory(output_root)
		assert files == expected_files

		canary_text = (output_root / "tests" / "00_canary.sh").read_text(encoding="utf-8")
		assert "CANARY_TOOLS=(" in canary_text
		assert "'curl'" in canary_text
		assert "'jq'" in canary_text
		assert "'python3'" in canary_text
		assert "tap_not_ok" in canary_text

		compose_text = (output_root / "docker-compose.test.yml").read_text(encoding="utf-8")
		assert compose_text.count("init: true") == 2
		assert "/bin/sh -c" in compose_text
		assert "TEST_HOST_HEADER" in compose_text

		http_smoke_text = (output_root / "tests" / "11_http_smoke.sh").read_text(encoding="utf-8")
		assert "--host-header" in http_smoke_text
		assert "TEST_HOST_HEADER" in http_smoke_text

		marker = _run_family_marker(output_root / "tests" / "10_family_marker.sh")
		assert marker.returncode == 0, f"family marker failed rc={marker.returncode}: {marker.stderr}"
		assert "1..1" in marker.stdout.splitlines(), marker.stdout
		assert "ok 1 - python-mongo-flask family for demo-project" in marker.stdout.splitlines(), marker.stdout

		lint_result = subprocess.run(
			["python3", str(REPO_ROOT / "scripts" / "validation_lint.py"), str(output_root)],
			text=True,
			capture_output=True,
			env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
		)
		assert lint_result.returncode == 0, f"lint failed: {lint_result.stdout}\n{lint_result.stderr}"


def test_renderer_canary_tools_escaped_for_shell_safety() -> None:
	with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		payload = _manifest_payload("python-mongo-flask")
		payload["slots"]["canary_tools"] = ["tool$(echo pwn)", "tool'quote"]
		_write_yaml(manifest_path, payload)

		result = _run_renderer(manifest_path, output_root)
		# Shell-active canary tool names are rejected before rendering
		# (enforce_shell_safe_manifest) rather than rendered quoted; the inline
		# CANARY_TOOLS default in the node/python-mongo-repo-checks canaries
		# must stay a literal word list for validation_lint.py.
		assert result.returncode != 0
		assert "Manifest safety check failed: /slots/canary_tools/0" in result.stderr
		assert "pwn" not in result.stderr
		assert not (output_root / "tests" / "00_canary.sh").exists()


def test_renderer_rejects_invalid_string_port() -> None:
	with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		payload = _manifest_payload("python-mongo-flask")
		payload["port"] = "99999"
		_write_yaml(manifest_path, payload)

		result = _run_renderer(manifest_path, output_root)
		assert result.returncode != 0
		assert "Manifest validation failed" in result.stderr
		assert "port" in result.stderr


def test_renderer_reports_output_root_creation_error_cleanly() -> None:
	with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		_write_yaml(manifest_path, _manifest_payload("python-mongo-flask"))
		output_root.write_text("not-a-directory", encoding="utf-8")

		result = _run_renderer(manifest_path, output_root)
		assert result.returncode != 0
		assert "ERROR: Failed creating output root" in result.stderr


def test_renderer_reports_parent_dir_creation_error_cleanly() -> None:
	with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		_write_yaml(manifest_path, _manifest_payload("python-mongo-flask"))
		(output_root / "tests").parent.mkdir(parents=True, exist_ok=True)
		(output_root / "tests").write_text("not-a-directory", encoding="utf-8")

		result = _run_renderer(manifest_path, output_root)
		assert result.returncode != 0
		assert "ERROR: Failed creating parent directory" in result.stderr


def test_renderer_rejects_oversized_manifest_and_schema_inputs() -> None:
	with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		schema_path = temp_root / "schema.json"
		output_root = temp_root / "out"

		manifest_payload = _manifest_payload("python-mongo-flask")
		manifest_payload["slots"]["project_name"] = "x" * (2 * 1024 * 1024)
		_write_yaml(manifest_path, manifest_payload)
		schema_path.write_text(SCHEMA_PATH.read_text(encoding="utf-8"), encoding="utf-8")

		manifest_result = _run_renderer(manifest_path, output_root, schema_path=schema_path)
		assert manifest_result.returncode != 0
		assert "Manifest file" in manifest_result.stderr
		assert "is too large" in manifest_result.stderr

		_write_yaml(manifest_path, _manifest_payload("python-mongo-flask"))
		large_schema_payload = {"blob": "x" * (2 * 1024 * 1024)}
		schema_path.write_text(json.dumps(large_schema_payload), encoding="utf-8")

		schema_result = _run_renderer(manifest_path, output_root, schema_path=schema_path)
		assert schema_result.returncode != 0
		assert "Schema file" in schema_result.stderr
		assert "is too large" in schema_result.stderr


def test_renderer_json_pointer_escapes_special_characters() -> None:
	with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		payload = _manifest_payload("python-mongo-flask")
		payload["slots"] = {
			"project_name": "demo-project",
			"canary_tools": ["curl"],
			"bad/key~name": {},
		}
		_write_yaml(manifest_path, payload)

		result = _run_renderer(manifest_path, output_root)
		assert result.returncode != 0
		assert "Manifest validation failed" in result.stderr
		assert "bad~1key~0name" in result.stderr


def test_renderer_fails_invalid_schema_with_actionable_error() -> None:
	with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		payload = _manifest_payload("python-mongo-flask")
		del payload["slots"]["project_name"]
		_write_yaml(manifest_path, payload)

		result = _run_renderer(manifest_path, output_root)
		assert result.returncode != 0
		assert "Manifest validation failed" in result.stderr
		assert "slots" in result.stderr
		assert "project_name" in result.stderr


def test_renderer_fails_unknown_family_type() -> None:
	with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		_write_yaml(manifest_path, _manifest_payload("unknown-family"))

		result = _run_renderer(manifest_path, output_root)
		assert result.returncode != 0
		assert "Manifest validation failed" not in result.stderr
		assert "Unknown manifest type" in result.stderr
		assert "node-runtime" in result.stderr
		assert "python-mongo-repo-checks" in result.stderr


def test_renderer_family_dispatch_routing() -> None:
	with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		_write_yaml(manifest_path, _manifest_payload("node-hardhat-solidity"))

		result = _run_renderer(manifest_path, output_root)
		assert result.returncode == 0, f"renderer failed: {result.stderr}"
		expected_files = [
			output_root / "Dockerfile.app",
			output_root / "docker-compose.test.yml",
			output_root / "validate.env",
			output_root / "_lib" / "graceful_shutdown.sh",
			output_root / "_lib" / "tap_helpers.sh",
			output_root / "tests" / "00_canary.sh",
			output_root / "tests" / "10_family_marker.sh",
			output_root / "tests" / "20_import_audit.sh",
			output_root / "tests" / "25_rpc_probe.sh",
			output_root / "tests" / "30_hardhat_test.sh",
			output_root / "tests" / "90_tap_report.sh",
			output_root / "tests" / "_lib" / "import_audit.py",
		]
		for expected in expected_files:
			assert expected.exists(), f"missing rendered file: {expected}"

		dockerfile_text = (output_root / "Dockerfile.app").read_text(encoding="utf-8")
		assert "ENV PATH=/root/.foundry/bin:${PATH}" in dockerfile_text

		env_text = (output_root / "validate.env").read_text(encoding="utf-8")
		for line in env_text.splitlines():
			if not line.strip() or line.startswith("#"):
				continue
			assert '="' in line and line.endswith('"'), f"validate.env value must be double-quoted: {line}"

		rpc_probe_text = (output_root / "tests" / "25_rpc_probe.sh").read_text(encoding="utf-8")
		assert 'type == "object"' in rpc_probe_text
		assert 'has("result") and (.result != null) and (.result | type == "string") and (.result | length > 0)' in rpc_probe_text

		import_audit_runner_text = (output_root / "tests" / "20_import_audit.sh").read_text(encoding="utf-8")
		import_audit_lib_text = (output_root / "tests" / "_lib" / "import_audit.py").read_text(encoding="utf-8")
		assert "python3" in import_audit_runner_text
		assert "_lib/import_audit.py" in import_audit_runner_text
		assert "subprocess.run" in import_audit_lib_text
		assert "sys.executable" in import_audit_lib_text
		assert "importlib.import_module" in import_audit_lib_text

		compose_text = (output_root / "docker-compose.test.yml").read_text(encoding="utf-8")
		assert "dockerfile: out/Dockerfile.app" in compose_text

		hardhat_test_text = (output_root / "tests" / "30_hardhat_test.sh").read_text(encoding="utf-8")
		assert '. "${ROOT_DIR}/_lib/graceful_shutdown.sh"' in hardhat_test_text
		assert "npx hardhat test --network localhost" in hardhat_test_text

		marker = _run_family_marker(output_root / "tests" / "10_family_marker.sh")
		assert marker.returncode == 0, f"family marker failed rc={marker.returncode}: {marker.stderr}"
		assert "1..1" in marker.stdout.splitlines(), marker.stdout
		assert "ok 1 - node-hardhat-solidity family for demo-project" in marker.stdout.splitlines(), marker.stdout
		assert not (output_root / "tests" / "10_http_smoke.sh").exists()

		lint_result = subprocess.run(
			["python3", str(REPO_ROOT / "scripts" / "validation_lint.py"), str(output_root)],
			text=True,
			capture_output=True,
			env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
		)
		assert lint_result.returncode == 0, f"lint failed: {lint_result.stdout}\n{lint_result.stderr}"


def test_renderer_node_runtime_family_dispatch_routing() -> None:
	with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		_write_yaml(manifest_path, _manifest_payload("node-runtime"))

		result = _run_renderer(manifest_path, output_root)
		assert result.returncode == 0, f"renderer failed: {result.stderr}"
		expected_files = [
			output_root / "Dockerfile.app",
			output_root / "_lib" / "tap_helpers.sh",
			output_root / "docker-compose.test.yml",
			output_root / "tests" / "00_canary.sh",
			output_root / "tests" / "10_family_marker.sh",
			output_root / "tests" / "20_import_audit.sh",
			output_root / "tests" / "30_graceful_shutdown.sh",
			output_root / "tests" / "40_repo_checks.sh",
			output_root / "tests" / "90_tap_report.sh",
			output_root / "tests" / "_lib" / "graceful_shutdown.py",
			output_root / "tests" / "_lib" / "import_audit.py",
			output_root / "validate.env",
		]
		for expected in expected_files:
			assert expected.exists(), f"missing rendered file: {expected}"

		assert not (output_root / "tests" / "20_rpc_probe.sh").exists()
		assert not (output_root / "tests" / "30_hardhat_test.sh").exists()

		env_text = (output_root / "validate.env").read_text(encoding="utf-8")
		repo_checks_text = (output_root / "tests" / "40_repo_checks.sh").read_text(encoding="utf-8")
		marker = _run_family_marker(output_root / "tests" / "10_family_marker.sh")
		assert marker.returncode == 0, f"family marker failed rc={marker.returncode}: {marker.stderr}"
		assert "1..1" in marker.stdout.splitlines(), marker.stdout
		assert "ok 1 - node-runtime family for demo-project" in marker.stdout.splitlines(), marker.stdout
		# node-runtime renders raw (unquoted) JSON arrays so the in-container
		# JSON.parse in 40_repo_checks.sh succeeds (regression: run 27939731907).
		assert 'CUSTOM_TESTS_JSON=[' in env_text
		assert 'SKIP_TESTS_JSON=[' in env_text
		assert 'CUSTOM_TESTS_JSON="' not in env_text
		assert 'SKIP_TESTS_JSON="' not in env_text
		assert "node - <<'JS'" in repo_checks_text
		assert "json.loads(payload)" not in repo_checks_text

		lint_result = subprocess.run(
			["python3", str(REPO_ROOT / "scripts" / "validation_lint.py"), str(output_root)],
			text=True,
			capture_output=True,
			env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
		)
		assert lint_result.returncode == 0, f"lint failed: {lint_result.stdout}\n{lint_result.stderr}"


def test_renderer_repo_checks_family_dispatch_routing() -> None:
	with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		_write_yaml(manifest_path, _manifest_payload("python-mongo-repo-checks"))

		result = _run_renderer(manifest_path, output_root)
		assert result.returncode == 0, f"renderer failed: {result.stderr}"
		expected_files = [
			output_root / "Dockerfile.app",
			output_root / "docker-compose.test.yml",
			output_root / "validate.env",
			output_root / "_lib" / "tap_helpers.sh",
			output_root / "tests" / "00_canary.sh",
			output_root / "tests" / "10_family_marker.sh",
			output_root / "tests" / "20_import_audit.sh",
			output_root / "tests" / "30_graceful_shutdown.sh",
			output_root / "tests" / "40_repo_checks.sh",
			output_root / "tests" / "90_tap_report.sh",
			output_root / "tests" / "_lib" / "graceful_shutdown.py",
			output_root / "tests" / "_lib" / "import_audit.py",
		]
		for expected in expected_files:
			assert expected.exists(), f"missing rendered file: {expected}"

		dockerfile_text = (output_root / "Dockerfile.app").read_text(encoding="utf-8")
		assert "python -m flask" not in dockerfile_text
		assert "FLASK_APP" not in dockerfile_text

		compose_text = (output_root / "docker-compose.test.yml").read_text(encoding="utf-8")
		assert "python -m flask" not in compose_text
		assert "FLASK_APP" not in compose_text
		assert 'APP_URL: "${APP_URL:-}"' in compose_text
		assert "CUSTOM_TESTS_JSON" in compose_text
		assert "SKIP_TESTS_JSON" in compose_text

		env_text = (output_root / "validate.env").read_text(encoding="utf-8")
		assert 'APP_SERVICE="app"' in env_text
		assert 'APP_URL=""' in env_text
		assert "CUSTOM_TESTS_JSON='[" in env_text
		assert "SKIP_TESTS_JSON='[" in env_text

		repo_checks_text = (output_root / "tests" / "40_repo_checks.sh").read_text(encoding="utf-8")
		assert "CUSTOM_TESTS_JSON" in repo_checks_text
		assert "SKIP_TESTS_JSON" in repo_checks_text
		assert "json.loads(payload)" in repo_checks_text

		marker = _run_family_marker(output_root / "tests" / "10_family_marker.sh")
		assert marker.returncode == 0, f"family marker failed rc={marker.returncode}: {marker.stderr}"
		assert "1..1" in marker.stdout.splitlines(), marker.stdout
		assert "ok 1 - python-mongo-repo-checks family for demo-project" in marker.stdout.splitlines(), marker.stdout

		lint_result = subprocess.run(
			["python3", str(REPO_ROOT / "scripts" / "validation_lint.py"), str(output_root)],
			text=True,
			capture_output=True,
			env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
		)
		assert lint_result.returncode == 0, f"lint failed: {lint_result.stdout}\n{lint_result.stderr}"


def test_renderer_deterministic_output_for_same_manifest() -> None:
	with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		out_a = temp_root / "first-parent" / "validation"
		out_b = temp_root / "second-parent" / "validation"
		_write_yaml(manifest_path, _manifest_payload("python-mongo-flask"))

		first = _run_renderer(manifest_path, out_a)
		second = _run_renderer(manifest_path, out_b)
		assert first.returncode == 0, first.stderr
		assert second.returncode == 0, second.stderr

		files_a, hash_a = _snapshot_directory(out_a)
		files_b, hash_b = _snapshot_directory(out_b)
		assert files_a == files_b
		assert hash_a == hash_b


def test_every_family_renders_empty_dockerfile_specific_ignore() -> None:
	# Each family builds Dockerfile.app from the repo root with `COPY . /workspace`.
	# The rendered Dockerfile.app.dockerignore makes BuildKit skip the consumer's
	# root .dockerignore (fun-token-multi-chain#579), and must exclude nothing.
	families = sorted(
		path.name for path in TEMPLATES_ROOT.iterdir()
		if path.is_dir() and path.name != "_shared" and (path / "Dockerfile.app.j2").is_file()
	)
	assert families, "no harness families with Dockerfile.app.j2 found"
	for family in families:
		with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
			temp_root = Path(td)
			manifest_path = temp_root / "validate.yml"
			output_root = temp_root / "out"
			payload = _manifest_payload(family)
			if family == "node-hardhat-solidity":
				payload["entry"] = "hardhat.config.ts"
				payload["slots"]["canary_tools"] = ["node", "npm", "npx", "forge"]
			_write_yaml(manifest_path, payload)

			result = _run_renderer(manifest_path, output_root)
			assert result.returncode == 0, f"{family}: renderer failed: {result.stderr}"
			assert (output_root / "Dockerfile.app").is_file(), family
			ignore_path = output_root / "Dockerfile.app.dockerignore"
			assert ignore_path.is_file(), f"{family}: Dockerfile.app.dockerignore missing"
			patterns = [
				line.strip()
				for line in ignore_path.read_text(encoding="utf-8").splitlines()
				if line.strip() and not line.strip().startswith("#")
			]
			assert patterns == [], f"{family}: harness dockerignore must exclude nothing: {patterns}"


def test_renderer_output_root_basename_only_affects_expected_files() -> None:
	with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		out_a = temp_root / "out-a"
		out_b = temp_root / "out-b"
		_write_yaml(manifest_path, _manifest_payload("python-mongo-flask"))

		first = _run_renderer(manifest_path, out_a)
		second = _run_renderer(manifest_path, out_b)
		assert first.returncode == 0, first.stderr
		assert second.returncode == 0, second.stderr

		files_a = _directory_file_map(out_a)
		files_b = _directory_file_map(out_b)
		assert sorted(files_a) == sorted(files_b)

		expected_differing_files = {
			"docker-compose.test.yml",
			"tests/20_import_audit.sh",
			"tests/30_graceful_shutdown.sh",
			"tests/_lib/graceful_shutdown.py",
		}
		differing_files = {
			rel for rel in files_a if files_a[rel] != files_b[rel]
		}
		assert not differing_files - expected_differing_files, (
			f"unexpected basename-sensitive files: {differing_files - expected_differing_files}"
		)
		assert not expected_differing_files - differing_files, (
			f"expected basename-sensitive files missing: {expected_differing_files - differing_files}"
		)

		for rel_path in differing_files:
			assert "out-a" in files_a[rel_path], f"expected out-a reference in {rel_path}"
			assert "out-b" in files_b[rel_path], f"expected out-b reference in {rel_path}"
			assert (
				re.sub(r"(?<![A-Za-z0-9_])out-a(?=/)", "out-b", files_a[rel_path])
				== files_b[rel_path]
			)


# Issue #10742: for python-mongo-flask, `entry` becomes FLASK_APP for
# `python -m flask --app`, so a shell command there made the app container exit
# 2 on every scheduled run. The renderer and the schema now reject it.
FLASK_ENTRY_REJECTED = [
	"python app.py",
	"python3 app.py",
	"flask run",
	"gunicorn app:app",
	"python",
	"/abs/app.py",
	"../app.py",
	'app.py"',
	"app:create_app(,)",
	"app:create_app(=)",
	"app:create_app(')",
	"app:create_app(a,)",
	"app:create_app(a)",
	"app:create_app(cfg.Dev)",
	"app:create_app(1.2.3)",
	"app:create_app('dev prod')",
	"app:create_app(port=08)",
	"app:create_app(007)",
	"app:create_app(debug=True,'dev')",
	"app:class",
	"app:True",
	"app:create_app(class=True)",
	"app:create_app(True=1)",
	"app:create_app(None='x')",
	"app:create_app('dev',lambda=1)",
]
FLASK_ENTRY_ACCEPTED = [
	"app.py",
	"app:app",
	"pkg.wsgi:create_app()",
	"src/app.py",
	"flaskr",
	"flask_app.py",
	"app:create_app('testing')",
	"app:create_app(config='dev',debug=True)",
	"app:create_app('dev,prod')",
	"app:create_app('dev-config')",
	"app:create_app('cfg/dev',port=-1,ratio=0.5,extra=None)",
	"app:create_app(0,'dev',port=10,debug=False)",
	"app:create_app(True,None,classy=True)",
	"app:match",
]


def _assert_flask_entry_rejected(entry: str, *, schema_path: Path = SCHEMA_PATH) -> None:
	with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		payload = _manifest_payload("python-mongo-flask")
		payload["entry"] = entry
		_write_yaml(manifest_path, payload)

		result = _run_renderer(manifest_path, output_root, schema_path=schema_path)
		assert result.returncode == 1, f"{entry!r}: expected rc=1, got {result.returncode}: {result.stderr}"
		assert "/entry" in result.stderr, f"{entry!r}: {result.stderr}"
		assert "entry: app.py" in result.stderr, f"{entry!r}: {result.stderr}"
		if entry != "python":
			# The raw value is untrusted and never echoed ("python" alone also
			# occurs in the family name the message names).
			assert entry not in result.stderr, f"{entry!r} echoed: {result.stderr}"
		assert not output_root.exists() or not any(output_root.rglob("*")), f"{entry!r}: files rendered"


def test_flask_entry_keyword_list_matches_python_keywords() -> None:
	import importlib.util
	import keyword
	import sys

	spec = importlib.util.spec_from_file_location("render_validation_templates_kw", SCRIPT_PATH)
	module = importlib.util.module_from_spec(spec)
	# dataclasses look the module up in sys.modules while the class bodies run.
	sys.modules[spec.name] = module
	try:
		spec.loader.exec_module(module)
	finally:
		sys.modules.pop(spec.name, None)
	assert set(module.FLASK_ENTRY_PYTHON_KEYWORDS.split("|")) == set(keyword.kwlist)
	schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
	not_pattern = schema["allOf"][0]["then"]["properties"]["entry"]["not"]["pattern"]
	assert module.FLASK_ENTRY_PYTHON_KEYWORDS in not_pattern


def test_renderer_rejects_flask_entry_shell_command() -> None:
	for entry in FLASK_ENTRY_REJECTED:
		_assert_flask_entry_rejected(entry)


def test_renderer_accepts_flask_entry_targets() -> None:
	for entry in FLASK_ENTRY_ACCEPTED:
		with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
			temp_root = Path(td)
			manifest_path = temp_root / "validate.yml"
			output_root = temp_root / "out"
			payload = _manifest_payload("python-mongo-flask")
			payload["entry"] = entry
			_write_yaml(manifest_path, payload)

			result = _run_renderer(manifest_path, output_root)
			assert result.returncode == 0, f"{entry!r}: renderer failed: {result.stderr}"
			assert (output_root / "Dockerfile.app").is_file(), entry


def test_renderer_rejects_flask_entry_with_permissive_schema() -> None:
	# A caller-supplied schema without the flask `allOf` rule cannot bypass the
	# renderer's own check.
	with tempfile.TemporaryDirectory(prefix="render-validation-schema-") as td:
		schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
		schema.pop("allOf", None)
		permissive_schema = Path(td) / "schema.json"
		permissive_schema.write_text(json.dumps(schema), encoding="utf-8")
		for entry in ("python app.py", "gunicorn app:app"):
			_assert_flask_entry_rejected(entry, schema_path=permissive_schema)


def test_repo_checks_manifest_without_entry_renders() -> None:
	with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		payload = _manifest_payload("python-mongo-repo-checks")
		del payload["entry"]
		payload["custom_tests"] = ["bash scripts/run_validation_repo_checks.sh"]
		_write_yaml(manifest_path, payload)

		result = _run_renderer(manifest_path, output_root)
		assert result.returncode == 0, f"renderer failed: {result.stderr}"
		env_text = (output_root / "validate.env").read_text(encoding="utf-8")
		assert "bash scripts/run_validation_repo_checks.sh" in env_text


def test_flask_entry_rule_applies_only_to_flask() -> None:
	with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
		temp_root = Path(td)
		manifest_path = temp_root / "validate.yml"
		output_root = temp_root / "out"
		payload = _manifest_payload("python-repo-checks")
		payload["entry"] = "scripts/run_validation_repo_checks.sh"
		_write_yaml(manifest_path, payload)

		result = _run_renderer(manifest_path, output_root)
		assert result.returncode == 0, f"renderer failed: {result.stderr}"


def test_schema_flask_entry_pattern_matches_renderer() -> None:
	from jsonschema import Draft202012Validator

	validator = Draft202012Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))
	base = _manifest_payload("python-mongo-flask")
	for entry in FLASK_ENTRY_ACCEPTED:
		errors = list(validator.iter_errors({**base, "entry": entry}))
		assert errors == [], f"{entry!r}: {[e.message for e in errors]}"
	for entry in FLASK_ENTRY_REJECTED + ["app.py\n", "python3"]:
		errors = list(validator.iter_errors({**base, "entry": entry}))
		assert errors, f"{entry!r}: schema accepted a non-target flask entry"
	# The rule is limited to the flask family.
	other = {**_manifest_payload("python-repo-checks"), "entry": "python app.py"}
	assert list(validator.iter_errors(other)) == []


# Issue #11702: custom_tests / skip_tests reach the app container through
# Compose `${VAR:-default}` defaults, which Compose interpolates. `$attempt`
# became empty and a `}` ended the default early.
COMPOSE_LIST_CUSTOM_TESTS = [
	"echo $name",
	"echo ${name}",
	"echo $(date)",
	"echo 'single'",
	'echo "double"',
	"f() { true; }; f",
	"for attempt in 1 2; do sleep $attempt; done",
	"echo back\\slash $$ end$",
]
COMPOSE_LIST_SKIP_TESTS = ["echo $name", 'say "hi"']
# Brace-free list: keeps the `${CUSTOM_TESTS_JSON:-...}` wrapper form in the render.
COMPOSE_LIST_WRAPPED_CUSTOM_TESTS = ["for attempt in 1 2; do sleep $attempt; done", "echo $name", "echo 'q' \"d\""]
COMPOSE_LIST_KEYS = ("CUSTOM_TESTS_JSON", "SKIP_TESTS_JSON", "CUSTOM_TESTS", "SKIP_TESTS")
_COMPOSE_VAR_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _compose_brace_end(text: str, start: int) -> int:
	# Closing brace of a `${...}` whose body starts at `start`, counting nested
	# `${` (an escaped `$${` included), the way Compose scans for it.
	depth = 0
	index = start
	while index < len(text):
		if text.startswith("${", index):
			depth += 1
			index += 2
			continue
		if text[index] == "}":
			if depth == 0:
				return index
			depth -= 1
		index += 1
	raise AssertionError("unterminated ${ in compose value")


def _compose_interpolate(text: str, env: dict[str, str]) -> str:
	"""Emulate the Compose interpolation subset the templates use."""
	out: list[str] = []
	index = 0
	while index < len(text):
		char = text[index]
		if char != "$":
			out.append(char)
			index += 1
			continue
		if text.startswith("$$", index):
			out.append("$")
			index += 2
			continue
		if text.startswith("${", index):
			end = _compose_brace_end(text, index + 2)
			body = text[index + 2:end]
			name_match = _COMPOSE_VAR_NAME.match(body)
			assert name_match is not None, "invalid interpolation format"
			name = name_match.group(0)
			rest = body[len(name):]
			if rest.startswith(":-"):
				value = env.get(name) or _compose_interpolate(rest[2:], env)
			else:
				assert rest == "", "unsupported interpolation form"
				value = env.get(name, "")
			out.append(value)
			index = end + 1
			continue
		name_match = _COMPOSE_VAR_NAME.match(text, index + 1)
		if name_match is None:
			out.append("$")
			index += 1
			continue
		out.append(env.get(name_match.group(0), ""))
		index = name_match.end()
	return "".join(out)


def _load_render_module():
	import importlib.util
	import sys

	spec = importlib.util.spec_from_file_location("render_validation_templates_compose_default", SCRIPT_PATH)
	module = importlib.util.module_from_spec(spec)
	sys.modules[spec.name] = module
	try:
		spec.loader.exec_module(module)
	finally:
		sys.modules.pop(spec.name, None)
	return module


def _docker_compose_available() -> bool:
	import shutil

	if shutil.which("docker") is None:
		return False
	try:
		probe = subprocess.run(
			["docker", "compose", "version"], text=True, capture_output=True, timeout=30
		)
	except (OSError, subprocess.TimeoutExpired):
		return False
	return probe.returncode == 0


def _assert_compose_list_environment(
	family: str, environment: dict, where: str, custom_tests: list = COMPOSE_LIST_CUSTOM_TESTS
) -> None:
	assert json.loads(environment["CUSTOM_TESTS_JSON"]) == custom_tests, where
	assert json.loads(environment["SKIP_TESTS_JSON"]) == COMPOSE_LIST_SKIP_TESTS, where
	if family == "python-mongo-repo-checks":
		assert environment["CUSTOM_TESTS"] == " && ".join(custom_tests), where
		assert environment["SKIP_TESTS"] == " ".join(COMPOSE_LIST_SKIP_TESTS), where
	for key in COMPOSE_LIST_KEYS:
		if key in environment:
			assert "LEAKED" not in str(environment[key]), f"{where}: host value leaked into {key}"


def test_compose_list_defaults_survive_compose_interpolation() -> None:
	docker_ok = _docker_compose_available()
	for family, custom_tests in [
		(family_name, tests_list)
		for family_name in ("python-mongo-repo-checks", "node-runtime")
		for tests_list in (COMPOSE_LIST_CUSTOM_TESTS, COMPOSE_LIST_WRAPPED_CUSTOM_TESTS)
	]:
		with tempfile.TemporaryDirectory(prefix="render-validation-") as td:
			temp_root = Path(td)
			manifest_path = temp_root / "validate.yml"
			output_root = temp_root / "out"
			payload = _manifest_payload(family)
			payload["custom_tests"] = list(custom_tests)
			payload["skip_tests"] = list(COMPOSE_LIST_SKIP_TESTS)
			_write_yaml(manifest_path, payload)

			result = _run_renderer(manifest_path, output_root)
			assert result.returncode == 0, f"{family}: renderer failed: {result.stderr}"
			compose_path = output_root / "docker-compose.test.yml"
			compose = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
			raw_environment = compose["services"]["app"]["environment"]
			host_env = {"name": "LEAKED", "attempt": "LEAKED", "HOME": "/root"}
			interpolated = {
				key: _compose_interpolate(str(value), host_env) for key, value in raw_environment.items()
			}
			if custom_tests is COMPOSE_LIST_WRAPPED_CUSTOM_TESTS:
				assert str(raw_environment["CUSTOM_TESTS_JSON"]).startswith("${CUSTOM_TESTS_JSON:-"), family
			_assert_compose_list_environment(family, interpolated, f"{family} (emulated)", custom_tests)

			if docker_ok:
				compose_env = {
					"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
					"HOME": os.environ.get("HOME", "/root"),
					"name": "LEAKED",
					"attempt": "LEAKED",
				}
				config = subprocess.run(
					["docker", "compose", "-f", str(compose_path), "config", "--format", "json"],
					text=True,
					capture_output=True,
					env=compose_env,
					cwd=str(output_root),
					timeout=120,
				)
				assert config.returncode == 0, f"{family}: docker compose config failed: {config.stderr}"
				docker_environment = json.loads(config.stdout)["services"]["app"]["environment"]
				# `docker compose config` writes its output as a Compose file, so every
				# literal `$` comes back as `$$`; undo that to get the container's value.
				docker_environment = {
					key: value.replace("$$", "$") if isinstance(value, str) else value
					for key, value in docker_environment.items()
				}
				_assert_compose_list_environment(
					family, docker_environment, f"{family} (docker compose)", custom_tests
				)


def test_compose_env_default_filter_forms() -> None:
	module = _load_render_module()
	compose_env_default = module.compose_env_default
	assert compose_env_default("npm test", "X") == "'${X:-npm test}'"
	assert compose_env_default("sleep $attempt", "X") == "'${X:-sleep $$attempt}'"
	assert compose_env_default("echo 'a'", "X") == "'${X:-echo ''a''}'"
	assert compose_env_default("f() { true; }", "X") == "'f() { true; }'"
	assert compose_env_default("echo ${name}", "X") == "'echo $${name}'"
	assert compose_env_default("pytest -q", "X", "double") == '"${X:-pytest -q}"'
	assert compose_env_default('say "hi" \\ $v', "X", "double") == '"${X:-say \\"hi\\" \\\\ $$v}"'
	assert compose_env_default("a\nb", "X", "double") == '"${X:-a\\nb}"'
	secret = "s3cr3t-value"
	for args in (
		(secret, "1BAD"),
		(secret, "X;Y"),
		(f"{secret}\n", "X"),
		(f"{secret}\r", "X"),
		(f"{secret}\x01", "X", "double"),
		(secret, "X", "triple"),
	):
		try:
			compose_env_default(*args)
		except module.ManifestSafetyError as exc:
			assert secret not in str(exc), f"value echoed: {exc}"
		else:
			raise AssertionError(f"compose_env_default accepted {args[1:]!r}")


def main() -> int:
	tests = [func for name, func in sorted(globals().items()) if name.startswith("test_")]
	failures = 0
	for func in tests:
		name = func.__name__
		try:
			func()
			print(f"PASS {name}")
		except AssertionError as exc:
			failures += 1
			print(f"FAIL {name}: {exc}")
		except Exception as exc:  # pragma: no cover
			failures += 1
			print(f"ERROR {name}: {type(exc).__name__}: {exc}")
	return 1 if failures else 0


if __name__ == "__main__":
	raise SystemExit(main())
