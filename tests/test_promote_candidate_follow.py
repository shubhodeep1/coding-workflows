#!/usr/bin/env python3
"""scripts/promote_candidate_follow.sh and its wiring (Phase 2 of
docs/plans/pin-promote-cycle-to-candidate-plan.md).

The follower keeps `promote-candidate` at the main tip unless the
`promote-cycle-frozen` tag marks a frozen promote cycle. Each case runs the
real script against a stub `gh` (canned status and body per method + path),
a stub `date` (fixed epoch and UTC hour) and a stub `curl` (Telegram).
The script runs from a temporary copy of scripts/ (the follower and its
helpers) whose `ci_cancelled_rerun.py` is a stub printing a canned
`infra-crash-scan` line, for the crash-limit release of issue #10753.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "promote_candidate_follow.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "promote-candidate-follow.yml"
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
TEMPLATES_DIR = REPO_ROOT / "workflow-templates"
REPO = "shubhodeep1/coding-workflows"
MAIN_SHA = "a" * 40
OLD_SHA = "b" * 40
TAG_OBJ = "c" * 40
NOW = 1_800_000_000
# Crash-limit release (issue #10753): the tag's candidate, the cycle's tracking
# issue and the trusted login.
CANDIDATE = "d" * 40
TRACKING = 192
LOGIN = "shubhodeep1"
FROZEN_AT = NOW - 3600
SUPPORT_FILES = ("promote_candidate_follow.sh", "gh_helpers.sh", "tg_helpers.sh", "emit_event.sh", "orchestrate_state_v2.py")
EMPTY_SCAN = {"outcome": "ok", "crashes": [], "checked": [], "pr_issue": {}, "truncated": False}
INTERNAL_WRAPPERS = [
	"internal-cancel-on-pr-close.yml",
	"internal-check-failure-triage.yml",
	"internal-clarify.yml",
	"internal-implement.yml",
	"internal-issue-pr-status.yml",
	"internal-memory-maintenance.yml",
	"internal-orchestrate-clarify-respond.yml",
	"internal-orchestrate-poll.yml",
	"internal-orchestrate.yml",
	"internal-plan.yml",
	"internal-review.yml",
	"internal-validate.yml",
	"internal-workflow-failure-heal.yml",
]
# internal-*.yml callers of a local reusable workflow (./.github/workflows/...),
# which run the YAML and scripts of the same commit instead of promote-candidate.
INTERNAL_LOCAL_CALLERS = {
	"internal-sync-ai-labels.yml": ["./.github/workflows/sync_ai_labels.yml"],
}

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as log:
	log.write(json.dumps(args) + "\n")
if args[:1] != ["api"]:
	sys.exit(1)
method, path, include = "GET", "", False
i = 1
while i < len(args):
	arg = args[i]
	if arg in ("-X", "--method"):
		method = args[i + 1]; i += 2; continue
	if arg in ("-f", "-F", "--jq"):
		i += 2; continue
	if arg == "-i":
		include = True; i += 1; continue
	if arg == "--paginate":
		i += 1; continue
	path = arg; i += 1
routes = json.loads(Path(os.environ["FAKE_GH_ROUTES"]).read_text())
entry = routes.get(f"{method} {path}", [404, {"message": "Not Found"}])
if entry and isinstance(entry[0], list):
	# A list of [status, body] answers, one per call (the last one repeats).
	counts_path = Path(os.environ["FAKE_GH_ROUTES"] + ".counts")
	counts = json.loads(counts_path.read_text()) if counts_path.exists() else {}
	index = counts.get(f"{method} {path}", 0)
	counts[f"{method} {path}"] = index + 1
	counts_path.write_text(json.dumps(counts))
	entry = entry[min(index, len(entry) - 1)]
status, body = entry
text = json.dumps(body)
if include:
	sys.stdout.write(f"HTTP/2.0 {status} X\r\ncontent-type: application/json\r\n\r\n{text}")
else:
	sys.stdout.write(text)
if status >= 300:
	sys.stderr.write(f"gh: {body.get('message', 'error')} (HTTP {status})\n")
	sys.exit(1)
'''

FAKE_DATE = r'''#!/bin/sh
for a in "$@"; do
	case "$a" in
		+%H) echo "${FAKE_HOUR:-12}"; exit 0 ;;
		+%s) echo "${FAKE_NOW}"; exit 0 ;;
	esac
done
exec /bin/date "$@"
'''

FAKE_SCAN = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
known = ""
if "--known-file" in args:
	try:
		known = open(args[args.index("--known-file") + 1], encoding="utf-8").read()
	except OSError:
		known = ""
with open(os.environ["FAKE_SCAN_LOG"], "a", encoding="utf-8") as log:
	log.write(json.dumps({"args": args, "known": known}) + "\n")
print("noise before the result line")
print(os.environ.get("FAKE_SCAN_JSON", "{}"))
sys.exit(int(os.environ.get("FAKE_SCAN_RC", "0")))
'''

FAKE_CURL = r'''#!/bin/sh
printf '%s\n' "$*" >> "${FAKE_CURL_LOG}"
printf '{"ok":true,"result":{"message_id":7}}'
'''


def _branch(sha: str = OLD_SHA, protected: bool = True) -> list:
	return [200, {"name": "promote-candidate", "commit": {"sha": sha}, "protected": protected}]


def _routes(*, branch: list | None = None, tag: list | None = None, tag_object: list | None = None, main_sha: str = MAIN_SHA, writes: dict | None = None) -> dict:
	routes = {
		f"GET repos/{REPO}/branches/promote-candidate": branch if branch is not None else _branch(),
		f"GET repos/{REPO}/git/ref/heads/main": [200, {"ref": "refs/heads/main", "object": {"sha": main_sha, "type": "commit"}}],
		f"PATCH repos/{REPO}/git/refs/heads/promote-candidate": [200, {"ref": "refs/heads/promote-candidate"}],
		f"POST repos/{REPO}/git/refs": [201, {"ref": "refs/heads/promote-candidate"}],
		f"DELETE repos/{REPO}/git/refs/tags/promote-cycle-frozen": [204, {}],
	}
	if tag is not None:
		routes[f"GET repos/{REPO}/git/ref/tags/promote-cycle-frozen"] = tag
	if tag_object is not None:
		routes[f"GET repos/{REPO}/git/tags/{TAG_OBJ}"] = tag_object
	routes.update(writes or {})
	return routes


def _annotated_tag() -> list:
	return [200, {"ref": "refs/tags/promote-cycle-frozen", "object": {"sha": TAG_OBJ, "type": "tag"}}]


def _lightweight_tag() -> list:
	return [200, {"ref": "refs/tags/promote-cycle-frozen", "object": {"sha": MAIN_SHA, "type": "commit"}}]


def _message(text: str) -> list:
	return [200, {"sha": TAG_OBJ, "message": text}]


def _no_cycle(routes: dict) -> dict:
	"""An old freeze whose tag names a candidate and no open tracking issue
	(issue #11242): the liveness check finds no cycle, so the age limit deletes."""
	routes[f"GET repos/{REPO}/git/tags/{TAG_OBJ}"][1]["object"] = {"sha": CANDIDATE, "type": "commit"}
	routes["GET user"] = [200, {"login": LOGIN}]
	routes[f"GET repos/{REPO}/issues?labels=ai:comprehensive-test-pending&state=open&per_page=20"] = [200, []]
	return routes


def _run(routes: dict, *, event: str = "push", hour: str = "12", **extra: str) -> tuple[subprocess.CompletedProcess, list[list[str]], str]:
	run = _run_full(routes, event=event, hour=hour, **extra)
	return run["result"], run["calls"], run["curl"]


def _run_full(routes: dict, *, event: str = "push", hour: str = "12", now: int = NOW, scan: dict | None = None,
		scan_rc: int = 0, extract_stub: str | None = None, **extra: str) -> dict:
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp = Path(tmp_name)
		bin_dir = tmp / "bin"
		bin_dir.mkdir()
		for name, body in (("gh", FAKE_GH), ("date", FAKE_DATE), ("curl", FAKE_CURL)):
			(bin_dir / name).write_text(body, encoding="utf-8")
			(bin_dir / name).chmod(0o755)
		scripts_dir = tmp / "scripts"
		scripts_dir.mkdir()
		for name in SUPPORT_FILES:
			shutil.copy2(REPO_ROOT / "scripts" / name, scripts_dir / name)
		(scripts_dir / "ci_cancelled_rerun.py").write_text(FAKE_SCAN, encoding="utf-8")
		if extract_stub is not None:
			# Replaces the copied state helper (issue #12691: empty/oversize state).
			(scripts_dir / "orchestrate_state_v2.py").write_text(extract_stub, encoding="utf-8")
		(tmp / "routes.json").write_text(json.dumps(routes), encoding="utf-8")
		env = {
			"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
			"HOME": str(tmp),
			"TMPDIR": str(tmp),
			"FAKE_GH_ROUTES": str(tmp / "routes.json"),
			"FAKE_GH_LOG": str(tmp / "gh.log"),
			"FAKE_CURL_LOG": str(tmp / "curl.log"),
			"FAKE_NOW": str(now),
			"FAKE_SCAN_LOG": str(tmp / "scan.log"),
			"FAKE_SCAN_JSON": json.dumps(EMPTY_SCAN if scan is None else scan),
			"FAKE_SCAN_RC": str(scan_rc),
			"FAKE_HOUR": hour,
			"GH_TOKEN": "synthetic-token-value",
			"GITHUB_REPOSITORY": REPO,
			"GITHUB_EVENT_NAME": event,
			"GH_RETRY_MAX_ATTEMPTS": "1",
			"GH_RATE_LIMIT_BREAKER_FILE": str(tmp / "breaker"),
			"TG_BOT_SECRET": "synthetic-bot",
			"TG_CHAT_ID": "123",
			"ALERT_MSG_LEVEL": "WARNING",
			# Alert relay (Phase 2) off: these cases count direct sends;
			# tests/test_alert_relay_senders.py covers the relay path.
			"ALERT_RELAY_URL": "off",
			"PYTHONDONTWRITEBYTECODE": "1",
			**extra,
		}
		result = subprocess.run(["bash", str(scripts_dir / SCRIPT.name)], cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False)
		gh_log = tmp / "gh.log"
		calls = [json.loads(line) for line in gh_log.read_text(encoding="utf-8").splitlines()] if gh_log.exists() else []
		curl_log = tmp / "curl.log"
		curl = curl_log.read_text(encoding="utf-8") if curl_log.exists() else ""
		scan_log = tmp / "scan.log"
		scans = [json.loads(line) for line in scan_log.read_text(encoding="utf-8").splitlines()] if scan_log.exists() else []
	return {"result": result, "calls": calls, "curl": curl, "scans": scans}


def _follow_lines(result: subprocess.CompletedProcess) -> list[str]:
	lines = [line for line in result.stdout.splitlines() if line.startswith("PROMOTE_CANDIDATE_FOLLOW ")]
	assert len(lines) == 1, (result.stdout, result.stderr)
	assert "synthetic-token-value" not in result.stdout + result.stderr
	return lines


def _writes(calls: list[list[str]]) -> list[list[str]]:
	return [c for c in calls if "-X" in c]


def _method(call: list[str]) -> str:
	return call[call.index("-X") + 1]


def _assert_patches_never_force(calls: list[list[str]]) -> None:
	for call in calls:
		if "-X" in call and _method(call) == "PATCH":
			assert "force=false" in call, call
			assert "force=true" not in call, call


def test_advanced_fast_forwards_with_force_false() -> None:
	result, calls, curl = _run(_routes())
	assert result.returncode == 0, result.stderr
	assert _follow_lines(result) == [f"PROMOTE_CANDIDATE_FOLLOW outcome=advanced from={OLD_SHA} to={MAIN_SHA} protected=true"]
	writes = _writes(calls)
	assert [_method(c) for c in writes] == ["PATCH"]
	assert f"sha={MAIN_SHA}" in writes[0]
	_assert_patches_never_force(calls)
	assert curl == ""


def test_current_writes_nothing() -> None:
	result, calls, _ = _run(_routes(branch=_branch(MAIN_SHA)))
	assert result.returncode == 0, result.stderr
	assert _follow_lines(result) == ["PROMOTE_CANDIDATE_FOLLOW outcome=current protected=true"]
	assert _writes(calls) == []
	# 3 reads: branch, tag ref, main ref.
	assert len(calls) == 3


def test_created_when_branch_missing() -> None:
	result, calls, _ = _run(_routes(branch=[404, {"message": "Branch not found"}]))
	assert result.returncode == 0, result.stderr
	assert _follow_lines(result) == [f"PROMOTE_CANDIDATE_FOLLOW outcome=created to={MAIN_SHA} protected=unknown"]
	writes = _writes(calls)
	assert [_method(c) for c in writes] == ["POST"]
	assert "ref=refs/heads/promote-candidate" in writes[0] and f"sha={MAIN_SHA}" in writes[0]


def test_created_branch_alerts_on_first_scheduled_run_after_midnight() -> None:
	routes = _routes(branch=[404, {"message": "Branch not found"}])
	result, calls, curl = _run(routes, event="schedule", hour="00")
	assert result.returncode == 0, result.stderr
	assert _follow_lines(result) == [f"PROMOTE_CANDIDATE_FOLLOW outcome=unprotected action=created to={MAIN_SHA} protected=unknown"]
	assert [_method(c) for c in _writes(calls)] == ["POST"]
	assert "CRITICAL" in curl and "ruleset" in curl


def test_rejected_create_is_an_error() -> None:
	routes = _routes(branch=[404, {"message": "Branch not found"}], writes={f"POST repos/{REPO}/git/refs": [422, {"message": "Reference already exists"}]})
	result, calls, _ = _run(routes)
	assert result.returncode == 1
	assert _follow_lines(result) == ["PROMOTE_CANDIDATE_FOLLOW outcome=error reason=create_failed protected=unknown"]
	assert [_method(c) for c in _writes(calls)] == ["POST"]


def test_frozen_by_fresh_annotated_tag() -> None:
	routes = _routes(tag=_annotated_tag(), tag_object=_message(f"frozen_at={NOW - 3600} cycle_run=42\n"))
	result, calls, _ = _run(routes)
	assert result.returncode == 0, result.stderr
	assert _follow_lines(result) == ["PROMOTE_CANDIDATE_FOLLOW outcome=frozen age_secs=3600 protected=true"]
	assert _writes(calls) == []
	assert len(calls) == 4


def test_unprotected_frozen_line_carries_the_age() -> None:
	routes = _routes(branch=_branch(protected=False), tag=_annotated_tag(), tag_object=_message(f"frozen_at={NOW - 3600} cycle_run=42\n"))
	result, calls, curl = _run(routes, event="schedule", hour="00")
	assert result.returncode == 0, result.stderr
	assert _follow_lines(result) == ["PROMOTE_CANDIDATE_FOLLOW outcome=unprotected action=frozen age_secs=3600 protected=false"]
	assert _writes(calls) == [] and "CRITICAL" in curl


def test_lightweight_or_unparsable_or_future_tag_counts_as_fresh() -> None:
	for routes in (
		_routes(tag=_lightweight_tag()),
		_routes(tag=_annotated_tag(), tag_object=_message("no timestamp here")),
		_routes(tag=_annotated_tag(), tag_object=_message("xfrozen_at=1 cycle_run=1")),
		_routes(tag=_annotated_tag(), tag_object=_message("frozen_at=1oops")),
		_routes(tag=_annotated_tag(), tag_object=_message(f"frozen_at={NOW + 10_000_000}")),
	):
		result, calls, _ = _run(routes)
		assert result.returncode == 0, result.stderr
		assert _follow_lines(result) == ["PROMOTE_CANDIDATE_FOLLOW outcome=frozen protected=true"]
		assert _writes(calls) == []


def test_disabled_switch_ignores_the_tag() -> None:
	routes = _routes(tag=_annotated_tag(), tag_object=_message(f"frozen_at={NOW - 60}"))
	result, calls, _ = _run(routes, PROMOTE_CYCLE_PIN_ENABLED="FALSE")
	assert result.returncode == 0, result.stderr
	assert _follow_lines(result) == [f"PROMOTE_CANDIDATE_FOLLOW outcome=unfrozen_disabled from={OLD_SHA} to={MAIN_SHA} protected=true"]
	assert [_method(c) for c in _writes(calls)] == ["PATCH"]
	# The tag object is not read and the tag is not deleted.
	assert not any(f"git/tags/{TAG_OBJ}" in c for call in calls for c in call)
	_assert_patches_never_force(calls)


def test_stale_tag_is_deleted_with_a_critical_alert() -> None:
	routes = _no_cycle(_routes(tag=_annotated_tag(), tag_object=_message(f"frozen_at={NOW - 172_801}")))
	result, calls, curl = _run(routes)
	assert result.returncode == 0, result.stderr
	assert _follow_lines(result) == [f"PROMOTE_CANDIDATE_FOLLOW outcome=stale_tag_deleted from={OLD_SHA} to={MAIN_SHA} protected=true"]
	assert "PROMOTE_CYCLE_FREEZE_AGE outcome=deleted liveness=not_found reason=cycle_not_found age_secs=172801 tracking_issue=none" in result.stdout
	assert [_method(c) for c in _writes(calls)] == ["DELETE", "PATCH"]
	assert "CRITICAL" in curl and "promote-cycle-frozen" in curl
	_assert_patches_never_force(calls)


def test_freeze_max_secs_override_and_invalid_value() -> None:
	routes = _no_cycle(_routes(tag=_annotated_tag(), tag_object=_message(f"frozen_at={NOW - 120}")))
	result, _, _ = _run(routes, PROMOTE_CYCLE_FREEZE_MAX_SECS="60")
	assert "outcome=stale_tag_deleted" in _follow_lines(result)[0]
	result, _, _ = _run(routes, PROMOTE_CYCLE_FREEZE_MAX_SECS="abc")
	assert "outcome=frozen" in _follow_lines(result)[0]
	assert "PROMOTE_CYCLE_FREEZE_MAX_SECS is not a positive integer" in result.stderr


def test_unprotected_alert_only_on_first_scheduled_run_after_midnight() -> None:
	routes = _routes(branch=_branch(protected=False))
	result, calls, curl = _run(routes, event="schedule", hour="00")
	assert result.returncode == 0, result.stderr
	assert _follow_lines(result) == [f"PROMOTE_CANDIDATE_FOLLOW outcome=unprotected action=advanced from={OLD_SHA} to={MAIN_SHA} protected=false"]
	assert "CRITICAL" in curl and "ruleset" in curl
	_assert_patches_never_force(calls)
	for event, hour in (("schedule", "01"), ("push", "00"), ("workflow_dispatch", "00")):
		result, _, curl = _run(routes, event=event, hour=hour)
		assert _follow_lines(result) == [f"PROMOTE_CANDIDATE_FOLLOW outcome=advanced from={OLD_SHA} to={MAIN_SHA} protected=false"], (event, hour)
		assert curl == "", (event, hour)
	# A protected branch never alerts.
	result, _, curl = _run(_routes(), event="schedule", hour="00")
	assert "outcome=advanced" in _follow_lines(result)[0] and curl == ""


def test_rejected_patch_is_an_error_without_further_writes() -> None:
	routes = _routes(writes={f"PATCH repos/{REPO}/git/refs/heads/promote-candidate": [422, {"message": "Update is not a fast forward"}]})
	result, calls, _ = _run(routes)
	assert result.returncode == 1
	assert _follow_lines(result) == ["PROMOTE_CANDIDATE_FOLLOW outcome=error reason=patch_rejected protected=true"]
	assert [_method(c) for c in _writes(calls)] == ["PATCH"]
	_assert_patches_never_force(calls)


def test_failed_reads_fail_closed() -> None:
	for routes, reason in (
		(_routes(tag=[401, {"message": "Bad credentials"}]), "tag_read_failed"),
		(_routes(branch=[401, {"message": "Bad credentials"}]), "branch_read_failed"),
		(_routes(tag=_annotated_tag(), tag_object=[401, {"message": "Bad credentials"}]), "tag_object_read_failed"),
		(_routes(main_sha="not-a-sha"), "main_read_invalid"),
	):
		result, calls, _ = _run(routes)
		assert result.returncode == 1, reason
		assert f"outcome=error reason={reason}" in _follow_lines(result)[0]
		assert _writes(calls) == [], reason


def test_missing_token_or_repository_is_an_error() -> None:
	result, calls, _ = _run(_routes(), GH_TOKEN="")
	assert result.returncode == 1 and "reason=gh_token_missing" in _follow_lines(result)[0]
	assert calls == []
	result, calls, _ = _run(_routes(), GITHUB_REPOSITORY="bad repo")
	assert result.returncode == 1 and "reason=invalid_repository" in _follow_lines(result)[0]
	assert calls == []


def test_script_is_executable_and_defaults_live_in_the_script() -> None:
	assert os.access(SCRIPT, os.X_OK)
	text = SCRIPT.read_text(encoding="utf-8")
	assert 'PROMOTE_CYCLE_PIN_ENABLED:-true' in text
	assert "FOLLOW_DEFAULT_FREEZE_MAX_SECS=172800" in text
	# Freeze liveness (issue #11242).
	assert "FOLLOW_DEFAULT_FREEZE_IDLE_SECS=21600" in text
	assert "FOLLOW_DEFAULT_FREEZE_HARD_MAX_SECS=345600" in text
	assert 'PROMOTE_FOLLOW_FREEZE_ALERT_FILE:-}' in text
	assert "force=true" not in text


_USES_RE = re.compile(r"^\s*uses:\s*(\S+)", re.MULTILINE)


def test_internal_wrappers_use_promote_candidate_and_nothing_else_does() -> None:
	internal = sorted(p.name for p in WORKFLOWS_DIR.glob("internal-*.yml"))
	assert internal == sorted(INTERNAL_WRAPPERS + list(INTERNAL_LOCAL_CALLERS))
	for name, expected_uses in INTERNAL_LOCAL_CALLERS.items():
		uses = _USES_RE.findall((WORKFLOWS_DIR / name).read_text(encoding="utf-8"))
		assert uses == expected_uses, (name, uses)
		assert not any(u.startswith("shubhodeep1/coding-workflows/") for u in uses), name
	for name in INTERNAL_WRAPPERS:
		uses = [u for u in _USES_RE.findall((WORKFLOWS_DIR / name).read_text(encoding="utf-8")) if u.startswith("shubhodeep1/coding-workflows/")]
		assert uses, name
		for ref in uses:
			assert ref.endswith("@promote-candidate"), (name, ref)
	others = [p for p in WORKFLOWS_DIR.glob("*.yml") if p.name not in INTERNAL_WRAPPERS] + list(TEMPLATES_DIR.glob("*.yml"))
	for path in others:
		for ref in _USES_RE.findall(path.read_text(encoding="utf-8")):
			assert not ref.endswith("@promote-candidate"), (path, ref)


def test_follower_workflow_contract() -> None:
	import yaml

	workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
	on = workflow.get("on", workflow.get(True))
	assert on["push"] == {"branches": ["main"]}
	assert on["schedule"] == [{"cron": "17 * * * *"}]
	assert "workflow_dispatch" in on
	assert workflow["permissions"] == {"contents": "write"}
	assert workflow["concurrency"] == {"group": "promote-candidate-follow-${{ github.repository }}", "cancel-in-progress": False}
	job = workflow["jobs"]["follow"]
	assert job["if"] == "github.repository == 'shubhodeep1/coding-workflows' && github.ref == 'refs/heads/main'"
	checkout, restore, follow, save = job["steps"]
	assert checkout["with"] == {"ref": "main", "fetch-depth": 1, "persist-credentials": False}
	# Crash-scan progress carried between runs through the Actions cache (issue #10753).
	assert restore["uses"] == "actions/cache/restore@v6" and save["uses"] == "actions/cache/save@v6"
	assert restore["with"]["path"] == save["with"]["path"] == "${{ runner.temp }}/promote-follow-crash"
	assert restore["with"]["key"] == save["with"]["key"]
	assert restore["with"]["restore-keys"] == "promote-follow-crash-"
	assert save["if"] == "always() && steps.follow.outputs.crash_progress == 'saved'"
	# The cache is optional: a cache-service error never skips the follower or turns a run red.
	assert restore["continue-on-error"] is True and save["continue-on-error"] is True
	assert follow["id"] == "follow"
	env = follow["env"]
	assert env["GH_TOKEN"] == "${{ secrets.GH_PAT }}"
	assert env["PROMOTE_CYCLE_PIN_ENABLED"] == "${{ vars.PROMOTE_CYCLE_PIN_ENABLED || 'true' }}"
	assert env["PROMOTE_CYCLE_FREEZE_MAX_SECS"] == "${{ vars.PROMOTE_CYCLE_FREEZE_MAX_SECS || '172800' }}"
	assert env["PROMOTE_CYCLE_INFRA_CRASH_LIMIT"] == "${{ vars.PROMOTE_CYCLE_INFRA_CRASH_LIMIT || '3' }}"
	assert env["COMPREHENSIVE_CYCLE_MARKER_TRUSTED_ASSOCIATIONS"] == "${{ vars.COMPREHENSIVE_CYCLE_MARKER_TRUSTED_ASSOCIATIONS || 'OWNER,MEMBER,COLLABORATOR' }}"
	assert env["PROMOTE_FOLLOW_CRASH_PROGRESS_FILE"] == "${{ runner.temp }}/promote-follow-crash/progress.json"
	# Freeze liveness (issue #11242): defaults match the script's, and the alert
	# record shares the cached crash-progress directory.
	assert env["PROMOTE_CYCLE_FREEZE_IDLE_SECS"] == "${{ vars.PROMOTE_CYCLE_FREEZE_IDLE_SECS || '21600' }}"
	assert env["PROMOTE_CYCLE_FREEZE_HARD_MAX_SECS"] == "${{ vars.PROMOTE_CYCLE_FREEZE_HARD_MAX_SECS || '345600' }}"
	assert env["PROMOTE_FOLLOW_FREEZE_ALERT_FILE"] == "${{ runner.temp }}/promote-follow-crash/freeze_alerts.json"
	assert follow["run"].strip() == "bash scripts/promote_candidate_follow.sh"


# --- crash-limit release during a freeze (issue #10753) ------------------------


def _iso(epoch: int) -> str:
	return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cycle_marker(candidate: str = CANDIDATE, *, pinned: str = "true") -> str:
	"""The apply-analysis marker the orchestrator posts on the tracking issue."""
	return "\n".join([
		"<!-- apply-analysis-source-doc -->",
		"apply-analysis-source-doc: analysis/workflow-optimization-2026-09-01.md",
		"apply-analysis-role: verifying",
		f"apply-analysis-smoke-sha: {candidate}",
		f"apply-analysis-promote-sha: {candidate}",
		f"apply-analysis-pinned: {pinned}",
		"",
	])


def cycle_state(crash_times: list[str], **extra) -> dict:
	state = {
		"schema_version": "orchestrate_state.v1",
		"status": "in_progress",
		"waves": [{"wave": 1, "issues": [{"id": "issue-1", "github_issue": 10, "status": "pending"}]}],
		"current_wave": 1,
		"total_waves": 1,
		"issue_number_map": {"issue-1": 10},
		"pending_issue_defs": {},
		"integration_branch": "orchestrator/project-192",
		"final_merge_pr": None,
	}
	if crash_times:
		state["promote_cycle_infra_crash"] = {"runs": [{"run_id": 900 + index, "attempt": 1, "pr": 10707, "issue": 10,
			"kind": "runner_lost", "created_at": created, "wrapper": "internal-review.yml"}
			for index, created in enumerate(crash_times)], "checked": ["800:1"], "pr_issue": {}}
	state.update(extra)
	return state


def state_comments(state: dict, login: str = LOGIN) -> list[dict]:
	"""The state as the poller writes it: V2 chunk comments by the token's login."""
	with tempfile.TemporaryDirectory() as tmp_name:
		tmp = Path(tmp_name)
		(tmp / "state.json").write_text(json.dumps(state), encoding="utf-8")
		subprocess.run(["python3", str(REPO_ROOT / "scripts" / "orchestrate_state_v2.py"), "pack", "--state-file",
			str(tmp / "state.json"), "--out-dir", str(tmp / "out"), "--no-compress"], check=True, capture_output=True,
			env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
		return [{"body": chunk.read_text(encoding="utf-8"), "author_association": "OWNER", "user": {"login": login}}
			for chunk in sorted((tmp / "out").glob("chunk-*.txt"))]


PULLS_LISTING = f"GET repos/{REPO}/pulls?state=all&sort=updated&direction=desc&per_page=100"


def crash_routes(*, state: dict, frozen_at: int = FROZEN_AT, candidate: str = CANDIDATE, main_sha: str = MAIN_SHA,
		compare: str = "ahead", comments: list[dict] | None = None, issues: list | None = None, writes: dict | None = None) -> dict:
	thread = [{"body": cycle_marker(candidate), "author_association": "OWNER", "user": {"login": LOGIN}}] + state_comments(state)
	thread += list(comments or [])
	routes = _routes(
		tag=_annotated_tag(),
		tag_object=[200, {"sha": TAG_OBJ, "message": f"frozen_at={frozen_at} cycle_run=47372862837\n",
			"object": {"sha": candidate, "type": "commit"}}],
		main_sha=main_sha,
	)
	routes.update({
		"GET user": [200, {"login": LOGIN}],
		f"GET repos/{REPO}/issues?labels=ai:comprehensive-test-pending&state=open&per_page=20": [200, issues if issues is not None else [{"number": TRACKING}]],
		f"GET repos/{REPO}/issues/{TRACKING}/comments?per_page=100": [200, thread],
		f"GET repos/{REPO}/compare/{candidate}...{main_sha}": [200, {"status": compare}],
		f"POST repos/{REPO}/issues/{TRACKING}/comments": [201, {"id": 1}],
		# Freeze liveness's second signal (issue #11242): no recent cycle PR.
		PULLS_LISTING: [200, []],
	})
	routes.update(writes or {})
	return routes


def run_crash_cycle(*, crash_times: list[str] | None = None, state: dict | None = None, frozen_at: int = FROZEN_AT,
		now: int = NOW, scan: dict | None = None, scan_rc: int = 0, **route_kwargs) -> dict:
	"""Runs the follower during a fresh freeze of one pinned cycle."""
	if state is None:
		state = cycle_state(crash_times if crash_times is not None else [_iso(frozen_at + 60 * (i + 1)) for i in range(3)])
	env = route_kwargs.pop("env", {})
	run = _run_full(crash_routes(state=state, frozen_at=frozen_at, **route_kwargs), now=now, scan=scan, scan_rc=scan_rc, **env)
	run["line"] = _follow_lines(run["result"])[0]
	run["writes"] = [_method(c) for c in _writes(run["calls"])]
	return run


def _skip_reason(run: dict) -> str:
	match = re.search(r"^PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=(\S+) source=follower", run["result"].stdout, re.MULTILINE)
	return match.group(1) if match else ""


def test_crash_limit_with_main_ahead_releases_the_pin() -> None:
	run = run_crash_cycle()
	result = run["result"]
	assert result.returncode == 0, result.stderr
	assert run["line"] == f"PROMOTE_CANDIDATE_FOLLOW outcome=crash_limit_released crashes=3 from={OLD_SHA} to={MAIN_SHA} protected=true"
	assert (f"PROMOTE_CYCLE_PIN_RELEASED reason=infra_crash_limit crashes=3 candidate={CANDIDATE} main={MAIN_SHA} "
		f"tracking_issue={TRACKING} source=follower") in result.stdout
	assert f"PROMOTE_CYCLE_INFRA_CRASH_COUNT source=follower tracking_issue={TRACKING} crashes=3 limit=3" in result.stdout
	# Same release path as the age limit, then the fast-forward in the same run.
	assert run["writes"] == ["DELETE", "POST", "PATCH"]
	writes = _writes(run["calls"])
	assert writes[0][writes[0].index("-X") + 2] == f"repos/{REPO}/git/refs/tags/promote-cycle-frozen"
	body = next(arg for arg in writes[1] if arg.startswith("body="))
	assert "<!-- promote-cycle-infra-crash-escape -->" in body and "Pin released early" in body
	assert all(f"run {run_id} attempt 1: runner_lost" in body for run_id in (900, 901, 902))
	_assert_patches_never_force(run["calls"])
	# One WARNING alert, never CRITICAL.
	assert run["curl"].count("pin released early") == 1 and "CRITICAL" not in run["curl"]
	# The scan got the poller's inputs, the follower's read cap and the ledger keys.
	(scan,) = run["scans"]
	args = scan["args"]
	assert args[0] == "infra-crash-scan"
	assert args[args.index("--since") + 1] == _iso(FROZEN_AT)
	assert args[args.index("--issues") + 1] == "10"
	assert args[args.index("--final-pr") + 1] == "0"
	assert args[args.index("--final-branch") + 1] == "orchestrator/project-192"
	assert args[args.index("--max-reads") + 1] == "30"
	assert sorted(json.loads(scan["known"])["keys"]) == ["800:1", "900:1", "901:1", "902:1"]


def test_scan_crashes_add_to_the_ledger() -> None:
	new = {"run_id": 950, "attempt": 2, "pr": 10707, "issue": 10, "kind": "memory_limit",
		"created_at": _iso(FROZEN_AT + 600), "wrapper": "internal-review.yml"}
	ignored = dict(new, run_id=951, kind="genuine")
	duplicate = {"run_id": 900, "attempt": 1, "kind": "runner_lost", "created_at": _iso(FROZEN_AT + 60)}
	run = run_crash_cycle(crash_times=[_iso(FROZEN_AT + 60), _iso(FROZEN_AT + 120)],
		scan=dict(EMPTY_SCAN, crashes=[new, ignored, duplicate], checked=["1:1"]))
	assert "outcome=ok new_crashes=1 checked=1 truncated=false" in run["result"].stdout
	assert run["line"].startswith("PROMOTE_CANDIDATE_FOLLOW outcome=crash_limit_released crashes=3 ")


def test_crash_count_below_limit_stays_frozen() -> None:
	run = run_crash_cycle(crash_times=[_iso(FROZEN_AT + 60), _iso(FROZEN_AT + 120)])
	assert run["result"].returncode == 0
	assert run["line"] == "PROMOTE_CANDIDATE_FOLLOW outcome=frozen age_secs=3600 protected=true"
	assert f"PROMOTE_CYCLE_INFRA_CRASH_COUNT source=follower tracking_issue={TRACKING} crashes=2 limit=3" in run["result"].stdout
	assert run["writes"] == [] and run["curl"] == ""
	assert not any("/compare/" in arg for call in run["calls"] for arg in call)


def test_crashes_before_the_freeze_do_not_count() -> None:
	run = run_crash_cycle(crash_times=[_iso(FROZEN_AT - 60), _iso(FROZEN_AT - 120), _iso(FROZEN_AT + 60)])
	assert "crashes=1 limit=3" in run["result"].stdout
	assert run["line"] == "PROMOTE_CANDIDATE_FOLLOW outcome=frozen age_secs=3600 protected=true"


def test_crash_limit_with_main_not_ahead_stays_frozen() -> None:
	for compare, reason in (("behind", "main_not_ahead"), ("diverged", "main_not_ahead"), ("identical", "no_newer_main")):
		run = run_crash_cycle(compare=compare)
		assert run["line"] == "PROMOTE_CANDIDATE_FOLLOW outcome=frozen age_secs=3600 protected=true", compare
		assert _skip_reason(run) == reason, compare
		assert run["writes"] == [], compare
	# main equal to the candidate needs no compare call.
	run = run_crash_cycle(candidate=MAIN_SHA)
	assert _skip_reason(run) == "no_newer_main"
	assert not any("/compare/" in arg for call in run["calls"] for arg in call)
	assert run["writes"] == []


def test_crash_limit_zero_disables_the_follower_escape() -> None:
	run = run_crash_cycle(env={"PROMOTE_CYCLE_INFRA_CRASH_LIMIT": "0"})
	assert run["line"] == "PROMOTE_CANDIDATE_FOLLOW outcome=frozen age_secs=3600 protected=true"
	assert _skip_reason(run) == "disabled"
	# Only the follower's own reads: branch, tag ref, main ref, tag object.
	assert len(run["calls"]) == 4 and run["scans"] == [] and run["writes"] == []


def test_crash_limit_parsing_matches_the_poller() -> None:
	for raw, expected in (("x", 3), ("201", 3), ("2", 2), ("0003", 3)):
		run = run_crash_cycle(crash_times=[_iso(FROZEN_AT + 60), _iso(FROZEN_AT + 120)], compare="behind",
			env={"PROMOTE_CYCLE_INFRA_CRASH_LIMIT": raw})
		assert f"crashes=2 limit={expected}" in run["result"].stdout, raw


def test_crash_check_read_failure_keeps_the_freeze() -> None:
	failure = [500, {"message": "Server Error"}]
	cases = (
		({"writes": {"GET user": failure}}, {}, "identity_unavailable"),
		({"writes": {f"GET repos/{REPO}/issues?labels=ai:comprehensive-test-pending&state=open&per_page=20": failure}}, {}, "issues_unavailable"),
		({"writes": {f"GET repos/{REPO}/issues/{TRACKING}/comments?per_page=100": failure}}, {}, "comments_unavailable"),
		({"writes": {f"GET repos/{REPO}/compare/{CANDIDATE}...{MAIN_SHA}": failure}}, {}, "compare_unavailable"),
		({}, {"scan": dict(EMPTY_SCAN, outcome="listing_unavailable")}, "scan_listing_unavailable"),
		({}, {"scan_rc": 1}, "scan_error"),
		({}, {"scan": {"outcome": "surprise"}}, "scan_error"),
	)
	for route_kwargs, run_kwargs, reason in cases:
		run = run_crash_cycle(**route_kwargs, **run_kwargs)
		assert run["result"].returncode == 0, reason
		assert run["line"] == "PROMOTE_CANDIDATE_FOLLOW outcome=frozen age_secs=3600 protected=true", reason
		assert _skip_reason(run) == reason, reason
		assert run["writes"] == [] and run["curl"] == "", reason
		# Issue #12787: only cycle_ambiguous names the matching tracking issues.
		assert "tracking_issues=" not in run["result"].stdout, reason


def test_cycle_gates_keep_the_freeze() -> None:
	escape_marker = {"body": "<!-- promote-cycle-infra-crash-escape -->\nreleased", "author_association": "OWNER", "user": {"login": LOGIN}}
	forged_cycle = {"body": cycle_marker(), "author_association": "CONTRIBUTOR", "user": {"login": "drive-by"}}
	times = [_iso(FROZEN_AT + 60 * (i + 1)) for i in range(3)]
	cases = (
		({"issues": []}, None, "cycle_not_found"),
		({"issues": [{"number": TRACKING}, {"number": 7, "pull_request": {}}]}, None, ""),
		({"comments": [forged_cycle]}, None, "cycle_not_found"),
		({"comments": [escape_marker]}, None, "already_released"),
		({}, cycle_state(times, comprehensive_promotion={"status": "promoted"}), "promotion_started"),
		({}, cycle_state(times, promote_cycle_infra_crash={"runs": [], "tripped": True}), "already_released"),
		({}, {"schema_version": "other"}, "state_unavailable"),
	)
	for route_kwargs, state, reason in cases:
		run = run_crash_cycle(state=state, **route_kwargs)
		if not reason:
			# A pull request in the label listing is skipped; the cycle still releases.
			assert run["line"].startswith("PROMOTE_CANDIDATE_FOLLOW outcome=crash_limit_released crashes=3 ")
			continue
		assert run["line"] == "PROMOTE_CANDIDATE_FOLLOW outcome=frozen age_secs=3600 protected=true", reason
		assert _skip_reason(run) == reason, reason
		assert run["writes"] == [], reason
		if reason == "cycle_not_found":
			assert "tracking_issues=" not in run["result"].stdout, reason
	# The tag's candidate must be the cycle's: another cycle's tag is never deleted.
	routes = crash_routes(state=cycle_state(times))
	routes[f"GET repos/{REPO}/git/tags/{TAG_OBJ}"][1]["object"]["sha"] = "e" * 40
	run = _run_full(routes)
	assert "reason=cycle_not_found" in run["result"].stdout and _writes(run["calls"]) == []
	# State written by another login is not read.
	routes = crash_routes(state=cycle_state(times))
	routes["GET user"] = [200, {"login": "someone-else"}]
	run = _run_full(routes)
	assert "reason=state_unavailable" in run["result"].stdout and _writes(run["calls"]) == []
	# Two pinned cycles naming the candidate are ambiguous.
	routes = crash_routes(state=cycle_state(times), issues=[{"number": TRACKING}, {"number": 193}])
	routes[f"GET repos/{REPO}/issues/193/comments?per_page=100"] = routes[f"GET repos/{REPO}/issues/{TRACKING}/comments?per_page=100"]
	run = _run_full(routes)
	assert "reason=cycle_ambiguous" in run["result"].stdout and _writes(run["calls"]) == []
	# Issue #12787: the skip line names the matching tracking issues in loop order.
	match = re.search(r"^PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=cycle_ambiguous .*$", run["result"].stdout, re.MULTILINE)
	assert match is not None
	assert match.group(0) == (f"PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=cycle_ambiguous source=follower "
		f"candidate={CANDIDATE} tracking_issues={TRACKING},193")


_STATE_STUB_EMPTY = "import sys\nsys.exit(0)\n"
_STATE_STUB_OVERSIZE = "import sys\nsys.stdout.write('x' * (8 * 1024 * 1024 + 1))\n"


def _state_skip_line(detail: str, state_bytes: str, stage: str) -> str:
	return (f"PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=state_unavailable source=follower tracking_issue={TRACKING} "
		f"candidate={CANDIDATE} detail={detail} state_bytes={state_bytes} stage={stage}")


def test_state_unavailable_skip_names_its_cause() -> None:
	# Issue #12691: the skip line says which state check failed; the freeze stays.
	times = [_iso(FROZEN_AT + 60 * (i + 1)) for i in range(3)]
	other_login = crash_routes(state=cycle_state(times))
	other_login["GET user"] = [200, {"login": "someone-else"}]
	cases = (
		(other_login, None, "extract_failed", "0"),
		(crash_routes(state=cycle_state(times)), _STATE_STUB_EMPTY, "empty", "0"),
		(crash_routes(state=cycle_state(times)), _STATE_STUB_OVERSIZE, "oversize", str(8 * 1024 * 1024 + 1)),
		(crash_routes(state={"schema_version": "other"}), None, "schema_invalid", None),
	)
	for routes, stub, detail, state_bytes in cases:
		run = _run_full(routes, extract_stub=stub)
		stdout = run["result"].stdout
		assert run["result"].returncode == 0, detail
		assert _follow_lines(run["result"])[0] == "PROMOTE_CANDIDATE_FOLLOW outcome=frozen age_secs=3600 protected=true", detail
		assert _writes(run["calls"]) == [] and run["curl"] == "", detail
		assert _skip_reason(run) == "state_unavailable", detail
		if state_bytes is None:
			assert re.search(re.escape(_state_skip_line(detail, "@", "initial")).replace("@", "[1-9][0-9]*") + "$",
				stdout, re.MULTILINE), stdout
		else:
			assert _state_skip_line(detail, state_bytes, "initial") + "\n" in stdout, stdout
		assert "stage=recheck" not in stdout, detail
		assert "PROMOTE_CYCLE_INFRA_CRASH_SCAN" not in stdout, detail


def test_state_unavailable_recheck_skip_names_its_cause() -> None:
	# Issue #12691: the pre-release re-read names its stage and cause too.
	times = [_iso(FROZEN_AT + 60 * (i + 1)) for i in range(3)]
	key = f"GET repos/{REPO}/issues/{TRACKING}/comments?per_page=100"
	routes = crash_routes(state=cycle_state(times))
	first = routes[key]
	routes[key] = [first, [200, [first[1][0]] + state_comments({"schema_version": "other"})]]
	run = _run_full(routes)
	stdout = run["result"].stdout
	assert _follow_lines(run["result"])[0] == "PROMOTE_CANDIDATE_FOLLOW outcome=frozen age_secs=3600 protected=true"
	assert "crashes=3 limit=3" in stdout
	assert _skip_reason(run) == "state_unavailable"
	assert re.search(re.escape(_state_skip_line("schema_invalid", "@", "recheck")).replace("@", "[1-9][0-9]*") + "$",
		stdout, re.MULTILINE), stdout
	assert "stage=initial" not in stdout
	assert _writes(run["calls"]) == [] and run["curl"] == ""


def test_crash_release_delete_outcomes() -> None:
	# Someone else released the tag before the release: no DELETE, no comment,
	# no alert, a plain fast-forward.
	tag_ref = f"GET repos/{REPO}/git/ref/tags/promote-cycle-frozen"
	run = run_crash_cycle(writes={tag_ref: [_annotated_tag(), [404, {"message": "Not Found"}]]})
	assert run["line"] == f"PROMOTE_CANDIDATE_FOLLOW outcome=advanced from={OLD_SHA} to={MAIN_SHA} protected=true"
	assert _skip_reason(run) == "already_released"
	assert run["writes"] == ["PATCH"] and run["curl"] == ""
	# The tag now points at another freeze: never deleted.
	other = [200, {"ref": "refs/tags/promote-cycle-frozen", "object": {"sha": "f" * 40, "type": "tag"}}]
	run = run_crash_cycle(writes={tag_ref: [_annotated_tag(), other]})
	# A changed tag is another freeze whose age was never read: no age_secs.
	assert run["line"] == "PROMOTE_CANDIDATE_FOLLOW outcome=frozen protected=true"
	assert _skip_reason(run) == "tag_changed" and run["writes"] == [] and run["curl"] == ""
	# A 422 right after the tag was read (a retried DELETE whose first attempt
	# succeeded) still leaves the release trace.
	run = run_crash_cycle(writes={f"DELETE repos/{REPO}/git/refs/tags/promote-cycle-frozen": [422, {"message": "Reference does not exist"}]})
	assert run["line"].startswith("PROMOTE_CANDIDATE_FOLLOW outcome=crash_limit_released crashes=3 ")
	assert run["writes"] == ["DELETE", "POST", "PATCH"] and run["curl"].count("pin released early") == 1
	# Any other DELETE failure keeps the freeze; the next run retries.
	run = run_crash_cycle(writes={f"DELETE repos/{REPO}/git/refs/tags/promote-cycle-frozen": [500, {"message": "Server Error"}]})
	assert run["result"].returncode == 0
	assert run["line"] == "PROMOTE_CANDIDATE_FOLLOW outcome=frozen age_secs=3600 protected=true"
	assert _skip_reason(run) == "delete_failed" and run["writes"] == ["DELETE"]
	# A failed comment post does not stop the release.
	run = run_crash_cycle(writes={f"POST repos/{REPO}/issues/{TRACKING}/comments": [500, {"message": "Server Error"}]})
	assert run["line"].startswith("PROMOTE_CANDIDATE_FOLLOW outcome=crash_limit_released crashes=3 ")
	assert run["writes"] == ["DELETE", "POST", "PATCH"]


def test_crash_release_on_unprotected_branch_keeps_the_action() -> None:
	routes = crash_routes(state=cycle_state([_iso(FROZEN_AT + 60 * (i + 1)) for i in range(3)]))
	routes[f"GET repos/{REPO}/branches/promote-candidate"] = _branch(protected=False)
	run = _run_full(routes, event="schedule", hour="00")
	assert _follow_lines(run["result"]) == [f"PROMOTE_CANDIDATE_FOLLOW outcome=unprotected action=crash_limit_released crashes=3 from={OLD_SHA} to={MAIN_SHA} protected=false"]


def test_crash_check_skips_lightweight_and_stale_tags() -> None:
	# A lightweight tag has no frozen_at: the freeze stays, no cycle reads.
	run = _run_full(_routes(tag=_lightweight_tag()))
	assert "PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=frozen_at_unknown source=follower" in run["result"].stdout
	assert len(run["calls"]) == 3
	# A stale tag takes the age path; the crash check never runs.
	run = run_crash_cycle(frozen_at=NOW - 172_801)
	assert run["line"].startswith("PROMOTE_CANDIDATE_FOLLOW outcome=stale_tag_deleted ")
	assert run["scans"] == [] and run["writes"] == ["DELETE", "PATCH"]


def test_follower_crash_scan_cap_is_within_the_helper_limit() -> None:
	text = SCRIPT.read_text(encoding="utf-8")
	assert "FOLLOW_DEFAULT_INFRA_CRASH_LIMIT=3" in text
	assert 'PROMOTE_CYCLE_INFRA_CRASH_LIMIT:-${FOLLOW_DEFAULT_INFRA_CRASH_LIMIT}' in text
	match = re.search(r"^FOLLOW_CRASH_SCAN_MAX_READS=([0-9]+)$", text, re.MULTILINE)
	assert match and 5 < int(match.group(1)) <= 50


def test_release_rechecks_the_cycle_before_the_delete() -> None:
	# The frozen poller may start the promotion (or post the marker) while the
	# follower scans: the re-read right before the DELETE keeps the freeze.
	times = [_iso(FROZEN_AT + 60 * (i + 1)) for i in range(3)]
	key = f"GET repos/{REPO}/issues/{TRACKING}/comments?per_page=100"
	escape_marker = {"body": "<!-- promote-cycle-infra-crash-escape -->\nreleased", "author_association": "OWNER", "user": {"login": LOGIN}}
	for later, reason in (
		(lambda first: [first[1][0]] + state_comments(cycle_state(times, comprehensive_promotion={"status": "dispatched"})), "promotion_started"),
		(lambda first: first[1] + [escape_marker], "already_released"),
		(lambda first: None, "comments_unavailable"),
	):
		routes = crash_routes(state=cycle_state(times))
		first = routes[key]
		second = later(first)
		routes[key] = [first, [200, second] if second is not None else [500, {"message": "Server Error"}]]
		run = _run_full(routes)
		line = _follow_lines(run["result"])[0]
		assert line == "PROMOTE_CANDIDATE_FOLLOW outcome=frozen age_secs=3600 protected=true", reason
		assert f"reason={reason} source=follower" in run["result"].stdout, reason
		assert "crashes=3 limit=3" in run["result"].stdout, reason
		assert _writes(run["calls"]) == [] and run["curl"] == "", reason


def test_progress_carries_crashes_between_runs() -> None:
	# A candidate older than #10713 has no ledger in its state: the follower's
	# own progress (Actions cache) makes the count grow across hourly runs.
	def crash(run_id: int, minutes: int) -> dict:
		return {"run_id": run_id, "attempt": 1, "pr": 10707, "issue": 10, "kind": "runner_lost",
			"created_at": _iso(FROZEN_AT + 60 * minutes), "wrapper": "internal-review.yml"}

	with tempfile.TemporaryDirectory() as tmp_name:
		progress = Path(tmp_name) / "cache" / "progress.json"
		output = Path(tmp_name) / "github_output"
		output.write_text("", encoding="utf-8")
		env = {"PROMOTE_FOLLOW_CRASH_PROGRESS_FILE": str(progress), "GITHUB_OUTPUT": str(output)}
		first = run_crash_cycle(crash_times=[], env=env,
			scan=dict(EMPTY_SCAN, crashes=[crash(950, 1), crash(951, 2)], checked=["1:1"], pr_issue={"10707": 10}))
		assert first["line"] == "PROMOTE_CANDIDATE_FOLLOW outcome=frozen age_secs=3600 protected=true"
		assert "crashes=2 limit=3" in first["result"].stdout
		assert json.loads(first["scans"][0]["known"])["keys"] == []
		saved = json.loads(progress.read_text(encoding="utf-8"))
		assert saved["tag_object"] == TAG_OBJ and saved["candidate"] == CANDIDATE and saved["tracking_issue"] == TRACKING
		assert [run["run_id"] for run in saved["runs"]] == [950, 951] and saved["checked"] == ["1:1"]
		assert "crash_progress=saved" in output.read_text(encoding="utf-8")
		second = run_crash_cycle(crash_times=[], env=env, scan=dict(EMPTY_SCAN, crashes=[crash(952, 3)]))
		known = json.loads(second["scans"][0]["known"])
		assert known["keys"] == ["1:1", "950:1", "951:1"] and known["pr_issue"] == {"10707": 10}
		assert second["line"].startswith("PROMOTE_CANDIDATE_FOLLOW outcome=crash_limit_released crashes=3 ")
		# Another freeze (different frozen_at) does not reuse the progress.
		third = run_crash_cycle(crash_times=[], frozen_at=FROZEN_AT + 10, env=env)
		assert json.loads(third["scans"][0]["known"])["keys"] == []
		assert "crashes=0 limit=3" in third["result"].stdout
	# Without the progress file nothing is written and no output is set.
	run = run_crash_cycle(crash_times=[])
	assert "crashes=0 limit=3" in run["result"].stdout


def test_more_than_five_labelled_issues_reports_truncation() -> None:
	issues = [{"number": number} for number in range(300, 306)]
	routes = crash_routes(state=cycle_state([]), issues=issues)
	for number in range(300, 306):
		routes[f"GET repos/{REPO}/issues/{number}/comments?per_page=100"] = [200, []]
	run = _run_full(routes)
	assert "PROMOTE_CYCLE_PIN_RELEASE_SKIPPED reason=issues_truncated source=follower" in run["result"].stdout
	assert "labelled_issues=6" in run["result"].stdout
	assert _writes(run["calls"]) == []


# --- freeze liveness past PROMOTE_CYCLE_FREEZE_MAX_SECS (issue #11242) ---------

OLD_FREEZE = NOW - 172_801
STALE_FREEZE_LINE = f"PROMOTE_CANDIDATE_FOLLOW outcome=stale_tag_deleted from={OLD_SHA} to={MAIN_SHA} protected=true"


def _progress_comment(epoch: int, login: str = LOGIN) -> dict:
	"""A comment on the tracking issue at <epoch> (the poller's state chains)."""
	return {"body": "state update", "author_association": "OWNER", "user": {"login": login},
		"created_at": _iso(epoch), "updated_at": _iso(epoch)}


def _freeze_age_line(run: dict) -> str:
	lines = [line for line in run["result"].stdout.splitlines() if line.startswith("PROMOTE_CYCLE_FREEZE_AGE ")]
	assert len(lines) == 1, run["result"].stdout
	return lines[0]


def _count_calls(run: dict, needle: str) -> int:
	return sum(1 for call in run["calls"] if needle in call)


def test_old_freeze_with_live_cycle_is_extended() -> None:
	run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=[_progress_comment(NOW - 3600)])
	assert run["result"].returncode == 0, run["result"].stderr
	assert run["line"] == f"PROMOTE_CANDIDATE_FOLLOW outcome=frozen_extended age_secs=172801 tracking_issue={TRACKING} protected=true"
	assert _freeze_age_line(run) == (f"PROMOTE_CYCLE_FREEZE_AGE outcome=extended liveness=alive reason=none age_secs=172801 "
		f"tracking_issue={TRACKING} last_progress_age_secs=3600")
	# The branch stays on the candidate: no DELETE, no PATCH.
	assert run["writes"] == []
	# The crash check still runs, on the same cycle lookup (each read made once).
	assert len(run["scans"]) == 1
	assert _count_calls(run, "user") == 1
	assert _count_calls(run, f"repos/{REPO}/issues/{TRACKING}/comments?per_page=100") == 1
	assert "still progressing" in run["curl"] and "CRITICAL" not in run["curl"]
	# A cycle that also reached the crash limit is still released early.
	run = run_crash_cycle(frozen_at=OLD_FREEZE, comments=[_progress_comment(NOW - 3600)])
	assert run["line"].startswith("PROMOTE_CANDIDATE_FOLLOW outcome=crash_limit_released crashes=3 ")
	assert run["writes"] == ["DELETE", "POST", "PATCH"]


def test_old_freeze_without_open_cycle_is_deleted() -> None:
	run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, issues=[])
	assert run["line"] == STALE_FREEZE_LINE
	assert run["writes"] == ["DELETE", "PATCH"]
	assert "outcome=deleted liveness=not_found reason=cycle_not_found age_secs=172801 tracking_issue=none" in _freeze_age_line(run)
	assert "CRITICAL" in run["curl"] and "cycle_not_found" in run["curl"]
	assert run["scans"] == []
	# A thread whose pin was already released by the crash escape counts as gone.
	escape_marker = {"body": "<!-- promote-cycle-infra-crash-escape -->\nreleased", "author_association": "OWNER",
		"user": {"login": LOGIN}, "created_at": _iso(NOW - 60)}
	run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=[escape_marker])
	assert run["line"] == STALE_FREEZE_LINE
	assert "reason=already_released" in _freeze_age_line(run)


