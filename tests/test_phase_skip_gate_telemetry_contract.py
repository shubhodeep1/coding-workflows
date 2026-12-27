#!/usr/bin/env python3
"""Contract tests for phase skip/gate telemetry in reusable workflows."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile

import yaml
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agents_doc import agents_text as _agents_text_with_fragments  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parent.parent
CLARIFY_WF = REPO_ROOT / ".github" / "workflows" / "clarify.yml"
PLAN_WF = REPO_ROOT / ".github" / "workflows" / "plan.yml"
IMPLEMENT_WF = REPO_ROOT / ".github" / "workflows" / "implement.yml"
ORCH_CLARIFY_RESPOND_WF = REPO_ROOT / ".github" / "workflows" / "orchestrate_clarify_respond.yml"
ORCH_PARSE_ANSWER_SCRIPT = REPO_ROOT / "scripts" / "orchestrate_parse_and_post_answer.sh"
CI_WF = REPO_ROOT / ".github" / "workflows" / "ci.yml"
AGENTS_MD = REPO_ROOT / "agents.md"


def _read(path: Path) -> str:
	return path.read_text(encoding="utf-8")


def _step_block(path: Path, step_name: str) -> str:
	marker = f"- name: {step_name}"
	lines = _read(path).splitlines()
	start = next((i for i, line in enumerate(lines) if line.lstrip() == marker), -1)
	assert start != -1, f"Missing workflow step: {step_name} in {path}"
	indent = len(lines[start]) - len(lines[start].lstrip())
	block = [lines[start]]
	for line in lines[start + 1 :]:
		stripped = line.lstrip()
		line_indent = len(line) - len(stripped)
		if stripped and line_indent < indent:
			break
		if stripped.startswith("- name:") and line_indent == indent:
			break
		block.append(line)
	return "\n".join(block)


def _assert_before(block: str, earlier: str, later: str) -> None:
	earlier_idx = block.find(earlier)
	assert earlier_idx != -1, f"Missing earlier marker: {earlier}"
	later_idx = block.find(later, earlier_idx)
	assert later_idx != -1, f"Missing later marker after {earlier}: {later}"
	assert earlier_idx < later_idx, f"Expected {earlier!r} before {later!r}"


def test_clarify_route_emits_stable_gate_telemetry() -> None:
	block = _step_block(CLARIFY_WF, "Decide clarify route")

	assert "AI_PHASE_GATE_V1 phase=clarify gate=route reason=issue_closed outcome=skip issue=${ISSUE_NUMBER}" in block
	assert "AI_PHASE_GATE_V1 phase=clarify gate=route reason=untrusted_issue_author outcome=skip issue=${ISSUE_NUMBER}" in block
	assert "AI_PHASE_GATE_V1 phase=clarify gate=route reason=orchestrator_fast_path outcome=defer issue=${ISSUE_NUMBER}" in block
	assert "ISSUE_AUTHOR_TRUSTED" in block
	assert "ISSUE_META_FILE" in block
	assert "EVENT_ACTION" in block
	label_block = _step_block(CLARIFY_WF, "Set clarification phase label")
	fast_block = _step_block(CLARIFY_WF, "Orchestrator-managed fast path")
	assert "steps.clarify_route.outputs.orchestrator_fast_path == 'true'" in label_block
	assert "steps.clarify_route.outputs.orchestrator_fast_path == 'true'" in fast_block


def test_clarify_opened_route_checks_fetched_provenance() -> None:
	workflow = yaml.safe_load(_read(CLARIFY_WF))
	step = next(step for step in workflow["jobs"]["clarify"]["steps"] if step.get("name") == "Decide clarify route")
	with tempfile.TemporaryDirectory() as workdir:
		root = Path(workdir)
		meta_path = root / "issue.json"
		output_path = root / "output"
		host_python_dir = root / "host_python"
		host_python_dir.mkdir()
		(host_python_dir / "security_dependency.py").write_bytes((REPO_ROOT / "scripts" / "security_dependency.py").read_bytes())
		(host_python_dir / "pr_dependency.py").write_bytes((REPO_ROOT / "scripts" / "pr_dependency.py").read_bytes())
		cases = [
			("issues", "opened", "User", "OWNER", "maintainer", False, "open", False, False),
			("issues", "opened", "User", "MEMBER", "maintainer", True, "open", True, True),
			("issues", "opened", "User", "COLLABORATOR", "maintainer", False, "open", False, False),
			("issues", "opened", "Bot", "NONE", "github-actions[bot]", True, "open", True, True),
			("issues", "opened", "User", "NONE", "outsider", False, "open", True, False),
			("issues", "opened", "Bot", "OWNER", "other[bot]", True, "open", True, False),
			("issues", "opened", "User", "OWNER", "github-actions[bot]", True, "open", True, True),
			("issues", "opened", None, None, None, True, "open", True, False),
			("issues", "opened", "User", "OWNER", "maintainer", True, "closed", True, False),
			("issue_comment", "created", "User", "NONE", "outsider", False, "open", False, False),
		]
		for event_name, event_action, user_type, association, login, orchestrator, state, skip, fast_path in cases:
			# The fetched issue carries its number and repository_url; the
			# security dependency check (issue #4934) verifies both.
			payload = {"number": 123, "repository_url": "https://api.github.com/repos/o/r", "state": state, "user": {"type": user_type, "login": login}, "labels": [], "author_association": association}
			if orchestrator:
				payload["labels"] = [{"name": "ai:orchestrator-managed"}]
			meta_path.write_text(json.dumps(payload), encoding="utf-8")
			output_path.write_text("", encoding="utf-8")
			env = os.environ.copy()
			for name in ("BASH_ENV", "ENV", "WORKSPACE_PATH"):
				env.pop(name, None)
			env.update({
				"ISSUE_META_FILE": str(meta_path),
				"GITHUB_OUTPUT": str(output_path),
				"CLARIFY_HOST_PYTHON_DIR": str(host_python_dir),
				"EVENT_NAME": event_name,
				"EVENT_ACTION": event_action,
				"COMMENT_BODY": "/reclarify" if event_name == "issue_comment" else "",
				# The job predicate admits ordinary /reclarify comments only from
				# these associations; the route fails closed without one (#7328).
				"COMMENT_AUTHOR_ASSOCIATION": "OWNER" if event_name == "issue_comment" else "",
				"RUN_ID": "1",
				"ISSUE_NUMBER": "123",
				# The Actions runner always exports GITHUB_REPOSITORY and the step
				# reads it under `set -u` (issue #7251 dependency wait, #7257);
				# set it explicitly so the test does not depend on the ambient env.
				"GITHUB_REPOSITORY": "o/r",
				# The step env sets it from vars.AI_ISSUE_IMPLEMENTER (empty when unset).
				"AI_ISSUE_IMPLEMENTER": "",
			})
			# Actions substitutes the expression before bash runs the step.
			script = step["run"].replace("${{ github.repository }}", "o/r")
			result = subprocess.run(["bash", "-c", script], env=env, text=True, capture_output=True, check=True, cwd=REPO_ROOT)
			outputs = output_path.read_text(encoding="utf-8")
			assert f"skip_codex={str(skip).lower()}" in outputs, result.stdout
			assert f"orchestrator_fast_path={str(fast_path).lower()}" in outputs, result.stdout
			if event_name == "issues" and association is None:
				assert "reason=untrusted_issue_author" in result.stdout


def test_plan_gate_steps_emit_stable_skip_and_defer_telemetry() -> None:
	validate_block = _step_block(PLAN_WF, "Validate planning phase label")
	assert "AI_PHASE_GATE_V1 phase=plan gate=trigger_validation reason=invalid_trigger_body outcome=skip issue=${ISSUE_NUMBER}" in validate_block
	assert "AI_PHASE_GATE_V1 phase=plan gate=trigger_validation reason=issue_closed outcome=skip issue=${ISSUE_NUMBER}" in validate_block
	assert "AI_PHASE_GATE_V1 phase=plan gate=trigger_validation reason=missing_expected_phase_label outcome=skip issue=${ISSUE_NUMBER}" in validate_block
	_assert_before(
		validate_block,
		"AI_PHASE_GATE_V1 phase=plan gate=trigger_validation reason=invalid_trigger_body outcome=skip issue=${ISSUE_NUMBER}",
		"exit 0",
	)

	existing_pr_block = _step_block(PLAN_WF, "Skip when issue already has a PR")
	assert "AI_PHASE_GATE_V1 phase=plan gate=existing_pr_check reason=existing_pr outcome=skip issue=${ISSUE_NUMBER}" in existing_pr_block

	stale_block = _step_block(PLAN_WF, "Skip stale /answer comments")
	assert "AI_PHASE_GATE_V1 phase=plan gate=comment_freshness reason=no_answer_comment outcome=skip issue=${ISSUE_NUMBER}" in stale_block
	assert "AI_PHASE_GATE_V1 phase=plan gate=comment_freshness reason=stale_answer_comment outcome=skip issue=${ISSUE_NUMBER} trigger_comment_id=${TRIGGER_COMMENT_ID} latest_comment_id=${LATEST_ANSWER_COMMENT_ID}" in stale_block
	_assert_before(
		stale_block,
		"AI_PHASE_GATE_V1 phase=plan gate=comment_freshness reason=no_answer_comment outcome=skip issue=${ISSUE_NUMBER}",
		"exit 0",
	)

	claim_block = _step_block(PLAN_WF, "Check and claim /answer command")
	assert "AI_PHASE_GATE_V1 phase=plan gate=command_claim reason=already_processed outcome=skip issue=${ISSUE_NUMBER} comment_id=${TRIGGER_COMMENT_ID}" in claim_block
	assert "AI_PHASE_GATE_V1 phase=plan gate=command_claim reason=claimed_elsewhere outcome=skip issue=${ISSUE_NUMBER} comment_id=${TRIGGER_COMMENT_ID}" in claim_block

	auto_answer_block = _step_block(PLAN_WF, "Evaluate orchestrator auto-answer eligibility")
	assert "AI_PHASE_GATE_V1 phase=plan gate=orchestrator_auto_answer reason=not_orchestrator_managed outcome=defer issue=${ISSUE_NUMBER}" in auto_answer_block
	assert "AI_PHASE_GATE_V1 phase=plan gate=orchestrator_auto_answer reason=parse_failed outcome=defer issue=${ISSUE_NUMBER}" in auto_answer_block

	auto_approve_block = _step_block(PLAN_WF, "Auto-approve clear plan")
	assert "AI_PHASE_GATE_V1 phase=plan gate=auto_approve reason=issue_closed outcome=defer issue=${ISSUE_NUMBER}" in auto_approve_block
	assert "AI_PHASE_GATE_V1 phase=plan gate=auto_approve reason=auto_implement_disabled outcome=defer issue=${ISSUE_NUMBER}" in auto_approve_block


def test_implement_gate_steps_emit_stable_skip_telemetry() -> None:
	precheck_block = _step_block(IMPLEMENT_WF, "Precheck approval phase label")
	assert "AI_PHASE_GATE_V1 phase=implement gate=phase_precheck reason=issue_closed outcome=skip issue=${ISSUE_NUMBER}" in precheck_block
	assert "AI_PHASE_GATE_V1 phase=implement gate=phase_precheck reason=already_implementing outcome=skip issue=${ISSUE_NUMBER}" in precheck_block
	assert "AI_PHASE_GATE_V1 phase=implement gate=phase_precheck reason=wrong_phase outcome=skip issue=${ISSUE_NUMBER}" in precheck_block

	existing_pr_block = _step_block(IMPLEMENT_WF, "Exit when existing PR is found")
	assert "AI_PHASE_GATE_V1 phase=implement gate=existing_pr_check reason=existing_pr outcome=skip issue=${ISSUE_NUMBER}" in existing_pr_block
	_assert_before(
		existing_pr_block,
		"AI_PHASE_GATE_V1 phase=implement gate=existing_pr_check reason=existing_pr outcome=skip issue=${ISSUE_NUMBER}",
		"exit 0",
	)

	validate_block = _step_block(IMPLEMENT_WF, "Validate approval phase label")
	assert "AI_PHASE_GATE_V1 phase=implement gate=phase_validation reason=destructive_blocked outcome=skip issue=${ISSUE_NUMBER}" in validate_block
	assert "AI_PHASE_GATE_V1 phase=implement gate=phase_validation reason=scope_blocked outcome=skip issue=${ISSUE_NUMBER}" in validate_block
	assert "AI_PHASE_GATE_V1 phase=implement gate=phase_validation reason=wrong_phase outcome=skip issue=${ISSUE_NUMBER}" in validate_block

	claim_block = _step_block(IMPLEMENT_WF, "Claim /approved command")
	assert "AI_PHASE_GATE_V1 phase=implement gate=command_claim reason=already_processed outcome=skip issue=${ISSUE_NUMBER} comment_id=${APPROVAL_COMMENT_ID}" in claim_block
	assert "AI_PHASE_GATE_V1 phase=implement gate=command_claim reason=claimed_elsewhere outcome=skip issue=${ISSUE_NUMBER} comment_id=${APPROVAL_COMMENT_ID}" in claim_block


_MID_RUN_BEGIN = "# IMPLEMENT_ISSUE_CLOSED_MID_RUN_BEGIN"
_MID_RUN_END = "# IMPLEMENT_ISSUE_CLOSED_MID_RUN_END"
_MID_RUN_SKIP_GUARD = "env.IMPLEMENT_ISSUE_CLOSED_MID_RUN_SKIP != 'true'"


def _implement_steps() -> list[dict]:
	workflow = yaml.safe_load(_read(IMPLEMENT_WF))
	return workflow["jobs"]["implement"]["steps"]


def _implement_step(name: str) -> dict:
	return next(step for step in _implement_steps() if step.get("name") == name)


def test_implement_push_branch_rechecks_issue_state_before_push() -> None:
	"""Issue #11076: the issue state is re-read before any push."""
	block = _step_block(IMPLEMENT_WF, "Push branch")
	read_call = 'gh_api_retry "repos/${GITHUB_REPOSITORY}/issues/${ISSUE_NUMBER}"'
	skip_line = "IMPLEMENT_ISSUE_CLOSED_MID_RUN issue=${ISSUE_NUMBER} outcome=skipped_pr"
	assert read_call in block
	assert skip_line in block
	assert "IMPLEMENT_ISSUE_CLOSED_MID_RUN_SKIP=true" in block
	assert "IMPLEMENT_ISSUE_CLOSED_MID_RUN issue=${ISSUE_NUMBER} outcome=read_failed_fail_open" in block
	_assert_before(block, "gh_helpers.sh", read_call)
	_assert_before(block, read_call, "git remote set-url origin")
	_assert_before(block, read_call, "git push")
	_assert_before(block, skip_line, "exit 0")
	exit_idx = block.find("exit 0", block.find(skip_line))
	assert exit_idx < block.find("git remote set-url origin")
	assert exit_idx < block.find(_MID_RUN_END)
	# The read is not --optional: a breaker skip must fall through (fail open).
	assert "gh_api_retry --optional \"repos/${GITHUB_REPOSITORY}/issues/${ISSUE_NUMBER}\"" not in block


