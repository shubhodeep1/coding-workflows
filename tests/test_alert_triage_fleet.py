"""Tests for the alert triage Phase 6 fleet routes (Refs #9394;
docs/plans/alert-triage-auto-heal-plan.md, "Stable hotfix lane (Phase 6)").

scripts/alert_triage.py classifies a group reported by enough consumer
repositories inside the fleet window as `release_regression` or
`fleet_environmental` before any model call; scripts/alert_triage_route.sh
routes the fleet lead to rollback-stable.yml or to a stable hotfix of
alert-self-fix.yml, and its hourly `hotfix-scan` advances the stable hotfix
lane. Fixtures: the 2026-11-10/11 outage replayed, a synthetic regression,
two repositories only, a lagging consumer, the 24-hour caps, an active and an
unreadable stable hold, a missing or failing rollback dispatch, and the scan's
full-gate dispatch. No network: fake gh runners and local bare repositories.
"""

from __future__ import annotations

import datetime
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from test_alert_triage_route import FAKE_GH as ROUTE_FAKE_GH  # noqa: E402
from test_alert_triage_route import LIVE, Harness, _git  # noqa: E402


def _load():
	spec = importlib.util.spec_from_file_location("alert_triage_fleet_under_test", REPO_ROOT / "scripts" / "alert_triage.py")
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


at = _load()

SELF = "shubhodeep1/coding-workflows"
NOW = datetime.datetime(2026, 11, 11, 6, 0, tzinfo=datetime.timezone.utc)
PUBLISHED = "2026-11-10T12:00:00Z"
OLDER = "0" * 39 + "1"  # v1.0.0
PREVIOUS = "1" * 39 + "a"  # v1.1.0
CURRENT = "2" * 39 + "b"  # v1.2.0 == stable
TAG_REFS = "".join([
	f"{'9' * 40}\trefs/tags/v1.0.0\n{OLDER}\trefs/tags/v1.0.0^{{}}\n",
	f"{'8' * 40}\trefs/tags/v1.1.0\n{PREVIOUS}\trefs/tags/v1.1.0^{{}}\n",
	f"{'7' * 40}\trefs/tags/v1.2.0\n{CURRENT}\trefs/tags/v1.2.0^{{}}\n",
	f"{'6' * 40}\trefs/tags/stable\n{CURRENT}\trefs/tags/stable^{{}}\n",
])
RELEASE = {"tag_name": "v1.2.0", "published_at": PUBLISHED}
MESSAGE = "ERROR: python3.14: ensurepip failed on ubuntu-26.04 (run 123456)"


def _record(n: int, repo: str, release_sha: str, *, minutes_ago: int = 30, message: str = MESSAGE, workflow: str = "AI Review") -> dict:
	captured = NOW - datetime.timedelta(minutes=minutes_ago)
	run_id = str(900 + n)
	return {
		"captured_at": captured.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "id": hashlib.md5(f"fleet{n}{repo}".encode()).hexdigest(),
		"job": "review", "level": "ERROR", "message": message.replace("123456", str(1000 + n)), "release_sha": release_sha, "run_id": run_id,
		"run_url": f"https://github.com/{repo}/actions/runs/{run_id}", "sent_to_telegram": True, "source_repo": repo, "workflow": workflow,
	}


def _write_inbox(inbox: Path, records: list[dict], done: list[dict] = ()) -> None:
	for record in [*records, *done]:
		stamp = record["captured_at"]
		folder = inbox / "inbox" / stamp[:4] / stamp[5:7] / stamp[8:10] / stamp[11:13]
		folder.mkdir(parents=True, exist_ok=True)
		(folder / f"{record['id']}.json").write_text(json.dumps(record), encoding="utf-8")
	for record in done:
		(inbox / "done").mkdir(parents=True, exist_ok=True)
		(inbox / "done" / record["id"]).write_text(json.dumps({"processed_at": at.iso(NOW)}), encoding="utf-8")


class FakeRunner:
	def __init__(self, release: dict | None = RELEASE) -> None:
		self.calls: list[list[str]] = []
		self.release = release

	def __call__(self, args: list[str]) -> tuple[int, str]:
		self.calls.append(args)
		if "--paginate" in args:
			return 0, ""
		if "/releases/tags/" in args[1]:
			return (0, json.dumps(self.release)) if self.release is not None else (1, "")
		return 1, ""


