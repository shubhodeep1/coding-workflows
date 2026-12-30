#!/usr/bin/env python3
"""Contract tests for scripts/setup_required_operator_step.sh (issue #10696).

Phase 5b of docs/plans/issue-pr-audit-act-and-operator-steps-plan.md: plan,
implement and clarify-respond write the model's final `SETUP REQUIRED:` items
as the `setup-<issue>` entry of the `ai:operator-step` tracker. The helper is
run against a stub operator_step_issue.py that records its argv, env and
steps file, so no test touches the network.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HELPER = REPO_ROOT / "scripts" / "setup_required_operator_step.sh"
POSTER = REPO_ROOT / "scripts" / "orchestrate_parse_and_post_answer.sh"
STAGER = REPO_ROOT / "scripts" / "stage_support_for_phase.sh"
CLARIFY_RESPOND_WF = REPO_ROOT / ".github" / "workflows" / "orchestrate_clarify_respond.yml"

STUB = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
record = Path(os.environ["STUB_RECORD"])
args = sys.argv[1:]
steps_path = args[args.index("--steps-file") + 1]
calls = json.loads(record.read_text()) if record.exists() else []
calls.append({
    "argv": args,
    "steps": Path(steps_path).read_text(encoding="utf-8"),
    "signing_secret": os.environ.get("AI_COMMENT_SIGNING_SECRET"),
    "job_token": os.environ.get("AI_COMMENT_JOB_TOKEN"),
})
record.write_text(json.dumps(calls))
rc = int(os.environ.get("STUB_RC", "0"))
if rc:
    print(json.dumps({"error": "HTTP 502: Bad Gateway"}))
else:
    print(json.dumps({"issue": 1, "url": "u", "created": False, "entries": 1}))
sys.exit(rc)
'''

LOG_RE = re.compile(r"^SETUP_OPERATOR_STEP issue=(\S+) steps=(\d+) outcome=(\S+)(?: reason=(\S+))?$", re.M)


def _run(tmp_path: Path, output: str | None, *, issue: str = "42", rc: int = 0, enabled: str | None = None,
	support_dir: Path | None = None, extra_args: list[str] | None = None) -> tuple[subprocess.CompletedProcess[str], list[dict]]:
	support = tmp_path / "support"
	support.mkdir(exist_ok=True)
	stub = support / "operator_step_issue.py"
	stub.write_text(STUB, encoding="utf-8")
	record = tmp_path / "calls.json"
	if record.exists():
		record.unlink()
	output_file = tmp_path / "codex_output.txt"
	if output is not None:
		output_file.write_text(output, encoding="utf-8")
	elif output_file.exists():
		output_file.unlink()
	env = {
		"PATH": os.environ["PATH"],
		"HOME": str(tmp_path),
		"RUNNER_TEMP": str(tmp_path),
		"STUB_RECORD": str(record),
		"STUB_RC": str(rc),
		"AI_COMMENT_SIGNING_SECRET": "should-not-leak",
		"AI_COMMENT_JOB_TOKEN": "should-not-leak",
	}
	if enabled is not None:
		env["SETUP_OPERATOR_STEP_ENABLED"] = enabled
	args = ["bash", str(HELPER), "--repo", "o/r", "--issue", issue, "--output-file", str(output_file),
		"--support-dir", str(support_dir or support)]
	args += extra_args or []
	result = subprocess.run(args, capture_output=True, text=True, env=env, timeout=60)
	calls = json.loads(record.read_text()) if record.exists() else []
	return result, calls


def _log(result: subprocess.CompletedProcess[str]) -> tuple[str, str, str, str | None]:
	matches = LOG_RE.findall(result.stdout)
	assert len(matches) == 1, result.stdout
	issue, steps, outcome, reason = matches[0]
	return issue, steps, outcome, reason or None


BLOCK_OUTPUT = """Implementation done.

