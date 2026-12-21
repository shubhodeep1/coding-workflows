"""Judge JSON parsers accept a valid object after prose with unbalanced braces in strings.

The review-blocked judge on coding-workflows PR #11091 (run 49547397025) wrote one
prose line, a blank line and then a valid JSON object whose string values held
shell variable fragments such as ``${VAR`` without the closing brace. The parsers'
brace counter does not skip JSON strings, so it never closed the object, the
first ``json.loads`` failed on the prose, and the run stopped with
``json_parse_failed`` ("judge LLM failed") although the verdict was valid.

These tests run the real parser snippets from ``scripts/review_rb_judge.sh`` and
``scripts/orchestrate_poll_process.sh`` on that shape of output.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
RB_JUDGE_SCRIPT = REPO_ROOT / "scripts" / "review_rb_judge.sh"
POLL_SCRIPT = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"

PROSE_PREAMBLE = "Decision: **fix**. The PR causes the orchestrate-poll failure and the fix is two small edits.\n\n"


def _verdict(extra_key: str, extra_value: str) -> dict:
	return {
		extra_key: extra_value,
		"review_state": "REQUEST_CHANGES",
		"justification": (
			"The step reads \"${SUPPORT_SCRIPTS_DIR:-}/x.sh\" and the case arm "
			"\"${GITHUB_WORKSPACE}/.codex-workflow-src/\"*) is fine, but `${PR_NUMBER` "
			"and `{` stay open in the excerpt."
		),
		"new_issue": None,
	}


def _python_c_snippet(script_text: str, anchor: str, path_expr: str) -> str:
	"""Return the python -c body that follows ``anchor``, unescaped as bash would pass it."""
	start = script_text.index(anchor)
	body_start = script_text.index('python3 -c "', start) + len('python3 -c "')
	body_end = script_text.index('" 2>/dev/null', body_start)
	body = script_text[body_start:body_end]
	body = body.replace("\\`", "`")
	return body.replace(path_expr, "{path}")


def _run_snippet(body: str, raw: str, tmp_path: Path) -> str:
	output_file = tmp_path / "judge_output.txt"
	output_file.write_text(raw, encoding="utf-8")
	code = body.replace("{path}", str(output_file))
	proc = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False)
	return proc.stdout


RB_SNIPPETS = [
	pytest.param(RB_JUDGE_SCRIPT, "# Parse judge output", "${RB_JUDGE_OUTPUT}", id="review_rb_judge"),
	pytest.param(POLL_SCRIPT, "      # Parse judge output\n      RB_JUDGE_JSON=", "${RB_JUDGE_OUTPUT_FILE}", id="poller_rb_judge"),
]


@pytest.mark.parametrize("script, anchor, path_expr", RB_SNIPPETS)
def test_rb_judge_parser_accepts_object_after_prose_with_unbalanced_string_braces(script, anchor, path_expr, tmp_path):
	body = _python_c_snippet(script.read_text(encoding="utf-8"), anchor, path_expr)
	verdict = _verdict("action", "fix")
	out = _run_snippet(body, PROSE_PREAMBLE + json.dumps(verdict), tmp_path)
	assert json.loads(out) == verdict


@pytest.mark.parametrize("script, anchor, path_expr", RB_SNIPPETS)
def test_rb_judge_parser_still_rejects_output_without_a_verdict(script, anchor, path_expr, tmp_path):
	body = _python_c_snippet(script.read_text(encoding="utf-8"), anchor, path_expr)
	raw = PROSE_PREAMBLE + 'The verdict was {"action": "fix", "justification": "cut off'
	assert _run_snippet(body, raw, tmp_path) == ""


@pytest.mark.parametrize("script, anchor, path_expr", RB_SNIPPETS)
def test_rb_judge_parser_keeps_plain_json_path(script, anchor, path_expr, tmp_path):
	body = _python_c_snippet(script.read_text(encoding="utf-8"), anchor, path_expr)
	verdict = {"action": "skip", "justification": "balanced {braces} only"}
	out = _run_snippet(body, json.dumps(verdict), tmp_path)
	assert json.loads(out) == verdict


@pytest.mark.parametrize("script, anchor, path_expr", RB_SNIPPETS)
def test_rb_judge_parser_fallback_skips_object_without_a_string_action(script, anchor, path_expr, tmp_path):
	body = _python_c_snippet(script.read_text(encoding="utf-8"), anchor, path_expr)
	verdict = _verdict("action", "fix")
	raw = PROSE_PREAMBLE + 'x ${X {"action": null} ' + json.dumps(verdict)
	assert json.loads(_run_snippet(body, raw, tmp_path)) == verdict


def _status_heredoc() -> str:
	text = POLL_SCRIPT.read_text(encoding="utf-8")
	start = text.index("extract_judge_json_with_status() {")
	body_start = text.index("<<'PY'", start)
	body_start = text.index("\n", body_start) + 1
	body_end = text.index("\nPY\n", body_start)
	return text[body_start:body_end]


def test_status_judge_parser_accepts_object_after_prose_with_unbalanced_string_braces(tmp_path):
	verdict = _verdict("status", "resolved")
	output_file = tmp_path / "judge_output.txt"
	output_file.write_text(PROSE_PREAMBLE + json.dumps(verdict), encoding="utf-8")
	proc = subprocess.run(
		[sys.executable, "-I", "-c", _status_heredoc(), str(output_file)],
		capture_output=True,
		text=True,
		check=False,
	)
	assert json.loads(proc.stdout) == verdict


def test_status_judge_parser_rejects_object_without_status(tmp_path):
	output_file = tmp_path / "judge_output.txt"
	output_file.write_text(PROSE_PREAMBLE + json.dumps(_verdict("action", "fix")), encoding="utf-8")
	proc = subprocess.run(
		[sys.executable, "-I", "-c", _status_heredoc(), str(output_file)],
		capture_output=True,
		text=True,
		check=False,
	)
	assert proc.returncode != 0
	assert proc.stdout == ""


def test_fixture_reproduces_the_brace_counter_failure():
	"""The fixture must defeat a brace counter that ignores strings, or the tests prove nothing."""
	raw = PROSE_PREAMBLE + json.dumps(_verdict("action", "fix"))
	depth = 0
	for ch in raw:
		if ch == "{":
			depth += 1
		elif ch == "}":
			depth -= 1
	assert depth != 0
	assert re.search(r"\$\{PR_NUMBER`", raw)
