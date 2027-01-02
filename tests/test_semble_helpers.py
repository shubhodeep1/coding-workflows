#!/usr/bin/env python3
"""Contract tests for scripts/install_semble.sh and scripts/semble_helpers.sh."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALLER = REPO_ROOT / "scripts" / "install_semble.sh"
HELPERS = REPO_ROOT / "scripts" / "semble_helpers.sh"


def _base_env() -> dict[str, str]:
	env = os.environ.copy()
	for key in (
		"BASH_ENV",
		"ENV",
		"SEMBLE_AVAILABLE",
		"SEMBLE_BIN",
		"SEMBLE_ENABLED",
		"SEMBLE_INDEX_AVAILABLE",
		"SEMBLE_INDEX_PATH",
		"SEMBLE_LOG_CONTEXT",
	):
		env.pop(key, None)
	return env


def _run_bash(script: str, cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
	full_env = _base_env()
	full_env["HOME"] = str(cwd)
	full_env["PYTHONDONTWRITEBYTECODE"] = "1"
	full_env.setdefault("SEMBLE_LOG_CONTEXT", "contract-test")
	if env:
		full_env.update(env)
	return subprocess.run(
		["bash", "-c", script],
		cwd=cwd,
		env=full_env,
		capture_output=True,
		text=True,
	)


def _write_executable(path: Path, content: str) -> None:
	path.write_text(content, encoding="utf-8")
	path.chmod(0o755)


def test_lazy_bootstrap_is_shared_across_subshells_and_uses_neutral_directory() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		helpers_dir = root / "helpers"
		helpers_dir.mkdir()
		(helpers_dir / "semble_helpers.sh").write_bytes(HELPERS.read_bytes())
		_write_executable(helpers_dir / "install_semble.sh", '''#!/bin/bash
printf '%s\n' "$PWD" >> "${RUNTIME_DIR}/installs"
printf 'available\n' > "${SEMBLE_INSTALL_RESULT_FILE}"
''')
		_write_executable(helpers_dir / "build_semble_wrapper.sh", '''#!/bin/bash
mkdir -p "${RUNTIME_DIR}/semble/bin"
printf 'index' > "${SEMBLE_INDEX_PATH}"
cat > "${RUNTIME_DIR}/semble/bin/semble" <<'SH'
#!/bin/bash
printf '[1] file.py:1-2\ncontext\n'
SH
chmod +x "${RUNTIME_DIR}/semble/bin/semble"
''')
		script = f"source '{helpers_dir}/semble_helpers.sh'\nfirst=$(semble_query_block 'q' 1 'Lazy Context')\nsecond=$(semble_query_block 'q' 1 'Lazy Context')\nprintf '%s\\n' \"$first\" \"$second\"\n"
		result = _run_bash(script, root, {"RUNTIME_DIR": str(root), "SEMBLE_ENABLED": "true", "SEMBLE_BOOTSTRAP_MODE": "lazy", "SEMBLE_INDEX_PATH": str(root / ".semble-index"), "SEMBLE_BOOTSTRAP_STATE_FILE": str(root / "bootstrap.state")})
		assert result.returncode == 0, result.stderr
		assert (root / "installs").read_text().splitlines() == [str(root)]
		assert (root / "bootstrap.state").read_text().startswith("state=ready\n")
		assert result.stdout.count("=== SEMBLE: Lazy Context ===") == 2


def test_lazy_bootstrap_failure_is_not_retried() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		helpers_dir = root / "helpers"
		helpers_dir.mkdir()
		(helpers_dir / "semble_helpers.sh").write_bytes(HELPERS.read_bytes())
		_write_executable(helpers_dir / "install_semble.sh", '''#!/bin/bash
printf 'install\n' >> "${RUNTIME_DIR}/installs"
printf 'unavailable\n' > "${SEMBLE_INSTALL_RESULT_FILE}"
''')
		script = f"source '{helpers_dir}/semble_helpers.sh'\nsemble_query_block q 1 'Lazy Context' || true\nsemble_query_block q 1 'Lazy Context' || true\n"
		result = _run_bash(script, root, {"RUNTIME_DIR": str(root), "SEMBLE_ENABLED": "true", "SEMBLE_BOOTSTRAP_MODE": "lazy", "SEMBLE_INDEX_PATH": str(root / ".semble-index"), "SEMBLE_BOOTSTRAP_STATE_FILE": str(root / "bootstrap.state")})
		assert result.returncode == 0, result.stderr
		assert (root / "installs").read_text().splitlines() == ["install"]
		assert (root / "bootstrap.state").read_text().startswith("state=failed\n")
		assert "SEMBLE_BOOTSTRAP mode=lazy state=failed" in result.stderr
		assert "SEMBLE_FALLBACK target=lazy-context reason=lazy-bootstrap-failed" in result.stderr
		# One fallback per query: the failed bootstrap's, then the cached failure's.
		assert result.stderr.count("SEMBLE_FALLBACK ") == 2


def test_semble_should_query_respects_failed_lazy_state_and_eager_mode() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		state_file = root / "bootstrap.state"
		script = f"source '{HELPERS}'\nsemble_should_query && echo yes || echo no\n"
		defaults = {"RUNTIME_DIR": str(root), "SEMBLE_BOOTSTRAP_STATE_FILE": str(state_file), "SEMBLE_INDEX_AVAILABLE": "false", "SEMBLE_ENABLED": "true"}
		assert _run_bash(script, root, {**defaults, "SEMBLE_BOOTSTRAP_MODE": "lazy"}).stdout == "yes\n"
		assert _run_bash(script, root, defaults).stdout == "no\n"
		state_file.write_text("state=failed\n")
		assert _run_bash(script, root, {**defaults, "SEMBLE_BOOTSTRAP_MODE": "lazy"}).stdout == "no\n"
		assert _run_bash(script, root, {**defaults, "SEMBLE_BOOTSTRAP_MODE": "invalid"}).stdout == "no\n"
		assert _run_bash(script, root, {**defaults, "SEMBLE_INDEX_AVAILABLE": "true"}).stdout == "yes\n"


def test_lazy_first_queries_lock_install_across_concurrent_subshells() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		helpers_dir = root / "helpers"
		helpers_dir.mkdir()
		(helpers_dir / "semble_helpers.sh").write_bytes(HELPERS.read_bytes())
		_write_executable(helpers_dir / "install_semble.sh", '''#!/bin/bash
printf 'install\n' >> "${RUNTIME_DIR}/installs"
sleep 0.2
printf 'available\n' > "${SEMBLE_INSTALL_RESULT_FILE}"
''')
		_write_executable(helpers_dir / "build_semble_wrapper.sh", '''#!/bin/bash
mkdir -p "${RUNTIME_DIR}/semble/bin"
printf 'index' > "${SEMBLE_INDEX_PATH}"
printf '#!/bin/bash\n' > "${RUNTIME_DIR}/semble/bin/semble"
chmod +x "${RUNTIME_DIR}/semble/bin/semble"
''')
		script = f"source '{helpers_dir}/semble_helpers.sh'\n(semble_ensure_ready first) &\n(semble_ensure_ready second) &\nwait\n"
		result = _run_bash(script, root, {"RUNTIME_DIR": str(root), "SEMBLE_ENABLED": "true", "SEMBLE_BOOTSTRAP_MODE": "lazy", "SEMBLE_INDEX_PATH": str(root / ".semble-index"), "SEMBLE_BOOTSTRAP_STATE_FILE": str(root / "bootstrap.state")})
		assert result.returncode == 0, result.stderr
		assert (root / "installs").read_text().splitlines() == ["install"]


def test_lazy_builder_must_create_executable_wrapper_and_index() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		helpers_dir = root / "helpers"
		helpers_dir.mkdir()
		(helpers_dir / "semble_helpers.sh").write_bytes(HELPERS.read_bytes())
		_write_executable(helpers_dir / "install_semble.sh", "#!/bin/bash\nprintf 'available\\n' > \"${SEMBLE_INSTALL_RESULT_FILE}\"\n")
		_write_executable(helpers_dir / "build_semble_wrapper.sh", "#!/bin/bash\nexit 0\n")
		result = _run_bash(f"source '{helpers_dir}/semble_helpers.sh'\nsemble_ensure_ready builder || true\n", root, {"RUNTIME_DIR": str(root), "SEMBLE_ENABLED": "true", "SEMBLE_BOOTSTRAP_MODE": "lazy", "SEMBLE_BOOTSTRAP_STATE_FILE": str(root / "bootstrap.state")})
		assert result.returncode == 0, result.stderr
		assert (root / "bootstrap.state").read_text().startswith("state=failed\n")


def test_lazy_install_timeout_records_one_failed_bootstrap() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		helpers_dir = root / "helpers"
		helpers_dir.mkdir()
		(helpers_dir / "semble_helpers.sh").write_bytes(HELPERS.read_bytes())
		_write_executable(helpers_dir / "install_semble.sh", "#!/bin/bash\nsleep 2\n")
		result = _run_bash(f"source '{helpers_dir}/semble_helpers.sh'\nsemble_ensure_ready timeout || true\n", root, {"RUNTIME_DIR": str(root), "SEMBLE_ENABLED": "true", "SEMBLE_BOOTSTRAP_MODE": "lazy", "SEMBLE_LAZY_BOOTSTRAP_TIMEOUT_SECS": "1", "SEMBLE_BOOTSTRAP_STATE_FILE": str(root / "bootstrap.state")})
		assert result.returncode == 0, result.stderr
		assert (root / "bootstrap.state").read_text().startswith("state=failed\n")
		assert result.stderr.count("SEMBLE_BOOTSTRAP mode=lazy state=failed") == 1


def test_lazy_build_timeout_records_one_failed_bootstrap() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		helpers_dir = root / "helpers"
		helpers_dir.mkdir()
		(helpers_dir / "semble_helpers.sh").write_bytes(HELPERS.read_bytes())
		_write_executable(helpers_dir / "install_semble.sh", "#!/bin/bash\nprintf 'available\\n' > \"${SEMBLE_INSTALL_RESULT_FILE}\"\n")
		_write_executable(helpers_dir / "build_semble_wrapper.sh", "#!/bin/bash\nsleep 6\n")
		# The deadline has one-second granularity: a 1s budget can expire
		# before the builder starts (remaining=0 logs index_ms=0). With 3s the
		# builder always starts and is killed by the timeout.
		result = _run_bash(f"source '{helpers_dir}/semble_helpers.sh'\nsemble_ensure_ready timeout || true\n", root, {"RUNTIME_DIR": str(root), "SEMBLE_ENABLED": "true", "SEMBLE_BOOTSTRAP_MODE": "lazy", "SEMBLE_LAZY_BOOTSTRAP_TIMEOUT_SECS": "3", "SEMBLE_BOOTSTRAP_STATE_FILE": str(root / "bootstrap.state")})
		assert result.returncode == 0, result.stderr
		assert (root / "bootstrap.state").read_text().startswith("state=failed\n")
		assert result.stderr.count("SEMBLE_BOOTSTRAP mode=lazy state=failed") == 1
		# The killed builder's elapsed time is reported, not a hard-coded zero.
		assert "index_ms=0 " not in result.stderr


def test_eager_builder_emits_bootstrap_failure_without_index() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		result = _run_bash(f"bash '{REPO_ROOT / 'scripts' / 'build_semble_wrapper.sh'}'", root, {"RUNTIME_DIR": str(root), "SEMBLE_INDEX_PATH": str(root / ".semble-index"), "SEMBLE_PYTHON_BIN": "missing-python", "SEMBLE_BOOTSTRAP_MODE": "eager"})
		assert result.returncode == 0, result.stderr
		assert "SEMBLE_BOOTSTRAP mode=eager state=failed install_ms=0 index_ms=" in result.stderr


def test_semble_helpers_source_cleanly() -> None:
	result = _run_bash(f"source {HELPERS}", REPO_ROOT)
	assert result.returncode == 0, result.stderr
	assert result.stdout == ""
	assert result.stderr == ""


def test_semble_query_block_success_keeps_stdout_prompt_only() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		bin_dir = root / "bin"
		bin_dir.mkdir()
		index_dir = root / ".semble-index"
		index_dir.mkdir()
		fake_semble = bin_dir / "semble"
		_write_executable(
			fake_semble,
			"#!/usr/bin/env bash\n"
			"if [ \"${1:-}\" = \"query\" ]; then\n"
			"\tprintf 'chunk 1\\nchunk 2\\n'\n"
			"\texit 0\n"
			"fi\n"
			"if [ \"${1:-}\" = \"--version\" ]; then\n"
			"\tprintf 'semble 0.1.3\\n'\n"
			"\texit 0\n"
			"fi\n"
			"printf 'unexpected args: %s\\n' \"$*\" >&2\n"
			"exit 2\n",
		)

		result = _run_bash(
			(
				f"source {HELPERS}\n"
				"set -euo pipefail\n"
				"semble_query_block $'issue summary\\nwith newline' 999 'Reviewer Context' --extra-flag value"
			),
			root,
			env={
				"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
				"SEMBLE_AVAILABLE": "true",
				"SEMBLE_INDEX_AVAILABLE": "true",
				"SEMBLE_INDEX_PATH": str(index_dir),
			},
		)

		assert result.returncode == 0, result.stderr
		assert result.stdout == "=== SEMBLE: Reviewer Context ===\nchunk 1\nchunk 2\n=== END SEMBLE ===\n"
		assert "SEMBLE_QUERY target=reviewer-context chunks=20 bytes=" in result.stderr
		assert "context=contract-test" in result.stderr
		assert "SEMBLE_FALLBACK" not in result.stderr
		assert "SEMBLE_QUERY" not in result.stdout
		assert "SEMBLE_FALLBACK" not in result.stdout


def test_semble_query_contribution_counts_distinct_paths_and_static_lines() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / ".semble-index").write_bytes(b"index")
		static_line = "a" * 48
		(root / "static.txt").write_text(static_line + "\n")
		binary = root / "semble"
		_write_executable(binary, f"#!/bin/bash\nprintf '[1] a.py:1-2\\n{static_line}\\n[2] a.py:4-6\\nother\\n[3] b.py:1-2\\nlast\\n'\n")
		result = _run_bash(f"source '{HELPERS}'\nsemble_query_block q 3 'Judge Context'\n", root, {"SEMBLE_AVAILABLE": "true", "SEMBLE_INDEX_AVAILABLE": "true", "SEMBLE_BIN": str(binary), "SEMBLE_INDEX_PATH": str(root / ".semble-index"), "SEMBLE_STATIC_CONTEXT_FILE": str(root / "static.txt")})
		assert result.returncode == 0, result.stderr
		assert "sources=2" in result.stderr
		assert "static_dup_bytes=48" in result.stderr


def test_semble_query_block_bails_out_without_index_and_keeps_stdout_empty() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		result = _run_bash(
			f"source {HELPERS}\nsemble_query_block 'summary' 2 'Editor Context'",
			root,
			env={
				"SEMBLE_AVAILABLE": "true",
				"SEMBLE_INDEX_AVAILABLE": "false",
			},
		)

		assert result.returncode != 0
		assert result.stdout == ""
		assert "SEMBLE_FALLBACK target=editor-context reason=index-unavailable" in result.stderr
		assert "context=contract-test" in result.stderr


def test_semble_query_block_binary_unavailable_reports_cause() -> None:
	# Issue #11163: reason=binary-unavailable stays one token; cause= is additive.
	cases: list[tuple[str, dict[str, str], str | None]] = [
		("disabled", {}, None),
		("eager_not_ready", {"SEMBLE_ENABLED": "true", "SEMBLE_BOOTSTRAP_MODE": "eager"}, None),
		("eager_not_ready", {"SEMBLE_ENABLED": "true", "SEMBLE_BOOTSTRAP_MODE": "invalid"}, None),
		("prior_bootstrap_failed", {"SEMBLE_ENABLED": "true", "SEMBLE_BOOTSTRAP_MODE": "lazy"}, "state=failed\nsemble_bin=\nindex_path=x\n"),
	]
	if not any(Path(d, "semble").exists() for d in ("/usr/bin", "/bin")):
		cases.append((
			"unknown",
			{
				"SEMBLE_ENABLED": "true",
				"SEMBLE_BOOTSTRAP_MODE": "lazy",
				"SEMBLE_AVAILABLE": "true",
				"SEMBLE_INDEX_AVAILABLE": "true",
				"PATH": "/usr/bin:/bin",
			},
			None,
		))
	for expected_cause, extra_env, state_text in cases:
		with tempfile.TemporaryDirectory() as tmp:
			root = Path(tmp)
			state_file = root / "bootstrap.state"
			if state_text is not None:
				state_file.write_text(state_text, encoding="utf-8")
			env = {"RUNTIME_DIR": str(root), "SEMBLE_BOOTSTRAP_STATE_FILE": str(state_file)}
			env.update(extra_env)
			result = _run_bash(
				f"source {HELPERS}\nsemble_query_block 'summary' 2 'Editor Context'",
				root,
				env=env,
			)
			assert result.returncode != 0, expected_cause
			assert result.stdout == "", expected_cause
			assert result.stderr.count("SEMBLE_FALLBACK") == 1, (expected_cause, result.stderr)
			assert (
				f"SEMBLE_FALLBACK target=editor-context reason=binary-unavailable cause={expected_cause}"
				in result.stderr
			), (expected_cause, result.stderr)
			assert "reason=binary-unavailable " in result.stderr


def test_semble_query_block_command_failure_stays_fail_open() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		bin_dir = root / "bin"
		bin_dir.mkdir()
		index_dir = root / ".semble-index"
		index_dir.mkdir()
		fake_semble = bin_dir / "semble"
		_write_executable(
			fake_semble,
			"#!/usr/bin/env bash\n"
			"printf 'raw failure from semble\\n' >&2\n"
			"exit 7\n",
		)

		result = _run_bash(
			f"source {HELPERS}\nsemble_query_block 'summary' 3 'Editor Context'",
			root,
			env={
				"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
				"SEMBLE_AVAILABLE": "true",
				"SEMBLE_INDEX_AVAILABLE": "true",
				"SEMBLE_INDEX_PATH": str(index_dir),
			},
		)

		assert result.returncode != 0
		assert result.stdout == ""
		assert "SEMBLE_FALLBACK target=editor-context reason=exit=7 raw failure from semble" in result.stderr
		assert "context=contract-test" in result.stderr
		assert " ms=" in result.stderr
		assert "SEMBLE_QUERY" not in result.stdout


def test_semble_elapsed_ms_clamps_negative_duration_to_zero() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		bin_dir = root / "bin"
		bin_dir.mkdir()
		fake_date = bin_dir / "date"
		_write_executable(
			fake_date,
			"#!/usr/bin/env bash\n"
			"exit 1\n",
		)

		# A far-future start: the end reading now comes from EPOCHREALTIME
		# (issue #9252), so only a start after "now" exercises the clamp.
		result = _run_bash(
			f"source {HELPERS}\n_semble_elapsed_ms 99999999999999",
			root,
			env={
				"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
			},
		)

		assert result.returncode == 0, result.stderr
		assert result.stdout == "0\n"
		assert result.stderr == ""


def test_install_semble_marks_available_when_pinned_binary_exists() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		bin_dir = root / "bin"
		bin_dir.mkdir()
		fake_semble = bin_dir / "semble"
		github_env = root / "github.env"
		_write_executable(
			fake_semble,
			"#!/usr/bin/env bash\n"
			"if [ \"${1:-}\" = \"--version\" ]; then\n"
			"\tprintf 'Semble CLI v0.1.3 (build 7)\\n'\n"
			"\texit 0\n"
			"fi\n"
			"printf 'unexpected args: %s\\n' \"$*\" >&2\n"
			"exit 2\n",
		)

		result = subprocess.run(
			["bash", str(INSTALLER)],
			cwd=root,
			env={
				**_base_env(),
				"HOME": str(root),
				"PYTHONDONTWRITEBYTECODE": "1",
				"PATH": f"{bin_dir}:/usr/bin:/bin",
				"GITHUB_ENV": str(github_env),
			},
			capture_output=True,
			text=True,
		)

		assert result.returncode == 0, result.stderr
		assert result.stdout == ""
		assert "SEMBLE_AVAILABLE=true\n" in github_env.read_text(encoding="utf-8")


def test_install_semble_rejects_partial_version_match() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		bin_dir = root / "bin"
		bin_dir.mkdir()
		fake_semble = bin_dir / "semble"
		github_env = root / "github.env"
		_write_executable(
			fake_semble,
			"#!/usr/bin/env bash\n"
			"if [ \"${1:-}\" = \"--version\" ]; then\n"
			"\tprintf 'semble 10.1.3\\n'\n"
			"\texit 0\n"
			"fi\n"
			"printf 'unexpected args: %s\\n' \"$*\" >&2\n"
			"exit 2\n",
		)

		result = subprocess.run(
			["bash", str(INSTALLER)],
			cwd=root,
			env={
				**_base_env(),
				"HOME": str(root),
				"PYTHONDONTWRITEBYTECODE": "1",
				"PATH": f"{bin_dir}:/usr/bin:/bin",
				"GITHUB_ENV": str(github_env),
				"SEMBLE_PYTHON_BIN": "missing-python",
			},
			capture_output=True,
			text=True,
		)

		assert result.returncode == 0, result.stderr
		assert result.stdout == ""
		assert "SEMBLE_AVAILABLE=false\n" in github_env.read_text(encoding="utf-8")
		assert "found non-pinned Semble (semble 10.1.3); attempting install of semble==0.1.3." in result.stderr


def test_install_semble_rejects_multiline_non_pinned_version_output() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		bin_dir = root / "bin"
		bin_dir.mkdir()
		fake_semble = bin_dir / "semble"
		github_env = root / "github.env"
		_write_executable(
			fake_semble,
			"#!/usr/bin/env bash\n"
			"if [ \"${1:-}\" = \"--version\" ]; then\n"
			"\tprintf 'Semble CLI v0.1.4\\nFixed 0.1.3 bug\\n'\n"
			"\texit 0\n"
			"fi\n"
			"printf 'unexpected args: %s\\n' \"$*\" >&2\n"
			"exit 2\n",
		)

		result = subprocess.run(
			["bash", str(INSTALLER)],
			cwd=root,
			env={
				**_base_env(),
				"HOME": str(root),
				"PYTHONDONTWRITEBYTECODE": "1",
				"PATH": f"{bin_dir}:/usr/bin:/bin",
				"GITHUB_ENV": str(github_env),
				"SEMBLE_PYTHON_BIN": "missing-python",
			},
			capture_output=True,
			text=True,
		)

		assert result.returncode == 0, result.stderr
		assert result.stdout == ""
		assert "SEMBLE_AVAILABLE=false\n" in github_env.read_text(encoding="utf-8")


def test_install_semble_fails_open_and_marks_unavailable_on_install_error() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		bin_dir = root / "bin"
		bin_dir.mkdir()
		github_env = root / "github.env"
		fake_python = bin_dir / "fakepython"
		fake_user_base = root / "fake-user-base"
		_write_executable(
			fake_python,
			"#!/usr/bin/env bash\n"
			"if [ \"${1:-}\" = \"-\" ]; then\n"
			"\tcat >/dev/null\n"
			"\tprintf '%s/bin\\n' \"${FAKE_USER_BASE:?}\"\n"
			"\texit 0\n"
			"fi\n"
			"if [ \"${1:-}\" = \"-m\" ] && [ \"${2:-}\" = \"pip\" ] && [ \"${3:-}\" = \"install\" ]; then\n"
			"\tprintf 'simulated pip failure\\n' >&2\n"
			"\texit 9\n"
			"fi\n"
			"printf 'unexpected args: %s\\n' \"$*\" >&2\n"
			"exit 2\n",
		)

		result = subprocess.run(
			["bash", str(INSTALLER)],
			cwd=root,
			env={
				**_base_env(),
				"HOME": str(root),
				"PYTHONDONTWRITEBYTECODE": "1",
				"PATH": "/usr/bin:/bin",
				"GITHUB_ENV": str(github_env),
				"SEMBLE_PYTHON_BIN": str(fake_python),
				"FAKE_USER_BASE": str(fake_user_base),
			},
			capture_output=True,
			text=True,
		)

		assert result.returncode == 0, result.stderr
		assert result.stdout == ""
		assert "SEMBLE_AVAILABLE=false\n" in github_env.read_text(encoding="utf-8")
		assert "pip install failed for semble==0.1.3: simulated pip failure" in result.stderr



# ---------- stage= token on lazy-bootstrap failure lines (Refs #12710) ------

_STAGE_INSTALL_AVAILABLE = "#!/bin/bash\nprintf 'available\\n' > \"${SEMBLE_INSTALL_RESULT_FILE}\"\n"


def _run_lazy_bootstrap_stage(
	root: Path,
	*,
	install: str | None = None,
	builder: str | None = None,
	prelude: str = "",
	shims: dict[str, str] | None = None,
	extra_env: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess, list[str], list[str]]:
	"""Run semble_ensure_ready once; return the result, bootstrap lines and fallback lines."""
	helpers_dir = root / "helpers"
	helpers_dir.mkdir()
	(helpers_dir / "semble_helpers.sh").write_bytes(HELPERS.read_bytes())
	if install is not None:
		_write_executable(helpers_dir / "install_semble.sh", install)
	if builder is not None:
		_write_executable(helpers_dir / "build_semble_wrapper.sh", builder)
	env = {
		"RUNTIME_DIR": str(root),
		"SEMBLE_ENABLED": "true",
		"SEMBLE_BOOTSTRAP_MODE": "lazy",
		"SEMBLE_BOOTSTRAP_STATE_FILE": str(root / "bootstrap.state"),
	}
	if shims:
		shim_dir = root / "shims"
		shim_dir.mkdir()
		for name, content in shims.items():
			_write_executable(shim_dir / name, content)
		env["PATH"] = f"{shim_dir}:{os.environ.get('PATH', '')}"
	if extra_env:
		env.update(extra_env)
	script = f"source '{helpers_dir}/semble_helpers.sh'\n{prelude}semble_ensure_ready stage-check\necho rc=$?\n"
	result = _run_bash(script, root, env)
	lines = result.stderr.splitlines()
	bootstrap_lines = [line for line in lines if line.startswith("SEMBLE_BOOTSTRAP ")]
	fallback_lines = [line for line in lines if line.startswith("SEMBLE_FALLBACK ")]
	return result, bootstrap_lines, fallback_lines


def _assert_lazy_failure_stage(
	root: Path,
	result: subprocess.CompletedProcess,
	bootstrap_lines: list[str],
	fallback_lines: list[str],
	stage: str,
	*,
	expect_bootstrap_line: bool = True,
	expect_state_failed: bool = True,
) -> None:
	assert result.returncode == 0, result.stderr
	assert result.stdout.strip().endswith("rc=1"), result.stdout
	assert len(fallback_lines) == 1, result.stderr
	assert fallback_lines[0].startswith(
		f"SEMBLE_FALLBACK target=stage-check reason=lazy-bootstrap-failed stage={stage} "
	), fallback_lines
	if expect_bootstrap_line:
		assert len(bootstrap_lines) == 1, result.stderr
		assert bootstrap_lines[0].startswith("SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms="), bootstrap_lines
		assert f" reason=lazy-bootstrap-failed stage={stage}" in bootstrap_lines[0], bootstrap_lines
	else:
		assert bootstrap_lines == [], result.stderr
	state_file = root / "bootstrap.state"
	if expect_state_failed:
		assert state_file.read_text().startswith("state=failed\n")
	else:
		assert not state_file.exists()


def _date_shim(root: Path, fixed_calls: int) -> str:
	"""A `date` shim: `+%s` prints 1000 for the first calls, then 5000 (deadline passed)."""
	real_date = shutil.which("date") or "/usr/bin/date"
	counter = root / "date-calls"
	return f"""#!/bin/bash
