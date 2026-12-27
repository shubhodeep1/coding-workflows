#!/usr/bin/env python3
# ci-delta-weight: 400
"""Heal intake duplicate-issue gate (docs/plans/issue-dedup-gate-plan.md, Phase 2, Refs #10644).

scripts/workflow_failure_heal_intake.sh asks scripts/issue_dedup_gate.py
(`check --creator heal_intake`) before it opens a heal issue, and
scripts/workflow_failure_heal_queue.sh keeps the reports the gate holds as
signed comments on the heal queue issue and replays them hourly. These tests
drive the intake through the stub-gh harness of tests/test_workflow_failure_heal.py
with a stub gate (ISSUE_DEDUP_GATE_SCRIPT) that records its input and writes
canned output, or calls the real `decide()` for the hold rules.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import issue_dedup_gate as gate  # noqa: E402
import test_workflow_failure_heal as base  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "issue_dedup_gate" / "heal_9861_9865.json"
SELF_REPO = base.SELF_REPO
SECRET = "dedup-gate-test-secret"
QUEUE_ISSUE = "77"
QUEUE_COMMENTS = f"repos/{SELF_REPO}/issues/{QUEUE_ISSUE}/comments"
SOURCE_COMMENTS = f"repos/{SELF_REPO}/issues/4174/comments"
OUTCOME_MARKER = "<!-- workflow-failure-heal:outcome -->"
SAFE_ISSUE = f"https://github.com/{SELF_REPO}/issues/950"

STUB_GATE = r'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
control_path = Path(os.environ["MOCK_DEDUP_GATE_CONTROL"])
control = json.loads(control_path.read_text())

def arg(name):
	return args[args.index(name) + 1]

candidates = json.loads(Path(arg("--candidates")).read_text())
calls_path = control_path.with_name("gate_calls.json")
calls = json.loads(calls_path.read_text()) if calls_path.exists() else []
calls.append({"args": args, "candidates": candidates})
calls_path.write_text(json.dumps(calls))
if control.get("exit"):
	sys.exit(control["exit"])
if control.get("garbage"):
	Path(arg("--out")).write_text("not json")
	sys.exit(0)
results = []
for candidate in candidates:
	if control.get("mode") == "real_unavailable":
		sys.path.insert(0, control["scripts_dir"])
		import issue_dedup_gate as real
		decision = real.decide(None, None, None, True, candidate.get("first_held_at"), time.time(), real.max_hold_hours())
	else:
		decision = {"decision": control.get("decision", "create"), "target_url": control.get("target_url", ""), "note": control.get("note", "")}
	results.append({"key": candidate["key"], "decision": decision["decision"], "target_url": decision["target_url"], "note": decision["note"],
		"verdict": control.get("verdict", ""), "confidence": control.get("confidence", ""), "reason": control.get("reason", "")})
	print("ISSUE_DEDUP_GATE creator=%s key=%s decision=%s" % (arg("--creator"), candidate["key"], decision["decision"]))
Path(arg("--out")).write_text(json.dumps(results))
'''

REPLAY_WRAPPER = "#!/usr/bin/env bash\nexec bash scripts/workflow_failure_heal_queue.sh held-replay\n"


def _iso(value: datetime) -> str:
	return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _autofix_payload(evidence: str | None = None) -> dict:
	fields = {"script_ref": "stable", "crash_file": "scripts/safe.py", "changed_files": ["scripts/safe.py"]}
	if evidence is not None:
		fields["failure_evidence"] = evidence
	return base._self_repo_autofix_payload(**fields)


def _autofix_state(**overrides) -> dict:
	state = base._self_repo_autofix_state(["stable", "main", "ai/issue-4173"])
	state.update(overrides)
	return state


def _run(payload: dict, state: dict, control: dict | None, *, extra_env: dict | None = None, copy_gate: bool = True,
		setup=None, replay: bool = False, monkeypatch=None) -> tuple[subprocess.CompletedProcess[str], dict, list[dict]]:
	"""Run the intake (or, with replay=True, `held-replay`) with the stub gate."""
	with tempfile.TemporaryDirectory(prefix="heal-dedup-gate-") as outer_name:
		outer = Path(outer_name)
		stub = outer / "stub_gate.py"
		stub.write_text(STUB_GATE, encoding="utf-8")
		(outer / "control.json").write_text(json.dumps(dict(control or {}, scripts_dir=str(SCRIPTS_DIR))), encoding="utf-8")
		prepare = setup or base._prepare_scope_support

		def setup_git(tmp: Path, work: Path) -> None:
			shutil.copy(SCRIPTS_DIR / "workflow_failure_heal_queue.sh", work / "scripts" / "workflow_failure_heal_queue.sh")
			if copy_gate:
				shutil.copy(SCRIPTS_DIR / "issue_dedup_gate.py", work / "scripts" / "issue_dedup_gate.py")
			prepare(tmp, work)

		env = {
			"ISSUE_DEDUP_GATE_SCRIPT": str(stub),
			"MOCK_DEDUP_GATE_CONTROL": str(outer / "control.json"),
			"AI_COMMENT_SIGNING_SECRET": SECRET,
			"HEAL_INTAKE_QUEUE_ISSUE": QUEUE_ISSUE,
			**base.SCOPE_GUARD_ON,
		}
		env.update(extra_env or {})
		if replay:
			# held-replay runs only inside a queue ticket (acquire exports its
			# epoch); a test passes None to model a run without one.
			env.setdefault("HEAL_INTAKE_QUEUE_TICKET_EPOCH", str(int(time.time())))
			wrapper = outer / "replay.sh"
			wrapper.write_text(REPLAY_WRAPPER, encoding="utf-8")
			monkeypatch.setattr(base, "INTAKE_SCRIPT", wrapper)
		result, state_after, _ = base._run_intake(payload, state, diagnosis=base.DIAG_WORKFLOW_DEFECT, extra_env=env, setup_git=setup_git, scope_marker_guard=True)
		calls_path = outer / "gate_calls.json"
		calls = json.loads(calls_path.read_text(encoding="utf-8")) if calls_path.exists() else []
		return result, state_after, calls


def _posted(state: dict, path: str) -> list[dict]:
	return [comment for comment in state.get("comments_posted", []) if comment["path"] == path]


def _last_line(text: str) -> str:
	return text.rstrip("\n").splitlines()[-1]


def _held_comment(comment_id: int, payload: dict, key: str, *, first_held_at: str, attempts: int = 1, secret: str = SECRET) -> dict:
	marker = gate.held_marker("heal_intake", key, first_held_at, attempts, json.dumps(payload), secret=secret)
	return {"id": comment_id, "user": {"login": "workflow-bot"}, "body": f"Held heal report.\n\n{marker}\n"}


def _create_argv(calls: list[list[str]]) -> list[list[str]]:
	"""`gh issue create` argv with each --body-file path cut to its file name."""
	return [[Path(arg).name if index and call[index - 1] == "--body-file" else arg for index, arg in enumerate(call)] for call in calls]


def _fp_of(payload: dict) -> str:
	"""The intake's fingerprint for a report: run it once with the gate switched off."""
	result, _, _ = _run(payload, _autofix_state(), None, extra_env={"ISSUE_DEDUP_GATE_ENABLED": "false"})
	line = next(entry for entry in result.stdout.splitlines() if entry.startswith("WORKFLOW_HEAL fingerprint fp="))
	return line.split("fp=", 1)[1].split()[0]