def _prepare(tmp_path: Path, records: list[dict], *, done: list[dict] = (), tag_refs: str = TAG_REFS, runner: FakeRunner | None = None) -> tuple[dict, dict, FakeRunner]:
	inbox = tmp_path / "inbox"
	_write_inbox(inbox, records, done)
	runner = runner or FakeRunner()
	result = at.prepare(inbox_dir=inbox, repo_root=tmp_path / "repo", config_path=tmp_path / "none.json", self_repo=SELF,
		work_dir=tmp_path / "work", now=NOW, runner=runner, tag_refs_text=tag_refs)
	doc = json.loads((tmp_path / "work" / "groups.json").read_text(encoding="utf-8"))
	return result, doc, runner


def _leads(doc: dict) -> list[dict]:
	return [group for group in doc["groups"] if group["fleet_lead"]]


def _repos(n: int) -> list[str]:
	return [f"org{index}/consumer" for index in range(n)]


# --- classification ------------------------------------------------------------


def test_release_context_prefers_peeled_shas_and_finds_previous() -> None:
	ctx = at.parse_release_context(TAG_REFS, RELEASE)
	assert ctx["ok"] and ctx["current_version"] == "v1.2.0" and ctx["current_sha"] == CURRENT
	assert ctx["previous_version"] == "v1.1.0" and ctx["previous_sha"] == PREVIOUS
	assert at.parse_release_context("", RELEASE) == {"ok": False, "reason": "no_stable_tag"}
	assert at.parse_release_context(TAG_REFS, None)["reason"] == "release_read_failed"
	assert at.parse_release_context(TAG_REFS, {"tag_name": "v1.2.0"})["reason"] == "no_published_at"


def test_outage_replay_with_failures_on_the_previous_release_is_fleet_environmental(tmp_path: Path) -> None:
	# 2026-11-10/11: ubuntu-26.04 / Python 3.14 broke every consumer, also
	# those still running the previous release.
	repos = _repos(4)
	records = [_record(index, repo, CURRENT, minutes_ago=10 + index) for index, repo in enumerate(repos[:3])]
	records.append(_record(9, repos[3], PREVIOUS, minutes_ago=20))
	result, doc, runner = _prepare(tmp_path, records)
	(lead,) = _leads(doc)
	assert (lead["fleet_classification"], lead["fleet_reason"]) == ("fleet_environmental", "previous_release_seen")
	assert len(lead["fleet_repos"]) == 4
	assert result["fleet_groups"] == 1 and result["regression_groups"] == 0
	# One release read, reused for every group (§14).
	assert sum("/releases/tags/" in call[1] for call in runner.calls) == 1 and result["release_reads"] == 1


def test_synthetic_regression_is_release_regression(tmp_path: Path) -> None:
	records = [_record(index, repo, CURRENT, minutes_ago=15 + index) for index, repo in enumerate(_repos(3))]
	result, doc, _ = _prepare(tmp_path, records)
	(lead,) = _leads(doc)
	assert (lead["fleet_classification"], lead["fleet_reason"]) == ("release_regression", "current_release")
	assert result["regression_groups"] == 1
	members = [group for group in doc["groups"] if group["fleet"] and not group["fleet_lead"]]
	assert len(members) == 2 and all(not group["needs_model"] for group in members) and lead["needs_model"]
	assert all(group["fleet_lead_fp"] == lead["fingerprint"] for group in doc["groups"])
	assert len({group["fleet_key"] for group in doc["groups"]}) == 1


def test_two_repos_only_is_not_a_fleet_group(tmp_path: Path) -> None:
	records = [_record(index, repo, CURRENT) for index, repo in enumerate(_repos(2))]
	records.append(_record(5, SELF, CURRENT))  # the self repo never counts
	result, doc, runner = _prepare(tmp_path, records)
	assert result["fleet_groups"] == 0 and not any(group["fleet"] for group in doc["groups"])
	assert all(group["needs_model"] for group in doc["groups"])
	assert not any("/releases/tags/" in call[1] for call in runner.calls)


def test_lagging_consumer_on_an_older_release_is_fleet_environmental(tmp_path: Path) -> None:
	repos = _repos(4)
	records = [_record(index, repo, CURRENT) for index, repo in enumerate(repos[:3])]
	records.append(_record(8, repos[3], OLDER))
	_, doc, _ = _prepare(tmp_path, records)
	assert (_leads(doc)[0]["fleet_classification"], _leads(doc)[0]["fleet_reason"]) == ("fleet_environmental", "lagging_consumer")


