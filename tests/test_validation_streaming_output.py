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
  default reaches the runner byte-exact through load_env_file (#10871).
"""

from __future__ import annotations

import os
import re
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


def main() -> int:
	return pytest.main([__file__, "-q", "-p", "no:cacheprovider"])


if __name__ == "__main__":
	raise SystemExit(main())
