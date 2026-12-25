#!/usr/bin/env python3
"""Engine label plumbing (plan Phase 6, decision D2).

`ai:engine-claude` is propagated for the separate role cutovers;
`ai:codex` wins when both are present. The orchestrator
applies the label from its `engine` input at creation, the poller copies the
tracking issue's label to every issue and PR it creates, implement copies the
issue's label to its PR, and scripts/claude_engine.py can read work-item labels
when a role supplies them.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
ORCHESTRATE = ROOT / ".github" / "workflows" / "orchestrate.yml"
POLLER = ROOT / "scripts" / "orchestrate_poll_process.sh"
IMPLEMENT = ROOT / ".github" / "workflows" / "implement.yml"


def _steps(path: Path, job: str) -> dict[str, dict]:
	workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
	return {step.get("name", ""): step for step in workflow["jobs"][job]["steps"]}


def test_label_is_in_the_contract_and_the_catalog() -> None:
	contract = json.loads((ROOT / ".github" / "ai" / "label_contract.v1.json").read_text(encoding="utf-8"))
	assert "ai:engine-claude" in contract["labels"]
	assert "ai:codex" in contract["labels"]
	assert "ai:engine-claude" not in contract.get("retired_labels", [])
	helpers = (ROOT / "scripts" / "label_helpers.sh").read_text(encoding="utf-8")
	assert helpers.count('["ai:engine-claude"]=') == 2


def test_orchestrate_input_is_declared_and_forwarded() -> None:
	workflow = yaml.safe_load(ORCHESTRATE.read_text(encoding="utf-8"))
	triggers = workflow.get("on", workflow.get(True))
	engine = triggers["workflow_call"]["inputs"]["engine"]
	assert engine["required"] is False and engine["default"] == ""
	for caller in (ROOT / ".github" / "workflows" / "internal-orchestrate.yml", ROOT / "workflow-templates" / "ai-orchestrate.yml"):
		data = yaml.safe_load(caller.read_text(encoding="utf-8"))
		on = data.get("on", data.get(True))
		assert on["workflow_dispatch"]["inputs"]["engine"]["default"] == "", caller.name
		assert data["jobs"]["orchestrate"]["with"]["engine"] == "${{ inputs.engine }}", caller.name


def _run_label_step(tmp_path: Path, engine: str) -> tuple[subprocess.CompletedProcess, str, list[str]]:
	step = _steps(ORCHESTRATE, "orchestrate")["Ensure orchestrator labels exist"]
	(tmp_path / "scripts").mkdir(exist_ok=True)
	calls = tmp_path / "calls.txt"
	(tmp_path / "scripts" / "label_helpers.sh").write_text(
		f'ensure_label_exists() {{ printf "%s\\n" "$1" >> "{calls}"; }}\n', encoding="utf-8"
	)
	github_env = tmp_path / "github_env"
	github_env.write_text("", encoding="utf-8")
	script = step["run"].replace("${{ github.repository }}", "o/r")
	env = dict(os.environ, ENGINE_INPUT=engine, GITHUB_ENV=str(github_env))
	result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, cwd=tmp_path, check=False)
	labels = calls.read_text(encoding="utf-8").split() if calls.exists() else []
	return result, github_env.read_text(encoding="utf-8"), labels


@pytest.mark.parametrize(
	"engine, label",
	[("", ""), ("claude", "ai:engine-claude"), (" Claude ", "ai:engine-claude"), ("codex", "ai:codex")],
)
def test_orchestrate_maps_the_engine_input_to_a_label(tmp_path: Path, engine: str, label: str) -> None:
	result, github_env, ensured = _run_label_step(tmp_path, engine)
	assert result.returncode == 0, result.stderr
	assert f"PROJECT_ENGINE_LABEL={label}\n" in github_env
	assert (label in ensured) is bool(label)
	assert "ai:orchestrator-tracking" in ensured


def test_orchestrate_rejects_an_unknown_engine(tmp_path: Path) -> None:
	result, github_env, _ = _run_label_step(tmp_path, "gpt")
	assert result.returncode == 1
	assert "engine must be empty, claude or codex" in result.stdout
	assert "PROJECT_ENGINE_LABEL" not in github_env


def test_orchestrate_rejects_invalid_engine_before_decomposition() -> None:
	steps = _steps(ORCHESTRATE, "orchestrate")
	assert list(steps).index("Log trigger context") < list(steps).index("Ensure orchestrator labels exist")
	script = steps["Log trigger context"]["run"].replace("${{ github.run_id }}", "1")
	for engine_value, accepted in (("gpt", False), (" Claude ", True), ("", True)):
		result = subprocess.run(
			["bash", "-c", script], capture_output=True, text=True, check=False,
			env=dict(os.environ, ENGINE_INPUT=engine_value, PROJECT_DESCRIPTION="test"),
		)
		assert (result.returncode == 0) is accepted
	assert list(steps).index("Log trigger context") < list(steps).index("Run Codex (decomposer)")


def test_orchestrate_applies_the_label_at_creation() -> None:
	steps = _steps(ORCHESTRATE, "orchestrate")
	tracking = steps["Create tracking issue"]["run"]
	assert 'tracking_create_args+=(--label "${PROJECT_ENGINE_LABEL}")' in tracking
	assert '"${tracking_create_args[@]}")"' in tracking
	children = steps["Create Wave 1 issues only"]["run"]
	assert 'child_create_args+=(--label "${PROJECT_ENGINE_LABEL}")' in children
	assert '"${child_create_args[@]}")"' in children


def test_every_poller_issue_and_pr_creation_inherits_the_label() -> None:
	text = POLLER.read_text(encoding="utf-8")
	lines = text.splitlines()
	creations = [
		i for i, line in enumerate(lines)
		if re.search(r"\bgh (issue|pr) create\b", line) and not line.lstrip().startswith("#")
	]
	assert len(creations) >= 15
	for i in creations:
		assert '"${_engine_label_args[@]}"' in lines[i], lines[i]
		assert lines[i - 1].strip().startswith("mapfile -t _engine_label_args < <(engine_label_create_args"), lines[i - 1]


def _helper() -> str:
	text = POLLER.read_text(encoding="utf-8")
	start = text.index("engine_label_create_args()\n{")
	end = text.index("\n}\n", start) + 3
	return text[start:end]


@pytest.mark.parametrize(
	"tracking, arg, expected",
	[
		('["ai:orchestrator-tracking","ai:engine-claude"]', None, ["--label", "ai:engine-claude"]),
		('["ai:engine-claude","ai:codex"]', None, ["--label", "ai:codex"]),
		("[]", None, []),
		("not json", None, []),
		("[]", '[{"name":"ai:engine-claude"}]', ["--label", "ai:engine-claude"]),
		('["ai:engine-claude"]', "[]", []),
	],
)
def test_the_poller_helper(tracking: str, arg: str | None, expected: list[str]) -> None:
	call = "engine_label_create_args" + (f" '{arg}'" if arg is not None else "")
	script = f"set -euo pipefail\n{_helper()}\nmapfile -t a < <({call})\nprintf '%s\\n' \"${{a[@]}}\"\n"
	result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=dict(os.environ, TRACKING_LABELS=tracking), check=True)
	assert [line for line in result.stdout.splitlines() if line] == expected


def test_the_poller_helper_tolerates_an_unset_tracking_label_list() -> None:
	script = f"set -euo pipefail\nunset TRACKING_LABELS\n{_helper()}\nmapfile -t a < <(engine_label_create_args)\necho \"n=${{#a[@]}}\"\n"
	result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
	assert result.stdout.strip() == "n=0"


def test_implement_copies_the_issue_label_to_its_pr() -> None:
	step = _steps(IMPLEMENT, "implement")["Create Pull Request"]["run"]
	assert '"ai:codex" elif index("ai:engine-claude") then "ai:engine-claude"' in step
	assert 'PR_CREATE_ARGS+=(--label "${PR_ENGINE_LABEL}")' in step
	assert step.index('PR_CREATE_ARGS+=(--label "${PR_ENGINE_LABEL}")') < step.index('gh pr create "${PR_CREATE_ARGS[@]}"')
	assert 'gh_retry gh pr edit "${EXISTING_PR}"' in step
	assert step.index('gh_retry gh pr edit "${EXISTING_PR}"') < step.index('echo "pr_url=${EXISTING_PR}" >> "$GITHUB_OUTPUT"')


def test_implement_plan_claude_dispatches_with_the_engine_input() -> None:
	for base in (ROOT / ".claude", ROOT / "workflow-templates" / ".claude"):
		text = (base / "commands" / "implement-plan-claude.md").read_text(encoding="utf-8")
		assert "-f engine=claude" in text
		assert "has no `engine` input yet" in text
		assert "role cutovers" in text
		assert "every role of this project on the Claude engine" not in text


# Issue #11690: a project whose tracking issue carries
# ai:comprehensive-test-pending gives its new issues and PRs ai:priority.
RELEASE_PRIORITY_CALL_RE = re.compile(
	r"mapfile -t _engine_label_args < <\(engine_label_create_args((?: [^;)]+)?); "
	r"release_priority_label_create_args((?: [^;)]+)?)\)"
)


def _release_helper() -> str:
	text = POLLER.read_text(encoding="utf-8")
	start = text.index("release_priority_label_create_args()\n{")
	end = text.index("\n}\n", start) + 3
	return text[start:end]


@pytest.mark.parametrize(
	"cache, tracking, arg, expected",
	[
		("declared", '["ai:orchestrator-tracking","ai:comprehensive-test-pending"]', None, ["--label", "ai:priority"]),
		("declared", '["ai:orchestrator-tracking","ai:engine-claude"]', None, []),
		("declared", "[]", '[{"name":"ai:comprehensive-test-pending"}]', ["--label", "ai:priority"]),
		("declared", "not json", None, []),
		("declared", '["ai:comprehensive-test-pending"]', "[]", []),
		("declared", "[]", '["ai:comprehensive-test-pending"]', ["--label", "ai:priority"]),
		("unset", '["ai:comprehensive-test-pending"]', None, []),
		("undeclared", '["ai:comprehensive-test-pending"]', None, []),
	],
)
def test_release_priority_label_helper(cache: str, tracking: str, arg: str | None, expected: list[str]) -> None:
	declaration = {
		"declared": "declare -gA _ENSURED_LABELS_CACHE=([ai:priority]=1)\n",
		"unset": "declare -gA _ENSURED_LABELS_CACHE=([ai:codex]=1)\n",
		"undeclared": "",
	}[cache]
	call = "release_priority_label_create_args" + (f" '{arg}'" if arg is not None else "")
	script = (f"set -euo pipefail\n{declaration}{_release_helper()}\nmapfile -t a < <({call})\n"
		"printf '%s\\n' \"${a[@]}\"\n")
	result = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
		env=dict(os.environ, TRACKING_LABELS=tracking), check=True)
	assert [line for line in result.stdout.splitlines() if line] == expected


def test_every_project_creation_inherits_release_priority() -> None:
	lines = POLLER.read_text(encoding="utf-8").splitlines()
	call_lines = [line.strip() for line in lines
		if line.strip().startswith("mapfile -t _engine_label_args < <(engine_label_create_args")]
	assert len(call_lines) >= 15
	project_lines = [line for line in call_lines if "engine_label_create_args '[]'" not in line]
	# Only the check-triage create (no project) keeps the bare engine label.
	assert len(call_lines) - len(project_lines) == 1
	reissue_arm = ' "${_reissue_release_priority_labels}"'
	for line in project_lines:
		match = RELEASE_PRIORITY_CALL_RE.fullmatch(line)
		assert match, line
		if match.group(2) == reissue_arm:
			continue
		assert match.group(1) == match.group(2), line
	# The close_and_reissue arm (reached by standalone recovery after the project
	# loop) gives the helper TRACKING_LABELS only for a wave item.
	assert sum(1 for line in project_lines if line.endswith(reissue_arm + ")")) == 1
	text = POLLER.read_text(encoding="utf-8")
	guard = text.index("local _reissue_release_priority_labels='[]'")
	assert 'if [ -n "${local_id}" ] && [ "${local_id}" != "null" ]; then\n        _reissue_release_priority_labels="${TRACKING_LABELS:-[]}"' in text[guard:guard + 400]


def test_release_priority_label_is_ensured_per_project() -> None:
	text = POLLER.read_text(encoding="utf-8")
	refresh = '  PROJECT_STATUS="$(jq -r \'.status\' "${STATE_FILE}")"\n  TRACKING_LABELS="$(get_issue_labels_json "${TRACKING_NUM}")"\n'
	assert text.count(refresh) == 1
	after = text[text.index(refresh) + len(refresh):][:1200]
	assert 'if has_label "${TRACKING_LABELS:-[]}" "ai:comprehensive-test-pending"; then' in after
	assert 'ensure_label_exists "ai:priority" || true' in after


# Issue #11962: Wave 1 issues of a release project (created by orchestrate.yml)
# also get ai:priority, and the poller backfills it on issues created without it.
WAVE1_STEP = "Create Wave 1 issues only"


def test_orchestrate_wave1_step_receives_tracking_labels() -> None:
	step = _steps(ORCHESTRATE, "orchestrate")[WAVE1_STEP]
	assert step["env"]["TRACKING_LABELS_INPUT"] == "${{ inputs.tracking_labels }}"
	run = step["run"]
	assert "source scripts/label_helpers.sh" in run
	assert 'type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }' in run
	engine = run.index('child_create_args+=(--label "${PROJECT_ENGINE_LABEL}")')
	priority = run.index('child_create_args+=(--label "${_wave1_release_priority_label}")')
	create = run.index('"${child_create_args[@]}")"')
	assert engine < priority < create
	assert run.index("# wave1-release-priority: end") < run.index("for idx in $(seq 0")


def _run_wave1_block(engine_label_rc: int | None, tracking_labels: str) -> subprocess.CompletedProcess:
	run = _steps(ORCHESTRATE, "orchestrate")[WAVE1_STEP]["run"]
	start = run.index("# wave1-release-priority: begin")
	end = run.index("# wave1-release-priority: end")
	block = run[start:end].replace("${{ github.repository }}", "o/r")
	stub = "" if engine_label_rc is None else f'ensure_label_exists() {{ echo "ensure:$1:$2"; return {engine_label_rc}; }}\n'
	script = (
		"set -euo pipefail\n"
		f"{stub}"
		f"{block}\n"
		'echo "label=${_wave1_release_priority_label}"\n'
	)
	env = dict(os.environ, TRACKING_LABELS_INPUT=tracking_labels, TRACKING_ISSUE_NUMBER="77")
	return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, check=False)


@pytest.mark.parametrize(
	"tracking_labels, expected",
	[
		("ai:comprehensive-test-pending", "ai:priority"),
		(" ai:foo , ai:comprehensive-test-pending ", "ai:priority"),
		("", ""),
		("ai:foo", ""),
		("ai:comprehensive-test-pending-x", ""),
		("x-ai:comprehensive-test-pending", ""),
	],
)
def test_wave1_release_priority_whole_entry_match(tracking_labels: str, expected: str) -> None:
	result = _run_wave1_block(0, tracking_labels)
	assert result.returncode == 0, result.stderr
	assert f"label={expected}\n" in result.stdout
	if expected:
		assert "ensure:ai:priority:o/r" in result.stdout
		assert "WAVE1_RELEASE_PRIORITY outcome=applied tracking=77" in result.stdout
	else:
		assert "ensure:" not in result.stdout
		assert "WAVE1_RELEASE_PRIORITY" not in result.stdout


@pytest.mark.parametrize("engine_label_rc", [1, None], ids=["ensure_failed", "helper_missing"])
def test_wave1_release_priority_unconfirmed_label_warns(engine_label_rc: int | None) -> None:
	result = _run_wave1_block(engine_label_rc, "ai:comprehensive-test-pending")
	assert result.returncode == 0, result.stderr
	assert "label=\n" in result.stdout
	assert "::warning::WAVE1_RELEASE_PRIORITY outcome=unconfirmed tracking=77" in result.stdout


def _poller_function(name: str) -> str:
	text = POLLER.read_text(encoding="utf-8")
	for opener in (f"{name}()\n{{", f"{name}() {{"):
		if opener in text:
			start = text.index(opener)
			break
	else:
		raise AssertionError(name)
	end = text.index("\n}\n", start) + 3
	return text[start:end]


def _run_backfill(tmp_path: Path, *, details: dict, tracking: str, labels_map: dict | None = None,
		ensured: bool = True, gh_rc: int = 0, runs: int = 1) -> tuple[subprocess.CompletedProcess, list[str]]:
	calls = tmp_path / "calls.txt"
	declaration = "declare -gA _ENSURED_LABELS_CACHE=([ai:priority]=1)\n" if ensured else "declare -gA _ENSURED_LABELS_CACHE=([ai:codex]=1)\n"
	script = (
		"set -euo pipefail\n"
		f"{declaration}"
		f"{_poller_function('has_label')}\n"
		f"{_poller_function('_release_priority_backfill_pass')}\n"
		f'gh_retry() {{ printf "%s\\n" "$*" >> "{calls}"; return {gh_rc}; }}\n'
		'_current_wave_details_json="${DETAILS}"\n'
		'LABELS_JSON="${LABELS_IN}"\n'
		+ "_release_priority_backfill_pass || exit 9\n" * runs
		+ 'printf "DETAILS=%s\\n" "${_current_wave_details_json}"\n'
		'printf "LABELS=%s\\n" "${LABELS_JSON}"\n'
	)
	env = dict(os.environ, TRACKING_LABELS=tracking, TRACKING_NUM="11904", GITHUB_REPOSITORY="o/r",
		DETAILS=json.dumps(details), LABELS_IN=json.dumps(labels_map if labels_map is not None else {}))
	result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, check=False)
	made = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
	return result, made


def _out_json(result: subprocess.CompletedProcess, key: str) -> dict:
	line = next(line for line in result.stdout.splitlines() if line.startswith(f"{key}="))
	return json.loads(line[len(key) + 1:])


RELEASE_TRACKING = '["ai:orchestrator-tracking","ai:comprehensive-test-pending"]'


def _issue(labels: list, state: str = "open", complete: bool = True) -> dict:
	return {"state": state, "labels": labels, "labels_complete": complete, "comments": [], "body": ""}


def test_release_priority_backfill_pass_labels_a_held_issue_once(tmp_path: Path) -> None:
	details = {"11905": _issue([{"name": "ai:awaiting-approval"}, {"name": "ai:orchestrator-managed"}])}
	result, made = _run_backfill(tmp_path, details=details, tracking=RELEASE_TRACKING,
		labels_map={"11905": ["ai:awaiting-approval"]}, runs=2)
	assert result.returncode == 0, result.stderr
	assert made == ["gh issue edit 11905 --repo o/r --add-label ai:priority"]
	assert result.stdout.count("RELEASE_PRIORITY_BACKFILL outcome=added issue=11905 tracking=11904") == 1
	assert {"name": "ai:priority"} in _out_json(result, "DETAILS")["11905"]["labels"]
	assert _out_json(result, "LABELS")["11905"] == ["ai:awaiting-approval", "ai:priority"]


def test_release_priority_backfill_pass_string_labels(tmp_path: Path) -> None:
	details = {"11906": _issue(["ai:awaiting-approval"])}
	result, made = _run_backfill(tmp_path, details=details, tracking=RELEASE_TRACKING)
	assert result.returncode == 0, result.stderr
	assert len(made) == 1
	assert _out_json(result, "DETAILS")["11906"]["labels"] == ["ai:awaiting-approval", "ai:priority"]
	assert _out_json(result, "LABELS") == {}


@pytest.mark.parametrize(
	"details, tracking, ensured",
	[
		({"1": _issue(["ai:awaiting-approval"])}, '["ai:orchestrator-tracking"]', True),
		({"1": _issue(["ai:awaiting-approval"])}, '["ai:comprehensive-test-pending-x"]', True),
		({"1": _issue(["ai:awaiting-approval"], state="closed")}, RELEASE_TRACKING, True),
		({"1": _issue(["ai:merged"])}, RELEASE_TRACKING, True),
		({"1": _issue(["ai:awaiting-approval"], complete=False)}, RELEASE_TRACKING, True),
		({"1": _issue([{"name": "ai:priority"}])}, RELEASE_TRACKING, True),
		({"1": _issue(["ai:awaiting-approval"])}, RELEASE_TRACKING, False),
		({}, RELEASE_TRACKING, True),
	],
)
def test_release_priority_backfill_pass_skips(tmp_path: Path, details: dict, tracking: str, ensured: bool) -> None:
	result, made = _run_backfill(tmp_path, details=details, tracking=tracking, ensured=ensured)
	assert result.returncode == 0, result.stderr
	assert made == []
	assert "RELEASE_PRIORITY_BACKFILL" not in result.stdout
	assert _out_json(result, "DETAILS") == details


def test_release_priority_backfill_pass_skips_issue_merged_by_reconcile(tmp_path: Path) -> None:
	# The reconcile loop writes a newly set ai:merged to LABELS_JSON only; the
	# details map, fetched earlier in the tick, does not have it yet.
	details = {"11909": _issue(["ai:awaiting-approval"])}
	result, made = _run_backfill(tmp_path, details=details, tracking=RELEASE_TRACKING,
		labels_map={"11909": ["ai:awaiting-approval", "ai:merged"]})
	assert result.returncode == 0, result.stderr
	assert made == []
	assert "RELEASE_PRIORITY_BACKFILL" not in result.stdout


def test_release_priority_backfill_then_managed_pass_releases_same_tick(tmp_path: Path) -> None:
	# Requirement: a held Wave 1 issue of a release project gets the label and
	# is released by the existing pass on the same tick. The gate helpers are
	# stubbed; the cap exemption is stubbed to "exempt when ai:priority is on".
	calls = tmp_path / "calls.txt"
	held = _issue(["ai:awaiting-approval", "ai:orchestrator-managed"])
	held["comments_available"] = True
	script = (
		"set -euo pipefail\n"
		"declare -gA _ENSURED_LABELS_CACHE=([ai:priority]=1)\n"
		f"{_poller_function('has_label')}\n"
		f"{_poller_function('_release_priority_backfill_pass')}\n"
		f"{_poller_function('_wip_cap_exempt_release_managed_pass')}\n"
		f'gh_retry() {{ printf "%s\\n" "$*" >> "{calls}"; return 0; }}\n'
		"_red_base_gate_load_helper() { return 0; }\n"
		"_pipeline_wip_cap_exempt() { printf '%s' \"$1\" | jq -e 'index(\"ai:priority\") != null' >/dev/null; }\n"
		"_staged_support_comments_for_guard() { printf '%s' \"$2\"; }\n"
		'_wip_cap_exempt_release_try() { echo "RELEASED issue=$1 phase=$4"; }\n'
		'_current_wave_details_json="${DETAILS}"\n'
		"LABELS_JSON='{}'\n"
		"_release_priority_backfill_pass || exit 9\n"
		"_wip_cap_exempt_release_managed_pass || exit 8\n"
	)
	env = dict(os.environ, TRACKING_LABELS=RELEASE_TRACKING, TRACKING_NUM="11904", GITHUB_REPOSITORY="o/r",
		DETAILS=json.dumps({"11905": held}))
	env.pop("STALLS_JSON", None)
	env.pop("STATE_FILE", None)
	result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, check=False)
	assert result.returncode == 0, result.stderr
	assert calls.read_text(encoding="utf-8").splitlines() == ["gh issue edit 11905 --repo o/r --add-label ai:priority"]
	assert "RELEASED issue=11905 phase=ai:awaiting-approval" in result.stdout


def test_release_priority_backfill_pass_failed_write(tmp_path: Path) -> None:
	details = {"11907": _issue(["ai:awaiting-approval"])}
	result, made = _run_backfill(tmp_path, details=details, tracking=RELEASE_TRACKING,
		labels_map={"11907": ["ai:awaiting-approval"]}, gh_rc=1)
	assert result.returncode == 0, result.stderr
	assert len(made) == 1
	assert "RELEASE_PRIORITY_BACKFILL outcome=failed issue=11907 tracking=11904" in result.stdout
	assert "::warning::RELEASE_PRIORITY_BACKFILL" in result.stdout
	assert _out_json(result, "DETAILS") == details
	assert _out_json(result, "LABELS") == {"11907": ["ai:awaiting-approval"]}


def test_release_priority_backfill_pass(tmp_path: Path) -> None:
	# Acceptance entry point: a held Wave 1 issue of a release project is
	# labelled, and an ordinary project's issue is not.
	details = {"11908": _issue([{"name": "ai:awaiting-approval"}])}
	result, made = _run_backfill(tmp_path, details=details, tracking=RELEASE_TRACKING)
	assert result.returncode == 0, result.stderr
	assert made == ["gh issue edit 11908 --repo o/r --add-label ai:priority"]
	ordinary_dir = tmp_path / "ordinary"
	ordinary_dir.mkdir()
	ordinary, ordinary_made = _run_backfill(ordinary_dir, details=details, tracking='["ai:orchestrator-tracking"]')
	assert ordinary.returncode == 0, ordinary.stderr
	assert ordinary_made == []


def test_release_priority_backfill_runs_before_managed_release() -> None:
	text = POLLER.read_text(encoding="utf-8")
	assert text.count("_release_priority_backfill_pass || true") == 1
	assert "_release_priority_backfill_pass || true\n    _wip_cap_exempt_release_managed_pass || true\n" in text