# --- the #9861 / #9865 duplicate pair ------------------------------------------


def test_9861_9865_pair_gives_one_issue_and_one_occurrence_comment() -> None:
	fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
	first, second = fixture["reports"]
	result, state, calls = _run(_autofix_payload(first["failure_evidence"]), _autofix_state(), first["gate"])
	assert result.returncode == 0, result.stdout + result.stderr
	assert len(state["issues_created"]) == 1
	created_url = f"https://github.com/{SELF_REPO}/issues/901"
	assert len(calls) == 1 and calls[0]["args"][:3] == ["check", "--creator", "heal_intake"]
	assert calls[0]["args"][calls[0]["args"].index("--target-repository") + 1] == SELF_REPO
	candidate = calls[0]["candidates"][0]
	first_fp = candidate["key"]
	assert len(first_fp) == 64 and candidate["repo"] == SELF_REPO and candidate["failing_sha"] == base.SHA_B
	assert candidate["title"] == state["issues_created"][0]["title"]
	assert f"WORKFLOW_HEAL dedup_gate creator=heal_intake fp={first_fp} decision=create outcome=ok" in result.stdout

	# The second report: another fingerprint (the role differs), so only the gate catches it.
	heal_issue = {"number": 901, "title": state["issues_created"][0]["title"], "state": "open", "state_reason": None, "body": "",
		"created_at": "2026-12-01T00:00:00Z", "closed_at": None, "html_url": created_url, "pull_request": False}
	control = dict(second["gate"], target_url=created_url)
	result, state, calls = _run(_autofix_payload(second["failure_evidence"]), _autofix_state(heal_issues=[heal_issue]), control)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "issues_created" not in state
	second_fp = calls[0]["candidates"][0]["key"]
	assert second_fp != first_fp
	assert [issue["number"] for issue in calls[0]["candidates"][0]["existing_issues"]] == [901]
	occurrences = _posted(state, f"repos/{SELF_REPO}/issues/901/comments")
	assert len(occurrences) == 1
	assert gate.parse_occurrence_marker(_last_line(occurrences[0]["body"])) == {"creator": "heal_intake", "key": second_fp, "run": "777"}
	assert "- **Duplicate gate:** duplicate (high): Same missing Claude credential" in occurrences[0]["body"]
	source = _posted(state, SOURCE_COMMENTS)
	assert len(source) == 1 and source[0]["body"].startswith(OUTCOME_MARKER) and created_url in source[0]["body"]
	assert f"decision=comment_existing outcome=ok target={created_url} occurrence=posted" in result.stdout

	# A repeat of the same key and run posts no second occurrence comment.
	state_repeat = _autofix_state(heal_issues=[heal_issue])
	state_repeat["comments"][f"repos/{SELF_REPO}/issues/901/comments"] = [{"id": 6001, "user": {"login": "workflow-bot"}, "body": occurrences[0]["body"]}]
	result, state, _ = _run(_autofix_payload(second["failure_evidence"]), state_repeat, control)
	assert result.returncode == 0, result.stdout + result.stderr
	assert not _posted(state, f"repos/{SELF_REPO}/issues/901/comments")
	assert "dedup_gate_occurrence outcome=already_posted" in result.stdout
	assert "issues_created" not in state


def test_comment_existing_in_another_repository_creates() -> None:
	control = {"decision": "comment_existing", "target_url": "https://github.com/someone/else/issues/5", "verdict": "duplicate", "confidence": "high"}
	result, state, _ = _run(_autofix_payload(), _autofix_state(), control)
	assert result.returncode == 0, result.stdout + result.stderr
	assert len(state["issues_created"]) == 1
	assert "decision=create outcome=target_repo_mismatch" in result.stdout
	assert not [c for c in state.get("comments_posted", []) if "someone/else" in c["path"]]


# --- already fixed, not yet deployed ------------------------------------------------


def test_skip_pending_deploy_posts_already_fixed_comment_and_creates_nothing() -> None:
	control = {"decision": "skip_pending_deploy", "target_url": f"https://github.com/{SELF_REPO}/pull/950", "verdict": "already_fixed", "confidence": "high"}
	result, state, _ = _run(_autofix_payload(), _autofix_state(), control)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "issues_created" not in state
	source = _posted(state, SOURCE_COMMENTS)
	assert len(source) == 1 and source[0]["body"].startswith(OUTCOME_MARKER)
	assert f"already fixed by https://github.com/{SELF_REPO}/pull/950" in source[0]["body"] and base.SHA_B in source[0]["body"]
	assert "decision=skip_pending_deploy outcome=ok" in result.stdout
	assert "AI_ENGINE_FALLBACK_REFUSED" not in result.stdout + result.stderr


def test_skip_pending_deploy_validation_report_ends_in_already_fixed_route_marker() -> None:
	payload = base._validation_payload()
	control = {"decision": "skip_pending_deploy", "target_url": f"https://github.com/{SELF_REPO}/pull/950", "verdict": "already_fixed", "confidence": "high"}
	result, state, _ = _run(payload, base._validation_intake_state(), control, setup=base._prepare_validation_scope_support(payload))
	assert "issues_created" not in state
	comment = base._assert_validation_route(result, state, "already-fixed", classification="workflow-defect")
	assert "duplicate-issue gate found this failure already fixed" in comment["body"]


def test_comment_existing_validation_report_ends_in_duplicate_route_marker() -> None:
	payload = base._validation_payload()
	control = {"decision": "comment_existing", "target_url": SAFE_ISSUE, "verdict": "duplicate", "confidence": "high", "reason": "same"}
	result, state, _ = _run(payload, base._validation_intake_state(), control, setup=base._prepare_validation_scope_support(payload))
	assert "issues_created" not in state
	base._assert_validation_route(result, state, "duplicate", issue="950", classification="workflow-defect")
	assert len(_posted(state, f"repos/{SELF_REPO}/issues/950/comments")) == 1


