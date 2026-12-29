#!/usr/bin/env python3
"""Validation test output must reach the log while the test is still running.

scripts/validate_process.sh kills a validation run after VALIDATION_TIMEOUT
minutes in which validation.log does not grow. The driver used to write each
test script's output to a file and print it only after the script exited, and
the repo-checks families wrote each custom_tests command's output only to
logs/repo_check_<n>.log. A custom_tests step that ran longer than the timeout
(pip install plus a full pytest suite) was therefore killed while it was still
working (tele-funtoken-msg-scoring validate runs 39725752780, 39726381586 and
39736025924).

These tests pin that:
- scripts/validate_driver.sh and the runtime driver heredoc in
  scripts/validate_process.sh stream a test's output through tee while it
  runs and keep the test's exit status;
- the rendered 40_repo_checks.sh of python-mongo-repo-checks and node-runtime
  echo each command's output as TAP comments while it runs, keep its exit
  status, and never let a line from the command count as a TAP result;
- skip_tests entries are matched after the same leading/trailing whitespace
  trimming as custom_tests commands (issue #10859);
- plain CUSTOM_TESTS / SKIP_TESTS values reach the decoder as one env string,
  not spliced into JSON, so tab, quote and backslash padding survive (#10864);
- a plain value holding CR/LF is refused, and the rendered plain CUSTOM_TESTS
  default reaches the runner byte-exact through load_env_file (#10871);
- the test files a project changed or received through a default-branch sync
  run once before the long test groups: a real failure stops the run, any
  other outcome keeps the full run unchanged, and repository file names never
  reach a shell (#11793).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DRIVER = REPO_ROOT / "scripts" / "validate_driver.sh"
PROCESS = REPO_ROOT / "scripts" / "validate_process.sh"
RENDERER = REPO_ROOT / "scripts" / "render_validation_templates.py"
SCHEMA = REPO_ROOT / "scripts" / "templates" / "slot_manifest.schema.json"
TEMPLATES_ROOT = REPO_ROOT / "workflow-templates" / "validation-harness"
FIXTURES = REPO_ROOT / "examples" / "validation-fixtures"

# Runs `docker compose -f F exec -T [-e NAME[=VALUE]]... SERVICE CMD...` on the
# host, so the rendered script can be exercised without Docker.
FAKE_DOCKER = r"""#!/usr/bin/env bash
set -euo pipefail
while [ "$#" -gt 0 ] && [ "$1" != "exec" ]; do shift; done
[ "$#" -gt 0 ] || { echo "fake docker: no exec" >&2; exit 2; }
shift
while [ "$#" -gt 0 ]; do
	case "$1" in
		-T) shift ;;
		-e)
			case "$2" in
				*=*) export "$2" ;;
			esac
			shift 2
			;;
		*) break ;;
	esac
