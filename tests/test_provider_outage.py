"""Model-provider outage handling (issue #6633, re-issue of #5773).

Covers the classifier and live probe, the identical-failure cap / streak
exemption for `provider_unavailable`, the ai:provider-outage tracker, and an
end-to-end replay of the 2026-09-30 OpenRouter credit outage: no cap, no
label, one alert, then re-dispatch and marker-backed clean-up on recovery.
"""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import provider_outage as po  # noqa: E402
import workflow_failure_heal as wfh  # noqa: E402

LOGIN = "pipeline-bot"
REPO = "o/r"
HEAD = "a" * 40
FP = "b" * 64


def _marker(reason: str, run: int, head: str = HEAD, fp: str = FP) -> str:
	return wfh.render_failure_marker(head, reason, fp, False, str(run))


def _comment(body: str, *, login: str = LOGIN, created: str = "2026-09-30T18:00:00Z") -> dict:
	return {"user": {"login": login}, "author": {"login": login}, "body": body, "created_at": created, "createdAt": created}


# ---------------------------------------------------------------------------
# Classifier and probe
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
	("line", "status"),
	[
		("LLM keyword extraction failed on attempt 1/3: HTTP Error 402: Payment Required", "402"),
		("error: Insufficient credits. Add more using https://openrouter.ai/settings/credits", "402"),
		('{"error":{"code":402,"message":"Insufficient credits"}}', "402"),
		("HTTP Error 401: Unauthorized", "401"),
		("HTTP 429 Too Many Requests", "429"),
		('{"error":{"code":503,"message":"upstream"}}', "5xx"),
		("HTTP Error 502: Bad Gateway", "5xx"),
	],
)
def test_classifier_recognises_provider_errors(line: str, status: str) -> None:
	assert po.provider_failure_status([line]) == {"provider": "openrouter", "status": status}


def test_classifier_ignores_untrusted_and_diff_lines() -> None:
	text = "UNTRUSTED_DATA: HTTP Error 402: Payment Required\n+ raise Error('402 Payment Required')\n- insufficient credits\n"
	assert po.provider_failure_status([text]) is None
	assert po.provider_failure_status(["all good"]) is None


def test_classify_requires_a_failing_probe() -> None:
	texts = ["HTTP Error 402: Payment Required"]
	assert po.classify(texts, lambda: {"outcome": "up", "status": "200"})["reason"] == "none"
	assert po.classify(texts, lambda: {"outcome": "unknown", "status": "network"})["reason"] == "none"
	result = po.classify(texts, lambda: {"outcome": "down", "status": "402"})
	assert result == {"reason": "provider_unavailable", "provider": "openrouter", "status": "402"}
	assert po.classify(["nothing"], lambda: pytest.fail("probe must not run without evidence"))["reason"] == "none"


def test_probe_openrouter_outcomes() -> None:
	def http_factory(key_code: int, key_body: dict, completion_code: int):
		def http(method, url, headers, body):
			assert headers["Authorization"] == "Bearer sk-test"
			if method == "GET":
				return key_code, json.dumps(key_body).encode()
			return completion_code, b"{}"
		return http

	assert po.probe_openrouter("sk-test", "m", http_factory(200, {"data": {"limit_remaining": None}}, 200))["outcome"] == "up"
	assert po.probe_openrouter("sk-test", "m", http_factory(200, {"data": {"limit_remaining": 0}}, 200)) == {"outcome": "down", "status": "402"}
	assert po.probe_openrouter("sk-test", "m", http_factory(401, {}, 200)) == {"outcome": "down", "status": "401"}
	assert po.probe_openrouter("sk-test", "m", http_factory(200, {}, 402)) == {"outcome": "down", "status": "402"}
	assert po.probe_openrouter("sk-test", "m", http_factory(200, {}, 503)) == {"outcome": "down", "status": "5xx"}
	assert po.probe_openrouter("", "m")["outcome"] == "unknown"

	def boom(*_args):
		raise OSError("network")

	assert po.probe_openrouter("sk-test", "m", boom)["outcome"] == "unknown"


def test_classify_cli_never_prints_key(tmp_path: Path) -> None:
	log = tmp_path / "r.log"
	log.write_text("HTTP Error 402: Payment Required\n")
	cache = tmp_path / "probe.json"
	cache.write_text(json.dumps({"outcome": "down", "status": "402"}))
	result = subprocess.run(
		[sys.executable, str(REPO_ROOT / "scripts" / "provider_outage.py"), "classify", "--log-file", str(log), "--probe-cache", str(cache)],
		capture_output=True, text=True, check=True, env={"PATH": "/usr/bin:/bin", "OPENROUTER_API_KEY": "sk-secret-value"},
	)
	assert result.stdout.splitlines()[0] == "reason=provider_unavailable provider=openrouter status=402"
	assert "sk-secret-value" not in result.stdout + result.stderr


# ---------------------------------------------------------------------------
# Cap and streak exemption
# ---------------------------------------------------------------------------