def test_old_freeze_with_idle_cycle_is_deleted() -> None:
	run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=[_progress_comment(NOW - 21_601)])
	assert run["line"] == STALE_FREEZE_LINE
	assert run["writes"] == ["DELETE", "PATCH"]
	assert _freeze_age_line(run) == (f"PROMOTE_CYCLE_FREEZE_AGE outcome=deleted liveness=idle reason=cycle_idle age_secs=172801 "
		f"tracking_issue={TRACKING} last_progress_age_secs=21601")
	assert f"tracking issue {TRACKING}" in run["curl"]
	# A fresh comment by another login is not progress.
	run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=[_progress_comment(NOW - 60, login="drive-by")])
	assert run["line"] == STALE_FREEZE_LINE
	assert "reason=cycle_idle" in _freeze_age_line(run)


def test_hard_ceiling_deletes_a_live_cycle_freeze() -> None:
	run = run_crash_cycle(crash_times=[], frozen_at=NOW - 345_601, comments=[_progress_comment(NOW - 60)])
	assert run["line"] == STALE_FREEZE_LINE
	assert run["writes"] == ["DELETE", "PATCH"]
	assert _freeze_age_line(run) == ("PROMOTE_CYCLE_FREEZE_AGE outcome=deleted liveness=unchecked reason=hard_ceiling "
		"age_secs=345601 tracking_issue=none last_progress_age_secs=unknown")
	# No cycle reads past the ceiling: branch, tag ref, main ref, tag object, DELETE, PATCH.
	assert _count_calls(run, "user") == 0 and len(run["calls"]) == 6
	assert "CRITICAL" in run["curl"] and "hard_ceiling" in run["curl"]
	_assert_patches_never_force(run["calls"])


