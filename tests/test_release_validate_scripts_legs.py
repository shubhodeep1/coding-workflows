"""Release gate `validate-scripts` runs its two long suites as parallel matrix legs (#10220, #11674).

The serial job used 58-93% of its 135-minute `timeout-minutes` one week after
the last raise (runs 45518188323, 45734337628, 45927857867, 46009933351), so
#10220 split it into an `orchestrate-poll` leg and a `unit-tests` leg. Those
two legs still took 85 and 78 minutes (run 50933949825), so #11674 runs
5 orchestrate-poll legs (CI's group split) and 6 unit-tests legs (the
`NR % total == index` slice of scripts/release_gate_validate_scripts_leg.sh's
command list), keeping the job id, step names and the aggregate result
`validate` waits on. #12880 raised the orchestrate-poll legs to 8 after run
53180218556 had orchestrate-poll leg 2 at 33m48s of 45 minutes.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

try:
	import yaml
except ImportError:  # CI installs PyYAML; credential-free gate containers may not.
	yaml = None

REPO_ROOT = Path(__file__).resolve().parent.parent
GATE = REPO_ROOT / ".github" / "workflows" / "test-and-mark-stable.yml"
LEG_SCRIPT = REPO_ROOT / "scripts" / "release_gate_validate_scripts_leg.sh"
LEGS = ["orchestrate-poll", "unit-tests"]
# #11674: legs per suite; the step env counts must match these.
# #12880: 5 -> 8 orchestrate-poll legs.
POLL_LEGS = 8
UNIT_LEGS = 6
LEG_COUNTS = {"orchestrate-poll": POLL_LEGS, "unit-tests": UNIT_LEGS}
TIMEOUT_MINUTES = 45
# The per-leg target (#11674); the timeout keeps at least 25% headroom over it.
LEG_TARGET_MINUTES = 25
# #11819: the original #11674 target above stays 25, but the estimate for the
# longest leg after the promote-cycle split (leg 2, about 27-34 min from run
# 51341789738, see the timeout comment in test-and-mark-stable.yml) is above
# it. The timeout must still keep 25% headroom over the top of that estimate.
LONGEST_LEG_ESTIMATE_MINUTES_11819 = 34
# #12880: run 53180218556 had orchestrate-poll leg 2 at 33m48s with 5 legs;
# with 8 legs the longest orchestrate-poll leg is about 33.8 x 5/8 = 21 min.
LONGEST_LEG_ESTIMATE_MINUTES_12880 = 21
# #11819: each promote-cycle file is its own entry; the tail order sets these
# legs so the two heavy files run apart on the legs with the most headroom
# (run 51341789738).
PROMOTE_CYCLE_LEGS_11819 = {
	"tests/test_auto_release_stable.py": 1,
	"tests/test_orchestrate_poll_promote_cycle.py": 2,
	"tests/test_promote_main_cycle.py": 3,
	"tests/test_implement_blocked_verdict_terminalizes.py": 4,
	"tests/test_apply_analysis_on_main.py": 5,
}
MARK_STABLE = REPO_ROOT / ".github" / "workflows" / "mark-stable.yml"

SETUP_STEPS = ["Checkout repository", "Setup Python", "Install Python test dependencies"]
POLL_STEP = "Orchestrate poll process unit tests"
UNIT_STEP = "Unit tests"
# Steps that are not split run once per gate, in one unit-tests leg (#11674 AD-1, D3).
UNIT_LEG_0_STEPS = [
	"Claude asset tests (CLAUDE.md, .claude hooks, scripts, commands)",
	"Prompt files integrity",
	"Script-workflow cross-reference",
]
UNIT_LEG_1_STEPS = [
	"YAML lint",
	"Shell script syntax check",
	"ShellCheck static analysis",
	"Python syntax check",
	"Python lint (ruff)",
]
DIAG_STEP = "git diagnostic (checkout exit-128 probe)"
# The ordered step list before #10220; the split must not rename or reorder it.
EXPECTED_STEP_NAMES = [
	"Checkout repository",
	"Setup Python",
	"YAML lint",
	"Shell script syntax check",
	"ShellCheck static analysis",
	"Python syntax check",
	"Python lint (ruff)",
	"Install Python test dependencies",
	POLL_STEP,
	"Unit tests",
	"Claude asset tests (CLAUDE.md, .claude hooks, scripts, commands)",
	"Prompt files integrity",
	"Script-workflow cross-reference",
	DIAG_STEP,
]


def _scalar(raw: str):
	value = raw.strip()
	if value.startswith("{") and value.endswith("}"):
		pairs = [item.partition(":") for item in value[1:-1].split(",") if item.strip()]
		return {key.strip(): _scalar(rest) for key, _, rest in pairs}
	if value.startswith("[") and value.endswith("]"):
		return [_scalar(item) for item in value[1:-1].split(",") if item.strip()]
	if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
		return value[1:-1]
	if value in ("true", "false"):
		return value == "true"
	if re.fullmatch(r"-?\d+", value):
		return int(value)
	return value


def _indent(line: str) -> int:
	return len(line) - len(line.lstrip(" "))


def _mapping(lines: list[str], start: int, indent: int) -> tuple[dict, int]:
	"""Parse the block mapping at `indent` from lines[start:] (the subset this file's jobs use)."""
	out: dict = {}
	i = start
	while i < len(lines):
		line = lines[i]
		stripped = line.strip()
		if not stripped or stripped.startswith("#"):
			i += 1
			continue
		if _indent(line) < indent:
			break
		if _indent(line) > indent or stripped.startswith("- "):
			i += 1
			continue
		key, _, rest = stripped.partition(":")
		rest = rest.strip()
		i += 1
		if rest in (">-", ">", "|", "|-"):
			block = []
			while i < len(lines) and (not lines[i].strip() or _indent(lines[i]) > indent):
				block.append(lines[i].strip())
				i += 1
			out[key] = (" " if rest.startswith(">") else "\n").join(part for part in block if part)
		elif rest:
			out[key] = _scalar(rest)
		elif key in ("steps", "include"):
			out[key], i = _steps_list(lines, i, indent + 2)
		else:
			out[key], i = _mapping(lines, i, indent + 2)
	return out, i


def _anchor_step(lines: list[str], anchor: str) -> dict:
	for index, line in enumerate(lines):
		if line.strip() == f"- &{anchor}":
			step, _ = _mapping(lines, index + 1, _indent(line) + 2)
			return step
	raise AssertionError(f"anchor {anchor} not found")


def _steps_list(lines: list[str], start: int, indent: int) -> tuple[list, int]:
	steps: list = []
	i = start
	while i < len(lines):
		line = lines[i]
		stripped = line.strip()
		if not stripped or stripped.startswith("#"):
			i += 1
			continue
		if _indent(line) < indent:
			break
		if _indent(line) == indent and stripped.startswith("- "):
			item = stripped[2:].strip()
			if item.startswith("*"):
				steps.append(_anchor_step(ALL_LINES_CACHE[0], item[1:]))
				i += 1
				continue
			if item.startswith("{"):
				steps.append(_scalar(item))
				i += 1
				continue
			step, i = _mapping(lines, i + 1, indent + 2)
			if item:
				key, _, rest = item.partition(":")
				step = {key: _scalar(rest), **step}
			steps.append(step)
			continue
		i += 1
	return steps, i


ALL_LINES_CACHE: list[list[str]] = []


def _jobs_without_yaml(text: str) -> dict:
	"""Text fallback when PyYAML is missing: parse only the jobs these tests read."""
	lines = text.splitlines()
	ALL_LINES_CACHE[:] = [lines]
	jobs: dict = {}
	for name in ("validate-scripts", "validate"):
		start = lines.index(f"  {name}:")
		jobs[name], _ = _mapping(lines, start + 1, 4)
	return jobs


def _jobs() -> dict:
	text = GATE.read_text(encoding="utf-8")
	if yaml is None:
		return _jobs_without_yaml(text)
	return yaml.safe_load(text)["jobs"]


def _job_text() -> str:
	text = GATE.read_text(encoding="utf-8")
	start = text.index("\n  validate-scripts:\n")
	end = text.index("\n  workflow-log-analysis-test:\n", start)
	return text[start:end]


def _steps() -> dict[str, dict]:
	return {step["name"]: step for step in _jobs()["validate-scripts"]["steps"]}


def _leg_script(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
	full_env = {k: v for k, v in os.environ.items() if not k.startswith("RELEASE_GATE_UNIT_TESTS_")}
	full_env.update(env or {})
	return subprocess.run(["bash", str(LEG_SCRIPT), *args], capture_output=True, text=True, env=full_env,
		cwd=str(REPO_ROOT), timeout=60, check=False)


def _command_list() -> list[str]:
	result = _leg_script("list")
	assert result.returncode == 0, result.stderr
	return result.stdout.splitlines()


def test_job_is_an_eleven_leg_matrix_with_a_45_minute_budget() -> None:
	job = _jobs()["validate-scripts"]
	assert job["needs"] == ["source", "resolve-version"]
	assert job["timeout-minutes"] == TIMEOUT_MINUTES
	assert job["timeout-minutes"] >= 1.25 * LEG_TARGET_MINUTES
	assert job["timeout-minutes"] >= 1.25 * LONGEST_LEG_ESTIMATE_MINUTES_11819
	assert job["timeout-minutes"] >= 1.25 * LONGEST_LEG_ESTIMATE_MINUTES_12880
	assert "name" not in job, "a job name would change the leg names budget watch and operator tooling match"
	strategy = job["strategy"]
	expected = [{"leg": leg, "index": index} for leg in LEGS for index in range(LEG_COUNTS[leg])]
	assert strategy["matrix"] == {"include": expected}
	# 14 legs since #12880 (8 orchestrate-poll + 6 unit-tests); the name keeps "eleven" (§10).
	assert strategy["max-parallel"] == POLL_LEGS + UNIT_LEGS == 14
	assert strategy["fail-fast"] is False


def test_step_names_and_order_are_unchanged() -> None:
	names = [step["name"] for step in _jobs()["validate-scripts"]["steps"]]
	assert names == EXPECTED_STEP_NAMES


def test_each_step_runs_in_the_intended_leg() -> None:
	steps = _steps()
	for name in SETUP_STEPS:
		assert "if" not in steps[name], name
	assert steps[POLL_STEP]["if"] == "matrix.leg == 'orchestrate-poll'"
	assert steps[UNIT_STEP]["if"] == "matrix.leg == 'unit-tests'"
	for name in UNIT_LEG_0_STEPS:
		assert steps[name]["if"] == "matrix.leg == 'unit-tests' && matrix.index == 0", name
	for name in UNIT_LEG_1_STEPS:
		assert steps[name]["if"] == "matrix.leg == 'unit-tests' && matrix.index == 1", name
	assert steps[DIAG_STEP]["if"] == "always()"


def test_every_leg_condition_names_a_listed_leg() -> None:
	for name, step in _steps().items():
		condition = str(step.get("if", ""))
		for leg in re.findall(r"matrix\.leg == '([^']*)'", condition):
			assert leg in LEGS, (name, leg)
		if "matrix" in condition:
			match = re.fullmatch(r"matrix\.leg == '([^']*)'(?: && matrix\.index == (\d+))?", condition)
			assert match, (name, condition)
			if match.group(2) is not None:
				assert int(match.group(2)) < LEG_COUNTS[match.group(1)], (name, condition)
	# Every leg runs at least one test step, so neither leg is empty.
	conditions = [str(step.get("if", "")) for step in _steps().values()]
	for leg in LEGS:
		assert f"matrix.leg == '{leg}'" in conditions, leg


def test_step_leg_counts_match_the_matrix() -> None:
	include = _jobs()["validate-scripts"]["strategy"]["matrix"]["include"]
	steps = _steps()
	for leg, step_name, index_key, count_key in (
		("orchestrate-poll", POLL_STEP, "CI_POLL_TEST_GROUP_INDEX", "CI_POLL_TEST_GROUP_COUNT"),
		("unit-tests", UNIT_STEP, "RELEASE_GATE_UNIT_TESTS_LEG_INDEX", "RELEASE_GATE_UNIT_TESTS_LEG_COUNT"),
	):
		indices = sorted(int(entry["index"]) for entry in include if entry["leg"] == leg)
		env = steps[step_name]["env"]
		assert str(env[count_key]) == str(len(indices)) == str(LEG_COUNTS[leg]), leg
		assert indices == list(range(len(indices))), leg
		assert env[index_key] == "${{ matrix.index }}", leg


def test_unit_tests_step_runs_the_leg_script() -> None:
	run = _steps()[UNIT_STEP]["run"]
	assert "bash scripts/release_gate_validate_scripts_leg.sh run" in run
	assert "${{" not in run
	assert "tests/test_" not in run, "the command list lives in the leg script"


def test_registry_comment_names_only_commands_the_leg_script_runs() -> None:
	# Registration tests (e.g. tests/test_conflict_manifest_union_contract.py)
	# read the workflow text; the registry comment above "Unit tests" names
	# their invocations, and each must be a real entry of the leg list.
	text = GATE.read_text(encoding="utf-8")
	registry = [line.strip()[1:].strip() for line in text.splitlines()
		if line.startswith("      #   PYTHONDONTWRITEBYTECODE=1 python3 ")]
	assert registry, "registry comment missing"
	commands = set(_command_list())
	for entry in registry:
		assert entry in commands, entry
	assert "PYTHONDONTWRITEBYTECODE=1 python3 tests/test_conflict_manifest_union_contract.py" in registry
	# tests/test_conflict_guard_hook_template_merge.py::test_workflows_register_conflict_resolve_tests reads these.
	for name in ("test_review_conflict_resolve_sandbox_only.py", "test_conflict_guard_hook_template_merge.py"):
		assert f"PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests/{name}" in registry, name


def test_command_list_is_complete_and_sound() -> None:
	commands = _command_list()
	assert len(commands) >= UNIT_LEGS
	assert len(commands) == len(set(commands)), "duplicate command lines"
	assert not [c for c in commands if "test_orchestrate_poll_process.py" in c]
	for command in commands:
		assert command.startswith("PYTHONDONTWRITEBYTECODE=1 python3 "), command
		for path in re.findall(r"tests/[\w./-]+\.py", command):
			assert (REPO_ROOT / path).is_file(), path


def test_every_command_lands_in_exactly_one_unit_tests_leg() -> None:
	commands = _command_list()
	seen: list[str] = []
	for index in range(UNIT_LEGS):
		result = _leg_script("select", str(index), str(UNIT_LEGS))
		assert result.returncode == 0, result.stderr
		chosen = result.stdout.splitlines()
		# awk's NR is 1-based: `NR % total == index`.
		assert chosen == [c for n, c in enumerate(commands, 1) if n % UNIT_LEGS == index], index
		assert chosen, f"unit-tests leg {index} is empty"
		seen.extend(chosen)
	assert sorted(seen) == sorted(commands)


def test_promote_cycle_modules_each_run_as_their_own_entry() -> None:
	commands = _command_list()
	for path in PROMOTE_CYCLE_LEGS_11819:
		entries = [c for c in commands if path in c.split()]
		assert entries == [f"PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q {path}"], (path, entries)
	for command in commands:
		named = [p for p in PROMOTE_CYCLE_LEGS_11819 if p in command.split()]
		assert len(named) <= 1, command
	# Coverage parity: the same files as the serial promote-cycle line in mark-stable.yml.
	serial = [line for line in MARK_STABLE.read_text(encoding="utf-8").splitlines()
		if "python3 -m pytest" in line and "tests/test_promote_main_cycle.py" in line]
	assert len(serial) == 1, (serial, "mark-stable.yml promote-cycle pytest line not found exactly once; update the #11819 parity check")
	assert set(re.findall(r"tests/[\w./-]+\.py", serial[0])) == set(PROMOTE_CYCLE_LEGS_11819)


def test_heavy_promote_cycle_modules_land_on_separate_light_legs() -> None:
	legs: dict[str, int] = {}
	for index in range(UNIT_LEGS):
		result = _leg_script("select", str(index), str(UNIT_LEGS))
		assert result.returncode == 0, result.stderr
		for command in result.stdout.splitlines():
			for path in PROMOTE_CYCLE_LEGS_11819:
				if path in command.split():
					legs[path] = index
	message = "#11819: leg mapping chosen from run 51341789738 timings; re-check them before reordering"
	assert legs == PROMOTE_CYCLE_LEGS_11819, message
	assert len(set(legs.values())) == len(legs), message
	heavy_main = legs["tests/test_promote_main_cycle.py"]
	heavy_poll = legs["tests/test_orchestrate_poll_promote_cycle.py"]
	assert heavy_main != heavy_poll, message
	assert heavy_main in {0, 2, 3} and heavy_poll in {0, 2, 3}, message


def test_invalid_leg_fails() -> None:
	for index, count in (("6", "6"), ("-1", "6"), ("0", "0"), ("x", "6"), ("0", "y")):
		result = _leg_script(env={"RELEASE_GATE_UNIT_TESTS_LEG_INDEX": index, "RELEASE_GATE_UNIT_TESTS_LEG_COUNT": count})
		assert result.returncode == 1, (index, count, result.stdout)
		assert f"::error::Invalid release gate unit-tests leg '{index}' of '{count}'." in result.stdout
		result = _leg_script("select", index, count)
		assert result.returncode == 1 and "Invalid release gate unit-tests leg" in result.stdout


def test_empty_leg_fails() -> None:
	total = len(_command_list())
	count = total + 5
	result = _leg_script(env={"RELEASE_GATE_UNIT_TESTS_LEG_INDEX": str(total + 1), "RELEASE_GATE_UNIT_TESTS_LEG_COUNT": str(count)})
	assert result.returncode == 1, result.stdout
	assert f"::error::Release gate unit-tests leg {total + 1} of {count} has no tests ({total} commands in total)." in result.stdout


def test_validate_still_requires_validate_scripts_success() -> None:
	validate = _jobs()["validate"]
	assert "validate-scripts" in validate["needs"]
	assert "needs.validate-scripts.result == 'success'" in validate["if"]


def test_timeout_comment_keeps_history_and_records_the_split() -> None:
	text = _job_text()
	comment = text[: text.index(f"    timeout-minutes: {TIMEOUT_MINUTES}\n")]
	for run_id in ("33073743283", "39526632477", "44689548109", "36374918973"):
		assert run_id in comment, run_id
	for run_id in ("45518188323", "45734337628", "45927857867", "46009933351"):
		assert run_id in comment, run_id
	assert "#10220" in comment
	assert "max-parallel: 2" in comment
	assert "scripts/ci_budget_watch.py" in comment
	for marker in ("#11674", "50933949825", "50870271514", "max-parallel: 11", "#11819", "51341789738", "#12066", "51869967899", "#12880", "53180218556"):
		assert marker in comment, marker


def test_workflow_stays_under_the_size_guard() -> None:
	assert GATE.stat().st_size < 480_000


# --- Per-test time limit (issue #11980) ---------------------------------------

def _pytest_timeout_probe(tmp: Path, env: dict[str, str], plugin: bool) -> subprocess.CompletedProcess:
	"""Run release_gate_unit_tests_pytest_timeout alone with a stub python3."""
	text = LEG_SCRIPT.read_text(encoding="utf-8")
	match = re.search(r"^release_gate_unit_tests_pytest_timeout\(\)\n\{\n.*?^\}\n", text, re.S | re.M)
	assert match, "release_gate_unit_tests_pytest_timeout is missing"
	bin_dir = tmp / "bin"
	bin_dir.mkdir()
	stub = bin_dir / "python3"
	stub.write_text("#!/usr/bin/env bash\nexit %d\n" % (0 if plugin else 1), encoding="utf-8")
	stub.chmod(0o755)
	probe = tmp / "probe.sh"
	probe.write_text("set -euo pipefail\n" + match.group(0) + 'release_gate_unit_tests_pytest_timeout\necho "ADDOPTS=${PYTEST_ADDOPTS:-}"\n', encoding="utf-8")
	full_env = {k: v for k, v in os.environ.items() if k not in ("RELEASE_GATE_PYTEST_TIMEOUT_SECS", "PYTEST_ADDOPTS")}
	full_env["PATH"] = f"{bin_dir}:{full_env.get('PATH', '')}"
	full_env.update(env)
	return subprocess.run(["bash", str(probe)], capture_output=True, text=True, env=full_env, timeout=60, check=False)


def test_pytest_timeout_is_set_when_the_plugin_imports(tmp_path: Path) -> None:
	result = _pytest_timeout_probe(tmp_path, {}, plugin=True)
	assert result.returncode == 0, result.stderr
	assert "RELEASE_GATE_PYTEST_TIMEOUT outcome=on secs=600\n" in result.stdout
	assert "ADDOPTS=--timeout=600 --timeout-method=signal\n" in result.stdout


def test_pytest_timeout_keeps_existing_addopts_and_clamps(tmp_path: Path) -> None:
	for raw, secs in (("5", 60), ("9999", 2400), ("10000", 2400), ("900", 900), ("abc", 600), ("-5", 600), ("00600", 600)):
		sub = tmp_path / raw
		sub.mkdir()
		result = _pytest_timeout_probe(sub, {"RELEASE_GATE_PYTEST_TIMEOUT_SECS": raw, "PYTEST_ADDOPTS": "-p no:cacheprovider"}, plugin=True)
		assert result.returncode == 0, result.stderr
		assert f"RELEASE_GATE_PYTEST_TIMEOUT outcome=on secs={secs}\n" in result.stdout, (raw, result.stdout)
		assert f"ADDOPTS=-p no:cacheprovider --timeout={secs} --timeout-method=signal\n" in result.stdout


def test_pytest_timeout_zero_disables_and_missing_plugin_warns(tmp_path: Path) -> None:
	off = tmp_path / "off"
	off.mkdir()
	result = _pytest_timeout_probe(off, {"RELEASE_GATE_PYTEST_TIMEOUT_SECS": "0"}, plugin=True)
	assert "RELEASE_GATE_PYTEST_TIMEOUT outcome=disabled secs=0\n" in result.stdout
	assert "ADDOPTS=\n" in result.stdout
	zeros = tmp_path / "zeros"
	zeros.mkdir()
	result = _pytest_timeout_probe(zeros, {"RELEASE_GATE_PYTEST_TIMEOUT_SECS": "000000"}, plugin=True)
	assert "RELEASE_GATE_PYTEST_TIMEOUT outcome=disabled secs=0\n" in result.stdout
	missing = tmp_path / "missing"
	missing.mkdir()
	result = _pytest_timeout_probe(missing, {}, plugin=False)
	assert result.returncode == 0, result.stderr
	assert "RELEASE_GATE_PYTEST_TIMEOUT outcome=plugin_missing secs=600\n" in result.stdout
	assert "::warning::pytest-timeout is not installed" in result.stdout
	assert "ADDOPTS=\n" in result.stdout


def test_pytest_timeout_is_wired_into_the_gate() -> None:
	run_line = _steps()["Install Python test dependencies"]["run"]
	assert re.search(r"pip install --quiet .*\bpytest-timeout\b", run_line), run_line
	env = _steps()[UNIT_STEP].get("env") or {}
	assert env.get("RELEASE_GATE_PYTEST_TIMEOUT_SECS") == "${{ vars.RELEASE_GATE_PYTEST_TIMEOUT_SECS || '600' }}"
	text = LEG_SCRIPT.read_text(encoding="utf-8")
	run_body = text[text.index("release_gate_unit_tests_run()\n"):]
	assert "\trelease_gate_unit_tests_pytest_timeout\n" in run_body


# --- Local pytest shards for heavy entries (issue #12066) ---------------------

SHARDED_FILE_12066 = "tests/test_orchestrate_poll_promote_cycle.py"
FAKE_MODULE_12066 = "tests/test_fake_shards_12066.py"
FAKE_TESTS_12066 = """import os

import pytest


def _record(name):
	with open(os.environ["FAKE_SHARDS_RECORD_12066"], "a", encoding="utf-8") as handle:
		handle.write(name + "\\n")


def test_one():
	_record("one")


def test_two():
	_record("two")


def test_three():
	_record("three")


@pytest.mark.parametrize("case", ["x", "y"])
def test_param(case):
	_record("param-" + case)


def test_five():
	_record("five")


def test_six():
	_record("six")
"""
FAKE_RECORDS_12066 = ["five", "one", "param-x", "param-y", "six", "three", "two"]


def _script_function_12066(name: str) -> str:
	text = LEG_SCRIPT.read_text(encoding="utf-8")
	match = re.search(r"^" + re.escape(name) + r"\(\)\n\{\n.*?^\}\n", text, re.S | re.M)
	assert match, f"{name} is missing"
	return match.group(0)


def _clean_env_12066(extra: dict[str, str] | None = None) -> dict[str, str]:
	env = {k: v for k, v in os.environ.items()
		if not k.startswith("RELEASE_GATE_") and k not in ("PYTEST_ADDOPTS", "RUNNER_TEMP")}
	env.update(extra or {})
	return env


def _fake_project_12066(tmp: Path, body: str) -> Path:
	(tmp / "tests").mkdir(parents=True)
	# A config file pins rootdir, so node ids start with tests/.
	(tmp / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
	(tmp / FAKE_MODULE_12066).write_text(body, encoding="utf-8")
	return tmp / "record.txt"


def _run_shards_12066(tmp: Path, count: str, record: Path) -> subprocess.CompletedProcess:
	return subprocess.run(["bash", str(LEG_SCRIPT), "pytest-shards", count, FAKE_MODULE_12066],
		capture_output=True, text=True, cwd=str(tmp), timeout=120, check=False,
		env=_clean_env_12066({"FAKE_SHARDS_RECORD_12066": str(record), "PYTHONDONTWRITEBYTECODE": "1"}))


def _records_12066(record: Path) -> list[str]:
	if not record.exists():
		return []
	return sorted(record.read_text(encoding="utf-8").split())


def test_sharded_entries_are_plain_pytest_lines_12066(tmp_path: Path) -> None:
	probe = tmp_path / "probe.sh"
	probe.write_text(_script_function_12066("release_gate_unit_tests_sharded_files")
		+ "release_gate_unit_tests_sharded_files\n", encoding="utf-8")
	result = subprocess.run(["bash", str(probe)], capture_output=True, text=True, timeout=60, check=False)
	assert result.returncode == 0, result.stderr
	registry = result.stdout.split()
	assert SHARDED_FILE_12066 in registry
	commands = _command_list()
	for path in registry:
		assert (REPO_ROOT / path).is_file(), path
		entries = [c for c in commands if path in c.split()]
		assert entries == [f"PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q {path}"], (path, entries)


def test_pytest_shards_run_every_test_once_12066(tmp_path: Path) -> None:
	record = _fake_project_12066(tmp_path, FAKE_TESTS_12066)
	result = _run_shards_12066(tmp_path, "3", record)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _records_12066(record) == FAKE_RECORDS_12066
	summary = [line for line in result.stdout.splitlines() if line.startswith("RELEASE_GATE_PYTEST_SHARDS ")]
	assert len(summary) == 1, result.stdout
	assert re.fullmatch(
		rf"RELEASE_GATE_PYTEST_SHARDS file={re.escape(FAKE_MODULE_12066)} shards=3 tests=6 outcome=ok failed_shards=none secs=\d+",
		summary[0]), summary[0]
	for shard in range(3):
		assert f"::group::release gate pytest shard {shard} {FAKE_MODULE_12066}" in result.stdout
	assert not list(tmp_path.glob(".pytest_cache")), "shards must not write .pytest_cache"


def test_pytest_shards_fail_when_a_test_fails_12066(tmp_path: Path) -> None:
	record = _fake_project_12066(tmp_path, FAKE_TESTS_12066 + "\n\ndef test_broken():\n\tassert False, 'broken-12066'\n")
	result = _run_shards_12066(tmp_path, "3", record)
	assert result.returncode != 0, result.stdout
	assert _records_12066(record) == FAKE_RECORDS_12066
	match = re.search(r"^RELEASE_GATE_PYTEST_SHARDS .* tests=7 outcome=failed failed_shards=(\d) secs=\d+$", result.stdout, re.M)
	assert match, result.stdout
	shard = match.group(1)
	assert f"::error::release gate pytest shards failed for {FAKE_MODULE_12066}: {shard}" in result.stdout
	tail = result.stdout[result.stdout.index(f"--- release gate pytest shard {shard} "):]
	tail_lines = tail.splitlines()[1:]
	failing = [line for line in tail_lines if "broken-12066" in line]
	assert failing and all(line.startswith("| ") for line in failing), tail
	# Test output never reaches the log unprefixed.
	for line in result.stdout.splitlines():
		if "broken-12066" in line:
			assert line.startswith("| "), line


def test_pytest_shards_fail_on_collection_error_12066(tmp_path: Path) -> None:
	record = _fake_project_12066(tmp_path, FAKE_TESTS_12066 + "\ndef broken(:\n")
	result = _run_shards_12066(tmp_path, "3", record)
	assert result.returncode != 0, result.stdout
	assert re.search(r"^RELEASE_GATE_PYTEST_SHARDS .* outcome=collect_failed ", result.stdout, re.M), result.stdout
	assert _records_12066(record) == []


def test_pytest_shards_serial_and_invalid_counts_12066(tmp_path: Path) -> None:
	serial = tmp_path / "serial"
	record = _fake_project_12066(serial, FAKE_TESTS_12066)
	result = _run_shards_12066(serial, "1", record)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _records_12066(record) == FAKE_RECORDS_12066
	assert re.search(r"^RELEASE_GATE_PYTEST_SHARDS .* shards=1 tests=- outcome=serial failed_shards=none secs=\d+$", result.stdout, re.M), result.stdout
	for bad in ("0", "x", "-2"):
		result = _run_shards_12066(serial, bad, record)
		assert result.returncode == 2 and "invalid shard count" in result.stdout, (bad, result.stdout)
	probe = tmp_path / "count.sh"
	probe.write_text("set -euo pipefail\n" + _script_function_12066("release_gate_unit_tests_shard_count")
		+ "release_gate_unit_tests_shard_count\n", encoding="utf-8")
	for raw, expected, warns in (("abc", "1", True), ("0", "1", True), ("000", "1", True), ("-3", "1", True),
			("12", "8", False), ("123456", "8", False), ("004", "4", False), ("3", "3", False), (None, "4", False), ("", "4", False),
			("4 ", "4", False), (" 3", "3", False), ("4 2", "1", True)):
		env = _clean_env_12066({} if raw is None else {"RELEASE_GATE_PYTEST_SHARDS": raw})
		result = subprocess.run(["bash", str(probe)], capture_output=True, text=True, env=env, timeout=60, check=False)
		assert result.returncode == 0, (raw, result.stderr)
		assert result.stdout == expected + "\n", (raw, result.stdout)
		warning = "::warning::RELEASE_GATE_PYTEST_SHARDS must be a positive integer; using 1."
		assert (warning in result.stderr) is warns, (raw, result.stderr)


def _dispatch_probe_12066(tmp: Path, commands: list[str], shard_rc: int) -> subprocess.CompletedProcess:
	bin_dir = tmp / "bin"
	bin_dir.mkdir()
	stub = bin_dir / "python3"
	stub.write_text('#!/usr/bin/env bash\necho "PY $*"\n', encoding="utf-8")
	stub.chmod(0o755)
	listing = "".join(f"{command}\n" for command in commands)
	probe = tmp / "dispatch.sh"
	probe.write_text(
		"set -euo pipefail\n"
		+ "release_gate_unit_tests_commands()\n{\n\tcat <<'LIST'\n" + listing + "LIST\n}\n"
		+ "release_gate_unit_tests_select()\n{\n\trelease_gate_unit_tests_commands\n}\n"
		+ "release_gate_unit_tests_sharded_files()\n{\n\techo tests/heavy.py\n}\n"
		+ "release_gate_unit_tests_pytest_timeout()\n{\n\t:\n}\n"
		+ "release_gate_unit_tests_run_pytest_shards()\n{\n\techo \"SHARDED $1 $2\"\n\treturn %d\n}\n" % shard_rc
		+ _script_function_12066("release_gate_unit_tests_shard_count")
		+ _script_function_12066("release_gate_unit_tests_validate_leg")
		+ _script_function_12066("release_gate_unit_tests_run")
		+ "release_gate_unit_tests_run\n", encoding="utf-8")
	env = _clean_env_12066({"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}", "RELEASE_GATE_PYTEST_SHARDS": "4"})
	return subprocess.run(["bash", str(probe)], capture_output=True, text=True, env=env, timeout=60, check=False)


def test_run_dispatches_registry_entries_to_shards_12066(tmp_path: Path) -> None:
	heavy = "PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests/heavy.py"
	light = "PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests/light.py"
	multi = "PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q tests/heavy.py tests/light.py"
	ok = tmp_path / "ok"
	ok.mkdir()
	result = _dispatch_probe_12066(ok, [light, heavy, multi], 0)
	assert result.returncode == 0, result.stdout + result.stderr
	assert result.stdout.splitlines()[-6:] == [
		f"+ {light}", "PY -m pytest -q tests/light.py",
		f"+ {heavy}", "SHARDED 4 tests/heavy.py",
		f"+ {multi}", "PY -m pytest -q tests/heavy.py tests/light.py",
	], result.stdout
	failing = tmp_path / "failing"
	failing.mkdir()
	result = _dispatch_probe_12066(failing, [heavy, light], 3)
	assert result.returncode == 3, result.stdout
	assert f"::error::release gate unit-tests leg 0/1 failed (exit 3): {heavy}" in result.stdout
	assert "PY -m pytest -q tests/light.py" not in result.stdout, "the leg must stop at the first failure"


def test_unit_tests_step_passes_the_shard_count_12066() -> None:
	env = _steps()[UNIT_STEP].get("env") or {}
	assert env.get("RELEASE_GATE_PYTEST_SHARDS") == "${{ vars.RELEASE_GATE_PYTEST_SHARDS || '4' }}"
