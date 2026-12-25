#!/usr/bin/env python3
"""Check-failure triage and the duplicate-issue gate (issue-dedup-gate Phase 3).

Covers the `dedup-gate` / `dedup-gate-apply` stages of
scripts/check_failure_triage.sh (every decision row, the switches, the
fail-open paths and the job-token pending marker), the gate call in the
workflow's post step, and the poller's issue_dedup_gate_pending_tick in
scripts/orchestrate_poll_process.sh (author filter, one search per tick, at
most 5 PRs per tick, 6h expiry, marker deletion). Every `gh` call and the gate
are stubbed; nothing needs network access or credentials.
"""

from __future__ import annotations

import datetime
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
TRIAGE_SCRIPT = SCRIPTS / "check_failure_triage.sh"
POLLER_SCRIPT = SCRIPTS / "orchestrate_poll_process.sh"
GATE_SCRIPT = SCRIPTS / "issue_dedup_gate.py"
TRIAGE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "check_failure_triage.yml"
POLL_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml"
CASES = json.loads((REPO_ROOT / "tests" / "fixtures" / "issue_dedup_gate" / "triage_cases.json").read_text(encoding="utf-8"))["cases"]

FP = "c" * 64
HEAD_SHA = "d" * 40
PR = 17
TITLE = "CI failure: CI / lint on PR #17"
PAT = "pat-token-value-0001"
ISSUES_TOKEN = "issues-token-value-0002"
JOB_TOKEN = "job-token-value-0003"


def _load_gate():
	spec = importlib.util.spec_from_file_location("test_p3_issue_dedup_gate", GATE_SCRIPT)
	module = importlib.util.module_from_spec(spec)
	sys.modules["test_p3_issue_dedup_gate"] = module
	spec.loader.exec_module(module)
	return module


GATE = _load_gate()

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, re, shutil, sys
argv = sys.argv[1:]
work = os.environ["STUB_GH_DIR"]
with open(os.path.join(work, "gh_log.ndjson"), "a", encoding="utf-8") as handle:
	handle.write(json.dumps({"argv": argv, "token": os.environ.get("GH_TOKEN", "")}) + "\n")
def counter(name):
	path = os.path.join(work, name + ".count")
	value = int(open(path).read()) + 1 if os.path.exists(path) else 1
	open(path, "w").write(str(value))
	return value
if argv[:2] == ["issue", "create"]:
	if os.environ.get("STUB_GH_CREATE_FAIL"):
		sys.exit(1)
	number = 900 + counter("create")
	body = argv[argv.index("--body-file") + 1]
	shutil.copy(body, os.path.join(work, f"created_{number}.md"))
	with open(os.path.join(work, f"created_{number}.json"), "w") as handle:
		json.dump({"title": argv[argv.index("--title") + 1], "label": argv[argv.index("--label") + 1], "token": os.environ.get("GH_TOKEN", "")}, handle)
	print(f"https://github.com/owner/repo/issues/{number}")
	sys.exit(0)
if argv[:1] != ["api"]:
	sys.exit(0)
path = next(arg for arg in argv[1:] if arg.startswith(("repos/", "search/")))
if "--method" in argv:
	method = argv[argv.index("--method") + 1]
elif any(arg in ("-f", "-F") for arg in argv):
	method = "POST"
else:
	method = "GET"
if method == "DELETE":
	if os.environ.get("STUB_GH_DELETE_FAIL"):
		sys.exit(1)
	sys.exit(0)
if method == "PATCH" and os.environ.get("STUB_GH_PATCH_FAIL"):
	sys.exit(1)
if method == "POST" and path.endswith("/comments"):
	if os.environ.get("STUB_GH_POST_FAIL"):
		sys.exit(1)
	field = next(arg for arg in argv if arg.startswith("body=@"))
	body = open(field[len("body=@"):], encoding="utf-8").read()
	with open(os.path.join(work, f"posted_{counter('post')}.json"), "w") as handle:
		json.dump({"path": path, "token": os.environ.get("GH_TOKEN", ""), "body": body}, handle)
	print("{}")
	sys.exit(0)
match = re.fullmatch(r"repos/[^/]+/[^/]+/issues/([0-9]+)/comments", path)
if match:
	if os.environ.get("STUB_GH_COMMENTS_FAIL") == match.group(1):
		sys.exit(1)
	comments = os.path.join(work, f"comments_{match.group(1)}.ndjson")
	if os.path.exists(comments):
		sys.stdout.write(open(comments, encoding="utf-8").read())
	sys.exit(0)
match = re.fullmatch(r"repos/[^/]+/[^/]+/issues/comments/([0-9]+)", path)
if match and method == "GET":
	stamp = os.path.join(work, f"comment_stamp_{match.group(1)}.txt")
	if not os.path.exists(stamp):
		sys.exit(1)
	print(open(stamp, encoding="utf-8").read().strip())
	sys.exit(0)
if re.fullmatch(r"repos/[^/]+/[^/]+/pulls/[0-9]+", path):
	print(os.environ.get("STUB_GH_HEAD_SHA", "e" * 40))
	sys.exit(0)
if re.fullmatch(r"repos/[^/]+/[^/]+/issues", path):
	print(os.environ.get("STUB_GH_LISTING", "[]"))
	sys.exit(0)
if path.startswith("search/"):
	print(os.environ.get("STUB_GH_SEARCH", '{"total_count":0,"items":[]}'))
	sys.exit(0)
sys.exit(0)
'''

# The stub gate re-exports the real module (pending_marker, parse_pending_marker,
# held_age, ...) and only replaces `check` with the decisions in STUB_GATE_CONTROL.
STUB_GATE = r'''import importlib.util, json, os, sys
_spec = importlib.util.spec_from_file_location("stub_real_issue_dedup_gate", os.environ["STUB_REAL_GATE"])
_real = importlib.util.module_from_spec(_spec)
sys.modules["stub_real_issue_dedup_gate"] = _real
_spec.loader.exec_module(_real)
globals().update({name: getattr(_real, name) for name in dir(_real) if not name.startswith("__")})
if __name__ == "__main__":
	if sys.argv[1:2] != ["check"]:
		sys.exit(_real.main(sys.argv[1:]))
	args = sys.argv[2:]
	value = lambda flag: args[args.index(flag) + 1]
	with open(os.environ["STUB_GATE_CALLS"], "a", encoding="utf-8") as handle:
		handle.write(json.dumps({"args": args, "candidates": json.load(open(value("--candidates")))}) + "\n")
	control = json.load(open(os.environ["STUB_GATE_CONTROL"]))
	if control.get("rc"):
		sys.exit(control["rc"])
	if control.get("garbage"):
		open(value("--out"), "w").write("not json")
		sys.exit(0)
	results = []
	for candidate in json.load(open(value("--candidates"))):
		row = control.get(candidate["key"], control)
		results.append({"key": candidate["key"], "verdict": "duplicate", "confidence": "high", "reason": "same <failure>",
			"decision": row.get("decision", "create"), "target_url": row.get("target_url", ""), "note": row.get("note", "")})
	open(value("--out"), "w").write(json.dumps(results))
