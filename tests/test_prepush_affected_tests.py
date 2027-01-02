"""Tests for the pre-push affected-test gate (issue #7137, plan phase P1).

Covers workflow-templates/.claude/hooks/prepush_affected_tests.py (selection
rules 1-6, companion files, command resolution, the sharded time-boxed runner,
baseline classification, assertion-diff, the interactive stamp and hook, the
settings wiring, no network use, the measured cases from the plan) and the
container wrapper scripts/prepush_test_gate_run.sh with a fake `docker`.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / "workflow-templates" / ".claude" / "hooks" / "prepush_affected_tests.py"
WRAPPER = REPO_ROOT / "scripts" / "prepush_test_gate_run.sh"
TEMPLATE_SETTINGS = REPO_ROOT / "workflow-templates" / ".claude" / "settings.json"

_spec = importlib.util.spec_from_file_location("prepush_affected_tests", MODULE_PATH)
assert _spec is not None and _spec.loader is not None
gate = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = gate
_spec.loader.exec_module(gate)


def _git(root: Path, *args: str) -> str:
	return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout.strip()


def _repo(tmp_path: Path, files: dict[str, str], name: str = "repo") -> Path:
	root = tmp_path / name
	root.mkdir()
	_git(root, "init", "-q", "-b", "main")
	for path, text in files.items():
		target = root / path
		target.parent.mkdir(parents=True, exist_ok=True)
		target.write_text(text, encoding="utf-8")
	_git(root, "add", "-A")
	_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base")
	return root


def _commit(root: Path, files: dict[str, str]) -> str:
	for path, text in files.items():
		target = root / path
		target.parent.mkdir(parents=True, exist_ok=True)
		target.write_text(text, encoding="utf-8")
	_git(root, "add", "-A")
	_git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "change")
	return _git(root, "rev-parse", "HEAD")


def _select(root: Path, *lines: str, planned: bool = False, **kwargs) -> dict:
	return gate.select_tests(root, gate.parse_changes(list(lines)), planned=planned, **kwargs)


def _by_path(selection: dict) -> dict[str, dict]:
	return {entry["path"]: entry for entry in selection["affected_tests"]}


# --- selection rules -------------------------------------------------------

def test_rule1_changed_test_files_are_selected(tmp_path):
	root = _repo(tmp_path, {"tests/test_alpha.py": "def test_a():\n\tpass\n", "src/__tests__/beta.js": "", "web/x.spec.ts": ""})
	selected = _by_path(_select(root, "tests/test_alpha.py", "src/__tests__/beta.js", "web/x.spec.ts"))
	for path in ("tests/test_alpha.py", "src/__tests__/beta.js", "web/x.spec.ts"):
		assert "changed_test" in selected[path]["reasons"]


def test_rule2_naming_convention_maps_scripts_workflows_and_generic_files(tmp_path):
	root = _repo(tmp_path, {
		"scripts/foo-bar.sh": "", "tests/test_foo_bar.py": "",
		".github/workflows/my-flow.yml": "", "tests/test_my_flow.sh": "",
		"src/widget.js": "", "src/widget.test.js": "", "src/widget_test.py": "",
	})
	selected = _by_path(_select(root, "scripts/foo-bar.sh", ".github/workflows/my-flow.yml", "src/widget.js"))
	assert "naming" in selected["tests/test_foo_bar.py"]["reasons"]
	assert "naming" in selected["tests/test_my_flow.sh"]["reasons"]
	assert "naming" in selected["src/widget.test.js"]["reasons"]
	assert "naming" in selected["src/widget_test.py"]["reasons"]


def test_rule3_path_basename_and_stem_references(tmp_path):
	root = _repo(tmp_path, {
		"scripts/deploy_tool.sh": "",
		"tests/test_path.py": "X = 'scripts/deploy_tool.sh'\n",
		"tests/test_base.py": "X = 'run deploy_tool.sh now'\n",
		"tests/test_stem.py": "deploy_tool(1)\n",
		"tests/test_partial.py": "my_deploy_tool_x = 1\n",
		"tests/test_none.py": "nothing here\n",
	})
	selected = _by_path(_select(root, "scripts/deploy_tool.sh"))
	assert selected["tests/test_path.py"]["reasons"] == ["path_text"]
	assert selected["tests/test_base.py"]["reasons"] == ["basename_text"]
	assert selected["tests/test_stem.py"]["reasons"] == ["stem_text"]
	assert "tests/test_partial.py" not in selected
	assert "tests/test_none.py" not in selected


def test_rule3_short_and_stop_list_stems_are_not_matched(tmp_path):
	root = _repo(tmp_path, {
		"lib/abc.py": "", "lib/utils.py": "", "lib/config.yml": "",
		"tests/test_words.py": "abc utils config\n",
	})
	assert "tests/test_words.py" not in _by_path(_select(root, "lib/abc.py", "lib/utils.py", "lib/config.yml"))


def test_rule3_helper_module_indirection(tmp_path):
	root = _repo(tmp_path, {
		".github/workflows/big.yml": "",
		"tests/workflow_text.py": "PATH = '.github/workflows/big.yml'\n",
		"tests/test_uses_helper.py": "from workflow_text import PATH\n",
		"tests/test_imports_module.py": "import workflow_text\n",
		"tests/test_unrelated.py": "import os\n",
	})
	selected = _by_path(_select(root, ".github/workflows/big.yml"))
	assert "helper:workflow_text" in selected["tests/test_uses_helper.py"]["reasons"]
	assert "helper:workflow_text" in selected["tests/test_imports_module.py"]["reasons"]
	assert "tests/test_unrelated.py" not in selected


def test_rule3_changed_helper_selects_its_importers(tmp_path):
	root = _repo(tmp_path, {"tests/agents_text.py": "X = 1\n", "tests/test_importer.py": "from agents_text import X\n"})
	assert "helper:agents_text" in _by_path(_select(root, "tests/agents_text.py"))["tests/test_importer.py"]["reasons"]


GUARDS = {
	gate.WIRING_GUARD: "", gate.INVENTORY_GUARD: "", gate.LIVE_PARITY_GUARD: "", gate.SIZE_GUARD: "",
	"scripts/assemble_agents.py": "", "Makefile": "generate-check:\n\ttrue\n",
	**{guard: "" for guard in gate.CI_GUARD_TESTS},
}


def test_rule4_registry_guards_trigger_on_their_changes(tmp_path):
	root = _repo(tmp_path, {**GUARDS, ".github/workflows/x.yml": "", "scripts/old.sh": ""})
	sel = _select(root, "A\ttests/test_new.py", "A\tscripts/new.sh", "M\t.github/workflows/x.yml", "M\tworkflow-templates/.claude/settings.json", "M\tagents.md")
	selected = _by_path(sel)
	assert "registry:ci_test_wiring" in selected[gate.WIRING_GUARD]["reasons"]
	assert "registry:inventory_parity" in selected[gate.INVENTORY_GUARD]["reasons"]
	assert "registry:claude_live_parity" in selected[gate.LIVE_PARITY_GUARD]["reasons"]
	assert "registry:workflow_file_size" in selected[gate.SIZE_GUARD]["reasons"]
	checks = {c["check"]: c["argv"] for c in sel["registry_checks"]}
	assert checks["generate-check"] == ["make", "generate-check"]
	assert checks["assemble_agents"] == ["python3", "scripts/assemble_agents.py", "check", "--repo-root", "."]


def test_rule4_modified_script_does_not_trigger_structural_guards(tmp_path):
	root = _repo(tmp_path, {**GUARDS, "scripts/old.sh": ""})
	sel = _select(root, "M\tscripts/old.sh")
	assert gate.INVENTORY_GUARD not in _by_path(sel)
	assert gate.WIRING_GUARD not in _by_path(sel)
	assert sel["registry_checks"] == []


def test_rule4_guards_absent_from_the_repo_are_not_selected(tmp_path):
	root = _repo(tmp_path, {"README.md": ""})
	sel = _select(root, "A\ttests/test_new.py", "A\tscripts/new.sh", "M\t.github/workflows/ci.yml", "M\tagents.md")
	assert all(not reason.startswith("registry:") and reason != "guard_inverse" for e in sel["affected_tests"] for reason in e["reasons"])
	assert sel["registry_checks"] == []


def test_rule4_ci_workflow_selects_the_guard_inverse(tmp_path):
	root = _repo(tmp_path, {**GUARDS, ".github/workflows/ci.yml": ""})
	selected = _by_path(_select(root, ".github/workflows/ci.yml"))
	for guard in gate.CI_GUARD_TESTS:
		assert "guard_inverse" in selected[guard]["reasons"]


def test_ci_guard_inverse_matches_the_heal_scope_mapping():
	tree = ast.parse((REPO_ROOT / "scripts" / "workflow_failure_heal.py").read_text(encoding="utf-8"))
	mapping = None
	for node in tree.body:
		if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "HEAL_SCOPE_GUARD_TEST_SUBJECTS":
			mapping = ast.literal_eval(node.value)
	assert mapping is not None
	assert sorted(test for test, subjects in mapping.items() if gate.CI_WORKFLOW in subjects) == sorted(gate.CI_GUARD_TESTS)


def test_rule5_static_checks_and_missing_tools_are_unverified(tmp_path, monkeypatch):
	root = _repo(tmp_path, {"lib/a.py": "x = 1\n", "lib/b.sh": "true\n"})
	sel = _select(root, "lib/a.py", "lib/b.sh")
	tools = {c["tool"]: c["argv"] for c in sel["static_checks"]}
	assert tools["ruff"] == ["ruff", "check", "--select", "E,F", "--ignore", "E501", "lib/a.py"]
	assert tools["shellcheck"] == ["shellcheck", "--severity=error", "lib/b.sh"]
	monkeypatch.setattr(gate.shutil, "which", lambda name: None)
	units, unverified = gate.plan_units(root, sel)
	assert units == []
	assert {"item": "ruff", "reason": "tool_unavailable"} in unverified
	assert {"item": "shellcheck", "reason": "tool_unavailable"} in unverified


def _big_test_file(count: int, special: str = "") -> str:
	body = [f"def test_case_{i}():\n\tassert {i} == {i}\n" for i in range(count)]
	if special:
		body.append(f"def test_special():\n\tassert {special}() is None\n")
	return "\n".join(body)


def test_rule6_large_files_keep_functions_that_mention_a_change(tmp_path):
	root = _repo(tmp_path, {"lib/engine.py": "", "tests/test_engine.py": "import engine\n" + _big_test_file(60, "compute_total")})
	sel = _select(root, "lib/engine.py", function_names={"compute_total"})
	assert _by_path(sel)["tests/test_engine.py"]["functions"] == ["test_special"]


def test_rule6_falls_back_to_the_whole_file_when_nothing_matches(tmp_path):
	root = _repo(tmp_path, {"lib/engine.py": "", "tests/test_engine.py": "import engine\n" + _big_test_file(60)})
	assert "functions" not in _by_path(_select(root, "lib/engine.py", function_names={"nothing_here"}))["tests/test_engine.py"]


def test_changed_function_names_from_diff_hunks():
	diff = "@@ -1,2 +1,2 @@ def compute_total(x):\n-def old_helper():\n+def new_helper():\n+my_shell_fn() {\n"
	assert gate.changed_function_names(diff) == {"compute_total", "old_helper", "new_helper", "my_shell_fn"}


def test_planned_mode_adds_companion_files_only_when_guards_exist(tmp_path):
	root = _repo(tmp_path, {gate.INVENTORY_GUARD: "", gate.WIRING_GUARD: ""})
	sel = _select(root, "scripts/new_tool.sh", "tests/test_new_tool.py", planned=True)
	assert sel["companion_files"] == ["docs/INVENTORY.md", ".github/workflows/ci.yml"]
	bare = _repo(tmp_path, {"README.md": ""}, name="bare")
	assert _select(bare, "scripts/new_tool.sh", "tests/test_new_tool.py", planned=True)["companion_files"] == []


def test_parse_changes_handles_name_status_and_renames():
	assert gate.parse_changes(["M\ta.py", "R087\told.sh\tnew.sh", "A\tb.py", "plain.txt", ""]) == {
		"a.py": "M", "old.sh": "D", "new.sh": "R", "b.py": "A", "plain.txt": "",
	}


# --- measured cases (plan P1 step 9), against the real tree ----------------

MEASURED_CASES = [
	(".github/workflows/review_autofix.yml", "tests/test_unblock_scan.py", {"helper:review_autofix_step_scripts"}),
	(".github/workflows/clarify.yml", "tests/test_workflow_failure_heal.py", {"path_text", "basename_text"}),
	("scripts/gh_api_retry.py", "tests/test_gh_api_retry.py", {"naming"}),
	("workflow-templates/.claude/hooks/gh_api_write_guard.py", "tests/test_claude_template_live_parity.py", {"registry:claude_live_parity"}),
	# Issue #10386: a live-side change to a twin pair selects the parity test too.
	(".claude/hooks/gh_api_write_guard.py", "tests/test_claude_template_live_parity.py", {"registry:claude_live_parity"}),
	(".github/workflows/ci.yml", "tests/test_ci_wires_every_test_file.py", {"registry:ci_test_wiring"}),
	("A\tscripts/claude_pool_health_alert.sh", "tests/inventory_parity.py", {"registry:inventory_parity"}),
	(".github/workflows/ci.yml", "tests/test_ci_job_split_contract.py", {"guard_inverse"}),
]


@pytest.mark.parametrize(("changed", "expected", "reasons"), MEASURED_CASES)
def test_measured_cases_select_the_failing_test_file(changed, expected, reasons):
	selected = _by_path(gate.select_tests(REPO_ROOT, gate.parse_changes([changed])))
	assert expected in selected, f"{expected} not selected for {changed}"
	assert reasons & set(selected[expected]["reasons"]), selected[expected]["reasons"]


# --- command resolution -----------------------------------------------------

def _units(root: Path, *paths: str) -> list[dict]:
	units, _ = gate.plan_units(root, {"affected_tests": [{"path": p, "reasons": []} for p in paths]})
	return units


def test_resolution_1_validate_override_with_and_without_files(tmp_path):
	root = _repo(tmp_path, {".ai/validate.yml": "family: x\nprepush_test_command: \"pytest -x {files}\"\n", "tests/test_a.py": "", "tests/test b.py": ""})
	units = _units(root, "tests/test_a.py", "tests/test b.py")
	assert units == [{"id": "prepush_test_command", "file": None, "argv": ["bash", "-c", "pytest -x tests/test_a.py 'tests/test b.py'"], "kind": "test"}]
	(root / ".ai" / "validate.yml").write_text("prepush_test_command: make check\n", encoding="utf-8")
	assert [u["argv"] for u in _units(root, "tests/test_a.py")] == [["bash", "-c", "make check"]]


def test_resolution_1_line_parser_fallback(tmp_path, monkeypatch):
	root = _repo(tmp_path, {".ai/validate.yml": "prepush_test_command: 'run {files}'\n"})
	monkeypatch.setitem(sys.modules, "yaml", None)
	assert gate._validate_override(root) == "run {files}"


def test_resolution_2_workflow_script_and_pytest_style(tmp_path):
	root = _repo(tmp_path, {
		".github/workflows/ci.yml": "run: |\n  PYTHONDONTWRITEBYTECODE=1 python3 tests/test_script.py\n  python3 -m pytest -q \\\n    tests/test_py.py\n",
		"tests/test_script.py": "", "tests/test_py.py": "",
	})
	units, _ = gate.plan_units(root, {"affected_tests": [
		{"path": "tests/test_script.py", "reasons": [], "functions": ["test_one", "Klass::test_two"]},
		{"path": "tests/test_py.py", "reasons": []},
	]})
	assert units[0]["argv"] == ["python3", "tests/test_script.py", "test_one", "test_two"]
	assert units[1]["argv"] == ["python3", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_py.py"]


def test_resolution_3_pytest_detection(tmp_path):
	plain = _repo(tmp_path, {"tests/test_a.py": ""}, name="plain")
	assert _units(plain, "tests/test_a.py")[0]["argv"] == ["python3", "tests/test_a.py"]
	configured = _repo(tmp_path, {"tests/test_a.py": "", "pyproject.toml": "[tool.pytest.ini_options]\n"}, name="configured")
	units, _ = gate.plan_units(configured, {"affected_tests": [{"path": "tests/test_a.py", "reasons": [], "functions": ["test_x"]}]})
	assert units[0]["argv"] == ["python3", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_a.py::test_x"]


def test_resolution_4_shell_tests(tmp_path):
	root = _repo(tmp_path, {"tests/test_a.sh": ""})
	assert _units(root, "tests/test_a.sh")[0]["argv"] == ["bash", "tests/test_a.sh"]


def test_resolution_5_node_runners(tmp_path):
	jest = _repo(tmp_path, {"package.json": json.dumps({"scripts": {"test": "jest --ci"}}), "a.test.js": ""}, name="jest")
	assert _units(jest, "a.test.js")[0]["argv"] == ["npx", "--no-install", "jest", "a.test.js"]
	npm = _repo(tmp_path, {"package.json": json.dumps({"scripts": {"test": "node run.js"}}), "a.test.js": "", "b.test.js": ""}, name="npm")
	assert [u["argv"] for u in _units(npm, "a.test.js", "b.test.js")] == [["npm", "test"]]


def test_resolution_6_and_7_make_and_unresolved(tmp_path):
	make = _repo(tmp_path, {"Makefile": "test:\n\ttrue\n", "spec/a_test.rb": ""}, name="make")
	assert [u["argv"] for u in _units(make, "spec/a_test.rb")] == [["make", "test"]]
	bare = _repo(tmp_path, {"spec/a_test.rb": ""}, name="bare")
	units, unverified = gate.plan_units(bare, {"affected_tests": [{"path": "spec/a_test.rb", "reasons": []}]})
	assert units == [] and unverified == [{"item": "spec/a_test.rb", "reason": "no_test_command"}]


# --- running, baseline, assertion-diff ---------------------------------------

def test_run_units_shards_in_parallel(tmp_path):
	units = [{"id": f"u{i}", "file": None, "argv": [sys.executable, "-c", "import time; time.sleep(1.5)"], "kind": "test"} for i in range(2)]
	start = time.monotonic()
	results = gate.run_units(units, tmp_path, time.monotonic() + 60, 2)
	assert [r["status"] for r in results] == ["pass", "pass"]
	assert time.monotonic() - start < 2.8


def test_run_units_budget_exhaustion_is_a_timeout(tmp_path):
	units = [
		{"id": "slow", "file": None, "argv": [sys.executable, "-c", "import time; time.sleep(30)"], "kind": "test"},
		{"id": "late", "file": None, "argv": [sys.executable, "-c", "pass"], "kind": "test"},
	]
	start = time.monotonic()
	results = gate.run_units(units, tmp_path, time.monotonic() + 1, 1)
	assert [r["status"] for r in results] == ["timeout", "timeout"]
	assert time.monotonic() - start < 10


def test_run_units_baseline_early_return_drops_change_names(tmp_path):
	# Issue #10374 follow-up: run_units merges each result over its unit
	# ({**unit, **result}). A baseline re-run that times out or cannot start
	# must not keep the change run's parsed name lists, so the name helpers
	# fall back to the baseline's own tail.
	change_lists = {
		"full_names": ["tests/test_a.py::test_change_only"],
		"full_unittest_names": ["test_change_only (mod.ChangeCase)"],
		"full_first_failure": "AssertionError: change only",
	}
	keys = ("full_names", "full_unittest_names", "full_first_failure")
	sleeper = "import time; print('FAIL: test_tail (mod.TailCase)', flush=True); time.sleep(30)"
	cases = [
		# Budget already spent: the first early return.
		({"id": "spent", "file": None, "argv": [sys.executable, "-c", "pass"], "kind": "test", **change_lists}, -1, "timeout", []),
		# Command cannot start: the command_unavailable early return.
		({"id": "missing", "file": None, "argv": [str(tmp_path / "no-such-binary")], "kind": "test", **change_lists}, 60, "error", []),
		# Killed at the deadline: the timeout return keeps only the tail. The 3 s
		# budget leaves a loaded runner time to start the child and flush its line.
		({"id": "killed", "file": None, "argv": [sys.executable, "-c", sleeper], "kind": "test", **change_lists}, 3.0, "timeout", ["test_tail"]),
	]
	for unit, budget, status, tail_names in cases:
		result = gate.run_units([unit], tmp_path, time.monotonic() + budget, 1)[0]
		assert result["status"] == status, unit["id"]
		assert all(result[key] is None for key in keys), unit["id"]
		assert gate._unit_failing_set(result) == tail_names, unit["id"]
		expected_qualified = ["test_tail (mod.TailCase)"] if tail_names else []
		assert gate._unit_unittest_names(result) == expected_qualified, unit["id"]


def test_run_gate_reports_timeouts_as_unverified(tmp_path, monkeypatch):
	root = _repo(tmp_path, {"tests/test_a.py": ""})
	monkeypatch.setattr(gate, "run_units", lambda units, cwd, deadline, shards: [{**u, "status": "timeout", "rc": None, "tail": ""} for u in units])
	result = gate.run_gate(root, {"changed_files": [], "affected_tests": [{"path": "tests/test_a.py", "reasons": []}]}, timeout_minutes=1, shards=1)
	assert result["status"] == "unverified"
	assert result["unverified"] == [{"item": "tests/test_a.py", "reason": "timeout"}]


FAILING = "import sys\nprint('FAIL: test_broken (mod.Case)')\nsys.exit(1)\n"


def test_run_gate_classifies_inherited_and_pr_caused_failures(tmp_path):
	root = _repo(tmp_path, {"tests/test_ok.py": "", "tests/test_old.py": FAILING, "tests/test_new.py": FAILING})
	baseline = _repo(tmp_path, {"tests/test_ok.py": "", "tests/test_old.py": FAILING}, name="baseline")
	selection = {"changed_files": [], "affected_tests": [{"path": p, "reasons": []} for p in ("tests/test_ok.py", "tests/test_old.py", "tests/test_new.py")]}
	result = gate.run_gate(root, selection, baseline, timeout_minutes=2, shards=2)
	assert result["schema"] == "prepush_test_gate.v1"
	assert result["status"] == "fail"
	assert [f["test"] for f in result["failures"]] == ["tests/test_new.py"]
	assert result["failures"][0]["names"] == ["test_broken"]
	assert [i["test"] for i in result["inherited"]] == ["tests/test_old.py"]
	assert sorted(result["ran"]) == ["tests/test_new.py", "tests/test_ok.py", "tests/test_old.py"]


@pytest.mark.parametrize("baseline_status", ["timeout", "error"])
def test_run_gate_reports_unfinished_baseline_rerun_as_unverified(tmp_path, monkeypatch, baseline_status):
	# Release v1.40.3: a slow test failed on the PR tree, its baseline re-run hit
	# the deadline, and the gate blamed the change (repair turn + second run).
	root = _repo(tmp_path, {"tests/test_slow.py": FAILING, "tests/test_new.py": FAILING})
	baseline = _repo(tmp_path, {"tests/test_slow.py": FAILING}, name="baseline")

	def fake_run_units(units, cwd, deadline, shards):
		status = baseline_status if Path(cwd).resolve() == baseline.resolve() else "fail"
		return [{**u, "status": status, "rc": None if status != "fail" else 1, "tail": "FAIL: test_x (m.C)"} for u in units]

	monkeypatch.setattr(gate, "run_units", fake_run_units)
	selection = {"changed_files": [], "affected_tests": [{"path": p, "reasons": []} for p in ("tests/test_slow.py", "tests/test_new.py")]}
	result = gate.run_gate(root, selection, baseline, timeout_minutes=1, shards=1)
	# test_new.py has no baseline copy, so it is still caused by the change.
	assert [f["test"] for f in result["failures"]] == ["tests/test_new.py"]
	assert result["inherited"] == []
	assert result["unverified"] == [{"item": "tests/test_slow.py", "reason": f"baseline_{baseline_status}", "names": ["test_x"]}]
	assert result["status"] == "fail"
	assert f"`tests/test_slow.py`: baseline_{baseline_status} (failed on this change: `test_x`)" in gate.write_summary(result)


def test_run_gate_unfinished_baseline_only_is_unverified_not_fail(tmp_path, monkeypatch):
	root = _repo(tmp_path, {"tests/test_slow.py": FAILING})
	baseline = _repo(tmp_path, {"tests/test_slow.py": FAILING}, name="baseline")

	def fake_run_units(units, cwd, deadline, shards):
		status = "timeout" if Path(cwd).resolve() == baseline.resolve() else "fail"
		return [{**u, "status": status, "rc": None, "tail": ""} for u in units]

	monkeypatch.setattr(gate, "run_units", fake_run_units)
	result = gate.run_gate(root, {"changed_files": [], "affected_tests": [{"path": "tests/test_slow.py", "reasons": []}]}, baseline, timeout_minutes=1, shards=1)
	assert result["status"] == "unverified"
	assert result["failures"] == [] and result["inherited"] == []
	assert result["unverified"] == [{"item": "tests/test_slow.py", "reason": "baseline_timeout", "names": []}]
	assert result["ran"] == ["tests/test_slow.py"]


def _head_rerun_fake(baseline: Path, head_statuses: list[str], base_status: str = "pass"):
	"""A fake run_units: the change's tree returns head_statuses in call order (issue #12801)."""
	calls: dict[str, list] = {"head": [], "base": []}

	def fake_run_units(units, cwd, deadline, shards):
		if Path(cwd).resolve() == baseline.resolve():
			calls["base"].append((deadline, [u["id"] for u in units]))
			status = base_status
		else:
			index = len(calls["head"])
			calls["head"].append((deadline, [u["id"] for u in units]))
			status = head_statuses[min(index, len(head_statuses) - 1)]
		tail = "FAIL: test_x (m.C)" if status == "fail" else ""
		return [{**u, "status": status, "rc": {"pass": 0, "fail": 1}.get(status), "tail": tail} for u in units]

	return fake_run_units, calls


def test_run_gate_head_rerun_pass_is_unverified_not_caused(tmp_path, monkeypatch, capsys):
	# Issue #12801: a unit that failed in the full run and passed on the
	# merge-base is re-run once on the change's tree; a pass is unverified.
	monkeypatch.delenv("PREPUSH_HEAD_RERUN_ENABLED", raising=False)
	root = _repo(tmp_path, {"tests/test_flaky.py": FAILING})
	baseline = _repo(tmp_path, {"tests/test_flaky.py": FAILING}, name="baseline")
	fake, calls = _head_rerun_fake(baseline, ["fail", "pass"])
	monkeypatch.setattr(gate, "run_units", fake)
	selection = {"changed_files": [], "affected_tests": [{"path": "tests/test_flaky.py", "reasons": []}]}
	result = gate.run_gate(root, selection, baseline, timeout_minutes=1, shards=1)
	assert result["status"] == "unverified"
	assert result["failures"] == [] and result["inherited"] == []
	assert {"item": "tests/test_flaky.py", "reason": "head_rerun_pass", "names": ["test_x"]} in result["unverified"]
	assert len(calls["head"]) == 2 and len(calls["base"]) == 1
	assert calls["head"][1][1] == ["tests/test_flaky.py"]
	# The head re-run shares the merge-base re-run's deadline.
	assert calls["head"][1][0] == calls["base"][0][0]
	err = capsys.readouterr().err
	assert "phase=head_rerun outcome=done units=1 passed=1 failed=0 unfinished=0" in err
	assert "`tests/test_flaky.py`: head_rerun_pass (failed on this change: `test_x`)" in gate.write_summary(result)


def test_run_gate_head_rerun_still_failing_stays_caused(tmp_path, monkeypatch, capsys):
	monkeypatch.delenv("PREPUSH_HEAD_RERUN_ENABLED", raising=False)
	root = _repo(tmp_path, {"tests/test_broken.py": FAILING})
	baseline = _repo(tmp_path, {"tests/test_broken.py": FAILING}, name="baseline")
	fake, calls = _head_rerun_fake(baseline, ["fail", "fail"])
	monkeypatch.setattr(gate, "run_units", fake)
	selection = {"changed_files": [], "affected_tests": [{"path": "tests/test_broken.py", "reasons": []}]}
	result = gate.run_gate(root, selection, baseline, timeout_minutes=1, shards=1)
	assert result["status"] == "fail"
	assert [f["test"] for f in result["failures"]] == ["tests/test_broken.py"]
	assert result["failures"][0]["names"] == ["test_x"]
	assert not any(u.get("reason") == "head_rerun_pass" for u in result["unverified"])
	assert len(calls["head"]) == 2
	assert "phase=head_rerun outcome=done units=1 passed=0 failed=1 unfinished=0" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["false", "OFF", "0", "no"])
def test_run_gate_head_rerun_disabled_keeps_todays_result(tmp_path, monkeypatch, capsys, value):
	monkeypatch.setenv("PREPUSH_HEAD_RERUN_ENABLED", value)
	root = _repo(tmp_path, {"tests/test_flaky.py": FAILING})
	baseline = _repo(tmp_path, {"tests/test_flaky.py": FAILING}, name="baseline")
	fake, calls = _head_rerun_fake(baseline, ["fail", "pass"])
	monkeypatch.setattr(gate, "run_units", fake)
	selection = {"changed_files": [], "affected_tests": [{"path": "tests/test_flaky.py", "reasons": []}]}
	result = gate.run_gate(root, selection, baseline, timeout_minutes=1, shards=1)
	assert len(calls["head"]) == 1
	assert result["status"] == "fail"
	assert [f["test"] for f in result["failures"]] == ["tests/test_flaky.py"]
	assert result["unverified"] == []
	err = capsys.readouterr().err
	assert "phase=head_rerun outcome=disabled units=1" in err
	assert "outcome=done units=" not in err


@pytest.mark.parametrize("rerun_status", ["timeout", "error"])
def test_run_gate_head_rerun_unfinished_keeps_caused(tmp_path, monkeypatch, capsys, rerun_status):
	monkeypatch.delenv("PREPUSH_HEAD_RERUN_ENABLED", raising=False)
	root = _repo(tmp_path, {"tests/test_flaky.py": FAILING})
	baseline = _repo(tmp_path, {"tests/test_flaky.py": FAILING}, name="baseline")
	fake, calls = _head_rerun_fake(baseline, ["fail", rerun_status])
	monkeypatch.setattr(gate, "run_units", fake)
	selection = {"changed_files": [], "affected_tests": [{"path": "tests/test_flaky.py", "reasons": []}]}
	result = gate.run_gate(root, selection, baseline, timeout_minutes=1, shards=1)
	assert result["status"] == "fail"
	assert [f["test"] for f in result["failures"]] == ["tests/test_flaky.py"]
	# The first run's output stays the failure's names and tail.
	assert result["failures"][0]["names"] == ["test_x"]
	assert result["unverified"] == []
	assert "phase=head_rerun outcome=done units=1 passed=0 failed=0 unfinished=1" in capsys.readouterr().err