# --- create with a note -----------------------------------------------------------


def test_previous_fix_did_not_hold_note_is_appended() -> None:
	note = f"- **Previous fix did not hold:** https://github.com/{SELF_REPO}/pull/950"
	control = {"decision": "create_with_previous_fix", "target_url": f"https://github.com/{SELF_REPO}/pull/950", "note": note}
	result, state, _ = _run(_autofix_payload(), _autofix_state(), control)
	assert result.returncode == 0, result.stdout + result.stderr
	body = state["issues_created"][0]["body"]
	assert body.endswith("\n" + note + "\n")
	# The heal markers and the scope marker still parse with the note after them.
	assert base.heal.parse_heal_markers(body)["classification"] == "workflow-defect"
	assert body.count("ai:workflow-heal-scope:v1") == 1


# --- hold and replay ----------------------------------------------------------------


def test_hold_writes_signed_queue_comment_then_replay_creates_the_issue(monkeypatch) -> None:
	payload = _autofix_payload()
	result, state, calls = _run(payload, _autofix_state(), {"mode": "real_unavailable"})
	assert result.returncode == 0, result.stdout + result.stderr
	assert "issues_created" not in state
	key = calls[0]["candidates"][0]["key"]
	assert "first_held_at" not in calls[0]["candidates"][0]
	held = _posted(state, QUEUE_COMMENTS)
	assert len(held) == 1
	marker = gate.parse_held_marker(_last_line(held[0]["body"]), secret=SECRET)
	assert marker is not None and marker["creator"] == "heal_intake" and marker["key"] == key and marker["attempts"] == 1
	assert json.loads(marker["payload"]) == payload
	source = _posted(state, SOURCE_COMMENTS)
	assert len(source) == 1 and "held and replayed hourly for up to 6h" in source[0]["body"]
	assert f"WORKFLOW_HEAL dedup_gate creator=heal_intake fp={key} decision=hold outcome=held" in result.stdout
	assert "WORKFLOW_HEAL_QUEUE held_upsert outcome=posted" in result.stdout

	# The hourly replay: the gate has recovered and answers `create`.
	state = _autofix_state()
	state["comments"][QUEUE_COMMENTS] = [{"id": 5001, "user": {"login": "workflow-bot"}, "body": held[0]["body"]}]
	result, state, calls = _run(payload, state, {"decision": "create"}, replay=True, monkeypatch=monkeypatch)
	assert result.returncode == 0, result.stdout + result.stderr
	assert len(state["issues_created"]) == 1
	assert calls[0]["candidates"][0]["first_held_at"] == marker["first_held_at"]
	assert f"repos/{SELF_REPO}/issues/comments/5001" in state.get("comments_deleted", [])
	assert f"WORKFLOW_HEAL_QUEUE held_replay key={key} rc=0" in result.stdout and "outcome=deleted" in result.stdout


def test_replay_still_held_updates_attempts_and_keeps_the_comment(monkeypatch) -> None:
	payload = _autofix_payload()
	key = _fp_of(payload)
	first_held_at = _iso(datetime.now(timezone.utc) - timedelta(hours=1))
	state = _autofix_state()
	state["comments"][QUEUE_COMMENTS] = [_held_comment(5001, payload, key, first_held_at=first_held_at)]
	result, state, _ = _run(payload, state, {"mode": "real_unavailable"}, replay=True, monkeypatch=monkeypatch)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "issues_created" not in state
	assert not state.get("comments_deleted")
	edited = [c for c in state.get("comments_edited", []) if c["path"] == f"repos/{SELF_REPO}/issues/comments/5001"]
	assert len(edited) == 1
	marker = gate.parse_held_marker(_last_line(edited[0]["body"]), secret=SECRET)
	assert marker["attempts"] == 2 and marker["first_held_at"] == first_held_at
	# A replay that is held again posts no second `held` source comment.
	assert not _posted(state, SOURCE_COMMENTS)
	assert "outcome=kept" in result.stdout


def test_replay_without_a_queue_ticket_keeps_held_reports(monkeypatch) -> None:
	# Queue off or no ticket: nothing bounds the replays by the lease, so the
	# reports stay held for a later tick and no API call is made.
	payload = _autofix_payload()
	held = _held_comment(5001, payload, "c" * 64, first_held_at=_iso(datetime.now(timezone.utc) - timedelta(hours=1)))
	for extra in ({"HEAL_INTAKE_QUEUE_TICKET_EPOCH": None}, {"HEAL_INTAKE_QUEUE_ENABLED": "false"}):
		state = _autofix_state()
		state["comments"][QUEUE_COMMENTS] = [held]
		result, state, calls = _run(payload, state, {"decision": "create"}, extra_env=extra, replay=True, monkeypatch=monkeypatch)
		assert result.returncode == 0, result.stdout + result.stderr
		assert "WORKFLOW_HEAL_QUEUE held_replay outcome=deferred reason=no_queue_ticket" in result.stdout
		assert calls == []
		assert "issues_created" not in state
		assert not state.get("comments_deleted")


def test_replay_past_the_lease_budget_is_deferred(monkeypatch) -> None:
	payload = _autofix_payload()
	held = _held_comment(5001, payload, "d" * 64, first_held_at=_iso(datetime.now(timezone.utc) - timedelta(hours=1)))
	state = _autofix_state()
	state["comments"][QUEUE_COMMENTS] = [held]
	# A ticket taken 2 hours ago leaves no room for one more 83-minute replay in the 180-minute lease.
	epoch = str(int(time.time()) - 7200)
	result, state, calls = _run(payload, state, {"decision": "create"}, extra_env={"HEAL_INTAKE_QUEUE_TICKET_EPOCH": epoch}, replay=True, monkeypatch=monkeypatch)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "WORKFLOW_HEAL_QUEUE held_replay outcome=deferred reason=lease_budget entries_left=1" in result.stdout
	assert calls == []
	assert "issues_created" not in state
	assert not state.get("comments_deleted")


def test_hold_older_than_the_cap_creates_with_the_unavailable_note(monkeypatch) -> None:
	payload = _autofix_payload()
	key = _fp_of(payload)
	state = _autofix_state()
	state["comments"][QUEUE_COMMENTS] = [_held_comment(5001, payload, key, first_held_at=_iso(datetime.now(timezone.utc) - timedelta(hours=7)), attempts=6)]
	result, state, _ = _run(payload, state, {"mode": "real_unavailable"}, replay=True, monkeypatch=monkeypatch)
	assert result.returncode == 0, result.stdout + result.stderr
	assert len(state["issues_created"]) == 1
	assert state["issues_created"][0]["body"].endswith("\n- **Duplicate gate:** unavailable for 7h; opened unchecked.\n")
	assert f"WORKFLOW_HEAL dedup_gate creator=heal_intake fp={key} decision=create_hold_expired outcome=ok" in result.stdout
	assert f"repos/{SELF_REPO}/issues/comments/5001" in state.get("comments_deleted", [])


