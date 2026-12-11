"""Contract tests for the merge-train idle probe (issue #11106, GH_PAT budget).

_mt_lease_idle_probe in scripts/review_merge_train.sh skips the merge-lease
tick only when no open PR waits (lease-wait, merge-queued or final-CI-pending
label) and every lease record is released; any doubt runs the tick. The
records are read with batched GraphQL (at most 50 aliases per query), and the
probe's matching-refs listing seeds the tick so a tick that runs reads it once.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "review_merge_train.sh"

RELEASED = "merge-lease v1\nstate=released\npr=\nupdated=1700000000\npaths:\n"
HELD = "merge-lease v1\nstate=held\npr=12\nhead=" + "a" * 40 + "\nexpires=9999999999\npaths:\nREADME.md\n"
HOLDER = "merge-lease v1\nstate=released\nholder=12:" + "b" * 40 + ":9999999999\npaths:\n"

STUBS = r'''
set +e
gh_retry() { "$@"; }
_safe_gh_jq() {
	printf 'refs:%s\n' "$1" >> "${CALLS}"
	[ "${REFS_FAIL:-0}" = 1 ] && return 1
	cat "${REFS_FILE}"
}
gh() {
	local q="" a
	for a in "$@"; do
		case "${a}" in query=*) q="${a#query=}" ;; esac
	done
	printf 'gh:%s aliases=%s\n' "$2" "$(grep -o 'r[0-9]*:object' <<< "${q}" | wc -l | tr -d ' ')" >> "${CALLS}"
	[ "${GQL_FAIL:-0}" = 1 ] && return 1
	python3 -c '
import json, os, re, sys
messages = json.load(open(os.environ["MSGS_FILE"]))
out = {}
for alias, sha in re.findall(r"(r[0-9]+):object\(oid:\"([0-9a-f]{40})\"\)", sys.argv[1]):
    out[alias] = {"message": messages[sha]} if sha in messages else None
print(json.dumps({"data": {"repository": out}}))
' "${q}"
}
'''


def _lib(tmp_path: Path) -> Path:
	text = SCRIPT.read_text()
	cut = text.index('case "${MT_SUBCOMMAND}" in\n\tgate) _mt_gate ;;')
	lib = tmp_path / "train_lib.sh"
	lib.write_text(text[:cut])
	return lib


def _sha(index: int) -> str:
	return f"{index:040x}"


def _probe(tmp_path: Path, messages: dict[str, str] | None = None, refs: list[dict] | None = None,
		prs: list[dict] | None = None, body: str = '_mt_lease_idle_probe "${PRS}"; echo "rc=$?"', **extra: str,
		) -> tuple[subprocess.CompletedProcess[str], list[str]]:
	messages = messages or {}
	if refs is None:
		refs = [{"ref": f"refs/merge-lease/base-{i}", "object": {"sha": sha}} for i, sha in enumerate(messages)]
	(tmp_path / "refs.json").write_text(json.dumps(refs))
	(tmp_path / "msgs.json").write_text(json.dumps(messages))
	calls = tmp_path / "calls"
	env = {
		"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
		"HOME": str(tmp_path),
		"GITHUB_REPOSITORY": "o/r",
		"SUPPORT_SCRIPTS_DIR": str(REPO_ROOT / "scripts"),
		"MERGE_LEASE_ENABLED": "true",
		"GH_CALL_COUNTER_ENABLED": "false",
		"CALLS": str(calls),
		"REFS_FILE": str(tmp_path / "refs.json"),
		"MSGS_FILE": str(tmp_path / "msgs.json"),
		"PRS": "\n".join(json.dumps(pr) for pr in (prs or [])),
	}
	env.update(extra)
	script = f'source "{_lib(tmp_path)}"\n{STUBS}\n{body}\n'
	result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=120)
	return result, (calls.read_text().splitlines() if calls.exists() else [])


def _graphql_calls(calls: list[str]) -> list[str]:
	return [call for call in calls if call.startswith("gh:graphql")]


def test_no_refs_skips_the_tick(tmp_path: Path) -> None:
	result, calls = _probe(tmp_path, refs=[])
	assert "rc=0" in result.stdout, result.stderr
	assert "MERGE_TRAIN_IDLE_PROBE outcome=skip reason=no_refs refs=0" in result.stdout
	assert len(calls) == 1 and calls[0].startswith("refs:repos/o/r/git/matching-refs/")


def test_all_released_skips_with_one_graphql_read(tmp_path: Path) -> None:
	result, calls = _probe(tmp_path, messages={_sha(1): RELEASED, _sha(2): RELEASED})
	assert "rc=0" in result.stdout, result.stderr
	assert "MERGE_TRAIN_IDLE_PROBE outcome=skip reason=all_released refs=2" in result.stdout
	assert _graphql_calls(calls) == ["gh:graphql aliases=2"]
	assert not any("git/commits" in call for call in calls)


@pytest.mark.parametrize("message", [HELD, HOLDER, "not a lease record\nstate=released\n"])
def test_held_or_unknown_record_runs_the_tick(tmp_path: Path, message: str) -> None:
	result, _ = _probe(tmp_path, messages={_sha(1): RELEASED, _sha(2): message})
	assert "rc=1" in result.stdout, result.stderr
	assert "MERGE_TRAIN_IDLE_PROBE outcome=run reason=held refs=2" in result.stdout


@pytest.mark.parametrize("label", ["ai:merge-lease-wait", "ai:merge-queued", "ai:final-ci-merge-pending"])
def test_waiting_pr_runs_the_tick_without_a_read(tmp_path: Path, label: str) -> None:
	prs = [{"number": 5, "base": "main", "labels": [{"name": "other"}]}, {"number": 6, "base": "main", "labels": [label]}]
	result, calls = _probe(tmp_path, messages={_sha(1): RELEASED}, prs=prs)
	assert "rc=1" in result.stdout, result.stderr
	assert "MERGE_TRAIN_IDLE_PROBE outcome=run reason=waiters refs=unknown" in result.stdout
	assert calls == []


def test_unlabelled_open_prs_do_not_block_the_skip(tmp_path: Path) -> None:
	prs = [{"number": 5, "base": "main", "labels": [{"name": "ai:review-blocked"}]}]
	result, _ = _probe(tmp_path, messages={_sha(1): RELEASED}, prs=prs)
	assert "rc=0" in result.stdout, result.stderr


@pytest.mark.parametrize("failure", [{"REFS_FAIL": "1"}, {"GQL_FAIL": "1"}])
def test_probe_failure_runs_the_tick(tmp_path: Path, failure: dict[str, str]) -> None:
	result, _ = _probe(tmp_path, messages={_sha(1): RELEASED}, **failure)
	assert "rc=1" in result.stdout, result.stderr
	assert "outcome=run reason=probe_failed" in result.stdout


def test_missing_record_alias_runs_the_tick(tmp_path: Path) -> None:
	refs = [{"ref": "refs/merge-lease/main", "object": {"sha": _sha(9)}}]
	result, _ = _probe(tmp_path, messages={}, refs=refs)
	assert "rc=1" in result.stdout
	assert "outcome=run reason=probe_failed refs=1" in result.stdout


@pytest.mark.parametrize("sha", ["ABC", "g" * 40, "", "a" * 39, "a" * 40 + "\") {x}"])
def test_malformed_sha_runs_the_tick_without_graphql(tmp_path: Path, sha: str) -> None:
	refs = [{"ref": "refs/merge-lease/main", "object": {"sha": sha}}]
	result, calls = _probe(tmp_path, refs=refs)
	assert "rc=1" in result.stdout, result.stderr
	assert "outcome=run reason=probe_failed" in result.stdout
	assert _graphql_calls(calls) == []


@pytest.mark.parametrize("value", ["false", "0", "no", "OFF"])
def test_disabled_switch_runs_the_tick(tmp_path: Path, value: str) -> None:
	result, calls = _probe(tmp_path, refs=[], MERGE_TRAIN_IDLE_SKIP_ENABLED=value)
	assert "rc=1" in result.stdout
	assert "MERGE_TRAIN_IDLE_PROBE outcome=run reason=disabled refs=unknown" in result.stdout
	assert calls == []


def test_lease_off_runs_the_tick_without_a_read(tmp_path: Path) -> None:
	result, calls = _probe(tmp_path, refs=[], MERGE_LEASE_ENABLED="false")
	assert "rc=1" in result.stdout
	assert "outcome=run reason=lease_off" in result.stdout
	assert calls == []


def test_records_are_read_in_batches_of_fifty(tmp_path: Path) -> None:
	messages = {_sha(i): RELEASED for i in range(1, 52)}
	result, calls = _probe(tmp_path, messages=messages)
	assert "rc=0" in result.stdout, result.stderr
	assert "outcome=skip reason=all_released refs=51" in result.stdout
	assert _graphql_calls(calls) == ["gh:graphql aliases=50", "gh:graphql aliases=1"]


def test_probe_seeds_the_tick_listing(tmp_path: Path) -> None:
	"""A tick that runs after the probe reuses its matching-refs listing."""
	body = (
		'_mt_lease_idle_probe "${PRS}"; echo "rc=$?"\n'
		'printf "seed=%s\\n" "${_MT_LEASE_REFS_SEED}"\n'
		': > "${CALLS}"\n'
		'_MT_LEASE_REFS_SEED="[]"\n'
		'_mt_merge_lease_tick "${PRS}" ""\n'
		'printf "after=%s\\n" "${_MT_LEASE_REFS_SEED}"\n'
	)
	result, calls = _probe(tmp_path, messages={_sha(1): HELD}, body=body)
	assert "rc=1" in result.stdout, result.stderr
	assert f'seed=[{{"ref": "refs/merge-lease/base-0", "object": {{"sha": "{_sha(1)}"}}}}]' in result.stdout
	# The seeded (empty) listing replaced the tick's own read, and was consumed.
	assert calls == []
	assert "after=\n" in result.stdout


def test_release_wiring_and_summary_field() -> None:
	text = SCRIPT.read_text()
	start = text.index("\n_mt_release() {\n")
	body = text[start:text.index("\ncase \"${MT_SUBCOMMAND}\" in\n", start)]
	probe = body.index('if [ "${released}" -eq 0 ] && _mt_lease_idle_probe "${prs_json}"; then')
	tick = body.index('_mt_merge_lease_tick "${prs_json}" "${base_filter}" || true')
	resume = body.index('_mt_final_ci_merge_resume "${prs_json}" "${base_filter}" || true')
	assert probe < tick < resume
	assert 'release_lease_tick="skipped_idle"' in body[probe:tick]
	summary = next(line for line in body.splitlines() if "MERGE_TRAIN_RELEASE_SUMMARY examined=" in line)
	assert summary.rstrip().endswith('elapsed_ms=${release_elapsed_ms} lease_tick=${release_lease_tick}"')