def test_old_freeze_liveness_read_failure_keeps_the_freeze() -> None:
	failure = [500, {"message": "Server Error"}]
	for key, reason in (
		("GET user", "identity_unavailable"),
		(f"GET repos/{REPO}/issues?labels=ai:comprehensive-test-pending&state=open&per_page=20", "issues_unavailable"),
		(f"GET repos/{REPO}/issues/{TRACKING}/comments?per_page=100", "comments_unavailable"),
	):
		run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, writes={key: failure})
		assert run["result"].returncode == 0, reason
		assert run["line"] == f"PROMOTE_CANDIDATE_FOLLOW outcome=frozen_extended age_secs=172801 tracking_issue=none reason={reason} protected=true", reason
		assert f"outcome=extended liveness=unknown reason={reason} " in _freeze_age_line(run), reason
		assert run["writes"] == [], reason
		assert "could not be checked" in run["curl"], reason
		# The crash check reports the same cached failure without reading again.
		assert _skip_reason(run) == reason, reason
		assert _count_calls(run, key.split(" ", 1)[1]) == 1, reason


def test_freeze_extension_alerts_once_per_tag() -> None:
	live = [_progress_comment(NOW - 600)]
	with tempfile.TemporaryDirectory() as tmp_name:
		alert_file = Path(tmp_name) / "cache" / "freeze_alerts.json"
		alert_file.parent.mkdir()
		output = Path(tmp_name) / "github_output"
		output.write_text("", encoding="utf-8")
		env = {"PROMOTE_FOLLOW_FREEZE_ALERT_FILE": str(alert_file), "GITHUB_OUTPUT": str(output)}
		first = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=live, env=env)
		assert first["line"].startswith("PROMOTE_CANDIDATE_FOLLOW outcome=frozen_extended ")
		assert first["curl"].count("still progressing") == 1 and "WARNING" in first["curl"]
		saved = json.loads(alert_file.read_text(encoding="utf-8"))
		assert saved == {"schema_version": "promote_follow_freeze_alerts.v1", "tag_object": TAG_OBJ, "extended": True, "ceiling": False}
		assert "crash_progress=saved" in output.read_text(encoding="utf-8")
		# The next hourly run sends nothing.
		second = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE - 3600, comments=live, env=env)
		assert second["line"].startswith("PROMOTE_CANDIDATE_FOLLOW outcome=frozen_extended ")
		assert second["curl"] == ""
		# Within PROMOTE_CYCLE_FREEZE_IDLE_SECS of the hard ceiling: one CRITICAL alert naming the issue.
		near = NOW - (345_600 - 21_600 + 100)
		third = run_crash_cycle(crash_times=[], frozen_at=near, comments=live, env=env)
		assert third["line"].startswith("PROMOTE_CANDIDATE_FOLLOW outcome=frozen_extended ")
		assert third["curl"].count("CRITICAL") == 1 and f"#{TRACKING}" in third["curl"]
		assert "still progressing" not in third["curl"]
		assert json.loads(alert_file.read_text(encoding="utf-8"))["ceiling"] is True
		fourth = run_crash_cycle(crash_times=[], frozen_at=near - 3600, comments=live, env=env)
		assert fourth["curl"] == ""
		# Another tag object starts over.
		alert_file.write_text(json.dumps(dict(saved, tag_object="f" * 40)), encoding="utf-8")
		fifth = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=live, env=env)
		assert fifth["curl"].count("still progressing") == 1
	# Without an alert file the alert goes out only in the first hour past the limit.
	run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=live)
	assert run["curl"].count("still progressing") == 1
	run = run_crash_cycle(crash_times=[], frozen_at=NOW - 172_800 - 3_700, comments=live)
	assert run["line"].startswith("PROMOTE_CANDIDATE_FOLLOW outcome=frozen_extended ") and run["curl"] == ""