def test_implement_closed_mid_run_gates_downstream_pr_steps() -> None:
	gated = {
		"Ensure E2E smoke-test labels exist on repo": "env.SKIP_IMPLEMENT != 'true' && env.IS_SMOKE_TEST == 'true' && steps.commit_changes.outputs.did_commit == 'true'",
		"Pre-flight — lint PR title/body for auto-close keywords against tracking issues": "env.SKIP_IMPLEMENT != 'true' && steps.commit_changes.outputs.did_commit == 'true'",
		"Create Pull Request": "env.SKIP_IMPLEMENT != 'true' && steps.commit_changes.outputs.did_commit == 'true'",
		"Record attempt journal entry (implement)": "always() && env.PERSIST_JOURNAL_ENABLED == 'true' && env.SKIP_IMPLEMENT != 'true'",
	}
	for name, prefix in gated.items():
		condition = str(_implement_step(name).get("if", ""))
		assert condition.startswith(prefix), (name, condition)
		assert _MID_RUN_SKIP_GUARD in condition, (name, condition)

	assert str(_implement_step("Push branch").get("if", "")) == "env.SKIP_IMPLEMENT != 'true' && steps.commit_changes.outputs.did_commit == 'true'"

	steps = _implement_steps()
	create_idx = next(i for i, step in enumerate(steps) if step.get("name") == "Create Pull Request")
	for step in steps[create_idx + 1 :]:
		condition = str(step.get("if", ""))
		if "steps.create_pr.outputs" not in condition:
			continue
		assert "steps.create_pr.outputs.pr_url != ''" in condition or "steps.create_pr.outputs.base_missing == 'true'" in condition, (step.get("name"), condition)


