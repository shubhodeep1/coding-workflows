#!/usr/bin/env python3
"""The project judge cannot re-file a gap a verified fix-up closed (#12032).

On project #11904 the judge filed fix-ups #12017, #12018, #12020 and #12021
for one claim. Each closed as "Already implemented — verified" on the same
integration commit, and the judge kept repeating the claim until the stall
budget nearly ran out. The poller now records each judge fix-up with the
integration SHA it was judged on, marks the ones closed by the pipeline's
`ai:implement-success-noop:v1` marker as verified, and drops a repeat of the
same gap on the same SHA.

These tests extract the helpers from scripts/orchestrate_poll_process.sh and
run them in bash with stubbed GitHub / Telegram calls.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "orchestrate_poll_process.sh"

SHA_X = "3dc345e3325bf52285fabdfbc9409c25f06e88d9"
SHA_Y = "b" * 40
LOGIN = "pipeline-bot"
FIXUP = 12020
TITLE = "Add stderr_category to force-tick fail-open payloads"
BODY = """The force-tick fail-open telemetry lines lack `stderr_category`.

Failing tests:
- tests/test_memory_helpers.py::test_force_tick_unknown_arg_category
- tests/test_memory_helpers.py::test_force_tick_clone_failure_category[remote]

```
files_touched:
  - not/the/real/block.sh
```

files_touched:
  - scripts/memory_helpers.sh
  - tests/test_memory_helpers.py