def test_freeze_liveness_variables_fall_back_to_defaults() -> None:
	live = [_progress_comment(NOW - 3600)]
	# A zero or non-integer idle window uses 21600: a comment 1 h old is progress.
	for raw in ("abc", "0"):
		run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=live, env={"PROMOTE_CYCLE_FREEZE_IDLE_SECS": raw})
		assert run["line"].startswith("PROMOTE_CANDIDATE_FOLLOW outcome=frozen_extended "), raw
		assert "PROMOTE_CYCLE_FREEZE_IDLE_SECS is not a positive integer; using 21600" in run["result"].stderr, raw
	# A zero or non-integer ceiling uses 345600.
	for raw in ("abc", "0"):
		run = run_crash_cycle(crash_times=[], frozen_at=NOW - 200_000, comments=live, env={"PROMOTE_CYCLE_FREEZE_HARD_MAX_SECS": raw})
		assert run["line"].startswith("PROMOTE_CANDIDATE_FOLLOW outcome=frozen_extended "), raw
		assert "PROMOTE_CYCLE_FREEZE_HARD_MAX_SECS is not a positive integer; using 345600" in run["result"].stderr, raw
		run = run_crash_cycle(crash_times=[], frozen_at=NOW - 345_601, comments=live, env={"PROMOTE_CYCLE_FREEZE_HARD_MAX_SECS": raw})
		assert run["line"] == STALE_FREEZE_LINE, raw
	# A ceiling not above PROMOTE_CYCLE_FREEZE_MAX_SECS restores delete-at-MAX (rollback).
	run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=live, env={"PROMOTE_CYCLE_FREEZE_HARD_MAX_SECS": "172800"})
	assert "PROMOTE_CYCLE_FREEZE_HARD_MAX_SECS is not above PROMOTE_CYCLE_FREEZE_MAX_SECS" in run["result"].stderr
	assert run["line"] == STALE_FREEZE_LINE
	assert "reason=hard_ceiling" in _freeze_age_line(run) and _count_calls(run, "user") == 0


