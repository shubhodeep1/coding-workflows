#!/usr/bin/env python3
"""Issue #10817: the CUSTOM_TESTS / SKIP_TESTS text overrides of the
python-mongo-repo-checks family reach the container as valid JSON.

The fallback in tests/40_repo_checks.sh.j2 used to wrap the raw value in
quotes, so an override such as ``pytest -k "not slow"`` became invalid JSON,
json.loads exited 1 and the script stopped before any check ran. The rendered
script runs here against the fake ``docker compose exec`` from
test_validation_streaming_output.py, so no Docker is needed.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_validation_streaming_output import TEMPLATES_ROOT, _fake_docker_path  # noqa: E402
from test_validation_streaming_output import _render as _render_with_renderer  # noqa: E402

FAMILY = "python-mongo-repo-checks"
_TEMPLATE = TEMPLATES_ROOT / FAMILY / "tests" / "40_repo_checks.sh.j2"


def _render(family: str, out: Path) -> Path:
	# Use the real renderer whenever jinja2 is installed (CI). A
	# credential-free container without jinja2 still runs every test: this
	# template has no Jinja tags, and the renderer's Environment (default
	# delimiters, keep_trailing_newline=True, no line statements) renders a
	# tag-free template to the same bytes, so the template text is the
	# rendered script.
	if importlib.util.find_spec("jinja2") is not None:
		return _render_with_renderer(family, out)
	text = _TEMPLATE.read_text(encoding="utf-8")
	assert not re.search(r"\{\{|\{%|\{#", text), "template gained Jinja tags; jinja2 is required"
	script = out / "tests" / "40_repo_checks.sh"
	script.parent.mkdir(parents=True, exist_ok=True)
	script.write_text(text, encoding="utf-8")
	script.chmod(script.stat().st_mode | 0o111)
	return script


def _run(root: Path, script: Path, **overrides: str) -> subprocess.CompletedProcess[str]:
	env = {
		"PATH": _fake_docker_path(root),
		"HOME": str(root),
		"LOG_DIR": str(root / "logs"),
		"CUSTOM_TESTS_JSON": "",
		"SKIP_TESTS_JSON": "",
		"CUSTOM_TESTS": "",
		"SKIP_TESTS": "",
	}
	env.update(overrides)
	return subprocess.run(
		["bash", str(script)], cwd=root, env=env, capture_output=True, text=True, timeout=60, check=False,
	)


def _results(stdout: str) -> list[str]:
	return [line for line in stdout.splitlines() if re.match(r"^\s*(not )?ok\b", line)]


def test_text_override_with_double_quotes_runs_as_one_command() -> None:
	command = 'printf "%s\\n" "not slow"'
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		script = _render(FAMILY, root / "out")
		result = _run(root, script, CUSTOM_TESTS=command)
	assert result.returncode == 0, result.stdout + result.stderr
	lines = result.stdout.splitlines()
	assert "1..1" in lines
	assert _results(result.stdout) == [f"ok 1 - repo check command: {command}"]
	assert "# not slow" in lines


def test_text_override_cannot_split_into_two_commands() -> None:
	command = 'echo one", "echo two'
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		script = _render(FAMILY, root / "out")
		result = _run(root, script, CUSTOM_TESTS=command)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "1..1" in result.stdout.splitlines()
	assert _results(result.stdout) == [f"ok 1 - repo check command: {command}"]


def test_skip_text_override_with_double_quotes_skips_the_matching_command() -> None:
	skipped = 'echo "skip me"'
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		script = _render(FAMILY, root / "out")
		result = _run(
			root, script,
			CUSTOM_TESTS_JSON=json.dumps(["echo keep", skipped]),
			SKIP_TESTS=skipped,
		)
	assert result.returncode == 0, result.stdout + result.stderr
	lines = result.stdout.splitlines()
	assert "1..1" in lines
	assert _results(result.stdout) == ["ok 1 - repo check command: echo keep"]
	assert f"# skipped command by skip_tests: {skipped}" in lines


def test_text_override_keeps_backslash_tab_and_non_ascii_intact() -> None:
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		seen = root / "seen.txt"
		command = f"printf '%s' \"$REPO_CHECK_CMD\" > {seen} # back\\slash\tC:\\path é中 \"q\""
		script = _render(FAMILY, root / "out")
		result = _run(root, script, CUSTOM_TESTS=command)
		assert result.returncode == 0, result.stdout + result.stderr
		assert seen.read_text(encoding="utf-8") == command
	assert _results(result.stdout) == [f"ok 1 - repo check command: {command}"]


def test_json_override_still_wins_over_text_override() -> None:
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		script = _render(FAMILY, root / "out")
		result = _run(
			root, script,
			CUSTOM_TESTS_JSON='["echo from-json"]',
			CUSTOM_TESTS='echo "from text"',
		)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _results(result.stdout) == ["ok 1 - repo check command: echo from-json"]


def test_rendered_script_encodes_the_fallback() -> None:
	with tempfile.TemporaryDirectory() as td:
		root = Path(td)
		script = _render(FAMILY, root / "out")
		text = script.read_text(encoding="utf-8")
		syntax = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
	assert syntax.returncode == 0, syntax.stderr
	assert '"[\\"${CUSTOM_TESTS}\\"]"' not in text
	assert '"[\\"${SKIP_TESTS}\\"]"' not in text
	assert 'CUSTOM_TESTS_JSON="$(repo_checks_json_string_array "${CUSTOM_TESTS}")"' in text
	assert 'SKIP_TESTS_JSON="$(repo_checks_json_string_array "${SKIP_TESTS}")"' in text


def main() -> int:
	test_text_override_with_double_quotes_runs_as_one_command()
	test_text_override_cannot_split_into_two_commands()
	test_skip_text_override_with_double_quotes_skips_the_matching_command()
	test_text_override_keeps_backslash_tab_and_non_ascii_intact()
	test_json_override_still_wins_over_text_override()
	test_rendered_script_encodes_the_fallback()
	print("All repo-checks text override JSON tests passed.")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
