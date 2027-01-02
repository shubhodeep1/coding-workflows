"""Unit tests for scripts/plan_autopilot.py (plan autopilot, issue #10091)."""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "plan_autopilot.py"
LINT = REPO_ROOT / "scripts" / "lint_pr_body_auto_close.py"

_spec = importlib.util.spec_from_file_location("plan_autopilot", SCRIPT)
pa = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(pa)

NOW = dt.datetime(2026, 11, 25, 12, 0, 0, tzinfo=dt.timezone.utc)
# Issue #12704: the default-branch tip the gate compares the checkout with.
TIP = "c" * 40
REGISTRY = """# Scripts Pending Removal

Intro.

## Entries

### `scripts/old_helper.sh`

- **Type:** single-use
- **Removal trigger:** after X

### `scripts/keep_me.sh`

- **Type:** long-running
- **Removal trigger:** permanent — review annually
"""


class FakeGh:
	def __init__(self, routes: dict[str, Any] | None = None) -> None:
		self.routes = routes or {}
		self.calls: list[tuple[str, str, Any]] = []

	def __call__(self, path: str, method: str = "GET", body: Any = None) -> Any:
		self.calls.append((method, path, body))
		for key, value in self.routes.items():
			k_method, _, k_path = key.partition(" ")
			if k_method == method and path.startswith(k_path):
				if isinstance(value, Exception):
					raise value
				return value(path, body) if callable(value) else value
		if method == "GET":
			return []
		return {}


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setenv("PLAN_AUTOPILOT_STATE_DIR", str(tmp_path / "state"))
	monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
	monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
	monkeypatch.setenv("HOME", str(tmp_path / "home"))
	monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
	monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
	monkeypatch.setattr(pa, "_sleep", lambda _s: None)
	# Issue #12704: the gate's checkouts in these tests are not git repos; by
	# default the checkout is the tip _gate_routes reports.
	monkeypatch.setattr(pa, "_git_head", lambda _workdir: TIP)


def _workdir(tmp_path: Path, wrapper: str = "ai-orchestrate.yml", plans: tuple[str, ...] = ("a.md", "b.md")) -> Path:
	work = tmp_path / "repo"
	(work / "docs" / "plans").mkdir(parents=True)
	(work / "docs" / "completed").mkdir(parents=True)
	for name in plans:
		(work / "docs" / "plans" / name).write_text(f"# Plan {name}\n\nGoal.\n", encoding="utf-8")
	if wrapper:
		(work / ".github" / "workflows").mkdir(parents=True)
		(work / ".github" / "workflows" / wrapper).write_text("name: x\n", encoding="utf-8")
	return work


def _git_repo(tmp_path: Path) -> Path:
	work = _workdir(tmp_path)
	(work / "docs" / "scripts-pending-removal.md").write_text(REGISTRY, encoding="utf-8")
	(work / "scripts").mkdir()
	(work / "scripts" / "old_helper.sh").write_text("echo old\n", encoding="utf-8")
	(work / "scripts" / "keep_me.sh").write_text("echo keep\n", encoding="utf-8")
	(work / "README.md").write_text("readme\n", encoding="utf-8")
	for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "-m", "init"]):
		subprocess.run(["git", "-C", str(work), *args], check=True, capture_output=True)
	return work


def _result(**overrides: Any) -> dict[str, Any]:
	base = {
		"classification": [{"path": "docs/plans/a.md", "status": "PARTIAL", "freshness": "CURRENT", "evidence": "x"}],
		"refreshed": [],
		"needs_decision": [],
		"applied_decisions": [],
		"archived": [],
		"removals": [],
		"kept_removals": [],
		"recommendation": {"kind": "none", "plans": [], "rationale": "r"},
		"summary": "s",
	}
	base.update(overrides)
	return base


def _stage(work: Path) -> list[dict[str, str]]:
	subprocess.run(["git", "-C", str(work), "add", "-A"], check=True)
	return pa.staged_changes(work)


def _check(work: Path, result: dict[str, Any], in_flight: list[str] | None = None) -> dict[str, list[str]]:
	changes = _stage(work)
	registry_new = (work / pa.REGISTRY_PATH).read_text(encoding="utf-8") if (work / pa.REGISTRY_PATH).exists() else None
	completed = {f"docs/completed/{p.name}" for p in (work / "docs" / "completed").glob("*.md")}
	return pa.check_diff(changes, result, in_flight or [], REGISTRY, registry_new, "changelog.d/plan-autopilot-20261125-abcdef0.md", completed)


# ---------------------------------------------------------------- gate

def _gate_routes(tracking=None, prs=None, runs=None, status=None, tip: Any = TIP) -> dict[str, Any]:
	return {
		"GET repos/o/r/issues?labels=ai:orchestrator-tracking": tracking or [],
		"GET repos/o/r/pulls?state=open": prs or [],
		"GET repos/o/r/actions/workflows/": {"workflow_runs": runs or []},
		"GET repos/o/r/issues?labels=ai:plan-autopilot": status or [],
		"GET repos/o/r/git/ref/heads/": tip if isinstance(tip, Exception) else {"object": {"sha": tip}},
	}


def test_gate_refuses_when_tracking_issue_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(pa, "gh_api", FakeGh(_gate_routes(tracking=[{"number": 5, "title": "p", "body": "docs/plans/a.md"}])))
	out = pa.run_gate("o/r", _workdir(tmp_path), 24, NOW)
	assert (out["proceed"], out["reason"], out["save_marker"]) == (False, "project_open", True)
	assert out["in_flight"] == ["docs/plans/a.md"]