def test_hold_without_signing_secret_creates_with_zero_hour_note() -> None:
	result, state, _ = _run(_autofix_payload(), _autofix_state(), {"mode": "real_unavailable"}, extra_env={"AI_COMMENT_SIGNING_SECRET": None})
	assert result.returncode == 0, result.stdout + result.stderr
	assert state["issues_created"][0]["body"].endswith("\n- **Duplicate gate:** unavailable for 0h; opened unchecked.\n")
	assert "held_upsert outcome=failed reason=no_signing_secret" in result.stdout
	assert "decision=create outcome=hold_write_failed" in result.stdout
	assert not _posted(state, QUEUE_COMMENTS)


def test_validation_report_is_never_held() -> None:
	payload = base._validation_payload()
	result, state, _ = _run(payload, base._validation_intake_state(), {"mode": "real_unavailable"}, setup=base._prepare_validation_scope_support(payload))
	assert "decision=create outcome=hold_not_replayable" in result.stdout
	assert state["issues_created"][0]["body"].endswith("\n- **Duplicate gate:** unavailable for 0h; opened unchecked.\n")
	assert not _posted(state, QUEUE_COMMENTS)
	base._assert_validation_route(result, state, "opened", issue="901", classification="workflow-defect")


# --- switch off, gate absent, unusable output ---------------------------------------


def test_switch_off_create_is_byte_identical_to_gate_absent_and_runs_no_gate() -> None:
	absent, absent_state, absent_calls = _run(_autofix_payload(), _autofix_state(), {"decision": "hold"}, extra_env={"ISSUE_DEDUP_GATE_SCRIPT": "scripts/no_such_gate.py"})
	assert absent.returncode == 0, absent.stdout + absent.stderr
	assert "decision=create outcome=gate_absent" in absent.stdout
	assert absent_calls == []
	for switch in ("ISSUE_DEDUP_GATE_ENABLED", "ISSUE_DEDUP_GATE_HEAL_INTAKE_ENABLED"):
		off, off_state, off_calls = _run(_autofix_payload(), _autofix_state(), {"decision": "hold"}, extra_env={switch: "false"})
		assert off.returncode == 0, off.stdout + off.stderr
		assert off_calls == []
		assert "dedup_gate" not in off.stdout
		assert off_state["issues_created"] == absent_state["issues_created"]
		create_calls = [call for call in off_state["calls"] if call[:2] == ["issue", "create"]]
		assert len(create_calls) == 1
		# The create argv is identical too; only the per-run temp directory of
		# the --body-file path differs (its bytes are compared above).
		absent_create_calls = [call for call in absent_state["calls"] if call[:2] == ["issue", "create"]]
		assert _create_argv(create_calls) == _create_argv(absent_create_calls)
		assert not _posted(off_state, QUEUE_COMMENTS)


@pytest.mark.parametrize("control,outcome", [
	({"garbage": True}, "gate_output_invalid"),
	({"exit": 2}, "gate_failed_rc_2"),
	({"decision": "create_with_previous_fix", "target_url": f"https://github.com/{SELF_REPO}/pull/950", "note": "- **Injected:** <!-- x -->"}, "gate_output_invalid"),
	({"decision": "delete_everything"}, "gate_output_invalid"),
])
def test_unusable_gate_output_creates(control: dict, outcome: str) -> None:
	result, state, calls = _run(_autofix_payload(), _autofix_state(), control)
	assert result.returncode == 0, result.stdout + result.stderr
	assert len(calls) == 1
	assert len(state["issues_created"]) == 1
	assert "Duplicate gate" not in state["issues_created"][0]["body"]
	assert f"decision=create outcome={outcome}" in result.stdout
	assert "AI_ENGINE_FALLBACK_REFUSED" not in result.stdout + result.stderr
	# The intake never prints a line of the gate's own prefix.
	assert not [line for line in result.stdout.splitlines() if line.startswith("ISSUE_DEDUP_GATE") and "creator=heal_intake key=" not in line]


# --- held-list --------------------------------------------------------------------------


def test_held_list_ignores_markers_with_a_bad_signature() -> None:
	payload = {"source_kind": "autofix_failure"}
	good = _held_comment(11, payload, "a" * 64, first_held_at="2026-12-01T00:00:00Z")
	other_secret = _held_comment(12, payload, "b" * 64, first_held_at="2026-12-01T00:00:00Z", secret="another-secret")
	tampered = dict(good, id=13, body=good["body"].replace("attempts=1", "attempts=9"))
	not_last = dict(good, id=14, body=good["body"] + "\nmore text\n")
	# A valid marker copied into another account's comment is not trusted.
	foreign = dict(good, id=15, user={"login": "someone-else"})
	with tempfile.TemporaryDirectory(prefix="heal-held-list-") as tmp_name:
		tmp = Path(tmp_name)
		(tmp / "scripts").mkdir()
		for name in ("workflow_failure_heal_queue.sh", "issue_dedup_gate.py"):
			shutil.copy(SCRIPTS_DIR / name, tmp / "scripts" / name)
		(tmp / "bin").mkdir()
		(tmp / "bin" / "gh").write_text(base.MOCK_GH, encoding="utf-8")
		(tmp / "bin" / "gh").chmod(0o755)
		state_file = tmp / "state.json"
		state_file.write_text(json.dumps({"comments": {QUEUE_COMMENTS: [good, other_secret, tampered, not_last, foreign]}}), encoding="utf-8")
		env = {
			"PATH": f"{tmp / 'bin'}:/usr/bin:/bin",
			"HOME": str(tmp),
			"MOCK_GH_STATE": str(state_file),
			"GITHUB_REPOSITORY": SELF_REPO,
			"GITHUB_RUN_ID": "777",
			"HEAL_INTAKE_QUEUE_ISSUE": QUEUE_ISSUE,
			"AI_COMMENT_SIGNING_SECRET": SECRET,
			"PYTHONDONTWRITEBYTECODE": "1",
		}
		out = tmp / "held.json"
		result = subprocess.run(["bash", "scripts/workflow_failure_heal_queue.sh", "held-list", "--out", str(out)], cwd=tmp, env=env,
			capture_output=True, text=True, check=False)
		assert result.returncode == 0, result.stdout + result.stderr
		entries = json.loads(out.read_text(encoding="utf-8"))
		assert [entry["comment_id"] for entry in entries] == [11]
		assert entries[0]["key"] == "a" * 64 and json.loads(entries[0]["payload"]) == payload
		assert f"WORKFLOW_HEAL_QUEUE held_list outcome=ok entries=1 rejected=4 issue={QUEUE_ISSUE}" in result.stdout
		after = json.loads(state_file.read_text(encoding="utf-8"))
		assert not after.get("comments_deleted")
		assert (out.stat().st_mode & 0o777) == 0o600
		# Without the secret nothing verifies, and nothing is held.
		env.pop("AI_COMMENT_SIGNING_SECRET")
		result = subprocess.run(["bash", "scripts/workflow_failure_heal_queue.sh", "held-list", "--out", str(out)], cwd=tmp, env=env,
			capture_output=True, text=True, check=False)
		assert json.loads(out.read_text(encoding="utf-8")) == []