def test_signed_progress_comment_keeps_the_freeze() -> None:
	"""A poller state comment signed through the job token (AI_COMMENT_SIGNING_SECRET)
	reads as github-actions[bot] in the follower, which has no secret: its
	`as=<login>` signature line still counts as progress (issue #11242)."""
	sig = f"\n<!-- ai-comment-sig:v1 repo={REPO} issue={TRACKING} as={LOGIN} type=User uid=1 sig={'a' * 64} -->"
	signed = dict(_progress_comment(NOW - 600, login="github-actions[bot]"), body="state update" + sig)
	run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=[signed])
	assert run["line"] == f"PROMOTE_CANDIDATE_FOLLOW outcome=frozen_extended age_secs=172801 tracking_issue={TRACKING} protected=true"
	assert "liveness=alive" in _freeze_age_line(run) and run["writes"] == []
	# An unsigned bot comment, one signed for another login, issue or repo, or a
	# signature line quoted above other text, is not progress.
	for body in ("state update", "state update" + sig.replace(f"as={LOGIN} ", "as=someone-else "),
			"state update" + sig.replace(f"issue={TRACKING} ", f"issue={TRACKING + 1} "),
			"state update" + sig.replace(f"repo={REPO} ", "repo=other/repo "),
			"quoted:" + sig + "\nreply text"):
		other = dict(signed, body=body)
		run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=[other])
		assert run["line"] == STALE_FREEZE_LINE, body
		assert "reason=cycle_idle" in _freeze_age_line(run), body