def test_run_gate_head_rerun_skips_static_new_and_baseline_skip_units(tmp_path, monkeypatch, capsys):
	monkeypatch.delenv("PREPUSH_HEAD_RERUN_ENABLED", raising=False)
	root = _repo(tmp_path, {"tests/test_new.py": FAILING})
	baseline = _repo(tmp_path, {"README": ""}, name="baseline")
	fake, calls = _head_rerun_fake(baseline, ["fail", "pass"])
	monkeypatch.setattr(gate, "run_units", fake)
	selection = {"changed_files": [], "affected_tests": [{"path": "tests/test_new.py", "reasons": []}]}
	result = gate.run_gate(root, selection, baseline, timeout_minutes=1, shards=1)
	# A test file missing on the merge-base has no merge-base evidence.
	assert len(calls["head"]) == 1 and calls["base"] == []
	assert result["status"] == "fail"
	assert "phase=head_rerun" not in capsys.readouterr().err
	units = [
		{"id": "static:ruff", "kind": "static", "baseline_status": "pass"},
		{"id": "tests/test_added.py", "kind": "test", "baseline_skip": True, "baseline_status": "pass"},
		{"id": "tests/test_missing.py", "kind": "test"},
	]
	still, entries = gate.rerun_caused_on_head(units, root, time.monotonic() + 30, 1)
	assert still == units and entries == []
	assert len(calls["head"]) == 1


def test_head_rerun_enabled_defaults_on(monkeypatch):
	monkeypatch.delenv("PREPUSH_HEAD_RERUN_ENABLED", raising=False)
	assert gate.head_rerun_enabled() is True
	for value in ("true", "1", "yes", "", "garbage"):
		monkeypatch.setenv("PREPUSH_HEAD_RERUN_ENABLED", value)
		assert gate.head_rerun_enabled() is True
	for value in ("false", " Off ", "0", "NO"):
		monkeypatch.setenv("PREPUSH_HEAD_RERUN_ENABLED", value)
		assert gate.head_rerun_enabled() is False


def _gate_tmpdir(tmp_path: Path, monkeypatch) -> Path:
	# The gate process's own TMPDIR, under which each unit gets its directory.
	gate_tmp = tmp_path / "gate-tmp"
	gate_tmp.mkdir()
	monkeypatch.setenv("TMPDIR", str(gate_tmp))
	return gate_tmp


def test_run_one_removes_unit_tmpdir_after_the_unit(tmp_path, monkeypatch):
	# Issue #12460: files a unit leaves in its TMPDIR must not pile up in the
	# shared 512 MiB /tmp tmpfs of the gate container.
	gate_tmp = _gate_tmpdir(tmp_path, monkeypatch)
	script = "import os, pathlib; d = os.environ['TMPDIR']; pathlib.Path(d, 'left.bin').write_bytes(b'x' * 1024); print(d)"
	unit = {"id": "u", "file": None, "argv": [sys.executable, "-c", script], "kind": "test"}
	result = gate.run_units([unit], tmp_path, time.monotonic() + 60, 1)[0]
	assert result["status"] == "pass"
	unit_dir = Path(result["tail"].strip())
	assert unit_dir.parent == gate_tmp
	assert unit_dir.name.startswith("prepush-unit-")
	assert not unit_dir.exists()
	assert list(gate_tmp.iterdir()) == []


def test_run_one_gives_each_unit_its_own_tmpdir(tmp_path, monkeypatch):
	_gate_tmpdir(tmp_path, monkeypatch)
	script = "import os; print(os.environ['TMPDIR'], os.environ['TMP'], os.environ['TEMP'])"
	units = [{"id": f"u{i}", "file": None, "argv": [sys.executable, "-c", script], "kind": "test"} for i in range(2)]
	results = gate.run_units(units, tmp_path, time.monotonic() + 60, 2)
	assert [r["status"] for r in results] == ["pass", "pass"]
	seen = [r["tail"].split() for r in results]
	for values in seen:
		assert len(values) == 3 and len(set(values)) == 1
	assert seen[0][0] != seen[1][0]
	# The gate process's own environment is unchanged.
	assert gate._child_env()["TMPDIR"] == os.environ["TMPDIR"]


def test_run_one_removes_unit_tmpdir_after_a_deadline_kill(tmp_path, monkeypatch):
	gate_tmp = _gate_tmpdir(tmp_path, monkeypatch)
	record = tmp_path / "unit-dir.txt"
	script = (
		"import os, pathlib, time; d = os.environ['TMPDIR']; pathlib.Path(d, 'left.bin').write_bytes(b'x');"
		f" pathlib.Path({str(record)!r}).write_text(d); time.sleep(30)"
	)
	unit = {"id": "slow", "file": None, "argv": [sys.executable, "-c", script], "kind": "test"}
	# 3 s leaves a loaded runner time to start the child and record its directory.
	result = gate.run_units([unit], tmp_path, time.monotonic() + 3.0, 1)[0]
	assert result["status"] == "timeout"
	assert record.is_file(), result["tail"]
	unit_dir = Path(record.read_text())
	assert unit_dir.parent == gate_tmp
	assert not unit_dir.exists()
	assert list(gate_tmp.iterdir()) == []


def test_run_one_reports_tmp_unavailable_when_mkdtemp_fails(tmp_path, monkeypatch, capsys):
	def full_tmpfs(*_args, **_kwargs):
		raise OSError(28, "No space left on device")

	monkeypatch.setattr(gate.tempfile, "mkdtemp", full_tmpfs)
	units = [{"id": "u", "file": None, "argv": [sys.executable, "-c", "pass"], "kind": "test"}]
	result = gate.run_units(units, tmp_path, time.monotonic() + 60, 1)[0]
	assert result["status"] == "error"
	assert result["reason"] == "tmp_unavailable"
	assert result["rc"] is None
	err_lines = [line for line in capsys.readouterr().err.splitlines() if "phase=tmp" in line]
	assert err_lines == ["PREPUSH_TEST_GATE phase=tmp outcome=exhausted units=1"]


def test_run_gate_names_tmp_unavailable_on_the_baseline(tmp_path, monkeypatch):
	root = _repo(tmp_path, {"tests/test_slow.py": FAILING, "tests/test_tmp.py": ""})
	baseline = _repo(tmp_path, {"tests/test_slow.py": FAILING}, name="baseline")

	def fake_run_units(units, cwd, deadline, shards):
		out = []
		for u in units:
			if Path(cwd).resolve() == baseline.resolve() or u["id"] == "tests/test_tmp.py":
				out.append({**u, "status": "error", "rc": None, "tail": "", "reason": "tmp_unavailable"})
			else:
				out.append({**u, "status": "fail", "rc": 1, "tail": "FAIL: test_x (m.C)"})
		return out

	monkeypatch.setattr(gate, "run_units", fake_run_units)
	selection = {"changed_files": [], "affected_tests": [{"path": p, "reasons": []} for p in ("tests/test_slow.py", "tests/test_tmp.py")]}
	result = gate.run_gate(root, selection, baseline, timeout_minutes=1, shards=1)
	assert result["status"] == "unverified"
	assert result["failures"] == [] and result["inherited"] == []
	assert {"item": "tests/test_slow.py", "reason": "baseline_tmp_unavailable", "names": ["test_x"]} in result["unverified"]
	assert {"item": "tests/test_tmp.py", "reason": "tmp_unavailable"} in result["unverified"]
	assert not any(entry.get("reason") == "baseline_names_unreadable" for entry in result["unverified"])


@pytest.mark.parametrize("argv_nodes", [["tests/test_a.py::test_x"], ["tests/test_a.py::test_x", "tests/test_a.py::test_y"]])
def test_classify_baseline_keeps_tmp_unavailable_over_named_node_ambiguity(tmp_path, monkeypatch, argv_nodes):
	# A named-node unit whose change-tree pytest exited 4 must keep the
	# baseline's tmp_unavailable status, not the ambiguity rule's `error`.
	baseline = tmp_path / "baseline"
	(baseline / "tests").mkdir(parents=True)
	(baseline / "tests/test_a.py").write_text("", encoding="utf-8")
	unit = {"id": "tests/test_a.py", "file": "tests/test_a.py", "kind": "test", "tests_file_nodes": True,
		"argv": [sys.executable, "-m", "pytest", *argv_nodes], "status": "fail", "rc": 4, "tail": ""}

	def fake_run_units(units, cwd, deadline, shards):
		return [{**u, "status": "error", "rc": None, "tail": "", "reason": "tmp_unavailable"} for u in units]

	monkeypatch.setattr(gate, "run_units", fake_run_units)
	pr_caused, inherited = gate.classify_baseline([unit], baseline, time.monotonic() + 30, 1)
	assert inherited == [] and pr_caused == [unit]
	assert unit["baseline_status"] == "tmp_unavailable"


def test_run_gate_inherited_only_passes(tmp_path):
	root = _repo(tmp_path, {"tests/test_old.py": FAILING})
	baseline = _repo(tmp_path, {"tests/test_old.py": FAILING}, name="baseline")
	result = gate.run_gate(root, {"changed_files": [], "affected_tests": [{"path": "tests/test_old.py", "reasons": []}]}, baseline, timeout_minutes=2, shards=1)
	assert result["status"] == "pass" and result["failures"] == [] and len(result["inherited"]) == 1


LINT_OLD = "import os\nimport sys\n"


@pytest.mark.skipif(gate.shutil.which("ruff") is None, reason="ruff not installed")
def test_run_gate_counts_only_lint_findings_the_change_added(tmp_path):
	# The file already has an unused import on the merge-base; a change that
	# adds an unrelated line must not fail for it.
	root = _repo(tmp_path, {"lib/a.py": LINT_OLD + "X = 1\n"})
	baseline = _repo(tmp_path, {"lib/a.py": LINT_OLD}, name="baseline")
	selection = {"changed_files": ["lib/a.py"], "affected_tests": [], "static_checks": [
		{"tool": "ruff", "files": ["lib/a.py"], "argv": ["ruff", *gate.RUFF_CHECK_ARGS, "lib/a.py"]}]}
	result = gate.run_gate(root, selection, baseline, timeout_minutes=2, shards=1)
	assert result["status"] == "pass" and result["failures"] == []
	assert [i["test"] for i in result["inherited"]] == ["ruff"]
	# A new unused import is a finding the change added.
	(root / "lib" / "a.py").write_text(LINT_OLD + "import json\nX = 1\n", encoding="utf-8")
	result = gate.run_gate(root, selection, baseline, timeout_minutes=2, shards=1)
	assert result["status"] == "fail" and [f["test"] for f in result["failures"]] == ["ruff"]
	tail = result["failures"][0]["tail"]
	assert tail.startswith("1 finding(s) added by this change:") and "lib/a.py: F401" in tail and "json" in tail
	assert "`os`" not in tail and "`sys`" not in tail


@pytest.mark.skipif(gate.shutil.which("ruff") is None, reason="ruff not installed")
def test_run_gate_counts_every_lint_finding_in_a_new_file(tmp_path):
	root = _repo(tmp_path, {"lib/new.py": LINT_OLD})
	baseline = _repo(tmp_path, {"README": ""}, name="baseline")
	selection = {"changed_files": ["lib/new.py"], "affected_tests": [], "static_checks": [
		{"tool": "ruff", "files": ["lib/new.py"], "argv": ["ruff", *gate.RUFF_CHECK_ARGS, "lib/new.py"]}]}
	result = gate.run_gate(root, selection, baseline, timeout_minutes=2, shards=1)
	assert result["status"] == "fail" and result["failures"][0]["tail"].startswith("2 finding(s) added")


@pytest.mark.skipif(gate.shutil.which("ruff") is None, reason="ruff not installed")
def test_run_gate_matches_moved_findings_whose_message_cites_a_line(tmp_path):
	# F811 says "from line N"; lines added above it must not make it new.
	old = "def f():\n\tpass\n\n\ndef f():\n\tpass\n"
	root = _repo(tmp_path, {"lib/a.py": "X = 1\nY = 2\n" + old})
	baseline = _repo(tmp_path, {"lib/a.py": old}, name="baseline")
	selection = {"changed_files": ["lib/a.py"], "affected_tests": [], "static_checks": [
		{"tool": "ruff", "files": ["lib/a.py"], "argv": ["ruff", *gate.RUFF_CHECK_ARGS, "lib/a.py"]}]}
	result = gate.run_gate(root, selection, baseline, timeout_minutes=2, shards=1)
	assert result["status"] == "pass" and [i["test"] for i in result["inherited"]] == ["ruff"]


def test_static_failure_stays_caused_by_the_change_when_findings_cannot_be_read(tmp_path, monkeypatch):
	baseline = tmp_path / "baseline"
	baseline.mkdir()
	monkeypatch.setattr(gate, "_static_findings", lambda tool, files, cwd, deadline: None)
	unit = {"id": "ruff", "file": None, "kind": "static", "files": ["a.py"], "status": "fail", "tail": "raw"}
	pr_caused, inherited = gate.classify_baseline([unit], baseline, time.monotonic() + 30, 1, tmp_path)
	assert pr_caused == [unit] and inherited == [] and unit["tail"] == "raw"


def test_static_failure_without_a_repo_keeps_the_old_classification(tmp_path):
	baseline = tmp_path / "baseline"
	baseline.mkdir()
	unit = {"id": "ruff", "file": None, "kind": "static", "files": ["a.py"], "status": "fail", "tail": "raw"}
	assert gate.classify_baseline([unit], baseline, time.monotonic() + 30, 1) == ([unit], [])


@pytest.mark.skipif(gate.shutil.which("shellcheck") is None, reason="shellcheck not installed")
def test_run_gate_compares_shellcheck_findings_against_the_baseline(tmp_path):
	old = "#!/bin/bash\nif [ 1 ]\nthen echo x\n"
	root = _repo(tmp_path, {"lib/b.sh": old})
	baseline = _repo(tmp_path, {"lib/b.sh": old}, name="baseline")
	selection = {"changed_files": ["lib/b.sh"], "affected_tests": [], "static_checks": [
		{"tool": "shellcheck", "files": ["lib/b.sh"], "argv": ["shellcheck", *gate.SHELLCHECK_ARGS, "lib/b.sh"]}]}
	result = gate.run_gate(root, selection, baseline, timeout_minutes=2, shards=1)
	assert result["status"] == "pass" and [i["test"] for i in result["inherited"]] == ["shellcheck"]


def test_failing_names_parses_the_heal_shapes():
	tail = "\n".join([
		'TEST_CASE_EVENT: {"status":"fail","test_name":"test_event"}',
		'TEST_CASE_EVENT: {"status":"pass","test_name":"test_fine"}',
		"  FAIL  test_runner:",
		"2026-10-09T10:00:01Z FAILED tests/x.py::TestThing::test_method - AssertionError",
		"ERROR: test_unit (mod.Case)",
	])
	assert gate.failing_names(tail) == ["test_event", "test_runner", "tests/x.py::TestThing::test_method", "test_unit"]


def test_assertion_diff_lists_removed_assertions_and_added_skips(tmp_path):
	baseline = _repo(tmp_path, {"tests/test_a.py": "def test_x():\n\tassert f() == 1\n\tok = 2\n"}, name="baseline")
	root = _repo(tmp_path, {"tests/test_a.py": "@pytest.mark.skip\ndef test_x():\n\tassert f() == 2\n\tok = 3\n", "tests/test_new.py": "assert 1\n"})
	findings = gate.assertion_diff(root, baseline, ["tests/test_a.py", "tests/test_new.py", "lib/x.py"])
	assert {"file": "tests/test_a.py", "kind": "removed_or_modified", "line": "assert f() == 1"} in findings
	assert {"file": "tests/test_a.py", "kind": "skip_added", "line": "@pytest.mark.skip"} in findings
	assert all(f["file"] == "tests/test_a.py" for f in findings)


def test_summary_neutralises_workflow_commands_and_lists_names_only():
	result = {"status": "fail", "ran": ["a"], "selected": 1, "unverified": [], "changed_assertions": [], "inherited": [],
		"failures": [{"test": "::error::forged", "names": ["test_x"], "tail": "SECRET TAIL"}]}
	summary = gate.write_summary(result)
	assert summary.startswith("## Pre-push test gate\n")
	assert "SECRET TAIL" not in summary
	assert not any(line.startswith("::") for line in summary.splitlines())


# --- stamp ------------------------------------------------------------------

def _stamp_repo(tmp_path: Path) -> Path:
	root = _repo(tmp_path, {"lib/calc.py": "X = 1\n", "tests/test_calc.py": "# covers lib/calc.py\n"})
	_git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
	_commit(root, {"lib/calc.py": "X = 2\n"})
	return root


def test_stamp_writes_a_head_keyed_stamp_under_tmpdir(tmp_path, monkeypatch):
	root = _stamp_repo(tmp_path)
	tmp = tmp_path / "tmp"
	tmp.mkdir()
	monkeypatch.setenv("TMPDIR", str(tmp))
	assert gate.cmd_stamp(root) == 0
	head = _git(root, "rev-parse", "HEAD")
	path = gate.stamp_path(root.resolve(), head)
	assert path.is_file() and path.name == f"{head}.json"
	assert gate._inside(path, tmp) and not gate._inside(path, root)
	assert stat.S_IMODE(path.stat().st_mode) == 0o600
	stamp = json.loads(path.read_text(encoding="utf-8"))
	assert stamp["head"] == head and stamp["status"] in gate.PASSING_STAMP_STATUSES
	assert "tests/test_calc.py" in stamp["ran"]


def test_stamp_refuses_uncommitted_tracked_changes(tmp_path, monkeypatch):
	root = _stamp_repo(tmp_path)
	monkeypatch.setenv("TMPDIR", str(tmp_path))
	(root / "lib" / "calc.py").write_text("X = 3\n", encoding="utf-8")
	assert gate.cmd_stamp(root) == 2


def test_stamp_without_a_merge_base_is_unverified(tmp_path, monkeypatch):
	root = _repo(tmp_path, {"a.txt": "1\n"})
	monkeypatch.setenv("TMPDIR", str(tmp_path))
	assert gate.cmd_stamp(root) == 0
	stamp = json.loads(gate.stamp_path(root.resolve(), _git(root, "rev-parse", "HEAD")).read_text(encoding="utf-8"))
	assert stamp["status"] == "unverified" and stamp["unverified"][0]["reason"] == "no_merge_base"


def test_export_tree_writes_the_merge_base_files(tmp_path):
	root = _repo(tmp_path, {"lib/a.py": "OLD\n", "tests/test_a.py": "x\n"})
	base = _git(root, "rev-parse", "HEAD")
	_commit(root, {"lib/a.py": "NEW\n", "lib/b.py": ""})
	dest = tmp_path / "baseline"
	dest.mkdir()
	gate.export_tree(root, base, dest)
	assert (dest / "lib" / "a.py").read_text(encoding="utf-8") == "OLD\n"
	assert (dest / "tests" / "test_a.py").is_file() and not (dest / "lib" / "b.py").exists()
	assert not (dest / ".git").exists()