def test_out_of_window_consumer_on_an_older_release_is_fleet_environmental(tmp_path: Path) -> None:
	# Three consumers on the current release in the window, plus a retained
	# record outside it from a consumer still on an older (not previous) release.
	records = [_record(index, repo, CURRENT, minutes_ago=10 + index) for index, repo in enumerate(_repos(3))]
	done = [_record(6, "old/x", OLDER, minutes_ago=600)]
	_, doc, _ = _prepare(tmp_path, records, done=done)
	assert (_leads(doc)[0]["fleet_classification"], _leads(doc)[0]["fleet_reason"]) == ("fleet_environmental", "lagging_consumer")


def test_out_of_window_consumer_with_an_unknown_release_is_not_a_regression(tmp_path: Path) -> None:
	# The capture stores release_sha "" when it cannot read the checkout SHA:
	# unknown evidence must never allow the destructive rollback route.
	records = [_record(index, repo, CURRENT, minutes_ago=10 + index) for index, repo in enumerate(_repos(3))]
	done = [_record(6, "unknown/x", "", minutes_ago=600)]
	_, doc, _ = _prepare(tmp_path, records, done=done)
	assert (_leads(doc)[0]["fleet_classification"], _leads(doc)[0]["fleet_reason"]) == ("fleet_environmental", "unknown_release")


def test_window_and_processed_records_both_count(tmp_path: Path) -> None:
	# Outside the 120-minute window: not a fleet.
	records = [_record(0, "a/x", CURRENT, minutes_ago=10), _record(1, "b/x", CURRENT, minutes_ago=200), _record(2, "c/x", CURRENT, minutes_ago=400)]
	result, _, _ = _prepare(tmp_path / "one", records)
	assert result["fleet_groups"] == 0
	# Processed (done) records in the window still count toward the fleet.
	done = [_record(3, "b/x", CURRENT, minutes_ago=40), _record(4, "c/x", CURRENT, minutes_ago=50)]
	result, doc, _ = _prepare(tmp_path / "two", [_record(0, "a/x", CURRENT, minutes_ago=10)], done=done)
	assert result["fleet_groups"] == 1 and _leads(doc)[0]["fleet_classification"] == "release_regression"


@pytest.mark.parametrize(("tag_refs", "release", "reason"), [
	("", RELEASE, "release_context_no_stable_tag"),
	(TAG_REFS, None, "release_context_release_read_failed"),
])
def test_unreadable_release_context_never_classifies_a_regression(tmp_path: Path, tag_refs: str, release, reason: str) -> None:
	records = [_record(index, repo, CURRENT) for index, repo in enumerate(_repos(3))]
	_, doc, _ = _prepare(tmp_path, records, tag_refs=tag_refs, runner=FakeRunner(release))
	assert (_leads(doc)[0]["fleet_classification"], _leads(doc)[0]["fleet_reason"]) == ("fleet_environmental", reason)


def test_first_record_before_the_release_is_published_is_not_a_regression(tmp_path: Path) -> None:
	records = [_record(index, repo, CURRENT) for index, repo in enumerate(_repos(3))]
	done = [_record(7, "z/x", CURRENT, minutes_ago=60 * 24)]  # before PUBLISHED
	_, doc, _ = _prepare(tmp_path, records, done=done)
	assert _leads(doc)[0]["fleet_reason"] == "before_publish"


# --- decide / apply --------------------------------------------------------------


def _diagnose_lead(tmp_path: Path, doc: dict) -> str:
	lead = _leads(doc)[0]["fingerprint"]
	group_dir = tmp_path / "work" / "groups" / lead
	group_dir.mkdir(parents=True, exist_ok=True)
	(group_dir / "outcome").write_text("ok\n", encoding="utf-8")
	(group_dir / "diagnosis.json").write_text(json.dumps({"classification": "noise", "fingerprint": lead, "summary": "s",
		"evidence": [], "proposed_fix": "pin python", "files": ["scripts/ai_engine.sh"], "decisions": []}), encoding="utf-8")
	return lead