def _mid_run_snippet() -> str:
	script = str(_implement_step("Push branch")["run"])
	start = script.index(_MID_RUN_BEGIN)
	end = script.index(_MID_RUN_END, start)
	return script[start:end].replace("${{ github.repository }}", "o/r")


def test_implement_closed_mid_run_snippet_behaviour() -> None:
	snippet = _mid_run_snippet()
	stub = (
		'gh_api_retry() { if [ "${STUB_RC:-0}" != "0" ]; then return "${STUB_RC}"; fi; printf \'%s\' "${STUB_PAYLOAD:-}"; }\n'
	)
	script = stub + snippet + "\necho REACHED_PUSH\n"
	original_meta = {"number": 7, "title": "T", "body": "B", "labels": [{"name": "ai:implementing"}]}
	new_labels = [{"name": "ai:implementing"}, {"name": "extra"}]

	def run_case(payload: str, rc: str = "0") -> tuple[subprocess.CompletedProcess, str, dict]:
		with tempfile.TemporaryDirectory() as workdir:
			root = Path(workdir)
			env_file = root / "github_env"
			env_file.write_text("", encoding="utf-8")
			meta_file = root / "issue_meta.json"
			meta_file.write_text(json.dumps(original_meta), encoding="utf-8")
			env = {
				"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
				"HOME": workdir,
				"ISSUE_NUMBER": "7",
				"GITHUB_REPOSITORY": "o/r",
				"GITHUB_ENV": str(env_file),
				"ISSUE_META_FILE": str(meta_file),
				"STUB_PAYLOAD": payload,
				"STUB_RC": rc,
				"AI_MEMORY_ENABLED": "false",
			}
			result = subprocess.run(["bash", "-euo", "pipefail", "-c", script], env=env, cwd=workdir, text=True, capture_output=True, check=False)
			return result, env_file.read_text(encoding="utf-8"), json.loads(meta_file.read_text(encoding="utf-8"))

	# (a) closed payload for the same issue: skip push and PR.
	result, env_text, meta = run_case(json.dumps({"number": 7, "state": "closed", "labels": new_labels}))
	assert result.returncode == 0, result.stderr
	assert "IMPLEMENT_ISSUE_CLOSED_MID_RUN issue=7 outcome=skipped_pr" in result.stdout
	assert "IMPLEMENT_ISSUE_CLOSED_MID_RUN_SKIP=true" in env_text
	assert "REACHED_PUSH" not in result.stdout
	assert meta == original_meta

	# (b) read failure: fail open.
	result, env_text, meta = run_case("", rc="1")
	assert result.returncode == 0, result.stderr
	assert "IMPLEMENT_ISSUE_CLOSED_MID_RUN issue=7 outcome=read_failed_fail_open" in result.stdout
	assert "IMPLEMENT_ISSUE_CLOSED_MID_RUN_SKIP" not in env_text
	assert "REACHED_PUSH" in result.stdout
	assert meta == original_meta

	# (c) open payload: labels refreshed, body and title unchanged.
	result, env_text, meta = run_case(json.dumps({"number": 7, "state": "open", "title": "X", "body": "Y", "labels": new_labels}))
	assert result.returncode == 0, result.stderr
	assert "IMPLEMENT_ISSUE_CLOSED_MID_RUN_SKIP" not in env_text
	assert "REACHED_PUSH" in result.stdout
	assert "IMPLEMENT_ISSUE_CLOSED_MID_RUN" not in result.stdout
	assert meta["labels"] == new_labels
	assert meta["body"] == "B" and meta["title"] == "T"

	# (d) non-JSON payload and a closed payload for another number: no skip.
	for payload in ("not json", json.dumps({"number": 8, "state": "closed", "labels": new_labels})):
		result, env_text, meta = run_case(payload)
		assert result.returncode == 0, result.stderr
		assert "IMPLEMENT_ISSUE_CLOSED_MID_RUN_SKIP" not in env_text
		assert "REACHED_PUSH" in result.stdout
		assert meta == original_meta