# --- held-replay: temporary skips versus final decisions ----------------------------

FAKE_INTAKE = "#!/usr/bin/env bash\nprintf '%s\\n' \"${FAKE_INTAKE_OUTPUT}\"\nexit \"${FAKE_INTAKE_RC:-0}\"\n"
PROVENANCE_PREFIX = f"WORKFLOW_HEAL skip reason=provenance_rejected source={SELF_REPO} kind=autofix_failure issue=4174 detail="
RUN_REJECTED_PREFIX = f"WORKFLOW_HEAL provenance_rejected source={SELF_REPO} kind=autofix_failure issue=4174 run_id=500 reason="


@pytest.mark.parametrize("intake_lines,outcome", [
	# GitHub read failures of the provenance verifier are temporary: keep the report.
	([PROVENANCE_PREFIX + "identity_unavailable"], "kept_transient_skip"),
	([PROVENANCE_PREFIX + "comments_unavailable"], "kept_transient_skip"),
	([PROVENANCE_PREFIX + "current_run_rejected:run_lookup_failed"], "kept_transient_skip"),
	([PROVENANCE_PREFIX + "verifier_error"], "kept_transient_skip"),
	([RUN_REJECTED_PREFIX + "run_lookup_failed", PROVENANCE_PREFIX + "no_verified_runs"], "kept_transient_skip"),
	(["WORKFLOW_HEAL skip reason=budget_exhausted detail=daily_cap fp=x source=y"], "kept_transient_skip"),
	# Permanent rejections are final decisions: the held comment is deleted.
	([RUN_REJECTED_PREFIX + "not_failed", PROVENANCE_PREFIX + "no_verified_runs"], "deleted"),
	([PROVENANCE_PREFIX + "current_run_rejected:not_failed"], "deleted"),
	([PROVENANCE_PREFIX + "current_run_no_failed_job"], "deleted"),
])
def test_held_replay_keeps_temporary_skips_and_deletes_final_rejections(intake_lines: list[str], outcome: str) -> None:
	key = "e" * 64
	held = _held_comment(21, {"source_kind": "autofix_failure"}, key, first_held_at=_iso(datetime.now(timezone.utc) - timedelta(hours=1)))
	with tempfile.TemporaryDirectory(prefix="heal-held-replay-") as tmp_name:
		tmp = Path(tmp_name)
		(tmp / "scripts").mkdir()
		for name in ("workflow_failure_heal_queue.sh", "issue_dedup_gate.py"):
			shutil.copy(SCRIPTS_DIR / name, tmp / "scripts" / name)
		# held-replay runs the intake beside the queue script; this one only prints the given log lines.
		(tmp / "scripts" / "workflow_failure_heal_intake.sh").write_text(FAKE_INTAKE, encoding="utf-8")
		(tmp / "bin").mkdir()
		(tmp / "bin" / "gh").write_text(base.MOCK_GH, encoding="utf-8")
		(tmp / "bin" / "gh").chmod(0o755)
		state_file = tmp / "state.json"
		state_file.write_text(json.dumps({"comments": {QUEUE_COMMENTS: [held]}}), encoding="utf-8")
		env = {
			"PATH": f"{tmp / 'bin'}:/usr/bin:/bin",
			"HOME": str(tmp),
			"RUNNER_TEMP": str(tmp),
			"MOCK_GH_STATE": str(state_file),
			"GITHUB_REPOSITORY": SELF_REPO,
			"GITHUB_RUN_ID": "777",
			"HEAL_INTAKE_QUEUE_ISSUE": QUEUE_ISSUE,
			"HEAL_INTAKE_QUEUE_TICKET_EPOCH": str(int(time.time())),
			"AI_COMMENT_SIGNING_SECRET": SECRET,
			"FAKE_INTAKE_OUTPUT": "\n".join(intake_lines),
			"PYTHONDONTWRITEBYTECODE": "1",
		}
		result = subprocess.run(["bash", "scripts/workflow_failure_heal_queue.sh", "held-replay"], cwd=tmp, env=env,
			capture_output=True, text=True, check=False)
		assert result.returncode == 0, result.stdout + result.stderr
		assert f"WORKFLOW_HEAL_QUEUE held_replay key={key} rc=0 " in result.stdout
		assert f"outcome={outcome} issue={QUEUE_ISSUE}" in result.stdout
		deleted = json.loads(state_file.read_text(encoding="utf-8")).get("comments_deleted", [])
		assert deleted == ([f"repos/{SELF_REPO}/issues/comments/21"] if outcome == "deleted" else [])


# --- review fixes: failed occurrence creates, no hold with the queue off ----------


def test_comment_existing_with_a_failed_occurrence_post_creates() -> None:
	control = {"decision": "comment_existing", "target_url": SAFE_ISSUE, "verdict": "duplicate", "confidence": "high", "reason": "same"}
	result, state, _ = _run(_autofix_payload(), _autofix_state(comment_post_fail=True), control)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "decision=create outcome=occurrence_failed" in result.stdout
	assert len(state["issues_created"]) == 1


def test_hold_with_the_report_queue_off_creates_with_zero_hour_note() -> None:
	result, state, _ = _run(_autofix_payload(), _autofix_state(), {"mode": "real_unavailable"}, extra_env={"HEAL_INTAKE_QUEUE_ENABLED": "false"})
	assert result.returncode == 0, result.stdout + result.stderr
	assert "decision=create outcome=hold_not_replayable target=none reason=queue_disabled" in result.stdout
	assert state["issues_created"][0]["body"].endswith("\n- **Duplicate gate:** unavailable for 0h; opened unchecked.\n")
	assert not _posted(state, QUEUE_COMMENTS)


# --- run-id search: open issues of any label that name the failed run (#10928) ---


