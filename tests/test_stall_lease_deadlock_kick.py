"""Issue #11087 (unblock fix-up for #10944): the merge-lease / final-CI
deadlock kick in standalone stall recovery's attempt_merge arm.

A PR under ai:merge-lease-wait whose head gate is green but whose head has no
`ci/final` status waits for that status, and only the overlap -> ready_first
path ever starts the missing run. After a base_not_fresh / checks_incomplete
refusal (no final CI in flight) the arm now calls _stall_lease_deadlock_kick
(scripts/orchestrate_poll_process.sh), which calls _merge_lease_deadlock_kick
(scripts/pr_checks_lib.sh): base_sync, final_ci or none, one
`STALL_LEASE_DEADLOCK pr= head= action= reason=` line, return 0 (not counted)
or 1 (counted as before).

The helpers are extracted and run with stubbed API primitives.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.agents_doc import agents_text

REPO_ROOT = Path(__file__).resolve().parent.parent
POLLER = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
LIB = REPO_ROOT / "scripts" / "pr_checks_lib.sh"
PREFIX = "STALL_LEASE_DEADLOCK"

HEAD = "a" * 40
OTHER_HEAD = "b" * 40
LEASE_PR_JSON = json.dumps({"number": 416, "state": "open", "labels": [{"name": "ai:merge-lease-wait"}]})
PLAIN_PR_JSON = json.dumps({"number": 416, "state": "open", "labels": [{"name": "ai:done"}]})
GATE_GREEN = json.dumps([{"context": "ai-review/head-gate", "state": "success"}])
NO_RUNS = json.dumps({"workflow_runs": []})


def _runs(status: str, conclusion: str | None, head: str = HEAD) -> str:
	return json.dumps({"workflow_runs": [{
		"path": ".github/workflows/ci.yml",
		"head_sha": head,
		"status": status,
		"conclusion": conclusion,
		"display_title": "CI",
	}]})


def _function(text: str, signature: str) -> str:
	start = text.index(signature)
	end = text.index("\n}\n", start) + 3
	return text[start:end]


def _decision_def(text: str) -> str:
	start = text.index("PR_FINAL_CI_JQ_DECISION_DEF='")
	end = text.index("end;'\n", start) + len("end;'\n")
	return text[start:end]


def _sources() -> str:
	lib = LIB.read_text(encoding="utf-8")
	poller = POLLER.read_text(encoding="utf-8")
	return "".join([
		_decision_def(lib),
		_function(lib, "_merge_lease_deadlock_has_wait_label()\n{"),
		_function(lib, "_merge_lease_deadlock_log()\n{"),
		_function(lib, "_merge_lease_deadlock_kick()\n{"),
		_function(poller, "_stall_lease_deadlock_kick_enabled()\n{"),
		_function(poller, "_stall_lease_deadlock_kick()\n{"),
	])


STUBS = r'''
gh_retry() { "$@"; }
_safe_gh_jq() {
	echo "read $*" >> "$LOG"
	case "$*" in
		*"/statuses?"*)
			[ "${STATUSES_FAIL:-0}" = "1" ] && return 1
			printf '%s' "${STATUSES_JSON}"
			;;
		*"/runs?head_sha="*)
			[ "${RUNS_FAIL:-0}" = "1" ] && return 1
			printf '%s' "${RUNS_JSON}"
			;;
		*) return 1 ;;
	esac
}
_pr_base_sync_for_fresh_ci() { echo "update $*" >> "$LOG"; return "${UPDATE_RC:-0}"; }
_pr_ensure_final_ci() {
	echo "ensure $* wf=${REVIEW_FINAL_CI_WORKFLOW:-} no_update=${PR_FINAL_CI_WIRING_NO_UPDATE:-} runs=${PR_FINAL_CI_RUNS_JSON:+given} base=${PR_FINAL_CI_BASE_REF:-}" >> "$LOG"
	PR_FINAL_CI_OUTCOME="${ENSURE_OUTCOME:-dispatched}"
	PR_FINAL_CI_REASON="${ENSURE_REASON:-no_run}"
	PR_FINAL_CI_WIRING_OUTCOME="${ENSURE_WIRING:-}"
	return 0
}
'''


def _run(tmp_path: Path, calls: list[tuple[str, str]], env: dict[str, str] | None = None) -> tuple[list[str], list[str]]:
	"""Run the wrapper once per (head, refusal) in one shell; return the
	output lines and the stubbed API calls."""
	log = tmp_path / "calls.log"
	log.write_text("", encoding="utf-8")
	seen = tmp_path / "seen"
	seen.write_text("", encoding="utf-8")
	body = ""
	for idx, (head, refusal) in enumerate(calls):
		if idx:
			# The arm resets these before every wait (and so before every kick).
			body += 'PR_FINAL_CI_OUTCOME=""\nPR_FINAL_CI_REASON=""\nPR_FINAL_CI_WIRING_OUTCOME=""\nPR_FINAL_CI_REFUSED_UPDATE_OUTCOME=""\n'
		body += (
			"rc=0\n"
			f'_stall_lease_deadlock_kick 501 416 {head} main "${{HEAD_REF-ai/issue-501}}" {refusal} "${{PR_JSON}}" || rc=$?\n'
			'echo "RESULT rc=${rc} action=${MERGE_LEASE_DEADLOCK_ACTION} reason=${MERGE_LEASE_DEADLOCK_REASON}"\n'
		)
	script = "set -euo pipefail\n" + STUBS + _sources() + body
	run_env = {k: v for k, v in os.environ.items() if not k.startswith(("STALL_LEASE_", "PR_BASE_", "PR_CHECKS_", "PR_FINAL_CI_", "MERGE_LEASE_", "HEAD_REF", "REVIEW_FINAL_CI_", "_OPP_STALL_MERGE_"))}
	run_env.update({
		"LOG": str(log),
		"GITHUB_REPOSITORY": "owner/repo",
		# The poller captures the step's workflow at startup and unsets
		# REVIEW_FINAL_CI_WORKFLOW (#9732); the wrapper reads only the capture.
		"_OPP_STALL_MERGE_FINAL_CI_WORKFLOW": "ci.yml",
		"_STALL_LEASE_DEADLOCK_KICK_SEEN_FILE": str(seen),
		"PR_JSON": LEASE_PR_JSON,
		"STATUSES_JSON": GATE_GREEN,
		"RUNS_JSON": NO_RUNS,
	})
	run_env.update(env or {})
	res = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=run_env, check=False, timeout=60)
	assert res.returncode == 0, res.stdout + res.stderr
	api = [line for line in log.read_text(encoding="utf-8").splitlines() if line]
	return res.stdout.splitlines(), api


def _lines(out: list[str], prefix: str) -> list[str]:
	return [line for line in out if line.startswith(prefix + " ") or line.startswith(prefix)]


# --- switch ---------------------------------------------------------------------------------


def test_switch_parsing():
	fn = _function(POLLER.read_text(encoding="utf-8"), "_stall_lease_deadlock_kick_enabled()\n{")
	script = fn + 'rc=0\n_stall_lease_deadlock_kick_enabled || rc=$?\necho "rc=${rc}"\n'

	def run(value):
		env = {k: v for k, v in os.environ.items() if k != "STALL_LEASE_DEADLOCK_KICK_ENABLED"}
		if value is not None:
			env["STALL_LEASE_DEADLOCK_KICK_ENABLED"] = value
		res = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, check=False)
		assert res.returncode == 0, res.stderr
		return res.stdout

	for value in (None, "", "TRUE", "true", " True "):
		out = run(value)
		assert out.strip().endswith("rc=0"), (value, out)
		assert "::warning::" not in out
	for value in ("false", "FALSE", " False "):
		out = run(value)
		assert out.strip().endswith("rc=1"), (value, out)
		assert "::warning::" not in out
	out = run("maybe")
	assert out.strip().endswith("rc=1"), out
	assert "::warning::STALL_LEASE_DEADLOCK_KICK_ENABLED has invalid value; treating as false" in out


# --- the three outcomes -----------------------------------------------------------------------


@pytest.mark.parametrize("env", [
	{"PR_BASE_FRESHNESS_OUTCOME": "unknown", "PR_BASE_FRESHNESS_HEAD_SHA": HEAD, "PR_BASE_FRESHNESS_BEHIND_BY": "3"},
	{"PR_BASE_FRESHNESS_OUTCOME": "unknown", "PR_JSON": json.dumps({"number": 416, "mergeable_state": "behind", "labels": [{"name": "ai:merge-lease-wait"}]})},
	{"PR_BASE_FRESHNESS_OUTCOME": "unknown", "PR_BASE_FRESHNESS_HEAD_SHA": HEAD, "PR_BASE_FRESHNESS_BEHIND_BY": "0"},
	# A stale side channel from another PR is never read for base_not_fresh.
	{"PR_BASE_FRESHNESS_OUTCOME": "unknown", "PR_FINAL_CI_OUTCOME": "dispatched"},
])
def test_base_not_fresh_without_freshness_update_is_counted_and_never_updates(tmp_path, env):
	# Freshness failed closed (no lease-gated update this call): the kick
	# never issues an update-branch itself (it would bypass the merge lease)
	# and starts no final CI on a head the base must still reach.
	out, api = _run(tmp_path, [(HEAD, "base_not_fresh")], env)
	assert _lines(out, PREFIX) == [f"STALL_LEASE_DEADLOCK pr=416 head={HEAD} action=none reason=freshness_unknown"]
	assert out[-1] == "RESULT rc=1 action=none reason=freshness_unknown"
	assert not [c for c in api if c.startswith(("update ", "ensure "))]


@pytest.mark.parametrize("runs_env", [{}, {"RUNS_FAIL": "1"}, {"RUNS_JSON": _runs("completed", "failure")}])
def test_base_sync_reuses_freshness_update(tmp_path, runs_env):
	# The accepted lease-gated update decides before any runs read, so a
	# failed or red listing for the old head never counts the pass.
	out, api = _run(tmp_path, [(HEAD, "base_not_fresh")], {"PR_BASE_FRESH_UPDATE_OUTCOME": "accepted", **runs_env})
	assert out[-1] == "RESULT rc=0 action=base_sync reason=freshness_update_accepted"
	assert not [c for c in api if c.startswith(("update ", "ensure "))]
	assert not [c for c in api if "/runs?head_sha=" in c]


def test_final_ci_dispatched_once_for_checks_incomplete(tmp_path):
	out, api = _run(tmp_path, [(HEAD, "checks_incomplete")])
	assert _lines(out, PREFIX) == [f"STALL_LEASE_DEADLOCK pr=416 head={HEAD} action=final_ci reason=no_run"]
	assert out[-1] == "RESULT rc=0 action=final_ci reason=no_run"
	ensures = [c for c in api if c.startswith("ensure ")]
	# The arm wait's update mode (lease-gated wiring update) and the base ref.
	assert ensures == [f"ensure owner/repo 416 {HEAD} ai/issue-501 wf=ci.yml no_update= runs=given base=main"]
	assert not [c for c in api if c.startswith("update ")]


def test_e2e_smoke_test_pr_stays_check_only(tmp_path):
	pr_json = json.dumps({"number": 416, "labels": [{"name": "ai:merge-lease-wait"}, {"name": "e2e-smoke-test"}]})
	out, api = _run(tmp_path, [(HEAD, "checks_incomplete")], {"PR_JSON": pr_json})
	assert out[-1] == "RESULT rc=0 action=final_ci reason=no_run"
	assert [c for c in api if c.startswith("ensure ")] == [f"ensure owner/repo 416 {HEAD} ai/issue-501 wf=ci.yml no_update=true runs=given base=main"]


def test_wiring_behind_update_is_a_base_sync(tmp_path):
	out, api = _run(tmp_path, [(HEAD, "checks_incomplete"), (HEAD, "checks_incomplete")], {
		"ENSURE_OUTCOME": "deferred",
		"ENSURE_REASON": "ci_wiring_behind",
		"ENSURE_WIRING": "updated",
	})
	assert [line for line in out if line.startswith("RESULT")] == [
		"RESULT rc=0 action=base_sync reason=ci_wiring_behind",
		"RESULT rc=0 action=none reason=already_kicked",
	]
	assert len([c for c in api if c.startswith("ensure ")]) == 1
	assert not [c for c in api if c.startswith("update ")]


def test_final_ci_dispatched_by_the_wait_is_not_dispatched_again(tmp_path):
	# The 0-minute wait dispatched final CI and still returned failed; its
	# runs listing predates the dispatch.
	out, api = _run(tmp_path, [(HEAD, "checks_incomplete")], {
		"PR_FINAL_CI_OUTCOME": "dispatched",
		"PR_CHECKS_RUNS_READ": "true",
		"PR_CHECKS_RUNS_RAW_JSON": NO_RUNS,
	})
	assert _lines(out, PREFIX) == [f"STALL_LEASE_DEADLOCK pr=416 head={HEAD} action=none reason=final_ci_in_flight"]
	assert out[-1] == "RESULT rc=0 action=none reason=final_ci_in_flight"
	assert not [c for c in api if c.startswith(("ensure ", "update "))]
	assert not [c for c in api if "/runs?head_sha=" in c]


def test_wait_wiring_update_is_a_base_sync_without_second_call(tmp_path):
	out, api = _run(tmp_path, [(HEAD, "checks_incomplete")], {
		"PR_FINAL_CI_OUTCOME": "deferred",
		"PR_FINAL_CI_REASON": "ci_wiring_behind",
		"PR_FINAL_CI_WIRING_OUTCOME": "requested",
	})
	assert out[-1] == "RESULT rc=0 action=base_sync reason=ci_wiring_behind"
	assert not [c for c in api if c.startswith(("ensure ", "update "))]


@pytest.mark.parametrize("refused_update,outcome,reason", [
	# On `updated`, _pr_base_sync_dispatch_final_ci ran _pr_ensure_final_ci on
	# the update head, which overwrote the wait's outcome and reason.
	("updated", "exists", "in_flight"),
	("updated", "dispatched", "no_run"),
	("updated", "dispatch_failed", "read_failed"),
	("updated", "deferred", "release_gate_active"),
	("requested", "dispatch_failed", "dispatch_refused"),
])
def test_wait_refused_dispatch_base_update_is_a_base_sync(tmp_path, refused_update, outcome, reason):
	# The wait's dispatch was refused and _pr_final_ci_refused_base_update
	# updated the branch from its base: a base sync, not counted, and no
	# second dispatch or update from the kick, whatever outcome the update
	# head's own final-CI call left behind.
	out, api = _run(tmp_path, [(HEAD, "checks_incomplete")], {
		"PR_FINAL_CI_OUTCOME": outcome,
		"PR_FINAL_CI_REASON": reason,
		"PR_FINAL_CI_REFUSED_UPDATE_OUTCOME": refused_update,
		"PR_CHECKS_RUNS_READ": "true",
		"PR_CHECKS_RUNS_RAW_JSON": NO_RUNS,
	})
	assert _lines(out, PREFIX) == [f"STALL_LEASE_DEADLOCK pr=416 head={HEAD} action=base_sync reason=dispatch_refused_base_update"]
	assert out[-1] == "RESULT rc=0 action=base_sync reason=dispatch_refused_base_update"
	assert not [c for c in api if c.startswith(("ensure ", "update "))]
	assert not [c for c in api if "/runs?head_sha=" in c]
	assert (tmp_path / "seen").read_text(encoding="utf-8").splitlines() == [f"416:{HEAD}"]


def test_checks_incomplete_reuses_the_wait_listing(tmp_path):
	out, api = _run(tmp_path, [(HEAD, "checks_incomplete")], {
		"PR_CHECKS_RUNS_READ": "true",
		"PR_CHECKS_RUNS_RAW_JSON": NO_RUNS,
		"RUNS_FAIL": "1",
	})
	assert out[-1] == "RESULT rc=0 action=final_ci reason=no_run"
	assert not [c for c in api if "/runs?head_sha=" in c]


NONE_CASES = {
	"gate_not_success": ({"STATUSES_JSON": json.dumps([{"context": "ai-review/head-gate", "state": "pending"}])}, "checks_incomplete", "gate_not_success"),
	"final_ci_status_pending": (
		{"STATUSES_JSON": json.dumps([
			{"context": "ci/final", "state": "pending"},
			{"context": "ai-review/head-gate", "state": "success"},
		])},
		"checks_incomplete",
		"final_ci_status_pending",
	),
	"statuses_unavailable": ({"STATUSES_FAIL": "1"}, "checks_incomplete", "statuses_unavailable"),
	"statuses_not_array": ({"STATUSES_JSON": "{}"}, "checks_incomplete", "statuses_unavailable"),
	"runs_unavailable": ({"RUNS_FAIL": "1"}, "checks_incomplete", "runs_unavailable"),
	"final_ci_failed": ({"RUNS_JSON": _runs("completed", "failure")}, "checks_incomplete", "final_ci_failed"),
	"final_ci_run_without_status": ({"RUNS_JSON": _runs("completed", "success")}, "checks_incomplete", "final_ci_run_without_status"),
	"final_ci_dispatch_failed": ({"ENSURE_OUTCOME": "dispatch_failed"}, "checks_incomplete", "final_ci_dispatch_failed"),
	"final_ci_deferred_wiring_held": (
		{"ENSURE_OUTCOME": "deferred", "ENSURE_REASON": "ci_wiring_behind", "ENSURE_WIRING": "held"},
		"checks_incomplete",
		"final_ci_deferred",
	),
	"wait_deferred_release_gate": (
		{"PR_FINAL_CI_OUTCOME": "deferred", "PR_FINAL_CI_REASON": "release_gate_active"},
		"checks_incomplete",
		"final_ci_deferred",
	),
	# The wait's own dispatch attempt failed: no second attempt this pass.
	"wait_dispatch_failed": (
		{"PR_FINAL_CI_OUTCOME": "dispatch_failed", "PR_CHECKS_RUNS_READ": "true", "PR_CHECKS_RUNS_RAW_JSON": NO_RUNS},
		"checks_incomplete",
		"final_ci_dispatch_failed",
	),
	# A refused dispatch the wait did not answer with a base update.
	"wait_dispatch_refused_no_update": (
		{"PR_FINAL_CI_OUTCOME": "dispatch_failed", "PR_FINAL_CI_REASON": "dispatch_refused", "PR_FINAL_CI_REFUSED_UPDATE_OUTCOME": ""},
		"checks_incomplete",
		"final_ci_dispatch_failed",
	),
	"head_ref_unavailable": ({"HEAD_REF": ""}, "checks_incomplete", "head_ref_unavailable"),
	"base_sync_failed_in_freshness": ({"PR_BASE_FRESH_UPDATE_OUTCOME": "failed"}, "base_not_fresh", "base_sync_failed"),
	"freshness_unknown": ({"PR_BASE_FRESHNESS_OUTCOME": "unknown"}, "base_not_fresh", "freshness_unknown"),
	"final_ci_workflow_unset": ({"_OPP_STALL_MERGE_FINAL_CI_WORKFLOW": ""}, "checks_incomplete", "final_ci_workflow_unset"),
}
ENSURE_CALLED_CASES = {"final_ci_dispatch_failed", "final_ci_deferred_wiring_held"}


@pytest.mark.parametrize("case", sorted(NONE_CASES))
def test_none_outcome_is_counted(tmp_path, case):
	env, refusal, reason = NONE_CASES[case]
	out, api = _run(tmp_path, [(HEAD, refusal)], env)
	assert _lines(out, PREFIX) == [f"STALL_LEASE_DEADLOCK pr=416 head={HEAD} action=none reason={reason}"], out
	assert out[-1] == f"RESULT rc=1 action=none reason={reason}"
	if case not in ENSURE_CALLED_CASES:
		assert not [c for c in api if c.startswith("ensure ")]
	# The kick never updates a branch itself.
	assert not [c for c in api if c.startswith("update ")]
	# Nothing was kicked, so the next call tries again.
	assert (tmp_path / "seen").read_text(encoding="utf-8") == ""


# --- idempotence per head ---------------------------------------------------------------------


def test_second_call_on_same_head_is_already_kicked(tmp_path):
	out, api = _run(tmp_path, [(HEAD, "checks_incomplete"), (HEAD, "checks_incomplete")])
	assert _lines(out, PREFIX) == [
		f"STALL_LEASE_DEADLOCK pr=416 head={HEAD} action=final_ci reason=no_run",
		f"STALL_LEASE_DEADLOCK pr=416 head={HEAD} action=none reason=already_kicked",
	]
	assert [line for line in out if line.startswith("RESULT")] == [
		"RESULT rc=0 action=final_ci reason=no_run",
		"RESULT rc=0 action=none reason=already_kicked",
	]
	assert len([c for c in api if c.startswith("ensure ")]) == 1
	# The second call makes no API call at all.
	assert len([c for c in api if c.startswith("read ")]) == 2


def test_base_sync_is_kicked_once_per_head(tmp_path):
	out, api = _run(tmp_path, [(HEAD, "base_not_fresh"), (HEAD, "base_not_fresh")], {
		"PR_BASE_FRESH_UPDATE_OUTCOME": "accepted",
	})
	assert [line for line in out if line.startswith("RESULT")] == [
		"RESULT rc=0 action=base_sync reason=freshness_update_accepted",
		"RESULT rc=0 action=none reason=already_kicked",
	]
	assert not [c for c in api if c.startswith(("update ", "ensure "))]
	# The first call reads only the statuses; the second makes no API call.
	assert len([c for c in api if c.startswith("read ")]) == 1


def test_new_head_is_kicked_again(tmp_path):
	out, api = _run(tmp_path, [(HEAD, "checks_incomplete"), (OTHER_HEAD, "checks_incomplete")])
	assert [line for line in out if line.startswith("RESULT")] == [
		"RESULT rc=0 action=final_ci reason=no_run",
		"RESULT rc=0 action=final_ci reason=no_run",
	]
	assert [c.split()[3] for c in api if c.startswith("ensure ")] == [HEAD, OTHER_HEAD]
	assert (tmp_path / "seen").read_text(encoding="utf-8").splitlines() == [f"416:{HEAD}", f"416:{OTHER_HEAD}"]


def test_final_ci_in_flight_is_not_counted_and_not_dispatched(tmp_path):
	out, api = _run(tmp_path, [(HEAD, "checks_incomplete")], {"RUNS_JSON": _runs("in_progress", None)})
	assert _lines(out, PREFIX) == [f"STALL_LEASE_DEADLOCK pr=416 head={HEAD} action=none reason=final_ci_in_flight"]
	assert out[-1] == "RESULT rc=0 action=none reason=final_ci_in_flight"
	assert not [c for c in api if c.startswith(("ensure ", "update "))]


# --- non-candidates -----------------------------------------------------------------------------


@pytest.mark.parametrize("env,refusal", [
	({"PR_JSON": PLAIN_PR_JSON}, "checks_incomplete"),
	({"PR_JSON": ""}, "base_not_fresh"),
	({}, "merge_call_failed"),
	({}, "not_mergeable"),
	({"STALL_LEASE_DEADLOCK_KICK_ENABLED": "false"}, "checks_incomplete"),
	({"STALL_LEASE_DEADLOCK_KICK_ENABLED": "off"}, "checks_incomplete"),
])
def test_non_candidates_return_one_without_calls(tmp_path, env, refusal):
	out, api = _run(tmp_path, [(HEAD, refusal)], env)
	assert _lines(out, PREFIX) == []
	assert out[-1] == "RESULT rc=1 action= reason="
	assert api == []


def test_bad_head_is_not_a_candidate(tmp_path):
	out, api = _run(tmp_path, [("abc", "checks_incomplete")])
	assert _lines(out, PREFIX) == []
	assert out[-1] == "RESULT rc=1 action= reason="
	assert api == []


# --- static contract ----------------------------------------------------------------------------


def _standalone_fn() -> str:
	text = POLLER.read_text(encoding="utf-8")
	start = text.index("\nrun_standalone_stall_recovery() {\n")
	end = text.index("\n}\n", start)
	return text[start:end]


def test_kick_called_only_in_the_counted_refusal_branch():
	text = POLLER.read_text(encoding="utf-8")
	calls = [m.start() for m in re.finditer(r"&& _stall_lease_deadlock_kick ", text)]
	assert len(calls) == 1
	fn = _standalone_fn()
	branch_start = fn.index('elif [ "${merge_required_checks_on}" = "true" ] && [ -n "${STALL_MERGE_REFUSAL_REASON:-}" ]; then')
	branch_end = fn.index('elif [ -n "${_std_merge_refusal_reason}" ]; then', branch_start)
	branch = fn[branch_start:branch_end]
	assert "&& _stall_lease_deadlock_kick " in branch
	# Only for the two refusals, and only after the in-flight check.
	assert branch.index('if [ "${STALL_MERGE_CHECKS_IN_FLIGHT:-false}" = "true" ]; then') < branch.index("_stall_lease_deadlock_kick")
	assert '[ "${STALL_MERGE_REFUSAL_REASON}" = "base_not_fresh" ] || [ "${STALL_MERGE_REFUSAL_REASON}" = "checks_incomplete" ]' in branch
	assert 'STALL_RECOVERY_EFFECTIVE_ACTION="attempt_merge_lease_deadlock_${MERGE_LEASE_DEADLOCK_ACTION:-none}"' in branch
	# The counted path still notifies and increments.
	tail = branch[branch.index("_stall_lease_deadlock_kick"):]
	assert 'STALL_RECOVERY_SHOULD_INCREMENT="true"' in tail
	# The lease_wait / release_gate_hold branches come first and never kick.
	before = fn[fn.index('elif [ "${PR_BASE_FRESHNESS_OUTCOME:-}" = "lease_wait" ]; then'):branch_start]
	assert "_stall_lease_deadlock_kick" not in before
	assert 'STALL_RECOVERY_EFFECTIVE_ACTION="attempt_merge_skipped_merge_lease_wait"' in before


def test_freshness_update_outcome_reset_and_set():
	lib = LIB.read_text(encoding="utf-8")
	fn = _function(lib, "_pr_base_fresh_for_merge()\n{")
	reset = fn.index('PR_BASE_FRESH_UPDATE_OUTCOME=""')
	assert reset < fn.index('_pr_base_freshness "${pr_number}" "${head_sha}" "${base_ref}" >/dev/null')
	failed = fn.index('PR_BASE_FRESH_UPDATE_OUTCOME="failed"')
	sync = fn.index('if _pr_base_sync_for_fresh_ci "${pr_number}" "${PR_BASE_FRESHNESS_HEAD_SHA}"; then')
	accepted = fn.index('PR_BASE_FRESH_UPDATE_OUTCOME="accepted"')
	assert failed < sync < accepted


def test_marker_file_created_with_mktemp():
	text = POLLER.read_text(encoding="utf-8")
	assert 'if [ -z "${_STALL_LEASE_DEADLOCK_KICK_SEEN_FILE:-}" ]; then' in text
	assert '_STALL_LEASE_DEADLOCK_KICK_SEEN_FILE="$(mktemp ' in text


WORKFLOW = REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml"
README = REPO_ROOT / "README.md"


def _workflow_step_block(text: str, step_id: str) -> str:
	lines = text.split("\n")
	id_idx = lines.index(f"        id: {step_id}")
	assert lines[id_idx - 1].startswith("      - name:"), lines[id_idx - 1]
	end = id_idx + 1
	while end < len(lines) and not lines[end].startswith("      - name:"):
		end += 1
	return "\n".join(lines[id_idx - 1:end])


def test_switch_forwarded_from_repository_variable():
	# Issue #11456: the repository variable reaches both steps that run the
	# poller script; an empty value keeps the script default (on).
	text = WORKFLOW.read_text(encoding="utf-8")
	line = "          STALL_LEASE_DEADLOCK_KICK_ENABLED: ${{ vars.STALL_LEASE_DEADLOCK_KICK_ENABLED || '' }}"
	for step_id in ("process_tracking", "standalone_stall_recovery"):
		block = _workflow_step_block(text, step_id)
		assert block.split("\n").count(line) == 1, step_id
	rows = [row for row in README.read_text(encoding="utf-8").splitlines() if row.startswith("| `STALL_LEASE_DEADLOCK_KICK_ENABLED` |")]
	assert len(rows) == 1
	cells = [cell.strip() for cell in rows[0].strip("|").split("|")]
	assert cells[2] == "`true`"


def test_prefix_registered_in_agents_doc():
	text = agents_text()
	assert f"- `{PREFIX}`" in text
	assert f"LOG_PREFIX.name={PREFIX}" in text
