"""Behaviour of scripts/validate_scheduled_sink.sh (issue #7553).

The sink keeps one `ai:scheduled-validation-failed` issue per repository: it
opens it on a red scheduled run (one WARNING), edits it in place while the
default branch stays red, closes it (close before comment) when a later run
passes, and never writes after a failed identity or issue-list read. Only an
issue the GH_PAT login wrote with the exact first-line marker counts.

Issue #10740 adds the fix issue hand-off: a consecutive-failure counter on
line 2 of the sink body, one `ai:engine-claude` fix issue per sink issue once
the counter reaches SCHEDULED_VALIDATION_FIX_AFTER_FAILURES, a comment on it
when the sink closes, the redacted app log tail, and the `app_log_tail` field
scripts/validate_driver.sh adds to a failing result.

The script is copied alone into a temporary directory so it falls back to its
helper stubs; a fake tg_helpers.sh there records Telegram sends.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess

ROOT = Path(__file__).resolve().parent.parent
SINK = ROOT / "scripts" / "validate_scheduled_sink.sh"
MARKER = "<!-- ai:scheduled-validation:v1 -->"
FIX_MARKER = "<!-- ai:scheduled-validation-fix:v1 sink={} -->"
COUNT_LINE = "<!-- ai:scheduled-validation-failures:v1 count={} -->"
HEAL = ROOT / "scripts" / "workflow_failure_heal.py"
DRIVER = ROOT / "scripts" / "validate_driver.sh"

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["GH_CALLS"], "a", encoding="utf-8") as log:
	log.write(json.dumps(args) + "\n")
if args[:2] == ["api", "user"]:
	if os.environ.get("FAKE_USER_FAIL") == "1":
		sys.exit(1)
	print("pipeline-bot")
	sys.exit(0)
if "--paginate" in args:
	if "labels=ai%3Aengine-claude" in args[-1]:
		if os.environ.get("FAKE_FIX_LIST_FAIL") == "1":
			sys.exit(1)
		print(os.environ.get("FAKE_FIX_ISSUES", "[]"))
		sys.exit(0)
	if os.environ.get("FAKE_LIST_FAIL") == "1":
		sys.exit(1)
	print(os.environ.get("FAKE_ISSUES", "[]"))
	sys.exit(0)
if "POST" in args and any(a.endswith("/issues") for a in args):
	print("88" if "labels[]=ai:engine-claude" in args else "77")
	sys.exit(0)
sys.exit(0)
'''


def _issue(number: int, login: str = "pipeline-bot", body: str = MARKER + "\nold") -> dict:
	return {"number": number, "user": {"login": login}, "body": body}


def _run(tmp_path: Path, status: str, issues: list | None = None, fix_issues: list | None = None, with_heal: bool = False, **extra: str) -> tuple[subprocess.CompletedProcess[str], list[list[str]], str]:
	bindir = tmp_path / "bin"
	bindir.mkdir(exist_ok=True)
	gh = bindir / "gh"
	gh.write_text(FAKE_GH, encoding="utf-8")
	gh.chmod(0o755)
	sink_dir = tmp_path / "support"
	sink_dir.mkdir(exist_ok=True)
	shutil.copy(SINK, sink_dir / "validate_scheduled_sink.sh")
	if with_heal:
		shutil.copy(HEAL, sink_dir / "workflow_failure_heal.py")
	tg_log = tmp_path / "tg.log"
	(sink_dir / "tg_helpers.sh").write_text(
		'tg_send_msg() { printf "%s|%s\\n" "$2" "$1" >> "' + str(tg_log) + '"; }\n', encoding="utf-8"
	)
	calls = tmp_path / "calls.log"
	calls.write_text("", encoding="utf-8")
	env = {
		"PATH": f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
		"GITHUB_REPOSITORY": "owner/consumer",
		"GH_CALLS": str(calls),
		"FAKE_ISSUES": json.dumps(issues or []),
		"FAKE_FIX_ISSUES": json.dumps(fix_issues or []),
		"SINK_STATUS": status,
		"SINK_RAW_STATUS": "tests_failed" if status != "pass" else "pass",
		"SINK_RUN_URL": "https://github.com/owner/consumer/actions/runs/1",
		"SINK_DEFAULT_BRANCH": "main",
		"SINK_HEAD_SHA": "a" * 40,
		**extra,
	}
	proc = subprocess.run(
		["bash", str(sink_dir / "validate_scheduled_sink.sh")],
		env=env, capture_output=True, text=True, check=False, cwd=tmp_path,
	)
	recorded = [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines() if line]
	tg = tg_log.read_text(encoding="utf-8") if tg_log.exists() else ""
	return proc, recorded, tg


def _writes(calls: list[list[str]]) -> list[list[str]]:
	return [c for c in calls if "-X" in c]


def _field(call: list[str], name: str) -> str:
	for index, arg in enumerate(call):
		if arg == "-f" and call[index + 1].startswith(name + "="):
			return call[index + 1][len(name) + 1:]
	raise AssertionError(f"{name} not in {call}")


def test_red_without_issue_opens_one_and_alerts(tmp_path: Path) -> None:
	proc, calls, tg = _run(tmp_path, "fail")
	assert proc.returncode == 0, proc.stderr
	writes = _writes(calls)
	assert len(writes) == 1 and "POST" in writes[0] and "repos/owner/consumer/issues" in writes[0]
	assert "labels[]=ai:scheduled-validation-failed" in writes[0]
	assert _field(writes[0], "body").split("\n")[0] == MARKER
	assert _field(writes[0], "title") == "Scheduled validation failing on main"
	assert "VALIDATE_SCHEDULED_SINK outcome=opened issue=77" in proc.stdout
	assert tg.count("WARNING|") == 1
	listing = next(c for c in calls if "--paginate" in c)
	assert "labels=ai%3Ascheduled-validation-failed" in listing[-1] and "creator=pipeline-bot" in listing[-1]


def test_red_with_trusted_issue_updates_in_place(tmp_path: Path) -> None:
	proc, calls, tg = _run(tmp_path, "error", [_issue(12), _issue(9)], SCHEDULED_VALIDATION_FIX_ISSUE_ENABLED="false")
	writes = _writes(calls)
	assert len(writes) == 1 and "PATCH" in writes[0] and "repos/owner/consumer/issues/9" in writes[0]
	assert _field(writes[0], "body").startswith(MARKER + "\n")
	assert "outcome=updated issue=9" in proc.stdout
	assert tg == ""


def test_untrusted_or_unmarked_issues_are_ignored(tmp_path: Path) -> None:
	issues = [
		_issue(3, login="someone-else"),
		_issue(4, body="text first\n" + MARKER),
		{**_issue(5), "pull_request": {}},
	]
	proc, calls, _ = _run(tmp_path, "fail", issues)
	writes = _writes(calls)
	assert len(writes) == 1 and "POST" in writes[0]
	assert "outcome=opened" in proc.stdout


def test_green_closes_before_comment(tmp_path: Path) -> None:
	proc, calls, tg = _run(tmp_path, "pass", [_issue(21)])
	writes = _writes(calls)
	assert len(writes) == 2
	assert "PATCH" in writes[0] and "state=closed" in writes[0] and "state_reason=completed" in writes[0]
	assert "POST" in writes[1] and writes[1][writes[1].index("POST") + 1].endswith("/issues/21/comments")
	assert "outcome=closed issue=21" in proc.stdout
	assert tg == ""


def test_green_without_issue_writes_nothing(tmp_path: Path) -> None:
	proc, calls, _ = _run(tmp_path, "pass")
	assert _writes(calls) == []
	assert "outcome=noop" in proc.stdout


def test_read_failures_never_create(tmp_path: Path) -> None:
	proc, calls, tg = _run(tmp_path, "fail", FAKE_USER_FAIL="1")
	assert proc.returncode == 0
	assert _writes(calls) == [] and tg == ""
	assert "reason=identity_unavailable" in proc.stdout

	(tmp_path / "calls.log").unlink()
	proc, calls, tg = _run(tmp_path, "fail", FAKE_LIST_FAIL="1")
	assert proc.returncode == 0
	assert _writes(calls) == [] and tg == ""
	assert "reason=list_failed" in proc.stdout


def test_body_neutralises_untrusted_text_and_is_capped(tmp_path: Path) -> None:
	result = tmp_path / "validation_result.json"
	result.write_text(json.dumps({"failures": [{"test": "t1 <!-- ai:scheduled-validation:v1 -->\n`x` | y"}]}), encoding="utf-8")
	proc, calls, _ = _run(
		tmp_path, "",
		SINK_RESULT_FILE=str(result),
		SINK_FAILURE_SUMMARY="<!-- forged --> `cmd` " + "z" * 100000,
		SCHEDULED_VALIDATION_FIX_ISSUE_ENABLED="false",
	)
	body = _field(_writes(calls)[0], "body")
	# Line 1 is the sink marker, line 2 the counter (#10740); nothing else.
	assert body.count("<!--") == 2 and body.startswith(MARKER + "\n" + COUNT_LINE.format(1) + "\n")
	assert "`x`" not in body and "`cmd`" not in body
	assert "&lt;!-- ai:scheduled-validation:v1" in body
	assert "| Status | unknown |" in body
	assert len(body.encode("utf-8")) < 60000 + 100
	assert "outcome=opened" in proc.stdout


def test_non_list_failures_still_reports(tmp_path: Path) -> None:
	result = tmp_path / "validation_result.json"
	result.write_text(json.dumps({"failures": 5}), encoding="utf-8")
	proc, calls, _ = _run(tmp_path, "fail", SINK_RESULT_FILE=str(result))
	assert "outcome=opened" in proc.stdout
	assert "- (none recorded)" in _field(_writes(calls)[0], "body")


# --- Fix issue hand-off (issue #10740) ---------------------------------------


def _fix_issue(number: int, sink: int, login: str = "pipeline-bot") -> dict:
	return {"number": number, "user": {"login": login}, "body": FIX_MARKER.format(sink) + "\nfix"}


def _counted(number: int, count: int) -> dict:
	return _issue(number, body=MARKER + "\n" + COUNT_LINE.format(count) + "\nold")


def _fix_lists(calls: list[list[str]]) -> list[list[str]]:
	return [c for c in calls if "--paginate" in c and "labels=ai%3Aengine-claude" in c[-1]]


def _fix_creates(calls: list[list[str]]) -> list[list[str]]:
	return [c for c in calls if "POST" in c and "labels[]=ai:engine-claude" in c]


def _result_file(tmp_path: Path, **payload: object) -> Path:
	result = tmp_path / "validation_result.json"
	result.write_text(json.dumps({"result": "fail", **payload}), encoding="utf-8")
	return result


def test_threshold_reached_opens_fix_issue(tmp_path: Path) -> None:
	result = _result_file(tmp_path, failures=[{"test": "startup_container_exited", "log_tail": "x"}])
	proc, calls, _ = _run(
		tmp_path, "fail", [_counted(9, 1)],
		SINK_RESULT_FILE=str(result), SINK_FAILURE_SUMMARY="app container exited (status=exited exit_code=2)",
	)
	assert proc.returncode == 0, proc.stderr
	writes = _writes(calls)
	assert len(writes) == 2
	assert "PATCH" in writes[0] and "repos/owner/consumer/issues/9" in writes[0]
	assert _field(writes[0], "body").split("\n")[1] == COUNT_LINE.format(2)
	assert "| Consecutive failing runs | 2 |" in _field(writes[0], "body")
	create = writes[1]
	assert create in _fix_creates(calls)
	assert "labels[]=ai:scheduled-validation-failed" not in create
	assert _field(create, "title") == "Fix failing scheduled validation on main"
	body = _field(create, "body")
	assert body.split("\n")[0] == FIX_MARKER.format(9)
	assert "\nRefs #9\n" in body
	assert "a" * 40 in body and "https://github.com/owner/consumer/actions/runs/1" in body
	assert "- startup_container_exited" in body
	assert "app container exited (status=exited exit_code=2)" in body
	assert "SCHEDULED_VALIDATION_FIX_ISSUE outcome=opened sink=9 fix=88 failures=2" in proc.stdout
	listing = _fix_lists(calls)[0]
	assert "creator=pipeline-bot" in listing[-1]


def test_legacy_sink_without_counter_counts_as_one_prior_failure(tmp_path: Path) -> None:
	proc, calls, _ = _run(tmp_path, "fail", [_issue(9)])
	writes = _writes(calls)
	assert _field(writes[0], "body").split("\n")[1] == COUNT_LINE.format(2)
	assert len(_fix_creates(calls)) == 1
	assert "outcome=opened sink=9 fix=88 failures=2" in proc.stdout


def test_existing_fix_issue_is_not_duplicated(tmp_path: Path) -> None:
	fix_issues = [_fix_issue(40, 9), _fix_issue(41, 10), _fix_issue(42, 9, login="someone-else")]
	proc, calls, _ = _run(tmp_path, "fail", [_counted(9, 3)], fix_issues)
	assert _fix_creates(calls) == []
	assert len(_writes(calls)) == 1
	assert "SCHEDULED_VALIDATION_FIX_ISSUE outcome=exists sink=9 fix=40 failures=4" in proc.stdout

	# Only another sink's or another author's fix issue: a new one opens.
	(tmp_path / "calls.log").unlink()
	proc, calls, _ = _run(tmp_path, "fail", [_counted(9, 3)], fix_issues[1:])
	assert len(_fix_creates(calls)) == 1
	assert "outcome=opened sink=9 fix=88 failures=4" in proc.stdout


def test_single_failure_opens_no_fix_issue(tmp_path: Path) -> None:
	proc, calls, _ = _run(tmp_path, "fail")
	assert _fix_lists(calls) == [] and _fix_creates(calls) == []
	assert _field(_writes(calls)[0], "body").split("\n")[1] == COUNT_LINE.format(1)
	assert "SCHEDULED_VALIDATION_FIX_ISSUE outcome=below_threshold sink=77 fix=0 failures=1" in proc.stdout


def test_green_closes_sink_and_comments_on_fix_issue(tmp_path: Path) -> None:
	proc, calls, _ = _run(tmp_path, "pass", [_counted(21, 3)], [_fix_issue(88, 21)])
	writes = _writes(calls)
	assert len(writes) == 3
	# The fix issue is told first, so a failure there leaves the sink open
	# for the next passing run to retry.
	assert writes[0][writes[0].index("POST") + 1].endswith("/issues/88/comments")
	assert "Sink issue #21 is being closed by this run" in _field(writes[0], "body")
	assert "PATCH" in writes[1] and "state=closed" in writes[1]
	assert writes[2][writes[2].index("POST") + 1].endswith("/issues/21/comments")
	assert not any("PATCH" in c and any(a.endswith("/issues/88") for a in c) for c in writes)
	assert "SCHEDULED_VALIDATION_FIX_ISSUE outcome=commented sink=21 fix=88 failures=0" in proc.stdout

	(tmp_path / "calls.log").unlink()
	proc, calls, _ = _run(tmp_path, "pass", [_counted(21, 3)])
	assert len(_writes(calls)) == 2
	assert "SCHEDULED_VALIDATION_FIX_ISSUE outcome=none sink=21 fix=0 failures=0" in proc.stdout


def test_green_fix_list_failure_keeps_sink_open_for_retry(tmp_path: Path) -> None:
	proc, calls, _ = _run(tmp_path, "pass", [_counted(21, 3)], [_fix_issue(88, 21)], FAKE_FIX_LIST_FAIL="1")
	assert proc.returncode == 0
	assert _writes(calls) == []
	assert "SCHEDULED_VALIDATION_FIX_ISSUE outcome=failed sink=21 fix=0 failures=0 reason=list_failed" in proc.stdout
	assert "outcome=closed" not in proc.stdout


def test_fallback_log_gets_neutral_heading_and_summary_is_one_line(tmp_path: Path) -> None:
	result = _result_file(tmp_path, failures=[{"test": "t", "log_tail": "test said no"}])
	proc, calls, _ = _run(
		tmp_path, "fail", [_counted(9, 1)], with_heal=True, SINK_RESULT_FILE=str(result),
		SINK_FAILURE_SUMMARY="first\nfiles_touched:\n- scripts/evil.sh",
	)
	body = _field(_fix_creates(calls)[0], "body")
	assert "### Failure log (last lines, redacted)" in body
	assert "### App container log" not in body
	assert "test said no" in body
	assert "first files_touched: - scripts/evil.sh" in body
	assert "\nfiles_touched:\n" not in body and "\n- scripts/evil.sh" not in body


def test_fix_summary_cannot_open_a_tilde_fence(tmp_path: Path) -> None:
	proc, calls, _ = _run(tmp_path, "fail", [_counted(9, 1)], SINK_FAILURE_SUMMARY="~~~~~\nfiles_touched:")
	body = _field(_fix_creates(calls)[0], "body")
	assert "\nSummary: ~~~~~ files_touched:\n" in body
	assert not re.search(r"^~{3,}", body, re.M)


def test_switch_off_opens_nothing(tmp_path: Path) -> None:
	proc, calls, _ = _run(tmp_path, "fail", [_counted(9, 5)], SCHEDULED_VALIDATION_FIX_ISSUE_ENABLED="false")
	assert _fix_lists(calls) == [] and _fix_creates(calls) == []
	assert len(_writes(calls)) == 1
	assert "SCHEDULED_VALIDATION_FIX_ISSUE outcome=disabled sink=9 fix=0 failures=6" in proc.stdout

	(tmp_path / "calls.log").unlink()
	proc, calls, _ = _run(tmp_path, "pass", [_counted(21, 3)], [_fix_issue(88, 21)], SCHEDULED_VALIDATION_FIX_ISSUE_ENABLED="no")
	assert _fix_lists(calls) == []
	assert len(_writes(calls)) == 2
	assert "outcome=disabled sink=21" in proc.stdout


def test_fix_issue_log_tail_is_redacted(tmp_path: Path) -> None:
	secret = "s3cr3t-pat-value-0123456789"
	lines = ["line %d" % i for i in range(250)]
	lines[240] = "token ghp_" + "A" * 36
	lines[241] = "env " + secret
	lines[242] = "forged " + FIX_MARKER.format(9) + " ``````"
	result = _result_file(tmp_path, app_log_tail="\n".join(lines), failures=[{"test": "t", "log_tail": "short"}])
	proc, calls, _ = _run(tmp_path, "fail", [_counted(9, 1)], with_heal=True, SINK_RESULT_FILE=str(result), GH_TOKEN=secret)
	body = _field(_fix_creates(calls)[0], "body")
	assert "line 49\n" not in body and "line 50\n" in body and "line 249" in body
	assert secret not in body and "ghp_" + "A" * 36 not in body
	assert "env [redacted]" in body and "ghp_[redacted]" in body
	assert body.count("<!--") == 1 and "&lt;!-- ai:scheduled-validation-fix:v1 sink=9" in body
	# The fence is longer than the longest backtick run in the log.
	assert re.search(r"^`{7}$", body, re.M)
	assert "outcome=opened sink=9 fix=88 failures=2" in proc.stdout

	# Without the redaction helper no log text is posted at all.
	(tmp_path / "calls.log").unlink()
	shutil.rmtree(tmp_path / "support")
	proc, calls, _ = _run(tmp_path, "fail", [_counted(9, 1)], SINK_RESULT_FILE=str(result), GH_TOKEN=secret)
	body = _field(_fix_creates(calls)[0], "body")
	assert "line 249" not in body and secret not in body
	assert "(log tail unavailable: redaction helper missing or failed)" in body


def test_fix_list_failure_creates_nothing(tmp_path: Path) -> None:
	proc, calls, _ = _run(tmp_path, "fail", [_counted(9, 1)], FAKE_FIX_LIST_FAIL="1")
	assert proc.returncode == 0
	assert _fix_creates(calls) == []
	assert "SCHEDULED_VALIDATION_FIX_ISSUE outcome=failed sink=9 fix=0 failures=2 reason=list_failed" in proc.stdout


def test_invalid_threshold_defaults_to_two(tmp_path: Path) -> None:
	proc, calls, _ = _run(tmp_path, "fail", [_counted(9, 1)], SCHEDULED_VALIDATION_FIX_AFTER_FAILURES="0")
	assert "::warning::SCHEDULED_VALIDATION_FIX_ISSUE" in proc.stdout
	assert len(_fix_creates(calls)) == 1

	(tmp_path / "calls.log").unlink()
	proc, calls, _ = _run(tmp_path, "fail", [_counted(9, 1)], SCHEDULED_VALIDATION_FIX_AFTER_FAILURES="3")
	assert _fix_creates(calls) == []
	assert "outcome=below_threshold sink=9 fix=0 failures=2" in proc.stdout


def _driver_function(text: str, name: str) -> str:
	match = re.search(rf"^{name}\(\)\n\{{\n.*?^\}}\n", text, re.M | re.S)
	assert match is not None, f"{name} not found"
	return match.group(0)


def test_driver_result_keeps_app_log_tail(tmp_path: Path) -> None:
	text = DRIVER.read_text(encoding="utf-8")
	functions = "".join(
		_driver_function(text, name)
		for name in ("capture_service_logs", "capture_result_app_log_tail", "emit_result")
	)
	assert 'RESULT_APP_LOG_TAIL_LINES="${RESULT_APP_LOG_TAIL_LINES:-200}"' in text
	log_dir = tmp_path / "logs"
	log_dir.mkdir()
	failures = tmp_path / "failures.json"
	failures.write_text("[]", encoding="utf-8")

	def emit(result: str) -> dict:
		script = (
			"set -euo pipefail\n"
			f"LOG_DIR='{log_dir}'\nAPP_SERVICE=app\nCOMPOSE_FILE='{tmp_path}/missing.yml'\n"
			"RESULT_APP_LOG_TAIL_LINES=200\nSTART_TS=\"$(date +%s)\"\n"
			f"RESULT={result}\nPHASE=runtime_validation\nTOTAL_TESTS=1\nPASSED_TESTS=0\nFAILED_TESTS=1\n"
			f"RESULT_EMITTED=0\nFAILURES_FILE='{failures}'\n"
			+ functions + "emit_result\n"
		)
		proc = subprocess.run(
			["bash", "-c", script], capture_output=True, text=True, check=False,
			env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TMPDIR": str(tmp_path)},
		)
		assert proc.returncode == 0, proc.stderr
		return json.loads(proc.stdout.strip().splitlines()[-1])

	(log_dir / "app.log").write_text("".join("app line %d\n" % i for i in range(250)), encoding="utf-8")
	payload = emit("fail")
	tail = payload["app_log_tail"].splitlines()
	assert len(tail) == 200 and tail[0] == "app line 50" and tail[-1] == "app line 249"
	assert payload["result"] == "fail" and payload["failures"] == []
	assert not list(tmp_path.glob("validate_app_tail.*"))

	assert "app_log_tail" not in emit("pass")

	(log_dir / "app.log").unlink()
	assert "app_log_tail" not in emit("fail")
