#!/usr/bin/env python3
"""Contract and behaviour tests for implement.yml's npm global prefix guard (#11350).

On do-runner self-hosted droplets the install-codex action's `npm install -g`
failed with EACCES on /usr/local/lib/node_modules (exit 243). The
"Ensure writable npm global prefix" step runs right before "Install dependencies"
and, when the default prefix is not writable, points npm at a job-local prefix
through GITHUB_ENV / GITHUB_PATH.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent
IMPLEMENT_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "implement.yml"
GUARD_STEP_NAME = "Ensure writable npm global prefix"
INSTALL_STEP_NAME = "Install dependencies"
# Any immutable commit pin: the follow-up that moves the install action pins
# (deferred in #11350) must not have to edit this test.
INSTALL_CODEX_PIN_RE = re.compile(
	r"shubhodeep1/coding-workflows/\.github/actions/install-codex@[0-9a-f]{40}"
)
SKIP_IMPLEMENT_IF = "env.SKIP_IMPLEMENT != 'true'"
BASH = shutil.which("bash")

needs_bash = pytest.mark.skipif(BASH is None, reason="bash is not available")
needs_non_root = pytest.mark.skipif(
	hasattr(os, "geteuid") and os.geteuid() == 0,
	reason="root bypasses directory permission bits",
)


def _implement_steps() -> list[dict[str, object]]:
	workflow = yaml.safe_load(IMPLEMENT_WORKFLOW.read_text(encoding="utf-8"))
	return workflow["jobs"]["implement"]["steps"]


def _step_index(steps: list[dict[str, object]], name: str) -> int:
	names = [step.get("name") for step in steps]
	assert names.count(name) == 1, f"expected exactly one step named {name!r}"
	return names.index(name)


def _guard_run_body() -> str:
	steps = _implement_steps()
	body = steps[_step_index(steps, GUARD_STEP_NAME)].get("run")
	assert isinstance(body, str) and body.strip(), "guard step must have an inline run body"
	return body


def test_guard_runs_directly_before_install_dependencies() -> None:
	steps = _implement_steps()
	guard_index = _step_index(steps, GUARD_STEP_NAME)
	install_index = _step_index(steps, INSTALL_STEP_NAME)
	assert guard_index + 1 == install_index
	assert steps[guard_index].get("if") == SKIP_IMPLEMENT_IF
	assert "uses" not in steps[guard_index]


def test_install_dependencies_uses_immutable_install_codex_pin() -> None:
	"""Install dependencies uses install-codex pinned to a full 40-char commit SHA (not a branch, tag or short SHA) under if env.SKIP_IMPLEMENT != 'true'."""
	steps = _implement_steps()
	install_step = steps[_step_index(steps, INSTALL_STEP_NAME)]
	assert INSTALL_CODEX_PIN_RE.fullmatch(str(install_step.get("uses") or ""))
	assert install_step.get("if") == SKIP_IMPLEMENT_IF


def test_guard_run_body_contract() -> None:
	body = _guard_run_body()
	assert "${{" not in body, "no expressions may be substituted into the run body"
	assert body.lstrip().startswith("set -euo pipefail")
	assert 'echo "NPM_CONFIG_PREFIX=${npm_fallback_prefix}" >> "${GITHUB_ENV}"' in body
	assert 'echo "${npm_fallback_prefix}/bin" >> "${GITHUB_PATH}"' in body
	assert "sudo" not in body
	assert "chown" not in body
	assert "chmod" not in body


def _write_stub_npm(bin_dir: Path, prefix: str | None, exit_code: int = 0) -> None:
	bin_dir.mkdir(parents=True, exist_ok=True)
	stub = bin_dir / "npm"
	output_line = f'echo "{prefix}"\n' if prefix is not None else ""
	stub.write_text(
		"#!/usr/bin/env bash\n"
		'if [ "$1" = "prefix" ] && [ "$2" = "-g" ]; then\n'
		f"  {output_line or ':'}\n"
		f"  exit {exit_code}\n"
		"fi\n"
		"exit 1\n",
		encoding="utf-8",
	)
	stub.chmod(0o755)


def _run_guard(tmp_path: Path, path_dirs: list[Path]) -> tuple[subprocess.CompletedProcess[str], Path, Path, Path]:
	github_env = tmp_path / "github_env"
	github_path = tmp_path / "github_path"
	runner_temp = tmp_path / "runner_temp"
	github_env.write_text("", encoding="utf-8")
	github_path.write_text("", encoding="utf-8")
	runner_temp.mkdir()
	# Only the stub directory plus the system dirs that hold coreutils, so a real
	# npm on the host cannot leak in.
	system_dirs = [d for d in ("/usr/bin", "/bin") if Path(d).is_dir()]
	path_value = os.pathsep.join([str(d) for d in path_dirs] + system_dirs)
	env = {
		"PATH": path_value,
		"HOME": str(tmp_path / "home"),
		"GITHUB_ENV": str(github_env),
		"GITHUB_PATH": str(github_path),
		"RUNNER_TEMP": str(runner_temp),
	}
	result = subprocess.run(
		[BASH, "-c", _guard_run_body()],
		env=env,
		capture_output=True,
		text=True,
		check=False,
		timeout=30,
	)
	return result, github_env, github_path, runner_temp


def _system_has_npm() -> bool:
	return any((Path(d) / "npm").exists() for d in ("/usr/bin", "/bin"))


@needs_bash
def test_writable_prefix_is_left_unchanged(tmp_path: Path) -> None:
	prefix = tmp_path / "prefix"
	(prefix / "lib" / "node_modules").mkdir(parents=True)
	(prefix / "bin").mkdir()
	stub_dir = tmp_path / "stub"
	_write_stub_npm(stub_dir, str(prefix))
	result, github_env, github_path, runner_temp = _run_guard(tmp_path, [stub_dir])
	assert result.returncode == 0, result.stderr
	assert github_env.read_text(encoding="utf-8") == ""
	assert github_path.read_text(encoding="utf-8") == ""
	assert not (runner_temp / "npm-global").exists()
	assert "is writable" in result.stdout


def _assert_fallback_applied(result: subprocess.CompletedProcess[str], github_env: Path, github_path: Path, runner_temp: Path, prefix: Path) -> None:
	fallback = runner_temp / "npm-global"
	assert result.returncode == 0, result.stderr
	assert github_env.read_text(encoding="utf-8") == f"NPM_CONFIG_PREFIX={fallback}\n"
	assert github_path.read_text(encoding="utf-8") == f"{fallback}/bin\n"
	assert (fallback / "bin").is_dir()
	assert (fallback / "lib").is_dir()
	assert f"::notice::npm global prefix {prefix} is not writable; using {fallback} for this job" in result.stdout


@needs_bash
@needs_non_root
def test_read_only_prefix_switches_to_job_local_prefix(tmp_path: Path) -> None:
	prefix = tmp_path / "prefix"
	(prefix / "lib" / "node_modules").mkdir(parents=True)
	(prefix / "bin").mkdir()
	read_only = stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH
	for directory in (prefix / "lib" / "node_modules", prefix / "lib", prefix / "bin"):
		directory.chmod(read_only)
	stub_dir = tmp_path / "stub"
	_write_stub_npm(stub_dir, str(prefix))
	try:
		result, github_env, github_path, runner_temp = _run_guard(tmp_path, [stub_dir])
	finally:
		for directory in (prefix / "lib", prefix / "lib" / "node_modules", prefix / "bin"):
			directory.chmod(0o755)
	_assert_fallback_applied(result, github_env, github_path, runner_temp, prefix)


@needs_bash
@needs_non_root
def test_missing_node_modules_under_read_only_lib_switches(tmp_path: Path) -> None:
	prefix = tmp_path / "prefix"
	(prefix / "lib").mkdir(parents=True)
	(prefix / "bin").mkdir()
	(prefix / "lib").chmod(0o555)
	stub_dir = tmp_path / "stub"
	_write_stub_npm(stub_dir, str(prefix))
	try:
		result, github_env, github_path, runner_temp = _run_guard(tmp_path, [stub_dir])
	finally:
		(prefix / "lib").chmod(0o755)
	_assert_fallback_applied(result, github_env, github_path, runner_temp, prefix)


@needs_bash
@pytest.mark.skipif(_system_has_npm(), reason="a system npm in /usr/bin or /bin would be found")
def test_missing_npm_fails_open(tmp_path: Path) -> None:
	empty_dir = tmp_path / "empty"
	empty_dir.mkdir()
	result, github_env, github_path, runner_temp = _run_guard(tmp_path, [empty_dir])
	assert result.returncode == 0, result.stderr
	assert "::notice::npm is not on PATH" in result.stdout
	assert github_env.read_text(encoding="utf-8") == ""
	assert github_path.read_text(encoding="utf-8") == ""
	assert not (runner_temp / "npm-global").exists()


@needs_bash
def test_failing_npm_prefix_fails_open(tmp_path: Path) -> None:
	stub_dir = tmp_path / "stub"
	_write_stub_npm(stub_dir, None, exit_code=1)
	result, github_env, github_path, runner_temp = _run_guard(tmp_path, [stub_dir])
	assert result.returncode == 0, result.stderr
	assert "::warning::could not read the npm global prefix" in result.stdout
	assert github_env.read_text(encoding="utf-8") == ""
	assert github_path.read_text(encoding="utf-8") == ""
	assert not (runner_temp / "npm-global").exists()


@needs_bash
def test_empty_npm_prefix_fails_open(tmp_path: Path) -> None:
	stub_dir = tmp_path / "stub"
	_write_stub_npm(stub_dir, "", exit_code=0)
	result, github_env, github_path, _runner_temp = _run_guard(tmp_path, [stub_dir])
	assert result.returncode == 0, result.stderr
	assert "::warning::could not read the npm global prefix" in result.stdout
	assert github_env.read_text(encoding="utf-8") == ""
	assert github_path.read_text(encoding="utf-8") == ""