"""
NOOP_COMMENT = "\n".join(
	[
		"✅ **Already implemented — verified.**",
		"",
		"Planning found the requested work already present on the planning ref, and the listed tests passed there:",
		"",
		"- `tests/test_memory_helpers.py::test_force_tick_unknown_arg_category`",
		"- `tests/test_memory_helpers.py::test_force_tick_remote_url_failure_category`",
		"",
		"Run: https://github.com/o/r/actions/runs/51802706878",
		"",
		f"<!-- ai:implement-success-noop:v1 issue={FIXUP} -->",
	]
)

FUNCTIONS = (
	"_judge_fixup_fingerprint_json",
	"_judge_fixup_record_meta",
	"_judge_verified_noop_collect",
	"_judge_verified_noop_prompt_section",
	"_judge_fixup_failing_line_verified",
	"_judge_fixup_duplicate_filter",
)

STUBS = """
unblock_trusted_login() { UNBLOCK_TRUSTED_LOGIN="${TEST_LOGIN:-}"; printf '%s' "${UNBLOCK_TRUSTED_LOGIN}"; }
post_tracking_comment() { printf 'POSTED %s\\n' "$(printf '%s' "$1" | tr '\\n' ' ')" >> "${CALLS_FILE}"; }
tg_notify() { printf 'TG %s %s\\n' "${2:-}" "$1" >> "${CALLS_FILE}"; }
gh_retry() { echo "UNEXPECTED_GH_CALL" >> "${CALLS_FILE}"; return 1; }
"""


def _script_text() -> str:
	return SCRIPT.read_text(encoding="utf-8")


def _function(name: str) -> str:
	match = re.search(rf"^{re.escape(name)}\(\)\n\{{\n.*?^\}}\n", _script_text(), re.S | re.M)
	assert match, f"{name}() is missing"
	return match.group(0)


def _details(
	*,
	state_reason: str = "COMPLETED".lower(),
	labels: list[str] | None = None,
	comment_body: str = NOOP_COMMENT,
	login: str = LOGIN,
	state: str = "closed",
) -> dict:
	return {
		str(FIXUP): {
			"state": state,
			"state_reason": state_reason,
			"labels": labels if labels is not None else ["ai:closed", "ai:orchestrator-managed"],
			"comments": [{"id": 1, "body": comment_body, "user": {"login": login}}],
		}
	}


def _judge_json(status: str = "in_progress", body: str = BODY, extra: dict | None = None) -> str:
	verdict = {
		"status": status,
		"justification": "stderr_category missing",
		"new_issues": [{"id": "fix-stderr", "title": TITLE, "body": body}],
		"issues_to_revert": [],
	}
	verdict.update(extra or {})
	return json.dumps(verdict)


def _run(
	tmp_path: Path,
	steps: str,
	*,
	details: dict | None = None,
	judge_json: str = "",
	sha: str = SHA_X,
	state: dict | None = None,
	login: str = LOGIN,
	comments: str = "[]",
	cwd: Path | None = None,
) -> dict:
	state_file = tmp_path / "state.json"
	if state is not None or not state_file.exists():
		state_file.write_text(json.dumps(state or {"status": "in_progress", "judge_cycle": 5}), encoding="utf-8")
	calls_file = tmp_path / "calls.txt"
	calls_file.touch()
	script = (
		"set -euo pipefail\n"
		+ STUBS
		+ "".join(_function(name) for name in FUNCTIONS)
		+ 'JUDGE_VERIFIED_NOOP_JSON="[]"; JUDGE_FIXUP_DUPLICATE_HOLD=false; JUDGE_FIXUP_DUPLICATE_UNCHARGED=false\n'
		+ steps
		+ "\nprintf 'RESULT_JUDGE_JSON=%s\\n' \"${JUDGE_JSON:-}\""
		+ "\nprintf 'RESULT_HOLD=%s\\n' \"${JUDGE_FIXUP_DUPLICATE_HOLD}\""
		+ "\nprintf 'RESULT_UNCHARGED=%s\\n' \"${JUDGE_FIXUP_DUPLICATE_UNCHARGED}\""
		+ "\nprintf 'RESULT_VERIFIED=%s\\n' \"${JUDGE_VERIFIED_NOOP_JSON}\"\n"
	)
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"HOME": str(tmp_path),
		"TMPDIR": str(tmp_path),
		"PYTHONDONTWRITEBYTECODE": "1",
		"STATE_FILE": str(state_file),
		"CALLS_FILE": str(calls_file),
		"TRACKING_NUM": "11904",
		"JUDGE_CYCLE": "5",
		"JUDGE_INTEGRATION_HEAD_SHA": sha,
		"_current_wave_details_json": json.dumps(details if details is not None else {}),
		"JUDGE_JSON": judge_json,
		"TEST_LOGIN": login,
		"COMMENTS": comments,
		"BODY": BODY,
		"TITLE": TITLE,
		"GIT_CONFIG_NOSYSTEM": "1",
		"GIT_CONFIG_GLOBAL": os.devnull,
	}
	result = subprocess.run(
		["bash", "-c", script],
		env=env,
		capture_output=True,
		text=True,
		timeout=120,
		cwd=str(cwd or tmp_path),
	)
	assert result.returncode == 0, result.stderr
	out: dict = {"stdout": result.stdout, "stderr": result.stderr}
	for line in result.stdout.splitlines():
		for key in ("JUDGE_JSON", "HOLD", "UNCHARGED", "VERIFIED"):
			prefix = f"RESULT_{key}="
			if line.startswith(prefix):
				out[key] = line[len(prefix):]
	out["state"] = json.loads(state_file.read_text(encoding="utf-8"))
	out["calls"] = calls_file.read_text(encoding="utf-8").splitlines()
	return out


RECORD = '_judge_fixup_record_meta 12020 addition "$TITLE" "$BODY"\n'
COLLECT = "_judge_verified_noop_collect\n"
FILTER = "_judge_fixup_duplicate_filter\n"


def _seed_verified(tmp_path: Path, details: dict | None = None) -> dict:
	return _run(tmp_path, RECORD + COLLECT, details=details if details is not None else _details(), state={"status": "in_progress", "judge_cycle": 5})


def test_fingerprint_reads_first_unfenced_files_touched_block_and_test_names(tmp_path: Path) -> None:
	result = _run(tmp_path, 'printf "FP=%s\\n" "$(_judge_fixup_fingerprint_json "$BODY")"\n')
	line = next(item for item in result["stdout"].splitlines() if item.startswith("FP="))
	fingerprint = json.loads(line[3:])
	assert fingerprint["files"] == ["scripts/memory_helpers.sh", "tests/test_memory_helpers.py"]
	assert fingerprint["tests"] == [
		"tests/test_memory_helpers.py::test_force_tick_clone_failure_category[remote]",
		"tests/test_memory_helpers.py::test_force_tick_unknown_arg_category",
	]
	empty = _run(tmp_path, 'printf "FP=%s\\n" "$(_judge_fixup_fingerprint_json "")"\n')
	assert 'FP={"files":[],"tests":[]}' in empty["stdout"]


def test_record_meta_saves_sha_and_fingerprint_and_noop_without_sha(tmp_path: Path) -> None:
	result = _run(tmp_path, RECORD, state={"status": "in_progress"})
	meta = result["state"]["judge_fixup_meta"][str(FIXUP)]
	assert meta["sha"] == SHA_X and meta["kind"] == "addition" and meta["cycle"] == 6
	assert meta["files"] == ["scripts/memory_helpers.sh", "tests/test_memory_helpers.py"]
	assert "tests/test_memory_helpers.py::test_force_tick_unknown_arg_category" in meta["tests"]
	no_sha = _run(tmp_path, RECORD, sha="", state={"status": "in_progress"})
	assert "judge_fixup_meta" not in no_sha["state"]


def test_same_sha_duplicate_is_skipped_without_stall_charge(tmp_path: Path) -> None:
	seeded = _seed_verified(tmp_path)
	verified = json.loads(seeded["VERIFIED"])
	assert [entry["issue"] for entry in verified] == [FIXUP]
	assert seeded["state"]["judge_fixup_meta"][str(FIXUP)]["noop"]["verified"] is True

	result = _run(tmp_path, FILTER, judge_json=_judge_json())
	assert f"JUDGE_FIXUP_DUPLICATE_SKIPPED tracking=11904 prior_issue={FIXUP} sha={SHA_X}" in result["stdout"]
	assert json.loads(result["JUDGE_JSON"])["new_issues"] == []
	assert result["HOLD"] == "true" and result["UNCHARGED"] == "true"
	assert result["state"]["judge_fixup_meta"][str(FIXUP)]["dup_skips"] == {"sha": SHA_X, "count": 1}
	assert not any(call.startswith(("POSTED", "TG")) for call in result["calls"])
	assert "UNEXPECTED_GH_CALL" not in result["calls"]

	# The hold branch charges judge_cycle only: no stall charge, no advance.
	text = _script_text()
	start = text.index('elif [ "${JUDGE_FIXUP_DUPLICATE_HOLD:-false}" = "true" ]; then')
	branch = "\n".join(
		line for line in text[start:text.index("\n      else\n", start)].splitlines() if not line.lstrip().startswith("#")
	)
	assert "jq '.judge_cycle += 1'" in branch
	assert "judge_stall_cycles" not in branch and "NEXT_WAVE" not in branch and "redecompose" not in branch


def test_new_integration_sha_creates_fixup_as_today(tmp_path: Path) -> None:
	_seed_verified(tmp_path)
	judge_json = _judge_json()
	result = _run(tmp_path, FILTER, judge_json=judge_json, sha=SHA_Y)
	assert result["JUDGE_JSON"] == judge_json
	assert "JUDGE_FIXUP_DUPLICATE_SKIPPED" not in result["stdout"]
	assert result["HOLD"] == "false" and result["UNCHARGED"] == "false"
	assert "dup_skips" not in result["state"]["judge_fixup_meta"][str(FIXUP)]


def test_different_gap_on_same_sha_is_kept(tmp_path: Path) -> None:
	_seed_verified(tmp_path)
	other_body = "Other gap.\n\nfiles_touched:\n  - scripts/other.sh\n\ntests/test_other.py::test_force_tick_unknown_arg_category\n"
	judge_json = _judge_json(body=other_body)
	result = _run(tmp_path, FILTER, judge_json=judge_json)
	assert result["JUDGE_JSON"] == judge_json
	assert result["HOLD"] == "false"


def test_second_repeat_resolves_by_verification_and_never_fails(tmp_path: Path) -> None:
	_seed_verified(tmp_path)
	first = _run(tmp_path, FILTER, judge_json=_judge_json())
	assert first["HOLD"] == "true"

	second = _run(tmp_path, FILTER, judge_json=_judge_json(status="failed", extra={"ci_status": "pass"}))
	verdict = json.loads(second["JUDGE_JSON"])
	assert verdict["status"] == "in_progress" and verdict["new_issues"] == []
	assert "JUDGE_FIXUP_DUPLICATE_SKIPPED outcome=status_downgraded from=failed to=in_progress tracking=11904" in second["stdout"]
	assert f"JUDGE_FIXUP_RESOLVED_BY_VERIFICATION tracking=11904 prior_issue={FIXUP} sha={SHA_X} tests=2" in second["stdout"]
	meta = second["state"]["judge_fixup_meta"][str(FIXUP)]
	assert meta["dup_skips"]["count"] == 2
	assert meta["resolved_by_verification"]["sha"] == SHA_X
	assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", meta["resolved_by_verification"]["at"])
	posts = [call for call in second["calls"] if call.startswith("POSTED")]
	alerts = [call for call in second["calls"] if call.startswith("TG")]
	assert len(posts) == 1 and len(alerts) == 1
	assert f"<!-- ai:judge-fixup-resolved-by-verification:v1 issue={FIXUP} sha={SHA_X} -->" in posts[0]
	assert f"#{FIXUP}" in posts[0] and "test_force_tick_unknown_arg_category" in posts[0]
	assert alerts[0].startswith("TG WARNING ")
	assert second["HOLD"] == "false" and second["UNCHARGED"] == "true"

	# Third and fourth repeats: still dropped, no second comment or alert, and
	# not charged, because the gap is resolved_by_verification on this SHA.
	for _ in range(2):
		(tmp_path / "calls.txt").write_text("", encoding="utf-8")
		later = _run(tmp_path, FILTER, judge_json=_judge_json(status="failed"))
		assert json.loads(later["JUDGE_JSON"])["status"] == "in_progress"
		assert not any(call.startswith(("POSTED", "TG")) for call in later["calls"])
		assert later["UNCHARGED"] == "true" and later["HOLD"] == "false"

	# Fifth and later repeats: still dropped and never failed by this filter,
	# but charged again so the existing stall-cycle cap bounds the loop.
	(tmp_path / "calls.txt").write_text("", encoding="utf-8")
	capped = _run(tmp_path, FILTER, judge_json=_judge_json(status="failed"))
	assert json.loads(capped["JUDGE_JSON"])["status"] == "in_progress"
	assert json.loads(capped["JUDGE_JSON"])["new_issues"] == []
	assert f"JUDGE_FIXUP_DUPLICATE_SKIPPED outcome=chargeable reason=free_repeat_cap tracking=11904 prior_issue={FIXUP} count=5" in capped["stdout"]
	assert not any(call.startswith(("POSTED", "TG")) for call in capped["calls"])
	assert capped["UNCHARGED"] == "false" and capped["HOLD"] == "false"


def test_different_parametrization_or_module_is_kept(tmp_path: Path) -> None:
	_seed_verified(tmp_path)
	files_block = "\n\nfiles_touched:\n  - scripts/memory_helpers.sh\n  - tests/test_memory_helpers.py\n"
	for cited in (
		# The prior cited only the [remote] case of this test.
		"tests/test_memory_helpers.py::test_force_tick_clone_failure_category[local]",
		"tests/test_other_module.py::test_force_tick_unknown_arg_category",
	):
		judge_json = _judge_json(body="Another gap.\n\nFailing test:\n- " + cited + files_block)
		result = _run(tmp_path, FILTER, judge_json=judge_json)
		assert result["JUDGE_JSON"] == judge_json, cited
		assert "JUDGE_FIXUP_DUPLICATE_SKIPPED" not in result["stdout"], cited
	# A bare name still matches the verified node ID.
	bare = _judge_json(body="Same gap.\n\ntest_force_tick_unknown_arg_category fails." + files_block)
	result = _run(tmp_path, FILTER, judge_json=bare)
	assert json.loads(result["JUDGE_JSON"])["new_issues"] == []


def test_resolved_comment_is_not_posted_twice(tmp_path: Path) -> None:
	_seed_verified(tmp_path)
	_run(tmp_path, FILTER, judge_json=_judge_json())
	marker = f"<!-- ai:judge-fixup-resolved-by-verification:v1 issue={FIXUP} sha={SHA_X} -->"
	result = _run(tmp_path, FILTER, judge_json=_judge_json(), comments=json.dumps([{"body": f"x\n{marker}"}]))
	assert "JUDGE_FIXUP_RESOLVED_BY_VERIFICATION" in result["stdout"]
	assert not any(call.startswith("POSTED") for call in result["calls"])


def test_failed_verdict_with_reverts_or_ci_fail_is_not_downgraded(tmp_path: Path) -> None:
	_seed_verified(tmp_path)
	result = _run(tmp_path, FILTER, judge_json=_judge_json(status="failed", extra={"ci_status": "fail"}))
	assert json.loads(result["JUDGE_JSON"])["status"] == "failed"
	result = _run(tmp_path, FILTER, judge_json=_judge_json(status="failed", extra={"issues_to_revert": [7]}))
	assert json.loads(result["JUDGE_JSON"])["status"] == "failed"
	# A verdict that stays failed drops the repeat but counts nothing: no
	# resolved_by_verification, no comment, no alert, no uncharged flag.
	assert json.loads(result["JUDGE_JSON"])["new_issues"] == []
	assert "outcome=not_counted reason=verdict_failed tracking=11904" in result["stdout"]
	meta = result["state"]["judge_fixup_meta"][str(FIXUP)]
	assert "dup_skips" not in meta and "resolved_by_verification" not in meta
	assert not any(call.startswith(("POSTED", "TG")) for call in result["calls"])
	assert result["UNCHARGED"] == "false" and result["HOLD"] == "false"


def test_marker_without_passing_tests_is_not_verified(tmp_path: Path) -> None:
	# The review-loop follow-up path emits the same marker with a list of
	# changed paths ("- `path` — kept") and "no tests passed here".
	no_tests = "\n".join(
		[
			"✅ **Already implemented — verified.**",
			"",
			"- `scripts/memory_helpers.sh` — kept",
			"",
			"No tests passed here.",
			"",
			f"<!-- ai:implement-success-noop:v1 issue={FIXUP} -->",
		]
	)
	seeded = _seed_verified(tmp_path, details=_details(comment_body=no_tests))
	assert json.loads(seeded["VERIFIED"]) == []
	assert "noop" not in seeded["state"]["judge_fixup_meta"][str(FIXUP)]
	judge_json = _judge_json()
	result = _run(tmp_path, FILTER, judge_json=judge_json)
	assert result["JUDGE_JSON"] == judge_json


def test_large_wave_details_are_read_without_argv(tmp_path: Path) -> None:
	details = _details()
	filler = "x" * 4000
	for n in range(1, 60):
		details[str(20000 + n)] = {
			"state": "open",
			"labels": [],
			"body": filler,
			"comments": [{"id": i, "body": filler, "user": {"login": "someone"}} for i in range(3)],
		}
	assert len(json.dumps(details)) > 200 * 1024
	details_file = tmp_path / "details.json"
	details_file.write_text(json.dumps(details), encoding="utf-8")
	# Load it in bash, unexported (as in the poller), so only argv could trip E2BIG.
	load = f'unset _current_wave_details_json; _current_wave_details_json="$(cat "{details_file}")"\n'
	seeded = _run(tmp_path, load + RECORD + COLLECT, state={"status": "in_progress", "judge_cycle": 5})
	assert [entry["issue"] for entry in json.loads(seeded["VERIFIED"])] == [FIXUP]


def test_merged_or_blocked_fixup_never_matches(tmp_path: Path) -> None:
	variants = {
		"merged": _details(labels=["ai:closed", "ai:merged"]),
		"not_closed_label": _details(labels=["ai:blocked"]),
		"not_planned": _details(state_reason="not_planned"),
		"open": _details(state="open"),
		"no_marker": _details(comment_body="Closing as blocked."),
		"other_login": _details(login="someone-else"),
		"marker_not_last": _details(comment_body=NOOP_COMMENT + "\nmore text"),
		"no_details": {},
	}
	for name, details in variants.items():
		case_dir = tmp_path / name
		case_dir.mkdir()
		seeded = _seed_verified(case_dir, details=details)
		assert json.loads(seeded["VERIFIED"]) == [], name
		judge_json = _judge_json()
		result = _run(case_dir, FILTER, judge_json=judge_json)
		assert result["JUDGE_JSON"] == judge_json, name
		assert "JUDGE_FIXUP_DUPLICATE_SKIPPED" not in result["stdout"], name


def test_unresolvable_login_verifies_nothing(tmp_path: Path) -> None:
	seeded = _run(tmp_path, RECORD + COLLECT, details=_details(), login="", state={"status": "in_progress"})
	assert json.loads(seeded["VERIFIED"]) == []


def test_prompt_section_only_when_verified_fixups_exist(tmp_path: Path) -> None:
	empty = _run(tmp_path, '_judge_verified_noop_prompt_section; echo END\n', state={"status": "in_progress"})
	assert "FIX-UPS VERIFIED" not in empty["stdout"]
	_seed_verified(tmp_path)
	shown = _run(tmp_path, COLLECT + "_judge_verified_noop_prompt_section\n", details=_details())
	assert "=== FIX-UPS VERIFIED AS ALREADY IMPLEMENTED (tests passed on the planned integration SHA) ===" in shown["stdout"]
	assert f'- #{FIXUP} "{TITLE}" kind=addition planned_on={SHA_X} current_judged_sha=yes state=verified tests:' in shown["stdout"]
	assert "FAILING_LINE: <path>:<line>: <exact line text>" in shown["stdout"]

	text = _script_text()
	skipped = text.index('echo "=== SKIPPED PLAN ITEMS (closed as not planned or superseded; do not report) ==="')
	call = text.index("    _judge_verified_noop_prompt_section\n", skipped)
	assert call - skipped < 1000
	assert text.index("_judge_verified_noop_collect || JUDGE_VERIFIED_NOOP_JSON='[]'") < skipped


def test_failing_line_reopens_only_when_it_matches_the_commit(tmp_path: Path) -> None:
	repo = tmp_path / "repo"
	(repo / "scripts").mkdir(parents=True)
	(repo / "scripts" / "memory_helpers.sh").write_text("#!/bin/bash\n  echo '{\"event\":\"force_tick\"}'\n", encoding="utf-8")
	git_env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
	for args in (
		["init", "-q"],
		["add", "-A"],
		["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "seed"],
	):
		subprocess.run(["git", *args], cwd=repo, check=True, env=git_env, capture_output=True)
	head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, env=git_env, capture_output=True, text=True).stdout.strip()

	_run(tmp_path, RECORD, sha=head, state={"status": "in_progress"})
	_run(tmp_path, COLLECT, details=_details(), sha=head)

	matching = BODY + "\nFAILING_LINE: scripts/memory_helpers.sh:2: echo '{\"event\":\"force_tick\"}'\n"
	kept = _run(tmp_path, FILTER, judge_json=_judge_json(body=matching), sha=head, cwd=repo)
	assert f"JUDGE_FIXUP_DUPLICATE_REOPENED tracking=11904 prior_issue={FIXUP} sha={head} path=scripts/memory_helpers.sh" in kept["stdout"]
	assert len(json.loads(kept["JUDGE_JSON"])["new_issues"]) == 1
	assert "dup_skips" not in kept["state"]["judge_fixup_meta"][str(FIXUP)]

	for bad in (
		"FAILING_LINE: scripts/memory_helpers.sh:2: echo 'something else'",
		"FAILING_LINE: ../scripts/memory_helpers.sh:2: echo '{\"event\":\"force_tick\"}'",
		"FAILING_LINE: scripts/memory_helpers.sh:9: ",
	):
		dropped = _run(tmp_path, FILTER, judge_json=_judge_json(body=BODY + "\n" + bad + "\n"), sha=head, cwd=repo)
		assert json.loads(dropped["JUDGE_JSON"])["new_issues"] == [], bad
		assert "JUDGE_FIXUP_DUPLICATE_REOPENED" not in dropped["stdout"], bad


def test_malformed_judge_json_is_left_unchanged(tmp_path: Path) -> None:
	_seed_verified(tmp_path)
	for raw in ("not json", '{"status":"in_progress","new_issues":"x"}', '{"status":"failed"}'):
		result = _run(tmp_path, FILTER, judge_json=raw)
		assert result["JUDGE_JSON"] == raw
		assert result["HOLD"] == "false" and result["UNCHARGED"] == "false"


def test_poller_wiring() -> None:
	text = _script_text()
	checkout = text.index('if ! prepare_tracking_judge_checkout "${INTEGRATION_BRANCH_TRACKING}" "${DEFAULT_BRANCH_TRACKING}"; then')
	capture = text.index("JUDGE_INTEGRATION_HEAD_SHA=\"$(git rev-parse --verify --quiet 'HEAD^{commit}'", checkout)
	assert capture - checkout < 1500
	skip_filter = text.index("  _judge_skip_not_planned_filter || true\n")
	dup_filter = text.index("  _judge_fixup_duplicate_filter || true\n", skip_filter)
	assert dup_filter < text.index('emit_judge_lessons_learned_records "orchestrate_judge"', skip_filter)
	assert '_judge_fixup_record_meta "${FIX_NEW_NUM}" fixup "${FIX_TITLE}" "${FIX_RAW_BODY_12032}"' in text
	assert '_judge_fixup_record_meta "${ADD_NEW_NUM}" addition "${NEW_TITLE}" "${ADD_RAW_BODY_12032}"' in text
	last_wave = text.index("# All waves dispatched but judge says in_progress with new issues")
	assert text.index('if [ "${JUDGE_FIXUP_DUPLICATE_UNCHARGED:-false}" = "true" ]; then', last_wave) - last_wave < 200