def test_implement_closed_mid_run_records_memory_event() -> None:
	"""The closed path hands the phase off to AI memory with a skipped status."""
	snippet = _mid_run_snippet()
	stub = 'gh_api_retry() { printf \'%s\' "${STUB_PAYLOAD:-}"; }\n'
	script = stub + snippet + "\necho REACHED_PUSH\n"
	with tempfile.TemporaryDirectory() as workdir:
		root = Path(workdir)
		support_dir = root / "support"
		support_dir.mkdir()
		calls_file = root / "memory_calls"
		# Stub helper: record each argument on its own line, never touch the network.
		(support_dir / "memory_helpers.sh").write_text(
			'memory_record_run_event() { printf \'%s\\n\' "$@" >> "${MEMORY_CALLS_FILE}"; }\n',
			encoding="utf-8",
		)
		env_file = root / "github_env"
		env_file.write_text("", encoding="utf-8")
		env = {
			"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
			"HOME": workdir,
			"ISSUE_NUMBER": "7",
			"GITHUB_REPOSITORY": "o/r",
			"GITHUB_ENV": str(env_file),
			"GITHUB_RUN_ID": "456",
			"GITHUB_ACTOR": "bot",
			"IMPLEMENT_STAGED_SUPPORT_RUN_DIR": str(support_dir),
			"MEMORY_CALLS_FILE": str(calls_file),
			"STUB_PAYLOAD": json.dumps({"number": 7, "state": "closed", "labels": []}),
		}
		result = subprocess.run(["bash", "-euo", "pipefail", "-c", script], env=env, cwd=workdir, text=True, capture_output=True, check=False)
		assert result.returncode == 0, result.stderr
		assert "REACHED_PUSH" not in result.stdout
		args = calls_file.read_text(encoding="utf-8").splitlines()
	pairs = dict(zip(args[::2], args[1::2]))
	assert pairs.get("--run-id") == "456", args
	assert pairs.get("--workflow") == "implement", args
	assert pairs.get("--event-type") == "phase_completed", args
	assert pairs.get("--status") == "skipped", args
	assert pairs.get("--issue-number") == "7", args
	assert pairs.get("--actor") == "bot", args
	assert pairs.get("--message"), args


