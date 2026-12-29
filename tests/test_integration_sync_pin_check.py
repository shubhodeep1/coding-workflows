#!/usr/bin/env python3
"""Stale coding-workflows pin on an orchestrator project branch (issue #11774).

A consumer that moves its wrappers to a new @stable release changes only the
default branch; open orchestrator/project-* branches kept the old pin until
the throttled routine sync caught up, so a review of a PR into such a branch
ran the old release (tele-funtoken-msg-scoring PR #6926). These tests run the
real _integration_sync_pin_check / _integration_sync_throttle_reason /
sync_default_into_integration_branch from scripts/orchestrate_poll_process.sh
against a scratch bare "origin" repository (no network) with stubbed GitHub
helpers.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agents_doc import documents_section, fragment_or_agents_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
POLLER_SCRIPT = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"
POLL_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "orchestrate_poll.yml"
README_PATH = REPO_ROOT / "README.md"
AGENTS_FRAGMENT = REPO_ROOT / "agents.d" / "11774-integration-sync-stale-pin.md"

OLD_PIN = "c4f990474623" + "0" * 28
NEW_PIN = "194b6045" + "1" * 32
MERGES_CALL = 'gh api "repos/${GITHUB_REPOSITORY}/merges"'

PIN_LINE_RE = re.compile(
	r"^INTEGRATION_SYNC_PIN tracking_issue=(?P<issue>[0-9?]+) branch=(?P<branch>\S+) "
	r"old_pin=(?P<old>[0-9a-f]{12}|multi|none|unknown) new_pin=(?P<new>[0-9a-f]{12}|unknown) "
	r"outcome=(?P<outcome>stale|equal|skip|synced) reason=(?P<reason>[a-z_]+)$"
)


def _poller_text() -> str:
	return POLLER_SCRIPT.read_text(encoding="utf-8")


def _pin_function(name: str) -> str:
	match = re.search(rf"^{re.escape(name)}\(\) \{{\n.*?^\}}\n", _poller_text(), re.S | re.M)
	assert match, name
	return match.group(0)


def _jq_field_text() -> str:
	match = re.search(r"^_jq_field\(\)\n\{\n.*?^\}\n", _poller_text(), re.S | re.M)
	assert match
	return match.group(0)


def _git_env(home: Path) -> dict:
	"""A git environment bound to cwd only (agents.md: test-suite git isolation)."""
	env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
	env.update({
		"HOME": str(home),
		"GIT_CONFIG_GLOBAL": os.devnull,
		"GIT_CONFIG_NOSYSTEM": "1",
		"GIT_AUTHOR_NAME": "test",
		"GIT_AUTHOR_EMAIL": "test@example.invalid",
		"GIT_COMMITTER_NAME": "test",
		"GIT_COMMITTER_EMAIL": "test@example.invalid",
		"GIT_TERMINAL_PROMPT": "0",
		"PYTHONDONTWRITEBYTECODE": "1",
	})
	return env


def _wrapper(pin: str, workflow: str = "review_autofix.yml") -> str:
	return (
		"name: AI Review\non: [pull_request]\njobs:\n  review:\n"
		f"    uses: shubhodeep1/coding-workflows/.github/workflows/{workflow}@{pin}\n"
	)


def _iso_ago(seconds: int) -> str:
	return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _state(**extra) -> dict:
	state = {
		"status": "in_progress",
		"integration_sync_status": "clean",
		"sync": {"status": "active", "last_default_sync_at": _iso_ago(600)},
	}
	sync_extra = extra.pop("sync", None)
	if sync_extra:
		state["sync"].update(sync_extra)
	state.update(extra)
	return state


class _Origin:
	"""A bare origin with main and project branches, plus a poller clone."""

	def __init__(self, tmp: Path, default_files: dict[str, str], branches: dict[str, dict[str, str]]):
		self.tmp = tmp
		self.env = _git_env(tmp)
		self.origin = tmp / "origin.git"
		self.seed = tmp / "seed"
		self.poller = tmp / "poller"
		self._git(tmp, "init", "--bare", "-q", "-b", "main", str(self.origin))
		self._git(tmp, "init", "-q", "-b", "main", str(self.seed))
		self._write(default_files)
		self._git(self.seed, "add", "-A")
		self._git(self.seed, "commit", "-q", "-m", "main")
		self._git(self.seed, "remote", "add", "origin", str(self.origin))
		self._git(self.seed, "push", "-q", "origin", "main")
		for name, files in branches.items():
			self._git(self.seed, "checkout", "-q", "-b", name, "main")
			self._write(files)
			self._git(self.seed, "add", "-A")
			self._git(self.seed, "commit", "-q", "-m", name)
			self._git(self.seed, "push", "-q", "origin", name)
			self._git(self.seed, "checkout", "-q", "main")
		self._git(tmp, "clone", "-q", "--single-branch", "-b", "main", str(self.origin), str(self.poller))

	def _write(self, files: dict[str, str]) -> None:
		for rel, text in files.items():
			path = self.seed / rel
			path.parent.mkdir(parents=True, exist_ok=True)
			path.write_text(text, encoding="utf-8")

	def _git(self, cwd: Path, *args: str) -> None:
		subprocess.run(["git", *args], cwd=cwd, env=self.env, check=True, capture_output=True, text=True, timeout=60)


def _require_tools() -> None:
	for tool in ("git", "jq", "bash"):
		if shutil.which(tool) is None:
			raise unittest.SkipTest(f"{tool} not available in test environment")


def _run(
	origin: _Origin,
	state: dict,
	*,
	branch: str = "orchestrator/project-1",
	labels: str = "[]",
	repo: str = "o/r",
	switch: str | None = None,
	body: list[str],
) -> dict:
	state_file = origin.tmp / "state.json"
	state_file.write_text(json.dumps(state), encoding="utf-8")
	calls = origin.tmp / "calls.log"
	calls.write_text("", encoding="utf-8")
	lines = [
		"set -euo pipefail",
		f"cd {shlex.quote(str(origin.poller))}",
		f"CALLS={shlex.quote(str(calls))}",
		f"STATE_FILE={shlex.quote(str(state_file))}",
		"TRACKING_NUM=6797",
		f"GITHUB_REPOSITORY={shlex.quote(repo)}",
		f"TRACKING_LABELS={shlex.quote(labels)}",
		f"BRANCH={shlex.quote(branch)}",
		f"INTEGRATION_SYNC_PIN_CHECK_ENABLED={shlex.quote(switch)}" if switch is not None else "unset INTEGRATION_SYNC_PIN_CHECK_ENABLED",
		'git() { if [ "${1:-}" = fetch ]; then echo "fetch ${*: -1}" >> "${CALLS}"; fi; command git "$@"; }',
		'_INTEGRATION_SYNC_DEFAULT_PIN_BRANCH=""',
		'_INTEGRATION_SYNC_DEFAULT_PIN_STATE=""',
		'_INTEGRATION_SYNC_DEFAULT_PIN_VALUE=""',
		'INTEGRATION_SYNC_PIN_DECISION=""',
		'INTEGRATION_SYNC_PIN_TARGET=""',
		'_fetch_pr_json() { echo "fetch_pr $1" >> "${CALLS}"; echo "{}"; }',
		_jq_field_text(),
		_pin_function("_integration_sync_ref_pins"),
		_pin_function("_integration_sync_default_pin"),
		_pin_function("_integration_sync_pin_check"),
		_pin_function("_integration_sync_throttle_reason"),
		*body,
	]
	harness = origin.tmp / "harness.sh"
	harness.write_text("\n".join(lines) + "\n", encoding="utf-8")
	result = subprocess.run(["bash", str(harness)], cwd=origin.tmp, env=origin.env, capture_output=True, text=True, timeout=120)
	return {
		"rc": result.returncode,
		"stdout": result.stdout,
		"stderr": result.stderr,
		"pin_lines": [line for line in result.stdout.splitlines() if line.startswith("INTEGRATION_SYNC_PIN ")],
		"calls": calls.read_text(encoding="utf-8").splitlines(),
		"state": json.loads(state_file.read_text(encoding="utf-8")),
	}


CHECK_BODY = [
	'_integration_sync_pin_check "${BRANCH}" main',
	'echo "DECISION=${INTEGRATION_SYNC_PIN_DECISION} TARGET=${INTEGRATION_SYNC_PIN_TARGET}"',
	'rc=0; reason="$(_integration_sync_throttle_reason "")" || rc=$?',
	'echo "THROTTLE reason=${reason} rc=${rc}"',
]


def _pin(run: dict) -> dict:
	assert run["rc"] == 0, run["stderr"]
	assert len(run["pin_lines"]) == 1, run["stdout"]
	match = PIN_LINE_RE.match(run["pin_lines"][0])
	assert match, run["pin_lines"][0]
	return match.groupdict()


def _origin(tmp: Path, *, default_files: dict[str, str] | None = None, project_files: dict[str, str] | None = None) -> _Origin:
	return _Origin(
		tmp,
		default_files if default_files is not None else {".github/workflows/ai-review.yml": _wrapper(NEW_PIN), "README.md": "x\n"},
		{
			"orchestrator/project-1": project_files if project_files is not None else {".github/workflows/ai-review.yml": _wrapper(OLD_PIN)},
			"orchestrator/project-2": {"feature.txt": "y\n"},
		},
	)


def test_stale_pin_syncs_within_the_interval() -> None:
	_require_tools()
	with tempfile.TemporaryDirectory() as td:
		origin = _origin(Path(td))
		run = _run(origin, _state(), body=CHECK_BODY)
		line = _pin(run)
		assert line == {"issue": "6797", "branch": "orchestrator/project-1", "old": OLD_PIN[:12], "new": NEW_PIN[:12], "outcome": "stale", "reason": "none"}
		assert f"DECISION=stale TARGET={NEW_PIN}" in run["stdout"]
		assert "THROTTLE reason=stable_pin_stale rc=0" in run["stdout"]
		assert run["calls"] == ["fetch +refs/heads/orchestrator/project-1:refs/remotes/origin/orchestrator/project-1"]


def test_equal_pin_does_nothing() -> None:
	_require_tools()
	with tempfile.TemporaryDirectory() as td:
		origin = _origin(Path(td))
		run = _run(origin, _state(), branch="orchestrator/project-2", body=CHECK_BODY)
		line = _pin(run)
		assert line["outcome"] == "equal" and line["old"] == NEW_PIN[:12] and line["reason"] == "none"
		assert "DECISION=equal TARGET=" in run["stdout"]
		assert "THROTTLE reason=within_interval rc=1" in run["stdout"]
		# Equal pins are recorded, so the next tick needs no fetch.
		assert run["state"]["sync"]["pin_synced_for"] == NEW_PIN
		again = _run(origin, run["state"], branch="orchestrator/project-2", body=CHECK_BODY)
		assert _pin(again)["reason"] == "already_synced" and again["calls"] == []


def test_already_synced_marker_skips_without_a_fetch() -> None:
	_require_tools()
	with tempfile.TemporaryDirectory() as td:
		origin = _origin(Path(td))
		run = _run(origin, _state(sync={"pin_synced_for": NEW_PIN}), body=CHECK_BODY)
		line = _pin(run)
		assert line["outcome"] == "skip" and line["reason"] == "already_synced" and line["old"] == "unknown"
		assert "THROTTLE reason=within_interval rc=1" in run["stdout"]
		assert run["calls"] == []
		# An older marker (previous release) does not stop the check.
		older = _run(origin, _state(sync={"pin_synced_for": OLD_PIN}), body=CHECK_BODY)
		assert _pin(older)["outcome"] == "stale"


def test_paused_project_is_skipped() -> None:
	_require_tools()
	with tempfile.TemporaryDirectory() as td:
		origin = _origin(Path(td))
		for label in ("ai:blocked", "ai:needs-human"):
			run = _run(origin, _state(), labels=json.dumps(["ai:orchestrator-tracking", label]), body=CHECK_BODY)
			line = _pin(run)
			assert line["outcome"] == "skip" and line["reason"] == "paused", label
			assert "THROTTLE reason=within_interval rc=1" in run["stdout"]
			assert run["calls"] == []


def test_unclean_sync_goes_to_the_existing_not_clean_path() -> None:
	_require_tools()
	with tempfile.TemporaryDirectory() as td:
		origin = _origin(Path(td))
		for state in (_state(integration_sync_status="conflict"), _state(sync={"last_conflict_fingerprint": "abc"})):
			run = _run(origin, state, body=CHECK_BODY)
			line = _pin(run)
			assert line["outcome"] == "skip" and line["reason"] == "sync_not_clean"
			assert "THROTTLE reason=not_clean rc=0" in run["stdout"]
			assert run["calls"] == []


def test_failed_pin_reads_change_nothing() -> None:
	_require_tools()
	with tempfile.TemporaryDirectory() as td:
		origin = _origin(Path(td))
		missing = _run(origin, _state(), branch="orchestrator/project-404", body=CHECK_BODY)
		line = _pin(missing)
		assert line["outcome"] == "skip" and line["reason"] == "branch_fetch_failed" and line["new"] == NEW_PIN[:12]
		assert "DECISION=skip TARGET=" in missing["stdout"]
		assert "THROTTLE reason=within_interval rc=1" in missing["stdout"]
		bad_name = _run(origin, _state(), branch="orchestrator/project-1;rm", body=CHECK_BODY)
		assert _pin(bad_name)["reason"] == "branch_fetch_failed" and bad_name["calls"] == []
	with tempfile.TemporaryDirectory() as td:
		origin = _origin(Path(td), project_files={"feature.txt": "z\n", ".github/workflows/ai-review.yml": "name: local\n"})
		no_pin = _run(origin, _state(), body=CHECK_BODY)
		line = _pin(no_pin)
		assert line["outcome"] == "skip" and line["reason"] == "branch_pin_unresolved" and line["old"] == "none"
	with tempfile.TemporaryDirectory() as td:
		ambiguous = {
			".github/workflows/ai-review.yml": _wrapper(NEW_PIN),
			".github/workflows/ai-validate.yml": _wrapper(OLD_PIN, "validate.yml"),
		}
		origin = _origin(Path(td), default_files=ambiguous)
		run = _run(origin, _state(), body=CHECK_BODY)
		line = _pin(run)
		assert line["outcome"] == "skip" and line["reason"] == "default_pin_ambiguous" and line["new"] == "unknown"
		assert run["calls"] == []
		assert "THROTTLE reason=within_interval rc=1" in run["stdout"]
	with tempfile.TemporaryDirectory() as td:
		# An unresolved default pin is not memoized: a later project re-reads it.
		origin = _origin(Path(td))
		run = _run(origin, _state(), body=[
			'_INTEGRATION_SYNC_DEFAULT_PIN_BRANCH=main', '_INTEGRATION_SYNC_DEFAULT_PIN_STATE=unresolved', *CHECK_BODY,
		])
		assert _pin(run)["outcome"] == "stale"
	with tempfile.TemporaryDirectory() as td:
		origin = _origin(Path(td), default_files={"README.md": "no wrappers\n"})
		run = _run(origin, _state(), body=CHECK_BODY)
		assert _pin(run)["reason"] == "default_pin_unresolved"


def test_switch_and_self_repo_skip() -> None:
	_require_tools()
	with tempfile.TemporaryDirectory() as td:
		origin = _origin(Path(td))
		for value in ("false", "FALSE", "0", "no", "off"):
			run = _run(origin, _state(), switch=value, body=CHECK_BODY)
			assert _pin(run)["reason"] == "disabled", value
			assert run["calls"] == []
		self_repo = _run(origin, _state(), repo="shubhodeep1/coding-workflows", body=CHECK_BODY)
		assert _pin(self_repo)["reason"] == "self_repo"
		on = _run(origin, _state(), switch="true", body=CHECK_BODY)
		assert _pin(on)["outcome"] == "stale"


def test_mixed_branch_pins_read_as_stale() -> None:
	_require_tools()
	with tempfile.TemporaryDirectory() as td:
		origin = _origin(Path(td), project_files={".github/workflows/ai-validate.yml": _wrapper(OLD_PIN, "validate.yml")})
		run = _run(origin, _state(), body=CHECK_BODY)
		line = _pin(run)
		assert line["outcome"] == "stale" and line["old"] == "multi"


# --- sync_default_into_integration_branch with stubbed GitHub helpers -------

SYNC_STUBS = [
	"integration_branch_exists() { return 0; }",
	"mark_integration_branch_missing_failed() { echo missing >> \"${CALLS}\"; }",
	"evaluate_sync_superseded_by_main() { SYNC_SUPERSEDED_BY_MAIN=false; SYNC_SUPERSEDED_CONFIDENT=true; }",
	"ensure_integration_conflict_state_fields() { :; }",
	"post_state_comment() { echo post_state >> \"${CALLS}\"; }",
	"post_tracking_comment() { echo post_tracking >> \"${CALLS}\"; }",
	"sync_rebuild_runbook_url() { echo https://example.invalid/runbook; }",
	"mark_integration_sync_clean() { echo clean >> \"${CALLS}\"; }",
	"_dispatch_integration_test_repair() { :; }",
	"resolve_branch_analysis_ref() { return 1; }",
	"merge_tree_conflict_paths_json() { echo '[]'; }",
	"merge_tree_conflict_fingerprint() { echo fp123; }",
	"format_conflict_paths_markdown() { echo '- none'; }",
	"sync_contract_list_union_merge() { return 1; }",
	"tg_notify() { :; }",
	"heal_integration_branch_conflict() { echo heal >> \"${CALLS}\"; return 0; }",
	"gh_retry() { \"$@\"; }",
	"gh() { if [ \"${2:-}\" = \"repos/${GITHUB_REPOSITORY}/merges\" ]; then echo merges >> \"${CALLS}\";"
	" case \"${MERGES_RC}\" in 201) echo '{\"sha\":\"m\"}'; return 0 ;; 204) return 0 ;; *) echo 'HTTP 409: Merge conflict' >&2; return 1 ;; esac; fi; return 0; }",
]


def _sync(origin: _Origin, state: dict, merges_rc: str, **kwargs) -> dict:
	body = [
		f"MERGES_RC={merges_rc}",
		*SYNC_STUBS,
		_pin_function("sync_default_into_integration_branch"),
		'rc=0; sync_default_into_integration_branch "${BRANCH}" main "${SYNC_FORCE:-}" || rc=$?',
		'echo "SYNC_RC=${rc}"',
	]
	return _run(origin, state, body=body, **kwargs)


def test_sync_stale_pin_merges_once_then_marker_stops_it() -> None:
	_require_tools()
	with tempfile.TemporaryDirectory() as td:
		origin = _origin(Path(td))
		first = _sync(origin, _state(), "201")
		assert first["rc"] == 0 and "SYNC_RC=0" in first["stdout"], first["stderr"]
		assert first["calls"].count("merges") == 1
		assert first["state"]["sync"]["pin_synced_for"] == NEW_PIN
		assert "INTEGRATION_SYNC_THROTTLE tracking_issue=6797 branch=orchestrator/project-1 outcome=sync reason=stable_pin_stale" in first["stdout"]
		outcomes = [PIN_LINE_RE.match(line).group("outcome") for line in first["pin_lines"]]
		assert outcomes == ["stale", "synced"]
		second = _sync(origin, first["state"], "201")
		assert "merges" not in second["calls"]
		assert [PIN_LINE_RE.match(line).group("reason") for line in second["pin_lines"]] == ["already_synced"]
		assert "outcome=skip reason=within_interval" in second["stdout"]


def test_sync_stale_pin_no_op_merge_records_and_posts_the_marker() -> None:
	_require_tools()
	with tempfile.TemporaryDirectory() as td:
		origin = _origin(Path(td))
		run = _sync(origin, _state(), "204")
		assert run["state"]["sync"]["pin_synced_for"] == NEW_PIN
		assert run["calls"].count("merges") == 1 and "post_state" in run["calls"]


def test_sync_conflict_goes_to_the_existing_resolver_without_a_marker() -> None:
	_require_tools()
	with tempfile.TemporaryDirectory() as td:
		origin = _origin(Path(td))
		run = _sync(origin, _state(), "409")
		assert "SYNC_RC=0" in run["stdout"], run["stderr"]
		assert run["calls"].count("merges") == 1 and run["calls"].count("heal") == 1
		assert "pin_synced_for" not in run["state"]["sync"]
		assert run["state"]["sync"]["last_conflict_fingerprint"] == "fp123"
		# The next tick sees the unclean sync and leaves it to not_clean.
		again = _sync(origin, run["state"], "409")
		assert [PIN_LINE_RE.match(line).group("reason") for line in again["pin_lines"]] == ["sync_not_clean"]
		assert "outcome=sync reason=not_clean" in again["stdout"]


def test_forced_sync_skips_the_pin_check() -> None:
	_require_tools()
	with tempfile.TemporaryDirectory() as td:
		origin = _origin(Path(td))
		state_file_body = ["SYNC_FORCE=force"]
		run = _run(origin, _state(), body=state_file_body + [
			"MERGES_RC=201", *SYNC_STUBS, _pin_function("sync_default_into_integration_branch"),
			'sync_default_into_integration_branch "${BRANCH}" main force',
		])
		assert run["rc"] == 0, run["stderr"]
		assert [PIN_LINE_RE.match(line).groupdict() for line in run["pin_lines"]] == [{
			"issue": "6797", "branch": "orchestrator/project-1", "old": "unknown", "new": "unknown", "outcome": "skip", "reason": "forced",
		}]
		assert run["calls"].count("merges") == 1
		assert "pin_synced_for" not in run["state"]["sync"]
		assert "outcome=sync reason=forced" in run["stdout"]


def test_sync_function_keeps_a_single_merges_path() -> None:
	body = _pin_function("sync_default_into_integration_branch")
	assert body.count(MERGES_CALL) == 1
	check_at = body.index('_integration_sync_pin_check "${integration_branch}" "${default_branch}"')
	throttle_at = body.index('sync_throttle_reason="$(_integration_sync_throttle_reason "${sync_force}")"')
	assert body.index("evaluate_sync_superseded_by_main") < check_at < throttle_at < body.index(MERGES_CALL)
	assert 'if [ "${sync_force}" != "force" ]; then' in body[:check_at]
	assert body.index('"pin_synced_for": $pin') > body.index(MERGES_CALL)
	throttle = _pin_function("_integration_sync_throttle_reason")
	assert throttle.index('echo "interval_elapsed"') < throttle.index('echo "stable_pin_stale"') < throttle.index("_fetch_pr_json")
	assert "gh " not in _pin_function("_integration_sync_pin_check").replace("gh_", "")


def test_switch_wiring_and_docs() -> None:
	workflow = POLL_WORKFLOW.read_text(encoding="utf-8")
	line = "          INTEGRATION_SYNC_PIN_CHECK_ENABLED: ${{ vars.INTEGRATION_SYNC_PIN_CHECK_ENABLED || 'true' }}\n"
	assert workflow.count(line) == 2
	assert workflow.count("INTEGRATION_SYNC_MIN_INTERVAL_SECS: ${{") == 2
	assert '"${INTEGRATION_SYNC_PIN_CHECK_ENABLED:-true}"' in _poller_text()
	rows = [row for row in README_PATH.read_text(encoding="utf-8").splitlines() if row.startswith("| `INTEGRATION_SYNC_PIN_CHECK_ENABLED` |")]
	assert len(rows) == 1 and "| `true` |" in rows[0] and "INTEGRATION_SYNC_PIN" in rows[0]
	fragment = fragment_or_agents_text(AGENTS_FRAGMENT)
	assert documents_section(fragment, "Stable log prefixes (contractual)")
	assert "\nLOG_PREFIX.name=INTEGRATION_SYNC_PIN\n" in fragment