def test_provider_markers_do_not_raise_identical_failure_count() -> None:
	comments = [_comment(f"**AI review/autofix paused — model provider unavailable**\n\n{_marker('provider_unavailable', run)}") for run in range(1, 6)]
	result = wfh.count_identical_failures(comments, head_sha=HEAD, author_login=LOGIN)
	assert result["count"] == 0
	assert result["cap_applied"] is False


def test_provider_markers_do_not_break_real_failure_run() -> None:
	comments = [
		_comment(_marker("workflow_failure", 1)),
		_comment(_marker("provider_unavailable", 2)),
		_comment(_marker("workflow_failure", 3)),
	]
	result = wfh.count_identical_failures(comments, head_sha=HEAD, author_login=LOGIN)
	assert result["count"] == 2
	assert result["reason"] == "workflow_failure"


def test_streak_skips_provider_comments() -> None:
	comments = [
		_comment("**AI review/autofix failed — needs human intervention**"),
		_comment("**AI review/autofix paused — model provider unavailable**\n\n" + _marker("provider_unavailable", 9)),
	]
	assert wfh.count_autofix_failure_streak(comments) == 1


def test_fingerprint_cli_names_provider_unavailable(tmp_path: Path) -> None:
	result = subprocess.run(
		[sys.executable, str(REPO_ROOT / "scripts" / "workflow_failure_heal.py"), "autofix-failure-fingerprint", "--failure-reason", "provider_unavailable", "--head-sha", HEAD, "--run-id", "7"],
		capture_output=True, text=True, check=True,
	)
	assert "reason=provider_unavailable" in result.stdout
	assert "reason=provider_unavailable fp=" in result.stdout


# ---------------------------------------------------------------------------
# Fake GitHub
# ---------------------------------------------------------------------------


class FakeGitHub:
	def __init__(self) -> None:
		self.repository = REPO
		self.issues: dict[int, dict] = {}
		self.next_number = 1000
		self.prs: list[dict] = []
		self.dispatched: list[int] = []
		self.fail_dispatch: set[int] = set()
		self.reruns: list[int] = []
		self.removed: list[int] = []

	def login(self) -> str:
		return LOGIN

	def list_issues(self, label: str):
		return [
			{"number": n, "body": i["body"], "user": {"login": i["author"]}, "created_at": i["created_at"]}
			for n, i in sorted(self.issues.items()) if i["state"] == "open" and label in i["labels"]
		]

	def create_issue(self, title: str, body: str):
		self.next_number += 1
		self.issues[self.next_number] = {"title": title, "body": body, "labels": {po.TRACKER_LABEL}, "state": "open", "author": LOGIN, "comments": [], "created_at": "2026-09-30T17:20:00Z"}
		return self.next_number

	def ensure_label(self) -> None:
		pass

	def close_issue(self, number: int) -> bool:
		self.issues[number]["state"] = "closed"
		return True

	def patch_body(self, number: int, body: str) -> bool:
		self.issues[number]["body"] = body
		return True

	def comment(self, number: int, body: str) -> bool:
		self.issues.setdefault(number, {"body": "", "labels": set(), "state": "open", "author": "x", "comments": [], "created_at": ""})
		self.issues[number]["comments"].append(_comment(body, created="2026-09-30T17:30:00Z"))
		return True

	def comments(self, number: int):
		return list(self.issues.get(number, {}).get("comments", []))

	def pr_page(self, cursor: str):
		return {"defaultBranchRef": {"name": "main"}, "pullRequests": {"nodes": self.prs, "pageInfo": {"hasNextPage": False}}}

	def dispatch(self, workflow: str, ref: str, pr_number: int) -> bool:
		assert ref == "main"
		if pr_number in self.fail_dispatch:
			return False
		self.dispatched.append(pr_number)
		return True

	def remove_label(self, number: int, label: str) -> bool:
		self.issues[number]["labels"].discard(label)
		self.removed.append(number)
		return True

	def rerun_failed_jobs(self, run_id: int) -> bool:
		self.reruns.append(run_id)
		return True


def test_tracker_opens_once_and_trusts_only_pipeline_author() -> None:
	gh = FakeGitHub()
	gh.issues[5] = {"body": "<!-- ai:provider-outage:v1 kind=outage provider=openrouter status=402 opened_at=2026-09-30T00:00:00Z -->", "labels": {po.TRACKER_LABEL}, "state": "open", "author": "outsider", "comments": [], "created_at": ""}
	first = po.open_tracker(gh, kind="outage", provider="openrouter", status="402", settle_secs=0)
	second = po.open_tracker(gh, kind="outage", provider="openrouter", status="402", settle_secs=0)
	assert first["outcome"] == "opened" and first["alert"] is True
	assert second["outcome"] == "already_open" and second["alert"] is False
	assert second["number"] == first["number"] != 5


