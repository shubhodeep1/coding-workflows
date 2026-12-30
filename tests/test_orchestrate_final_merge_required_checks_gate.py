"""Regression tests for Layers 1 and 2 of the final-merge gate hardening in
``scripts/orchestrate_poll_process.sh``.

Layer 1 — required-checks scope (`_pr_checks_completed`,
``_pr_required_check_names_for_base``). The pre-Layer-1 gate treated every
check-run on the head SHA as blocking, regardless of whether GitHub
branch protection actually required it. A single failing third-party
advisory check (e.g. Copilot's "Running Copilot Code Review" on PR #2955)
silently stalled the orchestrator for hours with the merge counter
suppressed by ``FINAL_MERGE_BUDGET_ELIGIBLE=0``. Layer 1 narrows the gate
to (1) branch protection's ``required_status_checks.contexts``, falling
back to (2) the operator allowlist ``ORCH_FINAL_MERGE_REQUIRED_CHECKS``,
falling back to (3) the built-in default. Sentinels ``*`` and ``""``
restore legacy fail-closed and allow-all respectively.

Layer 2 — time-bounded ineligibility alert
(``_check_final_merge_ineligibility_alert``,
``_summarize_final_merge_blockers``,
``_clear_final_merge_ineligibility_state``). The budget-ineligible
deferral path in ``mark_validation_complete`` previously logged
``[final-merge] budget-ineligible deferral/failure`` once per poll cycle
and otherwise stayed silent. Layer 2 attaches a per-SHA clock; the first
poll cycle to observe the same head SHA stuck past
``ORCH_FINAL_MERGE_INELIGIBLE_ALERT_HOURS`` hours fires a CRITICAL
Telegram alert plus tracking comment. The alert is per-SHA-idempotent
(a fresh autofix push resets the clock).

The harness sources the production poller script with a fake ``gh`` on
PATH and exercises the functions directly. Patterns mirror
``tests/test_orchestrate_integration_ahead_by_gate.py``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import textwrap
from datetime import datetime, timezone
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
POLLER_SCRIPT = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
GH_HELPERS_SCRIPT = REPO_ROOT / "scripts" / "gh_helpers.sh"


# ---------------------------------------------------------------------------
# gh stub
# ---------------------------------------------------------------------------

def _make_gh_stub(tmp: Path, *, gh_state: dict) -> Path:
	"""Write a fake ``gh`` to ``tmp/bin/gh`` that mocks the API calls the
	gate functions issue: PR metadata, branch protection, check-runs.

	``gh_state`` shape:
		{
			"pr": {<pr_num>: {"head_sha": str, "base_ref": str}},
			"protection": {<branch>: {"required_status_checks_contexts": [str]}
						| "404"},
			"check_runs": {<head_sha>: [
				{"name": str, "status": str, "conclusion": str|null}
			]},
		}
	"""
	bin_dir = tmp / "bin"
	bin_dir.mkdir(parents=True, exist_ok=True)
	gh_path = bin_dir / "gh"
	calls_path = tmp / "gh_calls.jsonl"
	state_path = tmp / "gh_state.json"
	state_path.write_text(
		json.dumps({"gh": gh_state, "calls_path": str(calls_path)}),
		encoding="utf-8",
	)

	gh_script = f'''#!/usr/bin/env python3
import json
import re
import sys
from pathlib import Path

state_blob = json.loads(Path({str(state_path)!r}).read_text(encoding="utf-8"))
state = state_blob["gh"]
calls_path = Path(state_blob["calls_path"])
args = sys.argv[1:]
with calls_path.open("a", encoding="utf-8") as f:
    f.write(json.dumps({{"argv": args}}) + "\\n")

if not args or args[0] != "api":
    sys.stderr.write("unhandled gh invocation: %r\\n" % (args,))
    sys.exit(99)

# Parse the api invocation.
path = None
jq = None
paginate = False
it = iter(args[1:])
for tok in it:
    if tok == "--jq":
        jq = next(it, None)
    elif tok == "--paginate":
        paginate = True
    elif tok == "--slurp":
        continue
    elif tok.startswith("-"):
        next(it, None)
    else:
        if path is None:
            path = tok

# repos/<owner>/<repo>/pulls/<n>
m = re.match(r"^repos/[^/]+/[^/]+/pulls/(\\d+)$", path or "")
if m:
    pr_num = int(m.group(1))
    pr = state.get("pr", {{}}).get(str(pr_num)) or state.get("pr", {{}}).get(pr_num)
    if not pr:
        sys.stderr.write("HTTP 404: pull %d not found\\n" % pr_num)
        sys.exit(1)
    body = {{"number": pr_num,
            "mergeable_state": pr.get("mergeable_state", "clean"),
            "head": {{"sha": pr["head_sha"]}},
            "base": {{"ref": pr["base_ref"]}}}}
    if jq:
        j = jq.strip()
        if j == ".head.sha":
            sys.stdout.write(pr["head_sha"])
        elif j == ".base.ref":
            sys.stdout.write(pr["base_ref"])
        else:
            sys.stdout.write(json.dumps(body))
    else:
        sys.stdout.write(json.dumps(body))
    sys.exit(0)

# repos/<owner>/<repo>/branches/<branch>/protection
m = re.match(r"^repos/[^/]+/[^/]+/branches/(.+)/protection$", path or "")
if m:
    branch = m.group(1)
    prot = state.get("protection", {{}}).get(branch)
    if prot is None or prot == "404":
        sys.stderr.write("HTTP 404: Branch not protected\\n")
        sys.exit(1)
    body = {{"required_status_checks":
             {{"contexts": prot.get("required_status_checks_contexts", [])}}}}
    sys.stdout.write(json.dumps(body))
    sys.exit(0)

# repos/<owner>/<repo>/rules/branches/<branch>
m = re.match(r"^repos/[^/]+/[^/]+/rules/branches/([^?]+)(\\?.*)?$", path or "")
if m:
    rules = state.get("rules", {{}}).get(m.group(1), [])
    if rules == "fail":
        sys.stderr.write("HTTP 500: rules lookup failed\\n")
        sys.exit(1)
    body = [{{"type": "deletion"}}]
    if rules:
        body.append({{"type": "required_status_checks",
                     "parameters": {{"required_status_checks": [{{"context": c}} for c in rules]}}}})
    sys.stdout.write(json.dumps(body))
    sys.exit(0)

# repos/<owner>/<repo>/commits/<sha>/status
m = re.match(r"^repos/[^/]+/[^/]+/commits/([^/]+)/status(\\?.*)?$", path or "")
if m:
    statuses = state.get("statuses", {{}}).get(m.group(1), [])
    sys.stdout.write(json.dumps({{"state": "pending", "statuses": statuses}}))
    sys.exit(0)

# repos/<owner>/<repo>/commits/<sha>/check-runs
m = re.match(r"^repos/[^/]+/[^/]+/commits/([^/]+)/check-runs.*$", path or "")
if m:
    sha = m.group(1)
    runs = state.get("check_runs", {{}}).get(sha, [])
    if paginate:
        body = [{{"total_count": len(runs), "check_runs": runs}}]
    else:
        body = {{"total_count": len(runs), "check_runs": runs}}
    sys.stdout.write(json.dumps(body))
    sys.exit(0)

# repos/<owner>/<repo>  (default_branch lookup from the poller's top-level
# standalone sweeps — return a minimal repo body so sourcing doesn't error.)
m = re.match(r"^repos/[^/]+/[^/]+$", path or "")
if m:
    body = {{"default_branch": "main"}}
    if jq:
        j = jq.strip()
        if j == ".default_branch":
            sys.stdout.write("main")
        else:
            sys.stdout.write(json.dumps(body))
    else:
        sys.stdout.write(json.dumps(body))
    sys.exit(0)

sys.stderr.write("unhandled gh api path: %r\\n" % (path,))
sys.exit(99)
'''
	gh_path.write_text(gh_script, encoding="utf-8")
	gh_path.chmod(0o755)
	return gh_path


def _read_gh_calls(tmp: Path) -> list[dict]:
	calls_path = tmp / "gh_calls.jsonl"
	if not calls_path.exists():
		return []
	return [json.loads(line) for line in calls_path.read_text().splitlines() if line]


# ---------------------------------------------------------------------------
# Shell harness
# ---------------------------------------------------------------------------

def _run_shell(
	tmp: Path,
	body: str,
	*,
	state_blob: dict | None = None,
	env_overrides: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
	state_file = tmp / "state.json"
	if state_blob is not None:
		state_file.write_text(json.dumps(state_blob), encoding="utf-8")
	else:
		state_file.write_text("{}", encoding="utf-8")

	runtime_dir = tmp / "runtime"
	runtime_dir.mkdir(exist_ok=True)
	(runtime_dir / "tracking_issues.json").write_text("[]", encoding="utf-8")

	env = os.environ.copy()
	env["PATH"] = f"{tmp / 'bin'}:" + env.get("PATH", "")
	env["GITHUB_REPOSITORY"] = "test-owner/test-repo"
	env["STATE_FILE"] = str(state_file)
	env["TRACKING_NUM"] = "192"
	env["RUNTIME_DIR"] = str(runtime_dir)
	env["SUPPORT_SCRIPTS_DIR"] = str(REPO_ROOT / "scripts")
	env["GH_RETRY_MAX_ATTEMPTS"] = "1"
	# Sourcing the poller reads the actions-runs cache from the ai-memory
	# branch (a git fetch from origin, ~35 s per test); the gate under test
	# never reads it, so keep the harness off the network.
	env["AI_MEMORY_ENABLED"] = "false"
	# Capture tg_notify / post_tracking_comment side-effects via tmp files.
	env["TG_NOTIFY_OUT"] = str(tmp / "tg_notify.log")
	env["POST_TRACKING_OUT"] = str(tmp / "tracking_comments.log")
	if env_overrides:
		env.update(env_overrides)

	preamble = textwrap.dedent(
		f"""
		set -e
		set +u
		exec 3>&1
		exec 1>&2
		source {str(GH_HELPERS_SCRIPT)!r}
		# Stub out side-effecting helpers so the test harness can record calls
		# without needing real GitHub / Telegram. Stubs are redefined AFTER
		# sourcing the poller (which would otherwise install the real versions).
		_install_test_stubs() {{
			tg_notify() {{
				printf '%s\\n---\\n' "$1" >> "${{TG_NOTIFY_OUT}}"
			}}
			tg_send_msg() {{ :; }}
			tg_send_tracked() {{ :; }}
			tg_cleanup_msgs() {{ :; }}
			post_tracking_comment() {{
				printf '%s\\n---\\n' "$1" >> "${{POST_TRACKING_OUT}}"
			}}
			post_state_comment() {{ :; }}
			mark_integration_branch_missing_failed() {{ :; }}
			_gh_url() {{ echo "https://github.com/test-owner/test-repo/$1"; }}
		}}
		# Pre-source stubs so the poller's top-level code doesn't try to
		# reach Telegram.
		_install_test_stubs
		source {str(POLLER_SCRIPT)!r}
		# Re-install stubs to override the real implementations from the
		# sourced poller.
		_install_test_stubs
		exec 1>&3
		exec 3>&-
		set -u
		# Disable errexit for the test body so the body can inspect exit
		# codes of the function under test (e.g. `_pr_checks_completed N;
		# echo "EXIT=$?"`) without bash aborting at the failed call.
		set +e
		"""
	)
	return subprocess.run(
		["bash", "-c", preamble + body],
		env=env,
		capture_output=True,
		text=True,
		timeout=60,
	)


# ---------------------------------------------------------------------------
# Layer 1 tests — _pr_required_check_names_for_base
# ---------------------------------------------------------------------------

def test_required_names_uses_branch_protection_contexts_when_present(tmp_path):
	_make_gh_stub(tmp_path, gh_state={
		"protection": {
			"main": {"required_status_checks_contexts": ["lint", "tests/integration"]},
		},
	})
	result = _run_shell(
		tmp_path,
		'_pr_required_check_names_for_base "main"',
	)
	assert result.returncode == 0, result.stderr
	assert result.stdout.strip() == "lint,tests/integration"


def test_required_names_falls_back_to_env_var_when_branch_unprotected(tmp_path):
	_make_gh_stub(tmp_path, gh_state={
		"protection": {"main": "404"},
	})
	result = _run_shell(
		tmp_path,
		'_pr_required_check_names_for_base "main"',
		env_overrides={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI,lint"},
	)
	assert result.returncode == 0, result.stderr
	assert result.stdout.strip() == "CI,lint"


def test_required_names_uses_built_in_default_when_var_unset(tmp_path):
	_make_gh_stub(tmp_path, gh_state={
		"protection": {"main": "404"},
	})
	# Important: the env-var declaration at script top happens at source time,
	# so we need to unset ORCH_FINAL_MERGE_REQUIRED_CHECKS BEFORE sourcing.
	# The harness sources the script; pass an explicit override.
	result = _run_shell(
		tmp_path,
		# Re-trigger the env-var declaration block to simulate "var was never
		# set in the runtime environment". `unset` here unsets the assigned
		# value (which was set by sourcing the script with the default), then
		# re-evaluates the resolution: unset → DEFAULT.
		'unset ORCH_FINAL_MERGE_REQUIRED_CHECKS; '
		'ORCH_FINAL_MERGE_REQUIRED_CHECKS="${ORCH_FINAL_MERGE_REQUIRED_CHECKS-${ORCH_FINAL_MERGE_REQUIRED_CHECKS_DEFAULT}}"; '
		'_pr_required_check_names_for_base "main"',
	)
	assert result.returncode == 0, result.stderr
	expected_default = ("CI,lint,Integration PR readiness check,"
		"Lint plan-archival completeness,"
		"Lint PR body for auto-close keywords against orchestrator-tracking issues,"
		"pr-body-lint,"
		"review / gate,"
		"quick / static-checks")
	assert result.stdout.strip() == expected_default


def test_required_names_preserves_explicit_empty_for_allow_all(tmp_path):
	_make_gh_stub(tmp_path, gh_state={
		"protection": {"main": "404"},
	})
	result = _run_shell(
		tmp_path,
		'_pr_required_check_names_for_base "main"; echo "EXIT=$?"',
		env_overrides={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": ""},
	)
	assert result.returncode == 0, result.stderr
	# Explicit empty must remain empty (allow-all sentinel).
	assert result.stdout.strip().endswith("EXIT=0")
	# Strip the "EXIT=0" trailer; verify the helper produced an empty line.
	helper_line, _, _ = result.stdout.partition("EXIT=")
	assert helper_line.strip() == ""


def test_required_names_branch_protection_with_empty_contexts_falls_back(tmp_path):
	# When required_status_checks.contexts is an empty array (branch protected
	# but with no required checks), Layer 1 must NOT treat that as "use the
	# server-side empty list" (which would silently allow-all); it must fall
	# back to the env var.
	_make_gh_stub(tmp_path, gh_state={
		"protection": {"main": {"required_status_checks_contexts": []}},
	})
	result = _run_shell(
		tmp_path,
		'_pr_required_check_names_for_base "main"',
		env_overrides={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI"},
	)
	assert result.returncode == 0, result.stderr
	assert result.stdout.strip() == "CI"


# ---------------------------------------------------------------------------
# Layer 1 tests — _pr_checks_completed
# ---------------------------------------------------------------------------

def test_gate_ignores_failing_advisory_check_not_in_required_set(tmp_path):
	"""The exact bitsafe/PR #2955 scenario: a non-required Copilot review
	conclusion=failure must NOT block the merge when an explicit allowlist
	is in effect."""
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "deadbeefcafe", "base_ref": "main"}},
		"protection": {"main": "404"},
		"check_runs": {"deadbeefcafe": [
			{"name": "CI", "status": "completed", "conclusion": "success"},
			{"name": "review / gate", "status": "completed", "conclusion": "success"},
			{"name": "Running Copilot Code Review", "status": "completed",
			"conclusion": "failure"},
		]},
	})
	result = _run_shell(
		tmp_path,
		'_pr_checks_completed 2955 "" "main"; echo "EXIT=$?"',
		env_overrides={
			"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI,review / gate",
		},
	)
	assert result.returncode == 0, result.stderr
	assert "EXIT=0" in result.stdout


def test_gate_blocks_failing_required_check_in_set(tmp_path):
	"""Required check failing must still block."""
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "deadbeefcafe", "base_ref": "main"}},
		"protection": {"main": "404"},
		"check_runs": {"deadbeefcafe": [
			{"name": "CI", "status": "completed", "conclusion": "failure"},
		]},
	})
	result = _run_shell(
		tmp_path,
		'_pr_checks_completed 2955 "" "main"; echo "EXIT=$?"',
		env_overrides={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI"},
	)
	assert result.returncode == 0, result.stderr
	assert "EXIT=1" in result.stdout


def test_gate_blocks_pending_required_check(tmp_path):
	"""Required check still in-progress must block (not just failures)."""
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "deadbeefcafe", "base_ref": "main"}},
		"protection": {"main": "404"},
		"check_runs": {"deadbeefcafe": [
			{"name": "CI", "status": "in_progress", "conclusion": None},
		]},
	})
	result = _run_shell(
		tmp_path,
		'_pr_checks_completed 2955 "" "main"; echo "EXIT=$?"',
		env_overrides={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI"},
	)
	assert result.returncode == 0, result.stderr
	assert "EXIT=1" in result.stdout


def test_gate_branch_protection_contexts_win_over_env_var(tmp_path):
	"""When branch protection has explicit required contexts, the env var
	allowlist is ignored — server-side truth wins."""
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "deadbeefcafe", "base_ref": "main"}},
		"protection": {"main": {"required_status_checks_contexts": [
			"Running Copilot Code Review",
		]}},
		"check_runs": {"deadbeefcafe": [
			{"name": "CI", "status": "completed", "conclusion": "success"},
			{"name": "Running Copilot Code Review", "status": "completed",
			"conclusion": "failure"},
		]},
	})
	result = _run_shell(
		tmp_path,
		'_pr_checks_completed 2955 "" "main"; echo "EXIT=$?"',
		# Env var explicitly removes Copilot; protection re-includes it.
		env_overrides={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI"},
	)
	assert result.returncode == 0, result.stderr
	assert "EXIT=1" in result.stdout  # branch-protection Copilot failure blocks


def test_gate_star_sentinel_restores_legacy_fail_closed_behavior(tmp_path):
	"""ORCH_FINAL_MERGE_REQUIRED_CHECKS=* must block on ANY failing
	check-run — the pre-Layer-1 behaviour."""
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "deadbeefcafe", "base_ref": "main"}},
		"protection": {"main": "404"},
		"check_runs": {"deadbeefcafe": [
			{"name": "CI", "status": "completed", "conclusion": "success"},
			{"name": "Running Copilot Code Review", "status": "completed",
			"conclusion": "failure"},
		]},
	})
	result = _run_shell(
		tmp_path,
		'_pr_checks_completed 2955 "" "main"; echo "EXIT=$?"',
		env_overrides={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "*"},
	)
	assert result.returncode == 0, result.stderr
	assert "EXIT=1" in result.stdout


def test_gate_empty_sentinel_allows_all(tmp_path):
	"""Explicit empty env var = allow-all: no check-run blocks."""
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "deadbeefcafe", "base_ref": "main"}},
		"protection": {"main": "404"},
		"check_runs": {"deadbeefcafe": [
			{"name": "CI", "status": "completed", "conclusion": "failure"},
		]},
	})
	result = _run_shell(
		tmp_path,
		'_pr_checks_completed 2955 "" "main"; echo "EXIT=$?"',
		env_overrides={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": ""},
	)
	assert result.returncode == 0, result.stderr
	assert "EXIT=0" in result.stdout


def test_gate_acceptable_conclusions_pass(tmp_path):
	"""success / neutral / skipped — the only acceptable conclusions for
	required checks."""
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "deadbeefcafe", "base_ref": "main"}},
		"protection": {"main": "404"},
		"check_runs": {"deadbeefcafe": [
			{"name": "ck-success", "status": "completed", "conclusion": "success"},
			{"name": "ck-neutral", "status": "completed", "conclusion": "neutral"},
			{"name": "ck-skipped", "status": "completed", "conclusion": "skipped"},
		]},
	})
	result = _run_shell(
		tmp_path,
		'_pr_checks_completed 2955 "" "main"; echo "EXIT=$?"',
		env_overrides={
			"ORCH_FINAL_MERGE_REQUIRED_CHECKS":
				"ck-success,ck-neutral,ck-skipped",
		},
	)
	assert result.returncode == 0, result.stderr
	assert "EXIT=0" in result.stdout


def test_gate_cancelled_required_check_blocks(tmp_path):
	"""A cancelled required check with no newer run of that name blocks."""
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "deadbeefcafe", "base_ref": "main"}},
		"protection": {"main": "404"},
		"check_runs": {"deadbeefcafe": [
			{"name": "ck-success", "status": "completed", "conclusion": "success"},
			{"name": "ck-cancelled", "status": "completed", "conclusion": "cancelled"},
		]},
	})
	result = _run_shell(
		tmp_path,
		'_pr_checks_completed 2955 "" "main"; echo "EXIT=$?"',
		env_overrides={
			"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "ck-success,ck-cancelled",
		},
	)
	assert result.returncode == 0, result.stderr
	assert "EXIT=1" in result.stdout


def test_gate_explicit_head_sha_and_base_ref_skip_pr_fetch(tmp_path):
	"""§15 hygiene: when caller passes both head_sha and base_ref, no PR
	metadata call is issued."""
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "deadbeefcafe", "base_ref": "main"}},
		"protection": {"main": "404"},
		"check_runs": {"deadbeefcafe": [
			{"name": "CI", "status": "completed", "conclusion": "success"},
		]},
	})
	result = _run_shell(
		tmp_path,
		'_pr_checks_completed 2955 "deadbeefcafe" "main"; echo "EXIT=$?"',
		env_overrides={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI"},
	)
	assert result.returncode == 0, result.stderr
	assert "EXIT=0" in result.stdout
	# Verify no `pulls/2955` API call was issued (only protection + check-runs).
	calls = _read_gh_calls(tmp_path)
	paths = [
		next((a for a in c["argv"] if a.startswith("repos/")), "")
		for c in calls
	]
	assert not any("/pulls/2955" in p for p in paths), paths


def test_gate_whitespace_in_csv_is_trimmed(tmp_path):
	"""Operators may format the env var with spaces after commas; tokens
	must be trimmed before matching."""
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "deadbeefcafe", "base_ref": "main"}},
		"protection": {"main": "404"},
		"check_runs": {"deadbeefcafe": [
			{"name": "Running Copilot Code Review", "status": "completed",
			"conclusion": "failure"},
		]},
	})
	result = _run_shell(
		tmp_path,
		'_pr_checks_completed 2955 "" "main"; echo "EXIT=$?"',
		env_overrides={
			"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI ,  review / gate",
		},
	)
	assert result.returncode == 0, result.stderr
	# Copilot not in trimmed allowlist; non-blocking.
	assert "EXIT=0" in result.stdout


def test_gate_without_base_ref_keeps_legacy_all_checks_behavior(tmp_path):
	"""Legacy callers that omit base_ref keep the pre-Layer-1 behaviour:
	ANY failing check-run still blocks, and no base-ref lookup is needed."""
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "deadbeefcafe", "base_ref": "main"}},
		"protection": {"main": "404"},
		"check_runs": {"deadbeefcafe": [
			{"name": "CI", "status": "completed", "conclusion": "success"},
			{"name": "Running Copilot Code Review", "status": "completed",
			"conclusion": "failure"},
		]},
	})
	result = _run_shell(
		tmp_path,
		'_pr_checks_completed 2955 "deadbeefcafe"; echo "EXIT=$?"',
		env_overrides={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI"},
	)
	assert result.returncode == 0, result.stderr
	assert "EXIT=1" in result.stdout
	calls = _read_gh_calls(tmp_path)
	paths = [
		next((a for a in c["argv"] if a.startswith("repos/")), "")
		for c in calls
	]
	assert not any("/pulls/2955" in p for p in paths), paths
	assert not any("/branches/main/protection" in p for p in paths), paths


# ---------------------------------------------------------------------------
# Layer 2 tests — _check_final_merge_ineligibility_alert
# ---------------------------------------------------------------------------

def _read_log(path: Path) -> str:
	return path.read_text(encoding="utf-8") if path.exists() else ""


def test_alert_no_op_when_threshold_zero(tmp_path):
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "abc1234", "base_ref": "main"}},
		"check_runs": {"abc1234": []},
	})
	state_blob = {"final_merge_pr": 2955}
	result = _run_shell(
		tmp_path,
		'_check_final_merge_ineligibility_alert; echo "EXIT=$?"',
		state_blob=state_blob,
		env_overrides={"ORCH_FINAL_MERGE_INELIGIBLE_ALERT_HOURS": "0"},
	)
	assert result.returncode == 0, result.stderr
	assert "EXIT=0" in result.stdout
	assert _read_log(tmp_path / "tg_notify.log") == ""
	assert _read_log(tmp_path / "tracking_comments.log") == ""


def test_alert_first_observation_starts_clock_without_alerting(tmp_path):
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "abc1234", "base_ref": "main"}},
		"check_runs": {"abc1234": [
			{"name": "Copilot", "status": "completed", "conclusion": "failure"},
		]},
	})
	state_blob = {"final_merge_pr": 2955}
	result = _run_shell(
		tmp_path,
		'_check_final_merge_ineligibility_alert; echo "EXIT=$?"',
		state_blob=state_blob,
		env_overrides={"ORCH_FINAL_MERGE_INELIGIBLE_ALERT_HOURS": "6"},
	)
	assert result.returncode == 0, result.stderr
	assert "EXIT=0" in result.stdout
	assert _read_log(tmp_path / "tg_notify.log") == ""

	written = json.loads((tmp_path / "state.json").read_text())
	assert written["final_merge_ineligible_blocked_at_sha"] == "abc1234"
	assert written["final_merge_ineligible_first_blocked_at_utc"] > 0
	assert written["final_merge_ineligible_alert_sent_for_sha"] == ""


def test_alert_fires_once_after_threshold_elapses(tmp_path):
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "abc1234", "base_ref": "main"}},
		"check_runs": {"abc1234": [
			{"name": "review / gate", "status": "completed", "conclusion": "failure"},
			{"name": "Copilot", "status": "completed", "conclusion": "failure"},
		]},
	})
	# Epoch time — safely past the 6h threshold on any modern test run.
	long_ago = 0
	state_blob = {
		"final_merge_pr": 2955,
		"final_merge_ineligible_blocked_at_sha": "abc1234",
		"final_merge_ineligible_first_blocked_at_utc": long_ago,
		"final_merge_ineligible_alert_sent_for_sha": "",
	}
	result = _run_shell(
		tmp_path,
		'_check_final_merge_ineligibility_alert; echo "EXIT=$?"',
		state_blob=state_blob,
		env_overrides={
			"ORCH_FINAL_MERGE_INELIGIBLE_ALERT_HOURS": "6",
			"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI,review / gate",
		},
	)
	assert result.returncode == 0, result.stderr
	assert "EXIT=0" in result.stdout

	# Alert fired with blocker summary including only the actual gate blocker.
	tg_log = _read_log(tmp_path / "tg_notify.log")
	assert "Final integration merge stuck" in tg_log
	assert "PR: https://github.com/test-owner/test-repo/pull/2955" in tg_log
	assert "review / gate (failure)" in tg_log
	assert "Copilot (failure)" not in tg_log

	tracking_log = _read_log(tmp_path / "tracking_comments.log")
	assert "Final merge blocked for" in tracking_log
	assert "review / gate (failure)" in tracking_log
	assert "Copilot (failure)" not in tracking_log
	match = re.search(r"for at least (\d+)h", tracking_log)
	assert match is not None
	assert int(match.group(1)) > 6

	calls = _read_gh_calls(tmp_path)
	paths = [
		next((a for a in c["argv"] if a.startswith("repos/")), "")
		for c in calls
	]
	assert sum("/pulls/2955" in p for p in paths) == 1, paths

	# State updated with alert_sent_for_sha so the second invocation is a no-op.
	written = json.loads((tmp_path / "state.json").read_text())
	assert written["final_merge_ineligible_alert_sent_for_sha"] == "abc1234"


def test_alert_idempotent_per_sha(tmp_path):
	"""Second invocation on the same SHA after the alert fired must not
	produce another Telegram message."""
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "abc1234", "base_ref": "main"}},
		"check_runs": {"abc1234": [
			{"name": "Copilot", "status": "completed", "conclusion": "failure"},
		]},
	})
	state_blob = {
		"final_merge_pr": 2955,
		"final_merge_ineligible_blocked_at_sha": "abc1234",
		"final_merge_ineligible_first_blocked_at_utc": 0,
		"final_merge_ineligible_alert_sent_for_sha": "abc1234",  # already alerted
	}
	result = _run_shell(
		tmp_path,
		'_check_final_merge_ineligibility_alert; echo "EXIT=$?"',
		state_blob=state_blob,
		env_overrides={"ORCH_FINAL_MERGE_INELIGIBLE_ALERT_HOURS": "6"},
	)
	assert result.returncode == 0, result.stderr
	assert "EXIT=0" in result.stdout
	assert _read_log(tmp_path / "tg_notify.log") == ""
	assert _read_log(tmp_path / "tracking_comments.log") == ""


def test_alert_clock_resets_on_sha_change(tmp_path):
	"""New head SHA (autofix push) resets the clock and clears the
	alert-sent flag — a fresh ${ALERT_HOURS}h window starts."""
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "newsha9", "base_ref": "main"}},
		"check_runs": {"newsha9": [
			{"name": "Copilot", "status": "completed", "conclusion": "failure"},
		]},
	})
	state_blob = {
		"final_merge_pr": 2955,
		"final_merge_ineligible_blocked_at_sha": "oldsha1",  # different SHA
		"final_merge_ineligible_first_blocked_at_utc": 0,
		"final_merge_ineligible_alert_sent_for_sha": "oldsha1",
	}
	result = _run_shell(
		tmp_path,
		'_check_final_merge_ineligibility_alert; echo "EXIT=$?"',
		state_blob=state_blob,
		env_overrides={"ORCH_FINAL_MERGE_INELIGIBLE_ALERT_HOURS": "6"},
	)
	assert result.returncode == 0, result.stderr
	# Clock reset — no alert fired this cycle even though the previous SHA
	# had already received one and the previous timestamp was 0 (would have
	# elapsed past threshold if not reset).
	assert _read_log(tmp_path / "tg_notify.log") == ""

	written = json.loads((tmp_path / "state.json").read_text())
	assert written["final_merge_ineligible_blocked_at_sha"] == "newsha9"
	assert written["final_merge_ineligible_first_blocked_at_utc"] > 0
	assert written["final_merge_ineligible_alert_sent_for_sha"] == ""


def test_alert_no_op_when_no_final_pr_recorded(tmp_path):
	_make_gh_stub(tmp_path, gh_state={})
	state_blob = {}  # no final_merge_pr
	result = _run_shell(
		tmp_path,
		'_check_final_merge_ineligibility_alert; echo "EXIT=$?"',
		state_blob=state_blob,
		env_overrides={"ORCH_FINAL_MERGE_INELIGIBLE_ALERT_HOURS": "6"},
	)
	assert result.returncode == 0, result.stderr
	assert "EXIT=0" in result.stdout
	assert _read_log(tmp_path / "tg_notify.log") == ""


def test_clear_helper_resets_all_ineligibility_keys(tmp_path):
	state_blob = {
		"final_merge_ineligible_blocked_at_sha": "abc",
		"final_merge_ineligible_first_blocked_at_utc": 123456,
		"final_merge_ineligible_alert_sent_for_sha": "abc",
	}
	_make_gh_stub(tmp_path, gh_state={})
	result = _run_shell(
		tmp_path,
		'_clear_final_merge_ineligibility_state; echo "EXIT=$?"',
		state_blob=state_blob,
	)
	assert result.returncode == 0, result.stderr
	assert "EXIT=0" in result.stdout

	written = json.loads((tmp_path / "state.json").read_text())
	assert written["final_merge_ineligible_blocked_at_sha"] == ""
	assert written["final_merge_ineligible_first_blocked_at_utc"] == 0
	assert written["final_merge_ineligible_alert_sent_for_sha"] == ""


def test_summarize_blockers_matches_required_set_and_pending_semantics(tmp_path):
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "abc1234", "base_ref": "main"}},
		"protection": {"main": "404"},
		"check_runs": {"abc1234": [
			{"name": "CI", "status": "completed", "conclusion": "success"},
			{"name": "review / gate", "status": "completed", "conclusion": "failure"},
			{"name": "Copilot", "status": "completed", "conclusion": "failure"},
			{"name": "Snyk", "status": "in_progress", "conclusion": None},
		]},
	})
	result = _run_shell(
		tmp_path,
		'_summarize_final_merge_blockers 2955 abc1234',
		env_overrides={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI,review / gate"},
	)
	assert result.returncode == 0, result.stderr
	out = result.stdout.strip()
	# Successful CI omitted; required failures + pending checks surface,
	# but advisory failures outside the required set do not.
	assert "CI" not in out
	assert "review / gate (failure)" in out
	assert "Copilot (failure)" not in out
	assert "Snyk (in_progress)" in out


def test_summarize_blockers_includes_cancelled_required_check(tmp_path):
	"""The Layer 2 alert lists a cancelled required check as a blocker, and
	a cancelled run superseded by a newer successful run is not listed."""
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"2955": {"head_sha": "abc1234", "base_ref": "main"}},
		"protection": {"main": "404"},
		"check_runs": {"abc1234": [
			{"id": 1, "name": "CI", "status": "completed", "conclusion": "cancelled"},
			{"id": 2, "name": "CI", "status": "completed", "conclusion": "success"},
			{"id": 3, "name": "review / gate", "status": "completed", "conclusion": "cancelled"},
		]},
	})
	result = _run_shell(
		tmp_path,
		'_summarize_final_merge_blockers 2955 abc1234',
		env_overrides={"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI,review / gate"},
	)
	assert result.returncode == 0, result.stderr
	out = result.stdout.strip()
	assert "review / gate (cancelled)" in out
	assert "CI (" not in out


# ---------------------------------------------------------------------------
# Ruleset-required checks — _pr_ruleset_required_check_blockers
# (shubhodeep1/fun-token-multi-chain#579: a ruleset-required commit status
# failed on the final PR; the check-runs gate could not see it).
# ---------------------------------------------------------------------------

_RULESET_SHA = "7ca98c4747ea6d5b73c95c46501b8483cd037b89"
_RULESET_PROBE = (
	f'_pr_ruleset_required_check_blockers "{_RULESET_SHA}" main; '
	'echo "EXIT=$? SUMMARY=${PR_RULESET_BLOCKERS_SUMMARY}"'
)


def _api_paths(tmp_path):
	return [
		next((a for a in c["argv"] if a.startswith("repos/")), "")
		for c in _read_gh_calls(tmp_path)
	]


def test_ruleset_blockers_none_configured_costs_one_call(tmp_path):
	_make_gh_stub(tmp_path, gh_state={"rules": {"main": []}})
	result = _run_shell(tmp_path, _RULESET_PROBE)
	assert result.returncode == 0, result.stderr
	assert "EXIT=0 SUMMARY=" in result.stdout
	# Sourcing the poller issues its own calls; count only the helper's.
	paths = [p for p in _api_paths(tmp_path) if "/rules/" in p or _RULESET_SHA in p]
	assert paths == ["repos/test-owner/test-repo/rules/branches/main?per_page=100"], paths


def test_ruleset_blockers_reports_failing_required_commit_status(tmp_path):
	_make_gh_stub(tmp_path, gh_state={
		"rules": {"main": ["coding-workflows/workflow-integrity"]},
		"statuses": {_RULESET_SHA: [
			{"context": "coding-workflows/workflow-integrity", "state": "failure"},
			{"context": "orchestrator/integration-pr-not-ready", "state": "success"},
		]},
	})
	result = _run_shell(tmp_path, _RULESET_PROBE)
	assert result.returncode == 0, result.stderr
	assert "EXIT=1 SUMMARY=coding-workflows/workflow-integrity (failure)" in result.stdout
	# Every required context had a commit status, so check-runs are not fetched.
	assert not any("/check-runs" in p for p in _api_paths(tmp_path))


def test_ruleset_blockers_passes_success_status(tmp_path):
	_make_gh_stub(tmp_path, gh_state={
		"rules": {"main": ["coding-workflows/workflow-integrity"]},
		"statuses": {_RULESET_SHA: [
			{"context": "coding-workflows/workflow-integrity", "state": "success"},
		]},
	})
	result = _run_shell(tmp_path, _RULESET_PROBE)
	assert result.returncode == 0, result.stderr
	assert "EXIT=0 SUMMARY=" in result.stdout


def test_ruleset_blockers_falls_back_to_check_runs_and_flags_missing(tmp_path):
	_make_gh_stub(tmp_path, gh_state={
		"rules": {"main": ["CI", "Lint", "Never Reported"]},
		"statuses": {_RULESET_SHA: []},
		"check_runs": {_RULESET_SHA: [
			{"id": 1, "name": "CI", "status": "completed", "conclusion": "failure"},
			{"id": 2, "name": "CI", "status": "completed", "conclusion": "success"},
			{"id": 3, "name": "Lint", "status": "in_progress", "conclusion": None},
		]},
	})
	result = _run_shell(tmp_path, _RULESET_PROBE)
	assert result.returncode == 0, result.stderr
	# The newest CI run passed; Lint is still running; the third never reported.
	assert "EXIT=1 SUMMARY=Lint (pending), Never Reported (missing)" in result.stdout


def test_ruleset_blockers_fetches_check_runs_when_other_statuses_exist(tmp_path):
	# A required context backed only by a check-run must not be reported as
	# missing just because the head carries some unrelated commit status.
	_make_gh_stub(tmp_path, gh_state={
		"rules": {"main": ["CI"]},
		"statuses": {_RULESET_SHA: [
			{"context": "orchestrator/integration-pr-not-ready", "state": "success"},
		]},
		"check_runs": {_RULESET_SHA: [
			{"id": 1, "name": "CI", "status": "completed", "conclusion": "success"},
		]},
	})
	result = _run_shell(tmp_path, _RULESET_PROBE)
	assert result.returncode == 0, result.stderr
	assert "EXIT=0 SUMMARY=" in result.stdout
	assert any("/check-runs" in p for p in _api_paths(tmp_path))


def test_ruleset_blockers_lookup_failure_returns_two(tmp_path):
	_make_gh_stub(tmp_path, gh_state={"rules": {"main": "fail"}})
	result = _run_shell(tmp_path, _RULESET_PROBE)
	assert result.returncode == 0, result.stderr
	assert "EXIT=2 SUMMARY=" in result.stdout


def test_alert_names_ruleset_blocker_when_pr_blocked(tmp_path):
	_make_gh_stub(tmp_path, gh_state={
		"pr": {"596": {"head_sha": _RULESET_SHA, "base_ref": "main", "mergeable_state": "blocked"}},
		"rules": {"main": ["coding-workflows/workflow-integrity"]},
		"statuses": {_RULESET_SHA: [
			{"context": "coding-workflows/workflow-integrity", "state": "failure"},
		]},
		"check_runs": {_RULESET_SHA: []},
	})
	state_blob = {
		"final_merge_pr": 596,
		"final_merge_ineligible_blocked_at_sha": _RULESET_SHA,
		"final_merge_ineligible_first_blocked_at_utc": 0,
		"final_merge_ineligible_alert_sent_for_sha": "",
	}
	result = _run_shell(
		tmp_path,
		'_check_final_merge_ineligibility_alert; echo "EXIT=$?"',
		state_blob=state_blob,
		env_overrides={"ORCH_FINAL_MERGE_INELIGIBLE_ALERT_HOURS": "6"},
	)
	assert result.returncode == 0, result.stderr
	assert "EXIT=0" in result.stdout
	tracking_log = _read_log(tmp_path / "tracking_comments.log")
	assert "ruleset: coding-workflows/workflow-integrity (failure)" in tracking_log
	assert "ruleset: coding-workflows/workflow-integrity (failure)" in _read_log(tmp_path / "tg_notify.log")


# ---------------------------------------------------------------------------
# Issue #10501 — final PR with a settled red required check
# (_final_pr_red_check_handle). A failed required check with nothing pending
# gets one rerun-failed-jobs, then the final-CI repair, then one alert and the
# final-merge budget. Pending or green checks keep today's wait with no extra
# request.
# ---------------------------------------------------------------------------

RED_PR = "10295"
RED_HEAD = "9" * 40
RED_HEAD_2 = "8" * 40
RED_RUN = "46626326329"

_RED_STUB = r'''#!/usr/bin/env python3
import json
import re
import sys
from pathlib import Path

state_path = Path(__STATE_PATH__)
blob = json.loads(state_path.read_text(encoding="utf-8"))
state = blob["gh"]
args = sys.argv[1:]
with Path(blob["calls_path"]).open("a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": args}) + "\n")

if args[:2] == ["workflow", "run"]:
    sys.exit(1 if state.get("workflow_run_fail") else 0)
if not args or args[0] != "api":
    sys.exit(99)
path = None
jq = None
method = "GET"
it = iter(args[1:])
for tok in it:
    if tok == "--jq":
        jq = next(it, None)
    elif tok in ("--paginate", "--slurp", "-i"):
        continue
    elif tok == "-X":
        method = next(it, "GET")
    elif tok.startswith("-"):
        next(it, None)
    elif path is None:
        path = tok
path = path or ""

m = re.match(r"^repos/[^/]+/[^/]+/actions/runs/(\d+)/rerun-failed-jobs$", path)
if m and method == "POST":
    if state.get("rerun_post_fail"):
        sys.stderr.write("HTTP 403: already running\n")
        sys.exit(1)
    sys.stdout.write("{}")
    sys.exit(0)
m = re.match(r"^repos/[^/]+/[^/]+/actions/runs/(\d+)$", path)
if m:
    run = state.get("runs", {}).get(m.group(1))
    if run is None:
        sys.stderr.write("HTTP 404\n")
        sys.exit(1)
    sys.stdout.write(json.dumps(run))
    sys.exit(0)
m = re.match(r"^repos/[^/]+/[^/]+/issues/(\d+)/comments(\?.*)?$", path)
if m:
    if method == "POST":
        sys.stdout.write("{}")
        sys.exit(0)
    sys.stdout.write(json.dumps(state.get("comments", [])))
    sys.exit(0)
m = re.match(r"^repos/[^/]+/[^/]+/pulls/(\d+)$", path)
if m:
    pr = state["pr"][m.group(1)]
    if jq and jq.strip().startswith("if .state") and state.get("repair_pull_read_fail"):
        sys.stderr.write("HTTP 502\n")
        sys.exit(1)
    if jq and jq.strip().startswith("if .state"):
        sys.stdout.write("%s %s test-owner/test-repo %s\n" % (pr["head_sha"], pr.get("head_ref", "orchestrator/project-10290"), pr["base_ref"]))
    else:
        sys.stdout.write(json.dumps({"number": int(m.group(1)), "state": "open", "head": {"sha": pr["head_sha"]}, "base": {"ref": pr["base_ref"]}}))
    sys.exit(0)
m = re.match(r"^repos/[^/]+/[^/]+/branches/(.+)/protection$", path)
if m:
    sys.stderr.write("HTTP 404: Branch not protected\n")
    sys.exit(1)
m = re.match(r"^repos/[^/]+/[^/]+/commits/([^/]+)/check-runs.*$", path)
if m:
    runs = state.get("check_runs", {}).get(m.group(1), [])
    body = {"total_count": len(runs), "check_runs": runs}
    sys.stdout.write(json.dumps([body] if "--paginate" in args else body))
    sys.exit(0)
if re.match(r"^repos/[^/]+/[^/]+$", path):
    sys.stdout.write("main" if jq else json.dumps({"default_branch": "main"}))
    sys.exit(0)
sys.stderr.write("unhandled gh api path: %r\n" % (path,))
sys.exit(99)
'''


def _make_red_stub(tmp: Path, gh_state: dict) -> None:
	bin_dir = tmp / "bin"
	bin_dir.mkdir(parents=True, exist_ok=True)
	state_path = tmp / "gh_state.json"
	state_path.write_text(json.dumps({"gh": gh_state, "calls_path": str(tmp / "gh_calls.jsonl")}), encoding="utf-8")
	gh_path = bin_dir / "gh"
	gh_path.write_text(_RED_STUB.replace("__STATE_PATH__", repr(str(state_path))), encoding="utf-8")
	gh_path.chmod(0o755)


def _red_check_run(name="CI", conclusion="failure", status="completed", run_id=RED_RUN, job=1):
	return {"id": job, "name": name, "status": status, "conclusion": conclusion if status == "completed" else None,
		"details_url": f"https://github.com/test-owner/test-repo/actions/runs/{run_id}/job/{job}"}


def _red_state(*, head=RED_HEAD, check_runs=None, run=None, **extra):
	state = {
		"pr": {RED_PR: {"head_sha": head, "base_ref": "main"}},
		"check_runs": {head: check_runs if check_runs is not None else [_red_check_run()]},
		"runs": {RED_RUN: run if run is not None else {"status": "completed", "conclusion": "failure", "run_attempt": 1, "head_sha": head}},
	}
	state.update(extra)
	return state


def _red_poll(tmp: Path, gh_state: dict, *, head=RED_HEAD, env=None, project_state=None, fresh_calls=True, prelude=""):
	"""One poll of the final-merge check gate plus the red-check handler.
	Returns (result, gh calls of this poll, project state after the poll)."""
	calls_path = tmp / "gh_calls.jsonl"
	if fresh_calls and calls_path.exists():
		calls_path.unlink()
	_make_red_stub(tmp, gh_state)
	overrides = {
		"ORCH_FINAL_MERGE_REQUIRED_CHECKS": "CI",
		"GITHUB_SERVER_URL": "https://github.com",
		"FINAL_CI_FAILED_RETRY_SLEEP_SECS": "0",
		"CI_CANCELLED_AUTO_RERUN_ENABLED": "true",
	}
	overrides.update(env or {})
	body = prelude + (
		'FINAL_MERGE_BUDGET_ELIGIBLE=1\n'
		f'if ! _pr_checks_completed {RED_PR} "{head}" "main"; then\n'
		'  FINAL_MERGE_BUDGET_ELIGIBLE="0"\n'
		f'  _final_pr_red_check_handle 192 {RED_PR} "{head}"\n'
		'fi\n'
		'echo "BUDGET=${FINAL_MERGE_BUDGET_ELIGIBLE}"\n'
	)
	result = _run_shell(tmp, body, state_blob=project_state if project_state is not None else {}, env_overrides=overrides)
	after = json.loads((tmp / "state.json").read_text(encoding="utf-8"))
	return result, _read_gh_calls(tmp), after


def _decision_lines(result):
	return [line for line in result.stdout.splitlines() if line.startswith("ORCH_FINAL_PR_RED_CHECK ")]


def _posts(calls, suffix):
	return [c for c in calls if "POST" in c["argv"] and any(a.endswith(suffix) for a in c["argv"])]


def _dispatches(calls):
	return [c for c in calls if c["argv"][:2] == ["workflow", "run"]]


def _api_paths_of(calls):
	return [next((a for a in c["argv"] if a.startswith("repos/")), "") for c in calls]


def test_red_check_pending_required_check_keeps_todays_wait(tmp_path):
	state = _red_state(check_runs=[_red_check_run(status="in_progress")])
	result, calls, after = _red_poll(tmp_path, state)
	assert result.returncode == 0, result.stderr
	assert "BUDGET=0" in result.stdout
	assert _decision_lines(result) == []
	assert "final_pr_red_check" not in after
	assert not any("/actions/runs/" in p for p in _api_paths_of(calls))
	_, off_calls, _ = _red_poll(tmp_path, state, env={"ORCH_FINAL_PR_RED_CHECK_ENABLED": "false"})
	assert len(calls) == len(off_calls)


def test_red_check_green_checks_make_no_extra_request(tmp_path):
	state = _red_state(check_runs=[_red_check_run(conclusion="success")])
	result, calls, after = _red_poll(tmp_path, state)
	assert "BUDGET=1" in result.stdout
	assert _decision_lines(result) == []
	_, off_calls, _ = _red_poll(tmp_path, state, env={"ORCH_FINAL_PR_RED_CHECK_ENABLED": "false"})
	assert len(calls) == len(off_calls)
	assert not any("/actions/runs/" in p for p in _api_paths_of(calls))


def test_red_check_terminal_infra_failure_reruns_once(tmp_path):
	state = _red_state(check_runs=[_red_check_run(conclusion="cancelled")])
	result, calls, after = _red_poll(tmp_path, state)
	assert result.returncode == 0, result.stderr
	lines = _decision_lines(result)
	assert lines == [f"ORCH_FINAL_PR_RED_CHECK tracking=192 pr={RED_PR} head={RED_HEAD} check=CI class=infra action=rerun reason=first_failure"]
	assert len(_posts(calls, f"/actions/runs/{RED_RUN}/rerun-failed-jobs")) == 1
	record = after["final_pr_red_check"]
	assert record["head_sha"] == RED_HEAD and record["step"] == "rerun_requested" and record["class"] == "infra"
	assert record["run_ids"] == [int(RED_RUN)]
	assert "BUDGET=0" in result.stdout
	# Next poll on the same head: the re-run is queued (pending) -> no second POST.
	queued = _red_state(check_runs=[_red_check_run(status="queued")], run={"status": "queued", "conclusion": None, "run_attempt": 2, "head_sha": RED_HEAD})
	result2, calls2, after2 = _red_poll(tmp_path, queued, project_state=after)
	assert _posts(calls2, "/rerun-failed-jobs") == []
	assert _decision_lines(result2) == []
	# Re-run finished red again with the record in place: no second POST either.
	again = _red_state(check_runs=[_red_check_run(conclusion="cancelled")], run={"status": "completed", "conclusion": "cancelled", "run_attempt": 2, "head_sha": RED_HEAD})
	result3, calls3, after3 = _red_poll(tmp_path, again, project_state=after2)
	assert _posts(calls3, "/rerun-failed-jobs") == []
	assert _decision_lines(result3)[0].endswith("class=infra action=alert reason=infra_rerun_failed")
	assert "BUDGET=1" in result3.stdout


def test_red_check_test_failure_with_passing_rerun(tmp_path):
	result, calls, after = _red_poll(tmp_path, _red_state())
	assert _decision_lines(result)[0].endswith("class=test action=rerun reason=first_failure")
	assert len(_posts(calls, "/rerun-failed-jobs")) == 1
	green = _red_state(check_runs=[_red_check_run(conclusion="success")], run={"status": "completed", "conclusion": "success", "run_attempt": 2, "head_sha": RED_HEAD})
	result2, calls2, _ = _red_poll(tmp_path, green, project_state=after)
	assert "BUDGET=1" in result2.stdout
	assert _decision_lines(result2) == []
	assert not any("/actions/runs/" in p for p in _api_paths_of(calls2))


def test_red_check_failing_rerun_dispatches_one_repair(tmp_path):
	_, _, after = _red_poll(tmp_path, _red_state())
	red_again = _red_state(run={"status": "completed", "conclusion": "failure", "run_attempt": 2, "head_sha": RED_HEAD})
	result, calls, after2 = _red_poll(tmp_path, red_again, project_state=after)
	assert result.returncode == 0, result.stderr
	assert _decision_lines(result) == [f"ORCH_FINAL_PR_RED_CHECK tracking=192 pr={RED_PR} head={RED_HEAD} check=CI class=test action=repair reason=rerun_failed"]
	assert len(_posts(calls, f"/issues/{RED_PR}/comments")) == 1
	assert len(_dispatches(calls)) == 1
	assert _posts(calls, "/rerun-failed-jobs") == []
	assert after2["final_pr_red_check"]["step"] == "repair_dispatched"
	assert after2["final_pr_red_check"]["repair_at"]
	assert "BUDGET=0" in result.stdout
	# Next poll inside the wait window: no second dispatch and no API read.
	result3, calls3, _ = _red_poll(tmp_path, red_again, project_state=after2)
	assert _dispatches(calls3) == [] and _posts(calls3, "/comments") == []
	assert not any("/actions/runs/" in p for p in _api_paths_of(calls3))
	assert _decision_lines(result3)[0].endswith("action=wait reason=repair_in_progress")


def test_red_check_repair_exhausted_alerts_once_and_counts_budget(tmp_path):
	red_again = _red_state(run={"status": "completed", "conclusion": "failure", "run_attempt": 2, "head_sha": RED_HEAD})
	project = {"final_pr_red_check": {"head_sha": RED_HEAD, "class": "test", "step": "repair_dispatched",
		"run_ids": [int(RED_RUN)], "rerun_at": "2026-12-01T10:00:00Z", "repair_at": "2026-12-01T10:05:00Z", "reason": "rerun_failed"}}
	result, calls, after = _red_poll(tmp_path, red_again, project_state=project)
	assert _decision_lines(result)[0].endswith("class=test action=alert reason=repair_did_not_fix")
	assert "BUDGET=1" in result.stdout
	assert after["final_pr_red_check"]["step"] == "alerted"
	tg = _read_log(tmp_path / "tg_notify.log")
	assert tg.count("---") == 1 and "repair_did_not_fix" in tg
	assert "Final PR required check stays red" in _read_log(tmp_path / "tracking_comments.log")
	result2, calls2, _ = _red_poll(tmp_path, red_again, project_state=after)
	assert _decision_lines(result2)[0].endswith("action=alert reason=budget_counted")
	assert "BUDGET=1" in result2.stdout
	assert _read_log(tmp_path / "tg_notify.log").count("---") == 1
	assert not any("/actions/runs/" in p for p in _api_paths_of(calls2))


def test_red_check_repair_cannot_dispatch_alerts_at_once(tmp_path):
	_, _, after = _red_poll(tmp_path, _red_state())
	red_again = _red_state(run={"status": "completed", "conclusion": "failure", "run_attempt": 2, "head_sha": RED_HEAD}, workflow_run_fail=True)
	result, calls, after2 = _red_poll(tmp_path, red_again, project_state=after)
	assert _decision_lines(result)[0].endswith("class=test action=alert reason=repair_unavailable")
	assert "BUDGET=1" in result.stdout
	assert after2["final_pr_red_check"]["step"] == "alerted"


def test_red_check_infra_head_whose_rerun_fails_a_test_gets_the_repair(tmp_path):
	# Attempt 1 cancelled (infra); the re-run fails with `failure`: the re-run's
	# result wins, so the repair runs instead of the infra alert.
	_, _, after = _red_poll(tmp_path, _red_state(check_runs=[_red_check_run(conclusion="cancelled")]))
	assert after["final_pr_red_check"]["class"] == "infra"
	assert after["final_pr_red_check"]["class_source"] == "conclusion"
	red_again = _red_state(run={"status": "completed", "conclusion": "failure", "run_attempt": 2, "head_sha": RED_HEAD})
	result, calls, after2 = _red_poll(tmp_path, red_again, project_state=after)
	assert result.returncode == 0, result.stderr
	assert _decision_lines(result) == [f"ORCH_FINAL_PR_RED_CHECK tracking=192 pr={RED_PR} head={RED_HEAD} check=CI class=test action=repair reason=rerun_failed"]
	assert len(_dispatches(calls)) == 1
	assert after2["final_pr_red_check"]["class"] == "test"
	assert after2["final_pr_red_check"]["step"] == "repair_dispatched"
	assert "BUDGET=0" in result.stdout


def test_red_check_verdict_infra_head_whose_rerun_fails_again_alerts_infra(tmp_path):
	# Attempt 1 concluded `failure` and classify-run called it infra (e.g. a
	# runner shutdown; the `lint` aggregate fails with it). A re-run that fails
	# the same way keeps the infra class: the infra alert, no repair dispatch.
	project = {"final_pr_red_check": {"head_sha": RED_HEAD, "class": "infra", "class_source": "verdict",
		"step": "rerun_requested", "run_ids": [int(RED_RUN)], "rerun_at": "2026-12-01T10:00:00Z", "reason": "first_failure"}}
	red_again = _red_state(run={"status": "completed", "conclusion": "failure", "run_attempt": 2, "head_sha": RED_HEAD})
	result, calls, after = _red_poll(tmp_path, red_again, project_state=project)
	assert result.returncode == 0, result.stderr
	assert _decision_lines(result) == [f"ORCH_FINAL_PR_RED_CHECK tracking=192 pr={RED_PR} head={RED_HEAD} check=CI class=infra action=alert reason=infra_rerun_failed"]
	assert _dispatches(calls) == []
	assert after["final_pr_red_check"]["class"] == "infra"
	assert after["final_pr_red_check"]["step"] == "alerted"
	assert "BUDGET=1" in result.stdout


def test_red_check_already_rerun_head_with_attempt1_infra_verdict_gets_the_repair(tmp_path):
	# No record yet and the failing run is already on attempt 2 (the sweep or a
	# person re-ran it). classify-run reads attempt 1 only, so it is not run
	# at all (an infra verdict would be relabelled anyway): the attempt-2
	# `failure` is classed `test` and repaired.
	red_again = _red_state(run={"status": "completed", "conclusion": "failure", "run_attempt": 2, "head_sha": RED_HEAD})
	result, calls, after = _red_poll(tmp_path, red_again, prelude="_final_pr_red_check_classify() { echo CLASSIFY_CALLED >&2; echo infra; }\n")
	assert result.returncode == 0, result.stderr
	assert "CLASSIFY_CALLED" not in result.stderr
	assert _decision_lines(result) == [f"ORCH_FINAL_PR_RED_CHECK tracking=192 pr={RED_PR} head={RED_HEAD} check=CI class=test action=repair reason=rerun_failed"]
	assert len(_dispatches(calls)) == 1
	assert _posts(calls, "/rerun-failed-jobs") == []
	assert after["final_pr_red_check"]["class"] == "test"
	assert after["final_pr_red_check"]["class_source"] == "attempt1_verdict"
	assert after["final_pr_red_check"]["step"] == "repair_dispatched"
	assert "BUDGET=0" in result.stdout


def test_red_check_transient_repair_failure_retries_then_alerts(tmp_path):
	red_again = _red_state(run={"status": "completed", "conclusion": "failure", "run_attempt": 2, "head_sha": RED_HEAD}, repair_pull_read_fail=True)
	recent = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
	project = {"final_pr_red_check": {"head_sha": RED_HEAD, "class": "test", "step": "rerun_requested",
		"run_ids": [int(RED_RUN)], "rerun_at": recent, "reason": "first_failure"}}
	result, calls, after = _red_poll(tmp_path, red_again, project_state=project)
	assert _decision_lines(result)[0].endswith("class=test action=wait reason=repair_retry")
	assert "BUDGET=0" in result.stdout
	assert after["final_pr_red_check"]["step"] == "rerun_requested"
	assert _dispatches(calls) == [] and _read_log(tmp_path / "tg_notify.log") == ""
	# Past the wait window the transient failure alerts once.
	project["final_pr_red_check"]["rerun_at"] = "2000-01-01T00:00:00Z"
	result2, _, after2 = _red_poll(tmp_path, red_again, project_state=project)
	assert _decision_lines(result2)[0].endswith("class=test action=alert reason=repair_unavailable")
	assert "BUDGET=1" in result2.stdout
	assert after2["final_pr_red_check"]["step"] == "alerted"


def test_red_check_infra_verdicts_match_ci_cancelled_rerun():
	text = POLLER_SCRIPT.read_text(encoding="utf-8")
	start = text.index("_final_pr_red_check_classify()\n")
	block = text[start:text.index("\n}\n", start)]
	match = re.search(r"case \"\$\{final_red_verdict\}\" in\n\t+([a-z_|]+)\) ;;", block)
	assert match, "verdict case not found"
	python = (REPO_ROOT / "scripts" / "ci_cancelled_rerun.py").read_text(encoding="utf-8")
	verdicts = re.search(r"^INFRA_VERDICTS = \(([^)]*)\)", python, re.M)
	assert verdicts
	assert set(match.group(1).split("|")) == set(re.findall(r'"([a-z_]+)"', verdicts.group(1)))


def test_red_check_head_moved_resets_record(tmp_path):
	project = {"final_pr_red_check": {"head_sha": RED_HEAD, "class": "test", "step": "alerted", "run_ids": [int(RED_RUN)], "reason": "repair_did_not_fix"}}
	moved = _red_state(head=RED_HEAD_2)
	result, calls, after = _red_poll(tmp_path, moved, head=RED_HEAD_2, project_state=project)
	assert _decision_lines(result)[0].endswith("action=rerun reason=first_failure")
	assert len(_posts(calls, "/rerun-failed-jobs")) == 1
	assert after["final_pr_red_check"]["head_sha"] == RED_HEAD_2
	assert after["final_pr_red_check"]["step"] == "rerun_requested"
	assert "BUDGET=0" in result.stdout


def test_red_check_switch_off_restores_the_wait(tmp_path):
	for value in ("false", "FALSE", "maybe"):
		result, calls, after = _red_poll(tmp_path, _red_state(), env={"ORCH_FINAL_PR_RED_CHECK_ENABLED": value})
		assert _decision_lines(result) == []
		assert _posts(calls, "/rerun-failed-jobs") == [] and _dispatches(calls) == []
		assert not any("/actions/runs/" in p for p in _api_paths_of(calls))
		assert "final_pr_red_check" not in after
		assert "BUDGET=0" in result.stdout
		assert _read_log(tmp_path / "tg_notify.log") == ""
	assert "::warning::ORCH_FINAL_PR_RED_CHECK_ENABLED is not true or false" in result.stdout
	assert "maybe" not in result.stdout


def test_red_check_non_actions_check_keeps_the_wait(tmp_path):
	third_party = dict(_red_check_run(), details_url="https://ci.example.com/build/5")
	result, calls, after = _red_poll(tmp_path, _red_state(check_runs=[third_party]))
	assert _decision_lines(result) == [f"ORCH_FINAL_PR_RED_CHECK tracking=192 pr={RED_PR} head={RED_HEAD} check=CI class=test action=wait reason=non_actions_check"]
	assert _posts(calls, "/rerun-failed-jobs") == []
	assert "final_pr_red_check" not in after
	assert "BUDGET=0" in result.stdout


def test_red_check_is_wired_into_the_final_merge_branch():
	text = POLLER_SCRIPT.read_text(encoding="utf-8")
	block = text[text.index('Required checks not complete for PR #${final_pr}. Will retry next poll."'):]
	block = block[:block.index("return 1")]
	assert '_final_pr_red_check_handle "${TRACKING_NUM:-}" "${final_pr}" "${pr_head_sha}" || true' in block
	workflow = (REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml").read_text(encoding="utf-8")
	assert "  ORCH_FINAL_PR_RED_CHECK_ENABLED: ${{ vars.ORCH_FINAL_PR_RED_CHECK_ENABLED || 'true' }}\n" in workflow
	assert "  ORCH_FINAL_PR_RED_CHECK_REPAIR_WAIT_MINUTES: ${{ vars.ORCH_FINAL_PR_RED_CHECK_REPAIR_WAIT_MINUTES || '180' }}\n" in workflow
	assert "for f in ci_cancelled_rerun.py review_final_ci_failed.sh review_freshness_ci_failed.sh final_ci_overflow.sh ci_docs_only_paths.sh; do" in workflow
