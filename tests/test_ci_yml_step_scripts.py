"""`ci.yml` step bodies moved into `scripts/ci_*.sh` (#11334).

`ci.yml` kept growing towards the 430,000-byte contract-test ceiling
(`scripts/ci_budget_watch.py`), so seven self-contained step bodies moved out
verbatim, following #11186: each step keeps its `name:`, `if:` and `env:` and
runs its script from the job's own checkout with a one-line `run:`. These
tests stop a later change from inlining a body again or dropping a condition.

#11952 moved part of three more bodies: the stubbed-gh case harness of
"Release CI gate tests (stubbed gh; both release workflows)" and the shard
judge loop shared by both orchestrate-poll test steps. Those steps keep the
lines that name their test modules inline (the wiring guard and the sharding
tests read them), so they are pinned by the partial-move tests at the end of
this file instead of `MOVED_STEPS`.

#12414 moved the sharding tails of seven more steps into scripts the steps
`source` after their inline module lists; `expanded_ci_text()` in
tests/review_autofix_step_scripts.py splices them back in for readers.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
CI = ROOT / ".github" / "workflows" / "ci.yml"

AGENTS_IF = (
	"(github.event_name == 'pull_request' && !(github.event.pull_request.head.repo.full_name == github.repository"
	" && github.base_ref == github.event.repository.default_branch"
	" && (startsWith(github.head_ref, 'orchestrator/project-') || startsWith(github.head_ref, 'auto/forward-merge-stable-'))))"
	" || (github.event_name == 'workflow_dispatch' && !inputs.runner_image)"
)
PREPARE_IF = (
	"(github.event_name == 'pull_request' && github.base_ref != 'stable')"
	" || (github.event_name == 'push' && startsWith(github.ref, 'refs/heads/orchestrator/project-'))"
	" || (github.event_name == 'workflow_dispatch' && env.CI_FINAL_PR_BASE_REF != 'stable')"
	# Issue #12798: push CI on main prepares the follow class only.
	" || (github.event_name == 'push' && github.ref == 'refs/heads/main')"
)
PREPARE_ENV = {
	"PR_BASE_SHA": "${{ github.event.pull_request.base.sha || env.CI_FINAL_PR_BASE_SHA }}",
	"PUSH_BEFORE_SHA": "${{ github.event.before }}",
	"PYTHONDONTWRITEBYTECODE": "1",
	"CLAUDE_LIVE_PREPARE_SCOPE": "${{ (github.event_name == 'push' && github.ref == 'refs/heads/main') && 'follow' || 'all' }}",
	# Issue #12798: the follow rule is active only where the hold switch is on.
	"CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED": "${{ vars.CLAUDE_LIVE_COPY_PREMERGE_HOLD_ENABLED || 'true' }}",
	"CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED": "${{ vars.CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED || 'true' }}",
}

# (job id, step name, script, expected if, expected env, fragments the script keeps)
MOVED_STEPS = [
	(
		"static-checks", "agents.md direct-edit check (CLAUDE.md §30)", "ci_agents_md_direct_edit_check.sh",
		AGENTS_IF,
		{"FINAL_CI_PR_NUMBER": "${{ github.event_name == 'workflow_dispatch' && inputs.pr_number || '' }}", "GH_TOKEN": "${{ github.token }}"},
		["^[1-9][0-9]*$", "CI_FINAL_MERGE_REF_LOCAL_MERGE", "scripts/check_agents_md_direct_edits.py"],
	),
	(
		"static-checks", "Actionlint — reusable workflows and consumer templates", "ci_actionlint_workflows.sh",
		None, None,
		["actionlint -shellcheck=", "files=(.github/workflows/*.yml workflow-templates/*.yml)"],
	),
	(
		"static-checks", "Python syntax check", "ci_python_syntax_check.sh",
		None, None,
		["python3 -m py_compile scripts/workflow_failure_heal.py", "py_compile tests/test_e2e_editor_smoke_canary.py"],
	),
	(
		"static-checks", "ShellCheck static analysis", "ci_shellcheck_scripts.sh",
		None, None,
		["Issue #6680", "shellcheck-py==0.10.0.1", "--severity=error", "scripts/*.sh .claude/hooks/*.sh workflow-templates/.claude/hooks/*.sh"],
	),
	(
		"tests-hooks-and-orchestrator", "Prepare template-only PR live copies for parity tests", "ci_prepare_template_live_copies.sh",
		PREPARE_IF, PREPARE_ENV,
		["since #7283", "git merge-base HEAD origin/main", "--keep-committed-security-paths"],
	),
	(
		"tests-system-python", "Prepare template-only PR live copies for system-Python tests", "ci_prepare_template_live_copies.sh",
		PREPARE_IF, PREPARE_ENV,
		["since #7283", "git merge-base HEAD origin/main", "--keep-committed-security-paths"],
	),
	(
		"tests-release-and-log-analysis", "AI label sync dry-run smoke", "ci_ai_label_sync_smoke.sh",
		None, {"GH_TOKEN": "${{ github.token }}"},
		["python3 - <<'PY'", "\nPY\n", "100-character limit", "sys.exit(1)", "\" \".join(str(error.get(\"label\""],
	),
]


def _step(job: str, name: str) -> dict:
	jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
	matches = [step for step in jobs[job]["steps"] if step.get("name") == name]
	assert len(matches) == 1, f"{job}: expected one step named {name!r}"
	return matches[0]


@pytest.mark.parametrize(("job", "name", "script", "expected_if", "expected_env", "fragments"), MOVED_STEPS, ids=[entry[1] for entry in MOVED_STEPS])
def test_moved_step_runs_its_script_and_keeps_its_conditions(job, name, script, expected_if, expected_env, fragments) -> None:
	step = _step(job, name)
	assert step["run"].strip() == f"bash scripts/{script}"
	assert step.get("if") == expected_if
	assert step.get("env") == expected_env
	assert set(step) <= {"name", "if", "env", "run"}


@pytest.mark.parametrize("script,fragments", sorted({(entry[2], tuple(entry[5])) for entry in MOVED_STEPS}))
def test_moved_script_is_executable_strict_and_complete(script, fragments) -> None:
	path = ROOT / "scripts" / script
	text = path.read_text(encoding="utf-8")
	assert os.access(path, os.X_OK), f"{script} is not executable"
	assert text.startswith("#!/usr/bin/env bash\n")
	# `bash <file>` does not inherit the step shell's -e.
	assert "\nset -euo pipefail\n" in text
	assert "#11334" in text.split("set -euo pipefail", 1)[0]
	# GitHub does not substitute expressions inside a script file.
	assert "${{" not in text
	for fragment in fragments:
		assert fragment in text, f"{script} lost {fragment!r}"


def test_both_prepare_steps_share_one_script() -> None:
	runs = {
		_step(job, name)["run"].strip()
		for job, name in (
			("tests-hooks-and-orchestrator", "Prepare template-only PR live copies for parity tests"),
			("tests-system-python", "Prepare template-only PR live copies for system-Python tests"),
		)
	}
	assert runs == {"bash scripts/ci_prepare_template_live_copies.sh"}


def test_label_smoke_contract_comment_stays_in_the_workflow() -> None:
	text = CI.read_text(encoding="utf-8")
	block = text.split("- name: AI label sync dry-run smoke\n", 1)[1].split("\n      - name:", 1)[0]
	assert "# Only label-contract defects fail this step" in block
	assert "run: bash scripts/ci_ai_label_sync_smoke.sh" in block


# --- #11952: partial moves ---------------------------------------------------

RELEASE_GATE_STEP_11952 = "Release CI gate tests (stubbed gh; both release workflows)"
RELEASE_GATE_SCRIPT_11952 = "ci_release_ci_gate_stub_cases.sh"
SHARD_JUDGE_SCRIPT_11952 = "ci_poll_shard_judge.sh"
SHARD_JUDGE_CALL_11952 = 'CI_POLL_SHARD_JUDGE_SHARDS="${shards}" bash scripts/ci_poll_shard_judge.sh'
# The twelve offload legs since #11659 (leg 31 replaced leg 18 in #12278); the
# test also rebuilds the expected `if:` from the step's own
# CI_POLL_OFFLOAD_LEGS so the two cannot drift apart.
OFFLOAD_LEGS_11952 = "1 2 4 6 9 13 16 19 22 23 27 31"
OFFLOAD_IF_11952 = " || ".join(f"strategy.job-index == {leg}" for leg in OFFLOAD_LEGS_11952.split())
# (job id, step name, expected if, expected env keys)
POLL_STEPS_11952 = [
	(
		"orchestrate-poll", "Orchestrate poll process unit tests", None,
		{"CI_POLL_TEST_SHARDS", "CI_POLL_TEST_GROUP_INDEX", "CI_POLL_TEST_GROUP_COUNT"},
	),
	(
		"tests-system-python", "Orchestrate poll process offloaded unit tests", OFFLOAD_IF_11952,
		{"CI_POLL_TEST_SHARDS", "CI_POLL_OFFLOAD_LEGS", "CI_POLL_OFFLOAD_SHARD_INDEX", "CI_POLL_OFFLOAD_PYTHON"},
	),
]
PARTIAL_SCRIPT_FRAGMENTS_11952 = {
	RELEASE_GATE_SCRIPT_11952: [
		"bash scripts/release_ci_gate.sh",
		"run_case success 0",
		"Require CI / lint success on the tested commit",
		"\nSTUB\n",
		"\nPY\n",
	],
	SHARD_JUDGE_SCRIPT_11952: [
		"orchestrate-poll failed-shard summary",
		"shard(s) failed.",
		"''|*[!0-9]*) shard_rc=1 ;;",
		"# --- shard judge (moved verbatim from ci.yml, #11952) ---\n",
	],
}


def _last_line(run: str) -> str:
	return [line for line in run.splitlines() if line.strip()][-1].strip()


def test_release_ci_gate_step_runs_its_stub_cases_script() -> None:
	step = _step("tests-hooks-and-orchestrator", RELEASE_GATE_STEP_11952)
	assert set(step) == {"name", "run"}
	run = step["run"]
	module = run.index("python3 tests/test_release_ci_gate.py")
	call = run.index(f"bash scripts/{RELEASE_GATE_SCRIPT_11952}")
	assert module < call
	assert _last_line(run) == f"bash scripts/{RELEASE_GATE_SCRIPT_11952}"
	assert "run_case()" not in run
	assert "release-gate-ignores-actions-ci (#6797" in run


@pytest.mark.parametrize(("job", "name", "expected_if", "env_keys"), POLL_STEPS_11952, ids=[entry[1] for entry in POLL_STEPS_11952])
def test_poll_steps_run_the_shared_shard_judge(job, name, expected_if, env_keys) -> None:
	step = _step(job, name)
	run = step["run"]
	assert _last_line(run) == SHARD_JUDGE_CALL_11952
	assert run.count(SHARD_JUDGE_CALL_11952) == 1
	assert "shard_failures=0" not in run
	assert run.index('wait "${shard_pid}"') < run.index(SHARD_JUDGE_CALL_11952)
	assert "python3 tests/test_orchestrate_poll_process.py" in run
	assert step.get("if") == expected_if
	if expected_if is not None:
		legs = str((step.get("env") or {}).get("CI_POLL_OFFLOAD_LEGS", "")).split()
		assert step["if"] == " || ".join(f"strategy.job-index == {leg}" for leg in legs)
		assert _step(job, "Setup Python 3.12 for offloaded orchestrate poll tests").get("if") == step["if"]
	assert set(step.get("env") or {}) == env_keys
	assert set(step) <= {"name", "if", "env", "run"}


@pytest.mark.parametrize("script", sorted(PARTIAL_SCRIPT_FRAGMENTS_11952))
def test_moved_partial_scripts_are_executable_and_strict(script) -> None:
	path = ROOT / "scripts" / script
	text = path.read_text(encoding="utf-8")
	assert os.access(path, os.X_OK), f"{script} is not executable"
	assert text.startswith("#!/usr/bin/env bash\n")
	assert "\nset -euo pipefail\n" in text
	assert "#11952" in text.split("set -euo pipefail", 1)[0]
	assert "${{" not in text
	for fragment in PARTIAL_SCRIPT_FRAGMENTS_11952[script]:
		assert fragment in text, f"{script} lost {fragment!r}"


@pytest.mark.parametrize("value", [None, "", "0", "abc", "-1", "2x"])
def test_shard_judge_fails_closed_without_a_valid_shard_count(value, tmp_path) -> None:
	env = {key: val for key, val in os.environ.items() if key != "CI_POLL_SHARD_JUDGE_SHARDS"}
	if value is not None:
		env["CI_POLL_SHARD_JUDGE_SHARDS"] = value
	result = subprocess.run(
		["bash", str(ROOT / "scripts" / SHARD_JUDGE_SCRIPT_11952)],
		cwd=tmp_path,
		env=env,
		capture_output=True,
		text=True,
		check=False,
		timeout=60,
	)
	assert result.returncode != 0
	assert "::error::CI_POLL_SHARD_JUDGE_SHARDS=" in result.stdout
	assert "failed-shard summary" not in result.stdout


@pytest.mark.parametrize("value", ["1", "+1", " 1 ", "01"])
def test_shard_judge_accepts_counts_the_callers_accept(value, tmp_path) -> None:
	# The callers' `[ "${shards}" -ge 1 ]` accepts these forms, so the judge must not reject them.
	env = dict(os.environ, CI_POLL_SHARD_JUDGE_SHARDS=value)
	result = subprocess.run(
		["bash", str(ROOT / "scripts" / SHARD_JUDGE_SCRIPT_11952)],
		cwd=tmp_path,
		env=env,
		capture_output=True,
		text=True,
		check=False,
		timeout=60,
	)
	assert "::error::CI_POLL_SHARD_JUDGE_SHARDS=" not in result.stdout
	# The judge reads absolute /tmp paths; a stale shard 0 file on the host could legitimately fail it.
	# Match the judge's own `[ -s ... ]` gate: only a non-empty file is read, so only that skips the check.
	stale_shard_11952 = Path("/tmp/poll_shard_0.txt")
	if not (stale_shard_11952.is_file() and stale_shard_11952.stat().st_size > 0):
		assert result.returncode == 0, result.stdout + result.stderr


# --- #12414: sourced tails ---------------------------------------------------
# Seven sharding steps keep `set -euo pipefail`, their comments, shard counts
# and module arrays inline (tests/test_ci_wires_every_test_file.py reads the
# module paths from the workflow text) and end with `source scripts/<x>.sh`,
# which holds the rest of the body verbatim after the #12414 marker. The heal
# step's body is the &heal_contract_driver_run anchor, so moved parts 2 and 3
# source the same script through their aliases.

import sys  # noqa: E402

sys.path.insert(0, str(ROOT / "tests"))
from review_autofix_step_scripts import (  # noqa: E402
	CI_STEP_SCRIPT_MARKER_12414,
	expand_ci_step_scripts,
	expanded_ci_text,
)

HEAL_PART_GUARD_12414 = (
	"!(needs.tests-main-delta.result == 'success' && needs.tests-main-delta.outputs.full_required == 'false'"
	" && !contains(needs.tests-main-delta.outputs.delta_owner_jobs, ',orchestrate-poll,'))"
)
PCM_INLINE_12414 = ["pcm_shards=4", "pcm_modules=("]
# (job id, step name, script, expected if, expected env keys, inline lines, tail lines that must not stay inline, script fragments)
SOURCED_TAILS_12414 = [
	(
		"tests-heal-plan-and-validation", "Workflow failure heal contract and driver tests", "ci_heal_contract_shards.sh",
		None, {"CI_HEAL_RUN_ALL_PARTS", "CI_HEAL_PART"},
		["heal_shards=4", 'heal_module="tests/test_workflow_failure_heal.py"', 'heal_all_modules=("${heal_module}" "${heal_other_modules[@]}")'],
		["rm -f /tmp/heal_collect.log", "heal_failed_shards=()"],
		['"/tmp/heal_shard_${shard}.rc"', 'heal_part="${CI_HEAL_PART:-}"', "CI_HEAL_RUN_ALL_PARTS:-false", "workflow failure heal modules shards failed"],
	),
	(
		"tests-system-python", "Validation self-test unit tests", "ci_validation_selftest_lanes.sh",
		"strategy.job-index == 25", set(),
		["vst_commands=(", "vst_lanes=4", "vst_lane0_path=tests/test_security_audit_workflow_contract.py"],
		["rm -f /tmp/validation_selftest_step_", "vst_failed=()", "CI_SUBTEST_HEARTBEAT"],
		["CI_SUBTEST_HEARTBEAT", "CI_SUBTEST_END subtest=", "trap 'kill \"${vst_heartbeat_pid}\"", "validation self-test modules failed"],
	),
	(
		"tests-promote-stall-and-review", "Promote cycle and blocked-verdict unit tests", "ci_promote_cycle_blocked_verdict_shards.sh",
		None, set(),
		["pc_shards=4", "pc_modules=("],
		["rm -f /tmp/promote_cycle_collect.log", "pc_failed=()"],
		['"/tmp/promote_cycle_shard_${pc_shard}.rc"', "promote-cycle step shards failed"],
	),
	(
		"tests-system-python", "Promote cycle unit tests (moved part 1)", "ci_promote_cycle_part1_shards.sh",
		"strategy.job-index == 28", set(), PCM_INLINE_12414,
		["rm -f /tmp/promote_cycle_part1_collect.log", "pcm_failed=()"],
		["/tmp/promote_cycle_part1_shard_", "promote-cycle part 1 step shards failed"],
	),
	(
		"tests-system-python", "Promote cycle unit tests (moved part 2)", "ci_promote_cycle_part2_shards.sh",
		"strategy.job-index == 15", set(), PCM_INLINE_12414,
		["rm -f /tmp/promote_cycle_part2_collect.log", "pcm_failed=()"],
		["/tmp/promote_cycle_part2_shard_", "promote-cycle part 2 step shards failed"],
	),
	(
		"tests-promote-stall-and-review", "Promote cycle unit tests (moved part 3)", "ci_promote_cycle_part3_shards.sh",
		None, set(), PCM_INLINE_12414,
		["rm -f /tmp/promote_cycle_part3_collect.log", "pcm_failed=()"],
		["/tmp/promote_cycle_part3_shard_", "promote-cycle part 3 step shards failed"],
	),
	(
		"tests-release-and-log-analysis", "Promote cycle unit tests (moved part 4)", "ci_promote_cycle_part4_shards.sh",
		None, set(), PCM_INLINE_12414,
		["rm -f /tmp/promote_cycle_part4_collect.log", "pcm_failed=()"],
		["/tmp/promote_cycle_part4_shard_", "promote-cycle part 4 step shards failed"],
	),
]
HEAL_ALIAS_STEPS_12414 = [
	("tests-heal-plan-and-validation", "Workflow failure heal contract and driver tests (moved part 3)", HEAL_PART_GUARD_12414, "3"),
	("tests-system-python", "Workflow failure heal contract and driver tests (moved part 2)", "strategy.job-index == 14", "2"),
]


@pytest.mark.parametrize(
	("job", "name", "script", "expected_if", "env_keys", "inline", "moved", "fragments"),
	SOURCED_TAILS_12414,
	ids=[entry[1] for entry in SOURCED_TAILS_12414],
)
def test_sourced_tail_step_keeps_its_module_list_inline(job, name, script, expected_if, env_keys, inline, moved, fragments) -> None:
	step = _step(job, name)
	run = step["run"]
	call = f"source scripts/{script}"
	assert _last_line(run) == call
	assert sum(1 for line in run.splitlines() if line.strip() == call) == 1
	assert run.splitlines()[0].strip() == "set -euo pipefail"
	for line in inline:
		assert any(raw.strip() == line for raw in run.splitlines()), f"{name}: {line!r} is no longer inline"
	for line in moved:
		assert line not in run, f"{name}: {line!r} is back inline"
	assert step.get("if") == expected_if
	assert set(step.get("env") or {}) == env_keys
	assert set(step) <= {"name", "if", "env", "run"}


@pytest.mark.parametrize(("job", "name", "expected_if", "part"), HEAL_ALIAS_STEPS_12414, ids=[entry[1] for entry in HEAL_ALIAS_STEPS_12414])
def test_heal_alias_steps_source_the_same_tail(job, name, expected_if, part) -> None:
	anchored = _step("tests-heal-plan-and-validation", "Workflow failure heal contract and driver tests")
	step = _step(job, name)
	assert step["run"] == anchored["run"]
	assert step.get("if") == expected_if
	assert step.get("env") == {"CI_HEAL_PART": part}
	text = CI.read_text(encoding="utf-8")
	assert "run: &heal_contract_driver_run |\n" in text
	assert text.count("run: *heal_contract_driver_run\n") == 2


@pytest.mark.parametrize(
	("script", "fragments"),
	[(entry[2], entry[7]) for entry in SOURCED_TAILS_12414],
	ids=[entry[2] for entry in SOURCED_TAILS_12414],
)
def test_sourced_tail_script_is_executable_strict_and_complete(script, fragments) -> None:
	path = ROOT / "scripts" / script
	text = path.read_text(encoding="utf-8")
	assert os.access(path, os.X_OK), f"{script} is not executable"
	assert text.startswith("#!/usr/bin/env bash\n")
	marker_line = CI_STEP_SCRIPT_MARKER_12414 + "\n"
	assert text.count(marker_line) == 1
	head = text.split(marker_line, 1)[0]
	assert "\nset -euo pipefail\n" in head
	# Sourced-only guard: run directly, the inline module arrays are unset.
	assert '[[ "${BASH_SOURCE[0]}" != "$0" ]] ||' in head
	assert "#12414" in head.split("set -euo pipefail", 1)[0]
	# GitHub does not substitute expressions inside a script file.
	assert "${{" not in text
	body = text.split(marker_line, 1)[1]
	for fragment in fragments:
		assert fragment in body, f"{script} lost {fragment!r}"


def test_expanded_ci_text_inlines_every_sourced_tail() -> None:
	expanded = expanded_ci_text()
	assert "source scripts/ci_" not in expanded
	assert "bash scripts/ci_poll_shard_judge.sh" in expanded
	jobs = yaml.safe_load(expanded)["jobs"]
	heal = [s for s in jobs["tests-heal-plan-and-validation"]["steps"] if s.get("name") == "Workflow failure heal contract and driver tests"]
	assert len(heal) == 1
	assert "heal_failed_shards=()" in heal[0]["run"]
	assert heal[0]["run"].index("heal_all_modules=(") < heal[0]["run"].index("rm -f /tmp/heal_collect.log")
	for job, name, script, *_ in SOURCED_TAILS_12414:
		step = [s for s in jobs[job]["steps"] if s.get("name") == name]
		assert len(step) == 1
		assert f"scripts/{script}" not in step[0]["run"]


def test_expand_ci_step_scripts_reindents_and_rejects_unmarked_scripts() -> None:
	text = "    run: |\n      set -euo pipefail\n      source scripts/ci_promote_cycle_part1_shards.sh\n"
	expanded = expand_ci_step_scripts(text)
	assert "\n      rm -f /tmp/promote_cycle_part1_collect.log" in expanded
	assert "\n        /tmp/promote_cycle_part1_shard_" in expanded
	# Other `source` forms in ci.yml stay as they are.
	other = "      bash -c 'source scripts/memory_helpers.sh && true'\n      source scripts/ci_x.sh || true\n"
	assert expand_ci_step_scripts(other) == other
	with pytest.raises(AssertionError):
		expand_ci_step_scripts("      source scripts/ci_poll_shard_judge.sh")


def test_prepare_steps_also_run_on_push_to_main_with_the_follow_scope() -> None:
	"""Issue #12798: push CI on main prepares only the follow class while a live-copy sync PR is pending."""
	for job, name in (
		("tests-hooks-and-orchestrator", "Prepare template-only PR live copies for parity tests"),
		("tests-system-python", "Prepare template-only PR live copies for system-Python tests"),
	):
		step = _step(job, name)
		condition = " ".join(step["if"].split())
		assert "(github.event_name == 'push' && github.ref == 'refs/heads/main')" in condition, name
		assert step["env"]["CLAUDE_LIVE_PREPARE_SCOPE"] == "${{ (github.event_name == 'push' && github.ref == 'refs/heads/main') && 'follow' || 'all' }}"
		assert step["env"]["CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED"] == "${{ vars.CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED || 'true' }}"


def test_prepare_script_follow_scope_runs_first_without_history() -> None:
	text = (ROOT / "scripts" / "ci_prepare_template_live_copies.sh").read_text(encoding="utf-8")
	follow = text.index('if [ "${CLAUDE_LIVE_PREPARE_SCOPE:-all}" = "follow" ]; then')
	branch = text[follow:text.index("\nfi\n", follow)]
	assert follow < text.index('before="${PR_BASE_SHA:-${PUSH_BEFORE_SHA}}"')
	assert "sync --dry-run --follow-class-only --before HEAD --after HEAD" in branch
	assert "exit 0" in branch
	assert "fetch" not in branch and "merge-base" not in branch