def test_old_freeze_delete_rereads_the_tag() -> None:
	tag_ref = f"GET repos/{REPO}/git/ref/tags/promote-cycle-frozen"
	idle = [_progress_comment(NOW - 21_601)]
	# Released by someone else during the liveness reads: no DELETE, no alert, follow main.
	run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=idle,
		writes={tag_ref: [_annotated_tag(), [404, {"message": "Not Found"}]]})
	assert run["result"].returncode == 0, run["result"].stderr
	assert run["line"] == f"PROMOTE_CANDIDATE_FOLLOW outcome=advanced from={OLD_SHA} to={MAIN_SHA} protected=true"
	assert "outcome=skipped liveness=idle reason=tag_gone " in _freeze_age_line(run)
	assert run["writes"] == ["PATCH"] and run["curl"] == ""
	# Now another freeze, or an unreadable ref: never deleted, the branch stays.
	other = [200, {"ref": "refs/tags/promote-cycle-frozen", "object": {"sha": "f" * 40, "type": "tag"}}]
	# A changed tag is another freeze whose age was never read: no age_secs.
	for second, reason, age in ((other, "tag_changed", ""), ([500, {"message": "Server Error"}], "tag_unavailable", " age_secs=172801")):
		run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=idle, writes={tag_ref: [_annotated_tag(), second]})
		assert run["result"].returncode == 0, reason
		assert run["line"] == f"PROMOTE_CANDIDATE_FOLLOW outcome=frozen{age} protected=true", reason
		assert f"outcome=skipped liveness=idle reason={reason} " in _freeze_age_line(run), reason
		assert run["writes"] == [] and run["curl"] == "", reason


