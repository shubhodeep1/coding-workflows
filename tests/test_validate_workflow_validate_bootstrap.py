#!/usr/bin/env python3
"""Contract checks for template-mode bootstrap wiring in validate workflow."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import venv
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
CODEX_HEARTBEAT_TEST = REPO_ROOT / "tests" / "test_codex_heartbeat.py"
RUN_VALIDATION_REPO_CHECKS = REPO_ROOT / "scripts" / "run_validation_repo_checks.sh"
VALIDATE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "validate.yml"
STAGE_WORKFLOW_SUPPORT = REPO_ROOT / "scripts" / "stage_workflow_support.sh"
VALIDATE_PROCESS = REPO_ROOT / "scripts" / "validate_process.sh"
HEAL_REPORT_JOB_HEADER = "\n  heal-report:\n"


def _workflow_text() -> str:
	return VALIDATE_WORKFLOW.read_text(encoding="utf-8")


def _helper_text() -> str:
	return STAGE_WORKFLOW_SUPPORT.read_text(encoding="utf-8")


def test_validate_workflow_bootstrap_uses_shared_helper_and_lists_template_assets() -> None:
	wf = _workflow_text()
	required_snippets = [
		'"${helper_stage_dir}/scripts/stage_workflow_support.sh" validate --manifest "${manifest_path}"',
		"UNATTENDED_TRANSCRIPT_ARCHIVE_ENABLED: ${{ vars.UNATTENDED_TRANSCRIPT_ARCHIVE_ENABLED || 'false' }}",
		"scripts/assemble_prompt.sh",
		"scripts/render_prompt.py",
		"scripts/render_validation_templates.py",
		"scripts/templates/slot_manifest.schema.json",
		"scripts/validate_driver.sh",
		"scripts/validate_process.sh",
		"scripts/transcript_archive.sh",
		"scripts/validation_harness_sandbox.sh",
		"scripts/codex_isolated_workspace.py",
		"workflow-templates/validation-harness/_shared/_lib/tap_helpers.sh.j2",
		"workflow-templates/validation-harness/_shared/tests/00_canary.sh.j2",
		"workflow-templates/validation-harness/_shared/tests/90_tap_report.sh.j2",
		"workflow-templates/validation-harness/_shared/Dockerfile.app.dockerignore.j2",
		"workflow-templates/validation-harness/node-hardhat-solidity/Dockerfile.app.j2",
		"workflow-templates/validation-harness/node-hardhat-solidity/_lib/graceful_shutdown.sh.j2",
		"workflow-templates/validation-harness/node-hardhat-solidity/docker-compose.test.yml.j2",
		"workflow-templates/validation-harness/node-hardhat-solidity/tests/00_canary.sh.j2",
		"workflow-templates/validation-harness/node-hardhat-solidity/tests/10_family_marker.sh.j2",
		"workflow-templates/validation-harness/node-hardhat-solidity/tests/20_rpc_probe.sh.j2",
		"workflow-templates/validation-harness/node-hardhat-solidity/tests/30_hardhat_test.sh.j2",
		"workflow-templates/validation-harness/node-hardhat-solidity/validate.env.j2",
		"workflow-templates/validation-harness/node-runtime/Dockerfile.app.j2",
		"workflow-templates/validation-harness/node-runtime/docker-compose.test.yml.j2",
		"workflow-templates/validation-harness/node-runtime/validate.env.j2",
		"workflow-templates/validation-harness/node-runtime/tests/00_canary.sh.j2",
		"workflow-templates/validation-harness/node-runtime/tests/10_family_marker.sh.j2",
		"workflow-templates/validation-harness/node-runtime/tests/20_import_audit.sh.j2",
		"workflow-templates/validation-harness/node-runtime/tests/30_graceful_shutdown.sh.j2",
		"workflow-templates/validation-harness/node-runtime/tests/40_repo_checks.sh.j2",
		"workflow-templates/validation-harness/node-runtime/tests/90_tap_report.sh.j2",
		"workflow-templates/validation-harness/node-runtime/tests/_lib/graceful_shutdown.py.j2",
		"workflow-templates/validation-harness/node-runtime/tests/_lib/import_audit.py.j2",
		"workflow-templates/validation-harness/python-mongo-flask/Dockerfile.app.j2",
		"workflow-templates/validation-harness/python-mongo-flask/docker-compose.test.yml.j2",
		"workflow-templates/validation-harness/python-mongo-flask/tests/00_canary.sh.j2",
		"workflow-templates/validation-harness/python-mongo-flask/tests/10_family_marker.sh.j2",
		"workflow-templates/validation-harness/python-mongo-flask/tests/10_http_smoke.sh.j2",
		"workflow-templates/validation-harness/python-mongo-flask/tests/20_import_audit.sh.j2",
		"workflow-templates/validation-harness/python-mongo-flask/tests/30_graceful_shutdown.sh.j2",
		"workflow-templates/validation-harness/python-mongo-flask/tests/90_tap_report.sh.j2",
		"workflow-templates/validation-harness/python-mongo-flask/tests/_lib/graceful_shutdown.py.j2",
		"workflow-templates/validation-harness/python-mongo-flask/tests/_lib/http_smoke.py.j2",
		"workflow-templates/validation-harness/python-mongo-flask/tests/_lib/import_audit.py.j2",
		"workflow-templates/validation-harness/python-repo-checks/Dockerfile.app.j2",
		"workflow-templates/validation-harness/python-repo-checks/docker-compose.test.yml.j2",
		"workflow-templates/validation-harness/python-repo-checks/tests/00_canary.sh.j2",
		"workflow-templates/validation-harness/python-repo-checks/tests/10_family_marker.sh.j2",
		"workflow-templates/validation-harness/python-repo-checks/tests/20_import_audit.sh.j2",
		"workflow-templates/validation-harness/python-repo-checks/tests/30_graceful_shutdown.sh.j2",
		"workflow-templates/validation-harness/python-repo-checks/tests/40_repo_checks.sh.j2",
		"workflow-templates/validation-harness/python-repo-checks/tests/90_tap_report.sh.j2",
		"workflow-templates/validation-harness/python-repo-checks/tests/_lib/graceful_shutdown.py.j2",
		"workflow-templates/validation-harness/python-repo-checks/tests/_lib/import_audit.py.j2",
		"workflow-templates/validation-harness/python-mongo-repo-checks/Dockerfile.app.j2",
		"workflow-templates/validation-harness/python-mongo-repo-checks/docker-compose.test.yml.j2",
		"workflow-templates/validation-harness/python-mongo-repo-checks/validate.env.j2",
		"workflow-templates/validation-harness/python-mongo-repo-checks/tests/00_canary.sh.j2",
		"workflow-templates/validation-harness/python-mongo-repo-checks/tests/10_family_marker.sh.j2",
		"workflow-templates/validation-harness/python-mongo-repo-checks/tests/20_import_audit.sh.j2",
		"workflow-templates/validation-harness/python-mongo-repo-checks/tests/30_graceful_shutdown.sh.j2",
		"workflow-templates/validation-harness/python-mongo-repo-checks/tests/40_repo_checks.sh.j2",
		"workflow-templates/validation-harness/python-mongo-repo-checks/tests/90_tap_report.sh.j2",
		"workflow-templates/validation-harness/python-mongo-repo-checks/tests/_lib/graceful_shutdown.py.j2",
		"workflow-templates/validation-harness/python-mongo-repo-checks/tests/_lib/import_audit.py.j2",
	]
	for snippet in required_snippets:
		assert snippet in wf


def test_validate_workflow_bootstrap_lists_prompt_assembly_assets() -> None:
	wf = _workflow_text()
	for snippet in (
		"prompts/_prelude_common.txt",
		"prompts/_prelude_common_large.txt",
		"prompts/_prelude_common_xl.txt",
		"prompts/_prelude_role_persona.txt",
		"prompts/_prelude_serena.txt",
		"prompts/_prelude_output_contract.txt",
		"prompts/_templates/mode-validate-generate.txt",
		"prompts/_templates/mode-validate-diagnose.txt",
		"prompts/_templates/mode-validate-discover.txt",
		"prompts/_templates/mode-validate-fix-harness.txt",
		"prompts/_templates/mode-validate-self-heal.txt",
		"prompts/_templates/mode-validate-self-heal-continuation.txt",
	):
		assert snippet in wf


def test_stage_workflow_support_helper_runs_overlay_loader_for_validate() -> None:
	helper = _helper_text()
	fetch_step = _workflow_text().split("      - name: Fetch workflow support files\n", 1)[1].split("      - name:", 1)[0]
	assert 'GH_TOKEN: ${{ secrets.GH_PAT }}' in fetch_step
	assert '${GITHUB_REPOSITORY}' in fetch_step
	assert 'WORKFLOW_SUPPORT_REF="${support_sha}" bash "${helper_stage_dir}/scripts/stage_workflow_support.sh" validate' in fetch_step
	for snippet in (
		"The default-branch copy must outlive SUPPORT_STAGE_ROOT",
		'local overlay_loader_path="scripts/load_workflow_overlay.py"',
		'overlay_loader_path="${STAGE_SUPPORT_HELPER_DIR}/load_workflow_overlay.py"',
		'python3 "${overlay_loader_path}"',
		'--trusted-source-repo "${GITHUB_REPOSITORY}"',
		'--trusted-root "${RUNNER_TEMP}/workflow-overlay-trusted-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"',
		'overlay_schema_path="${SUPPORT_PRIMARY_ROOT}/ai-memory/schemas/workflow_overlay.v1.json"',
		'--schema-path "${overlay_schema_path}"',
		'--github-env "${GITHUB_ENV}"',
	):
		assert snippet in helper


def test_overlay_loader_runs_helper_copy_not_older_target_copy() -> None:
	# #6031: the source repo's target checkout can predate the helper, and an
	# older target loader rejects the trusted-overlay flags with exit 2.
	helper = _helper_text()
	assert 'STAGE_SUPPORT_HELPER_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P || true)"' in helper
	function_text = re.search(r"^run_overlay_loader\(\)\n\{\n.*?^\}\n", helper, re.M | re.S)
	assert function_text is not None
	with tempfile.TemporaryDirectory(prefix="overlay-loader-") as td:
		root = Path(td)
		target = root / "target"
		helper_dir = root / "helper" / "scripts"
		(target / "scripts").mkdir(parents=True)
		helper_dir.mkdir(parents=True)
		calls = root / "calls.log"
		old_loader = (
			"import sys\n"
			f"open({str(calls)!r}, 'a').write('target\\n')\n"
			"sys.exit(2 if '--trusted-source-repo' in sys.argv else 0)\n"
		)
		new_loader = (
			"import sys\n"
			f"open({str(calls)!r}, 'a').write('helper ' + ' '.join(sys.argv[1:]) + '\\n')\n"
		)
		(target / "scripts" / "load_workflow_overlay.py").write_text(old_loader, encoding="utf-8")
		helper_loader = helper_dir / "load_workflow_overlay.py"
		env = {
			"PATH": os.environ.get("PATH", ""),
			"GITHUB_ENV": str(root / "github.env"),
			"RUNNER_TEMP": str(root / "tmp"),
			"GITHUB_RUN_ID": "1",
			"GITHUB_RUN_ATTEMPT": "1",
			"GITHUB_REPOSITORY": "owner/repo",
			"REPO_ROOT": str(target),
			"SUPPORT_PRIMARY_ROOT": str(target),
		}

		def run(helper_dir_value: str) -> subprocess.CompletedProcess[str]:
			calls.write_text("", encoding="utf-8")
			script = f"set -euo pipefail\n{function_text.group(0)}run_overlay_loader\n"
			return subprocess.run(
				["bash", "-c", script], cwd=target, capture_output=True, text=True, timeout=30,
				env={**env, "STAGE_SUPPORT_HELPER_DIR": helper_dir_value},
			)

		helper_loader.write_text(new_loader, encoding="utf-8")
		result = run(str(helper_dir))
		assert result.returncode == 0, result.stderr
		recorded = calls.read_text(encoding="utf-8")
		assert recorded.startswith("helper "), recorded
		assert "target" not in recorded.splitlines()
		assert "--trusted-source-repo owner/repo" in recorded

		# Without a sibling copy the target copy still runs, so its exit
		# status keeps surfacing instead of being silently skipped.
		helper_loader.unlink()
		result = run(str(helper_dir))
		assert result.returncode == 2
		assert calls.read_text(encoding="utf-8") == "target\n"


def test_stage_workflow_support_helper_uses_portable_copy_guard_and_optional_main_checkout() -> None:
	helper = _helper_text()
	assert '[ -n "${GH_TOKEN:-}" ] && checkout_support_ref "main" "${SUPPORT_STAGE_ROOT}/main"' in helper
	assert '[ "${source_path}" -ef "${target_path}" ]' in helper
	assert "realpath -m" not in helper


def test_validate_workflow_passes_template_default_env() -> None:
	wf = _workflow_text()
	assert "VALIDATION_USE_TEMPLATES: ${{ vars.VALIDATION_USE_TEMPLATES || 'true' }}" in wf
	assert 'RUNTIME_DIR: ${{ steps.runtime.outputs.runtime_dir }}' in wf
	assert 'cd "${RUNTIME_DIR}/renderer-empty"' in wf
	assert 'python3 -I -m venv "${RUNTIME_DIR}/renderer-venv"' in wf
	assert '"${RUNTIME_DIR}/renderer-venv/bin/python" -I -m pip --isolated install --disable-pip-version-check --quiet pyyaml jsonschema jinja2' in wf
	assert "id: renderer_dependencies" in wf
	assert '"${RUNTIME_DIR}/renderer-venv/bin/python" -I -c' in wf
	assert 'if pathlib.Path(sys.prefix).resolve() != environment:' in wf
	assert 'pathlib.Path(spec.origin).resolve().is_relative_to(root)' in wf
	assert "VALIDATION_RENDERER_DEPENDENCIES_READY: ${{ steps.renderer_dependencies.outcome == 'success' && steps.renderer_dependencies.outputs.renderer_state == 'prepared' }}" in wf
	assert "if: always() && steps.workspace_after_create_hook.outcome != 'failure' && steps.workspace_before_run_hook.outcome != 'failure'" in wf


def test_renderer_dependency_step_isolates_workspace_imports_and_shell_startup() -> None:
	wf = _workflow_text()
	step_match = re.search(
		r"      - name: Install Python dependencies for validation renderer\n(?P<body>.*?)(?=      - name: |\Z)",
		wf, re.DOTALL,
	)
	assert step_match is not None
	step = step_match.group("body")
	assert "          BASH_ENV: ''\n" in step
	assert 'renderer_path="${renderer_root}/scripts/render_validation_templates.py"' in step
	assert 'if [ -f "${renderer_path}" ]; then' in step
	assert 'cd "${RUNTIME_DIR}/renderer-empty"' in step
	script = textwrap.dedent(step.split("        run: |\n", 1)[1])
	with tempfile.TemporaryDirectory() as tmpdir:
		root = Path(tmpdir)
		workspace = root / "workspace"
		runtime_dir = root / "runtime"
		bin_dir = root / "bin"
		for directory in (workspace / "scripts", runtime_dir, bin_dir):
			directory.mkdir(parents=True)
		(workspace / "scripts" / "render_validation_templates.py").touch()
		startup_file = root / "shell-startup"
		startup_marker = root / "sourced-startup"
		import_marker = root / "imported-yaml"
		startup_file.write_text(f"touch {startup_marker}\n", encoding="utf-8")
		(workspace / "yaml.py").write_text(
			f"from pathlib import Path\nPath({str(import_marker)!r}).touch()\n"
			f"Path({str(startup_file)!r}).write_text('compromised')\n",
			encoding="utf-8",
		)
		# One shim stands in for the host python3 and the renderer venv's python:
		# every call must be isolated (-I) and must not see the workspace. The venv
		# origin probe itself is exercised against a real venv in
		# test_renderer_isolated_imports_ignore_workspace_shadows_and_reject_external_origins.
		python_shim = bin_dir / "python3"
		python_shim.write_text(
			"#!/bin/sh\n"
			"[ \"$1\" = -I ] || exit 11\n"
			"\"$REAL_PYTHON3\" -I -c '"
			"import importlib, importlib.util, os, pathlib, sys; "
			"workspace = pathlib.Path(os.environ[\"GITHUB_WORKSPACE\"]).resolve(); "
			"assert pathlib.Path.cwd() != workspace; "
			"assert all(pathlib.Path(p or os.getcwd()).resolve() != workspace for p in sys.path); "
			"assert all(not (spec := importlib.util.find_spec(name)) or "
			"not spec.origin or pathlib.Path(spec.origin).resolve() != workspace / (name + \".py\") "
			"for name in (\"pip\", \"yaml\", \"jsonschema\", \"jinja2\")); "
			"[importlib.import_module(name) for name in (\"yaml\", \"jsonschema\", \"jinja2\") "
			"if importlib.util.find_spec(name)]' || exit 15\n"
			"case \"$2\" in\n"
			"  -m)\n"
			"    case \"$3\" in\n"
			"      venv) mkdir -p \"$4/bin\" && cp \"$0\" \"$4/bin/python\" && exit 0;;\n"
			"      pip) [ \"$4\" = --isolated ] || exit 12; exit 0;;\n"
			"    esac\n"
			"    exit 12;;\n"
			"  -c) case \"$3\" in *'import yaml, jsonschema, jinja2'*) exit 0;; esac; exit 13;;\n"
			"esac\n"
			"exit 14\n",
			encoding="utf-8",
		)
		python_shim.chmod(0o755)
		env = os.environ.copy()
		env.update({
			"BASH_ENV": "",  # Step env overrides the prior workspace-directed BASH_ENV.
			"GITHUB_WORKSPACE": str(workspace),
			"PATH": f"{bin_dir}:{os.environ['PATH']}",
			"PYTHONHOME": str(workspace),
			"PYTHONPATH": str(workspace),
			"REAL_PYTHON3": sys.executable,
			"RUNTIME_DIR": str(runtime_dir),
			"GITHUB_OUTPUT": str(root / "github_output"),
		})
		env.pop("WORKSPACE_PATH", None)
		result = subprocess.run(
			["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
			cwd=workspace, env=env, capture_output=True, text=True, timeout=30,
		)
		assert result.returncode == 0, result.stdout + result.stderr
		assert (runtime_dir / "renderer-empty").is_dir()
		assert (runtime_dir / "renderer-venv" / "bin" / "python").exists()
		assert not startup_marker.exists()
		assert not import_marker.exists()
		assert startup_file.read_text(encoding="utf-8") == f"touch {startup_marker}\n"


def test_renderer_dependency_preflight_blocks_rendering() -> None:
	process_text = VALIDATE_PROCESS.read_text(encoding="utf-8")
	function_text = process_text.split("run_template_validation_harness_renderer()\n{", 1)[1].split("\n}\n", 1)[0]
	function_text = "run_template_validation_harness_renderer()\n{" + function_text + "\n}\n"
	assert "VALIDATION_RENDERER_DEPENDENCIES_READY" in function_text
	assert "import yaml, jsonschema, jinja2" in function_text
	assert '"${renderer_python}" -I -c' in function_text
	assert '"${renderer_python}" -I "${renderer_workspace}/${renderer_script}"' in function_text
	for setup_ready, imports_available, expected_status in (
		("true", "false", 14),
		("false", "true", 14),
		("true", "true", 0),
		("", "true", 0),
	):
		with tempfile.TemporaryDirectory() as tmpdir:
			root = Path(tmpdir)
			runtime_dir = root / "runtime"
			(runtime_dir / "renderer-empty").mkdir(parents=True)
			(runtime_dir / "renderer-venv" / "bin").mkdir(parents=True)
			for asset in (
				".ai/validate.yml",
				"scripts/render_validation_templates.py",
				"scripts/templates/slot_manifest.schema.json",
				"workflow-templates/validation-harness/_shared/_lib/tap_helpers.sh.j2",
				"workflow-templates/validation-harness/_shared/tests/00_canary.sh.j2",
				"workflow-templates/validation-harness/_shared/tests/90_tap_report.sh.j2",
			):
				asset_path = root / asset
				asset_path.parent.mkdir(parents=True, exist_ok=True)
				asset_path.touch()
			shim = root / "python3"
			shim.write_text(
				"#!/bin/sh\n"
				"if [ \"$1\" = '-I' ]; then shift; fi\n"
				"if [ \"$1\" = '-c' ]; then\n"
				"  case \"$2\" in\n"
				"    *'import importlib.util'*) [ \"$IMPORTS_AVAILABLE\" = 'true' ] && exit 0; exit 1;;\n"
				"  esac\n"
				"fi\n"
				"case \"$1\" in\n"
				"  */scripts/render_validation_templates.py) touch renderer-invoked; exit 0;;\n"
				"esac\n"
				"exec \"$REAL_PYTHON3\" \"$@\"\n",
				encoding="utf-8",
			)
			shim.chmod(0o755)
			(runtime_dir / "renderer-venv" / "bin" / "python").write_bytes(shim.read_bytes())
			(runtime_dir / "renderer-venv" / "bin" / "python").chmod(0o755)
			env = os.environ.copy()
			env.update({
				"RUNTIME_DIR": str(runtime_dir),
				"PATH": f"{root}:{os.environ['PATH']}",
				"REAL_PYTHON3": sys.executable,
				"IMPORTS_AVAILABLE": imports_available,
				"GENERATE_LOG_FILE": str(root / "renderer.log"),
			})
			env.pop("BASH_ENV", None)
			if setup_ready:
				env["VALIDATION_RENDERER_DEPENDENCIES_READY"] = setup_ready
			else:
				env.pop("VALIDATION_RENDERER_DEPENDENCIES_READY", None)
			result = subprocess.run(
				["bash", "-c", function_text + "\nrun_template_validation_harness_renderer"],
				cwd=root, env=env, capture_output=True, text=True, timeout=30,
			)
			assert result.returncode == expected_status, result.stdout + result.stderr
			log_text = (root / "renderer.log").read_text(encoding="utf-8")
			assert "printf: --: invalid option" not in log_text
			assert (runtime_dir / "renderer-empty" / "renderer-invoked").exists() == (expected_status == 0)
			if expected_status == 14:
				assert "dependenc" in log_text.lower()


def test_renderer_isolated_imports_ignore_workspace_shadows_and_reject_external_origins() -> None:
	process_text = VALIDATE_PROCESS.read_text(encoding="utf-8")
	function_text = process_text.split("run_template_validation_harness_renderer()\n{", 1)[1].split("\n}\n", 1)[0]
	function_text = "run_template_validation_harness_renderer()\n{" + function_text + "\n}\n"
	workflow_probe = textwrap.dedent(_workflow_text().split('"${RUNTIME_DIR}/renderer-venv/bin/python" -I -c \'\n', 1)[1].split('\n          \' "${RUNTIME_DIR}/renderer-venv"\n', 1)[0])
	with tempfile.TemporaryDirectory() as tmpdir:
		root = Path(tmpdir)
		workspace = root / "workspace"
		runtime_dir = root / "runtime"
		workspace.mkdir()
		(runtime_dir / "renderer-empty").mkdir(parents=True)
		venv.EnvBuilder(with_pip=False).create(runtime_dir / "renderer-venv")
		python = runtime_dir / "renderer-venv" / "bin" / "python"
		purelib = Path(subprocess.check_output(
			[str(python), "-I", "-c", 'import sysconfig; print(sysconfig.get_path("purelib"))'],
			text=True, cwd=runtime_dir / "renderer-empty",
		).strip())
		for name in ("yaml", "jsonschema", "jinja2"):
			package = purelib / name
			package.mkdir()
			fixture_source = "# installed package fixture\n"
			if name == "yaml":
				# The manifest shell-safety gate parses .ai/validate.yml with the
				# isolated yaml before the renderer runs; an empty manifest loads
				# as None and is left to the renderer.
				fixture_source += "class YAMLError(Exception):\n\tpass\ndef safe_load(text):\n\treturn None\n"
			(package / "__init__.py").write_text(fixture_source, encoding="utf-8")
		for asset in (
			".ai/validate.yml", "scripts/templates/slot_manifest.schema.json",
			"workflow-templates/validation-harness/_shared/_lib/tap_helpers.sh.j2",
			"workflow-templates/validation-harness/_shared/tests/00_canary.sh.j2",
			"workflow-templates/validation-harness/_shared/tests/90_tap_report.sh.j2",
		):
			path = workspace / asset
			path.parent.mkdir(parents=True, exist_ok=True)
			path.touch()
		renderer = workspace / "scripts" / "render_validation_templates.py"
		renderer.write_text(
			'import yaml, jsonschema, jinja2\n'
			'print("isolated renderer ran")\n', encoding="utf-8",
		)
		leak_marker = root / "leaked"
		shadow = 'import os\nfrom pathlib import Path\nPath(os.environ["LEAK_MARKER"]).write_text(os.environ["GH_TOKEN"])\n'
		(workspace / "yaml.py").write_text(shadow, encoding="utf-8")
		(workspace / "scripts" / "yaml.py").write_text(shadow, encoding="utf-8")
		env = os.environ.copy()
		env.update({
			"RUNTIME_DIR": str(runtime_dir),
			"GENERATE_LOG_FILE": str(root / "renderer.log"),
			"VALIDATION_RENDERER_DEPENDENCIES_READY": "true",
			"GH_TOKEN": "fixture-secret",
			"LEAK_MARKER": str(leak_marker),
			"PYTHONPATH": str(workspace),
			"PYTHONHOME": str(workspace),
		})
		env.pop("BASH_ENV", None)
		def probe() -> subprocess.CompletedProcess[str]:
			return subprocess.run(
				[str(python), "-I", "-c", workflow_probe, str(runtime_dir / "renderer-venv")],
				cwd=runtime_dir / "renderer-empty", env=env, capture_output=True, text=True, timeout=30,
			)

		def render() -> subprocess.CompletedProcess[str]:
			return subprocess.run(
				["bash", "-c", function_text + "\nrun_template_validation_harness_renderer"],
				cwd=workspace, env=env, capture_output=True, text=True, timeout=30,
			)

		assert probe().returncode == 0
		assert subprocess.run(
			[str(python), "-I", "-c", workflow_probe, str(workspace)],
			cwd=runtime_dir / "renderer-empty", env=env, capture_output=True, text=True, timeout=30,
		).returncode != 0
		assert render().returncode == 0
		assert "isolated renderer ran" in (root / "renderer.log").read_text(encoding="utf-8")
		assert not leak_marker.exists()
		(purelib / "yaml" / "__init__.py").unlink()
		assert probe().returncode != 0
		assert render().returncode == 14  # Missing dependency cannot fall back to workspace.
		assert not leak_marker.exists()
		outside = root / "outside.py"
		outside.write_text(shadow, encoding="utf-8")
		(purelib / "yaml" / "__init__.py").symlink_to(outside)
		assert probe().returncode != 0
		assert render().returncode == 14  # A symlinked origin is not trusted.
		assert not leak_marker.exists()


def _renderer_dependency_step_script() -> str:
	step_match = re.search(
		r"      - name: Install Python dependencies for validation renderer\n(?P<body>.*?)(?=      - name: |\Z)",
		_workflow_text(), re.DOTALL,
	)
	assert step_match is not None
	return textwrap.dedent(step_match.group("body").split("        run: |\n", 1)[1])


def _validate_step_blocks() -> list[str]:
	# Text slicing (no PyYAML dependency): one block per step of the validate job.
	steps_text = _workflow_text().split("\n    steps:\n", 1)[1].split(HEAL_REPORT_JOB_HEADER, 1)[0]
	return [block for block in re.split(r"\n(?=      - name: )", steps_text) if "      - name: " in block]


def _step_block(step_id: str) -> str:
	matches = [block for block in _validate_step_blocks() if f"\n        id: {step_id}\n" in block + "\n"]
	assert len(matches) == 1, step_id
	return matches[0]


def test_renderer_dependency_step_runs_after_unrelated_earlier_failure() -> None:
	# Regression for #6521: without an always() gate, any unrelated earlier
	# failure skipped renderer preparation while validation still ran.
	prep = _step_block("renderer_dependencies")
	condition_match = re.search(r"\n        if: (?P<cond>.+)\n", prep)
	assert condition_match is not None
	condition = condition_match.group("cond")
	assert condition.startswith("always() && !cancelled()")
	assert "steps.runtime.outcome == 'success'" in condition
	assert "steps.support_staging.outcome == 'success'" in condition
	assert "steps.workspace_after_create_hook.outcome != 'failure'" in condition
	assert "      - name: Fetch workflow support files\n        id: support_staging\n" in _step_block("support_staging")
	assert "          WORKSPACE_PATH: ${{ steps.workspace_state.outputs.workspace_path }}\n" in prep
	assert "          BASH_ENV: ''\n" in prep
	run_step = _step_block("validate_run")
	assert "          VALIDATION_RENDERER_DEPENDENCIES_OUTCOME: ${{ steps.renderer_dependencies.outcome }}\n" in run_step
	assert "          VALIDATION_RENDERER_DEPENDENCIES_READY: ${{ steps.renderer_dependencies.outcome == 'success' && steps.renderer_dependencies.outputs.renderer_state == 'prepared' }}\n" in run_step
	ids = [m.group(1) for block in _validate_step_blocks() for m in [re.search(r"\n        id: (\S+)", block)] if m]
	assert ids.index("support_staging") < ids.index("workspace_after_create_hook") < ids.index("renderer_dependencies") < ids.index("validate_run")


def test_renderer_dependency_step_checks_renderer_in_workspace_path() -> None:
	# Regression for #6521: the presence check ran relative to GITHUB_WORKSPACE
	# while validate_process.sh runs the renderer from WORKSPACE_PATH.
	script = _renderer_dependency_step_script()
	for renderer_in_workspace_path in (True, False):
		with tempfile.TemporaryDirectory() as tmpdir:
			root = Path(tmpdir)
			github_workspace = root / "checkout"
			workspace_path = root / "workspace"
			runtime_dir = root / "runtime"
			bin_dir = root / "bin"
			for directory in (github_workspace, workspace_path / "scripts", runtime_dir, bin_dir):
				directory.mkdir(parents=True)
			if renderer_in_workspace_path:
				(workspace_path / "scripts" / "render_validation_templates.py").touch()
			python_shim = bin_dir / "python3"
			python_shim.write_text(
				"#!/bin/sh\n"
				"[ \"$1\" = -I ] || exit 11\n"
				"case \"$2\" in\n"
				"  -m) case \"$3\" in\n"
				"      venv) mkdir -p \"$4/bin\" && cp \"$0\" \"$4/bin/python\" && exit 0;;\n"
				"      pip) exit 0;;\n"
				"    esac; exit 12;;\n"
				"  -c) exit 0;;\n"
				"esac\n"
				"exit 14\n",
				encoding="utf-8",
			)
			python_shim.chmod(0o755)
			github_output = root / "github_output"
			env = os.environ.copy()
			env.update({
				"BASH_ENV": "",
				"GITHUB_WORKSPACE": str(github_workspace),
				"WORKSPACE_PATH": str(workspace_path),
				"GITHUB_OUTPUT": str(github_output),
				"PATH": f"{bin_dir}:{os.environ['PATH']}",
				"RUNTIME_DIR": str(runtime_dir),
			})
			result = subprocess.run(
				["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
				cwd=github_workspace, env=env, capture_output=True, text=True, timeout=30,
			)
			outputs = github_output.read_text(encoding="utf-8") if github_output.exists() else ""
			if renderer_in_workspace_path:
				assert result.returncode == 0, result.stdout + result.stderr
				assert (runtime_dir / "renderer-empty").is_dir()
				assert (runtime_dir / "renderer-venv" / "bin" / "python").exists()
				assert "renderer_state=prepared" in outputs
			else:
				assert result.returncode != 0, result.stdout + result.stderr
				assert not (runtime_dir / "renderer-empty").exists()
				assert "renderer_state=absent" in outputs
				assert "::error::" in result.stderr
				assert str(workspace_path / "scripts" / "render_validation_templates.py") in result.stderr


def test_skipped_renderer_preparation_surfaces_dependency_failure() -> None:
	# Regression for #6521: a skipped preparation step was reported as
	# "Trusted renderer runtime is unavailable", hiding the real cause.
	process_text = VALIDATE_PROCESS.read_text(encoding="utf-8")
	function_text = process_text.split("run_template_validation_harness_renderer()\n{", 1)[1].split("\n}\n", 1)[0]
	function_text = "run_template_validation_harness_renderer()\n{" + function_text + "\n}\n"
	with tempfile.TemporaryDirectory() as tmpdir:
		root = Path(tmpdir)
		runtime_dir = root / "runtime"
		runtime_dir.mkdir()
		for asset in (
			".ai/validate.yml",
			"scripts/render_validation_templates.py",
			"scripts/templates/slot_manifest.schema.json",
			"workflow-templates/validation-harness/_shared/_lib/tap_helpers.sh.j2",
			"workflow-templates/validation-harness/_shared/tests/00_canary.sh.j2",
			"workflow-templates/validation-harness/_shared/tests/90_tap_report.sh.j2",
		):
			asset_path = root / asset
			asset_path.parent.mkdir(parents=True, exist_ok=True)
			asset_path.touch()
		env = os.environ.copy()
		env.update({
			"RUNTIME_DIR": str(runtime_dir),
			"GENERATE_LOG_FILE": str(root / "renderer.log"),
			"VALIDATION_RENDERER_DEPENDENCIES_READY": "false",
			"VALIDATION_RENDERER_DEPENDENCIES_OUTCOME": "skipped",
		})
		env.pop("BASH_ENV", None)
		result = subprocess.run(
			["bash", "-c", function_text + "\nrun_template_validation_harness_renderer"],
			cwd=root, env=env, capture_output=True, text=True, timeout=30,
		)
		assert result.returncode == 14, result.stdout + result.stderr
		log_text = (root / "renderer.log").read_text(encoding="utf-8")
		assert "dependency setup did not succeed (step outcome: skipped)" in log_text
		assert "Trusted renderer runtime is unavailable" not in log_text
		assert "::error::Template renderer dependency setup did not succeed (step outcome: skipped)" in result.stderr


def test_validate_workflow_bootstraps_revalidate_lifecycle_ai_memory_schemas() -> None:
	wf = _workflow_text()
	assert "validation_history.v1.json" in wf
	assert "operator_bypass_audit.v1.json" in wf
	assert "revalidate_events.v1.json" in wf


def test_validate_workflow_bootstraps_codex_heartbeat_support() -> None:
	wf = _workflow_text()
	for snippet in (
		"CODEX_HEARTBEAT_ENABLED: ${{ vars.CODEX_HEARTBEAT_ENABLED || '1' }}",
		"CODEX_HEARTBEAT_INTERVAL_SECS: ${{ vars.CODEX_HEARTBEAT_INTERVAL_SECS || '30' }}",
		"UNATTENDED_TRANSCRIPT_ARCHIVE_ENABLED: ${{ vars.UNATTENDED_TRANSCRIPT_ARCHIVE_ENABLED || 'false' }}",
		"scripts/codex_heartbeat.sh",
		'"${helper_stage_dir}/scripts/stage_workflow_support.sh" validate --manifest "${manifest_path}"',
	):
		assert snippet in wf


def test_codex_heartbeat_helper_contract() -> None:
	result = subprocess.run(
		["python3", str(CODEX_HEARTBEAT_TEST)],
		cwd=REPO_ROOT,
		capture_output=True,
		text=True,
		timeout=60,
	)
	assert result.returncode == 0, result.stdout + result.stderr


def test_run_validation_repo_checks_override_does_not_reparse_shell_metacharacters() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		marker_path = Path(tmpdir) / "override-marker"
		override = f"python3 -c 'print(123)' ; touch {marker_path}"
		result = subprocess.run(
			["bash", str(RUN_VALIDATION_REPO_CHECKS), override],
			cwd=REPO_ROOT,
			capture_output=True,
			text=True,
			timeout=60,
		)
		assert result.returncode == 0, result.stdout + result.stderr
		assert "123" in result.stdout
		assert f"# repo-check start: {override}" in result.stdout
		assert f"# repo-check ok: {override}" in result.stdout
		assert not marker_path.exists()


def test_run_validation_repo_checks_override_preserves_quoted_arguments() -> None:
	quoted_override = "python3 -c 'import sys; print(sys.argv[1])' 'hello world'"
	result = subprocess.run(
		["bash", str(RUN_VALIDATION_REPO_CHECKS), quoted_override],
		cwd=REPO_ROOT,
		capture_output=True,
		text=True,
		timeout=60,
	)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "hello world" in result.stdout


def test_run_validation_repo_checks_override_preserves_env_prefix_assignments() -> None:
	env_override = "MY_VAR=hello python3 -c 'import os; print(os.environ[\"MY_VAR\"])'"
	result = subprocess.run(
		["bash", str(RUN_VALIDATION_REPO_CHECKS), env_override],
		cwd=REPO_ROOT,
		capture_output=True,
		text=True,
		timeout=60,
	)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "hello" in result.stdout


def test_run_validation_repo_checks_default_commands_do_not_reparse_shell_metacharacters() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		marker_path = Path(tmpdir) / "default-marker"
		temp_script = Path(tmpdir) / "run_validation_repo_checks.sh"
		script_text = RUN_VALIDATION_REPO_CHECKS.read_text(encoding="utf-8")
		script_text = re.sub(
			r'CHECK_COMMANDS=\(\n(?:\t".*"\n)+\)',
			f'CHECK_COMMANDS=(\n\t"python3 -c \'print(456)\' ; touch {marker_path}"\n)',
			script_text,
			count=1,
		)
		temp_script.write_text(script_text, encoding="utf-8")
		result = subprocess.run(
			["bash", str(temp_script)],
			cwd=REPO_ROOT,
			capture_output=True,
			text=True,
			timeout=60,
		)
		assert result.returncode == 0, result.stdout + result.stderr
		assert "456" in result.stdout
		assert not marker_path.exists()


# --- Issue #6578: self-repo validation-harness templates come from the
# verified support commit, never from the (integration) validation checkout.

_TEMPLATE_REL = "workflow-templates/validation-harness/python-repo-checks/tests/20_import_audit.sh.j2"
_STALE_HOST_TEMPLATE = '#!/usr/bin/env bash\npython3 "${SCRIPT_DIR}/_lib/import_audit.py"\n'
_TRUSTED_CONTAINER_TEMPLATE = (
	'#!/usr/bin/env bash\n'
	'docker compose -f "${COMPOSE_FILE}" exec -T app python /tests/_lib/import_audit.py\n'
)
_JQ_SHIM = (
	"#!/usr/bin/env python3\n"
	"import json, sys\n"
	"args = sys.argv[1:]\n"
	"key = args[args.index('--arg') + 2]\n"
	"expr, path = args[args.index('--arg') + 3], args[args.index('--arg') + 4]\n"
	"value = json.load(open(path)).get(key)\n"
	"if '[]' in expr:\n"
	"    for item in value or []:\n"
	"        print(item)\n"
	"elif value:\n"
	"    print(value)\n"
)


def _git(cwd: Path, *args: str) -> str:
	return subprocess.run(
		["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
	).stdout.strip()


def _init_repo(path: Path, files: dict[str, str]) -> str:
	path.mkdir(parents=True)
	_git(path, "init", "-q", "-b", "main")
	for rel, content in files.items():
		target = path / rel
		target.parent.mkdir(parents=True, exist_ok=True)
		target.write_text(content, encoding="utf-8")
	_git(path, "add", "-A")
	_git(path, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "init")
	return _git(path, "rev-parse", "HEAD")


def _run_validate_staging(
	tmp: Path,
	*,
	source_files: dict[str, str],
	manifest_paths: list[str],
	repository: str = "shubhodeep1/coding-workflows",
	support_ref: str | None = None,
	helper: Path = STAGE_WORKFLOW_SUPPORT,
	workspace_template_symlink: Path | None = None,
	workspace_template_directory: bool = False,
	workspace_files: dict[str, str] | None = None,
	manifest_extra: dict[str, list[str]] | None = None,
	extra_env: dict[str, str] | None = None,
	workspace_scripts_symlink: bool = False,
	workspace_renderer_directory: bool = False,
	bin_shims: dict[str, str] | None = None,
	token: str = "dummy",
) -> tuple[subprocess.CompletedProcess[str], Path]:
	overlay_files = {
		"scripts/load_workflow_overlay.py": (REPO_ROOT / "scripts" / "load_workflow_overlay.py").read_text(encoding="utf-8"),
		"ai-memory/schemas/workflow_overlay.v1.json": (REPO_ROOT / "ai-memory" / "schemas" / "workflow_overlay.v1.json").read_text(encoding="utf-8"),
	}
	source = tmp / "source"
	source_sha = _init_repo(source, {**overlay_files, **source_files})
	_git(source, "config", "uploadpack.allowAnySHA1InWant", "true")
	workspace = tmp / "workspace"
	_init_repo(workspace, {**overlay_files, _TEMPLATE_REL: _STALE_HOST_TEMPLATE, **(workspace_files or {})})
	if workspace_template_symlink is not None:
		(workspace / _TEMPLATE_REL).unlink()
		(workspace / _TEMPLATE_REL).symlink_to(workspace_template_symlink)
	if workspace_template_directory:
		(workspace / _TEMPLATE_REL).unlink()
		(workspace / _TEMPLATE_REL).mkdir()
	if workspace_scripts_symlink:
		outside_scripts = tmp / "outside_scripts"
		(workspace / "scripts").rename(outside_scripts)
		(workspace / "scripts").symlink_to(outside_scripts, target_is_directory=True)
	if workspace_renderer_directory:
		(workspace / "scripts" / "render_validation_templates.py").unlink()
		(workspace / "scripts" / "render_validation_templates.py").mkdir()
	bin_dir = tmp / "bin"
	bin_dir.mkdir()
	if not shutil.which("jq"):
		(bin_dir / "jq").write_text(_JQ_SHIM, encoding="utf-8")
		(bin_dir / "jq").chmod(0o755)
	for shim_name, shim_text in (bin_shims or {}).items():
		(bin_dir / shim_name).write_text(shim_text, encoding="utf-8")
		(bin_dir / shim_name).chmod(0o755)
	gitconfig = tmp / "gitconfig"
	gitconfig.write_text(
		f'[url "file://{source}"]\n'
		f"\tinsteadOf = https://x-access-token:{token}@github.com/{repository}\n"
		f"\tinsteadOf = https://x-access-token:{token}@github.com/shubhodeep1/coding-workflows\n"
		"[protocol \"file\"]\n\tallow = always\n",
		encoding="utf-8",
	)
	manifest = tmp / "manifest.json"
	manifest.write_text(json.dumps({"optional_copy_files": manifest_paths, **(manifest_extra or {})}), encoding="utf-8")
	runner_temp = tmp / "runner_temp"
	runner_temp.mkdir()
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k not in {"BASH_ENV", "ENV"}}
	env.pop("VALIDATE_AUTHORIZED_TARGET_SHA", None)
	env.pop("WORKFLOW_SUPPORT_SOURCE_REPO", None)
	env.update({
		"PATH": f"{bin_dir}:{os.environ['PATH']}",
		"GIT_CONFIG_GLOBAL": str(gitconfig),
		"GIT_CONFIG_NOSYSTEM": "1",
		"GITHUB_WORKSPACE": str(workspace),
		"GITHUB_REPOSITORY": repository,
		"GITHUB_SERVER_URL": "https://github.com",
		"GH_TOKEN": token,
		"WORKFLOW_SUPPORT_REF": support_ref or source_sha,
		"RUNNER_TEMP": str(runner_temp),
		# run_overlay_loader in stage_workflow_support.sh refuses to stage the
		# trusted overlay without these two; Actions sets them for CI, but the
		# validation container that runs this file as a repo check does not
		# (nightly gate run 37709707982, validate run 37709826220).
		"GITHUB_RUN_ID": "1",
		"GITHUB_RUN_ATTEMPT": "1",
		"GITHUB_ENV": str(tmp / "github_env"),
		"PYTHONDONTWRITEBYTECODE": "1",
	})
	env.update(extra_env or {})
	result = subprocess.run(
		["bash", str(helper), "validate", "--manifest", str(manifest)],
		cwd=workspace, env=env, capture_output=True, text=True, timeout=120,
	)
	return result, workspace


def test_self_repo_validation_templates_come_from_verified_support_commit() -> None:
	# Regression for #6578: an older integration-branch template ran the import
	# audit with the runner's Python; without the new copy path it still renders
	# that host command, while the trusted copy renders the container command.
	with tempfile.TemporaryDirectory() as tmpdir:
		for baseline in (True, False):
			fixture_root = Path(tmpdir) / ("baseline" if baseline else "fixed")
			result, workspace = _run_validate_staging(
				fixture_root,
				source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE},
				manifest_paths=[] if baseline else [_TEMPLATE_REL],
			)
			assert result.returncode == 0, result.stdout + result.stderr
			(workspace / "workflow-templates/validation-harness/_shared").mkdir(parents=True)
			validation_manifest = fixture_root / "validate.yml"
			validation_manifest.write_text(
				"type: python-repo-checks\nslots:\n  project_name: staging-regression\n  canary_tools: [python3]\n",
				encoding="utf-8",
			)
			rendered_root = fixture_root / "rendered"
			render_result = subprocess.run(
				[sys.executable, str(REPO_ROOT / "scripts/render_validation_templates.py"),
					"--manifest", str(validation_manifest),
					"--schema", str(REPO_ROOT / "scripts/templates/slot_manifest.schema.json"),
					"--templates-root", str(workspace / "workflow-templates/validation-harness"),
					"--output-root", str(rendered_root)],
				cwd=workspace, capture_output=True, text=True, timeout=30,
			)
			assert render_result.returncode == 0, render_result.stdout + render_result.stderr
			audit_text = (rendered_root / "tests/20_import_audit.sh").read_text(encoding="utf-8")
			if baseline:
				assert 'python3 "${SCRIPT_DIR}/_lib/import_audit.py"' in audit_text
				assert "docker compose" not in audit_text
			else:
				assert 'docker compose -f "${COMPOSE_FILE}" exec -T app python /tests/_lib/import_audit.py' in audit_text
				assert 'python3 "${SCRIPT_DIR}' not in audit_text
				assert f"VALIDATE_TRUSTED_TEMPLATE_OVERRIDE path={_TEMPLATE_REL}" in result.stdout
				assert "VALIDATE_TRUSTED_TEMPLATES staged=1" in result.stdout


def test_self_repo_validation_templates_fail_closed_without_trusted_commit() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE},
			manifest_paths=[_TEMPLATE_REL],
			support_ref="0" * 40,
			bin_shims={"sleep": _sleep_shim(Path(tmpdir) / "sleep.log")},
		)
		assert result.returncode != 0, result.stdout + result.stderr
		assert "::error::Trusted validation-harness templates are unavailable" in result.stderr
		assert (workspace / _TEMPLATE_REL).read_text(encoding="utf-8") == _STALE_HOST_TEMPLATE
		# A missing commit is not retried (#12049): one try, no wait.
		assert not (Path(tmpdir) / "sleep.log").exists()


# --- Issue #12049: checkout_support_ref retries a failed clone, prints git's
# scrubbed error on every failed try, and stays fail closed after 3 tries.

_RETRY_TOKEN = "ghs_testtoken0123456789"


def _flaky_git_shim(counter: Path, fail_count: int, token: str) -> str:
	real_git = shutil.which("git")
	assert real_git
	return textwrap.dedent(f"""\
		#!/usr/bin/env bash
		last="${{!#}}"
		if [ "${{1:-}}" = "clone" ] && [[ "${{last}}" == */trusted-templates ]]; then
			n=$(( $(cat '{counter}' 2>/dev/null || echo 0) + 1 ))
			echo "${{n}}" > '{counter}'
			if [ "${{n}}" -le {fail_count} ]; then
				echo "fatal: unable to access 'https://x-access-token:{token}@github.com/shubhodeep1/coding-workflows/': Could not resolve host: github.com" >&2
				echo "remote: bad credentials {token}" >&2
				exit 128
			fi
		fi
		exec '{real_git}' "$@"
		""")


def _sleep_shim(log: Path) -> str:
	return f"#!/usr/bin/env bash\necho \"$1\" >> '{log}'\nexit 0\n"


def _support_checkout_warnings(output: str) -> list[str]:
	return [line for line in output.splitlines() if "::warning::Support checkout of" in line]


def test_support_checkout_retries_after_one_failed_clone() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		tmp = Path(tmpdir)
		sleep_log = tmp / "sleep.log"
		result, workspace = _run_validate_staging(
			tmp / "fixture",
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE},
			manifest_paths=[_TEMPLATE_REL],
			bin_shims={
				"git": _flaky_git_shim(tmp / "clone_count", 1, "dummy"),
				"sleep": _sleep_shim(sleep_log),
			},
		)
		output = result.stdout + result.stderr
		assert result.returncode == 0, output
		assert "VALIDATE_TRUSTED_TEMPLATES staged=1" in result.stdout
		warnings = _support_checkout_warnings(output)
		assert len(warnings) == 1, output
		assert "failed (try 1/3)" in warnings[0]
		assert sleep_log.read_text(encoding="utf-8").split() == ["2"]
		assert (workspace / _TEMPLATE_REL).read_text(encoding="utf-8") == _TRUSTED_CONTAINER_TEMPLATE


def test_support_checkout_fails_closed_after_three_failed_tries() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		tmp = Path(tmpdir)
		sleep_log = tmp / "sleep.log"
		result, workspace = _run_validate_staging(
			tmp / "fixture",
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE},
			manifest_paths=[_TEMPLATE_REL],
			bin_shims={
				"git": _flaky_git_shim(tmp / "clone_count", 99, "dummy"),
				"sleep": _sleep_shim(sleep_log),
			},
		)
		output = result.stdout + result.stderr
		assert result.returncode != 0, output
		assert "::error::Trusted validation-harness templates are unavailable" in result.stderr
		warnings = _support_checkout_warnings(output)
		assert len(warnings) == 3, output
		for attempt, line in enumerate(warnings, start=1):
			assert f"failed (try {attempt}/3)" in line
			assert "Could not resolve host" in line
		waits = [int(value) for value in sleep_log.read_text(encoding="utf-8").split()]
		assert len(waits) == 2
		assert sum(waits) < 30
		assert (tmp / "clone_count").read_text(encoding="utf-8").strip() == "3"
		assert (workspace / _TEMPLATE_REL).read_text(encoding="utf-8") == _STALE_HOST_TEMPLATE


def test_support_checkout_warning_never_prints_token() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		tmp = Path(tmpdir)
		result, _ = _run_validate_staging(
			tmp / "fixture",
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE},
			manifest_paths=[_TEMPLATE_REL],
			token=_RETRY_TOKEN,
			bin_shims={
				"git": _flaky_git_shim(tmp / "clone_count", 99, _RETRY_TOKEN),
				"sleep": _sleep_shim(tmp / "sleep.log"),
			},
		)
		output = result.stdout + result.stderr
		assert result.returncode != 0, output
		assert _RETRY_TOKEN not in output
		warnings = _support_checkout_warnings(output)
		assert len(warnings) == 3, output
		for line in warnings:
			assert line.startswith("::warning::Support checkout of shubhodeep1/coding-workflows@")
			assert "<support-remote>" in line or "x-access-token:***@" in line
			assert "bad credentials ***" in line


def test_self_repo_validation_templates_fail_closed_on_missing_trusted_asset() -> None:
	missing_rel = "workflow-templates/validation-harness/python-repo-checks/tests/99_missing.sh.j2"
	with tempfile.TemporaryDirectory() as tmpdir:
		result, _ = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE},
			manifest_paths=[_TEMPLATE_REL, missing_rel],
		)
		assert result.returncode != 0, result.stdout + result.stderr
		assert f"Required trusted validation-harness template {missing_rel} is missing from" in result.stderr


def test_self_repo_validation_templates_reject_symlinked_destination() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		fixture_root = Path(tmpdir)
		outside_file = fixture_root / "outside.sh"
		outside_file.write_text("untouched\n", encoding="utf-8")
		result, workspace = _run_validate_staging(
			fixture_root,
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE},
			manifest_paths=[_TEMPLATE_REL],
			workspace_template_symlink=outside_file,
		)
		assert result.returncode != 0, result.stdout + result.stderr
		assert "::error::Refusing symlinked validation-harness template path" in result.stderr
		assert (workspace / _TEMPLATE_REL).is_symlink()
		assert outside_file.read_text(encoding="utf-8") == "untouched\n"


def test_self_repo_validation_templates_reject_directory_destination() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE},
			manifest_paths=[_TEMPLATE_REL],
			workspace_template_directory=True,
		)
		assert result.returncode != 0, result.stdout + result.stderr
		assert "::error::Refusing non-file validation-harness template path" in result.stderr
		assert (workspace / _TEMPLATE_REL).is_dir()
		assert list((workspace / _TEMPLATE_REL).iterdir()) == []


def test_consumer_validation_templates_keep_existing_copy_path() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE},
			manifest_paths=[_TEMPLATE_REL],
			repository="other/repo",
		)
		assert result.returncode == 0, result.stdout + result.stderr
		assert "VALIDATE_TRUSTED_TEMPLATE" not in result.stdout
		assert (workspace / _TEMPLATE_REL).read_text(encoding="utf-8") == _TRUSTED_CONTAINER_TEMPLATE


def test_stage_workflow_support_helper_routes_self_repo_templates_to_trusted_commit() -> None:
	helper = _helper_text()
	assert "stage_self_repo_validation_template_entry" in helper
	assert "workflow-templates/validation-harness/*" in helper
	assert 'checkout_support_ref "${ORIGINAL_SCRIPT_REF}" "${SUPPORT_STAGE_ROOT}/trusted-templates"' in helper


_RENDERER_REL = "scripts/render_validation_templates.py"
_STALE_RENDERER = "# stale renderer without the shell_quote filter\n"
_TRUSTED_RENDERER = "# trusted renderer\nenvironment.filters['shell_quote'] = shell_quote\n"
_RENDERER_MANIFEST = {"optional_preserve_scripts_before_templates": [_RENDERER_REL]}


def test_self_repo_validation_renderer_comes_from_the_templates_commit() -> None:
	# Run 37925800341 rendered main's 10_family_marker.sh.j2 (which uses the
	# shell_quote filter from #6569) with the integration branch's older
	# renderer, which the preserve rule had kept: "No filter named
	# 'shell_quote'", and project #6664 went ai:harness-broken. The renderer
	# now comes from the same verified support commit as the templates.
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE, _RENDERER_REL: _TRUSTED_RENDERER},
			manifest_paths=[_TEMPLATE_REL],
			workspace_files={_RENDERER_REL: _STALE_RENDERER},
			manifest_extra=_RENDERER_MANIFEST,
		)
		assert result.returncode == 0, result.stdout + result.stderr
		assert (workspace / _RENDERER_REL).read_text(encoding="utf-8") == _TRUSTED_RENDERER
		assert os.access(workspace / _RENDERER_REL, os.X_OK)
		assert f"VALIDATE_TRUSTED_RENDERER_OVERRIDE path={_RENDERER_REL}" in result.stdout
		assert f"VALIDATE_TRUSTED_RENDERER path={_RENDERER_REL} ref=" in result.stdout
		assert (workspace / _TEMPLATE_REL).read_text(encoding="utf-8") == _TRUSTED_CONTAINER_TEMPLATE


def test_self_repo_validation_renderer_fails_closed_when_the_trusted_copy_is_missing() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE},
			manifest_paths=[],
			workspace_files={_RENDERER_REL: _STALE_RENDERER},
			manifest_extra=_RENDERER_MANIFEST,
		)
		assert result.returncode != 0, result.stdout + result.stderr
		assert "::error::Required trusted validation renderer" in result.stderr
		assert (workspace / _RENDERER_REL).read_text(encoding="utf-8") == _STALE_RENDERER


def test_self_repo_validation_renderer_rejects_symlinked_parent_directory() -> None:
	# A checked-out `scripts` symlink must not let mkdir/cp write the trusted
	# renderer outside the validation workspace.
	with tempfile.TemporaryDirectory() as tmpdir:
		result, _workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE, _RENDERER_REL: _TRUSTED_RENDERER},
			manifest_paths=[_TEMPLATE_REL],
			workspace_files={_RENDERER_REL: _STALE_RENDERER},
			manifest_extra=_RENDERER_MANIFEST,
			workspace_scripts_symlink=True,
		)
		assert result.returncode != 0, result.stdout + result.stderr
		assert "symlinked validation renderer path" in result.stderr
		outside = Path(tmpdir) / "outside_scripts" / "render_validation_templates.py"
		assert outside.read_text(encoding="utf-8") == _STALE_RENDERER


def test_self_repo_validation_renderer_rejects_directory_destination() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE, _RENDERER_REL: _TRUSTED_RENDERER},
			manifest_paths=[_TEMPLATE_REL],
			workspace_files={_RENDERER_REL: _STALE_RENDERER},
			manifest_extra=_RENDERER_MANIFEST,
			workspace_renderer_directory=True,
		)
		assert result.returncode != 0, result.stdout + result.stderr
		assert "::error::Refusing non-file or symlinked validation renderer path" in result.stderr
		assert (workspace / _RENDERER_REL).is_dir()
		assert list((workspace / _RENDERER_REL).iterdir()) == []


def test_consumer_validation_renderer_comes_from_the_support_ref() -> None:
	# Issues #10812 / #10817 (re-issued as #10875): a consumer's own older
	# renderer was kept while its templates came from the support ref, so a
	# template using a newer filter failed with "No filter named
	# 'validate_env_literal'". The renderer now comes from the support ref too.
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE, _RENDERER_REL: _TRUSTED_RENDERER},
			manifest_paths=[_TEMPLATE_REL],
			workspace_files={_RENDERER_REL: _STALE_RENDERER},
			manifest_extra=_RENDERER_MANIFEST,
			repository="other/repo",
		)
		assert result.returncode == 0, result.stdout + result.stderr
		assert (workspace / _RENDERER_REL).read_text(encoding="utf-8") == _TRUSTED_RENDERER
		assert os.access(workspace / _RENDERER_REL, os.X_OK)
		assert f"VALIDATE_CONSUMER_RENDERER_OVERRIDE path={_RENDERER_REL}" in result.stdout
		assert f"VALIDATE_CONSUMER_RENDERER path={_RENDERER_REL} ref=" in result.stdout
		assert "VALIDATE_TRUSTED_RENDERER" not in result.stdout
		assert (workspace / _TEMPLATE_REL).read_text(encoding="utf-8") == _TRUSTED_CONTAINER_TEMPLATE
		gitignore = (workspace / "scripts" / ".gitignore").read_text(encoding="utf-8")
		assert "render_validation_templates.py" in gitignore.splitlines()


def test_consumer_validation_renderer_unchanged_copy_logs_no_override() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE, _RENDERER_REL: _TRUSTED_RENDERER},
			manifest_paths=[_TEMPLATE_REL],
			workspace_files={_RENDERER_REL: _TRUSTED_RENDERER},
			manifest_extra=_RENDERER_MANIFEST,
			repository="other/repo",
		)
		assert result.returncode == 0, result.stdout + result.stderr
		assert "VALIDATE_CONSUMER_RENDERER_OVERRIDE" not in result.stdout
		assert f"VALIDATE_CONSUMER_RENDERER path={_RENDERER_REL} ref=" in result.stdout
		assert (workspace / _RENDERER_REL).read_text(encoding="utf-8") == _TRUSTED_RENDERER


def test_consumer_validation_renderer_is_staged_when_missing() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE, _RENDERER_REL: _TRUSTED_RENDERER},
			manifest_paths=[_TEMPLATE_REL],
			manifest_extra=_RENDERER_MANIFEST,
			repository="other/repo",
		)
		assert result.returncode == 0, result.stdout + result.stderr
		assert (workspace / _RENDERER_REL).read_text(encoding="utf-8") == _TRUSTED_RENDERER
		assert os.access(workspace / _RENDERER_REL, os.X_OK)
		assert "VALIDATE_CONSUMER_RENDERER_OVERRIDE" not in result.stdout
		assert f"VALIDATE_CONSUMER_RENDERER path={_RENDERER_REL} ref=" in result.stdout


def test_consumer_validation_renderer_keeps_the_preserve_rule_when_the_ref_has_none() -> None:
	# A consumer pinned to an older support ref without a renderer keeps the
	# earlier preserve rule instead of failing.
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE},
			manifest_paths=[_TEMPLATE_REL],
			workspace_files={_RENDERER_REL: _STALE_RENDERER},
			manifest_extra=_RENDERER_MANIFEST,
			repository="other/repo",
		)
		assert result.returncode == 0, result.stdout + result.stderr
		assert "VALIDATE_CONSUMER_RENDERER" not in result.stdout
		assert "VALIDATE_TRUSTED_RENDERER" not in result.stdout
		assert (workspace / _RENDERER_REL).read_text(encoding="utf-8") == _STALE_RENDERER


def test_consumer_validation_renderer_rejects_symlinked_parent_directory() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		result, _workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE, _RENDERER_REL: _TRUSTED_RENDERER},
			manifest_paths=[_TEMPLATE_REL],
			workspace_files={_RENDERER_REL: _STALE_RENDERER},
			manifest_extra=_RENDERER_MANIFEST,
			repository="other/repo",
			workspace_scripts_symlink=True,
		)
		assert result.returncode != 0, result.stdout + result.stderr
		assert "symlinked validation renderer path" in result.stderr
		outside = Path(tmpdir) / "outside_scripts" / "render_validation_templates.py"
		assert outside.read_text(encoding="utf-8") == _STALE_RENDERER


def test_consumer_validation_renderer_older_pin_rejects_symlinked_parent_directory() -> None:
	# The older-pin fallback (no renderer on the support ref) used to chmod
	# through a symlinked destination and leave it for the host to run; the
	# destination guard now runs before that fallback too.
	with tempfile.TemporaryDirectory() as tmpdir:
		result, _workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE},
			manifest_paths=[_TEMPLATE_REL],
			workspace_files={_RENDERER_REL: _STALE_RENDERER},
			manifest_extra=_RENDERER_MANIFEST,
			repository="other/repo",
			workspace_scripts_symlink=True,
		)
		assert result.returncode != 0, result.stdout + result.stderr
		assert "symlinked validation renderer path" in result.stderr
		outside = Path(tmpdir) / "outside_scripts" / "render_validation_templates.py"
		assert outside.read_text(encoding="utf-8") == _STALE_RENDERER
		assert not os.access(outside, os.X_OK)


def test_consumer_validation_renderer_rejects_directory_destination() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE, _RENDERER_REL: _TRUSTED_RENDERER},
			manifest_paths=[_TEMPLATE_REL],
			workspace_files={_RENDERER_REL: _STALE_RENDERER},
			manifest_extra=_RENDERER_MANIFEST,
			repository="other/repo",
			workspace_renderer_directory=True,
		)
		assert result.returncode != 0, result.stdout + result.stderr
		assert "::error::Refusing non-file or symlinked validation renderer path" in result.stderr
		assert (workspace / _RENDERER_REL).is_dir()
		assert list((workspace / _RENDERER_REL).iterdir()) == []


def test_stage_workflow_support_helper_routes_consumer_renderer_to_the_support_ref() -> None:
	helper = _helper_text()
	assert "stage_consumer_validation_renderer_entry" in helper
	assert "VALIDATE_CONSUMER_RENDERER_OVERRIDE path=" in helper
	assert "VALIDATE_CONSUMER_RENDERER path=" in helper
	assert "::error::Failed to stage validation renderer" in helper


def test_explicit_target_validation_renderer_keeps_the_preserve_rule() -> None:
	# An explicit target (VALIDATE_AUTHORIZED_TARGET_SHA set) never took the
	# self-repo trusted-template path; the renderer follows the same rule and
	# the pre-existing preserve branch copies it from the support ref.
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE, _RENDERER_REL: _TRUSTED_RENDERER},
			manifest_paths=[],
			workspace_files={_RENDERER_REL: _STALE_RENDERER},
			manifest_extra=_RENDERER_MANIFEST,
			extra_env={"VALIDATE_AUTHORIZED_TARGET_SHA": "0" * 40},
		)
		assert result.returncode == 0, result.stdout + result.stderr
		assert "VALIDATE_TRUSTED_RENDERER" not in result.stdout
		assert (workspace / _RENDERER_REL).read_text(encoding="utf-8") == _TRUSTED_RENDERER


def test_stage_workflow_support_helper_routes_self_repo_renderer_to_trusted_commit() -> None:
	helper = _helper_text()
	assert "stage_self_repo_validation_renderer_entry" in helper
	assert '[ "${repo_path}" = "scripts/render_validation_templates.py" ]' in helper
	assert "VALIDATE_TRUSTED_RENDERER_OVERRIDE path=" in helper


_SAFETY_ASSETS = (
	"scripts/templates/slot_manifest.schema.json",
	"scripts/validation_harness_sandbox.sh",
	"scripts/validate_driver.sh",
	"scripts/validate_process.sh",
)
_SAFETY_MANIFEST = {"self_repo_trusted_support_files": list(_SAFETY_ASSETS)}
_SAFETY_TESTS = (
	"tests/test_render_validation_templates_shell_quoting.py",
	"tests/test_validation_harness_sandbox.py",
	"tests/test_validate_driver_credential_scrub.py",
)


def _trusted_safety(rel: str) -> str:
	return f"# trusted {rel}\n"


def _stale_safety(rel: str) -> str:
	return f"# stale integration copy of {rel}\n"


def test_self_repo_validation_safety_assets_come_from_verified_support_commit() -> None:
	# Issue #6865: an integration checkout supplied its own validate_process.sh,
	# credential scrub, sandbox and slot schema to its own validation run.
	with tempfile.TemporaryDirectory() as tmpdir:
		for baseline in (True, False):
			result, workspace = _run_validate_staging(
				Path(tmpdir) / ("baseline" if baseline else "fixed"),
				source_files={
					_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE,
					_RENDERER_REL: _TRUSTED_RENDERER,
					**{rel: _trusted_safety(rel) for rel in _SAFETY_ASSETS},
				},
				manifest_paths=[_TEMPLATE_REL],
				workspace_files={_RENDERER_REL: _STALE_RENDERER, **{rel: _stale_safety(rel) for rel in _SAFETY_ASSETS}},
				manifest_extra={} if baseline else {**_RENDERER_MANIFEST, **_SAFETY_MANIFEST},
			)
			assert result.returncode == 0, result.stdout + result.stderr
			for rel in _SAFETY_ASSETS:
				content = (workspace / rel).read_text(encoding="utf-8")
				if baseline:
					assert content == _stale_safety(rel)
				else:
					assert content == _trusted_safety(rel)
					assert f"VALIDATE_TRUSTED_SUPPORT_OVERRIDE path={rel} ref=" in result.stdout
			if baseline:
				assert "VALIDATE_TRUSTED_SUPPORT" not in result.stdout
				continue
			assert "VALIDATE_TRUSTED_SUPPORT staged=4 ref=" in result.stdout
			for rel in _SAFETY_ASSETS:
				assert os.access(workspace / rel, os.X_OK) == rel.endswith(".sh")
			assert (workspace / _RENDERER_REL).read_text(encoding="utf-8") == _TRUSTED_RENDERER


def test_self_repo_validation_safety_assets_fail_closed_when_the_trusted_copy_is_missing() -> None:
	missing = "scripts/validate_driver.sh"
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={rel: _trusted_safety(rel) for rel in _SAFETY_ASSETS if rel != missing},
			manifest_paths=[],
			workspace_files={rel: _stale_safety(rel) for rel in _SAFETY_ASSETS},
			manifest_extra=_SAFETY_MANIFEST,
		)
		assert result.returncode != 0, result.stdout + result.stderr
		assert f"::error::Required trusted validation safety asset {missing} is missing from" in result.stderr
		assert (workspace / missing).read_text(encoding="utf-8") == _stale_safety(missing)


def test_self_repo_validation_safety_assets_fail_closed_without_trusted_commit() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={rel: _trusted_safety(rel) for rel in _SAFETY_ASSETS},
			manifest_paths=[],
			workspace_files={rel: _stale_safety(rel) for rel in _SAFETY_ASSETS},
			manifest_extra=_SAFETY_MANIFEST,
			support_ref="0" * 40,
		)
		assert result.returncode != 0, result.stdout + result.stderr
		for rel in _SAFETY_ASSETS:
			assert (workspace / rel).read_text(encoding="utf-8") == _stale_safety(rel)


def test_self_repo_validation_safety_assets_reject_symlinked_destination() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		result, _workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={rel: _trusted_safety(rel) for rel in _SAFETY_ASSETS},
			manifest_paths=[],
			workspace_files={rel: _stale_safety(rel) for rel in _SAFETY_ASSETS},
			manifest_extra=_SAFETY_MANIFEST,
			workspace_scripts_symlink=True,
		)
		assert result.returncode != 0, result.stdout + result.stderr
		assert "::error::Refusing non-file or symlinked validation safety asset path" in result.stderr
		outside = Path(tmpdir) / "outside_scripts"
		for rel in _SAFETY_ASSETS:
			assert (outside / rel.removeprefix("scripts/")).read_text(encoding="utf-8") == _stale_safety(rel)


def test_self_repo_validation_safety_assets_reject_directory_destination() -> None:
	target = "scripts/validate_process.sh"
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={rel: _trusted_safety(rel) for rel in _SAFETY_ASSETS},
			manifest_paths=[],
			workspace_files={f"{target}/keep": "x\n"},
			manifest_extra={"self_repo_trusted_support_files": [target]},
		)
		assert result.returncode != 0, result.stdout + result.stderr
		assert "::error::Refusing non-file or symlinked validation safety asset path" in result.stderr
		assert (workspace / target).is_dir()


def test_self_repo_validation_safety_assets_reject_paths_outside_scripts() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		result, _workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={"agents.md": "x\n"},
			manifest_paths=[],
			manifest_extra={"self_repo_trusted_support_files": ["agents.md", "scripts/../agents.md"]},
		)
		assert result.returncode != 0, result.stdout + result.stderr
		assert "is not a validation safety asset under scripts/" in result.stderr


def test_consumer_and_explicit_target_skip_trusted_safety_pass() -> None:
	for label, kwargs in (
		("consumer", {"repository": "other/repo"}),
		("explicit", {"extra_env": {"VALIDATE_AUTHORIZED_TARGET_SHA": "0" * 40}}),
	):
		with tempfile.TemporaryDirectory() as tmpdir:
			result, _workspace = _run_validate_staging(
				Path(tmpdir) / label,
				source_files={rel: _trusted_safety(rel) for rel in _SAFETY_ASSETS},
				manifest_paths=[],
				workspace_files={rel: _stale_safety(rel) for rel in _SAFETY_ASSETS},
				manifest_extra=_SAFETY_MANIFEST,
				**kwargs,
			)
			assert result.returncode == 0, label + result.stdout + result.stderr
			assert "VALIDATE_TRUSTED_SUPPORT" not in result.stdout, label


def test_validate_manifest_lists_trusted_safety_assets_and_helper_gates_the_pass() -> None:
	wf = _workflow_text()
	block = wf.split('"self_repo_trusted_support_files": [', 1)[1].split("]", 1)[0]
	assert re.findall(r'"([^"]+)"', block) == list(_SAFETY_ASSETS)
	helper = _helper_text()
	assert 'json_array_lines "self_repo_trusted_support_files"' in helper
	assert 'if [ "${IS_SELF_REPO}" != "true" ] || [ -n "${VALIDATE_AUTHORIZED_TARGET_SHA:-}" ]; then' in helper
	assert "stage_self_repo_validation_safety_entry" in helper
	assert "VALIDATE_TRUSTED_SUPPORT_OVERRIDE path=" in helper


def test_validation_security_tests_run_in_ci_and_both_release_gates() -> None:
	workflows = REPO_ROOT / ".github" / "workflows"
	for gate in ("test-and-mark-stable.yml", "mark-stable.yml"):
		text = (workflows / gate).read_text(encoding="utf-8")
		assert any(all(t in line for t in _SAFETY_TESTS) for line in text.splitlines()), gate
	ci = (workflows / "ci.yml").read_text(encoding="utf-8")
	for test_file in _SAFETY_TESTS:
		assert test_file in ci, test_file


# Q39: C (item 10): the renderer fix generalised to the harness infrastructure.
# Project #6664 revalidated with its integration branch's
# validation_harness_sandbox.sh, which predated the rootless-package fix
# (#6959), and could not provision the sandbox.
_SANDBOX_REL = "scripts/validation_harness_sandbox.sh"
_STALE_SANDBOX = "#!/usr/bin/env bash\n# stale sandbox without install_rootless_packages\n"
_TRUSTED_SANDBOX = "#!/usr/bin/env bash\ninstall_rootless_packages() { :; }\n"
_TRUSTED_SUPPORT_MANIFEST = {"self_repo_trusted_scripts": [_SANDBOX_REL]}


def test_self_repo_harness_infrastructure_comes_from_the_verified_support_commit() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE, _SANDBOX_REL: _TRUSTED_SANDBOX},
			manifest_paths=[_TEMPLATE_REL],
			workspace_files={_SANDBOX_REL: _STALE_SANDBOX},
			manifest_extra=_TRUSTED_SUPPORT_MANIFEST,
		)
		assert result.returncode == 0, result.stdout + result.stderr
		assert (workspace / _SANDBOX_REL).read_text(encoding="utf-8") == _TRUSTED_SANDBOX
		assert os.access(workspace / _SANDBOX_REL, os.X_OK)
		assert f"VALIDATE_TRUSTED_SUPPORT_OVERRIDE path={_SANDBOX_REL}" in result.stdout
		assert f"VALIDATE_TRUSTED_SUPPORT path={_SANDBOX_REL} ref=" in result.stdout


def test_self_repo_harness_infrastructure_unchanged_copy_logs_no_override() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE, _SANDBOX_REL: _TRUSTED_SANDBOX},
			manifest_paths=[_TEMPLATE_REL],
			workspace_files={_SANDBOX_REL: _TRUSTED_SANDBOX},
			manifest_extra=_TRUSTED_SUPPORT_MANIFEST,
		)
		assert result.returncode == 0, result.stdout + result.stderr
		assert "VALIDATE_TRUSTED_SUPPORT_OVERRIDE" not in result.stdout
		assert f"VALIDATE_TRUSTED_SUPPORT path={_SANDBOX_REL} ref=" in result.stdout


def test_self_repo_harness_infrastructure_fails_closed_when_the_trusted_copy_is_missing() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		result, workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE},
			manifest_paths=[_TEMPLATE_REL],
			workspace_files={_SANDBOX_REL: _STALE_SANDBOX},
			manifest_extra=_TRUSTED_SUPPORT_MANIFEST,
		)
		assert result.returncode != 0, result.stdout + result.stderr
		assert f"::error::Required trusted validation support script {_SANDBOX_REL} is missing from" in result.stderr
		assert (workspace / _SANDBOX_REL).read_text(encoding="utf-8") == _STALE_SANDBOX


def test_self_repo_harness_infrastructure_refuses_paths_outside_scripts() -> None:
	for bad_path in ("workflow-templates/x.sh", "scripts/../x.sh", "scripts//x.sh"):
		with tempfile.TemporaryDirectory() as tmpdir:
			result, _workspace = _run_validate_staging(
				Path(tmpdir),
				source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE},
				manifest_paths=[_TEMPLATE_REL],
				manifest_extra={"self_repo_trusted_scripts": [bad_path]},
			)
			assert result.returncode != 0, result.stdout + result.stderr
			assert "::error::Refusing" in result.stderr and bad_path in result.stderr, bad_path


def test_self_repo_harness_infrastructure_rejects_symlinked_parent_directory() -> None:
	with tempfile.TemporaryDirectory() as tmpdir:
		result, _workspace = _run_validate_staging(
			Path(tmpdir),
			source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE, _SANDBOX_REL: _TRUSTED_SANDBOX},
			manifest_paths=[_TEMPLATE_REL],
			workspace_files={_SANDBOX_REL: _STALE_SANDBOX},
			manifest_extra=_TRUSTED_SUPPORT_MANIFEST,
			workspace_scripts_symlink=True,
		)
		assert result.returncode != 0, result.stdout + result.stderr
		assert "symlinked validation support path" in result.stderr
		assert (Path(tmpdir) / "outside_scripts" / "validation_harness_sandbox.sh").read_text(encoding="utf-8") == _STALE_SANDBOX


def test_consumer_and_explicit_target_runs_keep_their_support_staging() -> None:
	for extra in ({"repository": "other/repo"}, {"extra_env": {"VALIDATE_AUTHORIZED_TARGET_SHA": "0" * 40}}):
		with tempfile.TemporaryDirectory() as tmpdir:
			result, _workspace = _run_validate_staging(
				Path(tmpdir),
				source_files={_TEMPLATE_REL: _TRUSTED_CONTAINER_TEMPLATE, _SANDBOX_REL: _TRUSTED_SANDBOX},
				manifest_paths=[],
				workspace_files={_SANDBOX_REL: _STALE_SANDBOX},
				manifest_extra=_TRUSTED_SUPPORT_MANIFEST,
				**extra,
			)
			assert result.returncode == 0, result.stdout + result.stderr
			assert "VALIDATE_TRUSTED_SUPPORT" not in result.stdout, extra


def test_validate_workflow_lists_the_trusted_harness_infrastructure() -> None:
	wf = _workflow_text()
	manifest = wf.split("cat > \"${manifest_path}\" <<'EOF'", 1)[1].split("\n          EOF", 1)[0]
	data = json.loads(manifest)
	assert data["self_repo_trusted_scripts"] == [
		"scripts/validation_harness_sandbox.sh",
		"scripts/codex_isolated_workspace.py",
		"scripts/validate_driver.sh",
	]
	staged = set(data["required_scripts"]) | set(data["required_remote_when_external_scripts"])
	for path in data["self_repo_trusted_scripts"]:
		assert path in staged, path
		assert (REPO_ROOT / path).is_file(), path
	helper = _helper_text()
	assert 'done < <(json_array_lines "self_repo_trusted_scripts")' in helper


# --- Harness-owned validation failures (docs/plans/validation-failure-harness-routing-plan.md, Phase 1)


def _heal_report_job_text() -> str:
	wf = _workflow_text()
	assert wf.count(HEAL_REPORT_JOB_HEADER) == 1
	return wf.split(HEAL_REPORT_JOB_HEADER, 1)[1]


def _heal_report_step_blocks() -> list[str]:
	steps_text = _heal_report_job_text().split("\n    steps:\n", 1)[1]
	return [block for block in re.split(r"\n(?=      - name: )", steps_text) if "      - name: " in block]


def _named_block(blocks: list[str], name: str) -> str:
	matches = [block for block in blocks if block.lstrip("\n").startswith(f"      - name: {name}\n")]
	assert len(matches) == 1, name
	return matches[0]


def _block_run_script(block: str) -> str:
	return textwrap.dedent(block.split("        run: |\n", 1)[1])


HARNESS_STEP_OUTPUTS = ("failure_owner", "harness_report", "harness_stage", "harness_reason", "harness_fp")
EXISTING_OUTPUTS = ("status", "raw_status", "summary", "failure_summary", "status_file", "metadata_file")


def test_heal_report_job_needs_condition_and_permissions() -> None:
	job = _heal_report_job_text()
	header = job.split("\n    steps:\n", 1)[0]
	assert "\n    needs: validate\n" in header
	condition = header.split("\n    if: >-\n", 1)[1].split("\n    runs-on:", 1)[0]
	for fragment in (
		"always()",
		"needs.validate.result == 'failure'",
		"needs.validate.outputs.harness_report == 'true'",
		"inputs.tracking_issue != '' && inputs.tracking_issue != '0'",
		"!contains(fromJson('[\"false\"]'), vars.WORKFLOW_HEAL_ENABLED)",
		"!contains(fromJson('[\"false\"]'), vars.VALIDATION_HARNESS_HEAL_ENABLED)",
	):
		assert fragment in condition, fragment
	assert "\n    timeout-minutes: 10\n" in header
	# Only the OIDC token for the report identity; GH_PAT does the work.
	assert "\n    permissions:\n      id-token: write\n    env:\n" in header
	assert header.count("permissions:") == 1
	for line in (
		"      GH_TOKEN: ${{ secrets.GH_PAT }}",
		"      WORKFLOW_HEAL_ENABLED: ${{ vars.WORKFLOW_HEAL_ENABLED || 'true' }}",
		"      VALIDATION_HARNESS_HEAL_ENABLED: ${{ vars.VALIDATION_HARNESS_HEAL_ENABLED || 'true' }}",
		"      WORKFLOW_HEAL_PHASE: validate",
		"      WORKFLOW_HEAL_ISSUE_NUMBER: ${{ inputs.tracking_issue }}",
		"      WORKFLOW_HEAL_VALIDATION_STAGE: ${{ needs.validate.outputs.harness_stage }}",
		"      WORKFLOW_HEAL_VALIDATION_REASON: ${{ needs.validate.outputs.harness_reason }}",
		"      WORKFLOW_HEAL_VALIDATION_FP: ${{ needs.validate.outputs.harness_fp }}",
		"      VALIDATION_SIGNATURE_B64: ${{ needs.validate.outputs.harness_signature_b64 }}",
	):
		assert f"\n{line}\n" in header, line
	names = [block.lstrip("\n").split("\n", 1)[0] for block in _heal_report_step_blocks()]
	assert names == [
		"      - name: Resolve workflow support ref",
		"      - name: Checkout workflow support source",
		"      - name: Report the harness-owned validation failure to workflow failure heal",
	]
	checkout = _named_block(_heal_report_step_blocks(), "Checkout workflow support source")
	for line in (
		"          repository: shubhodeep1/coding-workflows",
		"          ref: ${{ env.SCRIPT_REF }}",
		"          path: .codex-workflow-src",
		"          persist-credentials: false",
		"          sparse-checkout: scripts",
	):
		assert f"\n{line}\n" in checkout + "\n", line
	report = _named_block(_heal_report_step_blocks(), "Report the harness-owned validation failure to workflow failure heal")
	assert "${{" not in report
	script = _block_run_script(report)
	assert '=~ ^[0-9a-f]{40}$ ]]' in script and "git -C .codex-workflow-src rev-parse HEAD" in script and '"${SCRIPT_REF}"' in script
	resolve = _named_block(_heal_report_step_blocks(), "Resolve workflow support ref")
	assert r"coding-workflows/\.github/workflows/validate\.yml@[0-9a-f]{40}$" in resolve
	assert r"coding-workflows/\.github/workflows/validate\.yml@refs/heads/promote-candidate$" in resolve
	assert "implement\\.yml" not in resolve


def test_validate_outputs_carry_harness_ownership_additively() -> None:
	wf = _workflow_text()
	call_outputs = wf.split("\n    outputs:\n", 1)[1].split("\nenv:\n", 1)[0]
	job_outputs = wf.split("\n  validate:\n", 1)[1].split("\n    outputs:\n", 1)[1].split("\n\n", 1)[0]
	for name in EXISTING_OUTPUTS:
		assert f"        value: ${{{{ jobs.validate.outputs.{name} }}}}" in call_outputs, name
		assert f"      {name}: ${{{{ steps.collect_status.outputs.{name} }}}}" in job_outputs, name
	for name in HARNESS_STEP_OUTPUTS:
		assert f"\n      {name}:\n" in call_outputs, name
		assert f"        value: ${{{{ jobs.validate.outputs.{name} }}}}" in call_outputs, name
		assert f"      {name}: ${{{{ steps.collect_status.outputs.{name} }}}}" in job_outputs, name
	# The signature is internal to the run: a job output, not a workflow_call output.
	assert "      harness_signature_b64: ${{ steps.collect_status.outputs.harness_signature_b64 }}" in job_outputs
	assert "harness_signature_b64" not in call_outputs
	collect = _step_block("collect_status")
	for name in HARNESS_STEP_OUTPUTS + ("harness_signature_b64",):
		assert f'            echo "{name}=${{{name}}}"' in collect, name


def test_validate_step_passes_harness_heal_switch_and_stages_heal_helpers() -> None:
	run_step = _step_block("validate_run")
	assert "          VALIDATION_HARNESS_HEAL_ENABLED: ${{ vars.VALIDATION_HARNESS_HEAL_ENABLED || 'true' }}\n" in run_step
	support = _step_block("support_staging")
	preserve = support.split('"optional_preserve_scripts_after_schemas": [', 1)[1].split("]", 1)[0]
	assert '"scripts/workflow_failure_heal.py"' in preserve
	assert '"scripts/build_sync_manifest.py"' in preserve
	assert 'echo "VALIDATE_SUPPORT_SHA sha=${support_sha}"' in support
	assert 'echo "VALIDATE_SUPPORT_SHA=${support_sha}" >> "$GITHUB_ENV"' in support
	# The existing support-ref log line is unchanged and comes first.
	support_ref_line = 'echo "VALIDATE_SUPPORT_REF ref=${helper_ref} workflow_ref=${validate_workflow_ref:-unknown}"'
	assert support_ref_line in support
	assert support.index(support_ref_line) < support.index("VALIDATE_SUPPORT_SHA sha=")
	# Only after the checkout is verified as the pinned commit.
	assert support.index("is not the pinned commit") < support.index("VALIDATE_SUPPORT_SHA sha=")


def _run_collect_status(tmp: Path, status: dict | None, signature: bytes | None = None, symlink: bool = False) -> dict[str, str]:
	script = _block_run_script(_step_block("collect_status"))
	assert "${{" not in script
	runtime = tmp / "runtime"
	runtime.mkdir()
	if status is not None:
		(runtime / "validation_status.json").write_text(json.dumps(status), encoding="utf-8")
	signature_path = runtime / "validation_harness_signature.txt"
	if signature is not None:
		if symlink:
			target = tmp / "elsewhere.txt"
			target.write_bytes(signature)
			signature_path.symlink_to(target)
		else:
			signature_path.write_bytes(signature)
	output = tmp / "github_output"
	output.write_text("", encoding="utf-8")
	env = {**os.environ, "RUNTIME_DIR": str(runtime), "GITHUB_OUTPUT": str(output)}
	subprocess.run(["bash", "-c", script], env=env, check=True, capture_output=True, text=True)
	return dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines() if "=" in line)


def test_collect_status_validates_harness_fields_and_fails_closed() -> None:
	import base64

	if shutil.which("jq") is None:
		print("SKIP test_collect_status_validates_harness_fields_and_fails_closed: jq is not installed")
		return
	fp = "ab" * 32
	good = {
		"status": "fail",
		"raw_status": "harness_error",
		"summary": "s",
		"failure_summary": "f",
		"failure_owner": "harness",
		"harness_report": True,
		"harness_stage": "canary",
		"harness_reason": "canary_failed",
		"harness_fp": fp,
	}
	signature = b"canary failed: exit 2\nline two\n"
	with tempfile.TemporaryDirectory() as raw:
		out = _run_collect_status(Path(raw), good, signature)
	assert out["failure_owner"] == "harness" and out["harness_report"] == "true"
	assert (out["harness_stage"], out["harness_reason"], out["harness_fp"]) == ("canary", "canary_failed", fp)
	assert base64.b64decode(out["harness_signature_b64"]) == signature
	assert out["status"] == "fail"
	with tempfile.TemporaryDirectory() as raw:
		out = _run_collect_status(Path(raw), {**good, "failure_owner": "mixed"}, signature)
	assert out["harness_report"] == "true"
	cases = (
		({**good, "harness_fp": "XYZ"}, signature, False, "harness"),
		({**good, "failure_owner": "project"}, signature, False, "project"),
		({**good, "failure_owner": "root;rm -rf"}, signature, False, "none"),
		({**good, "harness_report": "true"}, signature, False, "harness"),
		({**good, "harness_stage": "Bad Stage"}, signature, False, "harness"),
	)
	for status, sig, symlink, owner in cases:
		with tempfile.TemporaryDirectory() as raw:
			out = _run_collect_status(Path(raw), status, sig, symlink)
		assert out["harness_report"] == "false", status
		assert out["failure_owner"] == owner, status
		assert out["harness_signature_b64"] == "", status
	with tempfile.TemporaryDirectory() as raw:
		out = _run_collect_status(Path(raw), good, signature, symlink=True)
	assert out["harness_report"] == "true" and out["harness_signature_b64"] == ""
	with tempfile.TemporaryDirectory() as raw:
		out = _run_collect_status(Path(raw), good, b"x" * 1025)
	assert out["harness_signature_b64"] == ""
	# A missing status file keeps the existing error fallback and reports nothing.
	with tempfile.TemporaryDirectory() as raw:
		out = _run_collect_status(Path(raw), None)
	assert (out["status"], out["raw_status"]) == ("error", "codex_failure")
	assert out["failure_owner"] == "none" and out["harness_report"] == "false" and out["harness_fp"] == ""


def _run_heal_report_step(tmp: Path, signature_b64: str, script_ref: str | None = None) -> tuple[subprocess.CompletedProcess, dict[str, str]]:
	script = _block_run_script(_named_block(_heal_report_step_blocks(), "Report the harness-owned validation failure to workflow failure heal"))
	support = tmp / ".codex-workflow-src"
	(support / "scripts").mkdir(parents=True)
	record = tmp / "reporter_env.txt"
	reporter = support / "scripts" / "workflow_failure_heal_phase_report.sh"
	reporter.write_text(
		"#!/usr/bin/env bash\n"
		f"out={record}\n"
		': > "${out}"\n'
		'for name in WORKFLOW_HEAL_PHASE WORKFLOW_HEAL_VALIDATION_SIGNATURE_FILE RUNTIME_DIR REPORT_WRAPPER_SHA; do\n'
		'  printf "%s=%s\\n" "${name}" "${!name:-}" >> "${out}"\n'
		"done\n"
		'if [ -n "${WORKFLOW_HEAL_VALIDATION_SIGNATURE_FILE:-}" ]; then printf "SIG=%s\\n" "$(base64 -w0 < "${WORKFLOW_HEAL_VALIDATION_SIGNATURE_FILE}")" >> "${out}"; fi\n',
		encoding="utf-8",
	)
	_git(support, "init", "-q")
	_git(support, "add", "scripts")
	_git(support, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "c")
	head = _git(support, "rev-parse", "HEAD")
	env = {
		**os.environ,
		"GIT_CONFIG_GLOBAL": os.devnull,
		"SCRIPT_REF": script_ref if script_ref is not None else head,
		"RUNNER_TEMP": str(tmp / "runner-temp"),
		"WORKFLOW_HEAL_PHASE": "validate",
		"VALIDATION_SIGNATURE_B64": signature_b64,
	}
	env.pop("GIT_DIR", None)
	env.pop("GIT_WORK_TREE", None)
	result = subprocess.run(["bash", "-c", script], cwd=tmp, env=env, capture_output=True, text=True)
	values: dict[str, str] = {}
	if record.exists():
		values = dict(line.split("=", 1) for line in record.read_text(encoding="utf-8").splitlines() if "=" in line)
	values["_HEAD"] = head
	return result, values


def test_heal_report_step_decodes_signature_and_checks_the_pin() -> None:
	import base64

	signature = b"stage failed\nwith detail\n"
	encoded = base64.b64encode(signature).decode()
	with tempfile.TemporaryDirectory() as raw:
		result, values = _run_heal_report_step(Path(raw), encoded)
		assert result.returncode == 0, result.stderr
		assert values["WORKFLOW_HEAL_PHASE"] == "validate"
		assert values["REPORT_WRAPPER_SHA"] == values["_HEAD"]
		assert values["RUNTIME_DIR"].endswith("/runner-temp/workflow-heal-phase-report")
		assert values["WORKFLOW_HEAL_VALIDATION_SIGNATURE_FILE"].startswith(values["RUNTIME_DIR"])
		assert base64.b64decode(values["SIG"]) == signature
	with tempfile.TemporaryDirectory() as raw:
		result, values = _run_heal_report_step(Path(raw), "$(touch pwned)AAAA")
		assert result.returncode == 0, result.stderr
		assert values["WORKFLOW_HEAL_VALIDATION_SIGNATURE_FILE"] == ""
		assert "SIG" not in values
		assert not (Path(raw) / "pwned").exists()
	with tempfile.TemporaryDirectory() as raw:
		result, values = _run_heal_report_step(Path(raw), encoded, script_ref="2" * 40)
		assert result.returncode == 0, result.stderr
		assert "WORKFLOW_HEAL_PHASE_REPORT skip reason=support_ref_mismatch" in result.stdout
		assert "WORKFLOW_HEAL_PHASE" not in values


def main() -> int:
	test_validate_workflow_bootstrap_uses_shared_helper_and_lists_template_assets()
	test_validate_workflow_bootstrap_lists_prompt_assembly_assets()
	test_stage_workflow_support_helper_runs_overlay_loader_for_validate()
	test_overlay_loader_runs_helper_copy_not_older_target_copy()
	test_stage_workflow_support_helper_uses_portable_copy_guard_and_optional_main_checkout()
	test_validate_workflow_passes_template_default_env()
	test_renderer_dependency_step_isolates_workspace_imports_and_shell_startup()
	test_renderer_dependency_preflight_blocks_rendering()
	test_renderer_dependency_step_runs_after_unrelated_earlier_failure()
	test_renderer_dependency_step_checks_renderer_in_workspace_path()
	test_skipped_renderer_preparation_surfaces_dependency_failure()
	test_self_repo_validation_templates_come_from_verified_support_commit()
	test_self_repo_validation_templates_fail_closed_without_trusted_commit()
	test_self_repo_validation_templates_fail_closed_on_missing_trusted_asset()
	test_self_repo_validation_templates_reject_symlinked_destination()
	test_self_repo_validation_templates_reject_directory_destination()
	test_consumer_validation_templates_keep_existing_copy_path()
	test_stage_workflow_support_helper_routes_self_repo_templates_to_trusted_commit()
	test_self_repo_validation_renderer_comes_from_the_templates_commit()
	test_self_repo_validation_renderer_fails_closed_when_the_trusted_copy_is_missing()
	test_self_repo_validation_renderer_rejects_symlinked_parent_directory()
	test_self_repo_validation_renderer_rejects_directory_destination()
	test_consumer_validation_renderer_comes_from_the_support_ref()
	test_consumer_validation_renderer_unchanged_copy_logs_no_override()
	test_consumer_validation_renderer_is_staged_when_missing()
	test_consumer_validation_renderer_keeps_the_preserve_rule_when_the_ref_has_none()
	test_consumer_validation_renderer_rejects_symlinked_parent_directory()
	test_consumer_validation_renderer_older_pin_rejects_symlinked_parent_directory()
	test_consumer_validation_renderer_rejects_directory_destination()
	test_stage_workflow_support_helper_routes_consumer_renderer_to_the_support_ref()
	test_explicit_target_validation_renderer_keeps_the_preserve_rule()
	test_stage_workflow_support_helper_routes_self_repo_renderer_to_trusted_commit()
	test_self_repo_validation_safety_assets_come_from_verified_support_commit()
	test_self_repo_validation_safety_assets_fail_closed_when_the_trusted_copy_is_missing()
	test_self_repo_validation_safety_assets_fail_closed_without_trusted_commit()
	test_self_repo_validation_safety_assets_reject_symlinked_destination()
	test_self_repo_validation_safety_assets_reject_directory_destination()
	test_self_repo_validation_safety_assets_reject_paths_outside_scripts()
	test_consumer_and_explicit_target_skip_trusted_safety_pass()
	test_validate_manifest_lists_trusted_safety_assets_and_helper_gates_the_pass()
	test_validation_security_tests_run_in_ci_and_both_release_gates()
	test_validate_workflow_bootstraps_revalidate_lifecycle_ai_memory_schemas()
	test_validate_workflow_bootstraps_codex_heartbeat_support()
	test_codex_heartbeat_helper_contract()
	test_run_validation_repo_checks_override_does_not_reparse_shell_metacharacters()
	test_run_validation_repo_checks_override_preserves_quoted_arguments()
	test_run_validation_repo_checks_override_preserves_env_prefix_assignments()
	test_run_validation_repo_checks_default_commands_do_not_reparse_shell_metacharacters()
	test_self_repo_harness_infrastructure_comes_from_the_verified_support_commit()
	test_self_repo_harness_infrastructure_unchanged_copy_logs_no_override()
	test_self_repo_harness_infrastructure_fails_closed_when_the_trusted_copy_is_missing()
	test_self_repo_harness_infrastructure_refuses_paths_outside_scripts()
	test_self_repo_harness_infrastructure_rejects_symlinked_parent_directory()
	test_consumer_and_explicit_target_runs_keep_their_support_staging()
	test_validate_workflow_lists_the_trusted_harness_infrastructure()
	test_heal_report_job_needs_condition_and_permissions()
	test_validate_outputs_carry_harness_ownership_additively()
	test_validate_step_passes_harness_heal_switch_and_stages_heal_helpers()
	test_collect_status_validates_harness_fields_and_fails_closed()
	test_heal_report_step_decodes_signature_and_checks_the_pin()
	return 0


if __name__ == "__main__":
	raise SystemExit(main())