done
shift
exec "$@"
"""


def _extract_function(text: str, name: str) -> str:
	match = re.search(rf"^{name}\(\)\n\{{\n.*?^\}}\n", text, re.M | re.S)
	assert match is not None, f"{name} not found"
	return match.group(0)


def test_drivers_stream_test_output_through_tee() -> None:
	driver = DRIVER.read_text(encoding="utf-8")
	assert 'run_test_without_credentials "${test_file}" 2>&1 | tee "${test_log}"' in driver
	assert "exit_code=${PIPESTATUS[0]}" in driver
	# Only the synthesised branch, which writes its own log file, still prints it afterwards.
	single = _extract_function(driver, "run_single_test")
	synth_branch = single.split("if is_synthesised_test", 1)[1].split("\telse\n", 1)[0]
	assert 'cat "${test_log}"' in synth_branch
	assert single.count('cat "${test_log}"') == 1

	process = PROCESS.read_text(encoding="utf-8")
	assert 'run_test_without_credentials "${test_script}" 2>&1 | tee "${test_log}"' in process
	assert "test_rc=${PIPESTATUS[0]}" in process
	assert 'test_script_is_synthesised=1' in process
	assert 'if [ "${test_script_is_synthesised}" -eq 1 ]; then\n    cat "${test_log}" || true\n  fi' in process


@pytest.mark.parametrize("source", [DRIVER, PROCESS], ids=["validate_driver", "runtime_driver_heredoc"])
def test_driver_pipeline_streams_and_keeps_the_exit_status(source: Path) -> None:
	function_text = _extract_function(source.read_text(encoding="utf-8"), "run_test_without_credentials")
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		probe = root / "probe.sh"
		probe.write_text('#!/usr/bin/env bash\necho "ok 1 - early"\nsleep 3\necho "late"\nexit 7\n', encoding="utf-8")
		log = root / "probe.log"
		script = function_text + 'run_test_without_credentials "$1" 2>&1 | tee "$2"\necho "rc=${PIPESTATUS[0]}"\n'
		env = {"PATH": os.environ.get("PATH", ""), "HOME": str(root)}
		proc = subprocess.Popen(
			["bash", "-c", script, "harness", str(probe), str(log)],
			cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
		)
		assert proc.stdout is not None
		first = proc.stdout.readline()
		# The first line arrives while the test is still sleeping.
		assert first.strip() == "ok 1 - early"
		assert proc.poll() is None
		rest = proc.stdout.read()
		proc.wait(timeout=30)
	assert "late" in rest
	assert "rc=7" in rest


def _render(family: str, out: Path) -> Path:
	return _render_manifest(FIXTURES / f"{family}.yml", out)


def _render_manifest(manifest: Path, out: Path) -> Path:
	# The renderer needs PyYAML, jinja2 and jsonschema. CI installs them
	# (ci.yml); the credential-free pre-push gate container does not. Skip per
	# test there, the same pattern as test_render_validation_templates_env_overrides.py.
	pytest.importorskip("jsonschema", reason="jsonschema is required to run the renderer CLI")
	pytest.importorskip("jinja2", reason="jinja2 is required to render templates")
	pytest.importorskip("yaml", reason="PyYAML is required to run the renderer CLI")
	env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
	result = subprocess.run(
		[
			"python3", str(RENDERER),
			"--manifest", str(manifest),
			"--schema", str(SCHEMA),
			"--templates-root", str(TEMPLATES_ROOT),
			"--output-root", str(out),
		],
		capture_output=True, text=True, env=env, check=False,
	)
	assert result.returncode == 0, result.stderr
	return out / "tests" / "40_repo_checks.sh"


def _fake_docker_path(root: Path) -> str:
	bin_dir = root / "bin"
	bin_dir.mkdir()
	docker = bin_dir / "docker"
	docker.write_text(FAKE_DOCKER, encoding="utf-8")
	docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
	return f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"


@pytest.mark.parametrize("family", ["python-mongo-repo-checks", "node-runtime"])
def test_repo_checks_stream_command_output_as_tap_comments(family: str) -> None:
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		script = _render(family, root / "out")
		command = "echo first-line; echo 'ok 99 - from the command'; sleep 3; echo last-line"
		env = {
			"PATH": _fake_docker_path(root),
			"HOME": str(root),
			"LOG_DIR": str(root / "logs"),
			"CUSTOM_TESTS_JSON": f'["{command}"]',
			"SKIP_TESTS_JSON": "",
		}
		proc = subprocess.Popen(
			["bash", str(script)], cwd=root, env=env,
			stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
		)
		assert proc.stdout is not None
		seen: list[str] = []
		deadline = time.monotonic() + 20
		while time.monotonic() < deadline:
			line = proc.stdout.readline()
			if not line:
				break
			seen.append(line.rstrip("\n"))
			if line.rstrip("\n") == "# first-line":
				break
		# The command's first line is printed while the command is still sleeping.
		assert "# first-line" in seen, seen
		assert proc.poll() is None
		seen.extend(proc.stdout.read().splitlines())
		assert proc.wait(timeout=30) == 0, seen
		log_text = (root / "logs" / "repo_check_1.log").read_text(encoding="utf-8")
	assert "# ok 99 - from the command" in seen
	assert "# last-line" in seen
	# Only the script's own result counts: the command's "ok 99" stays a comment.
	results = [line for line in seen if re.match(r"^\s*(not )?ok\b", line)]
	assert results == [f"ok 1 - repo check command: {command}"], results
	assert any(line.startswith("# repo check 1 started ") for line in seen)
	assert any(line.startswith("# repo check 1 finished ") and line.endswith("(exit=0)") for line in seen)
	assert any(line.startswith("# repo checks: reading skip_tests and custom_tests ") for line in seen)
	# The per-command log still holds the raw output.
	assert "first-line\nok 99 - from the command\nlast-line\n" in log_text


@pytest.mark.parametrize("family", ["python-mongo-repo-checks", "node-runtime"])
def test_repo_checks_keep_a_failing_command_status(family: str) -> None:
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		script = _render(family, root / "out")
		env = {
			"PATH": _fake_docker_path(root),
			"HOME": str(root),
			"LOG_DIR": str(root / "logs"),
			"CUSTOM_TESTS_JSON": '["echo boom; exit 3"]',
			"SKIP_TESTS_JSON": "",
		}
		result = subprocess.run(
			["bash", str(script)], cwd=root, env=env, capture_output=True, text=True, timeout=60, check=False,
		)
	lines = result.stdout.splitlines()
	assert result.returncode == 1, result.stdout + result.stderr
	assert "not ok 1 - repo check command: echo boom; exit 3" in lines
	assert "# repo check command failed (exit=3)" in lines
	assert "# boom" in lines
	assert any(line.startswith("# repo check 1 finished ") and line.endswith("(exit=3)") for line in lines)


def _run_repo_checks_with_env(family: str, root: Path, extra_env: dict[str, str]) -> subprocess.CompletedProcess[str]:
	script = _render(family, root / "out")
	env = {
		"PATH": _fake_docker_path(root),
		"HOME": str(root),
		"LOG_DIR": str(root / "logs"),
		**extra_env,
	}
	return subprocess.run(
		["bash", str(script)], cwd=root, env=env, capture_output=True, text=True, timeout=60, check=False,
	)


def _assert_command_was_skipped(result: subprocess.CompletedProcess[str], root: Path) -> None:
	lines = result.stdout.splitlines()
	assert result.returncode == 0, result.stdout + result.stderr
	assert "ok 1 - all custom tests explicitly skipped" in lines, lines
	assert "# ran-skipped-cmd" not in lines, lines
	assert not (root / "logs" / "repo_check_1.log").exists()


@pytest.mark.parametrize("family", ["python-mongo-repo-checks", "node-runtime"])
def test_repo_checks_skip_matches_command_with_surrounding_spaces(family: str) -> None:
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result = _run_repo_checks_with_env(family, root, {
			"CUSTOM_TESTS_JSON": '["echo ran-skipped-cmd "]',
			"SKIP_TESTS_JSON": '["  echo ran-skipped-cmd  "]',
		})
		_assert_command_was_skipped(result, root)


@pytest.mark.parametrize(
	("custom_tests", "skip_tests"),
	[
		# Different padding on each side: both values must be trimmed to match.
		("echo ran-skipped-cmd ", " echo ran-skipped-cmd"),
		# The same value, padded on both ends, in both variables.
		("  echo ran-skipped-cmd  ", "  echo ran-skipped-cmd  "),
	],
)
def test_repo_checks_plain_skip_var_matches_command_with_surrounding_spaces(custom_tests: str, skip_tests: str) -> None:
	# Only python-mongo-repo-checks has the plain CUSTOM_TESTS/SKIP_TESTS fallback.
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result = _run_repo_checks_with_env("python-mongo-repo-checks", root, {
			"CUSTOM_TESTS_JSON": "",
			"SKIP_TESTS_JSON": "",
			"CUSTOM_TESTS": custom_tests,
			"SKIP_TESTS": skip_tests,
		})
		_assert_command_was_skipped(result, root)


@pytest.mark.parametrize(
	("custom_tests", "skip_tests"),
	[
		("echo ran-skipped-cmd", "\techo ran-skipped-cmd\t"),
		("\techo ran-skipped-cmd ", " echo ran-skipped-cmd\t"),
		('echo "ran-skipped-cmd"', ' echo "ran-skipped-cmd" '),
		# A literal backslash was an invalid JSON escape in the old splice.
		("echo ran-skipped-cmd\\x", " echo ran-skipped-cmd\\x\t"),
	],
)
def test_repo_checks_plain_vars_survive_tab_and_quote_padding(custom_tests: str, skip_tests: str) -> None:
	# Plain values used to be spliced into a JSON literal, so a tab or a quote
	# made json.loads fail and aborted the run (issue #10864).
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result = _run_repo_checks_with_env("python-mongo-repo-checks", root, {
			"CUSTOM_TESTS_JSON": "",
			"SKIP_TESTS_JSON": "",
			"CUSTOM_TESTS": custom_tests,
			"SKIP_TESTS": skip_tests,
		})
		_assert_command_was_skipped(result, root)


def test_repo_checks_plain_custom_var_with_quotes_runs() -> None:
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result = _run_repo_checks_with_env("python-mongo-repo-checks", root, {
			"CUSTOM_TESTS_JSON": "",
			"SKIP_TESTS_JSON": "",
			"CUSTOM_TESTS": 'echo "ran-plain-cmd"',
			"SKIP_TESTS": "",
		})
		script_text = (root / "out" / "tests" / "40_repo_checks.sh").read_text(encoding="utf-8")
	lines = result.stdout.splitlines()
	assert result.returncode == 0, result.stdout + result.stderr
	assert "# ran-plain-cmd" in lines, lines
	assert 'ok 1 - repo check command: echo "ran-plain-cmd"' in lines, lines
	# The plain values travel as env vars, never spliced into a JSON literal.
	assert '[\\"${SKIP_TESTS}\\"]' not in script_text
	assert '[\\"${CUSTOM_TESTS}\\"]' not in script_text
	assert '-e REPO_CHECKS_PLAIN_SKIP="${SKIP_TESTS}"' in script_text
	assert '-e REPO_CHECKS_PLAIN_CUSTOM="${CUSTOM_TESTS}"' in script_text


def test_repo_checks_json_var_wins_over_plain_var() -> None:
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result = _run_repo_checks_with_env("python-mongo-repo-checks", root, {
			"CUSTOM_TESTS_JSON": '["echo ran-skipped-cmd"]',
			"SKIP_TESTS_JSON": "[]",
			"CUSTOM_TESTS": "echo plain-must-not-run",
			"SKIP_TESTS": "echo ran-skipped-cmd",
		})
	lines = result.stdout.splitlines()
	assert result.returncode == 0, result.stdout + result.stderr
	# A non-empty SKIP_TESTS_JSON wins, so the plain SKIP_TESTS is ignored.
	assert "ok 1 - repo check command: echo ran-skipped-cmd" in lines, lines
	assert "# ran-skipped-cmd" in lines, lines
	# A non-empty CUSTOM_TESTS_JSON wins, so the plain CUSTOM_TESTS never runs.
	assert "# plain-must-not-run" not in lines, lines


@pytest.mark.parametrize("separator", ["\n", "\r"], ids=["lf", "cr"])
@pytest.mark.parametrize("plain_var", ["CUSTOM_TESTS", "SKIP_TESTS"])
def test_repo_checks_plain_vars_refuse_line_breaks(plain_var: str, separator: str) -> None:
	# A line break in a plain value would be split into several commands or skip
	# entries by the newline-delimited read; it is refused instead (issue #10871).
	plain_values = {"CUSTOM_TESTS": "echo ran-plain-cmd", "SKIP_TESTS": ""}
	plain_values[plain_var] = f"echo ran-split-a{separator}echo ran-split-b"
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result = _run_repo_checks_with_env("python-mongo-repo-checks", root, {
			"CUSTOM_TESTS_JSON": "",
			"SKIP_TESTS_JSON": "",
			**plain_values,
		})
		ran_any = (root / "logs" / "repo_check_1.log").exists()
	assert result.returncode != 0, result.stdout + result.stderr
	assert f"invalid {plain_var}" in result.stderr, result.stderr
	assert "ran-split" not in result.stdout, result.stdout
	assert "ran-plain-cmd" not in result.stdout, result.stdout
	assert "repo check 1 started" not in result.stdout, result.stdout
	assert not ran_any


def _driver_load_env_file_for_streaming_test() -> str:
	driver_text = DRIVER.read_text(encoding="utf-8")
	start = driver_text.index("load_env_file()\n{")
	end = driver_text.index("\n}\n", start)
	return driver_text[start : end + 3]


def test_repo_checks_rendered_plain_default_reaches_runner_byte_exact() -> None:
	# With CUSTOM_TESTS_JSON overridden to "", the runner falls back to the
	# generated plain CUSTOM_TESTS default from validate.env. load_env_file never
	# unescapes, so that default must be written byte-exact (issue #10871).
	yaml = pytest.importorskip("yaml", reason="PyYAML is required to write the manifest")
	manifest = yaml.safe_load((FIXTURES / "python-mongo-repo-checks.yml").read_text(encoding="utf-8"))
	manifest["custom_tests"] = ['echo "ran-plain-cmd"']
	manifest["env_overrides"] = {"CUSTOM_TESTS_JSON": "", "SKIP_TESTS_JSON": ""}
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		manifest_path = root / "validate.yml"
		manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
		script = _render_manifest(manifest_path, root / "out")
		harness = (
			"set -euo pipefail\n"
			+ _driver_load_env_file_for_streaming_test()
			+ 'load_env_file "$1"\nexec bash "$2"\n'
		)
		env = {
			"PATH": _fake_docker_path(root),
			"HOME": str(root),
			"LOG_DIR": str(root / "logs"),
		}
		result = subprocess.run(
			["bash", "-c", harness, "harness", str(root / "out" / "validate.env"), str(script)],
			cwd=root, env=env, capture_output=True, text=True, timeout=60, check=False,
		)
	lines = result.stdout.splitlines()
	assert result.returncode == 0, result.stdout + result.stderr
	assert "# ran-plain-cmd" in lines, lines
	assert 'ok 1 - repo check command: echo "ran-plain-cmd"' in lines, lines


# --- Early changed-file tests (#11793) --------------------------------------

TEMPLATE_40 = TEMPLATES_ROOT / "python-mongo-repo-checks" / "tests" / "40_repo_checks.sh.j2"
EARLY_BEGIN = "# BEGIN validation early tests (#11793)\n"
EARLY_END = "# END validation early tests (#11793)\n"
EARLY_CUSTOM_TESTS = ["echo setup-ran > setup.marker", "pytest -q tests", "pytest -q tests/slow"]

# Records each call; the early check is the call carrying -rfE.
FAKE_PYTEST = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "${FAKE_PYTEST_LOG}"
case " $* " in
	*" -rfE "*)
		case "${FAKE_EARLY_MODE:-pass}" in
			fail) echo "FAILED tests/test_new.py::test_new - assert 0"; echo "1 failed"; exit 1 ;;
			fail_integration)
				case " $* " in
					*" tests/integration/"*) echo "FAILED tests/integration/test_live.py::test_x - assert 0"; echo "1 failed"; exit 1 ;;
				esac
				echo "1 passed"; exit 0
				;;
			exit5) echo "no tests ran"; exit 5 ;;
			timeout) echo "early-tests: time cap reached after 900s"; exit 124 ;;
			*) echo "1 passed"; exit 0 ;;
		esac
		;;
esac
last="${!#}"
echo "group-ran ${last}"
touch "group_$(printf '%s' "${last}" | tr '/' '_').marker"
"""