'''


def _write(path: Path, text: str, mode: int = 0o644) -> Path:
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")
	path.chmod(mode)
	return path


def _base_env(root: Path) -> dict:
	env = {key: value for key, value in os.environ.items() if key not in ("BASH_ENV", "ENV", "GITHUB_TOKEN", "TG_BOT_SECRET", "TG_CHAT_ID", "TG_ADMIN_CHAT_ID")}
	for key in list(env):
		if key.startswith(("ISSUE_DEDUP_GATE_", "CHECK_TRIAGE_", "STUB_")):
			env.pop(key)
	env.update({
		"PATH": f"{root / 'bin'}{os.pathsep}{env.get('PATH', '')}",
		"STUB_GH_DIR": str(root / "gh"),
		"STUB_REAL_GATE": str(GATE_SCRIPT),
		"STUB_GATE_CALLS": str(root / "gate_calls.ndjson"),
		"STUB_GATE_CONTROL": str(root / "gate_control.json"),
		"GITHUB_REPOSITORY": "owner/repo",
		"GITHUB_RUN_ID": "4242",
		"GH_RETRY_MAX_ATTEMPTS": "1",
		"PYTHONDONTWRITEBYTECODE": "1",
		"TMPDIR": str(root),
		"RUNNER_TEMP": str(root),
		"ALERT_MSG_LEVEL": "SILENT",
	})
	return env


@pytest.fixture()
def sandbox(tmp_path: Path):
	_write(tmp_path / "bin" / "gh", FAKE_GH, 0o755)
	(tmp_path / "gh").mkdir()
	_write(tmp_path / "gate_control.json", "{}")
	return tmp_path


def _gh_log(root: Path) -> list[dict]:
	log = root / "gh" / "gh_log.ndjson"
	return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _posted(root: Path) -> list[dict]:
	return [json.loads(path.read_text()) for path in sorted((root / "gh").glob("posted_*.json"))]


def _gate_calls(root: Path) -> list[dict]:
	path = root / "gate_calls.ndjson"
	return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# --- triage stages ---------------------------------------------------------


class Triage:
	def __init__(self, root: Path) -> None:
		self.root = root
		self.support = root / "support"
		self.runtime = root / "runtime"
		for name in ("check_failure_triage.sh", "gh_helpers.sh", "tg_helpers.sh", "emit_event.sh", "emit_event.py"):
			if (SCRIPTS / name).exists():
				shutil.copy2(SCRIPTS / name, _ensure(self.support / "scripts") / name)
		shutil.copy2(GATE_SCRIPT, self.support / "scripts" / "issue_dedup_gate.py")
		_write(self.support / "scripts" / "stub_gate.py", STUB_GATE)
		_write(self.support / "unattended_system_instructions.md", "trusted\n")
		_write(self.support / "prompts" / "mode-check-failure-triage.txt", "trusted\n")
		_write(self.runtime / "triage_metadata.json", json.dumps({
			"pr_number": str(PR), "check_name": "CI / lint", "fingerprint": FP, "generation": "1", "root": FP,
			"supersede_issue": "", "base_keyed_ref": "",
		}))
		self.body = _write(self.runtime / "issue_body.md", f"<!-- check-failure-triage:fp={FP} -->\nTriage body\n")
		_write(self.runtime / "triage_open_issues.json", json.dumps([{"number": 3, "labels": ["ai:check-triage"], "title": "Older failure", "body": "x"}]))

	def run(self, stage: str, **overrides: str) -> subprocess.CompletedProcess:
		env = _base_env(self.root)
		env.update({
			"CHECK_TRIAGE_STAGE": stage,
			"CHECK_TRIAGE_TRUSTED_SUPPORT_DIR": str(self.support),
			"RUNTIME_DIR": str(self.runtime),
			"CHECK_TRIAGE_HEAD_SHA": HEAD_SHA,
			"CHECK_TRIAGE_DETAILS_URL": "https://github.com/owner/repo/actions/runs/77/job/88",
			"ISSUE_DEDUP_GATE_SCRIPT": str(self.support / "scripts" / "stub_gate.py"),
			"GH_TOKEN": PAT if stage == "dedup-gate" else ISSUES_TOKEN,
		})
		if stage == "dedup-gate-apply":
			env.update({"CHECK_TRIAGE_JOB_TOKEN": JOB_TOKEN, "CHECK_TRIAGE_DEDUP_GATE_TITLE": TITLE})
		env.update(overrides)
		return subprocess.run(["bash", "scripts/check_failure_triage.sh"], cwd=self.support, env=env, capture_output=True, text=True, timeout=120)


def _ensure(path: Path) -> Path:
	path.mkdir(parents=True, exist_ok=True)
	return path


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_triage_decision_rows(sandbox: Path, case: dict) -> None:
	triage = Triage(sandbox)
	_write(sandbox / "gate_control.json", json.dumps(case["gate"]))
	env = dict(case.get("env", {}))
	if env.get("ISSUE_DEDUP_GATE_SCRIPT", "").startswith("scripts/"):
		env["ISSUE_DEDUP_GATE_SCRIPT"] = str(triage.support / env["ISSUE_DEDUP_GATE_SCRIPT"])
	check = triage.run("dedup-gate", **env)
	assert check.returncode == 0, check.stdout + check.stderr
	expect = case["expect"]
	decision_file = triage.runtime / "dedup_gate" / "decision.json"
	assert decision_file.exists() is expect.get("decision_file", True)
	assert len(_gate_calls(sandbox)) == expect.get("gate_calls", 1)
	# The check stage never writes to GitHub.
	assert not _posted(sandbox)
	apply = triage.run("dedup-gate-apply", **env)
	output = apply.stdout + apply.stderr
	assert apply.returncode == expect["apply_rc"], output
	if expect["log"] is None:
		assert "dedup_gate creator=check_triage" not in output
	else:
		assert f"CHECK_TRIAGE dedup_gate creator=check_triage fp={FP} pr={PR} {expect['log']}" in output
		assert output.count("CHECK_TRIAGE dedup_gate creator=check_triage") == 1, output
	if expect.get("skip"):
		assert expect["skip"] in output
	posted = _posted(sandbox)
	if expect["comment_on"] is None:
		assert posted == []
	else:
		assert [item["path"] for item in posted] == [f"repos/owner/repo/issues/{expect['comment_on']}/comments"]
	body = triage.body.read_text(encoding="utf-8")
	if expect["note"] is None:
		assert body == f"<!-- check-failure-triage:fp={FP} -->\nTriage body\n"
	else:
		assert body.endswith(f"\n{expect['note']}\n")
	if case["name"] == "comment_existing":
		occurrence = posted[0]
		assert occurrence["token"] == ISSUES_TOKEN
		assert occurrence["body"].rstrip("\n").endswith(f"<!-- issue-dedup-gate:occurrence:v1 creator=check_triage key={FP} run=4242 -->")
		assert "<failure>" not in occurrence["body"]
		assert f"head `{HEAD_SHA}`" in occurrence["body"]


def test_gate_candidate_reuses_the_dedup_listing(sandbox: Path) -> None:
	triage = Triage(sandbox)
	_write(sandbox / "gate_control.json", json.dumps({"decision": "create"}))
	assert triage.run("dedup-gate").returncode == 0
	call = _gate_calls(sandbox)[0]
	assert call["args"][call["args"].index("--creator") + 1] == "check_triage"
	assert call["args"][call["args"].index("--target-repository") + 1] == "owner/repo"
	candidate = call["candidates"][0]
	assert candidate["key"] == FP and candidate["failing_sha"] == HEAD_SHA and candidate["title"] == TITLE
	assert candidate["exclude_numbers"] == [PR]
	assert candidate["existing_issues"] == [{"number": 3, "state": "open", "title": "Older failure"}]
	assert candidate["failing_run_url"] == "https://github.com/owner/repo/actions/runs/77/job/88"
	# No GitHub call of its own: the gate does its reads.
	assert _gh_log(sandbox) == []


def test_hold_writes_pending_marker_with_job_token(sandbox: Path) -> None:
	triage = Triage(sandbox)
	_write(sandbox / "gate_control.json", json.dumps({"decision": "hold"}))
	triage.run("dedup-gate")
	apply = triage.run("dedup-gate-apply")
	assert apply.returncode == 10, apply.stdout + apply.stderr
	posted = _posted(sandbox)
	assert len(posted) == 1
	assert posted[0]["path"] == f"repos/owner/repo/issues/{PR}/comments"
	assert posted[0]["token"] == JOB_TOKEN
	assert all(entry["token"] == JOB_TOKEN for entry in _gh_log(sandbox))
	marker = GATE.parse_pending_marker(posted[0]["body"])
	assert marker is not None
	assert marker["creator"] == "check_triage" and marker["key"] == FP and marker["label"] == "ai:check-triage"
	assert marker["title"] == TITLE
	assert marker["body"].startswith(f"<!-- check-failure-triage:fp={FP} -->\n")
	assert "issue-dedup-gate:pending:v1" in posted[0]["body"].split("<!--", 1)[0]
	# The failing SHA rides next to the marker for the poller retry.
	assert f"<!-- issue-dedup-gate:failing-sha:v1 sha={HEAD_SHA} -->" in posted[0]["body"]


def test_hold_without_job_token_creates_with_unchecked_note(sandbox: Path) -> None:
	triage = Triage(sandbox)
	_write(sandbox / "gate_control.json", json.dumps({"decision": "hold"}))
	triage.run("dedup-gate")
	apply = triage.run("dedup-gate-apply", CHECK_TRIAGE_JOB_TOKEN="")
	assert apply.returncode == 0
	assert "decision=create outcome=hold_write_failed" in apply.stdout
	assert triage.body.read_text().endswith("\n- **Duplicate gate:** unavailable for 0h; opened unchecked.\n")
	assert _posted(sandbox) == []


def _bot_marker_line(first_held_at: str, key: str = FP, label: str = "ai:check-triage") -> str:
	marker = GATE.pending_marker("check_triage", key, first_held_at, TITLE, f"<!-- check-failure-triage:fp={key} -->\nold body\n", label)
	return json.dumps({"body": f"held\n\n{marker}"}) + "\n"


def _iso(hours_ago: float) -> str:
	moment = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours_ago)
	return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_hold_with_expired_marker_creates_hold_expired(sandbox: Path) -> None:
	triage = Triage(sandbox)
	_write(sandbox / "gate_control.json", json.dumps({"decision": "hold"}))
	_write(sandbox / "gh" / f"comments_{PR}.ndjson", _bot_marker_line(_iso(7)))
	triage.run("dedup-gate")
	apply = triage.run("dedup-gate-apply")
	assert apply.returncode == 0
	assert "decision=create_hold_expired outcome=hold_expired" in apply.stdout
	assert triage.body.read_text().endswith("\n- **Duplicate gate:** unavailable for 6h; opened unchecked.\n")
	assert _posted(sandbox) == []


def test_hold_with_active_marker_posts_nothing(sandbox: Path) -> None:
	triage = Triage(sandbox)
	_write(sandbox / "gate_control.json", json.dumps({"decision": "hold"}))
	_write(sandbox / "gh" / f"comments_{PR}.ndjson", _bot_marker_line(_iso(1)))
	triage.run("dedup-gate")
	apply = triage.run("dedup-gate-apply")
	assert apply.returncode == 10
	assert "decision=hold outcome=already_pending" in apply.stdout
	assert _posted(sandbox) == []


def test_all_stage_runs_the_gate_between_supersede_check_and_create() -> None:
	text = TRIAGE_SCRIPT.read_text(encoding="utf-8")
	supersede = text.index('log "skip reason=duplicate_open_issue issue=${SUPERSEDE_OLD_ISSUE} fp=${FP} pr=${PR_NUMBER} check=${CHECK_NAME_DISPLAY}"')
	gate = text.index('_triage_dedup_gate_check "${TITLE}" "${BODY_FILE}" "${HEAD_SHA}"')
	create = text.index('ISSUE_URL_NEW="$(gh_retry gh issue create')
	assert supersede < gate < create
	assert "if _triage_dedup_gate_enabled; then\n\t_triage_dedup_gate_check \"${TITLE}\"" in text


# --- workflow post step ----------------------------------------------------


def _run_block(text: str, step_name: str) -> str:
	lines = text.splitlines()
	for index, line in enumerate(lines):
		if line.strip() != f"- name: {step_name}":
			continue
		step_indent = len(line) - len(line.lstrip()) + 2
		for run_index in range(index + 1, len(lines)):
			candidate = lines[run_index]
			indent = len(candidate) - len(candidate.lstrip())
			if candidate.strip() and indent < step_indent:
				break
			if indent == step_indent and candidate.strip() == "run: |":
				body: list[str] = []
				block_indent = None
				for body_line in lines[run_index + 1:]:
					if not body_line.strip():
						body.append("")
						continue
					body_indent = len(body_line) - len(body_line.lstrip())
					if block_indent is None:
						block_indent = body_indent
					if body_indent < block_indent:
						break
					body.append(body_line[block_indent:])
				return "\n".join(body).rstrip("\n") + "\n"
	raise AssertionError(f"step not found: {step_name}")


def _run_post_step(root: Path, apply_rc: int, with_decision: bool) -> subprocess.CompletedProcess:
	support = _ensure(root / "support")
	runtime = _ensure(root / "runtime")
	for name in ("gh_helpers.sh", "emit_event.sh", "emit_event.py"):
		if (SCRIPTS / name).exists():
			shutil.copy2(SCRIPTS / name, _ensure(support / "scripts") / name)
	_write(support / "scripts" / "check_failure_triage.sh",
		'printf "%s\\n" "${CHECK_TRIAGE_STAGE}|${CHECK_TRIAGE_DEDUP_GATE_TITLE:-}" >> "$STUB_STAGE_LOG"\n'
		'[ "${CHECK_TRIAGE_STAGE}" = "dedup-gate-apply" ] && exit "${STUB_APPLY_RC}"\nexit 0\n', 0o755)
	_write(runtime / "issue_body.md", f"<!-- check-failure-triage:fp={FP} -->\nTriage body\n")
	_write(runtime / "triage_metadata.json", json.dumps({"fingerprint": FP, "generation": 1, "root": FP}))
	if with_decision:
		_write(runtime / "dedup_gate" / "decision.json", json.dumps({"key": FP, "decision": "hold"}))
	env = _base_env(root)
	env.update({
		"CHECK_TRIAGE_TRUSTED_SUPPORT_DIR": str(support), "RUNTIME_DIR": str(runtime), "GH_TOKEN": ISSUES_TOKEN,
		"CHECK_TRIAGE_JOB_TOKEN": JOB_TOKEN, "CHECK_NAME": "CI / lint", "PR_NUMBER": str(PR),
		"CHECK_FAILURE_TRIAGE_MAX_LINEAGE_DEPTH": "3", "STUB_APPLY_RC": str(apply_rc), "STUB_STAGE_LOG": str(root / "stages.log"),
	})
	script = _run_block(TRIAGE_WORKFLOW.read_text(encoding="utf-8"), "Post check-failure triage issue")
	return subprocess.run(["bash", "-c", script], cwd=root, env=env, capture_output=True, text=True, timeout=120)


def test_post_step_without_decision_file_creates_unchanged(sandbox: Path) -> None:
	proc = _run_post_step(sandbox, 10, with_decision=False)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "CHECK_TRIAGE op=post stage=created pr=17" in proc.stdout
	stages = (sandbox / "stages.log").read_text() if (sandbox / "stages.log").exists() else ""
	assert "dedup-gate-apply" not in stages
	assert list((sandbox / "gh").glob("created_*.md"))


def test_post_step_skip_files_nothing(sandbox: Path) -> None:
	proc = _run_post_step(sandbox, 10, with_decision=True)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "CHECK_TRIAGE op=post stage=dedup_gate_skip pr=17" in proc.stdout
	assert proc.stdout.count("CHECK_TRIAGE op=post stage=") == 1
	assert f"dedup-gate-apply|{TITLE}" in (sandbox / "stages.log").read_text()
	assert not list((sandbox / "gh").glob("created_*.md"))


@pytest.mark.parametrize("apply_rc", [0, 1])
def test_post_step_create_or_fail_open(sandbox: Path, apply_rc: int) -> None:
	proc = _run_post_step(sandbox, apply_rc, with_decision=True)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	assert "CHECK_TRIAGE op=post stage=created pr=17" in proc.stdout
	assert proc.stdout.count("CHECK_TRIAGE op=post stage=") == 1
	assert ("outcome=apply_failed_open" in proc.stdout) is (apply_rc == 1)
	created = json.loads(next((sandbox / "gh").glob("created_*.json")).read_text())
	assert created["token"] == ISSUES_TOKEN and created["label"] == "ai:check-triage"


# --- poller tick -----------------------------------------------------------


def _tick_function() -> str:
	text = POLLER_SCRIPT.read_text(encoding="utf-8")
	start = text.index("issue_dedup_gate_pending_tick() {")
	end = text.index("\n}\n", start) + 3
	# The tick's create calls the poller's engine-label helper.
	helper_start = text.index("engine_label_create_args()\n{")
	helper_end = text.index("\n}\n", helper_start) + 3
	return text[helper_start:helper_end] + text[start:end]


def _marker_comment(comment_id: int, key: str, first_held_at: str, *, login: str = "github-actions[bot]", user_type: str = "Bot",
		label: str = "ai:check-triage", fp_line: str | None = None) -> str:
	body = (fp_line if fp_line is not None else f"<!-- check-failure-triage:fp={key} -->") + "\nheld triage body\n"
	marker = GATE.pending_marker("check_triage", key, first_held_at, f"CI failure: check {key[:4]} on PR #1", body, label)
	return json.dumps({"id": comment_id, "login": login, "type": user_type, "body": f"held\n\n{marker}"}) + "\n"


def _run_tick(root: Path, search_prs: list[int] | None, **overrides: str) -> subprocess.CompletedProcess:
	work = _ensure(root / "poll")
	shutil.copy2(GATE_SCRIPT, _ensure(work / "scripts") / "issue_dedup_gate.py")
	_write(work / "scripts" / "stub_gate.py", STUB_GATE)
	env = _base_env(root)
	env.update({"ISSUE_DEDUP_GATE_SCRIPT": "scripts/stub_gate.py", "GITHUB_RUN_NUMBER": "0"})
	if search_prs is not None:
		search = root / "search.json"
		search.write_text(json.dumps({"total_count": len(search_prs), "items": [{"number": n, "pull_request": {"url": "x"}} for n in search_prs]}))
		env["ISSUE_DEDUP_GATE_PENDING_SEARCH_FILE"] = str(search)
	env.update(overrides)
	script = "set -uo pipefail\ngh_retry() { \"$@\"; }\n" + _tick_function() + "\nissue_dedup_gate_pending_tick\n"
	return subprocess.run(["bash", "-c", script], cwd=work, env=env, capture_output=True, text=True, timeout=120)


def _deletes(root: Path) -> list[str]:
	return [entry["argv"][-1] for entry in _gh_log(root) if "DELETE" in entry["argv"]]


def test_tick_ignores_markers_by_other_authors_and_invalid_markers(sandbox: Path) -> None:
	key_a, key_b, key_c = "a" * 64, "b" * 64, "f" * 64
	_write(sandbox / "gh" / "comments_5.ndjson",
		_marker_comment(11, key_a, _iso(1), login="mallory", user_type="User")
		+ _marker_comment(12, key_b, _iso(1), label="ai:approved")
		+ _marker_comment(13, key_c, _iso(1), fp_line=f"<!-- check-failure-triage:fp={'0' * 64} -->"))
	proc = _run_tick(sandbox, [5])
	assert "outcome=ok prs=1 kept=0 foreign=1 invalid=2 final=0 held=0 expired=0" in proc.stdout, proc.stdout + proc.stderr
	assert _gate_calls(sandbox) == []
	assert _deletes(sandbox) == []
	assert not list((sandbox / "gh").glob("created_*"))


def test_tick_makes_no_search_call_and_skips_without_the_prestep_result(sandbox: Path) -> None:
	proc = _run_tick(sandbox, None)
	assert "ISSUE_DEDUP_GATE op=pending_tick outcome=skip reason=no_search_result" in proc.stdout
	assert _gh_log(sandbox) == []
	_write(sandbox / "gh" / "comments_5.ndjson", _marker_comment(11, "a" * 64, _iso(1)))
	_write(sandbox / "gate_control.json", json.dumps({"decision": "hold"}))
	_run_tick(sandbox, [5])
	assert not any("search/issues" in " ".join(entry["argv"]) for entry in _gh_log(sandbox))


def test_tick_disabled_makes_no_call(sandbox: Path) -> None:
	for switch in ("ISSUE_DEDUP_GATE_ENABLED", "ISSUE_DEDUP_GATE_CHECK_TRIAGE_ENABLED"):
		proc = _run_tick(sandbox, [5], **{switch: "false"})
		assert "ISSUE_DEDUP_GATE op=pending_tick outcome=disabled" in proc.stdout
	assert _gh_log(sandbox) == []


def _prestep_env(root: Path, **overrides: str) -> dict:
	env = _base_env(root)
	env["GITHUB_OUTPUT"] = str(root / "github_output")
	env["STUB_GH_SEARCH"] = json.dumps({"total_count": 1, "items": [{"number": 5, "pull_request": {"url": "x"}}]})
	env.update(overrides)
	return env


def test_prestep_runs_one_search_per_tick(sandbox: Path) -> None:
	script = _run_block(POLL_WORKFLOW.read_text(encoding="utf-8"), "Find pending duplicate-gate candidates")
	proc = subprocess.run(["bash", "-c", script], cwd=sandbox, env=_prestep_env(sandbox), capture_output=True, text=True, timeout=60)
	assert proc.returncode == 0, proc.stdout + proc.stderr
	searches = [entry for entry in _gh_log(sandbox) if "search/issues" in entry["argv"]]
	assert len(searches) == 1
	assert len(_gh_log(sandbox)) == 1
	assert 'repo:owner/repo is:pr is:open "issue-dedup-gate:pending:v1" in:comments' in " ".join(searches[0]["argv"])
	assert "has_pending=true" in (sandbox / "github_output").read_text()
	assert (sandbox / "issue_dedup_gate_pending_search.json").exists()
	(sandbox / "gh" / "gh_log.ndjson").unlink()
	proc = subprocess.run(["bash", "-c", script], cwd=sandbox, env=_prestep_env(sandbox, ISSUE_DEDUP_GATE_CHECK_TRIAGE_ENABLED="false"),
		capture_output=True, text=True, timeout=60)
	assert "outcome=disabled" in proc.stdout
	assert _gh_log(sandbox) == []
	assert not (sandbox / "issue_dedup_gate_pending_search.json").exists()


def test_tick_processes_at_most_five_prs_rotating(sandbox: Path) -> None:
	prs = [101, 102, 103, 104, 105, 106, 107]
	_write(sandbox / "gate_control.json", json.dumps({"decision": "hold"}))

	def read_prs() -> list[int]:
		return [int(entry["argv"][entry["argv"].index("GET") + 2].split("/")[4]) for entry in _gh_log(sandbox)
			if "GET" in entry["argv"] and entry["argv"][-1].startswith(".[]") and "/comments" in " ".join(entry["argv"])]

	proc = _run_tick(sandbox, prs, GITHUB_RUN_NUMBER="0")
	assert "prs=5" in proc.stdout, proc.stdout + proc.stderr
	first = read_prs()
	assert first == [101, 102, 103, 104, 105]
	(sandbox / "gh" / "gh_log.ndjson").unlink()
	_run_tick(sandbox, prs, GITHUB_RUN_NUMBER="5")
	assert read_prs() == [106, 107, 101, 102, 103]


def test_tick_expiry_at_six_hours_creates_without_gate(sandbox: Path) -> None:
	key = "a" * 64
	_write(sandbox / "gh" / "comments_5.ndjson", _marker_comment(21, key, _iso(6)))
	proc = _run_tick(sandbox, [5])
	output = proc.stdout + proc.stderr
	assert f"ISSUE_DEDUP_GATE op=pending key={key} pr=5 decision=create_hold_expired outcome=hold_expired" in output
	assert "expired=1" in output
	assert _gate_calls(sandbox) == []
	created = next((sandbox / "gh").glob("created_*.md")).read_text()
	assert created.startswith(f"<!-- check-failure-triage:fp={key} -->")
	assert created.endswith("\n- **Duplicate gate:** unavailable for 6h; opened unchecked.\n")
	meta = json.loads(next((sandbox / "gh").glob("created_*.json")).read_text())
	assert meta["label"] == "ai:check-triage" and meta["title"].startswith("CI failure: ")
	assert _deletes(sandbox) == ["repos/owner/repo/issues/comments/21"]


def test_tick_marker_deleted_after_create_and_comment_kept_on_hold(sandbox: Path) -> None:
	key_create, key_comment, key_hold = "a" * 64, "b" * 64, "f" * 64
	_write(sandbox / "gh" / "comments_5.ndjson", _marker_comment(31, key_create, _iso(1)) + _marker_comment(32, key_comment, _iso(1.5)))
	_write(sandbox / "gh" / "comments_6.ndjson", _marker_comment(33, key_hold, _iso(2)))
	_write(sandbox / "gate_control.json", json.dumps({
		key_create: {"decision": "create"},
		key_comment: {"decision": "comment_existing", "target_url": "https://github.com/owner/repo/issues/42"},
		key_hold: {"decision": "hold"},
	}))
	proc = _run_tick(sandbox, [5, 6])
	output = proc.stdout + proc.stderr
	assert len(_gate_calls(sandbox)) == 1
	assert {candidate["key"] for candidate in _gate_calls(sandbox)[0]["candidates"]} == {key_create, key_comment, key_hold}
	assert all(candidate["first_held_at"] for candidate in _gate_calls(sandbox)[0]["candidates"])
	assert f"key={key_create} pr=5 decision=create outcome=created" in output
	assert f"key={key_comment} pr=5 decision=comment_existing outcome=commented" in output
	assert f"key={key_hold} pr=6 decision=hold outcome=held" in output
	assert sorted(_deletes(sandbox)) == ["repos/owner/repo/issues/comments/31", "repos/owner/repo/issues/comments/32"]
	posted = _posted(sandbox)
	assert [item["path"] for item in posted] == ["repos/owner/repo/issues/42/comments"]
	assert f"issue-dedup-gate:occurrence:v1 creator=check_triage key={key_comment} run=4242" in posted[0]["body"]
	assert "outcome=ok prs=2 kept=3 foreign=0 invalid=0 final=2 held=1 expired=0" in output


def test_tick_failed_create_keeps_marker(sandbox: Path) -> None:
	key = "a" * 64
	_write(sandbox / "gh" / "comments_5.ndjson", _marker_comment(41, key, _iso(1)))
	_write(sandbox / "gate_control.json", json.dumps({"decision": "create"}))
	proc = _run_tick(sandbox, [5], STUB_GH_CREATE_FAIL="1")
	assert f"key={key} pr=5 decision=create outcome=create_failed" in proc.stdout
	assert _deletes(sandbox) == []


def test_tick_already_tracked_deletes_marker_without_create(sandbox: Path) -> None:
	key = "a" * 64
	_write(sandbox / "gh" / "comments_5.ndjson", _marker_comment(51, key, _iso(1)))
	_write(sandbox / "gate_control.json", json.dumps({"decision": "create"}))
	listing = json.dumps([{"number": 77, "body": f"<!-- check-failure-triage:fp={key} -->\nx"}])
	proc = _run_tick(sandbox, [5], STUB_GH_LISTING=listing)
	assert f"key={key} pr=5 decision=create outcome=already_tracked" in proc.stdout
	assert not list((sandbox / "gh").glob("created_*"))
	assert _deletes(sandbox) == ["repos/owner/repo/issues/comments/51"]


def test_tick_unusable_gate_output_keeps_holds(sandbox: Path) -> None:
	key = "a" * 64
	_write(sandbox / "gh" / "comments_5.ndjson", _marker_comment(61, key, _iso(1)))
	_write(sandbox / "gate_control.json", json.dumps({"rc": 2}))
	proc = _run_tick(sandbox, [5])
	assert f"key={key} pr=5 decision=hold outcome=held" in proc.stdout
	assert _deletes(sandbox) == []
	assert not list((sandbox / "gh").glob("created_*"))


def test_tick_wired_once_in_the_standalone_sweep_tail() -> None:
	text = POLLER_SCRIPT.read_text(encoding="utf-8")
	call = 'issue_dedup_gate_pending_tick || echo "ISSUE_DEDUP_GATE op=pending_tick outcome=error rc=$?"'
	assert text.count(call) == 1
	assert text.index("_poll_optional_step_allowed standalone_pr_sweeps") < text.index(call)
	assert text.rstrip("\n").endswith(call + "\n_standalone_sweep_alert_level_restore")
	assert "Batching contract (CLAUDE.md §14)" in text[text.index("# --- issue_dedup_gate_pending_tick"):text.index(call)]


def test_workflows_forward_the_gate_switches() -> None:
	triage = TRIAGE_WORKFLOW.read_text(encoding="utf-8")
	poll = POLL_WORKFLOW.read_text(encoding="utf-8")
	for name, default in (("ISSUE_DEDUP_GATE_ENABLED", "'true'"), ("ISSUE_DEDUP_GATE_CHECK_TRIAGE_ENABLED", "'true'"), ("ISSUE_DEDUP_GATE_MAX_HOLD_HOURS", "'6'")):
		line = f"{name}: ${{{{ vars.{name} || {default} }}}}"
		assert triage.count(line) == 1, name
		assert poll.count(line) >= 2, name
	# Full poller, standalone recovery sweep (env parity) and standalone PR sweeps.
	assert poll.count("ISSUE_DEDUP_GATE_PENDING_SEARCH_FILE: ${{ runner.temp }}/issue_dedup_gate_pending_search.json") == 3
	for workflow in (TRIAGE_WORKFLOW, POLL_WORKFLOW):
		assert workflow.stat().st_size < 480000


# --- review fixes: supersede candidate, gate absent, occurrence dedup ------


def _set_supersede(triage: Triage, issue: str) -> None:
	path = triage.runtime / "triage_metadata.json"
	meta = json.loads(path.read_text(encoding="utf-8"))
	meta["supersede_issue"] = issue
	path.write_text(json.dumps(meta), encoding="utf-8")


def test_occurrence_on_supersede_candidate_creates_instead(sandbox: Path) -> None:
	triage = Triage(sandbox)
	_set_supersede(triage, "42")
	_write(sandbox / "gate_control.json", json.dumps({"decision": "comment_existing", "target_url": "https://github.com/owner/repo/issues/42"}))
	triage.run("dedup-gate")
	apply = triage.run("dedup-gate-apply")
	assert apply.returncode == 0, apply.stdout + apply.stderr
	assert "decision=create outcome=target_is_supersede_candidate" in apply.stdout
	assert _posted(sandbox) == []


def test_hold_with_supersede_candidate_creates_unchecked(sandbox: Path) -> None:
	triage = Triage(sandbox)
	_set_supersede(triage, "42")
	_write(sandbox / "gate_control.json", json.dumps({"decision": "hold"}))
	triage.run("dedup-gate")
	apply = triage.run("dedup-gate-apply")
	assert apply.returncode == 0, apply.stdout + apply.stderr
	assert "decision=create outcome=hold_skipped_supersede" in apply.stdout
	assert triage.body.read_text().endswith("\n- **Duplicate gate:** unavailable for 0h; opened unchecked.\n")
	assert _posted(sandbox) == []


def test_tick_without_gate_script_still_expires_holds(sandbox: Path) -> None:
	key_old, key_new = "a" * 64, "b" * 64
	_write(sandbox / "gh" / "comments_5.ndjson", _marker_comment(71, key_old, _iso(7)) + _marker_comment(72, key_new, _iso(1)))
	proc = _run_tick(sandbox, [5], ISSUE_DEDUP_GATE_SCRIPT="scripts/no_such_gate.py")
	output = proc.stdout + proc.stderr
	assert "ISSUE_DEDUP_GATE op=pending_tick gate=absent" in output
	assert f"key={key_old} pr=5 decision=create_hold_expired outcome=hold_expired" in output
	assert f"key={key_new} pr=5 decision=hold outcome=held" in output
	assert "kept=2 foreign=0 invalid=0 final=1 held=1 expired=1" in output
	assert _gate_calls(sandbox) == []
	assert not any("/pulls/" in " ".join(entry["argv"]) for entry in _gh_log(sandbox))
	assert _deletes(sandbox) == ["repos/owner/repo/issues/comments/71"]


def test_tick_active_hold_without_head_sha_is_counted_held(sandbox: Path) -> None:
	key = "a" * 64
	_write(sandbox / "gh" / "comments_5.ndjson", _marker_comment(81, key, _iso(1)))
	proc = _run_tick(sandbox, [5], STUB_GH_HEAD_SHA="")
	assert f"key={key} pr=5 decision=hold outcome=held" in proc.stdout, proc.stdout + proc.stderr
	assert "held=1" in proc.stdout
	assert _gate_calls(sandbox) == []


def test_tick_skips_an_occurrence_already_posted(sandbox: Path) -> None:
	key, held_at = "a" * 64, _iso(1)
	_write(sandbox / "gh" / "comments_5.ndjson", _marker_comment(91, key, held_at))
	earlier = f"x\n- **Held since:** {held_at}\n\n<!-- issue-dedup-gate:occurrence:v1 creator=check_triage key={key} run=1 -->"
	_write(sandbox / "gh" / "comments_42.ndjson", json.dumps(earlier) + "\n")
	_write(sandbox / "gate_control.json", json.dumps({"decision": "comment_existing", "target_url": "https://github.com/owner/repo/issues/42"}))
	proc = _run_tick(sandbox, [5])
	assert f"key={key} pr=5 decision=comment_existing outcome=already_posted" in proc.stdout, proc.stdout + proc.stderr
	assert _posted(sandbox) == []
	assert _deletes(sandbox) == ["repos/owner/repo/issues/comments/91"]


def test_tick_commit_target_comments_on_the_held_pr(sandbox: Path) -> None:
	key = "a" * 64
	_write(sandbox / "gh" / "comments_5.ndjson", _marker_comment(95, key, _iso(1)))
	_write(sandbox / "gate_control.json", json.dumps({"decision": "skip_pending_deploy", "target_url": "https://github.com/owner/repo/commit/abcdef1234567"}))
	proc = _run_tick(sandbox, [5])
	assert f"key={key} pr=5 decision=skip_pending_deploy outcome=commented" in proc.stdout, proc.stdout + proc.stderr
	posted = _posted(sandbox)
	assert [item["path"] for item in posted] == ["repos/owner/repo/issues/5/comments"]
	assert "https://github.com/owner/repo/commit/abcdef1234567" in posted[0]["body"]
	assert _deletes(sandbox) == ["repos/owner/repo/issues/comments/95"]


# --- review fixes: stored failing SHA, occurrence read failure ---------------


def test_tick_uses_the_stored_failing_sha_without_a_pulls_read(sandbox: Path) -> None:
	key, stored_sha = "a" * 64, "1" * 40
	comment = json.loads(_marker_comment(97, key, _iso(1)))
	comment["body"] += f"\n<!-- issue-dedup-gate:failing-sha:v1 sha={stored_sha} -->\n"
	_write(sandbox / "gh" / "comments_5.ndjson", json.dumps(comment) + "\n")
	_write(sandbox / "gate_control.json", json.dumps({"decision": "hold"}))
	proc = _run_tick(sandbox, [5], STUB_GH_HEAD_SHA="2" * 40)
	assert f"key={key} pr=5 decision=hold outcome=held" in proc.stdout, proc.stdout + proc.stderr
	assert [candidate["failing_sha"] for candidate in _gate_calls(sandbox)[0]["candidates"]] == [stored_sha]
	assert not any("/pulls/" in " ".join(entry["argv"]) for entry in _gh_log(sandbox))


def test_tick_occurrence_read_failure_keeps_the_marker(sandbox: Path) -> None:
	key = "a" * 64
	_write(sandbox / "gh" / "comments_5.ndjson", _marker_comment(99, key, _iso(1)))
	_write(sandbox / "gate_control.json", json.dumps({"decision": "comment_existing", "target_url": "https://github.com/owner/repo/issues/42"}))
	proc = _run_tick(sandbox, [5], STUB_GH_COMMENTS_FAIL="42")
	assert f"key={key} pr=5 decision=comment_existing outcome=occurrence_read_failed" in proc.stdout, proc.stdout + proc.stderr
	assert _posted(sandbox) == []
	assert _deletes(sandbox) == []


# --- review fixes: a repeat failure during the hold updates the failing SHA --


def test_hold_with_active_marker_moves_the_failing_sha_to_the_new_failure(sandbox: Path) -> None:
	triage = Triage(sandbox)
	_write(sandbox / "gate_control.json", json.dumps({"decision": "hold"}))
	old_sha = "a" * 40
	held = json.loads(_bot_marker_line(_iso(1)))
	held.update(id=555, body=held["body"] + f"\n<!-- issue-dedup-gate:failing-sha:v1 sha={old_sha} -->\n")
	_write(sandbox / "gh" / f"comments_{PR}.ndjson", json.dumps(held) + "\n")
	triage.run("dedup-gate")
	apply = triage.run("dedup-gate-apply")
	assert apply.returncode == 10, apply.stdout + apply.stderr
	assert "decision=hold outcome=already_pending" in apply.stdout
	assert "dedup_gate_hold failing_sha=updated" in apply.stdout
	assert _posted(sandbox) == []
	patches = [entry for entry in _gh_log(sandbox) if "PATCH" in entry["argv"]]
	assert len(patches) == 1
	assert "repos/owner/repo/issues/comments/555" in patches[0]["argv"]
	assert patches[0]["token"] == JOB_TOKEN
	body_arg = next(arg for arg in patches[0]["argv"] if arg.startswith("body=@"))
	new_body = Path(body_arg[len("body=@"):]).read_text(encoding="utf-8")
	assert f"sha={HEAD_SHA}" in new_body and f"sha={old_sha}" not in new_body
	marker = GATE.parse_pending_marker(new_body)
	assert marker is not None and marker["first_held_at"] == GATE.parse_pending_marker(held["body"])["first_held_at"]


def test_hold_with_active_marker_and_same_sha_makes_no_edit(sandbox: Path) -> None:
	triage = Triage(sandbox)
	_write(sandbox / "gate_control.json", json.dumps({"decision": "hold"}))
	held = json.loads(_bot_marker_line(_iso(1)))
	held.update(id=556, body=held["body"] + f"\n<!-- issue-dedup-gate:failing-sha:v1 sha={HEAD_SHA} -->\n")
	_write(sandbox / "gh" / f"comments_{PR}.ndjson", json.dumps(held) + "\n")
	triage.run("dedup-gate")
	apply = triage.run("dedup-gate-apply")
	assert apply.returncode == 10, apply.stdout + apply.stderr
	assert not any("PATCH" in entry["argv"] for entry in _gh_log(sandbox))


def test_tick_ignores_a_failing_sha_token_before_the_marker(sandbox: Path) -> None:
	key, stray_sha = "a" * 64, "3" * 40
	comment = json.loads(_marker_comment(98, key, _iso(1)))
	# The real hold comment names the marker in its prose line first; a token
	# between that prose and the marker must not be taken as the marker's.
	prose = "Check-failure triage is held for the duplicate-issue gate (`issue-dedup-gate:pending:v1`); the poller retries it.\n"
	comment["body"] = prose + f"<!-- issue-dedup-gate:failing-sha:v1 sha={stray_sha} -->\n" + comment["body"]
	_write(sandbox / "gh" / "comments_5.ndjson", json.dumps(comment) + "\n")
	_write(sandbox / "gate_control.json", json.dumps({"decision": "hold"}))
	proc = _run_tick(sandbox, [5], STUB_GH_HEAD_SHA="4" * 40)
	assert f"key={key} pr=5 decision=hold outcome=held" in proc.stdout, proc.stdout + proc.stderr
	assert [candidate["failing_sha"] for candidate in _gate_calls(sandbox)[0]["candidates"]] == ["4" * 40]


# --- review fixes: failed SHA edit fails open, newest SHA across PRs --------


def test_hold_with_active_marker_and_failed_sha_edit_reposts_a_fresh_marker(sandbox: Path) -> None:
	# A failed edit (e.g. a 404 after the poller settled the key) holds this
	# failure again as a fresh marker instead of creating unchecked, so a key
	# the poller just created settles as already_tracked rather than twice.
	triage = Triage(sandbox)
	_write(sandbox / "gate_control.json", json.dumps({"decision": "hold"}))
	held = json.loads(_bot_marker_line(_iso(1)))
	held.update(id=557, body=held["body"] + f"\n<!-- issue-dedup-gate:failing-sha:v1 sha={'a' * 40} -->\n")
	_write(sandbox / "gh" / f"comments_{PR}.ndjson", json.dumps(held) + "\n")
	triage.run("dedup-gate")
	apply = triage.run("dedup-gate-apply", STUB_GH_PATCH_FAIL="1")
	assert apply.returncode == 10, apply.stdout + apply.stderr
	assert "dedup_gate_hold failing_sha=update_failed action=repost" in apply.stdout
	assert "decision=hold outcome=held" in apply.stdout
	posted = _posted(sandbox)
	assert [item["path"] for item in posted] == [f"repos/owner/repo/issues/{PR}/comments"]
	assert posted[0]["token"] == JOB_TOKEN
	assert f"<!-- issue-dedup-gate:failing-sha:v1 sha={HEAD_SHA} -->" in posted[0]["body"]
	assert GATE.parse_pending_marker(posted[0]["body"])["key"] == FP


def test_hold_with_failed_sha_edit_and_failed_repost_creates(sandbox: Path) -> None:
	triage = Triage(sandbox)
	_write(sandbox / "gate_control.json", json.dumps({"decision": "hold"}))
	held = json.loads(_bot_marker_line(_iso(1)))
	held.update(id=558, body=held["body"] + f"\n<!-- issue-dedup-gate:failing-sha:v1 sha={'a' * 40} -->\n")
	_write(sandbox / "gh" / f"comments_{PR}.ndjson", json.dumps(held) + "\n")
	triage.run("dedup-gate")
	apply = triage.run("dedup-gate-apply", STUB_GH_PATCH_FAIL="1", STUB_GH_POST_FAIL="1")
	assert apply.returncode == 0, apply.stdout + apply.stderr
	assert "decision=create outcome=hold_write_failed" in apply.stdout
	assert triage.body.read_text().endswith("\n- **Duplicate gate:** unavailable for 0h; opened unchecked.\n")
	assert _posted(sandbox) == []


def test_tick_shared_key_uses_the_newest_failing_sha_and_oldest_hold(sandbox: Path) -> None:
	key, sha_old, sha_new = "a" * 64, "1" * 40, "2" * 40
	held_old, held_new = _iso(3), _iso(1)
	older = json.loads(_marker_comment(201, key, held_old))
	older["body"] += f"\n<!-- issue-dedup-gate:failing-sha:v1 sha={sha_old} -->\n"
	newer = json.loads(_marker_comment(202, key, held_new))
	newer["body"] += f"\n<!-- issue-dedup-gate:failing-sha:v1 sha={sha_new} -->\n"
	_write(sandbox / "gh" / "comments_5.ndjson", json.dumps(older) + "\n")
	_write(sandbox / "gh" / "comments_6.ndjson", json.dumps(newer) + "\n")
	_write(sandbox / "gate_control.json", json.dumps({"decision": "create"}))
	proc = _run_tick(sandbox, [6, 5])
	output = proc.stdout + proc.stderr
	candidates = _gate_calls(sandbox)[0]["candidates"]
	assert [(c["failing_sha"], c["first_held_at"]) for c in candidates] == [(sha_new, held_old)], output
	# Every PR holding the key is excluded, not only the oldest hold's PR.
	assert [c["exclude_numbers"] for c in candidates] == [[5, 6]], output
	assert f"key={key} pr=5 decision=create outcome=created" in output
	assert sorted(_deletes(sandbox)) == ["repos/owner/repo/issues/comments/201", "repos/owner/repo/issues/comments/202"]


# --- review fixes: a PATCHed token wins by the comment's updated_at ----------


def test_tick_shared_key_prefers_a_patched_sha_by_updated_at(sandbox: Path) -> None:
	key, sha_patched, sha_other = "a" * 64, "5" * 40, "6" * 40
	held_a, held_b, patched_at = _iso(3), _iso(2), _iso(1)
	# PR A held first (T1), then its token PATCHed to a newer failure (T3);
	# PR B held later (T2) with its original SHA. The gate must get A's SHA.
	marker_a = json.loads(_marker_comment(301, key, held_a))
	marker_a["body"] += f"\n<!-- issue-dedup-gate:failing-sha:v1 sha={sha_patched} -->\n"
	marker_a["updated_at"] = patched_at
	marker_b = json.loads(_marker_comment(302, key, held_b))
	marker_b["body"] += f"\n<!-- issue-dedup-gate:failing-sha:v1 sha={sha_other} -->\n"
	marker_b["updated_at"] = held_b
	_write(sandbox / "gh" / "comments_5.ndjson", json.dumps(marker_a) + "\n")
	_write(sandbox / "gh" / "comments_6.ndjson", json.dumps(marker_b) + "\n")
	_write(sandbox / "gate_control.json", json.dumps({"decision": "hold"}))
	proc = _run_tick(sandbox, [5, 6])
	output = proc.stdout + proc.stderr
	candidates = _gate_calls(sandbox)[0]["candidates"]
	assert [(c["failing_sha"], c["first_held_at"]) for c in candidates] == [(sha_patched, held_a)], output
	assert f"key={key} pr=5 decision=hold outcome=held" in output


# --- review fixes: a marker PATCHed during the tick is not deleted ----------


@pytest.mark.parametrize("stamp_now,deleted", [
	("2026-12-06T01:00:00Z -", True),
	("2026-12-06T01:05:00Z -", False),
	# A PATCH in the same second as the snapshot: same updated_at, new token.
	("2026-12-06T01:00:00Z " + "9" * 40, False),
])
def test_tick_keeps_a_marker_patched_since_the_snapshot(sandbox: Path, stamp_now: str, deleted: bool) -> None:
	key = "a" * 64
	comment = json.loads(_marker_comment(401, key, _iso(1)))
	comment["updated_at"] = "2026-12-06T01:00:00Z"
	_write(sandbox / "gh" / "comments_5.ndjson", json.dumps(comment) + "\n")
	_write(sandbox / "gh" / "comment_stamp_401.txt", stamp_now)
	_write(sandbox / "gate_control.json", json.dumps({"decision": "create"}))
	proc = _run_tick(sandbox, [5])
	output = proc.stdout + proc.stderr
	assert f"key={key} pr=5 decision=create outcome=created" in output, output
	assert _deletes(sandbox) == (["repos/owner/repo/issues/comments/401"] if deleted else [])
	assert ("delete=kept_changed" in output) is (not deleted)


def test_triage_gate_step_gets_the_full_engine_support_root() -> None:
	# claude_run needs codex_isolated_exec.sh next to ai_engine.sh; the trusted
	# triage dir lacks it, so the gate step must point at the staged root.
	text = TRIAGE_WORKFLOW.read_text(encoding="utf-8")
	staging = _run_block(text, "Stage workflow support files")
	gate_step = _run_block(text, "Check triage candidate for a duplicate issue")
	assert 'ai_engine_stage_support "${PWD}/.codex-workflow-src" "${dedup_gate_engine_support}"' in staging
	assert 'dedup_gate_engine_support="${RUNNER_TEMP}/check-triage-dedup-gate-engine-support"' in staging
	assert 'dedup_gate_engine_support="${RUNNER_TEMP}/check-triage-dedup-gate-engine-support"' in gate_step
	assert 'export CLAUDE_ENGINE_SUPPORT_DIR="${dedup_gate_engine_support}"' in gate_step
	assert gate_step.index("export CLAUDE_ENGINE_SUPPORT_DIR") < gate_step.index("bash scripts/check_failure_triage.sh")


def test_tick_keeps_a_marker_whose_re_read_fails(sandbox: Path) -> None:
	key = "a" * 64
	comment = json.loads(_marker_comment(402, key, _iso(1)))
	comment["updated_at"] = "2026-12-06T01:00:00Z"
	_write(sandbox / "gh" / "comments_5.ndjson", json.dumps(comment) + "\n")
	# No comment_stamp_402.txt: the stub fails the issues/comments/<id> re-read.
	_write(sandbox / "gate_control.json", json.dumps({"decision": "create"}))
	proc = _run_tick(sandbox, [5])
	output = proc.stdout + proc.stderr
	assert "delete=kept_unverified" in output and "delete=kept_changed" not in output, output
	assert _deletes(sandbox) == []


# --- review fixes: unread siblings excluded, expired already_tracked delete --


def test_tick_excludes_held_prs_not_read_this_tick(sandbox: Path) -> None:
	# Six PRs hold markers; this tick reads five (101-105). The sixth (106)
	# is still excluded, so the gate cannot cite it as the open duplicate.
	key = "a" * 64
	_write(sandbox / "gh" / "comments_101.ndjson", _marker_comment(501, key, _iso(1)))
	_write(sandbox / "gate_control.json", json.dumps({"decision": "hold"}))
	proc = _run_tick(sandbox, [101, 102, 103, 104, 105, 106], GITHUB_RUN_NUMBER="0")
	output = proc.stdout + proc.stderr
	assert "prs=5" in output, output
	assert [c["exclude_numbers"] for c in _gate_calls(sandbox)[0]["candidates"]] == [[101, 102, 103, 104, 105, 106]], output


def test_tick_expired_already_tracked_deletes_without_the_re_read(sandbox: Path) -> None:
	key = "a" * 64
	comment = json.loads(_marker_comment(502, key, _iso(7)))
	comment["updated_at"] = "2026-12-06T01:00:00Z"
	_write(sandbox / "gh" / "comments_5.ndjson", json.dumps(comment) + "\n")
	# No comment_stamp_502.txt: a re-read would fail and keep the marker.
	listing = json.dumps([{"number": 77, "body": f"<!-- check-failure-triage:fp={key} -->\nx"}])
	proc = _run_tick(sandbox, [5], STUB_GH_LISTING=listing)
	output = proc.stdout + proc.stderr
	assert f"key={key} pr=5 decision=create_hold_expired outcome=already_tracked" in output, output
	assert "kept_unverified" not in output
	assert _deletes(sandbox) == ["repos/owner/repo/issues/comments/502"]