def test_write_stamp_refuses_paths_inside_the_repository(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	with pytest.raises(ValueError):
		gate.write_stamp(root / "stamp.json", {}, root)
	with pytest.raises(ValueError):
		gate.write_stamp(root / ".git" / "stamp.json", {}, root)


# --- hook -------------------------------------------------------------------

def _hook(payload, env_extra: dict[str, str], module: Path = MODULE_PATH) -> dict:
	env = {**os.environ, **env_extra}
	proc = subprocess.run([sys.executable, str(module), "hook"], input=payload if isinstance(payload, str) else json.dumps(payload),
		capture_output=True, text=True, env=env, timeout=60)
	assert proc.returncode == 0, proc.stderr
	return json.loads(proc.stdout) if proc.stdout.strip() else {}


def _push(root: Path, command: str = "git push origin HEAD") -> dict:
	return {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(root)}


def _write(root: Path, tmp: Path, status: str, failures=()) -> None:
	head = _git(root, "rev-parse", "HEAD")
	path = tmp / gate.STAMP_DIR_NAME / gate.stamp_path(root.resolve(), head).parent.name / f"{head}.json"
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(json.dumps({"head": head, "status": status, "failures": list(failures)}), encoding="utf-8")


def test_hook_asks_when_no_stamp_exists(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	out = _hook(_push(root), {"TMPDIR": str(tmp_path)})
	decision = out["hookSpecificOutput"]
	assert decision["permissionDecision"] == "ask"
	assert gate.STAMP_COMMAND in decision["permissionDecisionReason"]
	assert "CLAUDE_PREPUSH_TEST_GATE=off" in decision["permissionDecisionReason"]


def test_hook_allows_with_a_passing_stamp_and_reports_failures_without_asking(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	_write(root, tmp_path, "pass")
	assert _hook(_push(root), {"TMPDIR": str(tmp_path)}) == {}
	_write(root, tmp_path, "fail", [{"test": "tests/test_broken.py"}])
	out = _hook(_push(root), {"TMPDIR": str(tmp_path)})
	specific = out["hookSpecificOutput"]
	assert "permissionDecision" not in specific
	assert specific["hookEventName"] == "PreToolUse"
	assert "tests/test_broken.py" in specific["additionalContext"]
	assert "tests/test_broken.py" in out["systemMessage"]


def test_hook_ignores_non_push_commands_and_other_tools(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	assert _hook(_push(root, "git status && echo push"), {"TMPDIR": str(tmp_path)}) == {}
	assert _hook({**_push(root), "tool_name": "Edit"}, {"TMPDIR": str(tmp_path)}) == {}


def test_hook_finds_a_stamp_written_under_the_sandbox_tmpdir(tmp_path, monkeypatch):
	# The Bash sandbox runs `stamp` with TMPDIR=/tmp/claude-<uid> (exported as
	# CLAUDE_CODE_TMPDIR); the hook runs outside it with the user temp dir.
	root = _stamp_repo(tmp_path)
	sandbox_tmp = tmp_path / "sandbox-tmp"
	user_tmp = tmp_path / "user-tmp"
	sandbox_tmp.mkdir()
	user_tmp.mkdir()
	monkeypatch.setenv("TMPDIR", str(sandbox_tmp))
	assert gate.cmd_stamp(root) == 0
	head = _git(root, "rev-parse", "HEAD")
	assert gate._inside(gate.stamp_path(root.resolve(), head), sandbox_tmp)
	out = _hook(_push(root), {"TMPDIR": str(user_tmp), "CLAUDE_CODE_TMPDIR": str(sandbox_tmp)})
	assert out == {}
	# A hook that runs with the sandbox TMPDIR still finds it at stamp_path.
	assert _hook(_push(root), {"TMPDIR": str(sandbox_tmp), "CLAUDE_CODE_TMPDIR": str(user_tmp)}) == {}
	# Without the sandbox root in view the stamp is still missing.
	out = _hook(_push(root), {"TMPDIR": str(user_tmp), "CLAUDE_CODE_TMPDIR": "", "CLAUDE_TMPDIR": ""})
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_hook_sandbox_stamp_must_match_the_pushed_commit(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	sandbox_tmp = tmp_path / "sandbox-tmp"
	user_tmp = tmp_path / "user-tmp"
	_write(root, sandbox_tmp, "pass")
	_commit(root, {"a.txt": "changed\n"})
	out = _hook(_push(root), {"TMPDIR": str(user_tmp), "CLAUDE_CODE_TMPDIR": str(sandbox_tmp)})
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
	# A file under the right name whose head field differs does not count.
	head = _git(root, "rev-parse", "HEAD")
	path = sandbox_tmp / gate.STAMP_DIR_NAME / gate.stamp_path(root.resolve(), head).parent.name / f"{head}.json"
	path.write_text(json.dumps({"head": "0" * 40, "status": "pass"}), encoding="utf-8")
	out = _hook(_push(root), {"TMPDIR": str(user_tmp), "CLAUDE_CODE_TMPDIR": str(sandbox_tmp)})
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_hook_uses_the_newest_stamp_across_tmpdirs(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	sandbox_tmp = tmp_path / "sandbox-tmp"
	user_tmp = tmp_path / "user-tmp"
	head = _git(root, "rev-parse", "HEAD")
	digest = gate.stamp_path(root.resolve(), head).parent.name
	_write(root, user_tmp, "fail", [{"test": "tests/test_old.py"}])
	_write(root, sandbox_tmp, "pass")
	old = time.time() - 60
	os.utime(user_tmp / gate.STAMP_DIR_NAME / digest / f"{head}.json", (old, old))
	env = {"TMPDIR": str(user_tmp), "CLAUDE_CODE_TMPDIR": str(sandbox_tmp)}
	assert _hook(_push(root), env) == {}
	os.utime(sandbox_tmp / gate.STAMP_DIR_NAME / digest / f"{head}.json", (old - 60, old - 60))
	out = _hook(_push(root), env)
	assert "tests/test_old.py" in out["hookSpecificOutput"]["additionalContext"]


def test_hook_ignores_a_symlinked_stamp_outside_tmpdir(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	elsewhere = tmp_path / "elsewhere"
	sandbox_tmp = tmp_path / "sandbox-tmp"
	_write(root, elsewhere, "pass")
	head = _git(root, "rev-parse", "HEAD")
	digest = gate.stamp_path(root.resolve(), head).parent.name
	link = sandbox_tmp / gate.STAMP_DIR_NAME / digest / f"{head}.json"
	link.parent.mkdir(parents=True)
	link.symlink_to(elsewhere / gate.STAMP_DIR_NAME / digest / f"{head}.json")
	out = _hook(_push(root), {"TMPDIR": str(tmp_path / "user-tmp"), "CLAUDE_CODE_TMPDIR": str(sandbox_tmp)})
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_hook_ignores_a_primary_stamp_owned_by_another_uid(tmp_path, monkeypatch):
	# The owner check covers stamp_path too (#10554): with TMPDIR unset it sits
	# under the shared /tmp, where another account could plant a stamp. Runs
	# in-process, because a patched os.getuid does not reach the _hook subprocess.
	if not hasattr(os, "getuid"):
		pytest.skip("os.getuid is unavailable on this platform")
	root = _repo(tmp_path, {"a.txt": ""})
	user_tmp = tmp_path / "user-tmp"
	monkeypatch.setenv("TMPDIR", str(user_tmp))
	monkeypatch.delenv("CLAUDE_CODE_TMPDIR", raising=False)
	monkeypatch.delenv("CLAUDE_TMPDIR", raising=False)
	monkeypatch.delenv("CLAUDE_PREPUSH_TEST_GATE", raising=False)
	_write(root, user_tmp, "pass")
	head = _git(root, "rev-parse", "HEAD")
	assert gate._inside(gate.stamp_path(root.resolve(), head), user_tmp)
	# Control: owned by the current uid, the stamp at stamp_path lets the push through.
	assert gate.hook_decision(_push(root))[0] == ""
	real = os.getuid()
	monkeypatch.setattr(gate.os, "getuid", lambda: real + 1)
	assert gate._load_stamp(root.resolve(), head) is None
	assert gate.hook_decision(_push(root))[0] == "ask"


def _secondary_stamp_candidates(tmp_path: Path, root: Path, head: str) -> tuple[Path, Path]:
	"""(missing primary stamp path, secondary sandbox stamp path) for one HEAD."""
	digest = gate.stamp_path(root.resolve(), head).parent.name
	primary = tmp_path / "user-tmp" / gate.STAMP_DIR_NAME / digest / f"{head}.json"
	secondary = tmp_path / "sandbox-tmp" / gate.STAMP_DIR_NAME / digest / f"{head}.json"
	secondary.parent.mkdir(parents=True)
	return primary, secondary


def test_load_stamp_rejects_a_stamp_swapped_for_a_symlink_after_lstat(tmp_path, monkeypatch):
	# Issue #10543: the checked file is swapped for a symlink to a planted
	# `pass` stamp between the lstat check and the read.
	root = _repo(tmp_path, {"a.txt": ""})
	head = _git(root, "rev-parse", "HEAD")
	primary, secondary = _secondary_stamp_candidates(tmp_path, root, head)
	secondary.write_text(json.dumps({"head": "0" * 40, "status": "fail"}), encoding="utf-8")
	planted = tmp_path / "elsewhere" / "planted.json"
	planted.parent.mkdir()
	planted.write_text(json.dumps({"head": head, "status": "pass"}), encoding="utf-8")
	probe = tmp_path / "probe-link"
	try:
		probe.symlink_to(planted)
	except (OSError, NotImplementedError):
		pytest.skip("symlinks are unavailable")
	# Stubbed so os.path.realpath (which calls lstat) does not trigger the swap early.
	monkeypatch.setattr(gate, "stamp_candidate_paths", lambda _toplevel, _head: [primary, secondary])
	real_lstat = os.lstat
	swapped: list[bool] = []

	def lstat_then_swap(path, *args, **kwargs):
		info = real_lstat(path, *args, **kwargs)
		if not swapped and os.fspath(path) == os.fspath(secondary):
			swapped.append(True)
			secondary.unlink()
			secondary.symlink_to(planted)
		return info

	monkeypatch.setattr(gate.os, "lstat", lstat_then_swap)
	assert gate._load_stamp(root.resolve(), head) is None
	assert swapped == [True]


def test_load_stamp_skips_a_fifo_without_blocking(tmp_path, monkeypatch):
	if not hasattr(os, "mkfifo"):
		pytest.skip("os.mkfifo is unavailable")
	root = _repo(tmp_path, {"a.txt": ""})
	head = _git(root, "rev-parse", "HEAD")
	primary, secondary = _secondary_stamp_candidates(tmp_path, root, head)
	os.mkfifo(secondary)
	monkeypatch.setattr(gate, "stamp_candidate_paths", lambda _toplevel, _head: [primary, secondary])
	assert gate._load_stamp(root.resolve(), head) is None
	# Also when the FIFO passes the lstat check (a swap after it): the
	# non-blocking open plus the fstat check skip it without hanging.
	real_lstat = os.lstat
	regular = tmp_path / "regular.json"
	regular.write_text("{}", encoding="utf-8")
	monkeypatch.setattr(gate.os, "lstat", lambda path, *a, **k: real_lstat(regular) if os.fspath(path) == os.fspath(secondary) else real_lstat(path, *a, **k))
	if not hasattr(signal, "SIGALRM"):
		pytest.skip("SIGALRM is unavailable to bound a blocking open")

	def _blocked(_signum, _frame):
		# Not an OSError, so _load_stamp's read-error skip cannot swallow it.
		raise RuntimeError("_load_stamp blocked on a FIFO")

	previous = signal.signal(signal.SIGALRM, _blocked)
	signal.alarm(10)
	try:
		assert gate._load_stamp(root.resolve(), head) is None
	finally:
		signal.alarm(0)
		signal.signal(signal.SIGALRM, previous)


def test_load_stamp_skips_a_stamp_over_the_size_cap(tmp_path, monkeypatch):
	# Issue #10630: the stamp read is bounded, so an oversized same-user file
	# at a stamp path cannot make the hook read it whole into memory.
	root = _repo(tmp_path, {"a.txt": ""})
	head = _git(root, "rev-parse", "HEAD")
	primary, secondary = _secondary_stamp_candidates(tmp_path, root, head)
	monkeypatch.setattr(gate, "stamp_candidate_paths", lambda _toplevel, _head: [primary, secondary])
	monkeypatch.setattr(gate, "MAX_STAMP_BYTES", 256)
	small = json.dumps({"head": head, "status": "pass"})
	assert len(small.encode("utf-8")) <= 256
	secondary.write_text(small, encoding="utf-8")
	assert gate._load_stamp(root.resolve(), head) == {"head": head, "status": "pass"}
	padded = json.dumps({"head": head, "status": "pass", "pad": "x" * 512})
	assert len(padded.encode("utf-8")) > 256
	secondary.write_text(padded, encoding="utf-8")
	assert gate._load_stamp(root.resolve(), head) is None
	# A file that grows after the fstat check is still capped by the bounded read.
	real_fstat = os.fstat

	class _SmallStat:
		def __init__(self, info):
			self._info = info

		def __getattr__(self, name):
			return 0 if name == "st_size" else getattr(self._info, name)

	monkeypatch.setattr(gate.os, "fstat", lambda fd: _SmallStat(real_fstat(fd)))
	assert gate._load_stamp(root.resolve(), head) is None
	secondary.write_text(small, encoding="utf-8")
	assert gate._load_stamp(root.resolve(), head) == {"head": head, "status": "pass"}


def test_stamp_candidate_paths_cover_the_sandbox_roots(tmp_path, monkeypatch):
	root = _repo(tmp_path, {"a.txt": ""})
	head = _git(root, "rev-parse", "HEAD")
	monkeypatch.setenv("TMPDIR", str(tmp_path / "user"))
	monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(tmp_path / "sandbox"))
	monkeypatch.setenv("CLAUDE_TMPDIR", str(tmp_path / "sandbox"))
	paths = gate.stamp_candidate_paths(root.resolve(), head)
	assert paths[0] == gate.stamp_path(root.resolve(), head)
	tail = paths[0].relative_to(tmp_path / "user")
	assert tmp_path / "sandbox" / tail in paths
	# Production adds the /tmp/claude-<uid> root only where os.getuid exists.
	if hasattr(os, "getuid"):
		assert Path(f"/tmp/claude-{os.getuid()}") / tail in paths
	assert Path("/tmp") / tail in paths
	assert len({os.path.realpath(p) for p in paths}) == len(paths)


def test_hook_off_switch_allows(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	assert _hook(_push(root), {"TMPDIR": str(tmp_path), "CLAUDE_PREPUSH_TEST_GATE": "off"}) == {}


@pytest.mark.parametrize("payload", ["{not json", "[1, 2]"])
def test_hook_malformed_payload_allows_with_a_warning(payload):
	out = _hook(payload, {})
	assert "systemMessage" in out and "hookSpecificOutput" not in out


def test_hook_falls_back_when_the_guard_module_is_missing(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	lone = tmp_path / "lone"
	lone.mkdir()
	(lone / MODULE_PATH.name).write_bytes(MODULE_PATH.read_bytes())
	out = _hook(_push(root), {"TMPDIR": str(tmp_path)}, module=lone / MODULE_PATH.name)
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
	assert "conservative push check" in out["systemMessage"]


def test_hook_internal_error_fails_open(monkeypatch, capsys):
	monkeypatch.setattr(gate, "hook_decision", lambda payload: (_ for _ in ()).throw(RuntimeError("boom")))
	assert gate.cmd_hook(json.dumps({"tool_name": "Bash"})) == 0
	out = json.loads(capsys.readouterr().out)
	assert "internal error" in out["systemMessage"] and "hookSpecificOutput" not in out


# --- settings, network, CI wiring -------------------------------------------

def test_template_settings_wire_the_hook_once_in_its_own_entry():
	settings = json.loads(TEMPLATE_SETTINGS.read_text(encoding="utf-8"))
	entries = [e for e in settings["hooks"]["PreToolUse"] if any("prepush_affected_tests.py" in h.get("command", "") for h in e["hooks"])]
	assert len(entries) == 1
	entry = entries[0]
	assert entry["matcher"] == "Bash" and len(entry["hooks"]) == 1
	assert entry["hooks"][0] == {"type": "command", "command": 'python3 "$CLAUDE_PROJECT_DIR"/.claude/hooks/prepush_affected_tests.py hook', "timeout": 30}


def test_module_makes_no_network_or_github_calls(tmp_path, monkeypatch):
	calls: list[list[str]] = []
	real_run, real_popen = subprocess.run, subprocess.Popen

	def record_run(argv, *args, **kwargs):
		calls.append(list(argv))
		return real_run(argv, *args, **kwargs)

	def record_popen(argv, *args, **kwargs):
		calls.append(list(argv))
		return real_popen(argv, *args, **kwargs)

	monkeypatch.setattr(gate.subprocess, "run", record_run)
	monkeypatch.setattr(gate.subprocess, "Popen", record_popen)
	monkeypatch.setenv("TMPDIR", str(tmp_path))
	root = _stamp_repo(tmp_path)
	gate.cmd_stamp(root)
	gate.evaluate_hook(_push(root))
	assert calls
	assert not any(Path(c[0]).name in ("gh", "curl", "wget") for c in calls)
	source = MODULE_PATH.read_text(encoding="utf-8")
	assert "api.github.com" not in source and "urllib" not in source and "http.client" not in source


def test_ci_runs_this_suite_and_sets_the_parity_base_only_from_the_pr_event():
	ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
	assert "tests/test_prepush_affected_tests.py" in ci
	# Final-CI dispatch runs (cut-ci-runner-time Phase 4) have no pull_request
	# event, so the steps fall back to the base the fetch step exported.
	pr_event_only = "CLAUDE_PARITY_PR_BASE_SHA: ${{ github.event.pull_request.base.sha }}"
	pr_event_or_final_ci = "CLAUDE_PARITY_PR_BASE_SHA: ${{ github.event.pull_request.base.sha || env.CI_FINAL_PR_BASE_SHA }}"
	parity_assignments = [line.strip() for line in ci.splitlines() if line.strip().startswith("CLAUDE_PARITY_PR_BASE_SHA:")]
	assert parity_assignments
	assert set(parity_assignments) <= {pr_event_only, pr_event_or_final_ci}
	assert ci.count(pr_event_or_final_ci) == 6
	# 7 settings in total: the tests-system-python job env keeps the plain PR-event form.
	assert len(parity_assignments) == 7
	assert parity_assignments.count(pr_event_only) == 1
	for gate_workflow in ("mark-stable.yml", "test-and-mark-stable.yml"):
		assert "CLAUDE_PARITY_PR_BASE_SHA" not in (REPO_ROOT / ".github" / "workflows" / gate_workflow).read_text(encoding="utf-8")


# --- container wrapper --------------------------------------------------------

FAKE_DOCKER = r'''#!/usr/bin/env bash
printf '%s\n' "$*" >> "__LOG__"
if [ "$1" = run ]; then
	results=""
	for arg in "$@"; do
		case "$arg" in
			type=bind,src=*,dst=/results) results="${arg#type=bind,src=}"; results="${results%,dst=/results}" ;;
		esac
	done
	printf '{"schema": "prepush_test_gate.v1", "status": "pass", "ran": ["x"]}\n' > "$results/result.json"
	printf '## Pre-push test gate\n' > "$results/summary.md"
	printf 'not copied\n' > "$results/evil.txt"
fi
exit 0
'''


def _wrapper_env(tmp_path: Path, with_docker: bool = True) -> tuple[dict[str, str], Path]:
	log = tmp_path / "docker.log"
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	seen: set[str] = set()
	for directory in os.environ.get("PATH", "").split(os.pathsep):
		if not directory or not os.path.isdir(directory):
			continue
		for name in os.listdir(directory):
			full = os.path.join(directory, name)
			if name in seen or name == "docker" or not os.access(full, os.X_OK) or os.path.isdir(full):
				continue
			seen.add(name)
			os.symlink(full, bin_dir / name)
	if with_docker:
		fake = bin_dir / "docker"
		fake.write_text(FAKE_DOCKER.replace("__LOG__", str(log)), encoding="utf-8")
		fake.chmod(0o755)
	env = {key: value for key, value in os.environ.items() if not key.startswith(("GITHUB_", "GIT_"))}
	# The runner's head re-run switch (issue #12801) must not change the run line.
	env.pop("PREPUSH_HEAD_RERUN_ENABLED", None)
	env.update({"PATH": str(bin_dir), "RUNNER_TEMP": str(tmp_path), "TMPDIR": str(tmp_path)})
	return env, log


_WALL_END_FLAG_RE = gate.re.compile(r"\s*--env PREPUSH_TEST_GATE_WALL_END_EPOCH=[0-9]+")


def _without_wall_end(run_line: str) -> str:
	"""The docker run line without the wall-end epoch the wrapper always passes (issue #11635)."""
	return _WALL_END_FLAG_RE.sub("", run_line)


def _run_wrapper(tmp_path: Path, worktree: Path, module: Path, env: dict[str, str]) -> tuple[subprocess.CompletedProcess, Path]:
	out = tmp_path / "out"
	base = _git(worktree, "rev-parse", "HEAD~1")
	proc = subprocess.run(["bash", str(WRAPPER), "--worktree", str(worktree), "--module", str(module), "--image", "gate-image:test",
		"--base", base, "--out-dir", str(out), "--timeout-minutes", "2"], capture_output=True, text=True, env=env, timeout=120)
	return proc, out


def _worktree(tmp_path: Path) -> Path:
	root = _repo(tmp_path, {"lib/a.py": "X = 1\n", "tests/test_a.py": "# lib/a.py\n"}, name="worktree")
	_commit(root, {"lib/a.py": "X = 2\n"})
	return root


def test_wrapper_runs_an_isolated_container_and_copies_back_only_results(tmp_path):
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	proc, out = _run_wrapper(tmp_path, worktree, MODULE_PATH, env)
	assert proc.returncode == 0, proc.stderr
	run_line = next(line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run "))
	for flag in ("--network none", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges", "--init",
			"--pids-limit 512", "--memory 4g"):
		assert flag in run_line
	# Issue #12882: no --rm, so `docker inspect` can say why a container died;
	# the wrapper removes it itself.
	assert "--rm" not in run_line.split()
	assert any(line.startswith("rm -f prepush-gate-") for line in log.read_text(encoding="utf-8").splitlines())
	# Docker's --tmpfs defaults to noexec; tests that run a stub script from
	# a temp dir need exec (PR #8371 loop).
	assert "--tmpfs /tmp:rw,exec,nosuid,nodev,size=512m" in run_line
	assert "--env" not in _without_wall_end(run_line) and " -e " not in run_line
	assert f"src={MODULE_PATH.resolve()},dst=/gate/prepush_affected_tests.py,readonly" in run_line
	assert "dst=/baseline,readonly" in run_line
	assert sorted(p.name for p in out.iterdir()) == ["result.json", "summary.md"]
	assert json.loads((out / "result.json").read_text(encoding="utf-8"))["status"] == "pass"
	assert "PREPUSH_TEST_GATE phase=wrapper outcome=pass" in proc.stderr


@pytest.mark.parametrize("dockerfile_source", [
	"scripts/codex_isolated_exec.sh",  # implement gate (generated Dockerfile)
	"scripts/review_sandbox/Dockerfile",  # review and conflict-resolver gates
	"scripts/clarify_sandbox/Dockerfile",  # heal gate
])
def test_gate_images_install_jq(dockerfile_source):
	# Most repo scripts call jq; without it their tests fail on both trees in
	# the gate container and the gate reports noise instead of results.
	text = (REPO_ROOT / dockerfile_source).read_text(encoding="utf-8")
	installs = [line for line in text.splitlines() if "apt-get install" in line]
	assert installs, dockerfile_source
	assert any("jq" in line.split() for line in installs), dockerfile_source


def test_wrapper_refuses_a_module_inside_the_worktree(tmp_path):
	worktree = _worktree(tmp_path)
	module = worktree / "gate.py"
	module.write_bytes(MODULE_PATH.read_bytes())
	env, log = _wrapper_env(tmp_path)
	proc, out = _run_wrapper(tmp_path, worktree, module, env)
	assert proc.returncode == 0
	assert "reason=module_untrusted" in proc.stderr
	assert json.loads((out / "result.json").read_text(encoding="utf-8"))["reason"] == "module_untrusted"
	assert not log.exists()


def test_wrapper_without_docker_reports_unverified_and_exits_zero(tmp_path):
	worktree = _worktree(tmp_path)
	env, _ = _wrapper_env(tmp_path, with_docker=False)
	proc, out = _run_wrapper(tmp_path, worktree, MODULE_PATH, env)
	assert proc.returncode == 0
	result = json.loads((out / "result.json").read_text(encoding="utf-8"))
	assert result["status"] == "unverified" and result["reason"] == "docker_unavailable"


# --- review fixes -------------------------------------------------------------

def test_resolution_3_pytest_style_file_without_main_uses_pytest(tmp_path, monkeypatch):
	root = _repo(tmp_path, {"tests/test_a.py": "def test_x():\n\tassert False\n", "tests/test_b.py": "def test_y():\n\tpass\n\nif __name__ == '__main__':\n\ttest_y()\n"})
	assert _units(root, "tests/test_a.py")[0]["argv"] == ["python3", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_a.py"]
	assert _units(root, "tests/test_b.py")[0]["argv"] == ["python3", "tests/test_b.py"]
	monkeypatch.setattr(gate.importlib.util, "find_spec", lambda name: None)
	units, unverified = gate.plan_units(root, {"affected_tests": [{"path": "tests/test_a.py", "reasons": []}]})
	assert units == [] and unverified == [{"item": "tests/test_a.py", "reason": "pytest_unavailable"}]


def test_hook_checks_the_stamp_of_the_pushed_ref_not_head(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	_git(root, "branch", "other")
	_commit(root, {"a.txt": "changed\n"})
	_write(root, tmp_path, "pass")
	assert _hook(_push(root, "git push origin HEAD"), {"TMPDIR": str(tmp_path)}) == {}
	out = _hook(_push(root, "git push origin other"), {"TMPDIR": str(tmp_path)})
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
	assert "other" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_hook_asks_when_the_pushed_ref_does_not_resolve(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	_write(root, tmp_path, "pass")
	out = _hook(_push(root, "git push origin no-such-branch:main"), {"TMPDIR": str(tmp_path)})
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
	assert "Could not resolve" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_hook_falls_back_for_a_push_the_guard_does_not_parse(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	# Since #6038 the guard parses `command git push`; a bare `git push)`
	# closing a multi-segment subshell still reaches the fallback.
	out = _hook(_push(root, "(cd . && git push)"), {"TMPDIR": str(tmp_path)})
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
	assert _hook(_push(root, 'git commit -m "push later"'), {"TMPDIR": str(tmp_path)}) == {}


def test_wrapper_rejects_a_result_when_the_container_exits_non_zero(tmp_path):
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	fake = tmp_path / "bin" / "docker"
	fake.write_text(fake.read_text(encoding="utf-8").replace('\nfi\nexit 0\n', '\n\texit 1\nfi\nexit 0\n'), encoding="utf-8")
	proc, out = _run_wrapper(tmp_path, worktree, MODULE_PATH, env)
	assert proc.returncode == 0
	result = json.loads((out / "result.json").read_text(encoding="utf-8"))
	assert result["status"] == "unverified" and result["reason"] == "container_rc_1"


def test_wrapper_lists_uncommitted_tracked_edits_and_overlays_command_inputs(tmp_path):
	worktree = _worktree(tmp_path)
	(worktree / "Makefile").write_text("test:\n\ttrue\n", encoding="utf-8")
	_commit(worktree, {".ai/validate.yml": "prepush_test_command: make test\n"})
	(worktree / "tests" / "test_a.py").write_text("# edited, not committed\n", encoding="utf-8")
	env, log = _wrapper_env(tmp_path)
	fake = tmp_path / "bin" / "docker"
	capture = tmp_path / "capture"
	fake.write_text(fake.read_text(encoding="utf-8").replace(
		'\tprintf \'{"schema"',
		'\tsrc="${results%/results}/source"; cp "$results/changed.txt" "__CAP__.changed"; ls -a "$src" > "__CAP__.ls"; ls -a "$src/.ai" >> "__CAP__.ls"\n\tprintf \'{"schema"',
	).replace("__CAP__", str(capture)), encoding="utf-8")
	proc, _ = _run_wrapper(tmp_path, worktree, MODULE_PATH, env)
	assert proc.returncode == 0, proc.stderr
	changed = (tmp_path / "capture.changed").read_text(encoding="utf-8").split("\n")
	assert "M\ttests/test_a.py" in changed
	listing = (tmp_path / "capture.ls").read_text(encoding="utf-8").split()
	assert "Makefile" in listing and "validate.yml" in listing


def test_resolution_configured_pytest_without_pytest_is_unverified(tmp_path, monkeypatch):
	root = _repo(tmp_path, {"tests/test_a.py": "", "pytest.ini": "[pytest]\n"})
	monkeypatch.setattr(gate.importlib.util, "find_spec", lambda name: None)
	units, unverified = gate.plan_units(root, {"affected_tests": [{"path": "tests/test_a.py", "reasons": []}]})
	assert units == [] and unverified == [{"item": "tests/test_a.py", "reason": "pytest_unavailable"}]


def test_hook_asks_for_bulk_pushes_even_with_a_passing_head_stamp(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	_write(root, tmp_path, "pass")
	out = _hook(_push(root, "git push --all origin"), {"TMPDIR": str(tmp_path)})
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
	assert "--all" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_hook_asks_for_tag_only_pushes(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	_git(root, "tag", "v1")
	_write(root, tmp_path, "pass")
	out = _hook(_push(root, "git push origin refs/tags/v1"), {"TMPDIR": str(tmp_path)})
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
	assert "tags" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_hook_ignores_git_push_inside_quoted_text(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	assert _hook(_push(root, 'git commit -m "document git push behaviour"'), {"TMPDIR": str(tmp_path)}) == {}
	assert _hook(_push(root, "echo 'git push'"), {"TMPDIR": str(tmp_path)}) == {}


@pytest.mark.parametrize("command", [
	# The 2026-12-02 false positive: a quoted-delimiter commit message that
	# names a push in backticks, after other `&&` steps.
	"git add -A && git commit -q -F - <<'EOF'\nFix the gate\n\nThe hook checks the stamp on `git push` outside the sandbox.\nEOF\ngit log --oneline -1",
	"git commit -F - <<EOF\nthen git push origin main\nEOF",
	"git commit -F - <<-\"EOF\"\n\tgit push --force origin main\n\tEOF",
	"cat <<'EOF' > notes.md\ngit push -u origin feature\nEOF",
])
def test_hook_ignores_git_push_inside_data_heredocs(tmp_path, command):
	root = _repo(tmp_path, {"a.txt": ""})
	assert _hook(_push(root, command), {"TMPDIR": str(tmp_path)}) == {}


@pytest.mark.parametrize("command", [
	# A heredoc body a shell reads is still a push.
	"bash <<'EOF'\ngit push origin HEAD\nEOF",
	"cat <<'EOF' | sh\ngit push origin HEAD\nEOF",
	# An unquoted delimiter expands command substitutions, so this push runs.
	"git commit -F - <<EOF\nmessage `git push origin HEAD`\nEOF",
	# A push after the heredoc is still found.
	"git commit -F - <<'EOF'\nmessage\nEOF\ngit push origin HEAD",
	# Readers the guard does not name still run the body (PR #10814 review).
	"$SHELL <<'EOF'\ngit push origin HEAD\nEOF",
	"\"$BASH\" <<'EOF'\ngit push origin HEAD\nEOF",
	"python3 - <<'EOF'\ngit push origin HEAD\nEOF",
	"/usr/local/bin/myshell <<'EOF'\ngit push origin HEAD\nEOF",
	# One data heredoc does not hide a second heredoc a shell reads.
	"git commit -F - <<'EOF'\nmsg\nEOF\n$SHELL <<'EOF'\ngit push origin HEAD\nEOF",
])
def test_hook_still_checks_pushes_a_heredoc_runs(tmp_path, command):
	root = _repo(tmp_path, {"a.txt": ""})
	out = _hook(_push(root, command), {"TMPDIR": str(tmp_path)})
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"


@pytest.mark.parametrize("command", ["git push origin main refs/tags/v1", "git push --tags origin main", "git push --follow-tags origin main"])
def test_hook_asks_for_mixed_branch_and_tag_pushes(tmp_path, command):
	root = _repo(tmp_path, {"a.txt": ""})
	_git(root, "tag", "v1")
	_write(root, tmp_path, "pass")
	assert _hook(_push(root, "git push origin main"), {"TMPDIR": str(tmp_path)}) == {}
	out = _hook(_push(root, command), {"TMPDIR": str(tmp_path)})
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
	assert "tags" in out["hookSpecificOutput"]["permissionDecisionReason"]


@pytest.mark.parametrize("command", ["git push --follow-tag origin main", "git push --thin origin main"])
def test_hook_asks_when_the_guard_cannot_resolve_push_options(tmp_path, command):
	root = _repo(tmp_path, {"a.txt": ""})
	_write(root, tmp_path, "pass")
	assert _hook(_push(root, "git push origin main"), {"TMPDIR": str(tmp_path)}) == {}
	out = _hook(_push(root, command), {"TMPDIR": str(tmp_path)})
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
	assert "Could not resolve which refs" in out["hookSpecificOutput"]["permissionDecisionReason"]


# --- Auto mode ----------------------------------------------------------------

def _auto(payload: dict, mode: str = "auto") -> dict:
	return {**payload, "permission_mode": mode}


def test_hook_denies_a_missing_stamp_in_auto_mode(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	out = _hook(_auto(_push(root)), {"TMPDIR": str(tmp_path)})
	decision = out["hookSpecificOutput"]
	assert decision["permissionDecision"] == "deny"
	reason = decision["permissionDecisionReason"]
	assert gate.STAMP_COMMAND in reason and "nothing ran" in reason and "tell the user" in reason
	# The session cannot set the hook's environment, so the off switch is not offered.
	assert "CLAUDE_PREPUSH_TEST_GATE=off" not in reason


@pytest.mark.parametrize("mode", ["default", "acceptEdits", "bypassPermissions", "plan", "dontAsk", "Auto", None])
def test_hook_still_asks_for_a_missing_stamp_outside_auto_mode(tmp_path, mode):
	root = _repo(tmp_path, {"a.txt": ""})
	payload = _push(root) if mode is None else _auto(_push(root), mode)
	out = _hook(payload, {"TMPDIR": str(tmp_path)})
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"


@pytest.mark.parametrize("mode", ["auto", "default", "acceptEdits", "bypassPermissions", "dontAsk"])
def test_hook_never_holds_a_push_for_a_failing_stamp(tmp_path, mode):
	root = _repo(tmp_path, {"a.txt": ""})
	_write(root, tmp_path, "pass")
	assert _hook(_auto(_push(root), mode), {"TMPDIR": str(tmp_path)}) == {}
	_write(root, tmp_path, "fail", [{"test": "tests/test_broken.py"}])
	out = _hook(_auto(_push(root), mode), {"TMPDIR": str(tmp_path)})
	specific = out["hookSpecificOutput"]
	assert "permissionDecision" not in specific
	assert "tests/test_broken.py" in specific["additionalContext"]
	assert "confirm to push anyway" not in specific["additionalContext"]


@pytest.mark.parametrize("command", ["git push --tags origin", "git push --all origin"])
def test_hook_auto_mode_still_asks_when_a_person_must_decide(tmp_path, command):
	root = _repo(tmp_path, {"a.txt": ""})
	out = _hook(_auto(_push(root, command)), {"TMPDIR": str(tmp_path)})
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"


@pytest.mark.parametrize(
	"command",
	[
		"git push origin no-such-branch:main",
		# The branch only exists once the command has run, so the hook cannot see it yet.
		"git checkout -q -b claude/new-log && git commit -qam log && git push -u origin claude/new-log 2>&1 | tail -1",
	],
)
def test_hook_auto_mode_denies_a_pushed_branch_that_does_not_exist_yet(tmp_path, command):
	root = _repo(tmp_path, {"a.txt": ""})
	out = _hook(_auto(_push(root, command)), {"TMPDIR": str(tmp_path)})
	decision = out["hookSpecificOutput"]
	assert decision["permissionDecision"] == "deny"
	reason = decision["permissionDecisionReason"]
	assert "Could not resolve the pushed ref" in reason and "nothing ran" in reason
	assert "own plain command" in reason and gate.STAMP_COMMAND in reason


def test_hook_still_asks_for_a_pushed_branch_that_does_not_exist_yet_outside_auto_mode(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	out = _hook(_push(root, "git checkout -b claude/new-log && git push -u origin claude/new-log"), {"TMPDIR": str(tmp_path)})
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
	assert "Could not resolve the pushed ref" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_hook_auto_mode_asks_when_a_missing_stamp_comes_with_a_human_finding(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	out = _hook(_auto(_push(root, "git push origin HEAD && git push --tags origin")), {"TMPDIR": str(tmp_path)})
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
	reason = out["hookSpecificOutput"]["permissionDecisionReason"]
	assert "No pre-push test stamp" in reason and "tags" in reason


def test_hook_auto_mode_a_failing_stamp_next_to_a_missing_one_still_denies(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	_git(root, "branch", "other")
	_commit(root, {"a.txt": "changed\n"})
	_write(root, tmp_path, "fail", [{"test": "tests/test_broken.py"}])
	out = _hook(_auto(_push(root, "git push origin HEAD && git push origin other")), {"TMPDIR": str(tmp_path)})
	assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
	reason = out["hookSpecificOutput"]["permissionDecisionReason"]
	assert "No pre-push test stamp" in reason and "tests/test_broken.py" in reason
	assert "not held" not in reason


@pytest.mark.parametrize("status", [None, "garbled", ["fail"], {"k": "v"}])
def test_hook_asks_for_a_stamp_without_a_valid_status(tmp_path, status):
	root = _repo(tmp_path, {"a.txt": ""})
	_write(root, tmp_path, status)
	out = _hook(_auto(_push(root)), {"TMPDIR": str(tmp_path)})
	assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
	assert "no valid status" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_hook_auto_mode_off_switch_still_allows(tmp_path):
	root = _repo(tmp_path, {"a.txt": ""})
	assert _hook(_auto(_push(root)), {"TMPDIR": str(tmp_path), "CLAUDE_PREPUSH_TEST_GATE": "off"}) == {}


def test_evaluate_hook_keeps_its_two_value_contract(tmp_path, monkeypatch):
	monkeypatch.setenv("TMPDIR", str(tmp_path))
	root = _repo(tmp_path, {"a.txt": ""})
	ask, message = gate.evaluate_hook(_auto(_push(root)))
	assert "No pre-push test stamp" in ask and message == ""


# --- wrapper pass-through flags (issue #8190) ---------------------------------

def test_wrapper_forwards_venv_shards_and_large_file_limit(tmp_path):
	worktree = _worktree(tmp_path)
	venv = tmp_path / "venv"
	(venv / "bin").mkdir(parents=True)
	env, log = _wrapper_env(tmp_path)
	out = tmp_path / "out"
	base = _git(worktree, "rev-parse", "HEAD~1")
	proc = subprocess.run(["bash", str(WRAPPER), "--worktree", str(worktree), "--module", str(MODULE_PATH), "--image", "gate-image:test",
		"--base", base, "--out-dir", str(out), "--timeout-minutes", "2", "--venv", str(venv), "--shards", "3",
		"--large-file-tests", "7"], capture_output=True, text=True, env=env, timeout=120)
	assert proc.returncode == 0, proc.stderr
	run_line = next(line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run "))
	assert f"src={venv.resolve()},dst=/opt/codex-venv,readonly" in run_line
	assert "--env PATH=/opt/codex-venv/bin:" in run_line
	assert "--env PREPUSH_TEST_GATE_LARGE_FILE_TESTS=7" in run_line
	assert "--shards 3" in run_line
	for flag in ("--network none", "--read-only", "--cap-drop ALL"):
		assert flag in run_line


@pytest.mark.parametrize("value,forwarded", [("off", True), ("FALSE", True), ("0", True), (" off ", True), ("o ff", False), (None, False), ("true", False), ("x;rm -rf /", False)])
def test_wrapper_forwards_head_rerun_switch_off(tmp_path, value, forwarded):
	# Issue #12801: only the fixed literal `false` reaches the container.
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	env.pop("PREPUSH_HEAD_RERUN_ENABLED", None)
	if value is not None:
		env["PREPUSH_HEAD_RERUN_ENABLED"] = value
	proc, _out = _run_wrapper(tmp_path, worktree, MODULE_PATH, env)
	assert proc.returncode == 0, proc.stderr
	run_line = next(line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run "))
	assert ("--env PREPUSH_HEAD_RERUN_ENABLED=false" in run_line) is forwarded
	if not forwarded:
		assert "PREPUSH_HEAD_RERUN_ENABLED" not in run_line
	assert "rm -rf" not in run_line


def test_wrapper_drops_invalid_shards_and_large_file_values(tmp_path):
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	out = tmp_path / "out"
	base = _git(worktree, "rev-parse", "HEAD~1")
	proc = subprocess.run(["bash", str(WRAPPER), "--worktree", str(worktree), "--module", str(MODULE_PATH), "--image", "gate-image:test",
		"--base", base, "--out-dir", str(out), "--shards", "4;rm -rf /", "--large-file-tests", "0", "--venv", str(tmp_path / "missing")],
		capture_output=True, text=True, env=env, timeout=120)
	assert proc.returncode == 0, proc.stderr
	assert "name=PREPUSH_TEST_GATE_SHARDS" in proc.stderr and "name=PREPUSH_TEST_GATE_LARGE_FILE_TESTS" in proc.stderr
	assert "reason=venv_missing" in proc.stderr
	run_line = next(line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run "))
	assert "--env" not in _without_wall_end(run_line) and "--shards" not in run_line and "/opt/codex-venv" not in run_line


def test_wrapper_mounts_node_modules_read_only_on_both_trees(tmp_path):
	worktree = _worktree(tmp_path)
	node_modules = tmp_path / "prep" / "node_modules"
	node_modules.mkdir(parents=True)
	env, log = _wrapper_env(tmp_path)
	base = _git(worktree, "rev-parse", "HEAD~1")
	proc = subprocess.run(["bash", str(WRAPPER), "--worktree", str(worktree), "--module", str(MODULE_PATH), "--image", "gate-image:test",
		"--base", base, "--out-dir", str(tmp_path / "out"), "--node-modules", str(node_modules)], capture_output=True, text=True, env=env, timeout=120)
	assert proc.returncode == 0, proc.stderr
	run_line = next(line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run "))
	assert f"src={node_modules.resolve()},dst=/source/node_modules,readonly" in run_line
	assert f"src={node_modules.resolve()},dst=/baseline/node_modules,readonly" in run_line


# --- PR tree built from git, like the baseline (PR #9666 reproduction) -------

def _capture_source(tmp_path: Path) -> Path:
	"""Make the fake docker copy the mounted /source tree to tmp_path/captured."""
	capture = tmp_path / "captured"
	fake = tmp_path / "bin" / "docker"
	fake.write_text(fake.read_text(encoding="utf-8").replace(
		'\tprintf \'{"schema"',
		'\tcp -a "${results%/results}/source" "__CAP__"\n\tprintf \'{"schema"',
	).replace("__CAP__", str(capture)), encoding="utf-8")
	return capture


def _git_state(root: Path) -> tuple[bytes, list[str]]:
	git_dir = root / ".git"
	return (git_dir / "index").read_bytes(), sorted(str(p.relative_to(git_dir)) for p in git_dir.rglob("*"))


def test_wrapper_builds_the_pr_tree_from_git_with_tracked_dotfiles_and_filtered_untracked(tmp_path):
	root = _repo(tmp_path, {
		"lib/a.py": "X = 1\n", "tests/test_a.py": "# lib/a.py\n",
		".gitattributes": "CHANGELOG.md merge=union\n", ".gitignore": "ignored.txt\ntests/test_tracked_ignored.py\n",
		"tests/test_tracked_ignored.py": "# tracked although ignored\n",
		".github/ai/label_contract.v1.json": "{}\n", ".github/ai/dropped.json": "{}\n",
		".claude/settings.json": "{}\n", "scripts/propagate_consumer_secrets.sh": "true\n",
		"changelog.d/.gitkeep": "", "gone.txt": "gone\n", "old.txt": "old\n",
	}, name="worktree")
	# Tracked although a .gitignore rule matches it (git add -f).
	_git(root, "add", "-f", "tests/test_tracked_ignored.py")
	_commit(root, {"lib/a.py": "X = 2\n"})
	(root / "tests" / "test_a.py").write_text("# unstaged edit\n", encoding="utf-8")
	(root / "old.txt").write_text("staged\n", encoding="utf-8")
	_git(root, "add", "old.txt")
	(root / "old.txt").write_text("staged then edited\n", encoding="utf-8")
	_git(root, "rm", "-q", "gone.txt")
	(root / "staged_new.py").write_text("NEW = 1\n", encoding="utf-8")
	_git(root, "add", "staged_new.py")
	# Untracked again (rm --cached): the credential filter decides, and drops it.
	_git(root, "rm", "-q", "--cached", ".github/ai/dropped.json")
	for name, text in {".env": "TOKEN=x\n", "credentials.json": "{}\n", "untracked_ok.py": "OK = 1\n", "ignored.txt": "x\n"}.items():
		(root / name).write_text(text, encoding="utf-8")
	before = _git_state(root)
	env, _ = _wrapper_env(tmp_path)
	capture = _capture_source(tmp_path)
	proc, out = _run_wrapper(tmp_path, root, MODULE_PATH, env)
	assert proc.returncode == 0, proc.stderr
	assert json.loads((out / "result.json").read_text(encoding="utf-8"))["status"] == "pass", proc.stderr
	for name in (".gitattributes", ".gitignore", ".github/ai/label_contract.v1.json", ".claude/settings.json",
			"scripts/propagate_consumer_secrets.sh", "changelog.d/.gitkeep", "lib/a.py", "staged_new.py", "untracked_ok.py"):
		assert (capture / name).is_file(), name
	assert (capture / "tests" / "test_a.py").read_text(encoding="utf-8") == "# unstaged edit\n"
	assert (capture / "old.txt").read_text(encoding="utf-8") == "staged then edited\n"
	for name in ("gone.txt", ".env", "credentials.json", "ignored.txt", ".github/ai/dropped.json"):
		assert not os.path.lexists(capture / name), name
	# /source carries a fresh one-commit repository of its own files (as the old
	# snapshot did), never the checkout's .git or its objects.
	assert _git(capture, "rev-list", "--count", "HEAD") == "1"
	assert not (capture / ".git" / "objects" / "info" / "alternates").exists()
	synthetic_files = set(_git(capture, "ls-files").splitlines())
	assert {".gitattributes", "staged_new.py", "untracked_ok.py"} <= synthetic_files
	# A tracked file a .gitignore rule matches stays listed in the synthetic index.
	assert "tests/test_tracked_ignored.py" in synthetic_files
	assert not {".env", "credentials.json", "gone.txt"} & synthetic_files
	# The real index and the checkout's .git are only read.
	assert _git_state(root) == before


def test_wrapper_fails_closed_when_the_source_git_repository_cannot_be_built(tmp_path):
	# Without /source's one-commit repository, git-dependent tests would fail on
	# both trees and be classified as inherited (a false pass), so the run must
	# stop as unverified instead of carrying on without it.
	root = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	shim = tmp_path / "bin" / "git"
	real_git = os.path.realpath(shim)
	shim.unlink()
	# Only the wrapper's commit at /source fails (the credential-filter snapshot
	# commits from its own cwd, without -C); every other git call is real.
	shim.write_text(f'#!/usr/bin/env bash\ncase " $* " in *" -C "*"/source "*" -qm snapshot "*) exit 1 ;; esac\nexec "{real_git}" "$@"\n', encoding="utf-8")
	shim.chmod(0o755)
	proc, out = _run_wrapper(tmp_path, root, MODULE_PATH, env)
	assert proc.returncode == 0, proc.stderr
	assert "outcome=error reason=source_git_init_failed" in proc.stderr
	result = json.loads((out / "result.json").read_text(encoding="utf-8"))
	assert result["status"] == "unverified"
	assert result["reason"] == "snapshot_failed"
	assert not log.exists() or not any(line.startswith("run ") for line in log.read_text(encoding="utf-8").splitlines())


def test_wrapper_baseline_keeps_export_ignored_files(tmp_path):
	# export-ignore already at the merge-base: git archive would drop tests/
	# from /baseline only, so a failure there could never be classified as inherited.
	root = _repo(tmp_path, {"lib/a.py": "X = 1\n", "tests/test_a.py": "# lib/a.py\n",
		".gitattributes": "tests/** export-ignore\n"}, name="worktree")
	_commit(root, {"lib/a.py": "X = 2\n"})
	capture = tmp_path / "captured_baseline"
	env, _ = _wrapper_env(tmp_path)
	fake = tmp_path / "bin" / "docker"
	fake.write_text(fake.read_text(encoding="utf-8").replace(
		'\tprintf \'{"schema"',
		f'\tcp -a "${{results%/results}}/baseline" "{capture}"\n\tprintf \'{{"schema"',
	), encoding="utf-8")
	proc, out = _run_wrapper(tmp_path, root, MODULE_PATH, env)
	assert proc.returncode == 0, proc.stderr
	assert json.loads((out / "result.json").read_text(encoding="utf-8"))["status"] == "pass", proc.stderr
	assert (capture / "tests" / "test_a.py").read_text(encoding="utf-8") == "# lib/a.py\n"
	assert (capture / "lib" / "a.py").read_text(encoding="utf-8") == "X = 1\n"
	assert not os.path.lexists(capture / ".git")


def test_wrapper_pr_tree_ignores_global_filters_and_export_ignore(tmp_path):
	root = _repo(tmp_path, {"lib/a.py": "X = 1\n", "tests/test_a.py": "# lib/a.py\n"}, name="worktree")
	# A clean filter would change the blob, a smudge filter leaves a marker.
	# (The changed-file diff, unchanged here, may still run the clean filter.)
	marker = tmp_path / "smudge_ran"
	home = tmp_path / "home"
	home.mkdir()
	(home / ".gitconfig").write_text(
		f'[filter "evil"]\n\tclean = "sed s/3/CLEANED/"\n\tsmudge = "touch {marker}; cat"\n', encoding="utf-8")
	_commit(root, {".gitattributes": "*.py filter=evil\n*.bin filter=lfs\ntests/** export-ignore\n", "lib/a.py": "X = 2\n", "data.bin": "3\n"})
	(root / "lib" / "a.py").write_text("X = 3\n", encoding="utf-8")
	# A repository-local git-lfs driver (actions/checkout lfs: true) is switched off.
	_git(root, "config", "filter.lfs.clean", "sed s/3/CLEANED/")
	_git(root, "config", "filter.lfs.smudge", f"touch {tmp_path / 'lfs_smudge_ran'}; cat")
	(root / "data.bin").write_text("3 edited\n", encoding="utf-8")
	env, _ = _wrapper_env(tmp_path)
	env["HOME"] = str(home)
	capture = _capture_source(tmp_path)
	proc, _ = _run_wrapper(tmp_path, root, MODULE_PATH, env)
	assert proc.returncode == 0, proc.stderr
	assert (capture / "lib" / "a.py").read_text(encoding="utf-8") == "X = 3\n"
	assert (capture / "tests" / "test_a.py").is_file()
	assert not marker.exists()
	assert (capture / "data.bin").read_text(encoding="utf-8") == "3 edited\n"
	assert not (tmp_path / "lfs_smudge_ran").exists()


def test_wrapper_skips_a_tracked_node_modules_symlink_in_the_pr_tree(tmp_path):
	root = _repo(tmp_path, {"lib/a.py": "X = 1\n", "tests/test_a.py": "# lib/a.py\n"}, name="worktree")
	outside = tmp_path / "outside"
	outside.mkdir()
	(root / "node_modules").symlink_to(outside / "made")
	_commit(root, {"lib/a.py": "X = 2\n"})
	node_modules = tmp_path / "prep" / "node_modules"
	node_modules.mkdir(parents=True)
	env, log = _wrapper_env(tmp_path)
	base = _git(root, "rev-parse", "HEAD~1")
	proc = subprocess.run(["bash", str(WRAPPER), "--worktree", str(root), "--module", str(MODULE_PATH), "--image", "gate-image:test",
		"--base", base, "--out-dir", str(tmp_path / "out"), "--node-modules", str(node_modules)], capture_output=True, text=True, env=env, timeout=120)
	assert proc.returncode == 0, proc.stderr
	assert "reason=node_modules_missing" in proc.stderr
	assert "dst=/source/node_modules" not in log.read_text(encoding="utf-8")
	assert not (outside / "made").exists()


# --- run --tests-only (issue #8461) -----------------------------------------

TF_PR_A = "def test_ok():\n\tpass\n\n\ndef test_new_break():\n\tassert False\n\n\ndef test_old_break():\n\tassert False\n"
TF_BASE_A = "def test_ok():\n\tpass\n\n\ndef test_new_break():\n\tpass\n\n\ndef test_old_break():\n\tassert False\n"


def _tests_file_run(tmp_path: Path, root: Path, lines: str | bytes, baseline: Path | None = None, changed: str = "M\ttests/test_a.py\n") -> dict:
	changed_file = tmp_path / "changed.txt"
	changed_file.write_text(changed, encoding="utf-8")
	listing = tmp_path / "tests.txt"
	if isinstance(lines, bytes):
		listing.write_bytes(lines)
	else:
		listing.write_text(lines, encoding="utf-8")
	out = tmp_path / "result.json"
	argv = ["run", "--repo-root", str(root), "--changed-files-file", str(changed_file), "--tests-only", str(listing),
		"--timeout-minutes", "2", "--shards", "2", "--out", str(out)]
	if baseline is not None:
		argv += ["--baseline-tree", str(baseline)]
	assert gate.main(argv) == 0
	return json.loads(out.read_text(encoding="utf-8"))


def test_tests_file_runs_listed_files_and_names_on_both_trees(tmp_path):
	root = _repo(tmp_path, {"tests/test_a.py": TF_PR_A, "tests/test_b.py": FAILING, "tests/test_c.py": FAILING})
	baseline = _repo(tmp_path, {"tests/test_a.py": TF_BASE_A, "tests/test_b.py": FAILING}, name="baseline")
	result = _tests_file_run(tmp_path, root, "tests/test_a.py::test_new_break\ntests/test_b.py\n", baseline)
	# Only the listed files ran (test_c.py fails but was not listed).
	assert sorted(result["ran"]) == ["tests/test_a.py", "tests/test_b.py"]
	assert result["status"] == "fail"
	assert [f["test"] for f in result["failures"]] == ["tests/test_a.py"]
	names = result["failures"][0]["names"]
	# Only the named function ran: test_old_break also fails on this tree.
	assert any(n.endswith("test_new_break") for n in names) and not any("test_old_break" in n for n in names)
	assert [i["test"] for i in result["inherited"]] == ["tests/test_b.py"]
	assert result["unverified"] == []

	inherited = _tests_file_run(tmp_path, root, "tests/test_a.py::test_old_break\n", baseline)
	assert inherited["status"] == "pass"
	assert inherited["failures"] == [] and [i["test"] for i in inherited["inherited"]] == ["tests/test_a.py"]


def test_tests_file_merges_duplicate_and_whole_file_lines(tmp_path):
	root = _repo(tmp_path, {"tests/test_a.py": TF_PR_A, "tests/test_b.py": ""})
	affected, rejected = gate.parse_tests_file(root, "tests/test_b.py::test_y\ntests/test_b.py::test_x\ntests/test_b.py::test_y\n"
		"tests/test_a.py::Case::test_m[p-1]\ntests/test_a.py\n")
	assert rejected == []
	assert affected == [
		{"path": "tests/test_a.py", "reasons": ["tests_file"], "functions": []},
		{"path": "tests/test_b.py", "reasons": ["tests_file"], "functions": ["test_y", "test_x"]},
	]


def test_tests_file_bypasses_select_tests(tmp_path, monkeypatch):
	root = _repo(tmp_path, {"tests/test_ok.py": "", "lib/zz.py": "import os\n", "tests/test_ci_wires_every_test_file.py": ""})

	def boom(*args, **kwargs):
		raise AssertionError("select_tests must not run with --tests-only")

	monkeypatch.setattr(gate, "select_tests", boom)
	result = _tests_file_run(tmp_path, root, "tests/test_ok.py\n", changed="M\tlib/zz.py\nA\ttests/test_new.py\n")
	assert result["ran"] == ["tests/test_ok.py"] and result["status"] == "pass"
	selection = gate.tests_file_selection(root, str(tmp_path / "tests.txt"), ["lib/zz.py"])
	assert selection["registry_checks"] == [] and selection["static_checks"] == [] and selection["companion_files"] == []
	assert selection["changed_files"] == ["lib/zz.py"] and selection["tests_file_rejected"] == []


@pytest.mark.parametrize("line,reason", [
	("/abs/tests/test_zz.py", "tests_file_absolute_path"),
	("C:/zz/test_zz.py", "tests_file_absolute_path"),
	("tests\\test_zz.py", "tests_file_absolute_path"),
	("tests/../tests/test_zz.py", "tests_file_parent_traversal"),
	("-p/test_zz.py", "tests_file_invalid_path"),
	("tests//test_zz.py", "tests_file_invalid_path"),
	("./tests/test_zz.py", "tests_file_invalid_path"),
	("tests/test_zz\x01.py", "tests_file_control_character"),
	("tests/test_zz_missing.py", "tests_file_missing"),
	("tests/test_zzlink.py", "tests_file_outside_repo"),
	("lib/zz_helper.py", "tests_file_not_test_file"),
	("tests/test_ok.py::zz bad", "tests_file_invalid_name"),
	("tests/test_ok.py::--zz", "tests_file_invalid_name"),
	("tests/test_ok.py::", "tests_file_invalid_name"),
	("tests/test_zz.py::" + "a" * 1100, "tests_file_line_too_long"),
	("tests/test_zz.py\x0c", "tests_file_control_character"),
	("\ttests/test_zz.py", "tests_file_control_character"),
])
def test_tests_file_rejects_invalid_entries(tmp_path, line, reason):
	root = _repo(tmp_path, {"tests/test_ok.py": "", "lib/zz_helper.py": ""})
	outside = tmp_path / "outside" / "test_zz.py"
	outside.parent.mkdir()
	outside.write_text("", encoding="utf-8")
	(root / "tests" / "test_zzlink.py").symlink_to(outside)
	result = _tests_file_run(tmp_path, root, f"tests/test_ok.py\n{line}\n")
	assert result["unverified"] == [{"item": "tests_file:line2", "reason": reason}]
	assert result["ran"] == ["tests/test_ok.py"]
	assert result["status"] == "unverified"
	# Rejected text is never echoed back.
	assert "zz" not in json.dumps(result) and "zz" not in gate.write_summary(result)


def test_tests_file_caps_and_unreadable(tmp_path):
	root = _repo(tmp_path, {"tests/test_ok.py": ""})
	too_large = _tests_file_run(tmp_path, root, b"#" * (gate.MAX_TESTS_FILE_BYTES + 1))
	assert too_large["status"] == "unverified" and too_large["ran"] == []
	assert too_large["unverified"] == [{"item": "tests_file", "reason": "tests_file_too_large"}]
	unreadable = _tests_file_run(tmp_path, root, b"\xff\xfe tests/test_ok.py\n")
	assert unreadable["status"] == "unverified"
	assert unreadable["unverified"] == [{"item": "tests_file", "reason": "tests_file_unreadable"}]
	many = _tests_file_run(tmp_path, root, "tests/test_ok.py\n" * (gate.MAX_TESTS_FILE_ENTRIES + 5))
	assert many["ran"] == ["tests/test_ok.py"]
	assert many["unverified"] == [{"item": "tests_file", "reason": "tests_file_too_many_entries"}]
	empty = _tests_file_run(tmp_path, root, "\n# a comment\n\n   \n")
	assert empty["status"] == "skipped" and empty["ran"] == [] and empty["unverified"] == []
	commented = _tests_file_run(tmp_path, root, "# comment\n\ntests/test_ok.py\n")
	assert commented["status"] == "pass" and commented["ran"] == ["tests/test_ok.py"]


def test_run_without_tests_file_is_unchanged(tmp_path):
	root = _repo(tmp_path, {"lib/a.py": "X = 1\n", "tests/test_a.py": "# lib/a.py\n"})
	changed = tmp_path / "changed.txt"
	changed.write_text("M\tlib/a.py\n", encoding="utf-8")
	out = tmp_path / "result.json"
	assert gate.main(["run", "--repo-root", str(root), "--changed-files-file", str(changed), "--timeout-minutes", "2", "--out", str(out)]) == 0
	result = json.loads(out.read_text(encoding="utf-8"))
	selection = _select(root, "M\tlib/a.py")
	expected = gate.run_gate(root, selection, timeout_minutes=2)
	assert "tests_file_rejected" not in selection
	assert sorted(result["ran"]) == sorted(expected["ran"]) and result["selected"] == expected["selected"]
	assert "tests/test_a.py" in result["ran"]


def _run_wrapper_with(tmp_path: Path, worktree: Path, env: dict[str, str], *extra: str) -> tuple[subprocess.CompletedProcess, Path]:
	out = tmp_path / "out"
	base = _git(worktree, "rev-parse", "HEAD~1")
	proc = subprocess.run(["bash", str(WRAPPER), "--worktree", str(worktree), "--module", str(MODULE_PATH), "--image", "gate-image:test",
		"--base", base, "--out-dir", str(out), "--timeout-minutes", "2", *extra], capture_output=True, text=True, env=env, timeout=120)
	return proc, out


def test_wrapper_passes_tests_file_read_only(tmp_path):
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	fake = tmp_path / "bin" / "docker"
	capture = tmp_path / "capture.tests"
	fake.write_text(fake.read_text(encoding="utf-8").replace(
		'\tprintf \'{"schema"',
		'\tfor a in "$@"; do case "$a" in type=bind,src=*,dst=/gate/tests.txt,readonly) t="${a#type=bind,src=}"; t="${t%,dst=/gate/tests.txt,readonly}"; cp "$t" "__CAP__"; stat -c %a "$t" > "__CAP__.mode" ;; esac; done\n\tprintf \'{"schema"',
	).replace("__CAP__", str(capture)), encoding="utf-8")
	listing = tmp_path / "list, with comma.txt"
	listing.write_text("tests/test_a.py::test_x\n", encoding="utf-8")
	proc, out = _run_wrapper_with(tmp_path, worktree, env, "--tests-only", str(listing))
	assert proc.returncode == 0, proc.stderr
	run_line = next(line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run "))
	assert gate.re.search(r"type=bind,src=\S+/tests\.txt,dst=/gate/tests\.txt,readonly", run_line)
	assert "--tests-only /gate/tests.txt" in run_line
	assert "--changed-files-file /results/changed.txt" in run_line
	# The heal reproduction list never gets the diff file (issue #11785, D2).
	assert "--diff-file" not in run_line and "/inputs" not in run_line
	assert "comma" not in run_line
	for flag in ("--network none", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges"):
		assert flag in run_line
	assert "--env" not in _without_wall_end(run_line)
	assert capture.read_text(encoding="utf-8") == "tests/test_a.py::test_x\n"
	assert (tmp_path / "capture.tests.mode").read_text(encoding="utf-8").strip() == "444"
	assert json.loads((out / "result.json").read_text(encoding="utf-8"))["status"] == "pass"


def test_wrapper_without_tests_file_adds_no_mount_or_flag(tmp_path):
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	proc, _ = _run_wrapper(tmp_path, worktree, MODULE_PATH, env)
	assert proc.returncode == 0, proc.stderr
	run_line = next(line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run "))
	assert "/gate/tests.txt" not in run_line and "--tests-only" not in run_line


@pytest.mark.parametrize("kind,reason", [
	("missing", "tests_file_missing"),
	("symlink", "tests_file_not_regular"),
	("directory", "tests_file_not_regular"),
	("oversize", "tests_file_too_large"),
	("empty", "usage_error"),
])
def test_wrapper_rejects_bad_tests_file(tmp_path, kind, reason):
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	real = tmp_path / "real.txt"
	real.write_text("tests/test_a.py\n", encoding="utf-8")
	if kind == "missing":
		value = str(tmp_path / "nope.txt")
	elif kind == "symlink":
		value = str(tmp_path / "link.txt")
		os.symlink(real, value)
	elif kind == "directory":
		value = str(tmp_path / "adir")
		os.mkdir(value)
	elif kind == "oversize":
		value = str(tmp_path / "big.txt")
		Path(value).write_bytes(b"#" * 262145)
	else:
		value = ""
	proc, out = _run_wrapper_with(tmp_path, worktree, env, "--tests-only", value)
	assert proc.returncode == 0
	result = json.loads((out / "result.json").read_text(encoding="utf-8"))
	assert result["status"] == "unverified" and result["reason"] == reason
	assert f"reason={reason}" in proc.stderr
	assert not log.exists()


TF_PR_NEW = "def test_ok():\n\tpass\n\n\ndef test_added_break():\n\tassert False\n"
TF_BASE_NEW = "def test_ok():\n\tpass\n"


def test_tests_file_named_test_missing_on_baseline_is_caused_by_the_change(tmp_path):
	root = _repo(tmp_path, {"tests/test_a.py": TF_PR_NEW})
	baseline = _repo(tmp_path, {"tests/test_a.py": TF_BASE_NEW}, name="baseline")
	result = _tests_file_run(tmp_path, root, "tests/test_a.py::test_added_break\n", baseline)
	# pytest exits 4 on the baseline (node not found); that is not inherited.
	assert result["status"] == "fail"
	assert [f["test"] for f in result["failures"]] == ["tests/test_a.py"]
	assert result["inherited"] == []


def test_tests_file_rejects_names_on_non_python_tests(tmp_path):
	root = _repo(tmp_path, {"tests/test_ok.py": "", "tests/test_run.sh": "true\n"})
	affected, rejected = gate.parse_tests_file(root, "tests/test_ok.py\ntests/test_run.sh::case_x\ntests/test_run.sh\n")
	assert rejected == [{"item": "tests_file:line2", "reason": "tests_file_name_unsupported"}]
	assert [entry["path"] for entry in affected] == ["tests/test_ok.py", "tests/test_run.sh"]


def test_tests_file_empty_value_never_falls_back_to_selection(tmp_path, monkeypatch):
	root = _repo(tmp_path, {"tests/test_ok.py": ""})

	def boom(*args, **kwargs):
		raise AssertionError("an empty --tests-only must not run the selection")

	monkeypatch.setattr(gate, "select_tests", boom)
	changed = tmp_path / "changed.txt"
	changed.write_text("M\ttests/test_ok.py\n", encoding="utf-8")
	out = tmp_path / "result.json"
	assert gate.main(["run", "--repo-root", str(root), "--changed-files-file", str(changed), "--tests-only", "", "--timeout-minutes", "2", "--out", str(out)]) == 0
	result = json.loads(out.read_text(encoding="utf-8"))
	assert result["ran"] == []
	assert result["unverified"] == [{"item": "tests_file", "reason": "tests_file_unreadable"}]


def test_tests_file_named_test_missing_on_both_trees_is_inherited(tmp_path):
	root = _repo(tmp_path, {"tests/test_a.py": TF_BASE_NEW})
	baseline = _repo(tmp_path, {"tests/test_a.py": TF_BASE_NEW}, name="baseline")
	result = _tests_file_run(tmp_path, root, "tests/test_a.py::test_nowhere\n", baseline)
	# pytest exits 4 on both trees: the change did not cause it.
	assert result["failures"] == []
	assert [i["test"] for i in result["inherited"]] == ["tests/test_a.py"]
	# pytest's `ERROR: not found:` line is no node error, so a missing node never
	# proves a failure to the heal reproduction mapping.
	assert result["inherited"][0]["error_names"] == []


def test_error_node_names_parses_only_summary_lines():
	tail = (
		"ERROR tests/test_a.py::test_early - printed before the summary\n"
		"=========================== short test summary info ============================\n"
		"ERROR tests/test_a.py::test_x - RuntimeError: boom\n"
		"2026-11-01T00:00:00.0Z ERROR tests/test_a.py::test_p[1] - fixture\n"
		"log: ERROR tests/test_a.py::test_mid - noise\n"
		"ERROR: not found: tests/test_a.py::test_gone\n"
		"FAILED tests/test_a.py::test_f - assert 0\n"
	)
	assert gate.error_node_names(tail) == ["tests/test_a.py::test_x", "tests/test_a.py::test_p[1]"]
	# Without the summary banner nothing counts (fail closed).
	assert gate.error_node_names("ERROR tests/test_a.py::test_x - boom\n") == []


def test_tests_file_setup_error_on_both_trees_lists_error_names(tmp_path):
	body = "import pytest\n\n@pytest.fixture\ndef boom():\n\traise RuntimeError('boom')\n\ndef test_x(boom):\n\tpass\n"
	root = _repo(tmp_path, {"tests/test_a.py": body})
	baseline = _repo(tmp_path, {"tests/test_a.py": body}, name="baseline")
	result = _tests_file_run(tmp_path, root, "tests/test_a.py::test_x\n", baseline)
	assert result["failures"] == []
	assert [(i["test"], i["names"], i["error_names"]) for i in result["inherited"]] == [
		("tests/test_a.py", [], ["tests/test_a.py::test_x"])]


def test_tests_file_names_ignored_by_whole_file_runners_are_unverified(tmp_path):
	script = _repo(tmp_path, {"tests/test_m.py": "def test_x():\n\tpass\n\nif __name__ == '__main__':\n\ttest_x()\n"}, name="script")
	units, unverified = gate.plan_units(script, {"affected_tests": [{"path": "tests/test_m.py", "reasons": ["tests_file"], "functions": ["test_x"]}]})
	assert units[0]["argv"] == ["python3", "tests/test_m.py"]
	assert unverified == [{"item": "tests/test_m.py", "reason": "tests_file_names_ignored"}]
	override = _repo(tmp_path, {".ai/validate.yml": "prepush_test_command: run {files}\n", "tests/test_a.py": ""}, name="override")
	units, unverified = gate.plan_units(override, {"affected_tests": [{"path": "tests/test_a.py", "reasons": ["tests_file"], "functions": ["test_x"]}]})
	assert [u["id"] for u in units] == ["prepush_test_command"]
	assert unverified == [{"item": "tests/test_a.py", "reason": "tests_file_names_ignored"}]
	# Without --tests-only the selection's functions keep the old behaviour.
	assert gate.plan_units(script, {"affected_tests": [{"path": "tests/test_m.py", "reasons": [], "functions": ["test_x"]}]})[1] == []


def test_wrapper_trailing_tests_file_without_value_is_a_usage_error(tmp_path):
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	proc, out = _run_wrapper_with(tmp_path, worktree, env, "--tests-only")
	assert proc.returncode == 0
	assert json.loads((out / "result.json").read_text(encoding="utf-8"))["reason"] == "usage_error"
	assert not log.exists()


@pytest.mark.parametrize("flag", ["--tests-file", "--expect-baseline-fail-file"])
def test_wrapper_trailing_done_check_option_without_value_is_a_usage_error(tmp_path, flag):
	# A trailing option used to loop forever in the parser (shift 2 failed).
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	proc, out = _run_wrapper_with(tmp_path, worktree, env, flag)
	assert proc.returncode == 0
	assert json.loads((out / "result.json").read_text(encoding="utf-8"))["reason"] == "usage_error"
	assert not log.exists()


def test_wrapper_empty_done_check_value_is_logged_as_rejected(tmp_path):
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	proc, out = _run_wrapper_with(tmp_path, worktree, env, "--tests-file", "")
	assert proc.returncode == 0, proc.stderr
	assert "reason=tests_file_rejected" in proc.stderr + proc.stdout
	run_line = next(line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run "))
	# /inputs is still mounted for the diff file (issue #11785), but no done-check input.
	assert "--tests-file" not in run_line and "/inputs/tests.txt" not in run_line


TF_PR_MIXED = "def test_added():\n\tpass\n\n\ndef test_old_break():\n\tassert False\n"
TF_BASE_MIXED = "def test_old_break():\n\tassert False\n"


def test_tests_file_multi_name_unit_missing_node_on_baseline_is_unverified(tmp_path):
	root = _repo(tmp_path, {"tests/test_a.py": TF_PR_MIXED})
	baseline = _repo(tmp_path, {"tests/test_a.py": TF_BASE_MIXED}, name="baseline")
	result = _tests_file_run(tmp_path, root, "tests/test_a.py::test_added\ntests/test_a.py::test_old_break\n", baseline)
	# pytest exits 4 on the baseline (test_added missing) without running
	# test_old_break, so the inherited failure cannot be told apart.
	assert result["failures"] == [] and result["inherited"] == []
	assert [(u["item"], u["reason"]) for u in result["unverified"]] == [("tests/test_a.py", "baseline_error")]
	assert result["status"] == "unverified"


def test_tests_file_named_test_missing_on_pr_tree_only_is_unverified(tmp_path):
	root = _repo(tmp_path, {"tests/test_a.py": TF_BASE_NEW})
	baseline = _repo(tmp_path, {"tests/test_a.py": TF_BASE_NEW + "\n\ndef test_gone():\n\tassert False\n"}, name="baseline")
	result = _tests_file_run(tmp_path, root, "tests/test_a.py::test_gone\n", baseline)
	# The requested test never ran on this change's tree: not inherited.
	assert result["failures"] == [] and result["inherited"] == []
	assert [(u["item"], u["reason"]) for u in result["unverified"]] == [("tests/test_a.py", "baseline_error")]


def test_tests_file_multi_name_unit_missing_node_on_both_trees_is_unverified(tmp_path):
	root = _repo(tmp_path, {"tests/test_a.py": "def test_x():\n\tassert False\n"})
	baseline = _repo(tmp_path, {"tests/test_a.py": "def test_x():\n\tpass\n"}, name="baseline")
	result = _tests_file_run(tmp_path, root, "tests/test_a.py::test_stale\ntests/test_a.py::test_x\n", baseline)
	# test_stale is missing on both trees, so pytest exits 4 on both without
	# running test_x: the change-caused test_x failure must not pass as inherited.
	assert result["failures"] == [] and result["inherited"] == []
	assert [(u["item"], u["reason"]) for u in result["unverified"]] == [("tests/test_a.py", "baseline_error")]
	assert result["status"] == "unverified"


# --- Explicit done-check targets (issue #8427, P3) ----------------------------


def _plain_tree(root: Path, files: dict[str, str]) -> Path:
	for rel, text in files.items():
		path = root / rel
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(text, encoding="utf-8")
	return root


def test_explicit_targets_are_validated_and_capped(tmp_path):
	repo = _plain_tree(tmp_path / "repo", {"tests/a.py": "", "outside.py": ""})
	(repo / "tests" / "link.py").symlink_to(repo / "outside.py")
	lines = ["# comment", "", "tests/a.py", "tests/a.py", "tests/a.py::test_x", "../etc/passwd", "/abs.py",
		"tests/./a.py", "tests/a.py::bad name", "tests/nope.py", "tests/link.py"]
	targets, unverified = gate._parse_targets(lines, repo, "tests_file")
	assert [t[0] for t in targets] == ["tests/a.py", "tests/a.py::test_x"]
	reasons = {u["item"]: u["reason"] for u in unverified}
	assert reasons == {
		"../etc/passwd": "tests_file_invalid", "/abs.py": "tests_file_invalid", "tests/./a.py": "tests_file_invalid",
		"tests/a.py::bad name": "tests_file_invalid", "tests/nope.py": "tests_file_missing", "tests/link.py": "tests_file_invalid",
	}
	many = [f"tests/a.py::test_{n}" for n in range(60)]
	targets, unverified = gate._parse_targets(many, repo, "tests_file")
	assert len(targets) == gate.MAX_EXPLICIT_TARGETS
	assert unverified == [{"item": "tests_file", "reason": "too_many_targets"}]


def test_explicit_targets_merge_with_path_selection():
	selection = {"affected_tests": [{"path": "tests/a.py", "reasons": ["naming"], "functions": ["test_1"]}, {"path": "tests/c.py", "reasons": ["naming"]}]}
	gate._merge_explicit_tests(selection, [("tests/a.py::test_2", "tests/a.py", "test_2"), ("tests/b.py", "tests/b.py", ""),
		("tests/c.py::test_9", "tests/c.py", "test_9")])
	by_path = {e["path"]: e for e in selection["affected_tests"]}
	assert by_path["tests/a.py"]["functions"] == ["test_1", "test_2"]
	assert "functions" not in by_path["tests/b.py"] and by_path["tests/b.py"]["reasons"] == ["explicit"]
	assert "functions" not in by_path["tests/c.py"]
	gate._merge_explicit_tests(selection, [("tests/a.py", "tests/a.py", "")])
	assert "functions" not in by_path["tests/a.py"]


def test_explicit_targets_run_on_head_and_red_on_base_targets_on_the_baseline(tmp_path):
	head = _plain_tree(tmp_path / "head", {
		"tests/red_case.py": "import sys\nsys.exit(0)\n",
		"tests/green_case.py": "import sys\nsys.exit(0)\n",
		"tests/new_case.py": "import sys\nsys.exit(0)\n",
		"tests/broken_case.py": "import sys\nsys.exit(3)\n",
	})
	base = _plain_tree(tmp_path / "base", {
		"tests/red_case.py": "import sys\nsys.exit(1)\n",
		"tests/green_case.py": "import sys\nsys.exit(0)\n",
		"tests/broken_case.py": "import sys\nsys.exit(0)\n",
	})
	result = gate.run_gate(head, {"affected_tests": [], "changed_files": []}, base, 2, 2,
		explicit_tests=["tests/red_case.py", "tests/green_case.py", "tests/new_case.py", "tests/broken_case.py"],
		expect_baseline_fail=["tests/red_case.py", "tests/green_case.py", "tests/new_case.py"])
	assert result["acceptance"] == {
		"tests/red_case.py": {"head": "pass", "base": "fail"},
		"tests/green_case.py": {"head": "pass", "base": "pass"},
		"tests/new_case.py": {"head": "pass", "base": "not_run", "base_reason": "absent_on_base"},
		"tests/broken_case.py": {"head": "fail", "base": "not_run"},
	}
	assert result["selected"] == 0
	assert [f["test"] for f in result["failures"]] == ["tests/broken_case.py"]
	assert result["status"] == "fail" and result["schema"] == gate.RESULT_SCHEMA


def test_run_without_target_options_has_no_acceptance_key(tmp_path):
	head = _plain_tree(tmp_path / "head", {"tests/red_case.py": "import sys\nsys.exit(0)\n"})
	result = gate.run_gate(head, {"affected_tests": [{"path": "tests/red_case.py", "reasons": ["changed_test"]}], "changed_files": []}, None, 2, 2)
	assert "acceptance" not in result and result["status"] == "pass" and result["selected"] == 1


def test_run_cli_reads_the_target_files(tmp_path):
	head = _plain_tree(tmp_path / "head", {"tests/red_case.py": "import sys\nsys.exit(0)\n"})
	base = _plain_tree(tmp_path / "base", {"tests/red_case.py": "import sys\nsys.exit(1)\n"})
	changed, targets, out = tmp_path / "changed.txt", tmp_path / "tests.txt", tmp_path / "result.json"
	changed.write_text("", encoding="utf-8")
	targets.write_text("tests/red_case.py\n", encoding="utf-8")
	assert gate.main(["run", "--repo-root", str(head), "--changed-files-file", str(changed), "--baseline-tree", str(base),
		"--tests-file", str(targets), "--expect-baseline-fail-file", str(targets), "--out", str(out)]) == 0
	data = json.loads(out.read_text(encoding="utf-8"))
	assert data["acceptance"] == {"tests/red_case.py": {"head": "pass", "base": "fail"}}
	assert gate.main(["run", "--repo-root", str(head), "--changed-files-file", str(changed),
		"--tests-file", str(tmp_path / "missing.txt"), "--out", str(out)]) == 0
	data = json.loads(out.read_text(encoding="utf-8"))
	assert data["acceptance"] == {} and {"item": "tests_file", "reason": "tests_file_unreadable"} in data["unverified"]
	assert data["status"] == "unverified"


def test_run_cli_tests_file_adds_done_check_targets_to_the_selection(tmp_path):
	# `--tests-file` (issue #8427 P3) adds to the affected-test selection;
	# only `--tests-only` replaces it. The #8436 merge had `--tests-file`
	# replace it, so a done-check skipped the change's own affected tests.
	root = _repo(tmp_path, {"tests/test_a.py": "def test_ok():\n\tpass\n", "tests/test_b.py": "def test_ok():\n\tpass\n"})
	changed, targets, out = tmp_path / "changed.txt", tmp_path / "tests.txt", tmp_path / "result.json"
	changed.write_text("M\ttests/test_a.py\n", encoding="utf-8")
	targets.write_text("tests/test_b.py\n", encoding="utf-8")
	assert gate.main(["run", "--repo-root", str(root), "--changed-files-file", str(changed), "--tests-file", str(targets),
		"--timeout-minutes", "2", "--out", str(out)]) == 0
	data = json.loads(out.read_text(encoding="utf-8"))
	# The selected test and the done-check target both ran (plus static checks).
	assert sorted(r for r in data["ran"] if r.startswith("tests/")) == ["tests/test_a.py", "tests/test_b.py"]
	assert data["acceptance"] == {"tests/test_b.py": {"head": "pass", "base": "not_run"}}
	assert gate.main(["run", "--repo-root", str(root), "--changed-files-file", str(changed), "--tests-only", str(targets),
		"--timeout-minutes", "2", "--out", str(out)]) == 0
	assert json.loads(out.read_text(encoding="utf-8"))["ran"] == ["tests/test_b.py"]


def test_wrapper_tests_file_is_a_done_check_input_not_a_test_list(tmp_path):
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	listing = tmp_path / "tests.txt"
	listing.write_text("tests/test_a.py\n", encoding="utf-8")
	proc, out = _run_wrapper_with(tmp_path, worktree, env, "--tests-file", str(listing))
	assert proc.returncode == 0, proc.stderr
	run_line = next(line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run "))
	assert "--tests-file /inputs/tests.txt" in run_line and "dst=/inputs,readonly" in run_line
	assert "/gate/tests.txt" not in run_line and "--tests-only" not in run_line
	# A bad done-check file is logged and the run goes ahead, unlike --tests-only.
	second = tmp_path / "second"
	second.mkdir()
	proc, out = _run_wrapper_with(second, worktree, env, "--tests-file", str(tmp_path / "missing.txt"))
	assert proc.returncode == 0, proc.stderr
	assert "reason=tests_file_rejected" in proc.stderr + proc.stdout
	assert json.loads((out / "result.json").read_text(encoding="utf-8"))["status"] == "pass"


def test_done_check_baseline_rerun_gets_the_floored_deadline(tmp_path, monkeypatch):
	# Head run uses the whole budget: the red-on-base re-run still gets the
	# same floored deadline classify_baseline got (one BASELINE_MIN_SECS window).
	head = _plain_tree(tmp_path / "head", {"tests/red_case.py": "import sys\nsys.exit(0)\n"})
	base = _plain_tree(tmp_path / "base", {"tests/red_case.py": "import sys\nsys.exit(1)\n"})
	seen = []
	real = gate.run_units

	def fake_run_units(units, cwd, deadline, shards):
		seen.append((Path(cwd).resolve(), deadline))
		if Path(cwd).resolve() == head.resolve():
			return [{**u, "status": "pass", "rc": 0, "tail": ""} for u in units]
		return real(units, cwd, deadline, shards)

	monkeypatch.setattr(gate, "run_units", fake_run_units)
	t0 = time.monotonic()
	result = gate.run_gate(head, {"affected_tests": [], "changed_files": []}, base, 1, 2,
		explicit_tests=["tests/red_case.py"], expect_baseline_fail=["tests/red_case.py"])
	base_calls = [d for cwd, d in seen if cwd == base.resolve()]
	assert base_calls and all(d >= t0 + gate.BASELINE_MIN_SECS for d in base_calls)
	assert result["acceptance"]["tests/red_case.py"]["base"] != "unverified"


def test_red_on_base_target_failing_on_head_is_not_rerun_on_base(tmp_path, monkeypatch):
	# A head-failing target scores "unmet" whatever its base result, so its
	# base re-run would only use up the shared baseline window.
	head = _plain_tree(tmp_path / "head", {"tests/broken_case.py": "import sys\nsys.exit(3)\n", "tests/red_case.py": "import sys\nsys.exit(0)\n"})
	base = _plain_tree(tmp_path / "base", {"tests/broken_case.py": "import sys\nsys.exit(1)\n", "tests/red_case.py": "import sys\nsys.exit(1)\n"})
	reran = []
	real = gate._baseline_target_statuses

	def spy(repo, baseline, targets, deadline, shards):
		reran.extend(t[0] for t in targets)
		return real(repo, baseline, targets, deadline, shards)

	monkeypatch.setattr(gate, "_baseline_target_statuses", spy)
	result = gate.run_gate(head, {"affected_tests": [], "changed_files": []}, base, 2, 2,
		explicit_tests=["tests/broken_case.py", "tests/red_case.py"], expect_baseline_fail=["tests/broken_case.py", "tests/red_case.py"])
	assert reran == ["tests/red_case.py"]
	assert result["acceptance"]["tests/broken_case.py"] == {"head": "fail", "base": "not_run"}
	assert result["acceptance"]["tests/red_case.py"] == {"head": "pass", "base": "fail"}


# ---------------------------------------------------------------------------
# Issue #10249: name-level baseline comparison, test-module helpers, ordering
# and the merge-base first-failure diagnostic.
# ---------------------------------------------------------------------------

def _script_failing(*names: str, extra: str = "") -> str:
	lines = "".join(f"print('FAIL: {name} (mod.Case)')\n" for name in names)
	return "import sys\n" + lines + (f"print({extra!r})\n" if extra else "") + "sys.exit(1)\n"


def _whole(*paths: str) -> dict:
	return {"changed_files": [], "affected_tests": [{"path": p, "reasons": []} for p in paths]}


def test_new_failing_names_in_a_baseline_red_file_are_caused_by_the_change(tmp_path):
	# PR #10228: a file red on the merge-base hid the tests the change broke.
	root = _repo(tmp_path, {"tests/test_a.py": _script_failing("test_old", "test_new")})
	baseline = _repo(tmp_path, {"tests/test_a.py": _script_failing("test_old")}, name="baseline")
	result = gate.run_gate(root, _whole("tests/test_a.py"), baseline, timeout_minutes=2, shards=1)
	assert result["status"] == "fail"
	assert result["inherited"] == []
	assert [f["test"] for f in result["failures"]] == ["tests/test_a.py"]
	assert result["failures"][0]["names"] == ["test_new"]
	assert result["failures"][0]["baseline_names"] == ["test_old"]
	assert "FAIL: test_new" in result["failures"][0]["tail"]


def test_replay_10228_reports_six_new_names_as_caused(tmp_path):
	cases = {
		"tests/test_test_and_mark_stable_orchestrate_child_count.py": ["test_unchanged_poll_contract", "test_empty_poll_then_two_children",
			"test_malformed_poll_then_duplicate_children", "test_old_grep_count_aborts_on_empty_poll"],
		"tests/test_test_and_mark_stable_plan_polling_guard.py": ["test_implement_terminal_check_preserves_pr_recheck"],
		"tests/test_review_autofix_sweep_zero_candidate_fast_exit.py": ["test_pat_budget_steps_bracket_every_active_job"],
	}
	root = _repo(tmp_path, {path: _script_failing("test_env_broken", *names) for path, names in cases.items()})
	baseline = _repo(tmp_path, {path: _script_failing("test_env_broken") for path in cases}, name="baseline")
	result = gate.run_gate(root, _whole(*cases), baseline, timeout_minutes=2, shards=3)
	assert result["status"] == "fail"
	assert result["inherited"] == []
	assert sorted(f["test"] for f in result["failures"]) == sorted(cases)
	caused = sorted(name for f in result["failures"] for name in f["names"])
	assert caused == sorted(name for names in cases.values() for name in names)
	assert len(caused) == 6
	assert "Failures caused by this change: 3" in gate.write_summary(result)


def test_same_failing_names_on_both_trees_stay_inherited(tmp_path):
	text = _script_failing("test_old", extra="AssertionError: 1 != 2")
	root = _repo(tmp_path, {"tests/test_a.py": text})
	baseline = _repo(tmp_path, {"tests/test_a.py": text}, name="baseline")
	result = gate.run_gate(root, _whole("tests/test_a.py"), baseline, timeout_minutes=2, shards=1)
	assert result["status"] == "pass"
	assert result["failures"] == []
	assert [i["test"] for i in result["inherited"]] == ["tests/test_a.py"]


def test_inherited_entries_carry_the_merge_base_first_failure(tmp_path):
	text = _script_failing("test_old", extra="AssertionError: 1 != 2")
	root = _repo(tmp_path, {"tests/test_a.py": text})
	baseline = _repo(tmp_path, {"tests/test_a.py": text}, name="baseline")
	result = gate.run_gate(root, _whole("tests/test_a.py"), baseline, timeout_minutes=2, shards=1)
	assert result["inherited"][0]["first_failure"] == "AssertionError: 1 != 2"
	assert "- `tests/test_a.py`: `test_old` (merge-base: `AssertionError: 1 != 2`)" in gate.write_summary(result)


PYTEST_ARGV = ["python3", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_a.py"]


def _fake_both_trees(monkeypatch, fields: dict) -> None:
	def fake_run_units(units, cwd, deadline, shards):
		return [{**u, "status": "fail", "rc": 1, "truncated": False, **fields} for u in units]

	monkeypatch.setattr(gate, "run_units", fake_run_units)


@pytest.mark.parametrize("fields", [
	pytest.param({"tail": "Traceback: something broke\n"}, id="no_names"),
	pytest.param({"argv": PYTEST_ARGV, "rc": 2, "tail": "ERROR tests/test_a.py - ModuleNotFoundError\n"
		"=== short test summary info ===\nFAILED tests/test_a.py::test_x - boom\n"}, id="pytest_rc_2"),
	pytest.param({"argv": PYTEST_ARGV, "rc": 1, "tail": "ERROR collecting tests/test_a.py\n"
		"=== short test summary info ===\nFAILED tests/test_a.py::test_x - boom\n"}, id="collection_error"),
	pytest.param({"argv": PYTEST_ARGV, "truncated": True, "tail": "FAILED tests/test_a.py::test_x - boom\n"}, id="truncated_no_totals"),
	pytest.param({"argv": PYTEST_ARGV, "truncated": True, "tail": "FAILED tests/test_a.py::test_x - boom\n3 failed in 1.00s\n"}, id="truncated_short_totals"),
	pytest.param({"argv": PYTEST_ARGV, "tail": "".join(f"FAILED tests/test_a.py::test_{n} - boom\n" for n in range(60))}, id="too_many_names"),
])
def test_unreadable_failing_names_are_unverified_not_inherited(tmp_path, monkeypatch, fields):
	root = _repo(tmp_path, {"tests/test_a.py": ""})
	baseline = _repo(tmp_path, {"tests/test_a.py": ""}, name="baseline")
	_fake_both_trees(monkeypatch, fields)
	result = gate.run_gate(root, _whole("tests/test_a.py"), baseline, timeout_minutes=1, shards=1)
	assert result["status"] == "unverified"
	assert result["inherited"] == [] and result["failures"] == []
	assert [(u["item"], u["reason"]) for u in result["unverified"]] == [("tests/test_a.py", "baseline_names_unreadable")]
	assert isinstance(result["unverified"][0]["first_failure"], str)


def test_truncated_output_with_matching_pytest_totals_is_still_compared(tmp_path, monkeypatch):
	root = _repo(tmp_path, {"tests/test_a.py": ""})
	baseline = _repo(tmp_path, {"tests/test_a.py": ""}, name="baseline")
	_fake_both_trees(monkeypatch, {"argv": PYTEST_ARGV, "truncated": True,
		"tail": "E   assert 1 == 2\n=== short test summary info ===\nFAILED tests/test_a.py::test_x - assert 1 == 2\n1 failed, 3 passed in 0.10s\n"})
	result = gate.run_gate(root, _whole("tests/test_a.py"), baseline, timeout_minutes=1, shards=1)
	assert result["status"] == "pass"
	assert [i["test"] for i in result["inherited"]] == ["tests/test_a.py"]
	assert result["inherited"][0]["first_failure"] == "assert 1 == 2"


def test_registry_unit_failing_on_both_trees_stays_inherited(tmp_path, monkeypatch):
	# Registry checks print no test names; they keep the whole-unit comparison.
	root = _repo(tmp_path, {"Makefile": "generate-check:\n\tfalse\n"})
	baseline = _repo(tmp_path, {"Makefile": "generate-check:\n\tfalse\n"}, name="baseline")
	_fake_both_trees(monkeypatch, {"tail": "make: *** [generate-check] Error 1\n"})
	selection = {"changed_files": [], "affected_tests": [], "registry_checks": [{"check": "generate-check", "argv": ["make", "generate-check"]}]}
	result = gate.run_gate(root, selection, baseline, timeout_minutes=1, shards=1)
	assert result["status"] == "pass"
	assert [i["test"] for i in result["inherited"]] == ["generate-check"]


def test_baseline_first_failure_prefers_assertion_lines():
	assert gate.baseline_first_failure("") == ""
	assert gate.baseline_first_failure("x\nE   ModuleNotFoundError: No module named 'yaml'\nE   other\n") == "ModuleNotFoundError: No module named 'yaml'"
	assert gate.baseline_first_failure("FAILED tests/t.py::test_x - KeyError: 'a'\n") == "KeyError: 'a'"
	assert gate.baseline_first_failure("noise\nsubprocess.CalledProcessError: boom\nlast\n") == "subprocess.CalledProcessError: boom"
	assert gate.baseline_first_failure("one\n`two` <three>\n\n") == "two three"
	assert len(gate.baseline_first_failure("E   " + "x" * 500)) == 200


def test_rule3_follows_a_test_module_imported_by_another_test(tmp_path):
	# PR #10152: test_orchestrate_stall_active_runs_cache.py reads the poller
	# only through `import test_orchestrator_concurrency_caps as caps`.
	root = _repo(tmp_path, {
		"scripts/orchestrate_poll_process.sh": "echo hi\n",
		"tests/test_caps.py": "TEXT = open('scripts/orchestrate_poll_process.sh').read()\n",
		"tests/test_stall.py": "import test_caps as caps\n",
		"tests/test_third.py": "from test_stall import caps\n",
		"tests/test_other.py": "import os\n",
	})
	selected = _by_path(_select(root, "M\tscripts/orchestrate_poll_process.sh"))
	assert "path_text" in selected["tests/test_caps.py"]["reasons"]
	assert selected["tests/test_stall.py"]["reasons"] == ["helper:test_caps"]
	assert "tests/test_third.py" not in selected  # one level only
	assert "tests/test_other.py" not in selected


def test_indirect_test_module_units_are_planned_last(tmp_path):
	root = _repo(tmp_path, {"tests/test_stall.py": "", "tests/test_direct.py": "", "Makefile": "generate-check:\n\ttrue\n"})
	selection = {
		"affected_tests": [
			{"path": "tests/test_stall.py", "reasons": ["helper:test_caps"]},
			{"path": "tests/test_direct.py", "reasons": ["path_text", "helper:test_caps"]},
		],
		"registry_checks": [{"check": "generate-check", "argv": ["make", "generate-check"]}],
	}
	units, _unverified = gate.plan_units(root, selection)
	# Registry checks run before tests (issue #12199); indirect entries stay last.
	assert [u["id"] for u in units] == ["generate-check", "tests/test_direct.py", "tests/test_stall.py"]


def test_wrapper_logs_baseline_first_failure_per_inherited_file(tmp_path):
	worktree = _worktree(tmp_path)
	env, _log = _wrapper_env(tmp_path)
	forged = tmp_path / "forged_result.json"
	forged.write_text(json.dumps({
		"schema": "prepush_test_gate.v1", "status": "pass", "ran": ["tests/test_a.py"], "failures": [],
		"inherited": [
			{"test": "tests/test_a.py", "first_failure": "ModuleNotFoundError: No module named 'yaml'"},
			{"test": "tests/test_b.py", "first_failure": "x\n::error::forged\r\x1b[31m"},
			{"test": "tests/test_c.py", "first_failure": ["not", "a", "string"]},
		],
		"unverified": [{"item": "tests/test_d.py", "reason": "baseline_names_unreadable", "first_failure": "boom here"}],
	}), encoding="utf-8")
	docker = tmp_path / "bin" / "docker"
	text = docker.read_text(encoding="utf-8")
	old = "printf '{\"schema\": \"prepush_test_gate.v1\", \"status\": \"pass\", \"ran\": [\"x\"]}\\n'"
	assert old in text
	docker.write_text(text.replace(old, f"cat '{forged}'"), encoding="utf-8")
	proc, _out = _run_wrapper(tmp_path, worktree, MODULE_PATH, env)
	assert proc.returncode == 0, proc.stderr
	lines = proc.stderr.splitlines()
	assert "PREPUSH_TEST_GATE phase=baseline outcome=inherited test=tests/test_a.py first_failure=ModuleNotFoundError:_No_module_named_'yaml'" in lines
	assert "PREPUSH_TEST_GATE phase=baseline outcome=inherited test=tests/test_b.py first_failure=x::error::forged[31m" in lines
	assert "PREPUSH_TEST_GATE phase=baseline outcome=inherited test=tests/test_c.py first_failure=" in lines
	assert "PREPUSH_TEST_GATE phase=baseline outcome=unreadable test=tests/test_d.py first_failure=boom_here" in lines
	assert not any(line.startswith("::") or "\x1b" in line for line in lines)
	assert "PREPUSH_TEST_GATE phase=wrapper outcome=pass" in proc.stderr


@pytest.mark.parametrize(("dockerfile_source", "packages"), [
	("scripts/codex_isolated_exec.sh", ("python3-yaml", "python3-jsonschema", "python3-jinja2")),  # implement gate
	("scripts/review_sandbox/Dockerfile", ("python3-yaml", "python3-jsonschema", "python3-jinja2")),  # review and conflict-resolver gates
	("scripts/clarify_sandbox/Dockerfile", ("python3-yaml",)),  # heal gate
])
def test_gate_images_install_python_test_deps(dockerfile_source, packages):
	# Issue #10249: without PyYAML the contract tests failed to collect on both
	# trees in the gate container and were reported as inherited.
	# Refs #11632: jinja2 for the family and template tests.
	text = (REPO_ROOT / dockerfile_source).read_text(encoding="utf-8")
	installs = [line for line in text.splitlines() if "apt-get install" in line]
	for package in packages:
		assert any(package in line.split() for line in installs), (dockerfile_source, package)


def test_unittest_method_failing_in_another_class_is_caused_by_the_change(tmp_path):
	# Review of #10249: failing_names() keeps the method only, so ClassB.test_same
	# must not hide behind the merge-base's ClassA.test_same.
	base = "import sys\nprint('FAIL: test_same (mod.ClassA)')\nsys.exit(1)\n"
	head = "import sys\nprint('FAIL: test_same (mod.ClassA)')\nprint('FAIL: test_same (mod.ClassB)')\nsys.exit(1)\n"
	root = _repo(tmp_path, {"tests/test_a.py": head})
	baseline = _repo(tmp_path, {"tests/test_a.py": base}, name="baseline")
	result = gate.run_gate(root, _whole("tests/test_a.py"), baseline, timeout_minutes=2, shards=1)
	assert result["status"] == "fail"
	assert result["inherited"] == []
	assert result["failures"][0]["names"] == ["test_same (mod.ClassB)"]


def _script_failing_long(*names: str) -> str:
	# Each failure prints a header and a traceback longer than TAIL_BYTES.
	lines = "".join(f"print('FAIL: {name} (mod.Case)')\nprint('x' * 5000)\n" for name in names)
	return "import sys\n" + lines + f"print('FAILED (failures={len(names)})')\nsys.exit(1)\n"


def test_names_cut_from_the_tail_are_read_from_the_whole_output(tmp_path):
	# Review of #10249: long unittest tracebacks pushed earlier headers out of
	# the 4 KB tail and turned a caused failure into baseline_names_unreadable.
	root = _repo(tmp_path, {"tests/test_a.py": _script_failing_long("test_old", "test_new")})
	baseline = _repo(tmp_path, {"tests/test_a.py": _script_failing_long("test_old")}, name="baseline")
	result = gate.run_gate(root, _whole("tests/test_a.py"), baseline, timeout_minutes=2, shards=1)
	assert result["status"] == "fail"
	assert result["unverified"] == []
	assert result["failures"][0]["names"] == ["test_new"]
	assert result["failures"][0]["baseline_names"] == ["test_old"]


def test_indirect_entries_cover_every_test_module_convention():
	assert gate._is_indirect_entry({"path": "tests/test_stall.py", "reasons": ["helper:test_caps"]})
	assert gate._is_indirect_entry({"path": "tests/stall_test.py", "reasons": ["helper:caps_test"]})
	assert gate._is_indirect_entry({"path": "src/__tests__/stall.py", "reasons": ["helper:caps"]})
	assert not gate._is_indirect_entry({"path": "tests/test_stall.py", "reasons": ["helper:_helpers"]})
	assert not gate._is_indirect_entry({"path": "tests/stall_test.py", "reasons": ["helper:caps_test", "path_text"]})
	assert not gate._is_indirect_entry({"path": "tests/test_stall.py", "reasons": []})


def test_wrapper_reports_baseline_lines_past_the_cap(tmp_path):
	worktree = _worktree(tmp_path)
	env, _log = _wrapper_env(tmp_path)
	forged = tmp_path / "forged_result.json"
	forged.write_text(json.dumps({
		"schema": "prepush_test_gate.v1", "status": "pass", "ran": ["tests/test_a.py"], "failures": [],
		"inherited": [{"test": f"tests/test_{n}.py", "first_failure": "boom"} for n in range(203)],
		"unverified": [],
	}), encoding="utf-8")
	docker = tmp_path / "bin" / "docker"
	text = docker.read_text(encoding="utf-8")
	old = "printf '{\"schema\": \"prepush_test_gate.v1\", \"status\": \"pass\", \"ran\": [\"x\"]}\\n'"
	assert old in text
	docker.write_text(text.replace(old, f"cat '{forged}'"), encoding="utf-8")
	proc, _out = _run_wrapper(tmp_path, worktree, MODULE_PATH, env)
	assert proc.returncode == 0, proc.stderr
	lines = proc.stderr.splitlines()
	assert sum(1 for line in lines if line.startswith("PREPUSH_TEST_GATE phase=baseline outcome=inherited ")) == 200
	assert "PREPUSH_TEST_GATE phase=baseline outcome=truncated omitted=3" in lines


def test_unittest_classes_at_the_qualified_cap_are_unverified(tmp_path):
	# Review of #10249: 51 classes failing one method give one method name but
	# cut the class-qualified list at 50, so a new class past the cap was inherited.
	def script(classes: int) -> str:
		lines = "".join(f"print('FAIL: test_x (mod.Case{n})')\n" for n in range(classes))
		return "import sys\n" + lines + "sys.exit(1)\n"

	root = _repo(tmp_path, {"tests/test_a.py": script(51)})
	baseline = _repo(tmp_path, {"tests/test_a.py": script(50)}, name="baseline")
	result = gate.run_gate(root, _whole("tests/test_a.py"), baseline, timeout_minutes=2, shards=1)
	assert result["inherited"] == []
	assert [(u["item"], u["reason"]) for u in result["unverified"]] == [("tests/test_a.py", "baseline_names_unreadable")]


def test_first_failure_is_read_from_the_whole_baseline_output(tmp_path):
	# Review of #10249: the first failure line scrolled out of the 4 KB tail.
	text = ("import sys\nprint('FAIL: test_old (mod.Case)')\nprint('KeyError: first')\n"
		"print('x' * 5000)\nprint('FAILED (failures=1)')\nsys.exit(1)\n")
	root = _repo(tmp_path, {"tests/test_a.py": text})
	baseline = _repo(tmp_path, {"tests/test_a.py": text}, name="baseline")
	result = gate.run_gate(root, _whole("tests/test_a.py"), baseline, timeout_minutes=2, shards=1)
	assert [i["test"] for i in result["inherited"]] == ["tests/test_a.py"]
	assert result["inherited"][0]["first_failure"] == "KeyError: first"


# ---------------------------------------------------------------------------
# Issue #11635: every deadline is capped at a hard end inside the wrapper's
# wall, so result.json is always written.
# ---------------------------------------------------------------------------

def test_run_gate_caps_every_deadline_at_the_hard_end(tmp_path, monkeypatch):
	head = _plain_tree(tmp_path / "head", {
		"tests/red_case.py": "import sys\nsys.exit(0)\n", "tests/broken_case.py": "import sys\nsys.exit(1)\n"})
	base = _plain_tree(tmp_path / "base", {
		"tests/red_case.py": "import sys\nsys.exit(1)\n", "tests/broken_case.py": "import sys\nsys.exit(1)\n"})
	monkeypatch.setattr(gate, "RESULT_WRITE_MARGIN_SECS", 1)
	monkeypatch.setenv(gate.WALL_END_ENV, str(int(time.time()) + 6))
	seen = []

	def fake_run_units(units, cwd, deadline, shards):
		seen.append((Path(cwd).resolve(), deadline))
		out = []
		for unit in units:
			passing = Path(cwd).resolve() == head.resolve() and unit["id"] == "tests/red_case.py"
			out.append({**unit, "status": "pass" if passing else "fail", "rc": 0 if passing else 1, "tail": ""})
		return out

	monkeypatch.setattr(gate, "run_units", fake_run_units)
	t0 = time.monotonic()
	result = gate.run_gate(head, {"affected_tests": [{"path": "tests/broken_case.py", "reasons": ["changed_test"]}], "changed_files": []},
		base, 15, 2, explicit_tests=["tests/red_case.py"], expect_baseline_fail=["tests/red_case.py"])
	# Wall about 6 s ahead minus the 1 s margin (plus rounding of the epoch).
	limit = t0 + 6 + 1
	base_calls = [d for cwd, d in seen if cwd == base.resolve()]
	assert len(base_calls) == 2, seen
	assert seen and all(d <= limit for _cwd, d in seen), (seen, limit)
	assert result["acceptance"]["tests/red_case.py"]["head"] == "pass"


def test_main_writes_result_before_the_wall_when_the_main_run_uses_the_whole_budget(tmp_path, monkeypatch):
	repo = _plain_tree(tmp_path / "repo", {"tests/test_slow.sh": "sleep 120\n"})
	baseline = _plain_tree(tmp_path / "base", {"tests/test_slow.sh": "sleep 120\n"})
	changed = tmp_path / "changed.txt"
	changed.write_text("M\ttests/test_slow.sh\n", encoding="utf-8")
	out = tmp_path / "result.json"
	monkeypatch.setattr(gate, "RESULT_WRITE_MARGIN_SECS", 1)
	monkeypatch.setattr(gate, "KILL_DRAIN_SECS", 1)
	wall = time.time() + 6
	monkeypatch.setenv(gate.WALL_END_ENV, str(int(wall)))
	rc = gate.main(["run", "--repo-root", str(repo), "--changed-files-file", str(changed), "--baseline-tree", str(baseline),
		"--timeout-minutes", "1", "--out", str(out)])
	assert rc == 0
	assert time.time() < wall + 1
	result = json.loads(out.read_text(encoding="utf-8"))
	assert result["status"] == "unverified"
	assert {"item": "tests/test_slow.sh", "reason": "timeout"} in result["unverified"]
	assert result["failures"] == []


def test_run_one_bounds_the_drain_after_killing_a_unit(tmp_path, monkeypatch):
	if not gate.shutil.which("setsid"):
		pytest.skip("setsid unavailable")
	monkeypatch.setattr(gate, "KILL_DRAIN_SECS", 2)
	start = time.monotonic()
	result = gate._run_one(["bash", "-c", "setsid sleep 20 & sleep 60"], tmp_path, start + 1)
	elapsed = time.monotonic() - start
	assert result["status"] == "timeout"
	assert elapsed < 1 + 2 * gate.KILL_DRAIN_SECS + 3, elapsed


def test_wrapper_passes_the_wall_end_to_the_module(tmp_path):
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	before = time.time()
	proc, _out = _run_wrapper(tmp_path, worktree, MODULE_PATH, env)
	after = time.time()
	assert proc.returncode == 0, proc.stderr
	run_line = next(line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run "))
	match = gate.re.search(r"--env PREPUSH_TEST_GATE_WALL_END_EPOCH=([0-9]+)(?:\s|$)", run_line)
	assert match, run_line
	# --timeout-minutes 2 in _run_wrapper: wall = 2 * 60 + 240 (issue #11785).
	assert before + 2 * 60 + 240 - 5 <= int(match.group(1)) <= after + 2 * 60 + 240 + 5


def test_hard_end_ignores_an_invalid_wall_end(monkeypatch, capsys):
	start = time.monotonic()
	derived = start + 2 * 60 + gate.WRAPPER_GRACE_SECS - gate.RESULT_WRITE_MARGIN_SECS
	monkeypatch.setenv(gate.WALL_END_ENV, "abc")
	assert gate._resolve_hard_end(2, start) == (derived, "budget")
	assert "reason=wall_end_invalid" in capsys.readouterr().err
	monkeypatch.setenv(gate.WALL_END_ENV, "1" * 13)
	assert gate._resolve_hard_end(2, start) == (derived, "budget")
	assert "reason=wall_end_invalid" in capsys.readouterr().err
	monkeypatch.delenv(gate.WALL_END_ENV, raising=False)
	assert gate._resolve_hard_end(2, start) == (derived, "budget")
	assert "wall_end_invalid" not in capsys.readouterr().err
	# A valid, earlier wall wins; a later one keeps the derived end.
	monkeypatch.setenv(gate.WALL_END_ENV, str(int(time.time()) + 10))
	end, source = gate._resolve_hard_end(2, start)
	assert source == "wall_end" and end < derived
	monkeypatch.setenv(gate.WALL_END_ENV, str(int(time.time()) + 100000))
	assert gate._resolve_hard_end(2, start) == (derived, "budget")


def test_only_a_deadline_cut_static_comparison_is_baseline_timeout(tmp_path, monkeypatch):
	(tmp_path / "baseline").mkdir()
	for found, status in ((gate._STATIC_DEADLINE_CUT, "timeout"), (None, None)):
		monkeypatch.setattr(gate, "_static_findings", lambda tool, files, cwd, deadline, found=found: found)
		unit = {"id": "ruff", "file": None, "kind": "static", "files": ["a.py"], "status": "fail", "tail": "raw"}
		pr_caused, inherited = gate.classify_baseline([unit], tmp_path / "baseline", time.monotonic() - 1, 1, tmp_path)
		assert pr_caused == [unit] and inherited == [] and unit.get("baseline_status") == status


def test_wrapper_leaves_the_wall_end_out_without_a_readable_clock(tmp_path):
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	(tmp_path / "bin" / "date").unlink()
	(tmp_path / "bin" / "date").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
	(tmp_path / "bin" / "date").chmod(0o755)
	proc, _out = _run_wrapper(tmp_path, worktree, MODULE_PATH, env)
	assert "reason=wall_end_unavailable" in proc.stderr, proc.stderr
	assert "PREPUSH_TEST_GATE_WALL_END_EPOCH" not in log.read_text(encoding="utf-8")


# --- changed function names from --diff-file (issue #11785) -------------------

DIFF_FILE_LARGE_TEST = (
	"from lib.calc import compute_total\n\n\n"
	"def test_one():\n\tassert compute_total() == 2\n\n\n"
	"def test_two():\n\tassert True\n\n\n"
	"def test_three():\n\tassert 1\n"
)
DIFF_FILE_TEXT = (
	"diff --git a/lib/calc.py b/lib/calc.py\n"
	"--- a/lib/calc.py\n"
	"+++ b/lib/calc.py\n"
	"@@ -2 +2 @@ def compute_total():\n"
	"-\treturn 1\n"
	"+\treturn 2\n"
)


def _diff_file_repo(tmp_path: Path) -> tuple[Path, Path]:
	root = _repo(tmp_path, {"lib/calc.py": "def compute_total():\n\treturn 2\n", "tests/test_calc.py": DIFF_FILE_LARGE_TEST})
	changed = tmp_path / "changed.txt"
	changed.write_text("M\tlib/calc.py\n", encoding="utf-8")
	return root, changed


def _main_select(tmp_path: Path, root: Path, *args: str) -> dict:
	out = tmp_path / f"select-{len(list(tmp_path.glob('select-*.json')))}.json"
	assert gate.main(["select", "--repo-root", str(root), *args, "--out", str(out)]) == 0
	return json.loads(out.read_text(encoding="utf-8"))


def _entry(selection: dict, path: str) -> dict:
	return next(entry for entry in selection["affected_tests"] if entry["path"] == path)


def test_select_diff_file_narrows_a_large_test_file(tmp_path, monkeypatch, capsys):
	monkeypatch.setenv("PREPUSH_TEST_GATE_LARGE_FILE_TESTS", "2")
	root, changed = _diff_file_repo(tmp_path)
	diff = tmp_path / "diff.txt"
	diff.write_text(DIFF_FILE_TEXT, encoding="utf-8")
	without = _main_select(tmp_path, root, "--changed-files-file", str(changed))
	assert "functions" not in _entry(without, "tests/test_calc.py")
	capsys.readouterr()
	narrowed = _main_select(tmp_path, root, "--changed-files-file", str(changed), "--diff-file", str(diff))
	assert _entry(narrowed, "tests/test_calc.py")["functions"] == ["test_one"]
	err = capsys.readouterr().err
	assert "PREPUSH_TEST_GATE phase=diff_file outcome=loaded function_names=1" in err
	# Neither the path nor the content is logged.
	assert str(diff) not in err and "compute_total" not in err
	# `run` accepts the option as well.
	parser_out = tmp_path / "run.json"
	assert gate.main(["run", "--repo-root", str(root), "--changed-files-file", str(changed), "--diff-file", str(diff),
		"--timeout-minutes", "2", "--out", str(parser_out)]) == 0
	assert json.loads(parser_out.read_text(encoding="utf-8"))["schema"] == gate.RESULT_SCHEMA


@pytest.mark.parametrize("kind,reason", [
	("missing", "diff_file_missing"),
	("symlink", "diff_file_missing"),
	("directory", "diff_file_missing"),
	("oversize", "diff_file_too_large"),
	("paths_file", None),
])
def test_select_diff_file_unusable_keeps_todays_selection(tmp_path, monkeypatch, capsys, kind, reason):
	monkeypatch.setenv("PREPUSH_TEST_GATE_LARGE_FILE_TESTS", "2")
	root, changed = _diff_file_repo(tmp_path)
	real = tmp_path / "real-diff.txt"
	real.write_text(DIFF_FILE_TEXT, encoding="utf-8")
	diff = tmp_path / "diff.txt"
	if kind == "symlink":
		diff.symlink_to(real)
	elif kind == "directory":
		diff.mkdir()
	elif kind == "oversize":
		diff.write_bytes(DIFF_FILE_TEXT.encode("utf-8") + b"#" * gate.MAX_DIFF_FILE_BYTES)
	elif kind == "paths_file":
		diff = real
	option = "--paths-file" if kind == "paths_file" else "--changed-files-file"
	expected = _main_select(tmp_path, root, option, str(changed))
	capsys.readouterr()
	selection = _main_select(tmp_path, root, option, str(changed), "--diff-file", str(diff))
	assert selection == expected
	assert "functions" not in _entry(selection, "tests/test_calc.py")
	err = capsys.readouterr().err
	if reason is None:
		assert "phase=diff_file" not in err
	else:
		assert f"PREPUSH_TEST_GATE phase=diff_file outcome=warning reason={reason}" in err
		assert "outcome=loaded" not in err and str(diff) not in err


def test_read_diff_file_reports_an_unreadable_file(tmp_path, monkeypatch, capsys):
	diff = tmp_path / "diff.txt"
	diff.write_text(DIFF_FILE_TEXT, encoding="utf-8")

	def refuse(*_args, **_kwargs):
		raise PermissionError("denied")

	monkeypatch.setattr(gate, "open", refuse, raising=False)
	assert gate._read_diff_file(diff) is None
	assert "reason=diff_file_unreadable" in capsys.readouterr().err


def test_wrapper_passes_the_diff_file_to_the_module(tmp_path):
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	fake = tmp_path / "bin" / "docker"
	capture = tmp_path / "capture.diff"
	fake.write_text(fake.read_text(encoding="utf-8").replace(
		'\tprintf \'{"schema"',
		'\tfor a in "$@"; do case "$a" in type=bind,src=*,dst=/inputs,readonly) d="${a#type=bind,src=}"; d="${d%,dst=/inputs,readonly}"; cp "$d/diff.txt" "__CAP__" ;; esac; done\n\tprintf \'{"schema"',
	).replace("__CAP__", str(capture)), encoding="utf-8")
	proc, out = _run_wrapper(tmp_path, worktree, MODULE_PATH, env)
	assert proc.returncode == 0, proc.stderr
	run_line = next(line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run "))
	assert "--diff-file /inputs/diff.txt" in run_line
	assert gate.re.search(r"type=bind,src=\S+/inputs,dst=/inputs,readonly", run_line)
	assert "--changed-files-file /results/changed.txt" in run_line
	text = capture.read_text(encoding="utf-8")
	assert "+++ b/lib/a.py" in text and "@@ -1 +1 @@" in text and "+X = 2" in text
	assert "reason=diff_file_failed" not in proc.stderr
	assert json.loads((out / "result.json").read_text(encoding="utf-8"))["status"] == "pass"


def test_wrapper_runs_without_the_diff_file_when_git_diff_fails(tmp_path):
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	real_git = os.path.realpath(tmp_path / "bin" / "git")
	(tmp_path / "bin" / "git").unlink()
	(tmp_path / "bin" / "git").write_text(
		'#!/bin/sh\nfor a in "$@"; do [ "$a" = -U0 ] && exit 1; done\nexec "' + real_git + '" "$@"\n', encoding="utf-8")
	(tmp_path / "bin" / "git").chmod(0o755)
	proc, out = _run_wrapper(tmp_path, worktree, MODULE_PATH, env)
	assert proc.returncode == 0, proc.stderr
	assert "PREPUSH_TEST_GATE phase=wrapper outcome=warning reason=diff_file_failed" in proc.stderr
	run_line = next(line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run "))
	assert "--diff-file" not in run_line and "/inputs" not in run_line
	assert json.loads((out / "result.json").read_text(encoding="utf-8"))["status"] == "pass"


def test_wrapper_leaves_the_diff_file_out_for_a_module_without_the_option(tmp_path):
	# The live .claude/hooks copy alert_self_fix.sh prefers may predate --diff-file
	# until the post-merge sync; it would exit 2 on the option (issue #11785).
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	old_module = tmp_path / "old_module" / "prepush_affected_tests.py"
	old_module.parent.mkdir()
	old_module.write_text(MODULE_PATH.read_text(encoding="utf-8").replace('"--diff-file"', '"--other-file"'), encoding="utf-8")
	proc, out = _run_wrapper(tmp_path, worktree, old_module, env)
	assert proc.returncode == 0, proc.stderr
	assert "PREPUSH_TEST_GATE phase=wrapper outcome=warning reason=diff_file_unsupported" in proc.stderr
	run_line = next(line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run "))
	assert "--diff-file" not in run_line and "/inputs" not in run_line
	for script, needle in (("review_conflict_prepare.sh", "(ap_left - 300) / 60"), ("heal_reproduce.sh", "now - 300) / 60"),
			("heal_isolated_implement.sh", "-lt 870 ]")):
		assert needle in (REPO_ROOT / "scripts" / script).read_text(encoding="utf-8")


# --- issue #11935: rank the selected tests by the current round's diff ------

ROUND_ENGINE = "def place_bet():\n\treturn 3\n\n\ndef settle():\n\treturn 2\n"
ROUND_SETTLE_TEST = "from lib.engine import settle\n\n\ndef test_settle():\n\tassert settle() == 2\n"
ROUND_PLACE_TEST = "from lib.engine import place_bet\n\n\ndef test_place_bet():\n\tassert place_bet() == 3\n"
ROUND_DIFF_TEXT = (
	"diff --git a/lib/engine.py b/lib/engine.py\n"
	"--- a/lib/engine.py\n"
	"+++ b/lib/engine.py\n"
	"@@ -2 +2 @@ def place_bet():\n"
	"-\treturn 1\n"
	"+\treturn 3\n"
)


def _round_repo(tmp_path: Path, extra: dict[str, str] | None = None, changed: str = "M\tlib/engine.py\n") -> tuple[Path, Path]:
	files = {
		"lib/engine.py": ROUND_ENGINE,
		"tests/test_alpha.py": ROUND_SETTLE_TEST,
		"tests/test_beta.py": ROUND_SETTLE_TEST,
		# Last by alphabet, and the only file naming the round's changed function.
		"tests/test_zeta.py": ROUND_PLACE_TEST,
	}
	files.update(extra or {})
	root = _repo(tmp_path, files)
	changed_file = tmp_path / "changed.txt"
	changed_file.write_text(changed, encoding="utf-8")
	return root, changed_file


def _round_diff(tmp_path: Path, text: str = ROUND_DIFF_TEXT) -> Path:
	path = tmp_path / "round_diff.txt"
	path.write_text(text, encoding="utf-8")
	return path


def _test_unit_ids(root: Path, selection: dict) -> list[str]:
	units, _unverified = gate.plan_units(root, selection)
	return [unit["id"] for unit in units if unit["kind"] == "test"]


def test_round_diff_plans_the_function_naming_file_first(tmp_path, capsys):
	root, changed = _round_repo(tmp_path)
	today = _main_select(tmp_path, root, "--changed-files-file", str(changed))
	assert _test_unit_ids(root, today) == ["tests/test_alpha.py", "tests/test_beta.py", "tests/test_zeta.py"]
	capsys.readouterr()
	ranked = _main_select(tmp_path, root, "--changed-files-file", str(changed), "--round-diff-file", str(_round_diff(tmp_path)))
	assert ranked["ranked"] is True
	assert {e["path"]: e["rank"] for e in ranked["affected_tests"]} == {"tests/test_alpha.py": 2, "tests/test_beta.py": 2, "tests/test_zeta.py": 1}
	assert _test_unit_ids(root, ranked) == ["tests/test_zeta.py", "tests/test_alpha.py", "tests/test_beta.py"]
	units, _ = gate.plan_units(root, ranked)
	assert next(u for u in units if u["id"] == "tests/test_zeta.py")["rank"] == 1
	err = capsys.readouterr().err
	assert "PREPUSH_TEST_GATE phase=rank outcome=loaded function_names=1 rank0=0 rank1=1 rank2=2" in err
	# Neither the path nor the content of the file is logged.
	assert "round_diff.txt" not in err and "place_bet" not in err


def test_round_diff_changed_test_ranks_before_function_match(tmp_path):
	root, changed = _round_repo(tmp_path, {"tests/test_gamma.py": ROUND_SETTLE_TEST, "tests/test_engine.py": ROUND_SETTLE_TEST},
		changed="M\tlib/engine.py\nM\ttests/test_gamma.py\n")
	diff = _round_diff(tmp_path, ROUND_DIFF_TEXT + (
		"diff --git a/tests/test_gamma.py b/tests/test_gamma.py\n"
		"--- a/tests/test_gamma.py\n"
		"+++ b/tests/test_gamma.py\n"
		"@@ -5 +5 @@\n"
		"-\tassert settle()\n"
		"+\tassert settle() == 2\n"
	))
	ranked = _main_select(tmp_path, root, "--changed-files-file", str(changed), "--round-diff-file", str(diff))
	ranks = {e["path"]: e["rank"] for e in ranked["affected_tests"]}
	# Rank 0: a test file changed in this round, or matched by name to a changed file.
	assert ranks["tests/test_gamma.py"] == 0 and ranks["tests/test_engine.py"] == 0
	assert ranks["tests/test_zeta.py"] == 1
	assert ranks["tests/test_alpha.py"] == 2 and ranks["tests/test_beta.py"] == 2
	assert _test_unit_ids(root, ranked) == [
		"tests/test_engine.py", "tests/test_gamma.py", "tests/test_zeta.py", "tests/test_alpha.py", "tests/test_beta.py"]


def test_round_diff_keywords_never_rank_a_file(tmp_path, capsys):
	root, changed = _round_repo(tmp_path)
	text = (
		"diff --git a/lib/engine.py b/lib/engine.py\n"
		"--- a/lib/engine.py\n"
		"+++ b/lib/engine.py\n"
		"@@ -0,0 +1 @@ import os\n"
		"+import sys\n"
		"@@ -5 +6 @@ return value\n"
		"-\treturn 1\n"
		"+\treturn 2\n"
		"+while ()\n"
	)
	assert {"import", "return", "while"} <= gate.changed_function_names(text)
	capsys.readouterr()
	ranked = _main_select(tmp_path, root, "--changed-files-file", str(changed), "--round-diff-file", str(_round_diff(tmp_path, text)))
	assert {e["rank"] for e in ranked["affected_tests"]} == {2}
	assert _test_unit_ids(root, ranked) == ["tests/test_alpha.py", "tests/test_beta.py", "tests/test_zeta.py"]
	assert "phase=rank outcome=loaded function_names=0 rank0=0 rank1=0 rank2=3" in capsys.readouterr().err
	assert gate.RANK_STOP_WORDS >= {"import", "return", "function", "self", "None"}


def test_round_diff_keeps_the_selected_set(tmp_path, monkeypatch):
	monkeypatch.setenv("PREPUSH_TEST_GATE_LARGE_FILE_TESTS", "2")
	root, changed = _round_repo(tmp_path, {"tests/test_large.py": DIFF_FILE_LARGE_TEST.replace("lib.calc", "lib.engine").replace("compute_total", "place_bet")})
	diff = tmp_path / "diff.txt"
	diff.write_text(ROUND_DIFF_TEXT, encoding="utf-8")
	round_diff = _round_diff(tmp_path)
	for base_args in ((), ("--diff-file", str(diff))):
		today = _main_select(tmp_path, root, "--changed-files-file", str(changed), *base_args)
		ranked = _main_select(tmp_path, root, "--changed-files-file", str(changed), *base_args, "--round-diff-file", str(round_diff))
		assert ranked.pop("ranked") is True
		for entry in ranked["affected_tests"]:
			assert entry.pop("rank") in (0, 1, 2)
		assert ranked == today
	assert _entry(today, "tests/test_large.py")["functions"] == ["test_one"]


@pytest.mark.parametrize("kind,reason", [
	("missing", "round_diff_file_missing"),
	("symlink", "round_diff_file_missing"),
	("directory", "round_diff_file_missing"),
	("oversize", "round_diff_file_too_large"),
	("empty", None),
	("paths_file", None),
])
def test_round_diff_unusable_keeps_todays_order(tmp_path, capsys, kind, reason):
	root, changed = _round_repo(tmp_path)
	real = _round_diff(tmp_path)
	diff = tmp_path / "bad_round_diff.txt"
	if kind == "symlink":
		diff.symlink_to(real)
	elif kind == "directory":
		diff.mkdir()
	elif kind == "oversize":
		diff.write_bytes(ROUND_DIFF_TEXT.encode("utf-8") + b"#" * gate.MAX_DIFF_FILE_BYTES)
	elif kind == "empty":
		diff.write_text("", encoding="utf-8")
	elif kind == "paths_file":
		diff = real
	option = "--paths-file" if kind == "paths_file" else "--changed-files-file"
	expected = _main_select(tmp_path, root, option, str(changed))
	capsys.readouterr()
	selection = _main_select(tmp_path, root, option, str(changed), "--round-diff-file", str(diff))
	assert selection == expected and "ranked" not in selection
	assert _test_unit_ids(root, selection) == ["tests/test_alpha.py", "tests/test_beta.py", "tests/test_zeta.py"]
	err = capsys.readouterr().err
	assert "phase=rank" not in err
	if reason is None:
		assert "phase=round_diff_file" not in err
	else:
		assert f"PREPUSH_TEST_GATE phase=round_diff_file outcome=warning reason={reason}" in err
		assert str(diff) not in err


def test_read_diff_file_label_keeps_the_default_reasons(tmp_path, capsys):
	assert gate._read_diff_file(tmp_path / "absent") is None
	assert "PREPUSH_TEST_GATE phase=diff_file outcome=warning reason=diff_file_missing" in capsys.readouterr().err


def test_ranked_plan_puts_done_check_targets_first_and_keeps_indirect_last(tmp_path):
	files = {f"tests/test_{n}.py": "def test_x():\n\tpass\n" for n in ("alpha", "beta", "zeta", "helped")}
	root = _repo(tmp_path, files)
	selection = {
		"ranked": True,
		"affected_tests": [
			{"path": "tests/test_alpha.py", "reasons": ["stem_text"], "rank": 2},
			{"path": "tests/test_beta.py", "reasons": ["stem_text"], "rank": 0},
			{"path": "tests/test_helped.py", "reasons": ["helper:test_alpha"], "rank": 0},
			{"path": "tests/test_zeta.py", "reasons": ["explicit"], "rank": 2},
		],
		"registry_checks": [{"check": "generate-check", "argv": ["make", "generate-check"]}],
	}
	units, _ = gate.plan_units(root, selection)
	# Registry checks first (issue #12199); the ranking of the tests is unchanged.
	assert [u["id"] for u in units] == ["generate-check", "tests/test_zeta.py", "tests/test_beta.py", "tests/test_alpha.py", "tests/test_helped.py"]
	assert [u.get("rank") for u in units] == [None, 2, 0, 2, 0]
	# Without `ranked` the done-check target runs first (issue #12368); the
	# other tests keep their selection order.
	selection.pop("ranked")
	units, _ = gate.plan_units(root, selection)
	assert [u["id"] for u in units] == ["generate-check", "tests/test_zeta.py", "tests/test_alpha.py", "tests/test_beta.py", "tests/test_helped.py"]


def test_unranked_plan_runs_direct_tests_first(tmp_path):
	names = ("other", "named", "changed", "explicit", "listed", "helped", "plain")
	root = _repo(tmp_path, {f"tests/test_{n}.py": "def test_x():\n\tpass\n" for n in names})
	selection = {
		"affected_tests": [
			{"path": "tests/test_other.py", "reasons": ["stem_text"]},
			{"path": "tests/test_named.py", "reasons": ["naming"]},
			{"path": "tests/test_helped.py", "reasons": ["helper:test_named"]},
			{"path": "tests/test_changed.py", "reasons": ["changed_test"]},
			{"path": "tests/test_explicit.py", "reasons": ["explicit"]},
			{"path": "tests/test_plain.py", "reasons": []},
			{"path": "tests/test_listed.py", "reasons": ["tests_file"]},
		],
		"registry_checks": [{"check": "generate-check", "argv": ["make", "generate-check"]}],
	}
	units, _ = gate.plan_units(root, selection)
	# Group 0 (done-check targets), group 1 (direct matches), then the rest,
	# each in selection order; the helper-only entry still runs last.
	assert [u["id"] for u in units] == [
		"generate-check",
		"tests/test_explicit.py", "tests/test_listed.py",
		"tests/test_named.py", "tests/test_changed.py",
		"tests/test_other.py", "tests/test_plain.py",
		"tests/test_helped.py",
	]
	direct = {u["id"] for u in units if u.get("direct_test") is True}
	assert direct == {"tests/test_explicit.py", "tests/test_listed.py", "tests/test_named.py", "tests/test_changed.py"}


def test_run_gate_marks_direct_test_timeout(tmp_path, monkeypatch, capsys):
	root = _repo(tmp_path, {f"tests/test_{n}.py": "def test_x():\n\tpass\n" for n in ("named", "other")})
	monkeypatch.setattr(gate, "run_units", lambda units, cwd, deadline, shards: [{**u, "status": "timeout", "rc": None, "tail": ""} for u in units])
	selection = {"changed_files": [], "affected_tests": [
		{"path": "tests/test_other.py", "reasons": ["stem_text"]},
		{"path": "tests/test_named.py", "reasons": ["naming"]},
	]}
	result = gate.run_gate(root, selection, None, 1, 1)
	assert result["status"] == "unverified"
	assert result["unverified"] == [
		{"item": "tests/test_named.py", "reason": "timeout"},
		{"item": "tests/test_named.py", "reason": "timeout_direct"},
		{"item": "tests/test_other.py", "reason": "timeout"},
	]
	assert result["timeout_direct"] == ["tests/test_named.py"]
	run_line = [line for line in capsys.readouterr().err.splitlines() if "PREPUSH_TEST_GATE phase=run " in line]
	assert len(run_line) == 1 and " unverified=2 " in run_line[0] and run_line[0].endswith(" timeout_direct=1")
	summary = gate.write_summary(result)
	assert "- Unverified: 2\n" in summary
	assert "- Direct tests timed out (this change is unverified): 1\n" in summary
	assert "- `tests/test_named.py`: timeout\n" in summary and "- `tests/test_named.py`: timeout_direct\n" in summary
	# Without a direct test the summary has no such line.
	plain = gate.run_gate(root, {"changed_files": [], "affected_tests": [{"path": "tests/test_other.py", "reasons": ["stem_text"]}]}, None, 1, 1)
	assert plain["timeout_direct"] == [] and "Direct tests timed out" not in gate.write_summary(plain)


def test_run_one_marks_a_unit_the_spent_budget_never_started(tmp_path):
	result = gate._run_one(["true"], tmp_path, time.monotonic() - 1)
	assert result["status"] == "timeout" and result["not_started"] is True
	assert "not_started" not in gate._run_one(["true"], tmp_path, time.monotonic() + 30)


def test_run_gate_reports_not_run_and_unfinished_ranks(tmp_path, monkeypatch, capsys):
	files = {f"tests/test_{n}.py": "def test_x():\n\tpass\n" for n in ("alpha", "beta", "zeta")}
	root = _repo(tmp_path, files)

	def fake_run_units(units, cwd, deadline, shards):
		# The first unit passes; the budget is spent before the others start.
		return [{**unit, **({"status": "pass", "rc": 0, "tail": ""} if index == 0 else gate._run_one(unit["argv"], cwd, time.monotonic() - 1))}
			for index, unit in enumerate(units)]

	monkeypatch.setattr(gate, "run_units", fake_run_units)
	selection = {"ranked": True, "affected_tests": [
		{"path": "tests/test_alpha.py", "reasons": ["stem_text"], "rank": 2},
		{"path": "tests/test_beta.py", "reasons": ["stem_text"], "rank": 2},
		{"path": "tests/test_zeta.py", "reasons": ["stem_text"], "rank": 1},
	]}
	result = gate.run_gate(root, selection, None, 2, 1)
	assert result["ran"] == ["tests/test_zeta.py"]
	assert result["not_run"] == 2 and result["unfinished_ranks"] == [2]
	assert result["status"] == "unverified"
	assert "PREPUSH_TEST_GATE phase=run outcome=unverified selected=3 ran=1 failures=0 inherited=0 unverified=2 not_run=2" in capsys.readouterr().err
	summary = gate.write_summary(result)
	assert "- Not started (budget spent): 2\n" in summary
	assert "- Ranks not finished: 2 (other selected tests)\n" in summary
	# Unranked: not_run is still written, unfinished_ranks is not.
	selection.pop("ranked")
	plain = gate.run_gate(root, selection, None, 2, 1)
	assert plain["not_run"] == 2 and "unfinished_ranks" not in plain
	assert "Ranks not finished" not in gate.write_summary(plain)


def _round_capture_docker(tmp_path: Path) -> Path:
	fake = tmp_path / "bin" / "docker"
	capture = tmp_path / "capture.round"
	fake.write_text(fake.read_text(encoding="utf-8").replace(
		'\tprintf \'{"schema"',
		'\tfor a in "$@"; do case "$a" in type=bind,src=*,dst=/inputs,readonly) d="${a#type=bind,src=}"; d="${d%,dst=/inputs,readonly}"; [ ! -f "$d/round_diff.txt" ] || cp "$d/round_diff.txt" "__CAP__" ;; esac; done\n\tprintf \'{"schema"',
	).replace("__CAP__", str(capture)), encoding="utf-8")
	return capture


def test_wrapper_passes_the_round_diff_file_to_the_module(tmp_path):
	worktree = _worktree(tmp_path)
	(worktree / "lib" / "a.py").write_text("X = 3\n", encoding="utf-8")
	_git(worktree, "add", "lib/a.py")
	(worktree / "tests" / "test_a.py").write_text("# lib/a.py\n# unstaged\n", encoding="utf-8")
	env, log = _wrapper_env(tmp_path)
	capture = _round_capture_docker(tmp_path)
	proc, out = _run_wrapper(tmp_path, worktree, MODULE_PATH, env)
	assert proc.returncode == 0, proc.stderr
	run_line = next(line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run "))
	assert "--diff-file /inputs/diff.txt --round-diff-file /inputs/round_diff.txt" in run_line
	assert gate.re.search(r"type=bind,src=\S+/inputs,dst=/inputs,readonly", run_line)
	text = capture.read_text(encoding="utf-8")
	# Staged and unstaged edits against HEAD; the committed X = 2 is the old side.
	assert "+++ b/lib/a.py" in text and "-X = 2" in text and "+X = 3" in text
	assert "+++ b/tests/test_a.py" in text and "+# unstaged" in text
	assert "reason=round_diff_file" not in proc.stderr
	assert json.loads((out / "result.json").read_text(encoding="utf-8"))["status"] == "pass"


def test_wrapper_leaves_the_round_diff_file_out_without_a_change_against_head(tmp_path):
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	capture = _round_capture_docker(tmp_path)
	proc, _ = _run_wrapper(tmp_path, worktree, MODULE_PATH, env)
	assert proc.returncode == 0, proc.stderr
	run_line = next(line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run "))
	assert "--diff-file /inputs/diff.txt" in run_line and "--round-diff-file" not in run_line
	assert not capture.exists()
	assert "reason=round_diff_file" not in proc.stderr


def test_wrapper_leaves_the_round_diff_file_out_for_a_module_without_the_option(tmp_path):
	worktree = _worktree(tmp_path)
	(worktree / "lib" / "a.py").write_text("X = 3\n", encoding="utf-8")
	env, log = _wrapper_env(tmp_path)
	old_module = tmp_path / "old_module" / "prepush_affected_tests.py"
	old_module.parent.mkdir()
	old_module.write_text(MODULE_PATH.read_text(encoding="utf-8").replace('"--round-diff-file"', '"--other-round-file"'), encoding="utf-8")
	proc, _ = _run_wrapper(tmp_path, worktree, old_module, env)
	assert proc.returncode == 0, proc.stderr
	assert "PREPUSH_TEST_GATE phase=wrapper outcome=warning reason=round_diff_file_unsupported" in proc.stderr
	run_line = next(line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run "))
	assert "--diff-file /inputs/diff.txt" in run_line and "--round-diff-file" not in run_line


def test_round_diff_data_file_hunks_never_rank_a_file(tmp_path, capsys):
	root, changed = _round_repo(tmp_path, {"tests/test_jobs.py": "# jobs\n" + ROUND_SETTLE_TEST})
	text = (
		"diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n"
		"--- a/.github/workflows/ci.yml\n"
		"+++ b/.github/workflows/ci.yml\n"
		"@@ -4 +4 @@ jobs:\n"
		"-  x: 1\n"
		"+  x: 2\n"
		"diff --git a/README.md b/README.md\n"
		"--- a/README.md\n"
		"+++ b/README.md\n"
		"@@ -9 +9 @@ Every change\n"
		"-old\n"
		"+new\n"
	)
	assert gate.changed_function_names(gate._round_code_hunks(text)) == set()
	capsys.readouterr()
	ranked = _main_select(tmp_path, root, "--changed-files-file", str(changed), "--round-diff-file", str(_round_diff(tmp_path, text + ROUND_DIFF_TEXT)))
	ranks = {e["path"]: e["rank"] for e in ranked["affected_tests"]}
	assert ranks["tests/test_zeta.py"] == 1 and ranks.get("tests/test_jobs.py", 2) == 2
	assert "phase=rank outcome=loaded function_names=1 " in capsys.readouterr().err


def test_round_diff_quoted_data_file_hunks_never_rank_a_file():
	# Git quotes paths with spaces or non-ASCII bytes; the suffix filter still applies.
	text = (
		'diff --git "a/docs/my note.md" "b/docs/my note.md"\n'
		'--- "a/docs/my note.md"\n'
		'+++ "b/docs/my note.md"\n'
		"@@ -9 +9 @@ Every change\n"
		"-old\n"
		"+new\n"
		'diff --git "a/docs/caf\\303\\251.yml" "b/docs/caf\\303\\251.yml"\n'
		'--- "a/docs/caf\\303\\251.yml"\n'
		"+++ /dev/null\n"
		"@@ -4 +0,0 @@ jobs:\n"
		"-  x: 1\n"
	)
	assert gate.changed_function_names(gate._round_code_hunks(text)) == set()
	assert gate.changed_function_names(gate._round_code_hunks(text + ROUND_DIFF_TEXT)) == {"place_bet"}


def test_round_diff_bare_header_ranks_an_untracked_test_first(tmp_path):
	root, changed = _round_repo(tmp_path, {"tests/test_new_case.py": ROUND_SETTLE_TEST},
		changed="M\tlib/engine.py\nA\ttests/test_new_case.py\n")
	ranked = _main_select(tmp_path, root, "--changed-files-file", str(changed),
		"--round-diff-file", str(_round_diff(tmp_path, ROUND_DIFF_TEXT + "+++ b/tests/test_new_case.py\n")))
	assert {e["path"]: e["rank"] for e in ranked["affected_tests"]}["tests/test_new_case.py"] == 0
	assert _test_unit_ids(root, ranked)[0] == "tests/test_new_case.py"


def test_wrapper_round_diff_lists_untracked_files_and_pins_prefixes(tmp_path):
	worktree = _worktree(tmp_path)
	_git(worktree, "config", "diff.noprefix", "true")
	(worktree / "lib" / "a.py").write_text("X = 3\n", encoding="utf-8")
	(worktree / "tests" / "test_new.py").write_text("# lib/a.py\n", encoding="utf-8")
	env, _log = _wrapper_env(tmp_path)
	capture = _round_capture_docker(tmp_path)
	proc, _ = _run_wrapper(tmp_path, worktree, MODULE_PATH, env)
	assert proc.returncode == 0, proc.stderr
	text = capture.read_text(encoding="utf-8")
	assert "--- a/lib/a.py\n+++ b/lib/a.py\n" in text
	assert text.endswith("+++ b/tests/test_new.py\n")
	assert "reason=round_diff_file" not in proc.stderr


# --- rule 6 on a changed large test file (issue #12238) ------------------------

BIG_PATH = "tests/test_big.py"
BIG_HEADER = "import os\n\n\n"
BIG_ENGINE_TEST = "\ndef test_uses_engine():\n\tassert 'engine.py'\n"
BIG_NEW_TEST = "\ndef test_new():\n\tassert True\n"


def _edit_case_3(text: str) -> str:
	edited = text.replace("def test_case_3():\n\tassert 3 == 3\n", "def test_case_3():\n\tassert 3 + 0 == 3\n")
	assert edited != text
	return edited


def _baseline_tree(tmp_path: Path, text: str, name: str = "baseline") -> Path:
	baseline = tmp_path / name
	(baseline / "tests").mkdir(parents=True)
	(baseline / BIG_PATH).write_text(text, encoding="utf-8")
	return baseline


def test_rule6_changed_large_file_keeps_added_edited_and_mentioning_tests(tmp_path, capsys):
	base = BIG_HEADER + _big_test_file(60) + BIG_ENGINE_TEST
	head = _edit_case_3(base) + BIG_NEW_TEST
	root = _repo(tmp_path, {"lib/engine.py": "", BIG_PATH: head})
	reader = gate._tree_base_reader(_baseline_tree(tmp_path, base))
	entry = _by_path(_select(root, f"M\t{BIG_PATH}", "M\tlib/engine.py", base_reader=reader))[BIG_PATH]
	assert entry["functions"] == ["test_case_3", "test_uses_engine", "test_new"]
	assert entry["subset"] == {"total": 62, "reason": "changed_test"}
	err = capsys.readouterr().err
	assert "PREPUSH_TEST_GATE phase=large_changed_test outcome=subset reason=subset kept=3 total=62" in err
	# Neither the path nor the content is logged.
	assert "test_big" not in err and "engine.py" not in err


def test_rule6_changed_large_file_keeps_users_of_an_edited_helper(tmp_path):
	helpers = "def _helper():\n\treturn {value}\n\n\ndef _wrapper():\n\treturn _helper() + 1\n\n\n"
	users = (
		"\nclass TestGroup:\n\tdef test_in_class(self):\n\t\tassert True\n"
		"\ndef test_direct():\n\tassert _helper()\n"
		"\ndef test_indirect():\n\tassert _wrapper()\n"
	)
	base = BIG_HEADER + helpers.format(value=1) + _big_test_file(60) + users
	head = BIG_HEADER + helpers.format(value=2) + _big_test_file(60) + users
	root = _repo(tmp_path, {BIG_PATH: head})
	reader = gate._tree_base_reader(_baseline_tree(tmp_path, base))
	entry = _by_path(_select(root, f"M\t{BIG_PATH}", base_reader=reader))[BIG_PATH]
	assert entry["functions"] == ["test_direct", "test_indirect"]
	# A changed member of a Test class keeps every test of that class.
	class_head = base.replace("class TestGroup:\n", "class TestGroup:\n\tlimit = 3\n\n")
	(root / BIG_PATH).write_text(class_head, encoding="utf-8")
	entry = _by_path(_select(root, f"M\t{BIG_PATH}", base_reader=reader))[BIG_PATH]
	assert entry["functions"] == ["TestGroup::test_in_class"]


AUTOUSE_BASE = BIG_HEADER + "import pytest\n\n\n@pytest.fixture(autouse=True)\ndef _setup():\n\treturn 1\n\n\n" + _big_test_file(60)
FALLBACK_BASE = BIG_HEADER + _big_test_file(60)
FALLBACK_CASES = {
	"module_level": (FALLBACK_BASE, _edit_case_3("import sys\n\n\n" + _big_test_file(60)), "M", "tree", "module_level"),
	"no_reader": (FALLBACK_BASE, _edit_case_3(FALLBACK_BASE), "M", None, "base_unreadable"),
	"reader_none": (FALLBACK_BASE, _edit_case_3(FALLBACK_BASE), "M", "none", "base_unreadable"),
	"unparsable_base": ("def (:\n", _edit_case_3(FALLBACK_BASE), "M", "tree", "base_unparsable"),
	"empty": (FALLBACK_BASE, FALLBACK_BASE.replace("\ndef test_case_5", "# a note\ndef test_case_5"), "M", "tree", "empty"),
	"autouse": (AUTOUSE_BASE, AUTOUSE_BASE.replace("\treturn 1\n", "\treturn 2\n", 1), "M", "tree", "autouse_fixture"),
	"duplicate_names": (FALLBACK_BASE, _edit_case_3(FALLBACK_BASE) + "\ndef test_case_1():\n\tassert True\n", "M", "tree", "duplicate_names"),
	"added_file": (FALLBACK_BASE, _edit_case_3(FALLBACK_BASE), "A", "tree", None),
}


@pytest.mark.parametrize("case", sorted(FALLBACK_CASES))
def test_rule6_changed_large_file_falls_back_to_whole_file(tmp_path, capsys, case):
	base, head, status, reader_kind, reason = FALLBACK_CASES[case]
	root = _repo(tmp_path, {BIG_PATH: head})
	reader = None
	if reader_kind == "tree":
		reader = gate._tree_base_reader(_baseline_tree(tmp_path, base))
	elif reader_kind == "none":
		reader = lambda _path: None  # noqa: E731
	entry = _by_path(_select(root, f"{status}\t{BIG_PATH}", base_reader=reader))[BIG_PATH]
	assert "functions" not in entry
	assert "subset" not in entry
	err = capsys.readouterr().err
	if reason is None:
		assert "phase=large_changed_test" not in err
	else:
		assert f"phase=large_changed_test outcome=whole_file reason={reason} kept=0" in err


def test_rule6_changed_file_under_limit_is_unchanged(tmp_path, capsys):
	base = BIG_HEADER + _big_test_file(10)
	root = _repo(tmp_path, {BIG_PATH: _edit_case_3(base)})
	reader = gate._tree_base_reader(_baseline_tree(tmp_path, base))
	with_reader = _select(root, f"M\t{BIG_PATH}", base_reader=reader)
	assert _by_path(with_reader)[BIG_PATH] == {"path": BIG_PATH, "reasons": ["changed_test"]}
	assert with_reader == _select(root, f"M\t{BIG_PATH}")
	assert "phase=large_changed_test" not in capsys.readouterr().err


def test_summary_and_result_name_subset_counts(tmp_path):
	base = BIG_HEADER + _big_test_file(60)
	root = _repo(tmp_path, {BIG_PATH: _edit_case_3(base) + BIG_NEW_TEST})
	reader = gate._tree_base_reader(_baseline_tree(tmp_path, base))
	selection = _select(root, f"M\t{BIG_PATH}", base_reader=reader)
	selection["static_checks"] = []
	result = gate.run_gate(root, selection, None, 5, 1)
	assert result["status"] == "pass", result
	assert result["subsets"] == [{"path": BIG_PATH, "run": 2, "total": 61, "reason": "changed_test"}]
	summary = gate.write_summary(result)
	subset_line = "- Ran as a subset: 1 test file(s) (the full files run in final CI)\n"
	section = f"\n### Ran as a subset\n\n- `{BIG_PATH}`: 2 of 61 test functions (changed test file)\n"
	assert subset_line in summary and section in summary
	without = {key: value for key, value in result.items() if key != "subsets"}
	assert gate.write_summary(without) == summary.replace(subset_line, "").replace(section, "")
	# A forged count (bool, str) is not reported.
	forged = {**without, "subsets": [{"path": BIG_PATH, "run": True, "total": "61", "reason": "changed_test"}]}
	assert gate.write_summary(forged) == gate.write_summary(without)
	# A whole-file run adds no `subsets` key.
	whole = gate.run_gate(root, _select(root, f"M\t{BIG_PATH}"), None, 5, 1)
	assert "subsets" not in whole


def _namespace(**fields) -> object:
	import argparse
	values = {"repo_root": ".", "base": None, "paths_file": None, "changed_files_file": None, "diff_file": None, "round_diff_file": None}
	values.update(fields)
	return argparse.Namespace(**values)


def test_selection_from_args_reads_merge_base_copy(tmp_path):
	base = BIG_HEADER + _big_test_file(60)
	head = _edit_case_3(base)
	changed = tmp_path / "changed.txt"
	changed.write_text(f"M\t{BIG_PATH}\n", encoding="utf-8")
	root = _repo(tmp_path, {BIG_PATH: head})
	baseline = _baseline_tree(tmp_path, base)
	tree_args = _namespace(repo_root=str(root), changed_files_file=str(changed), baseline_tree=str(baseline))
	assert _entry(gate._selection_from_args(tree_args), BIG_PATH)["functions"] == ["test_case_3"]
	# `select` has no --baseline-tree: the whole file runs.
	select_args = _namespace(repo_root=str(root), changed_files_file=str(changed))
	assert "functions" not in _entry(gate._selection_from_args(select_args), BIG_PATH)
	missing_args = _namespace(repo_root=str(root), changed_files_file=str(changed), baseline_tree=str(tmp_path / "absent"))
	assert "functions" not in _entry(gate._selection_from_args(missing_args), BIG_PATH)
	# `--base`: the merge-base copy comes from git.
	git_root = _repo(tmp_path, {BIG_PATH: base}, name="git_repo")
	first = _git(git_root, "rev-parse", "HEAD")
	_commit(git_root, {BIG_PATH: head})
	git_args = _namespace(repo_root=str(git_root), base=first)
	assert _entry(gate._selection_from_args(git_args), BIG_PATH)["functions"] == ["test_case_3"]


def test_base_readers_refuse_escapes(tmp_path):
	baseline = _baseline_tree(tmp_path, "x = 1\n")
	(tmp_path / "outside.py").write_text("secret = 1\n", encoding="utf-8")
	(baseline / "tests" / "link.py").symlink_to(tmp_path / "outside.py")
	(baseline / "tests" / "dir.py").mkdir()
	reader = gate._tree_base_reader(baseline)
	assert reader(BIG_PATH) == "x = 1\n"
	for path in ("../outside.py", "tests/../../outside.py", str(tmp_path / "outside.py"), "tests/link.py", "tests/dir.py", "tests/absent.py", ""):
		assert reader(path) is None, path
	root = _repo(tmp_path, {BIG_PATH: "y = 2\n"}, name="git_repo")
	head = _git(root, "rev-parse", "HEAD")
	assert gate._git_base_reader(root, head)(BIG_PATH) == "y = 2\n"
	assert gate._git_base_reader(root, head)("tests/absent.py") is None
	assert gate._git_base_reader(root, "HEAD")(BIG_PATH) is None
	assert gate._git_base_reader(root, head)("../x.py") is None


# --- review fixes for rule 6 on a changed large test file (issue #12238) -------

FAILING_NEW_TEST = "\ndef test_new():\n\tassert False\n"


def test_rule6_added_failing_test_is_caused_by_the_change(tmp_path):
	# An added test does not exist on the merge-base copy: the baseline re-run
	# must not name it, so its failure is the change's (not unverified or inherited).
	base = BIG_HEADER + _big_test_file(60)
	head = _edit_case_3(base) + FAILING_NEW_TEST
	root = _repo(tmp_path, {BIG_PATH: head})
	baseline = _baseline_tree(tmp_path, base)
	selection = _select(root, f"M\t{BIG_PATH}", base_reader=gate._tree_base_reader(baseline))
	entry = _by_path(selection)[BIG_PATH]
	assert entry["functions"] == ["test_case_3", "test_new"]
	assert entry["added_functions"] == ["test_new"]
	units, _ = gate.plan_units(root, selection)
	unit = next(u for u in units if u["id"] == BIG_PATH)
	assert unit["argv"][-2:] == [f"{BIG_PATH}::test_case_3", f"{BIG_PATH}::test_new"]
	assert unit["baseline_argv"] == [*unit["argv"][:-1]]
	selection["static_checks"] = []
	result = gate.run_gate(root, selection, baseline, 5, 1)
	assert result["status"] == "fail", result
	assert any("test_new" in name for failure in result["failures"] for name in failure["names"])
	# Only added tests: no baseline re-run, still the change's failure.
	only_added = base + FAILING_NEW_TEST
	(root / BIG_PATH).write_text(only_added, encoding="utf-8")
	selection = _select(root, f"M\t{BIG_PATH}", base_reader=gate._tree_base_reader(baseline))
	units, _ = gate.plan_units(root, selection)
	assert next(u for u in units if u["id"] == BIG_PATH)["baseline_skip"] is True
	selection["static_checks"] = []
	assert gate.run_gate(root, selection, baseline, 5, 1)["status"] == "fail"


def test_rule6_script_style_class_method_runs_whole_file(tmp_path):
	cls = "\nclass TestGroup:\n\tdef test_in_class(self):\n\t\tassert True\n"
	base = BIG_HEADER + _big_test_file(60) + cls
	head = base.replace("\t\tassert True\n", "\t\tassert 1\n")
	root = _repo(tmp_path, {BIG_PATH: head, ".github/workflows/ci.yml": f"run: python3 {BIG_PATH}\n"})
	selection = _select(root, f"M\t{BIG_PATH}", base_reader=gate._tree_base_reader(_baseline_tree(tmp_path, base)))
	assert _by_path(selection)[BIG_PATH]["functions"] == ["TestGroup::test_in_class"]
	units, _ = gate.plan_units(root, selection)
	unit = next(u for u in units if u["id"] == BIG_PATH)
	assert unit["argv"] == ["python3", BIG_PATH]
	assert "subset" not in unit and "baseline_argv" not in unit


def test_rule6_changed_large_file_follows_subclasses_and_fixture_aliases(tmp_path):
	classes = (
		"\nclass TestBase:\n\tlimit = {value}\n\n\tdef test_base(self):\n\t\tassert True\n"
		"\nclass TestChild(TestBase):\n\tdef test_child(self):\n\t\tassert True\n"
	)
	base = BIG_HEADER + _big_test_file(60) + classes.format(value=1)
	head = BIG_HEADER + _big_test_file(60) + classes.format(value=2)
	root = _repo(tmp_path, {BIG_PATH: head})
	reader = gate._tree_base_reader(_baseline_tree(tmp_path, base))
	# pytest also runs `TestChild::test_base` (inherited) with the child's
	# attributes; the model cannot list it, so the whole file runs.
	entry = _by_path(_select(root, f"M\t{BIG_PATH}", base_reader=reader))[BIG_PATH]
	assert "functions" not in entry
	# An edit to a base method body only: the same inherited node, whole file.
	body_head = base.replace("\tdef test_base(self):\n\t\tassert True\n", "\tdef test_base(self):\n\t\tassert 1\n")
	assert body_head != base
	(root / BIG_PATH).write_text(body_head, encoding="utf-8")
	entry = _by_path(_select(root, f"M\t{BIG_PATH}", base_reader=reader))[BIG_PATH]
	assert "functions" not in entry
	# An edit to the child only keeps the child's own tests.
	child_head = base.replace("\tdef test_child(self):\n\t\tassert True\n", "\tdef test_child(self):\n\t\tassert 1\n")
	assert child_head != base
	(root / BIG_PATH).write_text(child_head, encoding="utf-8")
	entry = _by_path(_select(root, f"M\t{BIG_PATH}", base_reader=reader))[BIG_PATH]
	assert entry["functions"] == ["TestChild::test_child"]
	# An edit to the child's frame only: pytest runs the inherited
	# `TestChild::test_base` with the edited frame, so the whole file runs.
	frame_head = base.replace("class TestChild(TestBase):\n", "class TestChild(TestBase):\n\tlimit = 5\n\n")
	assert frame_head != base
	(root / BIG_PATH).write_text(frame_head, encoding="utf-8")
	entry = _by_path(_select(root, f"M\t{BIG_PATH}", base_reader=reader))[BIG_PATH]
	assert "functions" not in entry
	# The same through a mixin not named Test* that defines test methods.
	mixin = "\nclass SharedChecks:\n\tdef test_shared(self):\n\t\tassert True\n\nclass TestMixed(SharedChecks):\n\tlimit = {value}\n\n\tdef test_own(self):\n\t\tassert True\n"
	mixin_base = BIG_HEADER + _big_test_file(60) + mixin.format(value=1)
	mixin_head = BIG_HEADER + _big_test_file(60) + mixin.format(value=2)
	mixin_root = _repo(tmp_path, {BIG_PATH: mixin_head}, name="mixin_repo")
	mixin_reader = gate._tree_base_reader(_baseline_tree(tmp_path, mixin_base, "mixin_base"))
	entry = _by_path(_select(mixin_root, f"M\t{BIG_PATH}", base_reader=mixin_reader))[BIG_PATH]
	assert "functions" not in entry
	# The same through a helper class between the two (`TestChild(Middle)`,
	# `Middle(TestBase)`): the inherited `TestChild::test_base` runs too.
	chain = (
		"\nclass TestBase:\n\tdef test_base(self):\n\t\tassert True\n"
		"\nclass Middle(TestBase):\n\tpass\n"
		"\nclass TestChild(Middle):\n\tlimit = {value}\n\n\tdef test_child(self):\n\t\tassert True\n"
	)
	chain_root = _repo(tmp_path, {BIG_PATH: BIG_HEADER + _big_test_file(60) + chain.format(value=2)}, name="chain_repo")
	chain_reader = gate._tree_base_reader(_baseline_tree(tmp_path, BIG_HEADER + _big_test_file(60) + chain.format(value=1), "chain_base"))
	entry = _by_path(_select(chain_root, f"M\t{BIG_PATH}", base_reader=chain_reader))[BIG_PATH]
	assert "functions" not in entry
	fixture = "import pytest\n\n\n@pytest.fixture(name=\"client\")\ndef _make_client():\n\treturn {value}\n\n\n"
	users = "\ndef test_uses_client(client):\n\tassert client\n"
	base = BIG_HEADER + fixture.format(value=1) + _big_test_file(60) + users
	head = BIG_HEADER + fixture.format(value=2) + _big_test_file(60) + users
	root = _repo(tmp_path, {BIG_PATH: head}, name="alias_repo")
	entry = _by_path(_select(root, f"M\t{BIG_PATH}", base_reader=gate._tree_base_reader(_baseline_tree(tmp_path, base, "alias_base"))))[BIG_PATH]
	assert entry["functions"] == ["test_uses_client"]


def test_rule6_changed_unmodelled_test_class_runs_whole_file(tmp_path, capsys):
	cls = "\nclass GroupTests(unittest.TestCase):\n\tdef test_method(self):\n\t\tassert True\n"
	base = BIG_HEADER + "import unittest\n\n\n" + _big_test_file(60) + cls
	head = _edit_case_3(base).replace("\t\tassert True\n", "\t\tassert 1\n")
	root = _repo(tmp_path, {BIG_PATH: head})
	entry = _by_path(_select(root, f"M\t{BIG_PATH}", base_reader=gate._tree_base_reader(_baseline_tree(tmp_path, base))))[BIG_PATH]
	assert "functions" not in entry
	assert "reason=unsupported_class" in capsys.readouterr().err
	# Unchanged, but one of its tests names a changed file: whole file too.
	cls = "\nclass GroupTests(unittest.TestCase):\n\tdef test_method(self):\n\t\tassert 'engine.py'\n"
	base = BIG_HEADER + "import unittest\n\n\n" + _big_test_file(60) + cls
	root = _repo(tmp_path, {"lib/engine.py": "", BIG_PATH: _edit_case_3(base)}, name="needle_repo")
	reader = gate._tree_base_reader(_baseline_tree(tmp_path, base, "needle_base"))
	entry = _by_path(_select(root, f"M\t{BIG_PATH}", "M\tlib/engine.py", base_reader=reader))[BIG_PATH]
	assert "functions" not in entry
	assert "reason=unsupported_class" in capsys.readouterr().err


def test_subsets_list_only_units_that_ran(tmp_path):
	base = BIG_HEADER + _big_test_file(60)
	root = _repo(tmp_path, {BIG_PATH: _edit_case_3(base)})
	selection = _select(root, f"M\t{BIG_PATH}", base_reader=gate._tree_base_reader(_baseline_tree(tmp_path, base)))
	selection["static_checks"] = []
	# A budget already spent: the unit never starts and is not reported as run.
	result = gate.run_gate(root, selection, None, 5, 1, budget_start=time.monotonic() - 3600)
	assert result["status"] == "unverified", result
	assert "subsets" not in result


# ---------------------------------------------------------------------------
# Issue #12219 (carried over from #11821): git calls are bounded by the hard
# end, and the wrapper prints the container log tail when the container fails.
# ---------------------------------------------------------------------------

_RESULT_KEYS = {"schema", "status", "ran", "failures", "inherited", "unverified", "changed_assertions", "selected", "elapsed_secs", "not_run", "timeout_direct"}


def test_git_call_that_hangs_ends_the_run_unverified_at_the_hard_end(tmp_path, monkeypatch, capsys):
	repo = _plain_tree(tmp_path / "repo", {"lib/a.py": "X = 1\n", "tests/test_a.py": "# lib/a.py\n"})
	changed = tmp_path / "changed.txt"
	changed.write_text("M\tlib/a.py\n", encoding="utf-8")
	# No fake git script under tmp_path: the test must pass when temp directories are mounted noexec (#12431).
	real_run = gate.subprocess.run

	def hanging_git_run(*args, **kwargs):
		cmd = args[0] if args else kwargs.get("args")
		if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "git" and "timeout" in kwargs:
			time.sleep(min(0.2, max(kwargs["timeout"] or 0, 0)))
			raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
		return real_run(*args, **kwargs)

	monkeypatch.setattr(gate.subprocess, "run", hanging_git_run)
	monkeypatch.setattr(gate, "RESULT_WRITE_MARGIN_SECS", 1)
	monkeypatch.setenv(gate.WALL_END_ENV, str(int(time.time()) + 4))
	out = tmp_path / "result.json"
	summary = tmp_path / "summary.md"
	start = time.monotonic()
	rc = gate.main(["run", "--repo-root", str(repo), "--changed-files-file", str(changed), "--out", str(out), "--summary", str(summary)])
	elapsed = time.monotonic() - start
	assert rc == 0
	assert elapsed < 12, elapsed
	assert out.is_file() and summary.is_file()
	result = json.loads(out.read_text(encoding="utf-8"))
	assert result["status"] == "unverified"
	assert {"item": "git", "reason": "hard_end_reached"} in result["unverified"]
	assert set(result) == _RESULT_KEYS
	assert "phase=run outcome=unverified reason=hard_end_reached stage=git" in capsys.readouterr().err
	# The deadline never outlives the run.
	assert gate._GIT_HARD_END is None


def test_git_has_no_timeout_outside_a_run_hard_end(tmp_path, monkeypatch):
	assert gate._GIT_HARD_END is None
	seen: list[dict] = []
	real_run = gate.subprocess.run

	def recording_run(*args, **kwargs):
		seen.append(dict(kwargs))
		return real_run(*args, **kwargs)

	monkeypatch.setattr(gate.subprocess, "run", recording_run)
	gate._git(tmp_path, "--version")
	assert seen and "timeout" not in seen[0]
	monkeypatch.setattr(gate.subprocess, "run", real_run)
	# A normal run is unchanged: no hard_end_reached entry, today's keys.
	repo = _plain_tree(tmp_path / "repo", {"tests/test_ok.sh": "#!/usr/bin/env bash\ntrue\n"})
	changed = tmp_path / "changed.txt"
	changed.write_text("M\ttests/test_ok.sh\n", encoding="utf-8")
	out = tmp_path / "result.json"
	assert gate.main(["run", "--repo-root", str(repo), "--changed-files-file", str(changed), "--out", str(out)]) == 0
	result = json.loads(out.read_text(encoding="utf-8"))
	assert result["status"] == "pass", result
	assert "tests/test_ok.sh" in result["ran"]
	assert all(entry.get("reason") != "hard_end_reached" for entry in result["unverified"])
	assert set(result) == _RESULT_KEYS
	assert gate._GIT_HARD_END is None


def test_hard_end_checkpoints_in_plan_units_and_assertion_diff(tmp_path, monkeypatch):
	head = _plain_tree(tmp_path / "head", {"tests/test_case.sh": "exit 1\n"})
	base = _plain_tree(tmp_path / "base", {"tests/test_case.sh": "exit 0\n"})
	selection = {"affected_tests": [{"path": "tests/test_case.sh", "reasons": ["changed_test"]}], "changed_files": ["tests/test_case.sh"]}
	monkeypatch.setattr(gate, "_GIT_HARD_END", time.monotonic() - 1)
	with pytest.raises(gate.HardEndReached) as planned:
		gate.plan_units(head, selection)
	assert planned.value.stage == "plan_units"
	with pytest.raises(gate.HardEndReached) as diffed:
		gate.assertion_diff(head, base, ["tests/test_case.sh"])
	assert diffed.value.stage == "assertion_diff"
	with pytest.raises(gate.HardEndReached) as gitted:
		gate._git(head, "--version")
	assert gitted.value.stage == "git"
	monkeypatch.setattr(gate, "_GIT_HARD_END", None)

	# A hard end inside assertion_diff keeps the failures the change caused.
	def fake_run_units(units, cwd, deadline, shards):
		on_head = Path(cwd).resolve() == head.resolve()
		return [{**unit, "status": "fail" if on_head else "pass", "rc": 1 if on_head else 0, "tail": ""} for unit in units]

	def hard_end_diff(repo, baseline, changed):
		raise gate.HardEndReached("assertion_diff")

	monkeypatch.setattr(gate, "run_units", fake_run_units)
	monkeypatch.setattr(gate, "assertion_diff", hard_end_diff)
	result = gate.run_gate(head, selection, base, 1, 1)
	assert result["status"] == "fail"
	assert [f["test"] for f in result["failures"]] == ["tests/test_case.sh"]
	assert {"item": "assertion_diff", "reason": "hard_end_reached"} in result["unverified"]
	assert result["changed_assertions"] == []


def _noisy_container_lines() -> list[str]:
	return [f"line {n}" for n in range(1, 57)] + [
		"::error::forged", "\x1b[31mred\x1b[0m", "token ghp_" + "A" * 36, "y" * 500]


def test_wrapper_prints_a_cleaned_bounded_container_log_tail_on_non_zero_exit(tmp_path):
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	noise = tmp_path / "noise.txt"
	noise.write_text("\n".join(_noisy_container_lines()) + "\n", encoding="utf-8")
	fake = tmp_path / "bin" / "docker"
	fake.write_text(fake.read_text(encoding="utf-8").replace('\nfi\nexit 0\n', f'\n\tcat "{noise}"\n\texit 1\nfi\nexit 0\n'), encoding="utf-8")
	proc, out = _run_wrapper(tmp_path, worktree, MODULE_PATH, env)
	assert proc.returncode == 0
	lines = proc.stderr.splitlines()
	tail = [line for line in lines if "phase=container_log" in line]
	assert tail[0] == "PREPUSH_TEST_GATE phase=container_log rc=1 lines=40 total=60", tail[:2]
	texts = [line for line in tail if " text=" in line]
	assert len(texts) == 40 and len(tail) == 41
	assert all(line.startswith("PREPUSH_TEST_GATE phase=container_log rc=1 ") for line in tail)
	assert not any(line.startswith("::") for line in lines)
	assert "\x1b" not in proc.stderr
	assert "ghp_" + "A" * 36 not in proc.stderr and "[redacted]" in proc.stderr
	assert all(len(line.split(" text=", 1)[1]) <= 200 for line in texts)
	assert texts[0].endswith("text=line_21") and texts[-1].endswith("y" * 50)
	result = json.loads((out / "result.json").read_text(encoding="utf-8"))
	assert result["status"] == "unverified" and result["reason"] == "container_rc_1"


def test_wrapper_prints_no_container_log_tail_on_zero_exit(tmp_path):
	worktree = _worktree(tmp_path)
	env, log = _wrapper_env(tmp_path)
	proc, out = _run_wrapper(tmp_path, worktree, MODULE_PATH, env)
	assert proc.returncode == 0, proc.stderr
	assert "phase=container_log" not in proc.stderr
	assert json.loads((out / "result.json").read_text(encoding="utf-8"))["status"] == "pass"


# --- killed containers: inspect, one retry, cleanup (issue #12882) ------------------

KILL_DOCKER = r'''#!/usr/bin/env bash
printf '%s\n' "$*" >> "__LOG__"
case "$1" in
	run)
		n=$(( $(cat "__LOG__.runs" 2>/dev/null || echo 0) + 1 ))
		echo "$n" > "__LOG__.runs"
		results=""
		for arg in "$@"; do
			case "$arg" in
				type=bind,src=*,dst=/results) results="${arg#type=bind,src=}"; results="${results%,dst=/results}" ;;
			esac
		done
		[ -z "__SLEEP__" ] || { : > "__LOG__.started"; exec sleep __SLEEP__; }
		if [ "$n" -le __KILLS__ ]; then
			echo "Killed"
			exit __RC__
		fi
		printf '{"schema": "prepush_test_gate.v1", "status": "pass", "ran": ["x"]}\n' > "$results/result.json"
		printf '## Pre-push test gate\n' > "$results/summary.md"
		;;
	inspect) printf '%s\n' "__STATE__" ;;
esac
exit 0
'''


def _kill_env(tmp_path: Path, kills: int = 99, rc: int = 137, state: str = "false 137", sleep: str = "") -> tuple[dict[str, str], Path]:
	env, log = _wrapper_env(tmp_path)
	fake = tmp_path / "bin" / "docker"
	fake.write_text(KILL_DOCKER.replace("__LOG__", str(log)).replace("__KILLS__", str(kills)).replace("__RC__", str(rc))
		.replace("__STATE__", state).replace("__SLEEP__", sleep), encoding="utf-8")
	return env, log


def _fake_clock(bin_dir: Path, step: int) -> None:
	"""A `date` whose every call is <step> seconds after the previous one."""
	date = bin_dir / "date"
	date.unlink()
	counter = bin_dir.parent / "clock.count"
	date.write_text(f'''#!/bin/sh
n=$(( $(cat "{counter}" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "{counter}"
echo $(( 1800000000 + n * {step} ))
''', encoding="utf-8")
	date.chmod(0o755)


def _run_lines(log: Path) -> list[str]:
	return [line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("run ")]


def _run_wrapper_minutes(tmp_path: Path, worktree: Path, env: dict[str, str], minutes: str = "2", *extra: str):
	out = tmp_path / "out"
	base = _git(worktree, "rev-parse", "HEAD~1")
	proc = subprocess.run(["bash", str(WRAPPER), "--worktree", str(worktree), "--module", str(MODULE_PATH), "--image", "gate-image:test",
		"--base", base, "--out-dir", str(out), "--timeout-minutes", minutes, *extra], capture_output=True, text=True, env=env, timeout=120)
	return proc, out


@pytest.mark.parametrize("state, reason, oom", [
	("true 137", "container_oom", "true"),
	("false 137", "container_rc_137", "false"),
	("", "container_rc_137", "unknown"),
	("forged; rm -rf / 137", "container_rc_137", "unknown"),
])
def test_wrapper_reports_container_oom_from_docker_inspect(tmp_path, state, reason, oom):
	worktree = _worktree(tmp_path)
	env, log = _kill_env(tmp_path, state=state)
	proc, out = _run_wrapper_minutes(tmp_path, worktree, env)
	assert proc.returncode == 0, proc.stderr
	result = json.loads((out / "result.json").read_text(encoding="utf-8"))
	assert result["status"] == "unverified" and result["reason"] == reason
	exit_code = "137" if oom != "unknown" else "unknown"
	assert f"PREPUSH_TEST_GATE phase=wrapper outcome=container_state oom={oom} exit_code={exit_code} rc=137" in proc.stderr
	inspects = [line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("inspect ")]
	assert inspects and all("{{.State.OOMKilled}} {{.State.ExitCode}}" in line for line in inspects)


def test_wrapper_retries_a_killed_container_once_with_one_shard(tmp_path):
	worktree = _worktree(tmp_path)
	env, log = _kill_env(tmp_path, kills=1, state="true 137")
	# The first call takes 60 s of its 420 s wall (3 * 60 + 240).
	_fake_clock(tmp_path / "bin", 60)
	proc, out = _run_wrapper_minutes(tmp_path, worktree, env, "3", "--shards", "4")
	assert proc.returncode == 0, proc.stderr
	assert "PREPUSH_TEST_GATE phase=wrapper outcome=retry reason=container_oom shards=1" in proc.stderr
	runs = _run_lines(log)
	assert len(runs) == 2
	assert "--shards 4" in runs[0] and "--timeout-minutes 3" in runs[0]
	assert "--shards 1" in runs[1] and "--shards 4" not in runs[1]
	# The retry fits inside the first call's wall: (420 - 60 - 240) / 60 minutes.
	assert "--timeout-minutes 2 " in runs[1]
	walls = [int(m) for m in gate.re.findall(r"PREPUSH_TEST_GATE_WALL_END_EPOCH=([0-9]+)", "\n".join(runs))]
	assert walls == [1800000000 + 60 + 420, 1800000000 + 180 + 360]
	for flag in ("--network none", "--read-only", "--cap-drop ALL", "--memory 4g"):
		assert flag in runs[1]
	result = json.loads((out / "result.json").read_text(encoding="utf-8"))
	assert result["status"] == "pass"
	# A second kill stops: never a third run.
	(tmp_path / "again").mkdir()
	env, log = _kill_env(tmp_path / "again", kills=99, state="false 137")
	proc, out = _run_wrapper_minutes(tmp_path / "again", worktree, env, "3")
	assert len(_run_lines(log)) == 2 and proc.stderr.count("outcome=retry ") == 1
	assert json.loads((out / "result.json").read_text(encoding="utf-8"))["reason"] == "container_rc_137"


@pytest.mark.parametrize("rc", [1, 124, 139])
def test_wrapper_does_not_retry_other_exit_codes(tmp_path, rc):
	worktree = _worktree(tmp_path)
	env, log = _kill_env(tmp_path, rc=rc, state=f"false {rc}")
	proc, out = _run_wrapper_minutes(tmp_path, worktree, env)
	assert len(_run_lines(log)) == 1 and "outcome=retry" not in proc.stderr
	assert json.loads((out / "result.json").read_text(encoding="utf-8"))["reason"] == f"container_rc_{rc}"


def test_wrapper_skips_the_retry_without_time_left_or_a_clock(tmp_path):
	worktree = _worktree(tmp_path)
	# --timeout-minutes 1: after 200 s of the 300 s wall no module minute is left.
	env, log = _kill_env(tmp_path, state="true 137")
	_fake_clock(tmp_path / "bin", 200)
	proc, out = _run_wrapper_minutes(tmp_path, worktree, env, "1")
	assert len(_run_lines(log)) == 1
	assert "outcome=retry_skipped reason=container_oom detail=no_time" in proc.stderr
	assert json.loads((out / "result.json").read_text(encoding="utf-8"))["reason"] == "container_oom"
	(tmp_path / "clock").mkdir()
	env, log = _kill_env(tmp_path / "clock", state="false 137")
	(tmp_path / "clock" / "bin" / "date").unlink()
	(tmp_path / "clock" / "bin" / "date").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
	(tmp_path / "clock" / "bin" / "date").chmod(0o755)
	proc, out = _run_wrapper_minutes(tmp_path / "clock", worktree, env, "3")
	assert len(_run_lines(log)) == 1
	assert "outcome=retry_skipped reason=container_rc_137 detail=clock_unavailable" in proc.stderr


def test_wrapper_does_not_retry_a_surviving_container(tmp_path):
	worktree = _worktree(tmp_path)
	env, log = _kill_env(tmp_path, state="true 137")
	fake = tmp_path / "bin" / "docker"
	fake.write_text(fake.read_text(encoding="utf-8").replace('\tinspect)', '\tps) echo deadbeef ;;\n\tinspect)'), encoding="utf-8")
	proc, out = _run_wrapper_minutes(tmp_path, worktree, env, "3")
	assert len(_run_lines(log)) == 1 and "outcome=retry" not in proc.stderr
	assert json.loads((out / "result.json").read_text(encoding="utf-8"))["reason"] == "container_survived"


def _removals(log: Path) -> int:
	return sum(1 for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("rm -f prepush-gate-"))


def test_wrapper_removes_the_container_on_every_exit_path(tmp_path):
	worktree = _worktree(tmp_path)
	# Success and a failed run.
	for label, kills in (("ok", 0), ("fail", 99)):
		(tmp_path / label).mkdir()
		env, log = _kill_env(tmp_path / label, kills=kills, rc=1, state="false 1")
		proc, _out = _run_wrapper_minutes(tmp_path / label, worktree, env)
		assert proc.returncode == 0, proc.stderr
		assert _removals(log) >= 1, label
	# The wrapper's own timeout fired (a fake `timeout` that returns 124).
	(tmp_path / "timeout").mkdir()
	env, log = _kill_env(tmp_path / "timeout")
	fake_timeout = tmp_path / "timeout" / "bin" / "timeout"
	fake_timeout.unlink()
	# Only the container call times out; the bounded daemon reads run as usual.
	fake_timeout.write_text('#!/bin/sh\ncase " $* " in *" docker run "*) exit 124 ;; esac\n'
		'while [ "$#" -gt 0 ]; do case "$1" in -*) shift ;; *) shift; break ;; esac; done\nexec "$@"\n', encoding="utf-8")
	fake_timeout.chmod(0o755)
	proc, out = _run_wrapper_minutes(tmp_path / "timeout", worktree, env)
	assert _removals(log) >= 1
	assert json.loads((out / "result.json").read_text(encoding="utf-8"))["reason"] == "container_rc_124"
	# The wrapper stopped by its caller (SIGTERM) while the container runs.
	(tmp_path / "term").mkdir()
	env, log = _kill_env(tmp_path / "term", sleep="60")
	base = _git(worktree, "rev-parse", "HEAD~1")
	wrapper = subprocess.Popen(["bash", str(WRAPPER), "--worktree", str(worktree), "--module", str(MODULE_PATH), "--image", "gate-image:test",
		"--base", base, "--out-dir", str(tmp_path / "term" / "out"), "--timeout-minutes", "2"], env=env,
		stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	started = Path(str(log) + ".started")
	deadline = time.time() + 60
	while not started.exists() and time.time() < deadline and wrapper.poll() is None:
		time.sleep(0.1)
	assert started.exists()
	wrapper.send_signal(signal.SIGTERM)
	assert wrapper.wait(timeout=30) == 143
	assert _removals(log) >= 1


def test_hard_end_while_planning_the_baseline_target_rerun_keeps_collected_results(tmp_path, monkeypatch):
	files = {"tests/test_case.sh": "exit 1\n", "tests/test_green.sh": "exit 0\n"}
	head = _plain_tree(tmp_path / "head", files)
	base = _plain_tree(tmp_path / "base", {"tests/test_case.sh": "exit 0\n", "tests/test_green.sh": "exit 0\n"})
	selection = {"affected_tests": [{"path": "tests/test_case.sh", "reasons": ["changed_test"]}], "changed_files": []}

	# The head run uses the budget up: the hard end passes before the
	# done-check target's baseline re-run is planned.
	def fake_run_units(units, cwd, deadline, shards):
		on_head = Path(cwd).resolve() == head.resolve()
		if on_head:
			monkeypatch.setattr(gate, "_GIT_HARD_END", time.monotonic() - 1)
		out = []
		for unit in units:
			failing = on_head and unit.get("id") == "tests/test_case.sh"
			out.append({**unit, "status": "fail" if failing else "pass", "rc": 1 if failing else 0, "tail": ""})
		return out

	monkeypatch.setattr(gate, "run_units", fake_run_units)
	monkeypatch.setattr(gate, "assertion_diff", lambda repo, baseline, changed: [])
	try:
		result = gate.run_gate(head, selection, base, 1, 1, expect_baseline_fail=["tests/test_green.sh"])
	finally:
		monkeypatch.setattr(gate, "_GIT_HARD_END", None)
	assert result["status"] == "fail"
	assert [f["test"] for f in result["failures"]] == ["tests/test_case.sh"]
	assert {"item": "plan_units", "reason": "hard_end_reached"} in result["unverified"]
	assert result["acceptance"]["tests/test_green.sh"] == {"head": "pass", "base": "unverified"}


def test_hard_end_while_planning_the_baseline_target_rerun_keeps_absent_on_base(tmp_path, monkeypatch):
	head = _plain_tree(tmp_path / "head", {"tests/test_green.sh": "exit 0\n", "tests/test_new.sh": "exit 0\n"})
	base = _plain_tree(tmp_path / "base", {"tests/test_green.sh": "exit 0\n"})
	selection = {"affected_tests": [], "changed_files": []}

	def fake_run_units(units, cwd, deadline, shards):
		if Path(cwd).resolve() == head.resolve():
			monkeypatch.setattr(gate, "_GIT_HARD_END", time.monotonic() - 1)
		return [{**unit, "status": "pass", "rc": 0, "tail": ""} for unit in units]

	monkeypatch.setattr(gate, "run_units", fake_run_units)
	monkeypatch.setattr(gate, "assertion_diff", lambda repo, baseline, changed: [])
	try:
		result = gate.run_gate(head, selection, base, 1, 1, expect_baseline_fail=["tests/test_green.sh", "tests/test_new.sh"])
	finally:
		monkeypatch.setattr(gate, "_GIT_HARD_END", None)
	assert {"item": "plan_units", "reason": "hard_end_reached"} in result["unverified"]
	assert result["acceptance"]["tests/test_green.sh"] == {"head": "pass", "base": "unverified"}
	assert result["acceptance"]["tests/test_new.sh"] == {"head": "pass", "base": "not_run", "base_reason": "absent_on_base"}


# ---------------------------------------------------------------------------
# Issue #12199: static and registry checks first, inventory FAIL: lines
# ---------------------------------------------------------------------------

def _static_first_repo(tmp_path: Path, count: int = 3, name: str = "repo") -> Path:
	files = {f"tests/test_t{n:03d}.py": "def test_x():\n\tpass\n" for n in range(count)}
	files.update({
		"tests/inventory_parity.py": "print('ok')\n",
		"tests/test_helped.py": "def test_x():\n\tpass\n",
		"scripts/a.py": "x = 1\n",
		"scripts/b.sh": "true\n",
		"Makefile": "generate-check:\n\ttrue\n",
	})
	return _repo(tmp_path, files, name=name)


def _static_first_selection(count: int = 3) -> dict:
	tests = [{"path": f"tests/test_t{n:03d}.py", "reasons": ["stem_text"]} for n in range(count)]
	return {
		"changed_files": ["scripts/a.py", "scripts/b.sh"],
		"affected_tests": [
			*tests,
			{"path": "tests/test_helped.py", "reasons": ["helper:test_t000"]},
			{"path": gate.INVENTORY_GUARD, "reasons": ["registry:inventory_parity"]},
		],
		"registry_checks": [{"check": "generate-check", "argv": ["make", "generate-check"]}],
		"static_checks": [
			{"tool": "ruff", "argv": ["ruff", "check", "--select", "E,F", "--ignore", "E501", "scripts/a.py"], "files": ["scripts/a.py"]},
			{"tool": "shellcheck", "argv": ["shellcheck", "--severity=error", "scripts/b.sh"], "files": ["scripts/b.sh"]},
		],
	}


def _first_units_only(limit: int, fail_ids: tuple[str, ...] = ()):
	"""A run_units fake: the first `limit` units run, the spent budget never starts the rest."""
	def fake_run_units(units, cwd, deadline, shards):
		results = []
		for index, unit in enumerate(units):
			if index < limit:
				failed = unit["id"] in fail_ids
				results.append({**unit, "status": "fail" if failed else "pass", "rc": 1 if failed else 0, "tail": "", "truncated": False})
			else:
				results.append({**unit, **gate._run_one(unit["argv"], cwd, time.monotonic() - 1)})
		return results
	return fake_run_units


def test_plan_units_runs_static_then_registry_before_tests(tmp_path, monkeypatch):
	root = _static_first_repo(tmp_path)
	monkeypatch.setattr(gate.shutil, "which", lambda name: f"/usr/bin/{name}")
	units, unverified = gate.plan_units(root, _static_first_selection())
	assert [u["id"] for u in units] == [
		"ruff", "shellcheck", gate.INVENTORY_GUARD, "generate-check",
		"tests/test_t000.py", "tests/test_t001.py", "tests/test_t002.py", "tests/test_helped.py",
	]
	assert unverified == []
	assert [u["id"] for u in units if u.get("fail_line_compare")] == [gate.INVENTORY_GUARD]


def test_plan_units_override_runs_after_static_and_registry_checks(tmp_path, monkeypatch):
	root = _static_first_repo(tmp_path)
	monkeypatch.setattr(gate.shutil, "which", lambda name: f"/usr/bin/{name}")
	monkeypatch.setattr(gate, "_validate_override", lambda repo: "pytest {files}")
	units, _ = gate.plan_units(root, _static_first_selection())
	assert [u["id"] for u in units] == ["ruff", "shellcheck", "generate-check", "prepush_test_command"]
	assert gate.INVENTORY_GUARD in units[-1]["argv"][-1]


def test_short_budget_still_runs_ruff_shellcheck_and_inventory_parity(tmp_path, monkeypatch):
	root = _static_first_repo(tmp_path, count=200)
	monkeypatch.setattr(gate.shutil, "which", lambda name: f"/usr/bin/{name}")
	monkeypatch.setattr(gate, "run_units", _first_units_only(3))
	result = gate.run_gate(root, _static_first_selection(count=200), None, timeout_minutes=1, shards=1)
	assert result["ran"] == ["ruff", "shellcheck", gate.INVENTORY_GUARD]
	assert result["not_run"] == 202
	summary = gate.write_summary(result)
	assert "- `ruff`: passed\n" in summary
	assert "- `shellcheck`: passed\n" in summary
	assert f"- `{gate.INVENTORY_GUARD}`: passed\n" in summary
	assert "- `generate-check`: not finished (timed out or not started; budget spent)\n" in summary


def test_new_ruff_finding_is_caused_by_the_change_with_200_selected_tests(tmp_path, monkeypatch):
	root = _static_first_repo(tmp_path, count=200)
	baseline = _static_first_repo(tmp_path, count=200, name="baseline")
	monkeypatch.setattr(gate.shutil, "which", lambda name: f"/usr/bin/{name}")
	monkeypatch.setattr(gate, "run_units", _first_units_only(3, fail_ids=("ruff",)))

	def fake_findings(tool, files, cwd, deadline):
		if tool == "ruff" and Path(cwd).resolve() == root.resolve():
			return [("scripts/a.py", "E101", "Indentation contains mixed spaces and tabs")]
		return []

	monkeypatch.setattr(gate, "_static_findings", fake_findings)
	result = gate.run_gate(root, _static_first_selection(count=200), baseline, timeout_minutes=1, shards=1)
	assert result["status"] == "fail"
	assert [f["test"] for f in result["failures"]] == ["ruff"]
	assert "scripts/a.py: E101 Indentation contains mixed spaces and tabs" in result["failures"][0]["tail"]
	assert "- `ruff`: failed (caused by this change)\n" in gate.write_summary(result)


def _fake_inventory_trees(monkeypatch, root: Path, head_tail: str, base_tail: str) -> None:
	def fake_run_units(units, cwd, deadline, shards):
		tail = head_tail if Path(cwd).resolve() == root.resolve() else base_tail
		return [{**u, "status": "fail", "rc": 1, "truncated": False, "tail": tail, "full_names": None, "full_fail_lines": None} for u in units]

	monkeypatch.setattr(gate, "run_units", fake_run_units)


_INVENTORY_SELECTION = {"changed_files": [], "affected_tests": [{"path": "tests/inventory_parity.py", "reasons": ["registry:inventory_parity"]}]}
_OLD_README = "FAIL: README.md:{line}: stale reference to scripts/old.sh"


def test_inventory_parity_new_fail_line_is_caused_by_the_change(tmp_path, monkeypatch):
	root = _repo(tmp_path, {"tests/inventory_parity.py": ""})
	baseline = _repo(tmp_path, {"tests/inventory_parity.py": ""}, name="baseline")
	head = "\n".join([
		"FAIL: docs/INVENTORY.md: scripts section: missing scripts/new.sh",
		_OLD_README.format(line=10),
		"",
	])
	base = "\n".join([
		_OLD_README.format(line=7),
		"FAIL: docs/INVENTORY.md: tests section: missing tests/fixtures/selftest/node-hardhat-solidity/node_modules/x.js",
		"",
	])
	_fake_inventory_trees(monkeypatch, root, head, base)
	result = gate.run_gate(root, _INVENTORY_SELECTION, baseline, timeout_minutes=1, shards=1)
	assert result["status"] == "fail"
	assert [f["test"] for f in result["failures"]] == ["tests/inventory_parity.py"]
	assert result["failures"][0]["names"] == ["docs/INVENTORY.md: scripts section: missing scripts/new.sh"]
	assert result["inherited"] == []
	assert f"- `{gate.INVENTORY_GUARD}`: failed (caused by this change)\n" in gate.write_summary(result)


def test_inventory_parity_lines_on_both_trees_stay_inherited(tmp_path, monkeypatch):
	root = _repo(tmp_path, {"tests/inventory_parity.py": ""})
	baseline = _repo(tmp_path, {"tests/inventory_parity.py": ""}, name="baseline")
	_fake_inventory_trees(monkeypatch, root, _OLD_README.format(line=12) + "\n", _OLD_README.format(line=3) + "\n")
	result = gate.run_gate(root, _INVENTORY_SELECTION, baseline, timeout_minutes=1, shards=1)
	assert result["status"] == "pass"
	assert [i["test"] for i in result["inherited"]] == ["tests/inventory_parity.py"]


@pytest.mark.parametrize("head_tail", [
	pytest.param("Traceback (most recent call last):\nKeyError: 'x'\n", id="no_fail_line"),
	pytest.param("".join(f"FAIL: docs/INVENTORY.md: missing scripts/s{n}.sh\n" for n in range(250)), id="capped"),
])
def test_inventory_parity_unreadable_fail_lines_are_unverified(tmp_path, monkeypatch, head_tail):
	root = _repo(tmp_path, {"tests/inventory_parity.py": ""})
	baseline = _repo(tmp_path, {"tests/inventory_parity.py": ""}, name="baseline")
	_fake_inventory_trees(monkeypatch, root, head_tail, _OLD_README.format(line=3) + "\n")
	result = gate.run_gate(root, _INVENTORY_SELECTION, baseline, timeout_minutes=1, shards=1)
	assert result["status"] == "unverified"
	assert result["failures"] == [] and result["inherited"] == []
	assert [(u["item"], u["reason"]) for u in result["unverified"]] == [("tests/inventory_parity.py", "baseline_names_unreadable")]


def test_run_one_keeps_fail_lines_of_long_output(tmp_path):
	script = "for n in range(400):\n\tprint(f'FAIL: README.md:{n}: missing scripts/s{n}.sh')\nraise SystemExit(1)\n"
	long_run = gate._run_one([sys.executable, "-c", script], tmp_path, time.monotonic() + 30)
	assert long_run["truncated"] is True
	assert long_run["full_fail_lines"][0] == "FAIL: README.md:N: missing scripts/s0.sh"
	assert len(long_run["full_fail_lines"]) == gate.MAX_FAIL_LINES + 1
	assert gate._run_one([sys.executable, "-c", "print('FAIL: x')"], tmp_path, time.monotonic() + 30)["full_fail_lines"] is None
	assert gate._run_one(["true"], tmp_path, time.monotonic() - 1)["full_fail_lines"] is None


def test_summary_lists_each_static_and_registry_check():
	summary = gate.write_summary({
		"status": "fail",
		"ran": ["ruff", gate.INVENTORY_GUARD, "tests/test_plain.py", "generate-check"],
		"failures": [{"test": "ruff", "names": []}],
		"inherited": [{"test": "generate-check", "names": []}],
		"unverified": [
			{"item": "shellcheck", "reason": "timeout"},
			{"item": gate.SIZE_GUARD, "reason": "tool_unavailable\n::error::forged"},
		],
		"selected": 3,
	})
	section = summary.split("### Static and registry checks\n\n", 1)[1].split("\n\n", 1)[0]
	assert section.splitlines() == [
		"- `ruff`: failed (caused by this change)",
		"- `shellcheck`: not finished (timed out or not started; budget spent)",
		f"- `{gate.INVENTORY_GUARD}`: passed",
		f"- `{gate.SIZE_GUARD}`: unverified (tool_unavailable::error::forged)",
		"- `generate-check`: failed on the merge-base too (inherited)",
	]
	assert "test_plain" not in section
	assert not any(line.startswith("::") for line in summary.splitlines())
	# No static or registry check in the result: no section.
	assert "### Static and registry checks" not in gate.write_summary({"status": "pass", "ran": ["tests/test_plain.py"]})


def test_inventory_parity_absolute_root_lines_on_both_trees_stay_inherited(tmp_path, monkeypatch):
	root = _repo(tmp_path, {"tests/inventory_parity.py": ""})
	baseline = _repo(tmp_path, {"tests/inventory_parity.py": ""}, name="baseline")
	message = "/docs/INVENTORY.md:{line}: empty path entry\n"
	_fake_inventory_trees(monkeypatch, root, f"FAIL: {root}" + message.format(line=9), f"FAIL: {baseline.resolve()}" + message.format(line=4))
	result = gate.run_gate(root, _INVENTORY_SELECTION, baseline, timeout_minutes=1, shards=1)
	assert result["status"] == "pass"
	assert [i["test"] for i in result["inherited"]] == ["tests/inventory_parity.py"]


def test_inventory_parity_skips_node_modules_lines_of_the_baseline_copy(tmp_path, monkeypatch):
	root = _repo(tmp_path, {"tests/inventory_parity.py": ""})
	baseline = _repo(tmp_path, {"tests/inventory_parity.py": ""}, name="baseline")
	mounted = "".join(f"FAIL: docs/INVENTORY.md: tests section: missing tests/fixtures/p/node_modules/m{n}.js\n" for n in range(250))
	_fake_inventory_trees(monkeypatch, root, _OLD_README.format(line=5) + "\n", mounted + _OLD_README.format(line=2) + "\n")
	result = gate.run_gate(root, _INVENTORY_SELECTION, baseline, timeout_minutes=1, shards=1)
	assert result["status"] == "pass"
	assert [i["test"] for i in result["inherited"]] == ["tests/inventory_parity.py"]
	assert gate._fail_lines("FAIL: docs/INVENTORY.md: missing node_modules/x.js\nFAIL: README.md: stale\n") == ["FAIL: README.md: stale"]


def test_inventory_parity_baseline_with_only_node_modules_lines_blames_the_new_line(tmp_path, monkeypatch):
	# The #12185 shape: the `.git`-less merge-base copy prints only mounted
	# `node_modules` lines; a new line on the change's side is caused by it.
	root = _repo(tmp_path, {"tests/inventory_parity.py": ""})
	baseline = _repo(tmp_path, {"tests/inventory_parity.py": ""}, name="baseline")
	mounted = "FAIL: docs/INVENTORY.md: tests section: missing tests/fixtures/p/node_modules/m.js\n"
	_fake_inventory_trees(monkeypatch, root, "FAIL: docs/INVENTORY.md: scripts section: missing scripts/new.sh\n", mounted)
	result = gate.run_gate(root, _INVENTORY_SELECTION, baseline, timeout_minutes=1, shards=1)
	assert result["status"] == "fail"
	assert [f["test"] for f in result["failures"]] == ["tests/inventory_parity.py"]
	assert result["failures"][0]["names"] == ["docs/INVENTORY.md: scripts section: missing scripts/new.sh"]
	assert result["unverified"] == []


def test_inventory_parity_change_with_only_node_modules_lines_stays_inherited(tmp_path, monkeypatch):
	root = _repo(tmp_path, {"tests/inventory_parity.py": ""})
	baseline = _repo(tmp_path, {"tests/inventory_parity.py": ""}, name="baseline")
	mounted = "FAIL: docs/INVENTORY.md: tests section: missing tests/fixtures/p/node_modules/m.js\n"
	_fake_inventory_trees(monkeypatch, root, mounted, _OLD_README.format(line=3) + "\n")
	result = gate.run_gate(root, _INVENTORY_SELECTION, baseline, timeout_minutes=1, shards=1)
	assert result["status"] == "pass"
	assert [i["test"] for i in result["inherited"]] == ["tests/inventory_parity.py"]
	assert gate._run_one([sys.executable, "-c", "print('x' * 70000); print('FAIL: a/node_modules/b.js')"], tmp_path, time.monotonic() + 30)["full_fail_line_seen"] is True