def _decide(tmp_path: Path, **kwargs) -> dict:
	options = {"self_fix_enabled": False, "self_fix_present": True, "run_url": "https://github.com/x/y/actions/runs/1",
		"auto_rollback_enabled": True, "stable_hotfix_enabled": True, "rollback_present": True, "stable_hold": "inactive"}
	options.update(kwargs)
	return at.decide(tmp_path / "work", tmp_path / "inbox", **options)


def _lead_decision(decisions: dict) -> dict:
	return next(group for group in decisions["groups"] if group.get("fleet_lead"))


def _regression(tmp_path: Path) -> dict:
	_, doc, _ = _prepare(tmp_path, [_record(index, repo, CURRENT) for index, repo in enumerate(_repos(3))])
	# The rollback route does not need the model's diagnosis.
	lead_dir = tmp_path / "work" / "groups" / _leads(doc)[0]["fingerprint"]
	lead_dir.mkdir(parents=True, exist_ok=True)
	(lead_dir / "outcome").write_text("engine_failed\n", encoding="utf-8")
	return doc


def _environmental(tmp_path: Path) -> dict:
	_, doc, _ = _prepare(tmp_path, [_record(index, repo, CURRENT) for index, repo in enumerate(_repos(3))] + [_record(8, "late/x", PREVIOUS)])
	return doc


def test_regression_dispatches_rollback_once_then_hits_the_24_hour_cap(tmp_path: Path) -> None:
	_regression(tmp_path)
	decisions = _decide(tmp_path)
	lead = _lead_decision(decisions)
	assert (lead["classification"], lead["route"]) == ("release_regression", "rollback_dispatch")
	assert sorted(group["route"] for group in decisions["groups"]) == ["fleet_member", "fleet_member", "rollback_dispatch"]
	at.apply(tmp_path / "work", tmp_path / "inbox", dry_run=False, run_id="7", now=NOW)
	ledger = json.loads((tmp_path / "inbox" / "ledger" / "fleet.json").read_text(encoding="utf-8"))
	assert len(ledger["rollbacks"]) == 1 and ledger["schema"] == at.FLEET_LEDGER_SCHEMA
	decisions = _decide(tmp_path)
	assert (_lead_decision(decisions)["route"], _lead_decision(decisions)["reason"]) == ("escalate", "rollback_cap")


@pytest.mark.parametrize(("overrides", "reason"), [
	({"auto_rollback_enabled": False}, "rollback_disabled"),
	({"rollback_present": False}, "rollback_missing"),
	({"stable_hold": "active"}, "stable_hold_active"),
	({"stable_hold": "unknown"}, "stable_hold_unknown"),
])
def test_regression_escalates_when_a_gate_fails(tmp_path: Path, overrides: dict, reason: str) -> None:
	_regression(tmp_path)
	decisions = _decide(tmp_path, **overrides)
	lead = _lead_decision(decisions)
	assert (lead["route"], lead["reason"]) == ("escalate", reason)
	assert len(decisions["escalations"]) == 1 and "group" == decisions["escalations"][0]["target"]


def test_environmental_dispatches_one_stable_hotfix_with_a_notice_then_caps(tmp_path: Path) -> None:
	doc = _environmental(tmp_path)
	_diagnose_lead(tmp_path, doc)
	decisions = _decide(tmp_path)
	lead = _lead_decision(decisions)
	assert (lead["classification"], lead["route"]) == ("fleet_environmental", "stable_hotfix_dispatch")
	assert len(decisions["notices"]) == 1 and decisions["escalations"] == []
	assert "fleet outage" in decisions["notices"][0]["text"] and MESSAGE[:20] not in decisions["notices"][0]["text"]
	body = at.build_self_fix_body(tmp_path / "work", lead["fingerprint"], ref="main")
	assert body["inputs"]["stable_hotfix"] == "true" and body["inputs"]["fingerprint"] == lead["fleet_key"]
	assert json.loads(body["inputs"]["diagnosis"])["fingerprint"] == lead["fleet_key"]
	at.apply(tmp_path / "work", tmp_path / "inbox", dry_run=False, run_id="7", now=NOW)
	decisions = _decide(tmp_path)
	lead = _lead_decision(decisions)
	assert (lead["route"], lead["reason"]) == ("escalate", "hotfix_cap")
	# The fleet message rate limit: the notice above already used this window.
	assert lead.get("escalation_suppressed") is True and decisions["escalations"] == []