def _early_record(files: list[str], reason: str = "ready") -> str:
	return json.dumps({
		"schema": "validation_early_tests.v1",
		"head": "a" * 40,
		"fork_point": "b" * 40,
		"reason": reason,
		"files": files,
		"dropped": 0,
	})


def _run_early(
	root: Path,
	*,
	files_on_disk: list[str],
	record: str | None,
	custom_tests: list[str] | None = None,
	mode: str = "pass",
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
	script = _render("python-mongo-repo-checks", root / "out")
	path = _fake_docker_path(root)
	pytest_bin = root / "bin" / "pytest"
	pytest_bin.write_text(FAKE_PYTEST, encoding="utf-8")
	pytest_bin.chmod(pytest_bin.stat().st_mode | stat.S_IXUSR)
	for name in files_on_disk:
		target = root / name
		target.parent.mkdir(parents=True, exist_ok=True)
		target.write_text("def test_x():\n\tpass\n", encoding="utf-8")
	if record is not None:
		(root / "out" / "early_tests.json").write_text(record, encoding="utf-8")
	pytest_log = root / "pytest_calls.log"
	env = {
		"PATH": path,
		"HOME": str(root),
		"LOG_DIR": str(root / "logs"),
		"CUSTOM_TESTS_JSON": json.dumps(custom_tests if custom_tests is not None else EARLY_CUSTOM_TESTS),
		"SKIP_TESTS_JSON": "",
		"FAKE_PYTEST_LOG": str(pytest_log),
		"FAKE_EARLY_MODE": mode,
	}
	result = subprocess.run(
		["bash", str(script)], cwd=root, env=env, capture_output=True, text=True, timeout=120, check=False,
	)
	calls = pytest_log.read_text(encoding="utf-8").splitlines() if pytest_log.exists() else []
	return result, calls


def _tap_results(lines: list[str]) -> list[str]:
	return [line for line in lines if re.match(r"^(not )?ok\b", line)]


def test_repo_checks_early_tests_failure_stops_before_long_group() -> None:
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result, calls = _run_early(
			root,
			files_on_disk=["tests/test_new.py"],
			record=_early_record(["tests/test_new.py"]),
			mode="fail",
		)
		setup_ran = (root / "setup.marker").exists()
		first_group_ran = (root / "group_tests.marker").exists()
		second_group_ran = (root / "group_tests_slow.marker").exists()
	lines = result.stdout.splitlines()
	assert result.returncode == 1, result.stdout + result.stderr
	assert "1..4" in lines, lines
	assert _tap_results(lines) == [
		"ok 1 - repo check command: echo setup-ran > setup.marker",
		"not ok 2 - early changed-file tests (1 files)",
	], lines
	assert "# failing: FAILED tests/test_new.py::test_new - assert 0" in lines, lines
	assert "# VALIDATION_EARLY_TESTS outcome=failed files=1 reason=tests_failed" in lines, lines
	assert calls == ["-q -rfE tests/test_new.py"], calls
	assert setup_ran
	assert not first_group_ran
	assert not second_group_ran


def test_repo_checks_early_tests_pass_keeps_full_run() -> None:
	files = ["app/test_outside.py", "tests/slow/test_slow.py", "tests/test_missing.py", "tests/test_new.py"]
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result, calls = _run_early(
			root,
			files_on_disk=["app/test_outside.py", "tests/slow/test_slow.py", "tests/test_new.py"],
			record=_early_record(files),
		)
		groups_ran = [(root / name).exists() for name in ("setup.marker", "group_tests.marker", "group_tests_slow.marker")]
	lines = result.stdout.splitlines()
	assert result.returncode == 0, result.stdout + result.stderr
	assert "1..4" in lines, lines
	assert _tap_results(lines) == [
		"ok 1 - repo check command: echo setup-ran > setup.marker",
		"ok 2 - early changed-file tests (2 files): passed",
		"ok 3 - repo check command: pytest -q tests",
		"ok 4 - repo check command: pytest -q tests/slow",
	], lines
	assert "# VALIDATION_EARLY_TESTS outcome=passed files=2 reason=tests_passed" in lines, lines
	assert sum(1 for line in lines if "VALIDATION_EARLY_TESTS " in line) == 1
	assert any(line.startswith("# early changed-file tests started ") for line in lines)
	# Outside tests/ and the named directories, or missing: not run early.
	assert calls == ["-q -rfE tests/slow/test_slow.py tests/test_new.py", "-q tests", "-q tests/slow"], calls
	assert groups_ran == [True, True, True]


def test_repo_checks_early_tests_drop_narrowing_options() -> None:
	custom = [
		"PYTHONPATH=. pytest -q -x -k smoke --cov=app --junitxml out.xml -m 'not integration' --ignore=tests/slow tests",
	]
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result, calls = _run_early(
			root,
			files_on_disk=["tests/test_new.py", "tests/slow/test_slow.py"],
			record=_early_record(["tests/slow/test_slow.py", "tests/test_new.py"]),
			custom_tests=custom,
		)
	assert result.returncode == 0, result.stdout + result.stderr
	# Coverage and JUnit options are dropped; the selection options -k, -m and
	# --ignore are kept, and the ignored directory's test file is not listed.
	assert calls[0] == "-q -x -k smoke -m not integration --ignore=tests/slow -rfE tests/test_new.py", calls


def test_repo_checks_early_tests_keep_deselect() -> None:
	custom = ["pytest -q --deselect tests/test_new.py::test_flaky tests"]
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result, calls = _run_early(
			root,
			files_on_disk=["tests/test_new.py"],
			record=_early_record(["tests/test_new.py"]),
			custom_tests=custom,
		)
	assert result.returncode == 0, result.stdout + result.stderr
	assert calls[0] == "-q --deselect tests/test_new.py::test_flaky -rfE tests/test_new.py", calls


def test_repo_checks_early_tests_scope_is_the_first_pytest_entry() -> None:
	# A file only a later entry runs (with its own env) is not run early under
	# the first entry's settings, and neither is a file no entry names.
	custom = [
		"echo setup-ran > setup.marker",
		"pytest -q tests/unit",
		"RUN_INTEGRATION=1 pytest -q tests/integration",
	]
	files = ["tests/integration/test_live.py", "tests/other/test_loose.py", "tests/unit/test_u.py"]
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result, calls = _run_early(root, files_on_disk=files, record=_early_record(files), custom_tests=custom)
	lines = result.stdout.splitlines()
	assert result.returncode == 0, result.stdout + result.stderr
	assert calls[0] == "-q -rfE tests/unit/test_u.py", calls
	assert "# VALIDATION_EARLY_TESTS outcome=passed files=1 reason=tests_passed" in lines, lines


def test_repo_checks_early_tests_scope_adds_later_entries_with_same_settings() -> None:
	# A later pytest entry with the same env, launcher and options adds the
	# directories it names; a file no such entry names is still left out.
	custom = ["echo setup-ran > setup.marker", "pytest -q tests/unit", "pytest -q tests/integration"]
	files = ["tests/integration/test_live.py", "tests/other/test_loose.py"]
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result, calls = _run_early(root, files_on_disk=files, record=_early_record(files), custom_tests=custom)
	lines = result.stdout.splitlines()
	assert result.returncode == 0, result.stdout + result.stderr
	assert calls[0] == "-q -rfE tests/integration/test_live.py", calls
	assert "# VALIDATION_EARLY_TESTS outcome=passed files=1 reason=tests_passed" in lines, lines


def test_repo_checks_early_tests_scope_skips_basename_clash_across_entries() -> None:
	# Separate entries run in separate pytest processes in the full run. One
	# early call with files of two entries could clash on same-named test or
	# helper modules (no __init__.py), so each entry's files get their own
	# early pytest call, in custom_tests order; no changed file is left out.
	custom = ["pytest -q tests/unit", "pytest -q tests/integration"]
	files = [
		"tests/integration/test_live.py", "tests/integration/test_models.py",
		"tests/unit/test_models.py", "tests/unit/test_u.py",
	]
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result, calls = _run_early(root, files_on_disk=files, record=_early_record(files), custom_tests=custom)
	lines = result.stdout.splitlines()
	assert result.returncode == 0, result.stdout + result.stderr
	assert calls[:2] == [
		"-q -rfE tests/unit/test_models.py tests/unit/test_u.py",
		"-q -rfE tests/integration/test_live.py tests/integration/test_models.py",
	], calls
	assert "ok 1 - early changed-file tests (4 files): passed" in lines, lines
	assert "# VALIDATION_EARLY_TESTS outcome=passed files=4 reason=tests_passed" in lines, lines
	# Both entries still run in the full run.
	assert calls[2:] == ["-q tests/unit", "-q tests/integration"], calls


def test_repo_checks_early_tests_later_group_failure_stops_the_run() -> None:
	# A failing test owned by a later same-settings entry is still reported
	# before the first long group, after the earlier group's early call passes.
	custom = ["pytest -q tests/unit", "pytest -q tests/integration"]
	files = ["tests/integration/test_live.py", "tests/unit/test_u.py"]
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result, calls = _run_early(
			root, files_on_disk=files, record=_early_record(files), custom_tests=custom, mode="fail_integration",
		)
	lines = result.stdout.splitlines()
	assert result.returncode == 1, result.stdout + result.stderr
	assert calls == ["-q -rfE tests/unit/test_u.py", "-q -rfE tests/integration/test_live.py"], calls
	assert _tap_results(lines) == ["not ok 1 - early changed-file tests (2 files)"], lines
	assert "# failing: FAILED tests/integration/test_live.py::test_x - assert 0" in lines, lines
	assert "# VALIDATION_EARLY_TESTS outcome=failed files=2 reason=tests_failed" in lines, lines


def test_repo_checks_early_tests_cap_counts_every_group() -> None:
	custom = ["pytest -q tests/unit", "pytest -q tests/integration"]
	files = [f"tests/unit/test_u{n:02d}.py" for n in range(30)] + [f"tests/integration/test_i{n:02d}.py" for n in range(11)]
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result, calls = _run_early(root, files_on_disk=files, record=_early_record(files), custom_tests=custom)
	lines = result.stdout.splitlines()
	assert result.returncode == 0, result.stdout + result.stderr
	assert "# VALIDATION_EARLY_TESTS outcome=skipped files=41 reason=over_cap" in lines, lines
	assert calls == ["-q tests/unit", "-q tests/integration"], calls


def test_repo_checks_early_tests_scope_stops_at_a_later_setup_entry() -> None:
	# An entry after another setup step may depend on it, so it adds no scope.
	custom = ["pytest -q tests/unit", "echo more-setup", "pytest -q tests/integration"]
	files = ["tests/integration/test_live.py", "tests/unit/test_u.py"]
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result, calls = _run_early(root, files_on_disk=files, record=_early_record(files), custom_tests=custom)
	assert result.returncode == 0, result.stdout + result.stderr
	assert calls[0] == "-q -rfE tests/unit/test_u.py", calls


def test_repo_checks_early_tests_cov_value_is_not_a_test_path() -> None:
	custom = ["pytest -q --cov app --cov-context test tests"]
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result, calls = _run_early(
			root,
			files_on_disk=["app/test_x.py", "test/test_y.py", "tests/test_new.py"],
			record=_early_record(["app/test_x.py", "test/test_y.py", "tests/test_new.py"]),
			custom_tests=custom,
		)
	assert result.returncode == 0, result.stdout + result.stderr
	assert calls[0] == "-q -rfE tests/test_new.py", calls


def test_repo_checks_early_tests_nested_config_is_not_run_early() -> None:
	# With no config file, pytest's rootdir and conftest cutoff are the working
	# directory for both calls, so the early call gets no --rootdir. A config
	# file below the entry's path root would be read only by the early call
	# (its arguments are the files), so a file under one is left to the full
	# run; a config at or above the entry's root is read by both calls.
	cases = [
		(["pytest -q tests"], [], ["tests/unit/test_u.py"], "-q -rfE tests/unit/test_u.py"),
		(["pytest -q tests"], ["pyproject.toml"], ["tests/unit/test_u.py"], "-q -rfE tests/unit/test_u.py"),
		(["pytest -q tests"], ["tests/setup.cfg"], ["tests/unit/test_u.py"], "-q -rfE tests/unit/test_u.py"),
		(["pytest -q tests"], ["tests/unit/pytest.ini"], ["tests/test_top.py", "tests/unit/test_u.py"], "-q -rfE tests/test_top.py"),
		(["pytest -q tests"], ["tests/unit/pytest.ini"], ["tests/unit/test_u.py"], None),
		(["pytest -q"], ["tests/setup.py"], ["tests/unit/test_u.py"], None),
		# pytest 9 also reads pytest.toml and .pytest.toml as config files.
		(["pytest -q tests"], ["tests/unit/pytest.toml"], ["tests/unit/test_u.py"], None),
		(["pytest -q tests"], ["tests/unit/.pytest.toml"], ["tests/unit/test_u.py"], None),
		# A tox.ini or setup.cfg without a pytest section is not a pytest config.
		(["pytest -q tests"], ["tests/unit/tox.ini"], ["tests/unit/test_u.py"], "-q -rfE tests/unit/test_u.py"),
		(["pytest -q tests"], ["tests/unit/setup.cfg"], ["tests/unit/test_u.py"], "-q -rfE tests/unit/test_u.py"),
	]
	for entries, markers, files, expected in cases:
		with tempfile.TemporaryDirectory() as td:
			root = Path(td)
			result, calls = _run_early(
				root, files_on_disk=[*files, *markers], record=_early_record(files), custom_tests=entries,
			)
		lines = result.stdout.splitlines()
		assert result.returncode == 0, result.stdout + result.stderr
		assert all("--rootdir" not in call for call in calls), calls
		if expected is None:
			assert "# VALIDATION_EARLY_TESTS outcome=skipped files=0 reason=nested_config" in lines, (entries, markers, lines)
			assert all(" -rfE " not in f" {call} " for call in calls), calls
		else:
			assert calls[0] == expected, (entries, markers, calls)
			left_out = len(files) - len(expected.split()) + 2
			note = f"# early changed-file tests: {left_out} files left to the full run (nested_config)"
			assert (note in lines) == (left_out > 0), (entries, markers, lines)


@pytest.mark.parametrize(("name", "section"), [("setup.cfg", "[tool:pytest]"), ("tox.ini", "[pytest]")])
def test_repo_checks_early_tests_nested_config_with_pytest_section(name: str, section: str) -> None:
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		marker = root / "tests" / "unit" / name
		marker.parent.mkdir(parents=True)
		marker.write_text(f"{section}\naddopts = -q\n", encoding="utf-8")
		result, calls = _run_early(
			root,
			files_on_disk=["tests/unit/test_u.py"],
			record=_early_record(["tests/unit/test_u.py"]),
			custom_tests=["pytest -q tests"],
		)
	lines = result.stdout.splitlines()
	assert result.returncode == 0, result.stdout + result.stderr
	assert "# VALIDATION_EARLY_TESTS outcome=skipped files=0 reason=nested_config" in lines, lines
	assert all(" -rfE " not in f" {call} " for call in calls), calls


def test_repo_checks_early_tests_hostile_names_never_reach_a_shell() -> None:
	hostile = ["tests/test_$(touch pwned).py", "tests/test_a b.py", "-rf/test_x.py", "tests/test_`touch pwned`.py"]
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result, calls = _run_early(
			root,
			files_on_disk=[*hostile, "tests/test_ok.py"],
			record=_early_record([*hostile, "tests/test_nl\n.py", "tests/../test_up.py", "tests/test_ok.py"]),
		)
		pwned = (root / "pwned").exists() or (root / "tests" / "pwned").exists()
	lines = result.stdout.splitlines()
	assert result.returncode == 0, result.stdout + result.stderr
	assert calls[0] == "-q -rfE tests/test_ok.py", calls
	assert "# VALIDATION_EARLY_TESTS outcome=passed files=1 reason=tests_passed" in lines, lines
	assert not pwned


@pytest.mark.parametrize(
	("case", "expected_outcome", "expected_ok"),
	[
		("over_cap", "outcome=skipped files=41 reason=over_cap", None),
		("no_pytest_entry", "outcome=skipped files=0 reason=no_pytest_entry", None),
		("no_file_list", "outcome=skipped files=0 reason=no_file_list", None),
		("not_ready", "outcome=skipped files=0 reason=fetch_failed", None),
		("bad_reason", "outcome=skipped files=0 reason=list_invalid", None),
		("exit5", "outcome=skipped files=1 reason=no_tests_collected", "ok 2 - early changed-file tests (1 files): skipped"),
		("timeout", "outcome=timeout files=1 reason=time_cap", "ok 2 - early changed-file tests (1 files): timeout"),
	],
)
def test_repo_checks_early_tests_skip_reasons_keep_full_run(case: str, expected_outcome: str, expected_ok: str | None) -> None:
	files = ["tests/test_new.py"]
	record: str | None = _early_record(files)
	custom = EARLY_CUSTOM_TESTS
	mode = "pass"
	if case == "over_cap":
		files = [f"tests/test_n{n:02d}.py" for n in range(41)]
		record = _early_record(files)
	elif case == "no_pytest_entry":
		custom = ["echo setup-ran > setup.marker", "echo only-echo"]
	elif case == "no_file_list":
		record = None
	elif case == "not_ready":
		record = _early_record([], reason="fetch_failed")
	elif case == "bad_reason":
		record = _early_record([], reason="Bad Reason $(x)")
	elif case in ("exit5", "timeout"):
		mode = case
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		result, calls = _run_early(root, files_on_disk=files, record=record, custom_tests=custom, mode=mode)
	lines = result.stdout.splitlines()
	assert result.returncode == 0, result.stdout + result.stderr
	assert f"# VALIDATION_EARLY_TESTS {expected_outcome}" in lines, lines
	results = _tap_results(lines)
	if expected_ok is None:
		assert not any("early changed-file tests" in line for line in results), results
		assert all(" -rfE " not in f" {call} " for call in calls), calls
		assert f"1..{len(custom)}" in lines, lines
	else:
		assert expected_ok in results, results
		assert calls[1:] == ["-q tests", "-q tests/slow"], calls
	# Every custom_tests entry still ran.
	assert len([r for r in results if "repo check command" in r]) == len(custom), results


def _early_run_source() -> str:
	text = TEMPLATE_40.read_text(encoding="utf-8")
	match = re.search(r"IFS= read -r -d '' EARLY_RUN_PY <<'PY' \|\| true\n(.*?)\nPY\n", text, re.S)
	assert match is not None
	return match.group(1)


def test_repo_checks_early_run_time_cap_kills_the_process_group() -> None:
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		pid_file = root / "child.pid"
		started = time.monotonic()
		result = subprocess.run(
			["python3", "-c", _early_run_source(), "1", "1", "MARK=1",
				"bash", "-c", f'sleep 60 & echo $! > "{pid_file}"; wait'],
			cwd=root, capture_output=True, text=True, timeout=60, check=False,
		)
		elapsed = time.monotonic() - started
		grandchild = int(pid_file.read_text(encoding="utf-8").strip())
	assert result.returncode == 124, result.stdout + result.stderr
	assert "early-tests: time cap reached after" in result.stdout
	assert elapsed < 30
	deadline = time.monotonic() + 5
	alive = True
	while time.monotonic() < deadline:
		try:
			state = Path(f"/proc/{grandchild}/stat").read_text(encoding="utf-8").split(")")[-1].split()[0]
		except OSError:
			alive = False
			break
		if state == "Z":
			alive = False
			break
		time.sleep(0.1)
	if alive:
		os.kill(grandchild, signal.SIGKILL)
	assert not alive


def test_node_runtime_repo_checks_have_no_early_tests() -> None:
	with tempfile.TemporaryDirectory() as td:
		script = _render("node-runtime", Path(td) / "out")
		assert "VALIDATION_EARLY_TESTS" not in script.read_text(encoding="utf-8")


def _early_host_block() -> str:
	text = PROCESS.read_text(encoding="utf-8")
	start = text.index(EARLY_BEGIN)
	end = text.index(EARLY_END, start)
	return text[start:end + len(EARLY_END)]


def _git(repo: Path, *args: str) -> str:
	env = {
		"PATH": os.environ.get("PATH", ""),
		"HOME": str(repo),
		"GIT_CONFIG_NOSYSTEM": "1",
		"GIT_CONFIG_GLOBAL": "/dev/null",
		"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
		"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
	}
	return subprocess.run(
		["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=True,
	).stdout.strip()


def _write(repo: Path, name: str, text: str = "x = 1\n") -> None:
	target = repo / name
	target.parent.mkdir(parents=True, exist_ok=True)
	target.write_text(text, encoding="utf-8")


def _commit(repo: Path, message: str) -> str:
	_git(repo, "add", "-A")
	_git(repo, "commit", "-q", "-m", message)
	return _git(repo, "rev-parse", "HEAD")


def _host_repo(root: Path, family: str = "python-mongo-repo-checks") -> tuple[Path, str]:
	repo = root / "repo"
	repo.mkdir()
	_git(repo, "init", "-q", "-b", "main")
	_write(repo, ".ai/validate.yml", f'type: "{family}"\ncustom_tests:\n  - pytest -q tests\n')
	_write(repo, "tests/test_base.py")
	base = _commit(repo, "base")
	return repo, base


def _run_host(repo: Path, runtime: Path, body: str, *, event: dict | None = None) -> subprocess.CompletedProcess[str]:
	if shutil.which("jq") is None:
		pytest.skip("jq is required by the validate_process.sh early-tests block")
	runtime.mkdir(parents=True, exist_ok=True)
	event_path = runtime.parent / "event.json"
	event_path.write_text(json.dumps(event if event is not None else {"repository": {"default_branch": "main"}}), encoding="utf-8")
	block_path = runtime.parent / "early_block.sh"
	block_path.write_text(_early_host_block(), encoding="utf-8")
	harness = (
		"set -euo pipefail\n"
		f'RUNTIME_DIR="{runtime}"\n'
		f'GITHUB_EVENT_PATH="{event_path}"\n'
		"GITHUB_REPOSITORY=owner/repo\n"
		f'source "{block_path}"\n'
		+ body
	)
	env = {
		"PATH": os.environ.get("PATH", ""),
		"HOME": str(repo),
		"GIT_CONFIG_NOSYSTEM": "1",
		"GIT_CONFIG_GLOBAL": "/dev/null",
		"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
		"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
	}
	return subprocess.run(["bash", "-c", harness], cwd=repo, env=env, capture_output=True, text=True, timeout=60, check=False)


def _stub_fetch(ref: str, marker: Path | None = None) -> str:
	touch = f'touch "{marker}"; ' if marker is not None else ""
	return f'validation_early_tests_fetch() {{ {touch}git update-ref refs/validation-early-tests/default "{ref}"; }}\n'


def test_validate_process_early_tests_lists_project_and_synced_files() -> None:
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		repo, base = _host_repo(root)
		_git(repo, "checkout", "-q", "-b", "project")
		_write(repo, "tests/test_project.py")
		_write(repo, "tests/helper.py")
		_commit(repo, "project work")
		_git(repo, "checkout", "-q", "main")
		_write(repo, "tests/test_synced.py")
		_commit(repo, "main adds a repo-wide test")
		_git(repo, "checkout", "-q", "project")
		_git(repo, "merge", "-q", "--no-ff", "-m", "sync main", "main")
		(repo / "tests" / "test_link.py").symlink_to("test_project.py")
		_write(repo, "tests/test_$(touch pwned).py")
		(repo / "tests" / "test_base.py").unlink()
		_commit(repo, "more project work")
		_git(repo, "checkout", "-q", "main")
		_write(repo, "tests/test_after_sync.py")
		main_tip = _commit(repo, "main moves on")
		_git(repo, "checkout", "-q", "project")
		head = _git(repo, "rev-parse", "HEAD")
		runtime = root / "runtime"
		result = _run_host(repo, runtime, _stub_fetch(main_tip) + "validation_early_tests_prepare\n")
		record = json.loads((runtime / "validation_early_tests.json").read_text(encoding="utf-8"))
		pwned = (repo / "pwned").exists()
	assert result.returncode == 0, result.stdout + result.stderr
	assert record["schema"] == "validation_early_tests.v1"
	assert record["reason"] == "ready"
	assert record["head"] == head
	assert record["fork_point"] == base
	# Project and sync-arrived tests; deleted, symlinked, non-test, not-yet-synced and hostile names are out.
	assert record["files"] == ["tests/test_project.py", "tests/test_synced.py"]
	assert record["dropped"] == 2
	assert f"VALIDATION_EARLY_TESTS_LIST outcome=ready files=2 reason=ready dropped=2 fork_point={base[:12]}" in result.stdout.splitlines()
	assert not pwned


def _prepare_record(root: Path, body: str, *, event: dict | None = None, family: str = "python-mongo-repo-checks", setup=None) -> tuple[subprocess.CompletedProcess[str], dict | None, Path]:
	repo, base = _host_repo(root, family)
	if setup is not None:
		body = setup(repo, base) + body
	runtime = root / "runtime"
	result = _run_host(repo, runtime, body, event=event)
	record_path = runtime / "validation_early_tests.json"
	record = json.loads(record_path.read_text(encoding="utf-8")) if record_path.exists() else None
	return result, record, repo


def test_validate_process_early_tests_skip_reasons() -> None:
	def project_branch(repo: Path, base: str) -> str:
		_git(repo, "checkout", "-q", "-b", "project")
		_write(repo, "tests/test_one.py")
		_write(repo, "tests/test_two.py")
		_commit(repo, "project work")
		return _stub_fetch(base)

	def same_as_main(repo: Path, base: str) -> str:
		return _stub_fetch(base)

	def orphan_main(repo: Path, base: str) -> str:
		_git(repo, "checkout", "-q", "--orphan", "other")
		_write(repo, "README.md")
		other = _commit(repo, "unrelated root")
		_git(repo, "checkout", "-q", "main")
		return _stub_fetch(other)

	cases = [
		("no_project_commits", same_as_main, "validation_early_tests_prepare\n", None),
		("no_fork_point", orphan_main, "validation_early_tests_prepare\n", None),
		("fetch_failed", None, "validation_early_tests_fetch() { return 1; }\nvalidation_early_tests_prepare\n", None),
		("default_branch_unknown", None, "validation_early_tests_fetch() { exit 9; }\nvalidation_early_tests_prepare\n", {"repository": {}}),
		("list_over_cap", project_branch, "VALIDATION_EARLY_TESTS_HOST_CAP=1\nvalidation_early_tests_prepare\n", None),
	]
	for reason, setup, body, event in cases:
		with tempfile.TemporaryDirectory() as td:
			result, record, _repo = _prepare_record(Path(td), body, event=event, setup=setup)
		assert result.returncode == 0, (reason, result.stdout + result.stderr)
		assert record is not None, reason
		assert record["reason"] == reason, (reason, record)
		assert record["files"] == [], reason
		assert f"VALIDATION_EARLY_TESTS_LIST outcome=skipped files=0 reason={reason} " in result.stdout, (reason, result.stdout)

	# Another family writes nothing and never fetches.
	with tempfile.TemporaryDirectory() as td:
		marker = Path(td) / "fetched"
		result, record, _repo = _prepare_record(
			Path(td), _stub_fetch("HEAD", marker) + "validation_early_tests_prepare\n", family="node-runtime",
		)
		fetched = marker.exists()
	assert result.returncode == 0, result.stdout + result.stderr
	assert record is None
	assert not fetched
	assert "VALIDATION_EARLY_TESTS_LIST" not in result.stdout

	# A re-run (self-heal re-exec) reuses the first record without fetching.
	with tempfile.TemporaryDirectory() as td:
		marker = Path(td) / "fetched"
		result, record, _repo = _prepare_record(
			Path(td),
			"validation_early_tests_fetch() { return 1; }\nvalidation_early_tests_prepare\n"
			+ _stub_fetch("HEAD", marker) + "validation_early_tests_prepare\n",
		)
		fetched = marker.exists()
	assert result.returncode == 0, result.stdout + result.stderr
	assert record is not None and record["reason"] == "fetch_failed"
	assert not fetched

	# Stage copies a ready record for the same HEAD and replaces a planted copy.
	with tempfile.TemporaryDirectory() as td:
		result, record, repo = _prepare_record(
			Path(td),
			"validation_early_tests_prepare\nmkdir -p validation\n"
			"printf '{\"planted\": true}' > validation/early_tests.json\nvalidation_early_tests_stage\n",
			setup=project_branch,
		)
		staged = json.loads((repo / "validation" / "early_tests.json").read_text(encoding="utf-8"))
	assert result.returncode == 0, result.stdout + result.stderr
	assert staged == record
	assert staged["files"] == ["tests/test_one.py", "tests/test_two.py"]

	# Stage after HEAD moved gives a head_changed skip record.
	with tempfile.TemporaryDirectory() as td:
		result, record, repo = _prepare_record(
			Path(td),
			"validation_early_tests_prepare\necho y > moved.txt\ngit add moved.txt\ngit commit -q -m moved\n"
			"mkdir -p validation\nvalidation_early_tests_stage\n",
			setup=project_branch,
		)
		staged = json.loads((repo / "validation" / "early_tests.json").read_text(encoding="utf-8"))
	assert result.returncode == 0, result.stdout + result.stderr
	assert record is not None and record["reason"] == "ready"
	assert staged["reason"] == "head_changed"
	assert staged["files"] == []
	assert "VALIDATION_EARLY_TESTS_LIST outcome=skipped files=0 reason=head_changed" in result.stdout

	# A symlinked validation/ is refused before anything is removed through it.
	with tempfile.TemporaryDirectory() as td:
		outside = Path(td) / "outside"
		outside.mkdir()
		(outside / "early_tests.json").write_text("keep", encoding="utf-8")
		result, record, repo = _prepare_record(
			Path(td),
			f'validation_early_tests_prepare\nln -s "{outside}" validation\nvalidation_early_tests_stage\n',
			setup=project_branch,
		)
		kept = (outside / "early_tests.json").read_text(encoding="utf-8")
	assert result.returncode == 0, result.stdout + result.stderr
	assert kept == "keep"
	assert "VALIDATION_EARLY_TESTS_LIST outcome=skipped files=0 reason=stage_failed" in result.stdout

	# Without a host record a planted copy is removed, not handed to the harness.
	with tempfile.TemporaryDirectory() as td:
		result, record, repo = _prepare_record(
			Path(td),
			"mkdir -p validation\nprintf '{\"planted\": true}' > validation/early_tests.json\nvalidation_early_tests_stage\n",
		)
		planted_left = (repo / "validation" / "early_tests.json").exists()
	assert result.returncode == 0, result.stdout + result.stderr
	assert record is None
	assert not planted_left


def test_validate_process_wires_early_tests_before_model_phases_and_sandbox() -> None:
	text = PROCESS.read_text(encoding="utf-8")
	prepare_at = text.index("\nvalidation_early_tests_prepare || true\n")
	assert text.index("VALIDATE_DRIVER_SNAPSHOT_STATE_FILE=") < prepare_at < text.index("CREATED_FIX_ISSUES_JSON=")
	stage_at = text.index("\nvalidation_early_tests_stage || true\n")
	assert text.index('VALIDATION_USE_CANONICAL_WRAPPER="true"') < stage_at < text.index("\nvalidation_phase_breadcrumb provision\n")


def main() -> int:
	return pytest.main([__file__, "-q", "-p", "no:cacheprovider"])


if __name__ == "__main__":
	raise SystemExit(main())