def _search_hit(number: int, title: str, body: str = "", *, state: str = "open", pull_request: bool = False) -> dict:
	"""A search/issues item as the intake's --jq projection shapes it (the stub applies no projection)."""
	return {"number": number, "title": title, "state": state, "state_reason": None, "created_at": "2026-12-08T04:50:00Z",
		"closed_at": None, "body": body, "pull_request": pull_request}


def _heal_entry(number: int, created_at: str, *, title: str | None = None, state: str = "open") -> dict:
	return {"number": number, "title": title or f"Workflow heal: issue {number}", "state": state,
		"state_reason": "completed" if state == "closed" else None, "body": "", "created_at": created_at,
		"closed_at": "2026-12-01T00:00:00Z" if state == "closed" else None, "html_url": f"https://github.com/{SELF_REPO}/issues/{number}", "pull_request": False}


def _existing(calls: list[dict]) -> list[dict]:
	assert len(calls) == 1, calls
	return calls[0]["candidates"][0]["existing_issues"]


def _run_id_query(run_id: str) -> str:
	return f'repo:{SELF_REPO} in:title,body is:issue is:open "{run_id}"'


def test_run_id_search_adds_open_non_heal_issue_first() -> None:
	hit = _search_hit(910, "Release gate run 500 failed: missing Claude credential", "See https://github.com/x/y/actions/runs/500")
	state = _autofix_state(heal_issues=[_heal_entry(901, "2026-12-01T00:00:00Z")], run_id_search={SELF_REPO: [hit]})
	result, state, calls = _run(_autofix_payload(), state, {"decision": "create"})
	assert result.returncode == 0, result.stdout + result.stderr
	existing = _existing(calls)
	assert [entry["number"] for entry in existing] == [910, 901]
	assert existing[0] == {"number": 910, "title": hit["title"], "state": "open", "state_reason": None, "created_at": hit["created_at"],
		"closed_at": None, "pull_request": False, "source": "run_id_search"}
	assert "source" not in existing[1] and "body" not in existing[0]
	assert [query for query in state["searches"] if " is:open " in query] == [_run_id_query("500")]
	assert "WORKFLOW_HEAL dedup_gate_run_id_search outcome=added runs=1 matches=1" in result.stdout


def test_run_id_search_failure_leaves_candidate_unchanged() -> None:
	heal_issues = [_heal_entry(901, "2026-12-01T00:00:00Z"), _heal_entry(902, "2026-12-02T00:00:00Z")]
	baseline, _, baseline_calls = _run(_autofix_payload(), _autofix_state(heal_issues=heal_issues), {"decision": "create"})
	assert baseline.returncode == 0, baseline.stdout + baseline.stderr
	assert "WORKFLOW_HEAL dedup_gate_run_id_search outcome=none runs=1 matches=0" in baseline.stdout
	hit = _search_hit(910, "run 500 failed")
	state = _autofix_state(heal_issues=heal_issues, run_id_search={SELF_REPO: [hit]}, run_id_search_fail=True)
	result, state, calls = _run(_autofix_payload(), state, {"decision": "create"})
	assert result.returncode == 0, result.stdout + result.stderr
	assert _existing(calls) == _existing(baseline_calls)
	assert [entry["number"] for entry in _existing(calls)] == [902, 901]
	assert "WORKFLOW_HEAL dedup_gate_run_id_search outcome=failed run=500" in result.stdout
	assert "WORKFLOW_HEAL dedup_gate_run_id_search outcome=failed runs=1 matches=0" in result.stdout
	# The gate still ran and its decision was used.
	assert len(state["issues_created"]) == 1
	assert "decision=create outcome=ok" in result.stdout


def test_run_id_search_respects_candidate_byte_cap() -> None:
	heal_issues = [_heal_entry(1000 + index, f"2026-11-{index + 1:02d}T00:00:00Z", title="Workflow heal: " + "x" * 900, state="closed")
		for index in range(28)]
	hits = [_search_hit(2000 + index, f"Run 500 failed again ({index}) " + "y" * 150) for index in range(10)]
	state = _autofix_state(heal_issues=heal_issues, run_id_search={SELF_REPO: hits})
	result, state, calls = _run(_autofix_payload(), state, {"decision": "create"})
	assert result.returncode == 0, result.stdout + result.stderr
	candidate = calls[0]["candidates"][0]
	assert len(json.dumps(candidate, ensure_ascii=False).encode("utf-8")) <= 30000
	numbers = [entry["number"] for entry in candidate["existing_issues"]]
	assert numbers[:10] == [2000 + index for index in range(10)]
	kept_heal = numbers[10:]
	# Some heal issues were dropped, and the ones dropped are the oldest.
	assert 0 < len(kept_heal) < 28
	assert kept_heal == [1027 - index for index in range(len(kept_heal))]
	assert "WORKFLOW_HEAL dedup_gate_run_id_search outcome=added runs=1 matches=10" in result.stdout


def test_run_id_search_drops_comment_only_and_source_issue_matches() -> None:
	hits = [
		_search_hit(911, "Unrelated title", "The run id only appears in a comment."),
		_search_hit(4174, "Review of run 500"),
		_search_hit(912, "Closed report for run 500", state="closed"),
		_search_hit(913, "Run 15001 failed", "id 5000 and 1500"),
		_search_hit(914, "PR for run 500", pull_request=True),
		_search_hit(915, "Gate failure", "Failed run_id=500."),
		_search_hit(915, "Gate failure (repeat)", "run 500"),
	]
	state = _autofix_state(heal_issues=[_heal_entry(915, "2026-12-01T00:00:00Z")], run_id_search={SELF_REPO: hits})
	result, state, calls = _run(_autofix_payload(), state, {"decision": "create"})
	assert result.returncode == 0, result.stdout + result.stderr
	existing = _existing(calls)
	# #915 is both a match and a heal issue: listed once, as the match.
	assert [(entry["number"], entry.get("source")) for entry in existing] == [(915, "run_id_search")]
	assert existing[0]["title"] == "Gate failure"
	assert "WORKFLOW_HEAL dedup_gate_run_id_search outcome=added runs=1 matches=1" in result.stdout


RELEASE_WORKFLOW_TREE = {
	".github/workflows/test-and-mark-stable.yml": "name: Test & Mark Stable Release\non: workflow_dispatch\njobs: {}\n",
	".github/workflows/promote-main-to-stable.yml": "name: Promote main to stable\non: workflow_dispatch\njobs: {}\n",
}


