#!/usr/bin/env python3
"""The review sweep must not re-review a head that already has a verdict and
only waits to merge (issue #9991, re-issued as #10243).

On 2026-11-23 PR #9984 (a 2-line chore, head unchanged since 03:05) got 12
dispatched review runs between 04:37 and 10:31: each run enabled auto-merge
and ended, and the PR never merged because a required check was missing for
that head (#9939). The sweep dispatched it again every 30 minutes.

These tests run the sweep step's shell as extracted from the shipped workflow
against a fake `gh` (and a fake `curl` for Telegram), with the trusted support
scripts staged where the workflow sources them.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SWEEP_WF = REPO_ROOT / ".github" / "workflows" / "review_autofix_sweep.yml"
SCRIPTS = REPO_ROOT / "scripts"
STEP_MARKER = "- name: Enumerate open PRs and dispatch internal-review.yml"
RUN_HEADER = "        run: |\n"
RUN_INDENT = " " * 10
BLOCK_END_RE = re.compile(r"^(?: {0,9}#| {0,6}- | {0,8}[A-Za-z_][\w-]*:(?:\s|$))")
ALERT_CTX = "ai-review/verdict-wait-alert"

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required")

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
root = Path(os.environ["FAKE_GH_DIR"])
args = sys.argv[1:]
with open(root / "calls.log", "a") as log:
	log.write(json.dumps(args) + "\n")
def fixture(name, default):
	path = root / name
	return json.loads(path.read_text()) if path.exists() else default
def out(value):
	sys.stdout.write(value if isinstance(value, str) else json.dumps(value))
	sys.exit(0)
if args[:2] == ["workflow", "run"]:
	with open(root / "dispatches.log", "a") as log:
		log.write(" ".join(args) + "\n")
	sys.exit(0)
if args[:1] != ["api"]:
	sys.exit(1)
if args[1:2] == ["graphql"]:
	if (root / "graphql_fails").exists():
		sys.exit(1)
	nodes = []
	for pr in fixture("pulls.json", []):
		meta = fixture("meta.json", {}).get(str(pr["number"]), {})
		status = {}
		if meta.get("gate"):
			status["context"] = {"state": meta["gate"], "createdAt": meta.get("gate_at", "2026-11-01T00:00:00Z")}
		else:
			status["context"] = None
		if meta.get("judge"):
			status["judgeMergePending"] = {"state": meta["judge"], "createdAt": meta.get("judge_at", "2026-11-01T00:00:00Z"),
				"description": meta.get("judge_desc")}
		if meta.get("alerted"):
			status["verdictWaitAlert"] = {"state": "SUCCESS"}
		node = {"number": pr["number"], "headRefOid": pr["head"]["sha"],
			"mergeable": meta.get("mergeable", "MERGEABLE"),
			"autoMergeRequest": ({"enabledAt": meta["auto_at"]} if meta.get("auto_at") else None),
			"commits": {"nodes": [{"commit": {"oid": pr["head"]["sha"], "committedDate": "2026-11-01T00:00:00Z", "status": status}}]}}
		nodes.append(node)
	out({"data": {"repository": {"pullRequests": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}}})
endpoint = next((a for a in args[1:] if a.startswith("repos/")), "")
if "-X" in args and args[args.index("-X") + 1] == "POST" and "/statuses/" in endpoint:
	with open(root / "statuses.log", "a") as log:
		log.write(json.dumps(args) + "\n")
	if (root / "status_post_fails").exists():
		sys.exit(1)
	out({})
if "--jq" in args and args[args.index("--jq") + 1] == ".default_branch":
	out("main\n")
# Issue #10712: the round-cap listing (event=workflow_dispatch) and the
# active-run snapshot (status=<s>) of internal-review.yml, the repair run's
# attempt-scoped jobs and its check-run annotations.
if endpoint.endswith("/actions/workflows/internal-review.yml/runs"):
	review_runs = fixture("review_runs.json", [])
	if "event=workflow_dispatch" in args:
		out({"total_count": len(review_runs), "workflow_runs": review_runs})
	wanted = next((a.split("=", 1)[1] for a in args if a.startswith("status=")), "")
	out({"total_count": 0, "workflow_runs": [r for r in review_runs if r.get("status") == wanted]})
if "/actions/runs/" in endpoint and "/attempts/" in endpoint and endpoint.endswith("/jobs"):
	key = endpoint.split("/actions/runs/", 1)[1][:-len("/jobs")].replace("/attempts/", "/")
	jobs = fixture("jobs.json", {}).get(key)
	if jobs is None:
		sys.exit(1)
	out(jobs)
if "/check-runs/" in endpoint and endpoint.endswith("/annotations"):
	out(fixture("annotations.json", {}).get(endpoint.split("/check-runs/", 1)[1].split("/", 1)[0], []))
if endpoint.endswith("/pulls"):
	out(fixture("pulls.json", []))
if "/rules/branches/" in endpoint:
	out([{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "ci/final"}]}}])
if endpoint.endswith("/status?per_page=100"):
	out({"statuses": []})
if "/check-runs" in endpoint:
	out([{"check_runs": []}])
if "/git/matching-refs/" in endpoint:
	out([{"ref": "refs/merge-lease/main", "object": {"sha": "c" * 40}}])
if "/git/commits/" in endpoint:
	record = (root / "lease_record.txt").read_text() if (root / "lease_record.txt").exists() else (
		"merge-lease v1\nstate=held\nbase=main\npr=77\nhead=" + "b" * 40 + "\nexpires=9999999999\nupdated=1\npaths:\nx.py")
	out({"tree": {"sha": "f" * 40}, "message": record})
# Issue #11342: the verdict-wait alert's holder PR read (pulls/<n>).
if "/pulls/" in endpoint and endpoint.rsplit("/", 1)[1].isdigit():
	holder = fixture("holder_pulls.json", {}).get(endpoint.rsplit("/", 1)[1])
	if holder is None:
		sys.exit(1)
	out(holder)
if endpoint.endswith("/actions/artifacts"):
	out("[]")
if "/actions/workflows/ci.yml/runs?head_sha=" in endpoint:
	sha = endpoint.split("head_sha=", 1)[1].split("&", 1)[0]
	out(fixture("final_ci.json", {}).get(sha, {"workflow_runs": []}))
if "/actions/workflows/" in endpoint or "/actions/runs" in endpoint:
	out({"total_count": 0, "workflow_runs": []})
sys.stderr.write("unexpected gh call: " + " ".join(args) + "\n")
sys.exit(1)
'''

FAKE_CURL = r'''#!/usr/bin/env bash
printf '%s\n' "$*" >> "${FAKE_GH_DIR}/telegram.log"
if [ -f "${FAKE_GH_DIR}/telegram_fails" ]; then
	printf '%s' '{"ok":false,"description":"Bad Request"}'
	exit 0
fi
printf '%s' '{"ok":true,"result":{"message_id":42}}'
'''


def _extract_step_script() -> str:
	text = SWEEP_WF.read_text(encoding="utf-8")
	start = text.find(STEP_MARKER)
	assert start != -1, "could not locate the sweep step"
	run_at = text.find(RUN_HEADER, start)
	assert run_at != -1
	lines: list[str] = []
	for line in text[run_at + len(RUN_HEADER):].splitlines():
		if line.startswith(RUN_INDENT):
			lines.append(line[len(RUN_INDENT):])
		elif line.strip() == "":
			lines.append("")
		else:
			assert BLOCK_END_RE.match(line), f"run body ended on an unexpected line: {line!r}"
			break
	return "\n".join(lines).rstrip("\n") + "\n"


def _sha(n: int) -> str:
	return f"{n:040x}"


def _pr(number: int, labels: tuple[str, ...] = ()) -> dict:
	return {
		"number": number, "draft": False, "title": f"PR {number}", "body": "",
		"created_at": "2026-11-20T00:00:00Z", "user": {"login": "someone"},
		"head": {"ref": f"feature/{number}", "sha": _sha(number)}, "base": {"ref": "main"},
		"labels": [{"name": name} for name in labels],
	}


def _iso(hours_ago: float) -> str:
	return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours_ago * 3600))


def _run(tmp_path: Path, prs: list[dict], meta: dict[int, dict] | None = None, *, flags: tuple[str, ...] = (),
		final_ci: dict | None = None, env: dict[str, str] | None = None, review_runs: list[dict] | None = None,
		jobs: dict | None = None, annotations: dict | None = None, holder_pulls: dict | None = None,
		lease_record: str | None = None) -> subprocess.CompletedProcess:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	for name, body in (("gh", FAKE_GH), ("curl", FAKE_CURL)):
		path = bin_dir / name
		path.write_text(body, encoding="utf-8")
		path.chmod(0o755)
	(tmp_path / "pulls.json").write_text(json.dumps(prs), encoding="utf-8")
	(tmp_path / "meta.json").write_text(json.dumps({str(k): v for k, v in (meta or {}).items()}), encoding="utf-8")
	(tmp_path / "final_ci.json").write_text(json.dumps(final_ci or {}), encoding="utf-8")
	(tmp_path / "review_runs.json").write_text(json.dumps(review_runs or []), encoding="utf-8")
	(tmp_path / "jobs.json").write_text(json.dumps(jobs or {}), encoding="utf-8")
	(tmp_path / "annotations.json").write_text(json.dumps(annotations or {}), encoding="utf-8")
	(tmp_path / "holder_pulls.json").write_text(json.dumps(holder_pulls or {}), encoding="utf-8")
	(tmp_path / "lease_record.txt").unlink(missing_ok=True)
	if lease_record is not None:
		(tmp_path / "lease_record.txt").write_text(lease_record, encoding="utf-8")
	for name in ("graphql_fails", "telegram_fails", "status_post_fails"):
		(tmp_path / name).unlink(missing_ok=True)
	for flag in flags:
		(tmp_path / flag).write_text("", encoding="utf-8")
	support = tmp_path / ".ci-rerun-support"
	if not support.exists():
		support.mkdir()
		(support / "scripts").symlink_to(SCRIPTS)
		(tmp_path / "scripts").symlink_to(SCRIPTS)
	full_env = {
		"PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_GH_DIR": str(tmp_path), "RUNNER_TEMP": str(tmp_path),
		"TMPDIR": str(tmp_path), "REPOSITORY": "o/r", "GH_TOKEN": "x", "READ_TOKEN": "x", "HEAD_REF_FILTER": "",
		"DRY_RUN": "false", "ALLOW_WORKFLOW_EDITS": "true", "SWEEP_STALE_QUEUED_MINUTES": "120",
		"GH_RETRY_MAX_ATTEMPTS": "1", "GH_API_RETRY_MAX_ATTEMPTS": "1",
	}
	full_env.update(env or {})
	return subprocess.run(["bash", "-c", _extract_step_script()], env=full_env, capture_output=True, text=True,
		cwd=tmp_path, check=False, timeout=240)


def _lines(tmp_path: Path, name: str) -> list[str]:
	path = tmp_path / name
	return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _dispatched(tmp_path: Path) -> list[str]:
	return [line.split("pr_number=")[1].split()[0] for line in _lines(tmp_path, "dispatches.log")]


def _sends(tmp_path: Path) -> int:
	return sum(1 for line in _lines(tmp_path, "telegram.log") if "sendMessage" in line)


def _reset_logs(tmp_path: Path) -> None:
	for name in ("calls.log", "dispatches.log", "statuses.log", "telegram.log"):
		(tmp_path / name).unlink(missing_ok=True)


# Alert relay (Phase 2) off: these cases count direct sends;
# tests/test_alert_relay_senders.py covers the relay path.
TG = {"TG_BOT_SECRET": "secret", "TG_CHAT_ID": "1", "ALERT_MSG_LEVEL": "WARNING", "ALERT_RELAY_URL": "off"}


def test_approved_head_with_auto_merge_is_not_dispatched(tmp_path: Path) -> None:
	result = _run(tmp_path, [_pr(1), _pr(2)], {1: {"gate": "SUCCESS", "auto_at": _iso(1)}, 2: {"gate": "SUCCESS"}})
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == ["2"]
	assert f"VERDICT_WAIT_SKIP source=sweep pr=1 head={_sha(1)} reason=auto_merge_waiting" in result.stdout
	assert "AUTOFIX_SWEEP_SKIP pr=#1 reason=verdict_wait detail=auto_merge_waiting head_ref=feature/1" in result.stdout
	assert "skipped_verdict_wait=1" in result.stdout
	# The approved head's one final-CI runs read still runs, so a failed final
	# CI keeps its own skip (no extra read: the head was read before as well).
	assert sum(1 for line in _lines(tmp_path, "calls.log") if f"head_sha={_sha(1)}" in line) == 1


def _failed_final_ci(n: int) -> dict:
	return {_sha(n): {"workflow_runs": [{"path": ".github/workflows/ci.yml", "head_sha": _sha(n), "status": "completed",
		"conclusion": "failure", "display_title": f"CI [pr:{n}]"}]}}


def test_auto_merge_head_with_failed_final_ci_keeps_its_own_skip(tmp_path: Path) -> None:
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS", "auto_at": _iso(1)}}, final_ci=_failed_final_ci(1))
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == []
	assert f"AUTOFIX_SWEEP_SKIP pr=#1 reason=approved_head_final_ci_failed head_ref=feature/1 head_sha={_sha(1)}" in result.stdout
	assert "skipped_approved_final_ci_failed=1" in result.stdout
	assert "VERDICT_WAIT_SKIP" not in result.stdout


def test_failed_final_ci_switch_off_re_reviews_the_auto_merge_head(tmp_path: Path) -> None:
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS", "auto_at": _iso(1)}}, final_ci=_failed_final_ci(1),
		env={"SWEEP_SKIP_APPROVED_FINAL_CI_FAILED": "false"})
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == ["1"]
	assert "VERDICT_WAIT_SKIP" not in result.stdout


def test_final_ci_in_flight_skip_does_not_depend_on_the_failed_ci_switch(tmp_path: Path) -> None:
	runs = {_sha(1): {"workflow_runs": [{"path": ".github/workflows/ci.yml", "head_sha": _sha(1), "status": "in_progress",
		"conclusion": None, "display_title": "CI [pr:1]"}]}}
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS"}}, final_ci=runs,
		env={"SWEEP_SKIP_APPROVED_FINAL_CI_FAILED": "false"})
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == []
	assert "reason=verdict_wait detail=final_ci_in_flight" in result.stdout


def test_final_ci_merge_pending_label_is_not_dispatched(tmp_path: Path) -> None:
	result = _run(tmp_path, [_pr(1, ("ai:final-ci-merge-pending",))], {1: {"gate": "SUCCESS"}})
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == []
	assert "reason=verdict_wait detail=final_ci_merge_pending" in result.stdout


def test_final_ci_in_flight_is_not_dispatched(tmp_path: Path) -> None:
	runs = {_sha(1): {"workflow_runs": [{"path": ".github/workflows/ci.yml", "head_sha": _sha(1), "status": "in_progress",
		"conclusion": None, "display_title": "CI [pr:1]"}]}}
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS"}}, final_ci=runs)
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == []
	assert "reason=verdict_wait detail=final_ci_in_flight" in result.stdout


@pytest.mark.parametrize("mergeable", ["CONFLICTING", "UNKNOWN", None])
def test_final_ci_in_flight_on_a_conflicted_head_is_dispatched(tmp_path: Path, mergeable: str | None) -> None:
	runs = {_sha(1): {"workflow_runs": [{"path": ".github/workflows/ci.yml", "head_sha": _sha(1), "status": "in_progress",
		"conclusion": None, "display_title": "CI [pr:1]"}]}}
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS", "mergeable": mergeable}}, final_ci=runs)
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == ["1"]
	assert "VERDICT_WAIT_SKIP" not in result.stdout


def test_final_ci_merge_pending_label_is_swept_with_the_train_off(tmp_path: Path) -> None:
	"""Only the merge train removes ai:final-ci-merge-pending; with it off the sweep is the fallback."""
	result = _run(tmp_path, [_pr(1, ("ai:final-ci-merge-pending",))], {1: {"gate": "SUCCESS"}},
		env={"MERGE_TRAIN_ENABLED": "false"})
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == ["1"]
	assert "VERDICT_WAIT_SKIP" not in result.stdout


def test_final_ci_merge_pending_label_with_auto_merge_keeps_the_skip_with_the_train_off(tmp_path: Path) -> None:
	"""The label is checked before auto-merge; with the train off the auto-merge wait still holds."""
	result = _run(tmp_path, [_pr(1, ("ai:final-ci-merge-pending",))], {1: {"gate": "SUCCESS", "auto_at": _iso(1)}},
		env={"MERGE_TRAIN_ENABLED": "false"})
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == []
	assert f"VERDICT_WAIT_SKIP source=sweep pr=1 head={_sha(1)} reason=auto_merge_waiting" in result.stdout


def test_train_off_auto_merge_alert_names_the_ruleset_blocker_not_the_stale_label(tmp_path: Path) -> None:
	"""With the train off the ai:final-ci-merge-pending label is stale; the alert reads the ruleset blocker."""
	meta = {1: {"gate": "SUCCESS", "gate_at": _iso(8), "auto_at": _iso(8)}}
	result = _run(tmp_path, [_pr(1, ("ai:final-ci-merge-pending",))], meta, env={**TG, "MERGE_TRAIN_ENABLED": "false"})
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == []
	assert "blocker=ci/final (missing) outcome=sent" in result.stdout, result.stdout
	assert "final CI queued or running" not in result.stdout


def test_final_ci_in_flight_alert_names_the_running_final_ci(tmp_path: Path) -> None:
	"""An unlabelled head skipped for a running final CI names it as the blocker, with no ruleset read."""
	runs = {_sha(1): {"workflow_runs": [{"path": ".github/workflows/ci.yml", "head_sha": _sha(1), "status": "in_progress",
		"conclusion": None, "display_title": "CI [pr:1]"}]}}
	meta = {1: {"gate": "SUCCESS", "gate_at": _iso(8)}}
	result = _run(tmp_path, [_pr(1)], meta, final_ci=runs, env=TG)
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == []
	assert "reason=verdict_wait detail=final_ci_in_flight" in result.stdout
	assert "blocker=final CI queued or running outcome=sent" in result.stdout, result.stdout
	assert not any("/rules/branches/" in line for line in _lines(tmp_path, "calls.log"))


def test_failed_final_ci_read_dispatches_the_auto_merge_head(tmp_path: Path) -> None:
	"""Fail-open: a runs read that cannot be decided dispatches, even when the snapshot names a wait."""
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS", "auto_at": _iso(1)}}, final_ci={_sha(1): "not json"})
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == ["1"]
	assert "VERDICT_WAIT_SKIP" not in result.stdout


def test_lease_waiter_is_skipped_and_logged(tmp_path: Path) -> None:
	result = _run(tmp_path, [_pr(1, ("ai:merge-lease-wait",))], {1: {"gate": "SUCCESS"}})
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == []
	assert "AUTOFIX_SWEEP_SKIP pr=#1 reason=merge_lease_wait head_ref=feature/1" in result.stdout


@pytest.mark.parametrize("meta", [
	{"gate": "SUCCESS", "auto_at": "2026-11-01T00:00:00Z", "mergeable": "CONFLICTING"},
	{"gate": "SUCCESS", "auto_at": "2026-11-01T00:00:00Z", "mergeable": "UNKNOWN"},
	{"gate": "SUCCESS", "auto_at": "2026-11-01T00:00:00Z", "mergeable": None},
	{"gate": "PENDING", "auto_at": "2026-11-01T00:00:00Z"},
	{},
])
def test_conflicted_or_unapproved_heads_are_dispatched(tmp_path: Path, meta: dict) -> None:
	result = _run(tmp_path, [_pr(1)], {1: meta})
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == ["1"]
	assert "VERDICT_WAIT_SKIP" not in result.stdout


@pytest.mark.parametrize("value", ["false", "0", "off", "no"])
def test_switch_off_restores_the_dispatch(tmp_path: Path, value: str) -> None:
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS", "auto_at": _iso(10)}},
		env={"VERDICT_WAIT_DISPATCH_SKIP_ENABLED": value, **TG})
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == ["1"]
	assert "VERDICT_WAIT" not in result.stdout
	assert not _lines(tmp_path, "telegram.log")


def test_failed_state_read_dispatches_as_before(tmp_path: Path) -> None:
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS", "auto_at": _iso(10)}}, flags=("graphql_fails",), env=TG)
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == ["1"]
	assert not _lines(tmp_path, "telegram.log") and not _lines(tmp_path, "statuses.log")


def test_alert_once_after_the_wait_time_names_the_missing_check(tmp_path: Path) -> None:
	meta = {1: {"gate": "SUCCESS", "gate_at": _iso(8), "auto_at": _iso(7)}}
	result = _run(tmp_path, [_pr(1)], meta, env=TG)
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == []
	assert re.search(rf"VERDICT_WAIT_ALERT pr=1 head={_sha(1)} waited_hours=8 threshold_hours=6 blocker=ci/final \(missing\) outcome=sent", result.stdout), result.stdout
	assert _sends(tmp_path) == 1
	posts = [json.loads(line) for line in _lines(tmp_path, "statuses.log")]
	assert len(posts) == 1 and f"context={ALERT_CTX}" in posts[0] and f"repos/o/r/statuses/{_sha(1)}" in posts[0]
	# Next tick: the marker status is read back by the same query; no second alert.
	_reset_logs(tmp_path)
	meta[1]["alerted"] = True
	result = _run(tmp_path, [_pr(1)], meta, env=TG)
	assert result.returncode == 0, result.stderr
	assert "VERDICT_WAIT_ALERT" not in result.stdout
	assert not _lines(tmp_path, "telegram.log") and not _lines(tmp_path, "statuses.log")
	assert _dispatched(tmp_path) == []


def test_no_alert_before_the_wait_time_or_when_off(tmp_path: Path) -> None:
	meta = {1: {"gate": "SUCCESS", "gate_at": _iso(2), "auto_at": _iso(1)}}
	result = _run(tmp_path, [_pr(1)], meta, env=TG)
	assert result.returncode == 0, result.stderr
	assert "VERDICT_WAIT_ALERT" not in result.stdout and not _lines(tmp_path, "telegram.log")
	_reset_logs(tmp_path)
	meta = {1: {"gate": "SUCCESS", "gate_at": _iso(20), "auto_at": _iso(20)}}
	result = _run(tmp_path, [_pr(1)], meta, env={**TG, "VERDICT_WAIT_ALERT_HOURS": "0"})
	assert "VERDICT_WAIT_ALERT" not in result.stdout and not _lines(tmp_path, "telegram.log")


def test_failed_send_posts_no_marker(tmp_path: Path) -> None:
	meta = {1: {"gate": "SUCCESS", "gate_at": _iso(8), "auto_at": _iso(8)}}
	result = _run(tmp_path, [_pr(1)], meta, flags=("telegram_fails",), env=TG)
	assert result.returncode == 0, result.stderr
	assert "outcome=not_delivered" in result.stdout
	assert not _lines(tmp_path, "statuses.log")


def test_failed_marker_post_is_logged_and_retried_next_tick(tmp_path: Path) -> None:
	"""Send first, then mark: a lost marker can repeat the alert, never lose it."""
	meta = {1: {"gate": "SUCCESS", "gate_at": _iso(8), "auto_at": _iso(8)}}
	result = _run(tmp_path, [_pr(1)], meta, flags=("status_post_fails",), env=TG)
	assert result.returncode == 0, result.stderr
	assert "outcome=marker_failed" in result.stdout
	assert _sends(tmp_path) == 1
	# gh_retry is loaded here (GH_RETRY_MAX_ATTEMPTS=1), so one POST attempt.
	assert len(_lines(tmp_path, "statuses.log")) == 1
	assert _dispatched(tmp_path) == []
	# Next tick: the marker is still missing, so the alert is sent again.
	_reset_logs(tmp_path)
	result = _run(tmp_path, [_pr(1)], meta, env=TG)
	assert result.returncode == 0, result.stderr
	assert "outcome=sent" in result.stdout
	assert _sends(tmp_path) == 1


def test_unconfigured_telegram_posts_no_marker(tmp_path: Path) -> None:
	meta = {1: {"gate": "SUCCESS", "gate_at": _iso(8), "auto_at": _iso(8)}}
	result = _run(tmp_path, [_pr(1)], meta)
	assert result.returncode == 0, result.stderr
	assert "blocker=not_read outcome=telegram_unconfigured" in result.stdout
	assert not _lines(tmp_path, "statuses.log")
	# No sender, no blocker reads.
	assert not any("/rules/branches/" in line for line in _lines(tmp_path, "calls.log"))


def test_lease_waiter_alert_names_the_lease_holder(tmp_path: Path) -> None:
	meta = {1: {"judge": "SUCCESS", "judge_at": _iso(9)}, 2: {"judge": "SUCCESS", "judge_at": _iso(9)}}
	prs = [_pr(1, ("ai:merge-lease-wait",)), _pr(2, ("ai:merge-lease-wait",))]
	result = _run(tmp_path, prs, meta, env=TG, holder_pulls={"77": {"number": 77, "state": "open"}})
	assert result.returncode == 0, result.stderr
	assert "blocker=merge lease held by PR #77 outcome=sent" in result.stdout, result.stdout
	assert result.stdout.count("VERDICT_WAIT_ALERT ") == 2
	# One lease read per base per tick, and one holder read with it.
	calls = _lines(tmp_path, "calls.log")
	assert sum(1 for line in calls if "git/matching-refs" in line) == 1
	assert sum(1 for line in calls if "repos/o/r/pulls/77" in line) == 1


# Issue #11342: the alert named PR #10861 as the lease holder after it had
# merged and released the lease (the record keeps its last pr=).
RELEASED_RECORD = "merge-lease v1\nstate=released\nbase=main\npr=77\nhead=" + "b" * 40 + "\nexpires=9999999999\nupdated=1\npaths:\n"


@pytest.mark.parametrize("lease_record, holder_pulls", [
	(RELEASED_RECORD, {"77": {"number": 77, "state": "open"}}),
	(RELEASED_RECORD.replace("expires=9999999999", "expires=1").replace("state=released", "state=held"), {}),
	(None, {"77": {"number": 77, "state": "closed", "merged_at": "2026-12-15T19:52:00Z"}}),
])
def test_lease_waiter_alert_without_a_live_holder_names_the_queue(tmp_path: Path, lease_record: str | None,
		holder_pulls: dict) -> None:
	meta = {1: {"judge": "SUCCESS", "judge_at": _iso(9)}}
	result = _run(tmp_path, [_pr(1, ("ai:merge-lease-wait",))], meta, env=TG, holder_pulls=holder_pulls,
		lease_record=lease_record)
	assert result.returncode == 0, result.stderr
	assert "blocker=merge lease queue (no holder) outcome=sent" in result.stdout, result.stdout
	assert "held by PR #77" not in result.stdout
	if lease_record is not None:
		# A record that is not live costs no holder read.
		assert not any("repos/o/r/pulls/77" in line for line in _lines(tmp_path, "calls.log"))


def test_lease_waiter_alert_keeps_the_holder_when_its_read_fails(tmp_path: Path) -> None:
	meta = {1: {"judge": "SUCCESS", "judge_at": _iso(9)}}
	result = _run(tmp_path, [_pr(1, ("ai:merge-lease-wait",))], meta, env=TG)
	assert result.returncode == 0, result.stderr
	assert "blocker=merge lease held by PR #77 outcome=sent" in result.stdout, result.stdout



# Issue #11342: with 2+ live holders a merged primary must not hide an open
# second holder (as _merge_lease_gate_multi); at most one more holder read.
MULTI_RECORD = ("merge-lease v1\nstate=held\nbase=main\npr=77\nhead=" + "b" * 40 + "\nexpires=9999999999\nacquired=1\nupdated=1\n"
	"holder=77 head=" + "b" * 40 + " expires=9999999999 acquired=1 updated=1\n"
	"holder=78 head=" + "d" * 40 + " expires=9999999999 acquired=2 updated=2\n"
	"holder=79 head=" + "e" * 40 + " expires=9999999999 acquired=3 updated=3\npaths:\nx.py")


@pytest.mark.parametrize("holder_pulls, want", [
	({"77": {"number": 77, "state": "closed"}, "78": {"number": 78, "state": "open"}}, "merge lease held by PR #78"),
	({"77": {"number": 77, "state": "closed"}, "78": {"number": 78, "state": "closed"}}, "merge lease queue (no holder)"),
	({"77": {"number": 77, "state": "open"}}, "merge lease held by PR #77"),
])
def test_lease_waiter_alert_names_an_open_second_holder(tmp_path: Path, holder_pulls: dict, want: str) -> None:
	meta = {1: {"judge": "SUCCESS", "judge_at": _iso(9)}}
	result = _run(tmp_path, [_pr(1, ("ai:merge-lease-wait",))], meta, env=TG, holder_pulls=holder_pulls,
		lease_record=MULTI_RECORD)
	assert result.returncode == 0, result.stderr
	assert f"blocker={want} outcome=sent" in result.stdout, result.stdout
	calls = _lines(tmp_path, "calls.log")
	assert not any("repos/o/r/pulls/79" in line for line in calls), calls
	assert sum(1 for line in calls if "repos/o/r/pulls/78" in line) == (0 if want.endswith("#77") else 1), calls


def test_dry_run_sends_and_posts_nothing(tmp_path: Path) -> None:
	meta = {1: {"gate": "SUCCESS", "gate_at": _iso(8), "auto_at": _iso(8)}}
	result = _run(tmp_path, [_pr(1)], meta, env={**TG, "DRY_RUN": "true"})
	assert result.returncode == 0, result.stderr
	assert "outcome=dry_run" in result.stdout
	assert not _lines(tmp_path, "telegram.log") and not _lines(tmp_path, "statuses.log")


def test_skip_adds_no_api_call(tmp_path: Path) -> None:
	"""A verdict-wait skip costs no more calls than dispatching the same PR."""
	meta_on = {1: {"gate": "SUCCESS", "gate_at": _iso(1), "auto_at": _iso(1)}}
	result = _run(tmp_path, [_pr(1)], meta_on)
	assert result.returncode == 0, result.stderr
	skipped_calls = len(_lines(tmp_path, "calls.log"))
	_reset_logs(tmp_path)
	result = _run(tmp_path, [_pr(1)], meta_on, env={"VERDICT_WAIT_DISPATCH_SKIP_ENABLED": "false"})
	assert result.returncode == 0, result.stderr
	baseline_calls = len(_lines(tmp_path, "calls.log"))
	assert skipped_calls < baseline_calls
	assert sum(1 for line in _lines(tmp_path, "calls.log") if '"graphql"' in line) == 1


def test_workflow_wires_the_switches_with_defaults() -> None:
	text = SWEEP_WF.read_text(encoding="utf-8")
	assert "VERDICT_WAIT_DISPATCH_SKIP_ENABLED: ${{ vars.VERDICT_WAIT_DISPATCH_SKIP_ENABLED || 'true' }}" in text
	assert "VERDICT_WAIT_ALERT_HOURS: ${{ vars.VERDICT_WAIT_ALERT_HOURS || '6' }}" in text
	assert "skipped_verdict_wait=${skipped_verdict_wait}" in _extract_step_script()


# ---------------------------------------------------------------------------
# Final-CI repair retry (issue #10712): PR #10702's repair round lost its
# runner (exit 143) and the sweep then skipped the head on every tick.

# Relative times (issue #10712): the helper fails closed for a failed final
# CI older than the round-cap listing's window start (now - 48h by default).
FAILED_CI_AT = _iso(3)
REPAIR_RUN = 47524140163
SHUTDOWN_TEXT = "The runner has received a shutdown signal. This can happen when the runner service is stopped, or a manually started runner is canceled."


def _failed_final_ci_at(n: int) -> dict:
	runs = _failed_final_ci(n)
	runs[_sha(n)]["workflow_runs"][0]["created_at"] = FAILED_CI_AT
	return runs


def _repair_run(pr: int, run_id: int = REPAIR_RUN, **overrides: object) -> dict:
	run = {"id": run_id, "event": "workflow_dispatch", "status": "completed", "conclusion": "failure", "run_attempt": 1,
		"head_branch": "main", "path": ".github/workflows/internal-review.yml",
		"display_title": f"Internal: AI Review & Autofix [pr:{pr}]", "created_at": _iso(2)}
	run.update(overrides)
	return run


def _lost_jobs(run_id: int = REPAIR_RUN, attempt: int = 1) -> dict:
	return {f"{run_id}/{attempt}": {"total_count": 2, "jobs": [
		{"id": 1, "name": "gate", "status": "completed", "conclusion": "success",
			"check_run_url": "https://api.github.com/repos/o/r/check-runs/500"},
		{"id": 2, "name": "review / codex-agent", "status": "completed", "conclusion": "failure",
			"check_run_url": "https://api.github.com/repos/o/r/check-runs/501"}]}}


def _annotations(message: str) -> dict:
	return {"501": [{"annotation_level": "failure", "message": message}]}


def _classifier_calls(tmp_path: Path) -> list[str]:
	return [line for line in _lines(tmp_path, "calls.log") if "/attempts/" in line or "/annotations" in line]


def _repair_retry_lines(stdout: str) -> list[str]:
	return [line for line in stdout.splitlines() if line.startswith("AUTOFIX_SWEEP_FINAL_CI_REPAIR_RETRY ")]


def test_final_ci_repair_run_lost_to_runner_is_redispatched(tmp_path: Path) -> None:
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS"}}, final_ci=_failed_final_ci_at(1),
		review_runs=[_repair_run(1)], jobs=_lost_jobs(), annotations=_annotations(SHUTDOWN_TEXT))
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == ["1"]
	assert _repair_retry_lines(result.stdout) == [
		f"AUTOFIX_SWEEP_FINAL_CI_REPAIR_RETRY pr=#1 head_sha={_sha(1)} run={REPAIR_RUN} reason=infra_failure used=0 max=2"]
	assert "reason=approved_head_final_ci_failed" not in result.stdout
	assert "skipped_approved_final_ci_failed=0" in result.stdout
	# One jobs read for the newest attempt plus the failed job's annotations.
	calls = _classifier_calls(tmp_path)
	assert len(calls) == 2
	assert f"repos/o/r/actions/runs/{REPAIR_RUN}/attempts/1/jobs" in calls[0]
	assert "repos/o/r/check-runs/501/annotations" in calls[1]


def test_final_ci_repair_retry_reads_the_newest_attempt(tmp_path: Path) -> None:
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS"}}, final_ci=_failed_final_ci_at(1),
		review_runs=[_repair_run(1, run_attempt=2)], jobs=_lost_jobs(attempt=2),
		annotations=_annotations("The hosted runner lost communication with the server."))
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == ["1"]
	assert "reason=infra_failure used=1 max=2" in result.stdout


@pytest.mark.parametrize("review_runs, reason", [
	([_repair_run(1, conclusion="success")], "repair_finished"),
	([_repair_run(1, status="waiting", conclusion=None)], "repair_in_flight"),
	([], "no_repair_run"),
	# A run of the same PR from before the failed final CI is not a repair round.
	([_repair_run(1, created_at=_iso(4))], "no_repair_run"),
	([_repair_run(1, run_attempt=3)], "repair_retry_budget_exhausted"),
	([_repair_run(1, run_id=900, conclusion="cancelled"), _repair_run(1, run_id=901, created_at=_iso(1.5)),
		_repair_run(1, run_id=902, created_at=_iso(1))], "repair_retry_budget_exhausted"),
])
def test_final_ci_repair_retry_keeps_the_skip(tmp_path: Path, review_runs: list[dict], reason: str) -> None:
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS"}}, final_ci=_failed_final_ci_at(1),
		review_runs=review_runs, jobs=_lost_jobs(), annotations=_annotations(SHUTDOWN_TEXT))
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == []
	lines = _repair_retry_lines(result.stdout)
	assert len(lines) == 1 and f"reason={reason} " in lines[0], result.stdout
	assert f"AUTOFIX_SWEEP_SKIP pr=#1 reason=approved_head_final_ci_failed head_ref=feature/1 head_sha={_sha(1)}" in result.stdout
	assert "skipped_approved_final_ci_failed=1" in result.stdout
	# No classifier read before every cheaper gate passed.
	assert _classifier_calls(tmp_path) == []


def test_final_ci_repair_run_in_progress_keeps_the_active_run_skip(tmp_path: Path) -> None:
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS"}}, final_ci=_failed_final_ci_at(1),
		review_runs=[_repair_run(1, status="in_progress", conclusion=None)])
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == []
	assert "AUTOFIX_SWEEP_SKIP pr=#1 reason=active_run workflow=internal-review.yml" in result.stdout
	assert not _repair_retry_lines(result.stdout)


def test_final_ci_repair_genuine_failure_keeps_the_skip(tmp_path: Path) -> None:
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS"}}, final_ci=_failed_final_ci_at(1),
		review_runs=[_repair_run(1)], jobs=_lost_jobs(), annotations=_annotations("Process completed with exit code 1."))
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == []
	assert "reason=not_infra" in _repair_retry_lines(result.stdout)[0]
	assert "reason=approved_head_final_ci_failed" in result.stdout


def test_final_ci_repair_unreadable_jobs_keep_the_skip(tmp_path: Path) -> None:
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS"}}, final_ci=_failed_final_ci_at(1),
		review_runs=[_repair_run(1)], jobs={}, annotations={})
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == []
	assert "reason=unverified" in _repair_retry_lines(result.stdout)[0]


def test_final_ci_repair_retry_switch_zero_skips_as_today(tmp_path: Path) -> None:
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS"}}, final_ci=_failed_final_ci_at(1),
		review_runs=[_repair_run(1)], jobs=_lost_jobs(), annotations=_annotations(SHUTDOWN_TEXT),
		env={"SWEEP_FINAL_CI_REPAIR_INFRA_RETRIES": "0"})
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == []
	assert "AUTOFIX_SWEEP_FINAL_CI_REPAIR_RETRY" not in result.stdout
	assert f"AUTOFIX_SWEEP_SKIP pr=#1 reason=approved_head_final_ci_failed head_ref=feature/1 head_sha={_sha(1)}" in result.stdout
	assert _classifier_calls(tmp_path) == []


def test_final_ci_repair_retry_without_the_listing_keeps_the_skip(tmp_path: Path) -> None:
	"""With the round cap off the listing is not read, so nothing is retried."""
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS"}}, final_ci=_failed_final_ci_at(1),
		review_runs=[_repair_run(1)], jobs=_lost_jobs(), annotations=_annotations(SHUTDOWN_TEXT),
		env={"SWEEP_REVIEW_ROUND_CAP_ENABLED": "false"})
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == []
	assert "reason=listing_unavailable" in _repair_retry_lines(result.stdout)[0]


def test_workflow_wires_the_repair_retry_switch_with_a_default() -> None:
	text = SWEEP_WF.read_text(encoding="utf-8")
	assert "SWEEP_FINAL_CI_REPAIR_INFRA_RETRIES: ${{ vars.SWEEP_FINAL_CI_REPAIR_INFRA_RETRIES || '2' }}" in text
	script = _extract_step_script()
	assert 'REVIEW_SWEEP_ROUND_RUNS_FILE="${final_ci_repair_runs_file}"' in script
	assert 'REVIEW_SWEEP_FINAL_CI_FAILED_AT_FILE="${final_ci_repair_failed_at_file}"' in script


def test_final_ci_repair_run_with_cancelled_jobs_lost_to_runner_is_redispatched(tmp_path: Path) -> None:
	jobs = _lost_jobs()
	jobs[f"{REPAIR_RUN}/1"]["jobs"][1]["conclusion"] = "cancelled"
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS"}}, final_ci=_failed_final_ci_at(1),
		review_runs=[_repair_run(1, conclusion="cancelled")], jobs=jobs, annotations=_annotations(SHUTDOWN_TEXT))
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == ["1"]
	assert "reason=infra_failure used=0 max=2" in result.stdout


def test_final_ci_repair_manually_cancelled_jobs_keep_the_skip(tmp_path: Path) -> None:
	jobs = _lost_jobs()
	jobs[f"{REPAIR_RUN}/1"]["jobs"][1]["conclusion"] = "cancelled"
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS"}}, final_ci=_failed_final_ci_at(1),
		review_runs=[_repair_run(1, conclusion="cancelled")], jobs=jobs, annotations=_annotations("The operation was canceled."))
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == []
	assert "reason=not_infra" in _repair_retry_lines(result.stdout)[0]


def test_final_ci_repair_older_wedged_queued_run_does_not_block_the_retry(tmp_path: Path) -> None:
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS"}}, final_ci=_failed_final_ci_at(1),
		review_runs=[_repair_run(1, run_id=800, status="queued", conclusion=None, created_at=_iso(2.5)), _repair_run(1)],
		jobs=_lost_jobs(), annotations=_annotations(SHUTDOWN_TEXT))
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == ["1"]
	assert "reason=infra_failure" in _repair_retry_lines(result.stdout)[0]


@pytest.mark.parametrize("final_ci, reason", [
	# Older than the round-cap listing's 48h window: its repair history may be cut off.
	("outside", "failed_ci_outside_window"),
	("no_time", "failed_at_unavailable"),
])
def test_final_ci_repair_retry_fails_closed_without_a_trusted_window(tmp_path: Path, final_ci: str, reason: str) -> None:
	runs = _failed_final_ci(1)
	if final_ci == "outside":
		runs[_sha(1)]["workflow_runs"][0]["created_at"] = _iso(60)
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS"}}, final_ci=runs,
		review_runs=[_repair_run(1)], jobs=_lost_jobs(), annotations=_annotations(SHUTDOWN_TEXT))
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == []
	lines = _repair_retry_lines(result.stdout)
	assert len(lines) == 1 and f"reason={reason} " in lines[0], result.stdout
	assert _classifier_calls(tmp_path) == []


def test_final_ci_repair_retry_line_needs_a_real_dispatch(tmp_path: Path) -> None:
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS"}}, final_ci=_failed_final_ci_at(1),
		review_runs=[_repair_run(1)], jobs=_lost_jobs(), annotations=_annotations(SHUTDOWN_TEXT), env={"DRY_RUN": "true"})
	assert result.returncode == 0, result.stderr
	assert "AUTOFIX_SWEEP_DRY_RUN pr=#1" in result.stdout
	assert not _repair_retry_lines(result.stdout)


def test_final_ci_repair_retry_accepts_a_three_digit_limit(tmp_path: Path) -> None:
	result = _run(tmp_path, [_pr(1)], {1: {"gate": "SUCCESS"}}, final_ci=_failed_final_ci_at(1),
		review_runs=[_repair_run(1, run_attempt=3)], jobs=_lost_jobs(attempt=3), annotations=_annotations(SHUTDOWN_TEXT),
		env={"SWEEP_FINAL_CI_REPAIR_INFRA_RETRIES": "100"})
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == ["1"]
	assert "reason=infra_failure used=2 max=100" in result.stdout


# ---------------------------------------------------------------------------
# Issue #11092: the review-blocked judge decided merge, its checks wait timed
# out with final CI missing, and it marked the head `waiting for final CI`.
# The sweep must not re-run the judge (each run used up a review round until
# the cap labelled PR #10901 ai:needs-human) while final CI is missing or
# running; the "Ensure the final CI run" step dispatches it instead.

JUDGE_FINAL_CI = {"judge": "SUCCESS", "judge_desc": "Review-blocked judge decided merge; waiting for final CI; base=" + "e" * 40}


def _ci_run(n: int, status: str, conclusion: str | None) -> dict:
	return {_sha(n): {"workflow_runs": [{"path": ".github/workflows/ci.yml", "head_sha": _sha(n), "status": status,
		"conclusion": conclusion, "display_title": f"CI [pr:{n}]"}]}}


@pytest.mark.parametrize("final_ci, state", [(None, "none"), (_ci_run(1, "in_progress", None), "in_flight")])
def test_judge_final_ci_wait_head_is_not_re_judged(tmp_path: Path, final_ci: dict | None, state: str) -> None:
	result = _run(tmp_path, [_pr(1), _pr(2)], {1: dict(JUDGE_FINAL_CI), 2: {}}, final_ci=final_ci)
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == ["2"]
	assert f"RB_JUDGE_MERGE_WAIT pr=1 head={_sha(1)} reason=final_ci_{state} source=sweep action=skip" in result.stderr
	assert f"VERDICT_WAIT_SKIP source=sweep pr=1 head={_sha(1)} reason=judge_final_ci_wait" in result.stdout
	assert "AUTOFIX_SWEEP_SKIP pr=#1 reason=verdict_wait detail=judge_final_ci_wait head_ref=feature/1" in result.stdout
	assert "skipped_verdict_wait=1" in result.stdout
	# One final-CI runs read for the marked head, none for the unmarked one.
	calls = _lines(tmp_path, "calls.log")
	assert sum(1 for line in calls if f"head_sha={_sha(1)}" in line) == 1
	assert not any(f"head_sha={_sha(2)}" in line for line in calls)


@pytest.mark.parametrize("final_ci, state", [
	(_ci_run(1, "completed", "success"), "success"),
	(_ci_run(1, "completed", "failure"), "failure"),
	({_sha(1): "not json"}, "read_failed"),
])
def test_judge_final_ci_wait_head_with_a_settled_or_unread_final_ci_is_dispatched(tmp_path: Path, final_ci: dict, state: str) -> None:
	result = _run(tmp_path, [_pr(1)], {1: dict(JUDGE_FINAL_CI)}, final_ci=final_ci)
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == ["1"]
	assert f"RB_JUDGE_MERGE_WAIT pr=1 head={_sha(1)} reason=final_ci_{state} source=sweep action=dispatch" in result.stderr
	assert "VERDICT_WAIT_SKIP" not in result.stdout


@pytest.mark.parametrize("meta, env", [
	# A lease-wait mark keeps today's behaviour.
	({"judge": "SUCCESS", "judge_desc": "Review-blocked judge decided merge; waiting for the merge lease"}, {}),
	({"judge": "SUCCESS"}, {}),
	# A conflicted head is dispatched: a review run resolves conflicts.
	({**JUDGE_FINAL_CI, "mergeable": "CONFLICTING"}, {}),
	# Switch off: as before.
	(JUDGE_FINAL_CI, {"VERDICT_WAIT_DISPATCH_SKIP_ENABLED": "false"}),
])
def test_other_judge_marks_and_switch_off_keep_the_dispatch(tmp_path: Path, meta: dict, env: dict) -> None:
	result = _run(tmp_path, [_pr(1)], {1: dict(meta)}, env=env)
	assert result.returncode == 0, result.stderr
	assert _dispatched(tmp_path) == ["1"]
	assert "RB_JUDGE_MERGE_WAIT" not in result.stderr
	assert not any(f"head_sha={_sha(1)}" in line for line in _lines(tmp_path, "calls.log"))


def _annotate(tmp_path: Path, meta: dict) -> dict:
	bin_dir = tmp_path / "bin"
	bin_dir.mkdir(exist_ok=True)
	gh = bin_dir / "gh"
	gh.write_text(FAKE_GH, encoding="utf-8")
	gh.chmod(0o755)
	(tmp_path / "pulls.json").write_text(json.dumps([_pr(1)]), encoding="utf-8")
	(tmp_path / "meta.json").write_text(json.dumps({"1": meta}), encoding="utf-8")
	script = f"source {str(SCRIPTS / 'review_sweep_head_gate.sh')!r}; printf '%s' '[{{\"number\":1,\"head_sha\":\"{_sha(1)}\"}}]' | review_sweep_annotate_head_gate o/r"
	result = subprocess.run(["bash", "-c", script], env={"PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_GH_DIR": str(tmp_path)},
		capture_output=True, text=True, check=False, timeout=60)
	return json.loads(result.stdout)[0]


@pytest.mark.parametrize("meta, reason", [
	(JUDGE_FINAL_CI, "final_ci"),
	({"judge": "SUCCESS", "judge_desc": "Review-blocked judge decided merge; waiting for the merge lease"}, "lease"),
	({"judge": "SUCCESS"}, "lease"),
	({}, None),
])
def test_annotate_maps_the_judge_mark_description_to_a_reason(tmp_path: Path, meta: dict, reason: str | None) -> None:
	row = _annotate(tmp_path, dict(meta))
	assert row["judge_merge_pending_reason"] == reason


def test_workflow_wires_the_judge_final_ci_wait_before_the_approved_head_read() -> None:
	text = SWEEP_WF.read_text(encoding="utf-8")
	wait = text.index("review_sweep_judge_final_ci_wait \"${REPOSITORY}\" \"${row}\"")
	assert wait < text.index('approved_final_ci=""', wait - 2000)
	assert 'if [ "${verdict_wait_on}" = "true" ] && type review_sweep_judge_final_ci_wait' in text