def test_orchestrate_clarify_respond_gate_steps_emit_stable_telemetry() -> None:
	stage_block = _step_block(ORCH_CLARIFY_RESPOND_WF, "Stage workflow support files")
	assert "orchestrate_parse_and_post_answer.sh" in stage_block

	metadata_block = _step_block(ORCH_CLARIFY_RESPOND_WF, "Check orchestrator metadata")
	assert "AI_PHASE_GATE_V1 phase=orchestrate_clarify_respond gate=orchestrator_metadata reason=not_orchestrator_managed outcome=skip issue=${ISSUE_NUMBER}" in metadata_block
	assert "AI_PHASE_GATE_V1 phase=orchestrate_clarify_respond gate=orchestrator_questions reason=not_clarify_questions outcome=skip issue=${ISSUE_NUMBER}" in metadata_block

	parse_block = _step_block(ORCH_CLARIFY_RESPOND_WF, "Parse and post answer")
	assert 'bash "${SUPPORT_SCRIPTS_DIR:-scripts}/orchestrate_parse_and_post_answer.sh"' in parse_block
	# From the RUNNER_TEMP bundle the poster's parent is not the checkout;
	# GIT_DIR keeps its memory dedup bound to this repository (as in clarify.yml).
	assert 'env ${SUPPORT_SCRIPTS_DIR:+"GIT_DIR=${GITHUB_WORKSPACE}/.git"} bash "${SUPPORT_SCRIPTS_DIR:-scripts}/orchestrate_parse_and_post_answer.sh"' in parse_block

	helper_text = _read(ORCH_PARSE_ANSWER_SCRIPT)
	assert "AI_PHASE_GATE_V1 phase=orchestrate_clarify_respond gate=command_claim reason=already_processed outcome=skip issue=${ISSUE_NUMBER} comment_id=${CLARIFICATION_COMMENT_ID}" in helper_text
	assert "AI_PHASE_GATE_V1 phase=orchestrate_clarify_respond gate=command_claim reason=claimed_elsewhere outcome=skip issue=${ISSUE_NUMBER} comment_id=${CLARIFICATION_COMMENT_ID}" in helper_text
	assert "AI_PHASE_GATE_V1 phase=orchestrate_clarify_respond gate=auto_answer reason=escalate_requested outcome=defer issue=${ISSUE_NUMBER} comment_id=${CLARIFICATION_COMMENT_ID} cycle=${CYCLE} max_cycles=${MAX_CYCLES}" in helper_text
	assert "AI_PHASE_GATE_V1 phase=orchestrate_clarify_respond gate=auto_answer reason=loop_guard_blocked outcome=defer issue=${ISSUE_NUMBER} comment_id=${CLARIFICATION_COMMENT_ID} loop_reason=${LOOP_REASON} cycle=${CYCLE} max_cycles=${MAX_CYCLES}" in helper_text
	assert 'if ! [[ "${COMMENT_COUNT_GUARD}" =~ ^[0-9]+$ ]]; then' in helper_text
	_assert_before(
		helper_text,
		"AI_PHASE_GATE_V1 phase=orchestrate_clarify_respond gate=auto_answer reason=loop_guard_blocked outcome=defer issue=${ISSUE_NUMBER} comment_id=${CLARIFICATION_COMMENT_ID} loop_reason=${LOOP_REASON} cycle=${CYCLE} max_cycles=${MAX_CYCLES}",
		"exit 0",
	)