@pytest.mark.parametrize(("overrides", "diagnose", "reason"), [
	({"stable_hotfix_enabled": False}, True, "stable_hotfix_disabled"),
	({"self_fix_present": False}, True, "self_fix_missing"),
	({}, False, "fleet_no_diagnosis"),
])
def test_environmental_escalates_and_is_never_silently_done(tmp_path: Path, overrides: dict, diagnose: bool, reason: str) -> None:
	doc = _environmental(tmp_path)
	if diagnose:
		_diagnose_lead(tmp_path, doc)
	else:
		lead_dir = tmp_path / "work" / "groups" / _leads(doc)[0]["fingerprint"]
		lead_dir.mkdir(parents=True, exist_ok=True)
		(lead_dir / "outcome").write_text("parse_failed\n", encoding="utf-8")
	decisions = _decide(tmp_path, **overrides)
	assert (_lead_decision(decisions)["route"], _lead_decision(decisions)["reason"]) == ("escalate", reason)
	assert "done" not in {group["route"] for group in decisions["groups"]}


def test_dry_run_apply_does_not_spend_the_caps(tmp_path: Path) -> None:
	_regression(tmp_path)
	_decide(tmp_path)
	at.apply(tmp_path / "work", tmp_path / "inbox", dry_run=True, run_id="7", now=NOW)
	assert not (tmp_path / "inbox" / "ledger" / "fleet.json").exists()


def test_rollback_body_has_a_blank_target_and_a_bounded_reason(tmp_path: Path) -> None:
	repos = [f"organisation-{index:02d}/some-long-consumer-repository" for index in range(12)]
	_, doc, _ = _prepare(tmp_path, [_record(index, repo, CURRENT) for index, repo in enumerate(repos)])
	_diagnose_lead(tmp_path, doc)
	lead = _lead_decision(_decide(tmp_path))
	body = at.build_rollback_body(tmp_path / "work", lead["fingerprint"], ref="main")
	assert body["ref"] == "main" and body["inputs"]["target_version"] == ""
	reason = body["inputs"]["reason"]
	assert len(reason) <= 200 and reason.startswith(f"alert-triage release_regression fleet={lead['fleet_key'][:12]} repos=")
	listed = reason.split("repos=", 1)[1].split(",")
	assert all(repo in repos for repo in listed) and 0 < len(listed) < len(repos)
	with pytest.raises(at.TriageError):
		at.build_self_fix_body(tmp_path / "work", lead["fingerprint"], ref="main")


def test_new_routes_count_toward_the_per_fingerprint_attempt_cap() -> None:
	assert {"rollback_dispatch", "stable_hotfix_dispatch"} <= set(at.DISPATCH_ROUTES)


# --- route script ------------------------------------------------------------------

FAKE_HOLD = """#!/usr/bin/env bash
printf '%s\\n' "${FAKE_HOLD:-inactive}"
"""


def _route_harness(tmp_path: Path, records: list[dict], *, rollback_workflow: bool = True, self_fix_workflow: bool = False) -> Harness:
	harness = Harness(tmp_path, records=records, self_fix_workflow=self_fix_workflow)
	(harness.root / "scripts" / "stable_hold.sh").write_text(FAKE_HOLD, encoding="utf-8")
	if rollback_workflow:
		(harness.root / ".github" / "workflows" / "rollback-stable.yml").write_text("name: Rollback Stable\n", encoding="utf-8")
	gh = ROUTE_FAKE_GH.replace('case "$*" in\n', 'case "$*" in\n'
		'\t*"releases/tags/"*) cat "${FAKE_LOG_DIR}/release.json" ;;\n'
		'\t*"api graphql"*) cat "${FAKE_LOG_DIR}/prs.json" ;;\n'
		'\t*"test-and-mark-stable.yml/runs"*) cat "${FAKE_LOG_DIR}/runs.json" ;;\n', 1)
	(harness.bin / "gh").write_text(gh, encoding="utf-8")
	(harness.logs / "release.json").write_text(json.dumps({"tag_name": "v1.2.0", "published_at": "2000-01-01T00:00:00Z"}), encoding="utf-8")
	# Release tags on the inbox origin (the shell's one ls-remote --tags read).
	tags = tmp_path / "tags"
	_git(tmp_path, "init", "-q", str(tags))
	shas = {}
	for name in ("v1.1.0", "v1.2.0"):
		(tags / "f").write_text(name, encoding="utf-8")
		_git(tags, "add", "-A")
		_git(tags, "commit", "-qm", name)
		_git(tags, "tag", name)
		shas[name] = _git(tags, "rev-parse", "HEAD").strip()
	_git(tags, "tag", "stable")
	_git(tags, "push", "-q", str(harness.origin), "--tags")
	harness.shas = shas
	return harness