def _release_origin(root: Path) -> tuple[Callable[[Path, Path], None], str]:
	"""A source repository holding the release workflows, so the heal scope resolves at its SHA."""
	origin = root / "origin"
	origin.mkdir(parents=True)
	def git(cwd: Path, *args: str) -> str:
		return subprocess.run(["git", *args], cwd=cwd, check=True, stdout=subprocess.PIPE, text=True).stdout.strip()
	git(origin, "init", "-q", "-b", "main")
	git(origin, "config", "user.name", "test")
	git(origin, "config", "user.email", "test@example.invalid")
	for path, text in RELEASE_WORKFLOW_TREE.items():
		(origin / path).parent.mkdir(parents=True, exist_ok=True)
		(origin / path).write_text(text, encoding="utf-8")
	git(origin, "add", "-A")
	git(origin, "commit", "-qm", "release workflows")
	sha = git(origin, "rev-parse", "HEAD")

	def setup(tmp: Path, work: Path) -> None:
		git(work, "init", "-q", "-b", "main")
		git(work, "remote", "add", "origin", str(origin))
		git(work, "fetch", "-q", "origin")
	return setup, sha


def _release_run_payload(run_id: int, name: str, sha: str) -> dict:
	return base.heal.build_workflow_run_payload(
		repo=SELF_REPO,
		workflow_run={"id": run_id, "name": name, "conclusion": "failure", "head_sha": sha, "head_branch": "main",
			"html_url": f"https://github.com/{SELF_REPO}/actions/runs/{run_id}", "display_title": name},
	)


def _release_run_detail(run_id: int, path: str, sha: str) -> dict:
	return {"id": run_id, "repository": {"full_name": SELF_REPO}, "head_repository": {"full_name": SELF_REPO}, "head_sha": sha,
		"html_url": f"https://github.com/{SELF_REPO}/actions/runs/{run_id}", "name": "run", "status": "completed", "conclusion": "failure",
		"path": path, "pull_requests": [], "created_at": "2026-12-08T04:00:00Z", "updated_at": "2026-12-08T04:40:00Z"}


def test_run_id_search_replay_47966939488_lists_10910(tmp_path: Path) -> None:
	# 2026-12-08: #10910 (ai:engine-claude) named gate run 47966939488 but was
	# not in the candidate, so the intake filed #10922 and #10923 for the run.
	run_id = "47966939488"
	setup, sha = _release_origin(tmp_path)
	gate_log = "2026-12-08T04:41:12.7531832Z ##[error]Claude credential missing: CLAUDE_CODE_OAUTH_TOKEN is empty\n"
	issue_10910 = _search_hit(10910, "Stable gate fails: Claude credential missing",
		f"Gate run https://github.com/{SELF_REPO}/actions/runs/{run_id} failed in e2e-smoke-test.")
	state = base._intake_state(
		jobs={run_id: [{"id": 9001, "name": "e2e-smoke-test", "workflow_name": "Test & Mark Stable Release", "conclusion": "failure",
			"steps": [{"name": "Phase 4b: Verify editor restored canary (pytest + retry)", "conclusion": "failure"}]}]},
		job_logs={"9001": gate_log},
		run_details={run_id: _release_run_detail(int(run_id), ".github/workflows/test-and-mark-stable.yml", sha)},
		run_id_search={SELF_REPO: [issue_10910]},
	)
	result, state, calls = _run(_release_run_payload(int(run_id), "Test & Mark Stable Release", sha), state, {"decision": "create"}, setup=setup)
	assert result.returncode == 0, result.stdout + result.stderr
	assert 10910 in [entry["number"] for entry in _existing(calls)]
	assert _existing(calls)[0]["source"] == "run_id_search"
	assert _run_id_query(run_id) in state["searches"]
	assert "WORKFLOW_HEAL dedup_gate_run_id_search outcome=added runs=1 matches=1" in result.stdout


def test_run_id_search_adds_linked_release_gate_run(tmp_path: Path) -> None:
	gate_run = 640
	setup, sha = _release_origin(tmp_path)
	parent_log = (
		"2026-12-08T04:00:00.000Z ##[group]Run promote cycle\n"
		f"2026-12-08T04:00:01.000Z Watching run https://github.com/{SELF_REPO}/actions/runs/{gate_run}\n"
		f"2026-12-08T04:00:02.000Z ::error::Release gate failed (watched runs: https://github.com/{SELF_REPO}/actions/runs/{gate_run})\n"
		"2026-12-08T04:00:03.000Z ##[error]Process completed with exit code 1.\n"
	)
	state = base._intake_state(
		run_details={"500": _release_run_detail(500, ".github/workflows/promote-main-to-stable.yml", sha),
			str(gate_run): _release_run_detail(gate_run, ".github/workflows/test-and-mark-stable.yml@refs/heads/main", sha)},
		jobs={"500": [{"id": 9001, "name": "cycle", "workflow_name": "Promote main to stable", "conclusion": "failure",
				"steps": [{"name": "Run the promote cycle", "conclusion": "failure"}]}],
			str(gate_run): [{"id": 7700, "name": "e2e-smoke-test", "status": "completed", "conclusion": "failure",
				"steps": [{"name": "Phase 4b", "status": "completed", "conclusion": "failure",
					"started_at": "2026-12-08T04:01:00Z", "completed_at": "2026-12-08T04:30:00Z"}]}]},
		job_logs={"9001": parent_log, "7700": "2026-12-08T04:01:10.0000000Z boom\n"},
		run_id_search={SELF_REPO: [_search_hit(10910, f"Stable gate run {gate_run} failed")]},
	)
	result, state, calls = _run(_release_run_payload(500, "Promote main to stable", sha), state, {"decision": "create"}, setup=setup)
	assert result.returncode == 0, result.stdout + result.stderr
	assert [query for query in state["searches"] if " is:open " in query] == [_run_id_query("500"), _run_id_query(str(gate_run))]
	assert [(entry["number"], entry.get("source")) for entry in _existing(calls)][:1] == [(10910, "run_id_search")]
	assert "WORKFLOW_HEAL dedup_gate_run_id_search outcome=added runs=2 matches=1" in result.stdout


# --- repeat on an inconclusive heal issue: one ERROR alert (#11705) -------------

REPEAT_ALERT_LINE = base.heal.REPEAT_ALERT_MARKER_LINE
TARGET_COMMENTS = f"repos/{SELF_REPO}/issues/950/comments"
GATE_DUPLICATE = {"decision": "comment_existing", "target_url": SAFE_ISSUE, "verdict": "duplicate", "confidence": "high", "reason": "same"}


