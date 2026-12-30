"""Contract: the review lessons-learned fail-open telemetry carries a reason.

The three review helpers (review_consolidate.sh, review_apply_fixes.sh,
review_rb_judge.sh) capture the Python lessons-learned writer's combined
output. When the writer fails they emit a fixed fail-open
``AI_MEMORY_TELEMETRY`` payload. That payload must add a
``stderr_category`` token from the ``_memory_stderr_category`` vocabulary in
scripts/memory_helpers.sh, keep every existing key and value, and never embed
any part of the captured output (it can carry remote URLs or tokens).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"

ALLOWED_CATEGORIES = {"push_rejected", "auth", "network", "validation", "other", "none"}
TOKEN_RE = re.compile(r"^[a-z0-9_-]{1,64}$")
FAKE_SECRET = "ghp_FAKESECRET123"
FAKE_AUTH_OUTPUT = (
	f"fatal: Authentication failed for 'https://x-access-token:{FAKE_SECRET}@github.com/o/r'"
)
TELEMETRY_PREFIX = "AI_MEMORY_TELEMETRY: "

# (script, classifier name, lessons-learned function signature, helper
# function signatures the lessons function needs, phase, source)
SCRIPT_SPECS = [
	pytest.param(
		"review_consolidate.sh",
		"review_consolidate_lessons_stderr_category",
		"emit_lessons_learned_records_from_consolidator_output()\n{",
		["is_truthy()\n{"],
		"review_autofix",
		"review_consolidate",
		id="review_consolidate",
	),
	pytest.param(
		"review_apply_fixes.sh",
		"review_apply_fixes_lessons_stderr_category",
		"emit_lessons_learned_for_out_of_plan_fix() {",
		["lessons_learned_truthy() {"],
		"review_autofix",
		"review_apply_fixes",
		id="review_apply_fixes",
	),
	pytest.param(
		"review_rb_judge.sh",
		"review_rb_judge_lessons_stderr_category",
		"emit_review_rb_lessons_learned_records() {",
		["flag_enabled() {"],
		"judge",
		"review_rb_judge",
		id="review_rb_judge",
	),
]


def _read_script(name: str) -> str:
	return (SCRIPTS_DIR / name).read_text(encoding="utf-8")


def _extract_bash_function(script: str, signature: str, after: str | None = None) -> str:
	"""Slice a bash function from its signature to its closing ``}`` line.

	``after`` names a marker that must precede the closing brace; the
	lessons-learned functions embed Python heredocs whose dict literals also
	close with a column-0 ``}``.
	"""
	start = script.index(signature)
	search_from = start if after is None else script.index(after, start)
	end = script.index("\n}\n", search_from)
	return script[start : end + 3]


def _classifier_source(script_name: str, classifier: str) -> str:
	script = _read_script(script_name)
	brace = "\n{" if script_name == "review_consolidate.sh" else " {"
	return _extract_bash_function(script, f"{classifier}(){brace}")


def _run_bash(source: str, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
	run_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C"}
	if env:
		run_env.update(env)
	return subprocess.run(
		["bash", "-c", source, "bash", *args],
		capture_output=True,
		text=True,
		env=run_env,
		timeout=60,
		check=False,
	)


CLASSIFIER_CASES = [
	("", "none"),
	(" ! [rejected] main -> main (non-fast-forward)", "push_rejected"),
	("error: failed to push some refs to 'origin'", "push_rejected"),
	(FAKE_AUTH_OUTPUT, "auth"),
	("HTTP 403 Forbidden", "auth"),
	("fatal: could not read Username for 'https://github.com'", "auth"),
	('  File "x.py", line 403, in main', "other"),
	("fatal: unable to access: Could not resolve host: github.com", "network"),
	("ssh: connect to host github.com port 22: Connection timed out", "network"),
	("AI_MEMORY_ERROR: issue_number is required", "validation"),
	("Traceback\nMemoryValidationError: bad record", "validation"),
	("AI_MEMORY_ERROR: git push exited 1", "other"),
	("boom", "other"),
]


@pytest.mark.parametrize("script_name,classifier,_sig,_helpers,_phase,_source", SCRIPT_SPECS)
@pytest.mark.parametrize("captured,expected", CLASSIFIER_CASES)
def test_classifier_maps_output_to_fixed_token(
	script_name, classifier, _sig, _helpers, _phase, _source, captured, expected
):
	fn = _classifier_source(script_name, classifier)
	result = _run_bash(f'set -euo pipefail\n{fn}\n{classifier} "$1"\n', captured)
	assert result.returncode == 0, result.stderr
	assert result.stdout == f"{expected}\n"
	token = result.stdout.strip()
	assert token in ALLOWED_CATEGORIES
	assert TOKEN_RE.match(token)
	assert FAKE_SECRET not in result.stdout + result.stderr
	assert "github.com" not in result.stdout + result.stderr


@pytest.mark.parametrize("script_name,classifier,_sig,_helpers,_phase,_source", SCRIPT_SPECS)
@pytest.mark.parametrize("captured,_expected", [c for c in CLASSIFIER_CASES if c[0]])
def test_classifier_matches_memory_stderr_category(
	tmp_path, script_name, classifier, _sig, _helpers, _phase, _source, captured, _expected
):
	# The review copies say they mirror _memory_stderr_category; keep them in step.
	ref_fn = _extract_bash_function(_read_script("memory_helpers.sh"), "_memory_stderr_category()\n{")
	err_file = tmp_path / "stderr.txt"
	err_file.write_text(captured + "\n", encoding="utf-8")
	ref = _run_bash(f'{ref_fn}\n_memory_stderr_category "$1"\n', str(err_file))
	got = _run_bash(f'{_classifier_source(script_name, classifier)}\n{classifier} "$1"\n', captured)
	assert ref.returncode == 0 and got.returncode == 0 and got.stdout == ref.stdout


@pytest.mark.parametrize("script_name,classifier,signature,helpers,phase,source", SCRIPT_SPECS)
def test_fail_open_payload_is_valid_json_with_category_and_no_captured_output(
	tmp_path, script_name, classifier, signature, helpers, phase, source
):
	script = _read_script(script_name)
	lessons_fn = _extract_bash_function(
		script, signature, after="lessons-learned write failed; continuing fail-open"
	)
	classifier_fn = _classifier_source(script_name, classifier)
	helper_fns = "\n".join(_extract_bash_function(script, sig) for sig in helpers)

	raw_file = tmp_path / "consolidator_raw.txt"
	raw_file.write_text("=== ISSUE 001 ===\nCLASSIFICATION: non-actionable\n=== END ISSUE 001 ===\n")
	changed_files = tmp_path / "pr_changed_files.txt"
	changed_files.write_text("scripts/example.sh\n")

	# The stub writer fails the way a rejected memory push would, with a
	# token-bearing remote URL on stderr. The payload must not echo it.
	stubs = f"""