def _route_records(shas: dict) -> list[dict]:
	now = datetime.datetime.now(datetime.timezone.utc)
	out = []
	for index, repo in enumerate(_repos(3)):
		record = _record(index, repo, shas["v1.2.0"])
		record["captured_at"] = (now - datetime.timedelta(minutes=20 + index)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
		out.append(record)
	return out


def _regression_harness(tmp_path: Path, **kwargs) -> Harness:
	harness = _route_harness(tmp_path / "h", [], **kwargs)
	records = _route_records(harness.shas)
	seed = tmp_path / "seed2"
	_git(tmp_path, "clone", "-q", "-b", "ai/alert-inbox", str(harness.origin), str(seed))
	for record in records:
		stamp = record["captured_at"]
		folder = seed / "inbox" / stamp[:4] / stamp[5:7] / stamp[8:10] / stamp[11:13]
		folder.mkdir(parents=True, exist_ok=True)
		(folder / f"{record['id']}.json").write_text(json.dumps(record), encoding="utf-8")
	_git(seed, "add", "-A")
	_git(seed, "commit", "-qm", "records")
	_git(seed, "push", "-q", "origin", "HEAD:refs/heads/ai/alert-inbox")
	return harness


def _seed_inbox(harness: Harness, tmp_path: Path, files: dict[str, object], name: str = "extra") -> None:
	seed = tmp_path / name
	_git(tmp_path, "clone", "-q", "-b", "ai/alert-inbox", str(harness.origin), str(seed))
	for rel, value in files.items():
		path = seed / rel
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(json.dumps(value), encoding="utf-8")
	_git(seed, "add", "-A")
	_git(seed, "commit", "-qm", "extra")
	_git(seed, "push", "-q", "origin", "HEAD:refs/heads/ai/alert-inbox")


def test_route_regression_dispatches_rollback_and_logs_the_fleet_line(tmp_path: Path) -> None:
	harness = _regression_harness(tmp_path)
	out = harness.full(ALERT_TRIAGE_AUTO_ROLLBACK_ENABLED="true", **LIVE)
	assert harness.last.returncode == 0, out
	assert re.search(r"^ALERT_TRIAGE_FLEET outcome=release_regression fleet=[0-9a-f]{12} repos=3 lead=[0-9a-f]{12} reason=current_release$", out, re.MULTILINE), out
	assert "dispatch kind=rollback" in out and "outcome=sent" in out
	(target, body), = harness.posts()
	assert target == f"repos/{SELF}/actions/workflows/rollback-stable.yml/dispatches"
	assert body["ref"] == "main" and body["inputs"]["target_version"] == "" and "release_regression" in body["inputs"]["reason"]
	assert out.count("route=fleet_member") == 2
	assert "ledger/fleet.json" in harness.inbox_files()


def test_route_failed_rollback_dispatch_escalates(tmp_path: Path) -> None:
	harness = _regression_harness(tmp_path)
	out = harness.full(ALERT_TRIAGE_AUTO_ROLLBACK_ENABLED="true", FAKE_GH_FAIL_POST="true", **LIVE)
	assert "dispatch kind=rollback" in out and "outcome=failed reason=dispatch_failed" in out
	assert harness.telegram_count() == 1


@pytest.mark.parametrize(("env", "rollback_workflow", "reason"), [
	({"FAKE_HOLD": "active v1.1.0"}, True, "stable_hold_active"),
	({"FAKE_HOLD": "unknown"}, True, "stable_hold_unknown"),
	({}, False, "rollback_missing"),
])
def test_route_regression_escalates_on_hold_or_missing_workflow(tmp_path: Path, env: dict, rollback_workflow: bool, reason: str) -> None:
	harness = _regression_harness(tmp_path, rollback_workflow=rollback_workflow)
	out = harness.full(ALERT_TRIAGE_AUTO_ROLLBACK_ENABLED="true", **env, **LIVE)
	assert f"route=escalate reason={reason}" in out
	assert harness.posts() == [] and harness.telegram_count() == 1


def test_route_rollback_switch_defaults_off(tmp_path: Path) -> None:
	harness = _regression_harness(tmp_path)
	out = harness.full(**LIVE)
	assert "route=escalate reason=rollback_disabled" in out and harness.posts() == []


def test_hotfix_scan_dispatches_with_the_full_gate_and_writes_markers_once(tmp_path: Path) -> None:
	harness = _route_harness(tmp_path, [], self_fix_workflow=True)
	fp = "c" * 64
	_seed_inbox(harness, tmp_path, {
		"self_fix/pr-5.json": {"schema": "alert_self_fix_record.v1", "pr": 5, "fingerprint": fp, "stable_hotfix": True,
			"diagnosis": {"classification": "pipeline_blocked", "fingerprint": fp, "summary": "s"}},
		"self_fix/pr-6.json": {"schema": "alert_self_fix_record.v1", "pr": 6, "fingerprint": "d" * 64, "diagnosis": {}},
		"stable_hotfix/stable-pr-9.json": {"schema": "alert_stable_hotfix_record.v1", "pr": 9},
	})
	(harness.logs / "prs.json").write_text(json.dumps({"data": {"repository": {
		"p5": {"number": 5, "state": "MERGED", "merged": True, "baseRefName": "main", "mergeCommit": {"oid": "a" * 40}},
		"p9": {"number": 9, "state": "MERGED", "merged": True, "baseRefName": "stable", "mergeCommit": {"oid": "b" * 40}},
	}}}), encoding="utf-8")
	env = harness.env(ALERT_TRIAGE_STABLE_HOTFIX_ENABLED="true", **LIVE)
	assert harness.run("fetch", env).returncode == 0
	result = harness.run("hotfix-scan", env)
	assert result.returncode == 0, result.stdout + result.stderr
	assert "hotfix_scan kind=main_merged pr=5 outcome=sent" in result.stdout
	assert "hotfix_scan kind=stable_merged pr=9 outcome=sent" in result.stdout
	posts = dict(harness.posts())
	self_fix = posts[f"repos/{SELF}/actions/workflows/alert-self-fix.yml/dispatches"]
	assert self_fix["inputs"]["main_commit"] == "a" * 40 and self_fix["inputs"]["stable_hotfix"] == "true" and self_fix["inputs"]["fingerprint"] == fp
	assert posts[f"repos/{SELF}/actions/workflows/test-and-mark-stable.yml/dispatches"] == {"ref": "refs/heads/stable", "inputs": {"skip_e2e": "false"}}
	files = harness.inbox_files()
	assert "stable_hotfix/main-pr-5.json" in files and "stable_hotfix/gate-pr-9.json" in files
	gh_log = (harness.logs / "gh.log").read_text(encoding="utf-8")
	assert gh_log.count("api graphql") == 1 and "pullRequest(number: 6)" not in gh_log
	# Second run: only the gate is pending; a failed gate run escalates.
	dispatched = json.loads(_git(tmp_path, "--git-dir", str(harness.origin), "show", "ai/alert-inbox:stable_hotfix/gate-pr-9.json"))["dispatched_at"]
	later = (at.parse_time(dispatched) + datetime.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
	earlier = (at.parse_time(dispatched) + datetime.timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
	# A successful run on another commit (a promote dispatch) is not this hotfix's gate.
	(harness.logs / "runs.json").write_text(json.dumps({"workflow_runs": [
		{"id": 2, "created_at": earlier, "status": "completed", "conclusion": "success", "head_branch": "stable", "head_sha": "f" * 40},
		{"id": 1, "created_at": later, "status": "completed", "conclusion": "failure", "head_branch": "stable", "head_sha": "b" * 40},
	]}), encoding="utf-8")
	assert harness.run("fetch", env).returncode == 0
	result = harness.run("hotfix-scan", env)
	assert "hotfix_scan kind=gate_result pr=9 outcome=failed" in result.stdout, result.stdout + result.stderr
	assert harness.telegram_count() == 1 and len(harness.posts()) == 2
	assert "stable_hotfix/gate-result-pr-9.json" in harness.inbox_files()
	# Third run: nothing left.
	assert harness.run("fetch", env).returncode == 0
	assert "hotfix_scan skip reason=nothing_pending" in harness.run("hotfix-scan", env).stdout


def test_hotfix_scan_is_off_by_default(tmp_path: Path) -> None:
	harness = _route_harness(tmp_path, [])
	env = harness.env(**LIVE)
	assert harness.run("fetch", env).returncode == 0
	assert "hotfix_scan skip reason=disabled" in harness.run("hotfix-scan", env).stdout


def test_hotfix_scan_closed_unmerged_main_pr_escalates(tmp_path: Path) -> None:
	harness = _route_harness(tmp_path, [], self_fix_workflow=True)
	fp = "e" * 64
	_seed_inbox(harness, tmp_path, {"self_fix/pr-5.json": {"pr": 5, "fingerprint": fp, "stable_hotfix": True, "diagnosis": {"fingerprint": fp}}})
	(harness.logs / "prs.json").write_text(json.dumps({"data": {"repository": {"p5": {"state": "CLOSED", "merged": False, "baseRefName": "main"}}}}), encoding="utf-8")
	env = harness.env(ALERT_TRIAGE_STABLE_HOTFIX_ENABLED="true", **LIVE)
	harness.run("fetch", env)
	result = harness.run("hotfix-scan", env)
	assert "hotfix_scan kind=main_merged pr=5 outcome=abandoned" in result.stdout
	assert harness.posts() == [] and harness.telegram_count() == 1


def test_hotfix_scan_gate_marker_records_the_stable_tip_read_at_dispatch(tmp_path: Path) -> None:
	# The gate runs on refs/heads/stable: when stable moved after the merge, the
	# run's head_sha is the tip, not the PR's merge commit.
	pending = {"main": [], "stable": [9], "gate": [], "query": "q"}
	prs = {"data": {"repository": {"p9": {"merged": True, "baseRefName": "stable", "mergeCommit": {"oid": "b" * 40}}}}}
	kwargs = {"pending": pending, "prs": prs, "runs": None, "default_branch": "main", "dry_run": False, "run_id": "7", "run_url": "u", "now": NOW}
	at.hotfix_scan_decide(tmp_path / "a", tmp_path / "wa", stable_tip="c" * 40, **kwargs)
	assert json.loads((tmp_path / "a" / "stable_hotfix" / "gate-pr-9.json").read_text(encoding="utf-8"))["stable_commit"] == "c" * 40
	# No tip read: the merge commit is the fallback.
	at.hotfix_scan_decide(tmp_path / "b", tmp_path / "wb", **kwargs)
	assert json.loads((tmp_path / "b" / "stable_hotfix" / "gate-pr-9.json").read_text(encoding="utf-8"))["stable_commit"] == "b" * 40


# --- workflow contract ----------------------------------------------------------------


def test_triage_workflow_passes_the_new_switches_with_safe_defaults() -> None:
	text = (REPO_ROOT / ".github" / "workflows" / "alert-triage.yml").read_text(encoding="utf-8")
	assert "ALERT_TRIAGE_AUTO_ROLLBACK_ENABLED: ${{ vars.ALERT_TRIAGE_AUTO_ROLLBACK_ENABLED || 'false' }}" in text
	assert "ALERT_TRIAGE_STABLE_HOTFIX_ENABLED: ${{ vars.ALERT_TRIAGE_STABLE_HOTFIX_ENABLED || 'false' }}" in text
	assert "ALERT_TRIAGE_FLEET_MIN_REPOS: ${{ vars.ALERT_TRIAGE_FLEET_MIN_REPOS || '3' }}" in text
	assert "ALERT_TRIAGE_FLEET_WINDOW_MINUTES: ${{ vars.ALERT_TRIAGE_FLEET_WINDOW_MINUTES || '120' }}" in text
	scan = text.split("- name: Stable hotfix scan", 1)[1]
	assert "run: bash scripts/alert_triage_route.sh hotfix-scan" in scan and "secrets.GH_PAT" not in scan
	assert text.index("- name: Route and record") < text.index("- name: Stable hotfix scan")
	script = (REPO_ROOT / "scripts" / "alert_triage_route.sh").read_text(encoding="utf-8")
	assert '"${ALERT_TRIAGE_AUTO_ROLLBACK_ENABLED:-false}"' in script and '"${ALERT_TRIAGE_STABLE_HOTFIX_ENABLED:-false}"' in script
	assert '{"skip_e2e": "false"}' in (REPO_ROOT / "scripts" / "alert_triage.py").read_text(encoding="utf-8")
	assert subprocess.run(["bash", "-n", str(REPO_ROOT / "scripts" / "alert_triage_route.sh")], check=False).returncode == 0