def _cycle_pr(epoch: int, *, base: str = "orchestrator/project-192", head: str = "ai/issue-10", repo: str = REPO) -> dict:
	"""A pulls-listing entry: a wave PR into the cycle's integration branch by default."""
	return {"number": 10707, "updated_at": _iso(epoch), "base": {"ref": base},
		"head": {"ref": head, "repo": {"full_name": repo}}}


def test_quiet_tracking_issue_with_recent_cycle_pr_keeps_the_freeze() -> None:
	"""The poller skips unchanged-state writes, so a cycle in a long review-fix
	round can leave its tracking issue quiet: a recent wave or final PR update
	still counts as progress (issue #11242)."""
	idle = [_progress_comment(NOW - 21_601)]
	for pr in (_cycle_pr(NOW - 600), _cycle_pr(NOW - 600, base="main", head="orchestrator/project-192")):
		run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=idle, writes={PULLS_LISTING: [200, [pr]]})
		assert run["result"].returncode == 0, run["result"].stderr
		assert run["line"] == f"PROMOTE_CANDIDATE_FOLLOW outcome=frozen_extended age_secs=172801 tracking_issue={TRACKING} protected=true"
		assert _freeze_age_line(run) == (f"PROMOTE_CYCLE_FREEZE_AGE outcome=extended liveness=alive reason=none age_secs=172801 "
			f"tracking_issue={TRACKING} last_progress_age_secs=600")
		assert run["writes"] == [] and _count_calls(run, PULLS_LISTING.split(" ", 1)[1]) == 1
	# An old cycle PR, a PR into another branch, or one from a fork is not progress.
	for pr in (_cycle_pr(NOW - 21_700), _cycle_pr(NOW - 600, base="main", head="ai/other"),
			_cycle_pr(NOW - 600, repo="someone/fork")):
		run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=idle, writes={PULLS_LISTING: [200, [pr]]})
		assert run["line"] == STALE_FREEZE_LINE, pr
		assert "liveness=idle reason=cycle_idle" in _freeze_age_line(run), pr
	# A recent pipeline comment decides without the pulls listing.
	run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=[_progress_comment(NOW - 60)])
	assert _count_calls(run, PULLS_LISTING.split(" ", 1)[1]) == 0