def test_capacity_tracker_never_pauses(tmp_path: Path) -> None:
	gh = FakeGitHub()
	po.open_tracker(gh, kind="capacity", provider="claude-pool", status="all_gated", settle_secs=0)
	out = tmp_path / "out"
	values = po.sweep(gh, probe=lambda: pytest.fail("no outage tracker, no probe"), output_path=str(out), alert_out=None)
	assert values["paused"] == "false" and values["capacity_open"] == "true"
	assert po.close_tracker(gh, kind="capacity", alert_out=None) == "closed"


# ---------------------------------------------------------------------------
# 2026-09-30 replay
# ---------------------------------------------------------------------------


def _replay_fixture() -> tuple[FakeGitHub, list[int]]:
	gh = FakeGitHub()
	alerts = 0
	for pr in range(4000, 4035):
		head = f"{pr:040x}"
		comments = [_comment(f"**AI review/autofix paused — model provider unavailable**\n\n{_marker('provider_unavailable', pr * 10 + attempt, head=head)}") for attempt in range(4)]
		cap = wfh.count_identical_failures(comments, head_sha=head, author_login=LOGIN)
		assert cap["count"] == 0  # no cap
		if po.open_tracker(gh, kind="outage", provider="openrouter", status="402", settle_secs=0, now=dt.datetime(2026, 9, 30, 17, 20, tzinfo=dt.timezone.utc))["alert"]:
			alerts += 1
		gh.prs.append({"number": pr, "isDraft": False, "headRefOid": head, "comments": {"nodes": comments, "pageInfo": {"hasPreviousPage": False}}})
	assert alerts == 1  # one alert for 35 failing PRs
	# A PR whose newest current-head marker is a real failure is not resumed.
	gh.prs[0]["comments"]["nodes"].append(_comment(_marker("workflow_failure", 1, head=gh.prs[0]["headRefOid"])))
	# A PR with a later editor summary is not resumed.
	gh.prs[1]["comments"]["nodes"].append(_comment("AI autofix editor summary"))
	# Labels: one applied during the outage (marker-backed), one applied for a
	# real defect without a marker, one marker superseded by a cap.
	gh.issues[700] = {"body": "", "labels": {po.REVIEW_BLOCKED_LABEL}, "state": "open", "author": "h", "comments": [], "created_at": ""}
	po.mark_label(gh, item=700, pr=4005, head=gh.prs[5]["headRefOid"], run="1")
	gh.issues[701] = {"body": "", "labels": {po.REVIEW_BLOCKED_LABEL}, "state": "open", "author": "h", "comments": [], "created_at": ""}
	gh.issues[702] = {"body": "", "labels": {po.REVIEW_BLOCKED_LABEL}, "state": "open", "author": "h", "comments": [], "created_at": ""}
	po.mark_label(gh, item=702, pr=702, head="", run="")
	gh.issues[702]["comments"].append(_comment("<!-- review-autofix-failure-cap:v1 head=" + HEAD + " -->", created="2026-09-30T19:00:00Z"))
	gh.issues[4005] = {"body": "", "labels": set(), "state": "open", "author": "h", "comments": [], "created_at": ""}
	tracker = po.find_trackers(gh, "outage")[0]["number"]
	gh.comment(tracker, "<!-- ai:provider-outage-release-run:v1 run=36776000001 workflow=Test_and_mark_stable -->")
	return gh, [pr for pr in range(4002, 4035)]


def test_replay_pauses_while_provider_down(tmp_path: Path) -> None:
	gh, _ = _replay_fixture()
	values = po.sweep(gh, probe=lambda: {"outcome": "down", "status": "402"}, output_path=str(tmp_path / "o"), alert_out=None)
	assert values["paused"] == "true"
	assert gh.dispatched == [] and gh.removed == []
	assert "paused=true" in (tmp_path / "o").read_text()


def test_replay_recovery_resumes_and_cleans_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv("PROVIDER_OUTAGE_RELEASE_RERUN_ENABLED", raising=False)
	gh, expected = _replay_fixture()
	tracker = po.find_trackers(gh, "outage")[0]["number"]
	alert = tmp_path / "alert"
	values = po.sweep(gh, probe=lambda: {"outcome": "up", "status": "200"}, output_path=None, alert_out=str(alert))
	assert values["recovered"] == "true"
	assert sorted(gh.dispatched) == expected
	assert gh.removed == [700]  # only the marker-backed outage label
	assert gh.issues[701]["labels"] == {po.REVIEW_BLOCKED_LABEL}
	assert gh.issues[702]["labels"] == {po.REVIEW_BLOCKED_LABEL}
	assert gh.reruns == []  # release re-run is opt-in
	assert gh.issues[tracker]["state"] == "closed"
	summary = gh.issues[tracker]["comments"][-1]["body"]
	assert "not re-run (PROVIDER_OUTAGE_RELEASE_RERUN_ENABLED is off)" in summary
	assert alert.read_text().startswith("Model provider recovered")
	# Idempotent: a second tick finds no open tracker and does nothing.
	again = po.sweep(gh, probe=lambda: pytest.fail("no probe without a tracker"), output_path=None, alert_out=None)
	assert again["recovered"] == "false" and sorted(gh.dispatched) == expected


