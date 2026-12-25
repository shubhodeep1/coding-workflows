"""Judge-output parsers find a valid object even when a string value holds a lone brace.

The review-blocked judge for PR #11346 (run 49775985266) wrote one prose line and then
a valid one-line JSON verdict whose ``fix_description`` quoted a shell line with a lone
closing brace. A brace counter that ignores JSON string boundaries reached depth 0 too
early, never found the object, and the run stopped with ``json_parse_failed``.

Issue #11394 replaced the brace counter in all four parser copies with a string-aware
scan (``json.JSONDecoder().raw_decode`` from each opening brace). These tests extract
the real snippets from ``scripts/review_rb_judge.sh`` and
``scripts/orchestrate_poll_process.sh`` and run them through ``bash``, so the shell's own
double-quote expansion of the inline ``python3 -c`` bodies is what gets exercised.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
RB_JUDGE_SCRIPT = REPO_ROOT / "scripts" / "review_rb_judge.sh"
POLL_SCRIPT = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"

JSON_MARKER = "__PARSED_JSON__"
PARSE_FAILED_WARNING = "::warning::Could not parse review-blocked judge output — needs human intervention."

PROSE_LINE = "Decision: fix. The PR breaks the scaler loop; the change is one guard line.\n"

VERDICT = {
	"action": "fix",
	"review_state": "REQUEST_CHANGES",
	"status": "ok",
	"justification": "The new loop never exits when the droplet list is empty.",
	"fix_description": (
		"In scripts/runner_scaler.sh add `[ -n \"$ids\" ] || return 0` before the closing `}` "
		"(line 76 of the function)."
	),
	"remaining_issues_summary": "wrap the call in { ... } when retrying",
	"metadata": {"run": 49775985266},
	"new_issue": None,
}


def _single_index(text: str, needle: str, start: int = 0) -> int:
	assert text.count(needle) == 1, f"anchor {needle!r} must appear exactly once"
	return text.index(needle, start)


def _extract_function(text: str, name: str) -> str:
	start = _single_index(text, f"\n{name}() {{\n") + 1
	end = text.index("\n}\n", start) + 3
	return text[start:end]


def _rb_judge_slice() -> str:
	text = RB_JUDGE_SCRIPT.read_text(encoding="utf-8")
	start = _single_index(text, '\nJUDGE_JSON=""\nJUDGE_JSON="$(') + 1
	tail = 'echo "judge_skip_reason=json_parse_failed" >> "$GITHUB_OUTPUT"\n  exit 0\nfi\n'
	end = text.index(tail, start) + len(tail)
	return text[start:end] + f'printf \'{JSON_MARKER}%s\' "${{JUDGE_JSON}}"\n'


def _poller_rb_slice() -> str:
	text = POLL_SCRIPT.read_text(encoding="utf-8")
	start = _single_index(text, 'RB_JUDGE_JSON="$(python3 -c "')
	tail = '" 2>/dev/null || echo "")"\n'
	end = text.index(tail, start) + len(tail)
	return text[start:end] + f'printf \'{JSON_MARKER}%s\' "${{RB_JUDGE_JSON}}"\n'


def _status_function_script() -> str:
	text = POLL_SCRIPT.read_text(encoding="utf-8")
	fn = _extract_function(text, "extract_judge_json_with_status")
	return fn + f'printf \'{JSON_MARKER}\'\nextract_judge_json_with_status "$1"\n'


def _robust_function_script() -> str:
	text = POLL_SCRIPT.read_text(encoding="utf-8")
	fn = _extract_function(text, "_robust_parse_json_file")
	return fn + f'printf \'{JSON_MARKER}\'\n_robust_parse_json_file "$1"\n'


SITES = {
	"review_rb_judge": _rb_judge_slice,
	"poller_rb_judge": _poller_rb_slice,
	"extract_judge_json_with_status": _status_function_script,
	"robust_parse_json_file": _robust_function_script,
}


def _run_site(site: str, raw: str, tmp_path: Path):
	output_file = tmp_path / "judge_output.txt"
	output_file.write_text(raw, encoding="utf-8")
	github_output = tmp_path / "github_output.txt"
	github_output.write_text("", encoding="utf-8")
	runtime_dir = tmp_path / "runtime"
	runtime_dir.mkdir(exist_ok=True)
	env = dict(os.environ)
	env.update({
		"PYTHONDONTWRITEBYTECODE": "1",
		"RB_JUDGE_OUTPUT": str(output_file),
		"RB_JUDGE_OUTPUT_FILE": str(output_file),
		"GITHUB_OUTPUT": str(github_output),
		"RUNTIME_DIR": str(runtime_dir),
	})
	proc = subprocess.run(
		["bash", "-c", SITES[site](), "_", str(output_file)],
		capture_output=True,
		text=True,
		env=env,
		check=False,
		cwd=str(tmp_path),
	)
	parsed = ""
	if JSON_MARKER in proc.stdout:
		parsed = proc.stdout.split(JSON_MARKER, 1)[1].strip()
	return proc, parsed, github_output.read_text(encoding="utf-8")


def test_fixture_reproduces_the_run_49775985266_shape():
	raw = PROSE_LINE + json.dumps(VERDICT)
	assert raw.count("{") == 3
	assert raw.count("}") == 4
	assert "before the closing `}` (line 76" in raw
	with pytest.raises(json.JSONDecodeError):
		json.loads(raw.strip())


@pytest.mark.parametrize("site", sorted(SITES))
def test_prose_then_object_with_lone_brace_in_string_parses(site, tmp_path):
	proc, parsed, github_output = _run_site(site, PROSE_LINE + json.dumps(VERDICT), tmp_path)
	assert parsed, f"no JSON parsed; stdout={proc.stdout!r} stderr={proc.stderr!r}"
	assert json.loads(parsed) == VERDICT
	assert "json_parse_failed" not in github_output


@pytest.mark.parametrize("site", sorted(SITES))
def test_fenced_json_block_still_parses(site, tmp_path):
	raw = "Here is my verdict:\n\n```json\n" + json.dumps(VERDICT, indent=2) + "\n```\n\nThanks.\n"
	proc, parsed, _github_output = _run_site(site, raw, tmp_path)
	assert parsed, f"no JSON parsed; stdout={proc.stdout!r} stderr={proc.stderr!r}"
	assert json.loads(parsed) == VERDICT


@pytest.mark.parametrize("site", sorted(SITES))
@pytest.mark.parametrize("raw", [
	"I could not decide; the diff is too large to judge.\n",
	"The verdict is {not json} and nothing else.\n",
], ids=["plain_prose", "brace_prose"])
def test_output_without_json_still_fails(site, raw, tmp_path):
	proc, parsed, github_output = _run_site(site, raw, tmp_path)
	assert parsed == ""
	if site == "review_rb_judge":
		assert "judge_skip_reason=json_parse_failed" in github_output
		assert PARSE_FAILED_WARNING in proc.stdout


def test_status_parser_skips_object_without_status(tmp_path):
	first = {"action": "fix", "note": "a lone } here"}
	second = {"status": "resolved", "reason": "done"}
	raw = PROSE_LINE + json.dumps(first) + "\n" + json.dumps(second)
	proc, parsed, _github_output = _run_site("extract_judge_json_with_status", raw, tmp_path)
	assert parsed, f"no JSON parsed; stdout={proc.stdout!r} stderr={proc.stderr!r}"
	assert json.loads(parsed) == second


def test_error_texts_and_outputs_are_preserved():
	rb_text = RB_JUDGE_SCRIPT.read_text(encoding="utf-8")
	poll_text = POLL_SCRIPT.read_text(encoding="utf-8")
	assert "print('Could not parse review-blocked judge JSON', file=sys.stderr)" in rb_text
	assert PARSE_FAILED_WARNING in rb_text
	assert 'echo "judge_skip_reason=json_parse_failed" >> "$GITHUB_OUTPUT"' in rb_text
	assert "print('Could not parse review-blocked judge JSON', file=sys.stderr)" in poll_text
	assert 'echo "::warning::Could not parse review-blocked judge output for #${rb_issue}"' in poll_text
	assert "print('Could not parse JSON output', file=sys.stderr)" in poll_text
	for text in (rb_text, poll_text):
		assert "brace_depth" not in text


def _stall_judge_guard_script() -> str:
	text = POLL_SCRIPT.read_text(encoding="utf-8")
	fn = _extract_function(text, "_robust_parse_json_file")
	anchor = '  judge_json="$(_robust_parse_json_file "${stall_judge_output_file}")"\n'
	start = _single_index(text, anchor)
	end = text.index('  if [ -z "${judge_json}" ]; then\n', start)
	block = text[start:end]
	return (
		fn
		+ 'stall_judge_output_file="$1"\n'
		+ block
		+ f'printf \'{JSON_MARKER}%s\' "${{judge_json}}"\n'
	)


@pytest.mark.parametrize("raw", [
	'{"action":"retrigger_review","evidence":{"run":123},"justification":"cut off',
	'{"diagnostics":{"note":"x"},"justification":"cut off',
	"The verdict is {not json} and nothing else.\n",
], ids=["truncated_nested_no_action", "truncated_nested_note", "brace_prose"])
def test_stall_judge_rejects_fragment_without_action(raw, tmp_path):
	SITES["stall_judge_guard"] = _stall_judge_guard_script
	try:
		proc, parsed, _github_output = _run_site("stall_judge_guard", raw, tmp_path)
	finally:
		SITES.pop("stall_judge_guard", None)
	assert JSON_MARKER in proc.stdout, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
	assert parsed == ""


def test_stall_judge_keeps_verdict_with_action(tmp_path):
	verdict = {"action": "retrigger_review", "justification": "quote `}` here"}
	SITES["stall_judge_guard"] = _stall_judge_guard_script
	try:
		proc, parsed, _github_output = _run_site("stall_judge_guard", PROSE_LINE + json.dumps(verdict), tmp_path)
	finally:
		SITES.pop("stall_judge_guard", None)
	assert parsed, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
	assert json.loads(parsed) == verdict