def _target_heal_issue(classification: str = "inconclusive") -> dict:
	body = f"<!-- workflow-failure-heal:source={SELF_REPO}#4100 -->\n"
	if classification:
		body += f"- **Classification:** `{classification}`\n"
	body += "\n---\n"
	return {"number": 950, "title": "Workflow heal: review snapshot too large", "state": "open", "state_reason": None, "body": body,
		"created_at": "2026-12-22T00:00:00Z", "closed_at": None, "html_url": SAFE_ISSUE, "pull_request": False}


def _run_capturing_tg(state: dict, control: dict) -> tuple[subprocess.CompletedProcess[str], dict, list[str]]:
	with tempfile.TemporaryDirectory(prefix="heal-dedup-tg-") as tg_name:
		calls_file = Path(tg_name) / "calls.txt"

		def setup(tmp: Path, work: Path) -> None:
			base._prepare_scope_support(tmp, work)
			(work / "scripts" / "tg_helpers.sh").write_text(
				f'tg_send_msg() {{ printf \'%s|%s\\n\' "${{2:-}}" "$1" | tr "\\n" " " >> {str(calls_file)!r}; echo >> {str(calls_file)!r}; printf 4242; }}\n',
				encoding="utf-8")
		result, state_after, _ = _run(_autofix_payload(), state, control, setup=setup)
		calls = [line for line in calls_file.read_text(encoding="utf-8").splitlines() if line.strip()] if calls_file.exists() else []
		return result, state_after, calls


def _repeat_errors(calls: list[str]) -> list[str]:
	return [line for line in calls if line.startswith("ERROR|") and "(inconclusive) was reported again" in line]


def _gate_debug(calls: list[str]) -> list[str]:
	return [line.split("|", 1)[0] for line in calls if "duplicate-issue gate; recorded as another occurrence" in line]


def test_comment_existing_on_inconclusive_heal_issue_sends_one_error() -> None:
	result, state, calls = _run_capturing_tg(_autofix_state(heal_issues=[_target_heal_issue()]), GATE_DUPLICATE)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "issues_created" not in state
	errors = _repeat_errors(calls)
	assert len(errors) == 1, calls
	assert f"Heal issue: {SAFE_ISSUE}" in errors[0] and f"Affected: {SELF_REPO}#4100, {SELF_REPO}#4174" in errors[0]
	assert _gate_debug(calls) == []
	assert f"repeat_inconclusive_alert issue=950 repo={SELF_REPO} level=ERROR marker=recorded delivered=true" in result.stdout
	occurrence = _posted(state, TARGET_COMMENTS)
	assert len(occurrence) == 1
	lines = [line for line in occurrence[0]["body"].splitlines() if line.strip()]
	assert lines[-2] == REPEAT_ALERT_LINE and gate.parse_occurrence_marker(lines[-1])["creator"] == "heal_intake"
	assert base.heal.repeat_alert_recorded([{"user": {"login": "workflow-bot"}, "body": occurrence[0]["body"]}], "workflow-bot") is True

	# The next gate match on the same heal issue (another run): DEBUG only, no second marker.
	state = _autofix_state(heal_issues=[_target_heal_issue()])
	state["comments"][TARGET_COMMENTS] = [{"id": 6001, "user": {"login": "workflow-bot"}, "body": occurrence[0]["body"].replace("run=777", "run=700")}]
	result, state, calls = _run_capturing_tg(state, GATE_DUPLICATE)
	assert result.returncode == 0, result.stdout + result.stderr
	assert _repeat_errors(calls) == [] and _gate_debug(calls) == ["DEBUG"]
	assert "level=DEBUG reason=already_sent" in result.stdout
	assert REPEAT_ALERT_LINE not in _posted(state, TARGET_COMMENTS)[0]["body"]

	# The same marker in another account's comment does not count.
	state = _autofix_state(heal_issues=[_target_heal_issue()])
	state["comments"][TARGET_COMMENTS] = [{"id": 6001, "user": {"login": "mallory"}, "body": occurrence[0]["body"].replace("run=777", "run=700")}]
	result, state, calls = _run_capturing_tg(state, GATE_DUPLICATE)
	assert len(_repeat_errors(calls)) == 1


def test_comment_existing_on_diagnosed_or_non_heal_target_stays_debug() -> None:
	for heal_issues in ([_target_heal_issue("workflow-defect")], [_target_heal_issue("")], []):
		result, state, calls = _run_capturing_tg(_autofix_state(heal_issues=heal_issues), GATE_DUPLICATE)
		assert result.returncode == 0, result.stdout + result.stderr
		assert _repeat_errors(calls) == [] and _gate_debug(calls) == ["DEBUG"]
		assert "level=DEBUG reason=not_inconclusive" in result.stdout
		assert REPEAT_ALERT_LINE not in _posted(state, TARGET_COMMENTS)[0]["body"]


def test_comment_existing_with_unreadable_marker_still_alerts() -> None:
	# The target's comments cannot be read, so a recorded marker cannot be seen: fail open.
	stamped = f"Earlier.\n\n{REPEAT_ALERT_LINE}\n<!-- issue-dedup-gate:occurrence:v1 creator=heal_intake key={'b' * 64} run=700 -->\n"
	state = _autofix_state(heal_issues=[_target_heal_issue()], comment_read_fail_paths=[TARGET_COMMENTS])
	state["comments"][TARGET_COMMENTS] = [{"id": 6001, "user": {"login": "workflow-bot"}, "body": stamped}]
	result, state, calls = _run_capturing_tg(state, GATE_DUPLICATE)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "decision=comment_existing" in result.stdout, result.stdout
	assert len(_repeat_errors(calls)) == 1, calls
	assert "level=ERROR marker=unreadable" in result.stdout
	# The marker is still written, so the next repeat can read it.
	assert REPEAT_ALERT_LINE in _posted(state, TARGET_COMMENTS)[0]["body"]


def test_comment_existing_rerun_of_the_same_run_sends_no_error() -> None:
	first, state, _ = _run_capturing_tg(_autofix_state(heal_issues=[_target_heal_issue()]), GATE_DUPLICATE)
	assert first.returncode == 0, first.stdout + first.stderr
	body = _posted(state, TARGET_COMMENTS)[0]["body"]
	state = _autofix_state(heal_issues=[_target_heal_issue()])
	state["comments"][TARGET_COMMENTS] = [{"id": 6001, "user": {"login": "workflow-bot"}, "body": body}]
	result, state, calls = _run_capturing_tg(state, GATE_DUPLICATE)
	assert "dedup_gate_occurrence outcome=already_posted" in result.stdout
	assert _repeat_errors(calls) == [] and _gate_debug(calls) == ["DEBUG"]
	assert f"repeat_inconclusive_alert issue=950 repo={SELF_REPO} level=DEBUG reason=same_run" in result.stdout