def test_release_rerun_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("PROVIDER_OUTAGE_RELEASE_RERUN_ENABLED", "true")
	gh, _ = _replay_fixture()
	gh.repository = po.SOURCE_REPO
	po.sweep(gh, probe=lambda: {"outcome": "up", "status": "200"}, output_path=None, alert_out=None)
	assert gh.reruns == [36776000001]


def test_partial_resume_continues_from_marker() -> None:
	gh, expected = _replay_fixture()
	gh.fail_dispatch = {4010}
	tracker = po.find_trackers(gh, "outage")[0]["number"]
	values = po.sweep(gh, probe=lambda: {"outcome": "up", "status": "200"}, output_path=None, alert_out=None)
	assert values["recovered"] == "false" and values["paused"] == "false"
	assert gh.issues[tracker]["state"] == "open"
	assert "4009" in po.parse_resume(gh.issues[tracker]["body"])["prs"]
	gh.fail_dispatch = set()
	first_round = list(gh.dispatched)
	po.sweep(gh, probe=lambda: {"outcome": "up", "status": "200"}, output_path=None, alert_out=None)
	assert gh.dispatched[len(first_round):] == [4010]
	assert gh.removed == [700]
	assert gh.issues[tracker]["state"] == "closed"


def test_label_marker_from_before_outage_is_ignored() -> None:
	opened = dt.datetime(2026, 9, 30, 17, 0, tzinfo=dt.timezone.utc)
	comments = [_comment("<!-- ai:provider-outage-label:v1 item=1 pr=1 head=none run=none -->", created="2026-09-01T00:00:00Z")]
	assert po.label_marker_still_valid(comments, login=LOGIN, not_before=opened - po.LABEL_MARKER_LEAD) is None
	forged = [_comment("<!-- ai:provider-outage-label:v1 item=1 pr=1 head=none run=none -->", login="outsider")]
	assert po.label_marker_still_valid(forged, login=LOGIN, not_before=None) is None


def test_failed_tracker_close_does_not_report_recovery(tmp_path: Path) -> None:
	gh, _ = _replay_fixture()
	tracker = po.find_trackers(gh, "outage")[0]["number"]
	gh.close_issue = lambda number: False  # type: ignore[method-assign]
	alert = tmp_path / "alert"
	values = po.sweep(gh, probe=lambda: {"outcome": "up", "status": "200"}, output_path=None, alert_out=str(alert))
	assert values["recovered"] == "false"
	assert not alert.exists()
	assert gh.issues[tracker]["state"] == "open"


def test_label_marker_resume_dispatches_judge_failed_pr() -> None:
	gh, _ = _replay_fixture()
	gh.issues[703] = {"body": "", "labels": {po.REVIEW_BLOCKED_LABEL}, "state": "open", "author": "h", "comments": [], "created_at": ""}
	po.mark_label(gh, item=703, pr=703, head="", run="")
	po.sweep(gh, probe=lambda: {"outcome": "up", "status": "200"}, output_path=None, alert_out=None)
	assert 703 in gh.dispatched
	assert po.REVIEW_BLOCKED_LABEL not in gh.issues[703]["labels"]


def test_tracker_lookup_failure_pauses_only_on_down_probe() -> None:
	gh = FakeGitHub()
	gh.list_issues = lambda label: None  # type: ignore[method-assign]
	assert po.sweep(gh, probe=lambda: {"outcome": "down", "status": "402"}, output_path=None, alert_out=None)["paused"] == "true"
	assert po.sweep(gh, probe=lambda: {"outcome": "up", "status": "200"}, output_path=None, alert_out=None)["paused"] == "false"


def test_dispatch_honours_allow_workflow_edits(monkeypatch: pytest.MonkeyPatch) -> None:
	calls: list[list[str]] = []
	gh = po.GitHub(REPO)
	gh._run = lambda arguments: (calls.append(arguments), subprocess.CompletedProcess(arguments, 0, "", ""))[1]  # type: ignore[method-assign]
	monkeypatch.delenv("ALLOW_WORKFLOW_EDITS", raising=False)
	gh.dispatch("internal-review.yml", "main", 1)
	monkeypatch.setenv("ALLOW_WORKFLOW_EDITS", "true")
	gh.dispatch("internal-review.yml", "main", 2)
	assert "allow_workflow_edits=false" in calls[0] and "allow_workflow_edits=true" in calls[1]


def test_stale_probe_cache_is_re_probed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	import os as _os
	cache = tmp_path / "probe.json"
	cache.write_text(json.dumps({"outcome": "down", "status": "429"}))
	assert po.cached_probe(str(cache), lambda *_a: pytest.fail("fresh cache must not probe"))["outcome"] == "down"
	old = cache.stat().st_mtime - po.PROBE_CACHE_TTL_SECS - 10
	_os.utime(cache, (old, old))
	monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
	result = po.cached_probe(str(cache), lambda method, *_a: (200, b"{}"))
	assert result["outcome"] == "up"


