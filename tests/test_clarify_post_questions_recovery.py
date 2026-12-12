#!/usr/bin/env python3
"""Clarify's question post recovers from a failed POST (issue #11164).

`gh_retry` makes a single attempt for an unsafe POST (#6634), so a POST that
GitHub rejected (run 48759321689: a transient GH_PAT rate limit) used to fail
the "Post clarification questions" step at once. The step now looks for the
comment that may have landed anyway (marker body, created at or after the step
start, authored by the token identity) and reuses it; otherwise it waits a
bounded time and POSTs once more. Each failure-path outcome logs one
`CLARIFY_POST` line.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
STEP_NAME = "Post clarification questions"
MARKER = "<!-- ai:clarification-questions -->"
OUR_LOGIN = "pipeline-bot"
IN_WINDOW = "2999-01-01T00:00:00Z"
BEFORE_WINDOW = "2000-01-01T00:00:00Z"


def _step() -> dict:
	clarify = yaml.safe_load((REPO_ROOT / ".github/workflows/clarify.yml").read_text())["jobs"]["clarify"]
	return next(step for step in clarify["steps"] if step.get("name") == STEP_NAME)


def _run_body() -> str:
	return _step()["run"].replace("${{ github.repository }}", "o/r")


GH_STUB = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "${GH_CALL_LOG}"
if [ "$1" = "api" ] && [ "$2" = "user" ]; then
  if [ "${GH_USER_FAIL:-false}" = "true" ]; then
    exit 1
  fi
  printf '%s\n' "${GH_USER_LOGIN}"
  exit 0
fi
case "$2" in
  *"/comments?"*)
    if [ "${GH_LIST_FAIL:-false}" = "true" ]; then
      exit 1
    fi
    n="$(grep -c -- '/comments?' "${GH_CALL_LOG}")"
    if [ "${n}" -ge 2 ] && [ "${GH_LIST_FAIL_AFTER:-false}" = "true" ]; then
      exit 1
    fi
    if [ "${n}" -ge 2 ] && [ -n "${GH_LIST_FILE_AFTER:-}" ]; then
      cat "${GH_LIST_FILE_AFTER}"
      exit 0
    fi
    cat "${GH_LIST_FILE}"
    exit 0
    ;;
  *"/comments")
    n="$(grep -c -- '-f body=' "${GH_CALL_LOG}")"
    result="$(printf '%s' "${GH_POST_RESULTS}" | cut -d, -f"${n}")"
    if [ "${result}" = "fail" ]; then
      echo "rate limited" >&2
      exit 1
    fi
    printf '{"id":%s}\n' "${result}"
    exit 0
    ;;
esac
exit 3
"""