if [ "$#" -eq 1 ] && [ "$1" = "+%s" ]; then
	n=$(cat '{counter}' 2>/dev/null || echo 0)
	n=$((n + 1))
	printf '%s\\n' "$n" > '{counter}'
	if [ "$n" -le {fixed_calls} ]; then echo 1000; else echo 5000; fi
	exit 0
fi
exec '{real_date}' "$@"
"""


def test_lazy_stage_lock_timeout() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		prelude = f"exec 9>'{root / 'bootstrap.state'}.lock'\nflock 9\n"
		result, boot, fall = _run_lazy_bootstrap_stage(
			root,
			install=_STAGE_INSTALL_AVAILABLE,
			prelude=prelude,
			extra_env={"SEMBLE_LAZY_BOOTSTRAP_TIMEOUT_SECS": "1"},
		)
		_assert_lazy_failure_stage(root, result, boot, fall, "lock_timeout", expect_bootstrap_line=False, expect_state_failed=False)


def test_lazy_stage_install_missing() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		result, boot, fall = _run_lazy_bootstrap_stage(root)
		_assert_lazy_failure_stage(root, result, boot, fall, "install_missing")


def test_lazy_stage_deadline_before_install() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		result, boot, fall = _run_lazy_bootstrap_stage(
			root,
			install="#!/bin/bash\nprintf 'install\\n' >> \"${RUNTIME_DIR}/installs\"\n" + _STAGE_INSTALL_AVAILABLE.split("\n", 1)[1],
			shims={"date": _date_shim(root, 1)},
		)
		_assert_lazy_failure_stage(root, result, boot, fall, "deadline")
		assert not (root / "installs").exists()


def test_lazy_stage_deadline_before_build() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		result, boot, fall = _run_lazy_bootstrap_stage(
			root,
			install=_STAGE_INSTALL_AVAILABLE,
			builder="#!/bin/bash\nprintf 'build\\n' >> \"${RUNTIME_DIR}/builds\"\n",
			shims={"date": _date_shim(root, 2)},
		)
		_assert_lazy_failure_stage(root, result, boot, fall, "deadline")
		assert not (root / "builds").exists()


def test_lazy_stage_install_timeout() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		# A 3s budget so the install always starts (1s can hit `deadline` first).
		result, boot, fall = _run_lazy_bootstrap_stage(
			root,
			install="#!/bin/bash\nsleep 6\n",
			extra_env={"SEMBLE_LAZY_BOOTSTRAP_TIMEOUT_SECS": "3"},
		)
		_assert_lazy_failure_stage(root, result, boot, fall, "install_timeout")


def test_lazy_stage_install_failed() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		result, boot, fall = _run_lazy_bootstrap_stage(root, install="#!/bin/bash\nexit 3\n")
		_assert_lazy_failure_stage(root, result, boot, fall, "install_failed")


def test_lazy_stage_install_unavailable() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		result, boot, fall = _run_lazy_bootstrap_stage(
			root,
			install="#!/bin/bash\nprintf 'unavailable\\n' > \"${SEMBLE_INSTALL_RESULT_FILE}\"\n",
		)
		_assert_lazy_failure_stage(root, result, boot, fall, "install_unavailable")
		# A result file with no second line reports install_detail=other (#12946).
		assert " stage=install_unavailable install_detail=other" in boot[0], boot
		assert "install_detail=" not in fall[0], fall


def test_lazy_stage_build_missing() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		result, boot, fall = _run_lazy_bootstrap_stage(root, install=_STAGE_INSTALL_AVAILABLE)
		_assert_lazy_failure_stage(root, result, boot, fall, "build_missing")


def test_lazy_stage_build_failed_silent_builder() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		result, boot, fall = _run_lazy_bootstrap_stage(root, install=_STAGE_INSTALL_AVAILABLE, builder="#!/bin/bash\nexit 1\n")
		_assert_lazy_failure_stage(root, result, boot, fall, "build_failed")


def test_lazy_stage_deadline_when_builder_times_out() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		# timeout(1) kills the slow builder at the deadline (exit 124): deadline, not build_failed.
		result, boot, fall = _run_lazy_bootstrap_stage(
			root,
			install=_STAGE_INSTALL_AVAILABLE,
			builder="#!/bin/bash\nsleep 8\n",
			extra_env={"SEMBLE_LAZY_BOOTSTRAP_TIMEOUT_SECS": "3"},
		)
		_assert_lazy_failure_stage(root, result, boot, fall, "deadline")


def test_lazy_stage_build_failed_builder_line_suppresses_helper_line() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		result, boot, fall = _run_lazy_bootstrap_stage(
			root,
			install=_STAGE_INSTALL_AVAILABLE,
			builder="#!/bin/bash\necho 'SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=0 index_ms=0' >&2\nexit 1\n",
		)
		assert result.returncode == 0, result.stderr
		assert result.stdout.strip().endswith("rc=1"), result.stdout
		# Only the builder's own (unstaged) line; the helper does not duplicate it.
		assert boot == ["SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=0 index_ms=0"], result.stderr
		assert len(fall) == 1
		assert fall[0].startswith("SEMBLE_FALLBACK target=stage-check reason=lazy-bootstrap-failed stage=build_failed "), fall
		assert (root / "bootstrap.state").read_text().startswith("state=failed\n")


def test_lazy_stage_build_failed_fail_soft_builder() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		# The real builder is fail-soft: mark_unavailable prints its own failed
		# line, removes the index and exits 0. That is build_failed, not index_empty.
		result, boot, fall = _run_lazy_bootstrap_stage(
			root,
			install=_STAGE_INSTALL_AVAILABLE,
			builder="#!/bin/bash\necho 'SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=0 index_ms=3 reason=bm25s-missing' >&2\nexit 0\n",
		)
		assert result.returncode == 0, result.stderr
		assert result.stdout.strip().endswith("rc=1"), result.stdout
		assert boot == ["SEMBLE_BOOTSTRAP mode=lazy state=failed install_ms=0 index_ms=3 reason=bm25s-missing"], result.stderr
		assert len(fall) == 1
		assert fall[0].startswith("SEMBLE_FALLBACK target=stage-check reason=lazy-bootstrap-failed stage=build_failed "), fall
		assert (root / "bootstrap.state").read_text().startswith("state=failed\n")


def test_lazy_stage_index_empty() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		result, boot, fall = _run_lazy_bootstrap_stage(root, install=_STAGE_INSTALL_AVAILABLE, builder="#!/bin/bash\nexit 0\n")
		_assert_lazy_failure_stage(root, result, boot, fall, "index_empty")


def test_lazy_stage_wrapper_missing() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		builder = """#!/bin/bash
mkdir -p "${RUNTIME_DIR}/semble/bin"
printf 'index' > "${SEMBLE_INDEX_PATH}"
printf '#!/bin/bash\\n' > "${RUNTIME_DIR}/semble/bin/semble"
chmod -x "${RUNTIME_DIR}/semble/bin/semble"
"""
		result, boot, fall = _run_lazy_bootstrap_stage(root, install=_STAGE_INSTALL_AVAILABLE, builder=builder)
		_assert_lazy_failure_stage(root, result, boot, fall, "wrapper_missing")


def test_lazy_stage_state_write_failed() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		real_mktemp = shutil.which("mktemp") or "/usr/bin/mktemp"
		mktemp_shim = f"""#!/bin/bash
