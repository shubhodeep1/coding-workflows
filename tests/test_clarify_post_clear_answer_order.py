#!/usr/bin/env python3
"""Clarify's clear path posts /answer before the "task appears clear" note.

Issue #10957: a rate-limited `/answer` post used to fail after the note
claiming "/answer was auto-posted" had already landed, leaving a false claim
on the issue. `/answer` now goes first and stays fatal; the informational note
after it is best-effort and only warns.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]

ANSWER_BODY = "/answer [auto-answered-by-clarify]"
NOTE_BODY = "-f body=$'The task appears clear.\\n"
WARNING = "::warning::clarify: /answer [auto-answered-by-clarify] was posted"


def _post_clear_run_body() -> str:
	clarify = yaml.safe_load((REPO_ROOT / ".github/workflows/clarify.yml").read_text())["jobs"]["clarify"]
	step = next(step for step in clarify["steps"] if step.get("name") == "Post clear-to-proceed comment")
	assert step["id"] == "post_clear"
	return step["run"].replace("${{ github.repository }}", "o/r")


def test_post_clear_order_is_label_answer_note() -> None:
	body = _post_clear_run_body()
	label = body.index("--add-label 'ai:planning'")
	answer = body.index(ANSWER_BODY)
	note = body.index(NOTE_BODY)
	assert label < answer < note
	assert "--idempotent" not in body
	assert "GH_RETRY_IDEMPOTENT" not in body


def _write_stubs(support: Path) -> None:
	support.mkdir()
	(support / "gh_helpers.sh").write_text(
		"""gh_retry() {
  local tag=other
  case "$*" in
    *"issue edit"*) tag=label ;;
    *"/answer [auto-answered-by-clarify]"*) tag=answer ;;
    *"The task appears clear."*) tag=note ;;
  esac
  printf '%s\\n' "$tag" >> "$CALL_LOG"
  if [ "$tag" = "${FAIL_ON:-}" ]; then
    return 1
  fi
  printf '{}\\n'
}
"""
	)
	(support / "label_helpers.sh").write_text("ensure_label_exists() { return 0; }\n")


@pytest.mark.parametrize(
	("fail_on", "expect_rc_zero", "expected_calls", "expect_warning"),
	[
		("", True, ["label", "answer", "note"], False),
		("answer", False, ["label", "answer"], False),
		("note", True, ["label", "answer", "note"], True),
	],
)
def test_post_clear_behaviour(
	tmp_path: Path,
	fail_on: str,
	expect_rc_zero: bool,
	expected_calls: list[str],
	expect_warning: bool,
) -> None:
	support = tmp_path / "support"
	_write_stubs(support)
	call_log = tmp_path / "calls.log"
	call_log.write_text("")
	env = {
		"PATH": "/usr/bin:/bin",
		"SUPPORT_SCRIPTS_DIR": str(support),
		"ISSUE_NUMBER": "1",
		"CALL_LOG": str(call_log),
		"FAIL_ON": fail_on,
	}
	result = subprocess.run(
		["bash", "-c", _post_clear_run_body()],
		env=env,
		capture_output=True,
		text=True,
		check=False,
	)
	calls = call_log.read_text().split()
	assert calls == expected_calls, result.stdout + result.stderr
	if expect_rc_zero:
		assert result.returncode == 0, result.stdout + result.stderr
	else:
		assert result.returncode != 0
		assert "note" not in calls
	assert (WARNING in result.stdout) is expect_warning