python3()
{{
	cat >/dev/null 2>&1 || true
	printf '%s\\n' "{FAKE_AUTH_OUTPUT}" >&2
	return 1
}}
git()
{{
	printf '%s\\n' scripts/example.sh
}}
first_linked_issue_number()
{{
	printf '%s\\n' 7
}}
"""
	call = {
		"review_consolidate.sh": "emit_lessons_learned_records_from_consolidator_output",
		"review_apply_fixes.sh": "emit_lessons_learned_for_out_of_plan_fix",
		"review_rb_judge.sh": "emit_review_rb_lessons_learned_records 7 8 '{\"verdict\":\"x\"}'",
	}[script_name]
	source_text = (
		f"set -euo pipefail\n{helper_fns}\n{stubs}\n{classifier_fn}\n{lessons_fn}\n{call}\n"
	)
	result = _run_bash(
		source_text,
		env={
			"SUPPORT_SCRIPTS_DIR": str(tmp_path),
			"CONSOLIDATOR_RAW_FILE": str(raw_file),
			"PR_CHANGED_FILES_FILE": str(changed_files),
			"PR_NUMBER": "8",
		},
	)
	assert result.returncode == 0, result.stderr
	combined = result.stdout + result.stderr
	assert FAKE_SECRET not in combined
	assert "x-access-token" not in combined

	telemetry_lines = [
		line for line in result.stderr.splitlines() if line.startswith(TELEMETRY_PREFIX)
	]
	assert len(telemetry_lines) == 1, result.stderr
	payload = json.loads(telemetry_lines[0][len(TELEMETRY_PREFIX) :])
	assert payload == {
		"count": 0,
		"fail_open": True,
		"ok": False,
		"op": "write_lessons_learned",
		"phase": phase,
		"source": source,
		"stderr_category": "auth",
	}
	assert payload["stderr_category"] in ALLOWED_CATEGORIES


@pytest.mark.parametrize("script_name,_classifier,_sig,_helpers,phase,source", SCRIPT_SPECS)
def test_single_fail_open_payload_line_carries_category(
	script_name, _classifier, _sig, _helpers, phase, source
):
	script = _read_script(script_name)
	payload_lines = [
		line
		for line in script.splitlines()
		if '"op":"write_lessons_learned"' in line and '"fail_open":true' in line
	]
	assert len(payload_lines) == 1, payload_lines
	line = payload_lines[0]
	assert '"stderr_category":"%s"' in line
	assert f'"phase":"{phase}","source":"{source}","stderr_category":"%s"}}' in line
	assert '"count":0,"fail_open":true,"ok":false,"op":"write_lessons_learned"' in line
	# The category value is always a literal checked against the fixed set.
	assert "push_rejected|auth|network|validation|other|none) ;;" in script