def test_orchestrate_clarify_respond_reuses_cached_issue_payloads_before_live_fallback() -> None:
	metadata_block = _step_block(ORCH_CLARIFY_RESPOND_WF, "Check orchestrator metadata")
	assert 'ISSUE_PAYLOAD_FILE="${EARLY_CACHE_DIR}/issue_payload.json"' in metadata_block
	assert 'TRACKING_PAYLOAD_FILE="${EARLY_CACHE_DIR}/tracking_issue_payload.json"' in metadata_block
	assert 'printf \'%s\' "${ISSUE_PAYLOAD}" > "${ISSUE_PAYLOAD_FILE}"' in metadata_block
	assert 'if TRACKING_PAYLOAD="$(gh_api_retry --optional "repos/${{ github.repository }}/issues/${TRACKING_NUM}" 2>/dev/null)"; then' in metadata_block
	assert 'printf \'%s\' "${TRACKING_PAYLOAD}" > "${TRACKING_PAYLOAD_FILE}"' in metadata_block
	assert 'TRACKING_PAYLOAD="$(gh api "repos/${{ github.repository }}/issues/${TRACKING_NUM}" 2>/dev/null || echo "")"' not in metadata_block

	fetch_block = _step_block(ORCH_CLARIFY_RESPOND_WF, "Fetch issue and tracking context")
	assert 'if [ -n "${ISSUE_PAYLOAD_FILE:-}" ] && [ -s "${ISSUE_PAYLOAD_FILE}" ]; then' in fetch_block
	assert "ISSUE_META=\"$(gh_retry gh api \"repos/${{ github.repository }}/issues/${ISSUE_NUMBER}\")\"" in fetch_block
	assert 'if [ -n "${TRACKING_PAYLOAD_FILE:-}" ] && [ -s "${TRACKING_PAYLOAD_FILE}" ] && jq -e --arg tracking_num "${TRACKING_NUM}"' in fetch_block
	assert "TRACKING_BODY=\"$(gh_retry gh api \"repos/${{ github.repository }}/issues/${TRACKING_NUM}\" --jq '.body // \"\"')\"" in fetch_block
	assert ORCH_PARSE_ANSWER_SCRIPT.is_file()
	assert subprocess.run(
		["git", "ls-files", "--error-unmatch", "--", "scripts/orchestrate_parse_and_post_answer.sh"],
		cwd=REPO_ROOT, capture_output=True, check=False,
	).returncode == 0


def test_agents_and_ci_register_phase_gate_contract() -> None:
	agents_text = _agents_text_with_fragments()
	assert "- `AI_PHASE_GATE_V1`" in agents_text

	ci_text = _read(CI_WF)
	assert "PYTHONDONTWRITEBYTECODE=1 python3 tests/test_phase_skip_gate_telemetry_contract.py" in ci_text


def main() -> int:
	tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
	for test in tests:
		test()
	print(f"{len(tests)} passed")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