def test_gate_refuses_while_maintenance_pr_open_and_flags_stale(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	prs = [{"number": 9, "head": {"ref": "ai/plan-autopilot-20261120-abcdef0", "repo": {"full_name": "o/r"}}, "base": {"ref": "main"}, "created_at": "2026-11-23T00:00:00Z"}]
	monkeypatch.setattr(pa, "gh_api", FakeGh(_gate_routes(prs=prs)))
	out = pa.run_gate("o/r", _workdir(tmp_path), 24, NOW)
	assert (out["reason"], out["stale_pr"], out["save_marker"]) == ("maintenance_pr_open", "9", True)


def test_gate_fresh_maintenance_pr_is_not_flagged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	prs = [{"number": 9, "head": {"ref": "ai/plan-autopilot-20261125-abcdef0", "repo": {"full_name": "o/r"}}, "created_at": "2026-11-25T11:00:00Z"}]
	monkeypatch.setattr(pa, "gh_api", FakeGh(_gate_routes(prs=prs)))
	out = pa.run_gate("o/r", _workdir(tmp_path), 24, NOW)
	assert out["reason"] == "maintenance_pr_open" and out["stale_pr"] == ""


def test_gate_ignores_fork_and_misnamed_maintenance_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	prs = [
		# A fork PR picks the branch name freely: never the maintenance PR.
		{"number": 20, "head": {"ref": "ai/plan-autopilot-20261120-abcdef0", "repo": {"full_name": "evil/r"}}, "created_at": "2026-11-20T00:00:00Z"},
		# A deleted fork has a null head.repo.
		{"number": 21, "head": {"ref": "ai/plan-autopilot-20261120-abcdef0", "repo": None}, "created_at": "2026-11-20T00:00:00Z"},
		# Same repository, but not a name branch_name() produces.
		{"number": 22, "head": {"ref": "ai/plan-autopilot-x", "repo": {"full_name": "o/r"}}, "created_at": "2026-11-20T00:00:00Z"},
	]
	monkeypatch.setattr(pa, "gh_api", FakeGh(_gate_routes(prs=prs)))
	out = pa.run_gate("o/r", _workdir(tmp_path), 24, NOW)
	assert out["proceed"] is True and out["stale_pr"] == ""
	assert pa.MAINTENANCE_BRANCH_RE.fullmatch(pa.branch_name("20261125", "abcdef0" + "1" * 33))
	# Same repository in a different case, with a collision suffix: still the maintenance PR.
	assert pa.is_maintenance_pr({"head": {"ref": "ai/plan-autopilot-20261120-abcdef0-2", "repo": {"full_name": "O/R"}}}, "o/r") is True
	assert pa.is_maintenance_pr({"head": {"ref": "feature/ai/plan-autopilot-20261120-abcdef0", "repo": {"full_name": "o/r"}}}, "o/r") is False


def test_gate_refuses_while_dispatch_pending(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(pa, "gh_api", FakeGh(_gate_routes(runs=[{"status": "completed"}, {"status": "queued"}])))
	out = pa.run_gate("o/r", _workdir(tmp_path), 24, NOW)
	assert out["reason"] == "dispatch_pending" and out["save_marker"] is True


def test_gate_no_plans_reads_only_the_status_issue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	status = [{"number": 2, "author_association": "OWNER", "body": pa.TRACKER_MARKER}]
	fake = FakeGh({"GET repos/o/r/issues?labels=ai:plan-autopilot": status})
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_gate("o/r", _workdir(tmp_path, plans=()), 24, NOW)
	assert out["reason"] == "no_plans" and out["save_marker"] is True and out["status_issue"] == "2"
	assert [p for _, p, _ in fake.calls] and all(p.startswith("repos/o/r/issues?labels=ai:plan-autopilot") for _, p, _ in fake.calls)


def test_gate_flags_the_oldest_maintenance_pr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	prs = [
		{"number": 11, "head": {"ref": "ai/plan-autopilot-20261125-bbbbbbb", "repo": {"full_name": "o/r"}}, "created_at": "2026-11-25T11:00:00Z"},
		{"number": 9, "head": {"ref": "ai/plan-autopilot-20261120-aaaaaaa-2", "repo": {"full_name": "o/r"}}, "created_at": "2026-11-20T00:00:00Z"},
	]
	monkeypatch.setattr(pa, "gh_api", FakeGh(_gate_routes(prs=prs)))
	assert pa.run_gate("o/r", _workdir(tmp_path), 24, NOW)["stale_pr"] == "9"


def test_gate_recent_recorded_dispatch_counts_as_pending(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	marker = pa.render_state_marker({"dispatched_at": "2026-11-25T11:50:00Z"})
	status = [{"number": 2, "author_association": "OWNER", "body": f"{pa.TRACKER_MARKER}\n{marker}"}]
	monkeypatch.setattr(pa, "gh_api", FakeGh(_gate_routes(status=status)))
	out = pa.run_gate("o/r", _workdir(tmp_path), 24, NOW)
	assert (out["proceed"], out["reason"], out["save_marker"]) == (False, "dispatch_pending", False)


def test_gate_read_failure_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	routes = _gate_routes()
	routes["GET repos/o/r/pulls?state=open"] = pa.ReadError("boom")
	monkeypatch.setattr(pa, "gh_api", FakeGh(routes))
	out = pa.run_gate("o/r", _workdir(tmp_path), 24, NOW)
	assert (out["proceed"], out["reason"], out["save_marker"]) == (False, "read_failed", False)


def test_gate_proceeds_when_idle_and_reads_trusted_status_issue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	marker = pa.render_state_marker({"last_audit_sha": "abc"})
	status = [
		{"number": 1, "author_association": "NONE", "body": f"{pa.TRACKER_MARKER}\n{marker}"},
		{"number": 2, "author_association": "OWNER", "body": f"{pa.TRACKER_MARKER}\n{marker}"},
	]
	monkeypatch.setattr(pa, "gh_api", FakeGh(_gate_routes(status=status)))
	out = pa.run_gate("o/r", _workdir(tmp_path), 24, NOW)
	assert out["proceed"] is True and out["status_issue"] == "2"
	assert out["prior_state"] == {"last_audit_sha": "abc"}
	assert out["wrapper"] == "ai-orchestrate.yml"


# Issue #12682: no same-day re-audit after the autopilot's own maintenance merge.
OWN_LAST = "a" * 40
OWN_HEAD = "b" * 40
OWN_C1 = "c" * 40
OWN_C2 = "d" * 40


def _own_pr(number: int = 40, ref: str = "ai/plan-autopilot-20261125-abcdef0", repo: str = "o/r", merged: bool = True, base: str = "main") -> dict[str, Any]:
	return {"number": number, "head": {"ref": ref, "repo": {"full_name": repo}}, "base": {"ref": base}, "merged_at": "2026-11-25T11:00:00Z" if merged else None, "title": "Plan autopilot maintenance"}


def _own_routes(state: dict[str, Any], compare: Any = None, pulls: dict[str, Any] | None = None, tip: str = OWN_HEAD) -> dict[str, Any]:
	marker = pa.render_state_marker(state)
	# Issue #12704: the checkout must be the default-branch tip, or the gate
	# stops at stale_checkout before the own_maintenance_only check.
	routes = _gate_routes(status=[{"number": 2, "author_association": "OWNER", "body": f"{pa.TRACKER_MARKER}\n{marker}"}], tip=tip)
	routes["GET repos/o/r/compare/"] = compare if compare is not None else {"status": "ahead", "behind_by": 0, "total_commits": 1, "commits": [{"sha": OWN_C1}]}
	pulls_by_sha = pulls if pulls is not None else {OWN_C1: [_own_pr()]}
	routes["GET repos/o/r/commits/"] = lambda path, _body: pulls_by_sha.get(path.split("/")[4], [])
	return routes


def _own_state(**overrides: Any) -> dict[str, Any]:
	data = {"last_audit_sha": OWN_LAST, "last_audit_at": "2026-11-25T08:00:00Z", "last_audit_skip_reason": "no_recommendation"}
	data.update(overrides)
	return {k: v for k, v in data.items() if v is not None}


def test_gate_skips_after_only_own_maintenance_merge_same_day(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv("PLAN_AUTOPILOT_DEFAULT_BRANCH", raising=False)
	monkeypatch.setattr(pa, "_git_head", lambda _w: OWN_HEAD)
	fake = FakeGh(_own_routes(_own_state()))
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_gate("o/r", _workdir(tmp_path), 24, NOW)
	assert (out["proceed"], out["reason"], out["save_marker"]) == (False, "own_maintenance_only", True)
	compares = [p for _, p, _ in fake.calls if p.startswith("repos/o/r/compare/")]
	assert compares == [f"repos/o/r/compare/{OWN_LAST}...{OWN_HEAD}?per_page=10"]
	assert [p for _, p, _ in fake.calls if p.startswith("repos/o/r/commits/")] == [f"repos/o/r/commits/{OWN_C1}/pulls"]
	# The skip goes through report with the marker saved and the state unchanged.
	report_fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", report_fake)
	prior = pa.run_report("o/r", {"gate": {"proceed": True, "status_issue": "2", "prior_state": {}}, "audit": {"completed": True, "result": _result()}, "collect": {"input": {"head_sha": OWN_LAST}}, "dispatch": {"dispatched_plans": [], "skip_reason": "no_recommendation"}}, NOW)
	assert prior["save_marker"] is True
	prior_body = [b["body"] for m, p, b in report_fake.calls if m == "PATCH"][-1]
	gate = dict(out, status_issue_body=prior_body, prior_state=pa.parse_state_marker(prior_body))
	skip = pa.run_report("o/r", {"gate": gate}, NOW)
	assert (skip["outcome"], skip["reason"], skip["save_marker"]) == ("skip", "own_maintenance_only", True)
	body = [b["body"] for m, p, b in report_fake.calls if m == "PATCH"][-1]
	assert "reason `own_maintenance_only`" in body
	assert pa.parse_state_marker(body)["last_audit_skip_reason"] == "no_recommendation"


def _copied_title_pulls() -> dict[str, Any]:
	other = _own_pr(number=41, ref="feature/copy")
	other["title"] = "Plan autopilot maintenance"
	return {OWN_C1: [other]}


@pytest.mark.parametrize("case", [
	"previous_day", "other_commit", "recommended_plan_edited", "copied_title", "fork_head", "not_merged", "other_base",
	"compare_failed", "pulls_failed", "diverged", "behind", "too_many", "old_state", "same_head", "invalid_sha", "commit_count_mismatch",
])
def test_gate_runs_when_own_maintenance_rule_does_not_apply(case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv("PLAN_AUTOPILOT_DEFAULT_BRANCH", raising=False)
	head = OWN_HEAD
	state = _own_state()
	compare: Any = None
	pulls: dict[str, Any] | None = None
	two = {"status": "ahead", "behind_by": 0, "total_commits": 2, "commits": [{"sha": OWN_C1}, {"sha": OWN_C2}]}
	if case == "previous_day":
		state = _own_state(last_audit_at="2026-11-24T23:59:00Z")
	elif case == "other_commit":
		compare = two
		pulls = {OWN_C1: [_own_pr()], OWN_C2: [_own_pr(number=50, ref="feature/x")]}
	elif case == "recommended_plan_edited":
		state = _own_state(last_audit_skip_reason="recommended_plan_edited")
	elif case == "copied_title":
		pulls = _copied_title_pulls()
	elif case == "fork_head":
		pulls = {OWN_C1: [_own_pr(repo="evil/r")]}
	elif case == "not_merged":
		pulls = {OWN_C1: [_own_pr(merged=False)]}
	elif case == "other_base":
		pulls = {OWN_C1: [_own_pr(base="release")]}
	elif case == "compare_failed":
		compare = pa.ReadError("boom")
	elif case == "pulls_failed":
		pulls = None
	elif case == "diverged":
		compare = {"status": "diverged", "behind_by": 1, "total_commits": 1, "commits": [{"sha": OWN_C1}]}
	elif case == "behind":
		compare = {"status": "ahead", "behind_by": 1, "total_commits": 1, "commits": [{"sha": OWN_C1}]}
	elif case == "too_many":
		compare = {"status": "ahead", "behind_by": 0, "total_commits": 6, "commits": [{"sha": f"{i}" * 40} for i in range(6)]}
	elif case == "old_state":
		state = _own_state(last_audit_skip_reason=None)
	elif case == "same_head":
		head = OWN_LAST
	elif case == "invalid_sha":
		state = _own_state(last_audit_sha="abc/../x")
	elif case == "commit_count_mismatch":
		compare = dict(two, commits=[{"sha": OWN_C1}])
	monkeypatch.setattr(pa, "_git_head", lambda _w: head)
	routes = _own_routes(state, compare, pulls, tip=head)
	if case == "pulls_failed":
		routes["GET repos/o/r/commits/"] = pa.ReadError("boom")
	fake = FakeGh(routes)
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_gate("o/r", _workdir(tmp_path), 24, NOW)
	assert out["proceed"] is True and out["reason"] == "idle"
	compares = [p for _, p, _ in fake.calls if p.startswith("repos/o/r/compare/")]
	lookups = [p for _, p, _ in fake.calls if p.startswith("repos/o/r/commits/")]
	if case in ("previous_day", "recommended_plan_edited", "old_state", "same_head", "invalid_sha"):
		assert compares == [] and lookups == []
	else:
		assert len(compares) == 1
	if case in ("too_many", "diverged", "behind", "compare_failed", "commit_count_mismatch"):
		assert lookups == []
	if case == "other_commit":
		assert len(lookups) == 2


def test_next_state_records_last_audit_skip_reason() -> None:
	def state(dispatch: Any = None, error: Any = None) -> dict[str, Any]:
		out: dict[str, Any] = {"gate": {"prior_state": {"last_audit_skip_reason": "no_recommendation", "last_audit_sha": OWN_LAST}}, "audit": {"completed": True}, "collect": {"input": {"head_sha": OWN_HEAD}}}
		if dispatch is not None:
			out["dispatch"] = dispatch
		if error is not None:
			out["error"] = error
		return out
	edited = pa.next_state(state({"dispatched_plans": [], "skip_reason": "recommended_plan_edited"}), NOW)
	assert edited["last_audit_skip_reason"] == "recommended_plan_edited" and edited["last_audit_sha"] == OWN_HEAD
	dispatched = pa.next_state(state({"dispatched_plans": ["docs/plans/a.md"], "dispatched_run": "7", "skip_reason": ""}), NOW)
	assert dispatched["last_audit_skip_reason"] == "none"
	assert "last_audit_skip_reason" not in pa.next_state(state(), NOW)
	errored = pa.next_state(state({"dispatched_plans": [], "skip_reason": "recommended_plan_edited"}, {"stage": "apply", "reason": "x"}), NOW)
	assert errored["last_audit_skip_reason"] == "no_recommendation" and errored["last_audit_sha"] == OWN_LAST
	assert pa.parse_state_marker(pa.render_state_marker(edited))["last_audit_skip_reason"] == "recommended_plan_edited"


def test_wrapper_selection_prefers_consumer_wrapper(tmp_path: Path) -> None:
	work = _workdir(tmp_path, wrapper="internal-orchestrate.yml")
	assert pa.select_wrapper(work) == "internal-orchestrate.yml"
	(work / ".github" / "workflows" / "ai-orchestrate.yml").write_text("x", encoding="utf-8")
	assert pa.select_wrapper(work) == "ai-orchestrate.yml"
	assert pa.select_wrapper(_workdir(tmp_path / "n", wrapper="")) == ""


def test_stale_hours_validation() -> None:
	assert pa.stale_hours_from_env("") == 24
	assert pa.stale_hours_from_env("48") == 48
	assert pa.stale_hours_from_env("0") == 24
	assert pa.stale_hours_from_env("9999") == 24
	assert pa.stale_hours_from_env("$(x)") == 24


# ---------------------------------------------------------------- diff allowlist

def test_allowlist_rejects_outside_path(tmp_path: Path) -> None:
	work = _git_repo(tmp_path)
	(work / "README.md").write_text("changed\n", encoding="utf-8")
	with pytest.raises(pa.ApplyError) as exc:
		_check(work, _result())
	assert exc.value.reason == "diff_outside_allowlist"


def test_allowlist_rejects_deletion_not_named_by_removed_entry(tmp_path: Path) -> None:
	work = _git_repo(tmp_path)
	(work / "scripts" / "keep_me.sh").unlink()
	with pytest.raises(pa.ApplyError) as exc:
		_check(work, _result())
	assert exc.value.reason == "diff_outside_allowlist"


def test_allowlist_rejects_planted_registry_entry(tmp_path: Path) -> None:
	work = _git_repo(tmp_path)
	registry = work / pa.REGISTRY_PATH
	registry.write_text(registry.read_text(encoding="utf-8") + "\n### `scripts/keep_me.sh` again\n\n- x\n", encoding="utf-8")
	with pytest.raises(pa.ApplyError):
		_check(work, _result())


def test_allowlist_rejects_in_flight_plan_edit(tmp_path: Path) -> None:
	work = _git_repo(tmp_path)
	(work / "docs" / "plans" / "a.md").write_text("# Plan a\n\nRefreshed.\n", encoding="utf-8")
	result = _result(refreshed=[{"path": "docs/plans/a.md", "stale": "x", "changed": "y"}])
	with pytest.raises(pa.ApplyError) as exc:
		_check(work, result, in_flight=["docs/plans/a.md"])
	assert exc.value.reason == "diff_outside_allowlist"


def test_allowlist_rejects_symlink(tmp_path: Path) -> None:
	work = _git_repo(tmp_path)
	(work / "docs" / "plans" / "c.md").symlink_to("/etc/passwd")
	with pytest.raises(pa.ApplyError) as exc:
		_check(work, _result())
	assert exc.value.reason == "diff_outside_allowlist"


def test_valid_refresh_archive_and_removal_are_accepted(tmp_path: Path) -> None:
	work = _git_repo(tmp_path)
	(work / "docs" / "plans" / "a.md").write_text("# Plan a.md\n\nGoal, refreshed.\n", encoding="utf-8")
	content = (work / "docs" / "plans" / "b.md").read_text(encoding="utf-8")
	(work / "docs" / "plans" / "b.md").unlink()
	(work / "docs" / "completed" / "b.md").write_text(content, encoding="utf-8")
	registry = work / pa.REGISTRY_PATH
	text = registry.read_text(encoding="utf-8")
	start = text.index("### `scripts/old_helper.sh`")
	end = text.index("### `scripts/keep_me.sh`")
	registry.write_text(text[:start] + text[end:], encoding="utf-8")
	(work / "scripts" / "old_helper.sh").unlink()
	(work / "changelog.d").mkdir()
	(work / "changelog.d" / "plan-autopilot-20261125-abcdef0.md").write_text("removed\n", encoding="utf-8")
	result = _result(
		refreshed=[{"path": "docs/plans/a.md", "stale": "x", "changed": "y"}],
		archived=[{"from": "docs/plans/b.md", "to": "docs/completed/b.md", "refs_issue": 7}],
		removals=[{"entry_title": "scripts/old_helper.sh", "script_path": "scripts/old_helper.sh", "preflight": [{"check": "c", "result": "ok"}]}],
	)
	groups = _check(work, result)
	assert groups["refresh"] == ["docs/plans/a.md"]
	assert set(groups["archive"]) == {"docs/plans/b.md", "docs/completed/b.md"}
	assert set(groups["sweep"]) == {pa.REGISTRY_PATH, "scripts/old_helper.sh", "changelog.d/plan-autopilot-20261125-abcdef0.md"}


def _remove_entry(work: Path, heading: str, nxt: str | None) -> None:
	registry = work / pa.REGISTRY_PATH
	text = registry.read_text(encoding="utf-8")
	start = text.index(heading)
	end = text.index(nxt) if nxt else len(text)
	registry.write_text(text[:start] + text[end:], encoding="utf-8")


def test_allowlist_refuses_permanent_registry_entry(tmp_path: Path) -> None:
	work = _git_repo(tmp_path)
	_remove_entry(work, "### `scripts/keep_me.sh`", None)
	(work / "scripts" / "keep_me.sh").unlink()
	result = _result(removals=[{"entry_title": "k", "script_path": "scripts/keep_me.sh", "preflight": [{"check": "c", "result": "ok"}]}])
	with pytest.raises(pa.ApplyError) as exc:
		_check(work, result)
	assert exc.value.reason == "diff_outside_allowlist"


def test_allowlist_refuses_protected_registry_paths() -> None:
	old = REGISTRY + "\n### `scripts/x.sh` + `.github/workflows/x.yml`\n\n- **Removal trigger:** after X\n"
	with pytest.raises(pa.ApplyError):
		pa.removed_registry_paths(old, REGISTRY)
	old = REGISTRY + "\n### `tools/thing/`\n\n- **Removal trigger:** after X\n"
	with pytest.raises(pa.ApplyError):
		pa.removed_registry_paths(old, REGISTRY)


def test_archive_must_carry_the_plan_content(tmp_path: Path) -> None:
	work = _git_repo(tmp_path)
	(work / "docs" / "plans" / "b.md").unlink()
	(work / "docs" / "completed" / "b.md").write_text("# something else entirely\n\nunrelated text that is long enough\n", encoding="utf-8")
	result = _result(archived=[{"from": "docs/plans/b.md", "to": "docs/completed/b.md", "refs_issue": 7}])
	with pytest.raises(pa.ApplyError) as exc:
		_check(work, result)
	assert exc.value.reason == "diff_outside_allowlist"


def test_diff_must_match_result(tmp_path: Path) -> None:
	work = _git_repo(tmp_path)
	(work / "docs" / "plans" / "a.md").write_text("# Plan a\n\nchanged\n", encoding="utf-8")
	with pytest.raises(pa.ApplyError) as exc:
		_check(work, _result())
	assert exc.value.reason == "result_mismatch"


def test_removal_without_registry_entry_is_a_mismatch(tmp_path: Path) -> None:
	work = _git_repo(tmp_path)
	result = _result(removals=[{"entry_title": "x", "script_path": "scripts/old_helper.sh", "preflight": [{"check": "c", "result": "ok"}]}])
	(work / "docs" / "plans" / "a.md").write_text("# Plan a\n\nchanged\n", encoding="utf-8")
	result["refreshed"] = [{"path": "docs/plans/a.md", "stale": "x", "changed": "y"}]
	with pytest.raises(pa.ApplyError) as exc:
		_check(work, result)
	assert exc.value.reason == "result_mismatch"


# ---------------------------------------------------------------- result schema

def test_result_schema_accepts_valid_and_rejects_bad_kind_and_paths() -> None:
	assert pa.validate_result(_result()) == []
	bad = _result(recommendation={"kind": "many", "plans": [], "rationale": ""})
	assert pa.validate_result(bad)
	bad = _result(recommendation={"kind": "single", "plans": ["../etc/passwd"], "rationale": ""})
	assert pa.validate_result(bad)
	bad = _result(recommendation={"kind": "bundle", "plans": ["docs/plans/a.md"], "rationale": ""})
	assert pa.validate_result(bad)
	bad = _result(recommendation={"kind": "bundle", "plans": ["docs/plans/a.md", "docs/plans/b.md", "docs/plans/c.md", "docs/plans/d.md"], "rationale": ""})
	assert pa.validate_result(bad)
	bad = _result(archived=[{"from": "docs/plans/a.md", "to": "docs/other/a.md", "refs_issue": 1}])
	assert pa.validate_result(bad)
	bad = _result()
	bad["extra"] = 1
	assert pa.validate_result(bad)
	bad = _result(needs_decision=[{"path": "docs/plans/a.md", "questions": "Q1"}], recommendation={"kind": "single", "plans": ["docs/plans/a.md"], "rationale": ""})
	assert pa.validate_result(bad)


def test_extract_result_takes_last_fenced_object() -> None:
	text = "noise {\"summary\": 1}\n```json\n" + json.dumps(_result(summary="first")) + "\n```\nmore\n```json\n" + json.dumps(_result(summary="last")) + "\n```\n"
	assert pa.extract_result(text)["summary"] == "last"
	assert pa.extract_result("prefix " + json.dumps(_result(summary="bare")))["summary"] == "bare"
	assert pa.extract_result("no json here") is None


def test_audit_capacity_wait_maps_to_deferred(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	state: dict[str, Any] = {}
	assert pa.finish_audit(state, 80, tmp_path / "missing") == 0
	assert state["audit"] == {"completed": False, "capacity_wait": True}
	assert "AI_ENGINE_CAPACITY_WAIT role=PLAN_AUDIT outcome=deferred stage=plan_autopilot" in capsys.readouterr().out
	assert pa.finish_audit({}, 124, tmp_path / "missing") == 1


def test_audit_valid_output_completes(tmp_path: Path) -> None:
	out = tmp_path / "out.txt"
	out.write_text("```json\n" + json.dumps(_result()) + "\n```\n", encoding="utf-8")
	state: dict[str, Any] = {}
	assert pa.finish_audit(state, 0, out) == 0
	assert state["audit"]["completed"] is True


def _audit_size_lines(text: str) -> list[str]:
	return [line for line in text.splitlines() if line.startswith("PLAN_AUTOPILOT_AUDIT_SIZE ")]


def test_audit_success_prints_audit_size_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	classified = [
		{"path": "docs/plans/a.md", "status": "PARTIAL", "freshness": "CURRENT", "evidence": "x"},
		{"path": "docs/completed/b.md", "status": "COMPLETE", "freshness": "n/a", "evidence": "y"},
	]
	result = _result(
		classification=classified,
		archived=[{"from": "docs/plans/b.md", "to": "docs/completed/b.md", "refs_issue": 7}],
		refreshed=[{"path": "docs/plans/a.md", "stale": "x", "changed": "y"}],
	)
	out = tmp_path / "out.txt"
	out.write_text("```json\n" + json.dumps(result) + "\n```\n", encoding="utf-8")
	state: dict[str, Any] = {}
	capsys.readouterr()
	assert pa.finish_audit(state, 0, out, ["docs/plans/a.md", "docs/plans/b.md"]) == 0
	lines = _audit_size_lines(capsys.readouterr().out)
	assert lines == ["PLAN_AUTOPILOT_AUDIT_SIZE plans=2 classified=2 archived=1 refreshed=1"]
	assert "docs/" not in lines[0]


def test_audit_success_audit_size_plans_unknown(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	result = _result()
	out = tmp_path / "out.txt"
	out.write_text("```json\n" + json.dumps(result) + "\n```\n", encoding="utf-8")
	capsys.readouterr()
	assert pa.finish_audit({}, 0, out) == 0
	lines = _audit_size_lines(capsys.readouterr().out)
	expected = (
		f"PLAN_AUTOPILOT_AUDIT_SIZE plans=unknown classified={len(result['classification'])}"
		f" archived={len(result['archived'])} refreshed={len(result['refreshed'])}"
	)
	assert lines == [expected]
	assert lines[0].startswith("PLAN_AUTOPILOT_AUDIT_SIZE plans=unknown ")


def test_audit_failure_paths_print_no_audit_size_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	missing = tmp_path / "missing"
	for rc in (1, 124, 80):
		capsys.readouterr()
		pa.finish_audit({}, rc, missing, ["docs/plans/a.md"])
		assert "PLAN_AUTOPILOT_AUDIT_SIZE" not in capsys.readouterr().out
	out = tmp_path / "out.txt"
	out.write_text("no json here\n", encoding="utf-8")
	capsys.readouterr()
	state: dict[str, Any] = {}
	assert pa.finish_audit(state, 0, out, ["docs/plans/a.md"]) == 1
	assert state["error"]["reason"] == "result_invalid"
	assert "PLAN_AUTOPILOT_AUDIT_SIZE" not in capsys.readouterr().out
	out.write_text("```json\n" + json.dumps(_result()) + "\n```\n", encoding="utf-8")
	state = {}
	assert pa.finish_audit(state, 0, out, ["docs/plans/a.md", "docs/plans/b.md"]) == 1
	assert state["error"]["reason"] == "result_invalid"
	assert "PLAN_AUTOPILOT_AUDIT_SIZE" not in capsys.readouterr().out


# ---------------------------------------------------------------- decisions

def test_untrusted_and_marker_answers_are_ignored() -> None:
	comments = [
		{"author_association": "NONE", "body": "Q1: B", "created_at": "2026-11-25T00:00:00Z"},
		{"author_association": "CONTRIBUTOR", "body": "Q1: C", "created_at": "2026-11-25T00:00:00Z"},
		{"author_association": "OWNER", "body": "Q1: A <!-- ai:x -->", "created_at": "2026-11-25T00:00:00Z"},
		{"author_association": "MEMBER", "body": "Q1: A", "created_at": "2026-11-25T00:00:00Z"},
		{"author_association": "OWNER", "body": "Q1: old", "created_at": "2026-11-20T00:00:00Z"},
	]
	assert pa.trusted_answers(comments, "2026-11-21T00:00:00Z") == ["Q1: A"]


def test_one_decision_issue_per_plan_matched_by_marker(monkeypatch: pytest.MonkeyPatch) -> None:
	listing = [
		{"number": 3, "author_association": "OWNER", "body": "<!-- ai:plan-decision:v1 plan=docs/plans/a.md -->"},
		{"number": 4, "author_association": "OWNER", "body": "<!-- ai:plan-decision:v1 plan=docs/plans/a.md -->"},
		{"number": 5, "author_association": "NONE", "body": "<!-- ai:plan-decision:v1 plan=docs/plans/b.md -->"},
	]
	found = pa.decision_issues_from_listing(listing)
	assert list(found) == ["docs/plans/a.md"] and found["docs/plans/a.md"]["number"] == 3
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	state = {
		"audit": {"result": _result(needs_decision=[{"path": "docs/plans/a.md", "questions": "Q1: which? A) x B) y"}, {"path": "docs/plans/b.md", "questions": "Q1"}])},
		"collect": {"decision_issues": {"docs/plans/a.md": {"number": 3, "comments": 0}}},
	}
	pa.run_decisions("o/r", state)
	methods = [(m, p) for m, p, _ in fake.calls]
	assert ("PATCH", "repos/o/r/issues/3") in methods
	posts = [b for m, p, b in fake.calls if m == "POST" and p == "repos/o/r/issues"]
	assert len(posts) == 1 and "plan=docs/plans/b.md" in posts[0]["body"] and posts[0]["labels"] == ["ai:plan-decision"]
	assert "Do not start the comment with `/answer`" in posts[0]["body"]


def test_applied_decision_is_closed_with_pr_link(monkeypatch: pytest.MonkeyPatch) -> None:
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	state = {
		"audit": {"result": _result(applied_decisions=[{"path": "docs/plans/a.md", "issue": 99}])},
		"collect": {"decision_issues": {"docs/plans/a.md": {"number": 3, "comments": 1}}, "answers": ["docs/plans/a.md"]},
		# Issue #12598: the PR is named only when it edited the plan.
		"apply": {"pr_number": "12", "edited_plans": ["docs/plans/a.md"]},
	}
	out = pa.run_decisions("o/r", state)
	assert out["closed"] == [3]
	assert ("PATCH", "repos/o/r/issues/3", {"state": "closed", "state_reason": "completed"}) in fake.calls
	assert any(m == "POST" and p == "repos/o/r/issues/3/comments" and "#12" in b["body"] for m, p, b in fake.calls)


def test_decision_without_collected_answer_stays_open(monkeypatch: pytest.MonkeyPatch) -> None:
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	state = {
		"audit": {"result": _result(applied_decisions=[{"path": "docs/plans/a.md", "issue": 3}])},
		"collect": {"decision_issues": {"docs/plans/a.md": {"number": 3, "comments": 0}}, "answers": []},
		"apply": {"pr_number": "12"},
	}
	assert pa.run_decisions("o/r", state)["closed"] == [] and fake.calls == []


# ---------------------------------------------------------------- dispatch

def _dispatch_state(kind: str, plans: list[str], edited: list[str] | None = None) -> dict[str, Any]:
	return {
		"gate": {"wrapper": "ai-orchestrate.yml"},
		"audit": {"result": _result(recommendation={"kind": kind, "plans": plans, "rationale": "r"})},
		"apply": {"edited_plans": edited or []},
		"collect": {"input": {"head_sha": "a" * 40}},
	}


def test_dispatch_skipped_when_recommended_plan_edited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_dispatch("o/r", _workdir(tmp_path), _dispatch_state("single", ["docs/plans/a.md"], ["docs/plans/a.md"]), NOW)
	assert out["skip_reason"] == "recommended_plan_edited" and fake.calls == []


def test_dispatch_bundle_is_one_dispatch_with_engine_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	runs = {"workflow_runs": [{"id": 77, "created_at": "2026-11-25T12:00:05Z"}]}
	fake = FakeGh({"GET repos/o/r/actions/workflows/ai-orchestrate.yml/runs": runs})
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_dispatch("o/r", _workdir(tmp_path), _dispatch_state("bundle", ["docs/plans/a.md", "docs/plans/b.md"]), NOW)
	posts = [b for m, p, b in fake.calls if m == "POST"]
	assert len(posts) == 1
	assert posts[0]["inputs"]["engine"] == "claude"
	assert out["dispatched_run"] == "77" and out["dispatched_plans"] == ["docs/plans/a.md", "docs/plans/b.md"]


def test_dispatch_engine_fallback_labels_tracking_issue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	work = _workdir(tmp_path)
	state = _dispatch_state("single", ["docs/plans/a.md"])
	title = pa.compose_description(work, ["docs/plans/a.md"], "main", "a" * 40).splitlines()[0]
	attempts: list[Any] = []

	def dispatch(_path: str, body: Any) -> Any:
		attempts.append(body)
		if "engine" in body["inputs"]:
			raise pa.ReadError('POST dispatches: rc=1 {"message":"Unexpected inputs provided: [\\"engine\\"]"} HTTP 422')
		return {}

	fake = FakeGh({
		"POST repos/o/r/actions/workflows/ai-orchestrate.yml/dispatches": dispatch,
		"GET repos/o/r/actions/workflows/ai-orchestrate.yml/runs": {"workflow_runs": []},
		# The pre-dispatch re-check sees no project; the issue appears later.
		"GET repos/o/r/issues?labels=ai:orchestrator-tracking": lambda path, _b: [] if "&page=" in path else [{"number": 40, "title": title, "created_at": "2026-11-25T12:01:00Z"}],
	})
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_dispatch("o/r", work, state, NOW)
	assert len(attempts) == 2 and "engine" not in attempts[1]["inputs"]
	assert ("POST", "repos/o/r/issues/40/labels", {"labels": ["ai:engine-claude"]}) in fake.calls
	assert out["engine_label_pending"] is False


def test_dispatch_rechecks_idle_state_after_the_audit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	fake = FakeGh({"GET repos/o/r/issues?labels=ai:orchestrator-tracking": [{"number": 5, "title": "p"}]})
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_dispatch("o/r", _workdir(tmp_path), _dispatch_state("single", ["docs/plans/a.md"]), NOW)
	assert out["skip_reason"] == "project_open" and not [c for c in fake.calls if c[0] == "POST"]
	fake = FakeGh({"GET repos/o/r/actions/workflows/ai-orchestrate.yml/runs": {"workflow_runs": [{"status": "in_progress"}]}})
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_dispatch("o/r", _workdir(tmp_path / "n"), _dispatch_state("single", ["docs/plans/a.md"]), NOW)
	assert out["skip_reason"] == "dispatch_pending" and not [c for c in fake.calls if c[0] == "POST"]


def test_project_description_title_first_and_no_auto_close(tmp_path: Path) -> None:
	work = _workdir(tmp_path)
	(work / "docs" / "plans" / "a.md").write_text("# Fixes #12 the poller\n", encoding="utf-8")
	text = pa.compose_description(work, ["docs/plans/a.md"], "main", "a" * 40)
	first = text.splitlines()[0]
	assert first.startswith("Implement plan:") and len(first) <= 200
	assert not pa.AUTO_CLOSE_RE.search(text)
	assert "`docs/plans/a.md`" in text and "Phases & Merge Strategy" in text


# ---------------------------------------------------------------- PR body, state, report

def test_pr_body_passes_auto_close_lint_and_lists_descoped(tmp_path: Path) -> None:
	result = _result(
		refreshed=[{"path": "docs/plans/a.md", "stale": "renamed script", "changed": "updated path"}],
		archived=[{"from": "docs/plans/b.md", "to": "docs/completed/b.md", "refs_issue": 7}],
	)
	refs = {7: {"labels": ["ai:orchestrator-tracking"], "unchecked": ["Phase 3: rollout"]}}
	body = pa.build_pr_body(result, refs, "5")
	assert "Refs #7" in body and "## De-scoped phases" in body and "Phase 3: rollout" in body
	body_file = tmp_path / "body.md"
	body_file.write_text(body, encoding="utf-8")
	env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
	proc = subprocess.run([sys.executable, "-I", "-B", str(LINT), "--pr-body-file", str(body_file), "--repo", "o/r"], capture_output=True, text=True, env=env)
	assert proc.returncode == 0, proc.stdout + proc.stderr


def test_pr_body_strips_auto_close_references() -> None:
	result = _result(refreshed=[{"path": "docs/plans/a.md", "stale": "Fixes #12 was renamed", "changed": "closes owner/repo#3"}])
	body = pa.build_pr_body(result, {}, "")
	assert not pa.AUTO_CLOSE_RE.search(body)


def test_state_marker_round_trip() -> None:
	data = {"last_audit_sha": "a" * 40, "dispatched_plans": ["docs/plans/a.md"], "note": "x --> y"}
	marker = pa.render_state_marker(data)
	assert marker.count("-->") == 1
	assert pa.parse_state_marker(f"text\n{marker}\n") == data


def test_log_line_format(capsys: pytest.CaptureFixture[str]) -> None:
	line = pa.log_line("skip", "project_open", pr="", dispatched=None, decisions_open=0)
	assert line == "PLAN_AUTOPILOT outcome=skip reason=project_open pr=none dispatched=none decisions_open=0"


def test_report_saves_marker_only_for_deterministic_skips_and_finished_audits(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(pa, "gh_api", FakeGh())
	skip = pa.run_report("o/r", {"gate": {"proceed": False, "reason": "project_open", "save_marker": True}}, NOW)
	assert skip["outcome"] == "skip" and skip["save_marker"] is True
	failed = pa.run_report("o/r", {"gate": {"proceed": False, "reason": "read_failed", "save_marker": False}}, NOW)
	assert failed["save_marker"] is False
	capacity = pa.run_report("o/r", {"gate": {"proceed": True}, "audit": {"completed": False, "capacity_wait": True}}, NOW)
	assert (capacity["outcome"], capacity["reason"], capacity["save_marker"]) == ("skip", "capacity_wait", False)
	error = pa.run_report("o/r", {"gate": {"proceed": True}, "audit": {"completed": True, "result": _result()}, "error": {"reason": "diff_outside_allowlist"}}, NOW)
	assert (error["outcome"], error["save_marker"]) == ("error", False)
	done = pa.run_report("o/r", {"gate": {"proceed": True}, "audit": {"completed": True, "result": _result(classification=[])}}, NOW)
	assert (done["outcome"], done["save_marker"]) == ("idle_all_done", True)
	blocked = pa.run_report("o/r", {"gate": {"proceed": True}, "audit": {"completed": True, "result": _result()}}, NOW)
	assert blocked["outcome"] == "idle_blocked"


def test_report_writes_state_marker_on_status_issue(monkeypatch: pytest.MonkeyPatch) -> None:
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	state = {
		"gate": {"proceed": True, "status_issue": "8", "prior_state": {}},
		"audit": {"completed": True, "result": _result()},
		"collect": {"input": {"head_sha": "b" * 40}, "decision_issues": {}},
		"dispatch": {"dispatched_plans": ["docs/plans/a.md"], "dispatched_run": "77", "dispatched_at": "2026-11-25T12:00:00Z"},
	}
	out = pa.run_report("o/r", state, NOW)
	assert out["outcome"] == "dispatched"
	body = next(b["body"] for m, p, b in fake.calls if m == "PATCH" and p == "repos/o/r/issues/8")
	assert pa.TRACKER_MARKER in body
	marker = pa.parse_state_marker(body)
	assert marker["last_audit_sha"] == "b" * 40 and marker["dispatched_run"] == "77"


def test_gate_skip_keeps_the_last_audit_report(monkeypatch: pytest.MonkeyPatch) -> None:
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	audited = {
		"gate": {"proceed": True, "status_issue": "8", "prior_state": {}},
		"audit": {"completed": True, "result": _result(summary="the audit")},
		"collect": {"input": {"head_sha": "b" * 40}},
	}
	pa.run_report("o/r", audited, NOW)
	prior = next(b["body"] for m, p, b in fake.calls if m == "PATCH")
	state = {"gate": {"proceed": False, "reason": "maintenance_pr_open", "save_marker": True, "stale_pr": "9", "status_issue": "8", "status_issue_body": prior, "prior_state": pa.parse_state_marker(prior)}}
	pa.run_report("o/r", state, NOW)
	body = [b["body"] for m, p, b in fake.calls if m == "PATCH"][-1]
	assert "## Classification" in body and "the audit" in body and "reason `maintenance_pr_open`" in body
	assert "Maintenance PR #9 has been open" in body and pa.parse_state_marker(body)["last_audit_sha"] == "b" * 40
	again = pa.run_report("o/r", {"gate": dict(state["gate"], status_issue_body=body, stale_pr="")}, NOW)
	final = [b["body"] for m, p, b in fake.calls if m == "PATCH"][-1]
	assert again["outcome"] == "skip" and "Maintenance PR #9 has been open" not in final and final.count("## Classification") == 1


def test_report_write_failure_holds_the_marker(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(pa, "gh_api", FakeGh({"PATCH repos/o/r/issues/8": pa.ReadError("boom")}))
	state = {"gate": {"proceed": True, "status_issue": "8"}, "audit": {"completed": True, "result": _result()}}
	assert pa.run_report("o/r", state, NOW)["save_marker"] is False


def test_no_plans_skip_creates_the_status_issue(monkeypatch: pytest.MonkeyPatch) -> None:
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	pa.run_report("o/r", {"gate": {"proceed": False, "reason": "no_plans", "save_marker": True}}, NOW)
	assert any(m == "POST" and p == "repos/o/r/issues" and "reason `no_plans`" in b["body"] for m, p, b in fake.calls)


def test_docstring_documents_batching_contract() -> None:
	doc = pa.__doc__ or ""
	for word in ("Batching contract", "gate:", "collect:", "apply:", "dispatch:", "projects:", "fails closed"):
		assert word in doc


# ---------------------------------------------------------------- review fixes (round 2)

def test_archive_never_overwrites_an_existing_completed_plan(tmp_path: Path) -> None:
	work = _git_repo(tmp_path)
	(work / "docs" / "completed" / "b.md").write_text("# Earlier archived plan\n\nkept history\n", encoding="utf-8")
	subprocess.run(["git", "-C", str(work), "add", "-A"], check=True)
	subprocess.run(["git", "-C", str(work), "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "-m", "c"], check=True)
	content = (work / "docs" / "plans" / "b.md").read_text(encoding="utf-8")
	(work / "docs" / "plans" / "b.md").unlink()
	(work / "docs" / "completed" / "b.md").write_text(content, encoding="utf-8")
	result = _result(archived=[{"from": "docs/plans/b.md", "to": "docs/completed/b.md", "refs_issue": 7}])
	with pytest.raises(pa.ApplyError) as exc:
		_check(work, result)
	assert exc.value.reason == "diff_outside_allowlist"


def test_pr_body_strips_url_form_auto_close_references() -> None:
	result = _result(refreshed=[{"path": "docs/plans/a.md", "stale": "Fixes https://github.com/o/r/issues/12 renamed", "changed": "resolves: https://github.com/o/r/issues/3"}])
	body = pa.build_pr_body(result, {}, "")
	assert "issues/12" not in body and "issues/3" not in body


def test_unrunnable_or_failed_preflight_is_rejected() -> None:
	for verdict in ("unrunnable (needs GitHub)", "FAILED: 2 callers", "could not run without a token"):
		bad = _result(removals=[{"entry_title": "x", "script_path": "scripts/old_helper.sh", "preflight": [{"check": "c", "result": verdict}]}])
		assert pa.validate_result(bad), verdict
	ok = _result(removals=[{"entry_title": "x", "script_path": "scripts/old_helper.sh", "preflight": [{"check": "c", "result": "passed: 0 callers"}]}])
	assert pa.validate_result(ok) == []


def test_skip_write_failure_holds_the_marker(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(pa, "gh_api", FakeGh({"PATCH repos/o/r/issues/8": pa.ReadError("boom")}))
	state = {"gate": {"proceed": False, "reason": "maintenance_pr_open", "save_marker": True, "stale_pr": "9", "status_issue": "8"}}
	assert pa.run_report("o/r", state, NOW)["save_marker"] is False


def test_failed_status_lookup_never_creates_a_duplicate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(pa, "gh_api", FakeGh({"GET repos/o/r/issues?labels=ai:plan-autopilot": pa.ReadError("boom")}))
	gate = pa.run_gate("o/r", _workdir(tmp_path, plans=()), 24, NOW)
	assert gate["reason"] == "no_plans" and gate["status_lookup_failed"] is True and gate["save_marker"] is False
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_report("o/r", {"gate": gate}, NOW)
	assert not [c for c in fake.calls if c[0] == "POST"] and out["save_marker"] is False


def test_decision_answer_window_starts_at_collect(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(pa, "gh_api", FakeGh())
	state = {
		"audit": {"result": _result(needs_decision=[{"path": "docs/plans/a.md", "questions": "Q1"}])},
		# The issue already asks the same questions.
		"collect": {"decision_issues": {"docs/plans/a.md": {"number": 3, "comments": 1}}, "collected_at": "2026-11-25T10:00:00Z", "asked_questions": {"docs/plans/a.md": "Q1"}},
	}
	out = pa.run_decisions("o/r", state)
	assert out["decision_issues"]["docs/plans/a.md"]["asked_at"] == "2026-11-25T10:00:00Z"
	# An answer posted after collect read the comments survives the next run's cutoff.
	late = [{"author_association": "OWNER", "body": "Q1: A", "created_at": "2026-11-25T10:30:00Z"}]
	assert pa.trusted_answers(late, out["decision_issues"]["docs/plans/a.md"]["asked_at"]) == ["Q1: A"]


# ---------------------------------------------------------------- review fixes (round 3)

def test_chained_auto_close_references_are_stripped_until_none_is_left(tmp_path: Path) -> None:
	for text in ("Fixes fix #1#2", "Fixes: fix #1#2", "Fixes Fixes #1 #2", "Closes closes https://github.com/o/r/issues/1https://github.com/o/r/issues/2"):
		body = pa.build_pr_body(_result(refreshed=[{"path": "docs/plans/a.md", "stale": text, "changed": "y"}]), {}, "")
		assert not pa.AUTO_CLOSE_RE.search(body), text
	work = _workdir(tmp_path)
	(work / "docs" / "plans" / "a.md").write_text("# Fixes fix #1#2 poller\n", encoding="utf-8")
	assert not pa.AUTO_CLOSE_RE.search(pa.compose_description(work, ["docs/plans/a.md"], "main", "a" * 40))


def test_preflight_requires_an_explicit_pass_verdict() -> None:
	for verdict in ("not passed: 2 callers remain", "did not pass", "2 callers found - FAILED", "ok", "passed: unrunnable without a token", "pass", "Pass-through", "passed:", "passed: could not verify without a token", "passed: cannot run gh here", "Passed: unable to confirm (network unavailable)", "passed: FAILED, 2 callers remain", "passed: skipped (network unavailable)", "passed: error, grep exited 2", "passed: n/a", "passed: 0 callers, but the cron could not be verified"):
		bad = _result(removals=[{"entry_title": "x", "script_path": "scripts/old_helper.sh", "preflight": [{"check": "c", "result": verdict}]}])
		assert pa.validate_result(bad), verdict
	for verdict in ("passed: the job has not run since 2026-09", "Passed: no workflow can run it (0 callers)", "pass: 0 callers", "passed: grep found 0 callers, so the script cannot be reached from any workflow", "passed: the job can't be triggered (no on: block)", "passed: not referenced by any workflow (0 callers)"):
		ok = _result(removals=[{"entry_title": "x", "script_path": "scripts/old_helper.sh", "preflight": [{"check": "c", "result": verdict}]}])
		assert pa.validate_result(ok) == [], verdict


def test_unused_collected_answer_survives_to_the_next_collect(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(pa, "gh_api", FakeGh())
	state = {
		# The model neither applied the answer nor asked again.
		"audit": {"result": _result()},
		"collect": {"decision_issues": {"docs/plans/a.md": {"number": 3, "comments": 1, "asked_at": "2026-11-20T00:00:00Z"}}, "answers": ["docs/plans/a.md"], "collected_at": "2026-11-25T10:00:00Z"},
		"apply": {"pr_number": ""},
	}
	entry = pa.run_decisions("o/r", state)["decision_issues"]["docs/plans/a.md"]
	assert entry["comments"] == -1 and entry["asked_at"] == "2026-11-20T00:00:00Z"
	answer = [{"author_association": "OWNER", "body": "Q1: A", "created_at": "2026-11-24T00:00:00Z"}]
	assert pa.trusted_answers(answer, entry["asked_at"]) == ["Q1: A"]
	# Next collect: the comment count is unchanged, but the comments are re-read.
	calls: list[str] = []

	def route(path: str, _b: Any) -> Any:
		calls.append(path)
		if "/comments" in path:
			return answer
		return [{"number": 3, "author_association": "OWNER", "comments": 1, "body": "<!-- ai:plan-decision:v1 plan=docs/plans/a.md -->"}]

	monkeypatch.setattr(pa, "gh_api", FakeGh({"GET repos/o/r/issues": route}))
	out = pa.run_collect("o/r", _workdir(Path(pa.state_dir()) / "w"), {"gate": {"prior_state": {"decision_issues": {"docs/plans/a.md": entry}}}}, "20261126", "a" * 40, "main")
	assert out["answers"] == ["docs/plans/a.md"] and any("/comments" in c for c in calls)


# ---------------------------------------------------------------- review fixes (round 4)

def test_reasked_plan_keeps_the_new_answer_window(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(pa, "gh_api", FakeGh())
	monkeypatch.setattr(pa, "_now", lambda: NOW)
	state = {
		"audit": {"result": _result(needs_decision=[{"path": "docs/plans/a.md", "questions": "Q1: new"}])},
		"collect": {"decision_issues": {"docs/plans/a.md": {"number": 3, "comments": 1, "asked_at": "2026-11-20T00:00:00Z"}}, "answers": ["docs/plans/a.md"], "collected_at": "2026-11-25T10:00:00Z", "asked_questions": {"docs/plans/a.md": "Q1: old"}},
		"apply": {"pr_number": ""},
	}
	entry = pa.run_decisions("o/r", state)["decision_issues"]["docs/plans/a.md"]
	# Changed questions: the window starts when they are written, not at collect.
	assert entry["asked_at"] == "2026-11-25T12:00:00Z" and entry["comments"] == 1
	old = [{"author_association": "OWNER", "body": "Q1: A", "created_at": "2026-11-24T00:00:00Z"}]
	assert pa.trusted_answers(old, entry["asked_at"]) == []
	# An answer to the old questions posted during the audit is not paired with the new ones.
	during_audit = [{"author_association": "OWNER", "body": "Q1: B", "created_at": "2026-11-25T11:00:00Z"}]
	assert pa.trusted_answers(during_audit, entry["asked_at"]) == []


def test_preserved_answer_without_prior_window_keeps_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(pa, "gh_api", FakeGh())
	state = {
		"audit": {"result": _result()},
		"collect": {"decision_issues": {"docs/plans/a.md": {"number": 3, "comments": 1, "asked_at": ""}}, "answers": ["docs/plans/a.md"], "collected_at": "2026-11-25T10:00:00Z"},
		"apply": {"pr_number": ""},
	}
	entry = pa.run_decisions("o/r", state)["decision_issues"]["docs/plans/a.md"]
	assert entry["comments"] == -1 and entry["asked_at"] == ""
	# The answer was posted before collect ran; the next collect still accepts it.
	answer = [{"author_association": "OWNER", "body": "Q1: A", "created_at": "2026-11-25T09:00:00Z"}]
	assert pa.trusted_answers(answer, entry["asked_at"]) == ["Q1: A"]


def test_pushed_branch_without_pr_number_keeps_the_decision_open(monkeypatch: pytest.MonkeyPatch) -> None:
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	state = {
		"audit": {"result": _result(applied_decisions=[{"path": "docs/plans/a.md", "issue": 3}])},
		"collect": {"decision_issues": {"docs/plans/a.md": {"number": 3, "comments": 1, "asked_at": "2026-11-20T00:00:00Z"}}, "answers": ["docs/plans/a.md"]},
		"apply": {"pr_number": "", "branch": "ai/plan-autopilot-20261125-abcdef0"},
	}
	out = pa.run_decisions("o/r", state)
	assert out["closed"] == [] and fake.calls == []
	assert out["decision_issues"]["docs/plans/a.md"]["comments"] == -1


def test_decision_applied_without_a_file_change_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	state = {
		"audit": {"result": _result(applied_decisions=[{"path": "docs/plans/a.md", "issue": 3}])},
		"collect": {"decision_issues": {"docs/plans/a.md": {"number": 3, "comments": 1}}, "answers": ["docs/plans/a.md"]},
		"apply": {"pr_number": ""},
	}
	out = pa.run_decisions("o/r", state)
	assert out["closed"] == [3] and "docs/plans/a.md" not in out["decision_issues"]
	assert any(m == "POST" and p == "repos/o/r/issues/3/comments" and "no file change" in b["body"] for m, p, b in fake.calls)


def test_collect_passes_the_decision_questions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	body = pa.decision_body("docs/plans/a.md", "Q1: which?\nA) x\nB) y")
	listing = [{"number": 3, "author_association": "OWNER", "comments": 1, "body": body}]
	answer = [{"author_association": "OWNER", "body": "Q1: A", "created_at": "2026-11-25T00:00:00Z"}]
	monkeypatch.setattr(pa, "gh_api", FakeGh({"GET repos/o/r/issues/3/comments": answer, "GET repos/o/r/issues": listing}))
	out = pa.run_collect("o/r", _workdir(tmp_path), {"gate": {}}, "20261126", "a" * 40, "main")
	questions = out["input"]["decision_questions"]["docs/plans/a.md"]
	assert "Q1: which?" in questions and "B) y" in questions and "ai:plan-decision" not in questions


def test_audit_result_must_classify_every_plan(tmp_path: Path) -> None:
	out = tmp_path / "out.txt"
	out.write_text("```json\n" + json.dumps(_result()) + "\n```\n", encoding="utf-8")
	state: dict[str, Any] = {}
	assert pa.finish_audit(state, 0, out, ["docs/plans/a.md", "docs/plans/b.md"]) == 1
	assert state["error"]["reason"] == "result_invalid"
	classified = [
		{"path": "docs/plans/a.md", "status": "PARTIAL", "freshness": "CURRENT", "evidence": "x"},
		{"path": "docs/completed/b.md", "status": "COMPLETE", "freshness": "n/a", "evidence": "y"},
	]
	# An older completed plan with the same name does not cover the live plan.
	collision = _result(classification=classified)
	out.write_text("```json\n" + json.dumps(collision) + "\n```\n", encoding="utf-8")
	state = {}
	assert pa.finish_audit(state, 0, out, ["docs/plans/a.md", "docs/plans/b.md"]) == 1
	assert state["error"]["reason"] == "result_invalid"
	# The completed path counts only for a plan this result archives.
	full = _result(classification=classified, archived=[{"from": "docs/plans/b.md", "to": "docs/completed/b.md", "refs_issue": 7}])
	out.write_text("```json\n" + json.dumps(full) + "\n```\n", encoding="utf-8")
	state = {}
	assert pa.finish_audit(state, 0, out, ["docs/plans/a.md", "docs/plans/b.md"]) == 0


def test_registry_entry_removed_without_a_reported_removal_is_a_mismatch(tmp_path: Path) -> None:
	work = _git_repo(tmp_path)
	_remove_entry(work, "### `scripts/old_helper.sh`", "### `scripts/keep_me.sh`")
	with pytest.raises(pa.ApplyError) as exc:
		_check(work, _result())
	assert exc.value.reason == "result_mismatch"
	(work / "scripts" / "old_helper.sh").unlink()
	with pytest.raises(pa.ApplyError) as exc:
		_check(work, _result())
	assert exc.value.reason == "result_mismatch"


# ---------------------------------------------------------------- review fixes (round 5)

def _archive_collision_repo(tmp_path: Path, completed_text: str | None) -> Path:
	work = _git_repo(tmp_path)
	content = (work / "docs" / "plans" / "b.md").read_text(encoding="utf-8")
	(work / "docs" / "completed" / "b.md").write_text(content if completed_text is None else completed_text, encoding="utf-8")
	subprocess.run(["git", "-C", str(work), "add", "-A"], check=True)
	subprocess.run(["git", "-C", str(work), "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "-m", "c"], check=True)
	return work


def _check_with_head_blobs(work: Path, result: dict[str, Any]) -> dict[str, list[str]]:
	changes = _stage(work)
	completed = {f"docs/completed/{p.name}" for p in (work / "docs" / "completed").glob("*.md")}
	return pa.check_diff(changes, result, [], REGISTRY, (work / pa.REGISTRY_PATH).read_text(encoding="utf-8"), "changelog.d/x.md", completed, pa.completed_blobs_at_head(work))


def test_identical_archive_copy_allows_removing_the_live_plan(tmp_path: Path) -> None:
	work = _archive_collision_repo(tmp_path, None)
	assert set(pa.completed_blobs_at_head(work)) == {"docs/completed/b.md"}
	(work / "docs" / "plans" / "b.md").unlink()
	result = _result(archived=[{"from": "docs/plans/b.md", "to": "docs/completed/b.md", "refs_issue": 7}])
	assert _check_with_head_blobs(work, result)["archive"] == ["docs/plans/b.md"]
	# Without the HEAD blobs (the old call shape) the lone deletion is still refused.
	with pytest.raises(pa.ApplyError):
		_check(work, result)


def test_different_archive_copy_is_never_replaced(tmp_path: Path) -> None:
	work = _archive_collision_repo(tmp_path, "# Older archived text\n")
	(work / "docs" / "plans" / "b.md").unlink()
	result = _result(archived=[{"from": "docs/plans/b.md", "to": "docs/completed/b.md", "refs_issue": 7}])
	with pytest.raises(pa.ApplyError) as exc:
		_check_with_head_blobs(work, result)
	assert exc.value.reason == "diff_outside_allowlist"
	# Overwriting the different copy with the live plan is refused too.
	content = subprocess.run(["git", "-C", str(work), "show", "HEAD:docs/plans/b.md"], check=True, capture_output=True, text=True).stdout
	(work / "docs" / "completed" / "b.md").write_text(content, encoding="utf-8")
	with pytest.raises(pa.ApplyError) as exc:
		_check_with_head_blobs(work, result)
	assert exc.value.reason == "diff_outside_allowlist"


# ---------------------------------------------------------------- review fixes (round 6)

def test_archived_plan_must_be_classified_complete() -> None:
	move = [{"from": "docs/plans/a.md", "to": "docs/completed/a.md", "refs_issue": 7}]
	partial = _result(archived=move)
	assert any("not classified COMPLETE" in e for e in pa.validate_result(partial))
	unlisted = _result(classification=[], archived=move)
	assert pa.validate_result(unlisted)
	by_plan_path = _result(classification=[{"path": "docs/plans/a.md", "status": "COMPLETE", "freshness": "n/a", "evidence": "x"}], archived=move)
	assert pa.validate_result(by_plan_path) == []
	by_completed_path = _result(classification=[{"path": "docs/completed/a.md", "status": "COMPLETE", "freshness": "n/a", "evidence": "x"}], archived=move)
	assert pa.validate_result(by_completed_path) == []
	# A PARTIAL source never passes on a COMPLETE entry for its same-name completed file.
	contradictory = _result(classification=[
		{"path": "docs/plans/a.md", "status": "PARTIAL", "freshness": "CURRENT", "evidence": "x"},
		{"path": "docs/completed/a.md", "status": "COMPLETE", "freshness": "n/a", "evidence": "y"},
	], archived=move)
	assert any("not classified COMPLETE" in e for e in pa.validate_result(contradictory))
	# The same path listed twice (PARTIAL, then COMPLETE) never passes on its last entry.
	duplicate = _result(classification=[
		{"path": "docs/plans/a.md", "status": "PARTIAL", "freshness": "CURRENT", "evidence": "x"},
		{"path": "docs/plans/a.md", "status": "COMPLETE", "freshness": "n/a", "evidence": "y"},
	], archived=move)
	assert "classification: duplicate plan path" in pa.validate_result(duplicate)


def test_completed_blobs_lookup_failure_is_logged(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
	assert pa.completed_blobs_at_head(tmp_path / "not-a-repo") == {}
	assert "identical-archive dedup disabled" in capsys.readouterr().out


# ---------------------------------------------------------------- auto-decide (issue #10848)

PLAN_A = "docs/plans/a.md"
AUTO_Q = "Q1: Which storage backend?\nA) Redis (RECOMMENDED)\nB) SQLite\n"
AUTO_Q_HUMAN = AUTO_Q + (
	"Q2: Reuse the shipped cache layer?\nA) Yes (RECOMMENDED)\nB) No\n"
	"Q3: How much FUN to seed on range ladders?\nA) 26M FUN (RECOMMENDED)\nB) None\n"
)


def _decisions_state(questions: str, entry: dict[str, Any] | None = None, asked: str | None = None, human_only: list[str] | None = None, **collect: Any) -> dict[str, Any]:
	item: dict[str, Any] = {"path": PLAN_A, "questions": questions}
	if human_only is not None:
		item["human_only"] = human_only
	data = {
		"decision_issues": {PLAN_A: entry or {"number": 3, "comments": 0}},
		"collected_at": "2026-11-25T10:00:00Z",
		"asked_questions": {PLAN_A: asked} if asked is not None else {},
	}
	data.update(collect)
	return {"audit": {"result": _result(needs_decision=[item])}, "collect": data}


def _auto_comment(questions: str, cid: int = 77, association: str = "OWNER") -> dict[str, Any]:
	helper = pa._auto_decisions_module()
	parsed = helper.parse_questions(pa.decision_questions(pa.decision_body(PLAN_A, questions)))
	human = pa._human_only_set(parsed, [])
	decided = [d for d in parsed["decisions"] if d["qid"] not in human]
	body = helper.render([], {"decisions": decided}, pa.AUTO_DECIDE_SOURCE, intro=pa._auto_intro([]))["body"]
	return {"id": cid, "author_association": association, "user": {"login": "pat-owner"}, "body": body, "created_at": "2026-11-25T11:00:00Z"}


def _collect_with(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, questions: str, comments: list[dict[str, Any]]) -> dict[str, Any]:
	issue_body = pa.decision_body(PLAN_A, questions)
	listing = [{"number": 3, "author_association": "OWNER", "comments": len(comments), "body": issue_body}]
	monkeypatch.setattr(pa, "gh_api", FakeGh({"GET repos/o/r/issues/3/comments": comments, "GET repos/o/r/issues": listing}))
	prior = {"decision_issues": {PLAN_A: {"number": 3, "comments": -1, "asked_at": "2026-11-24T00:00:00Z", "auto_comment_id": 77}}}
	return pa.run_collect("o/r", _workdir(tmp_path), {"gate": {"prior_state": prior}}, "20261126", "a" * 40, "main")


def test_auto_decide_posts_recommended_once_and_updates_in_place(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	fake = FakeGh({"POST repos/o/r/issues/3/comments": {"id": 77}})
	monkeypatch.setattr(pa, "gh_api", fake)
	entry = pa.run_decisions("o/r", _decisions_state(AUTO_Q))["decision_issues"][PLAN_A]
	posts = [b for m, p, b in fake.calls if m == "POST" and p == "repos/o/r/issues/3/comments"]
	assert len(posts) == 1
	comment = posts[0]["body"]
	assert comment.startswith("<!-- ai:auto-decisions:v1 -->\n")
	assert "- **AD-1** (plan-autopilot, Q1) Which storage backend? → **A**" in comment
	assert "STANDALONE_AUTO_DECIDE_ENABLED" not in comment and "Waiting for you: none." in comment
	issue_body = next(b["body"] for m, p, b in fake.calls if m == "PATCH" and p == "repos/o/r/issues/3")
	assert "Auto-decided: Q1." in issue_body and "Waiting for you: none." in issue_body
	assert pa.decision_questions(issue_body) == pa.decision_questions(pa.decision_body(PLAN_A, AUTO_Q))
	assert entry["auto_comment_id"] == 77 and entry["comments"] == -1 and entry["auto_decided"] == 1 and entry["human_only_open"] == []
	assert "PLAN_AUTOPILOT_AUTO_DECIDE plan=docs/plans/a.md issue=3 decided=1 human_only=0 outcome=posted" in capsys.readouterr().out
	# Re-run with the stored state and the same questions: no comment write.
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	asked = pa.decision_questions(issue_body)
	again = pa.run_decisions("o/r", _decisions_state(AUTO_Q, dict(entry, comments=2), asked))["decision_issues"][PLAN_A]
	assert not any("comments" in p for _m, p, _b in fake.calls)
	# #12895: a complete auto set asked again but not forwarded is re-armed
	# (comments=-1), so the next collect forwards it instead of skipping it.
	assert again["auto_comment_id"] == 77 and again["comments"] == -1
	assert "outcome=skipped" in capsys.readouterr().out
	# Changed questions: the one comment is edited in place.
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	changed = AUTO_Q.replace("Which storage backend?", "Which cache backend?")
	pa.run_decisions("o/r", _decisions_state(changed, dict(entry, comments=2), asked))
	edits = [b for m, p, b in fake.calls if m == "PATCH" and p == "repos/o/r/issues/comments/77"]
	assert len(edits) == 1 and "Which cache backend?" in edits[0]["body"]
	assert not any(m == "POST" and p.endswith("/comments") for m, p, _b in fake.calls)
	assert "outcome=updated" in capsys.readouterr().out


def test_auto_decide_leaves_human_only_question_waiting(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	fake = FakeGh({"POST repos/o/r/issues/3/comments": {"id": 78}})
	monkeypatch.setattr(pa, "gh_api", fake)
	# Q2 is tagged by the model; Q3 (seeding funds on ladders) is caught by the guard.
	entry = pa.run_decisions("o/r", _decisions_state(AUTO_Q_HUMAN, human_only=["Q2"]))["decision_issues"][PLAN_A]
	comment = next(b["body"] for m, p, b in fake.calls if m == "POST" and p == "repos/o/r/issues/3/comments")
	assert "(plan-autopilot, Q1)" in comment and "(plan-autopilot, Q2)" not in comment and "(plan-autopilot, Q3)" not in comment
	assert "Waiting for you: Q2, Q3." in comment
	issue_body = next(b["body"] for m, p, b in fake.calls if m == "PATCH" and p == "repos/o/r/issues/3")
	assert "Waiting for you: Q2, Q3 (funds" in issue_body
	assert entry["human_only_open"] == ["Q2", "Q3"] and entry["auto_decided"] == 1
	assert "decided=1 human_only=2 outcome=posted" in capsys.readouterr().out
	# Held partial answers keep their earlier window while the same questions wait.
	monkeypatch.setattr(pa, "gh_api", FakeGh())
	held = dict(entry, asked_at="2026-11-20T00:00:00Z", member_qids=["Q2"])
	kept = pa.run_decisions("o/r", _decisions_state(AUTO_Q_HUMAN, held, pa.decision_questions(issue_body), human_only=["Q2"], held=[PLAN_A]))["decision_issues"][PLAN_A]
	assert kept["asked_at"] == "2026-11-20T00:00:00Z" and kept["human_only_open"] == ["Q3"]
	# The report lists the auto-decided count and the open human-only questions.
	report = pa.render_report({"gate": {}, "decisions": {"decision_issues": {PLAN_A: kept}}}, "no_change", "x", {}, NOW)
	assert "- `docs/plans/a.md` — #3 — auto-decided: 1; waiting for you: Q3" in report


def test_fully_auto_decided_plan_is_applied_and_closed_next_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	out = _collect_with(monkeypatch, tmp_path / "one", AUTO_Q, [_auto_comment(AUTO_Q)])
	assert out["answers"] == [PLAN_A] and out["held"] == []
	text = out["input"]["decision_answers"][PLAN_A]
	assert text.startswith(pa.AUTO_DECIDE_HEADER) and "Q1: A" in text
	assert "Which storage backend?" in out["input"]["decision_questions"][PLAN_A]
	assert out["decision_issues"][PLAN_A]["auto_comment_id"] == 77
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	state = {
		"audit": {"result": _result(applied_decisions=[{"path": PLAN_A, "issue": 3}])},
		"collect": out,
		"apply": {"pr_number": "12"},
	}
	assert pa.run_decisions("o/r", state)["closed"] == [3]
	assert ("PATCH", "repos/o/r/issues/3", {"state": "closed", "state_reason": "completed"}) in fake.calls
	# While a human-only question is open, nothing is forwarded.
	waiting = _collect_with(monkeypatch, tmp_path / "two", AUTO_Q_HUMAN, [_auto_comment(AUTO_Q_HUMAN)])
	assert waiting["answers"] == [] and waiting["held"] == [PLAN_A] and PLAN_A not in waiting["input"]["decision_answers"]
	# A member answering the waiting questions completes it.
	member = {"author_association": "MEMBER", "body": "Q2: B\nQ3: B", "created_at": "2026-11-25T12:00:00Z"}
	done = _collect_with(monkeypatch, tmp_path / "three", AUTO_Q_HUMAN, [_auto_comment(AUTO_Q_HUMAN), member])
	assert done["answers"] == [PLAN_A] and "Q1: A" in done["input"]["decision_answers"][PLAN_A] and "Q3: B" in done["input"]["decision_answers"][PLAN_A]


def test_member_comment_overrides_auto_decision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	comments = [
		_auto_comment(AUTO_Q),
		{"author_association": "MEMBER", "body": "Q1: B", "created_at": "2026-11-25T12:00:00Z"},
		{"author_association": "NONE", "body": "Q1: C", "created_at": "2026-11-25T12:00:00Z"},
	]
	out = _collect_with(monkeypatch, tmp_path, AUTO_Q, comments)
	text = out["input"]["decision_answers"][PLAN_A]
	assert "Q1: B" in text and "Q1: A" not in text and "Q1: C" not in text
	assert out["decision_issues"][PLAN_A]["member_qids"] == ["Q1"]
	# An untrusted copy of the auto-decisions comment is never an answer.
	forged = _collect_with(monkeypatch, tmp_path / "forged", AUTO_Q, [_auto_comment(AUTO_Q, association="NONE")])
	assert forged["answers"] == []
	# A stale comment for older questions is ignored.
	stale = _collect_with(monkeypatch, tmp_path / "stale", AUTO_Q.replace("storage", "cache"), [_auto_comment(AUTO_Q)])
	assert stale["answers"] == []


def test_result_schema_human_only_and_recommended_rules() -> None:
	def item(**fields: Any) -> dict[str, Any]:
		return _result(needs_decision=[{"path": PLAN_A, "questions": AUTO_Q_HUMAN, **fields}])

	assert pa.validate_result(item()) == []
	assert pa.validate_result(item(human_only=[])) == []
	assert pa.validate_result(item(human_only=["Q2", "Q3"])) == []
	assert any("human_only names unknown question Q9" in e for e in pa.validate_result(item(human_only=["Q9"])))
	assert any("human_only must list Q-IDs" in e for e in pa.validate_result(item(human_only=["2"])))
	assert any("human_only must list Q-IDs" in e for e in pa.validate_result(item(human_only=["Q2", "Q2"])))
	assert pa.validate_result(item(human_only="Q2"))
	assert pa.validate_result(item(other=1))
	missing = _result(needs_decision=[{"path": PLAN_A, "questions": AUTO_Q + "Q2: Deadline?\nA) today\nB) tomorrow\n"}])
	assert any("question Q2 has no (RECOMMENDED) option" in e for e in pa.validate_result(missing))
	# Other result keys keep the exact field set.
	assert pa.validate_result(_result(refreshed=[{"path": PLAN_A, "stale": "s", "changed": "c", "human_only": []}]))


def test_auto_decide_switch_off_keeps_legacy_behaviour(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.setenv(pa.AUTO_DECIDE_ENV, "false")
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	entry = pa.run_decisions("o/r", _decisions_state(AUTO_Q))["decision_issues"][PLAN_A]
	assert not any("comments" in p for _m, p, _b in fake.calls)
	issue_body = next(b["body"] for m, p, b in fake.calls if m == "PATCH" and p == "repos/o/r/issues/3")
	assert issue_body == pa.decision_body(PLAN_A, AUTO_Q) and "Auto-decided" not in issue_body
	assert "auto_comment_id" not in entry and "auto_decided" not in entry
	assert "PLAN_AUTOPILOT_AUTO_DECIDE plan=docs/plans/a.md issue=3 decided=0 human_only=0 outcome=disabled" in capsys.readouterr().out
	# Collect ignores the auto comment and forwards a partial member answer as today.
	member = {"author_association": "MEMBER", "body": "Q2: B", "created_at": "2026-11-25T12:00:00Z"}
	out = _collect_with(monkeypatch, tmp_path, AUTO_Q_HUMAN, [_auto_comment(AUTO_Q_HUMAN), member])
	assert out["answers"] == [PLAN_A] and out["input"]["decision_answers"][PLAN_A] == "Q2: B"
	assert "auto_comment_id" not in out["decision_issues"][PLAN_A]


def test_auto_decide_helper_missing_falls_back(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	monkeypatch.setitem(pa._AUTO_DECISIONS_CACHE, "module", None)
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	pa.run_decisions("o/r", _decisions_state(AUTO_Q))
	assert not any("comments" in p for _m, p, _b in fake.calls)
	assert "outcome=skipped" in capsys.readouterr().out
	# The schema type checks still run without the helper.
	assert pa.validate_result(_result(needs_decision=[{"path": PLAN_A, "questions": "Q1", "human_only": ["x"]}]))
	assert pa.validate_result(_result(needs_decision=[{"path": PLAN_A, "questions": "Q1"}])) == []


def test_auto_decide_comment_edit_failure_posts_a_new_comment(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	gone = pa.ReadError("PATCH repos/o/r/issues/comments/77: rc=1 gh: Not Found (HTTP 404)")
	fake = FakeGh({"PATCH repos/o/r/issues/comments/77": gone, "POST repos/o/r/issues/3/comments": {"id": 90}})
	monkeypatch.setattr(pa, "gh_api", fake)
	stale = {"number": 3, "comments": 2, "auto_comment_id": 77, "auto_hash": "0" * 64}
	entry = pa.run_decisions("o/r", _decisions_state(AUTO_Q, stale))["decision_issues"][PLAN_A]
	assert entry["auto_comment_id"] == 90 and entry["comments"] == -1


def test_auto_decide_transient_edit_failure_fails_open_without_a_second_comment(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	fake = FakeGh({"PATCH repos/o/r/issues/comments/77": pa.ReadError("rc=1 gh: HTTP 502")})
	monkeypatch.setattr(pa, "gh_api", fake)
	stale = {"number": 3, "comments": 2, "auto_comment_id": 77, "auto_hash": "0" * 64}
	entry = pa.run_decisions("o/r", _decisions_state(AUTO_Q, stale))["decision_issues"][PLAN_A]
	assert not any(m == "POST" and p.endswith("/comments") for m, p, _b in fake.calls)
	# The comment still exists: keep its id, clear the hash so the next run edits it again.
	assert entry["auto_comment_id"] == 77 and entry["auto_hash"] == "" and entry["auto_decided"] == 0
	# The issue body no longer points at picks that were not written.
	bodies = [b["body"] for m, p, b in fake.calls if m == "PATCH" and p == "repos/o/r/issues/3"]
	assert bodies[-1] == pa.decision_body(PLAN_A, AUTO_Q)
	assert "decided=0 human_only=0 outcome=skipped" in capsys.readouterr().out


def test_auto_decide_post_failure_does_not_stop_the_decisions_step(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	fake = FakeGh({"POST repos/o/r/issues/3/comments": pa.ReadError("rc=1 timeout")})
	monkeypatch.setattr(pa, "gh_api", fake)
	entry = pa.run_decisions("o/r", _decisions_state(AUTO_Q))["decision_issues"][PLAN_A]
	assert entry["auto_comment_id"] == 0 and entry["auto_hash"] == "" and entry["comments"] == -1


def test_auto_decide_all_human_only_issue_names_the_waiting_questions(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	fake = FakeGh({"POST repos/o/r/issues/3/comments": {"id": 79}})
	monkeypatch.setattr(pa, "gh_api", fake)
	entry = pa.run_decisions("o/r", _decisions_state(AUTO_Q, human_only=["Q1"]))["decision_issues"][PLAN_A]
	comment = next(b["body"] for m, p, b in fake.calls if m == "POST" and p == "repos/o/r/issues/3/comments")
	assert "(plan-autopilot, Q1)" not in comment and "Waiting for you: Q1." in comment
	issue_body = next(b["body"] for m, p, b in fake.calls if m == "PATCH" and p == "repos/o/r/issues/3")
	assert "Auto-decided: none." in issue_body and "Waiting for you: Q1 (funds" in issue_body
	assert entry["human_only_open"] == ["Q1"] and entry["auto_decided"] == 0


def test_free_text_or_invalid_letters_never_answer_a_human_only_question(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	for index, text in enumerate(("I'll check the funding question tomorrow", "Q3: I'd rather wait", "Q1: B\nQ3: Z")):
		member = {"author_association": "MEMBER", "body": text, "created_at": "2026-11-25T12:00:00Z"}
		out = _collect_with(monkeypatch, tmp_path / str(index), AUTO_Q_HUMAN, [_auto_comment(AUTO_Q_HUMAN), member])
		assert out["answers"] == [] and out["held"] == [PLAN_A], text
	# Without any auto pick, a partial member answer is held too.
	member = {"author_association": "MEMBER", "body": "Q2: B", "created_at": "2026-11-25T12:00:00Z"}
	out = _collect_with(monkeypatch, tmp_path / "partial", AUTO_Q_HUMAN, [member])
	assert out["answers"] == [] and out["held"] == [PLAN_A]


def test_stale_auto_pick_for_changed_options_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	moved = "Q1: Which storage backend?\nA) Redis\nB) SQLite (RECOMMENDED)\n"
	out = _collect_with(monkeypatch, tmp_path, moved, [_auto_comment(AUTO_Q)])
	assert out["answers"] == [] and out["held"] == []


def test_quiet_run_keeps_the_window_of_held_partial_answers(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	monkeypatch.setattr(pa, "gh_api", FakeGh())
	body = pa.decision_body(PLAN_A, AUTO_Q_HUMAN)
	entry = {"number": 3, "comments": 4, "asked_at": "2026-11-20T00:00:00Z", "member_qids": ["Q2"], "auto_comment_id": 78}
	# Collect did not re-read the comments this run, so the plan is not in held.
	kept = pa.run_decisions("o/r", _decisions_state(AUTO_Q_HUMAN, entry, pa.decision_questions(body), human_only=["Q2"]))["decision_issues"][PLAN_A]
	assert kept["asked_at"] == "2026-11-20T00:00:00Z"


def test_collect_drops_auto_cache_for_a_replaced_or_commentless_issue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	listing = [{"number": 4, "author_association": "OWNER", "comments": 0, "body": pa.decision_body(PLAN_A, AUTO_Q)}]
	monkeypatch.setattr(pa, "gh_api", FakeGh({"GET repos/o/r/issues": listing}))
	prior = {"decision_issues": {PLAN_A: {"number": 3, "comments": 2, "asked_at": "", "auto_comment_id": 77, "auto_hash": "x"}}}
	out = pa.run_collect("o/r", _workdir(tmp_path / "a"), {"gate": {"prior_state": prior}}, "20261126", "a" * 40, "main")
	assert "auto_comment_id" not in out["decision_issues"][PLAN_A]
	listing[0]["number"] = 3
	out = pa.run_collect("o/r", _workdir(tmp_path / "b"), {"gate": {"prior_state": prior}}, "20261126", "a" * 40, "main")
	assert "auto_comment_id" not in out["decision_issues"][PLAN_A] and "auto_hash" not in out["decision_issues"][PLAN_A]


def test_result_schema_rules_follow_the_switch(monkeypatch: pytest.MonkeyPatch) -> None:
	legacy = _result(needs_decision=[{"path": PLAN_A, "questions": "Q1: Deadline?\nA) today\nB) tomorrow\n"}])
	double = _result(needs_decision=[{"path": PLAN_A, "questions": "Q1: Which?\nA) x (RECOMMENDED)\nB) y (RECOMMENDED)\n"}])
	zero = _result(needs_decision=[{"path": PLAN_A, "questions": "Q0: Which?\nA) x (RECOMMENDED)\n"}])
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	assert pa.validate_result(legacy)
	assert any("more than one (RECOMMENDED) option" in e for e in pa.validate_result(double))
	assert any("question ID Q0" in e for e in pa.validate_result(zero))
	monkeypatch.setenv(pa.AUTO_DECIDE_ENV, "false")
	assert pa.validate_result(legacy) == [] and pa.validate_result(double) == []


def test_guard_skips_plain_idioms_and_catches_money_terms() -> None:
	for text in ("Run the steps in order to keep edge cases and the trade-off into account", "Which cache layer?"):
		assert not pa.HUMAN_ONLY_GUARD_RE.search(text), text
	for text in ("Place limit orders", "Set the price band", "Max slippage?", "Stake the tokens", "Which order size?"):
		assert pa.HUMAN_ONLY_GUARD_RE.search(text), text


def test_guard_does_not_hold_bare_routing() -> None:
	# The #11851 Q9 shape: label routing is not money (#12367).
	text = "Move D5's terminal routing to ai:review-blocked?"
	assert pa.HUMAN_ONLY_GUARD_RE.search(text) is None
	helper = pa._auto_decisions_module()
	questions = f"Q1: {text}\nA) Yes (RECOMMENDED)\nB) No\n"
	parsed = helper.parse_questions(questions)
	assert "Q1" not in pa._human_only_set(parsed, [])
	assert "Q1" not in pa._human_only_set(parsed, [], questions)
	assert pa._guard_terms(parsed, questions) == {}


def test_guard_holds_money_qualified_routing() -> None:
	for text in ("Use smart order routing", "Enable order routing", "Add payment routing", "Turn on trade routing"):
		assert pa.HUMAN_ONLY_GUARD_RE.search(text), text
	assert pa.HUMAN_ONLY_GUARD_RE.search("Use smart order routing").group(0).lower() == "smart order routing"
	assert pa.HUMAN_ONLY_GUARD_RE.search("Add payment routing").group(0).lower() == "payment routing"
	assert pa.HUMAN_ONLY_GUARD_RE.search("Enable order  routing").group(0).lower() == "order  routing"
	# Hyphenated and plural forms are held too: no other term covers "payment".
	assert pa.HUMAN_ONLY_GUARD_RE.search("Enable payment-routing fallback").group(0).lower() == "payment-routing"
	assert pa.HUMAN_ONLY_GUARD_RE.search("Add payments routing").group(0).lower() == "payments routing"
	assert pa.HUMAN_ONLY_GUARD_RE.search("Use smart-order-routing").group(0).lower() == "smart-order-routing"
	assert pa.HUMAN_ONLY_GUARD_RE.search("Add payment routings").group(0).lower() == "payment routings"
	helper = pa._auto_decisions_module()
	money = "Q1: Enable smart  order routing?\nA) Yes (RECOMMENDED)\nB) No\n"
	parsed = helper.parse_questions(money)
	assert "Q1" in pa._human_only_set(parsed, [], money)
	assert pa._guard_terms(parsed, money) == {"Q1": "smart order routing"}
	# A routing-only question the model tags human_only still waits.
	plain = "Q1: Move the terminal routing to ai:review-blocked?\nA) Yes (RECOMMENDED)\nB) No\n"
	assert "Q1" in pa._human_only_set(helper.parse_questions(plain), ["Q1"], plain)


def test_decision_body_names_guard_matched_term(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	fake = FakeGh({"POST repos/o/r/issues/3/comments": {"id": 78}})
	monkeypatch.setattr(pa, "gh_api", fake)
	pa.run_decisions("o/r", _decisions_state(AUTO_Q_HUMAN, human_only=["Q2"]))
	issue_body = next(b["body"] for m, p, b in fake.calls if m == "PATCH" and p == "repos/o/r/issues/3")
	assert "Keyword guard matches: Q3 (`seed`)." in issue_body
	line = next(ln for ln in issue_body.splitlines() if ln.startswith("Keyword guard matches:"))
	assert "Q2" not in line
	assert issue_body.index("Keyword guard matches:") < issue_body.index("## Questions")
	assert pa.decision_questions(issue_body) == pa.decision_questions(pa.decision_body(PLAN_A, AUTO_Q_HUMAN))
	assert "Keyword guard matches" not in pa.decision_body(PLAN_A, AUTO_Q_HUMAN)


def test_dispatch_skips_a_plan_waiting_for_a_person(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	rec = {"kind": "single", "plans": [PLAN_A], "rationale": "x"}
	state = {
		"audit": {"result": _result(recommendation=rec)},
		"gate": {"wrapper": "ai-orchestrate.yml"},
		"decisions": {"decision_issues": {PLAN_A: {"number": 3, "human_only_open": ["Q3"]}}},
	}
	out = pa.run_dispatch("o/r", _workdir(tmp_path), state)
	assert out["skip_reason"] == "plan_decision_waiting" and fake.calls == []
	state = {"audit": {"result": _result(recommendation=rec)}, "gate": {"wrapper": "ai-orchestrate.yml"}, "collect": {"held": [PLAN_A]}}
	assert pa.run_dispatch("o/r", _workdir(tmp_path / "two"), state)["skip_reason"] == "plan_decision_waiting"


# ---------------------------------------------------------------- auto-decide review fixes (issue #10848, round 2)

def test_prose_after_a_question_id_is_not_an_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	for index, text in enumerate(("Q2: B\nQ3: A bit later please, still checking", "Q2: B\nQ3: a decision is still pending")):
		member = {"author_association": "MEMBER", "body": text, "created_at": "2026-11-25T12:00:00Z"}
		out = _collect_with(monkeypatch, tmp_path / str(index), AUTO_Q_HUMAN, [_auto_comment(AUTO_Q_HUMAN), member])
		assert out["answers"] == [] and out["held"] == [PLAN_A], text
	for line in ("Q3: B", "Q3: **B**", "Q3: B.", "Q3: B - keep the seed for later", "Q3: B (no seeding yet)"):
		assert pa.MEMBER_ANSWER_RE.search(line), line


def test_collect_refuses_a_stale_pick_for_a_question_tagged_human_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	issue_body = pa.decision_body(PLAN_A, AUTO_Q)
	listing = [{"number": 3, "author_association": "OWNER", "comments": 1, "body": issue_body}]
	monkeypatch.setattr(pa, "gh_api", FakeGh({"GET repos/o/r/issues/3/comments": [_auto_comment(AUTO_Q)], "GET repos/o/r/issues": listing}))
	# A later audit tagged Q1 human-only, but the comment edit failed: the old AD-1 is still there.
	prior = {"decision_issues": {PLAN_A: {"number": 3, "comments": -1, "asked_at": "2026-11-24T00:00:00Z", "auto_comment_id": 77, "human_only_open": ["Q1"]}}}
	out = pa.run_collect("o/r", _workdir(tmp_path), {"gate": {"prior_state": prior}}, "20261126", "a" * 40, "main")
	assert out["answers"] == [] and PLAN_A not in out["input"]["decision_answers"]


def test_question_past_the_body_cut_keeps_the_plan_waiting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	# Q2 lies wholly past the 4,000-character cut of the issue body.
	questions = "Q1: Which cache?\nA) Redis (RECOMMENDED)\nB) None " + "z" * 4100 + "\nQ2: Reuse the shipped layer?\nA) Yes (RECOMMENDED)\nB) No\n"
	fake = FakeGh({"POST repos/o/r/issues/3/comments": {"id": 80}})
	monkeypatch.setattr(pa, "gh_api", fake)
	entry = pa.run_decisions("o/r", _decisions_state(questions))["decision_issues"][PLAN_A]
	assert entry["auto_decided"] == 0 and entry["human_only_open"] == ["Q1", "Q2"]
	# A member answering only the visible question does not complete the plan.
	issue_body = pa.decision_body(PLAN_A, questions)
	member = {"author_association": "MEMBER", "body": "Q1: A", "created_at": "2026-11-25T12:00:00Z"}
	listing = [{"number": 3, "author_association": "OWNER", "comments": 2, "body": issue_body}]
	monkeypatch.setattr(pa, "gh_api", FakeGh({"GET repos/o/r/issues/3/comments": [member], "GET repos/o/r/issues": listing}))
	prior = {"decision_issues": {PLAN_A: dict(entry, comments=-1, asked_at="2026-11-24T00:00:00Z")}}
	out = pa.run_collect("o/r", _workdir(tmp_path), {"gate": {"prior_state": prior}}, "20261126", "a" * 40, "main")
	assert out["answers"] == [] and out["held"] == [PLAN_A]
	assert out["decision_issues"][PLAN_A]["human_only_open"] == ["Q2"]


def test_reasked_forwarded_answers_wait_for_a_member(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	asked = pa.decision_questions(pa.decision_body(PLAN_A, AUTO_Q))
	prior = {"number": 3, "comments": 2, "asked_at": "2026-11-20T00:00:00Z", "auto_comment_id": 77, "auto_hash": "x", "member_qids": ["Q1"]}
	state = _decisions_state(AUTO_Q, prior, asked, answers=[PLAN_A])
	entry = pa.run_decisions("o/r", state)["decision_issues"][PLAN_A]
	edits = [b["body"] for m, p, b in fake.calls if m == "PATCH" and p == "repos/o/r/issues/comments/77"]
	assert len(edits) == 1 and "(plan-autopilot, Q1)" not in edits[0] and "Waiting for you: Q1." in edits[0]
	assert entry["human_only_open"] == ["Q1"] and entry["auto_refused"] is True and entry["comments"] == -1
	# The rejected answer set's window is not kept.
	assert entry["asked_at"] == "2026-11-25T10:00:00Z" and entry["member_qids"] == []
	# The next run with the same questions keeps them waiting (no flip back to the picks).
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	again = pa.run_decisions("o/r", _decisions_state(AUTO_Q, dict(entry, comments=3), asked))["decision_issues"][PLAN_A]
	assert again["human_only_open"] == ["Q1"] and again["auto_refused"] is True
	assert not any("comments" in p for _m, p, _b in fake.calls)


def test_collect_rediscovers_the_auto_comment_when_no_id_is_on_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	issue_body = pa.decision_body(PLAN_A, AUTO_Q)
	listing = [{"number": 3, "author_association": "OWNER", "comments": 1, "body": issue_body}]
	fake = FakeGh({"GET repos/o/r/issues/3/comments": [_auto_comment(AUTO_Q)], "GET repos/o/r/issues": listing})
	monkeypatch.setattr(pa, "gh_api", fake)
	prior = {"decision_issues": {PLAN_A: {"number": 3, "comments": 1, "asked_at": "2026-11-24T00:00:00Z"}}}
	out = pa.run_collect("o/r", _workdir(tmp_path), {"gate": {"prior_state": prior}}, "20261126", "a" * 40, "main")
	assert out["decision_issues"][PLAN_A]["auto_comment_id"] == 77
	assert any(p == "repos/o/r/issues/3/comments" or p.startswith("repos/o/r/issues/3/comments?") for _m, p, _b in fake.calls)


def test_validated_picks_survive_the_forwarded_text_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	chatter = [{"author_association": "MEMBER", "body": "context " + "y" * 3990, "created_at": "2026-11-25T12:00:00Z"} for _ in range(2)]
	member = {"author_association": "MEMBER", "body": "Q2: B\nQ3: B", "created_at": "2026-11-25T13:00:00Z"}
	out = _collect_with(monkeypatch, tmp_path, AUTO_Q_HUMAN, [_auto_comment(AUTO_Q_HUMAN), *chatter, member])
	text = out["input"]["decision_answers"][PLAN_A]
	assert out["answers"] == [PLAN_A] and "Member answers:\nQ2: B\nQ3: B" in text and "Q1: A" in text


def test_legacy_inline_option_issue_keeps_the_legacy_answer_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	member = {"author_association": "OWNER", "body": "Q1: A", "created_at": "2026-11-25T12:00:00Z"}
	out = _collect_with(monkeypatch, tmp_path, "Q1: which? A) x B) y", [member])
	assert out["answers"] == [PLAN_A] and out["held"] == [] and out["input"]["decision_answers"][PLAN_A] == "Q1: A"


def test_duplicate_needs_decision_paths_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	dup = _result(needs_decision=[{"path": PLAN_A, "questions": AUTO_Q}, {"path": PLAN_A, "questions": AUTO_Q}])
	assert "needs_decision: duplicate plan path" in pa.validate_result(dup)


def test_apply_refuses_a_decision_applied_without_a_collected_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	state = {"audit": {"result": _result(applied_decisions=[{"path": PLAN_A, "issue": 3}])}, "collect": {"answers": [], "held": [PLAN_A]}}
	with pytest.raises(pa.ApplyError) as exc:
		pa.run_apply("o/r", _workdir(tmp_path), tmp_path, state, "t", "20261126")
	assert exc.value.reason == "result_mismatch" and fake.calls == []


# ---------------------------------------------------------------- auto-decide review fixes (issue #10848, round 3)

def test_crlf_and_long_member_comments_keep_every_answer_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	member = {"author_association": "MEMBER", "body": "Q2: B\r\nQ3: B\r\n", "created_at": "2026-11-25T12:00:00Z"}
	out = _collect_with(monkeypatch, tmp_path / "crlf", AUTO_Q_HUMAN, [_auto_comment(AUTO_Q_HUMAN), member])
	assert out["answers"] == [PLAN_A] and "Member answers:\nQ2: B\nQ3: B" in out["input"]["decision_answers"][PLAN_A]
	# A multi-line CRLF override of an auto pick wins too.
	member = {"author_association": "MEMBER", "body": "Q1: B\r\nQ2: B\r\nQ3: B", "created_at": "2026-11-25T12:00:00Z"}
	out = _collect_with(monkeypatch, tmp_path / "override", AUTO_Q_HUMAN, [_auto_comment(AUTO_Q_HUMAN), member])
	assert "Q1: B" in out["input"]["decision_answers"][PLAN_A] and out["decision_issues"][PLAN_A]["member_qids"] == ["Q1", "Q2", "Q3"]
	# An answer line past the 4,000-character cut of one comment still counts,
	# and prose cut right after a letter never becomes an answer.
	member = {"author_association": "MEMBER", "body": "context " + "y" * 4100 + "\nQ2: B\nQ3: B", "created_at": "2026-11-25T12:00:00Z"}
	out = _collect_with(monkeypatch, tmp_path / "long", AUTO_Q_HUMAN, [_auto_comment(AUTO_Q_HUMAN), member])
	assert out["answers"] == [PLAN_A]
	member = {"author_association": "MEMBER", "body": "Q2: B\n" + "y" * (pa.MAX_TEXT - 12) + "\nQ3: A bit later", "created_at": "2026-11-25T12:00:00Z"}
	out = _collect_with(monkeypatch, tmp_path / "cut", AUTO_Q_HUMAN, [_auto_comment(AUTO_Q_HUMAN), member])
	assert out["answers"] == [] and out["held"] == [PLAN_A]


def test_member_answers_after_a_refusal_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	monkeypatch.setattr(pa, "gh_api", FakeGh())
	asked = pa.decision_questions(pa.decision_body(PLAN_A, AUTO_Q_HUMAN))
	prior = {"number": 3, "comments": 2, "asked_at": "2026-11-20T00:00:00Z", "auto_comment_id": 77, "auto_hash": "x", "member_qids": ["Q2", "Q3"]}
	refused = pa.run_decisions("o/r", _decisions_state(AUTO_Q_HUMAN, prior, asked, answers=[PLAN_A]))["decision_issues"][PLAN_A]
	assert refused["member_qids"] == [] and refused["human_only_open"] == ["Q1", "Q2", "Q3"]
	# The next collect read a member answer to Q1: it is kept, not wiped.
	after = dict(refused, comments=-1, member_qids=["Q1"])
	kept = pa.run_decisions("o/r", _decisions_state(AUTO_Q_HUMAN, after, asked, held=[PLAN_A]))["decision_issues"][PLAN_A]
	assert kept["member_qids"] == ["Q1"] and kept["human_only_open"] == ["Q2", "Q3"] and kept["auto_refused"] is True
	# A quiet run keeps the window that holds the Q1 answer.
	quiet = pa.run_decisions("o/r", _decisions_state(AUTO_Q_HUMAN, dict(kept, comments=5), asked))["decision_issues"][PLAN_A]
	assert quiet["asked_at"] == kept["asked_at"] == refused["asked_at"] and quiet["member_qids"] == ["Q1"]


def test_result_schema_refuses_oversized_and_repeated_questions(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	long_q = "Q1: Which cache?\nA) Redis (RECOMMENDED)\nB) None " + "z" * 4100 + "\n"
	assert any("questions longer than" in e for e in pa.validate_result(_result(needs_decision=[{"path": PLAN_A, "questions": long_q}])))
	repeated = AUTO_Q + "Q1: Which deadline?\nA) today\nB) tomorrow\n"
	assert any("question Q1 appears more than once" in e for e in pa.validate_result(_result(needs_decision=[{"path": PLAN_A, "questions": repeated}])))
	# Switch off: the exact pre-#10848 field set, so `human_only` is refused.
	monkeypatch.setenv(pa.AUTO_DECIDE_ENV, "false")
	assert pa.validate_result(_result(needs_decision=[{"path": PLAN_A, "questions": AUTO_Q, "human_only": ["Q9"]}]))
	assert pa.validate_result(_result(needs_decision=[{"path": PLAN_A, "questions": AUTO_Q}])) == []


def test_guard_reads_the_full_option_text() -> None:
	helper = pa._auto_decisions_module()
	questions = "Q1: Which payout path?\nA) " + "x " * 220 + "then move it to the hot wallet (RECOMMENDED)\nB) Keep it\n"
	parsed = helper.parse_questions(questions)
	assert "wallet" not in parsed["decisions"][0]["picked"][0]["text"]
	assert "Q1" not in pa._human_only_set(parsed, [])
	assert "Q1" in pa._human_only_set(parsed, [], questions)
	# A continuation line under an option counts too.
	follow = "Q1: Which path?\nA) Fast (RECOMMENDED)\n   this sends the treasury balance out\nB) Slow\n"
	assert "Q1" in pa._human_only_set(helper.parse_questions(follow), [], follow)


def test_rediscovered_comment_picks_wait_for_a_classification(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	issue_body = pa.decision_body(PLAN_A, AUTO_Q)
	listing = [{"number": 3, "author_association": "OWNER", "comments": 1, "body": issue_body}]
	monkeypatch.setattr(pa, "gh_api", FakeGh({"GET repos/o/r/issues/3/comments": [_auto_comment(AUTO_Q)], "GET repos/o/r/issues": listing}))
	prior = {"decision_issues": {PLAN_A: {"number": 3, "comments": 1, "asked_at": "2026-11-24T00:00:00Z"}}}
	out = pa.run_collect("o/r", _workdir(tmp_path), {"gate": {"prior_state": prior}}, "20261126", "a" * 40, "main")
	assert out["decision_issues"][PLAN_A]["auto_comment_id"] == 77
	assert out["answers"] == [] and PLAN_A not in out["input"]["decision_answers"]


def test_legacy_audit_prompt_restores_the_pre_auto_decide_prompt() -> None:
	text = (Path(pa.__file__).resolve().parent.parent / "prompts" / "mode-plan-audit.txt").read_text(encoding="utf-8")
	legacy = pa.legacy_audit_prompt(text)
	assert "RECOMMENDED" not in legacy and "human_only" not in legacy and "Auto-decided by the plan autopilot" not in legacy
	assert pa.LEGACY_PROMPT_NEEDS_DECISION in legacy.split("\n")
	assert "`A)`, `B)`, ...). A NEEDS DECISION plan" in legacy
	assert len(text.split("\n")) - len(legacy.split("\n")) == len(pa.AUTO_DECIDE_PROMPT_PREFIXES)


GATES_LINT = REPO_ROOT / "scripts" / "lint_plan_activation_gates.py"


def _gates_lint_module() -> Any:
	spec = importlib.util.spec_from_file_location("lint_plan_activation_gates_for_audit_prompt", GATES_LINT)
	module = importlib.util.module_from_spec(spec)
	assert spec.loader is not None
	spec.loader.exec_module(module)
	return module


def _audit_prompt_gates_table(text: str) -> list[str]:
	lines = text.split("\n")
	start = next(i for i, line in enumerate(lines) if line.strip().startswith("| Action | Kind |"))
	return [line.strip() for line in lines[start : start + 3]]


def test_audit_prompt_requires_activation_gates_section() -> None:
	# Issue #12917: a refreshed plan without the section fails `pr-body-lint`.
	lint = _gates_lint_module()
	rendered = (REPO_ROOT / "prompts" / "mode-plan-audit.txt").read_text(encoding="utf-8")
	template = (REPO_ROOT / "prompts" / "_templates" / "mode-plan-audit.txt").read_text(encoding="utf-8")
	for text in (rendered, pa.legacy_audit_prompt(rendered), template):
		assert "## Activation Gates (human)" in text
		for column in lint.EXPECTED_HEADER:
			assert f"| {column} |" in text
		assert "  | None |" in text
		assert "only to apply a decision answer" in text
		assert "directly before the plan's `## References` heading" in text
		assert "Never invent a gate" in text
		assert "does not make a plan STALE, and it is never a reason to edit a plan" in text
		header = _audit_prompt_gates_table(text)[0]
		assert tuple(cell.strip() for cell in header.strip("|").split("|")) == lint.EXPECTED_HEADER
		kind_line = next(line for line in text.split("\n") if "`Kind` is one of " in line)
		kinds = kind_line.split("`Kind` is one of ", 1)[1].split(".", 1)[0]
		assert set(re.findall(r"`([^`]+)`", kinds)) == set(lint.ALLOWED_KINDS)


def test_audit_prompt_activation_gates_example_passes_the_lint(tmp_path: Path) -> None:
	table = _audit_prompt_gates_table((REPO_ROOT / "prompts" / "mode-plan-audit.txt").read_text(encoding="utf-8"))
	plan = tmp_path / "docs" / "plans" / "x.md"
	plan.parent.mkdir(parents=True)
	env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}

	def run_lint() -> subprocess.CompletedProcess[str]:
		return subprocess.run([sys.executable, str(GATES_LINT), "--files", str(plan)], capture_output=True, text=True, env=env, check=False)

	plan.write_text("# Plan\n\n## Goal\n\ntext\n\n## Activation Gates (human)\n\n" + "\n".join(table) + "\n\n## References\n\n- none\n", encoding="utf-8")
	ok = run_lint()
	assert ok.returncode == 0, ok.stdout + ok.stderr
	assert "outcome=ok" in ok.stdout
	plan.write_text("# Plan\n\n## Goal\n\ntext\n\n## References\n\n- none\n", encoding="utf-8")
	missing = run_lint()
	assert missing.returncode == 1
	assert "missing" in missing.stdout + missing.stderr


def test_apply_accepts_a_fully_auto_answered_plan_and_decisions_closes_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	# Issue #12704: the default branch has not moved since the audit.
	monkeypatch.setattr(pa, "audit_base_superseded", lambda _repo, _sha: False)
	collect = _collect_with(monkeypatch, tmp_path / "collect", AUTO_Q, [_auto_comment(AUTO_Q)])
	assert collect["answers"] == [PLAN_A]
	monkeypatch.setattr(pa, "gh_api", fake)
	applied = [{"path": PLAN_A, "issue": 3}]
	# The answer needed no file change: apply passes the gate and opens no PR.
	state = {"audit": {"result": _result(applied_decisions=applied)}, "collect": collect, "gate": {"status_issue": "9"}}
	state["apply"] = pa.run_apply("o/r", _git_repo(tmp_path / "nochange"), tmp_path, state, "t", "20261126")
	assert state["apply"]["pr_number"] == ""
	assert pa.run_decisions("o/r", state)["closed"] == [3]
	assert ("PATCH", "repos/o/r/issues/3", {"state": "closed", "state_reason": "completed"}) in fake.calls
	# With a refresh, the gate and the diff check both accept the edit.
	work = _git_repo(tmp_path / "refresh")
	(work / "docs" / "plans" / "a.md").write_text("# Plan a.md\n\nGoal, decided: Redis.\n", encoding="utf-8")
	result = _result(applied_decisions=applied, refreshed=[{"path": PLAN_A, "stale": "x", "changed": "Q1: A"}])

	class Reached(Exception):
		pass

	def stop(*_a: Any, **_k: Any) -> Any:
		raise Reached

	monkeypatch.setattr(pa, "lookup_refs", stop)
	with pytest.raises(Reached):
		pa.run_apply("o/r", work, tmp_path, {"audit": {"result": result}, "collect": collect, "gate": {"status_issue": "9"}}, "t", "20261126")


# ---------------------------------------------------------------- auto-decide review fixes (issue #10848, round 4)

def test_rediscovered_picks_stay_unclassified_on_a_later_collect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	issue_body = pa.decision_body(PLAN_A, AUTO_Q)
	listing = [{"number": 3, "author_association": "OWNER", "comments": 1, "body": issue_body}]
	monkeypatch.setattr(pa, "gh_api", FakeGh({"GET repos/o/r/issues/3/comments": [_auto_comment(AUTO_Q)], "GET repos/o/r/issues": listing}))
	prior = {"decision_issues": {PLAN_A: {"number": 3, "comments": 1, "asked_at": "2026-11-24T00:00:00Z"}}}
	first = pa.run_collect("o/r", _workdir(tmp_path / "a"), {"gate": {"prior_state": prior}}, "20261126", "a" * 40, "main")
	assert first["decision_issues"][PLAN_A]["auto_unclassified"] is True
	# An unrelated comment later: the old picks still do not count.
	chatter = {"author_association": "MEMBER", "body": "bump", "created_at": "2026-11-25T12:00:00Z"}
	listing[0]["comments"] = 2
	monkeypatch.setattr(pa, "gh_api", FakeGh({"GET repos/o/r/issues/3/comments": [_auto_comment(AUTO_Q), chatter], "GET repos/o/r/issues": listing}))
	second = pa.run_collect("o/r", _workdir(tmp_path / "b"), {"gate": {"prior_state": {"decision_issues": first["decision_issues"]}}}, "20261126", "a" * 40, "main")
	assert second["answers"] == [] and second["held"] == [PLAN_A]
	# Decisions classifies the questions and drops the flag.
	monkeypatch.setattr(pa, "gh_api", FakeGh())
	entry = pa.run_decisions("o/r", _decisions_state(AUTO_Q, dict(second["decision_issues"][PLAN_A]), pa.decision_questions(issue_body)))["decision_issues"][PLAN_A]
	assert "auto_unclassified" not in entry and entry["human_only_open"] == []


def test_reasked_questions_without_the_tag_keep_the_human_only_hold(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	fake = FakeGh({"POST repos/o/r/issues/3/comments": {"id": 81}})
	monkeypatch.setattr(pa, "gh_api", fake)
	entry = pa.run_decisions("o/r", _decisions_state(AUTO_Q, human_only=["Q1"]))["decision_issues"][PLAN_A]
	assert entry["human_only_open"] == ["Q1"]
	asked = pa.decision_questions(pa.decision_body(PLAN_A, AUTO_Q))
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	again = pa.run_decisions("o/r", _decisions_state(AUTO_Q, dict(entry, comments=1), asked))["decision_issues"][PLAN_A]
	assert again["human_only_open"] == ["Q1"] and again["auto_decided"] == 0
	assert not any("(plan-autopilot, Q1)" in str(b) for _m, _p, b in fake.calls)


def test_cleaned_expansion_past_the_body_cut_is_measured() -> None:
	# Raw text under 4,000 characters that grows past it once @-mentions are broken.
	pad = "Q1: Which cache?\nA) Redis (RECOMMENDED)\nB) None @a @b "
	questions = pad + "z" * (pa.MAX_TEXT - len(pad) - 1) + "\n"
	assert len(questions) <= pa.MAX_TEXT < len(pa._clean(questions, pa.MAX_TEXT + 1))
	assert any("questions longer than" in e for e in pa.validate_result(_result(needs_decision=[{"path": PLAN_A, "questions": questions}])))


def test_changed_questions_with_an_unchanged_comment_force_a_reread(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	fake = FakeGh({"POST repos/o/r/issues/3/comments": {"id": 77}})
	monkeypatch.setattr(pa, "gh_api", fake)
	entry = pa.run_decisions("o/r", _decisions_state(AUTO_Q))["decision_issues"][PLAN_A]
	asked = pa.decision_questions(pa.decision_body(PLAN_A, AUTO_Q))
	# Emphasis the rendered comment strips: same comment hash, different questions.
	emphasised = AUTO_Q.replace("A) Redis", "A) **Redis**")
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	again = pa.run_decisions("o/r", _decisions_state(emphasised, dict(entry, comments=1), asked))["decision_issues"][PLAN_A]
	assert again["comments"] == -1


# ---------------------------------------------------------------- auto-decide review fixes (issue #10848, round 5)

AUTO_Q_TWO = AUTO_Q + "Q2: Reuse the shipped cache layer?\nA) Yes (RECOMMENDED)\nB) No\n"


def test_answered_human_only_question_keeps_its_hold_after_the_reply(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	monkeypatch.setattr(pa, "gh_api", FakeGh({"POST repos/o/r/issues/3/comments": {"id": 82}}))
	entry = pa.run_decisions("o/r", _decisions_state(AUTO_Q, human_only=["Q1"]))["decision_issues"][PLAN_A]
	assert entry["human_only_ids"] == ["Q1"]
	asked = pa.decision_questions(pa.decision_body(PLAN_A, AUTO_Q))
	# Collect stripped the member-answered Q1 from human_only_open; the audit re-asks without the tag.
	for member_qids in (["Q1"], []):
		fake = FakeGh()
		monkeypatch.setattr(pa, "gh_api", fake)
		stored = dict(entry, comments=1, human_only_open=[], member_qids=member_qids)
		entry = pa.run_decisions("o/r", _decisions_state(AUTO_Q, stored, asked))["decision_issues"][PLAN_A]
		assert entry["auto_decided"] == 0 and entry["human_only_ids"] == ["Q1"], member_qids
		assert not any("(plan-autopilot, Q1)" in str(b) for _m, _p, b in fake.calls)


def test_unchanged_human_only_question_keeps_its_hold_when_another_question_changes(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	monkeypatch.setattr(pa, "gh_api", FakeGh({"POST repos/o/r/issues/3/comments": {"id": 83}}))
	entry = pa.run_decisions("o/r", _decisions_state(AUTO_Q_TWO, human_only=["Q2"]))["decision_issues"][PLAN_A]
	asked = pa.decision_questions(pa.decision_body(PLAN_A, AUTO_Q_TWO))
	changed = AUTO_Q_TWO.replace("Which storage backend?", "Which cache backend?")
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	again = pa.run_decisions("o/r", _decisions_state(changed, dict(entry, comments=1), asked))["decision_issues"][PLAN_A]
	assert again["human_only_open"] == ["Q2"] and again["auto_decided"] == 1
	assert not any("(plan-autopilot, Q2)" in str(b) for _m, _p, b in fake.calls)
	# A changed Q2 is classified afresh.
	rewritten = AUTO_Q_TWO.replace("Reuse the shipped cache layer?", "Reuse the shipped parser?")
	monkeypatch.setattr(pa, "gh_api", FakeGh())
	fresh = pa.run_decisions("o/r", _decisions_state(rewritten, dict(entry, comments=1), asked))["decision_issues"][PLAN_A]
	assert fresh["human_only_open"] == []


def test_collect_refuses_a_leftover_pick_for_an_answered_human_only_question(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	listing = [{"number": 3, "author_association": "OWNER", "comments": 1, "body": pa.decision_body(PLAN_A, AUTO_Q)}]
	monkeypatch.setattr(pa, "gh_api", FakeGh({"GET repos/o/r/issues/3/comments": [_auto_comment(AUTO_Q)], "GET repos/o/r/issues": listing}))
	# The member's Q1 reply was deleted; human_only_open no longer names Q1, human_only_ids still does.
	prior = {"decision_issues": {PLAN_A: {"number": 3, "comments": -1, "asked_at": "2026-11-24T00:00:00Z", "auto_comment_id": 77, "human_only_open": [], "human_only_ids": ["Q1"]}}}
	out = pa.run_collect("o/r", _workdir(tmp_path), {"gate": {"prior_state": prior}}, "20261126", "a" * 40, "main")
	assert out["answers"] == [] and PLAN_A not in out["input"]["decision_answers"]


def test_result_schema_refuses_question_headers_the_parser_cannot_read(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	for header in ("### Q2: Which cache should we keep?", "- Q2: Which cache should we keep?", "2. **Q2**: Which cache?"):
		bad = _result(needs_decision=[{"path": PLAN_A, "questions": AUTO_Q + header + "\nA) x\nB) y\n"}])
		assert any("must start the line with its Q-ID" in e for e in pa.validate_result(bad)), header
	assert pa.validate_result(_result(needs_decision=[{"path": PLAN_A, "questions": AUTO_Q_TWO}])) == []
	monkeypatch.setenv(pa.AUTO_DECIDE_ENV, "false")
	assert pa.validate_result(_result(needs_decision=[{"path": PLAN_A, "questions": AUTO_Q + "### Q2: Which?\nA) x\nB) y\n"}])) == []


# ---------------------------------------------------------------- waiting projects (issue #11978)

WAIT_LOGIN = "pipeline-bot"
OLD_HOLD_AT = "2026-11-23T12:00:00Z"


def _tracking(number: int = 5, plan: str = "docs/plans/a.md", branch: str | None = None, labels: list[Any] | None = None) -> dict[str, Any]:
	# None: the orchestrate.yml default branch line; "": no branch line at all.
	if branch is None:
		branch = f"orchestrator/project-{number}"
	body = f"Project for `{plan}`.\n"
	if branch:
		body += f"- Integration branch: `{branch}`\n"
	entry: dict[str, Any] = {"number": number, "title": f"[Orchestrator] project {number}", "body": body}
	if labels is not None:
		entry["labels"] = labels
	return entry


def _sub(number: int, tracking: int = 5, blocked: bool = True, bold: bool = False) -> dict[str, Any]:
	labels = [{"name": "ai:orchestrator-managed"}] + ([{"name": "ai:blocked"}] if blocked else [])
	line = f"- **Tracking issue:** #{tracking}" if bold else f"- Tracking issue: #{tracking}"
	return {"number": number, "labels": labels, "body": f"Do the work.\n\n{line}\n"}


def _hold(item: int, kind: str = "placeholder_retired", ref: str = "AUTO_HEAL_PRECREATE_GATE_SHA_UNSET_OPERATOR_STEP", state: str = "", at: str = OLD_HOLD_AT, login: str = WAIT_LOGIN) -> dict[str, Any]:
	suffix = f" {state}" if state else ""
	return {"user": {"login": login}, "created_at": at, "body": f"Waiting for an operator step.\n\n<!-- ai:unblock-wait:v1 item={item} hold={kind} ref={ref}{suffix} -->"}


def _wait_routes(tracking: list[dict[str, Any]], subs: Any, comments: dict[int, Any], prs: Any = None, user: Any = None) -> dict[str, Any]:
	routes = _gate_routes(tracking=tracking, prs=prs)
	routes["GET repos/o/r/issues?labels=ai:orchestrator-managed"] = subs
	for item, value in comments.items():
		routes[f"GET repos/o/r/issues/{item}/comments"] = value
	routes["GET user"] = user if user is not None else {"login": WAIT_LOGIN}
	return routes


def _paths(fake: FakeGh) -> list[str]:
	return [p for _m, p, _b in fake.calls]


def test_gate_proceeds_when_every_open_project_waits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	work = _workdir(tmp_path)
	routes = _wait_routes([_tracking(5)], [_sub(6)], {6: [_hold(6)]})
	routes["GET repos/o/r/actions/workflows/ai-orchestrate.yml/runs"] = lambda path, _b: {"workflow_runs": [{"id": 77, "created_at": "2026-11-25T12:00:05Z"}] if "event=workflow_dispatch" in path else []}
	fake = FakeGh(routes)
	monkeypatch.setattr(pa, "gh_api", fake)
	gate = pa.run_gate("o/r", work, 24, NOW)
	assert (gate["proceed"], gate["reason"]) == (True, "idle")
	assert gate["in_flight"] == ["docs/plans/a.md"]
	assert [p["number"] for p in gate["waiting_projects"]] == [5]
	assert gate["waiting_projects"][0]["plans"] == ["docs/plans/a.md"]
	assert gate["waiting_projects"][0]["holds"] == [{"item": 6, "kind": "placeholder_retired", "ref": "AUTO_HEAL_PRECREATE_GATE_SHA_UNSET_OPERATOR_STEP", "since": OLD_HOLD_AT}]
	assert "PLAN_AUTOPILOT_PROJECT_WAIT tracking=5 verdict=waiting reason=waiting_external" in capsys.readouterr().out
	collected = pa.run_collect("o/r", work, {"gate": gate}, "20261125", "a" * 40, "main")
	assert collected["input"]["open_tracking"] == [{"number": 5, "title": "[Orchestrator] project 5", "plans": ["docs/plans/a.md"]}]
	# The waiting project's own plan is never started.
	state = _dispatch_state("single", ["docs/plans/a.md"])
	state["gate"].update(waiting_projects=gate["waiting_projects"], in_flight=gate["in_flight"])
	assert pa.run_dispatch("o/r", work, state, NOW)["skip_reason"] == "recommended_plan_in_flight"
	state = _dispatch_state("single", ["docs/plans/b.md"])
	state["gate"].update(waiting_projects=gate["waiting_projects"], in_flight=gate["in_flight"])
	out = pa.run_dispatch("o/r", work, state, NOW)
	assert out["skip_reason"] == "" and out["dispatched_plans"] == ["docs/plans/b.md"]
	assert len([c for c in fake.calls if c[0] == "POST"]) == 1


def test_gate_blocks_when_one_project_waits_and_one_is_active(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	fake = FakeGh(_wait_routes([_tracking(5), _tracking(7, "docs/plans/b.md")], [_sub(6, 5), _sub(8, 7, blocked=False)], {6: [_hold(6)]}))
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_gate("o/r", _workdir(tmp_path), 24, NOW)
	assert (out["proceed"], out["reason"], out["save_marker"]) == (False, "project_open", True)
	assert out["in_flight"] == ["docs/plans/a.md", "docs/plans/b.md"] and out["waiting_projects"] == []
	# Comments are read only when every open sub-issue of every project is blocked.
	assert not [p for p in _paths(fake) if "/comments" in p or p == "user"]
	logged = capsys.readouterr().out
	assert "PLAN_AUTOPILOT_PROJECT_WAIT tracking=7 verdict=blocking reason=subissue_not_blocked" in logged
	assert "PLAN_AUTOPILOT_PROJECT_WAIT tracking=5 verdict=blocking reason=unchecked" in logged


def test_project_wait_each_condition_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
	integration_pr = {"number": 9, "base": {"ref": "orchestrator/project-5"}, "head": {"ref": "ai/issue-6"}, "title": "x"}
	resume = {"user": {"login": "alice"}, "author_association": "OWNER", "created_at": "2026-11-24T00:00:00Z", "body": "  /judge_resume"}
	cases = {
		"no_open_subissue": dict(subs=[]),
		"subissue_not_blocked": dict(subs=[_sub(6, blocked=False)]),
		"hold_ended": dict(comments={6: [_hold(6), _hold(6, state="done", at="2026-11-23T13:00:00Z")]}),
		"hold_ended ": dict(comments={6: [_hold(6, state="expired")]}),
		"hold_too_young": dict(comments={6: [_hold(6, at="2026-11-25T00:00:00Z")]}),
		"hold_resumed": dict(comments={6: [_hold(6), resume]}),
		"no_hold": dict(comments={6: [_hold(6, login="mallory")]}),
		"hold_not_external": dict(comments={6: [_hold(6, kind="item_closed", ref="44")]}),
		"integration_pr_open": dict(prs=[integration_pr]),
		"integration_branch_unknown": dict(tracking=[_tracking(5, branch="main")]),
		# No branch line: the project runs on the default branch.
		"integration_branch_unknown ": dict(tracking=[_tracking(5, branch="")]),
		# An active heal sub-issue with the bold tracking line is still seen.
		"subissue_not_blocked ": dict(subs=[_sub(6), _sub(7, blocked=False, bold=True)]),
		# Trailing text after the number does not attach a sub-issue (TRACKING_ISSUE_LINE_RE).
		"no_open_subissue ": dict(subs=[dict(_sub(6), body="Do the work.\n\n- Tracking issue: #5 stale\n")]),
		# An active sub-issue with a CRLF body (web edit) is still seen next to a blocked LF one.
		"subissue_not_blocked  ": dict(subs=[_sub(6), dict(_sub(7, blocked=False), body="Do the work.\r\n\r\n- Tracking issue: #5\r\n")]),
	}
	for expected, case in cases.items():
		tracking = case.get("tracking", [_tracking(5)])
		subs = case.get("subs", [_sub(6)])
		fake = FakeGh(_wait_routes(tracking, subs, case.get("comments", {6: [_hold(6)]})))
		monkeypatch.setattr(pa, "gh_api", fake)
		verdict = pa.classify_open_projects("o/r", tracking, NOW, prs=case.get("prs", []), default_branch="main")
		assert verdict["proceed"] is False, expected
		assert verdict["projects"][0]["reason"] == expected.strip(), (expected, verdict)
		assert verdict["projects"][0]["verdict"] == "blocking" and verdict["read_failed"] is False
	# Controls: an untrusted slash command, an older resume and a hold exactly 24 hours old still wait.
	untrusted = {"user": {"login": "eve"}, "author_association": "NONE", "created_at": "2026-11-24T00:00:00Z", "body": "/judge_resume"}
	older = dict(resume, created_at="2026-11-22T00:00:00Z")
	for comments in ([_hold(6), untrusted], [older, _hold(6)], [_hold(6, at="2026-11-24T12:00:00Z")]):
		monkeypatch.setattr(pa, "gh_api", FakeGh(_wait_routes([_tracking(5)], [_sub(6)], {6: comments})))
		assert pa.classify_open_projects("o/r", [_tracking(5)], NOW, prs=[], default_branch="main")["proceed"] is True


def test_project_wait_read_failures_block_without_saving_the_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	full_page = lambda _path, _b: [_sub(6)] * 100  # noqa: E731 - every page full: truncated
	for subs, user, comments in (
		(pa.ReadError("boom"), None, [_hold(6)]),
		(full_page, None, [_hold(6)]),
		([_sub(6)], pa.ReadError("boom"), [_hold(6)]),
		([_sub(6)], {"login": ""}, [_hold(6)]),
		([_sub(6)], None, pa.ReadError("boom")),
	):
		monkeypatch.setattr(pa, "gh_api", FakeGh(_wait_routes([_tracking(5)], subs, {6: comments}, user=user)))
		out = pa.run_gate("o/r", _workdir(tmp_path / str(len(list(tmp_path.iterdir())))), 24, NOW)
		assert (out["proceed"], out["reason"], out["save_marker"]) == (False, "project_open", False)


def test_project_wait_caps_open_projects_and_comment_reads(monkeypatch: pytest.MonkeyPatch) -> None:
	tracking = [_tracking(5), _tracking(7), _tracking(9)]
	fake = FakeGh(_wait_routes(tracking, [_sub(6, 5), _sub(8, 7), _sub(10, 9)], {}))
	monkeypatch.setattr(pa, "gh_api", fake)
	verdict = pa.classify_open_projects("o/r", tracking, NOW, prs=[], default_branch="main")
	assert verdict["proceed"] is False and {p["reason"] for p in verdict["projects"]} == {"open_cap"}
	assert fake.calls == []
	subs = [_sub(n) for n in range(100, 121)]
	fake = FakeGh(_wait_routes([_tracking(5)], subs, {}))
	monkeypatch.setattr(pa, "gh_api", fake)
	verdict = pa.classify_open_projects("o/r", [_tracking(5)], NOW, prs=[], default_branch="main")
	assert verdict["projects"][0]["reason"] == "read_capped"
	assert not [p for p in _paths(fake) if "/comments" in p]


def test_dispatch_refuses_when_project_stops_waiting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	work = _workdir(tmp_path)
	waiting = [{"number": 5, "title": "p", "plans": ["docs/plans/a.md"], "holds": []}]
	state = _dispatch_state("single", ["docs/plans/b.md"])
	state["gate"].update(waiting_projects=waiting, in_flight=["docs/plans/a.md"])
	resume = {"user": {"login": "alice"}, "author_association": "MEMBER", "created_at": "2026-11-25T11:00:00Z", "body": "/judge_resume"}
	fake = FakeGh(_wait_routes([_tracking(5)], [_sub(6)], {6: [_hold(6), resume]}))
	monkeypatch.setattr(pa, "gh_api", fake)
	assert pa.run_dispatch("o/r", work, state, NOW)["skip_reason"] == "project_open"
	assert not [c for c in fake.calls if c[0] == "POST"]
	# A project started during the audit is refused without reading its sub-issues.
	fake = FakeGh(_wait_routes([_tracking(5), _tracking(7)], [_sub(6)], {6: [_hold(6)]}))
	monkeypatch.setattr(pa, "gh_api", fake)
	assert pa.run_dispatch("o/r", work, state, NOW)["skip_reason"] == "project_open"
	assert not [p for p in _paths(fake) if "orchestrator-managed" in p] and not [c for c in fake.calls if c[0] == "POST"]
	# A failed re-check read is an error (the marker stays unsaved), never a dispatch.
	fake = FakeGh(_wait_routes([_tracking(5)], pa.ReadError("boom"), {}))
	monkeypatch.setattr(pa, "gh_api", fake)
	with pytest.raises(pa.ReadError):
		pa.run_dispatch("o/r", work, state, NOW)
	assert not [c for c in fake.calls if c[0] == "POST"]


def test_projects_subcommand_writes_proceed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	output = tmp_path / "out.txt"
	monkeypatch.setenv("GITHUB_OUTPUT", str(output))
	tracking_file = tmp_path / "tracking_issues.json"
	tracking_file.write_text(json.dumps([{"number": 5, "title": "p", "labels": []}]), encoding="utf-8")
	fake = FakeGh(_wait_routes([_tracking(5)], [_sub(6)], {6: [_hold(6)]}))
	monkeypatch.setattr(pa, "gh_api", fake)
	assert pa.main(["projects", "--repo", "o/r", "--tracking-file", str(tracking_file)]) == 0
	assert output.read_text(encoding="utf-8").splitlines()[-1] == "proceed=true"
	# A missing file falls back to the tracking listing.
	assert pa.main(["projects", "--repo", "o/r", "--tracking-file", str(tmp_path / "missing.json")]) == 0
	assert output.read_text(encoding="utf-8").splitlines()[-1] == "proceed=true"
	monkeypatch.setattr(pa, "gh_api", FakeGh(_wait_routes([_tracking(5)], [_sub(6, blocked=False)], {})))
	assert pa.main(["projects", "--repo", "o/r", "--tracking-file", str(tracking_file)]) == 0
	assert output.read_text(encoding="utf-8").splitlines()[-1] == "proceed=false"

	def explode(*_a: Any, **_k: Any) -> Any:
		raise RuntimeError("surprise")

	monkeypatch.setattr(pa, "classify_open_projects", explode)
	assert pa.main(["projects", "--repo", "o/r", "--tracking-file", str(tracking_file)]) == 0
	assert output.read_text(encoding="utf-8").splitlines()[-1] == "proceed=false"


def test_status_issue_lists_waiting_projects(monkeypatch: pytest.MonkeyPatch) -> None:
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	waiting = [{"number": 5, "title": "project five", "plans": ["docs/plans/a.md"], "holds": [{"item": 6, "kind": "placeholder_retired", "ref": "X_OPERATOR_STEP", "since": OLD_HOLD_AT}]}]
	audited = {
		"gate": {"proceed": True, "status_issue": "8", "prior_state": {}, "waiting_projects": waiting},
		"audit": {"completed": True, "result": _result(summary="the audit")},
		"collect": {"input": {"head_sha": "b" * 40}},
	}
	pa.run_report("o/r", audited, NOW)
	prior = [b["body"] for m, p, b in fake.calls if m == "PATCH"][-1]
	assert "## Waiting projects" in prior
	assert "- #5 project five — waits for operator step `X_OPERATOR_STEP` (sub-issue #6, since 2026-11-23T12:00:00Z)" in prior
	gate = {"proceed": False, "reason": "maintenance_pr_open", "save_marker": True, "status_issue": "8", "status_issue_body": prior, "prior_state": pa.parse_state_marker(prior), "waiting_projects": waiting}
	pa.run_report("o/r", {"gate": gate}, NOW)
	skip = [b["body"] for m, p, b in fake.calls if m == "PATCH"][-1]
	assert skip.count("**Waiting project #5 project five") == 1
	pa.run_report("o/r", {"gate": dict(gate, status_issue_body=skip, waiting_projects=[])}, NOW)
	final = [b["body"] for m, p, b in fake.calls if m == "PATCH"][-1]
	assert "**Waiting project #" not in final and final.count("## Classification") == 1
	# The audited report's section is stale on a skip and is dropped too.
	assert "## Waiting projects" not in skip and "- #5 project five" not in skip
	assert "## Waiting projects" not in final and "- #5 project five" not in final


def test_skip_report_keeps_unheaded_lines_after_waiting_projects(monkeypatch: pytest.MonkeyPatch) -> None:
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	waiting = [{"number": 5, "title": "project five", "plans": ["docs/plans/a.md"], "holds": []}]
	# No classification, refreshed or pending section follows `## Waiting projects`.
	audited = {
		"gate": {"proceed": True, "status_issue": "8", "prior_state": {}, "waiting_projects": waiting},
		"audit": {"completed": True, "result": _result(summary="the audit", classification=[], refreshed=[])},
		"collect": {"input": {"head_sha": "b" * 40}},
	}
	pa.run_report("o/r", audited, NOW)
	prior = [b["body"] for m, p, b in fake.calls if m == "PATCH"][-1]
	assert "## Waiting projects" in prior and "## Classification" not in prior
	gate = {"proceed": False, "reason": "project_open", "save_marker": True, "status_issue": "8", "status_issue_body": prior, "prior_state": pa.parse_state_marker(prior), "waiting_projects": []}
	pa.run_report("o/r", {"gate": gate}, NOW)
	skip = [b["body"] for m, p, b in fake.calls if m == "PATCH"][-1]
	assert "## Waiting projects" not in skip and "- #5 project five" not in skip
	assert "Maintenance PR: " in skip and "Project started: " in skip and "<summary>Audit report</summary>" in skip


# ---------------------------------------------------------------- finished projects (issue #12665)

VALIDATED_LABELS = [{"name": "ai:orchestrator-tracking"}, {"name": "ai:validated"}]
FINAL_MERGE_BODY = "## ✅ Final merge complete\n\nIntegration branch `orchestrator/project-5` was squash-merged into `main` via PR #9."


def _final_merge(login: str = WAIT_LOGIN, body: str = FINAL_MERGE_BODY, association: str = "NONE") -> dict[str, Any]:
	return {"user": {"login": login}, "author_association": association, "created_at": "2026-11-24T00:00:00Z", "body": body}


def _runs_route(path: str, _body: Any) -> Any:
	return {"workflow_runs": [{"id": 77, "created_at": "2026-11-25T12:00:05Z"}] if "event=workflow_dispatch" in path else []}


def test_finished_project_does_not_block_or_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	# A single finished project: no open sub-issue, no integration PR, the pipeline's final-merge comment.
	tracking = [_tracking(5, labels=VALIDATED_LABELS)]
	fake = FakeGh(_wait_routes(tracking, [], {5: [_final_merge()]}))
	monkeypatch.setattr(pa, "gh_api", fake)
	verdict = pa.classify_open_projects("o/r", tracking, NOW, prs=[], default_branch="main")
	assert verdict["proceed"] is True and verdict["read_failed"] is False
	assert (verdict["projects"][0]["verdict"], verdict["projects"][0]["reason"]) == ("finished", "project_complete")
	assert "PLAN_AUTOPILOT_PROJECT_WAIT tracking=5 verdict=finished reason=project_complete" in capsys.readouterr().out
	# Three open (one finished, two waiting): only two count, so the autopilot proceeds.
	tracking = [_tracking(5, labels=VALIDATED_LABELS), _tracking(7, "docs/plans/b.md"), _tracking(9, "docs/plans/c.md")]
	fake = FakeGh(_wait_routes(tracking, [_sub(8, 7), _sub(10, 9)], {5: [_final_merge()], 8: [_hold(8)], 10: [_hold(10)]}))
	monkeypatch.setattr(pa, "gh_api", fake)
	verdict = pa.classify_open_projects("o/r", tracking, NOW, prs=[], default_branch="main")
	assert verdict["proceed"] is True
	assert {p["number"]: p["verdict"] for p in verdict["projects"]} == {5: "finished", 7: "waiting", 9: "waiting"}
	# The GET user read is shared between the finished check and the hold reads.
	assert _paths(fake).count("user") == 1
	# Four open (one finished, three others): the three active ones hit the cap.
	tracking.append(_tracking(11, "docs/plans/d.md"))
	fake = FakeGh(_wait_routes(tracking, [_sub(8, 7), _sub(10, 9), _sub(12, 11)], {5: [_final_merge()]}))
	monkeypatch.setattr(pa, "gh_api", fake)
	verdict = pa.classify_open_projects("o/r", tracking, NOW, prs=[], default_branch="main")
	assert verdict["proceed"] is False
	assert {p["number"]: p["reason"] for p in verdict["projects"]} == {5: "project_complete", 7: "open_cap", 9: "open_cap", 11: "open_cap"}
	# The gate passes, lists the finished project and keeps its plan in flight.
	work = _workdir(tmp_path)
	fake = FakeGh(_wait_routes([_tracking(5, labels=VALIDATED_LABELS)], [], {5: [_final_merge()]}))
	monkeypatch.setattr(pa, "gh_api", fake)
	gate = pa.run_gate("o/r", work, 24, NOW)
	assert (gate["proceed"], gate["reason"]) == (True, "idle")
	assert gate["finished_projects"] == [{"number": 5, "title": "[Orchestrator] project 5", "plans": ["docs/plans/a.md"]}]
	assert gate["in_flight"] == ["docs/plans/a.md"] and gate["waiting_projects"] == []
	# Next to an active project the gate skips, but still names the finished one.
	fake = FakeGh(_wait_routes([_tracking(5, labels=VALIDATED_LABELS), _tracking(7, "docs/plans/b.md")], [_sub(8, 7, blocked=False)], {5: [_final_merge()]}))
	monkeypatch.setattr(pa, "gh_api", fake)
	gate = pa.run_gate("o/r", _workdir(tmp_path / "skip"), 24, NOW)
	assert (gate["proceed"], gate["reason"], gate["save_marker"]) == (False, "project_open", True)
	assert [p["number"] for p in gate["finished_projects"]] == [5]


def test_finished_project_each_missing_condition_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	integration_pr = {"number": 9, "base": {"ref": "orchestrator/project-5"}, "head": {"ref": "ai/issue-6"}, "title": "x"}
	cases = {
		"no label": ("no_open_subissue", dict(tracking=[_tracking(5)])),
		"empty labels": ("no_open_subissue", dict(tracking=[_tracking(5, labels=[])])),
		"open sub-issue": ("subissue_not_blocked", dict(subs=[_sub(6, blocked=False)])),
		"integration PR open": ("no_open_subissue", dict(prs=[integration_pr])),
		"no comment": ("no_open_subissue", dict(comments=[])),
		"other login (OWNER)": ("no_open_subissue", dict(comments=[_final_merge(login="alice", association="OWNER")])),
		"job token login": ("no_open_subissue", dict(comments=[_final_merge(login="github-actions[bot]")])),
		"heading quoted on a later line": ("no_open_subissue", dict(comments=[_final_merge(body="Status update.\n\n## ✅ Final merge complete")])),
		"heading in a quote": ("no_open_subissue", dict(comments=[_final_merge(body="> ## ✅ Final merge complete")])),
		"default branch": ("no_open_subissue", dict(tracking=[_tracking(5, branch="main", labels=VALIDATED_LABELS)])),
		"no branch line": ("no_open_subissue", dict(tracking=[_tracking(5, branch="", labels=VALIDATED_LABELS)])),
	}
	for name, (expected, case) in cases.items():
		tracking = case.get("tracking", [_tracking(5, labels=VALIDATED_LABELS)])
		fake = FakeGh(_wait_routes(tracking, case.get("subs", []), {5: case.get("comments", [_final_merge()])}))
		monkeypatch.setattr(pa, "gh_api", fake)
		verdict = pa.classify_open_projects("o/r", tracking, NOW, prs=case.get("prs", []), default_branch="main")
		project = verdict["projects"][0]
		assert verdict["proceed"] is False, name
		assert (project["verdict"], project["reason"]) == ("blocking", expected), (name, verdict)
		assert verdict["read_failed"] is False, name
		if name == "no label":
			# An unlabelled project with no sub-issue costs no comment read.
			assert not [p for p in _paths(fake) if "/comments" in p or p == "user"]
	# The label must still be there in the fresh listing when the entries have no bodies.
	fake = FakeGh(_wait_routes([_tracking(5)], [], {5: [_final_merge()]}))
	monkeypatch.setattr(pa, "gh_api", fake)
	verdict = pa.classify_open_projects("o/r", [{"number": 5, "title": "p", "labels": VALIDATED_LABELS}], NOW, prs=[], default_branch="main")
	assert (verdict["proceed"], verdict["projects"][0]["reason"]) == (False, "no_open_subissue")
	# A failed or truncated read keeps the project blocking and is retried.
	full_page = lambda _path, _b: [_final_merge()] * 100  # noqa: E731 - every page full: truncated
	failures = {
		"comments": dict(comments=pa.ReadError("boom")),
		"truncated comments": dict(comments=full_page),
		"pulls": dict(prs=pa.ReadError("boom")),
		"user": dict(user=pa.ReadError("boom")),
		"empty login": dict(user={"login": ""}),
		"tracking re-listing": dict(entry={"number": 5, "title": "p", "labels": VALIDATED_LABELS}, tracking_route=pa.ReadError("boom")),
	}
	for name, case in failures.items():
		routes = _wait_routes([_tracking(5, labels=VALIDATED_LABELS)], [], {5: case.get("comments", [_final_merge()])}, prs=case.get("prs"), user=case.get("user"))
		if "tracking_route" in case:
			routes["GET repos/o/r/issues?labels=ai:orchestrator-tracking"] = case["tracking_route"]
		monkeypatch.setattr(pa, "gh_api", FakeGh(routes))
		verdict = pa.classify_open_projects("o/r", [case.get("entry", _tracking(5, labels=VALIDATED_LABELS))], NOW, default_branch="main")
		assert (verdict["proceed"], verdict["read_failed"]) == (False, True), name
		assert verdict["projects"][0]["reason"] == "read_failed", (name, verdict)
	for case in (dict(comments=pa.ReadError("boom")), dict(user=pa.ReadError("boom")), dict(user={"login": ""})):
		monkeypatch.setattr(pa, "gh_api", FakeGh(_wait_routes([_tracking(5, labels=VALIDATED_LABELS)], [], {5: case.get("comments", [_final_merge()])}, user=case.get("user"))))
		out = pa.run_gate("o/r", _workdir(tmp_path / str(len(list(tmp_path.iterdir())))), 24, NOW)
		assert (out["proceed"], out["reason"], out["save_marker"]) == (False, "project_open", False)
		assert out["finished_projects"] == []


def test_finished_project_plan_is_not_started_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	work = _workdir(tmp_path)
	routes = _wait_routes([_tracking(5, labels=VALIDATED_LABELS)], [], {5: [_final_merge()]})
	routes["GET repos/o/r/actions/workflows/ai-orchestrate.yml/runs"] = _runs_route
	fake = FakeGh(routes)
	monkeypatch.setattr(pa, "gh_api", fake)
	gate = pa.run_gate("o/r", work, 24, NOW)
	assert gate["proceed"] is True
	collected = pa.run_collect("o/r", work, {"gate": gate}, "20261125", "a" * 40, "main")
	assert collected["input"]["open_tracking"] == [{"number": 5, "title": "[Orchestrator] project 5", "plans": ["docs/plans/a.md"]}]
	state = _dispatch_state("single", ["docs/plans/a.md"])
	state["gate"].update(finished_projects=gate["finished_projects"], in_flight=gate["in_flight"])
	assert pa.run_dispatch("o/r", work, state, NOW)["skip_reason"] == "recommended_plan_in_flight"
	state = _dispatch_state("single", ["docs/plans/b.md"])
	state["gate"].update(finished_projects=gate["finished_projects"], in_flight=gate["in_flight"])
	out = pa.run_dispatch("o/r", work, state, NOW)
	assert out["skip_reason"] == "" and out["dispatched_plans"] == ["docs/plans/b.md"]
	assert len([c for c in fake.calls if c[0] == "POST"]) == 1


def test_dispatch_recheck_follows_finished_rule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	work = _workdir(tmp_path)
	finished = [{"number": 5, "title": "p", "plans": ["docs/plans/a.md"]}]

	def state(projects: list[dict[str, Any]]) -> dict[str, Any]:
		out = _dispatch_state("single", ["docs/plans/b.md"])
		out["gate"].update(finished_projects=projects, in_flight=["docs/plans/a.md"])
		return out

	def routes(subs: Any = (), comments: Any = None, prs: Any = None) -> dict[str, Any]:
		out = _wait_routes([_tracking(5, labels=VALIDATED_LABELS)], list(subs), {5: comments if comments is not None else [_final_merge()]}, prs=prs)
		out["GET repos/o/r/actions/workflows/ai-orchestrate.yml/runs"] = _runs_route
		return out

	# Still finished: the dispatch runs.
	fake = FakeGh(routes())
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_dispatch("o/r", work, state(finished), NOW)
	assert out["skip_reason"] == "" and len([c for c in fake.calls if c[0] == "POST"]) == 1
	# A sub-issue reopened, or a pull request into the integration branch opened, since the gate.
	integration_pr = {"number": 9, "base": {"ref": "orchestrator/project-5"}}
	for fake in (FakeGh(routes(subs=[_sub(6, blocked=False)])), FakeGh(routes(prs=[integration_pr]))):
		monkeypatch.setattr(pa, "gh_api", fake)
		assert pa.run_dispatch("o/r", work, state(finished), NOW)["skip_reason"] == "project_open"
		assert not [c for c in fake.calls if c[0] == "POST"]
	# A project the gate saw neither waiting nor finished is refused without reading its sub-issues.
	fake = FakeGh(routes())
	monkeypatch.setattr(pa, "gh_api", fake)
	assert pa.run_dispatch("o/r", work, state([]), NOW)["skip_reason"] == "project_open"
	assert not [p for p in _paths(fake) if "orchestrator-managed" in p] and not [c for c in fake.calls if c[0] == "POST"]
	# A failed re-check read is an error, never a dispatch.
	fake = FakeGh(routes(comments=pa.ReadError("boom")))
	monkeypatch.setattr(pa, "gh_api", fake)
	with pytest.raises(pa.ReadError):
		pa.run_dispatch("o/r", work, state(finished), NOW)
	assert not [c for c in fake.calls if c[0] == "POST"]


def test_status_issue_lists_finished_projects(monkeypatch: pytest.MonkeyPatch) -> None:
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	finished = [{"number": 5, "title": "project five", "plans": ["docs/plans/a.md"]}]
	waiting = [{"number": 7, "title": "project seven", "plans": ["docs/plans/b.md"], "holds": []}]
	audited = {
		"gate": {"proceed": True, "status_issue": "8", "prior_state": {}, "waiting_projects": waiting, "finished_projects": finished},
		"audit": {"completed": True, "result": _result(summary="the audit")},
		"collect": {"input": {"head_sha": "b" * 40}},
	}
	pa.run_report("o/r", audited, NOW)
	prior = [b["body"] for m, p, b in fake.calls if m == "PATCH"][-1]
	assert "## Waiting projects" in prior and "## Finished projects still open" in prior
	assert "- #5 project five — merged and validated; its tracking issue is still open and can be closed" in prior
	gate = {"proceed": False, "reason": "project_open", "save_marker": True, "status_issue": "8", "status_issue_body": prior, "prior_state": pa.parse_state_marker(prior), "waiting_projects": [], "finished_projects": finished}
	pa.run_report("o/r", {"gate": gate}, NOW)
	skip = [b["body"] for m, p, b in fake.calls if m == "PATCH"][-1]
	assert skip.count("**Finished project #5 project five") == 1
	# Both stale audited sections are dropped on a skip; the audit details stay.
	assert "## Finished projects still open" not in skip and "## Waiting projects" not in skip
	assert "- #5 project five" not in skip and "- #7 project seven" not in skip
	assert skip.count("## Classification") == 1 and "Maintenance PR: " in skip
	pa.run_report("o/r", {"gate": dict(gate, status_issue_body=skip, finished_projects=[])}, NOW)
	final = [b["body"] for m, p, b in fake.calls if m == "PATCH"][-1]
	assert "**Finished project #" not in final and "## Finished projects still open" not in final
	assert final.count("## Classification") == 1


def test_projects_subcommand_counts_finished_project_from_tracking_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	output = tmp_path / "out.txt"
	monkeypatch.setenv("GITHUB_OUTPUT", str(output))
	tracking_file = tmp_path / "tracking_issues.json"
	tracking_file.write_text(json.dumps([{"number": 5, "title": "p", "labels": [{"name": "ai:validated", "color": "0e8a16"}]}]), encoding="utf-8")
	fake = FakeGh(_wait_routes([_tracking(5, labels=VALIDATED_LABELS)], [], {5: [_final_merge()]}))
	monkeypatch.setattr(pa, "gh_api", fake)
	assert pa.main(["projects", "--repo", "o/r", "--tracking-file", str(tracking_file)]) == 0
	assert output.read_text(encoding="utf-8").splitlines()[-1] == "proceed=true"
	# The file has no bodies: the branch comes from one tracking re-listing.
	assert len([p for p in _paths(fake) if "orchestrator-tracking" in p]) == 1
	tracking_file.write_text(json.dumps([{"number": 5, "title": "p", "labels": []}]), encoding="utf-8")
	fake = FakeGh(_wait_routes([_tracking(5, labels=VALIDATED_LABELS)], [], {5: [_final_merge()]}))
	monkeypatch.setattr(pa, "gh_api", fake)
	assert pa.main(["projects", "--repo", "o/r", "--tracking-file", str(tracking_file)]) == 0
	assert output.read_text(encoding="utf-8").splitlines()[-1] == "proceed=false"
	assert not [p for p in _paths(fake) if "/comments" in p]
	# Only string label names are kept; a non-list value gives none.
	tracking_file.write_text(json.dumps([{"number": 5, "title": "p", "labels": [{"name": 3}, "ai:validated", {"name": "x"}]}, {"number": 7, "title": "q", "labels": "ai:validated"}]), encoding="utf-8")
	assert pa._tracking_from_file(str(tracking_file)) == [{"number": 5, "title": "p", "labels": [{"name": "x"}]}, {"number": 7, "title": "q", "labels": []}]


def _signed_final_merge(secret: str, issue: int = 5, login: str = WAIT_LOGIN, issue_url: str | None = "https://api.github.com/repos/o/r/issues/5") -> dict[str, Any]:
	spec = importlib.util.spec_from_file_location("test_plan_autopilot_comment_signature", REPO_ROOT / "scripts" / "comment_signature.py")
	assert spec is not None and spec.loader is not None
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	comment = _final_merge(login="github-actions[bot]", body=module.sign_body(secret, "o/r", issue, login, "User", FINAL_MERGE_BODY))
	if issue_url is not None:
		comment["issue_url"] = issue_url
	return comment


def test_finished_project_counts_validly_signed_final_merge_comment(monkeypatch: pytest.MonkeyPatch) -> None:
	# post_tracking_comment's final-merge comment is posted signed as github-actions[bot] when the poller signs comments.
	tracking = [_tracking(5, labels=VALIDATED_LABELS)]

	def reason(comment: dict[str, Any]) -> str:
		monkeypatch.setattr(pa, "gh_api", FakeGh(_wait_routes(tracking, [], {5: [comment]})))
		return pa.classify_open_projects("o/r", tracking, NOW, prs=[], default_branch="main")["projects"][0]["reason"]

	monkeypatch.setenv("AI_COMMENT_SIGNING_SECRET", "s3cret")
	assert reason(_signed_final_merge("s3cret")) == "project_complete"
	# No issue_url on the object: the signature is still bound to this issue.
	assert reason(_signed_final_merge("s3cret", issue_url=None)) == "project_complete"
	assert reason(_signed_final_merge("s3cret", issue=6, issue_url=None)) == "no_open_subissue"
	# Wrong key, another signing login, or a signature for another issue: not counted.
	assert reason(_signed_final_merge("other")) == "no_open_subissue"
	assert reason(_signed_final_merge("s3cret", login="alice")) == "no_open_subissue"
	assert reason(_signed_final_merge("s3cret", issue=6, issue_url="https://api.github.com/repos/o/r/issues/6")) == "no_open_subissue"
	# Without the secret a signed comment stays an unverified bot comment.
	monkeypatch.delenv("AI_COMMENT_SIGNING_SECRET")
	assert reason(_signed_final_merge("s3cret")) == "no_open_subissue"


def test_finished_project_comment_reads_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
	count = pa.MAX_WAIT_COMMENT_READS + 1
	tracking = [_tracking(n, f"docs/plans/p{n}.md", labels=VALIDATED_LABELS) for n in range(1, count + 1)]
	fake = FakeGh(_wait_routes(tracking, [], {n: [_final_merge()] for n in range(1, count + 1)}))
	monkeypatch.setattr(pa, "gh_api", fake)
	verdict = pa.classify_open_projects("o/r", tracking, NOW, prs=[], default_branch="main")
	assert verdict["proceed"] is False
	# Every candidate is capped before any read; with more than MAX_OPEN_PROJECTS active the cap reason wins.
	assert {p["verdict"] for p in verdict["projects"]} == {"blocking"}
	assert {p["reason"] for p in verdict["projects"]} == {"open_cap"}
	assert not [p for p in _paths(fake) if "/comments" in p or p == "user"]


# ---------------------------------------------------------------- decision re-ask guard (#12598)

def _git_out(work: Path, *args: str) -> str:
	return subprocess.run(["git", "-C", str(work), *args], check=True, capture_output=True, text=True).stdout.strip()


def _recent(head: str, before: str = "", after: str = "", pr: str = "", issue: int = 11818) -> dict[str, Any]:
	return {"issue": issue, "pr": pr, "closed_at": pa._iso(NOW - dt.timedelta(hours=1)), "blob_before": before, "blob_after": after, "head_blob": head}


def _reask_state(entry: dict[str, Any] | None) -> dict[str, Any]:
	return {
		"audit": {"result": _result(needs_decision=[{"path": "docs/plans/a.md", "questions": "Q1: which? A) x B) y"}])},
		"collect": {"decision_issues": {}, "recent_applied": {"docs/plans/a.md": entry} if entry else {}},
	}


def _issue_posts(fake: FakeGh) -> list[Any]:
	return [b for m, p, b in fake.calls if m == "POST" and p == "repos/o/r/issues"]


def test_recently_applied_unchanged_plan_is_not_reasked(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_decisions("o/r", _reask_state(_recent("b" * 40, before="a" * 40, after="b" * 40, pr="12")))
	assert _issue_posts(fake) == [] and fake.calls == []
	assert out["suppressed"] == ["docs/plans/a.md"] and out["opened"] == {}
	assert "PLAN_AUTOPILOT_DECISION outcome=skip reason=recently_applied plan=docs/plans/a.md issue=11818" in capsys.readouterr().out


def test_recently_applied_changed_or_expired_plan_is_reasked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_decisions("o/r", _reask_state(_recent("c" * 40, before="a" * 40, after="b" * 40, pr="12")))
	assert len(_issue_posts(fake)) == 1 and out["suppressed"] == []
	assert not any(p.startswith("repos/o/r/pulls") for _m, p, _b in fake.calls)
	assert "PLAN_AUTOPILOT_DECISION outcome=open reason=plan_changed plan=docs/plans/a.md issue=11818" in capsys.readouterr().out
	# An unknown blob (no workdir, archived plan) asks again as before.
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	assert pa.run_decisions("o/r", _reask_state(_recent("", after="b" * 40)))["suppressed"] == [] and len(_issue_posts(fake)) == 1
	# Collect drops records outside the window, and every record with a window of 0.
	record = {"issue": 7, "pr": "", "closed_at": pa._iso(NOW - dt.timedelta(hours=73)), "blob_before": "", "blob_after": "b" * 40}
	fresh = dict(record, closed_at=pa._iso(NOW - dt.timedelta(hours=1)))
	prior = {pa.RECENT_APPLIED_KEY: {"docs/plans/a.md": record, "docs/plans/b.md": fresh}}
	kept = pa.recent_applied_for_collect(prior, None, NOW, 72)
	assert list(kept) == ["docs/plans/b.md"] and kept["docs/plans/b.md"]["head_blob"] == ""
	assert pa.recent_applied_for_collect(prior, None, NOW, 0) == {}
	# Malformed or forged records never reach git or the API.
	bad = {
		"docs/plans/../x.md": fresh,
		"docs/plans/c.md": dict(fresh, pr="1; rm"),
		"docs/plans/d.md": dict(fresh, blob_after="HEAD"),
		"docs/plans/e.md": dict(fresh, issue="7"),
		"docs/plans/f.md": dict(fresh, closed_at=pa._iso(NOW + dt.timedelta(days=30))),
	}
	assert pa.recent_applied_for_collect({pa.RECENT_APPLIED_KEY: bad}, None, NOW, 72) == {}


def test_reask_when_audit_base_predates_applying_pr(monkeypatch: pytest.MonkeyPatch) -> None:
	entry = _recent("a" * 40, before="a" * 40, after="b" * 40, pr="12")
	for route, expect_skip in (({"merged_at": "2026-11-25T10:00:00Z", "state": "closed"}, True), ({"merged_at": None, "state": "closed"}, False), (pa.ReadError("boom"), False)):
		fake = FakeGh({"GET repos/o/r/pulls/12": route})
		monkeypatch.setattr(pa, "gh_api", fake)
		state = _reask_state(entry)
		# Two needs_decision items on the same applying PR read it once.
		state["collect"]["recent_applied"]["docs/plans/b.md"] = dict(entry, issue=11825)
		state["audit"]["result"]["needs_decision"].append({"path": "docs/plans/b.md", "questions": "Q1: which? A) x B) y"})
		out = pa.run_decisions("o/r", state)
		pr_reads = [c for c in fake.calls if c[0] == "GET" and c[1] == "repos/o/r/pulls/12"]
		assert len(pr_reads) == 1
		if expect_skip:
			assert out["suppressed"] == ["docs/plans/a.md", "docs/plans/b.md"] and _issue_posts(fake) == []
		else:
			assert out["suppressed"] == [] and len(_issue_posts(fake)) == 2


def test_applied_close_comment_names_pr_only_when_it_edited_the_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	work = _git_repo(tmp_path)
	base = _git_out(work, "rev-parse", "HEAD")
	monkeypatch.setattr(pa, "_now", lambda: NOW)

	def state(edited: list[str]) -> dict[str, Any]:
		return {
			"audit": {"result": _result(applied_decisions=[{"path": "docs/plans/a.md", "issue": 3}])},
			"collect": {"decision_issues": {"docs/plans/a.md": {"number": 3, "comments": 1}}, "answers": ["docs/plans/a.md"], "input": {"head_sha": base}},
			"apply": {"pr_number": "12", "edited_plans": edited},
		}

	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_decisions("o/r", state([]), work)
	bodies = [b["body"] for m, p, b in fake.calls if m == "POST" and p == "repos/o/r/issues/3/comments"]
	assert len(bodies) == 1 and "#12" not in bodies[0] and "no change to this plan's file" in bodies[0]
	record = out["applied"]["docs/plans/a.md"]
	blob = _git_out(work, "rev-parse", "HEAD:docs/plans/a.md")
	assert record == {"issue": 3, "pr": "", "closed_at": pa._iso(NOW), "blob_before": blob, "blob_after": blob}
	# The maintenance commit edited the plan: the PR is named and recorded.
	(work / "docs" / "plans" / "a.md").write_text("# Plan a.md\n\nRefreshed.\n", encoding="utf-8")
	_git_out(work, "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "-am", "refresh")
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_decisions("o/r", state(["docs/plans/a.md"]), work)
	assert any(m == "POST" and p == "repos/o/r/issues/3/comments" and "#12" in b["body"] for m, p, b in fake.calls)
	record = out["applied"]["docs/plans/a.md"]
	assert record["pr"] == "12" and record["blob_before"] == blob and record["blob_after"] == _git_out(work, "rev-parse", "HEAD:docs/plans/a.md") != blob


def test_next_state_keeps_and_prunes_recent_applied_decisions(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.DECISION_REASK_ENV, raising=False)
	def rec(hours_ago: float, issue: int = 5) -> dict[str, Any]:
		return {"issue": issue, "pr": "", "closed_at": pa._iso(NOW - dt.timedelta(hours=hours_ago)), "blob_before": "", "blob_after": "b" * 40}
	prior = {pa.RECENT_APPLIED_KEY: {"docs/plans/a.md": rec(80), "docs/plans/b.md": rec(10, 4), "docs/plans/c.md": rec(5)}, "decision_issues": {}}
	state = {"gate": {"prior_state": prior}, "decisions": {"applied": {"docs/plans/b.md": rec(0, 9)}}, "error": {"stage": "dispatch", "reason": "x"}}
	data = pa.next_state(state, NOW)
	kept = data[pa.RECENT_APPLIED_KEY]
	assert sorted(kept) == ["docs/plans/b.md", "docs/plans/c.md"] and kept["docs/plans/b.md"]["issue"] == 9
	# The marker round-trips the records.
	assert pa.parse_state_marker(pa.render_state_marker(data))[pa.RECENT_APPLIED_KEY] == kept
	many = {f"docs/plans/p{i:03d}.md": rec(i / 10, i + 1) for i in range(60)}
	data = pa.next_state({"gate": {"prior_state": {pa.RECENT_APPLIED_KEY: many}}, "decisions": {"applied": {}}}, NOW)
	assert len(data[pa.RECENT_APPLIED_KEY]) == pa.RECENT_APPLIED_MAX and "docs/plans/p000.md" in data[pa.RECENT_APPLIED_KEY] and "docs/plans/p059.md" not in data[pa.RECENT_APPLIED_KEY]
	monkeypatch.setenv(pa.DECISION_REASK_ENV, "0")
	assert pa.RECENT_APPLIED_KEY not in pa.next_state(state, NOW)
	# No decisions stage: the prior records are left as they were.
	assert pa.next_state({"gate": {"prior_state": prior}}, NOW)[pa.RECENT_APPLIED_KEY] == prior[pa.RECENT_APPLIED_KEY]


def test_decision_reask_hours_validation(capsys: pytest.CaptureFixture[str]) -> None:
	assert pa.decision_reask_hours_from_env("0") == 0
	assert pa.decision_reask_hours_from_env("720") == 720
	assert pa.decision_reask_hours_from_env("") == 72 and pa.decision_reask_hours_from_env(None) == 72
	assert capsys.readouterr().out == ""
	assert pa.decision_reask_hours_from_env("721") == 72
	assert pa.decision_reask_hours_from_env("abc") == 72
	assert pa.decision_reask_hours_from_env("07") == 72
	assert "::warning::PLAN_AUTOPILOT_DECISION_REASK_HOURS is invalid (configured='abc'; must be an integer 0-720); using 72." in capsys.readouterr().out


def test_plan_blob_reads_committed_blob(tmp_path: Path) -> None:
	work = _git_repo(tmp_path)
	head = _git_out(work, "rev-parse", "HEAD")
	blob = _git_out(work, "rev-parse", "HEAD:docs/plans/a.md")
	assert pa._plan_blob(work, "HEAD", "docs/plans/a.md") == blob
	assert pa._plan_blob(work, head, "docs/plans/a.md") == blob
	assert pa._plan_blob(work, "HEAD", "docs/plans/missing.md") == ""
	assert pa._plan_blob(work, "main", "docs/plans/a.md") == ""
	assert pa._plan_blob(work, "f" * 40, "docs/plans/a.md") == ""
	assert pa._plan_blob(work, "HEAD", "README.md") == ""
	assert pa._plan_blob(None, "HEAD", "docs/plans/a.md") == ""
	assert pa._plan_blob(tmp_path / "nope", "HEAD", "docs/plans/a.md") == ""


def test_closed_decision_records_survive_a_later_write_failure(monkeypatch: pytest.MonkeyPatch) -> None:
	# Issue #12598: a ReadError after one issue closed keeps that issue's record.
	monkeypatch.setattr(pa, "_now", lambda: NOW)
	fake = FakeGh({"POST repos/o/r/issues/4/comments": pa.ReadError("boom")})
	monkeypatch.setattr(pa, "gh_api", fake)
	state = {
		"audit": {"result": _result(applied_decisions=[{"path": "docs/plans/a.md", "issue": 3}, {"path": "docs/plans/b.md", "issue": 4}])},
		"collect": {"decision_issues": {"docs/plans/a.md": {"number": 3, "comments": 1}, "docs/plans/b.md": {"number": 4, "comments": 1}}, "answers": ["docs/plans/a.md", "docs/plans/b.md"]},
		"apply": {},
	}
	sink: dict[str, Any] = {}
	with pytest.raises(pa.ReadError):
		pa.run_decisions("o/r", state, None, sink)
	assert list(sink) == ["docs/plans/a.md"] and sink["docs/plans/a.md"]["issue"] == 3
	data = pa.next_state({"gate": {"prior_state": {}}, "decisions": {"applied": sink}, "error": {"stage": "decisions", "reason": "write_failed"}}, NOW)
	assert list(data[pa.RECENT_APPLIED_KEY]) == ["docs/plans/a.md"]


def test_recent_applied_records_keep_the_marker_under_its_cap(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.DECISION_REASK_ENV, raising=False)
	monkeypatch.setattr(pa, "RECENT_APPLIED_MARKER_MAX_CHARS", 1500)
	many = {f"docs/plans/p{i:03d}.md": {"issue": i + 1, "pr": "", "closed_at": pa._iso(NOW - dt.timedelta(hours=i / 10)), "blob_before": "", "blob_after": "b" * 40} for i in range(20)}
	data = pa.next_state({"gate": {"prior_state": {pa.RECENT_APPLIED_KEY: many}}, "decisions": {"applied": {}}}, NOW)
	kept = data[pa.RECENT_APPLIED_KEY]
	assert 0 < len(kept) < 20 and "docs/plans/p000.md" in kept and "docs/plans/p019.md" not in kept
	assert len(pa.render_state_marker(data)) <= 1500


def test_record_kept_when_close_response_is_lost(monkeypatch: pytest.MonkeyPatch) -> None:
	# Issue #12598: a close PATCH that raises (the response may be lost after
	# GitHub accepted it) still leaves the record for report to persist.
	monkeypatch.setattr(pa, "_now", lambda: NOW)
	fake = FakeGh({"PATCH repos/o/r/issues/3": pa.ReadError("timeout")})
	monkeypatch.setattr(pa, "gh_api", fake)
	state = {
		"audit": {"result": _result(applied_decisions=[{"path": "docs/plans/a.md", "issue": 3}])},
		"collect": {"decision_issues": {"docs/plans/a.md": {"number": 3, "comments": 1}}, "answers": ["docs/plans/a.md"]},
		"apply": {},
	}
	sink: dict[str, Any] = {}
	with pytest.raises(pa.ReadError):
		pa.run_decisions("o/r", state, None, sink)
	assert list(sink) == ["docs/plans/a.md"] and sink["docs/plans/a.md"]["issue"] == 3


# ---------------------------------------------------------------- guard-hold release (issue #12671)

GUARD_Q_ROUTING = "Q1: Move the terminal routing to ai:review-blocked?\nA) Yes (RECOMMENDED)\nB) No\n"
GUARD_Q_MONEY = "Q1: Which position sizing for the BTC ladder?\nA) One percent (RECOMMENDED)\nB) Two percent\n"
GUARD_RELEASE_LINE = "PLAN_AUTOPILOT_GUARD_HOLD outcome=released"


def _broad_guard(monkeypatch: pytest.MonkeyPatch) -> Any:
	"""Simulate the guard before #12397: a bare "routing" also matched."""
	original = pa.HUMAN_ONLY_GUARD_RE
	monkeypatch.setattr(pa, "HUMAN_ONLY_GUARD_RE", re.compile(original.pattern + r"|\brouting\b", original.flags))
	return original


def test_guard_only_hold_is_released_after_the_guard_narrows(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	original = _broad_guard(monkeypatch)
	monkeypatch.setattr(pa, "gh_api", FakeGh({"POST repos/o/r/issues/3/comments": {"id": 91}}))
	entry = pa.run_decisions("o/r", _decisions_state(GUARD_Q_ROUTING))["decision_issues"][PLAN_A]
	assert entry["guard_hold_ids"] == ["Q1"] and entry["human_only_ids"] == ["Q1"] and entry["auto_decided"] == 0
	assert GUARD_RELEASE_LINE not in capsys.readouterr().out
	# The guard narrows (#12397): the same question is released and auto-decided.
	monkeypatch.setattr(pa, "HUMAN_ONLY_GUARD_RE", original)
	asked = pa.decision_questions(pa.decision_body(PLAN_A, GUARD_Q_ROUTING))
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	again = pa.run_decisions("o/r", _decisions_state(GUARD_Q_ROUTING, dict(entry, comments=1), asked))["decision_issues"][PLAN_A]
	assert again["human_only_ids"] == [] and again["guard_hold_ids"] == [] and again["auto_decided"] == 1
	assert any("(plan-autopilot, Q1)" in str(b) for _m, _p, b in fake.calls)
	assert "PLAN_AUTOPILOT_GUARD_HOLD outcome=released plan=docs/plans/a.md issue=3 qid=Q1" in capsys.readouterr().out


def test_model_tagged_hold_survives_a_guard_change(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	original = _broad_guard(monkeypatch)
	monkeypatch.setattr(pa, "gh_api", FakeGh({"POST repos/o/r/issues/3/comments": {"id": 92}}))
	entry = pa.run_decisions("o/r", _decisions_state(GUARD_Q_ROUTING, human_only=["Q1"]))["decision_issues"][PLAN_A]
	assert entry["guard_hold_ids"] == [] and entry["human_only_ids"] == ["Q1"]
	monkeypatch.setattr(pa, "HUMAN_ONLY_GUARD_RE", original)
	asked = pa.decision_questions(pa.decision_body(PLAN_A, GUARD_Q_ROUTING))
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	again = pa.run_decisions("o/r", _decisions_state(GUARD_Q_ROUTING, dict(entry, comments=1), asked))["decision_issues"][PLAN_A]
	assert again["human_only_ids"] == ["Q1"] and again["guard_hold_ids"] == [] and again["auto_decided"] == 0
	assert not any("(plan-autopilot, Q1)" in str(b) for _m, _p, b in fake.calls)
	assert GUARD_RELEASE_LINE not in capsys.readouterr().out


def test_hold_that_still_matches_the_guard_stays(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	monkeypatch.setattr(pa, "gh_api", FakeGh({"POST repos/o/r/issues/3/comments": {"id": 93}}))
	entry = pa.run_decisions("o/r", _decisions_state(GUARD_Q_MONEY))["decision_issues"][PLAN_A]
	assert entry["guard_hold_ids"] == ["Q1"] and entry["human_only_ids"] == ["Q1"]
	asked = pa.decision_questions(pa.decision_body(PLAN_A, GUARD_Q_MONEY))
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	again = pa.run_decisions("o/r", _decisions_state(GUARD_Q_MONEY, dict(entry, comments=1), asked))["decision_issues"][PLAN_A]
	assert again["human_only_ids"] == ["Q1"] and again["guard_hold_ids"] == ["Q1"] and again["auto_decided"] == 0
	assert not any("(plan-autopilot, Q1)" in str(b) for _m, _p, b in fake.calls)
	assert GUARD_RELEASE_LINE not in capsys.readouterr().out


def test_state_without_guard_hold_ids_releases_nothing(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	# A hold stored before #12671 (no guard_hold_ids) on a question the current guard does not match.
	stored = {"number": 3, "comments": 1, "asked_at": "2026-11-24T00:00:00Z", "auto_comment_id": 94, "human_only_open": ["Q1"], "human_only_ids": ["Q1"], "member_qids": []}
	asked = pa.decision_questions(pa.decision_body(PLAN_A, GUARD_Q_ROUTING))
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	again = pa.run_decisions("o/r", _decisions_state(GUARD_Q_ROUTING, stored, asked))["decision_issues"][PLAN_A]
	assert again["human_only_ids"] == ["Q1"] and again["guard_hold_ids"] == [] and again["auto_decided"] == 0
	assert not any("(plan-autopilot, Q1)" in str(b) for _m, _p, b in fake.calls)
	assert GUARD_RELEASE_LINE not in capsys.readouterr().out


def test_member_answered_guard_hold_is_not_released(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	stored = {"number": 3, "comments": 1, "asked_at": "2026-11-24T00:00:00Z", "auto_comment_id": 95, "human_only_open": [], "human_only_ids": ["Q1"], "guard_hold_ids": ["Q1"], "member_qids": ["Q1"]}
	asked = pa.decision_questions(pa.decision_body(PLAN_A, GUARD_Q_ROUTING))
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	again = pa.run_decisions("o/r", _decisions_state(GUARD_Q_ROUTING, stored, asked))["decision_issues"][PLAN_A]
	assert again["human_only_ids"] == ["Q1"] and again["guard_hold_ids"] == [] and again["auto_decided"] == 0
	assert not any("(plan-autopilot, Q1)" in str(b) for _m, _p, b in fake.calls)
	assert GUARD_RELEASE_LINE not in capsys.readouterr().out


def test_collect_carries_guard_hold_ids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	listing = [{"number": 3, "author_association": "OWNER", "comments": 0, "body": pa.decision_body(PLAN_A, GUARD_Q_MONEY)}]
	monkeypatch.setattr(pa, "gh_api", FakeGh({"GET repos/o/r/issues": listing}))
	prior = {"decision_issues": {PLAN_A: {"number": 3, "comments": 0, "asked_at": "", "human_only_ids": ["Q1"], "guard_hold_ids": ["Q1"]}}}
	out = pa.run_collect("o/r", _workdir(tmp_path / "a"), {"gate": {"prior_state": prior}}, "20261126", "a" * 40, "main")
	assert out["decision_issues"][PLAN_A]["guard_hold_ids"] == ["Q1"]
	# A replaced issue for the same plan starts clean.
	listing[0]["number"] = 4
	out = pa.run_collect("o/r", _workdir(tmp_path / "b"), {"gate": {"prior_state": prior}}, "20261126", "a" * 40, "main")
	assert "guard_hold_ids" not in out["decision_issues"][PLAN_A]


def test_guard_hold_released_in_a_refused_run_keeps_its_origin(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	# A refused run holds every question again: the guard-only hold keeps its origin and no release is logged.
	stored = {"number": 3, "comments": 1, "asked_at": "2026-11-24T00:00:00Z", "auto_comment_id": 96, "human_only_open": ["Q1"], "human_only_ids": ["Q1"], "guard_hold_ids": ["Q1"], "member_qids": [], "auto_refused": True}
	asked = pa.decision_questions(pa.decision_body(PLAN_A, GUARD_Q_ROUTING))
	monkeypatch.setattr(pa, "gh_api", FakeGh())
	held = pa.run_decisions("o/r", _decisions_state(GUARD_Q_ROUTING, stored, asked))["decision_issues"][PLAN_A]
	assert held["human_only_ids"] == ["Q1"] and held["guard_hold_ids"] == ["Q1"] and held["auto_decided"] == 0
	assert GUARD_RELEASE_LINE not in capsys.readouterr().out
	# Once the refusal clears, the same hold is released.
	cleared = {k: v for k, v in held.items() if k != "auto_refused"}
	cleared["comments"] = 1
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	again = pa.run_decisions("o/r", _decisions_state(GUARD_Q_ROUTING, cleared, asked))["decision_issues"][PLAN_A]
	assert again["human_only_ids"] == [] and again["guard_hold_ids"] == [] and again["auto_decided"] == 1
	assert "PLAN_AUTOPILOT_GUARD_HOLD outcome=released plan=docs/plans/a.md issue=3 qid=Q1" in capsys.readouterr().out


# ---------------------------------------------------------------- stale checkout and conflicting maintenance PR (issue #12704)

PIPELINE_LOGIN = "pipeline-bot"
PR_HEAD = "e" * 40
MOVED_TIP = "d" * 40


def _status_with(data: dict[str, Any]) -> list[dict[str, Any]]:
	return [{"number": 2, "author_association": "OWNER", "body": f"{pa.TRACKER_MARKER}\n{pa.render_state_marker(data)}"}]


def _bot_commit(subject: str | None = None, author: str = "github-actions[bot]", committer: str = "github-actions[bot]") -> dict[str, Any]:
	message = (subject or pa.MAINTENANCE_COMMIT_SUBJECTS["refresh"]) + "\n\nRefs #2"
	return {"author": {"login": author}, "committer": {"login": committer}, "commit": {"message": message}}


def _conflict_routes(mergeable: Any, prior: dict[str, Any] | None = None, commits: Any = None, comments: Any = None, author: str = PIPELINE_LOGIN) -> dict[str, Any]:
	pr = {"number": 9, "user": {"login": author}, "head": {"ref": "ai/plan-autopilot-20261125-abcdef0", "repo": {"full_name": "o/r"}}, "base": {"ref": "main"}, "created_at": "2026-11-25T11:00:00Z"}
	data = {pa.MAINTENANCE_CONFLICT_KEY: prior} if prior is not None else {}
	routes = _gate_routes(prs=[pr], status=_status_with(data))
	# More specific prefixes first: FakeGh matches the first route by prefix.
	routes["GET repos/o/r/pulls/9/commits"] = commits if commits is not None else [_bot_commit()]
	routes["GET repos/o/r/pulls/9/comments"] = comments if comments is not None else []
	routes["GET repos/o/r/pulls/9"] = {"number": 9, "mergeable": mergeable, "head": {"sha": PR_HEAD}}
	routes["GET user"] = {"login": PIPELINE_LOGIN}
	return routes


def _observed(minutes_ago: int) -> dict[str, Any]:
	return {"pr": 9, "head_sha": PR_HEAD, "first_seen_at": pa._iso(NOW - dt.timedelta(minutes=minutes_ago))}


def _writes(fake: FakeGh) -> list[tuple[str, str, Any]]:
	return [c for c in fake.calls if c[0] != "GET"]


def test_gate_proceeds_when_checkout_is_tip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	fake = FakeGh(_gate_routes())
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_gate("o/r", _workdir(tmp_path), 24, NOW)
	assert (out["proceed"], out["reason"]) == (True, "idle")
	assert ("GET", "repos/o/r/git/ref/heads/main", None) in fake.calls


def test_gate_skips_stale_checkout_without_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.setattr(pa, "gh_api", FakeGh(_gate_routes(status=_status_with({"last_audit_sha": "x"}), tip=MOVED_TIP)))
	out = pa.run_gate("o/r", _workdir(tmp_path), 24, NOW)
	assert (out["proceed"], out["reason"], out["save_marker"]) == (False, "stale_checkout", False)
	assert "ccccccc" in capsys.readouterr().out
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	report = pa.run_report("o/r", {"gate": out}, NOW)
	assert (report["outcome"], report["reason"], report["save_marker"]) == ("skip", "stale_checkout", False)
	assert "PLAN_AUTOPILOT outcome=skip reason=stale_checkout" in report["line"]


def test_gate_tip_read_failure_is_read_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	for tip in (pa.ReadError("boom"), "not-a-sha"):
		monkeypatch.setattr(pa, "gh_api", FakeGh(_gate_routes(tip=tip)))
		out = pa.run_gate("o/r", _workdir(tmp_path / str(len(list(tmp_path.iterdir())))), 24, NOW)
		assert (out["proceed"], out["reason"], out["save_marker"]) == (False, "read_failed", False)
	# A checkout whose HEAD cannot be read is no proof either.
	monkeypatch.setattr(pa, "_git_head", lambda _w: "")
	monkeypatch.setattr(pa, "gh_api", FakeGh(_gate_routes()))
	out = pa.run_gate("o/r", _workdir(tmp_path / "nohead"), 24, NOW)
	assert (out["proceed"], out["reason"], out["save_marker"]) == (False, "read_failed", False)


def _dropped_state(work: Path) -> dict[str, Any]:
	head = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
	result = _result(refreshed=[{"path": "docs/plans/a.md", "stale": "x", "changed": "y"}], recommendation={"kind": "single", "plans": ["docs/plans/b.md"], "rationale": "r"})
	return {
		"repo": "o/r",
		"gate": {"proceed": True, "status_issue": "8", "wrapper": "ai-orchestrate.yml", "prior_state": {"last_audit_sha": "old"}},
		"audit": {"completed": True, "result": result},
		"collect": {"input": {"head_sha": head}, "answers": []},
	}


def test_apply_drops_audit_when_plans_changed_on_default_branch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	work = _git_repo(tmp_path)
	head = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
	(work / "docs" / "plans" / "a.md").write_text("# Plan a.md\n\nRefreshed goal.\n", encoding="utf-8")
	state = _dropped_state(work)
	fake = FakeGh({
		"GET repos/o/r/git/ref/heads/main": {"object": {"sha": MOVED_TIP}},
		"GET repos/o/r/compare/": {"status": "ahead", "files": [{"filename": "scripts/x.py"}, {"filename": "docs/plans/a.md"}]},
	})
	monkeypatch.setattr(pa, "gh_api", fake)
	applied = pa.run_apply("o/r", work, tmp_path, state, "t", "20261125")
	assert applied == {"pr_number": "", "edited_plans": [], "branch": "", "dropped": "default_branch_moved"}
	assert ("GET", f"repos/o/r/compare/{head}...{MOVED_TIP}", None) in fake.calls
	# Nothing committed, pushed, created or opened.
	assert _writes(fake) == []
	assert subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip() == head
	state["apply"] = applied
	# Dispatch and decisions do nothing.
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	dispatch = pa.run_dispatch("o/r", work, state, NOW)
	assert dispatch["skip_reason"] == "default_branch_moved" and dispatch["dispatched_plans"] == [] and fake.calls == []
	pa.save_state(state)
	assert pa.cmd_decisions(argparse.Namespace(repo="o/r", workdir=str(work))) == 0
	assert "decisions" not in pa.load_state() and fake.calls == []
	# Report: outcome skip, no marker, the last audit stays the recorded one.
	report = pa.run_report("o/r", state, NOW)
	assert (report["outcome"], report["reason"], report["save_marker"]) == ("skip", "default_branch_moved", False)
	assert "PLAN_AUTOPILOT outcome=skip reason=default_branch_moved" in report["line"]
	body = next(b["body"] for m, p, b in fake.calls if m == "PATCH" and p == "repos/o/r/issues/8")
	assert pa.parse_state_marker(body)["last_audit_sha"] == "old" and "## Classification" not in body


def test_apply_goes_on_when_only_code_changed_on_default_branch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	work = _git_repo(tmp_path)
	state = _dropped_state(work)
	fake = FakeGh({
		"GET repos/o/r/git/ref/heads/main": {"object": {"sha": MOVED_TIP}},
		"GET repos/o/r/compare/": {"status": "ahead", "files": [{"filename": "scripts/x.py"}, {"filename": "docs/other.md"}]},
	})
	monkeypatch.setattr(pa, "gh_api", fake)
	head = state["collect"]["input"]["head_sha"]
	applied = pa.run_apply("o/r", work, tmp_path, state, "t", "20261125")
	assert applied == {"pr_number": "", "edited_plans": [], "branch": ""}
	# The moved tip was compared, and only code changed: apply went on.
	assert ("GET", f"repos/o/r/compare/{head}...{MOVED_TIP}", None) in fake.calls
	state["apply"] = applied
	assert pa.decide_outcome(state)[1] != "default_branch_moved"


def test_audit_base_superseded_fails_safe(monkeypatch: pytest.MonkeyPatch) -> None:
	base = "a" * 40
	monkeypatch.setattr(pa, "gh_api", FakeGh({"GET repos/o/r/git/ref/heads/main": {"object": {"sha": base}}}))
	assert pa.audit_base_superseded("o/r", base) is False
	for compare, expected in (
		({"status": "ahead", "files": [{"filename": "src/a.py"}]}, False),
		({"status": "ahead", "files": [{"filename": "docs/completed/a.md"}]}, True),
		({"status": "ahead", "files": [{"filename": "src/a.md", "previous_filename": "docs/plans/a.md"}]}, True),
		({"status": "ahead", "files": [{"filename": pa.REGISTRY_PATH}]}, True),
		({"status": "diverged", "files": []}, True),
		({"status": "ahead"}, True),
		({"status": "ahead", "files": [{"filename": "src/a.py"}] * pa.COMPARE_FILES_CAP}, True),
	):
		monkeypatch.setattr(pa, "gh_api", FakeGh({"GET repos/o/r/git/ref/heads/main": {"object": {"sha": MOVED_TIP}}, "GET repos/o/r/compare/": compare}))
		assert pa.audit_base_superseded("o/r", base) is expected, compare
	monkeypatch.setattr(pa, "gh_api", FakeGh({"GET repos/o/r/git/ref/heads/main": pa.ReadError("boom")}))
	with pytest.raises(pa.ReadError):
		pa.audit_base_superseded("o/r", base)


def test_gate_waits_on_first_conflict_observation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	fake = FakeGh(_conflict_routes(False))
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_gate("o/r", _workdir(tmp_path), 24, NOW)
	assert (out["proceed"], out["reason"], out["save_marker"]) == (False, "maintenance_pr_open", False)
	assert out[pa.MAINTENANCE_CONFLICT_KEY] == {"pr": 9, "head_sha": PR_HEAD, "first_seen_at": pa._iso(NOW)}
	assert _writes(fake) == []
	# The report stores the observation in the status issue's state marker.
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	pa.run_report("o/r", {"gate": out}, NOW)
	body = next(b["body"] for m, p, b in fake.calls if m == "PATCH" and p == "repos/o/r/issues/2")
	assert pa.parse_state_marker(body)[pa.MAINTENANCE_CONFLICT_KEY] == out[pa.MAINTENANCE_CONFLICT_KEY]


def test_gate_closes_own_conflicting_maintenance_pr_after_two_observations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	# Seen once: wait.
	fake = FakeGh(_conflict_routes(False))
	monkeypatch.setattr(pa, "gh_api", fake)
	first = pa.run_gate("o/r", _workdir(tmp_path / "1"), 24, NOW)
	assert first["reason"] == "maintenance_pr_open" and _writes(fake) == []
	observation = first[pa.MAINTENANCE_CONFLICT_KEY]
	# Ten minutes later: still waiting, the first observation is kept.
	fake = FakeGh(_conflict_routes(False, prior=observation))
	monkeypatch.setattr(pa, "gh_api", fake)
	early = pa.run_gate("o/r", _workdir(tmp_path / "2"), 24, NOW + dt.timedelta(minutes=10))
	assert (early["reason"], early["save_marker"]) == ("maintenance_pr_open", False) and _writes(fake) == []
	assert pa.MAINTENANCE_CONFLICT_KEY not in early
	# A new head commit starts the wait again.
	fake = FakeGh(_conflict_routes(False, prior=dict(observation, head_sha="f" * 40)))
	monkeypatch.setattr(pa, "gh_api", fake)
	moved = pa.run_gate("o/r", _workdir(tmp_path / "3"), 24, NOW + dt.timedelta(minutes=20))
	assert moved["reason"] == "maintenance_pr_open" and _writes(fake) == []
	assert moved[pa.MAINTENANCE_CONFLICT_KEY]["first_seen_at"] == pa._iso(NOW + dt.timedelta(minutes=20))
	# Seen again 15 minutes after the first: closed, the audit runs.
	fake = FakeGh(_conflict_routes(False, prior=observation))
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_gate("o/r", _workdir(tmp_path / "4"), 24, NOW + dt.timedelta(minutes=15))
	assert (out["proceed"], out["reason"]) == (True, "idle")
	assert out[pa.MAINTENANCE_CONFLICT_KEY] is None and out["stale_pr"] == ""
	writes = _writes(fake)
	assert writes[0] == ("PATCH", "repos/o/r/pulls/9", {"state": "closed"})
	assert writes[1][:2] == ("POST", "repos/o/r/issues/9/comments") and "not mergeable since 2026-11-25T12:00:00Z" in writes[1][2]["body"]
	assert len(writes) == 2  # the branch is not deleted
	data = pa.next_state({"gate": dict(out, prior_state={pa.MAINTENANCE_CONFLICT_KEY: observation})}, NOW)
	assert pa.MAINTENANCE_CONFLICT_KEY not in data


def test_gate_close_failure_closes_nothing_and_comment_failure_goes_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	routes = _conflict_routes(False, prior=_observed(20))
	routes["PATCH repos/o/r/pulls/9"] = pa.ReadError("boom")
	monkeypatch.setattr(pa, "gh_api", FakeGh(routes))
	out = pa.run_gate("o/r", _workdir(tmp_path / "1"), 24, NOW)
	assert (out["proceed"], out["reason"], out["save_marker"]) == (False, "read_failed", False)
	routes = _conflict_routes(False, prior=_observed(20))
	routes["POST repos/o/r/issues/9/comments"] = pa.ReadError("boom")
	monkeypatch.setattr(pa, "gh_api", FakeGh(routes))
	assert pa.run_gate("o/r", _workdir(tmp_path / "2"), 24, NOW)["proceed"] is True


def test_gate_never_closes_conflicting_pr_with_foreign_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	for commits in (
		[_bot_commit(), _bot_commit(author="alice")],
		[_bot_commit(committer="alice")],
		[_bot_commit(subject="fix: tweak the plan by hand")],
		[{"author": None, "committer": {"login": "github-actions[bot]"}, "commit": {"message": pa.MAINTENANCE_COMMIT_SUBJECTS["archive"]}}],
	):
		fake = FakeGh(_conflict_routes(False, prior=_observed(20), commits=commits))
		monkeypatch.setattr(pa, "gh_api", fake)
		out = pa.run_gate("o/r", _workdir(tmp_path / str(len(list(tmp_path.iterdir())))), 24, NOW)
		assert (out["proceed"], out["reason"], out["save_marker"]) == (False, "maintenance_pr_open", True), commits
		assert _writes(fake) == []
	# A PR some other account opened is never closed and never inspected.
	fake = FakeGh(_conflict_routes(False, prior=_observed(20), author="alice"))
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_gate("o/r", _workdir(tmp_path / "other"), 24, NOW)
	assert (out["reason"], out["save_marker"]) == ("maintenance_pr_open", True) and _writes(fake) == []
	assert "repos/o/r/pulls/9" not in [p for _m, p, _b in fake.calls]


def test_gate_never_closes_conflicting_pr_with_person_review_comment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	comments = [{"user": {"login": "some-bot[bot]", "type": "Bot"}}, {"user": {"login": "alice", "type": "User"}}]
	fake = FakeGh(_conflict_routes(False, prior=_observed(20), comments=comments))
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_gate("o/r", _workdir(tmp_path), 24, NOW)
	assert (out["proceed"], out["reason"], out["save_marker"]) == (False, "maintenance_pr_open", True)
	assert _writes(fake) == []


def test_gate_mergeable_null_is_no_observation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	for prior in (None, _observed(20)):
		fake = FakeGh(_conflict_routes(None, prior=prior))
		monkeypatch.setattr(pa, "gh_api", fake)
		out = pa.run_gate("o/r", _workdir(tmp_path / str(len(list(tmp_path.iterdir())))), 24, NOW)
		assert (out["proceed"], out["reason"], out["save_marker"]) == (False, "maintenance_pr_open", False)
		assert pa.MAINTENANCE_CONFLICT_KEY not in out and _writes(fake) == []
		assert not [p for _m, p, _b in fake.calls if "/commits" in p]
	# mergeable=true clears a recorded observation and waits for the merge.
	fake = FakeGh(_conflict_routes(True, prior=_observed(20)))
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_gate("o/r", _workdir(tmp_path / "true"), 24, NOW)
	assert (out["reason"], out["save_marker"], out[pa.MAINTENANCE_CONFLICT_KEY]) == ("maintenance_pr_open", True, None)
	# A failed read closes nothing.
	routes = _conflict_routes(False, prior=_observed(20))
	routes["GET repos/o/r/pulls/9"] = pa.ReadError("boom")
	fake = FakeGh(routes)
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_gate("o/r", _workdir(tmp_path / "fail"), 24, NOW)
	assert (out["reason"], out["save_marker"]) == ("read_failed", False) and _writes(fake) == []


def test_next_state_sets_and_clears_maintenance_conflict() -> None:
	observation = _observed(0)
	key = pa.MAINTENANCE_CONFLICT_KEY
	assert pa.next_state({"gate": {key: observation, "prior_state": {}}}, NOW)[key] == observation
	assert key not in pa.next_state({"gate": {key: None, "prior_state": {key: observation}}}, NOW)
	assert pa.next_state({"gate": {"prior_state": {key: observation}}}, NOW)[key] == observation


def _autofix_commit(subject: str | None = None, author_email: str = "claude-bot@users.noreply.invalid", committer_email: str = "codex-bot@users.noreply.invalid") -> dict[str, Any]:
	# How GitHub lists a review autofix commit: its .invalid emails link it to
	# no account, so the author and committer objects are null.
	return {
		"author": None,
		"committer": None,
		"commit": {"message": subject or pa.PIPELINE_FIX_COMMIT_SUBJECT, "author": {"email": author_email}, "committer": {"email": committer_email}},
	}


def test_gate_closes_conflicting_pr_with_pipeline_review_fix_commits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	commits = [_bot_commit(), _autofix_commit(), _autofix_commit(subject=pa.PIPELINE_RESOLVE_COMMIT_SUBJECT)]
	fake = FakeGh(_conflict_routes(False, prior=_observed(20), commits=commits))
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_gate("o/r", _workdir(tmp_path / "1"), 24, NOW)
	assert (out["proceed"], out["reason"]) == (True, "idle")
	assert ("PATCH", "repos/o/r/pulls/9", {"state": "closed"}) in _writes(fake)
	# The audit input no longer lists the closed PR as open.
	assert [p["number"] for p in out["open_prs"]] == []
	for index, foreign in enumerate((
		# A person's manual fix from the operator-step commands.
		_bot_commit(subject="Apply the review fix to docs/plans/a.md (PR #9)", author=PIPELINE_LOGIN, committer=PIPELINE_LOGIN),
		# The autofix subject from a linked account is not an autofix commit.
		_bot_commit(subject=pa.PIPELINE_FIX_COMMIT_SUBJECT),
		# An unlinked commit with another email or another subject.
		_autofix_commit(author_email="alice@example.com"),
		_autofix_commit(subject="[ai-autofix] apply PR fixes and more"),
		_autofix_commit(subject=pa.PIPELINE_RESOLVE_COMMIT_SUBJECT, author_email="alice@example.com"),
	)):
		fake = FakeGh(_conflict_routes(False, prior=_observed(20), commits=[_bot_commit(), foreign]))
		monkeypatch.setattr(pa, "gh_api", fake)
		out = pa.run_gate("o/r", _workdir(tmp_path / f"foreign{index}"), 24, NOW)
		assert (out["reason"], out["save_marker"]) == ("maintenance_pr_open", True) and _writes(fake) == [], foreign


def test_gate_pipeline_login_review_comment_counts_as_a_person(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	# The pipeline login can be a person's account: its own review comment blocks the close.
	comments = [{"user": {"login": PIPELINE_LOGIN, "type": "User"}, "body": "Please keep this plan."}]
	fake = FakeGh(_conflict_routes(False, prior=_observed(20), comments=comments))
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_gate("o/r", _workdir(tmp_path / "1"), 24, NOW)
	assert (out["reason"], out["save_marker"]) == ("maintenance_pr_open", True) and _writes(fake) == []
	# A pipeline thread-resolution reply does not.
	comments = [{"user": {"login": PIPELINE_LOGIN, "type": "User"}, "body": f"{pa.PIPELINE_REVIEW_REPLY_MARKER}PRRT_x -->\nAI autofix did not apply this suggestion"}]
	fake = FakeGh(_conflict_routes(False, prior=_observed(20), comments=comments))
	monkeypatch.setattr(pa, "gh_api", fake)
	assert pa.run_gate("o/r", _workdir(tmp_path / "2"), 24, NOW)["proceed"] is True


def test_gate_drops_conflict_record_when_no_maintenance_pr_is_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.setattr(pa, "gh_api", FakeGh(_gate_routes(status=_status_with({pa.MAINTENANCE_CONFLICT_KEY: _observed(20)}))))
	out = pa.run_gate("o/r", _workdir(tmp_path), 24, NOW)
	assert out["proceed"] is True and out[pa.MAINTENANCE_CONFLICT_KEY] is None
	assert pa.MAINTENANCE_CONFLICT_KEY not in pa.next_state({"gate": out}, NOW)


def _update_branch_commit(author: str = PIPELINE_LOGIN, committer: str = "web-flow", subject: str = "Merge branch 'main' into ai/plan-autopilot-20261125-abcdef0", parents: int = 2, verified: bool = True) -> dict[str, Any]:
	# How GitHub lists the merge commit PUT pulls/{n}/update-branch writes.
	return {
		"author": {"login": author},
		"committer": {"login": committer},
		"parents": [{"sha": str(i) * 40} for i in range(parents)],
		"commit": {"message": subject, "verification": {"verified": verified}},
	}


def test_gate_closes_conflicting_pr_with_pipeline_update_branch_merge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	# Issue #12704: the review pipeline's base sync merges main into the PR.
	fake = FakeGh(_conflict_routes(False, prior=_observed(20), commits=[_bot_commit(), _update_branch_commit()]))
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_gate("o/r", _workdir(tmp_path / "1"), 24, NOW)
	assert (out["proceed"], out["reason"]) == (True, "idle")
	assert ("PATCH", "repos/o/r/pulls/9", {"state": "closed"}) in _writes(fake)
	for index, foreign in enumerate((
		# A person's "Update branch" click.
		_update_branch_commit(author="alice"),
		# Not committed by GitHub.
		_update_branch_commit(committer=PIPELINE_LOGIN),
		# Another subject, another base, or a non-merge commit.
		_update_branch_commit(subject="Merge branch 'dev' into ai/plan-autopilot-20261125-abcdef0"),
		_update_branch_commit(subject="Merge branch 'main' into ai/plan-autopilot-20261125-abcdef0 and more"),
		_update_branch_commit(parents=1),
		# An unverified signature.
		_update_branch_commit(verified=False),
	)):
		fake = FakeGh(_conflict_routes(False, prior=_observed(20), commits=[_bot_commit(), foreign]))
		monkeypatch.setattr(pa, "gh_api", fake)
		out = pa.run_gate("o/r", _workdir(tmp_path / f"foreign{index}"), 24, NOW)
		assert (out["reason"], out["save_marker"]) == ("maintenance_pr_open", True) and _writes(fake) == [], foreign


def test_gate_does_not_close_when_pr_changes_during_conflict_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	# Issue #12704: the PR is read again right before the close; a push or a
	# review comment that landed after the listings closes nothing.
	for index, changed in enumerate(({"head": {"sha": "f" * 40}}, {"state": "closed"}, {"review_comments": 1})):
		reads: list[int] = []

		def detail(_path: str, _body: Any, changed: dict[str, Any] = changed, reads: list[int] = reads) -> dict[str, Any]:
			reads.append(1)
			base = {"number": 9, "mergeable": False, "head": {"sha": PR_HEAD}, "state": "open", "review_comments": 0}
			return dict(base, **changed) if len(reads) > 1 else base

		routes = _conflict_routes(False, prior=_observed(20))
		routes["GET repos/o/r/pulls/9"] = detail
		fake = FakeGh(routes)
		monkeypatch.setattr(pa, "gh_api", fake)
		out = pa.run_gate("o/r", _workdir(tmp_path / f"changed{index}"), 24, NOW)
		assert (out["proceed"], out["reason"], out["save_marker"]) == (False, "maintenance_pr_open", False), changed
		assert _writes(fake) == [] and len(reads) == 2


# --- issue #12895: complete auto answer sets that are never applied ------------------


def _unapplied_state(entry: dict[str, Any], **result: Any) -> dict[str, Any]:
	return {
		"audit": {"result": _result(**result)},
		"collect": {"decision_issues": {PLAN_A: entry}, "collected_at": pa._iso(NOW), "asked_questions": {}, "answers": [PLAN_A]},
	}


def test_auto_complete_set_unapplied_past_bound_logs_and_rearms(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv(pa.DECISION_UNAPPLIED_ENV, raising=False)
	monkeypatch.setattr(pa, "_now", lambda: NOW)
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	forwarded = pa._iso(NOW - dt.timedelta(hours=49))
	entry = {"number": 3, "comments": 4, "asked_at": "2026-11-20T00:00:00Z", pa.AUTO_FORWARDED_FIELD: forwarded}
	out = pa.run_decisions("o/r", _unapplied_state(entry))
	line = f"{pa.DECISION_LOG_PREFIX} outcome=unapplied reason=auto_complete_not_applied plan={PLAN_A} issue=3"
	assert capsys.readouterr().out.count(line) == 1
	kept = out["decision_issues"][PLAN_A]
	assert kept["comments"] == -1 and out["unapplied"] == [PLAN_A]
	assert kept[pa.AUTO_FORWARDED_FIELD] == forwarded and kept[pa.AUTO_UNAPPLIED_LOGGED_FIELD] == pa._iso(NOW)
	assert not [c for c in fake.calls if c[0] != "GET"]
	# Within the bound of the last line: nothing is logged again.
	monkeypatch.setattr(pa, "_now", lambda: NOW + dt.timedelta(hours=10))
	again = pa.run_decisions("o/r", _unapplied_state(dict(kept)))
	assert again["unapplied"] == [] and "outcome=unapplied" not in capsys.readouterr().out
	# One bound later it is logged once more.
	monkeypatch.setattr(pa, "_now", lambda: NOW + dt.timedelta(hours=49))
	later = pa.run_decisions("o/r", _unapplied_state(dict(kept)))
	assert later["unapplied"] == [PLAN_A] and capsys.readouterr().out.count(line) == 1
	# Inside the bound, a forged future timestamp or the bound off: nothing.
	monkeypatch.setattr(pa, "_now", lambda: NOW)
	for stamp in (pa._iso(NOW - dt.timedelta(hours=47)), pa._iso(NOW + dt.timedelta(hours=100)), "garbage"):
		out = pa.run_decisions("o/r", _unapplied_state(dict(entry, **{pa.AUTO_FORWARDED_FIELD: stamp})))
		assert out["unapplied"] == [], stamp
	monkeypatch.setenv(pa.DECISION_UNAPPLIED_ENV, "0")
	assert pa.run_decisions("o/r", _unapplied_state(dict(entry)))["unapplied"] == []
	assert "outcome=unapplied" not in capsys.readouterr().out


def test_refused_auto_set_never_logs_unapplied(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	monkeypatch.delenv(pa.DECISION_UNAPPLIED_ENV, raising=False)
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	monkeypatch.setattr(pa, "_now", lambda: NOW)
	monkeypatch.setattr(pa, "gh_api", FakeGh({"POST repos/o/r/issues/3/comments": {"id": 77}}))
	forwarded = pa._iso(NOW - dt.timedelta(hours=60))
	refused = {"number": 3, "comments": 4, "asked_at": "2026-11-20T00:00:00Z", "auto_refused": True, pa.AUTO_FORWARDED_FIELD: forwarded}
	out = pa.run_decisions("o/r", _unapplied_state(refused))
	assert out["unapplied"] == [] and "outcome=unapplied" not in capsys.readouterr().out
	# Asked again with the same questions after the set was forwarded: refused,
	# so the timer is cleared.
	entry = {"number": 3, "comments": 4, "asked_at": "2026-11-20T00:00:00Z", pa.AUTO_FORWARDED_FIELD: forwarded}
	asked = pa.decision_questions(pa.decision_body(PLAN_A, AUTO_Q))
	state = _decisions_state(AUTO_Q, entry=entry, asked=asked, answers=[PLAN_A])
	out = pa.run_decisions("o/r", state)
	kept = out["decision_issues"][PLAN_A]
	assert out["unapplied"] == [] and pa.AUTO_FORWARDED_FIELD not in kept and kept.get("auto_refused") is True
	assert "outcome=unapplied" not in capsys.readouterr().out


def test_reasked_same_questions_keep_the_unapplied_timer(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	monkeypatch.setattr(pa, "_now", lambda: NOW)
	monkeypatch.setattr(pa, "gh_api", FakeGh({"POST repos/o/r/issues/3/comments": {"id": 77}}))
	forwarded = pa._iso(NOW - dt.timedelta(hours=5))
	entry = {"number": 3, "comments": 4, "asked_at": "2026-11-20T00:00:00Z", pa.AUTO_FORWARDED_FIELD: forwarded}
	asked = pa.decision_questions(pa.decision_body(PLAN_A, AUTO_Q))
	kept = pa.run_decisions("o/r", _decisions_state(AUTO_Q, entry=entry, asked=asked))["decision_issues"][PLAN_A]
	assert kept[pa.AUTO_FORWARDED_FIELD] == forwarded
	changed = pa.run_decisions("o/r", _decisions_state(AUTO_Q, entry=dict(entry), asked="Q1: something else"))["decision_issues"][PLAN_A]
	assert pa.AUTO_FORWARDED_FIELD not in changed


def test_collect_stamps_the_first_forward_of_a_complete_auto_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	out = _collect_with(monkeypatch, tmp_path / "one", AUTO_Q, [_auto_comment(AUTO_Q)])
	assert out["decision_issues"][PLAN_A][pa.AUTO_FORWARDED_FIELD] == out["collected_at"]
	issue_body = pa.decision_body(PLAN_A, AUTO_Q)
	comments = [_auto_comment(AUTO_Q)]
	listing = [{"number": 3, "author_association": "OWNER", "comments": 1, "body": issue_body}]
	monkeypatch.setattr(pa, "gh_api", FakeGh({"GET repos/o/r/issues/3/comments": comments, "GET repos/o/r/issues": listing}))
	earlier = "2026-11-20T00:00:00Z"
	for name, number, expected in (("keep", 3, earlier), ("replaced", 9, None)):
		prior = {"decision_issues": {PLAN_A: {"number": number, "comments": -1, "asked_at": "2026-11-24T00:00:00Z", "auto_comment_id": 77,
			pa.AUTO_FORWARDED_FIELD: earlier, pa.AUTO_UNAPPLIED_LOGGED_FIELD: earlier}}}
		got = pa.run_collect("o/r", _workdir(tmp_path / name), {"gate": {"prior_state": prior}}, "20261126", "a" * 40, "main")
		seen = got["decision_issues"][PLAN_A]
		# A replaced issue starts clean: nothing from the old issue is carried.
		assert seen.get(pa.AUTO_FORWARDED_FIELD) == expected, name
		assert (pa.AUTO_UNAPPLIED_LOGGED_FIELD in seen) is (expected is not None), name
	# While a human-only question is open the set is incomplete: the timer stops.
	waiting = _collect_with(monkeypatch, tmp_path / "two", AUTO_Q_HUMAN, [_auto_comment(AUTO_Q_HUMAN)])
	assert pa.AUTO_FORWARDED_FIELD not in waiting["decision_issues"][PLAN_A]


def test_decision_unapplied_hours_validation(capsys: pytest.CaptureFixture[str]) -> None:
	assert pa.decision_unapplied_hours_from_env("0") == 0
	assert pa.decision_unapplied_hours_from_env("720") == 720
	assert pa.decision_unapplied_hours_from_env("") == 48 and pa.decision_unapplied_hours_from_env(None) == 48
	assert capsys.readouterr().out == ""
	assert pa.decision_unapplied_hours_from_env("721") == 48
	assert pa.decision_unapplied_hours_from_env("abc") == 48
	assert "::warning::PLAN_AUTOPILOT_DECISION_UNAPPLIED_HOURS is invalid (configured='abc'; must be an integer 0-720); using 48." in capsys.readouterr().out


def test_status_report_lists_decisions_not_applied(monkeypatch: pytest.MonkeyPatch) -> None:
	monkeypatch.delenv(pa.DECISION_UNAPPLIED_ENV, raising=False)
	forwarded = pa._iso(NOW - dt.timedelta(hours=50))
	stuck = {"number": 3, "comments": -1, pa.AUTO_FORWARDED_FIELD: forwarded}
	report = pa.render_report({"gate": {}, "decisions": {"decision_issues": {PLAN_A: stuck}}}, "no_change", "x", {}, NOW)
	assert "## Decisions not applied" in report
	assert f"- `{PLAN_A}` — #3: auto answers forwarded since {forwarded}, not applied yet" in report
	for entry in (dict(stuck, auto_refused=True), dict(stuck, **{pa.AUTO_FORWARDED_FIELD: pa._iso(NOW - dt.timedelta(hours=2))}), {"number": 3}):
		report = pa.render_report({"gate": {}, "decisions": {"decision_issues": {PLAN_A: entry}}}, "no_change", "x", {}, NOW)
		assert "## Decisions not applied" not in report


def test_reasked_unforwarded_complete_set_rearms_and_logs_past_bound(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
	"""#12895: a complete auto set the audit asks again (same questions, not forwarded this run) is re-armed."""
	monkeypatch.delenv(pa.AUTO_DECIDE_ENV, raising=False)
	monkeypatch.delenv(pa.DECISION_UNAPPLIED_ENV, raising=False)
	monkeypatch.setattr(pa, "_now", lambda: NOW)
	monkeypatch.setattr(pa, "gh_api", FakeGh({"POST repos/o/r/issues/3/comments": {"id": 77}}))
	asked = pa.decision_questions(pa.decision_body(PLAN_A, AUTO_Q))
	first = pa.run_decisions("o/r", _decisions_state(AUTO_Q, entry={"number": 3, "comments": 4, "asked_at": "2026-11-20T00:00:00Z"}, asked=asked))["decision_issues"][PLAN_A]
	assert first.get("auto_comment_id") == 77 and first.get("auto_hash")
	capsys.readouterr()
	# The comment is unchanged (hash skip writes nothing) and the stored count
	# matches: without a re-arm the next collect would skip the plan forever.
	# State written before the timer existed: no timer, but still re-armed.
	stale = dict(first, comments=4)
	stale.pop(pa.AUTO_FORWARDED_FIELD, None)
	fake = FakeGh()
	monkeypatch.setattr(pa, "gh_api", fake)
	out = pa.run_decisions("o/r", _decisions_state(AUTO_Q, entry=stale, asked=asked))
	assert out["decision_issues"][PLAN_A]["comments"] == -1 and out["unapplied"] == []
	assert not [c for c in fake.calls if "comments" in c[1] and c[0] != "GET"]
	# Timer past the bound: the unapplied line is logged although the plan was asked again.
	forwarded = pa._iso(NOW - dt.timedelta(hours=49))
	out = pa.run_decisions("o/r", _decisions_state(AUTO_Q, entry=dict(stale, **{pa.AUTO_FORWARDED_FIELD: forwarded}), asked=asked))
	kept = out["decision_issues"][PLAN_A]
	line = f"{pa.DECISION_LOG_PREFIX} outcome=unapplied reason=auto_complete_not_applied plan={PLAN_A} issue=3"
	assert out["unapplied"] == [PLAN_A] and capsys.readouterr().out.count(line) == 1
	assert kept["comments"] == -1 and kept[pa.AUTO_FORWARDED_FIELD] == forwarded


_UNEXPECTED_REASON_RE = re.compile(r"^PLAN_AUTOPILOT outcome=error reason=(\S+) stage=apply$", re.MULTILINE)


def _apply_args(tmp_path: Path) -> argparse.Namespace:
	return argparse.Namespace(repo="o/r", workdir=str(tmp_path), support=str(tmp_path))


def test_cmd_apply_unexpected_exception_logs_reason_and_reraises(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
	"""2027-01-02 analysis R3/C1: an unexpected apply failure logs a structured line, then re-raises."""
	def _boom(*_a: Any, **_k: Any) -> Any:
		raise KeyError("boom")

	monkeypatch.setattr(pa, "run_apply", _boom)
	with pytest.raises(KeyError):
		pa.cmd_apply(_apply_args(tmp_path))
	out = capsys.readouterr().out
	assert "PLAN_AUTOPILOT outcome=error reason=unexpected_keyerror stage=apply" in out.splitlines()
	match = _UNEXPECTED_REASON_RE.search(out)
	assert match and re.fullmatch(r"[a-z_]{1,40}", match.group(1))
	# The exception message is never logged.
	assert "boom" not in out


def test_cmd_apply_unexpected_reason_token_is_bounded(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
	class VeryLongCustomFailure9WithDigitsAndMoreTextHere(Exception):
		pass

	def _boom(*_a: Any, **_k: Any) -> Any:
		raise VeryLongCustomFailure9WithDigitsAndMoreTextHere("x")

	monkeypatch.setattr(pa, "run_apply", _boom)
	with pytest.raises(VeryLongCustomFailure9WithDigitsAndMoreTextHere):
		pa.cmd_apply(_apply_args(tmp_path))
	match = _UNEXPECTED_REASON_RE.search(capsys.readouterr().out)
	assert match
	token = match.group(1)
	assert token.startswith("unexpected_") and len(token) <= 40
	assert re.fullmatch(r"[a-z_]{1,40}", token)
	assert token == "unexpected_verylongcustomfailure_withdig"
	assert "9" not in token and "failure_with" in token


def test_cmd_apply_apply_error_path_unchanged(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
	def _refuse(*_a: Any, **_k: Any) -> Any:
		raise pa.ApplyError("push_failed", "detail")

	monkeypatch.setattr(pa, "run_apply", _refuse)
	assert pa.cmd_apply(_apply_args(tmp_path)) == 1
	out = capsys.readouterr().out
	assert "PLAN_AUTOPILOT outcome=error reason=push_failed stage=apply" in out
	assert "unexpected_" not in out