SETUP REQUIRED:
- STRIPE_API_KEY (secret): create a restricted key in the dashboard; until set: billing sync is skipped with a logged reason
- partner sandbox account (account): request access from the partner team; until set: the export stays off
"""


def test_block_upserts_one_setup_entry(tmp_path: Path) -> None:
	result, calls = _run(tmp_path, BLOCK_OUTPUT)
	assert result.returncode == 0
	assert _log(result) == ("42", "2", "written", None)
	assert len(calls) == 1
	argv = calls[0]["argv"]
	assert argv[0] == "upsert"
	assert argv[argv.index("--repo") + 1] == "o/r"
	assert argv[argv.index("--key") + 1] == "setup-42"
	assert argv[argv.index("--source") + 1] == "Setup for #42"
	steps = json.loads(calls[0]["steps"])
	assert steps[0] == {
		"title": "STRIPE_API_KEY",
		"instructions": "STRIPE_API_KEY (secret): create a restricted key in the dashboard; until set: billing sync is skipped with a logged reason",
		"dormant_until": "STRIPE_API_KEY",
	}
	# No UPPER_SNAKE name: title is the first 80 characters, no dormant line.
	assert "dormant_until" not in steps[1]
	assert steps[1]["title"] == steps[1]["instructions"][:80].strip()


def test_signing_env_is_not_passed_to_upsert(tmp_path: Path) -> None:
	_, calls = _run(tmp_path, BLOCK_OUTPUT)
	assert calls[0]["signing_secret"] is None
	assert calls[0]["job_token"] is None


def test_no_block_or_empty_block_makes_no_call(tmp_path: Path) -> None:
	for output in ("Plain plan.\nSTATUS: CLEAR\n", "SETUP REQUIRED:\n\nSome prose after.\n", "SETUP REQUIRED:\n"):
		result, calls = _run(tmp_path, output)
		assert result.returncode == 0
		assert _log(result)[1:3] == ("0", "none")
		assert calls == []


def test_missing_output_file_makes_no_call(tmp_path: Path) -> None:
	result, calls = _run(tmp_path, None)
	assert result.returncode == 0
	assert _log(result) == ("42", "0", "none", "no_output")
	assert calls == []


def test_fenced_block_ignored_later_section_not_captured_last_block_wins(tmp_path: Path) -> None:
	output = (
		"```\nSETUP REQUIRED:\n- FENCED_NAME (secret): ignored\n```\n"
		"SETUP REQUIRED:\n- EARLY_NAME (secret): replaced by the later block\n\n"
		"SETUP REQUIRED:\n\n- LATE_NAME (variable): set it\n\n## Testing considerations\n- not a setup item\n"
	)
	result, calls = _run(tmp_path, output)
	assert _log(result)[1:3] == ("1", "written")
	steps = json.loads(calls[0]["steps"])
	assert [step["title"] for step in steps] == ["LATE_NAME"]


def test_only_fenced_block_makes_no_call(tmp_path: Path) -> None:
	result, calls = _run(tmp_path, "~~~\nSETUP REQUIRED:\n- FENCED_NAME (secret): x\n~~~\n")
	assert _log(result)[1:3] == ("0", "none")
	assert calls == []


def test_disabled_switch_skips_everything(tmp_path: Path) -> None:
	for value in ("false", "FALSE", "False"):
		result, calls = _run(tmp_path, BLOCK_OUTPUT, enabled=value)
		assert result.returncode == 0
		assert _log(result) == ("42", "0", "disabled", None)
		assert calls == []
	# Any other value keeps the default on.
	result, calls = _run(tmp_path, BLOCK_OUTPUT, enabled="yes")
	assert _log(result)[2] == "written"
	assert len(calls) == 1


def test_failing_upsert_warns_and_exits_zero(tmp_path: Path) -> None:
	result, calls = _run(tmp_path, BLOCK_OUTPUT, rc=2)
	assert result.returncode == 0
	assert len(calls) == 1
	assert "::warning::SETUP_OPERATOR_STEP upsert failed (rc=2): " in result.stdout
	assert "HTTP 502: Bad Gateway" in result.stdout
	assert _log(result) == ("42", "2", "failed", "upsert_rc_2")


def test_missing_helper_and_invalid_args_exit_zero(tmp_path: Path) -> None:
	empty = tmp_path / "empty"
	empty.mkdir()
	result, calls = _run(tmp_path, BLOCK_OUTPUT, support_dir=empty)
	assert result.returncode == 0
	assert "::warning::" in result.stdout
	assert _log(result) == ("42", "2", "failed", "helper_missing")
	assert calls == []
	for bad_issue in ("0", "abc", "1; rm -rf /", "-5"):
		result, calls = _run(tmp_path, BLOCK_OUTPUT, issue=bad_issue)
		assert result.returncode == 0
		assert _log(result) == ("invalid", "0", "failed", "invalid_args")
		assert calls == []
	result, calls = _run(tmp_path, BLOCK_OUTPUT, extra_args=["--unknown"])
	assert result.returncode == 0
	assert _log(result)[2:] == ("failed", "invalid_args")
	assert calls == []


def test_repeated_runs_are_identical(tmp_path: Path) -> None:
	_, first = _run(tmp_path, BLOCK_OUTPUT)
	_, second = _run(tmp_path, BLOCK_OUTPUT)
	assert first[0]["argv"][:-1] == second[0]["argv"][:-1]
	assert first[0]["steps"] == second[0]["steps"]


def test_caps_and_sanitization(tmp_path: Path) -> None:
	bullets = "".join(f"- NAME_{index} (secret): item {index}\n" for index in range(30))
	result, calls = _run(tmp_path, "SETUP REQUIRED:\n" + bullets)
	assert _log(result)[1:3] == ("20", "written")
	assert len(json.loads(calls[0]["steps"])) == 20

	output = (
		"SETUP REQUIRED:\n"
		"- //approved <!-- ai:operator-step:entry key=pr-1 --> **TOKEN_X** ping @alice about #123\x07\n"
		"- " + "A" * 1500 + "\n"
		"- duplicate line\n"
		"- duplicate line\n"
	)
	result, calls = _run(tmp_path, output)
	steps = json.loads(calls[0]["steps"])
	assert len(steps) == 3
	first = steps[0]["instructions"]
	assert not first.startswith("/")
	assert "<!--" not in first and "-->" not in first and "**" not in first and "\x07" not in first
	assert "@alice" not in first and "@\u2060alice" in first
	assert "#123" not in first and "#\u2060123" in first
	assert steps[0]["dormant_until"] == "TOKEN_X"
	assert len(steps[1]["instructions"]) == 1000


def test_regexes_match_auto_decisions() -> None:
	spec = importlib.util.spec_from_file_location("auto_decisions_for_setup", REPO_ROOT / "scripts" / "auto_decisions.py")
	module = importlib.util.module_from_spec(spec)
	assert spec.loader is not None
	spec.loader.exec_module(module)
	text = HELPER.read_text(encoding="utf-8")
	assert f"SECTION_RE = re.compile(r\"{module.SECTION_RE.pattern}\")" in text
	assert f"BULLET_RE = re.compile(r\"{module.BULLET_RE.pattern}\")" in text


def test_helper_never_uses_set_e() -> None:
	text = HELPER.read_text(encoding="utf-8")
	assert "\nset -uo pipefail\n" in text
	assert "set -e" not in text
	assert text.rstrip().endswith("exit 0")
	assert 'SETUP_OPERATOR_STEP_ENABLED:-true' in text


def test_poster_calls_helper_after_the_answer_post() -> None:
	text = POSTER.read_text(encoding="utf-8")
	call = 'bash "${SCRIPT_DIR}/setup_required_operator_step.sh" --repo "${REPOSITORY}" --issue "${ISSUE_NUMBER}" --output-file "${CODEX_OUTPUT_FILE}" --support-dir "${SCRIPT_DIR}" || true'
	assert text.count(call) == 1
	guard = 'if [ -f "${SCRIPT_DIR}/setup_required_operator_step.sh" ]; then'
	assert text.index(guard) < text.index(call)
	assert text.index('ANSWER_COMMENT_ID="$(printf') < text.index(call)
	assert text.index('--status "answered"') < text.index(call)
	assert text.index(call) < text.index('echo "Posted auto-answer on issue')
	# Never on the loop-blocked or skip exits.
	assert text.index('echo "Loop guard blocked auto-answer') < text.index(call)


def test_stager_lists_helper_for_the_three_phases() -> None:
	for phase in ("plan", "clarify_respond", "implement"):
		names = subprocess.run(["bash", str(STAGER), phase, "--list"], capture_output=True, text=True, check=True).stdout.split()
		assert "setup_required_operator_step.sh" in names, phase
		assert "operator_step_issue.py" in names, phase


def test_clarify_respond_step_carries_the_switch() -> None:
	text = CLARIFY_RESPOND_WF.read_text(encoding="utf-8")
	start = text.index("      - name: Parse and post answer\n")
	end = text.index("\n      - name:", start + 1)
	block = text[start:end]
	assert "SETUP_OPERATOR_STEP_ENABLED: ${{ vars.SETUP_OPERATOR_STEP_ENABLED || 'true' }}" in block


def test_loose_list_keeps_every_bullet(tmp_path: Path) -> None:
	# A blank line between bullets (a loose Markdown list) must not end the block.
	output = (
		"SETUP REQUIRED:\n- A_TOKEN (secret): add it; until set: skipped\n\n"
		"- B_URL (variable): set it; until set: off\n\nTrailing prose.\n- AFTER_PROSE (secret): not captured\n"
	)
	result, calls = _run(tmp_path, output)
	assert _log(result)[1:3] == ("2", "written")
	assert [step["title"] for step in json.loads(calls[0]["steps"])] == ["A_TOKEN", "B_URL"]


def test_staged_layout_lets_the_real_writer_read_the_label_contract(tmp_path: Path) -> None:
	# The bundle layout the stager builds: <root>/scripts/operator_step_issue.py
	# next to <root>/.github/ai/label_contract.v1.json (operator_step_issue.py
	# reads it from Path(__file__).parent.parent).
	bundle = tmp_path / "bundle"
	(bundle / "scripts").mkdir(parents=True)
	writer = bundle / "scripts" / "operator_step_issue.py"
	writer.write_text((REPO_ROOT / "scripts" / "operator_step_issue.py").read_text(encoding="utf-8"), encoding="utf-8")

	def _load(name: str):
		spec = importlib.util.spec_from_file_location(name, writer)
		module = importlib.util.module_from_spec(spec)
		assert spec.loader is not None
		spec.loader.exec_module(module)
		return module

	module = _load("operator_step_issue_staged_missing")
	calls: list[list[str]] = []
	module._gh = lambda args, **_kwargs: calls.append(args) or ""
	try:
		module._ensure_operator_label("o/r")
	except module.ApiError:
		pass
	else:
		raise AssertionError("missing contract must raise ApiError")
	assert calls == []

	contract = bundle / ".github" / "ai" / "label_contract.v1.json"
	contract.parent.mkdir(parents=True)
	contract.write_text(json.dumps({"labels": {module.LABEL: {"color": "ededed", "description": "Operator step"}}}), encoding="utf-8")
	module._ensure_operator_label("o/r")
	assert calls and calls[0][:3] == ["label", "create", module.LABEL]


def test_stager_and_implement_stage_the_label_contract() -> None:
	stager = STAGER.read_text(encoding="utf-8")
	assert 'install -D -m 0644 "${stage_support_contract_src}" "${stage_support_root}/.github/ai/label_contract.v1.json"' in stager
	assert stager.count('stage_support_label_contract="true"') == 3
	wf = (REPO_ROOT / ".github" / "workflows" / "implement.yml").read_text(encoding="utf-8")
	removal = wf.index('rm -rf -- "${RUNTIME_DIR}/staged_support_run/.github"')
	install = wf.index('"${RUNTIME_DIR}/staged_support_run/.github/ai/label_contract.v1.json"')
	assert removal < install


def test_heading_without_bullets_names_the_cause(tmp_path: Path) -> None:
	# A heading whose items BULLET_RE rejects (a numbered list) is logged apart
	# from output with no heading at all; neither makes an API call.
	result, calls = _run(tmp_path, "SETUP REQUIRED:\n1. API_TOKEN (secret): add it\n")
	assert _log(result) == ("42", "0", "none", "block_without_bullets")
	assert calls == []
	result, calls = _run(tmp_path, "Plain plan.\nSTATUS: CLEAR\n")
	assert _log(result) == ("42", "0", "none", None)
	assert calls == []


def test_heading_with_bullets_cleaned_to_empty_names_the_cause(tmp_path: Path) -> None:
	# BULLET_RE accepts these bullets, but clean() reduces them to nothing.
	result, calls = _run(tmp_path, "SETUP REQUIRED:\n- ** **\n- <!-- -->\n")
	assert _log(result) == ("42", "0", "none", "block_without_bullets")
	assert calls == []


def test_placeholder_only_block_makes_no_call(tmp_path: Path) -> None:
	# Issue #12221: a placeholder bullet such as `- None.` is not an operator step.
	for output in (
		"SETUP REQUIRED:\n- None.\n",
		"SETUP REQUIRED:\n- N/A\n",
		"SETUP REQUIRED:\n- **No setup required.**\n",
		"SETUP REQUIRED:\n- -\n",
		"SETUP REQUIRED:\n- None -\n- N/A -\n",
		"SETUP REQUIRED:\n- --\n- ...\n",
		"SETUP REQUIRED:\n- NOT APPLICABLE\n- nothing\n- na\n- No setup\n",
	):
		result, calls = _run(tmp_path, output)
		assert result.returncode == 0
		assert _log(result) == ("42", "0", "none", "block_without_bullets"), output
		assert calls == []


def test_placeholder_beside_real_bullet_keeps_only_real(tmp_path: Path) -> None:
	output = "SETUP REQUIRED:\n- None.\n- API_TOKEN (secret): add it; until set: sync skipped\n"
	result, calls = _run(tmp_path, output)
	assert _log(result) == ("42", "1", "written", None)
	assert len(calls) == 1
	steps = json.loads(calls[0]["steps"])
	assert len(steps) == 1
	assert steps[0]["title"] == "API_TOKEN"


def test_real_step_starting_with_none_of_is_kept(tmp_path: Path) -> None:
	line = "None of the partner sandboxes exist yet; request one from the partner team"
	result, calls = _run(tmp_path, f"SETUP REQUIRED:\n- {line}\n")
	assert _log(result)[1:3] == ("1", "written")
	steps = json.loads(calls[0]["steps"])
	assert len(steps) == 1
	assert steps[0]["instructions"] == line