def test_quiet_tracking_issue_pull_read_failure_keeps_the_freeze() -> None:
	idle = [_progress_comment(NOW - 21_601)]
	others = [_cycle_pr(NOW - 60, base="main", head=f"ai/other-{i}") for i in range(100)]
	for answer, reason in (([500, {"message": "Server Error"}], "pulls_unavailable"),
			([200, {"message": "not a list"}], "pulls_unavailable"), ([200, others], "pulls_truncated")):
		run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=idle, writes={PULLS_LISTING: answer})
		assert run["result"].returncode == 0, reason
		assert run["line"] == (f"PROMOTE_CANDIDATE_FOLLOW outcome=frozen_extended age_secs=172801 tracking_issue={TRACKING} "
			f"reason={reason} protected=true"), reason
		assert f"outcome=extended liveness=unknown reason={reason} " in _freeze_age_line(run), reason
		assert run["writes"] == [], reason


def test_unreadable_comment_keeps_the_freeze() -> None:
	"""A comments file the progress filter cannot read fails closed, never idle."""
	broken = {"body": "state update", "author_association": "OWNER", "user": "not-an-object", "created_at": _iso(NOW - 60)}
	run = run_crash_cycle(crash_times=[], frozen_at=OLD_FREEZE, comments=[broken])
	assert run["result"].returncode == 0, run["result"].stderr
	assert f"outcome=extended liveness=unknown reason=comments_unavailable age_secs=172801 tracking_issue={TRACKING} " in _freeze_age_line(run)
	assert run["line"].startswith("PROMOTE_CANDIDATE_FOLLOW outcome=frozen_extended ")
	assert run["writes"] == []


def test_quiet_cycle_without_usable_integration_branch_keeps_the_freeze() -> None:
	"""A valid state whose integration_branch is missing, empty, invalid or
	`main` cannot be checked for PR progress: the freeze is kept, never deleted
	as idle (issue #11242)."""
	idle = [_progress_comment(NOW - 21_601)]
	for branch in (None, "", "bad branch!", "main", 123, True):
		state = cycle_state([])
		if branch is None:
			del state["integration_branch"]
		else:
			state["integration_branch"] = branch
		run = run_crash_cycle(state=state, frozen_at=OLD_FREEZE, comments=idle)
		assert run["result"].returncode == 0, run["result"].stderr
		assert run["line"] == (f"PROMOTE_CANDIDATE_FOLLOW outcome=frozen_extended age_secs=172801 tracking_issue={TRACKING} "
			"reason=integration_branch_unavailable protected=true"), branch
		assert (f"outcome=extended liveness=unknown reason=integration_branch_unavailable age_secs=172801 "
			f"tracking_issue={TRACKING} ") in _freeze_age_line(run), branch
		assert run["writes"] == [] and _count_calls(run, PULLS_LISTING.split(" ", 1)[1]) == 0, branch
