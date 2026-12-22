"""Issue #11331: the orchestrator stall recovery ``attempt_merge`` arm acts.

The arm in ``execute_stall_recovery_action`` used to log "Main merge loop
will retry" and do nothing, so an approved, green PR with no merge-queue
label (its merge-lease grant dispatched a review that took the
``clean_same_head`` skip, then ``revoked_idle`` dropped it) never merged and
the judge escalated it to a human. The arm is extracted from
``scripts/orchestrate_poll_process.sh`` and run with stubbed helpers, so the
outcome mapping, the increment behaviour and the trusted head-gate check are
checked against the real shell text.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
POLLER = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
POLLER_TEXT = POLLER.read_text(encoding="utf-8")

START_ANCHOR = "    attempt_merge)\n      # Issue #11331"
STOP_ANCHOR = "    close_and_reissue)\n"
GOOD_SHA = "a" * 40
LOGIN = "pipeline-bot"


def _arm_text() -> str:
	assert POLLER_TEXT.count(START_ANCHOR) == 1
	start = POLLER_TEXT.index(START_ANCHOR)
	assert start > POLLER_TEXT.index("execute_stall_recovery_action() {")
	assert start < POLLER_TEXT.index("run_standalone_stall_recovery() {")
	stop = POLLER_TEXT.index(STOP_ANCHOR, start)
	return POLLER_TEXT[start:stop]


SCRIPT_TEMPLATE = """set -euo pipefail
_resolve_issue_implementation_pr() {
  STALL_IMPL_PR_FAILURE_REASON="${STUB_RESOLVE_REASON:-}"
  [ "${STUB_RESOLVE_RC}" = 0 ] || return 1
  STALL_IMPL_PR_NUM="${STUB_PR_NUM}"
  STALL_IMPL_PR_JSON="${STUB_PR_JSON}"
  return 0
}
_stall_merge_required_checks_enabled() { [ "${STUB_CHAIN_ON}" = true ]; }
unblock_trusted_login() { UNBLOCK_TRUSTED_LOGIN="${STUB_LOGIN}"; }
gh_retry() { "$@"; }
_safe_gh_jq() {
  printf '_safe_gh_jq %s\\n' "$*" >> "$CALLS_FILE"
  case "$*" in
    */labels*)
      # Live labels read: STUB_LABELS when set, else the PR body's labels.
      [ "${STUB_LABELS_RC:-0}" = 0 ] || return 1
      if [ -n "${STUB_LABELS:-}" ]; then printf '%s' "${STUB_LABELS}"; else jq -c '.labels' <<< "${STUB_PR_JSON}"; fi
      return 0
      ;;
  esac
  [ "${STUB_STATUSES_RC}" = 0 ] || return 1
  printf '%s' "${STUB_STATUSES}"
}
_standalone_attempt_merge_required_checks() {
  printf '_standalone_attempt_merge_required_checks %s\\n' "$*" >> "$CALLS_FILE"
  STALL_MERGE_REFUSAL_REASON="${STUB_REFUSAL}"
  STALL_MERGE_CHECKS_IN_FLIGHT="${STUB_IN_FLIGHT}"
  PR_BASE_FRESHNESS_OUTCOME="${STUB_FRESHNESS}"
  MERGE_LEASE_REASON="${STUB_LEASE_REASON:-}"
  return "${STUB_CHAIN_RC}"
}
_merge_lease_label_wait() { printf '_merge_lease_label_wait %s\\n' "$*" >> "$CALLS_FILE"; }
tg_notify() { printf '%s\\n' "$1" >> "$NOTIFY_FILE"; }
_gh_url() { printf 'https://github.com/o/r/%s' "$1"; }
merge_case() {
  local issue_num=7 stall_minutes=70 recovery_count=1
  local GITHUB_REPOSITORY=o/r
  STALL_RECOVERY_SHOULD_INCREMENT="false"
  STALL_RECOVERY_EFFECTIVE_ACTION="attempt_merge"
  case attempt_merge in
__ARM__
  esac
  printf 'EFFECTIVE=%s\\n' "${STALL_RECOVERY_EFFECTIVE_ACTION}"
  printf 'INCREMENT=%s\\n' "${STALL_RECOVERY_SHOULD_INCREMENT}"
}
merge_case
"""


def _statuses(state: str = "success", login: str = LOGIN) -> str:
	return json.dumps([
		{"id": 2, "context": "ai-review/head-gate", "state": state, "created_at": "2026-12-15T10:00:00Z", "creator": {"login": login}},
		{"id": 1, "context": "ai-review/head-gate", "state": "pending", "created_at": "2026-12-15T09:00:00Z", "creator": {"login": LOGIN}},
	])


def _pr_json(head_repo: str = "o/r", base: str = "main", labels: list[str] | None = None, with_labels: bool = True) -> str:
	body: dict = {"number": 42, "state": "open", "mergeable": True, "head": {"sha": GOOD_SHA, "ref": "ai/issue-7",
		"repo": {"full_name": head_repo}}, "base": {"ref": base}}
	if with_labels:
		body["labels"] = [{"name": n} for n in (labels or [])]
	return json.dumps(body)


def _run(tmp_path: Path, **overrides: str) -> dict:
	if shutil.which("jq") is None:
		pytest.skip("jq binary not available in test environment")
	script = SCRIPT_TEMPLATE.replace("__ARM__", _arm_text())
	calls = tmp_path / "calls.txt"
	notify = tmp_path / "notify.txt"
	calls.write_text("")
	notify.write_text("")
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"CALLS_FILE": str(calls),
		"NOTIFY_FILE": str(notify),
		"STUB_CHAIN_ON": "true",
		"STUB_RESOLVE_RC": "0",
		"STUB_RESOLVE_REASON": "",
		"STUB_PR_NUM": "42",
		"STUB_PR_JSON": _pr_json(),
		"STUB_LOGIN": LOGIN,
		"STUB_STATUSES_RC": "0",
		"STUB_STATUSES": _statuses(),
		"STUB_REFUSAL": "",
		"STUB_IN_FLIGHT": "false",
		"STUB_FRESHNESS": "",
		"STUB_CHAIN_RC": "0",
	}
	env.update(overrides)
	res = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60)
	assert res.returncode == 0, res.stdout + res.stderr
	fields = dict(line.split("=", 1) for line in res.stdout.splitlines() if line.startswith(("EFFECTIVE=", "INCREMENT=")))
	return {"out": res.stdout, "calls": calls.read_text().splitlines(), "notify": notify.read_text(), **fields}


def _merge_log(out: str) -> list[str]:
	return [ln for ln in out.splitlines() if ln.startswith("ORCH_STALL_MERGE ")]


def test_lease_wait_requeues_without_spending_budget(tmp_path: Path) -> None:
	r = _run(tmp_path, STUB_CHAIN_RC="1", STUB_REFUSAL="base_not_fresh", STUB_FRESHNESS="lease_wait", STUB_LEASE_REASON="held")
	assert _merge_log(r["out"]) == [f"ORCH_STALL_MERGE issue=7 pr=42 head={GOOD_SHA} outcome=requeued reason=merge_lease_wait"]
	# The lease gate owns the label decision (a live holder waiting on
	# holder_shares_paths stays unlabelled for the review sweep).
	assert not [c for c in r["calls"] if c.startswith("_merge_lease_label_wait")]
	assert r["EFFECTIVE"] == "attempt_merge_requeued_merge_lease_wait"
	assert r["INCREMENT"] == "false"
	assert "Merge attempt: requeued" in r["notify"]


def test_approved_green_pr_is_merged(tmp_path: Path) -> None:
	r = _run(tmp_path)
	assert _merge_log(r["out"]) == [f"ORCH_STALL_MERGE issue=7 pr=42 head={GOOD_SHA} outcome=merge_requested reason=approved_green"]
	assert f"_standalone_attempt_merge_required_checks 7 42 open true {GOOD_SHA} main ai/issue-7" in r["calls"]
	assert r["EFFECTIVE"] == "attempt_merge_merge_requested"
	assert r["INCREMENT"] == "true"


@pytest.mark.parametrize("statuses", [
	_statuses(state="failure"),
	_statuses(login="someone-else"),
	json.dumps([]),
	"not json",
])
def test_not_approved_refuses_and_never_runs_the_chain(tmp_path: Path, statuses: str) -> None:
	r = _run(tmp_path, STUB_STATUSES=statuses)
	assert _merge_log(r["out"]) == [f"ORCH_STALL_MERGE issue=7 pr=42 head={GOOD_SHA} outcome=refused reason=not_approved"]
	assert not [c for c in r["calls"] if c.startswith("_standalone_attempt_merge_required_checks")]
	assert r["EFFECTIVE"] == "attempt_merge_refused_not_approved"
	assert r["INCREMENT"] == "true"


def test_unreadable_statuses_or_login_refuse(tmp_path: Path) -> None:
	for overrides in ({"STUB_STATUSES_RC": "1"}, {"STUB_LOGIN": ""}):
		r = _run(tmp_path, **overrides)
		assert r["EFFECTIVE"] == "attempt_merge_refused_not_approved", overrides
		assert not [c for c in r["calls"] if c.startswith("_standalone_attempt_merge_required_checks")], overrides


def test_pr_lookup_failure_skips_without_spending_budget(tmp_path: Path) -> None:
	r = _run(tmp_path, STUB_RESOLVE_RC="1", STUB_RESOLVE_REASON="pr_fetch_failed")
	assert _merge_log(r["out"]) == ["ORCH_STALL_MERGE issue=7 pr=- head=invalid outcome=skipped reason=pr_lookup_failed"]
	assert r["EFFECTIVE"] == "attempt_merge_skipped_pr_lookup_failed"
	assert r["INCREMENT"] == "false"


def test_no_implementation_pr_counts_the_attempt(tmp_path: Path) -> None:
	r = _run(tmp_path, STUB_RESOLVE_RC="1", STUB_RESOLVE_REASON="no_pr")
	assert r["EFFECTIVE"] == "attempt_merge_skipped_no_implementation_pr"
	assert r["INCREMENT"] == "true"


def test_other_refusals_count_and_in_flight_checks_do_not(tmp_path: Path) -> None:
	r = _run(tmp_path, STUB_CHAIN_RC="1", STUB_REFUSAL="not_mergeable")
	assert r["EFFECTIVE"] == "attempt_merge_refused_not_mergeable"
	assert r["INCREMENT"] == "true"
	r = _run(tmp_path, STUB_CHAIN_RC="1", STUB_REFUSAL="checks_incomplete", STUB_IN_FLIGHT="true")
	assert r["EFFECTIVE"] == "attempt_merge_skipped_checks_in_flight"
	assert r["INCREMENT"] == "false"
	r = _run(tmp_path, STUB_CHAIN_RC="1", STUB_REFUSAL="base_not_fresh", STUB_FRESHNESS="release_gate_hold")
	assert r["EFFECTIVE"] == "attempt_merge_skipped_release_gate_hold"
	assert r["INCREMENT"] == "false"


def test_fork_head_gets_no_head_ref(tmp_path: Path) -> None:
	r = _run(tmp_path, STUB_PR_JSON=_pr_json(head_repo="attacker/r"))
	chain = [c for c in r["calls"] if c.startswith("_standalone_attempt_merge_required_checks")]
	assert chain == [f"_standalone_attempt_merge_required_checks 7 42 open true {GOOD_SHA} main "]


def test_switch_off_keeps_the_legacy_body(tmp_path: Path) -> None:
	r = _run(tmp_path, STUB_CHAIN_ON="false")
	assert "Issue #7 stuck at ready-to-merge. Main merge loop will retry." in r["out"]
	assert "Merge loop will retry." in r["notify"]
	assert _merge_log(r["out"]) == ["ORCH_STALL_MERGE issue=7 pr=- head=invalid outcome=legacy reason=required_checks_chain_disabled"]
	assert r["calls"] == []
	assert r["EFFECTIVE"] == "attempt_merge"
	assert r["INCREMENT"] == "true"


def test_not_planned_source_issue_counts_the_attempt(tmp_path: Path) -> None:
	r = _run(tmp_path, STUB_CHAIN_RC="1", STUB_REFUSAL="base_not_fresh", STUB_FRESHNESS="lease_wait",
		STUB_LEASE_REASON="source_issue_not_planned")
	assert _merge_log(r["out"]) == [f"ORCH_STALL_MERGE issue=7 pr=42 head={GOOD_SHA} outcome=refused reason=source_issue_not_planned"]
	assert not [c for c in r["calls"] if c.startswith("_merge_lease_label_wait")]
	assert r["EFFECTIVE"] == "attempt_merge_refused_source_issue_not_planned"
	assert r["INCREMENT"] == "true"


def test_integration_base_stays_with_the_main_merge_loop(tmp_path: Path) -> None:
	r = _run(tmp_path, STUB_PR_JSON=_pr_json(base="orchestrator/project-12"))
	assert _merge_log(r["out"]) == [f"ORCH_STALL_MERGE issue=7 pr=42 head={GOOD_SHA} outcome=legacy reason=integration_main_loop"]
	assert r["calls"] == []
	assert r["EFFECTIVE"] == "attempt_merge"
	assert r["INCREMENT"] == "true"


def test_auto_merge_kill_switch_keeps_the_legacy_body(tmp_path: Path) -> None:
	r = _run(tmp_path, ENABLE_AUTO_MERGE="false")
	assert _merge_log(r["out"]) == ["ORCH_STALL_MERGE issue=7 pr=- head=invalid outcome=legacy reason=auto_merge_disabled"]
	assert r["calls"] == []
	assert r["EFFECTIVE"] == "attempt_merge"
	assert r["INCREMENT"] == "true"


def test_same_repo_head_compares_case_insensitively(tmp_path: Path) -> None:
	r = _run(tmp_path, STUB_PR_JSON=_pr_json(head_repo="O/R"))
	chain = [c for c in r["calls"] if c.startswith("_standalone_attempt_merge_required_checks")]
	assert chain == [f"_standalone_attempt_merge_required_checks 7 42 open true {GOOD_SHA} main ai/issue-7"]


def test_invalid_integration_pattern_fails_closed(tmp_path: Path) -> None:
	r = _run(tmp_path, ORCH_INTEGRATION_BRANCH_PATTERN="([")
	assert _merge_log(r["out"]) == [f"ORCH_STALL_MERGE issue=7 pr=42 head={GOOD_SHA} outcome=legacy reason=integration_main_loop"]
	assert r["calls"] == []


@pytest.mark.parametrize("label", [
	"ai:needs-human",
	"ai:review-blocked",
	"ai:merge-queued",
	"ai:security-pass-failed",
	"e2e-smoke-test",
	"AI:Needs-Human",
])
def test_block_label_refuses_and_never_runs_the_chain(tmp_path: Path, label: str) -> None:
	# The merge-on-grant block list: a PR parked by a human, the e2e gate or
	# the merge train is never merged by the stall arm.
	r = _run(tmp_path, STUB_PR_JSON=_pr_json(labels=["ai:ready-to-merge", label]))
	assert _merge_log(r["out"]) == [f"ORCH_STALL_MERGE issue=7 pr=42 head={GOOD_SHA} outcome=refused reason=blocked_by_{label.lower()}"]
	assert not [c for c in r["calls"] if c.startswith("_standalone_attempt_merge_required_checks")]
	assert r["EFFECTIVE"] == "attempt_merge_refused_blocked"
	assert r["INCREMENT"] == "true"


def test_unreadable_labels_refuse(tmp_path: Path) -> None:
	r = _run(tmp_path, STUB_PR_JSON=_pr_json(with_labels=False))
	assert _merge_log(r["out"]) == [f"ORCH_STALL_MERGE issue=7 pr=42 head={GOOD_SHA} outcome=refused reason=labels_unavailable"]
	assert not [c for c in r["calls"] if c.startswith("_standalone_attempt_merge_required_checks")]
	assert r["EFFECTIVE"] == "attempt_merge_refused_labels_unavailable"
	assert r["INCREMENT"] == "true"


def test_unrelated_labels_do_not_block(tmp_path: Path) -> None:
	r = _run(tmp_path, STUB_PR_JSON=_pr_json(labels=["ai:ready-to-merge", "ai:merge-lease-wait"]))
	assert r["EFFECTIVE"] == "attempt_merge_merge_requested"


def test_label_added_after_the_cached_body_refuses(tmp_path: Path) -> None:
	# The pulls/<n> body can come from the per-cycle cache; the live labels
	# read sees a hold a human added since.
	r = _run(tmp_path, STUB_PR_JSON=_pr_json(labels=["ai:ready-to-merge"]),
		STUB_LABELS=json.dumps([{"name": "ai:ready-to-merge"}, {"name": "ai:needs-human"}]))
	assert _merge_log(r["out"]) == [f"ORCH_STALL_MERGE issue=7 pr=42 head={GOOD_SHA} outcome=refused reason=blocked_by_ai:needs-human"]
	assert any(c.startswith("_safe_gh_jq repos/o/r/issues/42/labels") for c in r["calls"])
	assert not [c for c in r["calls"] if c.startswith("_standalone_attempt_merge_required_checks")]


def test_failed_live_labels_read_refuses(tmp_path: Path) -> None:
	for overrides in ({"STUB_LABELS_RC": "1"}, {"STUB_LABELS": "{}"}):
		r = _run(tmp_path, **overrides)
		assert r["EFFECTIVE"] == "attempt_merge_refused_labels_unavailable", overrides
		assert not [c for c in r["calls"] if c.startswith("_standalone_attempt_merge_required_checks")], overrides