SLEEP_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$1" >> "${SLEEP_LOG}"
"""


QUESTIONS_TEXT = "**Q1: x**\n- **A** -- y (RECOMMENDED)\n"
# The body this step posts for QUESTIONS_TEXT (GitHub returns it without the
# trailing newline that `$(cat ...)` strips).
OWN_BODY = MARKER + "\nClarification required\n\n" + QUESTIONS_TEXT + "\nReply with:\n/answer"


def _comment(cid: int, login: str, created_at: str, body: str = OWN_BODY) -> dict:
	return {"id": cid, "body": body, "created_at": created_at, "updated_at": created_at, "user": {"login": login}}


def _run(
	tmp_path: Path,
	*,
	post_results: str,
	comments: list[dict] | None = None,
	list_fail: bool = False,
	user_fail: bool = False,
	wait_secs: str | None = "0",
	comments_after: list[dict] | None = None,
	list_fail_after: bool = False,
) -> dict:
	support = tmp_path / "support"
	support.mkdir()
	(support / "gh_helpers.sh").write_text('gh_retry() { "$@"; }\n')
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir()
	(bin_dir / "gh").write_text(GH_STUB)
	(bin_dir / "sleep").write_text(SLEEP_STUB)
	for stub in ("gh", "sleep"):
		os.chmod(bin_dir / stub, 0o755)
	runtime = tmp_path / "runtime"
	runtime.mkdir()
	questions = tmp_path / "questions.txt"
	questions.write_text(QUESTIONS_TEXT)
	list_file = tmp_path / "comments.json"
	list_file.write_text(json.dumps(comments or []))
	list_file_after = tmp_path / "comments_after.json"
	list_file_after.write_text(json.dumps(comments_after or []))
	output = tmp_path / "github_output"
	output.write_text("")
	call_log = tmp_path / "gh_calls.log"
	call_log.write_text("")
	sleep_log = tmp_path / "sleep.log"
	sleep_log.write_text("")
	env = {
		"PATH": f"{bin_dir}:/usr/bin:/bin",
		"SUPPORT_SCRIPTS_DIR": str(support),
		"QUESTIONS_FILE": str(questions),
		"RUNTIME_DIR": str(runtime),
		"GITHUB_OUTPUT": str(output),
		"ISSUE_NUMBER": "7",
		"CLARIFY_HUMAN_ANSWER_REQUESTED": "false",
		"GH_CALL_LOG": str(call_log),
		"GH_POST_RESULTS": post_results,
		"GH_LIST_FILE": str(list_file),
		"GH_LIST_FAIL": "true" if list_fail else "false",
		"GH_LIST_FAIL_AFTER": "true" if list_fail_after else "false",
		"GH_LIST_FILE_AFTER": str(list_file_after) if comments_after is not None else "",
		"GH_USER_FAIL": "true" if user_fail else "false",
		"GH_USER_LOGIN": OUR_LOGIN,
		"SLEEP_LOG": str(sleep_log),
	}
	if wait_secs is not None:
		env["CLARIFY_POST_RETRY_WAIT_SECS"] = wait_secs
	result = subprocess.run(["bash", "-c", _run_body()], env=env, capture_output=True, text=True, check=False)
	calls = [line for line in call_log.read_text().splitlines() if line]
	return {
		"rc": result.returncode,
		"stdout": result.stdout,
		"log": result.stdout + result.stderr,
		"posts": [c for c in calls if "-f body=" in c],
		"lists": [c for c in calls if "/comments?" in c],
		"users": [c for c in calls if c.startswith("api user")],
		"sleeps": sleep_log.read_text().split(),
		"output": output.read_text(),
		"comment_txt": (runtime / "clarification_comment.txt"),
	}


def _clarify_post_lines(stdout: str) -> list[str]:
	return [line for line in stdout.splitlines() if line.startswith("CLARIFY_POST ")]


def test_step_contract_is_preserved() -> None:
	step = _step()
	assert step["id"] == "post_questions"
	assert step["if"].startswith("steps.refctx.outputs.label_missing_hold != 'true'")
	assert set(step["env"]) == {
		"GH_TOKEN",
		"AI_COMMENT_SIGNING_SECRET",
		"AI_COMMENT_JOB_TOKEN",
		"CLARIFY_HUMAN_ANSWER_REQUESTED",
	}
	body = step["run"]
	assert "--idempotent" not in body
	assert "GH_RETRY_IDEMPOTENT" not in body
	assert "per_page=100" in body
	assert "comments?since=${CLARIFY_POST_STEP_STARTED_AT}" in body
	assert 'CLARIFY_POST_RETRY_WAIT_SECS:-60' in body
	# The step start is recorded before the first POST.
	assert body.index("CLARIFY_POST_STEP_STARTED_AT=") < body.index('-f body="$(cat')


def test_first_post_succeeds_unchanged(tmp_path: Path) -> None:
	res = _run(tmp_path, post_results="101")
	assert res["rc"] == 0, res["log"]
	assert len(res["posts"]) == 1
	assert res["lists"] == [] and res["users"] == [] and res["sleeps"] == []
	assert _clarify_post_lines(res["stdout"]) == []
	assert res["stdout"] == '{"id":101}\n'
	assert res["output"] == "comment_id=101\n"
	assert res["comment_txt"].read_text().startswith(MARKER + "\nClarification required\n")


def test_post_fails_and_our_comment_exists_recovers(tmp_path: Path) -> None:
	comments = [
		_comment(5, OUR_LOGIN, BEFORE_WINDOW),
		_comment(202, OUR_LOGIN.upper(), IN_WINDOW),
	]
	res = _run(tmp_path, post_results="fail,303", comments=comments)
	assert res["rc"] == 0, res["log"]
	assert len(res["posts"]) == 1, "no second POST when our comment landed"
	assert len(res["lists"]) == 1 and len(res["users"]) == 1
	assert res["sleeps"] == []
	assert _clarify_post_lines(res["stdout"]) == ["CLARIFY_POST outcome=recovered comment_id=202"]
	assert res["output"] == "comment_id=202\n"
	assert res["comment_txt"].exists()
	list_call = res["lists"][0]
	assert "repos/o/r/issues/7/comments?since=" in list_call and "per_page=100" in list_call


def test_marker_comment_by_another_login_is_not_recovered(tmp_path: Path) -> None:
	comments = [_comment(404, "stranger", IN_WINDOW)]
	res = _run(tmp_path, post_results="fail,505", comments=comments)
	assert res["rc"] == 0, res["log"]
	assert len(res["posts"]) == 2
	# Two lookups (before and after the wait) but one /user call: the login is cached.
	assert len(res["lists"]) == 2 and len(res["users"]) == 1
	assert _clarify_post_lines(res["stdout"]) == ["CLARIFY_POST outcome=retried wait_secs=0 comment_id=505"]
	assert res["output"] == "comment_id=505\n"


def test_our_marker_comment_with_other_questions_is_not_recovered(tmp_path: Path) -> None:
	# An overlapping clarify run's comment (same login, other questions) is not ours.
	other = OWN_BODY.replace("**Q1: x**", "**Q1: something else**")
	comments = [_comment(12, OUR_LOGIN, IN_WINDOW, body=other)]
	res = _run(tmp_path, post_results="fail,616", comments=comments)
	assert res["rc"] == 0, res["log"]
	assert len(res["posts"]) == 2
	assert res["users"] == [], "no /user call without a matching candidate"
	assert _clarify_post_lines(res["stdout"]) == ["CLARIFY_POST outcome=retried wait_secs=0 comment_id=616"]
	assert res["output"] == "comment_id=616\n"


def test_our_comment_with_crlf_and_trailing_text_is_recovered(tmp_path: Path) -> None:
	body = OWN_BODY.replace("\n", "\r\n") + "\r\n\r\n<!-- trailer -->"
	comments = [_comment(13, OUR_LOGIN, IN_WINDOW, body=body)]
	res = _run(tmp_path, post_results="fail,626", comments=comments)
	assert res["rc"] == 0, res["log"]
	assert len(res["posts"]) == 1
	assert _clarify_post_lines(res["stdout"]) == ["CLARIFY_POST outcome=recovered comment_id=13"]


def test_our_marker_comment_before_window_is_not_recovered(tmp_path: Path) -> None:
	comments = [_comment(9, OUR_LOGIN, BEFORE_WINDOW)]
	res = _run(tmp_path, post_results="fail,606", comments=comments)
	assert res["rc"] == 0, res["log"]
	assert len(res["posts"]) == 2
	assert res["users"] == [], "no /user call without a candidate"
	assert "outcome=retried" in res["stdout"]
	assert res["output"] == "comment_id=606\n"


def test_non_marker_comment_by_us_is_not_recovered(tmp_path: Path) -> None:
	comments = [_comment(10, OUR_LOGIN, IN_WINDOW, body="Some other note " + MARKER)]
	res = _run(tmp_path, post_results="fail,707", comments=comments)
	assert res["rc"] == 0, res["log"]
	assert len(res["posts"]) == 2
	assert res["users"] == []
	assert res["output"] == "comment_id=707\n"


def test_no_candidates_retry_succeeds(tmp_path: Path) -> None:
	res = _run(tmp_path, post_results="fail,808", comments=[])
	assert res["rc"] == 0, res["log"]
	assert len(res["posts"]) == 2
	assert res["users"] == []
	assert res["sleeps"] == ["0"]
	assert _clarify_post_lines(res["stdout"]) == ["CLARIFY_POST outcome=retried wait_secs=0 comment_id=808"]
	assert res["output"] == "comment_id=808\n"
	assert res["comment_txt"].exists()


def test_both_posts_fail(tmp_path: Path) -> None:
	res = _run(tmp_path, post_results="fail,fail", comments=[])
	assert res["rc"] != 0
	assert len(res["posts"]) == 2
	assert _clarify_post_lines(res["stdout"]) == ["CLARIFY_POST outcome=fail reason=retry_failed"]
	assert res["output"] == ""


def test_list_failure_fails_closed_without_retry(tmp_path: Path) -> None:
	res = _run(tmp_path, post_results="fail,909", list_fail=True)
	assert res["rc"] != 0
	assert len(res["posts"]) == 1
	assert res["sleeps"] == []
	assert _clarify_post_lines(res["stdout"]) == ["CLARIFY_POST outcome=fail reason=lookup_failed"]
	assert res["output"] == ""


def test_unverified_login_fails_closed_without_retry(tmp_path: Path) -> None:
	comments = [_comment(11, OUR_LOGIN, IN_WINDOW)]
	res = _run(tmp_path, post_results="fail,111", comments=comments, user_fail=True)
	assert res["rc"] != 0
	assert len(res["posts"]) == 1
	assert len(res["users"]) == 1
	assert _clarify_post_lines(res["stdout"]) == ["CLARIFY_POST outcome=fail reason=login_unverified"]
	assert res["output"] == ""


@pytest.mark.parametrize(
	("wait_secs", "expected"),
	[
		("999", "300"),
		("12345", "300"),
		("abc", "60"),
		("", "60"),
		(None, "60"),
		("0", "0"),
		("045", "45"),
		("0010", "10"),
		("0000", "0"),
		("000301", "300"),
	],
)
def test_retry_wait_is_clamped(tmp_path: Path, wait_secs: str | None, expected: str) -> None:
	res = _run(tmp_path, post_results="fail,121", comments=[], wait_secs=wait_secs)
	assert res["rc"] == 0, res["log"]
	assert res["sleeps"] == [expected]
	assert f"CLARIFY_POST outcome=retried wait_secs={expected} comment_id=121" in res["stdout"]


def test_comment_landing_during_wait_is_recovered_without_second_post(tmp_path: Path) -> None:
	res = _run(tmp_path, post_results="fail,131", comments=[], comments_after=[_comment(141, OUR_LOGIN, IN_WINDOW)])
	assert res["rc"] == 0, res["log"]
	assert len(res["posts"]) == 1, "no retry POST when our comment landed during the wait"
	assert len(res["lists"]) == 2 and len(res["users"]) == 1
	assert res["sleeps"] == ["0"]
	assert _clarify_post_lines(res["stdout"]) == ["CLARIFY_POST outcome=recovered comment_id=141"]
	assert res["output"] == "comment_id=141\n"


def test_lookup_failure_after_wait_fails_closed_without_retry(tmp_path: Path) -> None:
	res = _run(tmp_path, post_results="fail,151", comments=[], list_fail_after=True)
	assert res["rc"] != 0
	assert len(res["posts"]) == 1
	assert len(res["lists"]) == 2
	assert _clarify_post_lines(res["stdout"]) == ["CLARIFY_POST outcome=fail reason=lookup_failed"]
	assert res["output"] == ""