case "$*" in
	*bootstrap.state.*) exit 1 ;;
esac
exec '{real_mktemp}' "$@"
"""
		builder = """#!/bin/bash
mkdir -p "${RUNTIME_DIR}/semble/bin"
printf 'index' > "${SEMBLE_INDEX_PATH}"
printf '#!/bin/bash\\n' > "${RUNTIME_DIR}/semble/bin/semble"
chmod +x "${RUNTIME_DIR}/semble/bin/semble"
"""
		result, boot, fall = _run_lazy_bootstrap_stage(
			root,
			install=_STAGE_INSTALL_AVAILABLE,
			builder=builder,
			shims={"mktemp": mktemp_shim},
		)
		# The failed-state write uses the same mktemp, so no state file is left (as before).
		_assert_lazy_failure_stage(root, result, boot, fall, "state_write_failed", expect_state_failed=False)


# ---------- install_detail= on stage=install_unavailable (#12946) ----------

_INSTALL_DETAIL_TOKENS = ("neutral_cwd", "python_missing", "mktemp_failed", "pip_failed", "pin_mismatch", "other")


def _run_lazy_with_result_bytes(root: Path, content: bytes, **kwargs):
	fixture = root / "result-fixture"
	fixture.write_bytes(content)
	return _run_lazy_bootstrap_stage(
		root,
		install=f"#!/bin/bash\ncat '{fixture}' > \"${{SEMBLE_INSTALL_RESULT_FILE}}\"\n",
		**kwargs,
	)


def test_lazy_stage_install_unavailable_reports_each_install_detail() -> None:
	for token in _INSTALL_DETAIL_TOKENS:
		with tempfile.TemporaryDirectory() as tmp:
			root = Path(tmp)
			result, boot, fall = _run_lazy_with_result_bytes(root, f"unavailable\n{token}\n".encode())
			_assert_lazy_failure_stage(root, result, boot, fall, "install_unavailable")
			assert f" stage=install_unavailable install_detail={token}" in boot[0], (token, boot)
			assert boot[0].count("install_detail=") == 1, boot
			assert "install_detail=" not in fall[0], fall


def test_lazy_stage_install_unavailable_invalid_detail_becomes_other() -> None:
	for second_line in (b"Pip_Failed", b"$(rm", b"pip_failed\r", b"pip_failed extra", b"", b"x" * 5000):
		with tempfile.TemporaryDirectory() as tmp:
			root = Path(tmp)
			result, boot, fall = _run_lazy_with_result_bytes(root, b"unavailable\n" + second_line + b"\n")
			_assert_lazy_failure_stage(root, result, boot, fall, "install_unavailable")
			assert " stage=install_unavailable install_detail=other" in boot[0], (second_line, boot)
			assert "$(rm" not in result.stderr
			assert "Pip_Failed" not in result.stderr


def test_lazy_stage_other_install_stages_have_no_install_detail() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		result, boot, fall = _run_lazy_bootstrap_stage(
			root,
			install="#!/bin/bash\nprintf 'unavailable\\npip_failed\\n' > \"${SEMBLE_INSTALL_RESULT_FILE}\"\nexit 3\n",
		)
		_assert_lazy_failure_stage(root, result, boot, fall, "install_failed")
		assert "install_detail=" not in result.stderr
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		result, boot, fall = _run_lazy_bootstrap_stage(
			root,
			install="#!/bin/bash\nprintf 'unavailable\\npip_failed\\n' > \"${SEMBLE_INSTALL_RESULT_FILE}\"\nsleep 6\n",
			extra_env={"SEMBLE_LAZY_BOOTSTRAP_TIMEOUT_SECS": "3"},
		)
		_assert_lazy_failure_stage(root, result, boot, fall, "install_timeout")
		assert "install_detail=" not in result.stderr


def test_lazy_install_success_detection_unchanged() -> None:
	# `available` alone still reaches the builder.
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		result, boot, fall = _run_lazy_with_result_bytes(
			root,
			b"available\n",
			builder="#!/bin/bash\nprintf 'build\\n' >> \"${RUNTIME_DIR}/builds\"\nexit 1\n",
		)
		_assert_lazy_failure_stage(root, result, boot, fall, "build_failed")
		assert (root / "builds").exists()
		assert "install_detail=" not in result.stderr
	# Anything after `available` is not success.
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		result, boot, fall = _run_lazy_with_result_bytes(
			root,
			b"available\npip_failed\n",
			builder="#!/bin/bash\nprintf 'build\\n' >> \"${RUNTIME_DIR}/builds\"\n",
		)
		_assert_lazy_failure_stage(root, result, boot, fall, "install_unavailable")
		assert not (root / "builds").exists()


def _run_real_installer(root: Path, env: dict[str, str]) -> tuple[subprocess.CompletedProcess, str]:
	result_file = root / "install-result"
	result = subprocess.run(
		["bash", str(INSTALLER)],
		cwd=root,
		env={
			**_base_env(),
			"HOME": str(root),
			"PYTHONDONTWRITEBYTECODE": "1",
			"PATH": "/usr/bin:/bin",
			"SEMBLE_INSTALL_RESULT_FILE": str(result_file),
			**env,
		},
		capture_output=True,
		text=True,
	)
	assert result.returncode == 0, result.stderr
	assert result.stdout == ""
	return result, result_file.read_text(encoding="utf-8")


def _fake_python(path: Path, pip_rc: int) -> None:
	_write_executable(
		path,
		"#!/usr/bin/env bash\n"
		"if [ \"${1:-}\" = \"-\" ]; then\n"
		"\tcat >/dev/null\n"
		"\tprintf '%s/bin\\n' \"${FAKE_USER_BASE:?}\"\n"
		"\texit 0\n"
		"fi\n"
		"if [ \"${1:-}\" = \"-m\" ] && [ \"${2:-}\" = \"pip\" ] && [ \"${3:-}\" = \"install\" ]; then\n"
		"\tprintf 'simulated pip result\\n' >&2\n"
		f"\texit {pip_rc}\n"
		"fi\n"
		"exit 2\n",
	)


def test_install_semble_result_file_names_pip_failed() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		_fake_python(root / "fakepython", 9)
		_, content = _run_real_installer(
			root,
			{"SEMBLE_PYTHON_BIN": str(root / "fakepython"), "FAKE_USER_BASE": str(root / "ub")},
		)
		assert content == "unavailable\npip_failed\n"


def test_install_semble_result_file_names_pin_mismatch() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		_fake_python(root / "fakepython", 0)
		_, content = _run_real_installer(
			root,
			{"SEMBLE_PYTHON_BIN": str(root / "fakepython"), "FAKE_USER_BASE": str(root / "ub")},
		)
		assert content == "unavailable\npin_mismatch\n"


def test_install_semble_result_file_names_python_missing() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		_, content = _run_real_installer(root, {"SEMBLE_PYTHON_BIN": str(root / "missing-python")})
		assert content == "unavailable\npython_missing\n"


def test_install_semble_result_file_names_mktemp_failures() -> None:
	real_mktemp = shutil.which("mktemp") or "/usr/bin/mktemp"
	for shim, expected in (
		# Fails only for plain files (the pip log), not for `-d` (neutral cwd).
		(f"#!/bin/bash\nif [ \"${{1:-}}\" = \"-d\" ]; then exec '{real_mktemp}' \"$@\"; fi\nexit 1\n", "mktemp_failed"),
		("#!/bin/bash\nexit 1\n", "neutral_cwd"),
	):
		with tempfile.TemporaryDirectory() as tmp:
			root = Path(tmp)
			shim_dir = root / "shims"
			shim_dir.mkdir()
			_write_executable(shim_dir / "mktemp", shim)
			_fake_python(root / "fakepython", 0)
			_, content = _run_real_installer(
				root,
				{
					"PATH": f"{shim_dir}:/usr/bin:/bin",
					"SEMBLE_PYTHON_BIN": str(root / "fakepython"),
					"FAKE_USER_BASE": str(root / "ub"),
				},
			)
			assert content == f"unavailable\n{expected}\n", (expected, content)


def test_install_semble_result_file_is_exactly_available_for_pinned_binary() -> None:
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		bin_dir = root / "bin"
		bin_dir.mkdir()
		_write_executable(
			bin_dir / "semble",
			"#!/usr/bin/env bash\n"
			"if [ \"${1:-}\" = \"--version\" ]; then printf 'semble 0.1.3\\n'; exit 0; fi\n"
			"exit 2\n",
		)
		_, content = _run_real_installer(
			root,
			{"PATH": f"{bin_dir}:/usr/bin:/bin", "SEMBLE_PYTHON_BIN": str(root / "missing-python")},
		)
		assert content == "available\n"


def main() -> int:
	test_funcs = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
	passed = 0
	failed = 0
	for func in test_funcs:
		name = func.__name__
		try:
			func()
			print(f"  PASS  {name}")
			passed += 1
		except Exception as e:
			print(f"  FAIL  {name}: {e}")
			failed += 1
	print(f"\n{passed} passed, {failed} failed, {passed + failed} total")
	return 1 if failed > 0 else 0


if __name__ == "__main__":
	raise SystemExit(main())