# --- Claude capacity wait (issue #7251, capacity-wait Phase 1) -----------------

_CAPACITY_NOW = po.dt.datetime(2026, 10, 14, 3, 0, tzinfo=po.dt.timezone.utc)
_FALLBACK_BODY = (
	"<!-- ai:provider-outage:v1 kind=capacity provider=claude-pool status=all_gated opened_at=2026-10-14T03:00:00Z -->\n"
	"Every Claude pool account was at its usage gate (`all_gated`); roles fell back to codex/OpenCode. "
	"Reviews continue. This issue closes on the next run that gets a Claude account.\n\n"
	"<!-- ai:provider-outage-resume:v1 prs= labels= release_runs= -->\n"
)
_FALLBACK_ALERT = (
	"Claude pool capacity: every account is at its usage gate (all_gated) in o/r; "
	"roles fall back to codex/OpenCode. Tracker #7."
)


@pytest.mark.parametrize("value", ["false", "FALSE"])
def test_capacity_text_is_unchanged_while_wait_is_off(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
	monkeypatch.setenv("CLAUDE_POOL_CAPACITY_WAIT_ENABLED", value)
	assert po._capacity_wait_enabled() is False
	assert po.tracker_body("capacity", "claude-pool", "all_gated", _CAPACITY_NOW) == _FALLBACK_BODY
	assert po.open_alert_text("capacity", "claude-pool", "all_gated", "o/r", 7) == _FALLBACK_ALERT


@pytest.mark.parametrize("value", [None, "", "true", "True", "TRUE"])
def test_capacity_text_says_work_is_waiting_when_wait_is_on(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
	# On by default since issue #7370 (unset or empty).
	if value is None:
		monkeypatch.delenv("CLAUDE_POOL_CAPACITY_WAIT_ENABLED", raising=False)
	else:
		monkeypatch.setenv("CLAUDE_POOL_CAPACITY_WAIT_ENABLED", value)
	assert po._capacity_wait_enabled() is True
	body = po.tracker_body("capacity", "claude-pool", "all_gated", _CAPACITY_NOW)
	assert body.startswith("<!-- ai:provider-outage:v1 kind=capacity provider=claude-pool status=all_gated ")
	assert "work is waiting, not falling back" in body and "resumed hourly" in body
	assert "fell back to codex" not in body
	alert = po.open_alert_text("capacity", "claude-pool", "all_gated", "o/r", 7)
	assert "work is waiting, not falling back" in alert and "Tracker #7." in alert
	# The outage text never depends on the capacity-wait switch.
	monkeypatch.setenv("CLAUDE_POOL_CAPACITY_WAIT_ENABLED", "false")
	outage_off = po.tracker_body("outage", "openrouter", "402", _CAPACITY_NOW)
	monkeypatch.setenv("CLAUDE_POOL_CAPACITY_WAIT_ENABLED", value or "")
	assert po.tracker_body("outage", "openrouter", "402", _CAPACITY_NOW) == outage_off


def test_invalid_capacity_wait_value_is_off_with_a_warning(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
	monkeypatch.setenv("CLAUDE_POOL_CAPACITY_WAIT_ENABLED", "yes")
	assert po._capacity_wait_enabled() is False
	assert "invalid CLAUDE_POOL_CAPACITY_WAIT_ENABLED" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Claude key broker outage (issue #12038)
# ---------------------------------------------------------------------------

REFUSED_LINE = "2026-12-25T21:02:00Z ::error::AI_ENGINE_FALLBACK_REFUSED role=RB_JUDGE reason=no_credential"
BROKER_OPENED = dt.datetime(2026, 9, 30, 17, 20, tzinfo=dt.timezone.utc)


@pytest.mark.parametrize("code", ["000", "429", "503"])
def test_broker_unavailable_codes_classify_as_outage(code: str, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
	result = po.classify([f"CLAUDE_POOL broker_unavailable code={code}\n{REFUSED_LINE}\n"], lambda: pytest.fail("no OpenRouter probe for a broker outage"), pool_reason=f"broker_unavailable_{code}")
	assert result == {"reason": "provider_unavailable", "provider": "claude-broker", "status": f"broker_{code}"}
	log = tmp_path / "judge.log"
	log.write_text(REFUSED_LINE + "\n", encoding="utf-8")
	reason = tmp_path / "claude-pool-reason"
	reason.write_text(f"broker_unavailable_{code}\n", encoding="utf-8")
	capsys.readouterr()
	assert po.main(["classify", "--log-file", str(log), "--pool-reason-file", str(reason)]) == 0
	assert capsys.readouterr().out.splitlines()[0] == f"reason=provider_unavailable provider=claude-broker status=broker_{code}"


@pytest.mark.parametrize("pool_reason", ["broker_refused_403", "broker_not_configured", "oidc_unavailable", "broker_unavailable_401", "all_gated", ""])
def test_broker_final_reasons_stay_final(pool_reason: str, tmp_path: Path) -> None:
	result = po.classify([REFUSED_LINE], lambda: pytest.fail("no evidence, no probe"), pool_reason=pool_reason)
	assert result["reason"] == "none"
	# The refusal line alone, or framed as untrusted PR data, never counts.
	assert po.broker_outage_status([f"UNTRUSTED_DATA: {REFUSED_LINE}", f"+{REFUSED_LINE}"], "broker_unavailable_429") is None
	assert po.broker_outage_status(["CLAUDE_POOL broker_unavailable code=429"], "broker_unavailable_429") is None
	# Missing, symlinked and non-regular reason files count as no reason.
	assert po.read_pool_reason(str(tmp_path / "missing")) == ""
	target = tmp_path / "target"
	target.write_text("broker_unavailable_429\n", encoding="utf-8")
	link = tmp_path / "link"
	link.symlink_to(target)
	assert po.read_pool_reason(str(link)) == ""
	assert po.read_pool_reason(str(tmp_path)) == ""
	assert po.read_pool_reason(str(target)) == "broker_unavailable_429"


class BrokerFakeGitHub(FakeGitHub):
	def __init__(self) -> None:
		super().__init__()
		self.added: list[tuple[int, str]] = []
		self.tracker_listings = 0
		self.fail_add: set[int] = set()
		self.fail_patch = False

	def patch_body(self, number: int, body: str) -> bool:
		return False if self.fail_patch else super().patch_body(number, body)

	def list_issues(self, label: str):
		if label == po.TRACKER_LABEL:
			self.tracker_listings += 1
		return super().list_issues(label)

	def add_label(self, number: int, label: str) -> bool:
		if number in self.fail_add:
			return False
		self.issues.setdefault(number, {"body": "", "labels": set(), "state": "open", "author": "h", "comments": [], "created_at": ""})
		self.issues[number]["labels"].add(label)
		self.added.append((number, label))
		return True


def _broker_fixture() -> tuple[BrokerFakeGitHub, int]:
	gh = BrokerFakeGitHub()
	opened = po.open_tracker(gh, kind="outage", provider="claude-broker", status="broker_429", settle_secs=0, now=BROKER_OPENED)
	assert opened["outcome"] == "opened"
	gh.issues[700] = {"body": "", "labels": {po.REVIEW_BLOCKED_LABEL}, "state": "open", "author": "h", "comments": [], "created_at": ""}
	gh.issues[4005] = {"body": "", "labels": set(), "state": "open", "author": "h", "comments": [], "created_at": ""}
	po.mark_label(gh, item=700, pr=4005, head=HEAD, run="1", provider="claude-broker")
	return gh, opened["number"]


def _capacity_resume(gh: FakeGitHub, tmp_path: Path, available: bool, now: dt.datetime, tag: str = "") -> dict:
	return po.capacity_resume(
		gh, pool_available=available, items_out=str(tmp_path / f"items{tag}.json"), alert_out=str(tmp_path / f"alert{tag}.txt"),
		max_dispatch=50, workflow="internal-review.yml", cap_alert_out=str(tmp_path / f"cap{tag}.txt"), now=now,
	)


def test_open_tracker_separates_broker_and_openrouter() -> None:
	gh, broker = _broker_fixture()
	openrouter = po.open_tracker(gh, kind="outage", provider="openrouter", status="402", settle_secs=0)
	assert openrouter["outcome"] == "opened" and openrouter["number"] != broker
	again = po.open_tracker(gh, kind="outage", provider="claude-broker", status="broker_503", settle_secs=0)
	assert again["outcome"] == "already_open" and again["number"] == broker
	assert "Claude key broker unavailable" in gh.issues[broker]["body"]


def test_sweep_pauses_broker_tracker_without_openrouter_probe(tmp_path: Path) -> None:
	gh, broker = _broker_fixture()
	out = tmp_path / "out"
	values = po.sweep(gh, probe=lambda: pytest.fail("the OpenRouter probe says nothing about the broker"), output_path=str(out), alert_out=None)
	assert values["paused"] == "true" and values["outage_open"] == "true"
	assert gh.dispatched == [] and gh.removed == []
	assert gh.issues[broker]["state"] == "open"


def test_capacity_resume_waits_while_broker_down(tmp_path: Path) -> None:
	gh, broker = _broker_fixture()
	_capacity_resume(gh, tmp_path, False, BROKER_OPENED + dt.timedelta(hours=2))
	assert gh.dispatched == [] and gh.removed == [] and gh.added == []
	assert gh.issues[broker]["state"] == "open"
	assert po.WAIT_PROBE_RE.search(gh.issues[broker]["body"])
	assert not (tmp_path / "cap.txt").exists()


def test_capacity_resume_recovers_broker_outage_tracker(tmp_path: Path) -> None:
	gh, broker = _broker_fixture()
	gh.tracker_listings = 0
	_capacity_resume(gh, tmp_path, True, BROKER_OPENED + dt.timedelta(hours=2))
	assert gh.tracker_listings == 1  # one listing serves both tracker kinds
	assert gh.dispatched == [4005]
	assert gh.removed == [700] and po.REVIEW_BLOCKED_LABEL not in gh.issues[700]["labels"]
	assert gh.issues[broker]["state"] == "closed"
	assert (tmp_path / "alert.txt").read_text(encoding="utf-8").startswith("Claude key broker recovered")
	assert not (tmp_path / "cap.txt").exists()


def test_broker_cap_alerts_once_after_24h(tmp_path: Path) -> None:
	gh, broker = _broker_fixture()
	capacity = po.open_tracker(gh, kind="capacity", provider="claude-broker", status="broker_429", settle_secs=0, now=BROKER_OPENED)["number"]
	gh.comment(capacity, "<!-- ai:claude-capacity-wait-item:v1 kind=issue item=55 workflow=plan.yml run=9 role=PLAN -->")
	gh.issues[55] = {"body": "", "labels": {po.CAPACITY_WAIT_LABEL}, "state": "open", "author": "h", "comments": [], "created_at": ""}
	later = BROKER_OPENED + dt.timedelta(hours=25)
	_capacity_resume(gh, tmp_path, False, later)
	assert sorted(gh.added) == [(55, po.NEEDS_HUMAN_LABEL), (4005, po.NEEDS_HUMAN_LABEL)]
	assert po.CAPACITY_WAIT_LABEL not in gh.issues[55]["labels"]
	cap_alert = (tmp_path / "cap.txt").read_text(encoding="utf-8")
	assert "after 24 h" in cap_alert and cap_alert.count("\n") == 2  # one line per tracker
	assert po.CAP_MARKER_RE.search(gh.issues[broker]["body"]) and po.CAP_MARKER_RE.search(gh.issues[capacity]["body"])
	# A second pass while the broker is still down alerts nothing more.
	_capacity_resume(gh, tmp_path, False, later + dt.timedelta(hours=1), tag="2")
	assert not (tmp_path / "cap2.txt").exists() and len(gh.added) == 2
	# Recovery closes both trackers without resuming the capped items.
	_capacity_resume(gh, tmp_path, True, later + dt.timedelta(hours=2), tag="3")
	assert gh.dispatched == [] and 700 not in gh.removed
	assert gh.issues[broker]["state"] == "closed" and gh.issues[capacity]["state"] == "closed"
	assert gh.issues[55]["comments"] == []  # no replay


def test_cap_skips_claude_pool_trackers(tmp_path: Path) -> None:
	gh = BrokerFakeGitHub()
	capacity = po.open_tracker(gh, kind="capacity", provider="claude-pool", status="all_gated", settle_secs=0, now=BROKER_OPENED)["number"]
	gh.comment(capacity, "<!-- ai:claude-capacity-wait-item:v1 kind=issue item=55 workflow=plan.yml run=9 role=PLAN -->")
	_capacity_resume(gh, tmp_path, False, BROKER_OPENED + dt.timedelta(days=3))
	assert gh.added == [] and not (tmp_path / "cap.txt").exists()
	assert not po.CAP_MARKER_RE.search(gh.issues[capacity]["body"])


def test_capacity_trackers_split_by_provider_family() -> None:
	gh = BrokerFakeGitHub()
	pool = po.open_tracker(gh, kind="capacity", provider="claude-pool", status="all_gated", settle_secs=0)["number"]
	broker = po.open_tracker(gh, kind="capacity", provider="claude-broker", status="broker_429", settle_secs=0)["number"]
	assert pool != broker
	assert po.open_tracker(gh, kind="capacity", provider="claude-pool", status="all_usage_limit", settle_secs=0)["number"] == pool
	assert po.open_tracker(gh, kind="capacity", provider="claude-broker", status="broker_503", settle_secs=0)["number"] == broker


def test_broker_and_openrouter_outages_each_resume_only_their_own_items(tmp_path: Path) -> None:
	gh, broker = _broker_fixture()
	openrouter = po.open_tracker(gh, kind="outage", provider="openrouter", status="402", settle_secs=0, now=BROKER_OPENED)["number"]
	gh.issues[701] = {"body": "", "labels": {po.REVIEW_BLOCKED_LABEL}, "state": "open", "author": "h", "comments": [], "created_at": ""}
	po.mark_label(gh, item=701, pr=4006, head=HEAD, run="2")
	gh.issues[4006] = {"body": "", "labels": set(), "state": "open", "author": "h", "comments": [], "created_at": ""}
	head = "c" * 40
	gh.prs.append({"number": 5000, "isDraft": False, "headRefOid": head, "comments": {"nodes": [_comment(_marker("provider_unavailable", 1, head=head))], "pageInfo": {"hasPreviousPage": False}}})
	# OpenRouter recovers while the broker is still down: its own items only, the sweep stays paused.
	values = po.sweep(gh, probe=lambda: {"outcome": "up", "status": "200"}, output_path=str(tmp_path / "out"), alert_out=str(tmp_path / "sweep-alert.txt"))
	assert values["paused"] == "true" and values["recovered"] == "true"
	assert sorted(gh.dispatched) == [4006, 5000] and gh.removed == [701]
	assert gh.issues[openrouter]["state"] == "closed" and gh.issues[broker]["state"] == "open"
	# The broker then answers: only the broker-marked PR, no failure-marker scan.
	gh.dispatched.clear()
	gh.prs[0]["comments"]["nodes"].append(_comment(_marker("provider_unavailable", 2, head=head)))
	_capacity_resume(gh, tmp_path, True, BROKER_OPENED + dt.timedelta(hours=2))
	assert gh.dispatched == [4005] and gh.removed == [701, 700]
	assert gh.issues[broker]["state"] == "closed"


def test_broker_cap_writes_no_marker_without_items_and_retries_failed_labels(tmp_path: Path) -> None:
	gh = BrokerFakeGitHub()
	capacity = po.open_tracker(gh, kind="capacity", provider="claude-broker", status="broker_429", settle_secs=0, now=BROKER_OPENED)["number"]
	later = BROKER_OPENED + dt.timedelta(hours=25)
	_capacity_resume(gh, tmp_path, False, later)
	assert not po.CAP_MARKER_RE.search(gh.issues[capacity]["body"]) and not (tmp_path / "cap.txt").exists()
	gh.comment(capacity, "<!-- ai:claude-capacity-wait-item:v1 kind=issue item=55 workflow=plan.yml run=9 role=PLAN -->")
	gh.issues[55] = {"body": "", "labels": {po.CAPACITY_WAIT_LABEL}, "state": "open", "author": "h", "comments": [], "created_at": ""}
	gh.fail_add = {55}
	_capacity_resume(gh, tmp_path, False, later + dt.timedelta(hours=1), tag="2")
	assert not po.CAP_MARKER_RE.search(gh.issues[capacity]["body"]) and not (tmp_path / "cap2.txt").exists()
	gh.fail_add = set()
	_capacity_resume(gh, tmp_path, False, later + dt.timedelta(hours=2), tag="3")
	assert gh.added == [(55, po.NEEDS_HUMAN_LABEL)]
	body = gh.issues[capacity]["body"]
	assert "items=55 -->" in body and "done=issue:55:9" in body
	assert "after 24 h" in (tmp_path / "cap3.txt").read_text(encoding="utf-8")
	# A wait that joins after the cap is handed over too, without a second alert.
	gh.comment(capacity, "<!-- ai:claude-capacity-wait-item:v1 kind=issue item=56 workflow=plan.yml run=10 role=PLAN -->")
	_capacity_resume(gh, tmp_path, False, later + dt.timedelta(hours=3), tag="4")
	assert (56, po.NEEDS_HUMAN_LABEL) in gh.added and not (tmp_path / "cap4.txt").exists()
	assert "items=55,56 -->" in gh.issues[capacity]["body"]


def test_failed_cap_write_is_recorded_before_recovery_resumes(tmp_path: Path) -> None:
	# The labels land but the cap PATCH fails; the broker then answers. The
	# handed-over items must stay with the person (no dispatch, no replay).
	gh, broker = _broker_fixture()
	capacity = po.open_tracker(gh, kind="capacity", provider="claude-broker", status="broker_429", settle_secs=0, now=BROKER_OPENED)["number"]
	gh.comment(capacity, "<!-- ai:claude-capacity-wait-item:v1 kind=issue item=55 workflow=plan.yml run=9 role=PLAN -->")
	gh.issues[55] = {"body": "", "labels": {po.CAPACITY_WAIT_LABEL}, "state": "open", "author": "h", "comments": [], "created_at": ""}
	later = BROKER_OPENED + dt.timedelta(hours=25)
	gh.fail_patch = True
	_capacity_resume(gh, tmp_path, False, later)
	assert sorted(gh.added) == [(55, po.NEEDS_HUMAN_LABEL), (4005, po.NEEDS_HUMAN_LABEL)]
	assert not po.CAP_MARKER_RE.search(gh.issues[broker]["body"]) and not (tmp_path / "cap.txt").exists()
	gh.fail_patch = False
	_capacity_resume(gh, tmp_path, True, later + dt.timedelta(hours=1), tag="2")
	assert gh.dispatched == [] and 700 not in gh.removed
	assert gh.issues[55]["comments"] == []  # no replay
	assert "items=4005 -->" in gh.issues[broker]["body"] and "items=55 -->" in gh.issues[capacity]["body"]
	assert "after 24 h" in (tmp_path / "cap2.txt").read_text(encoding="utf-8")
